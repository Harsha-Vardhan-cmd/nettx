"""
nettx: all-or-nothing config changes across a multi-vendor network.

Built on Nornir + NAPALM. Every router gets the change through the same calls
(load_merge_candidate, commit_config(revert_in=...), confirm_commit, rollback),
so the same code drives Arista cEOS and Nokia SR Linux.

  1. PREPARE  stage + validate the change on every router, nothing applied yet
  2. COMMIT   apply router by router in a planned order, each WITH a revert timer,
              and check the network after every step (fail fast)
  3. VERIFY   full network check: OSPF on every router + the HW5 ACL policy
  4. DECIDE   all good and every router reachable -> confirm everywhere,
              otherwise roll back everywhere

If the controller dies after step 2, nobody confirms, so every router
reverts on its own when its timer runs out.
"""
import logging
import os
import time

os.environ.setdefault("NETMIKO_LINUX_PROMPT_PRI", ">")   # multitool prompt

import yaml
from nornir.core.filter import F
from nornir_netmiko.tasks import netmiko_send_command

import inject

# pyeapi prints a full traceback when a device times out; our own log line already says what failed
logging.getLogger("pyeapi").setLevel(logging.CRITICAL)

EXPECTED_OSPF = 2          # every ring router has 2 OSPF neighbors
HOST_IPS = {"h1a": "10.0.11.11", "h1b": "10.0.11.12", "h3a": "10.0.33.31", "h3b": "10.0.33.32"}
BLOCKED = [{"h1a", "h3b"}, {"h1b", "h3a"}]        # the HW5 ACL policy
QUICK_PINGS = [("h1a", "h3a"), ("h3b", "h1b")]    # cheap check between steps


def log(msg, t0=[time.time()]):
    print(f"[{time.time() - t0[0]:6.1f}s] {msg}", flush=True)


def load_change(name):
    with open(f"changes/{name}.yaml") as fh:
        return yaml.safe_load(fh)


def dev(nr, name):
    """the open NAPALM connection of a router (kept open for the whole run)"""
    return nr.inventory.hosts[name].get_connection("napalm", nr.config)


def short(exc):
    text = str(exc).strip().splitlines()
    return (text[0] if text else type(exc).__name__)[:110]


# ---------- order: a Snowcap-style plan for the commit phase ----------

def plan_order(nr, change):
    """
    Core routers first, edge routers (the ones the sites hang off) last, so a
    bad step is caught by the per-step check before it reaches the sites.
    Like Snowcap, every intermediate state is checked against the network's
    rules; unlike Snowcap we check it live after each step instead of
    searching all orders up front.
    """
    names = list(change)
    edge = [n for n in names if "edge" in nr.inventory.hosts[n].groups]
    core = [n for n in names if n not in edge]
    return sorted(core) + sorted(edge)


# ---------- network checks ----------

def ospf_full(d, platform):
    if platform == "eos":
        return d.cli(["show ip ospf neighbor"])["show ip ospf neighbor"].count("FULL")
    out = list(d.cli(["show network-instance default protocols ospf neighbor"]).values())[0]
    return out.lower().count(" full ")


def _ping_many(task, targets):
    res = {}
    for dst in targets:
        out = task.run(task=netmiko_send_command, name=f"ping {dst}",
                       command_string=f"ping -c 2 -W 1 {HOST_IPS[dst]}", read_timeout=20).result
        res[dst] = " 0% packet loss" in out
    return res


def check_ospf(nr, routers):
    problems = []
    for name in routers:
        try:
            n = ospf_full(dev(nr, name), nr.inventory.hosts[name].platform)
            if n < EXPECTED_OSPF:
                problems.append(f"{name} has {n}/{EXPECTED_OSPF} OSPF neighbors")
        except Exception as exc:
            problems.append(f"{name} unreachable ({short(exc)})")
    return problems


def check_pings(nr, pairs):
    """pairs: list of (src, dst). Returns problems that break the policy."""
    problems = []
    by_src = {}
    for s, d in pairs:
        by_src.setdefault(s, []).append(d)
    hosts = nr.filter(F(name__any=list(by_src)))
    result = hosts.run(task=lambda task: _ping_many(task, by_src[task.host.name]))
    for src, multi in result.items():
        if multi.failed:
            problems.append(f"{src} could not run pings")
            continue
        for dst, ok in multi[0].result.items():
            should = {src, dst} not in BLOCKED
            if ok != should:
                problems.append(f"{src} -> {dst} {'reachable' if ok else 'blocked'}, "
                                f"policy says {'reachable' if should else 'blocked'}")
    return problems


def verify(nr, routers, full=True):
    problems = check_ospf(nr, routers)
    if full:
        pairs = [(s, d) for s in HOST_IPS for d in HOST_IPS if s != d]   # 12 directions
    else:
        pairs = QUICK_PINGS
    return problems + check_pings(nr, pairs)


# ---------- the transaction ----------

def transaction(nr, change_name, revert_in=120, settle=15, step_settle=6,
                verify_each=True, inject_at=None, crash_after_commit=False):
    """
    inject_at: optional (kind, router, when) to break something mid-rollout,
               kind = "kill" | "mgmt", when = "before" | "after" that router's commit
    """
    change = load_change(change_name)
    order = plan_order(nr, change)
    log(f"=== transaction '{change_name}', order {' -> '.join(order)} ===")
    committed = []

    # 1. PREPARE
    log("PREPARE: staging the change on every router")
    for name in order:
        try:
            d = dev(nr, name)
            d.load_merge_candidate(config=change[name])
            diff = d.compare_config()
            log(f"  {name}: staged OK ({len(diff.splitlines())} diff lines)")
        except Exception as exc:
            log(f"  {name}: PREPARE FAILED -> {short(exc)}")
            discard_all(nr, order)
            log("RESULT: ABORTED in prepare, no router was changed")
            return "aborted"

    # 2. COMMIT in order, with a timer, checking the network after each step
    log(f"COMMIT: {revert_in}s revert timer, network check after each step")
    for name in order:
        if inject_at and inject_at[1] == name and inject_at[2] == "before":
            fire(inject_at)
        try:
            dev(nr, name).commit_config(revert_in=revert_in)
            committed.append(name)
            log(f"  {name}: committed (unconfirmed)")
        except Exception as exc:
            log(f"  {name}: COMMIT FAILED -> {short(exc)}")
            return rollback_all(nr, committed, f"commit failed on {name}", order)
        if inject_at and inject_at[1] == name and inject_at[2] == "after":
            fire(inject_at)
        if verify_each:
            time.sleep(step_settle)
            problems = verify(nr, order, full=False)
            if problems:
                for p in problems:
                    log(f"  step check after {name}: {p}")
                return rollback_all(nr, committed, f"network broke after {name}", order)
            log(f"  step check after {name}: OK")

    if crash_after_commit:
        log("!!! simulating a controller crash: exiting without confirming")
        os._exit(1)

    # 3. VERIFY the whole network, policy included
    log(f"VERIFY: waiting {settle}s, then OSPF on all routers + 12 policy pings")
    time.sleep(settle)
    problems = verify(nr, order, full=True)
    if problems:
        for p in problems:
            log(f"  problem: {p}")
        return rollback_all(nr, committed, "verify failed", order)

    # 4. DECIDE: every router must still answer before anyone confirms
    for name in committed:
        try:
            dev(nr, name).has_pending_commit()
        except Exception as exc:
            log(f"  {name}: unreachable before confirm -> {short(exc)}")
            return rollback_all(nr, committed, f"{name} unreachable before confirm", order)
    log("VERIFY passed, CONFIRM on every router")
    for name in committed:
        dev(nr, name).confirm_commit()
        log(f"  {name}: confirmed")
    log("RESULT: COMMITTED on all routers")
    return "committed"


def fire(inject_at):
    kind, router, when = inject_at
    log(f"!!! FAILURE INJECTED: {kind} {router} ({when} its commit)")
    inject.ACTIONS[kind](router)


def discard_all(nr, routers):
    for name in routers:
        try:
            dev(nr, name).discard_config()
        except Exception:
            pass


def rollback_all(nr, committed, why, order=()):
    log(f"ROLLBACK ({why}) on {', '.join(reversed(committed)) or 'nothing'}")
    for name in reversed(committed):
        try:
            dev(nr, name).rollback()
            log(f"  {name}: rolled back")
        except Exception as exc:
            log(f"  {name}: unreachable ({short(exc)}), its own timer will revert it")
    # routers that were staged but never committed still hold the staged change
    for name in order:
        if name in committed:
            continue
        try:
            dev(nr, name).discard_config()
            log(f"  {name}: staged change discarded")
        except Exception:
            log(f"  {name}: unreachable, staged change left for cleanup")
    log("RESULT: ROLLED BACK")
    return "rolled-back"


# ---------- plain push, the way HW5 did it (Nornir + NAPALM, no transaction) ----------

def plain_push(nr, change_name, inject_at=None):
    change = load_change(change_name)
    order = plan_order(nr, change)
    log(f"=== plain Nornir push '{change_name}' (no prepare, no verify, no rollback) ===")
    for name in order:
        if inject_at and inject_at[1] == name:
            fire(inject_at)
        try:
            d = dev(nr, name)
            d.load_merge_candidate(config=change[name])
            d.commit_config()
            log(f"  {name}: committed")
        except Exception as exc:
            log(f"  {name}: FAILED -> {short(exc)}")
            try:
                dev(nr, name).discard_config()
            except Exception:
                pass
    log("RESULT: done, failures are left as they are")
    return "pushed"


# ---------- what does the network look like right now ----------

def state(nr, routers=("R1", "R2", "R3", "R4")):
    """which routers have the change (the tx-demo tag); None if a router can't be read"""
    have, unknown = [], []
    for name in routers:
        try:
            if "tx-demo" in dev(nr, name).get_config(retrieve="running")["running"]:
                have.append(name)
        except Exception:
            unknown.append(name)
    if unknown:
        verdict = f"UNKNOWN: cannot read {', '.join(unknown)}"
    elif not have:
        verdict = "OLD config everywhere (consistent)"
    elif len(have) == len(routers):
        verdict = "NEW config everywhere (consistent)"
    else:
        verdict = f"HALF-CONFIGURED: only {', '.join(have)} have the change"
    log(f"STATE: {verdict}")
    return have, unknown, verdict

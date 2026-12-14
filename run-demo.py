"""
usage: python run-demo.py <tool> <scenario>
       python run-demo.py state | check | undo | heal

tools      nettx    the transaction layer
           nornir   plain Nornir + NAPALM push (how HW5 worked)
           ansible  plain Ansible playbook (how HW6 worked)

scenarios  good     normal change                          (all routers)
           invalid  R4 (SR Linux) gets config it rejects
           broken   valid config, but R3 shuts the wrong port
           kill     R3 dies (container frozen) mid-rollout
           mgmt     management link to R3 cut mid-rollout
           crash    controller dies after commit (nettx only)

state      which routers have the change
check      state + OSPF + ACL policy pings, prints one SUMMARY line (used by experiment.py)
undo       put every router back to the baseline
heal       undo any injected failure (unpause R3, remove the iptables rule)
"""
import json
import subprocess
import sys

from nornir import InitNornir

import inject
import nettx

SCENARIOS = {
    "good": ("good", None),
    "invalid": ("invalid", None),
    "broken": ("broken", None),
    "kill": ("good", ("kill", "R3", "before")),
    "mgmt": ("good", ("mgmt", "R3", "before")),
}

args = sys.argv[1:] or ["state"]
nr = InitNornir(config_file="config.yaml")
ROUTERS = ["R1", "R2", "R3", "R4"]

if args[0] == "state":
    nettx.state(nr)

elif args[0] == "check":
    have, unknown, verdict = nettx.state(nr)
    problems = nettx.verify(nr, ROUTERS, full=True)
    for p in problems:
        nettx.log(f"CHECK: {p}")
    if not problems:
        nettx.log("CHECK: OSPF full on all routers, ACL policy holds (12 directions)")
    print("SUMMARY " + json.dumps({"have": have, "unknown": unknown,
                                   "consistent": not unknown and len(have) in (0, 4),
                                   "healthy": not problems}), flush=True)

elif args[0] == "undo":
    nettx.plain_push(nr, "undo")

elif args[0] == "heal":
    cleared = inject.heal_all()
    nettx.log("healed: R1-R4 unpaused, no iptables drop rules"
              + (f", aborted stale sessions {', '.join(cleared)}" if cleared else ""))

elif len(args) == 2:
    tool, scen = args
    if scen == "crash":
        if tool != "nettx":
            sys.exit("crash only makes sense for nettx")
        nettx.transaction(nr, "good", revert_in=60, crash_after_commit=True)
    elif tool == "nettx":
        change, inj = SCENARIOS[scen]
        nettx.transaction(nr, change, inject_at=inj)
    elif tool == "nornir":
        change, inj = SCENARIOS[scen]
        nettx.plain_push(nr, change, inject_at=inj)
    elif tool == "ansible":
        change, inj = SCENARIOS[scen]
        if inj:
            nettx.fire(inj)      # Ansible can't be paused mid-play, so R3 is broken before it starts
        nettx.log(f"=== Ansible playbook push '{change}' ===")
        subprocess.run(["ansible-playbook", "push-change.yml", "-e", f"change={change}"], cwd="ansible")
    else:
        sys.exit(__doc__)
    nettx.log(f"--- {tool} {scen} finished ---")
else:
    sys.exit(__doc__)

"""
Failure injection for the experiments. Runs on the Containerlab host.

kill        freeze the router container (docker pause): control plane, data plane
            and management all stop, like a crashed box
cut_mgmt    drop traffic from this host to the router's management IP (iptables),
            the data plane keeps forwarding, only the controller loses it
"""
import json
import socket
import subprocess


def _sh(cmd):
    return subprocess.run(cmd, shell=True, capture_output=True, text=True)


def container(router):
    return f"clab-nettx-{router}"


def mgmt_ips(router):
    """every address the router's name resolves to. Containerlab gives each node an
    IPv4 AND an IPv6 management address, and clients prefer IPv6, so both get cut."""
    infos = socket.getaddrinfo(container(router), 443, proto=socket.IPPROTO_TCP)
    return sorted({info[4][0] for info in infos})


def _ipt(ip):
    return "ip6tables" if ":" in ip else "iptables"


def kill(router):
    _sh(f"sudo docker pause {container(router)}")


def revive(router):
    _sh(f"sudo docker unpause {container(router)}")


def cut_mgmt(router):
    for ip in mgmt_ips(router):
        _sh(f"sudo {_ipt(ip)} -I OUTPUT -d {ip} -j DROP")


def restore_mgmt(router):
    # remove every copy of the rule, in case a run was interrupted
    for ip in mgmt_ips(router):
        while _sh(f"sudo {_ipt(ip)} -D OUTPUT -d {ip} -j DROP").returncode == 0:
            pass


def clear_stale_sessions(router):
    """A device that died mid-transaction can come back holding a staged (pending)
    EOS config session. NAPALM refuses to open a new one while it exists, so abort it.
    Sessions with a running commit timer are left alone: their timer is the safety net."""
    out = _sh(f'sudo docker exec {container(router)} Cli -p 15 -c "show configuration sessions | json"')
    try:
        sessions = json.loads(out.stdout).get("sessions", {})
    except ValueError:
        return []
    stale = [n for n, s in sessions.items() if s.get("state") == "pending"]
    for n in stale:
        _sh(f'sudo docker exec {container(router)} Cli -p 15 -c "configure session {n} abort"')
    return stale


def heal_all(routers=("R1", "R2", "R3", "R4"), eos=("R1", "R3")):
    for r in routers:
        revive(r)
        restore_mgmt(r)
    cleared = []
    for r in eos:
        cleared += [f"{r}:{n}" for n in clear_stale_sessions(r)]
    return cleared


ACTIONS = {"kill": kill, "mgmt": cut_mgmt}

"""
Measures traffic loss during a change: h1a pings h3a every 0.2 s in the
background, and we count how many replies went missing.
"""
import re
import subprocess

INTERVAL = 0.2
SRC = "clab-nettx-h1a"
DST = "10.0.33.31"   # h3a


def _sh(cmd):
    return subprocess.run(cmd, shell=True, capture_output=True, text=True)


def start():
    _sh(f"sudo docker exec {SRC} pkill ping")
    _sh(f"sudo docker exec -d {SRC} sh -c 'ping -D -i {INTERVAL} -W 1 {DST} > /tmp/probe.log 2>&1'")


def stop():
    """returns (sent, lost, outage_seconds, longest_gap_seconds)"""
    _sh(f"sudo docker exec {SRC} pkill -INT ping")
    out = _sh(f"sudo docker exec {SRC} cat /tmp/probe.log").stdout
    seqs = sorted({int(m) for m in re.findall(r"icmp_seq=(\d+)", out)})
    m = re.search(r"(\d+) packets transmitted", out)
    sent = int(m.group(1)) if m else (seqs[-1] if seqs else 0)
    got = set(seqs)
    lost = [s for s in range(1, sent + 1) if s not in got]
    # longest run of consecutive lost replies
    longest, run, prev = 0, 0, None
    for s in lost:
        run = run + 1 if prev is not None and s == prev + 1 else 1
        longest = max(longest, run)
        prev = s
    return sent, len(lost), round(len(lost) * INTERVAL, 1), round(longest * INTERVAL, 1)

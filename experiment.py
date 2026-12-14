"""
Runs every tool through every failure scenario N times and records:
  - did the network end up half-configured right after the rollout?
  - how much h1a -> h3a traffic was lost (ping every 0.2 s)?
  - how long until the network was consistent AND healthy again (without a human)?

usage: python experiment.py [trials] [tools] [scenarios]
       python experiment.py 3
       python experiment.py 1 nettx,nornir good,invalid
results go to results.csv, full logs to logs/
"""
import csv
import json
import os
import subprocess
import sys
import time

import probe

TRIALS = int(sys.argv[1]) if len(sys.argv) > 1 else 3
TOOLS = sys.argv[2].split(",") if len(sys.argv) > 2 else ["nettx", "nornir", "ansible"]
SCENARIOS = sys.argv[3].split(",") if len(sys.argv) > 3 else ["good", "invalid", "broken", "kill", "mgmt", "crash"]
RECOVERY_LIMIT = 150       # seconds we wait for the network to fix itself
os.makedirs("logs", exist_ok=True)


def run(args, logfile=None):
    p = subprocess.run([sys.executable, "run-demo.py"] + args, capture_output=True, text=True)
    if logfile:
        with open(logfile, "a") as fh:
            fh.write(p.stdout + p.stderr)
    return p.stdout + p.stderr


def check():
    out = run(["check"])
    for line in out.splitlines():
        if line.startswith("SUMMARY "):
            return json.loads(line[8:])
    return {"have": [], "unknown": ["?"], "consistent": False, "healthy": False}


def reset():
    """back to the baseline: heal failures, undo the change, wait until healthy"""
    run(["heal"])
    run(["undo"])
    for _ in range(24):
        s = check()
        if s["healthy"] and s["consistent"] and not s["have"]:
            return True
        time.sleep(5)
    return False


rows_file = "results.csv"
new_file = not os.path.exists(rows_file)
with open(rows_file, "a", newline="") as fh:
    w = csv.writer(fh)
    if new_file:
        w.writerow(["tool", "scenario", "trial", "half_configured", "state_after",
                    "outage_s", "longest_gap_s", "recovered_s", "rollout_s"])
    for scen in SCENARIOS:
        for tool in TOOLS:
            if scen == "crash" and tool != "nettx":
                continue
            for trial in range(1, TRIALS + 1):
                tag = f"{tool}-{scen}-{trial}"
                print(f"\n##### {tag}", flush=True)
                if not reset():
                    print("  baseline not healthy, skipping this trial", flush=True)
                    continue
                log = f"logs/{tag}.log"
                probe.start()
                t0 = time.time()
                run([tool, scen], log)
                rollout = time.time() - t0
                run(["heal"], log)          # the failure gets fixed by the operator

                first = check()
                half = not first["unknown"] and len(first["have"]) not in (0, 4)
                state_after = ("half (" + ",".join(first["have"]) + ")") if half else \
                              ("new" if len(first["have"]) == 4 else "old" if not first["unknown"] else "unknown")
                recovered = None
                t1 = time.time()
                s = first
                while time.time() - t1 < RECOVERY_LIMIT:
                    if s["consistent"] and s["healthy"]:
                        recovered = round(time.time() - t1, 1)
                        break
                    time.sleep(5)
                    s = check()
                sent, lost, outage, gap = probe.stop()
                print(f"  half={half} state={state_after} outage={outage}s "
                      f"recovered={recovered if recovered is not None else 'NO'} rollout={rollout:.1f}s", flush=True)
                w.writerow([tool, scen, trial, half, state_after, outage, gap,
                            recovered if recovered is not None else "", f"{rollout:.1f}"])
                fh.flush()

reset()
print("\ndone, see results.csv")

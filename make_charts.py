"""
Turns results.csv into the chart for the results slide.
usage: python make_charts.py [results.csv] [out.png]
"""
import csv
import sys
from collections import defaultdict

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

src = sys.argv[1] if len(sys.argv) > 1 else "results.csv"
out = sys.argv[2] if len(sys.argv) > 2 else "recovery.png"
LIMIT = 150
TOOLS = [("nettx", "nettx", "#257de0"), ("nornir", "Plain Nornir", "#f47230"), ("ansible", "Ansible", "#00b894")]
SCEN = [("invalid", "R4 rejects config"), ("broken", "Wrong port shut"), ("kill", "R3 dies"),
        ("mgmt", "R3 mgmt cut")]
# the crash case is left out: right after the crash every router is on the new config,
# unconfirmed, so the check reads it as consistent and healthy; the revert itself is shown
# by the separate crash run (state OLD everywhere after the 60 s timers)

rows = list(csv.DictReader(open(src)))
rec = defaultdict(list)        # (tool, scen) -> recovered seconds or None
half = defaultdict(list)
for r in rows:
    rec[(r["tool"], r["scenario"])].append(float(r["recovered_s"]) if r["recovered_s"] else None)
    half[(r["tool"], r["scenario"])].append(r["half_configured"] == "True")

# summary table on stdout
print(f"{'scenario':10} {'tool':8} {'n':>2} {'half%':>6} {'recovered(avg s)':>17} {'never':>6}")
for s, _ in [("good", "")] + SCEN + [("crash", "")]:
    for t, _, _ in TOOLS:
        v = rec.get((t, s))
        if not v:
            continue
        ok = [x for x in v if x is not None]
        hp = 100 * sum(half[(t, s)]) / len(v)
        avg = f"{sum(ok)/len(ok):.1f}" if ok else "-"
        print(f"{s:10} {t:8} {len(v):>2} {hp:>5.0f}% {avg:>17} {len(v)-len(ok):>6}")

fig, ax = plt.subplots(figsize=(8, 4.2), dpi=200)
fig.patch.set_facecolor("white")
h = 0.26
ylabels = []
for i, (s, label) in enumerate(SCEN):
    ylabels.append(label)
    present = [(t, n, c) for t, n, c in TOOLS if rec.get((t, s))]
    for j, (t, name, color) in enumerate(TOOLS):
        v = rec.get((t, s))
        if not v:
            continue
        y = i + (j - 1) * h
        ok = [x for x in v if x is not None]
        if len(ok) == len(v):
            val = sum(ok) / len(ok)
            ax.barh(y, val, height=h - 0.04, color=color, edgecolor="white", linewidth=1)
            ax.text(val + 2, y, f"{val:.0f} s", va="center", fontsize=7, color="#333")
        else:
            ax.barh(y, LIMIT, height=h - 0.04, color="white", edgecolor=color, hatch="////", linewidth=1)
            ax.text(LIMIT + 2, y, "never", va="center", fontsize=7, color="#333")
ax.set_yticks(range(len(SCEN)))
ax.set_yticklabels(ylabels, fontsize=8)
ax.invert_yaxis()
ax.set_xlim(0, LIMIT + 25)
ax.set_xlabel(f"seconds after the tool finished until all routers agree and the network is healthy (watched for {LIMIT} s)", fontsize=7.5, color="#555")
for sp in ("top", "right"):
    ax.spines[sp].set_visible(False)
for sp in ("left", "bottom"):
    ax.spines[sp].set_color("#bbb")
ax.tick_params(colors="#555", labelsize=7.5)
ax.grid(axis="x", color="#eee", linewidth=0.6)
ax.set_axisbelow(True)
handles = [plt.Rectangle((0, 0), 1, 1, color=c) for _, _, c in TOOLS]
ax.legend(handles, [n for _, n, _ in TOOLS], loc="lower right", bbox_to_anchor=(1.0, 1.0), ncol=3, fontsize=7.5, frameon=False)
ax.set_title("Time to a consistent, healthy network after each failure", fontsize=10, loc="left", color="#111")
fig.text(0.01, 0.01, "Hatched = still half-configured or broken when we stopped watching. 1 trial per case.",
         fontsize=6.5, color="#666")
fig.tight_layout(rect=(0, 0.03, 1, 1))
fig.savefig(out)
print("wrote", out)

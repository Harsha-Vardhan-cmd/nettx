# nettx: all-or-nothing network changes across vendors

[![Watch the 2 minute explainer](docs/video-thumb.png)](docs/nettx-explainer.mp4)

nettx pushes one configuration change to routers from two vendors, Arista cEOS and Nokia SR Linux, as a single transaction. Either every router ends up with the change, or none of them do.

I built it as my final project for ENPM818F (Network Automation) at the University of Maryland. It runs on a Containerlab network and is written in Python on top of Nornir and NAPALM.

## The problem

Most network automation pushes a change one device at a time. Nornir and Ansible both work this way. If the third router of four fails, the first two keep their new config and the tool just reports a failed host. Cleaning up is left to a person, and until someone does, the network is half-configured.

I hit this on my own lab: one SR Linux router rejected a typo, and the plain Nornir push and the Ansible playbook both left three routers changed and one unchanged.

## The idea: two-phase commit for routers

Databases solved this a long time ago with two-phase commit. Every router already has the building block, a "safe commit" with a revert timer (Arista `commit timer`, SR Linux `commit confirmed`). On their own, those timers only protect one box. nettx ties them together across the whole network.

```mermaid
flowchart LR
    A[PREPARE<br/>stage + validate<br/>on every router] -->|all OK| B[COMMIT<br/>one router at a time<br/>with a revert timer]
    A -->|any router rejects| X[ABORT<br/>discard everywhere<br/>nothing changed]
    B -->|check after each step OK| C[VERIFY<br/>OSPF on all routers<br/>12 host-pair policy pings]
    B -->|step check fails| R[ROLLBACK<br/>every committed router]
    C -->|all good| D[CONFIRM<br/>on every router]
    C -->|problem| R
    B -.->|controller dies| T[nobody confirms:<br/>every router reverts<br/>on its own timer]
```

1. **Prepare.** Stage the change on every router and let each one validate it (an EOS config session, an SR Linux candidate checked against its YANG model). If any router rejects it, everything staged is discarded and no router changes.
2. **Commit.** Commit one router at a time with a revert timer. Core routers go first and edge routers last, an ordering idea I took from Snowcap (Schneider et al., SIGCOMM 2021). After each step a quick check runs (OSPF neighbours and two pings), and if it fails, every committed router is rolled back.
3. **Verify.** After the last router, a full check: OSPF full on every router and all 12 host-pair directions match the ACL policy.
4. **Decide.** If every router still answers, confirm everywhere. If the controller dies before this step, nobody confirms, and each router reverts on its own when its timer runs out.

## Results

I ran every tool against every failure on the same lab (16 runs, one trial each).

| After a failure | Plain Nornir | Ansible | nettx |
|---|---|---|---|
| Left half-configured | 3 of 4 | 3 of 4 | 0 of 4 |
| Still wrong 150 s later | 4 of 4 | 4 of 4 | 0 of 4 |
| Time for a normal change | 1.8 s | 4.7 s | 59 s |

The failures were: one router rejects its config, a valid config that shuts the wrong port, a router frozen mid-change (`docker pause`), and the management link to a router cut mid-change. I also killed the controller itself before it confirmed: all four routers reverted on their own and the network checked out healthy.

![Time to a consistent, healthy network after each failure](docs/recovery-chart.png)

The cost is speed. A normal change takes about a minute instead of two seconds, mostly waiting for OSPF to settle after each step, and there is a window where the change is live but not yet confirmed.

## The lab

![lab](docs/topology.png)

Containerlab topology in `lab/nettx-topology.yml`: R1, R3 and both switches are Arista cEOS 4.36.2F, R2 and R4 are Nokia SR Linux 26.7.2, all in one OSPF area 0 ring, with four network-multitool hosts and ACLs on R1 and R3 that block two host pairs. NAPALM talks to cEOS over eAPI and to SR Linux over JSON-RPC.

## Running it

You need Containerlab with the cEOS and SR Linux images, and Python 3.11.

```bash
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
sudo containerlab deploy -t lab/nettx-topology.yml
python baseline-deploy.py          # baseline config + ACLs
python run-demo.py check           # OLD config everywhere, OSPF full, ACL policy holds
```

Then any scenario:

```bash
python run-demo.py nettx good          # normal change through nettx
python run-demo.py nornir invalid      # plain Nornir push, R4 rejects its part
python run-demo.py ansible invalid     # same with the Ansible playbook
python run-demo.py nettx invalid       # nettx aborts in prepare
python run-demo.py nettx broken        # valid config that shuts the wrong port on R3
python run-demo.py nettx kill          # R3 frozen (docker pause) before its commit
python run-demo.py nettx mgmt          # controller cut off from R3 (iptables)
python run-demo.py nettx crash         # controller exits before confirming (60 s timers)
python run-demo.py state | check | undo | heal
python experiment.py 1                 # every tool x every scenario, writes results.csv
python make_charts.py results.csv docs/recovery-chart.png
```

`heal` unpauses routers, removes the iptables rules and aborts any staged session a router was left holding after it died mid-transaction.

**Ansible credentials.** The Ansible baseline keeps its credentials in Ansible Vault, and the vault password is not in this repo. To run the Ansible scenarios, write your own password to `ansible/.vault-pass` and recreate the two vault files with `ansible-vault create`, using `vault_eos_password` and `vault_srlinux_password` (the lab images' default passwords). The Nornir side reads the same defaults from `inventory/groups.yaml`.

## Files

| File | What it is |
|---|---|
| `nettx.py` | the transaction coordinator, the plain Nornir push and the network checks |
| `run-demo.py` | command line for the demo |
| `inject.py` | failure injection (freeze a router, cut its management link) and heal |
| `probe.py` | ping probe from h1a to h3a every 0.2 s, to measure outages |
| `experiment.py` | runs every tool against every scenario and writes `results.csv` |
| `make_charts.py` | turns `results.csv` into the recovery chart |
| `changes/` | the change sets: good, invalid, broken, undo |
| `ansible/` | the Ansible baseline (playbook, inventory, vaulted credentials) |
| `inventory/`, `config.yaml`, `templates/`, `baseline-deploy.py` | Nornir inventory and the baseline config |
| `results.csv`, `experiment-out.txt`, `logs/` | raw experiment results |
| `screenshots/` | terminal output of every run |
| `docs/` | slides (PDF), chart, explainer video |

## Limits

- One trial per case, on one small topology (4 routers, not 400).
- The change is live but unconfirmed while the network is being checked.
- A check only catches what it tests. A change that breaks something the checks don't look at will be confirmed.
- Rolling back after a confirm relies on the startup config (cEOS) and checkpoints (SR Linux).

## Related work

Schneider, Birkner and Vanbever, "Snowcap: Synthesizing Network-Wide Configuration Updates", SIGCOMM 2021. Snowcap finds an order of updates so the network never breaks in between. It solves ordering; nettx solves atomicity, all routers or none, even when something fails. A Snowcap-style order could replace my fixed core-first order.

## Author

Harsha Vardhan, M.Eng. Cybersecurity, University of Maryland. [GitHub](https://github.com/Harsha-Vardhan-cmd)

Licensed under the MIT License.

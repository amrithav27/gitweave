# Radicle-Inspired Peer-to-Peer Code Collaboration

**gitweave**: a decentralized peer-to-peer Git collaboration and replication system.

Radicle-style replication built on Git's own object store and transport:
Ed25519 peer identities (`did:key`), per-peer namespaces with signed refs,
gossip plus anti-entropy, and a canonical branch derived from delegates' heads.

Team 39: Amritha Vinod (2023101075), Korlapati Keerthana (2023101121)

## Contents

1. [Setup](#1-setup)
2. [See it work in five minutes](#2-see-it-work-in-five-minutes)
3. [Using the CLI](#3-using-the-cli)
4. [Replicating the results](#4-replicating-the-results)
5. [Repository layout](#5-repository-layout)

## 1. Setup

Requires Linux, Python ≥ 3.12 and Git ≥ 2.40. No root and no GPU. Tested with
Python 3.12.13 / Git 2.43.0 (laptop) and Python 3.12.16 / Git 2.43.0 (cluster).

```bash
git clone https://github.com/amrithav27/gitweave.git && cd gitweave
python3.12 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"          # the `gw` command, cryptography, pytest
pip install matplotlib pandas    # only needed to regenerate figures
pytest                           # 37 tests, about 30 s
```

## 2. See it work in five minutes

```bash
gw lab                           # then open http://127.0.0.1:8090/
```

The lab starts real peers on this machine (each one a `gw node` process with its
own key, storage and ports) and drives them from the browser:

- **Guided demo**: two delegates diverge while offline, reconnect, the divergence is
  detected, one merges, everyone converges. Tick "make the edits conflict" to resolve
  a real Git conflict by hand.
- **Playground**: add peers, take them offline, commit, push, sync, merge, change
  fanout / announcement loss / anti-entropy interval, and watch the network, the
  per-peer repository state and the commit graph update.
- **Experiments**: run any experiment with small settings and see live output and
  mean ± std. These runs write to `scratch/lab/results/`, never to `results/`.

Sandbox peers live in `scratch/lab/` and stop when you stop the lab (Ctrl-C).
A terminal-only version of the demo: `python -m experiments.demo` (press Enter
between steps; serves alice's node page on port 8080).

## 3. Using the CLI

Each peer is a profile directory (`--home`, or `GW_HOME`; default `~/.gitweave/default`).

```bash
# Alice creates a repository from an existing Git working copy
gw --home ~/gw-alice id init --alias alice --gossip-port 8770 --git-port 9418
gw --home ~/gw-alice id show                       # prints her seed entry
gw --home ~/gw-alice repo init ./myproject --name myproject      # prints rad:z...
gw --home ~/gw-alice node start                    # keep running

# Bob joins
gw --home ~/gw-bob id init --alias bob --gossip-port 8771 --git-port 9419
gw --home ~/gw-bob seed add <alice's seed entry>
gw --home ~/gw-bob repo clone rad:z... ./bobwork
gw --home ~/gw-bob node start

# Work as usual, then publish to your own namespace and announce
git -C ./bobwork commit -am "..."
gw --home ~/gw-bob push ./bobwork
gw --home ~/gw-bob status        # namespaces, canonical head, divergence
gw --home ~/gw-bob track ./bobwork   # a remote peer-xxxxxxxx/* per namespace, for merging
gw --home ~/gw-bob sync          # one anti-entropy round now
gw --home ~/gw-bob web           # this node's page on http://127.0.0.1:8080/
```

| Command | What it does |
|---|---|
| `id init` / `id show` | create / print this peer's Ed25519 identity (`did:key:z6Mk…`) |
| `seed add <entry>` | add a well-known peer to bootstrap from |
| `repo init <dir>` | turn a Git working copy into a gitweave repo (`--delegate`, `--threshold`) |
| `repo clone <rid> <dir>` | follow, fetch, verify, check out the canonical branch |
| `follow` / `unfollow <rid>` | choose which repositories this peer replicates |
| `push <dir>` | copy branches into your namespace, sign a sigrefs record, announce |
| `track <dir>` | add one Git remote per peer namespace (then `git merge` as usual) |
| `sync` | anti-entropy round with every known peer |
| `status [--json]` | namespaces, verification, canonical head, divergence |
| `node start` / `stop` / `status` | run the gossip node and git daemon |
| `web`, `lab` | one node's page; the multi-peer lab |

Co-maintainers: `gw repo init ./myproject --name myproject --delegate <alice did>
--delegate <bob did> --threshold 1`. Resolving a divergence is plain Git: `gw track`,
`git merge peer-xxxxxxxx/main`, then `gw push`.

**Across two machines.** Set `--host` to each machine's LAN address in `id init` (it is
both the listen and the advertised address), open the gossip and git ports, and add each
other with `gw seed add`. Measure convergence times on one machine's clock only
(see `gitweave/metrics/timing.py`).

## 4. Replicating the results

Every number in `docs/REPORT.md` comes from
`results/summary_*.csv`, which `experiments/plot.py` computes from the raw per-run CSVs
in `results/`. Each configuration runs seeds 0–4; tables report mean ± standard deviation.

### 4.1 Everything, on a SLURM cluster (how the reported numbers were produced)

```bash
sbatch run_rce.sh                # from the repository root; add -A/-p if your cluster needs them
squeue -u $USER
tail -f logs/gitweave_<jobid>.out
```

`run_rce.sh` asks for 4 nodes (1 task each, 2 CPUs, 4 GB), finds Python ≥ 3.12
(`.venv`, or a conda env named `gitweave`, or `PYTHON=/path/to/python3.12`), deletes the
old raw CSVs, runs every experiment, then `plot.py`. The reported run (job 142746,
`logs/gitweave_142746.out`) took about 70 minutes.

Where things ran: exp6 uses all four nodes. **Every other experiment runs on the first
node only, with all peers on localhost**, so its times measure protocol work, not network
latency. exp6 coordinates through the shared filesystem, so the repository must sit on a
filesystem every node can see.

### 4.2 One experiment at a time, on any Linux machine

Each command appends one CSV row per run. **Delete the matching CSV first**, or rows from
the old run stay in the average.

| Requirement | Command | Raw CSV → summary | Figure |
|---|---|---|---|
| R-EXP-1 divergence | `python -m experiments.exp1_divergence` and again with `--conflict` | `exp1_divergence.csv` → `summary_exp1.csv` | `exp1_divergence.png` |
| R-EXP-2 incremental vs full | `python -m experiments.exp2_incremental` | `exp2_incremental.csv` → `summary_exp2.csv` | `exp2_incremental.png` |
| R-EXP-3 gossip vs seed-only | `python -m experiments.exp3_gossip_scaling` | `exp3_gossip_scaling.csv`, `exp3_arrivals.csv` → `summary_exp3.csv`, `summary_exp3_tail.csv` | `exp3_gossip_scaling.png`, `exp3_tail.png` |
| R-EXP-4 anti-entropy | `python -m experiments.exp4_antientropy` | `exp4_antientropy.csv` → `summary_exp4.csv` | `exp4_antientropy.png` |
| R-EXP-6 multi-node | `srun --nodes=4 --ntasks=4 --ntasks-per-node=1 python -m experiments.exp6_multinode` (and `--conflict`) | `exp6_multinode.csv` → `summary_exp6.csv` | `exp6_multinode.png` |
| R-EXP-7 security | `python -m experiments.exp7_security` | `exp7_security.csv` → `summary_exp7.csv` | `exp7_security.png` |
| R-EXP-8 overhead | `python -m experiments.exp8_overhead` | `exp8_overhead.csv` → `summary_exp8.csv` | `exp8_overhead.png` |
| NFR-7 resources | `python -m experiments.exp_resources` | `exp_resources.csv` | – |
| all of the above | `python -m experiments.plot` | every `summary_*.csv` | every PNG in `figures/` |

Every script takes `--help`. Useful options: `--seeds 0 1 2 3 4`, `--out <csv>`;
exp3 `--n 4 8 16 32 64 --fanout 2 3 --antientropy 10`; exp4 `--drop 0 0.25 0.5 0.75 1
--antientropy 2`; exp2 `--history 10 100 500 --k 1 10 50`.

**Quick smoke test** (one seed, small sizes; 25 s on the laptop; not a result):

```bash
mkdir -p scratch/smoke
python -m experiments.exp2_incremental  --seeds 0 --history 10 --k 1   --out scratch/smoke/exp2.csv
python -m experiments.exp4_antientropy  --seeds 0 --drop 0 1           --out scratch/smoke/exp4.csv
python -m experiments.exp7_security     --seeds 0                      --out scratch/smoke/exp7.csv
```

### 4.3 What to expect

Bytes (exp2, exp7, exp8 sizes) should match closely on any machine. Times depend on the
machine and load; compare shapes (incremental bytes track *k*, not history; every drop rate
converges; every attack is rejected), not absolute seconds. Each script prints its rows as
it goes; `results/summary_*.csv` has an `n_runs` column so you can check every
configuration got its 5 seeds.

## 5. Repository layout

```
gitweave/            identity, project (identity doc), storage, sigrefs, canonical,
                     policy, workcopy, cli
  replication/       git daemon / upload-pack serving; compare-fetch-verify-promote
  gossip/            messages, peer table, node, anti-entropy
  metrics/           counting proxy, event log
  web/               gw web (one node) and gw lab (sandbox + experiment runner)
experiments/         harness, exp1-4, exp6-8, exp_resources, plot, demo
tests/               pytest (37 tests)
results/             raw per-run CSVs and summary_*.csv (the source of every reported number)
figures/             PNGs generated by experiments/plot.py
logs/                SLURM output of the reported cluster run
run_rce.sh           SLURM job that runs every experiment
docs/                REQUIREMENTS.md, Status.md, design.md, REPORT.md,
```

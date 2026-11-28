# gitweave
A Decentralized Peer-to-Peer Git Collaboration and Replication System

Radicle-style replication built on Git's own object store and transport:
Ed25519 peer identities (`did:key`), per-peer namespaces with signed refs,
gossip plus anti-entropy, and a canonical branch derived from delegates' heads.

## Setup

Requires Python ≥ 3.12 and Git ≥ 2.40.

```bash
pip install -e ".[dev]"      # installs the `gw` command, cryptography, pytest
pytest                       # 30 tests, ~20 s
```

## Using it

Each peer is a profile directory (`--home`, or `GW_HOME`; default `~/.gitweave/default`).

```bash
# Alice
gw --home ~/gw-alice id init --alias alice --gossip-port 8770 --git-port 9418
gw --home ~/gw-alice id show                  # prints her seed_entry
gw --home ~/gw-alice repo init ./myproject --name myproject     # prints rad:z...
gw --home ~/gw-alice node start               # keep running

# Bob
gw --home ~/gw-bob id init --alias bob --gossip-port 8771 --git-port 9419
gw --home ~/gw-bob seed add <alice's seed_entry>
gw --home ~/gw-bob repo clone rad:z... ./bobwork
gw --home ~/gw-bob node start

# Work as usual, then publish to your namespace and announce:
git -C ./bobwork commit -am "..."
gw --home ~/gw-bob push ./bobwork
gw --home ~/gw-bob status                     # namespaces, canonical head, divergence
gw --home ~/gw-bob track ./bobwork            # remotes peer-xxxxxxxx/* for every namespace
gw --home ~/gw-bob web --port 8080            # local web UI
```

To make Bob a co-maintainer, Alice initialises with
`--delegate <alice did> --delegate <bob did> --threshold 1`.

### Across two machines

Set `--host` to each machine's LAN address in `id init` (it is both the listen
and the advertised address), open the gossip and git ports in the firewall,
and add each other with `gw seed add`. Cross-host convergence times must be
measured on one machine's clock only (see `gitweave/metrics/timing.py`).

## Experiments

```bash
python -m experiments.exp1_divergence             # R-EXP-1 (add --conflict for the conflict case)
python -m experiments.exp2_incremental            # R-EXP-2
python -m experiments.exp3_gossip_scaling         # R-EXP-3
python -m experiments.exp4_antientropy            # R-EXP-4
python -m experiments.exp7_security               # R-EXP-7
python -m experiments.exp8_overhead               # R-EXP-8
python -m experiments.exp_resources               # NFR-7
sbatch run_rce.sh                                 # R-EXP-1..8 on SLURM (exp6 across 4 nodes)
python -m experiments.plot                        # summaries -> results/, figures -> figures/
python -m experiments.demo                        # step-by-step live demo with web UI
```

Each experiment runs seeds 0-4 by default and appends one CSV row per run to
`results/`. Delete a CSV before re-running a configuration, otherwise rows are
duplicated. Experiments 1-5 run on one machine over localhost; `exp6_multinode`
runs across 4 SLURM nodes.

## Layout

```
gitweave/            identity, project (identity doc), storage, sigrefs, canonical,
                     policy, workcopy, cli
  replication/       git daemon / upload-pack serving; compare-fetch-verify-promote
  gossip/            messages, peer table, node, anti-entropy
  metrics/           counting proxy, event log
  web/               gw web: JSON API + static page
experiments/         harness + exp1-4, exp6-8, exp_resources + plot + demo
tests/               pytest
docs/                REQUIREMENTS.md, Status.md, design.md, REPORT.md
```

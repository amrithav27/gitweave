# Radicle-Inspired Peer-to-Peer Code Collaboration (gitweave) — Final Project Report

**Team 39:** Amritha Vinod (2023101075), Korlapati Keerthana (2023101121)

---

## 1. Architecture & Requirements Coverage

`gitweave` is a peer-to-peer Git repository replication and collaboration system modelled on Radicle (see [REQUIREMENTS.md](REQUIREMENTS.md) and [design.md](design.md)). It reuses Git's content-addressed object store and `git://` transfer (`git upload-pack`, `git fetch`, `git merge-base`) while adding:

- **Identity & Namespaces (`R-ID-1..4`, `R-NS-1..4`):** Each peer holds an Ed25519 keypair (`did:key:z6Mk...`), and its refs live under `refs/namespaces/<nid>/...`, described by a chained, signed refs record (`refs/rad/sigrefs`). Repository identity documents (`refs/rad/id`) define `delegates`, `threshold` ($t$), and `defaultBranch`, with content-addressed `rad:` RIDs.
- **Replication & Post-Fetch Verification (`R-REP-1..5`, `FR-10`):** Pull-only fetching via `git fetch` into `refs/gw-staging/<nid>/`. `fetch.promote()` verifies the Ed25519 signature, requires the sigrefs record to descend from the held record (no rollback), checks tip object presence, and verifies full DAG connectivity (`gitutil.check_connectivity`) before promoting.
- **Discovery, Gossip & Anti-Entropy (`R-DISC-1..2`, `R-GOS-0..5`, `R-POL-1..2`):** Peers exchange signed JSON `node`, `inventory`, and `refs` announcements over plain TCP (separate from `git://` transfer), filter by `Policy` (`all` or `delegates`), and run periodic `digest` anti-entropy exchanges to repair lost announcements.
- **Canonical-Branch Governance & Conflict Resolution (`R-CAN-1..4`, `R-CON-1..3`):** `refs/heads/<defaultBranch>` is never written directly; it is recomputed as the newest commit with $\ge t$ delegate votes. Divergence is detected and held at the merge-base until a maintainer merges in a working copy and pushes.
- **Tooling & Measurement (`R-CLI-1`, `R-UI-1..5`, `R-MET-1..3`):** `gw` CLI, local web status UI (`gw web`), byte-counting TCP proxy (`CountingProxy`) for Git wire bytes, and per-node JSONL event logs.

**Verification:** All **34/34** unit, integration, adversarial, and partition tests in `tests/` (`pytest`) pass. Full requirement status is tracked in [Status.md](Status.md).

---

## 2. Experimental Evaluation

All experiments were executed on the **RCE SLURM cluster** across **5 seeds (`0–4`)** per configuration (`mean ± std` reported from `results/summary_*.csv`).

### 2.1 Divergence and Reconciliation (`R-EXP-1`, `exp1_divergence`)

Two delegates ($t = 1$, history $H = 50$, $K = 5$ offline commits each) + 2 followers:

| Case | Detect (s) | Merge converge (s) | Fast-forward converge (s) | Detect Git (B) | Detect Gossip (B) |
| --- | --- | --- | --- | --- | --- |
| Disjoint edits (`conflict=0`) | $0.831 \pm 0.042$ | $0.407 \pm 0.005$ | $0.319 \pm 0.016$ | $24{,}617 \pm 10$ | $20{,}839 \pm 0$ |
| Conflicting edits (`conflict=1`) | $0.824 \pm 0.024$ | $0.413 \pm 0.004$ | $0.305 \pm 0.008$ | $25{,}310 \pm 15$ | $20{,}818 \pm 28$ |

![Divergence and reconciliation](../figures/exp1_divergence.png)

Both disjoint and conflicting partitions are detected in ~0.83 s and converge after merge in ~0.41 s with no lost work.

### 2.2 Incremental vs. Full Transfer (`R-EXP-2`, `exp2_incremental`)

Comparing incremental fetch of $K$ new commits against a fresh `gitweave` clone (`full_after`) and a plain `git clone` baseline (`plain_clone`):

| History $H$ | New $K$ | Incremental (B) | `gitweave` Full $H+K$ (B) | Plain `git clone` $H+K$ (B) |
| --- | --- | --- | --- | --- |
| 10 | 1 | $5{,}851 \pm 693$ | $19{,}408 \pm 72$ | $17{,}048 \pm 75$ |
| 100 | 1 | $5{,}538 \pm 6$ | $154{,}694 \pm 172$ | $152{,}406 \pm 157$ |
| 500 | 1 | $5{,}542 \pm 4$ | $893{,}028 \pm 44{,}176$ | $915{,}650 \pm 31{,}053$ |
| 500 | 10 | $19{,}669 \pm 106$ | $854{,}511 \pm 43{,}160$ | $920{,}777 \pm 65{,}401$ |
| 500 | 50 | $81{,}109 \pm 187$ | $890{,}395 \pm 19{,}530$ | $983{,}398 \pm 51{,}834$ |

![Incremental vs full transfer](../figures/exp2_incremental.png)

Incremental bytes track $K$ (~5.5 KB for $K=1$, ~19.7 KB for $K=10$, ~81.1 KB for $K=50$) rather than repository history $H$ (`NFR-1`).

### 2.3 Gossip vs. Seed-Only Scaling & Arrival Tail (`R-EXP-3`, `NFR-2`, `NFR-3`, `exp3_gossip_scaling`)

Scaling from $N = 4$ to $N = 64$ peers (anti-entropy interval $10\text{ s}$):

| Mode | $N=4$ $t_{100}$ (s) | $N=8$ $t_{100}$ (s) | $N=16$ $t_{100}$ (s) | $N=32$ $t_{100}$ (s) | $N=64$ $t_{100}$ (s) | $N=64$ Gossip (KiB) |
| --- | --- | --- | --- | --- | --- | --- |
| `seed-only (star)` | $0.439 \pm 0.012$ | $0.702 \pm 0.098$ | $1.038 \pm 0.025$ | $1.981 \pm 0.047$ | $4.186 \pm 0.134$ | $34.8 \pm 0.6$ |
| `gossip, fanout 2` | $0.450 \pm 0.032$ | $8.643 \pm 4.339$ | $17.748 \pm 2.532$ | $21.563 \pm 6.778$ | $25.666 \pm 6.556$ | $112.9 \pm 16.7$ |
| `gossip, fanout 3` | $0.301 \pm 0.045$ | $3.933 \pm 4.191$ | $12.464 \pm 4.995$ | $17.327 \pm 3.706$ | $25.848 \pm 7.458$ | $139.3 \pm 18.8$ |

![Gossip vs seed-only scaling](../figures/exp3_gossip_scaling.png)

Per-peer arrival logs (`results/exp3_arrivals.csv`) explain the `t100` tail: at $N = 16$, peers reached via `refs` gossip converge in mean $1.32\text{ s}$ (`fanout 3`, 50/75 deliveries) and $2.84\text{ s}$ (`fanout 2`, 33/75 deliveries), while the remaining peers missed by small-fanout forwarding are repaired by the $10\text{ s}$ anti-entropy `digest` cycle (mean $9.12\text{–}9.80\text{ s}$).

![Per-peer arrival CDF](../figures/exp3_tail.png)

### 2.4 Anti-Entropy Under Announcement Loss (`R-EXP-4`, `NFR-4`, `exp4_antientropy`)

With $N = 8$, fan-out $3$, and anti-entropy interval $2.0\text{ s}$:

| Drop rate | $t_{50}$ (s) | $t_{100}$ (s) |
| --- | --- | --- |
| 0.00 | $0.576 \pm 0.078$ | $1.430 \pm 0.884$ |
| 0.25 | $0.571 \pm 0.041$ | $1.230 \pm 0.355$ |
| 0.50 | $0.591 \pm 0.140$ | $1.009 \pm 0.261$ |
| 0.75 | $1.402 \pm 0.874$ | $2.360 \pm 1.078$ |
| 1.00 | $2.366 \pm 0.493$ | $4.687 \pm 1.143$ |

![Recovery by anti-entropy](../figures/exp4_antientropy.png)

Even at $100\%$ announcement loss, all peers converge within ~4.69 s via periodic anti-entropy digest exchange.

### 2.5 Multi-Node Cluster Run (`R-EXP-6`, `exp6_multinode`)

Running 4 peers across 4 separate RCE SLURM compute nodes (`srun --nodes=4 --ntasks=4 --ntasks-per-node=1`):

| Case | Detect (s) | Merge converge (s) | Fast-forward converge (s) | Detect Git (B) | Detect Gossip (B) |
| --- | --- | --- | --- | --- | --- |
| Disjoint (`conflict=0`) | $8.673 \pm 12.562$ | $0.645 \pm 0.078$ | $27.449 \pm 0.768$ | $25{,}391 \pm 159$ | $17{,}162 \pm 7{,}102$ |
| Conflicting (`conflict=1`) | $3.362 \pm 0.528$ | $0.713 \pm 0.116$ | $27.173 \pm 0.382$ | $25{,}964 \pm 130$ | $17{,}898 \pm 1{,}953$ |

![Multi-node divergence and reconciliation](../figures/exp6_multinode.png)

### 2.6 Security Matrix (`R-EXP-7`, `NFR-5`, `NFR-6`, `exp7_security`)

| Attack | Rejected | Repo & Canonical Intact | `git fsck --full` | Time (ms) | Wire Bytes |
| --- | --- | --- | --- | --- | --- |
| `forged` (wrong key) | 100% (5/5) | 100% (5/5) | 100% (5/5) | $226.2 \pm 4.9$ | $2{,}554 \pm 1$ |
| `tampered` (modified refs) | 100% (5/5) | 100% (5/5) | 100% (5/5) | $221.8 \pm 5.4$ | $2{,}509 \pm 1$ |
| `rollback` (older record) | 100% (5/5) | 100% (5/5) | 100% (5/5) | $72.2 \pm 1.3$ | $913 \pm 1$ |
| `non_maintainer` (non-delegate) | 100% (5/5) | 100% (5/5) | 100% (5/5) | $236.2 \pm 15.9$ | $1{,}165 \pm 1$ |
| `gossip_replay` (old/dup msg) | 100% (5/5) | 100% (5/5) | 100% (5/5) | $4.0 \pm 0.3$ | $334 \pm 0$ |
| `truncated_pack` (broken fetch) | 100% (5/5) | 100% (5/5) | 100% (5/5) | $2.6 \pm 0.1$ | $0 \pm 0$ |

![Security matrix](../figures/exp7_security.png)

### 2.7 Sigrefs Overhead & Node Resources (`R-EXP-8`, `NFR-7`, `exp8_overhead`, `exp_resources`)

- **Sigrefs overhead (`exp8_overhead`):** Across 3–52 signed refs, Ed25519 signing takes $0.084\text{–}0.095\text{ ms}$, full `sigrefs.publish` (including Git object/ref writes) takes $25.4\text{–}37.2\text{ ms}$, and full `verify_record` takes $7.15\text{–}7.31\text{ ms}$. The `refs` blob grows linearly from $172\text{ B}$ (3 refs) to $3{,}210\text{ B}$ (52 refs), with a fixed $64\text{ B}$ Ed25519 signature.
- **Idle node resources (`exp_resources`):** One idle `gw node start` process uses **$29.29\text{ MiB}$** mean RSS (< 100 MB target) and **$0.00\%$** CPU.

![Sigrefs overhead](../figures/exp8_overhead.png)

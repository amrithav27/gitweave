# gitweave — Final Project Report

**Team 39:** Amritha Vinod (2023101075), Korlapati Keerthana (2023101121)

## 1. System Overview

`gitweave` is a peer-to-peer Git repository replication and collaboration system modelled on Radicle. It reuses Git's content-addressed object store and `git://` transfer (`git upload-pack` / `git fetch` / `git merge-base`) while adding:

- **Identity & Namespaces:** Each peer holds an Ed25519 key (`did:key`), and its refs live under `refs/namespaces/<nid>/...`, described by a chained, signed refs record (`refs/rad/sigrefs`).
- **Verified Replication & Selective Following:** Peers fetch only repositories allowed by their `Policy` (`all` or `delegates`) into staging (`refs/gw-staging/<nid>/`), verify the Ed25519 signature, check that the record extends the previous one (no rollback), and verify all signed object IDs arrived before promoting.
- **Canonical-Branch Governance & Divergence:** The repository identity document (`refs/rad/id`) lists maintainers (delegates) and threshold $t$. `refs/heads/<defaultBranch>` is never written directly; it is recomputed as the newest commit with $\ge t$ delegate votes. If delegates diverge, canonical is held at their merge-base until a maintainer merges and peers converge.
- **Gossip & Anti-Entropy:** Peers exchange signed JSON announcements (`node`, `inventory`, `refs`) over plain TCP (separate from Git's transfer) and run periodic anti-entropy `digest` exchanges to repair dropped announcements.
- **Tooling & Measurement:** `gw` CLI, local web status UI (`gw web`), byte-counting TCP proxy (`CountingProxy`) for Git wire bytes, and per-node event logs.

**Known limits:** No key revocation, Sybil resistance, or transport encryption.

**Verification:** All **30/30** tests in `tests/` (`pytest`) pass (`test_identity`, `test_sigrefs`, `test_canonical`, `test_replication`, `test_divergence`, `test_gossip`, `test_storage`).

---

## 2. Experimental Evaluation

All experiments were executed on the RCE SLURM cluster across **5 seeds (`0–4`)** per configuration (mean ± std reported).

### 2.1 Divergence and Reconciliation (`exp1_divergence`)

Two delegates ($t = 1$, $H = 50$, $K = 5$ offline edits each) + 2 followers:

| Case | Detect (s) | Merge converge (s) | Fast-forward converge (s) | Detect Git (B) | Detect Gossip (B) |
| --- | --- | --- | --- | --- | --- |
| Disjoint edits (`conflict=0`) | $0.795 \pm 0.028$ | $0.397 \pm 0.003$ | $0.303 \pm 0.009$ | $24{,}621 \pm 17$ | $20{,}829 \pm 23$ |
| Conflicting edits (`conflict=1`) | $0.820 \pm 0.011$ | $0.401 \pm 0.008$ | $0.297 \pm 0.008$ | $25{,}320 \pm 25$ | $20{,}839 \pm 0$ |

![Divergence and reconciliation](figures/exp1_divergence.png)

Both disjoint and conflicting partitions are detected in ~0.8 s and converge after merge in ~0.4 s without losing either delegate's work.

### 2.2 Incremental vs. Full Transfer (`exp2_incremental`)

Comparing a fresh clone of $H + K$ commits against an incremental fetch of $K$ new commits:

| History $H$ | New $K$ | Incremental (B) | Full clone $H+K$ (B) |
| --- | --- | --- | --- |
| 10 | 1 | $5{,}850 \pm 690$ | $19{,}405 \pm 75$ |
| 100 | 1 | $5{,}539 \pm 3$ | $154{,}694 \pm 166$ |
| 500 | 1 | $5{,}542 \pm 2$ | $900{,}464 \pm 53{,}259$ |
| 500 | 10 | $19{,}665 \pm 109$ | $852{,}819 \pm 51{,}546$ |
| 500 | 50 | $81{,}111 \pm 184$ | $883{,}235 \pm 18{,}567$ |

![Incremental vs full transfer](figures/exp2_incremental.png)

Incremental transfer cost tracks $K$ (~5.5 KiB for $K=1$, ~19.7 KiB for $K=10$, ~81.1 KiB for $K=50$) rather than repository history $H$.

### 2.3 Gossip vs. Seed-Only Scaling (`exp3_gossip_scaling`)

Scaling from $N = 4$ to $N = 64$ peers (anti-entropy interval $10\text{ s}$):

| Mode | $N=4$ $t_{100}$ (s) | $N=16$ $t_{100}$ (s) | $N=32$ $t_{100}$ (s) | $N=64$ $t_{100}$ (s) | $N=64$ Gossip (KiB) |
| --- | --- | --- | --- | --- | --- |
| `seed-only (star)` | $0.421 \pm 0.013$ | $1.014 \pm 0.087$ | $1.847 \pm 0.051$ | $3.944 \pm 0.133$ | $34.5 \pm 1.0$ |
| `gossip, fanout 2` | $0.422 \pm 0.004$ | $16.891 \pm 4.935$ | $19.857 \pm 1.936$ | $30.311 \pm 5.026$ | $126.2 \pm 13.0$ |
| `gossip, fanout 3` | $0.263 \pm 0.006$ | $10.389 \pm 0.775$ | $20.551 \pm 3.695$ | $24.211 \pm 3.647$ | $134.4 \pm 9.9$ |

![Gossip vs seed-only scaling](figures/exp3_gossip_scaling.png)

With small fan-out ($2$–$3$), some peers are missed by random epidemic forwarding and caught by the $10\text{ s}$ anti-entropy tail, increasing $t_{100}$ and gossip bytes relative to the single-hub star; increasing fan-out from 2 to 3 reduces $t_{100}$ at $N=16$ and $N=64$.

### 2.4 Anti-Entropy Under Announcement Loss (`exp4_antientropy`)

With $N = 8$, fan-out $3$, and anti-entropy interval $2.0\text{ s}$:

| Drop rate | $t_{50}$ (s) | $t_{100}$ (s) |
| --- | --- | --- |
| 0.00 | $0.519 \pm 0.019$ | $1.231 \pm 0.956$ |
| 0.25 | $0.479 \pm 0.024$ | $1.067 \pm 0.303$ |
| 0.50 | $1.555 \pm 1.277$ | $2.419 \pm 1.405$ |
| 0.75 | $1.073 \pm 0.570$ | $2.011 \pm 0.894$ |
| 1.00 | $2.954 \pm 1.392$ | $4.389 \pm 1.382$ |

![Recovery by anti-entropy](figures/exp4_antientropy.png)

Even at $100\%$ announcement drop rate (`drop_rate=1.0`), all peers converge within ~4.4 s via periodic anti-entropy digest exchange.

### 2.5 Security Checks (`exp5_security`)

| Attack | Rejected | Repo & Canonical Intact | Time (ms) | Wire Bytes |
| --- | --- | --- | --- | --- |
| `forged` (wrong key) | 100% (5/5) | 100% (5/5) | $256.5 \pm 24.6$ | $2{,}555.8 \pm 2.4$ |
| `tampered` (modified refs) | 100% (5/5) | 100% (5/5) | $255.6 \pm 21.7$ | $2{,}509.0 \pm 1.6$ |
| `rollback` (older record) | 100% (5/5) | 100% (5/5) | $81.3 \pm 7.0$ | $912.8 \pm 0.4$ |
| `non_maintainer` (non-delegate) | 100% (5/5) | 100% (5/5) | $253.0 \pm 31.6$ | $1{,}165.8 \pm 0.4$ |

![Security checks](figures/exp5_security.png)

### 2.6 Multi-Node Cluster Run (`exp6_multinode`)

Running 4 peers across 4 separate RCE SLURM compute nodes (`srun --nodes=4 --ntasks=4 --ntasks-per-node=1`):

| Case | Detect (s) | Merge converge (s) | Fast-forward converge (s) | Detect Git (B) | Detect Gossip (B) |
| --- | --- | --- | --- | --- | --- |
| Disjoint (`conflict=0`) | $3.200 \pm 0.794$ | $0.654 \pm 0.032$ | $27.427 \pm 0.776$ | $25{,}444 \pm 140$ | $14{,}365 \pm 1{,}650$ |
| Conflicting (`conflict=1`) | $2.821 \pm 0.962$ | $0.710 \pm 0.116$ | $27.656 \pm 0.931$ | $24{,}969 \pm 1{,}476$ | $19{,}353 \pm 3{,}406$ |

![Multi-node divergence and reconciliation](figures/exp6_multinode.png)

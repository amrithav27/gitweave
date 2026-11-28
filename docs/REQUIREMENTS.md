# gitweave — Software Requirements Specification

The single spec for the project (it replaces the earlier "PeerGit" draft; there is no second copy). Where that draft and the code disagreed, the choice is recorded in §10 and design.md D31–D35. Status in §10–§11 was updated on 2026-11-28 against the current repository (RCE SLURM runs + `pytest`: 30 passed).

## 0. Purpose, scope, actors

gitweave lets a small set of peers replicate Git repositories without a central server. It reuses Git's object store and transfer (`git daemon`, `git fetch`, have/want negotiation) and adds three things: signing identities, announcement of changed refs, and a rule for who may move the canonical branch. It is a research prototype: no issue tracker, no access control beyond the delegate rule, no transport encryption.

Actors: **delegate** (listed in the identity doc; its heads decide the canonical branch), **contributor** (publishes to its own namespace only), **follower** (mirrors repos it follows), **seed** (an ordinary peer with a well-known address), **evaluator** (runs the experiments).

## 1. Brief → requirement map

| Brief clause | Requirement IDs |
|---|---|
| Peer discovery | R-DISC-1..3 |
| Git repo replication using Git's existing object storage and transfer tools | R-REP-1..5 |
| Peers have signing identities | R-ID-1..4 |
| Advertise changed refs through a seed list or gossip | R-GOS-0..5 |
| Follow only selected repositories | R-POL-1..2 |
| Fetch missing objects after comparing refs | R-REP-2, R-REP-3 |
| Store each peer's signed refs in a separate namespace | R-NS-1..4 |
| Define who may update the canonical branch (e.g. one maintainer) | R-CAN-1..4 |
| Disconnected maintainers create divergent commits, later reconcile | R-EXP-1 |
| Measure transferred bytes and synchronization time | R-MET-1..3, R-EXP-2..3 |
| (Not in brief) Web UI | R-UI-1..5 |
| Concepts: P2P replication, content addressing, Merkle DAGs, anti-entropy, identity, conflict resolution | §4 |

## 2. Functional requirements

**Must** = needed to meet the brief. **Should** = strengthens the evaluation. **Could** = only if time allows.

### Identity (R-ID)
- **R-ID-1 (Must)** Each peer has an Ed25519 keypair stored under `~/.gitweave/<profile>/keys/`.
- **R-ID-2 (Must)** Peer ID (Node ID) = `did:key` of the Ed25519 public key: multicodec prefix `0xed01` + key, multibase base58btc, giving `did:key:z6Mk…`. Same as Radicle. Self-certifying: no registry needed.
- **R-ID-3 (Must)** Sign and verify arbitrary bytes; reject any announcement or sigrefs whose signature fails.
- **R-ID-4 (Must)** Repository identity document: canonical JSON committed under `refs/rad/id`, with fields `delegates` (list of DIDs), `threshold` (int), `payload.project` (`name`, `description`, `defaultBranch`). Repo ID (RID) = `rad:` + base58btc of the `git hash-object` SHA-1 of the *initial* doc, so it stays stable when the doc changes. Same as Radicle.

### Namespaces and signed refs (R-NS)
- **R-NS-1 (Must)** Each peer's refs live under `refs/namespaces/<peer_id>/refs/heads/...` in one shared object store (Git's native `GIT_NAMESPACE` layout).
- **R-NS-2 (Must)** Each peer publishes *sigrefs*: a commit under `refs/namespaces/<nid>/refs/rad/sigrefs` whose tree holds a `refs` blob (the namespace's refs in `git show-ref` format, as Radicle does) and a `signature` blob over it. The sigrefs commit chain gives ordering: a newer record has the older one as its parent.
- **R-NS-3 (Must)** A peer only writes its own namespace locally. Remote namespaces are updated only by fetch + verification.
- **R-NS-4 (Must)** Fetched refs land in a staging area first; they are moved into the peer's namespace only if sigrefs verify and every listed oid is present. Otherwise discard.

### Replication (R-REP)
- **R-REP-1 (Must)** Use Git for object storage and transfer: serve with `git daemon`/`git upload-pack`, fetch with `git fetch`. No custom object format.
- **R-REP-2 (Must)** Before fetching, compare remote advertised refs (from gossip or `git ls-remote`) against local; fetch only namespaces/refs whose oid differs.
- **R-REP-3 (Must)** Rely on Git's have/want negotiation so only missing objects are transferred (Merkle DAG: a known commit implies its full history).
- **R-REP-4 (Must)** Pull-only model: peers never push into each other. Each peer decides what to fetch.
- **R-REP-5 (Should)** Reject any sigrefs record for a remote namespace that does not descend from the record we hold (rollback / replay of an older record). This protects the *record chain*; a newer signed record may still rewrite the branch heads inside it (see §6, canonical has no fast-forward guard).

### Discovery and gossip (R-DISC, R-GOS)
- **R-DISC-1 (Must)** Static seed list in config (`host:port` + expected peer ID).
- **R-DISC-2 (Should)** Peers learn new peers from gossip (peer-exchange) and keep a bounded peer table.
- **R-DISC-3 (Could)** LAN discovery (mDNS/UDP broadcast).
- **R-GOS-1 (Must)** Three message types, following Radicle. Every message carries the sender's NID, a timestamp and a signature:
  - *Node announcement* `{addresses, alias, timestamp}`: peer discovery.
  - *Inventory announcement* `{rids[], timestamp}`: which repos a node seeds, used for routing.
  - *Refs announcement* `{rid, refs: [{nid, sigrefs_oid}], timestamp}`: a repo update, sent only to nodes that follow `rid`.
- **R-GOS-0 (Must)** Gossip runs over TCP with length-prefixed JSON frames, on a port separate from `git daemon`. (Radicle multiplexes gossip and Git fetch over a single Noise-encrypted connection. Keeping them separate here makes Git bytes and gossip bytes trivially separable for R-MET-1, and keeps Git's own transport untouched.)
- **R-GOS-2 (Must)** Announce on every local ref change to a fanout of *k* peers. Refs updates spread store-and-forward (Radicle-style): a peer that fetched new refs announces its own refs to *k* peers, so every hop can serve the objects. Node and inventory announcements are relayed as-is. Drop duplicates and anything not newer than the latest seen per `(type, nid[, rid])`. (See design.md D21.)
- **R-GOS-3 (Must)** Anti-entropy: every *T* seconds, pick a random peer, exchange per-repo ref digests, fetch on mismatch. This covers missed announcements and peers returning from disconnection.
- **R-GOS-4 (Should)** Only forward announcements for repos the receiving peer follows or seeds.
- **R-GOS-5 (Should)** Count gossip bytes separately from Git pack bytes.

### Follow policy (R-POL)
- **R-POL-1 (Must)** Per-peer policy file lists followed repo IDs; announcements and fetches for other repos are ignored.
- **R-POL-2 (Should)** Per-repo scope: follow all peers, or only delegates + an explicit list.

### Canonical branch (R-CAN)
- **R-CAN-1 (Must)** The canonical `refs/heads/<defaultBranch>` is *derived*, not written by anyone: it is computed from the delegates' namespaces using the identity doc's `delegates` and `threshold` (Radicle's model).
- **R-CAN-2 (Must)** Single maintainer = `delegates: [A], threshold: 1`. The canonical branch is A's verified head.
- **R-CAN-3 (Must)** *t*-of-*n*: a commit gets one vote from each delegate whose head is that commit or a descendant of it. Canonical = the newest commit with ≥ *t* votes.
- **R-CAN-4 (Must)** Divergence: if two commits each reach ≥ *t* votes and neither is an ancestor of the other (`git merge-base --is-ancestor` fails both ways), report the divergence and leave the canonical branch at their merge-base. Radicle's guide doesn't say what happens here, so this rule is ours.

### Conflict resolution (R-CON)
- **R-CON-1 (Must)** Reconcile divergent heads by a maintainer creating a merge commit (Git 3-way merge) in their own namespace and re-announcing.
- **R-CON-2 (Must)** Other delegates fast-forward to the merge; canonical advances once the rule is satisfied.
- **R-CON-3 (Should)** Show a textual conflict case (same lines edited) resolved manually, alongside a clean auto-merge case.

### CLI (R-CLI)
- **R-CLI-1 (Must)** `gw` commands: `id init|show`, `seed add`, `repo init`, `repo clone <rid>`, `follow`, `unfollow`, `push`, `track`, `node start|stop|status`, `sync`, `status` (shows namespaces, canonical head, divergence), `web`.

### Web UI (R-UI)
- **R-UI-1 (Should)** `gw web` runs a local page served by the node (stdlib `http.server`): a JSON API plus one static HTML/JS page.
- **R-UI-2 (Should)** Shows: own NID, known peers and their last-seen time, followed repos, each peer's namespace heads with sigrefs verification status, canonical head, and divergence state.
- **R-UI-3 (Could)** Commit graph of the delegates' heads around a divergence and its merge.
- **R-UI-4 (Could)** Recent sync events with bytes and duration, read from the metrics CSV.
- **R-UI-5 (Could)** Actions: follow/unfollow a repo, trigger a sync.
- Visual style: minimalist academic "project page" layout (see the UI style note in Claude's memory).

## 3. Measurement and experiments

### Metrics (R-MET)
- **R-MET-1 (Must)** Wire bytes per sync, via a byte-counting TCP proxy between the fetching peer and the remote `git daemon` (counts what actually crosses the socket, both directions; the proxy sits on the fetcher's side, design.md D25).
- **R-MET-2 (Must)** Sync time: from first announcement of a change to the moment the last follower's namespace ref matches (convergence time). Plus per-fetch wall time.
- **R-MET-3 (Must)** Log results as CSV in `results/` with run ID, seed, parameters.

### Experiments (R-EXP)
- **R-EXP-1 (Must) Divergence and reconciliation.** 2 delegates (threshold 1) + *n* followers. Partition the maintainers; each commits; heal; show detection (R-CAN-4), merge (R-CON-1), and convergence. Record bytes and time for the heal.
- **R-EXP-2 (Must) Incremental vs full.** Bytes for a fresh clone vs fetching *k* new commits, across repo sizes. Expected: incremental bytes scale with *k*, not with history.
- **R-EXP-3 (Should) Gossip vs seed-only.** Convergence time and gossip overhead vs number of peers (4, 8, 16, 32, 64 run) and fanout.
- **R-EXP-4 (Should) Anti-entropy recovery.** Drop a fraction of announcements; measure time until all peers converge via anti-entropy alone.
- **R-EXP-7 (Should) Security matrix.** One table: each attack (tampered refs, forged signer, rolled-back record, tampered / replayed gossip message, non-delegate canonical update, truncated pack) against the result (rejected, refs unchanged, `git fsck` clean). Covered for forged, tampered, rollback, and non-delegate updates by `exp5_security.py`.
- **R-EXP-8 (Should) Overhead.** Sigrefs record size and sign / verify time per update.
- **R-EXP-5 (Must)** Repeat each configuration over multiple seeds (≥ 5) and report mean ± spread. A single run is not reported as a result.
- **R-EXP-6 (Should) Multi-node run.** Repeat R-EXP-1 across 4 separate SLURM cluster nodes (`exp6_multinode.py`) over a real network.

Limitation to state up front: R-EXP-1..5 run on one node over localhost, so their times reflect protocol work, not network latency. R-EXP-6 covers 4 cluster nodes over a LAN link, which is still not a WAN. `tc netem` delay could be added if root is available.

## 4. Concept → where it shows up

| Concept | Component |
|---|---|
| Peer-to-peer replication | `replication/`, pull-only fetch between peers |
| Content addressing | Git object IDs; repo ID = hash of initial identity doc; peer ID from public key |
| Merkle DAG | Commit graph; have/want negotiation; ancestry checks for canonical/divergence |
| Anti-entropy | `gossip/antientropy.py`, periodic digest exchange |
| Identity | `identity.py`, `project.py`, sigrefs |
| Conflict resolution | `canonical.py` (detection), merge in maintainer namespace (resolution) |

## 5. Non-functional

Targets are what the project is held to. "Status" is in §10.

| ID | Category | Requirement |
|---|---|---|
| NFR-1 | Efficiency | Bytes for an incremental sync scale with the number of new objects, not repository size. |
| NFR-2 | Latency | A one-commit update reaches every follower within a few seconds, for the peer counts tested (up to 16). |
| NFR-3 | Scalability | Convergence time and message cost are measured for 4, 8, 16, 32, 64 peers. |
| NFR-4 | Reliability | Any lost announcement is recovered by anti-entropy; followers end with identical namespaces. |
| NFR-5 | Security | Forged, replayed, tampered or non-delegate updates never change local namespaces or the canonical branch. |
| NFR-6 | Integrity | `git fsck` passes after any sync, including a rejected or interrupted one. |
| NFR-7 | Resources | One idle peer process uses under 100 MB RAM and about one core; no GPU. |
| NFR-8 | Portability | Linux, Python ≥ 3.12, Git ≥ 2.40, no root. `cryptography` for Ed25519, `pytest` for tests; base58btc is in-house (about 15 lines). |
| NFR-9 | Maintainability | One responsibility per module; every Must requirement has at least one test in `tests/`. |
| NFR-10 | Reproducibility | One command per experiment, seeds 0–4 by default, mean ± std reported; a single run is not reported as a result. |
| NFR-11 | Observability | One JSON line per event in `<profile>/events.jsonl`; experiment results as CSV in `results/`. |
| NFR-12 | Usability | A new peer gets a working copy with two commands (`gw seed add`, `gw repo clone`); `gw node start` keeps it updated. Paths and ports come from config, never hard-coded. |

## 6. Out of scope and known limits
- NAT traversal, transport encryption, Sybil resistance, key revocation.
- Issues/patches/COBs (Radicle collaborative objects).
- Identity-doc updates (delegates and threshold are fixed at creation, D27).
- **Canonical has no fast-forward guard.** It is recomputed from the delegates' verified heads (D14); if a delegate publishes a signed record that rewrites its branch, canonical follows. The sigrefs chain only stops rollback of the *record* (R-REP-5). See D32.

## 7. Decisions (were open)

| Question | Decision | Source |
|---|---|---|
| Peer ID encoding | `did:key:z6Mk…` (multibase base58btc) | Radicle |
| Repo ID | `rad:` + base58btc(SHA-1 of initial identity doc) | Radicle |
| Sigrefs format | `show-ref`-format blob + signature in a commit at `refs/rad/sigrefs` | Radicle |
| Gossip messages | Node / inventory / refs announcements | Radicle |
| Gossip transport | Plain TCP with length-prefixed JSON, separate from `git daemon` | Ours. Radicle uses one Noise XK-encrypted multiplexed connection; we dropped encryption (out of scope) and multiplexing (simpler byte accounting) |
| Canonical rule | `delegates` + `threshold`; single maintainer is the 1-of-1 case | Radicle |
| What happens on divergence | Report it; canonical stays at the merge-base | Ours. Radicle's guide doesn't specify this |

## 8. Pipeline and why each step sits where it does

| # | Step | Code | Why here |
|---|---|---|---|
| 1 | Generate Ed25519 identity | `identity.py` | Every later record is signed by it. |
| 2 | Create repo: identity doc, RID = hash of initial doc | `project.py`, `workcopy.init_repo` | Before any sharing, so the RID is content-addressed and cannot be spoofed. |
| 3 | After a local change, publish a sigrefs record (refs + signature, parent = previous record) | `sigrefs.publish`, `gw push` | Before announcing, so receivers have something verifiable. |
| 4 | Announce a refs digest `{rid, {nid: sigrefs oid}}` to *k* followers of the repo | `gossip/node.py` | Peers learn of a change without moving objects. |
| 5 | Follow filter | `policy.py` | Before fetching: this is where bandwidth and disk are saved. |
| 6 | Verify the announcement signature; compare digest with local sigrefs | `messages.check`, `antientropy.wanted` | Before fetching, so an unauthenticated or stale claim causes no transfer. |
| 7 | `git fetch` the changed namespaces into `refs/gw-staging/<nid>/` | `replication/fetch.py` | Have/want runs after the cheap check, so only missing objects move. |
| 8 | Verify sigrefs signature, descent from the held record, and that every signed oid exists | `fetch.promote` | Objects are only now present locally to check. |
| 9 | Promote to `refs/namespaces/<nid>/…`, then recompute canonical | `fetch.promote`, `canonical.update` | Only verified data can influence canonical. |
| 10 | Re-announce own refs to *k* followers (store-and-forward) | `node.fetch_and_announce` | Every hop can serve the objects it announces (D21). |
| 11 | On divergence, report it; a delegate merges with Git in a working copy and `gw push` | `canonical.py`, `gw status` | The merge needs both tips locally. |
| 12 | Periodic anti-entropy with a random peer | `gossip/antientropy.py` | Backstop for lost or late announcements. |

## 9. Test strategy

| Level | What | Where | Pass criterion |
|---|---|---|---|
| Unit | keys, base58, did:key, RID, sigrefs sign/verify, canonical rule, policy, peer table | `test_identity`, `test_sigrefs`, `test_canonical`, `test_gossip` | all pass |
| Integration | init, clone, push, incremental fetch, 3-node gossip, CLI, web API | `test_replication`, `test_gossip`, `test_storage` | followers hold identical namespaces |
| Adversarial | forged signature, wrong signer, tampered refs blob, reparented record, rollback, tampered gossip message, unfollowed repo | `test_sigrefs`, `test_replication`, `test_gossip` | rejected, namespace unchanged |
| Partition | two delegates diverge offline, reconnect, merge | `test_divergence`, `exp1_divergence` | divergence detected, merge accepted, canonical advances on all peers |
| Anti-entropy | announcements dropped, anti-entropy repairs | `test_gossip`, `exp4_antientropy` | all peers converge |
| Performance | bytes and time vs history, k, peers, fanout | `exp2`, `exp3` | see §10 NFR-1..3 |

Adversarial cases with **no test yet**: replayed gossip message (old timestamp), truncated pack, `git fsck` after a rejected fetch. (Non-delegate update rejection is covered by `exp5_security.py`.) These are the remaining R-EXP-7 gaps.

## 10. Cross-reference to the earlier draft, and status

Status values: **Done** (implemented and exercised by a test or experiment), **Partial**, **Gap** (not implemented / not run), **Changed** (the draft was replaced, see the decision). Read from source and from the test run; test assertions were read only for `test_replication.py` and the head of `test_canonical.py`, the rest by test name.

### Functional

| Draft | gitweave | Status | Note |
|---|---|---|---|
| FR-1 keypair, peer ID | R-ID-1..3 | Done | Peer ID is `did:key`, not a fingerprint (D1). |
| FR-2 signed identity doc | R-ID-4 | Changed | The doc is not itself signed; RID = hash of the initial doc binds its content (D31). |
| FR-3 signed manifest with sequence number | R-NS-2 | Changed | Sigrefs commit chain, parent = previous record; no sequence number (D7, D24). |
| FR-4 seeds + peer exchange | R-DISC-1..2 | Done | `test_three_nodes_converge_and_peer_exchange`. |
| FR-5 digest announcements to seeds + bounded neighbours | R-GOS-1,2 | Done | Refs announcement `{rid, {nid: sigrefs oid}}` to *fanout* followers. |
| FR-6 follow list | R-POL-1..2 | Done | Per-repo, scope `all` or `delegates`. Not per-peer-only. |
| FR-7 reject bad signature / unknown signer / non-increasing seq | R-ID-3, R-REP-5, R-GOS-2 | Partial | Signature and rollback rejections tested. Gossip replay is dropped by the per-sender timestamp rule in `Node._is_new` but has no test. |
| FR-8 Git-native transfer | R-REP-1,3 | Done | `test_clone_then_incremental`, exp2. |
| FR-9 per-peer namespaces | R-NS-1 | Changed | `refs/namespaces/<nid>/…`, not `refs/peers/<id>/…` (D6). |
| FR-10 post-fetch verification | R-NS-4 | Partial | Signature, descent and presence of every signed oid are checked in `fetch.promote`. No explicit `git fsck` or connectivity call of our own. |
| FR-11 canonical from delegates only | R-CAN-1..3 | Done | `canonical.delegate_heads` reads delegates only. No test with a non-delegate namespace present. |
| FR-12 canonical advances only by fast-forward | — | Changed | Dropped as a requirement (D32). Divergence is still detected (R-CAN-4). |
| FR-13 divergence detection, signed merge | R-CAN-4, R-CON-1..3 | Done | `test_divergence`, exp1 (clean and conflicting merge). The merge is a plain Git merge in a working copy, then `gw push` (D33). |
| FR-14 anti-entropy | R-GOS-3 | Done | exp4. |
| FR-15 partition simulator | R-EXP-1 | Changed | Partition = stop the node process (D30); announcement loss = `drop_rate` config. No transport wrapper. |
| FR-16 bytes and time per sync | R-MET-1..3 | Done | Counting proxy, `events.jsonl`, CSVs. |
| FR-17 CLI `init follow publish sync status merge` | R-CLI-1 | Changed | `id init` / `repo init`, `follow`, `push` (= publish), `sync`, `status`, plus `repo clone`, `track`, `node`, `web`. No `merge` command (D33). |

### Non-functional

Numbers are means over seeds 0–4 on one machine over localhost, so they are one set of five runs per cell, not a general result.

| ID | Status | Evidence |
|---|---|---|
| NFR-1 | Done | exp2, k = 1: incremental 5.8 / 5.5 / 5.5 KB at history 10 / 100 / 500, against a fresh clone of 19 / 155 / 869 KB. At history 10, k = 50 the incremental fetch (89.5 KB) is about the same as a fresh clone (93 KB): no saving once the change is as large as the repo. |
| NFR-2 | Partial | exp3 at 16 peers: seed-only star 0.89 s (std 0.56). Gossip, fanout 2 / 3: 16.2 s / 16.7 s, with a 10 s anti-entropy interval. One reading is that the slow tail is peers reached only by anti-entropy; per-peer arrival times were not checked for this. |
| NFR-3 | Done | `exp3_gossip_scaling` run for 4 / 8 / 16 / 32 / 64 peers (5 seeds each). Gossip time grows slower than linear at larger N (`fanout 2`: 0.42, 8.71, 16.89, 19.86, 30.31 s; `fanout 3`: 0.26, 3.90, 10.39, 20.55, 24.21 s). |
| NFR-4 | Done | exp4, 8 peers, fanout 3, 2 s interval: converged at every drop rate up to 100 % (t100 1.23 s at 0 %, 4.39 s at 100 %). |
| NFR-5 | Partial | `exp5_security` verifies 100% rejection and intact repos for forged, tampered, rollback, and non-maintainer updates (5 seeds each). Remaining §9 gaps: gossip replay, truncated pack, `git fsck`. |
| NFR-6 | Gap | No `git fsck` anywhere in code, tests or experiments. |
| NFR-7 | Gap | Not measured. |
| NFR-8 | Done | Run on Python 3.12.13, Git 2.43.0 only. The lower bounds (3.12, 2.40) are declared, not tested. |
| NFR-9 | Done | One module per concern; 30 tests. |
| NFR-10 | Done | Seeds 0–4, `results/summary_exp*.csv` hold mean and std. |
| NFR-11 | Done | `events.jsonl` per profile. |
| NFR-12 | Done | `cmd_repo_clone` adds the follow, fetches from seeds, checks out. |

### Experiments

| Draft | gitweave | Status | Note |
|---|---|---|---|
| E1 initial replication vs full clone | R-EXP-2 (`full_initial`) | Partial | Bytes recorded. The baseline is our own fetch into an empty repo, not a separate plain `git clone`. |
| E2 incremental vs k | R-EXP-2 | Done | history 10 / 100 / 500, k 1 / 10 / 50. |
| E3 divergence | R-EXP-1, `exp1_divergence` | Done | One configuration (2 followers, history 50, k = 5), with and without a text conflict. |
| E4 gossip vs seed-only, peers 5–50, fanout | R-EXP-3, `exp3_gossip_scaling` | Done | 4 / 8 / 16 / 32 / 64 peers, fanout 2 / 3, plus seed-only (5 seeds each). |
| E5 security matrix | R-EXP-7, `exp5_security` | Partial | Forged, tampered, rollback, and non-maintainer checks run and summarized (`results/summary_exp5.csv`); gossip replay, truncated pack, and `git fsck` not yet tested. |
| E6 overhead | R-EXP-8 | Gap | Not measured. |
| (extra) anti-entropy recovery | R-EXP-4, `exp4_antientropy` | Done | |
| (extra) multi-node run | R-EXP-6, `exp6_multinode` | Done | 4-node RCE SLURM run (disjoint + conflict, 5 seeds each, `results/summary_exp6.csv`). |

## 11. Open gaps, in suggested order

1. Remaining adversarial tests (replayed gossip, truncated pack) and `git fsck` after sync (NFR-5, NFR-6, R-EXP-7). Small, and closes the security/integrity claim.
2. R-EXP-8 overhead script (record size, sign / verify time). Small.
3. Per-peer arrival times in exp3 to explain the gossip tail (NFR-2).
4. Plain `git clone` baseline column in exp2 (E1).
5. Idle RSS / CPU of one node (NFR-7).

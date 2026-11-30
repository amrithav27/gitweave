Remaining work: extend security tests to replayed gossip, non-delegate canonical updates, truncated packs and git fsck after synchronisation; run the two-host and cluster experiments; and address two known limits, namely that the identity document is fixed at creation and that a delegate can currently rewrite their own history. Key revocation and transport encryption are out of scope.
Changes I made to your draft, for your reference:
Section 4 said no cluster is needed, which contradicts the course's RCE allocation. It now justifies RCE with two concrete needs.
 The expected results had no numbers and implied gossip scales better. I replaced them with your measured results and reported the gossip finding as it came out.
 I removed the closing claim that the results show the approach is practical, since five seeds on localhost does not support it.
 I removed the "next phase" sentence from the description and the conflicting-edit variant, which was not in your earlier results. Add it back if you have actually planned it.
 The title uses lowercase gitweave to match your CLI and earlier text. Capitalise it if you prefer.


# Design notes

Decision log. Each entry gives the decision, what we compared it against, and why. "Radicle" means the design follows the Radicle protocol guide (radicle.dev/guides/protocol, read 2026-10-10). "Ours" means we chose it ourselves.

## Identity and addressing

| # | Decision | Alternative | Why | Source |
|---|---|---|---|---|
| D1 | Peer ID = `did:key:z6Mk…` (Ed25519 public key, multicodec `0xed01`, base58btc) | Hex SHA-256 of the key | The ID is the key itself, so anyone can verify a signature from the ID alone, with no lookup. It also matches Radicle. | Radicle |
| D2 | Repo ID = `rad:` + base58btc(`git hash-object` SHA-1 of the *initial* identity doc) | Random UUID; hash of the current doc | Content-addressed and stable: later doc edits don't change the ID. | Radicle |
| D3 | Identity doc at `refs/rad/id`: `delegates`, `threshold`, `payload.project` | Config file outside Git | It is versioned and replicated like any other ref. | Radicle |
| D4 | Ed25519 through the `cryptography` package | `ssh-keygen -Y sign` (Git's own signing tool) | In-process: no subprocess for every signature, and the same key handles gossip and sigrefs. | Ours |
| D5 | Base58btc implemented in-house | `base58` package | About 15 lines, one fewer dependency, and easy to explain. | Ours |

## Storage and replication

| # | Decision | Alternative | Why | Source |
|---|---|---|---|---|
| D6 | One bare repo per RID; each peer's refs under `refs/namespaces/<nid>/refs/...`; one shared object store | Separate clone per peer | Objects are content-addressed, so peers' shared history is stored once. | Radicle |
| D7 | Sigrefs: a commit at `refs/namespaces/<nid>/refs/rad/sigrefs` whose tree holds a `refs` blob (`git show-ref` format) and a `signature` blob | Signed JSON outside Git | It replicates through normal fetch. The commit parent chain orders the updates, so no separate sequence number is needed. | Radicle (format); ours (`signature` blob, parent-chain ordering) |
| D8 | Pull-only: peers fetch, never push to each other | Push to followers | Nobody can write into your repo, and each peer decides what to accept. | Radicle |
| D9 | Fetch into a staging ref, verify the sigrefs and check every listed oid is present, then promote to the namespace | Fetch straight into the namespace | Unverified data never becomes visible in a namespace. | Ours |
| D10 | Transfer with `git daemon` / `git fetch` | Custom pack transfer | The brief asks for Git's own tools, and have/want negotiation already sends only missing objects. | Brief |

## Gossip

| # | Decision | Alternative | Why | Source |
|---|---|---|---|---|
| D11 | Three message types: node, inventory and refs announcements, each signed and timestamped | One generic message | Separates discovery, routing and updates. Refs announcements go only to peers that follow that repo. | Radicle |
| D12 | Plain TCP with length-prefixed JSON, on a port separate from `git daemon` | Radicle's single Noise XK-encrypted connection that carries both gossip and Git | With separate ports, a proxy can count Git bytes and gossip bytes separately (R-MET-1). Encryption is out of scope. | Ours |
| D13 | Anti-entropy: every *T* seconds, exchange ref digests with one random peer | Rely only on announcements | Repairs missed announcements and catches up peers that were disconnected. | Ours |

## Canonical branch and conflicts

| # | Decision | Alternative | Why | Source |
|---|---|---|---|---|
| D14 | The canonical branch is computed from the delegates' namespaces, never written directly | A maintainer pushes to a shared `main` | There is no shared write target, so "who may update canonical" is just the identity doc. | Radicle |
| D15 | *t*-of-*n* votes. A delegate votes for its head commit and all its ancestors. Canonical = newest commit with ≥ *t* votes. A single maintainer is 1-of-1. | Single-maintainer rule only | Covers the brief's single-maintainer example as a special case. | Radicle (model); ours (vote counting) |
| D16 | Divergence: two commits each with ≥ *t* votes and neither an ancestor of the other. Report it, and keep canonical at their merge-base. | Pick one, e.g. by latest timestamp | Timestamps can't be trusted between peers. Holding at the merge-base never discards anyone's work. Radicle's guide doesn't say what it does here. | Ours |
| D17 | Reconcile with a normal Git merge commit in a maintainer's namespace, then re-announce | CRDT or automatic rebase | Git's own 3-way merge; real conflicts are resolved by a person. | Ours |

## Measurement

| # | Decision | Alternative | Why | Source |
|---|---|---|---|---|
| D18 | Count wire bytes with a counting TCP proxy in front of each `git daemon` | `GIT_TRACE_PACKET` / trace2 | The proxy counts what actually crosses the socket, including negotiation, not just pack data. | Ours |
| D19 | Experiments 1–5 on localhost, plus one two-host run (R-EXP-6) | Localhost only | The two-host run gives at least one real-network data point. It is a LAN, so it is still not a WAN. | Ours |

## Web UI

| # | Decision | Alternative | Why | Source |
|---|---|---|---|---|
| D20 | `gw web` serves a JSON API and one static HTML/JS page using stdlib `http.server` | Flask/FastAPI with a JS framework | No extra dependencies, and the page only reads node state. | Ours |

## Decisions made during implementation

| # | Decision | Alternative | Why | Source |
|---|---|---|---|---|
| D21 | Refs updates spread store-and-forward: a peer fetches from the announcer, then announces its *own* refs to *fanout* followers. Refs announcements are never relayed unchanged. | Relay the original announcement to *k* peers | A relayed announcement points at a peer that may be unreachable from the receiver. Re-announcing after the fetch means whoever announces can always serve the objects. | Radicle |
| D22 | Persistent address book (`peers.json`, holding peers' own signed node/inventory announcements). Each restart introduces itself to every saved peer. | Seeds only on restart | Found in exp1 trials: a restarted delegate knew only its seed, so its updates waited for anti-entropy (fast-forward 8.3 s → 0.33 s after the fix, 1 seed, small history). | Radicle (address book) |
| D23 | When a peer's inventory newly lists a repo we hold, send it our refs announcement directly | Wait for anti-entropy | A new follower converges without waiting for anti-entropy. | Ours |
| D24 | The sigrefs signature covers the RID and the parent sigrefs oid as well as the refs blob | Sign the refs blob only | Without the parent, a relay could attach an old signed blob to a new commit and roll a peer back. Without the RID, a record could be replayed into another repo. | Ours |
| D25 | Counting proxy runs on the fetcher's side, one per remote daemon | Proxy beside each daemon | Bytes are attributed to each fetch without the server needing to know which fetch is whose. | Ours |
| D26 | A fetch is accepted if every *signed* oid is present after fetching; namespace refs are set to the signed values, not the staged ones | Require staged refs to equal the signed list exactly | A peer may have pushed to its namespace but not yet re-signed. Anything unsigned is ignored. | Ours |
| D27 | Identity document is immutable after creation | Threshold-signed doc updates | Changing delegates isn't needed by the brief. `load_doc` rejects any doc history beyond the root commit. | Ours (limitation) |
| D28 | Rejected fetches leave unreachable objects until `git gc` | Fetch into a quarantine repo | Git has no fetch quarantine. The objects are unreachable from any ref, so they are never served or used. | Ours (limitation) |
| D29 | The canonical rule enumerates *t*-subsets of delegates (not distinct heads) and takes merge-bases | Walk the whole history counting votes | Delegates are few, so C(n, t) merge-base calls is cheap. Using subsets of delegates means two delegates on the same head count as two votes (`test_duplicate_heads_count_as_separate_votes`). | Ours |
| D30 | Partition in experiments = stopping a node process; it keeps committing and signing locally | Firewall rules / `tc` | No root needed. It matches "disconnected maintainer" exactly. | Ours |
| D31 | The identity doc is not separately signed | Delegate-signed doc (earlier PeerGit draft) | RID is the hash of the initial doc, so its content cannot be swapped; trust in the RID comes from where you got it. A signature would add nothing until docs can be updated (D27). | Ours |
| D32 | No fast-forward guard on the canonical branch; divergence is reported instead | Refuse to move canonical unless the new head descends from the old one (earlier draft, FR-12) | A guard with no override can wedge canonical for good after a legitimate rewrite. The delegate set already decides who may move it; sigrefs chain stops record rollback (R-REP-5). Cost: a delegate can rewrite history and canonical follows. | Ours (limitation) |
| D33 | `gw push` publishes; merging is plain `git merge` in a working copy, then `gw push`. No `gw merge` | A `gw merge` command wrapping Git | Git already does 3-way merge and conflict resolution (D17); a wrapper would add code and no capability. | Ours |
| D34 | Python ≥ 3.12, Git ≥ 2.40 | Python 3.10+, Git 2.30+ (earlier draft) | Declared floors match `pyproject.toml`; only 3.12.13 / Git 2.43.0 were run, so lower bounds would be unverified claims. | Ours |
| D35 | Experiments so far run on a laptop over localhost. Planned: multi-node runs and a 32–50 peer gossip run on the IIIT RCE SLURM cluster. No GPU either way. | Laptop only | 16 peers fit on one laptop, but localhost has no real network and 32–50 peers do not fit comfortably. RCE access is available; cluster runs are planned, not yet done, and node-to-node connectivity is unchecked. | Ours |

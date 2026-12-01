# Radicle-Inspired Peer-to-Peer Code Collaboration (gitweave) — Implementation Status

Status checked on 2026-11-28 against the current repository (`pytest`: 34 passed; 5-seed experiment results in `results/`). See [REQUIREMENTS.md](REQUIREMENTS.md) for requirement definitions.

Status values: **Done** (implemented and exercised by a test or experiment), **Partial**, **Gap** (not implemented / not run), **Changed** (the earlier draft was replaced; see [design.md](design.md)).

## Functional

| Draft | gitweave | Status | Note |
|---|---|---|---|
| FR-1 keypair, peer ID | R-ID-1..3 | Done | Peer ID is `did:key`, not a fingerprint (D1). |
| FR-2 signed identity doc | R-ID-4 | Changed | The doc is not itself signed; RID = hash of the initial doc binds its content (D31). |
| FR-3 signed manifest with sequence number | R-NS-2 | Changed | Sigrefs commit chain, parent = previous record; no sequence number (D7, D24). |
| FR-4 seeds + peer exchange | R-DISC-1..2 | Done | `test_three_nodes_converge_and_peer_exchange`. |
| FR-5 digest announcements to seeds + bounded neighbours | R-GOS-1,2 | Done | Refs announcement `{rid, {nid: sigrefs oid}}` to *fanout* followers. |
| FR-6 follow list | R-POL-1..2 | Done | Per-repo, scope `all` or `delegates`. Not per-peer-only. |
| FR-7 reject bad signature / unknown signer / non-increasing seq | R-ID-3, R-REP-5, R-GOS-2 | Done | Signature, rollback, and gossip replay rejections tested (`test_replayed_gossip_message_dropped`). |
| FR-8 Git-native transfer | R-REP-1,3 | Done | `test_clone_then_incremental`, `exp2_incremental`. |
| FR-9 per-peer namespaces | R-NS-1 | Changed | `refs/namespaces/<nid>/…`, not `refs/peers/<id>/…` (D6). |
| FR-10 post-fetch verification | R-NS-4 | Done | Signature, descent, tip presence, and full DAG connectivity (`gitutil.check_connectivity`) are checked in `fetch.promote` (`test_promote_rejects_broken_connectivity`). |
| FR-11 canonical from delegates only | R-CAN-1..3 | Done | `canonical.delegate_heads` reads delegates only; non-delegate rejection tested in `exp7_security`. |
| FR-12 canonical advances only by fast-forward | — | Changed | Dropped as a requirement (D32). Divergence is still detected (R-CAN-4). |
| FR-13 divergence detection, signed merge | R-CAN-4, R-CON-1..3 | Done | `test_divergence`, `exp1_divergence` (clean and conflicting merge). Plain Git merge in working copy, then `gw push` (D33). |
| FR-14 anti-entropy | R-GOS-3 | Done | `exp4_antientropy`. |
| FR-15 partition simulator | R-EXP-1 | Changed | Partition = stop the node process (D30); announcement loss = `drop_rate` config. |
| FR-16 bytes and time per sync | R-MET-1..3 | Done | Counting proxy, `events.jsonl`, CSVs. |
| FR-17 CLI `init follow publish sync status merge` | R-CLI-1 | Changed | `id init` / `repo init`, `follow`, `push` (= publish), `sync`, `status`, `repo clone`, `track`, `node`, `web`. No `merge` command (D33). |

## Non-functional

Numbers are means over seeds 0–4.

| ID | Status | Evidence |
|---|---|---|
| NFR-1 | Done | `exp2_incremental`, k = 1: incremental 5.85 / 5.54 / 5.54 KB at history 10 / 100 / 500, against a plain `git clone` of 17.05 / 152.41 / 915.65 KB. |
| NFR-2 | Done | `exp3` (`exp3_arrivals.csv`, `summary_exp3_tail.csv`, `exp3_tail.png`): at `N=16`, `refs` gossip arrives in mean `1.32 s` (fanout 3) / `2.84 s` (fanout 2), while the `t100` tail (~12.5–17.7 s) is peers repaired by the 10 s anti-entropy `digest` cycle (mean `9.12–9.80 s`). |
| NFR-3 | Done | `exp3_gossip_scaling` run for 4 / 8 / 16 / 32 / 64 peers (5 seeds each): `seed-only` `t100` = `0.44, 0.70, 1.04, 1.98, 4.19 s`; `fanout 2` = `0.45, 8.64, 17.75, 21.56, 25.67 s`; `fanout 3` = `0.30, 3.93, 12.46, 17.33, 25.85 s`. |
| NFR-4 | Done | `exp4_antientropy`, 8 peers, fanout 3, 2 s interval: converged at every drop rate up to 100 % (`t100` `1.43 s` at 0 %, `4.69 s` at 100 %). |
| NFR-5 | Done | `exp7_security` verifies forged, tampered, rollback, non-maintainer, gossip replay, and truncated pack updates (`100%` rejected, `100%` intact). |
| NFR-6 | Done | `git fsck --full` verified after accepted, rejected, and truncated fetches in `test_replication.py` and `exp7_security.py`. |
| NFR-7 | Done | `exp_resources.py` (5 seeds, `results/exp_resources.csv`): idle `gw node start` uses mean **29.29 MiB** RSS (< 100 MB) and **0.00%** CPU. |
| NFR-8 | Done | Run on Python 3.12 and Git 2.43.0 (lower bounds 3.12 / 2.40 declared in `pyproject.toml`). |
| NFR-9 | Done | One module per concern; 34 tests in `tests/`. |
| NFR-10 | Done | Seeds 0–4, `results/summary_exp*.csv` hold mean and std. |
| NFR-11 | Done | `events.jsonl` per profile. |
| NFR-12 | Done | `cmd_repo_clone` adds the follow, fetches from seeds, checks out. |

## Experiments

| Requirement | Script | Status | Note |
|---|---|---|---|
| R-EXP-1 Divergence & reconciliation | `exp1_divergence` | Done | 2 followers, history 50, k = 5, disjoint + conflict (5 seeds). |
| R-EXP-2 Incremental vs full | `exp2_incremental` | Done | history 10 / 100 / 500, k 1 / 10 / 50 + plain `git clone` baseline (5 seeds). |
| R-EXP-3 Gossip vs seed-only | `exp3_gossip_scaling` | Done | 4 / 8 / 16 / 32 / 64 peers, fanout 2 / 3 + seed-only + per-peer arrival trace (5 seeds). |
| R-EXP-4 Anti-entropy recovery | `exp4_antientropy` | Done | 8 peers, drop rates 0.0–1.0 (5 seeds). |
| R-EXP-5 Multi-seed stats | `plot.py` | Done | Mean ± std across 5 seeds (`0–4`) in `results/summary_exp*.csv`. |
| R-EXP-6 Multi-node run | `exp6_multinode` | Done | 4-node RCE SLURM run, disjoint + conflict (5 seeds). |
| R-EXP-7 Security matrix | `exp7_security` | Done | All 6 attacks + `git fsck --full` across 5 seeds (`results/summary_exp7.csv`). |
| R-EXP-8 Overhead | `exp8_overhead` | Done | Record size, Git object size, and sign/publish/verify time across 3–52 refs, 5 seeds (`results/summary_exp8.csv`). |

## Open gaps

All functional, non-functional (`NFR-1`–`NFR-12`), and experiment (`R-EXP-1`–`R-EXP-8`) items are implemented and verified. (Optional `Could` item `R-DISC-3` LAN mDNS/UDP broadcast discovery remains out of scope.)

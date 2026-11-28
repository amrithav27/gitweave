"""R-EXP-7: security matrix (forged, tampered, rolled-back, non-maintainer, replay, truncated).

Verifies that forged, tampered, rolled-back, non-maintainer, replayed gossip,
and truncated pack updates are rejected and leave the follower's repository and
canonical head intact (with `git fsck --full` clean).

Usage: python -m experiments.exp7_security --seeds 0 1 2 3 4
"""

import argparse
import asyncio
import random
import shutil
import socket
import threading
import time

from gitweave import canonical, gitutil, sigrefs
from gitweave.config import Profile
from gitweave.gossip import messages
from gitweave.gossip.node import Node
from gitweave.metrics.timing import append_csv
from gitweave.policy import Policy
from gitweave.replication.fetch import Fetcher, sync_with_peer
from gitweave.replication.serve import start_daemon
from gitweave.storage import Storage, ns_prefix
from gitweave.workcopy import init_repo, push

from .harness import RESULTS, SCRATCH, free_port, make_history, run_id


def _new_profile(path) -> Profile:
    p = Profile(path)
    p.init(gossip_port=free_port(), git_port=free_port())
    return p


def _setup_pair(d, seed: int, history: int, scope: str = "all"):
    rng = random.Random(seed)
    alice = _new_profile(d / "alice")
    bob = _new_profile(d / "bob")
    wd = d / "work-alice"
    make_history(wd, history, rng)
    rid = init_repo(alice, wd, "exp7")
    Policy(bob.policy_path).add(rid, scope=scope)
    return alice, bob, wd, rid, rng


def _run_attack(seed: int, attack: str, history: int) -> dict:
    d = SCRATCH / "exp7" / run_id(seed, a=attack, h=history)
    if d.exists():
        shutil.rmtree(d)

    scope = "delegates" if attack == "non_maintainer" else "all"
    alice, bob, wd, rid, rng = _setup_pair(d, seed, history, scope=scope)
    a_nid = alice.identity().nid
    a_cfg = alice.config()
    daemon = start_daemon(alice.storage_dir, a_cfg.host, a_cfg.git_port)
    fetcher = Fetcher()
    try:
        init_res = sync_with_peer(bob, fetcher, rid, a_cfg.host, a_cfg.git_port)
        assert init_res.accepted and not init_res.rejected
        bob_repo = Storage(bob.storage_dir).repo(rid)
        base_sig = bob_repo.sigrefs_oid(a_nid)
        base_canon = canonical.compute(bob_repo).head

        alice_repo = Storage(alice.storage_dir).repo(rid)
        t0 = time.perf_counter()

        if attack == "forged":
            mallory = _new_profile(d / "mallory").identity()
            rec = sigrefs.read(alice_repo, alice_repo.sigrefs_oid(a_nid))
            bad_sig = mallory.sign(b"forged")
            tree = gitutil.mktree(
                alice_repo.path,
                {
                    "refs": gitutil.hash_object(alice_repo.path, rec.refs_blob),
                    "signature": gitutil.hash_object(alice_repo.path, bad_sig),
                },
            )
            forged = gitutil.commit_tree(alice_repo.path, tree, "forged", parents=[rec.oid])
            gitutil.update_ref(alice_repo.path, ns_prefix(a_nid) + "refs/rad/sigrefs", forged)
            res = sync_with_peer(bob, fetcher, rid, a_cfg.host, a_cfg.git_port)
            rejected = a_nid in res.rejected and not res.accepted
            expected_sig, expected_canon = base_sig, base_canon

        elif attack == "tampered":
            rec = sigrefs.read(alice_repo, alice_repo.sigrefs_oid(a_nid))
            fake_refs = sigrefs.encode_refs({"refs/heads/main": "0" * 40})
            tree = gitutil.mktree(
                alice_repo.path,
                {
                    "refs": gitutil.hash_object(alice_repo.path, fake_refs),
                    "signature": gitutil.hash_object(alice_repo.path, rec.signature),
                },
            )
            tampered = gitutil.commit_tree(alice_repo.path, tree, "tampered", parents=[rec.oid])
            gitutil.update_ref(alice_repo.path, ns_prefix(a_nid) + "refs/rad/sigrefs", tampered)
            res = sync_with_peer(bob, fetcher, rid, a_cfg.host, a_cfg.git_port)
            rejected = a_nid in res.rejected and not res.accepted
            expected_sig, expected_canon = base_sig, base_canon

        elif attack == "rollback":
            old_oid = alice_repo.sigrefs_oid(a_nid)
            make_history(wd, 1, rng)
            push(alice, wd)
            adv = sync_with_peer(bob, fetcher, rid, a_cfg.host, a_cfg.git_port)
            assert adv.accepted
            newer_sig = bob_repo.sigrefs_oid(a_nid)
            newer_canon = canonical.compute(bob_repo).head

            gitutil.update_ref(alice_repo.path, ns_prefix(a_nid) + "refs/rad/sigrefs", old_oid)
            t0 = time.perf_counter()
            res = sync_with_peer(bob, fetcher, rid, a_cfg.host, a_cfg.git_port)
            rejected = not res.accepted
            expected_sig, expected_canon = newer_sig, newer_canon

        elif attack == "non_maintainer":
            mallory = _new_profile(d / "mallory")
            m_ident = mallory.identity()
            # Publish a validly signed namespace for Mallory inside the served repo.
            m_wd = d / "work-mallory"
            gitutil.git(None, "clone", "--quiet", str(wd), str(m_wd))
            make_history(m_wd, 1, rng)
            gitutil.git(alice_repo.path, "fetch", "--quiet", str(m_wd),
                        f"HEAD:{ns_prefix(m_ident.nid)}refs/heads/main")
            sigrefs.publish(alice_repo, m_ident)
            res = sync_with_peer(bob, fetcher, rid, a_cfg.host, a_cfg.git_port)
            rejected = not res.accepted and bob_repo.sigrefs_oid(m_ident.nid) is None
            expected_sig, expected_canon = base_sig, base_canon
            wire_bytes = res.bytes_in + res.bytes_out

        elif attack == "gossip_replay":
            nb = Node(bob)
            a_ident = alice.identity()
            clock = messages.Clock()
            m_old = messages.make(a_ident, clock, "node", {
                "alias": "old",
                "addresses": [{"host": a_cfg.host, "gossip_port": a_cfg.gossip_port, "git_port": a_cfg.git_port}],
            })
            m_new = messages.make(a_ident, clock, "node", {
                "alias": "new",
                "addresses": [{"host": a_cfg.host, "gossip_port": a_cfg.gossip_port, "git_port": a_cfg.git_port}],
            })
            async def _replay():
                await nb.handle(m_new, len(messages.encode(m_new)))
                r1 = await nb.handle(m_new, len(messages.encode(m_new)))
                r2 = await nb.handle(m_old, len(messages.encode(m_old)))
                return r1, r2
            r1, r2 = asyncio.run(_replay())
            rejected = (r1 == [] and r2 == [] and nb.peers.get(a_ident.nid).alias == "new")
            expected_sig, expected_canon = base_sig, base_canon
            wire_bytes = len(messages.encode(m_old))

        elif attack == "truncated_pack":
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            srv.bind(("127.0.0.1", 0))
            srv.listen(4)
            tport = srv.getsockname()[1]

            def _serve_trunc():
                try:
                    conn, _ = srv.accept()
                    conn.recv(4096)
                    conn.sendall(b"0050truncated-incomplete-pkt")
                    conn.close()
                except OSError:
                    pass

            th = threading.Thread(target=_serve_trunc, daemon=True)
            th.start()
            try:
                try:
                    sync_with_peer(bob, fetcher, rid, "127.0.0.1", tport)
                    rejected = False
                except gitutil.GitError:
                    rejected = True
            finally:
                srv.close()
                th.join(timeout=1.0)
            expected_sig, expected_canon = base_sig, base_canon
            wire_bytes = 0

        else:
            raise ValueError(f"unknown attack: {attack}")

        elapsed = time.perf_counter() - t0
        ns_intact = bob_repo.sigrefs_oid(a_nid) == expected_sig
        canon_intact = canonical.compute(bob_repo).head == expected_canon
        try:
            gitutil.git(bob_repo.path, "fsck", "--full")
            fsck_ok = True
        except gitutil.GitError:
            fsck_ok = False
        intact = ns_intact and canon_intact and fsck_ok
        if attack in ("forged", "tampered", "rollback"):
            wire_bytes = res.bytes_in + res.bytes_out
    finally:
        fetcher.close()
        daemon.terminate()
        daemon.wait()

    return {
        "seed": seed,
        "attack": attack,
        "rejected": int(rejected),
        "intact": int(intact),
        "fsck_ok": int(fsck_ok),
        "seconds": round(elapsed, 4),
        "bytes": wire_bytes,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, nargs="+", default=[0, 1, 2, 3, 4])
    ap.add_argument("--history", type=int, default=10)
    ap.add_argument("--out", default=str(RESULTS / "exp7_security.csv"))
    a = ap.parse_args()
    attacks = ("forged", "tampered", "rollback", "non_maintainer", "gossip_replay", "truncated_pack")
    for s in a.seeds:
        for atk in attacks:
            row = _run_attack(s, atk, a.history)
            append_csv(a.out, row)
            print(row, flush=True)


if __name__ == "__main__":
    main()

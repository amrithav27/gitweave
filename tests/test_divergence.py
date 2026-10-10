"""Tests for divergence and reconciliation: R-CAN-4, R-CON-1..3.

Two delegates (threshold 1) work while disconnected (no nodes running), then
reconnect. Both must see the divergence, then converge after one merges.
"""

import asyncio
import time

import pytest

from gitweave import canonical, gitutil
from gitweave.gossip.node import Node
from gitweave.policy import Policy
from gitweave.replication.fetch import Fetcher, sync_with_peer
from gitweave.replication.serve import start_daemon
from gitweave.storage import Storage
from gitweave.workcopy import checkout, init_repo, push, remote_name, track
from tests.conftest import commit
from tests.test_gossip import seed_of


async def wait_until(pred, timeout=15.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        await asyncio.sleep(0.05)
    return False


def two_delegates(make_profile, make_workdir, tmp_path):
    alice = make_profile("alice", antientropy_interval=0.5)
    bob = make_profile("bob", antientropy_interval=0.5)
    bob_cfg = bob.config()
    bob_cfg.seeds = [seed_of(alice)]
    bob.save_config(bob_cfg)
    wd_a = make_workdir("alice")
    commit(wd_a, "a.txt", "line1\nline2\n")
    rid = init_repo(alice, wd_a, "proj",
                    delegates=[alice.identity().did, bob.identity().did], threshold=1)
    # Bob clones once while connected.
    Policy(bob.policy_path).add(rid)
    cfg = alice.config()
    d = start_daemon(alice.storage_dir, cfg.host, cfg.git_port)
    f = Fetcher()
    try:
        sync_with_peer(bob, f, rid, cfg.host, cfg.git_port)
    finally:
        f.close(); d.terminate(); d.wait()
    wd_b = tmp_path / "bob" / "work"
    checkout(bob, rid, wd_b)
    push(bob, wd_b)
    return alice, bob, rid, wd_a, wd_b


def canon(p, rid):
    return canonical.compute(Storage(p.storage_dir).repo(rid))


@pytest.mark.parametrize("conflict", [False, True])
def test_disconnected_delegates_diverge_then_reconcile(make_profile, make_workdir, tmp_path,
                                                       conflict):
    alice, bob, rid, wd_a, wd_b = two_delegates(make_profile, make_workdir, tmp_path)
    a_nid, b_nid = alice.identity().nid, bob.identity().nid

    # Disconnected: both commit and publish locally.
    commit(wd_a, "a.txt", "line1 alice\nline2\n")
    if conflict:
        commit(wd_b, "a.txt", "line1 bob\nline2\n")
    else:
        commit(wd_b, "b.txt", "bob's file\n")
    push(alice, wd_a)
    push(bob, wd_b)
    assert not canon(alice, rid).diverged     # alice can't see bob's commit yet

    async def scenario():
        na, nb = Node(alice), Node(bob)
        ta = asyncio.create_task(na.run())
        await asyncio.sleep(0.3)
        tb = asyncio.create_task(nb.run())
        try:
            def both_see_both():
                ra, rb = Storage(alice.storage_dir).repo(rid), Storage(bob.storage_dir).repo(rid)
                return (ra.sigrefs_digest().get(b_nid) == rb.sigrefs_oid(b_nid)
                        and rb.sigrefs_digest().get(a_nid) == ra.sigrefs_oid(a_nid))
            assert await wait_until(both_see_both)

            # R-CAN-4: both sides detect the divergence and hold at the merge-base.
            for p in (alice, bob):
                c = canon(p, rid)
                assert c.diverged and len(c.candidates) == 2

            # R-CON-1: alice merges bob's head in her own namespace.
            track(alice, wd_a)
            peer = remote_name(b_nid)
            if conflict:
                assert not gitutil.git_ok(wd_a, "merge", "--no-edit", f"{peer}/main")
                (wd_a / "a.txt").write_text("line1 alice+bob\nline2\n")
                gitutil.git(wd_a, "add", "a.txt")
                gitutil.git(wd_a, "commit", "--quiet", "--no-edit")
            else:
                gitutil.git(wd_a, "merge", "--quiet", "--no-edit", f"{peer}/main")
            merge = gitutil.rev_parse(wd_a, "HEAD")
            push(alice, wd_a)
            await na.control({"cmd": "announce", "rid": rid})

            # Threshold 1: the merge descends from both heads, so it is canonical
            # as soon as bob has it, before bob fast-forwards.
            assert await wait_until(lambda: canon(bob, rid).head == merge)
            assert not canon(bob, rid).diverged

            # R-CON-2: bob fast-forwards and republishes; both agree.
            track(bob, wd_b)
            gitutil.git(wd_b, "merge", "--quiet", "--ff-only", f"{remote_name(a_nid)}/main")
            push(bob, wd_b)
            await nb.control({"cmd": "announce", "rid": rid})
            assert await wait_until(
                lambda: Storage(alice.storage_dir).repo(rid).sigrefs_digest().get(b_nid)
                == Storage(bob.storage_dir).repo(rid).sigrefs_oid(b_nid))
            for p in (alice, bob):
                c = canon(p, rid)
                assert c.head == merge and not c.diverged
                assert set(c.heads.values()) == {merge}
        finally:
            na._stop.set(); nb._stop.set()
            await asyncio.gather(ta, tb, return_exceptions=True)

    asyncio.run(scenario())

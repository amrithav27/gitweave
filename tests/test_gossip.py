"""Tests for gossip: R-GOS-0..4, R-DISC-1..2, R-POL-1.

Nodes run in-process on one asyncio loop; each still has its own git daemon.
"""

import asyncio
import time

from gitweave.config import Seed
from gitweave.gossip import messages
from gitweave.gossip.node import Node
from gitweave.identity import Identity
from gitweave.policy import Policy
from gitweave.storage import Storage
from gitweave.workcopy import init_repo, push
from tests.conftest import commit


def seed_of(p) -> Seed:
    cfg = p.config()
    return Seed(p.identity().nid, cfg.host, cfg.gossip_port, cfg.git_port)


async def wait_until(pred, timeout=15.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        await asyncio.sleep(0.05)
    return False


def test_message_signature_and_tamper():
    ident, clock = Identity.generate(), messages.Clock()
    m = messages.make(ident, clock, "inventory", {"rids": ["rad:zX"]})
    messages.check(m)
    m2 = dict(m, body={"rids": ["rad:zY"]})
    try:
        messages.check(m2)
        assert False, "tampered message accepted"
    except messages.MessageError:
        pass
    assert messages.make(ident, clock, "node", {})["timestamp"] > m["timestamp"]


def test_three_nodes_converge_and_peer_exchange(make_profile, make_workdir):
    async def scenario():
        alice = make_profile("alice", antientropy_interval=60)
        wd = make_workdir("alice")
        commit(wd, "a.txt", "1")
        rid = init_repo(alice, wd, "proj")

        peers = {}
        for name in ("bob", "carol"):
            p = make_profile(name, antientropy_interval=60, seeds=[seed_of(alice)])
            Policy(p.policy_path).add(rid)
            peers[name] = p
        dave = make_profile("dave", antientropy_interval=60, seeds=[seed_of(alice)])  # not following

        nodes = [Node(p) for p in (alice, peers["bob"], peers["carol"], dave)]
        tasks = []
        tasks.append(asyncio.create_task(nodes[0].run()))
        await asyncio.sleep(0.3)
        for n in nodes[1:]:
            tasks.append(asyncio.create_task(n.run()))
        try:
            a_nid = alice.identity().nid

            def head(p):
                st = Storage(p.storage_dir)
                return st.repo(rid).sigrefs_digest().get(a_nid) if st.exists(rid) else None

            # No explicit announce: alice sends refs to each peer whose
            # inventory newly lists rid. Anti-entropy is set to 60 s, so it
            # cannot be what delivers here.
            target = Storage(alice.storage_dir).repo(rid).sigrefs_oid(a_nid)
            assert await wait_until(lambda: all(head(p) == target for p in peers.values()))

            # New commit propagates.
            commit(wd, "a.txt", "2")
            push(alice, wd)
            await nodes[0].control({"cmd": "announce", "rid": rid})
            target = Storage(alice.storage_dir).repo(rid).sigrefs_oid(a_nid)
            assert await wait_until(lambda: all(head(p) == target for p in peers.values()))

            # Peer exchange: bob learned carol through alice.
            assert nodes[1].peers.get(peers["carol"].identity().nid) is not None
            # R-POL-1: dave does not follow, so has nothing.
            assert not Storage(dave.storage_dir).exists(rid)
            # Gossip bytes are counted separately.
            assert nodes[0].gossip_bytes_out > 0
        finally:
            for n in nodes:
                n._stop.set()
            await asyncio.gather(*tasks, return_exceptions=True)

    asyncio.run(scenario())


def test_antientropy_recovers_dropped_announcements(make_profile, make_workdir):
    async def scenario():
        alice = make_profile("alice", antientropy_interval=60)
        wd = make_workdir("alice")
        commit(wd, "a.txt", "1")
        rid = init_repo(alice, wd, "proj")
        bob = make_profile("bob", antientropy_interval=0.5, drop_rate=1.0, seed_rng=1,
                           seeds=[seed_of(alice)])
        Policy(bob.policy_path).add(rid)
        na, nb = Node(alice), Node(bob)
        ta = asyncio.create_task(na.run())
        await asyncio.sleep(0.3)
        tb = asyncio.create_task(nb.run())
        try:
            target = Storage(alice.storage_dir).repo(rid).sigrefs_oid(alice.identity().nid)
            ok = await wait_until(lambda: Storage(bob.storage_dir).exists(rid) and
                                  Storage(bob.storage_dir).repo(rid).sigrefs_digest()
                                  .get(alice.identity().nid) == target)
            assert ok, "anti-entropy did not deliver"
        finally:
            na._stop.set(); nb._stop.set()
            await asyncio.gather(ta, tb, return_exceptions=True)

    asyncio.run(scenario())


def test_policy_scope_delegates(tmp_path):
    """R-POL-2: scope 'delegates' accepts delegates plus listed nids only."""
    pol = Policy(tmp_path / "policy.json")
    pol.add("rad:zR", scope="delegates", nids=["zExtra"])
    assert pol.accepts("rad:zR", "zDel", delegates=["zDel"])
    assert pol.accepts("rad:zR", "zExtra", delegates=["zDel"])
    assert not pol.accepts("rad:zR", "zOther", delegates=["zDel"])
    assert pol.accepts("rad:zR", "zOther", delegates=None)     # doc unknown yet: bootstrap
    assert not pol.accepts("rad:zNotFollowed", "zDel", delegates=["zDel"])


def test_peer_table_bounded_and_keeps_seeds():
    """R-DISC-2: when full, the least recently seen non-seed peer is evicted."""
    from gitweave.gossip.peers import PeerTable
    t = PeerTable("zSelf", max_peers=3)
    t.add_seed(Seed("zSeed", "h", 1, 2))
    t.upsert("zA", "h", 1, 2).last_seen = 10
    t.upsert("zB", "h", 1, 2).last_seen = 20
    t.upsert("zC", "h", 1, 2)
    assert set(t.peers) == {"zSeed", "zB", "zC"}
    assert t.upsert("zSelf", "h", 1, 2) is None


def test_replayed_gossip_message_dropped(make_profile):
    """R-GOS-2 / R-EXP-7: duplicate and older-timestamp gossip messages are dropped."""
    async def scenario():
        alice = make_profile("alice")
        bob = make_profile("bob")
        nb = Node(bob)
        a_ident = alice.identity()
        clock = messages.Clock()
        m_old = messages.make(a_ident, clock, "node", {
            "alias": "old-alias",
            "addresses": [{"host": "127.0.0.1", "gossip_port": 9001, "git_port": 9002}],
        })
        m_new = messages.make(a_ident, clock, "node", {
            "alias": "new-alias",
            "addresses": [{"host": "127.0.0.1", "gossip_port": 9001, "git_port": 9002}],
        })

        await nb.handle(m_new, 100)
        assert nb.peers.get(a_ident.nid).alias == "new-alias"

        # Exact replay and older-timestamp replay must both be ignored.
        assert await nb.handle(m_new, 100) == []
        assert await nb.handle(m_old, 100) == []
        assert nb.peers.get(a_ident.nid).alias == "new-alias"

    asyncio.run(scenario())

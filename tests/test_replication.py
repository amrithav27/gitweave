"""Tests for replication: R-REP-1..5, R-NS-3..4, R-POL-1."""

import pytest

from gitweave import gitutil, sigrefs
from gitweave.policy import Policy
from gitweave.replication.fetch import Fetcher, sync_with_peer
from gitweave.replication.serve import start_daemon
from gitweave.storage import Storage, ns_prefix
from gitweave.workcopy import init_repo, push
from tests.conftest import commit


@pytest.fixture
def alice_serving(make_profile, make_workdir):
    alice = make_profile("alice")
    wd = make_workdir("alice")
    commit(wd, "a.txt", "1")
    rid = init_repo(alice, wd, "proj")
    cfg = alice.config()
    daemon = start_daemon(alice.storage_dir, cfg.host, cfg.git_port)
    fetcher = Fetcher()
    yield alice, wd, rid, cfg, fetcher
    fetcher.close()
    daemon.terminate()
    daemon.wait()


def test_clone_then_incremental(alice_serving, make_profile):
    alice, wd, rid, cfg, fetcher = alice_serving
    bob = make_profile("bob")
    Policy(bob.policy_path).add(rid)

    first = sync_with_peer(bob, fetcher, rid, cfg.host, cfg.git_port)
    a = alice.identity().nid
    assert list(first.accepted) == [a] and not first.rejected
    assert first.bytes_in > 0
    repo = Storage(bob.storage_dir).repo(rid)
    assert repo.doc().name == "proj"
    assert gitutil.rev_parse(repo.path, "refs/heads/main") == gitutil.rev_parse(wd, "HEAD")

    # No change -> nothing fetched beyond the ref listing.
    again = sync_with_peer(bob, fetcher, rid, cfg.host, cfg.git_port)
    assert again.up_to_date and not again.accepted

    # One new commit -> only that is fetched.
    commit(wd, "b.txt", "x" * 50_000)
    push(alice, wd)
    inc = sync_with_peer(bob, fetcher, rid, cfg.host, cfg.git_port)
    assert list(inc.accepted) == [a]
    assert gitutil.rev_parse(repo.path, "refs/heads/main") == gitutil.rev_parse(wd, "HEAD")


def test_unfollowed_repo_is_ignored(alice_serving, make_profile):
    alice, wd, rid, cfg, fetcher = alice_serving
    bob = make_profile("bob")       # does not follow rid
    res = sync_with_peer(bob, fetcher, rid, cfg.host, cfg.git_port)
    assert res.up_to_date and not res.accepted


def test_bad_signature_never_reaches_namespace(alice_serving, make_profile):
    alice, wd, rid, cfg, fetcher = alice_serving
    a = alice.identity()
    # Corrupt alice's served sigrefs: same refs, signature from someone else.
    repo = Storage(alice.storage_dir).repo(rid)
    rec = sigrefs.read(repo, repo.sigrefs_oid(a.nid))
    bad_sig = make_profile("mallory").identity().sign(b"junk")
    tree = gitutil.mktree(repo.path, {"refs": gitutil.hash_object(repo.path, rec.refs_blob),
                                      "signature": gitutil.hash_object(repo.path, bad_sig)})
    forged = gitutil.commit_tree(repo.path, tree, "forged", parents=[rec.oid])
    gitutil.update_ref(repo.path, ns_prefix(a.nid) + "refs/rad/sigrefs", forged)

    bob = make_profile("bob")
    Policy(bob.policy_path).add(rid)
    res = sync_with_peer(bob, fetcher, rid, cfg.host, cfg.git_port)
    assert a.nid in res.rejected
    bob_repo = Storage(bob.storage_dir).repo(rid)
    assert bob_repo.namespace_refs(a.nid) == {}
    assert bob_repo.staged_refs(a.nid) == {}


def test_rollback_rejected(alice_serving, make_profile):
    """R-REP-5: an older (but validly signed) record must not replace a newer one."""
    alice, wd, rid, cfg, fetcher = alice_serving
    a = alice.identity()
    bob = make_profile("bob")
    Policy(bob.policy_path).add(rid)
    repo = Storage(alice.storage_dir).repo(rid)
    old = repo.sigrefs_oid(a.nid)
    commit(wd, "a.txt", "2")
    push(alice, wd)
    sync_with_peer(bob, fetcher, rid, cfg.host, cfg.git_port)
    newest = Storage(bob.storage_dir).repo(rid).sigrefs_oid(a.nid)

    # A relay serves the old record again.
    gitutil.update_ref(repo.path, ns_prefix(a.nid) + "refs/rad/sigrefs", old)
    res = sync_with_peer(bob, fetcher, rid, cfg.host, cfg.git_port)
    assert not res.accepted
    assert Storage(bob.storage_dir).repo(rid).sigrefs_oid(a.nid) == newest


def test_relay_serves_third_party_namespace(alice_serving, make_profile):
    """Carol fetches Alice's namespace from Bob; signatures make the relay safe."""
    alice, wd, rid, cfg, fetcher = alice_serving
    bob = make_profile("bob")
    Policy(bob.policy_path).add(rid)
    sync_with_peer(bob, fetcher, rid, cfg.host, cfg.git_port)
    bcfg = bob.config()
    d = start_daemon(bob.storage_dir, bcfg.host, bcfg.git_port)
    try:
        carol = make_profile("carol")
        Policy(carol.policy_path).add(rid)
        res = sync_with_peer(carol, fetcher, rid, bcfg.host, bcfg.git_port)
        assert alice.identity().nid in res.accepted
    finally:
        d.terminate()
        d.wait()

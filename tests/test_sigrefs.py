"""Tests for signed refs: R-NS-2, R-ID-3."""

import pytest

from gitweave import gitutil, sigrefs
from gitweave.storage import SIGREFS, Storage
from gitweave.workcopy import init_repo
from tests.conftest import commit


def _setup(make_profile, make_workdir):
    p = make_profile("alice")
    wd = make_workdir("alice")
    commit(wd, "a.txt", "1")
    rid = init_repo(p, wd, "proj")
    return p, wd, Storage(p.storage_dir).repo(rid)


def test_publish_lists_namespace_and_verifies(make_profile, make_workdir):
    p, wd, repo = _setup(make_profile, make_workdir)
    ident = p.identity()
    oid = repo.sigrefs_oid(ident.nid)
    rec = sigrefs.verify_record(repo, ident.nid, oid)
    assert rec.refs["refs/heads/main"] == gitutil.rev_parse(wd, "HEAD")
    assert "refs/rad/id" in rec.refs
    assert SIGREFS not in rec.refs
    # Nothing changed -> no new record.
    assert sigrefs.publish(repo, ident) is None


def test_new_record_chains_to_parent(make_profile, make_workdir):
    p, wd, repo = _setup(make_profile, make_workdir)
    ident = p.identity()
    first = repo.sigrefs_oid(ident.nid)
    commit(wd, "a.txt", "2")
    gitutil.git(wd, "push", "--quiet", "rad")
    second = sigrefs.publish(repo, ident)
    assert gitutil.commit_parents(repo.path, second) == [first]


def test_wrong_signer_and_tampered_refs_rejected(make_profile, make_workdir):
    p, wd, repo = _setup(make_profile, make_workdir)
    ident = p.identity()
    oid = repo.sigrefs_oid(ident.nid)
    other = make_profile("mallory").identity()
    with pytest.raises(sigrefs.SigrefsError):
        sigrefs.verify_record(repo, other.nid, oid)

    # Swap the refs blob but keep the original signature.
    rec = sigrefs.read(repo, oid)
    fake = sigrefs.encode_refs({"refs/heads/main": "0" * 40})
    tree = gitutil.mktree(repo.path, {"refs": gitutil.hash_object(repo.path, fake),
                                      "signature": gitutil.hash_object(repo.path, rec.signature)})
    forged = gitutil.commit_tree(repo.path, tree, "forged")
    with pytest.raises(sigrefs.SigrefsError):
        sigrefs.verify_record(repo, ident.nid, forged)


def test_reparented_record_rejected(make_profile, make_workdir):
    """A relay cannot attach an old signed refs blob to a new parent."""
    p, wd, repo = _setup(make_profile, make_workdir)
    ident = p.identity()
    first = repo.sigrefs_oid(ident.nid)
    commit(wd, "a.txt", "2")
    gitutil.git(wd, "push", "--quiet", "rad")
    second = sigrefs.publish(repo, ident)
    old_tree = gitutil.git(repo.path, "rev-parse", first + "^{tree}")
    replay = gitutil.commit_tree(repo.path, old_tree, "replay", parents=[second])
    with pytest.raises(sigrefs.SigrefsError):
        sigrefs.verify_record(repo, ident.nid, replay)

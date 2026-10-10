"""Tests for identity: R-ID-1..4."""

import os

import pytest

from gitweave import gitutil
from gitweave.identity import Identity, b58decode, b58encode, public_from_nid, verify
from gitweave.project import IdentityDoc, check_rid, load_doc, rid_from_blob_oid, write_doc


def test_base58_roundtrip():
    for data in [b"", b"\0", b"\0\0\x01", os.urandom(34), b"hello world"]:
        assert b58decode(b58encode(data)) == data
    # Known vector (Bitcoin base58).
    assert b58encode(b"hello world") == "StV1DL6CwTryKyV"


def test_did_key_format_and_roundtrip(tmp_path):
    ident = Identity.generate()
    assert ident.nid.startswith("z6Mk")          # 0xed01 prefix always gives z6Mk
    assert ident.did == "did:key:" + ident.nid
    assert len(public_from_nid(ident.did)) == 32
    ident.save(tmp_path)
    assert (tmp_path / "ed25519.pem").stat().st_mode & 0o777 == 0o600
    assert Identity.load(tmp_path).nid == ident.nid


def test_sign_verify_rejects_tampering():
    a, b = Identity.generate(), Identity.generate()
    sig = a.sign(b"msg")
    assert verify(a.nid, b"msg", sig)
    assert not verify(a.nid, b"msg2", sig)
    assert not verify(b.nid, b"msg", sig)
    assert not verify("zNotAKey", b"msg", sig)


def test_rid_is_hash_of_initial_doc(tmp_path):
    repo = gitutil.init_bare(tmp_path / "r")
    a = Identity.generate()
    doc = IdentityDoc("p", "d", "main", [a.did], 1)
    rid, commit = write_doc(repo, doc)
    check_rid(rid)
    assert rid == rid_from_blob_oid(gitutil.hash_object(None, doc.to_bytes(), write=False))
    assert load_doc(repo, commit, rid) == doc
    other = IdentityDoc("q", "d", "main", [a.did], 1)
    _, commit2 = write_doc(repo, other)
    with pytest.raises(ValueError):
        load_doc(repo, commit2, rid)


def test_threshold_bounds():
    a = Identity.generate()
    with pytest.raises(ValueError):
        IdentityDoc("p", "", "main", [a.did], 2)

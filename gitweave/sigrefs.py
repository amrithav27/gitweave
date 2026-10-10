"""Create and verify signed refs records (R-NS-2).

A sigrefs record is a commit at refs/namespaces/<nid>/refs/rad/sigrefs whose
tree has two blobs:
    refs       the namespace's refs in `git show-ref` format ("<oid> <ref>\\n", sorted)
    signature  Ed25519 signature by <nid> over the signed payload below

Signed payload = "gitweave-sigrefs-v1\\n" + rid + "\\n" + parent sigrefs oid
(or empty) + "\\n" + refs blob. Including the RID stops a record being replayed
into another repo. Including the parent oid stops a relay attaching an old
`refs` blob to a new commit to roll a peer back (R-REP-5 relies on the chain).
"""

from dataclasses import dataclass

from . import gitutil
from .identity import Identity, short, verify
from .storage import SIGREFS, Repo, ns_prefix

MAGIC = b"gitweave-sigrefs-v1\n"


class SigrefsError(ValueError):
    pass


@dataclass
class SignedRefs:
    oid: str                    # the sigrefs commit
    parent: str | None
    refs: dict[str, str]        # 'refs/heads/main' -> oid
    signature: bytes
    refs_blob: bytes            # exact bytes that were signed


def encode_refs(refs: dict[str, str]) -> bytes:
    return "".join(f"{oid} {name}\n" for name, oid in sorted(refs.items())).encode()


def decode_refs(data: bytes) -> dict[str, str]:
    refs = {}
    for line in data.decode().splitlines():
        oid, name = line.split(" ", 1)
        refs[name] = oid
    return refs


def signed_payload(rid: str, parent: str | None, refs_blob: bytes) -> bytes:
    return MAGIC + f"{rid}\n{parent or ''}\n".encode() + refs_blob


def publish(repo: Repo, ident: Identity) -> str | None:
    """Sign the current refs of our own namespace. Returns the new sigrefs oid,
    or None if nothing changed since the last record."""
    current = repo.namespace_refs(ident.nid)
    parent = current.pop(SIGREFS, None)
    if parent and read(repo, parent).refs == current:
        return None
    refs_blob = encode_refs(current)
    sig = ident.sign(signed_payload(repo.rid, parent, refs_blob))
    tree = gitutil.mktree(repo.path, {
        "refs": gitutil.hash_object(repo.path, refs_blob),
        "signature": gitutil.hash_object(repo.path, sig),
    })
    commit = gitutil.commit_tree(repo.path, tree, "Update signed refs",
                                 parents=[parent] if parent else [])
    # Compare-and-swap: fail rather than clobber a concurrent publish.
    gitutil.update_ref(repo.path, ns_prefix(ident.nid) + SIGREFS, commit,
                       parent or gitutil.ZERO_OID)
    return commit


def read(repo: Repo, oid: str) -> SignedRefs:
    try:
        entries = gitutil.tree_entries(repo.path, oid)
        refs_blob = gitutil.cat_blob(repo.path, entries["refs"])
        sig = gitutil.cat_blob(repo.path, entries["signature"])
        parents = gitutil.commit_parents(repo.path, oid)
    except (KeyError, gitutil.GitError) as e:
        raise SigrefsError(f"malformed sigrefs commit {oid}: {e}") from e
    if len(parents) > 1:
        raise SigrefsError(f"sigrefs commit {oid} has more than one parent")
    return SignedRefs(oid, parents[0] if parents else None, decode_refs(refs_blob), sig, refs_blob)


def verify_record(repo: Repo, nid: str, oid: str) -> SignedRefs:
    """Read a sigrefs commit and check its signature against nid. Raises SigrefsError."""
    rec = read(repo, oid)
    payload = signed_payload(repo.rid, rec.parent, rec.refs_blob)
    if not verify(short(nid), payload, rec.signature):
        raise SigrefsError(f"bad signature on sigrefs {oid} for {nid}")
    return rec

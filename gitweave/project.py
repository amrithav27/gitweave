"""Repository identity document and repo ID (R-ID-4).

The doc is canonical JSON (sorted keys, no whitespace), stored as `doc.json` in
a commit at refs/namespaces/<nid>/refs/rad/id. RID = 'rad:' + base58btc of the
SHA-1 of the *initial* doc blob (`git hash-object`), as in Radicle.

Simplification: the doc is immutable after creation. Changing delegates would
need a threshold-signed update, which is not implemented.
"""

import json
from dataclasses import dataclass

from . import gitutil
from .identity import b58decode, b58encode, did, short

DOC_FILE = "doc.json"


@dataclass
class IdentityDoc:
    name: str
    description: str
    default_branch: str
    delegates: list[str]        # did:key:...
    threshold: int

    def __post_init__(self):
        self.delegates = sorted(did(d) for d in self.delegates)
        if not 1 <= self.threshold <= len(self.delegates):
            raise ValueError(f"threshold {self.threshold} not in 1..{len(self.delegates)}")

    def to_bytes(self) -> bytes:
        doc = {
            "delegates": self.delegates,
            "threshold": self.threshold,
            "payload": {"xyz.radicle.project": {
                "name": self.name,
                "description": self.description,
                "defaultBranch": self.default_branch,
            }},
        }
        return json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()

    @classmethod
    def from_bytes(cls, data: bytes) -> "IdentityDoc":
        d = json.loads(data)
        p = d["payload"]["xyz.radicle.project"]
        return cls(p["name"], p["description"], p["defaultBranch"],
                   d["delegates"], d["threshold"])

    @property
    def delegate_nids(self) -> list[str]:
        return [short(d) for d in self.delegates]


def rid_from_blob_oid(oid: str) -> str:
    return "rad:z" + b58encode(bytes.fromhex(oid))


def rid_dirname(rid: str) -> str:
    """Storage directory / URL path for a RID ('rad:z...' -> 'z...')."""
    return rid.removeprefix("rad:")


def check_rid(rid: str):
    if not rid.startswith("rad:z") or len(b58decode(rid[5:])) != 20:
        raise ValueError(f"malformed RID: {rid}")


def write_doc(repo, doc: IdentityDoc) -> tuple[str, str]:
    """Write the doc as a root commit. Returns (rid, commit oid)."""
    blob = gitutil.hash_object(repo, doc.to_bytes())
    tree = gitutil.mktree(repo, {DOC_FILE: blob})
    commit = gitutil.commit_tree(repo, tree, "Initialize identity document")
    return rid_from_blob_oid(blob), commit


def load_doc(repo, id_commit: str, rid: str) -> IdentityDoc:
    """Read and check a doc commit: its root commit's doc blob must hash to the RID."""
    roots = gitutil.git(repo, "rev-list", "--max-parents=0", id_commit).split()
    if len(roots) != 1:
        raise ValueError("identity history must have exactly one root")
    root_blob = gitutil.tree_entries(repo, roots[0]).get(DOC_FILE)
    if root_blob is None or rid_from_blob_oid(root_blob) != rid:
        raise ValueError(f"identity document does not match {rid}")
    if id_commit != roots[0]:
        raise ValueError("identity document updates are not supported")
    return IdentityDoc.from_bytes(gitutil.cat_blob(repo, root_blob))

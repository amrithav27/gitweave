"""Per-peer namespaces and staging refs (R-NS-1, R-NS-3, R-NS-4).

Layout of one repo (bare, one per RID, shared object store):
    refs/namespaces/<nid>/refs/heads/...      each peer's branches
    refs/namespaces/<nid>/refs/rad/id         identity doc commit
    refs/namespaces/<nid>/refs/rad/sigrefs    signed refs (see sigrefs.py)
    refs/gw-staging/<nid>/...                 fetched, not yet verified (hidden)
    refs/heads/<defaultBranch>                canonical, derived (canonical.py)
    refs/rad/id                               verified identity doc
"""

from pathlib import Path

from . import gitutil
from .identity import short
from .project import IdentityDoc, check_rid, load_doc, rid_dirname

NS = "refs/namespaces/"
STAGING = "refs/gw-staging/"
SIGREFS = "refs/rad/sigrefs"
RAD_ID = "refs/rad/id"


def ns_prefix(nid: str) -> str:
    return f"{NS}{short(nid)}/"


def staging_prefix(nid: str) -> str:
    return f"{STAGING}{short(nid)}/"


class Storage:
    def __init__(self, root: Path):
        self.root = Path(root)

    def path(self, rid: str) -> Path:
        check_rid(rid)
        return self.root / rid_dirname(rid)

    def exists(self, rid: str) -> bool:
        return (self.path(rid) / "HEAD").exists()

    def create(self, rid: str) -> Path:
        return gitutil.init_bare(self.path(rid))

    def rids(self) -> list[str]:
        if not self.root.exists():
            return []
        return sorted("rad:" + p.name for p in self.root.iterdir() if (p / "HEAD").exists())

    def repo(self, rid: str) -> "Repo":
        return Repo(rid, self.path(rid))


class Repo:
    def __init__(self, rid: str, path: Path):
        self.rid = rid
        self.path = path

    def namespaces(self) -> list[str]:
        """NIDs ('z...') that have any refs here."""
        seen = set()
        for ref in gitutil.for_each_ref(self.path, NS):
            seen.add(ref[len(NS):].split("/", 1)[0])
        return sorted(seen)

    def namespace_refs(self, nid: str) -> dict[str, str]:
        """Refs of one namespace, with the prefix stripped ('refs/heads/main' -> oid)."""
        prefix = ns_prefix(nid)
        return {ref[len(prefix):]: oid
                for ref, oid in gitutil.for_each_ref(self.path, prefix).items()}

    def staged_refs(self, nid: str) -> dict[str, str]:
        prefix = staging_prefix(nid)
        return {ref[len(prefix):]: oid
                for ref, oid in gitutil.for_each_ref(self.path, prefix).items()}

    def sigrefs_oid(self, nid: str) -> str | None:
        return gitutil.rev_parse(self.path, ns_prefix(nid) + SIGREFS)

    def sigrefs_digest(self) -> dict[str, str]:
        """{nid: sigrefs commit oid} for every namespace; used by gossip and anti-entropy."""
        out = {}
        for ref, oid in gitutil.for_each_ref(self.path, NS).items():
            nid, rest = ref[len(NS):].split("/", 1)
            if rest == SIGREFS:
                out[nid] = oid
        return out

    def clear_staging(self, nid: str | None = None):
        prefix = staging_prefix(nid) if nid else STAGING
        refs = gitutil.for_each_ref(self.path, prefix)
        gitutil.update_refs(self.path, {r: None for r in refs})

    def doc(self) -> IdentityDoc:
        """The verified identity doc. Promotes a delegate's copy to refs/rad/id on first use."""
        oid = gitutil.rev_parse(self.path, RAD_ID)
        if oid:
            return load_doc(self.path, oid, self.rid)
        for nid in self.namespaces():
            cand = gitutil.rev_parse(self.path, ns_prefix(nid) + RAD_ID)
            if not cand:
                continue
            try:
                doc = load_doc(self.path, cand, self.rid)
            except ValueError:
                continue
            gitutil.update_ref(self.path, RAD_ID, cand)
            return doc
        raise LookupError(f"no valid identity document for {self.rid}")

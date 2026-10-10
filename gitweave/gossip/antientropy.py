"""Periodic ref-digest exchange with a random peer (R-GOS-3).

Push-pull: A sends its digest {rid: {nid: sigrefs}} for every followed repo;
B replies with its own. Each side then fetches, from the other, the
namespaces where the other holds something it lacks. This repairs missed
announcements and catches up a peer coming back from a partition.
"""

from .. import gitutil
from ..policy import Policy
from ..storage import Storage


def local_digest(storage: Storage, policy: Policy) -> dict[str, dict[str, str]]:
    return {rid: storage.repo(rid).sigrefs_digest()
            for rid in storage.rids() if policy.is_following(rid)}


def wanted(storage: Storage, policy: Policy, theirs: dict[str, dict[str, str]],
           self_nid: str) -> dict[str, dict[str, str]]:
    """Namespaces in `theirs` that we follow and don't have (or have an older record of).
    Returns {rid: {nid: their sigrefs oid}}, only for rids with something to fetch."""
    out = {}
    for rid, refs in theirs.items():
        if not policy.is_following(rid):
            continue
        if not storage.exists(rid):
            want = {n: o for n, o in refs.items() if n != self_nid}
        else:
            repo = storage.repo(rid)
            ours = repo.sigrefs_digest()
            want = {}
            for nid, oid in refs.items():
                if nid == self_nid or ours.get(nid) == oid:
                    continue
                # Their record is one we've already superseded: nothing to get.
                if (nid in ours and gitutil.has_object(repo.path, oid)
                        and gitutil.is_ancestor(repo.path, oid, ours[nid])):
                    continue
                want[nid] = oid
        if want:
            out[rid] = want
    return out

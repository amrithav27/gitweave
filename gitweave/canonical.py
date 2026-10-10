"""Derive canonical branch, detect divergence (R-CAN-1..4).

Votes: a delegate votes for its head commit and every ancestor of it.
Canonical = newest commit with >= threshold votes.

The commits with >= t votes are exactly the common ancestors of some t-subset
of delegates' heads, so the *maximal* ones are among the merge-bases of each
t-subset. If one maximal candidate descends from all others, it is canonical.
Otherwise the delegates have diverged: we report the maximal candidates and
hold canonical at their merge-base, which never discards anyone's work.
"""

from dataclasses import dataclass, field
from itertools import combinations

from . import gitutil
from .storage import Repo, ns_prefix


@dataclass
class Canonical:
    branch: str
    head: str | None                          # None: not enough delegate heads yet
    heads: dict[str, str] = field(default_factory=dict)   # delegate nid -> head
    candidates: list[str] = field(default_factory=list)   # maximal commits with >= t votes
    diverged: bool = False


def delegate_heads(repo: Repo, branch: str, delegates: list[str]) -> dict[str, str]:
    heads = {}
    for nid in delegates:
        oid = gitutil.rev_parse(repo.path, ns_prefix(nid) + f"refs/heads/{branch}")
        if oid:
            heads[nid] = oid
    return heads


def compute(repo: Repo) -> Canonical:
    doc = repo.doc()
    branch, t = doc.default_branch, doc.threshold
    heads = delegate_heads(repo, branch, doc.delegate_nids)
    if len(heads) < t:
        return Canonical(branch, None, heads)

    cands = set()
    # Subsets of *delegates*, not of distinct heads: two delegates on the same
    # commit are two votes. n is small (a handful of delegates), so C(n, t)
    # merge-base calls is cheap.
    for subset in combinations(sorted(heads), t):
        base = gitutil.merge_base(repo.path, *sorted({heads[n] for n in subset}))
        if base:
            cands.add(base)
    if not cands:
        return Canonical(branch, None, heads)

    maximal = sorted(c for c in cands
                     if not any(o != c and gitutil.is_ancestor(repo.path, c, o) for o in cands))
    if len(maximal) == 1:
        return Canonical(branch, maximal[0], heads, maximal)
    return Canonical(branch, gitutil.merge_base(repo.path, *maximal), heads, maximal, diverged=True)


def update(repo: Repo) -> Canonical:
    """Recompute and write refs/heads/<defaultBranch>. Nobody writes it directly."""
    result = compute(repo)
    ref = f"refs/heads/{result.branch}"
    if result.head:
        gitutil.update_ref(repo.path, ref, result.head)
        gitutil.git(repo.path, "symbolic-ref", "HEAD", ref)
    return result

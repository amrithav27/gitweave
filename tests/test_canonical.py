"""Tests for the canonical rule: R-CAN-1..4.

Builds delegate namespaces directly in one bare repo, so no networking.
"""


from gitweave import canonical, gitutil
from gitweave.identity import Identity
from gitweave.project import IdentityDoc, write_doc
from gitweave.storage import RAD_ID, Repo, ns_prefix


class Graph:
    def __init__(self, tmp_path, n_delegates, threshold):
        self.ids = [Identity.generate() for _ in range(n_delegates)]
        path = gitutil.init_bare(tmp_path / "repo")
        doc = IdentityDoc("p", "", "main", [i.did for i in self.ids], threshold)
        rid, idc = write_doc(path, doc)
        gitutil.update_ref(path, RAD_ID, idc)
        self.repo = Repo(rid, path)
        self.empty_tree = gitutil.mktree(path, {})
        self.n = 0

    def c(self, *parents):
        self.n += 1
        return gitutil.commit_tree(self.repo.path, self.empty_tree, f"c{self.n}", parents)

    def head(self, i, oid):
        gitutil.update_ref(self.repo.path, ns_prefix(self.ids[i].nid) + "refs/heads/main", oid)


def test_single_maintainer(tmp_path):
    g = Graph(tmp_path, 1, 1)
    assert canonical.compute(g.repo).head is None
    a = g.c()
    b = g.c(a)
    g.head(0, b)
    res = canonical.update(g.repo)
    assert res.head == b and not res.diverged
    assert gitutil.rev_parse(g.repo.path, "refs/heads/main") == b


def test_two_of_three_takes_newest_agreed(tmp_path):
    g = Graph(tmp_path, 3, 2)
    a = g.c(); b = g.c(a); c = g.c(b)
    g.head(0, c); g.head(1, b); g.head(2, a)
    # c has 1 vote, b has 2 (0 and 1), a has 3.
    assert canonical.compute(g.repo).head == b


def test_threshold_not_reached(tmp_path):
    g = Graph(tmp_path, 3, 3)
    a = g.c()
    g.head(0, a); g.head(1, a)
    assert canonical.compute(g.repo).head is None


def test_divergence_detected_and_held_at_merge_base(tmp_path):
    g = Graph(tmp_path, 2, 1)
    base = g.c()
    x = g.c(base); y = g.c(base)
    g.head(0, x); g.head(1, y)
    res = canonical.compute(g.repo)
    assert res.diverged
    assert set(res.candidates) == {x, y}
    assert res.head == base


def test_merge_resolves_divergence(tmp_path):
    g = Graph(tmp_path, 2, 1)
    base = g.c(); x = g.c(base); y = g.c(base)
    m = g.c(x, y)
    g.head(0, m); g.head(1, y)   # delegate 0 merged, 1 not yet fast-forwarded
    res = canonical.compute(g.repo)
    assert res.head == m and not res.diverged


def test_duplicate_heads_count_as_separate_votes(tmp_path):
    """3-of-4 where two delegates share a head: subsets must be over delegates."""
    g = Graph(tmp_path, 4, 3)
    base = g.c(); x = g.c(base); y = g.c(x); z = g.c(base)
    g.head(0, y); g.head(1, y); g.head(2, x); g.head(3, z)
    # x: votes from 0, 1, 2 -> 3. y: 2 votes. base: 4.
    assert canonical.compute(g.repo).head == x

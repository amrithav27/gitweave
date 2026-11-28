"""Compare refs, fetch missing objects, verify, promote (R-REP-2..5).

One sync with one peer:
 1. Get the peer's {nid: sigrefs oid} (from a gossip announcement, or `git ls-remote`).
 2. Keep namespaces that policy accepts and whose sigrefs differ from ours,
    skipping any where we already hold a newer record (R-REP-2).
 3. `git fetch` those namespaces into refs/gw-staging/<nid>/ (R-NS-4). Git's
    have/want negotiation sends only objects we lack (R-REP-3).
 4. Per namespace: verify the sigrefs signature, require it to descend from
    the record we hold (no rollback, R-REP-5), require every signed oid to be
    present, then set the namespace refs to exactly the signed values.
 5. Clear staging. Rejected objects stay unreachable until `git gc`.
"""

import threading
import time
from dataclasses import dataclass, field

from .. import canonical, gitutil, sigrefs
from ..metrics.proxy import CountingProxy
from ..metrics.timing import log_event
from ..policy import Policy
from ..project import rid_dirname
from ..storage import NS, SIGREFS, Repo, Storage, ns_prefix, staging_prefix


@dataclass
class FetchResult:
    rid: str
    peer: str                                   # host:port
    accepted: dict[str, str] = field(default_factory=dict)   # nid -> new sigrefs oid
    rejected: dict[str, str] = field(default_factory=dict)   # nid -> reason
    up_to_date: bool = False
    bytes_in: int = 0
    bytes_out: int = 0
    seconds: float = 0.0

    def as_event(self) -> dict:
        return {"rid": self.rid, "peer": self.peer, "accepted": self.accepted,
                "rejected": self.rejected, "up_to_date": self.up_to_date,
                "bytes_in": self.bytes_in, "bytes_out": self.bytes_out,
                "seconds": round(self.seconds, 6)}


class Fetcher:
    """Fetches through one counting proxy per remote daemon, so bytes are per peer."""

    def __init__(self, count_bytes: bool = True):
        self.count_bytes = count_bytes
        self._proxies: dict[tuple[str, int], CountingProxy] = {}
        self._locks: dict[tuple[str, int], threading.Lock] = {}
        self._guard = threading.Lock()

    def close(self):
        for p in self._proxies.values():
            p.close()

    def _endpoint(self, host, port):
        key = (host, port)
        with self._guard:
            if key not in self._locks:
                self._locks[key] = threading.Lock()
                if self.count_bytes:
                    self._proxies[key] = CountingProxy(host, port)
            return self._locks[key], self._proxies.get(key)

    def fetch(self, repo: Repo, host: str, port: int, policy: Policy, self_nid: str,
              want: dict[str, str] | None = None) -> FetchResult:
        lock, proxy = self._endpoint(host, port)
        with lock:
            before = proxy.snapshot() if proxy else (0, 0)
            t0 = time.perf_counter()
            url_host, url_port = ("127.0.0.1", proxy.port) if proxy else (host, port)
            url = f"git://{url_host}:{url_port}/{rid_dirname(repo.rid)}"
            res = sync_repo(repo, url, policy, self_nid, want)
            res.peer = f"{host}:{port}"
            res.seconds = time.perf_counter() - t0
            if proxy:
                # Give the proxy threads a moment to account for the last bytes.
                time.sleep(0.01)
                after = proxy.snapshot()
                res.bytes_in, res.bytes_out = after[0] - before[0], after[1] - before[1]
            return res


def remote_digest(url: str) -> dict[str, str]:
    # No pattern: over protocol v2 a glob is sent as a literal ref-prefix and matches nothing.
    out = gitutil.git(None, "ls-remote", url)
    digest = {}
    for line in out.splitlines():
        oid, ref = line.split("\t", 1)
        if ref.startswith(NS):
            nid, rest = ref[len(NS):].split("/", 1)
            if rest == SIGREFS:
                digest[nid] = oid
    return digest


def needs_fetch(repo: Repo, ours: str | None, theirs: str) -> bool:
    if ours == theirs:
        return False
    # If we already have their record and it is an ancestor of ours, ours is newer.
    if ours and gitutil.has_object(repo.path, theirs) and gitutil.is_ancestor(repo.path, theirs, ours):
        return False
    return True


def sync_repo(repo: Repo, url: str, policy: Policy, self_nid: str,
              want: dict[str, str] | None = None) -> FetchResult:
    res = FetchResult(repo.rid, url)
    if want is None:
        want = remote_digest(url)
    try:
        delegates = repo.doc().delegate_nids
    except LookupError:
        delegates = None
    local = repo.sigrefs_digest()
    # Never fetch into our own namespace: only we write it (R-NS-3).
    selected = [nid for nid, oid in sorted(want.items())
                if nid != self_nid
                and policy.accepts(repo.rid, nid, delegates)
                and needs_fetch(repo, local.get(nid), oid)]
    if not selected:
        res.up_to_date = True
        return res

    repo.clear_staging()
    refspecs = [f"+{ns_prefix(n)}refs/*:{staging_prefix(n)}refs/*" for n in selected]
    gitutil.git(repo.path, "-c", "gc.auto=0", "fetch", "--quiet", "--no-tags",
                "--no-write-fetch-head", url, *refspecs)
    for nid in selected:
        try:
            res.accepted[nid] = promote(repo, nid)
        except (sigrefs.SigrefsError, ValueError, gitutil.GitError) as e:
            res.rejected[nid] = str(e)
    repo.clear_staging()
    return res


def promote(repo: Repo, nid: str) -> str:
    """Verify staged refs of nid and move them into its namespace. Returns the sigrefs oid."""
    staged = repo.staged_refs(nid)
    new = staged.get(SIGREFS)
    if not new:
        raise ValueError("peer has no sigrefs for this namespace")
    rec = sigrefs.verify_record(repo, nid, new)
    old = repo.sigrefs_oid(nid)
    if old and not gitutil.is_ancestor(repo.path, old, new):
        raise ValueError(f"sigrefs {new[:8]} does not descend from {old[:8]} (rollback?)")
    missing = [r for r, oid in rec.refs.items() if not gitutil.has_object(repo.path, oid)]
    if missing:
        raise ValueError(f"signed refs not present after fetch: {missing}")
    gitutil.check_connectivity(repo.path, list(rec.refs.values()))

    prefix = ns_prefix(nid)
    current = repo.namespace_refs(nid)
    updates: dict[str, str | None] = {prefix + r: oid for r, oid in rec.refs.items()}
    for r in current:
        if r != SIGREFS and r not in rec.refs:
            updates[prefix + r] = None
    updates[prefix + SIGREFS] = new
    gitutil.update_refs(repo.path, updates)
    return new


def sync_with_peer(profile, fetcher: Fetcher, rid: str, host: str, port: int,
                   want: dict[str, str] | None = None) -> FetchResult:
    """Fetch rid from one peer into our storage, then recompute canonical.
    Creates the storage repo on first contact (clone)."""
    storage = Storage(profile.storage_dir)
    if not storage.exists(rid):
        storage.create(rid)
    repo = storage.repo(rid)
    res = fetcher.fetch(repo, host, port, Policy(profile.policy_path),
                        profile.identity().nid, want)
    if res.accepted:
        try:
            canonical.update(repo)
        except LookupError:
            pass        # no valid identity doc yet
    log_event(profile.events_path, "fetch", **res.as_event())
    return res

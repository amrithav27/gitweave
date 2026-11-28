"""R-EXP-2: incremental fetch vs full clone bytes.

One publisher serving its storage with git daemon; fetchers sync through the
counting proxy (no gossip, so only Git bytes are measured). For each history
size H and batch size K:
  full_initial   fresh peer clones the H-commit repo
  incremental    that peer fetches K new commits
  full_after     a second fresh peer clones the H+K-commit repo (what you
                 would pay without have/want negotiation)
Expected: incremental bytes track K, full bytes track H.

Usage: python -m experiments.exp2_incremental --seeds 0 1 2 3 4
"""

import argparse
import random
import shutil
import time

from gitweave import gitutil
from gitweave.config import Profile
from gitweave.metrics.proxy import CountingProxy
from gitweave.metrics.timing import append_csv
from gitweave.policy import Policy
from gitweave.replication.fetch import Fetcher, sync_with_peer
from gitweave.replication.serve import start_daemon
from gitweave.workcopy import init_repo, push

from .harness import RESULTS, SCRATCH, free_port, make_history, run_id


def fresh_peer(path, rid) -> Profile:
    p = Profile(path)
    p.init(gossip_port=free_port(), git_port=free_port())
    Policy(p.policy_path).add(rid)
    return p


def run(seed: int, history: int, k: int) -> dict:
    rng = random.Random(seed)
    d = SCRATCH / "exp2" / run_id(seed, h=history, k=k)
    if d.exists():
        shutil.rmtree(d)
    pub = Profile(d / "pub")
    pub.init(gossip_port=free_port(), git_port=free_port())
    wd = d / "work"
    make_history(wd, history, rng)
    rid = init_repo(pub, wd, "exp2")
    cfg = pub.config()
    daemon = start_daemon(pub.storage_dir, cfg.host, cfg.git_port)
    fetcher = Fetcher()
    try:
        a = fresh_peer(d / "a", rid)
        full0 = sync_with_peer(a, fetcher, rid, cfg.host, cfg.git_port)
        make_history(wd, k, rng)
        push(pub, wd)
        inc = sync_with_peer(a, fetcher, rid, cfg.host, cfg.git_port)
        b = fresh_peer(d / "b", rid)
        full1 = sync_with_peer(b, fetcher, rid, cfg.host, cfg.git_port)

        # Plain git clone baseline of the H+K-commit repo (without gitweave).
        plain_srv = d / "plain_srv"
        plain_srv.mkdir()
        gitutil.git(None, "clone", "--bare", "--quiet", str(wd), str(plain_srv / "repo.git"))
        plain_port = free_port()
        plain_daemon = start_daemon(plain_srv, cfg.host, plain_port)
        plain_proxy = CountingProxy(cfg.host, plain_port)
        try:
            t0 = time.perf_counter()
            gitutil.git(None, "clone", "--quiet",
                        f"git://127.0.0.1:{plain_proxy.port}/repo.git", str(d / "plain_clone"))
            plain_s = time.perf_counter() - t0
            time.sleep(0.01)
            p_in, p_out = plain_proxy.snapshot()
        finally:
            plain_proxy.close()
            plain_daemon.terminate()
            plain_daemon.wait()
    finally:
        fetcher.close()
        daemon.terminate()
        daemon.wait()
    for r in (full0, inc, full1):
        assert r.accepted and not r.rejected, r
    total = lambda r: r.bytes_in + r.bytes_out
    return {"seed": seed, "history": history, "k": k,
            "full_initial_bytes": total(full0), "full_initial_s": round(full0.seconds, 4),
            "incremental_bytes": total(inc), "incremental_s": round(inc.seconds, 4),
            "full_after_bytes": total(full1), "full_after_s": round(full1.seconds, 4),
            "plain_clone_bytes": p_in + p_out, "plain_clone_s": round(plain_s, 4)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, nargs="+", default=[0, 1, 2, 3, 4])
    ap.add_argument("--history", type=int, nargs="+", default=[10, 100, 500])
    ap.add_argument("--k", type=int, nargs="+", default=[1, 10, 50])
    ap.add_argument("--out", default=str(RESULTS / "exp2_incremental.csv"))
    a = ap.parse_args()
    for s in a.seeds:
        for h in a.history:
            for k in a.k:
                row = run(s, h, k)
                append_csv(a.out, row)
                print(row, flush=True)


if __name__ == "__main__":
    main()

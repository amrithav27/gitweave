"""R-EXP-3: gossip vs seed-only convergence.

N peers. peer0 is the hub seed; every other peer has only the hub as seed.
peer1 publishes one commit. Two modes:
  gossip     peer exchange on, refs announcements to `fanout` random followers;
             each peer that fetches re-announces (epidemic spread)
  seed-only  peer exchange off: leaves know only the hub, the hub announces
             to every follower (star)
Anti-entropy runs every `--antientropy` seconds; with small fanout some peers
may only be reached by it, which shows up in the t100 tail.

Per run we log, from the nodes' event logs, when each peer accepted the
update, plus Git and gossip bytes spent between announce and full convergence.

Usage: python -m experiments.exp3_gossip_scaling --seeds 0 1 2 3 4
"""

import argparse
import random
import statistics
import time

from gitweave.metrics.timing import append_csv
from gitweave.policy import Policy
from gitweave.storage import Storage
from gitweave.workcopy import init_repo, push

from .harness import RESULTS, Cluster, make_history, run_id, wait_until


def run(seed: int, n: int, mode: str, fanout: int, ae: float, drop: float = 0.0,
        name: str = "exp3", arrivals_out: str | None = None) -> dict:
    rng = random.Random(seed)
    tag = run_id(seed, n=n, m=mode, f=fanout, d=drop)
    gossip = mode == "gossip"
    with Cluster(name, n, tag, antientropy_interval=ae, peer_exchange=gossip,
                 fanout=fanout if gossip else n) as cl:
        for i in range(n):
            # drop_rate applies to incoming refs announcements (R-EXP-4).
            cl.configure(i, seed_rng=seed * 1000 + i, drop_rate=drop)
            if i:
                cl.set_seeds(i, [0])
        PUB = 1
        pub = cl.profiles[PUB]
        wd = cl.dir / "work"
        make_history(wd, 20, rng)
        rid = init_repo(pub, wd, "exp3")
        for i, p in enumerate(cl.profiles):
            if i != PUB:
                Policy(p.policy_path).add(rid)
        cl.start_all()
        pnid = cl.nid(PUB)

        def sig(p):
            st = Storage(p.storage_dir)
            return st.repo(rid).sigrefs_digest().get(pnid) if st.exists(rid) else None

        first = Storage(pub.storage_dir).repo(rid).sigrefs_oid(pnid)
        tout = max(60.0, 4 * ae + n)
        assert wait_until(lambda: all(sig(p) == first for p in cl.profiles), timeout=tout), \
            "initial replication failed"
        time.sleep(0.5)     # let in-flight announcements settle

        make_history(wd, 1, rng)
        push(pub, wd)
        target = Storage(pub.storage_dir).repo(rid).sigrefs_oid(pnid)
        t0 = time.time()
        cl.ctl(PUB, {"cmd": "announce", "rid": rid})
        t_end = wait_until(lambda: all(sig(p) == target for p in cl.profiles), timeout=tout)
        assert t_end, "did not converge"
        time.sleep(0.2)     # let fetch events be flushed

        # Window ends at the last accepting fetch event (logged just after the
        # ref becomes visible, so slightly after t_end).
        times, t_last = [], t_end
        for i in range(n):
            if i == PUB:
                continue
            evs = [e for e in cl.events(i, "fetch", t0) if e["accepted"].get(pnid) == target]
            t_arr = min(e["t"] for e in evs)
            dt = t_arr - t0
            times.append(dt)
            t_last = max(t_last, t_arr)
            if arrivals_out:
                g_evs = [e for e in cl.events(i, "gossip_in", t0)
                         if e["t"] <= t_arr and e.get("type") in ("refs", "digest")]
                via = g_evs[-1]["type"] if g_evs else "unknown"
                append_csv(arrivals_out, {
                    "seed": seed, "n": n, "mode": mode,
                    "fanout": fanout if gossip else n - 1,
                    "antientropy_s": ae, "peer": i,
                    "arrival_s": round(dt, 4), "via": via,
                })
        fetches = sum(1 for i in range(n) for e in cl.events(i, "fetch", t0)
                      if e["t"] <= t_last and not e["up_to_date"])
        git_bytes, gossip_bytes = cl.git_bytes(t0, t_last), cl.gossip_bytes(t0, t_last)
        times.sort()
        q = lambda f: times[min(len(times) - 1, int(f * len(times)))]

    return {"seed": seed, "n": n, "mode": mode, "fanout": fanout if gossip else n - 1,
            "antientropy_s": ae, "drop_rate": drop,
            "t50_s": round(q(0.5), 4), "t90_s": round(q(0.9), 4), "t100_s": round(times[-1], 4),
            "mean_s": round(statistics.mean(times), 4),
            "git_bytes": git_bytes, "gossip_bytes": gossip_bytes, "fetches": fetches}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, nargs="+", default=[0, 1, 2, 3, 4])
    ap.add_argument("--n", type=int, nargs="+", default=[4, 8, 16, 32, 64])
    ap.add_argument("--fanout", type=int, nargs="+", default=[2, 3])
    ap.add_argument("--antientropy", type=float, default=10.0)
    ap.add_argument("--out", default=str(RESULTS / "exp3_gossip_scaling.csv"))
    ap.add_argument("--arrivals-out", default=str(RESULTS / "exp3_arrivals.csv"))
    a = ap.parse_args()
    for s in a.seeds:
        for n in a.n:
            configs = [("seed-only", 0)] + [("gossip", f) for f in a.fanout]
            for mode, f in configs:
                row = run(s, n, mode, f, a.antientropy, arrivals_out=a.arrivals_out)
                append_csv(a.out, row)
                print(row, flush=True)


if __name__ == "__main__":
    main()

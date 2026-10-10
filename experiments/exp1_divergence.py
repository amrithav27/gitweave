"""R-EXP-1: divergent maintainers and reconciliation.

Two delegates (threshold 1) + F followers, all running as separate node
processes. Per seed:
  1. Alice creates the repo (H commits of history); everyone replicates it.
  2. Partition: stop both delegates' nodes. Each commits K times and signs locally.
  3. Heal: restart both. Measure time and bytes until every peer sees the
     divergence. detect_s includes starting the two node processes
     (restart_s, reported separately).
  4. Alice merges Bob's head and announces. Measure time and bytes until every
     peer's canonical head is the merge.
  5. Bob fast-forwards and announces. Measure time until everyone has it.

Usage: python -m experiments.exp1_divergence --seeds 0 1 2 3 4 [--conflict]
"""

import argparse
import random
import time

from gitweave import canonical, gitutil
from gitweave.policy import Policy
from gitweave.storage import Storage
from gitweave.metrics.timing import append_csv
from gitweave.workcopy import checkout, init_repo, push, remote_name, track

from .harness import RESULTS, Cluster, make_history, run_id, wait_until

GRACE = 0.3


def canon(p, rid):
    st = Storage(p.storage_dir)
    if not st.exists(rid):
        return None
    try:
        return canonical.compute(st.repo(rid))
    except LookupError:
        return None


def has(p, rid, nid, oid):
    st = Storage(p.storage_dir)
    return st.exists(rid) and st.repo(rid).sigrefs_digest().get(nid) == oid


def run(seed: int, followers: int, history: int, k: int, conflict: bool, ae: float) -> dict:
    rng = random.Random(seed)
    n = 2 + followers
    rid_tag = run_id(seed, f=followers, h=history, k=k, c=int(conflict))
    with Cluster("exp1", n, rid_tag, antientropy_interval=ae, seed_rng=seed) as cl:
        A, B = 0, 1
        for i in range(n):
            cl.set_seeds(i, [j for j in (A, B) if j != i])
        alice, bob = cl.profiles[A], cl.profiles[B]
        wd_a, wd_b = cl.dir / "work-alice", cl.dir / "work-bob"
        make_history(wd_a, history, rng)
        rid = init_repo(alice, wd_a, "exp1", delegates=[alice.identity().did, bob.identity().did],
                        threshold=1)
        for p in cl.profiles[1:]:
            Policy(p.policy_path).add(rid)

        # 1. Everyone replicates; bob checks out and publishes his namespace.
        cl.start_all()
        a_sig = Storage(alice.storage_dir).repo(rid).sigrefs_oid(cl.nid(A))
        assert wait_until(lambda: all(has(p, rid, cl.nid(A), a_sig) for p in cl.profiles[1:]))
        checkout(bob, rid, wd_b)
        push(bob, wd_b)
        cl.ctl(B, {"cmd": "announce", "rid": rid})
        b_sig = Storage(bob.storage_dir).repo(rid).sigrefs_oid(cl.nid(B))
        assert wait_until(lambda: all(has(p, rid, cl.nid(B), b_sig) for p in cl.profiles))

        # 2. Partition both delegates; each works alone.
        cl.stop(A)
        cl.stop(B)
        target = "f000.txt" if conflict else None
        for wd, who in ((wd_a, "alice"), (wd_b, "bob")):
            for i in range(k):
                name = target or f"{who}-{i}.txt"
                with open(wd / name, "a") as f:
                    f.write(f"{who} edit {i} {rng.random()}\n")
                gitutil.git(wd, "add", name)
                gitutil.git(wd, "commit", "--quiet", "-m", f"{who} offline {i}")
        push(alice, wd_a)
        push(bob, wd_b)

        # 3. Heal.
        t_heal = time.time()
        cl.start(A)
        cl.start(B)
        t_up = time.time()
        t_detect = wait_until(lambda: all((c := canon(p, rid)) and c.diverged
                                          for p in cl.profiles), interval=0.05)
        assert t_detect, "divergence not detected"
        # Fetch events are logged just after refs become visible: give them
        # GRACE seconds and include them. Any trailing redundant traffic in
        # that window is counted too (it is part of the cost).
        time.sleep(GRACE)
        detect_git = cl.git_bytes(t_heal, t_detect + GRACE)
        detect_gossip = cl.gossip_bytes(t_heal, t_detect + GRACE)

        # 4. Alice merges bob and announces.
        track(alice, wd_a)
        ok = gitutil.git_ok(wd_a, "merge", "--no-edit", f"{remote_name(cl.nid(B))}/main")
        if not ok:      # conflict: keep both sides' lines, in order
            text = (wd_a / target).read_text()
            resolved = "".join(l for l in text.splitlines(keepends=True)
                               if not l.startswith(("<<<<<<<", "=======", ">>>>>>>")))
            (wd_a / target).write_text(resolved)
            gitutil.git(wd_a, "add", target)
            gitutil.git(wd_a, "commit", "--quiet", "--no-edit")
        merge = gitutil.rev_parse(wd_a, "HEAD")
        t_merge = time.time()
        push(alice, wd_a)
        cl.ctl(A, {"cmd": "announce", "rid": rid})
        t_conv = wait_until(lambda: all((c := canon(p, rid)) and c.head == merge
                                        and not c.diverged for p in cl.profiles), interval=0.05)
        assert t_conv, "merge did not converge"
        time.sleep(GRACE)
        merge_git = cl.git_bytes(t_merge, t_conv + GRACE)
        merge_gossip = cl.gossip_bytes(t_merge, t_conv + GRACE)

        # 5. Bob fast-forwards.
        track(bob, wd_b)
        gitutil.git(wd_b, "merge", "--quiet", "--ff-only", f"{remote_name(cl.nid(A))}/main")
        t_ff = time.time()
        push(bob, wd_b)
        cl.ctl(B, {"cmd": "announce", "rid": rid})
        b_sig = Storage(bob.storage_dir).repo(rid).sigrefs_oid(cl.nid(B))
        t_ff_done = wait_until(lambda: all(has(p, rid, cl.nid(B), b_sig) for p in cl.profiles))
        assert t_ff_done

    return {"seed": seed, "followers": followers, "history": history, "k": k,
            "conflict": int(conflict), "antientropy_s": ae, "conflict_auto_merged": int(ok),
            "restart_s": round(t_up - t_heal, 4),
            "detect_s": round(t_detect - t_heal, 4), "detect_git_bytes": detect_git,
            "detect_gossip_bytes": detect_gossip,
            "merge_conv_s": round(t_conv - t_merge, 4), "merge_git_bytes": merge_git,
            "merge_gossip_bytes": merge_gossip,
            "ff_conv_s": round(t_ff_done - t_ff, 4)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, nargs="+", default=[0, 1, 2, 3, 4])
    ap.add_argument("--followers", type=int, default=2)
    ap.add_argument("--history", type=int, default=50)
    ap.add_argument("--k", type=int, default=5)
    ap.add_argument("--conflict", action="store_true")
    ap.add_argument("--antientropy", type=float, default=5.0)
    ap.add_argument("--out", default=str(RESULTS / "exp1_divergence.csv"))
    a = ap.parse_args()
    for s in a.seeds:
        row = run(s, a.followers, a.history, a.k, a.conflict, a.antientropy)
        append_csv(a.out, row)
        print(row, flush=True)


if __name__ == "__main__":
    main()

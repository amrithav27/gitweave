"""Live demo: two delegates diverge while disconnected, then reconcile.

Starts three local peers (alice and bob are delegates with threshold 1,
carol follows) and serves alice's web UI. Steps advance on Enter, so the
UI can be watched between them.

Usage: python -m experiments.demo [--port 8080] [--stop-at diverged|merged|done]
"""

import argparse
import random
import threading

from gitweave import gitutil
from gitweave.policy import Policy
from gitweave.storage import Storage
from gitweave.web.server import make_server
from gitweave.workcopy import checkout, init_repo, push, remote_name, track

from .harness import Cluster, make_history, wait_until

STAGES = ["diverged", "merged", "done"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--stop-at", choices=STAGES, default="done",
                    help="run up to this stage, then keep serving until Ctrl-C")
    ap.add_argument("--no-pause", action="store_true", help="don't wait for Enter between steps")
    a = ap.parse_args()
    pause = (lambda msg: print(msg)) if a.no_pause else (lambda msg: input(msg + "  [Enter] "))
    rng = random.Random(0)

    with Cluster("demo", 3, "live", antientropy_interval=3.0) as cl:
        for i, alias in enumerate(["alice", "bob", "carol"]):
            cl.configure(i, alias=alias)
        cl.set_seeds(1, [0])
        cl.set_seeds(2, [0, 1])
        alice, bob, carol = cl.profiles
        wd_a, wd_b = cl.dir / "work-alice", cl.dir / "work-bob"
        make_history(wd_a, 5, rng)
        rid = init_repo(alice, wd_a, "demo", "gitweave demo repo",
                        delegates=[alice.identity().did, bob.identity().did], threshold=1)
        for p in (bob, carol):
            Policy(p.policy_path).add(rid)

        srv = make_server(alice, "127.0.0.1", a.port)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        print(f"web UI (alice): http://127.0.0.1:{srv.server_address[1]}/")

        cl.start_all()
        a_sig = Storage(alice.storage_dir).repo(rid).sigrefs_oid(cl.nid(0))
        wait_until(lambda: all(Storage(p.storage_dir).exists(rid) and
                               Storage(p.storage_dir).repo(rid).sigrefs_digest().get(cl.nid(0)) == a_sig
                               for p in (bob, carol)))
        checkout(bob, rid, wd_b)
        push(bob, wd_b)
        cl.ctl(1, {"cmd": "announce", "rid": rid})
        pause("1. replicated to bob and carol.")

        cl.stop(0)
        cl.stop(1)
        for wd, who in ((wd_a, "alice"), (wd_b, "bob")):
            (wd / f"{who}.txt").write_text(f"{who} worked offline\n")
            gitutil.git(wd, "add", ".")
            gitutil.git(wd, "commit", "--quiet", "-m", f"{who}: offline work")
        push(alice, wd_a)
        push(bob, wd_b)
        pause("2. alice and bob are offline and each committed.")

        cl.start(0)
        cl.start(1)
        wait_until(lambda: (lambda c: c and c.diverged)(_canon(alice, rid)), timeout=30)
        print("3. reconnected: divergence detected.")
        if a.stop_at == "diverged":
            return _hold(srv)
        pause("   next: alice merges bob.")

        track(alice, wd_a)
        gitutil.git(wd_a, "merge", "--quiet", "--no-edit", f"{remote_name(cl.nid(1))}/main")
        push(alice, wd_a)
        cl.ctl(0, {"cmd": "announce", "rid": rid})
        # Bob can only fast-forward once his node has fetched alice's merge.
        a_sig = Storage(alice.storage_dir).repo(rid).sigrefs_oid(cl.nid(0))
        wait_until(lambda: Storage(bob.storage_dir).repo(rid).sigrefs_digest().get(cl.nid(0)) == a_sig,
                   timeout=30)
        print("4. alice merged and announced.")
        if a.stop_at == "merged":
            return _hold(srv)
        pause("   next: bob fast-forwards.")

        track(bob, wd_b)
        gitutil.git(wd_b, "merge", "--quiet", "--ff-only", f"{remote_name(cl.nid(0))}/main")
        push(bob, wd_b)
        cl.ctl(1, {"cmd": "announce", "rid": rid})
        print("5. bob fast-forwarded. Everyone agrees.")
        _hold(srv)


def _canon(p, rid):
    from gitweave import canonical
    try:
        return canonical.compute(Storage(p.storage_dir).repo(rid))
    except LookupError:
        return None


def _hold(srv):
    print("serving; Ctrl-C to stop")
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        pass
    srv.shutdown()


if __name__ == "__main__":
    main()

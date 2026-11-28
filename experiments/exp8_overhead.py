"""R-EXP-8: sigrefs record size and sign/verify overhead per update.

Measures the size of sigrefs blobs/objects and the time to sign, publish, and
verify sigrefs records across varying branch/ref counts.

Usage: python -m experiments.exp8_overhead --seeds 0 1 2 3 4
"""

import argparse
import random
import shutil
import time

from gitweave import gitutil, sigrefs
from gitweave.config import Profile
from gitweave.metrics.timing import append_csv
from gitweave.storage import Storage, ns_prefix
from gitweave.workcopy import init_repo

from .harness import RESULTS, SCRATCH, free_port, make_history, run_id


def run(seed: int, n_refs: int) -> dict:
    rng = random.Random(seed)
    d = SCRATCH / "overhead" / run_id(seed, r=n_refs)
    if d.exists():
        shutil.rmtree(d)
    p = Profile(d / "alice")
    p.init(gossip_port=free_port(), git_port=free_port())
    wd = d / "work"
    make_history(wd, 5, rng)
    rid = init_repo(p, wd, "overhead")
    repo = Storage(p.storage_dir).repo(rid)
    ident = p.identity()

    # Add branch refs in Alice's namespace so publish() always writes a new record.
    head_oid = gitutil.rev_parse(wd, "HEAD")
    for i in range(n_refs):
        gitutil.update_ref(repo.path, ns_prefix(ident.nid) + f"refs/heads/bench-{i:03d}", head_oid)

    t0 = time.perf_counter()
    oid = sigrefs.publish(repo, ident)
    publish_ms = (time.perf_counter() - t0) * 1000.0
    assert oid is not None

    rec = sigrefs.read(repo, oid)
    payload = sigrefs.signed_payload(repo.rid, rec.parent, rec.refs_blob)

    t0 = time.perf_counter()
    ident.sign(payload)
    sign_ms = (time.perf_counter() - t0) * 1000.0

    t0 = time.perf_counter()
    sigrefs.verify_record(repo, ident.nid, oid)
    verify_ms = (time.perf_counter() - t0) * 1000.0

    entries = gitutil.tree_entries(repo.path, oid)
    tree_oid = gitutil.git(repo.path, "rev-parse", f"{oid}^{{tree}}")
    obj_bytes = sum(
        int(gitutil.git(repo.path, "cat-file", "-s", o))
        for o in (oid, tree_oid, entries["refs"], entries["signature"])
    )

    return {
        "seed": seed,
        "n_refs": len(rec.refs),
        "refs_blob_bytes": len(rec.refs_blob),
        "sig_bytes": len(rec.signature),
        "git_objects_bytes": obj_bytes,
        "sign_ms": round(sign_ms, 4),
        "publish_ms": round(publish_ms, 4),
        "verify_ms": round(verify_ms, 4),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, nargs="+", default=[0, 1, 2, 3, 4])
    ap.add_argument("--refs", type=int, nargs="+", default=[1, 5, 20, 50])
    ap.add_argument("--out", default=str(RESULTS / "exp8_overhead.csv"))
    a = ap.parse_args()
    for s in a.seeds:
        for r in a.refs:
            row = run(s, r)
            append_csv(a.out, row)
            print(row, flush=True)


if __name__ == "__main__":
    main()

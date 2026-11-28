"""R-EXP-6: multi-node divergence and reconciliation across SLURM nodes.

Runs 4 peers (rank 0=alice [delegate], 1=bob [delegate], 2=carol, 3=dave)
on separate cluster nodes coordinated via the shared filesystem.

Launched by SLURM:
    srun --nodes=4 --ntasks=4 --ntasks-per-node=1 python3 -m experiments.exp6_multinode
"""

import argparse
import json
import os
import random
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

from gitweave import canonical, gitutil
from gitweave.config import Profile, Seed
from gitweave.gossip.node import ctl
from gitweave.metrics.timing import append_csv, read_events
from gitweave.policy import Policy
from gitweave.storage import Storage
from gitweave.workcopy import checkout, init_repo, push, remote_name, track

from .harness import RESULTS, ROOT, SCRATCH, make_history, wait_until

GRACE = 0.3


def _node_ip() -> str:
    try:
        out = subprocess.check_output(["hostname", "-I"], text=True).strip()
        if out:
            return out.split()[0]
    except (OSError, subprocess.SubprocessError):
        pass
    return socket.gethostbyname(socket.gethostname())


def _wait_file(path: Path, timeout: float = 120.0):
    ok = wait_until(path.exists, timeout=timeout, interval=0.05)
    if not ok:
        raise TimeoutError(f"timed out waiting for {path}")


def _start_node(p: Profile):
    log = open(p.home / "node.log", "a")
    proc = subprocess.Popen(
        [sys.executable, "-m", "gitweave.cli", "--home", str(p.home), "node", "start"],
        stdout=log, stderr=log, cwd=ROOT,
    )
    if wait_until(lambda: (ctl(p, {"cmd": "status"}, timeout=2) or {}).get("ok"), 30.0) is None:
        raise RuntimeError(f"node failed to start; see {p.home / 'node.log'}")
    return proc


def _stop_node(p: Profile, proc):
    if proc is None:
        return None
    ctl(p, {"cmd": "stop"}, timeout=5)
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
    return None


def _canon(p: Profile, rid: str):
    st = Storage(p.storage_dir)
    if not st.exists(rid):
        return None
    try:
        return canonical.compute(st.repo(rid))
    except LookupError:
        return None


def _has(p: Profile, rid: str, nid: str, oid: str) -> bool:
    st = Storage(p.storage_dir)
    return st.exists(rid) and st.repo(rid).sigrefs_digest().get(nid) == oid


def _sum_bytes(profiles: list[Profile], since: float, until: float) -> tuple[int, int]:
    git_b = sum(
        e["bytes_in"] + e["bytes_out"]
        for p in profiles
        for e in read_events(p.events_path)
        if e["kind"] == "fetch" and since <= e["t"] <= until
    )
    gos_b = sum(
        e["bytes"]
        for p in profiles
        for e in read_events(p.events_path)
        if e["kind"] == "gossip_out" and since <= e["t"] <= until
    )
    return git_b, gos_b


def run_rank(rank: int, seed: int, history: int, k: int, conflict: bool, ae: float, out_csv: str):
    rng = random.Random(seed)
    job_tag = os.environ.get("SLURM_JOB_ID", "local")
    run_dir = SCRATCH / "exp6" / f"j{job_tag}-s{seed}-c{int(conflict)}-h{history}-k{k}"
    if rank == 0:
        if run_dir.exists():
            shutil.rmtree(run_dir)
        run_dir.mkdir(parents=True)
        (run_dir / "dir_ready").touch()
    else:
        _wait_file(run_dir / "dir_ready")

    peer_dir = run_dir / f"peer{rank}"
    if peer_dir.exists():
        shutil.rmtree(peer_dir)
    p = Profile(peer_dir)
    host = _node_ip()
    p.init(alias=f"peer{rank}", host=host, gossip_port=18770 + rank,
           git_port=19418 + rank, antientropy_interval=ae, seed_rng=seed)
    cfg = p.config()
    seed_info = {"nid": p.identity().nid, "host": host,
                 "gossip_port": cfg.gossip_port, "git_port": cfg.git_port}
    (run_dir / f"peer{rank}.seed.json").write_text(json.dumps(seed_info))

    for r in range(4):
        _wait_file(run_dir / f"peer{r}.seed.json")
    seeds_data = [json.loads((run_dir / f"peer{r}.seed.json").read_text()) for r in range(4)]

    # Point every peer at the two delegates (ranks 0 and 1, excluding self).
    cfg = p.config()
    cfg.seeds = [
        Seed(s["nid"], s["host"], s["gossip_port"], s["git_port"])
        for r, s in enumerate(seeds_data)
        if r in (0, 1) and r != rank
    ]
    p.save_config(cfg)

    proc = None
    try:
        if rank == 0:
            wd_a = run_dir / "work-alice"
            make_history(wd_a, history, rng)
            alice_did = p.identity().did
            bob_prof = Profile(run_dir / "peer1")
            bob_did = bob_prof.identity().did
            rid = init_repo(p, wd_a, "exp6", delegates=[alice_did, bob_did], threshold=1)
            (run_dir / "repo.rid").write_text(rid)
        else:
            _wait_file(run_dir / "repo.rid")
            rid = (run_dir / "repo.rid").read_text().strip()
            Policy(p.policy_path).add(rid)

        proc = _start_node(p)
        (run_dir / f"up_{rank}").touch()
        for r in range(4):
            _wait_file(run_dir / f"up_{r}")

        profiles = [Profile(run_dir / f"peer{r}") for r in range(4)]
        a_nid, b_nid = seeds_data[0]["nid"], seeds_data[1]["nid"]

        if rank == 1:
            a_sig = Storage(profiles[0].storage_dir).repo(rid).sigrefs_oid(a_nid)
            assert wait_until(lambda: _has(p, rid, a_nid, a_sig), timeout=60.0)
            wd_b = run_dir / "work-bob"
            checkout(p, rid, wd_b)
            push(p, wd_b)
            ctl(p, {"cmd": "announce", "rid": rid})
            (run_dir / "bob_pushed").touch()
        else:
            _wait_file(run_dir / "bob_pushed")

        if rank == 0:
            b_sig = Storage(profiles[1].storage_dir).repo(rid).sigrefs_oid(b_nid)
            assert wait_until(lambda: all(_has(pr, rid, b_nid, b_sig) for pr in profiles), timeout=60.0)
            (run_dir / "phase1_done").touch()
        else:
            _wait_file(run_dir / "phase1_done")

        # Partition delegates (ranks 0 and 1).
        if rank in (0, 1):
            proc = _stop_node(p, proc)
            wd = run_dir / ("work-alice" if rank == 0 else "work-bob")
            who = "alice" if rank == 0 else "bob"
            target = "f000.txt" if conflict else None
            for i in range(k):
                name = target or f"{who}-{i}.txt"
                with open(wd / name, "a") as f:
                    f.write(f"{who} edit {i} {rng.random()}\n")
                gitutil.git(wd, "add", name)
                gitutil.git(wd, "commit", "--quiet", "-m", f"{who} offline {i}")
            push(p, wd)
            (run_dir / f"offline_{rank}").touch()

        _wait_file(run_dir / "offline_0")
        _wait_file(run_dir / "offline_1")

        # Heal: rank 0 records t_heal, restarts its node; rank 1 restarts its node.
        if rank == 0:
            t_heal = time.time()
            (run_dir / "heal_go").touch()
            proc = _start_node(p)
            t_up = time.time()
            t_detect = wait_until(
                lambda: all((c := _canon(pr, rid)) and c.diverged for pr in profiles),
                timeout=90.0, interval=0.05,
            )
            assert t_detect, "divergence not detected"
            time.sleep(GRACE)
            detect_git, detect_gossip = _sum_bytes(profiles, t_heal, t_detect + GRACE)

            # Merge & announce.
            track(p, wd_a)
            bob_branch = f"{remote_name(b_nid)}/main"
            if conflict:
                gitutil.git(wd_a, "merge", "--quiet", "--no-edit", "-X", "ours", bob_branch)
            else:
                gitutil.git(wd_a, "merge", "--quiet", "--no-edit", bob_branch)
            push(p, wd_a)
            merge_oid = gitutil.rev_parse(wd_a, "HEAD")
            t_merge = time.time()
            ctl(p, {"cmd": "announce", "rid": rid})
            t_mconv = wait_until(
                lambda: all((c := _canon(pr, rid)) and not c.diverged and c.head == merge_oid
                            for pr in profiles),
                timeout=90.0, interval=0.05,
            )
            assert t_mconv, "merge did not converge"
            time.sleep(GRACE)
            merge_git, merge_gossip = _sum_bytes(profiles, t_merge, t_mconv + GRACE)
            (run_dir / "merged").write_text(merge_oid)
        elif rank == 1:
            _wait_file(run_dir / "heal_go")
            proc = _start_node(p)
            _wait_file(run_dir / "merged")
            merge_oid = (run_dir / "merged").read_text().strip()
            track(p, run_dir / "work-bob")
            gitutil.git(run_dir / "work-bob", "merge", "--quiet", "--ff-only",
                        f"{remote_name(a_nid)}/main")
            push(p, run_dir / "work-bob")
            ctl(p, {"cmd": "announce", "rid": rid})
            (run_dir / "bob_ff").touch()
        else:
            _wait_file(run_dir / "bob_ff")

        if rank == 0:
            t_ff = time.time()
            _wait_file(run_dir / "bob_ff")
            b_sig2 = Storage(profiles[1].storage_dir).repo(rid).sigrefs_oid(b_nid)
            t_fconv = wait_until(
                lambda: all(_has(pr, rid, b_nid, b_sig2) for pr in profiles),
                timeout=90.0, interval=0.05,
            )
            assert t_fconv, "fast-forward did not converge"
            row = {
                "seed": seed, "nodes": 4, "conflict": int(conflict),
                "history": history, "k": k,
                "detect_s": round(t_detect - t_heal, 4),
                "merge_conv_s": round(t_mconv - t_merge, 4),
                "ff_conv_s": round(t_fconv - t_ff, 4),
                "restart_s": round(t_up - t_heal, 4),
                "detect_git_bytes": detect_git,
                "detect_gossip_bytes": detect_gossip,
                "merge_git_bytes": merge_git,
                "merge_gossip_bytes": merge_gossip,
            }
            append_csv(out_csv, row)
            print(row, flush=True)
            (run_dir / "done").touch()
        else:
            _wait_file(run_dir / "done")
    finally:
        _stop_node(p, proc)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, nargs="+", default=[0, 1, 2, 3, 4])
    ap.add_argument("--history", type=int, default=50)
    ap.add_argument("--k", type=int, default=5)
    ap.add_argument("--conflict", action="store_true")
    ap.add_argument("--antientropy", type=float, default=2.0)
    ap.add_argument("--out", default=str(RESULTS / "exp6_multinode.csv"))
    a = ap.parse_args()
    rank = int(os.environ.get("SLURM_PROCID", "0"))
    for s in a.seeds:
        run_rank(rank, s, a.history, a.k, a.conflict, a.antientropy, a.out)


if __name__ == "__main__":
    main()

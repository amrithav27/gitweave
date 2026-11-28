"""NFR-7: measure idle RSS (MiB) and CPU (%) of one peer node.

Starts a single `gw node start` process (with its git daemon), waits for
startup to settle, and samples RSS and CPU usage over an idle window.

Usage: python -m experiments.exp_resources --seeds 0 1 2 3 4
"""

import argparse
import os
import random
import statistics
import time
from pathlib import Path

from gitweave.metrics.timing import append_csv
from gitweave.workcopy import init_repo

from .harness import RESULTS, Cluster, make_history, run_id

CLK_TCK = os.sysconf(os.sysconf_names["SC_CLK_TCK"])


def _child_pids(pid: int) -> list[int]:
    kids = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            stat = (entry / "stat").read_text()
            rparen = stat.rfind(")")
            ppid = int(stat[rparen + 2:].split()[1])
            if ppid == pid:
                kids.append(int(entry.name))
        except OSError:
            continue
    return kids


def _proc_rss_mb(pid: int) -> float:
    try:
        for line in Path(f"/proc/{pid}/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                kb = int(line.split()[1])
                return kb / 1024.0
    except OSError:
        pass
    return 0.0


def _proc_cpu_ticks(pid: int) -> int:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
        rparen = stat.rfind(")")
        fields = stat[rparen + 2:].split()
        # utime (index 11 after state) + stime (index 12 after state)
        return int(fields[11]) + int(fields[12])
    except OSError:
        return 0


def run(seed: int, window_s: float) -> dict:
    rng = random.Random(seed)
    with Cluster("resources", 1, run_id(seed)) as cl:
        wd = cl.dir / "work"
        make_history(wd, 10, rng)
        init_repo(cl.profiles[0], wd, "res")
        cl.start(0)
        pid = cl.procs[0].pid
        time.sleep(1.0)

        pids = [pid] + _child_pids(pid)
        t0 = time.monotonic()
        ticks0 = sum(_proc_cpu_ticks(p) for p in pids)
        rss0 = sum(_proc_rss_mb(p) for p in pids)
        time.sleep(window_s)
        t1 = time.monotonic()
        ticks1 = sum(_proc_cpu_ticks(p) for p in pids)
        rss1 = sum(_proc_rss_mb(p) for p in pids)

        cpu_pct = ((ticks1 - ticks0) / CLK_TCK) / (t1 - t0) * 100.0
        rss_mb = max(rss0, rss1)
        return {
            "seed": seed,
            "processes": len(pids),
            "rss_mb": round(rss_mb, 2),
            "cpu_pct": round(cpu_pct, 2),
            "window_s": window_s,
        }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, nargs="+", default=[0, 1, 2, 3, 4])
    ap.add_argument("--window", type=float, default=3.0)
    ap.add_argument("--out", default=str(RESULTS / "exp_resources.csv"))
    a = ap.parse_args()
    rows = []
    for s in a.seeds:
        row = run(s, a.window)
        append_csv(a.out, row)
        rows.append(row)
        print(row, flush=True)
    print(f"mean RSS = {statistics.mean(r['rss_mb'] for r in rows):.2f} MiB, "
          f"mean CPU = {statistics.mean(r['cpu_pct'] for r in rows):.2f}%")


if __name__ == "__main__":
    main()

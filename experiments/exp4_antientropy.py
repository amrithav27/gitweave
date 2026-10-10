"""R-EXP-4: recovery from dropped announcements.

Same setup as exp3 (gossip mode), but every peer drops each incoming refs
announcement with probability `drop`. With drop = 1.0 announcements are
useless and only anti-entropy (every `--antientropy` s) spreads the update.

Usage: python -m experiments.exp4_antientropy --seeds 0 1 2 3 4
"""

import argparse

from gitweave.metrics.timing import append_csv

from .exp3_gossip_scaling import run
from .harness import RESULTS


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, nargs="+", default=[0, 1, 2, 3, 4])
    ap.add_argument("--n", type=int, default=8)
    ap.add_argument("--fanout", type=int, default=3)
    ap.add_argument("--drop", type=float, nargs="+", default=[0.0, 0.25, 0.5, 0.75, 1.0])
    ap.add_argument("--antientropy", type=float, default=2.0)
    ap.add_argument("--out", default=str(RESULTS / "exp4_antientropy.csv"))
    a = ap.parse_args()
    for s in a.seeds:
        for d in a.drop:
            row = run(s, a.n, "gossip", a.fanout, a.antientropy, drop=d, name="exp4")
            append_csv(a.out, row)
            print(row, flush=True)


if __name__ == "__main__":
    main()

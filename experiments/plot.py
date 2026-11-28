"""Figures from results/*.csv.

For every experiment: a summary CSV (mean, std, count over seeds) in
results/summary_<exp>.csv, and a PNG in figures/. Error bars are +/- one
standard deviation across seeds; `n_runs` in the summary says how many.

Usage: python -m experiments.plot
"""

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.ticker
import pandas as pd

from .harness import RESULTS, ROOT

FIGS = ROOT / "figures"
# First three slots of the validated categorical palette (distinct in all pairs).
C = ["#2a78d6", "#eb6834", "#1baf7a"]
INK, MUTED, GRID = "#212529", "#6A737D", "#E5E7EB"

plt.rcParams.update({
    "font.family": "sans-serif", "font.size": 10, "axes.edgecolor": MUTED,
    "axes.labelcolor": INK, "xtick.color": MUTED, "ytick.color": MUTED,
    "axes.spines.top": False, "axes.spines.right": False,
    "axes.grid": True, "grid.color": GRID, "grid.linewidth": 0.8,
    "lines.linewidth": 2, "lines.markersize": 7, "legend.frameon": False,
    "figure.dpi": 150, "savefig.bbox": "tight",
})


def summarize(df: pd.DataFrame, keys: list[str], cols: list[str]) -> pd.DataFrame:
    g = df.groupby(keys)[cols]
    out = g.mean().add_suffix("_mean").join(g.std().add_suffix("_std"))
    out["n_runs"] = g.size()
    return out.reset_index()


def load(name):
    path = RESULTS / f"{name}.csv"
    return pd.read_csv(path) if path.exists() else None


def exp1():
    df = load("exp1_divergence")
    if df is None:
        return
    cols = ["detect_s", "merge_conv_s", "ff_conv_s", "restart_s",
            "detect_git_bytes", "detect_gossip_bytes", "merge_git_bytes", "merge_gossip_bytes"]
    s = summarize(df, ["conflict", "followers", "history", "k"], cols)
    s.to_csv(RESULTS / "summary_exp1.csv", index=False)
    phases = [("detect_s", "heal → divergence\nseen by all"),
              ("merge_conv_s", "merge → canonical\nat all peers"),
              ("ff_conv_s", "fast-forward →\nat all peers")]
    fig, ax = plt.subplots(figsize=(6, 3.2))
    width = 0.38
    for j, conflict in enumerate(sorted(s["conflict"].unique())):
        row = s[s["conflict"] == conflict].iloc[0]
        xs = [i + (j - 0.5) * width for i in range(len(phases))]
        ax.bar(xs, [row[f"{p}_mean"] for p, _ in phases], width * 0.92,
               yerr=[row[f"{p}_std"] for p, _ in phases], color=C[j], ecolor=INK,
               capsize=3, label=("conflicting edits" if conflict else "disjoint edits")
               + f" (n={int(row['n_runs'])})")
    ax.set_xticks(range(len(phases)), [l for _, l in phases])
    ax.set_ylabel("seconds")
    ax.set_title("Divergence and reconciliation, 2 delegates", loc="left", color=INK)
    ax.legend()
    fig.savefig(FIGS / "exp1_divergence.png")
    plt.close(fig)


def exp2():
    df = load("exp2_incremental")
    if df is None:
        return
    cols = ["full_initial_bytes", "incremental_bytes", "full_after_bytes",
            "incremental_s", "full_after_s"]
    if "plain_clone_bytes" in df.columns:
        cols += ["plain_clone_bytes", "plain_clone_s"]
    s = summarize(df, ["history", "k"], cols)
    s.to_csv(RESULTS / "summary_exp2.csv", index=False)
    fig, axes = plt.subplots(1, 2, figsize=(9, 3.4), sharey=True)
    for ax, (col, title) in zip(axes, [("incremental_bytes", "Fetch K new commits"),
                                       ("full_after_bytes", "Fresh clone of H + K commits")]):
        for j, h in enumerate(sorted(s["history"].unique())):
            r = s[s["history"] == h].sort_values("k")
            ax.errorbar(r["k"], r[f"{col}_mean"] / 1024, yerr=r[f"{col}_std"] / 1024,
                        color=C[j % 3], marker="o", capsize=3, label=f"H = {h}")
        ax.set_xscale("log")
        ax.set_yscale("log")
        for axis in (ax.xaxis, ax.yaxis):
            axis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: f"{v:g}"))
        ax.set_xlabel("K (new commits)")
        ax.set_title(title, loc="left", color=INK)
    axes[0].set_ylabel("wire KiB (both directions)")
    axes[1].legend(title="history")
    fig.savefig(FIGS / "exp2_incremental.png")
    plt.close(fig)


def series_label(mode, fanout):
    return "seed-only (star)" if mode == "seed-only" else f"gossip, fanout {fanout}"


def exp3():
    df = load("exp3_gossip_scaling")
    if df is None:
        return
    df["config"] = [series_label(m, f) for m, f in zip(df["mode"], df["fanout"])]
    df.loc[df["mode"] == "seed-only", "fanout"] = 0
    cols = ["t50_s", "t100_s", "git_bytes", "gossip_bytes", "fetches"]
    s = summarize(df, ["config", "n"], cols)
    s.to_csv(RESULTS / "summary_exp3.csv", index=False)
    fig, axes = plt.subplots(1, 2, figsize=(9, 3.4))
    for j, cfg in enumerate(sorted(s["config"].unique(), key=lambda c: (c[0] != "s", c))):
        r = s[s["config"] == cfg].sort_values("n")
        axes[0].errorbar(r["n"], r["t100_s_mean"], yerr=r["t100_s_std"], color=C[j % 3],
                         marker="o", capsize=3, label=cfg)
        axes[1].errorbar(r["n"], r["gossip_bytes_mean"] / 1024, yerr=r["gossip_bytes_std"] / 1024,
                         color=C[j % 3], marker="o", capsize=3, label=cfg)
    axes[0].set_title("Time until every peer has the update", loc="left", color=INK)
    axes[0].set_ylabel("seconds (t100)")
    axes[1].set_title("Gossip bytes for one update", loc="left", color=INK)
    axes[1].set_ylabel("KiB")
    for ax in axes:
        ax.set_xlabel("peers (N)")
        ax.set_xscale("log", base=2)
        ax.xaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: f"{int(v)}"))
        ax.set_xticks(sorted(s["n"].unique()))
    axes[0].legend()
    fig.savefig(FIGS / "exp3_gossip_scaling.png")
    plt.close(fig)


def exp4():
    df = load("exp4_antientropy")
    if df is None:
        return
    s = summarize(df, ["drop_rate", "n", "fanout", "antientropy_s"], ["t50_s", "t100_s"])
    s.to_csv(RESULTS / "summary_exp4.csv", index=False)
    fig, ax = plt.subplots(figsize=(5, 3.2))
    r = s.sort_values("drop_rate")
    ax.errorbar(r["drop_rate"], r["t100_s_mean"], yerr=r["t100_s_std"], color=C[0],
                marker="o", capsize=3)
    ae = r["antientropy_s"].iloc[0]
    ax.axhline(ae, color=MUTED, linewidth=1, linestyle="--")
    ax.annotate(f"anti-entropy interval ({ae:g} s)", (0, ae), xytext=(2, 4),
                textcoords="offset points", color=MUTED, fontsize=8)
    ax.set_xlabel("fraction of refs announcements dropped")
    ax.set_ylabel("seconds (t100)")
    ax.set_title(f"Recovery by anti-entropy, N = {int(r['n'].iloc[0])}", loc="left", color=INK)
    fig.savefig(FIGS / "exp4_antientropy.png")
    plt.close(fig)


def exp7():
    df = load("exp7_security")
    if df is None:
        return
    cols = ["rejected", "intact", "seconds", "bytes"]
    if "fsck_ok" in df.columns:
        cols.append("fsck_ok")
    s = summarize(df, ["attack"], cols)
    s.to_csv(RESULTS / "summary_exp7.csv", index=False)
    order = ["forged", "tampered", "rollback", "non_maintainer", "gossip_replay", "truncated_pack"]
    label_map = {
        "forged": "Forged\nsig",
        "tampered": "Tampered\nrefs",
        "rollback": "Rollback\nrecord",
        "non_maintainer": "Non-\nmaintainer",
        "gossip_replay": "Gossip\nreplay",
        "truncated_pack": "Truncated\npack",
    }
    s = s.set_index("attack").reindex([a for a in order if a in set(s["attack"])]).reset_index()
    labels = [label_map.get(a, a) for a in s["attack"]]
    fig, axes = plt.subplots(1, 2, figsize=(10.5, 3.4))
    xs = range(len(s))
    w = 0.36
    axes[0].bar([i - w / 2 for i in xs], s["rejected_mean"] * 100, w, color=C[0], label="rejected (%)")
    axes[0].bar([i + w / 2 for i in xs], s["intact_mean"] * 100, w, color=C[2], label="repo intact (%)")
    axes[0].set_ylim(0, 115)
    axes[0].set_ylabel("percent")
    axes[0].set_title("Security checks: rejection & integrity", loc="left", color=INK)
    axes[0].legend()

    axes[1].bar(xs, s["seconds_mean"] * 1000, yerr=s["seconds_std"] * 1000,
                color=C[1], ecolor=INK, capsize=3, width=0.5)
    axes[1].set_ylabel("milliseconds")
    axes[1].set_title(f"Verification & rejection time (n={int(s['n_runs'].iloc[0])})", loc="left", color=INK)
    for ax in axes:
        ax.set_xticks(list(xs), labels)
    fig.savefig(FIGS / "exp7_security.png")
    plt.close(fig)


def exp6():
    df = load("exp6_multinode")
    if df is None:
        return
    cols = ["detect_s", "merge_conv_s", "ff_conv_s", "restart_s",
            "detect_git_bytes", "detect_gossip_bytes", "merge_git_bytes", "merge_gossip_bytes"]
    s = summarize(df, ["conflict", "nodes", "history", "k"], cols)
    s.to_csv(RESULTS / "summary_exp6.csv", index=False)
    phases = [("detect_s", "heal → divergence\nseen by all"),
              ("merge_conv_s", "merge → canonical\nat all nodes"),
              ("ff_conv_s", "fast-forward →\nat all nodes")]
    fig, ax = plt.subplots(figsize=(6, 3.2))
    width = 0.38
    for j, conflict in enumerate(sorted(s["conflict"].unique())):
        row = s[s["conflict"] == conflict].iloc[0]
        xs = [i + (j - 0.5) * width for i in range(len(phases))]
        ax.bar(xs, [row[f"{p}_mean"] for p, _ in phases], width * 0.92,
               yerr=[row[f"{p}_std"] for p, _ in phases], color=C[j], ecolor=INK,
               capsize=3, label=("conflicting edits" if conflict else "disjoint edits")
               + f" (n={int(row['n_runs'])})")
    ax.set_xticks(range(len(phases)), [l for _, l in phases])
    ax.set_ylabel("seconds")
    ax.set_title("Multi-node divergence & reconciliation (4 SLURM nodes)", loc="left", color=INK)
    ax.legend()
    fig.savefig(FIGS / "exp6_multinode.png")
    plt.close(fig)


def exp8():
    df = load("exp8_overhead")
    if df is None:
        return
    cols = ["refs_blob_bytes", "sig_bytes", "git_objects_bytes", "sign_ms", "publish_ms", "verify_ms"]
    s = summarize(df, ["n_refs"], cols).sort_values("n_refs")
    s.to_csv(RESULTS / "summary_exp8.csv", index=False)
    fig, axes = plt.subplots(1, 2, figsize=(9, 3.4))
    axes[0].errorbar(s["n_refs"], s["git_objects_bytes_mean"] / 1024,
                     yerr=s["git_objects_bytes_std"] / 1024, color=C[0], marker="o", capsize=3,
                     label="total Git objects")
    axes[0].errorbar(s["n_refs"], s["refs_blob_bytes_mean"] / 1024,
                     yerr=s["refs_blob_bytes_std"] / 1024, color=C[2], marker="s", capsize=3,
                     label="refs blob")
    axes[0].set_xlabel("signed refs count")
    axes[0].set_ylabel("KiB")
    axes[0].set_title("Sigrefs record size", loc="left", color=INK)
    axes[0].legend()

    axes[1].errorbar(s["n_refs"], s["publish_ms_mean"], yerr=s["publish_ms_std"],
                     color=C[0], marker="o", capsize=3, label="publish (sign + Git)")
    axes[1].errorbar(s["n_refs"], s["verify_ms_mean"], yerr=s["verify_ms_std"],
                     color=C[1], marker="s", capsize=3, label="verify (Git + Ed25519)")
    axes[1].set_xlabel("signed refs count")
    axes[1].set_ylabel("milliseconds")
    axes[1].set_title(f"Sigrefs publish & verify time (n={int(s['n_runs'].iloc[0])})", loc="left", color=INK)
    axes[1].legend()
    fig.savefig(FIGS / "exp8_overhead.png")
    plt.close(fig)


def exp3_tail():
    df = load("exp3_arrivals")
    if df is None:
        return
    df["config"] = [series_label(m, f) for m, f in zip(df["mode"], df["fanout"])]
    s = df.groupby(["config", "n", "via"])["arrival_s"].agg(["count", "mean", "max"]).reset_index()
    s.to_csv(RESULTS / "summary_exp3_tail.csv", index=False)

    n_val = int(df["n"].max())
    sub = df[df["n"] == n_val]
    fig, ax = plt.subplots(figsize=(5.5, 3.4))
    for j, cfg in enumerate(sorted(sub["config"].unique(), key=lambda c: (c[0] != "s", c))):
        vals = sorted(sub[sub["config"] == cfg]["arrival_s"])
        ys = [(i + 1) / len(vals) * 100 for i in range(len(vals))]
        ax.step(vals, ys, where="post", color=C[j % 3], label=cfg)
    ae = float(sub["antientropy_s"].iloc[0])
    ax.axvline(ae, color=MUTED, linewidth=1, linestyle="--")
    ax.annotate(f"anti-entropy ({ae:g} s)", (ae, 10), xytext=(4, 0),
                textcoords="offset points", color=MUTED, fontsize=8)
    ax.set_xlabel("arrival time (seconds)")
    ax.set_ylabel("followers converged (%)")
    ax.set_title(f"Per-peer arrival CDF (N = {n_val})", loc="left", color=INK)
    ax.legend()
    fig.savefig(FIGS / "exp3_tail.png")
    plt.close(fig)


def main():
    FIGS.mkdir(exist_ok=True)
    for f in (exp1, exp2, exp3, exp3_tail, exp4, exp6, exp7, exp8):
        f()
    print("wrote", sorted(p.name for p in FIGS.glob("*.png")))


if __name__ == "__main__":
    main()

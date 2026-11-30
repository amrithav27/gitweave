"""`gw lab`: a local sandbox of peers plus an experiment runner, on one web page.

Every action calls the same code as the CLI (workcopy.push/track/checkout,
Policy, the node's control socket), and every peer is a real `gw node start`
process with its own key, storage, gossip port and git daemon. So the page
shows the protocol actually running, not a simulation of it.

Experiments run as `python -m experiments.<name>` subprocesses and write their
CSVs under the lab directory, never into results/, so the reported numbers
can't be overwritten from the UI.

Binds to 127.0.0.1. POSTs must be application/json (see server.py).
"""

import csv
import json
import mimetypes
import os
import re
import shutil
import signal
import socket
import statistics
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .. import gitutil
from ..cli import repo_status, sync_seeds
from ..config import Profile, Seed
from ..gossip.node import ctl
from ..metrics.timing import read_events
from ..policy import Policy
from ..storage import Storage
from ..workcopy import checkout, init_repo, push, remote_name, track
from .server import STATIC, api_graph

ROOT = Path(__file__).resolve().parents[2]
FIGURES = ROOT / "figures"
NAMES = ["alice", "bob", "carol", "dave", "erin", "frank", "grace", "heidi"]
FILE_RE = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9_.-]{0,63}$")


_HANDED_OUT: set[int] = set()


def _free_port() -> int:
    # The probe socket closes before the node binds, so remember what we handed
    # out; otherwise gossip and git could be given the same port.
    for port in range(21000, 32000):
        if port in _HANDED_OUT:
            continue
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
            except OSError:
                continue
            _HANDED_OUT.add(port)
            return port
    raise RuntimeError("no free port")


def _wait(pred, timeout: float, interval: float = 0.1) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(interval)
    return False


class LabError(ValueError):
    pass


def _holds(st: Storage, rid: str) -> bool:
    """The repo is usable: identity doc readable and at least one verified namespace."""
    if not st.exists(rid):
        return False
    try:
        repo = st.repo(rid)
        repo.doc()
        return bool(repo.namespaces())
    except (LookupError, ValueError, gitutil.GitError):
        return False


# --------------------------------------------------------------------------- peers

class Peer:
    def __init__(self, idx: int, alias: str, home: Path):
        self.idx, self.alias = idx, alias
        self.profile = Profile(home)
        self.work = home / "work"
        self.proc: subprocess.Popen | None = None

    @property
    def nid(self) -> str:
        return self.profile.identity().nid

    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None


class Lab:
    def __init__(self, base: Path):
        self.base = base
        self.lock = threading.RLock()
        self.peers: list[Peer] = []
        self.rid: str | None = None
        self.log: list[dict] = []
        self.jobs = JobRunner(base / "results")
        self._fresh_dir()

    def _fresh_dir(self):
        if (self.base / "peers").exists():
            shutil.rmtree(self.base / "peers")
        (self.base / "peers").mkdir(parents=True)

    def note(self, text: str, peer: int | None = None, kind: str = "info"):
        self.log.append({"t": time.time(), "peer": peer, "text": text, "kind": kind})
        del self.log[:-200]

    def peer(self, i) -> Peer:
        try:
            return self.peers[int(i)]
        except (IndexError, TypeError, ValueError):
            raise LabError(f"no peer {i!r}")

    def _wc(self, pr: Peer) -> Path:
        if not (pr.work / ".git").exists():
            raise LabError(f"{pr.alias} has no working copy yet: create or clone the repo first")
        return pr.work

    # -- membership

    def add_peer(self, start: bool = True) -> Peer:
        with self.lock:
            idx = len(self.peers)
            if idx >= 12:
                raise LabError("the lab is capped at 12 peers")
            alias = NAMES[idx] if idx < len(NAMES) else f"peer{idx}"
            pr = Peer(idx, alias, self.base / "peers" / f"{idx}-{alias}")
            pr.profile.init(alias=alias, gossip_port=_free_port(), git_port=_free_port(),
                            antientropy_interval=3.0)
            # Bootstrap off the first peer; peer exchange finds the rest.
            if self.peers:
                self._set_seeds(pr, [self.peers[0]])
            self.peers.append(pr)
            if self.rid:
                Policy(pr.profile.policy_path).add(self.rid)
            self.note(f"{alias} joined (new Ed25519 key {pr.nid[:12]}…)", idx)
        if start:
            self.start(idx)
        return pr

    def _set_seeds(self, pr: Peer, seeds: list[Peer]):
        cfg = pr.profile.config()
        cfg.seeds = [Seed(s.nid, s.profile.config().host, s.profile.config().gossip_port,
                          s.profile.config().git_port) for s in seeds]
        pr.profile.save_config(cfg)

    def start(self, i):
        pr = self.peer(i)
        if pr.running():
            return
        log = open(pr.profile.home / "node.log", "a")
        pr.proc = subprocess.Popen(
            [sys.executable, "-m", "gitweave.cli", "--home", str(pr.profile.home), "node", "start"],
            stdout=log, stderr=log, cwd=ROOT)
        ok = _wait(lambda: (ctl(pr.profile, {"cmd": "status"}, timeout=2) or {}).get("ok"), 20)
        if not ok:
            raise LabError(f"{pr.alias}'s node did not start; see {pr.profile.home / 'node.log'}")
        self.note(f"{pr.alias} came online", pr.idx, "ok")

    def stop(self, i):
        pr = self.peer(i)
        if not pr.running():
            return
        ctl(pr.profile, {"cmd": "stop"}, timeout=5)
        try:
            pr.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pr.proc.kill()
            pr.proc.wait()
        pr.proc = None
        self.note(f"{pr.alias} went offline (partitioned: no serving, no fetching)", pr.idx, "warn")

    def configure(self, i, fanout=None, drop_rate=None, antientropy_interval=None):
        pr = self.peer(i)
        cfg = pr.profile.config()
        if fanout is not None:
            cfg.fanout = max(1, min(16, int(fanout)))
        if drop_rate is not None:
            cfg.drop_rate = max(0.0, min(1.0, float(drop_rate)))
        if antientropy_interval is not None:
            cfg.antientropy_interval = max(0.5, min(120.0, float(antientropy_interval)))
        pr.profile.save_config(cfg)
        self.note(f"{pr.alias}: fanout {cfg.fanout}, drop {cfg.drop_rate:.0%}, "
                  f"anti-entropy every {cfg.antientropy_interval:g} s", pr.idx)
        if pr.running():          # config is read at node start
            self.stop(i)
            self.start(i)

    # -- repository

    def create_repo(self, i, name="demo", commits=3, delegates=(), threshold=1):
        pr = self.peer(i)
        with self.lock:
            if self.rid:
                raise LabError("the sandbox already has a repository; reset to start over")
            delegates = [self.peer(d) for d in (delegates or [i])]
            threshold = int(threshold)
            if not 1 <= threshold <= len(delegates):
                raise LabError(f"threshold must be between 1 and {len(delegates)}")
            if pr.work.exists():
                shutil.rmtree(pr.work)
            pr.work.mkdir(parents=True)
            g = lambda *a: gitutil.git(pr.work, *a, env=self._author(pr))
            g("init", "--quiet", "-b", "main")
            (pr.work / "README.md").write_text(f"# {name}\n\nCreated in the gitweave lab.\n")
            g("add", ".")
            g("commit", "--quiet", "-m", "initial commit")
            for k in range(max(0, int(commits) - 1)):
                (pr.work / f"notes-{k}.txt").write_text(f"note {k} by {pr.alias}\n")
                g("add", ".")
                g("commit", "--quiet", "-m", f"add notes-{k}.txt")
            rid = init_repo(pr.profile, pr.work, name,
                            delegates=[d.profile.identity().did for d in delegates],
                            threshold=threshold)
            self.rid = rid
            for other in self.peers:
                Policy(other.profile.policy_path).add(rid)
                ctl(other.profile, {"cmd": "inventory"})
            ctl(pr.profile, {"cmd": "announce", "rid": rid})
            names = ", ".join(d.alias for d in delegates)
            self.note(f"{pr.alias} created {name} ({rid}); delegates {names}, threshold {threshold}",
                      pr.idx, "ok")
        return rid

    def _need_rid(self) -> str:
        if not self.rid:
            raise LabError("create a repository first")
        return self.rid

    def clone(self, i):
        pr, rid = self.peer(i), self._need_rid()
        if (pr.work / ".git").exists():
            raise LabError(f"{pr.alias} already has a working copy")
        Policy(pr.profile.policy_path).add(rid)
        st = Storage(pr.profile.storage_dir)
        if not _holds(st, rid):
            # Ask the running node first (it knows every peer); fall back to a
            # direct fetch from seeds, which is what `gw repo clone` does.
            if ctl(pr.profile, {"cmd": "sync"}) is not None:
                _wait(lambda: _holds(st, rid), 10)
            if not _holds(st, rid):
                if not pr.profile.config().seeds:
                    self._set_seeds(pr, [p for p in self.peers if p is not pr][:1])
                sync_seeds(pr.profile, rid)
        if not _holds(st, rid):
            raise LabError(f"{pr.alias} could not fetch {rid}: is a peer holding it online?")
        ctl(pr.profile, {"cmd": "inventory"})
        checkout(pr.profile, rid, pr.work)
        self.note(f"{pr.alias} cloned the repo and checked out the canonical branch", pr.idx, "ok")

    @staticmethod
    def _author(pr: Peer) -> dict:
        email = f"{pr.alias}@lab.local"
        return {"GIT_AUTHOR_NAME": pr.alias, "GIT_AUTHOR_EMAIL": email,
                "GIT_COMMITTER_NAME": pr.alias, "GIT_COMMITTER_EMAIL": email}

    def commit(self, i, file="notes.txt", text="", message=""):
        pr = self.peer(i)
        wd = self._wc(pr)
        if not FILE_RE.match(file or ""):
            raise LabError("file name: letters, digits, '.', '_' or '-' only, no folders")
        if (wd / ".git" / "MERGE_HEAD").exists():
            raise LabError(f"{pr.alias} is in the middle of a merge: resolve or abort it first")
        text = text or f"edit by {pr.alias} at {time.strftime('%H:%M:%S')}"
        with open(wd / file, "a") as f:
            f.write(text.rstrip("\n") + "\n")
        g = lambda *a: gitutil.git(wd, *a, env=self._author(pr))
        g("add", file)
        g("commit", "--quiet", "-m", message or f"{pr.alias}: edit {file}")
        oid = gitutil.rev_parse(wd, "HEAD")
        self.note(f"{pr.alias} committed {oid[:8]} \"{message or 'edit ' + file}\" "
                  f"(local only until pushed)", pr.idx)

    def push(self, i):
        pr = self.peer(i)
        new, canon = push(pr.profile, self._wc(pr))
        if not new:
            self.note(f"{pr.alias}: nothing new to publish", pr.idx)
            return
        announced = ctl(pr.profile, {"cmd": "announce", "rid": self._need_rid()}) is not None
        self.note(f"{pr.alias} signed sigrefs {new[:8]}"
                  + (" and announced it" if announced else " (offline: announces when back)")
                  + (" · DIVERGED" if canon.diverged else ""), pr.idx, "warn" if canon.diverged else "ok")

    def sync(self, i):
        pr = self.peer(i)
        if ctl(pr.profile, {"cmd": "sync"}) is not None:
            self.note(f"{pr.alias} ran an anti-entropy round with every known peer", pr.idx)
            return
        res = sync_seeds(pr.profile, self._need_rid())
        self.note(f"{pr.alias} (offline) fetched directly from {len(res)} seed(s)", pr.idx)

    def merge(self, i, j):
        pr, other = self.peer(i), self.peer(j)
        wd = self._wc(pr)
        if pr is other:
            raise LabError("pick a different peer to merge from")
        track(pr.profile, wd)
        branch = Storage(pr.profile.storage_dir).repo(self._need_rid()).doc().default_branch
        ref = f"{remote_name(other.nid)}/{branch}"
        if not gitutil.rev_parse(wd, f"refs/remotes/{ref}"):
            raise LabError(f"{pr.alias} has not received {other.alias}'s {branch} yet; sync first")
        before = gitutil.rev_parse(wd, "HEAD")
        proc = subprocess.run(["git", "-C", str(wd), "merge", "--no-edit", ref],
                              capture_output=True, text=True,
                              env={**os.environ, **self._author(pr), "GIT_CONFIG_NOSYSTEM": "1",
                                   "GIT_CONFIG_GLOBAL": os.devnull})
        if proc.returncode != 0:
            files = gitutil.git(wd, "diff", "--name-only", "--diff-filter=U").split()
            if not files:
                raise LabError(f"merge failed: {proc.stderr.strip() or proc.stdout.strip()}")
            self.note(f"{pr.alias} merging {other.alias}: conflict in {', '.join(files)}; "
                      f"resolve it by hand", pr.idx, "warn")
            return {"conflict": True}
        after = gitutil.rev_parse(wd, "HEAD")
        if after == before:
            self.note(f"{pr.alias} already contains {other.alias}'s work", pr.idx)
        else:
            kind = "merge commit" if len(gitutil.git(wd, "rev-list", "--parents", "-n1", "HEAD").split()) > 2 \
                else "fast-forward"
            self.note(f"{pr.alias} took {other.alias}'s work ({kind} {after[:8]}); push to publish",
                      pr.idx, "ok")
        return {"conflict": False}

    def conflicts(self, pr: Peer) -> dict[str, str]:
        if not (pr.work / ".git" / "MERGE_HEAD").exists():
            return {}
        files = gitutil.git(pr.work, "diff", "--name-only", "--diff-filter=U").split()
        return {f: (pr.work / f).read_text(errors="replace") for f in files}

    def resolve(self, i, files: dict):
        pr = self.peer(i)
        wd = self._wc(pr)
        open_ = self.conflicts(pr)
        if not open_:
            raise LabError(f"{pr.alias} has no merge in progress")
        for name, content in files.items():
            if name not in open_:
                raise LabError(f"{name} is not a conflicted file")
            if re.search(r"^(<{7}|>{7})( |$)", content, re.M):
                raise LabError(f"{name} still has conflict markers")
            (wd / name).write_text(content)
            gitutil.git(wd, "add", name)
        if gitutil.git(wd, "diff", "--name-only", "--diff-filter=U"):
            raise LabError("other files are still conflicted")
        gitutil.git(wd, "commit", "--quiet", "--no-edit", env=self._author(pr))
        self.note(f"{pr.alias} resolved the conflict by hand (merge {gitutil.rev_parse(wd, 'HEAD')[:8]}); "
                  f"push to publish", pr.idx, "ok")

    def abort(self, i):
        pr = self.peer(i)
        gitutil.git(self._wc(pr), "merge", "--abort", check=False)
        self.note(f"{pr.alias} aborted the merge", pr.idx)

    def reset(self):
        with self.lock:
            for pr in self.peers:
                try:
                    self.stop(pr.idx)
                except Exception:
                    if pr.proc:
                        pr.proc.kill()
            self.peers, self.rid, self.log = [], None, []
            self._fresh_dir()
            self.note("sandbox reset")

    def shutdown(self):
        self.jobs.cancel()
        for pr in self.peers:
            if pr.running():
                try:
                    self.stop(pr.idx)
                except Exception:
                    pr.proc.kill()

    # -- read side

    def state(self) -> dict:
        peers = list(self.peers)
        by_git_port = {}
        out = []
        for pr in peers:
            cfg = pr.profile.config()
            by_git_port[f"{cfg.host}:{cfg.git_port}"] = pr.idx
            live = ctl(pr.profile, {"cmd": "status"}, timeout=2) if pr.running() else None
            repo = None
            if self.rid and _holds(Storage(pr.profile.storage_dir), self.rid):
                try:
                    repo = repo_status(pr.profile, self.rid)
                except (LookupError, gitutil.GitError) as e:
                    repo = {"error": str(e)}
            wc = None
            if (pr.work / ".git").exists():
                head = gitutil.rev_parse(pr.work, "HEAD")
                dirty = bool(gitutil.git(pr.work, "status", "--porcelain", "--untracked-files=no"))
                wc = {"head": head, "dirty": dirty, "conflicts": self.conflicts(pr),
                      "subject": gitutil.git(pr.work, "log", "-1", "--format=%s") if head else ""}
            out.append({
                "idx": pr.idx, "alias": pr.alias, "nid": pr.nid, "did": pr.profile.identity().did,
                "running": bool(live), "gossip_port": cfg.gossip_port, "git_port": cfg.git_port,
                "fanout": cfg.fanout, "drop_rate": cfg.drop_rate,
                "antientropy_interval": cfg.antientropy_interval,
                "known": [p["nid"] for p in (live or {}).get("peers", [])],
                "gossip_in": (live or {}).get("gossip_bytes_in", 0),
                "gossip_out": (live or {}).get("gossip_bytes_out", 0),
                "follows": bool(self.rid) and self.rid in Policy(pr.profile.policy_path).follow,
                "repo": repo, "wc": wc,
            })
        events = []
        for pr in peers:
            for e in read_events(pr.profile.events_path)[-60:]:
                if e["kind"] == "fetch" and not e.get("up_to_date"):
                    events.append({"t": e["t"], "to": pr.idx, "from": by_git_port.get(e["peer"]),
                                   "bytes_in": e["bytes_in"], "bytes_out": e["bytes_out"],
                                   "seconds": e["seconds"], "accepted": len(e["accepted"]),
                                   "rejected": e["rejected"]})
                elif e["kind"] in ("dropped", "gossip_reject", "fetch_error"):
                    events.append({"t": e["t"], "to": pr.idx, "kind": e["kind"],
                                   "detail": e.get("reason") or e.get("error") or ""})
        events.sort(key=lambda e: e["t"], reverse=True)
        return {"rid": self.rid, "peers": out, "events": events[:40],
                "log": self.log[-60:][::-1], "job": self.jobs.current_brief()}

    def graph(self, i) -> dict:
        pr = self.peer(i)
        if not self.rid or not Storage(pr.profile.storage_dir).exists(self.rid):
            return {"commits": [], "tips": {}, "canonical": None}
        return api_graph(pr.profile, self.rid)


# --------------------------------------------------------------------------- experiments

def _p(name, type_, default, help_=""):
    return {"name": name, "type": type_, "default": default, "help": help_}


SEEDS = _p("seeds", "ints", "0", "RNG seeds; the report uses 0 1 2 3 4")
EXPERIMENTS = [
    {"id": "exp1", "module": "experiments.exp1_divergence", "req": "R-EXP-1",
     "title": "Divergence and reconciliation",
     "what": "Two delegates commit while partitioned, reconnect, detect divergence, merge, converge.",
     "params": [SEEDS, _p("followers", "int", 2), _p("history", "int", 50), _p("k", "int", 5),
                _p("conflict", "flag", False, "edit the same lines"), _p("antientropy", "float", 5.0)],
     "keys": ["conflict"], "metrics": ["detect_s", "merge_conv_s", "ff_conv_s", "detect_git_bytes"],
     "figure": "exp1_divergence.png", "est": "≈ 15 s per seed"},
    {"id": "exp2", "module": "experiments.exp2_incremental", "req": "R-EXP-2",
     "title": "Incremental vs full transfer",
     "what": "Bytes to fetch k new commits vs a fresh clone, across history sizes.",
     "params": [SEEDS, _p("history", "ints", "10 100"), _p("k", "ints", "1 10")],
     "keys": ["history", "k"], "metrics": ["incremental_bytes", "full_after_bytes", "plain_clone_bytes"],
     "figure": "exp2_incremental.png", "est": "≈ 2 s per configuration"},
    {"id": "exp3", "module": "experiments.exp3_gossip_scaling", "req": "R-EXP-3",
     "title": "Gossip vs seed-only",
     "what": "Time for one commit to reach every peer, by peer count and fanout.",
     "params": [SEEDS, _p("n", "ints", "4 8"), _p("fanout", "ints", "2 3"),
                _p("antientropy", "float", 10.0)],
     "keys": ["mode", "fanout", "n"], "metrics": ["t50_s", "t100_s", "gossip_bytes"],
     "figure": "exp3_gossip_scaling.png", "est": "≈ 20–60 s per configuration"},
    {"id": "exp4", "module": "experiments.exp4_antientropy", "req": "R-EXP-4",
     "title": "Anti-entropy under loss",
     "what": "Drop a fraction of announcements; anti-entropy alone must repair the rest.",
     "params": [SEEDS, _p("n", "int", 8), _p("fanout", "int", 3), _p("drop", "floats", "0 0.5 1"),
                _p("antientropy", "float", 2.0)],
     "keys": ["drop_rate"], "metrics": ["t50_s", "t100_s"],
     "figure": "exp4_antientropy.png", "est": "≈ 10 s per drop rate"},
    {"id": "exp6", "module": "experiments.exp6_multinode", "req": "R-EXP-6",
     "title": "Multi-node run", "runnable": False,
     "what": "Needs four SLURM nodes, so it cannot run here: submit run_rce.sh on the cluster.",
     "params": [], "keys": ["conflict"], "metrics": [], "figure": "exp6_multinode.png"},
    {"id": "exp7", "module": "experiments.exp7_security", "req": "R-EXP-7",
     "title": "Security matrix",
     "what": "Forged, tampered, rolled-back, non-delegate, replayed and truncated updates.",
     "params": [SEEDS, _p("history", "int", 10)],
     "keys": ["attack"], "metrics": ["rejected", "intact", "fsck_ok", "seconds"],
     "figure": "exp7_security.png", "est": "≈ 5 s per seed"},
    {"id": "exp8", "module": "experiments.exp8_overhead", "req": "R-EXP-8",
     "title": "Signed-refs overhead",
     "what": "Record size and sign / publish / verify time as the number of refs grows.",
     "params": [SEEDS, _p("refs", "ints", "1 5 20 50")],
     "keys": ["n_refs"], "metrics": ["refs_blob_bytes", "sign_ms", "publish_ms", "verify_ms"],
     "figure": "exp8_overhead.png", "est": "≈ 5 s per seed"},
    {"id": "resources", "module": "experiments.exp_resources", "req": "NFR-7",
     "title": "Idle node resources",
     "what": "Memory and CPU of one idle gw node process.",
     "params": [SEEDS, _p("window", "float", 3.0, "seconds to sample")],
     "keys": [], "metrics": ["rss_mb", "cpu_pct"], "figure": None, "est": "≈ 5 s per seed"},
]
EXP_BY_ID = {e["id"]: e for e in EXPERIMENTS}


def _build_argv(exp: dict, args: dict, out_csv: Path) -> list[str]:
    argv = [sys.executable, "-u", "-m", exp["module"]]
    for p in exp["params"]:
        v = args.get(p["name"], p["default"])
        flag = "--" + p["name"]
        try:
            if p["type"] == "flag":
                if v in (True, "true", "1", 1):
                    argv.append(flag)
            elif p["type"] in ("ints", "floats"):
                conv = int if p["type"] == "ints" else float
                vals = [str(conv(x)) for x in str(v).replace(",", " ").split()]
                if not vals:
                    raise ValueError
                argv += [flag, *vals]
            else:
                argv += [flag, str((int if p["type"] == "int" else float)(v))]
        except (TypeError, ValueError):
            raise LabError(f"{p['name']}: not a valid {p['type']}")
    argv += ["--out", str(out_csv)]
    if exp["id"] == "exp3":
        argv += ["--arrivals-out", str(out_csv.with_name(out_csv.stem + "-arrivals.csv"))]
    return argv


def summarize(rows: list[dict], keys: list[str], metrics: list[str]) -> list[dict]:
    groups: dict[tuple, list[dict]] = {}
    for r in rows:
        groups.setdefault(tuple(r.get(k, "") for k in keys), []).append(r)
    out = []
    for key, rs in groups.items():
        entry = {"key": dict(zip(keys, key)), "n": len(rs), "metrics": {}}
        for m in metrics:
            vals = []
            for r in rs:
                try:
                    vals.append(float(r[m]))
                except (KeyError, TypeError, ValueError):
                    pass
            if vals:
                entry["metrics"][m] = {"mean": statistics.fmean(vals),
                                       "std": statistics.stdev(vals) if len(vals) > 1 else None}
        out.append(entry)
    return out


# How to re-draw each experiment's figure from one lab run, with the same code
# (experiments/plot.py) that made the reported figures. Each entry: the CSVs the
# plot functions expect, keyed by the canonical name, and the functions to call.
PLOTS = {
    "exp1": ({"exp1_divergence": "csv"}, ["exp1"]),
    "exp2": ({"exp2_incremental": "csv"}, ["exp2"]),
    "exp3": ({"exp3_gossip_scaling": "csv", "exp3_arrivals": "arrivals"}, ["exp3", "exp3_tail"]),
    "exp4": ({"exp4_antientropy": "csv"}, ["exp4"]),
    "exp7": ({"exp7_security": "csv"}, ["exp7"]),
    "exp8": ({"exp8_overhead": "csv"}, ["exp8"]),
}

# Runs in a child process: plot.py sets matplotlib's backend and keeps module-level
# paths, so the lab server never imports matplotlib or pandas itself.
_RENDER = r"""
import json, shutil, sys
from pathlib import Path
spec = json.loads(sys.argv[1])
import experiments.plot as P
work, out = Path(spec["work"]), Path(spec["out"])
work.mkdir(parents=True, exist_ok=True); out.mkdir(parents=True, exist_ok=True)
for name, src in spec["srcs"].items():
    if Path(src).exists():
        shutil.copy(src, work / f"{name}.csv")
P.RESULTS, P.FIGS = work, out
for fn in spec["fns"]:
    try:
        getattr(P, fn)()
    except Exception as e:
        print(f"plot {fn} failed: {type(e).__name__}: {e}", file=sys.stderr)
"""


class JobRunner:
    """One experiment at a time: they spawn many peers and compete for ports and CPU."""

    def __init__(self, out_dir: Path):
        self.out_dir = out_dir
        self.lock = threading.Lock()
        self.jobs: dict[int, dict] = {}
        self.next_id = 1

    def current_brief(self):
        with self.lock:
            for j in self.jobs.values():
                if j["status"] == "running":
                    return {"id": j["id"], "exp": j["exp"]}
        return None

    def start(self, exp_id: str, args: dict) -> int:
        exp = EXP_BY_ID.get(exp_id)
        if not exp or exp.get("runnable") is False:
            raise LabError(f"{exp_id} cannot be run from the lab")
        with self.lock:
            if any(j["status"] == "running" for j in self.jobs.values()):
                raise LabError("an experiment is already running; wait or cancel it")
            jid = self.next_id
            self.next_id += 1
            self.out_dir.mkdir(parents=True, exist_ok=True)
            # Unique per run: job numbers restart with the lab, and experiments append
            # to their CSV, so reusing a name would mix an old run's rows into this one.
            tag = f"{exp_id}-{time.strftime('%Y%m%d-%H%M%S')}-job{jid}"
            out_csv = self.out_dir / f"{tag}.csv"
            argv = _build_argv(exp, args, out_csv)
            proc = subprocess.Popen(argv, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    text=True, start_new_session=True,
                                    env={**os.environ, "PYTHONPATH": str(ROOT)})
            job = {"id": jid, "exp": exp_id, "tag": tag, "argv": argv[1:], "csv": out_csv, "proc": proc,
                   "lines": [], "status": "running", "started": time.time(), "ended": None,
                   "returncode": None, "plotted_rows": 0, "rendering": False, "plot_error": ""}
            self.jobs[jid] = job
        threading.Thread(target=self._pump, args=(job,), daemon=True).start()
        return jid

    def _pump(self, job):
        for line in job["proc"].stdout:
            job["lines"].append(line.rstrip("\n"))
            del job["lines"][:-500]
        rc = job["proc"].wait()
        job["returncode"] = rc
        job["ended"] = time.time()
        if job["status"] == "running":
            job["status"] = "done" if rc == 0 else "failed"

    def cancel(self, jid=None):
        with self.lock:
            for j in self.jobs.values():
                if j["status"] == "running" and (jid is None or j["id"] == int(jid)):
                    j["status"] = "cancelled"
                    try:   # the experiment's own peer processes share its session
                        os.killpg(j["proc"].pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass

    def view(self, jid, since: int = 0) -> dict:
        j = self.jobs.get(int(jid))
        if not j:
            raise LabError(f"no job {jid}")
        exp = EXP_BY_ID[j["exp"]]
        rows = []
        if j["csv"].exists():
            with open(j["csv"]) as f:
                rows = list(csv.DictReader(f))
        if rows and len(rows) != j["plotted_rows"] and not j["rendering"] and j["exp"] in PLOTS:
            j["rendering"] = True
            threading.Thread(target=self._render, args=(j, len(rows)), daemon=True).start()
        end = j["ended"] or time.time()
        plottable = j["exp"] in PLOTS
        return {"id": j["id"], "exp": j["exp"], "status": j["status"], "returncode": j["returncode"],
                "plots": self.plot_urls(j), "plot_error": j["plot_error"], "plottable": plottable,
                "rendering": j["rendering"],
                # nothing to draw counts as fully drawn, so clients stop waiting
                "plotted_rows": j["plotted_rows"] if plottable else len(rows),
                "cmd": "python " + " ".join(j["argv"]), "elapsed": end - j["started"],
                "lines": j["lines"][since:], "line_count": len(j["lines"]),
                "rows": len(rows), "summary": summarize(rows, exp["keys"], exp["metrics"]),
                "csv": str(j["csv"].relative_to(ROOT)) if j["csv"].is_relative_to(ROOT) else str(j["csv"])}

    def plot_dir(self, j) -> Path:
        return self.out_dir / "plots" / j["tag"]

    def plot_urls(self, j) -> list[str]:
        d = self.plot_dir(j) / "figs"
        if not d.is_dir():
            return []
        return [f"/jobplots/{j['tag']}/{f.name}?v={int(f.stat().st_mtime * 1000)}"
                for f in sorted(d.glob("*.png"))]

    def _render(self, j, nrows: int):
        """Redraw this job's figures from its CSV so far, with experiments/plot.py."""
        try:
            srcs_spec, fns = PLOTS[j["exp"]]
            arrivals = j["csv"].with_name(j["csv"].stem + "-arrivals.csv")
            srcs = {name: str(j["csv"] if which == "csv" else arrivals) for name, which in srcs_spec.items()}
            spec = {"work": str(self.plot_dir(j) / "data"), "out": str(self.plot_dir(j) / "figs"),
                    "srcs": srcs, "fns": fns}
            proc = subprocess.run([sys.executable, "-c", _RENDER, json.dumps(spec)], cwd=ROOT,
                                  capture_output=True, text=True, timeout=120,
                                  env={**os.environ, "PYTHONPATH": str(ROOT), "MPLBACKEND": "Agg"})
            j["plot_error"] = (proc.stderr.strip().splitlines() or [""])[-1] if proc.returncode or proc.stderr else ""
        except Exception as e:
            j["plot_error"] = f"{type(e).__name__}: {e}"
        finally:
            j["plotted_rows"] = nrows
            j["rendering"] = False

    def latest(self) -> dict[str, int]:
        out = {}
        for j in self.jobs.values():
            out[j["exp"]] = max(out.get(j["exp"], 0), j["id"])
        return out


# --------------------------------------------------------------------------- HTTP

class LabHandler(BaseHTTPRequestHandler):
    lab: Lab = None

    def log_message(self, *args):
        pass

    def _json(self, obj, status=200):
        data = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        url = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        lab = self.lab
        try:
            if url.path == "/api/state":
                return self._json(lab.state())
            if url.path == "/api/graph":
                return self._json(lab.graph(q.get("peer", 0)))
            if url.path == "/api/experiments":
                latest = lab.jobs.latest()
                return self._json([{k: v for k, v in e.items() if k != "module"}
                                   | {"has_figure": bool(e["figure"]) and (FIGURES / e["figure"]).exists(),
                                      "plottable": e["id"] in PLOTS,
                                      "last_job": latest.get(e["id"])}
                                   for e in EXPERIMENTS])
            if url.path == "/api/job":
                return self._json(lab.jobs.view(q["id"], int(q.get("since", 0))))
        except (KeyError, LabError, LookupError, gitutil.GitError) as e:
            return self._json({"error": str(e)}, 400)
        except Exception as e:      # report, don't reset the connection
            return self._json({"error": f"lab server error: {type(e).__name__}: {e}"}, 500)
        if url.path.startswith("/figures/"):
            return self._file(FIGURES, url.path[len("/figures/"):])
        if url.path.startswith("/jobplots/"):
            job, _, name = url.path[len("/jobplots/"):].partition("/")
            if not re.fullmatch(r"[a-z0-9]+-\d{8}-\d{6}-job\d+", job):   # no path tricks
                return self.send_error(404)
            return self._file(lab.jobs.out_dir / "plots" / job / "figs", name)
        name = "lab.html" if url.path in ("", "/") else url.path.lstrip("/")
        self._file(STATIC, name)

    def do_POST(self):
        if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
            return self._json({"error": "expected application/json"}, 415)
        lab = self.lab
        try:
            b = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or "{}")
            path = urlparse(self.path).path
            actions = {
                "/api/peer/add": lambda: {"idx": lab.add_peer(b.get("start", True)).idx},
                "/api/peer/start": lambda: lab.start(b["peer"]),
                "/api/peer/stop": lambda: lab.stop(b["peer"]),
                "/api/peer/config": lambda: lab.configure(b["peer"], b.get("fanout"), b.get("drop_rate"),
                                                          b.get("antientropy_interval")),
                "/api/repo/create": lambda: {"rid": lab.create_repo(
                    b["peer"], b.get("name", "demo"), b.get("commits", 3),
                    b.get("delegates") or [b["peer"]], b.get("threshold", 1))},
                "/api/clone": lambda: lab.clone(b["peer"]),
                "/api/commit": lambda: lab.commit(b["peer"], b.get("file", "notes.txt"),
                                                  b.get("text", ""), b.get("message", "")),
                "/api/push": lambda: lab.push(b["peer"]),
                "/api/sync": lambda: lab.sync(b["peer"]),
                "/api/merge": lambda: lab.merge(b["peer"], b["from"]),
                "/api/resolve": lambda: lab.resolve(b["peer"], b["files"]),
                "/api/abort": lambda: lab.abort(b["peer"]),
                "/api/reset": lab.reset,
                "/api/job/start": lambda: {"id": lab.jobs.start(b["exp"], b.get("args", {}))},
                "/api/job/cancel": lambda: lab.jobs.cancel(b.get("id")),
            }
            if path not in actions:
                return self._json({"error": "not found"}, 404)
            res = actions[path]()
        except (KeyError, LabError, LookupError, gitutil.GitError, RuntimeError) as e:
            msg = str(e) if not isinstance(e, KeyError) else f"missing field {e}"
            return self._json({"error": msg}, 400)
        except Exception as e:
            return self._json({"error": f"lab server error: {type(e).__name__}: {e}"}, 500)
        self._json({"ok": True, **(res or {})})

    def _file(self, base: Path, name: str):
        f = (base / name).resolve()
        if base.resolve() not in f.parents or not f.is_file():
            self.send_error(404)
            return
        data = f.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(f.name)[0] or "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def _lock_sandbox(base: Path):
    """One lab per sandbox directory: a second lab must not wipe a running lab's peers."""
    import fcntl
    base.mkdir(parents=True, exist_ok=True)
    fh = open(base / ".lab.lock", "w")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        fh.close()
        raise LabError(f"another gw lab is already using {base}; stop it first or pass --dir")
    return fh   # keep open for the life of the process


def make_lab_server(base: Path, host: str = "127.0.0.1", port: int = 8090):
    # Order matters: claim the port and the sandbox before touching any files,
    # so a lab that fails to start never deletes another lab's peers.
    srv = ThreadingHTTPServer((host, port), LabHandler)
    try:
        lock = _lock_sandbox(base)
    except LabError:
        srv.server_close()
        raise
    lab = Lab(base)
    lab._lock = lock
    srv.RequestHandlerClass = type("BoundLabHandler", (LabHandler,), {"lab": lab})
    return srv, lab


def serve_lab(base: Path, host: str = "127.0.0.1", port: int = 8090):
    srv, lab = make_lab_server(base, host, port)
    print(f"gitweave lab on http://{host}:{srv.server_address[1]}/  (sandbox: {base})", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        lab.shutdown()
        srv.server_close()

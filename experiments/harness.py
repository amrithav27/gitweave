"""Spin up N local peers, partition and heal them.

Each peer is a separate `gw node start` process with its own profile, git
daemon and ports, so nothing is shared except the filesystem and the clock.
"Partition" = stopping a peer's node: it can still commit and sign locally,
but it neither serves nor fetches until restarted.
"""

import json
import random
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

from gitweave import gitutil
from gitweave.config import Profile, Seed
from gitweave.gossip.node import ctl
from gitweave.metrics.timing import read_events

ROOT = Path(__file__).resolve().parent.parent
SCRATCH = ROOT / "scratch"
RESULTS = ROOT / "results"


_USED_PORTS: set[int] = set()


def free_port() -> int:
    # Prefer ports below Linux's ephemeral range (32768-60999) so outbound
    # client sockets from earlier peers don't collide with later peers' binds.
    for port in range(15000, 32000):
        if port in _USED_PORTS:
            continue
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
            except OSError:
                continue
            _USED_PORTS.add(port)
            return port
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        _USED_PORTS.add(port)
        return port


def wait_until(pred, timeout=60.0, interval=0.02) -> float | None:
    """Poll pred(); return the time.time() it first held, or None on timeout."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return time.time()
        time.sleep(interval)
    return None


def make_history(workdir: Path, n_commits: int, rng: random.Random,
                 n_files: int = 20, bytes_per_edit: int = 2000):
    """Commit random text edits. Random content so compression can't hide transfer cost."""
    if not (workdir / ".git").exists():
        workdir.mkdir(parents=True, exist_ok=True)
        gitutil.git(workdir, "init", "--quiet", "-b", "main")
    for i in range(n_commits):
        name = f"f{rng.randrange(n_files):03d}.txt"
        text = "".join(rng.choice("abcdefghijklmnopqrstuvwxyz \n") for _ in range(bytes_per_edit))
        with open(workdir / name, "a") as f:
            f.write(text)
        gitutil.git(workdir, "add", name)
        gitutil.git(workdir, "commit", "--quiet", "-m", f"edit {name} #{i}")


class Cluster:
    def __init__(self, name: str, n: int, run_id: str, **cfg):
        self.dir = SCRATCH / name / run_id
        if self.dir.exists():
            shutil.rmtree(self.dir)
        self.dir.mkdir(parents=True)
        self.profiles: list[Profile] = []
        self.procs: dict[int, subprocess.Popen] = {}
        for i in range(n):
            p = Profile(self.dir / f"peer{i}")
            p.init(alias=f"peer{i}", gossip_port=free_port(), git_port=free_port(), **cfg)
            self.profiles.append(p)

    def seed(self, i: int) -> Seed:
        p, cfg = self.profiles[i], self.profiles[i].config()
        return Seed(p.identity().nid, cfg.host, cfg.gossip_port, cfg.git_port)

    def set_seeds(self, i: int, seeds: list[int]):
        p = self.profiles[i]
        cfg = p.config()
        cfg.seeds = [self.seed(j) for j in seeds]
        p.save_config(cfg)

    def configure(self, i: int, **kw):
        p = self.profiles[i]
        cfg = p.config()
        for k, v in kw.items():
            setattr(cfg, k, v)
        p.save_config(cfg)

    def nid(self, i: int) -> str:
        return self.profiles[i].identity().nid

    def start(self, i: int, timeout=20.0):
        p = self.profiles[i]
        log = open(p.home / "node.log", "a")
        self.procs[i] = subprocess.Popen(
            [sys.executable, "-m", "gitweave.cli", "--home", str(p.home), "node", "start"],
            stdout=log, stderr=log, cwd=ROOT)
        if wait_until(lambda: (ctl(p, {"cmd": "status"}, timeout=2) or {}).get("ok"),
                      timeout) is None:
            raise RuntimeError(f"peer{i} did not start; see {p.home / 'node.log'}")

    def stop(self, i: int):
        proc = self.procs.pop(i, None)
        if proc is None:
            return
        ctl(self.profiles[i], {"cmd": "stop"}, timeout=5)
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()

    def start_all(self, order=None):
        for i in order or range(len(self.profiles)):
            self.start(i)

    def stop_all(self):
        for i in list(self.procs):
            self.stop(i)

    def ctl(self, i: int, req: dict) -> dict | None:
        return ctl(self.profiles[i], req)

    def events(self, i: int, kind: str | None = None, since: float = 0.0) -> list[dict]:
        return [e for e in read_events(self.profiles[i].events_path)
                if e["t"] >= since and (kind is None or e["kind"] == kind)]

    def git_bytes(self, since: float, until: float = float("inf")) -> int:
        """Total Git wire bytes (both directions) of all fetches in [since, until]."""
        return sum(e["bytes_in"] + e["bytes_out"]
                   for i in range(len(self.profiles))
                   for e in self.events(i, "fetch", since) if e["t"] <= until)

    def gossip_bytes(self, since: float, until: float = float("inf")) -> int:
        """Total gossip bytes sent by all peers in [since, until]."""
        return sum(e["bytes"] for i in range(len(self.profiles))
                   for e in self.events(i, "gossip_out", since) if e["t"] <= until)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.stop_all()


def run_id(seed: int, **params) -> str:
    return "-".join([f"s{seed}"] + [f"{k}{v}" for k, v in sorted(params.items())])


def dump(path: Path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2))

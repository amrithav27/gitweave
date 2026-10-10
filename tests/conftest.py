import socket
from pathlib import Path

import pytest

from gitweave import gitutil
from gitweave.config import Profile


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def commit(workdir: Path, name: str, content: str, msg: str | None = None) -> str:
    (workdir / name).write_text(content)
    gitutil.git(workdir, "add", name)
    gitutil.git(workdir, "commit", "--quiet", "-m", msg or f"edit {name}")
    return gitutil.rev_parse(workdir, "HEAD")


def new_workdir(path: Path) -> Path:
    path.mkdir(parents=True)
    gitutil.git(path, "init", "--quiet", "-b", "main")
    return path


@pytest.fixture
def make_profile(tmp_path):
    def make(name: str, **cfg) -> Profile:
        p = Profile(tmp_path / name / "gw")
        cfg.setdefault("gossip_port", free_port())
        cfg.setdefault("git_port", free_port())
        p.init(alias=name, **cfg)
        return p
    return make


@pytest.fixture
def make_workdir(tmp_path):
    def make(name: str) -> Path:
        return new_workdir(tmp_path / name / "work")
    return make

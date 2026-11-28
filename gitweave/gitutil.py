"""Thin subprocess wrapper over git plumbing."""

import os
import subprocess
from pathlib import Path

ZERO_OID = "0" * 40


class GitError(RuntimeError):
    pass


def git(repo, *args, input=None, env=None, check=True) -> str:
    """Run `git -C repo args...` and return stdout as text (trailing newline stripped)."""
    full_env = dict(os.environ)
    # Keep runs reproducible: no user/system config, fixed identity.
    full_env.update({
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_AUTHOR_NAME": full_env.get("GIT_AUTHOR_NAME", "gitweave"),
        "GIT_AUTHOR_EMAIL": full_env.get("GIT_AUTHOR_EMAIL", "gitweave@localhost"),
        "GIT_COMMITTER_NAME": full_env.get("GIT_COMMITTER_NAME", "gitweave"),
        "GIT_COMMITTER_EMAIL": full_env.get("GIT_COMMITTER_EMAIL", "gitweave@localhost"),
    })
    if env:
        full_env.update(env)
    cmd = ["git"]
    if repo is not None:
        cmd += ["-C", str(repo)]
    cmd += [str(a) for a in args]
    data = input.encode() if isinstance(input, str) else input
    proc = subprocess.run(cmd, input=data, capture_output=True, env=full_env)
    if check and proc.returncode != 0:
        raise GitError(f"{' '.join(cmd)} failed ({proc.returncode}): "
                       f"{proc.stderr.decode(errors='replace').strip()}")
    return proc.stdout.decode(errors="replace").rstrip("\n")


def git_ok(repo, *args) -> bool:
    """Run a git command and return whether it exited 0."""
    return subprocess.run(["git", "-C", str(repo), *map(str, args)],
                          capture_output=True).returncode == 0


def init_bare(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    git(path, "init", "--bare", "--quiet")
    # Staging refs hold unverified data; never advertise them to other peers.
    git(path, "config", "uploadpack.hideRefs", "refs/gw-staging")
    # git daemon refuses repos without this unless --export-all.
    (path / "git-daemon-export-ok").touch()
    return path


def hash_object(repo, data: bytes, write=True) -> str:
    args = ["hash-object", "--stdin"] + (["-w"] if write else [])
    return git(repo, *args, input=data)


def cat_blob(repo, oid: str) -> bytes:
    proc = subprocess.run(["git", "-C", str(repo), "cat-file", "blob", oid],
                          capture_output=True)
    if proc.returncode != 0:
        raise GitError(f"cat-file blob {oid}: {proc.stderr.decode().strip()}")
    return proc.stdout


def mktree(repo, entries: dict[str, str]) -> str:
    """entries: filename -> blob oid."""
    lines = "".join(f"100644 blob {oid}\t{name}\n" for name, oid in sorted(entries.items()))
    return git(repo, "mktree", input=lines)


def tree_entries(repo, tree_ish: str) -> dict[str, str]:
    out = git(repo, "ls-tree", tree_ish)
    entries = {}
    for line in out.splitlines():
        meta, name = line.split("\t", 1)
        entries[name] = meta.split()[2]
    return entries


def commit_tree(repo, tree: str, message: str, parents=()) -> str:
    args = ["commit-tree", tree, "-m", message]
    for p in parents:
        args += ["-p", p]
    return git(repo, *args)


def commit_parents(repo, oid: str) -> list[str]:
    out = git(repo, "rev-list", "--parents", "-n", "1", oid)
    return out.split()[1:]


def rev_parse(repo, ref: str) -> str | None:
    out = git(repo, "rev-parse", "--verify", "--quiet", ref + "^{object}", check=False)
    return out or None


def has_object(repo, oid: str) -> bool:
    return git_ok(repo, "cat-file", "-e", oid)


def check_connectivity(repo, oids: list[str]):
    """Verify every commit, tree, and blob reachable from `oids` is present."""
    if not oids:
        return
    proc = subprocess.run(
        ["git", "-C", str(repo), "rev-list", "--objects", *oids],
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
    )
    if proc.returncode != 0:
        raise GitError(f"connectivity check failed ({proc.returncode}): "
                       f"{proc.stderr.decode(errors='replace').strip()}")


def for_each_ref(repo, prefix: str = "refs/") -> dict[str, str]:
    out = git(repo, "for-each-ref", "--format=%(objectname) %(refname)", prefix)
    refs = {}
    for line in out.splitlines():
        oid, name = line.split(" ", 1)
        refs[name] = oid
    return refs


def update_ref(repo, ref: str, new: str, old: str | None = None):
    args = ["update-ref", ref, new] + ([old] if old is not None else [])
    git(repo, *args)


def delete_ref(repo, ref: str):
    git(repo, "update-ref", "-d", ref)


def update_refs(repo, updates: dict[str, str | None]):
    """Apply several ref updates atomically (None = delete)."""
    if not updates:
        return
    lines = []
    for ref, oid in updates.items():
        lines.append(f"delete {ref}" if oid is None else f"update {ref} {oid}")
    git(repo, "update-ref", "--stdin", input="start\n" + "\n".join(lines) + "\nprepare\ncommit\n")


def is_ancestor(repo, a: str, b: str) -> bool:
    """True if commit a is an ancestor of (or equal to) commit b."""
    return git_ok(repo, "merge-base", "--is-ancestor", a, b)


def merge_base(repo, *oids: str) -> str | None:
    """Best common ancestor of all given commits (None if unrelated)."""
    if len(oids) == 1:
        return oids[0]
    out = git(repo, "merge-base", "--octopus", *oids, check=False)
    return out.split()[0] if out else None

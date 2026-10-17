"""Link a normal Git working copy to a peer's storage.

The working copy gets a remote `rad` pointing at the local storage repo:
    push  refs/heads/*  ->  refs/namespaces/<own nid>/refs/heads/*
    fetch refs/heads/*  <-  canonical branch (derived)
and one remote per other peer (`peer-<last 8 chars of nid>`) tracking that
peer's namespace, so `git merge peer-xxxx/main` reconciles a divergence.
Pushing to our own local storage is not peer-to-peer pushing: between peers
everything is pull-only.
"""

from pathlib import Path

from . import canonical, gitutil, sigrefs
from .config import Profile
from .identity import Identity
from .policy import Policy
from .project import IdentityDoc, rid_from_blob_oid, write_doc
from .storage import RAD_ID, Repo, Storage, ns_prefix


def remote_name(nid: str) -> str:
    return "peer-" + nid[-8:]


def wc_rid(workdir: Path) -> str:
    rid = gitutil.git(workdir, "config", "--get", "gw.rid", check=False)
    if not rid:
        raise LookupError(f"{workdir} is not linked to a gitweave repo (no gw.rid)")
    return rid


def init_repo(profile: Profile, workdir: Path, name: str, description: str = "",
              branch: str = "main", delegates=(), threshold: int = 1) -> str:
    """Create a repo from an existing working copy whose `branch` has commits."""
    ident = profile.identity()
    if not (workdir / ".git").exists():
        raise ValueError(f"{workdir} is not a git repository. Create one first:\n"
                         f"  git init -b {branch} {workdir} && cd {workdir} && "
                         f"git add . && git commit -m init")
    if not gitutil.rev_parse(workdir, f"refs/heads/{branch}"):
        raise ValueError(f"{workdir} has no commits on '{branch}'. Commit something first, "
                         f"or pass --branch <name>")
    doc = IdentityDoc(name, description, branch, list(delegates) or [ident.did], threshold)
    rid = rid_from_blob_oid(gitutil.hash_object(None, doc.to_bytes(), write=False))
    storage = Storage(profile.storage_dir)
    if storage.exists(rid):
        raise FileExistsError(f"{rid} already exists")
    storage.create(rid)
    repo = storage.repo(rid)
    rid2, id_commit = write_doc(repo.path, doc)
    assert rid2 == rid
    gitutil.update_refs(repo.path, {RAD_ID: id_commit, ns_prefix(ident.nid) + RAD_ID: id_commit})
    Policy(profile.policy_path).add(rid)
    link(profile, ident, repo, workdir)
    push(profile, workdir)
    return rid


def link(profile: Profile, ident: Identity, repo: Repo, workdir: Path):
    g = lambda *a: gitutil.git(workdir, *a)
    gitutil.git(workdir, "remote", "remove", "rad", check=False)
    g("remote", "add", "rad", str(repo.path))
    g("config", "--replace-all", "remote.rad.fetch", "+refs/heads/*:refs/remotes/rad/*")
    g("config", "--replace-all", "remote.rad.push",
      f"+refs/heads/*:{ns_prefix(ident.nid)}refs/heads/*")
    g("config", "gw.rid", repo.rid)
    g("config", "gw.home", str(profile.home))


def push(profile: Profile, workdir: Path) -> tuple[str | None, canonical.Canonical]:
    """Copy working-copy branches into our namespace, sign, recompute canonical.
    Returns (new sigrefs oid or None if unchanged, canonical result)."""
    ident = profile.identity()
    repo = Storage(profile.storage_dir).repo(wc_rid(workdir))
    gitutil.git(workdir, "push", "--quiet", "rad")
    # Anyone who publishes a namespace carries the identity doc in it.
    id_commit = gitutil.rev_parse(repo.path, RAD_ID)
    if id_commit and not gitutil.rev_parse(repo.path, ns_prefix(ident.nid) + RAD_ID):
        gitutil.update_ref(repo.path, ns_prefix(ident.nid) + RAD_ID, id_commit)
    new = sigrefs.publish(repo, ident)
    return new, canonical.update(repo)


def track(profile: Profile, workdir: Path):
    """Add/refresh one remote per peer namespace and fetch them all into the working copy."""
    ident = profile.identity()
    repo = Storage(profile.storage_dir).repo(wc_rid(workdir))
    for nid in repo.namespaces():
        if nid == ident.nid:
            continue
        name = remote_name(nid)
        gitutil.git(workdir, "remote", "remove", name, check=False)
        gitutil.git(workdir, "remote", "add", name, str(repo.path))
        gitutil.git(workdir, "config", "--replace-all", f"remote.{name}.fetch",
                    f"+{ns_prefix(nid)}refs/heads/*:refs/remotes/{name}/*")
    gitutil.git(workdir, "fetch", "--quiet", "--all", "--prune")


def checkout(profile: Profile, rid: str, workdir: Path):
    """Create a working copy of the canonical branch."""
    ident = profile.identity()
    repo = Storage(profile.storage_dir).repo(rid)
    branch = repo.doc().default_branch
    canon = canonical.update(repo)
    if not canon.head:
        raise LookupError(f"{rid}: no canonical {branch} yet")
    gitutil.git(None, "clone", "--quiet", "--origin", "rad", "--branch", branch, str(repo.path), str(workdir))
    link(profile, ident, repo, workdir)
    gitutil.git(workdir, "branch", "--quiet", f"--set-upstream-to=rad/{branch}", check=False)
    gitutil.git(workdir, "fetch", "--quiet", "rad")
    track(profile, workdir)

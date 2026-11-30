"""gw command-line entry point (R-CLI-1).

Every command takes --home (or GW_HOME) to pick the peer profile, so several
peers can run on one machine.
"""

import argparse
import json
import sys
from pathlib import Path

from . import canonical, sigrefs, workcopy
from .config import Profile, Seed
from .gitutil import GitError
from .gossip import node as gnode
from .policy import Policy
from .replication.fetch import Fetcher, sync_with_peer
from .storage import Storage


def cmd_id_init(p: Profile, a):
    overrides = {k: v for k, v in (("host", a.host), ("gossip_port", a.gossip_port),
                                   ("git_port", a.git_port)) if v is not None}
    ident = p.init(alias=a.alias, **overrides)
    print(ident.did)


def cmd_id_show(p: Profile, a):
    cfg = p.config()
    ident = p.identity()
    print(json.dumps({"did": ident.did, "alias": cfg.alias, "host": cfg.host,
                      "gossip_port": cfg.gossip_port, "git_port": cfg.git_port,
                      "seed_entry": f"{ident.nid}@{cfg.host}:{cfg.gossip_port}:{cfg.git_port}"},
                     indent=2))


def cmd_seed_add(p: Profile, a):
    # Format: <nid>@<host>:<gossip_port>:<git_port>  (printed by `gw id show`)
    nid, addr = a.seed.split("@", 1)
    host, gport, git_port = addr.rsplit(":", 2)
    cfg = p.config()
    cfg.seeds = [s for s in cfg.seeds if s.nid != nid] + [Seed(nid, host, int(gport), int(git_port))]
    p.save_config(cfg)


def cmd_repo_init(p: Profile, a):
    rid = workcopy.init_repo(p, Path(a.workdir), a.name, a.description, a.branch,
                             a.delegate, a.threshold)
    gnode.ctl(p, {"cmd": "inventory"})
    gnode.ctl(p, {"cmd": "announce", "rid": rid})
    print(rid)


def sync_seeds(p: Profile, rid: str) -> list:
    """One-shot sync with every configured seed, without a running node."""
    fetcher = Fetcher()
    results = []
    try:
        for s in p.config().seeds:
            try:
                results.append(sync_with_peer(p, fetcher, rid, s.host, s.git_port))
            except Exception as e:
                print(f"warning: {s.host}:{s.git_port}: {e}", file=sys.stderr)
    finally:
        fetcher.close()
    return results


def cmd_repo_clone(p: Profile, a):
    Policy(p.policy_path).add(a.rid)
    # Fetch directly from seeds (a running node's sync is asynchronous), then
    # tell the node we now follow this repo.
    sync_seeds(p, a.rid)
    gnode.ctl(p, {"cmd": "inventory"})
    workcopy.checkout(p, a.rid, Path(a.workdir))
    print(f"cloned {a.rid} into {a.workdir}")


def cmd_follow(p: Profile, a):
    Policy(p.policy_path).add(a.rid, a.scope, a.nid)
    gnode.ctl(p, {"cmd": "inventory"})


def cmd_unfollow(p: Profile, a):
    Policy(p.policy_path).remove(a.rid)
    gnode.ctl(p, {"cmd": "inventory"})


def cmd_push(p: Profile, a):
    wd = Path(a.workdir)
    new, canon = workcopy.push(p, wd)
    rid = workcopy.wc_rid(wd)
    if new and gnode.ctl(p, {"cmd": "announce", "rid": rid}) is None:
        print("node not running: changes will be announced when it starts", file=sys.stderr)
    print(f"sigrefs {'updated ' + new[:12] if new else 'unchanged'}; "
          f"canonical {canon.branch} = {(canon.head or '-')[:12]}"
          + ("  (DIVERGED)" if canon.diverged else ""))


def cmd_track(p: Profile, a):
    workcopy.track(p, Path(a.workdir))


def cmd_sync(p: Profile, a):
    if gnode.ctl(p, {"cmd": "sync"}) is not None:
        print("asked running node to sync")
        return
    rids = [a.rid] if a.rid else list(Policy(p.policy_path).follow)
    for rid in rids:
        for r in sync_seeds(p, rid):
            print(f"{rid} <- {r.peer}: accepted {len(r.accepted)}, rejected {len(r.rejected)}, "
                  f"{r.bytes_in} B in / {r.bytes_out} B out, {r.seconds:.3f}s")
            for nid, why in r.rejected.items():
                print(f"  rejected {nid}: {why}")


def repo_status(p: Profile, rid: str) -> dict:
    repo = Storage(p.storage_dir).repo(rid)
    doc = repo.doc()
    canon = canonical.update(repo)
    me = p.identity().nid
    namespaces = []
    for nid in repo.namespaces():
        refs = repo.namespace_refs(nid)
        oid = refs.get("refs/rad/sigrefs")
        try:
            verified = bool(oid) and sigrefs.verify_record(repo, nid, oid) is not None
        except sigrefs.SigrefsError:
            verified = False
        namespaces.append({
            "nid": nid, "self": nid == me, "delegate": nid in doc.delegate_nids,
            "head": refs.get(f"refs/heads/{doc.default_branch}"),
            "sigrefs": oid, "verified": verified})
    return {"rid": rid, "name": doc.name, "branch": doc.default_branch,
            "delegates": doc.delegates, "threshold": doc.threshold,
            "canonical": canon.head, "diverged": canon.diverged,
            "candidates": canon.candidates, "namespaces": namespaces}


def cmd_status(p: Profile, a):
    rids = [a.rid] if a.rid else Storage(p.storage_dir).rids()
    for rid in rids:
        st = repo_status(p, rid)
        if a.json:
            print(json.dumps(st, indent=2))
            continue
        print(f"{st['name']}  {rid}")
        print(f"  delegates {len(st['delegates'])}, threshold {st['threshold']}")
        print(f"  canonical {st['branch']} = {(st['canonical'] or '-')[:12]}"
              + ("   DIVERGED: " + ", ".join(c[:12] for c in st["candidates"])
                 if st["diverged"] else ""))
        for ns in st["namespaces"]:
            tags = [t for t, on in (("self", ns["self"]), ("delegate", ns["delegate"])) if on]
            print(f"  {ns['nid']}  {(ns['head'] or '-')[:12]}  "
                  f"{'verified' if ns['verified'] else 'UNVERIFIED'}  {' '.join(tags)}")


def cmd_node_start(p: Profile, a):
    gnode.run(p)


def cmd_node_stop(p: Profile, a):
    print("stopped" if gnode.ctl(p, {"cmd": "stop"}) else "no node running")


def cmd_node_status(p: Profile, a):
    st = gnode.ctl(p, {"cmd": "status"})
    print(json.dumps(st, indent=2) if st else "no node running")


def cmd_web(p: Profile, a):
    from .web.server import serve
    serve(p, a.host, a.port)


def cmd_lab(p: Profile, a):
    from .web.lab import ROOT, LabError, serve_lab
    try:
        serve_lab(Path(a.dir) if a.dir else ROOT / "scratch" / "lab", a.host, a.port)
    except OSError as e:
        sys.exit(f"error: cannot listen on {a.host}:{a.port} ({e.strerror}); "
                 f"is another gw lab running? try --port")
    except LabError as e:
        sys.exit(f"error: {e}")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="gw", description="peer-to-peer Git replication")
    ap.add_argument("--home", help="profile directory (default $GW_HOME or ~/.gitweave/default)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    idp = sub.add_parser("id").add_subparsers(dest="sub", required=True)
    x = idp.add_parser("init")
    x.add_argument("--alias", default="")
    x.add_argument("--host")
    x.add_argument("--gossip-port", type=int)
    x.add_argument("--git-port", type=int)
    x.set_defaults(fn=cmd_id_init)
    idp.add_parser("show").set_defaults(fn=cmd_id_show)

    sp = sub.add_parser("seed").add_subparsers(dest="sub", required=True)
    x = sp.add_parser("add", help="add <nid>@<host>:<gossip_port>:<git_port>")
    x.add_argument("seed")
    x.set_defaults(fn=cmd_seed_add)

    rp = sub.add_parser("repo").add_subparsers(dest="sub", required=True)
    x = rp.add_parser("init")
    x.add_argument("workdir")
    x.add_argument("--name", required=True)
    x.add_argument("--description", default="")
    x.add_argument("--branch", default="main")
    x.add_argument("--delegate", action="append", default=[],
                   help="delegate DID (repeat); default: yourself")
    x.add_argument("--threshold", type=int, default=1)
    x.set_defaults(fn=cmd_repo_init)
    x = rp.add_parser("clone")
    x.add_argument("rid")
    x.add_argument("workdir")
    x.set_defaults(fn=cmd_repo_clone)

    x = sub.add_parser("follow")
    x.add_argument("rid")
    x.add_argument("--scope", choices=["all", "delegates"], default="all")
    x.add_argument("--nid", action="append", default=[])
    x.set_defaults(fn=cmd_follow)
    x = sub.add_parser("unfollow")
    x.add_argument("rid")
    x.set_defaults(fn=cmd_unfollow)

    x = sub.add_parser("push", help="publish working-copy branches to your namespace")
    x.add_argument("workdir", nargs="?", default=".")
    x.set_defaults(fn=cmd_push)
    x = sub.add_parser("track", help="add remotes for every peer namespace in a working copy")
    x.add_argument("workdir", nargs="?", default=".")
    x.set_defaults(fn=cmd_track)
    x = sub.add_parser("sync")
    x.add_argument("rid", nargs="?")
    x.set_defaults(fn=cmd_sync)
    x = sub.add_parser("status")
    x.add_argument("rid", nargs="?")
    x.add_argument("--json", action="store_true")
    x.set_defaults(fn=cmd_status)

    np_ = sub.add_parser("node").add_subparsers(dest="sub", required=True)
    np_.add_parser("start").set_defaults(fn=cmd_node_start)
    np_.add_parser("stop").set_defaults(fn=cmd_node_stop)
    np_.add_parser("status").set_defaults(fn=cmd_node_status)

    x = sub.add_parser("web")
    x.add_argument("--host", default="127.0.0.1")
    x.add_argument("--port", type=int, default=8080)
    x.set_defaults(fn=cmd_web)

    x = sub.add_parser("lab", help="local sandbox of peers + experiment runner in the browser")
    x.add_argument("--host", default="127.0.0.1")
    x.add_argument("--port", type=int, default=8090)
    x.add_argument("--dir", help="sandbox directory (default scratch/lab in the repo)")
    x.set_defaults(fn=cmd_lab)
    return ap


def main(argv=None):
    a = build_parser().parse_args(argv)
    p = Profile(a.home)
    if a.fn not in (cmd_id_init, cmd_lab) and not p.exists():
        sys.exit(f"no identity at {p.home}; run `gw id init` first")
    try:
        a.fn(p, a)
    except (ValueError, LookupError, FileExistsError, FileNotFoundError, GitError) as e:
        # Expected user-facing failures: one line, no traceback.
        sys.exit(f"error: {e}")


if __name__ == "__main__":
    main()

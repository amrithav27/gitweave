"""stdlib http.server app: /api/* endpoints and static files (R-UI-1).

Read endpoints (R-UI-2..4):
    GET  /api/node              own identity, config, live peer table (if node running)
    GET  /api/repos             status of every repo in storage
    GET  /api/graph?rid=...     recent commits reachable from delegate heads
    GET  /api/events?limit=N    recent fetch events (bytes, duration)
Actions (R-UI-5), JSON body:
    POST /api/follow {rid}  /api/unfollow {rid}  /api/sync {}

Binds to 127.0.0.1 by default. POSTs must be application/json, which a plain
cross-site HTML form cannot send, so another website can't trigger actions.
"""

import json
import mimetypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .. import gitutil
from ..cli import repo_status
from ..config import Profile
from ..gossip.node import ctl
from ..metrics.timing import read_events
from ..policy import Policy
from ..project import check_rid
from ..storage import Storage, ns_prefix

STATIC = Path(__file__).parent / "static"
GRAPH_LIMIT = 40


def api_node(p: Profile) -> dict:
    cfg = p.config()
    ident = p.identity()
    live = ctl(p, {"cmd": "status"}, timeout=3)
    return {"did": ident.did, "nid": ident.nid, "alias": cfg.alias,
            "host": cfg.host, "gossip_port": cfg.gossip_port, "git_port": cfg.git_port,
            "seeds": [s.__dict__ for s in cfg.seeds], "running": bool(live),
            "peers": (live or {}).get("peers", []),
            "gossip_bytes_in": (live or {}).get("gossip_bytes_in"),
            "gossip_bytes_out": (live or {}).get("gossip_bytes_out"),
            "following": sorted(Policy(p.policy_path).follow)}


def api_repos(p: Profile) -> list[dict]:
    out = []
    for rid in Storage(p.storage_dir).rids():
        try:
            out.append(repo_status(p, rid))
        except LookupError as e:
            out.append({"rid": rid, "error": str(e)})
    return out


def api_graph(p: Profile, rid: str) -> dict:
    repo = Storage(p.storage_dir).repo(rid)
    doc = repo.doc()
    tips = {}
    for nid in repo.namespaces():
        oid = gitutil.rev_parse(repo.path, ns_prefix(nid) + f"refs/heads/{doc.default_branch}")
        if oid:
            tips.setdefault(oid, []).append(nid)
    canon = gitutil.rev_parse(repo.path, f"refs/heads/{doc.default_branch}")
    if not tips:
        return {"commits": [], "tips": {}, "canonical": canon}
    fmt = "%H%x00%P%x00%ct%x00%an%x00%s"
    out = gitutil.git(repo.path, "log", "--topo-order", f"-n{GRAPH_LIMIT}",
                      f"--format={fmt}", *tips)
    commits = []
    for line in out.splitlines():
        oid, parents, ts, author, subject = line.split("\x00")
        commits.append({"oid": oid, "parents": parents.split(), "time": int(ts),
                        "author": author, "subject": subject})
    return {"commits": commits, "tips": tips, "canonical": canon}


def api_events(p: Profile, limit: int) -> list[dict]:
    evs = [e for e in read_events(p.events_path) if e["kind"] == "fetch" and not e["up_to_date"]]
    return evs[-limit:][::-1]


class Handler(BaseHTTPRequestHandler):
    profile: Profile = None

    def log_message(self, *args):
        pass

    def _json(self, obj, status=200):
        data = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        url = urlparse(self.path)
        q = parse_qs(url.query)
        p = self.profile
        try:
            if url.path == "/api/node":
                return self._json(api_node(p))
            if url.path == "/api/repos":
                return self._json(api_repos(p))
            if url.path == "/api/graph":
                return self._json(api_graph(p, q["rid"][0]))
            if url.path == "/api/events":
                return self._json(api_events(p, int(q.get("limit", ["30"])[0])))
        except (KeyError, ValueError, LookupError, gitutil.GitError) as e:
            return self._json({"error": str(e)}, 400)
        self._static(url.path)

    def do_POST(self):
        if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
            return self._json({"error": "expected application/json"}, 415)
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or "{}")
            p, path = self.profile, urlparse(self.path).path
            if path == "/api/follow":
                check_rid(body["rid"])
                Policy(p.policy_path).add(body["rid"])
                ctl(p, {"cmd": "inventory"})
            elif path == "/api/unfollow":
                Policy(p.policy_path).remove(body["rid"])
                ctl(p, {"cmd": "inventory"})
            elif path == "/api/sync":
                if ctl(p, {"cmd": "sync"}) is None:
                    return self._json({"error": "node is not running"}, 409)
            else:
                return self._json({"error": "not found"}, 404)
        except (KeyError, ValueError) as e:
            return self._json({"error": str(e)}, 400)
        self._json({"ok": True})

    def _static(self, path: str):
        name = "index.html" if path in ("", "/") else path.lstrip("/")
        f = (STATIC / name).resolve()
        if STATIC.resolve() not in f.parents or not f.is_file():
            self.send_error(404)
            return
        data = f.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(f.name)[0] or "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def make_server(profile: Profile, host: str, port: int) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"profile": profile})
    return ThreadingHTTPServer((host, port), handler)


def serve(profile: Profile, host="127.0.0.1", port=8080):
    srv = make_server(profile, host, port)
    print(f"gitweave web UI on http://{host}:{srv.server_address[1]}/")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass

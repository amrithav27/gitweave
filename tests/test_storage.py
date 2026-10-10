"""Tests for storage layout and the CLI: R-NS-1, R-NS-4, R-CLI-1."""

import json
import urllib.error
import subprocess
import sys

from gitweave import gitutil
from gitweave.replication.serve import start_daemon
from gitweave.storage import Storage, ns_prefix, staging_prefix
from gitweave.workcopy import init_repo
from tests.conftest import commit, free_port


def test_namespaces_share_object_store_and_staging_is_hidden(make_profile, make_workdir):
    alice = make_profile("alice")
    wd = make_workdir("alice")
    head = commit(wd, "a.txt", "1")
    rid = init_repo(alice, wd, "proj")
    repo = Storage(alice.storage_dir).repo(rid)
    a = alice.identity().nid
    assert repo.namespaces() == [a]
    assert repo.namespace_refs(a)["refs/heads/main"] == head

    # A second namespace pointing at the same commit adds no objects.
    count = lambda: gitutil.git(repo.path, "count-objects", "-v")
    before = count()
    gitutil.update_ref(repo.path, ns_prefix("z6MkFake") + "refs/heads/main", head)
    assert count() == before

    # Staging refs exist locally but are never advertised to peers.
    gitutil.update_ref(repo.path, staging_prefix(a) + "refs/heads/main", head)
    cfg = alice.config()
    d = start_daemon(alice.storage_dir, cfg.host, cfg.git_port)
    try:
        listed = gitutil.git(None, "ls-remote", f"git://{cfg.host}:{cfg.git_port}/{rid[4:]}")
    finally:
        d.terminate(); d.wait()
    assert "gw-staging" not in listed and ns_prefix(a) in listed


def gw(home, *args, cwd=None):
    proc = subprocess.run([sys.executable, "-m", "gitweave.cli", "--home", str(home), *args],
                          capture_output=True, text=True, cwd=cwd)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


def test_cli_init_clone_push_status(tmp_path, make_workdir):
    a_home, b_home = tmp_path / "a", tmp_path / "b"
    gw(a_home, "id", "init", "--alias", "alice",
       "--gossip-port", str(free_port()), "--git-port", str(free_port()))
    gw(b_home, "id", "init", "--alias", "bob",
       "--gossip-port", str(free_port()), "--git-port", str(free_port()))
    a_info = json.loads(gw(a_home, "id", "show"))
    gw(b_home, "seed", "add", a_info["seed_entry"])

    wd = make_workdir("alice")
    commit(wd, "a.txt", "1")
    rid = gw(a_home, "repo", "init", str(wd), "--name", "proj").strip()
    assert rid.startswith("rad:z")

    # Serve alice (no full node needed for a one-shot clone).
    d = start_daemon(a_home / "storage", "127.0.0.1", a_info["git_port"])
    try:
        out = gw(b_home, "repo", "clone", rid, str(tmp_path / "bobwork"))
        assert "cloned" in out
        status = json.loads(gw(b_home, "status", rid, "--json"))
    finally:
        d.terminate(); d.wait()
    assert status["canonical"] == gitutil.rev_parse(wd, "HEAD")
    assert [n["verified"] for n in status["namespaces"]] == [True]
    assert (tmp_path / "bobwork" / "a.txt").read_text() == "1"


def test_web_api(make_profile, make_workdir):
    """R-UI-1/2/5: JSON API over a real HTTP server."""
    import threading
    import urllib.request

    from gitweave.web.server import make_server

    alice = make_profile("alice")
    wd = make_workdir("alice")
    commit(wd, "a.txt", "1")
    rid = init_repo(alice, wd, "proj")
    srv = make_server(alice, "127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    get = lambda path: json.loads(urllib.request.urlopen(base + path).read())

    def post(path, body, ctype="application/json"):
        req = urllib.request.Request(base + path, json.dumps(body).encode(),
                                     {"Content-Type": ctype}, method="POST")
        try:
            return urllib.request.urlopen(req).status
        except urllib.error.HTTPError as e:
            return e.code
    try:
        node = get("/api/node")
        assert node["did"] == alice.identity().did and node["running"] is False
        repos = get("/api/repos")
        assert repos[0]["rid"] == rid and repos[0]["canonical"]
        graph = get(f"/api/graph?rid={rid}")
        assert graph["commits"][0]["oid"] == graph["canonical"]
        assert b"gitweave" in urllib.request.urlopen(base + "/").read()
        # Actions: JSON only, RID validated.
        assert post("/api/unfollow", {"rid": rid}, "text/plain") == 415
        assert post("/api/follow", {"rid": "not-a-rid"}) == 400
        assert post("/api/unfollow", {"rid": rid}) == 200
        assert rid not in get("/api/node")["following"]
        # No path traversal out of static/.
        try:
            urllib.request.urlopen(base + "/../server.py")
            assert False
        except urllib.error.HTTPError as e:
            assert e.code == 404
    finally:
        srv.shutdown()

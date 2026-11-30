"""gw lab: the sandbox drives real peers through the HTTP API (R-UI-1, R-UI-5)."""

import json
import threading
import time
import urllib.request

import pytest

from gitweave.web.lab import make_lab_server


def _wait(pred, timeout=30.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.2)
    return False


@pytest.fixture
def lab(tmp_path):
    srv, lab = make_lab_server(tmp_path / "lab", "127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"

    def call(path, body=None):
        req = urllib.request.Request(base + path)
        if body is not None:
            req = urllib.request.Request(base + path, data=json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    call.port = srv.server_address[1]
    yield call
    lab.shutdown()
    srv.shutdown()


def test_lab_create_clone_diverge_merge(lab):
    assert lab("/api/peer/add", {})[0] == 200
    assert lab("/api/peer/add", {})[0] == 200
    st, r = lab("/api/repo/create", {"peer": 0, "delegates": [0, 1], "threshold": 1})
    assert st == 200 and r["rid"].startswith("rad:")
    st, r = lab("/api/clone", {"peer": 1})
    assert st == 200, r

    # Both delegates commit while offline, come back, and diverge.
    for i in (0, 1):
        lab("/api/peer/stop", {"peer": i})
        st, r = lab("/api/commit", {"peer": i, "file": f"f{i}.txt", "text": "x"})
        assert st == 200, r
        assert lab("/api/push", {"peer": i})[0] == 200
    for i in (0, 1):
        lab("/api/peer/start", {"peer": i})
    state = lambda: lab("/api/state")[1]
    assert _wait(lambda: all(p["repo"] and p["repo"]["diverged"] for p in state()["peers"]), 45)

    # Clean merge on peer 0, publish, peer 1 fast-forwards: one canonical head again.
    st, r = lab("/api/merge", {"peer": 0, "from": 1})
    assert st == 200 and r["conflict"] is False
    lab("/api/push", {"peer": 0})
    head0 = state()["peers"][0]["wc"]["head"]
    nid0 = state()["peers"][0]["nid"]
    assert _wait(lambda: any(n["nid"] == nid0 and n["head"] == head0
                             for n in state()["peers"][1]["repo"]["namespaces"]), 30)
    assert lab("/api/merge", {"peer": 1, "from": 0})[0] == 200
    lab("/api/push", {"peer": 1})
    assert _wait(lambda: all(not p["repo"]["diverged"] and p["repo"]["canonical"] == head0
                             for p in state()["peers"]), 45)


def test_lab_rejects_bad_input(lab):
    lab("/api/peer/add", {"start": False})
    assert lab("/api/commit", {"peer": 0})[0] == 400                     # no working copy
    assert lab("/api/peer/start", {"peer": 7})[0] == 400                 # no such peer
    assert lab("/api/job/start", {"exp": "exp6"})[0] == 400              # needs SLURM
    assert lab("/api/job/start", {"exp": "exp8", "args": {"refs": "x"}})[0] == 400


def test_lab_runs_an_experiment(lab):
    st, r = lab("/api/job/start", {"exp": "exp8", "args": {"seeds": "0", "refs": "1 5"}})
    assert st == 200
    job = lambda: lab(f"/api/job?id={r['id']}")[1]
    assert _wait(lambda: job()["status"] != "running", 120)
    j = job()
    assert j["status"] == "done", j["lines"][-10:]
    assert j["rows"] == 2 and len(j["summary"]) == 2   # n_refs counts rad/ refs too
    assert not j["csv"].startswith("results/")      # never the committed results/


def test_second_lab_does_not_wipe_running_sandbox(tmp_path):
    """A second `gw lab` on a busy port or a busy sandbox must fail without deleting peers."""
    from gitweave.web.lab import LabError
    base = tmp_path / "lab"
    srv, lab = make_lab_server(base, "127.0.0.1", 0)
    try:
        pr = lab.add_peer(start=False)
        key = pr.profile.home / "keys"
        port = srv.server_address[1]
        with pytest.raises(OSError):                 # same port
            make_lab_server(tmp_path / "other", "127.0.0.1", port)
        with pytest.raises(LabError):                # same sandbox, free port
            make_lab_server(base, "127.0.0.1", 0)
        assert key.exists(), "the running lab's peer was deleted"
    finally:
        lab.shutdown()
        srv.server_close()


def test_lab_run_gets_its_own_csv_and_plot(lab):
    """Each UI run writes a fresh CSV (never appends to an older run's) and is plotted
    with experiments/plot.py; the reported figures are the default otherwise."""
    pytest.importorskip("matplotlib")
    pytest.importorskip("pandas")
    ids = []
    for _ in range(2):
        st, r = lab("/api/job/start", {"exp": "exp8", "args": {"seeds": "0", "refs": "1"}})
        assert st == 200
        ids.append(r["id"])
        done = lambda: (lambda j: j["status"] != "running" and not j["rendering"]
                        and j["plotted_rows"] >= j["rows"])(lab(f"/api/job?id={r['id']}")[1])
        assert _wait(done, 120)
    a, b = (lab(f"/api/job?id={i}")[1] for i in ids)
    assert a["csv"] != b["csv"] and a["rows"] == b["rows"] == 1     # no rows carried over
    assert b["plots"] and not b["plot_error"]
    url = b["plots"][0]
    req = urllib.request.urlopen("http://127.0.0.1:%s%s" % (lab.port, url), timeout=10)
    assert req.status == 200 and req.headers["Content-Type"] == "image/png"
    assert lab("/api/experiments")[1][[e["id"] for e in lab("/api/experiments")[1]].index("exp8")]["last_job"] == ids[1]


def test_experiment_without_plot_is_not_left_drawing(lab):
    """The resources run has no figure: it must report nothing to draw, and count as
    fully drawn once done, so the page neither says "drawing..." nor keeps polling."""
    exps = {e["id"]: e for e in lab("/api/experiments")[1]}
    assert exps["resources"]["plottable"] is False and exps["exp8"]["plottable"] is True
    st, r = lab("/api/job/start", {"exp": "resources", "args": {"seeds": "0", "window": "0.5"}})
    assert st == 200
    job = lambda: lab(f"/api/job?id={r['id']}")[1]
    assert _wait(lambda: job()["status"] != "running", 60)
    j = job()
    assert j["status"] == "done" and j["rows"] == 1
    assert j["plottable"] is False and j["plots"] == [] and j["plotted_rows"] == j["rows"]

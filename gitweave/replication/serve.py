"""Run git daemon / upload-pack for this peer (R-REP-1).

Every repo in storage is served read-only at git://<host>:<port>/<z...>.
There is no receive-pack: peers only ever fetch from each other (R-REP-4).
Staging refs are hidden by uploadpack.hideRefs (set in gitutil.init_bare).
"""

import os
import subprocess
import time
import socket
from pathlib import Path


def start_daemon(storage_dir: Path, host: str, port: int, log=None) -> subprocess.Popen:
    env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    proc = subprocess.Popen(
        ["git", "daemon", "--reuseaddr", "--export-all", "--informative-errors",
         f"--base-path={storage_dir}", f"--listen={host}", f"--port={port}",
         str(storage_dir)],
        env=env, stdout=log or subprocess.DEVNULL, stderr=log or subprocess.DEVNULL)
    wait_for_port(host, port, proc)
    return proc


def wait_for_port(host: str, port: int, proc=None, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc is not None and proc.poll() is not None:
            raise RuntimeError(f"git daemon exited with {proc.returncode} (port {port} in use?)")
        try:
            socket.create_connection((host, port), timeout=0.2).close()
            return
        except OSError:
            time.sleep(0.05)
    raise TimeoutError(f"nothing listening on {host}:{port}")

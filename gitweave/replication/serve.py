"""Run git daemon / upload-pack for this peer (R-REP-1).

Every repo in storage is served read-only at git://<host>:<port>/<z...>.
There is no receive-pack: peers only ever fetch from each other (R-REP-4).
Staging refs are hidden by uploadpack.hideRefs (set in gitutil.init_bare).
"""

import os
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path


def _has_git_daemon() -> bool:
    try:
        ep = subprocess.check_output(["git", "--exec-path"], text=True).strip()
        if (Path(ep) / "git-daemon").is_file():
            return True
    except (OSError, subprocess.SubprocessError):
        pass
    return shutil.which("git-daemon") is not None


class _GitDaemon:
    """Minimal read-only git:// server wrapping `git upload-pack` when git-daemon is absent."""

    def __init__(self, storage_dir: Path, host: str, port: int, log=None):
        self.storage_dir = Path(storage_dir).resolve()
        self.log = log
        self._stop = threading.Event()
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind((host, port))
        self._sock.listen(128)
        self._sock.settimeout(0.5)
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self):
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, conn: socket.socket):
        try:
            conn.settimeout(30.0)
            hdr = self._recv_exact(conn, 4)
            if not hdr:
                return
            length = int(hdr, 16)
            if length <= 4 or length > 65536:
                return
            payload = self._recv_exact(conn, length - 4)
            if not payload:
                return
            parts = payload.split(b"\x00")
            cmd_line = parts[0].decode("utf-8", errors="replace")
            if not cmd_line.startswith("git-upload-pack "):
                return
            rel = cmd_line[len("git-upload-pack "):].lstrip("/")
            repo_path = (self.storage_dir / rel).resolve()
            if not repo_path.is_dir() or self.storage_dir not in repo_path.parents:
                return

            # Extra parameters follow the empty string after host=...
            extra = []
            if b"" in parts[1:]:
                idx = parts.index(b"", 1)
                extra = [p.decode("utf-8", errors="replace") for p in parts[idx + 1:] if p]

            env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
            if extra:
                env["GIT_PROTOCOL"] = ":".join(extra)

            proc = subprocess.Popen(
                ["git", "upload-pack", "--strict", "--timeout=0", str(repo_path)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=self.log or subprocess.DEVNULL, env=env)

            def sock_to_proc():
                try:
                    while True:
                        data = conn.recv(65536)
                        if not data:
                            break
                        proc.stdin.write(data)
                        proc.stdin.flush()
                except OSError:
                    pass
                finally:
                    try:
                        proc.stdin.close()
                    except OSError:
                        pass

            t = threading.Thread(target=sock_to_proc, daemon=True)
            t.start()
            stdout_fd = proc.stdout.fileno()
            try:
                while True:
                    data = os.read(stdout_fd, 65536)
                    if not data:
                        break
                    conn.sendall(data)
            except OSError:
                pass
            finally:
                try:
                    conn.shutdown(socket.SHUT_WR)
                except OSError:
                    pass
                proc.wait()
                t.join(timeout=1.0)
        except Exception:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    @staticmethod
    def _recv_exact(conn: socket.socket, n: int) -> bytes | None:
        buf = bytearray()
        while len(buf) < n:
            chunk = conn.recv(n - len(buf))
            if not chunk:
                return None
            buf.extend(chunk)
        return bytes(buf)

    def terminate(self):
        self._stop.set()
        try:
            self._sock.close()
        except OSError:
            pass

    def wait(self, timeout: float | None = 5.0):
        self._thread.join(timeout=timeout)


def start_daemon(storage_dir: Path, host: str, port: int, log=None):
    if not _has_git_daemon():
        return _GitDaemon(storage_dir, host, port, log=log)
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

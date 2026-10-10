"""Byte-counting TCP proxy in front of git daemon (R-MET-1).

The proxy runs on the fetching side: `git fetch git://127.0.0.1:<proxy>/...`
goes through it to the remote daemon, so the counters hold exactly the bytes
that crossed the socket for that peer (negotiation + pack, both directions).
"""

import socket
import threading


class CountingProxy:
    def __init__(self, target_host: str, target_port: int):
        self.target = (target_host, target_port)
        self.bytes_in = 0      # remote -> us
        self.bytes_out = 0     # us -> remote
        self._lock = threading.Lock()
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(16)
        self.port = self._sock.getsockname()[1]
        self._closed = False
        threading.Thread(target=self._accept_loop, daemon=True).start()

    def snapshot(self) -> tuple[int, int]:
        with self._lock:
            return self.bytes_in, self.bytes_out

    def close(self):
        self._closed = True
        try:
            self._sock.close()
        except OSError:
            pass

    def _accept_loop(self):
        while not self._closed:
            try:
                client, _ = self._sock.accept()
            except OSError:
                return
            try:
                upstream = socket.create_connection(self.target, timeout=10)
                upstream.settimeout(None)
            except OSError:
                client.close()
                continue
            threading.Thread(target=self._pipe, args=(client, upstream, "out"), daemon=True).start()
            threading.Thread(target=self._pipe, args=(upstream, client, "in"), daemon=True).start()

    def _pipe(self, src, dst, direction):
        try:
            while True:
                data = src.recv(65536)
                if not data:
                    break
                with self._lock:
                    if direction == "in":
                        self.bytes_in += len(data)
                    else:
                        self.bytes_out += len(data)
                dst.sendall(data)
        except OSError:
            pass
        finally:
            # Half-close so the other direction can finish draining.
            for s, how in ((dst, socket.SHUT_WR), (src, socket.SHUT_RD)):
                try:
                    s.shutdown(how)
                except OSError:
                    pass

"""Gossip node: receive, dedupe, forward announcements (R-GOS-2, R-GOS-4).

One node = one asyncio process that
  - serves its storage with `git daemon` (read-only),
  - listens for gossip on a TCP port (length-prefixed JSON, see messages.py),
  - listens for local commands on a unix socket (<profile>/node.sock),
  - runs anti-entropy every `antientropy_interval` seconds.

Propagation of repo updates is Radicle-style store-and-forward: a node that
receives a refs announcement fetches from the announcer, and once it holds
the new data it announces *its own* refs to `fanout` peers that follow the
repo. So every hop is a peer that can actually serve the objects. Node and
inventory announcements are relayed as-is (they are signed by the origin).

Connections are short-lived: open, send frame(s), close. Each message is
counted in gossip_bytes_in/out, separately from Git bytes (R-GOS-5).
"""

import asyncio
import json
import random
import signal
from pathlib import Path

from ..config import Profile
from ..metrics.timing import log_event
from ..policy import Policy
from ..replication.fetch import Fetcher, sync_with_peer
from ..replication.serve import start_daemon
from ..storage import Storage
from . import antientropy, messages
from .peers import PeerTable

MAX_EXCHANGE = 16     # node announcements handed to a newly met peer


class Node:
    def __init__(self, profile: Profile):
        self.profile = profile
        self.cfg = profile.config()
        self.ident = profile.identity()
        self.storage = Storage(profile.storage_dir)
        self.peers = PeerTable(self.ident.nid, self.cfg.max_peers)
        for s in self.cfg.seeds:
            self.peers.add_seed(s)
        self.peers.load(profile.peers_path, messages.check)
        self.clock = messages.Clock()
        self.rng = random.Random(self.cfg.seed_rng)
        self.fetcher = Fetcher()
        self.repo_locks: dict[str, asyncio.Lock] = {}
        self.latest: dict[tuple[str, str], int] = {}   # (type/nid/rid) -> newest timestamp seen
        self.gossip_bytes_in = 0
        self.gossip_bytes_out = 0
        self._daemon = None
        self._servers = []
        self._tasks: set[asyncio.Task] = set()
        self._stop = asyncio.Event()

    # ---------- lifecycle ----------

    def policy(self) -> Policy:
        # Re-read every time: `gw follow` edits the file while the node runs.
        return Policy(self.profile.policy_path)

    async def run(self):
        self.profile.storage_dir.mkdir(parents=True, exist_ok=True)
        self._daemon = start_daemon(self.profile.storage_dir, self.cfg.host, self.cfg.git_port)
        self._servers.append(await asyncio.start_server(
            self._on_gossip_conn, self.cfg.host, self.cfg.gossip_port))
        sock = self.profile.ctl_socket
        sock.unlink(missing_ok=True)
        self._servers.append(await asyncio.start_unix_server(self._on_ctl_conn, str(sock)))
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, self._stop.set)
            except (NotImplementedError, RuntimeError):
                pass
        log_event(self.profile.events_path, "node_start", nid=self.ident.nid,
                  gossip_port=self.cfg.gossip_port, git_port=self.cfg.git_port)

        await self.bootstrap()
        self._spawn(self._antientropy_loop())
        await self._stop.wait()
        await self.shutdown()

    async def shutdown(self):
        for s in self._servers:
            s.close()
        for t in list(self._tasks):
            t.cancel()
        if self._daemon:
            self._daemon.terminate()
            self._daemon.wait()
        self.fetcher.close()
        self.profile.ctl_socket.unlink(missing_ok=True)
        log_event(self.profile.events_path, "node_stop", nid=self.ident.nid,
                  gossip_bytes_in=self.gossip_bytes_in, gossip_bytes_out=self.gossip_bytes_out)

    def _spawn(self, coro):
        t = asyncio.create_task(coro)
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)

    # ---------- outgoing ----------

    def node_announcement(self) -> dict:
        return messages.make(self.ident, self.clock, "node", {
            "alias": self.cfg.alias,
            "addresses": [{"host": self.cfg.host, "gossip_port": self.cfg.gossip_port,
                           "git_port": self.cfg.git_port}]})

    def inventory_announcement(self) -> dict:
        return messages.make(self.ident, self.clock, "inventory",
                             {"rids": sorted(self.policy().follow)})

    def refs_announcement(self, rid: str) -> dict:
        refs = self.storage.repo(rid).sigrefs_digest() if self.storage.exists(rid) else {}
        return messages.make(self.ident, self.clock, "refs", {"rid": rid, "refs": refs})

    async def send(self, peer, msgs: list[dict], expect_reply=False) -> list[dict]:
        """Open a connection, send frames, optionally read frames back until EOF."""
        replies = []
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(peer.host, peer.gossip_port), timeout=3)
        except (OSError, asyncio.TimeoutError):
            return replies
        try:
            for m in msgs:
                data = messages.encode(m)
                writer.write(data)
                self.gossip_bytes_out += len(data)
                log_event(self.profile.events_path, "gossip_out", type=m["type"],
                          to=peer.nid, bytes=len(data), origin=m["nid"])
            await writer.drain()
            if expect_reply:
                writer.write_eof()
                while (frame := await asyncio.wait_for(messages.read_frame(reader), 10)):
                    msg, n = frame
                    self.gossip_bytes_in += n
                    log_event(self.profile.events_path, "gossip_in", type=msg.get("type"),
                              origin=msg.get("nid"), bytes=n)
                    replies.append(msg)
        except (OSError, asyncio.TimeoutError, messages.MessageError):
            pass
        finally:
            writer.close()
        return replies

    def fanout(self, candidates, exclude=()) -> list:
        pool = [p for p in candidates if p.nid not in exclude]
        self.rng.shuffle(pool)
        return pool[:self.cfg.fanout]

    async def announce_refs(self, rid: str, exclude=()):
        msg = self.refs_announcement(rid)
        targets = self.fanout(self.peers.following(rid), exclude)
        log_event(self.profile.events_path, "announce", rid=rid, refs=msg["body"]["refs"],
                  targets=[p.nid for p in targets])
        await asyncio.gather(*(self.send(p, [msg]) for p in targets))

    async def bootstrap(self):
        """Introduce ourselves to seeds and every peer in the saved address book,
        then announce what we hold."""
        intro = [self.node_announcement(), self.inventory_announcement()]
        await asyncio.gather(*(self._exchange_intro(p, intro) for p in self.peers.all()))
        for rid in self.policy().follow:
            if self.storage.exists(rid):
                await self.announce_refs(rid)

    async def _exchange_intro(self, peer, intro):
        for msg in await self.send(peer, intro, expect_reply=True):
            await self.handle(msg, None)

    # ---------- incoming ----------

    async def _on_gossip_conn(self, reader, writer):
        try:
            while (frame := await messages.read_frame(reader)):
                msg, n = frame
                self.gossip_bytes_in += n
                for reply in await self.handle(msg, n):
                    data = messages.encode(reply)
                    writer.write(data)
                    self.gossip_bytes_out += len(data)
            await writer.drain()
        except (OSError, messages.MessageError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()

    def _is_new(self, msg, key_extra="") -> bool:
        key = (msg["type"], msg["nid"] + key_extra)
        if msg["timestamp"] <= self.latest.get(key, 0):
            return False
        self.latest[key] = msg["timestamp"]
        return True

    async def handle(self, msg: dict, wire_bytes: int | None) -> list[dict]:
        """Process one message; returns frames to send back on the same connection."""
        try:
            messages.check(msg)
        except messages.MessageError as e:
            log_event(self.profile.events_path, "gossip_reject", reason=str(e))
            return []
        if msg["nid"] == self.ident.nid:
            return []
        if wire_bytes is not None:
            log_event(self.profile.events_path, "gossip_in", type=msg["type"],
                      origin=msg["nid"], bytes=wire_bytes)
        self.peers.seen(msg["nid"])
        handler = getattr(self, f"_on_{msg['type']}")
        return await handler(msg)

    async def _on_node(self, msg) -> list[dict]:
        if not self._is_new(msg):
            return []
        body = msg["body"]
        addr = body["addresses"][0]
        known = self.peers.get(msg["nid"]) is not None
        peer = self.peers.upsert(msg["nid"], addr["host"], addr["gossip_port"],
                                 addr["git_port"], body.get("alias", ""))
        if peer is None:
            return []
        peer.node_msg = msg
        self.peers.save(self.profile.peers_path)
        if msg.get("relayed"):
            return []
        # Direct contact (first time, or a peer that restarted): answer with
        # who we are and what we follow. For a new peer, with peer exchange,
        # also hand over who else we know and relay its announcement on.
        replies = [self.node_announcement(), self.inventory_announcement()]
        if not known and self.cfg.peer_exchange:
            others = [p for p in self.peers.all() if p.nid != peer.nid and p.node_msg]
            for p in self.fanout(others)[:MAX_EXCHANGE]:
                replies.append(dict(p.node_msg, relayed=True))
                if p.inventory_msg:
                    replies.append(dict(p.inventory_msg, relayed=True))
            self._relay(msg, exclude={peer.nid})
        return replies

    async def _on_inventory(self, msg) -> list[dict]:
        if not self._is_new(msg):
            return []
        peer = self.peers.get(msg["nid"])
        if peer is not None:
            added = set(msg["body"]["rids"]) - peer.inventory
            peer.inventory = set(msg["body"]["rids"])
            peer.inventory_msg = msg
            self.peers.save(self.profile.peers_path)
            # A peer just started following repos we hold: tell it what we have.
            for rid in sorted(added):
                if self.storage.exists(rid) and self.policy().is_following(rid):
                    self._spawn(self.send(peer, [self.refs_announcement(rid)]))
        if self.cfg.peer_exchange:
            self._relay(msg, exclude={msg["nid"]})
        return []

    async def _on_refs(self, msg) -> list[dict]:
        rid = msg["body"]["rid"]
        if not self._is_new(msg, "/" + rid):
            return []
        if self.cfg.drop_rate and self.rng.random() < self.cfg.drop_rate:
            log_event(self.profile.events_path, "dropped", rid=rid, origin=msg["nid"])
            return []
        policy = self.policy()
        if not policy.is_following(rid):          # R-POL-1
            return []
        peer = self.peers.get(msg["nid"])
        if peer is None:
            return []          # don't know where to fetch from yet; anti-entropy will catch up
        want = antientropy.wanted(self.storage, policy, {rid: msg["body"]["refs"]},
                                  self.ident.nid).get(rid)
        if want:
            self._spawn(self.fetch_and_announce(peer, rid, want))
        return []

    async def _on_digest(self, msg) -> list[dict]:
        policy = self.policy()
        theirs = msg["body"]["digests"]
        peer = self.peers.get(msg["nid"])
        if peer is not None:
            for rid, want in antientropy.wanted(self.storage, policy, theirs,
                                                self.ident.nid).items():
                self._spawn(self.fetch_and_announce(peer, rid, want))
        if msg["body"].get("reply"):
            return [self.digest_message(reply=False)]
        return []

    def _relay(self, msg, exclude):
        targets = self.fanout(self.peers.all(), exclude | {msg["nid"]})
        # `relayed` is outside the signed fields; it only tells the receiver
        # not to answer with its own introduction.
        relayed = dict(msg, relayed=True)
        for p in targets:
            self._spawn(self.send(p, [relayed]))

    # ---------- fetching ----------

    async def fetch_and_announce(self, peer, rid: str, want: dict[str, str] | None):
        lock = self.repo_locks.setdefault(rid, asyncio.Lock())
        async with lock:
            try:
                res = await asyncio.to_thread(sync_with_peer, self.profile, self.fetcher, rid,
                                              peer.host, peer.git_port, want)
            except Exception as e:      # git errors, peer gone: log, anti-entropy retries
                log_event(self.profile.events_path, "fetch_error", rid=rid, peer=peer.nid,
                          error=str(e))
                return
        if res.accepted:
            await self.announce_refs(rid, exclude={peer.nid})

    def digest_message(self, reply: bool) -> dict:
        return messages.make(self.ident, self.clock, "digest", {
            "digests": antientropy.local_digest(self.storage, self.policy()),
            "reply": reply})

    async def antientropy_round(self, peer=None):
        policy = self.policy()
        if peer is None:
            pool = [p for p in self.peers.all() if p.inventory & set(policy.follow)] \
                or self.peers.all()
            if not pool:
                return
            peer = self.rng.choice(pool)
        for reply in await self.send(peer, [self.digest_message(reply=True)], expect_reply=True):
            await self.handle(reply, None)

    async def _antientropy_loop(self):
        while True:
            # Jitter so peers started together don't all fire at once.
            await asyncio.sleep(self.cfg.antientropy_interval * self.rng.uniform(0.75, 1.25))
            try:
                await self.antientropy_round()
            except Exception as e:
                log_event(self.profile.events_path, "antientropy_error", error=str(e))

    # ---------- local control ----------

    async def _on_ctl_conn(self, reader, writer):
        try:
            req = json.loads(await reader.readline())
            resp = await self.control(req)
        except Exception as e:
            resp = {"ok": False, "error": str(e)}
        writer.write((json.dumps(resp) + "\n").encode())
        await writer.drain()
        writer.close()

    async def control(self, req: dict) -> dict:
        cmd = req.get("cmd")
        if cmd == "announce":
            await self.announce_refs(req["rid"])
            return {"ok": True}
        if cmd == "inventory":
            msg = self.inventory_announcement()
            await asyncio.gather(*(self.send(p, [msg]) for p in self.peers.all()))
            return {"ok": True}
        if cmd == "sync":
            await asyncio.gather(*(self.antientropy_round(p) for p in self.peers.all()))
            return {"ok": True}
        if cmd == "status":
            return {"ok": True, "nid": self.ident.nid, "alias": self.cfg.alias,
                    "peers": [p.as_dict() for p in self.peers.all()],
                    "gossip_bytes_in": self.gossip_bytes_in,
                    "gossip_bytes_out": self.gossip_bytes_out}
        if cmd == "stop":
            self._stop.set()
            return {"ok": True}
        return {"ok": False, "error": f"unknown command {cmd}"}


def ctl(profile: Profile, req: dict, timeout=30.0) -> dict | None:
    """Send one command to a running node. Returns None if no node is running."""
    import socket
    path = profile.ctl_socket
    if not Path(path).exists():
        return None
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(str(path))
        s.sendall((json.dumps(req) + "\n").encode())
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
        return json.loads(buf)
    except (ConnectionRefusedError, FileNotFoundError):
        return None
    finally:
        s.close()


def run(profile: Profile):
    asyncio.run(Node(profile).run())

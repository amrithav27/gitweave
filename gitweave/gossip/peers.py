"""Seed list and peer table (R-DISC-1..2).

Seeds come from config and are never evicted. Other peers are learned from
node announcements (peer exchange). The table is bounded: when full, the
non-seed peer heard from least recently is dropped.

The table persists to <profile>/peers.json (the peers' own signed node and
inventory announcements), so a restarted node can reach every peer it knew,
not only its seeds. Radicle keeps a similar address book.
"""

import json
import time
from pathlib import Path
from dataclasses import dataclass, field

from ..config import Seed


@dataclass
class Peer:
    nid: str
    host: str
    gossip_port: int
    git_port: int
    alias: str = ""
    is_seed: bool = False
    last_seen: float = 0.0
    inventory: set[str] = field(default_factory=set)
    node_msg: dict | None = None        # last signed node announcement (for peer exchange)
    inventory_msg: dict | None = None

    def as_dict(self) -> dict:
        return {"nid": self.nid, "alias": self.alias, "host": self.host,
                "gossip_port": self.gossip_port, "git_port": self.git_port,
                "seed": self.is_seed, "last_seen": self.last_seen,
                "inventory": sorted(self.inventory)}


class PeerTable:
    def __init__(self, self_nid: str, max_peers: int = 64):
        self.self_nid = self_nid
        self.max_peers = max_peers
        self.peers: dict[str, Peer] = {}

    def add_seed(self, seed: Seed):
        self.peers[seed.nid] = Peer(seed.nid, seed.host, seed.gossip_port,
                                    seed.git_port, is_seed=True)

    def get(self, nid: str) -> Peer | None:
        return self.peers.get(nid)

    def upsert(self, nid: str, host: str, gossip_port: int, git_port: int,
               alias: str = "") -> Peer | None:
        if nid == self.self_nid:
            return None
        p = self.peers.get(nid)
        if p is None:
            self._make_room()
            p = self.peers[nid] = Peer(nid, host, gossip_port, git_port)
        p.host, p.gossip_port, p.git_port = host, gossip_port, git_port
        p.alias = alias or p.alias
        return p

    def seen(self, nid: str):
        if nid in self.peers:
            self.peers[nid].last_seen = time.time()

    def _make_room(self):
        if len(self.peers) < self.max_peers:
            return
        evictable = [p for p in self.peers.values() if not p.is_seed]
        if evictable:
            del self.peers[min(evictable, key=lambda p: p.last_seen).nid]

    def save(self, path: Path):
        data = [{"node": p.node_msg, "inventory": p.inventory_msg, "last_seen": p.last_seen}
                for p in self.peers.values() if p.node_msg]
        tmp = Path(path).with_suffix(".tmp")
        tmp.write_text(json.dumps(data))
        tmp.replace(path)

    def load(self, path: Path, check) -> int:
        """Restore peers from saved signed announcements; `check` verifies each one."""
        if not Path(path).exists():
            return 0
        n = 0
        for entry in json.loads(Path(path).read_text()):
            try:
                check(entry["node"])
                if entry["inventory"]:
                    check(entry["inventory"])
            except ValueError:
                continue
            body = entry["node"]["body"]
            addr = body["addresses"][0]
            p = self.upsert(entry["node"]["nid"], addr["host"], addr["gossip_port"],
                            addr["git_port"], body.get("alias", ""))
            if p is None:
                continue
            p.node_msg, p.inventory_msg = entry["node"], entry["inventory"]
            p.last_seen = entry.get("last_seen", 0.0)
            if p.inventory_msg:
                p.inventory = set(p.inventory_msg["body"]["rids"])
            n += 1
        return n

    def all(self) -> list[Peer]:
        return list(self.peers.values())

    def following(self, rid: str) -> list[Peer]:
        return [p for p in self.peers.values() if rid in p.inventory]

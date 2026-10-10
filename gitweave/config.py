"""Profile paths, seed list, ports, gossip/anti-entropy parameters.

A profile is one peer: its key, its storage, its config. Default location is
~/.gitweave/default; override with --home or GW_HOME so several peers can run
on one machine.
"""

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .identity import Identity


@dataclass
class Seed:
    nid: str
    host: str
    gossip_port: int
    git_port: int


@dataclass
class Config:
    alias: str = ""
    host: str = "127.0.0.1"         # address we listen on and advertise
    gossip_port: int = 8770
    git_port: int = 9418
    seeds: list[Seed] = field(default_factory=list)
    fanout: int = 3                  # peers each announcement is sent to
    antientropy_interval: float = 5.0
    peer_exchange: bool = True       # False = talk to seeds only (R-EXP-3 baseline)
    max_peers: int = 64
    drop_rate: float = 0.0           # fraction of incoming refs announcements dropped (R-EXP-4)
    seed_rng: int | None = None      # RNG seed for fanout choice and drops

    @classmethod
    def from_dict(cls, d: dict) -> "Config":
        d = dict(d)
        d["seeds"] = [Seed(**s) for s in d.get("seeds", [])]
        return cls(**d)

    def to_dict(self) -> dict:
        return asdict(self)


class Profile:
    def __init__(self, home: Path | str | None = None):
        home = home or os.environ.get("GW_HOME") or Path.home() / ".gitweave" / "default"
        self.home = Path(home).expanduser().resolve()

    keys_dir = property(lambda self: self.home / "keys")
    storage_dir = property(lambda self: self.home / "storage")
    config_path = property(lambda self: self.home / "config.json")
    policy_path = property(lambda self: self.home / "policy.json")
    events_path = property(lambda self: self.home / "events.jsonl")
    ctl_socket = property(lambda self: self.home / "node.sock")
    peers_path = property(lambda self: self.home / "peers.json")

    def exists(self) -> bool:
        return (self.keys_dir / "ed25519.pem").exists()

    def identity(self) -> Identity:
        return Identity.load(self.keys_dir)

    def config(self) -> Config:
        if self.config_path.exists():
            return Config.from_dict(json.loads(self.config_path.read_text()))
        return Config()

    def save_config(self, cfg: Config):
        self.home.mkdir(parents=True, exist_ok=True)
        tmp = self.config_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg.to_dict(), indent=2) + "\n")
        tmp.replace(self.config_path)

    def init(self, alias: str = "", **cfg_overrides) -> Identity:
        if self.exists():
            raise FileExistsError(f"profile already initialised: {self.home}")
        ident = Identity.generate()
        ident.save(self.keys_dir)
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        cfg = Config(alias=alias, **cfg_overrides)
        self.save_config(cfg)
        return ident

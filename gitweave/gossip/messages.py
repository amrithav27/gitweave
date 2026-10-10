"""Announcement schema, encoding, signatures (R-GOS-0, R-GOS-1).

Wire format: 4-byte big-endian length, then a UTF-8 JSON object:
    {"type", "nid", "timestamp", "body", "sig"}
`sig` is hex Ed25519 over the canonical JSON of the other four fields.

Gossip types (as in Radicle):
    node       {"alias", "addresses": [{"host", "gossip_port", "git_port"}]}
    inventory  {"rids": [...]}
    refs       {"rid", "refs": {nid: sigrefs_oid}}
Point-to-point anti-entropy (ours):
    digest     {"digests": {rid: {nid: sigrefs_oid}}, "reply": bool}
"""

import asyncio
import json
import struct
import time

from ..identity import Identity, verify

GOSSIP_TYPES = ("node", "inventory", "refs")
TYPES = GOSSIP_TYPES + ("digest",)
MAX_FRAME = 1 << 20


class MessageError(ValueError):
    pass


def _signing_bytes(msg: dict) -> bytes:
    core = {k: msg[k] for k in ("type", "nid", "timestamp", "body")}
    return json.dumps(core, sort_keys=True, separators=(",", ":")).encode()


class Clock:
    """Millisecond timestamps that strictly increase per node, so (nid, ts) is unique."""

    def __init__(self):
        self.last = 0

    def now(self) -> int:
        self.last = max(int(time.time() * 1000), self.last + 1)
        return self.last


def make(ident: Identity, clock: Clock, type_: str, body: dict) -> dict:
    if type_ not in TYPES:
        raise MessageError(f"unknown message type {type_}")
    msg = {"type": type_, "nid": ident.nid, "timestamp": clock.now(), "body": body}
    msg["sig"] = ident.sign(_signing_bytes(msg)).hex()
    return msg


def check(msg: dict):
    """Validate shape and signature. Raises MessageError."""
    try:
        if msg["type"] not in TYPES:
            raise MessageError(f"unknown type {msg['type']}")
        ok = verify(msg["nid"], _signing_bytes(msg), bytes.fromhex(msg["sig"]))
    except (KeyError, TypeError, ValueError) as e:
        raise MessageError(f"malformed message: {e}") from e
    if not ok:
        raise MessageError(f"bad signature from {msg.get('nid')}")


def encode(msg: dict) -> bytes:
    data = json.dumps(msg, separators=(",", ":")).encode()
    return struct.pack(">I", len(data)) + data


async def read_frame(reader: asyncio.StreamReader) -> tuple[dict, int] | None:
    """Returns (message, bytes on the wire) or None at EOF."""
    try:
        header = await reader.readexactly(4)
    except asyncio.IncompleteReadError:
        return None
    (n,) = struct.unpack(">I", header)
    if n > MAX_FRAME:
        raise MessageError(f"frame too large: {n}")
    data = await reader.readexactly(n)
    try:
        return json.loads(data), 4 + n
    except json.JSONDecodeError as e:
        raise MessageError(f"bad JSON: {e}") from e

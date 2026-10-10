"""Ed25519 keys, peer IDs, sign/verify (R-ID-1..3).

A Node ID is the public key itself, written as a did:key (same as Radicle):
    did:key:z<base58btc(0xed 0x01 || 32-byte public key)>
The `z...` part (without `did:key:`) is used wherever ':' is not allowed,
e.g. in Git ref names (refs/namespaces/z6Mk.../).
"""

import os
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey, Ed25519PublicKey)

B58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
ED25519_MULTICODEC = b"\xed\x01"


def b58encode(data: bytes) -> str:
    n = int.from_bytes(data, "big")
    out = ""
    while n:
        n, r = divmod(n, 58)
        out = B58_ALPHABET[r] + out
    # Each leading zero byte is written as '1'.
    pad = len(data) - len(data.lstrip(b"\0"))
    return "1" * pad + out


def b58decode(s: str) -> bytes:
    n = 0
    for ch in s:
        idx = B58_ALPHABET.find(ch)
        if idx < 0:
            raise ValueError(f"invalid base58 character {ch!r}")
        n = n * 58 + idx
    body = n.to_bytes((n.bit_length() + 7) // 8, "big") if n else b""
    pad = len(s) - len(s.lstrip("1"))
    return b"\0" * pad + body


def nid_from_public(pub: bytes) -> str:
    """Multibase ('z' = base58btc) form of the key, e.g. 'z6Mk...'."""
    return "z" + b58encode(ED25519_MULTICODEC + pub)


def public_from_nid(nid: str) -> bytes:
    nid = short(nid)
    if not nid.startswith("z"):
        raise ValueError(f"not a base58btc multibase id: {nid}")
    raw = b58decode(nid[1:])
    if raw[:2] != ED25519_MULTICODEC or len(raw) != 34:
        raise ValueError(f"not an Ed25519 key: {nid}")
    return raw[2:]


def did(nid: str) -> str:
    return nid if nid.startswith("did:key:") else "did:key:" + nid


def short(nid_or_did: str) -> str:
    return nid_or_did.removeprefix("did:key:")


def verify(nid: str, data: bytes, signature: bytes) -> bool:
    try:
        Ed25519PublicKey.from_public_bytes(public_from_nid(nid)).verify(signature, data)
        return True
    except (InvalidSignature, ValueError):
        return False


class Identity:
    def __init__(self, key: Ed25519PrivateKey):
        self._key = key
        pub = key.public_key().public_bytes(serialization.Encoding.Raw,
                                            serialization.PublicFormat.Raw)
        self.nid = nid_from_public(pub)    # 'z6Mk...'
        self.did = did(self.nid)           # 'did:key:z6Mk...'

    @classmethod
    def generate(cls) -> "Identity":
        return cls(Ed25519PrivateKey.generate())

    @classmethod
    def load(cls, keys_dir: Path) -> "Identity":
        pem = (keys_dir / "ed25519.pem").read_bytes()
        return cls(serialization.load_pem_private_key(pem, password=None))

    def save(self, keys_dir: Path):
        keys_dir.mkdir(parents=True, exist_ok=True)
        path = keys_dir / "ed25519.pem"
        pem = self._key.private_bytes(serialization.Encoding.PEM,
                                      serialization.PrivateFormat.PKCS8,
                                      serialization.NoEncryption())
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(pem)
        (keys_dir / "ed25519.pub").write_text(self.did + "\n")

    def sign(self, data: bytes) -> bytes:
        return self._key.sign(data)

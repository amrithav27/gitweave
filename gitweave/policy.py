"""Follow policy: which repos and peers to track (R-POL-1..2).

policy.json:
    {"follow": {"rad:z...": {"scope": "all" | "delegates", "nids": ["z6Mk...", ...]}}}
scope "all": accept every namespace. scope "delegates": only the repo's
delegates plus the explicitly listed nids.
"""

import json
from pathlib import Path

from .identity import short


class Policy:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.follow: dict[str, dict] = {}
        if self.path.exists():
            self.follow = json.loads(self.path.read_text()).get("follow", {})

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"follow": self.follow}, indent=2, sort_keys=True) + "\n")
        tmp.replace(self.path)

    def add(self, rid: str, scope: str = "all", nids=()):
        if scope not in ("all", "delegates"):
            raise ValueError(f"unknown scope {scope}")
        self.follow[rid] = {"scope": scope, "nids": sorted(short(n) for n in nids)}
        self.save()

    def remove(self, rid: str):
        self.follow.pop(rid, None)
        self.save()

    def is_following(self, rid: str) -> bool:
        return rid in self.follow

    def accepts(self, rid: str, nid: str, delegates: list[str] | None) -> bool:
        """Should we replicate namespace nid of rid? delegates=None means the
        identity doc is not known yet (first clone): accept so we can get it."""
        entry = self.follow.get(rid)
        if entry is None:
            return False
        if entry["scope"] == "all" or delegates is None:
            return True
        return short(nid) in delegates or short(nid) in entry["nids"]

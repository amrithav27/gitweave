"""Convergence and fetch timers, CSV logging (R-MET-2..3).

Each node appends one JSON object per event to <profile>/events.jsonl. Wall
clock (time.time) is used so events from several local processes can be
compared; across two hosts the clocks differ, so cross-host convergence must
be measured from one side only.
"""

import csv
import json
import threading
import time
from pathlib import Path

_lock = threading.Lock()


def log_event(path: Path, kind: str, **fields):
    rec = {"t": time.time(), "kind": kind, **fields}
    with _lock, open(path, "a") as f:
        f.write(json.dumps(rec, sort_keys=True) + "\n")


def read_events(path: Path) -> list[dict]:
    if not Path(path).exists():
        return []
    with open(path) as f:
        return [json.loads(line) for line in f if line.strip()]


def append_csv(path: Path, row: dict):
    """Append a row, writing the header if the file is new."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    with open(path, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(row))
        if new:
            w.writeheader()
        w.writerow(row)

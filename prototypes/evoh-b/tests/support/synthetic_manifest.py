"""A minimal frozen-manifest stand-in for tests that run learning arms on synthetic task ids.

Tier A1 makes learning arms refuse any task the frozen manifest (plus forced-DEV addenda) does not
list, so tests with synthetic ids must declare them. Every listed task is its own DEV group.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Iterable


def write_synthetic_manifest(path: Path, dev_task_ids: Iterable[str], *, holdout: Iterable[str] = (), vault: Iterable[str] = ()) -> Path:
    rows = []
    for split, ids in (("DEV", dev_task_ids), ("HOLDOUT", holdout), ("VAULT", vault)):
        for tid in ids:
            rows.append({
                "group_id": f"grp-{hashlib.sha256(tid.encode()).hexdigest()[:12]}",
                "source": "synthetic",
                "band": "band",
                "task_ids": [tid],
                "representative_time": "2026-01-01T00:00:00Z",
                "split": split,
                "reason": "synthetic test manifest",
            })
    body = {
        "protocol_id": "synthetic-test-manifest",
        "secret_sha256": "0" * 64,
        "custody_mode": "test",
        "rules": {},
        "counts": {},
        "assignments": rows,
        "excluded": [],
    }
    body["manifest_sha256"] = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(body, indent=1) + "\n", encoding="utf-8")
    return path

"""Crash-consistent daily session records: a snapshot plus an append-only delta journal.

The sidecar appends one small, already redacted delta per change and compacts the journal into the
snapshot in the background (and at capture, unload and shutdown). Readers in any process see the
same record: `load` returns the snapshot with the journal entries after it applied.

Files, side by side in `sessions/` (none matches `sessions/*.json` except the snapshot itself):

    <safe>.json            snapshot; `journal_seq` is the last journal entry it includes
    <safe>.journal.jsonl   {"seq": n, "at": t, "ops": [...]} per change; after a compaction the file
                           starts with a base marker {"seq": n, "base": true}
    <safe>.journal.lock    flock: appends and compactions exclude each other; readers take no lock

Ops are `["set", path, value]` (path `[]` replaces the whole record) and `["append", path, items]`
(extends a list). A reader that races a compaction sees a base marker or a sequence gap and retries.
Single writer per session: the sidecar process that has the session open.
"""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence

SEQ_KEY = "journal_seq"
_READ_RETRIES = 5


def journal_path(snapshot: Path) -> Path:
    return snapshot.with_name(snapshot.stem + ".journal.jsonl")


def _lock_path(snapshot: Path) -> Path:
    return snapshot.with_name(snapshot.stem + ".journal.lock")


@contextmanager
def _locked(snapshot: Path) -> Iterator[None]:
    snapshot.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(_lock_path(snapshot), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _write_atomic(path: Path, data: bytes) -> None:
    from .daily import _write_private

    _write_private(path, data)


def _read_entries(path: Path) -> list[dict[str, Any]]:
    """Journal lines in order; a torn last line (a writer stopped mid-append) ends the read."""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return []
    out: list[dict[str, Any]] = []
    for line in raw.split(b"\n"):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            break
        if not isinstance(row, dict) or not isinstance(row.get("seq"), int):
            break
        out.append(row)
    return out


def _read_snapshot(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    return value if isinstance(value, dict) else {}


def apply_ops(record: dict[str, Any], ops: Sequence[Sequence[Any]]) -> dict[str, Any]:
    """Apply journal ops in order (in place where possible); returns the new record."""
    for op in ops:
        kind, path, value = op[0], list(op[1]), op[2]
        if not path:
            if kind != "set" or not isinstance(value, dict):
                raise ValueError("only a whole-record set may have an empty path")
            record = dict(value)
            continue
        parent: Any = record
        for key in path[:-1]:
            child = parent.get(key) if isinstance(parent, dict) else None
            if not isinstance(child, dict):
                child = {}
                parent[key] = child
            parent = child
        last = path[-1]
        if kind == "set":
            parent[last] = value
        elif kind == "append":
            current = parent.get(last)
            parent[last] = [*(current if isinstance(current, list) else []), *value]
        else:
            raise ValueError(f"unknown journal op {kind!r}")
    return record


def load(snapshot: Path) -> tuple[dict[str, Any], int]:
    """The current record and its journal sequence number (0 for a record without a journal)."""
    snapshot = Path(snapshot)
    jpath = journal_path(snapshot)
    record: dict[str, Any] = {}
    seq = 0
    for _ in range(_READ_RETRIES):
        record = _read_snapshot(snapshot)
        base = record.pop(SEQ_KEY, 0)
        base = base if isinstance(base, int) else 0
        entries = _read_entries(jpath)
        seq = base
        consistent = True
        for row in entries:
            if row.get("base"):
                if row["seq"] != base:
                    consistent = False  # compacted after the snapshot was read
                    break
                continue
            if row["seq"] <= seq:
                continue
            if row["seq"] != seq + 1:
                consistent = False
                break
            record = apply_ops(record, row.get("ops") or ())
            seq = row["seq"]
        if consistent:
            return record, seq
    return record, seq


def append(snapshot: Path, seq: int, ops: Sequence[Sequence[Any]], *, at: float) -> int:
    """Append one redacted delta; returns the bytes written."""
    line = (json.dumps({"seq": seq, "at": at, "ops": list(ops)}, sort_keys=True, separators=(",", ":"), allow_nan=False)
            + "\n").encode()
    with _locked(Path(snapshot)):
        fd = os.open(journal_path(Path(snapshot)), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.write(fd, line)
        finally:
            os.close(fd)
    return len(line)


def write_full(snapshot: Path, record: Mapping[str, Any], seq: int) -> None:
    """Replace the snapshot with an already redacted record that includes every change up to `seq`."""
    snapshot = Path(snapshot)
    with _locked(snapshot):
        _write_atomic(snapshot, (json.dumps({**record, SEQ_KEY: seq}, sort_keys=True, default=str) + "\n").encode())
        _write_atomic(journal_path(snapshot), (json.dumps({"seq": seq, "base": True}) + "\n").encode())


def compact(snapshot: Path) -> int:
    """Fold the journal into the snapshot (no re-redaction: both are redacted). Returns the folded seq."""
    snapshot = Path(snapshot)
    jpath = journal_path(snapshot)
    if not jpath.is_file():  # nothing journaled (and never recreate a deleted data directory)
        return 0
    with _locked(snapshot):
        entries = _read_entries(jpath)
        if not any(not row.get("base") for row in entries):
            return entries[-1]["seq"] if entries else 0
        record, seq = load(snapshot)
        _write_atomic(snapshot, (json.dumps({**record, SEQ_KEY: seq}, sort_keys=True, default=str) + "\n").encode())
        _write_atomic(jpath, (json.dumps({"seq": seq, "base": True}) + "\n").encode())
        return seq


def delta(old: Mapping[str, Any], new: Mapping[str, Any], *, containers: frozenset[tuple[str, ...]],
          path: tuple[str, ...] = ()) -> list[list[Any]]:
    """Ops that turn `old` into `new` (both JSON-normalized).

    Only dicts named in `containers` are diffed key by key; any other changed value is set whole, so
    a record is always redacted with its own fields beside it. A list that only grew gets an append.
    """
    if not path and not old:
        return [["set", [], dict(new)]] if new else []
    if path in containers and isinstance(old, Mapping) and isinstance(new, Mapping) and old.keys() <= new.keys():
        ops: list[list[Any]] = []
        for key, value in new.items():
            if key not in old:
                ops.append(["set", [*path, key], value])
            elif old[key] != value:
                ops.extend(delta(old[key], value, containers=containers, path=(*path, key)))
        return ops
    if isinstance(old, list) and isinstance(new, list) and len(new) > len(old) and new[:len(old)] == old:
        return [["append", list(path), new[len(old):]]]
    if old == new:
        return []
    return [["set", list(path), new]]

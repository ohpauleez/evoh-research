"""Crash-safe file primitives for the block stream (P20 under process crash and power loss).

Every durable state change in the stream goes through these helpers:

- `atomic_write_text` / `atomic_write_json`: write a sibling temp file, `fsync` it, `rename` it over the
  target, then `fsync` the directory, so after any crash the target holds either the old or the new
  bytes, and once the call returns the new bytes survive power loss.
- `fsync_tree`: flush every file and directory under a tree (used before publishing a state version).
- `copy_tree`: copy a directory without following symlinks.

`FaultPoint` is a test hook: when armed it raises after the n-th durable write, so tests can crash a
commit at every persistence boundary and check that resuming reaches the uninterrupted state.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
import threading
from typing import Any


class InjectedCrash(RuntimeError):
    """Raised by an armed `FaultPoint` (tests only)."""


@dataclass
class FaultPoint:
    """Counts durable operations; when `crash_at` is set, raises `InjectedCrash` at that operation."""

    crash_at: int | None = None
    count: int = 0

    def hit(self, label: str) -> None:
        with _FAULT_LOCK:
            self.count += 1
            n = self.count
        if self.crash_at is not None and n == self.crash_at:
            raise InjectedCrash(f"injected crash at durable operation {n} ({label})")


_FAULT_LOCK = threading.Lock()
FAULTS = FaultPoint()


def fsync_dir(path: Path) -> None:
    fd = os.open(str(path), os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _fsync_file(path: Path) -> None:
    fd = os.open(str(path), os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_write_text(path: Path, text: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}-{threading.get_ident()}")
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    FAULTS.hit(f"write {path.name}")
    os.replace(tmp, path)
    fsync_dir(path.parent)
    FAULTS.hit(f"publish {path.name}")


def atomic_write_json(path: Path, obj: Any) -> None:
    atomic_write_text(path, json.dumps(obj, indent=2, sort_keys=True, default=str) + "\n")


def fsync_tree(root: Path) -> None:
    """Flush every regular file and directory under `root` (not following symlinks)."""
    root = Path(root)
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        d = Path(dirpath)
        for name in filenames:
            p = d / name
            if not p.is_symlink() and p.is_file():
                _fsync_file(p)
        fsync_dir(d)


def copy_tree(src: Path, dst: Path) -> None:
    shutil.copytree(src, dst, symlinks=True)


def durable_rename(src: Path, dst: Path) -> None:
    """Atomically rename `src` to `dst` (same directory) and make the rename durable."""
    FAULTS.hit(f"rename {Path(src).name}")
    os.replace(src, dst)
    fsync_dir(Path(dst).parent)
    FAULTS.hit(f"renamed {Path(dst).name}")

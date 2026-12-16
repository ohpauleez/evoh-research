"""Fail-closed daily persistence and private, redacted exports.

Invariant: no caller-supplied string survives a failed redaction. A record that
fails as a whole is retried field by field (bounded depth): fields that redact
cleanly are kept, failing fields are dropped and counted, so one bad value does
not erase session overrides, subcall accounting or exposures. Exports never copy
opaque bytes, follow symlinks, or recreate a raw legacy config backup.
These are content filters, not a sandbox or a guarantee to detect every secret.
"""
from __future__ import annotations

import io
import json
import lzma
import os
from pathlib import Path
import re
import tarfile
from typing import Any, Mapping

from .redaction import record_sensitive_reason, redact_capture

DROP_SCHEMA = "evoh.redaction_drop/v1"
_PARTIAL_DEPTH = 6
_HEX64 = re.compile(r"^[0-9a-f]{64}$")


def _dropped() -> dict[str, Any]:
    # Do not keep arbitrary ids, types, schema values, keys, or exception messages:
    # each can itself contain a secret, and the detector is unavailable here.
    return {"schema": DROP_SCHEMA, "redaction_drop": True}


def _attempt(value: Any, sensitive: str | None) -> tuple[bool, Any]:
    try:
        outcome = redact_capture(value, sensitive=sensitive) if sensitive else redact_capture(value)
        if not outcome.ok:
            return False, None
        json.dumps(outcome.value, allow_nan=False)
        return True, outcome.value
    except Exception:
        return False, None


def _partial(value: Any, sensitive: str | None, depth: int, stack: frozenset[int]) -> tuple[bool, Any, int]:
    """(kept, redacted value, number of dropped fields) for a value whose redaction failed."""
    ok, safe = _attempt(value, sensitive)
    if ok:
        return True, safe, 0
    if depth >= _PARTIAL_DEPTH or not isinstance(value, (dict, list, tuple)) or id(value) in stack:
        return False, None, 1
    stack = stack | {id(value)}
    dropped = 0
    if isinstance(value, dict):
        try:
            reason = sensitive or record_sensitive_reason(value)
        except Exception:
            return False, None, 1
        out: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                dropped += 1
                continue
            ok, safe = _attempt({key: item}, reason)
            if ok and isinstance(safe, dict) and len(safe) == 1:
                safe_key, safe_item = next(iter(safe.items()))
                if safe_key not in out:
                    out[safe_key] = safe_item
                    continue
            key_ok, safe_key = _attempt(key, None)
            if not key_ok or not isinstance(safe_key, str) or safe_key in out:
                dropped += 1
                continue
            kept, safe_item, n = _partial(item, reason, depth + 1, stack)
            dropped += n
            if kept:
                out[safe_key] = safe_item
        return True, out, dropped
    items = []
    for item in value:
        kept, safe_item, n = _partial(item, sensitive, depth + 1, stack)
        dropped += n
        if kept:
            items.append(safe_item)
    return True, items, dropped


def redact_record(record: Mapping[str, Any]) -> dict[str, Any]:
    """The choke point for session, telemetry, event and other daily records.

    Returns JSON-shaped data. When the whole record cannot be redacted, fields are
    redacted one by one and the failing ones dropped; the result then carries
    `redaction_drop: true` and `redaction_dropped_fields`. Never falls back to
    ``str(record)`` or includes exception text, even if a detector itself raises.
    """
    try:
        value = dict(record)
    except Exception:
        return _dropped()
    ok, safe = _attempt(value, None)
    if ok and isinstance(safe, dict):
        # Validated at this boundary, rather than relying on default=str later.
        return safe
    try:
        kept, partial, dropped = _partial(value, None, 0, frozenset({id(record)}))
    except Exception:
        return _dropped()
    if not kept or not isinstance(partial, dict) or not partial:
        return _dropped()
    return {**partial, "redaction_drop": True, "redaction_dropped_fields": max(1, dropped)}


def _redact_json(value: Any) -> Any:
    safe = redact_record({"value": value})
    if "value" not in safe:
        return _dropped()
    out = safe["value"]
    if safe.get("redaction_drop") and isinstance(out, dict):
        out = {**out, "redaction_drop": True, "redaction_dropped_fields": safe.get("redaction_dropped_fields", 1)}
    return out


def _keep_split_digests(original: Any, safe: Any) -> Any:
    """`secret_sha256` is the digest of a random split secret, not a secret: keep it verifiable."""
    if isinstance(original, dict) and isinstance(safe, dict):
        digest = original.get("secret_sha256")
        if isinstance(digest, str) and _HEX64.match(digest) and "secret_sha256" in safe:
            safe = {**safe, "secret_sha256": digest}
    return safe


def redact_install_backup(record: Mapping[str, Any]) -> dict[str, Any]:
    """Keep only redacted ownership metadata; discard full-config legacy backups.

    ``reset`` should use this when retaining uninstall metadata, rather than
    restoring the legacy file bytes after deleting the data directory.
    """
    if record.get("schema") != "evoh.daily_install/v2":
        return {"schema": "evoh.daily_install/v2", "legacy_unowned": True,
                "created_files": {}, "created_dirs": [], "permission_additions": [], "plugin_added": False}
    return redact_record({k: record[k] for k in (
        "schema", "plugin_entry", "plugin_added", "created_files", "created_dirs", "exclude",
        "permission_additions", "policy_additions", "config_existed", "plugins_existed", "legacy_unowned",
        "repo_path", "ruleset", "warnings", "retained_exclude_only",
    ) if k in record})


def _export_content(path: Path) -> bytes:
    """Decode known record formats; unrecognized/broken content is dropped."""
    try:
        name = path.name.lower()
        raw = path.read_bytes()
        compressed = name.endswith(".xz")
        if compressed:
            raw = lzma.decompress(raw)
            name = name[:-3]
        text = raw.decode("utf-8")
        if path.name == "install_backup.json":
            # Only the ownership manifest is exportable; old backups held the
            # complete OpenCode configuration, including possible inline tokens.
            parsed = json.loads(text)
            if not isinstance(parsed, dict):
                result = _dropped()
            else:
                result = redact_install_backup(parsed)
            safe = json.dumps(result, sort_keys=True).encode() + b"\n"
        elif name.endswith(".jsonl"):
            rows = []
            for line in text.splitlines():
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                    rows.append(_keep_split_digests(row, _redact_json(row)))
                except (ValueError, RecursionError):
                    rows.append(_dropped())
            safe = b"".join(json.dumps(row, sort_keys=True).encode() + b"\n" for row in rows)
        elif name.endswith(".json"):
            parsed = json.loads(text)
            safe = json.dumps(_keep_split_digests(parsed, _redact_json(parsed)), sort_keys=True).encode() + b"\n"
        elif name.endswith((".txt", ".md", ".log", ".toml", ".yaml", ".yml")):
            value = redact_record({"text": text})
            safe = value["text"].encode() if "text" in value else json.dumps(_dropped()).encode()
        else:
            safe = json.dumps(_dropped()).encode() + b"\n"
        return lzma.compress(safe) if compressed else safe
    except Exception:
        # Deliberately no diagnostic string: parser errors can quote the input.
        return json.dumps(_dropped()).encode() + b"\n"


EXPORT_MANIFEST = "EXPORT_MANIFEST.json"


def secure_export(data_dir: Path, destination: Path, *, arcname: str | None = None,
                  report: dict[str, Any] | None = None) -> str:
    """Create a new mode-0600 tar.gz containing only redacted regular records.

    Existing destinations are refused (including symlinks). Files unsupported by
    the redactor are represented by a drop record, not silently copied raw. Files
    whose names fail redaction are skipped and listed (by redacted name) in the
    archive's `EXPORT_MANIFEST.json` and in `report`, when given.
    ``reset`` must call this successfully *before* deleting any source data.
    """
    root = Path(data_dir).resolve()
    target = Path(destination).absolute()
    if target.resolve().is_relative_to(root):
        raise ValueError("export destination must be outside the daily data directory")
    prefix = arcname or root.name
    if not prefix or Path(prefix).is_absolute() or any(p in (".", "..") for p in Path(prefix).parts):
        raise ValueError("invalid export archive prefix")
    if redact_record({"name": prefix}).get("name") != prefix:
        raise ValueError("export archive prefix failed redaction")
    target.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    skipped: list[str] = []
    exported = 0
    try:
        with os.fdopen(fd, "wb") as stream:
            with tarfile.open(fileobj=stream, mode="w:gz") as archive:
                def add(rel: str, content: bytes) -> None:
                    info = tarfile.TarInfo(f"{prefix}/{rel}")
                    info.mode = 0o600
                    info.size = len(content)
                    archive.addfile(info, io.BytesIO(content))

                for directory, dirs, files in os.walk(root, followlinks=False):
                    dirs[:] = sorted(d for d in dirs if not (Path(directory) / d).is_symlink())
                    for name in sorted(files):
                        path = Path(directory) / name
                        if path.is_symlink() or not path.is_file():
                            continue
                        rel = path.relative_to(root).as_posix()
                        # Filenames too can contain values. A failed name filter
                        # must not turn its original string into a tar header.
                        safe_name = redact_record({"name": rel}).get("name")
                        if not isinstance(safe_name, str) or safe_name != rel:
                            skipped.append(safe_name if isinstance(safe_name, str) else "<dropped:unredactable_name>")
                            continue
                        if rel == EXPORT_MANIFEST:
                            continue
                        add(rel, _export_content(path))
                        exported += 1
                summary = {"schema": "evoh.daily_export/v1", "exported_files": exported,
                           "skipped_unsafe_names": len(skipped), "skipped_names_redacted": sorted(skipped)[:200]}
                add(EXPORT_MANIFEST, json.dumps(summary, indent=1, sort_keys=True).encode() + b"\n")
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    if report is not None:
        report.update(summary)
    return str(target)

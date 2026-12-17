#!/usr/bin/env python3
"""Refresh current public-byte inventories, not historical experimental claims.

Only tracked work/docs evidence-manifest.json files are writable. A replacement
requires both an original-byte witness (private backup or HEAD) and a verified
normalization-report target, or a child manifest refreshed by this invocation.
Hash-named adapters require an explicit original-source-identifier convention;
actual store objects and already-invalid seals are never blindly resealed.
This operation neither signs evidence nor claims that an experiment was rerun.
"""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import subprocess


class EvidenceError(ValueError):
    pass


def sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def load_json(raw: bytes):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise EvidenceError("duplicate JSON key")
            result[key] = value
        return result
    return json.loads(raw, object_pairs_hook=unique)


def is_digest(value) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def safe_path(root: Path, name: str) -> Path:
    """Reject traversal, absolute paths and symlink aliases, including ancestors."""
    if not isinstance(name, str) or not name or "\\" in name or "\x00" in name:
        raise EvidenceError("unsafe path")
    parts = PurePosixPath(name)
    if parts.is_absolute() or ".." in parts.parts or ":" in name or "${" in name:
        raise EvidenceError("unsafe path")
    path = root.joinpath(*parts.parts)
    if not path.is_relative_to(root) or path.resolve() != path:
        raise EvidenceError("unsafe path or symlink")
    return path


def inventory(value):
    """Yield writable digest slots only for the two explicit inventory schemas."""
    if isinstance(value, dict) and all(is_digest(v) for v in value.values()):
        return [(name, value, name) for name in value]
    if isinstance(value, list) and all(
        isinstance(row, dict) and set(row) == {"path", "sha256"}
        and isinstance(row["path"], str) and is_digest(row["sha256"])
        for row in value
    ):
        return [(row["path"], row, "sha256") for row in value]
    raise EvidenceError("unsupported inventory schema; not traversing metadata")


def hash_named(name: str, original: str) -> bool:
    return original in re.findall(r"(?<![0-9a-f])[0-9a-f]{64}(?![0-9a-f])", Path(name).name)


def store_object(name: str) -> bool:
    parts = PurePosixPath(name).parts
    return any(parts[i:i + 2] in {("store", "blobs"), ("store", "records")}
               for i in range(len(parts) - 1))


def source_identifier(name: str, original: str) -> bool:
    parents = set(PurePosixPath(name).parts[:-1])
    return not store_object(name) and bool(parents & {"adapters", "adapter-source-history"}) and (
        re.fullmatch(original + r"-.+\.py", Path(name).name) is not None)


def tracked_files(root: Path) -> set[str]:
    raw = subprocess.check_output(["git", "ls-files", "-z"], cwd=root)
    return {name for name in raw.decode().split("\0") if name}


def refresh(root: Path, originals: Path, normalization_report: Path, *, apply=False,
            historical_manifests=(), original_source_identifiers=False):
    root, originals = root.resolve(), originals.resolve()
    if originals.is_relative_to(root):
        raise EvidenceError("original backups must be outside the repository")
    tracked = tracked_files(root)
    source = load_json(normalization_report.read_bytes())
    if source.get("applied") is not True:
        raise EvidenceError("normalization report is not an applied report")
    targets = {}
    for row in source["files"]:
        name = row["path"]
        safe_path(root, name)
        if name in targets or not all(is_digest(row[k]) for k in ("original_sha256", "public_sha256")):
            raise EvidenceError("duplicate or invalid normalization target")
        targets[name] = row

    # Dry runs use exactly the same dependency ordering and bytes as apply runs.
    virtual = {}
    original_cache = {}
    witnesses = {}
    issues, changes = [], []
    counts = Counter()

    def original_bytes(name):
        if name not in original_cache:
            backup = safe_path(originals, name)
            if backup.is_file():
                original_cache[name] = backup.read_bytes()
            else:
                proc = subprocess.run(["git", "show", "HEAD:" + name], cwd=root,
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                original_cache[name] = proc.stdout if proc.returncode == 0 else None
        return original_cache[name]

    def issue(reason, manifest=None, entry=None, target=None):
        counts[reason] += 1
        item = {"reason": reason}
        for key, value in (("manifest", manifest), ("entry", entry), ("target", target)):
            if value is not None:
                item[key] = value
        issues.append(item)

    source_names = []
    # Named adapter snapshots can retain historical source IDs, but true CAS
    # objects must have been moved to a verified current digest name instead.
    for name, row in targets.items():
        if row["original_sha256"] != row["public_sha256"] and hash_named(name, row["original_sha256"]):
            if original_source_identifiers and source_identifier(name, row["original_sha256"]):
                source_names.append(name)
                continue
            replacement = (Path(name).parent / row["public_sha256"]).as_posix()
            if store_object(name) and not safe_path(root, name).exists() and safe_path(root, replacement).is_file():
                original = original_bytes(name)
                if original is not None and sha256(original) == row["original_sha256"] and (
                    sha256(safe_path(root, replacement).read_bytes()) == row["public_sha256"]
                ):
                    counts["readdressed_object"] += 1
                    continue
            issue("content_addressed_source", target=name)

    manifests = sorted((name for name in tracked if Path(name).name == "evidence-manifest.json"
                        and name.split("/", 1)[0] in {"work", "docs"}),
                       key=lambda name: (-len(PurePosixPath(name).parts), name))
    if not set(historical_manifests).issubset(manifests):
        raise EvidenceError("historical exclusions must name tracked evidence manifests")
    for manifest in manifests:
        counts["manifests_scanned"] += 1
        if manifest in historical_manifests:
            issue("historical_manifest_preserved", manifest=manifest)
            continue
        try:
            path = safe_path(root, manifest)
            before = path.read_bytes()
            value = load_json(before)
            entries = inventory(value)
        except (EvidenceError, OSError, ValueError):
            issue("unsupported_manifest", manifest=manifest)
            continue
        replacements = []
        for entry, container, slot in entries:
            counts["entries_scanned"] += 1
            old = container[slot]
            candidates = []
            unsafe = False
            for name in dict.fromkeys((entry, (Path(manifest).parent / entry).as_posix())):
                try:
                    candidate = safe_path(root, name)
                except EvidenceError:
                    unsafe = True
                    continue
                if candidate.is_file():
                    candidates.append(name)
            if unsafe:
                issue("unsafe_entry", manifest, entry)
                continue
            if len(candidates) != 1:
                issue("ambiguous_entry" if candidates else "missing_entry", manifest, entry)
                continue
            name = candidates[0]
            current = virtual.get(name)
            if current is None:
                current = safe_path(root, name).read_bytes()
            public = sha256(current)
            if public == old:
                counts["already_current"] += 1
                continue
            if name not in tracked:
                issue("untracked_target", manifest, entry, name)
                continue
            original = original_bytes(name)
            if original is None or sha256(original) != old:
                issue("original_mismatch", manifest, entry, name)
                continue
            if hash_named(name, old) and not (original_source_identifiers and source_identifier(name, old)):
                issue("content_addressed_entry", manifest, entry, name)
                continue
            row = targets.get(name)
            if name not in virtual and (row is None or row["original_sha256"] != old
                                        or row["public_sha256"] != public):
                issue("unverified_transformation", manifest, entry, name)
                continue
            container[slot] = public
            replacements.append((old, public))
            if name not in virtual:
                witnesses[name] = public
        if not replacements:
            continue
        # A child refresh must not cause a parent to bless unrelated pre-existing
        # manifest edits. Its starting bytes also need an original/report witness.
        original = original_bytes(manifest)
        row = targets.get(manifest)
        if original != before and (row is None or original is None
                                   or row["original_sha256"] != sha256(original)
                                   or row["public_sha256"] != sha256(before)):
            issue("unverified_manifest_bytes", manifest=manifest)
            continue
        # Replace digest tokens only, preserving whitespace, ordering and other
        # observations. Confirm the result against the modified parsed inventory.
        # A digest can occur in multiple slots (or a hash-named key). Reconstruct
        # the selected value slots in inventory order instead of global replace.
        expected = iter(container[slot] for _, container, slot in entries)
        def replace(match):
            return match.group(1) + json.dumps(next(expected)).encode()
        key = rb'"(?:[^"\\]|\\.)*"' if isinstance(value, dict) else rb'"sha256"'
        after = re.sub(rb'(' + key + rb'\s*:\s*)"[0-9a-f]{64}"', replace, before)
        if load_json(after) != value:
            raise EvidenceError("digest-only rewrite mismatch: " + manifest)
        virtual[manifest] = after
        changes.append({"path": manifest, "entries_refreshed": len(replacements),
                        "before_sha256": sha256(before), "public_sha256": sha256(after)})
        counts["manifests_changed"] += 1
        counts["entries_refreshed"] += len(replacements)

    if apply:
        # Preflight before writing; public targets must not have changed either.
        for name, digest in witnesses.items():
            if sha256(safe_path(root, name).read_bytes()) != digest:
                raise EvidenceError("public target changed during refresh: " + name)
        for item in changes:
            name = item["path"]
            path = safe_path(root, name)
            if sha256(path.read_bytes()) != item["before_sha256"]:
                raise EvidenceError("manifest changed during refresh: " + name)
            backup = safe_path(originals, name)
            backup.parent.mkdir(parents=True, exist_ok=True)
            if not backup.exists():
                with backup.open("xb") as stream:
                    stream.write(path.read_bytes())
        for item in changes:
            name = item["path"]
            path = safe_path(root, name)
            path.write_bytes(virtual[name])
    return {"scope": "current public-byte inventories only; no experiment rerun or signature",
            "applied": apply, "counts": dict(sorted(counts.items())),
            "source_name_identity_convention": {
                "enabled": original_source_identifiers,
                "meaning": "adapter filenames retain ORIGINAL source-revision IDs, not public content addresses; inventory hashes describe current public bytes",
                "names": source_names},
            "changed_manifests": changes, "remaining_incompatibilities": issues}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--originals-dir", type=Path, required=True)
    parser.add_argument("--normalization-report", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True, help="private output outside repository")
    parser.add_argument("--historical-manifest", action="append", default=[],
                        help="repository-relative snapshot inventory to preserve in full")
    parser.add_argument("--original-source-identifiers", action="store_true",
                        help="retain original source IDs in named adapters; refresh their public-byte seals, never store objects")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if args.report.resolve().is_relative_to(args.root.resolve()):
        parser.error("report must be outside the repository")
    if args.report.exists():
        parser.error("report already exists; choose a fresh private output")
    report = refresh(args.root, args.originals_dir, args.normalization_report, apply=args.apply,
                     historical_manifests=args.historical_manifest,
                     original_source_identifiers=args.original_source_identifiers)
    with args.report.open("x") as stream:
        json.dump(report, stream, indent=2)
        stream.write("\n")
    print(json.dumps(report["counts"], sort_keys=True))


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Readdress an explicitly selected normalized snapshot store and replay index.

This changes current representation identities, not experimental outcomes or
historical measurements. Public mappings contain IDs only. Archives are outside
this operation's scope. Original objects are preserved privately before removal.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path, PurePosixPath
import subprocess

from refresh_public_evidence import EvidenceError, is_digest, load_json, safe_path, sha256, tracked_files


def tree_identity(files):
    return sha256(json.dumps(sorted(files.items(), key=lambda pair: PurePosixPath(pair[0]))).encode())


def snapshot_name(name):
    safe_path(Path("/snapshot"), name)
    if str(PurePosixPath(name)) != name or name == ".":
        raise EvidenceError("noncanonical snapshot path")


def object_graph(blobs, records, authorized):
    """Plan a verified DAG rewrite; only explicitly witnessed blob changes pass.

    Return old/new expanded trees as well as object mappings, so referring replay
    rows are updated by schema rather than by global digest replacement.
    """
    blob_ids = {}
    for key, raw in blobs.items():
        if not is_digest(key):
            raise EvidenceError("invalid blob ID")
        public = sha256(raw)
        if public != key:
            if authorized.get(key) != public:
                raise EvidenceError("unwitnessed changed blob: " + key)
            blob_ids[key] = public
    trees, rewritten, visiting = {}, {}, set()

    def expand(key):
        if key in trees:
            return trees[key]
        if key in visiting or key not in records:
            raise EvidenceError("snapshot base cycle or missing record")
        visiting.add(key)
        raw = records[key]
        if not is_digest(key) or sha256(raw) != key:
            raise EvidenceError("record content ID differs")
        record = load_json(raw)
        if set(record) != {"format", "base", "changed", "deleted", "tree_sha256"} or (
            record["format"] != "canonical-delta-v1" or not isinstance(record["changed"], dict)
            or not isinstance(record["deleted"], list)
        ):
            raise EvidenceError("unsupported snapshot record")
        base = record["base"]
        old, new = expand(base) if base is not None else ({}, {})
        old, new = dict(old), dict(new)
        for name in record["deleted"]:
            snapshot_name(name)
            if name not in old:
                raise EvidenceError("snapshot deletion absent from base")
            del old[name]
            del new[name]
        for name, blob in record["changed"].items():
            snapshot_name(name)
            if blob not in blobs:
                raise EvidenceError("missing snapshot blob")
            old[name], new[name] = blob, blob_ids.get(blob, blob)
        if tree_identity(old) != record["tree_sha256"]:
            raise EvidenceError("original snapshot tree identity differs")
        updated = {**record, "base": sha256(rewritten[base]) if base is not None else None,
                   "changed": {name: blob_ids.get(blob, blob) for name, blob in record["changed"].items()},
                   "tree_sha256": tree_identity(new)}
        rewritten[key] = json.dumps(updated, sort_keys=True).encode() if updated != record else raw
        trees[key] = (old, new)
        visiting.remove(key)
        return trees[key]

    for key in records:
        expand(key)
    record_ids = {key: sha256(raw) for key, raw in rewritten.items() if sha256(raw) != key}
    tree_ids = {tree_identity(old): tree_identity(new) for old, new in trees.values() if old != new}
    mapping = {"format": "public-snapshot-readdress-v1",
               "scope": "public representation IDs only; historical outcomes and measurements unchanged; no experimental rerun",
               "blobs": dict(sorted(blob_ids.items())), "records": dict(sorted(record_ids.items())),
               "trees": dict(sorted(tree_ids.items()))}
    return mapping, trees, rewritten


def source_inventory(folder):
    ignored = {"target", "__pycache__", ".git", "out"}
    files = {}
    for path in sorted(folder.rglob("*")):
        if path.is_symlink():
            raise EvidenceError("source symlink")
        if path.is_file() and not ignored.intersection(path.relative_to(folder).parts):
            files[path.relative_to(folder).as_posix()] = sha256(path.read_bytes())
    return files


def repair(root, originals, normalization_report, store, controls, public_map, *, apply=False):
    root, originals = root.resolve(), originals.resolve()
    if originals.is_relative_to(root):
        raise EvidenceError("original backups must be outside repository")
    tracked = tracked_files(root)
    source = load_json(normalization_report.read_bytes())
    if source.get("applied") is not True:
        raise EvidenceError("normalization report must be applied")
    targets = {row["path"]: row for row in source["files"]}
    if len(targets) != len(source["files"]):
        raise EvidenceError("duplicate normalization target")

    def original(name):
        path = safe_path(originals, name)
        if path.is_file():
            return path.read_bytes()
        proc = subprocess.run(["git", "show", "HEAD:" + name], cwd=root,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if proc.returncode:
            raise EvidenceError("no original byte witness: " + name)
        return proc.stdout

    store_path = safe_path(root, store)
    objects, before = {}, {}
    for category in ("blobs", "records"):
        objects[category] = {}
        for path in sorted((store_path / category).iterdir()):
            name = path.relative_to(root).as_posix()
            safe_path(root, name)
            if not path.is_file() or not is_digest(path.name):
                raise EvidenceError("unexpected store entry")
            before[name] = objects[category][path.name] = path.read_bytes()
    authorized = {}
    for key, raw in objects["blobs"].items():
        if sha256(raw) == key:
            continue
        name = (Path(store) / "blobs" / key).as_posix()
        row = targets.get(name)
        if name not in tracked or row is None or row["original_sha256"] != key or (
            row["public_sha256"] != sha256(raw) or sha256(original(name)) != key
        ):
            raise EvidenceError("normalized blob lacks original/public witness: " + key)
        authorized[key] = sha256(raw)
    mapping, trees, rewritten = object_graph(objects["blobs"], objects["records"], authorized)
    index_path = safe_path(root, controls)
    index_before = index_path.read_bytes()
    index = load_json(index_before)
    if index["store"] != store:
        raise EvidenceError("replay index names a different store")
    rows_changed = 0
    sources = {}
    for row in index["records"]:
        if set(row) != {"source", "files", "snapshot_id", "candidate_identity"}:
            raise EvidenceError("unsupported replay row")
        key = row["snapshot_id"]
        if key not in trees or row["files"] != trees[key][0] or row["candidate_identity"] != tree_identity(trees[key][0]):
            raise EvidenceError("original replay row differs from store")
        source_path = safe_path(root, row["source"])
        if not source_path.is_dir():
            raise EvidenceError("replay source missing")
        files = source_inventory(source_path)
        if files != trees[key][1]:
            raise EvidenceError("public replay differs from current source: " + row["source"])
        sources[row["source"]] = files
        if trees[key][0] != trees[key][1] or key in mapping["records"]:
            rows_changed += 1
            row.update(files=trees[key][1], snapshot_id=mapping["records"].get(key, key),
                       candidate_identity=tree_identity(trees[key][1]))
    index_after = (json.dumps(index, indent=2) + "\n").encode() if rows_changed else index_before
    changed = {category: len(mapping[category]) for category in ("blobs", "records", "trees")}
    map_path = safe_path(root, public_map)
    if map_path.is_relative_to(store_path):
        raise EvidenceError("public migration map must be outside store objects")
    if not any(changed.values()):
        # A repeat verifies all current object/tree/source identities, and does
        # not replace the original migration map with an empty map.
        if map_path.exists():
            saved = load_json(map_path.read_bytes())
            for category in ("blobs", "records"):
                for old, new in saved[category].items():
                    if not is_digest(old) or not is_digest(new):
                        raise EvidenceError("invalid saved object mapping")
                    if sha256(original((Path(store) / category / old).as_posix())) != old or (
                        new not in objects[category] or sha256(objects[category][new]) != new
                    ):
                        raise EvidenceError("saved mapping endpoint differs")
        return {"applied": apply, "objects_readdressed": changed, "replay_rows_changed": 0,
                "verified_records": len(trees), "verified_replay_rows": len(index["records"])}

    # Every old object and index must be tracked and witnessed before mutation.
    replacements = {}
    removed = []
    for category in ("blobs", "records"):
        for old, new in mapping[category].items():
            name = (Path(store) / category / old).as_posix()
            if name not in tracked or sha256(original(name)) != old:
                raise EvidenceError("object original differs")
            raw = objects["blobs"][old] if category == "blobs" else rewritten[old]
            target = (Path(store) / category / new).as_posix()
            destination = safe_path(root, target)
            if destination.exists() and destination.read_bytes() != raw:
                raise EvidenceError("destination content collision")
            replacements[target] = raw
            removed.append(name)
    index_original = original(controls)
    row = targets.get(controls)
    if controls not in tracked or (index_original != index_before and (row is None or
        row["original_sha256"] != sha256(index_original) or row["public_sha256"] != sha256(index_before))):
        raise EvidenceError("replay index lacks original/public witness")
    if map_path.exists():
        raise EvidenceError("public object map already exists before migration")
    if apply:
        for name, raw in before.items():
            if safe_path(root, name).read_bytes() != raw:
                raise EvidenceError("store changed during planning")
        if index_path.read_bytes() != index_before:
            raise EvidenceError("replay index changed during planning")
        for name, files in sources.items():
            if source_inventory(safe_path(root, name)) != files:
                raise EvidenceError("replay source changed during planning")
        for name in removed + [controls]:
            backup = safe_path(originals, name)
            if not backup.exists():
                raw = original(name)
                backup.parent.mkdir(parents=True, exist_ok=True)
                with backup.open("xb") as stream:
                    stream.write(raw)
        for name, raw in replacements.items():
            destination = safe_path(root, name)
            if not destination.exists():
                with destination.open("xb") as stream:
                    stream.write(raw)
        index_path.write_bytes(index_after)
        with map_path.open("x") as stream:
            json.dump(mapping, stream, indent=2)
            stream.write("\n")
        for name in removed:
            safe_path(root, name).unlink()
    return {"applied": apply, "objects_readdressed": changed, "replay_rows_changed": rows_changed,
            "verified_records": len(trees), "verified_replay_rows": len(index["records"]),
            "mapping": mapping, "public_map": public_map,
            "replay_index": {"path": controls, "original_sha256": sha256(index_original),
                             "public_sha256": sha256(index_after)}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--originals-dir", type=Path, required=True)
    parser.add_argument("--normalization-report", type=Path, required=True)
    parser.add_argument("--store", required=True, help="repository-relative store directory")
    parser.add_argument("--controls", required=True, help="repository-relative replay index")
    parser.add_argument("--public-map", required=True, help="repository-relative ID-only mapping output")
    parser.add_argument("--report", type=Path, required=True, help="fresh private report outside repository")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if args.report.resolve().is_relative_to(args.root.resolve()) or args.report.exists():
        parser.error("report must be a fresh private output outside repository")
    result = repair(args.root, args.originals_dir, args.normalization_report,
                    args.store, args.controls, args.public_map, apply=args.apply)
    with args.report.open("x") as stream:
        json.dump(result, stream, indent=2)
        stream.write("\n")
    print(json.dumps({key: value for key, value in result.items() if key != "mapping"}, sort_keys=True))


if __name__ == "__main__":
    main()

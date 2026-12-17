#!/usr/bin/env python3
"""Apply an explicit public CAS map to one archive; refresh catalog inventories.

Only the selected archive is rewritten. Catalog archive/member/tree digests are
current-byte integrity inventories, not historical experimental measurements.
All other payloads, outcomes and numeric observations remain byte-identical.
"""
from __future__ import annotations

import argparse
import gzip
import io
import json
from pathlib import Path, PurePosixPath
import subprocess
import tarfile
import tempfile

from refresh_public_evidence import EvidenceError, is_digest, load_json, safe_path, sha256, tracked_files
from readdress_public_snapshots import object_graph, tree_identity

MAX_MEMBERS = 10000
MAX_BYTES = 256 * 1024 * 1024


def read_archive(path, destination=None):
    """Read regular canonical members only; never delegate extraction to tar."""
    files, modes = {}, {}
    total = 0
    with tarfile.open(path, "r:gz") as archive:
        for member in archive:
            name = member.name
            safe_path(Path("/archive"), name)
            if str(PurePosixPath(name)) != name or name == "." or name in files:
                raise EvidenceError("duplicate or noncanonical archive member")
            if member.type not in {tarfile.REGTYPE, tarfile.AREGTYPE} or member.sparse:
                raise EvidenceError("archive links, directories and special members are unsupported")
            if len(files) >= MAX_MEMBERS or member.size < 0 or member.size > MAX_BYTES - total:
                raise EvidenceError("archive expansion limit")
            raw = archive.extractfile(member).read(member.size + 1)
            if len(raw) != member.size:
                raise EvidenceError("archive member size differs")
            files[name], modes[name] = raw, member.mode
            total += len(raw)
            if destination is not None:
                target = safe_path(destination, name)
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("xb") as stream:
                    stream.write(raw)
    return files, modes


def write_archive(path, files, modes):
    with path.open("xb") as output, gzip.GzipFile(filename="", mode="wb", fileobj=output, mtime=0) as compressed:
        with tarfile.open(fileobj=compressed, mode="w", format=tarfile.PAX_FORMAT) as archive:
            for name in sorted(files):
                info = tarfile.TarInfo(name)
                info.size = len(files[name])
                info.mode = 0o644 | (modes[name] & 0o111)
                archive.addfile(info, io.BytesIO(files[name]))


def store_objects(files):
    objects = {"blobs": {}, "records": {}}
    for name, raw in files.items():
        parts = PurePosixPath(name).parts
        if len(parts) != 3 or parts[0] != "store" or parts[1] not in objects or not is_digest(parts[2]):
            raise EvidenceError("selected archive must contain only one flat snapshot store")
        objects[parts[1]][parts[2]] = raw
    return objects


def derive_archive(original, current, modes, mapping):
    if mapping.get("format") != "public-snapshot-readdress-v1":
        raise EvidenceError("unsupported public object map")
    for category in ("blobs", "records", "trees"):
        if not all(is_digest(old) and is_digest(new) and old != new for old, new in mapping[category].items()):
            raise EvidenceError("invalid public object map")
    old = store_objects(original)
    object_graph(old["blobs"], old["records"], {})
    blobs = {}
    for key, raw in old["blobs"].items():
        new = mapping["blobs"].get(key, key)
        names = {"store/blobs/" + key, "store/blobs/" + new} & current.keys()
        if len(names) != 1:
            raise EvidenceError("ambiguous or missing public blob")
        blobs[key] = current[names.pop()]
        if sha256(blobs[key]) != new or (new == key and blobs[key] != raw):
            raise EvidenceError("public blob differs from explicit mapping")
    actual, trees, rewritten = object_graph(blobs, old["records"], mapping["blobs"])
    if any(actual[category] != mapping[category] for category in ("blobs", "records", "trees")):
        raise EvidenceError("archive graph differs from explicit transitive mapping")
    result, output_modes = {}, {}
    before_public = {**original, **{"store/blobs/" + key: raw for key, raw in blobs.items()}}
    for category, objects in (("blobs", blobs), ("records", rewritten)):
        for key, raw in objects.items():
            old_name = "store/" + category + "/" + key
            name = "store/" + category + "/" + mapping[category].get(key, key)
            result[name] = raw
            output_modes[name] = modes.get(old_name, modes.get(name, 0o644))
    if current != before_public and current != result:
        raise EvidenceError("archive has unrelated payload changes")
    # Verify the complete output graph under its actual new content addresses.
    output = store_objects(result)
    final_map, _, _ = object_graph(output["blobs"], output["records"], {})
    if any(final_map[category] for category in ("blobs", "records", "trees")):
        raise EvidenceError("output store is not content addressed")
    return result, output_modes, len(trees)


def repair_archive(root, originals, scratch, archive_name, catalog_name, public_map, *, apply=False):
    root, originals, scratch = root.resolve(), originals.resolve(), scratch.resolve()
    if originals.is_relative_to(root) or scratch.is_relative_to(root):
        raise EvidenceError("originals and extraction scratch must be outside repository")
    if not scratch.is_dir():
        raise EvidenceError("private scratch directory does not exist")
    tracked = tracked_files(root)
    if archive_name not in tracked or catalog_name not in tracked:
        raise EvidenceError("selected archive and catalog must be tracked")
    archive_path, catalog_path = safe_path(root, archive_name), safe_path(root, catalog_name)
    archive_before, catalog_before = archive_path.read_bytes(), catalog_path.read_bytes()
    catalog = load_json(catalog_before)
    mapping = load_json(safe_path(root, public_map).read_bytes())

    def original_path(name):
        path = safe_path(originals, name)
        if not path.is_file():
            raise EvidenceError("private original archive required: " + name)
        return path

    with tempfile.TemporaryDirectory(prefix="snapshot-archive-", dir=scratch) as temporary:
        temporary = Path(temporary)
        for folder in ("original", "public"):
            (temporary / folder).mkdir()
        original, _ = read_archive(original_path(archive_name), temporary / "original")
        current, modes = read_archive(archive_path, temporary / "public")
        updated, output_modes, record_count = derive_archive(original, current, modes, mapping)
        changed = current != updated
        packed = temporary / "public.tar.gz"
        if changed:
            write_archive(packed, updated, output_modes)
            reopened, _ = read_archive(packed)
            if reopened != updated:
                raise EvidenceError("repacked archive differs")
            archive_after = packed.read_bytes()
        else:
            archive_after = archive_before
        catalog_changes, archive_witnesses = [], {}
        seen = set()
        for row in catalog["archives"]:
            name = row["archive"]
            if name in seen or name not in tracked:
                raise EvidenceError("duplicate or untracked catalog archive")
            seen.add(name)
            path = safe_path(root, name)
            archive_witnesses[name] = sha256(path.read_bytes())
            original_files, _ = read_archive(original_path(name))
            files = updated if name == archive_name else read_archive(path)[0]
            old_inventory = {name: sha256(raw) for name, raw in original_files.items()}
            inventory = {name: sha256(raw) for name, raw in sorted(files.items())}
            public_sha = sha256(archive_after) if name == archive_name else archive_witnesses[name]
            fields = {"archive_sha256": public_sha, "files": inventory,
                      "source_tree_sha256": tree_identity(inventory)}
            originals_fields = {"archive_sha256": sha256(original_path(name).read_bytes()),
                                "files": old_inventory, "source_tree_sha256": tree_identity(old_inventory)}
            # Never repair a false/control checksum or change observational fields.
            for key, value in fields.items():
                current_value = row[key]
                existing_public = archive_witnesses[name] if key == "archive_sha256" else (
                    {n: sha256(raw) for n, raw in current.items()} if key == "files" and name == archive_name else None)
                if key == "source_tree_sha256" and name == archive_name:
                    existing_public = tree_identity({n: sha256(raw) for n, raw in current.items()})
                if current_value != originals_fields[key] and current_value != value and current_value != existing_public:
                    raise EvidenceError("catalog checksum lacks original/current witness: " + name + ":" + key)
            if any(row[key] != value for key, value in fields.items()):
                catalog_changes.append(name)
                row.update(fields)
        if archive_name not in seen:
            raise EvidenceError("selected archive absent from catalog")
        catalog_after = (json.dumps(catalog, indent=2) + "\n").encode() if catalog_changes else catalog_before
        result = {"applied": apply, "archive": archive_name, "archive_repacked": changed,
                  "public_map": public_map, "verified_archive_members": len(updated),
                  "verified_blob_objects": len(store_objects(updated)["blobs"]), "verified_record_objects": record_count,
                  "catalog_rows_refreshed": catalog_changes, "other_archive_files_modified": 0,
                  "archive_before_sha256": sha256(archive_before), "archive_public_sha256": sha256(archive_after),
                  "catalog_before_sha256": sha256(catalog_before), "catalog_public_sha256": sha256(catalog_after),
                  "payload_blobs_outcomes_and_numeric_observations_unchanged": True,
                  "scope": "current archive/member/tree integrity inventories only; no experimental rerun"}
        if apply:
            if catalog_path.read_bytes() != catalog_before:
                raise EvidenceError("catalog changed during planning")
            for name, digest in archive_witnesses.items():
                if sha256(safe_path(root, name).read_bytes()) != digest:
                    raise EvidenceError("archive changed during planning")
            catalog_backup = safe_path(originals, catalog_name)
            if not catalog_backup.exists():
                # Preserve a HEAD witness too; catalog edits are integrity fields
                # only, but current user edits must not be discarded or overwritten.
                proc = subprocess.run(["git", "show", "HEAD:" + catalog_name], cwd=root,
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                if proc.returncode or proc.stdout != catalog_before:
                    raise EvidenceError("catalog backup missing and current catalog differs from HEAD")
                catalog_backup.parent.mkdir(parents=True, exist_ok=True)
                with catalog_backup.open("xb") as stream:
                    stream.write(catalog_before)
            if changed:
                archive_path.write_bytes(archive_after)
            if catalog_changes:
                catalog_path.write_bytes(catalog_after)
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--originals-dir", type=Path, required=True)
    parser.add_argument("--scratch-dir", type=Path, required=True)
    parser.add_argument("--archive", required=True)
    parser.add_argument("--catalog", required=True)
    parser.add_argument("--public-map", required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if args.report.exists() or args.report.resolve().is_relative_to(args.root.resolve()):
        parser.error("report must be a fresh private output outside repository")
    result = repair_archive(args.root, args.originals_dir, args.scratch_dir, args.archive,
                            args.catalog, args.public_map, apply=args.apply)
    with args.report.open("x") as stream:
        json.dump(result, stream, indent=2)
        stream.write("\n")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()

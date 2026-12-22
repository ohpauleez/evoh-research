#!/usr/bin/env python3
"""Register universal-evolve report artifacts with `asta documents --root .asta/evolve`.

Reads ``manifest.json`` (``universal-evolve/manifest/1``) from a run directory,
verifies file SHA-256 hashes against the manifest, and registers the selected
artifacts into the aggregate index at ``<root>/index.yaml``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

DEFAULT_FILES = ("report.md", "index.md", "run.json", "final.json", "best-so-far.png")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build_commands(
    run_dir: Path,
    *,
    root: Path,
    include_all: bool = False,
    extras: list[Path] | None = None,
) -> list[list[str]]:
    manifest_path = run_dir / "manifest.json" if run_dir.is_dir() else run_dir
    base_dir = manifest_path.parent.resolve()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("schema") != "universal-evolve/manifest/1":
        raise ValueError(f"Unsupported manifest schema: {manifest.get('schema')!r}")
    run_id = manifest.get("run") or base_dir.name
    files_map: dict[str, str] = manifest.get("files") or {}
    task_name = base_dir.name
    run_json = base_dir / "run.json"
    if run_json.is_file():
        try:
            task_name = json.loads(run_json.read_text(encoding="utf-8")).get(
                "task_name", task_name
            )
        except ValueError:
            pass

    selected = (
        sorted(files_map)
        if include_all
        else [name for name in DEFAULT_FILES if name in files_map]
    )
    commands: list[list[str]] = []
    for name in selected:
        target = (base_dir / name).resolve()
        if not target.is_relative_to(base_dir) or not target.is_file():
            raise FileNotFoundError(f"Manifest entry missing or unsafe: {name}")
        expected_hash = files_map[name]
        actual_hash = sha256_file(target)
        if actual_hash != expected_hash:
            raise ValueError(
                f"SHA-256 mismatch for {name}: expected {expected_hash}, got {actual_hash}"
            )
        commands.append(
            [
                "asta",
                "documents",
                "--root",
                str(root),
                "add",
                target.as_uri(),
                "--name",
                f"{task_name} ({run_id}): {name}",
                "--summary",
                f"universal-evolve artifact {name} from run {run_id} (sha256:{expected_hash[:12]}).",
            ]
        )

    for extra in extras or []:
        target = extra.resolve()
        if not target.is_file():
            raise FileNotFoundError(f"Extra artifact not found: {extra}")
        commands.append(
            [
                "asta",
                "documents",
                "--root",
                str(root),
                "add",
                target.as_uri(),
                "--name",
                f"{task_name} ({run_id}): {target.name}",
                "--summary",
                f"Supporting artifact {target.name} for universal-evolve run {run_id}.",
            ]
        )
    return commands


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path, help="Run directory or manifest.json path")
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(".asta/evolve"),
        help="asta documents index root (default: .asta/evolve)",
    )
    parser.add_argument(
        "--all",
        dest="include_all",
        action="store_true",
        help="Register every file listed in manifest.json (not just primary report files)",
    )
    parser.add_argument(
        "--extra",
        type=Path,
        action="append",
        default=[],
        help="Additional supporting file to register alongside manifest artifacts",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the `asta documents` commands without executing them",
    )
    args = parser.parse_args(argv)
    try:
        commands = build_commands(
            args.run, root=args.root, include_all=args.include_all, extras=args.extra
        )
    except (OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    if not commands:
        print("Error: no matching artifacts found in manifest.json", file=sys.stderr)
        return 1
    for cmd in commands:
        if args.dry_run:
            print(json.dumps(cmd))
        else:
            subprocess.run(cmd, check=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

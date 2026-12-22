#!/usr/bin/env python3
"""Fetch, verify and extract the EvoH research data archives.

The repository keeps code, documents and study summaries in git. Bulk data lives in zstd archives
(`scripts/data_manifest.json` lists each with its SHA-256):

- **in the repository:** the task bundles (`work/evoh-p-track/tasks-dev.tar.zst`, the held-out
  `work/evoh-p-track/heldout.tar.zst`, `work/evoh-a-pilot/tasks.tar.zst`, `work/evoh-b/tasks.tar.zst`, and the LID
  evaluation's sealed pools and DEV composites under `work/evoh-b/lid-eval/`);
- **GitHub Release assets** (tag in the manifest): sanitized study run data (sizes in the manifest).

Every archive is downloaded to the path the documentation uses (for example
`work/evoh-p-track/studies/rqa1.tar.zst`) and extracted in place next to it, as the `DATA.md` files
describe. Extraction never overwrites an existing file (`tar --skip-old-files`), so the tracked study
summaries stay as committed. Requires Python 3.9+, `tar` with zstd support and the `zstd` CLI.

Usage (from anywhere in the repository):

    scripts/fetch_data.py list
    scripts/fetch_data.py fetch rqa1.tar.zst experience.tar.zst --extract
    scripts/fetch_data.py fetch --all
    scripts/fetch_data.py tasks              # extract the DEV task bundles
    scripts/fetch_data.py tasks --heldout    # also the HOLDOUT/VAULT bundles (read the warning)
    scripts/fetch_data.py verify

While the repository is private, release downloads need authentication; download the assets with
`gh release download <tag> -R <repository> -D <dir>` and pass `--source <dir>`.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "scripts" / "data_manifest.json"

HELDOUT_WARNING = """\
The held-out archive contains the hidden tests and reference fixes of the HOLDOUT and VAULT tasks.
They are kept compressed so that scans and crawls of the repository do not read them. Extract them
only to evaluate on them, never into an environment where a model or agent that is being developed
or evaluated can read them, and prefer models released before this repository became public.
"""


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_manifest() -> dict:
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


def verified(path: Path, entry: dict) -> bool:
    return path.is_file() and path.stat().st_size == entry["bytes"] and sha256_file(path) == entry["sha256"]


def download(source: str, name: str, dest: Path) -> None:
    """Copy `name` from a local directory or download it from a base URL into `dest` (atomically)."""
    part = dest.with_name(dest.name + ".part")
    dest.parent.mkdir(parents=True, exist_ok=True)
    if os.path.isdir(source):
        shutil.copyfile(Path(source) / name, part)
    else:
        url = source.rstrip("/") + "/" + name
        req = urllib.request.Request(url, headers={"User-Agent": "evoh-fetch-data"})
        with urllib.request.urlopen(req, timeout=120) as resp, part.open("wb") as out:
            shutil.copyfileobj(resp, out, length=1 << 20)
    part.replace(dest)


def extract(archive: Path, into: Path) -> None:
    subprocess.run(["tar", "--zstd", "--skip-old-files", "-xf", str(archive), "-C", str(into)], check=True)


def cmd_list(m: dict, _a: argparse.Namespace) -> int:
    print(f"Release {m['release']['repository']} @ {m['release']['tag']}:")
    for e in m["release_assets"]:
        p = ROOT / e["path"]
        state = "present" if p.is_file() else "-"
        print(f"  {e['bytes'] / 1e6:8.1f} MB  {e['name']:44s} {state:8s} {e['description']}")
    print("In the repository:")
    for e in m["in_repository"]:
        print(f"  {e['bytes'] / 1e6:8.1f} MB  {e['path']:44s} {e['description']}")
    return 0


def cmd_fetch(m: dict, a: argparse.Namespace) -> int:
    by_name = {e["name"]: e for e in m["release_assets"]}
    names = list(by_name) if a.all else a.names
    unknown = [n for n in names if n not in by_name]
    if unknown or not names:
        print(f"unknown or no assets: {unknown}; known: {', '.join(by_name)}", file=sys.stderr)
        return 2
    source = a.source or os.environ.get("EVOH_DATA_SOURCE") or m["release"]["base_url"]
    failed = 0
    for n in names:
        e = by_name[n]
        dest = ROOT / e["path"]
        if verified(dest, e) and not a.force:
            print(f"ok       {e['path']} (already present)")
        else:
            print(f"fetching {e['path']} ({e['bytes'] / 1e6:.1f} MB) from {source}")
            try:
                download(source, n, dest)
            except OSError as exc:
                print(f"FAILED   {n}: {exc}", file=sys.stderr)
                failed += 1
                continue
            if not verified(dest, e):
                print(f"FAILED   {e['path']}: size or SHA-256 does not match the manifest; removed", file=sys.stderr)
                dest.unlink(missing_ok=True)
                failed += 1
                continue
            print(f"verified {e['path']}")
        if a.extract:
            extract(dest, dest.parent)
            print(f"extracted into {dest.parent.relative_to(ROOT)}/")
    return 1 if failed else 0


def cmd_tasks(m: dict, a: argparse.Namespace) -> int:
    if a.heldout:
        print(HELDOUT_WARNING, file=sys.stderr)
    for e in m["in_repository"]:
        if e.get("heldout") and not a.heldout:
            continue
        p = ROOT / e["path"]
        if not verified(p, e):
            print(f"FAILED   {e['path']}: missing or does not match the manifest", file=sys.stderr)
            return 1
        if e.get("extract_into") is None:
            # Sealed pools are extracted only into a private evaluation directory outside the repository.
            print(f"not extracted: {e['path']} (verified); to evaluate: {e['extract_with']}")
            continue
        extract(p, ROOT / e["extract_into"])
        print(f"extracted {e['path']} into {e['extract_into']}/")
    if a.heldout:
        # The held-out archive carries the complete registry files; extracted after the DEV archive they
        # must replace its filtered ones.
        heldout = next(e for e in m["in_repository"] if e["path"] == "work/evoh-p-track/heldout.tar.zst")
        subprocess.run(["tar", "--zstd", "-xf", str(ROOT / heldout["path"]), "-C", str(ROOT / heldout["extract_into"]),
                        "tasks/registry.jsonl", "tasks/screen.jsonl", "tasks/rejected.jsonl"], check=True)
    return 0


def cmd_verify(m: dict, _a: argparse.Namespace) -> int:
    bad = 0
    for e in m["in_repository"] + m["release_assets"]:
        p = ROOT / e["path"]
        if not p.is_file():
            if "name" not in e:
                print(f"MISSING  {e['path']}")
                bad += 1
            continue
        ok = verified(p, e)
        bad += not ok
        print(f"{'ok      ' if ok else 'MISMATCH'} {e['path']}")
    return 1 if bad else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="list the archives")
    f = sub.add_parser("fetch", help="download and verify release assets")
    f.add_argument("names", nargs="*")
    f.add_argument("--all", action="store_true")
    f.add_argument("--source", help="base URL or local directory holding the assets (default: the release; env EVOH_DATA_SOURCE)")
    f.add_argument("--extract", action="store_true", help="extract each archive in place after verifying it")
    f.add_argument("--force", action="store_true", help="download even when a verified copy is present")
    t = sub.add_parser("tasks", help="extract the task bundles kept in the repository")
    t.add_argument("--heldout", action="store_true", help="also extract the HOLDOUT/VAULT bundles")
    sub.add_parser("verify", help="check present archives against the manifest")
    a = ap.parse_args(argv)
    m = load_manifest()
    return {"list": cmd_list, "fetch": cmd_fetch, "tasks": cmd_tasks, "verify": cmd_verify}[a.cmd](m, a)


if __name__ == "__main__":
    raise SystemExit(main())

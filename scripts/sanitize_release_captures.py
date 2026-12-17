#!/usr/bin/env python3
"""Build sanitized release derivatives; never mutate originals or upload assets."""
from __future__ import annotations

import argparse
from collections import Counter
import concurrent.futures
import copy
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile

from publication_privacy import MAX_BYTES, POLICY_VERSION, PublicationError, normalize_paths, safe_member_name, sanitize_bytes

EXPORTER_SOURCE_SHA256 = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
POLICY_SOURCE_SHA256 = hashlib.sha256(Path(__file__).with_name('publication_privacy.py').read_bytes()).hexdigest()
STREAM_CHANNEL_POLICY = 'evoh.sse/v2'


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def export_archive(source: Path, destination: Path, expected_sha256: str) -> dict:
    if source.resolve() == destination.resolve() or destination.exists():
        raise PublicationError("output must be a new, separate archive")
    if sha256_file(source) != expected_sha256:
        raise PublicationError("input checksum mismatch")
    counts = Counter()
    names = set()
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(prefix=destination.name + ".", suffix=".part", dir=destination.parent)
    os.close(fd)
    temporary = Path(temporary_name)
    try:
        with source.open("rb") as inp, temporary.open("wb") as out:
            decoder = subprocess.Popen(["zstd", "-dc"], stdin=inp, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            encoder = subprocess.Popen(["zstd", "-q", "-10", "-T1", "-c"], stdin=subprocess.PIPE, stdout=out, stderr=subprocess.PIPE)
            try:
                with tarfile.open(fileobj=decoder.stdout, mode="r|") as original, tarfile.open(fileobj=encoder.stdin, mode="w|") as target:
                    for member in original:
                        name = safe_member_name(normalize_paths(safe_member_name(member.name)))
                        if name in names:
                            raise PublicationError("duplicate archive member")
                        names.add(name)
                        info = copy.copy(member)
                        info.name = name
                        info.uid = info.gid = 0
                        info.uname = info.gname = ""
                        info.mode &= 0o777
                        info.mtime = 0
                        info.pax_headers = {}
                        if member.isdir():
                            target.addfile(info)
                        elif member.isfile():
                            if member.size > MAX_BYTES:
                                raise PublicationError("archive member size limit")
                            raw = original.extractfile(member).read()
                            try:
                                clean = sanitize_bytes(raw, name, counts)
                            except PublicationError as exc:
                                raise PublicationError(f"member {len(names)}: {exc}") from exc
                            counts["members_changed"] += clean != raw
                            info.size = len(clean)
                            target.addfile(info, io.BytesIO(clean))
                        else:
                            raise PublicationError("links/special archive members require review")
                decoder.stdout.read()
                encoder.stdin.close()
                if decoder.wait() or encoder.wait():
                    raise PublicationError("archive codec failed")
            finally:
                for process in (decoder, encoder):
                    if process.poll() is None:
                        process.terminate()
                    process.wait()
                    for stream in (process.stdin, process.stdout, process.stderr):
                        if stream is not None:
                            try:
                                stream.close()
                            except OSError:
                                pass
            out.flush()
            os.fsync(out.fileno())
        temporary.replace(destination)
        os.chmod(destination, 0o600)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return {"name": destination.name, "bytes": destination.stat().st_size,
            "sha256": sha256_file(destination), "counts": dict(counts),
            "policy_source_sha256": POLICY_SOURCE_SHA256, "exporter_source_sha256": EXPORTER_SOURCE_SHA256,
            "stream_channel_policy": STREAM_CHANNEL_POLICY}


def _job(args: tuple) -> dict:
    return export_archive(*args)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=Path(__file__).with_name("data_manifest.json"))
    parser.add_argument("--originals", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--asset", action="append", help="export only the named asset (repeatable)")
    args = parser.parse_args()
    if args.workers < 1:
        parser.error("workers must be positive")
    inp, out = args.originals.resolve(), args.output.resolve()
    if inp == out or inp in out.parents or out in inp.parents:
        parser.error("original and output directories must be disjoint")
    manifest = json.loads(args.manifest.read_text())
    selected = [a for a in manifest["release_assets"] if not args.asset or a["name"] in args.asset]
    if args.asset and set(args.asset) != {a["name"] for a in selected}:
        parser.error("unknown asset")
    jobs = [(inp / a["name"], out / a["name"], a["sha256"]) for a in selected]
    reports = []
    failures = []
    with concurrent.futures.ProcessPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(_job, job): job[0].name for job in jobs}
        for future in concurrent.futures.as_completed(futures):
            name = futures[future]
            try:
                report = future.result()
            except Exception as exc:
                failure = {"name": name, "error": str(exc) if isinstance(exc, PublicationError) else type(exc).__name__}
                failures.append(failure)
                print(json.dumps(failure), flush=True)
                continue
            reports.append(report)
            (out / (name + ".sanitization.json")).write_text(json.dumps(report, indent=2) + "\n")
            print(json.dumps(report), flush=True)
    payload = {"policy": POLICY_VERSION, "complete": len(reports) == len(selected), "assets": reports, "failures": failures,
               "measurements": "Usage, cost, request sizes and request hashes describe original runs; export digests describe sanitized bytes."}
    (out / "sanitization-report.json").write_text(json.dumps(payload, indent=2) + "\n")
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()

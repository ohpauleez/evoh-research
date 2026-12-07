"""One-off: summarize and drop the full provider request bodies of archived calibration studies (2026-12-06).

A provenance record, not part of the harness. Applied once, after `archive_cleanup.py`, with:

    prototypes/evoh-a/.venv/bin/python work/evoh-p-track/summarize_captures.py --apply \
        work/evoh-p-track/studies/calibration-1 work/evoh-p-track/studies/calibration-fault \
        work/evoh-p-track/studies/calibration-logprof-low

Applied a second time (2026-12-06, after Phase 4) to `studies/experience`, `studies/rqa1` and
`studies/rqa2` (4,918 bodies, 1,273 MB removed).

Why: `gateway_state/captures/bodies/http.request-<seq>.txt.xz` holds the full body of every provider
request. Each request repeats the conversation so far, so these files grow quadratically and were
58% of the archived calibration data (about 243 MB), while the calibration studies use none of
them (their purpose is bands and T1 labels). What they carry that nothing else does is the input
composition, so that is kept:

- `captures/request_composition.json` per run: for every request, `analyze_input_composition`
  over the full body (scaffolding, state, history and bulk-observation characters), plus the
  model, variant, body size and the SHA-256 of the removed body.
- Kept untouched: the capture log `gateway-captures.jsonl.xz` (metadata, responses, truncated
  request bodies), the response side files, the replay fixtures (`episode/replay_rules.json.xz`,
  which carry the responses needed for zero-spend replay), session exports and event streams.

Dry run unless `--apply`. Each study root gets `CAPTURES_SUMMARY.json`.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import lzma
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "prototypes" / "evoh-a"))
from core.lid_telemetry import analyze_input_composition  # noqa: E402


def summarize_run(captures: Path, *, apply: bool) -> dict:
    log = captures / "gateway-captures.jsonl.xz"
    if not log.is_file():
        return {"captures": str(captures), "skipped": "no capture log"}
    rows = []
    removed = 0
    removed_bytes = 0
    for line in lzma.open(log, "rt", errors="replace"):
        try:
            c = json.loads(line)
        except json.JSONDecodeError:
            continue
        if c.get("kind") != "http.request":
            continue
        side = captures / "bodies" / f"http.request-{c.get('sequence')}.txt.xz"
        full = dict(c)
        digest = None
        if side.is_file():
            body = lzma.decompress(side.read_bytes()).decode("utf-8", errors="replace")
            full.update(bodyText=body, bodyTruncated=False)
            digest = hashlib.sha256(body.encode("utf-8", errors="surrogateescape")).hexdigest()
        comp = analyze_input_composition(full).to_dict()
        rows.append({**comp, "model": c.get("modelID"), "variant": c.get("modelVariant"), "request_kind": c.get("requestKind"),
                     "body_total_bytes": int(c.get("bodyTotalBytes") or 0), "full_body_sha256": digest,
                     "full_body_removed": bool(side.is_file())})
        if side.is_file():
            removed += 1
            removed_bytes += side.stat().st_size
    out = {"schema": "evoh.request_composition/v1", "requests": len(rows), "rows": rows}
    if apply:
        (captures / "request_composition.json").write_text(json.dumps(out, indent=1) + "\n", encoding="utf-8")
        for p in sorted((captures / "bodies").glob("http.request-*.txt.xz")) if (captures / "bodies").is_dir() else ():
            p.unlink()
    return {"captures": str(captures), "requests": len(rows), "bodies_removed": removed, "bytes_removed": removed_bytes}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("roots", nargs="+", type=Path)
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args(argv)
    for root in a.roots:
        runs = [summarize_run(c, apply=a.apply) for c in sorted(root.rglob("gateway_state/captures"))]
        summary = {"schema": "evoh.captures_summary/v1", "applied": a.apply, "runs": len(runs),
                   "requests": sum(r.get("requests", 0) for r in runs),
                   "bodies_removed": sum(r.get("bodies_removed", 0) for r in runs),
                   "mb_removed": round(sum(r.get("bytes_removed", 0) for r in runs) / 1e6, 1),
                   "skipped": [r for r in runs if r.get("skipped")]}
        if a.apply:
            (root / "CAPTURES_SUMMARY.json").write_text(json.dumps(summary, indent=1) + "\n", encoding="utf-8")
        print(root.name, json.dumps({k: v for k, v in summary.items() if k != "skipped"}), "skipped", len(summary["skipped"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Assignment manifest for the shared task pool (full-p-plan §4.2; minimal-b-plan §4).

Groups every screen-eligible task (patch id, normalized diff, issue, revert link, or the same touched
method at any time, so a DEV bug can never teach a lesson about a HOLDOUT fix in the same method), then
assigns DEV/HOLDOUT/VAULT per stratum:

- `raf` (reverse-applied fixes): chronological. The latest groups by fix time are HOLDOUT (forward
  evaluation), then VAULT; earlier groups are DEV.
- `fault` (fault-injected): keyed-random. Groups are ranked by HMAC-SHA256(secret, group id) and the
  first ranks go to HOLDOUT, then VAULT.
- `logprof` and `pilot`: DEV only (operator decisions, 2026-12-06). Log/profiling tasks serve RQ-A2
  only; the pilot tasks' hidden outcomes already informed design decisions.

Mixed groups take the most restrictive source rule (pilot > logprof > raf > fault). HOLDOUT is filled
preferring band/hard tasks (calibration bands) so it meets the ">= 60% band or hard" target where
possible. Only the secret's SHA-256 is written; `verify_reveal` checks the keyed ranks later.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from .assignment import TaskCandidate, compute_group_hmac, group_tasks
from .records import SplitKind, sha256_json

PROTOCOL_ID = "evoh.p-track.assignment.v1"
SOURCE_PRIORITY = ("pilot", "logprof", "raf", "fault")  # most restrictive first
FORCED_DEV = {"pilot": "hidden outcomes of earlier studies informed design and selection decisions",
              "logprof": "RQ-A2 stratum; the B plan does not draw on it"}


@dataclass(frozen=True)
class PoolTask:
    task_id: str
    source: str  # raf | fault | logprof | pilot
    timestamp: str
    band: str | None
    root: str
    patch_id: str = ""
    normalized_diff_hash: str = ""
    issue_refs: tuple[str, ...] = ()
    reverts_commit: str | None = None
    commit_sha: str | None = None
    touched_methods: tuple[str, ...] = field(default_factory=tuple)


def _as_list(v: Any) -> list[str]:
    if isinstance(v, list):
        return [str(x) for x in v]
    if isinstance(v, str) and v.startswith("["):
        try:
            return [str(x) for x in json.loads(v.replace("'", '"'))]
        except json.JSONDecodeError:
            return []
    return []


def _latest_rows(path: Path, key: str = "task_id") -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                out[str(r[key])] = r
    return out


def load_pool(task_roots: Sequence[Path], *, bands: Mapping[str, str], pilot_roots: Sequence[Path] = ()) -> tuple[list[PoolTask], list[dict[str, Any]]]:
    """Screen-eligible tasks from each root's registry; returns (pool, excluded rows with reasons)."""
    pool: list[PoolTask] = []
    excluded: list[dict[str, Any]] = []
    pilot = {Path(p).resolve() for p in pilot_roots}
    for root in [*task_roots, *pilot_roots]:
        root = Path(root)
        reg = _latest_rows(root / "registry.jsonl")
        screen = _latest_rows(root / "screen.jsonl")
        for tid, row in sorted(reg.items()):
            scr = screen.get(tid)
            if scr is None or not scr.get("eligible"):
                excluded.append({"task_id": tid, "reason": "screen: " + (",".join(scr.get("reasons") or []) if scr else "not screened")})
                continue
            vs = row.get("validation_summary") or {}
            source = "pilot" if root.resolve() in pilot else str(vs.get("source") or vs.get("stratum") or "raf")
            source = {"fault_injection": "fault"}.get(source, source)
            ts = str(vs.get("fix_timestamp") or row.get("timestamp") or "1970-01-01T00:00:00+00:00")
            methods = _as_list(vs.get("touched_methods"))
            if not methods and vs.get("target_method"):
                methods = [str(vs["target_method"])]
            pool.append(PoolTask(
                task_id=tid, source=source, timestamp=ts, band=bands.get(tid), root=str(root),
                patch_id=str(vs.get("patch_id") or ""), normalized_diff_hash=str(vs.get("normalized_diff_hash") or ""),
                issue_refs=tuple(_as_list(vs.get("issue_refs"))), reverts_commit=vs.get("reverts_commit"),
                commit_sha=str(vs.get("fix_sha") or row.get("commit_sha") or "") or None, touched_methods=tuple(methods),
            ))
    return pool, excluded


def build_manifest(pool: Sequence[PoolTask], secret: bytes, *, raf_holdout: int, raf_vault: int, fault_holdout: int,
                   fault_vault: int, excluded: Sequence[Mapping[str, Any]] = (), custody_mode: str = "detective") -> dict[str, Any]:
    by_id = {t.task_id: t for t in pool}
    cands = [TaskCandidate(task_id=t.task_id, repository="gson", presentation="hard", band=t.band or "unknown", timestamp=t.timestamp,
                           patch_id=t.patch_id, normalized_diff_hash=t.normalized_diff_hash, issue_refs=t.issue_refs,
                           reverts_commit=t.reverts_commit, commit_sha=t.commit_sha, touched_methods=t.touched_methods)
             for t in pool]
    # Same method at any time (synthetic fault times make a 30-day window meaningless).
    groups = group_tasks(cands, method_window_days=10**6)
    rows: list[dict[str, Any]] = []
    for g in groups:
        sources = {by_id[t].source for t in g.task_ids}
        source = next(s for s in SOURCE_PRIORITY if s in sources)
        gbands = sorted({by_id[t].band or "unknown" for t in g.task_ids})
        band = "band" if "band" in gbands else "hard" if "hard" in gbands else gbands[0]
        rows.append({"group_id": g.group_id, "source": source, "band": band, "task_ids": list(g.task_ids),
                     "representative_time": g.representative_time, "merge_reasons": list(g.merge_reasons),
                     "hmac_key_hex": compute_group_hmac(secret, g.group_id), "split": SplitKind.DEV.value, "reason": ""})

    def prefer(rs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        # Band/hard groups first (stable within each class): HOLDOUT should carry headroom.
        return [r for r in rs if r["band"] in ("band", "hard")] + [r for r in rs if r["band"] not in ("band", "hard")]

    for r in rows:
        if r["source"] in FORCED_DEV:
            r["reason"] = f"forced DEV: {FORCED_DEV[r['source']]}"
    raf = sorted((r for r in rows if r["source"] == "raf"), key=lambda r: (r["representative_time"], r["group_id"]), reverse=True)
    latest = prefer(raf[: raf_holdout + raf_vault + max(0, len(raf) // 4)])  # look a little beyond the cut for band/hard
    for i, r in enumerate(latest[: raf_holdout + raf_vault]):
        r["split"] = SplitKind.HOLDOUT.value if i < raf_holdout else SplitKind.VAULT.value
        r["reason"] = "raf: latest groups by fix time (forward evaluation)"
    for r in raf:
        if not r["reason"]:
            r["reason"] = "raf: earlier groups"
    fault = prefer(sorted((r for r in rows if r["source"] == "fault"), key=lambda r: (r["hmac_key_hex"], r["group_id"])))
    for i, r in enumerate(fault):
        if i < fault_holdout:
            r["split"], r["reason"] = SplitKind.HOLDOUT.value, "fault: keyed rank"
        elif i < fault_holdout + fault_vault:
            r["split"], r["reason"] = SplitKind.VAULT.value, "fault: keyed rank"
        else:
            r["reason"] = "fault: keyed rank"
    rows.sort(key=lambda r: (r["split"], r["source"], r["representative_time"], r["group_id"]))
    counts = {s.value: {"groups": sum(1 for r in rows if r["split"] == s.value),
                        "tasks": sum(len(r["task_ids"]) for r in rows if r["split"] == s.value)}
              for s in (SplitKind.DEV, SplitKind.HOLDOUT, SplitKind.VAULT)}
    hold = [r for r in rows if r["split"] == SplitKind.HOLDOUT.value]
    body = {
        "protocol_id": PROTOCOL_ID,
        "secret_sha256": hashlib.sha256(secret).hexdigest(),
        "custody_mode": custody_mode,
        "rules": {"raf_holdout": raf_holdout, "raf_vault": raf_vault, "fault_holdout": fault_holdout, "fault_vault": fault_vault,
                  "forced_dev": FORCED_DEV, "grouping": "patch id, normalized diff, issue, revert link, same method (any time)"},
        "counts": counts,
        "holdout_band_or_hard_share": round(sum(1 for r in hold if r["band"] in ("band", "hard")) / len(hold), 3) if hold else None,
        "assignments": rows,
        "excluded": list(excluded),
    }
    body["manifest_sha256"] = sha256_json({k: v for k, v in body.items() if k != "manifest_sha256"})
    return body


def verify_manifest(manifest: Mapping[str, Any], secret: bytes) -> bool:
    if hashlib.sha256(secret).hexdigest() != manifest["secret_sha256"]:
        return False
    if any(compute_group_hmac(secret, r["group_id"]) != r["hmac_key_hex"] for r in manifest["assignments"]):
        return False
    return sha256_json({k: v for k, v in manifest.items() if k != "manifest_sha256"}) == manifest["manifest_sha256"]


def main(argv: Sequence[str] | None = None) -> int:
    from .daily import SECRET_PATH, load_or_create_secret

    ap = argparse.ArgumentParser(prog="python -m core.p_assign", description="Build (and optionally freeze) the task assignment manifest")
    ap.add_argument("--tasks-root", type=Path, nargs="+", required=True, help="New task roots (registry.jsonl + screen.jsonl)")
    ap.add_argument("--pilot-root", type=Path, nargs="*", default=[], help="Earlier pilot task roots (forced DEV)")
    ap.add_argument("--calibration", type=Path, nargs="*", default=[], help="Calibration study_report.json files (bands)")
    ap.add_argument("--raf-holdout", type=int, default=6)
    ap.add_argument("--raf-vault", type=int, default=0)
    ap.add_argument("--fault-holdout", type=int, default=6)
    ap.add_argument("--fault-vault", type=int, default=0)
    ap.add_argument("--secret", type=Path, default=SECRET_PATH)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--freeze", action="store_true", help="Write the manifest (refuses to overwrite a frozen one)")
    a = ap.parse_args(argv)
    bands: dict[str, str] = {}
    for p in a.calibration:
        for tid, b in (json.loads(p.read_text(encoding="utf-8")).get("bands") or {}).items():
            bands[tid] = b["band"]
    pool, excluded = load_pool(a.tasks_root, bands=bands, pilot_roots=a.pilot_root)
    secret = load_or_create_secret(a.secret)
    m = build_manifest(pool, secret, raf_holdout=a.raf_holdout, raf_vault=a.raf_vault, fault_holdout=a.fault_holdout,
                       fault_vault=a.fault_vault, excluded=excluded)
    summary = {"counts": m["counts"], "holdout_band_or_hard_share": m["holdout_band_or_hard_share"],
               "by_source": {s: sum(1 for r in m["assignments"] if r["source"] == s) for s in SOURCE_PRIORITY},
               "unbanded": sum(1 for t in pool if t.band is None), "excluded": len(excluded), "manifest_sha256": m["manifest_sha256"]}
    print(json.dumps(summary, indent=1))
    if a.freeze:
        if a.out.exists():
            raise SystemExit(f"{a.out} exists: a frozen manifest is never overwritten")
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(json.dumps(m, indent=1) + "\n", encoding="utf-8")
        print(f"frozen: {a.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

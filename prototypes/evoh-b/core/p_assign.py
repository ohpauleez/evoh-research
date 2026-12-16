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

Routing (Tier A1): `load_frozen_manifest` and `resolve_task_splits` fail closed. A missing manifest
raises; learning arms refuse unknown tasks and every non-DEV task (or task with non-DEV ancestry);
forced-DEV addenda (`evoh.assignment_addendum/v1`, validated by `validate_addendum`) are the only way
to add tasks. Which manifest and addenda apply is configuration: `[paths].manifests` (the first entry is the
frozen manifest, the rest are its addenda; `configured_manifests`) unless a caller passes a manifest. The
`addendum-*.json` files next to a manifest always load with it.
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
    repository: str = ""  # the bundle's repository (grouping keys issue, revert and method links per repository)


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
                repository=str(row.get("repository") or ""),
            ))
    return pool, excluded


def build_manifest(pool: Sequence[PoolTask], secret: bytes, *, raf_holdout: int, raf_vault: int, fault_holdout: int,
                   fault_vault: int, excluded: Sequence[Mapping[str, Any]] = (), custody_mode: str = "detective") -> dict[str, Any]:
    by_id = {t.task_id: t for t in pool}
    cands = [TaskCandidate(task_id=t.task_id, repository=t.repository, presentation="hard", band=t.band or "unknown", timestamp=t.timestamp,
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


ADDENDUM_KIND = "evoh.assignment_addendum/v1"
# Forced-DEV rules added by the evoh-b plan (docs/evoh_prototypeB.md §0 "Data use": VEK, JVM1, CON1, JML1 and
# composed tasks join the manifest as forced-DEV addenda). They extend, never replace, the frozen manifest's
# own `rules.forced_dev`; HOLDOUT and VAULT can never change through them.
EVOH_B_FORCED_DEV = {
    "vek": "evoh-b §0: Verified Event Kernel tasks validate assessors against strong deterministic graders",
    "frontier": "evoh-b §0: capability-frontier tasks validate assessors against strong deterministic graders",
    "composed": "evoh-b Tier E: compositions of DEV primitives (all constituents DEV in the frozen manifest)",
}
UNLISTED_SOURCE = "unlisted"


class SplitRoutingError(ValueError):
    """Raised when a non-DEV (HOLDOUT/VAULT/PROSPECTIVE) task is routed to a learning arm (Tier A1)."""


class ManifestMissingError(SplitRoutingError):
    """Raised when the frozen manifest is missing: routing never silently falls back to 'everything is DEV'."""


class AddendumError(SplitRoutingError):
    """Raised when a manifest addendum violates the forced-DEV addendum rules."""


@dataclass(frozen=True)
class TaskSplitInfo:
    """Resolved assignment of one task.

    `group_id` is the real manifest group (or the addendum's group). `ancestry_group_ids` lists the
    constituent groups of a composed task: the task inherits their split and every one of them is
    carried into `ResolvedTaskSplits.group_splits()`, so routing and P1 ancestry checks see them.
    """

    task_id: str
    group_id: str
    split: SplitKind
    source: str
    band: str
    block_id: str
    ancestry_group_ids: tuple[str, ...] = ()
    addendum: str = ""
    cg_role: str = ""

    @property
    def lineage_group_ids(self) -> tuple[str, ...]:
        """The task's own group followed by every ancestry group (deduplicated, order kept)."""
        return tuple(dict.fromkeys((self.group_id, *self.ancestry_group_ids)))


class ResolvedTaskSplits(dict):
    """`task_id -> TaskSplitInfo` (a `dict`, so existing callers keep working) with group helpers.

    - `group_ids()`: `task_id -> group_id` (the real manifest/addendum group, never a synthetic one);
    - `group_splits()`: `group_id -> SplitKind` over every task group AND every ancestry group, the
      mapping `KnowledgeStore(group_splits=...)` and P1 ancestry checks expect;
    - `ancestry()`: `task_id -> lineage group ids` (own group first).
    """

    def group_ids(self) -> dict[str, str]:
        return {tid: info.group_id for tid, info in self.items()}

    def group_splits(self) -> dict[str, SplitKind]:
        out: dict[str, SplitKind] = {}
        for info in self.values():
            for gid in info.lineage_group_ids:
                out[gid] = info.split
        return out

    def ancestry(self) -> dict[str, tuple[str, ...]]:
        return {tid: info.lineage_group_ids for tid, info in self.items()}


def configured_manifests(cfg: Any = None) -> tuple[Path | None, tuple[Path, ...]]:
    """The frozen manifest and its addenda from a configuration's `[paths].manifests` (the first entry is the
    manifest). `cfg` defaults to `config.load_config()` (honours `EVOH_CONFIG` and `EVOH_ISOLATED_CONFIG`)."""
    if cfg is None:
        from .config import load_config

        cfg = load_config()
    entries = [Path(str(p)) for p in (cfg.section("paths").get("manifests") or ()) if str(p)]
    return (entries[0], tuple(entries[1:])) if entries else (None, ())


def default_manifest_path() -> Path:
    """The configured frozen manifest; `ManifestMissingError` when none is configured (no implicit manifest)."""
    mpath, _ = configured_manifests()
    if mpath is None:
        raise ManifestMissingError(
            "no frozen assignment manifest configured: pass one explicitly (--manifest) or list it first in "
            "[paths].manifests of the configuration (--config / EVOH_CONFIG); split routing fails closed"
        )
    return mpath


def _read_manifest(mpath: Path) -> dict[str, Any]:
    if not mpath.is_file():
        raise ManifestMissingError(
            f"frozen assignment manifest not found: {mpath}; split routing fails closed (no implicit DEV)"
        )
    raw = json.loads(mpath.read_text(encoding="utf-8"))
    if raw.get("kind") == ADDENDUM_KIND:
        raise ManifestMissingError(f"{mpath} is an addendum, not a frozen manifest")
    if not raw.get("assignments") or not raw.get("manifest_sha256"):
        raise ManifestMissingError(f"{mpath} is not a frozen manifest (missing assignments or manifest_sha256)")
    return raw


def default_addenda_paths(manifest_path: Path | None = None) -> list[Path]:
    """Addenda loaded by default: `addendum-*.json` next to the manifest, plus the configured addenda
    (`[paths].manifests[1:]`) when the manifest is the configured one (they name its SHA-256)."""
    configured, extra = configured_manifests()
    mpath = Path(manifest_path) if manifest_path is not None else default_manifest_path()
    paths = sorted(mpath.parent.glob("addendum-*.json")) if mpath.parent.is_dir() else []
    if configured is not None and mpath.resolve() == configured.resolve():
        paths += [p for p in extra if all(p.resolve() != q.resolve() for q in paths)]
    return paths


def validate_addendum(
    addendum: Mapping[str, Any],
    manifest: Mapping[str, Any],
    *,
    known_tasks: set[str] | None = None,
    group_splits: Mapping[str, SplitKind] | None = None,
    name: str = "addendum",
) -> list[dict[str, Any]]:
    """Validate one addendum against the frozen manifest; returns its rows. Raises `AddendumError`.

    Rules (the frozen manifest's addendum rules, `p_studies.dev_task_ids`, plus ancestry):
    - `kind` is `evoh.assignment_addendum/v1` and `base_manifest_sha256` names the frozen manifest;
    - every row is DEV, under a forced-DEV rule: the manifest's `rules.forced_dev` or `EVOH_B_FORCED_DEV`;
    - task ids are new: never a task the manifest assigns or excludes, never one an earlier addendum added;
    - group ids are new (an addendum cannot attach a task to an existing, possibly held-out, group);
    - `ancestry_group_ids` (composed tasks) must all be known groups whose split is DEV.
    """
    if addendum.get("kind") != ADDENDUM_KIND:
        raise AddendumError(f"{name}: kind {addendum.get('kind')!r} != {ADDENDUM_KIND!r}")
    if addendum.get("base_manifest_sha256") != manifest.get("manifest_sha256"):
        raise AddendumError(
            f"{name}: not an addendum of the frozen manifest {str(manifest.get('manifest_sha256'))[:12]}"
        )
    allowed_rules = set((manifest.get("rules") or {}).get("forced_dev") or {}) | set(EVOH_B_FORCED_DEV)
    known = set(known_tasks) if known_tasks is not None else set()
    if known_tasks is None:
        known = {str(t) for a in manifest.get("assignments") or () for t in a.get("task_ids") or ()}
        known |= {str(e["task_id"]) if isinstance(e, Mapping) else str(e) for e in manifest.get("excluded") or ()}
    gsplits = dict(group_splits) if group_splits is not None else {
        str(a["group_id"]): SplitKind(str(a["split"])) for a in manifest.get("assignments") or ()
    }
    rows = list(addendum.get("assignments") or ())
    if not rows:
        raise AddendumError(f"{name}: no assignments")
    seen: set[str] = set()
    for row in rows:
        ids = [str(t) for t in row.get("task_ids") or ()]
        if not ids:
            raise AddendumError(f"{name}: row without task_ids")
        if str(row.get("split")) != SplitKind.DEV.value:
            raise AddendumError(f"{name}: addenda are forced-DEV only, got split {row.get('split')!r} for {ids}")
        if str(row.get("source")) not in allowed_rules:
            raise AddendumError(f"{name}: source {row.get('source')!r} is not a forced-DEV rule {sorted(allowed_rules)}")
        clash = (set(ids) & known) | (set(ids) & seen)
        if clash:
            raise AddendumError(f"{name}: an addendum may only add new tasks; already assigned: {sorted(clash)[:3]}")
        gid = str(row.get("group_id") or "")
        if not gid or gid in gsplits:
            raise AddendumError(f"{name}: group id {gid!r} must be new (cannot join an existing group)")
        for anc in row.get("ancestry_group_ids") or ():
            sp = gsplits.get(str(anc))
            if sp is None:
                raise AddendumError(f"{name}: ancestry group {anc!r} of {ids} is unknown to the manifest")
            if sp != SplitKind.DEV:
                raise AddendumError(
                    f"{name}: ancestry group {anc!r} of {ids} is {sp.value}; only DEV ancestry may enter a DEV addendum"
                )
        seen |= set(ids)
    return rows


def load_frozen_manifest(
    manifest_path: Path | None = None,
    *,
    addenda: Sequence[Path] = (),
    auto_addenda: bool = True,
) -> dict[str, TaskSplitInfo]:
    """Load the frozen manifest plus forced-DEV addenda into a `task_id -> TaskSplitInfo` index.

    Raises `ManifestMissingError` when the manifest is missing (never returns an empty index) and
    `AddendumError` when an addendum breaks the rules of `validate_addendum`. With `auto_addenda`,
    `default_addenda_paths(manifest_path)` are loaded too (incl. the configured addenda when the manifest is the
    configured one). Addenda only add new forced-DEV tasks; they never reclassify a frozen task.
    """
    mpath = Path(manifest_path) if manifest_path is not None else default_manifest_path()
    raw = _read_manifest(mpath)
    index: dict[str, TaskSplitInfo] = {}
    group_splits: dict[str, SplitKind] = {}
    for row in raw.get("assignments") or ():
        gid = str(row["group_id"])
        split = SplitKind(str(row["split"]))
        group_splits[gid] = split
        source = str(row.get("source") or "unknown")
        band = str(row.get("band") or "unknown")
        rep_time = str(row.get("representative_time") or "")
        block_id = str(row.get("block_id") or (rep_time[:7] if len(rep_time) >= 7 else "dev-block"))
        for tid in row.get("task_ids") or ():
            index[str(tid)] = TaskSplitInfo(
                task_id=str(tid),
                group_id=gid,
                split=split,
                source=source,
                band=band,
                block_id=block_id,
            )
    known = set(index) | {
        str(e["task_id"]) if isinstance(e, Mapping) else str(e) for e in raw.get("excluded") or ()
    }

    addenda_paths = [Path(p) for p in addenda]
    if auto_addenda:
        for ap in default_addenda_paths(mpath):
            if all(ap.resolve() != p.resolve() for p in addenda_paths):
                addenda_paths.append(ap)

    for ap in addenda_paths:
        if not ap.is_file():
            raise AddendumError(f"addendum not found: {ap}")
        ad = json.loads(ap.read_text(encoding="utf-8"))
        rows = validate_addendum(ad, raw, known_tasks=known, group_splits=group_splits, name=ap.name)
        for row in rows:
            ids = [str(t) for t in row["task_ids"]]
            gid = str(row["group_id"])
            group_splits[gid] = SplitKind.DEV
            for tid in ids:
                index[tid] = TaskSplitInfo(
                    task_id=tid,
                    group_id=gid,
                    split=SplitKind.DEV,
                    source=str(row["source"]),
                    band=str(row.get("band") or "unknown"),
                    block_id=str(row.get("block_id") or ap.stem),
                    ancestry_group_ids=tuple(str(g) for g in row.get("ancestry_group_ids") or ()),
                    addendum=ap.name,
                    cg_role=str(row.get("cg_role") or ""),
                )
            known |= set(ids)
    return index


def resolve_task_splits(
    task_ids: Sequence[str],
    *,
    manifest_path: Path | None = None,
    addenda: Sequence[Path] = (),
    learning_arm: bool = True,
    strict_unknown: bool | None = None,
    auto_addenda: bool = True,
) -> ResolvedTaskSplits:
    """Resolve the real `(group_id, split, block_id, ancestry)` of each task (Tier A1). Fails closed.

    Returns a `ResolvedTaskSplits` (a `dict[str, TaskSplitInfo]` with `group_ids()`,
    `group_splits()` and `ancestry()`).

    - A missing manifest raises `ManifestMissingError`.
    - Unknown task ids raise `SplitRoutingError` when `strict_unknown` is true; it defaults to
      `learning_arm`, so learning arms can never run a task the manifest (plus forced-DEV addenda)
      does not list. Forced-DEV addenda are the only way to add tasks. A non-learning arm that passes
      `strict_unknown=False` gets the unlisted task as split PROSPECTIVE (the most restrictive class),
      never as DEV.
    - Learning arms refuse every task whose split, or any ancestry group's split, is not DEV.
    """
    strict = learning_arm if strict_unknown is None else bool(strict_unknown)
    if learning_arm and not strict:
        raise SplitRoutingError("learning arms always resolve unknown tasks strictly (Tier A1)")
    index = load_frozen_manifest(manifest_path, addenda=addenda, auto_addenda=auto_addenda)
    resolved = ResolvedTaskSplits()
    for tid in task_ids:
        info = index.get(tid)
        if info is None:
            if strict:
                raise SplitRoutingError(
                    f"task {tid!r} is not in the frozen manifest or a forced-DEV addendum; refused (Tier A1)"
                )
            info = TaskSplitInfo(
                task_id=tid,
                group_id=f"unlisted:{tid}",
                split=SplitKind.PROSPECTIVE,
                source=UNLISTED_SOURCE,
                band="unknown",
                block_id="unlisted",
            )
        if learning_arm and info.split != SplitKind.DEV:
            raise SplitRoutingError(
                f"Tier A1 violation: task {tid!r} belongs to split {info.split.value} "
                f"(group {info.group_id}) and is refused for learning arms"
            )
        resolved[tid] = info
    return resolved


def build_forced_dev_addendum(
    rows: Sequence[Mapping[str, Any]],
    *,
    manifest_path: Path | None = None,
    created: str,
    note: str,
    rule: str = "evoh-b.forced_dev",
    replaces: Path | None = None,
) -> dict[str, Any]:
    """Build (and validate) an `evoh.assignment_addendum/v1` document for the given rows.

    Each row needs `group_id`, `task_ids`, `source` (a forced-DEV rule) and may carry `band`,
    `ancestry_group_ids`, `cg_role` and `reason`. `split` is always DEV. The document is validated
    against the frozen manifest and every other default addendum (`replaces` names a previous version
    of this addendum that is being rewritten and therefore not counted).
    """
    mpath = Path(manifest_path) if manifest_path is not None else default_manifest_path()
    manifest = _read_manifest(mpath)
    out_rows = []
    for r in rows:
        src = str(r["source"])
        row = {
            "group_id": str(r["group_id"]),
            "source": src,
            "band": r.get("band"),
            "task_ids": [str(t) for t in r["task_ids"]],
            "split": SplitKind.DEV.value,
            "reason": str(r.get("reason") or f"forced DEV: {EVOH_B_FORCED_DEV.get(src, src)}"),
        }
        if r.get("ancestry_group_ids"):
            row["ancestry_group_ids"] = [str(g) for g in r["ancestry_group_ids"]]
        if r.get("cg_role"):
            row["cg_role"] = str(r["cg_role"])
        out_rows.append(row)
    doc = {
        "kind": ADDENDUM_KIND,
        "base_manifest_sha256": manifest["manifest_sha256"],
        "created": created,
        "rule": rule,
        "rules": {k: EVOH_B_FORCED_DEV[k] for k in sorted({r["source"] for r in out_rows}) if k in EVOH_B_FORCED_DEV},
        "note": note,
        "assignments": out_rows,
    }
    # Validate against the manifest plus every default addendum except a previous version of this one.
    known = {str(t) for a in manifest["assignments"] for t in a["task_ids"]}
    known |= {str(e["task_id"]) if isinstance(e, Mapping) else str(e) for e in manifest.get("excluded") or ()}
    gsplits = {str(a["group_id"]): SplitKind(str(a["split"])) for a in manifest["assignments"]}
    for ap in default_addenda_paths(mpath):
        if replaces is not None and ap.resolve() == Path(replaces).resolve():
            continue
        prior = json.loads(ap.read_text(encoding="utf-8"))
        for row in validate_addendum(prior, manifest, known_tasks=known, group_splits=gsplits, name=ap.name):
            known |= {str(t) for t in row["task_ids"]}
            gsplits[str(row["group_id"])] = SplitKind.DEV
    validate_addendum(doc, manifest, known_tasks=known, group_splits=gsplits, name="new addendum")
    return doc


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

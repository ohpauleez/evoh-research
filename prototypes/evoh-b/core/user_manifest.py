"""Split manifests for task supply: standalone user manifests and the merged routing index over several manifests.

A **user manifest** (`evoh task manifest init|add`) is a frozen-manifest-compatible file for one's own tasks:
every task is DEV and in its own group unless a group is named. It carries `kind: evoh.user_manifest/v1`.

`load_split_index(paths)` merges any number of manifests into one `task_id -> TaskSplitInfo` index:
- a P-track frozen manifest (`assignments` + `manifest_sha256`) with the forced-DEV addenda among `paths` that name
  it (`base_manifest_sha256`); addenda are never discovered implicitly;
- user manifests.
Conflicting assignments are refused: one group with two splits, and one task listed by two documents with any
difference in split, group, composite role (`cg_role`), ancestry, source or `learning_eligible` (a later document can
never relabel a task, e.g. turn a protected composite into pilot-development material). Every document listing a task
is recorded (`SplitIndex.origins`). Routing only needs task ids, so a stream decides a task's split before it opens any
file of the task's bundle.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from .p_assign import ADDENDUM_KIND, ManifestMissingError, SplitRoutingError, TaskSplitInfo, load_frozen_manifest
from .records import SplitKind

USER_MANIFEST_KIND = "evoh.user_manifest/v1"
USER_SOURCE = "user"


class ManifestConflictError(SplitRoutingError):
    """Two manifests assign one task (or one group) differently."""


def default_group_id(task_id: str) -> str:
    return f"grp-{hashlib.sha256(task_id.encode('utf-8')).hexdigest()[:12]}"


def _seal(body: dict[str, Any]) -> dict[str, Any]:
    body = {k: v for k, v in body.items() if k != "manifest_sha256"}
    body["manifest_sha256"] = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
    return body


def new_user_manifest(*, protocol_id: str = "evoh-user-tasks") -> dict[str, Any]:
    return _seal({
        "kind": USER_MANIFEST_KIND,
        "protocol_id": protocol_id,
        "secret_sha256": "0" * 64,
        "custody_mode": "user",
        "rules": {"all_dev": "user tasks: every task is DEV (no held-out split)"},
        "counts": {},
        "assignments": [],
        "excluded": [],
    })


def write_manifest(path: Path, doc: Mapping[str, Any]) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(dict(doc), indent=1) + "\n", encoding="utf-8")
    return p


def init_user_manifest(path: Path, *, force: bool = False) -> Path:
    p = Path(path)
    if p.exists() and not force:
        raise FileExistsError(f"{p} exists; refusing to overwrite a manifest")
    return write_manifest(p, new_user_manifest())


def _task_time_iso(task_dir: Path) -> str:
    """A user task's representative time: `validation_summary.fix_timestamp`, else `timestamp`, from its
    `task_meta.json` when there is one (user tasks are DEV, so reading them is allowed)."""
    meta = Path(task_dir) / "task_meta.json"
    if meta.is_file():
        m = json.loads(meta.read_text(encoding="utf-8"))
        ts = (m.get("validation_summary") or {}).get("fix_timestamp") or m.get("timestamp")
        if ts:
            return str(ts)
    return ""


def add_dev_tasks(path: Path, task_dirs: Sequence[Path], *, group: str | None = None) -> dict[str, Any]:
    """Add task directories (their names are the task ids) to a user manifest as DEV; one group per task unless
    `group` is given. Re-adding a task to the same group is a no-op; moving it to another group is refused."""
    p = Path(path)
    doc = json.loads(p.read_text(encoding="utf-8"))
    if doc.get("kind") != USER_MANIFEST_KIND:
        raise ValueError(f"{p} is not a user manifest ({USER_MANIFEST_KIND}); P-track manifests are frozen")
    rows: list[dict[str, Any]] = list(doc.get("assignments") or ())
    by_task = {str(t): r for r in rows for t in r.get("task_ids") or ()}
    added, unchanged = [], []
    for d in task_dirs:
        d = Path(d)
        if not d.is_dir():
            raise FileNotFoundError(f"task directory {d} does not exist")
        tid = d.name
        gid = group or default_group_id(tid)
        if tid in by_task:
            if str(by_task[tid]["group_id"]) != gid:
                raise ManifestConflictError(f"{tid} is already in group {by_task[tid]['group_id']}, not {gid}")
            unchanged.append(tid)
            continue
        row = next((r for r in rows if str(r["group_id"]) == gid), None)
        iso = _task_time_iso(d)
        if row is None:
            row = {"group_id": gid, "source": USER_SOURCE, "band": "unknown", "task_ids": [],
                   "representative_time": iso or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                   "split": SplitKind.DEV.value, "reason": "user task"}
            rows.append(row)
        row["task_ids"] = sorted({*row["task_ids"], tid})
        by_task[tid] = row
        added.append(tid)
    doc["assignments"] = rows
    doc["counts"] = {"DEV": sum(len(r["task_ids"]) for r in rows)}
    write_manifest(p, _seal(doc))
    return {"manifest": str(p), "added": added, "unchanged": unchanged, "tasks": len(by_task)}


# ── merged routing index ─────────────────────────────────────────────────────────────────────


@dataclass
class SplitIndex:
    """`task_id -> TaskSplitInfo` merged from several manifests, plus screen exclusions and the sources used."""

    infos: dict[str, TaskSplitInfo] = field(default_factory=dict)
    excluded: dict[str, str] = field(default_factory=dict)  # task_id -> reason (screen exclusions)
    origin: dict[str, str] = field(default_factory=dict)  # task_id -> the first document listing it
    sources: tuple[str, ...] = ()
    origins: dict[str, tuple[str, ...]] = field(default_factory=dict)  # task_id -> every document listing it (agreeing)
    learning_eligible: dict[str, bool | None] = field(default_factory=dict)  # task_id -> its rows' flag (None: absent)

    def get(self, task_id: str) -> TaskSplitInfo | None:
        return self.infos.get(task_id)

    def own_group_splits(self) -> dict[str, SplitKind]:
        """`group_id -> split` of every task's own group (never an ancestry group's inherited split)."""
        return {info.group_id: info.split for info in self.infos.values()}

    def group_splits(self) -> dict[str, SplitKind]:
        out: dict[str, SplitKind] = {}
        for info in self.infos.values():
            for gid in info.lineage_group_ids:
                out[gid] = info.split
        return out


def _read(path: Path) -> dict[str, Any]:
    p = Path(path)
    if not p.is_file():
        raise ManifestMissingError(f"split manifest not found: {p}; routing fails closed (no implicit DEV)")
    return json.loads(p.read_text(encoding="utf-8"))


def _user_infos(doc: Mapping[str, Any]) -> dict[str, TaskSplitInfo]:
    out: dict[str, TaskSplitInfo] = {}
    for row in doc.get("assignments") or ():
        rep = str(row.get("representative_time") or "")
        for tid in row.get("task_ids") or ():
            out[str(tid)] = TaskSplitInfo(task_id=str(tid), group_id=str(row["group_id"]), split=SplitKind(str(row["split"])),
                                          source=str(row.get("source") or USER_SOURCE), band=str(row.get("band") or "unknown"),
                                          block_id=str(row.get("block_id") or (rep[:7] if len(rep) >= 7 else "user")))
    return out


def _row_flags(doc: Mapping[str, Any]) -> dict[str, bool | None]:
    """`task_id -> learning_eligible` of a document's assignment rows (None when a row does not say)."""
    out: dict[str, bool | None] = {}
    for row in doc.get("assignments") or ():
        flag = row.get("learning_eligible") if isinstance(row, Mapping) else None
        for tid in (row.get("task_ids") or ()) if isinstance(row, Mapping) else ():
            out[str(tid)] = flag if isinstance(flag, bool) else None
    return out


def _listing(info: TaskSplitInfo, learning_eligible: bool | None) -> dict[str, Any]:
    """What a document says about a task; two documents must say the same."""
    return {"split": info.split.value, "group_id": info.group_id, "cg_role": info.cg_role or "",
            "ancestry_group_ids": tuple(sorted(set(info.ancestry_group_ids))), "source": info.source,
            "learning_eligible": learning_eligible}


def load_split_index(paths: Iterable[Path]) -> SplitIndex:
    """Merge frozen manifests, their forced-DEV addenda and user manifests (see the module docstring)."""
    docs = [(Path(p), _read(Path(p))) for p in dict.fromkeys(Path(x) for x in paths)]
    if not docs:
        raise ManifestMissingError("no split manifests given; routing fails closed (no implicit DEV)")
    addenda = [(p, d) for p, d in docs if d.get("kind") == ADDENDUM_KIND]
    manifests = [(p, d) for p, d in docs if d.get("kind") != ADDENDUM_KIND]
    shas = {str(d.get("manifest_sha256")): p for p, d in manifests}
    for p, d in addenda:
        if str(d.get("base_manifest_sha256")) not in shas:
            raise ManifestMissingError(f"addendum {p} extends manifest {str(d.get('base_manifest_sha256'))[:12]}, "
                                       "which is not among the given manifests")
    index = SplitIndex(sources=tuple(str(p.resolve()) for p, _ in docs))
    group_split: dict[str, tuple[SplitKind, str]] = {}
    for p, d in manifests:
        flags, doc_of = _row_flags(d), {}  # task -> learning_eligible / the document (manifest or addendum) listing it
        if d.get("kind") == USER_MANIFEST_KIND:
            infos = _user_infos(d)
        else:
            mine = [ap for ap, ad in addenda if str(ad.get("base_manifest_sha256")) == str(d.get("manifest_sha256"))]
            infos = load_frozen_manifest(p, addenda=mine, auto_addenda=False)
            for ap, ad in addenda:
                if ap in mine:
                    add_flags = _row_flags(ad)
                    flags.update(add_flags)
                    doc_of.update(dict.fromkeys(add_flags, ap))
        for e in d.get("excluded") or ():
            tid = str(e["task_id"]) if isinstance(e, Mapping) else str(e)
            reason = str(e.get("reason") or "excluded") if isinstance(e, Mapping) else "excluded"
            index.excluded.setdefault(tid, reason)
        for tid, info in infos.items():
            prev = index.infos.get(tid)
            here = str(doc_of.get(tid, p))
            if prev is not None:
                old, new = _listing(prev, index.learning_eligible.get(tid)), _listing(info, flags.get(tid))
                diff = sorted(k for k in old if old[k] != new[k])
                if diff:
                    raise ManifestConflictError(
                        f"task {tid} is listed differently by {index.origin[tid]} and {here} ({', '.join(diff)}: "
                        f"{[old[k] for k in diff]} vs {[new[k] for k in diff]}); refusing conflicting manifests (a later "
                        "document never relabels a task)")
            for gid in info.lineage_group_ids:
                seen = group_split.get(gid)
                split = info.split if gid == info.group_id else None
                if seen is not None and split is not None and seen[0] != split:
                    raise ManifestConflictError(f"group {gid} is {seen[0].value} ({seen[1]}) and {split.value} ({p}); "
                                                "refusing conflicting manifests")
                if split is not None:
                    group_split.setdefault(gid, (split, str(p)))
            index.infos[tid] = info
            index.origin.setdefault(tid, here)
            index.origins[tid] = (*index.origins.get(tid, ()), here)
            index.learning_eligible[tid] = flags.get(tid)
    return index

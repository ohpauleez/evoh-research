"""Deduplicated run registry across recorded studies and calibrations (evoh-b Tier A13).

Identity. Every physical run is keyed by its identity tuple `(task_id, group_id, run_ref,
artifact_sha256)` (`RegistryEntry.identity_tuple`; `canonical_key` is that tuple joined with `|`):

- `task_id`/`group_id`: the task and its real manifest group (`p_assign`; tasks the manifest excludes
  are split `EXCLUDED`, tasks it does not list at all `UNLISTED`; neither is ever DEV);
- `run_ref`: the physical run, `<study>::<arm dir>::<run id>`. Run ids are reused across arms (the live
  pilot's `h2_adapted` and `h2_code_faithful` both have `-inv1/-dom1/-c1`) and across studies (every
  calibration study has `<task>-stock-r0`), so the run id alone is not an identity;
- `artifact_sha256`: SHA-256 of the run's `workspace.patch` (from the study's `ARCHIVE.json`, else the
  file itself). The empty-patch hash marks an empty diff (`empty_diff`).

Sources: the evoh-a pilot studies (`ARCHIVE.json` + report labels), the P-track studies
(`progress.jsonl`), the Phase 4b pilot and the T1 calibration rows (`p3/calibration/rows.jsonl`,
re-run workers merged from `rows_rerun.jsonl`). A calibration row joins the physical run with the same
identity tuple. Report labels join a run by (study, arm dir, run id), never by run id alone.

Collisions are counted before merging: a collision between two sources is an expected cross-source
merge (a calibration row onto its study run); a collision within one source is a duplicate
(`duplicate_keys`), which the source reports never contain.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import hashlib
import json
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

from .p_assign import DEFAULT_MANIFEST_PATH, load_frozen_manifest
from .records import SplitKind

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_EVOH_A_PILOT_DIR = REPO_ROOT / "work" / "evoh-a-pilot"
DEFAULT_P_TRACK_DIR = REPO_ROOT / "work" / "evoh-p-track"
EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()
SPLIT_EXCLUDED = "EXCLUDED"
SPLIT_UNLISTED = "UNLISTED"

SOURCE_ARCHIVE = "study-archive"
SOURCE_PROGRESS = "study-progress"
SOURCE_P3 = "p3-calibration"


def arm_dir_of(rel_run_dir: str, task_id: str = "") -> str:
    """Normalized arm directory of a run: the run dir without the run id, `runs`/`tasks` segments and
    task-id segments (`h2_adapted/runs/<id>` -> `h2_adapted`; `runs/stock/r0/<task>/runs/<id>` ->
    `stock/r0`; `tasks/<task>/opus/h2/runs/<id>` -> `opus/h2`; `calibration/<task>/<id>` -> `calibration`)."""
    parts = [p for p in Path(rel_run_dir.strip("/")).parts[:-1]]
    keep = [p for p in parts if p not in ("runs", "tasks") and p != task_id and not re.match(r"^gson-[a-z0-9-]+$", p)]
    return "/".join(keep) or "."


def run_ref(study: str, arm_dir: str, run_id: str) -> str:
    return f"{study}::{arm_dir}::{run_id}"


def _infer_task_id(run_id: str, run_dir: str = "") -> str:
    for part in Path(run_dir).parts:
        if part.startswith(("gson-", "vek-")) and not any(
            part.endswith(s) for s in ("-1", "-2", "-3", "-base1", "-base2", "-c1", "-inv1", "-dom1")
        ):
            return part
    m = re.match(r"^(gson-(?:fault-|logprof-|raf-)?[0-9a-f]{6,12}|gson-logprof-[a-z0-9_-]+)", run_id)
    if m:
        return m.group(1)
    return run_id.split("-")[0]


@dataclass
class RegistryEntry:
    """One deduplicated physical run with its task/group/split, artifact hash, labels, and signals."""

    canonical_key: str
    task_id: str
    group_id: str
    split: str  # DEV | HOLDOUT | VAULT | PROSPECTIVE | EXCLUDED | UNLISTED
    run_id: str
    artifact_sha256: str = ""
    run_ref: str = ""
    primary_study: str = ""
    source_studies: list[str] = field(default_factory=list)
    source_kinds: list[str] = field(default_factory=list)
    arm: str = ""
    arm_dir: str = ""
    replicate: int = 0
    ok: bool | None = None
    delivered: bool | None = None
    t0_passed: bool | None = None
    hidden_passed: bool | None = None
    f2p_fraction: float | None = None
    p2p_regressions: int | None = None
    full_pass: bool | None = None
    cost_usd: float | None = None
    wall_s: float | None = None
    steps: int | None = None
    empty_diff: bool = False
    calibration_label: dict[str, Any] | None = None  # the T1 calibration row's own label (if any)
    signals: dict[str, dict[str, Any]] = field(default_factory=dict)
    purchases: list[dict[str, Any]] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    def identity_tuple(self) -> tuple[str, str, str, str]:
        return (self.task_id, self.group_id, self.run_ref or self.run_id, self.artifact_sha256)

    @property
    def in_t1_calibration(self) -> bool:
        return SOURCE_P3 in self.source_kinds

    @property
    def calibration_eligible(self) -> bool:
        """In the T1 calibration corpus as the source report counts it: a non-empty diff and a label."""
        lab = self.calibration_label or {}
        return self.in_t1_calibration and not self.empty_diff and lab.get("hidden_passed") is not None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "RegistryEntry":
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        kw = {k: v for k, v in d.items() if k in known}
        kw.setdefault("source_studies", [])
        kw.setdefault("source_kinds", [])
        return cls(**kw)


def identity_key(identity: tuple[str, str, str, str]) -> str:
    return "|".join(identity)


class RunRegistry:
    """In-memory and JSONL-serializable deduplicated run registry (Tier A13)."""

    def __init__(self, entries: Sequence[RegistryEntry] = ()) -> None:
        self._by_key: dict[str, RegistryEntry] = {}
        self.collisions: list[dict[str, Any]] = []
        self.unmatched: list[dict[str, Any]] = []
        self.label_joins: dict[str, int] = {"matched": 0, "unlabelled": 0, "ambiguous": 0}
        for e in entries:
            self.upsert(e)

    def __len__(self) -> int:
        return len(self._by_key)

    def entries(self) -> list[RegistryEntry]:
        return [self._by_key[k] for k in sorted(self._by_key)]

    def get(self, key: str | tuple[str, str, str, str]) -> RegistryEntry | None:
        return self._by_key.get(identity_key(key) if isinstance(key, tuple) else key)

    def find(self, *, run_ref: str | None = None, run_id: str | None = None, study: str | None = None) -> list[RegistryEntry]:
        return [
            e
            for e in self.entries()
            if (run_ref is None or e.run_ref == run_ref)
            and (run_id is None or e.run_id == run_id)
            and (study is None or e.primary_study == study)
        ]

    def upsert(self, entry: RegistryEntry) -> RegistryEntry:
        """Insert or merge by identity tuple. Every collision is recorded BEFORE merging."""
        key = identity_key(entry.identity_tuple())
        entry.canonical_key = key
        existing = self._by_key.get(key)
        if existing is None:
            self._by_key[key] = entry
            return entry
        incoming_kinds = set(entry.source_kinds)
        self.collisions.append(
            {
                "key": key,
                "existing_kinds": list(existing.source_kinds),
                "incoming_kinds": list(entry.source_kinds),
                "same_source": bool(incoming_kinds & set(existing.source_kinds)),
            }
        )
        for st in entry.source_studies:
            if st not in existing.source_studies:
                existing.source_studies.append(st)
        for k in entry.source_kinds:
            if k not in existing.source_kinds:
                existing.source_kinds.append(k)
        if not existing.arm and entry.arm:
            existing.arm = entry.arm
        for attr in ("ok", "delivered", "t0_passed", "hidden_passed", "f2p_fraction", "p2p_regressions", "full_pass", "cost_usd", "wall_s", "steps"):
            if getattr(existing, attr) is None and getattr(entry, attr) is not None:
                setattr(existing, attr, getattr(entry, attr))
        existing.empty_diff = existing.empty_diff or entry.empty_diff
        if entry.calibration_label is not None:
            existing.calibration_label = entry.calibration_label
        if entry.signals:
            existing.signals.update(entry.signals)
        if entry.purchases and not existing.purchases:
            existing.purchases = list(entry.purchases)
        if entry.metadata:
            existing.metadata.update(entry.metadata)
        return existing

    def filter(
        self,
        *,
        study: str | None = None,
        split: str | SplitKind | None = None,
        has_signals: bool = False,
        t0_passed: bool | None = None,
        task_id: str | None = None,
    ) -> list[RegistryEntry]:
        split_s = split.value if isinstance(split, SplitKind) else split
        out: list[RegistryEntry] = []
        for e in self.entries():
            if study is not None and study not in e.source_studies and e.primary_study != study:
                continue
            if split_s is not None and e.split != split_s:
                continue
            if has_signals and not e.signals:
                continue
            if t0_passed is not None and e.t0_passed is not t0_passed:
                continue
            if task_id is not None and e.task_id != task_id:
                continue
            out.append(e)
        return out

    def calibration_corpus(self, *, eligible_only: bool = True) -> list[RegistryEntry]:
        """T1 calibration runs; `eligible_only` drops the empty-diff runs (the source report's 172)."""
        return [e for e in self.entries() if e.in_t1_calibration and (e.calibration_eligible or not eligible_only)]

    def summary(self) -> dict[str, Any]:
        entries = self.entries()
        by_source: dict[str, int] = {}
        by_primary: dict[str, int] = {}
        by_split: dict[str, int] = {}
        tasks: set[str] = set()
        groups: set[str] = set()
        for e in entries:
            tasks.add(e.task_id)
            groups.add(e.group_id)
            by_split[e.split] = by_split.get(e.split, 0) + 1
            if e.primary_study:
                by_primary[e.primary_study] = by_primary.get(e.primary_study, 0) + 1
            for s in e.source_studies:
                by_source[s] = by_source.get(s, 0) + 1
        raw_cal = self.calibration_corpus(eligible_only=False)
        eligible = [e for e in raw_cal if e.calibration_eligible]
        return {
            "total_unique_runs": len(entries),
            "unique_tasks": len(tasks),
            "unique_groups": len(groups),
            "runs_with_t1_signals": sum(1 for e in entries if e.signals),
            "t0_passed": sum(1 for e in entries if e.t0_passed is True),
            "hidden_passed": sum(1 for e in entries if e.hidden_passed is True),
            "empty_diff_runs": sum(1 for e in entries if e.empty_diff),
            "by_split": dict(sorted(by_split.items())),
            "by_primary_study": dict(sorted(by_primary.items())),
            "by_source_study": dict(sorted(by_source.items())),
            "collisions": len(self.collisions),
            "cross_source_merges": sum(1 for c in self.collisions if not c["same_source"]),
            "duplicate_keys": sum(1 for c in self.collisions if c["same_source"]),
            "unmatched_calibration_rows": len(self.unmatched),
            "label_joins": dict(self.label_joins),
            "t1_calibration": {
                "raw_rows": len(raw_cal),
                "empty_diff_rows": sum(1 for e in raw_cal if e.empty_diff),
                "eligible_rows": len(eligible),
                "eligible_t0_passed": sum(1 for e in eligible if (e.calibration_label or {}).get("t0_passed") is True),
                "eligible_by_split": {
                    s: sum(1 for e in eligible if e.split == s) for s in sorted({e.split for e in eligible})
                },
            },
        }

    def save(self, path: Path) -> Path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        lines = [json.dumps(e.to_dict(), sort_keys=True) for e in self.entries()]
        p.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        return p

    @classmethod
    def load(cls, path: Path) -> "RunRegistry":
        p = Path(path)
        if not p.is_file():
            return cls()
        entries = [RegistryEntry.from_dict(json.loads(line)) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]
        return cls(entries)


# ── Manifest lookups ─────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class _SplitLookup:
    index: Mapping[str, Any]
    excluded: frozenset[str]

    def __call__(self, task_id: str) -> tuple[str, str]:
        info = self.index.get(task_id)
        if info is not None:
            return info.group_id, info.split.value
        if task_id in self.excluded:
            return f"excluded:{task_id}", SPLIT_EXCLUDED
        return f"unlisted:{task_id}", SPLIT_UNLISTED


def _split_lookup(manifest_path: Path) -> _SplitLookup:
    index = load_frozen_manifest(manifest_path)
    raw = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    excluded = frozenset(str(e["task_id"]) if isinstance(e, Mapping) else str(e) for e in raw.get("excluded") or ())
    return _SplitLookup(index=index, excluded=excluded)


# ── Label joins ──────────────────────────────────────────────────────────────────────────────


def _label_rows(obj: Any, path: tuple[str, ...] = ()) -> list[tuple[tuple[str, ...], Mapping[str, Any]]]:
    out: list[tuple[tuple[str, ...], Mapping[str, Any]]] = []
    if isinstance(obj, Mapping):
        if isinstance(obj.get("run_id"), str) and ("hidden_passed" in obj or "t0_mandatory_passed" in obj):
            out.append((path, obj))
        for k, v in obj.items():
            out += _label_rows(v, (*path, str(k)))
    elif isinstance(obj, list):
        for item in obj:
            out += _label_rows(item, path)
    return out


def join_report_label(
    rows_by_run: Mapping[str, Sequence[tuple[tuple[str, ...], Mapping[str, Any]]]],
    *,
    arm_dir: str,
    run_id: str,
    rel_run_dir: str,
) -> tuple[Mapping[str, Any] | None, str]:
    """Pick the report row for (study, arm dir, run id): a row whose section names the arm dir (or
    whose recorded paths name the run dir); fall back to the run id only when it is unambiguous."""
    options = list(rows_by_run.get(run_id, ()))
    if not options:
        return None, "unlabelled"
    arm_parts = set(Path(arm_dir).parts) | ({Path(rel_run_dir).parts[0]} if rel_run_dir else set())
    by_section = [row for path, row in options if arm_parts & set(path)]
    by_path = [row for _, row in options if any(rel_run_dir and rel_run_dir in str(v) for v in row.values() if isinstance(v, str))]
    for cands in (by_section, by_path, [row for _, row in options]):
        distinct = {json.dumps(c, sort_keys=True, default=str) for c in cands}
        if len(distinct) == 1:
            return cands[0], "matched"
    return None, "ambiguous"


# ── Ingestion ────────────────────────────────────────────────────────────────────────────────


def _archive_index(study_dir: Path) -> dict[str, str]:
    """`rel run dir -> patch_sha256` from the study's `ARCHIVE.json` (verified rows only)."""
    out: dict[str, str] = {}
    p = Path(study_dir) / "ARCHIVE.json"
    if not p.is_file():
        return out
    for row in json.loads(p.read_text(encoding="utf-8")).get("runs") or ():
        if row.get("run_dir") and row.get("patch_sha256"):
            out[str(row["run_dir"]).strip("/")] = str(row["patch_sha256"])
    return out


def _artifact_for(study_dir: Path, rel_run_dir: str, index: Mapping[str, str]) -> str:
    sha = index.get(rel_run_dir.strip("/"))
    if sha:
        return sha
    patch = Path(study_dir) / rel_run_dir / "workspace.patch"
    return hashlib.sha256(patch.read_bytes()).hexdigest() if patch.is_file() else ""


def _ingest_evoh_a_pilot(reg: RunRegistry, pilot_dir: Path, split_of: _SplitLookup, studies: dict[str, Path]) -> None:
    if not pilot_dir.is_dir():
        return
    for study_dir in sorted(pilot_dir.iterdir()):
        arch_path = study_dir / "ARCHIVE.json"
        if not arch_path.is_file():
            continue
        study = study_dir.name
        studies[study] = study_dir
        arch = json.loads(arch_path.read_text(encoding="utf-8"))
        rows_by_run: dict[str, list[tuple[tuple[str, ...], Mapping[str, Any]]]] = {}
        for rname in ("report.json", "study_report.json"):
            rp = study_dir / rname
            if rp.is_file():
                for path, row in _label_rows(json.loads(rp.read_text(encoding="utf-8"))):
                    rows_by_run.setdefault(str(row["run_id"]), []).append(((rname, *path), row))
        for row in arch.get("runs") or ():
            run_id = str(row.get("run_id") or "")
            rel = str(row.get("run_dir") or "").strip("/")
            task_id = _infer_task_id(run_id, rel)
            gid, split = split_of(task_id)
            arm_dir = arm_dir_of(rel, task_id)
            lbl, how = join_report_label(rows_by_run, arm_dir=arm_dir, run_id=run_id, rel_run_dir=rel)
            reg.label_joins[how] += 1
            lbl = lbl or {}
            hid = lbl.get("hidden_passed")
            t0 = lbl.get("t0_mandatory_passed", lbl.get("t0_passed"))
            hdet = lbl.get("hidden") if isinstance(lbl.get("hidden"), Mapping) else {}
            artifact = str(row.get("patch_sha256") or "") or _artifact_for(study_dir, rel, {})
            reg.upsert(
                RegistryEntry(
                    canonical_key="",
                    task_id=task_id,
                    group_id=gid,
                    split=split,
                    run_id=run_id,
                    artifact_sha256=artifact,
                    run_ref=run_ref(study, arm_dir, run_id),
                    primary_study=study,
                    source_studies=[study, "evoh-a-pilot"],
                    source_kinds=[SOURCE_ARCHIVE],
                    arm=str(lbl.get("variant") or lbl.get("label") or arm_dir),
                    arm_dir=arm_dir,
                    ok=lbl.get("ok"),
                    delivered=lbl.get("delivered"),
                    t0_passed=t0,
                    hidden_passed=hid,
                    f2p_fraction=hdet.get("f2p_fraction"),
                    p2p_regressions=hdet.get("p2p_regressions"),
                    full_pass=(bool(t0) and bool(hid)) if (t0 is not None and hid is not None) else None,
                    cost_usd=lbl.get("cost_usd"),
                    wall_s=lbl.get("wall_seconds"),
                    steps=lbl.get("steps"),
                    empty_diff=artifact == EMPTY_SHA256,
                    metadata={"run_dir": rel, "label_join": how},
                )
            )


def _ingest_progress_study(
    reg: RunRegistry,
    study_name: str,
    study_dir: Path,
    split_of: _SplitLookup,
    *,
    tag: str,
    studies: dict[str, Path],
) -> None:
    prog = study_dir / "progress.jsonl"
    if not prog.is_file():
        return
    studies[study_name] = study_dir
    latest: dict[tuple[str, int, str], dict[str, Any]] = {}
    for line in prog.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        if r.get("status") == "done":
            latest[(str(r["arm"]), int(r["replicate"]), str(r["task_id"]))] = r
    index = _archive_index(study_dir)
    for (arm, rep, task_id), r in sorted(latest.items()):
        m = r.get("metrics") or {}
        run_id = str(m.get("run_id") or f"{task_id}-{arm}-r{rep}")
        gid, split = split_of(task_id)
        rel = f"runs/{arm}/r{rep}/{task_id}/runs/{run_id}"
        artifact = _artifact_for(study_dir, rel, index)
        arm_dir = arm_dir_of(rel, task_id)
        reg.upsert(
            RegistryEntry(
                canonical_key="",
                task_id=task_id,
                group_id=gid,
                split=split,
                run_id=run_id,
                artifact_sha256=artifact,
                run_ref=run_ref(study_name, arm_dir, run_id),
                primary_study=study_name,
                source_studies=[study_name, tag],
                source_kinds=[SOURCE_PROGRESS],
                arm=arm,
                arm_dir=arm_dir,
                replicate=rep,
                ok=r.get("ok"),
                delivered=m.get("delivered"),
                t0_passed=m.get("t0_passed"),
                hidden_passed=m.get("hidden_passed"),
                f2p_fraction=m.get("f2p_fraction"),
                p2p_regressions=m.get("p2p_regressions"),
                full_pass=m.get("full_pass"),
                cost_usd=r.get("cost_usd"),
                wall_s=r.get("wall_s"),
                steps=m.get("steps"),
                empty_diff=artifact == EMPTY_SHA256,
                metadata={
                    "run_dir": rel,
                    "block": r.get("block"),
                    "injected_ids": m.get("injected_ids"),
                    "recalled_ids": m.get("recalled_ids"),
                    "verbs": m.get("verbs"),
                    "rlm_calls": m.get("rlm_calls"),
                },
            )
        )


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not Path(path).is_file():
        return []
    return [json.loads(l) for l in Path(path).read_text(encoding="utf-8").splitlines() if l.strip()]


def merge_rerun_signals(rows: Sequence[Mapping[str, Any]], reruns: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """`t1_calibration.merge_reruns`: each re-run worker's signals replace that worker's in the row."""
    from .t1_calibration import merge_reruns

    return merge_reruns(rows, reruns)


def _ingest_p3_calibration(reg: RunRegistry, p3_dir: Path, split_of: _SplitLookup, studies: Mapping[str, Path]) -> None:
    rows = merge_rerun_signals(_read_jsonl(p3_dir / "rows.jsonl"), _read_jsonl(p3_dir / "rows_rerun.jsonl"))
    for row in rows:
        raw_key = str(row["key"])
        study, _, rel = raw_key.partition("/")
        task_id = str(row["task_id"])
        run_id = Path(rel).name
        arm_dir = arm_dir_of(rel, task_id)
        gid, split = split_of(task_id)
        study_dir = studies.get(study)
        artifact = _artifact_for(study_dir, rel, _archive_index(study_dir)) if study_dir is not None else ""
        lbl = dict(row.get("label") or {})
        sig_map: dict[str, dict[str, Any]] = {}
        for s in row.get("signals") or ():
            sk = str(s.get("signal_kind") or s.get("worker") or "unknown")
            sig_map[sk] = dict(s)
        entry = RegistryEntry(
            canonical_key="",
            task_id=task_id,
            group_id=gid,
            split=split,
            run_id=run_id,
            artifact_sha256=artifact,
            run_ref=run_ref(study, arm_dir, run_id),
            primary_study=study,
            source_studies=[study, "p3-calibration"],
            source_kinds=[SOURCE_P3],
            arm_dir=arm_dir,
            t0_passed=lbl.get("t0_passed"),
            hidden_passed=lbl.get("hidden_passed"),
            f2p_fraction=lbl.get("f2p_fraction"),
            p2p_regressions=lbl.get("p2p_regressions"),
            wall_s=row.get("wall_s"),
            empty_diff=artifact == EMPTY_SHA256,
            calibration_label=lbl,
            signals=sig_map,
            purchases=list(row.get("purchases") or ()),
            metadata={"calibration_key": raw_key},
        )
        if study_dir is None or reg.get(entry.identity_tuple()) is None:
            reg.unmatched.append({"key": raw_key, "artifact_sha256": artifact, "study_known": study_dir is not None})
        reg.upsert(entry)


def build_default_registry(
    *,
    evoh_a_pilot_dir: Path = DEFAULT_EVOH_A_PILOT_DIR,
    p_track_dir: Path = DEFAULT_P_TRACK_DIR,
    manifest_path: Path = DEFAULT_MANIFEST_PATH,
) -> RunRegistry:
    """Build the deduplicated registry from all recorded repository studies and calibrations."""
    split_of = _split_lookup(manifest_path)
    reg = RunRegistry()
    studies: dict[str, Path] = {}
    _ingest_evoh_a_pilot(reg, Path(evoh_a_pilot_dir), split_of, studies)

    studies_dir = Path(p_track_dir) / "studies"
    if studies_dir.is_dir():
        for st_dir in sorted(studies_dir.iterdir()):
            if st_dir.is_dir() and (st_dir / "progress.jsonl").is_file():
                tag = "p-track-calibration" if st_dir.name.startswith("calibration") else "p-track-phase4"
                _ingest_progress_study(reg, st_dir.name, st_dir, split_of, tag=tag, studies=studies)

    p4b_dir = Path(p_track_dir) / "p4b_pilot"
    if p4b_dir.is_dir():
        for st_dir in sorted(p4b_dir.iterdir()):
            if st_dir.is_dir() and (st_dir / "progress.jsonl").is_file():
                _ingest_progress_study(reg, f"p4b_pilot/{st_dir.name}", st_dir, split_of, tag="p4b-pilot", studies=studies)

    _ingest_p3_calibration(reg, Path(p_track_dir) / "p3" / "calibration", split_of, studies)
    return reg

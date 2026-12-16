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

Sources: explicit registry roots (`build_default_registry(roots=...)`, else the configuration's
`[paths].registry_roots`). In each root, by layout:
- archive studies: `<root>/<study>/ARCHIVE.json` with report labels (`report.json` / `study_report.json`),
  tagged with the root's name;
- progress studies: `<root>/<group>/<study>/progress.jsonl`, named `<study>` in a `studies/` group and
  `<group>/<study>` elsewhere, tagged `<root name>/<group>`;
- T1 calibration rows: `<root>/<group>/calibration/rows.jsonl` (re-run workers merged from `rows_rerun.jsonl`),
  read after every root's studies. A calibration row joins the physical run with the same identity tuple.
Report labels join a run by (study, arm dir, run id), never by run id alone. Splits come from the split manifests
merged as the stream merges them (`user_manifest.load_split_index`: frozen manifests, their forced-DEV addenda and
user manifests; conflicting splits are refused). Task ids are recognized from those manifests (assigned and
excluded tasks); `task_id_pattern` (a regular expression) recognizes ids of tasks no manifest lists.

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

from .records import SplitKind

REPO_ROOT = Path(__file__).resolve().parents[3]
EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()
SPLIT_EXCLUDED = "EXCLUDED"
SPLIT_UNLISTED = "UNLISTED"

SOURCE_ARCHIVE = "study-archive"
SOURCE_PROGRESS = "study-progress"
SOURCE_P3 = "p3-calibration"


def _is_task_segment(part: str, known: frozenset[str] | set[str], pattern: str | None) -> bool:
    return part in known or bool(pattern and re.fullmatch(pattern, part))


def arm_dir_of(rel_run_dir: str, task_id: str = "", *, known: frozenset[str] | set[str] = frozenset(),
               task_id_pattern: str | None = None) -> str:
    """Normalized arm directory of a run: the run dir without the run id, `runs`/`tasks` segments and
    task-id segments (`task_id`, a `known` task id, or a `task_id_pattern` match): `h2_adapted/runs/<id>` ->
    `h2_adapted`; `runs/stock/r0/<task>/runs/<id>` -> `stock/r0`; `tasks/<task>/opus/h2/runs/<id>` -> `opus/h2`;
    `calibration/<task>/<id>` -> `calibration`."""
    parts = [p for p in Path(rel_run_dir.strip("/")).parts[:-1]]
    keep = [p for p in parts if p not in ("runs", "tasks") and p != task_id and not _is_task_segment(p, known, task_id_pattern)]
    return "/".join(keep) or "."


def run_ref(study: str, arm_dir: str, run_id: str) -> str:
    return f"{study}::{arm_dir}::{run_id}"


def _infer_task_id(run_id: str, run_dir: str = "", *, known: frozenset[str] | set[str] = frozenset(),
                   task_id_pattern: str | None = None) -> str:
    """The task of a run: a run-dir segment that is a known task id (or matches `task_id_pattern`), else the
    longest known task id the run id starts with (`<task>-<label>`), else the pattern's match at the start of
    the run id, else the run id's first `-` field."""
    parts = Path(run_dir).parts
    for part in parts:
        if part in known:
            return part
    if task_id_pattern:
        for part in parts:
            if re.fullmatch(task_id_pattern, part):
                return part
    best = max((k for k in known if run_id == k or run_id.startswith(k + "-")), key=len, default=None)
    if best:
        return best
    if task_id_pattern:
        m = re.match(task_id_pattern, run_id)
        if m:
            return m.group(0)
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
    task_id_pattern: str | None = None
    known: frozenset[str] = frozenset()  # every task id the manifest (plus addenda) assigns or excludes

    def infer(self, run_id: str, run_dir: str = "") -> str:
        return _infer_task_id(run_id, run_dir, known=self.known, task_id_pattern=self.task_id_pattern)

    def arm_dir(self, rel_run_dir: str, task_id: str) -> str:
        return arm_dir_of(rel_run_dir, task_id, known=self.known, task_id_pattern=self.task_id_pattern)

    def __call__(self, task_id: str) -> tuple[str, str]:
        info = self.index.get(task_id)
        if info is not None:
            return info.group_id, info.split.value
        if task_id in self.excluded:
            return f"excluded:{task_id}", SPLIT_EXCLUDED
        return f"unlisted:{task_id}", SPLIT_UNLISTED


def _split_lookup(manifests: Sequence[Path], *, task_id_pattern: str | None = None) -> _SplitLookup:
    """The merged split index of `manifests` (`user_manifest.load_split_index`, as the stream routes tasks): any mix
    of frozen manifests, their forced-DEV addenda and user manifests; conflicting assignments are refused
    (`ManifestConflictError`), and an empty list fails closed (`ManifestMissingError`)."""
    from .user_manifest import load_split_index

    merged = load_split_index([Path(m) for m in manifests])
    excluded = frozenset(merged.excluded)
    return _SplitLookup(index=dict(merged.infos), excluded=excluded, task_id_pattern=task_id_pattern,
                        known=frozenset(merged.infos) | excluded)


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


def _ingest_archive_studies(reg: RunRegistry, root: Path, split_of: _SplitLookup, studies: dict[str, Path]) -> None:
    """`<root>/<study>/ARCHIVE.json` studies (not progress studies), tagged with the root's name."""
    if not root.is_dir():
        return
    for study_dir in sorted(root.iterdir()):
        arch_path = study_dir / "ARCHIVE.json"
        if not arch_path.is_file() or (study_dir / "progress.jsonl").is_file():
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
            task_id = split_of.infer(run_id, rel)
            gid, split = split_of(task_id)
            arm_dir = split_of.arm_dir(rel, task_id)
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
                    source_studies=[study, root.name],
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
        arm_dir = split_of.arm_dir(rel, task_id)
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
        arm_dir = split_of.arm_dir(rel, task_id)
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


def registry_roots_from_config(cfg: Any = None) -> list[Path]:
    """`[paths].registry_roots` of a configuration (`config.load_config()` by default)."""
    if cfg is None:
        from .config import load_config

        cfg = load_config()
    return [Path(str(r)) for r in cfg.section("paths").get("registry_roots") or () if str(r)]


def build_default_registry(
    *,
    roots: Sequence[Path] | None = None,
    manifest_paths: Sequence[Path] | None = None,
    manifest_path: Path | None = None,
    task_id_pattern: str | None = None,
    cfg: Any = None,
    evoh_a_pilot_dir: Path | None = None,
    p_track_dir: Path | None = None,
) -> RunRegistry:
    """Build the deduplicated registry from recorded studies and calibrations under `roots`.

    - `roots`: registry roots (see the module docs); default: the configuration's `[paths].registry_roots`
      (`evoh_a_pilot_dir` and `p_track_dir` are accepted as two more roots, for older callers).
    - `manifest_paths`: split manifests merged as the stream merges them (`user_manifest.load_split_index`): any
      mix of frozen manifests, their forced-DEV addenda and user manifests (`evoh task manifest init|add`);
      conflicting splits are refused. `manifest_path` alone is one frozen manifest with the addenda next to it
      (`p_assign.default_addenda_paths`). Default: the configuration's `[paths].manifests`.
    - `task_id_pattern`: a regular expression for task ids the manifest does not list.
    """
    from .p_assign import configured_manifests, default_addenda_paths

    explicit = [Path(r) for r in (roots or ())] + [Path(r) for r in (evoh_a_pilot_dir, p_track_dir) if r is not None]
    root_list = explicit if (roots is not None or evoh_a_pilot_dir is not None or p_track_dir is not None) else registry_roots_from_config(cfg)
    if manifest_paths:
        manifests = [Path(m) for m in manifest_paths]
    elif manifest_path is not None:
        manifests = [Path(manifest_path), *default_addenda_paths(Path(manifest_path))]
    else:
        conf, extra = configured_manifests(cfg)
        manifests = [conf, *extra] if conf is not None else []
    split_of = _split_lookup(manifests, task_id_pattern=task_id_pattern)
    reg = RunRegistry()
    studies: dict[str, Path] = {}
    for root in root_list:
        _ingest_archive_studies(reg, root, split_of, studies)
        groups = sorted((g for g in root.iterdir() if g.is_dir()), key=lambda g: (g.name != "studies", g.name)) if root.is_dir() else []
        for group in groups:
            for st_dir in sorted(group.iterdir()):
                if st_dir.is_dir() and (st_dir / "progress.jsonl").is_file():
                    name = st_dir.name if group.name == "studies" else f"{group.name}/{st_dir.name}"
                    _ingest_progress_study(reg, name, st_dir, split_of, tag=f"{root.name}/{group.name}", studies=studies)
    for root in root_list:
        for cal in sorted(root.glob("*/calibration")) if root.is_dir() else ():
            if (cal / "rows.jsonl").is_file():
                _ingest_p3_calibration(reg, cal, split_of, studies)
    return reg

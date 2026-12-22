"""Paired stage replay: an alternative improver-author variant on recorded stream stages (`evoh live-check opus-replay`).

Operator decision "Step 8, stage replay" (2026-12-11). The command measures an alternative improver-author variant
against the recorded author, stage by stage. What is replayed comes from a spec file (`--spec`, schema
`evoh-b.opus_replay_spec/v1`, `core/study_spec.py`) kept with the study: `study_root` (the recorded streams),
`tasks_dirs` (the task bundles), `stages` (`TASK:LABEL[@STREAM[/BLOCK]]`), the alternative `variant` and any
study-specific `limits` lines for the report.

1. Inputs come from ONE recorded stream task attempt per stage (the pinned stream/block, else the most recent
   stream holding complete inputs): the recorded mission, the editor context `h2/context/<label>/` with its
   `source/` rebuilt from the task bundle and checked against the archive's `SOURCE_REMOVED.json`, the tree the
   stream rolled (`staging/<label>-<fp>`), the parent tree from the block snapshot, the recorded session's figures
   (audit meta, stream ledger, captured request settings) and the task's executor settings and experience-bank view.
   An aggregation stage keeps its recorded inputs (the recorded candidates), so every stage is paired on identical
   inputs.
2. One editor session of the alternative variant on exactly that mission and context through the production
   path: `GatewayProposer` with the editor shell and `harvest="context/harness"`, the `recursion_v2._run_stage`
   retry of an invalid tree, and the fallback to the parent tree.
3. Both trees are rolled `replicates` times each, interleaved, under one launcher per task with the stream's
   executor settings (executor role, DEV split, T0, hidden evaluation).
4. Spend: a journaled ledger and `SpendGuard` on every paid unit. A stage is admitted only when its expected
   cost fits under the cap with the margin; its rolls then stop only at the cap itself, so a cap reached
   mid-way leaves complete pairs. Completed stages (`result.json`) and sessions (`session.json`) are kept and
   reused when the command is run again on the same output directory.

Writes `opus_replay.json`, `opus_replay.md` and `ledger.jsonl` under the output directory. `--mock` runs the
same path against the local mock model behind real OpenCode, Maven and Bubblewrap (zero spend).
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import difflib
import hashlib
import json
import lzma
import os
from pathlib import Path
import re
import shutil
import statistics
import tempfile
import time
from typing import Any, Callable, Mapping, Sequence

from . import h2_context as C
from . import harness_tree as HT
from . import recursion_v2 as R
from .artifacts import XZ
from .config import DEFAULT_MECHANISMS, ModelRef
from .improver_adapter import ProposerError
from .ledger import BudgetLedger, ObservableUnits, SpendCapReached
from .paths import tmp_root
from .study_spec import SpecError, add_config_args, add_spec_arg, config_from_args, load_spec, public_view, require, resolve_path

SPEC_SCHEMA = "evoh-b.opus_replay_spec/v1"
SCHEMA = "evoh-b.opus_replay/v1"
TREES = ("reference", "alternative")
TREE_TAGS = {"reference": "ref", "alternative": "alt"}
SURFACE = HT.EVOH_B_SURFACE
ALLOW_SUBAGENTS = True  # EvoRunnerConfig.allow_subagents, as every stream ran
ROLL_ESTIMATE_USD = 0.05  # admission allowance per executor roll (recorded Luna runs: about $0.012-0.02)
RUN_PREFIX = "or-"
LEDGER_CAP = ObservableUnits(requests=10_000, max_output_tokens=200_000_000, wall_seconds=72 * 3600.0)
_SUB_MODEL_ROLES = (("program_sub_model", "program_sub"), ("rlm_root_model", "rlm_root"), ("rlm_sub_model", "rlm_sub"),
                    ("distill_model", "reflector"))
# What `work/evoh-b/archive_cleanup.py` compared before replacing a `source/` copy by `SOURCE_REMOVED.json`.
_START_STATE_SKIP_DIRS = frozenset({".git", "target", ".opencode", "scripts", "__pycache__"})
_SOURCE_MARKER = "SOURCE_REMOVED.json"

LIMITS = (
    "n is the number of stages (paired); each variant contributes ONE editor session per stage.",
    "The executor is near-deterministic under a fixed harness, so replicates mostly measure executor noise: "
    "the effective n is the number of trees (one per variant per stage), not the number of rolls.",
    "The reference session is the recorded one (another day, the stream's provider state); the alternative "
    "session is new. Session-to-session variance at a fixed variant is not measured.",
    "agg1 composes the recorded inv1/dom1 candidates (the reference author's) for both variants: it compares composition on "
    "identical inputs, not a full alternative-variant pipeline.",
    "Both trees are rolled fresh under one launcher; the stream's own rolls of the reference tree are reported "
    "separately (`recorded_stream_rolls`) and are not part of the pair.",
)


@dataclass(frozen=True)
class ReplaySpec:
    """A study's stage replay inputs (see the module docs)."""

    study_root: Path
    tasks_dirs: tuple[Path, ...]
    stages: tuple[str, ...]
    variant: str
    limits: tuple[str, ...] = ()
    source: str = ""
    raw: Mapping[str, Any] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path | str) -> "ReplaySpec":
        spec = load_spec(path, SPEC_SCHEMA)
        stages = tuple(str(s) for s in require(spec, "stages"))
        for s in stages:
            StageSpec.parse(s)
        dirs = tuple(resolve_path(spec, "tasks_dirs", str(d)) for d in require(spec, "tasks_dirs"))
        return cls(study_root=resolve_path(spec, "study_root"), tasks_dirs=dirs, stages=stages,
                   variant=str(require(spec, "variant")), limits=tuple(str(x) for x in spec.get("limits") or ()),
                   source=str(spec["_spec_path"]), raw=public_view(spec))


# ── stage selection and recorded sources ─────────────────────────────────────────────────────────


@dataclass(frozen=True)
class StageSpec:
    """`TASK:LABEL`, optionally pinned to a recorded stream: `TASK:LABEL@STREAM` or `TASK:LABEL@STREAM/BLOCK`."""

    task_id: str
    label: str
    stream: str | None = None
    block: str | None = None

    @classmethod
    def parse(cls, raw: str) -> "StageSpec":
        head, _, where = str(raw).partition("@")
        task, sep, label = head.partition(":")
        if not sep or not task.strip() or not label.strip():
            raise ValueError(f"stage {raw!r}: expected TASK:LABEL[@STREAM[/BLOCK]]")
        stream, _, block = where.partition("/")
        return cls(task.strip(), label.strip(), stream.strip() or None, block.strip() or None)

    @property
    def stage_id(self) -> str:
        return f"{self.task_id}:{self.label}"


def select_stages(stages: Sequence[str], only: Sequence[str] | None) -> list[StageSpec]:
    """The stage specs (the spec file's, or `--stage`), filtered to `--only-stage` labels; duplicates refused."""
    specs = [StageSpec.parse(s) for s in stages]
    if only:
        specs = [s for s in specs if s.label in set(only)]
    ids = [s.stage_id for s in specs]
    dup = sorted({i for i in ids if ids.count(i) > 1})
    if dup:
        raise ValueError(f"stages selected twice: {dup}")
    if not specs:
        raise ValueError("no stage selected")
    return specs


@dataclass(frozen=True)
class StageSource:
    """One recorded stage: `<stream>/blocks/<block>/work/<task>/attempt-N` and its stage label."""

    task_id: str
    label: str
    stream_dir: Path
    block: str
    attempt_dir: Path
    recorded_at: float | None = None

    @property
    def stream(self) -> str:
        return self.stream_dir.name

    @property
    def task_key(self) -> str:
        return f"{self.stream}/{self.block}/{self.task_id}"

    @property
    def audit_dir(self) -> Path:
        return self.attempt_dir / "improver_audit"

    def audit(self, attempt: int, suffix: str) -> Path:
        return self.audit_dir / f"{self.task_id}.{self.label}.a{attempt}.{suffix}"

    @property
    def mission_path(self) -> Path:
        return self.audit(1, "mission.md")

    @property
    def meta_path(self) -> Path:
        return self.audit(1, "meta.json")

    @property
    def context_dir(self) -> Path:
        return self.attempt_dir / "h2" / "context" / self.label

    @property
    def staged_record(self) -> Path:
        return self.stream_dir / "blocks" / self.block / "staging" / f"{self.task_id}.json"

    @property
    def snapshot_path(self) -> Path:
        return self.stream_dir / "blocks" / self.block / "snapshot.json"

    def stage_attempts(self) -> list[int]:
        """Stage attempts with an audit meta (`a1`, and `a2` after a rejected tree)."""
        found = []
        for p in self.audit_dir.glob(f"{self.task_id}.{self.label}.a*.meta.json"):
            m = re.fullmatch(rf"{re.escape(self.task_id)}\.{re.escape(self.label)}\.a(\d+)\.meta\.json", p.name)
            if m:
                found.append(int(m.group(1)))
        return sorted(found)

    def harvested_dir(self) -> Path | None:
        """The last stage attempt's harvested `context/harness`."""
        for n in reversed(self.stage_attempts() or [1]):
            p = self.audit(n, "workspace")
            if p.is_dir():
                return p
        return None

    def staged_tree_dir(self) -> Path | None:
        """The substrate's staging of the tree the stream rolled for this stage (`staging/<label>-<fp12>`)."""
        root = self.attempt_dir / "staging"
        hits = sorted(p for p in root.glob(f"{self.label}-*") if re.fullmatch(rf"{re.escape(self.label)}-[0-9a-f]{{12}}", p.name))
        return hits[0] if len(hits) == 1 else None

    def missing(self) -> list[str]:
        need = {
            "mission": self.mission_path, "meta": self.meta_path, "context": self.context_dir,
            "staged_record": self.staged_record, "snapshot": self.snapshot_path, "stream.json": self.stream_dir / "stream.json",
        }
        out = [name for name, p in need.items() if not p.exists()]
        if self.staged_tree_dir() is None and self.harvested_dir() is None:
            out.append("rolled_or_harvested_tree")
        return out

    def to_dict(self) -> dict[str, Any]:
        return {
            "stream": self.stream, "stream_dir": str(self.stream_dir), "block": self.block, "task_id": self.task_id,
            "label": self.label, "attempt": self.attempt_dir.name, "attempt_dir": str(self.attempt_dir),
            "mission_path": str(self.mission_path), "meta_path": str(self.meta_path), "context_dir": str(self.context_dir),
            "harvested_dir": str(self.harvested_dir()) if self.harvested_dir() else None,
            "staged_tree_dir": str(self.staged_tree_dir()) if self.staged_tree_dir() else None,
            "recorded_at": self.recorded_at,
        }


_LEDGER_CACHE: dict[str, list[dict[str, Any]]] = {}


def recorded_ledger_records(stream_dir: Path) -> list[dict[str, Any]]:
    """Every reservation of a recorded stream's ledger, read without taking its lock (never written)."""
    path = Path(stream_dir) / "ledger.jsonl"
    key = str(path.resolve())
    if key not in _LEDGER_CACHE:
        _LEDGER_CACHE[key] = BudgetLedger.snapshot(path, LEDGER_CAP).records() if path.is_file() else []
    return _LEDGER_CACHE[key]


def session_records(records: Sequence[Mapping[str, Any]], *, task_id: str, label: str,
                    progress_key: str | None = None, since: float | None = None) -> list[dict[str, Any]]:
    """Improver-author episode reservations of one stage's sessions (`<task>.<label>.a<N>.a<M>`).

    `progress_key` (a path fragment of the episode's streaming log) separates task attempts of one stream;
    `since` keeps only reservations created after that time."""
    prefix = f"{task_id}.{label}.a"
    out = []
    for r in records:
        if r.get("role") != "improver_author" or not str(r.get("run_id") or "").startswith(prefix):
            continue
        if progress_key is not None and r.get("progress_log") and progress_key not in str(r.get("progress_log")):
            continue
        if since is not None and float(r.get("created_at") or 0.0) < since:
            continue
        out.append(dict(r))
    return out


def _source_session_records(src: StageSource) -> list[dict[str, Any]]:
    key = f"/blocks/{src.block}/work/{src.task_id}/{src.attempt_dir.name}/improver_audit/"
    return session_records(recorded_ledger_records(src.stream_dir), task_id=src.task_id, label=src.label, progress_key=key)


def find_stage_sources(study_root: Path, task_id: str, label: str) -> list[StageSource]:
    """Every recorded attempt of `task_id` under `study_root/<stream>/blocks/<block>/work/`."""
    out = []
    for attempt in sorted(Path(study_root).glob(f"*/blocks/*/work/{task_id}/attempt-*")):
        if not attempt.is_dir():
            continue
        src = StageSource(task_id, label, attempt.parents[4], attempt.parents[2].name, attempt)
        recs = _source_session_records(src) if (src.stream_dir / "ledger.jsonl").is_file() else []
        at = min((float(r.get("created_at") or 0.0) for r in recs), default=None)
        if at is None and src.meta_path.is_file():
            at = src.meta_path.stat().st_mtime
        out.append(StageSource(task_id, label, src.stream_dir, src.block, attempt, at))
    return out


def resolve_stage_source(study_root: Path, spec: StageSpec) -> StageSource:
    """The most recent recorded attempt with complete inputs (or the pinned stream/block)."""
    cands = [s for s in find_stage_sources(study_root, spec.task_id, spec.label)
             if (spec.stream is None or s.stream == spec.stream) and (spec.block is None or s.block == spec.block)]
    complete = [s for s in cands if not s.missing()]
    if not complete:
        seen = {s.task_key: s.missing() for s in cands}
        raise SystemExit(f"{spec.stage_id}: no recorded attempt with complete inputs under {study_root} (missing: {seen or 'no attempt'})")
    return max(complete, key=lambda s: (s.recorded_at or 0.0, s.stream, s.block, s.attempt_dir.name))


# ── recorded inputs ──────────────────────────────────────────────────────────────────────────────


def start_state_tree(root: Path) -> dict[str, str]:
    """rel path -> sha256 of every start-state file, as the archive cleanup compared a `source/` copy."""
    out: dict[str, str] = {}
    root = Path(root)
    for dp, dns, fns in os.walk(root):
        dns[:] = sorted(d for d in dns if d not in _START_STATE_SKIP_DIRS)
        for fn in fns:
            p = Path(dp) / fn
            rel = p.relative_to(root).as_posix()
            if rel == "AGENTS.md" or p.is_symlink() or not p.is_file():
                continue
            out[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def start_state_digest(tree: Mapping[str, str]) -> str:
    return hashlib.sha256(json.dumps(sorted(tree.items())).encode("utf-8")).hexdigest()


def _copy_archived_tree(src: Path, dest: Path, *, skip: frozenset[str] = frozenset()) -> int:
    """Copy a recorded directory (no symlinks followed) with `*.xz` files in their decompressed form."""
    shutil.copytree(src, dest, symlinks=True, ignore=lambda _d, names: [n for n in names if n in skip])
    n = 0
    for p in sorted(dest.rglob("*")):
        if p.is_symlink() or not p.is_file():
            continue
        if p.name.endswith(XZ) and not p.with_name(p.name[: -len(XZ)]).exists():
            plain = p.with_name(p.name[: -len(XZ)])
            plain.write_bytes(lzma.decompress(p.read_bytes()))
            os.chmod(plain, p.stat().st_mode & 0o777)
            p.unlink()
        n += 1
    return n


def _rmtree(path: Path) -> None:
    if Path(path).is_symlink():
        Path(path).unlink()
    elif Path(path).exists():
        shutil.rmtree(path)


def _context_digest(root: Path) -> str:
    """Digest of a context's evidence (without `source/` and the reinstalled `bin/` helpers)."""
    h = hashlib.sha256()
    for p in sorted(Path(root).rglob("*")):
        rel = p.relative_to(root).as_posix()
        if rel.split("/", 1)[0] in ("source", "bin") or p.is_symlink() or not p.is_file():
            continue
        h.update(rel.encode() + b"\0" + hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()


def restore_context(recorded: Path, dest: Path, *, workspace: Path) -> dict[str, Any]:
    """Copy a recorded editor context to `dest` and rebuild its `source/` from the task's start state.

    Archived contexts replaced `source/` by `SOURCE_REMOVED.json` (file count and tree digest of the start
    state). The rebuilt copy (`h2_context.copy_source`, as the stream built it) must match the marker, else
    ValueError. A context that still holds `source/` is copied as recorded.
    """
    recorded, dest = Path(recorded), Path(dest)
    _rmtree(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    files = _copy_archived_tree(recorded, dest, skip=frozenset({_SOURCE_MARKER}))
    out: dict[str, Any] = {"recorded_context": str(recorded), "files": files, "context_sha256": _context_digest(dest)}
    marker = recorded / _SOURCE_MARKER
    if (recorded / "source").is_dir():
        out["source"] = {"origin": "recorded"}
    elif marker.is_file():
        want = json.loads(marker.read_text(encoding="utf-8"))
        n = C.copy_source(Path(workspace), dest)
        tree = start_state_tree(dest / "source")
        digest = start_state_digest(tree)
        if len(tree) != int(want.get("files") or -1) or digest != want.get("tree_sha256"):
            raise ValueError(f"{recorded}: rebuilt source/ ({len(tree)} files, {digest[:16]}) does not match "
                             f"{_SOURCE_MARKER} ({want.get('files')} files, {str(want.get('tree_sha256'))[:16]}); "
                             f"the task bundle's start state differs from the recorded one")
        out["source"] = {"origin": "rebuilt_from_task_bundle", "files": n, "tree_sha256": digest, "matches_marker": True}
    else:
        out["source"] = {"origin": "absent"}
    return out


def tree_change(parent: Mapping[str, str], tree: Mapping[str, str]) -> dict[str, Any]:
    """Changed paths and line counts of `tree` relative to its stage's parent tree."""
    d = HT.diff_trees(dict(parent), dict(tree))
    files: dict[str, dict[str, int]] = {}
    for rel in sorted(d["diffs"]):
        sm = difflib.SequenceMatcher(None, str(parent.get(rel, "")).splitlines(), str(tree.get(rel, "")).splitlines(),
                                     autojunk=False)
        plus = minus = 0
        for tag, i1, i2, j1, j2 in sm.get_opcodes():
            if tag in ("replace", "delete"):
                minus += i2 - i1
            if tag in ("replace", "insert"):
                plus += j2 - j1
        if plus or minus:
            files[rel] = {"added": plus, "removed": minus}
    return {
        "added": list(d["added"]), "removed": list(d["removed"]), "modified": list(d["modified"]),
        "changed_files": len(d["added"]) + len(d["removed"]) + len(d["modified"]),
        "lines_added": sum(f["added"] for f in files.values()), "lines_removed": sum(f["removed"] for f in files.values()),
        "files": files, "tree_files": sum(1 for v in tree.values() if str(v).strip()),
        "tree_lines": sum(len(str(v).splitlines()) for v in tree.values()),
    }


def tree_validity(tree: Mapping[str, str], parent: Mapping[str, str]) -> dict[str, Any]:
    """The stream's acceptance check (`recursion_v2._accept_tree`) on a copy of `tree`, with the current code."""
    t = dict(tree)
    kept, err = R._accept_tree(t, dict(parent), allow_subagents=ALLOW_SUBAGENTS, surface=SURFACE)
    return {"valid": not err, "errors": [e.strip() for e in err.split(" | ")] if err else [], "kept_base": kept,
            "fingerprint": HT.tree_fingerprint(dict(tree)), "autotrigger_changes": t != dict(tree)}


def usage_metrics(records: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Cost and usage summed over ledger reservations (episodes); a missing figure stays None, never 0."""
    def total(key: str) -> int | None:
        vals = [r.get(key) for r in records if r.get(key) is not None]
        return sum(int(v) for v in vals) if vals else None

    costs = [r.get("copilot_cost_usd") for r in records]
    known = [float(c) for c in costs if c is not None]
    return {
        "episodes": len(records),
        "cost_usd": round(sum(known), 6) if known else None,
        "unknown_cost_episodes": sum(1 for c in costs if c is None),
        "requests": sum(int((r.get("actual") or {}).get("requests") or 0) for r in records),
        "input_tokens": total("input_tokens"),
        "output_tokens": total("output_tokens"),
        "reasoning_tokens": total("reasoning_tokens"),
        "cache_read_tokens": total("cache_read_tokens"),
        "cache_write_tokens": total("cache_write_tokens"),
        "wall_s": round(sum(float(r.get("latency_s") or 0.0) for r in records), 3),
        "failed_episodes": sum(1 for r in records if r.get("state") != "settled"),
        "states": sorted({str(r.get("state")) for r in records}),
        "models": sorted({f"{r.get('model')}#{r.get('variant')}" if r.get("variant") else str(r.get("model")) for r in records}),
    }


def sent_settings(try_dir: Path | None) -> dict[str, Any]:
    """Model and reasoning effort the provider actually received (first captured request of a session)."""
    if try_dir is None or not Path(try_dir).is_dir():
        return {}
    from .pilot import _captured_request_settings

    try:
        return _captured_request_settings(Path(try_dir))
    except Exception as exc:  # noqa: BLE001 - an unreadable capture is reported, never fatal
        return {"error": f"{type(exc).__name__}: {exc}"[:200]}


def executor_settings(action: str, tree: Mapping[str, str], *, mechanisms: Mapping[str, bool], seed_programs: bool,
                      roles: Mapping[str, Any], bank_view: Path | None, bank_scope: str, bank_snapshot: str) -> dict[str, Any]:
    """Per-run executor settings exactly as the stream's main arm builds them (`EvoTaskRunner` `settings_fn`)."""
    from .visibility_control import arm_to_executor_settings

    on = {**DEFAULT_MECHANISMS, **dict(mechanisms)}
    programs = bool(on.get("c11_programs")) and (any(p.startswith("programs/") for p in tree) or seed_programs)
    s = arm_to_executor_settings(action, programs=programs)
    out: dict[str, Any] = dict(s["forced"])
    out["c12"] = bool(on.get("c12_call_budget"))
    if programs and seed_programs:
        out["seed_programs"] = True
    if programs and not on.get("c11_hooks", True):
        out["c11_hooks"] = False  # programs listed, no harness-driven hook runs (`--off c11_hooks`, Q2a)
    for key, role in _SUB_MODEL_ROLES:
        if role in roles:
            ref = roles[role]
            out[key] = ref.canonical if isinstance(ref, ModelRef) else str(ref)
    if s["requires_exec_store"] and on.get("experience_bank") and bank_view is not None:
        out.update(execStore=str(Path(bank_view).resolve()), execScope=bank_scope, execSnapshot=bank_snapshot, exec_readonly=True)
    return out


def settings_differences(computed: Mapping[str, Any], recorded: Mapping[str, Any]) -> dict[str, Any]:
    """Keys whose values differ (the recorded `action` log key ignored; `execStore` compared by presence)."""
    a = {k: v for k, v in computed.items() if k != "action"}
    b = {k: v for k, v in recorded.items() if k != "action"}
    out = {}
    for k in sorted(set(a) | set(b)):
        x, y = a.get(k), b.get(k)
        if k == "execStore":
            x, y = x is not None, y is not None
        if x != y:
            out[k] = {"computed": a.get(k), "recorded": b.get(k)}
    return out


@dataclass
class TaskSetup:
    """What rolling a tree on one recorded stream task needs: the bundle and the stream's executor setup."""

    key: str
    task: Any  # tasks.PreparedJavaTask
    task_kind: str
    identity: Mapping[str, Any]
    visibility_action: str
    parent: str
    parent_tree: dict[str, str]
    bank_view: Path | None
    bank_scope: str
    bank_snapshot: str
    run_prefix: str  # the stream's run-id prefix for this attempt (`main-`, `main-a2-`)
    telemetry: Mapping[str, Any] = field(default_factory=dict)
    summary_stages: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)

    @property
    def mechanisms(self) -> Mapping[str, bool]:
        return dict(self.identity.get("mechanisms") or {})

    @property
    def seed_programs(self) -> bool:
        return bool(self.identity.get("seed_programs"))

    @property
    def editor_shell(self) -> bool:
        return bool(self.identity.get("editor_shell", True))

    @property
    def recorded_roles(self) -> dict[str, ModelRef]:
        return {k: ModelRef.parse(v) for k, v in (self.identity.get("roles") or {}).items()}

    def recorded_run_id(self, label: str) -> str:
        return f"{self.task.task_id}-{self.run_prefix}{label}"


def _task_bundle_dir(task_id: str, tasks_dirs: Sequence[Path]) -> Path:
    """The first of `tasks_dirs` holding `task_id`'s bundle (`<dir>/<task>/task_meta.json`)."""
    for d in tasks_dirs:
        if (Path(d) / task_id / "task_meta.json").is_file():
            return Path(d)
    raise SystemExit(f"{task_id}: no task bundle under {[str(d) for d in tasks_dirs]}")


def load_task_setup(src: StageSource, tasks_dirs: Sequence[Path] | Path, *,
                    manifests: tuple[Path | None, Sequence[Path]] = (None, ())) -> TaskSetup:
    """Load and verify a recorded task's bundle (DEV, unchanged content digest) and the stream's executor setup.

    `manifests` is the frozen manifest and its addenda that route the task (DEV only)."""
    from .block_stream import BlockSnapshot, task_content_digest
    from .evoh_b_cli import load_stream_tasks
    from .tasks import PreparedJavaTask

    stream = json.loads((src.stream_dir / "stream.json").read_text(encoding="utf-8"))
    task_def = next((t for b in stream.get("blocks") or () if b.get("block_id") == src.block for t in b.get("tasks") or ()
                     if t.get("task_id") == src.task_id), None)
    if task_def is None:
        raise SystemExit(f"{src.task_key}: the task is not defined in {src.stream_dir / 'stream.json'}")
    tasks_dir = _task_bundle_dir(src.task_id, [tasks_dirs] if isinstance(tasks_dirs, (str, Path)) else list(tasks_dirs))
    manifest, addenda = manifests
    route = {"manifest": manifest, "addenda": list(addenda)} if manifest is not None else {}
    rows = load_stream_tasks(Path(tasks_dir), only=[src.task_id], **route)
    if [t.task_id for t in rows] != [src.task_id]:
        raise SystemExit(f"{src.task_id} is not a DEV Maven task bundle in {tasks_dir}")
    bundle = Path(rows[0].payload["bundle"])
    recorded_digest = task_def.get("content_digest")
    if recorded_digest and task_content_digest(bundle) != recorded_digest:
        raise SystemExit(f"{src.task_id}: the bundle in {bundle} changed since {src.stream} recorded it; refusing to replay")
    staged = json.loads(src.staged_record.read_text(encoding="utf-8"))
    snap = BlockSnapshot.from_dict(json.loads(src.snapshot_path.read_text(encoding="utf-8")))
    parent = str((staged.get("parent_decision") or {}).get("action") or "h0")
    if parent.startswith("gen:") and parent not in snap.archive_trees:
        raise SystemExit(f"{src.task_key}: parent {parent!r} is not an archive tree of the block snapshot")
    parent_tree = dict(snap.archive_trees[parent]) if parent.startswith("gen:") else {}
    bank_view = src.attempt_dir / "state_view" / "experience_bank"
    if not bank_view.is_dir():
        bank_view = Path(snap.bank_root) if snap.bank_root and Path(snap.bank_root).is_dir() else None
    attempt = int(src.attempt_dir.name.rsplit("-", 1)[-1])
    summ_path = src.attempt_dir / "h2" / "summary.json"
    summ = json.loads(summ_path.read_text(encoding="utf-8")) if summ_path.is_file() else {}
    return TaskSetup(
        key=src.task_key, task=PreparedJavaTask.load(bundle), task_kind=str(task_def.get("task_type") or "maven"),
        identity=dict(stream.get("identity") or {}),
        visibility_action=str((staged.get("visibility_decision") or {}).get("action") or "none"),
        parent=parent, parent_tree=parent_tree, bank_view=bank_view, bank_scope=snap.bank_scope,
        bank_snapshot=snap.bank_snapshot_id, run_prefix="main-" if attempt == 1 else f"main-a{attempt}-",
        telemetry=dict(staged.get("telemetry") or {}),
        summary_stages={str(s.get("label")): dict(s) for s in summ.get("stages") or ()},
    )


@dataclass
class StagePlan:
    """Everything one paired stage needs, loaded and verified before any spend."""

    task_id: str
    label: str
    source: dict[str, Any]
    mission: str
    context_dir: Path
    parent_tree: dict[str, str]
    reference_tree: dict[str, str]
    reference_model: str
    reference_session: dict[str, Any]
    estimate_usd: float
    checks: dict[str, Any] = field(default_factory=dict)
    recorded_stream_rolls: dict[str, Any] = field(default_factory=dict)
    setup: TaskSetup | None = None

    @property
    def stage_id(self) -> str:
        return f"{self.task_id}:{self.label}"

    @property
    def task_key(self) -> str:
        return self.setup.key if self.setup is not None else self.task_id


def stage_dir_for(out_dir: Path, task_id: str, label: str) -> Path:
    return Path(out_dir) / "stages" / f"{task_id}.{label}"


def recorded_session(src: StageSource, setup: TaskSetup | None) -> dict[str, Any]:
    """The recorded session's figures: audit meta, stream-ledger usage and the request settings it sent."""
    meta = json.loads(src.meta_path.read_text(encoding="utf-8"))
    ledger = usage_metrics(_source_session_records(src))
    attempts = src.stage_attempts()
    metas = [json.loads(src.audit(n, "meta.json").read_text(encoding="utf-8")) for n in attempts]
    summ = (setup.summary_stages.get(src.label) if setup is not None else None) or {}
    meta_cost = sum(float(m.get("cost_usd") or 0.0) for m in metas) if any(m.get("cost_usd") is not None for m in metas) else None
    return {
        "model": str(meta.get("model")),
        "ok": all(bool(m.get("ok")) for m in metas),
        "fell_back": bool(summ.get("fell_back", False)),
        "kept_base": bool(summ.get("kept_base", False)),
        "error": "; ".join(str(m.get("error")) for m in metas if m.get("error")),
        "stage_attempts": len(attempts),
        "proposer_attempts": sum(int(m.get("attempts") or 1) for m in metas),
        "cost_usd": ledger["cost_usd"] if ledger["cost_usd"] is not None else (round(meta_cost, 6) if meta_cost is not None else None),
        "meta_cost_usd": round(meta_cost, 6) if meta_cost is not None else None,
        "wall_s": round(sum(float(m.get("wall_s") or 0.0) for m in metas), 3),
        "tool_calls": sum(int(m.get("tool_calls") or 0) for m in metas),
        "harvest_rejected": [r for m in metas for r in m.get("harvest_rejected") or ()],
        "editor_shell": bool(meta.get("editor_shell")),
        "ledger": ledger,
        "sent": sent_settings(src.audit(1, "try1")),
        "meta_path": str(src.meta_path),
    }


def _editor_shell_drift(recorded_cfg: Path, *, maven_module: str | None, root: Path) -> dict[str, Any]:
    """Editor-shell settings that differ between the recorded session and the current configuration."""
    from .editor_sandbox import EditorShellConfig

    if not recorded_cfg.is_file():
        return {"recorded": None}
    rec = json.loads(recorded_cfg.read_text(encoding="utf-8"))
    cur = EditorShellConfig(enabled=True, maven_module=maven_module).sandbox_config(root=root, state_dir=root)
    # Per-session values: the sandbox root, its state, the user bus, and an authoring session's `run-program` service
    # (its socket and rollout id; `editor_sandbox.EditorProgramService`).
    ignore = {"root", "state_dir", "systemd_env", "program_service"}
    return {k: {"recorded": rec.get(k), "current": cur.get(k)} for k in sorted((set(rec) | set(cur)) - ignore)
            if rec.get(k) != cur.get(k)}


def load_stage_plan(src: StageSource, stage_dir: Path, *, setup: TaskSetup, replicates: int) -> StagePlan:
    """Restore one recorded stage under `stage_dir` and verify it (see the module docs)."""
    mission = src.mission_path.read_text(encoding="utf-8")
    checks: dict[str, Any] = {"mission_sha256": hashlib.sha256(mission.encode("utf-8")).hexdigest()}
    ctx = Path(stage_dir) / "context"
    checks["context"] = restore_context(src.context_dir, ctx, workspace=setup.task.workspace_dir)
    harness = HT.read_tree(SURFACE, ctx / "harness")
    d = HT.diff_trees(setup.parent_tree, harness)
    checks["context_harness_matches_parent"] = not (d["added"] or d["removed"] or d["modified"])
    if not checks["context_harness_matches_parent"]:
        # A rejected first attempt rewrote the context's harness; the first attempt's input was the parent.
        HT.write_tree(SURFACE, setup.parent_tree, ctx / "harness", stubs=True)
    staged_dir, harvested_dir = src.staged_tree_dir(), src.harvested_dir()
    harvested = None
    if harvested_dir is not None:
        harvested = HT.read_tree(SURFACE, harvested_dir)
        HT.autotrigger(SURFACE, harvested)
    if staged_dir is not None:
        ref_tree = HT.read_tree(SURFACE, staged_dir)
        checks["reference_tree"] = {
            "origin": "substrate_staging", "dir": str(staged_dir),
            "fingerprint_matches_dir": HT.tree_fingerprint(ref_tree).startswith(staged_dir.name.rsplit("-", 1)[-1]),
            "harvest_matches_rolled": harvested == ref_tree if harvested is not None else None,
        }
    else:
        assert harvested is not None  # `missing()` guarantees one of the two
        ref_tree = harvested
        checks["reference_tree"] = {"origin": "harvest+autotrigger", "dir": str(harvested_dir)}
    checks["editor_shell_drift"] = _editor_shell_drift(src.audit(1, "try1") / "editor_shell.json",
                                                       maven_module=setup.task.maven_module, root=ctx)
    rid = setup.recorded_run_id(src.label)
    rec_settings = dict((setup.telemetry.get("executor_settings") or {}).get(rid) or {})
    computed = executor_settings(setup.visibility_action, ref_tree, mechanisms=setup.mechanisms, seed_programs=setup.seed_programs,
                                 roles=setup.recorded_roles, bank_view=setup.bank_view, bank_scope=setup.bank_scope,
                                 bank_snapshot=setup.bank_snapshot)
    checks["executor_settings"] = {"recorded_run_id": rid, "recorded": bool(rec_settings),
                                   "differences": settings_differences(computed, rec_settings) if rec_settings else None}
    session = recorded_session(src, setup)
    rolls = {r: {"graded_outcome": (setup.telemetry.get("rewards") or {}).get(r),
                 "t0_passed": (setup.telemetry.get("t0_passed") or {}).get(r)}
             for r in (rid, f"{rid}rep") if r in (setup.telemetry.get("rewards") or {})}
    estimate = float(session["cost_usd"] or 0.0) + 2 * replicates * ROLL_ESTIMATE_USD
    return StagePlan(task_id=src.task_id, label=src.label, source=src.to_dict(), mission=mission, context_dir=ctx,
                     parent_tree=dict(setup.parent_tree), reference_tree=ref_tree, reference_model=session["model"],
                     reference_session=session, estimate_usd=round(estimate, 6), checks=checks,
                     recorded_stream_rolls=rolls, setup=setup)


# ── the alternative editor session ───────────────────────────────────────────────────────────────


def _reply_dict(reply: Any) -> dict[str, Any]:
    return {"label": reply.label, "ok": reply.ok, "cost_usd": reply.cost_usd, "wall_s": reply.wall_s, "attempts": reply.attempts,
            "tool_calls": reply.tool_calls, "denied_interactions": reply.denied_interactions,
            "harvest_rejected": list(reply.harvest_rejected), "editor_shell": reply.editor_shell, "error": reply.error,
            "harvested_dir": str(reply.harvested_dir) if reply.harvested_dir else None}


def replay_session(proposer: Any, plan: StagePlan, *, attempts: int = R.STAGE_ATTEMPTS, round_index: int = 1) -> dict[str, Any]:
    """The stage's editor work on the recorded mission and context, with `recursion_v2._run_stage` semantics.

    An empty or invalid harvest gets a retry with the validation message (the rejected tree is written back to
    the context's `harness/`, as the stream does); a stage that still fails, or a transport failure
    (`ProposerError`), falls back to the parent tree. `SpendCapReached` from the proposer's guard propagates.
    """
    fallback = dict(plan.parent_tree)
    root = plan.context_dir
    err = ""
    rejections: list[str] = []
    replies: list[dict[str, Any]] = []
    spent = 0.0
    done = 0

    def result(tree: Mapping[str, str], *, fell_back: bool, kept_base: bool = False, error: str = "",
               execution_failed: bool = False, notes: str = "") -> dict[str, Any]:
        return {"tree": dict(tree), "fell_back": fell_back, "kept_base": kept_base, "error": error[:400],
                "execution_failed": execution_failed, "stage_attempts": done, "reply_cost_usd": round(spent, 6),
                "replies": replies, "rejections": rejections, "notes": notes[:4000]}

    for attempt in range(1, max(1, attempts) + 1):
        done = attempt
        retry = (f"\n\n# YOUR PREVIOUS ATTEMPT WAS REJECTED\n\n{err}\n\nFix it in `context/harness/` and reply again."
                 if err else "")
        try:
            reply = proposer.call(plan.mission + retry, root, f"{plan.label}.a{attempt}", role="improver_author",
                                  harvest="context/harness", task_id=plan.task_id, round_index=round_index)
        except ProposerError as exc:
            spent += exc.cost_usd
            replies.append({"label": f"{plan.label}.a{attempt}", "ok": False, "cost_usd": exc.cost_usd,
                            "attempts": exc.attempts, "error": str(exc)[:400]})
            return result(fallback, fell_back=True, error=str(exc), execution_failed=True)
        spent += reply.cost_usd or 0.0
        replies.append(_reply_dict(reply))
        if not reply.ok or reply.harvested_dir is None:
            err = ("the harness directory did not come back from the session; edit the files "
                   "in `context/harness/` in place")
            rejections.append(err)
            continue
        rejected: list[str] = []
        new = HT.read_tree(SURFACE, reply.harvested_dir, rejected=rejected)
        if not new:
            err = "`context/harness/` came back empty -- edit the files, do not delete them all"
            rejections.append(err)
            continue
        if rejected:
            examples = "`skills/doc_review/SKILL.md`, `scripts/check_totals.py`"
            if SURFACE.allow_evoh_b_extensions:
                examples += ", `programs/find_callers/program.py`, `policies/c10_work.json`"
            err = ("these files are off the editable surface and were not applied: " + ", ".join(sorted(rejected)[:6])
                   + ". Component names must be lowercase letters, digits, `_` or `-` "
                   f"(e.g. {examples}); symlinks and non-regular files are never harvested.")
            rejections.append(err)
            HT.write_tree(SURFACE, new, root / "harness")
            continue
        kept, err = R._accept_tree(new, fallback, allow_subagents=ALLOW_SUBAGENTS, surface=SURFACE)
        if err:
            rejections.append(err)
            HT.write_tree(SURFACE, new, root / "harness")
            continue
        notes = re.search(r"<notes>(.*?)</notes>", reply.text, re.S)
        return result(new, fell_back=False, kept_base=kept, notes=notes.group(1).strip() if notes else reply.text.strip())
    return result(fallback, fell_back=True, error=err)


def gateway_session_fn(*, ledger: BudgetLedger, guard: Callable[[str, str], None], model: ModelRef,
                       providers: Mapping[str, Any] | None, mock: bool, attempts: int) -> Callable[[StagePlan, Path], dict[str, Any]]:
    """`session_fn` running the alternative author through the production `GatewayProposer` path."""
    from .editor_sandbox import EditorShellConfig
    from .improver_adapter import GatewayProposer

    def run(plan: StagePlan, stage_dir: Path) -> dict[str, Any]:
        setup = plan.setup
        shell = setup is None or setup.editor_shell
        audit = Path(stage_dir) / "editor_audit"
        proposer = GatewayProposer(
            service=None, client=None, role_models={"improver_author": model}, ledger=ledger, audit_dir=audit,
            plugin_mode="record", custom_providers=providers, seed_copilot=not mock, before_call=guard,
            label_prefix=f"{plan.task_id}.",
            editor_shell=EditorShellConfig(enabled=True, maven_module=setup.task.maven_module if setup else None) if shell else None,
        )
        started = time.time()
        out = replay_session(proposer, plan, attempts=attempts)
        recs = session_records(ledger.records(), task_id=plan.task_id, label=plan.label, since=started - 1.0)
        out["ledger"] = usage_metrics(recs)
        tries = sorted(audit.glob(f"{plan.task_id}.{plan.label}.a1.try*"))
        out["sent"] = sent_settings(tries[0] if tries else None)
        out["model"] = model.canonical
        out["editor_shell"] = shell
        sent_variant = out["sent"].get("model_variant")
        out["variant_check"] = {"expected": model.variant, "sent_model_variant": sent_variant,
                                "sent_reasoning_effort": out["sent"].get("reasoning_effort"),
                                "matches": None if not out["sent"] else sent_variant == model.variant}
        return out

    return run


# ── rolls ────────────────────────────────────────────────────────────────────────────────────────


RollItem = tuple[str, str, int, Mapping[str, str]]  # (label, tree key, replicate, tree)


def roll_items(plan: StagePlan, alternative_tree: Mapping[str, str], replicates: int) -> list[RollItem]:
    """Interleaved rolls (`ref-r1`, `alt-r1`, `ref-r2`, ...) so both trees see the same executor conditions."""
    trees = {"reference": plan.reference_tree, "alternative": alternative_tree}
    return [(f"{plan.label}-{TREE_TAGS[k]}-r{i}", k, i, dict(trees[k])) for i in range(1, replicates + 1) for k in TREES]


class TaskRoller:
    """One launcher per recorded task with the stream's executor setup; rolls trees through `recursion_v2._roll`."""

    def __init__(self, setup: TaskSetup, *, out_dir: Path, ledger: BudgetLedger, model: ModelRef,
                 roles: Mapping[str, ModelRef], providers: Mapping[str, Any] | None, mock: bool,
                 guard: Callable[[str, str], None], workers: int = 2, step_cap: int | None = None,
                 rollout_timeout: int | None = None) -> None:
        from .evo_runner import EVOH_CMD
        from .launcher import JavaOpencodeLauncher, ensure_outside_repo_workspace_root
        from .records import SplitKind
        from .substrate_v2 import OpencodeV2Substrate
        from .tasks import discover_java_toolchain

        self.setup = setup
        self.guard = guard
        self.workers = max(1, workers)
        slug = re.sub(r"[^A-Za-z0-9_.-]+", "_", setup.key)
        self.runs_root = Path(out_dir) / "runs" / slug
        self.step_cap = int(step_cap or setup.identity.get("step_cap") or 128)
        self.timeout = int(rollout_timeout or setup.identity.get("rollout_timeout") or 1500)
        ws_root = ensure_outside_repo_workspace_root(Path(out_dir) / "ws" / slug)
        bank_view = None
        if setup.bank_view is not None:
            # The sidecar reads the view and never writes it, but stores keep lock files: read a private copy.
            bank_view = Path(out_dir) / "tasks" / slug / "state_view" / "experience_bank"
            _rmtree(bank_view)
            shutil.copytree(setup.bank_view, bank_view, symlinks=True)
        self.settings_log: dict[str, dict[str, Any]] = {}

        def settings_fn(run_dir: Path, install: Any) -> Mapping[str, Any]:
            out = executor_settings(setup.visibility_action, install.tree, mechanisms=setup.mechanisms,
                                    seed_programs=setup.seed_programs, roles=roles, bank_view=bank_view,
                                    bank_scope=setup.bank_scope, bank_snapshot=setup.bank_snapshot)
            self.settings_log[Path(run_dir).name] = dict(out)
            return out

        def base_options(run_dir: Path) -> dict[str, Any]:
            return {"features": True, "evohCommand": str(EVOH_CMD), "dataRoot": str(Path(run_dir).resolve() / "evoh"),
                    "secretPath": str(Path(ws_root).resolve() / "secret"), "persist": True}

        c10 = bool({**DEFAULT_MECHANISMS, **dict(setup.mechanisms)}.get("c10_required_checks"))
        self.launcher = JavaOpencodeLauncher(
            task=setup.task, task_brief=Path(setup.task.brief_hard_path).read_text(encoding="utf-8"), model=model, ledger=ledger,
            toolchain=discover_java_toolchain(), plugin_mode="record", seed_copilot=not mock, custom_providers=providers,
            split=SplitKind.DEV, evaluate_hidden=True, step_cap=self.step_cap, wall_timeout_s=self.timeout,
            workspace_root=ws_root, baseline_cache_dir=ws_root / "t0_baseline", hidden_log_dir=ws_root / "hidden_eval_logs",
            plugin_options_extra=base_options, executor_settings_fn=settings_fn, c10_enabled=c10, task_kind=setup.task_kind,
            thinking=True, allow_subagents=ALLOW_SUBAGENTS,
        )
        self.launcher.ensure_baseline()
        self.substrate = OpencodeV2Substrate(launcher=self.launcher, staging_root=Path(out_dir) / "staging" / slug, surface=SURFACE)

    def run_id(self, label: str) -> str:
        return f"{self.setup.task.task_id}-{RUN_PREFIX}{label}"

    def outcome(self, rv: Any, item: RollItem, ledger: BudgetLedger) -> dict[str, Any]:
        from .evo_runner import graded_outcome
        from .p_studies import full_pass
        from .pilot import _hidden_passed, hidden_details

        hd = hidden_details(self.launcher, rv.run_id)
        costs = [float(r["copilot_cost_usd"]) for r in ledger.records()
                 if r.get("run_id") == rv.run_id and r.get("copilot_cost_usd") is not None]
        return {
            "label": item[0], "tree": item[1], "replicate": item[2], "run_id": rv.run_id, "run_dir": str(rv.run_dir),
            "ok": rv.ok, "delivered": rv.delivered, "error": rv.error, "t0_passed": rv.t0_mandatory_passed,
            "graded_outcome": graded_outcome(self.launcher, rv), "hidden_passed": _hidden_passed(self.launcher, rv.run_id),
            "full_pass": full_pass(hd, rv.t0_mandatory_passed), "f2p_fraction": hd.get("f2p_fraction"),
            "p2p_regressions": hd.get("p2p_regressions"), "cost_usd": rv.cost_usd,
            "ledger_cost_usd": round(sum(costs), 6) if costs else None, "wall_s": rv.wall_seconds, "steps": rv.steps,
            "harness_fingerprint": rv.harness_fingerprint, "c10_decision": (rv.c10 or {}).get("decision"),
            "executor_profile": (self.settings_log.get(rv.run_id) or {}).get("profile"),
        }

    def __call__(self, plan: StagePlan, items: Sequence[RollItem],
                 ledger: BudgetLedger) -> tuple[list[dict[str, Any]], SpendCapReached | None]:
        for label, *_ in items:
            stale = self.runs_root / self.run_id(label)
            if stale.exists():  # an interrupted earlier try of this stage: keep it aside, never reuse its run dir
                stale.rename(stale.with_name(f"{stale.name}.stale-{int(time.time())}"))
        hooks = R.RecursionHooks(before_unit=self.guard)

        def one(item: RollItem) -> Any:
            return R._roll(self.substrate, task_id=plan.task_id, label=item[0], tree=dict(item[3]), runs_root=self.runs_root,
                           timeout=self.timeout, hooks=hooks, allow_subagents=ALLOW_SUBAGENTS, run_prefix=RUN_PREFIX,
                           round_index=1)

        done: list[dict[str, Any]] = []
        capped: SpendCapReached | None = None
        with ThreadPoolExecutor(max_workers=min(self.workers, max(1, len(items)))) as pool:
            futures = [(item, pool.submit(one, item)) for item in items]
            for item, fut in futures:
                try:
                    done.append(self.outcome(fut.result(), item, ledger))
                except SpendCapReached as exc:
                    capped = capped or exc
        return done, capped


# ── orchestration and report ─────────────────────────────────────────────────────────────────────


def _mean(xs: Sequence[float | None]) -> float | None:
    vals = [float(x) for x in xs if x is not None]
    return round(statistics.fmean(vals), 4) if vals else None


def _rate(rolls: Sequence[Mapping[str, Any]], key: str) -> float | None:
    vals = [r.get(key) for r in rolls if r.get(key) is not None]
    return round(sum(1 for v in vals if v is True) / len(vals), 4) if vals else None


def tree_entry(tree: Mapping[str, str], parent: Mapping[str, str], rolls: Sequence[Mapping[str, Any]], **extra: Any) -> dict[str, Any]:
    graded = [r.get("graded_outcome") for r in rolls]
    costs = [r.get("ledger_cost_usd") if r.get("ledger_cost_usd") is not None else r.get("cost_usd") for r in rolls]
    known = [float(c) for c in costs if c is not None]
    return {
        **extra, **tree_validity(tree, parent), "change": tree_change(parent, tree), "tree": dict(tree),
        "rolls": list(rolls), "graded": graded, "graded_mean": _mean(graded), "t0_pass_rate": _rate(rolls, "t0_passed"),
        "hidden_pass_rate": _rate(rolls, "hidden_passed"), "full_pass_rate": _rate(rolls, "full_pass"),
        "roll_cost_usd": round(sum(known), 6) if known else None,
    }


def alternative_session_view(session: Mapping[str, Any]) -> dict[str, Any]:
    """The alternative session's figures in the same shape as `recorded_session`."""
    replies = list(session.get("replies") or ())
    ledger = dict(session.get("ledger") or {})
    cost = ledger.get("cost_usd")
    if cost is None and any(r.get("cost_usd") is not None for r in replies):
        cost = session.get("reply_cost_usd")
    return {
        "model": session.get("model"), "ok": not session.get("fell_back"), "fell_back": bool(session.get("fell_back")),
        "kept_base": bool(session.get("kept_base")), "error": session.get("error") or "",
        "execution_failed": bool(session.get("execution_failed")), "stage_attempts": int(session.get("stage_attempts") or 0),
        "proposer_attempts": sum(int(r.get("attempts") or 1) for r in replies), "cost_usd": cost,
        "reply_cost_usd": session.get("reply_cost_usd"), "wall_s": round(sum(float(r.get("wall_s") or 0.0) for r in replies), 3),
        "tool_calls": sum(int(r.get("tool_calls") or 0) for r in replies),
        "harvest_rejected": [x for r in replies for x in r.get("harvest_rejected") or ()],
        "rejections": list(session.get("rejections") or ()), "editor_shell": session.get("editor_shell"), "ledger": ledger,
        "sent": dict(session.get("sent") or {}), "variant_check": dict(session.get("variant_check") or {}),
        "replies": replies, "notes": session.get("notes") or "",
    }


def assemble_stage(plan: StagePlan, *, status: str, session: Mapping[str, Any] | None, rolls: Sequence[Mapping[str, Any]],
                   reference_variant: str | None = None, error: str = "") -> dict[str, Any]:
    by_tree = {k: sorted((r for r in rolls if r.get("tree") == k), key=lambda r: int(r.get("replicate") or 0)) for k in TREES}
    entry: dict[str, Any] = {
        "stage_id": plan.stage_id, "task_id": plan.task_id, "label": plan.label, "status": status, "error": error,
        "source": plan.source, "inputs": plan.checks, "estimate_usd": plan.estimate_usd,
        "sessions": {"reference": plan.reference_session,
                     "alternative": alternative_session_view(session) if session is not None else None},
        "trees": {"reference": tree_entry(plan.reference_tree, plan.parent_tree, by_tree["reference"],
                                          model=plan.reference_model, fell_back=bool(plan.reference_session.get("fell_back")),
                                          origin=(plan.checks.get("reference_tree") or {}).get("origin"))},
        "recorded_stream_rolls": plan.recorded_stream_rolls,
    }
    if session is not None:
        entry["trees"]["alternative"] = tree_entry(session["tree"], plan.parent_tree, by_tree["alternative"],
                                                   model=session.get("model"), fell_back=bool(session.get("fell_back")),
                                                   origin="replayed_session")
    else:
        entry["trees"]["alternative"] = None
    ref_mean = entry["trees"]["reference"]["graded_mean"]
    alt_mean = entry["trees"]["alternative"]["graded_mean"] if entry["trees"]["alternative"] else None
    entry["outcomes_differ"] = None if ref_mean is None or alt_mean is None else abs(ref_mean - alt_mean) > 1e-9
    return entry


def _variant_summary(stages: Sequence[Mapping[str, Any]], key: str) -> dict[str, Any]:
    sessions = [s["sessions"][key] for s in stages if s["sessions"].get(key)]
    trees = [s["trees"][key] for s in stages if s["trees"].get(key) and s["trees"][key].get("rolls")]
    costs = [x.get("cost_usd") for x in sessions if x.get("cost_usd") is not None]
    rolls = [r for t in trees for r in t["rolls"]]

    def mean_ledger(field_: str) -> float | None:
        return _mean([(x.get("ledger") or {}).get(field_) for x in sessions])

    roll_costs = [t.get("roll_cost_usd") for t in trees if t.get("roll_cost_usd") is not None]
    return {
        "models": sorted({str(x.get("model")) for x in sessions}),
        "sessions": len(sessions),
        "session_cost_mean_usd": _mean(costs), "session_cost_median_usd": round(statistics.median(costs), 4) if costs else None,
        "session_cost_total_usd": round(sum(costs), 6) if costs else None,
        "session_cost_min_usd": min(costs) if costs else None, "session_cost_max_usd": max(costs) if costs else None,
        "session_wall_mean_s": _mean([x.get("wall_s") for x in sessions]),
        "requests_mean": mean_ledger("requests"), "output_tokens_mean": mean_ledger("output_tokens"),
        "reasoning_tokens_mean": mean_ledger("reasoning_tokens"), "cache_read_tokens_mean": mean_ledger("cache_read_tokens"),
        "cache_write_tokens_mean": mean_ledger("cache_write_tokens"),
        "failed_sessions": sum(1 for x in sessions if x.get("fell_back") or not x.get("ok", True)),
        "retried_sessions": sum(1 for x in sessions if int(x.get("stage_attempts") or 1) > 1),
        "trees_rolled": len(trees), "trees_valid": sum(1 for t in trees if t.get("valid")),
        "graded_mean_per_tree": _mean([t.get("graded_mean") for t in trees]),
        "graded_mean_per_roll": _mean([r.get("graded_outcome") for r in rolls]),
        "t0_pass_rate": _rate(rolls, "t0_passed"), "hidden_pass_rate": _rate(rolls, "hidden_passed"),
        "full_pass_rate": _rate(rolls, "full_pass"), "rolls": len(rolls),
        "roll_cost_total_usd": round(sum(roll_costs), 6) if roll_costs else None,
    }


def build_summary(stages: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    complete = [s for s in stages if s.get("status") == "complete"]
    pairs = []
    for s in complete:
        ref, alt = s["trees"]["reference"], s["trees"]["alternative"]
        delta = None if ref["graded_mean"] is None or alt["graded_mean"] is None else round(alt["graded_mean"] - ref["graded_mean"], 4)
        pairs.append({
            "stage_id": s["stage_id"], "reference_session_cost_usd": s["sessions"]["reference"].get("cost_usd"),
            "alternative_session_cost_usd": s["sessions"]["alternative"].get("cost_usd"),
            "reference_graded": ref["graded"], "alternative_graded": alt["graded"],
            "reference_mean": ref["graded_mean"], "alternative_mean": alt["graded_mean"], "delta": delta,
            "differs": s.get("outcomes_differ"), "reference_valid": ref["valid"], "alternative_valid": alt["valid"],
            "alternative_fell_back": alt.get("fell_back"),
        })
    per = {k: _variant_summary(complete, k) for k in TREES}
    rc, ac = per["reference"]["session_cost_mean_usd"], per["alternative"]["session_cost_mean_usd"]
    deltas = [p["delta"] for p in pairs if p["delta"] is not None]
    return {
        "stages_planned": len(stages), "complete_pairs": len(complete), "per_variant": per,
        "session_cost_ratio_alternative_over_reference": round(ac / rc, 4) if rc and ac is not None else None,
        "pairs": pairs, "pairs_differing": [p["stage_id"] for p in pairs if p["differs"]],
        "alternative_better": sum(1 for d in deltas if d > 0), "reference_better": sum(1 for d in deltas if d < 0),
        "ties": sum(1 for d in deltas if d == 0), "mean_delta": _mean(deltas),
        "alternative_variant_not_as_sent": [s["stage_id"] for s in complete
                                            if (s["sessions"]["alternative"].get("variant_check") or {}).get("matches") is False],
    }


def _fmt(x: Any, nd: int = 2) -> str:
    if x is None:
        return "–"
    if isinstance(x, bool):
        return "yes" if x else "no"
    if isinstance(x, float):
        return f"{x:.{nd}f}"
    return str(x)


def _pair(a: Mapping[str, Any], b: Mapping[str, Any], fmt: Callable[[Mapping[str, Any]], str]) -> str:
    return f"{fmt(a)} / {fmt(b)}"


def render_markdown(report: Mapping[str, Any]) -> str:
    v = report.get("variants") or {}
    summ = report.get("summary") or {}
    lines = [
        f"# Opus improver-author stage replay: `{v.get('alternative')}` vs recorded `{v.get('reference')}`",
        "",
        f"- mode: {report.get('mode')}; partial: {_fmt(report.get('partial'))}"
        + (f" ({report.get('stop_reason')})" if report.get("stop_reason") else ""),
        f"- spent ${_fmt(report.get('spent_usd'), 4)} of cap ${_fmt(report.get('cap_usd'))} "
        f"(margin ${_fmt(report.get('margin_usd'))}); executor `{report.get('executor')}`, "
        f"{report.get('replicates')} replicate(s) per tree",
        f"- complete pairs: {summ.get('complete_pairs', 0)} of {summ.get('stages_planned', 0)} stages",
        "",
        "## Pairs",
        "",
        "| Stage | Source | Status | Session $ ref / alt | Wall s ref / alt | Changes vs parent: ref; alt "
        "| Valid ref / alt | Graded ref | Graded alt | Differ |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]

    def change(t: Mapping[str, Any]) -> str:
        c = t.get("change") or {}
        return f"{c.get('changed_files')} files +{c.get('lines_added', 0)}/-{c.get('lines_removed', 0)}" if c else "–"

    def graded(t: Mapping[str, Any]) -> str:
        return ", ".join(_fmt(g) for g in t.get("graded") or ()) or "–"

    for s in report.get("stages") or ():
        ses, trs = s.get("sessions") or {}, s.get("trees") or {}
        ref_s, alt_s = ses.get("reference") or {}, ses.get("alternative") or {}
        ref_t, alt_t = trs.get("reference") or {}, trs.get("alternative") or {}
        src = s.get("source") or {}
        lines.append(
            f"| `{s['stage_id']}` | {src.get('stream')}/{src.get('block')} | {s.get('status')} "
            f"| {_pair(ref_s, alt_s, lambda x: _fmt(x.get('cost_usd')))} | {_pair(ref_s, alt_s, lambda x: _fmt(x.get('wall_s'), 0))} "
            f"| {change(ref_t)}; {change(alt_t)} | {_pair(ref_t, alt_t, lambda x: _fmt(x.get('valid')))}"
            f"{' (fell back)' if alt_t.get('fell_back') else ''} | {graded(ref_t)} | {graded(alt_t)} | {_fmt(s.get('outcomes_differ'))} |"
        )
    per = summ.get("per_variant") or {}
    ref, alt = per.get("reference") or {}, per.get("alternative") or {}
    rows: list[tuple[str, Callable[[Mapping[str, Any]], str]]] = [
        ("sessions", lambda x: _fmt(x.get("sessions"))),
        ("mean session cost $", lambda x: _fmt(x.get("session_cost_mean_usd"))),
        ("median session cost $", lambda x: _fmt(x.get("session_cost_median_usd"))),
        ("total session cost $", lambda x: _fmt(x.get("session_cost_total_usd"))),
        ("mean session wall s", lambda x: _fmt(x.get("session_wall_mean_s"), 0)),
        ("mean requests", lambda x: _fmt(x.get("requests_mean"), 0)),
        ("mean output tokens", lambda x: _fmt(x.get("output_tokens_mean"), 0)),
        ("mean reasoning tokens", lambda x: _fmt(x.get("reasoning_tokens_mean"), 0)),
        ("failed / retried sessions", lambda x: f"{_fmt(x.get('failed_sessions'))} / {_fmt(x.get('retried_sessions'))}"),
        ("valid trees / rolled", lambda x: f"{_fmt(x.get('trees_valid'))} / {_fmt(x.get('trees_rolled'))}"),
        ("mean graded outcome (per tree)", lambda x: _fmt(x.get("graded_mean_per_tree"), 3)),
        ("T0 pass rate", lambda x: _fmt(x.get("t0_pass_rate"))),
        ("hidden pass rate", lambda x: _fmt(x.get("hidden_pass_rate"))),
        ("roll cost $", lambda x: _fmt(x.get("roll_cost_total_usd"), 3)),
    ]
    lines += ["", "## Per variant (complete pairs)", "",
              f"| | reference `{v.get('reference')}` | alternative `{v.get('alternative')}` |", "|---|---|---|"]
    lines += [f"| {name} | {fmt(ref)} | {fmt(alt)} |" for name, fmt in rows]
    differing = ", ".join(f"`{p}`" for p in summ.get("pairs_differing") or ()) or "none"
    lines += [
        "",
        f"Pairs whose mean graded outcome differs: {differing} (alternative better {summ.get('alternative_better', 0)}, "
        f"reference better {summ.get('reference_better', 0)}, ties {summ.get('ties', 0)}); session cost ratio "
        f"alternative/reference: {_fmt(summ.get('session_cost_ratio_alternative_over_reference'))}.",
        *([f"Alternative sessions whose captured request variant differs from `{v.get('alternative_as_run')}`: "
           + ", ".join(f"`{x}`" for x in summ["alternative_variant_not_as_sent"]) + "."]
          if summ.get("alternative_variant_not_as_sent") else []),
        "",
        "## Limits",
        "",
        *[f"- {x}" for x in report.get("limits") or ()],
        "",
    ]
    return "\n".join(lines)


def write_report(out_dir: Path, report: Mapping[str, Any]) -> None:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    tmp = out_dir / "opus_replay.json.tmp"
    tmp.write_text(json.dumps(report, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")
    tmp.replace(out_dir / "opus_replay.json")
    (out_dir / "opus_replay.md").write_text(render_markdown(report), encoding="utf-8")


def _json_or_none(path: Path) -> dict[str, Any] | None:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8")) if Path(path).is_file() else None
    except (OSError, json.JSONDecodeError):
        return None


def run_stages(
    plans: Sequence[StagePlan],
    *,
    out_dir: Path,
    session_fn: Callable[[StagePlan, Path], dict[str, Any]],
    roll_fn: Callable[[StagePlan, Sequence[RollItem]], tuple[list[dict[str, Any]], SpendCapReached | None]],
    admit: Callable[[float, str], None],
    replicates: int,
    header: Mapping[str, Any],
    status_fn: Callable[[], Mapping[str, Any]] = dict,
    limits: Sequence[str] = LIMITS,
) -> dict[str, Any]:
    """Run the stages in order, each complete (session, then its rolls) before the next one starts.

    `admit(estimate_usd, what)` raises `SpendCapReached` when a stage's expected cost does not fit; a cap
    reached anywhere stops new work, keeps every completed stage and still writes the report (`partial`).
    A stage with `result.json` is reused; a stage with only `session.json` reuses the session and rolls again.
    The report is rewritten after every stage.
    """
    out_dir = Path(out_dir)
    report: dict[str, Any] = {"schema": SCHEMA, **dict(header), "started_at": time.time(), "partial": False,
                              "stop_reason": None, "limits": list(limits), "stages": []}

    def flush() -> None:
        report["summary"] = {**build_summary(report["stages"]), "stages_planned": len(plans)}
        report.update(dict(status_fn()))
        write_report(out_dir, report)

    for plan in plans:
        stage_dir = stage_dir_for(out_dir, plan.task_id, plan.label)
        stage_dir.mkdir(parents=True, exist_ok=True)
        done = _json_or_none(stage_dir / "result.json")
        if done is not None and done.get("status") == "complete":
            report["stages"].append({**done, "reused": True})
            flush()
            continue
        session: dict[str, Any] | None = None
        rolls: list[dict[str, Any]] = []
        try:
            session = _json_or_none(stage_dir / "session.json")
            if session is None:
                admit(plan.estimate_usd, f"stage {plan.stage_id}")
                session = session_fn(plan, stage_dir)
                (stage_dir / "session.json").write_text(json.dumps(session, indent=2, sort_keys=True, default=str) + "\n",
                                                        encoding="utf-8")
            else:
                admit(2 * replicates * ROLL_ESTIMATE_USD, f"rolls of stage {plan.stage_id}")
            rolls, capped = roll_fn(plan, roll_items(plan, session["tree"], replicates))
            if capped is not None:
                raise capped
            entry = assemble_stage(plan, status="complete", session=session, rolls=rolls)
            (stage_dir / "result.json").write_text(json.dumps(entry, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")
            report["stages"].append(entry)
        except SpendCapReached as exc:
            report["partial"], report["stop_reason"] = True, f"spend_cap: {exc}"
            if session is not None or rolls:  # a stage refused at admission is listed as `not_run` below
                report["stages"].append(assemble_stage(plan, status="capped", session=session, rolls=rolls, error=str(exc)))
            break
        except Exception as exc:  # noqa: BLE001 - a failed stage is evidence; the next stage still runs
            report["partial"] = True
            report["stages"].append(assemble_stage(plan, status="error", session=session, rolls=rolls,
                                                   error=f"{type(exc).__name__}: {exc}"[:600]))
        flush()
    seen = {s["stage_id"] for s in report["stages"]}
    report["stages"] += [{"stage_id": p.stage_id, "task_id": p.task_id, "label": p.label, "status": "not_run",
                          "source": p.source, "estimate_usd": p.estimate_usd,
                          "sessions": {"reference": p.reference_session, "alternative": None},
                          "trees": {"reference": None, "alternative": None}} for p in plans if p.stage_id not in seen]
    report["partial"] = bool(report["partial"]) or any(s["status"] != "complete" for s in report["stages"])
    report["finished_at"] = time.time()
    flush()
    return report


# ── CLI ──────────────────────────────────────────────────────────────────────────────────────────


def parse_variant(raw: str, base: ModelRef) -> ModelRef:
    """A full model reference, or a bare variant name applied to the configured improver author."""
    return ModelRef.parse(raw) if "/" in raw else ModelRef(provider_id=base.provider_id, model_id=base.model_id, variant=raw)


def stage_admission(guard: Any, *, cap_usd: float, margin_usd: float) -> Callable[[float, str], None]:
    """`admit(estimate_usd, what)`: the spend guard's own check, then refuse work whose expected cost does not fit
    under the cap with the margin (`SpendCapReached`), so a stage is never started without room to finish it."""

    def admit(estimate: float, what: str) -> None:
        guard("stage", what)
        spent = guard.spent()
        if spent + margin_usd + estimate > cap_usd:
            raise SpendCapReached(f"stage admission: ${spent:.4f} spent + ${margin_usd:.2f} margin + ${estimate:.2f} "
                                  f"expected exceeds cap ${cap_usd:.2f} (before {what})")

    return admit


def plan_stages(args: argparse.Namespace, out_dir: Path, *, spec: ReplaySpec | None = None, cfg: Any = None) -> list[StagePlan]:
    """Resolve, restore and verify every selected stage (no model call, no spend)."""
    from .p_assign import configured_manifests

    spec = spec or ReplaySpec.load(args.spec)
    cfg = cfg or config_from_args(args)
    study_root = Path(args.study_root) if args.study_root else spec.study_root
    tasks_dirs = [Path(d) for d in args.tasks_dir] if args.tasks_dir else list(spec.tasks_dirs)
    specs = select_stages(args.stage or spec.stages, args.only_stage)
    sources = [resolve_stage_source(study_root, s) for s in specs]
    manifests = configured_manifests(cfg)
    setups: dict[str, TaskSetup] = {}
    plans = []
    for src in sources:
        if src.task_key not in setups:
            setups[src.task_key] = load_task_setup(src, tasks_dirs, manifests=manifests)
        plans.append(load_stage_plan(src, stage_dir_for(out_dir, src.task_id, src.label), setup=setups[src.task_key],
                                     replicates=args.replicates))
    return plans


def _plan_view(plans: Sequence[StagePlan], replicates: int) -> dict[str, Any]:
    ref = [float(p.reference_session.get("cost_usd") or 0.0) for p in plans]
    return {
        "stages": [{"stage_id": p.stage_id, "source": f"{p.source['stream']}/{p.source['block']}/{p.source['attempt']}",
                    "reference_model": p.reference_model, "reference_session_cost_usd": p.reference_session.get("cost_usd"),
                    "sent": p.reference_session.get("sent"), "estimate_usd": p.estimate_usd,
                    "source_restored": (p.checks.get("context") or {}).get("source"),
                    "reference_tree": p.checks.get("reference_tree"),
                    "executor_settings_differences": (p.checks.get("executor_settings") or {}).get("differences"),
                    "editor_shell_drift": p.checks.get("editor_shell_drift")} for p in plans],
        "reference_session_cost_total_usd": round(sum(ref), 6),
        "rolls": 2 * replicates * len(plans),
        "estimate_if_alternative_costs_like_reference_usd": round(sum(ref) + 2 * replicates * len(plans) * ROLL_ESTIMATE_USD, 4),
    }


def run_opus_replay(args: argparse.Namespace) -> dict[str, Any]:
    from .evoh_b_cli import _tmp_on_disk
    from .pilot import SpendGuard

    spec = ReplaySpec.load(args.spec)
    cfg = config_from_args(args)
    mock = bool(args.mock)
    if not args.out_dir and not mock and not args.dry_run:
        raise SystemExit("--out-dir is required (only --mock and --dry-run run without it)")
    out = Path(args.out_dir).resolve() if args.out_dir else (tmp_root(cfg) / "opus-replay-mock" if mock else None)
    alt = parse_variant(args.variant or spec.variant, cfg.roles["improver_author"])
    executor = cfg.roles["executor"]
    exec_variant = args.executor_variant if args.executor_variant is not None else str(cfg.section("stream").get("executor_variant") or "")
    if exec_variant:
        executor = ModelRef(provider_id=executor.provider_id, model_id=executor.model_id, variant=exec_variant)
    if args.replicates < 1:
        raise SystemExit("--replicates must be at least 1")
    if args.dry_run:
        scratch = tmp_root(cfg)
        scratch.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="opus-replay-plan-", dir=scratch) as tmp:
            plans = plan_stages(args, Path(tmp), spec=spec, cfg=cfg)
            return {"status": "planned", "mode": "mock" if mock else "live", "out_dir": str(out) if out else None,
                    "spec": spec.source, "alternative": alt.canonical, "executor": executor.canonical,
                    "cap_usd": args.cap_usd, "margin_usd": args.margin_usd, **_plan_view(plans, args.replicates)}
    assert out is not None
    out.mkdir(parents=True, exist_ok=True)
    plans = plan_stages(args, out, spec=spec, cfg=cfg)
    ref_models = sorted({p.reference_model for p in plans})
    journal = out / "ledger.jsonl"
    ledger = BudgetLedger.load(journal, LEDGER_CAP) if journal.is_file() else BudgetLedger(LEDGER_CAP, journal_path=journal)
    guard = SpendGuard(ledger, cap_usd=args.cap_usd, margin_usd=args.margin_usd)
    # Rolls of an admitted stage stop only at the cap itself, so an admitted stage completes its pair.
    roll_guard = SpendGuard(ledger, cap_usd=args.cap_usd, margin_usd=0.0)
    admit = stage_admission(guard, cap_usd=args.cap_usd, margin_usd=args.margin_usd)

    roles: dict[str, ModelRef] = dict(cfg.roles)
    editor_model, exec_model = alt, executor
    mock_provider = None
    providers = None
    if mock:
        from .evoh_b_cli import _ZeroSpendResponder
        from .mock_provider import MODEL_ID, PROVIDER_ID, MockProvider

        mock_provider = MockProvider(_ZeroSpendResponder()).start()
        providers = mock_provider.provider_config()
        exec_model = ModelRef(provider_id=PROVIDER_ID, model_id=MODEL_ID)
        # The mock provider offers the `high` and `medium` variants: the alternative's variant reaches OpenCode as live.
        variant = alt.variant if alt.variant in ("high", "medium") else None
        editor_model = ModelRef(provider_id=PROVIDER_ID, model_id=MODEL_ID, variant=variant)
        roles = {k: exec_model for k in roles}
    header = {
        "mode": "mock" if mock else "live", "out_dir": str(out), "spec": spec.source, "cap_usd": args.cap_usd,
        "margin_usd": args.margin_usd,
        "replicates": args.replicates, "executor": exec_model.canonical, "roll_estimate_usd": ROLL_ESTIMATE_USD,
        "variants": {"reference": ref_models[0] if len(ref_models) == 1 else ref_models, "alternative": alt.canonical,
                     "alternative_as_run": editor_model.canonical},
        "stage_attempts": args.stage_attempts, "roll_workers": args.roll_workers, "plan": _plan_view(plans, args.replicates),
    }
    rollers: dict[str, TaskRoller] = {}

    def roll_fn(plan: StagePlan, items: Sequence[RollItem]) -> tuple[list[dict[str, Any]], SpendCapReached | None]:
        assert plan.setup is not None
        if plan.task_key not in rollers:
            rollers[plan.task_key] = TaskRoller(plan.setup, out_dir=out, ledger=ledger, model=exec_model, roles=roles,
                                                providers=providers, mock=mock, guard=roll_guard, workers=args.roll_workers,
                                                step_cap=args.step_cap, rollout_timeout=args.rollout_timeout)
        return rollers[plan.task_key](plan, items, ledger)

    try:
        with _tmp_on_disk(tmp_root(cfg)):
            return run_stages(
                plans, out_dir=out, replicates=args.replicates, admit=admit, header=header,
                session_fn=gateway_session_fn(ledger=ledger, guard=guard, model=editor_model, providers=providers, mock=mock,
                                              attempts=args.stage_attempts),
                roll_fn=roll_fn, status_fn=lambda: {"spent_usd": guard.spent(), "ledger": ledger.summary()},
                limits=(*LIMITS, *spec.limits),
            )
    finally:
        if mock_provider is not None:
            mock_provider.stop()
        ledger.close()


def cmd_opus_replay(args: argparse.Namespace) -> int:
    report = run_opus_replay(args)
    if report.get("status") == "planned":
        print(json.dumps(report, indent=2, sort_keys=True, default=str))
        return 0
    summ = report.get("summary") or {}
    print(json.dumps({
        "out_dir": report.get("out_dir"), "mode": report.get("mode"), "partial": report.get("partial"),
        "stop_reason": report.get("stop_reason"), "spent_usd": report.get("spent_usd"),
        "stages": [{"stage_id": s["stage_id"], "status": s["status"], "error": s.get("error") or None} for s in report["stages"]],
        "per_variant": {k: {x: v.get(x) for x in ("session_cost_mean_usd", "graded_mean_per_tree", "trees_valid", "trees_rolled")}
                        for k, v in (summ.get("per_variant") or {}).items()},
        "pairs_differing": summ.get("pairs_differing"),
    }, indent=2, sort_keys=True, default=str))
    return 0 if not report.get("partial") and all(s["status"] == "complete" for s in report["stages"]) else 1


def add_opus_replay_parser(subparsers: Any) -> argparse.ArgumentParser:
    """Register `opus-replay` on the `evoh live-check` subparsers."""
    p = subparsers.add_parser(
        "opus-replay",
        help="Step 8 stage replay: an alternative improver-author variant on recorded stream stages named by a spec "
             "file, both trees rolled with the executor (LIVE spend unless --mock)")
    add_spec_arg(p, f"{SPEC_SCHEMA}: study root, task bundle dirs, stages, alternative variant")
    p.add_argument("--out-dir", default=None,
                   help="output directory (required, except with --dry-run; with --mock the default is <paths.tmp_root>/opus-replay-mock)")
    p.add_argument("--study-root", default=None, help="override the spec's recorded study root")
    p.add_argument("--tasks-dir", action="append", default=None, help="override the spec's task bundle dirs (repeatable)")
    p.add_argument("--stage", action="append", metavar="TASK:LABEL[@STREAM[/BLOCK]]",
                   help="stage to replay (repeatable; default: the spec's stages)")
    p.add_argument("--only-stage", action="append", metavar="LABEL", help="keep only these stage labels (e.g. inv1)")
    p.add_argument("--variant", default=None,
                   help="alternative improver author: a model reference or a bare variant of the configured one "
                        "(default: the spec's)")
    p.add_argument("--replicates", type=int, default=2, help="rolls per tree (default 2)")
    p.add_argument("--cap-usd", type=float, default=15.0)
    p.add_argument("--margin-usd", type=float, default=1.5)
    p.add_argument("--executor-variant", default=None,
                   help="executor variant (default: the configuration's [stream].executor_variant; '' keeps the role's)")
    p.add_argument("--step-cap", type=int, default=None, help="executor step cap (default: the recorded stream's)")
    p.add_argument("--rollout-timeout", type=int, default=None, help="executor wall cap in s (default: the recorded stream's)")
    p.add_argument("--roll-workers", type=int, default=2, help="concurrent rolls (default 2, as the stream)")
    p.add_argument("--stage-attempts", type=int, default=R.STAGE_ATTEMPTS,
                   help=f"editor attempts per stage, the retry after an invalid tree included (default {R.STAGE_ATTEMPTS}, as the stream)")
    p.add_argument("--dry-run", action="store_true", help="resolve and verify the recorded inputs, print the plan; no model call")
    p.add_argument("--mock", action="store_true", help="zero spend: the local mock model behind real OpenCode, Maven and Bubblewrap")
    add_config_args(p)
    p.set_defaults(func=cmd_opus_replay)
    return p

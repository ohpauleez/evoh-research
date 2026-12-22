"""Block-frozen stream runner: persisted stream definition, immutable state versions, §2.2 stamps (§2.1, D-8, P20).

§2.1 timescale and snapshot contract:

- **Stream definition.** `stream.json` fixes the arm's identity (arm, models, mechanisms, configuration and
  infrastructure digests) and the ordered blocks with their task membership. A resume must request exactly
  this definition, or it refuses and runs nothing; tasks are added only by an explicit append, as new blocks
  after the existing ones. Block membership never changes.
- **State versions.** All learner and library state lives in immutable versions `state/v0000, v0001, …`;
  `state/CURRENT` names the current one. Block i reads version i only (its snapshot), so tasks inside a block
  see the same frozen state and can never see each other's work.
- **Within a block.** Tasks run in parallel and stage everything they produce (one write-once file per
  task). A failing task, the spend cap or a stop request (SIGTERM/SIGHUP, `stop_event`) stops the stream with the
  block uncommitted; its staged evidence is kept and the block is completed on resume (or closed explicitly with
  `close_partial`). The first `warmup_blocks` blocks of a new definition hold `warmup_block_size` tasks.
- **Block end.** One commit, in task-time order, as a deterministic function of version i and the staged
  set: settle DEV labels; admit or reject derived generic candidates (their own re-execution decides) after
  re-screening up to `[archive] rescreen_max_per_commit` research entries judged under an older genericity screen
  (decision L);
  consolidate the executor experience bank and the improver library, and prune; credit parents from their
  base runs, record H0 references and intervention-supported component credit, refresh the research
  champion, promote executor lessons to the improver library (D-5); refit fitness, visibility, parent
  selection and B3.

**P20.** A commit copies version i to a temporary directory, applies everything there, writes
`commit.json`, flushes the tree, renames it to version i+1 and then atomically switches `CURRENT` (each step
flushed). A crash (or power loss) at any point leaves `CURRENT` on a complete version; recovery deletes
temporary directories and rolls `CURRENT` forward to a complete, renamed next version. Evidence is therefore
applied exactly once without relying on the idempotence of the individual stores. `state_digest()`
excludes wall-clock fields, so a crash-and-resumed stream can be compared with an uninterrupted reference.
See `formal/` for the model of this protocol.

**Disk guard** (outside the commit protocol; the Stage A runs filled the host's 16 GB tmpfs):

- *Free-disk preflight.* Before a block starts and before each task is dispatched, the filesystems of the workspace
  root, the run directories (`blocks/`) and `TMPDIR` must each have `min_free_disk_gb` GiB free (`[runtime]
  min_free_disk_gb`, default 4; 0 turns it off). Below the floor no task starts: the stream stops like a spend-cap
  stop (block uncommitted, staged evidence kept, nothing scored), records `DISK_LOW.json` and `disk_low` in its
  report, and resumes once space is freed. The check never runs inside a commit.
- *Workspace pruning.* After a block's version is published (CURRENT switched), the executor workspaces of that
  block's committed tasks are removed: each run's repository copy and Maven repository, as named in the run's
  `executor_env.json`, only inside this stream's workspace root. Run directories, staged records, the gateway state
  (capture logs), T0 baselines and hidden-evaluation logs stay. Best-effort and idempotent (a resume repeats it for
  committed blocks); it never touches a staged or uncommitted task and never affects publication.
  `EVOH_KEEP_STREAM_WORKSPACES=1` (or `keep_workspaces=True`) keeps them.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field, fields
from contextlib import contextmanager, nullcontext
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import threading
import time
from typing import Any, Callable, Iterator, Mapping, Sequence

from . import harness_tree as HT
from . import h2_library as L
from .archive import DerivedCandidate, HarnessArchive
from .b3_allocator import DEFAULT_LAMBDA_COST, B3AllocationContext, EpsilonRandomizedB3Allocator
from .config import DEFAULT_MECHANISMS, DEFAULT_MIN_FREE_DISK_GB, identity_mechanisms
from .experience_bank import ManagedExperienceBank
from .fitness import FitnessVersion, fit_fitness_v2_on_registry, task_time_index
from .lang_profiles import DEFAULT_PROFILE, exec_scope, improve_scope, library_domain as profile_library_domain
from .launcher import ensure_outside_repo_workspace_root
from .durable import InjectedCrash, atomic_write_json, atomic_write_text, copy_tree, durable_rename, fsync_dir, fsync_tree
from .ledger import SpendCapReached
from .p_assign import ManifestMissingError, SplitRoutingError
from .records import EvidenceClass, SplitKind, TaskFact, canonical_json, sha256_text
from .registry import RegistryEntry
from .store import KnowledgeStore
from .verifiers import verify_p16_propensity_logged, verify_p18_fitness_versioning, verify_p19_lineage_integrity
from .visibility_control import (DEFAULT_VISIBILITY_LAMBDA, VisibilityContext, VisibilityObservation, VisibilityPolicyV1,
                                 VisibilitySettings, default_visibility_settings)

EXEC_SCOPE = exec_scope(DEFAULT_PROFILE)  # "evoh/exec/java"
IMPROVE_SCOPE = improve_scope(DEFAULT_PROFILE)  # "evoh/improve/java"

# Wall-clock keys that differ between two otherwise identical runs; never part of a state digest.
_VOLATILE_KEYS = frozenset({
    "at", "promoted_at", "created_at", "recorded_at", "updated_at", "closed_at", "generated_at", "started_at",
})


def _stable(obj: Any) -> Any:
    if isinstance(obj, Mapping):
        return {str(k): _stable(v) for k, v in obj.items() if str(k) not in _VOLATILE_KEYS}
    if isinstance(obj, (list, tuple)):
        return [_stable(v) for v in obj]
    return obj


def stable_digest(obj: Any) -> str:
    """Digest of `obj` without wall-clock fields (P20 compares runs made at different times)."""
    return sha256_text(canonical_json(_stable(obj)))


def definition_digest(d: Mapping[str, Any]) -> str:
    """Digest of a stream definition (`stream.json`) without its non-identity `metadata` (config sources, run
    locations), so moving or re-configuring the locations of a stream never changes it."""
    return stable_digest({k: v for k, v in d.items() if k != "metadata"})


@dataclass(frozen=True)
class IdentityStamp:
    """Complete §2.2 identity stamp recorded on every run and decision.

    Editor changes to C9/C10/C11 change `candidate_tree_id` (and the C9/C10/C11 versions below), NOT
    `infra_epoch`; program reliability and LID data stay keyed by program content hash.
    """

    infra_epoch: str  # host, opencode version, models, toolchain, assessment protocol
    parent_tree_id: str
    candidate_tree_id: str
    store_snapshot_id: str
    fitness_version: str
    visibility_policy_version: str
    parent_selection_version: str
    b3_policy_version: str
    c9_schema_version: str
    c10_schema_version: str
    c11_program_hashes: Mapping[str, str]
    randomized_action: str
    propensity: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "infra_epoch": self.infra_epoch,
            "parent_tree_id": self.parent_tree_id,
            "candidate_tree_id": self.candidate_tree_id,
            "store_snapshot_id": self.store_snapshot_id,
            "fitness_version": self.fitness_version,
            "visibility_policy_version": self.visibility_policy_version,
            "parent_selection_version": self.parent_selection_version,
            "b3_policy_version": self.b3_policy_version,
            "c9_schema_version": self.c9_schema_version,
            "c10_schema_version": self.c10_schema_version,
            "c11_program_hashes": dict(sorted(self.c11_program_hashes.items())),
            "randomized_action": self.randomized_action,
            "propensity": self.propensity,
        }

    def digest(self) -> str:
        return sha256_text(canonical_json(self.to_dict()))[:16]


IDENTITY_STAMP_FIELDS = tuple(f.name for f in fields(IdentityStamp))


def identity_stamp_problems(stamp: Mapping[str, Any]) -> list[str]:
    """Missing or empty §2.2 fields of a recorded stamp (an empty program-hash map is allowed)."""
    out: list[str] = []
    for name in IDENTITY_STAMP_FIELDS:
        if name not in stamp:
            out.append(f"missing {name}")
        elif name == "c11_program_hashes":
            if not isinstance(stamp[name], Mapping):
                out.append("c11_program_hashes is not a mapping")
        elif name == "propensity":
            p = stamp[name]
            if isinstance(p, bool) or not isinstance(p, (int, float)) or not 0.0 < float(p) <= 1.0:
                out.append(f"invalid propensity {p!r}")
        elif stamp[name] in (None, ""):
            out.append(f"empty {name}")
    return out


def tree_policy_versions(tree: Mapping[str, str]) -> dict[str, Any]:
    """C9/C10 schema versions and C11 program content hashes of a harness tree (§2.2)."""
    def ver(path: str, absent: str) -> str:
        body = tree.get(path)
        return f"{absent.split(':')[0]}:{sha256_text(body)[:12]}" if body is not None else absent

    programs: dict[str, list[str]] = {}
    for path in sorted(tree):
        if path.startswith("programs/") and path.count("/") >= 2:
            programs.setdefault(path.split("/")[1], []).append(path)
    hashes = {name: sha256_text(canonical_json({p: tree[p] for p in paths}))[:16] for name, paths in programs.items()}
    return {
        "c9_schema_version": ver("policies/c9_coordination.json", "c9:default"),
        "c10_schema_version": ver("policies/c10_work.json", "c10:none"),
        "c12_schema_version": ver("policies/c12_budget.json", "c12:default"),
        "c11_program_hashes": hashes,
    }


@dataclass(frozen=True)
class BlockSnapshot:
    """Read-only arm state frozen at block start (§2.1)."""

    block_index: int
    block_id: str
    as_of_time: float
    archive_active_ids: tuple[str, ...]
    archive_trees: Mapping[str, Mapping[str, str]]
    research_champion_id: str | None
    bank_snapshot_id: str
    fitness_version: FitnessVersion
    visibility_policy_state: Mapping[str, Any]
    b3_policy_state: Mapping[str, Any]
    infra_epoch: str = ""
    parent_selection_version: str = ""
    bank_root: str = ""
    bank_scope: str = EXEC_SCOPE
    improver_root: str = ""
    improver_scope: str = IMPROVE_SCOPE
    improver_snapshot_id: str = ""
    library_dir: str = ""
    library_domain: str = profile_library_domain(None, DEFAULT_PROFILE)  # "java": snapshots of streams before profiles
    library_task_ids: tuple[str, ...] = ()
    committed_task_ids: tuple[str, ...] = ()
    state_version: str = ""
    state_dir: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "state_version": self.state_version,
            "state_dir": self.state_dir,
            "block_index": self.block_index,
            "block_id": self.block_id,
            "as_of_time": self.as_of_time,
            "infra_epoch": self.infra_epoch,
            "archive_active_ids": list(self.archive_active_ids),
            "archive_trees": {k: dict(v) for k, v in sorted(self.archive_trees.items())},
            "research_champion_id": self.research_champion_id,
            "parent_selection_version": self.parent_selection_version,
            "bank_snapshot_id": self.bank_snapshot_id,
            "bank_root": self.bank_root,
            "bank_scope": self.bank_scope,
            "improver_root": self.improver_root,
            "improver_scope": self.improver_scope,
            "improver_snapshot_id": self.improver_snapshot_id,
            "library_dir": self.library_dir,
            "library_domain": self.library_domain,
            "library_task_ids": list(self.library_task_ids),
            "committed_task_ids": list(self.committed_task_ids),
            "fitness_version": self.fitness_version.to_dict(),
            "visibility_policy_state": dict(self.visibility_policy_state),
            "b3_policy_state": dict(self.b3_policy_state),
            # Short forms, for reports.
            "visibility_policy_version": self.visibility_policy_state.get("version"),
            "b3_policy_version": self.b3_policy_state.get("version"),
        }

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "BlockSnapshot":
        return cls(
            block_index=int(d["block_index"]),
            block_id=str(d["block_id"]),
            as_of_time=float(d["as_of_time"]),
            archive_active_ids=tuple(d.get("archive_active_ids") or ()),
            archive_trees={k: dict(v) for k, v in (d.get("archive_trees") or {}).items()},
            research_champion_id=d.get("research_champion_id"),
            bank_snapshot_id=str(d.get("bank_snapshot_id") or ""),
            fitness_version=FitnessVersion.from_dict(d["fitness_version"]),
            visibility_policy_state=dict(d.get("visibility_policy_state") or {}),
            b3_policy_state=dict(d.get("b3_policy_state") or {}),
            infra_epoch=str(d.get("infra_epoch") or ""),
            parent_selection_version=str(d.get("parent_selection_version") or ""),
            bank_root=str(d.get("bank_root") or ""),
            bank_scope=str(d.get("bank_scope") or EXEC_SCOPE),
            improver_root=str(d.get("improver_root") or ""),
            improver_scope=str(d.get("improver_scope") or IMPROVE_SCOPE),
            improver_snapshot_id=str(d.get("improver_snapshot_id") or ""),
            library_dir=str(d.get("library_dir") or ""),
            library_domain=str(d.get("library_domain") or profile_library_domain(None, DEFAULT_PROFILE)),
            library_task_ids=tuple(d.get("library_task_ids") or ()),
            committed_task_ids=tuple(d.get("committed_task_ids") or ()),
            state_version=str(d.get("state_version") or ""),
            state_dir=str(d.get("state_dir") or ""),
        )

    # Private, per-task copies of the frozen learners (nothing a task does reaches the arm's state).

    def visibility_policy(self) -> VisibilityPolicyV1:
        pol = VisibilityPolicyV1.from_dict(self.visibility_policy_state) if self.visibility_policy_state else VisibilityPolicyV1()
        pol.block_index = self.block_index + 1  # 1-based: the epsilon schedule of the default-arm mode (decision I)
        return pol

    def b3_allocator(self) -> EpsilonRandomizedB3Allocator:
        return EpsilonRandomizedB3Allocator.from_dict(self.b3_policy_state) if self.b3_policy_state else EpsilonRandomizedB3Allocator()

    def library_copy(self, dest_root: Path, *, surface: HT.SurfaceSpec = HT.OPENCODE_V2_SURFACE) -> L.Library | None:
        """A private copy of the block-start Harness2 library (entries from earlier blocks only)."""
        if not self.library_dir:
            return None
        frozen = L.Library(root=Path(self.library_dir), domain=self.library_domain, surface=surface)
        return frozen.snapshot_for_earlier_blocks(self.library_task_ids, Path(dest_root))


@dataclass(frozen=True)
class BlockTaskInput:
    task_id: str
    group_id: str
    task_time: float
    split: SplitKind = SplitKind.DEV
    band: str = "band"
    failure_class: str = "unknown"
    payload: Mapping[str, Any] = field(default_factory=dict)
    task_type: str = "maven"


@dataclass(frozen=True)
class StagedTaskArtifacts:
    """Artifacts staged by one task run inside a block (never committed until block end)."""

    task_id: str
    group_id: str
    task_time: float
    split: str
    band: str
    failure_class: str
    ok: bool
    cost_usd: float
    stock_cost_usd: float
    t0_passed: bool
    hidden_quality: float | None  # settled D-class DEV outcome of the delivered candidate (None: missing label)
    matched_h0_score: float | None
    identity_stamp: Mapping[str, Any]
    parent_decision: Mapping[str, Any]
    visibility_decision: Mapping[str, Any]
    b3_decision: Mapping[str, Any]
    derived_source_tree: Mapping[str, str] | None = None
    reexecution_outcomes: tuple[float, ...] = ()
    fix_identifiers: tuple[str, ...] = ()
    lesson_candidates: tuple[Mapping[str, Any], ...] = ()  # executor-experience candidates (bank)
    channel_events: tuple[Mapping[str, Any], ...] = ()
    registry_entries: tuple[Mapping[str, Any], ...] = ()
    # evoh-b additions
    task_type: str = "maven"
    start_mode: str = "parent"
    base_run_outcomes: tuple[float, ...] = ()  # graded hidden outcomes of the base runs (D-4 parent credit)
    matched_h0_outcomes: tuple[float, ...] = ()
    measured_failure_class: str | None = None
    derived_candidate: Mapping[str, Any] | None = None  # archive.DerivedCandidate.to_dict() + source_tree
    reexecution: Mapping[str, Any] | None = None  # {"tree_id", "outcomes", "run_ids", "fitness_summary", "cost_usd"}
    library_entry_dir: str | None = None  # Harness2 library entry written into the task's private library copy
    improver_lesson_candidates: tuple[Mapping[str, Any], ...] = ()  # B2 improver-library candidates
    exec_pointers: tuple[tuple[str, str, str], ...] = ()  # (pointer, kind, evidence class) for bank candidates
    improver_pointers: tuple[tuple[str, str, str], ...] = ()
    b3_observations: tuple[Mapping[str, Any], ...] = ()  # continue decisions (width is `b3_decision`)
    decisions: tuple[Mapping[str, Any], ...] = ()  # every randomized decision (P16)
    component_credits: tuple[Mapping[str, Any], ...] = ()  # intervention-supported rows only (D-4)
    telemetry: Mapping[str, Any] = field(default_factory=dict)  # LID, program reliability, visibility settings
    # One observation per executor run under the task's run-start visibility arm (B-5; task-level treatment,
    # run-level outcomes): {"run_id", "action", "propensity", "context", "t0_passed", "quality", "cost_usd",
    # "stock_cost_usd"}; "quality" None = missing label (excluded from learning).
    visibility_observations: tuple[Mapping[str, Any], ...] = ()
    # Bank pointers cited by channel events (e.g. `run:<id>`), registered at commit so promotion resolves them.
    event_pointers: tuple[tuple[str, str, str], ...] = ()
    # §2.3 channels of improver-library lessons shown to this task's editors: {"lesson_id", "stage_label",
    # "applied" (the editor cited it), "run_id", "outcome_passed" (None: no settled label)}.
    improver_channel_events: tuple[Mapping[str, Any], ...] = ()
    spend_capped: bool = False
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "StagedTaskArtifacts":
        kw: dict[str, Any] = {}
        for f in fields(cls):
            if f.name not in d:
                continue
            v = d[f.name]
            if f.name in ("reexecution_outcomes", "base_run_outcomes", "matched_h0_outcomes"):
                v = tuple(None if x is None else float(x) for x in (v or ()))  # None: no settled label
            elif f.name in ("exec_pointers", "improver_pointers", "event_pointers"):
                v = tuple(tuple(str(y) for y in x) for x in (v or ()))
            elif f.name == "fix_identifiers":
                v = tuple(str(x) for x in (v or ()))
            elif isinstance(v, list):
                v = tuple(v)
            kw[f.name] = v
        kw.setdefault("stock_cost_usd", 0.04)
        kw.setdefault("matched_h0_score", None)
        for req in ("identity_stamp", "parent_decision", "visibility_decision", "b3_decision"):
            kw.setdefault(req, {})
        for req, default in (("band", "band"), ("failure_class", "unknown"), ("ok", False), ("cost_usd", 0.0),
                             ("t0_passed", False), ("hidden_quality", None)):
            kw.setdefault(req, default)
        return cls(**kw)

    def randomized_decisions(self) -> list[dict[str, Any]]:
        """All randomized decisions of the task, for P16 (explicit list first, else the three main ones)."""
        if self.decisions:
            return [dict(d) for d in self.decisions]
        out = []
        for kind, dec in (("parent", self.parent_decision), ("visibility", self.visibility_decision), ("b3_width", self.b3_decision)):
            if dec:
                out.append({"kind": kind, **dict(dec)})
        return out


BlockTaskRunnerFn = Callable[[BlockTaskInput, BlockSnapshot, Path], StagedTaskArtifacts]


def derived_candidate_from_dict(d: Mapping[str, Any]) -> DerivedCandidate:
    return DerivedCandidate(
        tree_id=str(d["tree_id"]),
        derived_from=str(d["derived_from"]),
        source_tree=dict(d.get("source_tree") or {}),
        generic_tree=dict(d.get("generic_tree") or {}),
        task_facts=tuple(TaskFact(**{**f, "evidence_pointers": tuple(f.get("evidence_pointers") or ())}) for f in d.get("task_facts") or ()),
        screening=dict(d.get("screening") or {}),
        validation_errors=tuple(d.get("validation_errors") or ()),
        rejection_reasons=tuple(d.get("rejection_reasons") or ()),
        origin_task_id=str(d.get("origin_task_id") or "unknown"),
    )


FitnessRefitFn = Callable[[Sequence[RegistryEntry], str, FitnessVersion], FitnessVersion]


def default_fitness_refit(entries: Sequence[RegistryEntry], block_id: str, previous: FitnessVersion, *,
                          task_roots: Sequence[Path] = (), manifest_paths: Sequence[Path] = ()) -> FitnessVersion:
    """Block-end Fitness v2 refit on the accumulated DEV rows (P18); too few rows keeps the weights.

    The refit uses the registry procedure (incremental-selection-value admission, leave-group-out and
    forward validation) with the stream's own pools; recorded probe evaluations and recorded study
    decisions belong to the initial version, not to block refits. Task times come from the stream's own
    task roots and manifests.
    """
    # Ablation, add-one and re-execution runs carry `metadata.run_role`; they are never selection candidates, so
    # they stay out of the refit's pools and training rows (review, 2026-12-11). Untagged rows are task runs.
    entries = [e for e in entries if str((e.metadata or {}).get("run_role") or "selection") == "selection"]
    if len(entries) >= previous.min_train_rows:
        fv, _ = fit_fitness_v2_on_registry(
            list(entries), block_id=block_id, pilot_dir=None, probe_results={},
            task_times=task_time_index({e.task_id for e in entries}, task_roots=task_roots, manifest_paths=manifest_paths),
            nested=False,
            margin_threshold=previous.margin_threshold, admission_margin=previous.admission_margin,
            min_informative_groups=previous.min_informative_groups, min_train_rows=previous.min_train_rows,
            min_weight_auc=previous.min_weight_auc, candidate_features=previous.candidate_features,
        )
        return fv
    payload = {"previous": previous.version, "block": block_id, "rows": sorted(e.canonical_key for e in entries)}
    fv = previous.with_weights(dict(previous.admitted_features), version=f"fit-v2:{sha256_text(canonical_json(payload))[:10]}")
    return FitnessVersion(**{**fv.__dict__, "frozen_for_block": block_id,
                             "fitted_on": {**dict(previous.fitted_on), "block_refit": {"block": block_id, "rows": len(entries),
                                                                                         "note": "below min_train_rows: weights kept"}}})


def load_initial_fitness_version(path: Path | str | None = None) -> FitnessVersion:
    """The stream's initial Fitness v2 version: `path` (`--fitness-version`, `[paths] initial_fitness_version`), or
    the empty version `fit-v2:init` (no admitted features) when none is configured. A named file must exist."""
    if path is None or not str(path):
        return FitnessVersion("fit-v2:init", ("DEV",), None, {}, {})
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"initial fitness version {p} does not exist")
    return FitnessVersion.load(p)


class StreamDefinitionError(RuntimeError):
    """A resume requested a different stream than `stream.json` defines (nothing was run)."""


class StreamCorruptionError(RuntimeError):
    """On-disk stream state contradicts its definition (e.g. a committed block with other tasks)."""


class StreamLockedError(RuntimeError):
    """Another process holds this stream (one writer per stream directory)."""


class StreamInterrupted(RuntimeError):
    """A stop was requested (SIGTERM/SIGHUP, decision K): no new task, block or commit starts."""


class TaskContentChanged(RuntimeError):
    """A task bundle's bytes differ from the digest recorded in the stream definition."""


# Directories written at run time (hidden-evaluation logs, the launcher's cached pristine T0 baseline) or build output.
_DIGEST_SKIP = frozenset({"hidden_eval_logs", "t0_baseline", "target", ".git", "__pycache__", ".pytest_cache"})


def task_content_digest(bundle: Path) -> str:
    """Digest of a task bundle's public and assessment contents (metadata, briefs, start workspace, hidden
    tests), so a resume or a task start can detect a changed task presentation under the same id. A `task.json`
    bundle (command, VEK, frontier) is digested by `task_adapters.taskspec_content_digest`."""
    import hashlib

    root = Path(bundle)
    if (root / "task.json").is_file() and not (root / "task_meta.json").is_file():
        from .task_adapters import taskspec_content_digest

        return taskspec_content_digest(root)
    h = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if any(part in _DIGEST_SKIP for part in rel.parts) or path.suffix == ".pyc":
            continue
        if path.is_symlink():
            h.update(b"L" + str(rel).encode() + b"\0" + os.readlink(path).encode() + b"\0")
        elif path.is_file():
            h.update(b"F" + str(rel).encode() + b"\0")
            with path.open("rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    h.update(chunk)
            h.update(b"\0")
    return "sha256:" + h.hexdigest()


# ── disk guard (outside the commit protocol) ─────────────────────────────────────────────────

KEEP_STREAM_WORKSPACES_ENV = "EVOH_KEEP_STREAM_WORKSPACES"
DISK_LOW_MARKER = "DISK_LOW.json"
WORKSPACE_PRUNE_RECORD = "workspace_prune.jsonl"
_GIB = 1 << 30
# A launcher run's workspace root holds `w<10 hex>` (the repository copy), `w<10 hex>.m2` (its Maven repository) and
# `w<10 hex>.state` (the gateway state with the capture logs its run directory links to as `gateway_state`);
# `launcher.executor_workspace_tag`. Only the first two are pruned.
_PRUNABLE_RUN_DIR_RE = re.compile(r"^w[0-9a-f]{10}(?:\.m2)?$")
_RUN_DIR_KEYS = ("workspace_dir", "maven_local_repo")


class DiskSpaceLow(RuntimeError):
    """A filesystem the stream writes to is below the free-disk floor: no task is dispatched (the stream stops, resumable)."""


def task_work_slug(task_id: str) -> str:
    """The directory name of a task under a block's `work/` (the evo runner's `_slug`)."""
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", task_id)


def _disk_free_bytes(path: Path) -> int:
    return int(shutil.disk_usage(path).free)


def disk_check(paths: Sequence[Path | str], floor_gb: float) -> dict[str, Any]:
    """Free space of each filesystem holding `paths` against `floor_gb` GiB (0: off).

    Each filesystem is checked once, at the nearest existing ancestor of its first path. Returns
    `{"floor_gb", "ok", "filesystems": [{"path", "free_gib", "ok"}], "reason"}`.
    """
    out: dict[str, Any] = {"floor_gb": float(floor_gb), "ok": True, "filesystems": [], "reason": ""}
    if not floor_gb:
        return out
    seen: set[int] = set()
    for raw in paths:
        p = Path(raw).resolve()
        while not p.exists() and p != p.parent:
            p = p.parent
        try:
            dev = os.stat(p).st_dev
            if dev in seen:
                continue
            free = _disk_free_bytes(p)
        except OSError:
            continue
        seen.add(dev)
        ok = free >= float(floor_gb) * _GIB
        out["filesystems"].append({"path": str(p), "free_gib": round(free / _GIB, 3), "ok": ok})
        if not ok and out["ok"]:
            out["ok"] = False
            out["reason"] = (f"{p}: {free / _GIB:.2f} GiB free, below the {float(floor_gb):g} GiB floor "
                             "([runtime] min_free_disk_gb); no task is dispatched")
    return out


def _force_rmtree(path: Path) -> None:
    """Remove a directory tree that may hold read-only directories (never follows links)."""
    for dirpath, dirnames, _ in os.walk(path, followlinks=False):
        for d in (dirpath, *(os.path.join(dirpath, n) for n in dirnames)):
            if not os.path.islink(d):
                try:
                    os.chmod(d, stat.S_IMODE(os.lstat(d).st_mode) | stat.S_IRWXU)
                except OSError:
                    pass
    shutil.rmtree(path)


def _tree_bytes(path: Path) -> int:
    total = 0
    for dirpath, _dirnames, filenames in os.walk(path, followlinks=False):
        for name in filenames:
            try:
                total += os.lstat(os.path.join(dirpath, name)).st_size
            except OSError:
                pass
    return total


class DecisionJournal:
    """Durable record of the commit's model decisions (consolidator, deduplicator).

    It lives outside the temporary version (`blocks/<block>/decisions.jsonl`), so a commit retried after a
    crash replays the answers already paid for instead of buying new, possibly different ones: the
    published state is a function of the staged evidence and the journaled decisions. Only the call in
    flight at a crash can be bought twice (external calls are at-least-once). Keys bind the role, the
    stream identity and the exact inputs.
    """

    def __init__(self, path: Path, *, identity: str, guard: Callable[[str, str], None] | None = None) -> None:
        self.path = Path(path)
        self.identity = identity
        self.guard = guard
        self.called = 0
        self.replayed = 0
        self._lock = threading.Lock()
        self._answers: dict[str, Any] = {}
        if self.path.is_file():
            raw = self.path.read_bytes()
            if raw and not raw.endswith(b"\n"):
                # A torn last line (crash or power loss mid-append): cut it off before the next append, or the
                # next decision would be glued to the fragment and lost (formal/ finding F3). Only the call
                # in flight at the crash is bought again.
                keep = raw[: raw.rfind(b"\n") + 1]
                with self.path.open("r+b") as fh:
                    fh.truncate(len(keep))
                    fh.flush()
                    os.fsync(fh.fileno())
                raw = keep
            for line in raw.decode("utf-8").splitlines():
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                self._answers[str(row["key"])] = row["answer"]

    def call(self, role: str, inputs: Any, fn: Callable[[], Any], *, encode: Callable[[Any], Any],
             decode: Callable[[Any], Any]) -> Any:
        key = sha256_text(canonical_json({"role": role, "identity": self.identity, "inputs": inputs}))
        with self._lock:
            if key in self._answers:
                self.replayed += 1
                return decode(self._answers[key])
        if self.guard is not None:
            self.guard("commit_role", role)  # may raise SpendCapReached: the commit stops, nothing published
        answer = fn()
        enc = encode(answer)
        with self._lock:
            created = not self.path.exists()
            if created:
                made_parent = not self.path.parent.exists()
                self.path.parent.mkdir(parents=True, exist_ok=True)
                if made_parent:
                    fsync_dir(self.path.parent.parent)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"key": key, "role": role, "answer": enc}, sort_keys=True, default=str) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            if created:
                fsync_dir(self.path.parent)  # the journal's directory entry is durable too (finding F2)
            self._answers[key] = enc
            self.called += 1
        return answer


class LazyCommitRoles:
    """Block-end model roles behind a gateway that starts on the first call and stops when the commit ends.

    A gateway kept open for a whole block sits idle for about an hour, and OpenCode then retires the idle
    instance and unloads the plugin (found live, 2026-12-10). `factory()` returns a context manager yielding
    `(consolidator_fn, dedup_fn)`. A commit whose decisions are all replayed from the journal starts nothing.
    """

    def __init__(self, factory: Callable[[], Any]) -> None:
        self.factory = factory
        self._cm: Any = None
        self._fns: tuple[Any, Any] | None = None
        self.started = 0

    def __enter__(self) -> "LazyCommitRoles":
        return self

    def _ensure(self) -> tuple[Any, Any]:
        if self._fns is None:
            self._cm = self.factory()
            self._fns = self._cm.__enter__()
            self.started += 1
        return self._fns

    def consolidator(self, candidate: Any, active: Sequence[Any]) -> Any:
        return self._ensure()[0](candidate, active)

    def dedup(self, a: Any, b: Any) -> bool:
        return self._ensure()[1](a, b)

    def __exit__(self, *exc: Any) -> None:
        if self._cm is not None:
            cm, self._cm, self._fns = self._cm, None, None
            cm.__exit__(*exc)


@dataclass
class _CommitRoles:
    consolidator_fn: Callable[..., Any] | None
    dedup_fn: Callable[..., bool] | None
    journal: DecisionJournal | None = None


def _journaled_roles(consolidator_fn: Callable[..., Any] | None, dedup_fn: Callable[..., bool] | None,
                     journal: DecisionJournal) -> _CommitRoles:
    from .b2_library import ConsolidationOp
    from .memory_backend import _candidate_to_dict

    cons = dedup = None
    if consolidator_fn is not None:
        def cons(candidate: Any, active: Sequence[Any]) -> Any:
            inputs = {"candidate": _candidate_to_dict(candidate), "active": [les.to_dict() for les in active]}
            return journal.call("consolidator", inputs, lambda: consolidator_fn(candidate, active), encode=asdict,
                                decode=lambda d: ConsolidationOp(**{**d, "target_ids": tuple(d.get("target_ids") or ())}))
    if dedup_fn is not None:
        def dedup(a: Any, b: Any) -> bool:
            return bool(journal.call("lesson_deduplicator", {"a": a.to_dict(), "b": b.to_dict()}, lambda: dedup_fn(a, b),
                                     encode=bool, decode=bool))
    return _CommitRoles(cons, dedup, journal)


def resolve_archive_root(path: Path) -> Path:
    """The archive directory of `path`: a stream directory resolves to its CURRENT version's archive."""
    path = Path(path)
    cur = path / "state" / "CURRENT"
    if cur.is_file():
        return path / "state" / cur.read_text(encoding="utf-8").strip() / "archive"
    return path


def published_version_of(path: Path) -> Path | None:
    """The published (immutable) state version containing `path`, if any."""
    for parent in (Path(path).resolve(), *Path(path).resolve().parents):
        if parent.parent.name == "state" and (parent.parent / "CURRENT").is_file() and parent.name.startswith("v") \
                and not parent.name.endswith(".tmp"):
            return parent
    return None


def inspect_published_state(path: Path) -> dict[str, Any]:
    """Validate `<stream>/state/vNNNN` as a complete published state version and return its lineage metadata."""
    p = Path(path).resolve()
    if not p.is_dir():
        raise StreamDefinitionError(f"--from-state path does not exist or is not a directory: {p}")
    if p.name.endswith(".tmp") or ".tmp" in p.name or not p.name.startswith("v"):
        raise StreamDefinitionError(f"--from-state must name a published state version directory (vNNNN), not {p.name!r}")
    commit_path = p / "commit.json"
    if not commit_path.is_file():
        raise StreamDefinitionError(f"--from-state {p} is not a complete published version (missing commit.json)")
    meta = json.loads(commit_path.read_text(encoding="utf-8"))
    stream_dir = p.parent.parent if p.parent.name == "state" else None
    source_def: dict[str, Any] | None = None
    if stream_dir is not None and (stream_dir / "stream.json").is_file():
        source_def = json.loads((stream_dir / "stream.json").read_text(encoding="utf-8"))
    source_epoch = (
        str((source_def.get("identity") or {}).get("infra_epoch"))
        if source_def is not None and (source_def.get("identity") or {}).get("infra_epoch")
        else (str(meta.get("infra_epoch")) if meta.get("infra_epoch") else None)
    )
    prior_from = meta.get("from_state") if isinstance(meta.get("from_state"), Mapping) else None
    if prior_from is None and p.parent.name == "state":
        v0_commit = p.parent / "v0000" / "commit.json"
        if v0_commit.is_file():
            v0_meta = json.loads(v0_commit.read_text(encoding="utf-8"))
            if isinstance(v0_meta.get("from_state"), Mapping):
                prior_from = v0_meta["from_state"]
    prior_lineage = list(prior_from.get("lineage") or ()) if prior_from else []
    # Tasks the source chain committed up to this version (every hop): a continuation that re-runs one is
    # reported, and its records are kept as new evidence under the continuation's operation namespace.
    task_ids: set[str] = set(prior_from.get("source_task_ids") or ()) if prior_from else set()
    if p.parent.name == "state":
        upto = int(p.name[1:]) if p.name[1:].isdigit() else None
        for vdir in sorted(p.parent.iterdir()):
            if not (vdir.is_dir() and vdir.name.startswith("v") and vdir.name[1:].isdigit()):
                continue
            if upto is not None and int(vdir.name[1:]) > upto:
                continue
            cm = vdir / "commit.json"
            if cm.is_file():
                task_ids.update(json.loads(cm.read_text(encoding="utf-8")).get("tasks") or ())
    return {
        "source_state_dir": str(p),
        "source_stream_dir": str(stream_dir) if stream_dir is not None else None,
        "source_version": p.name,
        "source_commit_version": meta.get("version"),
        "source_blocks_committed": int(meta.get("blocks_committed", 0)),
        "source_infra_epoch": source_epoch,
        "source_definition_digest": definition_digest(source_def) if source_def is not None else None,
        "source_summary_state_digest": (meta.get("summary") or {}).get("state_digest"),
        "source_commit_horizon": float(meta.get("commit_horizon") or 0.0),
        "source_bank_snapshot_id": str(meta.get("bank_snapshot_id") or ""),
        "source_improver_snapshot_id": str(meta.get("improver_snapshot_id") or ""),
        "prior_lineage": prior_lineage,
        "source_task_ids": sorted(task_ids),
    }


class _ArmState:
    """Read/write view of one state-version directory (the commit opens it on the temporary copy)."""

    def __init__(self, root: Path, runner: "BlockFrozenStreamRunner") -> None:
        self.root = Path(root)
        r = runner
        self.archive = HarnessArchive(self.root / "archive", **dict(r._archive_kwargs))
        self.bank = ManagedExperienceBank(self.root / "experience_bank", scope=r.exec_scope,
                                          **{"profile": r.profile, **dict(r._bank_kwargs)})
        self.improver_store = KnowledgeStore(self.root / "improver_store")
        self.library = L.Library(root=self.root / "library", domain=r.library_domain, surface=r.library_surface)
        self.fitness_dir = self.root / "fitness"
        self.fitness_rows_path = self.fitness_dir / "registry_rows.jsonl"
        self.labels_dir = self.root / "labels"
        learners = self.root / "learners.json"
        raw = json.loads(learners.read_text(encoding="utf-8")) if learners.is_file() else {}
        self.visibility = VisibilityPolicyV1.from_dict(raw["visibility"]) if raw.get("visibility") else \
            VisibilityPolicyV1(enabled=r.mechanisms.get("visibility_control", True), lambda_cost=r.visibility_lambda_cost,
                               settings=r.visibility_settings)
        if r.visibility_settings is not None and r._defined_schema() not in LEGACY_STREAM_SCHEMAS:
            # Decision I: the stream's `[visibility]` settings are execution controls; learned state persists. A v3
            # stream (no settings in its identity) keeps the mode it ran with.
            self.visibility.configure(r.visibility_settings)
        self.b3 = EpsilonRandomizedB3Allocator.from_dict(raw["b3"]) if raw.get("b3") else EpsilonRandomizedB3Allocator(
            enabled=r.mechanisms.get("b3_allocator", True), mode=r.b3_mode, epsilon=r.b3_epsilon,
            lambda_cost=r.b3_lambda_cost, default_k=r.b3_default_k)
        self.fitness_version = FitnessVersion.from_dict(raw["fitness_version"]) if raw.get("fitness_version") else r._initial_fitness
        commit = self.root / "commit.json"
        self.commit = json.loads(commit.read_text(encoding="utf-8")) if commit.is_file() else {}

    def save_learners(self) -> None:
        payload = {"visibility": self.visibility.to_dict(), "fitness_version": self.fitness_version.to_dict(), "b3": self.b3.to_dict()}
        (self.root / "learners.json").write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    def components(self, improver_scope: str) -> dict[str, Any]:
        """Committed arm state that P20 compares (timestamps are excluded by `stable_digest`)."""
        def lessons(store: KnowledgeStore, scope_prefix: str) -> list[tuple[str, str, str]]:
            return sorted(
                (les.envelope.id, les.cue, les.procedure)
                for les in store.list_lessons(active_only=True, include_archived=False)
                if str(les.envelope.scope).startswith(scope_prefix)
            )

        return {
            "archive": {
                "entries": {k: v.to_dict() for k, v in sorted(self.archive.entries.items())},
                "research_champion_id": self.archive.research_champion_id,
                "parent_selection": self.archive.parent_selection_state,
                "h0_outcomes": self.archive.h0_outcomes,
                "component_credits": self.archive.component_credits,
            },
            "exec_lessons": sorted(
                (l.envelope.id, l.cue, l.procedure)
                for l in self.bank.backend.store.list_lessons(scope=self.bank.scope, active_only=True, include_archived=False)
            ),
            "exec_values": {k: v.to_dict() for k, v in sorted(self.bank.values.items())},
            "improver_lessons": lessons(self.improver_store, improver_scope),
            "library": sorted(self.library.entries()) if self.library.exists() else [],
            "visibility": self.visibility.to_dict(),
            "fitness": self.fitness_version.to_dict(),
            "b3": self.b3.to_dict(),
        }


def _version_name(n: int) -> str:
    return f"v{n:04d}"


class BlockFrozenStreamRunner:
    """EvoH-B block-frozen stream runner: persisted definition, immutable state versions, atomic commits (P20)."""

    def __init__(
        self,
        *,
        out_dir: Path,
        arm_name: str = "evoh-b",
        start_mode: str = "parent",  # "parent" | "research-champion" | "h0" | "h2-faithful"
        mechanisms: Mapping[str, bool] | None = None,
        block_size: int = 5,
        parallel: int = 2,
        spend_cap_usd: float = 25.0,
        infra_epoch: str = "epoch:opencode-v2.4.4",
        manifest_path: Path | None = None,
        manifest_addenda: Sequence[Path] = (),
        require_manifest: bool = True,
        manifest_paths: Sequence[Path] | None = None,
        task_roots: Sequence[Path] = (),
        clock: Callable[[], float] = time.time,
        initial_fitness_version: FitnessVersion | None = None,
        fitness_base_entries: Sequence[RegistryEntry] = (),
        fitness_refit_fn: FitnessRefitFn | None = None,
        library_domain: str | None = None,  # None: a stored snapshot's, else lang_profiles.library_domain(repository, profile)
        profile: Any = None,  # the stream's language/repository profile (LangProfile or name; default java-maven)
        library_surface: HT.SurfaceSpec = HT.OPENCODE_V2_SURFACE,
        exec_scope: str = EXEC_SCOPE,
        improver_scope: str = IMPROVE_SCOPE,
        repository: str | None = None,
        b3_mode: str = "logged",
        b3_epsilon: float = 0.15,
        b3_lambda_cost: float = DEFAULT_LAMBDA_COST,
        b3_default_k: int = 1,
        visibility_lambda_cost: float = DEFAULT_VISIBILITY_LAMBDA,
        archive_kwargs: Mapping[str, Any] | None = None,
        bank_kwargs: Mapping[str, Any] | None = None,
        bank_dedup_fn: Callable[..., bool] | None = None,
        consolidator_fn: Callable[..., Any] | None = None,
        improver_active_cap: int | None = 24,
        identity: Mapping[str, Any] | None = None,
        legacy_identity: Mapping[str, Any] | None = None,
        metadata: Mapping[str, Any] | None = None,
        before_model_call: Callable[[str, str], None] | None = None,
        commit_roles_factory: Callable[[], Any] | None = None,
        from_state: Path | None = None,
        visibility_settings: VisibilitySettings | Mapping[str, Any] | None = None,
        warmup_blocks: int = 0,
        warmup_block_size: int = 0,
        archive_settings: Mapping[str, Any] | None = None,
        rescreen_splitter_factory: Callable[[str], Any] | None = None,
        stop_event: threading.Event | None = None,
        task_order: str = "time",
        min_free_disk_gb: float = DEFAULT_MIN_FREE_DISK_GB,
        keep_workspaces: bool | None = None,
    ) -> None:
        self.out_dir = Path(out_dir).resolve()
        self.out_dir.mkdir(parents=True, exist_ok=True)
        if task_order not in ("time", "given"):
            raise ValueError(f"task_order must be 'time' or 'given', not {task_order!r}")
        # Blocks follow task time by default; "given" keeps the caller's order (counterbalanced replicate streams).
        self.task_order = task_order
        self.workspace_root = ensure_outside_repo_workspace_root(self.out_dir / "ws")
        self.arm_name = arm_name
        self.start_mode = start_mode
        self.mechanisms = {**DEFAULT_MECHANISMS, **dict(mechanisms or {})}
        self.block_size = max(1, int(block_size))
        self.parallel = max(1, int(parallel))
        self.spend_cap_usd = float(spend_cap_usd)
        self.infra_epoch = infra_epoch
        self.manifest_path = manifest_path
        self.manifest_addenda = tuple(manifest_addenda)
        # Split manifests (frozen manifests, forced-DEV addenda, user manifests) merged for routing; none given:
        # `[paths] manifests` of the resolved configuration, resolved at routing time.
        given = list(manifest_paths) if manifest_paths is not None else ([manifest_path] if manifest_path is not None else [])
        self.manifest_paths: tuple[Path, ...] = tuple(Path(m) for m in (*given, *self.manifest_addenda))
        self.task_roots = tuple(Path(r) for r in task_roots)
        self.require_manifest = require_manifest
        self.clock = clock
        self.fitness_base_entries = list(fitness_base_entries)
        self.fitness_refit_fn = fitness_refit_fn or self._default_refit
        self.library_surface = library_surface
        self.exec_scope = exec_scope
        self.improver_scope = improver_scope
        self.repository = repository
        self.profile = profile if profile is not None else DEFAULT_PROFILE
        self._task_repositories: dict[str, str] = {}
        # Harness2 library domain: explicit; else the one this stream's snapshots recorded (streams from before profiles
        # continue under "java"); else the repository of a single-repository stream, or the profile's language.
        self.library_domain = library_domain if library_domain is not None else (
            self._stored_library_domain(from_state) or profile_library_domain(repository, self.profile))
        self.b3_mode = b3_mode
        self.b3_epsilon = b3_epsilon
        self.b3_lambda_cost = float(b3_lambda_cost)
        self.b3_default_k = int(b3_default_k)
        self.visibility_lambda_cost = float(visibility_lambda_cost)
        self.bank_dedup_fn = bank_dedup_fn
        self.consolidator_fn = consolidator_fn
        self.improver_active_cap = improver_active_cap
        self.identity_extra = dict(identity or {})
        # A stream defined under the v3 schema resumes when this (its v3 identity fields) matches it exactly.
        self.legacy_identity = dict(legacy_identity) if legacy_identity is not None else None
        self.metadata = dict(metadata or {})  # recorded in stream.json, never part of the identity
        self.before_model_call = before_model_call  # the stream's spend guard, consulted before commit-time calls
        self.commit_roles_factory = commit_roles_factory  # lazily started block-end role gateway (live runs)
        self.from_state: Path | None = Path(from_state).resolve() if from_state is not None else None
        self._from_state_info: dict[str, Any] | None = inspect_published_state(self.from_state) if self.from_state is not None else None
        self._digests: dict[str, str] = {}
        self._archive_kwargs = dict(archive_kwargs or {})
        self._bank_kwargs = dict(bank_kwargs or {})
        self._initial_fitness = initial_fitness_version or FitnessVersion("fit-v2:init", ("DEV",), None, {}, {})
        # Decision I: run-start visibility settings (`[visibility]`; None: the built-in defaults).
        self.visibility_settings: VisibilitySettings = (
            visibility_settings if isinstance(visibility_settings, VisibilitySettings)
            else VisibilitySettings.from_mapping(visibility_settings) if visibility_settings is not None
            else default_visibility_settings())
        # Denser early cadence: the first `warmup_blocks` blocks of a stream definition hold `warmup_block_size` tasks
        # (0: one wave, `parallel`); appended blocks are regular. Block membership is stored, so resumes never re-chunk.
        self.warmup_blocks = max(0, int(warmup_blocks))
        self.warmup_block_size = max(0, int(warmup_block_size))
        # Decision L: archive maintenance (`[archive]`) and the commit-time fact splitter for re-screens
        # (`repository -> SplitterFn`, journaled like every commit-time model call; None: no splitter).
        from .config import DEFAULT_SECTIONS

        self.archive_settings = {**DEFAULT_SECTIONS["archive"], **dict(archive_settings or {})}
        self.rescreen_splitter_factory = rescreen_splitter_factory
        # Set on SIGTERM/SIGHUP (decision K): no new block, task or commit starts; the partial block stays uncommitted.
        self.stop_event = stop_event
        # Disk guard (module docs): the free-disk floor before every dispatch, and pruning after publication.
        if isinstance(min_free_disk_gb, bool) or not isinstance(min_free_disk_gb, (int, float)) or not min_free_disk_gb >= 0:
            raise ValueError(f"min_free_disk_gb must be a number >= 0, got {min_free_disk_gb!r}")
        self.min_free_disk_gb = float(min_free_disk_gb)
        self.keep_workspaces = (bool(keep_workspaces) if keep_workspaces is not None
                                else os.environ.get(KEEP_STREAM_WORKSPACES_ENV, "").strip() not in ("", "0"))

        self.state_root = self.out_dir / "state"
        self.blocks_dir = self.out_dir / "blocks"
        self.definition_path = self.out_dir / "stream.json"
        self.state_root.mkdir(parents=True, exist_ok=True)
        self.blocks_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._current_cache: tuple[str, _ArmState] | None = None
        self._writer_depth = 0
        self._writer_fd: int | None = None
        self._writer_mutex = threading.RLock()  # re-entrant only for the owning thread
        self._stale_credentials_checked = False
        self.credential_scrub: list[dict[str, Any]] = []
        try:
            self.recover()
        except StreamLockedError:
            # A running writer owns recovery; this runner may still read its published versions.
            if not (self.state_root / "CURRENT").is_file():
                raise

    @contextmanager
    def writer(self) -> Iterator[None]:
        """Exclusive writer lock on the stream directory: one process (`flock` on `stream.lock`) and, within
        it, one thread; re-entrant only for the owning thread. Anyone else gets `StreamLockedError`."""
        if not self._writer_mutex.acquire(blocking=False):
            raise StreamLockedError(f"another thread of this process is writing the stream {self.out_dir}")
        try:
            if self._writer_depth == 0:
                fd = os.open(self.out_dir / "stream.lock", os.O_RDWR | os.O_CREAT, 0o644)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    os.close(fd)
                    from .runs import lock_owner_diagnostics

                    raise StreamLockedError(f"another process is writing the stream {self.out_dir} "
                                            f"({lock_owner_diagnostics(self.out_dir)})") from None
                from .runs import record_lock_owner

                record_lock_owner(fd)  # the owning pid and host, for `evoh runs status` and the refusal above
                self._writer_fd = fd
                if not self._stale_credentials_checked:
                    self._stale_credentials_checked = True
                    self._scrub_stale_credentials()
            self._writer_depth += 1
            try:
                yield
            finally:
                self._writer_depth -= 1
                if self._writer_depth == 0 and self._writer_fd is not None:
                    fcntl.flock(self._writer_fd, fcntl.LOCK_UN)
                    os.close(self._writer_fd)
                    self._writer_fd = None
        finally:
            self._writer_mutex.release()

    def _scrub_stale_credentials(self) -> None:
        """The first time this process owns the stream, no gateway of the stream can be running: scrub seeded
        credentials a crashed process left in gateway state (`gateway.scrub_stale_credentials`)."""
        from .gateway import scrub_stale_credentials

        done = [r for root in dict.fromkeys((self.out_dir, self.workspace_root)) for r in scrub_stale_credentials(root)]
        if done:
            self.credential_scrub = done
            with (self.out_dir / "credential_scrub.jsonl").open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"at": time.time(), "scrubbed": [{"db": r.get("db"), "rows": r.get("rows")} for r in done]},
                                    sort_keys=True) + "\n")

    # ── state versions ───────────────────────────────────────────────────────────────────────

    def _init_v0(self) -> None:
        v0 = self.state_root / _version_name(0)
        tmp = self.state_root / f"{_version_name(0)}.tmp"
        if tmp.exists():
            shutil.rmtree(tmp)
        if self.from_state is not None and self._from_state_info is not None:
            info = self._from_state_info
            copy_tree(self.from_state, tmp)
            for drop in ("commit.json", "labels"):
                p = tmp / drop
                if p.is_dir():
                    shutil.rmtree(p)
                elif p.exists():
                    p.unlink()
            st = _ArmState(tmp, self)
            source_state_digest = stable_digest(st.components(self.improver_scope))
            # Respect this stream's configured off switches on imported learners.
            st.visibility.enabled = bool(self.mechanisms.get("visibility_control", True))
            st.b3.enabled = bool(self.mechanisms.get("b3_allocator", True))
            # Learned sufficient statistics persist; execution controls belong to the NEW stream.
            st.b3.mode = self.b3_mode
            st.b3.epsilon = self.b3_epsilon
            st.save_learners()
            horizon = float(info["source_commit_horizon"])
            bank_snap = str(info["source_bank_snapshot_id"])
            imp_snap = str(info["source_improver_snapshot_id"])
            if not bank_snap and st.bank.backend.store.list_lessons(scope=st.bank.scope, active_only=True, include_archived=False):
                horizon = max(horizon, float(self.clock()))
                bank_snap = st.bank.backend.snapshot(as_of_time=horizon)
            if not imp_snap and st.improver_store.list_lessons(active_only=True, include_archived=False):
                horizon = max(horizon, float(self.clock()))
                imp_snap = st.improver_store.create_snapshot(as_of_time=horizon, persist=True).snapshot_id
            src_epoch = info["source_infra_epoch"]
            if src_epoch is None:
                entry_epochs = sorted({e.epoch for e in st.archive.entries.values() if e.epoch})
                src_epoch = entry_epochs[-1] if len(entry_epochs) == 1 else None
            epoch_boundary = bool(src_epoch is not None and src_epoch != self.infra_epoch)
            edge = {
                "source_state_dir": info["source_state_dir"],
                "source_stream_dir": info["source_stream_dir"],
                "source_version": info["source_version"],
                "source_commit_version": info["source_commit_version"],
                "source_blocks_committed": info["source_blocks_committed"],
                "source_infra_epoch": src_epoch,
                "target_infra_epoch": self.infra_epoch,
                "epoch_boundary": epoch_boundary,
                "source_definition_digest": info["source_definition_digest"],
                "source_state_digest": source_state_digest,
                "source_task_ids": list(info["source_task_ids"]),
            }
            lineage = [*info["prior_lineage"], edge]
            meta = {
                "version": 0,
                "from_version": None,
                "kind": "init_from_state",
                "block_id": None,
                "blocks_committed": 0,
                "tasks": [],
                "skipped": [],
                "infra_epoch": self.infra_epoch,
                # Persist once: moving/resuming this stream must not change its operation keys.
                # Imported idempotency records are historical evidence, not destination commits.
                "operation_namespace": "continued-" + stable_digest({
                    "destination": str(self.out_dir), "source_state_digest": source_state_digest,
                })[:20],
                "learner_execution": {"b3_mode": st.b3.mode, "b3_epsilon": st.b3.epsilon},
                "commit_horizon": horizon,
                "bank_snapshot_id": bank_snap,
                "improver_snapshot_id": imp_snap,
                "from_state": {**edge, "lineage": lineage},
            }
        else:
            tmp.mkdir(parents=True)
            st = _ArmState(tmp, self)
            st.save_learners()
            meta = {
                "version": 0,
                "from_version": None,
                "kind": "init",
                "block_id": None,
                "blocks_committed": 0,
                "tasks": [],
                "skipped": [],
                "infra_epoch": self.infra_epoch,
                "commit_horizon": 0.0,
            }
        (tmp / "commit.json").write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        fsync_tree(tmp)
        durable_rename(tmp, v0)
        atomic_write_text(self.state_root / "CURRENT", _version_name(0) + "\n")

    def from_state_lineage(self) -> dict[str, Any] | None:
        """The `from_state` lineage record of `v0000`, if this stream continued from a published version."""
        v0_commit = self.state_root / _version_name(0) / "commit.json"
        if not v0_commit.is_file():
            return None
        meta = json.loads(v0_commit.read_text(encoding="utf-8"))
        fs = meta.get("from_state")
        return dict(fs) if isinstance(fs, Mapping) else None

    def learning_block_id(self, block_id: str) -> str:
        """Stream-scoped idempotency key, distinct from the local block/artifact name.

        Empty-start streams keep their historical keys. Continued streams retain all source
        histories but never mistake a destination block for one of those source operations.
        """
        meta = self._meta(0)
        namespace = meta.get("operation_namespace")
        if meta.get("from_state") and not namespace:
            # Also isolate an already-created continuation from before namespacing was added.
            namespace = "continued-" + stable_digest({
                "destination": str(self.out_dir), "source_state_digest": meta["from_state"]["source_state_digest"],
            })[:20]
        return f"{namespace}--{block_id}" if namespace else block_id

    def learning_task_key(self, task_id: str) -> str:
        """Per-task idempotency key of the archive's task records (H0 outcomes, parent credit).

        The task id itself for empty-start streams; namespaced like `learning_block_id` for continued streams,
        so re-running a source stream's task records new evidence instead of being taken for a replay."""
        ns_block = self.learning_block_id("")
        return f"{ns_block}{task_id}" if ns_block else task_id

    def repeated_source_tasks(self, task_ids: Sequence[str]) -> list[str]:
        """Tasks of `task_ids` that a source stream of this continuation already committed (any hop)."""
        fs = self.from_state_lineage() or {}
        seen = set(fs.get("source_task_ids") or ())
        return sorted(t for t in dict.fromkeys(task_ids) if t in seen)

    def _verify_from_state_matches_v0(self) -> None:
        if self.from_state is None or self._from_state_info is None:
            return
        existing = self.from_state_lineage()
        if existing is None:
            raise StreamDefinitionError(
                f"stream {self.out_dir} was initialized empty (not with --from-state), refusing --from-state {self.from_state}"
            )
        if existing.get("source_state_dir") != self._from_state_info["source_state_dir"]:
            raise StreamDefinitionError(
                f"stream {self.out_dir} started from {existing.get('source_state_dir')}, not {self._from_state_info['source_state_dir']}"
            )
        # Recompute source digest to ensure source published version was not altered.
        src_digest = stable_digest(_ArmState(self.from_state, self).components(self.improver_scope))
        if existing.get("source_state_digest") != src_digest:
            raise StreamDefinitionError(
                f"--from-state {self.from_state} digest changed ({existing.get('source_state_digest')} != {src_digest})"
            )

    def recover(self) -> dict[str, Any]:
        """Delete temporary versions and roll `CURRENT` forward to a complete next version (crash recovery)."""
        with self.writer():
            return self._recover()

    def _recover(self) -> dict[str, Any]:
        done: dict[str, Any] = {"removed_tmp": [], "rolled_forward": None}
        for tmp in sorted(self.state_root.glob("*.tmp*")):
            if tmp.is_dir():
                shutil.rmtree(tmp)
            else:
                tmp.unlink()
            done["removed_tmp"].append(tmp.name)
        cur = self.state_root / "CURRENT"
        if not cur.is_file():
            if (self.state_root / _version_name(0)).is_dir():
                atomic_write_text(cur, _version_name(0) + "\n")
                self._verify_from_state_matches_v0()
            else:
                self._init_v0()
            return done
        self._verify_from_state_matches_v0()
        # Roll forward through EVERY complete pending version: a crash before CURRENT's directory flush and a
        # power loss before the next one's can leave more than one (formal/ finding F1).
        while True:
            k = self.current_index()
            nxt = self.state_root / _version_name(k + 1)
            if not (nxt.is_dir() and (nxt / "commit.json").is_file()):
                break
            meta = json.loads((nxt / "commit.json").read_text(encoding="utf-8"))
            if meta.get("from_version") != k:
                break
            atomic_write_text(cur, _version_name(k + 1) + "\n")
            done["rolled_forward"] = _version_name(k + 1)
        return done

    def current_index(self) -> int:
        name = (self.state_root / "CURRENT").read_text(encoding="utf-8").strip()
        return int(name.lstrip("v"))

    def current_dir(self) -> Path:
        return self.state_root / _version_name(self.current_index())

    def _meta(self, n: int) -> dict[str, Any]:
        return json.loads((self.state_root / _version_name(n) / "commit.json").read_text(encoding="utf-8"))

    def blocks_committed(self) -> int:
        """Blocks committed up to CURRENT (operator versions do not count)."""
        return int(self._meta(self.current_index()).get("blocks_committed", 0))

    def _block_meta(self, block_id: str) -> dict[str, Any] | None:
        for n in range(self.current_index(), 0, -1):
            meta = self._meta(n)
            if meta.get("kind", "block") == "block" and meta.get("block_id") == block_id:
                return meta
        return None

    def _current(self) -> _ArmState:
        name = _version_name(self.current_index())
        with self._lock:
            if self._current_cache is None or self._current_cache[0] != name:
                self._current_cache = (name, _ArmState(self.state_root / name, self))
            return self._current_cache[1]

    # Read-only views of the current committed state (tests, reports, the task runner's archive reads).
    @property
    def archive(self) -> HarnessArchive:
        return self._current().archive

    @property
    def bank(self) -> ManagedExperienceBank:
        return self._current().bank

    @property
    def improver_store(self) -> KnowledgeStore:
        return self._current().improver_store

    @property
    def library(self) -> L.Library:
        return self._current().library

    @property
    def visibility(self) -> VisibilityPolicyV1:
        return self._current().visibility

    @property
    def b3(self) -> EpsilonRandomizedB3Allocator:
        return self._current().b3

    @property
    def fitness_version(self) -> FitnessVersion:
        return self._current().fitness_version

    def committed_blocks(self) -> list[dict[str, Any]]:
        return [m for m in (self._meta(n) for n in range(1, self.current_index() + 1)) if m.get("kind", "block") == "block"]

    def state_components(self) -> dict[str, Any]:
        return self._current().components(self.improver_scope)

    def state_digest(self) -> str:
        return stable_digest(self.state_components())

    # ── snapshots ────────────────────────────────────────────────────────────────────────────

    def _snapshot_path(self, block_id: str) -> Path:
        return self.blocks_dir / block_id / "snapshot.json"

    def take_block_snapshot(self, block_index: int, block_id: str) -> BlockSnapshot:
        """Freeze the block-start state (the CURRENT version once `block_index` blocks are committed); written
        once, re-read unchanged on resume."""
        path = self._snapshot_path(block_id)
        if path.is_file():
            snap = BlockSnapshot.from_dict(json.loads(path.read_text(encoding="utf-8")))
            if int(json.loads((Path(snap.state_dir) / "commit.json").read_text(encoding="utf-8")).get("blocks_committed", -1)) \
                    != block_index:
                raise StreamCorruptionError(f"{block_id} snapshot references {snap.state_version}, which does not follow "
                                            f"{block_index} committed blocks")
            return snap
        if self.blocks_committed() != block_index:
            raise StreamCorruptionError(f"{block_id} is block {block_index} but {self.blocks_committed()} blocks are committed")
        st = self._current()
        prev = st.commit
        as_of = max(float(self.clock()), float(prev.get("commit_horizon") or 0.0) + 1.0)
        # Store snapshots are written inside the immutable version only at commit time; the block's
        # as-of time bounds what retrieval may see (everything in this version is older).
        active = st.archive.active_entries()
        snap = BlockSnapshot(
            block_index=block_index,
            block_id=block_id,
            as_of_time=as_of,
            archive_active_ids=tuple(e.tree_id for e in active),
            archive_trees={e.tree_id: dict(e.tree) for e in active},
            research_champion_id=st.archive.research_champion_id,
            bank_snapshot_id=str(prev.get("bank_snapshot_id") or ""),
            fitness_version=st.fitness_version,
            visibility_policy_state=st.visibility.to_dict(),
            b3_policy_state=st.b3.to_dict(),
            infra_epoch=self.infra_epoch,
            parent_selection_version=st.archive.parent_selection_version,
            bank_root=str((st.root / "experience_bank").resolve()),
            bank_scope=self.exec_scope,
            improver_root=str((st.root / "improver_store").resolve()),
            improver_scope=self.improver_scope,
            improver_snapshot_id=str(prev.get("improver_snapshot_id") or ""),
            library_dir=str((st.root / "library").resolve()) if st.library.exists() else "",
            library_domain=self.library_domain,
            library_task_ids=tuple(st.library.entries()) if st.library.exists() else (),
            committed_task_ids=tuple(t for c in self.committed_blocks() for t in c.get("tasks") or ()),
            state_version=st.root.name,
            state_dir=str(st.root.resolve()),
        )
        atomic_write_json(path, snap.to_dict())
        return snap

    # ── commit ───────────────────────────────────────────────────────────────────────────────

    def commit_block_atomic(
        self,
        block_index: int,
        block_id: str,
        staged_items: Sequence[StagedTaskArtifacts],
        *,
        skipped: Sequence[str] = (),
        fail_after_step: int | None = None,  # tests: crash after commit step n (inside the temporary version)
        fail_inside_key: str | None = None,  # tests: crash right after the named operation
    ) -> dict[str, Any]:
        """Apply block `block_index` to the CURRENT version and publish the next version (§2.1, P20)."""
        with self.writer():
            return self._commit_block(block_index, block_id, staged_items, skipped=skipped, fail_after_step=fail_after_step,
                                      fail_inside_key=fail_inside_key)

    def _commit_block(self, block_index: int, block_id: str, staged_items: Sequence[StagedTaskArtifacts], *,
                      skipped: Sequence[str], fail_after_step: int | None, fail_inside_key: str | None) -> dict[str, Any]:
        self._recover()
        k = self.current_index()
        n_blocks = self.blocks_committed()
        if n_blocks > block_index:
            meta = self._block_meta(block_id)
            if meta is None or int(meta.get("blocks_committed", -1)) != block_index + 1:
                raise StreamCorruptionError(f"{n_blocks} blocks are committed but {block_id} is not block {block_index} among them")
            return dict(meta.get("summary") or {})
        if n_blocks != block_index:
            raise StreamCorruptionError(f"cannot commit {block_id} (block {block_index}) after {n_blocks} committed blocks")
        ordered = sorted(staged_items, key=lambda s: (s.task_time, s.task_id))
        for st in ordered:
            if st.split != SplitKind.DEV.value:
                raise SplitRoutingError(f"block commit refused non-DEV task {st.task_id} ({st.split})")
        src = self.state_root / _version_name(k)
        tmp = self.state_root / f"{_version_name(k + 1)}.tmp"
        if tmp.exists():
            shutil.rmtree(tmp)
        copy_tree(src, tmp)
        for stale in ("commit.json",):
            if (tmp / stale).exists():
                (tmp / stale).unlink()
        snap_path = self._snapshot_path(block_id)
        as_of = float(json.loads(snap_path.read_text(encoding="utf-8"))["as_of_time"]) if snap_path.is_file() else \
            max(float(self.clock()), float(_ArmState(src, self).commit.get("commit_horizon") or 0.0) + 1.0)
        journal = DecisionJournal(self.blocks_dir / block_id / "decisions.jsonl", identity=stable_digest(self._identity()),
                                  guard=self.before_model_call)
        lazy = LazyCommitRoles(self.commit_roles_factory) if self.commit_roles_factory is not None else None
        with lazy if lazy is not None else nullcontext():
            cons_fn = lazy.consolidator if lazy is not None else self.consolidator_fn
            dedup_fn = lazy.dedup if lazy is not None else self.bank_dedup_fn
            roles = _journaled_roles(cons_fn, dedup_fn, journal)
            summary = _apply_block(self, _ArmState(tmp, self), block_index, block_id, ordered, as_of=as_of, roles=roles,
                                   fail_after_step=fail_after_step, fail_inside_key=fail_inside_key)
        summary["commit_decisions"] = {"called": journal.called, "replayed": journal.replayed,
                                       "role_gateway_starts": lazy.started if lazy is not None else 0}
        summary["skipped_tasks"] = sorted(skipped)
        meta = {
            "version": k + 1,
            "from_version": k,
            "kind": "block",
            "blocks_committed": block_index + 1,
            "block_id": block_id,
            "infra_epoch": self.infra_epoch,
            "tasks": [st.task_id for st in ordered],
            "skipped": sorted(skipped),
            "commit_horizon": summary["commit_horizon"],
            "bank_snapshot_id": summary.get("bank_snapshot_id", ""),
            "improver_snapshot_id": summary.get("improver_snapshot_id", ""),
            "summary": summary,
        }
        self._publish(tmp, k, meta)
        return summary

    def _publish(self, tmp: Path, k: int, meta: Mapping[str, Any]) -> None:
        """Seal the temporary copy of version k as version k+1, then switch CURRENT (the P20 commit point)."""
        (tmp / "commit.json").write_text(json.dumps(dict(meta), indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")
        fsync_tree(tmp)
        durable_rename(tmp, self.state_root / _version_name(k + 1))
        atomic_write_text(self.state_root / "CURRENT", _version_name(k + 1) + "\n")

    # ── operator actions ─────────────────────────────────────────────────────────────────────

    @staticmethod
    def _apply_operator_action(arch: HarnessArchive, action: str, kw: Mapping[str, Any]) -> dict[str, Any]:
        if action == "restore":
            return arch.restore_from_research(str(kw["tree_id"]), evict_if_needed=bool(kw.get("evict_if_needed", False)),
                                              genericity_review=kw.get("genericity_review")).to_dict()
        gate_id = kw.get("gate_evidence_id")
        if kw.get("gate_evaluation") is not None:
            gate_id = str(arch.record_gate_evaluation(dict(kw["gate_evaluation"]))["gate_evaluation_id"])
        return dict(arch.promote_daily_champion(str(kw["tree_id"]), gate_evidence_id=gate_id,
                                                operator_approved=bool(kw.get("operator_approved")),
                                                config_digest=kw.get("config_digest")))

    OPERATOR_ACTIONS = ("restore", "promote-daily")

    def operator_action(self, action: str, **kw: Any) -> dict[str, Any]:
        """An operator decision on the stream's archive (restore a `research` entry after a genericity review,
        or promote the daily champion), published as its own immutable version. Published versions are
        never modified in place; a block that is in progress commits on top of this version."""
        if action not in self.OPERATOR_ACTIONS:
            raise ValueError(f"unknown operator action {action!r}; known: {list(self.OPERATOR_ACTIONS)}")
        with self.writer():
            self._recover()
            k = self.current_index()
            tmp = self.state_root / f"{_version_name(k + 1)}.tmp"
            if tmp.exists():
                shutil.rmtree(tmp)
            copy_tree(self.state_root / _version_name(k), tmp)
            (tmp / "commit.json").unlink()
            try:
                result = self._apply_operator_action(HarnessArchive(tmp / "archive", **dict(self._archive_kwargs)), action, kw)
            except BaseException:
                shutil.rmtree(tmp, ignore_errors=True)  # refused: nothing is published
                raise
            prev = self._meta(k)
            meta = {
                "version": k + 1, "from_version": k, "kind": "operator", "action": action,
                "arguments": {key: v for key, v in sorted(kw.items()) if key != "gate_evaluation"},
                "blocks_committed": int(prev.get("blocks_committed", 0)), "block_id": None, "tasks": [], "skipped": [],
                "commit_horizon": prev.get("commit_horizon", 0.0), "bank_snapshot_id": prev.get("bank_snapshot_id", ""),
                "improver_snapshot_id": prev.get("improver_snapshot_id", ""), "result": result,
            }
            self._publish(tmp, k, meta)
            return {"state_version": _version_name(k + 1), "action": action, "result": result}

    def seed_improver(self, seed: Mapping[str, Any]) -> dict[str, Any] | None:
        """Qualification: admit operator-supplied improver lessons before block 1, as their own published version.

        `seed` is `{"source": ..., "candidates": [{"candidate": <LessonCandidate dict>, "pointers": [[id, kind,
        class], ...]}]}`, the format of a staged task's `improver_lesson_candidates`. They go through the block-end
        path: pointers registered, then `LibraryConsolidator` with the stream's consolidator (journaled, so a retry
        reuses its decisions) and active cap. A persisted improver snapshot makes them retrievable from block 1.
        Idempotent: a stream already seeded with the same digest returns None; another seed, or a seed after a
        committed block, is refused."""
        digest = stable_digest(dict(seed))
        with self.writer():
            self._recover()
            for n in range(self.current_index() + 1):
                m = self._meta(n)
                if m.get("kind") == "operator" and m.get("action") == "seed-improver":
                    if (m.get("arguments") or {}).get("seed_digest") != digest:
                        raise StreamCorruptionError("this stream's improver library was seeded with another seed")
                    return None
            if self.blocks_committed() != 0:
                raise StreamCorruptionError("the improver library can only be seeded before the first block")
            k = self.current_index()
            prev = self._meta(k)
            tmp = self.state_root / f"{_version_name(k + 1)}.tmp"
            if tmp.exists():
                shutil.rmtree(tmp)
            copy_tree(self.state_root / _version_name(k), tmp)
            (tmp / "commit.json").unlink()
            try:
                result = self._seed_improver_into(tmp, seed, digest, after=float(prev.get("commit_horizon") or 0.0))
            except BaseException:
                shutil.rmtree(tmp, ignore_errors=True)
                raise
            meta = {
                "version": k + 1, "from_version": k, "kind": "operator", "action": "seed-improver",
                "arguments": {"seed_digest": digest, "source": seed.get("source"), "candidates": len(seed.get("candidates") or ())},
                "blocks_committed": int(prev.get("blocks_committed", 0)), "block_id": None, "tasks": [], "skipped": [],
                "commit_horizon": result["commit_horizon"], "bank_snapshot_id": prev.get("bank_snapshot_id", ""),
                "improver_snapshot_id": result["improver_snapshot_id"], "result": result,
                "summary": {"improver_consolidation": result["improver_consolidation"]},
            }
            self._publish(tmp, k, meta)
            return {"state_version": _version_name(k + 1), "action": "seed-improver", "result": result}

    def _seed_improver_into(self, tmp: Path, seed: Mapping[str, Any], digest: str, *, after: float) -> dict[str, Any]:
        st = _ArmState(tmp, self)
        items = []
        for c in seed.get("candidates") or ():
            cand = dict(c.get("candidate", c))
            # Into this stream's improver scope, as its own reflection would write it (`<scope>/<repository>`).
            cand["scope"] = f"{self.improver_scope}/{cand.get('domain')}" if cand.get("domain") else self.improver_scope
            items.append({**dict(c), "candidate": cand})
        for item in items:
            for pid, kind, ecls in item.get("pointers") or ():
                if not st.improver_store.has_pointer(pid):
                    st.improver_store.register_pointer(pid, kind=kind, evidence_class=EvidenceClass(ecls))
        t = max(float(self.clock()), after + 1.0)
        journal = DecisionJournal(self.out_dir / "seed_improver" / "decisions.jsonl", identity=f"{stable_digest(self._identity())}:{digest}",
                                  guard=self.before_model_call)
        lazy = LazyCommitRoles(self.commit_roles_factory) if self.commit_roles_factory is not None else None
        with lazy if lazy is not None else nullcontext():
            roles = _journaled_roles(lazy.consolidator if lazy is not None else self.consolidator_fn, None, journal)
            cons = _consolidate_improver(self, st, [(None, c) for c in items], record_time=t, block_id="seed-improver",
                                         proposal_fn=roles.consolidator_fn)
        horizon = t + 1.0
        return {"improver_consolidation": cons, "commit_horizon": horizon,
                "improver_snapshot_id": st.improver_store.create_snapshot(as_of_time=horizon, persist=True).snapshot_id,
                "decisions": {"called": journal.called, "replayed": journal.replayed,
                              "role_gateway_starts": lazy.started if lazy is not None else 0}}

    # ── decision L: re-screening research entries ────────────────────────────────────────────

    def _origin_fix_identifiers(self, task_id: str) -> tuple[list[str] | None, str | None]:
        """`(fix identifiers, None)` of a committed origin task for a re-screen, or `(None, why)` when they cannot be
        read. Kernel-only: the task is routed through the split manifests first and only a DEV bundle is opened; a
        bundle without a fix patch screens with no identifiers, as its derivation did."""
        from .user_manifest import load_split_index

        try:
            manifests = self._manifests(required=self.require_manifest)
        except ManifestMissingError as exc:
            return None, str(exc)
        if manifests:
            info = load_split_index(manifests).get(task_id)
            if info is None or info.split != SplitKind.DEV:
                return None, f"origin task {task_id} is not a DEV task of the split manifests (never opened)"
        bundle = next((Path(r) / task_id for r in self.task_roots if (Path(r) / task_id).is_dir()), None)
        if bundle is None:
            return None, f"origin task {task_id} is not under the stream's task roots"
        if not (bundle / "task_meta.json").is_file():
            # TaskSpec bundles: the identifiers the task's derivation screened with, as staged with the task (the
            # reference fix when the bundle has one, else the selected diff); none when nothing was staged.
            staged = sorted(self.blocks_dir.glob(f"*/staging/{task_id}.json"))
            if not staged:
                return [], None
            try:
                rec = json.loads(staged[-1].read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                return None, f"staged record of {task_id}: {type(exc).__name__}: {exc}"[:300]
            return [str(x) for x in rec.get("fix_identifiers") or ()], None
        from .archive import fix_identifiers_from_patch
        from .evo_runner import fix_patch_text
        from .tasks import PreparedJavaTask

        try:
            return list(fix_identifiers_from_patch(fix_patch_text(PreparedJavaTask.load(bundle)))), None
        except Exception as exc:  # noqa: BLE001 - recorded on the entry; the re-screen fails, nothing is guessed
            return None, f"{type(exc).__name__}: {exc}"[:300]

    def _journaled_splitter(self, journal: DecisionJournal | None) -> Callable[[Mapping[str, str]], list[dict[str, str]]] | None:
        """The commit-time fact splitter (`rescreen_splitter_factory`), its answers journaled like every commit-time model
        call (a retried commit replays them). A failed call is reported to the screen as the splitter not running."""
        if self.rescreen_splitter_factory is None:
            return None
        from .archive import FactSplitterError

        repo = self.repository or "the repository"
        made: dict[str, Any] = {}

        def call(files: Mapping[str, str]) -> list[dict[str, str]]:
            if "fn" not in made:
                made["fn"] = self.rescreen_splitter_factory(repo)
            return [dict(s) for s in made["fn"](files)]

        def split(files: Mapping[str, str]) -> list[dict[str, str]]:
            inputs = {"purpose": "rescreen", "repo": repo, "files": dict(sorted(files.items()))}
            try:
                if journal is None:
                    return call(files)
                return journal.call("fact_splitter", inputs, lambda: call(files), encode=lambda x: [dict(s) for s in x],
                                    decode=lambda x: [dict(s) for s in x])
            except (FactSplitterError, SpendCapReached):
                raise
            except Exception as exc:  # noqa: BLE001 - the screen records that the splitter did not run
                raise FactSplitterError(f"splitter call failed: {type(exc).__name__}: {exc}"[:300]) from exc

        return split

    def rescreen_research_into(self, arch: HarnessArchive, journal: DecisionJournal | None, *, at: str, limit: int | None,
                               tree_ids: Sequence[str] | None = None) -> dict[str, Any]:
        """Re-screen `arch`'s eligible research entries (`[archive] rescreen_classes`, judged under another screen
        version; oldest first, at most `limit`), or exactly `tree_ids`; every decision is returned and recorded on its
        entry."""
        from .archive import GENERICITY_SCREEN_VERSION

        classes = [str(c) for c in self.archive_settings.get("rescreen_classes") or ()]
        if tree_ids:
            bad = [t for t in tree_ids if t not in arch.entries or arch.entries[t].status != "research"]
            if bad:
                raise ValueError(f"not research entries of this archive: {bad}")
            eligible = [arch.entries[t] for t in dict.fromkeys(tree_ids)]
            todo = eligible
        else:
            eligible = arch.rescreen_eligible(classes=classes)
            todo = eligible if limit is None else eligible[: max(0, int(limit))]
        splitter = self._journaled_splitter(journal)
        decisions = []
        for e in todo:
            ids, err = self._origin_fix_identifiers(e.origin_task_id)
            decisions.append(arch.rescreen_entry(e.tree_id, fix_identifiers=ids, splitter_fn=splitter, at=at, epoch=self.infra_epoch,
                                                 inputs_error=err))
        return {
            "screen_version": GENERICITY_SCREEN_VERSION, "classes": classes, "limit": limit,
            "eligible": [e.tree_id for e in eligible], "deferred": [e.tree_id for e in eligible[len(todo):]],
            "rescreened": decisions, "passed": [d["tree_id"] for d in decisions if d["passed"]],
            "failed": [d["tree_id"] for d in decisions if not d["passed"]],
        }

    def rescreen_research(self, *, dry_run: bool = False, tree_ids: Sequence[str] | None = None,
                          limit: int | None = None) -> dict[str, Any]:
        """Operator action (decision L): re-screen research entries now, published as its own immutable version.

        Eligible: `[archive] rescreen_classes` judged under another screen version (all of them unless `limit`), or
        exactly `tree_ids` (any research entry). The screen's model calls go through a decision journal keyed by the
        target version (`operator/vNNNN-rescreen/decisions.jsonl`), so a retried command replays them. Passing entries
        meet the normal promotion rules at once. `dry_run` lists what would be re-screened (no model call, no write).
        """
        from .archive import GENERICITY_SCREEN_VERSION

        if dry_run:
            arch = self.archive
            classes = [str(c) for c in self.archive_settings.get("rescreen_classes") or ()]
            if tree_ids:
                bad = [t for t in tree_ids if t not in arch.entries or arch.entries[t].status != "research"]
                if bad:
                    raise ValueError(f"not research entries of this archive: {bad}")
                todo = [arch.entries[t] for t in dict.fromkeys(tree_ids)]
            else:
                todo = arch.rescreen_eligible(classes=classes)
                todo = todo if limit is None else todo[: max(0, int(limit))]
            return {
                "dry_run": True, "screen_version": GENERICITY_SCREEN_VERSION, "classes": classes,
                "state_version": _version_name(self.current_index()),
                "would_rescreen": [{"tree_id": e.tree_id, "research_class": e.research_class, "inferred": e.research_class_inferred,
                                    "screen_version": e.screen_version, "origin_task_id": e.origin_task_id,
                                    "status_reason": e.status_reason} for e in todo],
                "research": {e.tree_id: {"research_class": e.research_class, "inferred": e.research_class_inferred,
                                         "screen_version": e.screen_version}
                             for e in arch.entries.values() if e.status == "research"},
            }
        with self.writer():
            self._recover()
            k = self.current_index()
            tmp = self.state_root / f"{_version_name(k + 1)}.tmp"
            if tmp.exists():
                shutil.rmtree(tmp)
            copy_tree(self.state_root / _version_name(k), tmp)
            (tmp / "commit.json").unlink()
            at = f"operator:{_version_name(k + 1)}"
            journal = DecisionJournal(self.out_dir / "operator" / f"{_version_name(k + 1)}-rescreen" / "decisions.jsonl",
                                      identity=f"operator-rescreen:{_version_name(k + 1)}", guard=self.before_model_call)
            try:
                arch = HarnessArchive(tmp / "archive", **dict(self._archive_kwargs))
                result = self.rescreen_research_into(arch, journal, at=at, limit=limit, tree_ids=tree_ids)
                result["promotion"] = arch.promote_block_candidates(at, epoch=self.infra_epoch) if result["passed"] else {}
            except BaseException:
                shutil.rmtree(tmp, ignore_errors=True)  # refused or failed: nothing is published
                raise
            result["decisions"] = {"called": journal.called, "replayed": journal.replayed}
            prev = self._meta(k)
            meta = {
                "version": k + 1, "from_version": k, "kind": "operator", "action": "rescreen",
                "arguments": {"tree_ids": list(tree_ids or ()), "limit": limit},
                "blocks_committed": int(prev.get("blocks_committed", 0)), "block_id": None, "tasks": [], "skipped": [],
                "commit_horizon": prev.get("commit_horizon", 0.0), "bank_snapshot_id": prev.get("bank_snapshot_id", ""),
                "improver_snapshot_id": prev.get("improver_snapshot_id", ""), "result": result,
            }
            self._publish(tmp, k, meta)
            return {"state_version": _version_name(k + 1), "action": "rescreen", "result": result}

    # ── stream definition ────────────────────────────────────────────────────────────────────

    def _default_refit(self, entries: Sequence[RegistryEntry], block_id: str, previous: FitnessVersion) -> FitnessVersion:
        return default_fitness_refit(entries, block_id, previous, task_roots=self.task_roots,
                                     manifest_paths=self._manifests(required=False))

    def _manifests(self, *, required: bool = True) -> tuple[Path, ...]:
        """The split manifests: given ones, else `[paths] manifests` of the resolved configuration."""
        if self.manifest_paths:
            return self.manifest_paths
        from .config import load_config

        configured = tuple(Path(m) for m in load_config().section("paths").get("manifests") or ())
        if not configured and required:
            raise ManifestMissingError("no split manifests: pass --manifest (repeatable) or set [paths] manifests in a "
                                       "config file; routing fails closed (no implicit DEV)")
        return configured

    def _defined_schema(self) -> str | None:
        if not self.definition_path.is_file():
            return None
        return str((json.loads(self.definition_path.read_text(encoding="utf-8")).get("identity") or {}).get("schema") or "")

    def _identity(self) -> dict[str, Any]:
        extra, schema = self.identity_extra, STREAM_SCHEMA
        if self.legacy_identity is not None:
            defined = self._defined_schema()
            if defined in LEGACY_STREAM_SCHEMAS:
                extra, schema = self.legacy_identity, defined
        out = compose_stream_identity(
            schema=schema, arm=self.arm_name, start_mode=self.start_mode, block_size=self.block_size,
            mechanisms=self.mechanisms, infra_epoch=self.infra_epoch, exec_scope=self.exec_scope,
            improver_scope=self.improver_scope, repository=self.repository, b3_mode=self.b3_mode,
            b3_epsilon=self.b3_epsilon, extra=extra,
        )
        if self.from_state is not None:
            fs = self.from_state_lineage()
            if fs is not None:
                out["from_state"] = {
                    "source_state_dir": fs["source_state_dir"],
                    "source_version": fs["source_version"],
                    "source_infra_epoch": fs["source_infra_epoch"],
                    "source_state_digest": fs["source_state_digest"],
                    "epoch_boundary": fs["epoch_boundary"],
                }
        return out

    def _stored_library_domain(self, from_state: Path | None) -> str | None:
        """The Harness2 library domain this stream already uses: the latest block snapshot's, else the single domain
        directory of the library of the current state version (or of the `from_state` version it continues)."""
        for p in sorted((self.out_dir / "blocks").glob("*/snapshot.json"), reverse=True):
            try:
                dom = json.loads(p.read_text(encoding="utf-8")).get("library_domain")
            except (OSError, ValueError):
                continue
            if dom:
                return str(dom)
        cur = self.out_dir / "state" / "CURRENT"
        libs = [self.out_dir / "state" / cur.read_text(encoding="utf-8").strip() / "library"] if cur.is_file() else []
        libs += [Path(from_state) / "library"] if from_state is not None else []
        for lib in libs:
            doms = sorted(p.name for p in lib.iterdir() if p.is_dir()) if lib.is_dir() else []
            if len(doms) == 1:
                return doms[0]
        return None

    def _note_task_repositories(self, tasks: Sequence[BlockTaskInput]) -> None:
        for t in tasks:
            repo = str((t.payload or {}).get("repository") or "")
            if repo:
                self._task_repositories[t.task_id] = repo

    def task_repositories(self, staged: Sequence[StagedTaskArtifacts] = ()) -> dict[str, str]:
        """task id -> repository for every task of the stream: the task inputs of this run, the staged artifacts of the
        committed blocks and `staged` (their `telemetry.repository`). Promotion routes lessons of a mixed-repository
        stream with it (`repository_of`)."""
        out: dict[str, str] = {}
        for meta in self.committed_blocks():
            for tid in meta.get("tasks") or ():
                sp = self._staged(str(meta.get("block_id") or ""), tid)
                if sp.is_file():
                    repo = (json.loads(sp.read_text(encoding="utf-8")).get("telemetry") or {}).get("repository")
                    if repo:
                        out[tid] = str(repo)
        for a in staged:
            if a.telemetry.get("repository"):
                out[a.task_id] = str(a.telemetry["repository"])
        return {**out, **self._task_repositories}

    def _bind_content(self, t: BlockTaskInput) -> BlockTaskInput:
        """Record the bundle's content digest in the task (part of the stream definition)."""
        bundle = t.payload.get("bundle")
        if not bundle or t.payload.get("content_digest"):
            return t
        key = str(Path(bundle).resolve())
        if key not in self._digests:
            self._digests[key] = task_content_digest(Path(bundle))
        return BlockTaskInput(t.task_id, t.group_id, t.task_time, t.split, t.band, t.failure_class,
                              {**dict(t.payload), "content_digest": self._digests[key]}, t.task_type)

    def _route(self, tasks: Sequence[BlockTaskInput]) -> list[BlockTaskInput]:
        """Tier A1: the split manifests (merged, `user_manifest.load_split_index`) decide splits and groups before
        any bundle is read; non-DEV, unlisted and screen-excluded tasks are refused."""
        from .user_manifest import load_split_index

        self._note_task_repositories(tasks)
        if not self.require_manifest and not self.manifest_paths:
            for t in tasks:
                if t.split != SplitKind.DEV:
                    raise SplitRoutingError(f"learning stream refused {t.split.value} task {t.task_id}")
            return [self._bind_content(t) for t in tasks]
        index = load_split_index(self._manifests())
        for t in tasks:
            info = index.get(t.task_id)
            if info is None:
                raise SplitRoutingError(f"task {t.task_id!r} is not in any split manifest; refused (Tier A1)")
            if info.split != SplitKind.DEV or t.split != SplitKind.DEV:
                raise SplitRoutingError(f"learning stream refused {info.split.value} task {t.task_id}")
            if t.task_id in index.excluded:
                raise SplitRoutingError(f"learning stream refused screen-excluded task {t.task_id}: {index.excluded[t.task_id]}")
        out: list[BlockTaskInput] = []
        for t in (self._bind_content(t) for t in tasks):
            info = index.infos[t.task_id]
            out.append(BlockTaskInput(t.task_id, info.group_id, t.task_time, SplitKind.DEV, t.band, t.failure_class,
                                      dict(t.payload), t.task_type))
        return out

    def _blocks_of(self, tasks: Sequence[BlockTaskInput], start: int, *, order: str | None = None) -> list[dict[str, Any]]:
        """Blocks of `tasks` in task-time order (or in the given order with `task_order="given"`), numbered from
        `start`. A new definition (`start == 0`) begins with the warm-up blocks (`warmup_blocks` of
        `warmup_block_size` tasks, 0 meaning one wave of `parallel`); appended blocks (`start > 0`) are all of the
        regular `block_size`."""
        given = (order or self.task_order) == "given"
        ordered = list(tasks) if given else sorted(tasks, key=lambda t: (t.task_time, t.group_id, t.task_id))
        warmup = (self.warmup_blocks, self.warmup_block_size or self.parallel) if start == 0 else (0, 0)
        sizes = block_sizes(len(ordered), self.block_size, *warmup)
        out, i = [], 0
        for n, size in enumerate(sizes):
            out.append({"block_id": f"block-{start + n:03d}", "tasks": [_task_record(t) for t in ordered[i : i + size]]})
            i += size
        return out

    @staticmethod
    def defined_task_count(out_dir: Path) -> int:
        path = Path(out_dir) / "stream.json"
        if not path.is_file():
            return 0
        return sum(len(b["tasks"]) for b in json.loads(path.read_text(encoding="utf-8"))["blocks"])

    def definition(self) -> dict[str, Any] | None:
        return json.loads(self.definition_path.read_text(encoding="utf-8")) if self.definition_path.is_file() else None

    def define(self, tasks: Sequence[BlockTaskInput], *, append: bool = False) -> dict[str, Any]:
        """Create `stream.json`, or check a resume against it, or append new tasks as new blocks.

        A resume must request exactly the defined blocks with the same identity; anything else raises
        `StreamDefinitionError` before any task runs. `append=True` keeps the existing blocks unchanged and
        adds the tasks not yet in the stream as new blocks after them (already-present tasks must match).
        """
        with self.writer():
            return self._define(tasks, append=append)

    def _with_metadata(self, d: dict[str, Any]) -> dict[str, Any]:
        """`d` with this run's non-identity metadata (config sources, settings origin, run locations); written only
        when it changed, so a moved or re-configured stream records where it now runs."""
        if not self.metadata:
            return d
        return {**d, "metadata": {**dict(d.get("metadata") or {}), **self.metadata}}

    def _define(self, tasks: Sequence[BlockTaskInput], *, append: bool) -> dict[str, Any]:
        routed = self._route(tasks)
        identity = self._identity()
        current = self.definition()
        if current is None:
            if append:
                raise StreamDefinitionError("nothing to append to: this stream has no definition yet")
            d = self._with_metadata({"identity": identity, "blocks": self._blocks_of(routed, 0),
                                     **({"task_order": "given"} if self.task_order == "given" else {})})
            atomic_write_json(self.definition_path, d)
            return d
        if current["identity"] != identity:
            diff = sorted(k for k in set(current["identity"]) | set(identity) if current["identity"].get(k) != identity.get(k))
            hint = ("; `evoh config from-stream` writes a config file that reproduces a stream's recorded settings"
                    if current["identity"].get("schema") != identity.get("schema") or "settings" in diff or "config_digest" in diff else "")
            raise StreamDefinitionError(f"resume with a different stream identity (fields {diff}); refusing{hint}")
        known = {t["task_id"]: t for b in current["blocks"] for t in b["tasks"]}
        if append:
            for t in routed:
                if t.task_id in known and known[t.task_id] != _task_record(t):
                    raise StreamDefinitionError(f"append: {t.task_id} is already in the stream with other attributes")
            new = [t for t in routed if t.task_id not in known]
            if not new:
                return self._refresh_metadata(current)
            # The stored definition decides the order of appended blocks, whatever this invocation's flag says.
            blocks = self._blocks_of(new, len(current["blocks"]), order=str(current.get("task_order") or "time"))
            d = self._with_metadata({**current, "blocks": list(current["blocks"]) + blocks})
            atomic_write_json(self.definition_path, d)
            return d
        # A resume names exactly the defined tasks with the same records; block membership comes from
        # stream.json (never re-chunked, so a short block left by an append stays as it is).
        requested = [_task_record(t) for t in routed]
        req_ids = [r["task_id"] for r in requested]
        if len(set(req_ids)) != len(req_ids):
            raise StreamDefinitionError(f"resume names a task twice: {sorted({i for i in req_ids if req_ids.count(i) > 1})}")
        req = {r["task_id"]: r for r in requested}
        if req != known:
            missing, extra = sorted(set(known) - set(req)), sorted(set(req) - set(known))
            changed = sorted(i for i in set(req) & set(known) if req[i] != known[i])
            raise StreamDefinitionError(
                f"resume requested a different stream than stream.json defines (missing {missing}, new {extra}, changed "
                f"{changed}); use the same tasks, or --append to add new tasks as new blocks"
            )
        return self._refresh_metadata(current)

    def _refresh_metadata(self, current: dict[str, Any]) -> dict[str, Any]:
        d = self._with_metadata(current)
        if d != current:
            atomic_write_json(self.definition_path, d)
        return d

    # ── stream ───────────────────────────────────────────────────────────────────────────────

    def lid_reference_runs(self) -> list[Any]:
        """Labelled executor runs of COMMITTED blocks, in time order (D-7 LID neighbours for editor views)."""
        from .lid_telemetry import REWARD_KIND_T0, ReferenceRun, observable_t0_reward

        refs: list[Any] = []
        for meta in self.committed_blocks():
            block_id = str(meta.get("block_id") or "")
            for tid in meta.get("tasks") or ():
                sp = self.blocks_dir / block_id / "staging" / f"{tid}.json"
                if not sp.is_file():
                    continue
                art = json.loads(sp.read_text(encoding="utf-8"))
                tele = art.get("telemetry") or {}
                rewards = tele.get("rewards") or {}
                epochs = tele.get("run_epochs") or {}
                epoch = str((art.get("identity_stamp") or {}).get("infra_epoch") or self.infra_epoch)
                t0 = tele.get("t0_passed") or {}
                for run_id, traj in sorted((tele.get("trajectories") or {}).items()):
                    if not Path(traj).is_file():
                        continue
                    hidden = rewards.get(run_id)
                    # Success (the similarity pool) is the committed DEV label; the compared reward is the
                    # observable T0 result, the same kind an active task's run can supply.
                    refs.append(ReferenceRun(
                        run_id=run_id, epoch_id=str(epochs.get(run_id) or epoch), task_id=tid,
                        trajectory_text=Path(traj).read_text(encoding="utf-8", errors="replace"),
                        reward=observable_t0_reward(t0.get(run_id)), success=hidden is not None and float(hidden) >= 1.0,
                        reward_kind=REWARD_KIND_T0,
                    ))
        return refs

    def _stopping(self) -> bool:
        return self.stop_event is not None and self.stop_event.is_set()

    def _unless_stopping(self, task_runner: BlockTaskRunnerFn) -> BlockTaskRunnerFn:
        """`task_runner`, refused once a stop was requested (a queued task never starts after SIGTERM/SIGHUP)."""
        def run(t: BlockTaskInput, snap: BlockSnapshot, work_dir: Path) -> StagedTaskArtifacts:
            if self._stopping():
                raise StreamInterrupted(f"{t.task_id}: not started: stop requested")
            return task_runner(t, snap, work_dir)

        return run

    def _staged(self, block_id: str, task_id: str) -> Path:
        return self.blocks_dir / block_id / "staging" / f"{task_id}.json"

    # ── disk guard (outside the commit protocol; module docs) ───────────────────────────────

    def disk_paths(self) -> list[Path]:
        """The filesystems the free-disk preflight covers: executor workspaces, run directories and `TMPDIR`."""
        return [self.workspace_root, self.blocks_dir, Path(tempfile.gettempdir())]

    def _disk_preflight(self, where: str) -> dict[str, Any]:
        """Raise `DiskSpaceLow` (and record `DISK_LOW.json`) when a covered filesystem is below the floor."""
        check = disk_check(self.disk_paths(), self.min_free_disk_gb)
        if not check["ok"]:
            atomic_write_json(self.out_dir / DISK_LOW_MARKER, {"at": time.time(), "before": where, **check})
            raise DiskSpaceLow(check["reason"])
        return check

    def _with_disk_preflight(self, task_runner: BlockTaskRunnerFn) -> BlockTaskRunnerFn:
        """`task_runner`, refused before it starts when the disk is below the floor (no task starts mid-way)."""
        def run(t: BlockTaskInput, snap: BlockSnapshot, work_dir: Path) -> StagedTaskArtifacts:
            self._disk_preflight(f"task {t.task_id}")
            return task_runner(t, snap, work_dir)

        return run

    def prune_committed_workspaces(self, block_id: str) -> dict[str, Any]:
        """Remove the executor workspaces of `block_id`'s committed tasks once its version is published (best-effort).

        Only a block a published version records (`_block_meta`) is pruned, and only its `tasks` (never `skipped`
        ones). The candidates are the `workspace_dir` and `maven_local_repo` of every `executor_env.json` under the
        task's `blocks/<block>/work/<task>/` directory; each must be a plain `w<10 hex>[.m2]` directory inside this
        stream's workspace root. Never raises; each pass that did something is appended to
        `blocks/<block>/workspace_prune.jsonl`.
        """
        rec: dict[str, Any] = {"block_id": block_id, "at": time.time(), "removed": [], "bytes_freed": 0, "refused": [],
                               "errors": []}
        try:
            if self.keep_workspaces:
                return {**rec, "kept": f"{KEEP_STREAM_WORKSPACES_ENV} or keep_workspaces"}
            meta = self._block_meta(block_id)
            if meta is None:
                return {**rec, "skipped": "block not published"}
            root = os.path.realpath(self.workspace_root)
            for task_id in meta.get("tasks") or ():
                work = self.blocks_dir / block_id / "work" / task_work_slug(str(task_id))
                if not work.is_dir() or work.is_symlink():
                    continue
                for dirpath, dirnames, filenames in os.walk(work, followlinks=False):
                    dirnames[:] = [d for d in dirnames if not os.path.islink(os.path.join(dirpath, d))]
                    if "executor_env.json" not in filenames:
                        continue
                    try:
                        doc = json.loads(Path(dirpath, "executor_env.json").read_text(encoding="utf-8"))
                    except (OSError, ValueError) as exc:
                        rec["errors"].append(f"{dirpath}: {type(exc).__name__}")
                        continue
                    for key in _RUN_DIR_KEYS:
                        raw = doc.get(key) if isinstance(doc, Mapping) else None
                        if not raw:
                            continue
                        p = Path(str(raw))
                        if not p.is_absolute() or (not p.exists() and not p.is_symlink()):
                            continue
                        real = os.path.realpath(p)
                        if (p.is_symlink() or not p.is_dir() or not _PRUNABLE_RUN_DIR_RE.match(p.name)
                                or not real.startswith(root + os.sep)):
                            rec["refused"].append(str(p))
                            continue
                        try:
                            size = _tree_bytes(p)
                            _force_rmtree(p)
                        except OSError as exc:
                            rec["errors"].append(f"{p}: {type(exc).__name__}: {exc}"[:300])
                            continue
                        rec["removed"].append(os.path.relpath(real, root))
                        rec["bytes_freed"] += size
        except Exception as exc:  # noqa: BLE001 - best-effort: publication already happened and stands
            rec["errors"].append(f"{type(exc).__name__}: {exc}"[:300])
        try:
            if rec["removed"] or rec["errors"] or rec["refused"]:
                with (self.blocks_dir / block_id / WORKSPACE_PRUNE_RECORD).open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(rec, sort_keys=True) + "\n")
        except OSError:
            pass
        return rec

    def close_partial(self, block_index: int) -> dict[str, Any]:
        """Operator action: commit block `block_index` with its staged tasks, recording the rest as skipped."""
        with self.writer():
            return self._close_partial(block_index)

    def _close_partial(self, block_index: int) -> dict[str, Any]:
        d = self.definition()
        if d is None or block_index >= len(d["blocks"]):
            raise StreamDefinitionError(f"no block {block_index} in this stream")
        blk = d["blocks"][block_index]
        staged = [StagedTaskArtifacts.from_dict(json.loads(self._staged(blk["block_id"], t["task_id"]).read_text(encoding="utf-8")))
                  for t in blk["tasks"] if self._staged(blk["block_id"], t["task_id"]).is_file()]
        skipped = [t["task_id"] for t in blk["tasks"] if not self._staged(blk["block_id"], t["task_id"]).is_file()]
        if not staged:
            raise StreamDefinitionError(f"{blk['block_id']} has no staged task to commit")
        summary = self.commit_block_atomic(block_index, blk["block_id"], staged, skipped=skipped)
        self.prune_committed_workspaces(blk["block_id"])  # after publication; best-effort
        return summary

    def run_stream(
        self,
        tasks: Sequence[BlockTaskInput],
        task_runner: BlockTaskRunnerFn,
        *,
        stop_after_blocks: int | None = None,
        append: bool = False,
    ) -> dict[str, Any]:
        """Run the defined blocks in order: parallel tasks on the frozen snapshot, then one atomic commit.

        - A task that fails (not a spend cap) leaves its block uncommitted; the stream stops so a resume can
          retry it. Its siblings' staged evidence is kept.
        - On the spend cap the stream stops with the block uncommitted and everything staged kept; a resume
          with more budget completes it (or `close_partial` commits it explicitly).
        """
        with self.writer():
            return self._run_stream(tasks, task_runner, stop_after_blocks=stop_after_blocks, append=append)

    def _run_stream(self, tasks: Sequence[BlockTaskInput], task_runner: BlockTaskRunnerFn, *,
                    stop_after_blocks: int | None, append: bool) -> dict[str, Any]:
        d = self._define(tasks, append=append)
        self._recover()
        k = self.blocks_committed()
        if k > len(d["blocks"]):
            raise StreamCorruptionError(f"{k} committed blocks but the definition has {len(d['blocks'])}")
        spent = 0.0
        block_reports: list[dict[str, Any]] = []
        all_decisions: list[dict[str, Any]] = []
        stamp_problems: dict[str, list[str]] = {}
        errors: list[str] = []
        capped = False
        interrupted = False
        disk_low = False
        disk_reason = ""
        pruned: list[dict[str, Any]] = []
        by_id = {t.task_id: t for t in self._route(tasks)} if tasks else {}

        def prune(block_id: str) -> None:
            """After publication only (P20 is unaffected): the block's committed tasks' executor workspaces."""
            rec = self.prune_committed_workspaces(block_id)
            if rec["removed"] or rec["errors"] or rec["refused"]:
                pruned.append({"block_id": block_id, "removed": len(rec["removed"]), "bytes_freed": rec["bytes_freed"],
                               "refused": len(rec["refused"]), "errors": rec["errors"][:5]})

        for bi, blk in enumerate(d["blocks"]):
            if stop_after_blocks is not None and bi >= stop_after_blocks:
                break
            block_id = blk["block_id"]
            want = [t["task_id"] for t in blk["tasks"]]
            if bi < k:
                meta = self._block_meta(block_id) or {}
                if meta.get("block_id") != block_id or sorted(meta.get("tasks", []) + meta.get("skipped", [])) != sorted(want):
                    raise StreamCorruptionError(f"{block_id}: committed tasks {meta.get('tasks')} (+skipped {meta.get('skipped')}) "
                                                f"!= defined {want}")
                block_reports.append(dict(meta.get("summary") or {}))
                for tid in meta.get("tasks") or ():
                    if self._staged(block_id, tid).is_file():
                        art = StagedTaskArtifacts.from_dict(json.loads(self._staged(block_id, tid).read_text(encoding="utf-8")))
                        spent += art.cost_usd
                        all_decisions.extend(art.randomized_decisions())
                prune(block_id)  # idempotent: completes a pruning a crash after publication interrupted
                continue
            if self._stopping():
                interrupted = True
                errors.append(f"{block_id}: not started: stop requested (SIGTERM/SIGHUP)")
                break
            snap = self.take_block_snapshot(bi, block_id)
            stage_dir = self.blocks_dir / block_id / "staging"
            stage_dir.mkdir(parents=True, exist_ok=True)
            staged: list[StagedTaskArtifacts] = []
            pending: list[BlockTaskInput] = []
            for rec in blk["tasks"]:
                sp = self._staged(block_id, rec["task_id"])
                if sp.is_file():
                    art = StagedTaskArtifacts.from_dict(json.loads(sp.read_text(encoding="utf-8")))
                    spent += art.cost_usd
                    if not art.spend_capped or spent >= self.spend_cap_usd:
                        staged.append(art)
                        continue
                    # A task stopped by the spend cap is re-run when budget allows; its partial
                    # artifacts stay on disk for audit (`close_partial` would have committed them).
                    n = 1 + sum(1 for _ in sp.parent.glob(f"{rec['task_id']}.capped-*.json"))
                    durable_rename(sp, sp.with_name(f"{rec['task_id']}.capped-{n}.json"))
                t = by_id.get(rec["task_id"])
                if t is None:
                    raise StreamDefinitionError(f"{rec['task_id']} of {block_id} was not supplied with this run")
                pending.append(t)
            block_errors: list[str] = []
            if pending and spent < self.spend_cap_usd:
                try:
                    self._disk_preflight(block_id)
                except DiskSpaceLow as exc:
                    disk_low, disk_reason = True, str(exc)
                    pending = []
                else:
                    (self.out_dir / DISK_LOW_MARKER).unlink(missing_ok=True)
            if pending and spent < self.spend_cap_usd:
                with ThreadPoolExecutor(max_workers=min(self.parallel, len(pending))) as pool:
                    work_dir = self.blocks_dir / block_id / "work"
                    run_task = self._unless_stopping(self._with_disk_preflight(task_runner))
                    futs = {pool.submit(run_task, t, snap, work_dir): t for t in pending}
                    for fut in as_completed(futs):
                        t = futs[fut]
                        try:
                            art = fut.result()
                        except SpendCapReached as exc:
                            capped = True
                            block_errors.append(f"{t.task_id}: spend cap: {exc}")
                            continue
                        except DiskSpaceLow as exc:  # refused before it started: nothing ran, nothing is staged
                            disk_low, disk_reason = True, str(exc)
                            continue
                        except Exception as exc:  # noqa: BLE001 - reported; the block stays uncommitted
                            block_errors.append(f"{t.task_id}: {type(exc).__name__}: {exc}")
                            continue
                        if art.task_id != t.task_id:
                            block_errors.append(f"{t.task_id}: runner returned artifacts for {art.task_id}")
                            continue
                        atomic_write_json(self._staged(block_id, art.task_id), art.to_dict())
                        staged.append(art)
                        spent += art.cost_usd
                        capped = capped or art.spend_capped
            elif pending:
                capped = True
            errors.extend(e for e in block_errors if ": spend cap:" not in e)
            for art in staged:
                all_decisions.extend(art.randomized_decisions())
                probs = identity_stamp_problems(art.identity_stamp)
                if probs:
                    stamp_problems[art.task_id] = probs
            complete = len(staged) == len(blk["tasks"]) and not any(a.spend_capped for a in staged)
            if self._stopping():
                # Stop requested: the block stays uncommitted; its staged evidence is kept for the resume (§2.1).
                interrupted = True
                errors.append(f"{block_id}: left uncommitted: stop requested (SIGTERM/SIGHUP)")
                break
            if not complete or errors:
                capped = capped or (not errors and not disk_low)
                break
            try:
                block_reports.append(self.commit_block_atomic(bi, block_id, staged))
            except SpendCapReached as exc:
                # Decisions bought so far stay in the block's journal and are replayed by the next attempt.
                capped = True
                errors_note = f"{block_id}: spend cap during the commit: {exc}"
                block_reports.append({"block_id": block_id, "uncommitted": errors_note})
                break
            prune(block_id)  # the version is published (CURRENT switched); the commit protocol is over
            if spent >= self.spend_cap_usd and bi + 1 < len(d["blocks"]):
                capped = True
                break

        expected = sum(1 for x in all_decisions if not (isinstance(x, Mapping) and x.get("randomized") is False))
        p16 = verify_p16_propensity_logged(all_decisions, expected_count=expected) if all_decisions else None
        committed = self.blocks_committed()
        report = {
            "arm_name": self.arm_name,
            "blocks": committed,
            "blocks_planned": len(d["blocks"]),
            "spent_usd": round(spent, 6),
            "partial": committed < len(d["blocks"]),
            "spend_capped": capped,
            "interrupted": interrupted,
            # The free-disk preflight refused to dispatch a task (resumable once space is freed; `DISK_LOW.json`).
            "disk_low": disk_low,
            "disk_preflight": {"floor_gb": self.min_free_disk_gb, "reason": disk_reason} if disk_low else None,
            "workspace_prune": pruned,
            "errors": errors,
            "block_reports": block_reports,
            "randomized_decisions": len(all_decisions),
            "p16_propensities_passed": p16.passed if p16 is not None else True,
            "p16_detail": p16.detail if p16 is not None else "no randomized decisions",
            "identity_stamp_problems": stamp_problems,
            "state_version": _version_name(self.current_index()),
            "definition_digest": definition_digest(d),
            "final_state_digest": self.state_digest(),
            "from_state": self.from_state_lineage(),
            "repeated_source_tasks": self.repeated_source_tasks([t["task_id"] for blk in d["blocks"] for t in blk["tasks"]]),
        }
        atomic_write_json(self.out_dir / "stream_report.json", report)
        return report


# v4 (2026-12-14): the identity carries every resolved behaviour setting (`settings`, `settings_digest`) instead of
# the v3 `config_digest` over runtime, allocation and budget only. A v3 stream resumes through `legacy_identity`.
STREAM_SCHEMA = "evoh-b.stream/v4"
LEGACY_STREAM_SCHEMAS = frozenset({"evoh-b.stream/v3"})


def compose_stream_identity(*, schema: str, arm: str, start_mode: str, block_size: int, mechanisms: Mapping[str, bool],
                            infra_epoch: str, exec_scope: str, improver_scope: str, repository: str | None, b3_mode: str,
                            b3_epsilon: float, extra: Mapping[str, Any]) -> dict[str, Any]:
    """The stream identity recorded in `stream.json` (without the `from_state` lineage, which the runner adds).

    Opt-in switches that are off are left out of `mechanisms` (`config.identity_mechanisms`)."""
    return {
        "schema": schema,
        "arm": arm,
        "start_mode": start_mode,
        "block_size": block_size,
        "mechanisms": identity_mechanisms(mechanisms),
        "infra_epoch": infra_epoch,
        "exec_scope": exec_scope,
        "improver_scope": improver_scope,
        "repository": repository,
        "b3_mode": b3_mode,
        "b3_epsilon": b3_epsilon,
        **{k: extra[k] for k in sorted(extra)},
    }


def block_sizes(n_tasks: int, block_size: int, warmup_blocks: int = 0, warmup_block_size: int = 0) -> list[int]:
    """Sizes of the blocks that hold `n_tasks` tasks: up to `warmup_blocks` blocks of `warmup_block_size`, then blocks of
    `block_size` (the last one may be short). E.g. 60 tasks, warm-up 3 x 2, blocks of 4: 2, 2, 2, then 13 x 4 + 2."""
    sizes: list[int] = []
    left = max(0, int(n_tasks))
    wb, ws, bs = max(0, int(warmup_blocks)), max(0, int(warmup_block_size)), max(1, int(block_size))
    while left > 0:
        size = min(left, ws if len(sizes) < wb and ws > 0 else bs)
        sizes.append(size)
        left -= size
    return sizes


def _task_record(t: BlockTaskInput) -> dict[str, Any]:
    rec = {"task_id": t.task_id, "group_id": t.group_id, "task_time": t.task_time, "task_type": t.task_type,
           "band": t.band, "failure_class": t.failure_class}
    if t.payload.get("content_digest"):
        rec["content_digest"] = str(t.payload["content_digest"])  # the presentation and assessment bytes
    if t.payload.get("forced_k") is not None:
        rec["forced_k"] = int(t.payload["forced_k"])  # a pinned width is part of the block definition
    if t.payload.get("profile"):
        # A task whose language/repository profile is not the plain built-in default (Maven records stay unchanged).
        rec["profile"] = str(t.payload["profile"])
        rec["profile_digest"] = str(t.payload.get("profile_digest") or "")
    return rec


def _apply_block(
    runner: BlockFrozenStreamRunner,
    st: _ArmState,
    block_index: int,
    block_id: str,
    ordered: Sequence[StagedTaskArtifacts],
    *,
    as_of: float,
    roles: _CommitRoles,
    fail_after_step: int | None,
    fail_inside_key: str | None,
) -> dict[str, Any]:
    """The block-end commit (§2.1 steps 1–5), applied to the temporary copy `st` of version `block_index`.
    Model-backed roles come journaled (`roles`), so a retried commit replays their decisions."""
    r = runner
    mech = r.mechanisms
    learning_id = r.learning_block_id(block_id)
    summary: dict[str, Any] = {}
    # Bitemporal record times: after this block's snapshot and before the next one.
    t_base = as_of + 1.0

    def op(key: str, fn: Callable[[], Any], summary_key: str | None = None) -> Any:
        res = fn()
        if summary_key is not None:
            summary[summary_key] = res
        if fail_inside_key == key:
            raise InjectedCrash(f"injected crash inside {key}")
        return res

    def crash(n: int) -> None:
        if fail_after_step == n:
            raise InjectedCrash(f"injected crash after commit step {n}")

    # Step 1: settle D-class labels (DEV only).
    def settle() -> int:
        rows = [
            {"task_id": a.task_id, "group_id": a.group_id, "split": a.split, "t0_passed": a.t0_passed,
             "hidden_quality": a.hidden_quality, "base_run_outcomes": list(a.base_run_outcomes),
             "reexecution_outcomes": list((a.reexecution or {}).get("outcomes") or a.reexecution_outcomes),
             "spend_capped": a.spend_capped}
            for a in ordered
        ]
        st.labels_dir.mkdir(parents=True, exist_ok=True)
        (st.labels_dir / f"{block_id}.jsonl").write_text("".join(json.dumps(x, sort_keys=True) + "\n" for x in rows), encoding="utf-8")
        return len(rows)

    op(f"step1:labels:{block_id}", settle, "labels_settled")
    crash(1)

    # Step 2: admit or reject derived generic candidates (their own re-execution decides).
    if mech.get("parent_inheritance", True):
        for a in ordered:
            cand_d = a.derived_candidate
            if cand_d is None and a.derived_source_tree:
                cand_d = {"__legacy_source_tree__": dict(a.derived_source_tree)}
            if cand_d is None:
                continue

            def submit(a: StagedTaskArtifacts = a, cand_d: Mapping[str, Any] = cand_d) -> str:
                parent = str(a.parent_decision.get("action") or "")
                common = dict(origin_task_id=a.task_id, origin_group_id=a.group_id, declared_failure_class=a.failure_class,
                              parent_tree_id=parent if parent.startswith("gen:") else None, task_type=a.task_type, band=a.band,
                              epoch=r.infra_epoch)
                if "__legacy_source_tree__" in cand_d:
                    ent, _ = st.archive.submit_derived_candidate(source_tree=dict(cand_d["__legacy_source_tree__"]),
                                                                 fix_identifiers=a.fix_identifiers, **common)
                else:
                    ent, _ = st.archive.submit_derived_candidate(derived_candidate_from_dict(cand_d), **common)
                rx = dict(a.reexecution or {})
                outs = rx.get("outcomes") if rx else list(a.reexecution_outcomes)
                if outs and (not rx.get("tree_id") or rx.get("tree_id") == ent.tree_id):
                    st.archive.record_reexecution(
                        ent.tree_id, replicate_outcomes=[None if x is None else float(x) for x in outs], fitness_summary=rx.get("fitness_summary") or None,
                        cost_usd=float(rx.get("cost_usd") or 0.0), run_ids=tuple(rx.get("run_ids") or ()),
                        reexecution_id=f"rx:{a.task_id}:{ent.tree_id}", epoch=r.infra_epoch,
                    )
                return ent.tree_id

            op(f"step2:submit:{a.task_id}", submit)
        if r.archive_settings.get("rescreen_research", True):
            # Decision L: research entries judged under an older genericity screen version (journaled splitter calls).
            op(f"step2:rescreen:{block_id}", lambda: r.rescreen_research_into(
                st.archive, roles.journal, at=learning_id, limit=int(r.archive_settings.get("rescreen_max_per_commit", 3))),
               "archive_rescreen")
        op(f"step2:promote:{block_id}", lambda: st.archive.promote_block_candidates(learning_id, epoch=r.infra_epoch), "archive_promotion")
    crash(2)

    # Step 3: consolidate the executor experience bank and the improver library, then prune.
    if mech.get("experience_bank", True):
        for a in ordered:
            for ptr, kind, ecls in (*a.exec_pointers, *a.event_pointers):
                if not st.bank.backend.store.has_pointer(ptr):
                    st.bank.backend.store.register_pointer(ptr, kind=kind, evidence_class=EvidenceClass(ecls))
        for idx, a in enumerate(ordered):
            for j, ev in enumerate(a.channel_events):
                op(f"step3:event:{a.task_id}:{j}", lambda a=a, ev=ev, idx=idx, j=j: st.bank.record_outcome_association(
                    str(ev["item_id"]), task_id=a.task_id, exposed=bool(ev.get("exposed", True)), applied=bool(ev.get("applied", False)),
                    outcome_passed=ev.get("outcome_passed"), run_id=ev.get("run_id"), pointer=str(ev.get("pointer") or ""),
                    evidence_pointer=ev.get("evidence_pointer"), record_time=t_base + 10.0 + idx + j * 0.01,
                ))
        cands = [dict(c) for a in ordered for c in a.lesson_candidates]
        op(f"step3:bank:{block_id}", lambda: st.bank.consolidate_block(
            [_legacy_exec_candidate(c, ordered, st.bank.scope, r.infra_epoch, domain=st.bank.domain, task_type=st.bank.task_type)
             for c in cands],
            record_time=t_base + 50.0, block_id=learning_id, dedup_fn=roles.dedup_fn,
            require_pointers=True, proposal_fn=roles.consolidator_fn, prune=False,
        ) if cands else {"considered": 0}, "bank_consolidation")
        op(f"step3:prune:{block_id}", lambda: st.bank.prune_block(record_time=t_base + 90.0, block_id=learning_id, dedup_fn=roles.dedup_fn),
           "bank_prune")
    if mech.get("b2_library", True):
        for a in ordered:
            if a.library_entry_dir:
                op(f"step3:library:{a.task_id}", lambda a=a: _merge_library_entry(st, a))
        for a in ordered:
            for ptr, kind, ecls in a.improver_pointers:
                if not st.improver_store.has_pointer(ptr):
                    st.improver_store.register_pointer(ptr, kind=kind, evidence_class=EvidenceClass(ecls))
        ievents = [(a, ev) for a in ordered for ev in a.improver_channel_events]
        if ievents:
            op(f"step3:improver_channels:{block_id}", lambda: _record_improver_channels(st, ievents, record_time=t_base + 55.0),
               "improver_channels")
        icands = [(a, c) for a in ordered for c in a.improver_lesson_candidates]
        if icands:
            op(f"step3:improver:{block_id}", lambda: _consolidate_improver(r, st, icands, record_time=t_base + 60.0, block_id=learning_id,
                                                                           proposal_fn=roles.consolidator_fn),
               "improver_consolidation")
    crash(3)

    # Step 4: archive values, H0 references, component credit, champion, promotion candidates.
    for a in ordered:
        parent = str(a.parent_decision.get("action") or "")
        outs = [float(x) for x in a.base_run_outcomes if x is not None]
        if parent.startswith("gen:") and outs:
            op(f"step4:credit:{a.task_id}:{parent}", lambda a=a, parent=parent, outs=outs: st.archive.credit_parent_outcome(
                parent, base_run_outcomes=outs, band=a.band, task_type=a.task_type,
                matched_h0_outcomes=list(a.matched_h0_outcomes) or None, task_id=a.task_id,
                measured_failure_class=a.measured_failure_class,
                op_key=r.learning_task_key(a.task_id), epoch=r.infra_epoch,
            ))
        elif parent in ("h0", "h0p", "") and outs:
            # The stream's cold-start reference: H0, or H0p when `[stream] start_tree = "h0p"` (the seed-program
            # tree). Stratum means pool every start's base runs, as they pool every parent's; the label keeps the
            # two reference populations distinguishable.
            op(f"step4:h0:{a.task_id}", lambda a=a, parent=parent: st.archive.record_h0_outcomes(
                task_id=a.task_id, outcomes=list(a.base_run_outcomes), band=a.band, task_type=a.task_type,
                op_key=r.learning_task_key(a.task_id), epoch=r.infra_epoch,
                start_tree="h0p" if parent == "h0p" else None))
        for j, row in enumerate(a.component_credits):
            det = {**({"estimand": row["estimand"]} if "estimand" in row else {}), **dict(row.get("detail") or {})}
            op(f"step4:component:{a.task_id}:{j}", lambda a=a, row=row, det=det: st.archive.credit_component(
                str(row["component"]), task_id=a.task_id, evidence_label=str(row.get("label") or ""),
                graded_diff=float(row.get("graded_diff") or 0.0), detail=det))
        if a.telemetry.get("program_reliability"):
            op(f"step4:programs:{a.task_id}", lambda a=a: _record_program_reliability(st, a))
    op(f"step4:champion:{block_id}", lambda: st.archive.refresh_research_champion(), "research_champion")

    def promotions() -> dict[str, Any]:
        promos = st.bank.find_promotion_candidates(min_positive_tasks=2)
        out: dict[str, Any] = {"promotion_candidates": len(promos)}
        if promos and mech.get("b2_library", True):
            scope = f"{r.improver_scope}/{r.repository}" if r.repository else r.improver_scope
            out["scope"] = scope
            out["promoted"] = st.bank.promote_to_improver_library(
                promos, improver_store=st.improver_store, improver_scope=scope, record_time=t_base + 95.0,
                executor_epoch=r.infra_epoch, block_id=learning_id, proposal_fn=roles.consolidator_fn,
                repository_of=r.task_repositories(ordered),
            )
        return out

    if mech.get("experience_bank", True):
        op(f"step4:promotions:{block_id}", promotions, "promotions")
    crash(4)

    # Step 5: refits.
    if mech.get("fitness_v2", True):
        def refit_fitness() -> str:
            rows = _accumulate_registry_rows(st, ordered)
            fv = r.fitness_refit_fn([*r.fitness_base_entries, *rows], learning_id, st.fitness_version)
            if fv.frozen_for_block is None:
                fv = FitnessVersion(**{**fv.__dict__, "frozen_for_block": learning_id})
            p18 = verify_p18_fitness_versioning(fv.to_dict(), expected_block_id=learning_id)
            if not p18.passed:
                raise RuntimeError(p18.detail)
            st.fitness_version = fv
            fv.save(st.fitness_dir / f"fitness_version_{learning_id}.json")
            return fv.version

        op(f"step5:fit:{block_id}", refit_fitness, "fitness_version")

    if mech.get("visibility_control", True):
        def refit_visibility() -> str:
            obs = [o for a in ordered for o in _visibility_observations(a)]
            if obs:
                st.visibility.update_block(obs, block_id=learning_id)
            return st.visibility.version

        op(f"step5:vis:{block_id}", refit_visibility, "visibility_version")
        # Decision I: the block-end default-arm decision (recorded whether or not the default changed).
        summary["visibility_default_arm"] = {
            "mode": st.visibility.mode, "default_arm": st.visibility.default_arm,
            "switch": st.visibility.last_switch if (st.visibility.last_switch or {}).get("block") == learning_id else None}
    op(f"step5:parent_selection:{block_id}", lambda: st.archive.refit_parent_selection(learning_id), "parent_selection_version")
    if mech.get("b3_allocator", True):
        op(f"step5:b3:{block_id}", lambda: (st.b3.update_block(block_id=learning_id, observations=[o for a in ordered for o in _b3_observations(a)]),
                                            st.b3.version)[1], "b3_version")
    st.save_learners()
    crash(5)

    # Store snapshots for the next block's retrieval (inside the new version, so they are immutable too).
    horizon = t_base + 100.0
    summary["bank_snapshot_id"] = st.bank.backend.snapshot(as_of_time=horizon)
    summary["improver_snapshot_id"] = st.improver_store.create_snapshot(as_of_time=horizon, persist=True).snapshot_id
    summary.update({
        "block_index": block_index,
        "block_id": block_id,
        "learning_block_id": learning_id,
        "tasks_committed": [a.task_id for a in ordered],
        "repeated_source_tasks": r.repeated_source_tasks([a.task_id for a in ordered]),
        "active_archive_count": len(st.archive.active_entries()),
        "research_champion_id": st.archive.research_champion_id,
        "visibility_version": st.visibility.version,
        "b3_version": st.b3.version,
        "fitness_version": st.fitness_version.version,
        "parent_selection_version": st.archive.parent_selection_version,
        "p19": _lineage_checks(st, ordered),
        "commit_horizon": horizon,
        "state_digest": stable_digest(st.components(r.improver_scope)),
    })
    return summary


def _merge_library_entry(st: _ArmState, a: StagedTaskArtifacts) -> str:
    src = Path(str(a.library_entry_dir))
    if not src.is_dir():
        return "missing"
    dest = st.library.entry_dir(a.task_id)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(src, dest, symlinks=True)
    st.library.rebuild_index()
    return str(dest)


def _consolidate_improver(r: BlockFrozenStreamRunner, st: _ArmState, items: Sequence[tuple[StagedTaskArtifacts, Mapping[str, Any]]],
                          *, record_time: float, block_id: str, proposal_fn: Callable[..., Any] | None) -> dict[str, Any]:
    from .b2_library import LibraryConsolidator
    from .memory_backend import _candidate_from_dict

    cons = LibraryConsolidator(st.improver_store, proposal_fn=proposal_fn, require_pointers=True, active_cap=r.improver_active_cap)
    out: dict[str, Any] = {"applied": [], "active_cap": r.improver_active_cap}
    for i, (_a, raw) in enumerate(items):
        cand = _candidate_from_dict(dict(raw.get("candidate", raw)))
        res = cons.consolidate_candidate(cand, record_time=record_time + i * 1e-6)
        out["applied"].append({"candidate_id": cand.candidate_id, "op": res.op, "applied": res.applied,
                               "revision": res.created_revision_id, "reason": res.reason})
    out["cap_archived"] = list(cons.cap_archived)
    return out


def _record_improver_channels(st: _ArmState, items: Sequence[tuple[StagedTaskArtifacts, Mapping[str, Any]]], *,
                              record_time: float) -> dict[str, Any]:
    """§2.3 channels of improver lessons (Decision C: base-relative outcome association).

    - Every shown lesson records an exposure (`add_exposure=1`).
    - When the editor cited it (`applied=True`):
      - if `outcome_passed` is True/False (beat/trailed base mean by >= δ) and `run_id` is set,
        records application AND outcome association (`run_id` or `neg:<run_id>`).
      - if neutral (within ±δ of base mean) or unsettled, records application ONLY (`add_application=1`),
        no outcome association.
    """
    from .b2_library import record_run_evidence_channels
    from .store import StoreIntegrityError

    heads: dict[str, str] = {}  # a lesson's newest revision within this commit
    out: dict[str, Any] = {
        "exposures": 0,
        "applications": 0,
        "positive_associations": 0,
        "negative_associations": 0,
        "neutral_applications": 0,
        "skipped": [],
    }
    for n, (_a, ev) in enumerate(items):
        lid = str(ev["lesson_id"])
        head = heads.get(lid, lid)
        t = record_time + n * 1e-3
        try:
            head = st.improver_store.record_channel_event(head, record_time=t, add_exposure=1)
            out["exposures"] += 1
            if ev.get("applied"):
                if ev.get("outcome_passed") is not None and ev.get("run_id"):
                    made = record_run_evidence_channels(
                        st.improver_store,
                        applied_lesson_ids=[head],
                        run_id=str(ev["run_id"]),
                        passed=bool(ev["outcome_passed"]),
                        record_time=t + 5e-4,
                    )
                    head = made[-1] if made else head
                    out["applications"] += 1
                    if ev["outcome_passed"]:
                        out["positive_associations"] += 1
                    else:
                        out["negative_associations"] += 1
                else:
                    head = st.improver_store.record_channel_event(head, record_time=t + 5e-4, add_application=1)
                    out["applications"] += 1
                    if ev.get("outcome_association") == "neutral":
                        out["neutral_applications"] += 1
        except StoreIntegrityError as exc:
            out["skipped"].append(f"{lid}: {exc}"[:200])
        heads[lid] = head
    return out


def _record_program_reliability(st: _ArmState, a: StagedTaskArtifacts) -> int:
    """Program reliability per program content hash, kept with the archive (D-6/D-7 diagnostics). Runtime-oracle
    counters only (the evo runner's `_program_reliability` rows); the editors' `telemetry/programs.md` reads it."""
    path = st.root / "program_reliability.json"
    table = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    n = 0
    for row in a.telemetry.get("program_reliability") or ():
        h = str(row.get("program_hash") or row.get("program") or "unknown")
        rec = table.setdefault(h, {"program": row.get("program"), "calls": 0, "oracle_checked": 0, "oracle_passed": 0, "tasks": []})
        rec["calls"] += int(row.get("calls") or 0)
        rec["oracle_checked"] += int(row.get("oracle_checked") or 0)
        rec["oracle_passed"] += int(row.get("oracle_passed") or 0)
        for key in PROGRAM_RELIABILITY_COUNTERS:  # rows staged before these counters existed add none
            if isinstance(row.get(key), int) and not isinstance(row.get(key), bool):
                rec[key] = int(rec.get(key) or 0) + int(row[key])
        if a.task_id not in rec["tasks"]:
            rec["tasks"].append(a.task_id)
        n += 1
    path.write_text(json.dumps(table, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return n


# Counters of a program reliability row beyond calls and oracle checks (`EvoTaskRunner._program_reliability`).
PROGRAM_RELIABILITY_COUNTERS: tuple[str, ...] = (
    "abstained", "oracle_rejected", "errors", "executor_calls", "hook_calls", "subcalls_dispatched", "subcalls_answered",
    "subcalls_refused", "checks_linked", "checks_scored", "checks_correct",
)


def _accumulate_registry_rows(st: _ArmState, ordered: Sequence[StagedTaskArtifacts]) -> list[RegistryEntry]:
    """Append this block's DEV registry rows (deduplicated by canonical key) and return all rows."""
    existing: dict[str, dict[str, Any]] = {}
    if st.fitness_rows_path.is_file():
        for line in st.fitness_rows_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                existing[str(row["canonical_key"])] = row
    for a in ordered:
        for raw in a.registry_entries:
            e = RegistryEntry.from_dict(raw)
            if e.split != SplitKind.DEV.value:
                raise SplitRoutingError(f"P18: registry row {e.canonical_key} is {e.split}, not DEV")
            existing.setdefault(e.canonical_key, e.to_dict())
    st.fitness_dir.mkdir(parents=True, exist_ok=True)
    st.fitness_rows_path.write_text("".join(json.dumps(existing[k], sort_keys=True) + "\n" for k in sorted(existing)), encoding="utf-8")
    return [RegistryEntry.from_dict(existing[k]) for k in sorted(existing)]


def _lineage_checks(st: _ArmState, ordered: Sequence[StagedTaskArtifacts]) -> dict[str, Any]:
    """P19 on every derived candidate committed in this block (stored record and lineage edge)."""
    results: dict[str, Any] = {}
    for a in ordered:
        d = a.derived_candidate
        if not d:
            continue
        ent = st.archive.entries.get(str(d.get("tree_id")))
        if ent is None:
            results[a.task_id] = {"passed": False, "detail": "derived candidate not in the archive"}
            continue
        res = verify_p19_lineage_integrity(
            source_tree_id=str(d.get("derived_from")),
            derived_tree_id=ent.tree_id,
            reexecuted_own_fitness=ent.reexecution_runs > 0,
            derived_entry=ent.to_dict(),
            lineage_edges=[(e.tree_id, e.derived_from) for e in st.archive.entries.values() if e.derived_from],
        )
        results[a.task_id] = {"passed": res.passed, "detail": res.detail}
    return results


def _legacy_exec_candidate(c: Mapping[str, Any], ordered: Sequence[StagedTaskArtifacts], scope: str, epoch: str, *,
                           domain: str = "java", task_type: str = "bugfix") -> dict[str, Any]:
    """Executor lesson candidates: full `{"candidate": {...}, "pointers": [...]}` rows pass through;
    bare `{"cue", "procedure", "pointers"}` rows (tests, offline tools) become candidates of their task, with the bank's
    domain and task type."""
    if "candidate" in c:
        return dict(c)
    task_id = str(c.get("task_id") or next((a.task_id for a in ordered if c in a.lesson_candidates), "unknown"))
    group = next((a.group_id for a in ordered if a.task_id == task_id), f"grp:{task_id}")
    return {
        "candidate": {
            "candidate_id": str(c.get("candidate_id") or "ecand:" + sha256_text(f"{task_id}:{c.get('cue')}:{c.get('procedure')}")[:12]),
            "task_id": task_id,
            "group_id": group,
            "scope": scope,
            "cue": str(c["cue"]),
            "procedure": str(c["procedure"]),
            "domain": domain,
            "task_type": task_type,
            "sources": [{"pointer_id": p[0], "kind": p[1], "evidence_class": p[2]} for p in c.get("pointers") or ()],
            "executor_epoch": epoch,
            "valid_from_commit": None,
        },
        "pointers": list(c.get("pointers") or ()),
        **{k: v for k, v in c.items() if k in ("failure_class", "cites_failed_check")},
    }


def _visibility_observations(a: StagedTaskArtifacts) -> list[VisibilityObservation]:
    """B-5 learning rows: ONE observation per task (the unit of randomization), weighted equally.

    Its reward comes from the task's base runs only: their number is fixed before any B3 decision, while
    candidates, replicates, re-executions and ablations depend on the treatment. Quality is the mean over
    base runs with a settled label (a missing label is excluded, never scored 0; none settled: no row), T0
    counts as passed only if every such base run passed, and cost is their mean ledger cost. Every run's
    row stays in the staged artifacts as a diagnostic. Legacy items without run rows use the task label.
    """
    vd = a.visibility_decision
    if vd.get("action") not in ("none", "view", "lessons", "view+lessons"):
        return []
    if vd.get("propensity") is None:
        raise ValueError(f"P16: visibility decision of {a.task_id} has no propensity")
    vctx = dict(vd.get("context") or {})
    vis_ctx = VisibilityContext(
        task_type=str(vctx.get("task_type", a.task_type)), band=str(vctx.get("band", a.band)),
        retrieval_top_score=float(vctx.get("retrieval_top_score", 0.0)), retrieval_no_match=bool(vctx.get("retrieval_no_match", True)),
        parent_stratum=str(vctx.get("parent_stratum", "h0")), parent_prior_outcome=float(vctx.get("parent_prior_outcome", 0.5)),
    )
    rows = list(a.visibility_observations)
    if rows:
        base = [r for r in rows if str(r.get("label", "")).startswith("base") and r.get("quality") is not None]
        if not base:
            return []
        quality = sum(float(r["quality"]) for r in base) / len(base)
        t0 = all(bool(r.get("t0_passed")) for r in base)
        cost = sum(float(r.get("cost_usd") or 0.0) for r in base) / len(base)
        stock = float(base[0].get("stock_cost_usd") or a.stock_cost_usd)
    else:
        if a.hidden_quality is None:
            return []
        quality, t0, cost, stock = float(a.hidden_quality), bool(a.t0_passed), float(a.cost_usd), float(a.stock_cost_usd)
    return [VisibilityObservation(
        task_id=a.task_id, group_id=a.group_id, split=SplitKind.DEV, action=str(vd["action"]), propensity=float(vd["propensity"]),
        context=vis_ctx, t0_passed=t0, hidden_quality=quality, run_cost_usd=cost, stock_cost_usd=stock,
    )]


def _b3_observations(a: StagedTaskArtifacts) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    quality = None if a.hidden_quality is None else (a.hidden_quality if a.t0_passed else 0.0)
    bd = a.b3_decision
    feats = lambda raw: B3AllocationContext(**{k: v for k, v in dict(raw or {}).items() if k in B3AllocationContext.__dataclass_fields__})  # noqa: E731
    if bd.get("agg_k") in (0, 1, 2) and not bd.get("forced") and bd.get("randomized") is not False:
        out.append({"split": SplitKind.DEV.value, "agg_k": int(bd["agg_k"]), "quality": quality, "cost_usd": a.cost_usd,
                    "stock_cost_usd": a.stock_cost_usd, "ctx": feats(bd.get("features"))})
    for ob in a.b3_observations:
        out.append({"split": SplitKind.DEV.value, "kind": "continue", "quality": ob.get("quality", quality),
                    "cost_usd": ob.get("cost_usd", a.cost_usd), "stock_cost_usd": a.stock_cost_usd,
                    "action": ob.get("action"), "round_index": ob.get("round_index", 0), "ctx": feats(ob.get("features"))})
    return out

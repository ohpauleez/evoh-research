"""Harness2 task-level recursion on OpenCode v2.4.4: `H2-code-faithful` and `H2-adapted` (§5.5, §9.1, §9.6).

Ported from Harness2 `core/recursion.py` (`_run_stage`, `_roll`, `run_sequential`) and
`core/schedule.py::_run_one_mode`, on the faithful primitives in `h2_context`, `h2_selection`,
`h2_library` and the vendored prompts:

- `run_code_faithful_sequential` — Harness2's sequential mode at budget k: k shared base runs,
  k rounds of {INV, DOM} proposals + composition, label-free finals-only selection (trivial at
  k = 1), reflection and whole-library storage; the 4k-rollout / 3k-stage identity is asserted.
- `run_adapted_nested_sequential` — EvoH's adapted configuration (§9.1): decoupled b and R,
  T0-gated, incumbent-eligible selection at every stopping point (nested log, P12), EvoH
  evidence in context (`checks/`, `analysis/`, `lessons.md`), and hooks for B1 analysis, B2
  retrieval and B3 allocation in §5.5 order (base runs → B1 → B3 decision → round).

Stages keep Harness2 semantics: evidence is built as files, the proposer edits
`context/harness/` in place, an invalid proposal gets ONE retry with the validation message, and
a stage that still fails inherits the current harness. A dead rollout is recorded, never raised.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
import json
import re
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from . import h2_context as C
from . import h2_library as L
from . import h2_selection as S
from . import harness_tree as HT
from . import prompts_v2 as P
from .improver_adapter import ImproverProposer, ProposerError
from .ledger import BudgetLedger, ObservableUnits, SpendCapReached
from .records import (
    ContrastReport,
    ExecutionIdentity,
    InterventionRecord,
    SelectionRecord,
    TaskFact,
)
from .store import KnowledgeStore
from .substrate_v2 import OpencodeV2Substrate, RunView, _accepts_kwarg

STAGE_ATTEMPTS = 2


class FaithfulnessLedgerError(AssertionError):
    """Raised when `H2-code-faithful` fails the `R = 4k`, `P = 3k`, or unique-label identity."""


@dataclass
class StageRecord:
    label: str
    dim: str  # "INV" | "DOM" | "COMPOSE"
    tree: HT.Tree
    kept_base: bool = False
    fell_back: bool = False
    error: str = ""
    attempts: int = 0
    notes: str = ""
    execution_failed: bool = False
    usd: float = 0.0
    harvested_files: int = 0


@dataclass(frozen=True)
class RoundManifest:
    """Probe-matching manifest for one round (property P2) with measured per-run fingerprints."""

    task_id: str
    round_index: int
    execution_identity_hash: str
    start_state_sha256: str
    store_snapshot_id: str
    assessment_protocol_version: str
    purchased_signals: tuple[str, ...]
    run_labels: tuple[str, ...]
    measured_start_fingerprints: Mapping[str, str] = field(default_factory=dict)
    measured_scaffolding_hashes: Mapping[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class NestedCheckpoint:
    """Recorded selection outcome at stopping point `r` in `{0, 1, ..., R_max}` (§9.6, P12)."""

    stopping_round: int  # 0 = retry over base runs, r = after checkpoint c_r
    arm_name: str  # "retry" | "r=1" | ...
    selection: SelectionRecord
    cumulative_rollouts: int
    cumulative_stages: int
    purchased_signals: tuple[str, ...] = ()


@dataclass(frozen=True)
class AllocatorDecision:
    """One B3 decision at a round boundary (recorded even in logged mode)."""

    boundary_round: int
    continue_: bool
    policy: str
    detail: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class FitnessBundle:
    """Fitness v2 inputs for one selection decision (B-1): per-candidate reports and the frozen version."""

    reports: Mapping[str, Any]  # label -> core.fitness.FitnessReport
    fitness_version: Any  # core.fitness.FitnessVersion (frozen for the block)
    valid_readings: tuple[str, ...] | None = None
    descriptions: Mapping[str, str] | None = None


@dataclass
class RecursionHooks:
    """Seams through which the B components act on a live recursion (§5.5).

    - `analyze(stage_tag, runs, interventions)` → B1 `ContrastReport` (stage_tag is
      `pre_r<t>` before proposals or `post_probe_r<t>` before composition).
    - `render_report(report)` → markdown placed in `context/analysis/<tag>.md`.
    - `lessons(stage, t)` → B2 retrieval rendered as markdown for `context/lessons.md`, or None.
    - `allocate(next_round, outcome)` → B3 `AllocatorDecision` (continue a sequential round or stop).
    - `before_unit(kind, label)` → spend guard; raise to stop before any new paid unit.
    - `on_rollout(rv)` → e.g. register pointers for the store.
    - `fitness(tag, pool, outcome)` → `FitnessBundle` for Fitness v2 selection (gates → probe
      dominance → conservative rank → Sol selector), or None to use the selector alone.
    - `views(stage_tag, t, outcome)` → read-only evidence views (`fitness/…`, `probes/…`,
      `archive/…`, `telemetry/…`) for editor contexts.
    - `post_context(ctx_root)` → install editor-shell helpers after an evidence build.
    - `reflection_evidence(outcome, selection)` → `{"outcomes_md", "fitness_md", "outcomes_split"}`
      given to the reflector AFTER selection is committed (DEV hidden outcomes only).
    - `width(outcome, base_runs)` → B3 agg width k in 0..k (D-9), decided after the base runs and the
      pre-propose B1 analysis; 0 delivers the stopping-point-0 selection without a population step.
    - `replicate(outcome, final_labels)` → labels of finals to replicate once more (a B3 purchase); each
      replicate is an ADDITIONAL candidate `<label>rep` with the same tree (originals are never replaced).
    """

    analyze: Callable[[str, Sequence[RunView], Sequence[InterventionRecord]], ContrastReport | None] | None = None
    render_report: Callable[[ContrastReport], str] | None = None
    lessons: Callable[[str, int], str | None] | None = None
    allocate: Callable[[int, "RecursionOutcome"], AllocatorDecision] | None = None
    before_unit: Callable[[str, str], None] | None = None
    on_rollout: Callable[[RunView], None] | None = None
    fitness: Callable[[str, Mapping[str, RunView], "RecursionOutcome"], FitnessBundle | None] | None = None
    views: Callable[[str, int, "RecursionOutcome"], Mapping[str, str] | None] | None = None
    post_context: Callable[[Path], None] | None = None
    reflection_evidence: Callable[["RecursionOutcome", Any], Mapping[str, Any] | None] | None = None
    width: Callable[["RecursionOutcome", Sequence[RunView]], int] | None = None
    replicate: Callable[["RecursionOutcome", Sequence[str]], Sequence[str]] | None = None


@dataclass
class RecursionOutcome:
    mode: str  # "H2-code-faithful" | "H2-adapted"
    task_id: str
    base_runs: int
    rounds: int
    stages: list[StageRecord] = field(default_factory=list)
    trees: dict[str, HT.Tree] = field(default_factory=dict)
    rollouts: dict[str, RunView] = field(default_factory=dict)
    finals: list[str] = field(default_factory=list)
    round_manifests: list[RoundManifest] = field(default_factory=list)
    selection: SelectionRecord | None = None
    selections: dict[str, S.Selection] = field(default_factory=dict)
    nested_checkpoints: list[NestedCheckpoint] = field(default_factory=list)
    interventions: list[InterventionRecord] = field(default_factory=list)
    task_facts: list[TaskFact] = field(default_factory=list)
    rollout_labels: list[str] = field(default_factory=list)
    stage_labels: list[str] = field(default_factory=list)
    prompts_sent: list[str] = field(default_factory=list)
    contrast_reports: list[ContrastReport] = field(default_factory=list)
    reports_by_boundary: dict[int, ContrastReport] = field(default_factory=dict)
    reports_by_tag: dict[str, ContrastReport] = field(default_factory=dict)
    last_post_probe_report: ContrastReport | None = None
    retrieved_lessons: dict[str, str] = field(default_factory=dict)
    allocator_decisions: list[AllocatorDecision] = field(default_factory=list)
    experience: dict = field(default_factory=dict)
    library_entry_written: Path | None = None
    errors: list[str] = field(default_factory=list)
    similarity: dict[str, Any] = field(default_factory=dict)
    ledger_reconciliation: dict[str, Any] = field(default_factory=dict)
    schedule: str = "seq"  # "seq" | "agg" | "agg+seq" | "retry" (B3 width 0)
    agg_k: int | None = None  # executed agg width (main arm)
    replicate_labels: list[str] = field(default_factory=list)  # purchased extra replicates (additional candidates)
    provided_base_labels: list[str] = field(default_factory=list)
    deviation_manifest: dict[str, Any] = field(default_factory=dict)
    fitness_decisions: dict[str, Any] = field(default_factory=dict)

    def reconcile_ledger(self, ledger: BudgetLedger | None) -> dict[str, Any]:
        """Tier A7: reconcile the work recorded here against the ledger's actual events.

        Every rollout this recursion launched (not reused base runs) must have an executor episode
        reservation with its run id, and every stage that reached a proposer must have improver
        events for the task. Mismatches are reported and appended to `errors`.
        """
        if ledger is None:
            return {"ledger_supplied": False}
        task_recs = [
            r for r in ledger.records()
            if r.get("task_id") == self.task_id and r.get("role") != "task_envelope"
        ]
        by_role: dict[str, int] = {}
        settled_usd = 0.0
        run_ids_with_events = {r.get("run_id") for r in task_recs if r.get("run_id")}
        for r in task_recs:
            role = str(r.get("role") or "unknown")
            by_role[role] = by_role.get(role, 0) + 1
            if not r.get("replayed") and r.get("copilot_cost_usd") is not None:
                settled_usd += float(r["copilot_cost_usd"])
        launched = [lbl for lbl in self.rollout_labels if lbl not in self.provided_base_labels]
        # Only a ledger-backed executor (episodes reserve with their run id) can be checked.
        executor_ledgered = any(r.get("role") == "executor" for r in ledger.records())
        missing_runs = sorted(
            lbl for lbl in launched
            if executor_ledgered
            and (rv := self.rollouts.get(lbl)) is not None
            and not rv.error
            and rv.run_id not in run_ids_with_events
        )
        proposed = [s for s in self.stages if s.attempts > 0]
        improver_events = by_role.get("improver_author", 0)
        # Only a ledger-backed proposer (one that reserves improver work anywhere) can be checked.
        proposer_ledgered = any(r.get("role") == "improver_author" for r in ledger.records())
        missing_stage_events = proposer_ledgered and bool(proposed) and improver_events == 0
        rec = {
            "ledger_supplied": True,
            "task_ledger_events": len(task_recs),
            "by_role": dict(sorted(by_role.items())),
            "rollout_labels": len(self.rollout_labels),
            "launched_rollouts": len(launched),
            "stage_labels": len(self.stage_labels),
            "settled_usd": round(settled_usd, 6),
            "rollouts_without_ledger_event": missing_runs,
            "stages_without_improver_events": missing_stage_events,
            "consistent": not missing_runs and not missing_stage_events,
        }
        if not rec["consistent"]:
            msg = f"ledger reconciliation: rollouts without events {missing_runs}; stages without improver events {missing_stage_events}"
            if msg not in self.errors:
                self.errors.append(msg)
        self.ledger_reconciliation = rec
        return rec

    def assert_code_faithful_identity(self, k: int) -> None:
        """Enforce Harness2's `R = 4k` rollouts and `P = 3k` stages with no duplicate labels."""
        want_r, want_p = 4 * k, 3 * k
        dupes_r = sorted({lbl for lbl in self.rollout_labels if self.rollout_labels.count(lbl) > 1})
        dupes_p = sorted({lbl for lbl in self.stage_labels if self.stage_labels.count(lbl) > 1})
        if dupes_r or dupes_p or len(self.rollout_labels) != want_r or len(self.stage_labels) != want_p:
            raise FaithfulnessLedgerError(
                f"H2-code-faithful identity mismatch for k={k}: "
                f"R={len(self.rollout_labels)} (want {want_r}), P={len(self.stage_labels)} (want {want_p}), "
                f"dupes_r={dupes_r}, dupes_p={dupes_p}"
            )

    def assert_adapted_accounting(self) -> None:
        """Verify adapted nested sequential accounting: `R = b + 3*rounds` and `P = 3*rounds`."""
        want_r = self.base_runs + 3 * self.rounds
        want_p = 3 * self.rounds
        if len(self.rollout_labels) != want_r or len(self.stage_labels) != want_p:
            raise AssertionError(
                f"H2-adapted accounting mismatch: R={len(self.rollout_labels)} (want {want_r}), "
                f"P={len(self.stage_labels)} (want {want_p})"
            )

    def assert_adapted_agg_accounting(self, k: int) -> None:
        """Main-arm accounting: R = b + 3k + 3·(rounds-1) + purchased replicates; P = 3k + 3·(rounds-1)."""
        refine = max(0, self.rounds - 1)
        want_r = self.base_runs + 3 * k + 3 * refine + len(self.replicate_labels)
        want_p = 3 * k + 3 * refine
        dupes = sorted({lbl for lbl in self.rollout_labels if self.rollout_labels.count(lbl) > 1})
        if dupes or len(self.rollout_labels) != want_r or len(self.stage_labels) != want_p:
            raise AssertionError(
                f"H2-adapted agg accounting mismatch: R={len(self.rollout_labels)} (want {want_r}), "
                f"P={len(self.stage_labels)} (want {want_p}), dupes={dupes}"
            )

    def summary(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "task_id": self.task_id,
            "base_runs": self.base_runs,
            "rounds": self.rounds,
            "finals": self.finals,
            "rollouts": {
                lbl: {
                    "run_id": rv.run_id,
                    "ok": rv.ok,
                    "delivered": rv.delivered,
                    "t0_mandatory_passed": rv.t0_mandatory_passed,
                    "t0_regressions": list(rv.t0_regressions),
                    "candidate_tests": rv.candidate_tests_status,
                    "steps": rv.steps,
                    "wall_seconds": rv.wall_seconds,
                    "cost_usd": rv.cost_usd,
                    "error": rv.error,
                }
                for lbl, rv in self.rollouts.items()
            },
            "stages": [
                {
                    "label": s.label,
                    "dim": s.dim,
                    "kept_base": s.kept_base,
                    "fell_back": s.fell_back,
                    "execution_failed": s.execution_failed,
                    "attempts": s.attempts,
                    "harvested_files": s.harvested_files,
                    "usd": s.usd,
                    "notes": s.notes[:2000],
                    "error": s.error[:600],
                    "changed": sorted(
                        set(HT.diff_trees(self.trees.get("__base__", {}), s.tree)["added"])
                        | set(HT.diff_trees(self.trees.get("__base__", {}), s.tree)["modified"])
                    ),
                }
                for s in self.stages
            ],
            "selections": {tag: sel.to_dict() for tag, sel in self.selections.items()},
            "nested_checkpoints": [
                {"round": cp.stopping_round, "arm": cp.arm_name, "chosen": cp.selection.chosen_label}
                for cp in self.nested_checkpoints
            ],
            "allocator_decisions": [asdict(d) for d in self.allocator_decisions],
            "interventions": [i.to_dict() for i in self.interventions],
            "task_facts": [f.to_dict() for f in self.task_facts],
            "reports": {tag: r.to_dict() for tag, r in self.reports_by_tag.items()},
            "experience": {k: v for k, v in self.experience.items() if k != "raw"},
            "library_entry": str(self.library_entry_written) if self.library_entry_written else None,
            "similarity": dict(self.similarity),
            "ledger_reconciliation": dict(self.ledger_reconciliation),
            "schedule": self.schedule,
            "agg_k": self.agg_k,
            "deviation_manifest": dict(self.deviation_manifest),
            "fitness_decisions": dict(self.fitness_decisions),
            "errors": self.errors,
        }


# ── Stages and rollouts ───────────────────────────────────────────────────────────────────────


def _accept_tree(
    new: HT.Tree,
    fallback: HT.Tree,
    *,
    allow_subagents: bool,
    surface: HT.SurfaceSpec = HT.OPENCODE_V2_SURFACE,
) -> tuple[bool, str]:
    """Repair then validate a proposed tree against the arm's surface: (kept_base, "") or the error."""
    HT.autotrigger(surface, new)
    changed = HT.diff_trees(fallback, new)
    kept = not (changed["added"] or changed["removed"] or changed["modified"])
    try:
        HT.validate_tree(surface, new, allow_subagents=allow_subagents)
        C.assert_tree_has_no_grader_verdicts(new)
    except ValueError as exc:
        return kept, str(exc)
    return kept, ""


def _run_stage(
    *,
    label: str,
    dim: str,
    job: str,
    fallback: HT.Tree,
    proposer: ImproverProposer,
    ctx_root: Path,
    task_id: str,
    round_index: int,
    build_kwargs: Mapping[str, Any],
    allow_subagents: bool,
    prompts_sent: list[str],
    surface: HT.SurfaceSpec = HT.OPENCODE_V2_SURFACE,
    post_context: Callable[[Path], None] | None = None,
) -> StageRecord:
    """Build evidence, propose an edit, and retry an invalid proposal once (Harness2 `_run_stage`).

    `surface` is the arm's editable surface: harvest, validation and retry feedback all use it, so
    the evoh-b main arm can edit C9–C12 while the faithful arm stays on Harness2's C1–C7.
    `post_context(ctx_root)` installs editor-shell helpers (`context/bin/`) after the evidence build.
    """
    try:
        tree = C.build(ctx_root / label, surface=surface, **build_kwargs)
        if post_context is not None:
            post_context(tree.root)
        mission = C.mission(tree, job=job)
    except Exception as exc:
        return StageRecord(
            label=label,
            dim=dim,
            tree=dict(fallback),
            fell_back=True,
            error=f"could not build evidence: {type(exc).__name__}: {exc}"[:400],
        )
    prompts_sent.append(mission)

    err = ""
    spent = 0.0
    attempts = 0
    for attempt in range(1, STAGE_ATTEMPTS + 1):
        try:
            reply = proposer.call(
                mission
                + (
                    f"\n\n# YOUR PREVIOUS ATTEMPT WAS REJECTED\n\n{err}\n\n"
                    f"Fix it in `context/harness/` and reply again."
                    if err
                    else ""
                ),
                tree.root,
                f"{label}.a{attempt}",
                role="improver_author",
                harvest="context/harness",
                task_id=task_id,
                round_index=round_index,
            )
        except ProposerError as exc:
            spent += exc.cost_usd
            attempts += exc.attempts or 1
            return StageRecord(
                label=label,
                dim=dim,
                tree=dict(fallback),
                fell_back=True,
                error=str(exc)[:400],
                attempts=attempts,
                execution_failed=True,
                usd=spent,
            )
        spent += reply.cost_usd or 0.0
        attempts += max(1, reply.attempts)
        if not reply.ok or reply.harvested_dir is None:
            err = (
                "the harness directory did not come back from the session; edit the files "
                "in `context/harness/` in place"
            )
            continue
        rejected: list[str] = []
        new = HT.read_tree(surface, reply.harvested_dir, rejected=rejected)
        if not new:
            err = "`context/harness/` came back empty -- edit the files, do not delete them all"
            continue
        if rejected:
            examples = "`skills/doc_review/SKILL.md`, `scripts/check_totals.py`"
            if surface.allow_evoh_b_extensions:
                examples += ", `programs/find_callers/program.py`, `policies/c10_work.json`"
            err = (
                "these files are off the editable surface and were not applied: "
                + ", ".join(sorted(rejected)[:6])
                + ". Component names must be lowercase letters, digits, `_` or `-` "
                f"(e.g. {examples}); symlinks and non-regular files are never harvested."
            )
            HT.write_tree(surface, new, tree.root / "harness")
            continue
        kept, err = _accept_tree(new, fallback, allow_subagents=allow_subagents, surface=surface)
        if err:
            HT.write_tree(surface, new, tree.root / "harness")
            continue
        notes = re.search(r"<notes>(.*?)</notes>", reply.text, re.S)
        return StageRecord(
            label=label,
            dim=dim,
            tree=new,
            kept_base=kept,
            attempts=attempts,
            notes=notes.group(1).strip() if notes else reply.text.strip(),
            usd=spent,
            harvested_files=len(new),
        )

    return StageRecord(
        label=label,
        dim=dim,
        tree=dict(fallback),
        fell_back=True,
        error=err[:400],
        attempts=attempts,
        usd=spent,
    )


# A rollout error with this prefix is infrastructure (graded outcome unknown), not a candidate failure.
INFRA_ERROR_PREFIX = "infra_error: "


def _roll(
    substrate: OpencodeV2Substrate,
    *,
    task_id: str,
    label: str,
    tree: HT.Tree,
    runs_root: Path,
    timeout: int,
    hooks: RecursionHooks,
    allow_subagents: bool,
    run_prefix: str = "",
    round_index: int | None = None,
) -> RunView:
    """Materialise a harness and roll it once. A dead rollout is recorded, never raised.

    `run_prefix` keeps run ids unique when several arms of one task share a launcher or ledger;
    `round_index` reaches the ledger so costs attribute to stopping points.
    """
    run_id = f"{task_id}-{run_prefix}{label}"
    try:
        if hooks.before_unit is not None:
            hooks.before_unit("rollout", label)
        install = substrate.materialise(tree, label=label, allow_subagents=allow_subagents)
        exec_kw: dict[str, Any] = {"runs_root": runs_root, "timeout": timeout}
        if round_index is not None and _accepts_kwarg(substrate.execute, "round_index"):
            exec_kw["round_index"] = round_index
        rv = substrate.execute(task_id, install, [run_id], **exec_kw)[0]
        rv = RunView(**{**rv.__dict__, "label": label, "round_index": round_index})
    except SpendCapReached:
        raise
    except Exception as exc:
        # Infrastructure (a declared task setup that failed on the start state, `infra_error = True`) is recorded as
        # such: the run is unknown, never the candidate's 0 (evo_runner.graded_outcome).
        infra = INFRA_ERROR_PREFIX if getattr(exc, "infra_error", False) else ""
        rv = RunView(
            label=label,
            run_id=run_id,
            run_dir=runs_root / run_id,
            ok=False,
            delivered=False,
            harness_fingerprint=HT.tree_fingerprint(tree),
            error=f"{infra}{type(exc).__name__}: {exc}"[:600],
        )
    if hooks.on_rollout is not None:
        try:
            hooks.on_rollout(rv)
        except Exception:
            pass
    return rv


def _roll_many(
    substrate: OpencodeV2Substrate,
    items: Sequence[tuple[str, HT.Tree]],
    *,
    width: int,
    **kw: Any,
) -> dict[str, RunView]:
    """Roll independent harnesses, concurrently when `width > 1`, returned in the caller's order."""
    if not items:
        return {}
    n = max(1, min(len(items), width))
    if n == 1:
        return {label: _roll(substrate, label=label, tree=tree, **kw) for label, tree in items}
    with ThreadPoolExecutor(max_workers=n) as pool:
        got = list(pool.map(lambda it: _roll(substrate, label=it[0], tree=it[1], **kw), items))
    return {label: rv for (label, _), rv in zip(items, got)}


def _run_stages_parallel(specs: Sequence[dict[str, Any]], *, width: int) -> list[StageRecord]:
    if width <= 1 or len(specs) <= 1:
        return [_run_stage(**s) for s in specs]
    with ThreadPoolExecutor(max_workers=min(width, len(specs))) as pool:
        return list(pool.map(lambda s: _run_stage(**s), specs))


def _measured_round_maps(
    rollouts: Mapping[str, RunView], labels: Sequence[str]
) -> tuple[dict[str, str], dict[str, str]]:
    starts: dict[str, str] = {}
    scaffs: dict[str, str] = {}
    for lbl in labels:
        rv = rollouts.get(lbl)
        if rv is None:
            continue
        if rv.start_source_fingerprint:
            starts[lbl] = rv.start_source_fingerprint
        if rv.scaffolding_sha256:
            scaffs[lbl] = rv.scaffolding_sha256
    return starts, scaffs


def default_render_report(report: ContrastReport) -> str:
    """Markdown view of a B1 `ContrastReport` for improver contexts (layers kept separate)."""
    lines = [
        f"# Contrast report `{report.report_id}`",
        "",
        f"- analyzer: `{report.analyzer_version}` (root={report.root_model or 'none'}, "
        f"sub={report.sub_model or 'none'}, calls={dict(report.call_counts)})",
        f"- status: {report.status}",
    ]
    if report.shared_failures:
        lines += ["", "## Failures shared by every run", *[f"- {s}" for s in report.shared_failures]]
    if report.run_observations:
        lines += ["", "## Per-run observations"]
        lines += [f"- `{lbl}`: {obs}" for lbl, obs in report.run_observations.items()]
    if report.edit_rows:
        lines += ["", "## Harness edits"]
        for r in report.edit_rows:
            lines += [
                f"### `{r.edit_id}` — {r.label} (confidence {r.confidence:.2f})",
                f"- observed: {r.observed_fact}",
                f"- mechanism (hypothesis): {r.mechanism_hypothesis}",
                f"- outcome association: {r.outcome_association}",
                f"- intervention evidence: {r.intervention_evidence or 'none (no ablation run)'}",
                f"- supporting: {', '.join(r.supporting_pointers) or '-'}",
                f"- contradicting: {', '.join(r.contradicting_pointers) or '-'}",
            ]
    if report.omitted_regions or report.extraction_failures:
        lines += ["", "## Coverage gaps"]
        lines += [f"- omitted: {o}" for o in report.omitted_regions]
        lines += [f"- extraction failure: {e}" for e in report.extraction_failures]
    return "\n".join(lines) + "\n"


H2_FAITHFUL_ARM_NAME = "H2-code-faithful-on-OpenCode-V2"

# Tier C: Executor adapter limits reproduced from one named upstream adapter:
# Harness2's JobBench OpenCode adapter (`jobbench.py:499,799-812`, `jb_opencode_runner.py:300-313`).
JOBBENCH_ADAPTER_LIMITS: Mapping[str, Any] = {
    "adapter_name": "harness2.benchmarks.jobbench/jb_opencode_runner",
    # Upstream leaves AGENT_STEPS unset (jobbench.py:799-812). OpenCode V2 config and the ledger's
    # per-step reservation need an integer, so "unset" is emulated by a cap no real run reaches.
    "step_cap": None,
    "step_cap_emulated_as": 1000,
    "wall_timeout_s": 2400,  # jobbench.py:499 (_DEFAULT_TIMEOUT["oc"])
    "max_attempts_on_non_delivery": 2,  # jb_opencode_runner.py:300-313
}

H2_FAITHFUL_DEVIATION_MANIFEST: Mapping[str, Any] = {
    "arm_name": H2_FAITHFUL_ARM_NAME,
    "upstream_commit": "6868817",
    "host": "OpenCode v2.4.4 (upstream used v1.14)",
    "plugins_c8": "Excluded (editor-written plugins are not on the surface; C10 is offered only outside the faithful arm)",
    "inv_ignored_invariant_lever": "points at a `scripts/` check the always-on text requires (upstream: an enforcing plugin hook)",
    "prompt_profile": "WorkBuddy `code` slots + Java/Maven lens (`JAVA_REPO_PROMPTS`)",  # the java-maven profile
    "executor_adapter_limits": dict(JOBBENCH_ADAPTER_LIMITS),
    "trajectory_event_ids": "ev:<run_id>:<seq>:<hash> (added; upstream renders none)",
    "trivial_selection": "only when exactly one final delivers (upstream: k == 1 finals)",
}


def prompt_profile_label(profile: Any) -> str:
    """The deviation manifest's `prompt_profile` for the language/repository profile the editors' prompts used."""
    from .lang_profiles import DEFAULT_PROFILE

    name = getattr(profile, "name", profile) or DEFAULT_PROFILE
    if name == DEFAULT_PROFILE:
        return str(H2_FAITHFUL_DEVIATION_MANIFEST["prompt_profile"])
    return f"WorkBuddy `code` slots + the `{name}` profile's lens (`prompts_v2.bench_prompts({name!r})`)"


def _arm_surface(substrate: Any, surface: HT.SurfaceSpec | None) -> HT.SurfaceSpec:
    """The editable surface of an adapted arm: the substrate's delivery surface unless given.

    An explicit surface that differs from what the substrate delivers is refused: trees accepted
    on one surface would be rejected (or silently not delivered) by the other.
    """
    sub_fn = getattr(substrate, "surface", None)
    sub_surface = sub_fn() if callable(sub_fn) else None
    if surface is None:
        return sub_surface or HT.EVOH_B_SURFACE
    if sub_surface is not None and sub_surface.name != surface.name:
        raise ValueError(f"arm surface {surface.name!r} != substrate surface {sub_surface.name!r}")
    return surface


def _proposer_has_shell(proposer: Any) -> bool:
    cfg = getattr(proposer, "editor_shell", None)
    return bool(cfg is not None and getattr(cfg, "enabled", False))


def faithful_deviation_manifest(base: Mapping[str, Any], *, editor_shell: bool, allow_subagents: bool) -> dict[str, Any]:
    """The deviation manifest of one faithful run, stating what was actually configured."""
    out = dict(base)
    out["editor_shell"] = (
        "evoh_shell: Bubblewrap sandbox rooted at the context (no network, evidence views read-only); "
        "built-in shell denied" if editor_shell else "none: built-in shell denied (upstream editors had a shell)"
    )
    out["executor_subagents_c5"] = "enabled" if allow_subagents else "disabled (upstream JobBench/OpenCode enables them)"
    out["trajectory_reasoning"] = (
        "rendered as [THINKING] when the provider surfaces reasoning through `opencode run --thinking`; "
        "provider-encrypted reasoning never reaches the stream"
    )
    return out


def assert_code_faithful_config(
    *,
    base_tree: HT.Tree,
    role_models: Mapping[str, Any] | None = None,
    mechanisms: Mapping[str, bool] | None = None,
    hooks: RecursionHooks | None = None,
) -> dict[str, Any]:
    """Tier C contract assertion for `H2-code-faithful-on-OpenCode-V2`.

    Enforces:
    1. H0 start (`base_tree == {}`);
    2. Selector and reflector use the author model (when `role_models` supplied);
    3. No B1, B2, visibility-control, fitness_v2, C10, or C12 adaptations enabled;
    4. No adapted hooks (`analyze`, `lessons`, `allocate`) attached.
    Returns the deviation manifest upon passing.
    """
    if base_tree:
        raise ValueError(
            f"{H2_FAITHFUL_ARM_NAME} contract violation: must start from H0 (empty base_tree), got {sorted(base_tree)}"
        )
    if mechanisms:
        forbidden = (
            "fitness_v2",
            "b1_analyzer",
            "b2_library",
            "experience_bank",
            "visibility_control",
            "c10_required_checks",
            "c11_programs",
            "c12_call_budget",
            "parent_inheritance",
            "b3_allocator",
        )
        enabled = [m for m in forbidden if mechanisms.get(m)]
        if enabled:
            raise ValueError(
                f"{H2_FAITHFUL_ARM_NAME} contract violation: adapted mechanism(s) enabled: {enabled}"
            )
    if hooks is not None:
        adapted_hooks = {
            "analyze": hooks.analyze,
            "lessons": hooks.lessons,
            "allocate": hooks.allocate,
            "fitness": hooks.fitness,
            "views": hooks.views,
            "reflection_evidence": hooks.reflection_evidence,
            "width": hooks.width,
            "replicate": hooks.replicate,
        }
        attached = sorted(name for name, fn in adapted_hooks.items() if fn is not None)
        if attached:
            raise ValueError(
                f"{H2_FAITHFUL_ARM_NAME} contract violation: adapted hooks attached in faithful arm: {attached}"
            )
    if role_models:
        author = role_models.get("improver_author")
        for role_name in ("selector", "reflector"):
            rm = role_models.get(role_name)
            if author is not None and rm is not None and str(rm) != str(author):
                raise ValueError(
                    f"{H2_FAITHFUL_ARM_NAME} contract violation: {role_name} ({rm}) != improver_author ({author})"
                )
    return dict(H2_FAITHFUL_DEVIATION_MANIFEST)


def run_code_faithful_parallel(
    *,
    task_id: str,
    task_brief: str,
    k: int = 1,
    base_tree: HT.Tree | None = None,
    substrate: OpencodeV2Substrate,
    proposer: ImproverProposer,
    work_dir: Path,
    execution_identity: ExecutionIdentity,
    library: L.Library | None = None,
    source_dir: Path | None = None,
    base_rollouts: Sequence[RunView] = (),
    hooks: RecursionHooks | None = None,
    ledger: BudgetLedger | None = None,
    role_models: Mapping[str, Any] | None = None,
    mechanisms: Mapping[str, bool] | None = None,
    rollout_timeout: int = 2400,
    propose_workers: int = 2,
    rollout_workers: int = 2,
    allow_subagents: bool = True,
    run_prefix: str = "",
    editor_shell: bool | None = None,
    profile: Any = None,
) -> RecursionOutcome:
    """Faithful port of Harness2 `run_parallel` (`agg` mode, `harness2/core/recursion.py:354-460`).

    WIDTH schedule:
    - k base rollouts from H0;
    - 2k independent INV/DOM candidates (`inv1..invk`, `dom1..domk`) from shared base evidence;
    - 2k candidate rollouts;
    - k independent composers (`agg1..aggk`) from shared base + 2k candidate pool;
    - k final rollouts + pairwise line-Jaccard `diversity`;
    - label-free finals-only selection + reflection + whole-library storage.
    Enforces exact `R = 4k` rollouts and `P = 3k` stages. At k=1, agg equals seq.
    """
    if k < 1:
        raise ValueError(f"{H2_FAITHFUL_ARM_NAME} agg enforces k >= 1, got {k}")
    bt = dict(base_tree or {})
    manifest = assert_code_faithful_config(base_tree=bt, role_models=role_models, mechanisms=mechanisms, hooks=hooks)
    manifest["prompt_profile"] = prompt_profile_label(profile)
    hooks = hooks or RecursionHooks()
    work_dir = Path(work_dir)
    runs_root = work_dir / "runs"
    outcome = RecursionOutcome(mode=P.MODE_CODE_FAITHFUL, task_id=task_id, base_runs=k, rounds=k, schedule="agg")
    outcome.deviation_manifest = faithful_deviation_manifest(
        manifest, editor_shell=_proposer_has_shell(proposer) if editor_shell is None else editor_shell, allow_subagents=allow_subagents
    )
    outcome.trees["__base__"] = dict(bt)
    roll_kw = dict(
        task_id=task_id,
        runs_root=runs_root,
        timeout=rollout_timeout,
        hooks=hooks,
        allow_subagents=allow_subagents,
        run_prefix=run_prefix,
    )

    try:
        base_list = _base_runs(substrate, outcome, k, bt, base_rollouts, roll_kw)
        _manifest(outcome, execution_identity, 0, [rv.label for rv in base_list], ())
        for rv in base_list:
            if rv.error:
                outcome.errors.append(f"rollout {rv.label}: {rv.error}")
        lib_dir = library.context_dir() if library is not None else None
        common = dict(
            task_id=task_id,
            task_prompt=task_brief,
            rollouts=base_list,
            harness_tree=bt,
            library_dir=lib_dir,
            source_dir=source_dir,
        )

        # Phase 1: 2k independent INV/DOM proposals
        prop_specs = [
            dict(
                label=f"{dim.lower()}{i}",
                dim=dim,
                job=P.propose_job(dim, mode=P.MODE_CODE_FAITHFUL, k=k, index=i, round_t=None, profile=profile),
                fallback=bt,
                proposer=proposer,
                ctx_root=work_dir / "context",
                task_id=task_id,
                round_index=1,
                build_kwargs=dict(common),
                allow_subagents=allow_subagents,
                prompts_sent=outcome.prompts_sent,
            )
            for i in range(1, k + 1)
            for dim in ("INV", "DOM")
        ]
        _guard(hooks, "stage", f"agg_propose k={k}")
        stages = _run_stages_parallel(prop_specs, width=propose_workers)
        for st in stages:
            outcome.stages.append(st)
            outcome.stage_labels.append(st.label)
            outcome.trees[st.label] = st.tree
            if st.error:
                outcome.errors.append(f"stage {st.label}: {st.error}")

        rolled = _roll_many(substrate, [(st.label, st.tree) for st in stages], width=rollout_workers, round_index=1, **roll_kw)
        for lbl, rv in rolled.items():
            outcome.rollouts[lbl] = rv
            outcome.rollout_labels.append(lbl)
            if rv.error:
                outcome.errors.append(f"rollout {lbl}: {rv.error}")

        # Phase 2: k independent composers (`agg1..aggk`)
        pool_ev = [(st.label, st.tree, outcome.rollouts.get(st.label)) for st in stages]
        decisions = {st.label: st.notes or st.error for st in stages}
        agg_specs = [
            dict(
                label=f"agg{i}",
                dim="AGG",
                job=P.aggregate_job(mode=P.MODE_CODE_FAITHFUL, k=k, index=i, profile=profile),
                fallback=bt,
                proposer=proposer,
                ctx_root=work_dir / "context",
                task_id=task_id,
                round_index=1,
                build_kwargs={**common, "pool": pool_ev, "decisions": decisions},
                allow_subagents=allow_subagents,
                prompts_sent=outcome.prompts_sent,
            )
            for i in range(1, k + 1)
        ]
        _guard(hooks, "stage", f"agg_compose k={k}")
        aggs = _run_stages_parallel(agg_specs, width=propose_workers)
        for st in aggs:
            outcome.stages.append(st)
            outcome.stage_labels.append(st.label)
            outcome.trees[st.label] = st.tree
            outcome.finals.append(st.label)
            if st.error:
                outcome.errors.append(f"stage {st.label}: {st.error}")

        final_rolled = _roll_many(substrate, [(st.label, st.tree) for st in aggs], width=rollout_workers, round_index=1, **roll_kw)
        for lbl, rv in final_rolled.items():
            outcome.rollouts[lbl] = rv
            outcome.rollout_labels.append(lbl)
            if rv.error:
                outcome.errors.append(f"rollout {lbl}: {rv.error}")

        _manifest(outcome, execution_identity, 1, [st.label for st in stages] + [st.label for st in aggs], ())
        outcome.similarity = HT.diversity({st.label: st.tree for st in aggs})
        outcome.assert_code_faithful_identity(k)

        finals = {lbl: outcome.rollouts[lbl] for lbl in outcome.finals}
        if k > 1:
            _guard(hooks, "selector", "final")
        sel = S.run_selection(
            task_id=task_id,
            mode=P.MODE_CODE_FAITHFUL,
            tag=f"agg{k}",
            k=k,
            candidates=finals,
            task_prompt=task_brief,
            source_dir=source_dir,
            proposer=proposer,
            work_dir=work_dir,
            pool_kind="finals",
            t0_evidence=False, profile=profile
        )
        if sel.error:
            outcome.errors.append(f"selection {sel.tag}: {sel.error}")
        outcome.selections[sel.tag] = sel
        outcome.selection = sel.to_record()
        if library is not None and sel.ok:
            _guard(hooks, "reflector", "experience")
            exp = S.reflect_adoption(
                task_id=task_id,
                mode=P.MODE_CODE_FAITHFUL,
                sel=sel,
                candidates=outcome.rollouts,
                trees=outcome.trees,
                base_tree=bt,
                task_prompt=task_brief,
                source_dir=source_dir,
                proposer=proposer,
                work_dir=work_dir,
                decisions={s.label: s.notes or s.error for s in outcome.stages}, profile=profile
            )
            outcome.experience = exp
            if L.has_experience(exp):
                outcome.library_entry_written = library.add(
                    task_id,
                    outcome.trees.get(sel.chosen_label, bt),
                    why=sel.why,
                    label=sel.chosen_label,
                    run_id=sel.chosen_run_id,
                    experience=exp,
                )
    except SpendCapReached as exc:
        outcome.errors.append(f"spend_cap: {exc}")
        exc.partial_outcome = outcome  # type: ignore[attr-defined]  # the caller stages what was completed
        raise
    finally:
        outcome.reconcile_ledger(ledger)
        _write_summary(work_dir, outcome, ledger=ledger)
    return outcome


def run_adapted_parallel(
    *,
    task_id: str,
    task_brief: str,
    k: int = 1,
    base_runs: int = 2,
    base_tree: HT.Tree,
    substrate: OpencodeV2Substrate,
    proposer: ImproverProposer,
    work_dir: Path,
    execution_identity: ExecutionIdentity,
    library: L.Library | None = None,
    source_dir: Path | None = None,
    base_rollouts: Sequence[RunView] = (),
    hooks: RecursionHooks | None = None,
    reflect: bool = True,
    purchased_signals: Sequence[str] = (),
    ledger: BudgetLedger | None = None,
    store: KnowledgeStore | None = None,
    rollout_timeout: int = 1500,
    propose_workers: int = 2,
    rollout_workers: int = 2,
    allow_subagents: bool = True,
    run_prefix: str = "",
    max_refine_rounds: int = 0,
    logged: bool = True,
    surface: HT.SurfaceSpec | None = None,
    profile: Any = None,
) -> RecursionOutcome:
    """Main-arm adapted recursion: one parallel `agg` population step, then B3-gated `seq` refinement.

    1. `base_runs` rollouts of the inherited `base_tree` (archive parent or H0); stopping point 0
       (`retry`) selects among them.
    2. B1 analysis, then 2k independent INV/DOM candidates from the shared base evidence, their
       rollouts, post-probe B1, k independent `agg` composers and their rollouts (Harness2
       `run_parallel` on the evoh-b surface).
    3. Stopping point 1 selects among the exact incumbents and the k finals (Fitness v2 when hooked).
    4. Up to `max_refine_rounds` sequential rounds (labels `r<t>inv`, `r<t>dom`, `r<t>c`) build on the
       selected harness; before each, B3 (`hooks.allocate`) decides whether to continue and that decision
       is executed (`logged` is kept for signature compatibility; the allocator's logged/acting modes
       decide which policy produced the executed action).
    5. Reflection on the delivered selection (DEV outcomes after selection when hooked) and a
       library entry for the adopted tree.

    Accounting: R = b + 3k + 3·refine_rounds rollouts and P = 3k + 3·refine_rounds stages.
    """
    if k < 1 or base_runs < 1 or max_refine_rounds < 0:
        raise ValueError(f"invalid k={k}, base_runs={base_runs} or max_refine_rounds={max_refine_rounds}")
    surface = _arm_surface(substrate, surface)
    hooks = hooks or RecursionHooks()
    work_dir = Path(work_dir)
    runs_root = work_dir / "runs"
    outcome = RecursionOutcome(mode=P.MODE_ADAPTED, task_id=task_id, base_runs=base_runs, rounds=0, schedule="agg")
    outcome.trees["__base__"] = dict(base_tree)
    render = hooks.render_report or default_render_report
    roll_kw = dict(
        task_id=task_id,
        runs_root=runs_root,
        timeout=rollout_timeout,
        hooks=hooks,
        allow_subagents=allow_subagents,
        run_prefix=run_prefix,
    )
    stage_kw = dict(
        proposer=proposer,
        ctx_root=work_dir / "context",
        task_id=task_id,
        allow_subagents=allow_subagents,
        prompts_sent=outcome.prompts_sent,
        surface=surface,
        post_context=hooks.post_context,
    )
    held_env = None
    if ledger is not None:
        held_env = ledger.reserve_task_path(
            task_id=task_id,
            max_rollouts=base_runs + 3 * k + 3 * max_refine_rounds,
            max_stages=3 * k + 3 * max_refine_rounds,
            max_selectors=2 + max_refine_rounds,
        )
    if store is not None:
        store.begin_task(task_id)
    try:
        base_list = _base_runs(substrate, outcome, base_runs, base_tree, base_rollouts, roll_kw)
        _manifest(outcome, execution_identity, 0, [rv.label for rv in base_list], tuple(purchased_signals))
        for rv in base_list:
            outcome.trees[rv.label] = dict(base_tree)
        lib_dir = library.context_dir() if library is not None else None
        incumbents = {rv.label: rv for rv in base_list}

        sel0 = _select(outcome, hooks, "r0", incumbents, task_brief, source_dir, proposer, work_dir, "finals", profile=profile)
        _checkpoint(outcome, 0, "retry", sel0, ())

        pre_analysis = _analyze(outcome, hooks, "pre_r1", 0, list(base_list))
        k_max = k
        if hooks.width is not None:
            k = max(0, min(k_max, int(hooks.width(outcome, list(base_list)))))
        outcome.agg_k = k
        if k == 0:
            # B3 chose no population step: deliver the stopping-point-0 selection (no refinement).
            outcome.schedule = "retry"
            outcome.assert_adapted_agg_accounting(0)
            outcome.selection = outcome.nested_checkpoints[-1].selection
            raise _RetryOnly()
        lessons_md = _lessons(outcome, hooks, "propose", 1)
        analysis_md = {tag: render(rep) for tag, rep in pre_analysis.items()}
        common = dict(
            task_id=task_id,
            task_prompt=task_brief,
            rollouts=base_list,
            harness_tree=base_tree,
            library_dir=lib_dir,
            source_dir=source_dir,
            checks=True,
            analysis=analysis_md,
            lessons_md=lessons_md,
            patches=True,
            views=_views(outcome, hooks, "propose", 1),
        )
        prop_specs = [
            dict(
                label=f"{dim.lower()}{i}",
                dim=dim,
                job=P.propose_job(dim, mode=P.MODE_ADAPTED, k=k, index=i, round_t=None, has_lessons=lessons_md is not None, profile=profile),
                fallback=base_tree,
                round_index=1,
                build_kwargs=dict(common),
                **stage_kw,
            )
            for i in range(1, k + 1)
            for dim in ("INV", "DOM")
        ]
        _guard(hooks, "stage", f"adapted_agg_propose k={k}")
        stages = _run_stages_parallel(prop_specs, width=propose_workers)
        _record_stages(outcome, stages, base_tree=base_tree, t=1, ident=execution_identity)
        rolled = _roll_many(substrate, [(st.label, st.tree) for st in stages], width=rollout_workers, round_index=1, **roll_kw)
        for lbl, rv in rolled.items():
            outcome.rollouts[lbl] = rv
            outcome.rollout_labels.append(lbl)

        pool_ev = [(st.label, st.tree, outcome.rollouts.get(st.label)) for st in stages]
        post_analysis = _analyze(
            outcome,
            hooks,
            "post_probe_r1",
            None,
            list(base_list) + [h[2] for h in pool_ev if h[2] is not None],
            interventions=list(outcome.interventions),
        )
        if "post_probe_r1" in post_analysis:
            outcome.last_post_probe_report = post_analysis["post_probe_r1"]
        comp_lessons = _lessons(outcome, hooks, "compose", 1)
        agg_specs = [
            dict(
                label=f"agg{i}",
                dim="AGG",
                job=P.aggregate_job(mode=P.MODE_ADAPTED, k=k, index=i, base_runs=base_runs, has_lessons=comp_lessons is not None, profile=profile),
                fallback=base_tree,
                round_index=1,
                build_kwargs={
                    **common,
                    "pool": pool_ev,
                    "decisions": {s.label: s.notes or s.error for s in outcome.stages},
                    "analysis": {**analysis_md, **{tag: render(rep) for tag, rep in post_analysis.items()}},
                    "lessons_md": comp_lessons,
                    "views": _views(outcome, hooks, "compose", 1),
                },
                **stage_kw,
            )
            for i in range(1, k + 1)
        ]
        _guard(hooks, "stage", f"adapted_agg_compose k={k}")
        aggs = _run_stages_parallel(agg_specs, width=propose_workers)
        _record_stages(outcome, aggs, base_tree=base_tree, t=1, ident=execution_identity)
        final_rolled = _roll_many(substrate, [(st.label, st.tree) for st in aggs], width=rollout_workers, round_index=1, **roll_kw)
        for lbl, rv in final_rolled.items():
            outcome.rollouts[lbl] = rv
            outcome.rollout_labels.append(lbl)
        outcome.finals.extend(st.label for st in aggs)
        _manifest(outcome, execution_identity, 1, [st.label for st in stages] + [st.label for st in aggs], tuple(purchased_signals))
        outcome.similarity = HT.diversity({st.label: st.tree for st in aggs})
        outcome.rounds = 1

        checkpoint_pool: dict[str, RunView] = {**incumbents, **{st.label: outcome.rollouts[st.label] for st in aggs}}
        if hooks.replicate is not None:
            # B3 purchase: extra replicates of finals as additional, separately labelled candidates.
            wanted = [lbl for lbl in hooks.replicate(outcome, [st.label for st in aggs]) if lbl in outcome.trees]
            reps = _roll_many(substrate, [(f"{lbl}rep", outcome.trees[lbl]) for lbl in wanted], width=rollout_workers,
                              round_index=1, **roll_kw)
            for lbl, rv in reps.items():
                outcome.rollouts[lbl] = rv
                outcome.rollout_labels.append(lbl)
                outcome.replicate_labels.append(lbl)
                outcome.trees[lbl] = dict(outcome.trees[lbl[: -len("rep")]])
                checkpoint_pool[lbl] = rv
        sel1 = _select(outcome, hooks, "r1", checkpoint_pool, task_brief, source_dir, proposer, work_dir, "mixed", profile=profile)
        _checkpoint(outcome, 1, f"agg={k}", sel1, tuple(purchased_signals))

        # Sequential refinement on top of the selected harness, gated by B3 before each round.
        history: list[tuple[str, HT.Tree | None, RunView | None]] = list(pool_ev) + [
            (st.label, st.tree, outcome.rollouts.get(st.label)) for st in aggs
        ]
        current = dict(outcome.trees.get(sel1.chosen_label, base_tree)) if sel1.ok else dict(base_tree)
        if max_refine_rounds:
            outcome.schedule = "agg+seq"
        for t in range(2, 2 + max_refine_rounds):
            pre = _analyze(outcome, hooks, f"pre_r{t}", t - 1, list(base_list) + [h[2] for h in history if h[2]])
            if hooks.allocate is not None:
                # The allocator's decision is the EXECUTED action (its logged/acting modes differ only in
                # which policy produced it); its propensity must describe what happens here (P16).
                decision = hooks.allocate(t, outcome)
                outcome.allocator_decisions.append(decision)
                if not decision.continue_:
                    break
            r_lessons = _lessons(outcome, hooks, "propose", t)
            r_analysis = {tag: render(rep) for tag, rep in pre.items()}
            r_common = {
                **common,
                "harness_tree": current,
                "analysis": r_analysis,
                "lessons_md": r_lessons,
                "views": _views(outcome, hooks, "propose", t),
            }
            specs = [
                dict(
                    # Refinement labels live in their own namespace: the agg population already used
                    # `inv1..invk` / `dom1..domk`, which `inv{t}` would overwrite for k >= t.
                    label=f"r{t}{dim.lower()}",
                    dim=dim,
                    job=P.propose_job(dim, mode=P.MODE_ADAPTED, round_t=t, has_lessons=r_lessons is not None, profile=profile),
                    fallback=current,
                    round_index=t,
                    build_kwargs={**r_common, "pool": list(history), "decisions": {s.label: s.notes or s.error for s in outcome.stages}},
                    **stage_kw,
                )
                for dim in ("INV", "DOM")
            ]
            _guard(hooks, "stage", f"propose r{t}")
            r_stages = _run_stages_parallel(specs, width=propose_workers)
            _record_stages(outcome, r_stages, base_tree=current, t=t, ident=execution_identity)
            r_rolled = _roll_many(substrate, [(st.label, st.tree) for st in r_stages], width=rollout_workers, round_index=t, **roll_kw)
            for lbl, rv in r_rolled.items():
                outcome.rollouts[lbl] = rv
                outcome.rollout_labels.append(lbl)
            round_pool = list(history) + [(st.label, st.tree, outcome.rollouts.get(st.label)) for st in r_stages]
            post = _analyze(
                outcome,
                hooks,
                f"post_probe_r{t}",
                None,
                list(base_list) + [h[2] for h in round_pool if h[2] is not None],
                interventions=[i for i in outcome.interventions if i.round_index == t],
            )
            if f"post_probe_r{t}" in post:
                outcome.last_post_probe_report = post[f"post_probe_r{t}"]
            c_lessons = _lessons(outcome, hooks, "compose", t)
            ck = f"r{t}c"
            _guard(hooks, "stage", ck)
            comp = _run_stage(
                label=ck,
                dim="COMPOSE",
                job=P.compose_job(mode=P.MODE_ADAPTED, t=t, base_runs=base_runs, has_lessons=c_lessons is not None, profile=profile),
                fallback=current,
                round_index=t,
                build_kwargs={
                    **r_common,
                    "pool": round_pool,
                    "decisions": {s.label: s.notes or s.error for s in outcome.stages},
                    "analysis": {**r_analysis, **{tag: render(rep) for tag, rep in post.items()}},
                    "lessons_md": c_lessons,
                    "views": _views(outcome, hooks, "compose", t),
                },
                **stage_kw,
            )
            _record_stages(outcome, [comp], base_tree=current, t=t, ident=execution_identity)
            outcome.rollouts[ck] = _roll(substrate, label=ck, tree=comp.tree, round_index=t, **roll_kw)
            outcome.rollout_labels.append(ck)
            outcome.finals.append(ck)
            checkpoint_pool[ck] = outcome.rollouts[ck]
            outcome.rounds = t
            _manifest(outcome, execution_identity, t, [st.label for st in r_stages] + [ck], tuple(purchased_signals))
            sel_t = _select(outcome, hooks, f"r{t}", checkpoint_pool, task_brief, source_dir, proposer, work_dir, "mixed", profile=profile)
            _checkpoint(outcome, t, f"r={t}", sel_t, tuple(purchased_signals))
            history = round_pool + [(ck, comp.tree, outcome.rollouts[ck])]
            current = comp.tree

        outcome.assert_adapted_agg_accounting(k)
        outcome.selection = outcome.nested_checkpoints[-1].selection
    except _RetryOnly:
        pass
    except SpendCapReached as exc:
        outcome.errors.append(f"spend_cap: {exc}")
        exc.partial_outcome = outcome  # type: ignore[attr-defined]  # the caller stages what was completed
        raise
    finally:
        if held_env is not None and ledger is not None:
            ledger.release(held_env.reservation_id)
        if store is not None:
            store.end_task(task_id)
        outcome.reconcile_ledger(ledger)
        _write_summary(work_dir, outcome, ledger=ledger, store=store)

    final_sel = outcome.selections.get(f"r{outcome.rounds}") or outcome.selections.get("r0")
    if reflect and final_sel is not None and final_sel.ok:
        _reflect_and_store(
            outcome,
            hooks,
            final_sel,
            base_tree=base_tree,
            task_brief=task_brief,
            source_dir=source_dir,
            proposer=proposer,
            work_dir=work_dir,
            library=library,
            render=render, profile=profile
        )
        outcome.reconcile_ledger(ledger)
        _write_summary(work_dir, outcome, ledger=ledger, store=store)
    return outcome


class _RetryOnly(Exception):
    """Internal: B3 width 0 ends the main arm after stopping point 0."""


def _views(outcome: RecursionOutcome, hooks: RecursionHooks, stage: str, t: int) -> Mapping[str, str] | None:
    if hooks.views is None:
        return None
    try:
        return hooks.views(stage, t, outcome)
    except Exception as exc:
        outcome.errors.append(f"views {stage}{t}: {type(exc).__name__}: {exc}"[:400])
        return None


def _record_stages(
    outcome: RecursionOutcome,
    stages: Sequence[StageRecord],
    *,
    base_tree: HT.Tree,
    t: int,
    ident: ExecutionIdentity,
) -> None:
    """Append stages and their intervention/task-fact records (adapted mode)."""
    for st in stages:
        outcome.stages.append(st)
        outcome.stage_labels.append(st.label)
        outcome.trees[st.label] = st.tree
        if st.error:
            outcome.errors.append(f"stage {st.label}: {st.error}")
        ints, facts = HT.extract_interventions_and_facts(
            task_id=outcome.task_id,
            round_index=t,
            editor=st.dim,
            base_tree=base_tree,
            candidate_tree=st.tree,
            source_fingerprint=ident.task_start_state_id,
            cited_pointers=tuple(sorted(set(re.findall(r"ev:[A-Za-z0-9_.:\-]+", st.notes)))),
        )
        outcome.interventions.extend(ints)
        outcome.task_facts.extend(facts)


def _reflect_and_store(
    outcome: RecursionOutcome,
    hooks: RecursionHooks,
    sel: S.Selection,
    *,
    base_tree: HT.Tree,
    task_brief: str,
    source_dir: Path | None,
    proposer: ImproverProposer,
    work_dir: Path,
    library: L.Library | None,
    render: Callable[[ContrastReport], str],
    profile: Any = None,
) -> None:
    """Adapted reflection after the selection is committed; DEV outcomes/fitness via the hook."""
    _guard(hooks, "reflector", "experience")
    evidence: Mapping[str, Any] = {}
    if hooks.reflection_evidence is not None:
        try:
            evidence = hooks.reflection_evidence(outcome, sel) or {}
        except Exception as exc:
            outcome.errors.append(f"reflection evidence: {type(exc).__name__}: {exc}"[:400])
    reflect_analysis = {tag: render(rep) for tag, rep in outcome.reports_by_tag.items() if tag.startswith("post_probe")}
    exp = S.reflect_adoption(
        task_id=outcome.task_id,
        mode=P.MODE_ADAPTED,
        sel=sel,
        candidates=dict(outcome.rollouts),
        trees=outcome.trees,
        base_tree=base_tree,
        task_prompt=task_brief,
        source_dir=source_dir,
        proposer=proposer,
        work_dir=work_dir,
        decisions={s.label: s.notes or s.error for s in outcome.stages},
        analysis=reflect_analysis,
        lessons_md=_lessons(outcome, hooks, "reflect", outcome.rounds),
        outcomes_md=evidence.get("outcomes_md"),
        fitness_md=evidence.get("fitness_md"),
        outcomes_split=evidence.get("outcomes_split"), profile=profile
    )
    outcome.experience = exp
    if library is not None and L.has_experience(exp):
        outcome.library_entry_written = library.add(
            outcome.task_id,
            outcome.trees.get(sel.chosen_label, base_tree),
            why=sel.why,
            label=sel.chosen_label,
            run_id=sel.chosen_run_id,
            experience=exp,
        )


# ── H2-code-faithful ──────────────────────────────────────────────────────────────────────────


def run_code_faithful_sequential(
    *,
    task_id: str,
    task_brief: str,
    k: int,
    base_tree: HT.Tree,
    substrate: OpencodeV2Substrate,
    proposer: ImproverProposer,
    work_dir: Path,
    execution_identity: ExecutionIdentity,
    library: L.Library | None = None,
    source_dir: Path | None = None,
    base_rollouts: Sequence[RunView] = (),
    hooks: RecursionHooks | None = None,
    ledger: BudgetLedger | None = None,
    role_models: Mapping[str, Any] | None = None,
    mechanisms: Mapping[str, bool] | None = None,
    rollout_timeout: int = 2400,
    propose_workers: int = 2,
    rollout_workers: int = 1,
    allow_subagents: bool = True,
    run_prefix: str = "",
    editor_shell: bool | None = None,
    profile: Any = None,
) -> RecursionOutcome:
    """H2-code-faithful sequential recursion: b = R = k, finals-only label-free selection, 4k/3k.

    Runs under the `H2-code-faithful-on-OpenCode-V2` contract (`assert_code_faithful_config`):
    H0 start, no adapted hooks or mechanisms, selector/reflector on the author model when
    `role_models` is supplied. The deviation manifest is recorded in the summary.
    """
    if k < 1:
        raise ValueError(f"H2-code-faithful enforces k >= 1, got {k}")
    manifest = assert_code_faithful_config(base_tree=base_tree, role_models=role_models, mechanisms=mechanisms, hooks=hooks)
    manifest["prompt_profile"] = prompt_profile_label(profile)
    hooks = hooks or RecursionHooks()
    work_dir = Path(work_dir)
    runs_root = work_dir / "runs"
    outcome = RecursionOutcome(mode=P.MODE_CODE_FAITHFUL, task_id=task_id, base_runs=k, rounds=k)
    outcome.deviation_manifest = faithful_deviation_manifest(
        manifest, editor_shell=_proposer_has_shell(proposer) if editor_shell is None else editor_shell, allow_subagents=allow_subagents
    )
    outcome.trees["__base__"] = dict(base_tree)
    roll_kw = dict(
        task_id=task_id,
        runs_root=runs_root,
        timeout=rollout_timeout,
        hooks=hooks,
        allow_subagents=allow_subagents,
        run_prefix=run_prefix,
    )

    try:
        base_list = _base_runs(substrate, outcome, k, base_tree, base_rollouts, roll_kw)
        # Tier A7: include base runs in P2 manifests (round 0).
        _manifest(outcome, execution_identity, 0, [rv.label for rv in base_list], ())
        for rv in base_list:
            if rv.error:
                outcome.errors.append(f"rollout {rv.label}: {rv.error}")
        lib_dir = library.context_dir() if library is not None else None
        current = dict(base_tree)
        history: list[tuple[str, HT.Tree | None, RunView | None]] = []
        for t in range(1, k + 1):
            common = dict(
                task_id=task_id,
                task_prompt=task_brief,
                rollouts=base_list,
                harness_tree=current,
                library_dir=lib_dir,
                source_dir=source_dir,
            )
            decisions = {s.label: s.notes or s.error for s in outcome.stages}
            specs = [
                dict(
                    label=f"{dim.lower()}{t}",
                    dim=dim,
                    job=P.propose_job(dim, mode=P.MODE_CODE_FAITHFUL, k=k, index=t, round_t=(t if k > 1 else None), profile=profile),
                    fallback=current,
                    proposer=proposer,
                    ctx_root=work_dir / "context",
                    task_id=task_id,
                    round_index=t,
                    build_kwargs={**common, "pool": list(history), "decisions": decisions},
                    allow_subagents=allow_subagents,
                    prompts_sent=outcome.prompts_sent,
                )
                for dim in ("INV", "DOM")
            ]
            _guard(hooks, "stage", f"propose r{t}")
            stages = _run_stages_parallel(specs, width=propose_workers)
            for st in stages:
                outcome.stages.append(st)
                outcome.stage_labels.append(st.label)
                outcome.trees[st.label] = st.tree
                if st.error:
                    outcome.errors.append(f"stage {st.label}: {st.error}")
            rolled = _roll_many(substrate, [(st.label, st.tree) for st in stages], width=rollout_workers, round_index=t, **roll_kw)
            for lbl, rv in rolled.items():
                outcome.rollouts[lbl] = rv
                outcome.rollout_labels.append(lbl)
                if rv.error:
                    outcome.errors.append(f"rollout {lbl}: {rv.error}")
            round_pool = list(history) + [(st.label, st.tree, outcome.rollouts.get(st.label)) for st in stages]
            ck = f"c{t}"
            _guard(hooks, "stage", ck)
            comp = _run_stage(
                label=ck,
                dim="COMPOSE",
                job=P.compose_job(mode=P.MODE_CODE_FAITHFUL, t=t, k=k, profile=profile),
                fallback=current,
                proposer=proposer,
                ctx_root=work_dir / "context",
                task_id=task_id,
                round_index=t,
                build_kwargs={
                    **common,
                    "pool": round_pool,
                    "decisions": {s.label: s.notes or s.error for s in outcome.stages},
                },
                allow_subagents=allow_subagents,
                prompts_sent=outcome.prompts_sent,
            )
            outcome.stages.append(comp)
            outcome.stage_labels.append(ck)
            outcome.trees[ck] = comp.tree
            if comp.error:
                outcome.errors.append(f"stage {ck}: {comp.error}")
            rv_ck = _roll(substrate, label=ck, tree=comp.tree, round_index=t, **roll_kw)
            outcome.rollouts[ck] = rv_ck
            outcome.rollout_labels.append(ck)
            if rv_ck.error:
                outcome.errors.append(f"rollout {ck}: {rv_ck.error}")
            outcome.finals.append(ck)
            _manifest(outcome, execution_identity, t, [st.label for st in stages] + [ck], ())
            history = round_pool + [(ck, comp.tree, outcome.rollouts[ck])]
            current = comp.tree

        outcome.assert_code_faithful_identity(k)
        finals = {lbl: outcome.rollouts[lbl] for lbl in outcome.finals}
        if k > 1:
            _guard(hooks, "selector", "final")
        sel = S.run_selection(
            task_id=task_id,
            mode=P.MODE_CODE_FAITHFUL,
            tag=f"seq{k}",
            k=k,
            candidates=finals,
            task_prompt=task_brief,
            source_dir=source_dir,
            proposer=proposer,
            work_dir=work_dir,
            pool_kind="finals",
            t0_evidence=False, profile=profile
        )
        if sel.error:
            outcome.errors.append(f"selection {sel.tag}: {sel.error}")
        outcome.selections[sel.tag] = sel
        outcome.selection = sel.to_record()
        if library is not None and sel.ok:
            _guard(hooks, "reflector", "experience")
            exp = S.reflect_adoption(
                task_id=task_id,
                mode=P.MODE_CODE_FAITHFUL,
                sel=sel,
                candidates=outcome.rollouts,
                trees=outcome.trees,
                base_tree=base_tree,
                task_prompt=task_brief,
                source_dir=source_dir,
                proposer=proposer,
                work_dir=work_dir,
                decisions={s.label: s.notes or s.error for s in outcome.stages}, profile=profile
            )
            outcome.experience = exp
            if L.has_experience(exp):
                outcome.library_entry_written = library.add(
                    task_id,
                    outcome.trees.get(sel.chosen_label, base_tree),
                    why=sel.why,
                    label=sel.chosen_label,
                    run_id=sel.chosen_run_id,
                    experience=exp,
                )
    except SpendCapReached as exc:
        outcome.errors.append(f"spend_cap: {exc}")
        exc.partial_outcome = outcome  # type: ignore[attr-defined]  # the caller stages what was completed
        raise
    finally:
        outcome.reconcile_ledger(ledger)
        _write_summary(work_dir, outcome, ledger=ledger)
    return outcome


# ── H2-adapted (nested, logged) ───────────────────────────────────────────────────────────────


def run_adapted_nested_sequential(
    *,
    task_id: str,
    task_brief: str,
    base_tree: HT.Tree,
    substrate: OpencodeV2Substrate,
    proposer: ImproverProposer,
    work_dir: Path,
    execution_identity: ExecutionIdentity,
    base_runs: int = 2,
    max_rounds: int = 3,
    library: L.Library | None = None,
    source_dir: Path | None = None,
    base_rollouts: Sequence[RunView] = (),
    hooks: RecursionHooks | None = None,
    logged: bool = True,
    reflect: bool = True,
    purchased_signals: Sequence[str] = (),
    ledger: BudgetLedger | None = None,
    store: KnowledgeStore | None = None,
    rollout_timeout: int = 1500,
    propose_workers: int = 2,
    rollout_workers: int = 1,
    allow_subagents: bool = True,
    run_prefix: str = "",
    surface: HT.SurfaceSpec | None = None,
    profile: Any = None,
) -> RecursionOutcome:
    """H2-adapted nested sequential recursion (b, R_max decoupled; T0-gated; incumbent-eligible).

    With `logged=True` every task runs to `R_max` so every stopping point is observed (§9.6); B3
    decisions are still computed and recorded at each boundary. With `logged=False` a B3 "stop"
    ends the recursion at that boundary.
    """
    if base_runs < 1 or max_rounds < 0:
        raise ValueError(f"invalid base_runs={base_runs} or max_rounds={max_rounds}")
    surface = _arm_surface(substrate, surface)
    hooks = hooks or RecursionHooks()
    work_dir = Path(work_dir)
    runs_root = work_dir / "runs"
    outcome = RecursionOutcome(mode=P.MODE_ADAPTED, task_id=task_id, base_runs=base_runs, rounds=0)
    outcome.trees["__base__"] = dict(base_tree)
    render = hooks.render_report or default_render_report
    roll_kw = dict(
        task_id=task_id,
        runs_root=runs_root,
        timeout=rollout_timeout,
        hooks=hooks,
        allow_subagents=allow_subagents,
        run_prefix=run_prefix,
    )

    held_env = None
    if ledger is not None:
        # Tier A7 / P4: hold the task-level maximum path reservation across the task; child
        # reservations draw from it (ledger.reserve), and the unused remainder is released in `finally`.
        held_env = ledger.reserve_task_path(
            task_id=task_id,
            max_rollouts=base_runs + 3 * max_rounds,
            max_stages=3 * max_rounds,
            max_selectors=max_rounds + 2,
        )

    if store is not None:
        store.begin_task(task_id)
    try:
        base_list = _base_runs(substrate, outcome, base_runs, base_tree, base_rollouts, roll_kw)
        # Tier A7: include base runs in P2 manifests (round 0).
        _manifest(outcome, execution_identity, 0, [rv.label for rv in base_list], tuple(purchased_signals))
        for rv in base_list:
            outcome.trees[rv.label] = dict(base_tree)
        lib_dir = library.context_dir() if library is not None else None
        incumbents = {rv.label: rv for rv in base_list}

        # Stopping point 0 (`retry`): the selector over the base runs alone.
        sel0 = _select(outcome, hooks, "r0", incumbents, task_brief, source_dir, proposer, work_dir, "finals", profile=profile)
        _checkpoint(outcome, 0, "retry", sel0, ())

        current = dict(base_tree)
        history: list[tuple[str, HT.Tree | None, RunView | None]] = []
        checkpoint_pool: dict[str, RunView] = dict(incumbents)
        for t in range(1, max_rounds + 1):
            # §5.5 step 4: B1 analysis before the allocation decision.
            pre_tag = f"pre_r{t}"
            analysis = _analyze(outcome, hooks, pre_tag, t - 1, list(base_list) + [h[2] for h in history if h[2]])
            # §5.5 step 5: B3 allocation decision.
            if hooks.allocate is not None:
                decision = hooks.allocate(t, outcome)
                outcome.allocator_decisions.append(decision)
                if not logged and not decision.continue_:
                    break
            lessons_md = _lessons(outcome, hooks, "propose", t)
            analysis_md = {tag: render(rep) for tag, rep in analysis.items()}
            common = dict(
                task_id=task_id,
                task_prompt=task_brief,
                rollouts=base_list,
                harness_tree=current,
                library_dir=lib_dir,
                source_dir=source_dir,
                checks=True,
                analysis=analysis_md,
                lessons_md=lessons_md,
                patches=True,
                views=_views(outcome, hooks, "propose", t),
            )
            decisions = {s.label: s.notes or s.error for s in outcome.stages}
            specs = [
                dict(
                    label=f"{dim.lower()}{t}",
                    dim=dim,
                    job=P.propose_job(
                        dim, mode=P.MODE_ADAPTED, round_t=(t if t > 1 else None), has_lessons=lessons_md is not None, profile=profile
                    ),
                    fallback=current,
                    proposer=proposer,
                    ctx_root=work_dir / "context",
                    task_id=task_id,
                    round_index=t,
                    build_kwargs={**common, "pool": list(history), "decisions": decisions},
                    allow_subagents=allow_subagents,
                    prompts_sent=outcome.prompts_sent,
                    surface=surface,
                    post_context=hooks.post_context,
                )
                for dim in ("INV", "DOM")
            ]
            _guard(hooks, "stage", f"propose r{t}")
            stages = _run_stages_parallel(specs, width=propose_workers)
            for st in stages:
                outcome.stages.append(st)
                outcome.stage_labels.append(st.label)
                outcome.trees[st.label] = st.tree
                ints, facts = HT.extract_interventions_and_facts(
                    task_id=task_id,
                    round_index=t,
                    editor=st.dim,
                    base_tree=current,
                    candidate_tree=st.tree,
                    source_fingerprint=execution_identity.task_start_state_id,
                    cited_pointers=tuple(sorted(set(re.findall(r"ev:[A-Za-z0-9_.:\-]+", st.notes)))),
                )
                outcome.interventions.extend(ints)
                outcome.task_facts.extend(facts)
            rolled = _roll_many(substrate, [(st.label, st.tree) for st in stages], width=rollout_workers, round_index=t, **roll_kw)
            for lbl, rv in rolled.items():
                outcome.rollouts[lbl] = rv
                outcome.rollout_labels.append(lbl)
            round_pool = list(history) + [(st.label, st.tree, outcome.rollouts.get(st.label)) for st in stages]

            # B1 analysis #2: post-probe, on base runs + this round's candidates, before composition.
            post_tag = f"post_probe_r{t}"
            post = _analyze(
                outcome,
                hooks,
                post_tag,
                None,
                list(base_list) + [h[2] for h in round_pool if h[2] is not None],
                interventions=[i for i in outcome.interventions if i.round_index == t],
            )
            if post_tag in post:
                outcome.last_post_probe_report = post[post_tag]
            comp_lessons = _lessons(outcome, hooks, "compose", t)
            ck = f"c{t}"
            _guard(hooks, "stage", ck)
            comp = _run_stage(
                label=ck,
                dim="COMPOSE",
                job=P.compose_job(mode=P.MODE_ADAPTED, t=t, base_runs=base_runs, has_lessons=comp_lessons is not None, profile=profile),
                fallback=current,
                proposer=proposer,
                ctx_root=work_dir / "context",
                task_id=task_id,
                round_index=t,
                build_kwargs={
                    **common,
                    "pool": round_pool,
                    "decisions": {s.label: s.notes or s.error for s in outcome.stages},
                    "analysis": {**analysis_md, **{tag: render(rep) for tag, rep in post.items()}},
                    "lessons_md": comp_lessons,
                    "views": _views(outcome, hooks, "compose", t),
                },
                allow_subagents=allow_subagents,
                prompts_sent=outcome.prompts_sent,
                surface=surface,
                post_context=hooks.post_context,
            )
            outcome.stages.append(comp)
            outcome.stage_labels.append(ck)
            outcome.trees[ck] = comp.tree
            ints, facts = HT.extract_interventions_and_facts(
                task_id=task_id,
                round_index=t,
                editor="COMPOSE",
                base_tree=current,
                candidate_tree=comp.tree,
                source_fingerprint=execution_identity.task_start_state_id,
                cited_pointers=tuple(sorted(set(re.findall(r"ev:[A-Za-z0-9_.:\-]+", comp.notes)))),
            )
            outcome.interventions.extend(ints)
            outcome.task_facts.extend(facts)
            outcome.rollouts[ck] = _roll(substrate, label=ck, tree=comp.tree, round_index=t, **roll_kw)
            outcome.rollout_labels.append(ck)
            outcome.finals.append(ck)
            checkpoint_pool[ck] = outcome.rollouts[ck]
            outcome.rounds = t
            _manifest(outcome, execution_identity, t, [st.label for st in stages] + [ck], tuple(purchased_signals))

            sel_t = _select(
                outcome, hooks, f"r{t}", checkpoint_pool, task_brief, source_dir, proposer, work_dir, "mixed", profile=profile
            )
            _checkpoint(outcome, t, f"r={t}", sel_t, tuple(purchased_signals))
            history = round_pool + [(ck, comp.tree, outcome.rollouts[ck])]
            current = comp.tree

        outcome.assert_adapted_accounting()
        outcome.selection = outcome.nested_checkpoints[-1].selection
    except SpendCapReached as exc:
        outcome.errors.append(f"spend_cap: {exc}")
        exc.partial_outcome = outcome  # type: ignore[attr-defined]  # the caller stages what was completed
        raise
    finally:
        if held_env is not None and ledger is not None:
            ledger.release(held_env.reservation_id)
        if store is not None:
            store.end_task(task_id)
        outcome.reconcile_ledger(ledger)
        _write_summary(work_dir, outcome, ledger=ledger, store=store)

    final_sel = outcome.selections.get(f"r{outcome.rounds}") or outcome.selections.get("r0")
    if reflect and final_sel is not None and final_sel.ok:
        _reflect_and_store(
            outcome,
            hooks,
            final_sel,
            base_tree=base_tree,
            task_brief=task_brief,
            source_dir=source_dir,
            proposer=proposer,
            work_dir=work_dir,
            library=library,
            render=render, profile=profile
        )
        outcome.reconcile_ledger(ledger)
        _write_summary(work_dir, outcome, ledger=ledger, store=store)
    return outcome


# ── helpers ───────────────────────────────────────────────────────────────────────────────────


def _guard(hooks: RecursionHooks, kind: str, label: str) -> None:
    if hooks.before_unit is not None:
        hooks.before_unit(kind, label)


def _base_runs(
    substrate: OpencodeV2Substrate,
    outcome: RecursionOutcome,
    n: int,
    base_tree: HT.Tree,
    provided: Sequence[RunView],
    roll_kw: Mapping[str, Any],
) -> list[RunView]:
    """Use already-rolled stock runs as base1..bn when supplied (same harness, same start), else roll."""
    out: list[RunView] = []
    for i in range(1, n + 1):
        lbl = f"base{i}"
        if i <= len(provided):
            rv = RunView(**{**provided[i - 1].__dict__, "label": lbl})
            outcome.provided_base_labels.append(lbl)
        else:
            rv = _roll(substrate, label=lbl, tree=base_tree, round_index=0, **roll_kw)
        outcome.rollouts[lbl] = rv
        outcome.rollout_labels.append(lbl)
        out.append(rv)
    return out


def _analyze(
    outcome: RecursionOutcome,
    hooks: RecursionHooks,
    tag: str,
    boundary: int | None,
    runs: Sequence[RunView],
    *,
    interventions: Sequence[InterventionRecord] = (),
) -> dict[str, ContrastReport]:
    if hooks.analyze is None:
        return {}
    try:
        _guard(hooks, "analysis", tag)
        report = hooks.analyze(tag, list(runs), list(interventions))
    except SpendCapReached:
        raise
    except Exception as exc:
        outcome.errors.append(f"analysis {tag}: {type(exc).__name__}: {exc}"[:400])
        return {}
    if report is None:
        return {}
    outcome.contrast_reports.append(report)
    outcome.reports_by_tag[tag] = report
    if boundary is not None:
        outcome.reports_by_boundary[boundary] = report
    return {tag: report}


def _lessons(outcome: RecursionOutcome, hooks: RecursionHooks, stage: str, t: int) -> str | None:
    if hooks.lessons is None:
        return None
    try:
        md = hooks.lessons(stage, t)
    except Exception as exc:
        outcome.errors.append(f"lessons {stage}{t}: {type(exc).__name__}: {exc}"[:400])
        return None
    if md is not None:
        outcome.retrieved_lessons[f"{stage}{t}"] = md
    return md


def _select(
    outcome: RecursionOutcome,
    hooks: RecursionHooks,
    tag: str,
    pool: Mapping[str, RunView],
    task_brief: str,
    source_dir: Path | None,
    proposer: ImproverProposer,
    work_dir: Path,
    pool_kind: str,
    profile: Any = None,
) -> S.Selection:
    """Adapted selection: Fitness v2 (when hooked) narrows or decides, the Sol selector breaks ties.

    Order (B-1): mandatory gates → probe dominance → conservative ranking → selector among the
    remaining (tie) labels. A fitness-decided label or the all-ineligible incumbent fallback is
    delivered as a single-candidate pool (no selector session); the decision is recorded.
    """
    _guard(hooks, "selector", tag)
    restrict_to: list[str] | None = None
    fitness_md: Mapping[str, str] | None = None
    fsel = None
    if hooks.fitness is not None:
        try:
            bundle = hooks.fitness(tag, pool, outcome)
        except SpendCapReached:
            raise
        except Exception as exc:
            bundle = None
            outcome.errors.append(f"fitness {tag}: {type(exc).__name__}: {exc}"[:400])
        if bundle is not None and bundle.reports:
            from .fitness import select_with_fitness, selector_inputs

            incumbents = [lbl for lbl in pool if lbl.startswith("base")]
            fsel = select_with_fitness(
                dict(bundle.reports),
                fitness_version=bundle.fitness_version,
                incumbent_labels=incumbents,
                valid_readings=bundle.valid_readings,
            )
            outcome.fitness_decisions[tag] = fsel.to_dict()
            if fsel.chosen_label is not None:
                restrict_to = [fsel.chosen_label]
            else:
                inputs = selector_inputs(fsel, bundle.reports, descriptions=bundle.descriptions)
                restrict_to = list(inputs["restrict_to"]) or None
                fitness_md = inputs["fitness_md"]
    sel = S.run_selection(
        task_id=outcome.task_id,
        mode=P.MODE_ADAPTED,
        tag=tag,
        k=len(pool),
        candidates=dict(pool),
        task_prompt=task_brief,
        source_dir=source_dir,
        proposer=proposer,
        work_dir=work_dir,
        pool_kind=pool_kind,
        t0_evidence=True,
        restrict_to=restrict_to,
        fitness_md=fitness_md, profile=profile
    )
    if fsel is not None and fsel.chosen_label is not None and sel.ok and sel.chosen_label == fsel.chosen_label:
        how = "all candidates failed a mandatory gate (incumbent fallback)" if fsel.all_ineligible else "fitness decided"
        sel.why = f"{how}: {'; '.join(fsel.notes)}"[:2000]
    outcome.selections[tag] = sel
    if not sel.ok:
        outcome.errors.append(f"selection {tag}: {sel.error}")
    return sel


def _checkpoint(
    outcome: RecursionOutcome, r: int, arm: str, sel: S.Selection, purchased: tuple[str, ...]
) -> None:
    outcome.nested_checkpoints.append(
        NestedCheckpoint(
            stopping_round=r,
            arm_name=arm,
            selection=sel.to_record(),
            cumulative_rollouts=len(outcome.rollout_labels),
            cumulative_stages=len(outcome.stage_labels),
            purchased_signals=purchased,
        )
    )


def _manifest(
    outcome: RecursionOutcome,
    ident: ExecutionIdentity,
    t: int,
    labels: Sequence[str],
    purchased: tuple[str, ...],
) -> None:
    starts, scaffs = _measured_round_maps(outcome.rollouts, labels)
    outcome.round_manifests.append(
        RoundManifest(
            task_id=outcome.task_id,
            round_index=t,
            execution_identity_hash=ident.full_hash(),
            start_state_sha256=ident.task_start_state_id,
            store_snapshot_id=ident.store_snapshot_id,
            assessment_protocol_version=ident.assessment_protocol_version,
            purchased_signals=purchased,
            run_labels=tuple(labels),
            measured_start_fingerprints=starts,
            measured_scaffolding_hashes=scaffs,
        )
    )


def _write_summary(
    work_dir: Path,
    outcome: RecursionOutcome,
    *,
    ledger: BudgetLedger | None = None,
    store: KnowledgeStore | None = None,
) -> None:
    try:
        Path(work_dir).mkdir(parents=True, exist_ok=True)
        (Path(work_dir) / "summary.json").write_text(
            json.dumps(outcome.summary(), indent=2, default=str) + "\n", encoding="utf-8"
        )
        from .verifiers import run_live_verifiers

        run_live_verifiers(
            run_label=f"{outcome.task_id}:{outcome.mode}",
            outcome=outcome,
            ledger=ledger,
            store=store,
            out_path=Path(work_dir) / "verifier_report.json",
        )
    except Exception as exc:
        outcome.errors.append(f"summary: {exc}")

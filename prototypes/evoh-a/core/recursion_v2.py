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
from .ledger import BudgetLedger, SpendCapReached
from .records import (
    ContrastReport,
    ExecutionIdentity,
    InterventionRecord,
    SelectionRecord,
    TaskFact,
)
from .store import KnowledgeStore
from .substrate_v2 import OpencodeV2Substrate, RunView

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


@dataclass
class RecursionHooks:
    """Seams through which the B components act on a live recursion (§5.5).

    - `analyze(stage_tag, runs, interventions)` → B1 `ContrastReport` (stage_tag is
      `pre_r<t>` before proposals or `post_probe_r<t>` before composition).
    - `render_report(report)` → markdown placed in `context/analysis/<tag>.md`.
    - `lessons(stage, t)` → B2 retrieval rendered as markdown for `context/lessons.md`, or None.
    - `allocate(next_round, outcome)` → B3 `AllocatorDecision`.
    - `before_unit(kind, label)` → spend guard; raise to stop before any new paid unit.
    - `on_rollout(rv)` → e.g. register pointers for the store.
    """

    analyze: Callable[[str, Sequence[RunView], Sequence[InterventionRecord]], ContrastReport | None] | None = None
    render_report: Callable[[ContrastReport], str] | None = None
    lessons: Callable[[str, int], str | None] | None = None
    allocate: Callable[[int, "RecursionOutcome"], AllocatorDecision] | None = None
    before_unit: Callable[[str, str], None] | None = None
    on_rollout: Callable[[RunView], None] | None = None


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
            "errors": self.errors,
        }


# ── Stages and rollouts ───────────────────────────────────────────────────────────────────────


def _accept_tree(new: HT.Tree, fallback: HT.Tree, *, allow_subagents: bool) -> tuple[bool, str]:
    """Repair then validate a proposed tree: (kept_base, "") if accepted, else the error."""
    HT.autotrigger(HT.OPENCODE_V2_SURFACE, new)
    changed = HT.diff_trees(fallback, new)
    kept = not (changed["added"] or changed["removed"] or changed["modified"])
    try:
        HT.validate_tree(HT.OPENCODE_V2_SURFACE, new, allow_subagents=allow_subagents)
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
) -> StageRecord:
    """Build evidence, propose an edit, and retry an invalid proposal once (Harness2 `_run_stage`)."""
    try:
        tree = C.build(ctx_root / label, **build_kwargs)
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
        new = HT.read_tree(HT.OPENCODE_V2_SURFACE, reply.harvested_dir, rejected=rejected)
        if not new:
            err = "`context/harness/` came back empty -- edit the files, do not delete them all"
            continue
        if rejected:
            err = (
                "these files are off the editable surface and were not applied: "
                + ", ".join(sorted(rejected)[:6])
                + ". Component names must be lowercase letters, digits, `_` or `-` "
                "(e.g. `skills/doc_review/SKILL.md`, `scripts/check_totals.py`)."
            )
            HT.write_tree(HT.OPENCODE_V2_SURFACE, new, tree.root / "harness")
            continue
        kept, err = _accept_tree(new, fallback, allow_subagents=allow_subagents)
        if err:
            HT.write_tree(HT.OPENCODE_V2_SURFACE, new, tree.root / "harness")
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
) -> RunView:
    """Materialise a harness and roll it once. A dead rollout is recorded, never raised.

    `run_prefix` keeps run ids unique when several arms of one task share a launcher or ledger.
    """
    run_id = f"{task_id}-{run_prefix}{label}"
    try:
        if hooks.before_unit is not None:
            hooks.before_unit("rollout", label)
        install = substrate.materialise(tree, label=label, allow_subagents=allow_subagents)
        rv = substrate.execute(task_id, install, [run_id], runs_root=runs_root, timeout=timeout)[0]
        rv = RunView(**{**rv.__dict__, "label": label})
    except SpendCapReached:
        raise
    except Exception as exc:
        rv = RunView(
            label=label,
            run_id=run_id,
            run_dir=runs_root / run_id,
            ok=False,
            delivered=False,
            harness_fingerprint=HT.tree_fingerprint(tree),
            error=f"{type(exc).__name__}: {exc}"[:600],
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
    rollout_timeout: int = 1500,
    propose_workers: int = 2,
    rollout_workers: int = 1,
    allow_subagents: bool = False,
) -> RecursionOutcome:
    """H2-code-faithful sequential recursion: b = R = k, finals-only label-free selection, 4k/3k."""
    if k < 1:
        raise ValueError(f"H2-code-faithful enforces k >= 1, got {k}")
    hooks = hooks or RecursionHooks()
    work_dir = Path(work_dir)
    runs_root = work_dir / "runs"
    outcome = RecursionOutcome(mode=P.MODE_CODE_FAITHFUL, task_id=task_id, base_runs=k, rounds=k)
    outcome.trees["__base__"] = dict(base_tree)
    roll_kw = dict(
        task_id=task_id, runs_root=runs_root, timeout=rollout_timeout, hooks=hooks, allow_subagents=allow_subagents
    )

    base_list = _base_runs(substrate, outcome, k, base_tree, base_rollouts, roll_kw)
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
                job=P.propose_job(dim, mode=P.MODE_CODE_FAITHFUL, k=k, index=t, round_t=(t if k > 1 else None)),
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
        rolled = _roll_many(substrate, [(st.label, st.tree) for st in stages], width=rollout_workers, **roll_kw)
        for lbl, rv in rolled.items():
            outcome.rollouts[lbl] = rv
            outcome.rollout_labels.append(lbl)
        round_pool = list(history) + [(st.label, st.tree, outcome.rollouts.get(st.label)) for st in stages]
        ck = f"c{t}"
        _guard(hooks, "stage", ck)
        comp = _run_stage(
            label=ck,
            dim="COMPOSE",
            job=P.compose_job(mode=P.MODE_CODE_FAITHFUL, t=t, k=k),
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
        outcome.rollouts[ck] = _roll(substrate, label=ck, tree=comp.tree, **roll_kw)
        outcome.rollout_labels.append(ck)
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
        t0_evidence=False,
    )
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
            decisions={s.label: s.notes or s.error for s in outcome.stages},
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
    _write_summary(work_dir, outcome)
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
    allow_subagents: bool = False,
    run_prefix: str = "",
) -> RecursionOutcome:
    """H2-adapted nested sequential recursion (b, R_max decoupled; T0-gated; incumbent-eligible).

    With `logged=True` every task runs to `R_max` so every stopping point is observed (§9.6); B3
    decisions are still computed and recorded at each boundary. With `logged=False` a B3 "stop"
    ends the recursion at that boundary.
    """
    if base_runs < 1 or max_rounds < 0:
        raise ValueError(f"invalid base_runs={base_runs} or max_rounds={max_rounds}")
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

    if ledger is not None:
        # P4 feasibility: the maximum allowed path must fit before any work starts (§5.5 step 1).
        env = ledger.reserve_task_path(
            task_id=task_id,
            max_rollouts=base_runs + 3 * max_rounds,
            max_stages=3 * max_rounds,
            max_selectors=max_rounds + 2,
        )
        ledger.release(env.reservation_id)

    if store is not None:
        store.begin_task(task_id)
    try:
        base_list = _base_runs(substrate, outcome, base_runs, base_tree, base_rollouts, roll_kw)
        for rv in base_list:
            outcome.trees[rv.label] = dict(base_tree)
        lib_dir = library.context_dir() if library is not None else None
        incumbents = {rv.label: rv for rv in base_list}

        # Stopping point 0 (`retry`): the selector over the base runs alone.
        sel0 = _select(outcome, hooks, "r0", incumbents, task_brief, source_dir, proposer, work_dir, "finals")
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
            )
            decisions = {s.label: s.notes or s.error for s in outcome.stages}
            specs = [
                dict(
                    label=f"{dim.lower()}{t}",
                    dim=dim,
                    job=P.propose_job(
                        dim, mode=P.MODE_ADAPTED, round_t=(t if t > 1 else None), has_lessons=lessons_md is not None
                    ),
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
            rolled = _roll_many(substrate, [(st.label, st.tree) for st in stages], width=rollout_workers, **roll_kw)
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
                job=P.compose_job(mode=P.MODE_ADAPTED, t=t, has_lessons=comp_lessons is not None),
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
                },
                allow_subagents=allow_subagents,
                prompts_sent=outcome.prompts_sent,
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
            outcome.rollouts[ck] = _roll(substrate, label=ck, tree=comp.tree, **roll_kw)
            outcome.rollout_labels.append(ck)
            outcome.finals.append(ck)
            checkpoint_pool[ck] = outcome.rollouts[ck]
            outcome.rounds = t
            _manifest(outcome, execution_identity, t, [st.label for st in stages] + [ck], tuple(purchased_signals))

            sel_t = _select(
                outcome, hooks, f"r{t}", checkpoint_pool, task_brief, source_dir, proposer, work_dir, "mixed"
            )
            _checkpoint(outcome, t, f"r={t}", sel_t, tuple(purchased_signals))
            history = round_pool + [(ck, comp.tree, outcome.rollouts[ck])]
            current = comp.tree

        outcome.assert_adapted_accounting()
        outcome.selection = outcome.nested_checkpoints[-1].selection
    finally:
        if store is not None:
            store.end_task(task_id)

    final_sel = outcome.selections.get(f"r{outcome.rounds}") or outcome.selections.get("r0")
    if reflect and final_sel is not None and final_sel.ok:
        _guard(hooks, "reflector", "experience")
        reflect_analysis = {
            tag: render(rep) for tag, rep in outcome.reports_by_tag.items() if tag.startswith("post_probe")
        }
        exp = S.reflect_adoption(
            task_id=task_id,
            mode=P.MODE_ADAPTED,
            sel=final_sel,
            candidates={lbl: rv for lbl, rv in outcome.rollouts.items()},
            trees=outcome.trees,
            base_tree=base_tree,
            task_prompt=task_brief,
            source_dir=source_dir,
            proposer=proposer,
            work_dir=work_dir,
            decisions={s.label: s.notes or s.error for s in outcome.stages},
            analysis=reflect_analysis,
            lessons_md=_lessons(outcome, hooks, "reflect", outcome.rounds),
        )
        outcome.experience = exp
        if library is not None and L.has_experience(exp):
            outcome.library_entry_written = library.add(
                task_id,
                outcome.trees.get(final_sel.chosen_label, base_tree),
                why=final_sel.why,
                label=final_sel.chosen_label,
                run_id=final_sel.chosen_run_id,
                experience=exp,
            )
    _write_summary(work_dir, outcome)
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
        else:
            rv = _roll(substrate, label=lbl, tree=base_tree, **roll_kw)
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
) -> S.Selection:
    _guard(hooks, "selector", tag)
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
    )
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


def _write_summary(work_dir: Path, outcome: RecursionOutcome) -> None:
    try:
        (Path(work_dir) / "summary.json").write_text(
            json.dumps(outcome.summary(), indent=2, default=str) + "\n", encoding="utf-8"
        )
    except Exception as exc:
        outcome.errors.append(f"summary: {exc}")

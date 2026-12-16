"""Bounded live single-task pilot: every Prototype A component on one real Java task (§17, Stage 0A/2).

Phases (each guarded by a dollar spend cap measured from Copilot-charged session costs):

1. Calibration: stock H0 runs of each task with each executor variant (§7.4), with hidden-test
   outcomes (D class, DEV split) and per-run latency/steps/cost.
2. H2-adapted on the chosen task with the chosen executor variant (b base runs reused from
   calibration where possible, `R_max` rounds, logged mode), with:
   - B1: evidence bundles assembled from the launcher's real T0 signals and projected traces,
     analysed by the adaptive RLM (harness-cg runtime; root and sub-calls through the gateway);
   - B2: as-of retrieval into `context/lessons.md`, the Harness2 reflection turned into a lesson
     candidate whose pointers are registered from real run evidence, model-backed consolidation
     and admission, then a post-task retrieval check;
   - B3: heuristic stopping decisions recorded at every boundary, and a nested task log with
     hidden-outcome labels after the task.
3. Optional H2-code-faithful (k=1) on the same task when budget remains.

Everything lands under `pilot_root` (default `work/evoh-a-pilot/<stamp>/`): per-run artifacts,
improver audit trails, replay rules for every session, the store, and `report.json`/`report.md`.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import h2_library as L
from . import harness_tree as HT
from . import recursion_v2 as R
from .artifacts import capture_logical_path, iter_capture_files, read_artifact_text
from .b1_analyzer import AdaptiveRLMAnalyzer, DeterministicDiffAnalyzer, build_evidence_bundle_from_runs
from .b2_library import LessonCandidate, LibraryConsolidator, make_gateway_consolidator_fn, record_retrieval_exposures
from .b3_allocator import (
    FixedBudgetPolicy,
    HeuristicStoppingPolicy,
    NestedTaskLog,
    OraclePolicy,
    compute_allocation_reward,
    make_recursion_allocator_hook,
)
from .calibration import CalibrationRun, select_controlled_executor
from .config import ModelRef, load_config
from .gateway import DEFAULT_OPENCODE_BIN, DEFAULT_PLUGIN_DIR, OpenCodeGatewayService, opencode_version
from .improver_adapter import GatewayProposer
from .launcher import JavaOpencodeLauncher
from .ledger import (
    SIDECAR_ENVELOPE_ROLE,
    TASK_ENVELOPE_ROLE,
    UNKNOWN_COST_ALLOWANCE_USD,
    BudgetLedger,
    ObservableUnits,
    SpendCapReached,
)
from .lid_telemetry import analyze_input_composition
from .p_assign import resolve_task_splits
from .records import (
    EvidenceChannels,
    EvidenceClass,
    ExecutionIdentity,
    SourcePointer,
    SplitKind,
    sha256_text,
)
from .rlm_runtime import GatewaySubCallBridge
from .store import KnowledgeStore
from .substrate_v2 import OpencodeV2Substrate, RunView
from .tasks import PreparedJavaTask, discover_java_toolchain

ROOT_SYSTEM_PROMPT = (
    "You are the root orchestrator of the EvoH B1 evidence analyzer. You write short Python "
    "programs for a persistent REPL that hold the evidence in variables, delegate bounded slices "
    "to a sub-model with llm_query, and assemble a structured contrast report. Reply with exactly "
    "one ```repl``` code block per turn."
)


# The first live pilot's post-probe root turn hit a 180 s per-call timeout on turn 4 of 4. Six turns then cost about
# $0.28 per analysis, every analysis using all six (Step 7, 2026-12-11); with the last-turn assembly instruction,
# five meet the $0.25 target (operator decision, 2026-12-11).
B1_ROOT_TURNS = 5
B1_ROOT_TIMEOUT_S = 480.0
# Output limit per call, reasoning tokens included. At 4096 the root's reply was cut off mid-program in 24 of 29 live
# evoh-b analyses and only 5 set an answer (operator decision, 2026-12-11): the root gets 16384; sub-calls keep 4096.
B1_ROOT_MAX_OUTPUT_TOKENS = 16_384
B1_SUB_MAX_OUTPUT_TOKENS = 4096


def make_b1_bridge(
    *,
    ledger: BudgetLedger,
    roles: Mapping[str, ModelRef],
    role: str,
    task_id: str,
    client: Any,
    max_calls: int,
    replayed: bool,
    system: str | None = None,
    timeout_s: float = 180.0,
    max_output_tokens: int = B1_SUB_MAX_OUTPUT_TOKENS,
) -> GatewaySubCallBridge:
    kw: dict[str, Any] = dict(
        ledger=ledger,
        model=roles[role],
        role=role,
        task_id=task_id,
        max_sub_calls=max_calls,
        gateway_client=client,
        per_call_timeout_s=timeout_s,
        max_output_tokens_per_call=max_output_tokens,
        replayed=replayed,
    )
    if system is not None:
        kw["system_prompt"] = system
    return GatewaySubCallBridge(**kw)


# B-2: the B1 root contract states a budget of 32 batched sub-calls.
B1_SUB_CALLS = 32


def make_adaptive_analyzer(
    *,
    ledger: BudgetLedger,
    roles: Mapping[str, ModelRef],
    task_id: str,
    client: Any,
    replayed: bool,
    log_dir: Path | None,
) -> AdaptiveRLMAnalyzer:
    """The live B1 configuration: Sol root over the harness-cg REPL, Luna sub-calls (§9.3)."""
    common = dict(ledger=ledger, roles=roles, task_id=task_id, client=client, replayed=replayed)
    return AdaptiveRLMAnalyzer(
        runtime_backend="harness-cg",
        sub_bridge=make_b1_bridge(role="rlm_sub", max_calls=B1_SUB_CALLS, **common),
        root_model=roles["rlm_root"],
        root_bridge=make_b1_bridge(
            role="rlm_root", max_calls=B1_ROOT_TURNS, system=ROOT_SYSTEM_PROMPT, timeout_s=B1_ROOT_TIMEOUT_S,
            max_output_tokens=B1_ROOT_MAX_OUTPUT_TOKENS, **common
        ),
        exec_timeout_s=420.0,
        max_root_turns=B1_ROOT_TURNS,
        max_sub_calls_per_analysis=B1_SUB_CALLS,
        log_dir=log_dir,
    )


class SpendGuard:
    """Stop before any new paid unit once observed spend plus a safety margin reaches the cap.

    Every live (not replayed) call that was dispatched and whose cost was never observed is charged
    `unknown_allowance_usd`, whatever its state (in flight, settled, failed, or `unknown` after a dead
    process), since the provider may have billed it. Task envelopes are not calls and cost nothing.
    A sidecar sub-call envelope counts its dollar cap while open (and when recovered as `unknown`);
    once settled it counts its known dollars plus the allowance for each sub-call of unknown cost.
    A call with a streaming log (`progress_log`: an episode's `stdout.jsonl`) is charged at least the cost that
    log already reported: a crash had left two Opus sessions at $0.52 and $0.60 against the $0.25 allowance
    (2026-12-10).
    """

    def __init__(self, ledger: BudgetLedger, *, cap_usd: float, margin_usd: float,
                 unknown_allowance_usd: float = UNKNOWN_COST_ALLOWANCE_USD) -> None:
        self.ledger = ledger
        self.cap_usd = cap_usd
        self.margin_usd = margin_usd
        self.unknown_allowance_usd = unknown_allowance_usd
        self.events: list[dict[str, Any]] = []
        self._log_costs: dict[str, tuple[tuple[int, int], float]] = {}

    def _unobserved(self, r: Mapping[str, Any]) -> float:
        """What a call without an observed cost counts: the allowance, or more if its log reported more."""
        path = r.get("progress_log")
        if not path:
            return self.unknown_allowance_usd
        try:
            st = os.stat(path)
        except OSError:
            return self.unknown_allowance_usd
        key = (st.st_size, st.st_mtime_ns)
        hit = self._log_costs.get(path)
        if hit is None or hit[0] != key:
            from .gateway import episode_reported_cost

            hit = (key, episode_reported_cost(Path(path)))
            self._log_costs[path] = hit
        return max(self.unknown_allowance_usd, hit[1])

    def charge(self, r: Mapping[str, Any]) -> float:
        """Dollars one ledger record counts against the cap."""
        state, role, cost = r.get("state"), r.get("role"), r.get("copilot_cost_usd")
        if r.get("replayed") or role == TASK_ENVELOPE_ROLE or state in ("reserved", "released"):
            if role == SIDECAR_ENVELOPE_ROLE and state == "reserved" and not r.get("replayed"):
                return float(r.get("cap_usd") or 0.0)  # handed to (or about to be handed to) a sidecar
            return 0.0
        if role == SIDECAR_ENVELOPE_ROLE:
            if state in ("dispatched", "unknown"):  # open, or its settlement was lost: the whole cap
                return float(r.get("cap_usd") if r.get("cap_usd") is not None else self.unknown_allowance_usd)
            known = float(cost) if cost is not None else 0.0
            return known + int(r.get("unknown_cost_calls") or 0) * self.unknown_allowance_usd
        if cost is not None:
            return float(cost) + int(r.get("unknown_cost_calls") or 0) * self.unknown_allowance_usd
        return self._unobserved(r)  # dispatched, settled, failed or unknown with no observed cost

    def spent(self) -> float:
        return round(sum(self.charge(r) for r in self.ledger.records()), 6)

    def __call__(self, kind: str, label: str) -> None:
        spent = self.spent()
        self.events.append({"kind": kind, "label": label, "spent_usd": spent, "at": time.time()})
        if spent + self.margin_usd > self.cap_usd:
            raise SpendCapReached(
                f"spend guard: ${spent:.4f} spent + ${self.margin_usd:.2f} margin exceeds cap "
                f"${self.cap_usd:.2f} (before {kind} {label})"
            )


@dataclass
class PilotConfig:
    pilot_root: Path
    task_bundles: Sequence[Path]
    h2_task_index: int = 0
    variants: Sequence[str] = ("medium", "xhigh")
    calibration_runs: int = 1
    base_runs: int = 2
    max_rounds: int = 1
    cap_usd: float = 25.0
    margin_usd: float = 3.0
    rollout_timeout_s: int = 1500
    step_cap: int = 128
    run_code_faithful: bool = True
    code_faithful_min_remaining_usd: float = 8.0
    presentation: str = "hard"
    repo_config: Path | None = None
    seed_copilot: bool = True
    plugin_mode: str = "record"
    calibrate_only: bool = False
    dry_run: bool = False
    manifest_path: Path | None = None
    manifest_addenda: tuple[Path, ...] = ()


DRY_RUN_MODEL = ModelRef(provider_id="evoh-replay", model_id="mock-model")
DRY_RUN_PROVIDER = {
    "evoh-replay": {
        "name": "Offline Replay",
        "package": "@opencode/ai/providers/openai-compatible",
        "settings": {"baseURL": "http://127.0.0.1:1/v1", "apiKey": "dummy-offline"},
        "models": {"mock-model": {"modelID": "mock-model", "name": "Mock Offline"}},
    }
}


def _dry_run_rules(client: Any, *_: Any) -> None:
    """Answer every request of a dry-run service with a plain text reply (no provider egress)."""
    from .gateway import make_openai_sse_replay_body

    client.register_replay(
        rule_id=f"dry-{time.monotonic_ns()}",
        status=200,
        headers={"content-type": "text/event-stream; charset=utf-8"},
        body=make_openai_sse_replay_body("Dry run: no change made.", model="mock-model"),
        uses=400,
    )


@dataclass
class PilotState:
    cfg: PilotConfig
    ledger: BudgetLedger
    guard: SpendGuard
    roles: Mapping[str, ModelRef]
    store: KnowledgeStore
    report: dict[str, Any] = field(default_factory=dict)
    task_splits: Mapping[str, Any] = field(default_factory=dict)


def _model_with_variant(base: ModelRef, variant: str) -> ModelRef:
    if base.provider_id == DRY_RUN_MODEL.provider_id:
        return base
    return ModelRef(provider_id=base.provider_id, model_id=base.model_id, variant=variant)


def _execution_identity(task: PreparedJavaTask, executor: ModelRef, step_cap: int, timeout: int, snap: str) -> ExecutionIdentity:
    return ExecutionIdentity(
        opencode_version=opencode_version(DEFAULT_OPENCODE_BIN),
        opencode_binary_sha256=sha256_text(str(DEFAULT_OPENCODE_BIN.stat().st_size)),
        plugin_pins={"evoh": str(DEFAULT_PLUGIN_DIR)},
        role_map={"executor": executor.canonical},
        scaffolding_sha256="measured-per-run",
        compaction_background=False,
        step_cap=step_cap,
        wall_timeout_s=timeout,
        store_snapshot_id=snap,
        assessment_protocol_version="see-assessment.json",
        env_hashes={"jdk": "21"},
        task_start_state_id=task.start_source_fingerprint,
    )


def _brief(task: PreparedJavaTask, presentation: str) -> str:
    path = task.brief_hard_path if presentation == "hard" else task.brief_easy_path
    return Path(path).read_text(encoding="utf-8")


def _make_launcher(st: PilotState, task: PreparedJavaTask, model: ModelRef, presentation: str) -> JavaOpencodeLauncher:
    extra: dict[str, Any] = {}
    if st.cfg.dry_run:
        extra = dict(custom_providers=DRY_RUN_PROVIDER, replay_setup_fn=_dry_run_rules, replayed=True)
    info = st.task_splits.get(task.task_id)
    split = info.split if info is not None else SplitKind.DEV
    return JavaOpencodeLauncher(
        task=task,
        task_brief=_brief(task, presentation),
        model=DRY_RUN_MODEL if st.cfg.dry_run else model,
        ledger=st.ledger,
        toolchain=discover_java_toolchain(),
        plugin_mode=st.cfg.plugin_mode,
        seed_copilot=st.cfg.seed_copilot,
        split=split,
        evaluate_hidden=True,
        step_cap=st.cfg.step_cap,
        wall_timeout_s=st.cfg.rollout_timeout_s,
        workspace_root=st.cfg.pilot_root / "ws",
        baseline_cache_dir=st.cfg.pilot_root / "t0_baseline",
        # Hidden-evaluation logs stay with the study, never inside a (possibly recorded) task bundle.
        hidden_log_dir=st.cfg.pilot_root / "hidden_eval_logs" / task.task_id,
        **extra,
    )


def _hidden_passed(launcher: JavaOpencodeLauncher, run_id: str) -> bool | None:
    sig = launcher.hidden_signals_by_run.get(run_id)
    if sig is None:
        return None
    if sig.status.value == "passed":
        return True
    if sig.status.value == "failed":
        return False
    return None


def hidden_details(launcher: JavaOpencodeLauncher, run_id: str) -> dict[str, Any]:
    """Test-granular hidden outcome of a run (f2p pass fraction and behavior classes), without per-test ids."""
    sig = launcher.hidden_signals_by_run.get(run_id)
    if sig is None or not sig.findings:
        return {}
    d = dict(sig.findings[0])
    d.pop("per_test", None)
    total = int(d.get("f2p_total") or 0)
    d["f2p_fraction"] = round(int(d.get("f2p_passed") or 0) / total, 4) if total else None
    d["behavior_fraction"] = round(int(d.get("behavior_ok") or 0) / total, 4) if total else None
    d["p2p_regressions"] = len(d.get("p2p_regressions") or ())
    return d


def _capture_files(run_dir: Path) -> list[Path]:
    """Plugin capture logs for a run (plain or archived), including a symlinked `gateway_state`."""
    return iter_capture_files(Path(run_dir))


def _captured_request_settings(run_dir: Path) -> dict[str, Any]:
    """What the provider actually received: model, reasoning effort and API shape of the first request."""
    for cap_file in _capture_files(run_dir):
        for line in read_artifact_text(capture_logical_path(cap_file)).splitlines():
            try:
                c = json.loads(line)
            except json.JSONDecodeError:
                continue
            if c.get("kind") != "http.request":
                continue
            try:
                body = json.loads(c.get("bodyText") or "{}")
            except json.JSONDecodeError:
                body = {}
            effort = body.get("reasoning_effort")
            if effort is None and isinstance(body.get("reasoning"), dict):
                effort = body["reasoning"].get("effort")
            if effort is None and isinstance(body.get("thinking"), dict):
                effort = body["thinking"].get("budget_tokens")
            if effort is None and isinstance(body.get("output_config"), dict):
                effort = body["output_config"].get("effort")
            return {
                "url": c.get("url"),
                "model": body.get("model"),
                "reasoning_effort": effort,
                "model_variant": c.get("modelVariant"),
                "body_truncated": c.get("bodyTruncated"),
            }
    return {}


def _run_row(rv: RunView, launcher: JavaOpencodeLauncher, *, variant: str, task_id: str) -> dict[str, Any]:
    return {
        "task_id": task_id,
        "variant": variant,
        "label": rv.label,
        "run_id": rv.run_id,
        "ok": rv.ok,
        "delivered": rv.delivered,
        "steps": rv.steps,
        "wall_seconds": rv.wall_seconds,
        "cost_usd": rv.cost_usd,
        "input_tokens": rv.input_tokens,
        "output_tokens": rv.output_tokens,
        "t0_mandatory_passed": rv.t0_mandatory_passed,
        "t0_regressions": list(rv.t0_regressions),
        "candidate_tests": rv.candidate_tests_status,
        "changed_files": list(rv.changed_files),
        "hidden_passed": _hidden_passed(launcher, rv.run_id),
        "hidden": hidden_details(launcher, rv.run_id),
        "scaffolding_sha256": rv.scaffolding_sha256,
        "provider_request": _captured_request_settings(rv.run_dir),
        "error": rv.error,
        "replay_rules": str(rv.replay_rules_path) if rv.replay_rules_path else None,
    }


# ── Phase 1: calibration ──────────────────────────────────────────────────────────────────────


def run_calibration(st: PilotState, tasks: Sequence[PreparedJavaTask]) -> tuple[dict[str, Any], dict[str, list[RunView]]]:
    executor = st.roles["executor"]
    rows: list[dict[str, Any]] = []
    calib: list[CalibrationRun] = []
    kept: dict[str, list[RunView]] = {}
    stopped = ""
    for task in tasks:
        for variant in st.cfg.variants:
            model = _model_with_variant(executor, variant)
            launcher = _make_launcher(st, task, model, st.cfg.presentation)
            sub = OpencodeV2Substrate(launcher=launcher, staging_root=st.cfg.pilot_root / "staging")
            for i in range(1, st.cfg.calibration_runs + 1):
                label = f"cal-{variant}-{i}"
                try:
                    st.guard("calibration", f"{task.task_id}:{label}")
                except SpendCapReached as exc:
                    stopped = str(exc)
                    break
                rv = R._roll(
                    sub,
                    task_id=task.task_id,
                    label=label,
                    tree={},
                    runs_root=st.cfg.pilot_root / "calibration" / task.task_id,
                    timeout=st.cfg.rollout_timeout_s,
                    hooks=R.RecursionHooks(),
                    allow_subagents=False,
                )
                row = _run_row(rv, launcher, variant=variant, task_id=task.task_id)
                rows.append(row)
                kept.setdefault(f"{task.task_id}|{variant}", []).append(rv)
                st.report.setdefault("_launchers", {})[rv.run_id] = launcher
                passed = bool(row["hidden_passed"]) and rv.t0_mandatory_passed is True
                calib.append(
                    CalibrationRun(
                        task_id=task.task_id,
                        executor_variant=variant,
                        passed=passed,
                        wall_seconds=rv.wall_seconds,
                        steps=rv.steps,
                    )
                )
            if stopped:
                break
        if stopped:
            break
    selection = None
    if calib:
        try:
            selection = select_controlled_executor(calib, max_mean_wall_s=float(st.cfg.rollout_timeout_s)).to_dict()
        except ValueError as exc:
            selection = {"error": str(exc)}
    return {"runs": rows, "selection": selection, "stopped": stopped}, kept


# ── B-component wiring ────────────────────────────────────────────────────────────────────────


@dataclass
class BWiring:
    """Live B1/B2/B3 hooks for one task, plus what they recorded."""

    st: PilotState
    task: PreparedJavaTask
    launcher: JavaOpencodeLauncher
    role_client: Any
    scope: str
    group_id: str
    as_of: float
    block_id: str = "dev-block"
    snapshot: Any = None
    b1_log_dir: Path | None = None
    ledger_task_id: str | None = None
    shared_reports: dict[str, Any] | None = None
    pending_exposures: list[Any] = field(default_factory=list)
    log: dict[str, Any] = field(default_factory=lambda: {"analysis": [], "retrieval": [], "allocator": []})

    def flush_exposures(self) -> list[str]:
        created: list[str] = []
        for res in self.pending_exposures:
            created += record_retrieval_exposures(self.st.store, res, record_time=time.time())
        self.pending_exposures.clear()
        return created

    def analyze(self, tag: str, runs: Sequence[RunView], interventions: Sequence[Any]) -> Any:
        if self.shared_reports is not None and tag in self.shared_reports:
            # Same inputs as another arm (e.g. pre-propose analysis of shared base runs): reuse it so
            # arms differ only in what they are meant to compare.
            report = self.shared_reports[tag]
            self.log["analysis"].append({"tag": tag, "shared": True, "status": report.status, "rows": len(report.edit_rows)})
            return report
        bundle = build_evidence_bundle_from_runs(
            task_id=self.task.task_id,
            runs=runs,
            signals_by_run={rid: tuple(s) for rid, s in self.launcher.signals_by_run.items()},
            traces_by_run=dict(self.launcher.traces_by_run),
            interventions=interventions,
            stage_tag=tag,
        )
        t0 = time.monotonic()
        try:
            analyzer = make_adaptive_analyzer(
                ledger=self.st.ledger,
                roles=self.st.roles,
                task_id=self.ledger_task_id or self.task.task_id,
                client=self.role_client,
                replayed=self.st.cfg.dry_run,
                log_dir=(self.b1_log_dir / tag) if self.b1_log_dir is not None else None,
            )
            report = analyzer.analyze(bundle)
            arm = analyzer.arm_name
        except SpendCapReached:
            raise
        except Exception as exc:
            report = DeterministicDiffAnalyzer().analyze(bundle)
            arm = f"deterministic-diff (adaptive failed: {type(exc).__name__}: {str(exc)[:200]})"
        self.log["analysis"].append(
            {
                "tag": tag,
                "arm": arm,
                "status": report.status,
                "rows": len(report.edit_rows),
                "actionable": len(report.actionable_rows()),
                "call_counts": dict(report.call_counts),
                "extraction_failures": list(report.extraction_failures)[:10],
                "pointer_validation": dict(report.pointer_validation),
                "wall_s": round(time.monotonic() - t0, 2),
            }
        )
        return report

    def lessons(self, stage: str, t: int) -> str | None:
        res = self.st.store.retrieve(
            f"{self.task.repository} repository change {stage} {_brief(self.task, self.st.cfg.presentation)[:600]}",
            scope=self.scope,
            as_of_time=self.as_of,
            snapshot=self.snapshot,
            top_k=5,
        )
        self.log["retrieval"].append(
            {"stage": stage, "t": t, "no_match": res.no_match, "selected": list(res.selected_ids)}
        )
        if res.no_match or not res.selected_ids:
            return None
        # Exposure is a store write; P7 forbids it during the task, so it is recorded afterwards.
        self.pending_exposures.append(res)
        lines = ["# Lessons retrieved from earlier tasks", ""]
        for lid in res.selected_ids:
            les = self.st.store.get_lesson(lid)
            if les is None:
                continue
            lines += [f"## `{lid}`", f"- cue: {les.cue}", f"- lesson: {les.procedure}", ""]
        return "\n".join(lines)

    def allocator(self) -> Any:
        policy = HeuristicStoppingPolicy(max_rounds=self.st.cfg.max_rounds)
        holder: dict[str, Any] = {}

        def _allocate(next_round: int, outcome: R.RecursionOutcome) -> R.AllocatorDecision:
            feat_sink: list[dict[str, Any]] = []
            hook = make_recursion_allocator_hook(
                policy,
                report_provider=lambda r: outcome.reports_by_boundary.get(r),
                selection_provider=lambda r: next(
                    (cp.selection.chosen_label for cp in outcome.nested_checkpoints if cp.stopping_round == r), None
                ),
                detail_sink=feat_sink,
            )
            cont = hook(next_round, list(outcome.rollouts.values()))
            d = R.AllocatorDecision(
                boundary_round=next_round - 1,
                continue_=bool(cont),
                policy=policy.name,
                detail={"features": feat_sink[-1]} if feat_sink else {},
            )
            self.log["allocator"].append(asdict(d))
            return d

        holder["fn"] = _allocate
        return _allocate


def _pointer_index(launcher: JavaOpencodeLauncher) -> dict[str, tuple[str, EvidenceClass]]:
    idx: dict[str, tuple[str, EvidenceClass]] = {}
    for trace in launcher.traces_by_run.values():
        for eid in trace.event_ids():
            idx[eid] = ("event", EvidenceClass.T0)
    for sigs in launcher.signals_by_run.values():
        for s in sigs:
            idx[s.signal_id] = ("signal", s.evidence_class)
    for s in launcher.hidden_signals_by_run.values():
        idx[s.signal_id] = ("signal", s.evidence_class)
    return idx


def consolidate_experience(
    st: PilotState,
    wiring: BWiring,
    outcome: R.RecursionOutcome,
    *,
    role_client: Any,
) -> dict[str, Any]:
    """B2 between-task step: Harness2 experience → lesson candidate → consolidation → admission."""
    exp = outcome.experience or {}
    result: dict[str, Any] = {"experience_fields": sorted(k for k in exp if k != "raw")}
    if not all(exp.get(k) for k in ("cue", "lesson", "evidence")):
        result["skipped"] = "reflector wrote NO_ENTRY or an incomplete experience block"
        return result
    sel = outcome.selection
    assert sel is not None
    idx = _pointer_index(wiring.launcher)
    chosen = outcome.rollouts[sel.chosen_label]
    cited = set(re.findall(r"(?:ev|sig):[A-Za-z0-9_.:\-]+", json.dumps(exp)))
    chosen_tree = outcome.trees.get(sel.chosen_label, {})
    base_tree = outcome.trees.get("__base__", {})
    changed = set(R.HT.diff_trees(base_tree, chosen_tree)["added"]) | set(R.HT.diff_trees(base_tree, chosen_tree)["modified"])
    for rep in outcome.reports_by_tag.values():
        for row in rep.edit_rows:
            itv = next((i for i in outcome.interventions if i.intervention_id == row.edit_id), None)
            if itv is not None and itv.component in changed:
                cited.update(row.supporting_pointers)
    cited.update(chosen.signal_ids)  # T0 grounding: the adopted run's fixed checks
    hidden = wiring.launcher.hidden_signals_by_run.get(chosen.run_id)
    if hidden is not None:
        cited.add(hidden.signal_id)  # D class: DEV split, selection already committed (P1)
    sources: list[SourcePointer] = []
    for pid in sorted(cited):
        if pid not in idx:
            continue
        kind, cls = idx[pid]
        st.store.register_pointer(pid, kind=kind, evidence_class=cls, metadata={"task": wiring.task.task_id})
        sources.append(SourcePointer(pointer_id=pid, kind=kind, evidence_class=cls))
    # Tier A5 (§2.3): no exposure/application/harm recorded at creation.
    cand = LessonCandidate(
        candidate_id="cand:" + sha256_text(f"{wiring.task.task_id}:{exp['cue']}")[:12],
        task_id=wiring.task.task_id,
        group_id=wiring.group_id,
        scope=wiring.scope,
        cue=str(exp["cue"]),
        procedure=str(exp["lesson"]),
        domain=wiring.task.repository,
        task_type="bugfix",
        sources=tuple(sources),
        executor_epoch=st.roles["executor"].canonical,
        valid_from_commit=wiring.task.parent_sha,
        derived_under=(st.roles["executor"].canonical, f"task:{wiring.task.task_id}"),
        channels=EvidenceChannels(),
    )
    consolidator = LibraryConsolidator(
        st.store,
        proposal_fn=make_gateway_consolidator_fn(client=role_client, model=st.roles["consolidator"]),
    )
    res = consolidator.consolidate_candidate(cand, record_time=time.time(), current_commit=wiring.task.parent_sha)
    result.update(
        {
            "candidate": {"cue": cand.cue, "procedure": cand.procedure[:400], "sources": [s.pointer_id for s in sources]},
            "consolidation": asdict(res),
            "stats": dict(consolidator.stats),
        }
    )
    # Post-task retrieval check: a later task of the same shape must now find the lesson.
    post = st.store.retrieve(
        f"{wiring.task.repository} {exp['cue']}", scope=wiring.scope, as_of_time=time.time() + 1, top_k=3
    )
    result["post_task_retrieval"] = {"no_match": post.no_match, "selected": list(post.selected_ids)}
    result["verify_integrity"] = st.store.verify_integrity()
    return result


def b3_nested_log(
    wiring: BWiring, outcome: R.RecursionOutcome, max_rounds: int, *, graded: bool = False
) -> dict[str, Any]:
    """Nested stopping log with hidden labels; `graded` uses the f2p pass fraction as the label."""
    hidden = {
        rid: (s.status.value == "passed")
        for rid, s in wiring.launcher.hidden_signals_by_run.items()
        if s.status.value in ("passed", "failed")
    }
    fractions: dict[str, float] = {}
    if graded:
        for rid in hidden:
            frac = hidden_details(wiring.launcher, rid).get("f2p_fraction")
            if frac is not None:
                fractions[rid] = float(frac)
    p2p_regs: dict[str, int] = {}
    for rid in hidden:
        reg_cnt = hidden_details(wiring.launcher, rid).get("p2p_regressions")
        if reg_cnt is not None:
            p2p_regs[rid] = int(reg_cnt)
    log = NestedTaskLog.from_recursion_outcome(
        outcome,
        group_id=wiring.group_id,
        block_id=wiring.block_id,
        split=SplitKind.DEV,
        repository=wiring.task.repository,
        hidden_pass_by_run_id=hidden,
        hidden_fraction_by_run_id=fractions or None,
        p2p_regressions_by_run_id=p2p_regs or None,
        expected_max_rounds=max_rounds,
        ledger=wiring.st.ledger,
    )
    arms = {
        name: {
            **asdict(a),
            "reward": compute_allocation_reward(a.quality_score, a.normalized_cost),
        }
        for name, a in log.arm_outcomes.items()
    }
    policies = {
        "heuristic": HeuristicStoppingPolicy(max_rounds=max_rounds).select_arm(log),
        "fixed:accept": FixedBudgetPolicy("accept").select_arm(log),
        "fixed:retry": FixedBudgetPolicy("retry").select_arm(log),
        f"fixed:r={max_rounds}": FixedBudgetPolicy(f"r={max_rounds}").select_arm(log),
        "oracle": OraclePolicy().select_arm(log),
    }
    return {
        "arms": arms,
        "policy_choices": policies,
        "boundary_features": {str(k): asdict(v) for k, v in log.boundary_features.items()},
    }


def lid_summary(run_dirs: Sequence[Path]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    files: list[Path] = []
    for rd in run_dirs:
        for sub in sorted(Path(rd).iterdir()) if Path(rd).is_dir() else []:
            files.extend(_capture_files(sub))
    for cap_file in files:
        reqs = []
        for line in read_artifact_text(capture_logical_path(cap_file)).splitlines():
            try:
                c = json.loads(line)
            except json.JSONDecodeError:
                continue
            if c.get("kind") == "http.request":
                reqs.append(c)
        if not reqs:
            continue
        comps = [analyze_input_composition(r) for r in (reqs[0], reqs[len(reqs) // 2], reqs[-1])]
        out.append(
            {
                "captures": str(cap_file),
                "requests": len(reqs),
                "first": comps[0].to_dict(),
                "middle": comps[1].to_dict(),
                "last": comps[2].to_dict(),
            }
        )
    return out


# ── Orchestration ─────────────────────────────────────────────────────────────────────────────


def run_pilot(cfg: PilotConfig) -> dict[str, Any]:
    cfg.pilot_root.mkdir(parents=True, exist_ok=True)
    if cfg.dry_run:
        cfg.plugin_mode = "replay"
        cfg.seed_copilot = False
    resolved = load_config(Path(cfg.repo_config) if cfg.repo_config else None)
    roles = dict(resolved.roles)
    if cfg.dry_run:
        roles = {k: DRY_RUN_MODEL for k in roles}
    ledger = BudgetLedger(ObservableUnits(requests=20_000, max_output_tokens=400_000_000, wall_seconds=10_000_000.0))
    guard = SpendGuard(ledger, cap_usd=cfg.cap_usd, margin_usd=cfg.margin_usd)
    tasks = [PreparedJavaTask.load(Path(b)) for b in cfg.task_bundles]
    # Tier A1: resolve real group IDs and splits from the frozen manifest, refusing HOLDOUT/VAULT on learning arms.
    split_infos = resolve_task_splits(
        [t.task_id for t in tasks],
        manifest_path=cfg.manifest_path,
        addenda=cfg.manifest_addenda,
        learning_arm=not cfg.calibrate_only,
    )
    group_ids = {t.task_id: split_infos[t.task_id].group_id for t in tasks}
    # Includes composed tasks' ancestry groups, so P1 checks constituent splits too.
    group_splits = split_infos.group_splits()
    store = KnowledgeStore(cfg.pilot_root / "store", group_splits=group_splits)
    st = PilotState(cfg=cfg, ledger=ledger, guard=guard, roles=roles, store=store, task_splits=split_infos)
    report: dict[str, Any] = {
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "config": {k: (str(v) if isinstance(v, Path) else v) for k, v in asdict(cfg).items()},
        "roles": {k: v.canonical for k, v in roles.items()},
        "opencode_version": opencode_version(DEFAULT_OPENCODE_BIN),
        "tasks": [t.task_id for t in tasks],
    }
    st.report = report
    try:
        calib, kept = run_calibration(st, tasks)
        report["calibration"] = calib
        report["spent_after_calibration_usd"] = guard.spent()
        if cfg.calibrate_only or calib["stopped"]:
            return _finish(st)
        _run_h2(st, tasks, kept, calib)
    except SpendCapReached as exc:
        report["stopped_by_spend_guard"] = str(exc)
    except Exception as exc:  # the report is evidence; never lose it
        import traceback

        report["fatal_error"] = f"{type(exc).__name__}: {exc}"
        report["traceback"] = traceback.format_exc()[-4000:]
    return _finish(st)


def _choose(st: PilotState, tasks: Sequence[PreparedJavaTask], calib: Mapping[str, Any]) -> tuple[PreparedJavaTask, str]:
    """Chosen executor variant from calibration; the H2 task is the one with headroom for it.

    Headroom = the stock executor at the chosen variant did not pass the hidden reference tests.
    Ties (or no headroom anywhere) fall back to `h2_task_index`.
    """
    sel = calib.get("selection") or {}
    variant = sel.get("chosen_variant") or st.cfg.variants[0]
    by_id = {t.task_id: t for t in tasks}
    headroom = [
        r["task_id"]
        for r in calib.get("runs", [])
        if r["variant"] == variant and r.get("hidden_passed") is not True and r["task_id"] in by_id
    ]
    if headroom:
        return by_id[headroom[0]], variant
    return tasks[min(st.cfg.h2_task_index, len(tasks) - 1)], variant


def _run_h2(st: PilotState, tasks: Sequence[PreparedJavaTask], kept: Mapping[str, list[RunView]], calib: Mapping[str, Any]) -> None:
    cfg = st.cfg
    task, variant = _choose(st, tasks, calib)
    executor = _model_with_variant(st.roles["executor"], variant)
    st.report["h2_task"] = task.task_id
    st.report["h2_executor"] = executor.canonical
    launcher = _make_launcher(st, task, executor, cfg.presentation)
    for rv in kept.get(f"{task.task_id}|{variant}", []):
        prev: JavaOpencodeLauncher = st.report["_launchers"][rv.run_id]
        launcher.signals_by_run.update({rv.run_id: prev.signals_by_run.get(rv.run_id, ())})
        if rv.run_id in prev.traces_by_run:
            launcher.traces_by_run[rv.run_id] = prev.traces_by_run[rv.run_id]
        if rv.run_id in prev.hidden_signals_by_run:
            launcher.hidden_signals_by_run[rv.run_id] = prev.hidden_signals_by_run[rv.run_id]
    # Main arm: the evoh-b surface (C1-C7 + programs + C9/C10/C12 policies); faithful arm: Harness2's C1-C7.
    substrate = OpencodeV2Substrate(
        launcher=launcher, staging_root=cfg.pilot_root / "staging", surface=HT.EVOH_B_SURFACE
    )
    faithful_substrate = OpencodeV2Substrate(
        launcher=launcher, staging_root=cfg.pilot_root / "staging-faithful", surface=HT.OPENCODE_V2_SURFACE
    )
    reuse = list(kept.get(f"{task.task_id}|{variant}", []))[: cfg.base_runs]
    st.report["h2_base_runs_reused"] = [rv.run_id for rv in reuse]

    role_ws = cfg.pilot_root / "role_gateway" / "ws"
    dry = cfg.dry_run
    with OpenCodeGatewayService(
        workspace_dir=role_ws,
        state_root=cfg.pilot_root / "role_gateway" / "state",
        model=st.roles["selector"],
        plugin_mode=cfg.plugin_mode,
        seed_copilot=cfg.seed_copilot,
        custom_providers=DRY_RUN_PROVIDER if dry else None,
        extra_permissions=(
            {"action": "shell", "resource": "*", "effect": "deny"},
            {"action": "edit", "resource": "*", "effect": "deny"},
        ),
    ) as role_client:
        role_client.ledger = st.ledger
        if dry:
            _dry_run_rules(role_client)
        proposer = GatewayProposer(
            service=None,
            client=role_client,
            role_models=st.roles,
            ledger=st.ledger,
            audit_dir=cfg.pilot_root / "h2_adapted" / "improver_audit",
            plugin_mode=cfg.plugin_mode,
            seed_copilot=cfg.seed_copilot,
            custom_providers=DRY_RUN_PROVIDER if dry else None,
            replayed=dry,
            replay_setup_fn=_dry_run_rules if dry else None,
            before_call=lambda role, label: st.guard(role, label),
        )
        snap = st.store.create_snapshot(as_of_time=time.time())
        t_info = st.task_splits.get(task.task_id)
        wiring = BWiring(
            st=st,
            task=task,
            launcher=launcher,
            role_client=role_client,
            scope=f"evoh/improve/java/{task.repository}",
            group_id=t_info.group_id if t_info is not None else f"grp:{task.task_id}",
            block_id=t_info.block_id if t_info is not None else "dev-block",
            as_of=snap.as_of_time,
            snapshot=snap,
            b1_log_dir=cfg.pilot_root / "h2_adapted" / "b1_turns",
        )
        hooks = R.RecursionHooks(
            analyze=wiring.analyze,
            lessons=wiring.lessons,
            allocate=wiring.allocator(),
            before_unit=st.guard,
        )
        library = L.Library(cfg.pilot_root / "library" / "seq", task.repository)
        ident = _execution_identity(task, executor, cfg.step_cap, cfg.rollout_timeout_s, snap.snapshot_id)
        t0 = time.monotonic()
        outcome = R.run_adapted_nested_sequential(
            task_id=task.task_id,
            task_brief=_brief(task, cfg.presentation),
            base_tree={},
            substrate=substrate,
            proposer=proposer,
            work_dir=cfg.pilot_root / "h2_adapted",
            execution_identity=ident,
            base_runs=cfg.base_runs,
            max_rounds=cfg.max_rounds,
            library=library,
            source_dir=task.workspace_dir,
            base_rollouts=reuse,
            hooks=hooks,
            logged=True,
            store=st.store,
            ledger=st.ledger,
            rollout_timeout=cfg.rollout_timeout_s,
            rollout_workers=1,
            propose_workers=2,
            run_prefix="adapted-",
        )
        h2: dict[str, Any] = {
            "wall_s": round(time.monotonic() - t0, 1),
            "summary_path": str(cfg.pilot_root / "h2_adapted" / "summary.json"),
            "runs": [_run_row(rv, launcher, variant=variant, task_id=task.task_id) for rv in outcome.rollouts.values()],
            "stages": outcome.summary()["stages"],
            "selections": {tag: s.to_dict() for tag, s in outcome.selections.items()},
            "b1": wiring.log["analysis"],
            "b2_retrieval": wiring.log["retrieval"],
            "b3_decisions": wiring.log["allocator"],
            "errors": outcome.errors,
            "improver_calls": [asdict(c) | {"harvested_dir": str(c.harvested_dir) if c.harvested_dir else None} for c in proposer.calls],
            "task_facts": [f.to_dict() for f in outcome.task_facts],
            "experience": {k: v for k, v in outcome.experience.items() if k != "raw"},
            "library_entry": str(outcome.library_entry_written) if outcome.library_entry_written else None,
        }
        st.report["h2_adapted"] = h2
        _verify_properties(st, outcome, h2)
        h2["b2_exposures_recorded"] = wiring.flush_exposures()
        h2["b2"] = consolidate_experience(st, wiring, outcome, role_client=role_client)
        for key, graded in (("b3", False), ("b3_graded", True)):
            try:
                h2[key] = b3_nested_log(wiring, outcome, cfg.max_rounds, graded=graded)
            except Exception as exc:
                h2[key] = {"error": f"{type(exc).__name__}: {exc}"}
        h2["lid"] = lid_summary([cfg.pilot_root / "h2_adapted" / "runs"])[:6]

        if cfg.run_code_faithful and cfg.cap_usd - st.guard.spent() >= cfg.code_faithful_min_remaining_usd:
            cf_root = cfg.pilot_root / "h2_code_faithful"
            cf_prop = GatewayProposer(
                service=None,
                client=role_client,
                role_models=st.roles,
                ledger=st.ledger,
                audit_dir=cf_root / "improver_audit",
                plugin_mode=cfg.plugin_mode,
                seed_copilot=cfg.seed_copilot,
                custom_providers=DRY_RUN_PROVIDER if dry else None,
                replayed=dry,
                replay_setup_fn=_dry_run_rules if dry else None,
                before_call=lambda role, label: st.guard(role, label),
            )
            cf_lib = L.Library(cfg.pilot_root / "library" / "seq-faithful", task.repository)
            try:
                cf = R.run_code_faithful_sequential(
                    task_id=task.task_id,
                    task_brief=_brief(task, cfg.presentation),
                    k=1,
                    base_tree={},
                    substrate=faithful_substrate,
                    proposer=cf_prop,
                    work_dir=cf_root,
                    execution_identity=ident,
                    library=cf_lib,
                    source_dir=task.workspace_dir,
                    base_rollouts=[outcome.rollouts["base1"]],
                    hooks=R.RecursionHooks(before_unit=st.guard),
                    ledger=st.ledger,
                    rollout_timeout=cfg.rollout_timeout_s,
                    run_prefix="faithful-",
                )
                st.report["h2_code_faithful"] = {
                    "runs": [_run_row(rv, launcher, variant=variant, task_id=task.task_id) for rv in cf.rollouts.values()],
                    "stages": cf.summary()["stages"],
                    "selection": cf.selections and {t: s.to_dict() for t, s in cf.selections.items()},
                    "identity_4k_3k": "asserted",
                    "experience": {k: v for k, v in cf.experience.items() if k != "raw"},
                    "library_entry": str(cf.library_entry_written) if cf.library_entry_written else None,
                    "improver_calls": [asdict(c) | {"harvested_dir": str(c.harvested_dir) if c.harvested_dir else None} for c in cf_prop.calls],
                }
            except SpendCapReached as exc:
                st.report["h2_code_faithful"] = {"stopped_by_spend_guard": str(exc)}
        else:
            st.report["h2_code_faithful"] = {"skipped": "insufficient remaining budget or disabled"}


def _verify_properties(st: PilotState, outcome: R.RecursionOutcome, h2: dict[str, Any]) -> None:
    from .verifiers import verify_p2_probe_matching, verify_p4_budget_safety, verify_p12_nested_log_validity

    checks: dict[str, Any] = {}
    for name, fn in (
        ("P2", lambda: verify_p2_probe_matching(outcome.round_manifests)),
        ("P4", lambda: verify_p4_budget_safety(st.ledger)),
        ("P12", lambda: verify_p12_nested_log_validity(outcome, expected_max_rounds=st.cfg.max_rounds)),
    ):
        try:
            res = fn()
            checks[name] = {"passed": bool(res.passed), "details": getattr(res, "details", None)}
        except Exception as exc:
            checks[name] = {"passed": False, "error": str(exc)[:300]}
    scaffs = {lbl: rv.scaffolding_sha256 for lbl, rv in outcome.rollouts.items()}
    checks["scaffolding_hashes"] = scaffs
    checks["harness_delivery"] = harness_delivery_check(outcome)
    h2["property_checks"] = checks


def _first_request_body(run_dir: Path) -> str | None:
    for cap_file in _capture_files(run_dir):
        for line in read_artifact_text(capture_logical_path(cap_file)).splitlines():
            try:
                c = json.loads(line)
            except json.JSONDecodeError:
                continue
            if c.get("kind") == "http.request":
                return str(c.get("bodyText") or "")
    return None


def harness_delivery_check(outcome: R.RecursionOutcome) -> dict[str, Any]:
    """Did each rollout's provider request carry exactly its harness? (stock runs: none at all).

    Request-scaffolding hashes cannot answer this: OpenCode's system prompt embeds the per-run
    workspace path, so even two stock runs hash differently.
    """
    from .substrate_v2 import compose_agent_body

    out: dict[str, Any] = {}
    for lbl, rv in outcome.rollouts.items():
        body = _first_request_body(rv.run_dir)
        if body is None:
            out[lbl] = "no captured request"
            continue
        composed = compose_agent_body(outcome.trees.get(lbl, {})).strip()
        if not composed:
            out[lbl] = "stock (no AGENTS.md expected): " + ("ok" if "EVOH-HARNESS-BEGIN" not in body else "UNEXPECTED harness text")
            continue
        probe = json.dumps(composed[:120], ensure_ascii=False)[1:-1]  # escaped as in the request body
        out[lbl] = "harness present" if probe in body else "HARNESS MISSING from request"
    return out


def _finish(st: PilotState) -> dict[str, Any]:
    report = st.report
    report.pop("_launchers", None)
    report["spent_usd"] = st.guard.spent()
    report["ledger_summary"] = st.ledger.summary()
    by_role: dict[str, dict[str, Any]] = {}
    for r in st.ledger.records():
        row = by_role.setdefault(r["role"], {"calls": 0, "cost_usd": 0.0, "requests": 0, "output_tokens": 0, "latency_s": 0.0, "failed": 0})
        row["calls"] += 1
        row["cost_usd"] = round(row["cost_usd"] + float(r["copilot_cost_usd"] or 0.0), 6)
        row["requests"] += int((r["actual"] or {}).get("requests", 0))
        row["output_tokens"] += int(r["output_tokens"] or 0)
        row["latency_s"] = round(row["latency_s"] + float(r["latency_s"] or 0.0), 2)
        row["failed"] += 1 if r["state"] in ("failed", "unknown") else 0
    report["cost_by_role"] = by_role
    report["spend_guard_events"] = st.guard.events[-50:]
    report["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    root = st.cfg.pilot_root
    (root / "report.json").write_text(json.dumps(report, indent=2, default=str) + "\n", encoding="utf-8")
    (root / "ledger.json").write_text(json.dumps(st.ledger.records(), indent=1, default=str) + "\n", encoding="utf-8")
    (root / "report.md").write_text(_render_markdown(report), encoding="utf-8")
    return report


def _render_markdown(report: Mapping[str, Any]) -> str:
    def runs_table(rows: Sequence[Mapping[str, Any]]) -> list[str]:
        out = [
            "| task | variant | label | ok | delivered | T0 gate | regressions | candidate tests | hidden | f2p passed | behavior ok | steps | wall s | cost $ | effort sent |",
            "|---|---|---|---|---|---|---|---|---|---:|---:|---:|---:|---:|---|",
        ]
        for r in rows:
            h = r.get("hidden") or {}
            out.append(
                f"| {r['task_id']} | {r['variant']} | {r['label']} | {r['ok']} | {r['delivered']} | "
                f"{r['t0_mandatory_passed']} | {len(r['t0_regressions'])} | {r['candidate_tests']} | "
                f"{r['hidden_passed']} | {h.get('f2p_passed', '-')}/{h.get('f2p_total', '-')} | "
                f"{h.get('behavior_ok', '-')}/{h.get('f2p_total', '-')} | {r['steps']} | {r['wall_seconds']} | {r['cost_usd']} | "
                f"{(r.get('provider_request') or {}).get('reasoning_effort')} |"
            )
        return out

    lines = [
        "# EvoH Prototype A — live pilot report",
        "",
        f"- started: {report.get('started_at')}  finished: {report.get('finished_at')}",
        f"- OpenCode: {report.get('opencode_version')}",
        f"- spent: ${report.get('spent_usd')} (cap ${report.get('config', {}).get('cap_usd')})",
        f"- H2 task: {report.get('h2_task')}  executor: {report.get('h2_executor')}",
    ]
    for key in ("fatal_error", "stopped_by_spend_guard"):
        if report.get(key):
            lines.append(f"- **{key}**: {report[key]}")
    cal = report.get("calibration") or {}
    if cal.get("runs"):
        lines += ["", "## Calibration (stock H0)", ""] + runs_table(cal["runs"])
        lines += ["", f"Selection: `{json.dumps(cal.get('selection'), default=str)[:600]}`"]
    h2 = report.get("h2_adapted") or {}
    if h2.get("runs"):
        lines += ["", "## H2-adapted", ""] + runs_table(h2["runs"])
        lines += ["", "| stage | kept base | fell back | attempts | harvested files | $ | error |", "|---|---|---|---:|---:|---:|---|"]
        for s in h2.get("stages", []):
            lines.append(
                f"| {s['label']} | {s['kept_base']} | {s['fell_back']} | {s['attempts']} | {s['harvested_files']} | "
                f"{s['usd']} | {(s['error'] or '')[:120]} |"
            )
        lines += ["", "Selections:"]
        for tag, sel in (h2.get("selections") or {}).items():
            lines.append(
                f"- `{tag}`: chose `{sel.get('chosen_label')}` (trivial={sel.get('trivial')}, "
                f"fallback={sel.get('fallback')}, filtered={sel.get('filtered_by_t0')}, dropped={sel.get('dropped')})"
            )
        lines += ["", f"B1: `{json.dumps(h2.get('b1'), default=str)[:1500]}`"]
        lines += ["", f"B2: `{json.dumps(h2.get('b2'), default=str)[:1500]}`"]
        lines += ["", f"B3: `{json.dumps(h2.get('b3'), default=str)[:1500]}`"]
        lines += ["", f"Property checks: `{json.dumps(h2.get('property_checks'), default=str)[:1500]}`"]
    cf = report.get("h2_code_faithful") or {}
    if cf.get("runs"):
        lines += ["", "## H2-code-faithful (k=1)", ""] + runs_table(cf["runs"])
    elif cf:
        lines += ["", f"## H2-code-faithful: {json.dumps(cf, default=str)[:300]}"]
    lines += ["", "## Cost by role", "", "| role | calls | requests | output tokens | latency s | cost $ | failed |", "|---|---:|---:|---:|---:|---:|---:|"]
    for role, row in sorted((report.get("cost_by_role") or {}).items()):
        lines.append(
            f"| {role} | {row['calls']} | {row['requests']} | {row['output_tokens']} | {row['latency_s']} | {row['cost_usd']} | {row['failed']} |"
        )
    return "\n".join(lines) + "\n"

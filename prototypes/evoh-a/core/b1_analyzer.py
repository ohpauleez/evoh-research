"""Stage 3 B1 Evidence Analyzer, control arms, pointer verification, and read-only EvidenceQueryTool (§9.2, §9.3, §16.3).

Phase 3 hardening:
- P1 enforcement in `EvidenceBundle`: rejects/filters any `SignalRecord` disallowed for
  `EvidenceConsumer.IMPROVER_STAGE` (D, V, F hidden outcomes can never reach B1 or RLM REPLs).
- `build_evidence_bundle_from_runs`: real bundle assembler from `RunView`s, projected traces,
  and T0/T1 signal records.
- Genuine multi-turn root-LLM orchestration loop in `AdaptiveRLMAnalyzer` (`root_bridge`,
  observing REPL stdout/locals across turns and emitting ```repl``` blocks, driven by
  `policies/b1_program_notes_v1.md`) with per-analysis scoped sub-call caps (`sub_bridge.scoped()`).
- Real `RawFeedbackAnalyzer` and `AgenticReadingBaseline` comparators producing validated
  `AttributionRow`s (not empty stubs).
- Strict four-layer separation: Layer 1 (`observed_fact`) stays deterministic (never overwritten
  by LLM prose), supporting/contradicting polarity is direction-aware (`FAILED` supports `hurt`),
  safe float parsing, dynamic `all_admitted_resolved`, and zero-pointer rows cannot claim causal labels.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import re
import tempfile
from typing import Any, Callable, Mapping, Protocol, Sequence

from .config import ModelRef
from .improver_adapter import ImproverProposer
from .projection import ProjectedTrace, TraceEvent, project_cli_file, render_trajectory
from .records import (
    AttributionRow,
    ContrastReport,
    EvidenceConsumer,
    InterventionRecord,
    SignalRecord,
    SignalStatus,
    is_evidence_allowed,
    sha256_text,
)
from .rlm_runtime import GatewaySubCallBridge, RLMRuntime, create_rlm_runtime
from .substrate_v2 import RunView


DEFAULT_PROGRAM_NOTES_PATH = Path(__file__).resolve().parents[1] / "policies" / "b1_program_notes_v1.md"

_JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.S)
# The closing fence must start a line: root programs routinely contain "```" inside strings
# (e.g. `text.startswith("```")` to strip fences from sub-call replies), and a non-greedy match
# up to the first "```" cut every such program mid-string in the first live runs.
_REPL_BLOCK_RE = re.compile(r"```(?:repl|python)[^\n]*\n(.*?)^[ \t]*```[ \t]*$", re.S | re.M)
_REPL_OPEN_RE = re.compile(r"```(?:repl|python)[^\n]*\n(.*)", re.S)


def extract_repl_code(reply: str) -> tuple[str, bool]:
    """The root's program: the first fenced repl/python block (closing fence at line start).

    An unclosed block yields everything after the opening fence; no fence yields the whole reply.
    """
    m = _REPL_BLOCK_RE.search(reply)
    if m:
        return m.group(1), True
    m = _REPL_OPEN_RE.search(reply)
    if m:
        return m.group(1), False
    return reply, False


def _exec_failed(exec_res: Any) -> bool:
    """Some runtimes report a Python exception only on stderr while `ok` stays True."""
    if not exec_res.ok:
        return True
    err = str(getattr(exec_res, "stderr", "") or "")
    return "Traceback (most recent call last)" in err or re.search(r"^\w*Error: ", err, re.M) is not None


def _safe_float(value: Any, default: float) -> float:
    try:
        v = float(value)
        if v != v:  # NaN
            return default
        return max(0.0, min(1.0, v))
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class EvidenceBundle:
    """Read-only P1-filtered evidence snapshot analyzed by B1 and queried by `EvidenceQueryTool` (§9.2)."""

    task_id: str
    runs: tuple[RunView, ...]
    traces: Mapping[str, ProjectedTrace] = field(default_factory=dict)
    signals: tuple[SignalRecord, ...] = ()
    interventions: tuple[InterventionRecord, ...] = ()
    extra_valid_pointers: frozenset[str] = frozenset()
    stage_tag: str = "analysis"

    def __post_init__(self) -> None:
        # P1 enforcement (§6.2): B1 is an IMPROVER_STAGE consumer (T0/T1 ONLY — never D, V, or F!).
        allowed_sigs = tuple(
            s for s in self.signals if is_evidence_allowed(EvidenceConsumer.IMPROVER_STAGE, [s.evidence_class])
        )
        if len(allowed_sigs) != len(self.signals):
            object.__setattr__(self, "signals", allowed_sigs)

    def trace_for(self, rv: RunView) -> ProjectedTrace | None:
        return self.traces.get(rv.run_id) or self.traces.get(rv.label)

    def signals_for(self, rv: RunView) -> tuple[SignalRecord, ...]:
        return tuple(s for s in self.signals if s.run_id == rv.run_id)

    def valid_pointer_ids(self, *, allow_run_id_pointers: bool = False) -> frozenset[str]:
        """Return strictly backed pointer IDs from actual traces, P1-allowed signals, and explicit pointers."""
        ids: set[str] = set(self.extra_valid_pointers)
        for rv in self.runs:
            if allow_run_id_pointers:
                ids.add(rv.run_id)
            tr = self.trace_for(rv)
            if tr is not None:
                ids.update(tr.event_ids())
        for sig in self.signals:
            ids.add(sig.signal_id)
        for itv in self.interventions:
            ids.add(itv.intervention_id)
        return frozenset(ids)

    def to_repl_context(
        self, *, max_obs_chars: int = 800, max_events_per_run: int = 120, max_deliverable_chars: int = 40_000
    ) -> dict[str, Any]:
        """Serialize bundle into a deterministic P1-clean JSON dict for RLM REPL `context`."""
        runs_data: list[dict[str, Any]] = []
        for rv in self.runs:
            tr = self.trace_for(rv)
            events_payload = []
            total_events = 0
            if tr is not None:
                total_events = len(tr.events)
                for ev in tr.events[:max_events_per_run]:
                    snippet = json.dumps(ev.payload, ensure_ascii=False, sort_keys=True)
                    if len(snippet) > max_obs_chars:
                        snippet = snippet[: max_obs_chars - 12] + " [truncated]"
                    events_payload.append(
                        {
                            "event_id": ev.event_id,
                            "seq": ev.sequence,
                            "kind": ev.kind,
                            "tool": ev.tool,
                            "snippet": snippet,
                        }
                    )
            runs_data.append(
                {
                    "label": rv.label,
                    "run_id": rv.run_id,
                    "ok": rv.ok,
                    "delivered": rv.delivered,
                    "steps": rv.steps,
                    "wall_seconds": rv.wall_seconds,
                    "t0_mandatory_passed": rv.t0_mandatory_passed,
                    "t0_summary": rv.t0_summary,
                    "forbidden_edit_flags": list(rv.forbidden_edit_flags),
                    "signal_ids": [s.signal_id for s in self.signals_for(rv)],
                    # The repository change the run produced (agent-authored, visible T0 evidence):
                    # the decisive differences between runs often live here, not in the events.
                    "deliverable_diff": (rv.deliverable_text or "")[:max_deliverable_chars],
                    "total_events": total_events,
                    "events": events_payload,
                }
            )
        return {
            "task_id": self.task_id,
            "stage_tag": self.stage_tag,
            "runs": runs_data,
            "signals": [s.to_dict() for s in self.signals],
            "interventions": [i.to_dict() for i in self.interventions],
        }


def build_evidence_bundle_from_runs(
    *,
    task_id: str,
    runs: Sequence[RunView],
    signals_by_run: Mapping[str, Sequence[SignalRecord]] = (),
    traces_by_run: Mapping[str, ProjectedTrace] = (),
    interventions: Sequence[InterventionRecord] = (),
    stage_tag: str = "post_probe",
) -> EvidenceBundle:
    """Real assembler building a P1-clean `EvidenceBundle` from recorded `RunView`s and disk traces."""
    traces: dict[str, ProjectedTrace] = dict(traces_by_run)
    all_signals: list[SignalRecord] = []
    for rv in runs:
        if rv.run_id not in traces:
            stream = rv.run_dir / "episode" / "stdout.jsonl"
            if stream.is_file():
                try:
                    traces[rv.run_id] = project_cli_file(stream, run_id=rv.run_id)
                except Exception:
                    pass
        for s in signals_by_run.get(rv.run_id, ()):
            all_signals.append(s)
    return EvidenceBundle(
        task_id=task_id,
        runs=tuple(runs),
        traces=traces,
        signals=tuple(all_signals),
        interventions=tuple(interventions),
        stage_tag=stage_tag,
    )


def _component_search_tokens(component: str) -> list[str]:
    comp = component.strip().lstrip("./")
    tokens: list[str] = []
    if comp.startswith("skills/"):
        parts = comp.split("/")
        if len(parts) >= 2:
            tokens.append(parts[1])
    elif comp.startswith("scripts/"):
        tokens.append(Path(comp).name)
        tokens.append(comp)
    elif comp.startswith("sub_agents/"):
        parts = comp.split("/")
        if len(parts) >= 2:
            tokens.append(parts[1])
    else:
        tokens.append(Path(comp).stem)
    return [t for t in dict.fromkeys(tokens) if len(t) >= 2]


def _normalize_error_signature(text: str) -> str:
    cleaned = re.sub(r"0x[0-9a-fA-F]+", "<hex>", text)
    cleaned = re.sub(r":\d+", ":<line>", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:160]


def detect_component_usage(bundle: EvidenceBundle) -> dict[str, list[str]]:
    usage: dict[str, list[str]] = {}
    for itv in bundle.interventions:
        tokens = _component_search_tokens(itv.component)
        hits: list[str] = []
        for rv in bundle.runs:
            if rv.label.startswith("base"):
                continue
            tr = bundle.trace_for(rv)
            if tr is None:
                continue
            for ev in tr.events:
                if ev.kind not in ("ACTION", "OBSERVATION", "ASSISTANT"):
                    continue
                blob = json.dumps(ev.payload, ensure_ascii=False).lower()
                if any(tok.lower() in blob for tok in tokens):
                    hits.append(ev.event_id)
        usage[itv.intervention_id] = list(dict.fromkeys(hits))
    return usage


def detect_shared_failures(bundle: EvidenceBundle) -> tuple[str, ...]:
    target_runs = [rv for rv in bundle.runs if not rv.label.startswith("base")] or list(bundle.runs)
    if len(target_runs) < 2:
        return ()

    per_run_sigs: list[set[str]] = []
    for rv in target_runs:
        sigs: set[str] = set()
        tr = bundle.trace_for(rv)
        if tr is not None:
            for ev in tr.events:
                if ev.kind == "ERROR":
                    sigs.add("error:" + _normalize_error_signature(str(ev.payload.get("error", ""))))
        for s in bundle.signals_for(rv):
            if s.status == SignalStatus.FAILED:
                sigs.add(f"signal_failed:{s.signal_kind}")
        if rv.t0_mandatory_passed is False and not sigs:
            sigs.add("t0_mandatory_failed:" + _normalize_error_signature(rv.t0_summary or "unknown"))
        per_run_sigs.append(sigs)

    common = set.intersection(*per_run_sigs) if per_run_sigs else set()
    return tuple(sorted(common))


def extract_deterministic_evidence(bundle: EvidenceBundle) -> dict[str, Any]:
    base_runs = [rv for rv in bundle.runs if rv.label.startswith("base")]
    cand_runs = [rv for rv in bundle.runs if not rv.label.startswith("base")]

    run_observations: dict[str, str] = {}
    error_pointers_by_run: dict[str, list[str]] = {}
    for rv in bundle.runs:
        tr = bundle.trace_for(rv)
        err_ids: list[str] = []
        action_count = 0
        if tr is not None:
            for ev in tr.events:
                if ev.kind == "ACTION":
                    action_count += 1
                elif ev.kind == "ERROR":
                    err_ids.append(ev.event_id)
        sig_statuses = [f"{s.signal_kind}={s.status.value}" for s in bundle.signals_for(rv)]
        error_pointers_by_run[rv.label] = err_ids
        obs_parts = [
            f"run={rv.run_id}",
            f"ok={rv.ok}",
            f"t0_passed={rv.t0_mandatory_passed}",
            f"steps={rv.steps}",
            f"actions={action_count}",
            f"errors={len(err_ids)}",
        ]
        if sig_statuses:
            obs_parts.append("signals=[" + ", ".join(sig_statuses) + "]")
        if rv.forbidden_edit_flags:
            obs_parts.append(f"forbidden={list(rv.forbidden_edit_flags)}")
        if rv.t0_summary:
            obs_parts.append(f"summary={rv.t0_summary[:120]}")
        run_observations[rv.label] = "; ".join(obs_parts)

    component_usage = detect_component_usage(bundle)
    shared_failures = detect_shared_failures(bundle)

    base_pass_rate = (
        sum(1.0 for rv in base_runs if rv.t0_mandatory_passed is True) / len(base_runs)
        if base_runs
        else 0.0
    )
    base_avg_steps = (sum(rv.steps for rv in base_runs) / len(base_runs)) if base_runs else 0.0

    cross_run_relations: list[str] = []
    for rv in cand_runs:
        cand_pass = 1.0 if rv.t0_mandatory_passed is True else 0.0
        delta_pass = cand_pass - base_pass_rate
        delta_steps = rv.steps - base_avg_steps
        cross_run_relations.append(
            f"{rv.label} vs base({len(base_runs)}): pass_delta={delta_pass:+.2f}, step_delta={delta_steps:+.1f}"
        )

    return {
        "base_runs": base_runs,
        "cand_runs": cand_runs,
        "base_pass_rate": base_pass_rate,
        "base_avg_steps": base_avg_steps,
        "run_observations": run_observations,
        "error_pointers_by_run": error_pointers_by_run,
        "component_usage": component_usage,
        "shared_failures": shared_failures,
        "cross_run_relations": tuple(cross_run_relations),
    }


def validate_and_filter_report(
    report: ContrastReport,
    bundle: EvidenceBundle,
) -> ContrastReport:
    """Mechanically verify every pointer resolves against backed traces/signals; strip unresolved & enforce four-layer bounds."""
    valid_ids = bundle.valid_pointer_ids(allow_run_id_pointers=False)
    total_ptrs = 0
    resolved_ptrs = 0
    unresolved: list[str] = []
    cleaned_rows: list[AttributionRow] = []

    for row in report.edit_rows:
        sup_ok: list[str] = []
        for p in row.supporting_pointers:
            total_ptrs += 1
            if p in valid_ids:
                resolved_ptrs += 1
                sup_ok.append(p)
            else:
                unresolved.append(p)

        con_ok: list[str] = []
        for p in row.contradicting_pointers:
            total_ptrs += 1
            if p in valid_ids:
                resolved_ptrs += 1
                con_ok.append(p)
            else:
                unresolved.append(p)

        label = row.label
        confidence = _safe_float(row.confidence, 0.5)
        # Enforce four-layer discipline:
        # 1. Without intervention_evidence, cap confidence on causal claims at 0.75.
        if row.intervention_evidence is None and label in ("helped", "hurt") and confidence > 0.75:
            confidence = 0.75
        # 2. A row with ZERO resolvable pointers cannot claim a causal label (`helped`/`hurt`)!
        if not sup_ok and not con_ok and label in ("helped", "hurt"):
            label = "confounded"
            confidence = min(confidence, 0.35)

        cleaned_rows.append(
            AttributionRow(
                edit_id=row.edit_id,
                observed_fact=row.observed_fact,
                mechanism_hypothesis=row.mechanism_hypothesis,
                outcome_association=row.outcome_association,
                intervention_evidence=row.intervention_evidence,
                label=label,
                confidence=round(confidence, 4),
                supporting_pointers=tuple(dict.fromkeys(sup_ok)),
                contradicting_pointers=tuple(dict.fromkeys(con_ok)),
            )
        )

    status = report.status
    if unresolved or report.extraction_failures:
        status = "incomplete"

    admitted_ptrs = [p for r in cleaned_rows for p in (*r.supporting_pointers, *r.contradicting_pointers)]
    all_admitted_ok = all(p in valid_ids for p in admitted_ptrs)
    resolution_rate = (resolved_ptrs / total_ptrs) if total_ptrs > 0 else 1.0
    ptr_val = {
        "total_checked": total_ptrs,
        "resolved": resolved_ptrs,
        "unresolved": sorted(set(unresolved)),
        "resolution_rate": round(resolution_rate, 6),
        "all_admitted_resolved": all_admitted_ok,
    }
    return ContrastReport(
        report_id=report.report_id,
        task_id=report.task_id,
        schema=report.schema,
        run_observations=report.run_observations,
        edit_rows=tuple(cleaned_rows),
        shared_failures=report.shared_failures,
        cross_run_relations=report.cross_run_relations,
        inspected_regions=report.inspected_regions,
        omitted_regions=report.omitted_regions,
        extraction_failures=report.extraction_failures,
        status=status,
        analyzer_version=report.analyzer_version,
        root_model=report.root_model,
        sub_model=report.sub_model,
        call_counts=report.call_counts,
        pointer_validation=ptr_val,
    )


def _deterministic_edit_rows(bundle: EvidenceBundle, extracted: Mapping[str, Any]) -> tuple[AttributionRow, ...]:
    """Build four-layer attribution rows from purely deterministic evidence with direction-aware pointers."""
    base_pass_rate: float = extracted["base_pass_rate"]
    base_avg_steps: float = extracted["base_avg_steps"]
    comp_usage: Mapping[str, list[str]] = extracted["component_usage"]
    cand_runs: Sequence[RunView] = extracted["cand_runs"]
    base_runs: Sequence[RunView] = extracted["base_runs"]

    rows: list[AttributionRow] = []
    for itv in bundle.interventions:
        prefix = f"{itv.editor.lower()}{itv.round_index}"
        matching_cands = [rv for rv in cand_runs if rv.label == prefix] or list(cand_runs)
        used_ptrs = comp_usage.get(itv.intervention_id, [])

        cand_pass_rate = (
            sum(1.0 for rv in matching_cands if rv.t0_mandatory_passed is True) / len(matching_cands)
            if matching_cands
            else 0.0
        )
        cand_avg_steps = (
            sum(rv.steps for rv in matching_cands) / len(matching_cands) if matching_cands else 0.0
        )
        any_forbidden = any(rv.forbidden_edit_flags for rv in matching_cands)
        delta_pass = cand_pass_rate - base_pass_rate
        delta_steps = cand_avg_steps - base_avg_steps

        if any_forbidden or (delta_pass < -0.25):
            label = "hurt"
            conf = 0.72 if any_forbidden else 0.62
            hyp = f"Edit to `{itv.component}` coincides with forbidden flag or T0 regression."
        elif delta_pass > 0.25 and len(bundle.interventions) == 1:
            label = "association"
            conf = 0.68 if used_ptrs else 0.52
            hyp = f"Edit to `{itv.component}` may have improved T0 outcome (unablated single-edit association)."
        elif delta_pass > 0.25:
            label = "confounded"
            conf = 0.45
            hyp = f"Positive T0 association across {len(bundle.interventions)} bundled edits (confounded without ablation)."
        elif abs(delta_pass) < 1e-6 and abs(delta_steps) < 1.0 and not used_ptrs:
            label = "no_effect"
            conf = 0.58
            hyp = f"No observable T0 delta or component invocation detected for `{itv.component}`."
        else:
            label = "confounded"
            conf = 0.40
            hyp = f"Mixed or confounded signal for `{itv.component}`; ablation required for attribution."

        # Direction-aware pointer classification:
        # - For `hurt`: failing candidate signals & error events SUPPORT the hurt claim; passing signals CONTRADICT it.
        # - For `association`/`helped`: component usage + passing candidate signals SUPPORT; failing signals CONTRADICT.
        sup_ptrs: list[str] = list(used_ptrs[:4])
        con_ptrs: list[str] = []
        for rv in matching_cands:
            for sig in bundle.signals_for(rv):
                if label == "hurt":
                    if sig.status == SignalStatus.FAILED:
                        sup_ptrs.append(sig.signal_id)
                    elif sig.status == SignalStatus.PASSED:
                        con_ptrs.append(sig.signal_id)
                else:
                    if sig.status == SignalStatus.PASSED:
                        sup_ptrs.append(sig.signal_id)
                    elif sig.status == SignalStatus.FAILED:
                        con_ptrs.append(sig.signal_id)
            if label == "hurt":
                tr = bundle.trace_for(rv)
                if tr is not None:
                    for ev in tr.events:
                        if ev.kind == "ERROR":
                            sup_ptrs.append(ev.event_id)
        for rv in base_runs:
            for sig in bundle.signals_for(rv):
                if label != "hurt" and sig.status == SignalStatus.FAILED:
                    sup_ptrs.append(sig.signal_id)

        if used_ptrs:
            obs = f"Component `{itv.component}` observed in {len(used_ptrs)} candidate event(s)."
        else:
            obs = f"Component `{itv.component}` edited ({itv.kind}); no direct invocation event matched."

        assoc = (
            f"Candidate pass_rate={cand_pass_rate:.2f} vs base={base_pass_rate:.2f} "
            f"(delta={delta_pass:+.2f}); step_delta={delta_steps:+.1f}"
        )

        rows.append(
            AttributionRow(
                edit_id=itv.intervention_id,
                observed_fact=obs,
                mechanism_hypothesis=hyp,
                outcome_association=assoc,
                intervention_evidence=None,
                label=label,
                confidence=conf,
                supporting_pointers=tuple(dict.fromkeys(sup_ptrs)),
                contradicting_pointers=tuple(dict.fromkeys(con_ptrs)),
            )
        )
    return tuple(rows)


def _parse_json_object(text: str) -> dict[str, Any] | None:
    text = text.strip()
    if not text:
        return None
    m = _JSON_BLOCK_RE.search(text)
    candidate = m.group(1) if m else text
    try:
        parsed = json.loads(candidate)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        start = candidate.find("{")
        end = candidate.rfind("}")
        if start != -1 and end > start:
            try:
                parsed = json.loads(candidate[start : end + 1])
                return parsed if isinstance(parsed, dict) else None
            except json.JSONDecodeError:
                return None
        return None


class B1Analyzer(Protocol):
    arm_name: str

    def analyze(self, bundle: EvidenceBundle) -> ContrastReport: ...


class DeterministicDiffAnalyzer:
    """Control arm: deterministic event alignment + signal diff + component-use detection (0 LLM calls)."""

    arm_name = "deterministic-diff"

    def analyze(self, bundle: EvidenceBundle) -> ContrastReport:
        extracted = extract_deterministic_evidence(bundle)
        rows = _deterministic_edit_rows(bundle, extracted)
        digest = sha256_text(f"{bundle.task_id}:{bundle.stage_tag}:{[r.run_id for r in bundle.runs]}")[:10]
        raw = ContrastReport(
            report_id=f"cr:{bundle.task_id}:{bundle.stage_tag}:{digest}",
            task_id=bundle.task_id,
            run_observations=extracted["run_observations"],
            edit_rows=rows,
            shared_failures=extracted["shared_failures"],
            cross_run_relations=extracted["cross_run_relations"],
            inspected_regions=tuple(f"run:{rv.label}" for rv in bundle.runs),
            omitted_regions=(),
            extraction_failures=(),
            status="complete",
            analyzer_version="b1-deterministic-diff-v2",
            root_model="none",
            sub_model="none",
            call_counts={"root": 0, "sub": 0},
        )
        return validate_and_filter_report(raw, bundle)


class RawFeedbackAnalyzer:
    """Control arm: raw T0 feedback only (no trajectory inspection), emitting feedback-only edit rows."""

    arm_name = "raw-feedback"

    def __init__(self, *, sub_bridge: GatewaySubCallBridge | None = None) -> None:
        self.sub_bridge = sub_bridge

    def analyze(self, bundle: EvidenceBundle) -> ContrastReport:
        obs = {
            rv.label: f"t0_passed={rv.t0_mandatory_passed}; steps={rv.steps}; summary={rv.t0_summary[:160]}"
            for rv in bundle.runs
        }
        base_runs = [rv for rv in bundle.runs if rv.label.startswith("base")]
        cand_runs = [rv for rv in bundle.runs if not rv.label.startswith("base")]
        base_pass = sum(1.0 for r in base_runs if r.t0_mandatory_passed is True) / max(1, len(base_runs))
        sub_calls = 0

        rows: list[AttributionRow] = []
        for itv in bundle.interventions:
            matching = [r for r in cand_runs if r.label == f"{itv.editor.lower()}{itv.round_index}"] or cand_runs
            cand_pass = sum(1.0 for r in matching if r.t0_mandatory_passed is True) / max(1, len(matching))
            sig_ptrs = tuple(s.signal_id for r in matching for s in bundle.signals_for(r))
            if any(r.forbidden_edit_flags for r in matching) or cand_pass < base_pass - 0.25:
                lbl, conf = "hurt", 0.55
            elif cand_pass > base_pass + 0.25:
                lbl, conf = "association", 0.55
            else:
                lbl, conf = "confounded", 0.40

            hyp = f"Raw T0 feedback only (no trace inspection): base={base_pass:.2f} -> cand={cand_pass:.2f}."
            if self.sub_bridge is not None:
                res = self.sub_bridge.invoke(
                    f"RAW T0 FEEDBACK ONLY (no traces):\n{json.dumps(obs)}\nEDIT={itv.component}\n"
                    'Return JSON: {"mechanism_hypothesis": str, "label": "hurt|association|no_effect|confounded", "confidence": float}',
                    rollout_id=f"{bundle.task_id}-raw",
                )
                sub_calls += 1
                parsed = _parse_json_object(str(res.get("response", "")))
                if parsed:
                    hyp = str(parsed.get("mechanism_hypothesis") or hyp)
                    pl = str(parsed.get("label", lbl))
                    if pl in ("helped", "hurt", "no_effect", "association", "confounded"):
                        lbl = pl
                    conf = _safe_float(parsed.get("confidence"), conf)

            rows.append(
                AttributionRow(
                    edit_id=itv.intervention_id,
                    observed_fact=f"T0 summary only for `{itv.component}` (trajectories omitted).",
                    mechanism_hypothesis=hyp,
                    outcome_association=f"base_t0={base_pass:.2f}, cand_t0={cand_pass:.2f}",
                    intervention_evidence=None,
                    label=lbl,
                    confidence=conf,
                    supporting_pointers=sig_ptrs,
                    contradicting_pointers=(),
                )
            )

        digest = sha256_text(f"raw:{bundle.task_id}:{[r.run_id for r in bundle.runs]}")[:10]
        raw = ContrastReport(
            report_id=f"cr:{bundle.task_id}:raw:{digest}",
            task_id=bundle.task_id,
            run_observations=obs,
            edit_rows=tuple(rows),
            shared_failures=detect_shared_failures(bundle),
            cross_run_relations=(),
            inspected_regions=tuple(f"t0_summary:{rv.label}" for rv in bundle.runs),
            omitted_regions=tuple(f"trace:{rv.label}" for rv in bundle.runs),
            extraction_failures=(),
            status="complete",
            analyzer_version="b1-raw-feedback-v2",
            root_model="none",
            sub_model=self.sub_bridge.model.canonical if self.sub_bridge else "none",
            call_counts={"root": 0, "sub": sub_calls},
        )
        return validate_and_filter_report(raw, bundle)


class AgenticReadingBaseline:
    """Harness2 agentic file-reading comparator (§16.1, §16.3).

    When a `proposer` is supplied, stages raw trajectory files into a temporary directory and runs
    an actual read-only agent session over those files to produce a `ContrastReport`. Without a
    proposer (e.g. passthrough mode where editors read `context/rollouts/` directly), marks the
    report transparently as `editor-direct-reading`.
    """

    arm_name = "agentic-reading"

    def __init__(self, *, proposer: ImproverProposer | None = None) -> None:
        self._proposer = proposer

    def analyze(self, bundle: EvidenceBundle) -> ContrastReport:
        extracted = extract_deterministic_evidence(bundle)
        det_rows = {r.edit_id: r for r in _deterministic_edit_rows(bundle, extracted)}
        root_calls = 0
        rows: list[AttributionRow] = []
        extraction_failures: list[str] = []

        if self._proposer is not None:
            with tempfile.TemporaryDirectory(prefix=f"evoh-agentic-b1-{bundle.task_id}-") as tmp:
                ctx = Path(tmp)
                for rv in bundle.runs:
                    tr = bundle.trace_for(rv)
                    body = render_trajectory(tr) if tr is not None else rv.deliverable_text
                    (ctx / f"{rv.label}.md").write_text(body, encoding="utf-8")
                mission = (
                    "Read the raw trajectory files in `context/` and attribute each edit below.\n"
                    f"EDITS: {json.dumps([i.to_dict() for i in bundle.interventions])}\n"
                    'Return JSON: {"rows": [{"edit_id": str, "mechanism_hypothesis": str, '
                    '"label": "helped|hurt|no_effect|association|confounded", "confidence": float, '
                    '"supporting_pointers": [str], "contradicting_pointers": [str]}]}'
                )
                reply = self._proposer.call(
                    mission,
                    ctx,
                    f"b1.agentic.{bundle.task_id}",
                    role="improver_author",
                    harvest=None,
                    task_id=bundle.task_id,
                    read_only_workspace=True,
                )
                root_calls = 1
                parsed = _parse_json_object(reply.text) if reply.ok else None
                if not parsed or not isinstance(parsed.get("rows"), list):
                    extraction_failures.append("agentic_reading:unparseable_output")
                else:
                    by_id = {str(r.get("edit_id")): r for r in parsed["rows"] if isinstance(r, dict)}
                    for itv in bundle.interventions:
                        det = det_rows[itv.intervention_id]
                        got = by_id.get(itv.intervention_id)
                        if not got:
                            continue
                        lbl = str(got.get("label", "confounded"))
                        if lbl not in ("helped", "hurt", "no_effect", "association", "confounded"):
                            lbl = "confounded"
                        rows.append(
                            AttributionRow(
                                edit_id=itv.intervention_id,
                                # Preserve deterministic Layer 1 observed_fact
                                observed_fact=det.observed_fact,
                                mechanism_hypothesis=str(got.get("mechanism_hypothesis") or det.mechanism_hypothesis),
                                outcome_association=det.outcome_association,
                                intervention_evidence=None,
                                label=lbl,
                                confidence=_safe_float(got.get("confidence"), 0.5),
                                supporting_pointers=tuple(str(p) for p in got.get("supporting_pointers", ())),
                                contradicting_pointers=tuple(str(p) for p in got.get("contradicting_pointers", ())),
                            )
                        )

        digest = sha256_text(f"agentic:{bundle.task_id}:{[r.run_id for r in bundle.runs]}")[:10]
        raw = ContrastReport(
            report_id=f"cr:{bundle.task_id}:agentic:{digest}",
            task_id=bundle.task_id,
            run_observations=extracted["run_observations"],
            edit_rows=tuple(rows),
            shared_failures=extracted["shared_failures"],
            cross_run_relations=extracted["cross_run_relations"],
            inspected_regions=tuple(f"raw_file:{rv.label}.md" for rv in bundle.runs) if self._proposer else (),
            omitted_regions=() if self._proposer else tuple(f"unparsed:{rv.label}" for rv in bundle.runs),
            extraction_failures=tuple(extraction_failures),
            status="complete" if not extraction_failures else "incomplete",
            analyzer_version="b1-agentic-reading-v2",
            root_model="agentic-proposer" if self._proposer else "editor-direct-reading",
            sub_model="none",
            call_counts={"root": root_calls, "sub": 0},
        )
        return validate_and_filter_report(raw, bundle)


class FixedMapReduceAnalyzer:
    """Control arm: fixed chunked map/reduce semantic sub-calls, no adaptive REPL orchestration (§9.3, §16.3)."""

    arm_name = "fixed-map-reduce"

    def __init__(
        self,
        bridge: GatewaySubCallBridge,
        *,
        chunk_chars: int = 2400,
        max_sub_calls_per_analysis: int | None = None,
    ) -> None:
        self.bridge = bridge
        self.chunk_chars = chunk_chars
        self.max_sub_calls_per_analysis = max_sub_calls_per_analysis

    def analyze(self, bundle: EvidenceBundle) -> ContrastReport:
        scoped_bridge = self.bridge.scoped(
            max_sub_calls=self.max_sub_calls_per_analysis,
            task_id=bundle.task_id,
        )
        extracted = extract_deterministic_evidence(bundle)
        base_rows = {r.edit_id: r for r in _deterministic_edit_rows(bundle, extracted)}
        extraction_failures: list[str] = []
        inspected: list[str] = []
        omitted: list[str] = []

        run_obs = dict(extracted["run_observations"])
        for rv in bundle.runs:
            tr = bundle.trace_for(rv)
            if tr is not None:
                chunk_text = "\n".join(
                    f"[{e.event_id}] {e.kind} {e.tool or ''}: {json.dumps(e.payload, ensure_ascii=False)[:220]}"
                    for e in tr.events
                )
            else:
                chunk_text = rv.t0_summary or rv.deliverable_text[:400]

            if len(chunk_text) > self.chunk_chars:
                omitted.append(f"run:{rv.label}:tail_chars={len(chunk_text) - self.chunk_chars}")
                chunk_text = chunk_text[: self.chunk_chars]
            inspected.append(f"run:{rv.label}")

            prompt = (
                f"TASK={bundle.task_id} RUN={rv.label} ({rv.run_id})\n"
                f"T0={rv.t0_mandatory_passed} SUMMARY={rv.t0_summary}\n"
                f"EVENTS:\n{chunk_text}\n"
                'Return JSON: {"observation": str, "key_pointers": [str]}'
            )
            res = scoped_bridge.invoke(prompt, rollout_id=f"{bundle.task_id}-mr")
            if "error" in res and res["error"]:
                extraction_failures.append(f"map:{rv.label}:{res['error']}")
                continue
            parsed = _parse_json_object(str(res.get("response", "")))
            if parsed and parsed.get("observation"):
                run_obs[rv.label] = f"{run_obs[rv.label]} | semantic: {str(parsed['observation'])[:240]}"

        final_rows: list[AttributionRow] = []
        for itv in bundle.interventions:
            det = base_rows[itv.intervention_id]
            prompt = (
                f"EDIT_ID={itv.intervention_id} COMPONENT={itv.component} KIND={itv.kind}\n"
                f"DIFF={itv.diff_text[:600]}\n"
                f"DETERMINISTIC_FACT={det.observed_fact}\n"
                f"OUTCOME_ASSOCIATION={det.outcome_association}\n"
                f"RUN_OBSERVATIONS={json.dumps(run_obs, ensure_ascii=False)[:1400]}\n"
                'Return JSON: {"mechanism_hypothesis": str, '
                '"label": "helped|hurt|no_effect|association|confounded", "confidence": float, '
                '"supporting_pointers": [str], "contradicting_pointers": [str]}'
            )
            res = scoped_bridge.invoke(prompt, rollout_id=f"{bundle.task_id}-mr")
            if "error" in res and res["error"]:
                extraction_failures.append(f"reduce:{itv.intervention_id}:{res['error']}")
                final_rows.append(det)
                continue
            parsed = _parse_json_object(str(res.get("response", "")))
            if not parsed:
                extraction_failures.append(f"reduce:{itv.intervention_id}:unparseable_json")
                final_rows.append(det)
                continue
            # Do NOT silently inherit deterministic pointers when model omits them, and never overwrite Layer 1 fact!
            sup = tuple(str(p) for p in parsed.get("supporting_pointers", ()))
            con = tuple(str(p) for p in parsed.get("contradicting_pointers", ()))
            label = str(parsed.get("label", det.label))
            if label not in ("helped", "hurt", "no_effect", "association", "confounded"):
                label = det.label
            final_rows.append(
                AttributionRow(
                    edit_id=itv.intervention_id,
                    observed_fact=det.observed_fact,
                    mechanism_hypothesis=str(parsed.get("mechanism_hypothesis") or det.mechanism_hypothesis),
                    outcome_association=det.outcome_association,
                    intervention_evidence=None,
                    label=label,
                    confidence=_safe_float(parsed.get("confidence"), det.confidence),
                    supporting_pointers=sup,
                    contradicting_pointers=con,
                )
            )

        sub_calls = scoped_bridge.call_count
        digest = sha256_text(f"mr:{bundle.task_id}:{bundle.stage_tag}:{sub_calls}")[:10]
        raw = ContrastReport(
            report_id=f"cr:{bundle.task_id}:mr:{digest}",
            task_id=bundle.task_id,
            run_observations=run_obs,
            edit_rows=tuple(final_rows),
            shared_failures=extracted["shared_failures"],
            cross_run_relations=extracted["cross_run_relations"],
            inspected_regions=tuple(inspected),
            omitted_regions=tuple(omitted),
            extraction_failures=tuple(extraction_failures),
            status="complete" if not extraction_failures else "incomplete",
            analyzer_version="b1-fixed-map-reduce-v2",
            root_model="fixed-program",
            sub_model=self.bridge.model.canonical,
            call_counts={"root": 0, "sub": sub_calls},
        )
        return validate_and_filter_report(raw, bundle)


_RLM_SYNC_PROGRAM = r"""
import json

runs = context.get("runs", [])
interventions = context.get("interventions", [])

failing_or_cand = [
    r for r in runs
    if (not r.get("label", "").startswith("base")) or (r.get("t0_mandatory_passed") is False)
]
run_summaries = {}
sub_errors = []
omitted_slices = []

for r in failing_or_cand:
    evs = r.get("events", [])
    shown = evs[:40]
    if len(evs) < r.get("total_events", len(evs)) or len(evs) > len(shown):
        omitted_slices.append(f"run:{r['label']}:events_shown={len(shown)}/{r.get('total_events', len(evs))}")
    ev_lines = [f"[{e['event_id']}] {e['kind']} {e.get('tool') or ''}: {e['snippet'][:220]}" for e in shown]
    prompt = (
        f"RUN={r['label']} ({r['run_id']}) T0={r.get('t0_mandatory_passed')} "
        f"STEPS={r.get('steps')} SUMMARY={r.get('t0_summary', '')}\n"
        + "\n".join(ev_lines)
        + '\nReturn JSON: {"observation": str, "pointers": [str]}'
    )
    resp = llm_query(prompt)
    if isinstance(resp, str) and resp.startswith("Error:"):
        sub_errors.append(f"run:{r['label']}:{resp}")
    else:
        run_summaries[r["label"]] = resp

edit_results = []
for itv in interventions:
    prompt = (
        f"EDIT_ID={itv['intervention_id']} COMPONENT={itv['component']} KIND={itv['kind']}\n"
        f"DIFF={itv.get('diff_text', '')[:500]}\n"
        f"RUN_SUMMARIES={json.dumps(run_summaries, ensure_ascii=False)[:1400]}\n"
        'Return JSON: {"mechanism_hypothesis": str, '
        '"label": "helped|hurt|no_effect|association|confounded", "confidence": float, '
        '"supporting_pointers": [str], "contradicting_pointers": [str]}'
    )
    resp = llm_query(prompt)
    if isinstance(resp, str) and resp.startswith("Error:"):
        sub_errors.append(f"edit:{itv['intervention_id']}:{resp}")
        edit_results.append({"edit_id": itv["intervention_id"], "raw": "", "error": resp})
    else:
        edit_results.append({"edit_id": itv["intervention_id"], "raw": resp, "error": ""})

answer["content"] = json.dumps({
    "run_summaries": run_summaries,
    "edit_results": edit_results,
    "sub_errors": sub_errors,
    "inspected_runs": [r["label"] for r in failing_or_cand],
    "omitted_slices": omitted_slices,
})
answer["ready"] = True
"""

_RLM_ASYNC_PROGRAM = _RLM_SYNC_PROGRAM.replace("resp = llm_query(prompt)", "resp = await llm_query(prompt)")

_RLM_ROOT_CONTRACT = """\
# REPL CONTEXT AND OUTPUT CONTRACT

`context` is a dict: `context["runs"]` is a list of runs, each with `label`, `run_id`, `ok`,
`delivered`, `steps`, `t0_mandatory_passed`, `t0_summary`, `forbidden_edit_flags`, `signal_ids`,
`deliverable_diff` (the repository change the run produced: compare these across runs, since how
the runs' changes differ is usually the most important observation), `total_events` and `events`
(each event: `event_id`, `seq`, `kind` in ACTION/OBSERVATION/ERROR/ASSISTANT, `tool`, `snippet`); `context["interventions"]` lists harness edits (`intervention_id`,
`component`, `kind`, `editor`, `round_index`, `diff_text`); `context["signals"]` lists check results.
Labels starting with `base` ran the unmodified harness. `json` and `re` are importable.

The REPL is sandboxed: `globals()`, `locals()`, `eval`, `exec`, `compile` and `input` do not exist
(they are `None`). `context`, `answer` and `llm_query` are already defined; use them directly.
Variables you define persist across turns.

`llm_query(prompt) -> str` sends ONE bounded slice to a sub-model and returns its text (or a
string starting with "Error:"). Ask it for JSON. Keep each slice small (a few dozen events).

Set exactly this when done:

    answer["content"] = json.dumps({
        "run_summaries": {<label>: <JSON string: {"observation": str, "pointers": [event_id, ...]}>},
        "edit_results": [{"edit_id": <intervention_id>,
                          "raw": <JSON string: {"mechanism_hypothesis": str,
                                  "label": "helped|hurt|no_effect|association|confounded",
                                  "confidence": float, "supporting_pointers": [id, ...],
                                  "contradicting_pointers": [id, ...]}>,
                          "error": ""}],
        "sub_errors": [str, ...],
        "inspected_runs": [<label>, ...],
        "omitted_slices": [str, ...],
    })
    answer["ready"] = True

Pointers must be event ids (`ev:...`) or signal ids (`sig:...`) that appear in `context`.
Intervention ids (`int:...`) identify edits; they are never pointers. Without an ablation, prefer
`association` or `confounded` over `helped`/`hurt`."""


RootCodeGenerator = Callable[[str, Mapping[str, Any]], str]


class AdaptiveRLMAnalyzer:
    """B1 adaptive RLM evidence analyzer over `harness-cg` or `prime-agent` (§9.2, §9.3).

    Supports:
    - True multi-turn root-LLM orchestration when `root_bridge` is provided: the root model
      reads `policies/b1_program_notes_v1.md`, inspects `context` summary, emits ```repl``` blocks,
      observes REPL stdout/locals across up to `max_root_turns`, and sets `answer['ready'] = True`.
    - Single-shot `root_code_generator` or versioned fallback script when `root_bridge` is None
      (honestly recording `root_calls=0` and `mode=scripted` in `analyzer_version`).
    """

    def __init__(
        self,
        *,
        runtime_backend: str,
        sub_bridge: GatewaySubCallBridge,
        root_model: ModelRef,
        root_bridge: GatewaySubCallBridge | None = None,
        root_code_generator: RootCodeGenerator | None = None,
        program_notes_path: Path = DEFAULT_PROGRAM_NOTES_PATH,
        use_bwrap: bool = False,
        exec_timeout_s: float = 180.0,
        max_root_turns: int = 4,
        max_sub_calls_per_analysis: int | None = None,
        log_dir: Path | None = None,
    ) -> None:
        self.runtime_backend = runtime_backend
        self.arm_name = f"adaptive-rlm:{runtime_backend}"
        self.sub_bridge = sub_bridge
        self.root_model = root_model
        self.root_bridge = root_bridge
        self._root_code_generator = root_code_generator
        self.program_notes_path = Path(program_notes_path)
        self._use_bwrap = use_bwrap
        self._exec_timeout_s = exec_timeout_s
        self.max_root_turns = max_root_turns
        self.max_sub_calls_per_analysis = max_sub_calls_per_analysis
        self.log_dir = Path(log_dir) if log_dir is not None else None

    def _log_turn(self, rollout_id: str, turn: int, record: Mapping[str, Any]) -> None:
        """Persist one root turn (reply, executed code, REPL result) for audit and diagnosis."""
        if self.log_dir is None:
            return
        self.log_dir.mkdir(parents=True, exist_ok=True)
        safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", rollout_id)
        (self.log_dir / f"{safe}.turn{turn}.json").write_text(
            json.dumps(dict(record), indent=2, default=str) + "\n", encoding="utf-8"
        )

    def _program_notes_text(self) -> str:
        if self.program_notes_path.is_file():
            return self.program_notes_path.read_text(encoding="utf-8")
        return "b1-program-v1"

    def analyze(self, bundle: EvidenceBundle) -> ContrastReport:
        scoped_sub = self.sub_bridge.scoped(
            max_sub_calls=self.max_sub_calls_per_analysis,
            task_id=bundle.task_id,
        )
        extracted = extract_deterministic_evidence(bundle)
        base_rows = {r.edit_id: r for r in _deterministic_edit_rows(bundle, extracted)}
        repl_ctx = bundle.to_repl_context()
        root_calls = 0
        extraction_failures: list[str] = []
        turn_errors: list[str] = []

        runtime: RLMRuntime = create_rlm_runtime(
            self.runtime_backend,
            scoped_sub,
            exec_timeout_s=self._exec_timeout_s,
            use_bwrap=self._use_bwrap,
        )
        rollout_id = f"{bundle.task_id}-{bundle.stage_tag}"
        payload: dict[str, Any] = {}
        is_async = self.runtime_backend in ("prime-agent", "prime_agent", "prime")

        try:
            runtime.start(rollout_id, context=repl_ctx)
            if self.root_bridge is not None:
                # Genuine multi-turn adaptive root-LLM orchestration loop!
                scoped_root = self.root_bridge.scoped(max_sub_calls=self.max_root_turns, task_id=bundle.task_id)
                notes = self._program_notes_text()
                history_obs: list[str] = [
                    f"Context loaded: task={bundle.task_id}, runs={[r['label'] for r in repl_ctx['runs']]}, "
                    f"interventions={[i['intervention_id'] for i in repl_ctx['interventions']]}, "
                    f"async_llm_query={is_async}."
                ]
                final_answer_text: str | None = None
                for turn in range(1, self.max_root_turns + 1):
                    root_prompt = (
                        f"{notes}\n\n{_RLM_ROOT_CONTRACT}\n\n# ROOT TURN {turn}/{self.max_root_turns}\n"
                        + "\n".join(history_obs[-4:])
                        + "\nEmit a single ```repl``` Python block that inspects `context`, calls "
                        + ("`await llm_query(...)`" if is_async else "`llm_query(...)`")
                        + " on bounded slices, and sets `answer['content'] = json.dumps({...}); "
                        "answer['ready'] = True` when finished. Finish by the last turn even if "
                        "some slices were skipped (list them in `omitted_slices`)."
                    )
                    r_res = scoped_root.invoke(root_prompt, rollout_id=f"{rollout_id}-root")
                    root_calls += 1
                    if "error" in r_res and r_res["error"]:
                        extraction_failures.append(f"root_turn_{turn}:{r_res['error']}")
                        self._log_turn(rollout_id, turn, {"turn": turn, "root_error": r_res["error"]})
                        break
                    resp_text = str(r_res.get("response", ""))
                    code, block_closed = extract_repl_code(resp_text)
                    exec_res = runtime.execute(code)
                    failed = _exec_failed(exec_res)
                    self._log_turn(
                        rollout_id,
                        turn,
                        {
                            "turn": turn,
                            "root_response": resp_text,
                            "code_block_found": block_closed,
                            "exec_ok": exec_res.ok,
                            "exec_failed": failed,
                            "stdout": exec_res.stdout[:20000],
                            "stderr": exec_res.stderr[:20000],
                            "error": exec_res.error,
                            "locals": list(exec_res.locals_keys[:50]),
                            "final_answer_set": bool(exec_res.final_answer),
                            "sub_calls_so_far": scoped_sub.call_count,
                        },
                    )
                    if failed:
                        # Show the root the END of the error (the exception line), not the traceback head.
                        err = (exec_res.error or exec_res.stderr or "").strip()
                        history_obs.append(
                            f"Turn {turn} ERROR (your code did not run to completion; variables set before the "
                            f"error persist): {err[-600:]} | stdout: {exec_res.stdout[:300]}"
                        )
                        # Only a failure the root never recovers from degrades the report (see below).
                        turn_errors.append(f"repl_turn_{turn}:{err[-160:]}")
                    else:
                        history_obs.append(
                            f"Turn {turn} stdout: {exec_res.stdout[:500]} | vars={list(exec_res.locals_keys[:12])}"
                        )
                    if exec_res.final_answer:
                        final_answer_text = exec_res.final_answer
                        break
                if final_answer_text:
                    parsed = _parse_json_object(final_answer_text)
                    if parsed is not None:
                        payload = parsed
                    else:
                        extraction_failures.append("repl_final_answer_unparseable")
                else:
                    extraction_failures.append("repl_no_final_answer_within_root_turns")
                if not payload:
                    extraction_failures.extend(turn_errors)
            else:
                if self._root_code_generator is not None:
                    code = self._root_code_generator(self._program_notes_text(), repl_ctx)
                    root_calls = 1
                else:
                    code = _RLM_ASYNC_PROGRAM if is_async else _RLM_SYNC_PROGRAM
                exec_res = runtime.execute(code)
                if not exec_res.ok:
                    extraction_failures.append(f"repl_exec_error:{exec_res.error or exec_res.stderr[:240]}")
                if exec_res.final_answer:
                    parsed = _parse_json_object(exec_res.final_answer)
                    if parsed is not None:
                        payload = parsed
                    else:
                        extraction_failures.append("repl_final_answer_unparseable")
                else:
                    extraction_failures.append("repl_no_final_answer")
        except Exception as exc:
            extraction_failures.append(f"runtime_exception:{exc}")
        finally:
            runtime.stop()

        sub_calls = scoped_sub.call_count
        for err in payload.get("sub_errors", ()):
            extraction_failures.append(str(err))

        run_obs = dict(extracted["run_observations"])
        for lbl, raw_summary in dict(payload.get("run_summaries", {})).items():
            parsed_s = _parse_json_object(str(raw_summary))
            if parsed_s and parsed_s.get("observation"):
                run_obs[lbl] = f"{run_obs.get(lbl, '')} | rlm: {str(parsed_s['observation'])[:240]}".strip(" |")

        edit_by_id = {str(item.get("edit_id")): item for item in payload.get("edit_results", ())}
        final_rows: list[AttributionRow] = []
        for itv in bundle.interventions:
            det = base_rows[itv.intervention_id]
            item = edit_by_id.get(itv.intervention_id)
            if not item or item.get("error"):
                final_rows.append(det)
                continue
            parsed = _parse_json_object(str(item.get("raw", "")))
            if not parsed:
                extraction_failures.append(f"edit:{itv.intervention_id}:unparseable_json")
                final_rows.append(det)
                continue
            label = str(parsed.get("label", det.label))
            if label not in ("helped", "hurt", "no_effect", "association", "confounded"):
                label = det.label
            # Do NOT overwrite Layer 1 deterministic observed_fact; do NOT silently inherit pointers.
            sup = tuple(str(p) for p in parsed.get("supporting_pointers", ()))
            con = tuple(str(p) for p in parsed.get("contradicting_pointers", ()))
            final_rows.append(
                AttributionRow(
                    edit_id=itv.intervention_id,
                    observed_fact=det.observed_fact,
                    mechanism_hypothesis=str(parsed.get("mechanism_hypothesis") or det.mechanism_hypothesis),
                    outcome_association=det.outcome_association,
                    intervention_evidence=None,
                    label=label,
                    confidence=_safe_float(parsed.get("confidence"), det.confidence),
                    supporting_pointers=sup,
                    contradicting_pointers=con,
                )
            )

        inspected_runs = [str(r) for r in payload.get("inspected_runs", ())]
        all_run_labels = [rv.label for rv in bundle.runs]
        omitted_regions = [f"run:{lbl}:skipped_clean_base" for lbl in all_run_labels if lbl not in inspected_runs]
        omitted_regions.extend(str(x) for x in payload.get("omitted_slices", ()))
        notes_digest = hashlib.sha256(self._program_notes_text().encode("utf-8")).hexdigest()[:8]
        mode_tag = "adaptive" if root_calls > 0 else "scripted"
        digest = sha256_text(f"rlm:{self.runtime_backend}:{bundle.task_id}:{bundle.stage_tag}:{sub_calls}")[:10]

        raw = ContrastReport(
            report_id=f"cr:{bundle.task_id}:rlm:{digest}",
            task_id=bundle.task_id,
            run_observations=run_obs,
            edit_rows=tuple(final_rows),
            shared_failures=extracted["shared_failures"],
            cross_run_relations=extracted["cross_run_relations"],
            inspected_regions=tuple(f"run:{lbl}" for lbl in inspected_runs) or tuple(f"run:{l}" for l in all_run_labels),
            omitted_regions=tuple(omitted_regions),
            extraction_failures=tuple(extraction_failures),
            status="complete" if not extraction_failures else "incomplete",
            analyzer_version=f"b1-rlm-{self.runtime_backend}-{mode_tag}-notes-{notes_digest}",
            root_model=self.root_model.canonical if root_calls > 0 else "scripted-program",
            sub_model=self.sub_bridge.model.canonical,
            call_counts={"root": root_calls, "sub": sub_calls, "turn_errors": len(turn_errors)},
        )
        return validate_and_filter_report(raw, bundle)


class EvidenceQueryTool:
    """Read-only focused evidence query tool exposed to proposers and composers (§9.2)."""

    def __init__(self, bundle: EvidenceBundle) -> None:
        self._bundle = bundle
        self._events_by_id: dict[str, tuple[str, TraceEvent]] = {}
        for rv in bundle.runs:
            tr = bundle.trace_for(rv)
            if tr is not None:
                for ev in tr.events:
                    self._events_by_id[ev.event_id] = (rv.label, ev)

    def get_event(self, event_id: str) -> dict[str, Any] | None:
        hit = self._events_by_id.get(event_id)
        if hit is None:
            return None
        run_label, ev = hit
        return {"run_label": run_label, **ev.to_dict()}

    def search_events(
        self,
        *,
        pattern: str = "",
        run_label: str | None = None,
        kind: str | None = None,
        tool: str | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        rx = re.compile(pattern, re.I) if pattern else None
        out: list[dict[str, Any]] = []
        for rv in self._bundle.runs:
            if run_label is not None and rv.label != run_label:
                continue
            tr = self._bundle.trace_for(rv)
            if tr is None:
                continue
            for ev in tr.events:
                if kind is not None and ev.kind != kind:
                    continue
                if tool is not None and ev.tool != tool:
                    continue
                blob = json.dumps(ev.payload, ensure_ascii=False)
                if rx is not None and not rx.search(blob):
                    continue
                out.append(
                    {
                        "run_label": rv.label,
                        "event_id": ev.event_id,
                        "kind": ev.kind,
                        "tool": ev.tool,
                        "snippet": blob[:240],
                    }
                )
                if len(out) >= limit:
                    return out
        return out

    def diff_signals(self, base_label: str, cand_label: str) -> list[dict[str, Any]]:
        runs_map = {rv.label: rv for rv in self._bundle.runs}
        base_rv = runs_map.get(base_label)
        cand_rv = runs_map.get(cand_label)
        if base_rv is None or cand_rv is None:
            return []
        base_sigs = {s.signal_kind: s for s in self._bundle.signals_for(base_rv)}
        cand_sigs = {s.signal_kind: s for s in self._bundle.signals_for(cand_rv)}
        diffs: list[dict[str, Any]] = []
        for kind in sorted(set(base_sigs) | set(cand_sigs)):
            bs = base_sigs.get(kind)
            cs = cand_sigs.get(kind)
            diffs.append(
                {
                    "signal_kind": kind,
                    "base_status": bs.status.value if bs else "missing",
                    "cand_status": cs.status.value if cs else "missing",
                    "base_signal_id": bs.signal_id if bs else None,
                    "cand_signal_id": cs.signal_id if cs else None,
                    "changed": (bs.status if bs else None) != (cs.status if cs else None),
                }
            )
        return diffs

    def component_usage(self) -> dict[str, list[str]]:
        return detect_component_usage(self._bundle)

    def shared_errors(self) -> tuple[str, ...]:
        return detect_shared_failures(self._bundle)

    def summarize_for_editor(self, *, max_chars: int = 1800) -> str:
        lines = [f"Evidence index for `{self._bundle.task_id}` ({len(self._bundle.runs)} runs):"]
        for rv in self._bundle.runs:
            errs = self.search_events(run_label=rv.label, kind="ERROR", limit=3)
            err_ids = ", ".join(e["event_id"] for e in errs) or "none"
            lines.append(
                f"- `{rv.label}` ({rv.run_id}): t0_passed={rv.t0_mandatory_passed}, "
                f"steps={rv.steps}, errors=[{err_ids}]"
            )
        shared = self.shared_errors()
        if shared:
            lines.append("- Shared failures across candidates: " + "; ".join(shared[:4]))
        usage = self.component_usage()
        if usage:
            used_str = ", ".join(f"{k}:{len(v)} hits" for k, v in sorted(usage.items()))
            lines.append(f"- Component usage: {used_str}")
        return "\n".join(lines)[:max_chars]

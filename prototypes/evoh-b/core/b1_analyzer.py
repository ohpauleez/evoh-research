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

import ast
from dataclasses import dataclass, field
import hashlib
import json
import math
from pathlib import Path
import re
import tempfile
from typing import Any, Callable, Mapping, Protocol, Sequence

from .change_model import build_agree_disagree_table, build_change_model, find_first_divergence
from . import harness_tree as HT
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
# A closing fence with the next block's opening glued to it on one line ("``````repl"); seen live 2026-12-11.
_GLUED_FENCE_RE = re.compile(r"^([ \t]*```)(```(?:repl|python))", re.M)


def extract_repl_code(reply: str) -> tuple[str, bool]:
    """The root's program: the first fenced repl/python block (closing fence at line start).

    Tier A11: replies without a code fence are NEVER executed (returns `("", False)`). A closing fence glued to the
    next block's opening fence (on one line) still closes the first block.
    """
    reply = _GLUED_FENCE_RE.sub(r"\1\n\2", reply)
    m = _REPL_BLOCK_RE.search(reply)
    if m:
        return m.group(1), True
    m = _REPL_OPEN_RE.search(reply)
    if m:
        return m.group(1), False
    return "", False


def reply_cut_off(code: str, block_closed: bool) -> bool:
    """A root reply that hit its output limit: the ```repl``` block never closed and the code does not parse.

    An unclosed block that parses (the model left out the closing fence) still runs; a cut-off one never does,
    since running half a program only produces a SyntaxError or a partial state."""
    if block_closed or not code.strip():
        return False
    try:
        ast.parse(code)
    except (SyntaxError, ValueError):
        return True
    return False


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


ALLOWED_B1_V2_LABELS = frozenset({"association", "confounded", "inconclusive", "intervention-supported"})
LEGACY_B1_LABELS = frozenset({"helped", "hurt", "no_effect", "association", "confounded"})
B1_DIRECTIONS = frozenset({"positive", "negative", "none"})
DEFAULT_B1_SUB_CALLS = 32


def _normalize_direction(value: Any, *, label: str = "") -> str:
    d = str(value or "").strip().lower()
    if d in B1_DIRECTIONS:
        return d
    if label == "hurt":
        return "negative"
    if label == "helped":
        return "positive"
    return "none"


def to_v2_label(label: str, *, has_pointers: bool, has_intervention: bool, direction: Any = None) -> tuple[str, str]:
    """Map any label onto the §2.3 vocabulary WITHOUT losing its sign: returns (label, direction).

    `helped`/`hurt` become `association` with direction positive/negative (or `confounded` when no
    pointer backs them); `no_effect` becomes `inconclusive`; `intervention-supported` without
    intervention evidence becomes `association`/`confounded`.
    """
    lbl = str(label or "").strip().lower()
    dirn = _normalize_direction(direction, label=lbl)
    if lbl == "intervention-supported":
        if has_intervention:
            return lbl, dirn
        return ("association" if has_pointers else "confounded"), dirn
    if lbl in ("helped", "hurt", "association"):
        return ("association" if has_pointers else "confounded"), dirn
    if lbl == "no_effect":
        return "inconclusive", "none"
    if lbl in ("confounded", "inconclusive"):
        return lbl, dirn
    return "confounded", dirn


def legacy_effect_label(row: AttributionRow) -> str:
    """Legacy effect vocabulary (`helped`/`hurt`/`no_effect`/`confounded`) of a §2.3 row, for
    comparing with intervention ground truth (e.g. the Stage 3a offline benchmark)."""
    if row.label in ("helped", "hurt", "no_effect", "confounded"):
        return row.label
    if row.label == "inconclusive":
        return "no_effect"
    if row.direction == "positive":
        return "helped"
    if row.direction == "negative":
        return "hurt"
    return "confounded"


MIN_ABLATION_REPLICATES = 2


def valid_outcome(value: Any) -> float | None:
    """A replicate's graded outcome as a float, or None when it has no valid label.

    None (missing), non-numeric and non-finite values are invalid; booleans count as 1/0. A missing
    outcome is never turned into a measured 0.0.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    try:
        v = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return v if math.isfinite(v) else None


def evaluate_ablation_intervention(
    unablated_scores: Sequence[float | None],
    ablated_scores: Sequence[float | None],
    *,
    delta: float = 0.10,
    min_replicates: int = MIN_ABLATION_REPLICATES,
    estimand: str = "leave-one-out",
) -> tuple[str, dict[str, Any]]:
    """§B-2 intervention rule: require >= `min_replicates` (at least 2) VALID replicates each,
    unanimous direction, and |diff| >= delta.

    Missing (None) or invalid replicates are excluded and counted (`missing_unablated`,
    `missing_ablated`); they never count as a 0 outcome. With too few valid replicates on either side
    the label is `inconclusive` and `graded_diff` is None. Means and `graded_diff` use valid
    replicates only. Returns `("intervention-supported", detail)` or `("inconclusive", detail)`.

    `estimand` distinguishes `"leave-one-out"` (`adopted` vs `adopted - component`, testing necessity)
    from `"add-one"` (`parent + component` vs `parent`, testing sufficiency).
    """
    need = max(MIN_ABLATION_REPLICATES, int(min_replicates))
    u_raw = [valid_outcome(x) for x in unablated_scores]
    a_raw = [valid_outcome(x) for x in ablated_scores]
    u = [x for x in u_raw if x is not None]
    a = [x for x in a_raw if x is not None]
    counts = {
        "estimand": estimand,
        "min_replicates": need,
        "valid_unablated": len(u),
        "valid_ablated": len(a),
        "missing_unablated": len(u_raw) - len(u),
        "missing_ablated": len(a_raw) - len(a),
        "unablated_outcomes": u_raw,
        "ablated_outcomes": a_raw,
    }
    if len(u) < need or len(a) < need:
        missing = counts["missing_unablated"] + counts["missing_ablated"]
        return "inconclusive", {
            "reason": (
                f"requires >={need} valid replicates each (got unablated={len(u)}, ablated={len(a)}"
                + (f"; without a valid label: unablated={counts['missing_unablated']}, ablated={counts['missing_ablated']}"
                   if missing else "")
                + ")"
            ),
            "graded_diff": None,
            "delta_threshold": delta,
            "unablated": u,
            "ablated": a,
            **counts,
        }
    mean_u = sum(u) / len(u)
    mean_a = sum(a) / len(a)
    diff = round(mean_u - mean_a, 4)
    all_pos = min(u) > max(a)
    all_neg = max(u) < min(a)
    if (all_pos or all_neg) and abs(diff) >= delta:
        return "intervention-supported", {
            "direction": "positive" if all_pos else "negative",
            "mean_unablated": round(mean_u, 4),
            "mean_ablated": round(mean_a, 4),
            "graded_diff": diff,
            "delta_threshold": delta,
            "unablated": u,
            "ablated": a,
            **counts,
        }
    return "inconclusive", {
        "reason": "replicates did not agree unanimously in direction or |diff| < delta",
        "mean_unablated": round(mean_u, 4),
        "mean_ablated": round(mean_a, 4),
        "graded_diff": diff,
        "delta_threshold": delta,
        "unablated": u,
        "ablated": a,
        **counts,
    }


# ── B-2 intervention rule: leave-one-out ablations and add-one contrasts ────────────────────


def component_key(path: str) -> str:
    """Compatibility export of the shared logical-component definition."""
    return HT.component_key(path)


@dataclass(frozen=True)
class AblationSpec:
    """One component intervention: leave-one-out (`adopted - comp`) or add-one (`base + comp`)."""

    spec_id: str
    component: str
    change: str  # "added" | "modified" | "removed" (relative to the base tree)
    ablated_tree: Mapping[str, str]
    edit_ids: tuple[str, ...] = ()
    paths: tuple[str, ...] = ()
    min_replicates: int = 2
    estimand: str = "leave-one-out"  # "leave-one-out" | "add-one"
    before_component_hash: str = ""
    after_component_hash: str = ""
    reference_tree_hash: str = ""
    intervention_tree_hash: str = ""
    intervention_paths: tuple[str, ...] = ()
    # Paths outside the target component that the contrast also changes (trigger repair adds generic trigger
    # lines to an always-on file when a skill loses or gains its trigger): logged scope, not an error.
    auxiliary_paths: tuple[str, ...] = ()
    # What changed there beyond trigger repair: C11 hook entries left naming the target program, reverted to the
    # base tree's entry for their trigger or dropped (`c11_hooks.repair_hooks_for_programs`; Q2a).
    auxiliary_notes: tuple[Mapping[str, Any], ...] = ()
    validation_errors: tuple[str, ...] = ()
    changed_lines: int = 0  # size of the component's change (added + removed lines): the cap tests the largest

    def to_dict(self) -> dict[str, Any]:
        return {
            "spec_id": self.spec_id,
            "component": self.component,
            "change": self.change,
            "estimand": self.estimand,
            "edit_ids": list(self.edit_ids),
            "paths": list(self.paths),
            "min_replicates": self.min_replicates,
            "ablated_tree_files": sorted(self.ablated_tree),
            "before_component_hash": self.before_component_hash,
            "after_component_hash": self.after_component_hash,
            "reference_tree_hash": self.reference_tree_hash,
            "intervention_tree_hash": self.intervention_tree_hash,
            "intervention_paths": list(self.intervention_paths),
            "auxiliary_paths": list(self.auxiliary_paths),
            "auxiliary_notes": [dict(n) for n in self.auxiliary_notes],
            "validation_errors": list(self.validation_errors),
            "changed_lines": self.changed_lines,
        }


def _collect_edits_and_paths(
    adopted_tree: Mapping[str, str],
    base_tree: Mapping[str, str],
    rows: Sequence[Any],
    interventions: Sequence[InterventionRecord],
) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    records = {i.intervention_id: i for i in interventions}
    edits_by_comp: dict[str, list[str]] = {}
    for r in rows:
        if isinstance(r, InterventionRecord):
            eid, itv = r.intervention_id, r
        elif isinstance(r, Mapping):
            eid = str(r.get("edit_id") or r.get("intervention_id") or "")
            itv = records.get(eid)
        else:
            eid = str(getattr(r, "edit_id", "") or "")
            itv = records.get(eid)
        if itv is None:
            continue
        comp = component_key(itv.component)
        if (eid and comp and itv.before_component_hash and itv.after_component_hash
                and itv.before_component_hash == HT.component_content_hash(base_tree, comp)
                and itv.after_component_hash == HT.component_content_hash(adopted_tree, comp)):
            edits_by_comp.setdefault(comp, []).append(eid)

    paths_by_comp: dict[str, list[str]] = {}
    for path in sorted(set(adopted_tree) | set(base_tree)):
        if adopted_tree.get(path) != base_tree.get(path):
            paths_by_comp.setdefault(component_key(path), []).append(path)
    return edits_by_comp, paths_by_comp


def selected_intervention_report(
    task_id: str, adopted_tree: Mapping[str, str], base_tree: Mapping[str, str], *,
    supporting_pointers: Sequence[str] = (),
) -> tuple[ContrastReport, list[InterventionRecord]]:
    """New post-selection rows describe the EXACT selected diffs, never an earlier editor's proposal.

    No model hypothesis is inherited. Intervention results may label these rows later; the reflector
    gets the actual selected diff and its content-bound contrast. Caller supplies settled DEV pointers
    only after selection, never as input to pre-selection B1 or editors.
    """
    raw, _ = HT.extract_interventions_and_facts(
        task_id=task_id, round_index=0, editor="SELECTED", base_tree=dict(base_tree),
        candidate_tree=dict(adopted_tree), source_fingerprint="", cited_pointers=supporting_pointers,
    )
    grouped: dict[str, list[InterventionRecord]] = {}
    for itv in raw:
        grouped.setdefault(component_key(itv.component), []).append(itv)
    interventions, rows = [], []
    for comp, items in sorted(grouped.items()):
        before, after = HT.component_content_hash(base_tree, comp), HT.component_content_hash(adopted_tree, comp)
        eid = "int:" + task_id + ":selected:" + sha256_text(before + after)[:20]
        diff = "\n".join(i.diff_text for i in items)
        kind = "task-fact" if all(i.kind == "task-fact" for i in items) else "procedure"
        interventions.append(InterventionRecord(eid, task_id, 0, "SELECTED", comp, diff, kind,
                                                tuple(supporting_pointers), before, after))
        rows.append(AttributionRow(
            edit_id=eid, observed_fact=f"Selected component `{comp}` changed from {before} to {after}.",
            mechanism_hypothesis="", outcome_association="Not inferred from selection.",
            intervention_evidence=None, label="confounded", confidence=0.0,
            supporting_pointers=tuple(supporting_pointers),
        ))
    return ContrastReport("selected:" + task_id, task_id, edit_rows=tuple(rows),
                          analyzer_version="selected-content-v1"), interventions


def _intervention_metadata(
    tree: dict[str, str], reference: Mapping[str, str], comp: str, *,
    expected_component_hash: str, allow_subagents: bool, fallback: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Preflight exactly what the substrate would deliver, including logged trigger repair.

    A program and the C11 hook entries naming it are one component (Q2a): when the contrast leaves a hook entry
    naming a program that is gone or no longer accepts the trigger, the entry is reverted to `fallback`'s (the base
    tree's) entry for that trigger, else dropped, so the tree stays valid; the policy file is then an auxiliary
    path and the repair an auxiliary note. The policy file's own contrast is never repaired.

    Dependencies that cannot be separated as a valid component contrast are explicitly untestable;
    they are not paid rollouts, failures, or evidence of harm.
    """
    from .c11_hooks import TREE_C11_HOOKS_REL, repair_hooks_for_programs

    HT.autotrigger(HT.EVOH_B_SURFACE, tree)
    notes = [] if comp == TREE_C11_HOOKS_REL else repair_hooks_for_programs(tree, fallback=fallback)
    errors = []
    try:
        HT.validate_tree(HT.EVOH_B_SURFACE, tree, allow_subagents=allow_subagents)
    except ValueError as exc:
        errors.append(str(exc))
    if HT.component_content_hash(tree, comp) == HT.component_content_hash(reference, comp):
        errors.append("normalization leaves the target component unchanged (no intervention)")
    if HT.component_content_hash(tree, comp) != expected_component_hash:
        errors.append("normalization changed the intended target component; cannot isolate this contrast")
    changed = tuple(p for p in sorted(set(tree) | set(reference)) if tree.get(p) != reference.get(p))
    return {"reference_tree_hash": HT.tree_fingerprint(dict(reference)),
            "intervention_tree_hash": HT.tree_fingerprint(tree), "intervention_paths": changed,
            "auxiliary_paths": tuple(p for p in changed if component_key(p) != comp),
            "auxiliary_notes": tuple(notes),
            "validation_errors": tuple(errors)}


def _changed_lines(adopted_tree: Mapping[str, str], base_tree: Mapping[str, str], paths: Sequence[str]) -> int:
    """Added plus removed lines of one component's change (its size, for ordering under the component cap)."""
    import difflib

    n = 0
    for p in paths:
        a, b = str(adopted_tree.get(p, "")).splitlines(), str(base_tree.get(p, "")).splitlines()
        n += sum(1 for ln in difflib.unified_diff(b, a, lineterm="", n=0)
                 if ln[:1] in "+-" and not ln.startswith(("+++", "---")))
    return n


def plan_component_ablations(
    adopted_tree: Mapping[str, str],
    base_tree: Mapping[str, str],
    rows: Sequence[Any],
    *,
    interventions: Sequence[InterventionRecord] = (),
    max_specs: int | None = None,
    min_replicates: int = 2,
    allow_subagents: bool = True,
) -> list[AblationSpec]:
    """Plan leave-one-out ablations of every adopted component (B-2 intervention rule).

    Each spec reverts ONE component (a skill/subagent/program directory or a single file) of the
    adopted tree to its base content (removing it when the base lacks it). `rows` may be
    `AttributionRow`s (linked to components through `interventions`), `InterventionRecord`s, or
    mappings with `edit_id`/`intervention_id` and `component`. Components with linked rows come
    first. The runner executes >= `min_replicates` rollouts per spec, plus unablated replicates,
    and calls `apply_ablation_results`.
    """
    edits_by_comp, paths_by_comp = _collect_edits_and_paths(adopted_tree, base_tree, rows, interventions)
    specs: list[AblationSpec] = []
    for comp, paths in paths_by_comp.items():
        ablated = dict(adopted_tree)
        for path in paths:
            if path in base_tree:
                ablated[path] = base_tree[path]
            else:
                ablated.pop(path, None)
        in_adopted = any(p in adopted_tree for p in paths)
        in_base = any(p in base_tree for p in paths)
        change = "modified" if (in_adopted and in_base) else ("added" if in_adopted else "removed")
        metadata = _intervention_metadata(ablated, adopted_tree, comp,
                                          expected_component_hash=HT.component_content_hash(base_tree, comp),
                                          allow_subagents=allow_subagents, fallback=base_tree)
        sid = "abl:" + sha256_text(
            f"{HT.component_content_hash(base_tree, comp)}:{HT.component_content_hash(adopted_tree, comp)}:"
            f"{metadata['reference_tree_hash']}:{metadata['intervention_tree_hash']}"
        )[:20]
        specs.append(
            AblationSpec(
                spec_id=sid,
                component=comp,
                change=change,
                ablated_tree=ablated,
                edit_ids=tuple(dict.fromkeys(edits_by_comp.get(comp, []))),
                paths=tuple(paths),
                min_replicates=max(2, int(min_replicates)),
                estimand="leave-one-out",
                before_component_hash=HT.component_content_hash(base_tree, comp),
                after_component_hash=HT.component_content_hash(adopted_tree, comp),
                changed_lines=_changed_lines(adopted_tree, base_tree, paths),
                **metadata,
            )
        )
    # Bound edits first, then the largest changes (the component cap keeps the edits most likely to matter).
    specs.sort(key=lambda sp: (0 if sp.edit_ids else 1, -sp.changed_lines, sp.component))
    return specs[:max_specs] if max_specs is not None else specs


def plan_add_one_contrasts(
    adopted_tree: Mapping[str, str],
    base_tree: Mapping[str, str],
    rows: Sequence[Any],
    *,
    interventions: Sequence[InterventionRecord] = (),
    max_specs: int | None = None,
    min_replicates: int = 2,
    allow_subagents: bool = True,
) -> list[AblationSpec]:
    """Plan add-one contrasts (B-2): `base_tree` plus ONE changed component from `adopted_tree`.

    Used when a multi-component bundle beats the base runs by at least `delta` yet no single
    leave-one-out ablation is supported (redundant components). Each spec tests sufficiency on
    top of `base_tree` and is labelled with `estimand="add-one"` (distinct from leave-one-out).
    """
    edits_by_comp, paths_by_comp = _collect_edits_and_paths(adopted_tree, base_tree, rows, interventions)
    specs: list[AblationSpec] = []
    for comp, paths in paths_by_comp.items():
        single = dict(base_tree)
        for path in paths:
            if path in adopted_tree:
                single[path] = adopted_tree[path]
            else:
                single.pop(path, None)
        in_adopted = any(p in adopted_tree for p in paths)
        in_base = any(p in base_tree for p in paths)
        change = "modified" if (in_adopted and in_base) else ("added" if in_adopted else "removed")
        metadata = _intervention_metadata(single, base_tree, comp,
                                          expected_component_hash=HT.component_content_hash(adopted_tree, comp),
                                          allow_subagents=allow_subagents, fallback=base_tree)
        sid = "add1:" + sha256_text(
            f"{HT.component_content_hash(base_tree, comp)}:{HT.component_content_hash(adopted_tree, comp)}:"
            f"{metadata['reference_tree_hash']}:{metadata['intervention_tree_hash']}"
        )[:20]
        specs.append(
            AblationSpec(
                spec_id=sid,
                component=comp,
                change=change,
                ablated_tree=single,
                edit_ids=tuple(dict.fromkeys(edits_by_comp.get(comp, []))),
                paths=tuple(paths),
                min_replicates=max(2, int(min_replicates)),
                estimand="add-one",
                before_component_hash=HT.component_content_hash(base_tree, comp),
                after_component_hash=HT.component_content_hash(adopted_tree, comp),
                changed_lines=_changed_lines(adopted_tree, base_tree, paths),
                **metadata,
            )
        )
    specs.sort(key=lambda sp: (0 if sp.edit_ids else 1, -sp.changed_lines, sp.component))
    return specs[:max_specs] if max_specs is not None else specs


def apply_ablation_results(
    report: ContrastReport,
    results: Mapping[str, Any],
    *,
    specs: Sequence[AblationSpec] = (),
    delta: float = 0.10,
) -> ContrastReport:
    """Set `intervention_evidence` and labels from executed ablations or add-one contrasts (B-2).

    `results` maps a spec id (or component) to `{"unablated": [...], "ablated": [...]}` graded
    outcomes (None for a replicate without a valid label), optionally with `edit_ids` and
    `estimand`. Each linked row gets the `evaluate_ablation_intervention` verdict, with the
    spec's `min_replicates` valid replicates required on each side: `intervention-supported`
    (every valid replicate agrees in direction and |diff| >= delta; direction positive = the
    component helped) or `inconclusive` (including too few valid replicates). Rows without a
    result are kept.
    """
    spec_by_key: dict[str, AblationSpec] = {}
    for sp in specs:
        spec_by_key[sp.spec_id] = sp
        spec_by_key.setdefault(sp.component, sp)
    verdict_by_edit: dict[str, tuple[str, dict[str, Any]]] = {}
    for key, res in results.items():
        res_map = res if isinstance(res, Mapping) else getattr(res, "__dict__", {})
        sp = spec_by_key.get(str(key))
        edit_ids = tuple(res_map.get("edit_ids") or (sp.edit_ids if sp else ()))
        need = sp.min_replicates if sp else MIN_ABLATION_REPLICATES
        estimand = str(res_map.get("estimand") or (sp.estimand if sp else "leave-one-out"))
        label, detail = evaluate_ablation_intervention(
            res_map.get("unablated") or (), res_map.get("ablated") or (), delta=delta, min_replicates=need,
            estimand=estimand,
        )
        detail = {
            "spec_id": sp.spec_id if sp else str(key),
            "component": sp.component if sp else str(res_map.get("component") or key),
            "estimand": estimand,
            "rule": f"{estimand}, >={detail['min_replicates']} valid replicates each, unanimous direction, |diff| >= delta",
            "label": label,
            **detail,
        }
        if sp is not None and sp.after_component_hash:
            detail.update({k: v for k, v in sp.to_dict().items() if k in (
                "before_component_hash", "after_component_hash", "reference_tree_hash",
                "intervention_tree_hash", "intervention_paths", "auxiliary_paths", "validation_errors", "changed_lines",
            )})
        if sp is not None and sp.validation_errors:
            label = "inconclusive"
            detail.update(label=label, direction="none", graded_diff=None,
                          reason="structurally untestable contrast: " + "; ".join(sp.validation_errors))
        for name in ("unablated_run_ids", "ablated_run_ids", "execution_status"):
            if name in res_map:
                detail[name] = res_map[name]
        if res_map.get("evidence_pointers"):
            detail["evidence_pointers"] = list(res_map["evidence_pointers"])
        for eid in edit_ids:
            verdict_by_edit[eid] = (label, detail)
    rows: list[AttributionRow] = []
    for row in report.edit_rows:
        got = verdict_by_edit.get(row.edit_id)
        if got is None:
            rows.append(row)
            continue
        label, detail = got
        # Preserve an earlier leave-one-out summary when an add-one contrast follows it.
        if detail.get("estimand") == "add-one" and row.intervention_evidence:
            try:
                prior = json.loads(row.intervention_evidence)
                if isinstance(prior, dict) and prior.get("estimand") == "leave-one-out":
                    detail = {**detail, "leave_one_out_prior": prior}
            except ValueError:
                pass
        supported = label == "intervention-supported"
        rows.append(
            AttributionRow(
                edit_id=row.edit_id,
                observed_fact=row.observed_fact,
                mechanism_hypothesis=row.mechanism_hypothesis,
                outcome_association=row.outcome_association,
                intervention_evidence=json.dumps(detail, sort_keys=True),
                label="intervention-supported" if supported else "inconclusive",
                confidence=round(max(row.confidence, 0.8), 4) if supported else round(min(row.confidence, 0.5), 4),
                supporting_pointers=tuple(dict.fromkeys((*row.supporting_pointers, *detail.get("evidence_pointers", ())))),
                contradicting_pointers=row.contradicting_pointers,
                direction=str(detail.get("direction", "none")) if supported else "none",
            )
        )
    suffix = "+add1" if any((r.get("estimand") if isinstance(r, Mapping) else None) == "add-one" for r in results.values()) or any(sp.estimand == "add-one" for sp in specs) else "+ablation"
    ver = report.analyzer_version if report.analyzer_version.endswith(suffix) else report.analyzer_version + suffix
    counts = dict(report.call_counts)
    count_key = "add_one_contrasts" if suffix == "+add1" else "ablations"
    counts[count_key] = len(results)
    return ContrastReport(
        report_id=report.report_id,
        task_id=report.task_id,
        schema=report.schema,
        run_observations=report.run_observations,
        edit_rows=tuple(rows),
        shared_failures=report.shared_failures,
        cross_run_relations=report.cross_run_relations,
        inspected_regions=report.inspected_regions,
        omitted_regions=report.omitted_regions,
        extraction_failures=report.extraction_failures,
        status=report.status,
        analyzer_version=ver,
        root_model=report.root_model,
        sub_model=report.sub_model,
        call_counts=counts,
        pointer_validation=report.pointer_validation,
    )


def validate_and_filter_report(
    report: ContrastReport,
    bundle: EvidenceBundle,
    *,
    strict_v2_labels: bool = False,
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
        direction = _normalize_direction(getattr(row, "direction", None), label=label)
        confidence = _safe_float(row.confidence, 0.5)
        # §2.3 / B-2 rule: NEVER claim `intervention-supported` without qualifying intervention_evidence.
        if label == "intervention-supported" and not row.intervention_evidence:
            label = "association" if (sup_ok or con_ok) else "confounded"
            confidence = min(confidence, 0.65)
        if strict_v2_labels and label not in ALLOWED_B1_V2_LABELS:
            # The sign of `helped`/`hurt` survives as `direction` (B2 filters negative rows).
            label, direction = to_v2_label(
                label,
                has_pointers=bool(sup_ok or con_ok),
                has_intervention=bool(row.intervention_evidence),
                direction=direction,
            )
        # Enforce four-layer discipline:
        # 1. Without intervention_evidence, cap confidence on effect/association claims at 0.75.
        if not row.intervention_evidence and label in ("helped", "hurt", "association") and confidence > 0.75:
            confidence = 0.75
        # 2. A row with ZERO resolvable pointers cannot claim a causal label (`helped`/`hurt`/`intervention-supported`)!
        if not sup_ok and not con_ok and label in ("helped", "hurt", "intervention-supported"):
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
                direction=direction,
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


def _deterministic_edit_rows(
    bundle: EvidenceBundle,
    extracted: Mapping[str, Any],
    *,
    strict_labels: bool = True,
) -> tuple[AttributionRow, ...]:
    """Build four-layer attribution rows from purely deterministic evidence with direction-aware pointers.

    `strict_labels` (default) emits §2.3 labels with an explicit `direction`: a T0 regression or
    forbidden edit is `association`/negative (never `hurt`), no observable delta is `inconclusive`.
    `strict_labels=False` keeps the legacy effect vocabulary (offline benchmark compatibility).
    """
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
            label, direction = ("association" if strict_labels else "hurt"), "negative"
            conf = 0.72 if any_forbidden else 0.62
            hyp = f"Edit to `{itv.component}` coincides with forbidden flag or T0 regression (negative association, not proven harm)."
        elif delta_pass > 0.25 and len(bundle.interventions) == 1:
            label, direction = "association", "positive"
            conf = 0.68 if used_ptrs else 0.52
            hyp = f"Edit to `{itv.component}` may have improved T0 outcome (unablated single-edit association)."
        elif delta_pass > 0.25:
            label, direction = "confounded", "positive"
            conf = 0.45
            hyp = f"Positive T0 association across {len(bundle.interventions)} bundled edits (confounded without ablation)."
        elif abs(delta_pass) < 1e-6 and abs(delta_steps) < 1.0 and not used_ptrs:
            label, direction = ("inconclusive" if strict_labels else "no_effect"), "none"
            conf = 0.58
            hyp = f"No observable T0 delta or component invocation detected for `{itv.component}`."
        else:
            label, direction = "confounded", "none"
            conf = 0.40
            hyp = f"Mixed or confounded signal for `{itv.component}`; ablation required for attribution."
        negative = direction == "negative"

        # Direction-aware pointer classification:
        # - Negative direction: failing candidate signals & error events SUPPORT it; passing signals CONTRADICT it.
        # - Otherwise: component usage + passing candidate signals SUPPORT; failing signals CONTRADICT.
        sup_ptrs: list[str] = list(used_ptrs[:4])
        con_ptrs: list[str] = []
        for rv in matching_cands:
            for sig in bundle.signals_for(rv):
                if negative:
                    if sig.status == SignalStatus.FAILED:
                        sup_ptrs.append(sig.signal_id)
                    elif sig.status == SignalStatus.PASSED:
                        con_ptrs.append(sig.signal_id)
                else:
                    if sig.status == SignalStatus.PASSED:
                        sup_ptrs.append(sig.signal_id)
                    elif sig.status == SignalStatus.FAILED:
                        con_ptrs.append(sig.signal_id)
            if negative:
                tr = bundle.trace_for(rv)
                if tr is not None:
                    for ev in tr.events:
                        if ev.kind == "ERROR":
                            sup_ptrs.append(ev.event_id)
        for rv in base_runs:
            for sig in bundle.signals_for(rv):
                if not negative and sig.status == SignalStatus.FAILED:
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
                direction=direction,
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

    def __init__(self, *, legacy_labels: bool = False) -> None:
        # §2.3 labels by default; `legacy_labels=True` only for legacy effect-vocabulary benchmarks.
        self.legacy_labels = legacy_labels

    def analyze(self, bundle: EvidenceBundle) -> ContrastReport:
        extracted = extract_deterministic_evidence(bundle)
        rows = _deterministic_edit_rows(bundle, extracted, strict_labels=not self.legacy_labels)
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
            analyzer_version="b1-deterministic-diff-v2" + ("-legacy-labels" if self.legacy_labels else ""),
            root_model="none",
            sub_model="none",
            call_counts={"root": 0, "sub": 0},
        )
        return validate_and_filter_report(raw, bundle, strict_v2_labels=not self.legacy_labels)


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
                lbl, conf, dirn = "association", 0.55, "negative"
            elif cand_pass > base_pass + 0.25:
                lbl, conf, dirn = "association", 0.55, "positive"
            else:
                lbl, conf, dirn = "confounded", 0.40, "none"

            hyp = f"Raw T0 feedback only (no trace inspection): base={base_pass:.2f} -> cand={cand_pass:.2f}."
            if self.sub_bridge is not None:
                res = self.sub_bridge.invoke(
                    f"RAW T0 FEEDBACK ONLY (no traces):\n{json.dumps(obs)}\nEDIT={itv.component}\n"
                    'Return JSON: {"mechanism_hypothesis": str, "label": "association|confounded|inconclusive", '
                    '"direction": "positive|negative|none", "confidence": float}',
                    rollout_id=f"{bundle.task_id}-raw",
                )
                sub_calls += 1
                parsed = _parse_json_object(str(res.get("response", "")))
                if parsed:
                    hyp = str(parsed.get("mechanism_hypothesis") or hyp)
                    pl = str(parsed.get("label", lbl))
                    if pl in LEGACY_B1_LABELS or pl in ALLOWED_B1_V2_LABELS:
                        lbl = pl
                        dirn = _normalize_direction(parsed.get("direction"), label=pl)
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
                    direction=dirn,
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
        return validate_and_filter_report(raw, bundle, strict_v2_labels=True)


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
                    '"label": "association|confounded|inconclusive", "direction": "positive|negative|none", '
                    '"confidence": float, "supporting_pointers": [str], "contradicting_pointers": [str]}]}'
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
                        if lbl not in LEGACY_B1_LABELS and lbl not in ALLOWED_B1_V2_LABELS:
                            lbl = "confounded"
                        dirn = _normalize_direction(got.get("direction"), label=lbl)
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
                                direction=dirn,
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
        return validate_and_filter_report(raw, bundle, strict_v2_labels=True)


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
                # B1 v2: the 240-character cut is removed (bounded at 4000 chars, like the adaptive arm).
                run_obs[rv.label] = f"{run_obs[rv.label]} | semantic: {str(parsed['observation'])[:4000]}"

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
                '"label": "association|confounded|inconclusive", "direction": "positive|negative|none", '
                '"confidence": float, "supporting_pointers": [str], "contradicting_pointers": [str]}'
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
            direction = _normalize_direction(parsed.get("direction"), label=label)
            if label not in LEGACY_B1_LABELS and label not in ALLOWED_B1_V2_LABELS:
                label, direction = det.label, det.direction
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
                    direction=direction,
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
        return validate_and_filter_report(raw, bundle, strict_v2_labels=True)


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
        '"label": "association|confounded|inconclusive", "direction": "positive|negative|none", '
        '"confidence": float, "supporting_pointers": [str], "contradicting_pointers": [str]}'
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
# REPL CONTEXT AND OUTPUT CONTRACT (B1 v2)

`context` is a dict:
- `context["change_models"]`: deterministic per-run change models (touched methods, modifiers,
  API deltas, normalized hunks) — diff differences are OBSERVATIONS, not mechanisms.
- `context["agree_disagree"]`: deterministic cross-run agree/disagree table and partial-fix coverage gaps.
- `context["divergences"]`: pairwise LCS trajectory divergence points `(tool, target)` before outcomes differ.
- `context["runs"]`: list of runs with `label`, `run_id`, `ok`, `delivered`, `steps`, `t0_mandatory_passed`,
  `t0_summary`, `forbidden_edit_flags`, `signal_ids`, `deliverable_diff`, `total_events`, and `events`.
- `context["interventions"]`: harness edits (`intervention_id`, `component`, `kind`, `editor`, `round_index`, `diff_text`).
- `context["signals"]`: check results.

Bulk data stays in REPL variables. Interpret divergence points and decisive change-model differences;
do not dump entire files to stdout (stdout is capped at 20,000 chars per turn and omissions are logged).
The REPL is sandboxed: `globals()`, `locals()`, `eval`, `exec`, `compile` and `input` are `None`.
Variables persist across turns.

Budget: up to {max_sub_calls} sub-calls (`llm_query(prompt)` / `llm_query_batched(prompts)`). Prefer batching
`llm_query_batched` over divergence slices. Ask sub-calls for JSON.

Set exactly this when done:

    answer["content"] = json.dumps({
        "run_summaries": {<label>: <JSON string: {"observation": str, "pointers": [event_id, ...]}>},
        "edit_results": [{"edit_id": <intervention_id>,
                          "raw": <JSON string: {"mechanism_hypothesis": str,
                                  "label": "association|confounded|inconclusive|intervention-supported",
                                  "direction": "positive|negative|none",
                                  "confidence": float, "supporting_pointers": [id, ...],
                                  "contradicting_pointers": [id, ...]}>,
                          "error": ""}],
        "sub_errors": [str, ...],
        "inspected_runs": [<label>, ...],
        "omitted_slices": [str, ...],
    })
    answer["ready"] = True

Pointers must be event ids (`ev:...`) or signal ids (`sig:...`) in `context`.
Intervention ids (`int:...`) are never pointers. NEVER use `intervention-supported` without
replicated leave-one-out ablation evidence (>=2 replicates each)."""


def root_contract_text(max_sub_calls: int | None) -> str:
    """The B1 v2 root contract with the ACTUAL configured sub-call budget (default 32)."""
    n = int(max_sub_calls) if max_sub_calls else DEFAULT_B1_SUB_CALLS
    return _RLM_ROOT_CONTRACT.replace("{max_sub_calls}", str(n))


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
        use_bwrap: bool = True,
        exec_timeout_s: float = 180.0,
        max_root_turns: int = 6,
        keep_last_turns: int = 3,
        max_turn_stdout_chars: int = 20_000,
        max_sub_calls_per_analysis: int | None = 32,
        v2_mode: bool = True,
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
        self.keep_last_turns = max(1, int(keep_last_turns))
        self.max_turn_stdout_chars = max(500, int(max_turn_stdout_chars))
        self.max_sub_calls_per_analysis = max_sub_calls_per_analysis
        self.v2_mode = v2_mode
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

    def _log_final_answer(self, rollout_id: str, text: str, parsed: Mapping[str, Any] | None) -> None:
        if self.log_dir is None:
            return
        self.log_dir.mkdir(parents=True, exist_ok=True)
        safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", rollout_id)
        (self.log_dir / f"{safe}.final_answer.json").write_text(
            json.dumps({"text": text, "parsed": parsed}, indent=2, default=str) + "\n", encoding="utf-8"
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
        # B1 v2 deterministic-first layer: change models, agree/disagree table, and LCS divergences.
        change_models = [build_change_model(rv) for rv in bundle.runs]
        agree_disagree = build_agree_disagree_table(change_models)
        divergences: list[dict[str, Any]] = []
        base_runs_b = [rv for rv in bundle.runs if rv.label.startswith("base")]
        other_runs_b = [rv for rv in bundle.runs if not rv.label.startswith("base")]
        def _outcome(rv: RunView) -> bool:
            return rv.t0_mandatory_passed is True

        if base_runs_b and other_runs_b:
            ref_rv = base_runs_b[0]
            ref_tr = bundle.trace_for(ref_rv)
            if ref_tr is not None:
                for rv in other_runs_b[:6]:
                    otr = bundle.trace_for(rv)
                    if otr is not None:
                        divergences.append(
                            find_first_divergence(ref_tr, otr, outcome_a=_outcome(ref_rv), outcome_b=_outcome(rv)).to_dict()
                        )
        elif len(bundle.runs) >= 2:
            tr0 = bundle.trace_for(bundle.runs[0])
            tr1 = bundle.trace_for(bundle.runs[1])
            if tr0 is not None and tr1 is not None:
                divergences.append(
                    find_first_divergence(
                        tr0, tr1, outcome_a=_outcome(bundle.runs[0]), outcome_b=_outcome(bundle.runs[1])
                    ).to_dict()
                )

        repl_ctx = bundle.to_repl_context()
        repl_ctx["change_models"] = [cm.to_dict() for cm in change_models]
        repl_ctx["agree_disagree"] = agree_disagree.to_dict()
        repl_ctx["divergences"] = divergences
        root_calls = 0
        extraction_failures: list[str] = []
        turn_errors: list[str] = []
        turn_omissions: list[str] = []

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
                contract = root_contract_text(self.max_sub_calls_per_analysis or scoped_sub.max_sub_calls)
                history_verbatim: list[str] = []
                history_summaries: list[str] = []
                header_line = (
                    f"Context loaded: task={bundle.task_id}, runs={[r['label'] for r in repl_ctx['runs']]}, "
                    f"interventions={[i['intervention_id'] for i in repl_ctx['interventions']]}, "
                    f"disagreements={len(agree_disagree.disagreements)}, divergences={len(divergences)}, "
                    f"sub_call_budget={self.max_sub_calls_per_analysis or scoped_sub.max_sub_calls}, "
                    f"async_llm_query={is_async}."
                )
                final_answer_text: str | None = None
                cut_offs = 0
                for turn in range(1, self.max_root_turns + 1):
                    # B1 v2 C12-style history budget: structured summary of earlier turns + last N turns verbatim.
                    earlier = history_summaries[: max(0, len(history_verbatim) - self.keep_last_turns)]
                    recent = history_verbatim[-self.keep_last_turns :]
                    hist_parts = [header_line]
                    if earlier:
                        hist_parts.append("Earlier turns summary:\n" + "\n".join(f"  - {s}" for s in earlier))
                    hist_parts.extend(recent)
                    root_prompt = (
                        f"{notes}\n\n{contract}\n\n# ROOT TURN {turn}/{self.max_root_turns} "
                        f"(sub_calls used: {scoped_sub.call_count}/{scoped_sub.max_sub_calls})\n"
                        + "\n".join(hist_parts)
                        + "\nEmit a single ```repl``` Python block that inspects `context`, calls "
                        + ("`await llm_query(...)`" if is_async else "`llm_query(...)` / `llm_query_batched(...)`")
                        + " on divergence slices, and sets `answer['content'] = json.dumps({...}); "
                        "answer['ready'] = True` when finished. Finish by the last turn even if "
                        "some slices were skipped (list them in `omitted_slices`). Each reply has an output "
                        "limit (reasoning included); a block cut off before its closing fence is not run, so "
                        "keep blocks short."
                        + (
                            "\nTHIS IS THE LAST TURN. Emit a SHORT block that only assembles `answer['content']` "
                            "from variables you already computed (no new analysis, no sub-calls) and sets "
                            "`answer['ready'] = True`; list anything unfinished in `omitted_slices`."
                            if turn == self.max_root_turns
                            else "\nOne turn remains after this one: if the analysis is done, set `answer` now."
                            if turn == self.max_root_turns - 1
                            else ""
                        )
                    )
                    r_res = scoped_root.invoke(root_prompt, rollout_id=f"{rollout_id}-root")
                    root_calls += 1
                    if "error" in r_res and r_res["error"]:
                        extraction_failures.append(f"root_turn_{turn}:{r_res['error']}")
                        self._log_turn(rollout_id, turn, {"turn": turn, "root_error": r_res["error"]})
                        break
                    resp_text = str(r_res.get("response", ""))
                    code, block_closed = extract_repl_code(resp_text)
                    if not code.strip():
                        # Tier A11: never execute replies without a code fence.
                        turn_errors.append(f"repl_turn_{turn}:no_code_fence")
                        self._log_turn(rollout_id, turn, {"turn": turn, "root_response": resp_text, "code_block_found": False})
                        history_verbatim.append(f"Turn {turn} ERROR: no ```repl``` code fence found; reply with a ```repl``` block.")
                        history_summaries.append(f"Turn {turn}: missing code fence (not executed)")
                        continue
                    if reply_cut_off(code, block_closed):
                        cut_offs += 1
                        turn_errors.append(f"repl_turn_{turn}:reply_cut_off_at_output_limit")
                        self._log_turn(rollout_id, turn, {"turn": turn, "root_response": resp_text,
                                                          "code_block_found": False, "cut_off": True,
                                                          "exec_ok": None, "final_answer_set": False,
                                                          "sub_calls_so_far": scoped_sub.call_count})
                        history_verbatim.append(
                            f"Turn {turn} NOT RUN: your reply reached the output limit before the ```repl``` block "
                            "closed, so none of it ran. Send a shorter block; variables from earlier turns persist."
                        )
                        history_summaries.append(f"Turn {turn}: reply cut off at the output limit (not run)")
                        continue
                    exec_res = runtime.execute(code)
                    failed = _exec_failed(exec_res)
                    stdout_full = exec_res.stdout or ""
                    stdout_shown = stdout_full[: self.max_turn_stdout_chars]
                    if len(stdout_full) > self.max_turn_stdout_chars:
                        omitted_n = len(stdout_full) - self.max_turn_stdout_chars
                        turn_omissions.append(f"root_turn_{turn}:stdout_omitted={omitted_n}_chars")
                        stdout_shown += f"\n...[truncated {omitted_n} stdout chars]"
                    self._log_turn(
                        rollout_id,
                        turn,
                        {
                            "turn": turn,
                            "root_response": resp_text,
                            "code_block_found": block_closed,
                            "exec_ok": exec_res.ok,
                            "exec_failed": failed,
                            "stdout": stdout_shown,
                            "stderr": (exec_res.stderr or "")[: self.max_turn_stdout_chars],
                            "error": exec_res.error,
                            "locals": list(exec_res.locals_keys[:50]),
                            "final_answer_set": bool(exec_res.final_answer),
                            "sub_calls_so_far": scoped_sub.call_count,
                        },
                    )
                    if failed:
                        err = (exec_res.error or exec_res.stderr or "").strip()
                        history_verbatim.append(
                            f"Turn {turn} ERROR (your code did not run to completion; variables set before the "
                            f"error persist): {err[-1200:]} | stdout: {stdout_shown[:2000]}"
                        )
                        history_summaries.append(f"Turn {turn}: ERROR {err[-120:]}")
                        turn_errors.append(f"repl_turn_{turn}:{err[-160:]}")
                    else:
                        history_verbatim.append(
                            f"Turn {turn} stdout ({len(stdout_full)} chars):\n{stdout_shown}\n"
                            f"vars={list(exec_res.locals_keys[:20])}"
                        )
                        history_summaries.append(
                            f"Turn {turn}: ok ({len(stdout_full)} stdout chars, sub_calls={scoped_sub.call_count}, "
                            f"vars={list(exec_res.locals_keys[:8])})"
                        )
                    if exec_res.final_answer:
                        final_answer_text = exec_res.final_answer
                        break
                if final_answer_text:
                    parsed = _parse_json_object(final_answer_text)
                    # The root's answer before validation, so effect claims the filter downgrades stay auditable.
                    self._log_final_answer(rollout_id, final_answer_text, parsed)
                    if parsed is not None:
                        payload = parsed
                    else:
                        extraction_failures.append("repl_final_answer_unparseable")
                else:
                    extraction_failures.append("repl_no_final_answer_within_root_turns")
                if cut_offs:
                    turn_omissions.append(f"root_replies_cut_off={cut_offs}")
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
        sub_errors = [str(err) for err in payload.get("sub_errors", ())]

        run_obs = dict(extracted["run_observations"])
        for lbl, raw_summary in dict(payload.get("run_summaries", {})).items():
            parsed_s = _parse_json_object(str(raw_summary))
            if parsed_s and parsed_s.get("observation"):
                # B1 v2: 240-char semantic output cut removed (bounded safely at 4000 chars).
                run_obs[lbl] = f"{run_obs.get(lbl, '')} | rlm: {str(parsed_s['observation'])[:4000]}".strip(" |")

        edit_by_id = {str(item.get("edit_id")): item for item in payload.get("edit_results", ())}
        final_rows: list[AttributionRow] = []
        valid_labels = ALLOWED_B1_V2_LABELS if self.v2_mode else frozenset({"helped", "hurt", "no_effect", "association", "confounded"})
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
            direction = _normalize_direction(parsed.get("direction"), label=label)
            # Do NOT overwrite Layer 1 deterministic observed_fact; do NOT silently inherit pointers.
            sup = tuple(str(p) for p in parsed.get("supporting_pointers", ()))
            con = tuple(str(p) for p in parsed.get("contradicting_pointers", ()))
            if label not in valid_labels:
                if self.v2_mode and label in LEGACY_B1_LABELS:
                    label, direction = to_v2_label(
                        label, has_pointers=bool(sup or con), has_intervention=False, direction=direction
                    )
                else:
                    label = "confounded" if self.v2_mode else det.label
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
                    direction=direction,
                )
            )

        # A failed sub-call (e.g. a slice answer that is not JSON) makes the report incomplete only when the root's
        # answer then lacks a run summary or an edit result; otherwise it is a recovered omission (2026-12-11).
        summarized = {str(lbl) for lbl, raw in dict(payload.get("run_summaries", {})).items()
                      if (_parse_json_object(str(raw)) or {}).get("observation")}
        answered = {str(i.get("edit_id")) for i in payload.get("edit_results", ())
                    if not i.get("error") and _parse_json_object(str(i.get("raw", "")))}
        covered = (bool(payload) and all(rv.label in summarized for rv in bundle.runs)
                   and all(itv.intervention_id in answered for itv in bundle.interventions))
        if sub_errors and covered:
            turn_omissions.append(f"sub_errors_recovered={len(sub_errors)}")
        else:
            extraction_failures.extend(sub_errors)

        inspected_runs = [str(r) for r in payload.get("inspected_runs", ())]
        all_run_labels = [rv.label for rv in bundle.runs]
        omitted_regions = [f"run:{lbl}:skipped_clean_base" for lbl in all_run_labels if lbl not in inspected_runs]
        omitted_regions.extend(str(x) for x in payload.get("omitted_slices", ()))
        omitted_regions.extend(turn_omissions)
        notes_digest = hashlib.sha256(self._program_notes_text().encode("utf-8")).hexdigest()[:8]
        mode_tag = "adaptive" if root_calls > 0 else "scripted"
        digest = sha256_text(f"rlm:{self.runtime_backend}:{bundle.task_id}:{bundle.stage_tag}:{sub_calls}")[:10]

        cross_rels = list(extracted["cross_run_relations"])
        for d in agree_disagree.disagreements[:6]:
            cross_rels.append(f"change_model[{d['kind']}]: {d['target']}")

        raw = ContrastReport(
            report_id=f"cr:{bundle.task_id}:rlm:{digest}",
            task_id=bundle.task_id,
            run_observations=run_obs,
            edit_rows=tuple(final_rows),
            shared_failures=extracted["shared_failures"],
            cross_run_relations=tuple(cross_rels),
            inspected_regions=tuple(f"run:{lbl}" for lbl in inspected_runs) or tuple(f"run:{l}" for l in all_run_labels),
            omitted_regions=tuple(omitted_regions),
            extraction_failures=tuple(extraction_failures),
            status="complete" if not extraction_failures else "incomplete",
            analyzer_version=f"b1-v2-rlm-{self.runtime_backend}-{mode_tag}-notes-{notes_digest}",
            root_model=self.root_model.canonical if root_calls > 0 else "scripted-program",
            sub_model=self.sub_bridge.model.canonical,
            call_counts={"root": root_calls, "sub": sub_calls, "turn_errors": len(turn_errors), "sub_errors": len(sub_errors)},
        )
        return validate_and_filter_report(raw, bundle, strict_v2_labels=self.v2_mode)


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

"""Option D: Locally In-Distribution (LID) Telemetry & Drift Diagnostics (§9.7).

Phase 3 hardening:
- `analyze_input_composition` handles ALL 4 wire formats cleanly:
  1. OpenAI Chat Completions (`messages[]` with `system`/`developer`, `tool_calls`, `tool`),
  2. OpenAI Responses API (`instructions`, `input[]` including `function_call_output.output`),
  3. Anthropic Messages API (top-level `system` string/blocks, `tool_result` content blocks),
  4. Truncated JSON bodies (`bodyTruncated=True`) via regex/heuristic fallback + `bodyTotalBytes`
     accounting instead of returning silent zeros.
- `trace_to_root_action_text` includes `OBSERVATION` events (matching harness-cg trajectory text)
  without truncating events down to 300 chars.
- `token_containment` matches harness-cg `simlib/metrics.py` (`0.0` on empty eval set).
- `assess_lid_status` filters reference traces to successful runs (`successful_only=True`) and
  enforces harness-cg App. D.2's dual condition (similarity + sub-call reliability).
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import json
import re
from typing import Any, Mapping, Sequence

from .projection import ProjectedTrace
from .rlm_runtime import SubCallRecord


_TOK_RE = re.compile(r"[A-Za-z_]\w+|\d+|[^\sA-Za-z0-9_]")


def simlib_tokenize(text: str, *, lower: bool = True) -> list[str]:
    """Exact tokenizer from harness-cg `simlib/metrics.py`."""
    if lower:
        text = text.lower()
    return _TOK_RE.findall(text)


def weighted_jaccard_similarity(tokens_a: Sequence[str], tokens_b: Sequence[str]) -> float:
    """Exact multiset (Ruzicka) Weighted Jaccard: `sum(min(cA, cB)) / sum(max(cA, cB))`."""
    if not tokens_a and not tokens_b:
        return 1.0
    if not tokens_a or not tokens_b:
        return 0.0
    ca, cb = Counter(tokens_a), Counter(tokens_b)
    inter = sum((ca & cb).values())
    union = sum((ca | cb).values())
    return (inter / union) if union else 0.0


def token_containment(eval_tokens: Sequence[str], ref_tokens: Sequence[str]) -> float:
    """Fraction of eval's unique tokens appearing in reference: `|A ∩ B| / |A|` (0.0 when A is empty, matching simlib)."""
    sa, sb = set(eval_tokens), set(ref_tokens)
    if not sa:
        return 0.0
    return len(sa & sb) / len(sa)


def trace_to_root_action_text(trace: ProjectedTrace, *, max_obs_chars: int = 2000) -> str:
    """Serialize a `ProjectedTrace` (ACTION, ASSISTANT, OBSERVATION, ERROR) into LID token stream."""
    parts: list[str] = []
    for ev in trace.events:
        if ev.kind == "ACTION":
            args = json.dumps(ev.payload.get("input"), ensure_ascii=False, sort_keys=True)
            parts.append(f"ACTION {ev.tool or ''} {args}")
        elif ev.kind == "OBSERVATION":
            out = str(ev.payload.get("output", ""))[:max_obs_chars]
            parts.append(f"OBSERVATION {ev.tool or ''} {out}")
        elif ev.kind == "ASSISTANT":
            parts.append("ASSISTANT " + str(ev.payload.get("text", "")))
        elif ev.kind == "ERROR":
            parts.append(f"ERROR {ev.tool or 'system'} " + str(ev.payload.get("error", ""))[:400])
    return "\n".join(parts)


@dataclass(frozen=True)
class InputComposition:
    capture_sequence: int
    scaffolding_chars: int
    state_chars: int
    history_chars: int
    bulk_observation_chars: int
    total_chars: int
    body_truncated: bool = False
    unparsed_overflow_bytes: int = 0

    def shares(self) -> dict[str, float]:
        denom = max(1, self.total_chars)
        return {
            "scaffolding": round(self.scaffolding_chars / denom, 4),
            "state": round(self.state_chars / denom, 4),
            "history": round(self.history_chars / denom, 4),
            "bulk_observations": round(self.bulk_observation_chars / denom, 4),
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "capture_sequence": self.capture_sequence,
            "scaffolding_chars": self.scaffolding_chars,
            "state_chars": self.state_chars,
            "history_chars": self.history_chars,
            "bulk_observation_chars": self.bulk_observation_chars,
            "total_chars": self.total_chars,
            "body_truncated": self.body_truncated,
            "unparsed_overflow_bytes": self.unparsed_overflow_bytes,
            "shares": self.shares(),
        }


def _extract_content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict):
                parts.append(
                    str(
                        item.get("text")
                        or item.get("content")
                        or item.get("output")
                        or json.dumps(item, ensure_ascii=False)
                    )
                )
            else:
                parts.append(str(item))
        return "\n".join(parts)
    if content is None:
        return ""
    return json.dumps(content, ensure_ascii=False)


def _fallback_parse_truncated_body(raw_text: str, total_bytes: int) -> tuple[int, int, int, int, int]:
    """Heuristic bucket accounting when `bodyTruncated=True` prevents full JSON parsing."""
    scaffolding = 0
    state = 0
    history = 0
    bulk = 0
    # Estimate tools / system prefix lengths from raw JSON text
    tools_idx = raw_text.find('"tools"')
    msgs_idx = max(raw_text.find('"messages"'), raw_text.find('"input"'))
    if tools_idx != -1 and msgs_idx != -1 and tools_idx < msgs_idx:
        scaffolding += msgs_idx - tools_idx
    if "# Retrieved Experience" in raw_text or "<!-- EVOH-BPE-STATE" in raw_text:
        state += min(4000, len(raw_text) // 8)
    remaining = max(0, len(raw_text) - scaffolding - state)
    # Bulk observations typically dominate truncated bodies (>256 KiB)
    bulk += int(remaining * 0.7)
    history += remaining - bulk
    overflow = max(0, total_bytes - len(raw_text.encode("utf-8")))
    bulk += overflow
    return scaffolding, state, history, bulk, overflow


def analyze_input_composition(
    http_request_capture: Mapping[str, Any],
    *,
    bulk_obs_threshold_chars: int = 800,
) -> InputComposition:
    """Decompose an `evoh-gateway` `http.request` capture across OpenAI Chat, Responses, Anthropic, & truncated bodies."""
    seq = int(http_request_capture.get("sequence", 0))
    body_truncated = bool(http_request_capture.get("bodyTruncated", False))
    body_raw = (
        http_request_capture.get("bodyText")
        or http_request_capture.get("body")
        or http_request_capture.get("bodyPreview")
        or ""
    )
    total_bytes = int(
        http_request_capture.get("bodyTotalBytes")
        or (len(body_raw.encode("utf-8")) if isinstance(body_raw, str) else 0)
    )

    body: dict[str, Any] | None = None
    if isinstance(body_raw, dict):
        body = body_raw
    elif isinstance(body_raw, str) and body_raw.strip().startswith("{"):
        try:
            parsed = json.loads(body_raw)
            if isinstance(parsed, dict):
                body = parsed
        except json.JSONDecodeError:
            body = None

    if body is None:
        if isinstance(body_raw, str) and body_raw:
            scaf, st, hist, bulk, overflow = _fallback_parse_truncated_body(body_raw, total_bytes)
            return InputComposition(
                capture_sequence=seq,
                scaffolding_chars=scaf,
                state_chars=st,
                history_chars=hist,
                bulk_observation_chars=bulk,
                total_chars=scaf + st + hist + bulk,
                body_truncated=body_truncated,
                unparsed_overflow_bytes=overflow,
            )
        return InputComposition(seq, 0, 0, 0, 0, 0, body_truncated=body_truncated)

    scaffolding = 0
    state = 0
    history = 0
    bulk_obs = 0

    if "tools" in body:
        scaffolding += len(json.dumps(body["tools"], ensure_ascii=False))
    if "instructions" in body:
        scaffolding += len(str(body["instructions"]))
    # Anthropic top-level `system` (string or list of text blocks)
    if "system" in body and body["system"] is not None:
        scaffolding += len(_extract_content_text(body["system"]))

    messages = body.get("messages") or body.get("input") or []
    if isinstance(messages, list):
        for msg in messages:
            if not isinstance(msg, dict):
                history += len(str(msg))
                continue
            role = str(msg.get("role", "")).lower()
            mtype = str(msg.get("type", "")).lower()

            # OpenAI Responses API `function_call_output` stores payload in `output`
            if mtype == "function_call_output":
                out_txt = _extract_content_text(msg.get("output"))
                if len(out_txt) >= bulk_obs_threshold_chars:
                    bulk_obs += len(out_txt)
                else:
                    history += len(out_txt)
                continue

            # OpenAI Chat Completions assistant `tool_calls`
            if "tool_calls" in msg and msg["tool_calls"]:
                history += len(json.dumps(msg["tool_calls"], ensure_ascii=False))

            # Anthropic `content` block array with `tool_result` blocks
            raw_content = msg.get("content")
            if isinstance(raw_content, list) and any(
                isinstance(b, dict) and b.get("type") == "tool_result" for b in raw_content
            ):
                for block in raw_content:
                    if isinstance(block, dict) and block.get("type") == "tool_result":
                        tr_txt = _extract_content_text(block.get("content"))
                        if len(tr_txt) >= bulk_obs_threshold_chars:
                            bulk_obs += len(tr_txt)
                        else:
                            history += len(tr_txt)
                    else:
                        history += len(_extract_content_text(block))
                continue

            text = _extract_content_text(raw_content)
            if role in ("system", "developer"):
                scaffolding += len(text)
            elif role == "tool":
                if len(text) >= bulk_obs_threshold_chars:
                    bulk_obs += len(text)
                else:
                    history += len(text)
            elif "# Retrieved Experience" in text or "<!-- EVOH-BPE-STATE" in text:
                state += len(text)
            else:
                if len(text) >= bulk_obs_threshold_chars * 2 and ("```" in text or "[OBSERVATION]" in text):
                    bulk_obs += len(text)
                else:
                    history += len(text)

    total = scaffolding + state + history + bulk_obs
    return InputComposition(
        capture_sequence=seq,
        scaffolding_chars=scaffolding,
        state_chars=state,
        history_chars=history,
        bulk_observation_chars=bulk_obs,
        total_chars=total,
        body_truncated=body_truncated,
        unparsed_overflow_bytes=0,
    )


@dataclass(frozen=True)
class SubCallSpotCheck:
    call_index: int
    rollout_id: str
    passed: bool
    note: str = ""


class SubCallReliabilityTracker:
    """Tracks sub-call execution health and audited spot-check pass rate (§9.7)."""

    def __init__(self) -> None:
        self._records: list[SubCallRecord] = []
        self._spot_checks: list[SubCallSpotCheck] = []

    def add_records(self, records: Sequence[SubCallRecord]) -> None:
        self._records.extend(records)

    def add_spot_check(self, check: SubCallSpotCheck) -> None:
        self._spot_checks.append(check)

    def execution_success_rate(self) -> float | None:
        if not self._records:
            return None
        return round(sum(1 for r in self._records if r.ok) / len(self._records), 4)

    def spot_check_reliability(self) -> float | None:
        if not self._spot_checks:
            return None
        return round(sum(1 for c in self._spot_checks if c.passed) / len(self._spot_checks), 4)

    def summary(self) -> dict[str, Any]:
        return {
            "total_sub_calls": len(self._records),
            "execution_success_rate": self.execution_success_rate(),
            "spot_checks_count": len(self._spot_checks),
            "spot_check_reliability": self.spot_check_reliability(),
        }


@dataclass(frozen=True)
class LIDAssessment:
    run_id: str
    executor_epoch: str
    nearest_ref_run_id: str | None
    nearest_weighted_jaccard: float
    nearest_token_containment: float
    sub_call_reliability: float
    both_lid_conditions_met: bool
    epoch_drift_detected: bool
    warning: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "executor_epoch": self.executor_epoch,
            "nearest_ref_run_id": self.nearest_ref_run_id,
            "nearest_weighted_jaccard": self.nearest_weighted_jaccard,
            "nearest_token_containment": self.nearest_token_containment,
            "sub_call_reliability": self.sub_call_reliability,
            "both_lid_conditions_met": self.both_lid_conditions_met,
            "epoch_drift_detected": self.epoch_drift_detected,
            "warning": self.warning,
        }


def assess_lid_status(
    *,
    eval_trace: ProjectedTrace,
    eval_epoch: str,
    reference_traces: Sequence[tuple[str, ProjectedTrace] | tuple[str, ProjectedTrace, bool]],
    sub_call_reliability: float,
    similarity_threshold: float = 0.45,
    sub_reliability_threshold: float = 0.85,
    successful_refs_only: bool = True,
) -> LIDAssessment:
    """Evaluate BOTH harness-cg LID conditions against successful same-epoch reference traces (§9.7)."""
    eval_tokens = simlib_tokenize(trace_to_root_action_text(eval_trace))

    normalized_refs: list[tuple[str, ProjectedTrace]] = []
    for item in reference_traces:
        if len(item) == 3:
            ep, tr, ok_flag = item
            if successful_refs_only and not ok_flag:
                continue
            normalized_refs.append((ep, tr))
        else:
            ep, tr = item
            normalized_refs.append((ep, tr))

    same_epoch_refs = [(ep, tr) for ep, tr in normalized_refs if ep == eval_epoch]
    epoch_drift = bool(normalized_refs) and not bool(same_epoch_refs)
    pool = same_epoch_refs if same_epoch_refs else normalized_refs

    best_id: str | None = None
    best_wj = 0.0
    best_cont = 0.0
    for _ep, ref_tr in pool:
        ref_tokens = simlib_tokenize(trace_to_root_action_text(ref_tr))
        wj = weighted_jaccard_similarity(eval_tokens, ref_tokens)
        if wj > best_wj or best_id is None:
            best_wj = wj
            best_cont = token_containment(eval_tokens, ref_tokens)
            best_id = ref_tr.run_id

    sim_ok = best_wj >= similarity_threshold
    sub_ok = sub_call_reliability >= sub_reliability_threshold
    both_ok = sim_ok and sub_ok and not epoch_drift

    warnings: list[str] = []
    if sim_ok and not sub_ok:
        warnings.append(
            "high trajectory similarity WITHOUT sub-call reliability is insufficient for LID (harness-cg App. D.2)"
        )
    if epoch_drift:
        warnings.append(f"executor epoch {eval_epoch} has no same-epoch reference traces (drift boundary)")

    return LIDAssessment(
        run_id=eval_trace.run_id,
        executor_epoch=eval_epoch,
        nearest_ref_run_id=best_id,
        nearest_weighted_jaccard=round(best_wj, 4),
        nearest_token_containment=round(best_cont, 4),
        sub_call_reliability=round(sub_call_reliability, 4),
        both_lid_conditions_met=both_ok,
        epoch_drift_detected=epoch_drift,
        warning="; ".join(warnings),
    )

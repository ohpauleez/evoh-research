"""LID (locally in-distribution) measurement and input-composition telemetry (evoh-b D-7; Option D §9.7).

One LID implementation for evoh-b. Following harness-cg (paper App. D.2), both conditions are
measured separately and `lid_satisfied` requires both. Every check is THREE-VALUED: `True` when
measured and passing, `False` when measured and failing, `None` when its inputs are unavailable
(an unavailable measurement is never negative evidence):

**(a) Root and trajectory transfer.** The run's executor tool trajectory is compared with
same-epoch DEV runs using simlib's exact multiset weighted Jaccard (`sum(min)/(|A|+|B|-sum(min))`,
1.0 when both are empty; lowercased `[A-Za-z_]\\w+|\\d+|[^\\sA-Za-z0-9_]` tokens; nearest neighbours by
descending similarity, ties to the earlier reference, `boundary_tie` reported as in
`simlib/weighted_neighbors.py`). Two parts, both required:

- *similarity*: the mean similarity of the `k` nearest **successful** runs (`ReferenceRun.success`
  selects this pool) is at least `LID_MIN_TRAJECTORY_SIMILARITY`; fewer than `k` successful
  neighbours: unavailable;
- *neighbour reward* (harness-cg `neighbor_rewards.py`): the `k` nearest runs with a known reward
  are found WITHOUT looking at reward values, and the run's reward must lie within
  `LID_MAX_NEIGHBOR_REWARD_GAP` of their mean `ReferenceRun.reward`. No run reward, or fewer than
  `k` neighbours with a reward of the same kind: unavailable.

The run's reward and its neighbours' rewards MUST be the same kind. During an active task only an
OBSERVABLE reward may be used (e.g. `observable_t0_reward`: T0 pass, `reward_kind=REWARD_KIND_T0`)
and the neighbours' `ReferenceRun.reward` must then be their observable T0 rewards too; a hidden
outcome of the current task never enters LID. With `reward_kind` given, only references of that
kind are reward neighbours.

**(b) Sub-call success.** Only deterministic oracle checks count (`SubCallOracleCheck.oracle_passed`,
from the kernel oracles of C11 programs: javap, grep, compile, file:line, Java declarations). A
second-model judgment is recorded as `secondary_model_agreement` and reported as *agreement*,
never as correctness. Fewer than `LID_MIN_ORACLE_CHECKS` oracle-checked calls: unavailable.

`lid_satisfied` is False if any condition is False, None if none is False but one is unavailable,
and True only when both are measured and pass (`combine_lid_status`).

LID is a diagnostic. It is never evidence of compositional generalization.

`validate_lid_on_recorded` measures, on recorded Phase 4 runs, whether 3-NN similarity and neighbour
reward predict success (AUC, task-cluster bootstrap); `main` writes it to `work/evoh-b/lid/`.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass
import json
import math
from pathlib import Path
import random
import re
from typing import Any, Iterable, Mapping, Sequence

from .projection import ProjectedTrace
from .rlm_runtime import SubCallRecord


# Thresholds. UNCALIBRATED: chosen as round numbers before any DEV calibration; they are
# diagnostics for editors and B3 features only. Recalibrate on DEV labels before using LID status
# in any decision rule (see `validate_lid_on_recorded`).
LID_K_NEIGHBORS = 3
LID_MIN_TRAJECTORY_SIMILARITY = 0.25
LID_MAX_NEIGHBOR_REWARD_GAP = 0.5
LID_MIN_ORACLE_SUCCESS = 0.80
LID_MIN_ORACLE_CHECKS = 1

_TOK_RE = re.compile(r"[A-Za-z_]\w+|\d+|[^\sA-Za-z0-9_]")


def simlib_tokenize(text: str, *, lower: bool = True) -> list[str]:
    """Exact tokenizer from harness-cg `simlib/metrics.py`."""
    if lower:
        text = text.lower()
    return _TOK_RE.findall(text)


def weighted_jaccard_similarity(tokens_a: Sequence[str], tokens_b: Sequence[str]) -> float:
    """Exact multiset (Ruzicka) weighted Jaccard as in simlib: `sum(min) / (|A| + |B| - sum(min))`, 1.0 if both empty."""
    ca, cb = Counter(tokens_a), Counter(tokens_b)
    inter = sum((ca & cb).values())
    union = sum(ca.values()) + sum(cb.values()) - inter
    return (inter / union) if union else 1.0


def token_containment(eval_tokens: Sequence[str], ref_tokens: Sequence[str]) -> float:
    """Fraction of eval's unique tokens appearing in reference: `|A ∩ B| / |A|` (0.0 when A is empty, matching simlib)."""
    sa, sb = set(eval_tokens), set(ref_tokens)
    if not sa:
        return 0.0
    return len(sa & sb) / len(sa)


# --------------------------------------------------------------------------------------------------
# Tool trajectories
# --------------------------------------------------------------------------------------------------


def _compact_input(tool: str, inp: Mapping[str, Any]) -> str:
    name = tool.split(".")[-1].lower()
    if name in ("shell", "bash"):
        return str(inp.get("command") or "")
    if name in ("edit", "write", "multiedit"):
        return f"{inp.get('filePath') or inp.get('path') or ''}"
    if name in ("patch", "apply_patch"):
        return " ".join(re.findall(r"^\*\*\* (?:Add|Update|Delete) File: (.+)$", str(inp.get("patchText") or ""), re.M))
    if name in ("read", "view"):
        return f"{inp.get('filePath') or inp.get('path') or ''}"
    if name in ("grep", "glob", "search"):
        return f"{inp.get('pattern') or ''} {inp.get('path') or inp.get('include') or ''}"
    try:
        return json.dumps(dict(inp), sort_keys=True, default=str)[:300]
    except (TypeError, ValueError):
        return ""


def tool_records_from_stream(lines: Iterable[str]) -> list[dict[str, Any]]:
    """Tool-call records `{tool, status, input, output, metadata}` from OpenCode `stdout.jsonl` lines."""
    out: list[dict[str, Any]] = []
    for line in lines:
        try:
            e = json.loads(line)
        except (json.JSONDecodeError, TypeError):
            continue
        if not isinstance(e, Mapping) or e.get("type") != "tool_use":
            continue
        p = e.get("part") or {}
        st = p.get("state") or {}
        out.append({"tool": str(p.get("tool") or ""), "status": str(st.get("status") or ""), "input": st.get("input") or {},
                    "output": str(st.get("output") or ""), "metadata": st.get("metadata") or {}})
    return out


def tool_trajectory_text(records: Sequence[Mapping[str, Any]]) -> str:
    """The executor's tool trajectory as LID text: one `tool compact-input` line per call (actions only).

    Edit contents and tool outputs are left out so similarity reflects what the executor did (which
    tools, commands and files), not the size of the files it wrote or read.
    """
    lines = []
    for r in records:
        tool = str(r.get("tool") or "")
        inp = r.get("input") if isinstance(r.get("input"), Mapping) else {}
        lines.append(f"{tool.split('.')[-1]} {_compact_input(tool, inp)}".strip())
    return "\n".join(lines)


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



# --------------------------------------------------------------------------------------------------
# D-7 LID: both conditions, one implementation
# --------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class SubCallOracleCheck:
    call_id: str
    program_hash: str
    oracle_kind: str  # "javap" | "grep" | "file_line" | "compile" | "java_relation" | "java_entry_point" | "none"
    oracle_passed: bool | None  # None if no deterministic oracle exists for this call
    secondary_model_agreement: bool | None = None  # agreement only, NEVER correctness


@dataclass(frozen=True)
class ReferenceRun:
    """A same-epoch DEV run that can serve as a neighbour (in time order).

    `success` selects the similarity pool of condition (a) (a settled label of a COMMITTED block).
    `reward` is the value compared with the run's reward in the neighbour-reward part (None when this
    reference has no reward of that kind); it must be the same kind as the run's reward
    (`reward_kind`, e.g. `REWARD_KIND_T0` for the observable T0 pass).
    """

    run_id: str
    epoch_id: str
    task_id: str
    trajectory_text: str
    reward: float | None  # graded or binary reward in [0, 1] of kind `reward_kind`; None: unknown
    success: bool
    reward_kind: str = ""


# Reward kinds for the neighbour-reward part of condition (a).
REWARD_KIND_T0 = "t0_pass"  # observable during the task: T0 mandatory checks passed (1.0) or not (0.0)
REWARD_KIND_HIDDEN = "hidden_outcome"  # settled hidden DEV outcome: offline / committed-block analysis only


def observable_t0_reward(t0_passed: bool | None) -> float | None:
    """The OBSERVABLE reward of a run (`REWARD_KIND_T0`): 1.0 / 0.0 for T0 pass / fail, None when unknown."""
    if t0_passed is None:
        return None
    return 1.0 if t0_passed is True else 0.0


def combine_lid_status(values: Iterable[bool | None]) -> bool | None:
    """Three-valued AND: False if any is False, None if none is False but any is None (or there are
    none), True only when all are True."""
    vals = list(values)
    if any(v is False for v in vals):
        return False
    if not vals or any(v is None for v in vals):
        return None
    return True


class WeightedNeighborIndex:
    """Exact multiset weighted-Jaccard search over token-count postings (simlib `WeightedNeighborIndex`)."""

    def __init__(self) -> None:
        self._postings: dict[str, list[tuple[int, int]]] = {}
        self._lengths: list[int] = []

    def add(self, counts: Counter[str]) -> int:
        doc = len(self._lengths)
        for tok, c in counts.items():
            self._postings.setdefault(tok, []).append((doc, c))
        self._lengths.append(sum(counts.values()))
        return doc

    def __len__(self) -> int:
        return len(self._lengths)

    def similarities(self, counts: Counter[str]) -> list[float]:
        inter = [0] * len(self._lengths)
        for tok, c in counts.items():
            for doc, dc in self._postings.get(tok, ()):
                inter[doc] += c if c < dc else dc
        qlen = sum(counts.values())
        out = []
        for i, n in enumerate(self._lengths):
            union = qlen + n - inter[i]
            out.append(inter[i] / union if union else 1.0)
        return out


def k_nearest(sims: Sequence[float], k: int, allowed: Sequence[int] | None = None) -> tuple[list[int], bool]:
    """Top-k indices by descending similarity, ties to the earlier index; plus simlib's `boundary_tie`."""
    idx = list(allowed) if allowed is not None else list(range(len(sims)))
    order = sorted(idx, key=lambda i: (-sims[i], i))
    top = order[: k + 1]
    tie = len(top) > k and k > 0 and sims[top[k - 1]] == sims[top[k]]
    return top[:k], tie


@dataclass(frozen=True)
class LIDMeasurement:
    """D-7 LID status: (a) trajectory transfer and (b) oracle sub-call success, measured separately.

    Every `condition_*` field and `lid_satisfied` is three-valued: True (measured, passes), False
    (measured, fails) or None (unavailable: its inputs are missing; `unavailable` says which).
    """

    run_id: str
    epoch_id: str
    # Condition (a)
    nearest_dev_run_ids: tuple[str, ...]  # k nearest successful same-epoch runs
    trajectory_similarity_mean: float  # 0.0 when there is no successful neighbour
    condition_a_threshold: float
    condition_a_passed: bool | None
    # Condition (b)
    oracle_checked_calls: int
    oracle_success_rate: float | None
    secondary_agreement_rate: float | None  # recorded separately; never counts as correctness
    condition_b_threshold: float
    condition_b_passed: bool | None
    lid_satisfied: bool | None
    # (a), neighbour-reward part (harness-cg neighbor_rewards.py)
    reward_neighbor_ids: tuple[str, ...] = ()
    neighbor_reward_mean: float | None = None
    run_reward: float | None = None
    neighbor_reward_gap: float | None = None
    max_neighbor_reward_gap: float = LID_MAX_NEIGHBOR_REWARD_GAP
    condition_a_similarity_passed: bool | None = None
    condition_a_reward_passed: bool | None = None
    reward_kind: str | None = None
    unavailable: tuple[str, ...] = ()
    boundary_tie: bool = False
    reference_pool_size: int = 0
    k: int = LID_K_NEIGHBORS
    thresholds_calibrated: bool = False
    claim_note: str = "LID diagnostic only; never used as evidence of compositional generalization."

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def compute_lid_for_run(
    *,
    run_id: str,
    epoch_id: str,
    trajectory_text: str,
    run_reward: float | None,
    reference_runs: Sequence[ReferenceRun],
    subcall_checks: Sequence[SubCallOracleCheck] = (),
    task_id: str | None = None,
    exclude_same_task: bool = True,
    k: int = LID_K_NEIGHBORS,
    min_traj_similarity: float = LID_MIN_TRAJECTORY_SIMILARITY,
    max_neighbor_reward_gap: float = LID_MAX_NEIGHBOR_REWARD_GAP,
    min_oracle_success: float = LID_MIN_ORACLE_SUCCESS,
    min_oracle_checks: int = LID_MIN_ORACLE_CHECKS,
    index: tuple[WeightedNeighborIndex, Sequence[ReferenceRun]] | None = None,
    reward_kind: str | None = None,
) -> LIDMeasurement:
    """Both D-7 LID conditions for one run against same-epoch references (`reference_runs` in time order).

    References from other epochs, the run itself and (by default) the same task are excluded, so
    (a) measures transfer from other tasks rather than replicates of this one. `index` lets a caller
    reuse one prebuilt index over `reference_runs` for many runs.

    `run_reward` is compared with the neighbours' `ReferenceRun.reward`; both must be the same kind.
    With `reward_kind` (e.g. `REWARD_KIND_T0` with `observable_t0_reward(...)` during an active
    task), only references of that `reward_kind` are reward neighbours. References whose reward is
    None are never reward neighbours. Missing inputs make a check unavailable (None), never False:
    no `run_reward`, fewer than `k` (successful / rewarded) neighbours, or fewer than
    `min_oracle_checks` oracle-checked sub-calls.
    """
    if index is None:
        idx = WeightedNeighborIndex()
        for r in reference_runs:
            idx.add(Counter(simlib_tokenize(r.trajectory_text)))
        refs: Sequence[ReferenceRun] = reference_runs
    else:
        idx, refs = index
    if run_reward is not None and not math.isfinite(float(run_reward)):
        run_reward = None
    sims = idx.similarities(Counter(simlib_tokenize(trajectory_text)))
    pool = [i for i, r in enumerate(refs)
            if r.epoch_id == epoch_id and r.run_id != run_id and not (exclude_same_task and task_id is not None and r.task_id == task_id)]
    unavailable: list[str] = []

    succ_pool = [i for i in pool if refs[i].success]
    top_s, tie_s = k_nearest(sims, k, succ_pool)
    sim_mean = round(sum(sims[i] for i in top_s) / len(top_s), 4) if top_s else 0.0
    sim_ok: bool | None
    if len(top_s) < k:
        sim_ok = None
        unavailable.append(f"(a) similarity: {len(top_s)} successful same-epoch neighbour(s), {k} required")
    else:
        sim_ok = sim_mean >= min_traj_similarity

    reward_pool = [i for i in pool if refs[i].reward is not None and (reward_kind is None or refs[i].reward_kind == reward_kind)]
    top_r, tie_r = k_nearest(sims, k, reward_pool)
    nb_reward = round(sum(float(refs[i].reward) for i in top_r) / len(top_r), 4) if top_r else None  # type: ignore[arg-type]
    gap = round(float(run_reward) - nb_reward, 4) if (run_reward is not None and nb_reward is not None) else None
    reward_ok: bool | None
    if run_reward is None:
        reward_ok = None
        unavailable.append("(a) neighbour reward: the run's reward is unavailable")
    elif len(top_r) < k:
        reward_ok = None
        unavailable.append(f"(a) neighbour reward: {len(top_r)} same-epoch neighbour(s) with a "
                           f"{reward_kind or 'known'} reward, {k} required")
    else:
        reward_ok = gap is not None and abs(gap) <= max_neighbor_reward_gap
    cond_a = combine_lid_status((sim_ok, reward_ok))

    oracle_rows = [c for c in subcall_checks if c.oracle_passed is not None]
    oracle_rate = round(sum(1 for c in oracle_rows if c.oracle_passed) / len(oracle_rows), 4) if oracle_rows else None
    agree_rows = [c for c in subcall_checks if c.secondary_model_agreement is not None]
    agree_rate = round(sum(1 for c in agree_rows if c.secondary_model_agreement) / len(agree_rows), 4) if agree_rows else None
    cond_b: bool | None
    if oracle_rate is None or len(oracle_rows) < max(1, int(min_oracle_checks)):
        cond_b = None
        unavailable.append(f"(b) sub-calls: {len(oracle_rows)} oracle-checked sub-call(s), {max(1, int(min_oracle_checks))} required")
    else:
        cond_b = oracle_rate >= min_oracle_success

    return LIDMeasurement(
        run_id=run_id,
        epoch_id=epoch_id,
        nearest_dev_run_ids=tuple(refs[i].run_id for i in top_s),
        trajectory_similarity_mean=sim_mean,
        condition_a_threshold=min_traj_similarity,
        condition_a_passed=cond_a,
        oracle_checked_calls=len(oracle_rows),
        oracle_success_rate=oracle_rate,
        secondary_agreement_rate=agree_rate,
        condition_b_threshold=min_oracle_success,
        condition_b_passed=cond_b,
        lid_satisfied=combine_lid_status((cond_a, cond_b)),
        reward_neighbor_ids=tuple(refs[i].run_id for i in top_r),
        neighbor_reward_mean=nb_reward,
        run_reward=None if run_reward is None else float(run_reward),
        neighbor_reward_gap=gap,
        max_neighbor_reward_gap=max_neighbor_reward_gap,
        condition_a_similarity_passed=sim_ok,
        condition_a_reward_passed=reward_ok,
        reward_kind=reward_kind,
        unavailable=tuple(unavailable),
        boundary_tie=tie_s or tie_r,
        reference_pool_size=len(pool),
        k=k,
    )


def subcall_checks_from_program_calls(program_calls: Sequence[Mapping[str, Any]]) -> list[SubCallOracleCheck]:
    """Condition (b) inputs from the sidecar's persisted `program_calls` records (kernel oracle checks only)."""
    out: list[SubCallOracleCheck] = []
    for call in program_calls:
        for c in call.get("subcall_checks") or ():
            if isinstance(c, Mapping) and c.get("call_id"):
                out.append(SubCallOracleCheck(str(c["call_id"]), str(c.get("program_hash") or call.get("program_hash") or ""),
                                              str(c.get("oracle_kind") or "none"), c.get("oracle_passed"),
                                              c.get("secondary_model_agreement")))
    return out


def measure_lid_status(
    *,
    run_id: str,
    epoch_id: str,
    run_tool_trajectory_text: str,
    successful_dev_trajectories_same_epoch: Mapping[str, str],
    subcall_checks: Sequence[SubCallOracleCheck],
    k_nearest: int = LID_K_NEIGHBORS,
    min_traj_similarity: float = LID_MIN_TRAJECTORY_SIMILARITY,
    min_oracle_success: float = LID_MIN_ORACLE_SUCCESS,
    run_reward: float | None = None,
    other_dev_runs: Mapping[str, tuple[str, float]] | None = None,
) -> LIDMeasurement:
    """Compatibility wrapper over `compute_lid_for_run` (successful references get reward 1.0).

    `other_dev_runs` (`run_id -> (trajectory, reward)`) adds unsuccessful same-epoch references for
    the neighbour-reward part; without `run_reward`, that part (and so condition (a) unless the
    similarity part fails) is unavailable (None).
    """
    refs = [ReferenceRun(rid, epoch_id, rid, txt, 1.0, True) for rid, txt in sorted(successful_dev_trajectories_same_epoch.items())]
    for rid, (txt, rew) in sorted((other_dev_runs or {}).items()):
        refs.append(ReferenceRun(rid, epoch_id, rid, txt, float(rew), float(rew) >= 1.0))
    return compute_lid_for_run(run_id=run_id, epoch_id=epoch_id, trajectory_text=run_tool_trajectory_text,
                               run_reward=run_reward, reference_runs=refs, subcall_checks=subcall_checks,
                               task_id=None, k=k_nearest, min_traj_similarity=min_traj_similarity,
                               min_oracle_success=min_oracle_success)


def _status_text(value: bool | None) -> str:
    return "unavailable" if value is None else str(bool(value))


def render_lid_md(measurements: Sequence[LIDMeasurement], *, validation: Mapping[str, Any] | None = None) -> str:
    """Editor-facing `telemetry/lid.md`: per-run conditions (a) and (b), plus recorded validation."""
    lines = [
        "# LID telemetry (D-7 diagnostics)",
        "",
        "Both conditions are reported separately; LID needs both. (a) trajectory transfer: mean weighted-Jaccard "
        f"similarity of the {LID_K_NEIGHBORS} nearest successful same-epoch DEV runs (other tasks) >= "
        f"{LID_MIN_TRAJECTORY_SIMILARITY}, and the run's reward within {LID_MAX_NEIGHBOR_REWARD_GAP} of its "
        f"{LID_K_NEIGHBORS} nearest neighbours' mean reward of the same kind. (b) sub-call success: deterministic-oracle "
        f"pass rate >= {LID_MIN_ORACLE_SUCCESS}. Second-model judgments are agreement, not correctness. "
        "`unavailable` means the inputs of a check are missing (no reward, too few neighbours, no oracle-checked "
        "sub-calls); it is not a failure.",
        "",
        "Thresholds are UNCALIBRATED. LID is never evidence of compositional generalization.",
        "",
    ]
    if validation:
        s = validation.get("summary") or {}
        lines += ["## Recorded validation", ""]
        for key in ("n_runs", "n_tasks", "success_rate"):
            if key in s:
                lines.append(f"- {key}: {s[key]}")
        for name, row in (validation.get("predictors") or {}).items():
            lines.append(f"- AUC of `{name}` for success: {row.get('auc')} (95% task-bootstrap {row.get('ci95')})")
        lines.append("")
    if not measurements:
        lines.append("No LID measurements recorded in this epoch yet.")
        return "\n".join(lines) + "\n"
    lines += ["## Runs", "", "| run | epoch | (a) sim | (a) reward gap | (a) | (b) oracle rate (n) | (b) | agreement | LID |",
              "|---|---|---|---|---|---|---|---|---|"]
    for m in measurements:
        gap = "n/a" if m.neighbor_reward_gap is None else f"{m.neighbor_reward_gap:+.2f}"
        rate = "n/a" if m.oracle_success_rate is None else f"{m.oracle_success_rate:.2f}"
        agree = "n/a" if m.secondary_agreement_rate is None else f"{m.secondary_agreement_rate:.2f}"
        lines.append(f"| `{m.run_id}` | {m.epoch_id} | {m.trajectory_similarity_mean:.3f} | {gap} | {_status_text(m.condition_a_passed)} "
                     f"| {rate} ({m.oracle_checked_calls}) | {_status_text(m.condition_b_passed)} | {agree} "
                     f"| {_status_text(m.lid_satisfied)} |")
    unavailable = [(m.run_id, "; ".join(m.unavailable)) for m in measurements if m.unavailable]
    if unavailable:
        lines += ["", "### Unavailable inputs", ""]
        lines += [f"- `{rid}`: {why}" for rid, why in unavailable]
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------------------------------
# Legacy Option D assessment (kept API; same similarity implementation)
# --------------------------------------------------------------------------------------------------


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
        return asdict(self)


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
    """Nearest-reference (k=1) Option D check on projected traces; uses the same weighted-Jaccard index."""
    eval_tokens = simlib_tokenize(trace_to_root_action_text(eval_trace))
    normalized: list[tuple[str, ProjectedTrace]] = []
    for item in reference_traces:
        if len(item) == 3:
            ep, tr, ok_flag = item  # type: ignore[misc]
            if successful_refs_only and not ok_flag:
                continue
            normalized.append((ep, tr))
        else:
            ep, tr = item  # type: ignore[misc]
            normalized.append((ep, tr))
    same_epoch = [(ep, tr) for ep, tr in normalized if ep == eval_epoch]
    epoch_drift = bool(normalized) and not bool(same_epoch)
    pool = same_epoch if same_epoch else normalized
    idx = WeightedNeighborIndex()
    ref_tokens = []
    for _ep, tr in pool:
        toks = simlib_tokenize(trace_to_root_action_text(tr))
        ref_tokens.append(toks)
        idx.add(Counter(toks))
    best_id, best_wj, best_cont = None, 0.0, 0.0
    if pool:
        sims = idx.similarities(Counter(eval_tokens))
        (best,), _tie = k_nearest(sims, 1)
        best_id, best_wj = pool[best][1].run_id, sims[best]
        best_cont = token_containment(eval_tokens, ref_tokens[best])
    sim_ok = best_wj >= similarity_threshold
    sub_ok = sub_call_reliability >= sub_reliability_threshold
    warnings: list[str] = []
    if sim_ok and not sub_ok:
        warnings.append("high trajectory similarity WITHOUT sub-call reliability is insufficient for LID (harness-cg App. D.2)")
    if epoch_drift:
        warnings.append(f"executor epoch {eval_epoch} has no same-epoch reference traces (drift boundary)")
    return LIDAssessment(
        run_id=eval_trace.run_id,
        executor_epoch=eval_epoch,
        nearest_ref_run_id=best_id,
        nearest_weighted_jaccard=round(best_wj, 4),
        nearest_token_containment=round(best_cont, 4),
        sub_call_reliability=round(sub_call_reliability, 4),
        both_lid_conditions_met=sim_ok and sub_ok and not epoch_drift,
        epoch_drift_detected=epoch_drift,
        warning="; ".join(warnings),
    )


# --------------------------------------------------------------------------------------------------
# Validation on recorded Phase 4 runs (read-only)
# --------------------------------------------------------------------------------------------------



def auc(scores: Sequence[float], labels: Sequence[bool]) -> float | None:
    """Mann-Whitney AUC (ties count 1/2); None without both classes."""
    pos = [s for s, y in zip(scores, labels) if y]
    neg = [s for s, y in zip(scores, labels) if not y]
    if not pos or not neg:
        return None
    ranked = sorted((s, i) for i, s in enumerate(scores))
    ranks = [0.0] * len(scores)
    i = 0
    while i < len(ranked):
        j = i
        while j + 1 < len(ranked) and ranked[j + 1][0] == ranked[i][0]:
            j += 1
        for k in range(i, j + 1):
            ranks[ranked[k][1]] = (i + j) / 2 + 1
        i = j + 1
    r_pos = sum(r for r, y in zip(ranks, labels) if y)
    return round((r_pos - len(pos) * (len(pos) + 1) / 2) / (len(pos) * len(neg)), 4)


def _task_bootstrap_auc(rows: Sequence[Mapping[str, Any]], key: str, *, iters: int = 500, seed: int = 13) -> list[float] | None:
    by_task: dict[str, list[Mapping[str, Any]]] = {}
    for r in rows:
        by_task.setdefault(str(r["task_id"]), []).append(r)
    tasks = sorted(by_task)
    rng = random.Random(seed)
    vals: list[float] = []
    for _ in range(iters):
        sample = [r for _ in tasks for r in by_task[tasks[rng.randrange(len(tasks))]]]
        a = auc([float(r[key]) for r in sample], [bool(r["success"]) for r in sample])
        if a is not None:
            vals.append(a)
    if not vals:
        return None
    vals.sort()
    return [round(vals[int(0.025 * (len(vals) - 1))], 4), round(vals[int(0.975 * (len(vals) - 1))], 4)]


def load_recorded_runs(studies_dir: Path, studies: Sequence[str]) -> list[dict[str, Any]]:
    """Recorded runs (read-only) of `<studies_dir>/<study>/progress.jsonl` with outcome, time and tool trajectory text."""
    from .p_studies import study_rows  # local import: p_studies pulls in the stream runner

    runs: list[dict[str, Any]] = []
    for study in studies:
        sdir = Path(studies_dir) / study
        if not (sdir / "progress.jsonl").is_file():
            continue
        for r in study_rows(sdir):
            m = r.get("metrics") or {}
            rd = Path(str(m.get("run_dir") or ""))
            stream = rd / "episode" / "stdout.jsonl"
            if m.get("full_pass") is None or not stream.is_file():
                continue
            records = tool_records_from_stream(stream.read_text(encoding="utf-8", errors="replace").splitlines())
            runs.append({
                "run_id": f"{study}/{m.get('run_id')}", "study": study, "arm": r.get("arm"), "task_id": r["task_id"],
                "time": (float(r.get("task_time") or 0.0), int(r.get("block") or 0), str(m.get("run_id"))),
                # Reward = the T0-gated hidden full pass (binary), the success label itself.
                "success": bool(m["full_pass"]), "reward": 1.0 if m["full_pass"] else 0.0,
                "text": tool_trajectory_text(records), "tool_calls": len(records),
            })
    runs.sort(key=lambda x: x["time"])
    return runs


def validate_lid_on_recorded(
    out_dir: Path | None,
    *,
    studies_dir: Path | None = None,
    studies: Sequence[str] = (),
    epoch_id: str,
    k: int = LID_K_NEIGHBORS,
    runs: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Does 3-NN trajectory similarity predict success on recorded runs of one epoch? (read-only inputs)

    The runs are `studies` under `studies_dir` (or `runs`), all of one executor and infrastructure epoch,
    labelled `epoch_id`. Each run is compared with all other recorded runs of OTHER tasks in that epoch.
    Predictors: mean similarity of the k nearest successful runs (condition (a) similarity), the k nearest runs'
    mean reward (harness-cg neighbour reward), and their difference to the k nearest failed runs. Condition (b)
    needs oracle-checked C11 program sub-calls, which this offline validation does not read: it is reported as
    not measured.
    """
    if runs is None and (studies_dir is None or not studies):
        raise ValueError("validate_lid_on_recorded needs `runs`, or `studies_dir` and `studies`")
    data = list(runs) if runs is not None else load_recorded_runs(Path(studies_dir), studies)  # type: ignore[arg-type]
    refs = [ReferenceRun(r["run_id"], epoch_id, r["task_id"], r["text"], float(r["reward"]), bool(r["success"]), REWARD_KIND_HIDDEN)
            for r in data]
    idx = WeightedNeighborIndex()
    for ref in refs:
        idx.add(Counter(simlib_tokenize(ref.trajectory_text)))
    rows: list[dict[str, Any]] = []
    measurements: list[LIDMeasurement] = []
    for r in data:
        # Offline analysis of settled recorded runs: the run's reward and its neighbours' are both hidden outcomes.
        m = compute_lid_for_run(run_id=r["run_id"], epoch_id=epoch_id, trajectory_text=r["text"], run_reward=float(r["reward"]),
                                reference_runs=refs, task_id=r["task_id"], k=k, index=(idx, refs), reward_kind=REWARD_KIND_HIDDEN)
        sims = idx.similarities(Counter(simlib_tokenize(r["text"])))
        fail_pool = [i for i, ref in enumerate(refs) if ref.task_id != r["task_id"] and ref.run_id != r["run_id"] and not ref.success]
        top_f, _ = k_nearest(sims, k, fail_pool)
        sim_fail = sum(sims[i] for i in top_f) / len(top_f) if top_f else 0.0
        measurements.append(m)
        rows.append({"run_id": r["run_id"], "task_id": r["task_id"], "study": r.get("study"), "arm": r.get("arm"),
                     "success": bool(r["success"]), "sim_success_knn": m.trajectory_similarity_mean,
                     "neighbor_reward": m.neighbor_reward_mean if m.neighbor_reward_mean is not None else 0.0,
                     "sim_success_minus_failed": round(m.trajectory_similarity_mean - sim_fail, 4),
                     "condition_a_passed": m.condition_a_passed, "condition_a_similarity_passed": m.condition_a_similarity_passed,
                     "tool_calls": r.get("tool_calls")})
    labels = [x["success"] for x in rows]
    predictors = {}
    for key in ("sim_success_knn", "neighbor_reward", "sim_success_minus_failed"):
        predictors[key] = {"auc": auc([float(x[key]) for x in rows], labels), "ci95": _task_bootstrap_auc(rows, key)}
    sim_pass = [x for x in rows if x["condition_a_similarity_passed"]]
    summary = {
        "n_runs": len(rows), "n_tasks": len({x["task_id"] for x in rows}), "k": k,
        "success_rate": round(sum(labels) / len(labels), 4) if labels else None,
        "epoch": epoch_id, "studies": list(studies),
        "condition_a_similarity_pass_rate": round(len(sim_pass) / len(rows), 4) if rows else None,
        "success_rate_when_similarity_passes": round(sum(x["success"] for x in sim_pass) / len(sim_pass), 4) if sim_pass else None,
        "condition_b": "not measured: this offline validation reads no oracle-checked C11 program sub-calls",
        "thresholds": {"k": k, "min_traj_similarity": LID_MIN_TRAJECTORY_SIMILARITY,
                       "max_neighbor_reward_gap": LID_MAX_NEIGHBOR_REWARD_GAP, "min_oracle_success": LID_MIN_ORACLE_SUCCESS,
                       "calibrated": False},
        "representation": "executor tool trajectory: one `tool compact-input` line per call (no outputs, no edit contents)",
        "neighbor_pool": "all recorded runs of other tasks in the same epoch (the run's own task excluded)",
    }
    result = {"summary": summary, "predictors": predictors, "rows": rows}
    if out_dir is not None:
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        (out / "lid_validation.json").write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
        (out / "lid.md").write_text(render_lid_md(measurements[-20:], validation=result), encoding="utf-8")
    return result


def main(argv: Sequence[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="python -m core.lid_telemetry")
    sub = ap.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("validate", help="AUC of 3-NN trajectory similarity for success on recorded runs of one epoch")
    v.add_argument("--studies-dir", type=Path, required=True, help="directory of recorded studies (<study>/progress.jsonl)")
    v.add_argument("--study", action="append", required=True, help="study under --studies-dir (repeatable)")
    v.add_argument("--epoch", required=True, help="label of the runs' shared executor and infrastructure epoch")
    v.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    res = validate_lid_on_recorded(a.out, studies_dir=a.studies_dir, studies=a.study, epoch_id=a.epoch)
    print(json.dumps({"summary": res["summary"], "predictors": res["predictors"]}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

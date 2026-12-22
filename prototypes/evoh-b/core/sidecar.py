"""The evoh sidecar: the plugin's link to the Python core (full-p-plan §3.2).

One sidecar process serves one OpenCode location (repository). The plugin starts it lazily and talks
JSON lines over stdio:

    plugin -> sidecar   {"id": 7, "method": "session.render", "params": {...}}
    sidecar -> plugin   {"id": 7, "ok": true, "result": {...}}  |  {"id": 7, "ok": false, "error": {...}}
    sidecar -> plugin   {"call": "c3", "method": "generate", "params": {...}}   (model calls)
    plugin -> sidecar   {"reply": "c3", "ok": true, "result": {"text": ..., "cost": ...}}

Model calls go back through the plugin to a role session's `session.generate`, so OpenCode stays the
single gateway and every call is costed. Fast methods are answered on the reader thread; slow ones
(capture, distillation, rlm_query) run on a small worker pool. Calls for one session are serialized;
a fast call whose session is busy (for example during its rlm_query) waits on a separate pool, so the
reader thread never blocks and keeps delivering model-call replies.

Protocol (version 3, negotiated both ways): the plugin's first line to every new sidecar process is
`hello {"protocol": 3, "plugin": ...}`. The reply carries the sidecar's `protocol` and whether it
accepted the plugin (`pluginAccepted`, `pluginError`). Over stdio, `session.observe` and
`session.capture` are refused (`protocol_mismatch`) until a plugin declared protocol 3, so an older
plugin cannot write events without stable ids. Either side refuses a mismatch with a clear message.

Daily persistence (A2): each change appends one redacted delta to the session's journal
(`core/session_journal.py`); a background worker folds it into `sessions/<id>.json` after
`FLUSH_DELAY_S`, and at capture, unload and shutdown. `RepoData.load_session` reads snapshot + journal,
so a sidecar restart (or a crash) loses nothing that was acknowledged. Controlled runs write the full
snapshot synchronously on every change, as before. The workspace fingerprint is computed at most once
per request.

Failure behaviour (§3.3): the plugin treats any error or timeout as "feature unavailable" for that
call and records the omission; capture fails closed on redaction.

evoh-b (WP-B2):

- **Delivered harness parts.** C11 programs are read from `<directory>/.evoh/programs/<name>/` and the
  declarative policies from `<directory>/.evoh/policies/{c9_coordination,c10_work,c12_budget}.json`,
  once, when the sidecar starts (the executor cannot change them afterwards). Seed programs
  (`policies/programs/`) are used only with the controlled setting `seed_programs: true`.
- **C12.** Every `session.render` reply is capped by `core.call_budget` (state, lessons, program
  listing, always-on system text); each omission is logged to the session's telemetry and
  returned with the per-call composition under `c12`.
- **C11.** `program.run` refuses sessions without `evoh_program`, runs only inside Bubblewrap
  (fails closed otherwise), enforces the program's declared limits through its own ledger, and
  records spend, the program content hash, the result digest and an observed-application event.
- **Controlled settings** (`--forced-json`): `profile` (a profile or a spec such as
  `evoh-views+programs`), `arm`, `capture`, `persist`, `rlm_cap_usd`, `state_placement`,
  `codemode_sources`, `programs` (bool), `seed_programs` (bool), `program_cap_usd` (float),
  `exec_readonly` (bool), `c12` (bool, default true), `c11_hooks` (bool, default true), `c10_active` (bool, set by
  the launcher), `c11_hooks_sha256` (string, set by the launcher), `run_wall_s` (number, set by the launcher),
  `baseline_failing_tests` (list of test ids, set by the launcher), `subcall_envelope` (object),
  `program_sub_model`, `rlm_root_model`, `rlm_sub_model`, `distill_model` (`provider/model#variant`).

R3/R5 (accounting and retrieval):

- **Read-only experience store** (`exec_readonly: true`, always passed by the stream). The store given
  by `--exec-store` is opened without creating, locking or writing any file (block-start state,
  §2.1). No exposure or recall event is written to it: exposures stay in the session record
  (`injected_ids` for the injected block, `exposures` for `evoh_recall`, each `{"query", "ids",
  "at", "via": "recall"}`), which the runner stages per run. Without the setting (legacy), exposure
  events are still appended to the store's `events.jsonl`.
- **Managed retrieval.** Executor-experience lessons (the injected Experience/Memory block and
  `evoh_recall`) come from `ManagedExperienceBank.retrieve_two_phase` over the exec store (BM25
  shortlist, then reranking by heuristic value; values are read once at start-up from
  `heuristic_values.json`, the Beta(1, 1) prior when absent), with the arm's frozen snapshot
  (`--exec-snapshot`) and the same query construction for both paths (first user text for the
  block, the model's query for `evoh_recall`).
- **Randomized lesson inclusion** (P5; forced setting `exec_lesson_inclusion: {"seed": int, "p": number}`,
  `core/lesson_randomization.py`). Every lesson a retrieval returns (block and `evoh_recall`) is shown only if
  its own decision, seeded by the task-level seed and the lesson id, shows it (probability `p`), so every run
  of the task sees the same lesson set. An omitted lesson is dropped before rendering (nothing takes its
  place), so it is never shown, injected or recorded as an exposure. Each applied decision is recorded once
  per lesson and path in the session record: `lesson_inclusion: [{"item_id", "via": "block" | "recall",
  "rank", "shown", "seed", "p"}]`.
- **C12 off switch** (`c12: false`). No caps are applied; the render reply, the telemetry row and the
  session record say "c12 disabled" (`c12.enabled: false`).
- **Sub-call cost journal.** Every model call the sidecar makes through the plugin (C11 program
  sub-calls, `evoh_rlm_query` root/sub calls, distillation) is appended, before the result is used,
  as one JSON line to `<data-root>/repos/<repo-key>/subcalls.jsonl` (`<data-root>` is the plugin's
  `dataRoot` option; the stream uses `<run_dir>/evoh`):

      {"schema": "evoh.subcall/v1", "call_id": str, "at": float (epoch s), "session_id": str | null,
       "kind": "program" | "rlm" | "distill" | "other", "role": str, "model": str,
       "max_output_tokens": int | null, "ok": bool, "cost_usd": float | null, "cost_known": bool,
       "tokens": object | null, "latency_s": float, "error": str | null}

  A failed or timed-out call, or one whose cost the session did not report, has `cost_usd: null`
  and `cost_known: false` (unknown, never $0). `collect_subcall_costs(data_root)` sums a run's
  file(s): known dollars plus the count of unknown-cost calls. The session record also carries a
  running `subcall_costs` tally (`{"calls", "known_usd", "unknown_cost_calls", "by_kind"}`), and
  program records carry `cost_unknown_calls`.

H2 (budget broker):

- **Sub-call envelope** (forced setting `subcall_envelope`, set by the launcher for every run): the
  stream reserved the run's whole executor-side sub-call budget BEFORE the run as one ledger
  reservation (`role="sidecar_envelope"`) and passes it here as
  `{"reservation_id": str, "requests": int, "max_output_tokens": int, "cap_usd": float,
  "wall_seconds": float?, "unknown_allowance_usd": float?, "call_reserve_usd": float?}`. Every model call
  of every kind (program, rlm, distill) is admitted against it BEFORE dispatch: one request, its
  provider output limit (`maxOutputTokens`, required), and `call_reserve_usd` dollars, on top of the
  journaled usage (known dollars, plus `unknown_allowance_usd` per call whose cost was not reported).
  A call that does not fit is never dispatched: it raises `SubcallRefusedError` (programs see an
  `llm_query` error and abstain or fall back; `evoh_rlm_query` ends with `budget_exhausted`) and is
  journaled as `"phase": "refused"`. Usage survives a sidecar restart (rebuilt from the journal).
- **Journal phases.** Each dispatched call writes a `"phase": "dispatch"` row before the call and a
  `"phase": "done"` row after it (same `call_id`); rows carry `envelope_id`. `read_subcalls`
  returns one row per call; a call whose process died mid-call (dispatch row only) is reported
  `orphaned`, failed, cost unknown, charged at its output limit. `collect_subcall_costs` (optionally
  per `envelope_id`) also returns `output_tokens`, `latency_s`, `orphaned_calls` and `refused_calls`.
- **Models from the stream** (forced settings, `provider/model#variant`): `program_sub_model`,
  `rlm_root_model`, `rlm_sub_model`, `distill_model`. Without them the sidecar uses its `distill_model`
  argument, else the daily-lane models (`profiles.daily_model`): the repository's `.evoh/config.toml`
  `[models]`, else the resolved role map (`distill` from the reflector role, the others from their roles).
- **Language profile.** The session's repository profile (`lang_profiles.detect_profile`: `java-maven` for a
  Maven checkout, else `generic` unless configured) sets the default executor-experience scope
  (`evoh/exec/<language>`) and the files and build tools Belief tracks.
- **C11 acceptance.** Program output reaches the executor only when accepted (an abstention, or an
  oracle-verified answer); an oracle-rejected answer is returned as an abstention with an
  `unverified: oracle rejected` diagnostic. Program records carry `accepted`, `executed_ok` and
  `oracle_rejected`, and their `ok` is `accepted` (reliability telemetry counts rejections as failures).

C11 hooks (pre-Stage-B Q2a; policy, triggers and the C10 interaction: `core/c11_hooks.py`):

- **Frozen policy.** In a controlled run, the delivered `.evoh/policies/c11_hooks.json` is read and validated
  (`validate_c11_hooks_policy`, against the delivered programs) once, at start-up, and pinned in the run's
  hooks journal (`c11_hooks.jsonl` in the data root); a restarted sidecar uses the pinned policy, never a file
  the executor could have rewritten. The document must be the launcher's validated tree's: its digest must equal
  the forced `c11_hooks_sha256` ("" when the tree has no policy); otherwise, or without that setting, hooks are
  off (refused, recorded). An invalid policy is refused whole (no hooks; `c11Hooks.errors` in
  `hello` and the session record). The forced setting `c11_hooks: false` disables hooks (programs stay listed).
  The start state's production Java sources are snapshotted at start-up (pinned beside the journal) when a
  `finish_requested` hook is enabled.
- **Triggers.** `session.observe` queues `test_command_failed` when a `compile` or `tests` verification of
  the call failed (inputs: the call's saved full output, else its observed output) and the kernel's parse of that
  log holds a failure that is not a start-state failure (the launcher's `baseline_failing_tests`, from the visible
  T0 baseline; otherwise the trigger is a `baseline_only` skip), and returns
  `hooksPending`; the plugin then calls `session.hooks` (`event: "observed"`) before the next model request.
  The plugin's idle hook calls `session.hooks` (`event: "finish_requested"`) before the session goes idle;
  the kernel derives `class_name`/`method_name` from the production methods the change edited. The finish hook
  runs only with the forced `c10_active: true` (the launcher sets it when C10 is on and the tree's C10 policy is
  valid), else it is skipped (`no_c10_policy`). `session.hooks`
  runs without holding the session lock while a program executes (the lock guards only the bookkeeping).
- **Execution.** A hook runs its program exactly like `evoh_program` (`_execute_program`: same runtime,
  sandbox, limits, ledger, envelope, locality and oracle gating), with its wall time bounded by
  `c11_hooks.hook_timeout_s` (at most 120 s and the episode's remaining `run_wall_s` minus a margin, measured from
  the episode's first model request; too little left is a `no_time` skip); each invocation is journaled before it
  runs (the `max_per_run` cap holds across restarts). Program records carry `invoked_by` (`"executor"` or
  `"hook:<name>"`); hook calls are not executor `applications`.
- **Injection.** Each hook keeps one slot of whole lines, built only from a verified answer and only from values
  the kernel recomputes (`c11_hooks.triage_lines`: new failures only; `finish_lines`: the kernel's relations;
  `pointer_lines`), never the program's own text, an abstention (`no_answer`) or a start-state failure
  (`baseline_only`); the slots form one block (`evoh.c11_hooks`, C12
  section `hooks`, cap `max_injected_chars`) placed after the history in every request while current. With
  C12 off the hook mechanism applies the same cap itself.
- **Records.** `hook_events` (queued, invoked, skipped with reason, completed, withheld, injected, omitted,
  cleared), `hook_slots`, `c11_hooks` (provenance, invocations per hook) and `program_coverage` (executor vs
  hook calls, their sub-calls dispatched / answered, their wall seconds, and the failure records hooks listed,
  showed and left out as start-state failures) in the session record; `c11_hook` telemetry rows.
"""
from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict, dataclass, replace
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import threading
import time
import traceback
from typing import Any, Callable, IO, Mapping
import uuid

from . import session_journal
from .bpe_se import DeclarativePolicies, StatePlacement, VisibilityArm
from .call_budget import BudgetBlock, enforce_block_budget, load_c12_policy
from .config import ConfigError, ModelRef
from .daily import RepoData, _event_time, _read_jsonl, _write_private, capture_session, distill_pending, load_or_create_secret, memory_block, render_card, SECRET_PATH
from .executor_state import ExecutorSession, ExperienceItem, VerbError, profile_source_state
from .experience_bank import ManagedExperienceBank
from .lang_profiles import LangProfile, ProfileError, detect_profile, exec_scope as profile_exec_scope
from .ledger import UNKNOWN_COST_ALLOWANCE_USD, SubcallRefusedError
from .memory_backend import ExplicitStoreBackend, MemoryItem
from .profiles import (
    CONFIG_REL,
    PROGRAM_TOOL,
    Profile,
    RepoConfig,
    SessionSettings,
    daily_model,
    load_repo_config,
    parse_profile_spec,
)
from .programs import PROGRAM_SUB_MIN_OUTPUT_TOKENS  # noqa: F401  (re-exported; defined with the program limits)
from .records import SplitKind

PROTOCOL_VERSION = 3
SIDECAR_VERSION = "evoh-b-sidecar-0.8"
# Methods whose records changed meaning with protocol 3 (stable event ids); refused over stdio until negotiated.
NEGOTIATED_METHODS = frozenset({"session.observe", "session.capture"})
SUBCALL_SCHEMA = "evoh.subcall/v1"
SUBCALLS_FILE = "subcalls.jsonl"
MAX_LINE_BYTES = 8 * 1024 * 1024
SLOW_METHODS = frozenset({"session.capture", "daily.distill", "rlm.query", "program.run", "daily.workflow", "session.hooks"})
# Methods that take the session lock themselves, only around their bookkeeping (a hook's program can run for
# minutes; renders of the same session must not wait behind it).
UNLOCKED_SESSION_METHODS = frozenset({"session.hooks"})
MAX_HOOK_EVENTS = 400
# `ProgramResult` fields never returned to the plugin by `program.run`: the sub-call check rows carry the kernel's
# ground-truth labels and the model's answers (kept in the session's `program_calls` only).
PRIVATE_RESULT_FIELDS = frozenset({"subcall_checks"})
MEMORY_HEADER = "Prior experience in this repository (retrieved, may be outdated; verify before relying on it):"
EXPERIENCE_HEADER = "Experience from earlier tasks (retrieved, may be outdated; verify before relying on it):"
PROGRAMS_HEADER = ("C11 programs: call `evoh_program` with {\"name\": ..., \"args\": {...}}; each returns verified "
                   "path:line pointers or abstains. Input schemas: .evoh/programs/<name>/PROGRAM.md.")
MAX_PROGRAM_RECORDS = 200
DISTILL_MAX_OUTPUT_TOKENS = 8_000
DISTILL_TIMEOUT_S = 180.0
# Dollars an envelope holds for each in-flight call (the call's cost is unknown until it returns).
ENVELOPE_CALL_RESERVE_USD = 0.02
MODEL_SETTING_KEYS = ("program_sub_model", "rlm_root_model", "rlm_sub_model", "distill_model")
# Daily session journal: fold into the snapshot this long after the first unfolded change, or sooner when large.
FLUSH_DELAY_S = 2.0
FLUSH_JOURNAL_BYTES = 512 * 1024
# A render or activity republishes an unchanged active heartbeat at most this often (scheduler TTL: 120 s).
HEARTBEAT_DEBOUNCE_S = 15.0
CAPABILITY_TTL_S = 30.0
# Top-level session fields that only accumulate: a saved entry is never dropped by a later save.
ACCUMULATING_FIELDS = ("notes", "exposures", "injected_ids", "omissions", "c12_omissions", "saved_outputs")
_JOURNAL_CONTAINERS = frozenset({(), ("executor_state",), ("executor_state", "telemetry")})
_NOT_NEGOTIATED = ("this EvoH plugin did not negotiate sidecar protocol {v}; update the plugin (plugin/) and the "
                   "Python core together")
# OpenCode's truncation marker for a tool result: "[... cut (19 KB); full output saved to <path>]".
_SAVED_OUTPUT_MARKER = re.compile(r"full output saved to ([^\n\]]+)\]")
MAX_SAVED_OUTPUTS = 500


class RpcError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def saved_output_paths(params: Mapping[str, Any]) -> list[str]:
    """OpenCode saved-output files one observed tool call produced (its own truncated output).

    From the plugin's `savedOutputs` and the truncation markers in `output`; only absolute paths inside
    OpenCode's saved-output directories count. These, and only these, are what `evoh_rlm_query` (and Code
    Mode `sources.load`) may read from the store OpenCode shares across sessions and repositories.
    """
    from .rlm_tool import _opencode_output_roots

    roots = [r.resolve() for r in _opencode_output_roots()]
    named = [p for p in params.get("savedOutputs") or () if isinstance(p, str)]
    out: list[str] = []
    for text in [*named, *_SAVED_OUTPUT_MARKER.findall(str(params.get("output") or ""))]:
        path = Path(text.strip())
        if not path.is_absolute() or str(path) in out:
            continue
        try:
            resolved = path.resolve()
        except (OSError, RuntimeError):
            continue
        if any(resolved.is_relative_to(r) for r in roots):
            out.append(str(path))
    return out[:16]


def _as_list(value: Any) -> list[Any]:
    """A saved list field; anything else (e.g. a field the redactor dropped) reads as empty."""
    return list(value) if isinstance(value, list) else []


def _call_times(params: Mapping[str, Any]) -> tuple[float | None, float | None]:
    """A tool call's `startedAt`/`endedAt` (ms or s epoch) as epoch seconds; an implausible or
    inverted pair is dropped, so test reports are never attributed to a window the call did not have."""
    def seconds(value: Any) -> float | None:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
            return None
        return _event_time(value)

    start, end = seconds(params.get("startedAt")), seconds(params.get("endedAt"))
    if start is not None and end is not None and end < start:
        return None, None
    return start, end if start is not None else None


def _union_list(prior: Any, current: Any) -> Any:
    """`current`, plus any saved entries it lacks (saved order first); non-lists: `current`."""
    if not isinstance(current, list) or not isinstance(prior, list) or not prior:
        return current
    if current[:len(prior)] == prior:
        return current
    key = lambda v: json.dumps(v, sort_keys=True, default=str)  # noqa: E731
    have = {key(v) for v in current}
    missing = [v for v in prior if key(v) not in have]
    return [*missing, *current] if missing else current


def _normalized(value: Any) -> Any:
    return json.loads(json.dumps(value, default=str))


@dataclass(frozen=True)
class _Unbudgeted:
    """The C12 off switch's render result: blocks unchanged, nothing omitted, the same composition fields."""

    blocks: tuple[dict[str, str], ...]
    omissions: tuple[Any, ...]
    composition: Mapping[str, Any]
    kept_items: Mapping[str, tuple[str, ...]]


def _unbudgeted(blocks: list[BudgetBlock], *, history_chars: int = 0, extra_sections: tuple[str, ...] = ()) -> _Unbudgeted:
    texts = [b.render() for b in blocks]
    by_section: dict[str, int] = {}
    for b, t in zip(blocks, texts):
        by_section[b.section] = by_section.get(b.section, 0) + len(t)
    system_chars = sum(len(t) for b, t in zip(blocks, texts) if b.placement == "system")
    tail_chars = sum(len(t) for b, t in zip(blocks, texts) if b.placement != "system")
    comp = {
        "always_on_chars": system_chars,
        "state_chars": by_section.get("state", 0),
        "lessons_chars": by_section.get("lessons", 0),
        "programs_chars": by_section.get("programs", 0),
        **{f"{s}_chars": by_section.get(s, 0) for s in extra_sections},
        "tail_chars": tail_chars,
        "history_chars": int(history_chars),
        "total_injected_chars": system_chars + tail_chars,
        "compaction_recommended": False,
        "omission_count": 0,
        "omitted_chars": 0,
        "caps": None,
        "c12": "disabled",
    }
    out = tuple({"key": b.key, "text": t, "placement": b.placement} for b, t in zip(blocks, texts) if t)
    return _Unbudgeted(out, (), comp, {b.key: b.items for b in blocks if b.items})


PluginCall = Callable[[str, Mapping[str, Any], float], Mapping[str, Any]]


def _nonneg(raw: Mapping[str, Any], key: str, kind: type, *, default: Any = None) -> Any:
    v = raw.get(key, default)
    if v is None or isinstance(v, bool) or not isinstance(v, (int, float)) or (kind is int and not isinstance(v, int)):
        raise ValueError(f"subcall_envelope.{key} must be a non-negative {kind.__name__}, got {v!r}")
    if v < 0 or (isinstance(v, float) and not math.isfinite(v)):
        raise ValueError(f"subcall_envelope.{key} must be a non-negative {kind.__name__}, got {v!r}")
    return kind(v)


@dataclass
class SubcallEnvelope:
    """A run's executor-side sub-call budget, reserved by the stream before the run (`subcall_envelope`).

    `admit` claims one request, the call's provider output limit and `call_reserve_usd` BEFORE dispatch
    (or names why the call does not fit); `settle` replaces the claim with what the call used. Dollars
    count the known costs plus `unknown_allowance_usd` for each call whose cost was not reported, as the
    stream's spend guard does. Not thread-safe by itself: the sidecar serializes it under one lock.
    """

    envelope_id: str
    requests: int
    max_output_tokens: int
    cap_usd: float
    wall_seconds: float | None = None
    unknown_allowance_usd: float = UNKNOWN_COST_ALLOWANCE_USD
    call_reserve_usd: float = ENVELOPE_CALL_RESERVE_USD
    used_requests: int = 0
    used_output_tokens: int = 0
    known_usd: float = 0.0
    unknown_cost_calls: int = 0
    inflight_usd: float = 0.0
    refused: int = 0

    @classmethod
    def from_setting(cls, raw: Any) -> "SubcallEnvelope":
        if not isinstance(raw, Mapping):
            raise ValueError(f"forced setting 'subcall_envelope' must be an object, got {raw!r}")
        rid = raw.get("reservation_id")
        if not isinstance(rid, str) or not rid:
            raise ValueError("subcall_envelope.reservation_id must be a non-empty string")
        return cls(
            envelope_id=rid,
            requests=_nonneg(raw, "requests", int),
            max_output_tokens=_nonneg(raw, "max_output_tokens", int),
            cap_usd=_nonneg(raw, "cap_usd", float),
            wall_seconds=_nonneg(raw, "wall_seconds", float) if raw.get("wall_seconds") is not None else None,
            unknown_allowance_usd=_nonneg(raw, "unknown_allowance_usd", float, default=UNKNOWN_COST_ALLOWANCE_USD),
            call_reserve_usd=_nonneg(raw, "call_reserve_usd", float, default=ENVELOPE_CALL_RESERVE_USD),
        )

    def charged_usd(self) -> float:
        return self.known_usd + self.unknown_cost_calls * self.unknown_allowance_usd + self.inflight_usd

    def admit(self, limit: int | None) -> str | None:
        """Claim one call with provider output limit `limit`; returns the refusal reason, or None when admitted."""
        if limit is None:
            return "the call has no provider output limit (maxOutputTokens), so it cannot be reserved"
        if self.used_requests + 1 > self.requests:
            return f"request budget used ({self.used_requests}/{self.requests})"
        if self.used_output_tokens + limit > self.max_output_tokens:
            return (f"output-token budget: {self.used_output_tokens} used + {limit} for this call "
                    f"> {self.max_output_tokens}")
        if self.charged_usd() + self.call_reserve_usd > self.cap_usd + 1e-9:
            return f"dollar cap: ${self.charged_usd():.4f} charged + ${self.call_reserve_usd:.2f} > ${self.cap_usd:.2f}"
        self.used_requests += 1
        self.used_output_tokens += limit
        self.inflight_usd += self.call_reserve_usd
        return None

    def settle(self, limit: int, *, used_tokens: int | None, cost_usd: float | None) -> None:
        """Replace an admitted call's claim with its usage (the limit when unreported; unknown cost counted)."""
        self.inflight_usd = max(0.0, self.inflight_usd - self.call_reserve_usd)
        if used_tokens is not None:
            self.used_output_tokens += used_tokens - limit
        if cost_usd is not None:
            self.known_usd += cost_usd
        else:
            self.unknown_cost_calls += 1

    def release(self, limit: int) -> None:
        """Undo an admission whose call was never dispatched."""
        self.used_requests = max(0, self.used_requests - 1)
        self.used_output_tokens = max(0, self.used_output_tokens - limit)
        self.inflight_usd = max(0.0, self.inflight_usd - self.call_reserve_usd)

    def absorb(self, rows: Any) -> None:
        """Rebuild usage from journaled calls of this envelope (a restarted sidecar keeps its budget)."""
        for r in rows:
            if r.get("envelope_id") != self.envelope_id:
                continue
            if r.get("phase") == "refused":
                self.refused += 1
                continue
            self.used_requests += 1
            self.used_output_tokens += subcall_output_tokens(r)
            if r.get("cost_known") and isinstance(r.get("cost_usd"), (int, float)):
                self.known_usd += float(r["cost_usd"])
            else:
                self.unknown_cost_calls += 1

    def to_dict(self) -> dict[str, Any]:
        return {"reservation_id": self.envelope_id, "requests": self.requests, "max_output_tokens": self.max_output_tokens,
                "cap_usd": self.cap_usd, "used_requests": self.used_requests, "used_output_tokens": self.used_output_tokens,
                "known_usd": round(self.known_usd, 6), "unknown_cost_calls": self.unknown_cost_calls,
                "charged_usd": round(self.charged_usd(), 6), "refused": self.refused}


class SidecarApp:
    """Request handlers; testable without a process (`handle(method, params)`)."""

    def __init__(
        self,
        *,
        directory: Path,
        data_root: Path | None = None,
        forced: Mapping[str, Any] | None = None,
        exec_store: Path | None = None,
        exec_scope: str | None = None,
        exec_snapshot: str | None = None,
        policies_path: Path | None = None,
        secret_path: Path = SECRET_PATH,
        plugin_call: PluginCall | None = None,
        distill_model: str | None = None,
        clock: Callable[[], float] = time.time,
        lang_profile: LangProfile | None = None,
    ) -> None:
        self.directory = Path(directory).resolve()
        self.config: RepoConfig = load_repo_config(self.directory)
        self._config_stamp = self._config_mtime()
        self.data = RepoData(self.config.repo_root, data_root)
        self.forced = dict(forced or {})
        if self.forced.get("state_placement"):
            StatePlacement(str(self.forced["state_placement"]))  # reject an unknown placement at startup
        for key in ("exec_readonly", "c12", "c11_hooks", "c10_active"):
            if key in self.forced and not isinstance(self.forced[key], bool):
                raise ValueError(f"forced setting {key!r} must be a boolean, got {self.forced[key]!r}")
        if "c11_hooks_sha256" in self.forced and not isinstance(self.forced["c11_hooks_sha256"], str):
            raise ValueError(f"forced setting 'c11_hooks_sha256' must be a string, got {self.forced['c11_hooks_sha256']!r}")
        wall = self.forced.get("run_wall_s")
        if wall is not None and (isinstance(wall, bool) or not isinstance(wall, (int, float)) or not 0 < wall < math.inf):
            raise ValueError(f"forced setting 'run_wall_s' must be a positive number of seconds, got {wall!r}")
        base = self.forced.get("baseline_failing_tests")
        from .c11_hooks import MAX_BASELINE_FAILURES as C11_MAX_BASELINE_FAILURES

        if base is not None and (not isinstance(base, list) or len(base) > C11_MAX_BASELINE_FAILURES
                                 or not all(isinstance(t, str) for t in base)):
            raise ValueError("forced setting 'baseline_failing_tests' must be a list of at most "
                             f"{C11_MAX_BASELINE_FAILURES} test ids")
        for key in MODEL_SETTING_KEYS:  # models the stream resolved (fail at start-up, not mid-run)
            if self.forced.get(key) is not None:
                ModelRef.parse(str(self.forced[key]))
        self.envelope: SubcallEnvelope | None = (
            SubcallEnvelope.from_setting(self.forced["subcall_envelope"]) if self.forced.get("subcall_envelope") is not None else None)
        self._envelope_lock = threading.Lock()
        # Interactive use must never append channels to a stream's authoritative bank.
        self.exec_readonly = not self.forced or bool(self.forced.get("exec_readonly", False))
        self.c12_enabled = bool(self.forced.get("c12", True))
        # P5: the task's executor-lesson inclusion (`exec_lesson_inclusion`), applied to every exec-bank retrieval.
        self.lesson_inclusion: Any = None
        if self.forced.get("exec_lesson_inclusion") is not None:
            from .lesson_randomization import ExecutorInclusion

            self.lesson_inclusion = ExecutorInclusion.from_setting(self.forced["exec_lesson_inclusion"])
        self.profile_error: str | None = None
        if lang_profile is None:
            try:
                lang_profile = detect_profile(self._session_root())
            except (ConfigError, ProfileError) as exc:  # recorded in `status`; the repository's marker files still decide
                self.profile_error = f"{type(exc).__name__}: {str(exc)[:200]}"
                lang_profile = detect_profile(self._session_root(), profile_cfg={})
        self.lang_profile = lang_profile
        exec_scope = exec_scope or profile_exec_scope(self.lang_profile, workspace=None if self.forced else self._session_root())
        self.exec_scope = exec_scope
        self.exec_snapshot = exec_snapshot
        self.has_exec_store = exec_store is not None
        # Legacy (writable) mode keeps appending exposure events to the store; read-only mode never writes there.
        self.exec_backend = ExplicitStoreBackend(Path(exec_store)) if exec_store and not self.exec_readonly else None
        self.exec_bank: ManagedExperienceBank | None = None
        self.exec_store_error: str | None = None
        if exec_store:
            try:  # one frozen view, read at start-up: retrieval + heuristic values (prior when absent)
                self.exec_bank = ManagedExperienceBank.open_readonly(Path(exec_store), scope=exec_scope)
            except (OSError, ValueError) as exc:
                self.exec_store_error = f"{type(exc).__name__}: {str(exc)[:200]}"
        self.policies = DeclarativePolicies.load_toml(policies_path) if policies_path else DeclarativePolicies()
        self._policies_path = policies_path
        self._load_delivered(policies_path)
        from .daily_runtime import delivered_stamp
        self._delivered_stamp = delivered_stamp(self.directory, notification_path=self.data.root / "reload.json")
        self.secret_path = Path(secret_path)
        self._raw_plugin_call = plugin_call
        self.plugin_call: PluginCall | None = self._recording_plugin_call if plugin_call is not None else None
        self._distill_model = str(self.forced.get("distill_model") or distill_model or "") or None
        self.clock = clock
        self.sessions: dict[str, ExecutorSession] = {}
        self.meta: dict[str, dict[str, Any]] = {}
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()
        self._subcall_lock = threading.Lock()
        self._rlm_lock = threading.Lock()
        self._distill_queue_lock = threading.Lock()
        self._distill_worker: threading.Thread | None = None
        self._distill_report: dict[str, Any] | None = None
        # Persistence: the last saved record per session (normalized, unredacted) and its journal position.
        self._records: dict[str, dict[str, Any]] = {}
        self._journal_seq: dict[str, int] = {}
        self._journal_bytes: dict[str, int] = {}
        self._dirty: dict[str, float] = {}
        self._flush_cv = threading.Condition()
        self._flush_thread: threading.Thread | None = None
        self._flush_errors: dict[str, str] = {}
        self._closed = False
        self._events: dict[str, dict[str, dict[str, Any]]] = {}  # observed-event index (the log stays authoritative)
        self._request = threading.local()  # per-request fingerprint memo
        self._heartbeat_at: dict[str, float] = {}
        self._reload_lock = threading.RLock()
        self.harness_generation = 0
        self._view_cache: dict[str, tuple[Any, float, Any]] = {}
        self._subcall_cache: tuple[Any, list[dict[str, Any]]] | None = None
        # Set by StdioServer: a plugin must declare PROTOCOL_VERSION before it may write events.
        self.require_plugin_protocol = False
        self.plugin_protocol: int | None = None
        if self.envelope is not None:
            self.envelope.absorb(read_subcalls(self.data.root / SUBCALLS_FILE, include_refused=True))
        # C11 hooks (Q2a): the frozen policy, the run's invocation counts and the start-state baseline.
        self._hooks_lock = threading.Lock()
        self.hooks_policy: Any = None
        self.hooks_provenance: dict[str, Any] = {"source": "inactive"}
        self._hook_counts: dict[str, int] = {}
        self._hooks_baseline: dict[str, str] | None = None
        # The start state's failing tests (forced `baseline_failing_tests`, `c11_hooks.test_identity` keys); None: unknown.
        self._hook_start_failures: frozenset[tuple[str, str]] | None = None
        self._load_hooks()

    # ---- models (resolved by the stream when forced) ---------------------------------------------

    @property
    def distill_model(self) -> str:
        """The forced or given distillation model, else the daily `distill` model (resolved when first needed)."""
        if self._distill_model is None:
            self._distill_model = daily_model("distill", repo_config=self.config).canonical
        return self._distill_model

    def _session_root(self) -> Path:
        return self.config.repo_root if not self.forced else self.directory

    def model_setting(self, key: str, fallback: Callable[[], ModelRef | str]) -> ModelRef:
        """The forced model for `key` (`program_sub_model`, `rlm_root_model`, ...), else `fallback()`."""
        raw = self.forced.get(key)
        if raw is not None:
            return ModelRef.parse(str(raw))
        got = fallback()
        return got if isinstance(got, ModelRef) else ModelRef.parse(str(got))

    # ---- plumbing --------------------------------------------------------------------------

    def _load_delivered(self, policies_path: Path | None) -> None:
        """Pin the delivered C9/C12 policies and C11 programs (read once; later edits are ignored)."""
        from .bpe_se import DEFAULT_C9_C12_TOML
        from .programs import DEFAULT_LOCALITY, LOCALITY_MODES, load_delivered_programs
        from .visibility_control import load_c9_coordination

        c9 = load_c9_coordination(self.directory)
        self.c9_provenance = c9.provenance()
        if c9.source == "delivered":
            self.policies = replace(
                self.policies,
                recall_top_k=c9.recall_top_k if c9.recall_top_k is not None else self.policies.recall_top_k,
                positional_first_turn_anchor=(c9.positional_first_turn_anchor if c9.positional_first_turn_anchor is not None
                                              else self.policies.positional_first_turn_anchor),
                state_placement=StatePlacement(c9.visibility.state_placement),
            )
        self.c12, self.c12_provenance = load_c12_policy(self.directory, defaults_toml=Path(policies_path) if policies_path else DEFAULT_C9_C12_TOML)
        self.programs, self.program_errors = load_delivered_programs(self.directory, allow_seed=bool(self.forced.get("seed_programs")))
        # LID-5 locality ablation (controlled runs only); an unknown mode is refused at startup.
        self.program_locality = str(self.forced.get("program_locality") or DEFAULT_LOCALITY)
        if self.program_locality not in LOCALITY_MODES:
            raise ValueError(f"program_locality must be one of {list(LOCALITY_MODES)}, got {self.program_locality!r}")

    def lock_for(self, session_id: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(session_id, threading.Lock())

    # ---- sub-call cost journal ---------------------------------------------------------------

    @staticmethod
    def _subcall_kind(role: str) -> str:
        if role.startswith("program"):
            return "program"
        if role.startswith("rlm"):
            return "rlm"
        if role.startswith("distill"):
            return "distill"
        return "other"

    def _recording_plugin_call(self, method: str, params: Mapping[str, Any], timeout_s: float) -> Mapping[str, Any]:
        """The plugin call, admitted against the run's sub-call envelope BEFORE dispatch and journaled to
        `subcalls.jsonl` (a dispatch row before the call, a done row after it; unknown cost stays unknown).

        Raises `SubcallRefusedError` without dispatching when the call does not fit the envelope.
        """
        assert self._raw_plugin_call is not None
        if method != "generate":
            return self._raw_plugin_call(method, params, timeout_s)
        role = str(params.get("role") or "")
        raw_limit = params.get("maxOutputTokens")
        limit = int(raw_limit) if isinstance(raw_limit, int) and not isinstance(raw_limit, bool) and raw_limit > 0 else None
        env = self.envelope
        row: dict[str, Any] = {
            "schema": SUBCALL_SCHEMA, "call_id": uuid.uuid4().hex, "at": self.clock(),
            "session_id": str(params["sessionID"]) if params.get("sessionID") else None,
            "kind": self._subcall_kind(role), "role": role, "model": str(params.get("model") or ""),
            "max_output_tokens": limit, "envelope_id": env.envelope_id if env is not None else None,
        }
        with self._envelope_lock:
            refusal = env.admit(limit) if env is not None else None
            if env is not None and refusal is not None:
                env.refused += 1
                self._record_subcall({**row, "phase": "refused", "dispatched": False, "ok": False, "cost_usd": None,
                                      "cost_known": False, "tokens": None, "latency_s": 0.0,
                                      "error": f"refused before dispatch: {refusal}"})
                raise SubcallRefusedError(f"sub-call refused before dispatch ({row['kind']}): {refusal}")
            try:  # the intent row: a call whose process dies mid-call is still counted (orphaned)
                self._record_subcall({**row, "phase": "dispatch", "dispatched": True, "ok": None, "cost_usd": None,
                                      "cost_known": False, "tokens": None, "latency_s": None, "error": None})
            except BaseException:
                if env is not None and limit is not None:
                    env.release(limit)
                raise
        t0 = time.monotonic()
        try:
            res = self._raw_plugin_call(method, params, timeout_s)
        except BaseException as exc:
            self._finish_subcall(row, limit, ok=False, cost=None, tokens=None, t0=t0,
                                 error=f"{type(exc).__name__}: {str(exc)[:200]}")
            raise
        cost = res.get("cost") if isinstance(res, Mapping) else None
        known = isinstance(cost, (int, float)) and not isinstance(cost, bool) and math.isfinite(float(cost)) and cost >= 0
        tokens = res.get("tokens") if isinstance(res, Mapping) else None
        self._finish_subcall(row, limit, ok=True, cost=float(cost) if known else None,
                             tokens=tokens if isinstance(tokens, Mapping) else None, t0=t0, error=None)
        return res

    def _finish_subcall(self, row: Mapping[str, Any], limit: int | None, *, ok: bool, cost: float | None,
                        tokens: Mapping[str, Any] | None, t0: float, error: str | None) -> None:
        done = {**row, "phase": "done", "dispatched": True, "ok": ok, "cost_usd": cost, "cost_known": cost is not None,
                "tokens": dict(tokens) if tokens is not None else None, "latency_s": round(time.monotonic() - t0, 4),
                "error": error}
        used = _reported_output_tokens(tokens)
        with self._envelope_lock:
            if self.envelope is not None and limit is not None:
                self.envelope.settle(limit, used_tokens=used, cost_usd=cost)
            self._record_subcall(done)

    def _record_subcall(self, row: Mapping[str, Any]) -> None:
        """Append one sub-call row to `subcalls.jsonl` (owner-only, flushed and fsynced)."""
        with self._subcall_lock:
            self.data.ensure()
            path = self.data.root / SUBCALLS_FILE
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as fh:
                from .daily_safety import redact_record

                fh.write(json.dumps(redact_record(dict(row)), sort_keys=True, default=str) + "\n")
                fh.flush()
                os.fsync(fh.fileno())

    def envelope_status(self) -> dict[str, Any] | None:
        """The run's sub-call envelope and its usage so far (None without one)."""
        if self.envelope is None:
            return None
        with self._envelope_lock:
            return self.envelope.to_dict()

    def subcall_tally(self, session_id: str) -> dict[str, Any]:
        """This session's sub-call costs from the journal (survives sidecar restarts; re-read only when it changed)."""
        path = self.data.root / SUBCALLS_FILE
        with self._subcall_lock:
            try:
                st = path.stat()
                stamp: Any = (st.st_size, st.st_mtime_ns, st.st_ino)
            except OSError:
                stamp = None
            if self._subcall_cache is None or self._subcall_cache[0] != stamp:
                self._subcall_cache = (stamp, read_subcalls(path, include_refused=True) if stamp is not None else [])
            return summarize_subcalls(r for r in self._subcall_cache[1] if r.get("session_id") == session_id)

    def _config_mtime(self) -> tuple[int, int, int, int] | None:
        try:
            st = (self.config.repo_root / CONFIG_REL).stat()
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_ctime_ns, st.st_size, st.st_ino)

    def _refresh_config(self) -> None:
        """Pick up `.evoh/config.toml` edits (e.g. `evoh daily profile …`) without restarting OpenCode."""
        stamp = self._config_mtime()
        if stamp != self._config_stamp:
            self.config = load_repo_config(self.directory)
            self._config_stamp = stamp

    def handle(self, method: str, params: Mapping[str, Any], *, session_locked: bool = False) -> Any:
        """Run one request. `session_locked`: the caller already holds this request's session lock."""
        sid = params.get("sessionID")
        lock = self.lock_for(sid) if isinstance(sid, str) and sid and method not in UNLOCKED_SESSION_METHODS else None
        if lock is not None and not session_locked:
            lock.acquire()
        # One fingerprint per request: nothing in a request changes the workspace, except operator
        # workflows (which may write the harness files).
        self._request.memo = {} if method != "daily.workflow" else None
        try:
            with self._guard:
                self._refresh_config()
            if not self.forced and method not in ("harness.reload",):
                self._maybe_reload()
            fn = {
                "hello": self.hello,
                "session.open": self.session_open,
                "session.set": self.session_set,
                "session.observe": self.session_observe,
                "session.render": self.session_render,
                "session.verb": self.session_verb,
                "session.activity": self.session_activity,
                "session.capture": self.session_capture,
                "session.status": self.session_status,
                "daily.distill": self.daily_distill,
                "rlm.query": self.rlm_query,
                "program.run": self.program_run,
                "session.hooks": self.session_hooks,
                "sources.load": self.sources_load,
                "harness.reload": self.harness_reload,
                "daily.workflow": self.daily_workflow,
            }.get(method)
            if fn is None:
                raise RpcError("unknown_method", f"unknown method {method!r}")
            if self.require_plugin_protocol and method in NEGOTIATED_METHODS and self.plugin_protocol != PROTOCOL_VERSION:
                raise RpcError("protocol_mismatch", _NOT_NEGOTIATED.format(v=PROTOCOL_VERSION))
            if lock is not None:
                self._apply_reload(str(sid))
            return fn(params)
        finally:
            self._request.memo = None
            if lock is not None:
                lock.release()

    def _state_fn(self, since_ns: int) -> Callable[[Path], str]:
        """The session's workspace fingerprint, memoized for the current request."""
        def state(root: Path) -> str:
            memo = getattr(self._request, "memo", None)
            if memo is None:
                return profile_source_state(root, self.lang_profile, hash_since_ns=since_ns)
            key = (str(root), since_ns)
            if key not in memo:
                memo[key] = profile_source_state(root, self.lang_profile, hash_since_ns=since_ns)
            return memo[key]
        return state

    def _overrides(self, session_id: str) -> Mapping[str, Any]:
        m = self.meta.get(session_id)
        saved = m.get("overrides") if m is not None else self._load_record(session_id)[0].get("overrides")
        return saved if isinstance(saved, Mapping) else {}

    def _settings(self, session_id: str) -> SessionSettings:
        if self.forced:
            profile, flags = parse_profile_spec(str(self.forced.get("profile", Profile.STOCK.value)))
            return SessionSettings(
                profile=profile,
                capture=bool(self.forced.get("capture", False)),
                arm=VisibilityArm(str(self.forced.get("arm", self.config.arm.value))),
                forced=True,
                programs=bool(self.forced.get("programs", False)) or "programs" in flags,
            )
        saved = self._overrides(session_id)
        profile, flags = self.config.profile, frozenset({"programs"}) if self.config.programs else frozenset()
        if isinstance(saved.get("profile"), str):
            try:
                profile, flags = parse_profile_spec(saved["profile"])
            except ValueError:
                pass
        capture = bool(saved["capture"]) if isinstance(saved.get("capture"), bool) else self.config.capture
        return SessionSettings(profile=profile, capture=capture, arm=self.config.arm, programs="programs" in flags)

    def _session(self, params: Mapping[str, Any]) -> ExecutorSession:
        sid = str(params.get("sessionID") or "")
        if not sid:
            raise RpcError("bad_request", "sessionID required")
        if sid not in self.sessions:
            self.session_open({"sessionID": sid})
        return self.sessions[sid]

    def _load_record(self, sid: str) -> tuple[dict[str, Any], int]:
        """The saved record (snapshot + journal) and its journal position; nothing when persistence is off."""
        if not self._telemetry_on():
            return {}, 0
        return session_journal.load(self.data.session_path(sid))

    def _build_record(self, sid: str) -> dict[str, Any]:
        sess = self.sessions.get(sid)
        m = self.meta.get(sid, {})
        prior = self._records.get(sid) or {}
        blocks = m.get("session_blocks")
        record = {
            **prior,
            "session_id": sid,
            "settings": sess.settings.to_dict() if sess else prior.get("settings"),
            "opened_at": m.get("opened_at", prior.get("opened_at")),
            "last_activity_at": m.get("last_activity_at", prior.get("last_activity_at")),
            "injected_ids": m.get("injected_ids", prior.get("injected_ids", [])),
            "omissions": m.get("omissions", prior.get("omissions", [])),
            "c12_omissions": m.get("c12_omissions", prior.get("c12_omissions", [])),
            "rlm_calls": m.get("rlm_calls", prior.get("rlm_calls", 0)),
            "rlm_turns": m.get("rlm_turns", prior.get("rlm_turns", [])),
            "program_calls": m.get("program_calls", prior.get("program_calls", [])),
            "programs_listed": m.get("programs_listed", prior.get("programs_listed", [])),
            "program_errors": list(self.program_errors),
            "applications": m.get("applications", prior.get("applications", [])),
            "first_user_query": m.get("first_user_query", prior.get("first_user_query")),
            "fingerprint_since_ns": m.get("fingerprint_since_ns", prior.get("fingerprint_since_ns")),
            "start_commit": m.get("start_commit", prior.get("start_commit")),
            "session_blocks": [asdict(b) for b in blocks] if blocks is not None else None,
            "delivered_cache_stamp": hashlib.sha256(json.dumps(self._delivered_stamp).encode()).hexdigest(),
            "executor_state": sess.to_state() if sess else prior.get("executor_state"),
            "latest_observed_event": m.get("latest_observed_event", prior.get("latest_observed_event")),
            "codemode_source_calls": m.get("codemode_source_calls", prior.get("codemode_source_calls", 0)),
            "saved_outputs": m.get("saved_outputs", prior.get("saved_outputs", [])),
            "summary": sess.summary() if sess else prior.get("summary"),
            "notes": list(sess.notes) if sess else prior.get("notes", []),
            "exposures": list(sess.exposures) if sess else prior.get("exposures", []),
            "exec_readonly": self.exec_readonly,
            "c12_enabled": self.c12_enabled,
            "subcall_costs": self.subcall_tally(sid),
            "subcall_envelope": self.envelope_status(),
            **({} if self.forced else {"harness": self._harness_provenance(),
                                      "capabilities": self._capabilities(sess.settings if sess else None)}),
        }
        for key in ("overrides", "restore_error", "lesson_inclusion"):  # lesson_inclusion: P5 decisions (controlled runs)
            if m.get(key) is not None:
                record[key] = m[key]
        if self.forced:  # C11 hooks (Q2a): provenance, invocations, events, slots; program coverage by invoker
            record["c11_hooks"] = self._hooks_view()
            record["hook_events"] = m.get("hook_events", prior.get("hook_events", []))
            record["hook_slots"] = m.get("hook_slots", prior.get("hook_slots", {}))
            from .c11_hooks import program_coverage

            record["program_coverage"] = program_coverage(record["program_calls"] or [], record["hook_events"] or [])
        record = _normalized(record)
        # P2-M1: only accumulating evidence is merged with the saved record; Belief state and the
        # replaceable views (settings, harness, capabilities, ...) are saved whole, so they can shrink.
        for key in ACCUMULATING_FIELDS:
            record[key] = _union_list(prior.get(key), record[key])
        if not self.forced:
            history = list(prior.get("harness_history") or [])
            current = record.get("harness") or {}
            if not history or history[-1].get("harness") != current:
                history.append(_normalized({"at": self.clock(), "harness": current}))
            record["harness_history"] = history[-200:]
        return record

    def _persist(self, sid: str) -> None:
        """Save the session: a redacted journal delta (daily) or the whole redacted record (controlled runs)."""
        if not self._telemetry_on():
            return
        record = self._build_record(sid)
        self.data.ensure()
        if self.forced:  # the stream reads sessions/<id>.json after the run: keep it complete at every step
            self.data.save_session(sid, record)
            self._records[sid] = record
            return
        ops = session_journal.delta(self._records.get(sid) or {}, record, containers=_JOURNAL_CONTAINERS)
        if not ops:
            return
        path = self.data.session_path(sid)
        seq = self._journal_seq.get(sid, 0) + 1
        clean, dropped = self._redact_ops(ops)
        if clean is None:
            # A delta could not be redacted even field by field: save the whole record through the choke point.
            from .daily_safety import redact_record
            full = redact_record(record)
            session_journal.write_full(path, full, seq)
            self._journal_bytes[sid] = 0
            if full.get("redaction_drop"):
                record["redaction_drop"] = True
                record["redaction_dropped_fields"] = int(full.get("redaction_dropped_fields") or 1)
        else:
            if dropped:
                # P3's field-level fallback dropped fields of this delta: the saved record says so.
                total = int(record.get("redaction_dropped_fields") or 0) + dropped
                record["redaction_drop"], record["redaction_dropped_fields"] = True, total
                clean += [["set", ["redaction_drop"], True], ["set", ["redaction_dropped_fields"], total]]
            self._journal_bytes[sid] = self._journal_bytes.get(sid, 0) + session_journal.append(path, seq, clean, at=self.clock())
            self._schedule_flush(sid)
        self._journal_seq[sid] = seq
        self._records[sid] = record

    @staticmethod
    def _redact_ops(ops: list[list[Any]]) -> tuple[list[list[Any]] | None, int]:
        """Redact each delta once, nested under its own keys so field context matches the whole record.

        Returns the clean ops and the number of fields the redactor dropped; None when a delta's own
        keys did not survive (the whole value was dropped).
        """
        from .daily_safety import redact_record

        out: list[list[Any]] = []
        dropped = 0
        for kind, path, value in ops:
            if not path and not isinstance(value, Mapping):
                return None, dropped
            wrapped: Any = value
            for key in reversed(path):
                wrapped = {key: wrapped}
            clean: Any = redact_record(wrapped)
            if clean.get("redaction_drop") and not (isinstance(value, Mapping) and value.get("redaction_drop")):
                dropped += int(clean.get("redaction_dropped_fields") or 1)
            for key in path:
                if not isinstance(clean, Mapping) or key not in clean:
                    return None, dropped
                clean = clean[key]
            out.append([kind, list(path), clean])
        return out, dropped

    def _schedule_flush(self, sid: str) -> None:
        with self._flush_cv:
            self._dirty.setdefault(sid, time.monotonic())
            if self._flush_thread is None or not self._flush_thread.is_alive():
                self._flush_thread = threading.Thread(target=self._flush_loop, name="evoh-session-flush", daemon=True)
                self._flush_thread.start()
            if self._journal_bytes.get(sid, 0) > FLUSH_JOURNAL_BYTES:
                self._flush_cv.notify_all()

    def _flush_loop(self) -> None:
        while True:
            with self._flush_cv:
                while True:
                    if self._closed:
                        return
                    now = time.monotonic()
                    due = [s for s, t0 in self._dirty.items()
                           if now - t0 >= FLUSH_DELAY_S or self._journal_bytes.get(s, 0) > FLUSH_JOURNAL_BYTES]
                    if due:
                        break
                    if not self._dirty:
                        # Idle: exit; the next change starts a new worker.
                        if not self._flush_cv.wait(30.0) and not self._dirty:
                            self._flush_thread = None
                            return
                        continue
                    self._flush_cv.wait(max(0.05, min(self._dirty.values()) + FLUSH_DELAY_S - now))
                for s in due:
                    self._dirty.pop(s, None)
            for s in due:
                self._compact(s)

    def _compact(self, sid: str) -> None:
        try:
            session_journal.compact(self.data.session_path(sid))
            self._journal_bytes[sid] = 0
            self._flush_errors.pop(sid, None)
        except Exception as exc:  # the journal keeps every change; reported in status
            self._flush_errors[sid] = f"{type(exc).__name__}: {str(exc)[:200]}"

    def flush(self, sid: str | None = None) -> None:
        """Fold pending journal deltas into the snapshot now (capture, unload, status, shutdown)."""
        if self.forced:
            return
        with self._flush_cv:
            sids = [sid] if sid is not None else list(self._dirty)
            for s in sids:
                self._dirty.pop(s, None)
        for s in sids:
            if s in self._journal_seq:
                self._compact(s)

    def close(self) -> None:
        """Shutdown: fold every journal, stop the flush and heartbeat threads."""
        self.flush()
        with self._flush_cv:
            self._closed = True
            self._flush_cv.notify_all()
        stop = getattr(self, "_foreground_stop", None)
        if stop is not None:
            stop.set()

    def _quarantine(self, sid: str, prior: Mapping[str, Any], exc: BaseException, now: float) -> dict[str, Any]:
        """Keep an unrestorable saved record aside (it is already redacted) so the session can start again."""
        path = self.data.root / "quarantine" / f"{self.data.session_path(sid).stem}-{int(now)}-{uuid.uuid4().hex[:8]}.json"
        _write_private(path, json.dumps(prior, sort_keys=True, default=str).encode())
        # The message can quote saved content; only the exception type is reported.
        return {"error": type(exc).__name__, "quarantine": str(path), "at": now,
                "rehydrated": ["notes", "exposures"]}

    def _foreground(self, sid: str, params: Mapping[str, Any]) -> None:
        """Publish a foreground heartbeat; an unchanged active one at most every HEARTBEAT_DEBOUNCE_S."""
        if self.forced:
            return
        from .daily_runtime import foreground_activity

        active = params.get("active") is True
        now = time.monotonic()
        if (active and (self.meta.get(sid) or {}).get("foreground_active") is True
                and now - self._heartbeat_at.get(sid, -math.inf) < HEARTBEAT_DEBOUNCE_S):
            return
        try:
            foreground_activity(self, {**params, "sessionID": sid})
        except (OSError, ValueError, RuntimeError):
            return  # optional scheduling never fails foreground work
        self._heartbeat_at[sid] = now if active else -math.inf

    # ---- methods ---------------------------------------------------------------------------

    def hello(self, params: Mapping[str, Any]) -> dict[str, Any]:
        """Two-way negotiation: the plugin declares its protocol; both sides refuse a mismatch clearly."""
        declared = params.get("protocol")
        declared = declared if isinstance(declared, int) and not isinstance(declared, bool) else None
        accepted = declared == PROTOCOL_VERSION
        if accepted:
            self.plugin_protocol = declared
        plugin_error = None if accepted else (
            _NOT_NEGOTIATED.format(v=PROTOCOL_VERSION) if declared is None else
            f"EvoH plugin protocol {declared} does not match sidecar protocol {PROTOCOL_VERSION}; update the plugin "
            "(plugin/) and the Python core together")
        return {
            "protocol": PROTOCOL_VERSION,
            "daily_protocol": PROTOCOL_VERSION,
            "pluginProtocol": declared,
            "pluginAccepted": accepted,
            "pluginError": plugin_error,
            "harnessGeneration": self.harness_generation,
            "dailyCapabilities": ["outcome_events", "durable_state", "revision_distill", "queued_distill",
                                  "journaled_state", "harness_generation"],
            "sidecar": SIDECAR_VERSION,
            "repoKey": self.data.key,
            "repoRoot": str(self.config.repo_root),
            "config": self.config.to_dict(),
            "forced": bool(self.forced),
            "programs": {n: s.content_hash for n, s in sorted(self.programs.items())},
            "programErrors": list(self.program_errors)[:20],
            "c12": {"policy": self.c12.to_dict(), **self.c12_provenance, "enabled": self.c12_enabled},
            "c9": self.c9_provenance,
            "c11Hooks": self._hooks_view(),
            "subcallEnvelope": self.envelope_status(),
            "models": {k: str(self.forced[k]) for k in MODEL_SETTING_KEYS if self.forced.get(k) is not None},
            "langProfile": {"name": self.lang_profile.name, "language": self.lang_profile.language,
                            "execScope": self.exec_scope, "error": self.profile_error},
            "exec": {
                "store": self.has_exec_store,
                "readonly": self.exec_readonly,
                "retrieval": "managed_two_phase" if self.exec_bank is not None else "none",
                "values": len(self.exec_bank.values) if self.exec_bank is not None else 0,
                "error": self.exec_store_error,
            },
        }

    def _new_session(self, sid: str, settings: SessionSettings, opened: float, since_ns: int) -> ExecutorSession:
        recall = self._make_recall(as_of_time=opened, sid=sid) if (settings.features.views or settings.features.memory) else None
        return ExecutorSession(
            session_id=sid, root=self._session_root(), settings=settings, policies=self.policies, recall_fn=recall,
            profile=self.lang_profile, clock=self.clock, state_fn=self._state_fn(since_ns),
        )

    def session_open(self, params: Mapping[str, Any]) -> dict[str, Any]:
        sid = str(params.get("sessionID") or "")
        if not sid:
            raise RpcError("bad_request", "sessionID required")
        if sid not in self.sessions:
            now = self.clock()
            prior, seq = self._load_record(sid)
            prior = _normalized(prior)
            self._records[sid] = prior
            self._journal_seq[sid] = seq
            overrides = prior.get("overrides") if isinstance(prior.get("overrides"), Mapping) else None
            self.meta[sid] = {"overrides": overrides}
            settings = self._settings(sid)
            # A saved record may lack fields its redaction dropped (`redaction_drop`); read each defensively.
            opened_raw = prior.get("opened_at")
            opened = float(opened_raw) if isinstance(opened_raw, (int, float)) and not isinstance(opened_raw, bool) and opened_raw > 0 else now
            since_raw = prior.get("fingerprint_since_ns")
            since_ns = since_raw if isinstance(since_raw, int) and not isinstance(since_raw, bool) and since_raw > 0 else int(opened * 1e9) - 2_000_000_000
            sess = self._new_session(sid, settings, opened, since_ns)
            restore_error = None
            saved_state = prior.get("executor_state")
            if isinstance(saved_state, Mapping):
                try:
                    sess.restore_state(saved_state)
                except (ValueError, KeyError, TypeError, AttributeError) as exc:
                    # P2-M1: never leave the session without EvoH. Keep the record aside, start from a fresh
                    # state with the accumulated notes and exposures, and report it in status.
                    restore_error = self._quarantine(sid, prior, exc, now)
                    sess = self._new_session(sid, settings, opened, since_ns)
                    for name in ("notes", "exposures"):
                        rows = _as_list(prior.get(name)) or _as_list(saved_state.get(name))
                        setattr(sess, name, [dict(r) for r in rows if isinstance(r, Mapping)])
            else:  # pre-state-schema records still retain notes and exposure evidence
                sess.notes = [dict(r) for r in _as_list(prior.get("notes")) if isinstance(r, Mapping)]
                sess.exposures = [dict(r) for r in _as_list(prior.get("exposures")) if isinstance(r, Mapping)]
            self.sessions[sid] = sess
            events = {str(e["event_id"]): e for e in self.data.observed_events(sid)} if self._telemetry_on() else {}
            self._events[sid] = events
            latest = prior.get("latest_observed_event")
            if isinstance(latest, Mapping) and latest.get("event_id") and str(latest["event_id"]) not in events:
                # The session record is the event outbox: a crash between its write and the event-log
                # append is repaired before any observation can be acknowledged.
                self.data.append_observed_event(sid, latest)
                events[str(latest["event_id"])] = dict(latest)
            cached_blocks = prior.get("session_blocks")
            current_cache_stamp = hashlib.sha256(json.dumps(self._delivered_stamp).encode()).hexdigest()
            if not self.forced and prior.get("delivered_cache_stamp") != current_cache_stamp:
                cached_blocks = None
            try:
                blocks = [BudgetBlock(**{**b, "items": tuple(b.get("items") or ())}) for b in cached_blocks] if isinstance(cached_blocks, list) else None
            except (TypeError, AttributeError):
                blocks = None  # rebuilt at the next render
            rlm_calls = prior.get("rlm_calls")
            self.meta[sid] = {
                **{k: prior[k] for k in ("programs_listed", "codemode_source_calls") if k in prior},
                # P5 decisions survive a sidecar restart (the record keeps every one applied in this session).
                **({"lesson_inclusion": [dict(e) for e in prior["lesson_inclusion"] if isinstance(e, Mapping)]}
                   if isinstance(prior.get("lesson_inclusion"), list) else {}),
                "overrides": overrides,
                "restore_error": restore_error or prior.get("restore_error"),
                "harness_generation": self.harness_generation,
                "opened_at": opened,
                "fingerprint_since_ns": since_ns,
                "start_commit": prior.get("start_commit") or params.get("headCommit"),
                "last_activity_at": now,
                "first_user_query": prior.get("first_user_query") if isinstance(prior.get("first_user_query"), str) else "",
                "latest_observed_event": latest,
                "injected_ids": _as_list(prior.get("injected_ids")),
                "omissions": _as_list(prior.get("omissions")),
                "c12_omissions": _as_list(prior.get("c12_omissions")),
                "rlm_calls": rlm_calls if isinstance(rlm_calls, int) and not isinstance(rlm_calls, bool) else 0,
                "rlm_turns": _as_list(prior.get("rlm_turns")),
                "program_calls": _as_list(prior.get("program_calls")),
                "applications": _as_list(prior.get("applications")),
                "hook_events": _as_list(prior.get("hook_events")),
                "hook_slots": dict(prior["hook_slots"]) if isinstance(prior.get("hook_slots"), Mapping) else {},
                "saved_outputs": [p for p in _as_list(prior.get("saved_outputs")) if isinstance(p, str)],
                "session_blocks": blocks,
                "parent": params.get("parentID", prior.get("parent")),
            }
            self._persist(sid)  # reopening is foreground activity, before any quiet job can start
            if not self.forced and (settings.features.any_model_visible() or settings.features.capture):
                self._foreground(sid, {"active": True})
            self.start_background_distill()
        return self._settings_view(self.sessions[sid].settings) | {"repoKey": self.data.key,
                                                                    "harnessGeneration": self.harness_generation,
                                                                    "hookTriggers": self._hook_triggers(self.sessions[sid])}

    def session_set(self, params: Mapping[str, Any]) -> dict[str, Any]:
        sess = self._session(params)
        sid = sess.session_id
        if sess.settings.forced:
            raise RpcError("forced", "this session's settings are fixed by a controlled run")
        overrides = dict(self._overrides(sid))
        if "profile" in params:
            try:
                prof, flags = parse_profile_spec(str(params["profile"]))
            except ValueError:
                raise RpcError("bad_request", f"unknown profile {params['profile']!r}") from None
            overrides["profile"] = prof.value + ("+programs" if "programs" in flags else "")
        if "capture" in params:
            overrides["capture"] = bool(params["capture"])
        self.meta[sid]["overrides"] = overrides
        sess.settings = self._settings(sid)
        if (sess.settings.features.views or sess.settings.features.memory) and sess._recall_fn is None:
            sess._recall_fn = self._make_recall(as_of_time=float(self.meta[sid]["opened_at"]))
        self._invalidate_blocks(sid)
        self._persist(sid)
        return self._settings_view(sess.settings) | {"harnessGeneration": self.harness_generation}

    def _daily_tools(self, settings: SessionSettings) -> list[str]:
        tools = list(settings.tools())
        if not self.forced and settings.features.any_model_visible():
            tools.append("evoh_dispatch_draft")
        return tools

    def _settings_view(self, settings: SessionSettings) -> dict[str, Any]:
        return settings.to_dict() | {"tools": self._daily_tools(settings)}

    def _cached_view(self, name: str, key: Any, compute: Callable[[], Any], *, fresh: bool = False) -> Any:
        """Harness/capability views for persistence: recomputed when the delivered tree or config changes,
        and at least every CAPABILITY_TTL_S (component files can change without a reload)."""
        now = time.monotonic()
        hit = self._view_cache.get(name)
        if not fresh and hit is not None and hit[0] == key and now - hit[1] < CAPABILITY_TTL_S:
            return hit[2]
        value = compute()
        self._view_cache[name] = (key, now, value)
        return value

    def _harness_provenance(self, *, fresh: bool = False) -> dict[str, Any]:
        from .daily_capabilities import harness_provenance
        return self._cached_view("harness", self._delivered_stamp, lambda: harness_provenance(self.directory), fresh=fresh)

    def _invalidate_blocks(self, sid: str) -> None:
        self.meta[sid]["session_blocks"] = None  # saved by the caller's _persist

    def _capabilities(self, settings: SessionSettings | None = None, *, fresh: bool = False) -> dict[str, Any]:
        from .daily_capabilities import capability_matrix
        key = (self._delivered_stamp, self._config_stamp, json.dumps(settings.to_dict(), sort_keys=True, default=str) if settings else None)
        return self._cached_view(f"capabilities:{key[2]}", key, lambda: capability_matrix(
            self.directory, config=self.config, settings=settings,
            exec_store=self.exec_bank.backend.root if self.exec_bank is not None else None), fresh=fresh)

    def harness_reload(self, params: Mapping[str, Any]) -> dict[str, Any]:
        """Reload interactive policy/program inventory; controlled runs remain pinned.

        P2-M4: no session state is touched here (a worker may be using it). Each open session applies
        the new generation under its own lock at its next request (`_apply_reload`).
        """
        if self.forced:
            raise RpcError("forced", "controlled runs pin delivered policies and programs")
        from .daily_runtime import delivered_stamp
        with self._reload_lock:
            with self._guard:
                self._refresh_config()
            self.policies = DeclarativePolicies.load_toml(self._policies_path) if self._policies_path else DeclarativePolicies()
            self._load_delivered(self._policies_path)
            self._delivered_stamp = delivered_stamp(self.directory, notification_path=self.data.root / "reload.json")
            self._view_cache.clear()
            self.harness_generation += 1
        return {"reloaded": True, "harnessGeneration": self.harness_generation,
                "harness": self._harness_provenance(fresh=True), "capabilities": self._capabilities(fresh=True)}

    def _maybe_reload(self) -> None:
        """Reload once when the delivered tree or the reload notification changed (any thread may notice)."""
        from .daily_runtime import delivered_stamp
        if delivered_stamp(self.directory, notification_path=self.data.root / "reload.json") == self._delivered_stamp:
            return
        with self._reload_lock:
            if delivered_stamp(self.directory, notification_path=self.data.root / "reload.json") == self._delivered_stamp:
                return
            self.harness_reload({})

    def _apply_reload(self, sid: str) -> None:
        """Bring one open session to the current harness generation; the caller holds its lock."""
        m, sess = self.meta.get(sid), self.sessions.get(sid)
        if m is None or sess is None or m.get("harness_generation") == self.harness_generation:
            return
        m["harness_generation"] = self.harness_generation
        sess.policies = self.policies
        sess.settings = self._settings(sid)
        if (sess.settings.features.views or sess.settings.features.memory) and sess._recall_fn is None:
            sess._recall_fn = self._make_recall(as_of_time=float(m["opened_at"]))
        self._invalidate_blocks(sid)
        self._persist(sid)

    def daily_workflow(self, params: Mapping[str, Any]) -> dict[str, Any]:
        from .daily_workflows import workflow
        try:
            return workflow(self, params)
        except (ValueError, PermissionError, KeyError) as exc:
            raise RpcError("workflow_refused", str(exc)) from None

    def session_observe(self, params: Mapping[str, Any]) -> dict[str, Any]:
        sess = self._session(params)
        sid = sess.session_id
        event_id = str(params.get("eventID") or f"ev:{sid}:{uuid.uuid4().hex}")
        index = self._events.setdefault(sid, {})
        previous = index.get(event_id) if self._telemetry_on() else None
        latest = self.meta[sid].get("latest_observed_event")
        if previous is None and isinstance(latest, Mapping) and latest.get("event_id") == event_id:
            self.data.append_observed_event(sid, latest)
            index[event_id] = dict(latest)
            previous = latest
        if previous is not None:
            return {"beliefIds": [c["id"] for c in previous.get("verification") or ()],
                    "verification": previous.get("verification") or [], "event": previous,
                    "harnessGeneration": self.harness_generation}
        started_at, ended_at = _call_times(params)
        ids = sess.observe_tool(
            tool=str(params.get("tool") or ""),
            status=str(params.get("status") or ""),
            tool_input=params.get("input") if isinstance(params.get("input"), Mapping) else {},
            output=str(params.get("output") or ""),
            metadata=params.get("metadata") if isinstance(params.get("metadata"), Mapping) else None,
            started_at=started_at, ended_at=ended_at,
        )
        checks = [{"id": eid, **asdict(sess.belief_history[eid].observation),
                   "status": sess.belief_history[eid].observation.status.value} for eid in ids]
        statuses = {c["status"] for c in checks}
        status = "failed" if "failed" in statuses else "passed" if statuses == {"passed"} else "inconclusive"
        event = {"event_id": event_id, "tool": str(params.get("tool") or ""),
                 "status": str(params.get("status") or ""),
                 "input": {str(k): v[:2000] if isinstance(v, str) else v for k, v in (params.get("input") if isinstance(params.get("input"), Mapping) else {}).items()
                           if k in ("command", "path", "filePath", "file_path", "workdir", "patchText")},
                 "output_tail": str(params.get("output") or "")[-2000:], "verification": checks,
                 "verification_status": status, "verification_summary": "; ".join(c["summary"] for c in checks),
                 "at": params.get("at", self.clock())}
        self.meta[sid]["last_activity_at"] = self.clock()
        saved = saved_output_paths(params)
        if saved:
            # This session's own saved (truncated) tool output: the only saved output its rlm_query may read.
            event["saved_outputs"] = saved
            known = self.meta[sid].setdefault("saved_outputs", [])
            for p in saved:
                if p not in known and len(known) < MAX_SAVED_OUTPUTS:
                    known.append(p)
        pending = self._hooks_on_observe(sess, checks, params, saved)
        if self._telemetry_on():
            self.meta[sid]["latest_observed_event"] = event
            self._persist(sid)
            self.data.append_observed_event(sid, event)
            index[event_id] = event
        return {"beliefIds": ids, "verification": checks, "event": event, "harnessGeneration": self.harness_generation,
                **({"hooksPending": pending} if pending is not None else {})}

    def _exec_retrieve(self, query: str, *, top_k: int, as_of_time: float, sid: str | None = None,
                       via: str | None = None) -> list[MemoryItem]:
        """Executor-experience lessons: the bank's two-phase retrieval (BM25 shortlist, value rerank)
        over the frozen exec store and snapshot. Raises when the store could not be opened.

        With `exec_lesson_inclusion` (P5), each retrieved lesson passes its own task-level decision: an omitted lesson
        is dropped (the rest keep their order and nothing takes its place), and every decision is recorded once per
        lesson and path (`via`: `block` or `recall`) in session `sid`'s record (`lesson_inclusion`)."""
        if self.exec_bank is None:
            raise RuntimeError(f"experience store unavailable ({self.exec_store_error or 'not configured'})")
        items = self.exec_bank.retrieve_two_phase(query, as_of_time=as_of_time, snapshot_id=self.exec_snapshot,
                                                  shortlist_k=max(12, int(top_k)), top_k=int(top_k))
        if self.lesson_inclusion is None:
            return items
        m = self.meta.get(sid) if sid else None
        log = m.setdefault("lesson_inclusion", []) if m is not None else None
        logged = {(e.get("item_id"), e.get("via")) for e in log or ()}
        kept: list[MemoryItem] = []
        for rank, it in enumerate(items):
            shown, seed = self.lesson_inclusion.decide(it.item_id)
            if log is not None and (it.item_id, via) not in logged:
                logged.add((it.item_id, via))
                log.append({"item_id": it.item_id, "via": via, "rank": rank, "shown": shown, "seed": seed,
                            "p": self.lesson_inclusion.p})
            if shown:
                kept.append(it)
        return kept

    def _make_recall(self, *, as_of_time: float | None = None,
                     sid: str | None = None) -> Callable[[str, int], list[ExperienceItem]] | None:
        """`recall` searches the session's memory source as of session start: the experience store in
        controlled runs (managed two-phase retrieval, same as the injected block), else (daily use
        only) this repository's own lessons. Controlled runs without an experience store never read
        daily scopes."""
        as_of = self.clock() if as_of_time is None else as_of_time
        if self.has_exec_store and self.forced:
            def _recall(query: str, top_k: int) -> list[ExperienceItem]:
                try:
                    items = self._exec_retrieve(query, top_k=top_k, as_of_time=as_of, sid=sid, via="recall")
                except RuntimeError as exc:
                    raise VerbError(str(exc)) from None
                return [ExperienceItem(i.item_id, i.cue, i.procedure, i.score, scope=i.scope) for i in items]

            return _recall
        if self.forced:
            return None
        def _daily_recall(query: str, top_k: int) -> list[ExperienceItem]:
            from .repo_memory import retrieve_daily_memory
            repository, personal = retrieve_daily_memory(self.data, query, as_of_time=as_of, top_k=top_k,
                                                         include_personal=True,
                                                         other_branch=getattr(self.config, "memory_other_branch", "caveat"))
            stream = self._exec_retrieve(query, top_k=top_k, as_of_time=as_of) if self.has_exec_store else []
            # Personal retrieval is explicitly lower priority and bounded separately.
            items = [*repository, *stream, *personal][:top_k]
            return [ExperienceItem(i.item_id, i.cue, i.procedure, i.score, scope=i.scope) for i in items]

        return _daily_recall

    def state_placement(self) -> StatePlacement:
        """Per-turn state placement: a controlled run's forced value, else the C9 policy."""
        forced = self.forced.get("state_placement")
        return StatePlacement(str(forced)) if forced else self.policies.state_placement

    def _program_listing_block(self, sess: ExecutorSession) -> BudgetBlock | None:
        """Compact C11 listing (name, inputs, applicability) when programs are delivered and allowed."""
        if PROGRAM_TOOL not in sess.settings.tools() or not self.programs:
            return None
        lines = tuple(spec.contract.listing_line(name) for name, spec in sorted(self.programs.items()) if spec.contract)
        m = self.meta.get(sess.session_id)
        if m is not None:  # what the executor was offered (lifecycle evidence: listed → called)
            m["programs_listed"] = [{"name": name, "program_hash": spec.content_hash, "source": spec.source}
                                    for name, spec in sorted(self.programs.items()) if spec.contract]
        return BudgetBlock("evoh.programs", "programs", StatePlacement.SYSTEM.value, header=PROGRAMS_HEADER, items=lines)

    def _session_blocks(self, sess: ExecutorSession, first_user: str) -> list[BudgetBlock]:
        """Session-constant blocks (lessons, program listing), prepared once; exposures logged for what is shown."""
        m = self.meta[sess.session_id]
        if first_user and not m.get("first_user_query"):
            m["first_user_query"] = first_user[:4000]
        first_user = str(m.get("first_user_query") or first_user)
        if m.get("session_blocks") is not None:
            return m["session_blocks"]
        features = sess.settings.features
        # Controlled runs use a fresh per-run data root, so their memory holds only executor experience.
        wants_memory = features.memory
        wants_experience = features.views and self.has_exec_store and sess.settings.arm != VisibilityArm.NO_VIEWS
        blocks: list[BudgetBlock] = []
        if (wants_memory or wants_experience) and not first_user:
            listing = self._program_listing_block(sess)
            return [listing] if listing else []  # lessons wait for the first user text (the retrieval query)
        lesson_items: dict[str, list[Any]] = {}
        if wants_memory or wants_experience:
            lesson_items = self._prepare_memory(sess, first_user, memory=wants_memory, experience=wants_experience)
            for key, header in (("evoh.memory", MEMORY_HEADER), ("evoh.experience", EXPERIENCE_HEADER),
                                ("evoh.personal", "Personal cross-repository memory (operator promoted; verify locally):")):
                its = lesson_items.get(key) or []
                if its:
                    from .repo_memory import memory_block_note  # P6-L4: one dependency caveat per block
                    note = memory_block_note(its)
                    blocks.append(BudgetBlock(key, "lessons", StatePlacement.SYSTEM.value, header=header + ("\n" + note if note else ""),
                                              items=tuple(f"- [{i.item_id}] {i.cue}: {i.procedure}" for i in its)))
        listing = self._program_listing_block(sess)
        if listing is not None:
            blocks.append(listing)
        # Exposure only for lessons that survive the C12 lessons cap (what the model actually sees).
        kept = self._budget(blocks).kept_items
        shown: list[Any] = []
        for key, its in lesson_items.items():
            kept_lines = set(kept.get(key, ()))
            shown.extend(i for i in its if f"- [{i.item_id}] {i.cue}: {i.procedure}" in kept_lines)
        if lesson_items or not (wants_memory or wants_experience):
            # A profile without memory shows no lessons: a dropped memory block must not survive in state views.
            sess.experience_block = tuple(ExperienceItem(i.item_id, i.cue, i.procedure, i.score) for i in shown)
        if lesson_items:
            already_injected = set(m.get("injected_ids") or ())
            m["injected_ids"] = list(dict.fromkeys([*(m.get("injected_ids") or []), *[i.item_id for i in shown]]))
            for i in shown:
                if i.item_id in already_injected:
                    continue
                if self.has_exec_store and i.scope == self.exec_scope:
                    # Read-only mode: the session record (`injected_ids`) is the only exposure record.
                    if self.exec_backend is not None:
                        self.exec_backend.record_event(i.item_id, "exposure", pointer=f"session:{sess.session_id}",
                                                       record_time=self.clock())
                else:
                    from .repo_memory import record_daily_memory_event
                    record_daily_memory_event(self.data, i, "exposure", pointer=f"session:{sess.session_id}", record_time=self.clock())
        m["session_blocks"] = blocks
        self._persist(sess.session_id)
        return blocks

    def _budget(self, blocks: list[BudgetBlock], *, history_chars: int = 0, extra_caps: Mapping[str, int] | None = None) -> Any:
        """C12 enforcement, or (off switch `c12: false`) the blocks unchanged with the same composition fields.
        `extra_caps`: kernel sections beyond the C12 schema (the C11 hooks block)."""
        if self.c12_enabled:
            return enforce_block_budget(blocks, self.c12, history_chars=history_chars, extra_caps=extra_caps)
        return _unbudgeted(blocks, history_chars=history_chars, extra_sections=tuple(extra_caps or ()))

    def session_render(self, params: Mapping[str, Any]) -> dict[str, Any]:
        sess = self._session(params)
        sid = sess.session_id
        m = self.meta[sid]
        self._foreground(sid, {"active": True})
        turn = int(params.get("turn") or 1)
        first_user = str(params.get("firstUserText") or "")
        budget_blocks = list(self._session_blocks(sess, first_user))
        placement = self.state_placement().value
        for key, text in sess.render(turn=turn):
            budget_blocks.append(BudgetBlock(key, "state", placement, text))
        # P2-L4: the C10 advisory belongs to an applied harness; otherwise the matrix reports C10 inactive.
        if not self.forced and sess.settings.features.views and self._harness_provenance().get("applied"):
            from .daily_capabilities import render_c10_advisory
            advisory = render_c10_advisory(self.directory, sess)
            if advisory:
                budget_blocks.append(BudgetBlock("evoh.c10", "state", placement, advisory))
        # C11 hooks: one block of the current slots, always after the history (tail), under the hooks cap.
        hooks = self._hooks_block(sess)
        if hooks is not None:
            budget_blocks.append(hooks[0])
        comp = params.get("composition") if isinstance(params.get("composition"), Mapping) else {}
        history = sum(int(v) for k, v in comp.items() if k in ("userChars", "assistantChars", "toolResultChars")
                      and isinstance(v, (int, float)) and not isinstance(v, bool))
        res = self._budget(budget_blocks, history_chars=history,
                           extra_caps={"hooks": self.hooks_policy.max_injected_chars} if hooks is not None else None)
        if hooks is not None:
            self._hooks_delivered(sess, turn, res, hooks[1])
        blocks = [dict(b) for b in res.blocks]
        omissions = [o.to_dict() for o in res.omissions]
        for o in omissions:
            note = f"c12 {o['section']} {o['key']}: cut {o['omitted_chars']} chars" + (
                f" ({o['items_omitted']} items)" if o.get("items_omitted") else "")
            if note not in m["omissions"] and len(m["omissions"]) < 200:
                m["omissions"].append(note)
                m["c12_omissions"].append({"turn": turn, **o})
        disabled_note = "c12 disabled (mechanism off switch): no caps applied"
        newly_disabled = not self.c12_enabled and disabled_note not in m["omissions"]
        if newly_disabled:
            m["omissions"].append(disabled_note)
        c12 = {"composition": dict(res.composition), "omissions": omissions,
               "policy_source": self.c12_provenance.get("source") if self.c12_enabled else "disabled",
               "enabled": self.c12_enabled, **({} if self.c12_enabled else {"note": "c12 disabled"})}
        if comp:
            sess.record_composition(comp)
        if not (self.forced and not self.forced.get("persist", True)):
            row = {"at": self.clock(), "turn": turn, **{k: v for k, v in comp.items() if isinstance(v, (int, float, str))},
                   "evoh_chars": sum(len(b["text"]) for b in blocks),
                   "tail_chars": sum(len(b["text"]) for b in blocks if b["placement"] == StatePlacement.TAIL.value),
                   "c12_state_chars": res.composition["state_chars"], "c12_lessons_chars": res.composition["lessons_chars"],
                   "c12_programs_chars": res.composition["programs_chars"], "c12_always_on_chars": res.composition["always_on_chars"],
                   "c12_omission_count": len(omissions), "c12_omitted_chars": res.composition["omitted_chars"],
                   "c12_omissions": omissions, "c12_enabled": self.c12_enabled}
            if hooks is not None:
                row["c11_hooks_chars"] = res.composition.get("hooks_chars", 0)
            if not self.c12_enabled:
                row["c12"] = "c12 disabled"
            self.data.ensure()
            self.data.append_telemetry(sid, row)
        m["last_activity_at"] = self.clock()
        self._persist(sid)
        return {"blocks": blocks, "tools": self._daily_tools(sess.settings), "profile": sess.settings.profile.value, "c12": c12,
                "harnessGeneration": self.harness_generation}

    def _prepare_memory(self, sess: ExecutorSession, query: str, *, memory: bool, experience: bool) -> dict[str, list[Any]]:
        """Retrieve the session's memory and experience items once (as of session start).

        `memory` is daily memory (plus admitted executor experience) for `evoh-memory`; `experience` is the
        small always-on block of admitted `evoh/exec` entries for views sessions (design §10.2). Rendering
        and the C12 lessons cap happen in `_session_blocks`.
        """
        sid = sess.session_id
        m = self.meta[sid]
        as_of = float(m["opened_at"])
        out: dict[str, list[Any]] = {}
        try:
            # Executor experience goes to the Experience block when that block is shown, never to both.
            if memory:
                _text, mem_items = memory_block(self.data, query, as_of_time=as_of, include_personal=not self.forced,
                                               other_branch=getattr(self.config, "memory_other_branch", "caveat")
                                               if not self.forced else "suppress")
                personal = [i for i in mem_items if i.scope == "daily/personal"]
                mem_items = [i for i in mem_items if i.scope != "daily/personal"]
                if personal:
                    out["evoh.personal"] = personal
                if self.has_exec_store and not experience:
                    # Controlled runs read the arm's frozen block snapshot (P11) through the bank's two-phase
                    # retrieval; its order is kept, daily lessons (empty in controlled runs) fill the rest.
                    exec_items = self._exec_retrieve(query, top_k=5, as_of_time=as_of, sid=sid, via="block")
                    ids = {i.item_id for i in exec_items}
                    mem_items = [*exec_items, *[d for d in mem_items if d.item_id not in ids]][:5]
                out["evoh.memory"] = list(mem_items)
            if experience and self.has_exec_store:
                exp_items = self._exec_retrieve(query, top_k=3, as_of_time=as_of, sid=sid, via="block")
                seen = {x.item_id for x in out.get("evoh.memory", [])}
                out["evoh.experience"] = [i for i in exp_items if i.item_id not in seen]
        except Exception as exc:  # fail visibly: the session continues without memory
            m["omissions"].append(f"memory: {type(exc).__name__}: {str(exc)[:120]}")
            self._persist(sid)
            return {}
        return out

    def session_verb(self, params: Mapping[str, Any]) -> dict[str, Any]:
        sess = self._session(params)
        name = str(params.get("name") or "")
        if name not in self._daily_tools(sess.settings):
            raise RpcError("not_enabled", f"{name} is not enabled for this session")
        args = params.get("args") if isinstance(params.get("args"), Mapping) else {}
        if name == "evoh_dispatch_draft":
            from .dispatch import draft_dispatch
            checks = args.get("checks")
            if checks is None:
                checks = list(dict.fromkeys(entry.observation.command for entry in sess.belief_history.values()
                                            if entry.observation.command))[-20:]
            result = draft_dispatch(self.data, sess.session_id, args.get("brief", ""), checks=checks,
                                    acceptance=args.get("acceptance"), environment=args.get("environment"),
                                    budget_usd=args.get("budget_usd", 1.0))
            return {"output": json.dumps(result, indent=1), "draft": result}
        try:
            out = sess.verb(name, args)
        except VerbError as exc:
            raise RpcError("verb_error", str(exc)) from None
        self.meta[sess.session_id]["last_activity_at"] = self.clock()
        if name == "evoh_recall" and sess.exposures:
            # Exposure events, as for the memory block; folded into the store only at consolidation (P7).
            # Read-only mode: the session record (`exposures`, via "recall") is the only exposure record.
            exposure = sess.exposures[-1]
            sources = exposure.get("sources") or [{"item_id": item_id, "scope": ""} for item_id in exposure.get("ids") or []]
            for source in sources:
                item_id = source["item_id"]
                if self.forced:
                    if self.exec_backend is not None:
                        self.exec_backend.record_event(str(item_id), "exposure", pointer=f"session:{sess.session_id}:recall", record_time=self.clock())
                else:
                    if source.get("scope") == self.exec_scope:
                        continue  # this exposure belongs to the read-only configured stream bank
                    from .repo_memory import record_daily_memory_event
                    try:
                        item = MemoryItem(str(item_id), source["scope"], "", "", 0, self.clock()) if source.get("scope") else str(item_id)
                        record_daily_memory_event(self.data, item, "exposure",
                                                  pointer=f"session:{sess.session_id}:recall", record_time=self.clock())
                    except ValueError:
                        # A configured stream bank is read-only; its exposure remains in the session.
                        if not self.has_exec_store:
                            raise
        self._persist(sess.session_id)
        return {"output": out}

    def session_activity(self, params: Mapping[str, Any]) -> dict[str, Any]:
        sess = self._session(params)
        self.meta[sess.session_id]["last_activity_at"] = self.clock()
        if params.get("active") is not True:  # the plugin's idle hook: the episode ended (C11 hooks' wall bound)
            self.meta[sess.session_id]["hooks_idle"] = True
        self._foreground(sess.session_id, params)
        self._persist(sess.session_id)
        return {"captureEnabled": sess.settings.features.capture, "idleMinutes": self.config.idle_minutes,
                "harnessGeneration": self.harness_generation}

    def session_capture(self, params: Mapping[str, Any]) -> dict[str, Any]:
        sess = self._session(params)
        sid = sess.session_id
        if not sess.settings.features.capture:
            return {"stored": False, "reason": "capture disabled for this session"}
        reason = str(params.get("reason") or "idle")
        if reason == "unload":
            self._foreground(sid, {"active": False})
        # The plugin's list is only a cache. Sidecar-observed events are authoritative and survive
        # plugin eviction or either process restarting; merge by stable tool-call event id.
        events = {str(e.get("event_id")): dict(e) for e in params.get("toolEvents") or () if isinstance(e, Mapping) and e.get("event_id")}
        events.update({str(e["event_id"]): e for e in self.data.observed_events(sid)})
        payload = {
            "session_id": sid,
            "session": params.get("session") if isinstance(params.get("session"), Mapping) else {},
            "messages": list(params.get("messages") or []),
            "tool_events": sorted(events.values(), key=lambda e: _event_time(e.get("at"))),
            "state_summary": sess.summary(),
            "notes": list(sess.notes),
            "head_commit": params.get("headCommit"),
            **({} if self.forced else {"harness": self._harness_provenance(fresh=True),
                                      "capabilities": self._capabilities(sess.settings, fresh=True),
                                      "start_commit": self.meta[sid].get("start_commit"),
                                      "harness_history": (self._records.get(sid) or {}).get("harness_history", [])}),
        }
        res = capture_session(self.data, sid, payload, reason=reason,
                              secret=load_or_create_secret(self.secret_path), now=self.clock())
        if res.stored:
            self._persist(sid)
        self.flush(sid)
        out = res.to_dict()
        if res.stored and res.split == SplitKind.DEV.value and self.plugin_call is not None and self.config.distill_cap_usd_per_day > 0:
            # An operator capture (`/evoh-capture now`) asks for distillation now; unload only queues.
            if reason in ("idle", "unload", "operator"):
                out["distill"] = self.queue_distill(sid, int(res.revision or 1), start=reason != "unload")
        return out

    def _read_distill_queue(self) -> dict[str, Any]:
        """The queued distill intents; a corrupt file reads as empty (it is rewritten by the next queue)."""
        path = self.data.root / "distill_queue.json"
        try:
            jobs = json.loads(path.read_text()) if path.is_file() else {}
        except (OSError, ValueError):
            self._distill_queue_error = "distill_queue.json was unreadable; rebuilt from new intents"
            return {}
        return jobs if isinstance(jobs, dict) else {}

    def _distill_capped(self) -> bool:
        allowance = float(getattr(self.config, "distill_unknown_allowance_usd", .05))
        return self.data.spend_on_day("distill") + allowance > self.config.distill_cap_usd_per_day + 1e-9

    def _settle_distill_queue(self, *, capped_before: int | None = None) -> list[dict[str, Any]]:
        """P2-L1: remove completed and retry-exhausted intents, and, once today's cap is spent, intents queued
        before `capped_before` (wall-clock ns; a pass already had its chance at them), so `session.open` does not rescan
        every capture for work that cannot run. A revision with the same content as the session's last distilled
        one needs no model call: it is marked done (as `distill_pending` does), never dropped. Returns what was dropped."""
        from . import daily as daily_module

        max_attempts = int(getattr(daily_module, "DISTILL_MAX_ATTEMPTS", 2))
        done_rows = _read_jsonl(self.data.root / "distilled.jsonl")
        completed = {(r.get("session_id"), r.get("revision")) for r in done_rows}
        attempts: dict[tuple[Any, Any], int] = {}
        for r in _read_jsonl(self.data.root / "distill_attempts.jsonl"):
            if r.get("phase") == "dispatch":
                key = (r.get("session_id"), r.get("revision"))
                attempts[key] = attempts.get(key, 0) + 1
        capped = capped_before is not None and self._distill_capped()
        dropped: list[dict[str, Any]] = []
        with self._distill_queue_lock:
            jobs = self._read_distill_queue()
            keep: dict[str, Any] = {}
            for sid, job in jobs.items():
                key = (sid, job.get("revision") if isinstance(job, Mapping) else None)
                if not isinstance(job, Mapping) or key in completed:
                    continue
                exhausted = attempts.get(key, 0) >= max_attempts
                if not exhausted and not (capped and int(job.get("queued_ns") or 0) <= int(capped_before or 0)):
                    keep[sid] = job
                elif self._mark_unchanged_done(sid, job.get("revision"), done_rows):
                    continue
                else:
                    dropped.append({**job, "reason": "retries_exhausted" if exhausted else "daily_cap"})
            if keep != jobs:
                _write_private(self.data.root / "distill_queue.json", json.dumps(keep, sort_keys=True).encode())
        return dropped

    def _mark_unchanged_done(self, sid: str, revision: Any, done_rows: list[dict[str, Any]]) -> bool:
        """Record a queued revision as done when its content equals the session's last distilled revision."""
        from .daily import _append_jsonl, content_hash

        if isinstance(revision, bool) or not isinstance(revision, int):
            return False
        split = self.data.split_of(sid)  # route by split before opening any capture
        if not split or split.get("split") != SplitKind.DEV.value:
            return False
        last = next((r for r in reversed(done_rows) if r.get("session_id") == sid), None)
        path = next((p for p in self.data.capture_revisions(sid) if p.name == f"rev-{revision}.json.xz"), None)
        if last is None or path is None:
            return False
        try:
            digest = content_hash(self.data.read_capture(path).get("payload") or {})
        except Exception:  # an unreadable capture is left to the next pass
            return False
        if last.get("content_hash") != digest:
            return False
        _append_jsonl(self.data.root / "distilled.jsonl", {
            "session_id": sid, "revision": revision, "content_hash": digest, "at": self.clock(), "status": "done",
            "same_content_as_revision": last.get("revision"), "lessons": last.get("lessons", 0)})
        return True

    def queue_distill(self, session_id: str, revision: int, *, start: bool = True) -> dict[str, Any]:
        """Durable fallback queue. Unload only queues: its gateway is about to disappear.

        Scheduler integration may consume this intent or invoke `daily_distill` directly. Without a
        scheduler the next live sidecar drains it on `session.open`; capture never waits for a model.
        """
        with self._distill_queue_lock:
            jobs = self._read_distill_queue()
            jobs[session_id] = {"session_id": session_id, "revision": revision, "queued_at": self.clock(),
                                "queued_ns": time.time_ns()}
            _write_private(self.data.root / "distill_queue.json", json.dumps(jobs, sort_keys=True).encode())
        if start:
            self.start_background_distill()
        return {"queued": True, "session_id": session_id, "revision": revision}

    def start_background_distill(self) -> None:
        """Start at most one background drain; no session lock is held while a provider runs."""
        if self.plugin_call is None or self.config.distill_cap_usd_per_day <= 0:
            return
        if self._schedule_distill():
            return  # enabled scheduling never falls back to spending around its budget
        with self._distill_queue_lock:
            if not self._read_distill_queue():
                return
            if self._distill_worker is not None and self._distill_worker.is_alive():
                return  # the running drain picks up new intents
        dropped = self._settle_distill_queue(capped_before=time.time_ns())
        if dropped:
            self._distill_report = {"queued": False, "dropped": dropped}
        with self._distill_queue_lock:
            if not self._read_distill_queue():
                return
            if self._distill_worker is not None and self._distill_worker.is_alive():
                return
            self._distill_worker = threading.Thread(target=self._drain_distill_queue, name="evoh-daily-distill", daemon=True)
            self._distill_worker.start()

    def _schedule_distill(self) -> bool:
        if self.forced:  # controlled runs never read the user's scheduler configuration
            return False
        from .config import load_config
        from .scheduler import Scheduler, SchedulerError
        try:
            settings = load_config(cwd=self.directory).section("scheduler")
        except Exception as exc:  # unknown scheduling state: queue only, never spend around it
            self._distill_report = {"queued": False, "reason": f"scheduler configuration: {type(exc).__name__}"}
            return True
        if not settings.get("enabled", False):
            return False
        with self._distill_queue_lock:
            if not self._read_distill_queue():
                return True
        dropped = self._settle_distill_queue(capped_before=time.time_ns())
        with self._distill_queue_lock:
            jobs = self._read_distill_queue()
        pending = sorted((sid, j["revision"]) for sid, j in jobs.items() if isinstance(j, Mapping) and "revision" in j)
        if not pending:
            self._distill_report = {"queued": False, "dropped": dropped} if dropped else self._distill_report
            return True
        # The job cap comes from configuration only (never today's spend), so one pending set always
        # names one job; distill_pending still enforces the repository's daily cap when it runs.
        cap = min(self.config.distill_cap_usd_per_day, float((settings.get("daily_budgets") or {}).get("distill", 0)), .25)
        try:
            if cap < .05:
                self._distill_report = {"queued": False, "reason": "scheduler or repository daily distill cap"}
                return True
            job = Scheduler(root=self.data.root.parent.parent / "scheduler", settings=settings).enqueue(
                "distill", {"repo": str(self.directory), "data_root": str(self.data.root.parent.parent)}, cap_usd=cap,
                idempotency_key="distill:" + self.data.key + ":" + hashlib.sha256(json.dumps(pending).encode()).hexdigest()[:20])
            self._distill_report = {"scheduler_job": job, "queued": True, **({"dropped": dropped} if dropped else {})}
        except (SchedulerError, ValueError, OSError) as exc:
            self._distill_report = {"queued": False, "reason": type(exc).__name__}
        return True

    def _drain_distill_queue(self) -> None:
        try:
            # A capture can advance a revision while the prior model call is running. Drain that
            # new intent too, but never spin on capped, busy, or exhausted work.
            for _ in range(3):
                started = time.time_ns()
                report = self.daily_distill({})
                dropped = self._settle_distill_queue(capped_before=started)
                self._distill_report = {**report, **({"dropped": dropped} if dropped else {})}
                with self._distill_queue_lock:
                    remaining = self._read_distill_queue()
                if not remaining or not (report.get("distilled") or report.get("skipped_unchanged")):
                    break
        except Exception as exc:
            self._distill_report = {"errors": 1, "error": type(exc).__name__}

    def distill_queue_status(self) -> dict[str, Any]:
        with self._distill_queue_lock:
            jobs = self._read_distill_queue()
        return {"jobs": list(jobs.values()), "running": bool(self._distill_worker and self._distill_worker.is_alive()),
                "last_report": self._distill_report, "error": getattr(self, "_distill_queue_error", None)}

    def daily_distill(self, params: Mapping[str, Any]) -> dict[str, Any]:
        if self.plugin_call is None:
            raise RpcError("unavailable", "no model gateway for distillation")

        def model_fn(system: str, user: str) -> tuple[str, float | None]:
            res = self.plugin_call("generate", {"role": "distill", "model": self.distill_model, "system": [system],
                                                "messages": [{"role": "user", "text": user}],
                                                "maxOutputTokens": DISTILL_MAX_OUTPUT_TOKENS}, DISTILL_TIMEOUT_S)
            cost = res.get("cost")
            return str(res.get("text") or ""), float(cost) if isinstance(cost, (int, float)) and not isinstance(cost, bool) else None

        return distill_pending(self.data, model_fn, cap_usd_per_day=self.config.distill_cap_usd_per_day, now=self.clock(),
                               quiet_seconds=self.config.idle_minutes * 60,
                               unknown_allowance_usd=float(getattr(self.config, "distill_unknown_allowance_usd", .05)))

    def session_status(self, params: Mapping[str, Any]) -> dict[str, Any]:
        """Status never fails because an optional part (scheduler queue, card, matrix) is unreadable (P2-L2):
        that part reports `{"status": "error", "error": ...}` instead."""
        sid = str(params.get("sessionID") or "")

        def part(compute: Callable[[], Any]) -> Any:
            try:
                return compute()
            except Exception as exc:
                return {"status": "error", "error": f"{type(exc).__name__}: {str(exc)[:200]}"}

        if sid in self.sessions:
            self._persist(sid)
            self.flush(sid)
        card = part(lambda: render_card(self.config.repo_root, sid, data_root=self.data.root.parent.parent)) if sid else ""
        settings = self._settings_view(self.sessions[sid].settings) if sid in self.sessions else None
        out = {"repoKey": self.data.key, "settings": settings, "card": card if isinstance(card, str) else "",
               "configWarnings": list(self.config.warnings), "distillQueue": part(self.distill_queue_status),
               "protocol": {"sidecar": PROTOCOL_VERSION, "plugin": self.plugin_protocol, "version": SIDECAR_VERSION},
               "harnessGeneration": self.harness_generation}
        if not isinstance(card, str):
            out["cardError"] = card
        if sid in self.meta:
            out["restore"] = self.meta[sid].get("restore_error")
            out["persistence"] = {"journal_seq": self._journal_seq.get(sid, 0), "flush_error": self._flush_errors.get(sid),
                                  "mode": "snapshot" if self.forced else "journal"}
            def redaction_view() -> dict[str, Any]:
                # P3's field-level redaction fallback: whether, and how many, fields of the saved record were dropped.
                saved = self._load_record(sid)[0]
                dropped = bool(saved.get("redaction_drop"))
                return {"dropped": dropped, "dropped_fields": int(saved.get("redaction_dropped_fields") or 1) if dropped else 0}

            out["redaction"] = part(redaction_view)
            out["savedOutputs"] = len(self.meta[sid].get("saved_outputs") or ())
        if not self.forced:
            from .daily_workflows import _scheduler_status
            out.update(capabilities=part(lambda: self._capabilities(self.sessions[sid].settings if sid in self.sessions else None, fresh=True)),
                       harness=part(lambda: self._harness_provenance(fresh=True)), scheduler=part(lambda: _scheduler_status(self)))
        if not sid:
            # No session on screen yet: report what a new session will start with.
            s = self._settings("")
            splits = self.data.root / "splits.jsonl"
            out["defaults"] = {
                "profile": s.profile.value, "capture": s.features.capture, "arm": s.arm.value, "forced": s.forced,
                "captured_sessions": part(lambda: sum(1 for line in splits.read_text(encoding="utf-8").splitlines() if line.strip())
                                          if splits.is_file() else 0),
            }
        return out

    def _telemetry_on(self) -> bool:
        return not (self.forced and not self.forced.get("persist", True))

    def rlm_query(self, params: Mapping[str, Any]) -> dict[str, Any]:
        # Queries in different sessions share the daily cap. Serialize the simple check/run/charge
        # transition in this process (cross-process reservations are explicitly out of scope).
        with self._rlm_lock:
            return self._rlm_query(params)

    def _rlm_query(self, params: Mapping[str, Any]) -> dict[str, Any]:
        from .rlm_tool import MIN_CALL_RESERVE_USD, render_rlm_result, run_rlm_query

        sess = self._session(params)
        sid = sess.session_id
        if "evoh_rlm_query" not in sess.settings.tools():
            raise RpcError("not_enabled", "rlm_query is not enabled for this session")
        if self.plugin_call is None:
            raise RpcError("unavailable", "no model gateway for rlm_query")
        cap = float(self.forced.get("rlm_cap_usd", self.config.rlm_session_cap_usd))
        spent = self.data.spend_for_session(sid)
        daily_remaining = math.inf if self.forced else max(0.0, float(getattr(self.config, "rlm_cap_usd_per_day", 2.0))
            - self.data.spend_on_day("rlm") - self.data.spend_on_day("program"))
        remaining = max(0.0, min(cap - spent, daily_remaining))
        if remaining < MIN_CALL_RESERVE_USD:
            result = {"ok": False, "status": "budget_exhausted", "answer": "rlm_query session or daily cap reached.", "cost_usd": 0.0}
            return result | {"output": render_rlm_result(result)}
        unknown_before = int(self.subcall_tally(sid)["unknown_cost_calls"])
        result = run_rlm_query(
            question=str(params.get("question") or ""),
            sources=[str(s) for s in params.get("sources") or []],
            root=sess.root,
            plugin_call=self.plugin_call,
            budget_usd=remaining,
            session_id=sid,
            root_model=self.model_setting("rlm_root_model", lambda: daily_model("rlm_root", repo_config=self.config)).canonical,
            sub_model=self.model_setting("rlm_sub_model", lambda: daily_model("rlm_sub", repo_config=self.config)).canonical,
            # Saved tool output is shared by all OpenCode sessions: only this session's own files.
            saved_outputs=list(self.meta[sid].get("saved_outputs") or ()),
        )
        # run_rlm_query charges every unknown/failed dispatched call at its allowance.
        result = {**result, "cost_unknown_calls": int(self.subcall_tally(sid)["unknown_cost_calls"]) - unknown_before}
        self.data.ensure()
        self.data.record_spend("rlm", result.get("cost_usd", 0.0), session_id=sid,
                               cost_unknown_calls=result["cost_unknown_calls"], unknown_cost_charged=True)
        m = self.meta[sid]
        m["rlm_calls"] = int(m.get("rlm_calls", 0)) + 1
        # B-8: every root turn of every rlm_query call is logged (bounded text), never just a count.
        for t in result.get("turns_log") or ():
            row = {"call": m["rlm_calls"], **t}
            if len(m["rlm_turns"]) < 400:
                m["rlm_turns"].append(row)
            if self._telemetry_on():
                self.data.append_telemetry(sid, {"at": self.clock(), "kind": "rlm_root_turn", **row})
        self._persist(sid)
        return result | {"output": render_rlm_result(result)}

    def program_run(self, params: Mapping[str, Any]) -> dict[str, Any]:
        with self._rlm_lock:
            return self._program_run(params)

    def _program_run(self, params: Mapping[str, Any]) -> dict[str, Any]:
        """Execute a delivered C11 program (`evoh_program(name, args)`) on the sandboxed worker (D-6).

        Refused unless this session's tools include `evoh_program`. The program comes from the
        delivered set pinned at start-up (`.evoh/programs/`). A per-call ledger enforces the
        program's declared limits (requests = `max_sub_calls`, output tokens = `max_sub_calls *`
        the PROVIDER limit `program_provider_output_limit`, wall seconds) and settles each sub-call with
        the usage its reply reported; the session's dollar cap and the run's sub-call envelope bound
        sub-call spend. The sub-call model is the forced `program_sub_model` (the stream's role map),
        else the daily `program_sub` model (`profiles.daily_model`). Output reaches the executor only when accepted
        (abstention or oracle-verified); records spend, content hash, result digest and an
        observed-application event.

        Locality (LID-5): the forced setting `program_locality` (`bounded`, the default, or `unbounded`) reaches
        the program as `context["locality"]` and sets the per-sub-call input bound (`locality_input_bound`: the
        program's `max_input_chars`, or the declared ablation bound when unbounded). Each record carries
        `locality`, `input_bound_chars`, every sub-call input's digest and size (`subcall_inputs`), the counts of
        sub-calls dispatched, answered and refused and of linked / unlinked checks (`subcalls_dispatched`, ...),
        and the sub-call checks with their ground-truth labels. A `path` input may name this session's saved tool output.
        """
        sess = self._session(params)
        sid = sess.session_id
        if PROGRAM_TOOL not in sess.settings.tools():
            raise RpcError("not_enabled", "evoh_program is not enabled for this session")
        prog_name = str(params.get("name") or "").strip()
        spec = self.programs.get(prog_name)
        if spec is None:
            known = ", ".join(sorted(self.programs)) or "none delivered"
            raise RpcError("not_found", f"C11 program {prog_name!r} not found (available: {known})")
        prog_args = params.get("args") if isinstance(params.get("args"), Mapping) else {}
        # The executor's own call ordinal (hook calls are numbered apart: `-hook-<name>-<n>`), the same with hooks off.
        call_no = sum(1 for c in self.meta[sid]["program_calls"] if c.get("invoked_by", "executor") == "executor") + 1
        res, record = self._execute_program(sess, spec, prog_args,
                                            rollout_id=f"prog-{hashlib.sha256(sid.encode()).hexdigest()[:8]}-{call_no}",
                                            saved_outputs=list(self.meta[sid].get("saved_outputs") or ()), invoked_by="executor")
        self._record_program_call(sid, spec, res, record, application=True)
        # Only accepted output reaches the executor; a rejected answer becomes an explicit abstention. The sub-call
        # check rows (ground-truth labels and answers) stay in the session record, never in the reply.
        reply = {k: v for k, v in res.to_dict().items() if k not in PRIVATE_RESULT_FIELDS} | {
            "cost_usd": record["cost_usd"], "result_digest": record["result_digest"],
            "output": json.dumps(res.executor_view(), indent=1, default=str)}
        if not res.accepted:
            reply["pointers"] = []
        return reply

    def _execute_program(self, sess: ExecutorSession, spec: Any, prog_args: Mapping[str, Any], *, rollout_id: str,
                         saved_outputs: list[str], invoked_by: str,
                         extra: Mapping[str, Any] | None = None) -> tuple[Any, dict[str, Any]]:
        """Run one C11 program for session `sess` and build its record (`call` is set when it is recorded): the one
        execution path of `evoh_program` and of hooks (same runtime, sandbox, limits, ledger, envelope, locality and
        oracle gating). The caller holds `_rlm_lock`; no session bookkeeping is read or written here."""
        from .ledger import ObservableUnits, ReportedUsageLedger
        from .programs import CHARS_PER_TOKEN, ProgramRuntime, locality_input_bound, program_provider_output_limit
        from .rlm_runtime import GatewaySubCallBridge

        sid = sess.session_id
        lim = spec.limits
        provider_limit = program_provider_output_limit(lim)
        locality = self.program_locality
        input_bound = locality_input_bound(lim, locality)
        model = self.model_setting("program_sub_model", lambda: daily_model("program_sub", repo_config=self.config))
        cap_usd = float(self.forced.get("program_cap_usd", 0.25))
        spent_before = self.data.spend_for_session(sid)
        if not self.forced:
            remaining = max(0.0, self.config.rlm_cap_usd_per_day - self.data.spend_on_day("rlm") - self.data.spend_on_day("program"))
            cap_usd = min(cap_usd, spent_before + remaining)
        spend = {"usd": 0.0, "calls": 0, "tokens": 0, "unknown": 0, "refused": 0}
        lock = threading.Lock()
        dispatch_lock = threading.Lock()
        system_prompt = spec.contract.sub_call_contract.strip() if spec.contract else ""
        # Requests and output tokens are the program's declared caps (output tokens at the provider
        # limit the request carries); each reservation holds at most the program's wall limit (the
        # deadline, worker timeout and CPU rlimit bound the real wall time).
        ledger = ReportedUsageLedger(ObservableUnits(requests=lim.max_sub_calls, max_output_tokens=max(1, lim.max_sub_calls * provider_limit),
                                                     wall_seconds=float(lim.timeout_s) * max(1, lim.max_sub_calls)))

        def _program_sub_handler(prompt: str, role: str, m: Any) -> str:
            if self.plugin_call is None:
                raise RuntimeError("no model gateway for program sub-calls")
            with lock:
                # This lane uses the declared small pre-call estimate, not the stream's full
                # reservation machinery. An unknown charge is still settled at the allowance.
                reserve = ENVELOPE_CALL_RESERVE_USD
                if spent_before + spend["usd"] + reserve > cap_usd + 1e-9:
                    raise RuntimeError(f"program sub-call refused: session program cap ${cap_usd:.2f} reached")
            # The provider limit reaches the provider request (the plugin maps it to `maxTokens`).
            try:
                res = self.plugin_call(
                    "generate",
                    {"role": "program_sub", "model": m.canonical, "system": [system_prompt],
                     "messages": [{"role": "user", "text": prompt[:input_bound]}], "sessionID": sid,
                     "maxOutputTokens": provider_limit},
                    min(120.0, max(5.0, float(lim.timeout_s))),
                )
            except SubcallRefusedError:
                with lock:
                    spend["refused"] += 1  # never dispatched: no spend
                raise
            except BaseException:
                with lock:
                    spend["calls"] += 1
                    spend["unknown"] += 1  # a failed or timed-out call may still have been billed
                    spend["usd"] += UNKNOWN_COST_ALLOWANCE_USD
                raise
            cost = res.get("cost")
            known = isinstance(cost, (int, float)) and not isinstance(cost, bool) and math.isfinite(float(cost)) and cost >= 0
            tok = res.get("tokens") if isinstance(res.get("tokens"), Mapping) else {}
            with lock:
                if known:
                    spend["usd"] += max(0.0, float(cost))
                else:
                    spend["unknown"] += 1
                    spend["usd"] += UNKNOWN_COST_ALLOWANCE_USD
                spend["calls"] += 1
                if isinstance(tok.get("output"), (int, float)):
                    spend["tokens"] += int(tok["output"])
            # Settle the provider's reported usage, not an estimate from the truncated answer.
            ledger.report_usage(output_tokens=tok.get("output"), reasoning_tokens=tok.get("reasoning"),
                                input_tokens=tok.get("input"), cost_usd=float(cost) if known else None)
            return str(res.get("text") or "")[: lim.max_tokens_per_call * CHARS_PER_TOKEN]

        def _sub_handler(prompt: str, role: str, m: Any) -> str:
            with dispatch_lock:
                return _program_sub_handler(prompt, role, m)

        bridge = GatewaySubCallBridge(
            ledger=ledger,
            model=model,
            role="program_sub",
            task_id=sid,
            max_sub_calls=lim.max_sub_calls,
            max_output_tokens_per_call=provider_limit,
            per_call_timeout_s=float(lim.timeout_s),
            custom_handler=_sub_handler,
            system_prompt=system_prompt or "C11 program sub-call.",
            replayed=False,
        )
        res = ProgramRuntime().execute(spec, args=prog_args, workspace_root=sess.root, bridge=bridge, rollout_id=rollout_id,
                                       locality=locality, saved_outputs=list(saved_outputs))
        self.data.ensure()
        self.data.record_spend("program", spend["usd"], session_id=sid, program=spec.name, program_hash=spec.content_hash,
                               cost_unknown_calls=spend["unknown"], unknown_cost_charged=True)
        committed = ledger.committed()
        record = {
            "at": self.clock(), "call": None, "program": spec.name, "program_hash": spec.content_hash, "source": spec.source,
            # Who chose this call: the executor (`evoh_program`) or a harness hook (`hook:<name>`, Q2a).
            "invoked_by": invoked_by,
            # `ok` is the accepted outcome (an oracle rejection is a failed call); `executed_ok` is execution.
            "ok": res.accepted, "accepted": res.accepted, "executed_ok": res.ok, "oracle_rejected": res.oracle_rejected,
            "abstained": res.abstained, "oracle_verified": res.oracle_verified, "oracle_kind": res.oracle_kind,
            "oracle_claims": dict(res.oracle_claims),
            "result_digest": res.result_digest(), "sub_calls": res.sub_calls_used, "cost_usd": round(spend["usd"], 6),
            "cost_unknown_calls": spend["unknown"], "refused_sub_calls": spend["refused"], "sub_call_model": model.canonical,
            "ledger": {"requests": committed.requests, "max_output_tokens": committed.max_output_tokens,
                       "wall_seconds": round(committed.wall_seconds, 3)},
            "limits": dict(res.limits), "limit_violations": list(res.limit_violations), "wall_s": res.wall_s,
            "verified_pointers": len(res.verified_pointers), "invalid_pointers": len(res.invalid_pointers),
            "subcall_checks": [dict(c) for c in res.subcall_checks], "error": res.error[:300], "sandboxed": res.sandboxed,
            "args_digest": hashlib.sha256(json.dumps(prog_args, sort_keys=True, default=str).encode()).hexdigest()[:16],
            "locality": res.locality, "input_bound_chars": res.input_bound_chars,
            "subcall_inputs": [dict(s) for s in res.subcall_inputs],
            # From the host broker: dispatched (to the model), answered and refused sub-calls; linked / unlinked checks.
            **{k: int(res.subcall_counts.get(k, 0)) for k in ("subcalls_dispatched", "subcalls_answered", "subcalls_refused",
                                                              "checks_linked", "checks_unlinked")},
            "artifacts": dict((res.sources or {}).get("artifacts") or {}),
            **dict(extra or {}),
        }
        return res, record

    def _record_program_call(self, sid: str, spec: Any, res: Any, record: dict[str, Any], *, application: bool) -> None:
        """Append one program record (numbered here) and its telemetry; for the executor's own call also the observed
        application (§2.3). A hook's call is not an application: the executor did not choose it. The caller holds the
        session lock."""
        m = self.meta[sid]
        record["call"] = len(m["program_calls"]) + 1
        if len(m["program_calls"]) < MAX_PROGRAM_RECORDS:
            m["program_calls"].append(record)
        app_row = None
        if application:
            # Observed application (§2.3): the executor called the program; outcome association comes later.
            app_row = {"at": record["at"], "item": f"program:{spec.name}@{spec.content_hash}", "kind": "application",
                       "via": PROGRAM_TOOL, "call": record["call"], "ok": res.accepted}
            if len(m["applications"]) < MAX_PROGRAM_RECORDS:
                m["applications"].append(app_row)
        if self._telemetry_on():
            self.data.append_telemetry(sid, {"kind": "program_call", **record})
            if app_row is not None:
                self.data.append_telemetry(sid, {**app_row, "kind": "observed_application", "channel": "application"})
        m["last_activity_at"] = self.clock()
        self._persist(sid)

    def sources_load(self, params: Mapping[str, Any]) -> dict[str, Any]:
        """Workspace files for a Code Mode script (RQ-A2 `codemode` arm): rlm_query's loader, read-only.

        Same confinement and limits as `evoh_rlm_query` (session root and this session's own saved tool
        output, sensitive paths refused, JFR converted to text), so both tool arms see the same evidence.
        """
        from .rlm_tool import load_sources

        if not self.forced.get("codemode_sources"):
            raise RpcError("not_enabled", "Code Mode sources are enabled only in controlled codemode runs")
        sess = self._session(params)
        files, omitted = load_sources([str(s) for s in params.get("sources") or []], sess.root,
                                      saved_outputs=list(self.meta[sess.session_id].get("saved_outputs") or ()))
        m = self.meta[sess.session_id]
        m["codemode_source_calls"] = int(m.get("codemode_source_calls", 0)) + 1
        self._persist(sess.session_id)
        return {"files": files, "omitted": omitted}

    # ---- C11 hooks (pre-Stage-B Q2a; policy, triggers, caps and the C10 interaction: `core/c11_hooks.py`) ----------
    #
    # Locks: `_hooks_lock` guards only the invocation counts and the journal (a leaf lock). A hook's bookkeeping runs
    # under the session lock and its program under `_rlm_lock`, never both at once (an executor `program.run` takes
    # them in the order session -> rlm), so a hook cannot deadlock with the executor and never blocks renders.

    def _load_hooks(self) -> None:
        """Freeze the run's hooks policy: controlled runs only, never with the forced `c11_hooks: false`. The first
        sidecar of a run validates the delivered policy against the delivered programs and pins it in the run
        journal; a restarted sidecar uses the pinned policy. The document must be the launcher's validated tree's
        (its digest is the forced `c11_hooks_sha256`). An invalid or foreign document is refused as a whole."""
        from . import c11_hooks as H

        if not self.forced:
            self.hooks_provenance = {"source": "inactive", "reason": "hooks run only in controlled runs"}
            return
        if self.forced.get("c11_hooks") is False:
            self.hooks_provenance = {"source": "disabled", "reason": "forced setting c11_hooks: false"}
            return
        if not self._settings("").features.programs:
            self.hooks_provenance = {"source": "inactive", "reason": "C11 programs are off in this run"}
            return
        path = self.directory / H.DELIVERED_C11_HOOKS_REL
        journal = self.data.root / H.HOOKS_JOURNAL
        rows = H.read_hook_journal(journal)
        pinned = H.pinned_policy_doc(rows)
        prov: dict[str, Any] = {"path": str(path), "schema": H.C11_HOOKS_SCHEMA, "errors": [],
                                "expected_sha256": self.forced.get("c11_hooks_sha256")}
        delivered: Any = None
        read_error = None
        if path.is_file():
            try:
                delivered = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                read_error = f"unreadable: {type(exc).__name__}: {str(exc)[:200]}"
        expected = self.forced.get("c11_hooks_sha256")
        if pinned is not None:
            doc, pinned_sha = pinned
            prov["source"] = "pinned"
            if not (isinstance(delivered, Mapping) and H.policy_sha256(delivered) == pinned_sha):
                prov["errors"].append("the delivered policy changed after the run started; the policy pinned at "
                                      "start-up is used")
        elif not path.is_file():
            self.hooks_provenance = {**prov, "source": "refused" if expected else "absent",
                                     **({"errors": [f"the validated tree's policy (sha256 {expected}) was not delivered"]}
                                        if expected else {})}
            return
        elif read_error is not None:
            self.hooks_provenance = {**prov, "source": "refused", "errors": [read_error]}
            return
        else:
            doc = delivered
            prov["source"] = "delivered"
        # Only the launcher's validated tree's policy runs (L1): a document with another digest is refused whole.
        got = H.policy_sha256(doc) if isinstance(doc, Mapping) else ""
        if not isinstance(expected, str) or got != expected:
            why = ("the launcher passed no digest of the validated tree's policy (forced c11_hooks_sha256)" if expected is None
                   else "the validated tree has no hooks policy" if expected == ""
                   else f"the policy's sha256 {got or 'none'} is not the validated tree's {expected}")
            self.hooks_provenance = {**prov, "source": "refused", "errors": prov["errors"] + [why]}
            return
        inputs = {name: spec.contract.inputs for name, spec in self.programs.items() if spec.contract is not None}
        errs = H.validate_c11_hooks_policy(doc, programs=inputs)
        if errs:
            self.hooks_provenance = {**prov, "source": "refused", "errors": prov["errors"] + errs}
            return
        policy = H.c11_hooks_policy_from_doc(doc, programs=inputs)
        if pinned is None:
            self.data.ensure()
            H.append_hook_journal(journal, {"event": "policy_pinned", "at": self.clock(), "doc": doc, "sha256": policy.sha256})
        self.hooks_policy = policy
        self._hook_counts = H.invocation_counts(rows)
        failing = self.forced.get("baseline_failing_tests")
        self._hook_start_failures = H.baseline_identities(failing) if failing is not None else None
        self.hooks_provenance = {**prov, "sha256": policy.sha256, "c10_active": self._c10_active(),
                                 "start_state_failures": len(self._hook_start_failures) if failing is not None else None}
        if policy.hook_for("finish_requested") is not None and self._c10_active():
            self._hooks_baseline = self._load_hooks_baseline(first=pinned is None)

    def _c10_active(self) -> bool:
        """C10 runs for this run: the launcher froze a valid C10 policy with C10 on (forced `c10_active: true`). Only
        then can a finish-hook result reach the executor (in a C10 continuation)."""
        return self.forced.get("c10_active") is True

    def _load_hooks_baseline(self, *, first: bool) -> dict[str, str] | None:
        """The start state's non-test Java sources (rel path -> text), snapshotted by the run's FIRST sidecar at start-up
        and pinned (gzip) beside the journal, so a restarted sidecar compares with the state its run started from.
        None (and a provenance error) when a later sidecar finds no readable snapshot: snapshotting then would capture
        the executor's edits."""
        import gzip

        from . import c11_hooks as H
        from .programs import collect_java_sources

        path = self.data.root / H.HOOKS_BASELINE
        if not first:
            try:
                doc = json.loads(gzip.decompress(path.read_bytes()).decode("utf-8"))
                if doc.get("schema") == H.BASELINE_SCHEMA and isinstance(doc.get("files"), dict):
                    return {str(k): str(v) for k, v in doc["files"].items()}
            except (OSError, EOFError, UnicodeDecodeError, ValueError, AttributeError):
                pass
            self.hooks_provenance.setdefault("errors", []).append("the pinned start-state snapshot is missing or unreadable; "
                                                                   "finish hooks have no input")
            return None
        files, report = collect_java_sources(self._session_root())
        files = {rel: text for rel, text in files.items() if not H._is_test_path(rel)}
        self.data.ensure()
        _write_private(path, gzip.compress(json.dumps({"schema": H.BASELINE_SCHEMA, "at": self.clock(), "files": files,
                                                       "report": report}, sort_keys=True).encode("utf-8"), mtime=0))
        return files

    def _hooks_view(self) -> dict[str, Any]:
        """Provenance of the run's hooks policy and the invocations so far (hello, session records)."""
        with self._hooks_lock:
            counts = dict(self._hook_counts)
        pol = self.hooks_policy
        out: dict[str, Any] = {**self.hooks_provenance, "enabled": pol is not None}
        if pol is not None:
            out.update(policy=pol.to_dict(), invocations={h.name: counts.get(h.name, 0) for h in pol.hooks},
                       baseline_files=len(self._hooks_baseline) if self._hooks_baseline is not None else None)
        return out

    def _hook_triggers(self, sess: ExecutorSession) -> list[str]:
        """The triggers active for this session: none unless the run froze a valid policy and the session has
        `evoh_program` (programs on); only enabled hooks whose program was delivered."""
        pol = self.hooks_policy
        if pol is None or PROGRAM_TOOL not in sess.settings.tools():
            return []
        return sorted({h.trigger for h in pol.enabled_hooks() if h.program in self.programs})

    def _hook_used(self, hook: Any) -> int:
        with self._hooks_lock:
            return self._hook_counts.get(hook.name, 0)

    def _reserve_hook(self, sid: str, hook: Any) -> int | None:
        """Claim one invocation of `hook` (its ordinal), journaled durably BEFORE the program runs; None at the cap.
        A failed journal write raises: the program then does not run (a cap is never exceeded unrecorded)."""
        from . import c11_hooks as H

        with self._hooks_lock:
            n = self._hook_counts.get(hook.name, 0)
            if n >= hook.max_per_run:
                return None
            self.data.ensure()
            H.append_hook_journal(self.data.root / H.HOOKS_JOURNAL, {
                "event": "invoked", "at": self.clock(), "session_id": sid, "hook": hook.name, "trigger": hook.trigger,
                "program": hook.program, "n": n + 1, "max_per_run": hook.max_per_run})
            self._hook_counts[hook.name] = n + 1
            return n + 1

    def _hook_event(self, sid: str, row: Mapping[str, Any]) -> None:
        """One hook event in the session record (bounded) and the telemetry; the caller holds the session lock."""
        ev = {"at": self.clock(), **row}
        log = self.meta[sid].setdefault("hook_events", [])
        if len(log) < MAX_HOOK_EVENTS:
            log.append(ev)
        if self._telemetry_on():
            self.data.ensure()
            self.data.append_telemetry(sid, {"kind": "c11_hook", **ev})

    def _clear_hook_slot(self, sid: str, name: str, reason: str) -> None:
        slot = self.meta[sid].setdefault("hook_slots", {}).pop(name, None)
        if slot is not None:
            self._hook_event(sid, {"hook": name, "trigger": slot.get("trigger"), "event": "cleared", "reason": reason,
                                   "deliveries": int(slot.get("deliveries") or 0), "calls": slot.get("calls")})

    def _hooks_on_observe(self, sess: ExecutorSession, checks: list[dict[str, Any]], params: Mapping[str, Any],
                          saved: list[str]) -> int | None:
        """`test_command_failed`: a newer test or build result clears the triage slot; a failed one queues the hook
        (its inputs: the call's saved full output, else its observed output). Returns the session's queued triggers
        (None when hooks are inactive for the session). The caller holds the session lock."""
        from . import c11_hooks as H

        triggers = self._hook_triggers(sess)
        if not triggers:
            return None
        sid = sess.session_id
        m = self.meta[sid]
        build = [c for c in checks if c.get("kind") in ("compile", "tests")]
        hook = self.hooks_policy.hook_for("test_command_failed")
        if hook is not None and "test_command_failed" in triggers and build:
            gen = m.setdefault("hook_generation", {})
            gen[hook.trigger] = int(gen.get(hook.trigger, 0)) + 1
            self._clear_hook_slot(sid, hook.name, "a newer test or build result")
            if any(c.get("status") == "failed" for c in build):
                tool_input = params.get("input") if isinstance(params.get("input"), Mapping) else {}
                command = str(tool_input.get("command") or "")[:200]
                offers = H.test_failure_offers(output=str(params.get("output") or ""), saved_outputs=saved)
                spec = self.programs[hook.program]
                declared = spec.contract.inputs if spec.contract else ()
                args = H.program_args(hook.trigger, offers, declared)
                base = {"hook": hook.name, "trigger": hook.trigger, "program": hook.program}
                missing = H.missing_required(declared, args)
                if not args or missing:
                    self._hook_event(sid, {**base, "event": "skipped", "reason": "no_input",
                                           "detail": f"missing required input(s) {missing}" if args else
                                           "the failing command left no output to triage"})
                elif (counts := self._start_state_only(sess, spec, args, saved)) is not None:
                    self._hook_event(sid, {**base, "event": "skipped", "reason": "baseline_only", **counts,
                                           "detail": "every failure of the command is a start-state failure"})
                elif self._hook_used(hook) >= hook.max_per_run:
                    self._hook_event(sid, {**base, "event": "skipped", "reason": "cap_reached",
                                           "max_per_run": hook.max_per_run})
                else:
                    source = "saved_output" if "log_path" in args else "observed_output"
                    m.setdefault("hook_pending", []).append({
                        **base, "args": args, "command": command, "generation": gen[hook.trigger],
                        "inputs": {"source": source, "log_chars": len(str(args.get("log_text") or ""))}})
                    self._hook_event(sid, {**base, "event": "queued", "inputs": {"source": source},
                                           "start_state_failures": "known" if self._hook_start_failures is not None else "unknown"})
        return len(m.get("hook_pending") or ())

    def _start_state_only(self, sess: ExecutorSession, spec: Any, args: Mapping[str, Any],
                          saved: list[str]) -> dict[str, int] | None:
        """`{records, start_state}` when the kernel's parse of the log the program would read holds failure records
        and every one is a start-state failure (decision 2a: the hook does not fire); else None (some failure is
        new, nothing parses, or the start state's failing tests are unknown)."""
        from . import c11_hooks as H
        from .programs import load_program_artifacts, program_log_text

        if not self._hook_start_failures:
            return None
        try:
            log = program_log_text(args, load_program_artifacts(spec, args, sess.root, saved_outputs=saved))
        except (OSError, ValueError):
            return None
        records, old = H.failure_counts(log, self._hook_start_failures)
        return {"records": records, "start_state": old} if records and old == records else None

    def session_hooks(self, params: Mapping[str, Any]) -> dict[str, Any]:
        """Run this session's queued hook triggers (`event: "observed"`, after `session.observe` returned
        `hooksPending`), or first derive the finish trigger (`event: "finish_requested"`, from the plugin's idle
        hook, before the session goes idle and so before the C10 decision). Takes the session lock only for
        bookkeeping; programs run under `_rlm_lock` like `evoh_program`."""
        sid = str(params.get("sessionID") or "")
        if not sid:
            raise RpcError("bad_request", "sessionID required")
        event = str(params.get("event") or "observed")
        if event not in ("observed", "finish_requested"):
            raise RpcError("bad_request", f"unknown hook event {event!r}")
        with self.lock_for(sid):
            sess = self._session(params)
            if not self._hook_triggers(sess):
                return {"active": False, "ran": [], "harnessGeneration": self.harness_generation}
            if event == "finish_requested":
                self._queue_finish(sess)
            work = list(self.meta[sid].pop("hook_pending", None) or ())
            self._persist(sid)
        ran = [self._run_hook_item(sess, item) for item in work]
        return {"active": True, "ran": ran, "harnessGeneration": self.harness_generation}

    def _queue_finish(self, sess: ExecutorSession) -> None:
        """`finish_requested`: at most once per turn (a second idle without a render in between is skipped); a later
        finish request clears the slot shown in the turn before; inputs are the production methods the change edited
        since the start state. The caller holds the session lock."""
        from . import c11_hooks as H
        from .programs import collect_java_sources

        hook = self.hooks_policy.hook_for("finish_requested")
        if hook is None or hook.program not in self.programs:
            return
        sid = sess.session_id
        m = self.meta[sid]
        base = {"hook": hook.name, "trigger": hook.trigger, "program": hook.program}
        renders = int(m.get("hooks_renders") or 0)
        if m.get("hooks_finish_render") is not None and m["hooks_finish_render"] == renders:
            self._hook_event(sid, {**base, "event": "skipped", "reason": "same_turn",
                                   "detail": "no model request since the last finish request"})
            return
        m["hooks_finish_render"] = renders
        self._clear_hook_slot(sid, hook.name, "the next finish request")
        if not self._c10_active():
            self._hook_event(sid, {**base, "event": "skipped", "reason": "no_c10_policy",
                                   "detail": "C10 is off or the tree delivers no C10 policy: no continuation could show "
                                             "the result"})
            return
        if self._hook_used(hook) >= hook.max_per_run:
            self._hook_event(sid, {**base, "event": "skipped", "reason": "cap_reached", "max_per_run": hook.max_per_run})
            return
        if self._hooks_baseline is None:
            self._hook_event(sid, {**base, "event": "skipped", "reason": "no_input", "detail": "no start-state snapshot"})
            return
        current, _report = collect_java_sources(sess.root)
        cands = H.edited_methods(self._hooks_baseline, current)
        if not cands:
            self._hook_event(sid, {**base, "event": "skipped", "reason": "no_input",
                                   "detail": "the change edits no production Java method"})
            return
        m.setdefault("hook_pending", []).append({**base, "candidates": [c.to_dict() for c in cands]})
        self._hook_event(sid, {**base, "event": "queued", "candidates": len(cands)})

    def _run_hook_item(self, sess: ExecutorSession, item: Mapping[str, Any]) -> dict[str, Any]:
        """Invoke one queued hook: one program call (a test failure) or one per edited method up to the cap (a finish
        request). Each call is reserved and journaled first, runs like `evoh_program`, is recorded with
        `invoked_by: "hook:<name>"`, and only accepted output becomes the hook's slot."""
        from . import c11_hooks as H

        sid = sess.session_id
        hook = next(h for h in self.hooks_policy.hooks if h.name == item["hook"])
        spec = self.programs.get(hook.program)
        base = {"hook": hook.name, "trigger": hook.trigger, "program": hook.program}
        declared = spec.contract.inputs if spec is not None and spec.contract is not None else ()
        lines: list[str] = []
        calls: list[int] = []
        outcomes: list[dict[str, Any]] = []
        targets: list[Any] = list(item.get("candidates") or [None])
        for cand in targets:
            with self.lock_for(sid):
                if spec is None:
                    self._hook_event(sid, {**base, "event": "skipped", "reason": "program_unavailable"})
                    self._persist(sid)
                    break
                remaining = self._hook_remaining_s(sid)
                timeout = H.hook_timeout_s(spec.limits.timeout_s, remaining_s=remaining)
                if timeout is None:
                    self._hook_event(sid, {**base, "event": "skipped", "reason": "no_time",
                                           "remaining_s": round(remaining, 3) if remaining is not None else None,
                                           "detail": "too little of the episode's wall time is left for a hook run"})
                    self._persist(sid)
                    break
                try:
                    n = self._reserve_hook(sid, hook)
                except OSError as exc:
                    self._hook_event(sid, {**base, "event": "skipped", "reason": "journal_error",
                                           "detail": f"{type(exc).__name__}: {str(exc)[:160]}"})
                    self._persist(sid)
                    break
                if n is None:
                    self._hook_event(sid, {**base, "event": "skipped", "reason": "cap_reached", "max_per_run": hook.max_per_run})
                    self._persist(sid)
                    break
                if cand is None:
                    args = dict(item.get("args") or {})
                    inputs = dict(item.get("inputs") or {})
                else:
                    target = H.EditedMethod(**cand)
                    args = H.program_args(hook.trigger, H.finish_offers(target), declared)
                    inputs = {"class_name": args["class_name"], "method_name": args["method_name"], "file": cand["file"],
                              "line": cand["line"], "change": cand["change"]}
                saved = list(self.meta[sid].get("saved_outputs") or ())
                self._hook_event(sid, {**base, "event": "invoked", "n": n, "max_per_run": hook.max_per_run, "inputs": inputs,
                                       "timeout_s": timeout})
                self._persist(sid)
            res: Any = None
            record: dict[str, Any] | None = None
            error = ""
            t0 = time.monotonic()
            try:
                with self._rlm_lock:
                    res, record = self._execute_program(
                        sess, self._wall_bounded(spec, timeout), args,
                        rollout_id=f"prog-{hashlib.sha256(sid.encode()).hexdigest()[:8]}-hook-{hook.name}-{n}",
                        saved_outputs=saved, invoked_by=f"hook:{hook.name}",
                        extra={"hook": hook.name, "trigger": hook.trigger, "hook_invocation": n, "hook_inputs": inputs,
                               "hook_timeout_s": timeout})
            except Exception as exc:  # recorded; a hook never fails the executor's request
                error = f"{type(exc).__name__}: {str(exc)[:200]}"
            outcome, new_lines, reason, shown = self._hook_outcome(sess, hook, spec, args, saved, res, error, item, cand)
            wall = round(time.monotonic() - t0, 3)
            with self.lock_for(sid):
                if record is not None:
                    if shown is not None:  # decision 2a: what the block showed of the answer's records
                        record["hook_records"] = dict(shown)
                    self._record_program_call(sid, spec, res, record, application=False)
                    calls.append(int(record["call"]))
                self._hook_event(sid, {**base, "event": "completed" if outcome in ("verified", "abstained") else "withheld",
                                       "n": n, "call": record["call"] if record is not None else None, "outcome": outcome,
                                       "presented": bool(new_lines), "reason": reason, "wall_s": wall,
                                       **({"records": dict(shown)} if shown is not None else {})})
                self._persist(sid)
            lines.extend(new_lines)
            outcomes.append({"n": n, "call": record["call"] if record is not None else None, "outcome": outcome,
                             "presented": bool(new_lines), "wall_s": wall})
        if lines:
            with self.lock_for(sid):
                m = self.meta[sid]
                if item.get("generation") is not None and (m.get("hook_generation") or {}).get(hook.trigger) != item["generation"]:
                    self._hook_event(sid, {**base, "event": "cleared", "reason": "a newer test or build result arrived "
                                           "while the hook ran", "deliveries": 0, "calls": calls})
                else:
                    budget = self.hooks_policy.max_injected_chars - len(H.HOOK_BLOCK_HEADER) - 1
                    kept, omitted = H.bound_lines(lines, budget)
                    if kept:
                        m.setdefault("hook_slots", {})[hook.name] = {
                            **base, "calls": calls, "lines": kept, "chars": len("\n".join(kept)), "omitted_lines": omitted,
                            "ready_at": self.clock(), "deliveries": 0, "first_delivered_turn": None}
                    self._hook_event(sid, {**base, "event": "ready" if kept else "omitted", "calls": calls,
                                           "chars": len("\n".join(kept)), "omitted_lines": omitted,
                                           **({} if kept else {"reason": "the slot does not fit max_injected_chars"})})
                self._persist(sid)
        return {**base, "calls": calls, "presented": bool(lines), "outcomes": outcomes}

    def _hook_remaining_s(self, sid: str) -> float | None:
        """Seconds left of the current episode's wall time: the launcher's `run_wall_s` (each `opencode run` episode,
        a C10 continuation included, has its own) less the time since the episode's first model request; None
        without the setting. The caller holds the session lock."""
        wall = self.forced.get("run_wall_s")
        if wall is None:
            return None
        started = self.meta[sid].get("hooks_episode_at")
        return float(wall) - (self.clock() - float(started)) if started is not None else float(wall)

    @staticmethod
    def _wall_bounded(spec: Any, timeout_s: float) -> Any:
        """`spec` with its contract's `timeout_s` lowered to `timeout_s` (the sandbox, the sub-calls and the wall check
        all read it); the content hash is unchanged, so records still name the delivered program."""
        if spec.contract is None or spec.limits.timeout_s <= timeout_s:
            return spec
        return replace(spec, contract=replace(spec.contract, limits=replace(spec.limits, timeout_s=float(timeout_s))))

    def _hook_outcome(self, sess: ExecutorSession, hook: Any, spec: Any, args: Mapping[str, Any], saved: list[str], res: Any,
                      error: str, item: Mapping[str, Any], cand: Any) -> tuple[str, list[str], str, dict[str, int] | None]:
        """`(outcome, lines, reason, records)`: lines only from a VERIFIED answer and only from values the kernel
        recomputes, never the program's own text: a `build_log_triage` answer to a test failure
        (`c11_hooks.triage_lines`, over the log as the runtime loaded it, new failures only; `records` = its
        listed / shown / start-state counts), a `java_entry_point` answer at a finish request (`finish_lines`), or
        another oracle's answer to a test failure (`pointer_lines`). An abstention or an answer without a record is
        `no_answer` (decision 2a: never a line), an answer listing only start-state failures `baseline_only`; a
        rejected answer, an execution error or a kernel view that fails yields no lines either (recorded)."""
        from . import c11_hooks as H
        from .programs import load_program_artifacts, program_log_text

        if res is None:
            return "error", [], error or "the program did not run", None
        if not res.accepted:
            if res.oracle_rejected:
                return "oracle_rejected", [], "the kernel oracle rejected the answer; nothing is shown", None
            return "execution_error", [], (str(res.error)[:200] or "the program failed") + "; nothing is shown", None
        out = res.output if isinstance(res.output, Mapping) else {}
        command = str(item.get("command") or "")
        view = H.KERNEL_VIEW_ORACLES.get(hook.trigger)
        if res.abstained:
            return "abstained", [], "no_answer", None
        if res.oracle_verified is not True:
            return "unverified", [], "accepted without a verified answer; nothing is shown", None
        records: dict[str, int] | None = None
        try:
            if hook.trigger == "test_command_failed" and res.oracle_kind == view:
                log = program_log_text(args, load_program_artifacts(spec, args, sess.root, saved_outputs=saved))
                lines, records = H.triage_lines(hook, out, workspace_root=sess.root, log_text=log, command=command,
                                                locality=self.program_locality,
                                                baseline=self._hook_start_failures or frozenset())
            elif hook.trigger == "test_command_failed":
                lines = H.pointer_lines(hook, res.verified_pointers, workspace_root=sess.root, oracle=res.oracle_kind,
                                        command=command)
            elif res.oracle_kind == view:
                lines = H.finish_lines(hook, out, target=H.EditedMethod(**cand), workspace_root=sess.root,
                                       verified_pointers=res.verified_pointers)
            else:
                return "verified", [], f"no kernel view of a {res.oracle_kind!r} answer at the finish request; nothing is shown", None
        except Exception as exc:  # noqa: BLE001 - a failed kernel view shows nothing; the run goes on
            return "verified", [], f"the kernel view failed ({type(exc).__name__}: {str(exc)[:160]}); nothing is shown", None
        if lines:
            return "verified", lines, "", records
        if records is not None and records["baseline"]:
            return "verified", [], "baseline_only", records
        if hook.trigger == "finish_requested":
            return "verified", [], "no related method is listed", records
        return "verified", [], "no_answer", records

    def _hooks_block(self, sess: ExecutorSession) -> tuple[BudgetBlock, list[tuple[str, str]]] | None:
        """The current hook slots as ONE tail block (whole slots as items; the C12 `hooks` section caps it at
        `max_injected_chars`; with C12 off the hook mechanism keeps whole slots within the same cap itself), and
        the (slot, item) pairs it offered. Counts the session's renders (the finish hook runs once per turn)."""
        from . import c11_hooks as H

        if not self._hook_triggers(sess):
            return None
        m = self.meta[sess.session_id]
        m["hooks_renders"] = int(m.get("hooks_renders") or 0) + 1
        if m.get("hooks_episode_at") is None or m.get("hooks_idle"):
            # The first model request of an episode (the session's first, or the first after it went idle: a C10
            # continuation is a new `opencode run`, with its own wall time): the hooks' wall bound counts from here.
            m["hooks_episode_at"], m["hooks_idle"] = self.clock(), False
        slots = sorted(((name, s) for name, s in (m.get("hook_slots") or {}).items() if isinstance(s, Mapping) and s.get("lines")),
                       key=lambda kv: (float(kv[1].get("ready_at") or 0), kv[0]))
        if not slots:
            return None
        offered = [(name, "\n".join(str(x) for x in s["lines"])) for name, s in slots]
        items = [text for _name, text in offered]
        if not self.c12_enabled:
            cap, used, kept = self.hooks_policy.max_injected_chars, len(H.HOOK_BLOCK_HEADER), []
            for text in items:
                if used + 1 + len(text) <= cap:
                    kept.append(text)
                    used += 1 + len(text)
            items = kept
        block = BudgetBlock(H.HOOK_BLOCK_KEY, H.HOOK_BLOCK_SECTION, StatePlacement.TAIL.value, header=H.HOOK_BLOCK_HEADER,
                            items=tuple(items))
        return block, offered

    def _hooks_delivered(self, sess: ExecutorSession, turn: int, res: Any, offered: list[tuple[str, str]]) -> None:
        """Record which slots this request carried (`injected`, at the first delivery) and which the cap left out
        (`omitted`, once per slot). The caller holds the session lock."""
        from . import c11_hooks as H

        sid = sess.session_id
        kept = set((res.kept_items or {}).get(H.HOOK_BLOCK_KEY, ()))
        slots = self.meta[sid].get("hook_slots") or {}
        for name, text in offered:
            slot = slots.get(name)
            if slot is None:
                continue
            if text in kept:
                slot["deliveries"] = int(slot.get("deliveries") or 0) + 1
                if slot.get("first_delivered_turn") is None:
                    slot["first_delivered_turn"] = turn
                    self._hook_event(sid, {"hook": name, "trigger": slot.get("trigger"), "event": "injected", "turn": turn,
                                           "chars": len(text), "calls": slot.get("calls")})
            elif not slot.get("omitted_logged"):
                slot["omitted_logged"] = True
                self._hook_event(sid, {"hook": name, "trigger": slot.get("trigger"), "event": "omitted", "turn": turn,
                                       "chars": len(text), "reason": "the hooks block cap (max_injected_chars) was used "
                                                                     "by earlier slots"})


# --------------------------------------------------------------------------------------------------
# Sub-call envelope planning (for the launcher, before the run)
# --------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class SubcallBudget:
    """Per-run executor-side sub-call budget, in calls; the launcher reserves its observable units.

    The dollar caps default to the run's forced `program_cap_usd` (else 0.25) and `rlm_cap_usd`
    (else the daily default 0.5), the per-session caps the sidecar already applies.
    """

    program_sub_calls: int = 32  # C11 program sub-calls, all program runs of the run together
    rlm_queries: int = 4  # `evoh_rlm_query` calls (each up to MAX_ROOT_TURNS root + MAX_SUB_CALLS sub-calls)
    distill_calls: int = 2  # distillation calls, only when capture is on
    program_cap_usd: float | None = None
    rlm_cap_usd: float | None = None
    distill_cap_usd: float = 1.0
    unknown_allowance_usd: float = UNKNOWN_COST_ALLOWANCE_USD


def plan_subcall_envelope(forced: Mapping[str, Any], *, program_limits: Any = (), budget: SubcallBudget | None = None,
                          run_wall_s: float | None = None, hook_sub_calls: int = 0) -> dict[str, Any]:
    """Observable units and dollar cap of a run's sub-call envelope, from its forced settings.

    Only the kinds the forced profile enables count: programs (`+programs` / `programs: true`), rlm
    (`evoh-rlm`, `evoh-full`) and distillation (capture on). Output tokens are PROVIDER limits: the
    program sub-call limit is `program_provider_output_limit` (floored at
    `PROGRAM_SUB_MIN_OUTPUT_TOKENS`), the rlm root/sub limits and the distill limit. The wall bound is
    the sum of per-call timeouts, at most the run's wall cap. `hook_sub_calls` adds the program sub-calls the
    tree's C11 hooks may make (the launcher passes `c11_hooks.hook_subcall_demand(tree)`; ignored with
    `c11_hooks: false`), so the envelope holds the hooks' demand on top of the executor's `SubcallBudget.program_sub_calls`. Returns `{"requests",
    "max_output_tokens", "wall_seconds", "cap_usd", "unknown_allowance_usd", "by_kind"}`.
    """
    from .programs import program_provider_output_limit
    from .rlm_tool import MAX_ROOT_TURNS, MAX_SUB_CALLS, RLM_ROOT_MAX_OUTPUT_TOKENS, RLM_SUB_MAX_OUTPUT_TOKENS

    b = budget or SubcallBudget()
    profile, flags = parse_profile_spec(str(forced.get("profile", Profile.STOCK.value)))
    settings = SessionSettings(profile=profile, capture=bool(forced.get("capture", False)), arm=VisibilityArm.HYBRID,
                               forced=True, programs=bool(forced.get("programs", False)) or "programs" in flags)
    feats = settings.features
    kinds: dict[str, dict[str, Any]] = {}
    if feats.programs:
        lims = list(program_limits)
        per_tok = max([program_provider_output_limit(lim) for lim in lims] or [PROGRAM_SUB_MIN_OUTPUT_TOKENS])
        per_wall = max([min(120.0, max(5.0, float(lim.timeout_s))) for lim in lims] or [120.0])
        n = max(0, int(b.program_sub_calls)) + (max(0, int(hook_sub_calls)) if forced.get("c11_hooks") is not False else 0)
        cap = b.program_cap_usd if b.program_cap_usd is not None else float(forced.get("program_cap_usd", 0.25))
        kinds["program"] = {"requests": n, "max_output_tokens": n * per_tok, "wall_seconds": n * per_wall, "cap_usd": float(cap),
                            "per_call_output_tokens": per_tok}
    if feats.rlm:
        q = max(0, int(b.rlm_queries))
        cap = b.rlm_cap_usd if b.rlm_cap_usd is not None else float(forced.get("rlm_cap_usd", 0.5))
        kinds["rlm"] = {"requests": q * (MAX_ROOT_TURNS + MAX_SUB_CALLS),
                        "max_output_tokens": q * (MAX_ROOT_TURNS * RLM_ROOT_MAX_OUTPUT_TOKENS + MAX_SUB_CALLS * RLM_SUB_MAX_OUTPUT_TOKENS),
                        "wall_seconds": q * (MAX_ROOT_TURNS * 180.0 + MAX_SUB_CALLS * 120.0), "cap_usd": float(cap)}
    if feats.capture:
        d = max(0, int(b.distill_calls))
        kinds["distill"] = {"requests": d, "max_output_tokens": d * DISTILL_MAX_OUTPUT_TOKENS,
                            "wall_seconds": d * DISTILL_TIMEOUT_S, "cap_usd": float(b.distill_cap_usd)}
    wall = sum(float(k["wall_seconds"]) for k in kinds.values())
    if run_wall_s is not None:
        wall = min(wall, float(run_wall_s))
    return {
        "requests": sum(int(k["requests"]) for k in kinds.values()),
        "max_output_tokens": sum(int(k["max_output_tokens"]) for k in kinds.values()),
        "wall_seconds": round(wall, 3),
        "cap_usd": round(sum(float(k["cap_usd"]) for k in kinds.values()), 6),
        "unknown_allowance_usd": float(b.unknown_allowance_usd),
        "by_kind": kinds,
    }


# --------------------------------------------------------------------------------------------------
# Sub-call cost journal (read side, for the runner)
# --------------------------------------------------------------------------------------------------


def read_subcalls(path: Path, *, include_refused: bool = False, raw: bool = False) -> list[dict[str, Any]]:
    """One row per model call of one `subcalls.jsonl` (torn or foreign lines skipped).

    A call's `done` row replaces its `dispatch` row (in dispatch order); a call with only a dispatch
    row (its process ended mid-call) is returned `orphaned`, failed, with unknown cost. Refused calls
    (never dispatched) are left out unless `include_refused`. `raw=True` returns the lines as written.
    """
    path = Path(path)
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict) and row.get("schema") == SUBCALL_SCHEMA:
            rows.append(row)
    if raw:
        return rows
    calls: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for i, r in enumerate(rows):
        phase = r.get("phase") or "done"
        if phase == "refused":
            if include_refused:
                order.append(f"refused-{i}")
                calls[order[-1]] = r
            continue
        cid = str(r.get("call_id") or f"row-{i}")
        if cid not in calls:
            order.append(cid)
            calls[cid] = r
        elif phase != "dispatch":
            calls[cid] = r
    out: list[dict[str, Any]] = []
    for cid in order:
        r = calls[cid]
        if r.get("phase") == "dispatch":
            r = {**r, "ok": False, "cost_usd": None, "cost_known": False, "orphaned": True,
                 "error": "no result recorded: the sidecar ended during the call"}
        out.append(r)
    return out


def _reported_output_tokens(tokens: Any) -> int | None:
    """Output tokens a reply reported (output + reasoning), or None when it reported none."""
    if not isinstance(tokens, Mapping):
        return None
    out = tokens.get("output")
    if not isinstance(out, (int, float)) or isinstance(out, bool):
        return None
    reasoning = tokens.get("reasoning")
    extra = int(reasoning) if isinstance(reasoning, (int, float)) and not isinstance(reasoning, bool) else 0
    return max(0, int(out)) + max(0, extra)


def subcall_output_tokens(row: Mapping[str, Any]) -> int:
    """Output tokens one call used: the reported usage, else its output limit (the reserved upper bound)."""
    used = _reported_output_tokens(row.get("tokens")) if row.get("ok") else None
    if used is not None:
        return used
    limit = row.get("max_output_tokens")
    return int(limit) if isinstance(limit, int) and not isinstance(limit, bool) and limit > 0 else 0


def summarize_subcalls(rows: Any) -> dict[str, Any]:
    """`{"calls", "known_usd", "unknown_cost_calls", "output_tokens", "latency_s", "orphaned_calls",
    "refused_calls", "by_kind": {kind: {"calls", "known_usd", "unknown_cost_calls"}}}`; unknown cost is
    counted, never summed as $0; refused calls (never dispatched) are not calls."""
    out: dict[str, Any] = {"calls": 0, "known_usd": 0.0, "unknown_cost_calls": 0, "output_tokens": 0, "latency_s": 0.0,
                           "orphaned_calls": 0, "refused_calls": 0, "by_kind": {}}
    for r in rows:
        if r.get("phase") == "refused" or r.get("dispatched") is False:
            out["refused_calls"] += 1
            continue
        kind = out["by_kind"].setdefault(str(r.get("kind") or "other"), {"calls": 0, "known_usd": 0.0, "unknown_cost_calls": 0})
        for acc in (out, kind):
            acc["calls"] += 1
            if r.get("cost_known") and isinstance(r.get("cost_usd"), (int, float)):
                acc["known_usd"] = round(acc["known_usd"] + float(r["cost_usd"]), 6)
            else:
                acc["unknown_cost_calls"] += 1
        out["output_tokens"] += subcall_output_tokens(r)
        out["latency_s"] = round(out["latency_s"] + float(r.get("latency_s") or 0.0), 4)
        out["orphaned_calls"] += int(bool(r.get("orphaned")))
    return out


def collect_subcall_costs(data_root: Path, *, session_id: str | None = None, envelope_id: str | None = None) -> dict[str, Any]:
    """Sub-call costs persisted under a sidecar data root (`<data_root>/repos/*/subcalls.jsonl`).

    The runner adds `known_usd` to the task's cost and carries `unknown_cost_calls` as unknown spend;
    the launcher settles a run's sub-call envelope from it (`envelope_id`).
    """
    files = sorted(Path(data_root).glob(f"repos/*/{SUBCALLS_FILE}"))
    rows = [r for p in files for r in read_subcalls(p, include_refused=True)
            if (session_id is None or r.get("session_id") == session_id)
            and (envelope_id is None or r.get("envelope_id") == envelope_id)]
    return summarize_subcalls(rows) | {"files": [str(p) for p in files]}


# --------------------------------------------------------------------------------------------------
# stdio server
# --------------------------------------------------------------------------------------------------


class StdioServer:
    def __init__(self, app_factory: Callable[[PluginCall], SidecarApp], *, stdin: IO[str], stdout: IO[str], workers: int = 3) -> None:
        self._stdin = stdin
        self._stdout = stdout
        self._wlock = threading.Lock()
        self._pending: dict[str, Future[Mapping[str, Any]]] = {}
        self._plock = threading.Lock()
        self._seq = 0
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="evoh-sidecar")
        # Fast requests whose session is busy wait here, never on the reader thread (which must keep
        # reading model-call replies for the request that holds the session).
        self._waiters = ThreadPoolExecutor(max_workers=4, thread_name_prefix="evoh-sidecar-wait")
        self._queued: dict[str, int] = {}
        self._qlock = threading.Lock()
        self.app = app_factory(self.plugin_call)
        self.app.require_plugin_protocol = True

    def _write(self, obj: Mapping[str, Any]) -> None:
        line = json.dumps(obj, default=str)
        with self._wlock:
            self._stdout.write(line + "\n")
            self._stdout.flush()

    def plugin_call(self, method: str, params: Mapping[str, Any], timeout_s: float) -> Mapping[str, Any]:
        with self._plock:
            self._seq += 1
            cid = f"c{self._seq}"
            fut: Future[Mapping[str, Any]] = Future()
            self._pending[cid] = fut
        self._write({"call": cid, "method": method, "params": dict(params)})
        try:
            return fut.result(timeout=timeout_s)
        finally:
            with self._plock:
                self._pending.pop(cid, None)

    def _respond(self, rid: Any, method: str, params: Mapping[str, Any], *, session_locked: bool = False) -> None:
        try:
            result = self.app.handle(method, params, session_locked=session_locked)
            self._write({"id": rid, "ok": True, "result": result})
        except RpcError as exc:
            self._write({"id": rid, "ok": False, "error": {"code": exc.code, "message": str(exc)}})
        except Exception as exc:  # report, never crash the loop
            sys.stderr.write(traceback.format_exc())
            self._write({"id": rid, "ok": False, "error": {"code": "internal", "message": f"{type(exc).__name__}: {str(exc)[:300]}"}})

    def _wait_and_respond(self, sid: str, rid: Any, method: str, params: Mapping[str, Any]) -> None:
        try:
            self._respond(rid, method, params)
        finally:
            with self._qlock:
                self._queued[sid] -= 1
                if not self._queued[sid]:
                    del self._queued[sid]

    def _dispatch_fast(self, rid: Any, method: str, params: Mapping[str, Any]) -> None:
        sid = params.get("sessionID")
        if not isinstance(sid, str) or not sid or method in UNLOCKED_SESSION_METHODS:
            self._respond(rid, method, params)
            return
        lock = self.app.lock_for(sid)
        with self._qlock:
            # Keep arrival order for one session: once one request waits, later ones queue behind it.
            if not self._queued.get(sid) and lock.acquire(blocking=False):
                inline = True
            else:
                inline = False
                self._queued[sid] = self._queued.get(sid, 0) + 1
        if inline:
            self._respond(rid, method, params, session_locked=True)
        else:
            self._waiters.submit(self._wait_and_respond, sid, rid, method, params)

    def serve(self) -> None:
        try:
            self._serve()
        finally:
            self._pool.shutdown(wait=False, cancel_futures=True)
            self._waiters.shutdown(wait=False, cancel_futures=True)
            close = getattr(self.app, "close", None)
            if close is not None:
                close()  # fold the session journals before the process exits
            else:
                stop = getattr(self.app, "_foreground_stop", None)
                if stop is not None:
                    stop.set()

    def _serve(self) -> None:
        for raw in self._stdin:
            if len(raw) > MAX_LINE_BYTES:
                continue
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if not isinstance(msg, dict):
                continue
            if "reply" in msg:
                with self._plock:
                    fut = self._pending.get(str(msg["reply"]))
                if fut is not None and not fut.done():
                    if msg.get("ok"):
                        fut.set_result(msg.get("result") or {})
                    else:
                        err = msg.get("error") or {}
                        fut.set_exception(RpcError(str(err.get("code") or "plugin_error"), str(err.get("message") or "")))
                continue
            method = str(msg.get("method") or "")
            if method == "shutdown":
                break
            params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
            if method in SLOW_METHODS or (method == "session.verb" and params.get("name") == "evoh_dispatch_draft"):
                self._pool.submit(self._respond, msg.get("id"), method, params)
            else:
                self._dispatch_fast(msg.get("id"), method, params)


def main_sidecar(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="evoh sidecar")
    ap.add_argument("--directory", required=True)
    ap.add_argument("--data-root", default=None)
    ap.add_argument("--forced-json", default=None,
                    help="Controlled-run settings: profile (or spec, e.g. evoh-views+programs), arm, capture, persist, rlm_cap_usd, "
                         "state_placement, codemode_sources, programs, seed_programs, program_cap_usd, exec_readonly, c12, "
                         "c11_hooks, c10_active, c11_hooks_sha256, run_wall_s, baseline_failing_tests, subcall_envelope, "
                         "program_sub_model, rlm_root_model, "
                         "rlm_sub_model, distill_model")
    ap.add_argument("--exec-store", default=None)
    ap.add_argument("--exec-scope", default=None, help="Default: evoh/exec/<language> of the directory's profile")
    ap.add_argument("--exec-snapshot", default=None)
    ap.add_argument("--policies", default=None)
    ap.add_argument("--secret-path", default=None, help="Assignment secret (default ~/.config/evoh/assignment.secret)")
    args = ap.parse_args(argv)

    def factory(call: PluginCall) -> SidecarApp:
        return SidecarApp(
            directory=Path(args.directory),
            data_root=Path(args.data_root) if args.data_root else None,
            forced=json.loads(args.forced_json) if args.forced_json else None,
            exec_store=Path(args.exec_store) if args.exec_store else None,
            exec_scope=args.exec_scope,
            exec_snapshot=args.exec_snapshot,
            policies_path=Path(args.policies) if args.policies else None,
            secret_path=Path(args.secret_path) if args.secret_path else SECRET_PATH,
            plugin_call=call,
        )

    StdioServer(factory, stdin=sys.stdin, stdout=sys.stdout).serve()
    return 0

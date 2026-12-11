"""The evoh sidecar: the plugin's link to the Python core (full-p-plan §3.2).

One sidecar process serves one OpenCode location (repository). The plugin starts it lazily and talks
JSON lines over stdio:

    plugin -> sidecar   {"id": 7, "method": "session.render", "params": {...}}
    sidecar -> plugin   {"id": 7, "ok": true, "result": {...}}  |  {"id": 7, "ok": false, "error": {...}}
    sidecar -> plugin   {"call": "c3", "method": "generate", "params": {...}}   (model calls)
    plugin -> sidecar   {"reply": "c3", "ok": true, "result": {"text": ..., "cost": ...}}

Model calls go back through the plugin to a role session's `session.generate`, so OpenCode stays the
single gateway and every call is costed. Fast methods are answered on the reader thread; slow ones
(capture, distillation, rlm_query) run on a small worker pool. Calls for one session are serialized.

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
  `exec_readonly` (bool), `c12` (bool, default true), `subcall_envelope` (object),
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
  `rlm_root_model`, `rlm_sub_model`, `distill_model`. Without them the sidecar falls back to
  `resolve_config().role("program_sub")`, the `rlm_tool` defaults and its `distill_model` argument.
- **C11 acceptance.** Program output reaches the executor only when accepted (an abstention, or an
  oracle-verified answer); an oracle-rejected answer is returned as an abstention with an
  `unverified: oracle rejected` diagnostic. Program records carry `accepted`, `executed_ok` and
  `oracle_rejected`, and their `ok` is `accepted` (reliability telemetry counts rejections as failures).
"""
from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, replace
import hashlib
import json
import math
import os
from pathlib import Path
import sys
import threading
import time
import traceback
from typing import Any, Callable, IO, Mapping
import uuid

from .bpe_se import DeclarativePolicies, StatePlacement, VisibilityArm
from .call_budget import BudgetBlock, enforce_block_budget, load_c12_policy
from .config import ModelRef
from .daily import RepoData, capture_session, distill_pending, load_or_create_secret, memory_block, render_card, SECRET_PATH
from .executor_state import ExecutorSession, ExperienceItem, VerbError
from .experience_bank import ManagedExperienceBank
from .ledger import UNKNOWN_COST_ALLOWANCE_USD, SubcallRefusedError
from .memory_backend import ExplicitStoreBackend, MemoryItem
from .profiles import CONFIG_REL, PROGRAM_TOOL, Profile, RepoConfig, SessionSettings, load_repo_config, parse_profile_spec
from .programs import PROGRAM_SUB_MIN_OUTPUT_TOKENS  # noqa: F401  (re-exported; defined with the program limits)
from .records import SplitKind

PROTOCOL_VERSION = 1
SIDECAR_VERSION = "evoh-b-sidecar-0.6"
SUBCALL_SCHEMA = "evoh.subcall/v1"
SUBCALLS_FILE = "subcalls.jsonl"
MAX_LINE_BYTES = 8 * 1024 * 1024
SLOW_METHODS = frozenset({"session.capture", "daily.distill", "rlm.query", "program.run"})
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


class RpcError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class _Unbudgeted:
    """The C12 off switch's render result: blocks unchanged, nothing omitted, the same composition fields."""

    blocks: tuple[dict[str, str], ...]
    omissions: tuple[Any, ...]
    composition: Mapping[str, Any]
    kept_items: Mapping[str, tuple[str, ...]]


def _unbudgeted(blocks: list[BudgetBlock], *, history_chars: int = 0) -> _Unbudgeted:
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
        exec_scope: str = "evoh/exec/java",
        exec_snapshot: str | None = None,
        policies_path: Path | None = None,
        secret_path: Path = SECRET_PATH,
        plugin_call: PluginCall | None = None,
        distill_model: str = "github-copilot/gpt-6.1-sol#high",
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.directory = Path(directory).resolve()
        self.config: RepoConfig = load_repo_config(self.directory)
        self._config_stamp = self._config_mtime()
        self.data = RepoData(self.config.repo_root, data_root)
        self.forced = dict(forced or {})
        if self.forced.get("state_placement"):
            StatePlacement(str(self.forced["state_placement"]))  # reject an unknown placement at startup
        for key in ("exec_readonly", "c12"):
            if key in self.forced and not isinstance(self.forced[key], bool):
                raise ValueError(f"forced setting {key!r} must be a boolean, got {self.forced[key]!r}")
        for key in MODEL_SETTING_KEYS:  # models the stream resolved (fail at start-up, not mid-run)
            if self.forced.get(key) is not None:
                ModelRef.parse(str(self.forced[key]))
        self.envelope: SubcallEnvelope | None = (
            SubcallEnvelope.from_setting(self.forced["subcall_envelope"]) if self.forced.get("subcall_envelope") is not None else None)
        self._envelope_lock = threading.Lock()
        self.exec_readonly = bool(self.forced.get("exec_readonly", False))
        self.c12_enabled = bool(self.forced.get("c12", True))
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
        self._load_delivered(policies_path)
        self.secret_path = Path(secret_path)
        self._raw_plugin_call = plugin_call
        self.plugin_call: PluginCall | None = self._recording_plugin_call if plugin_call is not None else None
        self.distill_model = str(self.forced.get("distill_model") or distill_model)
        self.clock = clock
        self.sessions: dict[str, ExecutorSession] = {}
        self.meta: dict[str, dict[str, Any]] = {}
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()
        self._subcall_lock = threading.Lock()
        if self.envelope is not None:
            self.envelope.absorb(read_subcalls(self.data.root / SUBCALLS_FILE, include_refused=True))

    # ---- models (resolved by the stream when forced) ---------------------------------------------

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
        from .programs import load_delivered_programs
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
        known = isinstance(cost, (int, float)) and not isinstance(cost, bool) and math.isfinite(float(cost))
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
                fh.write(json.dumps(dict(row), sort_keys=True, default=str) + "\n")
                fh.flush()
                os.fsync(fh.fileno())

    def envelope_status(self) -> dict[str, Any] | None:
        """The run's sub-call envelope and its usage so far (None without one)."""
        if self.envelope is None:
            return None
        with self._envelope_lock:
            return self.envelope.to_dict()

    def subcall_tally(self, session_id: str) -> dict[str, Any]:
        """This session's sub-call costs from the journal (survives sidecar restarts)."""
        with self._subcall_lock:
            return summarize_subcalls(r for r in read_subcalls(self.data.root / SUBCALLS_FILE, include_refused=True)
                                      if r.get("session_id") == session_id)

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

    def handle(self, method: str, params: Mapping[str, Any]) -> Any:
        with self._guard:
            self._refresh_config()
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
            "sources.load": self.sources_load,
        }.get(method)
        if fn is None:
            raise RpcError("unknown_method", f"unknown method {method!r}")
        sid = params.get("sessionID")
        if isinstance(sid, str) and sid:
            with self.lock_for(sid):
                return fn(params)
        return fn(params)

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
        saved = self.data.load_session(session_id).get("overrides") or {}
        profile, flags = self.config.profile, frozenset()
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

    def _persist(self, sid: str) -> None:
        if self.forced and not self.forced.get("persist", True):
            return
        sess = self.sessions.get(sid)
        m = self.meta.get(sid, {})
        prior = self.data.load_session(sid)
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
            "codemode_source_calls": m.get("codemode_source_calls", prior.get("codemode_source_calls", 0)),
            "summary": sess.summary() if sess else prior.get("summary"),
            "notes": list(sess.notes) if sess else prior.get("notes", []),
            "exposures": list(sess.exposures) if sess else prior.get("exposures", []),
            "exec_readonly": self.exec_readonly,
            "c12_enabled": self.c12_enabled,
            "subcall_costs": self.subcall_tally(sid),
            "subcall_envelope": self.envelope_status(),
        }
        self.data.ensure()
        self.data.save_session(sid, record)

    # ---- methods ---------------------------------------------------------------------------

    def hello(self, params: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "protocol": PROTOCOL_VERSION,
            "sidecar": SIDECAR_VERSION,
            "repoKey": self.data.key,
            "repoRoot": str(self.config.repo_root),
            "config": self.config.to_dict(),
            "forced": bool(self.forced),
            "programs": {n: s.content_hash for n, s in sorted(self.programs.items())},
            "programErrors": list(self.program_errors)[:20],
            "c12": {"policy": self.c12.to_dict(), **self.c12_provenance, "enabled": self.c12_enabled},
            "c9": self.c9_provenance,
            "subcallEnvelope": self.envelope_status(),
            "models": {k: str(self.forced[k]) for k in MODEL_SETTING_KEYS if self.forced.get(k) is not None},
            "exec": {
                "store": self.has_exec_store,
                "readonly": self.exec_readonly,
                "retrieval": "managed_two_phase" if self.exec_bank is not None else "none",
                "values": len(self.exec_bank.values) if self.exec_bank is not None else 0,
                "error": self.exec_store_error,
            },
        }

    def session_open(self, params: Mapping[str, Any]) -> dict[str, Any]:
        sid = str(params.get("sessionID") or "")
        if not sid:
            raise RpcError("bad_request", "sessionID required")
        if sid not in self.sessions:
            settings = self._settings(sid)
            recall = self._make_recall() if (settings.features.views or settings.features.memory) else None
            self.sessions[sid] = ExecutorSession(
                session_id=sid, root=self.config.repo_root if not self.forced else self.directory,
                settings=settings, policies=self.policies, recall_fn=recall,
            )
            now = self.clock()
            prior = {} if self.forced else self.data.load_session(sid)
            self.meta[sid] = {
                "opened_at": prior.get("opened_at", now),
                "last_activity_at": now,
                "injected_ids": [],
                "omissions": [],
                "c12_omissions": [],
                "rlm_calls": prior.get("rlm_calls", 0),
                "rlm_turns": list(prior.get("rlm_turns") or []),
                "program_calls": list(prior.get("program_calls") or []),
                "applications": list(prior.get("applications") or []),
                "session_blocks": None,
                "parent": params.get("parentID"),
            }
        return self.sessions[sid].settings.to_dict() | {"repoKey": self.data.key}

    def session_set(self, params: Mapping[str, Any]) -> dict[str, Any]:
        sess = self._session(params)
        sid = sess.session_id
        if sess.settings.forced:
            raise RpcError("forced", "this session's settings are fixed by a controlled run")
        overrides = dict(self.data.load_session(sid).get("overrides") or {})
        if "profile" in params:
            try:
                prof, flags = parse_profile_spec(str(params["profile"]))
            except ValueError:
                raise RpcError("bad_request", f"unknown profile {params['profile']!r}") from None
            overrides["profile"] = prof.value + ("+programs" if "programs" in flags else "")
        if "capture" in params:
            overrides["capture"] = bool(params["capture"])
        record = self.data.load_session(sid) | {"overrides": overrides}
        self.data.ensure()
        self.data.save_session(sid, record)
        sess.settings = self._settings(sid)
        if (sess.settings.features.views or sess.settings.features.memory) and sess._recall_fn is None:
            sess._recall_fn = self._make_recall()
        self._persist(sid)
        return sess.settings.to_dict()

    def session_observe(self, params: Mapping[str, Any]) -> dict[str, Any]:
        sess = self._session(params)
        ids = sess.observe_tool(
            tool=str(params.get("tool") or ""),
            status=str(params.get("status") or ""),
            tool_input=params.get("input") if isinstance(params.get("input"), Mapping) else {},
            output=str(params.get("output") or ""),
            metadata=params.get("metadata") if isinstance(params.get("metadata"), Mapping) else None,
        )
        self.meta[sess.session_id]["last_activity_at"] = self.clock()
        return {"beliefIds": ids}

    def _exec_retrieve(self, query: str, *, top_k: int, as_of_time: float) -> list[MemoryItem]:
        """Executor-experience lessons: the bank's two-phase retrieval (BM25 shortlist, value rerank)
        over the frozen exec store and snapshot. Raises when the store could not be opened."""
        if self.exec_bank is None:
            raise RuntimeError(f"experience store unavailable ({self.exec_store_error or 'not configured'})")
        return self.exec_bank.retrieve_two_phase(query, as_of_time=as_of_time, snapshot_id=self.exec_snapshot,
                                                 shortlist_k=max(12, int(top_k)), top_k=int(top_k))

    def _make_recall(self) -> Callable[[str, int], list[ExperienceItem]] | None:
        """`recall` searches the session's memory source as of session start: the experience store in
        controlled runs (managed two-phase retrieval, same as the injected block), else (daily use
        only) this repository's own lessons. Controlled runs without an experience store never read
        daily scopes."""
        as_of = self.clock()
        if self.has_exec_store:
            def _recall(query: str, top_k: int) -> list[ExperienceItem]:
                try:
                    items = self._exec_retrieve(query, top_k=top_k, as_of_time=as_of)
                except RuntimeError as exc:
                    raise VerbError(str(exc)) from None
                return [ExperienceItem(i.item_id, i.cue, i.procedure, i.score) for i in items]

            return _recall
        if self.forced:
            return None
        backend, scope = self.data.backend, self.data.scope

        def _daily_recall(query: str, top_k: int) -> list[ExperienceItem]:
            items = backend.retrieve_as_of(query, scopes=[scope], as_of_time=as_of, top_k=top_k)
            return [ExperienceItem(i.item_id, i.cue, i.procedure, i.score) for i in items]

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
            for key, header in (("evoh.memory", MEMORY_HEADER), ("evoh.experience", EXPERIENCE_HEADER)):
                its = lesson_items.get(key) or []
                if its:
                    blocks.append(BudgetBlock(key, "lessons", StatePlacement.SYSTEM.value, header=header,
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
        if lesson_items:
            sess.experience_block = tuple(ExperienceItem(i.item_id, i.cue, i.procedure, i.score) for i in shown)
            m["injected_ids"] = [i.item_id for i in shown]
            for i in shown:
                if self.has_exec_store and i.scope == self.exec_scope:
                    # Read-only mode: the session record (`injected_ids`) is the only exposure record.
                    if self.exec_backend is not None:
                        self.exec_backend.record_event(i.item_id, "exposure", pointer=f"session:{sess.session_id}",
                                                       record_time=self.clock())
                else:
                    self.data.backend.record_event(i.item_id, "exposure", pointer=f"session:{sess.session_id}", record_time=self.clock())
            self._persist(sess.session_id)
        m["session_blocks"] = blocks
        return blocks

    def _budget(self, blocks: list[BudgetBlock], *, history_chars: int = 0) -> Any:
        """C12 enforcement, or (off switch `c12: false`) the blocks unchanged with the same composition fields."""
        if self.c12_enabled:
            return enforce_block_budget(blocks, self.c12, history_chars=history_chars)
        return _unbudgeted(blocks, history_chars=history_chars)

    def session_render(self, params: Mapping[str, Any]) -> dict[str, Any]:
        sess = self._session(params)
        sid = sess.session_id
        m = self.meta[sid]
        turn = int(params.get("turn") or 1)
        first_user = str(params.get("firstUserText") or "")
        budget_blocks = list(self._session_blocks(sess, first_user))
        placement = self.state_placement().value
        for key, text in sess.render(turn=turn):
            budget_blocks.append(BudgetBlock(key, "state", placement, text))
        comp = params.get("composition") if isinstance(params.get("composition"), Mapping) else {}
        history = sum(int(v) for k, v in comp.items() if k in ("userChars", "assistantChars", "toolResultChars")
                      and isinstance(v, (int, float)) and not isinstance(v, bool))
        res = self._budget(budget_blocks, history_chars=history)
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
            if not self.c12_enabled:
                row["c12"] = "c12 disabled"
            self.data.ensure()
            self.data.append_telemetry(sid, row)
            if omissions or newly_disabled:
                self._persist(sid)
        m["last_activity_at"] = self.clock()
        return {"blocks": blocks, "tools": list(sess.settings.tools()), "profile": sess.settings.profile.value, "c12": c12}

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
                _text, mem_items = memory_block(self.data, query, as_of_time=as_of)
                if self.has_exec_store and not experience:
                    # Controlled runs read the arm's frozen block snapshot (P11) through the bank's two-phase
                    # retrieval; its order is kept, daily lessons (empty in controlled runs) fill the rest.
                    exec_items = self._exec_retrieve(query, top_k=5, as_of_time=as_of)
                    ids = {i.item_id for i in exec_items}
                    mem_items = [*exec_items, *[d for d in mem_items if d.item_id not in ids]][:5]
                out["evoh.memory"] = list(mem_items)
            if experience and self.has_exec_store:
                exp_items = self._exec_retrieve(query, top_k=3, as_of_time=as_of)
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
        if name not in sess.settings.tools():
            raise RpcError("not_enabled", f"{name} is not enabled for this session")
        args = params.get("args") if isinstance(params.get("args"), Mapping) else {}
        try:
            out = sess.verb(name, args)
        except VerbError as exc:
            raise RpcError("verb_error", str(exc)) from None
        self.meta[sess.session_id]["last_activity_at"] = self.clock()
        if name == "evoh_recall" and sess.exposures:
            # Exposure events, as for the memory block; folded into the store only at consolidation (P7).
            # Read-only mode: the session record (`exposures`, via "recall") is the only exposure record.
            backend = self.exec_backend if self.has_exec_store else self.data.backend
            if backend is not None:
                for item_id in sess.exposures[-1].get("ids") or ():
                    backend.record_event(str(item_id), "exposure", pointer=f"session:{sess.session_id}:recall", record_time=self.clock())
        if name in ("evoh_note", "evoh_recall"):
            self._persist(sess.session_id)
        return {"output": out}

    def session_activity(self, params: Mapping[str, Any]) -> dict[str, Any]:
        sess = self._session(params)
        self.meta[sess.session_id]["last_activity_at"] = self.clock()
        self._persist(sess.session_id)
        return {"captureEnabled": sess.settings.features.capture, "idleMinutes": self.config.idle_minutes}

    def session_capture(self, params: Mapping[str, Any]) -> dict[str, Any]:
        sess = self._session(params)
        sid = sess.session_id
        if not sess.settings.features.capture:
            return {"stored": False, "reason": "capture disabled for this session"}
        payload = {
            "session": params.get("session") if isinstance(params.get("session"), Mapping) else {},
            "messages": list(params.get("messages") or []),
            "tool_events": list(params.get("toolEvents") or []),
            "state_summary": sess.summary(),
            "notes": list(sess.notes),
            "head_commit": params.get("headCommit"),
        }
        res = capture_session(self.data, sid, payload, reason=str(params.get("reason") or "idle"),
                              secret=load_or_create_secret(self.secret_path), now=self.clock())
        self._persist(sid)
        out = res.to_dict()
        if res.stored and res.split == SplitKind.DEV.value and self.plugin_call is not None and self.config.distill_cap_usd_per_day > 0:
            out["distill"] = self.daily_distill({})
        return out

    def daily_distill(self, params: Mapping[str, Any]) -> dict[str, Any]:
        if self.plugin_call is None:
            raise RpcError("unavailable", "no model gateway for distillation")

        def model_fn(system: str, user: str) -> tuple[str, float]:
            res = self.plugin_call("generate", {"role": "distill", "model": self.distill_model, "system": [system],
                                                "messages": [{"role": "user", "text": user}],
                                                "maxOutputTokens": DISTILL_MAX_OUTPUT_TOKENS}, DISTILL_TIMEOUT_S)
            return str(res.get("text") or ""), float(res.get("cost") or 0.0)

        return distill_pending(self.data, model_fn, cap_usd_per_day=self.config.distill_cap_usd_per_day, now=self.clock())

    def session_status(self, params: Mapping[str, Any]) -> dict[str, Any]:
        sid = str(params.get("sessionID") or "")
        if sid in self.sessions:
            self._persist(sid)
        card = render_card(self.config.repo_root, sid, data_root=self.data.root.parent.parent) if sid else ""
        settings = self.sessions[sid].settings.to_dict() if sid in self.sessions else None
        out = {"repoKey": self.data.key, "settings": settings, "card": card, "configWarnings": list(self.config.warnings)}
        if not sid:
            # No session on screen yet: report what a new session will start with.
            s = self._settings("")
            splits = self.data.root / "splits.jsonl"
            out["defaults"] = {
                "profile": s.profile.value, "capture": s.features.capture, "arm": s.arm.value, "forced": s.forced,
                "captured_sessions": sum(1 for line in splits.read_text(encoding="utf-8").splitlines() if line.strip())
                if splits.is_file() else 0,
            }
        return out

    def _telemetry_on(self) -> bool:
        return not (self.forced and not self.forced.get("persist", True))

    def rlm_query(self, params: Mapping[str, Any]) -> dict[str, Any]:
        from .rlm_tool import DEFAULT_ROOT_MODEL, DEFAULT_SUB_MODEL, render_rlm_result, run_rlm_query

        sess = self._session(params)
        sid = sess.session_id
        if "evoh_rlm_query" not in sess.settings.tools():
            raise RpcError("not_enabled", "rlm_query is not enabled for this session")
        if self.plugin_call is None:
            raise RpcError("unavailable", "no model gateway for rlm_query")
        cap = float(self.forced.get("rlm_cap_usd", self.config.rlm_session_cap_usd))
        spent = self.data.spend_for_session(sid)
        unknown_before = int(self.subcall_tally(sid)["unknown_cost_calls"])
        result = run_rlm_query(
            question=str(params.get("question") or ""),
            sources=[str(s) for s in params.get("sources") or []],
            root=sess.root,
            plugin_call=self.plugin_call,
            budget_usd=max(0.0, cap - spent),
            session_id=sid,
            root_model=self.model_setting("rlm_root_model", lambda: DEFAULT_ROOT_MODEL).canonical,
            sub_model=self.model_setting("rlm_sub_model", lambda: DEFAULT_SUB_MODEL).canonical,
        )
        # Known dollars only; the sub-calls whose cost is unknown are counted (and journaled) separately.
        result = {**result, "cost_unknown_calls": int(self.subcall_tally(sid)["unknown_cost_calls"]) - unknown_before}
        self.data.ensure()
        self.data.record_spend("rlm", result.get("cost_usd", 0.0), session_id=sid,
                               cost_unknown_calls=result["cost_unknown_calls"])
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
        """Execute a delivered C11 program (`evoh_program(name, args)`) on the sandboxed worker (D-6).

        Refused unless this session's tools include `evoh_program`. The program comes from the
        delivered set pinned at start-up (`.evoh/programs/`). A per-call ledger enforces the
        program's declared limits (requests = `max_sub_calls`, output tokens = `max_sub_calls *`
        the PROVIDER limit `program_provider_output_limit`, wall seconds) and settles each sub-call with
        the usage its reply reported; the session's dollar cap and the run's sub-call envelope bound
        sub-call spend. The sub-call model is the forced `program_sub_model` (the stream's role map),
        else `resolve_config().role("program_sub")`. Output reaches the executor only when accepted
        (abstention or oracle-verified); records spend, content hash, result digest and an
        observed-application event.
        """
        from .config import resolve_config
        from .ledger import ObservableUnits, ReportedUsageLedger
        from .programs import CHARS_PER_TOKEN, ProgramRuntime, program_provider_output_limit
        from .rlm_runtime import GatewaySubCallBridge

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
        lim = spec.limits
        provider_limit = program_provider_output_limit(lim)
        model = self.model_setting("program_sub_model", lambda: resolve_config().role("program_sub"))
        cap_usd = float(self.forced.get("program_cap_usd", 0.25))
        spent_before = self.data.spend_for_session(sid)
        spend = {"usd": 0.0, "calls": 0, "tokens": 0, "unknown": 0, "refused": 0}
        lock = threading.Lock()
        system_prompt = spec.contract.sub_call_contract.strip() if spec.contract else ""
        # Requests and output tokens are the program's declared caps (output tokens at the provider
        # limit the request carries); each reservation holds at most the program's wall limit (the
        # deadline, worker timeout and CPU rlimit bound the real wall time).
        ledger = ReportedUsageLedger(ObservableUnits(requests=lim.max_sub_calls, max_output_tokens=max(1, lim.max_sub_calls * provider_limit),
                                                     wall_seconds=float(lim.timeout_s) * max(1, lim.max_sub_calls)))

        def _sub_handler(prompt: str, role: str, m: Any) -> str:
            if self.plugin_call is None:
                raise RuntimeError("no model gateway for program sub-calls")
            with lock:
                if spent_before + spend["usd"] >= cap_usd:
                    raise RuntimeError(f"program sub-call refused: session program cap ${cap_usd:.2f} reached")
            # The provider limit reaches the provider request (the plugin maps it to `maxTokens`).
            try:
                res = self.plugin_call(
                    "generate",
                    {"role": "program_sub", "model": m.canonical, "system": [system_prompt],
                     "messages": [{"role": "user", "text": prompt[: lim.max_input_chars]}], "sessionID": sid,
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
                raise
            cost = res.get("cost")
            known = isinstance(cost, (int, float)) and not isinstance(cost, bool) and math.isfinite(float(cost))
            tok = res.get("tokens") if isinstance(res.get("tokens"), Mapping) else {}
            with lock:
                if known:
                    spend["usd"] += max(0.0, float(cost))
                else:
                    spend["unknown"] += 1
                spend["calls"] += 1
                if isinstance(tok.get("output"), (int, float)):
                    spend["tokens"] += int(tok["output"])
            # Settle the provider's reported usage, not an estimate from the truncated answer.
            ledger.report_usage(output_tokens=tok.get("output"), reasoning_tokens=tok.get("reasoning"),
                                input_tokens=tok.get("input"), cost_usd=float(cost) if known else None)
            return str(res.get("text") or "")[: lim.max_tokens_per_call * CHARS_PER_TOKEN]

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
        call_no = len(self.meta[sid]["program_calls"]) + 1
        res = ProgramRuntime().execute(spec, args=prog_args, workspace_root=sess.root,
                                       bridge=bridge, rollout_id=f"prog-{hashlib.sha256(sid.encode()).hexdigest()[:8]}-{call_no}")
        self.data.ensure()
        self.data.record_spend("program", spend["usd"], session_id=sid, program=spec.name, program_hash=spec.content_hash,
                               cost_unknown_calls=spend["unknown"])
        committed = ledger.committed()
        record = {
            "at": self.clock(), "call": call_no, "program": spec.name, "program_hash": spec.content_hash, "source": spec.source,
            # `ok` is the accepted outcome (an oracle rejection is a failed call); `executed_ok` is execution.
            "ok": res.accepted, "accepted": res.accepted, "executed_ok": res.ok, "oracle_rejected": res.oracle_rejected,
            "abstained": res.abstained, "oracle_verified": res.oracle_verified, "oracle_kind": res.oracle_kind,
            "result_digest": res.result_digest(), "sub_calls": res.sub_calls_used, "cost_usd": round(spend["usd"], 6),
            "cost_unknown_calls": spend["unknown"], "refused_sub_calls": spend["refused"], "sub_call_model": model.canonical,
            "ledger": {"requests": committed.requests, "max_output_tokens": committed.max_output_tokens,
                       "wall_seconds": round(committed.wall_seconds, 3)},
            "limits": dict(res.limits), "limit_violations": list(res.limit_violations), "wall_s": res.wall_s,
            "verified_pointers": len(res.verified_pointers), "invalid_pointers": len(res.invalid_pointers),
            "subcall_checks": [dict(c) for c in res.subcall_checks], "error": res.error[:300], "sandboxed": res.sandboxed,
            "args_digest": hashlib.sha256(json.dumps(prog_args, sort_keys=True, default=str).encode()).hexdigest()[:16],
        }
        m = self.meta[sid]
        if len(m["program_calls"]) < MAX_PROGRAM_RECORDS:
            m["program_calls"].append(record)
        # Observed application (§2.3): the executor called the program; outcome association comes later.
        application = {"at": record["at"], "item": f"program:{spec.name}@{spec.content_hash}", "kind": "application",
                       "via": PROGRAM_TOOL, "call": call_no, "ok": res.accepted}
        if len(m["applications"]) < MAX_PROGRAM_RECORDS:
            m["applications"].append(application)
        if self._telemetry_on():
            self.data.append_telemetry(sid, {"kind": "program_call", **record})
            self.data.append_telemetry(sid, {**application, "kind": "observed_application", "channel": "application"})
        m["last_activity_at"] = self.clock()
        self._persist(sid)
        # Only accepted output reaches the executor; a rejected answer becomes an explicit abstention.
        reply = res.to_dict() | {"cost_usd": record["cost_usd"], "result_digest": record["result_digest"],
                                 "output": json.dumps(res.executor_view(), indent=1, default=str)}
        if not res.accepted:
            reply["pointers"] = []
        return reply

    def sources_load(self, params: Mapping[str, Any]) -> dict[str, Any]:
        """Workspace files for a Code Mode script (RQ-A2 `codemode` arm): rlm_query's loader, read-only.

        Same confinement and limits as `evoh_rlm_query` (session root and saved tool output, sensitive
        paths refused, JFR converted to text), so both tool arms see the same evidence.
        """
        from .rlm_tool import load_sources

        if not self.forced.get("codemode_sources"):
            raise RpcError("not_enabled", "Code Mode sources are enabled only in controlled codemode runs")
        sess = self._session(params)
        files, omitted = load_sources([str(s) for s in params.get("sources") or []], sess.root)
        m = self.meta[sess.session_id]
        m["codemode_source_calls"] = int(m.get("codemode_source_calls", 0)) + 1
        self._persist(sess.session_id)
        return {"files": files, "omitted": omitted}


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
                          run_wall_s: float | None = None) -> dict[str, Any]:
    """Observable units and dollar cap of a run's sub-call envelope, from its forced settings.

    Only the kinds the forced profile enables count: programs (`+programs` / `programs: true`), rlm
    (`evoh-rlm`, `evoh-full`) and distillation (capture on). Output tokens are PROVIDER limits: the
    program sub-call limit is `program_provider_output_limit` (floored at
    `PROGRAM_SUB_MIN_OUTPUT_TOKENS`), the rlm root/sub limits and the distill limit. The wall bound is
    the sum of per-call timeouts, at most the run's wall cap. Returns `{"requests", "max_output_tokens",
    "wall_seconds", "cap_usd", "unknown_allowance_usd", "by_kind"}`.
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
        n = max(0, int(b.program_sub_calls))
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
        self.app = app_factory(self.plugin_call)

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

    def _respond(self, rid: Any, method: str, params: Mapping[str, Any]) -> None:
        try:
            result = self.app.handle(method, params)
            self._write({"id": rid, "ok": True, "result": result})
        except RpcError as exc:
            self._write({"id": rid, "ok": False, "error": {"code": exc.code, "message": str(exc)}})
        except Exception as exc:  # report, never crash the loop
            sys.stderr.write(traceback.format_exc())
            self._write({"id": rid, "ok": False, "error": {"code": "internal", "message": f"{type(exc).__name__}: {str(exc)[:300]}"}})

    def serve(self) -> None:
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
            if method in SLOW_METHODS:
                self._pool.submit(self._respond, msg.get("id"), method, params)
            else:
                self._respond(msg.get("id"), method, params)
        self._pool.shutdown(wait=False, cancel_futures=True)


def main_sidecar(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="evoh sidecar")
    ap.add_argument("--directory", required=True)
    ap.add_argument("--data-root", default=None)
    ap.add_argument("--forced-json", default=None,
                    help="Controlled-run settings: profile (or spec, e.g. evoh-views+programs), arm, capture, persist, rlm_cap_usd, "
                         "state_placement, codemode_sources, programs, seed_programs, program_cap_usd, exec_readonly, c12, "
                         "subcall_envelope, program_sub_model, rlm_root_model, rlm_sub_model, distill_model")
    ap.add_argument("--exec-store", default=None)
    ap.add_argument("--exec-scope", default="evoh/exec/java")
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

"""Stage 3a RLM runtimes and reservation-enforcing Gateway HTTP shim (§9.3, P4).

Standardizes on the two real pinned local runtimes behind a common `RLMRuntime` protocol:
1. `HarnessCGRuntime`: wraps harness-cg's `src/rlm_train/worker.py` (stdlib-only JSONL stdio worker, MIT,
   vendored verbatim as `core/vendor/harness_cg/worker.py`; `[toolchain] rlm_worker` selects another copy)
   behind `GatewaySubCallHttpShim` with optional Bubblewrap
   sandboxing (`use_bwrap=True`). Fixes harness-cg's check-then-dispatch budget race by
   enforcing atomic reservations in `GatewaySubCallBridge`.
2. `PrimeAgentRuntime`: wraps pinned `references/projects/prime-agent/prime-agent-runtime/src` (a research
   checkout; `[toolchain] prime_agent_src` selects another location)
   (`python -m rlm.repl`, protocol v3) and bridges `llm_query` / `llm_query_batched` over
   stdio `host_request` / `host_reply` directly into `GatewaySubCallBridge` (zero network socket
   required inside the REPL, enabling `--unshare-net` + `--clearenv` Bubblewrap isolation).

Phase 3 hardening:
- Sets `PYTHONDONTWRITEBYTECODE=1` on child runtimes so pinned reference repos stay clean.
- Supports per-analysis scoped sub-call caps via `bridge.scoped(max_sub_calls=...)`.
- Realistic default execution timeout (`180s`) so live provider latencies don't prematurely kill serial sub-calls.

WP-B2 (§2.5):
- `SubCallBroker` checks `Content-Length` against its body cap before reading any body bytes.
- A broker (and the bridge behind it) serves exactly ONE role and ONE model. The allowlists can only
  name that role/model (anything wider is a construction error), and a request that carries a
  different `role` or `model` label is refused with 403. The worker never chooses its model.
- Fan-out: a broker can cap the prompts per batched request (`max_batch`) and the number of
  sub-call requests in flight at once (`max_concurrent`); excess is refused, never queued.
- Inside Bubblewrap the worker runs under `prlimit` (CPU seconds, process count, no core dumps), so
  the limits apply inside the sandbox to the worker and anything it starts.
- `PrimeAgentRuntime` gets a minimal environment, never the host's full `os.environ`.
"""
from __future__ import annotations

from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import queue
import shutil
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Callable, Mapping, Protocol, Sequence

from .config import ModelRef
from .gateway import GatewayClient
from .ledger import BudgetExceededError, BudgetLedger, ObservableUnits, ReservationState


REPO_ROOT = Path(__file__).resolve().parents[3]
# The vendored harness-cg worker (core/vendor/harness_cg/README.md); `[toolchain] rlm_worker` overrides it.
VENDORED_HARNESS_CG_WORKER = Path(__file__).resolve().parent / "vendor" / "harness_cg" / "worker.py"
HARNESS_CG_WORKER_PATH = VENDORED_HARNESS_CG_WORKER
PRIME_AGENT_RUNTIME_SRC = (
    REPO_ROOT / "references" / "projects" / "prime-agent" / "prime-agent-runtime" / "src"
)


def _toolchain_setting(key: str, cfg: Any = None) -> str:
    if cfg is None:
        from .config import load_config

        cfg = load_config()
    return str(cfg.section("toolchain").get(key) or "")


def harness_cg_worker_path(cfg: Any = None) -> Path:
    """The RLM REPL worker: `[toolchain] rlm_worker` when configured, else the vendored copy."""
    raw = _toolchain_setting("rlm_worker", cfg)
    return Path(raw).expanduser() if raw else VENDORED_HARNESS_CG_WORKER


def prime_agent_runtime_src(cfg: Any = None) -> Path:
    """The prime-agent runtime sources: `[toolchain] prime_agent_src` when configured, else the research checkout."""
    raw = _toolchain_setting("prime_agent_src", cfg)
    return Path(raw).expanduser() if raw else PRIME_AGENT_RUNTIME_SRC


class RLMRuntimeError(RuntimeError):
    """Raised when an RLM runtime fails startup, protocol framing, or execution."""


class RuntimeUnavailableError(RLMRuntimeError):
    """Raised when a pinned local runtime source tree is missing."""


@dataclass(frozen=True)
class SubCallRecord:
    """Recorded telemetry for one delegated RLM sub-call (§9.2, §9.7)."""

    call_index: int
    rollout_id: str
    role: str
    model: str
    prompt_chars: int
    response_chars: int
    ok: bool
    error: str = ""
    latency_s: float = 0.0
    replayed: bool = False


SubCallCallable = Callable[[str, str, ModelRef], str]


class GatewaySubCallBridge:
    """Atomic reservation-enforcing sub-call bridge shared by all RLM runtimes (§9.3, P4).

    Every sub-call atomically claims a slot under `self._lock` AND reserves observable units
    in `BudgetLedger` before dispatch. Use `bridge.scoped(max_sub_calls=...)` for per-analysis
    caps while sharing the same underlying `BudgetLedger` and gateway client.
    """

    def __init__(
        self,
        *,
        ledger: BudgetLedger,
        model: ModelRef,
        role: str = "rlm_sub",
        task_id: str = "adhoc",
        max_sub_calls: int = 32,
        max_output_tokens_per_call: int = 2048,
        per_call_timeout_s: float = 90.0,
        gateway_client: GatewayClient | None = None,
        custom_handler: SubCallCallable | None = None,
        system_prompt: str = (
            "You are a bounded semantic sub-analyzer for EvoH B1. "
            "Respond strictly in the requested structured JSON format citing only observed pointers."
        ),
        replayed: bool = False,
        max_response_chars: int | None = None,
        deadline_monotonic: float | None = None,
    ) -> None:
        if gateway_client is None and custom_handler is None:
            raise ValueError("GatewaySubCallBridge requires either gateway_client or custom_handler")
        if max_sub_calls < 0:
            raise ValueError("max_sub_calls must be >= 0")
        self.ledger = ledger
        self.model = model
        self.role = role
        self.task_id = task_id
        self.max_sub_calls = max_sub_calls
        self.max_output_tokens_per_call = max_output_tokens_per_call
        self.per_call_timeout_s = per_call_timeout_s
        self._gateway = gateway_client
        self._handler = custom_handler
        self._system_prompt = system_prompt
        self.replayed = replayed
        # Output-size cap applied to every response (the token cap's observable proxy) and a wall
        # deadline after which no new sub-call is dispatched (a program's declared time limit).
        self.max_response_chars = max_response_chars
        self.deadline_monotonic = deadline_monotonic

        self._lock = threading.Lock()
        self._dispatched_count = 0
        self._records: list[SubCallRecord] = []

    @property
    def system_prompt(self) -> str:
        return self._system_prompt

    def scoped(
        self,
        *,
        max_sub_calls: int | None = None,
        task_id: str | None = None,
        system_prompt: str | None = None,
        max_output_tokens_per_call: int | None = None,
        max_response_chars: int | None = None,
        deadline_monotonic: float | None = None,
    ) -> "GatewaySubCallBridge":
        """Create a fresh per-analysis bridge with its own sub-call cap sharing the same ledger & gateway."""
        return GatewaySubCallBridge(
            ledger=self.ledger,
            model=self.model,
            role=self.role,
            task_id=task_id or self.task_id,
            max_sub_calls=self.max_sub_calls if max_sub_calls is None else max_sub_calls,
            max_output_tokens_per_call=(
                self.max_output_tokens_per_call if max_output_tokens_per_call is None else max_output_tokens_per_call
            ),
            per_call_timeout_s=self.per_call_timeout_s,
            gateway_client=self._gateway,
            custom_handler=self._handler,
            system_prompt=self._system_prompt if system_prompt is None else system_prompt,
            replayed=self.replayed,
            max_response_chars=self.max_response_chars if max_response_chars is None else max_response_chars,
            deadline_monotonic=self.deadline_monotonic if deadline_monotonic is None else deadline_monotonic,
        )

    @property
    def call_count(self) -> int:
        with self._lock:
            return self._dispatched_count

    def records(self) -> tuple[SubCallRecord, ...]:
        with self._lock:
            return tuple(self._records)

    def _cap_response(self, text: str) -> str:
        cap = self.max_response_chars
        if cap is None or len(text) <= cap:
            return text
        return text[:cap] + f"\n...[sub-call output cap: {len(text) - cap} chars dropped]"

    def invoke(self, prompt: str, *, rollout_id: str = "default") -> dict[str, Any]:
        """Dispatch one sub-call with atomic sub-call cap & `BudgetLedger` reservation."""
        with self._lock:
            if self._dispatched_count >= self.max_sub_calls:
                return {
                    "error": f"sub-call budget exhausted ({self._dispatched_count}/{self.max_sub_calls})",
                    "budget_exceeded": True,
                }
            if self.deadline_monotonic is not None and time.monotonic() >= self.deadline_monotonic:
                return {"error": "sub-call refused: the declared wall-time limit has passed", "budget_exceeded": True}
            self._dispatched_count += 1
            call_idx = self._dispatched_count

        t0 = time.monotonic()
        if self._gateway is not None:
            try:
                res = self._gateway.generate_exact(
                    role=self.role,
                    model=self.model,
                    system=[self._system_prompt],
                    messages=[{"role": "user", "text": prompt}],
                    options={"evohNoTools": True},
                    task_id=self.task_id,
                    purpose=f"{self.role}:{rollout_id}:{call_idx}",
                    max_output_tokens=self.max_output_tokens_per_call,
                    replayed=self.replayed,
                    timeout_s=self.per_call_timeout_s,
                )
                elapsed = round(time.monotonic() - t0, 4)
                text_out = self._cap_response(res.text)
                rec = SubCallRecord(
                    call_index=call_idx,
                    rollout_id=rollout_id,
                    role=self.role,
                    model=self.model.canonical,
                    prompt_chars=len(prompt),
                    response_chars=len(text_out),
                    ok=True,
                    latency_s=elapsed,
                    replayed=res.replayed,
                )
                with self._lock:
                    self._records.append(rec)
                return {"response": text_out}
            except BudgetExceededError as exc:
                elapsed = round(time.monotonic() - t0, 4)
                with self._lock:
                    self._records.append(
                        SubCallRecord(
                            call_index=call_idx,
                            rollout_id=rollout_id,
                            role=self.role,
                            model=self.model.canonical,
                            prompt_chars=len(prompt),
                            response_chars=0,
                            ok=False,
                            error=str(exc),
                            latency_s=elapsed,
                            replayed=self.replayed,
                        )
                    )
                return {"error": f"ledger budget exceeded: {exc}", "budget_exceeded": True}
            except Exception as exc:
                elapsed = round(time.monotonic() - t0, 4)
                with self._lock:
                    self._records.append(
                        SubCallRecord(
                            call_index=call_idx,
                            rollout_id=rollout_id,
                            role=self.role,
                            model=self.model.canonical,
                            prompt_chars=len(prompt),
                            response_chars=0,
                            ok=False,
                            error=str(exc),
                            latency_s=elapsed,
                            replayed=self.replayed,
                        )
                    )
                return {"error": str(exc)}

        assert self._handler is not None
        try:
            reservation = self.ledger.reserve(
                ObservableUnits(
                    requests=1,
                    max_output_tokens=self.max_output_tokens_per_call,
                    wall_seconds=self.per_call_timeout_s,
                ),
                role=self.role,
                purpose=f"{self.role}:{rollout_id}:{call_idx}",
                task_id=self.task_id,
                replayed=self.replayed,
            )
            self.ledger.dispatch(
                reservation.reservation_id, model=self.model.model_id, variant=self.model.variant
            )
        except BudgetExceededError as exc:
            elapsed = round(time.monotonic() - t0, 4)
            with self._lock:
                self._records.append(
                    SubCallRecord(
                        call_index=call_idx,
                        rollout_id=rollout_id,
                        role=self.role,
                        model=self.model.canonical,
                        prompt_chars=len(prompt),
                        response_chars=0,
                        ok=False,
                        error=str(exc),
                        latency_s=elapsed,
                        replayed=self.replayed,
                    )
                )
            return {"error": f"ledger budget exceeded: {exc}", "budget_exceeded": True}

        try:
            text = self._cap_response(self._handler(prompt, self.role, self.model))
            elapsed = round(time.monotonic() - t0, 4)
            est_out = max(1, min(self.max_output_tokens_per_call, len(text) // 4 + 1))
            self.ledger.finish(
                reservation.reservation_id,
                outcome=ReservationState.SETTLED,
                actual=ObservableUnits(requests=1, max_output_tokens=est_out, wall_seconds=elapsed),
                output_tokens=est_out,
                latency_s=elapsed,
            )
            with self._lock:
                self._records.append(
                    SubCallRecord(
                        call_index=call_idx,
                        rollout_id=rollout_id,
                        role=self.role,
                        model=self.model.canonical,
                        prompt_chars=len(prompt),
                        response_chars=len(text),
                        ok=True,
                        latency_s=elapsed,
                        replayed=self.replayed,
                    )
                )
            return {"response": text}
        except Exception as exc:
            elapsed = round(time.monotonic() - t0, 4)
            self.ledger.finish(
                reservation.reservation_id,
                outcome=ReservationState.FAILED,
                actual=ObservableUnits(requests=1, max_output_tokens=0, wall_seconds=elapsed),
                latency_s=elapsed,
            )
            with self._lock:
                self._records.append(
                    SubCallRecord(
                        call_index=call_idx,
                        rollout_id=rollout_id,
                        role=self.role,
                        model=self.model.canonical,
                        prompt_chars=len(prompt),
                        response_chars=0,
                        ok=False,
                        error=str(exc),
                        latency_s=elapsed,
                        replayed=self.replayed,
                    )
                )
            return {"error": str(exc)}

    def invoke_batched(self, prompts: Sequence[str], *, rollout_id: str = "default") -> dict[str, Any]:
        responses: list[str] = []
        for p in prompts:
            res = self.invoke(str(p), rollout_id=rollout_id)
            if "error" in res and res["error"]:
                responses.append(f"Error: {res['error']}")
            else:
                responses.append(str(res.get("response", "")))
        return {"responses": responses}


class GatewaySubCallHttpShim:
    """Local HTTP shim speaking harness-cg's `/rollout/<id>/llm_query[_batched]` protocol (§9.3)."""

    def __init__(self, bridge: GatewaySubCallBridge, *, host: str = "127.0.0.1", port: int = 0) -> None:
        self.bridge = bridge
        self._host = host
        self._port = port
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def url(self) -> str:
        if self._server is None:
            raise RLMRuntimeError("GatewaySubCallHttpShim not started")
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    def start(self) -> str:
        bridge = self.bridge

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0") or 0)
                raw = self.rfile.read(length)
                try:
                    body = json.loads(raw.decode("utf-8")) if raw else {}
                except json.JSONDecodeError as exc:
                    self._reply(400, {"error": f"bad json: {exc}"})
                    return

                parts = [p for p in self.path.split("/") if p]
                if len(parts) != 3 or parts[0] != "rollout":
                    self._reply(404, {"error": f"unknown path: {self.path}"})
                    return
                rollout_id, endpoint = parts[1], parts[2]
                if endpoint == "llm_query":
                    result = bridge.invoke(str(body.get("prompt", "")), rollout_id=rollout_id)
                    self._reply(200, result)
                elif endpoint == "llm_query_batched":
                    prompts = body.get("prompts")
                    if not isinstance(prompts, list):
                        self._reply(400, {"error": "prompts must be a list"})
                        return
                    result = bridge.invoke_batched(prompts, rollout_id=rollout_id)
                    self._reply(200, result)
                else:
                    self._reply(404, {"error": f"unknown endpoint: {endpoint}"})

            def _reply(self, status: int, payload: Mapping[str, Any]) -> None:
                encoded = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

        self._server = ThreadingHTTPServer((self._host, self._port), _Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self.url

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    def __enter__(self) -> "GatewaySubCallHttpShim":
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.stop()


@dataclass(frozen=True)
class RLMExecResult:
    """Normalized execution output across all `RLMRuntime` backends."""

    stdout: str
    stderr: str
    final_answer: str | None
    execution_time_s: float
    locals_keys: tuple[str, ...] = ()
    ok: bool = True
    error: str = ""


class RLMRuntime(Protocol):
    """Common protocol for Stage 3a candidate RLM runtimes (§9.3)."""

    name: str
    bridge: GatewaySubCallBridge

    def start(self, rollout_id: str, *, context: Any) -> None: ...
    def execute(self, code: str) -> RLMExecResult: ...
    def stop(self) -> None: ...
    def __enter__(self) -> "RLMRuntime": ...
    def __exit__(self, exc_type, exc, tb) -> None: ...


class _ThreadingUnixHTTPServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    allow_reuse_address = True


class SubCallBroker:
    """Scoped Unix-domain socket HTTP broker for sandboxed REPL/program sub-calls (§2.5, Tier A8).

    Enforces:
    - one role and one model per broker: the bridge's. `allowed_roles` / `allowed_models` may only
      name that role / that model (a wider allowlist raises `ValueError` at construction), and any
      request carrying a different `role` or `model` label is refused (403). The bind-mounted socket
      is therefore a capability for exactly one (task, role, model);
    - rollout/task ownership (`expected_rollout_id`);
    - per-call reservations through `GatewaySubCallBridge`;
    - request body size: `Content-Length` is required and checked against `max_body_bytes` BEFORE
      any body byte is read (411 / 413, connection closed);
    - input and output size caps (`max_input_chars`, `max_output_chars`);
    - fan-out: at most `max_batch` prompts per batched request and at most `max_concurrent`
      requests in flight (429 beyond it; requests are refused, never queued).
    """

    def __init__(
        self,
        bridge: GatewaySubCallBridge,
        *,
        socket_path: Path,
        expected_rollout_id: str,
        allowed_roles: Sequence[str] | None = None,
        allowed_models: Sequence[str] | None = None,
        max_input_chars: int = 40_000,
        max_output_chars: int = 20_000,
        max_batch: int | None = None,
        max_concurrent: int | None = None,
        max_body_bytes: int | None = None,
    ) -> None:
        self.bridge = bridge
        self.socket_path = Path(socket_path).resolve()
        self.expected_rollout_id = expected_rollout_id
        own_models = frozenset({bridge.model.canonical, f"{bridge.model.provider_id}/{bridge.model.model_id}"})
        roles = frozenset(allowed_roles) if allowed_roles is not None else frozenset({bridge.role})
        if roles != frozenset({bridge.role}):
            raise ValueError(
                f"a sub-call broker serves exactly one role (its bridge's {bridge.role!r}); got allowlist {sorted(roles)}"
            )
        models = frozenset(allowed_models) if allowed_models is not None else own_models
        if not models or not models <= own_models:
            raise ValueError(
                f"a sub-call broker serves exactly one model (its bridge's {bridge.model.canonical!r}); got {sorted(models)}"
            )
        self.allowed_roles = roles
        self.allowed_models = models
        self.max_input_chars = max(100, int(max_input_chars))
        self.max_output_chars = max(100, int(max_output_chars))
        self.max_batch = None if max_batch is None else max(1, int(max_batch))
        self.max_concurrent = None if max_concurrent is None else max(1, int(max_concurrent))
        # JSON escapes a character as at most 12 bytes (an escaped surrogate pair); plus envelope room.
        default_body = 12 * self.max_input_chars * (self.max_batch or 8) + 64 * 1024
        self.max_body_bytes = int(max_body_bytes) if max_body_bytes is not None else default_body
        self._inflight = threading.BoundedSemaphore(self.max_concurrent) if self.max_concurrent else None
        self._server: _ThreadingUnixHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._stats_lock = threading.Lock()
        self.rejected_requests: list[dict[str, Any]] = []
        self.accepted_requests = 0
        self.body_bytes_read = 0
        self._active = 0
        self.max_observed_concurrency = 0

    def _reject(self, code: int, reason: str, path: str) -> None:
        with self._stats_lock:
            self.rejected_requests.append({"code": code, "reason": reason, "path": path})

    def _validate_policy(self, rollout_id: str, role: Any, model: Any) -> tuple[int, str] | None:
        if rollout_id != self.expected_rollout_id:
            return 403, f"rollout ownership mismatch: got {rollout_id!r}, expected {self.expected_rollout_id!r}"
        if role is not None and role not in self.allowed_roles:
            return 403, f"role {role!r} not served by this broker (serves {sorted(self.allowed_roles)})"
        if model is not None and model not in self.allowed_models:
            return 403, f"model {model!r} not served by this broker (serves {sorted(self.allowed_models)})"
        return None

    def _cap_output(self, text: str) -> str:
        if len(text) <= self.max_output_chars:
            return text
        return text[: self.max_output_chars] + f"\n...[broker truncated {len(text) - self.max_output_chars} chars]"

    def start(self) -> Path:
        if self.socket_path.exists():
            self.socket_path.unlink()
        self.socket_path.parent.mkdir(parents=True, exist_ok=True)
        broker = self

        class _UnixHandler(BaseHTTPRequestHandler):
            # UnixStreamServer returns an empty client_address tuple; normalize for BaseHTTPRequestHandler.
            def address_string(self) -> str:
                return "unix-broker"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def do_POST(self) -> None:  # noqa: N802
                # The declared size is checked before a single body byte is read.
                raw_len = self.headers.get("Content-Length")
                if raw_len is None:
                    broker._reject(411, "Content-Length required", self.path)
                    self.close_connection = True
                    self._reply(411, {"error": "Content-Length required"})
                    return
                try:
                    length = int(raw_len)
                except ValueError:
                    length = -1
                if length < 0:
                    broker._reject(400, f"bad Content-Length {raw_len!r}", self.path)
                    self.close_connection = True
                    self._reply(400, {"error": "bad Content-Length"})
                    return
                if length > broker.max_body_bytes:
                    msg = f"request body {length} bytes exceeds broker limit {broker.max_body_bytes}"
                    broker._reject(413, msg, self.path)
                    self.close_connection = True
                    self._reply(413, {"error": msg, "too_large": True})
                    return
                raw = self.rfile.read(length)
                with broker._stats_lock:
                    broker.body_bytes_read += len(raw)
                try:
                    body = json.loads(raw.decode("utf-8")) if raw else {}
                except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                    self._reply(400, {"error": f"bad json: {exc}"})
                    return
                if not isinstance(body, dict):
                    self._reply(400, {"error": "body must be a JSON object"})
                    return

                parts = [p for p in self.path.split("/") if p]
                if len(parts) != 3 or parts[0] != "rollout":
                    self._reply(404, {"error": f"unknown path: {self.path}"})
                    return
                rollout_id, endpoint = parts[1], parts[2]
                err = broker._validate_policy(rollout_id, body.get("role"), body.get("model"))
                if err is not None:
                    code, msg = err
                    broker._reject(code, msg, self.path)
                    self._reply(code, {"error": msg})
                    return
                if endpoint not in ("llm_query", "llm_query_batched"):
                    self._reply(404, {"error": f"unknown endpoint: {endpoint}"})
                    return
                if endpoint == "llm_query_batched":
                    prompts = body.get("prompts")
                    if not isinstance(prompts, list):
                        self._reply(400, {"error": "prompts must be a list"})
                        return
                    if broker.max_batch is not None and len(prompts) > broker.max_batch:
                        msg = f"batch of {len(prompts)} prompts exceeds the fan-out limit {broker.max_batch}"
                        broker._reject(413, msg, self.path)
                        self._reply(413, {"error": msg, "fan_out_exceeded": True})
                        return
                    for idx, p in enumerate(prompts):
                        if len(str(p)) > broker.max_input_chars:
                            msg = f"prompts[{idx}] length {len(str(p))} exceeds broker limit {broker.max_input_chars}"
                            broker._reject(413, msg, self.path)
                            self._reply(413, {"error": msg, "too_large": True})
                            return
                else:
                    prompt = str(body.get("prompt", ""))
                    if len(prompt) > broker.max_input_chars:
                        msg = f"prompt length {len(prompt)} exceeds broker limit {broker.max_input_chars}"
                        broker._reject(413, msg, self.path)
                        self._reply(413, {"error": msg, "too_large": True})
                        return
                sem = broker._inflight
                if sem is not None and not sem.acquire(blocking=False):
                    msg = f"more than {broker.max_concurrent} concurrent sub-call requests (fan-out limit)"
                    broker._reject(429, msg, self.path)
                    self._reply(429, {"error": msg, "fan_out_exceeded": True})
                    return
                with broker._stats_lock:
                    broker.accepted_requests += 1
                    broker._active += 1
                    broker.max_observed_concurrency = max(broker.max_observed_concurrency, broker._active)
                try:
                    if endpoint == "llm_query":
                        result = broker.bridge.invoke(str(body.get("prompt", "")), rollout_id=rollout_id)
                        if "response" in result and isinstance(result["response"], str):
                            result = {**result, "response": broker._cap_output(result["response"])}
                    else:
                        result = broker.bridge.invoke_batched(body["prompts"], rollout_id=rollout_id)
                        if "responses" in result and isinstance(result["responses"], list):
                            result = {**result, "responses": [broker._cap_output(str(r)) for r in result["responses"]]}
                finally:
                    with broker._stats_lock:
                        broker._active -= 1
                    if sem is not None:
                        sem.release()
                self._reply(200, result)

            def _reply(self, status: int, payload: Mapping[str, Any]) -> None:
                encoded = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded)))
                if self.close_connection:
                    self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(encoded)

        self._server = _ThreadingUnixHTTPServer(str(self.socket_path), _UnixHandler)
        os.chmod(self.socket_path, 0o600)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self.socket_path

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
        if self.socket_path.exists():
            try:
                self.socket_path.unlink()
            except OSError:
                pass


_WORKER_UNIX_BOOTSTRAP = """\
import http.client
import os
import runpy
import socket
import sys
import urllib.request

_SOCK_PATH = os.environ.get("RLM_TRAIN_BROKER_SOCK", "")

class _UnixHTTPConnection(http.client.HTTPConnection):
    def connect(self):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        if self.timeout is not None:
            sock.settimeout(self.timeout)
        sock.connect(_SOCK_PATH)
        self.sock = sock

class _UnixHTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        if _SOCK_PATH and req.host == "evoh-broker":
            return self.do_open(lambda host, **kw: _UnixHTTPConnection(host, **kw), req)
        return super().http_open(req)

if _SOCK_PATH:
    urllib.request.install_opener(urllib.request.build_opener(_UnixHTTPHandler()))

_worker_script = sys.argv[1]
sys.argv = [_worker_script, *sys.argv[2:]]
runpy.run_path(_worker_script, run_name="__main__")
"""


PRLIMIT_BIN = "/usr/bin/prlimit"


def bwrap_available() -> bool:
    """True when Bubblewrap is on PATH. Sandboxed C11 programs and `rlm_query` refuse to run otherwise."""
    return shutil.which("bwrap") is not None


def _prlimit_argv(*, cpu_seconds: int | None, max_procs: int | None) -> list[str]:
    """`prlimit` prefix run INSIDE the sandbox, so the limits cover the worker and all its children.

    CPU: soft limit sends SIGXCPU, the hard limit (soft + 5 s) SIGKILL. Process count: RLIMIT_NPROC,
    counted inside the sandbox's user namespace (bwrap's init and every thread count). No core dumps.
    """
    if cpu_seconds is None and max_procs is None:
        return []
    if not Path(PRLIMIT_BIN).is_file():
        raise RLMRuntimeError(f"resource limits requested but {PRLIMIT_BIN} is missing; refusing to run unlimited")
    argv = [PRLIMIT_BIN, "--core=0"]
    if cpu_seconds is not None:
        cpu = max(1, int(cpu_seconds))
        argv.append(f"--cpu={cpu}:{cpu + 5}")
    if max_procs is not None:
        n = max(2, int(max_procs))
        argv.append(f"--nproc={n}:{n}")
    argv.append("--")
    return argv


def build_bwrap_prefix(
    *,
    scratch_dir: Path,
    read_only_binds: Sequence[Path],
    rw_binds: Sequence[tuple[Path, Path]] = (),
    share_net: bool = False,
    env_vars: Mapping[str, str] | None = None,
    cpu_seconds: int | None = None,
    max_procs: int | None = None,
) -> list[str]:
    """Build a hardened Bubblewrap isolation prefix with `--clearenv` and `--unshare-net` by default.

    With `cpu_seconds` / `max_procs`, the prefix ends with a `prlimit ... --` wrapper that executes
    inside the sandbox, so the command appended to the prefix runs under those rlimits.
    """
    bwrap = shutil.which("bwrap")
    if not bwrap:
        raise RLMRuntimeError("bwrap requested but not installed on PATH")
    limits = _prlimit_argv(cpu_seconds=cpu_seconds, max_procs=max_procs)
    cmd = [
        bwrap,
        "--die-with-parent",
        "--clearenv",
        "--unshare-ipc",
        "--unshare-pid",
        "--unshare-uts",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--ro-bind",
        "/usr",
        "/usr",
        "--ro-bind",
        "/lib",
        "/lib",
        "--ro-bind",
        "/bin",
        "/bin",
    ]
    if Path("/lib64").exists():
        cmd.extend(["--ro-bind", "/lib64", "/lib64"])
    if not share_net:
        cmd.append("--unshare-net")
    seen_ro: set[str] = {"/usr", "/lib", "/bin", "/lib64"}
    for ro in read_only_binds:
        resolved = str(Path(ro).resolve())
        if resolved in seen_ro or resolved.startswith(("/usr/", "/lib/", "/bin/", "/lib64/")):
            continue
        seen_ro.add(resolved)
        cmd.extend(["--ro-bind", resolved, resolved])
    scratch_resolved = str(Path(scratch_dir).resolve())
    cmd.extend(["--bind", scratch_resolved, scratch_resolved, "--chdir", scratch_resolved])
    for src, dst in rw_binds:
        cmd.extend(["--bind", str(Path(src).resolve()), str(dst)])
    merged_env = {
        "PATH": "/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUNBUFFERED": "1",
        "HOME": scratch_resolved,
        "TMPDIR": scratch_resolved,
    }
    if env_vars:
        merged_env.update(env_vars)
    for k, v in sorted(merged_env.items()):
        cmd.extend(["--setenv", k, v])
    cmd.extend(limits)
    return cmd


class HarnessCGRuntime:
    """Adapter wrapping the harness-cg REPL worker (`harness_cg_worker_path()`; §9.3, §2.5, Tier A8).

    Defaults to Bubblewrap sandboxing (`use_bwrap=True`) with `--unshare-net`, `--clearenv`,
    a temporary copy of `worker.py` (the repository is never mounted), and a scoped Unix-domain
    socket `SubCallBroker` for sub-calls.
    """

    name = "harness-cg"

    def __init__(
        self,
        bridge: GatewaySubCallBridge,
        *,
        worker_path: Path | None = None,
        python_bin: str | None = None,
        exec_timeout_s: float = 180.0,
        mem_cap_gb: float = 4.0,
        use_bwrap: bool = True,
        max_input_chars: int = 40_000,
        max_output_chars: int = 20_000,
        allowed_roles: Sequence[str] | None = None,
        allowed_models: Sequence[str] | None = None,
        cpu_seconds: int | None = None,
        max_procs: int | None = 32,
        max_batch: int | None = None,
        max_concurrent: int | None = None,
    ) -> None:
        if not use_bwrap:
            raise ValueError("the RLM REPL runs model-written code and never runs unsandboxed (use_bwrap=False refused)")
        self.bridge = bridge
        self._worker_path = Path(worker_path if worker_path is not None else harness_cg_worker_path()).resolve()
        # Prefer system `/usr/bin/python3` for the stdlib-only worker under Bubblewrap so HOME/.local is never mounted.
        if python_bin is not None:
            self._python_bin = python_bin
        elif use_bwrap and Path("/usr/bin/python3").is_file():
            self._python_bin = "/usr/bin/python3"
        else:
            self._python_bin = sys.executable
        self._exec_timeout_s = exec_timeout_s
        self._mem_cap_gb = mem_cap_gb
        self._use_bwrap = use_bwrap
        self._max_input_chars = max_input_chars
        self._max_output_chars = max_output_chars
        self._allowed_roles = allowed_roles
        self._allowed_models = allowed_models
        # CPU seconds for the worker's whole life (default: twice the per-cell timeout plus start-up).
        self._cpu_seconds = int(cpu_seconds) if cpu_seconds is not None else int(2 * exec_timeout_s) + 30
        self._max_procs = max_procs
        self._max_batch = max_batch
        self._max_concurrent = max_concurrent
        self._shim: GatewaySubCallHttpShim | None = None
        self._broker: SubCallBroker | None = None
        self._broker_dir: Path | None = None
        self._proc: subprocess.Popen[str] | None = None
        self._seq = 0
        self._scratch: Path | None = None

    def start(self, rollout_id: str, *, context: Any) -> None:
        if not self._worker_path.is_file():
            raise RuntimeUnavailableError(
                f"harness-cg worker.py not found at {self._worker_path}: set `[toolchain] rlm_worker` in an evoh.toml "
                f"layer to a copy of harness-cg's src/rlm_train/worker.py (the package ships one at {VENDORED_HARNESS_CG_WORKER})")
        self._scratch = Path(tempfile.mkdtemp(prefix=f"evoh-hcg-{rollout_id[:16]}-"))
        # Tier A8: copy worker.py into an isolated temp directory so the repository is never mounted.
        worker_stage = self._scratch / "_worker"
        worker_stage.mkdir(parents=True, exist_ok=True)
        staged_worker = worker_stage / "worker.py"
        shutil.copy2(self._worker_path, staged_worker)
        boot_script = worker_stage / "_evoh_worker_boot.py"
        boot_script.write_text(_WORKER_UNIX_BOOTSTRAP, encoding="utf-8")

        # §2.5 / Tier A8: scoped Unix-domain socket broker (no network needed inside sandbox).
        self._broker_dir = Path(tempfile.mkdtemp(prefix="evoh-brk-"))
        host_sock = self._broker_dir / "broker.sock"
        self._broker = SubCallBroker(
            self.bridge,
            socket_path=host_sock,
            expected_rollout_id=rollout_id,
            allowed_roles=self._allowed_roles,
            allowed_models=self._allowed_models,
            max_input_chars=self._max_input_chars,
            max_output_chars=self._max_output_chars,
            max_batch=self._max_batch,
            max_concurrent=self._max_concurrent,
        )
        self._broker.start()

        sandbox_sock = self._scratch / "broker.sock"
        proxy_url = "http://evoh-broker"

        child_env_vars = {
            "RLM_TRAIN_PROXY_URL": proxy_url,
            "RLM_TRAIN_BROKER_SOCK": str(sandbox_sock if self._use_bwrap else host_sock),
            "RLM_TRAIN_ROLLOUT_ID": rollout_id,
            "RLM_TRAIN_DEPTH": "1",
            "RLM_TRAIN_EXEC_TIMEOUT_S": str(self._exec_timeout_s),
            "RLM_TRAIN_REPL_MAX_MEM_GB": str(self._mem_cap_gb),
            "RLM_TRAIN_REPL_SCRATCH": str(self._scratch),
            "PYTHONUNBUFFERED": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
        }

        cmd = [
            self._python_bin,
            "-B",
            "-u",
            str(boot_script),
            str(staged_worker),
            "--proxy-url",
            proxy_url,
            "--rollout-id",
            rollout_id,
            "--depth",
            "1",
        ]
        if self._use_bwrap:
            # Bind-mount the Python prefix only if python_bin lives outside `/usr` (e.g. a uv venv).
            ro_binds: list[Path] = []
            py_real = Path(self._python_bin).resolve()
            if not str(py_real).startswith(("/usr/", "/bin/", "/lib/")):
                ro_binds.append(py_real.parent.parent)
            py_path = Path(self._python_bin)
            if not str(py_path).startswith(("/usr/", "/bin/", "/lib/")):
                ro_binds.append(py_path.parent.parent)
            prefix = build_bwrap_prefix(
                scratch_dir=self._scratch,
                read_only_binds=ro_binds,
                rw_binds=[(host_sock, sandbox_sock)],
                share_net=False,
                env_vars=child_env_vars,
                cpu_seconds=self._cpu_seconds,
                max_procs=self._max_procs,
            )
            cmd = prefix + cmd
            env: dict[str, str] = {"PATH": "/usr/bin:/bin"}
            preexec = None
        else:
            env = {
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                "LANG": "C.UTF-8",
                "HOME": str(self._scratch),
                "TMPDIR": str(self._scratch),
                **child_env_vars,
            }
            cpu_limit = self._cpu_seconds

            def preexec() -> None:  # unsandboxed (explicit B1 opt-out only): CPU cap still applies
                import resource

                resource.setrlimit(resource.RLIMIT_CPU, (cpu_limit, cpu_limit + 5))

        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
            preexec_fn=preexec,
        )
        init = self._read_json_line(timeout_s=15.0)
        if not init.get("ok"):
            self.stop()
            raise RLMRuntimeError(f"harness-cg worker init failed: {init}")

        resp = self._request({"type": "load_context", "payload": context, "index": 0})
        if not resp.get("ok"):
            self.stop()
            raise RLMRuntimeError(f"harness-cg load_context failed: {resp}")

    def broker_stats(self) -> dict[str, Any]:
        """Snapshot of the broker's accept/reject counters (valid until `stop()`)."""
        b = self._broker
        if b is None:
            return {}
        with b._stats_lock:
            return {
                "accepted_requests": b.accepted_requests,
                "rejected_requests": [dict(r) for r in b.rejected_requests],
                "max_observed_concurrency": b.max_observed_concurrency,
                "body_bytes_read": b.body_bytes_read,
            }

    def execute(self, code: str) -> RLMExecResult:
        resp = self._request({"type": "exec", "code": code})
        ok = bool(resp.get("ok", False))
        stderr = str(resp.get("stderr", ""))
        return RLMExecResult(
            stdout=str(resp.get("stdout", "")),
            stderr=stderr,
            final_answer=resp.get("final_answer"),
            execution_time_s=float(resp.get("execution_time", 0.0)),
            locals_keys=tuple(str(k) for k in resp.get("locals_keys", ())),
            ok=ok and not bool(resp.get("error")),
            error=str(resp.get("error", "")),
        )

    def stop(self) -> None:
        if self._proc is not None:
            try:
                if self._proc.poll() is None and self._proc.stdin is not None:
                    self._proc.stdin.write(json.dumps({"id": "_shutdown", "type": "shutdown"}) + "\n")
                    self._proc.stdin.flush()
                    self._proc.wait(timeout=3.0)
            except Exception:
                try:
                    self._proc.kill()
                    self._proc.wait(timeout=2.0)
                except Exception:
                    pass
            finally:
                self._proc = None
        if self._broker is not None:
            self._broker.stop()
            self._broker = None
        if self._broker_dir is not None:
            shutil.rmtree(self._broker_dir, ignore_errors=True)
            self._broker_dir = None
        if self._shim is not None:
            self._shim.stop()
            self._shim = None
        if self._scratch is not None:
            shutil.rmtree(self._scratch, ignore_errors=True)
            self._scratch = None

    def _request(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self._proc is None or self._proc.stdin is None:
            raise RLMRuntimeError("HarnessCGRuntime not started")
        self._seq += 1
        rid = f"r{self._seq}"
        wire = {"id": rid, **payload}
        self._proc.stdin.write(json.dumps(wire) + "\n")
        self._proc.stdin.flush()
        resp = self._read_json_line(timeout_s=self._exec_timeout_s + 15.0)
        if resp.get("id") != rid:
            raise RLMRuntimeError(f"harness-cg reply id mismatch: expected {rid}, got {resp.get('id')}")
        return resp

    def _read_json_line(self, *, timeout_s: float) -> dict[str, Any]:
        assert self._proc is not None and self._proc.stdout is not None
        out_q: queue.Queue[str | Exception] = queue.Queue()

        def _reader() -> None:
            try:
                assert self._proc is not None and self._proc.stdout is not None
                line = self._proc.stdout.readline()
                out_q.put(line)
            except Exception as exc:
                out_q.put(exc)

        t = threading.Thread(target=_reader, daemon=True)
        t.start()
        try:
            item = out_q.get(timeout=timeout_s)
        except queue.Empty as exc:
            self.stop()
            raise RLMRuntimeError(f"harness-cg worker timed out after {timeout_s}s") from exc
        if isinstance(item, Exception):
            raise RLMRuntimeError(f"harness-cg stdout read failed: {item}") from item
        if not item:
            stderr = self._proc.stderr.read() if self._proc.stderr else ""
            raise RLMRuntimeError(f"harness-cg worker closed stdout; stderr={stderr[:500]}")
        return json.loads(item)

    def __enter__(self) -> "HarnessCGRuntime":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.stop()


class PrimeAgentRuntime:
    """Adapter wrapping `references/projects/prime-agent/prime-agent-runtime` (`python -m rlm.repl`, §9.3).

    Bridges `llm_query` and `llm_query_batched` over stdio `host_request`/`host_reply` directly
    into `GatewaySubCallBridge` so the worker process requires zero network access (`--unshare-net`).
    """

    name = "prime-agent"

    def __init__(
        self,
        bridge: GatewaySubCallBridge,
        *,
        runtime_src: Path | None = None,
        python_bin: str = sys.executable,
        exec_timeout_s: float = 180.0,
        use_bwrap: bool = True,
    ) -> None:
        if not use_bwrap:
            raise ValueError("the RLM REPL runs model-written code and never runs unsandboxed (use_bwrap=False refused)")
        self.bridge = bridge
        self._runtime_src = Path(runtime_src if runtime_src is not None else prime_agent_runtime_src()).resolve()
        self._python_bin = python_bin
        self._exec_timeout_s = exec_timeout_s
        self._use_bwrap = use_bwrap
        self._proc: subprocess.Popen[str] | None = None
        self._rollout_id = "default"
        self._seq = 0
        self._scratch: Path | None = None
        self.protocol_version: int | None = None

    def start(self, rollout_id: str, *, context: Any) -> None:
        if not (self._runtime_src / "rlm" / "repl.py").is_file():
            raise RuntimeUnavailableError(f"prime-agent rlm.repl not found under {self._runtime_src}: set "
                                          "`[toolchain] prime_agent_src` to prime-agent's prime-agent-runtime/src")
        self._rollout_id = rollout_id
        self._scratch = Path(tempfile.mkdtemp(prefix=f"evoh-prime-{rollout_id[:16]}-"))

        child_env_vars = {
            "PYTHONPATH": str(self._runtime_src),
            "PYTHONUNBUFFERED": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        # Never the host's full environment (credentials, tokens, HOME): only what the REPL needs.
        env = {
            "PATH": "/usr/bin:/bin",
            "LANG": "C.UTF-8",
            "HOME": str(self._scratch),
            "TMPDIR": str(self._scratch),
            **child_env_vars,
        }

        cmd = [self._python_bin, "-B", "-u", "-m", "rlm.repl"]
        if self._use_bwrap:
            py_prefixes = {Path(self._python_bin).parent.parent, Path(self._python_bin).resolve().parent.parent}
            prefix = build_bwrap_prefix(
                scratch_dir=self._scratch,
                read_only_binds=[self._runtime_src, *sorted(p for p in py_prefixes if not str(p).startswith(("/usr", "/bin", "/lib")))],
                share_net=False,
                env_vars=child_env_vars,
            )
            cmd = prefix + cmd

        self._proc = subprocess.Popen(
            cmd,
            cwd=str(self._scratch),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        ready = self._read_event(timeout_s=15.0)
        if ready.get("event") != "ready":
            self.stop()
            raise RLMRuntimeError(f"prime-agent REPL expected 'ready' event, got: {ready}")
        self.protocol_version = int(ready.get("protocol", 0))

        bootstrap_code = (
            "import json as _evoh_json\n"
            "from rlm import repl as _evoh_repl\n"
            f"context = _evoh_json.loads({json.dumps(json.dumps(context))})\n"
            "answer = {'content': '', 'ready': False}\n"
            "async def llm_query(prompt, model=None):\n"
            "    del model\n"
            "    rep = await _evoh_repl.host_request({'op': 'llm_query', 'prompt': str(prompt)})\n"
            "    if rep.get('status') != 'ok':\n"
            "        return 'Error: ' + str(rep.get('error', 'host_request failed'))\n"
            "    return str(rep.get('result', {}).get('response', ''))\n"
            "async def llm_query_batched(prompts, model=None):\n"
            "    del model\n"
            "    rep = await _evoh_repl.host_request({'op': 'llm_query_batched', 'prompts': [str(p) for p in prompts]})\n"
            "    if rep.get('status') != 'ok':\n"
            "        return ['Error: ' + str(rep.get('error', 'host_request failed'))] * len(prompts)\n"
            "    return list(rep.get('result', {}).get('responses', []))\n"
            "rlm_query = llm_query\n"
            "rlm_query_batched = llm_query_batched\n"
        )
        boot_res = self.execute(bootstrap_code)
        if not boot_res.ok:
            self.stop()
            raise RLMRuntimeError(f"prime-agent bootstrap failed: {boot_res.stderr or boot_res.error}")

    def execute(self, code: str) -> RLMExecResult:
        if self._proc is None or self._proc.stdin is None:
            raise RLMRuntimeError("PrimeAgentRuntime not started")
        self._seq += 1
        rid = f"cell-{self._seq}"
        t0 = time.perf_counter()
        self._send({"type": "execute", "id": rid, "code": code})

        stdout_parts: list[str] = []
        stderr_parts: list[str] = []
        error_text = ""
        ok = True
        deadline = time.monotonic() + self._exec_timeout_s

        while True:
            remaining = max(0.5, deadline - time.monotonic())
            ev = self._read_event(timeout_s=remaining)
            kind = ev.get("event")
            if kind == "stdout":
                stdout_parts.append(str(ev.get("text", "")))
            elif kind == "stderr":
                stderr_parts.append(str(ev.get("text", "")))
            elif kind == "result":
                text = str(ev.get("text", ""))
                if text:
                    stdout_parts.append(text + "\n")
            elif kind == "error":
                ok = False
                ename = str(ev.get("ename", "Error"))
                evalue = str(ev.get("evalue", ""))
                tb = "\n".join(str(x) for x in ev.get("traceback", ()))
                error_text = f"{ename}: {evalue}"
                stderr_parts.append((tb or error_text) + "\n")
            elif kind == "host_request":
                req_id = str(ev.get("id", ""))
                data = ev.get("data") if isinstance(ev.get("data"), dict) else {}
                reply_data = self._handle_host_request(data)
                self._send({"type": "host_reply", "id": req_id, "data": reply_data})
            elif kind == "done" and ev.get("id") == rid:
                if ev.get("status") != "ok":
                    ok = False
                break

        final_answer: str | None = None
        if ok:
            check_rid = f"ans-{self._seq}"
            self._send(
                {
                    "type": "execute",
                    "id": check_rid,
                    "code": (
                        "import json as _j\n"
                        "_evoh_ans_probe = _j.dumps({'ready': bool(isinstance(answer, dict) and answer.get('ready')), "
                        "'content': str(answer.get('content', '')) if isinstance(answer, dict) else ''})\n"
                        "print(_evoh_ans_probe)"
                    ),
                }
            )
            probe_out: list[str] = []
            while True:
                ev = self._read_event(timeout_s=10.0)
                if ev.get("event") == "stdout":
                    probe_out.append(str(ev.get("text", "")))
                elif ev.get("event") == "done" and ev.get("id") == check_rid:
                    break
            try:
                parsed = json.loads("".join(probe_out).strip().splitlines()[-1])
                if parsed.get("ready"):
                    final_answer = str(parsed.get("content", ""))
            except Exception:
                pass

        return RLMExecResult(
            stdout="".join(stdout_parts),
            stderr="".join(stderr_parts),
            final_answer=final_answer,
            execution_time_s=round(time.perf_counter() - t0, 4),
            locals_keys=tuple(self.list_names()) if ok else (),
            ok=ok,
            error=error_text,
        )

    def list_names(self) -> list[str]:
        if self._proc is None or self._proc.stdin is None:
            return []
        self._seq += 1
        rid = f"names-{self._seq}"
        self._send({"type": "list_names", "id": rid})
        while True:
            ev = self._read_event(timeout_s=5.0)
            if ev.get("event") == "done" and ev.get("id") == rid:
                return [str(n) for n in ev.get("names", ())]

    def _handle_host_request(self, data: Mapping[str, Any]) -> dict[str, Any]:
        op = data.get("op")
        if op == "llm_query":
            res = self.bridge.invoke(str(data.get("prompt", "")), rollout_id=self._rollout_id)
            if "error" in res and res["error"]:
                return {"status": "error", "error": res["error"]}
            return {"status": "ok", "result": res}
        if op == "llm_query_batched":
            prompts = data.get("prompts")
            if not isinstance(prompts, list):
                return {"status": "error", "error": "prompts must be a list"}
            res = self.bridge.invoke_batched(prompts, rollout_id=self._rollout_id)
            return {"status": "ok", "result": res}
        return {"status": "error", "error": f"unsupported host_request op: {op!r}"}

    def _send(self, payload: Mapping[str, Any]) -> None:
        assert self._proc is not None and self._proc.stdin is not None
        self._proc.stdin.write(json.dumps(payload) + "\n")
        self._proc.stdin.flush()

    def _read_event(self, *, timeout_s: float) -> dict[str, Any]:
        assert self._proc is not None and self._proc.stdout is not None
        q: queue.Queue[str | Exception] = queue.Queue()

        def _reader() -> None:
            try:
                assert self._proc is not None and self._proc.stdout is not None
                q.put(self._proc.stdout.readline())
            except Exception as exc:
                q.put(exc)

        t = threading.Thread(target=_reader, daemon=True)
        t.start()
        try:
            line = q.get(timeout=timeout_s)
        except queue.Empty as exc:
            self.stop()
            raise RLMRuntimeError(f"prime-agent REPL timed out after {timeout_s}s") from exc
        if isinstance(line, Exception):
            raise RLMRuntimeError(f"prime-agent read error: {line}") from line
        if not line:
            stderr = self._proc.stderr.read() if self._proc.stderr else ""
            raise RLMRuntimeError(f"prime-agent REPL closed stdout; stderr={stderr[:500]}")
        return json.loads(line)

    def stop(self) -> None:
        if self._proc is not None:
            try:
                if self._proc.poll() is None and self._proc.stdin is not None:
                    self._send({"type": "shutdown", "id": "_shutdown"})
                    self._proc.wait(timeout=3.0)
            except Exception:
                try:
                    self._proc.kill()
                    self._proc.wait(timeout=2.0)
                except Exception:
                    pass
            finally:
                self._proc = None
        if self._scratch is not None:
            shutil.rmtree(self._scratch, ignore_errors=True)
            self._scratch = None

    def __enter__(self) -> "PrimeAgentRuntime":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.stop()


def create_rlm_runtime(
    backend: str,
    bridge: GatewaySubCallBridge,
    *,
    exec_timeout_s: float = 180.0,
    use_bwrap: bool = True,
) -> RLMRuntime:
    """Factory creating one of the two pinned real RLM runtimes (`harness-cg` | `prime-agent`).

    Tier A8: Bubblewrap sandboxing (`use_bwrap=True`, `--unshare-net`, `--clearenv`, scoped broker)
    is enabled by default.
    """
    key = backend.strip().lower()
    if key in ("harness-cg", "harness_cg", "hcg"):
        return HarnessCGRuntime(bridge, exec_timeout_s=exec_timeout_s, use_bwrap=use_bwrap)
    if key in ("prime-agent", "prime_agent", "prime"):
        return PrimeAgentRuntime(bridge, exec_timeout_s=exec_timeout_s, use_bwrap=use_bwrap)
    raise ValueError(f"unknown RLM runtime backend {backend!r}; expected harness-cg | prime-agent")

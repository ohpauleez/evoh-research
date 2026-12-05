"""Stage 3a RLM runtimes and reservation-enforcing Gateway HTTP shim (§9.3, P4).

Standardizes on the two real pinned local runtimes behind a common `RLMRuntime` protocol:
1. `HarnessCGRuntime`: wraps pinned `references/projects/harness-cg/src/rlm_train/worker.py`
   (stdlib-only JSONL stdio worker) behind `GatewaySubCallHttpShim` with optional Bubblewrap
   sandboxing (`use_bwrap=True`). Fixes harness-cg's check-then-dispatch budget race by
   enforcing atomic reservations in `GatewaySubCallBridge`.
2. `PrimeAgentRuntime`: wraps pinned `references/projects/prime-agent/prime-agent-runtime/src`
   (`python -m rlm.repl`, protocol v3) and bridges `llm_query` / `llm_query_batched` over
   stdio `host_request` / `host_reply` directly into `GatewaySubCallBridge` (zero network socket
   required inside the REPL, enabling `--unshare-net` + `--clearenv` Bubblewrap isolation).

Phase 3 hardening:
- Sets `PYTHONDONTWRITEBYTECODE=1` on child runtimes so pinned reference repos stay clean.
- Supports per-analysis scoped sub-call caps via `bridge.scoped(max_sub_calls=...)`.
- Realistic default execution timeout (`180s`) so live provider latencies don't prematurely kill serial sub-calls.
"""
from __future__ import annotations

from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import queue
import shutil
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
HARNESS_CG_WORKER_PATH = REPO_ROOT / "references" / "projects" / "harness-cg" / "src" / "rlm_train" / "worker.py"
PRIME_AGENT_RUNTIME_SRC = (
    REPO_ROOT / "references" / "projects" / "prime-agent" / "prime-agent-runtime" / "src"
)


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

        self._lock = threading.Lock()
        self._dispatched_count = 0
        self._records: list[SubCallRecord] = []

    def scoped(self, *, max_sub_calls: int | None = None, task_id: str | None = None) -> "GatewaySubCallBridge":
        """Create a fresh per-analysis bridge with its own sub-call cap sharing the same ledger & gateway."""
        return GatewaySubCallBridge(
            ledger=self.ledger,
            model=self.model,
            role=self.role,
            task_id=task_id or self.task_id,
            max_sub_calls=self.max_sub_calls if max_sub_calls is None else max_sub_calls,
            max_output_tokens_per_call=self.max_output_tokens_per_call,
            per_call_timeout_s=self.per_call_timeout_s,
            gateway_client=self._gateway,
            custom_handler=self._handler,
            system_prompt=self._system_prompt,
            replayed=self.replayed,
        )

    @property
    def call_count(self) -> int:
        with self._lock:
            return self._dispatched_count

    def records(self) -> tuple[SubCallRecord, ...]:
        with self._lock:
            return tuple(self._records)

    def invoke(self, prompt: str, *, rollout_id: str = "default") -> dict[str, Any]:
        """Dispatch one sub-call with atomic sub-call cap & `BudgetLedger` reservation."""
        with self._lock:
            if self._dispatched_count >= self.max_sub_calls:
                return {
                    "error": f"sub-call budget exhausted ({self._dispatched_count}/{self.max_sub_calls})",
                    "budget_exceeded": True,
                }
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
                    task_id=self.task_id,
                    purpose=f"{self.role}:{rollout_id}:{call_idx}",
                    max_output_tokens=self.max_output_tokens_per_call,
                    replayed=self.replayed,
                    timeout_s=self.per_call_timeout_s,
                )
                elapsed = round(time.monotonic() - t0, 4)
                rec = SubCallRecord(
                    call_index=call_idx,
                    rollout_id=rollout_id,
                    role=self.role,
                    model=self.model.canonical,
                    prompt_chars=len(prompt),
                    response_chars=len(res.text),
                    ok=True,
                    latency_s=elapsed,
                    replayed=res.replayed,
                )
                with self._lock:
                    self._records.append(rec)
                return {"response": res.text}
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
            text = self._handler(prompt, self.role, self.model)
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


def build_bwrap_prefix(
    *,
    scratch_dir: Path,
    read_only_binds: Sequence[Path],
    share_net: bool = False,
    env_vars: Mapping[str, str] | None = None,
) -> list[str]:
    """Build a hardened Bubblewrap isolation prefix with `--clearenv` and optional `--unshare-net`."""
    bwrap = shutil.which("bwrap")
    if not bwrap:
        raise RLMRuntimeError("bwrap requested but not installed on PATH")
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
    for ro in read_only_binds:
        resolved = str(Path(ro).resolve())
        cmd.extend(["--ro-bind", resolved, resolved])
    scratch_resolved = str(Path(scratch_dir).resolve())
    cmd.extend(["--bind", scratch_resolved, scratch_resolved, "--chdir", scratch_resolved])
    merged_env = {
        "PATH": "/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUNBUFFERED": "1",
        "HOME": scratch_resolved,
    }
    if env_vars:
        merged_env.update(env_vars)
    for k, v in sorted(merged_env.items()):
        cmd.extend(["--setenv", k, v])
    return cmd


class HarnessCGRuntime:
    """Adapter wrapping `references/projects/harness-cg/src/rlm_train/worker.py` (§9.3)."""

    name = "harness-cg"

    def __init__(
        self,
        bridge: GatewaySubCallBridge,
        *,
        worker_path: Path = HARNESS_CG_WORKER_PATH,
        python_bin: str = sys.executable,
        exec_timeout_s: float = 180.0,
        mem_cap_gb: float = 4.0,
        use_bwrap: bool = False,
    ) -> None:
        self.bridge = bridge
        self._worker_path = Path(worker_path).resolve()
        self._python_bin = python_bin
        self._exec_timeout_s = exec_timeout_s
        self._mem_cap_gb = mem_cap_gb
        self._use_bwrap = use_bwrap
        self._shim: GatewaySubCallHttpShim | None = None
        self._proc: subprocess.Popen[str] | None = None
        self._seq = 0
        self._scratch: Path | None = None

    def start(self, rollout_id: str, *, context: Any) -> None:
        if not self._worker_path.is_file():
            raise RuntimeUnavailableError(f"harness-cg worker.py not found at {self._worker_path}")
        self._shim = GatewaySubCallHttpShim(self.bridge)
        proxy_url = self._shim.start()
        self._scratch = Path(tempfile.mkdtemp(prefix=f"evoh-hcg-{rollout_id[:16]}-"))

        child_env_vars = {
            "RLM_TRAIN_PROXY_URL": proxy_url,
            "RLM_TRAIN_ROLLOUT_ID": rollout_id,
            "RLM_TRAIN_DEPTH": "1",
            "RLM_TRAIN_EXEC_TIMEOUT_S": str(self._exec_timeout_s),
            "RLM_TRAIN_REPL_MAX_MEM_GB": str(self._mem_cap_gb),
            "RLM_TRAIN_REPL_SCRATCH": str(self._scratch),
            "PYTHONUNBUFFERED": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        env = os.environ.copy()
        env.update(child_env_vars)

        cmd = [
            self._python_bin,
            "-B",
            "-u",
            str(self._worker_path),
            "--proxy-url",
            proxy_url,
            "--rollout-id",
            rollout_id,
            "--depth",
            "1",
        ]
        if self._use_bwrap:
            prefix = build_bwrap_prefix(
                scratch_dir=self._scratch,
                read_only_binds=[self._worker_path.parent, Path(self._python_bin).parent.parent],
                share_net=True,
                env_vars=child_env_vars,
            )
            cmd = prefix + cmd

        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        init = self._read_json_line(timeout_s=15.0)
        if not init.get("ok"):
            self.stop()
            raise RLMRuntimeError(f"harness-cg worker init failed: {init}")

        resp = self._request({"type": "load_context", "payload": context, "index": 0})
        if not resp.get("ok"):
            self.stop()
            raise RLMRuntimeError(f"harness-cg load_context failed: {resp}")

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
        runtime_src: Path = PRIME_AGENT_RUNTIME_SRC,
        python_bin: str = sys.executable,
        exec_timeout_s: float = 180.0,
        use_bwrap: bool = False,
    ) -> None:
        self.bridge = bridge
        self._runtime_src = Path(runtime_src).resolve()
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
            raise RuntimeUnavailableError(f"prime-agent rlm.repl not found under {self._runtime_src}")
        self._rollout_id = rollout_id
        self._scratch = Path(tempfile.mkdtemp(prefix=f"evoh-prime-{rollout_id[:16]}-"))

        existing_pp = os.environ.get("PYTHONPATH", "")
        new_pp = f"{self._runtime_src}:{existing_pp}" if existing_pp else str(self._runtime_src)
        child_env_vars = {
            "PYTHONPATH": new_pp,
            "PYTHONUNBUFFERED": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        env = os.environ.copy()
        env.update(child_env_vars)

        cmd = [self._python_bin, "-B", "-u", "-m", "rlm.repl"]
        if self._use_bwrap:
            prefix = build_bwrap_prefix(
                scratch_dir=self._scratch,
                read_only_binds=[self._runtime_src, Path(self._python_bin).parent.parent],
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
    use_bwrap: bool = False,
) -> RLMRuntime:
    """Factory creating one of the two pinned real RLM runtimes (`harness-cg` | `prime-agent`)."""
    key = backend.strip().lower()
    if key in ("harness-cg", "harness_cg", "hcg"):
        return HarnessCGRuntime(bridge, exec_timeout_s=exec_timeout_s, use_bwrap=use_bwrap)
    if key in ("prime-agent", "prime_agent", "prime"):
        return PrimeAgentRuntime(bridge, exec_timeout_s=exec_timeout_s, use_bwrap=use_bwrap)
    raise ValueError(f"unknown RLM runtime backend {backend!r}; expected harness-cg | prime-agent")

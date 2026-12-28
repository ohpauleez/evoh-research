"""Documented headless-cli fallback runner (runs `opencode run --standalone --auto --archived --format json`
WITHOUT loading the OpenCode V2 plugin, injecting pre-turn memory directly into the user prompt).

Note: Transport is explicitly tagged `transport='headless_cli_fallback'` and MUST NEVER be silently
pooled with `transport='opencode_v2_plugin'` without demonstrated live parity. Qualified via unit/mock
tests in Item 2b.
"""
from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any, Callable

from memory_service.client import SidecarClient
from memory_service.schemas import QueryRequest


def parse_opencode_json_stream(stdout_text: str) -> dict[str, Any]:
    """Parse newline-delimited JSON events emitted by `opencode v2.4.5 run --format json`.
    Handles both live OpenCode CLI `ev['part']` envelopes (`step_finish`, `tool_use`, `text`)
    and server/plugin `ev['data']` envelopes (`session.step.ended`, `session.tool.called`)."""
    events: list[dict[str, Any]] = []
    input_tokens = 0
    output_tokens = 0
    reasoning_tokens = 0
    cache_read_tokens = 0
    cache_write_tokens = 0
    native_cost_usd = 0.0
    steps = 0
    tool_calls: list[str] = []
    final_text_parts: list[str] = []

    for line in stdout_text.splitlines():
        s = line.strip()
        if not s or not s.startswith("{"):
            continue
        try:
            ev = json.loads(s)
        except json.JSONDecodeError:
            continue
        events.append(ev)
        ev_type = str(ev.get("type", ""))
        if isinstance(ev.get("part"), dict):
            data = ev["part"]
        elif isinstance(ev.get("data"), dict):
            data = ev["data"]
        else:
            data = ev

        if ev_type in ("session.step.ended", "step_finish", "message.part.updated") or "tokens" in data:
            tok = data.get("tokens")
            if isinstance(tok, dict):
                input_tokens += int(tok.get("input", 0) or 0)
                output_tokens += int(tok.get("output", 0) or 0)
                reasoning_tokens += int(tok.get("reasoning", 0) or 0)
                cache = tok.get("cache")
                if isinstance(cache, dict):
                    cache_read_tokens += int(cache.get("read", 0) or 0)
                    cache_write_tokens += int(cache.get("write", 0) or 0)
            cval = data.get("cost")
            if isinstance(cval, (int, float)) and cval > 0:
                native_cost_usd += float(cval)
            if ev_type in ("session.step.ended", "step_finish"):
                steps += 1
        if ev_type in ("session.tool.called", "tool_use"):
            tname = data.get("tool") or data.get("name")
            if isinstance(tname, str):
                tool_calls.append(tname)
        if ev_type in ("text", "assistant.text") and isinstance(data.get("text"), str):
            final_text_parts.append(data["text"])

    return {
        "event_count": len(events),
        "steps": steps,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "reasoning_tokens": reasoning_tokens,
        "cache_read_tokens": cache_read_tokens,
        "cache_write_tokens": cache_write_tokens,
        "native_cost_usd": round(native_cost_usd, 8),
        "tool_calls": tool_calls,
        "final_text": "\n".join(final_text_parts)[-1000:],
    }


def run_headless_cli_fallback(
    *,
    model_ref: str,
    workspace_dir: Path,
    opencode_config_dir: Path,
    task_prompt: str,
    task_id: str,
    family: str,
    split: str,
    sidecar_client: SidecarClient | None = None,
    arm_name: str = "no_memory",
    mode: str = "eval_frozen",
    max_inject_tokens: int = 384,
    timeout_s: float = 120.0,
    runner_fn: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> dict[str, Any]:
    """Run an episode via `opencode run --standalone` without plugin, injecting memory pre-turn."""
    mem_block = ""
    provenance_ids: list[str] = []
    if sidecar_client is not None:
        qr = sidecar_client.query(
            QueryRequest(
                query_text=task_prompt[:1500],
                task_id=task_id,
                family=family,
                split=split,  # type: ignore[arg-type]
                max_tokens=max_inject_tokens,
            ),
            use_query_token=True,
        )
        if not qr.abstained and qr.text_payload.strip():
            mem_block = f"<memory_context arm=\"{arm_name}\" mode=\"{mode}\">\n{qr.text_payload}\n</memory_context>\n\n"
            provenance_ids = list(qr.provenance_ids)

    full_prompt = f"{mem_block}{task_prompt}"
    env = os.environ.copy()
    env["OPENCODE_CONFIG_DIR"] = os.path.abspath(str(opencode_config_dir))
    cmd = [
        "opencode",
        "run",
        "--standalone",
        "--auto",
        "--archived",
        "--format",
        "json",
        "-m",
        model_ref,
        full_prompt,
    ]

    t0 = time.perf_counter()
    exec_fn = runner_fn or subprocess.run
    try:
        proc = exec_fn(
            cmd,
            cwd=str(workspace_dir),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout_s,
        )
        timed_out = False
        rc = int(proc.returncode)
        stdout = proc.stdout or ""
        stderr = proc.stderr or ""
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        rc = 124
        stdout = (exc.stdout or "") if isinstance(exc.stdout, str) else ""
        stderr = f"Timed out after {timeout_s}s"

    parsed = parse_opencode_json_stream(stdout)
    return {
        "transport": "headless_cli_fallback",
        "model_ref": model_ref,
        "returncode": rc,
        "timed_out": timed_out,
        "wall_s": round(time.perf_counter() - t0, 3),
        "provenance_ids": provenance_ids,
        "raw_stdout": stdout,
        "raw_stderr": stderr[-2000:],
        **parsed,
    }

#!/usr/bin/env python3
"""Persistent warm local Qwen/Qwen3-4B (BF16, enable_thinking=False) coding-agent worker subprocess.

Speaks newline-delimited JSON over stdin/stdout:
  - Request: {"cmd": "solve", "workspace_dir": "...", "task_prompt": "...", "memory_context": "...",
              "sidecar_url": "...|null", "query_token": "...|null", "task_id": "...", "family": "...",
              "split": "DEV", "max_turns": 8, "temperature": 0.0, "seed": 42}
  - Request: {"cmd": "ping"} -> {"ok": true, "pid": ...}
  - Request: {"cmd": "exit"} -> cleanly releases VRAM and exits.

Tool protocol:
  <tool_call>{"name": "list_files"|"read_file"|"write_file"|"run_pytest"|"memory_query", "arguments": {...}}</tool_call>
  Final response without <tool_call> ends the episode cleanly.
"""
from __future__ import annotations

import gc
import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[4]
ITEM2B_SRC = REPO_ROOT / "work" / "h1-h2-protocol-and-tier1-suite" / "src"
FEAS_TOOLING = REPO_ROOT / "tooling" / "h1-h2-feasibility"
if str(ITEM2B_SRC) not in sys.path:
    sys.path.insert(0, str(ITEM2B_SRC))

os.environ.setdefault("HF_HOME", str(FEAS_TOOLING / "hf_cache"))
os.environ.setdefault("TMPDIR", str(FEAS_TOOLING / "tmp"))
os.environ.setdefault("HF_HUB_OFFLINE", "1")

import torch
from transformers import AutoModelForCausalLM, AutoTokenizer

from harness.sandbox import run_in_bwrap

TOOL_CALL_RE = re.compile(r"<tool_call>\s*(\{.*?\})\s*</tool_call>", re.DOTALL)

SYSTEM_PROMPT = (
    "You are a concise Python software engineering agent working inside /workspace. "
    "Use ONLY one tool call per turn formatted strictly as:\n"
    "<tool_call>{\"name\": \"...\", \"arguments\": {...}}</tool_call>\n"
    "Available tools:\n"
    "- list_files: {}\n"
    "- read_file: {\"path\": \"relative/path.py\"}\n"
    "- write_file: {\"path\": \"relative/path.py\", \"content\": \"full file text\"}\n"
    "- run_pytest: {\"args\": \"-q\"}\n"
    "- memory_query: {\"query\": \"...\", \"stage\": \"default\"|\"retrieve\"|\"verify\"|\"apply\"} (only when enabled)\n"
    "When all tests pass, stop calling tools and write DONE."
)


def _safe_rel_path(workspace: Path, rel: str) -> Path | None:
    clean = rel.lstrip("/")
    if clean.startswith("workspace/"):
        clean = clean[len("workspace/") :]
    target = (workspace / clean).resolve()
    ws_res = workspace.resolve()
    try:
        target.relative_to(ws_res)
    except ValueError:
        return None
    if any(p.startswith(".opencode") or p == ".sandbox_bin" for p in target.relative_to(ws_res).parts):
        return None
    return target


def _http_memory_query(
    sidecar_url: str,
    query_token: str,
    query_text: str,
    task_id: str,
    family: str,
    split: str,
    stage: str,
    era: str = "v1",
    max_tokens: int = 384,
) -> dict[str, Any]:
    body = json.dumps(
        {
            "query_text": query_text[:1500],
            "task_id": task_id,
            "family": family,
            "split": split,
            "max_tokens": max_tokens,
            "stage": stage if stage in ("default", "retrieve", "verify", "apply") else "default",
            "metadata": {"era": era},
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        f"{sidecar_url.rstrip('/')}/query",
        data=body,
        method="POST",
        headers={"Authorization": f"Bearer {query_token}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=30.0) as resp:
        return json.loads(resp.read().decode("utf-8"))


def solve_episode(model: Any, tok: Any, req: dict[str, Any]) -> dict[str, Any]:
    workspace = Path(req["workspace_dir"])
    max_turns = int(req.get("max_turns", 8))
    max_new = int(req.get("max_new_tokens", 1024))
    temperature = float(req.get("temperature", 0.0))
    seed = int(req.get("seed", 42))
    sidecar_url = req.get("sidecar_url")
    query_token = req.get("query_token")
    task_id = str(req.get("task_id", "unknown"))
    family = str(req.get("family", "general"))
    era = str(req.get("era", "v1"))
    split = str(req.get("split", "DEV"))
    mem_ctx = str(req.get("memory_context", "")).strip()

    torch.manual_seed(seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(seed)
        torch.cuda.reset_peak_memory_stats()

    sys_msg = SYSTEM_PROMPT
    if mem_ctx:
        sys_msg += f"\n\n<memory_context>\n{mem_ctx}\n</memory_context>"
    messages: list[dict[str, str]] = [
        {"role": "system", "content": sys_msg},
        {"role": "user", "content": str(req["task_prompt"])},
    ]

    t0 = time.perf_counter()
    gpu_s = 0.0
    in_toks = 0
    out_toks = 0
    tool_events: list[dict[str, Any]] = []
    retrieval_decisions: list[dict[str, Any]] = []
    retrieved_prov_ids: list[str] = []
    initial_pytest_out = ""
    final_pytest_out = ""
    mem_queries_used = 0

    for turn in range(1, max_turns + 1):
        prompt = tok.apply_chat_template(
            messages, tokenize=False, add_generation_prompt=True, enable_thinking=False
        )
        enc = tok(prompt, return_tensors="pt", truncation=True, max_length=6144, add_special_tokens=False).to("cuda:0")
        in_toks += int(enc["input_ids"].shape[1])

        t_g0 = time.perf_counter()
        gen_kwargs: dict[str, Any] = {
            "input_ids": enc["input_ids"],
            "attention_mask": enc["attention_mask"],
            "max_new_tokens": max_new,
            "pad_token_id": tok.pad_token_id,
            "eos_token_id": tok.eos_token_id,
        }
        if temperature > 0.0:
            gen_kwargs.update({"do_sample": True, "temperature": temperature, "top_p": 0.95})
        else:
            gen_kwargs["do_sample"] = False

        with torch.no_grad():
            out_ids = model.generate(**gen_kwargs)
        torch.cuda.synchronize()
        gpu_s += time.perf_counter() - t_g0

        gen_tok = out_ids[0, enc["input_ids"].shape[1] :]
        out_toks += int(gen_tok.shape[0])
        reply = tok.decode(gen_tok, skip_special_tokens=True).strip()
        messages.append({"role": "assistant", "content": reply})

        match = TOOL_CALL_RE.search(reply)
        if not match:
            break

        try:
            call_obj = json.loads(match.group(1))
            tname = str(call_obj.get("name", ""))
            targs = call_obj.get("arguments") or {}
            if not isinstance(targs, dict):
                raise ValueError("arguments must be a JSON object")
        except Exception as exc:
            obs = f"ERROR: Malformed <tool_call> JSON ({exc}). Emit valid JSON with name and arguments."
            tool_events.append({"turn": turn, "tool": "malformed", "ok": False})
            messages.append({"role": "user", "content": f"<tool_result>{obs}</tool_result>"})
            continue

        if tname == "list_files":
            files = sorted(
                str(p.relative_to(workspace))
                for p in workspace.rglob("*")
                if p.is_file() and ".sandbox_bin" not in p.parts and "__pycache__" not in p.parts
            )
            obs = "\n".join(files[:80])
            tool_events.append({"turn": turn, "tool": tname, "ok": True})
        elif tname == "read_file":
            tp = _safe_rel_path(workspace, str(targs.get("path", "")))
            if tp is None or not tp.exists():
                obs = f"ERROR: File not found or outside /workspace: {targs.get('path')}"
                tool_events.append({"turn": turn, "tool": tname, "ok": False})
            else:
                obs = tp.read_text(encoding="utf-8", errors="ignore")[:8000]
                tool_events.append({"turn": turn, "tool": tname, "path": str(targs.get("path")), "ok": True})
        elif tname == "write_file":
            tp = _safe_rel_path(workspace, str(targs.get("path", "")))
            if tp is None:
                obs = f"ERROR: Refusing write outside /workspace: {targs.get('path')}"
                tool_events.append({"turn": turn, "tool": tname, "ok": False})
            else:
                tp.parent.mkdir(parents=True, exist_ok=True)
                tp.write_text(str(targs.get("content", "")), encoding="utf-8")
                obs = f"WROTE {targs.get('path')} ({tp.stat().st_size} bytes)"
                tool_events.append({"turn": turn, "tool": tname, "path": str(targs.get("path")), "ok": True})
        elif tname == "run_pytest":
            extra_args = str(targs.get("args", "-q"))
            res = run_in_bwrap(f"pytest {extra_args}", workspace, timeout_s=30.0)
            combined = (res["stdout"] + "\n" + res["stderr"]).strip()[-3000:]
            if not initial_pytest_out:
                initial_pytest_out = combined
            final_pytest_out = combined
            obs = f"exit={res['returncode']}\n{combined}"
            tool_events.append({"turn": turn, "tool": tname, "returncode": res["returncode"], "ok": res["returncode"] == 0})
        elif tname == "memory_query":
            if not sidecar_url or not query_token:
                obs = "ERROR: memory_query is unavailable in pre-turn-only mode."
                tool_events.append({"turn": turn, "tool": tname, "ok": False})
            elif mem_queries_used >= 6:
                obs = "ERROR: memory_query call budget exhausted."
                tool_events.append({"turn": turn, "tool": tname, "ok": False})
            else:
                mem_queries_used += 1
                try:
                    qr = _http_memory_query(
                        sidecar_url,
                        query_token,
                        str(targs.get("query", "")),
                        task_id,
                        family,
                        split,
                        str(targs.get("stage", "default")),
                        era=era,
                    )
                    retrieved_prov_ids.extend(qr.get("provenance_ids") or [])
                    decs = (qr.get("backend_meta") or {}).get("retrieval_decisions") or []
                    retrieval_decisions.extend(decs)
                    obs = json.dumps(
                        {
                            "abstained": qr.get("abstained", True),
                            "text_payload": qr.get("text_payload", ""),
                            "provenance_ids": qr.get("provenance_ids", []),
                        }
                    )
                    tool_events.append({"turn": turn, "tool": tname, "ok": True, "abstained": qr.get("abstained")})
                except Exception as exc:
                    obs = f"ERROR: memory_query failed: {exc}"
                    tool_events.append({"turn": turn, "tool": tname, "ok": False})
        else:
            obs = f"ERROR: Unknown tool {tname!r}"
            tool_events.append({"turn": turn, "tool": tname, "ok": False})

        messages.append({"role": "user", "content": f"<tool_result>\n{obs}\n</tool_result>"})

    peak_vram = round(torch.cuda.max_memory_allocated() / (1024**3), 4) if torch.cuda.is_available() else 0.0
    return {
        "ok": True,
        "turns": sum(1 for m in messages if m["role"] == "assistant"),
        "wall_s": round(time.perf_counter() - t0, 3),
        "local_gpu_s": round(gpu_s, 3),
        "input_tokens": in_toks,
        "output_tokens": out_toks,
        "peak_vram_gib": peak_vram,
        "tool_events": tool_events,
        "retrieved_provenance_ids": list(dict.fromkeys(retrieved_prov_ids)),
        "retrieval_decisions": retrieval_decisions,
        "initial_visible_pytest": initial_pytest_out,
        "final_visible_pytest": final_pytest_out,
        "final_reply": messages[-1]["content"][:600] if messages else "",
    }


def main() -> None:
    model_id = os.environ.get("EVOH_LOCAL_EXEC_MODEL", "Qwen/Qwen3-4B")
    tok = AutoTokenizer.from_pretrained(model_id, local_files_only=True)
    if tok.pad_token_id is None:
        tok.pad_token = tok.eos_token
    model = AutoModelForCausalLM.from_pretrained(
        model_id, dtype=torch.bfloat16, local_files_only=True
    ).to("cuda:0")
    model.eval()
    sys.stdout.write(json.dumps({"ready": True, "pid": os.getpid(), "model_id": model_id}) + "\n")
    sys.stdout.flush()

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            cmd = req.get("cmd")
            if cmd == "ping":
                resp: dict[str, Any] = {"ok": True, "pid": os.getpid()}
            elif cmd == "exit":
                sys.stdout.write(json.dumps({"ok": True, "exiting": True}) + "\n")
                sys.stdout.flush()
                break
            elif cmd == "solve":
                resp = solve_episode(model, tok, req)
            else:
                resp = {"ok": False, "error": f"Unknown command {cmd!r}"}
        except Exception as exc:
            resp = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()

    del model, tok
    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()


if __name__ == "__main__":
    main()

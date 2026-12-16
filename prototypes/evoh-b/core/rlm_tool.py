"""`rlm_query(question, sources)`: an executor tool that answers a question over large named sources (design §10.5).

The executor names sources (file globs, saved shell output, surefire reports, JFR recordings, diffs);
they are loaded into a sandboxed REPL as variables, and a root model writes code that slices them
and sends bounded slices to a cheaper sub-model (`llm_query`). The executor receives a bounded answer
with `path:line` pointers instead of the raw logs, keeping its own context small.

Every model call goes back through the plugin (OpenCode role sessions) and is costed; the loop stops
when the per-session dollar budget runs out, or (`budget_exhausted`) when the sidecar refuses a call
before dispatch because the run's sub-call envelope is used up. The sub-call ledger reserves the
provider output limit of each sub-call and settles the usage the reply reports. Sources are confined to the session root and OpenCode's
saved tool output; symlinked paths are refused and the shared path denylist (`redaction.sensitive_path_reason`) runs on the named
and the resolved path, so the tool never widens the executor's reach. OpenCode's saved tool output is shared by all of the user's
sessions and repositories; it is read only when named exactly, and callers may restrict it to the current session's files.
A model call is admitted only while the remaining budget covers the unknown-cost allowance it may be charged.

Safety (evoh-b A8/A11/B-8): the REPL runs only inside Bubblewrap (no network, clean environment,
CPU and process limits); without `bwrap` the call fails closed with status `sandbox_unavailable`
and makes no model call. A root reply is executed only when it contains a fenced ```repl```
(or ```python```) block; otherwise the root is told so and nothing runs. Every root turn is logged
in `turns_log` (bounded reply and output text, whether code ran), which the sidecar persists.
"""
from __future__ import annotations

from collections import Counter
import glob as pyglob
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
import threading
from typing import Any, Callable, Collection, Mapping, Sequence

from .config import ModelRef
from .ledger import UNKNOWN_COST_ALLOWANCE_USD, ObservableUnits, ReportedUsageLedger, SubcallRefusedError
from .rlm_runtime import GatewaySubCallBridge, HarnessCGRuntime, RLMRuntimeError, bwrap_available

MAX_FILES = 40
MAX_FILE_CHARS = 400_000
MAX_TOTAL_CHARS = 2_000_000
MAX_ROOT_TURNS = 6
MAX_SUB_CALLS = 16
MAX_ANSWER_CHARS = 4_000
MAX_TURN_LOG_CHARS = 4_000
# A dispatched call whose cost is unknown (or that fails) is charged the shared allowance, so
# admission reserves that much: providers that report no cost can never overshoot a cap.
MIN_CALL_RESERVE_USD = UNKNOWN_COST_ALLOWANCE_USD

PluginCall = Callable[[str, Mapping[str, Any], float], Mapping[str, Any]]

ROOT_CONTRACT = """You answer one question about large files by writing Python in a REPL.

`context["question"]` is the question. `context["files"]` maps each source path to its text;
`context["index"]` lists {path, chars, lines}. `json`, `re` and `collections` are importable.
The REPL is sandboxed: `globals()`, `locals()`, `eval`, `exec`, `compile` and `input` are `None`.
Variables persist across turns. Printed output (truncated) is shown to you after each turn.

`llm_query(prompt) -> str` sends ONE bounded slice (keep it under ~20k characters) to a sub-model and
returns its text, or a string starting with "Error:". Prefer code (regex, counting, filtering) for
anything mechanical and use llm_query for reading comprehension over a slice.

Each turn, reply with exactly one ```repl``` block. When done, set:

    answer["content"] = json.dumps({"answer": str, "pointers": ["<path>:<line>", ...], "confidence": "high|medium|low"})
    answer["ready"] = True

Pointers must name a path from context["index"] and a 1-based line number in it. Keep the answer under 3000
characters and say what you could not determine."""


# --------------------------------------------------------------------------------------------------
# Sources
# --------------------------------------------------------------------------------------------------


def _opencode_output_roots() -> list[Path]:
    base = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share")) / "opencode"
    return [base / "tool-output", base / "shell"]


def _denied(path: Path) -> bool:
    from .redaction import sensitive_path_reason

    return any(p.casefold() == ".git" for p in path.parts) or sensitive_path_reason(str(path)) is not None


def _symlinked(path: Path, root: Path) -> bool:
    """`path`, or an ancestor between it and `root`, is a symlink (lexical walk, nothing resolved)."""
    try:
        rel = path.relative_to(root)
    except ValueError:
        return True
    current = root
    for part in rel.parts:
        current = current / part
        if current.is_symlink():
            return True
    return False


def _refusal(path: Path, roots: Sequence[Path]) -> str | None:
    """Why a matched source may not be read: symlinks, the denylist on the lexical and the resolved
    path (relative to its root), or a location outside every allowed root."""
    lexical_root = next((r for r in roots if path.is_relative_to(r)), None)
    if lexical_root is None:
        return "outside the session root and saved tool output"
    if _symlinked(path, lexical_root):
        return "symlink refused"
    resolved = path.resolve()
    resolved_root = next((r.resolve() for r in roots if resolved.is_relative_to(r.resolve())), None)
    if resolved_root is None:
        return "outside the session root and saved tool output"
    if _denied(path.relative_to(lexical_root)) or _denied(resolved.relative_to(resolved_root)):
        return "sensitive path refused"
    return None


def _jfr_text(path: Path) -> str:
    """`jfr summary` plus a hot-method histogram from execution samples (JFR is binary)."""
    import tempfile

    from .kernel_sandbox import KernelSandboxUnavailable, run_untrusted, tool_env

    jfr = shutil.which("jfr") or str(Path(os.environ.get("JAVA_HOME", "/usr/lib/jvm/java-21-openjdk-amd64")) / "bin" / "jfr")
    java_home = Path(jfr).resolve().parent.parent
    out = [f"# JFR recording {path.name}"]
    try:
        # The recording may be executor-written: the JDK parser runs in the kernel sandbox on a private copy.
        with tempfile.TemporaryDirectory(prefix="evoh-jfr-") as tmp:
            copy = Path(tmp) / "rec.jfr"
            shutil.copyfile(path, copy, follow_symlinks=False)

            def jfr_run(*args: str, timeout: float) -> str:
                res = run_untrusted([jfr, *args, str(copy)], cwd=Path(tmp), writable=[], readonly=[Path(tmp), java_home],
                                    env=tool_env(java_home / "bin", JAVA_HOME=str(java_home)), timeout_s=timeout, merge_stderr=False)
                return res.output

            summary = jfr_run("summary", timeout=60)
            samples = jfr_run("print", "--events", "jdk.ExecutionSample", "--stack-depth", "3", timeout=120)
        out.append(summary[:20_000])
        tops: Counter[str] = Counter()
        for block in samples.split("jdk.ExecutionSample")[1:]:
            m = re.search(r"stackTrace = \[\s*\n\s*(\S[^\n]*?)\s+line:", block)
            if m:
                tops[m.group(1)] += 1
        out.append("# Hot methods (top frame of execution samples)")
        out.extend(f"{n:6d}  {frame}" for frame, n in tops.most_common(40))
    except (OSError, subprocess.SubprocessError, KernelSandboxUnavailable) as exc:
        out.append(f"(jfr unavailable: {type(exc).__name__})")
    return "\n".join(out)


def load_sources(sources: Sequence[str], root: Path, *, saved_outputs: Collection[str] | None = None) -> tuple[dict[str, str], list[str]]:
    """Resolve, confine and load named sources. Returns ({display path: text}, omissions).

    Sources must lie inside the session root or OpenCode's saved tool output. A symlinked path (or
    ancestor) is refused, and the denylist runs on both the named and the resolved path. Saved tool
    output is shared by every OpenCode session and repository of the user: it is read only when named
    exactly (no glob), and, when `saved_outputs` is given, only for those (current-session) files.
    """
    root = Path(root).resolve()
    output_roots = list(dict.fromkeys(p for r in _opencode_output_roots() for p in (r, r.resolve())))
    allowed = [root, *output_roots]
    allowed_saved = {str(Path(p).resolve()) for p in saved_outputs} if saved_outputs is not None else None
    files: dict[str, str] = {}
    omitted: list[str] = []
    total = 0
    for src in sources[:MAX_FILES]:
        pattern = str(src).strip()
        if not pattern:
            continue
        base = Path(pattern).expanduser()
        pattern_abs = str(base if base.is_absolute() else root / base)
        is_glob = pyglob.has_magic(pattern_abs)
        matches = sorted(pyglob.glob(pattern_abs, recursive=True)) or []
        if not matches:
            omitted.append(f"{pattern}: no match")
        for m in matches:
            p = Path(os.path.normpath(m))
            if len(files) >= MAX_FILES:
                omitted.append(f"{pattern}: file limit {MAX_FILES}")
                break
            if p.is_symlink():
                omitted.append(f"{m}: symlink refused")
                continue
            if not p.is_file():
                continue
            refusal = _refusal(p, allowed)
            if refusal is None and any(p.is_relative_to(r) for r in output_roots):
                if is_glob:
                    refusal = "saved tool output must be named exactly (it is shared across sessions)"
                elif allowed_saved is not None and str(p.resolve()) not in allowed_saved:
                    refusal = "saved tool output of another session"
            if refusal:
                omitted.append(f"{m}: {refusal}")
                continue
            try:
                text = _jfr_text(p) if p.suffix == ".jfr" else p.read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                omitted.append(f"{m}: {type(exc).__name__}")
                continue
            if len(text) > MAX_FILE_CHARS:
                half = MAX_FILE_CHARS // 2
                text = text[:half] + f"\n...[{len(text) - MAX_FILE_CHARS} chars omitted]...\n" + text[-half:]
            if total + len(text) > MAX_TOTAL_CHARS:
                omitted.append(f"{m}: total size limit")
                continue
            total += len(text)
            try:
                key = p.resolve().relative_to(root).as_posix()
            except ValueError:
                key = str(p.resolve())
            files[key] = text
    return files, omitted


def validate_pointers(pointers: Sequence[Any], files: Mapping[str, str]) -> tuple[list[str], int]:
    good: list[str] = []
    bad = 0
    for ptr in pointers:
        m = re.match(r"^(.*):(\d+)$", str(ptr).strip())
        if not m or m.group(1) not in files:
            bad += 1
            continue
        n_lines = files[m.group(1)].count("\n") + 1
        if 1 <= int(m.group(2)) <= n_lines:
            good.append(f"{m.group(1)}:{m.group(2)}")
        else:
            bad += 1
    return good, bad


# --------------------------------------------------------------------------------------------------
# Loop
# --------------------------------------------------------------------------------------------------

_REPL_RE = re.compile(r"```(?:repl|python)[^\n]*\n(.*?)^[ \t]*```[ \t]*$", re.S | re.M)


class _Budget:
    def __init__(self, usd: float) -> None:
        self.limit = usd
        self.spent = 0.0
        self.unknown_calls = 0
        self._lock = threading.RLock()

    def can_call(self) -> bool:
        return self.limit - self.spent + 1e-9 >= MIN_CALL_RESERVE_USD

    def charge(self, cost: Any) -> None:
        with self._lock:
            known = isinstance(cost, (int, float)) and not isinstance(cost, bool) and math.isfinite(cost) and cost >= 0
            self.spent += float(cost) if known else UNKNOWN_COST_ALLOWANCE_USD
            self.unknown_calls += int(not known)

    def call(self, plugin_call: PluginCall, params: Mapping[str, Any], timeout: float) -> Mapping[str, Any]:
        """The simple session cap's serialized admission/dispatch/charge transition."""
        with self._lock:
            if not self.can_call():
                raise SubcallRefusedError("rlm_query session or daily allowance exhausted")
            try:
                result = plugin_call("generate", params, timeout)
            except SubcallRefusedError:
                raise  # refused before dispatch: no spend
            except BaseException:
                self.charge(None)
                raise
            self.charge(result.get("cost"))
            return result


# Provider output limits (including reasoning tokens) and timeouts for `evoh_rlm_query` model calls.
def default_rlm_models(cfg: Any = None) -> tuple[str, str]:
    """(root, sub) models: the `rlm_root` and `rlm_sub` roles of `cfg`, else of the configuration `load_config`
    resolves now (the sidecar also honours the repository's `.evoh/config.toml` `[models]`)."""
    if cfg is None:
        from .config import load_config

        cfg = load_config()
    return cfg.role("rlm_root").canonical, cfg.role("rlm_sub").canonical


RLM_ROOT_MAX_OUTPUT_TOKENS = 16_000
RLM_SUB_MAX_OUTPUT_TOKENS = 4_000
RLM_ROOT_TIMEOUT_S = 180.0
RLM_SUB_TIMEOUT_S = 120.0


def run_rlm_query(
    *,
    question: str,
    sources: Sequence[str],
    root: Path,
    plugin_call: PluginCall,
    budget_usd: float,
    session_id: str,
    root_model: str | None = None,
    sub_model: str | None = None,
    max_turns: int = MAX_ROOT_TURNS,
    max_sub_calls: int = MAX_SUB_CALLS,
    use_bwrap: bool | None = None,
    saved_outputs: Collection[str] | None = None,
) -> dict[str, Any]:
    """Answer `question` over `sources`. Never raises for model or runtime failures: returns status.

    `use_bwrap` is accepted for compatibility only: the REPL always runs inside Bubblewrap, and the
    call fails closed (`sandbox_unavailable`, no model call) when Bubblewrap is missing.
    """
    del use_bwrap  # the sandbox is not optional
    if root_model is None or sub_model is None:
        root_default, sub_default = default_rlm_models()
        root_model, sub_model = root_model or root_default, sub_model or sub_default
    t0 = time.monotonic()
    question = question.strip()[:2000]
    if not question:
        return {"ok": False, "status": "bad_request", "answer": "rlm_query needs a question.", "cost_usd": 0.0, "turns_log": []}
    if not bwrap_available():
        return {"ok": False, "status": "sandbox_unavailable", "cost_usd": 0.0, "root_turns": 0, "sub_calls": 0, "turns_log": [],
                "answer": "rlm_query is unavailable: its sandbox (Bubblewrap) is not installed, and it never runs unsandboxed."}
    files, omitted = load_sources(sources, root, saved_outputs=saved_outputs)
    if not files:
        return {"ok": False, "status": "no_sources", "answer": "No readable sources: " + "; ".join(omitted[:5]),
                "omitted": omitted, "cost_usd": 0.0, "turns_log": []}
    budget = _Budget(budget_usd)

    def sub_handler(prompt: str, role: str, model: ModelRef) -> str:
        if not budget.can_call():
            raise RuntimeError("rlm_query session budget exhausted")
        res = budget.call(plugin_call, {"role": "rlm_sub", "model": sub_model, "system": ["Answer from the given slice only. Be concise."],
                                       "messages": [{"role": "user", "text": prompt[:40_000]}], "sessionID": session_id,
                                       "maxOutputTokens": RLM_SUB_MAX_OUTPUT_TOKENS}, RLM_SUB_TIMEOUT_S)
        tok = res.get("tokens") if isinstance(res.get("tokens"), Mapping) else {}
        ledger.report_usage(output_tokens=tok.get("output"), reasoning_tokens=tok.get("reasoning"), input_tokens=tok.get("input"),
                            cost_usd=res.get("cost"))
        return str(res.get("text") or "")

    # The ledger reserves the provider limit each sub-call request carries and settles the reply's usage.
    ledger = ReportedUsageLedger(ObservableUnits(requests=max_sub_calls + 4,
                                                 max_output_tokens=(max_sub_calls + 4) * RLM_SUB_MAX_OUTPUT_TOKENS, wall_seconds=1e9))
    # Tier A11: remove `replayed=True` ledger bypass so rlm_tool sub-calls count properly in ledger accounting.
    bridge = GatewaySubCallBridge(ledger=ledger, model=ModelRef.parse(sub_model), role="rlm_sub", task_id=session_id,
                                  max_sub_calls=max_sub_calls, max_output_tokens_per_call=RLM_SUB_MAX_OUTPUT_TOKENS,
                                  per_call_timeout_s=RLM_SUB_TIMEOUT_S, custom_handler=sub_handler, replayed=False)
    index = [{"path": k, "chars": len(v), "lines": v.count("\n") + 1} for k, v in files.items()]
    context = {"question": question, "files": files, "index": index}
    preview = "\n".join(f"- {i['path']} ({i['chars']} chars, {i['lines']} lines)" for i in index)
    messages: list[dict[str, str]] = [{"role": "user", "text": (
        f"Question: {question}\n\nSources:\n{preview}\n\n"
        + ("Omitted: " + "; ".join(omitted[:8]) + "\n\n" if omitted else "")
        + "Reply with one ```repl``` block.")}]
    status, answer, pointers, confidence, turns = "incomplete", "", [], "low", 0
    turns_log: list[dict[str, Any]] = []
    try:
        with HarnessCGRuntime(bridge, use_bwrap=True, exec_timeout_s=120.0) as rt:
            rt.start(f"rlmq-{session_id[-12:]}", context=context)
            for turn in range(1, max_turns + 1):
                if not budget.can_call():
                    status = "budget_exhausted"
                    break
                if turn == max_turns:
                    messages[-1]["text"] += "\n\nThis is your last turn: set answer['content'] and answer['ready'] now."
                res = budget.call(plugin_call, {"role": "rlm_root", "model": root_model, "system": [ROOT_CONTRACT],
                                               "messages": messages, "sessionID": session_id,
                                               "maxOutputTokens": RLM_ROOT_MAX_OUTPUT_TOKENS}, RLM_ROOT_TIMEOUT_S)
                reply = str(res.get("text") or "")
                turns = turn
                m = _REPL_RE.search(reply)
                entry: dict[str, Any] = {"turn": turn, "reply": reply[:MAX_TURN_LOG_CHARS], "reply_chars": len(reply),
                                         "fenced": m is not None, "executed": False, "cost_usd": res.get("cost")}
                turns_log.append(entry)
                if m is None:
                    # Tier A11: a reply without a fenced code block is never executed.
                    messages.append({"role": "assistant", "text": reply[:8000]})
                    messages.append({"role": "user", "text": f"Turn {turn}: no ```repl``` block found, nothing was run. "
                                                             "Reply with exactly one ```repl``` block."})
                    continue
                out = rt.execute(m.group(1))
                entry.update({"executed": True, "stdout": (out.stdout or "")[-MAX_TURN_LOG_CHARS:],
                              "error": (out.stderr or out.error or "")[-1500:], "final": bool(out.final_answer)})
                if out.final_answer:
                    try:
                        parsed = json.loads(out.final_answer)
                        answer = str(parsed.get("answer") or "")[:MAX_ANSWER_CHARS]
                        pointers = list(parsed.get("pointers") or [])
                        confidence = str(parsed.get("confidence") or "low")
                    except (json.JSONDecodeError, AttributeError):
                        answer = out.final_answer[:MAX_ANSWER_CHARS]
                    status = "complete"
                    break
                shown = (out.stdout or "")[-4000:]
                err = (out.stderr or out.error or "")[-1500:]
                messages.append({"role": "assistant", "text": reply[:8000]})
                messages.append({"role": "user", "text": f"Turn {turn} output:\n{shown or '(no output)'}" + (f"\nErrors:\n{err}" if err else "")})
    except SubcallRefusedError as exc:  # the run's sub-call envelope is used up: nothing was dispatched
        status = "budget_exhausted"
        answer = answer or f"rlm_query stopped: {str(exc)[:200]}"
    except (RLMRuntimeError, OSError) as exc:
        status = f"runtime_error: {type(exc).__name__}"
        answer = answer or f"rlm_query could not run its sandbox: {str(exc)[:200]}"
    except Exception as exc:  # model gateway failures end the query, never the session
        status = f"error: {type(exc).__name__}"
        answer = answer or f"rlm_query failed: {str(exc)[:200]}"
    good, bad = validate_pointers(pointers, files)
    if not answer:
        answer = "rlm_query did not reach an answer within its turn and budget limits."
    return {
        "ok": status == "complete",
        "status": status,
        "answer": answer,
        "pointers": good,
        "invalid_pointers": bad,
        "confidence": confidence,
        "root_turns": turns,
        "sub_calls": bridge.call_count,
        "cost_usd": round(budget.spent, 6),
        "cost_unknown_calls": budget.unknown_calls,
        "sources_read": sorted(files),
        "omitted": omitted,
        "wall_seconds": round(time.monotonic() - t0, 2),
        "turns_log": turns_log,
    }


def render_rlm_result(res: Mapping[str, Any]) -> str:
    """Tool output shown to the executor."""
    lines = [str(res.get("answer") or "")]
    if res.get("pointers"):
        lines.append("Pointers: " + ", ".join(res["pointers"][:20]))
    lines.append(f"[rlm_query status={res.get('status')} confidence={res.get('confidence', 'low')} "
                 f"turns={res.get('root_turns', 0)} sub_calls={res.get('sub_calls', 0)} cost=${float(res.get('cost_usd') or 0):.4f}]")
    if res.get("omitted"):
        lines.append("Omitted: " + "; ".join(list(res["omitted"])[:5]))
    return "\n".join(lines)

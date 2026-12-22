"""WP-B2 executor-side runtime: C11 programs, sidecar program.run, C12, C10 trusted checks, visibility v1, LID, broker.

Real infrastructure wherever it exists: Bubblewrap sandboxes, the real sidecar process over stdio, a real
Gson workspace copied to tmp, recorded Phase 4 runs (read-only). Model calls are scripted.
"""
from __future__ import annotations

from collections import Counter
import http.client
import json
import os
from pathlib import Path
import random
import shutil
import socket
import subprocess
import sys
import threading
import time
from typing import Any

import pytest

from core.call_budget import BudgetBlock, C12BudgetPolicy, enforce_block_budget, load_c12_policy
from core.c10_checks import (
    C10Policy,
    RequiredCheck,
    TASK_KIND_CHECKS,
    evaluate_finish_from_trace,
    load_c10_policy,
    validate_c10_policy,
)
from core.config import resolve_config
from core.executor_state import classify_shell_verification
from core.ledger import BudgetLedger, ObservableUnits
from core.lid_telemetry import (
    LID_K_NEIGHBORS,
    ReferenceRun,
    SubCallOracleCheck,
    WeightedNeighborIndex,
    auc,
    compute_lid_for_run,
    render_lid_md,
    simlib_tokenize,
    subcall_checks_from_program_calls,
    validate_lid_on_recorded,
    weighted_jaccard_similarity,
)
from core.profiles import ALL_EVOH_TOOLS, PROGRAM_TOOL, Profile, SessionSettings, parse_profile_spec
from core.programs import (
    SEED_PROGRAMS_DIR,
    ProgramRuntime,
    ProgramSpec,
    collect_java_sources,
    load_program_from_dir,
    oracle_java_entry_point,
    run_program_contract_tests,
    validate_program_source,
    validate_program_tree,
)
from core.records import SignalStatus, SplitKind
from core.registry import REPO_ROOT
from core.rlm_runtime import GatewaySubCallBridge, HarnessCGRuntime, PrimeAgentRuntime, RLMRuntimeError, SubCallBroker
from core.sidecar import RpcError, SidecarApp
from core.visibility_control import (
    FEATURE_NAMES,
    RECORDED_ARM_TO_V1,
    VISIBILITY_ARMS,
    VisibilityContext,
    VisibilityObservation,
    VisibilityPolicyV1,
    arm_to_executor_settings,
    evaluate_visibility_offline_dm,
    load_c9_coordination,
    offline_context,
    write_visibility_offline_report,
)

PROTO = Path(__file__).resolve().parents[1]
GSON_WS = REPO_ROOT / "work" / "evoh-a-pilot" / "tasks" / "gson-56283e3343" / "workspace"
STUDIES = REPO_ROOT / "work" / "evoh-p-track" / "studies"
SLOW = os.environ.get("EVOH_SKIP_SLOW") == "1"
needs_bwrap = pytest.mark.skipif(shutil.which("bwrap") is None, reason="bwrap not installed")
JW = "gson/src/main/java/com/google/gson/stream/JsonWriter.java"
TA = "gson/src/main/java/com/google/gson/internal/bind/TypeAdapters.java"


def _bridge(handler=None, *, max_sub_calls: int = 8, ledger: BudgetLedger | None = None) -> GatewaySubCallBridge:
    return GatewaySubCallBridge(
        ledger=ledger or BudgetLedger(ObservableUnits(requests=50, max_output_tokens=100_000, wall_seconds=10_000.0)),
        model=resolve_config().role("program_sub"), role="program_sub", task_id="t", max_sub_calls=max_sub_calls,
        custom_handler=handler or (lambda p, r, m: "OVERLOAD"),
    )


@pytest.fixture(scope="module")
def gson_ws(tmp_path_factory: pytest.TempPathFactory) -> Path:
    if not GSON_WS.is_dir():
        pytest.skip("recorded Gson workspace not extracted")
    dest = tmp_path_factory.mktemp("gson") / "workspace"
    shutil.copytree(GSON_WS, dest, ignore=shutil.ignore_patterns(".git", "target"))
    return dest


def _program_md(*, limits: str | None = None, drop: str | None = None, oracle: str = "file_line", subcall: bool = True) -> str:
    sections = {
        "Applicability": "Use when testing limits. Initiation: tests only.",
        "Input Schema": "- `n` (int, required): calls to make.\n- Sufficient context: none needed.",
        "Bounded Output": "A JSON object with `pointers` (path:line evidence pointers).",
        "Correctness Check": f"- oracle: {oracle}\nPointers must resolve.",
        "Abstention and Fallback": "Abstains when n is missing. Fallback: do nothing.",
        "Limits": limits or ("- `max_sub_calls`: 2\n- `max_fan_out`: 2\n- `max_input_chars`: 2000\n- `max_output_chars`: 400\n"
                             "- `max_tokens_per_call`: 16\n- `timeout_s`: 4"),
        "Tests": ('- known_local demo: args={"n": 1} expect={"min_entries": 0}\n'
                  '- unseen_composition demo2: args=[{"n": 1}, {"n": 2}] expect={"min_entries": 0}'),
    }
    if subcall:
        sections["Sub-call Contract"] = "Reply with the single word OK."
    return "# Test program\n\n" + "\n\n".join(f"## {k}\n{v}" for k, v in sections.items() if k != drop) + "\n"


# --------------------------------------------------------------------------------------------------
# C11 contract, tree validation, hygiene
# --------------------------------------------------------------------------------------------------


def test_contract_requires_every_section_parses_limits_and_validates_trees() -> None:
    seed = load_program_from_dir(SEED_PROGRAMS_DIR / "locate_entry_points")
    assert seed.contract is not None and seed.contract_errors == ()
    c = seed.contract
    assert (c.limits.max_sub_calls, c.limits.max_fan_out, c.limits.max_tokens_per_call, c.limits.timeout_s) == (4, 4, 64, 60.0)
    assert c.oracle == "java_entry_point" and {t.kind for t in c.tests} == {"known_local", "unseen_composition"}
    assert "Answer with exactly one word" in c.sub_call_contract
    assert c.listing_line("locate_entry_points").startswith("- locate_entry_points(class_name[, method_name]): Find")

    good_py = "def run(args, context, llm_query):\n    return {'abstained': True, 'pointers': [], 'r': llm_query('x')}\n"
    tree = {"programs/ok/program.py": good_py, "programs/ok/PROGRAM.md": _program_md()}
    assert validate_program_tree(tree) == []
    bad = {
        "programs/notests/program.py": good_py, "programs/notests/PROGRAM.md": _program_md(drop="Tests"),
        "programs/nolimits/program.py": good_py,
        "programs/nolimits/PROGRAM.md": _program_md(limits="- `max_sub_calls`: 99\n- `max_fan_out`: 2"),
        "programs/oracle/program.py": good_py, "programs/oracle/PROGRAM.md": _program_md(oracle="vibes"),
        "programs/nosub/program.py": good_py, "programs/nosub/PROGRAM.md": _program_md(subcall=False),
        "programs/half/PROGRAM.md": _program_md(),
        "programs/extra/program.py": good_py, "programs/extra/PROGRAM.md": _program_md(), "programs/extra/notes.txt": "x",
        "programs/Bad-Name/program.py": good_py, "programs/Bad-Name/PROGRAM.md": _program_md(),
        "programs/deep/a/program.py": good_py,
    }
    errs = "\n".join(validate_program_tree(bad))
    assert "programs/notests/PROGRAM.md: missing required section 'tests'" in errs
    assert "max_sub_calls=99 outside kernel bounds" in errs and "limits must declare `timeout_s`" in errs
    assert "unknown oracle 'vibes'" in errs
    assert "programs/nosub/PROGRAM.md: program makes sub-calls but has no `Sub-call Contract` section" in errs
    assert "programs/half/: missing program.py" in errs and "programs/extra/notes.txt: unexpected file" in errs
    assert "programs/Bad-Name/: invalid program name" in errs and "programs/deep/a/program.py" in errs
    assert not any(e.startswith("programs/ok/") for e in validate_program_tree({**bad, **tree}))
    one_kind = _program_md().replace("- unseen_composition demo2", "- known_local demo2")
    assert any("unseen_composition" in e for e in validate_program_tree({"programs/k/program.py": good_py, "programs/k/PROGRAM.md": one_kind}))


@pytest.mark.parametrize("src", [
    "import importlib\ndef run(args, context, llm_query):\n    return importlib.import_module('os')",
    "import sys\ndef run(args, context, llm_query):\n    return sys.modules",
    "from pathlib import Path\ndef run(args, context, llm_query):\n    return Path('/').iterdir()",
    "def run(args, context, llm_query):\n    return __builtins__['__import__']('os')",
    "def run(args, context, llm_query):\n    return {}['__import__']",
    "def run(args, context, llm_query):\n    return ().__class__.__bases__[0].__subclasses__()",
    "def run(args, context, llm_query):\n    return getattr(context, 'x')",
    "def run(args, context, llm_query):\n    return open('/etc/passwd').read()",
    "import subprocess\ndef run(args, context, llm_query):\n    return subprocess.run(['id'])",
    "import threading\ndef run(args, context, llm_query):\n    return threading.Thread",
    "from . import x\ndef run(args, context, llm_query):\n    return x",
    "def run(args, context):\n    return {}",
])
def test_source_hygiene_rejects_known_escapes(src: str) -> None:
    assert validate_program_source(src)


def test_seed_source_passes_hygiene() -> None:
    assert validate_program_source((SEED_PROGRAMS_DIR / "locate_entry_points" / "program.py").read_text()) == []


# --------------------------------------------------------------------------------------------------
# Fail closed without Bubblewrap (programs, sidecar program.run, rlm_query, runtimes)
# --------------------------------------------------------------------------------------------------


def _no_bwrap(monkeypatch: pytest.MonkeyPatch) -> None:
    real = shutil.which
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: None if name == "bwrap" else real(name, *a, **k))


def test_everything_fails_closed_without_bwrap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from core.rlm_tool import run_rlm_query

    _no_bwrap(monkeypatch)
    calls: list[str] = []
    spec = load_program_from_dir(SEED_PROGRAMS_DIR / "locate_entry_points")
    (tmp_path / "src" / "main").mkdir(parents=True)
    (tmp_path / "src" / "main" / "A.java").write_text("class A { public void a() {} }\n")
    res = ProgramRuntime().execute(spec, args={"class_name": "A"}, workspace_root=tmp_path,
                                   bridge=_bridge(lambda p, r, m: calls.append(p) or "x"))
    assert not res.ok and res.sandboxed is False and "never run unsandboxed" in res.error and calls == []

    def plugin_call(method: str, params: dict, timeout: float) -> dict:
        calls.append(params["role"])
        return {"text": "```repl\nanswer['ready'] = True\n```", "cost": 0.01}

    (tmp_path / "log.txt").write_text("x\n")
    for flag in (None, False, True):  # `use_bwrap=False` can no longer disable the sandbox
        out = run_rlm_query(question="q", sources=["log.txt"], root=tmp_path, plugin_call=plugin_call, budget_usd=1.0,
                            session_id="s", use_bwrap=flag)
        assert out["status"] == "sandbox_unavailable" and out["cost_usd"] == 0.0
    assert calls == []
    with pytest.raises(RLMRuntimeError):
        HarnessCGRuntime(_bridge(), use_bwrap=True).start("r", context={})

    ws = tmp_path / "ws"
    _deliver(ws)
    app = SidecarApp(directory=ws, data_root=tmp_path / "d", secret_path=tmp_path / "s",
                     forced={"profile": "stock+programs", "persist": True}, plugin_call=plugin_call)
    out = app.handle("program.run", {"sessionID": "s1", "name": "locate_entry_points", "args": {"class_name": "JsonWriter"}})
    assert out["ok"] is False and out["sandboxed"] is False and calls == []
    rec = json.loads(next((tmp_path / "d").glob("repos/*/sessions/s1.json")).read_text())
    assert rec["program_calls"][0]["sandboxed"] is False and rec["program_calls"][0]["ok"] is False


# --------------------------------------------------------------------------------------------------
# Seed program on the real Gson workspace; oracle rejects wrong classes
# --------------------------------------------------------------------------------------------------


@needs_bwrap
def test_locate_entry_points_resolves_real_gson_classes_with_verified_pointers(gson_ws: Path) -> None:
    files, report = collect_java_sources(gson_ws)
    # Every main source is indexed (the old index kept only the first 80 sorted files).
    assert JW in files and TA in files and report["main_files"] == report["main_files_total"] >= 120
    spec = load_program_from_dir(SEED_PROGRAMS_DIR / "locate_entry_points")
    rt = ProgramRuntime()
    jw = rt.execute(spec, args={"class_name": "JsonWriter", "method_name": "value"}, workspace_root=gson_ws, bridge=_bridge())
    assert jw.ok and not jw.abstained and jw.oracle_verified is True and not jw.invalid_pointers
    assert jw.oracle_claims == {"pointers_valid": True, "relations_valid": True, "complete": True, "answer_verified": True}
    entries = jw.output["entry_points"]
    assert {e["file"] for e in entries} == {JW}
    lines = (gson_ws / JW).read_text().splitlines()
    overloads = [e for e in entries if e["relation"] == "overload"]
    assert len(overloads) == 7 and all("JsonWriter value(" in lines[e["line"] - 1] for e in overloads)

    ta = rt.execute(spec, args={"class_name": "TypeAdapters"}, workspace_root=gson_ws, bridge=_bridge())
    # The seed lists only TypeAdapters' own public and protected methods: the read/write methods of its anonymous
    # and nested TypeAdapter classes belong to those classes (S2). Every entry verifies, and the set is complete.
    assert ta.ok and ta.oracle_verified is True and ta.accepted and not ta.invalid_pointers
    assert {e["file"] for e in ta.output["entry_points"]} == {TA}
    assert {e["relation"] for e in ta.output["entry_points"]} == {"public_entry"}
    assert ta.oracle_claims == {"pointers_valid": True, "relations_valid": True, "complete": True, "answer_verified": True}
    assert not any("JdkOptional" in p for p in ta.verified_pointers)
    fq = rt.execute(spec, args={"class_name": "com.google.gson.stream.JsonWriter", "method_name": "name"}, workspace_root=gson_ws,
                    bridge=_bridge())
    assert fq.ok and fq.oracle_verified is True and {e["file"] for e in fq.output["entry_points"]} == {JW}

    # A multi-line signature is found (and its pointer verified) by both the program and the kernel.
    ml = gson_ws / "gson/src/main/java/com/google/gson/MultiLine.java"
    ml.write_text("package com.google.gson;\npublic class MultiLine {\n  @Deprecated\n  public static <T>\n      T convert(\n"
                  "      String a,\n      int b) throws java.io.IOException {\n    return null;\n  }\n"
                  "  public Object convertAll(String a) {\n    return convert(a, 1);\n  }\n}\n")
    try:
        res = rt.execute(spec, args={"class_name": "MultiLine", "method_name": "convert"}, workspace_root=gson_ws, bridge=_bridge())
        got = {(e["method"], e["line"], e["relation"]) for e in res.output["entry_points"]}
        assert ("convert", 5, "target") in got and ("convertAll", 10, "delegate") in got and res.oracle_verified is True
    finally:
        ml.unlink()

    # Contract tests on the known local task and an unseen composition (both mapped to this workspace).
    rows = run_program_contract_tests(spec, {"gson-dev": gson_ws, "compositional-two-fault": gson_ws}, bridge=_bridge())
    assert len(rows) >= 3 and rows[1]["kind"] == "known_local" and rows[1]["entries"] == len(ta.output["entry_points"])
    assert rows and all(r["status"] == "pass" for r in rows), rows
    assert {r["kind"] for r in rows} == {"known_local", "unseen_composition"}


@needs_bwrap
def test_oracle_rejects_wrong_class_wrong_method_and_wrong_relation(gson_ws: Path) -> None:
    # The pre-fix program: classes matched as PATH SUBSTRINGS, so TypeAdapters also hit JdkOptionalTypeAdapters
    # (and every declaration of a matched file was listed).
    seed = load_program_from_dir(SEED_PROGRAMS_DIR / "locate_entry_points")
    substring_py = seed.program_py.replace("elif base == simple + \".java\":", "elif simple in rel:").replace(
        "decls, kind = _direct_members(files[rel], type_name)", "decls, kind = _declarations(files[rel]), \"class\"")
    assert substring_py.count("elif simple in rel:") == 1 and "_direct_members(files[rel]" not in substring_py
    buggy = ProgramSpec.from_texts("locate_entry_points", substring_py, seed.program_md)
    res = ProgramRuntime().execute(buggy, args={"class_name": "TypeAdapters"}, workspace_root=gson_ws, bridge=_bridge())
    assert res.ok and res.oracle_verified is False
    # It also lists more entry points than TypeAdapters has: its stated counts are not the kernel's.
    assert "entry_count" in res.invalid_pointers
    wrong = [p for p in res.invalid_pointers if p != "entry_count"]
    assert wrong and all("JdkOptionalTypeAdapters" in p for p in wrong)
    assert any(d.get("reason") == "not in class TypeAdapters" for d in res.oracle_details)

    args = {"class_name": "JsonWriter", "method_name": "value"}

    def check(entry: dict) -> tuple[bool, str]:
        rep = oracle_java_entry_point(gson_ws, args, {"entry_points": [entry]}, "h")
        # One entry of seven overloads: valid or not, the set is incomplete; completeness does not gate `passed`.
        assert rep.complete is False and rep.passed == bool(rep.relations_valid)
        return bool(rep.relations_valid), (rep.details[0].get("reason") or "")

    good = {"file": JW, "line": 527, "method": "value", "relation": "overload", "pointer": f"{JW}:527"}
    assert check(good) == (True, "")
    assert check({**good, "relation": "target"})[1].startswith("relation 'target' != kernel 'overload'")
    assert "no declaration of value() at line 530" in check({**good, "line": 530, "pointer": f"{JW}:530"})[1]
    other = "gson/src/main/java/com/google/gson/stream/JsonReader.java"
    assert check({**good, "file": other, "pointer": f"{other}:527"})[1] == "not in class JsonWriter"
    name_line = next(i for i, l in enumerate((gson_ws / JW).read_text().splitlines(), 1) if "public JsonWriter name(" in l)
    assert check({**good, "method": "name", "line": name_line, "pointer": f"{JW}:{name_line}"})[1].startswith("relation")
    assert check({**good, "pointer": "../../etc/passwd:1"})[1] == "file not in workspace"


# --------------------------------------------------------------------------------------------------
# Declared limits enforced at run time
# --------------------------------------------------------------------------------------------------


@needs_bwrap
def test_declared_limits_are_enforced_inside_the_sandbox(tmp_path: Path) -> None:
    md = _program_md()
    seen: list[str] = []
    bridge = _bridge(lambda p, r, m: seen.append(p) or ("Z" * 500), max_sub_calls=50)

    def run(py: str, args: dict | None = None):
        spec = ProgramSpec.from_texts("limits", py, md)
        assert spec.contract_errors == ()
        return ProgramRuntime().execute(spec, args=args or {"n": 1}, workspace_root=tmp_path, bridge=bridge, files={})

    calls = run("def run(args, context, llm_query):\n    out = [llm_query('q%d' % i) for i in range(5)]\n"
                "    return {'abstained': True, 'pointers': [], 'replies': [r[:40] for r in out], 'zs': [r.count('Z') for r in out]}\n")
    assert calls.ok and calls.sub_calls_used == 2 and len(seen) == 2  # max_sub_calls: 2
    assert sum("budget exhausted" in r for r in calls.output["replies"]) == 3
    assert calls.output["zs"][:2] == [64, 64]  # max_tokens_per_call: 16 -> the 500-char replies are cut to 64 chars

    fan = run("def run(args, context, llm_query):\n    r = llm_query_batched(['a', 'b', 'c'])\n"
              "    return {'abstained': True, 'pointers': [], 'r': ['fan-out' in x for x in r]}\n")
    assert fan.ok and fan.output["r"] == [True, True, True] and len(seen) == 2  # max_fan_out: 2, refused unsent
    assert any(r["code"] == 413 for r in fan.broker["rejected_requests"])

    t0 = time.monotonic()
    slow = run("def run(args, context, llm_query):\n    while True:\n        pass\n")
    assert not slow.ok and time.monotonic() - t0 < 4 + 20  # timeout_s: 4 (cell timeout, CPU rlimit)

    big = run("def run(args, context, llm_query):\n    return {'abstained': True, 'pointers': [], 'summary': 'x' * 5000}\n")
    assert big.ok and len(json.dumps(big.output)) <= 400 and big.output["truncated"] is True
    assert any("max_output_chars" in v for v in big.limit_violations)

    too_big_args = run("def run(args, context, llm_query):\n    return {'abstained': True, 'pointers': []}\n", {"n": "x" * 3000})
    assert not too_big_args.ok and "at most 2000" in too_big_args.error


# --------------------------------------------------------------------------------------------------
# Sidecar program.run end to end through the real sidecar process
# --------------------------------------------------------------------------------------------------


def _deliver(ws: Path, *, c12: dict | None = None, c9: dict | None = None, c10: dict | None = None) -> None:
    (ws / "src" / "main" / "java" / "demo").mkdir(parents=True, exist_ok=True)
    (ws / "src" / "main" / "java" / "demo" / "JsonWriter.java").write_text(
        "package demo;\npublic class JsonWriter {\n  public JsonWriter value(String v) { return this; }\n"
        "  public JsonWriter value(Number v) { return this; }\n  public JsonWriter writeValue(Number v) { return value(v); }\n"
        "  public JsonWriter valueOf(long v) { return this; }\n}\n")
    dest = ws / ".evoh" / "programs" / "locate_entry_points"
    shutil.copytree(SEED_PROGRAMS_DIR / "locate_entry_points", dest, dirs_exist_ok=True)
    pol = ws / ".evoh" / "policies"
    pol.mkdir(parents=True, exist_ok=True)
    for name, doc in (("c12_budget.json", c12), ("c9_coordination.json", c9), ("c10_work.json", c10)):
        if doc is not None:
            (pol / name).write_text(json.dumps(doc))


class _SidecarProc:
    """The real `evoh sidecar` process; this object plays the plugin (requests + reverse `generate`)."""

    def __init__(self, ws: Path, data: Path, forced: dict, reply: Any) -> None:
        self.reply = reply
        self.generate_calls: list[dict] = []
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "core.cli", "sidecar", "--directory", str(ws), "--data-root", str(data),
             "--forced-json", json.dumps(forced), "--secret-path", str(data / "secret")],
            cwd=PROTO, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
        self.seq = 0

    def request(self, method: str, params: dict, timeout: float = 120.0) -> dict:
        self.seq += 1
        rid = self.seq
        assert self.proc.stdin and self.proc.stdout
        self.proc.stdin.write(json.dumps({"id": rid, "method": method, "params": params}) + "\n")
        self.proc.stdin.flush()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            line = self.proc.stdout.readline()
            if not line:
                raise RuntimeError("sidecar exited: " + (self.proc.stderr.read() if self.proc.stderr else ""))
            msg = json.loads(line)
            if "call" in msg:  # reverse model call through "the plugin"
                self.generate_calls.append(msg["params"])
                self.proc.stdin.write(json.dumps({"reply": msg["call"], "ok": True, "result": self.reply(msg["params"])}) + "\n")
                self.proc.stdin.flush()
                continue
            if msg.get("id") == rid:
                return msg
        raise TimeoutError(method)

    def close(self) -> None:
        try:
            if self.proc.stdin:
                self.proc.stdin.write(json.dumps({"id": 0, "method": "shutdown"}) + "\n")
                self.proc.stdin.flush()
            self.proc.wait(timeout=10)
        except Exception:
            self.proc.kill()


@needs_bwrap
def test_sidecar_process_program_run_refusal_limits_spend_and_telemetry(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    _deliver(ws)
    data = tmp_path / "data"
    # Candidates in program order: value(String) and value(Number) overloads, writeValue delegate, valueOf sibling.
    replies = iter(["OVERLOAD", "OVERLOAD", "DELEGATE", "UNRELATED", "OVERLOAD", "OVERLOAD"])
    sc = _SidecarProc(ws, data, {"profile": "evoh-views+programs", "arm": "hybrid", "persist": True},
                      lambda p: {"text": next(replies), "cost": 0.002, "tokens": {"output": 2}})
    try:
        hello = sc.request("hello", {})["result"]
        assert set(hello["programs"]) == {"locate_entry_points"} and hello["c12"]["source"] == "defaults"
        opened = sc.request("session.open", {"sessionID": "ses_p"})["result"]
        assert PROGRAM_TOOL in opened["tools"] and opened["features"]["programs"] is True
        # The delivered program is pinned at start-up: editing it afterwards has no effect.
        (ws / ".evoh" / "programs" / "locate_entry_points" / "program.py").write_text("def run(args, context, llm_query):\n    return 1\n")
        r = sc.request("session.render", {"sessionID": "ses_p", "turn": 1, "firstUserText": "fix value()",
                                          "composition": {"systemChars": 1000, "userChars": 40}})["result"]
        listing = next(b for b in r["blocks"] if b["key"] == "evoh.programs")
        assert "- locate_entry_points(class_name[, method_name]): Find every entry point" in listing["text"]
        assert "classify_with_lm" not in listing["text"]  # still accepted (below), but it shows the executor nothing
        assert listing["placement"] == "system" and r["c12"]["composition"]["programs_chars"] == len(listing["text"])
        out = sc.request("program.run", {"sessionID": "ses_p", "name": "locate_entry_points",
                                         "args": {"class_name": "JsonWriter", "method_name": "value", "classify_with_lm": True}})
        res = out["result"]
        assert res["ok"] and res["oracle_verified"] is True and res["sub_calls_used"] == 4  # max_sub_calls: 4 of 5 candidates
        assert len(sc.generate_calls) == 4 and res["cost_usd"] == pytest.approx(0.008)
        # The sub-call system prompt is the program's own Sub-call Contract.
        assert all(c["role"] == "program_sub" and c["system"][0].startswith("You classify how one Java method") for c in sc.generate_calls)
        assert {c["model"] for c in sc.generate_calls} == {resolve_config().role("program_sub").canonical}
        assert "subcall_checks" not in res  # the reply carries no check rows (Q2a); they stay in the session record
        missing = sc.request("program.run", {"sessionID": "ses_p", "name": "nope", "args": {}})
        assert missing["ok"] is False and missing["error"]["code"] == "not_found"
    finally:
        sc.close()
    rec = json.loads(next(data.glob("repos/*/sessions/ses_p.json")).read_text())
    call = rec["program_calls"][0]
    checks = call["subcall_checks"]  # kept in the session record only
    assert len(checks) == 4 and {c["oracle_kind"] for c in checks} == {"java_relation"}
    assert [c["oracle_passed"] for c in checks] == [True, True, True, False]  # the sibling called UNRELATED is wrong
    spec = load_program_from_dir(SEED_PROGRAMS_DIR / "locate_entry_points")
    assert call["program_hash"] == spec.content_hash and call["source"] == "delivered" and len(call["result_digest"]) == 16
    assert call["ledger"]["requests"] == 4 <= call["limits"]["max_sub_calls"]
    assert call["ledger"]["max_output_tokens"] <= call["limits"]["max_sub_calls"] * call["limits"]["max_tokens_per_call"]
    assert rec["applications"][0]["item"] == f"program:locate_entry_points@{spec.content_hash}"
    # LID condition (b) reads the persisted kernel-oracle checks: 3 of 4 sub-calls right is below 0.8.
    lid_checks = subcall_checks_from_program_calls(rec["program_calls"])
    lid = compute_lid_for_run(run_id="r", epoch_id="e", trajectory_text="x", run_reward=1.0, reference_runs=[],
                              subcall_checks=lid_checks)
    assert lid.oracle_checked_calls == 4 and lid.oracle_success_rate == 0.75 and not lid.condition_b_passed
    tele = [json.loads(l) for p in data.glob("repos/*/telemetry/*.jsonl") for l in p.read_text().splitlines()]
    kinds = [t.get("kind") for t in tele]
    assert "program_call" in kinds and "observed_application" in kinds
    spend = [json.loads(l) for p in data.glob("repos/*/ledger.jsonl") for l in p.read_text().splitlines()]
    assert any(s["kind"] == "program" and s["usd"] == pytest.approx(0.008) for s in spend)

    # A session whose tools do not include evoh_program is refused, before anything runs.
    sc2 = _SidecarProc(ws, tmp_path / "data2", {"profile": "evoh-views", "arm": "hybrid", "persist": False},
                       lambda p: {"text": "x", "cost": 1.0})
    try:
        assert PROGRAM_TOOL not in sc2.request("session.open", {"sessionID": "s2"})["result"]["tools"]
        r2 = sc2.request("program.run", {"sessionID": "s2", "name": "locate_entry_points", "args": {"class_name": "JsonWriter"}})
        assert r2["ok"] is False and r2["error"]["code"] == "not_enabled" and sc2.generate_calls == []
        r3 = sc2.request("session.render", {"sessionID": "s2", "turn": 1, "firstUserText": "x"})["result"]
        assert "evoh.programs" not in [b["key"] for b in r3["blocks"]]
    finally:
        sc2.close()


def test_program_cap_and_seed_fallback_rules(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    no_seed = SidecarApp(directory=ws, data_root=tmp_path / "d", secret_path=tmp_path / "s", forced={"profile": "stock+programs"})
    assert no_seed.programs == {}
    with pytest.raises(RpcError) as e:
        no_seed.handle("program.run", {"sessionID": "s", "name": "locate_entry_points", "args": {}})
    assert e.value.code == "not_found"
    seeded = SidecarApp(directory=ws, data_root=tmp_path / "d2", secret_path=tmp_path / "s",
                        forced={"profile": "stock+programs", "seed_programs": True})
    assert set(seeded.programs) == {"locate_entry_points"} and seeded.programs["locate_entry_points"].source == "seed"
    # An invalid delivered program is reported, never replaced by the seed.
    bad = ws / ".evoh" / "programs" / "locate_entry_points"
    bad.mkdir(parents=True)
    (bad / "program.py").write_text("import os\ndef run(args, context, llm_query):\n    return {}\n")
    (bad / "PROGRAM.md").write_text("# nothing\n")
    app = SidecarApp(directory=ws, data_root=tmp_path / "d3", secret_path=tmp_path / "s", forced={"profile": "stock+programs", "seed_programs": True})
    assert app.programs == {} and any("import 'os' not allowed" in x for x in app.program_errors)


# --------------------------------------------------------------------------------------------------
# Profiles flag
# --------------------------------------------------------------------------------------------------


@needs_bwrap
@pytest.mark.skipif(SLOW, reason="slow: real opencode serve")
def test_evoh_program_through_real_opencode_plugin_and_mock_provider(tmp_path: Path) -> None:
    """The plugin's existing seams: tool gating from the sidecar's tool list, `evoh_program` -> `program.run`,
    and the program listing appended by the `context` hook."""
    from core import qualify_p as Q
    from core.gateway import DEFAULT_OPENCODE_BIN
    from core.mock_provider import MockProvider, ScriptedResponder, Step, system_text, tool_names

    if not DEFAULT_OPENCODE_BIN.is_file() or not Q.EVOH_CMD.is_file():
        pytest.skip("opencode v2.4.4 or the evoh venv is missing")
    root = tmp_path / "oc"
    ws = Q._workspace(root)
    _deliver(ws)
    steps = [Step("tool", tool="evoh_program", args={"name": "locate_entry_points",
                                                    "args": {"class_name": "JsonWriter", "method_name": "value"}}),
             Step("text", "Done.")]
    with MockProvider(ScriptedResponder(steps)) as mock:
        svc = Q._service(root, ws, mock, features={"profile": "evoh-views+programs", "arm": "hybrid", "capture": False, "persist": True})
        with svc as client:
            ep = Q._episode(svc, client, root / "ep", "Find the value() entry points.")
        reqs = mock.agent_requests()
    assert ep.stop_reason == "completed" and len(reqs) == 2
    assert "evoh_program" in tool_names(reqs[0]["body"])
    assert "- locate_entry_points(class_name[, method_name])" in system_text(reqs[0]["body"])
    tool_msgs = " ".join(str(m.get("content")) for m in reqs[-1]["body"]["messages"] if m.get("role") == "tool")
    assert "src/main/java/demo/JsonWriter.java:3" in tool_msgs and '"relation": "overload"' in tool_msgs
    rec = json.loads(next((root / "data").glob("repos/*/sessions/*.json")).read_text())
    assert rec["program_calls"][0]["oracle_verified"] is True and rec["applications"][0]["via"] == "evoh_program"


def test_programs_flag_adds_only_evoh_program() -> None:
    from core.bpe_se import VisibilityArm

    for prof in Profile:
        base = SessionSettings(prof, True, VisibilityArm.HYBRID)
        flagged = SessionSettings(prof, True, VisibilityArm.HYBRID, programs=True)
        assert PROGRAM_TOOL not in base.tools()
        assert flagged.tools() == (*base.tools(), PROGRAM_TOOL)
    assert set(SessionSettings(Profile.FULL, True, VisibilityArm.HYBRID).tools()) == set(ALL_EVOH_TOOLS)
    assert parse_profile_spec("evoh-views+programs") == (Profile.VIEWS, frozenset({"programs"}))
    with pytest.raises(ValueError):
        parse_profile_spec("evoh-views+rockets")


# --------------------------------------------------------------------------------------------------
# C12 in the sidecar render path
# --------------------------------------------------------------------------------------------------


def _exec_store(path: Path, lessons: list[tuple[str, str]]) -> None:
    from core.b2_library import LessonCandidate
    from core.memory_backend import ExplicitStoreBackend
    from core.records import EvidenceClass, SourcePointer

    b = ExplicitStoreBackend(path)
    for i, (cue, proc) in enumerate(lessons):
        ptr = f"ev:seed:{i}"
        b.write_candidate(LessonCandidate(
            candidate_id=f"c{i}", task_id=f"t{i}", group_id=f"g{i}", scope="evoh/exec/java", cue=cue, procedure=proc,
            domain="java", task_type="repo-fix", sources=(SourcePointer(ptr, "event", EvidenceClass.T0),), executor_epoch="e",
            valid_from_commit=None), pointers=[(ptr, "event", EvidenceClass.T0)])
    assert b.consolidate(record_time=time.time()).admitted == len(lessons)


def test_c12_caps_hold_in_render_with_logged_omissions_and_exposure_only_for_shown(tmp_path: Path) -> None:
    from core.memory_backend import ExplicitStoreBackend

    ws = tmp_path / "ws"
    _deliver(ws, c12={"max_lessons_chars": 250, "max_state_chars": 200, "max_programs_chars": 5000})
    store = tmp_path / "store"
    long_proc = "Run the module tests for the maven module after every edit and read the failing report; " * 4
    _exec_store(store, [("json writer escaping rules", long_proc), ("maven module tests", "Run mvn -o -q -pl gson test.")])
    app = SidecarApp(directory=ws, data_root=tmp_path / "d", secret_path=tmp_path / "s", exec_store=store,
                     exec_scope="evoh/exec/java", forced={"profile": "evoh-memory+programs", "persist": True})
    assert app.c12.max_lessons_chars == 250 and app.c12.max_programs_chars == 5000 and app.c12_provenance["source"] == "delivered"
    assert app.c12_provenance["errors"] == [] and app.c12_provenance["rejected"] is False
    assert app.c12.max_programs_chars <= 6000  # within kernel bounds
    # A delivered document outside the C12 schema is refused as a whole (never partially applied).
    bad_ws = tmp_path / "bad_ws"
    (bad_ws / ".evoh" / "policies").mkdir(parents=True)
    (bad_ws / ".evoh" / "policies" / "c12_budget.json").write_text(json.dumps({"max_lessons_chars": 250, "bogus": 1}))
    bad_pol, bad_prov = load_c12_policy(bad_ws)
    assert bad_prov["source"] == "defaults" and bad_prov["rejected"] is True and any("bogus" in e for e in bad_prov["errors"])
    assert bad_pol == load_c12_policy(None)[0]
    r = app.handle("session.render", {"sessionID": "s", "turn": 1, "firstUserText": "json writer escaping maven module tests",
                                      "composition": {"systemChars": 10, "userChars": 30}})
    mem = next(b for b in r["blocks"] if b["key"] == "evoh.memory")
    assert len(mem["text"]) <= 250 and "mvn -o -q -pl gson test" in mem["text"] and long_proc[:40] not in mem["text"]
    om = [o for o in r["c12"]["omissions"] if o["key"] == "evoh.memory"]
    assert om and om[0]["items_omitted"] == 1 and om[0]["omitted_chars"] > 300
    rec = json.loads(next((tmp_path / "d").glob("repos/*/sessions/s.json")).read_text())
    assert len(rec["injected_ids"]) == 1 and any("evoh.memory" in o for o in rec["omissions"])
    exposures = [e for e in ExplicitStoreBackend(store).events() if e["kind"] == "exposure"]
    assert [e["item_id"] for e in exposures] == rec["injected_ids"]  # the dropped lesson was never shown, so never exposed

    # Views state is capped per turn as well (an always_on view with many subgoals).
    app2 = SidecarApp(directory=ws, data_root=tmp_path / "d2", secret_path=tmp_path / "s",
                      forced={"profile": "evoh-views", "arm": "always_on", "persist": True})
    app2.handle("session.open", {"sessionID": "v"})
    for i in range(12):
        app2.handle("session.verb", {"sessionID": "v", "name": "evoh_commit",
                                     "args": {"subgoal": f"g{i}", "description": "a long subgoal description " * 3, "status": "open"}})
    r2 = app2.handle("session.render", {"sessionID": "v", "turn": 2, "composition": {"userChars": 5}})
    state = [b for b in r2["blocks"] if b["key"] in ("evoh.state", "evoh.anchor")]
    assert sum(len(b["text"]) for b in state) <= 200 and "C12 omitted" in state[0]["text"]
    tele = [json.loads(l) for p in (tmp_path / "d2").glob("repos/*/telemetry/*.jsonl") for l in p.read_text().splitlines()]
    assert tele[-1]["c12_omission_count"] >= 1 and tele[-1]["c12_omissions"][0]["section"] == "state"
    assert tele[-1]["c12_state_chars"] <= 200


def test_block_budget_never_exceeds_caps_and_accounts_for_every_char() -> None:
    rng = random.Random(5)
    for _ in range(200):
        pol = C12BudgetPolicy.from_dict({"max_always_on_chars": rng.randint(500, 3000), "max_state_chars": rng.randint(200, 900),
                                         "max_lessons_chars": rng.randint(200, 900), "max_programs_chars": rng.randint(200, 900)})
        blocks = []
        for k in range(rng.randint(1, 6)):
            sec = rng.choice(["state", "lessons", "programs", "always_on"])
            place = "tail" if sec == "state" and rng.random() < 0.7 else "system"
            if sec in ("lessons", "programs") and rng.random() < 0.7:
                items = tuple("- " + "x" * rng.randint(5, 400) for _ in range(rng.randint(1, 5)))
                blocks.append(BudgetBlock(f"b{k}", sec, place, header="H" * rng.randint(0, 30), items=items))
            else:
                blocks.append(BudgetBlock(f"b{k}", sec, place, "t" * rng.randint(0, 2500)))
        res = enforce_block_budget(blocks, pol)
        comp = res.composition
        for sec in ("state", "lessons", "programs"):
            assert comp[f"{sec}_chars"] <= pol.cap(sec)
        assert comp["always_on_chars"] <= pol.max_always_on_chars
        original = sum(len(b.render()) for b in blocks)
        kept = sum(len(b["text"]) for b in res.blocks)
        assert original - kept == comp["omitted_chars"]
        for b in blocks:  # items are kept whole, in order
            if b.items:
                kept_items = res.kept_items.get(b.key, ())
                assert all(i in b.items for i in kept_items)
    pol, prov = load_c12_policy(None)
    assert prov["source"] == "defaults" and pol.max_state_chars == 8000 and pol.max_lessons_chars == 4000


# --------------------------------------------------------------------------------------------------
# C10: trusted verification and kernel-side finish decisions
# --------------------------------------------------------------------------------------------------

OPENJML = "/opt/evoh-test/openjml/openjml"
ESC_OK = ("Proving methods in A\nValid:        2\nInvalid:      0\nInfeasible:   0\nTimeout:      0\nError:        0\nSkipped:      0\n")
MVN_OK = "[INFO] Tests run: 9, Failures: 0, Errors: 0, Skipped: 0\n[INFO] BUILD SUCCESS\n"
# Recorded output of passing quiet runs (`mvn -o -q -pl gson test -Dtest=...`, exit 0; 384 calls under work/evoh-b,
# e.g. live-check-20261211/.../gson-56283e3343-main-rx2/episode/stdout.jsonl): `-q` prints no test summary.
MVN_QUIET_OK = ("OpenJDK 64-Bit Server VM warning: Ignoring option --illegal-access=deny; support was removed in 17.0\n"
                "java.time fields are accessible: true\n")


def _tool(cmd: str, output: str = "", exit_code: int = 0, *, status: str = "completed", tool: str = "bash", call: str | None = None,
          workdir: str | None = None) -> dict:
    inp: dict[str, Any] = {"command": cmd}
    if workdir:
        inp["workdir"] = workdir
    return {"type": "tool_use", "part": {"tool": tool, "callID": call or f"c{random.random()}",
                                         "state": {"status": status, "input": inp, "output": output,
                                                   "metadata": {"exit": exit_code}}}}


def _edit(path: str) -> dict:
    return {"type": "tool_use", "part": {"tool": "edit", "callID": f"e{random.random()}", "state": {
        "status": "completed", "input": {"filePath": path, "oldString": "a", "newString": "b"}, "output": "", "metadata": {}}}}


def test_lookalikes_never_create_passed_belief(tmp_path: Path) -> None:
    root = tmp_path
    bins = [OPENJML]
    assert classify_shell_verification("echo openjml", "", exit_code=0, root=root, openjml_bins=bins) == []
    assert classify_shell_verification("echo 'Tests run: 9, Failures: 0, Errors: 0, Skipped: 0'", MVN_OK, exit_code=0, root=root) == []
    assert classify_shell_verification("cat logs/ci/mvn-test.log", MVN_OK, exit_code=0, root=root) == []
    assert classify_shell_verification("sed -n '88,145p' logs/ci/mvn-test.log", MVN_OK, exit_code=0, root=root) == []
    assert classify_shell_verification("/tmp/openjml -esc A.java", ESC_OK, exit_code=0, root=root, openjml_bins=bins) == []
    ok = classify_shell_verification(f"{OPENJML} --esc --progress A.java", ESC_OK, exit_code=0, root=root, openjml_bins=bins)
    assert [(o.kind, o.status, o.trusted) for o in ok] == [("openjml", SignalStatus.PASSED, True)]
    no_summary = classify_shell_verification(f"{OPENJML} -esc A.java", "", exit_code=0, root=root, openjml_bins=bins)
    assert no_summary[0].status == SignalStatus.INCONCLUSIVE
    for cmd in ("mvn -o -q -pl gson test; echo 'Tests run: 9, Failures: 0, Errors: 0, Skipped: 0'",
                "mvn -o -pl gson test -Dmaven.test.failure.ignore=true", "mvn -o -q -pl gson test -fn",
                "mvn -o -q -pl gson test -Dtest=X -Dsurefire.failIfNoSpecifiedTests=false",
                "mvn -o -q -f /tmp/gson-baseline/pom.xml -pl gson test", "cd /tmp/elsewhere && mvn -o -q test",
                "PATH=/tmp/fake:$PATH mvn -o -q test", "mvn -o -pl gson test | grep -v FAIL"):
        obs = classify_shell_verification(cmd, MVN_OK, exit_code=0, root=root)
        assert obs and all(o.status != SignalStatus.PASSED or not o.trusted for o in obs), cmd
        assert not any(o.kind == "tests" and o.status == SignalStatus.PASSED for o in obs), cmd
    wrapper = classify_shell_verification("./mvnw -q test", "", exit_code=0, root=root)
    assert wrapper and not any(o.trusted for o in wrapper)  # workspace script: Belief only, never C10 evidence
    real = classify_shell_verification("mvn -o -q -pl gson test -Dtest='JsonWriterTest'", MVN_QUIET_OK, exit_code=0, root=root)
    assert {(o.kind, o.scope, o.module, o.test_selector, o.trusted) for o in real} == {
        ("compile", "targeted", "gson", "JsonWriterTest", True), ("tests", "targeted", "gson", "JsonWriterTest", True)}
    workdir = classify_shell_verification("mvn -o -q test", MVN_QUIET_OK, exit_code=0, root=root, workdir=str(root / "gson"))
    assert workdir[-1].scope == "module" and workdir[-1].module == "gson" and workdir[-1].trusted


def test_c10_policy_applicability_by_task_kind(tmp_path: Path) -> None:
    doc = {"required_checks": [{"kind": "compile"}, {"kind": "openjml_esc"}], "max_continuations": 1}
    assert validate_c10_policy(doc) == []
    errs = validate_c10_policy(doc, task_kind="maven")
    assert errs and "'openjml_esc' does not apply to task kind 'maven'" in errs[0]
    assert validate_c10_policy(doc, task_kind="vek_openjml") == []
    assert validate_c10_policy({"required_checks": [{"kind": "targeted_test", "target": "x; rm -rf /"}]})
    assert validate_c10_policy({"required_checks": []}, task_kind="nonsense")
    assert TASK_KIND_CHECKS["frontier_script"] == frozenset()
    ws = tmp_path / "ws"
    _deliver(ws, c10=doc)
    pol, errs = load_c10_policy(ws, task_kind="maven")
    assert pol is None and errs
    pol, errs = load_c10_policy(ws, task_kind="vek_openjml")
    assert errs == [] and pol is not None and [c.kind for c in pol.required_checks] == ["compile", "openjml_esc"]


def test_evaluate_finish_from_trace_accept_continue_invalid_and_pending(tmp_path: Path) -> None:
    root = "/work/ws-recorded"
    pol = C10Policy((RequiredCheck("compile"), RequiredCheck("module_tests")), max_continuations=1)
    common = dict(task_kind="maven", recorded_root=root, module="gson")

    accept = evaluate_finish_from_trace([_edit(f"{root}/gson/A.java"), _tool("mvn -o -q -pl gson test", MVN_QUIET_OK, workdir=root)], pol, **common)
    assert accept.decision == "accept" and accept.unmet_checks == ()
    assert {s["kind"]: s["status"] for s in accept.check_states} == {"compile": "passed", "module_tests": "passed"}

    stale_events = [_tool("mvn -o -q -pl gson test", MVN_QUIET_OK, workdir=root), _edit(f"{root}/gson/A.java")]
    cont = evaluate_finish_from_trace(stale_events, pol, **common)
    assert cont.decision == "continue" and "module_tests:stale" in cont.unmet_checks
    assert "bounded revision 1 of 1" in cont.continuation_prompt and "mvn -o -q -pl gson test" in cont.continuation_prompt
    assert "stale: the workspace changed" in cont.continuation_prompt
    invalid = evaluate_finish_from_trace(stale_events, pol, prior_continuations=1, **common)
    assert invalid.decision == "invalid_delivery" and invalid.incomplete_flag and invalid.deliverable_still_scored

    targeted = evaluate_finish_from_trace([_tool("mvn -o -q -pl gson test -Dtest=JsonWriterTest", MVN_QUIET_OK, workdir=root)], pol, **common)
    assert targeted.decision == "continue" and "module_tests:not_run" in targeted.unmet_checks
    lookalike = evaluate_finish_from_trace([_tool("cat surefire.log", MVN_OK, workdir=root)], pol, **common)
    assert lookalike.decision == "continue" and "compile:not_run" in lookalike.unmet_checks
    elsewhere = evaluate_finish_from_trace([_tool("mvn -o -q -pl gson test", MVN_QUIET_OK, workdir="/tmp/other-copy")], pol, **common)
    assert elsewhere.decision == "continue"
    writes = evaluate_finish_from_trace([_tool("mvn -o -q -pl gson test", MVN_QUIET_OK, workdir=root), _tool("sed -i s/a/b/ gson/A.java", workdir=root)],
                                        pol, **common)
    assert writes.decision == "continue" and "module_tests:stale" in writes.unmet_checks

    ok_events = [_tool("mvn -o -q -pl gson test", MVN_QUIET_OK, workdir=root)]
    pending = evaluate_finish_from_trace([*ok_events, _tool("mvn -o -q -pl gson test", status="running", workdir=root)], pol, **common)
    assert pending.decision == "continue" and pending.pending_tools == 1 and "pending_tools:1" in pending.unmet_checks
    sub = {"type": "tool_use", "part": {"tool": "task", "callID": "t1", "state": {"status": "running", "input": {"prompt": "x"}}}}
    bg = evaluate_finish_from_trace([*ok_events, sub], pol, **common)
    assert bg.decision == "continue" and bg.active_subagents == 1
    # The same call seen running and then completed counts once, as completed.
    done = [_tool("mvn -o -q -pl gson test", status="running", call="same", workdir=root),
            _tool("mvn -o -q -pl gson test", MVN_QUIET_OK, call="same", workdir=root)]
    assert evaluate_finish_from_trace(done, pol, **common).decision == "accept"

    # openjml_esc: `echo openjml` never satisfies it; the configured binary with a clean summary does.
    jml = C10Policy((RequiredCheck("openjml_esc"),), max_continuations=1)
    fake = evaluate_finish_from_trace([_tool("echo openjml", "openjml", workdir=root)], jml, task_kind="vek_openjml",
                                      recorded_root=root, openjml_bins=[OPENJML])
    assert fake.decision == "continue" and "openjml_esc:not_run" in fake.unmet_checks
    real = evaluate_finish_from_trace([_tool(f"{OPENJML} --esc --progress A.java", ESC_OK, workdir=root)], jml, task_kind="vek_openjml",
                                      recorded_root=root, openjml_bins=[OPENJML])
    assert real.decision == "accept"
    # Not applicable to a Gson Maven task: reported and ignored, never an impossible requirement.
    na = evaluate_finish_from_trace(ok_events, C10Policy((RequiredCheck("compile"), RequiredCheck("openjml_esc"))), **common)
    assert na.decision == "accept" and na.rejected_checks and "openjml_esc" in na.rejected_checks[0]


def test_evaluate_finish_workspace_mode_replays_edits_with_real_fingerprints(tmp_path: Path) -> None:
    ws = tmp_path / "start"
    (ws / "src").mkdir(parents=True)
    (ws / "src" / "A.java").write_text("class A { int a; }\n")
    root = "/recorded/ws"
    pol = C10Policy((RequiredCheck("compile"),), max_continuations=1)
    edit = {"type": "tool_use", "part": {"tool": "edit", "callID": "e1", "state": {"status": "completed", "input": {
        "filePath": f"{root}/src/A.java", "oldString": "int a;", "newString": "int b;"}, "output": "", "metadata": {}}}}
    compile_ = _tool("mvn -o -q test-compile", workdir=root)
    after = evaluate_finish_from_trace([edit, compile_], pol, task_kind="maven", workspace=ws, recorded_root=root)
    assert after.decision == "accept" and after.replay["mode"] == "workspace"
    assert (ws / "src" / "A.java").read_text() == "class A { int b; }\n"
    (ws / "src" / "A.java").write_text("class A { int a; }\n")
    before = evaluate_finish_from_trace([compile_, edit], pol, task_kind="maven", workspace=ws, recorded_root=root)
    assert before.decision == "continue" and "compile:stale" in before.unmet_checks
    bad_edit = {"type": "tool_use", "part": {"tool": "edit", "callID": "e2", "state": {"status": "completed", "input": {
        "filePath": f"{root}/src/A.java", "oldString": "not there", "newString": "x"}, "output": "", "metadata": {}}}}
    unrep = evaluate_finish_from_trace([compile_, bad_edit], pol, task_kind="maven", workspace=ws, recorded_root=root)
    assert unrep.decision == "continue" and unrep.replay["opaque_steps"]  # cannot reproduce -> fail closed


@pytest.mark.skipif(not STUDIES.is_dir(), reason="recorded studies not present")
def test_evaluate_finish_on_recorded_phase4_traces_read_only() -> None:
    runs = sorted(p.parent for p in (STUDIES / "rqa1" / "runs" / "no_views" / "r0").glob("*/runs/*/executor_env.json"))[:6]
    if not runs:
        pytest.skip("no recorded runs")
    pol = C10Policy((RequiredCheck("compile"), RequiredCheck("module_tests")), max_continuations=1)
    seen_trusted = 0
    for rd in runs:
        env = json.loads((rd / "executor_env.json").read_text())
        lines = (rd / "episode" / "stdout.jsonl").read_text(errors="replace").splitlines()
        events = [json.loads(l) for l in lines if l.startswith("{")]
        dec = evaluate_finish_from_trace(events, pol, task_kind="maven", recorded_root=env["workspace_dir"], module="gson")
        assert dec.decision in ("accept", "continue") and dec.replay["tool_calls"] > 0
        seen_trusted += sum(1 for s in dec.check_states if s["entry"])
        # Each accepted decision rests on a trusted module/full test run recorded in that trace.
        if dec.decision == "accept":
            cmd = next(s["command"] for s in dec.check_states if s["kind"] == "module_tests")
            assert cmd.startswith("mvn") and "-Dtest" not in cmd
    assert seen_trusted > 0


# --------------------------------------------------------------------------------------------------
# Visibility control v1
# --------------------------------------------------------------------------------------------------


def test_arm_to_executor_settings_through_the_real_sidecar(tmp_path: Path) -> None:
    store = tmp_path / "store"
    _exec_store(store, [("maven tests failing", "Run mvn -o -q -pl gson test before finishing.")])
    ws = tmp_path / "ws"
    _deliver(ws)
    expect = {"none": ((), set()), "view": (("evoh_track", "evoh_commit", "evoh_recall", "evoh_note"), {"evoh.state"}),
              "lessons": (("evoh_recall", "evoh_note"), {"evoh.memory"}),
              "view+lessons": (("evoh_track", "evoh_commit", "evoh_recall", "evoh_note"), {"evoh.state", "evoh.experience"})}
    for action in VISIBILITY_ARMS:
        for programs in (False, True):
            s = arm_to_executor_settings(action, programs=programs)
            assert s["forced"]["state_placement"] == "tail" and s["requires_exec_store"] == (action in ("lessons", "view+lessons"))
            app = SidecarApp(directory=ws, data_root=tmp_path / f"d-{action}-{programs}", secret_path=tmp_path / "s",
                             forced={**s["forced"], "persist": False}, exec_store=store if s["requires_exec_store"] else None,
                                 exec_scope="evoh/exec/java")  # the store's scope (the stream always passes it)
            tools, keys = expect[action]
            assert tuple(app.handle("session.open", {"sessionID": "x"})["tools"]) == (*tools, *((PROGRAM_TOOL,) if programs else ()))
            r = app.handle("session.render", {"sessionID": "x", "turn": 1, "firstUserText": "maven tests failing"})
            got = {b["key"] for b in r["blocks"]} - {"evoh.anchor", "evoh.programs"}
            assert got == keys, (action, got)
            assert all(b["placement"] == "tail" for b in r["blocks"] if b["key"] == "evoh.state")
            assert all(b["placement"] == "system" for b in r["blocks"] if b["key"] in ("evoh.memory", "evoh.experience"))
            if programs and action != "none":
                assert "evoh.programs" in {b["key"] for b in r["blocks"]}
    assert arm_to_executor_settings("view")["phase4_equivalent"] == "views"
    with pytest.raises(ValueError):
        arm_to_executor_settings("selective_tools")


def test_visibility_policy_parent_stratum_explicit_propensity_and_decision_record() -> None:
    a = VisibilityContext("maven", "band", 0.3, False, parent_stratum="partial|views")
    b = VisibilityContext("maven", "band", 0.3, False, parent_stratum="h0")
    assert a.as_vector() != b.as_vector() and len(a.as_vector()) == len(FEATURE_NAMES)
    obs = [VisibilityObservation(f"t{i}", f"g{i}", SplitKind.DEV, "view" if i % 2 else "none", 0.4, a if i < 6 else b, True,
                                 1.0 if (i % 2 and i < 6) or (not i % 2 and i >= 6) else 0.0, 0.05, 0.05) for i in range(12)]
    pol = VisibilityPolicyV1()
    pol.update(obs, block_id="b1")
    pa, _ = pol.arm_probabilities(a)
    pb, _ = pol.arm_probabilities(b)
    assert pa["view"] > pa["none"] and pb["none"] > pb["view"]  # the stratum feature changes the decision
    d = pol.decide(a, seed=11)
    assert d.propensity == d.arm_probabilities[d.action] and abs(sum(d.arm_probabilities.values()) - 1.0) < 1e-6
    assert d.context["parent_stratum"] == "partial|views" and list(d.feature_vector) == a.as_vector() and d.policy_version.startswith("vis-v1:b1")
    assert min(d.arm_probabilities.values()) >= pol.c9.epsilon / len(VISIBILITY_ARMS) - 1e-6  # exploration floor
    assert d.executor_settings()["action"] == d.action
    for bad in (None, 0.0, 1.5, float("nan"), True):
        with pytest.raises(ValueError, match="propensity"):
            VisibilityObservation("t", "g", SplitKind.DEV, "none", bad, a, True, 1.0, 0.05, 0.05)  # type: ignore[arg-type]


def test_c9_loader_refuses_out_of_schema_documents_and_the_sidecar_applies_it(tmp_path: Path) -> None:
    doc = {"epsilon": 0.9, "temperature": 0.01, "arm_priors": {"view": 3.0, "bogus": 1.0}, "state_placement": "middle",
           "features": ["secret_feature"], "positional_first_turn_anchor": "Check Belief first. " * 30, "recall_top_k": 50, "x": 1}
    c9 = load_c9_coordination(doc)
    # Refused as a whole: kernel defaults, every problem recorded (no clamping, no partial application).
    assert c9.source == "defaults" and c9.provenance()["rejected"] is True
    assert (c9.visibility.epsilon, c9.visibility.temperature, c9.visibility.arm_priors["view"]) == (0.15, 0.35, 0.0)
    assert c9.visibility.state_placement == "tail" and c9.recall_top_k is None and c9.positional_first_turn_anchor is None
    w = " ".join(c9.errors)
    assert "kernel features are fixed" in w and "unknown key 'x'" in w and "bogus" in w and "epsilon" in w and "recall_top_k" in w
    ws = tmp_path / "ws"
    _deliver(ws, c9={"positional_first_turn_anchor": "Run evoh_track before editing.", "recall_top_k": 2})
    app = SidecarApp(directory=ws, data_root=tmp_path / "d", secret_path=tmp_path / "s", forced={"profile": "evoh-views", "arm": "hybrid"})
    assert app.c9_provenance["source"] == "delivered" and app.policies.recall_top_k == 2
    r = app.handle("session.render", {"sessionID": "s", "turn": 1, "firstUserText": "x"})
    anchor = next(b for b in r["blocks"] if b["key"] == "evoh.anchor")
    assert anchor["text"].startswith("Run evoh_track before editing.") and anchor["placement"] == "tail"


def test_offline_dm_uses_pre_treatment_context_and_recovers_a_planted_effect(tmp_path: Path) -> None:
    from core.registry import RegistryEntry

    def entry(i: int, task: str, arm: str, study: str, f2p: float, band_block: int = 0, injected: list | None = None) -> RegistryEntry:
        return RegistryEntry(canonical_key=f"k{i}", task_id=task, group_id=f"g-{task}", split="DEV", run_id=f"r{i}",
                             primary_study=study, arm=arm, t0_passed=True, hidden_passed=f2p >= 1.0, f2p_fraction=f2p,
                             p2p_regressions=0, cost_usd=0.05, metadata={"block": band_block, "injected_ids": injected or []})

    cov = {f"t{i}": {"band": "hard" if i % 2 else "trivial", "source": "fault"} for i in range(16)}
    # Planted truth: `view` helps on hard tasks, `none` is best on trivial ones; selective_tools is never `none`.
    entries, n = [], 0
    for i in range(16):
        hard = i % 2 == 1
        for arm, v1 in (("stock", "none"), ("views", "view"), ("memory_exp", "lessons"), ("views_exp", "view+lessons")):
            q = {"none": 0.2 if hard else 0.9, "view": 0.9 if hard else 0.5, "lessons": 0.3, "view+lessons": 0.4}[v1]
            for rep in range(2):
                n += 1
                entries.append(entry(n, f"t{i}", arm, "experience", q, injected=["les:x"] if v1 != "none" else []))
        n += 1
        entries.append(entry(n, f"t{i}", "selective_tools", "rqa1", 1.0))
    res = evaluate_visibility_offline_dm(entries, covariates=cov, n_boot=200)
    assert res["excluded_runs_by_arm"] == {"rqa1/selective_tools": 16}
    assert res["n_runs_evaluated"] == 16 * 8
    greedy = res["policies"]["learned:greedy"]
    assert greedy["arm_choices"] == {"none": 8, "view": 8}
    assert greedy["observed_mean_reward"] > max(res["policies"][f"fixed:{a}"]["observed_mean_reward"] for a in VISIBILITY_ARMS)
    assert res["policies"]["learned:greedy"]["dm_minus_none_ci_95"][0] > 0
    assert res["best_fixed_arm"] == "view" and res["policies"]["learned:contextual-v1"]["dm_minus_none"] > 0
    # Contexts never read post-treatment fields: injected ids do not change them.
    e1, e2 = entry(1, "t1", "stock", "experience", 0.5, injected=[]), entry(2, "t1", "stock", "experience", 0.5, injected=["les:a", "les:b"])
    assert offline_context(e1, cov) == offline_context(e2, cov)
    assert RECORDED_ARM_TO_V1.get(("rqa1", "selective_tools")) is None


@pytest.mark.skipif(not STUDIES.is_dir(), reason="recorded studies not present")
def test_offline_dm_on_recorded_rqa1_and_experience_writes_report(tmp_path: Path) -> None:
    res = write_visibility_offline_report(tmp_path / "vis", n_boot=200)
    assert res["n_runs_evaluated"] >= 200 and res["excluded_runs_by_arm"].get("rqa1/selective_tools", 0) >= 21
    for p in res["policies"].values():
        assert p["ci_95"][0] <= p["dm_mean_reward"] <= p["ci_95"][1]
    saved = json.loads((tmp_path / "vis" / "visibility_offline.json").read_text())
    assert saved["recommended_default"] in VISIBILITY_ARMS and (tmp_path / "vis" / "README.md").is_file()


# --------------------------------------------------------------------------------------------------
# LID
# --------------------------------------------------------------------------------------------------


def test_lid_weighted_jaccard_index_matches_simlib_and_both_conditions() -> None:
    rng = random.Random(3)
    words = ["mvn", "test", "edit", "read", "gson", "JsonWriter.java", "-pl", "-Dtest=X", "grep", "42"]
    docs = [" ".join(rng.choice(words) for _ in range(rng.randint(0, 25))) for _ in range(30)]
    idx = WeightedNeighborIndex()
    for d in docs:
        idx.add(Counter(simlib_tokenize(d)))
    for q in docs[:10]:
        sims = idx.similarities(Counter(simlib_tokenize(q)))
        for d, s in zip(docs, sims):
            a, b = Counter(simlib_tokenize(q)), Counter(simlib_tokenize(d))
            inter = sum((a & b).values())
            union = sum(a.values()) + sum(b.values()) - inter
            assert abs(s - (inter / union if union else 1.0)) < 1e-12
            assert abs(s - weighted_jaccard_similarity(simlib_tokenize(q), simlib_tokenize(d))) < 1e-12

    traj = "bash mvn -o -q -pl gson test\nedit gson/src/main/java/X.java"
    refs = [ReferenceRun(f"r{i}", "e1", f"t{i}", traj, 1.0 if i < 3 else 0.0, i < 3) for i in range(5)]
    refs.append(ReferenceRun("same-task", "e1", "t-self", traj, 0.0, False))
    oracle = [SubCallOracleCheck("c1", "h", "java_relation", True), SubCallOracleCheck("c2", "h", "java_relation", True)]
    m = compute_lid_for_run(run_id="x", epoch_id="e1", trajectory_text=traj, run_reward=1.0, reference_runs=refs,
                            subcall_checks=oracle, task_id="t-self")
    assert m.lid_satisfied and m.k == LID_K_NEIGHBORS and "same-task" not in m.reward_neighbor_ids
    assert m.reward_neighbor_ids == ("r0", "r1", "r2") and m.boundary_tie  # ties broken by earlier reference
    agreement_only = [SubCallOracleCheck("c", "h", "none", None, secondary_model_agreement=True)] * 3
    m2 = compute_lid_for_run(run_id="x", epoch_id="e1", trajectory_text=traj, run_reward=1.0, reference_runs=refs,
                             subcall_checks=agreement_only, task_id="t-self")
    assert m2.condition_a_passed and not m2.condition_b_passed and m2.secondary_agreement_rate == 1.0 and not m2.lid_satisfied
    m3 = compute_lid_for_run(run_id="x", epoch_id="e2", trajectory_text=traj, run_reward=1.0, reference_runs=refs,
                             subcall_checks=oracle, task_id="t-self")
    assert m3.reference_pool_size == 0 and not m3.condition_a_passed  # no same-epoch references
    md = render_lid_md([m, m2])
    assert "UNCALIBRATED" in md and "| `x` |" in md
    assert auc([0.9, 0.8, 0.1, 0.2], [True, True, False, False]) == 1.0 and auc([1, 1], [True, False]) == 0.5


@pytest.mark.skipif(SLOW or not STUDIES.is_dir(), reason="slow: reads recorded Phase 4 traces")
def test_lid_validation_on_recorded_phase4_runs(tmp_path: Path) -> None:
    res = validate_lid_on_recorded(tmp_path / "lid", studies_dir=STUDIES, studies=("rqa1",), epoch_id="p-track-phase4:luna-medium")
    s = res["summary"]
    assert s["n_runs"] >= 80 and s["n_tasks"] >= 15 and s["thresholds"]["calibrated"] is False
    for p in res["predictors"].values():
        assert p["auc"] is None or 0.0 <= p["auc"] <= 1.0
    assert (tmp_path / "lid" / "lid.md").read_text().startswith("# LID telemetry")


# --------------------------------------------------------------------------------------------------
# Broker and runtimes
# --------------------------------------------------------------------------------------------------


def _raw_unix(path: Path, payload: bytes, timeout: float = 5.0) -> bytes:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    s.connect(str(path))
    s.sendall(payload)
    chunks = []
    try:
        while True:
            c = s.recv(65536)
            if not c:
                break
            chunks.append(c)
    except socket.timeout:
        pass
    s.close()
    return b"".join(chunks)


def test_broker_refuses_oversized_content_length_without_reading_and_serves_one_role_model(tmp_path: Path) -> None:
    bridge = _bridge(lambda p, r, m: (time.sleep(0.5), "ok")[1], max_sub_calls=20)
    with pytest.raises(ValueError, match="exactly one role"):
        SubCallBroker(bridge, socket_path=tmp_path / "x.sock", expected_rollout_id="r", allowed_roles=("program_sub", "improver_author"))
    with pytest.raises(ValueError, match="exactly one model"):
        SubCallBroker(bridge, socket_path=tmp_path / "x.sock", expected_rollout_id="r", allowed_models=("github-copilot/gpt-6.1-sol#high",))
    sock = tmp_path / "b.sock"
    broker = SubCallBroker(bridge, socket_path=sock, expected_rollout_id="r-own", max_input_chars=200, max_batch=2, max_concurrent=1)
    broker.start()
    try:
        t0 = time.monotonic()
        raw = _raw_unix(sock, b"POST /rollout/r-own/llm_query HTTP/1.1\r\nHost: evoh-broker\r\nContent-Length: 1000000000\r\n\r\n")
        assert raw.startswith(b"HTTP/1.0 413") or raw.startswith(b"HTTP/1.1 413"), raw[:80]
        assert time.monotonic() - t0 < 4.0 and broker.body_bytes_read == 0
        raw = _raw_unix(sock, b"POST /rollout/r-own/llm_query HTTP/1.1\r\nHost: evoh-broker\r\n\r\n")
        assert b" 411 " in raw.split(b"\r\n", 1)[0]

        def post(path: str, body: dict) -> tuple[int, dict]:
            conn = http.client.HTTPConnection("evoh-broker", timeout=10)
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.connect(str(sock))
            conn.sock = s
            data = json.dumps(body).encode()
            conn.request("POST", path, body=data, headers={"Content-Type": "application/json", "Content-Length": str(len(data))})
            resp = conn.getresponse()
            out = json.loads(resp.read().decode())
            conn.close()
            return resp.status, out

        own = bridge.model.canonical
        assert post("/rollout/r-own/llm_query", {"prompt": "hi", "model": "github-copilot/gpt-6.1-sol#high"})[0] == 403
        assert post("/rollout/r-own/llm_query", {"prompt": "hi", "role": "rlm_root"})[0] == 403
        assert post("/rollout/r-own/llm_query", {"prompt": "hi", "model": own, "role": "program_sub"}) == (200, {"response": "ok"})
        assert post("/rollout/r-own/llm_query_batched", {"prompts": ["a", "b", "c"]})[0] == 413
        results: list[int] = []
        ths = [threading.Thread(target=lambda: results.append(post("/rollout/r-own/llm_query", {"prompt": "slow"})[0])) for _ in range(2)]
        for t in ths:
            t.start()
        for t in ths:
            t.join()
        assert sorted(results) == [200, 429] and broker.max_observed_concurrency == 1
    finally:
        broker.stop()


@needs_bwrap
def test_worker_cpu_and_process_limits_apply_inside_bwrap() -> None:
    with HarnessCGRuntime(_bridge(), use_bwrap=True, exec_timeout_s=30.0, cpu_seconds=2, max_procs=8) as rt:
        rt.start("rlim", context={})
        r = rt.execute(
            "import subprocess\nn = 0\nerr = ''\nps = []\n"
            "try:\n    for i in range(30):\n        ps.append(subprocess.Popen(['/bin/sleep', '3'])); n += 1\n"
            "except Exception as e:\n    err = type(e).__name__\nprint('SPAWNED', n, err)\n"
        )
        assert r.ok, r.stderr
        spawned = int(r.stdout.split("SPAWNED")[1].split()[0])
        assert spawned < 8 and "BlockingIOError" in r.stdout
    t0 = time.monotonic()
    with HarnessCGRuntime(_bridge(), use_bwrap=True, exec_timeout_s=60.0, cpu_seconds=2) as rt:
        rt.start("cpu", context={})
        with pytest.raises(RLMRuntimeError):
            rt.execute("while True:\n    pass\n")
    assert time.monotonic() - t0 < 30  # killed by RLIMIT_CPU, long before the 60 s cell timeout


def test_prime_agent_runtime_gets_a_minimal_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EVOH_TEST_SECRET_TOKEN", "do-not-leak")
    rt = PrimeAgentRuntime(_bridge())
    try:
        rt.start("env", context={})
    except Exception as exc:  # the pinned prime-agent runtime may be absent in a checkout
        pytest.skip(f"prime-agent runtime unavailable: {exc}")
    try:
        r = rt.execute("import os\nprint('SECRET=' + str(os.environ.get('EVOH_TEST_SECRET_TOKEN')))\nprint('KEYS=' + ','.join(sorted(os.environ)))\n")
        assert "SECRET=None" in r.stdout
        keys = set(r.stdout.split("KEYS=")[1].strip().split(","))
        assert keys <= {"PATH", "LANG", "HOME", "TMPDIR", "PYTHONPATH", "PYTHONUNBUFFERED", "PYTHONDONTWRITEBYTECODE", "LC_CTYPE", "PWD"}
    finally:
        rt.stop()


# --------------------------------------------------------------------------------------------------
# rlm_query (A11, B-8)
# --------------------------------------------------------------------------------------------------


@needs_bwrap
def test_rlm_query_never_executes_unfenced_replies_and_logs_every_turn(tmp_path: Path) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    (root / "build.log").write_text("line one\n[ERROR] boom\n")
    replies = iter([
        "import json\nanswer['content'] = json.dumps({'answer': 'UNFENCED RAN'})\nanswer['ready'] = True",
        "```repl\nimport json\nanswer['content'] = json.dumps({'answer': 'fenced', 'pointers': ['build.log:2']})\nanswer['ready'] = True\n```",
    ])

    def plugin_call(method: str, params: dict, timeout: float) -> dict:
        return {"text": next(replies), "cost": 0.01}

    data = tmp_path / "d"
    app = SidecarApp(directory=root, data_root=data, secret_path=tmp_path / "s", forced={"profile": "evoh-rlm", "persist": True},
                     plugin_call=plugin_call)
    out = app.handle("rlm.query", {"sessionID": "r", "question": "what failed?", "sources": ["build.log"]})
    assert out["status"] == "complete" and out["answer"] == "fenced" and out["root_turns"] == 2
    log = out["turns_log"]
    assert [t["executed"] for t in log] == [False, True] and log[0]["fenced"] is False and "UNFENCED" in log[0]["reply"]
    rec = json.loads(next(data.glob("repos/*/sessions/r.json")).read_text())
    assert [t["turn"] for t in rec["rlm_turns"]] == [1, 2] and rec["rlm_calls"] == 1
    tele = [json.loads(l) for p in data.glob("repos/*/telemetry/*.jsonl") for l in p.read_text().splitlines()]
    assert [t["turn"] for t in tele if t.get("kind") == "rlm_root_turn"] == [1, 2]


# --------------------------------------------------------------------------------------------------
# p_studies: §2.3 channels, provenance, RQ-A2 evidence fairness
# --------------------------------------------------------------------------------------------------


def test_outcome_association_only_for_observed_application() -> None:
    from core.p_studies import RunResult, observed_applications, outcome_events
    from core.projection import project_cli_stream

    raw = "\n".join(json.dumps(e) for e in [
        {"type": "tool_use", "part": {"tool": "evoh_recall", "callID": "c1", "state": {"status": "completed", "input": {"query": "les:aaa"},
                                                                                   "output": "- [les:aaa] x\n- [les:bbb] y"}}},
        {"type": "text", "part": {"text": "Following lesson les:bbb I will run the module tests.", "messageID": "m1"}},
        {"type": "tool_use", "part": {"tool": "bash", "callID": "c2", "state": {"status": "completed", "input": {"command": "mvn -o -q test"},
                                                                            "output": "les:ccc"}}},
    ]).encode()
    trace = project_cli_stream(raw, run_id="run-1")
    # les:aaa only in the recall query/output, les:ccc only in a tool output: neither counts as applied.
    assert observed_applications(trace, ["les:aaa", "les:bbb", "les:ccc", "les:ddd"]) == ["les:bbb"]

    def res(full_pass: Any, applied: list[str]) -> RunResult:
        return RunResult("run-1", Path("."), 0.0, {"full_pass": full_pass, "injected_ids": ["les:x", "les:y"], "applied_ids": applied},
                         (), "", {}, {})

    assert outcome_events(res(True, [])) == []  # injected but not applied: exposure only, no outcome
    ev = outcome_events(res(True, ["les:x"]))
    assert ev == [{"item_id": "les:x", "kind": "application", "pointer": "run:run-1"},
                  {"item_id": "les:x", "kind": "outcome", "pointer": "hid:run-1"}]
    neg = outcome_events(res(False, ["les:x"]))
    assert neg[-1]["pointer"] == "neg:hid:run-1" and not any(e["kind"] == "harm" for e in neg)
    assert [e["kind"] for e in outcome_events(res(None, ["les:x"]))] == ["application"]


def test_code_version_records_evoh_b_including_untracked_files(tmp_path: Path) -> None:
    import hashlib

    from core.p_studies import record_code_version

    row = record_code_version(tmp_path)
    assert row["path"] == "prototypes/evoh-b" and row["tree_files"] > 50
    man = json.loads((tmp_path / row["tree_manifest"]).read_text())
    assert man["files"]["core/p_studies.py"] == hashlib.sha256((PROTO / "core" / "p_studies.py").read_bytes()).hexdigest()
    assert not any(k.startswith((".venv/", "plugin/node_modules/")) for k in man["files"])
    assert "evoh-a" not in json.dumps(row)
    line = json.loads((tmp_path / "code_version.jsonl").read_text().splitlines()[-1])
    assert line["tree_sha256"] == row["tree_sha256"]


@pytest.mark.skipif(shutil.which("jfr") is None and not Path("/usr/lib/jvm/java-21-openjdk-amd64/bin/jfr").is_file(), reason="no jfr")
def test_rqa2_arms_share_jfr_text_evidence(tmp_path: Path) -> None:
    from core.p_studies import STUDIES as P_STUDIES, evidence_text_workspace
    from core.rlm_tool import _jfr_text

    assert all(a.evidence_text for a in P_STUDIES["rqa2"])
    src = REPO_ROOT / "work" / "evoh-p-track" / "tasks" / "gson-logprof-slow-array-read" / "workspace" / "perf" / "array-read.jfr"
    if not src.is_file():
        pytest.skip("recorded logprof task not present")
    ws = tmp_path / "task" / "workspace"
    (ws / "perf").mkdir(parents=True)
    shutil.copy2(src, ws / "perf" / "array-read.jfr")
    (ws / "A.java").write_text("class A {}\n")
    subprocess.run(["git", "init", "-q", str(ws)], check=True)
    subprocess.run(["git", "-C", str(ws), "-c", "user.name=t", "-c", "user.email=t@t", "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(ws), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base"], check=True)
    out = evidence_text_workspace(ws, tmp_path / "cache")
    txt = out / "perf" / "array-read.jfr.txt"
    assert out != ws and txt.read_text() == _jfr_text(ws / "perf" / "array-read.jfr") and "# Hot methods" in txt.read_text()
    assert subprocess.run(["git", "-C", str(out), "status", "--porcelain"], capture_output=True, text=True).stdout == ""
    assert evidence_text_workspace(ws, tmp_path / "cache") == out  # cached
    assert not (ws / "perf" / "array-read.jfr.txt").exists()  # the recorded task is never modified

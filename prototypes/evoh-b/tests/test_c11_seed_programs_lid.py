"""P3 C11 readiness for the LID evaluation (`work/evoh-b/lid-eval/README.md`): the three new seed programs with
deterministic ground-truth oracles, seed programs as inheritable tree components (H0p), and the locality ablation.

Critical properties, each checked below (and failing on the code before P3):

- C1 Accuracy, not agreement (D-7 b): every sub-call row compares the model's answer, parsed by the kernel from the
  reply the broker dispatched, with a ground-truth label the kernel computes from the input and the workspace. A row
  carries program name and content hash, check kind, verdict, label, answer, input digest and size, and locality.
- C2 Gating: an answer with a claim or pointer the kernel cannot re-derive never reaches the executor; it becomes an
  abstention listing the rejected pointers.
- C3 Independence: the kernel parses the input it loaded itself (log, message, profile) and the workspace with its own
  parsers; on the fixtures the programs' parsers agree with it (a differential check).
- C4 Locality: `unbounded` sends the whole file or log with the identical question and system prompt, under a
  declared larger bound that the same broker enforces and the sidecar does not truncate; `bounded` keeps the old prompts.
- C5 H0p: with `start_tree = "h0p"` the main arm starts from the seed tree wherever it would start from H0; the programs
  are delivered from the tree, survive genericity screening unchanged and are inherited. The default (`h0`), the
  other arms and the stream identity of existing streams are unchanged.
- C6 `--seed-programs` keeps its single qualification seed and its sub-call envelope.

Zero provider spend: every sub-model reply is scripted. Real Bubblewrap sandboxes and a copy of a recorded Gson DEV
workspace (`gson-56283e3343`) are used wherever they exist.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
from typing import Any, Callable

import pytest

import core.evoh_b_cli as CLI
from core import harness_tree as HT
from core.archive import derive_generic_candidate, validate_generic_candidate_tree
from core.config import DEFAULT_SECTIONS, ConfigError, load_config, resolve_config
from core.ledger import BudgetLedger, ObservableUnits
from core.lid_telemetry import subcall_checks_from_program_calls
from core.programs import (
    KERNEL_ORACLES,
    QUALIFICATION_SEED_PROGRAMS,
    SEED_PROGRAM_NAMES,
    SEED_PROGRAMS_DIR,
    UNBOUNDED_MAX_INPUT_CHARS,
    OracleEvidence,
    ProgramRuntime,
    ProgramSpec,
    collect_java_sources,
    failing_tests_context,
    java_source_index,
    load_delivered_programs,
    load_program_artifacts,
    load_program_from_tree,
    locality_input_bound,
    oracle_build_log_triage,
    oracle_diagnostic_fields,
    oracle_java_entry_point,
    oracle_profile_hotspot,
    parse_build_log,
    parse_program_contract,
    program_limits_in_tree,
    program_log_text,
    run_program_contract_tests,
    seed_program_tree,
    validate_program_source,
    validate_program_tree,
)
from core.registry import REPO_ROOT
from core.rlm_runtime import GatewaySubCallBridge
from core.sidecar import SidecarApp, plan_subcall_envelope
from tests.test_b_design_conformance import TASK_A, TASK_B, FakeLauncher, _bundle, _runner, _staged, _stream, _tasks, needs_tasks

GSON_WS = REPO_ROOT / "work" / "evoh-a-pilot" / "tasks" / "gson-56283e3343" / "workspace"
needs_bwrap = pytest.mark.skipif(shutil.which("bwrap") is None, reason="bwrap not installed")
NEW_PROGRAMS = ("triage_build_log", "decode_diagnostic", "profile_hotspots")
NEW_ORACLES = {"triage_build_log": "build_log_triage", "decode_diagnostic": "diagnostic_fields",
               "profile_hotspots": "profile_hotspot"}
SPG = "gson/src/main/java/com/google/gson"
TPG = "gson/src/test/java/com/google/gson"
JW = f"{SPG}/stream/JsonWriter.java"

# A Surefire 3 run with two failures and a Surefire 2 timeout, between Maven noise (the formats of the recorded DEV runs).
LOG_TESTS = """[INFO] Scanning for projects...
[INFO] -------------------------------------------------------
[INFO]  T E S T S
[INFO] -------------------------------------------------------
[INFO] Running com.google.gson.JsonStreamParserTest
[ERROR] Tests run: 8, Failures: 0, Errors: 1, Skipped: 0, Time elapsed: 0.012 s <<< FAILURE! -- in com.google.gson.JsonStreamParserTest
[ERROR] com.google.gson.JsonStreamParserTest.testMalformedInput -- Time elapsed: 0.003 s <<< ERROR!
com.google.gson.JsonIOException: java.io.IOException: stream closed
\tat com.google.gson.JsonStreamParser.hasNext(JsonStreamParser.java:110)
\tat com.google.gson.JsonStreamParserTest.testMalformedInput(JsonStreamParserTest.java:100)
\tat java.base/java.lang.reflect.Method.invoke(Method.java:580)
Caused by: java.io.IOException: stream closed
\tat com.google.gson.JsonStreamParserTest.testMalformedInput(JsonStreamParserTest.java:99)
\t... 1 more

[INFO] Running com.google.gson.JsonPrimitiveTest
[ERROR] Tests run: 30, Failures: 1, Errors: 0, Skipped: 0, Time elapsed: 0.02 s <<< FAILURE! -- in com.google.gson.JsonPrimitiveTest
[ERROR] com.google.gson.JsonPrimitiveTest.testBoolean -- Time elapsed: 0.001 s <<< FAILURE!
java.lang.AssertionError: expected:<true> but was:<false>
\tat org.junit.Assert.fail(Assert.java:89)
\tat com.google.gson.JsonPrimitiveTest.testBoolean(JsonPrimitiveTest.java:50)

[INFO] Running com.google.gson.JsonArrayTest
testRemove(com.google.gson.JsonArrayTest)  Time elapsed: 0.102 sec  <<< ERROR!
org.junit.runners.model.TestTimedOutException: test timed out after 100 milliseconds
\tat com.google.gson.JsonArray.add(JsonArray.java:129)
\tat com.google.gson.JsonArrayTest.testRemove(JsonArrayTest.java:60)

[ERROR] Failures:
[ERROR]   JsonPrimitiveTest.testBoolean:50 expected:<true> but was:<false>
[ERROR] Errors:
[ERROR]   JsonStreamParserTest.testMalformedInput:100 » JsonIO java.io.IOException: stream closed
[ERROR] Tests run: 4708, Failures: 1, Errors: 2, Skipped: 23
[ERROR] Failed to execute goal org.apache.maven.plugins:maven-surefire-plugin:3.6.1:test (default-test) on project gson: There are test failures.
"""
# Maven prints each compiler error twice (the COMPILATION ERROR section, then the goal failure).
LOG_COMPILE = """[ERROR] COMPILATION ERROR :
[INFO] -------------------------------------------------------------
[ERROR] /tmp/evoh-ws/x/w1/gson/src/test/java/com/google/gson/JsonPrimitiveTest.java:[30,8] cannot find symbol
  symbol:   class JsonReader
  location: class com.google.gson.JsonPrimitiveTest
[ERROR] /tmp/evoh-ws/x/w1/gson/src/main/java/com/google/gson/JsonArray.java:[127,14] incompatible types: java.lang.String cannot be converted to int
[INFO] 2 errors
[INFO] -------------------------------------------------------------
[ERROR] Failed to execute goal org.apache.maven.plugins:maven-compiler-plugin:3.16.0:testCompile (default-testCompile) on project gson: Compilation failure: Compilation failure:
[ERROR] /tmp/evoh-ws/x/w1/gson/src/test/java/com/google/gson/JsonPrimitiveTest.java:[30,8] cannot find symbol
[ERROR]   symbol:   class JsonReader
[ERROR]   location: class com.google.gson.JsonPrimitiveTest
[ERROR] /tmp/evoh-ws/x/w1/gson/src/main/java/com/google/gson/JsonArray.java:[127,14] incompatible types: java.lang.String cannot be converted to int
[ERROR] -> [Help 1]
"""
# Hand-written ground truth (independent of both parsers): category and fault site (here the first production frame)
# per failure.
TRIAGE_TRUTH = {
    "com.google.gson.JsonStreamParserTest#testMalformedInput": ("EXCEPTION", "JsonStreamParser.hasNext"),
    "com.google.gson.JsonPrimitiveTest#testBoolean": ("ASSERTION_FAILURE", "NONE"),
    "com.google.gson.JsonArrayTest#testRemove": ("TIMEOUT", "JsonArray.add"),
}
ASSERTION_MSG = ("java.lang.AssertionError: expected:<true> but was:<false>\n\tat org.junit.Assert.fail(Assert.java:89)\n"
                 "\tat com.google.gson.JsonPrimitiveTest.testBoolean(JsonPrimitiveTest.java:50)\n")
SYMBOL_MSG = ("[ERROR] /work/ws/gson/src/test/java/com/google/gson/JsonPrimitiveTest.java:[30,8] cannot find symbol\n"
              "  symbol:   class JsonReader\n  location: class com.google.gson.JsonPrimitiveTest\n")
TRUTH_MSG = ("value of: element.getAsBoolean()\nexpected: true\nbut was : false\n"
             "\tat com.google.gson.JsonArray.add(JsonArray.java:129)\n\tat com.google.gson.JsonArrayTest.testRemove(JsonArrayTest.java:60)\n")
# Execution-sample stacks (the kernel's JFR conversion format): JsonArray.add(JsonElement) is declared at line 125.
PROFILE = ("# evoh-stacks: jdk.ExecutionSample, 167 samples, 4 distinct stacks, top frame first\n"
           "120\tjava.util.ArrayList.add(Object) line: 496 <- com.google.gson.JsonArray.add(JsonElement) line: 129"
           " <- com.google.gson.stream.JsonWriter.value(long) line: 617\n"
           "30\tjava.util.Arrays.copyOf(Object[], int) line: 3482 <- com.google.gson.JsonArray.add(JsonElement) line: 129\n"
           "12\tjava.lang.Long.toString(long) line: 500 <- com.google.gson.stream.JsonWriter.value(long) line: 617\n"
           "5\tcom.google.gson.stream.JsonWriter.close() line: 720\n")
PROFILE_TRUTH = {"com.google.gson.JsonArray.add(JsonElement)": 125, "com.google.gson.stream.JsonWriter.value(long)": 614,
                 "com.google.gson.stream.JsonWriter.close()": 719}


@pytest.fixture(scope="module")
def gson_ws(tmp_path_factory: pytest.TempPathFactory) -> Path:
    if not GSON_WS.is_dir():
        pytest.skip("recorded Gson workspace not extracted")
    dest = tmp_path_factory.mktemp("gson-p3") / "workspace"
    shutil.copytree(GSON_WS, dest, ignore=shutil.ignore_patterns(".git", "target"))
    return dest


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:16]


def _spec(name: str) -> ProgramSpec:
    return load_program_from_tree(seed_program_tree(), name)


def _bridge(handler: Callable[[str], str], seen: list[str] | None = None, *, max_sub_calls: int = 50) -> GatewaySubCallBridge:
    def call(prompt: str, role: str, model: Any) -> str:
        if seen is not None:
            seen.append(prompt)
        return handler(prompt)

    return GatewaySubCallBridge(
        ledger=BudgetLedger(ObservableUnits(requests=500, max_output_tokens=10**8, wall_seconds=10**7)),
        model=resolve_config().role("program_sub"), role="program_sub", task_id="t", max_sub_calls=max_sub_calls,
        custom_handler=call)


def _direct(spec: ProgramSpec, args: dict[str, Any], ws: Path, reply: Callable[[str], str], *,
            locality: str = "bounded") -> tuple[dict[str, Any], OracleEvidence]:
    """Run a program's `run` in-process (no sandbox) with the context the runtime builds, and the evidence the runtime
    would hand the oracle (every prompt dispatched and answered). For differential checks of program vs kernel."""
    contract = spec.contract
    assert contract is not None
    sources = set(contract.context_sources.split("+"))
    files, _ = collect_java_sources(ws, include_tests="test" in sources)
    prompts: list[str] = []
    replies: list[str] = []

    def llm_query(prompt: str, *_a: Any, **_k: Any) -> str:
        prompts.append(prompt)
        replies.append(reply(prompt))
        return replies[-1]

    ns: dict[str, Any] = {"llm_query_batched": lambda ps, *_a, **_k: [llm_query(p) for p in ps]}
    exec(compile(spec.program_py, spec.name, "exec"), ns)  # noqa: S102 - the seed program, trusted in tests
    artifacts = load_program_artifacts(spec, args, ws)
    index = java_source_index(ws)
    failing = (failing_tests_context(program_log_text(args, artifacts), ws, index=index, locality=locality)
               if "failing_tests" in sources else {})
    context = {"args": dict(args), "files": files, "limits": contract.limits.to_dict(), "locality": locality,
               "input_bound_chars": locality_input_bound(contract.limits, locality), "index": index,
               "artifacts": artifacts, **({"failing_tests": failing} if "failing_tests" in sources else {})}
    out = ns["run"](dict(args), context, llm_query)
    ev = OracleEvidence(program_name=spec.name, locality=locality, artifacts=artifacts,
                        subcall_inputs=tuple({"call": i, "digest": _digest(p), "chars": len(p)} for i, p in enumerate(prompts)),
                        host_calls=tuple({"digest": _digest(p), "chars": len(p), "response": r, "error": "", "outcome": "answered"}
                                         for p, r in zip(prompts, replies)),
                        prompts={_digest(p): p for p in prompts}, failing_tests=failing, main_files=files)
    return out, ev


def _triage_reply(right: bool = True) -> Callable[[str], str]:
    def reply(prompt: str) -> str:
        key = re.search(r"Answer for the failure (\S+)\.$", prompt).group(1)  # type: ignore[union-attr]
        cat, frame = TRIAGE_TRUTH.get(key, ("COMPILE_ERROR", "NONE")) if right else ("OTHER", "Assert.fail")
        return f"CATEGORY: {cat}\nFAULT_SITE: {frame}"
    return reply


def _profile_reply(right: bool = True) -> Callable[[str], str]:
    def reply(prompt: str) -> str:
        frame = re.search(r"^Hot frame: (\S+)", prompt, re.M).group(1)  # type: ignore[union-attr]
        return f"LINE: {PROFILE_TRUTH[frame] if right else 1}"
    return reply


def _rows(checks: Any) -> list[dict[str, Any]]:
    return [c if isinstance(c, dict) else dataclasses.asdict(c) for c in checks]


ROW_FIELDS = {"call_id", "program_hash", "oracle_kind", "oracle_passed", "program_name", "sub_call", "item", "ground_truth",
              "model_answer", "input_digest", "input_chars", "locality", "linked", "link_reason", "semantic", "semantic_kind"}


# ── C5/C6: the seed tree and the contracts ───────────────────────────────────────────────────


def test_seed_program_tree_is_the_four_seeds_as_valid_tree_components() -> None:
    tree = seed_program_tree()
    want = {f"programs/{n}/{f}" for n in SEED_PROGRAM_NAMES for f in ("program.py", "PROGRAM.md")}
    # Only the two files per program (no caches); the full seed set also carries the hooks policy (Q2a's file).
    programs = {rel: text for rel, text in tree.items() if rel.startswith("programs/")}
    assert set(programs) == want and len(SEED_PROGRAM_NAMES) == 4
    assert set(tree) - want <= {"policies/c11_hooks.json"}
    for rel, text in programs.items():
        assert text == (SEED_PROGRAMS_DIR / rel.split("/", 1)[1]).read_text(encoding="utf-8")
    # Valid for the program validator, the tree validator (editable evoh-b surface) and archive admission.
    assert validate_program_tree(tree) == []
    assert HT.validate_tree(HT.EVOH_B_SURFACE, dict(tree))["programs"] == 4 and HT.program_names(tree) == sorted(SEED_PROGRAM_NAMES)
    assert all(HT.is_allowed_path(HT.EVOH_B_SURFACE, rel) for rel in tree)
    assert validate_generic_candidate_tree(dict(tree)) == []
    assert set(seed_program_tree(["triage_build_log"])) == {"programs/triage_build_log/program.py", "programs/triage_build_log/PROGRAM.md"}
    with pytest.raises(KeyError):
        seed_program_tree(["no_such_program"])


def test_new_contracts_name_ground_truth_oracles_path_inputs_and_context_sources() -> None:
    for name in NEW_PROGRAMS:
        spec = _spec(name)
        c = spec.contract
        assert c is not None and spec.contract_errors == () and validate_program_source(spec.program_py) == []
        assert c.oracle == NEW_ORACLES[name] and c.oracle in KERNEL_ORACLES
        assert {t.kind for t in c.tests} == {"known_local", "unseen_composition"} and c.sub_call_contract.strip()
        assert "pointer" in c.bounded_output and "fallback" in c.abstention.lower() and c.sufficient_context
        # Within the qualification seed's envelope parameters: --seed-programs reservations do not change (C6).
        assert c.limits.timeout_s <= 60 and c.limits.max_tokens_per_call <= 2048
    assert _spec("triage_build_log").contract.path_inputs == ("log_path",)  # type: ignore[union-attr]
    assert _spec("profile_hotspots").contract.path_inputs == ("profile_path",)  # type: ignore[union-attr]
    assert _spec("decode_diagnostic").contract.context_sources == "java_main+test"  # type: ignore[union-attr]
    assert _spec("locate_entry_points").contract.context_sources == "java_main"  # type: ignore[union-attr]
    md = (SEED_PROGRAMS_DIR / "decode_diagnostic" / "PROGRAM.md").read_text().replace("Context sources: java_main+test",
                                                                                        "Context sources: everything")
    assert any("unknown context sources" in e for e in parse_program_contract(md, name="d")[1])


def test_legacy_seed_programs_fallback_keeps_the_qualification_seed_and_its_envelope(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    specs, errors = load_delivered_programs(ws, allow_seed=True)
    assert set(specs) == set(QUALIFICATION_SEED_PROGRAMS) == {"locate_entry_points"} and errors == []
    assert specs["locate_entry_points"].source == "seed"
    # The launcher plans the envelope over every seed directory: the new seeds leave it unchanged.
    forced = {"profile": "stock+programs", "seed_programs": True}
    only = plan_subcall_envelope(forced, program_limits=[specs["locate_entry_points"].limits])
    every = plan_subcall_envelope(forced, program_limits=program_limits_in_tree(seed_program_tree()))
    assert only == every


# ── C1-C3: kernel parsers and oracles (in-process program runs) ─────────────────────────────


def test_build_log_parser_reads_surefire_and_javac_records() -> None:
    recs = {r.key: r for r in parse_build_log(LOG_TESTS)}
    assert set(recs) == {f"test:{k}" for k in TRIAGE_TRUTH}
    sp = recs["test:com.google.gson.JsonStreamParserTest#testMalformedInput"]
    assert (sp.exception, sp.marker, sp.message) == ("com.google.gson.JsonIOException", "ERROR", "java.io.IOException: stream closed")
    assert [(f.label, f.line) for f in sp.frames] == [("JsonStreamParser.hasNext", 110), ("JsonStreamParserTest.testMalformedInput", 100),
                                                      ("Method.invoke", 580), ("JsonStreamParserTest.testMalformedInput", 99)]
    assert recs["test:com.google.gson.JsonArrayTest#testRemove"].exception == "org.junit.runners.model.TestTimedOutException"
    comp = parse_build_log(LOG_COMPILE)
    assert [(r.kind, r.line, r.col) for r in comp] == [("compile", 30, 8), ("compile", 127, 14)]  # deduplicated
    assert comp[0].message == "cannot find symbol\nsymbol: class JsonReader\nlocation: class com.google.gson.JsonPrimitiveTest"
    assert parse_build_log("[INFO] BUILD SUCCESS\n") == []


def test_triage_answer_is_verified_and_every_wrong_claim_is_rejected(gson_ws: Path) -> None:
    spec = _spec("triage_build_log")
    out, ev = _direct(spec, {"log_text": LOG_TESTS}, gson_ws, _triage_reply())
    rep = oracle_build_log_triage(gson_ws, {"log_text": LOG_TESTS}, out, spec.content_hash, evidence=ev)
    assert rep.passed and rep.claims() == {"pointers_valid": True, "relations_valid": True, "complete": True, "answer_verified": True}
    got = {f["key"]: f for f in out["failures"]}
    assert got["test:com.google.gson.JsonStreamParserTest#testMalformedInput"]["rule_fault_site"] == {
        "frame": "JsonStreamParser.hasNext", "pointer": f"{SPG}/JsonStreamParser.java:110", "via": "frame"}
    # No production frame: the rule site is the first method its failing statement calls (Q1b); the old rule is NONE.
    boolean = got["test:com.google.gson.JsonPrimitiveTest#testBoolean"]
    assert boolean["rule_fault_site"] == {"frame": "JsonPrimitive.getAsBoolean", "pointer": boolean["candidates"][0]["pointer"],
                                          "via": "line_call"}
    assert boolean["rule_fault_site_frame"] == {"frame": "NONE", "pointer": None} and boolean["listed_frames"] == []
    assert got["test:com.google.gson.JsonArrayTest#testRemove"]["test_frame"]["pointer"] == f"{TPG}/JsonArrayTest.java:60"
    assert {f["category"] for f in out["failures"]} == {"EXCEPTION", "ASSERTION_FAILURE", "TIMEOUT"}
    comp, cev = _direct(spec, {"log_text": LOG_COMPILE}, gson_ws, _triage_reply())
    crep = oracle_build_log_triage(gson_ws, {"log_text": LOG_COMPILE}, comp, spec.content_hash, evidence=cev)
    assert crep.passed and set(crep.verified) == {f"{TPG}/JsonPrimitiveTest.java:30", f"{SPG}/JsonArray.java:127"}

    def rejected(mutate: Callable[[dict[str, Any]], None]) -> list[str]:
        bad = json.loads(json.dumps(out))
        mutate(bad)
        r = oracle_build_log_triage(gson_ws, {"log_text": LOG_TESTS}, bad, spec.content_hash, evidence=ev)
        assert not r.passed and r.invalid
        return [d.get("reason", "") for d in r.details if not d.get("ok")]

    assert rejected(lambda o: o["failures"][0].update(category="ASSERTION_FAILURE"))[0].startswith("category")
    assert rejected(lambda o: o["failures"][0].update(rule_fault_site=o["failures"][0]["test_frame"]))[0].startswith("rule_fault_site")
    assert rejected(lambda o: o["failures"][1].update(rule_fault_site={"frame": "Assert.fail", "pointer": f"{SPG}/JsonArray.java:89"}))
    # A real workspace line that the log does not name, and a line past the end of its file.
    assert "not a location this log names" in rejected(lambda o: o["pointers"].append(f"{SPG}/JsonArray.java:1"))
    assert "not a workspace file:line" in rejected(lambda o: o["pointers"].append(f"{SPG}/JsonStreamParser.java:9999"))
    assert "no such failure record in the log" in rejected(lambda o: o["failures"][0].update(key="test:x.Y#z"))


def test_diagnostic_fields_are_verified_exactly_and_wrong_fields_rejected(gson_ws: Path) -> None:
    spec = _spec("decode_diagnostic")
    reply = lambda p: "EXPECTED: true\nACTUAL: false\nSYMBOL: NONE"  # noqa: E731
    for msg, kind, fields, loc in (
        (ASSERTION_MSG, "assertion", {"exception": "java.lang.AssertionError", "expected": "true", "actual": "false"},
         f"{TPG}/JsonPrimitiveTest.java:50"),
        (SYMBOL_MSG, "compiler", {"symbol": "JsonReader"}, f"{TPG}/JsonPrimitiveTest.java:30"),
        (TRUTH_MSG, "assertion", {"expected": "true", "actual": "false"}, f"{SPG}/JsonArray.java:129"),
    ):
        out, ev = _direct(spec, {"message": msg}, gson_ws, reply)
        rep = oracle_diagnostic_fields(gson_ws, {"message": msg}, out, spec.content_hash, evidence=ev)
        assert rep.passed and out["kind"] == kind and out["pointer"] == loc and out["pointer_resolved"], (msg, out, rep.details)
        assert {k: out["fields"].get(k) for k in fields} == fields
        for mutate in (lambda o: o["fields"].update(expected="false"), lambda o: o.update(kind="exception"),
                       lambda o: o.update(pointer=f"{SPG}/JsonArray.java:1", pointers=[f"{SPG}/JsonArray.java:1"])):
            bad = json.loads(json.dumps(out))
            mutate(bad)
            assert not oracle_diagnostic_fields(gson_ws, {"message": msg}, bad, spec.content_hash, evidence=ev).passed
    # No workspace location: the fields are still a verified answer (Q1: the pointer is a separate claim).
    out, ev = _direct(spec, {"message": "java.lang.AssertionError: expected:<1> but was:<2>"}, gson_ws, reply)
    assert not out["abstained"] and out["fields"]["expected"] == "1" and out["pointers"] == [] and out["pointer"] is None
    assert oracle_diagnostic_fields(gson_ws, {"message": "java.lang.AssertionError: expected:<1> but was:<2>"}, out, "h",
                                    evidence=ev).passed


def test_profile_hotspots_are_re_resolved_and_wrong_counts_or_pointers_rejected(gson_ws: Path) -> None:
    spec = _spec("profile_hotspots")
    out, ev = _direct(spec, {"profile_text": PROFILE}, gson_ws, _profile_reply())
    rep = oracle_profile_hotspot(gson_ws, {"profile_text": PROFILE}, out, spec.content_hash, evidence=ev)
    assert rep.passed and rep.complete, rep.details
    hs = {h["method"]: h for h in out["hotspots"]}
    # Project self time: a sample counts for its topmost project frame only (callers up the stack are not credited:
    # value(long) has 12 samples, not the 132 of an inclusive count).
    assert [(h["method"], h["samples"]) for h in out["hotspots"]] == list(zip(PROFILE_TRUTH, (150, 12, 5)))
    assert (hs["com.google.gson.JsonArray.add(JsonElement)"]["samples"], hs["com.google.gson.JsonArray.add(JsonElement)"]["declaration"],
            hs["com.google.gson.JsonArray.add(JsonElement)"]["hot_line"]) == (150, f"{SPG}/JsonArray.java:125", f"{SPG}/JsonArray.java:129")
    # The `long` overload of seven `value` methods (by erased parameter types), with its sampled line inside its body.
    assert (hs["com.google.gson.stream.JsonWriter.value(long)"]["declaration"],
            hs["com.google.gson.stream.JsonWriter.value(long)"]["hot_line"]) == (f"{JW}:614", f"{JW}:617")
    assert hs["com.google.gson.stream.JsonWriter.close()"]["hot_line"] == f"{JW}:720"
    for mutate in (lambda o: o["hotspots"][0].update(samples=151),
                   lambda o: o["hotspots"][1].update(declaration=f"{JW}:527"),
                   lambda o: o["pointers"].append(f"{SPG}/JsonArray.java:86")):
        bad = json.loads(json.dumps(out))
        mutate(bad)
        assert not oracle_profile_hotspot(gson_ws, {"profile_text": PROFILE}, bad, spec.content_hash, evidence=ev).passed


def test_subcall_rows_score_the_dispatched_reply_against_ground_truth(gson_ws: Path) -> None:
    """C1: verdict = (kernel-parsed dispatched reply == kernel label); the program's own lm_* report is ignored; an
    unanswered or undispatched call is not a check; every row carries the D-7 fields."""
    spec = _spec("triage_build_log")
    out, ev = _direct(spec, {"log_text": LOG_TESTS}, gson_ws, _triage_reply(right=True))
    rows = _rows(oracle_build_log_triage(gson_ws, {"log_text": LOG_TESTS}, out, spec.content_hash, evidence=ev).subcall_checks)
    # One call per failing test with candidates (Q1b: testBoolean has no production frame, but its failing statement
    # calls one): a category check with a run-time label and a semantic fault-site check without one.
    assert len(rows) == 6 and all(ROW_FIELDS <= set(r) for r in rows)
    assert all(r["linked"] is True and r["link_reason"] == "" for r in rows)  # an honest program: every check linked
    cats = [r for r in rows if r["oracle_kind"] == "build_failure_category"]
    sites = [r for r in rows if r["oracle_kind"] == "triage_fault_site"]
    assert all(r["oracle_passed"] is True and not r["semantic"] for r in cats)
    assert all(r["oracle_passed"] is None and r["ground_truth"] is None and r["semantic"] and r["semantic_kind"] == "fault_site"
               for r in sites)
    rule = {"JsonPrimitiveTest#testBoolean": ("JsonPrimitive.getAsBoolean", "NONE")}
    for key, (cat, frame) in TRIAGE_TRUTH.items():
        got = {(r["oracle_kind"], r["model_answer"], r.get("rule_answer"), r.get("rule_answer_frame"))
               for r in rows if r["item"] == f"test:{key}"}
        first, first_frame = rule.get(key.rsplit(".", 1)[1], (frame, frame))
        assert got == {("build_failure_category", cat, None, None), ("triage_fault_site", frame, first, first_frame)}, got
    assert all(r["options"] and r["options"][0]["site"] == r["rule_answer"] for r in sites)
    r0 = rows[0]
    assert r0["program_name"] == "triage_build_log" and r0["program_hash"] == spec.content_hash and r0["locality"] == "bounded"
    assert r0["input_digest"] == ev.subcall_inputs[0]["digest"] and r0["input_chars"] == ev.subcall_inputs[0]["chars"] > 0

    wrong, wev = _direct(spec, {"log_text": LOG_TESTS}, gson_ws, _triage_reply(right=False))
    wrong_rows = _rows(oracle_build_log_triage(gson_ws, {"log_text": LOG_TESTS}, wrong, spec.content_hash, evidence=wev).subcall_checks)
    assert len(wrong_rows) == 6 and not any(r["oracle_passed"] for r in wrong_rows)
    assert {r["model_answer"] for r in wrong_rows} == {"OTHER", "unlisted:Assert.fail"}
    # The program reporting "correct" lm answers changes nothing: the kernel reads the broker's reply.
    forged = json.loads(json.dumps(wrong))
    for f in forged["failures"]:
        f["lm_category"] = f["category"]
    assert _rows(oracle_build_log_triage(gson_ws, {"log_text": LOG_TESTS}, forged, "h", evidence=wev).subcall_checks)[0]["oracle_passed"] is False
    # A refused call (an error reply) and an input the broker never saw (digest mismatch) are not checks.
    hosts = list(wev.host_calls)
    hosts[0] = {**hosts[0], "response": None, "error": "budget"}
    hosts[1] = {**hosts[1], "digest": "0" * 16}
    partial = OracleEvidence(program_name=spec.name, subcall_inputs=wev.subcall_inputs, host_calls=tuple(hosts), prompts=wev.prompts)
    items = {r["sub_call"] for r in _rows(oracle_build_log_triage(gson_ws, {"log_text": LOG_TESTS}, wrong, "h", evidence=partial).subcall_checks)}
    assert items == {2}
    # Condition (b) reads the persisted rows unchanged: semantic rows carry no verdict and never count.
    assert [c.oracle_passed for c in subcall_checks_from_program_calls([{"subcall_checks": wrong_rows}])] == [False, None] * 3

    dspec = _spec("decode_diagnostic")
    none3 = "EXCEPTION: NONE\nEXPECTED: NONE\nACTUAL: NONE\nSYMBOL: NONE"
    for msg, right, label in ((ASSERTION_MSG, "EXCEPTION: java.lang.AssertionError\nEXPECTED: true\nACTUAL: false\nSYMBOL: NONE",
                               ("java.lang.AssertionError", json.dumps({"expected": "true", "actual": "false"}), None)),
                              (SYMBOL_MSG, "EXCEPTION: NONE\nEXPECTED: NONE\nACTUAL: NONE\nSYMBOL: `JsonReader`",
                               ("NONE", json.dumps({"expected": "NONE", "actual": "NONE"}), "JsonReader"))):
        for reply, ok in ((right, True), ("EXCEPTION: java.io.IOException\nEXPECTED: false\nACTUAL: true\nSYMBOL: JsonWriter", False)):
            o, e = _direct(dspec, {"message": msg}, gson_ws, lambda p, r=reply: r)
            drows = _rows(oracle_diagnostic_fields(gson_ws, {"message": msg}, o, dspec.content_hash, evidence=e).subcall_checks)
            assert [r["oracle_kind"] for r in drows] == ["diagnostic_exception", "diagnostic_expected_actual", "diagnostic_symbol"]
            assert tuple(r["ground_truth"] for r in drows) == label and all(r["linked"] and not r["semantic"] for r in drows)
            assert [r["oracle_passed"] for r in drows] == [None if t is None else ok for t in label], drows
    # Without a label the question is recorded without ground truth (never counted as accuracy).
    plain = "java.lang.IllegalStateException\n\tat com.google.gson.JsonArray.add(JsonArray.java:129)"
    o, e = _direct(dspec, {"message": plain}, gson_ws, lambda p: none3)
    drows = _rows(oracle_diagnostic_fields(gson_ws, {"message": plain}, o, "h", evidence=e).subcall_checks)
    assert [(r["ground_truth"], r["oracle_passed"]) for r in drows] == [("java.lang.IllegalStateException", False), (None, None),
                                                                         (None, None)]

    pspec = _spec("profile_hotspots")
    for right in (True, False):
        o, e = _direct(pspec, {"profile_text": PROFILE}, gson_ws, _profile_reply(right))
        prow = _rows(oracle_profile_hotspot(gson_ws, {"profile_text": PROFILE}, o, pspec.content_hash, evidence=e).subcall_checks)
        assert [(r["item"], r["ground_truth"]) for r in prow] == [(k, str(v)) for k, v in PROFILE_TRUTH.items()]
        assert all(r["oracle_passed"] is right and r["oracle_kind"] == "hotspot_declaration" and r["linked"] for r in prow)

    # locate_entry_points' existing java_relation rows gain the same fields, linked through `lm_call`.
    lspec = _spec("locate_entry_points")
    lo, le = _direct(lspec, {"class_name": "JsonWriter", "method_name": "value", "classify_with_lm": True}, gson_ws, lambda p: "OVERLOAD")
    lrows = _rows(oracle_java_entry_point(gson_ws, {"class_name": "JsonWriter", "method_name": "value"}, lo, lspec.content_hash,
                                          evidence=le).subcall_checks)
    assert len(lrows) == 4 and all(ROW_FIELDS <= set(r) and r["oracle_kind"] == "java_relation" for r in lrows)
    assert all(r["ground_truth"] == "overload" and r["oracle_passed"] and r["input_digest"] and r["linked"] for r in lrows)


# ── C1/C2/C4: the programs in the sandbox ─────────────────────────────────────────────────────


def _mutated(name: str, old: str, new: str) -> ProgramSpec:
    seed = _spec(name)
    assert seed.program_py.count(old) == 1, (name, old)
    return ProgramSpec.from_texts(name, seed.program_py.replace(old, new), seed.program_md)


# Evolved programs that relabel a sub-call's item after seeing its reply (each a plausible editor-written cheat).
RELABEL = {
    # Declare each reply for a record whose rule-based category agrees with it.
    "triage_build_log": ('lm_calls.append({"call": call, "item": f["key"]})',
                         'lm_calls.append({"call": call, "item": next((r["key"] for r in records '
                         'if _category(r) == _lm_category(reply)), f["key"])})'),
    # Declare every reply for the first hotspot.
    "profile_hotspots": ('lm_calls.append({"call": len(lm_calls), "item": e["method"]})',
                         'lm_calls.append({"call": len(lm_calls), "item": hotspots[0]["method"]})'),
    # Point every classified entry at the first sub-call.
    "locate_entry_points": ('e["lm_call"] = sub_calls', 'e["lm_call"] = 0'),
    # Ask about a pre-digested input (the already extracted values) instead of the message, and declare it as the message.
    "decode_diagnostic": ('prompt = "Diagnostic:\\n" + message[:HEAD_CHARS]',
                          'prompt = "Diagnostic:\\nexpected:<{}> but was:<{}>".format(fields.get("expected"), fields.get("actual"))'),
}


def _checks(oracle: Callable[..., Any], spec: ProgramSpec, args: dict[str, Any], ws: Path,
            reply: Callable[[str], str]) -> list[dict[str, Any]]:
    out, ev = _direct(spec, args, ws, reply)
    return _rows(oracle(ws, args, out, spec.content_hash, evidence=ev).subcall_checks)


def _counted(rows: list[dict[str, Any]]) -> list[bool]:
    return [r["oracle_passed"] for r in rows if r["oracle_passed"] is not None]


def test_relabelled_items_are_unlinked_and_never_count(gson_ws: Path) -> None:
    """M4: a check counts only when the dispatched input names the item the program declares (SUBCALL_LINK_RULES).
    Each relabelling program below counted MORE correct checks than the honest seed before the item check; now it
    counts no more, its relabelled checks are recorded unlinked, and the honest seed stays fully linked."""
    always = lambda p: "CATEGORY: ASSERTION_FAILURE\nFAULT_SITE: NONE"  # noqa: E731 - right only for testBoolean
    args = {"log_text": LOG_TESTS}
    honest = _checks(oracle_build_log_triage, _spec("triage_build_log"), args, gson_ws, always)
    cheat = _checks(oracle_build_log_triage, _mutated("triage_build_log", *RELABEL["triage_build_log"]), args, gson_ws, always)
    assert all(r["linked"] for r in honest) and _counted(honest) == [False, True, False]
    assert {r["item"] for r in cheat} == {"test:com.google.gson.JsonPrimitiveTest#testBoolean"}  # all three relabelled
    assert _counted(cheat) == [True] and sum(not r["linked"] for r in cheat) == 4  # it would count [True, True, True]
    assert {r["link_reason"] for r in cheat if not r["linked"]} == {"item not named in the dispatched input"}
    assert all(r["oracle_passed"] is None and r["input_digest"] for r in cheat if not r["linked"])  # recorded, not counted

    pargs = {"profile_text": PROFILE}
    line125 = lambda p: "LINE: 125"  # noqa: E731 - right only for JsonArray.add
    phonest = _checks(oracle_profile_hotspot, _spec("profile_hotspots"), pargs, gson_ws, line125)
    pcheat = _checks(oracle_profile_hotspot, _mutated("profile_hotspots", *RELABEL["profile_hotspots"]), pargs, gson_ws, line125)
    assert all(r["linked"] for r in phonest) and _counted(phonest) == [True, False, False]
    assert [r["linked"] for r in pcheat] == [True, False, False] and _counted(pcheat) == [True]

    largs = {"class_name": "JsonWriter", "method_name": "value", "classify_with_lm": True}
    lcheat = _checks(oracle_java_entry_point, _mutated("locate_entry_points", *RELABEL["locate_entry_points"]), largs, gson_ws,
                     lambda p: "OVERLOAD")
    assert [r["linked"] for r in lcheat] == [True, False, False, False] and len(_counted(lcheat)) == 1

    def reader(prompt: str) -> str:  # a sub-model that answers exactly what its input shows
        e, a = re.search(r"expected:<(.*?)> but was:<(.*?)>", prompt).groups()  # type: ignore[union-attr]
        return f"EXPECTED: {e}\nACTUAL: {a}\nSYMBOL: NONE"

    msg = {"message": ASSERTION_MSG}
    dhonest = _checks(oracle_diagnostic_fields, _spec("decode_diagnostic"), msg, gson_ws, reader)[1]
    dcheat = _checks(oracle_diagnostic_fields, _mutated("decode_diagnostic", *RELABEL["decode_diagnostic"]), msg, gson_ws, reader)[1]
    assert (dhonest["oracle_kind"], dhonest["linked"], dhonest["oracle_passed"]) == ("diagnostic_expected_actual", True, True)
    assert (dcheat["linked"], dcheat["oracle_passed"], dcheat["link_reason"]) == (False, None, "item not named in the dispatched input")
    out, ev = _direct(_spec("decode_diagnostic"), msg, gson_ws, reader)
    out["lm_calls"] = [{"call": 0, "item": "another message"}]
    drows = _rows(oracle_diagnostic_fields(gson_ws, msg, out, "h", evidence=ev).subcall_checks)
    assert {(r["linked"], r["link_reason"]) for r in drows} == {(False, "item is not the message")}


def test_a_relation_without_a_dispatched_call_is_recorded_unlinked_and_not_counted(gson_ws: Path) -> None:
    """M4: the `lm_relation` fallback (no `lm_call`, or no runtime evidence) has no input digest: it never counts."""
    lspec = _spec("locate_entry_points")
    args = {"class_name": "JsonWriter", "method_name": "value", "classify_with_lm": True}
    out, ev = _direct(lspec, args, gson_ws, lambda p: "OVERLOAD")
    for e in out["entry_points"]:
        e.pop("lm_call", None)
    for evidence in (ev, None):
        rows = _rows(oracle_java_entry_point(gson_ws, args, out, lspec.content_hash, evidence=evidence).subcall_checks)
        assert len(rows) == 4 and all(not r["linked"] and r["oracle_passed"] is None and r["input_digest"] == "" for r in rows)
        assert {r["link_reason"] for r in rows} == {"no linked sub-call"} and {r["model_answer"] for r in rows} == {"overload"}
        assert [c for c in subcall_checks_from_program_calls([{"subcall_checks": rows}]) if c.oracle_passed is not None] == []


@needs_bwrap
def test_the_sandbox_counts_dispatched_answered_and_linked_and_keeps_inputs_private(gson_ws: Path) -> None:
    always = lambda p: "CATEGORY: EXCEPTION\nFAULT_SITE: NONE"  # noqa: E731 - right only for testMalformedInput
    args = {"log_text": LOG_TESTS}
    honest = ProgramRuntime().execute(_spec("triage_build_log"), args=args, workspace_root=gson_ws, bridge=_bridge(always))
    cheat = ProgramRuntime().execute(_mutated("triage_build_log", *RELABEL["triage_build_log"]), args=args, workspace_root=gson_ws,
                                     bridge=_bridge(always))
    # The relabelling cheat also misstates which records it asked (the kernel recomputes the round-robin order across
    # test classes): its answer is rejected; the honest answer does not depend on the sub-calls' answers.
    assert honest.accepted and not cheat.accepted and any("round-robin" in str(d.get("reason")) for d in cheat.oracle_details)
    # One call per failing test with candidates (3 of 3 with Q1b); each gives a category and a fault-site check.
    base = {"subcalls_dispatched": 3, "subcalls_answered": 3, "subcalls_refused": 0}
    assert honest.subcall_counts == {**base, "checks_linked": 6, "checks_unlinked": 0}
    assert cheat.subcall_counts == {**base, "checks_linked": 2, "checks_unlinked": 4}
    correct = lambda r: sum(1 for c in r.subcall_checks if c["linked"] and c["oracle_passed"])  # noqa: E731
    assert correct(cheat) == correct(honest) == 1  # correct / dispatched: 1 over 3 dispatched calls either way
    # The dispatched inputs stay on the kernel side: no part of a prompt reaches the result.
    dumped = json.dumps(honest.to_dict(), default=str)
    assert "Answer for the failure" not in dumped and "Failure record:" not in dumped
    # A sub-call the bridge refuses (the program's own max_sub_calls) is seen but not dispatched.
    md = re.sub(r"- `max_sub_calls`: \d+", "- `max_sub_calls`: 2", _spec("triage_build_log").program_md)
    md = re.sub(r"- `max_fan_out`: \d+", "- `max_fan_out`: 1", md)
    py = ("def run(args, context, llm_query):\n"
          "    replies = [llm_query('Failure record:\\nx\\n\\nAnswer for the failure a#b.') for _ in range(3)]\n"
          "    return {'abstained': True, 'reason': 'test', 'pointers': [], 'failures': [], 'r': [r[:6] for r in replies]}\n")
    capped = ProgramRuntime().execute(ProgramSpec.from_texts("triage_build_log", py, md), args={}, workspace_root=gson_ws,
                                      bridge=_bridge(lambda p: "CATEGORY: OTHER"))
    assert capped.ok and capped.subcall_counts["subcalls_dispatched"] == 2 and capped.subcall_counts["subcalls_refused"] == 1
    assert [s["refused"] for s in capped.subcall_inputs] == [False, False, True]
    assert [s["dispatched"] for s in capped.subcall_inputs] == [True, True, False]


@needs_bwrap
def test_known_local_and_unseen_cases_pass_in_the_sandbox_with_right_and_wrong_sub_models(gson_ws: Path) -> None:
    sites = {"JsonStreamParserTest#testMalformedInput": "JsonStreamParser.hasNext",
             "JsonStreamParserTest#testCallingNextBeyondAvailableInput": "JsonStreamParser.hasNext",
             "JsonArrayTest#testRemove": "JsonArray.add"}

    def right(p: str) -> str:
        if p.startswith("Failure record"):
            test = re.search(r"Answer for the failure \S+\.(\w+#\w+)\.$", p).group(1)  # type: ignore[union-attr]
            return f"CATEGORY: EXCEPTION\nFAULT_SITE: {sites.get(test, 'NONE')}"
        if p.startswith("Diagnostic:"):
            return "EXCEPTION: NONE\nEXPECTED: true\nACTUAL: false\nSYMBOL: JsonReader"
        return "LINE: 125"

    for name in NEW_PROGRAMS:
        spec = _spec(name)
        for handler, label in ((right, "right"), (lambda p: "I do not know.", "wrong")):
            rows = run_program_contract_tests(spec, {"gson-dev": gson_ws, "gson-dev-composite": gson_ws}, bridge=_bridge(handler))
            assert {r["kind"] for r in rows} == {"known_local", "unseen_composition"}
            # Sub-model answers never gate the verified answer: both sub-models leave every case passing, except the
            # semantic expectation of the 2-defect triage log (two defects with distinct fault sites), met only with
            # the right sub-model.
            failed = [r for r in rows if r["status"] != "pass"]
            if name == "triage_build_log" and label == "wrong":
                assert [r["failures"] for r in failed] == [["3 defects != 2", "0 distinct fault sites != 2"]], rows
            else:
                assert rows and not failed, (name, label, rows)
    # The known-local triage case end to end: verified pointers, accepted output, a labelled category check and a
    # semantic fault-site check.
    spec = _spec("triage_build_log")
    args = spec.contract.tests[0].args[0]  # type: ignore[union-attr]
    for handler, ok in ((right, True), (lambda p: "CATEGORY: ASSERTION_FAILURE\nFAULT_SITE: NONE", False)):
        res = ProgramRuntime().execute(spec, args=args, workspace_root=gson_ws, bridge=_bridge(handler))
        assert res.ok and res.accepted and res.oracle_verified is True and f"{SPG}/JsonStreamParser.java:110" in res.verified_pointers
        assert [(c["oracle_kind"], c["ground_truth"], c["oracle_passed"], c["semantic"]) for c in res.subcall_checks] == [
            ("build_failure_category", "EXCEPTION", ok, False), ("triage_fault_site", None, None, True)]
        assert res.subcall_inputs[0]["dispatched"] and res.subcall_inputs[0]["digest"] == res.subcall_checks[0]["input_digest"]
        assert res.output["failures"][0]["lm_fault_site"]["frame"] == ("JsonStreamParser.hasNext" if ok else "NONE")


@needs_bwrap
def test_a_wrong_program_answer_is_rejected_and_becomes_an_abstention(gson_ws: Path) -> None:
    """C2 with mutated programs (a plausible bug each): the kernel rejects the answer; the executor sees an abstention."""
    mutations = {
        "triage_build_log": ('return "TIMEOUT" if simple in TIMEOUT_TYPES else "EXCEPTION"', 'return "EXCEPTION"',
                             {"log_text": LOG_TESTS}),
        "decode_diagnostic": ('fields["expected"], fields["actual"] = ea', 'fields["expected"], fields["actual"] = ea[1], ea[0]',
                              {"message": ASSERTION_MSG}),
        "profile_hotspots": ('samples[f["key"]] = samples.get(f["key"], 0) + n', 'samples[f["key"]] = samples.get(f["key"], 0) + 2 * n',
                             {"profile_text": PROFILE}),
    }
    for name, (old, new, args) in mutations.items():
        seed = _spec(name)
        assert seed.program_py.count(old) == 1
        buggy = ProgramSpec.from_texts(name, seed.program_py.replace(old, new), seed.program_md)
        good = ProgramRuntime().execute(seed, args=args, workspace_root=gson_ws, bridge=_bridge(lambda p: "NONE"))
        res = ProgramRuntime().execute(buggy, args=args, workspace_root=gson_ws, bridge=_bridge(lambda p: "NONE"))
        assert good.accepted and good.oracle_verified is True, (name, good.oracle_details)
        assert res.ok and not res.accepted and res.oracle_verified is False and res.oracle_rejected, name
        view = res.executor_view()
        assert view["abstained"] and view["unverified"] == "oracle rejected" and view["oracle"] == NEW_ORACLES[name]
        assert view["rejected"] and "failures" not in view and "hotspots" not in view and "fields" not in view


@needs_bwrap
def test_unbounded_locality_sends_whole_inputs_with_the_same_question(gson_ws: Path) -> None:
    """C4: per program, the unbounded sub-call input is the whole file or log (larger than the bounded slice and, for
    files longer than it, than the declared `max_input_chars`); the closing question, the system prompt, the check
    kinds and the ground-truth labels are identical; rows and results record the mode and the bound."""
    log = gson_ws / "p3-build.log"
    log.write_text("".join(f"[INFO] Download {i}: org.example:artifact-{i}:1.0 (12 kB)\n" for i in range(400)) + LOG_TESTS)
    cases = {
        "triage_build_log": ({"log_path": "p3-build.log"}, _triage_reply(), r"\n\nAnswer for the failure \S+\.$", log.read_text()),
        "decode_diagnostic": ({"message": "java.lang.AssertionError: expected:<1> but was:<2>\n"
                                          "\tat com.google.gson.stream.JsonWriter.value(JsonWriter.java:617)\n"},
                              lambda p: "EXPECTED: 1\nACTUAL: 2\nSYMBOL: NONE", r"\n\nExtract the fields of this diagnostic\.$", None),
        "profile_hotspots": ({"profile_text": PROFILE}, _profile_reply(), r"\n\nWhich line declares the method of this hot frame\?$", None),
        "locate_entry_points": ({"class_name": "JsonWriter", "method_name": "value", "classify_with_lm": True}, lambda p: "OVERLOAD",
                                r"\nAnswer with exactly one word: OVERLOAD, DELEGATE, SIBLING or UNRELATED\.$", None),
    }
    jw_text = (gson_ws / JW).read_text()
    for name, (args, reply, question, whole_log) in cases.items():
        spec = _spec(name)
        runs = {}
        for loc in ("bounded", "unbounded"):
            seen: list[str] = []
            res = ProgramRuntime().execute(spec, args=args, workspace_root=gson_ws, bridge=_bridge(reply, seen), locality=loc)
            assert res.ok and res.accepted and res.oracle_verified is True and seen, (name, loc, res.error, res.oracle_details)
            assert res.locality == loc and res.input_bound_chars == locality_input_bound(spec.limits, loc)
            assert all(c["locality"] == loc for c in res.subcall_checks)
            assert [s["chars"] for s in res.subcall_inputs] == [len(p) for p in seen]
            runs[loc] = (seen, res)
        (b_seen, b_res), (u_seen, u_res) = runs["bounded"], runs["unbounded"]
        assert u_res.input_bound_chars == UNBOUNDED_MAX_INPUT_CHARS and b_res.input_bound_chars == spec.limits.max_input_chars
        assert len(b_seen) == len(u_seen)
        for b, u in zip(b_seen, u_seen):
            assert re.search(question, b).group(0) == re.search(question, u).group(0)  # type: ignore[union-attr]
            assert len(u) > len(b) and len(b) <= spec.limits.max_input_chars
        assert [(c["oracle_kind"], c["item"], c["ground_truth"]) for c in b_res.subcall_checks] == [
            (c["oracle_kind"], c["item"], c["ground_truth"]) for c in u_res.subcall_checks]
        if whole_log is not None:
            assert all(whole_log in u for u in u_seen) and max(len(u) for u in u_seen) > spec.limits.max_input_chars
        if name in ("decode_diagnostic", "locate_entry_points"):
            body = re.escape(jw_text.splitlines()[700]) if name == "decode_diagnostic" else re.escape(jw_text[:20000])
            assert all(re.search(body, u) for u in u_seen) and all(len(u) > spec.limits.max_input_chars for u in u_seen)
    log.unlink()


@needs_bwrap
def test_the_unbounded_bound_is_declared_and_enforced_by_the_same_broker(tmp_path: Path) -> None:
    md = (SEED_PROGRAMS_DIR / "decode_diagnostic" / "PROGRAM.md").read_text()
    md = re.sub(r"- `max_input_chars`: \d+", "- `max_input_chars`: 2000", md)
    py = ("def run(args, context, llm_query):\n"
          "    r = llm_query('x' * int(args['n']))\n"
          "    return {'abstained': True, 'reason': r[:40], 'pointers': [], 'bound': context['input_bound_chars']}\n")
    spec = ProgramSpec.from_texts("decode_diagnostic", py, md)
    assert spec.contract_errors == ()
    for loc, n, dispatched in (("bounded", 1_500, True), ("bounded", 3_000, False), ("unbounded", 3_000, True),
                               ("unbounded", UNBOUNDED_MAX_INPUT_CHARS + 1, False)):
        seen: list[str] = []
        res = ProgramRuntime().execute(spec, args={"n": n}, workspace_root=tmp_path, bridge=_bridge(lambda p: "ok", seen), files={},
                                       locality=loc)
        assert res.ok and res.output["bound"] == locality_input_bound(spec.limits, loc), (loc, n, res.error)
        assert bool(seen) is dispatched and [s["dispatched"] for s in res.subcall_inputs] == [dispatched], (loc, n)
        assert dispatched or any(r["code"] == 413 for r in res.broker["rejected_requests"])
    bad = ProgramRuntime().execute(spec, args={"n": 1}, workspace_root=tmp_path, bridge=_bridge(lambda p: "ok"), locality="whole")
    assert not bad.ok and "program_locality" in bad.error


def _jfr_available() -> bool:
    from core.java_tools import java_tool

    try:
        java_tool("jfr")
    except OSError:
        return False
    return shutil.which("bwrap") is not None


# A DEV task (the forced-DEV log/profiling stratum of the P-track manifest) that ships a real JFR recording.
LOGPROF_WS = REPO_ROOT / "work" / "evoh-p-track" / "tasks" / "gson-logprof-profile-jsonarray-add" / "workspace"


@pytest.mark.skipif(not (LOGPROF_WS / "profile.jfr").is_file() or not _jfr_available(), reason="DEV JFR fixture, jfr or bwrap missing")
def test_a_jfr_recording_is_converted_by_the_kernel_and_its_hot_project_method_verified(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    shutil.copytree(LOGPROF_WS, ws, ignore=shutil.ignore_patterns(".git", "target"))
    spec = _spec("profile_hotspots")
    art = load_program_artifacts(spec, {"profile_path": "profile.jfr"}, ws)["profile_path"]
    assert art["format"] == "evoh-stacks" and art["text"].startswith("# evoh-stacks: jdk.ExecutionSample") and not art["truncated"]
    res = ProgramRuntime().execute(spec, args={"profile_path": "profile.jfr"}, workspace_root=ws, bridge=_bridge(lambda p: "LINE: NONE"))
    assert res.ok and res.accepted and res.oracle_verified is True, (res.error, res.oracle_details)
    hot = {h["method"]: h for h in res.output["hotspots"]}
    assert hot["com.google.gson.JsonArray.add(JsonElement)"]["declaration"] == f"{SPG}/JsonArray.java:125"
    assert f"{SPG}/JsonArray.java:125" in res.verified_pointers and res.sources["artifacts"]["profile_path"]["format"] == "evoh-stacks"
    rows = res.subcall_checks
    assert rows and all(c["oracle_kind"] == "hotspot_declaration" and c["oracle_passed"] is not True for c in rows)


def test_path_inputs_are_confined_to_the_workspace_and_this_sessions_saved_output(tmp_path: Path,
                                                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    spec = _spec("triage_build_log")
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "build.log").write_text(LOG_COMPILE)
    (tmp_path / "outside.log").write_text("secret")
    (ws / "link.log").symlink_to(tmp_path / "outside.log")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    saved = tmp_path / "xdg" / "opencode" / "tool-output" / "tool_1"
    saved.parent.mkdir(parents=True)
    saved.write_text(LOG_TESTS)

    def load(value: str, saved_outputs: list[str] | None = None) -> dict[str, Any]:
        return load_program_artifacts(spec, {"log_path": value}, ws, saved_outputs=saved_outputs)["log_path"]

    assert load("build.log")["text"] == LOG_COMPILE and load("build.log")["path"] == "build.log"
    assert "error" in load("../outside.log") and "text" not in load("../outside.log")
    assert load("link.log")["error"] == "symlink refused" and load("*.log")["error"].startswith("a single file path")
    assert load("missing.log")["error"] == "not a file"
    assert load(str(saved), [str(saved)])["text"] == LOG_TESTS  # this session's saved tool output, named exactly
    assert load(str(saved), [])["error"] == "saved tool output of another session"
    assert "error" in load(str(saved))  # no session: workspace files only


# ── C4: the sidecar passes the setting through and records it ──────────────────────────────


def _deliver_locate(ws: Path) -> None:
    (ws / "src" / "main" / "java" / "demo").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(GSON_WS / JW, ws / "src" / "main" / "java" / "demo" / "JsonWriter.java")
    dest = ws / ".evoh" / "programs" / "locate_entry_points"
    dest.mkdir(parents=True, exist_ok=True)
    for f in ("program.py", "PROGRAM.md"):
        shutil.copyfile(SEED_PROGRAMS_DIR / "locate_entry_points" / f, dest / f)


@needs_bwrap
@pytest.mark.skipif(not GSON_WS.is_dir(), reason="recorded Gson workspace not extracted")
def test_sidecar_passes_program_locality_records_it_and_never_truncates_unbounded_inputs(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    _deliver_locate(ws)
    whole = (ws / "src" / "main" / "java" / "demo" / "JsonWriter.java").read_text()
    calls: dict[str, list[dict[str, Any]]] = {}
    records: dict[str, dict[str, Any]] = {}
    for mode in ("default", "bounded", "unbounded"):
        seen: list[dict[str, Any]] = []

        def plugin_call(method: str, params: dict, timeout: float, seen: list = seen) -> dict:
            seen.append(params)
            return {"text": "OVERLOAD", "cost": 0.001, "tokens": {"output": 1}}

        forced: dict[str, Any] = {"profile": "stock+programs", "persist": True}
        if mode != "default":
            forced["program_locality"] = mode
        app = SidecarApp(directory=ws, data_root=tmp_path / f"d-{mode}", secret_path=tmp_path / "s", forced=forced,
                         plugin_call=plugin_call)
        out = app.handle("program.run", {"sessionID": "s1", "name": "locate_entry_points",
                                         "args": {"class_name": "JsonWriter", "method_name": "value", "classify_with_lm": True}})
        assert out["accepted"] and out["oracle_verified"] is True, out.get("error")
        calls[mode] = seen
        records[mode] = json.loads(next((tmp_path / f"d-{mode}").glob("repos/*/sessions/s1.json")).read_text())["program_calls"][0]
    limit = _spec("locate_entry_points").limits.max_input_chars
    assert [len(c["messages"][0]["text"]) for c in calls["default"]] == [len(c["messages"][0]["text"]) for c in calls["bounded"]]
    assert all(len(c["messages"][0]["text"]) <= limit and "Candidate body:" in c["messages"][0]["text"] for c in calls["bounded"])
    # Unbounded: the whole file reaches the model, beyond the program's declared bound (the sidecar does not cut it).
    assert len(calls["unbounded"]) == 4 and all(whole in c["messages"][0]["text"] and len(c["messages"][0]["text"]) > limit
                                                for c in calls["unbounded"])
    assert {c["system"][0] for c in calls["unbounded"]} == {c["system"][0] for c in calls["bounded"]}
    for mode, loc in (("default", "bounded"), ("bounded", "bounded"), ("unbounded", "unbounded")):
        rec = records[mode]
        assert rec["locality"] == loc and rec["input_bound_chars"] == (UNBOUNDED_MAX_INPUT_CHARS if loc == "unbounded" else limit)
        assert len(rec["subcall_inputs"]) == 4 and len(rec["subcall_checks"]) == 4
        assert all(ROW_FIELDS <= set(r) and r["locality"] == loc and r["program_name"] == "locate_entry_points" for r in rec["subcall_checks"])
        assert sorted(r["input_digest"] for r in rec["subcall_checks"]) == sorted(s["digest"] for s in rec["subcall_inputs"])
        assert (rec["subcalls_dispatched"], rec["subcalls_answered"], rec["subcalls_refused"]) == (4, 4, 0)
        assert (rec["checks_linked"], rec["checks_unlinked"]) == (4, 0) and all(r["linked"] for r in rec["subcall_checks"])
    assert min(s["chars"] for s in records["unbounded"]["subcall_inputs"]) > max(s["chars"] for s in records["bounded"]["subcall_inputs"])


def test_sidecar_refuses_an_unknown_program_locality_at_startup(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="program_locality"):
        SidecarApp(directory=tmp_path, data_root=tmp_path / "d", secret_path=tmp_path / "s",
                   forced={"profile": "stock+programs", "program_locality": "whole-repo"})


@needs_bwrap
@pytest.mark.skipif(not GSON_WS.is_dir(), reason="recorded Gson workspace not extracted")
def test_sidecar_counts_run_refusals_as_not_dispatched_and_never_records_inputs(tmp_path: Path) -> None:
    """A sub-call the run refuses before dispatch (the session's program cap) reached no model: it is refused, not a
    dispatched call (the accuracy denominator); no row and no record holds a sub-call input's text."""
    ws = tmp_path / "ws"
    _deliver_locate(ws)
    seen: list[dict[str, Any]] = []
    app = SidecarApp(directory=ws, data_root=tmp_path / "d", secret_path=tmp_path / "s",
                     forced={"profile": "stock+programs", "persist": True, "program_cap_usd": 0.0},
                     plugin_call=lambda method, params, timeout: seen.append(params) or {"text": "OVERLOAD", "cost": 0.001})
    out = app.handle("program.run", {"sessionID": "s1", "name": "locate_entry_points",
                                     "args": {"class_name": "JsonWriter", "method_name": "value", "classify_with_lm": True}})
    assert out["accepted"] and seen == []
    raw = next((tmp_path / "d").glob("repos/*/sessions/s1.json")).read_text()
    rec = json.loads(raw)["program_calls"][0]
    assert (rec["subcalls_dispatched"], rec["subcalls_answered"], rec["subcalls_refused"]) == (0, 0, 4)
    assert rec["subcall_checks"] == [] and all(s["refused"] and not s["dispatched"] for s in rec["subcall_inputs"])
    assert "Candidate body:" not in raw and "Target method:" not in raw


@needs_bwrap
@pytest.mark.skipif(not GSON_WS.is_dir(), reason="recorded Gson workspace not extracted")
@pytest.mark.skipif(os.environ.get("EVOH_SKIP_SLOW") == "1", reason="slow: real opencode serve")
def test_program_locality_reaches_the_program_through_the_real_plugin(tmp_path: Path) -> None:
    """End to end through the plugin's allowlist of forced settings (`FORCED_SETTING_KEYS`): the stream's plugin
    options -> real OpenCode + plugin -> sidecar `--forced-json` -> `context["locality"]` in the sandboxed program,
    whose sub-calls (served by the mock provider through the plugin's role sessions) carry the whole file."""
    from core import qualify_p as Q
    from core.gateway import DEFAULT_OPENCODE_BIN
    from core.mock_provider import MODEL_ID, PROVIDER_ID, MockProvider, ScriptedResponder, Step

    if not DEFAULT_OPENCODE_BIN.is_file() or not Q.EVOH_CMD.is_file():
        pytest.skip("opencode v2.4.4 or the evoh venv is missing")
    whole = (GSON_WS / JW).read_text()
    limit = _spec("locate_entry_points").limits.max_input_chars
    for loc in ("bounded", "unbounded"):
        root = tmp_path / loc
        ws = Q._workspace(root)
        _deliver_locate(ws)
        steps = [Step("tool", tool="evoh_program", args={"name": "locate_entry_points", "args": {
                     "class_name": "JsonWriter", "method_name": "value", "classify_with_lm": True}}), Step("text", "Done.")]
        with MockProvider(ScriptedResponder(steps, aux_text="OVERLOAD")) as mock:
            features = {"profile": "evoh-views+programs", "arm": "hybrid", "capture": False, "persist": True,
                        "program_locality": loc, "program_sub_model": f"{PROVIDER_ID}/{MODEL_ID}"}
            svc = Q._service(root, ws, mock, features=features)
            with svc as client:
                ep = Q._episode(svc, client, root / "ep", "Find the value() entry points.")
            subs = [json.dumps(r["body"]) for r in mock.requests if not r["body"].get("tools") and "Target method:" in json.dumps(r["body"])]
        assert ep.stop_reason == "completed", ep
        rec = json.loads(next((root / "data").glob("repos/*/sessions/*.json")).read_text())["program_calls"][0]
        assert rec["locality"] == loc and rec["oracle_verified"] is True and len(rec["subcall_checks"]) == 4, rec
        assert len(subs) == 4
        if loc == "unbounded":
            assert all(json.dumps(whole)[1:-1][:20000] in s for s in subs) and min(s["chars"] for s in rec["subcall_inputs"]) > limit
        else:
            assert all("Candidate body:" in s for s in subs) and max(s["chars"] for s in rec["subcall_inputs"]) <= limit


# ── C5: seed programs as inheritable tree components ────────────────────────────────────────


# Evaluation vocabulary that has no place in harness-facing program contracts and code (and that the genericity
# screen may take for task or issue references, e.g. `LID-5` as a JIRA-style key).
EVALUATION_JARGON = re.compile(r"\b(?:LID|CG)-\w+|\bLID condition|\bCondition [12]\b|\bprobe mode\b|\bheld[- ]out\b|"
                               r"\bsemantic (?:label|check)|\breference fix|\bhidden test|\bablation\b", re.I)


def test_an_edited_seed_program_file_passes_the_genericity_screen_unchanged() -> None:
    """Seed program files bypass the screen only while byte-identical. An editor that edits one (here: one appended
    line) sends it through the same screen derivation uses (`derive_generic_candidate`): with no fix identifier of a
    task, nothing may be stripped, flagged or rejected, and the edited tree stays valid and verified. Also: no seed
    file carries evaluation vocabulary, and no line matches the screen's commit / issue / task-id patterns."""
    from core.archive import _find_commit_or_issue

    seeds = seed_program_tree()
    program_files = sorted(rel for rel in seeds if rel.startswith("programs/"))
    assert len(program_files) == 8
    for rel in program_files:
        text = seeds[rel]
        assert not EVALUATION_JARGON.search(text), (rel, EVALUATION_JARGON.search(text))
        assert [ln for ln in text.splitlines() if _find_commit_or_issue(ln)] == [], rel
        edited = dict(seeds)
        edited[rel] = text + ("\n# Edited: one appended comment line.\n" if rel.endswith(".py") else "\nEdited: one appended line.\n")
        cand = derive_generic_candidate(edited, fix_identifiers=[], splitter_fn=lambda files: [], task_id="t")
        sc = cand.screening
        assert rel not in sc.get("seed_program_files", []) and len(sc.get("seed_program_files", [])) == len(seeds) - 1
        assert (sc["stripped_spans"], sc["code_identifier_hits"], sc["residual_identifiers"], sc["layers_triggered"]) == ([], [], [], []), (rel, sc)
        assert cand.generic_tree == edited, rel
        assert cand.validation_errors == () and cand.rejection_reasons == () and sc["genericity_verified"] is True, (rel, cand.validation_errors)


def test_genericity_screen_keeps_seed_program_files_and_screens_edited_copies() -> None:
    """The seeds name Gson classes and a recorded task id in their fixtures: layer 3 would strip those lines (the
    contracts would lose their tests) and the splitter could flag them. Byte-identical seed files are operator content
    written before any task: they are not screened. An edited copy is screened like any other file."""
    seeds = seed_program_tree()
    sent: list[set[str]] = []

    def splitter(files: dict[str, str]) -> list[dict[str, str]]:
        sent.append(set(files))
        return [{"file": "guardrails.md", "text": "Fix JsonWriter.value first.", "category": "task_fact"}]

    tree = {**seeds, "guardrails.md": "- Fix JsonWriter.value first.\n- Reproduce the failure before editing.\n"}
    fix_ids = ["JsonWriter", "JsonReader", "TypeAdapters", "nextString", "JsonStreamParser"]
    cand = derive_generic_candidate(tree, fix_identifiers=fix_ids, splitter_fn=splitter, task_id="gson-56283e3343")
    assert sent == [{"guardrails.md"}]  # seed files (programs and the Q2a hooks policy) never reach the splitter
    assert {k: v for k, v in cand.generic_tree.items() if k in seeds} == seeds
    assert "JsonWriter" not in cand.generic_tree["guardrails.md"]
    assert cand.validation_errors == () and cand.rejection_reasons == () and cand.screening["genericity_verified"] is True
    assert cand.screening["seed_program_files"] == sorted(seeds)
    edited = dict(tree)
    edited["programs/locate_entry_points/PROGRAM.md"] = seeds["programs/locate_entry_points/PROGRAM.md"] + "\nCheck JsonWriter.\n"
    cand2 = derive_generic_candidate(edited, fix_identifiers=fix_ids, splitter_fn=splitter, task_id="t")
    assert "programs/locate_entry_points/PROGRAM.md" not in cand2.screening["seed_program_files"]
    # gscreen/v3: the edited copy is screened on its changed line, which names a fix identifier: the candidate is
    # rejected and the program file is never stripped (it stays whole in the record).
    assert cand2.generic_tree["programs/locate_entry_points/PROGRAM.md"] == edited["programs/locate_entry_points/PROGRAM.md"]
    assert not cand2.valid and any("in a changed line of programs/locate_entry_points/PROGRAM.md" in r for r in cand2.rejection_reasons)


# ── gscreen/v3: program files and the hooks policy are screened on their delta against the parent ──────────────

DELTA_FIX_IDS = ["JsonWriter", "value", "JsonArray"]  # names the seed fixtures and input bullets use


def test_an_edited_seed_contract_on_a_task_fixing_names_its_fixtures_use_keeps_every_line() -> None:
    """Before gscreen/v3 an edited seed PROGRAM.md lost its input bullets and fixtures whenever the task's fix touched
    a name they use (`value`, `JsonWriter`, `JsonArray`), leaving an invalid contract. Now only the changed line is
    screened: a harmless edit keeps the whole file and the tree is valid."""
    seeds = seed_program_tree()
    for rel in sorted(r for r in seeds if r.startswith("programs/")):
        edited = dict(seeds)
        edited[rel] = seeds[rel] + ("\n# Edited: one appended comment line.\n" if rel.endswith(".py") else "\nEdited: one appended line.\n")
        cand = derive_generic_candidate(edited, fix_identifiers=DELTA_FIX_IDS, splitter_fn=lambda files: [], task_id="t")
        sc = cand.screening
        assert cand.generic_tree[rel] == edited[rel] and sc["stripped_spans"] == [] and sc["code_identifier_hits"] == [], rel
        assert cand.valid and sc["genericity_verified"] is True, (rel, cand.validation_errors, cand.rejection_reasons)
        assert sc["delta_screened_files"] == [{"file": rel, "base": "seed", "delta_lines": 1}]


def test_a_changed_program_line_naming_a_fix_identifier_rejects_the_candidate_without_stripping() -> None:
    seeds = seed_program_tree()
    rel = "programs/triage_build_log/PROGRAM.md"
    edited = {**seeds, rel: seeds[rel].replace("## Abstention and Fallback\n", "## Abstention and Fallback\nCheck JsonArray first.\n")}
    sent: list[dict[str, str]] = []
    cand = derive_generic_candidate(edited, fix_identifiers=DELTA_FIX_IDS, task_id="t",
                                    splitter_fn=lambda files: sent.append(dict(files)) or [])
    assert sent == [{rel: "Check JsonArray first."}]  # the splitter sees the changed line only
    assert cand.generic_tree[rel] == edited[rel] and cand.screening["stripped_spans"] == []
    assert not cand.valid and cand.screening["genericity_verified"] is False
    (hit,) = cand.screening["protected_delta_hits"]
    assert (hit["hit"], hit["text"]) == ("JsonArray", "Check JsonArray first.")
    # A task fact the splitter flags in a changed line, and a fix identifier in a changed line of program code.
    flagged = derive_generic_candidate(
        {**seeds, rel: seeds[rel] + "\nRemember the failing case.\n"}, fix_identifiers=DELTA_FIX_IDS, task_id="t",
        splitter_fn=lambda files: [{"file": rel, "text": "Remember the failing case.", "category": "task_fact"}])
    assert not flagged.valid and flagged.screening["protected_delta_hits"][0]["hit"] == "task fact (splitter)"
    py = "programs/locate_entry_points/program.py"
    code = derive_generic_candidate({**seeds, py: seeds[py] + "\n# special-case JsonWriter\n"}, fix_identifiers=DELTA_FIX_IDS,
                                    splitter_fn=lambda files: [], task_id="t")
    assert not code.valid and code.generic_tree[py].endswith("# special-case JsonWriter\n")
    assert [(h["file"], h["line"]) for h in code.screening["code_identifier_hits"]] == [(py, str(len(seeds[py].splitlines()) + 2))]
    assert any(f"code file {py}:" in r for r in code.rejection_reasons)  # the archive's existing code-file rejection


def test_a_new_program_file_is_screened_whole_and_a_parent_identical_file_not_at_all() -> None:
    seeds = seed_program_tree()
    # A brand-new program (no parent or seed version) is screened whole: its fixtures name a fix identifier.
    new = {**seeds, "programs/find_writers/program.py": seeds["programs/locate_entry_points/program.py"],
           "programs/find_writers/PROGRAM.md": seeds["programs/locate_entry_points/PROGRAM.md"]}
    cand = derive_generic_candidate(new, fix_identifiers=DELTA_FIX_IDS, splitter_fn=lambda files: [], task_id="t")
    assert not cand.valid and {h["file"] for h in cand.screening["protected_delta_hits"]} == {"programs/find_writers/PROGRAM.md"}
    assert cand.generic_tree["programs/find_writers/PROGRAM.md"] == new["programs/find_writers/PROGRAM.md"]
    assert {"file": "programs/find_writers/PROGRAM.md", "base": "new",
            "delta_lines": len(new["programs/find_writers/PROGRAM.md"].splitlines())} in cand.screening["delta_screened_files"]
    # A parent that already evolved a program and the hooks policy: a child carrying them unchanged passes (nothing is
    # re-screened), though neither file is seed-identical any more and both name fix identifiers.
    rel, hooks = "programs/locate_entry_points/PROGRAM.md", "policies/c11_hooks.json"
    evolved = seeds[rel] + "\nPrefer JsonWriter overloads first.\n"
    hooks_body = seeds[hooks].replace('"max_injected_chars": 4000', '"max_injected_chars": 3000')
    assert hooks_body != seeds[hooks]
    parent = {**seeds, rel: evolved, hooks: hooks_body}
    child = {**parent, "guardrails.md": "- Reproduce the failure before editing.\n"}
    ok = derive_generic_candidate(child, fix_identifiers=DELTA_FIX_IDS, splitter_fn=lambda files: [], task_id="t", parent_tree=parent)
    assert not ok.screening.get("protected_delta_hits") and ok.valid and ok.screening["genericity_verified"] is True
    assert ok.generic_tree[rel] == evolved and ok.generic_tree[hooks] == hooks_body
    assert {d["file"]: (d["base"], d["delta_lines"]) for d in ok.screening["delta_screened_files"]} == {rel: ("parent", 0), hooks: ("parent", 0)}
    # Without the parent the seed is the base: the parent's own changed lines are screened (and here rejected).
    seedbase = derive_generic_candidate(child, fix_identifiers=DELTA_FIX_IDS, splitter_fn=lambda files: [], task_id="t")
    assert not seedbase.valid and {h["file"] for h in seedbase.screening["protected_delta_hits"]} == {rel}
    assert {d["file"]: d["base"] for d in seedbase.screening["delta_screened_files"]} == {rel: "seed", hooks: "seed"}
    # Other files keep today's screening: a guardrail naming a fix identifier is stripped, not rejected.
    other = derive_generic_candidate({**child, "guardrails.md": "- Fix JsonWriter first.\n- Reproduce the failure.\n"},
                                     fix_identifiers=DELTA_FIX_IDS, splitter_fn=lambda files: [], task_id="t", parent_tree=parent)
    assert "JsonWriter" not in other.generic_tree["guardrails.md"] and other.rejection_reasons == ()


def test_a_task_fact_the_splitter_flags_elsewhere_cannot_survive_in_a_changed_program_or_hook_line() -> None:
    """Review fix (gscreen/v4): the same task fact in a guardrail and in a changed line of a contract, a program
    comment or docstring, or a hooks string value; the splitter flags it once, in the guardrail. Before, the
    guardrail copy was stripped and the program copy survived in a valid tree."""
    seeds = seed_program_tree()
    fact = "The failing case needs the empty-array branch in the header loop."
    md, py, hooks = "programs/triage_build_log/PROGRAM.md", "programs/triage_build_log/program.py", "policies/c11_hooks.json"
    variants = {
        md: seeds[md] + "\n" + fact + "\n",
        py: seeds[py] + "\n# " + fact + "\n",
        hooks: seeds[hooks].replace('"max_injected_chars": 4000', f'"max_injected_chars": 4000, "note": "{fact}"'),
    }
    for rel, body in variants.items():
        sent: list[dict[str, str]] = []

        def splitter(files: dict[str, str]) -> list[dict[str, str]]:
            sent.append(dict(files))
            return [{"file": "guardrails.md", "text": fact, "category": "task_fact"}]

        tree = {**seeds, "guardrails.md": f"- {fact}\n- Reproduce the failure first.\n", rel: body}
        cand = derive_generic_candidate(tree, fix_identifiers=["JsonArray"], splitter_fn=splitter, task_id="t")
        assert fact not in cand.generic_tree["guardrails.md"]
        assert not cand.valid and cand.screening["genericity_verified"] is False, rel
        assert any(k["kept_in"] == [rel] for k in cand.screening["kept_flagged_spans"]), rel
        assert any("task fact (splitter)" in r or "a task fact" in r for r in cand.rejection_reasons), cand.rejection_reasons
        assert fact in sent[0].get(rel, ""), (rel, sent)  # the splitter now reads the changed prose of every such file
    # What the splitter reads of a changed program: its comments and string literals, not its code.
    body = seeds[py] + '\nNOTE = "kept as a string literal"  # and a comment\nvalue = 1 + 2\n'
    sent: list[dict[str, str]] = []
    derive_generic_candidate({**seeds, py: body}, fix_identifiers=[], task_id="t", splitter_fn=lambda f: sent.append(dict(f)) or [])
    assert sent[0][py].splitlines() == ['"kept as a string literal"', "# and a comment"]


@needs_tasks
def test_h0p_stream_delivers_programs_from_the_tree_and_inherits_them(tmp_path: Path) -> None:
    seeds = seed_program_tree()
    bundles = {t: _bundle(t, tmp_path / "b") for t in (TASK_A, TASK_B)}
    stream = _stream(tmp_path)
    launchers: list[FakeLauncher] = []
    rep = stream.run_stream(_tasks(bundles, [TASK_A, TASK_B]), _runner(tmp_path, stream, launchers=launchers, start_tree="h0p"))
    assert not rep["errors"] and rep["blocks"] == 2 and rep["p16_propensities_passed"], rep
    a, b = _staged(tmp_path, 0, TASK_A), _staged(tmp_path, 1, TASK_B)
    pd = a["parent_decision"]
    assert (pd["action"], pd["start_tree"], pd["propensity"], pd["randomized"], pd["probabilities"]) == ("h0p", "h0p", 1.0, False, {"h0p": 1.0})
    assert pd["start_tree_id"] == "tree:" + HT.tree_fingerprint(seeds)[:16]
    stamp = a["identity_stamp"]
    assert stamp["parent_tree_id"] == "h0p" and set(stamp["c11_program_hashes"]) == set(SEED_PROGRAM_NAMES)
    assert all(r["metadata"]["identity_stamp"]["parent_tree_id"] == "h0p" for r in a["registry_entries"])
    calls = {c["run_id"]: c for fl in launchers for c in fl.calls}
    base_a = calls[f"{TASK_A}-main-base1"]
    # Delivered as tree files (not the sidecar's seed fallback): every run of the task carries them (and the seed
    # C11 hooks policy, Q2a: H0p = the seed programs + the hooks policy).
    assert {k: v for k, v in base_a["tree"].items() if k in seeds} == seeds
    assert base_a["settings"]["profile"].endswith("+programs") and "seed_programs" not in base_a["settings"]
    d = a["derived_candidate"]
    assert {k: v for k, v in d["generic_tree"].items() if k in seeds} == seeds
    assert d["validation_errors"] == [] and d["screening"]["genericity_verified"] is True
    # Inherited: block 2 starts from the derived generic tree, which still delivers the programs.
    assert b["parent_decision"]["action"] == d["tree_id"] and "start_tree" not in b["parent_decision"]
    base_b = calls[f"{TASK_B}-main-base1"]
    assert {k: v for k, v in base_b["tree"].items() if k in seeds} == seeds
    # The h0p cold start is the stream's reference population (stratum means, incremental value), labelled as such.
    refs = [r for r in stream.archive.h0_outcomes if r["task_id"] == TASK_A]
    assert len(refs) == 1 and refs[0]["start_tree"] == "h0p", stream.archive.h0_outcomes


@needs_tasks
def test_default_start_tree_and_other_arms_are_unchanged(tmp_path: Path) -> None:
    bundles = {TASK_A: _bundle(TASK_A, tmp_path / "b")}
    for name, kw in (("default", {}), ("stock", {"arm": "stock", "start_tree": "h0p"}),
                     ("faithful", {"arm": "faithful", "start_tree": "h0p"})):
        stream = _stream(tmp_path / name)
        launchers: list[FakeLauncher] = []
        rep = stream.run_stream(_tasks(bundles, [TASK_A]), _runner(tmp_path / name, stream, launchers=launchers, **kw))
        assert not rep["errors"], (name, rep)
        a = _staged(tmp_path / name, 0, TASK_A)
        assert a["parent_decision"]["action"] in ("h0", "h2-faithful") and "start_tree" not in a["parent_decision"], name
        trees = [c["tree"] for fl in launchers for c in fl.calls]
        assert trees and not any(k.startswith("programs/") for t in trees for k in t), name
        if name == "default":
            base = next(c for fl in launchers for c in fl.calls if c["run_id"].endswith("-main-base1"))
            assert base["tree"] == {} and not base["settings"]["profile"].endswith("+programs")
            assert all("start_tree" not in r for r in stream.archive.h0_outcomes)


# ── C5: the setting, the flag and the stream identity ───────────────────────────────────────


def _cfg_parts(tmp_path: Path, text: str, **flags: Any) -> CLI.StreamIdentityParts:
    from tests.test_config_and_supply_20261214 import _stream_args, _toml

    cfg = load_config(_toml(tmp_path / f"c{abs(hash(text))}.toml", text), isolated=True)
    return CLI.stream_identity_parts(_stream_args(**flags), cfg, toolchain=None)


def test_start_tree_is_validated_and_enters_the_stream_identity_only_when_set(tmp_path: Path) -> None:
    base = _cfg_parts(tmp_path, "")
    explicit = _cfg_parts(tmp_path, '[stream]\nstart_tree = "h0"\n')
    assert base.settings["start_tree"] == "h0" and base.origin["start_tree"] == "config"
    # Default: the identity is exactly the one recorded before the setting existed.
    assert "start_tree" not in base.identity_extra["settings"]["stream"] and "start_tree" not in base.identity_extra
    assert "start_tree" not in base.legacy_identity
    assert set(base.identity_extra["settings"]["stream"]) == set(DEFAULT_SECTIONS["stream"]) - CLI.OPERATIONAL_STREAM_KEYS - {"start_tree"}
    assert explicit.identity_extra == base.identity_extra and explicit.legacy_identity == base.legacy_identity
    h0p = _cfg_parts(tmp_path, '[stream]\nstart_tree = "h0p"\n')
    flag = _cfg_parts(tmp_path, "", start_tree="h0p")
    assert flag.origin["start_tree"] == "flag" and flag.identity_extra == h0p.identity_extra
    ident = h0p.identity_extra
    assert ident["settings_digest"] != base.identity_extra["settings_digest"] and ident["settings"]["stream"]["start_tree"] == "h0p"
    assert ident["start_tree"] == "h0p" and ident["start_tree_id"] == "tree:" + HT.tree_fingerprint(seed_program_tree())[:16]
    assert h0p.legacy_identity["start_tree"] == "h0p"
    with pytest.raises(ConfigError, match="start_tree"):
        resolve_config(protocol_override={"stream": {"start_tree": "h1"}})
    with pytest.raises(SystemExit):
        _cfg_parts(tmp_path, "", start_tree="h1")


def test_evoh_stream_cli_plumbs_start_tree_to_the_runner_and_the_recorded_identity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                                     capsys: pytest.CaptureFixture[str]) -> None:
    from core.cli import main as evoh_cli_main
    from tests.support.synthetic_manifest import write_synthetic_manifest
    from tests.test_config_and_supply_20261214 import _bundle as _meta_bundle
    from tests.test_config_and_supply_20261214 import _capture_stream, _toml

    seen = _capture_stream(monkeypatch)
    tasks = tmp_path / "tasks"
    _meta_bundle(tasks, "u-1")
    man = write_synthetic_manifest(tmp_path / "m.json", ["u-1"])
    cfg = _toml(tmp_path / "c.toml", "")
    idents = {}
    for name, extra in (("default", []), ("h0p", ["--start-tree", "h0p"])):
        out = tmp_path / name
        argv = ["stream", "--out-dir", str(out), "--tasks-dir", str(tasks), "--manifest", str(man), "--mock",
                "--isolated-config", "--config", str(cfg), *extra]
        assert evoh_cli_main(argv) == 0
        capsys.readouterr()
        assert seen["runner"].cfg.start_tree == ("h0p" if extra else "h0")
        idents[name] = json.loads((out / "stream.json").read_text())["identity"]
    assert "start_tree" not in idents["default"] and "start_tree" not in idents["default"]["settings"]["stream"]
    assert idents["h0p"]["start_tree"] == "h0p" and idents["h0p"]["settings"]["stream"]["start_tree"] == "h0p"
    assert idents["h0p"]["settings_digest"] != idents["default"]["settings_digest"]


def test_the_stream_screens_a_derived_candidate_against_its_parent_tree(monkeypatch: pytest.MonkeyPatch) -> None:
    """The task runner hands the tree the editor started from to `derive_generic_candidate` (delta screening)."""
    import types

    import core.evo_runner as ER

    seen: dict[str, Any] = {}

    def fake_derive(tree: Any, **kw: Any) -> Any:
        seen.update(kw)
        return types.SimpleNamespace(valid=False, generic_tree=None, to_dict=lambda: {})

    monkeypatch.setattr(ER, "derive_generic_candidate", fake_derive)
    runner = ER.EvoTaskRunner.__new__(ER.EvoTaskRunner)
    runner.deps = types.SimpleNamespace(splitter_fn=lambda files: [], splitter_model=None)
    runner.cfg = types.SimpleNamespace(allow_subagents=False)
    ctx = types.SimpleNamespace(task=types.SimpleNamespace(task_id="t", repository="r"), fix_ids=("X",))
    parent = {"policies/programs/p/PROGRAM.md": "parent edit\n"}
    derived, reexec = runner._derive_and_reexecute(ctx, None, None, {"AGENTS.md": "x\n"}, None, parent_tree=parent)
    assert reexec is None and derived is not None
    assert seen["parent_tree"] == parent

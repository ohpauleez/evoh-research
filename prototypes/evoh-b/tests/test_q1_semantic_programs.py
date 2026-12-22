"""Q1 (pre-Stage-B plan, `work/evoh-b/lid-eval/pre-stage-b-plan.md`): semantic sub-tasks in the seed programs.

Stage A showed the programs made almost no model sub-calls in natural use, and those they made asked questions the
kernel could already answer. Q1 gives three seeds a question a rule cannot settle, keeps every claim the program
derives from the answer verifiable, and records the answer for the later analysis without a run-time verdict:

- `triage_build_log`: per failing test, one bounded sub-call (that failure only: its exception and message head and
  its listed production frames) asks for the most likely fault site among the listed frames, or NONE. Records with
  the same site form one defect (`defects`); `rule_defects` is the same grouping by the rule (the first production
  frame). An answer naming an unlisted frame is an abstention for its record.
- `locate_entry_points`: with a method (`method_name` or `Class#method`) and `same_change` not false, one bounded
  sub-call per other entry point (the target's and the candidate's code) asks whether it needs the same change.
- `decode_diagnostic`: the fields and the workspace line are separate claims (`pointer: null` is not an abstention),
  and the kernel's extractor reads the formats executors passed on DEV (labelled coverage 1/11 -> 10/11 messages).

Semantic rows carry `semantic`, `semantic_kind`, no verdict and the private `model_answer` / `rule_answer` /
`test_id` / `target`, only in the program record. Zero provider spend: every sub-model reply is scripted.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
from typing import Any, Callable

import pytest

from core.programs import (
    FAILING_TEST_METHOD_CHARS,
    FAILING_TEST_STATEMENT_CHARS,
    FAULT_SITE_CANDIDATES,
    SUBCALL_LINK_RULES,
    MainDeclarationIndex,
    OracleEvidence,
    ProgramRuntime,
    ProgramSpec,
    _java_package_paths,
    collect_java_sources,
    failing_tests_context,
    fault_site_candidates,
    java_source_index,
    oracle_build_log_triage,
    oracle_diagnostic_fields,
    oracle_java_entry_point,
    parse_build_log,
    parse_diagnostic,
    parse_program_contract,
    run_program_contract_tests,
)
from tests.test_c11_seed_programs_lid import JW, SPG, TPG, _bridge, _direct, _mutated, _rows, _spec, gson_ws, needs_bwrap  # noqa: F401

STP = "com.google.gson.JsonStreamParserTest"
# Four failing tests (frames resolve in the recorded Gson DEV workspace). The rule-only fault site is each stack's first
# production frame; the scripted "right" sub-model below names a deeper frame for two of them.
LOG_FOUR = f"""[ERROR] Tests run: 4, Failures: 0, Errors: 4, Skipped: 0
[ERROR] {STP}.testMalformedInput -- Time elapsed: 0.004 s <<< ERROR!
com.google.gson.JsonIOException: java.io.IOException: stream closed
\tat com.google.gson.JsonStreamParser.hasNext(JsonStreamParser.java:110)
\tat {STP}.testMalformedInput(JsonStreamParserTest.java:100)
\tat java.base/java.lang.reflect.Method.invoke(Method.java:580)

[ERROR] {STP}.testCallingNextBeyondAvailableInput -- Time elapsed: 0.001 s <<< ERROR!
com.google.gson.JsonIOException: java.io.IOException: stream closed
\tat com.google.gson.JsonStreamParser.hasNext(JsonStreamParser.java:110)
\tat com.google.gson.JsonStreamParser.next(JsonStreamParser.java:84)
\tat {STP}.testCallingNextBeyondAvailableInput(JsonStreamParserTest.java:73)

[ERROR] {STP}.testIncompleteInput -- Time elapsed: 0.001 s <<< ERROR!
com.google.gson.JsonSyntaxException: java.io.EOFException: End of input
\tat com.google.gson.internal.Streams.parse(Streams.java:58)
\tat com.google.gson.JsonStreamParser.next(JsonStreamParser.java:89)
\tat {STP}.testIncompleteInput(JsonStreamParserTest.java:94)

[ERROR] com.google.gson.JsonArrayTest.testRemove -- Time elapsed: 0.002 s <<< ERROR!
java.lang.UnsupportedOperationException
\tat java.base/java.util.AbstractList.add(AbstractList.java:153)
\tat com.google.gson.JsonArray.add(JsonArray.java:129)
\tat com.google.gson.JsonArrayTest.testRemove(JsonArrayTest.java:66)
"""
KEY = {t: f"test:{STP}#{t}" for t in ("testMalformedInput", "testCallingNextBeyondAvailableInput", "testIncompleteInput")}
KEY["testRemove"] = "test:com.google.gson.JsonArrayTest#testRemove"
# The scripted sub-model's fault sites, in three answer forms (a name, a list number, a name with its location).
SITES = {"testMalformedInput": "JsonStreamParser.hasNext", "testCallingNextBeyondAvailableInput": "2",
         "testIncompleteInput": "JsonStreamParser.next (JsonStreamParser.java:89)", "testRemove": "JsonArray.add"}
PSR = f"{SPG}/JsonStreamParser.java"


def _site_reply(sites: dict[str, str]) -> Callable[[str], str]:
    def reply(prompt: str) -> str:
        test = re.search(r"Answer for the failure \S+#(\w+)\.$", prompt).group(1)  # type: ignore[union-attr]
        return f"CATEGORY: EXCEPTION\nFAULT_SITE: {sites[test]}"
    return reply


def _triage(log: str, ws: Path, reply: Callable[[str], str], **kw: Any) -> tuple[dict[str, Any], OracleEvidence, list[str], Any]:
    seen: list[str] = []

    def rec(p: str) -> str:
        seen.append(p)
        return reply(p)

    spec = _spec("triage_build_log")
    out, ev = _direct(spec, {"log_text": log}, ws, rec, **kw)
    return out, ev, seen, oracle_build_log_triage(ws, {"log_text": log}, out, spec.content_hash, evidence=ev)


# ── triage_build_log: fault site per failing test, defects by fault site ──────────────────────────


def test_triage_asks_each_failing_test_for_its_fault_site_among_its_candidates_only(gson_ws: Path) -> None:
    out, ev, seen, rep = _triage(LOG_FOUR, gson_ws, _site_reply(SITES))
    assert rep.passed and rep.claims()["answer_verified"], rep.details
    assert len(seen) == 4 and out["sub_calls"] == 4
    second = next(p for p in seen if p.endswith("testCallingNextBeyondAvailableInput."))
    # Bounded: that failure's head, its failing statement and test method, each candidate's code, and the numbered
    # candidates; no other failure and no JDK frame.
    assert second.startswith("Failure record:\nFailing test: com.google.gson.JsonStreamParserTest#testCallingNextBeyondAvailableInput")
    assert "Exception: com.google.gson.JsonIOException: java.io.IOException: stream closed" in second
    assert f"Failing test statements:\n{TPG}/JsonStreamParserTest.java:73:\n    JsonElement unused1 = parser.next();" in second
    assert f"Failing test method ({TPG}/JsonStreamParserTest.java:71):" in second and "assertThrows(NoSuchElementException" in second
    assert f"1. JsonStreamParser.hasNext ({PSR}:110):\nline 110: throw new JsonIOException(e);" in second
    assert f"\n\nCandidate fault sites:\n1. JsonStreamParser.hasNext [frame] ({PSR}:110)\n2. JsonStreamParser.next [frame] ({PSR}:84)" in second
    assert "testMalformedInput" not in second and "Method.invoke" not in second and len(second) <= 16_000
    got = {f["key"]: f for f in out["failures"]}
    inc = got[KEY["testIncompleteInput"]]
    assert inc["listed_frames"] == ["Streams.parse", "JsonStreamParser.next"]
    assert [(c["site"], c["via"]) for c in inc["candidates"]][:3] == [
        ("Streams.parse", "frame"), ("JsonStreamParser.next", "frame"), ("JsonStreamParser.hasNext", "body_call")]
    assert inc["rule_fault_site"] == {"frame": "Streams.parse", "pointer": f"{SPG}/internal/Streams.java:58", "via": "frame"}
    assert inc["rule_fault_site_frame"] == {"frame": "Streams.parse", "pointer": f"{SPG}/internal/Streams.java:58"}
    # The three answer forms resolve to listed candidates, each with its own pointer and provenance.
    assert got[KEY["testCallingNextBeyondAvailableInput"]]["lm_fault_site"] == {
        "frame": "JsonStreamParser.next", "pointer": f"{PSR}:84", "via": "frame", "lm_call": 2}
    assert inc["lm_fault_site"] == {"frame": "JsonStreamParser.next", "pointer": f"{PSR}:89", "via": "frame", "lm_call": 3}
    # Round robin across test classes: JsonArrayTest's only failure is asked second, before JsonStreamParserTest's
    # second and third (call order malformed, remove, callingNext, incomplete); the listing stays in log order.
    assert [c["item"].rsplit("#", 1)[1] for c in out["lm_calls"]] == [
        "testMalformedInput", "testRemove", "testCallingNextBeyondAvailableInput", "testIncompleteInput"]
    assert [f["key"] for f in out["failures"]] == list(KEY.values())
    assert {k: out[k] for k in ("records_total", "records_asked", "test_classes_total", "test_classes_asked")} == {
        "records_total": 4, "records_asked": 4, "test_classes_total": 2, "test_classes_asked": 2} and "omitted_failures" not in out


ASSERTION_LOG = """[ERROR] com.google.gson.JsonPrimitiveTest.testBoolean -- Time elapsed: 0.001 s <<< FAILURE!
java.lang.AssertionError: expected:<true> but was:<false>
\tat org.junit.Assert.fail(Assert.java:89)
\tat com.google.gson.JsonPrimitiveTest.testBoolean(JsonPrimitiveTest.java:50)
"""
JP = f"{SPG}/JsonPrimitive.java"


def test_an_assertion_failure_without_production_frames_asks_about_the_methods_its_failing_line_calls(gson_ws: Path) -> None:
    """Q1b: no production frame (most assertion failures) no longer means no question: the failing statement
    `assertThat(json.getAsBoolean()).isTrue();` names the options, then the test method, then one hop."""
    out, ev, seen, rep = _triage(ASSERTION_LOG, gson_ws, lambda p: "CATEGORY: ASSERTION_FAILURE\nFAULT_SITE: 1")
    assert rep.passed, rep.details
    (f,) = out["failures"]
    assert f["listed_frames"] == [] and f["rule_fault_site_frame"] == {"frame": "NONE", "pointer": None}
    assert [(c["site"], c["pointer"], c["via"]) for c in f["candidates"]] == [
        ("JsonPrimitive.getAsBoolean", f"{JP}:114", "line_call"), ("JsonPrimitive.isBoolean", f"{JP}:103", "body_call"),
        ("JsonElement.getAsString", f"{SPG}/JsonElement.java:251", "hop"), ("JsonPrimitive.getAsString", f"{JP}:159", "hop")]
    assert f["rule_fault_site"] == {"frame": "JsonPrimitive.getAsBoolean", "pointer": f"{JP}:114", "via": "line_call"}
    assert f["lm_fault_site"] == {"frame": "JsonPrimitive.getAsBoolean", "pointer": f"{JP}:114", "via": "line_call", "lm_call": 0}
    assert len(seen) == 1 and "assertThat(json.getAsBoolean()).isTrue();" in seen[0] and "public boolean getAsBoolean()" in seen[0]
    assert f"{JP}:114" in out["pointers"] and f"{JP}:114" in rep.verified  # a declaration line, verified as a candidate's
    (row,) = [r for r in _rows(rep.subcall_checks) if r["oracle_kind"] == "triage_fault_site"]
    assert (row["model_answer"], row["rule_answer"], row["rule_answer_frame"]) == ("JsonPrimitive.getAsBoolean",) * 2 + ("NONE",)
    assert [o["via"] for o in row["options"]] == ["line_call", "body_call", "hop", "hop"] and row["linked"]
    # Program-claimed candidates the kernel did not derive are rejected.
    for mutate in (lambda o: o["failures"][0]["candidates"].pop(), lambda o: o["failures"][0]["candidates"].reverse(),
                   lambda o: o["failures"][0]["candidates"][1].update(via="line_call")):
        bad = json.loads(json.dumps(out))
        mutate(bad)
        r = oracle_build_log_triage(gson_ws, {"log_text": ASSERTION_LOG}, bad, "h", evidence=ev)
        assert not r.passed and "candidates are not the kernel's" in [d.get("reason") for d in r.details]


def test_calls_resolve_only_to_classes_the_test_file_or_the_callers_file_names(gson_ws: Path) -> None:
    """Name resolution is filtered: `getAsBoolean` is declared by JsonPrimitive, JsonElement, JsonArray and others,
    but the test file names only some of them; a hop keeps the callees whose class the caller's file names."""
    ctx = failing_tests_context(ASSERTION_LOG, gson_ws)
    (entry,) = ctx.values()
    assert "JsonPrimitive" in entry["named_types"] and "JsonArray" not in entry["named_types"]
    index = java_source_index(gson_ws)
    main = MainDeclarationIndex.build(collect_java_sources(gson_ws)[0])
    owners = {i[1] for i in main.by_name["getAsBoolean"]}
    assert {"JsonPrimitive", "JsonArray", "JsonElement"} <= owners
    (rec,) = [r for r in parse_build_log(ASSERTION_LOG)]
    cands = fault_site_candidates(rec, index, _java_package_paths(index), main, entry)
    assert [c["site"] for c in cands if c["via"] == "line_call"] == ["JsonPrimitive.getAsBoolean"]  # not JsonArray's
    # Without the filter (every class named), the same statement lists every getAsBoolean; the cap holds.
    every = {**entry, "named_types": sorted({i[1] for ids in main.by_name.values() for i in ids if i[1]})}
    wide = fault_site_candidates(rec, index, _java_package_paths(index), main, every)
    assert len(cands) < len(wide) <= FAULT_SITE_CANDIDATES and {c["site"] for c in wide if c["via"] == "line_call"} >= {
        "JsonArray.getAsBoolean", "JsonPrimitive.getAsBoolean"}
    # The hop: JsonPrimitive.getAsBoolean calls isBoolean and getAsString; JsonPrimitive.java names JsonElement (its
    # superclass), so JsonElement.getAsString is kept; a callee class the caller's file does not name is dropped.
    assert "JsonElement" in main.file_types[JP] and "JsonArray" not in main.file_types[JP]
    assert "JsonArray.getAsString" not in [c["site"] for c in cands]
    assert len(fault_site_candidates(rec, index, _java_package_paths(index), main, entry, cap=2)) == 2


def test_the_failing_tests_context_reads_only_test_methods_the_log_names_from_the_test_roots(gson_ws: Path, tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    shutil.copytree(gson_ws / "gson" / "src" / "main", ws / "gson" / "src" / "main")
    test_dir = ws / "gson" / "src" / "test" / "java" / "com" / "google" / "gson"
    test_dir.mkdir(parents=True)
    shutil.copyfile(gson_ws / TPG / "JsonPrimitiveTest.java", test_dir / "JsonPrimitiveTest.java")
    secret = tmp_path / "Secret.java"
    secret.write_text("package com.google.gson;\nclass LinkedTest { void testX() { leak(\"SECRET-CONTENT\"); } }\n")
    (test_dir / "LinkedTest.java").symlink_to(secret)
    log = (ASSERTION_LOG
           # a production class (never a test source), a test class that does not exist, a symlinked test file, and a
           # frame whose class names a path outside the test roots
           + "[ERROR] com.google.gson.JsonArray.add -- Time elapsed: 0.001 s <<< ERROR!\njava.lang.IllegalStateException\n"
           "\tat com.google.gson.JsonArray.add(JsonArray.java:129)\n"
           + "[ERROR] com.google.gson.MissingTest.testGone -- Time elapsed: 0.001 s <<< FAILURE!\njava.lang.AssertionError\n"
           "\tat com.google.gson.MissingTest.testGone(MissingTest.java:3)\n"
           + "[ERROR] com.google.gson.LinkedTest.testX -- Time elapsed: 0.001 s <<< FAILURE!\njava.lang.AssertionError\n"
           "\tat com.google.gson.LinkedTest.testX(LinkedTest.java:2)\n"
           + "[ERROR] etc.passwd.EvilTest.testY -- Time elapsed: 0.001 s <<< FAILURE!\njava.lang.AssertionError\n"
           "\tat ...etc.passwd.EvilTest.testY(EvilTest.java:1)\n")
    ctx = failing_tests_context(log, ws, locality="unbounded")
    assert list(ctx) == ["test:com.google.gson.JsonPrimitiveTest#testBoolean"]
    entry = ctx["test:com.google.gson.JsonPrimitiveTest#testBoolean"]
    assert entry["test_file"] == f"{TPG}/JsonPrimitiveTest.java" and entry["statements"] == [
        {"file": f"{TPG}/JsonPrimitiveTest.java", "line": 50, "text": "    assertThat(json.getAsBoolean()).isTrue();"}]
    assert entry["method"]["start_line"] == 45 and entry["method"]["text"].strip().startswith("@Test")
    assert entry["file_text"] == (test_dir / "JsonPrimitiveTest.java").read_text()
    assert "SECRET-CONTENT" not in json.dumps(ctx)
    assert "file_text" not in failing_tests_context(log, ws)[f"test:com.google.gson.JsonPrimitiveTest#testBoolean"]
    # Bounded by the declared caps.
    long = ws / "gson" / "src" / "test" / "java" / "com" / "google" / "gson" / "LongTest.java"
    long.write_text("package com.google.gson;\npublic class LongTest {\n  @Test public void testLong() {\n"
                    + "".join(f"    check({i});\n" for i in range(800)) + "  }\n}\n")
    lctx = failing_tests_context("[ERROR] com.google.gson.LongTest.testLong -- Time elapsed: 0 s <<< FAILURE!\n"
                                 "java.lang.AssertionError\n\tat com.google.gson.LongTest.testLong(LongTest.java:400)\n", ws)
    (le,) = lctx.values()
    assert len(le["method"]["text"]) == FAILING_TEST_METHOD_CHARS and le["method"]["truncated"]
    assert len(le["statements"]) == 1 and len(le["statements"][0]["text"]) <= FAILING_TEST_STATEMENT_CHARS
    # The program contract declares the source; the contract parser refuses one it does not know.
    assert _spec("triage_build_log").contract.context_sources == "java_main+failing_tests"  # type: ignore[union-attr]
    md = _spec("triage_build_log").program_md.replace("Context sources: java_main+failing_tests", "Context sources: java_main+hidden_tests")
    assert any("unknown context sources" in e for e in parse_program_contract(md, name="t")[1])


def test_failing_tests_group_into_defects_by_the_sub_models_and_by_the_rules_fault_sites(gson_ws: Path) -> None:
    out, _ev, _seen, rep = _triage(LOG_FOUR, gson_ws, _site_reply(SITES))
    assert rep.passed

    def groups(defects: list[dict[str, Any]]) -> list[tuple[str, list[str]]]:
        return [(d["fault_site"]["frame"], [k.rsplit("#", 1)[1] for k in d["records"]]) for d in defects]

    assert groups(out["defects"]) == [("JsonStreamParser.hasNext", ["testMalformedInput"]),
                                      ("JsonStreamParser.next", ["testCallingNextBeyondAvailableInput", "testIncompleteInput"]),
                                      ("JsonArray.add", ["testRemove"])]
    assert groups(out["rule_defects"]) == [("JsonStreamParser.hasNext", ["testMalformedInput", "testCallingNextBeyondAvailableInput"]),
                                           ("Streams.parse", ["testIncompleteInput"]), ("JsonArray.add", ["testRemove"])]
    assert [d["id"] for d in out["defects"]] == ["D1", "D2", "D3"]
    assert out["defects"][1]["fault_site"]["pointer"] == f"{PSR}:84"  # the first record's pointer of that site
    # The contract's composition case: a 2-defect log gives two defects with distinct fault sites when the sub-model
    # answers right, and one defect per failing test when it answers nothing.
    spec = _spec("triage_build_log")
    comp = next(c for c in spec.contract.tests if c.expect.get("distinct_fault_sites"))  # type: ignore[union-attr]
    log = comp.args[0]["log_text"]
    right = {"testMalformedInput": "JsonStreamParser.hasNext", "testCallingNextBeyondAvailableInput": "JsonStreamParser.hasNext",
             "testRemove": "JsonArray.add"}
    two, _e, _s, r2 = _triage(log, gson_ws, _site_reply(right))
    assert r2.passed and comp.expect["defects"] == comp.expect["distinct_fault_sites"] == 2
    assert [(d["fault_site"]["frame"], len(d["records"])) for d in two["defects"]] == [("JsonStreamParser.hasNext", 2), ("JsonArray.add", 1)]
    none, _e, _s, r0 = _triage(log, gson_ws, lambda p: "I do not know.")
    assert r0.passed and [d["fault_site"] for d in none["defects"]] == [{"frame": "NONE", "pointer": None}] * 3
    assert all(f["lm_fault_site"]["abstained"] for f in none["failures"])


def test_an_unlisted_fault_site_is_an_abstention_and_the_oracle_rejects_every_wrong_site_claim(gson_ws: Path) -> None:
    sites = dict(SITES, testMalformedInput="Assert.fail", testRemove="NONE")
    out, ev, _seen, rep = _triage(LOG_FOUR, gson_ws, _site_reply(sites))
    assert rep.passed, rep.details
    got = {f["key"]: f for f in out["failures"]}
    assert got[KEY["testMalformedInput"]]["lm_fault_site"] == {"frame": None, "pointer": None, "abstained": True,
                                                               "reason": "the answer names no listed candidate", "lm_call": 0}
    assert got[KEY["testRemove"]]["lm_fault_site"] == {"frame": "NONE", "pointer": None, "lm_call": 1}
    assert [d["fault_site"]["frame"] for d in out["defects"]] == ["NONE", "JsonStreamParser.next", "NONE"]

    def reasons(mutate: Callable[[dict[str, Any]], None]) -> list[str]:
        bad = json.loads(json.dumps(out))
        mutate(bad)
        r = oracle_build_log_triage(gson_ws, {"log_text": LOG_FOUR}, bad, "h", evidence=ev)
        assert not r.passed
        return [str(d.get("reason")) for d in r.details if not d.get("ok")]

    def site(key: str, value: dict[str, Any]) -> Callable[[dict[str, Any]], None]:
        return lambda o: next(f for f in o["failures"] if f["key"] == KEY[key]).update(lm_fault_site=value)

    # A frame the record does not list; a listed frame with another frame's pointer; a site the sub-call did not give.
    assert reasons(site("testMalformedInput", {"frame": "Assert.fail", "pointer": None, "lm_call": 0}))[0].startswith(
        "lm_fault_site names no listed candidate")
    assert "is not the listed candidate's" in reasons(site("testIncompleteInput", {"frame": "JsonStreamParser.next",
                                                                                   "pointer": f"{PSR}:84", "lm_call": 3}))[0]
    assert "is not the sub-call's answer" in reasons(site("testRemove", {"frame": "JsonArray.add", "pointer": f"{SPG}/JsonArray.java:129",
                                                                         "lm_call": 1}))[0]
    assert "is not the sub-call's answer" in reasons(site("testMalformedInput", {"frame": "JsonStreamParser.hasNext",
                                                                                 "pointer": f"{PSR}:110", "lm_call": 0}))[0]
    # The same answer, taken from another failure's sub-call.
    assert reasons(site("testCallingNextBeyondAvailableInput", {"frame": "JsonStreamParser.next", "pointer": f"{PSR}:84",
                                                                "lm_call": 3})) == ["lm_fault_site's sub-call is not about this failure"]
    # The grouping is computed, not claimed: merged or relabelled defects are rejected.
    assert reasons(lambda o: o["defects"][0]["records"].append(KEY["testRemove"])) == ["defects do not follow from the per-record fault sites"]
    assert reasons(lambda o: o["rule_defects"].pop()) == ["rule_defects do not follow from the per-record fault sites"]
    assert reasons(lambda o: o["failures"][0].update(listed_frames=["JsonStreamParser.next"]))[0] == "listed_frames are not the kernel's"


def test_fault_site_rows_are_semantic_linked_and_carry_the_private_fields(gson_ws: Path) -> None:
    out, ev, _seen, rep = _triage(LOG_FOUR, gson_ws, _site_reply(SITES))
    rows = _rows(rep.subcall_checks)
    sites = [r for r in rows if r["oracle_kind"] == "triage_fault_site"]
    assert len(sites) == 4 and len(rows) == 8  # with a labelled category check per call
    assert all(r["semantic"] is True and r["semantic_kind"] == "fault_site" and r["oracle_passed"] is None
               and r["ground_truth"] is None and r["linked"] and r["input_digest"] and r["input_chars"] and r["locality"] == "bounded"
               for r in sites)
    assert [(r["item"], r["model_answer"], r["rule_answer"], r["test_id"]) for r in sites] == [
        (KEY["testMalformedInput"], "JsonStreamParser.hasNext", "JsonStreamParser.hasNext", f"{STP}#testMalformedInput"),
        (KEY["testRemove"], "JsonArray.add", "JsonArray.add", "com.google.gson.JsonArrayTest#testRemove"),
        (KEY["testCallingNextBeyondAvailableInput"], "JsonStreamParser.next", "JsonStreamParser.hasNext",
         f"{STP}#testCallingNextBeyondAvailableInput"),
        (KEY["testIncompleteInput"], "JsonStreamParser.next", "Streams.parse", f"{STP}#testIncompleteInput")]
    assert all(r["semantic"] is False and r["oracle_passed"] is True for r in rows if r["oracle_kind"] == "build_failure_category")
    # A program that declares a reply for another failure: unlinked, still recorded.
    cheat = _mutated("triage_build_log", 'lm_calls.append({"call": call, "item": f["key"]})',
                     'lm_calls.append({"call": call, "item": failures[0]["key"]})')
    cout, cev = _direct(cheat, {"log_text": LOG_FOUR}, gson_ws, _site_reply(SITES))
    crows = _rows(oracle_build_log_triage(gson_ws, {"log_text": LOG_FOUR}, cout, "h", evidence=cev).subcall_checks)
    assert [r["linked"] for r in crows if r["oracle_kind"] == "triage_fault_site"] == [True, False, False, False]
    assert {r["link_reason"] for r in crows if not r["linked"]} == {"item not named in the dispatched input"}
    for kind in {r["oracle_kind"] for r in rows}:
        assert kind in SUBCALL_LINK_RULES


def test_unbounded_triage_sends_the_whole_log_test_file_and_candidate_files_with_the_same_question(gson_ws: Path) -> None:
    bounded = _triage(LOG_FOUR, gson_ws, _site_reply(SITES))
    unbounded = _triage(LOG_FOUR, gson_ws, _site_reply(SITES), locality="unbounded")
    test_text = (gson_ws / TPG / "JsonStreamParserTest.java").read_text()
    for b, u in zip(bounded[2], unbounded[2]):
        tail = b[b.index("\n\nCandidate fault sites:"):]
        # A strict superset: the whole bounded input first, then the whole log and files, then the same question.
        assert u.startswith(b[:-len(tail)] + "\n\nBuild log (whole):\n" + LOG_FOUR) and u.endswith(tail) and len(u) > len(b)
        if f"[frame] ({PSR}:" in u:
            assert f"Source file {PSR} (whole file):\n" + (gson_ws / PSR).read_text() in u
    rows = _rows(unbounded[3].subcall_checks)
    assert rows and all((r["prompt_superset"], r["prompt_log_windowed"], r["prompt_sources_included"]) == (True, False, True)
                        for r in rows)
    assert all(not (r["prompt_superset"] or r["prompt_log_windowed"] or r["prompt_sources_included"])
               for r in _rows(bounded[3].subcall_checks))
    stp = [u for u in unbounded[2] if "JsonStreamParserTest#" in u]
    assert stp and all(f"Test file {TPG}/JsonStreamParserTest.java (whole file):\n{test_text}" in u for u in stp)
    assert all(test_text not in b for b in bounded[2])
    assert bounded[0]["defects"] == unbounded[0]["defects"]
    assert [f["candidates"] for f in bounded[0]["failures"]] == [f["candidates"] for f in unbounded[0]["failures"]]
    assert {r.locality for r in unbounded[3].subcall_checks} == {"unbounded"}


def test_triage_asks_at_most_its_declared_twelve_sub_calls(gson_ws: Path) -> None:
    spec = _spec("triage_build_log")
    assert (spec.limits.max_sub_calls, spec.limits.max_fan_out) == (12, 6)
    log = "".join(f"[ERROR] com.google.gson.JsonPrimitiveTest.testCase{i} -- Time elapsed: 0 s <<< FAILURE!\n"
                  "java.lang.AssertionError\n\tat com.google.gson.JsonPrimitiveTest.testBoolean(JsonPrimitiveTest.java:50)\n"
                  for i in range(14))
    out, _ev, seen, rep = _triage(log, gson_ws, lambda p: "CATEGORY: ASSERTION_FAILURE\nFAULT_SITE: 1")
    assert rep.passed and len(seen) == out["sub_calls"] == 12 and out["omitted_failures"] == 2
    assert len(out["defects"]) == 1 and len(out["defects"][0]["records"]) == 12  # one method, one defect


def _composite_log(n_first: int = 13) -> str:
    """A long run of one test class's failures, then two failures of another (a composite's second constituent)."""
    first = "".join(f"[ERROR] com.google.gson.JsonPrimitiveTest.testCase{i} -- Time elapsed: 0 s <<< FAILURE!\n"
                    "java.lang.AssertionError\n\tat com.google.gson.JsonPrimitiveTest.testBoolean(JsonPrimitiveTest.java:50)\n"
                    for i in range(n_first))
    return first + LOG_FOUR.split("\n", 1)[1].split("\n\n[ERROR] com.google.gson.JsonStreamParserTest.testIncompleteInput")[0] + "\n"


def test_a_late_test_class_is_listed_and_asked_round_robin_not_dropped(gson_ws: Path) -> None:
    """Review fix (composition): 13 failures of one test class come first, then two of another. Before, only the
    first 12 records were listed and asked, so the late class got nothing (recall 0, only in composites). Now records
    and sub-calls go round robin across test classes; the counts say what was left out."""
    log = _composite_log()
    out, ev, seen, rep = _triage(log, gson_ws, lambda p: "CATEGORY: EXCEPTION\nFAULT_SITE: 1")
    assert rep.passed, [d for d in rep.details if not d.get("ok")]
    keys = [f["key"] for f in out["failures"]]
    late = [KEY["testMalformedInput"], KEY["testCallingNextBeyondAvailableInput"]]
    pos = {k: log.index(k.split(":", 1)[1].replace("#", ".") + " ") for k in keys}
    assert len(keys) == 12 and all(k in keys for k in late) and keys == sorted(keys, key=pos.get)  # listed in log order
    asked = [c["item"] for c in out["lm_calls"]]
    assert asked[:4] == ["test:com.google.gson.JsonPrimitiveTest#testCase0", late[0],
                         "test:com.google.gson.JsonPrimitiveTest#testCase1", late[1]]
    assert {k: out[k] for k in ("records_total", "records_asked", "omitted_failures", "test_classes_total", "test_classes_asked")} == {
        "records_total": 15, "records_asked": 12, "omitted_failures": 3, "test_classes_total": 2, "test_classes_asked": 2}
    # The kernel recomputes the selection, the call order and the counts.
    def reasons(mutate: Callable[[dict[str, Any]], None]) -> list[str]:
        bad = json.loads(json.dumps(out))
        mutate(bad)
        r = oracle_build_log_triage(gson_ws, {"log_text": log}, bad, "h", evidence=ev)
        assert not r.passed
        return [str(d.get("reason")) for d in r.details if not d.get("ok")]

    assert "the listed records are not the first ones in round-robin order across test classes" in reasons(
        lambda o: o["failures"].pop(next(i for i, f in enumerate(o["failures"]) if f["key"] == late[1])))
    assert "test_classes_asked 1 != kernel 2" in reasons(lambda o: o.update(test_classes_asked=1))
    assert "the sub-calls do not follow the round-robin order across test classes" in reasons(
        lambda o: o["lm_calls"].reverse())


def test_the_output_bound_trims_candidates_before_it_drops_a_record(gson_ws: Path) -> None:
    """With an output bound the twelve records' full candidate lists exceed (here 17,000 characters, a declared
    limit), the program lists fewer candidates per record (the first ones, counting the rest) instead of dropping
    records; records go only when one candidate each is still too much (15,000)."""
    spec = _spec("triage_build_log")
    log = _composite_log()

    def run(cap: int) -> tuple[dict[str, Any], OracleEvidence, ProgramSpec]:
        md = re.sub(r"- `max_output_chars`: \d+", f"- `max_output_chars`: {cap}", spec.program_md)
        small = ProgramSpec.from_texts("triage_build_log", spec.program_py, md)
        o, e = _direct(small, {"log_text": log}, gson_ws, lambda p: "CATEGORY: EXCEPTION\nFAULT_SITE: 1")
        return o, e, small

    out, ev, small = run(17_000)
    assert len(json.dumps(out)) <= 17_000 and len(out["failures"]) == 12 and out["omitted_failures"] == 3
    trimmed = [f for f in out["failures"] if f.get("candidates_omitted")]
    assert trimmed and all(len(f["candidates"]) == 2 for f in trimmed)
    tight, tev, tspec = run(15_000)
    assert len(tight["failures"]) == 11 and tight["omitted_failures"] == 4
    assert all(len(f.get("candidates", [])) <= 1 and "listed_frames" not in f for f in tight["failures"])
    assert oracle_build_log_triage(gson_ws, {"log_text": log}, tight, tspec.content_hash, evidence=tev).passed
    rep = oracle_build_log_triage(gson_ws, {"log_text": log}, out, small.content_hash, evidence=ev)
    assert rep.passed, [d for d in rep.details if not d.get("ok")]
    bad = json.loads(json.dumps(out))
    bad["failures"][0]["candidates_omitted"] = bad["failures"][0].get("candidates_omitted", 0) + 1
    assert "candidates are not the kernel's" in [d.get("reason") for d in
                                                 oracle_build_log_triage(gson_ws, {"log_text": log}, bad, "h", evidence=ev).details]


def test_rejection_reasons_never_echo_a_sub_models_answer_to_the_executor(gson_ws: Path) -> None:
    """Review fix: an oracle reason about a sub-model's answer is a fixed text with the record key; the claimed and
    the replied answers go to the private `detail` only, which `executor_view` never shows."""
    from core.programs import ProgramResult

    out, ev, _seen, _rep = _triage(LOG_FOUR, gson_ws, _site_reply(dict(SITES, testRemove="NONE")))
    bad = json.loads(json.dumps(out))
    next(f for f in bad["failures"] if f["key"] == KEY["testRemove"]).update(
        lm_fault_site={"frame": "JsonArray.add", "pointer": f"{SPG}/JsonArray.java:129", "via": "frame", "lm_call": 1})
    rep = oracle_build_log_triage(gson_ws, {"log_text": LOG_FOUR}, bad, "h", evidence=ev)
    (row,) = [d for d in rep.details if not d.get("ok") and d.get("pointer") == KEY["testRemove"]]
    assert (row["pointer"], row["reason"]) == (KEY["testRemove"], "lm_fault_site is not the sub-call's answer")
    assert "JsonArray.add" in row["detail"] and "NONE" in row["detail"]
    res = ProgramResult(program_name="triage_build_log", program_hash="h", ok=True, abstained=False, output=bad, pointers=(),
                        verified_pointers=(), invalid_pointers=rep.invalid, sub_calls_used=4, wall_s=0.0, oracle_verified=False,
                        oracle_kind=rep.oracle, oracle_details=rep.details, accepted=False)
    view = json.dumps(res.executor_view())
    assert "lm_fault_site is not the sub-call's answer" in view and "JsonArray.add" not in view and "detail" not in view
    # The same for a same-change claim.
    args = {"class_name": "JsonWriter#value(long)"}
    lout, lev, _s, _r = _locate(args, gson_ws, _same)
    lbad = json.loads(json.dumps(lout))
    entry = next(e for e in lbad["entry_points"] if e.get("lm_same_change") == "no")
    entry["lm_same_change"] = "yes"
    (lrow,) = [d for d in oracle_java_entry_point(gson_ws, args, lbad, "h", evidence=lev).details if not d.get("ok")]
    assert lrow["reason"] == "lm_same_change is not the sub-call's answer" and "'yes'" in lrow["detail"]


def test_the_locality_flags_compare_a_whole_file_as_the_program_received_it(gson_ws: Path, tmp_path: Path) -> None:
    """A CRLF source file: the kernel looks for the file the program received (raw line ends kept), not for a
    newline-normalised read of it, which no dispatched input holds."""
    ws = tmp_path / "ws"
    shutil.copytree(gson_ws, ws)
    p = ws / JW
    p.write_bytes(p.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    _o, _e, seen, rep = _locate({"class_name": "JsonWriter#value(long)"}, ws, _same, locality="unbounded")
    rows = _rows(rep.subcall_checks)
    assert seen and all(p.read_text() not in s for s in seen)  # the normalised text is not what was sent
    assert rows and all((r["prompt_superset"], r["prompt_sources_included"]) == (True, True) for r in rows)


def test_every_unbounded_input_is_a_strict_superset_of_the_bounded_one(gson_ws: Path) -> None:
    """Review fix (locality): the unbounded input holds the whole bounded input, then the whole sources up to the
    declared bound, so the manipulation only adds context. Each check row records it (content-free flags)."""
    # triage, with a log longer than the bound: the bounded content stays, the log is windowed, no file fits.
    pad = "".join(f"[INFO] Download {i}: org.example:artifact-{i}:1.0 ({'x' * 200})\n" for i in range(700))
    big = pad + LOG_FOUR
    b, _bev, b_seen, _brep = _triage(big, gson_ws, _site_reply(SITES))
    u, _uev, u_seen, urep = _triage(big, gson_ws, _site_reply(SITES), locality="unbounded")
    for bp, up in zip(b_seen, u_seen):
        tail = bp[bp.index("\n\nCandidate fault sites:"):]
        assert up.startswith(bp[:-len(tail)] + "\n\nBuild log (window around the failure):\n") and up.endswith(tail)
    assert all((r["prompt_superset"], r["prompt_log_windowed"], r["prompt_sources_included"]) == (True, True, False)
               for r in _rows(urep.subcall_checks))
    # locate (same change and relation-only), decode and profile: the bounded body, then the whole file.
    for args in ({"class_name": "JsonWriter#value(long)"}, {"class_name": "JsonWriter", "method_name": "value", "classify_with_lm": True}):
        _lb, _e, lb_seen, _r = _locate(args, gson_ws, _same)
        _lu, _e, lu_seen, lrep = _locate(args, gson_ws, _same, locality="unbounded")
        for bp, up in zip(lb_seen, lu_seen):
            q = bp[bp.rindex("\n"):]
            assert up.startswith(bp[:-len(q)]) and up.endswith(q) and (gson_ws / JW).read_text() in up
        assert all((r["prompt_superset"], r["prompt_sources_included"]) == (True, True) for r in _rows(lrep.subcall_checks))
    msg = {"message": "java.lang.AssertionError: expected:<1> but was:<2>\n\tat com.google.gson.stream.JsonWriter.value(JsonWriter.java:617)\n"}
    dspec = _spec("decode_diagnostic")
    for loc in ("bounded", "unbounded"):
        seen: list[str] = []
        o, e = _direct(dspec, msg, gson_ws, lambda p: seen.append(p) or "EXCEPTION: NONE", locality=loc)
        rows = _rows(oracle_diagnostic_fields(gson_ws, msg, o, "h", evidence=e).subcall_checks)
        flags = {(r["prompt_superset"], r["prompt_sources_included"]) for r in rows}
        assert flags == ({(False, False)} if loc == "bounded" else {(True, True)})
        if loc == "bounded":
            bounded_body = seen[0][:seen[0].rindex("\n\nExtract")]
        else:
            assert seen[0].startswith(bounded_body + "\n\nSource file ")
    from core.programs import oracle_profile_hotspot
    from tests.test_c11_seed_programs_lid import PROFILE, _profile_reply

    pspec = _spec("profile_hotspots")
    o, e = _direct(pspec, {"profile_text": PROFILE}, gson_ws, _profile_reply(), locality="unbounded")
    prows = _rows(oracle_profile_hotspot(gson_ws, {"profile_text": PROFILE}, o, "h", evidence=e).subcall_checks)
    assert prows and all((r["prompt_superset"], r["prompt_sources_included"]) == (True, True) for r in prows)


# ── locate_entry_points: the same-change question ─────────────────────────────────────────────


def _locate(args: dict[str, Any], ws: Path, reply: Callable[[str], str], **kw: Any) -> tuple[dict[str, Any], OracleEvidence, list[str], Any]:
    seen: list[str] = []

    def rec(p: str) -> str:
        seen.append(p)
        return reply(p)

    spec = _spec("locate_entry_points")
    out, ev = _direct(spec, args, ws, rec, **kw)
    return out, ev, seen, oracle_java_entry_point(ws, args, out, spec.content_hash, evidence=ev)


def _same(prompt: str) -> str:
    """A scripted sub-model: the numeric overloads of `value` need the target's change, the others do not."""
    cand = re.search(r"^Candidate: value\((\w+)", prompt, re.M)
    return "SAME_CHANGE: " + ("YES" if cand and cand.group(1) in ("double", "float", "long", "Number") else "NO")


def test_a_named_method_asks_each_other_entry_point_whether_it_needs_the_same_change(gson_ws: Path) -> None:
    out, ev, seen, rep = _locate({"class_name": "JsonWriter#value(long)"}, gson_ws, _same)
    assert rep.passed and rep.claims()["answer_verified"], rep.details
    assert out["same_change_target"] == {"method": "value", "params": "long value", "pointer": f"{JW}:614"}
    # Six other overloads, at most `max_sub_calls` (4) asked, in entry order; the rest are reported, not asked.
    assert len(seen) == out["sub_calls"] == 4 and out["same_change_omitted"] == 2
    asked = [e for e in out["entry_points"] if "lm_same_change" in e]
    assert [(e["params"], e["lm_same_change"], e["lm_call"]) for e in asked] == [
        ("String value", "no", 0), ("boolean value", "no", 1), ("Boolean value", "no", 2), ("float value", "yes", 3)]
    assert not any("lm_same_change" in e for e in out["entry_points"] if e["pointer"] == f"{JW}:614")
    # Bounded input: the target's and the candidate's declarations, the question; never the rest of the file.
    p = seen[3]
    assert p.startswith(f"Target method (being changed): JsonWriter.value(long value) declared in {JW}:614\n"
                        f"Candidate: value(float value) declared in {JW}:")
    assert "out.write(Long.toString(value));" in p and "public JsonWriter value(float value)" in p
    assert p.endswith("\nDoes the candidate need the same change as the target? Reply SAME_CHANGE: YES or NO.")
    assert "public JsonWriter name(" not in p and len(p) < 4000
    # `method_name` with the method and no parameter types: the first declaration in file order is the target.
    out2, _e, _s, rep2 = _locate({"class_name": "JsonWriter", "method_name": "value"}, gson_ws, _same)
    assert rep2.passed and out2["same_change_target"]["pointer"] == f"{JW}:527"


def test_same_change_rows_are_semantic_with_the_rule_answer_and_link_to_target_and_candidate(gson_ws: Path) -> None:
    _out, _ev, _seen, rep = _locate({"class_name": "JsonWriter#value(long)"}, gson_ws, _same)
    rows = _rows(rep.subcall_checks)
    assert len(rows) == 4 and all(r["oracle_kind"] == "locate_same_change" for r in rows)
    assert all(r["semantic"] is True and r["semantic_kind"] == "same_change" and r["oracle_passed"] is None and r["ground_truth"] is None
               and r["linked"] and r["link_reason"] == "" and r["input_digest"] for r in rows)
    assert [r["model_answer"] for r in rows] == ["no", "no", "no", "yes"]
    assert {r["rule_answer"] for r in rows} == {"yes"}  # the rule-only baseline: overloads need the same change
    assert {r["target"] for r in rows} == {f"JsonWriter.value@{JW}:614"} and rows[0]["item"].startswith("value@")
    assert "locate_same_change" in SUBCALL_LINK_RULES
    # A prompt that no longer names the target: every row unlinked (recorded, never linked).
    blind = _mutated("locate_entry_points", '"Target method (being changed): {}.{}({}) declared in {}\\n"',
                     '"Target method: {}.{}({}) at {}\\n"')
    bout, bev = _direct(blind, {"class_name": "JsonWriter#value(long)"}, gson_ws, _same)
    brows = _rows(oracle_java_entry_point(gson_ws, {"class_name": "JsonWriter#value(long)"}, bout, "h", evidence=bev).subcall_checks)
    assert len(brows) == 4 and not any(r["linked"] for r in brows)


def test_the_oracle_rejects_a_wrong_target_or_a_same_change_answer_the_sub_call_did_not_give(gson_ws: Path) -> None:
    args = {"class_name": "JsonWriter", "method_name": "value(long)"}
    out, ev, _seen, rep = _locate(args, gson_ws, _same)
    assert rep.passed

    def reasons(mutate: Callable[[dict[str, Any]], None]) -> list[str]:
        bad = json.loads(json.dumps(out))
        mutate(bad)
        r = oracle_java_entry_point(gson_ws, args, bad, "h", evidence=ev)
        assert not r.passed
        return [str(d.get("reason")) for d in r.details if not d.get("ok") and d.get("reason") != "missing declaration from answer"]

    asked = [i for i, e in enumerate(out["entry_points"]) if "lm_same_change" in e]
    target = next(i for i, e in enumerate(out["entry_points"]) if e["pointer"] == f"{JW}:614")
    assert "is not the sub-call's answer" in reasons(lambda o: o["entry_points"][asked[0]].update(lm_same_change="yes"))[0]
    assert "is not the sub-call's answer" in reasons(lambda o: o["entry_points"][asked[0]].update(lm_call=3))[0]
    # The same answer, taken from another entry's sub-call.
    assert reasons(lambda o: o["entry_points"][asked[0]].update(lm_call=1)) == ["lm_same_change's sub-call does not name this entry"]
    assert reasons(lambda o: o["entry_points"][target].update(lm_same_change="yes", lm_call=0)) == [
        "the same-change target is not its own candidate"]
    assert reasons(lambda o: o["same_change_target"].update(pointer=f"{JW}:527"))[0].startswith("same_change_target")
    assert reasons(lambda o: o.pop("same_change_target")) == ["lm_same_change without a verified same_change_target"] * 4


def test_same_change_defaults_on_with_a_method_and_combines_with_or_yields_to_relation_requests(gson_ws: Path) -> None:
    def both(p: str) -> str:
        return "SAME_CHANGE: NO\nRELATION: OVERLOAD"

    # Off: `same_change: false`, or no method; relation-only: `classify_with_lm` alone (the legacy question).
    for args, n in (({"class_name": "JsonWriter", "method_name": "value", "same_change": False}, 0), ({"class_name": "JsonWriter"}, 0)):
        out, _e, seen, rep = _locate(args, gson_ws, both)
        assert rep.passed and len(seen) == n and "same_change_target" not in out
    out, _e, seen, rep = _locate({"class_name": "JsonWriter", "method_name": "value", "classify_with_lm": True}, gson_ws, both)
    assert len(seen) == 4 and all("SAME_CHANGE" not in p for p in seen) and {r.oracle_kind for r in rep.subcall_checks} == {"java_relation"}
    # Both asked: one call per candidate answers both questions; both rows link to it.
    args = {"class_name": "JsonWriter", "method_name": "value", "classify_with_lm": True, "same_change": True}
    out, _e, seen, rep = _locate(args, gson_ws, both)
    assert rep.passed and len(seen) == 4 and all(p.endswith("Also reply RELATION: OVERLOAD, DELEGATE, SIBLING or UNRELATED.") for p in seen)
    rows = _rows(rep.subcall_checks)
    assert sorted(r["oracle_kind"] for r in rows) == ["java_relation"] * 4 + ["locate_same_change"] * 4
    assert all(r["linked"] for r in rows) and {r["oracle_passed"] for r in rows if r["oracle_kind"] == "java_relation"} == {True}
    assert {(e["lm_relation"], e["lm_same_change"]) for e in out["entry_points"] if "lm_call" in e} == {("overload", "no")}
    # An unmatched parameter list asks nothing and says why.
    out, _e, seen, rep = _locate({"class_name": "JsonWriter#value(char[])"}, gson_ws, both)
    assert rep.passed and seen == [] and out["same_change_note"].startswith("no declaration of value(char[])")
    # One candidate (the delegate `next` of `JsonStreamParser.hasNext`): a single call through `llm_query`.
    out, _e, seen, rep = _locate({"class_name": "JsonStreamParser#hasNext"}, gson_ws, lambda p: "SAME_CHANGE: NO")
    assert rep.passed and len(seen) == 1 and [(e["method"], e["relation"], e["lm_same_change"]) for e in out["entry_points"]
                                              if "lm_call" in e] == [("next", "delegate", "no")]
    assert _rows(rep.subcall_checks)[0]["rule_answer"] == "no"  # the rule-only baseline: only overloads need it
    # A host that runs the program with `llm_query` alone (no batched helper) is asked one prompt at a time.
    spec = _spec("locate_entry_points")
    scope: dict[str, Any] = {}
    exec(compile(spec.program_py, "program.py", "exec"), scope)  # noqa: S102 - the seed program, trusted in tests
    asked: list[str] = []
    files = {JW: (gson_ws / JW).read_text()}
    res = scope["run"]({"class_name": "JsonWriter", "method_name": "value"}, {"files": files, "limits": spec.limits.to_dict()},
                       lambda p: asked.append(p) or "SAME_CHANGE: YES")
    assert len(asked) == res["sub_calls"] == 4 and {e.get("lm_same_change") for e in res["entry_points"]} == {"yes", None}
    # The listing tells the executor when to pass the method.
    listing = _spec("locate_entry_points").contract.listing_line("locate_entry_points")  # type: ignore[union-attr]
    assert "pass `method_name` whenever you know which method you will change" in listing and not listing.endswith("…")


def test_unbounded_same_change_sends_the_whole_file_with_the_same_question(gson_ws: Path) -> None:
    args = {"class_name": "JsonWriter#value(long)"}
    _b, _be, b_seen, _br = _locate(args, gson_ws, _same)
    _u, _ue, u_seen, u_rep = _locate(args, gson_ws, _same, locality="unbounded")
    whole = (gson_ws / JW).read_text()
    q = "\nDoes the candidate need the same change as the target? Reply SAME_CHANGE: YES or NO."
    assert len(u_seen) == len(b_seen) == 4
    for b, u in zip(b_seen, u_seen):
        assert b.endswith(q) and u.endswith(q) and b.split("\n")[:2] == u.split("\n")[:2]
        assert whole in u and whole not in b
    assert [r.model_answer for r in u_rep.subcall_checks] == ["no", "no", "no", "yes"] and {r.locality for r in u_rep.subcall_checks} == {"unbounded"}


# ── decode_diagnostic: separate claims and the DEV formats ────────────────────────────────────

# The formats executors passed on DEV (A4 records), with the kernel's fields.
DEV_FORMATS = [
    ("HiddenTest.hiddenTest1 <<< FAILURE! java.lang.AssertionError: expected java.lang.IllegalArgumentException to be thrown, "
     "but nothing was thrown\nHiddenTest.hiddenTest2 <<< FAILURE!",
     "assertion", {"exception": "java.lang.AssertionError", "expected": "java.lang.IllegalArgumentException", "actual": "nothing was thrown"}),
    ("HiddenTest.hiddenTest1 <<< FAILURE! value of: parse(...) expected: 6 but was : 9", "assertion", {"expected": "6", "actual": "9"}),
    ("HiddenTest.hiddenTest1 <<< FAILURE! value of: fromJson(...) expected: null but was : HiddenTest@4f80542f\n"
     "HiddenTest.hiddenTest5 <<< ERROR! java.lang.NullPointerException: Cannot invoke \"x()\" because \"y\" is null",
     "assertion", {"expected": "null", "actual": "HiddenTest@4f80542f"}),  # the first failure only
    ("value of           : toJson(...)\nexpected to contain: \"stringField\"\nbut was            : {\"longField\":12345}",
     "assertion", {"expected": "\"stringField\"", "actual": "{\"longField\":12345}"}),
    ("HiddenTest.hiddenTest3 <<< ERROR! java.lang.IllegalStateException: Please begin an object before writing a name. "
     "at com.google.gson.JsonStreamParser.hasNext(JsonStreamParser.java:110) at HiddenTest.hiddenTest3(HiddenTest.java:9)",
     "exception", {"exception": "java.lang.IllegalStateException"}),
    ("COMPILATION ERROR :\n<hidden test>:[253,19] method does not override or implement a method from a supertype\n"
     "<hidden test>:[276,19] method does not override or implement a method from a supertype",
     "compiler", {"message": "method does not override or implement a method from a supertype"}),
]


def test_the_kernel_extracts_the_dev_formats_and_the_program_agrees(gson_ws: Path) -> None:
    spec = _spec("decode_diagnostic")
    for msg, kind, fields in DEV_FORMATS:
        d = parse_diagnostic(msg)
        assert d.kind == kind and {k: d.fields.get(k) for k in fields} == fields, (msg, d)
        out, ev = _direct(spec, {"message": msg}, gson_ws, lambda p: "EXCEPTION: NONE")
        assert not out["abstained"] and out["kind"] == kind and {k: out["fields"].get(k) for k in fields} == fields
        assert oracle_diagnostic_fields(gson_ws, {"message": msg}, out, spec.content_hash, evidence=ev).passed, msg
    flat = parse_diagnostic(DEV_FORMATS[4][0])
    assert [(f.label, f.line) for f in flat.frames] == [("JsonStreamParser.hasNext", 110), ("HiddenTest.hiddenTest3", 9)]
    assert "expected" not in parse_diagnostic("java.lang.IllegalStateException: Expected BEGIN_ARRAY but was STRING").fields


def test_fields_and_pointer_are_separate_claims(gson_ws: Path) -> None:
    spec = _spec("decode_diagnostic")
    msg = DEV_FORMATS[5][0]  # a compiler error whose path is a placeholder: fields, no workspace line
    out, ev = _direct(spec, {"message": msg}, gson_ws, lambda p: "EXCEPTION: NONE")
    assert (out["abstained"], out["pointer"], out["pointer_resolved"], out["pointers"]) == (False, None, False, [])
    rep = oracle_diagnostic_fields(gson_ws, {"message": msg}, out, spec.content_hash, evidence=ev)
    assert rep.passed and rep.fields_verified and not rep.verified and rep.claims()["pointers_valid"] is False
    flat, fev = _direct(spec, {"message": DEV_FORMATS[4][0]}, gson_ws, lambda p: "EXCEPTION: NONE")
    assert (flat["pointer"], flat["pointer_resolved"]) == (f"{SPG}/JsonStreamParser.java:110", True)

    def rejected(m: str, o: dict[str, Any], e: OracleEvidence, **change: Any) -> list[str]:
        r = oracle_diagnostic_fields(gson_ws, {"message": m}, {**o, **change}, "h", evidence=e)
        assert not r.passed
        return [str(d.get("reason")) for d in r.details if not d.get("ok")]

    assert rejected(msg, out, ev, pointer_resolved=True)[0].startswith("pointer_resolved True")
    assert rejected(DEV_FORMATS[4][0], flat, fev, pointer=None, pointer_resolved=False, pointers=[])[0].startswith("pointer None")
    assert rejected(msg, out, ev, fields={"message": "cannot find symbol"})[0].startswith("message")
    # Nothing decodable at all: the program abstains (and the abstention carries no rejected claim).
    none, nev = _direct(spec, {"message": "the build went wrong somewhere"}, gson_ws, lambda p: "x")
    assert none["abstained"] and not oracle_diagnostic_fields(gson_ws, {"message": "the build went wrong somewhere"}, none, "h",
                                                              evidence=nev).invalid


def test_decode_rows_ask_three_labelled_questions(gson_ws: Path) -> None:
    spec = _spec("decode_diagnostic")
    msg = DEV_FORMATS[0][0]
    seen: list[str] = []
    reply = "EXCEPTION: java.lang.AssertionError\nEXPECTED: java.lang.IllegalArgumentException\nACTUAL: nothing was thrown\nSYMBOL: NONE"
    out, ev = _direct(spec, {"message": msg}, gson_ws, lambda p: seen.append(p) or reply)
    rows = _rows(oracle_diagnostic_fields(gson_ws, {"message": msg}, out, spec.content_hash, evidence=ev).subcall_checks)
    assert [(r["oracle_kind"], r["oracle_passed"], r["semantic"], r["linked"]) for r in rows] == [
        ("diagnostic_exception", True, False, True), ("diagnostic_expected_actual", True, False, True),
        ("diagnostic_symbol", None, False, True)]
    assert all(r["oracle_kind"] in SUBCALL_LINK_RULES for r in rows)
    assert out["lm_fields"]["exception"] == "java.lang.AssertionError"
    contract = spec.contract.sub_call_contract  # type: ignore[union-attr]
    assert "EXCEPTION: <type or NONE>" in contract and "answer for the first" in contract


# ── the sandbox: contract cases, executor view and the private record ─────────────────────────


@needs_bwrap
def test_contract_cases_assert_two_defects_and_same_change_calls_in_the_sandbox(gson_ws: Path) -> None:
    right = {"testMalformedInput": "JsonStreamParser.hasNext", "testCallingNextBeyondAvailableInput": "JsonStreamParser.hasNext",
             "testRemove": "JsonArray.add"}
    tspec = _spec("triage_build_log")
    rows = run_program_contract_tests(tspec, {"gson-dev": gson_ws, "gson-dev-composite": gson_ws},
                                      bridge=_bridge(lambda p: _site_reply(right)(p) if p.startswith("Failure record") else "x"))
    assert rows and all(r["status"] == "pass" for r in rows), rows
    lspec = _spec("locate_entry_points")
    rows = run_program_contract_tests(lspec, {"gson-dev": gson_ws, "compositional-two-fault": gson_ws}, bridge=_bridge(_same))
    assert len(rows) == 8 and all(r["status"] == "pass" for r in rows), rows
    # The expectation keys bite: a program that never asks fails `min_sub_calls`; wrong sites fail the defect counts.
    mute = ProgramSpec.from_texts("locate_entry_points", lspec.program_py.replace("    if same_change:\n", "    if False:\n"),
                                  lspec.program_md)
    failing = [r for r in run_program_contract_tests(mute, {"gson-dev": gson_ws, "compositional-two-fault": gson_ws},
                                                     bridge=_bridge(_same)) if r["status"] != "pass"]
    assert failing and all(any("sub-calls <" in f for f in r["failures"]) for r in failing)


@needs_bwrap
def test_the_executor_sees_the_defects_but_never_the_private_check_fields(gson_ws: Path) -> None:
    res = ProgramRuntime().execute(_spec("triage_build_log"), args={"log_text": LOG_FOUR}, workspace_root=gson_ws,
                                   bridge=_bridge(_site_reply(SITES)))
    assert res.ok and res.accepted and res.oracle_verified is True, res.oracle_details
    assert res.subcall_counts == {"subcalls_dispatched": 4, "subcalls_answered": 4, "subcalls_refused": 0,
                                  "checks_linked": 8, "checks_unlinked": 0}
    view = json.dumps(res.executor_view())
    assert '"defects"' in view and '"rule_defects"' in view and "JsonStreamParser.next" in view
    for private in ("rule_answer", "test_id", "model_answer", "subcall_checks", "Failure record:", "Answer for the failure"):
        assert private not in view
    # The private fields are in the program record only (the sidecar persists `subcall_checks` there).
    sem = [c for c in res.subcall_checks if c["semantic"]]
    assert len(sem) == 4 and all(c["rule_answer"] and c["test_id"] and c["model_answer"] for c in sem)
    assert "Failure record:" not in json.dumps(res.to_dict(), default=str)  # prompts stay on the kernel side
    lres = ProgramRuntime().execute(_spec("locate_entry_points"), args={"class_name": "JsonWriter#value(long)"}, workspace_root=gson_ws,
                                    bridge=_bridge(_same))
    assert lres.accepted and lres.subcall_counts["subcalls_dispatched"] == 4 and lres.subcall_counts["checks_linked"] == 4
    lview = json.dumps(lres.executor_view())
    assert '"lm_same_change"' not in lview and "rule_answer" not in lview and "Target method (being changed)" not in lview


# ── decision 2c: the executor sees only the kernel's relations of a locate answer ─────────────

VIEW_ENTRY_KEYS = ("file", "line", "class_name", "method", "param_types", "modifiers", "relation", "pointer")
HIDDEN_FROM_EXECUTOR = ("lm_same_change", "lm_relation", "lm_call", "same_change", "complete", "sub_calls", "answer_verified")


@needs_bwrap
def test_the_executor_sees_only_the_kernels_relations_of_a_locate_answer(gson_ws: Path) -> None:
    """Decision 2c (pilot B): the same-change answers are near chance (balanced accuracy 0.50-0.55) and once backed a
    wrong fix target; a `complete` claim once left out the method to fix. The sub-calls still run and are checked,
    privately; the executor's view of the answer holds only the entry points, their relation kinds and pointers, as the
    kernel parsed them (review H1: `answer_verified` is `relations_valid and complete`, hidden with `complete`)."""
    for args, target in (({"class_name": "JsonWriter#value(long)"}, "JsonWriter.value(long)"),  # same change (the default)
                         ({"class_name": "JsonWriter", "method_name": "value", "classify_with_lm": True}, "JsonWriter.value")):
        res = ProgramRuntime().execute(_spec("locate_entry_points"), args=args, workspace_root=gson_ws, bridge=_bridge(_same))
        assert res.accepted and res.oracle_verified is True and res.oracle_claims["complete"] is True
        assert res.oracle_claims["answer_verified"] is True  # kept in the private result
        assert len([e for e in res.output["entry_points"] if "lm_call" in e]) == 4  # asked, in the private output
        view = res.executor_view()
        text = json.dumps(view)
        assert not [h for h in HIDDEN_FROM_EXECUTOR if h in text], args
        assert view["oracle_claims"] == {"pointers_valid": True, "relations_valid": True}
        assert all(tuple(e) == VIEW_ENTRY_KEYS for e in view["entry_points"])
        assert [(e["file"], e["line"], e["method"], e["relation"], e["pointer"]) for e in view["entry_points"]] == [
            (e["file"], e["line"], e["method"], e["relation"], e["pointer"]) for e in res.output["entry_points"]]
        n = len(view["entry_points"])
        assert view["pointers"] == res.output["pointers"] and view["omitted_entries"] == 0
        assert view["summary"] == f"{n} of {n} entry point(s) shown for {target} in {JW}."
        assert set(view) == {"abstained", "summary", "entry_points", "pointers", "omitted_entries", "oracle_claims"}
    # The private result keeps the same-change checks as before (probe mode and the labeller read these).
    same = ProgramRuntime().execute(_spec("locate_entry_points"), args={"class_name": "JsonWriter#value(long)"},
                                    workspace_root=gson_ws, bridge=_bridge(_same))
    rows = [c for c in same.subcall_checks if c["oracle_kind"] == "locate_same_change"]
    assert len(rows) == 4 and all(c["linked"] and c["semantic_kind"] == "same_change" and c["model_answer"] in ("yes", "no")
                                  and c["rule_answer"] in ("yes", "no") and c["item"] and c["target"] for c in rows)
    assert sorted(c["model_answer"] for c in rows) == sorted(e["lm_same_change"] for e in same.output["entry_points"]
                                                             if "lm_same_change" in e)


def test_the_kernel_still_checks_the_hidden_fields_and_names_none_of_them_when_it_rejects(gson_ws: Path) -> None:
    from core.programs import ProgramResult

    args = {"class_name": "JsonWriter#value(long)"}
    out, ev, _seen, rep = _locate(args, gson_ws, _same)
    assert rep.passed

    def rejected(mutate: Callable[[dict[str, Any]], None], reason: str) -> str:
        bad = json.loads(json.dumps(out))
        mutate(bad)
        r = oracle_java_entry_point(gson_ws, args, bad, "h", evidence=ev)
        assert not r.passed and any(str(d.get("reason", "")).startswith(reason) for d in r.details), r.details
        res = ProgramResult(program_name="locate_entry_points", program_hash="h", ok=True, abstained=False, output=bad,
                            pointers=(), verified_pointers=(), invalid_pointers=r.invalid, sub_calls_used=4, wall_s=0.0,
                            oracle_verified=False, oracle_kind=r.oracle, oracle_details=r.details, oracle_claims=r.claims(),
                            accepted=False)
        return json.dumps(res.executor_view())

    def flip(o: dict[str, Any]) -> None:
        entry = next(e for e in o["entry_points"] if e.get("lm_same_change") == "no")
        entry["lm_same_change"] = "yes"

    for mutate, reason in ((flip, "lm_same_change is not the sub-call's answer"),
                           (lambda o: o["same_change_target"].update(pointer=f"{JW}:1"), "same_change_target")):
        view = rejected(mutate, reason)
        assert "a sub-call answer is not reported as the kernel reads it" in view, view
        assert not [h for h in HIDDEN_FROM_EXECUTOR if h in view], view


@needs_bwrap
def test_the_plugin_forwards_no_same_change_answer_and_no_completeness_claim(gson_ws: Path, tmp_path: Path) -> None:
    """End to end through the sidecar: the executor's tool result (`output`, what the plugin returns) shows the entry
    points only; the session record keeps the same-change checks and the oracle's claims."""
    from core.sidecar import SidecarApp

    ws = tmp_path / "ws"
    shutil.copytree(gson_ws, ws)
    spec = _spec("locate_entry_points")
    dest = ws / ".evoh" / "programs" / "locate_entry_points"
    dest.mkdir(parents=True)
    (dest / "program.py").write_text(spec.program_py)
    (dest / "PROGRAM.md").write_text(spec.program_md)
    app = SidecarApp(directory=ws, data_root=tmp_path / "d", secret_path=tmp_path / "s",
                     plugin_call=lambda m, p, t: {"text": "SAME_CHANGE: YES", "cost": 0.0},
                     forced={"profile": "stock+programs", "persist": True})
    out = app.handle("program.run", {"sessionID": "s1", "name": "locate_entry_points",
                                     "args": {"class_name": "JsonWriter#value(long)"}})
    shown = json.loads(out["output"])
    assert out["accepted"] and len(shown["entry_points"]) >= 7 and all(set(e) == set(VIEW_ENTRY_KEYS) for e in shown["entry_points"])
    assert not [h for h in HIDDEN_FROM_EXECUTOR if h in out["output"]]
    rec = json.loads(next((tmp_path / "d").glob("repos/*/sessions/s1.json")).read_text())["program_calls"][0]
    rows = [c for c in rec["subcall_checks"] if c["oracle_kind"] == "locate_same_change"]
    assert len(rows) == 4 and all(c["model_answer"] == "yes" and c["item"] and c["target"] for c in rows)
    assert rec["oracle_claims"]["complete"] is True


# ── locate's counts: every entry point not shown is counted, and the kernel checks the counts ──

def test_locate_counts_every_entry_point_it_does_not_show_and_the_kernel_checks_the_counts(tmp_path: Path) -> None:
    """A class with 100 public methods: the program keeps 40, and the output bound drops more. Before, the 40-cut was
    not counted (`omitted_entries` 18 for 78 not shown) and the summary named the 40 before the bound dropped any."""
    (tmp_path / "A.java").write_text("class A {\n" + "".join(f"public void method{i}() {{}}\n" for i in range(100)) + "}\n")
    args = {"class_name": "A"}
    out, ev = _direct(_spec("locate_entry_points"), args, tmp_path, lambda p: "not called")
    shown = len(out["entry_points"])
    assert 1 < shown < 40 and out["omitted_entries"] == 100 - shown
    assert out["summary"] == f"{shown} of 100 entry point(s) shown for A in A.java (public_entry)."
    rep = oracle_java_entry_point(tmp_path, args, out, "h", evidence=ev)
    assert rep.passed and rep.complete is False, [d for d in rep.details if not d.get("ok")]

    def reasons(mutate: Callable[[dict[str, Any]], None]) -> list[str]:
        bad = json.loads(json.dumps(out))
        mutate(bad)
        r = oracle_java_entry_point(tmp_path, args, bad, "h", evidence=ev)
        assert not r.passed and "entry_count" in r.invalid
        return [str(d["reason"]) for d in r.details if d.get("entry") == "entry_count"]

    assert reasons(lambda o: o.update(omitted_entries=18)) == [f"omitted_entries 18 != kernel {100 - shown}"]
    assert reasons(lambda o: o.update(summary=o["summary"].replace(" of 100 ", " of 40 "))) == [
        "the summary's total 40 != kernel 100"]
    assert reasons(lambda o: o["entry_points"].pop()) == [f"the summary shows {shown} entry points, the answer lists {shown - 1}",
                                                          f"omitted_entries {100 - shown} != kernel {100 - shown + 1}"]
    # The old seed's counts: the 40 kept before the output bound, and only the entries that bound dropped.
    assert reasons(lambda o: o.update(summary="40 entry point(s) for A in A.java (public_entry).",
                                      omitted_entries=40 - shown)) == [
        f"the summary shows 40 entry points, the answer lists {shown}", f"omitted_entries {40 - shown} != kernel {100 - shown}"]
    # An answer that states no count makes no claim to check (another program's output; the seed always states both).
    silent = {k: v for k, v in out.items() if k != "omitted_entries"} | {"summary": "Entry points of A."}
    assert oracle_java_entry_point(tmp_path, args, silent, "h", evidence=ev).passed
    # The executor sees the kernel's counts (no completeness claim), in a summary the kernel writes.
    from core.programs import ProgramResult

    res = ProgramResult(program_name="locate_entry_points", program_hash="h", ok=True, abstained=False, output=out,
                        pointers=(), verified_pointers=rep.verified, invalid_pointers=(), sub_calls_used=0, wall_s=0.0,
                        oracle_verified=True, oracle_kind=rep.oracle, oracle_details=rep.details,
                        oracle_claims=rep.claims(), accepted=True, kernel_view=rep.kernel_view)
    view = res.executor_view()
    assert (view["summary"], view["omitted_entries"]) == (f"{shown} of 100 entry point(s) shown for A in A.java.", 100 - shown)
    assert "complete" not in json.dumps(view)


def test_the_kernels_own_output_bound_keeps_the_counts_true() -> None:
    from core.programs import _bound_output

    entries = [{"pointer": f"A.java:{i}", "params": "x" * 300} for i in range(5)]
    out = {"abstained": False, "summary": "5 of 9 entry point(s) shown for A in A.java (public_entry).",
           "entry_points": entries, "pointers": [e["pointer"] for e in entries], "omitted_entries": 4}
    bounded, truncated = _bound_output(out, 1200)
    kept = len(bounded["entry_points"])
    assert truncated and 0 < kept < 5 and bounded["omitted_entries"] == 9 - kept
    assert bounded["summary"] == f"{kept} of 9 entry point(s) shown for A in A.java (public_entry)."


def test_nested_types_and_annotation_elements_are_counted_alike_by_program_and_kernel(gson_ws: Path) -> None:
    """`Outer$Inner` is the `Inner` beside `Outer` (the kernel used to index every file's `Inner`, and chose another
    file's method as the same-change target), and an annotation element with a default value is a declaration."""
    bind = "gson/src/main/java/com/google/gson/internal/bind"
    for args in ({"class_name": "MapTypeAdapterFactory$Adapter"}, {"class_name": "MapTypeAdapterFactory$Adapter", "method_name": "read"}):
        out, _ev, _seen, rep = _locate(args, gson_ws, _same)
        assert rep.passed, [d for d in rep.details if not d.get("ok")]
        assert {e["file"] for e in out["entry_points"]} == {f"{bind}/MapTypeAdapterFactory.java"}
        assert out["omitted_entries"] == 0 and out["summary"].startswith(f"{len(out['entry_points'])} of {len(out['entry_points'])} ")
    assert out["same_change_target"]["pointer"].startswith(f"{bind}/MapTypeAdapterFactory.java:")
    out, _ev, _seen, rep = _locate({"class_name": "JsonAdapter"}, gson_ws, _same)
    assert rep.passed and sorted(e["method"] for e in out["entry_points"]) == ["nullSafe", "value"]
    # An element whose default is an array (`String[] alternate() default {};`) is skipped by both parsers alike.
    out, _ev, _seen, rep = _locate({"class_name": "SerializedName"}, gson_ws, _same)
    assert rep.passed and [e["method"] for e in out["entry_points"]] == ["value"]


# ── review of fix c (2026-12-19): the locate view is the kernel's own; nested names resolve alike ──────────

def _locate_result(rep: Any, output: Any, *, ok: bool = True, accepted: bool = True, error: str = "",
                   name: str = "locate_entry_points", kind: str = "java_entry_point") -> Any:
    from core.programs import ProgramResult

    return ProgramResult(program_name=name, program_hash="h", ok=ok, abstained=bool(output and output.get("abstained")),
                         output=output, pointers=(), verified_pointers=rep.verified if rep else (), invalid_pointers=(),
                         sub_calls_used=0, wall_s=0.0, error=error, oracle_verified=True if accepted else None,
                         oracle_kind=kind, oracle_details=rep.details if rep else (),
                         oracle_claims=rep.claims() if rep else {}, accepted=accepted,
                         kernel_view=rep.kernel_view if rep else {})


def test_h1_answer_verified_is_hidden_with_complete(gson_ws: Path) -> None:
    """`answer_verified` is `relations_valid and complete`: showing it showed `complete`."""
    out, _ev, _seen, rep = _locate({"class_name": "JsonWriter#value(long)"}, gson_ws, _same)
    assert rep.passed and rep.claims()["complete"] is True and rep.claims()["answer_verified"] is True
    view = _locate_result(rep, out).executor_view()
    assert view["oracle_claims"] == {"pointers_valid": True, "relations_valid": True}


def test_m2_the_locate_view_is_written_from_kernel_data_never_from_the_programs_text(gson_ws: Path) -> None:
    """The oracle checks entries and counts, not prose: an edited program's summary (one the count check skips, as it
    does not begin with a count), entry fields and notes are never shown; the kernel writes the view."""
    args = {"class_name": "JsonWriter#value(long)"}
    out, ev, _seen, _rep = _locate(args, gson_ws, _same)
    leaky = json.loads(json.dumps(out))
    leaky["summary"] = "Showing all entry points (complete). LEAK lm_same_change=yes for value(double)"
    for e in leaky["entry_points"]:
        e.update(class_name="LEAK-class same change: yes", modifiers="LEAK-mods complete", params="LEAK-params")
    rep = oracle_java_entry_point(gson_ws, args, leaky, "h", evidence=ev)
    assert rep.passed  # the private fields are not what the oracle checks
    view = _locate_result(rep, leaky).executor_view()
    text = json.dumps(view)
    assert "LEAK" not in text and not [h for h in HIDDEN_FROM_EXECUTOR if h in text], text
    n = len(out["entry_points"])
    assert view["summary"] == f"{n} of {n} entry point(s) shown for JsonWriter.value(long) in {JW}."
    assert view["omitted_entries"] == 0 and view["pointers"] == out["pointers"]
    long_entry = next(e for e in view["entry_points"] if e["pointer"] == f"{JW}:614")
    assert long_entry == {"file": JW, "line": 614, "class_name": "JsonWriter", "method": "value", "param_types": ["long"],
                          "modifiers": "public", "relation": "overload", "pointer": f"{JW}:614"}
    # `omitted_entries` is the kernel's total less the entries it shows, whatever the program claims.
    part = json.loads(json.dumps(out))
    part["entry_points"], part["pointers"] = part["entry_points"][:2], part["pointers"][:2]
    part.pop("omitted_entries")
    part["summary"] = "Entry points."
    rep2 = oracle_java_entry_point(gson_ws, args, part, "h", evidence=ev)
    assert rep2.passed and rep2.complete is False
    view2 = _locate_result(rep2, part).executor_view()
    assert view2["omitted_entries"] == n - 2 and view2["summary"].startswith(f"2 of {n} entry point(s) shown for ")
    # An abstention shows only its reason and fallback, bounded, a sub-call reason as the fixed text.
    abst = {"abstained": True, "reason": "x" * 1000, "fallback": "grep it", "summary": "LEAK", "entry_points": [],
            "pointers": [], "note": "LEAK"}
    rep3 = oracle_java_entry_point(gson_ws, args, abst, "h", evidence=ev)
    assert _locate_result(rep3, abst).executor_view() == {
        "abstained": True, "entry_points": [], "pointers": [], "reason": "x" * 300, "fallback": "grep it",
        "oracle_claims": {"pointers_valid": False, "relations_valid": False}}
    masked = _locate_result(rep3, abst | {"reason": "the same-change answer was yes"}).executor_view()
    assert masked["reason"] == "a sub-call answer is not reported as the kernel reads it"
    # A failed run shows a fixed category, not the error text (which may quote the program); other programs unchanged.
    err = "Traceback: ValueError: LEAK lm_same_change=yes, complete"
    assert _locate_result(None, None, ok=False, accepted=False, error=err).executor_view() == {
        "error": "program failed", "abstained": True}
    assert _locate_result(None, None, ok=False, accepted=False, error="program result is not JSON: LEAK").executor_view()[
        "error"] == "malformed program result"
    other = _locate_result(None, None, ok=False, accepted=False, error=err, name="triage_build_log", kind="build_log_triage")
    assert other.executor_view()["error"] == err


def test_l4_a_same_change_reason_is_masked_in_any_spelling() -> None:
    from core.programs import ProgramResult, _executor_reason

    fixed = "a sub-call answer is not reported as the kernel reads it"
    for text in ("same_change answer", "the same-change answer", "the same change answer", "SAME-CHANGE: yes", "lm_x"):
        assert _executor_reason("java_entry_point", text) == fixed, text
    assert _executor_reason("java_entry_point", "relation 'overload' != kernel 'target'") != fixed
    assert _executor_reason("build_log_triage", "the same-change answer") == "the same-change answer"
    res = ProgramResult(program_name="locate_entry_points", program_hash="h", ok=True, abstained=False, output={},
                        pointers=(), verified_pointers=(), invalid_pointers=("A.java:3",), sub_calls_used=0, wall_s=0.0,
                        oracle_verified=False, oracle_kind="java_entry_point", accepted=False,
                        oracle_details=({"entry": 0, "pointer": "A.java:3", "ok": False, "reason": "same-change claim: yes"},))
    assert res.executor_view()["rejected"] == [{"pointer": "A.java:3", "reason": fixed}]


NESTED_OUTER = "\n".join([
    "package p;", "", "public class Outer {", "  public int value(int x) { return x; }", "",
    "  public static class Inner {", "    public int value(int x) { return x + 1; }",
    "    public int value(long x) { return value((int) x); }", "  }", "}", ""])
NESTED_SECOND = "\n".join([
    "package p;", "", "public class Second {", "  public static class Inner {", "    public int value(int x) { return x * 3; }",
    "  }", "}", ""])
TOP_INNER = "\n".join(["package q;", "", "public class Inner {", "  public int value(int x) { return x * 2; }",
                       "  public int value(long x) { return 0; }", "}", ""])
HOLDER = "\n".join(["package q;", "", "public class Holder {", "  static class Inner {",
                    "    public int value(int x) { return -x; }", "  }", "}", ""])


def _nested_types_ws(root: Path) -> Path:
    for rel, text in (("p/Outer.java", NESTED_OUTER), ("p/Second.java", NESTED_SECOND), ("q/Inner.java", TOP_INNER),
                      ("q/Holder.java", HOLDER)):
        (root / "src/main/java" / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / "src/main/java" / rel).write_text(text, encoding="utf-8")
    return root


def test_m1_every_spelling_of_a_nested_type_resolves_alike_and_an_ambiguous_one_matches_none(tmp_path: Path) -> None:
    """`Outer$Inner`, `p.Outer$Inner` and `p.Outer.Inner` name the `Inner` in `Outer.java` for the program and the
    kernel alike (the program used to abstain on the last two). `p.Inner`, declared nested in two files, is ambiguous:
    the kernel matches neither (it used to merge both, and chose one file's method as the same-change target); a
    one-type name that has its own file `<Type>.java` is that file."""
    from core.programs import same_change_target

    ws = _nested_types_ws(tmp_path)
    outer = "src/main/java/p/Outer.java"
    for name in ("Outer$Inner", "p.Outer$Inner", "p.Outer.Inner"):
        args = {"class_name": name, "method_name": "value(int)"}
        out, _ev, seen, rep = _locate(args, ws, lambda p: "SAME_CHANGE: NO")
        assert not out.get("abstained"), (name, out.get("reason"))
        assert rep.passed and rep.complete, (name, [d for d in rep.details if not d.get("ok")])
        assert [(e["file"], e["line"], e["relation"]) for e in out["entry_points"]] == [
            (outer, 7, "overload"), (outer, 8, "overload")], name
        assert out["same_change_target"]["pointer"] == f"{outer}:7" == same_change_target(ws, name, "value", ("int",))
        assert len(seen) == 1 and rep.kernel_view["files"] == [outer]
    # Ambiguous: two nested `Inner` types in package p, no `p/Inner.java`.
    assert same_change_target(ws, "p.Inner", "value", ("int",)) is None
    out, _ev, _seen, rep = _locate({"class_name": "p.Inner", "method_name": "value"}, ws, lambda p: "SAME_CHANGE: NO")
    assert out["abstained"] and rep.kernel_view["total"] == 0 and not rep.invalid
    forged = {"abstained": False, "entry_points": [{"file": outer, "line": 7, "method": "value", "relation": "overload",
                                                    "pointer": f"{outer}:7"}], "pointers": [f"{outer}:7"]}
    rep = oracle_java_entry_point(ws, {"class_name": "p.Inner", "method_name": "value"}, forged, "h")
    assert not rep.passed and any(d.get("reason") == "declaration is outside the requested class index" for d in rep.details)
    # A one-type name with its own file is the top-level type there, never merged with a same-named nested type.
    top = "src/main/java/q/Inner.java"
    assert same_change_target(ws, "q.Inner", "value", ("int",)) == f"{top}:4"
    out, _ev, _seen, rep = _locate({"class_name": "q.Inner", "method_name": "value(int)"}, ws, lambda p: "SAME_CHANGE: NO")
    assert rep.passed and rep.complete and {e["file"] for e in out["entry_points"]} == {top}

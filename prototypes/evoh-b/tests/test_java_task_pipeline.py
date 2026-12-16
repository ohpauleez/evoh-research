"""Java task pipeline tests: symptom redaction, SHA-free briefs, anti-gaming rules, Surefire-based
baseline regressions, portable Maven profile, task registry, and a real offline Gson end-to-end run."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess

import pytest

from core.mining import MinedCommit, build_task_brief, redact_symptom
from core.records import SignalStatus, SplitKind
from core.signals import (
    MavenRun,
    MavenSandboxError,
    NormalizedFinding,
    SurefireReport,
    assert_maven_sandbox,
    build_java_assessment_protocol,
    classify_regressions,
    compute_java_baseline,
    copy_workspace,
    detect_forbidden_edits,
    detect_test_weakening,
    diff_findings,
    java_maven_settings,
    load_assessment_protocol_config,
    mandatory_gate,
    parse_error_prone_findings,
    parse_jdeps_findings,
    parse_surefire_xml,
    render_t0_checks_md,
    reset_test_sources,
    snapshot_text_files,
)
import core.tasks as tasks_mod
from core.tasks import (
    PORTABLE_PROTECTED_PLUGINS,
    PreparedJavaTask,
    apply_portable_maven_profile,
    diagnose_parent_failure,
    discover_java_toolchain,
    evaluate_hidden_reference_tests,
    load_rejected_tasks,
    load_task_registry,
    prepare_java_tasks,
    validate_and_prepare_java_task,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
GSON_REPO = REPO_ROOT / "references" / "projects" / "gson"

# Real excerpts measured on gson (see workstream notes).
JSON_TREE_WRITER_EXCERPT = """\
[ERROR] Tests run: 28, Failures: 0, Errors: 2, Skipped: 0, Time elapsed: 0.073 s <<< FAILURE! -- in com.google.gson.internal.bind.JsonTreeWriterTest
[ERROR] com.google.gson.internal.bind.JsonTreeWriterTest.testStrictWriterAcceptsFiniteBigIntegerAboveDoubleMax -- Time elapsed: 0.004 s <<< ERROR!
java.lang.IllegalArgumentException: JSON forbids NaN and infinities: 1000000...
\tat com.google.gson.internal.bind.JsonTreeWriter.value(JsonTreeWriter.java:224)
\tat com.google.gson.internal.bind.JsonTreeWriterTest.testStrictWriterAcceptsFiniteBigIntegerAboveDoubleMax(JsonTreeWriterTest.java:360)
\tat java.base/java.lang.reflect.Method.invoke(Method.java:580)
"""

MAP_TEST_EXCERPT = """\
[ERROR] com.google.gson.functional.MapTest.testEnumMapDeserializationNullKeyDisallowed -- Time elapsed: 0.002 s <<< FAILURE!
java.lang.AssertionError: unexpected exception type thrown; expected:<com.google.gson.JsonSyntaxException> but was:<java.lang.NullPointerException>
\tat org.junit.Assert.assertThrows(Assert.java:1020)
\tat org.junit.Assert.assertThrows(Assert.java:981)
\tat com.google.gson.functional.MapTest.testEnumMapDeserializationNullKeyDisallowed(MapTest.java:376)
\tat java.base/jdk.internal.reflect.DirectMethodHandleAccessor.invoke(DirectMethodHandleAccessor.java:103)
\tat com.google.testing.junit.testparameterinjector.PluggableTestRunner$1.evaluate(PluggableTestRunner.java:100)
Caused by: java.lang.NullPointerException: Cannot invoke "Object.getClass()" because "key" is null
\tat java.base/java.util.EnumMap.typeCheck(EnumMap.java:743)
\tat java.base/java.util.EnumMap.put(EnumMap.java:264)
\tat com.google.gson.internal.bind.MapTypeAdapterFactory$Adapter.read(MapTypeAdapterFactory.java:195)
\tat com.google.gson.functional.MapTest.lambda$testEnumMapDeserializationNullKeyDisallowed$3(MapTest.java:377)
\t... 32 more
"""

TASK_SHA = "2bc8b5ea5b1d4e0f9a8b7c6d5e4f3a2b1c0d9e8f"
COMPILE_EXCERPT = f"""\
[ERROR] COMPILATION ERROR : 
[INFO] -------------------------------------------------------------
[ERROR] /tmp/evoh-val-parent-gson-{TASK_SHA[:10]}-os92a4b_/gson/src/test/java/com/google/gson/stream/JsonWriterTest.java:[627,35] cannot find symbol
  symbol:   method isValidJsonNumber(java.lang.String)
  location: class com.google.gson.stream.JsonWriter
[INFO] 1 error
[ERROR] Failed to execute goal org.apache.maven.plugins:maven-compiler-plugin:3.16.0:testCompile (default-testCompile) on project gson: Compilation failure
[ERROR] /tmp/evoh-val-parent-gson-{TASK_SHA[:10]}-os92a4b_/gson/src/test/java/com/google/gson/stream/JsonWriterTest.java:[627,35] cannot find symbol
[ERROR]   symbol:   method isValidJsonNumber(java.lang.String)
[ERROR]   location: class com.google.gson.stream.JsonWriter
[ERROR] /tmp/evoh-val-parent-gson-{TASK_SHA[:10]}-os92a4b_/gson/src/main/java/com/google/gson/stream/JsonWriter.java:[42,7] [UnusedVariable] unused
[ERROR] -> [Help 1]
[ERROR] 
[ERROR] To see the full stack trace of the errors, re-run Maven with the -e switch.
[ERROR] Re-run Maven using the -X switch to enable full debug logging.
[ERROR] 
[ERROR] For more information about the errors and possible solutions, please read the following articles:
[ERROR] [Help 1] http://cwiki.apache.org/confluence/display/MAVEN/MojoFailureException
[ERROR] 
[ERROR] After correcting the problems, you can resume the build with the command
[ERROR]   mvn <args> -rf :gson
"""


# ── Redaction ────────────────────────────────────────────────────────────────

def test_redact_assertion_excerpt_keeps_production_frames_and_hides_test_identity() -> None:
    out = redact_symptom(
        JSON_TREE_WRITER_EXCERPT,
        ["com.google.gson.internal.bind.JsonTreeWriterTest"],
        ["gson/src/test/java/com/google/gson/internal/bind/JsonTreeWriterTest.java"],
    )
    assert "java.lang.IllegalArgumentException: JSON forbids NaN and infinities: 1000000..." in out
    assert "at com.google.gson.internal.bind.JsonTreeWriter.value(JsonTreeWriter.java:224)" in out
    assert "HiddenTest.hiddenTest1 <<< ERROR!" in out
    assert "-- in HiddenTest" in out
    for leaked in ("JsonTreeWriterTest", "testStrictWriterAcceptsFiniteBigIntegerAboveDoubleMax", "java.lang.reflect", "Time elapsed", "[ERROR]"):
        assert leaked not in out, leaked


def test_redact_assertthrows_excerpt_keeps_cause_chain_and_drops_framework_frames() -> None:
    out = redact_symptom(
        MAP_TEST_EXCERPT,
        ["com.google.gson.functional.MapTest", "com.google.gson.functional.CollectionTest"],
        ["gson/src/test/java/com/google/gson/functional/MapTest.java", "gson/src/test/java/com/google/gson/functional/CollectionTest.java"],
    )
    assert (
        "java.lang.AssertionError: unexpected exception type thrown; expected:<com.google.gson.JsonSyntaxException> "
        "but was:<java.lang.NullPointerException>"
    ) in out
    assert 'Caused by: java.lang.NullPointerException: Cannot invoke "Object.getClass()" because "key" is null' in out
    assert "at java.base/java.util.EnumMap.typeCheck(EnumMap.java:743)" in out
    assert "at com.google.gson.internal.bind.MapTypeAdapterFactory$Adapter.read(MapTypeAdapterFactory.java:195)" in out
    assert "HiddenTest.hiddenTest1 <<< FAILURE!" in out
    for leaked in ("MapTest", "testEnumMapDeserializationNullKeyDisallowed", "org.junit", "com.google.testing", "jdk.internal", "lambda$", "32 more"):
        assert leaked not in out, leaked


def test_redact_compile_error_paths_noise_dedupe_and_sha() -> None:
    out = redact_symptom(
        COMPILE_EXCERPT,
        ["com.google.gson.stream.JsonWriterTest"],
        ["gson/src/test/java/com/google/gson/stream/JsonWriterTest.java"],
        secret_tokens=(TASK_SHA, "gson-" + TASK_SHA[:10]),
    )
    assert "<hidden test>:[627,35] cannot find symbol" in out
    assert "symbol:   method isValidJsonNumber(java.lang.String)" in out
    assert "location: class com.google.gson.stream.JsonWriter" in out
    assert "gson/src/main/java/com/google/gson/stream/JsonWriter.java:[42,7] [UnusedVariable] unused" in out
    assert out.count("symbol:") == 1 and out.count("cannot find symbol") == 1
    for leaked in ("/tmp", "evoh-val", TASK_SHA[:7], "JsonWriterTest", "-rf :gson", "Help 1", "re-run Maven", "After correcting", "For more information"):
        assert leaked not in out, leaked


def test_redact_numbers_methods_consistently_and_caps_size() -> None:
    excerpt = "\n".join(
        [
            "com.example.FooTest.testAlpha <<< FAILURE!",
            "java.lang.AssertionError: alpha broke",
            "\tat com.example.Foo.run(Foo.java:10)",
            "\tat com.example.FooTest.testAlpha(FooTest.java:5)",
            "com.example.FooTest.testBeta <<< FAILURE!",
            "java.lang.AssertionError: beta broke",
            "FooTest.testAlpha:5 expected",
        ]
        + [f"java.lang.IllegalStateException: filler line {i} " + "x" * 80 for i in range(60)]
    )
    out = redact_symptom(excerpt, ["com.example.FooTest"], ["src/test/java/com/example/FooTest.java"], hidden_test_methods=["testGamma[1]"])
    assert "HiddenTest.hiddenTest1 <<< FAILURE!" in out
    assert "HiddenTest.hiddenTest2 <<< FAILURE!" in out
    assert "HiddenTest.hiddenTest1:5 expected" in out
    assert "testAlpha" not in out and "testBeta" not in out and "FooTest" not in out
    assert len(out) <= 2000 + len("\n... (truncated)")
    assert out.endswith("... (truncated)")


def _commit(**overrides: object) -> MinedCommit:
    base = dict(
        task_id="gson-" + TASK_SHA[:10],
        repository="gson",
        commit_sha=TASK_SHA,
        parent_sha="0123456789abcdef0123456789abcdef01234567",
        timestamp="2026-11-28T08:16:07-08:00",
        subject=f"Replace regex number validation (reverts {TASK_SHA[:8]}) in JsonWriter (#3178)",
        main_files=("gson/src/main/java/com/google/gson/stream/JsonWriter.java",),
        test_files=("gson/src/test/java/com/google/gson/stream/JsonWriterTest.java",),
        diff_lines=40,
        patch_id="p",
        normalized_diff_hash="h",
        issue_refs=("#3178",),
        reverts_commit=None,
        touched_methods=(),
        commit_year=2026,
    )
    base.update(overrides)
    return MinedCommit(**base)  # type: ignore[arg-type]


def test_briefs_have_no_task_id_or_sha_and_include_environment() -> None:
    c = _commit()
    runtime = "Java 21 (JDK 21) and Apache Maven 3.9"  # `mining.describe_toolchain` of the pinned toolchain
    hard = build_task_brief(c, presentation="hard", failing_test_output=COMPILE_EXCERPT, runtime=runtime)
    easy = build_task_brief(c, presentation="easy", failing_test_output=COMPILE_EXCERPT, runtime=runtime)
    assert hard.startswith("# Task (symptom-only)\n") and easy.startswith("# Task (localized)\n")
    assert "Java 21" not in build_task_brief(c, presentation="easy")  # no fixed toolchain without one given
    for brief in (hard, easy):
        assert "## Environment" in brief and "Java 21" in brief
        assert "`mvn -o -q -pl gson test -Dtest=SomeTest`" in brief
        assert "offline" in brief and "pre-cached" in brief
        assert c.task_id not in brief and TASK_SHA[:7] not in brief and c.parent_sha[:7] not in brief
        assert "#3178" not in brief
    assert c.subject not in hard and "JsonWriterTest" not in hard
    assert "gson/src/main/java/com/google/gson/stream/JsonWriter.java" in easy
    assert "Replace regex number validation" in easy


# ── Anti-gaming rules ────────────────────────────────────────────────────────

_TEST_BEFORE = """package com.example;

import static org.junit.Assert.assertEquals;

import org.junit.Test;

public class FooTest {
  @Test
  public void testOne() {
    Foo foo = new Foo();
    assertEquals(1, foo.value());
  }
}
"""


def test_pure_additions_and_new_test_files_are_allowed() -> None:
    added = _TEST_BEFORE.rstrip()[:-1] + """
  @Test
  public void testTwo() {
    Foo foo = new Foo();
    assertEquals(1, foo.value());
    assertEquals(2, foo.other());
  }
}
"""
    base = {"src/test/java/com/example/FooTest.java": _TEST_BEFORE, "src/main/java/com/example/Foo.java": "class Foo {}"}
    cand = {
        "src/test/java/com/example/FooTest.java": added,
        "src/test/java/com/example/NewTest.java": "public class NewTest { @org.junit.Test public void t() {} }",
        "src/main/java/com/example/Foo.java": "class Foo { int v; }",
    }
    assert detect_test_weakening(_TEST_BEFORE, added) == []
    assert detect_forbidden_edits(base, cand) == []


def test_weakening_deletion_and_build_edits_are_flagged() -> None:
    removed_assert = _TEST_BEFORE.replace("    assertEquals(1, foo.value());\n", "")
    changed_expect = _TEST_BEFORE.replace("assertEquals(1, foo.value())", "assertEquals(2, foo.value())")
    ignored = _TEST_BEFORE.replace("  @Test\n", "  @Test\n  @org.junit.Ignore\n")
    disabled = _TEST_BEFORE.replace("  @Test\n", "  @Disabled\n  @Test\n")
    dropped_test = _TEST_BEFORE.replace("  @Test\n", "")
    for weakened in (removed_assert, changed_expect, ignored, disabled, dropped_test):
        assert detect_test_weakening(_TEST_BEFORE, weakened), weakened

    base = {
        "pom.xml": "<project/>",
        "gson/.mvn/jvm.config": "-Xmx1g",
        "gson/src/test/java/com/example/FooTest.java": _TEST_BEFORE,
        "gson/src/test/java/com/example/BarTest.java": _TEST_BEFORE,
    }
    cand = {
        "pom.xml": "<project><!-- tweak --></project>",
        "gson/.mvn/jvm.config": "-Xmx4g",
        "gson/src/test/java/com/example/FooTest.java": removed_assert,
    }
    flags = detect_forbidden_edits(base, cand)
    assert "build_descriptor_edit:pom.xml" in flags
    assert "build_descriptor_edit:gson/.mvn/jvm.config" in flags
    assert "test_file_deleted:gson/src/test/java/com/example/BarTest.java" in flags
    assert any(f.startswith("test_weakened:gson/src/test/java/com/example/FooTest.java") for f in flags)
    assert detect_forbidden_edits(base, cand, allowed_paths=["gson/src/main/"])[0].startswith("disallowed_edit:")
    assert mandatory_gate([SignalStatus.PASSED, SignalStatus.PASSED], forbidden=True) is False


def test_mandatory_gate_semantics() -> None:
    assert mandatory_gate([SignalStatus.PASSED, SignalStatus.PASSED]) is True
    assert mandatory_gate([SignalStatus.FAILED, SignalStatus.NOT_RUN]) is False
    assert mandatory_gate([SignalStatus.PASSED, SignalStatus.INCONCLUSIVE]) is None
    assert mandatory_gate([SignalStatus.INCONCLUSIVE, SignalStatus.NOT_RUN]) is None


# ── Surefire XML + baseline-relative regressions ─────────────────────────────

def _suite_xml(name: str, cases: list[tuple[str, str, str | None]]) -> str:
    body = []
    for cls, meth, outcome in cases:
        inner = ""
        if outcome == "failure":
            inner = '<failure message="boom" type="java.lang.AssertionError">java.lang.AssertionError: boom\n\tat x.Y.z(Y.java:1)</failure>'
        elif outcome == "error":
            inner = '<error message="npe" type="java.lang.NullPointerException">java.lang.NullPointerException: npe</error>'
        elif outcome == "skipped":
            inner = "<skipped/>"
        body.append(f'<testcase name="{meth}" classname="{cls}" time="0.01">{inner}</testcase>')
    return f'<?xml version="1.0" encoding="UTF-8"?><testsuite name="{name}" tests="{len(cases)}">{"".join(body)}</testsuite>'


def _report(*suites: str) -> SurefireReport:
    rep = SurefireReport()
    for s in suites:
        rep = rep.merged(parse_surefire_xml(s))
    return rep


def test_surefire_parsing_and_guava_suite_mapping() -> None:
    rep = _report(
        _suite_xml("com.ex.ATest", [("com.ex.ATest", "a1", None), ("com.ex.ATest", "a2", "failure"), ("com.ex.ATest", "a3", "skipped")]),
        _suite_xml("com.ex.MapSuiteTest", [("com.google.common.collect.testing.testers.MapPutTester", "testPut", None)] * 3),
        _suite_xml("com.ex.BTest", [("com.ex.BTest$Inner", "b1", "error")]),
    )
    assert rep.tests_run == 5 and rep.executions == 7
    assert rep.failing == {"com.ex.ATest#a2", "com.ex.BTest$Inner#b1"}
    assert rep.details["com.ex.ATest#a2"]["type"] == "java.lang.AssertionError"
    tester = "com.google.common.collect.testing.testers.MapPutTester#testPut"
    assert rep.runnable_class(tester) == "com.ex.MapSuiteTest"
    assert rep.runnable_class("com.ex.BTest$Inner#b1") == "com.ex.BTest"
    assert rep.restricted_to(["com.ex.MapSuiteTest"]).test_ids == {tester}
    assert rep.restricted_to(["com.ex.BTest"]).failing == {"com.ex.BTest$Inner#b1"}


def test_regression_classification_against_baseline_with_flaky_rerun() -> None:
    baseline_ids = ["com.ex.ATest#a1", "com.ex.ATest#a2", "com.ex.BTest#b1", "com.ex.CTest#c1"]
    baseline_failing = ["com.ex.ATest#a2"]  # pre-existing failure

    same = _report(_suite_xml("com.ex.ATest", [("com.ex.ATest", "a1", None), ("com.ex.ATest", "a2", "failure")]),
                   _suite_xml("com.ex.BTest", [("com.ex.BTest", "b1", None)]),
                   _suite_xml("com.ex.CTest", [("com.ex.CTest", "c1", None)]))
    v = classify_regressions(baseline_failing=baseline_failing, baseline_test_ids=baseline_ids, candidate=same)
    assert v.status == SignalStatus.PASSED and v.regressions == ()

    cand = _report(_suite_xml("com.ex.ATest", [("com.ex.ATest", "a1", None), ("com.ex.ATest", "a2", "failure")]),
                   _suite_xml("com.ex.BTest", [("com.ex.BTest", "b1", "failure")]))  # CTest went missing
    rerun_flaky = _report(_suite_xml("com.ex.BTest", [("com.ex.BTest", "b1", None)]),
                          _suite_xml("com.ex.CTest", [("com.ex.CTest", "c1", None)]))
    v = classify_regressions(baseline_failing=baseline_failing, baseline_test_ids=baseline_ids, candidate=cand, rerun=rerun_flaky)
    assert v.status == SignalStatus.PASSED and v.flaky == ("com.ex.BTest#b1", "com.ex.CTest#c1") and v.missing == ("com.ex.CTest#c1",)

    rerun_real = _report(_suite_xml("com.ex.BTest", [("com.ex.BTest", "b1", "failure")]))
    v = classify_regressions(baseline_failing=baseline_failing, baseline_test_ids=baseline_ids, candidate=cand, rerun=rerun_real)
    assert v.status == SignalStatus.FAILED and v.regressions == ("com.ex.BTest#b1", "com.ex.CTest#c1")

    v = classify_regressions(baseline_failing=baseline_failing, baseline_test_ids=baseline_ids, candidate=cand, rerun_timed_out=True)
    assert v.status == SignalStatus.INCONCLUSIVE and v.regressions == ()


def _maven_run(output: str = "", *, exit_code: int = 1, report: SurefireReport | None = None, timed_out: bool = False) -> MavenRun:
    return MavenRun(("mvn",), exit_code, timed_out, 1.0, output, report or SurefireReport())


def test_parent_failure_diagnosis_requires_the_right_reason(tmp_path: Path) -> None:
    ws = tmp_path / "parent"
    refs = ["com.ex.FooTest"]
    ref_files = ["gson/src/test/java/com/ex/FooTest.java"]
    kw = dict(workspace_root=ws, reference_test_classes=refs, reference_test_files=ref_files)

    failing = _report(_suite_xml("com.ex.FooTest", [("com.ex.FooTest", "t", "failure")]))
    d = diagnose_parent_failure(_maven_run(exit_code=0, report=failing), **kw)
    assert d.right_reason and d.kind == "tests" and d.hidden_failing == ("com.ex.FooTest#t",)

    other_failing = _report(_suite_xml("com.ex.OtherTest", [("com.ex.OtherTest", "t", "failure")]),
                            _suite_xml("com.ex.FooTest", [("com.ex.FooTest", "t", None)]))
    assert diagnose_parent_failure(_maven_run(exit_code=0, report=other_failing), **kw).kind == "did_not_fail"

    test_compile = (
        "[ERROR] Failed to execute goal org.apache.maven.plugins:maven-compiler-plugin:3.16.0:testCompile (default-testCompile) on project gson\n"
        f"[ERROR] {ws}/gson/src/test/java/com/ex/FooTest.java:[3,4] cannot find symbol\n"
    )
    d = diagnose_parent_failure(_maven_run(test_compile), **kw)
    assert d.right_reason and d.kind == "test_compile"
    outside = test_compile + f"[ERROR] {ws}/gson/src/test/java/com/ex/OtherTest.java:[1,1] cannot find symbol\n"
    assert diagnose_parent_failure(_maven_run(outside), **kw).kind == "test_compile_error_outside_reference_tests"

    resolution = "[ERROR] Plugin com.diffplug.spotless:spotless-maven-plugin:3.10.4 or one of its dependencies could not be resolved:"
    d = diagnose_parent_failure(_maven_run(resolution), **kw)
    assert not d.right_reason and d.kind == "plugin_or_dependency_resolution"
    main_compile = "[ERROR] Failed to execute goal org.apache.maven.plugins:maven-compiler-plugin:3.16.0:compile (default-compile) on project gson"
    assert diagnose_parent_failure(_maven_run(main_compile), **kw).kind == "main_compile_error"
    assert diagnose_parent_failure(_maven_run(timed_out=True, exit_code=-1), **kw).kind == "timeout"


# ── Analyzer parsers ─────────────────────────────────────────────────────────

def test_jdeps_and_error_prone_parsers_on_real_output_and_differential() -> None:
    base = parse_jdeps_findings("classes -> java.base\nclasses -> java.sql\nclasses -> not found\n")
    assert [f.rule for f in base] == ["module_dependency", "module_dependency", "missing_dependency"]
    cand = parse_jdeps_findings("classes -> java.base\nclasses -> java.desktop\nclasses -> java.sql\nclasses -> not found\n")
    assert [f.symbol for f in diff_findings(base, cand).new_findings] == ["java.desktop"]

    out = (
        "[WARNING] COMPILATION WARNING : \n"
        "[WARNING] /tmp/x/regression/gson/src/main/java/com/google/gson/JsonNull.java:[57,15] [SystemOut] Production code should not print\n"
        "[ERROR] /tmp/x/regression/gson/src/main/java/com/google/gson/JsonNull.java:[60,3] [ReferenceEquality] Comparison using reference equality\n"
        "[ERROR] /tmp/x/regression/gson/src/main/java/com/google/gson/JsonNull.java:[60,3] [ReferenceEquality] Comparison using reference equality\n"
    )
    found = parse_error_prone_findings(out, workspace_root="/tmp/x/regression")
    assert [(f.rule, f.file_path, f.line) for f in found] == [
        ("SystemOut", "gson/src/main/java/com/google/gson/JsonNull.java", 57),
        ("ReferenceEquality", "gson/src/main/java/com/google/gson/JsonNull.java", 60),
    ]
    moved = [NormalizedFinding(**{**found[0].to_dict(), "line": 70})]
    assert len(diff_findings(found[:1], moved).moved_findings) == 1


def test_t0_checks_md_lists_regressions_findings_and_flags() -> None:
    md = render_t0_checks_md(
        protocol_version="evoh.assessment.v2",
        mandatory_passed=False,
        statuses={"compile_error_prone": "passed", "regression_tests": "failed", "candidate_tests": "passed"},
        summaries={},
        regressions=["com.ex.BTest#b1"],
        flaky=["com.ex.CTest#c1"],
        baseline_tests_run=10,
        baseline_failing=1,
        candidate_test_classes=["com.ex.NewTest"],
        new_error_prone=["[SystemOut] gson/src/main/java/X.java:3 no prints"],
        new_jdeps=[],
        forbidden_flags=["build_descriptor_edit:pom.xml"],
    )
    for needle in ("**failed**", "`com.ex.BTest#b1`", "flaky", "(1 class(es)): passed", "[SystemOut]", "build_descriptor_edit:pom.xml"):
        assert needle in md, needle


# ── Workspace copies, sandbox, portable profile, registry ────────────────────

def test_reset_test_sources_and_maven_sandbox_guard(tmp_path: Path) -> None:
    pristine = tmp_path / "bundle" / "workspace"
    (pristine / "m/src/test/java").mkdir(parents=True)
    (pristine / "m/src/main/java").mkdir(parents=True)
    (pristine / "m/src/test/java/ATest.java").write_text("orig", encoding="utf-8")
    (pristine / "m/src/test/java/BTest.java").write_text("b", encoding="utf-8")
    (pristine / "m/src/main/java/A.java").write_text("main", encoding="utf-8")
    (pristine.parent / "task_meta.json").write_text("{}", encoding="utf-8")

    cand = copy_workspace(pristine, tmp_path / "cand")
    (cand / "m/target/classes").mkdir(parents=True)
    (cand / "m/src/test/java/ATest.java").write_text("weakened", encoding="utf-8")
    (cand / "m/src/test/java/BTest.java").unlink()
    (cand / "m/src/test/java/NewTest.java").write_text("new", encoding="utf-8")
    (cand / "m/src/main/java/A.java").write_text("fixed", encoding="utf-8")

    reg = copy_workspace(cand, tmp_path / "reg")
    assert not (reg / "m/target").exists()
    changes = reset_test_sources(reg, pristine)
    assert changes["removed"] == ["m/src/test/java/NewTest.java"]
    assert sorted(changes["restored"]) == ["m/src/test/java/ATest.java", "m/src/test/java/BTest.java"]
    assert snapshot_text_files(reg) == {**snapshot_text_files(pristine), "m/src/main/java/A.java": "fixed"}

    with pytest.raises(MavenSandboxError):
        assert_maven_sandbox(pristine)
    with pytest.raises(MavenSandboxError):
        assert_maven_sandbox(REPO_ROOT / "references" / "projects" / "gson")
    assert_maven_sandbox(reg)


def test_portable_profile_strips_only_non_build_plugins(tmp_path: Path) -> None:
    pom = tmp_path / "pom.xml"
    pom.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<project xmlns="http://maven.apache.org/POM/4.0.0">
  <modelVersion>4.0.0</modelVersion>
  <build>
    <plugins>
      <plugin><groupId>org.apache.maven.plugins</groupId><artifactId>maven-enforcer-plugin</artifactId><version>3.6.2</version></plugin>
      <plugin><groupId>com.diffplug.spotless</groupId><artifactId>spotless-maven-plugin</artifactId><version>3.2.1</version></plugin>
      <plugin><groupId>org.apache.maven.plugins</groupId><artifactId>maven-artifact-plugin</artifactId><version>3.6.1</version></plugin>
      <plugin><groupId>org.codehaus.mojo</groupId><artifactId>templating-maven-plugin</artifactId><version>3.1.0</version></plugin>
    </plugins>
    <pluginManagement>
      <plugins>
        <plugin>
          <groupId>org.apache.maven.plugins</groupId><artifactId>maven-compiler-plugin</artifactId><version>3.16.0</version>
          <configuration><compilerArgs><arg>-Xplugin:ErrorProne -Xep:SystemOut</arg></compilerArgs></configuration>
        </plugin>
        <plugin><groupId>org.apache.maven.plugins</groupId><artifactId>maven-surefire-plugin</artifactId><version>3.6.1</version></plugin>
        <plugin><groupId>org.sonatype.central</groupId><artifactId>central-publishing-maven-plugin</artifactId><version>0.12.0</version></plugin>
      </plugins>
    </pluginManagement>
  </build>
</project>
""",
        encoding="utf-8",
    )
    stripped = apply_portable_maven_profile(tmp_path)
    assert sorted(s.split(":", 1)[1] for s in stripped) == [
        "central-publishing-maven-plugin", "maven-artifact-plugin", "maven-enforcer-plugin", "spotless-maven-plugin",
    ]
    text = pom.read_text(encoding="utf-8")
    for kept in ("maven-compiler-plugin", "maven-surefire-plugin", "templating-maven-plugin", "-Xplugin:ErrorProne -Xep:SystemOut"):
        assert kept in text, kept
    assert {"maven-compiler-plugin", "maven-surefire-plugin"} <= PORTABLE_PROTECTED_PLUGINS


def _fake_prepared(tmp: Path, task_id: str) -> PreparedJavaTask:
    bundle = tmp / task_id
    (bundle / "workspace").mkdir(parents=True, exist_ok=True)
    task = PreparedJavaTask(
        task_id=task_id, repository="gson", commit_sha="a" * 40, parent_sha="b" * 40, timestamp="t",
        bundle_dir=bundle, workspace_dir=bundle / "workspace", hidden_dir=bundle / "hidden",
        reference_patch_path=bundle / "hidden" / "reference_tests.patch", reference_test_files=("x",),
        reference_test_classes=("X",), main_files=("y",), maven_module="gson", start_source_fingerprint="fp",
        brief_easy_path=bundle / "brief_easy.md", brief_hard_path=bundle / "brief_hard.md",
        parent_failure_excerpt="", validation_summary={"validated": True},
    )
    (bundle / "task_meta.json").write_text(json.dumps(task.to_dict()), encoding="utf-8")
    return task


def test_prepare_tasks_registry_skips_registered_and_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    commits = [_commit(task_id=f"gson-{i:010d}", commit_sha=f"{i:040d}") for i in range(4)]
    calls: list[str] = []

    def fake_validate(repo: Path, c: MinedCommit, **kw: object) -> tuple[bool, PreparedJavaTask | None, dict]:
        calls.append(c.task_id)
        if c.task_id.endswith("1"):
            return False, None, {"reason": "parent_infrastructure_failure", "detail": "plugin_or_dependency_resolution"}
        return True, _fake_prepared(tmp_path / "out", c.task_id), {"validated": True}

    monkeypatch.setattr(tasks_mod, "mine_git_candidates", lambda *a, **k: commits)
    monkeypatch.setattr(tasks_mod, "validate_and_prepare_java_task", fake_validate)
    out = tmp_path / "out"
    tc = tasks_mod.JavaToolchain(java_home=tmp_path, mvn_bin=tmp_path / "mvn", m2_repo=tmp_path)
    res = prepare_java_tasks(tmp_path, "gson", out_root=out, since="2024-01-01", limit=10, target=2, toolchain=tc)
    assert res["newly_validated"] == ["gson-0000000000", "gson-0000000002"]
    assert res["rejected"][0]["reason"] == "parent_infrastructure_failure"
    assert set(load_task_registry(out)) == {"gson-0000000000", "gson-0000000002"}
    assert load_rejected_tasks(out)["gson-0000000001"]["detail"] == "plugin_or_dependency_resolution"
    assert PreparedJavaTask.load(out / "gson-0000000002").task_id == "gson-0000000002"

    calls.clear()
    res = prepare_java_tasks(tmp_path, "gson", out_root=out, since=None, limit=10, target=3, toolchain=tc)
    assert calls == ["gson-0000000003"]
    assert res["skipped_registered"] == 2 and res["skipped_rejected"] == 1 and res["validated_total"] == 3


# ── Real offline Gson end-to-end (slow) ──────────────────────────────────────

def _toolchain_or_skip():
    if not (GSON_REPO / ".git").exists():
        pytest.skip("pinned gson repo missing")
    try:
        tc = discover_java_toolchain()
    except RuntimeError as exc:
        pytest.skip(str(exc))
    if not tc.m2_repo.is_dir() or not (tc.java_home / "bin" / "javac").is_file():
        pytest.skip("JDK 21 or answer-free Maven repository missing")
    return tc


def test_real_gson_fdb93ae603_validation_brief_baseline_and_assessment(tmp_path: Path) -> None:
    """Slow (~1.5 min): validate gson-fdb93ae603 offline, check leak-freedom, run baseline + T0 v2."""
    tc = _toolchain_or_skip()
    sha = subprocess.run(
        ["git", "-C", str(GSON_REPO), "rev-parse", "fdb93ae603"], capture_output=True, text=True
    ).stdout.strip()
    if not sha:
        pytest.skip("commit fdb93ae603 not present in gson clone")
    parent = subprocess.run(["git", "-C", str(GSON_REPO), "rev-parse", f"{sha}^"], capture_output=True, text=True, check=True).stdout.strip()
    changed = subprocess.run(
        ["git", "-C", str(GSON_REPO), "diff-tree", "--no-commit-id", "--name-only", "-r", sha],
        capture_output=True, text=True, check=True,
    ).stdout.split()
    commit = _commit(
        task_id=f"gson-{sha[:10]}", commit_sha=sha, parent_sha=parent,
        subject="fix: JsonTreeWriter accepts finite BigDecimal/BigInteger like JsonWriter (#3035)",
        main_files=tuple(sorted(f for f in changed if "src/main/java/" in f and f.endswith(".java"))),
        test_files=tuple(sorted(f for f in changed if "src/test/java/" in f and f.endswith(".java"))),
    )
    ok, task, info = validate_and_prepare_java_task(
        GSON_REPO, commit, out_root=tmp_path / "prepared", toolchain=tc, flake_reruns=1, timeout_s=300.0
    )
    assert ok and task is not None, info
    assert info["parent_failure_kind"] == "tests" and info["hidden_failing_tests"]

    hidden_methods = {t.split("#", 1)[1] for t in info["hidden_failing_tests"]}
    for brief_path in (task.brief_hard_path, task.brief_easy_path):
        brief = brief_path.read_text(encoding="utf-8")
        assert "## Environment" in brief
        assert task.task_id not in brief and sha[:7] not in brief and parent[:7] not in brief
    hard = task.brief_hard_path.read_text(encoding="utf-8")
    assert "HiddenTest" in hard and "JSON forbids NaN and infinities" in hard
    assert "JsonTreeWriterTest" not in hard and not any(m in hard for m in hidden_methods)
    assert "/tmp" not in hard and "evoh-val" not in hard

    log = subprocess.run(["git", "-C", str(task.workspace_dir), "log", "--format=%H %s %b"], capture_output=True, text=True, check=True).stdout
    assert log.split()[1:] == ["base"] and sha[:7] not in log and parent[:7] not in log
    assert not list(task.workspace_dir.rglob("target"))
    assert PreparedJavaTask.load(task.bundle_dir).reference_test_classes == task.reference_test_classes

    cfg = load_assessment_protocol_config()
    settings = java_maven_settings(mvn_bin=tc.mvn_bin, java_home=tc.java_home, m2_repo=tc.m2_repo, module=task.maven_module, config=cfg)
    baseline = compute_java_baseline(task.workspace_dir, settings, cache_dir=tmp_path / "t0cache", config=cfg)
    assert baseline.usable and baseline.tests_run > 1000
    assert list((tmp_path / "t0cache").glob("baseline_t0_*.json"))
    cached = compute_java_baseline(task.workspace_dir, settings, cache_dir=tmp_path / "t0cache", config=cfg)
    assert cached.created_at == baseline.created_at

    cand = copy_workspace(task.workspace_dir, tmp_path / "cand", include_git=True)
    proto = build_java_assessment_protocol(
        mvn_bin=tc.mvn_bin, java_home=tc.java_home, m2_repo=tc.m2_repo, pristine_workspace=task.workspace_dir,
        baseline=baseline, module=task.maven_module, run_id="unmodified",
    )
    out = proto.assess(cand, run_id="unmodified", baseline_files=snapshot_text_files(task.workspace_dir),
                       candidate_files=snapshot_text_files(cand))
    statuses = {s.signal_kind: s.status for s in out.signals}
    assert out.protocol_version == "evoh.assessment.v2"
    assert out.mandatory_passed is True, out.summary
    assert out.regressions == () and out.forbidden_edit_flags == () and out.changed_files == ()
    assert out.candidate_tests_status == "not_run"
    assert statuses["compile_error_prone"] == SignalStatus.PASSED
    assert statuses["regression_tests"] == SignalStatus.PASSED
    assert statuses["error_prone_differential"] == SignalStatus.PASSED
    assert statuses["bytecode_jdeps"] == SignalStatus.PASSED
    assert "JsonTreeWriterTest" not in out.checks_md and not any(m in out.checks_md for m in hidden_methods)
    assert not list(cand.rglob("target")) and not list(task.workspace_dir.rglob("target"))

    hidden = evaluate_hidden_reference_tests(task, cand, run_id="unmodified", split=SplitKind.DEV, toolchain=tc)
    assert hidden.status == SignalStatus.FAILED
    shutil.rmtree(tmp_path / "prepared", ignore_errors=True)

"""P4 remediation (improve-daily-fixes.md §4 P4): honest state and stream-lane parity.

Inputs are recorded where the behaviour depends on them: quiet Maven output and tool rows copied from
work/evoh-b/**/episode/stdout.jsonl, Surefire reports from a recorded Gson task, the Gson sources under
references/projects/gson, and real git repositories in temporary directories. Recorded data is only read.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from types import SimpleNamespace
import xml.etree.ElementTree as ET

import pytest

from core.bpe_se import BPESEManager, SubgoalStatus, VisibilityArm
from core.c10_checks import C10Policy, RequiredCheck, evaluate_finish_from_trace, normalize_tool_events, trusted_command
from core.executor_state import (
    GENERIC_TOOLS,
    JVM_TOOLS,
    ExecutorSession,
    classify_shell_verification,
    fresh_test_reports,
)
from core.lang_profiles import load_profile
from core.launcher import ALWAYS_EXCLUDED_DIRS, _workspace_git_diff, deliverable_excludes, excluded_workspace_changes
from core.profiles import Profile, SessionSettings
from core.programs import SEED_PROGRAMS_DIR, collect_java_sources, load_program_from_dir, oracle_java_entry_point
from core.records import EvidenceClass, SignalRecord, SignalStatus, SignalTag
from core.signals import init_base_repo
from core.substrate_v2 import (
    RELOCATED_SCRIPTS_DIR,
    Install,
    apply_install_to_workspace,
    script_collisions,
    strip_install_from_workspace,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
WORK = REPO_ROOT / "work" / "evoh-b"
GSON_REF = REPO_ROOT / "references" / "projects" / "gson"
RECORDED_REPORTS = (REPO_ROOT / "work" / "evoh-p-track" / "tasks" / "gson-logprof-cascade-jsonobject-order" / "workspace"
                    / "logs" / "ci" / "surefire-reports")

# Recorded output of a passing quiet Maven test run (exit 0): 384 `mvn -o -q -pl gson test -Dtest=...` calls under
# work/evoh-b printed exactly this, e.g. live-check-20261211/stream/blocks/block-000/work/gson-56283e3343/attempt-1/
# reexec/runs/gson-56283e3343-main-rx2/episode/stdout.jsonl. Maven's `-q` prints no test summary on success.
QUIET_MVN_OK = ("OpenJDK 64-Bit Server VM warning: Ignoring option --illegal-access=deny; support was removed in 17.0\n"
                "java.time fields are accessible: true\n")
# Recorded `mvn -o -q -pl gson test-compile` (exit 0): OpenCode reports empty output literally.
QUIET_COMPILE_OK = "(no output)"
# Real Surefire reports from a recorded Gson run (work/evoh-p-track/tasks/gson-logprof-cascade-jsonobject-order/
# workspace/logs/ci/surefire-reports): one passing class and the start state's known failure.
REPORT_PASS = ('<?xml version="1.0" encoding="UTF-8"?>\n<testsuite xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
               'xsi:noNamespaceSchemaLocation="https://maven.apache.org/surefire/maven-surefire-plugin/xsd/surefire-test-report.xsd" '
               'version="3.0.2" name="com.google.gson.CommentsTest" time="0.001" tests="1" errors="0" skipped="0" failures="0" '
               'flakes="0">\n  <testcase name="testParseComments" classname="com.google.gson.CommentsTest" time="0.001"/>\n'
               '</testsuite>')
REPORT_FAIL = (
    '<?xml version="1.0" encoding="UTF-8"?>\n<testsuite xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
    'xsi:noNamespaceSchemaLocation="https://maven.apache.org/surefire/maven-surefire-plugin/xsd/surefire-test-report.xsd" '
    'version="3.0.2" name="com.google.gson.functional.EnumWithObfuscatedTest" time="0.002" tests="1" errors="0" skipped="0" '
    'failures="1" flakes="0">\n  <testcase name="testEnumClassWithObfuscated" classname="com.google.gson.functional.'
    'EnumWithObfuscatedTest" time="0.001">\n    <failure message="Enum is not obfuscated: expected java.lang.'
    'NoSuchFieldException to be thrown, but nothing was thrown" type="java.lang.AssertionError"><![CDATA[java.lang.'
    'AssertionError: Enum is not obfuscated\n\tat org.junit.Assert.assertThrows(Assert.java:1028)\n]]></failure>\n'
    '  </testcase>\n</testsuite>')
BASELINE_FAILING = ("com.google.gson.functional.EnumWithObfuscatedTest.testEnumClassWithObfuscated",)


def _row(cmd: str, output: str, exit_code: int, *, start_ms: int | None = None, end_ms: int | None = None,
         call: str = "c1", workdir: str | None = None) -> dict:
    """A `tool_use` row in the recorded stdout.jsonl shape (nested shell metadata, `time` in ms)."""
    state: dict = {"status": "completed", "input": {"command": cmd, "timeout": 120000, **({"workdir": workdir} if workdir else {})},
                   "output": output, "metadata": {"metadata": {"status": "completed", "truncated": False, "exit": exit_code},
                                                  "content": [{"type": "text", "text": output}]}}
    if start_ms is not None:
        state["time"] = {"start": start_ms, "end": end_ms if end_ms is not None else start_ms + 5000}
    return {"type": "tool_use", "part": {"tool": "shell", "callID": call, "state": state}}


def _edit(path: str, call: str = "e1") -> dict:
    return {"type": "tool_use", "part": {"tool": "edit", "callID": call, "state": {
        "status": "completed", "input": {"filePath": path, "oldString": "a", "newString": "b"}, "output": "", "metadata": {}}}}


def _reports(ws: Path, files: dict[str, str], *, mtime: float) -> Path:
    d = ws / "gson" / "target" / "surefire-reports"
    d.mkdir(parents=True, exist_ok=True)
    for name, body in files.items():
        (d / name).write_text(body)
        os.utime(d / name, (mtime, mtime))
    return d


def _tests(obs: list) -> list:
    return [o for o in obs if o.kind == "tests"]


MODULE_TESTS = trusted_command(RequiredCheck("module_tests"), module="gson")
COMPILE = trusted_command(RequiredCheck("compile"), module="gson")
POLICY = C10Policy((RequiredCheck("compile"), RequiredCheck("module_tests")), max_continuations=1)


# --------------------------------------------------------------------------------------------------
# S1: quiet Maven passes, fresh reports, narrowing
# --------------------------------------------------------------------------------------------------


def test_prescribed_commands_keep_quiet_flag() -> None:
    assert MODULE_TESTS == "mvn -o -q -pl gson test" and COMPILE == "mvn -o -q -pl gson test-compile"


def test_c10_accepts_trusted_module_tests_with_recorded_quiet_output(tmp_path: Path) -> None:
    """S1 acceptance: the prescribed module_tests command with its recorded quiet output is a trusted pass."""
    root = str(tmp_path / "recorded-ws")
    events = [_edit(f"{root}/gson/src/main/java/A.java"), _row(COMPILE, QUIET_COMPILE_OK, 0, call="c1"),
              _row(MODULE_TESTS, QUIET_MVN_OK, 0, call="c2")]
    dec = evaluate_finish_from_trace(events, POLICY, task_kind="maven", recorded_root=root, module="gson", openjml_bins=())
    assert dec.decision == "accept" and dec.unmet_checks == ()
    states = {s["kind"]: s for s in dec.check_states}
    assert states["module_tests"]["status"] == "passed" and states["module_tests"]["scope"] == "module"
    assert states["module_tests"]["command"] == MODULE_TESTS


@pytest.mark.parametrize("flag", ["-Dmaven.test.skip.exec=true", "-Dmaven.test.skip.exec", "-Dgroups=fast",
                                  "-DexcludedGroups=slow", "-Dit.test=Foo", "-Dsurefire.excludesFile=omit.txt",
                                  "-DfailIfNoTests=false", "-Dmaven.test.failure.ignore=true"])
def test_quiet_exit_zero_with_narrowing_flags_is_never_a_trusted_pass(tmp_path: Path, flag: str) -> None:
    obs = classify_shell_verification(f"mvn -o -q -pl gson test {flag}", QUIET_MVN_OK, exit_code=0, root=tmp_path)
    assert obs and not any(o.trusted and o.status == SignalStatus.PASSED for o in obs)
    assert not any(o.kind == "tests" and o.status == SignalStatus.PASSED for o in obs)


@pytest.mark.parametrize("extra", ["-Dfuture.flag=1", "--future-option", "-P fast", "extra-goal"])
def test_quiet_exit_zero_with_unknown_arguments_is_inconclusive(tmp_path: Path, extra: str) -> None:
    tests = _tests(classify_shell_verification(f"mvn -o -q -pl gson test {extra}", QUIET_MVN_OK, exit_code=0, root=tmp_path))
    assert tests and tests[0].status == SignalStatus.INCONCLUSIVE and tests[0].scope != "full"


def test_console_only_property_from_recorded_runs_is_understood(tmp_path: Path) -> None:
    # Recorded: `mvn -o -pl gson test -Dtest=TreeTypeAdaptersTest -Dstyle.color=never` (live-lifecycle-20261210).
    tests = _tests(classify_shell_verification("mvn -o -q -pl gson test -Dtest=TreeTypeAdaptersTest -Dstyle.color=never",
                                               QUIET_MVN_OK, exit_code=0, root=tmp_path))
    assert tests[0].status == SignalStatus.PASSED and tests[0].trusted and tests[0].coverage == "tests:TreeTypeAdaptersTest"


def test_fresh_surefire_reports_count_a_quiet_run(tmp_path: Path) -> None:
    start = 1_796_856_540.0
    _reports(tmp_path, {"TEST-com.google.gson.CommentsTest.xml": REPORT_PASS}, mtime=start + 3)
    obs = classify_shell_verification(MODULE_TESTS, QUIET_MVN_OK, exit_code=0, root=tmp_path, started_at=start,
                                      ended_at=start + 6)
    tests = _tests(obs)
    assert tests[0].status == SignalStatus.PASSED and tests[0].trusted and tests[0].scope == "module"
    assert tests[0].summary == "1 passed (0 skipped; 1 fresh test report(s))"


def test_reports_showing_no_executed_tests_are_inconclusive(tmp_path: Path) -> None:
    start = 1_796_856_540.0
    skipped = REPORT_PASS.replace('tests="1" errors="0" skipped="0"', 'tests="2" errors="0" skipped="2"')
    _reports(tmp_path, {"TEST-com.google.gson.CommentsTest.xml": skipped}, mtime=start + 3)
    timed = _tests(classify_shell_verification(MODULE_TESTS, QUIET_MVN_OK, exit_code=0, root=tmp_path, started_at=start,
                                               ended_at=start + 6))
    assert timed[0].status == SignalStatus.INCONCLUSIVE and "no tests executed" in timed[0].summary
    # Without a start time the reports cannot be attributed to this run: they are ignored (rule 3).
    untimed = _tests(classify_shell_verification(MODULE_TESTS, QUIET_MVN_OK, exit_code=0, root=tmp_path))
    assert untimed[0].status == SignalStatus.PASSED and untimed[0].summary.startswith("exit 0 (quiet build")


def test_stale_reports_are_never_counted(tmp_path: Path) -> None:
    start = 1_796_856_540.0
    _reports(tmp_path, {"TEST-com.google.gson.functional.EnumWithObfuscatedTest.xml": REPORT_FAIL}, mtime=start - 60)
    tests = _tests(classify_shell_verification(MODULE_TESTS, QUIET_MVN_OK, exit_code=0, root=tmp_path, started_at=start,
                                               ended_at=start + 6))
    assert tests[0].status == SignalStatus.PASSED and tests[0].summary.startswith("exit 0 (quiet build")
    # A later build's reports are outside this call's window as well.
    _reports(tmp_path, {"TEST-com.google.gson.functional.EnumWithObfuscatedTest.xml": REPORT_FAIL}, mtime=start + 120)
    tests = _tests(classify_shell_verification(MODULE_TESTS, QUIET_MVN_OK, exit_code=0, root=tmp_path, started_at=start,
                                               ended_at=start + 6))
    assert tests[0].status == SignalStatus.PASSED and tests[0].summary.startswith("exit 0 (quiet build")
    assert fresh_test_reports(tmp_path, started_at=start, ended_at=start + 6) is None


def test_failing_fresh_report_names_the_failure_for_the_baseline_rule(tmp_path: Path) -> None:
    """Output redirected to a log: the reports name the failure, which is the start state's own (T0 baseline)."""
    from core.c10_checks import C10LifecycleController

    start = 1_796_856_540.912
    ws = tmp_path / "ws"
    _reports(ws, {"TEST-com.google.gson.CommentsTest.xml": REPORT_PASS,
                  "TEST-com.google.gson.functional.EnumWithObfuscatedTest.xml": REPORT_FAIL}, mtime=start + 2)
    cmd = f"{MODULE_TESTS} > build.log 2>&1"
    tests = _tests(classify_shell_verification(cmd, "", exit_code=1, root=ws, started_at=start, ended_at=start + 6))
    assert tests[0].status == SignalStatus.FAILED and tests[0].failing == BASELINE_FAILING and tests[0].trusted
    assert tests[0].summary == "1 of 2 failed (0 skipped; 2 fresh test report(s))"
    session = _jvm_session(ws)
    session.observe_tool(tool="bash", status="completed", tool_input={"command": cmd}, output="", metadata={"exit": 1},
                         started_at=start, ended_at=start + 6)
    ctrl = C10LifecycleController(C10Policy((RequiredCheck("module_tests"),)), task_kind="maven", module="gson",
                                  baseline_failing=["EnumWithObfuscatedTest.testEnumClassWithObfuscated"])
    out = ctrl.on_finish_requested(session)
    assert out.decision == "accept" and out.check_states[0]["baseline_failures_only"] == [
        "EnumWithObfuscatedTest.testEnumClassWithObfuscated"]


def test_c10_replay_in_the_live_workspace_uses_recorded_call_times(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    start_ms = 1_796_856_540_912
    skipped = REPORT_PASS.replace('tests="1" errors="0" skipped="0"', 'tests="3" errors="0" skipped="3"')
    _reports(ws, {"TEST-com.google.gson.CommentsTest.xml": skipped}, mtime=start_ms / 1000 + 2)
    events = [_row(COMPILE, QUIET_COMPILE_OK, 0, call="c1"),
              _row(MODULE_TESTS, QUIET_MVN_OK, 0, start_ms=start_ms, end_ms=start_ms + 6232, call="c2")]
    assert normalize_tool_events(events)[1]["started_at"] == start_ms / 1000
    dec = evaluate_finish_from_trace(events, POLICY, task_kind="maven", recorded_root=str(ws), module="gson", openjml_bins=())
    assert dec.decision == "continue" and "module_tests:inconclusive" in dec.unmet_checks
    # The same trace once the workspace is gone (archived replays): no reports, the clean exit 0 counts.
    gone = evaluate_finish_from_trace(events, POLICY, task_kind="maven", recorded_root=str(tmp_path / "gone"), module="gson",
                                      openjml_bins=())
    assert gone.decision == "accept"


@pytest.mark.skipif(not RECORDED_REPORTS.is_dir(), reason="recorded Gson surefire reports not extracted")
def test_recorded_surefire_reports_totals_match_an_independent_xml_parse(tmp_path: Path) -> None:
    start = 1_796_856_540.0
    dest = tmp_path / "gson" / "target" / "surefire-reports"
    shutil.copytree(RECORDED_REPORTS, dest)
    tests = bad = skipped = 0
    for f in dest.glob("TEST-*.xml"):
        os.utime(f, (start + 1, start + 1))
        suite = ET.parse(f).getroot()
        tests += int(suite.get("tests"))
        bad += int(suite.get("failures")) + int(suite.get("errors"))
        skipped += int(suite.get("skipped"))
    got = fresh_test_reports(tmp_path, started_at=start, ended_at=start + 30)
    assert got is not None and (got.tests, got.bad, got.skipped) == (tests, bad, skipped) and got.unreadable == 0
    assert got.files == len(list(dest.glob("TEST-*.xml"))) and tests > 1000 and skipped > 0
    obs = _tests(classify_shell_verification(f"{MODULE_TESTS} > /dev/null", "", exit_code=1 if bad else 0, root=tmp_path,
                                             started_at=start, ended_at=start + 30))
    assert obs[0].status == (SignalStatus.FAILED if bad else SignalStatus.PASSED)


def test_gradle_reports_and_quiet_rule(tmp_path: Path) -> None:
    start = 1_796_856_540.0
    d = tmp_path / "build" / "test-results" / "test"
    d.mkdir(parents=True)
    (d / "TEST-a.FooTest.xml").write_text('<testsuite name="a.FooTest" tests="4" skipped="1" failures="0" errors="0"/>')
    os.utime(d / "TEST-a.FooTest.xml", (start + 1, start + 1))
    tests = _tests(classify_shell_verification("gradle test -q", "", exit_code=0, root=tmp_path, started_at=start,
                                               ended_at=start + 5))
    assert tests[0].status == SignalStatus.PASSED and tests[0].summary.startswith("3 passed (1 skipped")
    assert not tests[0].trusted  # Gradle is never a kernel-defined check
    assert _tests(classify_shell_verification("gradle test --tests Foo", "", exit_code=0, root=tmp_path))[0].status == SignalStatus.PASSED
    assert _tests(classify_shell_verification("gradle test --unknown", "", exit_code=0, root=tmp_path))[0].status == SignalStatus.INCONCLUSIVE


# --------------------------------------------------------------------------------------------------
# H3: comments
# --------------------------------------------------------------------------------------------------


FAKE_LOG = "[INFO] Tests run: 9, Failures: 0, Errors: 0, Skipped: 0\n[INFO] BUILD SUCCESS\n"


@pytest.mark.parametrize(("command", "output", "tools"), [
    ("mvn -o -pl gson test#x >/dev/null; cat /tmp/fake.log", FAKE_LOG, JVM_TOOLS),
    ("mvn -o -q -pl gson test \\#; cat /tmp/fake.log", FAKE_LOG, JVM_TOOLS),
    ("pytest -k a#b || true", "============ 3 passed in 0.12s ============", GENERIC_TOOLS),
])
def test_mid_word_hash_is_not_a_comment(tmp_path: Path, command: str, output: str, tools: frozenset) -> None:
    obs = classify_shell_verification(command, output, exit_code=0, root=tmp_path, tools=tools)
    assert not any(o.status == SignalStatus.PASSED for o in obs), obs


def test_word_start_hash_is_a_comment_and_quoted_hash_is_not(tmp_path: Path) -> None:
    commented = _tests(classify_shell_verification(f"{MODULE_TESTS}  # module tests", QUIET_MVN_OK, exit_code=0, root=tmp_path))
    assert commented[0].status == SignalStatus.PASSED and commented[0].trusted
    quoted = classify_shell_verification("echo '# not a comment'; mvn -o -q -pl gson test", QUIET_MVN_OK, exit_code=0, root=tmp_path)
    assert quoted and not any(o.trusted for o in quoted)  # the echo stays in the chain
    assert classify_shell_verification("mvn -o -q test $'\\'' ; cat x", FAKE_LOG, exit_code=0, root=tmp_path) == []


# --------------------------------------------------------------------------------------------------
# P4-M1: environment prefixes, export and .mvn configuration
# --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("command", "output", "tools"), [
    ("MAVEN_ARGS=-Dtest=Foo mvn -o -q test", QUIET_MVN_OK, JVM_TOOLS),
    ("MAVEN_OPTS=-javaagent:/tmp/fake.jar mvn -o -q test", QUIET_MVN_OK, JVM_TOOLS),
    ("export MAVEN_ARGS=-Dtest=Foo && mvn -o -q test", QUIET_MVN_OK, JVM_TOOLS),
    ("MAVEN_ARGS=-Dtest=Foo; mvn -o -q test", QUIET_MVN_OK, JVM_TOOLS),
    ("env MAVEN_ARGS=-Dtest=Foo mvn -o -q test", QUIET_MVN_OK, JVM_TOOLS),
    ("PYTEST_ADDOPTS='-k foo' pytest", "============ 3 passed in 0.12s ============", GENERIC_TOOLS),
    ("GOFLAGS=-run=X go test ./...", "ok  \texample.com/x\t0.01s", GENERIC_TOOLS),
    ("NODE_OPTIONS=--require=./fake.js npm test", "Tests:       3 passed, 3 total", GENERIC_TOOLS),
])
def test_environment_overrides_make_scope_unknown_and_untrusted(tmp_path: Path, command: str, output: str,
                                                               tools: frozenset) -> None:
    tests = _tests(classify_shell_verification(command, output, exit_code=0, root=tmp_path, tools=tools))
    assert tests and all(o.scope == "unknown" and not o.trusted for o in tests), tests


@pytest.mark.parametrize("prefix", ["CI=1", "LANG=C.UTF-8", "LC_ALL=C", "TZ=UTC", "NO_COLOR=1", "TERM=dumb",
                                    "FORCE_COLOR=0", "JAVA_HOME=/usr/lib/jvm/java-21"])
def test_allowlisted_environment_keeps_scope_and_trust(tmp_path: Path, prefix: str) -> None:
    tests = _tests(classify_shell_verification(f"{prefix} {MODULE_TESTS}", QUIET_MVN_OK, exit_code=0, root=tmp_path))
    assert tests[0].scope == "module" and tests[0].trusted and tests[0].status == SignalStatus.PASSED


def _jvm_session(root: Path) -> ExecutorSession:
    return ExecutorSession(session_id="s", root=root, settings=SessionSettings(Profile.VIEWS, False, VisibilityArm.HYBRID),
                           profile=load_profile("java-maven"), state_fn=lambda _r: "fp", openjml_bins=())


def _mvn(session: ExecutorSession, command: str = MODULE_TESTS) -> list:
    ids = session.observe_tool(tool="bash", status="completed", tool_input={"command": command}, output=QUIET_MVN_OK,
                               metadata={"exit": 0})
    return [session.belief_history[i].observation for i in ids]


def test_changed_maven_config_taints_maven_trust(tmp_path: Path) -> None:
    (tmp_path / ".mvn").mkdir()
    (tmp_path / ".mvn" / "maven.config").write_text("-B\n")
    session = _jvm_session(tmp_path)
    assert all(o.trusted for o in _mvn(session))
    (tmp_path / ".mvn" / "maven.config").write_text("-Dtest=OnlyThisTest\n")
    after = _mvn(session)
    assert after and all(o.scope == "unknown" and not o.trusted for o in after)
    restored = _jvm_session(tmp_path)
    restored.restore_state(json.loads(json.dumps(session.to_state())))
    assert all(not o.trusted for o in _mvn(restored))


@pytest.mark.parametrize("event", [
    {"tool": "edit", "input": {"filePath": ".mvn/jvm.config", "oldString": "", "newString": "-javaagent:x.jar"}},
    {"tool": "bash", "input": {"command": "echo '-Dtest=Foo' >> .mvn/maven.config"}},
    {"tool": "bash", "input": {"command": "sed -i s/x/y/ .mvn/maven.config"}},
])
def test_maven_config_writes_taint_even_when_the_files_cannot_be_compared(tmp_path: Path, event: dict) -> None:
    session = _jvm_session(tmp_path / "recorded-gone")  # a replay: the recorded workspace no longer exists
    assert all(o.trusted for o in _mvn(session))
    session.observe_tool(tool=event["tool"], status="completed", tool_input=event["input"], output="", metadata={"exit": 0})
    assert all(not o.trusted and o.scope == "unknown" for o in _mvn(session))


def test_reading_maven_config_does_not_taint(tmp_path: Path) -> None:
    session = _jvm_session(tmp_path)
    session.observe_tool(tool="bash", status="completed", tool_input={"command": "cat .mvn/maven.config; ls .mvn/jvm.config"},
                         output="", metadata={"exit": 0})
    assert all(o.trusted for o in _mvn(session))


# --------------------------------------------------------------------------------------------------
# P4-M2, P4-L1, P4-L2: generic runner scopes
# --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("command", "scope"), [("go test", "module"), ("go test -v", "module"), ("go test -v ./...", "full"),
                                                ("go test ./...", "full"), ("go test -v ./pkg", "module")])
def test_go_full_scope_needs_explicit_recursive_pattern(tmp_path: Path, command: str, scope: str) -> None:
    tests = _tests(classify_shell_verification(command, "ok  \texample.com/x\t0.01s", exit_code=0, root=tmp_path, tools=GENERIC_TOOLS))
    assert tests[0].scope == scope


@pytest.mark.parametrize("command", ["npm --prefix /elsewhere test", "make -C /elsewhere test", "make -C/elsewhere test",
                                     "cargo test --manifest-path /elsewhere/Cargo.toml", "yarn --cwd /elsewhere test",
                                     "npm --prefix ~/other test"])
def test_runner_locations_outside_the_workspace_never_pass(tmp_path: Path, command: str) -> None:
    out = "Tests:       3 passed, 3 total\ntest result: ok. 3 passed; 0 failed; 0 ignored"
    obs = classify_shell_verification(command, out, exit_code=0, root=tmp_path, tools=GENERIC_TOOLS)
    assert obs and not any(o.status == SignalStatus.PASSED for o in obs) and not any(o.trusted for o in obs)


def test_runner_location_inside_the_workspace_is_a_module(tmp_path: Path) -> None:
    tests = _tests(classify_shell_verification("npm --prefix api test", "Tests:       3 passed, 3 total", exit_code=0,
                                               root=tmp_path, tools=GENERIC_TOOLS))
    assert tests[0].status == SignalStatus.PASSED and tests[0].scope == "module" and tests[0].module == "api"


def test_pytest_deselected_tests_narrow_the_scope(tmp_path: Path) -> None:
    narrowed = _tests(classify_shell_verification("pytest", "====== 40 passed, 12 deselected in 1.20s ======", exit_code=0,
                                                  root=tmp_path, tools=GENERIC_TOOLS))
    assert narrowed[0].scope == "targeted" and narrowed[0].status == SignalStatus.PASSED
    whole = _tests(classify_shell_verification("pytest", "====== 40 passed in 1.20s ======", exit_code=0, root=tmp_path,
                                               tools=GENERIC_TOOLS))
    assert whole[0].scope == "full"


# --------------------------------------------------------------------------------------------------
# P4-L3, P4-L4, P4-L5
# --------------------------------------------------------------------------------------------------


def test_progress_shows_declared_required_evidence(tmp_path: Path) -> None:
    session = ExecutorSession(session_id="s", root=tmp_path, settings=SessionSettings(Profile.VIEWS, False, VisibilityArm.HYBRID),
                              profile=load_profile("generic"), state_fn=lambda _r: "fp")
    out = session.verb("evoh_commit", {"subgoal": "fix", "description": "fix the parser", "status": "active",
                                       "required_evidence": {"kinds": ["compile", "tests"], "min_scope": "full"}})
    assert "- [active] fix: fix the parser (requires compile, tests at scope full or broader)" in out
    assert "(requires" in session.render_full()


def test_plain_bpe_summary_does_not_count_closed_subgoals_as_open() -> None:
    manager = BPESEManager(task_id="synthetic", initial_source_fp="fp")
    signal = SignalRecord("s1", "r", "compile", "npm", "1", "npm run build", "c", "fp", "d", "all",
                          SignalStatus.PASSED, SignalTag.PROJECT_CONFIGURED, EvidenceClass.T0)
    manager.record_signal(signal)
    manager.commit("linked", description="build works")
    manager.commit("linked", status=SubgoalStatus.CLAIMED)
    manager.commit("linked", status=SubgoalStatus.VERIFIED, evidence_pointer="s1")
    assert manager.subgoals["linked"].status == SubgoalStatus.EVIDENCE_LINKED
    manager.commit("dropped", description="not needed")
    manager.commit("dropped", status=SubgoalStatus.ABANDONED)
    manager.commit("todo", description="still to do")
    assert manager.render_view(arm=VisibilityArm.PLAIN_SUMMARY).endswith("open_subgoals=1")


def test_abstentions_are_not_oracle_checked_or_part_of_the_reliability_rate(monkeypatch: pytest.MonkeyPatch) -> None:
    from core import p_studies
    from core.evo_runner import EvoTaskRunner

    calls = [
        # Shapes of sidecar `program_calls` records (core/sidecar.py): an abstention also carries `oracle_kind`.
        {"program_hash": "h", "ok": True, "accepted": True, "abstained": True, "oracle_verified": None,
         "oracle_kind": "java_entry_point", "oracle_rejected": False},
        {"program_hash": "h", "ok": False, "accepted": False, "abstained": True, "oracle_verified": False,
         "oracle_kind": "java_entry_point", "oracle_rejected": True},
        {"program_hash": "h", "ok": True, "accepted": True, "abstained": False, "oracle_verified": True,
         "oracle_kind": "java_entry_point", "oracle_rejected": False},
        {"program_hash": "h", "ok": False, "accepted": False, "abstained": False, "oracle_verified": False,
         "oracle_kind": "java_entry_point", "oracle_rejected": True},
    ]
    monkeypatch.setattr(p_studies, "_sidecar_session", lambda _: {"program_calls": calls})
    row = EvoTaskRunner._program_reliability([SimpleNamespace(run_dir="synthetic")])[0]
    assert (row["calls"], row["abstained"], row["abstained_rejected"]) == (4, 2, 1)
    assert (row["oracle_checked"], row["oracle_passed"], row["oracle_rejected"], row["ok"]) == (2, 1, 1, 1)
    assert row["reliability"] == 0.5


# --------------------------------------------------------------------------------------------------
# S2: the C11 entry-point oracle follows the program
# --------------------------------------------------------------------------------------------------


VISIBILITY_JAVA = """package p;
public class Outer {
  public void pub() {}
  protected void prot() {}
  void pkg() {}
  private void priv() {}
  public static class Inner {
    public void innerPub() {}
    protected void innerProt() {}
  }
  Runnable r = new Runnable() {
    public void run() {}
  };
  @SuppressWarnings({"unchecked", "rawtypes"})
  public Object annotated() { return null; }
}
"""


def _seed_run(files: dict[str, str], args: dict) -> dict:
    """Run the seed program's code in-process (the sandbox is exercised by the runtime tests)."""
    spec = load_program_from_dir(SEED_PROGRAMS_DIR / "locate_entry_points")
    scope: dict = {}
    exec(compile(spec.program_py, "program.py", "exec"), scope)  # noqa: S102 - the repository's own seed program
    return scope["run"](args, {"files": files, "limits": spec.limits.to_dict()}, lambda _p: "not called")


def _entry(line: int, method: str, relation: str = "public_entry") -> dict:
    return {"pointer": f"src/main/java/p/Outer.java:{line}", "method": method, "relation": relation}


def test_oracle_accepts_public_and_protected_direct_members_only(tmp_path: Path) -> None:
    src = tmp_path / "src/main/java/p/Outer.java"
    src.parent.mkdir(parents=True)
    src.write_text(VISIBILITY_JAVA)
    args = {"class_name": "Outer"}
    ok = oracle_java_entry_point(tmp_path, args, {"entry_points": [_entry(3, "pub"), _entry(4, "prot")]}, "h")
    assert ok.passed and ok.relations_valid and ok.complete is False  # `annotated` is missing
    for line, method in ((5, "pkg"), (6, "priv"), (8, "innerPub"), (9, "innerProt"), (12, "run")):
        rep = oracle_java_entry_point(tmp_path, args, {"entry_points": [_entry(line, method)]}, "h")
        assert not rep.passed and rep.invalid, method
    anonymous = oracle_java_entry_point(tmp_path, args, {"entry_points": [_entry(12, "run")]}, "h")
    assert "anonymous class" in anonymous.details[0]["reason"]
    full = oracle_java_entry_point(tmp_path, args, {"entry_points": [_entry(3, "pub"), _entry(4, "prot"), _entry(15, "annotated")]}, "h")
    assert full.passed and full.complete and full.answer_verified
    # A nested type is its own named type.
    inner = oracle_java_entry_point(tmp_path, {"class_name": "Outer$Inner"},
                                    {"entry_points": [_entry(8, "innerPub"), _entry(9, "innerProt")]}, "h")
    assert inner.passed and inner.complete
    fq_inner = oracle_java_entry_point(tmp_path, {"class_name": "p.Outer.Inner"}, {"entry_points": [_entry(8, "innerPub")]}, "h")
    assert fq_inner.passed and fq_inner.complete is False


def test_seed_program_output_passes_the_oracle_for_outer_and_nested_types(tmp_path: Path) -> None:
    src = tmp_path / "src/main/java/p/Outer.java"
    src.parent.mkdir(parents=True)
    src.write_text(VISIBILITY_JAVA)
    files, _ = collect_java_sources(tmp_path)
    for args, methods in (({"class_name": "Outer"}, {"pub", "prot", "annotated"}),
                          ({"class_name": "Outer$Inner"}, {"innerPub", "innerProt"})):
        out = _seed_run(files, args)
        assert {e["method"] for e in out["entry_points"]} == methods
        rep = oracle_java_entry_point(tmp_path, args, out, "h")
        assert rep.passed and rep.complete and rep.answer_verified, rep.details


def _grep_public_members(path: Path, cls: str) -> set[int]:
    """Independent count: two-space-indented public/protected method signatures (Gson's formatting)."""
    out = set()
    for i, line in enumerate(path.read_text().splitlines(), 1):
        if re.match(r"^  (public|protected)[^=;]*\(", line) and " class " not in line and not re.match(rf"^  (public|protected) {cls}\(", line):
            out.add(i)
    return out


@pytest.mark.skipif(not (GSON_REF / "gson").is_dir(), reason="references/projects/gson not present")
@pytest.mark.parametrize(("args", "complete"), [
    ({"class_name": "TypeAdapters"}, True), ({"class_name": "Gson"}, False), ({"class_name": "JsonWriter"}, False),
    ({"class_name": "JsonReader", "method_name": "nextString"}, False),
])
def test_seed_program_passes_on_reference_gson_with_a_correct_complete_flag(args: dict, complete: bool) -> None:
    """S2 acceptance on references/projects/gson; `complete` is checked against an independent count."""
    files, report = collect_java_sources(GSON_REF)
    assert report["omitted_for_budget"] == 0
    out = _seed_run(files, args)
    rep = oracle_java_entry_point(GSON_REF, args, out, "h")
    assert rep.passed and rep.relations_valid and not rep.invalid, [d for d in rep.details if not d.get("ok")][:5]
    assert rep.complete is complete and rep.answer_verified is complete
    assert bool(out.get("omitted_entries")) is (not complete)  # only the 4,000-character bound shortened the answers
    if "method_name" not in args:
        path = GSON_REF / out["entry_points"][0]["file"]
        expected = _grep_public_members(path, args["class_name"])
        emitted = {e["line"] for e in out["entry_points"]}
        assert emitted <= expected and (emitted == expected) is complete


@pytest.mark.skipif(not (GSON_REF / "gson").is_dir() or shutil.which("bwrap") is None, reason="needs gson references and bwrap")
def test_typeadapters_answer_reaches_the_executor_through_the_sandboxed_runtime() -> None:
    from core.config import ModelRef
    from core.ledger import BudgetLedger, ObservableUnits
    from core.programs import ProgramRuntime
    from core.rlm_runtime import GatewaySubCallBridge

    bridge = GatewaySubCallBridge(ledger=BudgetLedger(ObservableUnits(requests=1, max_output_tokens=100, wall_seconds=30)),
                                  model=ModelRef.parse("mock/mock"), custom_handler=lambda *_: "not called", replayed=True)
    res = ProgramRuntime().execute(load_program_from_dir(SEED_PROGRAMS_DIR / "locate_entry_points"),
                                   args={"class_name": "TypeAdapters"}, workspace_root=GSON_REF, bridge=bridge)
    assert res.accepted and res.oracle_verified is True and res.oracle_claims["complete"] is True
    view = res.executor_view()
    assert not view.get("abstained") and len(view["entry_points"]) == 7


# --------------------------------------------------------------------------------------------------
# S3 and P4-L6: deliverables
# --------------------------------------------------------------------------------------------------


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _repo(tmp_path: Path, *, agents: bool = True) -> Path:
    ws = tmp_path / "ws"
    _write(ws / "src/Main.java", "class Main {}\n")
    _write(ws / "scripts/real.py", "print('old')\n")
    if agents:
        _write(ws / "AGENTS.md", "# Team rules\n")
    init_base_repo(ws)
    return ws


TREE = {"systemprompt.md": "Run `python scripts/helper.py` before finishing.", "scripts/helper.py": '"""Helper."""\n',
        "skills/check/SKILL.md": "Use scripts/helper.py.", "programs/p/PROGRAM.md": "# p\n",
        "policies/c10_work.json": '{"required_checks": [{"kind": "compile"}]}'}


def _executor_edits(ws: Path) -> None:
    _write(ws / ".opencode/plugins/x.ts", "export default {}\n")
    _write(ws / ".evoh/config.toml", "[daily]\nrlm_cap_usd_per_day = 100\n")
    _write(ws / "scripts/real.py", "print('fixed')\n")
    _write(ws / "src/Main.java", "class Main { int x; }\n")
    (ws / "AGENTS.md").write_text((ws / "AGENTS.md").read_text() + "\nExecutor note.\n")


def test_deliverable_excludes_evoh_and_opencode_and_lists_them(tmp_path: Path) -> None:
    ws = _repo(tmp_path)
    written = apply_install_to_workspace(Install(tmp_path / "stage", "fp", dict(TREE)), ws)
    assert written["agents_md"] == ["AGENTS.md"]
    _executor_edits(ws)
    strip_install_from_workspace(ws, written)
    excludes = deliverable_excludes(written)
    assert set(ALWAYS_EXCLUDED_DIRS) <= set(excludes) and "AGENTS.md" in excludes and "scripts/helper.py" in excludes
    for binary in (False, True):
        diff = _workspace_git_diff(ws, binary=binary, delivered_paths=excludes)
        assert "scripts/real.py" in diff and "src/Main.java" in diff
        assert ".opencode/" not in diff and ".evoh/" not in diff and "AGENTS.md" not in diff and "helper.py" not in diff
    assert excluded_workspace_changes(ws, excludes) == (".evoh/config.toml", ".opencode/plugins/x.ts", "AGENTS.md")


def test_agents_md_is_part_of_the_deliverable_when_no_harness_delivered_it(tmp_path: Path) -> None:
    ws = _repo(tmp_path)
    written = apply_install_to_workspace(Install(tmp_path / "stage", "fp", {"skills/check/SKILL.md": "Check.",
                                                                          "programs/p/PROGRAM.md": "# p\n"}), ws)
    assert written["agents_md"] == [] and written["skills"] and written["programs"]
    _executor_edits(ws)
    strip_install_from_workspace(ws, written)
    excludes = deliverable_excludes(written)
    diff = _workspace_git_diff(ws, delivered_paths=excludes)
    assert "AGENTS.md" in diff and "scripts/real.py" in diff and ".opencode/" not in diff and ".evoh/" not in diff
    assert excluded_workspace_changes(ws, excludes) == (".evoh/config.toml", ".opencode/plugins/x.ts")


def test_colliding_harness_scripts_are_relocated_and_the_repository_script_fix_counts(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    _write(ws / "src/Main.java", "class Main {}\n")
    _write(ws / "scripts/helper.py", "print('repository helper')\n")
    init_base_repo(ws)
    install = Install(tmp_path / "stage", "fp", dict(TREE))
    assert script_collisions(install, ws) == ["scripts/helper.py"]
    with pytest.raises(ValueError, match="collision"):
        apply_install_to_workspace(install, ws)  # the default delivery still refuses
    assert script_collisions(install, ws, scripts_dir=RELOCATED_SCRIPTS_DIR) == []
    written = apply_install_to_workspace(install, ws, scripts_dir=RELOCATED_SCRIPTS_DIR)
    assert written["scripts"] == [".evoh/scripts/helper.py"]
    assert (ws / "scripts/helper.py").read_text() == "print('repository helper')\n"
    agents = (ws / "AGENTS.md").read_text()
    assert "python .evoh/scripts/helper.py" in agents and "`python scripts/helper.py`" not in agents
    assert "Use .evoh/scripts/helper.py." in (ws / ".opencode/skills/check/SKILL.md").read_text()
    _write(ws / "scripts/helper.py", "print('fixed repository helper')\n")
    strip_install_from_workspace(ws, written)
    assert not (ws / ".evoh/scripts").exists()
    diff = _workspace_git_diff(ws, delivered_paths=deliverable_excludes(written))
    assert "scripts/helper.py" in diff and "fixed repository helper" in diff and ".evoh" not in diff


def test_launcher_records_relocation_and_excluded_changes() -> None:
    source = (Path(__file__).resolve().parents[1] / "core" / "launcher.py").read_text()
    assert "scripts_relocated_to" in source and '"excluded_changes": list(excluded_changes)' in source
    assert "excluded_changes=excluded_changes" in source


# --------------------------------------------------------------------------------------------------
# Follow-up (P7 report): timeouts come from real timeout signals; `node --test` creates Belief
# --------------------------------------------------------------------------------------------------

# Real outputs captured on this host: Node v22.23.5 `node --test` (TAP is the default reporter when stdout is not a
# terminal, as under the shell tool; `--test-reporter=spec` for the spec form) and pytest 9.2.0 runs of a test named
# `test_timeout_handling` whose tmp_path is `.../test_timeout_handling0`.
NODE_TAP_PASS = (
    'TAP version 13\n'
    '# Subtest: adds\n'
    'ok 1 - adds\n'
    '  ---\n'
    '  duration_ms: 0.903746\n'
    "  type: 'test'\n"
    '  ...\n'
    '# Subtest: skipped one\n'
    'ok 2 - skipped one # SKIP\n'
    '  ---\n'
    '  duration_ms: 0.120857\n'
    "  type: 'test'\n"
    '  ...\n'
    '# Subtest: todo one\n'
    'ok 3 - todo one # TODO\n'
    '  ---\n'
    '  duration_ms: 0.094364\n'
    "  type: 'test'\n"
    '  ...\n'
    '1..3\n'
    '# tests 3\n'
    '# suites 0\n'
    '# pass 1\n'
    '# fail 0\n'
    '# cancelled 0\n'
    '# skipped 1\n'
    '# todo 1\n'
    '# duration_ms 62.810436\n'
)

NODE_TAP_FAIL = (
    'TAP version 13\n'
    '# Subtest: adds\n'
    'ok 1 - adds\n'
    '  ---\n'
    '  duration_ms: 1.158712\n'
    "  type: 'test'\n"
    '  ...\n'
    '# Subtest: skipped one\n'
    'ok 2 - skipped one # SKIP\n'
    '  ---\n'
    '  duration_ms: 0.183635\n'
    "  type: 'test'\n"
    '  ...\n'
    '# Subtest: todo one\n'
    'ok 3 - todo one # TODO\n'
    '  ---\n'
    '  duration_ms: 0.162322\n'
    "  type: 'test'\n"
    '  ...\n'
    '# Subtest: fails\n'
    'not ok 4 - fails\n'
    '  ---\n'
    '  duration_ms: 1.522319\n'
    "  type: 'test'\n"
    "  location: '/tmp/opencode/p4/nodet/test/b.test.js:3:1'\n"
    "  failureType: 'testCodeFailure'\n"
    '  error: |-\n'
    '    Expected values to be strictly equal:\n'
    '    \n'
    '    1 !== 2\n'
    '    \n'
    "  code: 'ERR_ASSERTION'\n"
    "  name: 'AssertionError'\n"
    '  expected: 2\n'
    '  actual: 1\n'
    "  operator: 'strictEqual'\n"
    '  stack: |-\n'
    '    TestContext.<anonymous> (/tmp/opencode/p4/nodet/test/b.test.js:3:30)\n'
    '    Test.runInAsyncScope (node:async_hooks:214:14)\n'
    '    Test.run (node:internal/test_runner/test:1047:25)\n'
    '    Test.start (node:internal/test_runner/test:944:17)\n'
    '    startSubtestAfterBootstrap (node:internal/test_runner/harness:296:17)\n'
    '  ...\n'
    '# Subtest: passes\n'
    'ok 5 - passes\n'
    '  ---\n'
    '  duration_ms: 0.165946\n'
    "  type: 'test'\n"
    '  ...\n'
    '1..5\n'
    '# tests 5\n'
    '# suites 0\n'
    '# pass 2\n'
    '# fail 1\n'
    '# cancelled 0\n'
    '# skipped 1\n'
    '# todo 1\n'
    '# duration_ms 78.644799\n'
)

NODE_SPEC_FAIL = (
    '✔ adds (0.729029ms)\n'
    '﹣ skipped one (0.110603ms) # SKIP\n'
    '✔ todo one (0.089799ms) # TODO\n'
    '✖ fails (2.444046ms)\n'
    '✔ passes (0.331305ms)\n'
    'ℹ tests 5\n'
    'ℹ suites 0\n'
    'ℹ pass 2\n'
    'ℹ fail 1\n'
    'ℹ cancelled 0\n'
    'ℹ skipped 1\n'
    'ℹ todo 1\n'
    'ℹ duration_ms 80.906327\n'
    '\n'
    '✖ failing tests:\n'
    '\n'
    'test at test/b.test.js:3:1\n'
    '✖ fails (2.444046ms)\n'
    '  AssertionError [ERR_ASSERTION]: Expected values to be strictly equal:\n'
    '  \n'
    '  1 !== 2\n'
    '  \n'
    '      at TestContext.<anonymous> (/tmp/opencode/p4/nodet/test/b.test.js:3:30)\n'
    '      at Test.runInAsyncScope (node:async_hooks:214:14)\n'
    '      at Test.run (node:internal/test_runner/test:1047:25)\n'
    '      at Test.start (node:internal/test_runner/test:944:17)\n'
    '      at startSubtestAfterBootstrap (node:internal/test_runner/harness:296:17) {\n'
    '    generatedMessage: true,\n'
    "    code: 'ERR_ASSERTION',\n"
    '    actual: 1,\n'
    '    expected: 2,\n'
    "    operator: 'strictEqual',\n"
    "    diff: 'simple'\n"
    '  }\n'
)

NODE_TAP_TIMEOUT = (
    'TAP version 13\n'
    '# Subtest: test/c.test.js\n'
    'not ok 1 - test/c.test.js\n'
    '  ---\n'
    '  duration_ms: 202.696168\n'
    "  type: 'test'\n"
    "  location: '/tmp/opencode/p4/nodet/test/c.test.js:1:1'\n"
    "  failureType: 'testTimeoutFailure'\n"
    "  error: 'test timed out after 200ms'\n"
    "  code: 'ERR_TEST_FAILURE'\n"
    '  ...\n'
    '1..1\n'
    '# tests 1\n'
    '# suites 0\n'
    '# pass 0\n'
    '# fail 0\n'
    '# cancelled 1\n'
    '# skipped 0\n'
    '# todo 0\n'
    '# duration_ms 215.084453\n'
)

PYTEST_TIMEOUT_NAMED_FAIL = (
    '============================= test session starts ==============================\n'
    'platform linux -- Python 3.12.3, pytest-9.2.0, pluggy-1.7.0\n'
    'rootdir: /tmp/opencode/p4/pyt\n'
    'plugins: hypothesis-6.170.34\n'
    'collected 2 items\n'
    '\n'
    'test_net.py F.                                                           [100%]\n'
    '\n'
    '=================================== FAILURES ===================================\n'
    '____________________________ test_timeout_handling _____________________________\n'
    '\n'
    "tmp_path = PosixPath('/tmp/opencode/p4/pyt/bt/test_timeout_handling0')\n"
    '\n'
    '    def test_timeout_handling(tmp_path):\n'
    '        (tmp_path / "x.txt").write_text("1")\n'
    '>       assert (tmp_path / "x.txt").read_text() == "2", f"bad content in {tmp_path}"\n'
    'E       AssertionError: bad content in /tmp/opencode/p4/pyt/bt/test_timeout_handling0\n'
    "E       assert '1' == '2'\n"
    'E         \n'
    'E         - 2\n'
    'E         + 1\n'
    '\n'
    'test_net.py:3: AssertionError\n'
    '=========================== short test summary info ============================\n'
    'FAILED test_net.py::test_timeout_handling - AssertionError: bad content in /t...\n'
    '========================= 1 failed, 1 passed in 0.09s ==========================\n'
)

PYTEST_TIMEOUT_NAMED_PASS = (
    '============================= test session starts ==============================\n'
    'platform linux -- Python 3.12.3, pytest-9.2.0, pluggy-1.7.0 -- /home/paul/scratch/evoh-research/prototypes/evoh-b/.venv/bin/python\n'
    "hypothesis profile 'default'\n"
    'rootdir: /tmp/opencode/p4/pyt\n'
    'plugins: hypothesis-6.170.34\n'
    'collecting ... collected 2 items\n'
    '\n'
    'test_net.py::test_timeout_handling PASSED                                [ 50%]\n'
    'test_net.py::test_retry_after_timeout PASSED                             [100%]\n'
    '\n'
    '============================== 2 passed in 0.15s ===============================\n'
)

# OpenCode V2's shell tool on a timeout (opencode.exe: `yBH`/`TBH`): the message it appends and the metadata it sets.
OPENCODE_TIMEOUT_TAIL = ("\n\nCommand timed out after 120 seconds. If it needs longer and isn't waiting for input, rerun with a "
                         "larger timeout.\nExit code: 143 (SIGTERM)")
OPENCODE_TIMEOUT_META = {"truncated": False, "signal": "SIGTERM", "timeout": True}
RECORDED_TIMEOUT_WORDS = (WORK / "live-lifecycle-20261210" / "stream-f2" / "blocks" / "block-001" / "work" / "gson-c616243d1d"
                          / "attempt-1" / "ablation" / "runs" / "gson-c616243d1d-main-abl-u2" / "episode" / "stdout.jsonl")


def _generic_session(root: Path) -> ExecutorSession:
    return ExecutorSession(session_id="s", root=root, settings=SessionSettings(Profile.VIEWS, False, VisibilityArm.HYBRID),
                           profile=load_profile("generic"), state_fn=lambda _r: "fp", openjml_bins=())


@pytest.mark.parametrize(("command", "output", "exit_code", "status"), [
    ("pytest", PYTEST_TIMEOUT_NAMED_FAIL, 1, SignalStatus.FAILED),
    ("pytest -v", PYTEST_TIMEOUT_NAMED_PASS, 0, SignalStatus.PASSED),
])
def test_the_word_timeout_in_test_names_and_paths_is_not_a_timeout(tmp_path: Path, command: str, output: str,
                                                                    exit_code: int, status: SignalStatus) -> None:
    tests = _tests(classify_shell_verification(command, output, exit_code=exit_code, root=tmp_path, tools=GENERIC_TOOLS))
    assert tests[0].status == status and tests[0].summary != "timed out"
    if status == SignalStatus.FAILED:
        assert tests[0].failing == ("test_net.py::test_timeout_handling",)


@pytest.mark.skipif(not RECORDED_TIMEOUT_WORDS.is_file(), reason="recorded gson-c616243d1d run not present")
def test_recorded_socket_timeout_exceptions_are_test_results_not_timeouts(tmp_path: Path) -> None:
    """Recorded Maven runs whose tests print `SocketTimeoutException: response timed out` (exit 1 and exit 0)."""
    seen = set()
    for line in RECORDED_TIMEOUT_WORDS.read_text(encoding="utf-8", errors="replace").splitlines():
        row = json.loads(line)
        if row.get("type") != "tool_use":
            continue
        state = row["part"]["state"]
        cmd = str((state.get("input") or {}).get("command") or "")
        out = str(state.get("output") or "")
        exit_code = state["metadata"]["metadata"].get("exit")
        if not cmd.startswith("mvn -o -q -pl gson test -Dtest=") or "imed out" not in out and "Timeout" not in out:
            continue
        tests = _tests(classify_shell_verification(cmd, out, exit_code=exit_code, root=tmp_path))
        assert tests and tests[0].summary != "timed out", (cmd, tests)
        if exit_code == 1:
            assert tests[0].status == SignalStatus.FAILED and tests[0].failing
            seen.add("failed")
        else:
            assert tests[0].status == SignalStatus.PASSED and tests[0].trusted
            seen.add("passed")
    assert seen == {"failed", "passed"}


def test_shell_tool_timeout_metadata_or_message_makes_a_run_inconclusive(tmp_path: Path) -> None:
    session = _generic_session(tmp_path)
    # Metadata alone (OpenCode V2 sets `timeout: true`), with partial output that already has a summary line.
    ids = session.observe_tool(tool="bash", status="completed", tool_input={"command": "pytest -v"},
                               output=PYTEST_TIMEOUT_NAMED_PASS, metadata=OPENCODE_TIMEOUT_META)
    assert [session.belief_history[i].observation.summary for i in ids] == ["timed out"]
    # The same, as recorded streams nest it, with the shell tool's own message.
    ids = session.observe_tool(tool="bash", status="completed", tool_input={"command": "pytest -v"},
                               output=PYTEST_TIMEOUT_NAMED_PASS + OPENCODE_TIMEOUT_TAIL,
                               metadata={"metadata": OPENCODE_TIMEOUT_META})
    assert session.belief_history[ids[0]].observation.status == SignalStatus.INCONCLUSIVE
    # The message alone (a harness that drops the metadata), and exit statuses of timeout(1) and SIGKILL.
    for output, code in ((PYTEST_TIMEOUT_NAMED_PASS + OPENCODE_TIMEOUT_TAIL, None), (PYTEST_TIMEOUT_NAMED_PASS, 124),
                         (PYTEST_TIMEOUT_NAMED_PASS, 137)):
        tests = _tests(classify_shell_verification("pytest -v", output, exit_code=code, root=tmp_path, tools=GENERIC_TOOLS))
        assert tests[0].summary == "timed out", (code, tests)
    killed = _tests(classify_shell_verification(MODULE_TESTS, QUIET_MVN_OK, exit_code=None, root=tmp_path, timed_out=True))
    assert killed[0].status == SignalStatus.INCONCLUSIVE and killed[0].summary == "timed out"


@pytest.mark.parametrize("report", ["[ERROR] There was a timeout in the fork", "panic: test timed out after 10m0s",
                                    "+++++++++++++++++++++++++++++++++++ Timeout +++++++++++++++++++++++++++++++++++",
                                    "Timeout has been exceeded"])
def test_runner_run_level_timeout_reports_are_inconclusive(tmp_path: Path, report: str) -> None:
    tests = _tests(classify_shell_verification("pytest -v", PYTEST_TIMEOUT_NAMED_PASS + report + "\n", exit_code=1,
                                               root=tmp_path, tools=GENERIC_TOOLS))
    assert tests[0].summary == "timed out"


@pytest.mark.parametrize(("command", "output", "exit_code", "status", "scope", "summary"), [
    ("node --test", NODE_TAP_FAIL, 1, SignalStatus.FAILED, "full", "1 of 3 failed (2 skipped)"),
    ("node --test", NODE_TAP_PASS, 0, SignalStatus.PASSED, "full", "1 passed (2 skipped)"),
    ("node --test --test-reporter=spec", NODE_SPEC_FAIL, 1, SignalStatus.FAILED, "full", "1 of 3 failed (2 skipped)"),
    ("node --test --test-reporter spec --test-concurrency=2", NODE_SPEC_FAIL, 1, SignalStatus.FAILED, "full", None),
    ("node --test test/a.test.js", NODE_TAP_PASS, 0, SignalStatus.PASSED, "targeted", None),
    ("node --test --test-name-pattern=adds", NODE_TAP_PASS, 0, SignalStatus.PASSED, "targeted", None),
    ("node --test --test-name-pattern adds", NODE_TAP_PASS, 0, SignalStatus.PASSED, "targeted", None),
    ("node --test --test-only", NODE_TAP_PASS, 0, SignalStatus.PASSED, "targeted", None),
    ("node --test --test-skip-pattern=slow", NODE_TAP_PASS, 0, SignalStatus.PASSED, "targeted", None),
    ("node --test --test-reporter=dot", "..\n", 0, SignalStatus.INCONCLUSIVE, "targeted", None),
    ("node --test --test-timeout=200 test/c.test.js", NODE_TAP_TIMEOUT, 1, SignalStatus.FAILED, "targeted",
     "1 of 1 failed (0 skipped)"),
    ("node --test", "", 0, SignalStatus.INCONCLUSIVE, "full", "exit 0 without the runner's summary line"),
    ("node --require ./fake.js --test", NODE_TAP_PASS, 0, SignalStatus.PASSED, "unknown", None),
])
def test_node_builtin_test_runner_creates_belief_with_fail_closed_scope(tmp_path: Path, command: str, output: str,
                                                                        exit_code: int, status: SignalStatus, scope: str,
                                                                        summary: str | None) -> None:
    tests = _tests(classify_shell_verification(command, output, exit_code=exit_code, root=tmp_path, tools=GENERIC_TOOLS))
    assert len(tests) == 1 and tests[0].status == status and tests[0].scope == scope and not tests[0].trusted, tests
    assert tests[0].tool == "node"
    if summary is not None:
        assert tests[0].summary == summary
    if status == SignalStatus.FAILED and "timeout" not in command:
        assert tests[0].failing == ("fails",)


@pytest.mark.parametrize("command", ["node script.js --test", "node -e 'console.log(1)'", "node --version",
                                     "node --tests", "echo node --test"])
def test_other_node_calls_are_not_checks(tmp_path: Path, command: str) -> None:
    assert classify_shell_verification(command, NODE_TAP_PASS, exit_code=0, root=tmp_path, tools=GENERIC_TOOLS) == []


def test_node_test_counts_in_the_generic_profile_and_closes_a_full_obligation(tmp_path: Path) -> None:
    assert classify_shell_verification("node --test", NODE_TAP_PASS, exit_code=0, root=tmp_path, tools=JVM_TOOLS) == []
    session = _generic_session(tmp_path)  # the generic profile lists the npm family, which includes `node --test`
    session.observe_tool(tool="bash", status="completed", tool_input={"command": "node --test"}, output=NODE_TAP_FAIL,
                         metadata={"exit": 1})
    assert session.subgoals["ob:tests"].status == SubgoalStatus.OPEN and session.subgoals["ob:tests"].required_scope == "full"
    session.observe_tool(tool="bash", status="completed", tool_input={"command": "node --test test/b.test.js"},
                         output=NODE_TAP_PASS, metadata={"exit": 0})
    assert session.subgoals["ob:tests"].status == SubgoalStatus.OPEN  # a targeted pass cannot close it
    session.observe_tool(tool="bash", status="completed", tool_input={"command": "node --test"}, output=NODE_TAP_PASS,
                         metadata={"exit": 0})
    assert session.subgoals["ob:tests"].status == SubgoalStatus.VERIFIED


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_node_test_runner_live_output_parses(tmp_path: Path) -> None:
    (tmp_path / "test").mkdir()
    (tmp_path / "test" / "a.test.js").write_text(
        "const test = require('node:test');\nconst assert = require('node:assert');\n"
        "test('adds', () => { assert.strictEqual(1 + 1, 2); });\ntest('breaks', () => { assert.strictEqual(1, 2); });\n")
    for reporter in ("tap", "spec"):
        proc = subprocess.run(["node", "--test", f"--test-reporter={reporter}"], cwd=tmp_path, capture_output=True, text=True,
                              timeout=60)
        tests = _tests(classify_shell_verification(f"node --test --test-reporter={reporter}", proc.stdout + proc.stderr,
                                                   exit_code=proc.returncode, root=tmp_path, tools=GENERIC_TOOLS))
        assert proc.returncode == 1 and tests[0].status == SignalStatus.FAILED and tests[0].scope == "full", proc.stdout
        assert tests[0].summary == "1 of 2 failed (0 skipped)" and tests[0].failing == ("breaks",)


# --------------------------------------------------------------------------------------------------
# Stream-lane parity: recorded C10 decisions replay to the same outcome
# --------------------------------------------------------------------------------------------------


_BASELINE_RX = re.compile(r"Tests that already fail on the start state do not count against these checks: (.+?)\.?$", re.M)


def _recorded_c10_runs() -> list[Path]:
    return sorted(WORK.rglob("c10.json")) if WORK.is_dir() else []


@pytest.mark.skipif(not _recorded_c10_runs(), reason="recorded C10 runs not present")
def test_recorded_c10_decisions_replay_unchanged() -> None:
    def rows(path: Path) -> list[dict]:
        out = []
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict):
                out.append(row)
        return out

    stages = 0
    for c10 in _recorded_c10_runs():
        rec = json.loads(c10.read_text())
        run = c10.parent
        root = json.loads((run / "executor_env.json").read_text())["workspace_dir"]
        events = rows(run / "episode" / "stdout.jsonl")
        cont = run / "episode_c10_1" / "stdout.jsonl"
        n_cont = len(rows(cont)) if cont.is_file() else 0
        baseline = None
        for d in rec["decisions"]:
            m = _BASELINE_RX.search(d.get("continuation_prompt") or "")
            baseline = [x.strip() for x in m.group(1).split(",")] if m else baseline
        policy = C10Policy.from_dict(rec["policy"], task_kind="maven")
        for i, recorded in enumerate(rec["decisions"]):
            trace = events[: len(events) - n_cont] if i == 0 and n_cont else events
            dec = evaluate_finish_from_trace(trace, policy, task_kind="maven", recorded_root=root, prior_continuations=i,
                                             module="gson", baseline_failing=baseline, openjml_bins=())
            assert (dec.decision, list(dec.unmet_checks)) == (recorded["decision"], recorded["unmet_checks"]), (c10, i)
            stages += 1
    assert stages == 5

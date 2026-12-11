"""Stage 1 tests: freshness signals (P14), differential analyzers, flake separation, and calibration."""
from __future__ import annotations

from pathlib import Path
import sys

from core.calibration import CalibrationRun, classify_task_band, select_controlled_executor
from core.records import EvidenceClass, SignalRecord, SignalStatus, SignalTag
from core.signals import (
    DifferentialBaselineCache,
    FixedAssessmentProtocol,
    NormalizedFinding,
    SignalRegistry,
    classify_test_failures,
    detect_forbidden_edits,
    diff_findings,
    make_shell_check_runner,
    workspace_source_fingerprint,
)
from core.verifiers import verify_p14_freshness


def test_signal_freshness_edit_then_query_p14(tmp_path: Path) -> None:
    ws = tmp_path / "repo"
    ws.mkdir()
    src = ws / "Main.java"
    src.write_text("class Main { int x = 1; }\n", encoding="utf-8")

    fp1 = workspace_source_fingerprint(ws)
    reg = SignalRegistry()
    sig = SignalRecord(
        signal_id="sig-compile-1",
        run_id="r1",
        signal_kind="compile",
        producer="javac",
        producer_version="21",
        command="mvn test-compile",
        config_hash="cfg1",
        source_fingerprint=fp1,
        dependency_fingerprint="dep1",
        coverage="module",
        status=SignalStatus.PASSED,
        tag=SignalTag.PROJECT_CONFIGURED,
        evidence_class=EvidenceClass.T0,
    )
    reg.put(sig)

    fresh = reg.latest_for_workspace("compile", current_source_fp=fp1)
    assert fresh is not None and fresh.status == SignalStatus.PASSED
    assert verify_p14_freshness([fresh], current_source_fp=fp1).passed

    src.write_text("class Main { int x = 2; }\n", encoding="utf-8")
    fp2 = workspace_source_fingerprint(ws)
    assert fp2 != fp1

    staled = reg.latest_for_workspace("compile", current_source_fp=fp2)
    assert staled is not None and staled.status == SignalStatus.STALE
    assert verify_p14_freshness([staled], current_source_fp=fp2).passed
    assert verify_p14_freshness([sig], current_source_fp=fp2).passed is False


def test_differential_finding_matching_ignores_line_shift_and_caches(tmp_path: Path) -> None:
    base = [
        NormalizedFinding("spotbugs", "NP_NULL", "JsonReader#next", "JsonReader.java", "x.foo()", line=100),
        NormalizedFinding("spotbugs", "DEAD_STORE", "JsonReader#skip", "JsonReader.java", "int y = 0;", line=200),
    ]
    cand = [
        NormalizedFinding("spotbugs", "NP_NULL", "JsonReader#next", "JsonReader.java", "x.foo()", line=112),
        NormalizedFinding("spotbugs", "DM_DEFAULT_ENCODING", "JsonReader#read", "JsonReader.java", "new String(b)", line=50),
    ]
    diff = diff_findings(base, cand)
    assert [f.rule for f in diff.moved_findings] == ["NP_NULL"]
    assert [f.rule for f in diff.resolved_findings] == ["DEAD_STORE"]
    assert [f.rule for f in diff.new_findings] == ["DM_DEFAULT_ENCODING"]

    cache = DifferentialBaselineCache(tmp_path / "baselines")
    cache.put("commit-base", "spotbugs", "4.8.6", base)
    assert cache.get("commit-base", "spotbugs", "4.8.6") == base


def test_flake_separation_timeout_inconclusive_and_fixed_assessment(tmp_path: Path) -> None:
    cls = classify_test_failures(
        ["TestA#regressed", "TestB#flaky"],
        {"TestA#regressed": [True, True, True], "TestB#flaky": [True, False, True]},
    )
    assert cls.regressions == ("TestA#regressed",)
    assert cls.pre_existing_or_flaky == ("TestB#flaky",)

    flags = detect_forbidden_edits(
        {"pom.xml": "a", "src/main/A.java": "b", "src/test/ATest.java": "c"},
        {"pom.xml": "a2", "src/main/A.java": "b2", "src/test/ATest.java": "c2"},
        allowed_paths=["src/main/A.java"],
    )
    assert any("pom.xml" in f for f in flags)
    assert any("ATest.java" in f for f in flags)

    ws = tmp_path / "proj"
    ws.mkdir()
    (ws / "App.java").write_text("class App {}\n", encoding="utf-8")

    ok_runner = make_shell_check_runner(
        signal_kind="compile",
        command=[sys.executable, "-c", "print('ok')"],
        producer="mock-mvn",
        producer_version="1.0",
        log_dir=tmp_path / "logs",
        readonly=[Path(sys.executable).parent],  # the check runs in the kernel sandbox
    )
    timeout_runner = make_shell_check_runner(
        signal_kind="slow_analyzer",
        command=[sys.executable, "-c", "import time; time.sleep(2)"],
        producer="mock-spotbugs",
        producer_version="1.0",
        tag=SignalTag.HARNESS_ADDED,
        timeout_s=0.1,
        readonly=[Path(sys.executable).parent],
    )
    proto = FixedAssessmentProtocol(
        mandatory_runners={"compile": ok_runner},
        advisory_runners={"slow_analyzer": timeout_runner},
    )
    outcome = proto.assess(ws, run_id="run-1")
    assert outcome.mandatory_passed is True
    by_kind = {s.signal_kind: s.status for s in outcome.signals}
    assert by_kind["compile"] == SignalStatus.PASSED
    assert by_kind["slow_analyzer"] == SignalStatus.INCONCLUSIVE


def test_stage1_difficulty_banding_and_controlled_executor_selection() -> None:
    assert classify_task_band([CalibrationRun("t1", "m", True, 20.0, 5), CalibrationRun("t1", "m", True, 30.0, 8)]) == "trivial"
    assert classify_task_band([CalibrationRun("t2", "m", True, 120.0, 25), CalibrationRun("t2", "m", True, 110.0, 22)]) == "band"
    assert classify_task_band([CalibrationRun("t3", "m", True, 20.0, 5), CalibrationRun("t3", "m", False, 40.0, 10)]) == "band"
    assert classify_task_band([CalibrationRun("t4", "m", False, 50.0, 12), CalibrationRun("t4", "m", False, 60.0, 15)]) == "hard"

    runs = [
        CalibrationRun("t1", "gpt-6-luna#medium", True, 40.0, 10),
        CalibrationRun("t1", "gpt-6-luna#medium", False, 45.0, 12),
        CalibrationRun("t2", "gpt-6-luna#medium", False, 40.0, 12),
        CalibrationRun("t2", "gpt-6-luna#medium", False, 40.0, 12),
        CalibrationRun("t1", "gpt-6-luna#xhigh", True, 30.0, 8),
        CalibrationRun("t1", "gpt-6-luna#xhigh", True, 35.0, 9),
        CalibrationRun("t2", "gpt-6-luna#xhigh", True, 180.0, 30),
        CalibrationRun("t2", "gpt-6-luna#xhigh", False, 180.0, 30),
    ]
    decision = select_controlled_executor(runs, max_mean_wall_s=300.0)
    assert decision.chosen_variant == "gpt-6-luna#medium"
    assert decision.task_bands == {"t1": "band", "t2": "hard"}

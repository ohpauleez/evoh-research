"""Zero-spend tests for recorded-run loading, symptom probes and probe evidence in selection."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from core import h2_selection as S
from core import prompts_v2 as P
from core.improver_adapter import ScriptedProposer
from core.ledger import BudgetLedger, ObservableUnits
from core.records import EvidenceClass, SignalRecord, SignalStatus, SignalTag
from core.recorded_runs import load_recorded_run, signal_from_dict
from core.substrate_v2 import RunView
from core.symptom_probe import (
    CompileDiag,
    ProbeRun,
    ProbeSet,
    Reading,
    check_reproduction,
    parse_compile_diags,
    parse_symptom,
    render_probe_evidence,
)

COMPILE_BRIEF = """# Task

## Observed Failing Behavior
```
COMPILATION ERROR :
<hidden test>:[65,27] cannot find symbol
symbol:   method newJsonStringBuilder()
location: class com.google.gson.JsonElement
1 error
```

## Environment
"""

TEST_BRIEF = """## Observed Failing Behavior
```
HiddenTest.hiddenTest1 <<< FAILURE!
value of                                      : parseString(...)
expected not to be                            : 9007199254740992
but was; string representation of actual value: 9007199254740993
HiddenTest.hiddenTest5[escaped low surrogate] <<< FAILURE!
java.lang.AssertionError: expected com.google.gson.stream.MalformedJsonException to be thrown, but nothing was thrown
```
"""

MAVEN_OUT = """[ERROR] COMPILATION ERROR :
[ERROR] /tmp/x/ws/gson/src/test/java/com/google/gson/EvohProbe1Test.java:[60,27] cannot find symbol
[ERROR]   symbol:   method newJsonStringBuilder()
[ERROR]   location: class com.google.gson.JsonElement
[INFO] 1 error
"""


def test_parse_symptom_compile_and_test_blocks() -> None:
    c = parse_symptom(COMPILE_BRIEF)
    assert c.kind == "compile"
    assert c.diags == (CompileDiag("cannot find symbol", "method newJsonStringBuilder()", "class com.google.gson.JsonElement", 65, 27),)
    t = parse_symptom(TEST_BRIEF)
    assert t.kind == "test" and len(t.blocks) == 2  # parameterized names with spaces are separate blocks
    assert "9007199254740993" in t.blocks[0] and "MalformedJsonException" in t.blocks[1]
    assert parse_compile_diags(MAVEN_OUT)[0] == CompileDiag(
        "cannot find symbol", "method newJsonStringBuilder()", "class com.google.gson.JsonElement", 60, 27
    )


def test_reproduction_check_requires_same_diagnostic_and_marks_exactness() -> None:
    sym = parse_symptom(COMPILE_BRIEF)
    same = CompileDiag("cannot find symbol", "method newJsonStringBuilder()", "class com.google.gson.JsonElement", 65, 27)
    moved = CompileDiag("cannot find symbol", "method newJsonStringBuilder()", "class com.google.gson.JsonElement", 10, 43)
    other_loc = CompileDiag("cannot find symbol", "method newJsonStringBuilder()", "variable e of type com.google.gson.JsonElement", 65, 27)
    assert check_reproduction(sym, ProbeRun("compile_error", "", diags=(same,)))[:2] == (True, True)
    assert check_reproduction(sym, ProbeRun("compile_error", "", diags=(moved,)))[:2] == (True, False)
    assert check_reproduction(sym, ProbeRun("compile_error", "", diags=(other_loc,)))[0] is False
    assert check_reproduction(sym, ProbeRun("passed", "1 test(s) passed"))[0] is False

    tsym = parse_symptom(TEST_BRIEF)
    good = ProbeRun("failed", "AssertionError: value of: parseString(...)\nexpected not to be: 9007199254740992\nbut was; string representation of actual value: 9007199254740993")
    wrong_type = ProbeRun("failed", "AssertionError: value of: parseString(...)\nexpected not to be: 9.007199254740992E15\nbut was: 9007199254740993")
    assert check_reproduction(tsym, good)[:2] == (True, True)
    assert check_reproduction(tsym, wrong_type)[0] is False


def test_scoring_prefers_exact_readings_and_evidence_renders() -> None:
    ps = ProbeSet(
        task_id="t",
        readings=[
            Reading("r1", "a.EvohProbe1Test", "p/A.java", "", "static call", valid=True, exact=True),
            Reading("r2", "a.EvohProbe2Test", "p/B.java", "", "instance call", valid=True, exact=False),
            Reading("r3", "a.EvohProbe3Test", "p/C.java", "", "wrong", valid=False),
        ],
    )
    assert [r.reading_id for r in ps.scoring_readings()] == ["r1"]
    assert [r.reading_id for r in ProbeSet(task_id="t", readings=ps.readings[1:]).scoring_readings()] == ["r2"]
    assert ProbeSet.from_dict(json.loads(json.dumps(ps.to_dict()))).readings[0].exact is True
    md = render_probe_evidence(ps, {"passed": 0, "n": 1, "readings": {"r1": {"status": "compile_error", "detail": "[60,27] non-static method"}}})
    assert "static call: **compile_error**" in md and "passes 0 of 1" in md
    assert "hidden" not in md.lower()


def test_recorded_run_and_signal_round_trip(tmp_path: Path) -> None:
    sig = SignalRecord(
        "sig:r1:regression_tests:ab", "r1", "regression_tests", "mvn", "v2", "mvn test", "c", "fp", "dep", "all",
        SignalStatus.PASSED, SignalTag.PROJECT_CONFIGURED, EvidenceClass.T0, findings=({"k": 1},), summary="ok",
    )
    assert signal_from_dict(sig.to_dict()) == sig
    run_dir = tmp_path / "t-opus-c1"
    (run_dir / "episode").mkdir(parents=True)
    (run_dir / "assessment.json").write_text(json.dumps({
        "mandatory_passed": True, "regressions": [], "candidate_tests_status": "passed",
        "changed_files": ["A.java"], "forbidden_edit_flags": [], "signals": [sig.to_dict()],
    }))
    (run_dir / "deliverable.diff").write_text("diff --git a/A.java b/A.java\n+x\n")
    (run_dir / "t0_checks.md").write_text("all good")
    (run_dir / "executor_env.json").write_text(json.dumps({"workspace_dir": str(tmp_path / "ws")}))
    rec = load_recorded_run(run_dir, label="c1")
    v = rec.view
    assert (v.label, v.run_id, v.delivered, v.t0_mandatory_passed, v.t0_checks_md) == ("c1", "t-opus-c1", True, True, "all good")
    assert v.signal_ids == (sig.signal_id,) and rec.workspace_dir == tmp_path / "ws" and rec.trace is None


def _rv(tmp_path: Path, label: str) -> RunView:
    d = tmp_path / label
    d.mkdir()
    return RunView(label=label, run_id=f"t-{label}", run_dir=d, ok=True, delivered=True, harness_fingerprint="h",
                   deliverable_text=f"diff for {label}", t0_mandatory_passed=True, t0_checks_md=f"checks {label}")


def test_selection_places_probe_evidence_beside_checks_and_is_unchanged_without_it(tmp_path: Path) -> None:
    seen: dict[str, Any] = {}

    def handler(mission: str, ctx: Path | None, label: str, role: str, harvest: str | None) -> tuple[str, None]:
        seen.setdefault("missions", []).append(mission)
        seen.setdefault("files", []).append(sorted(p.relative_to(ctx).as_posix() for p in ctx.rglob("*") if p.is_file() and "source" not in p.parts))
        return "```choice\nA\n```\n<why>x</why>", None

    led = BudgetLedger(ObservableUnits(requests=100, max_output_tokens=100_000, wall_seconds=10_000.0))
    pool = {"base1": _rv(tmp_path, "base1"), "c1": _rv(tmp_path, "c1")}
    kw = dict(task_id="t", mode=P.MODE_ADAPTED, tag="r1", k=2, candidates=pool, task_prompt="brief", source_dir=None,
              pool_kind="mixed", t0_evidence=True)
    S.run_selection(**kw, proposer=ScriptedProposer(handler=handler, ledger=led, audit_dir=tmp_path / "a1"), work_dir=tmp_path / "plain")
    S.run_selection(
        **kw, proposer=ScriptedProposer(handler=handler, ledger=led, audit_dir=tmp_path / "a2"), work_dir=tmp_path / "probe",
        extra_evidence={"base1": {"probe.md": "probe for base1"}, "c1": {"probe.md": "probe for c1"}},
    )
    plain_m, probe_m = seen["missions"]
    plain_f, probe_f = seen["files"]
    assert "probe.md" not in plain_m and not any(f.endswith("probe.md") for f in plain_f)
    assert "checks.md, probe.md" in probe_m
    assert sum(1 for f in probe_f if f.endswith("/probe.md")) == 2


def test_b1_recovered_turn_errors_do_not_degrade_the_report_and_diffs_reach_the_root(tmp_path: Path) -> None:
    from core.b1_analyzer import AdaptiveRLMAnalyzer, EvidenceBundle
    from core.config import ModelRef
    from core.rlm_runtime import GatewaySubCallBridge

    led = BudgetLedger(ObservableUnits(requests=50, max_output_tokens=100_000, wall_seconds=600.0))
    root = ModelRef.parse("github-copilot/gpt-6.1-sol#high")
    rv = _rv(tmp_path, "base1")
    bundle = EvidenceBundle(task_id="t1", runs=(rv,), traces={}, signals=(), interventions=(), stage_tag="pre_r1")
    assert bundle.to_repl_context()["runs"][0]["deliverable_diff"] == "diff for base1"
    turns = [
        "```repl\nx = globals()\n```",  # the sandbox has no globals(): this turn fails
        "```repl\nimport json\nd = context['runs'][0]['deliverable_diff']\n"
        "answer['content'] = json.dumps({'run_summaries': {}, 'edit_results': [], 'sub_errors': [],"
        " 'inspected_runs': ['base1'], 'omitted_slices': []})\nanswer['ready'] = True\n```",
    ]
    seen: list[str] = []

    def root_handler(prompt: str, role: str, model: ModelRef) -> str:
        seen.append(prompt)
        return turns[min(len(seen) - 1, 1)]

    rep = AdaptiveRLMAnalyzer(
        runtime_backend="harness-cg",
        sub_bridge=GatewaySubCallBridge(ledger=led, model=root, custom_handler=lambda *a: "{}", replayed=True),
        root_model=root,
        root_bridge=GatewaySubCallBridge(ledger=led, model=root, role="rlm_root", custom_handler=root_handler, replayed=True),
        log_dir=tmp_path / "turns",
    ).analyze(bundle)
    assert rep.status == "complete" and rep.call_counts["turn_errors"] == 1
    assert "Turn 1 ERROR" in seen[1] and "NoneType" in seen[1]  # the root was shown the failure
    assert "globals()" in seen[0]  # ...and the contract warned it up front

"""B1 root output limit and truncation handling, and the Step 7 L3 harness (2026-12-11). No provider calls.

Live evoh-b root replies were cut off at 4096 output tokens in 24 of 29 analyses (only 5 set an answer). The
operator decision: the root gets 16384 tokens; a cut-off reply is never run and the root is told; the last turn
asks for a short block that only assembles the answer; the root's raw answer is logged before validation.
"""
from __future__ import annotations

import json
from pathlib import Path
import shutil
from typing import Any

import pytest

from core import b1_l3
from core.b1_analyzer import AdaptiveRLMAnalyzer, EvidenceBundle, reply_cut_off
from core.config import resolve_config
from core.ledger import BudgetLedger, ObservableUnits, ReservationState
from core.pilot import B1_ROOT_MAX_OUTPUT_TOKENS, SpendCapReached, SpendGuard, make_adaptive_analyzer
from core.records import InterventionRecord
from core.rlm_runtime import GatewaySubCallBridge
from core.substrate_v2 import RunView

_ANSWER = (
    "```repl\nimport json\nanswer['content'] = json.dumps({'run_summaries': {}, 'edit_results': [{'edit_id': "
    "'int:t:r1:INV:01', 'error': '', 'raw': json.dumps({'mechanism_hypothesis': 'claimed', 'label': "
    "'intervention-supported', 'direction': 'positive', 'confidence': 0.9, 'supporting_pointers': [], "
    "'contradicting_pointers': []})}], 'sub_errors': [], 'inspected_runs': ['base1', 'c1'], 'omitted_slices': []})\n"
    "answer['ready'] = True\n```"
)


def _analyzer(tmp_path: Path, replies: list[str], prompts: list[str], *, turns: int = 4) -> tuple[AdaptiveRLMAnalyzer, EvidenceBundle]:
    ledger = BudgetLedger(ObservableUnits(requests=50, max_output_tokens=500_000, wall_seconds=1200.0))
    cfg = resolve_config()

    def root(prompt: str, role: str, model: Any) -> str:
        prompts.append(prompt)
        return replies[min(len(prompts), len(replies)) - 1]

    sub = GatewaySubCallBridge(ledger=ledger, model=cfg.role("rlm_sub"), role="rlm_sub", task_id="t", max_sub_calls=8,
                               custom_handler=lambda p, r, m: json.dumps({"observation": "o", "pointers": []}))
    rootb = GatewaySubCallBridge(ledger=ledger, model=cfg.role("rlm_root"), role="rlm_root", task_id="t",
                                 max_sub_calls=turns, custom_handler=root)
    d = "diff --git a/Foo.java b/Foo.java\n--- a/Foo.java\n+++ b/Foo.java\n@@ -1,2 +1,3 @@\n+public void m() {}\n"
    runs = (RunView("base1", "r-b1", tmp_path, True, True, "fp0", deliverable_text=d, t0_mandatory_passed=True),
            RunView("c1", "r-c1", tmp_path, True, True, "fp1", deliverable_text=d, t0_mandatory_passed=True))
    itv = InterventionRecord("int:t:r1:INV:01", "t", 1, "INV", "guardrails.md", "+rule", "procedure", ())
    bundle = EvidenceBundle(task_id="t", runs=runs, interventions=(itv,), stage_tag="post_probe_r1")
    an = AdaptiveRLMAnalyzer(runtime_backend="harness-cg", sub_bridge=sub, root_model=cfg.role("rlm_root"),
                             root_bridge=rootb, use_bwrap=shutil.which("bwrap") is not None, max_root_turns=turns,
                             log_dir=tmp_path / "turns")
    return an, bundle


def test_reply_cut_off_detection() -> None:
    assert not reply_cut_off("x = 1\n", True)
    assert not reply_cut_off("x = 1\nprint(x)\n", False)  # closing fence left out, program complete: runs
    assert not reply_cut_off("y = await llm_query('q')\n", False)  # top-level await parses
    assert reply_cut_off("summaries = {r['label']: (\n", False)
    assert not reply_cut_off("", False)


def test_cut_off_reply_is_not_run_and_the_root_is_told(tmp_path: Path) -> None:
    prompts: list[str] = []
    an, bundle = _analyzer(tmp_path, ["```repl\nimport json\nx = {'a': (\n", _ANSWER], prompts)
    rep = an.analyze(bundle)
    assert rep.status == "complete" and len(prompts) == 2
    assert "NOT RUN" in prompts[1] and "output limit" in prompts[1]
    t1 = json.loads(next((tmp_path / "turns").glob("*.turn1.json")).read_text())
    assert t1["cut_off"] is True and t1["exec_ok"] is None
    assert "root_replies_cut_off=1" in rep.omitted_regions
    # The raw answer is logged before validation; the unsupported claim is downgraded in the report.
    fa = json.loads(next((tmp_path / "turns").glob("*.final_answer.json")).read_text())
    assert "intervention-supported" in fa["text"] and fa["parsed"]["edit_results"]
    assert all(r.label != "intervention-supported" for r in rep.edit_rows)


def test_last_turn_asks_for_a_short_assembly_block(tmp_path: Path) -> None:
    prompts: list[str] = []
    an, bundle = _analyzer(tmp_path, ["```repl\nx = 1\n```"], prompts, turns=3)
    rep = an.analyze(bundle)
    assert len(prompts) == 3 and rep.status == "incomplete"
    assert "THIS IS THE LAST TURN" in prompts[2]
    assert not any("THIS IS THE LAST TURN" in p for p in prompts[:2])
    assert all("output limit" in p for p in prompts)


def test_live_root_gets_the_larger_output_limit() -> None:
    cfg = resolve_config()
    ledger = BudgetLedger(ObservableUnits(requests=10, max_output_tokens=100_000, wall_seconds=60.0))
    an = make_adaptive_analyzer(ledger=ledger, roles=cfg.roles, task_id="t", client=object(), replayed=False, log_dir=None)
    assert an.root_bridge is not None and an.root_bridge.max_output_tokens_per_call == B1_ROOT_MAX_OUTPUT_TOKENS == 16_384
    assert an.sub_bridge.max_output_tokens_per_call == 4096


# ── the Step 7 harness ──────────────────────────────────────────────────────────────────────────

_RUBRIC = {"t-a/opus/post_probe_r1": {"difference": "static vs instance", "groups": [["static"], ["instance", "non-static"]]}}
SPEC = Path(__file__).resolve().parents[3] / "work" / "evoh-b" / "b1-l3-20261211" / "spec.json"


def test_rubric_matching_and_scoring() -> None:
    key = "t-a/opus/post_probe_r1"
    assert b1_l3.match_rubric(_RUBRIC, key, "base2 made it an instance method; the tests call it as static")["named"]
    assert not b1_l3.match_rubric(_RUBRIC, key, "all candidates are static")["named"]
    assert b1_l3.match_rubric(_RUBRIC, "t-b/x/y", "anything") == {"named": None, "matched": []}
    report = {"status": "complete", "edit_rows": [{"label": "confounded", "intervention_evidence": None,
                                                     "mechanism_hypothesis": "static vs instance"}],
              "pointer_validation": {"unresolved": []}, "run_observations": {}, "cross_run_relations": []}
    final = {"text": "no mention", "parsed": {"edit_results": [{"raw": json.dumps({"label": "intervention-supported"})}]}}
    s = b1_l3.score_analysis(key, report, final, [{"cut_off": True}, {}], rubric=_RUBRIC)
    assert s["named_by_root"] is False and s["present_in_report"] is True
    assert s["effect_claims_attempted"] == 1 and s["intervention_supported_rows"] == 0 and s["cut_off_turns"] == 1


def test_summary_gates() -> None:
    def res(i: int, status: str, cost: float) -> dict[str, Any]:
        return {"key": f"k{i}", "status": status, "charged_usd": cost, "label_violations": 0,
                "intervention_supported_rows": 0, "rows_with_intervention_evidence": 0}

    gates = {"analyses": 9, "complete_gate": 0.9, "cost_gate_usd": 0.25}
    eight = [res(i, "complete", 0.2) for i in range(8)] + [res(8, "incomplete", 0.2)]
    s = b1_l3.summarize(eight, spent_usd=1.8, cap_usd=6.0, **gates)
    assert s["complete"] == 8 and not s["gate_complete"] and s["gate_cost"]  # 8 of 9 is 88.9% < 90%
    nine = [res(i, "complete", 0.2) for i in range(8)] + [res(8, "complete", 0.3)]
    s = b1_l3.summarize(nine, spent_usd=1.9, cap_usd=6.0, **gates)
    assert s["gate_complete"] and not s["gate_cost"] and s["within_cost_gate"] == 8


def test_one_guard_covers_every_analysis_ledger(tmp_path: Path) -> None:
    ls = b1_l3._LedgerSet()
    guard = SpendGuard(ls, cap_usd=1.0, margin_usd=0.2)  # type: ignore[arg-type]
    guard("analysis", "a")
    for k in ("a", "b"):
        led = BudgetLedger(ObservableUnits(requests=5, max_output_tokens=10_000, wall_seconds=60.0))
        res = led.reserve(ObservableUnits(requests=1, max_output_tokens=100, wall_seconds=1.0), role="rlm_root",
                          purpose="root", task_id=k)
        led.dispatch(res.reservation_id)
        led.finish(res.reservation_id, outcome=ReservationState.SETTLED, copilot_cost_usd=0.45)
        ls.add(k, led)
    with pytest.raises(SpendCapReached):
        guard("analysis", "c")


_L3_SPEC = b1_l3.B1L3Spec.load(SPEC)
_STUDY = _L3_SPEC.study_root


@pytest.mark.skipif(not (_STUDY / "calibration").is_dir(), reason="author-study archive not extracted")
def test_rubric_covers_the_nine_recorded_analyses_and_finished_ones_are_not_rerun(tmp_path: Path) -> None:
    report = json.loads((_STUDY / "study_report.json").read_text())
    keys = [f"{j['task_id']}/{j['arm']}/{j['tag']}" for j in b1_l3._jobs(_STUDY, list(report["tasks"]))]
    assert sorted(keys) == sorted(_L3_SPEC.rubric) and len(keys) == 9
    for k in keys:
        t, arm, tag = k.split("/")
        d = tmp_path / t / f"{arm}-{tag}"
        d.mkdir(parents=True)
        (d / "result.json").write_text(json.dumps({"key": k, "status": "complete", "charged_usd": 0.1}))
    out = b1_l3.run_b1_l3(tmp_path, spec=_L3_SPEC, workers=1, mode="test")  # no gateway is started: every result is reused
    assert out["summary"]["complete"] == 9 and (tmp_path / "b1_l3.md").is_file()
    assert out["spec"] == str(SPEC.resolve()) and out["rubric"] == dict(_L3_SPEC.rubric)


def test_a_study_analysis_without_a_rubric_entry_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    study = tmp_path / "study"
    study.mkdir()
    (study / "study_report.json").write_text(json.dumps({"tasks": {}}))
    spec_file = tmp_path / "spec.json"
    spec_file.write_text(json.dumps({"schema": b1_l3.SPEC_SCHEMA, "study_root": "study", "tasks_root": "tasks",
                                     "gates": {"complete_rate": 0.9, "cost_per_analysis_usd": 0.25}, "rubric": _RUBRIC}))
    spec = b1_l3.B1L3Spec.load(spec_file)
    assert spec.study_root == study.resolve() and spec.tasks_root == (tmp_path / "tasks").resolve()
    monkeypatch.setattr(b1_l3, "_jobs", lambda root, tasks: [{"task_id": "t-z", "arm": "opus", "tag": "pre_r1", "runs": []}])
    with pytest.raises(b1_l3.SpecError, match="no rubric entry"):
        b1_l3.run_b1_l3(tmp_path / "out", spec=spec, workers=1, mode="test", roles={})

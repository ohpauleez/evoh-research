"""Phase 4 L1 & offline L3 tests: B1 v2 adaptive analysis, history budget, and §2.3 labelling rules."""
from __future__ import annotations

import json
from pathlib import Path
import shutil

import pytest

from core.b1_analyzer import (
    ALLOWED_B1_V2_LABELS,
    AdaptiveRLMAnalyzer,
    EvidenceBundle,
    evaluate_ablation_intervention,
)
from core.config import resolve_config
from core.ledger import BudgetLedger, ObservableUnits
from core.records import InterventionRecord
from core.registry import REPO_ROOT
from core.rlm_runtime import GatewaySubCallBridge
from core.substrate_v2 import RunView


def test_phase4_intervention_ablation_rule() -> None:
    # Unanimous direction with >=2 replicates each and diff >= delta -> intervention-supported
    lbl, det = evaluate_ablation_intervention([1.0, 0.9], [0.2, 0.3], delta=0.10)
    assert lbl == "intervention-supported" and det["direction"] == "positive"

    # Fewer than 2 replicates -> inconclusive
    lbl1, _ = evaluate_ablation_intervention([1.0], [0.0], delta=0.10)
    assert lbl1 == "inconclusive"

    # Non-unanimous replicates (overlap) -> inconclusive
    lbl2, _ = evaluate_ablation_intervention([1.0, 0.2], [0.5, 0.1], delta=0.10)
    assert lbl2 == "inconclusive"

    # Unanimous but diff < delta -> inconclusive
    lbl3, _ = evaluate_ablation_intervention([0.55, 0.54], [0.50, 0.49], delta=0.10)
    assert lbl3 == "inconclusive"


def test_phase4_b1_v2_history_budget_no_240_cut_and_strict_labels(tmp_path: Path) -> None:
    ledger = BudgetLedger(ObservableUnits(requests=50, max_output_tokens=500_000, wall_seconds=1200.0))
    cfg = resolve_config()
    sub_bridge = GatewaySubCallBridge(
        ledger=ledger,
        model=cfg.role("rlm_sub"),
        role="rlm_sub",
        task_id="t-b1v2",
        max_sub_calls=32,
        custom_handler=lambda p, r, m: json.dumps(
            {
                "observation": "LONG_SEMANTIC_OBSERVATION_" + ("detail " * 80),
                "pointers": [],
            }
        ),
    )

    seen_prompts: list[str] = []
    turn_counter = [0]

    def root_handler(prompt: str, role: str, model) -> str:
        seen_prompts.append(prompt)
        turn_counter[0] += 1
        t = turn_counter[0]
        if t == 1:
            # Test Tier A11: prose without fence must not execute
            return "Thinking aloud without any code block yet."
        if t == 2:
            # Verify context carries deterministic change_models & agree_disagree; emit >600 chars stdout (no 500-char cut!)
            return (
                "```repl\n"
                "assert 'change_models' in context and 'agree_disagree' in context and 'divergences' in context\n"
                "print('DISAGREE_COUNT=' + str(len(context['agree_disagree']['disagreements'])))\n"
                "print('WIDE_STDOUT=' + 'X' * 900)\n"
                "```"
            )
        # Turn 3: intentionally attempt forbidden `intervention-supported` without ablation -> must be downgraded!
        return (
            "```repl\n"
            "import json\n"
            "s = llm_query('summarize divergence')\n"
            "answer['content'] = json.dumps({\n"
            "  'run_summaries': {'c1': s},\n"
            "  'edit_results': [{'edit_id': 'int:t-b1v2:r1:INV:01', 'raw': json.dumps({\n"
            "      'mechanism_hypothesis': 'Tried to claim causal effect without ablation.',\n"
            "      'label': 'intervention-supported',\n"
            "      'confidence': 0.95,\n"
            "      'supporting_pointers': [],\n"
            "      'contradicting_pointers': []\n"
            "  }), 'error': ''}],\n"
            "  'sub_errors': [],\n"
            "  'inspected_runs': ['base1', 'c1'],\n"
            "  'omitted_slices': []\n"
            "})\n"
            "answer['ready'] = True\n"
            "```"
        )

    root_bridge = GatewaySubCallBridge(
        ledger=ledger,
        model=cfg.role("rlm_root"),
        role="rlm_root",
        task_id="t-b1v2",
        max_sub_calls=6,
        custom_handler=root_handler,
    )

    d_base = "diff --git a/Foo.java b/Foo.java\n--- a/Foo.java\n+++ b/Foo.java\n@@ -1,2 +1,3 @@\n+public void m() {}\n"
    d_c1 = "diff --git a/Foo.java b/Foo.java\n--- a/Foo.java\n+++ b/Foo.java\n@@ -1,2 +1,3 @@\n+public static void m() {}\n"
    rv_base = RunView("base1", "r-base1", tmp_path, True, True, "fp0", deliverable_text=d_base, t0_mandatory_passed=True)
    rv_c1 = RunView("c1", "r-c1", tmp_path, True, True, "fp1", deliverable_text=d_c1, t0_mandatory_passed=True)
    itv = InterventionRecord("int:t-b1v2:r1:INV:01", "t-b1v2", 1, "INV", "guardrails.md", "+rule", "procedure", ())
    bundle = EvidenceBundle(task_id="t-b1v2", runs=(rv_base, rv_c1), interventions=(itv,), stage_tag="post_probe_r1")

    analyzer = AdaptiveRLMAnalyzer(
        runtime_backend="harness-cg",
        sub_bridge=sub_bridge,
        root_model=cfg.role("rlm_root"),
        root_bridge=root_bridge,
        use_bwrap=shutil.which("bwrap") is not None,
        max_root_turns=5,
        keep_last_turns=2,
        max_turn_stdout_chars=20_000,
        max_sub_calls_per_analysis=32,
        v2_mode=True,
        log_dir=tmp_path / "b1_logs",
    )
    rep = analyzer.analyze(bundle)
    assert rep.status == "complete"
    # Verify no 500-char stdout cut: turn 3 root prompt contains full 900 'X' chars from turn 2
    assert "X" * 900 in seen_prompts[2]
    # Verify budget stated in contract
    assert "32 sub-calls" in seen_prompts[0]
    # Verify 240-char semantic output cut removed
    assert len(rep.run_observations["c1"]) > 400
    # Verify decisive static_vs_instance surfaced in cross_run_relations
    assert any("static_vs_instance" in r for r in rep.cross_run_relations)
    # Verify unauthorized `intervention-supported` was downgraded to allowed §2.3 label
    assert len(rep.edit_rows) == 1
    assert rep.edit_rows[0].label in ALLOWED_B1_V2_LABELS
    assert rep.edit_rows[0].label != "intervention-supported"


def test_phase4_offline_check_on_recorded_author_study_diffs() -> None:
    study = REPO_ROOT / "work" / "evoh-a-pilot" / "author-study-20261204T230000Z"
    if not study.is_dir():
        pytest.skip("author study directory not present")
    from core.b1_analyzer import DeterministicDiffAnalyzer
    from core.change_model import build_agree_disagree_table, build_change_model

    checked = 0
    for task_dir in sorted((study / "tasks").iterdir()):
        if not task_dir.is_dir():
            continue
        diffs = sorted(task_dir.rglob("deliverable.diff"))[:4]
        if len(diffs) < 2:
            continue
        runs = tuple(
            RunView(
                label=f"r{i}",
                run_id=p.parent.name,
                run_dir=p.parent,
                ok=True,
                delivered=True,
                harness_fingerprint="rec",
                deliverable_text=p.read_text(encoding="utf-8", errors="replace"),
                t0_mandatory_passed=True,
            )
            for i, p in enumerate(diffs)
        )
        bundle = EvidenceBundle(task_id=task_dir.name, runs=runs, stage_tag="offline_check")
        rep = DeterministicDiffAnalyzer().analyze(bundle)
        assert rep.status == "complete"
        assert all(r.label != "intervention-supported" for r in rep.edit_rows)
        tbl = build_agree_disagree_table([build_change_model(rv) for rv in runs])
        assert tbl.observation_kind == "observation"
        checked += 1
    assert checked >= 2

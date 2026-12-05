"""Stage 5 B3 Allocation (nested logs, forward-chained cross-fitting, Contextual Thompson + Logistic + Heuristic + Fixed + Oracle, IPS/DR off-policy) and Option D LID Telemetry verification."""
from __future__ import annotations

import json
from pathlib import Path
import random

from hypothesis import given, settings, strategies as st
import pytest

from core.assignment import AssignmentManifest, ExposureLedger, GroupAssignment, SplitKind
from core.b3_allocator import (
    ArmOutcome,
    ContextualThompsonPolicy,
    DecisionFeatures,
    FixedBudgetPolicy,
    HeuristicStoppingPolicy,
    LogisticStoppingPolicy,
    NestedTaskLog,
    OraclePolicy,
    SignalPurchaseLog,
    confirm_allocator_on_holdout,
    evaluate_allocator_forward_chained,
    evaluate_optional_signal_offpolicy,
    make_recursion_allocator_hook,
    reference_ips_dr,
)
from core.improver_adapter import ScriptedProposer
from core.ledger import BudgetLedger, ObservableUnits
from core.lid_telemetry import (
    SubCallSpotCheck,
    SubCallReliabilityTracker,
    analyze_input_composition,
    assess_lid_status,
    simlib_tokenize,
    weighted_jaccard_similarity,
)
from core.projection import project_cli_stream
from core.records import EvidenceClass, ExecutionIdentity
from core.recursion_v2 import AllocatorDecision, RecursionHooks, run_adapted_nested_sequential
from core.rlm_runtime import SubCallRecord
from core.substrate_v2 import OpencodeV2Substrate, RunView
from core.verifiers import (
    verify_b3_feature_isolation,
    verify_p7_timescale_ordering,
    verify_p9_exposure_accounting,
)


def _synthetic_nested_log(
    *,
    task_id: str,
    group_id: str,
    block_id: str,
    split: SplitKind,
    easy_pass: bool,
    fix_at_round: int | None,
) -> NestedTaskLog:
    """Build a synthetic nested sequential log at R_max=3 with clear signal for stopping vs continuing."""
    arms: dict[str, ArmOutcome] = {}
    if easy_pass:
        arms["accept"] = ArmOutcome("accept", -1, f"{task_id}-b1", True, True, 1.0, 1.0)
        arms["retry"] = ArmOutcome("retry", 0, f"{task_id}-b1", True, True, 2.1, 1.0)
        arms["r=1"] = ArmOutcome("r=1", 1, f"{task_id}-c1", True, True, 6.15, 1.0)
        arms["r=2"] = ArmOutcome("r=2", 2, f"{task_id}-c2", True, True, 10.2, 1.0)
        arms["r=3"] = ArmOutcome("r=3", 3, f"{task_id}-c3", True, True, 14.25, 1.0)
        feats = {
            0: DecisionFeatures(0, 1.0, 0.5, 1.0, 2.0, 0.0, 0.0, 0.0, 2.1, 0.0),
            1: DecisionFeatures(1, 1.0, 0.5, 1.0, 2.0, 0.0, 0.0, 0.0, 6.15, 0.0),
            2: DecisionFeatures(2, 1.0, 0.5, 1.0, 2.0, 0.0, 0.0, 0.0, 10.2, 0.0),
        }
    else:
        arms["accept"] = ArmOutcome("accept", -1, f"{task_id}-b1", False, False, 1.0, 0.0)
        arms["retry"] = ArmOutcome("retry", 0, f"{task_id}-b1", False, False, 2.1, 0.0)
        for r, cost in ((1, 6.15), (2, 10.2), (3, 14.25)):
            solved = fix_at_round is not None and r >= fix_at_round
            arms[f"r={r}"] = ArmOutcome(
                f"r={r}", r, f"{task_id}-c{r}", solved, solved, cost, 1.0 if solved else 0.0
            )
        feats = {
            0: DecisionFeatures(0, 0.0, 4.0, 0.0, 1.5, 0.0, 2.0, 0.0, 2.1, 1.0),
            1: DecisionFeatures(
                1,
                0.0,
                4.0,
                1.0 if fix_at_round == 1 else 0.0,
                1.5,
                0.0,
                0.0 if fix_at_round == 1 else 1.0,
                1.0 if fix_at_round == 1 else 0.0,
                6.15,
                1.0,
            ),
            2: DecisionFeatures(
                2,
                0.0,
                4.0,
                1.0 if fix_at_round in (1, 2) else 0.0,
                1.5,
                0.0,
                0.0,
                0.0,
                10.2,
                1.0,
            ),
        }
    return NestedTaskLog(
        task_id=task_id,
        group_id=group_id,
        block_id=block_id,
        split=split,
        max_rounds=3,
        arm_outcomes=arms,
        boundary_features=feats,
    )


def test_b3_p1_feature_isolation_and_p7_between_task_updates() -> None:
    """DecisionFeatures rejects D/V/F classes (P1); Thompson policy rejects updates while a task is active (P7)."""
    with pytest.raises(ValueError, match="P1 violation"):
        DecisionFeatures(
            0, 0.5, 1.0, 0.5, 1.0, 0.0, 1.0, 0.0, 2.0, 0.0, evidence_classes=(EvidenceClass.T0, EvidenceClass.D)
        )

    good_feat = DecisionFeatures(0, 0.5, 1.0, 0.5, 1.0, 0.0, 1.0, 0.0, 2.0, 0.0)
    assert verify_b3_feature_isolation([good_feat]).passed

    tp = ContextualThompsonPolicy()
    dev_log = _synthetic_nested_log(
        task_id="t1", group_id="g1", block_id="2024Q1", split=SplitKind.DEV, easy_pass=False, fix_at_round=1
    )
    hold_log = _synthetic_nested_log(
        task_id="t2", group_id="g2", block_id="2024Q2", split=SplitKind.HOLDOUT, easy_pass=False, fix_at_round=1
    )

    # P7: active task blocks allocation update
    tp.mark_task_start("t1")
    with pytest.raises(RuntimeError, match="P7 violation"):
        tp.update_between_tasks(dev_log)
    tp.mark_task_end("t1")

    # P1: HOLDOUT log cannot train allocator
    with pytest.raises(ValueError, match="P1 violation"):
        tp.update_between_tasks(hold_log)

    tp.update_between_tasks(dev_log)
    assert verify_p7_timescale_ordering(tp.timescale_events).passed


def test_b3_forward_chained_cross_fitting_holdout_confirmation_and_recursion_hook(tmp_path: Path) -> None:
    """Forward-chained cross-fitting beats fixed budgets on reward; HOLDOUT confirmation tracks V exposure (P9); hook stops early."""
    dev_logs: list[NestedTaskLog] = []
    blocks = ["2024Q1", "2024Q2", "2024Q3", "2024Q4"]
    idx = 0
    for b in blocks:
        for _ in range(4):
            idx += 1
            dev_logs.append(
                _synthetic_nested_log(
                    task_id=f"dev-{idx}",
                    group_id=f"g-dev-{idx}",
                    block_id=b,
                    split=SplitKind.DEV,
                    easy_pass=True,
                    fix_at_round=None,
                )
            )
            idx += 1
            dev_logs.append(
                _synthetic_nested_log(
                    task_id=f"dev-{idx}",
                    group_id=f"g-dev-{idx}",
                    block_id=b,
                    split=SplitKind.DEV,
                    easy_pass=False,
                    fix_at_round=1,
                )
            )

    reports = evaluate_allocator_forward_chained(dev_logs, lambda_cost=0.05, max_rounds=3)
    assert reports["oracle"].mean_regret_vs_oracle == 0.0
    # Learned & heuristic policies must beat always-r=3 and always-accept on reward!
    assert reports["heuristic:t0-or-actionable"].mean_reward > reports["fixed:r=3"].mean_reward
    assert reports["learned:logistic-stopping"].mean_reward > reports["fixed:r=3"].mean_reward
    assert reports["learned:contextual-thompson"].mean_reward > reports["fixed:r=3"].mean_reward
    assert reports["learned:logistic-stopping"].mean_reward > reports["fixed:accept"].mean_reward

    # Train final policies on DEV and confirm on HOLDOUT with ExposureLedger (P9)
    logistic = LogisticStoppingPolicy(lambda_cost=0.05)
    logistic.fit(dev_logs)
    thompson = ContextualThompsonPolicy(lambda_cost=0.05)
    thompson.fit(dev_logs)

    holdout_logs = [
        _synthetic_nested_log(task_id="h1", group_id="gh1", block_id="2025Q1", split=SplitKind.HOLDOUT, easy_pass=True, fix_at_round=None),
        _synthetic_nested_log(task_id="h2", group_id="gh2", block_id="2025Q1", split=SplitKind.HOLDOUT, easy_pass=False, fix_at_round=1),
    ]
    manifest = AssignmentManifest(
        protocol_id="stage5-test",
        secret_sha256="0" * 64,
        custody_mode="detective",
        shares=(0.6, 0.25, 0.15),
        blocks=("2025Q1",),
        assignments=(
            GroupAssignment("gh1", "2025Q1", "java", SplitKind.HOLDOUT, "a", ("h1",), "2025-01-10T00:00:00Z"),
            GroupAssignment("gh2", "2025Q1", "java", SplitKind.HOLDOUT, "b", ("h2",), "2025-01-20T00:00:00Z"),
        ),
    )
    exp_ledger = ExposureLedger(manifest)
    conf = confirm_allocator_on_holdout(
        policies=[FixedBudgetPolicy("r=3"), HeuristicStoppingPolicy(), logistic, thompson, OraclePolicy()],
        holdout_logs=holdout_logs,
        exposure_ledger=exp_ledger,
        decision_id="stage5-b3-confirm",
    )
    assert conf["learned:logistic-stopping"].mean_reward > conf["fixed:r=3"].mean_reward
    assert verify_p9_exposure_accounting(exp_ledger).passed

    # Live recursion_v2 integration: HeuristicStoppingPolicy stops after round 1 once T0 passes!
    ledger = BudgetLedger(ObservableUnits(requests=100, max_output_tokens=200_000, wall_seconds=3600.0))

    def _launch(tid, inst, rid, rdir, to):
        guarded = "guard" in inst.tree.get("guardrails.md", "")
        (Path(rdir) / "episode").mkdir(parents=True, exist_ok=True)
        (Path(rdir) / "episode" / "stdout.jsonl").write_text(
            json.dumps({"type": "text", "part": {"type": "text", "text": f"run {rid}"}}) + "\n", encoding="utf-8"
        )
        return RunView(
            label=rid,
            run_id=rid,
            run_dir=rdir,
            ok=True,
            delivered=True,
            harness_fingerprint=inst.fingerprint,
            deliverable_text=f"diff {rid}",
            steps=6 if guarded else 12,
            t0_mandatory_passed=guarded,
        )

    substrate = OpencodeV2Substrate(launcher=_launch, staging_root=tmp_path / "stage")
    proposer = ScriptedProposer(
        handler=lambda m, c, l, r, h: (
            ("```choice\nA\n```\n<why>ok</why>", None)
            if r == "selector"
            else (("NO_ENTRY", None) if r == "reflector" else ("<notes>ok</notes>", {"guardrails.md": "guard enabled\n"}))
        ),
        ledger=ledger,
        audit_dir=tmp_path / "audit",
    )
    ident = ExecutionIdentity(
        "v2.4.4", "sha", {"evoh": "0.1.0"}, {"executor": "github-copilot/gpt-6-luna#medium"},
        "scaf", False, 64, 300, "snap:0", "v1", {"jdk": "21"}, "start:1",
    )
    policy = HeuristicStoppingPolicy(max_rounds=3)

    def allocate(next_round, outcome):
        hook = make_recursion_allocator_hook(
            policy,
            report_provider=lambda r: outcome.reports_by_boundary.get(r),
            selection_provider=lambda r: next(
                (cp.selection.chosen_label for cp in outcome.nested_checkpoints if cp.stopping_round == r), None
            ),
        )
        return AllocatorDecision(next_round - 1, bool(hook(next_round, list(outcome.rollouts.values()))), policy.name)

    outcome = run_adapted_nested_sequential(
        task_id="t-early-stop",
        task_brief="Fix bug",
        base_tree={},
        substrate=substrate,
        proposer=proposer,
        work_dir=tmp_path / "work",
        execution_identity=ident,
        base_runs=2,
        max_rounds=3,
        hooks=RecursionHooks(allocate=allocate),
        logged=False,
    )
    # Round 1 fixes T0; heuristic stops before round 2!
    assert outcome.rounds == 1
    assert [d.continue_ for d in outcome.allocator_decisions] == [True, False]
    extracted_log = NestedTaskLog.from_recursion_outcome(
        outcome, group_id="g1", block_id="2025Q1", split=SplitKind.DEV
    )
    assert "accept" in extracted_log.arm_outcomes and "r=1" in extracted_log.arm_outcomes


@settings(max_examples=40, deadline=None)
@given(
    n=st.integers(min_value=10, max_value=40),
    true_lift=st.floats(min_value=-0.5, max_value=0.5, allow_nan=False, allow_infinity=False),
    seed=st.integers(min_value=0, max_value=10_000),
)
def test_b3_offpolicy_ips_dr_differential_and_unbiased_lift(n: int, true_lift: float, seed: int) -> None:
    """Hypothesis differential test verifying IPS/DR matches `reference_ips_dr` and recovers signal lift."""
    rng = random.Random(seed)
    logs: list[SignalPurchaseLog] = []
    for i in range(n):
        x0 = rng.uniform(-1.0, 1.0)
        purchased = rng.random() < 0.5
        reward = 0.5 + 0.2 * x0 + (true_lift if purchased else 0.0)
        logs.append(
            SignalPurchaseLog(
                task_id=f"t{i}",
                group_id=f"g{i // 2}",
                signal_name="reviewer",
                action_purchased=purchased,
                propensity=0.5,
                reward=reward,
                features=(1.0, x0),
            )
        )
    est = evaluate_optional_signal_offpolicy(logs, signal_name="reviewer", seed=seed)
    # Exact IPS identity check against independent reference oracle
    ref_ips1, ref_ips0, _, _ = reference_ips_dr(logs, mu1=[0.0] * n, mu0=[0.0] * n)
    assert abs(est.ips_value_purchase - round(ref_ips1, 4)) <= 1e-4
    assert abs(est.ips_value_skip - round(ref_ips0, 4)) <= 1e-4
    assert abs(est.ips_lift - round(ref_ips1 - ref_ips0, 4)) <= 1e-4
    assert est.dr_lift_ci[0] <= est.dr_lift_ci[1] + 1e-4


def test_option_d_lid_composition_weighted_jaccard_and_dual_condition() -> None:
    """Option D: input composition buckets, exact Weighted Jaccard, and harness-cg App. D.2 dual LID check."""
    capture = {
        "sequence": 1,
        "kind": "http.request",
        "body": json.dumps(
            {
                "tools": [{"name": "shell", "description": "run commands"}],
                "messages": [
                    {"role": "system", "content": "You are a Java coding agent."},
                    {"role": "user", "content": "# Retrieved Experience\nLesson 1: check peek()"},
                    {"role": "assistant", "content": "Running mvn test."},
                    {"role": "tool", "content": "X" * 1200},
                ],
            }
        ),
    }
    comp = analyze_input_composition(capture)
    assert comp.scaffolding_chars > 0
    assert comp.state_chars > 0
    assert comp.history_chars > 0
    assert comp.bulk_observation_chars >= 1200
    assert abs(sum(comp.shares().values()) - 1.0) <= 0.01

    # Exact multiset Ruzicka Weighted Jaccard
    t_a = simlib_tokenize("mvn test mvn test edit")
    t_b = simlib_tokenize("mvn test edit")
    # counts A: {mvn:2, test:2, edit:1}, B: {mvn:1, test:1, edit:1} -> inter=3, union=5 -> 0.6
    assert abs(weighted_jaccard_similarity(t_a, t_b) - 0.6) < 1e-9

    # Harness-cg dual condition: high trajectory similarity + LOW sub-call reliability MUST fail!
    raw = (
        json.dumps({"type": "text", "part": {"text": "Check parser", "messageID": "m1"}}) + "\n"
        + json.dumps({"type": "tool_use", "part": {"tool": "shell", "callID": "c1", "state": {"status": "completed", "input": {"command": "mvn test"}, "output": "OK"}}}) + "\n"
    ).encode("utf-8")
    tr_ref = project_cli_stream(raw, run_id="ref1")
    tr_eval = project_cli_stream(raw, run_id="eval1")

    tracker = SubCallReliabilityTracker()
    tracker.add_records([SubCallRecord(1, "r", "rlm_sub", "m", 100, 50, True)])
    tracker.add_spot_check(SubCallSpotCheck(1, "r", False, "hallucinated pointer"))
    assert tracker.spot_check_reliability() == 0.0

    lid_fail = assess_lid_status(
        eval_trace=tr_eval,
        eval_epoch="epoch:1",
        reference_traces=[("epoch:1", tr_ref)],
        sub_call_reliability=0.40,
    )
    assert lid_fail.nearest_weighted_jaccard == 1.0
    assert lid_fail.both_lid_conditions_met is False
    assert "insufficient for LID" in lid_fail.warning

    lid_ok = assess_lid_status(
        eval_trace=tr_eval,
        eval_epoch="epoch:1",
        reference_traces=[("epoch:1", tr_ref)],
        sub_call_reliability=0.95,
    )
    assert lid_ok.both_lid_conditions_met is True
    assert lid_ok.epoch_drift_detected is False

    lid_drift = assess_lid_status(
        eval_trace=tr_eval,
        eval_epoch="epoch:2-new-model",
        reference_traces=[("epoch:1", tr_ref)],
        sub_call_reliability=0.95,
    )
    assert lid_drift.epoch_drift_detected is True
    assert lid_drift.both_lid_conditions_met is False


def test_b3_nested_log_records_zero_quality_when_no_candidate_delivered(tmp_path: Path) -> None:
    """A stopping point whose selector had no delivered candidate is a zero-quality arm, not a crash."""
    from core.recursion_v2 import NestedCheckpoint, RecursionOutcome
    from core.records import SelectionRecord

    rv = RunView(label="base1", run_id="t-base1", run_dir=tmp_path, ok=True, delivered=False, harness_fingerprint="h")
    empty = SelectionRecord("sel:t:r0", "t", "H2-adapted", ("base1",), (), ("base1",), "", "", False, {}, "no candidate", 0.0)
    out = RecursionOutcome(mode="H2-adapted", task_id="t", base_runs=1, rounds=0)
    out.rollouts["base1"] = rv
    out.rollout_labels.append("base1")
    out.nested_checkpoints.append(NestedCheckpoint(0, "retry", empty, 1, 0))
    log = NestedTaskLog.from_recursion_outcome(out, group_id="g", block_id="b", split=SplitKind.DEV)
    assert log.arm("retry").quality_score == 0.0 and log.arm("retry").selected_run_id == ""

"""Phase 3 regressions + Phase 4 verification: P1 Daily Memory, P2 BPE-SE & rlm_query, P3 T1 Signal Workers, and Stage 6 Final Eval."""
from __future__ import annotations

import json
from pathlib import Path
import pytest

from core.assignment import AssignmentManifest, ExposureLedger, ExposureViolationError, GroupAssignment, SplitKind
from core.b2_library import (
    LibraryArm,
    StreamTaskSpec,
    compute_retained_net_value,
    extract_added_identifiers_from_diff,
    record_retrieval_exposures,
    record_run_evidence_channels,
    run_fixed_bank_evaluation,
)
from core.b3_allocator import (
    ContextualThompsonPolicy,
    NestedTaskLog,
    compute_quality_score,
)
from core.bpe_se import (
    BPESEManager,
    DeclarativePolicies,
    SubgoalStatus,
    VisibilityArm,
    rlm_query_sources,
)
from core.calibration import CalibrationRun, select_controlled_executor
from core.config import ModelRef
from core.daily_memory import capture_daily_session, distill_daily_lesson, prepare_daily_injection
from core.ledger import BudgetLedger, ObservableUnits
from core.lid_telemetry import analyze_input_composition, token_containment
from core.records import (
    BitemporalEnvelope,
    EvidenceClass,
    LessonRevision,
    RecordStatus,
    SignalRecord,
    SignalStatus,
    SignalTag,
    SourcePointer,
)
from core.rlm_runtime import GatewaySubCallBridge
from core.signal_workers import (
    AnalyzerRunnerWorker,
    GeneratedTestValidation,
    PerfProfilerWorker,
    ReviewerWorker,
    SpecCheckerWorker,
    TestWriterWorker,
)
from core.stage6_eval import (
    FinalArmObservation,
    FinalTaskSpec,
    STANDARD_COMPARATORS,
    run_stage6_final_evaluation,
)
from core.store import KnowledgeStore


def test_phase3_regressions_lid_wire_formats_b3_none_t0_and_calibration_paired_band() -> None:
    """Verify Phase 3 fixes: Responses/Anthropic/Chat-tool_calls/truncated LID, B3 None->Q=0.0, paired band calibration."""
    # 1. OpenAI Responses API `function_call_output.output` -> bulk observation
    resp_cap = {
        "sequence": 1,
        "bodyText": json.dumps(
            {
                "instructions": "System instructions here.",
                "input": [
                    {"type": "function_call_output", "output": "L" * 1000},
                ],
            }
        ),
    }
    c_resp = analyze_input_composition(resp_cap)
    assert c_resp.scaffolding_chars > 0 and c_resp.bulk_observation_chars >= 1000

    # 2. Anthropic top-level `system` + `tool_result`
    anth_cap = {
        "sequence": 2,
        "bodyText": json.dumps(
            {
                "system": [{"type": "text", "text": "Anthropic system prompt"}],
                "messages": [
                    {"role": "user", "content": [{"type": "tool_result", "content": "T" * 1100}]},
                ],
            }
        ),
    }
    c_anth = analyze_input_composition(anth_cap)
    assert c_anth.scaffolding_chars > 0 and c_anth.bulk_observation_chars >= 1100

    # 3. Truncated JSON body fallback
    trunc_cap = {
        "sequence": 3,
        "bodyText": '{"model":"m","tools":[{"name":"a"}],"messages":[{"role":"user","content":"' + "Z" * 500,
        "bodyTruncated": True,
        "bodyTotalBytes": 300_000,
    }
    c_trunc = analyze_input_composition(trunc_cap)
    assert c_trunc.body_truncated is True and c_trunc.total_chars >= 290_000

    # Empty-set token_containment matches harness-cg simlib (`0.0`)
    assert token_containment([], ["a", "b"]) == 0.0

    # 4. B3 crashed/None T0 NEVER gets Q=1.0
    assert compute_quality_score(t0_mandatory_passed=False, hidden_passed=True) == 0.0
    assert compute_quality_score(t0_mandatory_passed=None, hidden_passed=True) == 0.0  # type: ignore[arg-type]

    # 5. Calibration Decision 2: paired subset maximizing band share (NOT band+hard!)
    runs = [
        # Variant weak fails everything (hard=2, band=0) -> should NOT win!
        CalibrationRun("t1", "weak", False, 10.0, 5),
        CalibrationRun("t1", "weak", False, 10.0, 5),
        CalibrationRun("t2", "weak", False, 10.0, 5),
        CalibrationRun("t2", "weak", False, 10.0, 5),
        # Variant strong has mixed headroom (band=2, hard=0) -> MUST win!
        CalibrationRun("t1", "strong", True, 20.0, 10),
        CalibrationRun("t1", "strong", False, 20.0, 10),
        CalibrationRun("t2", "strong", True, 120.0, 30),
        CalibrationRun("t2", "strong", True, 120.0, 30),
    ]
    sel = select_controlled_executor(runs, max_mean_wall_s=200.0)
    assert sel.chosen_variant == "strong"
    assert sel.paired_task_ids == ("t1", "t2")


def test_p1_daily_memory_capture_distill_and_reversible_inject(tmp_path: Path) -> None:
    """P1: Weekly split assignment at capture time, DEV-only distillation, reversible injection file."""
    store = KnowledgeStore(tmp_path / "daily_store")
    jsonl = tmp_path / "session.jsonl"
    jsonl.write_text(
        json.dumps({"type": "text", "part": {"text": "Fixed JsonWriter zero token check", "messageID": "m1"}}) + "\n",
        encoding="utf-8",
    )
    # Find a secret that assigns this session to DEV (or test split enforcement cleanly)
    cap = None
    for i in range(50):
        c = capture_daily_session(
            project="gson",
            session_id=f"ses-daily-{i}",
            cli_jsonl_path=jsonl,
            store=store,
            capture_root=tmp_path / "captures",
            assignment_secret=f"secret-{i}".encode("utf-8"),
            session_timestamp_iso="2026-12-01T10:00:00Z",
        )
        if c.assigned_split == SplitKind.DEV:
            cap = c
            break
    assert cap is not None

    lesson = distill_daily_lesson(
        captured=cap,
        store=store,
        cue="JsonWriter zero token check",
        procedure="Verify negative zero handling in JsonWriter.",
        executor_epoch="epoch:daily",
        record_time=100.0,
    )
    assert lesson.envelope.scope == "daily/gson"

    inj_file = tmp_path / "prepared_inject.md"
    inj = prepare_daily_injection(
        project="gson",
        store=store,
        task_brief="Fix JsonWriter negative zero formatting",
        out_path=inj_file,
        as_of_time=200.0,
    )
    assert inj["injected_ids"] == []  # assistant text alone is no daily grounding
    from dataclasses import replace
    reviewed = replace(lesson, envelope=replace(lesson.envelope, id="legacy-reviewed", record_time=150.0,
                        supersedes=lesson.envelope.id), applicability=(("daily_status", "active"),
                        ("operator_selected", "explicit-review")))
    store.update_lesson(lesson.envelope.id, reviewed)
    inj = prepare_daily_injection(project="gson", store=store, task_brief="Fix JsonWriter negative zero formatting",
                                  out_path=inj_file, as_of_time=200.0)
    assert inj["injected_ids"] == [reviewed.envelope.id]
    assert "JsonWriter" in inj_file.read_text(encoding="utf-8")


def test_p2_bpe_se_policies_verbs_and_rlm_query(tmp_path: Path) -> None:
    """P2: Freshness Belief, explicit Progress transitions, frozen recall, C9-C12 TOML, and rlm_query."""
    policies = DeclarativePolicies.load_toml()
    assert policies.visibility == VisibilityArm.ALWAYS_ON
    assert policies.budget.max_scaffolding_chars == 24_000

    store = KnowledgeStore(tmp_path / "exec_store")
    store.register_pointer("sig:e1", kind="signal", evidence_class=EvidenceClass.T0)
    store.admit_lesson(
        LessonRevision(
            envelope=BitemporalEnvelope(
                id="exec-les-1",
                type="lesson_revision",
                scope="evoh/exec/java",
                status=RecordStatus.ADMITTED,
                record_time=10.0,
                valid_from_commit="c0",
                valid_until_commit=None,
                sources=(SourcePointer("sig:e1", "signal", EvidenceClass.T0),),
                executor_epoch="epoch:1",
                harness_schema="bpe-v1",
            ),
            cue="gson maven offline test",
            procedure="Run mvn -o -pl gson -am test -Dtest=...",
            domain="java",
            task_type="bugfix",
        )
    )
    snap = store.create_snapshot(as_of_time=50.0, persist=False)
    bpe = BPESEManager(task_id="t1", initial_source_fp="fp1", store=store, snapshot=snap, policies=policies)

    # Progress state machine: commit new subgoal NEVER auto-completes previous subgoals!
    sg1 = bpe.commit("sg1", description="Reproduce failure", status=SubgoalStatus.ACTIVE)
    sg2 = bpe.commit("sg2", description="Patch JsonWriter", status=SubgoalStatus.ACTIVE)
    assert sg1.status == SubgoalStatus.ACTIVE and sg2.status == SubgoalStatus.ACTIVE
    with pytest.raises(ValueError, match="illegal subgoal transition"):
        bpe.commit("sg1", status=SubgoalStatus.VERIFIED, evidence_pointer="sig:1")
    # Evidence must exist and be fresh before a completion can cite it.
    sig = SignalRecord(
        "sig:1", "r1", "visible_tests", "mvn", "3.9", "mvn test", "cfg", "fp1", "dep1", "pkg",
        SignalStatus.PASSED, SignalTag.PROJECT_CONFIGURED, EvidenceClass.T0,
    )
    bpe.record_signal(sig)
    bpe.commit("sg1", status=SubgoalStatus.CLAIMED)
    bpe.commit("sg1", status=SubgoalStatus.VERIFIED, evidence_pointer="sig:1")
    # No evidence requirements were declared, so this is evidence-linked, not verification.
    assert bpe.subgoals["sg1"].status == SubgoalStatus.EVIDENCE_LINKED

    # Belief freshness (P14): edits make prior evidence stale and reopen evidence-linked work.
    bpe.record_workspace_edit("JsonWriter.java", "fp2")
    assert bpe.current_belief_signals()[0].status == SignalStatus.STALE
    assert bpe.subgoals["sg1"].status == SubgoalStatus.OPEN

    # Recall & candidate-only Note
    rec = bpe.recall("gson maven offline test")
    assert rec["selected_ids"] == ["exec-les-1"]
    assert len(bpe.recall_exposure_log) == 1
    note = bpe.note("escape bug", "check backslash index")
    assert note.note_id.startswith("note:t1:")
    assert "EVOH-BPE-STATE" in bpe.render_view(arm=VisibilityArm.ALWAYS_ON)
    assert bpe.render_view(arm=VisibilityArm.NO_VIEWS) == ""

    # rlm_query over named log file using real HarnessCGRuntime
    log_file = tmp_path / "surefire.log"
    log_file.write_text("AssertionError at JsonWriter.java:512 expected 0 got -0", encoding="utf-8")
    ledger = BudgetLedger(ObservableUnits(requests=10, max_output_tokens=20_000, wall_seconds=120.0))
    bridge = GatewaySubCallBridge(
        ledger=ledger,
        model=ModelRef.parse("github-copilot/gpt-6-luna#medium"),
        custom_handler=lambda p, r, m: "Failure is at JsonWriter.java:512 (-0).",
        replayed=True,
    )
    rq = rlm_query_sources(question="Where did the test fail?", sources=[log_file], bridge=bridge, backend="harness-cg")
    assert rq["ok"] is True and "512" in rq["answer"]


def test_p3_t1_signal_workers_and_stage6_final_eval(tmp_path: Path) -> None:
    """P3 T1 workers (validity gates, cross-family review, javap, JML guard, perf) & Stage 6 P10/P13 final eval."""
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "Foo.java").write_text("class Foo {}", encoding="utf-8")

    # 1. TestWriterWorker validity rules (§6.5)
    tw = TestWriterWorker()
    bad = tw.evaluate_generated_test(
        run_id="r1", workspace=ws, test_name="WeakTest",
        validation=GeneratedTestValidation(compiles=True, base_passed=True, candidate_passed=True, mutants_killed=0, mode="bug_repro"),
    )
    good = tw.evaluate_generated_test(
        run_id="r1", workspace=ws, test_name="StrongTest",
        validation=GeneratedTestValidation(compiles=True, base_passed=False, candidate_passed=True, mutants_killed=2, mode="bug_repro"),
    )
    assert bad.status == SignalStatus.FAILED and good.status == SignalStatus.PASSED

    # 2. ReviewerWorker §12.4 cross-family check
    with pytest.raises(ValueError, match="cross-family violation"):
        ReviewerWorker(
            reviewer_model=ModelRef.parse("github-copilot/claude-opus-5.5#xhigh"),
            author_model=ModelRef.parse("github-copilot/claude-opus-5.5#xhigh"),
            selector_model=ModelRef.parse("github-copilot/gpt-6.1-sol#high"),
        )
    rw = ReviewerWorker(
        reviewer_model=ModelRef.parse("github-copilot/kimi-k3#max"),
        author_model=ModelRef.parse("github-copilot/claude-opus-5.5#xhigh"),
        selector_model=ModelRef.parse("github-copilot/gpt-6.1-sol#high"),
        custom_review_fn=lambda p: "Looks solid. VERDICT: APPROVE",
    )
    r_sig = rw.review(run_id="r1", task_id="t1", workspace=ws, diff_text="+return true;", task_brief="fix")
    assert r_sig.status == SignalStatus.PASSED and r_sig.evidence_class == EvidenceClass.T1

    # 3. AnalyzerRunnerWorker, SpecCheckerWorker, PerfProfilerWorker
    ap = AnalyzerRunnerWorker().diff_javap_signatures(
        run_id="r1", workspace=ws,
        base_signatures={"Foo": "public void oldMethod();\npublic void keep();"},
        cand_signatures={"Foo": "public void keep();"},
    )
    assert ap.status == SignalStatus.FAILED and len(ap.findings) == 1

    sp = SpecCheckerWorker().check_spec_weakening(
        run_id="r1", workspace=ws, diff_text="- //@ ensures \\result >= 0;\n+ // removed"
    )
    assert sp.status == SignalStatus.FAILED

    pf = PerfProfilerWorker().summarize_repetitions(
        run_id="r1", workspace=ws, benchmark_name="bench", base_samples_ms=[100.0, 102.0, 99.0], cand_samples_ms=[70.0, 72.0, 69.0]
    )
    assert pf.status == SignalStatus.PASSED

    # 4. Stage 6 Final Eval: P13 hygiene block + single-use VAULT P10 enforcement
    manifest = AssignmentManifest(
        protocol_id="stage6-test",
        secret_sha256="b" * 64,
        custody_mode="detective",
        shares=(0.6, 0.25, 0.15),
        blocks=("2025Q1",),
        assignments=(
            GroupAssignment("gv1", "2025Q1", "gson|multi|band", SplitKind.VAULT, "f", ("tv1",), "2025-02-01T00:00:00Z"),
        ),
    )
    exp_ledger = ExposureLedger(manifest)
    tasks = [
        FinalTaskSpec("tv1", "gv1", "gson", "2025Q1", SplitKind.VAULT, "snap:q4", restricted_fix_identifiers=("SecretVaultFixId",)),
        FinalTaskSpec("tp1", "gp1", "gson", "2026Q1", SplitKind.PROSPECTIVE, "snap:q4"),
    ]

    # P13 MUST reject contaminated generic component before running!
    with pytest.raises(RuntimeError, match="P13 freeze hygiene failed"):
        run_stage6_final_evaluation(
            protocol_id="p6",
            tasks=tasks,
            generic_component_texts={"b1_prompt": "Always check SecretVaultFixId"},
            exposure_ledger=exp_ledger,
            arm_runner=lambda t, a, r: FinalArmObservation(t.task_id, t.group_id, t.repository, a, r, True, 1.0, 1.0),
        )

    # Clean run succeeds, consumes VAULT once, and computes paired contrasts across all 8 §16.2 comparators!
    res = run_stage6_final_evaluation(
        protocol_id="p6",
        tasks=tasks,
        arms=STANDARD_COMPARATORS,
        replicates=2,
        generic_component_texts={"b1_prompt": "Inspect trajectories cleanly."},
        exposure_ledger=exp_ledger,
        arm_runner=lambda t, a, r: FinalArmObservation(
            t.task_id, t.group_id, t.repository, a, r, passed_final=(a in ("b_full", "h2_adapted")), normalized_cost=2.0, wall_seconds=1.5
        ),
    )
    assert res["p13_freeze_passed"] is True
    assert res["paired_contrasts"]["b_full_minus_h2_code_faithful"]["mean_delta"] == 1.0

    # P10 single-use VAULT: running a 2nd time on the same VAULT group MUST fail!
    with pytest.raises(ExposureViolationError, match="single-use"):
        run_stage6_final_evaluation(
            protocol_id="p6-repeat",
            tasks=tasks,
            arms=("stock", "b_full"),
            replicates=1,
            generic_component_texts={"b1_prompt": "Clean."},
            exposure_ledger=exp_ledger,
            arm_runner=lambda t, a, r: FinalArmObservation(t.task_id, t.group_id, t.repository, a, r, True, 1.0, 1.0),
        )

    # Also verify §16.6 net-value and diff identifier extraction helpers
    assert "newHelperMethod" in extract_added_identifiers_from_diff("+private void newHelperMethod() {}\n")
    nv = compute_retained_net_value(mean_future_benefit_per_task=0.15, horizon_tasks=100, discovery_cost=5.0, maintenance_cost=1.0)
    assert nv["repays_cost"] is True and nv["net_value"] == 9.0

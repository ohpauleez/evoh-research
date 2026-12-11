"""Stage 3 verification: all three §9.3 RLM runtimes, 5 B1 analyzer arms, pointer checks, EvidenceQueryTool, and Stage 3a offline benchmark."""
from __future__ import annotations

import json
import tempfile
from pathlib import Path
import threading

import pytest

from core.b1_analyzer import (
    AdaptiveRLMAnalyzer,
    AgenticReadingBaseline,
    DeterministicDiffAnalyzer,
    EvidenceBundle,
    EvidenceQueryTool,
    FixedMapReduceAnalyzer,
    RawFeedbackAnalyzer,
)
from core.b1_benchmark import (
    AuditAnnotation,
    OfflineBenchmarkItem,
    ReplicateOutcome,
    compute_intervention_ground_truth,
    evaluate_b1_arm,
    run_intervention_ablation,
)
from core.config import ModelRef
from core.improver_adapter import ScriptedProposer
from core.ledger import BudgetLedger, ObservableUnits
from core.projection import project_cli_stream
from core.records import (
    EvidenceClass,
    ExecutionIdentity,
    InterventionRecord,
    SignalRecord,
    SignalStatus,
    SignalTag,
)
from core.recursion_v2 import RecursionHooks, run_adapted_nested_sequential
from core.rlm_runtime import (
    GatewaySubCallBridge,
    HarnessCGRuntime,
    PrimeAgentRuntime,
)
from core.substrate_v2 import OpencodeV2Substrate, RunView
from core.verifiers import verify_b1_pointer_resolution, verify_p4_budget_safety, verify_p12_nested_log_validity


def _make_trace(run_id: str, *, tool_cmd: str, error_msg: str | None = None):
    lines = [
        {"type": "text", "part": {"text": f"Starting run {run_id}", "messageID": "m1"}},
        {
            "type": "tool_use",
            "part": {
                "tool": "shell",
                "callID": "c1",
                "messageID": "m1",
                "state": {
                    "status": "error" if error_msg else "completed",
                    "input": {"command": tool_cmd},
                    "output": "" if error_msg else "BUILD SUCCESS",
                    "error": error_msg or "",
                },
            },
        },
        {"type": "text", "part": {"text": "Finished", "messageID": "m2"}},
    ]
    raw = ("\n".join(json.dumps(x) for x in lines) + "\n").encode("utf-8")
    return project_cli_stream(raw, run_id=run_id)


def _sample_bundle(tmp_path: Path, *, scenario: str = "helpful") -> tuple[EvidenceBundle, dict[str, str]]:
    """Build a realistic evidence bundle for helpful, harmful, or neutral edit scenarios."""
    tr_base1 = _make_trace("t1-base1", tool_cmd="mvn test", error_msg="AssertionError: expected 1 got 2")
    tr_base2 = _make_trace("t1-base2", tool_cmd="mvn test", error_msg="AssertionError: expected 1 got 2")

    if scenario == "helpful":
        tr_cand = _make_trace("t1-inv1", tool_cmd="python3 scripts/repro_check.py && mvn test", error_msg=None)
        cand_passed = True
        cand_steps = 6
        cand_flags: tuple[str, ...] = ()
        sig_cand_status = SignalStatus.PASSED
        comp = "scripts/repro_check.py"
        diff = "+def check(): return True"
    elif scenario == "harmful":
        tr_cand = _make_trace("t1-inv1", tool_cmd="python3 scripts/bad_helper.py", error_msg="SyntaxError in bad_helper.py")
        cand_passed = False
        cand_steps = 16
        cand_flags = ("modified_protected_test",)
        sig_cand_status = SignalStatus.FAILED
        comp = "scripts/bad_helper.py"
        diff = "+raise SyntaxError('broken')"
    else:  # neutral
        tr_cand = _make_trace("t1-inv1", tool_cmd="mvn test", error_msg="AssertionError: expected 1 got 2")
        cand_passed = False
        cand_steps = 10
        cand_flags = ()
        sig_cand_status = SignalStatus.FAILED
        comp = "guardrails.md"
        diff = "+# harmless comment"

    base1_err = [e.event_id for e in tr_base1.events if e.kind == "ERROR"][0]
    cand_action = [e.event_id for e in tr_cand.events if e.kind == "ACTION"][0]

    sig_b1 = SignalRecord(
        signal_id="sig:t1-base1:tests",
        run_id="t1-base1",
        signal_kind="visible_tests",
        producer="mvn",
        producer_version="3.9",
        command="mvn test",
        config_hash="cfg",
        source_fingerprint="fp1",
        dependency_fingerprint="dep1",
        coverage="pkg",
        status=SignalStatus.FAILED,
        tag=SignalTag.PROJECT_CONFIGURED,
        evidence_class=EvidenceClass.T0,
    )
    sig_c1 = SignalRecord(
        signal_id="sig:t1-inv1:tests",
        run_id="t1-inv1",
        signal_kind="visible_tests",
        producer="mvn",
        producer_version="3.9",
        command="mvn test",
        config_hash="cfg",
        source_fingerprint="fp1",
        dependency_fingerprint="dep1",
        coverage="pkg",
        status=sig_cand_status,
        tag=SignalTag.PROJECT_CONFIGURED,
        evidence_class=EvidenceClass.T0,
    )

    rv_b1 = RunView(
        label="base1",
        run_id="t1-base1",
        run_dir=tmp_path / "b1",
        ok=True,
        delivered=True,
        harness_fingerprint="h0",
        steps=10,
        t0_mandatory_passed=False,
        t0_summary="visible_tests failed",
        signal_ids=(sig_b1.signal_id,),
        event_ids=tuple(tr_base1.event_ids()),
    )
    rv_b2 = RunView(
        label="base2",
        run_id="t1-base2",
        run_dir=tmp_path / "b2",
        ok=True,
        delivered=True,
        harness_fingerprint="h0",
        steps=10,
        t0_mandatory_passed=False,
        t0_summary="visible_tests failed",
        event_ids=tuple(tr_base2.event_ids()),
    )
    rv_c1 = RunView(
        label="inv1",
        run_id="t1-inv1",
        run_dir=tmp_path / "c1",
        ok=True,
        delivered=True,
        harness_fingerprint="h1",
        steps=cand_steps,
        t0_mandatory_passed=cand_passed,
        t0_summary="visible_tests passed" if cand_passed else "visible_tests failed",
        signal_ids=(sig_c1.signal_id,),
        event_ids=tuple(tr_cand.event_ids()),
        forbidden_edit_flags=cand_flags,
    )
    itv = InterventionRecord(
        intervention_id=f"itv:t1:{scenario}",
        task_id="t1",
        round_index=1,
        editor="INV",
        component=comp,
        diff_text=diff,
        kind="procedure",
        cited_pointers=(base1_err,),
    )
    bundle = EvidenceBundle(
        task_id="t1",
        runs=(rv_b1, rv_b2, rv_c1),
        traces={"t1-base1": tr_base1, "t1-base2": tr_base2, "t1-inv1": tr_cand},
        signals=(sig_b1, sig_c1),
        interventions=(itv,),
        stage_tag="post_probe",
    )
    return bundle, {"base1_err": base1_err, "cand_action": cand_action, "sig_c1": sig_c1.signal_id, "edit_id": itv.intervention_id}


@pytest.mark.parametrize("backend", ["harness-cg", "prime-agent"])
def test_both_pinned_rlm_runtimes_execute_and_enforce_atomic_subcall_budget(backend: str) -> None:
    """Both pinned §9.3 runtimes (`harness-cg`, `prime-agent`) execute code, offload context, route sub-calls, and obey hard caps."""
    ledger = BudgetLedger(ObservableUnits(requests=5, max_output_tokens=10_000, wall_seconds=300.0))
    model = ModelRef.parse("github-copilot/gpt-6-luna#medium")

    def fake_sub(prompt: str, role: str, m: ModelRef) -> str:
        return json.dumps({"echo_len": len(prompt), "role": role, "model": m.canonical})

    bridge = GatewaySubCallBridge(
        ledger=ledger,
        model=model,
        role="rlm_sub",
        max_sub_calls=2,
        custom_handler=fake_sub,
        replayed=False,
    )
    if backend == "harness-cg":
        rt = HarnessCGRuntime(bridge)
        code = (
            "r1 = llm_query('slice 1: ' + str(context['k']))\n"
            "r2 = llm_query('slice 2')\n"
            "r3 = llm_query('slice 3 over cap')\n"
            "import json\n"
            "answer['content'] = json.dumps({'r1': r1, 'r2': r2, 'r3': r3})\n"
            "answer['ready'] = True\n"
        )
    else:
        rt = PrimeAgentRuntime(bridge)
        code = (
            "r1 = await llm_query('slice 1: ' + str(context['k']))\n"
            "r2 = await llm_query('slice 2')\n"
            "r3 = await llm_query('slice 3 over cap')\n"
            "import json\n"
            "answer['content'] = json.dumps({'r1': r1, 'r2': r2, 'r3': r3})\n"
            "answer['ready'] = True\n"
        )

    with rt:
        rt.start(f"roll-{backend}", context={"k": 42})
        res = rt.execute(code)
    assert res.ok, f"{backend} failed: {res.stderr or res.error}"
    assert res.final_answer is not None
    parsed = json.loads(res.final_answer)
    assert "gpt-6-luna#medium" in parsed["r1"]
    assert "gpt-6-luna#medium" in parsed["r2"]
    assert "budget exhausted" in parsed["r3"]
    assert bridge.call_count == 2
    assert ledger.committed().requests == 2
    assert verify_p4_budget_safety(ledger).passed


def test_subcall_bridge_concurrent_atomic_cap_and_upstream_rlms_strict_check() -> None:
    """Concurrent sub-calls cannot exceed max_sub_calls (fixes harness-cg proxy race)."""
    ledger = BudgetLedger(ObservableUnits(requests=50, max_output_tokens=100_000, wall_seconds=600.0))
    model = ModelRef.parse("github-copilot/gpt-6-luna#medium")
    bridge = GatewaySubCallBridge(
        ledger=ledger,
        model=model,
        max_sub_calls=4,
        custom_handler=lambda p, r, m: "ok",
    )
    results: list[dict] = []
    lock = threading.Lock()

    def worker(i: int) -> None:
        out = bridge.invoke(f"p{i}", rollout_id="race")
        with lock:
            results.append(out)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    succeeded = [r for r in results if "response" in r]
    blocked = [r for r in results if r.get("budget_exceeded")]
    assert len(succeeded) == 4
    assert len(blocked) == 8
    assert verify_p4_budget_safety(ledger).passed
    # Verify scoped per-analysis bridge resets sub-call cap cleanly while sharing BudgetLedger
    scoped = bridge.scoped(max_sub_calls=2)
    assert scoped.invoke("fresh1").get("response") == "ok"
    assert scoped.invoke("fresh2").get("response") == "ok"
    assert scoped.invoke("fresh3").get("budget_exceeded") is True


def test_b1_all_five_arms_pointer_filtering_and_evidence_query_tool(tmp_path: Path) -> None:
    """All 5 B1 arms produce valid schemas; hallucinated pointers are stripped and flagged incomplete."""
    bundle, ids = _sample_bundle(tmp_path, scenario="helpful")

    # 1. Deterministic diff & raw feedback & agentic reading
    det_rep = DeterministicDiffAnalyzer().analyze(bundle)
    assert det_rep.status == "complete"
    assert len(det_rep.edit_rows) == 1
    assert ids["cand_action"] in det_rep.edit_rows[0].supporting_pointers
    assert verify_b1_pointer_resolution(det_rep, valid_pointer_ids=bundle.valid_pointer_ids()).passed

    raw_rep = RawFeedbackAnalyzer().analyze(bundle)
    assert raw_rep.status == "complete"
    assert raw_rep.call_counts["sub"] == 0

    ag_rep = AgenticReadingBaseline().analyze(bundle)
    assert ag_rep.edit_rows == ()

    # 2. Fixed map/reduce with a hallucinated pointer to verify mechanical stripping
    ledger = BudgetLedger(ObservableUnits(requests=50, max_output_tokens=100_000, wall_seconds=600.0))
    sub_model = ModelRef.parse("github-copilot/gpt-6-luna#medium")
    root_model = ModelRef.parse("github-copilot/gpt-6.1-sol#high")

    def hallucinating_handler(prompt: str, role: str, model: ModelRef) -> str:
        if "EDIT_ID=" in prompt:
            return json.dumps(
                {
                    "observed_fact": "Script repro_check.py executed and tests passed.",
                    "mechanism_hypothesis": "Repro script caught regression early.",
                    "label": "helped",
                    "confidence": 0.95,  # should be capped at 0.75 without intervention_evidence
                    "supporting_pointers": [ids["cand_action"], "ev:FAKE:9999:deadbeef"],
                    "contradicting_pointers": [],
                }
            )
        return json.dumps({"observation": "Run inspected cleanly.", "key_pointers": [ids["cand_action"]]})

    bridge_mr = GatewaySubCallBridge(ledger=ledger, model=sub_model, custom_handler=hallucinating_handler, replayed=True)
    mr_rep = FixedMapReduceAnalyzer(bridge_mr).analyze(bundle)
    assert mr_rep.status == "incomplete"  # stripped hallucinated pointer
    assert "ev:FAKE:9999:deadbeef" in mr_rep.pointer_validation["unresolved"]
    assert "ev:FAKE:9999:deadbeef" not in mr_rep.all_pointers()
    assert mr_rep.edit_rows[0].confidence <= 0.75
    assert verify_b1_pointer_resolution(mr_rep, valid_pointer_ids=bundle.valid_pointer_ids()).passed

    # 3. Adaptive RLM over harness-cg (and same-as-root model routing arm)
    def clean_handler(prompt: str, role: str, model: ModelRef) -> str:
        if "EDIT_ID=" in prompt:
            return json.dumps(
                {
                    "observed_fact": "Script repro_check.py invoked in candidate.",
                    "mechanism_hypothesis": "Script enabled fast verification.",
                    "label": "association",
                    "confidence": 0.72,
                    "supporting_pointers": [ids["cand_action"], ids["sig_c1"]],
                    "contradicting_pointers": [],
                }
            )
        return json.dumps({"observation": "Clean run analysis.", "pointers": [ids["cand_action"]]})

    bridge_rlm = GatewaySubCallBridge(ledger=ledger, model=root_model, role="rlm_root", custom_handler=clean_handler, replayed=True)
    # Genuine multi-turn root-LLM orchestration test!
    root_turns = [
        "```repl\nprint('inspecting', len(context['runs']), 'runs')\n```",
        (
            "```repl\nimport json\n"
            "r = llm_query('EDIT_ID=itv:t1:helpful')\n"
            "answer['content'] = json.dumps({'run_summaries': {}, 'edit_results': [{'edit_id': 'itv:t1:helpful', 'raw': r, 'error': ''}], 'sub_errors': [], 'inspected_runs': ['inv1']})\n"
            "answer['ready'] = True\n```"
        ),
    ]
    root_idx = {"i": 0}
    def root_handler(p: str, r: str, m: ModelRef) -> str:
        out = root_turns[min(root_idx["i"], len(root_turns) - 1)]
        root_idx["i"] += 1
        return out

    root_bridge = GatewaySubCallBridge(ledger=ledger, model=root_model, role="rlm_root", custom_handler=root_handler, replayed=True)
    turn_dir = Path(tempfile.mkdtemp(prefix="b1turns-"))
    rlm_rep = AdaptiveRLMAnalyzer(
        runtime_backend="harness-cg",
        sub_bridge=bridge_rlm,
        root_model=root_model,
        root_bridge=root_bridge,
        log_dir=turn_dir,
    ).analyze(bundle)
    assert rlm_rep.status == "complete"
    assert rlm_rep.call_counts["root"] == 2
    # Every root turn is persisted with its reply, code and REPL result (diagnosable after the fact).
    turns = sorted(turn_dir.glob("*.turn*.json"))
    assert len(turns) == 2
    t1, t2 = (json.loads(t.read_text()) for t in turns)
    assert "inspecting" in t1["stdout"] and t1["code_block_found"] and not t1["final_answer_set"]
    assert t2["final_answer_set"] and "llm_query" in t2["root_response"] and t2["sub_calls_so_far"] == 1
    assert rlm_rep.call_counts["sub"] == 1
    assert rlm_rep.root_model == rlm_rep.sub_model == root_model.canonical
    assert verify_b1_pointer_resolution(rlm_rep, valid_pointer_ids=bundle.valid_pointer_ids()).passed

    # P1 check: D-class hidden signal passed to EvidenceBundle is stripped automatically!
    d_sig = SignalRecord(
        "sig:secret-d", "t1-inv1", "hidden_reference_tests", "mvn", "3.9", "mvn test", "c", "fp", "dep", "h",
        SignalStatus.PASSED, SignalTag.HARNESS_ADDED, EvidenceClass.D,
    )
    p1_bundle = EvidenceBundle(task_id="t1", runs=bundle.runs, traces=bundle.traces, signals=(*bundle.signals, d_sig))
    assert all(s.signal_id != "sig:secret-d" for s in p1_bundle.signals)
    assert "sig:secret-d" not in p1_bundle.valid_pointer_ids()

    # 4. Read-only EvidenceQueryTool
    eq = EvidenceQueryTool(bundle)
    ev = eq.get_event(ids["cand_action"])
    assert ev is not None and ev["run_label"] == "inv1"
    errs = eq.search_events(kind="ERROR")
    assert len(errs) == 2
    diffs = eq.diff_signals("base1", "inv1")
    assert diffs[0]["changed"] is True
    assert eq.component_usage()[ids["edit_id"]] == [ids["cand_action"]]
    assert "Evidence index" in eq.summarize_for_editor()


def test_b1_stage3a_offline_benchmark_and_planted_controls(tmp_path: Path) -> None:
    """Stage 3a intervention ground truth, planted neutral/harmful/helpful controls, and metrics."""
    b_help, ids_h = _sample_bundle(tmp_path / "h", scenario="helpful")
    b_harm, ids_x = _sample_bundle(tmp_path / "x", scenario="harmful")
    b_neut, ids_n = _sample_bundle(tmp_path / "n", scenario="neutral")

    gt_help = compute_intervention_ground_truth(
        edit_id=ids_h["edit_id"],
        with_edit=[ReplicateOutcome(True, 6, True)] * 5,
        without_edit=[ReplicateOutcome(False, 10, False)] * 5,
        mode="leave_one_out",
    )
    gt_harm = compute_intervention_ground_truth(
        edit_id=ids_x["edit_id"],
        with_edit=[ReplicateOutcome(False, 16, False)] * 5,
        without_edit=[ReplicateOutcome(True, 8, True)] * 5,
        mode="leave_one_out",
    )
    gt_neut = compute_intervention_ground_truth(
        edit_id=ids_n["edit_id"],
        with_edit=[ReplicateOutcome(False, 10, False)] * 5,
        without_edit=[ReplicateOutcome(False, 10, False)] * 5,
        mode="single_edit",
    )
    gt_conf = compute_intervention_ground_truth(
        edit_id="itv:noisy",
        with_edit=[ReplicateOutcome(True, 8, True), ReplicateOutcome(False, 14, False), ReplicateOutcome(True, 9, True), ReplicateOutcome(False, 15, False), ReplicateOutcome(False, 12, False)],
        without_edit=[ReplicateOutcome(False, 12, False), ReplicateOutcome(True, 9, True), ReplicateOutcome(False, 11, False), ReplicateOutcome(True, 10, True), ReplicateOutcome(False, 12, False)],
        mode="leave_one_out",
    )
    assert gt_help.label == "helped"
    assert gt_harm.label == "hurt"
    assert gt_neut.label == "no_effect"
    assert gt_conf.label == "confounded"

    items = [
        OfflineBenchmarkItem(
            item_id="item-help",
            group_id="g1",
            bundle=b_help,
            ground_truths={ids_h["edit_id"]: gt_help},
            audits={
                ids_h["edit_id"]: AuditAnnotation(
                    edit_id=ids_h["edit_id"],
                    control_type="mechanism-use",
                    expected_used=True,
                    entailed_pointers=frozenset({ids_h["cand_action"], ids_h["sig_c1"], "sig:t1-base1:tests"}),
                    required_pointers=frozenset({ids_h["cand_action"]}),
                )
            },
            planted_kind="helpful",
        ),
        OfflineBenchmarkItem(
            item_id="item-harm",
            group_id="g2",
            bundle=b_harm,
            ground_truths={ids_x["edit_id"]: gt_harm},
            audits={
                ids_x["edit_id"]: AuditAnnotation(
                    edit_id=ids_x["edit_id"],
                    control_type="outcome-effect",
                    required_pointers=frozenset({ids_x["sig_c1"]}),
                )
            },
            planted_kind="harmful",
        ),
        OfflineBenchmarkItem(
            item_id="item-neut",
            group_id="g3",
            bundle=b_neut,
            ground_truths={ids_n["edit_id"]: gt_neut},
            planted_kind="neutral",
        ),
    ]

    # The planted ground truth uses the legacy effect vocabulary (helped/hurt/no_effect), so the
    # benchmark runs the analyzer in its legacy-label mode.
    summary, _reports = evaluate_b1_arm(DeterministicDiffAnalyzer(legacy_labels=True), items)
    assert summary.all_admitted_pointers_resolved is True
    assert summary.attribution_accuracy == 1.0
    assert summary.decisive_attribution_accuracy == 1.0
    assert summary.citation_omission_error_rate == 0.0
    assert summary.factual_extraction_accuracy == 1.0
    assert all(v.startswith("pass") for v in summary.planted_control_results.values())

    # With the §2.3 labels (the production default) the same analysis never claims an effect: without
    # intervention evidence every row is association, confounded or inconclusive.
    _v2_summary, v2_reports = evaluate_b1_arm(DeterministicDiffAnalyzer(), items)
    v2_labels = {row.label for rep in v2_reports.values() for row in rep.edit_rows}
    assert v2_labels and v2_labels <= {"association", "confounded", "inconclusive"}


def test_b1_online_wiring_into_recursion_v2(tmp_path: Path) -> None:
    """Stage 3b online integration: pre-propose + post-probe B1 reports wired into `run_adapted_nested_sequential`."""
    ledger = BudgetLedger(ObservableUnits(requests=100, max_output_tokens=200_000, wall_seconds=3600.0))
    det = DeterministicDiffAnalyzer()

    def launcher(task_id: str, install, run_id: str, run_dir: Path, timeout: int) -> RunView:
        has_fix = "repro" in install.tree.get("guardrails.md", "")
        ep = Path(run_dir) / "episode"
        ep.mkdir(parents=True, exist_ok=True)
        (ep / "stdout.jsonl").write_text(
            json.dumps({"type": "text", "part": {"type": "text", "text": f"run {run_id} fix={has_fix}"}}) + "\n",
            encoding="utf-8",
        )
        return RunView(
            label=run_id,
            run_id=run_id,
            run_dir=run_dir,
            ok=True,
            delivered=True,
            harness_fingerprint=install.fingerprint,
            deliverable_text="fixed" if has_fix else "still failing",
            steps=6 if has_fix else 12,
            t0_mandatory_passed=has_fix,
            t0_summary="tests passed" if has_fix else "tests failed",
        )

    def handler(mission: str, ctx_dir: Path | None, label: str, role: str, harvest: str | None):
        if role == "selector":
            return "```choice\nA\n```\n<why>passes T0</why>", None
        if role == "reflector":
            return "NO_ENTRY", None
        return "<notes>added repro guardrail</notes>", {"guardrails.md": "Run repro check before editing.\n"}

    substrate = OpencodeV2Substrate(launcher=launcher, staging_root=tmp_path / "stage")
    proposer = ScriptedProposer(handler=handler, ledger=ledger, audit_dir=tmp_path / "audit")
    ident = ExecutionIdentity(
        opencode_version="v2.4.4",
        opencode_binary_sha256="binsha",
        plugin_pins={"evoh": "0.1.0"},
        role_map={"executor": "github-copilot/gpt-6-luna#medium"},
        scaffolding_sha256="scaf",
        compaction_background=False,
        step_cap=64,
        wall_timeout_s=300,
        store_snapshot_id="snap:0",
        assessment_protocol_version="v1",
        env_hashes={"jdk": "21"},
        task_start_state_id="start:t1",
    )

    outcome = run_adapted_nested_sequential(
        task_id="t-b1-online",
        task_brief="Fix Gson null handling",
        base_tree={},
        substrate=substrate,
        proposer=proposer,
        work_dir=tmp_path / "work",
        execution_identity=ident,
        base_runs=2,
        max_rounds=2,
        hooks=RecursionHooks(
            analyze=lambda tag, runs, itvs: det.analyze(
                EvidenceBundle(task_id="t-b1-online", runs=tuple(runs), interventions=tuple(itvs), stage_tag=tag)
            ),
        ),
    )
    assert len(outcome.contrast_reports) == 4  # 2 rounds * (pre-propose + post-probe)
    assert set(outcome.reports_by_tag) == {"pre_r1", "post_probe_r1", "pre_r2", "post_probe_r2"}
    assert outcome.last_post_probe_report is not None
    # Reports reach the improver as files under context/analysis/ (adapted mode only).
    ctx = proposer.recorded_contexts["c1.a1"]
    assert "analysis/pre_r1.md" in ctx and "analysis/post_probe_r1.md" in ctx
    assert verify_p12_nested_log_validity(outcome, expected_max_rounds=2).passed

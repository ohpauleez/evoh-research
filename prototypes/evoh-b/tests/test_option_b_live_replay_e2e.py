"""Live OpenCode v2.4.4 zero-provider-spend end-to-end test chaining B1 -> B2 -> B3 -> Option D LID.

Launches an actual private `opencode v2.4.4 serve` process with the pinned TypeScript `evoh-gateway`
plugin in `"replay"` mode and an unroutable offline provider (`http://127.0.0.1:1/v1`), confirming
zero outbound network egress while driving:
1. Stage 3 B1 `AdaptiveRLMAnalyzer` (`HarnessCGRuntime` -> `GatewaySubCallHttpShim` ->
   `GatewayClient.generate_exact` -> OpenCode v2.4.4 `http.request` `event.response` replay).
2. Stage 4 B2 `reflect_on_task` -> `LibraryConsolidator` -> `retrieve_for_arm(RETRIEVAL_CONSOLIDATION_VALUE)`.
3. Stage 5 B3 `ContextualThompsonPolicy` between-task update.
4. Option D `analyze_input_composition` over the real captured `http.request` payloads from OpenCode v2.4.4.
"""
from __future__ import annotations

import json
from pathlib import Path

from core.assignment import SplitKind
from core.b1_analyzer import AdaptiveRLMAnalyzer, EvidenceBundle
from core.b2_library import (
    LibraryArm,
    LibraryConsolidator,
    reflect_on_task,
    retrieve_for_arm,
)
from core.b3_allocator import ArmOutcome, ContextualThompsonPolicy, DecisionFeatures, NestedTaskLog
from core.config import ModelRef
from core.gateway import (
    DEFAULT_PLUGIN_DIR,
    OpenCodeGatewayService,
    make_openai_sse_replay_body,
)
from core.ledger import BudgetLedger, ObservableUnits
from core.lid_telemetry import analyze_input_composition
from core.projection import project_cli_stream
from core.records import (
    EvidenceClass,
    InterventionRecord,
    SelectionRecord,
    SignalRecord,
    SignalStatus,
    SignalTag,
)
from core.rlm_runtime import GatewaySubCallBridge
from core.store import KnowledgeStore
from core.substrate_v2 import RunView
from core.verifiers import (
    verify_b1_pointer_resolution,
    verify_p3_store_integrity,
    verify_p4_budget_safety,
    verify_p7_timescale_ordering,
)


def _offline_provider() -> dict:
    return {
        "evoh-replay": {
            "name": "Offline Replay Provider",
            "package": "@opencode/ai/providers/openai-compatible",
            "settings": {"baseURL": "http://127.0.0.1:1/v1", "apiKey": "dummy-offline"},
            "models": {"mock-model": {"modelID": "mock-model", "name": "Mock Offline"}},
        }
    }


def test_option_b_end_to_end_through_live_opencode_v244_zero_spend_replay(tmp_path: Path) -> None:
    """Full B1 -> B2 -> B3 -> LID loop executing against real `opencode v2.4.4 serve` with 0 provider spend."""
    model = ModelRef(provider_id="evoh-replay", model_id="mock-model")
    ledger = BudgetLedger(ObservableUnits(requests=50, max_output_tokens=100_000, wall_seconds=600.0))

    raw_base = (
        json.dumps({"type": "text", "part": {"text": "Running tests", "messageID": "m1"}}) + "\n"
        + json.dumps({"type": "tool_use", "part": {"tool": "shell", "callID": "c1", "state": {"status": "error", "input": {"command": "mvn test"}, "error": "NullPointerException in JsonReader"}}}) + "\n"
    ).encode("utf-8")
    raw_cand = (
        json.dumps({"type": "text", "part": {"text": "Running check script", "messageID": "m1"}}) + "\n"
        + json.dumps({"type": "tool_use", "part": {"tool": "shell", "callID": "c1", "state": {"status": "completed", "input": {"command": "python3 scripts/check_nulls.py && mvn test"}, "output": "BUILD SUCCESS"}}}) + "\n"
    ).encode("utf-8")
    tr_base = project_cli_stream(raw_base, run_id="live-b1")
    tr_cand = project_cli_stream(raw_cand, run_id="live-inv1")
    cand_action_ptr = [e.event_id for e in tr_cand.events if e.kind == "ACTION"][0]
    base_err_ptr = [e.event_id for e in tr_base.events if e.kind == "ERROR"][0]

    sig_cand = SignalRecord(
        signal_id="sig:live-inv1:tests",
        run_id="live-inv1",
        signal_kind="visible_tests",
        producer="mvn",
        producer_version="3.9",
        command="mvn test",
        config_hash="cfg",
        source_fingerprint="fp1",
        dependency_fingerprint="dep1",
        coverage="pkg",
        status=SignalStatus.PASSED,
        tag=SignalTag.PROJECT_CONFIGURED,
        evidence_class=EvidenceClass.T0,
    )
    bundle = EvidenceBundle(
        task_id="live-task-1",
        runs=(
            RunView("base1", "live-b1", tmp_path / "b1", True, True, "h0", steps=11, t0_mandatory_passed=False, t0_summary="NPE", event_ids=tuple(tr_base.event_ids())),
            RunView("inv1", "live-inv1", tmp_path / "c1", True, True, "h1", steps=6, t0_mandatory_passed=True, t0_summary="PASS", signal_ids=(sig_cand.signal_id,), event_ids=tuple(tr_cand.event_ids())),
        ),
        traces={"live-b1": tr_base, "live-inv1": tr_cand},
        signals=(sig_cand,),
        interventions=(
            InterventionRecord(
                "itv:live:1", "live-task-1", 1, "INV", "scripts/check_nulls.py",
                "+def check_nulls(): pass", "procedure", (base_err_ptr,),
            ),
        ),
        stage_tag="post_probe",
    )

    with OpenCodeGatewayService(
        workspace_dir=tmp_path / "ws",
        state_root=tmp_path / "state",
        model=model,
        plugin_path=DEFAULT_PLUGIN_DIR,
        plugin_mode="replay",
        custom_providers=_offline_provider(),
    ) as client:
        client.ledger = ledger
        # Queue 3 deterministic SSE replay replies for the 3 sub-calls (base1, inv1, edit itv:live:1)
        sse_headers = {"content-type": "text/event-stream; charset=utf-8"}
        client.register_replay(
            rule_id="b1-run-base1",
            kind="generate",
            status=200,
            headers=sse_headers,
            body=make_openai_sse_replay_body(
                json.dumps({"observation": "base1 failed with NPE in JsonReader", "pointers": [base_err_ptr]}),
                model="mock-model",
            ),
            uses=1,
        )
        client.register_replay(
            rule_id="b1-run-inv1",
            kind="generate",
            status=200,
            headers=sse_headers,
            body=make_openai_sse_replay_body(
                json.dumps({"observation": "inv1 ran check_nulls.py and passed mvn test", "pointers": [cand_action_ptr]}),
                model="mock-model",
            ),
            uses=1,
        )
        client.register_replay(
            rule_id="b1-edit-1",
            kind="generate",
            status=200,
            headers=sse_headers,
            body=make_openai_sse_replay_body(
                json.dumps(
                    {
                        "observed_fact": "Candidate invoked scripts/check_nulls.py before mvn test.",
                        "mechanism_hypothesis": "Null-check script caught JsonReader NPE early.",
                        "label": "association",
                        "confidence": 0.74,
                        "supporting_pointers": [cand_action_ptr, sig_cand.signal_id],
                        "contradicting_pointers": [],
                    }
                ),
                model="mock-model",
            ),
            uses=1,
        )

        # 1. Stage 3 B1 AdaptiveRLMAnalyzer via real HarnessCGRuntime -> GatewaySubCallHttpShim -> live OpenCode v2.4.4
        bridge = GatewaySubCallBridge(
            ledger=ledger,
            model=model,
            role="rlm_sub",
            task_id="live-task-1",
            max_sub_calls=8,
            gateway_client=client,
            replayed=True,
        )
        analyzer = AdaptiveRLMAnalyzer(
            runtime_backend="harness-cg",
            sub_bridge=bridge,
            root_model=model,
        )
        report = analyzer.analyze(bundle)
        assert report.status == "complete"
        assert report.call_counts["sub"] == 3
        assert len(report.edit_rows) == 1
        assert cand_action_ptr in report.edit_rows[0].supporting_pointers
        assert verify_b1_pointer_resolution(report, valid_pointer_ids=bundle.valid_pointer_ids()).passed

        # 4. Option D LID telemetry over the real OpenCode v2.4.4 `http.request` captures!
        captures = client.get_captures().get("captures", [])
        http_reqs = [c for c in captures if c.get("kind") == "http.request"]
        assert len(http_reqs) >= 3
        comp = analyze_input_composition(http_reqs[0])
        assert comp.total_chars > 0

    # Zero live provider spend recorded in BudgetLedger
    assert ledger.committed().requests == 0
    assert ledger.summary()["replayed_reservations"] == 3
    assert verify_p4_budget_safety(ledger).passed

    # 2. Stage 4 B2 Reflection -> Between-task Consolidation -> Value-Ranked Retrieval
    store = KnowledgeStore(tmp_path / "store", group_splits={"g-dev-live": SplitKind.DEV})
    store.register_pointer(cand_action_ptr, kind="event", evidence_class=EvidenceClass.T0)
    store.register_pointer(base_err_ptr, kind="event", evidence_class=EvidenceClass.T0)
    store.register_pointer(sig_cand.signal_id, kind="signal", evidence_class=EvidenceClass.T0)
    store.register_pointer("sig:live-dev:hidden", kind="signal", evidence_class=EvidenceClass.D)

    sel = SelectionRecord(
        "sel:live-task-1", "live-task-1", "H2-adapted", ("base1", "inv1"), ("base1", "inv1"),
        (), "inv1", "live-inv1", False, {"A": "inv1", "B": "base1"}, "passed T0", 100.0,
    )
    snap0 = store.create_snapshot(as_of_time=100.0)
    refl = reflect_on_task(
        task_id="live-task-1",
        group_id="g-dev-live",
        split=SplitKind.DEV,
        domain="java",
        task_type="bugfix",
        scope="evoh/improve/java",
        report=report,
        selection=sel,
        interventions=bundle.interventions,
        task_facts=(),
        store=store,
        snapshot=snap0,
        executor_epoch="epoch:live",
        valid_from_commit="c0",
        d_class_passed=True,
        d_class_pointer_id="sig:live-dev:hidden",
    )
    assert len(refl.candidates) == 1

    cons = LibraryConsolidator(store)
    res_cons = cons.consolidate_candidate(refl.candidates[0], record_time=105.0)
    assert res_cons.applied and res_cons.created_revision_id
    ret = retrieve_for_arm(
        store,
        arm=LibraryArm.RETRIEVAL_CONSOLIDATION_VALUE,
        query="check_nulls JsonReader",
        scope="evoh/improve/java",
        as_of_time=200.0,
        executor_epoch="epoch:live",
    )
    assert not ret.no_match and res_cons.created_revision_id in ret.selected_ids
    assert verify_p3_store_integrity(store).passed
    assert verify_p7_timescale_ordering(cons.timescale_events).passed

    # 3. Stage 5 B3 Contextual Thompson between-task update
    thompson = ContextualThompsonPolicy(lambda_cost=0.05)
    log = NestedTaskLog(
        task_id="live-task-1",
        group_id="g-dev-live",
        block_id="2025Q1",
        split=SplitKind.DEV,
        max_rounds=1,
        arm_outcomes={
            "accept": ArmOutcome("accept", -1, "live-b1", False, False, 1.0, 0.0),
            "retry": ArmOutcome("retry", 0, "live-b1", False, False, 2.1, 0.0),
            "r=1": ArmOutcome("r=1", 1, "live-inv1", True, True, 6.15, 1.0),
        },
        boundary_features={0: DecisionFeatures(0, 0.0, 0.0, 0.0, 1.0, 0.0, 1.0, 0.0, 2.1, 1.0)},
    )
    thompson.update_between_tasks(log)
    assert thompson.select_arm(log) == "r=1"
    assert verify_p7_timescale_ordering(thompson.timescale_events).passed

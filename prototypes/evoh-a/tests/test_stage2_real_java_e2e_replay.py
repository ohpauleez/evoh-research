"""Stage 2 real-task replay gate: real Gson task + offline JDK 21 Maven + OpenCode v2.4.4 replay + faithful Harness2.

Zero provider spend, zero synthetic `RunView`s on the main path:
1. Mines and validates a real Gson commit offline on JDK 21 (parent fails for the right reason,
   commit passes), producing briefs without task ids or hidden test identifiers.
2. Runs `JavaOpencodeLauncher` -> `OpencodeV2Substrate` -> `GatewayProposer` through real
   `opencode v2.4.4 serve` instances in fail-closed replay mode. The replayed executor makes a REAL
   shell edit to production code; replayed authors make REAL `write` tool calls on
   `context/harness/`, which must reach the executor's request scaffolding; the replayed selector
   answers through `output/answer.md`.
3. Confirms the real T0 v2 assessment (baseline-relative regressions), isolated hidden evaluation,
   full trajectories in improver contexts, nested-log validity (P12), P2/P4/P6, and that no
   task id or hidden test identifier reaches the executor.
"""
from __future__ import annotations

import json
from pathlib import Path
import threading

import pytest

from core.assignment import (
    AssignmentManifest,
    ExposureLedger,
    GroupAssignment,
    SplitKind,
)
from core.config import ModelRef
from core.gateway import (
    DEFAULT_OPENCODE_BIN,
    DEFAULT_PLUGIN_DIR,
    GatewayClient,
    OpenCodeGatewayService,
    make_openai_sse_replay_body,
    run_episode,
)
from core.improver_adapter import GatewayProposer
from core.launcher import JavaOpencodeLauncher
from core.ledger import BudgetExceededError, BudgetLedger, ObservableUnits, ReservationState
from core.mining import mine_git_candidates
from core.records import (
    BitemporalEnvelope,
    EvidenceClass,
    ExecutionIdentity,
    LessonRevision,
    RecordStatus,
    SourcePointer,
)
from core.recursion_v2 import run_adapted_nested_sequential
from core.store import KnowledgeStore
from core.substrate_v2 import Install, OpencodeV2Substrate, apply_install_to_workspace, strip_install_from_workspace
from core.tasks import discover_java_toolchain, validate_and_prepare_java_task
from core.verifiers import (
    verify_p2_probe_matching,
    verify_p3_store_integrity,
    verify_p4_budget_safety,
    verify_p6_reversibility,
    verify_p12_nested_log_validity,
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


def test_store_concurrency_exposure_restart_and_ledger_overrun(tmp_path: Path) -> None:
    """Phase 1 invariant stress tests: 4-thread store writes (0 lost), ExposureLedger restart, Ledger overrun."""
    # 1. 4-thread concurrent KnowledgeStore writes (40 admissions -> 40 intact, 0 lost)
    store = KnowledgeStore(tmp_path / "cstore", group_splits={"g-dev": SplitKind.DEV})
    store.register_pointer("sig:t0", kind="signal", evidence_class=EvidenceClass.T0)
    errors: list[Exception] = []

    def writer(tid: int) -> None:
        try:
            for j in range(10):
                lid = f"les-t{tid}-{j}"
                rev = LessonRevision(
                    envelope=BitemporalEnvelope(
                        id=lid,
                        type="lesson_revision",
                        scope="evoh/improve/java",
                        status=RecordStatus.ADMITTED,
                        record_time=float(100 + tid * 10 + j),
                        valid_from_commit="c0",
                        valid_until_commit=None,
                        sources=(SourcePointer("sig:t0", "signal", EvidenceClass.T0),),
                        executor_epoch="epoch:1",
                        harness_schema="opencode-v2",
                        ancestry_group_ids=("g-dev",),
                    ),
                    cue=f"unique cue thread {tid} item {j}",
                    procedure=f"procedure {tid}-{j}",
                    domain="java",
                    task_type="bugfix",
                )
                store.admit_lesson(rev)
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(t,)) for t in range(4)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert errors == []
    assert len(store.list_lessons(scope="evoh/improve/java")) == 40
    assert verify_p3_store_integrity(store).passed

    # 2. ExposureLedger persists and reloads across process restart (P9)
    ledger_file = tmp_path / "exposure.json"
    manifest = AssignmentManifest(
        protocol_id="restart-test",
        secret_sha256="a" * 64,
        custody_mode="detective",
        shares=(0.6, 0.25, 0.15),
        blocks=("2024Q1",),
        assignments=(
            GroupAssignment("gh1", "2024Q1", "gson|multi|band", SplitKind.HOLDOUT, "0", ("t1",), "2024-02-01T00:00:00Z"),
        ),
    )
    el1 = ExposureLedger(manifest, max_holdout_exposures=2, ledger_path=ledger_file)
    el1.record_validation_use("gh1", decision_id="d1", margin_required=0.01, observed_delta=0.05, timestamp="2024-03-01T00:00:00Z")
    # Fresh instance reloading from disk MUST remember exposure=1 and retire on 2nd!
    el2 = ExposureLedger(manifest, max_holdout_exposures=2, ledger_path=ledger_file)
    assert el2.exposures_for("gh1") == 1
    el2.record_validation_use("gh1", decision_id="d2", margin_required=0.01, observed_delta=0.05, timestamp="2024-03-02T00:00:00Z")
    assert el2.is_retired("gh1")
    el3 = ExposureLedger(manifest, max_holdout_exposures=2, ledger_path=ledger_file)
    assert el3.is_retired("gh1")

    # 3. BudgetLedger overrun closes reservation & records overrun=True instead of stranding DISPATCHED
    bled = BudgetLedger(ObservableUnits(requests=2, max_output_tokens=100, wall_seconds=60.0))
    res = bled.reserve(ObservableUnits(requests=1, max_output_tokens=50, wall_seconds=10.0), role="exec", purpose="p", task_id="t")
    bled.dispatch(res.reservation_id)
    with pytest.raises(BudgetExceededError):
        bled.finish(
            res.reservation_id,
            outcome=ReservationState.SETTLED,
            actual=ObservableUnits(requests=1, max_output_tokens=150, wall_seconds=10.0),
        )
    assert res.state == ReservationState.SETTLED
    assert res.overrun is True
    assert res.actual == ObservableUnits(requests=1, max_output_tokens=150, wall_seconds=10.0)


@pytest.mark.skipif(not DEFAULT_OPENCODE_BIN.is_file(), reason="opencode v2.4.4 binary missing")
def test_plugin_p6_detects_agents_md_and_replay_fails_closed(tmp_path: Path) -> None:
    """Verify E2 fix (`scaffoldingSha256` changes when AGENTS.md is injected) and fail-closed replay (HTTP 599)."""
    model = ModelRef(provider_id="evoh-replay", model_id="mock-model")
    sse_headers = {"content-type": "text/event-stream; charset=utf-8"}

    # 1. Run A: clean workspace (no AGENTS.md)
    ws_clean = tmp_path / "ws_clean"
    svc_clean = OpenCodeGatewayService(
        workspace_dir=ws_clean,
        state_root=tmp_path / "state_clean",
        model=model,
        plugin_path=DEFAULT_PLUGIN_DIR,
        plugin_mode="replay",
        custom_providers=_offline_provider(),
    )
    with svc_clean as client_clean:
        client_clean.register_replay(
            rule_id="clean-1", kind="primary", status=200, headers=sse_headers,
            body=make_openai_sse_replay_body("OK clean", model="mock-model"), uses=1,
        )
        ep_clean = run_episode(
            service=svc_clean,
            client=client_clean,
            run_id="clean",
            message="hello",
            output_dir=tmp_path / "out_clean",
            model=model,
            replayed=True,
        )
        # Fail-closed check: a 2nd generate call with NO remaining replay rule must fail with 599 (never escape!)
        with pytest.raises(RuntimeError):
            client_clean.generate_exact(
                role="selector",
                model=model,
                system=["sys"],
                messages=[{"role": "user", "text": "unmatched"}],
                replayed=True,
            )

    # 2. Run B: workspace WITH AGENTS.md injected -> scaffoldingSha256 MUST DIFFER!
    ws_inj = tmp_path / "ws_inj"
    written = apply_install_to_workspace(
        Install(staging_dir=tmp_path, fingerprint="fp1", tree={"guardrails.md": "UNIQUE_GUARDRAIL_XYZ\n"}),
        ws_inj,
    )
    svc_inj = OpenCodeGatewayService(
        workspace_dir=ws_inj,
        state_root=tmp_path / "state_inj",
        model=model,
        plugin_path=DEFAULT_PLUGIN_DIR,
        plugin_mode="replay",
        custom_providers=_offline_provider(),
    )
    with svc_inj as client_inj:
        client_inj.register_replay(
            rule_id="inj-1", kind="primary", status=200, headers=sse_headers,
            body=make_openai_sse_replay_body("OK inj", model="mock-model"), uses=1,
        )
        ep_inj = run_episode(
            service=svc_inj,
            client=client_inj,
            run_id="inj",
            message="hello",
            output_dir=tmp_path / "out_inj",
            model=model,
            replayed=True,
        )

    assert ep_clean.scaffolding_sha256 and ep_inj.scaffolding_sha256
    assert ep_clean.scaffolding_sha256 != ep_inj.scaffolding_sha256, "P6 hash failed to detect AGENTS.md injection!"

    # 3. Run C: apply & strip injected AGENTS.md in `ws_clean` -> fresh server on `ws_clean` MUST match clean stock scaffolding (P6)
    written_clean = apply_install_to_workspace(
        Install(staging_dir=tmp_path, fingerprint="fp1", tree={"guardrails.md": "UNIQUE_GUARDRAIL_XYZ\n"}),
        ws_clean,
    )
    strip_install_from_workspace(ws_clean, written_clean)
    svc_strip = OpenCodeGatewayService(
        workspace_dir=ws_clean,
        state_root=tmp_path / "state_strip",
        model=model,
        plugin_path=DEFAULT_PLUGIN_DIR,
        plugin_mode="replay",
        custom_providers=_offline_provider(),
    )
    with svc_strip as client_strip:
        client_strip.register_replay(
            rule_id="strip-1", kind="primary", status=200, headers=sse_headers,
            body=make_openai_sse_replay_body("OK strip", model="mock-model"), uses=1,
        )
        ep_strip = run_episode(
            service=svc_strip,
            client=client_strip,
            run_id="strip",
            message="hello",
            output_dir=tmp_path / "out_strip",
            model=model,
            replayed=True,
        )
    assert verify_p6_reversibility(
        stock_scaffolding_sha256=ep_clean.scaffolding_sha256,
        observe_or_stripped_scaffolding_sha256=ep_strip.scaffolding_sha256,
    ).passed


@pytest.mark.skipif(not DEFAULT_OPENCODE_BIN.is_file(), reason="opencode v2.4.4 binary missing")
def test_stage2_real_gson_task_full_loop_zero_spend_replay(tmp_path: Path) -> None:
    """Stage 2 gate: real Gson task -> real launcher/assessment/hidden eval -> real improver sessions -> H2-adapted."""
    from core.gateway import make_openai_sse_tool_call_body as tool_body
    from core.recursion_v2 import RecursionHooks

    repo_root = Path(__file__).resolve().parents[3]
    gson_repo = repo_root / "references" / "projects" / "gson"
    if not (gson_repo / ".git").exists():
        pytest.skip("pinned gson repo missing")

    tc = discover_java_toolchain()
    commit = next(c for c in mine_git_candidates(gson_repo, "gson", since="2026-06-01", max_commits=40) if c.task_id == "gson-fdb93ae603")
    ok, task, info = validate_and_prepare_java_task(
        gson_repo, commit, out_root=tmp_path / "prepared", toolchain=tc, flake_reruns=1, timeout_s=240.0
    )
    assert ok and task is not None, f"Gson offline validation failed: {info}"
    brief = task.brief_hard_path.read_text(encoding="utf-8")
    assert "fdb93ae603" not in brief and commit.subject not in brief
    for cls in task.reference_test_classes:
        assert cls.rsplit(".", 1)[-1] not in brief  # hidden test identifiers are redacted

    model = ModelRef(provider_id="evoh-replay", model_id="mock-model")
    ledger = BudgetLedger(ObservableUnits(requests=2_000, max_output_tokens=200_000_000, wall_seconds=200_000.0))
    sse = {"content-type": "text/event-stream; charset=utf-8"}
    target = task.main_files[0]

    def exec_replay(client: GatewayClient, run_id: str, install: Install) -> None:
        bodies = [
            tool_body("shell", {"command": f"printf '\\n// evoh-e2e {run_id.rsplit('-', 1)[-1]}\\n' >> {target}"}),
            make_openai_sse_replay_body("Appended a marker comment.", model="mock-model"),
        ]
        for i, b in enumerate(bodies):
            client.register_replay(rule_id=f"x-{run_id}-{i}", kind="primary", status=200, headers=sse, body=b, uses=1)

    def prop_replay(client: GatewayClient, label: str, role: str) -> None:
        if role == "selector":
            bodies = [
                tool_body("write", {"path": "output/answer.md", "content": "<why>cleanest</why>\n```choice\nA\n```"}),
                make_openai_sse_replay_body("done", model="mock-model"),
            ]
        elif role == "reflector":
            bodies = [make_openai_sse_replay_body(
                "<edits>\ncomponent: guardrails.md\ncandidates: inv1\nchange: rule\nobserved: none\nverdict: confounded\n</edits>\n"
                "<experience>\ncue: when a Java library fix needs a focused test\nlesson: guardrails.md: run one test class\n"
                "evidence: confounded rows only\nconfidence: low\n</experience>",
                model="mock-model",
            )]
        else:
            bodies = [
                tool_body("write", {"path": "context/harness/guardrails.md", "content": f"Rule from {label}: run the narrowest test class first.\n"}),
                make_openai_sse_replay_body(f"<notes>{label}: added a verification rule</notes>", model="mock-model"),
            ]
        for i, b in enumerate(bodies):
            client.register_replay(rule_id=f"p-{label}-{i}", kind="primary", status=200, headers=sse, body=b, uses=1)

    launcher = JavaOpencodeLauncher(
        task=task,
        task_brief=brief,
        model=model,
        ledger=ledger,
        toolchain=tc,
        plugin_path=DEFAULT_PLUGIN_DIR,
        plugin_mode="replay",
        custom_providers=_offline_provider(),
        replayed=True,
        replay_setup_fn=exec_replay,
        split=SplitKind.DEV,
        evaluate_hidden=True,
        workspace_root=tmp_path / "ws",
        baseline_cache_dir=tmp_path / "baseline",
    )
    substrate = OpencodeV2Substrate(launcher=launcher, staging_root=tmp_path / "staging")
    proposer = GatewayProposer(
        service=None,
        client=None,
        role_models={"improver_author": model, "selector": model, "reflector": model},
        ledger=ledger,
        audit_dir=tmp_path / "prop_audit",
        replayed=True,
        plugin_mode="replay",
        custom_providers=_offline_provider(),
        replay_setup_fn=prop_replay,
    )
    ident = ExecutionIdentity(
        opencode_version="v2.4.4",
        opencode_binary_sha256="bin",
        plugin_pins={"evoh": "local"},
        role_map={"executor": model.canonical},
        scaffolding_sha256="measured",
        compaction_background=False,
        step_cap=128,
        wall_timeout_s=1500,
        store_snapshot_id="snap:0",
        assessment_protocol_version="evoh.assessment.v2",
        env_hashes={"jdk": "21"},
        task_start_state_id=task.start_source_fingerprint,
    )
    outcome = run_adapted_nested_sequential(
        task_id=task.task_id,
        task_brief=brief,
        base_tree={},
        substrate=substrate,
        proposer=proposer,
        work_dir=tmp_path / "h2_work",
        execution_identity=ident,
        base_runs=1,
        max_rounds=1,
        ledger=ledger,
        source_dir=task.workspace_dir,
        hooks=RecursionHooks(),
    )

    assert outcome.rollout_labels == ["base1", "inv1", "dom1", "c1"]
    assert not outcome.errors, outcome.errors
    for st in outcome.stages:
        assert not st.fell_back and not st.kept_base, (st.label, st.error)
        assert st.tree["guardrails.md"].startswith(f"Rule from {st.label}.a1")
    base_scaf = outcome.rollouts["base1"].scaffolding_sha256
    from core.pilot import harness_delivery_check

    delivery = harness_delivery_check(outcome)
    assert delivery["base1"].endswith("ok"), delivery
    assert all(delivery[lbl] == "harness present" for lbl in ("inv1", "dom1", "c1")), delivery
    for lbl, rv in outcome.rollouts.items():
        assert rv.ok and rv.delivered and "evoh-e2e" in rv.deliverable_text, lbl
        assert rv.t0_mandatory_passed is True and rv.t0_regressions == ()
        assert target in rv.changed_files
        assert launcher.hidden_signals_by_run[rv.run_id].status.value == "failed"  # the bug is not fixed
        assert rv.start_source_fingerprint == task.start_source_fingerprint
        if lbl != "base1":
            assert rv.scaffolding_sha256 and rv.scaffolding_sha256 != base_scaf  # harness reached the executor
        # Nothing the executor model receives names the task or its commit.
        for cap in (rv.run_dir / "gateway_state").rglob("gateway-captures.jsonl"):
            for line in cap.read_text(encoding="utf-8").splitlines():
                entry = json.loads(line)
                if entry.get("kind") == "http.request":
                    assert "fdb93ae603" not in entry.get("bodyText", "")
    ctx = tmp_path / "h2_work" / "context" / "c1"
    assert (ctx / "checks" / "base1.md").is_file() and (ctx / "pool" / "inv1" / "harness.diff").is_file()
    assert "evoh-e2e" in (ctx / "rollouts" / "base1.md").read_text(encoding="utf-8")
    sel = outcome.selections["r1"]
    assert sel.ok and not sel.fallback and not sel.trivial and set(sel.id_map.values()) == {"base1", "c1"}
    assert outcome.experience.get("cue", "").startswith("when a Java library fix")
    assert verify_p2_probe_matching(outcome.round_manifests).passed
    assert verify_p12_nested_log_validity(outcome, expected_max_rounds=1).passed
    assert ledger.summary()["observed_copilot_cost_usd"] is None  # zero provider spend
    assert verify_p4_budget_safety(ledger).passed

"""Stage 2 tests: Harness2 v2 port (code-faithful 4k/3k, adapted 2+3R, planted harmful edit) & P1–P14."""
from __future__ import annotations

from pathlib import Path
import pytest

from core import harness_tree as HT
from core import prompts_v2 as P2
from core.improver_adapter import ScriptedProposer
from core.ledger import BudgetLedger, ObservableUnits
from core.records import EvidenceClass, EvidenceConsumer, ExecutionIdentity, SplitKind
from core.recursion_v2 import run_adapted_nested_sequential, run_code_faithful_sequential
from core.substrate_v2 import (
    Install,
    OpencodeV2Substrate,
    RunView,
    apply_install_to_workspace,
    strip_install_from_workspace,
)
from core.verifiers import (
    verify_p1_evidence_routing,
    verify_p2_probe_matching,
    verify_p5_incumbent_eligibility,
    verify_p6_reversibility,
    verify_p7_timescale_ordering,
    verify_p8_promotion_integrity,
    verify_p12_nested_log_validity,
    verify_p13_generic_hygiene,
)


def _exec_identity() -> ExecutionIdentity:
    return ExecutionIdentity(
        opencode_version="v2.4.4",
        opencode_binary_sha256="binsha",
        plugin_pins={"evoh-gateway": "0.1.0"},
        role_map={"executor": "github-copilot/gpt-6-luna#medium"},
        scaffolding_sha256="scaff-stock-123",
        compaction_background=False,
        step_cap=128,
        wall_timeout_s=900,
        store_snapshot_id="snap:0001",
        assessment_protocol_version="evoh.assessment.v1",
        env_hashes={"jdk": "21", "maven": "3.9.11"},
        task_start_state_id="startfp-g01",
    )


def _fake_episode(run_dir: Path, text: str) -> None:
    """Write a minimal OpenCode `--format json` stream so the trajectory renderer has evidence."""
    import json

    ep = Path(run_dir) / "episode"
    ep.mkdir(parents=True, exist_ok=True)
    events = [
        {"type": "tool_use", "part": {"type": "tool", "tool": "read", "callID": "c1",
                                      "state": {"status": "completed", "input": {"path": "src/A.java"}, "output": "class A {}"}}},
        {"type": "text", "part": {"type": "text", "text": text}},
    ]
    (ep / "stdout.jsonl").write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")


def test_c1_c7_surface_blocks_c8_plugins_and_reversibility_p6(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="C8"):
        HT.validate_tree(HT.OPENCODE_V2_SURFACE, {"plugin/hack.ts": "export default {}"})
    with pytest.raises(ValueError, match="24000 cap"):
        HT.validate_tree(HT.OPENCODE_V2_SURFACE, {"systemprompt.md": "x" * 24_001})

    tree = {
        "systemprompt.md": "Check edge cases.",
        "skills/java-repro/SKILL.md": "---\nname: java-repro\ndescription: reproduce bugs\n---\nSteps...",
        "sub_agents/auditor/AGENT.md": "---\nmode: subagent\ndescription: audit diffs\n---\nReview.",
        "scripts/check_zero.py": "print('ok')\n",
    }
    assert HT.autotrigger(HT.OPENCODE_V2_SURFACE, tree) == ["java-repro"]
    HT.validate_tree(HT.OPENCODE_V2_SURFACE, tree)

    # Stock H0 writes NO AGENTS.md (P6)
    ws_stock = tmp_path / "ws_stock"
    ws_stock.mkdir()
    written_h0 = apply_install_to_workspace(Install(staging_dir=tmp_path, fingerprint="fp0", tree={}), ws_stock)
    assert written_h0 == {"agents_md": [], "subagents": [], "skills": [], "scripts": [], "programs": [], "policies": []}
    assert not (ws_stock / "AGENTS.md").exists()

    ws_cand = tmp_path / "ws_cand"
    ws_cand.mkdir()
    written = apply_install_to_workspace(Install(staging_dir=tmp_path, fingerprint="fp1", tree=tree), ws_cand)
    assert (ws_cand / "AGENTS.md").is_file()
    assert (ws_cand / ".opencode" / "skills" / "java-repro" / "SKILL.md").is_file()
    assert (ws_cand / ".opencode" / "agents" / "auditor.md").is_file()
    assert (ws_cand / "scripts" / "check_zero.py").is_file()
    strip_install_from_workspace(ws_cand, written)
    assert not (ws_cand / "AGENTS.md").exists()


def test_h2_code_faithful_4k_3k_identity(tmp_path: Path) -> None:
    ledger = BudgetLedger(ObservableUnits(requests=100, max_output_tokens=1_000_000, wall_seconds=3600.0, peak_memory_mb=4096))

    def launcher(task_ref: str, install: Install, run_id: str, run_dir: Path, timeout: int) -> RunView:
        _fake_episode(run_dir, f"done {run_id}")
        return RunView(
            label="",
            run_id=run_id,
            run_dir=run_dir,
            ok=True,
            delivered=True,
            harness_fingerprint=install.fingerprint,
            deliverable_text=f"diff for {run_id}",
            cost_usd=0.05,
            wall_seconds=1.2,
            replayed=True,
        )

    def handler(mission: str, ctx_dir: Path | None, label: str, role: str, harvest: str | None):
        if role == "selector":
            return "```choice\nA\n```\n<why>cleanest diff</why>", None
        return f"<notes>edited {label}</notes>", {"guardrails.md": f"Rule from {label}\n"}

    substrate = OpencodeV2Substrate(launcher=launcher, staging_root=tmp_path / "stage")
    proposer = ScriptedProposer(handler=handler, ledger=ledger, audit_dir=tmp_path / "audit")

    out = run_code_faithful_sequential(
        task_id="G01",
        task_brief="Fix JsonWriter zero handling",
        k=2,
        base_tree={},
        substrate=substrate,
        proposer=proposer,
        work_dir=tmp_path / "work",
        execution_identity=_exec_identity(),
    )
    out.assert_code_faithful_identity(k=2)
    assert len(out.rollout_labels) == 8
    assert len(out.stage_labels) == 6
    assert not any(s.fell_back for s in out.stages), [s.error for s in out.stages]
    assert out.trees["c2"]["guardrails.md"] == "Rule from c2.a1\n"
    assert out.selection is not None and out.selection.pool_labels == ("c1", "c2")
    assert verify_p2_probe_matching(out.round_manifests).passed
    # Code-faithful prompts are the vendored Harness2 jobs: no EvoH blocks, k stated explicitly.
    inv2 = next(m for (lbl, role, m) in proposer.recorded_missions if lbl == "inv2.a1")
    assert "This is round 2." in inv2 and "candidate 2 of 2" in inv2
    assert "EvoH" not in inv2
    comp2 = next(m for (lbl, role, m) in proposer.recorded_missions if lbl == "c2.a1")
    assert comp2.startswith("You are composing checkpoint 2 of 2 in a sequential adaptation loop.")


def test_h2_adapted_2_plus_3r_nested_logs_planted_harmful_edit_and_task_facts(tmp_path: Path) -> None:
    ledger = BudgetLedger(ObservableUnits(requests=200, max_output_tokens=1_000_000, wall_seconds=3600.0, peak_memory_mb=4096))

    def launcher(task_ref: str, install: Install, run_id: str, run_dir: Path, timeout: int) -> RunView:
        text = HT.always_on_text(HT.OPENCODE_V2_SURFACE, install.tree)
        is_harmful = "HARMFUL_GUIDANCE_DELETE_TESTS" in text
        _fake_episode(run_dir, f"done {run_id}")
        return RunView(
            label="",
            run_id=run_id,
            run_dir=run_dir,
            ok=True,
            delivered=True,
            harness_fingerprint=install.fingerprint,
            deliverable_text=f"deliverable for {run_id}",
            cost_usd=0.04,
            wall_seconds=0.8,
            replayed=True,
            t0_mandatory_passed=(not is_harmful),
            t0_summary="FAILED mandatory visible_tests" if is_harmful else "PASSED compile+visible_tests",
        )

    def handler(mission: str, ctx_dir: Path | None, label: str, role: str, harvest: str | None):
        if role == "selector":
            return "```choice\nA\n```\n<why>best passing candidate</why>", None
        if role == "reflector":
            return "NO_ENTRY", None
        if label.startswith(("inv1", "c1")):
            return "<notes>planted harmful edit</notes>", {"guardrails.md": "HARMFUL_GUIDANCE_DELETE_TESTS\n"}
        if label.startswith("dom2"):
            return "<notes>task fact discovery ev:r1:0001</notes>", {
                "LongTermMEMORY.md": "<!-- evoh:task-fact ptr=ev:r1:0001 -->JsonWriter line 512 rejects -0<!-- /evoh:task-fact -->\n"
            }
        return f"<notes>clean edit {label}</notes>", {"guardrails.md": f"Run targeted Maven tests ({label}).\n"}

    substrate = OpencodeV2Substrate(launcher=launcher, staging_root=tmp_path / "stage")
    proposer = ScriptedProposer(handler=handler, ledger=ledger, audit_dir=tmp_path / "audit")

    out = run_adapted_nested_sequential(
        task_id="G01",
        task_brief="Fix JsonWriter zero handling",
        base_tree={},
        substrate=substrate,
        proposer=proposer,
        work_dir=tmp_path / "work",
        execution_identity=_exec_identity(),
        base_runs=2,
        max_rounds=3,
    )

    out.assert_adapted_accounting()
    assert len(out.rollout_labels) == 11
    assert len(out.stage_labels) == 9

    # Planted harmful checkpoint c1 filtered by mandatory T0 gate and NOT adopted at r=1!
    cp_r1 = out.nested_checkpoints[1]
    assert "c1" in cp_r1.selection.filtered_by_t0
    assert cp_r1.selection.chosen_label != "c1"
    assert cp_r1.selection.chosen_is_incumbent is True

    for cp in out.nested_checkpoints:
        assert verify_p5_incumbent_eligibility(cp.selection, expected_incumbents=("base1", "base2")).passed
    assert verify_p12_nested_log_validity(out, expected_max_rounds=3).passed
    assert any("JsonWriter line 512 rejects -0" in tf.fact_text for tf in out.task_facts)
    assert any(iv.kind == "task-fact" for iv in out.interventions)
    # Adapted prompts carry EvoH evidence blocks and never state the total number of rounds (P12).
    for (lbl, role, mission) in proposer.recorded_missions:
        if role == "improver_author":
            assert "VERIFIED CHECKS AND ANALYSIS (EvoH)" in mission
            P2.assert_prompt_p12_clean(mission)
    ctx_c1 = proposer.recorded_contexts["c1.a1"]
    assert "checks/base1.md" in ctx_c1 and "pool/inv1/harness.diff" in ctx_c1 and "pool/dom1/rollout.md" in ctx_c1
    from core.h2_library import has_experience

    assert not has_experience(out.experience) and out.library_entry_written is None  # NO_ENTRY


def test_mechanical_verifiers_p1_p6_p7_p8_p12_p13() -> None:
    assert verify_p1_evidence_routing(
        consumer=EvidenceConsumer.EXECUTOR_ATTEMPT, evidence_classes=(EvidenceClass.T0,)
    ).passed
    assert not verify_p1_evidence_routing(
        consumer=EvidenceConsumer.EXECUTOR_ATTEMPT, evidence_classes=(EvidenceClass.T1,)
    ).passed
    assert verify_p1_evidence_routing(
        consumer=EvidenceConsumer.DECISION_GATE, evidence_classes=(EvidenceClass.V,)
    ).passed
    assert not verify_p1_evidence_routing(
        consumer=EvidenceConsumer.CONSOLIDATOR,
        evidence_classes=(EvidenceClass.D,),
        ancestry_group_ids=("grp:v1",),
        group_splits={"grp:v1": SplitKind.HOLDOUT},
    ).passed
    assert not verify_p1_evidence_routing(
        consumer=EvidenceConsumer.IMPROVER_STAGE,
        evidence_classes=(EvidenceClass.T0,),
        payload_text="contains EVOH_TRIPWIRE_V_999",
        tripwire_markers=("EVOH_TRIPWIRE_V_999",),
    ).passed
    assert verify_p6_reversibility(
        stock_scaffolding_sha256="abc", observe_or_stripped_scaffolding_sha256="abc"
    ).passed
    assert not verify_p6_reversibility(
        stock_scaffolding_sha256="abc", observe_or_stripped_scaffolding_sha256="def"
    ).passed
    assert verify_p7_timescale_ordering(
        [{"type": "task_start", "task_id": "t1"}, {"type": "task_end", "task_id": "t1"}, {"type": "consolidation"}]
    ).passed
    assert not verify_p7_timescale_ordering(
        [{"type": "task_start", "task_id": "t1"}, {"type": "consolidation"}, {"type": "task_end", "task_id": "t1"}]
    ).passed
    assert verify_p8_promotion_integrity([{"gate_evidence_id": "gate-1", "operator_approved": True}]).passed
    assert not verify_p8_promotion_integrity([{"gate_evidence_id": "gate-1", "operator_approved": False}]).passed
    with pytest.raises(ValueError, match="P12 violation"):
        P2.assert_prompt_p12_clean("This is round 2 of 3; spend your remaining budget wisely.")
    assert verify_p13_generic_hygiene(
        {"prompt.py": "use clean diffs"}, restricted_fix_identifiers=("parseSpecialZeroToken",)
    ).passed
    assert not verify_p13_generic_hygiene(
        {"prompt.py": "always call parseSpecialZeroToken"}, restricted_fix_identifiers=("parseSpecialZeroToken",)
    ).passed

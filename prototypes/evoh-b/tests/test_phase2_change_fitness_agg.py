"""Phase 2 L1 & L3 tests: deterministic change model, Fitness v2, probe dominance, and faithful agg port."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from core.change_model import (
    build_agree_disagree_table,
    build_change_model,
    find_first_divergence,
    locate_entry_points_in_source,
)
from core.fitness import (
    ConditionedTestResult,
    FeatureValue,
    FitnessReport,
    FitnessVersion,
    GateResult,
    aggregate_conditioned_tests,
    fit_fitness_v2_on_registry,
    probe_dominance_filter,
    score_candidate_conservative,
    select_with_fitness_v2,
)
from core.improver_adapter import ProposerReply
from core.projection import ProjectedTrace, TraceEvent
from core.records import ExecutionIdentity
from core.recursion_v2 import (
    H2_FAITHFUL_ARM_NAME,
    H2_FAITHFUL_DEVIATION_MANIFEST,
    RecursionHooks,
    assert_code_faithful_config,
    run_code_faithful_parallel,
    run_code_faithful_sequential,
)
from core.registry import REPO_ROOT, build_default_registry
from core.substrate_v2 import Install, OpencodeV2Substrate, RunView


class _MockProposer:
    """Zero-spend deterministic proposer writing small valid harness edits for L1 agg/seq tests."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def call(
        self,
        mission: str,
        context_dir: Path | None,
        label: str,
        *,
        role: str = "improver_author",
        harvest: str | None = None,
        timeout: int = 3600,
        task_id: str = "adhoc",
        round_index: int | None = None,
        read_only_workspace: bool = False,
    ) -> ProposerReply:
        self.calls.append(label)
        if role == "selector" or "```choice" in mission:
            return ProposerReply(label=label, text="<why>Pick A.</why>\n```choice\nA\n```", ok=True, replayed=True)
        if role == "reflector" or "<experience>" in mission:
            return ProposerReply(label=label, text="<experience>NO_ENTRY</experience>", ok=True, replayed=True)
        hdir = (context_dir / "harness") if context_dir is not None else None
        if hdir is not None and harvest:
            hdir.mkdir(parents=True, exist_ok=True)
            (hdir / "systemprompt.md").write_text(f"# Harness edit from {label}\n", encoding="utf-8")
        return ProposerReply(
            label=label,
            text=f"<notes>Updated systemprompt for {label}.</notes>",
            ok=True,
            replayed=True,
            harvested_dir=hdir,
        )


def _mock_substrate(tmp_path: Path) -> OpencodeV2Substrate:
    def _launch(task_ref: str, install: Install, run_id: str, run_dir: Path, timeout: int) -> RunView:
        run_dir.mkdir(parents=True, exist_ok=True)
        diff = f"diff --git a/Foo.java b/Foo.java\n--- a/Foo.java\n+++ b/Foo.java\n@@ -1 +1 @@\n-old\n+new_{run_id}\n"
        (run_dir / "deliverable.diff").write_text(diff, encoding="utf-8")
        traj = run_dir / "trajectory.md"
        traj.write_text(f"# Trajectory for {run_id}\n<ev:{run_id}:1:aaa> ACTION edit Foo.java\n", encoding="utf-8")
        return RunView(
            label=run_id,
            run_id=run_id,
            run_dir=run_dir,
            ok=True,
            delivered=True,
            harness_fingerprint=install.fingerprint,
            deliverable_text=diff,
            t0_mandatory_passed=True,
            start_source_fingerprint="start-fp-1",
            scaffolding_sha256="scaff-1",
            trajectory_path=traj,
        )

    return OpencodeV2Substrate(launcher=_launch, staging_root=tmp_path / "staging")


def _dummy_ident() -> ExecutionIdentity:
    return ExecutionIdentity(
        opencode_version="v2.4.4",
        opencode_binary_sha256="binsha",
        plugin_pins={},
        role_map={"improver_author": "opus", "selector": "opus", "reflector": "opus"},
        scaffolding_sha256="scaff-1",
        compaction_background=False,
        step_cap=0,
        wall_timeout_s=2400,
        store_snapshot_id="snap-0",
        assessment_protocol_version="v2",
        env_hashes={"jdk": "21"},
        task_start_state_id="start-fp-1",
    )


def test_phase2_l1_agg_k1_equals_seq_and_agg_k2_accounting(tmp_path: Path) -> None:
    sub = _mock_substrate(tmp_path)
    ident = _dummy_ident()

    out_seq = run_code_faithful_sequential(
        task_id="t1",
        task_brief="Fix foo.",
        k=1,
        base_tree={},
        substrate=sub,
        proposer=_MockProposer(),
        work_dir=tmp_path / "seq1",
        execution_identity=ident,
    )
    out_agg1 = run_code_faithful_parallel(
        task_id="t1",
        task_brief="Fix foo.",
        k=1,
        base_tree={},
        substrate=sub,
        proposer=_MockProposer(),
        work_dir=tmp_path / "agg1",
        execution_identity=ident,
    )
    assert len(out_agg1.rollout_labels) == len(out_seq.rollout_labels) == 4
    assert len(out_agg1.stage_labels) == len(out_seq.stage_labels) == 3
    assert len(out_agg1.finals) == len(out_seq.finals) == 1
    assert out_agg1.mode == out_seq.mode == "H2-code-faithful"
    assert out_agg1.schedule == "agg" and out_seq.schedule == "seq"
    assert out_agg1.deviation_manifest["arm_name"] == out_seq.deviation_manifest["arm_name"] == H2_FAITHFUL_ARM_NAME
    assert (tmp_path / "agg1" / "verifier_report.json").is_file()

    # k=2 smoke on mock provider: exact 4k=8 rollouts, 3k=6 stages, 2 finals, diversity computed
    out_agg2 = run_code_faithful_parallel(
        task_id="t2",
        task_brief="Fix bar.",
        k=2,
        base_tree={},
        substrate=sub,
        proposer=_MockProposer(),
        work_dir=tmp_path / "agg2",
        execution_identity=ident,
    )
    assert len(out_agg2.rollout_labels) == 8
    assert len(out_agg2.stage_labels) == 6
    assert out_agg2.finals == ["agg1", "agg2"]
    assert out_agg2.similarity["n"] == 2
    assert out_agg2.similarity["n_distinct"] == 2, f"stages={[(s.label, s.fell_back, s.error, s.tree) for s in out_agg2.stages]}"
    assert out_agg2.similarity["mean_line_jaccard"] < 1.0


def test_phase2_l1_faithful_contract_assertion() -> None:
    # Valid faithful config returns the deviation manifest
    manifest = assert_code_faithful_config(
        base_tree={},
        role_models={"improver_author": "opus", "selector": "opus", "reflector": "opus"},
        mechanisms={"fitness_v2": False, "b1_analyzer": False, "c10_required_checks": False},
        hooks=RecursionHooks(),
    )
    assert manifest["arm_name"] == H2_FAITHFUL_ARM_NAME
    assert manifest["executor_adapter_limits"]["wall_timeout_s"] == 2400
    assert manifest["executor_adapter_limits"]["step_cap"] is None
    assert manifest == dict(H2_FAITHFUL_DEVIATION_MANIFEST)

    # Non-H0 base tree rejected
    with pytest.raises(ValueError, match="H0"):
        assert_code_faithful_config(base_tree={"systemprompt.md": "non-empty"})
    # Enabled adapted mechanism rejected
    with pytest.raises(ValueError, match="adapted mechanism"):
        assert_code_faithful_config(base_tree={}, mechanisms={"fitness_v2": True})
    # Mismatched selector model rejected
    with pytest.raises(ValueError, match="selector"):
        assert_code_faithful_config(
            base_tree={}, role_models={"improver_author": "opus", "selector": "sol", "reflector": "opus"}
        )


def test_phase2_l1_fitness_missingness_conditioned_tests_and_all_ineligible() -> None:
    fv = FitnessVersion("fit-v2:test", ("DEV",), "blk-1", {"jacoco_changed_lines": 0.2, "has_fuzz_delta": 0.1}, {})
    # Missing features return None (NEVER 0.0!)
    r_miss = FitnessReport(
        candidate_label="base1",
        run_id="r1",
        task_id="t1",
        task_type="frontier_script",
        fitness_version=fv.version,
        gates={"public_check": GateResult("public_check", "pass", "frontier")},
        features={"jacoco_changed_lines": FeatureValue("jacoco_changed_lines", None, False, "n/a")},
        is_incumbent=True,
    )
    assert score_candidate_conservative(r_miss, fv) is None

    # All-ineligible delivers incumbent and records "no eligible improvement"
    r_inc_fail = FitnessReport(
        candidate_label="base1",
        run_id="r-base1",
        task_id="t1",
        task_type="vek_openjml",
        fitness_version=fv.version,
        gates={"openjml_esc": GateResult("openjml_esc", "inconclusive", "openjml")},
        features={},
        is_incumbent=True,
    )
    r_cand_fail = FitnessReport(
        candidate_label="c1",
        run_id="r-c1",
        task_id="t1",
        task_type="vek_openjml",
        fitness_version=fv.version,
        gates={"openjml_esc": GateResult("openjml_esc", "fail", "openjml")},
        features={},
        is_incumbent=False,
    )
    assert not r_inc_fail.mandatory_eligible  # inconclusive is NOT a pass!
    dec = select_with_fitness_v2([r_inc_fail, r_cand_fail], fitness_version=fv)
    assert dec.all_ineligible is True
    assert dec.chosen_label == "base1"
    assert "no eligible improvement" in dec.reason

    # Candidate-conditioned tests: never self-scored, deduplicated, equal weight per source, LOSO checked
    tests = [
        ConditionedTestResult("c1", "t1", "sha1", {"c1": True, "c2": False, "c3": True}),
        ConditionedTestResult("c1", "t1_dup", "sha1", {"c1": True, "c2": False, "c3": True}),  # duplicate body
        ConditionedTestResult("c2", "t2", "sha2", {"c1": False, "c2": True, "c3": True}),
        ConditionedTestResult("c3", "t3", "sha3", {"c1": False, "c2": False, "c3": True}),
    ]
    ct = aggregate_conditioned_tests(["c1", "c2", "c3"], tests)
    assert ct.deduplicated_test_count == 3
    assert ct.scores_by_candidate["c3"] == 1.0  # passed c1's and c2's tests (not scored on own t3)
    assert ct.scores_by_candidate["c1"] == 0.0  # failed c2's and c3's tests (own passing t1 excluded!)
    assert ct.loso_top_candidate_stable is True


def test_phase2_l3_change_model_exposes_recorded_b8bc_and_5628_and_lcs_divergence() -> None:
    study = REPO_ROOT / "work" / "evoh-a-pilot" / "author-study-20261204T230000Z"
    if not study.is_dir():
        pytest.skip("author study directory not present")

    # 1. Recorded gson-b8bc58254c: static vs instance modifier difference
    d_opus = (study / "tasks/gson-b8bc58254c/opus/h2/runs/gson-b8bc58254c-opus-c1/deliverable.diff").read_text(encoding="utf-8")
    d_sol = (study / "tasks/gson-b8bc58254c/sol/h2/runs/gson-b8bc58254c-sol-c1/deliverable.diff").read_text(encoding="utf-8")
    m_opus = build_change_model(RunView(label="opus_c1", run_id="r-opus", run_dir=Path("."), ok=True, delivered=True, harness_fingerprint="f", deliverable_text=d_opus))
    m_sol = build_change_model(RunView(label="sol_c1", run_id="r-sol", run_dir=Path("."), ok=True, delivered=True, harness_fingerprint="f", deliverable_text=d_sol))
    tbl_b8 = build_agree_disagree_table([m_opus, m_sol])
    assert any(d["kind"] == "static_vs_instance" for d in tbl_b8.disagreements), (
        f"expected static_vs_instance disagreement on b8bc58254c, got: {tbl_b8.disagreements}"
    )

    # 2. Recorded gson-56283e3343: partial-fix coverage gap (Opus touches more methods than Sol)
    d56_opus = (study / "tasks/gson-56283e3343/opus/h2/runs/gson-56283e3343-opus-c1/deliverable.diff").read_text(encoding="utf-8")
    d56_sol = (study / "tasks/gson-56283e3343/sol/h2/runs/gson-56283e3343-sol-c1/deliverable.diff").read_text(encoding="utf-8")
    m56_opus = build_change_model(RunView(label="opus_c1", run_id="r56-o", run_dir=Path("."), ok=True, delivered=True, harness_fingerprint="f", deliverable_text=d56_opus))
    m56_sol = build_change_model(RunView(label="sol_c1", run_id="r56-s", run_dir=Path("."), ok=True, delivered=True, harness_fingerprint="f", deliverable_text=d56_sol))
    tbl_56 = build_agree_disagree_table([m56_opus, m56_sol])
    assert tbl_56.coverage_gaps or tbl_56.disagreements, "expected partial-fix coverage gap on 56283e3343"
    assert any(
        gap["run_label"] == "sol_c1" and gap["omitted_methods_touched_by_peers"]
        for gap in tbl_56.coverage_gaps
    ) or any(d["kind"] in ("method_coverage", "file_presence") for d in tbl_56.disagreements)

    # 3. LCS divergence finder
    ta = ProjectedTrace(
        format="cli_jsonl",
        run_id="ra",
        source_sha256="sha-a",
        prompts=(),
        events=(
            TraceEvent("ev:ra:1:a", 1, "ACTION", "assistant", "read", None, None, {"input": {"filePath": "Foo.java"}}),
            TraceEvent("ev:ra:2:b", 2, "ACTION", "assistant", "edit", None, None, {"input": {"filePath": "Foo.java"}}),
        ),
    )
    tb = ProjectedTrace(
        format="cli_jsonl",
        run_id="rb",
        source_sha256="sha-b",
        prompts=(),
        events=(
            TraceEvent("ev:rb:1:a", 1, "ACTION", "assistant", "read", None, None, {"input": {"filePath": "Foo.java"}}),
            TraceEvent("ev:rb:2:c", 2, "ACTION", "assistant", "bash", None, None, {"input": {"command": "mvn test -Dtest=FooTest"}}),
        ),
    )
    div = find_first_divergence(ta, tb)
    assert div.lcs_length == 1
    assert div.event_id_a == "ev:ra:2:b" and div.event_id_b == "ev:rb:2:c"


def test_phase2_l3_probe_dominance_and_7_recorded_decisions_and_registry_fit() -> None:
    # 1. Recorded probe_eval: dominance abstains on b8bc58254c and decides on 56283e3343
    p_v2 = REPO_ROOT / "work/evoh-a-pilot/author-study-20261204T230000Z/probe_eval_v2/probe_eval.json"
    p_v1 = REPO_ROOT / "work/evoh-a-pilot/author-study-20261204T230000Z/probe_eval/probe_eval.json"
    p_lean = REPO_ROOT / "work/evoh-a-pilot/author-study-lean-20261205T112951Z/probe_eval/probe_eval.json"
    if not (p_v2.is_file() and p_v1.is_file() and p_lean.is_file()):
        pytest.skip("recorded probe_eval.json files not present")

    def _reports_from_probe_task(
        td: dict[str, Any], task_id: str, decision_name: str, eligible_labels: list[str]
    ) -> list[FitnessReport]:
        by_lbl = {c["label"]: c for c in td["candidates"]}
        arm_prefix = decision_name.split(":")[0] if ":" in decision_name else ""
        valid_r = frozenset(td["probes"]["scoring_readings"])  # validated on the start state: per TASK
        reps: list[FitnessReport] = []
        for lbl in eligible_labels:
            lookup = lbl
            if lookup not in by_lbl:
                if lbl == "cand_opus":
                    lookup = "opus:c1"
                elif lbl == "cand_sol":
                    lookup = "sol:c1"
                elif arm_prefix and f"{arm_prefix}:{lbl}" in by_lbl:
                    lookup = f"{arm_prefix}:{lbl}"
            c = by_lbl[lookup]
            reps.append(
                FitnessReport(
                    candidate_label=lbl,
                    run_id=c["run_id"],
                    task_id=task_id,
                    task_type="maven",
                    fitness_version="fit-v2:reg",
                    gates={"t0": GateResult("t0", "pass" if c.get("t0") else "fail", "t0")},
                    features={},
                    valid_probe_readings=valid_r,
                    probe_results=dict(c.get("statuses") or {}),
                    is_incumbent=lbl.startswith("base"),
                )
            )
        return reps

    d_b8 = json.loads(p_v2.read_text(encoding="utf-8"))["tasks"]["gson-b8bc58254c"]
    b8_cross = next(d for d in d_b8["decisions"] if d["decision"] == "cross")
    dom_b8 = probe_dominance_filter(_reports_from_probe_task(d_b8, "gson-b8bc58254c", "cross", b8_cross["eligible"]))
    assert dom_b8.abstained is True, f"probe dominance must abstain on alternative readings b8bc58254c: {dom_b8}"

    d_56 = json.loads(p_v1.read_text(encoding="utf-8"))["tasks"]["gson-56283e3343"]
    d56_cross = next(d for d in d_56["decisions"] if d["decision"] == "cross")
    dom_56 = probe_dominance_filter(_reports_from_probe_task(d_56, "gson-56283e3343", "cross", d56_cross["eligible"]))
    assert dom_56.abstained is False
    assert "cand_sol" in dom_56.eliminated
    assert "cand_opus" in dom_56.kept

    # 2. All 7 recorded informative decisions pass as regression fixtures: dominance NEVER removes the hidden best!
    informative_checked = 0
    for path, tid_list in (
        (p_v2, ["gson-b8bc58254c"]),
        (p_v1, ["gson-56283e3343"]),
        (p_lean, ["gson-2bc8b5ea5b", "gson-c616243d1d"]),
    ):
        data = json.loads(path.read_text(encoding="utf-8"))["tasks"]
        for tid in tid_list:
            td = data[tid]
            for dec in td["decisions"]:
                if not dec.get("informative"):
                    continue
                informative_checked += 1
                reps = _reports_from_probe_task(td, tid, dec["decision"], dec["eligible"])
                dom = probe_dominance_filter(reps)
                hid = dec["hidden"]
                best_hid = max(hid[lbl] for lbl in dec["eligible"])
                best_labels = {lbl for lbl in dec["eligible"] if hid[lbl] == best_hid}
                assert set(dom.kept) & best_labels, (
                    f"probe dominance removed all hidden-best candidates on {tid}/{dec['decision']}: {dom}"
                )
    assert informative_checked >= 7, f"expected >= 7 recorded informative decisions, saw {informative_checked}"

    # 3. Fit Fitness v2 on deduplicated DEV registry under leave-group-out & forward splits
    reg = build_default_registry()
    dev_t1 = reg.filter(split="DEV", has_signals=True)
    from core.fitness import build_selection_pools, load_recorded_probe_results, task_time_index

    pilot, ptrack = REPO_ROOT / "work" / "evoh-a-pilot", REPO_ROOT / "work" / "evoh-p-track"
    probe_files = sorted(pilot.glob("author-study-*/probe_eval*/probe_eval.json"))  # later files win per task
    fv, metrics = fit_fitness_v2_on_registry(
        dev_t1, block_id="dev-qual", pools=build_selection_pools(dev_t1, pilot_dir=pilot),
        probe_results=load_recorded_probe_results(probe_files),
        task_times=task_time_index({e.task_id for e in dev_t1}, task_roots=[pilot / "tasks", ptrack / "tasks"],
                                   manifest_path=ptrack / "assignment" / "manifest.json"))
    assert fv.fitted_splits == ("DEV",) and fv.frozen_for_block == "dev-qual"
    # False gate exclusions are real: every T0-failing pool member whose hidden tests passed, counted per pool.
    lgo_rows = metrics["pool_rows"]["leave_group_out"]
    expected = sum(r["false_gate_exclusions_t0"] + r["false_gate_exclusions_dominance"] for r in lgo_rows)
    assert metrics["leave_group_out"]["false_gate_exclusions"] == expected > 0
    assert metrics["leave_group_out"]["false_gate_exclusions_by_gate"]["probe_dominance"] == 0
    assert metrics["leave_group_out"]["pools"] >= 10
    assert metrics["forward_split"]["pools"] >= 5

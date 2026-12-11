"""H5 hardening: missing outcomes stay missing; LID is three-valued; C9 state placement is fixed.

- Ablation and re-execution replicates without a valid label are excluded, never scored 0.
- LID conditions and `lid_satisfied` are True / False / None (unavailable); B3 encodes None as a
  missing value (separate indicator), never as False.
- `state_placement` is a fixed kernel setting (`tail`), rejected by the one C9 schema.

No provider calls.
"""
from __future__ import annotations

from dataclasses import asdict
import itertools
import json
from pathlib import Path

import pytest

from core import harness_tree as HT
from core.archive import HarnessArchive, _validate_c9, validate_generic_candidate_tree
from core.b1_analyzer import AblationSpec, apply_ablation_results, evaluate_ablation_intervention
from core.b3_allocator import B3_FEATURE_DIM, B3_FEATURE_NAMES, B3AllocationContext, EpsilonRandomizedB3Allocator
from core.lid_telemetry import (
    REWARD_KIND_HIDDEN,
    REWARD_KIND_T0,
    ReferenceRun,
    SubCallOracleCheck,
    combine_lid_status,
    compute_lid_for_run,
    observable_t0_reward,
    render_lid_md,
)
from core.prompts_v2 import EVOH_B_SURFACE_ADDENDUM
from core.records import AttributionRow, ContrastReport
from core.visibility_control import (
    C9_KEYS,
    KERNEL_STATE_PLACEMENT,
    VISIBILITY_ARMS,
    C9VisibilityConfig,
    VisibilityPolicyV1,
    arm_to_executor_settings,
    c9_config_from_tree,
    c9_from_mapping,
    load_c9_coordination,
    validate_c9_config,
)

C9_REL = "policies/c9_coordination.json"
PLACEMENT_HINT = "fixed kernel setting: state is rendered after the conversation history"


# ── Ablations: missing replicates make the intervention inconclusive ───────────────────────────


def test_review_example_missing_ablated_replicates_are_not_failures() -> None:
    label, detail = evaluate_ablation_intervention([1.0, 1.0], [None, None])
    assert label == "inconclusive"
    assert detail["graded_diff"] is None and detail["ablated"] == [] and detail["unablated"] == [1.0, 1.0]
    assert (detail["missing_ablated"], detail["missing_unablated"], detail["valid_ablated"]) == (2, 0, 0)
    assert "without a valid label" in detail["reason"]
    # The same evidence with measured zeros IS supported: missingness is not a zero.
    assert evaluate_ablation_intervention([1.0, 1.0], [0.0, 0.0])[0] == "intervention-supported"


@pytest.mark.parametrize("unablated, ablated", [
    ([1.0, 1.0], [0.0, None]),            # one valid ablated replicate
    ([1.0, None], [0.0, 0.0]),            # one valid unablated replicate
    ([None, None], [0.0, 0.0]),
    ([1.0, 1.0], [float("nan"), "n/a"]),  # invalid labels count as missing
    ([1.0, 1.0], [float("inf"), 0.0]),
])
def test_too_few_valid_replicates_is_inconclusive(unablated, ablated) -> None:
    label, detail = evaluate_ablation_intervention(unablated, ablated)
    assert label == "inconclusive" and detail["graded_diff"] is None
    assert detail["missing_unablated"] + detail["missing_ablated"] >= 1


def test_graded_diff_uses_valid_replicates_only() -> None:
    label, detail = evaluate_ablation_intervention([1.0, 0.8, None], [0.2, None, 0.0])
    assert label == "intervention-supported" and detail["direction"] == "positive"
    assert detail["graded_diff"] == pytest.approx(0.8) and detail["unablated"] == [1.0, 0.8] and detail["ablated"] == [0.2, 0.0]
    assert (detail["missing_unablated"], detail["missing_ablated"]) == (1, 1)
    assert detail["unablated_outcomes"] == [1.0, 0.8, None]
    json.dumps(detail)  # the detail is stored as intervention evidence


def test_apply_ablation_results_respects_missing_and_the_spec_minimum() -> None:
    rows = tuple(AttributionRow(edit_id=e, observed_fact="f", mechanism_hypothesis="m", outcome_association="a",
                                intervention_evidence="", label="association", confidence=0.6) for e in ("e-a", "e-b", "e-c"))
    specs = [
        AblationSpec("abl:a", "skills/a", "added", {}, edit_ids=("e-a",)),
        AblationSpec("abl:b", "skills/b", "added", {}, edit_ids=("e-b",), min_replicates=3),
        AblationSpec("abl:c", "skills/c", "added", {}, edit_ids=("e-c",)),
    ]
    out = apply_ablation_results(ContrastReport("cr", "t", edit_rows=rows), {
        "abl:a": {"unablated": [1.0, 1.0], "ablated": [None, None]},
        "abl:b": {"unablated": [1.0, 1.0, 1.0], "ablated": [0.0, 0.0, None]},  # 2 valid < 3 required
        "abl:c": {"unablated": [1.0, 1.0], "ablated": [0.0, 0.0]},
    }, specs=specs)
    by = {r.edit_id: r for r in out.edit_rows}
    assert by["e-a"].label == "inconclusive" and by["e-a"].direction == "none"
    ev = json.loads(by["e-a"].intervention_evidence)
    assert ev["missing_ablated"] == 2 and ev["graded_diff"] is None
    assert by["e-b"].label == "inconclusive" and json.loads(by["e-b"].intervention_evidence)["min_replicates"] == 3
    assert by["e-c"].label == "intervention-supported"


# ── Re-execution: a replicate without a valid label is neither a pass nor a fail ────────────────


def _no_task_facts(files):
    return []


def _candidate(arch: HarnessArchive, name: str, task: str):
    ent, _ = arch.submit_derived_candidate(
        source_tree={"systemprompt.md": f"# {name}\nReproduce before editing.\n", "guardrails.md": "- Run module tests.\n"},
        origin_task_id=task, origin_group_id=f"g-{task}", declared_failure_class="partial_fix", splitter_fn=_no_task_facts)
    return ent


def test_reexecution_with_missing_replicates_is_not_promotable_and_not_a_failure(tmp_path: Path) -> None:
    arch = HarnessArchive(tmp_path / "arch")
    missing = _candidate(arch, "Missing", "t1")
    failed = _candidate(arch, "Failed", "t2")
    half = _candidate(arch, "Half", "t3")
    ok = _candidate(arch, "Ok", "t4")
    arch.record_reexecution(missing.tree_id, replicate_outcomes=[None, None], run_ids=["m1", "m2"])
    arch.record_reexecution(failed.tree_id, replicate_outcomes=[0.0, 0.0], run_ids=["f1", "f2"])
    arch.record_reexecution(half.tree_id, replicate_outcomes=[1.0, None], run_ids=["h1", "h2"])
    arch.record_reexecution(ok.tree_id, replicate_outcomes=[1.0, None, True], run_ids=["o1", "o2", "o3"])

    m = arch.entries[missing.tree_id]
    assert (m.reexecution_runs, m.reexecution_passes, m.reexecution_score, m.reexecution_missing) == (0, 0, None, 2)
    assert m.reexecution_scores == [] and m.posterior_mean == 0.5  # no evidence, not two failures
    f = arch.entries[failed.tree_id]
    assert f.posterior_mean < 0.5 and arch.standing_lower_bound(f) <= arch.standing_lower_bound(m)
    assert m.reexecutions[0]["outcomes"] == [None, None] and m.reexecutions[0]["missing_replicates"] == 2

    res = arch.promote_block_candidates("b1")
    assert ok.tree_id in res["promoted"]
    for tid in (missing.tree_id, half.tree_id):
        assert tid in res["rejected_to_research"]
        reason = arch.entries[tid].status_reason
        assert "valid re-execution replicate" in reason and "without a valid label" in reason, reason
    assert "0 valid" in arch.entries[missing.tree_id].status_reason
    assert "1 valid" in arch.entries[half.tree_id].status_reason and "1 without a valid label" in arch.entries[half.tree_id].status_reason
    with pytest.raises(ValueError, match="valid re-execution replicate"):
        arch.restore_from_research(missing.tree_id, genericity_review="op-1")
    o = arch.entries[ok.tree_id]
    assert (o.reexecution_runs, o.reexecution_passes, o.reexecution_score, o.reexecution_missing) == (2, 2, 1.0, 1)


def test_reexecution_missing_round_trips_and_stays_idempotent(tmp_path: Path) -> None:
    arch = HarnessArchive(tmp_path / "arch")
    ent = _candidate(arch, "Rt", "t1")
    arch.record_reexecution(ent.tree_id, replicate_outcomes=[None, 1.0], run_ids=["a", "b"])
    arch.record_reexecution(ent.tree_id, replicate_outcomes=[None, 1.0], run_ids=["a", "b"])  # replayed: same digest id
    arch.record_reexecution(ent.tree_id, replicate_outcomes=[None], run_ids=["c"], reexecution_id="rx:t1:x")
    arch.record_reexecution(ent.tree_id, replicate_outcomes=[1.0], run_ids=["c"], reexecution_id="rx:t1:x")  # same id: no-op
    e = arch.entries[ent.tree_id]
    assert len(e.reexecutions) == 2 and (e.reexecution_runs, e.reexecution_missing) == (1, 2)
    reloaded = HarnessArchive(tmp_path / "arch").entries[ent.tree_id]
    assert reloaded.to_dict() == e.to_dict()
    assert reloaded.reexecution_scores == [1.0] and reloaded.reexecution_missing == 2 and reloaded.reexecution_score == 1.0


def test_parent_credit_and_h0_exclude_missing_outcomes(tmp_path: Path) -> None:
    arch = HarnessArchive(tmp_path / "arch")
    ent = _candidate(arch, "Credit", "t1")
    assert arch.credit_parent_outcome(ent.tree_id, base_run_outcomes=[None, None], task_id="dev-0") is False
    assert arch.credit_parent_outcome(ent.tree_id, base_run_outcomes=[1.0, None], matched_h0_outcomes=[None, 0.0],
                                      task_id="dev-1") is True
    e = arch.entries[ent.tree_id]
    assert (e.applications, e.success_sum, e.matched_h0_deltas) == (1, 1.0, [1.0])
    assert e.base_outcomes[-1]["missing"] == 1
    arch.record_h0_outcomes(task_id="dev-2", outcomes=[None, None], band="hard", task_type="maven")
    arch.record_h0_outcomes(task_id="dev-3", outcomes=[0.0, None], band="hard", task_type="maven")
    g, by = arch.stratum_means()
    assert by["hard|maven"]["n"] == 1 and by["hard|maven"]["raw_mean"] == 0.0 and 0.0 <= g <= 1.0


# ── LID: three-valued conditions and status ──────────────────────────────────────────────────────


@pytest.mark.parametrize("a, b", list(itertools.product((True, False, None), repeat=2)))
def test_lid_combination_truth_table(a, b) -> None:
    got = combine_lid_status((a, b))
    if a is False or b is False:
        assert got is False
    elif a is None or b is None:
        assert got is None
    else:
        assert got is True
    assert combine_lid_status(()) is None


TRAJ = "bash mvn -o -q -pl gson test\nedit gson/src/main/java/X.java"


def _refs(*, reward_kind: str = REWARD_KIND_T0, rewards=(1.0, 1.0, 1.0)) -> list[ReferenceRun]:
    return [ReferenceRun(f"r{i}", "e1", f"t{i}", TRAJ, rw, True, reward_kind) for i, rw in enumerate(rewards)]


ORACLE_OK = [SubCallOracleCheck("c1", "h", "java_relation", True), SubCallOracleCheck("c2", "h", "java_relation", True)]


def test_production_shaped_call_is_unavailable_not_false() -> None:
    # What the stream passed before H5: no run reward and no sub-call checks.
    for refs in (_refs(), []):
        m = compute_lid_for_run(run_id="x", epoch_id="e1", trajectory_text=TRAJ, run_reward=None, reference_runs=refs, task_id="t-self")
        assert m.condition_a_reward_passed is None and m.condition_b_passed is None
        assert m.condition_a_passed is None and m.lid_satisfied is None
        assert any("reward is unavailable" in u for u in m.unavailable) and any("(b)" in u for u in m.unavailable)
    assert m.condition_a_similarity_passed is None  # no references: too few neighbours
    md = render_lid_md([m])
    assert "unavailable" in md and "| `x` |" in md
    json.dumps(m.to_dict())


def test_observable_reward_neighbours_give_a_measured_result() -> None:
    assert (observable_t0_reward(True), observable_t0_reward(False), observable_t0_reward(None)) == (1.0, 0.0, None)
    refs = _refs()
    ok = compute_lid_for_run(run_id="x", epoch_id="e1", trajectory_text=TRAJ, run_reward=observable_t0_reward(True),
                             reference_runs=refs, subcall_checks=ORACLE_OK, task_id="t-self", reward_kind=REWARD_KIND_T0)
    assert ok.condition_a_similarity_passed is True and ok.condition_a_reward_passed is True
    assert ok.condition_a_passed is True and ok.condition_b_passed is True and ok.lid_satisfied is True
    assert ok.reward_kind == REWARD_KIND_T0 and ok.unavailable == ()
    bad = compute_lid_for_run(run_id="x", epoch_id="e1", trajectory_text=TRAJ, run_reward=observable_t0_reward(False),
                              reference_runs=refs, subcall_checks=ORACLE_OK, task_id="t-self", reward_kind=REWARD_KIND_T0)
    assert bad.condition_a_reward_passed is False and bad.condition_a_passed is False and bad.lid_satisfied is False
    # A measured failure dominates an unavailable check.
    no_b = compute_lid_for_run(run_id="x", epoch_id="e1", trajectory_text=TRAJ, run_reward=0.0,
                               reference_runs=refs, task_id="t-self", reward_kind=REWARD_KIND_T0)
    assert no_b.condition_b_passed is None and no_b.lid_satisfied is False
    failing_b = compute_lid_for_run(run_id="x", epoch_id="e1", trajectory_text=TRAJ, run_reward=None, reference_runs=refs,
                                    subcall_checks=[SubCallOracleCheck("c", "h", "grep", False)], task_id="t-self")
    assert failing_b.condition_a_passed is None and failing_b.condition_b_passed is False and failing_b.lid_satisfied is False


def test_reward_neighbours_must_be_of_the_same_kind_and_known() -> None:
    hidden = _refs(reward_kind=REWARD_KIND_HIDDEN)
    m = compute_lid_for_run(run_id="x", epoch_id="e1", trajectory_text=TRAJ, run_reward=1.0, reference_runs=hidden,
                            subcall_checks=ORACLE_OK, task_id="t-self", reward_kind=REWARD_KIND_T0)
    assert m.reward_neighbor_ids == () and m.condition_a_reward_passed is None and m.lid_satisfied is None
    assert m.condition_a_similarity_passed is True  # `success` still selects the similarity pool
    unknown = _refs(rewards=(1.0, None, 1.0))
    m2 = compute_lid_for_run(run_id="x", epoch_id="e1", trajectory_text=TRAJ, run_reward=1.0, reference_runs=unknown,
                             subcall_checks=ORACLE_OK, task_id="t-self", reward_kind=REWARD_KIND_T0)
    assert "r1" not in m2.reward_neighbor_ids and m2.condition_a_reward_passed is None
    dissimilar = [ReferenceRun(f"d{i}", "e1", f"t{i}", "read README.md\nwebfetch docs", 1.0, True, REWARD_KIND_T0) for i in range(3)]
    m3 = compute_lid_for_run(run_id="x", epoch_id="e1", trajectory_text=TRAJ, run_reward=None, reference_runs=dissimilar,
                             task_id="t-self")
    assert m3.condition_a_similarity_passed is False and m3.condition_a_passed is False and m3.lid_satisfied is False


# ── B3: an unavailable LID status is a missing feature, never False ─────────────────────────────


def test_b3_context_lid_none_is_a_missing_feature_and_round_trips() -> None:
    assert B3AllocationContext().lid_satisfied is None and len(B3_FEATURE_NAMES) == B3_FEATURE_DIM == 10
    vec = {v: B3AllocationContext(lid_satisfied=v).as_vector() for v in (True, False, None)}
    li, ui = B3_FEATURE_NAMES.index("lid_satisfied"), B3_FEATURE_NAMES.index("lid_unavailable")
    assert (vec[True][li], vec[True][ui]) == (1.0, 0.0)
    assert (vec[False][li], vec[False][ui]) == (0.0, 0.0)
    assert (vec[None][li], vec[None][ui]) == (0.0, 1.0)
    assert vec[None] != vec[False]
    ctx = B3AllocationContext(base_disagreement_count=2, lid_satisfied=None)
    back = B3AllocationContext(**json.loads(json.dumps(asdict(ctx))))
    assert back == ctx and back.lid_satisfied is None


def _trained(mode: str = "acting") -> EpsilonRandomizedB3Allocator:
    alloc = EpsilonRandomizedB3Allocator(mode=mode)
    for b in range(2):
        obs = []
        for i in range(12):
            ctx = B3AllocationContext(base_disagreement_count=i % 4, fitness_spread=0.1 * (i % 5), lid_satisfied=bool(i % 2))
            dec = alloc.decide_agg_width(ctx, seed=100 * b + i)
            obs.append({"split": "DEV", "agg_k": dec.agg_k, "quality": 0.2 * (i % 5), "cost_usd": 0.04,
                        "stock_cost_usd": 0.04, "ctx": dec.features})
            obs.append({"split": "DEV", "kind": "continue", "action": "continue" if i % 3 else "stop", "round_index": i % 3,
                        "quality": 0.5, "cost_usd": 0.04, "stock_cost_usd": 0.04, "ctx": asdict(ctx)})
        alloc.update_block(block_id=f"b{b}", observations=obs)
    return alloc


def test_b3_learning_with_unavailable_lid_round_trips() -> None:
    alloc = _trained()
    obs = [{"split": "DEV", "agg_k": 1, "quality": 1.0, "cost_usd": 0.04, "stock_cost_usd": 0.04,
            "ctx": {**asdict(B3AllocationContext(lid_satisfied=None)), "unknown_key": 1}}]
    alloc.update_block(block_id="b2", observations=obs)
    restored = EpsilonRandomizedB3Allocator.from_dict(json.loads(json.dumps(alloc.to_dict())))
    assert restored.to_dict() == alloc.to_dict()
    for lid in (True, False, None):
        ctx = B3AllocationContext(base_disagreement_count=1, lid_satisfied=lid)
        assert restored.decide_agg_width(ctx, seed=3).probabilities == alloc.decide_agg_width(ctx, seed=3).probabilities
        assert restored.decide_continue(ctx, round_index=1, seed=3).probabilities == alloc.decide_continue(ctx, round_index=1, seed=3).probabilities


def test_b3_legacy_nine_feature_state_is_padded_and_decides_identically() -> None:
    alloc = _trained()  # every training context had a measured LID status: the indicator was always 0
    state = alloc.to_dict()
    at = B3_FEATURE_NAMES.index("lid_unavailable")

    def drop(m):
        return [r[:at] + r[at + 1:] for i, r in enumerate(m) if i != at]

    legacy = {**state, "schema": "evoh-b.b3_allocator/v2"}
    legacy.pop("feature_names")
    legacy["xtx"] = {k: drop(m) for k, m in state["xtx"].items()}
    legacy["xty"] = {k: v[:at] + v[at + 1:] for k, v in state["xty"].items()}
    legacy["continue_xtx"] = {k: drop(m) for k, m in state["continue_xtx"].items()}
    legacy["continue_xty"] = {k: v[:at] + v[at + 1:] for k, v in state["continue_xty"].items()}
    assert len(legacy["xtx"]["1"]) == 9 and len(legacy["continue_xtx"]["stop"]) == 10
    restored = EpsilonRandomizedB3Allocator.from_dict(legacy)
    assert restored.to_dict() == state
    ctx = B3AllocationContext(base_disagreement_count=2, fitness_spread=0.3, lid_satisfied=True)
    assert restored.decide_agg_width(ctx, seed=9).probabilities == alloc.decide_agg_width(ctx, seed=9).probabilities


# ── C9: state placement is a fixed kernel setting ────────────────────────────────────────────────


@pytest.mark.parametrize("value", ["tail", "system", "middle", None])
def test_c9_state_placement_is_rejected_with_the_hint(value) -> None:
    doc = {"state_placement": value, "epsilon": 0.2}
    errs = validate_c9_config(doc)
    assert len(errs) == 1 and "'state_placement' is not editable" in errs[0] and PLACEMENT_HINT in errs[0]
    body = json.dumps(doc)
    ht_errs, _, _ = HT.validate_evoh_b_extensions({C9_REL: body})
    assert ht_errs == [f"{C9_REL}: {errs[0]}"] and _validate_c9(doc) == errs
    assert [e for e in validate_generic_candidate_tree({C9_REL: body}) if e.startswith(C9_REL)] == ht_errs
    with pytest.raises(ValueError, match="state_placement"):
        c9_from_mapping(doc)
    with pytest.raises(ValueError, match="state_placement"):
        c9_config_from_tree({C9_REL: body})
    loaded = load_c9_coordination(doc)
    assert loaded.source == "defaults" and loaded.visibility.state_placement == KERNEL_STATE_PLACEMENT == "tail"
    assert any(PLACEMENT_HINT in e for e in loaded.errors)


def test_c9_runtime_always_uses_tail(tmp_path: Path) -> None:
    assert "state_placement" not in C9_KEYS and "state_placement" not in EVOH_B_SURFACE_ADDENDUM
    assert c9_from_mapping({"epsilon": 0.3}).visibility.state_placement == "tail"
    with pytest.raises(TypeError):
        C9VisibilityConfig(state_placement="system")  # type: ignore[call-arg]
    for action in VISIBILITY_ARMS:
        for programs in (False, True):
            assert arm_to_executor_settings(action, programs=programs)["forced"]["state_placement"] == "tail"
    old = VisibilityPolicyV1().to_dict()
    old["c9"]["state_placement"] = "system"  # a state saved before placement was fixed
    assert VisibilityPolicyV1.from_dict(old).c9.state_placement == "tail"
    # The delivered C9 reaches the sidecar: a valid document applies, the placement stays tail.
    from core.sidecar import SidecarApp

    for c9_doc, source in (({"recall_top_k": 2}, "delivered"), ({"recall_top_k": 2, "state_placement": "system"}, "defaults")):
        ws = tmp_path / f"ws-{source}"
        pol = ws / ".evoh" / "policies"
        pol.mkdir(parents=True)
        (pol / "c9_coordination.json").write_text(json.dumps(c9_doc))
        app = SidecarApp(directory=ws, data_root=tmp_path / f"d-{source}", secret_path=tmp_path / "s",
                         forced={"profile": "evoh-views", "arm": "hybrid"})
        assert app.c9_provenance["source"] == source and app.state_placement().value == "tail"
        r = app.handle("session.render", {"sessionID": "s", "turn": 1, "firstUserText": "x"})
        assert [b["placement"] for b in r["blocks"] if b["key"] == "evoh.state"] == ["tail"]

"""R4/R6 learning: one C9/C12 schema, executable-action propensities (B3 widths, visibility arms,
purchases), the P16 executed-action check, strict genericity activation and bound gate evidence.

No provider calls; model roles are scripted functions.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

from hypothesis import HealthCheck, given, settings, strategies as st
import pytest

from core import harness_tree as HT
from core.archive import (
    DerivedCandidate,
    FactSplitterError,
    HarnessArchive,
    _validate_c9,
    _validate_c12,
    derive_generic_candidate,
    genericity_verdict,
    make_model_fact_splitter,
    validate_gate_evaluation,
    validate_generic_candidate_tree,
)
from core.b3_allocator import (
    EXECUTABLE_PURCHASES,
    B3AllocationContext,
    EpsilonRandomizedB3Allocator,
)
from core.call_budget import (
    C12_BOUNDS,
    c12_policy_from_mapping,
    c12_policy_from_tree,
    kernel_default_c12_policy,
    load_c12_policy,
    validate_c12_policy,
)
from core.records import SplitKind
from core.verifiers import verify_p16_propensity_logged
from core.visibility_control import (
    C9_KEYS,
    DEFAULT_EXPLORATION_EPSILON,
    DEFAULT_TEMPERATURE,
    VISIBILITY_ARMS,
    VisibilityContext,
    VisibilityObservation,
    VisibilityPolicyV1,
    c9_config_from_tree,
    c9_from_mapping,
    load_c9_coordination,
    validate_c9_config,
)

C9_REL = "policies/c9_coordination.json"
C12_REL = "policies/c12_budget.json"
PROPERTY = settings(max_examples=150, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])


# ── C9 / C12: one schema everywhere ─────────────────────────────────────────────────────────

_junk = st.one_of(st.none(), st.booleans(), st.text(max_size=4), st.lists(st.integers(), max_size=2),
                  st.floats(allow_nan=True, allow_infinity=True), st.integers(-10**20, 10**20))


def _number(lo: float, hi: float) -> st.SearchStrategy:
    ints = st.integers(math.ceil(lo), math.floor(hi)) if math.ceil(lo) <= math.floor(hi) else st.integers(-2, 3)
    return st.one_of(st.floats(min_value=lo, max_value=hi), ints, st.floats(min_value=lo - 2, max_value=hi + 2), _junk)


_anchor = st.one_of(st.from_regex(r"[A-Za-z][A-Za-z.,]{0,12}( [A-Za-z.,]{1,12}){0,30}", fullmatch=True),
                    st.text(max_size=320), _junk)
_C9_VALUES = {
    "state_placement": st.one_of(st.sampled_from(["tail", "system"]), st.text(max_size=8), _junk),
    "epsilon": _number(0.05, 0.5),
    "temperature": _number(0.1, 2.0),
    "arm_priors": st.one_of(st.dictionaries(st.one_of(st.sampled_from(VISIBILITY_ARMS), st.text(max_size=6)),
                                            _number(-0.5, 0.5), max_size=5), _junk),
    "positional_first_turn_anchor": _anchor,
    "recall_top_k": st.one_of(st.integers(-3, 14), _junk),
}
_C9_VALID_VALUES = {
    "epsilon": st.floats(min_value=0.05, max_value=0.5),
    "temperature": st.one_of(st.floats(min_value=0.1, max_value=2.0), st.integers(1, 2)),
    "arm_priors": st.dictionaries(st.sampled_from(VISIBILITY_ARMS), st.floats(min_value=-0.5, max_value=0.5), max_size=4),
    "positional_first_turn_anchor": st.from_regex(r"[A-Za-z][A-Za-z.,]{0,12}( [A-Za-z.,]{1,12}){0,15}", fullmatch=True),
    "recall_top_k": st.integers(1, 10),
}
_extra_c9 = st.dictionaries(st.sampled_from(["priors", "anchors", "triggers", "lambda_cost", "visibility", "features", "rogue"]),
                            st.integers(0, 1), max_size=2)
c9_docs = st.one_of(
    st.fixed_dictionaries({}, optional=_C9_VALID_VALUES),
    st.builds(lambda d, x: {**d, **x}, st.fixed_dictionaries({}, optional=_C9_VALUES), _extra_c9),
)


def _c12_value(lo: int, hi: int) -> st.SearchStrategy:
    return st.one_of(st.integers(lo, hi), st.integers(lo - 500, hi + 500), st.floats(min_value=lo, max_value=hi), _junk)


_extra_c12 = st.dictionaries(st.sampled_from(["max_lesson_chars", "max_program_listing_chars", "max_total_chars", "bogus"]),
                             st.integers(200, 1000), max_size=2)
c12_docs = st.one_of(
    st.fixed_dictionaries({}, optional={k: st.integers(lo, hi) for k, (lo, hi) in C12_BOUNDS.items()}),
    st.builds(lambda d, x: {**d, **x},
              st.fixed_dictionaries({}, optional={k: _c12_value(lo, hi) for k, (lo, hi) in C12_BOUNDS.items()}), _extra_c12),
)


def _deliver(ws: Path, name: str, body: str) -> None:
    pol = ws / ".evoh" / "policies"
    pol.mkdir(parents=True, exist_ok=True)
    (pol / name).write_text(body, encoding="utf-8")


@PROPERTY
@given(doc=c9_docs)
def test_c9_validator_runtime_tree_and_archive_agree(tmp_path: Path, doc: dict) -> None:
    body = json.dumps(doc)
    doc = json.loads(body)  # what every consumer actually reads
    errs = validate_c9_config(doc)
    if "state_placement" in doc:  # a fixed kernel setting, never a C9 key (whatever its value)
        assert any("state_placement" in e and "fixed kernel setting" in e for e in errs)
    # The harness-tree validator (editor feedback) and the archive validator (admission) report
    # exactly the same problems.
    ht_errs, _, n_pol = HT.validate_evoh_b_extensions({C9_REL: body})
    assert n_pol == 1 and ht_errs == [f"{C9_REL}: {e}" for e in errs]
    assert _validate_c9(doc) == errs
    assert [e for e in validate_generic_candidate_tree({C9_REL: body}) if e.startswith(C9_REL)] == [f"{C9_REL}: {e}" for e in errs]
    # The runtime: the delivered file, a tree and a mapping are accepted iff the schema accepts them.
    _deliver(tmp_path, "c9_coordination.json", body)
    loaded = load_c9_coordination(tmp_path)
    if errs:
        with pytest.raises(ValueError, match="invalid C9 policy"):
            c9_from_mapping(doc)
        with pytest.raises(ValueError):
            c9_config_from_tree({C9_REL: body})
        assert loaded.source == "defaults" and loaded.errors and loaded.provenance()["rejected"] is True
        assert loaded.visibility == load_c9_coordination(None).visibility
        return
    assert loaded.source == "delivered" and not loaded.errors
    for c9 in (c9_from_mapping(doc), c9_config_from_tree({C9_REL: body}), loaded):
        assert c9.visibility.epsilon == doc.get("epsilon", DEFAULT_EXPLORATION_EPSILON)
        assert c9.visibility.temperature == doc.get("temperature", DEFAULT_TEMPERATURE)
        assert c9.visibility.state_placement == "tail"
        assert {a: c9.visibility.arm_priors[a] for a in VISIBILITY_ARMS} == {
            a: (doc.get("arm_priors") or {}).get(a, 0.0) for a in VISIBILITY_ARMS}
        assert c9.positional_first_turn_anchor == doc.get("positional_first_turn_anchor")
        assert c9.recall_top_k == doc.get("recall_top_k")


@PROPERTY
@given(doc=c12_docs)
def test_c12_validator_runtime_tree_and_archive_agree(tmp_path: Path, doc: dict) -> None:
    body = json.dumps(doc)
    doc = json.loads(body)
    errs = validate_c12_policy(doc)
    ht_errs, _, n_pol = HT.validate_evoh_b_extensions({C12_REL: body})
    assert n_pol == 1 and ht_errs == [f"{C12_REL}: {e}" for e in errs]
    assert _validate_c12(doc) == errs
    assert [e for e in validate_generic_candidate_tree({C12_REL: body}) if e.startswith(C12_REL)] == [f"{C12_REL}: {e}" for e in errs]
    _deliver(tmp_path, "c12_budget.json", body)
    pol, prov = load_c12_policy(tmp_path)
    defaults = kernel_default_c12_policy()
    if errs:
        with pytest.raises(ValueError, match="invalid C12 policy"):
            c12_policy_from_mapping(doc)
        with pytest.raises(ValueError):
            c12_policy_from_tree({C12_REL: body})
        # Refused as a whole: the kernel defaults, never a partially-applied document.
        assert prov["source"] == "defaults" and prov["rejected"] is True and prov["errors"] and pol == defaults
        return
    assert prov["source"] == "delivered" and prov["errors"] == [] and prov["rejected"] is False
    for p in (pol, c12_policy_from_mapping(doc), c12_policy_from_tree({C12_REL: body})):
        for key in C12_BOUNDS:
            assert getattr(p, key) == (doc[key] if key in doc else getattr(defaults, key))


def test_legacy_policy_keys_are_rejected_everywhere(tmp_path: Path) -> None:
    for doc in ({"priors": {"view": 0.1}}, {"anchors": ["x"]}, {"triggers": []}, {"visibility": "always_on"}, {"lambda_cost": 0.1}):
        errs = validate_c9_config(doc)
        assert errs and HT.validate_evoh_b_extensions({C9_REL: json.dumps(doc)})[0] and _validate_c9(doc) == errs
        with pytest.raises(ValueError):
            c9_from_mapping(doc)
    assert "arm_priors" in validate_c9_config({"priors": {}})[0]
    for doc in ({"max_lesson_chars": 600}, {"max_program_listing_chars": 600}):
        errs = validate_c12_policy(doc)
        assert errs and HT.validate_evoh_b_extensions({C12_REL: json.dumps(doc)})[0] and _validate_c12(doc) == errs
    assert "max_lessons_chars" in validate_c12_policy({"max_lesson_chars": 600})[0]
    # The defaults file keeps its shared bpe_se keys; only its C12 keys are kernel defaults.
    pol, prov = load_c12_policy(None)
    assert prov["source"] == "defaults" and prov["errors"] == [] and pol == kernel_default_c12_policy()
    # A valid delivered document changes exactly the keys it names.
    _deliver(tmp_path, "c12_budget.json", json.dumps({"max_lessons_chars": 250}))
    got, prov = load_c12_policy(tmp_path)
    assert prov["source"] == "delivered" and got.max_lessons_chars == 250 and got.max_state_chars == pol.max_state_chars


def test_tree_c9_priors_apply_to_the_run_start_decision_without_touching_the_model() -> None:
    ctx = VisibilityContext("maven", "band", 0.4, False, parent_stratum="partial_fix::always_on")
    pol = VisibilityPolicyV1()
    obs = [VisibilityObservation(f"t{i}", f"g{i}", SplitKind.DEV, VISIBILITY_ARMS[i % 4], 0.25, ctx, True, (i % 3) / 2, 0.05, 0.05)
           for i in range(12)]
    pol.update_block(obs, block_id="b1")
    before = pol.to_dict()
    assert c9_config_from_tree({"guardrails.md": "x\n"}) is None
    with pytest.raises(ValueError):
        c9_config_from_tree({C9_REL: json.dumps({"priors": {"view": 0.5}})})
    c9 = c9_config_from_tree({C9_REL: json.dumps({"arm_priors": {"view": 0.5, "none": -0.5}, "epsilon": 0.3, "temperature": 0.5})})
    assert c9 is not None and c9.source == "tree"
    tree_pol = pol.with_c9(c9)
    d = tree_pol.decide(ctx, seed=5)
    assert d.c9_version == c9.version != pol.decide(ctx, seed=5).c9_version
    assert d.policy_version == pol.version and tree_pol._model.counts == pol._model.counts
    m0, m1 = pol.predict_means(ctx), tree_pol.predict_means(ctx)
    assert abs(m1["view"] - (m0["view"] + 0.5)) < 2e-6 and abs(m1["none"] - (m0["none"] - 0.5)) < 2e-6
    assert min(d.arm_probabilities.values()) >= 0.3 / 4 - 1e-6  # the tree's epsilon floor
    assert d.propensity == d.arm_probabilities[d.action] and verify_p16_propensity_logged([d.to_dict()]).passed
    # The copy learns independently; the original's model and C9 are untouched.
    tree_pol.update_block(obs, block_id="b2")
    assert pol.to_dict() == before
    assert pol.with_c9(None).decide(ctx, seed=5) == pol.decide(ctx, seed=5)


# ── Visibility: allowed arms ─────────────────────────────────────────────────────────────────


def test_visibility_allowed_arms_restrict_the_mixture_and_log_the_executed_arm() -> None:
    ctx = VisibilityContext("maven", "hard", 0.7, False)
    pol = VisibilityPolicyV1()
    pol.update_block([VisibilityObservation("t1", "g1", SplitKind.DEV, "view+lessons", 0.25, ctx, True, 1.0, 0.05, 0.05),
                      VisibilityObservation("t2", "g2", SplitKind.DEV, "lessons", 0.25, ctx, True, 1.0, 0.05, 0.05)], block_id="b1")
    allowed = ("none", "view")
    seen = set()
    for seed in range(300):
        d = pol.decide(ctx, seed=seed, allowed_arms=allowed)
        assert d == pol.decide(ctx, seed=seed, allowed_arms=allowed)  # deterministic per seed
        assert d.action in allowed and set(d.arm_probabilities) == set(allowed) and d.allowed_arms == allowed
        assert d.propensity == d.arm_probabilities[d.action]
        assert abs(sum(d.arm_probabilities.values()) - 1.0) < 1e-6
        assert min(d.arm_probabilities.values()) >= pol.c9.epsilon / len(allowed) - 1e-6
        rec = {"kind": "visibility", **d.to_dict(), "randomized": True}
        assert verify_p16_propensity_logged([rec], expected_count=1).passed
        seen.add(d.action)
    assert seen == set(allowed)
    # Order of the argument does not matter; the full set reproduces the unrestricted decision.
    assert pol.decide(ctx, seed=3, allowed_arms=("view", "none")) == pol.decide(ctx, seed=3, allowed_arms=allowed)
    assert pol.decide(ctx, seed=3, allowed_arms=VISIBILITY_ARMS) == pol.decide(ctx, seed=3)
    for bad in ((), ("bogus",), "none"):
        with pytest.raises(ValueError):
            pol.decide(ctx, seed=1, allowed_arms=bad)
    off = VisibilityPolicyV1(enabled=False).decide(ctx, seed=4, allowed_arms=allowed)
    assert off.action == "none" and off.propensity == 1.0 and off.arm_probabilities["none"] == 1.0


# ── B3: executable widths, continuation, purchases ───────────────────────────────────────────


def _trained(mode: str) -> EpsilonRandomizedB3Allocator:
    a = EpsilonRandomizedB3Allocator(epsilon=0.2, mode=mode)
    ctx = B3AllocationContext(base_disagreement_count=3, fitness_spread=0.5)
    for b in ("b1", "b2"):
        a.update_block(block_id=b, observations=[
            {"split": "DEV", "agg_k": 2, "quality": 1.0, "cost_usd": 0.04, "stock_cost_usd": 0.04, "ctx": ctx},
            {"split": "DEV", "agg_k": 0, "quality": 0.0, "cost_usd": 0.04, "stock_cost_usd": 0.04, "ctx": ctx},
            {"split": "DEV", "kind": "continue", "action": "stop", "round_index": 1, "quality": 1.0, "cost_usd": 0.04, "ctx": ctx},
        ])
    return a


def test_b3_width_samples_only_allowed_widths_with_renormalized_default_heuristic() -> None:
    alloc = EpsilonRandomizedB3Allocator()  # default heuristic: ε=0.15, preferred k=1
    ctx = B3AllocationContext()
    full = alloc.decide_agg_width(ctx, seed=1)
    assert full.probabilities == {"agg_k=0": 0.05, "agg_k=1": 0.9, "agg_k=2": 0.05}
    counts = {0: 0, 1: 0}
    for seed in range(4000):
        d = alloc.decide_agg_width(ctx, seed=seed, allowed_widths=(0, 1))
        assert d == alloc.decide_agg_width(ctx, seed=seed, allowed_widths=(0, 1))
        assert d.probabilities == {"agg_k=0": round(0.05 / 0.95, 6), "agg_k=1": round(0.90 / 0.95, 6)}
        assert d.action == f"agg_k={d.agg_k}" and d.agg_k in (0, 1) and d.allowed_widths == (0, 1)
        assert d.propensity == d.probabilities[d.action]
        counts[d.agg_k] += 1
    assert abs(counts[1] / 4000 - 0.90 / 0.95) < 0.02  # empirical frequency matches the logged propensity
    only_one = alloc.decide_agg_width(ctx, seed=9, allowed_widths=(1,))
    assert only_one.agg_k == 1 and only_one.propensity == 1.0 and only_one.probabilities == {"agg_k=1": 1.0}
    for bad in ((), (3,), (True,), "01"):
        with pytest.raises(ValueError):
            alloc.decide_agg_width(ctx, seed=1, allowed_widths=bad)
    off = EpsilonRandomizedB3Allocator(enabled=False, default_k=2).decide_agg_width(ctx, seed=1, allowed_widths=(0, 1))
    assert off.agg_k == 1 and off.propensity == 1.0 and set(off.probabilities) == {"agg_k=0", "agg_k=1"}


@settings(max_examples=120, deadline=None)
@given(allowed=st.sets(st.sampled_from((0, 1, 2)), min_size=1), mode=st.sampled_from(["logged", "acting"]),
       trained=st.booleans(), seed=st.integers(0, 10**6), disagree=st.integers(0, 4), spread=st.floats(0.0, 1.0))
def test_b3_width_propensity_is_the_executed_widths_probability(allowed, mode, trained, seed, disagree, spread) -> None:
    alloc = _trained(mode) if trained else EpsilonRandomizedB3Allocator(mode=mode)
    ctx = B3AllocationContext(base_disagreement_count=disagree, fitness_spread=spread)
    d = alloc.decide_agg_width(ctx, seed=seed, allowed_widths=tuple(sorted(allowed)))
    keys = {f"agg_k={k}" for k in allowed}
    assert d.agg_k in allowed and set(d.probabilities) == keys
    assert d.propensity == d.probabilities[d.action] and abs(sum(d.probabilities.values()) - 1.0) < 1e-5
    if d.policy_probabilities is not None:  # logged arm: the learned recommendation is executable too
        assert set(d.policy_probabilities) == keys and d.policy_action in keys
        assert d.policy_propensity == d.policy_probabilities[d.policy_action]
    assert verify_p16_propensity_logged([{"kind": "b3_width", **d.to_dict(), "randomized": True}]).passed
    c = alloc.decide_continue(ctx, round_index=1, seed=seed)
    assert c.propensity == c.probabilities[c.action]
    if c.policy_probabilities is not None:
        assert c.policy_propensity == c.policy_probabilities[c.policy_action] and c.enforced is False


def test_b3_purchases_are_refused_unless_executable() -> None:
    assert EXECUTABLE_PURCHASES == frozenset({"extra_replicate"})
    alloc = EpsilonRandomizedB3Allocator()
    ctx = B3AllocationContext(base_disagreement_count=2, b1_divergence_count=1)
    for kind in ("pit", "conditioned_tests", "ablation"):
        with pytest.raises(ValueError, match="not executable"):
            alloc.decide_purchase(kind, ctx, seed=1)
    with pytest.raises(ValueError, match="not executable"):
        alloc.decide_purchase("extra_replicate", ctx, seed=1, allowed_kinds={"pit"})
    with pytest.raises(ValueError, match="unknown"):
        alloc.decide_purchase("extra_replicate", ctx, seed=1, allowed_kinds={"extra_replicate", "magic"})
    with pytest.raises(ValueError, match="unknown"):
        alloc.decide_purchase("magic", ctx, seed=1)
    for seed in range(50):
        p = alloc.decide_purchase("extra_replicate", ctx, seed=seed)
        assert p.propensity == p.probabilities[p.action] and abs(sum(p.probabilities.values()) - 1.0) < 1e-6
        assert verify_p16_propensity_logged([{"kind": "b3_purchase", **p.to_dict(), "randomized": True}]).passed
    assert alloc.decide_purchase("pit", ctx, seed=1, allowed_kinds={"pit"}).purchase_kind == "pit"  # once the runner can execute it


# ── P16: the propensity must be the executed action's probability ────────────────────────────


def test_p16_catches_a_propensity_that_is_not_the_executed_actions_probability() -> None:
    probs = {"agg_k=0": 0.05, "agg_k=1": 0.9, "agg_k=2": 0.05}
    ok = {"action": "agg_k=1", "propensity": 0.9, "probabilities": probs}
    assert verify_p16_propensity_logged([ok]).passed
    assert verify_p16_propensity_logged([{**ok, "propensity": 0.9000004}]).passed  # tolerance 1e-6
    # The runner capping a sampled k=2 to k=1 while keeping the sampled propensity:
    capped = {"action": "agg_k=1", "agg_k": 1, "propensity": 0.05, "probabilities": probs}
    res = verify_p16_propensity_logged([capped])
    assert not res.passed and "not the probability of the chosen action" in res.detail
    missing = {"action": "agg_k=2", "propensity": 0.05, "probabilities": {"agg_k=0": 0.05, "agg_k=1": 0.95}}
    res = verify_p16_propensity_logged([missing])
    assert not res.passed and "missing from their probabilities" in res.detail
    vis = {"action": "view", "propensity": 0.5, "arm_probabilities": {"none": 0.4, "view": 0.6}}
    assert not verify_p16_propensity_logged([vis]).passed
    assert verify_p16_propensity_logged([{**vis, "propensity": 0.6}]).passed
    # Deterministic decisions stay exempt; expected_count still counts the randomized ones.
    assert verify_p16_propensity_logged([{**capped, "randomized": False}]).passed
    assert not verify_p16_propensity_logged([ok], expected_count=2).passed
    assert verify_p16_propensity_logged([{"action": "x", "propensity": 0.3}]).passed  # no distribution recorded


# ── Strict genericity activation ─────────────────────────────────────────────────────────────

SRC = {
    "systemprompt.md": "# Notes\nAlways reproduce the failure first.\nThe bug is in line 42 of the parser.\n",
    "guardrails.md": "- Run the module tests before finishing.\n",
}
FLAGGED = {"file": "systemprompt.md", "text": "The bug is in line 42 of the parser.", "category": "task-instance-fact"}


def _register(arch: HarnessArchive, cand: DerivedCandidate, task: str, outs=(1.0, 1.0)):
    ent, _ = arch.submit_derived_candidate(cand, origin_task_id=task, origin_group_id=f"g-{task}", declared_failure_class="partial_fix")
    arch.record_reexecution(ent.tree_id, list(outs), run_ids=[f"{task}-rx1", f"{task}-rx2"])
    return ent


def test_genericity_unverified_trees_wait_in_research_and_clean_trees_activate(tmp_path: Path) -> None:
    arch = HarnessArchive(tmp_path / "arch")
    # 1. No splitter ran.
    no_split = derive_generic_candidate(SRC, fix_identifiers=("ParserStateMachine",), task_id="t1")
    assert no_split.valid and not no_split.genericity_verified and no_split.screening["splitter_ran"] is False
    # 2. The splitter ran, but a flagged task fact survives in another file.
    leaky_src = {**SRC, "guardrails.md": SRC["guardrails.md"] + "The bug is in line 42 of the parser.\n"}
    leaky = derive_generic_candidate(leaky_src, fix_identifiers=(), task_id="t2", splitter_fn=lambda files: [FLAGGED])
    assert leaky.splitter_ran and leaky.screening["kept_flagged_spans"][0]["kept_in"] == ["guardrails.md"]
    # 3. The splitter flagged a span that cannot be applied exactly (paraphrase / whitespace).
    para = derive_generic_candidate(SRC, fix_identifiers=(), task_id="t3",
                                    splitter_fn=lambda files: [{**FLAGGED, "text": "The  bug is in line 42\nof the parser."}])
    assert para.splitter_ran and para.screening["unmatched_splitter_spans"] and not para.genericity_verified
    # 4. Model output the splitter cannot parse: the splitter did not run (not "no task facts").
    garbage = derive_generic_candidate(SRC, fix_identifiers=(), task_id="t4",
                                       splitter_fn=make_model_fact_splitter(lambda system, user: ("I cannot help.", 0.0)))
    assert garbage.screening["splitter_ran"] is False and "FactSplitterError" in garbage.screening["splitter_error"]
    # 5. Clean: the splitter ran, its flagged fact was stripped, no fix identifier remains.
    clean = derive_generic_candidate(SRC, fix_identifiers=("ParserStateMachine",), task_id="t5", splitter_fn=lambda files: [FLAGGED])
    assert clean.genericity_verified and clean.genericity_problems == ()
    assert "line 42" not in "".join(clean.generic_tree.values())
    assert clean.screening["genericity_verified"] is True and clean.screening["fix_identifiers_checked"] == 1

    ents = {name: _register(arch, c, f"task-{name}") for name, c in
            (("no_split", no_split), ("leaky", leaky), ("para", para), ("garbage", garbage), ("clean", clean))}
    res = arch.promote_block_candidates("b0")
    assert res["promoted"] == [ents["clean"].tree_id]
    for name in ("no_split", "leaky", "para", "garbage"):
        e = arch.entries[ents[name].tree_id]
        assert e.status == "research" and e.status_reason.startswith("genericity unverified: ")
        assert e.tree_id in res["genericity_unverified"] and e.tree_id in res["rejected_to_research"]
    assert "did not run" in arch.entries[ents["no_split"].tree_id].status_reason
    assert "were kept" in arch.entries[ents["leaky"].tree_id].status_reason

    # Only an explicit operator review restores an unverified tree; the review is recorded.
    tid = ents["no_split"].tree_id
    with pytest.raises(PermissionError, match="genericity"):
        arch.restore_from_research(tid)
    assert arch.entries[tid].status == "research"
    arch.restore_from_research(tid, genericity_review="op-review-17")
    reloaded = HarnessArchive(tmp_path / "arch")
    e = reloaded.entries[tid]
    assert e.status == "active" and e.genericity_verified is False and e.genericity_review["review_id"] == "op-review-17"
    assert reloaded.entries[ents["clean"].tree_id].genericity_verified is True


def test_genericity_verdict_is_recomputed_from_the_staged_screening_record() -> None:
    clean = derive_generic_candidate(SRC, fix_identifiers=(), task_id="t1", splitter_fn=lambda files: [FLAGGED])
    d = json.loads(json.dumps(clean.to_dict()))
    rebuilt = DerivedCandidate(tree_id=d["tree_id"], derived_from=d["derived_from"], source_tree=dict(SRC),
                               generic_tree=d["generic_tree"], task_facts=(), screening=d["screening"],
                               validation_errors=(), rejection_reasons=(), origin_task_id="t1")
    assert rebuilt.genericity_verified
    legacy = {k: v for k, v in d["screening"].items() if k not in ("splitter_ran", "identifier_check_ran", "kept_flagged_spans")}
    ok, problems = genericity_verdict(legacy)
    assert not ok and any("did not run" in p for p in problems)
    code = derive_generic_candidate({**SRC, "scripts/check.py": "print('ParserStateMachine')\n"},
                                    fix_identifiers=("ParserStateMachine",), task_id="t2", splitter_fn=lambda files: [])
    assert not code.valid and any("code files" in p for p in code.genericity_problems)
    code_span = derive_generic_candidate({**SRC, "scripts/check.py": "print('ok')\n"}, fix_identifiers=(), task_id="t3",
                                         splitter_fn=lambda files: [{"file": "scripts/check.py", "text": "print('ok')",
                                                                     "category": "task-instance-fact"}])
    assert code_span.valid and not code_span.genericity_verified
    assert any(u["reason"].startswith("not a text file") for u in code_span.screening["unmatched_splitter_spans"])
    with pytest.raises(FactSplitterError):
        make_model_fact_splitter(lambda s, u: ("{\"no_spans\": 1}", 0.0))({"a.md": "x"})


# ── Daily gate evidence bound to the evaluated tree ──────────────────────────────────────────


def _active(arch: HarnessArchive, text: str, task: str) -> str:
    cand = derive_generic_candidate({"systemprompt.md": text, "guardrails.md": "- Verify.\n"}, fix_identifiers=(), task_id=task,
                                    splitter_fn=lambda files: [])
    ent = _register(arch, cand, task)
    arch.promote_block_candidates(f"blk-{task}")
    assert arch.entries[ent.tree_id].status == "active"
    return ent.tree_id


def _gate(gid: str, tree_id: str, **extra) -> dict:
    return {"gate_evaluation_id": gid, "tree_id": tree_id,
            "replay_non_inferiority": {"n_tasks": 4, "delta": 0.0, "margin": 0.05, "non_inferior": True},
            "planted_controls": {"passed": 2, "total": 2}, "operator_approval_id": "op-1", **extra}


def test_daily_gate_evidence_is_bound_to_its_tree_and_config(tmp_path: Path) -> None:
    arch = HarnessArchive(tmp_path / "arch")
    a, b = _active(arch, "# A\nCheck overloads.\n", "ta"), _active(arch, "# B\nCheck callers.\n", "tb")
    assert validate_gate_evaluation({k: v for k, v in _gate("g0", a).items() if k != "tree_id"})
    assert validate_gate_evaluation(_gate("g0", a, config_digest=""))
    assert validate_gate_evaluation(_gate("g0", a, config_digest="cfg:1")) == []
    with pytest.raises(PermissionError, match="not in the archive"):
        arch.record_gate_evaluation(_gate("g-x", "gen:unknown"))

    arch.record_gate_evaluation(_gate("g-a", a, config_digest="cfg:1"))
    arch.record_gate_evaluation(_gate("g-a", a, config_digest="cfg:1"))  # identical: no-op
    with pytest.raises(PermissionError, match="different evidence"):
        arch.record_gate_evaluation(_gate("g-a", b, config_digest="cfg:1"))
    # Evidence for tree A cannot promote tree B.
    with pytest.raises(PermissionError, match="was run on tree"):
        arch.promote_daily_champion(b, gate_evidence_id="g-a", operator_approved=True)
    with pytest.raises(PermissionError, match="was run on tree"):
        arch.promote_daily_champion(b, gate_evaluation=_gate("g-a2", a), operator_approved=True)
    # A supplied config digest must match the record's.
    with pytest.raises(PermissionError, match="config digest"):
        arch.promote_daily_champion(a, gate_evidence_id="g-a", operator_approved=True, config_digest="cfg:2")
    with pytest.raises(PermissionError, match="config digest"):
        arch.promote_daily_champion(b, gate_evaluation=_gate("g-b", b), operator_approved=True, config_digest="cfg:1")
    # A direct record cannot contradict the registered evidence with the same id.
    with pytest.raises(PermissionError, match="differs from the recorded evidence"):
        arch.promote_daily_champion(a, gate_evaluation=_gate("g-a", a, config_digest="cfg:1", operator_approval_id="op-9"),
                                    operator_approved=True)
    assert arch.daily_champion_id is None
    rec = arch.promote_daily_champion(a, gate_evidence_id="g-a", operator_approved=True, config_digest="cfg:1")
    assert arch.daily_champion_id == a and rec["config_digest"] == "cfg:1" and rec["gate_evaluation"]["tree_id"] == a
    rec_b = arch.promote_daily_champion(b, gate_evaluation=_gate("g-b", b), operator_approved=True)
    assert arch.daily_champion_id == b and rec_b["config_digest"] is None


def test_c9_keys_constant_matches_the_runtime_interpretation() -> None:
    full = {"epsilon": 0.2, "temperature": 1, "arm_priors": {"view": 0.25},
            "positional_first_turn_anchor": "Inspect Belief first.", "recall_top_k": 3}
    assert set(full) == set(C9_KEYS) and validate_c9_config(full) == []
    c9 = c9_from_mapping(full)
    assert (c9.visibility.state_placement, c9.visibility.epsilon, c9.visibility.temperature, c9.visibility.arm_priors["view"],
            c9.positional_first_turn_anchor, c9.recall_top_k) == ("tail", 0.2, 1.0, 0.25, "Inspect Belief first.", 3)
    assert "state_placement" not in C9_KEYS
    for bad in ({"positional_first_turn_anchor": " padded"}, {"positional_first_turn_anchor": "two\nlines"},
                {"positional_first_turn_anchor": "x" * 301}, {"recall_top_k": 2.0}, {"epsilon": float("nan")},
                {"arm_priors": {"view": True}}, {"features": ["f"]}, {"state_placement": "tail"}, {"state_placement": "system"}):
        assert validate_c9_config(bad), bad


def test_improver_surface_text_lists_exactly_the_schema_keys_and_bounds() -> None:
    """The improver is told the exact C9/C12 schema the kernel enforces (no rejected keys advertised)."""
    from core import call_budget as C
    from core import visibility_control as V
    from core.prompts_v2 import EVOH_B_SURFACE_ADDENDUM as text

    for key in (*V.C9_KEYS, *C.C12_BOUNDS):
        assert f"`{key}`" in text, key
    for lo, hi in C.C12_BOUNDS.values():
        assert f"({lo}–{hi})" in text
    assert "coordination triggers" not in text
    assert "state_placement" not in text  # a fixed kernel setting, not an editable C9 key

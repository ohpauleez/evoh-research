"""Phase 7 L1 & L3 tests: visibility control v1 propensities/DM offline eval & D-9 ε-randomized B3."""
from __future__ import annotations

from pathlib import Path

import pytest

from core.b3_allocator import (
    DEFAULT_LAMBDA_COST,
    B3AllocationContext,
    EpsilonRandomizedB3Allocator,
)
from core.records import SplitKind
from core.registry import build_default_registry
from core.verifiers import verify_p16_propensity_logged
from core.visibility_control import (
    C9VisibilityConfig,
    VisibilityContext,
    VisibilityObservation,
    VisibilityPolicyV1,
    compute_visibility_reward,
    evaluate_visibility_offline_dm,
)


def test_phase7_l1_visibility_policy_propensities_c9_bounds_and_updates() -> None:
    # C9 bounds enforced
    with pytest.raises(ValueError, match="epsilon"):
        C9VisibilityConfig(epsilon=0.01)
    with pytest.raises(ValueError, match="prior"):
        C9VisibilityConfig(arm_priors={"none": 2.0})

    pol = VisibilityPolicyV1(c9=C9VisibilityConfig(epsilon=0.20, temperature=0.30))
    ctx = VisibilityContext(task_type="maven", band="hard", retrieval_top_score=0.7, retrieval_no_match=False)

    # Propensities are explicit mixture probabilities summing to 1.0 and reproducible by seed
    d1 = pol.decide(ctx, seed=123)
    d2 = pol.decide(ctx, seed=123)
    assert d1.action == d2.action and d1.propensity == d2.propensity
    assert abs(sum(d1.arm_probabilities.values()) - 1.0) < 1e-5
    assert verify_p16_propensity_logged([d1.to_dict()]).passed

    # Block-end update shifts preference toward the rewarding arm (DEV only)
    obs = [
        VisibilityObservation("t1", "g1", SplitKind.DEV, "view+lessons", 0.25, ctx, True, 1.0, 0.05, 0.05),
        VisibilityObservation("t2", "g2", SplitKind.DEV, "view+lessons", 0.25, ctx, True, 1.0, 0.05, 0.05),
        VisibilityObservation("t3", "g3", SplitKind.DEV, "none", 0.25, ctx, True, 0.0, 0.05, 0.05),
    ]
    pol.update_block(obs, block_id="blk-1")
    probs, means = pol.arm_probabilities(ctx)
    assert means["view+lessons"] > means["none"]
    assert probs["view+lessons"] > probs["none"]

    # Non-DEV observation rejected (P1)
    with pytest.raises(ValueError, match="P1"):
        pol.update_block(
            [VisibilityObservation("th", "gh", SplitKind.HOLDOUT, "none", 0.25, ctx, True, 1.0, 0.05, 0.05)],
            block_id="blk-bad",
        )

    # Round-trip serialization preserves exact probabilities
    pol2 = VisibilityPolicyV1.from_dict(pol.to_dict())
    assert pol2.decide(ctx, seed=123) == pol.decide(ctx, seed=123)

    # Off switch forces deterministic "none" with propensity 1.0
    pol_off = VisibilityPolicyV1(enabled=False)
    d_off = pol_off.decide(ctx, seed=9)
    assert d_off.action == "none" and d_off.propensity == 1.0

    # Reward formula: single quality term, T0-gated
    assert compute_visibility_reward(t0_passed=False, hidden_quality=1.0, run_cost_usd=0.05, stock_cost_usd=0.05) < 0.0


def test_phase7_l3_visibility_offline_dm_on_recorded_rqa1_and_experience() -> None:
    reg = build_default_registry()
    dm = evaluate_visibility_offline_dm(reg.entries(), lambda_cost=DEFAULT_LAMBDA_COST)
    assert dm["n_runs_evaluated"] >= 200
    assert dm["n_groups"] >= 15
    assert "fixed:none" in dm["policies"]
    assert "learned:contextual-v1" in dm["policies"]
    for p in dm["policies"].values():
        assert len(p["ci_95"]) == 2 and p["ci_95"][0] <= p["ci_95"][1]
    assert "system prompt" in dm["caveat"]


def test_phase7_l1_d9_epsilon_randomized_b3_allocator() -> None:
    alloc = EpsilonRandomizedB3Allocator(epsilon=0.20, mode="logged")
    ctx_fail = B3AllocationContext(
        base_disagreement_count=2,
        fitness_spread=0.4,
        probe_pass_fraction=0.5,
        b1_divergence_count=3,
        retrieval_top_score=0.6,
        lid_satisfied=True,
        parent_value=0.65,
        base_t0_all_passed=False,
    )
    dec1 = alloc.decide_agg_width(ctx_fail, seed=42)
    dec2 = alloc.decide_agg_width(ctx_fail, seed=42)
    assert dec1 == dec2
    assert dec1.agg_k in (0, 1, 2)
    assert dec1.mode == "logged"
    assert verify_p16_propensity_logged([dec1.to_dict()]).passed

    # Purchase decision also logs explicit propensity (only for purchases the runner can execute)
    pdec = alloc.decide_purchase("extra_replicate", ctx_fail, seed=42)
    assert pdec.action in ("buy:extra_replicate", "skip:extra_replicate")
    assert verify_p16_propensity_logged([pdec.to_dict()]).passed
    with pytest.raises(ValueError, match="not executable"):
        alloc.decide_purchase("pit", ctx_fail, seed=42)

    # Update with 2 blocks of DEV data switches policy to learned softmax mode
    for blk in ("blk-1", "blk-2"):
        alloc.update_block(
            block_id=blk,
            observations=[
                {"split": "DEV", "agg_k": 1, "quality": 0.9, "cost_usd": 0.5, "ctx": ctx_fail},
                {"split": "DEV", "agg_k": 0, "quality": 0.1, "cost_usd": 0.05, "ctx": ctx_fail},
            ],
        )
    assert alloc.blocks_observed == 2
    assert alloc.uses_learned_policy is True
    dec3 = alloc.decide_agg_width(ctx_fail, seed=7)
    assert verify_p16_propensity_logged([dec3.to_dict()]).passed

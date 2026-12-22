"""Decisions I, L, block size and K of 2026-12-14 (work/evoh-b/next-steps-20261211.md).

- I: run-start visibility `default-arm` mode (epsilon schedule, exploration split, C9 override, P16 exactness, the
  block-end switch rule; `softmax` unchanged; feature migration for the `command` task type).
- L: classified `research` entries, versioned genericity screen, automatic re-screen at commit step 2 (journaled), the
  epoch re-validation flag, `evoh archive rescreen`.
- Block size: warm-up blocks at the start of a stream definition, regular appended blocks, stored membership on resume.
- K: detached supervisor restart policy, heartbeat, `evoh runs status|stop|list`, PR_SET_PDEATHSIG, SIGTERM handling.
"""
from __future__ import annotations

from decimal import Decimal
import inspect
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import threading
import time
from typing import Any

import pytest

from core import archive as A
from core.archive import (
    GENERICITY_SCREEN_VERSION,
    UNVERSIONED_SCREEN,
    DerivedCandidate,
    HarnessArchive,
    classify_genericity_problems,
    infer_research_class,
)
from core.block_stream import BlockFrozenStreamRunner, BlockTaskInput, StagedTaskArtifacts, block_sizes
from core.cli import main as evoh_cli_main
from core.config import DEFAULT_SECTIONS, PACKAGE_CONFIG_PATH, load_config
from core.durable import InjectedCrash
from core.records import SplitKind
from core.verifiers import verify_p16_propensity_logged
from core.visibility_control import (
    FEATURE_NAMES,
    TASK_TYPES,
    VISIBILITY_ARMS,
    VisibilityContext,
    VisibilityObservation,
    VisibilityPolicyV1,
    VisibilitySettings,
    c9_config_from_tree,
    default_visibility_settings,
)
from core import runs as R

PKG = Path(__file__).resolve().parents[1]
CTX = VisibilityContext("maven", "band", 0.0, True)
C9_REL = "policies/c9_coordination.json"


def _pol(**kw: Any) -> VisibilityPolicyV1:
    return VisibilityPolicyV1(settings=VisibilitySettings(**kw))


def _dec_sum(probs: dict[str, float]) -> Decimal:
    return sum((Decimal(str(p)) for p in probs.values()), Decimal(0))


# ── decision I ───────────────────────────────────────────────────────────────────────────────


def test_default_arm_mode_is_the_configured_default_and_mirrors_the_built_in_section() -> None:
    s = default_visibility_settings()
    assert s == VisibilitySettings() and s.mode == "default-arm" and s.default_arm == "none"
    assert (s.epsilon_start, s.epsilon_end, s.epsilon_hold_blocks, s.epsilon_anneal_blocks, s.epsilon_min) == (0.2, 0.1, 3, 3, 0.05)
    assert dict(s.exploration_weights) == {"view": 2.0, "lessons": 2.0, "view+lessons": 1.0}
    assert (s.switch_min_rows, s.switch_confidence) == (6, 0.95)
    pkg = load_config(PACKAGE_CONFIG_PATH, isolated=True)
    assert VisibilitySettings.from_mapping(pkg.section("visibility")) == s
    for bad in ({"mode": "greedy"}, {"default_arm": "all"}, {"bogus": 1}, {"exploration_weights": {"x": 1}},
                {"switch_confidence": 1.0}, {"epsilon_start": "0.2"}):
        with pytest.raises(ValueError, match=r"\[visibility\]"):
            VisibilitySettings.from_mapping(bad)


def test_default_arm_probabilities_are_exact_with_the_2_2_1_split() -> None:
    pol = _pol()
    for block, eps in ((1, Decimal("0.2")), (4, Decimal("0.175")), (6, Decimal("0.1"))):
        pol.block_index = block
        probs, _ = pol.arm_probabilities(CTX)
        assert _dec_sum(probs) == Decimal(1), probs  # exactly 1 (multiples of 1e-6)
        assert Decimal(str(probs["none"])) == 1 - eps
        assert probs["view"] == probs["lessons"] == 2 * probs["view+lessons"]
        assert Decimal(str(probs["view"])) + Decimal(str(probs["lessons"])) + Decimal(str(probs["view+lessons"])) == eps
    pol.block_index = 1
    assert pol.arm_probabilities(CTX)[0] == {"none": 0.8, "view": 0.08, "lessons": 0.08, "view+lessons": 0.04}
    # Only executable arms: the restricted mixture keeps the default mass; a single arm takes everything.
    assert pol.arm_probabilities(CTX, allowed_arms=("none", "view"))[0] == {"none": 0.8, "view": 0.2}
    assert pol.arm_probabilities(CTX, allowed_arms=("view",))[0] == {"view": 1.0}
    off = VisibilityPolicyV1(settings=VisibilitySettings(), enabled=False).decide(CTX, seed=1)
    assert off.action == "none" and off.propensity == 1.0


def test_epsilon_schedule_blocks_1_to_8_cosine_midpoint_and_floors() -> None:
    s = VisibilitySettings()
    got = [round(s.scheduled_epsilon(b)[0], 6) for b in range(1, 9)]
    assert got == [0.2, 0.2, 0.2, 0.175, 0.125, 0.1, 0.1, 0.1]
    assert [s.scheduled_epsilon(b)[1] for b in (1, 3, 4, 6, 7)] == ["hold", "hold", "anneal", "anneal", "end"]
    # The cosine midpoint is the mean of start and end (EvoHarness-RL's (1 + cos(pi t)) / 2 form).
    two = VisibilitySettings(epsilon_anneal_blocks=2)
    assert abs(two.scheduled_epsilon(4)[0] - 0.15) < 1e-12 and two.scheduled_epsilon(5)[0] == 0.1
    # Floors: never below epsilon_min nor the C9 lower bound (0.05).
    low = _pol(epsilon_end=0.01)
    low.block_index = 8
    assert low.epsilon() == (0.05, "schedule:end+floor")
    high_floor = _pol(epsilon_min=0.15)
    high_floor.block_index = 7
    assert high_floor.epsilon() == (0.15, "schedule:end+floor")
    assert _pol(epsilon_min=0.0).settings.epsilon_floor == 0.05
    unset = _pol()
    assert unset.block_index is None and unset.epsilon() == (0.2, "schedule:hold")  # no block index: block 1


def test_c9_epsilon_replaces_the_schedule_and_every_decision_logs_its_basis() -> None:
    pol = _pol()
    pol.block_index = 7
    before = pol.to_dict()
    plain = pol.decide(CTX, seed=3)
    rec = plain.to_dict()
    for key in ("arm_probabilities", "epsilon", "epsilon_source", "mode", "default_arm", "block_index", "policy_version", "propensity"):
        assert key in rec
    assert (rec["mode"], rec["epsilon"], rec["epsilon_source"], rec["default_arm"], rec["block_index"]) == (
        "default-arm", 0.1, "schedule:end", "none", 7)
    tree = {C9_REL: json.dumps({"epsilon": 0.3})}
    tp = pol.with_c9(c9_config_from_tree(tree))
    d = tp.decide(CTX, seed=3)
    assert (d.epsilon, d.epsilon_source) == (0.3, "c9") and d.arm_probabilities["none"] == 0.7
    assert d.block_index == 7 and d.c9_version != plain.c9_version
    # A C9 document without `epsilon` keeps the scheduled value (priors do not enter this mode).
    priors_only = pol.with_c9(c9_config_from_tree({C9_REL: json.dumps({"arm_priors": {"view": 0.5}})})).decide(CTX, seed=3)
    assert (priors_only.epsilon, priors_only.epsilon_source) == (0.1, "schedule:end")
    assert priors_only.arm_probabilities == plain.arm_probabilities
    assert pol.to_dict() == before and pol.c9.explicit_keys == frozenset()  # the original is never changed by with_c9


def test_p16_logged_propensity_is_the_executed_arms_mixture_probability() -> None:
    pol = _pol()
    pol.block_index = 2
    counts = {a: 0 for a in VISIBILITY_ARMS}
    n = 4000
    for seed in range(n):
        d = pol.decide(CTX, seed=seed)
        assert d == pol.decide(CTX, seed=seed)
        assert d.propensity == d.arm_probabilities[d.action]
        assert verify_p16_propensity_logged([{"kind": "visibility", **d.to_dict(), "randomized": True}], expected_count=1).passed
        counts[d.action] += 1
    probs = pol.arm_probabilities(CTX)[0]
    for a in VISIBILITY_ARMS:
        assert abs(counts[a] / n - probs[a]) < 0.03, (a, counts)
    restricted = pol.decide(CTX, seed=11, allowed_arms=("none", "view"))
    assert restricted.propensity == restricted.arm_probabilities[restricted.action] and set(restricted.arm_probabilities) == {"none", "view"}


def _obs(arm: str, q: float, prop: float, i: int) -> VisibilityObservation:
    return VisibilityObservation(f"t{arm}{i}", f"g{arm}{i}", SplitKind.DEV, arm, prop, CTX, True, q, 0.05, 0.05)


def test_switch_rule_needs_significance_and_enough_rows() -> None:
    # A clear difference with 6 settled rows each: `view` replaces `none` at the block-end refit.
    pol = _pol()
    obs = [_obs("none", 0.2 + 0.01 * (i % 3), 0.8, i) for i in range(12)] + [_obs("view", 0.9 - 0.01 * (i % 2), 0.08, i) for i in range(6)]
    v0 = pol.version
    pol.update_block(obs, block_id="block-001")
    sw = pol.last_switch
    assert sw["switched"] and sw["default_before"] == "none" and sw["default_after"] == "view" and pol.default_arm == "view"
    assert sw["comparisons"]["view"]["lower_bound"] > 0 and sw["rule"]["estimator"] == "hajek-ipw-difference"
    assert abs(sw["rule"]["z"] - 1.644854) < 1e-5 and pol.switch_history == [
        {"block": "block-001", "default_before": "none", "default_after": "view"}]
    assert pol.version != v0
    pol.block_index = 1
    assert pol.arm_probabilities(CTX)[0]["view"] == 0.8  # the new default gets 1 - epsilon
    # `none` (missing from the weight table) gets the largest weight: none 2 : lessons 2 : view+lessons 1.
    p = pol.arm_probabilities(CTX)[0]
    assert p["none"] == p["lessons"] == 2 * p["view+lessons"]
    loaded = VisibilityPolicyV1.from_dict(pol.to_dict())
    assert loaded.default_arm == "view" and loaded.switch_history == pol.switch_history
    # A configured default never overrides a learned switch.
    assert loaded.configure(VisibilitySettings()).default_arm == "view"

    # Not significant: noisy rewards with a small mean difference.
    noisy = _pol()
    noisy.update_block([_obs("none", (0.0, 1.0)[i % 2], 0.8, i) for i in range(10)]
                       + [_obs("view", (0.0, 1.0, 1.0)[i % 3], 0.08, i) for i in range(6)], block_id="block-001")
    assert not noisy.last_switch["switched"] and noisy.default_arm == "none"
    assert noisy.last_switch["comparisons"]["view"]["eligible"] is False

    # Too few rows: five settled `view` rows never switch, however large the difference.
    few = _pol()
    few.update_block([_obs("none", 0.1, 0.8, i) for i in range(10)] + [_obs("view", 1.0, 0.08, i) for i in range(5)], block_id="b")
    assert not few.last_switch["switched"] and "too few" in few.last_switch["comparisons"]["view"]["reason"]


def test_softmax_mode_is_unchanged_and_legacy_states_load_as_softmax() -> None:
    legacy = VisibilityPolicyV1()
    soft = _pol(mode="softmax")
    obs = [_obs(VISIBILITY_ARMS[i % 4], (i % 3) / 2, 0.25, i) for i in range(16)]
    legacy.update_block(obs, block_id="b1")
    soft.update_block(obs, block_id="b1")
    assert legacy.mode == soft.mode == "softmax" and soft.last_switch is None
    for seed in range(20):
        a, b = legacy.decide(CTX, seed=seed), soft.decide(CTX, seed=seed)
        assert (a.action, a.propensity, a.arm_probabilities) == (b.action, b.propensity, b.arm_probabilities)
        assert a.epsilon == 0.15 and a.epsilon_source == "c9-default"
    old = legacy.to_dict()
    for k in ("mode", "settings", "default_arm", "rows", "switch_history", "last_switch"):
        old.pop(k)
    assert VisibilityPolicyV1.from_dict(old).mode == "softmax"
    assert VisibilityPolicyV1.from_dict(old).decide(CTX, seed=4).arm_probabilities == legacy.decide(CTX, seed=4).arm_probabilities


def test_command_task_type_and_exact_migration_of_older_feature_sets() -> None:
    assert "command" in TASK_TYPES and "task_type=command" in FEATURE_NAMES
    cmd = VisibilityContext("command", "band", 0.0, True)
    assert cmd.as_vector()[FEATURE_NAMES.index("task_type=command")] == 1.0
    pol = VisibilityPolicyV1()
    pol.update_block([_obs(VISIBILITY_ARMS[i % 4], (i % 3) / 2, 0.25, i) for i in range(12)], block_id="b1")
    full = pol.to_dict()
    drop = FEATURE_NAMES.index("task_type=command")
    old = json.loads(json.dumps(full))
    old["feature_names"] = [n for n in FEATURE_NAMES if n != "task_type=command"]
    for a in VISIBILITY_ARMS:
        old["xtx"][a] = [[v for j, v in enumerate(row) if j != drop] for i, row in enumerate(old["xtx"][a]) if i != drop]
        old["xty"][a] = [v for j, v in enumerate(old["xty"][a]) if j != drop]
    migrated = VisibilityPolicyV1.from_dict(old)
    assert migrated.version.endswith(":features-migrated")
    assert migrated._model.xtx == pol._model.xtx and migrated._model.xty == pol._model.xty  # exact
    assert migrated.predict_means(CTX) == pol.predict_means(CTX)
    alien = dict(old, feature_names=["intercept", "something_else"])
    assert VisibilityPolicyV1.from_dict(alien).version.endswith(":reset-feature-change")


def test_research_defaults_are_gone_and_offline_evaluation_takes_explicit_paths(tmp_path: Path) -> None:
    import core.visibility_control as V

    assert not hasattr(V, "DEFAULT_VISIBILITY_OUT") and not hasattr(V, "P_TRACK_ASSIGNMENT_DIR")
    assert inspect.signature(V.write_visibility_offline_report).parameters["out_dir"].default is inspect.Parameter.empty
    with pytest.raises(SystemExit):
        V.main(["offline-eval"])  # --out is required
    adir = tmp_path / "assign"
    adir.mkdir()
    (adir / "m.json").write_text(json.dumps({"assignments": [{"task_ids": ["t1"], "band": "hard", "source": "fault"}]}))
    assert V._task_covariates([adir]) == {"t1": {"band": "hard", "source": "fault"}} and V._task_covariates() == {}


def test_stream_policies_follow_the_settings_and_snapshots_carry_the_block_index(tmp_path: Path) -> None:
    s = BlockFrozenStreamRunner(out_dir=tmp_path / "s", block_size=1, clock=lambda: 1_000.0, require_manifest=False)
    assert s.visibility.mode == "default-arm" and s.visibility.settings == VisibilitySettings()
    snap = s.take_block_snapshot(0, "block-000")
    pol = snap.visibility_policy()
    assert pol.block_index == 1 and pol.mode == "default-arm"
    from tests.test_b_design_conformance import _art

    vd = {"action": "view", "propensity": 0.08, "context": {"task_type": "maven", "band": "band"}}
    summary = s.commit_block_atomic(0, "block-000", [_art("t1", 1.0, visibility_decision=vd)])
    assert summary["visibility_default_arm"]["mode"] == "default-arm"
    assert summary["visibility_default_arm"]["switch"]["switched"] is False
    assert s.take_block_snapshot(1, "block-001").visibility_policy().block_index == 2
    soft = BlockFrozenStreamRunner(out_dir=tmp_path / "soft", visibility_settings={"mode": "softmax"}, require_manifest=False)
    assert soft.visibility.mode == "softmax"


# ── block size: warm-up ──────────────────────────────────────────────────────────────────────


def _bt(i: int) -> BlockTaskInput:
    return BlockTaskInput(f"t{i:02d}", f"g{i:02d}", float(i), SplitKind.DEV, "band", "u", {})


def test_block_sizes_with_warm_up_and_the_configured_defaults() -> None:
    sizes = block_sizes(60, 4, 3, 2)
    assert sizes[:4] == [2, 2, 2, 4] and sum(sizes) == 60 and len(sizes) == 17 and sizes[-1] == 2
    assert block_sizes(60, 4) == [4] * 15 and block_sizes(3, 4, 3, 2) == [2, 1] and block_sizes(0, 4, 3, 2) == []
    assert DEFAULT_SECTIONS["stream"]["warmup_blocks"] == 3 and DEFAULT_SECTIONS["stream"]["warmup_block_size"] == 0
    pkg = load_config(PACKAGE_CONFIG_PATH, isolated=True).section("stream")
    assert (pkg["warmup_blocks"], pkg["warmup_block_size"], pkg["block_size"]) == (3, 0, 0)


def test_warm_up_applies_to_a_new_definition_append_adds_regular_blocks_resume_keeps_membership(tmp_path: Path) -> None:
    s = BlockFrozenStreamRunner(out_dir=tmp_path / "s", block_size=4, parallel=2, warmup_blocks=3, warmup_block_size=0,
                                require_manifest=False)
    d = s.define([_bt(i) for i in range(10)])
    assert [len(b["tasks"]) for b in d["blocks"]] == [2, 2, 2, 4]  # warm-up size 0: one wave (parallel = 2)
    assert [t["task_id"] for t in d["blocks"][0]["tasks"]] == ["t00", "t01"]
    d2 = s.define([_bt(i) for i in range(10, 15)], append=True)
    assert [len(b["tasks"]) for b in d2["blocks"]] == [2, 2, 2, 4, 4, 1]  # appended: regular blocks only
    assert [b["block_id"] for b in d2["blocks"]][-2:] == ["block-004", "block-005"]
    # A resume with other block settings re-reads the stored membership.
    again = BlockFrozenStreamRunner(out_dir=tmp_path / "s", block_size=4, parallel=3, warmup_blocks=1, warmup_block_size=5,
                                    require_manifest=False)
    assert again.define([_bt(i) for i in range(15)])["blocks"] == d2["blocks"]
    explicit = BlockFrozenStreamRunner(out_dir=tmp_path / "e", block_size=4, parallel=2, warmup_blocks=2, warmup_block_size=1,
                                       require_manifest=False)
    assert [len(b["tasks"]) for b in explicit.define([_bt(i) for i in range(7)])["blocks"]] == [1, 1, 4, 1]


def test_stream_plan_shows_the_warm_up_blocks(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    from core.evoh_b_cli import _planned_blocks

    assert _planned_blocks([f"t{i}" for i in range(9)], 4, {"warmup_blocks": 3, "warmup_block_size": 0, "parallel": 2}) == [
        ["t0", "t1"], ["t2", "t3"], ["t4", "t5"], ["t6", "t7", "t8"]]
    assert _planned_blocks(["a", "b", "c"], 4, {"warmup_blocks": 0, "warmup_block_size": 0, "parallel": 2}) == [["a", "b", "c"]]


# ── decision L ───────────────────────────────────────────────────────────────────────────────

GOOD_TREE = {"guardrails.md": "- Reproduce the reported failure before editing.\n- Run the module's tests after the change.\n"}


def _candidate(tree: dict[str, str], tag: str, *, splitter_ran: bool = False, residual: bool = False) -> DerivedCandidate:
    screening = {"splitter_ran": splitter_ran, "identifier_check_ran": True, "code_identifier_hits": [], "unmatched_splitter_spans": [],
                 "residual_identifiers": [{"file": "guardrails.md", "hit": "FooBar"}] if residual else [], "kept_flagged_spans": []}
    if not splitter_ran:
        screening["splitter_error"] = "FactSplitterError: unparseable splitter answer"
    return DerivedCandidate(tree_id=f"gen:{tag:0<16}", derived_from=f"src:{tag:0<16}", source_tree=dict(tree), generic_tree=dict(tree),
                            task_facts=(), screening=screening, validation_errors=(), rejection_reasons=(), origin_task_id=f"task-{tag}")


def _research(arch: HarnessArchive, tag: str, *, tree: dict[str, str] | None = None, epoch: str = "epoch:a", residual: bool = False,
              outcomes: tuple[float, ...] = (1.0, 1.0), block: str = "blk-old") -> str:
    tree = dict(tree or {k: v.replace("tests", f"tests ({tag})") for k, v in GOOD_TREE.items()})
    ent, _ = arch.submit_derived_candidate(_candidate(tree, tag, residual=residual), origin_task_id=f"task-{tag}",
                                           origin_group_id=f"grp-{tag}", epoch=epoch)
    arch.record_reexecution(ent.tree_id, list(outcomes), reexecution_id=f"rx:{tag}")
    arch.promote_block_candidates(f"{block}-{tag}")
    return ent.tree_id


def test_research_classes_on_promotion_eviction_and_inference_for_older_states(tmp_path: Path) -> None:
    arch = HarnessArchive(tmp_path / "a")
    defect = _research(arch, "d1")
    unverified = arch.submit_derived_candidate(_candidate(GOOD_TREE, "u1", splitter_ran=True, residual=True), origin_task_id="task-u1",
                                               origin_group_id="g")[0].tree_id
    arch.record_reexecution(unverified, [1.0, 1.0], reexecution_id="rx:u1")
    weak = arch.submit_derived_candidate(_candidate({"guardrails.md": "- Weak rule.\n"}, "w1", splitter_ran=True), origin_task_id="task-w1",
                                         origin_group_id="g")[0].tree_id
    arch.record_reexecution(weak, [0.0, 0.0], reexecution_id="rx:w1")
    arch.promote_block_candidates("blk-1", epoch="epoch:z")
    e = arch.entries
    assert (e[defect].research_class, e[unverified].research_class, e[weak].research_class) == ("defect", "screen_unverified", "below_threshold")
    assert e[unverified].judged_epoch == "epoch:z" and e[unverified].research_since == "blk-1" and not e[unverified].research_class_inferred
    assert e[defect].screen_version == UNVERSIONED_SCREEN  # its screening record carried no version
    victim = e[weak]
    victim.status = "active"
    arch._evict(victim, "stratum cap 3 in x")
    arch.save()
    assert victim.status == "research" and victim.research_class == "evicted"
    assert infer_research_class("evicted: global cap 24") == "evicted"
    assert infer_research_class("genericity unverified: the fact splitter did not run (X)") == "defect"
    assert infer_research_class("genericity unverified: 2 fix identifier(s) remain in prose ['Foo']") == "screen_unverified"
    assert infer_research_class("own re-execution score 0.0 < 0.5") == "below_threshold"
    assert infer_research_class("P19 ...: 1 valid re-execution replicate(s), 2 required; genericity unverified: x") == "below_threshold"
    assert classify_genericity_problems(["1 flagged task-fact span(s) could not be applied exactly"]) == "defect"
    # An archive written before classes: classified on load from `status_reason`, flagged as inferred.
    raw = json.loads((tmp_path / "a" / "archive.json").read_text())
    for d in raw["entries"].values():
        for k in ("research_class", "research_class_inferred", "research_since", "screen_version", "judged_epoch", "rescreens",
                  "revalidate_epoch", "unvalidated_for_epoch"):
            d.pop(k, None)
        for der in d.get("derivations") or ():
            (der.get("screening") or {}).pop("screen_version", None)
    (tmp_path / "old").mkdir()
    (tmp_path / "old" / "archive.json").write_text(json.dumps(raw))
    old = HarnessArchive(tmp_path / "old").entries
    assert old[defect].research_class == "defect" and old[defect].research_class_inferred
    assert old[unverified].research_class == "screen_unverified" and old[weak].research_class == "evicted"
    assert old[defect].screen_version == UNVERSIONED_SCREEN and old[defect].judged_epoch == "epoch:a"
    assert not old[defect].rescreens


def test_rescreen_eligibility_by_class_and_version_oldest_first(tmp_path: Path) -> None:
    arch = HarnessArchive(tmp_path / "a")
    ids = [_research(arch, f"d{i}") for i in range(5)]
    for n, tid in enumerate(ids):
        arch.entries[tid].created_at = f"2026-12-0{n + 1}T00:00:00Z"
    weak = _research(arch, "w", outcomes=(0.0, 0.0))
    current = _research(arch, "c")
    arch.entries[current].screen_version = GENERICITY_SCREEN_VERSION
    arch.entries[ids[4]].research_class = "evicted"
    elig = [e.tree_id for e in arch.rescreen_eligible(classes=("defect", "screen_unverified"))]
    assert elig == ids[:4]  # oldest first; never below_threshold, evicted or the current screen version
    assert weak not in elig and current not in elig
    assert [e.tree_id for e in arch.rescreen_eligible(classes=("defect", "below_threshold", "evicted"))] == ids[:4]
    assert arch.rescreen_eligible(classes=("screen_unverified",)) == []


def _seeded_stream(tmp_path: Path, *, n: int = 4, epoch: str = "epoch:a", splitter: Any = None, archive_settings: Any = None,
                   residual: bool = False) -> tuple[BlockFrozenStreamRunner, list[str]]:
    s = BlockFrozenStreamRunner(out_dir=tmp_path / "s", block_size=1, clock=lambda: 1_000.0, require_manifest=False, infra_epoch=epoch,
                                rescreen_splitter_factory=splitter, archive_settings=archive_settings)
    arch = HarnessArchive(s.current_dir() / "archive")  # seeding v0 directly (tests only)
    ids = []
    for i in range(n):
        ids.append(_research(arch, f"r{i}", epoch="epoch:a", residual=residual))
        arch.entries[ids[-1]].created_at = f"2026-12-0{i + 1}T00:00:00Z"
    arch.save()
    s._current_cache = None
    s._origin_fix_identifiers = lambda task_id: (["FooBar"], None)  # type: ignore[method-assign]
    return s, ids


class _CountingSplitter:
    def __init__(self, spans: list[dict[str, str]] | None = None) -> None:
        self.calls = 0
        self.spans = spans or []

    def factory(self, repo: str) -> Any:
        def split(files: Any) -> list[dict[str, str]]:
            self.calls += 1
            return list(self.spans)

        return split


def _block(task: str = "t-new") -> list[StagedTaskArtifacts]:
    from tests.test_b_design_conformance import _art

    return [_art(task, 1.0)]


def test_commit_rescreens_at_most_three_oldest_first_and_passing_entries_meet_the_promotion_rules(tmp_path: Path) -> None:
    sp = _CountingSplitter()
    s, ids = _seeded_stream(tmp_path, splitter=sp.factory, epoch="epoch:a")
    s.take_block_snapshot(0, "block-000")
    summary = s.commit_block_atomic(0, "block-000", _block())
    rs = summary["archive_rescreen"]
    assert rs["screen_version"] == GENERICITY_SCREEN_VERSION and rs["limit"] == 3
    assert [d["tree_id"] for d in rs["rescreened"]] == ids[:3] and rs["deferred"] == ids[3:] and rs["passed"] == ids[:3]
    assert sp.calls == 3
    arch = s.archive
    for tid in ids[:3]:
        e = arch.entries[tid]
        assert e.status == "active" and e.screen_version == GENERICITY_SCREEN_VERSION and e.genericity_verified
        assert f"rescreened:{UNVERSIONED_SCREEN}→{GENERICITY_SCREEN_VERSION}" in e.status_reason
        assert e.rescreens[-1]["passed"] and e.rescreens[-1]["class_before"] == "defect"
    assert set(summary["archive_promotion"]["promoted"]) == set(ids[:3])
    assert arch.entries[ids[3]].status == "research" and arch.entries[ids[3]].screen_version == UNVERSIONED_SCREEN
    s.take_block_snapshot(1, "block-001")
    nxt = s.commit_block_atomic(1, "block-001", _block("t-new2"))
    assert [d["tree_id"] for d in nxt["archive_rescreen"]["rescreened"]] == ids[3:]
    assert nxt["archive_rescreen"]["eligible"] == ids[3:]


def test_a_failing_rescreen_stays_in_research_with_the_reason_and_is_not_retried(tmp_path: Path) -> None:
    sp = _CountingSplitter()
    s, ids = _seeded_stream(tmp_path, n=1, splitter=sp.factory, residual=False)
    arch = HarnessArchive(s.current_dir() / "archive")
    tid = ids[0]
    arch.entries[tid].tree = {"guardrails.md": "- FooBar.parse drops the sign: check it first.\n- Run the tests.\n"}
    arch.save()
    s._current_cache = None
    s.take_block_snapshot(0, "block-000")
    summary = s.commit_block_atomic(0, "block-000", _block())
    dec = summary["archive_rescreen"]["rescreened"][0]
    assert not dec["passed"] and summary["archive_rescreen"]["failed"] == [tid]
    e = s.archive.entries[tid]
    assert e.status == "research" and e.status_reason.startswith(f"rescreen {UNVERSIONED_SCREEN}→{GENERICITY_SCREEN_VERSION} failed: ")
    assert e.research_class in ("screen_unverified", "defect") and e.screen_version == GENERICITY_SCREEN_VERSION
    assert "changes the tree" in e.status_reason  # the screen would strip the FooBar line: the tree has no evidence for that
    s.take_block_snapshot(1, "block-001")
    assert s.commit_block_atomic(1, "block-001", _block("t2"))["archive_rescreen"]["rescreened"] == []  # judged under the current version
    assert tid in s.archive.entries  # never deleted
    # Without a splitter (a mock stream), the screen cannot verify: the entry stays, class defect.
    s2, ids2 = _seeded_stream(tmp_path / "nosplit", n=1, splitter=None)
    s2.take_block_snapshot(0, "block-000")
    d2 = s2.commit_block_atomic(0, "block-000", _block())["archive_rescreen"]["rescreened"][0]
    assert not d2["passed"] and any("did not run" in p for p in d2["problems"])
    assert s2.archive.entries[ids2[0]].research_class == "defect"


def test_rescreen_can_be_switched_off_and_inputs_unavailable_fail_without_a_model_call(tmp_path: Path) -> None:
    sp = _CountingSplitter()
    off, _ = _seeded_stream(tmp_path / "off", n=1, splitter=sp.factory, archive_settings={"rescreen_research": False})
    off.take_block_snapshot(0, "block-000")
    assert "archive_rescreen" not in off.commit_block_atomic(0, "block-000", _block())
    s, ids = _seeded_stream(tmp_path / "missing", n=1, splitter=sp.factory)
    s._origin_fix_identifiers = lambda task_id: (None, "origin task task-r0 is not under the stream's task roots")  # type: ignore[method-assign]
    s.take_block_snapshot(0, "block-000")
    dec = s.commit_block_atomic(0, "block-000", _block())["archive_rescreen"]["rescreened"][0]
    assert not dec["passed"] and "inputs unavailable" in dec["problems"][0] and sp.calls == 0
    assert s.archive.entries[ids[0]].research_class == "defect"


def test_origin_fix_identifiers_open_only_routed_dev_bundles(tmp_path: Path) -> None:
    from tests.support.synthetic_manifest import write_synthetic_manifest

    root = tmp_path / "tasks"
    (root / "dev-1").mkdir(parents=True)
    (root / "held-1").mkdir(parents=True)
    m = write_synthetic_manifest(tmp_path / "m.json", ["dev-1"], holdout=["held-1"])
    s = BlockFrozenStreamRunner(out_dir=tmp_path / "s", task_roots=[root], manifest_paths=[m])
    assert s._origin_fix_identifiers("dev-1") == ([], None)  # no task_meta.json: no fix identifiers, as at derivation
    ids, err = s._origin_fix_identifiers("held-1")
    assert ids is None and "never opened" in err
    assert s._origin_fix_identifiers("nope")[0] is None


def test_a_crashed_commit_replays_the_journaled_rescreen_splitter_call(tmp_path: Path) -> None:
    sp = _CountingSplitter()
    s, ids = _seeded_stream(tmp_path, n=2, splitter=sp.factory)
    s.take_block_snapshot(0, "block-000")
    with pytest.raises(InjectedCrash):
        s.commit_block_atomic(0, "block-000", _block(), fail_after_step=2)
    assert sp.calls == 2 and s.blocks_committed() == 0
    journal = [json.loads(ln) for ln in (s.blocks_dir / "block-000" / "decisions.jsonl").read_text().splitlines()]
    assert sum(1 for r in journal if r["role"] == "fact_splitter") == 2

    class _Forbidden:
        def factory(self, repo: str) -> Any:
            raise AssertionError("a journaled splitter answer was bought again")

    s.rescreen_splitter_factory = _Forbidden().factory
    summary = s.commit_block_atomic(0, "block-000", _block())
    assert summary["archive_rescreen"]["passed"] == ids and summary["commit_decisions"]["replayed"] >= 2
    assert summary["commit_decisions"]["called"] == 0


def test_an_entry_from_another_epoch_needs_fresh_reexecutions_before_promotion(tmp_path: Path) -> None:
    sp = _CountingSplitter()
    s, ids = _seeded_stream(tmp_path, n=1, splitter=sp.factory, epoch="epoch:b")
    s.take_block_snapshot(0, "block-000")
    summary = s.commit_block_atomic(0, "block-000", _block())
    dec = summary["archive_rescreen"]["rescreened"][0]
    assert dec["passed"] and dec["unvalidated_for_epoch"] == "epoch:b"
    e = s.archive.entries[ids[0]]
    assert e.status == "research" and e.unvalidated_for_epoch and e.research_class == "below_threshold"
    assert "unvalidated_for_epoch epoch:b: 0 fresh valid re-execution replicate(s)" in e.status_reason
    assert e.to_dict()["unvalidated_for_epoch"] is True
    # Two fresh replicates under the new epoch make it promotable (and validated for that epoch).
    arch = HarnessArchive(tmp_path / "copy")
    shutil.copy(s.current_dir() / "archive" / "archive.json", tmp_path / "copy" / "archive.json")
    arch = HarnessArchive(tmp_path / "copy")
    ent = arch.entries[ids[0]]
    ent.status = "candidate"
    arch.record_reexecution(ent.tree_id, [1.0, 1.0], reexecution_id="rx:fresh", epoch="epoch:b")
    assert arch.promote_block_candidates("blk-fresh", epoch="epoch:b")["promoted"] == [ent.tree_id]
    assert ent.epoch == "epoch:b" and not ent.unvalidated_for_epoch


def test_archive_rescreen_command_dry_run_and_operator_version(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    s, ids = _seeded_stream(tmp_path, n=2, splitter=None)
    root = str(s.out_dir)
    assert evoh_cli_main(["archive", "rescreen", "--root", root, "--dry-run"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["dry_run"] and [r["tree_id"] for r in plan["would_rescreen"]] == ids
    assert plan["screen_version"] == GENERICITY_SCREEN_VERSION and s.current_index() == 0  # nothing written
    assert evoh_cli_main(["archive", "list", "--root", root]) == 0
    listed = json.loads(capsys.readouterr().out)["research"]
    assert {r["research_class"] for r in listed} == {"defect"}
    # A real run publishes an operator version (no splitter on this stream: the screen cannot verify; entries stay).
    assert evoh_cli_main(["archive", "rescreen", "--root", root, "--limit", "1"]) == 0
    rec = json.loads(capsys.readouterr().out)
    assert rec["action"] == "rescreen" and rec["state_version"] == "v0001"
    meta = json.loads((s.state_root / "v0001" / "commit.json").read_text())
    assert meta["kind"] == "operator" and meta["action"] == "rescreen" and meta["result"]["failed"] == ids[:1]
    again = BlockFrozenStreamRunner(out_dir=s.out_dir, require_manifest=False)
    assert again.archive.entries[ids[0]].screen_version == GENERICITY_SCREEN_VERSION
    assert again.archive.entries[ids[1]].screen_version == UNVERSIONED_SCREEN
    with pytest.raises(SystemExit, match="stream directory"):
        evoh_cli_main(["archive", "rescreen", "--root", str(s.current_dir() / "archive")])


def test_operator_rescreen_with_a_splitter_promotes_and_journals(tmp_path: Path) -> None:
    sp = _CountingSplitter()
    s, ids = _seeded_stream(tmp_path, n=1, splitter=sp.factory)
    rec = s.rescreen_research(tree_ids=ids)
    assert rec["result"]["passed"] == ids and rec["result"]["promotion"]["promoted"] == ids and sp.calls == 1
    assert (s.out_dir / "operator" / "v0001-rescreen" / "decisions.jsonl").is_file()
    assert s.archive.entries[ids[0]].status == "active"
    with pytest.raises(ValueError, match="not research entries"):
        s.rescreen_research(tree_ids=ids)


# Bump GENERICITY_SCREEN_VERSION whenever the screen changes (research entries are then re-screened), and record the
# new digest here. Profile genericity data (`policies/profiles/*.toml`) changes need a bump too.
SCREEN_SOURCE_DIGESTS = {"gscreen/v1": "7bc1f499d6cc6cd3", "gscreen/v2": "bc66a25ef812d28f", "gscreen/v3": "66234e6c84cd8185",
                         "gscreen/v4": "2a6b05d7e089c7fe"}


def test_the_screen_version_is_bumped_when_the_screen_changes() -> None:
    import hashlib

    parts = (A._screen_tree, A.genericity_verdict, A.ScreeningOutcome, A._find_commit_or_issue, A._tidy_redacted, A._soft,
             A._without_tag_markers, A.normalize_split_category)
    if GENERICITY_SCREEN_VERSION not in ("gscreen/v1", "gscreen/v2", "gscreen/v3"):
        # gscreen/v4: the delta screening of program files and the hooks policy is part of the screen.
        parts += (A._delta_prose, A._delta_screened, A._delta_bases, A._seed_program_files)
    src = "".join(inspect.getsource(f) for f in parts) + repr([p.pattern for p in A._COMMIT_OR_ISSUE_RES])
    digest = hashlib.sha256(src.encode()).hexdigest()[:16]
    assert GENERICITY_SCREEN_VERSION in SCREEN_SOURCE_DIGESTS, "record the new screen version's digest here"
    assert digest == SCREEN_SOURCE_DIGESTS[GENERICITY_SCREEN_VERSION], (
        f"the genericity screen changed ({digest}): bump GENERICITY_SCREEN_VERSION in core/archive.py and record the digest")


# ── decision K ───────────────────────────────────────────────────────────────────────────────

FAKE_STREAM = r'''
import json, signal, sys, time
from pathlib import Path
out = Path(sys.argv[1]); plan = json.loads(sys.argv[2])
counter = out / "fake_attempts"
n = int(counter.read_text()) if counter.exists() else 0
counter.write_text(str(n + 1))
step = plan[min(n, len(plan) - 1)]
if step.get("progress"):
    st = out / "state"; cur = st / "CURRENT"
    k = int(cur.read_text().strip()[1:]) if cur.exists() else 0
    (st / f"v{k + 1:04d}").mkdir(parents=True, exist_ok=True)
    (st / f"v{k + 1:04d}" / "commit.json").write_text(json.dumps({"blocks_committed": k + 1}))
    cur.write_text(f"v{k + 1:04d}\n")
if step.get("sleep"):
    if step.get("ignore_term"):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    else:
        signal.signal(signal.SIGTERM, lambda s, f: (print("fake stream: SIGTERM, stopping cleanly", flush=True), sys.exit(143)))
    (out / "heartbeat.json").write_text(json.dumps({"pid": __import__("os").getpid(), "updated_at_epoch": time.time(),
                                                     "host": __import__("socket").gethostname()}))
    time.sleep(step["sleep"])
print(f"fake stream attempt {n + 1} exits {step['rc']}", flush=True)
sys.exit(step["rc"])
'''


def _fake(tmp_path: Path) -> Path:
    p = tmp_path / "fake_stream.py"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(FAKE_STREAM)
    return p


def _supervise(tmp_path: Path, out: Path, plan: list[dict[str, Any]], *, timeout: float = 60) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONPATH": str(PKG), "PYTHONDONTWRITEBYTECODE": "1"}
    return subprocess.run([sys.executable, "-m", "core.runs", "supervise", "--out-dir", str(out), "--restart-delay", "0.1",
                           "--max-crashes", "3", "--", sys.executable, str(_fake(tmp_path)), str(out), json.dumps(plan)],
                          cwd=str(PKG), env=env, capture_output=True, text=True, timeout=timeout)


def test_supervisor_exit_0_is_complete(tmp_path: Path) -> None:
    out = tmp_path / "run"
    res = _supervise(tmp_path, out, [{"rc": 0, "progress": True}])
    assert res.returncode == 0, res.stdout + res.stderr
    assert (out / "COMPLETE").is_file() and not (out / "STOPPED").exists()
    st = json.loads((out / "status.json").read_text())
    assert st["state"] == "complete" and len(st["attempts"]) == 1 and st["attempts"][0]["classification"] == "complete"
    assert (out / "code_rev.txt").read_text().startswith("rev: ") and "core/runs.py" in (out / "code_files.sha256").read_text()
    assert "attempt 1 exits 0" in (out / "logs" / "stream.log").read_text()
    assert int((out / "run.pid").read_text()) == st["supervisor_pid"]


@pytest.mark.parametrize("rc,reason", [(2, "refused"), (3, "spend_cap"), (4, "provider_auth")])
def test_supervisor_stops_without_restart_on_refusal_spend_cap_and_auth(tmp_path: Path, rc: int, reason: str) -> None:
    out = tmp_path / "run"
    res = _supervise(tmp_path, out, [{"rc": rc}, {"rc": 0}])
    assert res.returncode == 1
    stopped = json.loads((out / "STOPPED").read_text())
    assert stopped["reason"] == reason and stopped["exit_code"] == rc and not (out / "COMPLETE").exists()
    assert (out / "fake_attempts").read_text() == "1"  # never restarted


def test_supervisor_restarts_after_a_crash_and_stops_after_three_crashes_without_progress(tmp_path: Path) -> None:
    out = tmp_path / "ok"
    res = _supervise(tmp_path, out, [{"rc": 1}, {"rc": 0, "progress": True}])
    assert res.returncode == 0 and (out / "COMPLETE").is_file()
    st = json.loads((out / "status.json").read_text())
    assert [a["classification"] for a in st["attempts"]] == ["crash", "complete"]
    # Progress resets the count: crash with a new block, then two crashes without, then success.
    out2 = tmp_path / "progress"
    res2 = _supervise(tmp_path / "p", out2, [{"rc": 1, "progress": True}, {"rc": 1}, {"rc": 1}, {"rc": 0}])
    assert res2.returncode == 0 and (out2 / "COMPLETE").is_file()
    out3 = tmp_path / "loop"
    res3 = _supervise(tmp_path / "l", out3, [{"rc": 1}, {"rc": 70}, {"rc": -9 & 0xFF}])
    assert res3.returncode == 1
    stopped = json.loads((out3 / "STOPPED").read_text())
    assert stopped["reason"] == "crash_loop" and stopped["crashes_without_progress"] == 3
    assert (out3 / "fake_attempts").read_text() == "3"


def test_heartbeat_contents_staleness_and_lock_diagnostics(tmp_path: Path) -> None:
    out = tmp_path / "s"
    s = BlockFrozenStreamRunner(out_dir=out, block_size=2, require_manifest=False, spend_cap_usd=7.0)
    s.define([_bt(1), _bt(2), _bt(3)])
    s.take_block_snapshot(0, "block-000")
    (out / "blocks" / "block-000" / "staging").mkdir(parents=True)
    (out / "blocks" / "block-000" / "staging" / "t01.json").write_text("{}")
    work = out / "blocks" / "block-000" / "work" / "t02" / "attempt-1" / "base"
    work.mkdir(parents=True)
    hb = R.Heartbeat(out, lambda: {"spend_usd": 1.25, "cap_usd": 7.0}, interval_s=0.05).start()
    time.sleep(0.3)
    hb.stop()
    doc = json.loads((out / "heartbeat.json").read_text())
    assert doc["pid"] == os.getpid() and doc["host"] and doc["state"] == "exited" and hb.writes >= 3
    assert doc["state_version"] == "v0000" and doc["blocks_committed"] == 0 and doc["blocks_planned"] == 2
    tasks = doc["current_block"]["tasks"]
    assert tasks["t01"]["phase"] == "staged" and tasks["t02"]["phase"] == "running" and tasks["t02"]["latest"].startswith("base")
    assert doc["current_block"]["index"] == 1 and (doc["spend_usd"], doc["cap_usd"]) == (1.25, 7.0)
    assert R.HEARTBEAT_STALE_S == 180.0 and doc["stale_after_s"] == 180.0
    st = R.run_status(out)
    assert st["heartbeat"]["fresh"] and st["blocks"]["planned"] == 2
    doc["updated_at_epoch"] = time.time() - 181
    (out / "heartbeat.json").write_text(json.dumps(doc))
    assert R.run_status(out)["heartbeat"]["fresh"] is False
    # The writer lock records its owner; a second writer is refused with the owner's pid and heartbeat age.
    done = threading.Event()
    held = threading.Event()

    def own() -> None:
        with s.writer():
            held.set()
            done.wait(10)

    t = threading.Thread(target=own)
    t.start()
    held.wait(10)
    try:
        owner = json.loads((out / "stream.lock").read_text())
        assert owner["pid"] == os.getpid()
        other = subprocess.run([sys.executable, "-c", "import sys; from core.block_stream import BlockFrozenStreamRunner, StreamLockedError\n"
                                f"r = BlockFrozenStreamRunner(out_dir={str(out)!r}, require_manifest=False)\n"
                                "try:\n    r.recover()\nexcept StreamLockedError as e:\n    print(e)\n"],
                               cwd=str(PKG), env={**os.environ, "PYTHONPATH": str(PKG)}, capture_output=True, text=True, timeout=60)
        assert f"held by pid {os.getpid()}" in other.stdout and "alive" in other.stdout and "stale" in other.stdout, other
    finally:
        done.set()
        t.join()


def test_status_and_stop_on_a_detached_fake_long_running_process(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _fake(tmp_path)
    out = tmp_path / "run"
    res = R.start_supervisor(out, [sys.executable, str(fake), str(out), json.dumps([{"rc": 0, "sleep": 120}])], cwd=tmp_path)
    assert res["status"] == "detached"
    sup = res["supervisor_pid"]
    try:
        deadline = time.time() + 20
        while time.time() < deadline and not (out / "heartbeat.json").is_file():
            time.sleep(0.1)
        st = R.run_status(out)
        assert st["supervisor"]["alive"] and st["supervisor"]["pid"] == sup and st["state"] == "running"
        assert st["stream"]["alive"] and st["heartbeat"]["fresh"] and st["marker"] is None
        assert os.getpgid(sup) == sup  # its own session and process group
        again = R.start_supervisor(out, [sys.executable, str(fake), str(out), "[]"])
        assert again["status"] == "refused"
        stopped = R.stop_run(out, grace_s=20)
        assert stopped["status"] == "stopped" and not stopped["escalated_to_sigkill"]
        marker = json.loads((out / "STOPPED").read_text())
        assert marker["reason"] == "operator" and not R.pid_alive(sup)
        assert "SIGTERM, stopping cleanly" in (out / "logs" / "stream.log").read_text()
        assert R.run_status(out)["state"] == "stopped"
        assert evoh_cli_main(["runs", "status", str(out)]) == 0
        listing = R.list_runs(tmp_path)
        assert [r["name"] for r in listing] == ["run"] and listing[0]["stopped_reason"] == "operator"
    finally:
        if R.pid_alive(sup):
            os.killpg(sup, signal.SIGKILL)
    # A process that ignores SIGTERM is killed after the grace period.
    out2 = tmp_path / "stubborn"
    res2 = R.start_supervisor(out2, [sys.executable, str(fake), str(out2), json.dumps([{"rc": 0, "sleep": 120, "ignore_term": True}])],
                              cwd=tmp_path)
    try:
        deadline = time.time() + 20
        while time.time() < deadline and not (out2 / "heartbeat.json").is_file():
            time.sleep(0.1)
        stopped2 = R.stop_run(out2, grace_s=2)
        assert stopped2["escalated_to_sigkill"] and json.loads((out2 / "STOPPED").read_text())["reason"] == "operator"
        assert not R.pid_alive(res2["supervisor_pid"])
    finally:
        if R.pid_alive(res2["supervisor_pid"]):
            os.killpg(res2["supervisor_pid"], signal.SIGKILL)


def test_detach_refuses_ram_backed_dirs_and_exits_at_once_on_a_complete_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                           capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(R, "filesystem_type", lambda p: "tmpfs")
    monkeypatch.delenv(R.ALLOW_RAM_ENV, raising=False)
    with pytest.raises(SystemExit, match="RAM-backed"):
        R.check_on_disk(tmp_path)
    monkeypatch.setenv(R.ALLOW_RAM_ENV, "1")
    assert R.check_on_disk(tmp_path) == "tmpfs"
    out = tmp_path / "done"
    out.mkdir()
    (out / "COMPLETE").write_text("{}")
    rc = evoh_cli_main(["stream", "--detach", "--out-dir", str(out), "--mock", "--task", "x"])
    res = json.loads(capsys.readouterr().out)
    assert rc == 0 and res["status"] == "complete" and not (out / "run.pid").exists()
    # A command whose plan names no runnable task is refused in the foreground; nothing is started.
    fresh = tmp_path / "fresh"
    rc = evoh_cli_main(["stream", "--detach", "--out-dir", str(fresh), "--mock", "--task", "no-such-task"])
    res = json.loads(capsys.readouterr().out)
    assert rc == 2 and res["status"] == "refused" and res["error"] == "no runnable DEV tasks"
    assert not (fresh / "run.pid").exists()
    monkeypatch.delenv(R.ALLOW_RAM_ENV)
    with pytest.raises(SystemExit, match="RAM-backed"):
        evoh_cli_main(["stream", "--detach", "--name", "x-run", "--mock"])
    with pytest.raises(SystemExit, match="--out-dir is required"):
        evoh_cli_main(["stream", "--mock"])


def test_detach_rebuilds_the_same_stream_command(tmp_path: Path) -> None:
    import argparse

    from core.evoh_b_cli import add_evoh_b_commands

    parser = argparse.ArgumentParser(prog="evoh")
    add_evoh_b_commands(parser.add_subparsers(dest="cmd"), live_checks=False)
    argv = ["stream", "--out-dir", "/x/run", "--mock", "--task", "a", "--task", "b", "--forced-k", "1", "--seed-programs",
            "--config", "c.toml", "--cap-usd", "3.5", "--detach", "--name", "n"]
    args = parser.parse_args(argv)
    rebuilt = R.argv_from_namespace(args._stream_parser, args, skip=("detach", "name"))
    again = parser.parse_args(["stream", *rebuilt])
    for k in ("out_dir", "mock", "task", "forced_k", "seed_programs", "config", "cap_usd"):
        assert getattr(again, k) == getattr(args, k), k
    assert "--detach" not in rebuilt and "--name" not in rebuilt


def test_exit_codes_and_auth_classification() -> None:
    assert R.exit_code_for_report({"errors": [], "spend_capped": False, "partial": False}) == 0
    assert R.exit_code_for_report({"errors": [], "spend_capped": True, "partial": True}) == R.EXIT_SPEND_CAP == 3
    assert R.exit_code_for_report({"errors": [], "spend_capped": True, "partial": False}) == 0
    assert R.exit_code_for_report({"errors": ["t: RuntimeError: boom"]}) == 1
    assert R.exit_code_for_report({"errors": ["t: ProviderAuthError: No authorized github-copilot credential row found"]}) == 4
    assert R.exit_code_for_report({"errors": ["t: RuntimeError: OpenCode API POST /x failed (401): Unauthorized"]}) == 4
    assert R.exit_code_for_report({"errors": ["x"]}, signum=signal.SIGTERM) == 143
    assert R.exit_code_for_report({"errors": []}, signum=signal.SIGHUP) == 129
    assert R.STOP_EXIT_CODES == {2: "refused", 3: "spend_cap", 4: "provider_auth", 5: "disk_low"}
    from core.gateway import ProviderAuthError, seed_provider_credentials

    with pytest.raises(ProviderAuthError):
        seed_provider_credentials(Path("/nonexistent"), providers=["github-copilot"], host_db_path=Path("/nonexistent/db"))


PARENT_SCRIPT = r'''
import sys, threading, time
from core.gateway import _spawn
procs = []
t = threading.Thread(target=lambda: procs.append(_spawn(["sleep", "300"])))
t.start(); t.join()  # started from a thread that has ended: must stay alive (the spawner thread forks)
print(procs[0].pid, flush=True)
time.sleep(300)
'''


def test_pdeathsig_a_grandchild_dies_when_its_parent_is_killed(tmp_path: Path) -> None:
    script = tmp_path / "parent.py"
    script.write_text(PARENT_SCRIPT)
    parent = subprocess.Popen([sys.executable, str(script)], cwd=str(PKG), env={**os.environ, "PYTHONPATH": str(PKG)},
                              stdout=subprocess.PIPE, text=True)
    try:
        child = int(parent.stdout.readline().strip())
        time.sleep(0.5)
        assert R.pid_alive(child)  # alive although the thread that asked for it has ended
        parent.kill()
        parent.wait(10)
        deadline = time.time() + 10
        while time.time() < deadline and R.pid_alive(child):
            time.sleep(0.1)
        assert not R.pid_alive(child)
    finally:
        if parent.poll() is None:
            parent.kill()


def test_shutdown_refuses_new_processes_and_terminates_registered_ones() -> None:
    from core import gateway as G

    p = G._spawn(["sleep", "300"])
    try:
        assert p.pid in G.live_process_pids()
        G.request_shutdown()
        with pytest.raises(G.GatewayShutdown):
            G._spawn(["sleep", "1"])
        assert G.terminate_live_processes(grace_s=5) == [p.pid] and p.poll() is not None
    finally:
        G.reset_shutdown()
        G._forget(p)
        if p.poll() is None:
            p.kill()
    assert not G.shutdown_requested()


def test_stop_request_leaves_the_block_uncommitted_and_starts_no_task(tmp_path: Path) -> None:
    from core.runs import StopRequest

    stop = StopRequest()
    ran: list[str] = []

    def runner(t: BlockTaskInput, snap: Any, work: Path) -> StagedTaskArtifacts:
        ran.append(t.task_id)
        if len(ran) == 1:
            stop.set()  # the signal arrives while the first task runs
        from tests.test_b_design_conformance import _art

        return _art(t.task_id, t.task_time, group_id=t.group_id)

    s = BlockFrozenStreamRunner(out_dir=tmp_path / "s", block_size=3, parallel=1, require_manifest=False, stop_event=stop)
    rep = s.run_stream([_bt(1), _bt(2), _bt(3)], runner)
    assert ran == ["t01"] and rep["interrupted"] and rep["blocks"] == 0 and s.blocks_committed() == 0  # t02, t03 never started
    assert (s.blocks_dir / "block-000" / "staging" / "t01.json").is_file()  # staged evidence kept for the resume
    assert any("stop requested" in e for e in rep["errors"])
    stop.clear()
    rep2 = s.run_stream([_bt(1), _bt(2), _bt(3)], runner)
    assert rep2["blocks"] == 1 and not rep2["interrupted"]


# ── slow: SIGTERM on a real mock stream ─────────────────────────────────────────────────────

PILOT_TASKS = PKG.parents[1] / "work" / "evoh-a-pilot" / "tasks"
MOCK_TASK = "gson-e83ef91dc7"


def _opencode_children(pid: int) -> list[int]:
    """`opencode` processes (serve or run) whose parent is `pid` (gateways are started by the stream process itself)."""
    found = []
    for d in Path("/proc").iterdir():
        if not d.name.isdigit():
            continue
        try:
            cmd = (d / "cmdline").read_bytes().split(b"\0")
            ppid = int((d / "stat").read_text().rsplit(")", 1)[-1].split()[1])
        except (OSError, ValueError, IndexError):
            continue
        if ppid == pid and cmd and b"opencode" in cmd[0].rsplit(b"/", 1)[-1] and (b"serve" in cmd or b"run" in cmd):
            found.append(int(d.name))
    return found


@pytest.mark.skipif(os.environ.get("EVOH_SKIP_SLOW") == "1", reason="real OpenCode + Maven (EVOH_SKIP_SLOW=1)")
@pytest.mark.skipif(not (PILOT_TASKS / MOCK_TASK).is_dir(), reason="recorded Gson task bundles missing")
def test_sigterm_on_a_mock_stream_leaves_the_block_uncommitted_and_no_gateway_behind(tmp_path: Path) -> None:
    from core.gateway import DEFAULT_OPENCODE_BIN

    if not DEFAULT_OPENCODE_BIN.is_file():
        pytest.skip("opencode v2.4.4 binary missing")
    tasks_dir = tmp_path / "tasks"
    shutil.copytree(PILOT_TASKS / MOCK_TASK, tasks_dir / MOCK_TASK, ignore=shutil.ignore_patterns("hidden_eval_logs", "t0_baseline"))
    out = tmp_path / "stream"
    env = {**os.environ, "PYTHONPATH": str(PKG), "PYTHONDONTWRITEBYTECODE": "1"}
    cmd = [sys.executable, "-m", "core.cli", "stream", "--out-dir", str(out), "--mock", "--tasks-dir", str(tasks_dir),
           "--block-size", "1", "--base-runs", "1", "--forced-k", "0", "--parallel", "1", "--step-cap", "16",
           "--rollout-timeout", "600", "--no-editor-shell"]
    proc = subprocess.Popen(cmd, cwd=str(PKG), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    seen: set[int] = set()
    try:
        deadline = time.time() + 300
        while time.time() < deadline and not (seen and (out / "heartbeat.json").is_file()):
            assert proc.poll() is None, proc.stdout.read()
            seen.update(_opencode_children(proc.pid))
            time.sleep(0.05)
        assert seen, "no gateway started"
        hb = json.loads((out / "heartbeat.json").read_text())
        status = R.run_status(out)
        assert hb["pid"] == proc.pid and status["stream"]["alive"] and status["current_block"]["block_id"] == "block-000"
        proc.send_signal(signal.SIGTERM)
        seen.update(_opencode_children(proc.pid))
        output, _ = proc.communicate(timeout=180)
    finally:
        if proc.poll() is None:
            proc.kill()
    assert proc.returncode == 143, output[-3000:]
    assert (out / "state" / "CURRENT").read_text().strip() == "v0000"  # the block stays uncommitted
    time.sleep(1.0)
    assert not [p for p in seen if R.pid_alive(p)], "gateway processes outlived the stream"
    assert json.loads((out / "heartbeat.json").read_text())["state"] == "interrupted"
    owner = json.loads((out / "stream.lock").read_text())
    assert owner["pid"] == proc.pid

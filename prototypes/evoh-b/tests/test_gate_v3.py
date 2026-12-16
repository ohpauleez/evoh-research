"""Acceptance tests of the accumulated sequential daily gate (improve-gate-plan.md §7).

All tasks, repositories, streams and archives are synthetic DEV data under pytest's
temporary root. Replays are zero-spend mocks: the deterministic harness-following
executor of ``tests/support/gate_pool.py`` (hidden checks run as real subprocesses),
or seeded score functions where only the statistics are under test. No provider or
network is used. The Monte Carlo tests are slow-marked (skipped with
``EVOH_SKIP_SLOW=1``), seeded and use at least 1,000 repetitions.
"""
from __future__ import annotations

import argparse
from collections import Counter
import copy
from dataclasses import replace
import itertools
import json
import math
import os
from pathlib import Path
import random
import statistics
import subprocess
from types import SimpleNamespace
from typing import Any, Callable

import pytest

from core import gate, gate_insight, harness_tree as HT
from core.daily import RepoData
from core.recommend import RepositoryRecommendations, configured_dev_pool
from tests.support.gate_pool import BREAKING, GUIDED, executor, make_pool

SLOW = pytest.mark.skipif(os.environ.get("EVOH_SKIP_SLOW") == "1", reason="slow Monte Carlo (EVOH_SKIP_SLOW=1)")
LUNA = "github-copilot/gpt-6-luna#medium"
SOL = "github-copilot/gpt-6.1-sol#high"
TREE = {"systemprompt.md": "Check the first rule.\n"}
OTHER = {"systemprompt.md": "Check the second rule.\n"}


# ── seeded score functions (no subprocess): only the statistics are under test ──────────────


def _u(*parts: Any) -> float:
    return int(gate.digest(list(parts))[:12], 16) / 16 ** 12


def _rate(task_id: str) -> float:
    return 0.3 + 0.4 * _u("rate", task_id)


def paired(request: gate.ReplayRequest) -> dict[str, Any]:
    """Both arms score identically: a harness with no effect."""
    tid = request.task["task_id"]
    return {"completed": True, "score": float(_u(tid, request.trial) < _rate(tid)), "cost_usd": 0.0}


def noisy(delta: float = 0.0, cost: float = 0.0) -> Callable[[gate.ReplayRequest], dict[str, Any]]:
    """Independent Bernoulli trials per arm; the candidate's rate is shifted by ``delta``."""
    def run(request: gate.ReplayRequest) -> dict[str, Any]:
        tid = request.task["task_id"]
        p = _rate(tid) + (delta if request.arm == "candidate" else 0.0)
        return {"completed": True, "score": float(_u(tid, request.arm, request.trial) < p), "cost_usd": cost}
    return run


def _rows(n: int, prefix: str = "dev") -> list[dict[str, Any]]:
    return ([{"task_id": f"{prefix}-{i:02d}", "split": "DEV", "bundle": f"/nonexistent/{prefix}-{i:02d}"} for i in range(n)]
            + [{"task_id": f"{prefix}-holdout", "split": "HOLDOUT", "bundle": "/does/not/exist"},
               {"task_id": f"{prefix}-vault", "split": "VAULT", "bundle": "/does/not/exist"}])


def _context(tmp_path: Path, **kwargs: Any) -> gate.GateContext:
    return gate.GateContext(root=tmp_path / "rec", receipt_key=gate.receipt_key_path(tmp_path / "data"),
                            repository_key="repo-key", **kwargs)


def _evaluate(tmp_path: Path, runner: Any, *, tree: dict[str, str] = TREE, n: int = 12, **kwargs: Any) -> dict[str, Any]:
    context = kwargs.pop("context", None) or _context(tmp_path)
    return gate.evaluate(tree, tree_id="t", baseline_tree={}, task_pool=_rows(n), runner=runner, context=context, **kwargs)


def _receipt(context: gate.GateContext, record: dict[str, Any]) -> dict[str, Any]:
    return gate.load_evidence(context.root / "gates" / record["evidence_key"][:32])[1]


# ── statistic ──────────────────────────────────────────────────────────────────────────────


def test_permutation_p_values_equal_brute_force_enumeration_for_up_to_ten_tasks() -> None:
    rng = random.Random(20261216)
    graded = [-1, -2 / 3, -1 / 3, 0, 1 / 3, 2 / 3, 1]
    for n in range(1, 11):
        for _ in range(25):
            # Graded per-task mean differences (trial means) and arbitrary values, shifted by the margin.
            values = [(rng.choice(graded) if rng.random() < 0.6 else rng.uniform(-1, 1)) + 0.05 for _ in range(n)]
            p_ni, p_inf, w = gate.permutation_p_values(values)
            assert w == [gate.grid(v) for v in values]
            total = sum(w)
            sums = [sum(e * abs(x) for e, x in zip(signs, w)) for signs in itertools.product((1, -1), repeat=n)]
            assert p_ni == sum(s >= total for s in sums) / 2 ** n
            assert p_inf == sum(s >= -total for s in sums) / 2 ** n
    # The 1/1200 grid is symmetric, so the test is exact for the rounded data.
    assert [gate.grid(x) for x in (0.05, -0.05, 1 / 3 + 0.05, -(1 / 3 + 0.05))] == [60, -60, 460, -460]
    assert gate.permutation_p_values([0.0, 0.0]) == (1.0, 1.0, [0, 0])


def test_obf_and_pocock_spending_and_looks_fixed_by_the_pool() -> None:
    normal = statistics.NormalDist()
    z = normal.inv_cdf(1 - 0.05 / 2)

    def increments(spent: Callable[[float], float], planned: list[int]) -> list[float]:
        cumulative = [spent(n / planned[-1]) for n in planned[:-1]] + [0.05]
        return [c - p for c, p in zip(cumulative, [0.0, *cumulative[:-1]])]

    obf = gate.spending_schedule(gate.GateConfig(), [12, 20, 30])
    assert obf == pytest.approx(increments(lambda t: 2 * (1 - normal.cdf(z / math.sqrt(t))), [12, 20, 30]), abs=1e-12)
    assert [round(a, 6) for a in obf] == [0.001942, 0.014433, 0.033625] and sum(obf) == pytest.approx(0.05)
    pocock = gate.spending_schedule(gate.GateConfig(spending="pocock"), [12, 20, 30])
    assert pocock == pytest.approx(increments(lambda t: 0.05 * math.log(1 + (math.e - 1) * t), [12, 20, 30]), abs=1e-12)
    # The pool fixes the looks before the first replay: configured looks within the pool, then the pool size.
    assert [gate.planned_looks((12, 20, 30), n) for n in (40, 30, 25, 20, 12, 11)] == [
        [12, 20, 30], [12, 20, 30], [12, 20, 25], [12, 20], [12], []]
    assert gate.spending_schedule(gate.GateConfig(), [12]) == [0.05]


def test_inferior_is_decided_with_fewer_than_six_informative_tasks(tmp_path: Path) -> None:
    harmed = {f"dev-{i:02d}" for i in range(5)}

    def run(request: gate.ReplayRequest) -> dict[str, Any]:
        # The baseline passes five tasks the candidate fails; the other seven fail in both arms.
        return {"completed": True, "score": float(request.arm == "baseline" and request.task["task_id"] in harmed)}

    record = _evaluate(tmp_path, run)
    look = record["looks"][0]
    assert look["informative"] == 5 < gate.GateConfig().min_informative
    # Five values at -0.95 and seven at +0.05: only the 2**7 subsets holding all five large magnitudes reach the bound.
    assert look["p_inf"] == 2 ** 7 / 2 ** 12 <= look["alpha_k"]
    assert (record["evidence_level"], record["state"], record["reason"]) == ("inferior", "final", "decided_at_look_1")


def test_non_inferior_needs_min_informative_tasks(tmp_path: Path) -> None:
    # Every task passes in both arms: p_ni is 2**-12, but no task is informative.
    record = _evaluate(tmp_path, lambda _: {"completed": True, "score": 1.0})
    look = record["looks"][0]
    assert look["p_ni"] == 2 ** -12 and look["informative"] == 0
    assert (record["evidence_level"], record["state"], record["reason"]) == ("insufficient", "final",
                                                                             "too_few_informative_tasks")


# ── levels ─────────────────────────────────────────────────────────────────────────────────


def test_every_none_case(tmp_path: Path) -> None:
    fail = lambda _: pytest.fail("must not execute")  # noqa: E731
    no_runner = _evaluate(tmp_path / "a", None)
    few = _evaluate(tmp_path / "b", fail, n=11)
    no_pool = gate.evaluate(TREE, tree_id="t", baseline_tree={}, task_pool=_rows(0), runner=fail, context=_context(tmp_path / "c"))
    assert [(r["evidence_level"], r["state"], r["reason"]) for r in (no_runner, few, no_pool)] == [
        ("none", "not_started", "no_replay_runner"), ("none", "not_started", "too_few_dev_tasks"),
        ("none", "not_started", "no_dev_task_pool")]
    context = _context(tmp_path / "d")
    crashed = _evaluate(tmp_path / "d", lambda _: {"completed": False, "score": None}, context=context)
    assert (crashed["evidence_level"], crashed["state"], crashed["reason"]) == ("none", "final", "no_completed_replay")
    assert gate.verified_level(crashed, tree=TREE, baseline_tree={}, receipt=_receipt(context, crashed),
                               key_path=context.receipt_key) == "none"

    def broke(_: gate.ReplayRequest) -> dict[str, Any]:
        raise gate.BudgetExhausted("no allowance")

    context = _context(tmp_path / "e")
    refused = _evaluate(tmp_path / "e", broke, context=context)
    assert (refused["evidence_level"], refused["state"], refused["reason"]) == (
        "none", "continuing", "budget_refused_before_first_replay")
    assert refused["runs"] == [] and refused["next_look_tasks"] == 12
    assert gate.verified_level(refused, tree=TREE, baseline_tree={}, receipt=_receipt(context, refused),
                               key_path=context.receipt_key) == "none"
    # A budget refusal never reached a task: no exposure row.
    assert gate.read_jsonl(context.root / "exposure.jsonl") == []


# ── accumulation ───────────────────────────────────────────────────────────────────────────


def test_a_stopped_gate_resumes_without_new_looks_and_matches_an_uninterrupted_run(tmp_path: Path) -> None:
    full = _evaluate(tmp_path / "full", noisy(0.1), n=30)
    assert (full["evidence_level"], full["reason"], len(full["looks"])) == ("non_inferior", "decided_at_look_3", 3)
    context = _context(tmp_path / "parts")
    calls: list[str] = []

    def limited(limit: int) -> Callable[[gate.ReplayRequest], dict[str, Any]]:
        def run(request: gate.ReplayRequest) -> dict[str, Any]:
            if len(calls) >= limit:
                raise gate.BudgetExhausted("job cap")
            calls.append(request.run_id)
            return noisy(0.1)(request)
        return run

    partial = _evaluate(tmp_path, limited(50), n=30, context=context)
    assert (partial["evidence_level"], partial["state"], partial["reason"]) == ("insufficient", "continuing", "budget")
    assert partial["looks"] == [] and partial["next_look_tasks"] == 12 and len(partial["runs"]) == 50
    # A job stop (scheduler stop or cancel) is the same resumable state.
    stopped = _evaluate(tmp_path, limited(10 ** 6), n=30, context=context, should_stop=lambda: len(calls) >= 100)
    assert (stopped["state"], stopped["reason"], len(stopped["looks"])) == ("continuing", "job_stopped", 1)
    assert stopped["next_look_tasks"] == 20
    records, limit = [partial, stopped], 100
    while records[-1]["state"] != "final":
        limit += 37
        records.append(_evaluate(tmp_path, limited(limit), n=30, context=context))
        assert records[-1]["planned_looks"] == [12, 20, 30] and len(records[-1]["looks"]) <= 3
    final = records[-1]
    for key in ("evidence_level", "reason", "looks", "planned_looks", "alpha_schedule", "decided_look", "estimate", "mde"):
        assert final[key] == full[key], key
    assert len(calls) == len(full["runs"]) == len(final["runs"])  # nothing replayed twice
    assert gate.verified_level(final, tree=TREE, baseline_tree={}, receipt=_receipt(context, final),
                               key_path=context.receipt_key) == "non_inferior"


def test_a_final_record_is_immutable_and_reevaluation_runs_nothing(tmp_path: Path) -> None:
    context = _context(tmp_path)
    record = _evaluate(tmp_path, paired, context=context)
    assert (record["evidence_level"], record["state"]) == ("non_inferior", "final")
    directory = context.root / "gates" / record["evidence_key"][:32]
    before = {p.name: p.read_bytes() for p in directory.iterdir() if p.is_file()}
    again = _evaluate(tmp_path, lambda _: pytest.fail("a final record ran replays"), context=context)
    assert again == record
    assert {p.name: p.read_bytes() for p in directory.iterdir() if p.is_file()} == before
    # A new evaluation needs a changed key: here the margin.
    tighter = _evaluate(tmp_path, paired, context=context, config=gate.GateConfig(margin=0.02))
    assert tighter["evidence_key"] != record["evidence_key"] and tighter["key_parts"]["gate_config_digest"] != \
        record["key_parts"]["gate_config_digest"]


def test_verified_level_rederives_every_look_and_binds_every_key_part(tmp_path: Path) -> None:
    context = _context(tmp_path)
    record = _evaluate(tmp_path, noisy(0.1), n=30, context=context)
    receipt = _receipt(context, record)
    assert gate.verified_level(record, tree=TREE, baseline_tree={}, receipt=receipt, key_path=context.receipt_key) == "non_inferior"
    mutations: list[Callable[[dict[str, Any]], Any]] = [
        lambda r: r.update(gate_model="github-copilot/gpt-6-luna#high"),
        lambda r: r.update(gate_profile="evoh-views"),
        lambda r: r.update(execution_identity={"opencode": "another build"}),
        lambda r: r["pool_order"].reverse(),
        lambda r: r["config"].update(margin=0.1),
        lambda r: r["looks"][1].update(p_ni=0.0, decision="non_inferior"),
        lambda r: r.update(decided_look=1, reason="decided_at_look_2"),
        lambda r: r["runs"][0].update(score=1.0 - r["runs"][0]["score"]),
        lambda r: r.update(grid=100),
    ]
    for mutate in mutations:
        forged = copy.deepcopy(record)
        mutate(forged)
        assert gate.verified_level(forged, tree=TREE, baseline_tree={}) is None
        assert gate.verified_level(forged, tree=TREE, baseline_tree={}, receipt=receipt, key_path=context.receipt_key) is None
    assert gate.verified_level(record, tree=TREE, baseline_tree=OTHER, receipt=receipt, key_path=context.receipt_key) is None


# ── baseline cache ─────────────────────────────────────────────────────────────────────────


def test_a_second_candidate_runs_no_baseline_replays_and_a_model_change_invalidates_the_cache(tmp_path: Path) -> None:
    context = _context(tmp_path)
    arms: Counter[tuple[str, str]] = Counter()

    def counting(request: gate.ReplayRequest) -> dict[str, Any]:
        arms[(request.arm, request.model)] += 1
        return paired(request)

    _evaluate(tmp_path, counting, context=context)
    assert arms == {("baseline", LUNA): 36, ("candidate", LUNA): 36}
    arms.clear()
    second = _evaluate(tmp_path, counting, tree=OTHER, context=context)
    assert arms == {("candidate", LUNA): 36}
    assert second["cost"] == {"spent_usd": 0.0, "replays": 36, "baseline_cached": 36}
    assert second["evidence_level"] == "non_inferior"
    arms.clear()
    high = "github-copilot/gpt-6-luna#high"
    _evaluate(tmp_path, counting, tree=OTHER, context=replace(context, gate_model=high))
    assert arms == {("baseline", high): 36, ("candidate", high): 36}
    # The insight shares the cache: under the gate's model and profile its baseline arm is already cached.
    arms.clear()
    insight = gate_insight.run_insight(gate_record=second, tree=OTHER, baseline_tree={}, task_pool=_rows(12), runner=counting,
                                       context=context, settings=gate_insight.InsightSettings(model=LUNA, tasks=12))
    assert insight["status"] == "final" and arms == {("candidate", LUNA): 12}
    # A rewritten or relocated bundle is another task identity: its baseline is not reused.
    moved = [{**r, "bundle": r["bundle"] + "-moved"} for r in _rows(12)]
    arms.clear()
    gate.evaluate(OTHER, tree_id="t", baseline_tree={}, task_pool=moved, runner=counting, context=context)
    assert arms[("baseline", LUNA)] == 36


# ── pool ───────────────────────────────────────────────────────────────────────────────────


def _manifest_pool(tmp_path: Path) -> tuple[dict[str, Any], list[Path]]:
    from core.user_manifest import new_user_manifest

    tasks = tmp_path / "tasks"
    dev = [r for r in make_pool(tasks, n=6, prefix="alpha", repository="alpha")
           + make_pool(tasks, n=6, prefix="beta", repository="beta") if r["split"] == "DEV"]
    held = []
    for task_id, split in (("held-1", "HOLDOUT"), ("vault-1", "VAULT")):
        bundle = tasks / task_id
        (bundle / "workspace").mkdir(parents=True)
        (bundle / "task.json").write_text(json.dumps({"task_id": task_id, "repository": "alpha"}), encoding="utf-8")
        held.append(bundle)
    manifest = new_user_manifest()
    manifest["assignments"] = ([{"group_id": "g-" + r["task_id"], "split": "DEV", "task_ids": [r["task_id"]]} for r in dev]
                               + [{"group_id": "g-held", "split": "HOLDOUT", "task_ids": ["held-1"]},
                                  {"group_id": "g-vault", "split": "VAULT", "task_ids": ["vault-1"]}])
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return {"manifests": [str(path)], "task_roots": [str(tasks)]}, held


def test_pool_order_is_deterministic_seeded_and_stratified_by_repository() -> None:
    pool = _rows(6, "alpha") + _rows(6, "beta")
    for row in pool:
        row["repository"] = row["task_id"].split("-")[0]
    order = gate.pool_order(pool, repository_key="k", baseline_hash="h", limit=30)
    assert order == gate.pool_order(list(reversed(pool)), repository_key="k", baseline_hash="h", limit=30)
    assert len(order["tasks"]) == 12 and not any(t.endswith(("holdout", "vault")) for t in order["tasks"])
    strata = [order["strata"][t] for t in order["tasks"]]
    assert strata in (["alpha", "beta"] * 6, ["beta", "alpha"] * 6)  # repositories round-robin
    assert sorted(order["tasks"]) != order["tasks"]
    # Seeded by the repository key, the baseline and the pool: same inputs give the same order, others another.
    assert gate.pool_order(pool, repository_key="k", baseline_hash="h2", limit=30)["tasks"] != order["tasks"]
    assert gate.pool_order(pool, repository_key="k2", baseline_hash="h", limit=30)["tasks"] != order["tasks"]
    assert gate.pool_order(pool, repository_key="k", baseline_hash="h", limit=5)["tasks"] == order["tasks"][:5]


def test_held_out_bundles_are_never_opened_and_every_replay_writes_a_dev_exposure_row(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings, held = _manifest_pool(tmp_path)
    touched: list[str] = []
    for name in ("open", "stat", "lstat", "exists", "is_dir", "is_file", "is_symlink", "iterdir", "read_text", "read_bytes"):
        original = getattr(Path, name)

        def spy(self: Path, *args: Any, _original: Any = original, **kwargs: Any) -> Any:
            if any(str(self).startswith(str(h)) for h in held):
                touched.append(str(self))
            return _original(self, *args, **kwargs)

        monkeypatch.setattr(Path, name, spy)
    pool = configured_dev_pool(settings)
    assert sorted(r["split"] for r in pool) == ["DEV"] * 12
    assert Counter(r["repository"] for r in pool) == {"alpha": 6, "beta": 6}
    context = _context(tmp_path)
    record = gate.evaluate(TREE, tree_id="t", baseline_tree={}, task_pool=pool, runner=executor, context=context)
    strata = [record["strata"][t] for t in record["pool_order"]]
    assert strata in (["alpha", "beta"] * 6, ["beta", "alpha"] * 6)
    qualification = gate.qualify_pool(baseline_tree={}, task_pool=pool, runner=executor, context=context)
    insight = gate_insight.run_insight(gate_record=record, tree=TREE, baseline_tree={}, task_pool=pool, runner=executor,
                                       context=context, settings=gate_insight.InsightSettings(model=SOL, tasks=12))
    assert touched == []
    exposure = gate.read_jsonl(context.root / "exposure.jsonl")
    assert len(exposure) == record["cost"]["replays"] + len(qualification["runs"]) + len(insight["runs"]) == 72 + 12 + 24
    assert {r["split"] for r in exposure} == {"DEV"}
    assert Counter(r["purpose"] for r in exposure) == {"gate": 72, "qualification": 12, "insight": 24}
    assert {r["model"] for r in exposure if r["purpose"] == "insight"} == {SOL}
    assert {r["task_id"] for r in exposure} == {r["task_id"] for r in pool}


# ── MDE and pool qualification ────────────────────────────────────────────────────────────


def test_mde_matches_its_formula(tmp_path: Path) -> None:
    record = _evaluate(tmp_path, noisy(0.0), n=30)
    rates = []
    for tid in record["pool_order"]:
        scores = [r["score"] for r in record["runs"] if r["task_id"] == tid and r["arm"] == "baseline"]
        rates.append(statistics.fmean(scores))
    normal = statistics.NormalDist()
    alpha_k = record["alpha_schedule"][-1]
    sd = math.sqrt(statistics.fmean([2 * p * (1 - p) / 3 for p in rates]))
    scale = (normal.inv_cdf(1 - alpha_k) + normal.inv_cdf(0.8)) * sd / math.sqrt(30)
    mde = record["mde"]
    assert (mde["mde_gain"], mde["mde_harm"]) == (pytest.approx(scale - 0.05, abs=1e-6), pytest.approx(scale + 0.05, abs=1e-6))
    assert mde["n"] == 30 and mde["baseline_tasks"] == 30 and mde["warning"] == ""
    small = _evaluate(tmp_path / "small", paired)
    assert small["mde"]["mde_gain"] > 0.15 and "smallest reliably detected gain" in small["mde"]["warning"]
    assert small["evidence_level"] == "non_inferior"  # the MDE never blocks


def test_pool_qualification_is_cached_per_pool_model_profile_and_identity_and_never_blocks(tmp_path: Path) -> None:
    context = _context(tmp_path)
    skipped = gate.qualify_pool(baseline_tree={}, task_pool=_rows(12), runner=paired, context=context)
    assert (skipped["status"], skipped["reason"]) == ("skipped", "needs_cached_baseline_for_first_look")
    _evaluate(tmp_path, paired, context=context)
    calls: list[str] = []

    def control(request: gate.ReplayRequest) -> dict[str, Any]:
        calls.append(request.arm)
        return {"completed": True, "score": 0.0}  # the do-nothing control solves nothing

    first = gate.qualify_pool(baseline_tree={}, task_pool=_rows(12), runner=control, context=context)
    assert first["status"] == "final" and first["control_called_inferior"] is True and calls == ["control"] * 12
    again = gate.qualify_pool(baseline_tree={}, task_pool=_rows(12), runner=lambda _: pytest.fail("not cached"),
                              context=context)
    assert again == first
    # Another candidate does not re-run it; another model or execution identity does.
    _evaluate(tmp_path, paired, tree=OTHER, context=context)
    assert gate.qualify_pool(baseline_tree={}, task_pool=_rows(12), runner=lambda _: pytest.fail("not cached"),
                             context=context) == first
    other = replace(context, execution_identity={"opencode": "another build"})
    assert gate.qualify_pool(baseline_tree={}, task_pool=_rows(12), runner=control, context=other)["status"] == "skipped"
    # A control the scorer cannot tell apart is reported, never a gate.
    blind = gate.qualify_pool(baseline_tree={}, task_pool=_rows(12), runner=paired,
                              context=replace(context, gate_profile="evoh-views"))
    assert blind["status"] == "skipped"  # no cached baseline under that profile
    assert gate.qualify_pool(baseline_tree={}, task_pool=_rows(12), runner=paired, context=context,
                             config=gate.GateConfig(pool_qualification=False))["status"] == "disabled"


# ── daily-model insight ───────────────────────────────────────────────────────────────────


def _pairs_rows(pairs: list[tuple[float, float]]) -> tuple[list[dict[str, Any]], list[str]]:
    rows = []
    for i, (base, cand) in enumerate(pairs):
        rows += [{"task_id": f"t{i}", "arm": "baseline", "trial": 0, "score": base, "completed": True},
                 {"task_id": f"t{i}", "arm": "candidate", "trial": 0, "score": cand, "completed": True}]
    return rows, [f"t{i}" for i in range(len(pairs))]


def test_insight_flags_interval_and_headroom_skip() -> None:
    settings = gate_insight.InsightSettings(model=SOL)
    help_ = gate_insight.measure(*_pairs_rows([(0.0, 1.0)] * 12 + [(0.0, 0.0)] * 8), settings)
    harm = gate_insight.measure(*_pairs_rows([(1.0, 0.0)] * 12 + [(0.0, 0.0)] * 8), settings)
    unclear = gate_insight.measure(*_pairs_rows([(0.0, 1.0)] * 5 + [(1.0, 0.0)] * 5 + [(0.0, 0.0)] * 10), settings)
    assert [m["flag"] for m in (help_, harm, unclear)] == ["help", "harm", "unclear"]
    deltas = [1.0] * 12 + [0.0] * 8
    half = 1.729133 * statistics.stdev(deltas) / math.sqrt(20)  # t(0.95, 19)
    assert help_["estimate"] == pytest.approx(0.6) and help_["interval_90"] == pytest.approx([0.6 - half, 0.6 + half], abs=1e-5)
    assert (help_["baseline_mean"], help_["candidate_mean"], help_["n"]) == (0.0, 0.6, 20)
    headroom = gate_insight.measure(*_pairs_rows([(1.0, 1.0)] * 19 + [(0.0, 1.0)]), settings)
    assert (headroom["status"], headroom["note"], headroom["flag"]) == ("skipped", "little_headroom_for_daily_model", None)


def test_insight_purpose_calibration_draw_skips_receipts_and_an_unchanged_level(tmp_path: Path) -> None:
    draws = [gate_insight.calibration_draw(f"candidate-{i}", "baseline") for i in range(4000)]
    assert draws == [gate_insight.calibration_draw(f"candidate-{i}", "baseline") for i in range(4000)]
    assert 0.18 < statistics.fmean(d < 0.2 for d in draws) < 0.22
    settings = gate_insight.InsightSettings(model=SOL, tasks=12)
    trees = [{"systemprompt.md": f"Variant {i}.\n"} for i in range(60)]
    base = HT.tree_fingerprint({})
    low = next(t for t in trees if gate_insight.calibration_draw(HT.tree_fingerprint(t), base) < 0.2)
    high = next(t for t in trees if gate_insight.calibration_draw(HT.tree_fingerprint(t), base) >= 0.2)
    context = _context(tmp_path)
    for tree, expected in ((low, "calibration"), (high, None)):
        record = _evaluate(tmp_path, noisy(-0.4), tree=tree, context=context)
        assert (record["evidence_level"], record["state"]) == ("inferior", "final")
        gate_path = context.root / "gates" / record["evidence_key"][:32] / "record.json"
        before = gate_path.read_bytes()
        insight = gate_insight.run_insight(gate_record=record, tree=tree, baseline_tree={}, task_pool=_rows(12),
                                           runner=noisy(-0.4), context=context, settings=settings)
        assert (insight or {}).get("purpose") == expected
        assert gate_path.read_bytes() == before  # the insight never changes the gate record or its level
        assert gate.verified_level(record, tree=tree, baseline_tree={}, receipt=_receipt(context, record),
                                   key_path=context.receipt_key) == "inferior"
        if expected:
            assert insight["calibration"] is True and insight["presented"] is False and insight["estimate"] < 0
            stored, receipt = gate_insight.load_insight(context.root, insight["insight_id"])
            assert stored == insight and gate_insight.verify_insight(stored, receipt, context.receipt_key)
            assert not gate_insight.verify_insight({**stored, "estimate": 0.5}, receipt, context.receipt_key)
            again = gate_insight.run_insight(gate_record=record, tree=tree, baseline_tree={}, task_pool=_rows(12),
                                             runner=lambda _: pytest.fail("a finished insight ran replays"),
                                             context=context, settings=settings)
            assert again == insight
    presented = _evaluate(tmp_path, paired, context=context)
    assert gate_insight.insight_purpose(presented, settings) == "presented"
    skipped = gate_insight.run_insight(gate_record=presented, tree=TREE, baseline_tree={}, task_pool=_rows(12),
                                       runner=lambda _: pytest.fail("no insight model"), context=context,
                                       settings=gate_insight.InsightSettings(model=None))
    assert (skipped["status"], skipped["note"], skipped["runs"]) == ("skipped", "insight_model_not_configured", [])
    continuing = {**presented, "state": "continuing", "final": False}
    assert gate_insight.insight_purpose(continuing, settings) is None


# ── transfer report ───────────────────────────────────────────────────────────────────────


def _transfer_pairs(n: int, seed: int = 3) -> list[dict[str, Any]]:
    rng = random.Random(seed)
    out = []
    for i in range(n):
        x = rng.uniform(-0.3, 0.3)
        out.append({"gate_estimate": x, "insight_estimate": 0.5 * x + rng.gauss(0, 0.05), "calibration": i % 5 == 0})
    return out


def test_transfer_statistics_thresholds_agreement_and_slope() -> None:
    nine = gate_insight.pair_statistics(_transfer_pairs(9))
    assert (nine["agreement"], nine["agreement_needs"], nine["slope"], nine["slope_needs"]) == (None, 10, None, 15)
    pairs = _transfer_pairs(10)
    ten = gate_insight.pair_statistics(pairs)
    agree = sum((p["gate_estimate"] > 0) == (p["insight_estimate"] > 0) for p in pairs)
    z = 1.6448536269514722
    p, n = agree / 10, 10
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    assert ten["agreement"]["agree"] == agree and ten["agreement"]["interval_90"] == pytest.approx([centre - half, centre + half], abs=1e-6)
    assert ten["slope"] is None and ten["calibration_pairs"] == 2
    assert gate_insight.pair_statistics(_transfer_pairs(14))["slope"] is None
    pairs = _transfer_pairs(15)
    fifteen = gate_insight.pair_statistics(pairs)
    xs, ys = [p["gate_estimate"] for p in pairs], [p["insight_estimate"] for p in pairs]
    fit = statistics.linear_regression(xs, ys)
    residual = sum((y - fit.intercept - fit.slope * x) ** 2 for x, y in zip(xs, ys)) / 13
    se = math.sqrt(residual / sum((x - statistics.fmean(xs)) ** 2 for x in xs))
    slope = fifteen["slope"]
    assert slope["slope"] == pytest.approx(fit.slope, abs=1e-6) and slope["se"] == pytest.approx(se, abs=1e-6)
    assert slope["interval_90"] == pytest.approx([fit.slope - 1.770933 * se, fit.slope + 1.770933 * se], abs=1e-5)
    assert "toward 0" in slope["note"] and 0.3 < slope["slope"] < 0.7


# ── service: selection, insight, transfer, preview ───────────────────────────────────────


@pytest.fixture
def data(tmp_path: Path) -> RepoData:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "AGENTS.md").write_bytes(b"Team rules.\n")
    return RepoData(repo, tmp_path / "data").ensure()


def _stream(tmp_path: Path, trees: dict[str, dict[str, str]]) -> Path:
    stream = tmp_path / "stream"
    archive = stream / "state" / "v0001" / "archive" / "archive.json"
    archive.parent.mkdir(parents=True)
    archive.write_text(json.dumps({
        "entries": {tid: {"tree_id": tid, "status": "active", "tree": tree, "validation_passed": True,
                          "applications": 5, "success_sum": 4} for tid, tree in trees.items()},
        "research_champion_id": next(iter(trees)), "daily_champion_id": None}), encoding="utf-8")
    (stream / "state" / "CURRENT").write_text("v0001\n")
    return stream


def _service(data: RepoData, **settings: Any) -> RepositoryRecommendations:
    return RepositoryRecommendations(data, max_new_harness=5, harness_interval_s=0,
                                     settings={"insight_profile": "evoh-observe", **settings})


def _harness(service: RepositoryRecommendations, stream: Path, pool: list[dict[str, Any]], runner: Any = executor,
             **kwargs: Any) -> dict[str, dict[str, Any]]:
    report = service.refresh(stream_roots=[stream], task_pool=pool, runner=runner, evaluate_gates=True, **kwargs)
    return {r["provenance"]["tree_id"]: r for r in report["recommendations"] if r["kind"] == "harness"}


def _decisions(service: RepositoryRecommendations) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (service.root / "decisions.jsonl").read_text().splitlines()]


def test_selection_with_a_differing_daily_model_insight_and_transfer(data: RepoData, tmp_path: Path,
                                                                    capsys: pytest.CaptureFixture[str]) -> None:
    from core.daily_workflows import workflow

    pool = make_pool(tmp_path / "tasks")
    stream = _stream(tmp_path, {"one": TREE, "breaking": {"systemprompt.md": BREAKING}})
    service = _service(data, insight_model=SOL, insight_tasks=12)
    seen: Counter[tuple[str, str, str]] = Counter()

    def run(request: gate.ReplayRequest) -> dict[str, Any]:
        seen[(request.purpose, request.model, request.arm)] += 1
        return executor(request)

    rows = _harness(service, stream, pool, runner=run)
    one, breaking = rows["one"], rows["breaking"]
    assert (one["evidence"]["evidence_level"], one["evidence"]["state"]) == ("non_inferior", "final")
    assert breaking["evidence"]["evidence_level"] == "inferior"
    assert one["gate_model_differs"] is True and one["daily_model"] == SOL and one["evidence"]["gate_model"] == LUNA
    insight = one["insight"]
    assert (insight["purpose"], insight["status"], insight["model"]) == ("presented", "final", SOL)
    assert seen[("insight", SOL, "baseline")] == seen[("insight", SOL, "candidate")] == 12
    assert one["qualification"]["status"] == "final"
    with pytest.raises(ValueError, match="inferior"):
        service.select(breaking["id"], acknowledge_gate_model=True, acknowledge_insufficient=True)
    with pytest.raises(ValueError, match="--acknowledge-gate-model"):
        service.select(one["id"])
    with pytest.raises(ValueError, match="--acknowledge-gate-model"):
        service.select(one["id"], acknowledge_insufficient=True)
    # The transfer report pairs the gate estimate with the daily-model insight, here through the RPC route.
    app = SimpleNamespace(forced=False, directory=data.repo_root, data=data, harness_reload=lambda _: None)
    report = workflow(app, {"action": "recommend.transfer", "args": {}})
    assert report == service.transfer()
    (group,) = report["groups"]
    assert (group["gate_model"], group["insight_model"], group["pairs"]) == (LUNA, SOL, len(group["rows"]))
    assert any(r["insight_id"] == insight["insight_id"] and r["presented"] for r in group["rows"])
    assert report["line"].startswith("Gate transfer: gpt-6-luna#medium→gpt-6.1-sol#high:")
    # The CLI: `evoh recommend transfer`, and `select` needs --acknowledge-gate-model (no daily model is configured there).
    from core.recommend_cli import add_recommend_commands

    parser = argparse.ArgumentParser()
    add_recommend_commands(parser.add_subparsers())
    cli = ["--repo", str(data.repo_root), "--data-root", str(data.root.parent.parent)]
    args = parser.parse_args(["recommend", "transfer", *cli])
    assert args.func(args) == 0 and json.loads(capsys.readouterr().out) == report
    args = parser.parse_args(["recommend", "select", one["id"], *cli])
    with pytest.raises(ValueError, match="--acknowledge-gate-model"):
        args.func(args)
    assert parser.parse_args(["recommend", "select", one["id"], "--acknowledge-gate-model", *cli]).acknowledge_gate_model
    result = service.select(one["id"], acknowledge_gate_model=True)
    assert (result["gate_evidence_level"], result["acknowledged_gate_model"], result["acknowledged_insufficient"]) == (
        "non_inferior", True, False)
    assert result["insight_id"] == insight["insight_id"] and result["gate_model"] == LUNA and result["daily_model"] == SOL
    event = _decisions(service)[-1]
    assert event["action"] == "selected" and event["insight_id"] == insight["insight_id"]
    assert event["acknowledged_gate_model"] is True


def test_selection_without_acknowledgement_when_the_gate_runs_the_daily_model(data: RepoData, tmp_path: Path) -> None:
    service = _service(data, insight_model=LUNA, insight_tasks=12)
    rows = _harness(service, _stream(tmp_path, {"one": TREE}), make_pool(tmp_path / "tasks"))
    assert rows["one"]["gate_model_differs"] is False
    result = service.select(rows["one"]["id"])
    assert result["acknowledged_gate_model"] is False and result["gate_evidence_level"] == "non_inferior"


def test_insight_and_qualification_share_the_job_budget_and_resume(data: RepoData, tmp_path: Path) -> None:
    from core.recommend import run_evaluation_job

    settings, _ = _manifest_pool(tmp_path)
    settings.update(stream_roots=[str(_stream(tmp_path, {"one": TREE}))], insight_model=SOL, insight_tasks=12,
                    insight_profile="evoh-observe")
    payload = {"repo": str(data.repo_root), "data_root": str(data.root.parent.parent)}
    seen: Counter[str] = Counter()

    def costed(request: gate.ReplayRequest) -> dict[str, Any]:
        seen[request.purpose] += 1
        return {**executor(request), "cost_usd": 0.01}

    # $1.005 with the $0.25 headroom per replay: the gate's 72 replays fit, then four insight replays.
    first = run_evaluation_job(payload, cap_usd=1.005, settings=settings, runner=costed)
    assert seen == {"gate": 72, "insight": 4}
    assert (first["status"], first["budget_exhausted"], first["spend_usd"]) == ("evaluated", True, pytest.approx(0.76))
    (report,) = first["gates"]
    assert report["evidence_level"] == "non_inferior" and report["state"] == "final"
    assert (report["insight"]["status"], report["insight"]["note"], report["qualification"]) == ("continuing", "budget",
                                                                                                 "continuing")
    seen.clear()
    second = run_evaluation_job(payload, cap_usd=10.0, settings=settings, runner=costed)
    assert seen == {"insight": 20, "qualification": 12}  # both resumed from their evidence; the final gate ran nothing
    (report,) = second["gates"]
    assert report["insight"]["status"] == "final" and report["qualification"] == "final"


def test_none_continuing_and_insufficient_selection(data: RepoData, tmp_path: Path) -> None:
    pool = make_pool(tmp_path / "tasks", hard=True)  # no executor can repair these tasks: nothing is informative
    stream = _stream(tmp_path, {"one": TREE})
    service = _service(data)
    row = _harness(service, stream, pool, runner=None)["one"]
    assert row["evidence"]["evidence_level"] == "none"
    with pytest.raises(ValueError):
        service.select(row["id"], acknowledge_insufficient=True, acknowledge_gate_model=True)
    calls: list[str] = []

    def run(request: gate.ReplayRequest) -> dict[str, Any]:
        if request.purpose == "gate":
            calls.append(request.run_id)
        return executor(request)

    row = _harness(service, stream, pool, runner=run, should_stop=lambda: len(calls) >= 10)["one"]
    assert (row["evidence"]["evidence_level"], row["evidence"]["state"], row["evidence"]["reason"]) == (
        "insufficient", "continuing", "job_stopped")
    with pytest.raises(ValueError, match="continuing record cannot be selected"):
        service.select(row["id"], acknowledge_insufficient=True, acknowledge_gate_model=True)
    row = _harness(service, stream, pool, runner=run)["one"]
    assert (row["evidence"]["evidence_level"], row["evidence"]["state"], row["evidence"]["reason"]) == (
        "insufficient", "final", "too_few_informative_tasks")
    assert len(calls) == 72  # the job continued the stopped evidence
    with pytest.raises(ValueError, match="--acknowledge-insufficient"):
        service.select(row["id"])
    with pytest.raises(ValueError, match="--acknowledge-insufficient"):
        service.select(row["id"], acknowledge_gate_model=True)
    result = service.select(row["id"], acknowledge_insufficient=True)
    assert (result["gate_evidence_level"], result["acknowledged_insufficient"]) == ("insufficient", True)
    assert _decisions(service)[-1]["acknowledged_insufficient"] is True


def test_cost_preview_counts_cached_and_recorded_work_and_only_warns(data: RepoData, tmp_path: Path,
                                                                    monkeypatch: pytest.MonkeyPatch,
                                                                    capsys: pytest.CaptureFixture[str]) -> None:
    import core.recommend
    from core.recommend_cli import add_gate_commands

    pool = make_pool(tmp_path / "tasks")
    stream = _stream(tmp_path, {"one": TREE, "two": OTHER})
    service = _service(data, insight_model=SOL, insight_tasks=12)
    rows = {r["provenance"]["tree_id"]: r for r in service.refresh(stream_roots=[stream])["recommendations"]}
    preview = service.preview(task_pool=pool, cap_usd=1.0)
    assert [(c["gate_max_replays"], c["qualification_replays"], c["insight_max_replays_if_due"]) for c in preview["candidates"]] \
        == [(72, 12, 24), (72, 0, 24)]
    assert preview["per_replay_usd"] == {"gate": 0.012, "gate_basis": "fallback", "insight": 0.25, "insight_basis": "fallback"}
    assert preview["planned_max_replays"] == 156 and preview["expected_cost_usd"] == pytest.approx(156 * 0.012)
    assert preview["insight_expected_cost_usd_if_due"] == pytest.approx(2 * 24 * 0.25)
    assert preview["planned_looks"] == [12] and any("resumes in a later job" in w for w in preview["warnings"])
    # After one gate ran at $0.02 a replay: its record is final, the other reuses the cached baselines.
    _harness(service, stream, pool, runner=lambda r: {**executor(r), "cost_usd": 0.02}, recommendation_id=rows["one"]["id"])
    after = service.preview(task_pool=pool, cap_usd=100.0)
    assert after["per_replay_usd"]["gate"] == pytest.approx(0.02) and after["per_replay_usd"]["gate_basis"] == "recorded_median"
    by_id = {c["recommendation_id"]: c for c in after["candidates"]}
    assert (by_id[rows["one"]["id"]]["gate_final"], by_id[rows["one"]["id"]]["gate_max_replays"],
            by_id[rows["one"]["id"]]["insight_max_replays_if_due"]) == (True, 0, 0)
    # The daily-model baselines are cached too: only the candidate arm of `two`'s insight remains.
    assert (by_id[rows["two"]["id"]]["gate_max_replays"], by_id[rows["two"]["id"]]["qualification_replays"],
            by_id[rows["two"]["id"]]["insight_max_replays_if_due"]) == (36, 0, 12)
    assert after["planned_max_replays"] == 36 and after["warnings"] == []
    # `evoh gate evaluate` shows the preview; a low cap warns, never refuses; --preview-only queues nothing.
    monkeypatch.setattr(core.recommend, "configured_dev_pool", lambda settings: pool)
    budgets = tmp_path / "budgets.toml"
    budgets.write_text("[scheduler]\ndaily_budgets = { recommend = 5.0 }\n", encoding="utf-8")
    monkeypatch.setenv("EVOH_CONFIG", str(budgets))
    parser = argparse.ArgumentParser()
    add_gate_commands(parser.add_subparsers())
    base = ["gate", "evaluate", "--repo", str(data.repo_root), "--data-root", str(data.root.parent.parent)]
    args = parser.parse_args([*base, "--cap-usd", "0.1", "--preview-only"])
    assert args.func(args) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["queued"] is None
    assert {c["recommendation_id"]: c["gate_max_replays"] for c in shown["preview"]["candidates"]} == {
        rows["one"]["id"]: 0, rows["two"]["id"]: 36}
    assert not (data.root.parent.parent / "scheduler").exists()
    args = parser.parse_args([*base, "--cap-usd", "0.1"])
    assert args.func(args) == 0
    queued = json.loads(capsys.readouterr().out)
    assert queued["queued"]["kind"] == "recommend" and queued["auto_promoted"] is False
    assert any("below the planned maximum" in w for w in queued["preview"]["warnings"])


def test_rpc_preview_route_reports_the_configured_pool(data: RepoData, tmp_path: Path) -> None:
    from core.daily_workflows import workflow

    service = _service(data)
    service.refresh(stream_roots=[_stream(tmp_path, {"one": TREE})])
    app = SimpleNamespace(forced=False, directory=data.repo_root, data=data, harness_reload=lambda _: None)
    preview = workflow(app, {"action": "recommend.preview", "args": {"cap_usd": 1}})
    assert preview["gate_model"] == LUNA and preview["pool_tasks"] == 0
    assert any("first look needs 12" in w for w in preview["warnings"])
    with pytest.raises(PermissionError):
        workflow(SimpleNamespace(forced=True), {"action": "recommend.preview", "args": {}})


# ── promote-daily ─────────────────────────────────────────────────────────────────────────


_SKILL = {"skills/repro-first/SKILL.md": "---\nname: repro-first\ndescription: reproduce first\n---\nRun the narrowest failing test.\n"}
_LOAD = "- When a fix touches an overloaded API, load the `repro-first` skill.\n"
ARCHIVE_A = {"guardrails.md": "- Reproduce the reported failure through the named entry point before editing.\n" + _LOAD, **_SKILL}
ARCHIVE_B = {"guardrails.md": "- Run focused tests before finishing and report limitations.\n" + _LOAD, **_SKILL}


def test_promote_daily_binds_the_daily_champion_as_baseline_like_daily_selection(tmp_path: Path) -> None:
    from core.archive import HarnessArchive
    from core.cli import main as evoh_cli_main

    root = tmp_path / "archive"
    arch = HarnessArchive(root)
    ids = []
    for index, tree in enumerate((ARCHIVE_A, ARCHIVE_B)):
        entry, _ = arch.submit_derived_candidate(source_tree=dict(tree), origin_task_id=f"t{index}",
                                                 origin_group_id=f"g{index}", splitter_fn=lambda files: [])
        arch.record_reexecution(entry.tree_id, replicate_outcomes=[1.0, 1.0])
        ids.append(entry.tree_id)
    arch.promote_block_candidates("b0")
    trees = {tid: dict(HarnessArchive(root).entries[tid].tree) for tid in ids}
    data_root = tmp_path / "data"
    context = gate.GateContext(root=data_root / "repos" / "repo-key" / "recommendations",
                               receipt_key=gate.receipt_key_path(data_root), repository_key="repo-key")
    pool = make_pool(tmp_path / "tasks")

    def evidence(tid: str, baseline: dict[str, str], **kwargs: Any) -> tuple[dict[str, Any], Path]:
        record = gate.evaluate(trees[tid], tree_id=tid, baseline_tree=baseline, task_pool=pool, runner=executor,
                               context=context, **kwargs)
        return record, context.root / "gates" / record["evidence_key"][:32] / "record.json"

    def promote(tid: str, path: Path) -> int:
        return evoh_cli_main(["archive", "promote-daily", "--root", str(root), "--tree-id", tid, "--data-root", str(data_root),
                              "--gate-evaluation", str(path), "--operator-approved"])

    first, first_path = evidence(ids[0], {})
    assert promote(ids[0], first_path) == 0 and HarnessArchive(root).daily_champion_id == ids[0]
    # B measured against H0 no longer binds: the daily champion is A.
    stale, stale_path = evidence(ids[1], {})
    assert stale["evidence_level"] == "non_inferior"
    with pytest.raises(PermissionError, match="another baseline"):
        promote(ids[1], stale_path)
    # A continuing record against the champion is refused: only a final non_inferior promotes.

    def stop(_: gate.ReplayRequest) -> dict[str, Any]:
        raise gate.BudgetExhausted("cap")

    budget = gate.GateContext(root=tmp_path / "other" / "repos" / "repo-key" / "recommendations",
                              receipt_key=gate.receipt_key_path(data_root), repository_key="repo-key")
    partial = gate.evaluate(trees[ids[1]], tree_id=ids[1], baseline_tree=trees[ids[0]], task_pool=pool, runner=stop,
                            context=budget)
    with pytest.raises(PermissionError, match="final 'non_inferior'"):
        promote(ids[1], budget.root / "gates" / partial["evidence_key"][:32] / "record.json")
    fresh, fresh_path = evidence(ids[1], trees[ids[0]])
    receipt = gate.load_evidence(fresh_path)[1]
    # The same verified_level daily selection uses accepts exactly this record.
    assert gate.verified_level(fresh, tree=trees[ids[1]], baseline_tree=trees[ids[0]], receipt=receipt,
                               key_path=context.receipt_key) == "non_inferior"
    assert gate.verified_level(stale, tree=trees[ids[1]], baseline_tree=trees[ids[0]], receipt=gate.load_evidence(stale_path)[1],
                               key_path=context.receipt_key) is None
    assert promote(ids[1], fresh_path) == 0
    arch = HarnessArchive(root)
    assert arch.daily_champion_id == ids[1]
    promoted = arch.daily_promotions[-1]["gate_evaluation"]
    assert promoted["computed_gate"]["baseline_tree_hash"] == HT.tree_fingerprint(trees[ids[0]])
    assert promoted["computed_gate"]["schema"] == gate.SCHEMA and "planted_controls" not in promoted
    assert promoted["replay_non_inferiority"]["n_tasks"] == 12 and promoted["evidence_level"] == "non_inferior"


# ── Monte Carlo (slow) ────────────────────────────────────────────────────────────────────


def _base_rate(kind: str, rng: random.Random) -> float:
    if kind == "mid":
        return rng.uniform(0.3, 0.7)
    u = rng.random()  # mixed: 20% near floor, 60% middle, 20% near ceiling
    return rng.uniform(0.0, 0.15) if u < 0.2 else rng.uniform(0.85, 1.0) if u >= 0.8 else rng.uniform(0.2, 0.8)


def simulate(kind: str, delta: float, *, reps: int, seed: int, tasks: int = 30) -> dict[str, float]:
    """Level frequencies of the default gate (looks 12/20/30, 3 trials, OBF) on Bernoulli trials."""
    cfg = gate.GateConfig()
    rng = random.Random(seed)
    names = [f"t{i}" for i in range(tasks)]
    counts: Counter[str] = Counter()
    for _ in range(reps):
        runs = []
        for name in names:
            base = _base_rate(kind, rng)
            cand = min(1.0, max(0.0, base + delta))
            for trial in range(cfg.trials):
                runs.append({"task_id": name, "arm": "baseline", "trial": trial, "score": float(rng.random() < base), "completed": True})
                runs.append({"task_id": name, "arm": "candidate", "trial": trial, "score": float(rng.random() < cand), "completed": True})
        counts[gate.decide(runs, names, cfg)["level"]] += 1
    return {level: counts[level] / reps for level in gate.LEVELS}


@SLOW
@pytest.mark.parametrize("kind,delta,level,bound", [
    ("mid", -0.05, "non_inferior", ("at_most", 0.05 + 0.025)),
    ("mid", -0.15, "non_inferior", ("at_most", 0.02)),
    ("mixed", -0.15, "non_inferior", ("at_most", 0.02)),
    ("mixed", 0.2, "non_inferior", ("at_least", 0.85)),
    ("mixed", -0.3, "inferior", ("at_least", 0.8)),
    ("mid", -0.3, "inferior", ("at_least", 0.8)),
])
def test_error_rates_and_power_by_simulation(kind: str, delta: float, level: str, bound: tuple[str, float]) -> None:
    rates = simulate(kind, delta, reps=4000, seed=20261216)
    side, limit = bound
    assert (rates[level] <= limit) if side == "at_most" else (rates[level] >= limit), rates


@SLOW
def test_the_permutation_test_holds_its_size_under_a_sign_symmetric_null() -> None:
    rng = random.Random(7)
    graded = [i / 3 for i in range(-3, 4)]
    rejections = 0
    reps = 4000
    for _ in range(reps):
        # Sign-symmetric shifted values: P(p_ni <= alpha) must not exceed alpha (+3 standard errors).
        values = [rng.choice((-1, 1)) * abs(rng.choice(graded) + rng.uniform(-0.05, 0.05)) for _ in range(12)]
        rejections += gate.permutation_p_values(values)[0] <= 0.05 + gate.TOLERANCE
    assert rejections / reps <= 0.05 + 3 * math.sqrt(0.05 * 0.95 / reps)

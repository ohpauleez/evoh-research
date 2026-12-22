"""P6/Q4 analysis package (`core/lid_eval_analysis.py`): statistics primitives, every pre-registered estimator on
synthetic data with KNOWN effects (recovered) and with no effect or an effect on the margin (nominal error kept, small
fixed-seed simulations), the LID-1 gate then Holm (FWER), the LID verdict, blinding and frozen inputs (evaluation and
probe rows, labels), the write-once freeze, the feasibility-only Stage A' checkpoint, the power simulation, and the CLI.
Probe-mode estimators have their own tests in `test_lid_eval_probe.py`, the labeller in `test_lid_eval_label.py`."""
from __future__ import annotations

import argparse
from collections import Counter
import inspect
import itertools
import json
from pathlib import Path
import random
import statistics
import sys
import types
from typing import Mapping

import pytest

from core import gate
from core import lid_eval as LE
from core import lid_eval_analysis as A
from core import lid_probe_analysis as PA


def spec(**over) -> dict:
    s = json.loads(json.dumps(A.DEFAULT_SPEC))
    s.update(bootstrap_iters=60, pvalue_iters=400, permutations=199, bayes={"iters": 300, "warmup": 200, "chains": 2})
    for k, v in over.items():
        s[k] = {**s[k], **v} if isinstance(v, dict) and isinstance(s.get(k), dict) else v
    return s


def row(task: str, arm: str, rep: int, *, split: str = "PROSPECTIVE", panel: str | None = "pilot", kind: str = "single",
        constituents=(), full: bool | None = True, graded: float | None = None, group: str | None = None,
        status: str = "completed", cost: float | None = None, program_calls=(), records=None, purpose: str | None = None,
        eval_id: str | None = None, programs: bool | None = None) -> dict:
    r = {"schema": LE.RUN_SCHEMA, "eval_id": eval_id or f"{task}|{arm}|{rep}", "task_id": task, "group_id": group or f"g-{task}",
         "split": split, "panel": panel if split == "PROSPECTIVE" else None, "kind": kind, "constituents": list(constituents),
         "arm": arm, "replicate": rep, "status": status, "full_pass": full, "cost_usd": cost,
         "graded_outcome": graded if graded is not None else (None if full is None else (1.0 if full else 0.0)),
         "program_calls": list(program_calls), "purpose": purpose}
    if eval_id is not None:
        r["unit_key"] = f"{task}|{arm}|{rep}"
    if programs is not None:
        r["programs"] = programs
    if records is not None:
        r["tool_records"] = records
    return LE.normalize_run(r)


REP = "prefix_abstract"


def make_data(runs: list[dict], measures: dict | None = None, s: dict | None = None, panel: str = "pilot",
              c1_margin: float = 0.05) -> A.Data:
    info = A.task_info(runs)
    return A.Data(spec=s or spec(), rep=REP, panel=panel, runs=runs, measures=measures or {},
                  calls=LE.subcall_rows(runs), info=info, cluster=A.task_clusters(info), c1_margin=c1_margin)


def meas(r: dict, **vals) -> dict:
    """A measures row with the same values under the primary (prefix) and the full representation."""
    return {"key": r["key"], "measures": {REP: dict(vals), "abstract": dict(vals), REP + "_noprog": dict(vals)}, "oracle": {}}


def program_call(correct: list[bool | None], *, unanswered: int = 0, program: str = "triage_build_log",
                 locality: str = "bounded") -> dict:
    """A P1-shaped program call: one linked check per answered sub-call, plus `unanswered` dispatched sub-calls."""
    checks = [{"program_name": program, "sub_call": i, "oracle_kind": "build_failure_category", "oracle_passed": c,
               "linked": True, "input_chars": 800, "locality": locality} for i, c in enumerate(correct)]
    return {"program": program, "locality": locality, "subcalls_dispatched": len(correct) + unanswered,
            "subcalls_answered": len(correct), "subcall_checks": checks}


def rejection_rate(pvals: list[float], alpha: float = 0.05) -> float:
    return sum(1 for p in pvals if p is not None and p <= alpha) / len(pvals)


# --------------------------------------------------------------------------------------------------
# Primitives
# --------------------------------------------------------------------------------------------------


def test_sign_flip_equals_gate_and_brute_force_enumeration() -> None:
    rng = random.Random(3)
    for _ in range(20):
        vals = [round(rng.uniform(-1, 1), 3) for _ in range(rng.randint(1, 9))]
        res = A.sign_flip(vals)
        g = gate.permutation_p_values(vals)
        assert (res["p_greater"], res["p_less"]) == (g[0], g[1])
        w = [gate.grid(v) for v in vals]
        obs = sum(w)
        flips = [sum(s * abs(x) for s, x in zip(signs, w)) for signs in itertools.product((1, -1), repeat=len(w))]
        assert res["p_greater"] == pytest.approx(sum(1 for f in flips if f >= obs) / len(flips))
        assert res["p_less"] == pytest.approx(sum(1 for f in flips if f <= obs) / len(flips))
    assert A.sign_flip([])["p_greater"] is None


def test_holm_step_down_and_missing_tests_count_in_the_family() -> None:
    h = A.holm({"a": 0.01, "b": 0.04, "c": 0.03, "d": 0.005})
    assert [h[k]["reject"] for k in "dacb"] == [True, True, False, False]
    assert [round(h[k]["p_holm"], 6) for k in "dacb"] == [0.02, 0.03, 0.06, 0.06]
    h2 = A.holm({"a": 0.03, "b": None})
    assert not h2["a"]["reject"] and h2["a"]["p_holm"] == pytest.approx(0.06) and h2["b"]["available"] is False  # m stays 2
    assert A.holm({"a": 0.03})["a"]["reject"]


def test_tost_and_bootstrap_p_values() -> None:
    rng = random.Random(1)
    near0 = [rng.gauss(0.0, 0.03) for _ in range(2000)]
    at_margin = [rng.gauss(-0.10, 0.03) for _ in range(2000)]
    assert A.tost_bootstrap(near0, 0.10) < 0.01 and 0.4 < A.tost_bootstrap(at_margin, 0.10) < 0.6
    assert A.bootstrap_p_greater([0.1, 0.2, -0.1]) == pytest.approx(2 / 4)
    assert A.tost_bootstrap([], 0.1) is None
    assert A.bootstrap_p_le([-0.2, 0.0, 0.1], -0.1) == pytest.approx(2 / 4) and A.bootstrap_p_le([], 0.0) is None
    # studentized non-inferiority: at the margin p = 0.5; small-sample SE inflation sqrt(k / (k - 1)) and t(k - 1)
    assert A.noninferiority_p(-0.1, 0.04, 0.1, 21) == pytest.approx(0.5)
    z = 0.1 / (0.04 * (21 / 20) ** 0.5)
    assert A.noninferiority_p(0.0, 0.04, 0.1, 21) == pytest.approx(1 - gate._t_cdf(z, 20))
    assert A.noninferiority_p(0.0, 0.04, 0.1, 21) > 1 - statistics.NormalDist().cdf(0.1 / 0.04)  # more conservative than z
    assert A.noninferiority_p(None, 0.04, 0.1, 21) is None and A.noninferiority_p(0.0, 0.0, 0.1, 5) == 0.0


def test_shapley_on_a_2x2_equals_the_factorial_main_effects_and_is_efficient() -> None:
    v = {frozenset(): 0.4, frozenset({"tree"}): 0.5, frozenset({"programs"}): 0.6, frozenset({"tree", "programs"}): 0.9}
    phi = A.shapley_exact(["tree", "programs"], v)
    assert phi["programs"] == pytest.approx(0.5 * ((0.6 - 0.4) + (0.9 - 0.5)))
    assert phi["tree"] == pytest.approx(0.5 * ((0.5 - 0.4) + (0.9 - 0.6)))
    assert sum(phi.values()) == pytest.approx(0.9 - 0.4)
    rng = random.Random(2)
    players = ["a", "b", "c"]
    v3 = {frozenset(s): rng.random() for n in range(4) for s in itertools.combinations(players, n)}
    phi3 = A.shapley_exact(players, v3)
    assert sum(phi3.values()) == pytest.approx(v3[frozenset(players)] - v3[frozenset()])
    add = {s: sum({"a": 0.1, "b": 0.2, "c": 0.3}[p] for p in s) for s in v3}
    assert A.shapley_exact(players, add) == pytest.approx({"a": 0.1, "b": 0.2, "c": 0.3})


def test_icc_and_variance_components_recover_a_known_structure() -> None:
    rng = random.Random(4)
    groups, cells = [], {}
    for t in range(800):
        mu = rng.gauss(0, 1.0)
        groups.append([mu + rng.gauss(0, 1.0) for _ in range(4)])
        for a, shift in (("x", 0.0), ("y", 0.5)):
            inter = rng.gauss(0, 0.5)
            cells[(f"t{t}", a)] = [mu + shift + inter + rng.gauss(0, 1.0) for _ in range(3)]
    icc = A.icc_oneway(groups)
    assert 0.4 < icc["icc"] < 0.6
    vc = A.variance_components(cells)
    c = vc["components"]
    assert 0.75 < c["task"] < 1.25 and 0.15 < c["task_x_arm"] < 0.35 and 0.85 < c["residual"] < 1.15
    assert A.icc_oneway([[1.0]])["icc"] is None and not A.variance_components({("t", "x"): [1.0, 1.0]})["available"]


def test_clusters_merge_composites_with_their_constituent_groups() -> None:
    runs = [row("gson-fault-a", "h0", 0, group="g1"), row("gson-fault-b", "h0", 0, group="g2"),
            row("gson-fault-c", "h0", 0, group="g3"), row("gson-fault-d", "h0", 0, group="g3"),
            row("gson-cmp-ab", "h0", 0, kind="composite2", constituents=["gson-fault-a", "gson-fault-b"], group="gc"),
            LE.normalize_run({"task_id": "gson-cmp-xy", "split": "PROSPECTIVE", "panel": "pilot", "kind": "composite2",
                              "arm": "h0", "group_id": "gxy", "lineage_group_ids": ["gxy", "g5", "g6"],
                              "constituents": ["gson-fault-x", "gson-fault-y"], "status": "completed"}),
            row("gson-fault-e", "h0", 0, group="g5")]
    cl = A.task_clusters(A.task_info(runs))
    assert cl["gson-fault-a"] == cl["gson-fault-b"] == cl["gson-cmp-ab"]
    assert cl["gson-fault-c"] == cl["gson-fault-d"] != cl["gson-fault-a"]
    assert cl["gson-cmp-xy"] == cl["gson-fault-e"]  # P1's lineage groups link a composite to a reused group


def test_logistic_map_recovers_coefficients_and_stays_finite_under_separation() -> None:
    rng = random.Random(5)
    x, y = [], []
    for _ in range(4000):
        a, b = float(rng.random() < 0.5), float(rng.random() < 0.5)
        x.append([1.0, a, b, a * b])
        y.append(float(rng.random() < A._expit(-0.5 + 1.0 * a + 0.5 * b - 1.0 * a * b)))
    beta = A.logistic_map(x, y)
    assert beta == pytest.approx([-0.5, 1.0, 0.5, -1.0], abs=0.25)
    sep = A.logistic_map([[1.0, 0.0]] * 10 + [[1.0, 1.0]] * 10, [0.0] * 10 + [1.0] * 10)
    assert sep is not None and 2 < sep[1] < 15


def test_hierarchical_logistic_detects_a_strong_arm_effect() -> None:
    rng = random.Random(6)
    x, y, g = [], [], []
    for t in range(30):
        u = rng.gauss(0, 1.0)
        for arm in (0.0, 1.0):
            for _ in range(3):
                x.append([1.0, arm])
                y.append(float(rng.random() < A._expit(-0.5 + 2.0 * arm + u)))
                g.append(f"t{t}")
    res = A.hier_logistic(x, y, g, names=("b0", "b1"), iters=800, warmup=400, chains=2, seed=1)
    post = res["posterior"]["b1"]
    assert post["p_gt_0"] > 0.97 and 0.8 < post["mean"] < 3.5 and post["rhat"] < 1.2
    assert res["cells"] == 60 and res["groups"] == 30


# --------------------------------------------------------------------------------------------------
# Estimators with known effects and under the null
# --------------------------------------------------------------------------------------------------


def ret_runs(rng: random.Random, *, n: int = 24, effect: float = 0.0, r: int = 3) -> list[dict]:
    out = []
    for i in range(n):
        p = rng.choice([0.0, 0.2, 0.5, 0.8, 1.0, 1.0])
        for arm, pp in (("h0p", p), ("s1", min(1.0, p + effect))):
            out += [row(f"gson-fault-p{i}", arm, k, full=rng.random() < pp, cost=0.02) for k in range(r)]
    return out


def test_ret1_recovers_a_retained_gain_and_keeps_nominal_error_under_the_null() -> None:
    s = spec(ret1={"champions": ["s1"]})
    res = A.est_ret1(make_data(ret_runs(random.Random(1), n=40, effect=0.35), s=s), bayes=False)[0]
    assert res["available"] and res["p"] < 0.01 and 0.15 < res["estimate"] < 0.4 and res["ci95"][0] > 0
    assert res["test"].startswith("exact sign-flip")
    pvals = [A.est_ret1(make_data(ret_runs(random.Random(100 + i)), s=spec(ret1={"champions": ["s1"]}, bootstrap_iters=5)),
                        bayes=False)[0]["p"] for i in range(150)]
    assert rejection_rate(pvals) <= 0.09


def cg_runs(rng: random.Random, *, n: int = 16, gamma: tuple[float, float] = (0.3, 0.3), r: int = 3,
            zero_product: int = 0) -> list[dict]:
    """Composites inherit their constituents' rates: p_AB = p_A p_B (1 - gamma_arm)."""
    out = []
    for c in range(n + zero_product):
        a, b = f"gson-fault-a{c}", f"gson-fault-b{c}"
        pa, pb = (0.0, 1.0) if c >= n else (rng.choice([0.7, 0.9, 1.0]), rng.choice([0.7, 0.9, 1.0]))
        for arm, g in (("h0", gamma[0]), ("h0p", gamma[1])):
            out += [row(a, arm, k, full=rng.random() < pa, group=f"ga{c}") for k in range(r)]
            out += [row(b, arm, k, full=rng.random() < pb, group=f"gb{c}") for k in range(r)]
            out += [row(f"gson-cmp-{c}", arm, k, kind="composite2", constituents=[a, b], full=rng.random() < pa * pb * (1 - g),
                        group=f"gc{c}") for k in range(r)]
    return out


def test_cg1_relative_gap_recovers_narrowing_and_keeps_nominal_error_under_the_null() -> None:
    res = A.est_cg1(make_data(cg_runs(random.Random(2), n=24, gamma=(0.45, 0.05), zero_product=2), s=spec(permutations=999)), bayes=False)
    assert res["available"] and res["p"] < 0.01 and res["estimate"] > 0.2 and res["n_composites"] == 24
    assert res["gamma"]["h0"] > res["gamma"]["h0p"] and len(res["dropped_zero_product"]) == 2
    assert res["additive_gap"]["estimate"] > 0 and res["additive_gap"]["label"] == "sensitivity"
    assert res["test"].startswith("arm-swap randomization") and res["p_mc_se"] is not None
    assert res["logistic"]["coefficients"]["b3_interaction"] > 0
    pvals = [A.est_cg1(make_data(cg_runs(random.Random(200 + i)), s=spec(bootstrap_iters=5)), bayes=False)["p"]
             for i in range(120)]
    assert rejection_rate(pvals) <= 0.09


def test_cg1_excludes_dev_composites_run_before_the_freeze() -> None:
    runs = cg_runs(random.Random(3), n=6, gamma=(0.4, 0.1))
    dev = [dict(r, split="DEV", panel=None) for r in cg_runs(random.Random(4), n=2, gamma=(0.4, 0.1))]
    dev = [dict(r, task_id=r["task_id"].replace("gson-", "gson-dev"), key="dev" + r["key"],
                constituents=[c.replace("gson-", "gson-dev") for c in r["constituents"]]) for r in dev]
    data = make_data(runs + dev)
    full = A.est_cg1(data, bayes=False)
    assert full["by_stratum"]["DEV"]["n"] == 2
    exposed = A.prior_exposed_composites([dict(dev[-1], purpose="reference")])
    assert exposed == {"gson-devcmp-1"}
    data.excluded_composites = exposed
    part = A.est_cg1(data, bayes=False)
    assert part["by_stratum"]["DEV"]["n"] == 1 and part["excluded_composites"] == ["gson-devcmp-1"]
    assert A.prior_exposed_composites([dict(dev[-1], purpose="confirmatory")]) == set()


def lid2_runs(rng: random.Random, *, dev_acc: float, held_acc: float, n_dev: int = 20, n_held: int = 30, calls: int = 3,
              held_unanswered: int = 0, comp_acc: float | None = None) -> list[dict]:
    out = []

    def pc(acc: float, unanswered: int = 0) -> list[dict]:
        a = min(1.0, max(0.0, acc + rng.gauss(0, 0.05)))
        return [program_call([rng.random() < a for _ in range(calls)], unanswered=unanswered)]

    for i in range(n_dev):
        for k in range(2):
            out.append(row(f"gson-fault-d{i}", "h0p", k, split="DEV", kind="dev-single", program_calls=pc(dev_acc)))
    for i in range(n_held):
        for k in range(3):
            out.append(row(f"gson-fault-p{i}", "h0p", k, program_calls=pc(held_acc, held_unanswered)))
    if comp_acc is not None:
        for i in range(n_held // 3):
            for k in range(3):
                out.append(row(f"gson-cmp-p{i}", "h0p", k, kind="composite2", constituents=[f"gson-fault-p{2 * i}", f"gson-fault-p{2 * i + 1}"],
                               program_calls=pc(comp_acc)))
    return out


def test_c2e_natural_use_noninferiority_and_nominal_error_at_the_margin() -> None:
    res = A.est_c2e(make_data(lid2_runs(random.Random(3), dev_acc=0.88, held_acc=0.88, n_dev=40, n_held=60),
                              s=spec(pvalue_iters=600)))
    assert res["available"] and res["id"] == "C2-E" and res["p"] <= 0.05 and abs(res["estimate"]) < 0.05
    assert res["ci90"][0] > -0.10 and res["ci90"][1] < 0.10 and not res["materially_lower"] and res["p_mc_se"] is not None
    assert res["program_rates"]["h0p"]["program_call_rate"] == 1.0 and res["program_rates"]["h0p"]["answer_rate"] == 1.0
    # rows without `invoked_by` (Stage A records) are the executor's; `all` combines the invokers
    assert {r["invoked_by"] for r in res["by_invoker"]} == {"all", "executor"}
    assert res["by_invoker_difference"]["executor"]["available"] and not res["by_invoker_difference"]["hook"]["available"]
    low = A.est_c2e(make_data(lid2_runs(random.Random(4), dev_acc=0.9, held_acc=0.6), s=spec(pvalue_iters=200)))
    assert low["materially_lower"] and low["p"] > 0.5
    pvals = [A.est_c2e(make_data(lid2_runs(random.Random(300 + i), dev_acc=0.75, held_acc=0.65),
                                 s=spec(pvalue_iters=200, bootstrap_iters=5)))["p"] for i in range(50)]
    assert rejection_rate(pvals) <= 0.12  # the true difference sits on the margin: nominal 0.05


def test_c2e_counts_unanswered_dispatched_subcalls_as_not_correct() -> None:
    res = A.est_c2e(make_data(lid2_runs(random.Random(5), dev_acc=0.9, held_acc=0.9, n_dev=30, n_held=30, held_unanswered=2),
                              s=spec(pvalue_iters=300)))
    # 3 answered + 2 unanswered per held-out run: primary accuracy about 0.9 * 3 / 5 = 0.54
    assert res["heldout_accuracy"] == pytest.approx(0.54, abs=0.05) and res["estimate"] < -0.3 and res["materially_lower"]
    assert res["program_rates"]["h0p"]["answer_rate"] < 0.8
    assert not A.est_c2e(make_data([r for r in lid2_runs(random.Random(5), dev_acc=0.9, held_acc=0.9) if r["split"] == "DEV"]))["available"]


def sim_runs(rng: random.Random, *, held_shift: float, arms=("h0p",), n_dev: int = 20, n_held: int = 20,
             arm_effect: Mapping | None = None) -> tuple[list[dict], dict]:
    """Prefix similarities: DEV tasks around 0.65, held-out around 0.65 + held_shift; `arm_effect` adds per arm and split."""
    runs, ms = [], {}
    eff = arm_effect or {}
    for split, n, base in (("DEV", n_dev, 0.65), ("PROSPECTIVE", n_held, 0.65 + held_shift)):
        for i in range(n):
            t = rng.gauss(base, 0.03)
            for arm in arms:
                for k in range(2):
                    task = f"gson-fault-{'d' if split == 'DEV' else 'p'}{i}"
                    r = row(task, arm, k, split=split, kind="dev-single" if split == "DEV" else "single")
                    runs.append(r)
                    ms[r["key"]] = meas(r, sim_knn_success=t + eff.get((arm, split), 0.0) + rng.gauss(0, 0.01),
                                        len_tokens_knn_success=rng.random())
    return runs, ms


def test_condition1_noninferiority_on_held_out_tasks() -> None:
    runs, ms = sim_runs(random.Random(7), held_shift=0.0, n_dev=30, n_held=25)
    ok = A.est_cond1(make_data(runs, ms, s=spec(pvalue_iters=800), c1_margin=0.05))
    assert ok["available"] and ok["p"] < 0.01 and abs(ok["estimate"]) < 0.03 and ok["margin"] == 0.05
    runs, ms = sim_runs(random.Random(8), held_shift=-0.10, n_dev=30, n_held=25)
    bad = A.est_cond1(make_data(runs, ms, s=spec(pvalue_iters=800), c1_margin=0.05))
    assert bad["p"] > 0.5 and bad["estimate"] < -0.07
    pvals = []
    for i in range(60):
        runs, ms = sim_runs(random.Random(900 + i), held_shift=-0.05)  # the true difference sits on the margin
        pvals.append(A.est_cond1(make_data(runs, ms, s=spec(pvalue_iters=300, bootstrap_iters=5), c1_margin=0.05))["p"])
    assert rejection_rate(pvals) <= 0.12


def lid3a_runs(rng: random.Random, *, offset: float, n: int = 30, informative: bool = True) -> tuple[list[dict], dict]:
    """Held-out singles in h0 and h0p: neighbour full-pass rate = p + offset (informative) or a draw unrelated to p;
    the length-only neighbours are always uninformative."""
    runs, ms = [], {}
    for i in range(n):
        p = rng.choice([0.2, 0.4, 0.5, 0.7])
        for arm in ("h0", "h0p"):
            for k in range(3):
                r = row(f"gson-fault-p{i}", arm, k, full=rng.random() < p)
                runs.append(r)
                nf = p + offset if informative else rng.choice([0.2, 0.4, 0.5, 0.7]) + offset
                ms[r["key"]] = meas(r, neighbor_full_pass=nf, neighbor_full_pass_len=rng.choice([0.2, 0.4, 0.5, 0.7]))
    return runs, ms


def test_lid3a_transfer_is_decided_on_the_level_and_must_beat_length_only_neighbours() -> None:
    runs, ms = lid3a_runs(random.Random(9), offset=0.0, n=40)
    ok = A.est_lid3a(make_data(runs, ms))
    assert ok["available"] and ok["p"] < 0.01 and abs(ok["estimate"]) < 0.06 and not ok["refuted"]
    sup = ok["supporting"]
    assert ok["extra_condition"] and sup["beats_length_control"] and sup["r"] > 0.5 and sup["r"] > sup["r_length_control"]
    runs, ms = lid3a_runs(random.Random(10), offset=0.3)
    far = A.est_lid3a(make_data(runs, ms))
    assert far["refuted"] and far["p"] > 0.5
    runs, ms = lid3a_runs(random.Random(11), offset=0.0, informative=False)
    flat = A.est_lid3a(make_data(runs, ms))
    assert flat["supporting"]["r"] < 0.4  # the level may hold, but prediction is no better than length alone
    pvals = []
    for i in range(80):
        runs, ms = lid3a_runs(random.Random(400 + i), offset=0.10, n=20)  # the true drop sits on the margin
        pvals.append(A.est_lid3a(make_data(runs, ms, s=spec(bootstrap_iters=5, permutations=9)))["p"])
    assert rejection_rate(pvals) <= 0.11


def lid3b_runs(rng: random.Random, *, beta_a: float, beta_b: float, n: int = 40) -> tuple[list[dict], dict]:
    runs, ms = [], {}
    for i in range(n):
        for arm in ("h0p", "h0p-unbounded"):
            a, b = rng.uniform(0.0, 0.5), rng.choice([0.0, 0.1, 0.2, 0.3, 0.4])
            drop = 0.05 + beta_a * a + beta_b * b + rng.gauss(0, 0.03)
            wrong = round(b * 10)
            for k in range(2):
                # sub-call error B = 1 - correct / dispatched: unanswered dispatched sub-calls count as wrong
                correct = [j >= wrong for j in range(10)][k * 5:(k + 1) * 5]
                answered = [c for c in correct if c] + [False for c in correct if not c][: len([c for c in correct if not c]) // 2]
                calls = [program_call(answered, unanswered=5 - len(answered))]
                r = row(f"gson-fault-p{i}", arm, k, graded=min(1.0, max(0.0, 0.95 - drop)), full=None, program_calls=calls)
                runs.append(r)
                ms[r["key"]] = meas(r, neighbor_reward=0.95, sim_knn_success=1 - a)
    return runs, ms


def test_lid3b_recovers_both_gap_terms_and_needs_both() -> None:
    runs, ms = lid3b_runs(random.Random(6), beta_a=0.5, beta_b=0.8)
    res = A.est_lid3b(make_data(runs, ms, s=spec(pvalue_iters=600)))
    assert res["available"] and res["p"] < 0.01 and res["representation"] == REP
    assert res["estimate"]["beta_A"] == pytest.approx(0.5, abs=0.1) and res["estimate"]["beta_B"] == pytest.approx(0.8, abs=0.1)
    runs, ms = lid3b_runs(random.Random(7), beta_a=0.5, beta_b=0.0)
    only_a = A.est_lid3b(make_data(runs, ms, s=spec(pvalue_iters=600)))
    assert only_a["p_A"] < 0.01 and only_a["p"] > 0.05  # intersection-union: one term is not enough


def test_lid4_is_a_difference_in_differences_with_sensitivities() -> None:
    effect = {("h0p", "PROSPECTIVE"): 0.08, ("h0p", "DEV"): 0.02}
    runs, ms = sim_runs(random.Random(12), held_shift=0.0, arms=("h0", "h0p"), arm_effect=effect)
    res = A.est_lid4(make_data(runs, ms, s=spec(permutations=999)))
    assert res["available"] and res["p"] < 0.01 and res["estimate"] == pytest.approx(0.06, abs=0.01)
    assert res["heldout_arm_effect"] == pytest.approx(0.08, abs=0.01) and res["dev_arm_effect"] == pytest.approx(0.02, abs=0.01)
    assert res["sensitivity"]["without_program_lines"]["estimate"] == pytest.approx(res["estimate"])
    assert abs(res["sensitivity"]["token_length_control"]["estimate"]) < 0.15
    same = {("h0p", "PROSPECTIVE"): 0.05, ("h0p", "DEV"): 0.05}  # the programs raise similarity everywhere: no DiD
    runs, ms = sim_runs(random.Random(13), held_shift=0.0, arms=("h0", "h0p"), arm_effect=same)
    assert A.est_lid4(make_data(runs, ms, s=spec(permutations=999)))["p"] > 0.05


def test_caus1_factorial_effects_interaction_and_shapley_shares() -> None:
    cells = {"h0": 4, "h0p": 6, "s1-noprog": 5, "s1": 9}  # passes out of 10 per task
    runs = []
    for i in range(12):
        for arm, k in cells.items():
            runs += [row(f"gson-fault-p{i}", arm, j, full=j < k) for j in range(10)]
    res = {r["id"]: r for r in A.est_caus1(make_data(runs))}
    assert res["CAUS-1:programs"]["estimate"] == pytest.approx(0.3) and res["CAUS-1:tree"]["estimate"] == pytest.approx(0.2)
    assert res["CAUS-1:interaction"]["estimate"] == pytest.approx(0.2)
    assert res["CAUS-1:programs"]["shapley_share"] == pytest.approx(0.6) and res["CAUS-1:tree"]["shapley_share"] == pytest.approx(0.4)
    assert res["CAUS-1:programs"]["p"] == pytest.approx(2 / 2 ** 12)  # every task agrees: the smallest two-sided p
    partial = [r for r in runs if r["arm"] != "s1-noprog"]
    assert not A.est_caus1(make_data(partial))[0]["available"]


def test_missing_outcomes_are_excluded_never_zero() -> None:
    rng = random.Random(9)
    runs = ret_runs(rng, n=20, effect=0.2)
    s = spec(ret1={"champions": ["s1"]})
    base = A.est_ret1(make_data(runs, s=s), bayes=False)[0]
    extra = []
    for i in range(20):
        extra.append(row(f"gson-fault-p{i}", "s1", 7, status="infra_error", full=None))
        extra.append(row(f"gson-fault-p{i}", "s1", 8, full=None, graded=None))
    with_missing = A.est_ret1(make_data(runs + extra, s=s), bayes=False)[0]
    assert with_missing["estimate"] == base["estimate"] and with_missing["p"] == base["p"]
    zeroed = [dict(r, full=False, completed=True, outcome=0.0) for r in extra]
    assert A.est_ret1(make_data(runs + zeroed, s=s), bayes=False)[0]["estimate"] < base["estimate"]


def test_ret2_repayment_horizon_rules() -> None:
    runs = []
    for i in range(10):
        for arm, k, cost in (("h0p", 5, 0.02), ("s1", 8, 0.02), ("bo4:h0p", 8, 0.10)):
            runs += [row(f"gson-fault-p{i}", arm, j, full=j < k, cost=cost) for j in range(10)]
    res = A.est_ret2(make_data(runs, s=spec(ret2={"learning_cost_usd": {"s1": 40.0}, "value_per_pass_usd": 1.0})))
    h = res["repayment_horizon"]
    assert h["status"] == "repaid" and h["tasks"] == pytest.approx(40.0 / 0.08) and h["tasks_by_value"] == pytest.approx(40 / 0.3)
    assert res["estimate"] == pytest.approx(0.0)
    worse = [dict(r, full=False) if r["arm"] == "s1" else r for r in runs]
    assert A.est_ret2(make_data(worse, s=spec(ret2={"learning_cost_usd": {"s1": 40.0}})))["repayment_horizon"]["status"].startswith("not repaid")
    assert A.est_ret2(make_data(runs))["repayment_horizon"]["status"].startswith("unavailable")


def test_fisher_randomization_redraws_decisions_and_keeps_nominal_error() -> None:
    def diff(us):
        sh = [u.outcome for u in us if u.shown]
        om = [u.outcome for u in us if not u.shown]
        return sum(sh) / len(sh) - sum(om) / len(om) if sh and om else None

    unit = types.SimpleNamespace
    rng = random.Random(14)
    eff = [unit(task_id=f"t{i}", shown=(s := rng.random() < 0.5), p_show=0.5, outcome=0.4 * s + rng.gauss(0, 0.1))
           for i in range(40)]
    res = A.fisher_randomization(eff, diff, draws=499, seed=1)
    assert res["p"] < 0.01 and res["estimate"] > 0.3 and res["draws"] == 499
    pvals = []
    for k in range(100):
        r_ = random.Random(1000 + k)
        null = [unit(task_id=f"t{i}", shown=r_.random() < 0.3, p_show=0.3, outcome=r_.gauss(0, 1)) for i in range(30)]
        pvals.append(A.fisher_randomization(null, diff, draws=99, seed=k)["p"])
    assert rejection_rate(pvals) <= 0.10


def test_caus2_calls_p5_estimators_or_reports_unavailable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import core

    # `from . import lesson_randomization` finds an already-imported submodule through the package attribute, so
    # both the module cache and the attribute are removed (the result must not depend on test order).
    monkeypatch.setitem(sys.modules, "core.lesson_randomization", None)
    monkeypatch.delattr(core, "lesson_randomization", raising=False)
    assert A.est_caus2([tmp_path])["reason"].startswith("core.lesson_randomization (P5) is not importable")
    fake = types.ModuleType("core.lesson_randomization")
    unit = types.SimpleNamespace
    units = [unit(task_id=f"t{i}", scope="improver", shown=bool(j % 2), p_show=0.5, outcome=0.3 * (j % 2) + 0.01 * i)
             for i in range(12) for j in range(4)]
    seen = []

    def pooled(us, n_boot=0, seed=0):
        sh = [u.outcome for u in us if u.shown]
        om = [u.outcome for u in us if not u.shown]
        est = sum(sh) / len(sh) - sum(om) / len(om) if sh and om else None
        return {"estimate": est, "estimable": est is not None, "tasks": len({u.task_id for u in us}),
                "bootstrap": {"ci": [0.2, 0.4]}}

    def extract(d, committed_only=True):
        seen.append(committed_only)
        return (units if not committed_only else units[:24]), {}

    fake.extract_units = extract
    fake.pooled_effect = pooled
    fake.analyze_units = lambda us, **kw: {"schema": "fake"}
    monkeypatch.setitem(sys.modules, "core.lesson_randomization", fake)
    monkeypatch.setattr(core, "lesson_randomization", fake, raising=False)
    res = A.est_caus2([tmp_path], iters=50, perms=199)
    assert res["available"] and res["estimate"] == pytest.approx(0.3) and res["p"] == pytest.approx(1 / 200)
    assert res["test"].startswith("Fisher randomization") and seen == [False, True]
    assert res["units"] == 48 and res["committed_only_check"]["units"] == 24
    assert A.est_caus2([tmp_path], scope="executor")["available"] is False


def test_caus2_against_the_real_p5_module(tmp_path: Path) -> None:
    LR = pytest.importorskip("core.lesson_randomization")
    rng = random.Random(12)
    tasks = []
    for i in range(10):
        decisions, rewards = [], {}
        for j in range(4):
            row_ = LR.decision_row(scope="improver", stage="propose", round_index=1, lesson_id=f"L{j}", seed=rng.randrange(10 ** 9),
                                   p=0.5, rank=j, candidates={"c": f"r{i}-{j}"})
            rewards[f"r{i}-{j}"] = 0.5 + (0.3 if row_["shown"] else 0.0) + rng.gauss(0, 0.02)
            decisions.append(row_)
        tasks.append({"task_id": f"t{i}", "decisions": decisions, "telemetry": {"rewards": rewards},
                      "base_run_outcomes": [0.5, 0.5]})
    stream = tmp_path / "stream"
    (stream / "blocks" / "b0" / "staging").mkdir(parents=True)
    for t in tasks:
        (stream / "blocks" / "b0" / "staging" / f"{t['task_id']}.json").write_text(json.dumps(t))
    (stream / "state" / "v0001").mkdir(parents=True)
    (stream / "state" / "CURRENT").write_text("v0001")
    (stream / "state" / "v0001" / "commit.json").write_text(json.dumps({"kind": "block", "block_id": "b0",
                                                                       "tasks": [t["task_id"] for t in tasks[:6]]}))
    res = A.est_caus2([stream], iters=200, perms=499)
    assert res["available"], res.get("reason")
    assert res["estimate"] == pytest.approx(0.3, abs=0.05) and res["p"] < 0.05 and res["units"] == 40
    assert res["committed_only_check"]["units"] == 24


# --------------------------------------------------------------------------------------------------
# Gatekeeping and the verdict
# --------------------------------------------------------------------------------------------------


def _prim(**ps) -> dict:
    out = {h: {"available": True, "p": 0.001, "extra_condition": True} for h in A.PRIMARY_FAMILY}
    for k, v in ps.items():
        h = k.replace("_", "-").replace("C1-NI", "C1-NI")
        out[h] = {**out[h], **(v if isinstance(v, dict) else {"p": v})}
    return out


def test_lid1_is_the_only_gate_then_holm_across_the_primary_family() -> None:
    assert A.STAGES == (("LID-1",), A.PRIMARY_HOLM) and len(A.PRIMARY_HOLM) == 7
    assert A.PRIMARY_HOLM == ("LID-2", "LID-3a", "C1-NI", "LID-4", "LID-5", "LID-3b", "CG-1")
    assert "CG-M" not in A.PRIMARY_HOLM and "CG-M" in A.SECONDARY_FAMILY and len(A.SECONDARY_FAMILY) == 11
    assert not any(h.startswith("LID-2:") for h in A.PRIMARY_HOLM)
    gk = A.gatekeeping(_prim(), 0.05)
    assert gk["procedure"] == "LID-1 gate, then Holm" and all(d["holds"] for d in gk["decisions"].values())
    closed = A.gatekeeping(_prim(LID_1={"extra_condition": False}), 0.05)  # AUC below 0.6
    assert closed["decisions"]["LID-1"]["reject"] and not closed["decisions"]["LID-1"]["holds"]
    assert not any(closed["decisions"][h]["tested"] for h in A.PRIMARY_HOLM)
    assert not any(A.gatekeeping(_prim(LID_1=0.2), 0.05)["decisions"][h]["tested"] for h in A.PRIMARY_HOLM)
    # no stage after the gate: a failing hypothesis never blocks another
    one = A.gatekeeping(_prim(C1_NI=0.4), 0.05)
    assert not one["decisions"]["C1-NI"]["holds"] and all(one["decisions"][h]["holds"] for h in A.PRIMARY_HOLM if h != "C1-NI")
    every = A.gatekeeping(_prim(**{h: 0.007 for h in A.PRIMARY_HOLM}), 0.05)
    assert all(every["decisions"][h]["holds"] for h in A.PRIMARY_HOLM)  # 0.007 <= 0.05 / 7
    flat = A.gatekeeping(_prim(**{h: 0.0075 for h in A.PRIMARY_HOLM}), 0.05)
    assert not any(flat["decisions"][h]["reject"] for h in A.PRIMARY_HOLM)  # 0.0075 > 0.00714: Holm stops at once
    # an extra condition removes a claim but not the Holm step it occupies
    extra = A.gatekeeping(_prim(LID_3a={"extra_condition": False, "p": 0.001}), 0.05)
    assert extra["decisions"]["LID-3a"]["reject"] and not extra["decisions"]["LID-3a"]["holds"]
    assert extra["decisions"]["CG-1"]["holds"]


def test_gatekeeping_controls_familywise_error() -> None:
    """Strong FWER: a true null placed at the gate and in the Holm family in turn; false nulls get small p-values."""
    rng = random.Random(15)
    for true_null in ("LID-1", "LID-2", "C1-NI", "CG-1"):
        false_rejections = 0
        for _ in range(2000):
            prim = {h: {"available": True, "extra_condition": True,
                        "p": rng.random() if h == true_null else rng.random() * 0.002} for h in A.PRIMARY_FAMILY}
            gk = A.gatekeeping(prim, 0.05)
            false_rejections += gk["decisions"][true_null]["holds"]
        assert false_rejections / 2000 <= 0.05 + 0.015, true_null
    # two true nulls in the Holm family: at most one false rejection rate alpha in total
    fw = 0
    for _ in range(2000):
        prim = {h: {"available": True, "extra_condition": True,
                    "p": rng.random() if h in ("LID-4", "CG-1") else rng.random() * 0.002} for h in A.PRIMARY_FAMILY}
        d = A.gatekeeping(prim, 0.05)["decisions"]
        fw += d["LID-4"]["holds"] or d["CG-1"]["holds"]
    assert fw / 2000 <= 0.065


def test_lid_verdict_joint_patterns() -> None:
    def verdict(primary=None, holds=(), coverage=None):
        gk = {"alpha": 0.05, "decisions": {h: {"holds": h in holds} for h in A.PRIMARY_FAMILY}}
        return A.lid_verdict(primary or {}, gk, coverage)

    def lid2(micro=None, semantic=None, **extra):
        fams = {"micro": {"p": 0.001, **(micro or {})}, "semantic": {"p": 0.001, **(semantic or {})}}
        return {"LID-2": {"families": fams, **extra}}

    ok = {"LID-1", "C1-NI", "LID-2", "LID-3a", "LID-4", "LID-5"}
    full = verdict(lid2(), holds=ok)
    assert full["verdict"].startswith("supported:") and full["condition_2"] == "holds" and full["condition_1"]
    assert verdict(holds=ok - {"C1-NI"})["verdict"].startswith("partially supported: Condition 2 and transfer hold, Condition 1")
    assert verdict(holds=ok - {"LID-4"})["verdict"].startswith("supported with partial mechanism")
    # one family alone is descriptive: never a confirmatory claim
    part = verdict(lid2(semantic={"p": 0.3}), holds=ok - {"LID-2"})
    assert part["condition_2"] == "partial (descriptive)" and part["verdict"].startswith("partially supported: only one of")
    assert part["condition_2_by_family"] == {"micro": "non-inferior (nominal, descriptive)", "semantic": "inconclusive"}
    sem_low = verdict(lid2(semantic={"materially_lower": True, "p": 0.99}), holds=ok - {"LID-2"})
    assert sem_low["verdict"].startswith("falsified: sub-calls") and "semantic" in sem_low["verdict"]
    assert verdict({"LID-3a": {"refuted": True}}, holds=ok - {"LID-3a"})["verdict"].startswith("falsified: held-out reward")
    strata = verdict(lid2(materially_lower_strata={"micro:composites": True, "micro:depth3": False}), holds=ok)
    assert strata["verdict"].startswith("falsified for composition") and strata["condition_2_strata_lower"] == ["micro:composites"]
    gate = verdict(holds=ok - {"LID-1"})
    assert gate["verdict"].startswith("not tested: LID-1") and not gate["condition_1"]
    # CG-M is in the secondary family: its decision comes from the secondary Holm, as secondary evidence
    gk = {"alpha": 0.05, "decisions": {h: {"holds": h in ok} for h in A.PRIMARY_FAMILY}}
    cgm = A.lid_verdict(lid2(), gk, secondary={"CG-M": {"materially_lower": True}}, holm_secondary={"CG-M": {"reject": False}})
    assert cgm["composition"]["CG-M (secondary)"] == "materially_lower" and any("CG-M materially lower (secondary)" in n for n in cgm["notes"])
    assert not cgm["composition_claims"]["mechanism_level_secondary"]
    good = A.lid_verdict(lid2(), gk, secondary={"CG-M": {}}, holm_secondary={"CG-M": {"reject": True}})
    assert good["composition"]["CG-M (secondary)"] == "holds" and good["composition_claims"]["mechanism_level_secondary"]
    assert any(n.startswith("CG-M holds (secondary evidence)") for n in good["notes"])
    assert not good["composition_claims"]["outcome_level"]  # CG-1 does not hold here
    falsified = A.lid_verdict(lid2(materially_lower_strata={"semantic:composites": True}), gk, secondary={"CG-M": {}},
                              holm_secondary={"CG-M": {"reject": True}})
    assert not falsified["composition_claims"]["mechanism_level_secondary"]
    both = A.lid_verdict(lid2(), {"alpha": 0.05, "decisions": {h: {"holds": h in ok | {"CG-1"}} for h in A.PRIMARY_FAMILY}})
    assert both["composition_claims"]["outcome_level"]
    cov = [{"arm": "h0p", "split": "PROSPECTIVE/pilot", "runs": 10, "covered_share": 0.3, "covered_by_hook_share": 0.2,
            "covered_by_executor_share": 0.1}]
    note = [n for n in verdict(holds=ok, coverage=cov)["notes"] if n.startswith("LID coverage")]
    assert note and "0.300" in note[0] and "for the reader" in note[0]
    assert verdict()["verdict"].startswith("not tested")


# --------------------------------------------------------------------------------------------------
# End to end: blinding, frozen inputs, analyze(), freeze, checkpoint, power, CLI
# --------------------------------------------------------------------------------------------------


def rec(tool: str, **inp) -> dict:
    return {"tool": tool, "status": "completed", "input": inp, "output": "", "metadata": {}}


STD = [rec("read", path="gson/src/main/java/A.java"), rec("grep", pattern="x", path="gson/src/main"),
       rec("shell", command="mvn -q -pl gson test -Dtest=ATest"), rec("patch", patchText="*** Update File: gson/src/main/java/A.java"),
       rec("shell", command="mvn -q -pl gson test")]
ODD = [rec("glob", pattern="**/*.md"), rec("read", path="AGENTS.md"), rec("shell", command="find . -name '*.log'"),
       rec("read", path="logs/app.log"), rec("shell", command="jfr print profile.jfr"), rec("read", path="logs/b.log")]


def e2e_runs(rng: random.Random, *, purpose_dev: str = "reference", purpose_pilot: str = "pilot", panel: str = "pilot",
             eval_id: str | None = None, dev_composites: bool = False) -> list[dict]:
    arms = ("stock", "h0", "h0p", "h0p-unbounded", "s1")
    out = []

    def traj(base: list) -> list:
        t = list(base)
        for _ in range(rng.randint(0, 3)):
            t.insert(rng.randrange(len(t)), rng.choice(base[:2]))
        return t

    def calls(arm: str) -> list:
        if arm not in ("h0p", "h0p-unbounded", "s1"):
            return []
        acc = 0.6 if arm == "h0p-unbounded" else 0.9
        return [program_call([rng.random() < acc for _ in range(4)], locality="unbounded" if arm == "h0p-unbounded" else "bounded")]

    kw = {"eval_id": eval_id} if eval_id else {}
    for arm in arms:
        prog = arm in ("h0p", "h0p-unbounded", "s1")
        for k in range(2):
            for i in range(8):
                out.append(row(f"gson-fault-d{i}", arm, k, split="DEV", kind="single", records=traj(STD), purpose=purpose_dev,
                               full=rng.random() < 0.85, program_calls=calls(arm), programs=prog, **kw))
            for fam in ("raf", "logprof"):
                for i in range(3):
                    out.append(row(f"gson-{fam}-d{i}", arm, k, split="DEV", kind="single", records=traj(ODD), purpose=purpose_dev,
                                   full=rng.random() < 0.6, programs=prog, **kw))
            for i in range(8):
                out.append(row(f"gson-fault-p{i}", arm, k, panel=panel, records=traj(STD), full=rng.random() < 0.8,
                               program_calls=calls(arm), purpose=purpose_pilot, programs=prog, **kw))
            for c in range(3):
                out.append(row(f"gson-cmp-p{c}", arm, k, panel=panel, kind="composite2", records=traj(STD) + traj(STD),
                               constituents=[f"gson-fault-p{2 * c}", f"gson-fault-p{2 * c + 1}"], purpose=purpose_pilot,
                               full=rng.random() < (0.5 if arm == "h0" else 0.7), program_calls=calls(arm), programs=prog, **kw))
            if dev_composites:
                out.append(row("gson-cmp-d01", arm, k, split="DEV", kind="composite2", records=traj(STD) + traj(STD),
                               constituents=["gson-fault-d0", "gson-fault-d1"], purpose=purpose_dev,
                               full=rng.random() < 0.6, programs=prog, **kw))
    return out


def _small_spec(tmp_path: Path, **over) -> Path:
    p = tmp_path / "spec.json"
    p.write_text(json.dumps(spec(bootstrap_iters=40, pvalue_iters=200, permutations=99, **over)))
    return p


def _thresholds(tmp_path: Path, rep: str = "prefix_abstract") -> Path:
    p = tmp_path / "thr.json"
    LE.write_thresholds(p, {"representations": {}, "primary_representation": rep,
                            "condition1_margin": {"margin": 0.04, "rule": LE.CONDITION1_MARGIN_RULE}},
                        sources=["synthetic"], provisional=True, prefix={"k": 4, "rule": LE.PREFIX_RULE})
    return p


def e2e_probe(rng: random.Random, *, purpose_dev: str = "reference", purpose_pilot: str = "pilot", panel: str = "pilot",
              eval_id: str = "probe-a1") -> tuple[list[dict], PA.Labels]:
    """Probe triage calls on the e2e tasks, both localities, 2 replicates: per sub-call a micro (category) and a
    semantic (fault-site) check; bounded 0.9 / 0.8 accurate, whole-file 0.6 / 0.5; decomposition labels for composites
    (and their constituents)."""
    rows, labels = [], PA.Labels()
    tasks = [(f"gson-fault-d{i}", "DEV", None, "single", (), purpose_dev) for i in range(8)]
    tasks += [(f"gson-fault-p{i}", "PROSPECTIVE", panel, "single", (), purpose_pilot) for i in range(8)]
    tasks += [(f"gson-cmp-p{c}", "PROSPECTIVE", panel, "composite2", (f"gson-fault-p{2 * c}", f"gson-fault-p{2 * c + 1}"), purpose_pilot)
              for c in range(3)]
    for task, split, pnl, kind, cons, purpose in tasks:
        k = 2 if kind != "single" else 1
        for loc, (am, asem) in (("bounded", (0.9, 0.8)), ("whole_file", (0.6, 0.5))):
            for rep_ in range(2):
                checks = []
                for i in range(4):
                    checks += [{"sub_call": i, "oracle_kind": "build_failure_category", "oracle_passed": rng.random() < am,
                                "linked": True, "semantic": False, "input_chars": 900 if loc == "bounded" else 30000},
                               {"sub_call": i, "oracle_kind": "triage_fault_site", "oracle_passed": None, "linked": True,
                                "semantic": True, "semantic_kind": "fault_site"}]
                r = PA.normalize_probe({"schema": PA.PROBE_SCHEMA, "eval_id": eval_id, "purpose": purpose, "task_id": task,
                                        "group_id": f"g-{task}", "unit_key": f"{task}|hidden_log|triage_build_log|i0|{loc}|r{rep_}",
                                        "split": split, "panel": pnl, "kind": kind, "constituents": list(cons),
                                        "program": "triage_build_log", "locality": loc, "input_source": "hidden_log",
                                        "input_index": 0, "replicate": rep_, "status": "completed", "checks": checks,
                                        "subcalls_dispatched": 4, "subcalls_answered": 4})
                for cid, c in zip(LE.check_ids(checks), checks):
                    if c["semantic"]:
                        labels.checks[("probe", r["key"], 0, cid)] = {"correct": rng.random() < asem, "rule_correct": rng.random() < 0.5}
                labels.decompositions[("probe", r["key"], 0)] = {
                    "n_constituents": k, "listed": [True] * k,
                    "records": [{"constituent": j, "lm_defect": j, "rule_defect": 0, "lm_hits": [j] if rng.random() < 0.8 else [],
                                 "rule_hits": [j] if rng.random() < 0.5 else []} for j in range(k)]}
                rows.append(r)
    return rows, labels


def test_blinding_selection_purposes_and_declared_confirmatory_inputs() -> None:
    runs = [row("gson-fault-d0", "h0", 0, split="DEV", kind="dev-single", purpose="reference"),
            row("gson-cmp-d0", "h0", 0, split="DEV", kind="composite2", constituents=["gson-fault-d0", "gson-fault-d1"]),
            row("gson-fault-p0", "h0", 0, panel="pilot", purpose="pilot"), row("gson-fault-c0", "h0", 0, panel="confirmatory"),
            row("gson-raf-h0", "h0", 0, split="HOLDOUT"), row("gson-fault-s0", "h0", 0, panel="pilot", purpose="screening"),
            row("gson-fault-d0", "h0", 9, split="DEV", kind="dev-single", purpose="confirmatory")]
    pilot, dropped = A.select_runs(runs, confirmatory=False)
    assert [r["task_id"] for r in pilot] == ["gson-fault-d0", "gson-fault-p0"]
    assert dropped == {"DEV/composite (final evaluation only)": 1, "PROSPECTIVE/confirmatory": 1, "HOLDOUT/None": 1,
                       "purpose:screening": 1, "purpose:confirmatory": 1}
    with pytest.raises(A.InputRefused, match="declares no"):
        A.select_runs(runs, confirmatory=True)
    s = spec(inputs={"confirmatory_eval_ids": ["eval-c"], "dev_reference_tasks": ["gson-fault-d0"], "arms": ["h0"]})
    conf_rows = [row("gson-fault-d0", "h0", 0, split="DEV", kind="dev-single", purpose="confirmatory", eval_id="eval-c"),
                 row("gson-fault-c0", "h0", 0, panel="confirmatory", purpose="confirmatory", eval_id="eval-c"),
                 row("gson-raf-h0", "h0", 0, split="HOLDOUT", purpose="confirmatory", eval_id="eval-c"),
                 row("gson-fault-p0", "h0", 0, panel="pilot", purpose="pilot", eval_id="eval-a5"),
                 row("gson-fault-d0", "h0", 1, split="DEV", kind="dev-single", purpose="reference", eval_id="eval-a4")]
    conf, dropped = A.select_runs(conf_rows, confirmatory=True, spec=s)
    assert {r["task_id"] for r in conf} == {"gson-fault-d0", "gson-fault-c0", "gson-raf-h0"} and len(conf) == 3
    assert dropped == {"purpose:pilot": 1, "purpose:reference": 1}  # Stage A DEV runs never enter confirmatory LID-1/LID-2
    for bad, match in ((dict(conf_rows[0], eval_id="eval-x"), "evaluation"), (dict(conf_rows[0], arm="h9"), "arm"),
                       (dict(conf_rows[0], task_id="gson-fault-d7"), "DEV task")):
        with pytest.raises(A.InputRefused, match=match):
            A.select_runs([bad], confirmatory=True, spec=s)
    arms = [row(f"gson-fault-p{i}", a, 0, status="infra_error" if a == "h0p" and i < 2 else "completed",
                full=None if a == "h0p" and i < 2 else True) for i in range(10) for a in ("h0", "h0p")]
    m = A._missing_by_arm(arms)
    assert m["held_out_by_arm"]["h0p"]["share"] == 0.2 and m["differential_flag"] is True


def test_analyze_end_to_end_pilot_mode_reports_everything_and_blinds_other_rows(tmp_path: Path) -> None:
    runs = e2e_runs(random.Random(10))
    runs += [row("gson-fault-c0", "h0p", 0, panel="confirmatory", records=STD, purpose="confirmatory"),
             row("gson-raf-h0", "h0p", 0, split="HOLDOUT", records=STD, purpose="confirmatory")]
    probe, labels = e2e_probe(random.Random(20))
    probe += [r for r in e2e_probe(random.Random(21), purpose_pilot="confirmatory", panel="confirmatory", eval_id="probe-c")[0]
              if r["split"] == "PROSPECTIVE"][:3]
    sp, thr = _small_spec(tmp_path), _thresholds(tmp_path)
    res = A.analyze([], [], tmp_path / "out", confirmatory=False, spec_path=sp, thresholds_path=thr, runs=runs, bayes=False,
                    probe_rows=probe, labels=labels)
    assert res["mode"].startswith("pilot") and res["data"]["dropped"] == {"purpose:confirmatory": 2}
    assert res["data"]["probe_dropped"] == {"purpose:confirmatory": 3} and res["data"]["probe_rows_used"] == len(probe) - 3
    assert res["lid_inputs"]["prefix_k"] == 4 and res["primary_representation"] == "prefix_abstract"
    assert set(res["gatekeeping"]["decisions"]) == set(A.PRIMARY_FAMILY)
    p = res["primary"]
    assert p["LID-1"]["available"] and p["LID-1"]["estimate"] > 0.8 and p["LID-1"]["representation"] == "prefix_abstract"
    assert p["LID-5"]["available"] and p["LID-5"]["estimate"] > 0.15  # whole-file inputs 0.3 less accurate
    assert p["LID-2"]["available"] and p["LID-2"]["p"] == max(p["LID-2"]["p_by_family"].values()) and "CG-M" not in p
    assert res["secondary"]["CG-M"]["available"] and "CG-M" in res["holm_secondary"]  # CG-M: the secondary family
    assert set(p["LID-2"]["families"]) == {"micro", "semantic"} and p["LID-2"]["families"]["micro"]["test"].startswith("one-sided")
    assert p["CG-1"]["available"] and p["C1-NI"]["available"] and p["LID-3a"]["available"]
    assert p["LID-4"]["available"] and p["LID-3b"]["available"] and p["LID-3b"]["b_source"].startswith("probe mode")
    assert res["secondary"]["C2-E"]["available"] and res["secondary"]["CG-M:rule"]["available"]
    assert res["descriptive"]["composition_shift"].get("descriptive") and res["descriptive"]["coverage"]
    assert res["lid_verdict"]["verdict"] and res["labels"]["check_labels"] == len(labels.checks)
    out = tmp_path / "out"
    assert json.loads((out / "results.json").read_text())["schema"] == A.RESULTS_SCHEMA
    report = (out / "report.md").read_text()
    assert "## Primary family (LID-1 gate, then Holm" in report and "LID verdict" in report and "(control)" in report
    for section in ("## Condition 2 in probe mode", "## CG-M", "## LID coverage in natural use", "## Natural use (C2-E"):
        assert section in report, section
    sub = [json.loads(x) for x in (out / "probe_subcalls.jsonl").read_text().splitlines()]
    assert sub and all(x["panel"] != "confirmatory" for x in sub)
    measured = [json.loads(x) for x in (out / "measures.jsonl").read_text().splitlines()]
    assert len(measured) == len(runs) - 2 and all(m["panel"] != "confirmatory" for m in measured)
    assert all(m["prefix_k"] == 4 for m in measured)


def _write_pool_manifest(path: Path, rows: list[dict]) -> dict:
    """A synthetic sealed pool manifest (ids, panels, kinds, constituents, groups; the sealer's `manifest_sha256`) of
    the PROSPECTIVE tasks of `rows`, and its declaration for `inputs.pool_manifests`."""
    tasks = {r["task_id"]: r for r in rows if r["split"] == "PROSPECTIVE"}
    doc = {"schema": "evoh.pool_manifest/v1", "split": "PROSPECTIVE",
           "rows": [{"task_id": t, "split": "PROSPECTIVE", "panel": r.get("panel"), "kind": r.get("kind"),
                     "constituents": list(r.get("constituents") or ()), "group_id": r.get("group_id") or f"g-{t}"}
                    for t, r in sorted(tasks.items())]}
    doc["manifest_sha256"] = A._manifest_sha256(doc)
    path.write_text(json.dumps(doc))
    return {"path": str(path), "manifest_sha256": doc["manifest_sha256"], "panels": sorted({r.get("panel") for r in tasks.values()})}


def test_confirmatory_needs_frozen_hash_declared_inputs_and_excludes_exposed_dev_composites(tmp_path: Path) -> None:
    runs = e2e_runs(random.Random(11), purpose_dev="confirmatory", purpose_pilot="confirmatory", panel="confirmatory",
                    eval_id="eval-conf", dev_composites=True)
    dev_tasks = sorted({r["task_id"] for r in runs if r["split"] == "DEV" and not LE.is_composite(r["kind"])})
    pools = [_write_pool_manifest(tmp_path / "pool-manifest.json", runs)]
    # the analysis's own routing: gson-composed-x9 is a protected DEV composite (review H2)
    routing = tmp_path / "routing.json"
    routing.write_text(json.dumps({"kind": "evoh.assignment_addendum/v1", "assignments": [
        {"group_id": "g-x9", "split": "DEV", "cg_role": "unseen_combination", "task_ids": ["gson-composed-x9"]}]}))
    import hashlib
    sp = _small_spec(tmp_path, inputs={"confirmatory_eval_ids": ["eval-conf"], "dev_reference_tasks": dev_tasks,
                                       "arms": list(A.DECLARED_ARMS), "pool_manifests": pools, "routing_manifests": [
                                           {"path": str(routing), "sha256": hashlib.sha256(routing.read_bytes()).hexdigest()}]})
    thr = _thresholds(tmp_path)
    freeze = tmp_path / "freeze.json"
    with pytest.raises(A.InputRefused, match="does not match the frozen"):
        A.analyze([], [], tmp_path / "o1", confirmatory=True, spec_path=sp, thresholds_path=thr, freeze_path=freeze, runs=runs, bayes=False)
    assert "allow_unfrozen" not in inspect.signature(A.analyze).parameters  # no override exists
    A.write_freeze(freeze, spec_path=sp, thresholds_path=thr)
    with pytest.raises(FileExistsError):
        A.write_freeze(freeze, spec_path=sp, thresholds_path=thr)
    earlier = [dict(r, purpose="reference", eval_id="eval-a4", key="a4" + r["key"]) for r in runs if r["task_id"] == "gson-cmp-d01"][:1]
    # an exposure row of the protected composite that claims pilot development (a spoofed routing) still counts
    log = tmp_path / "exposures.jsonl"
    log.write_text(json.dumps({"task_id": "gson-composed-x9", "split": "DEV", "kind": "composite2", "purpose": "pilot",
                               "pilot_development": True, "evaluation_only": False}) + "\n")
    ok = A.analyze([], [], tmp_path / "o2", confirmatory=True, spec_path=sp, thresholds_path=thr, freeze_path=freeze,
                   runs=runs + earlier, bayes=False, exposure_log=log)
    assert ok["frozen_match"] is True and ok["data"]["dropped"] == {"purpose:reference": 1}
    assert ok["data"]["excluded_composites"] == ["gson-cmp-d01", "gson-composed-x9"]
    assert "gson-cmp-d01" not in ok["primary"]["CG-1"].get("per_composite", {}) and ok["data"]["routing_manifests"][0]["tasks"] == 1
    clean = A.analyze([], [], tmp_path / "o3", confirmatory=True, spec_path=sp, thresholds_path=thr, freeze_path=freeze,
                      runs=runs, bayes=False, exposure_log=tmp_path / "none.jsonl")
    assert "gson-cmp-d01" in clean["primary"]["CG-1"]["per_composite"]
    with pytest.raises(A.InputRefused, match="thresholds"):
        A._resolve_lid_inputs(A.load_spec(sp), None, runs, confirmatory=True)
    # probe rows: declared probe ids only; labels only from a confirmatory labelling run of the frozen code
    probe, labels = e2e_probe(random.Random(12), purpose_dev="confirmatory", purpose_pilot="confirmatory", panel="confirmatory",
                              eval_id="probe-conf")
    with pytest.raises(A.InputRefused, match="declares no"):
        A.analyze([], [], tmp_path / "o4", confirmatory=True, spec_path=sp, thresholds_path=thr, freeze_path=freeze,
                  runs=runs, probe_rows=probe, labels=labels, bayes=False)
    (tmp_path / "x").mkdir()
    sp2 = _small_spec(tmp_path / "x", inputs={"confirmatory_eval_ids": ["eval-conf"], "confirmatory_probe_ids": ["probe-conf"],
                              "dev_reference_tasks": dev_tasks, "arms": list(A.DECLARED_ARMS),
                              "pool_manifests": [_write_pool_manifest(tmp_path / "x" / "pool-manifest.json", runs + probe)]})
    freeze2 = tmp_path / "x" / "freeze.json"
    A.write_freeze(freeze2, spec_path=sp2, thresholds_path=thr)
    frozen = A.analysis_code_sha256(spec_path=sp2, thresholds_path=thr)
    for meta in ([], [{"labeller_sha256": "0" * 64, "confirmatory": True}], [{"labeller_sha256": frozen, "confirmatory": False}]):
        with pytest.raises(A.InputRefused, match="labels"):
            A.analyze([], [], tmp_path / "o5", confirmatory=True, spec_path=sp2, thresholds_path=thr, freeze_path=freeze2,
                      runs=runs, probe_rows=probe, labels=PA.Labels(checks=labels.checks, meta=meta), bayes=False)
    good = A.analyze([], [], tmp_path / "o6", confirmatory=True, spec_path=sp2, thresholds_path=thr, freeze_path=freeze2, runs=runs,
                     probe_rows=probe, labels=PA.Labels(checks=labels.checks, decompositions=labels.decompositions,
                                                         meta=[{"labeller_sha256": frozen, "confirmatory": True}]), bayes=False)
    assert good["primary"]["LID-2"]["families"]["micro"]["available"] and good["data"]["probe_rows_used"] == len(probe)
    assert [m["declared"] and m["self_consistent"] for m in good["data"]["pool_manifests"]] == [True]
    assert good["data"]["pool_coverage"]["probe|confirmatory"] == sum(1 for r in probe if r["split"] == "PROSPECTIVE")
    with pytest.raises(A.InputRefused, match="probe evaluation"):
        A.select_probe_rows([dict(probe[0], eval_id="probe-x")], confirmatory=True, spec=A.load_spec(sp2))
    h1 = A.analysis_code_sha256(spec_path=sp, thresholds_path=thr)
    sp.write_text(json.dumps(spec(bootstrap_iters=41)))
    assert A.analysis_code_sha256(spec_path=sp, thresholds_path=thr) != h1
    names = [n for n, _ in A.analysis_code_manifest(spec_path=sp, thresholds_path=thr)]
    assert {"core/lid_eval.py", "core/lid_eval_analysis.py", "core/lid_eval_cli.py", "core/lesson_randomization.py",
            "core/lid_label.py", "core/lid_probe_analysis.py", "protocol/analysis_spec.json", "protocol/lid_thresholds.json",
            "core.gate.permutation_p_values", "core.lid_telemetry.simlib_tokenize", "core.programs.java_method_declarations",
            "core.programs._JAVA_MODIFIERS"} <= set(names)


def _write_probe_dir(d: Path, rows: list[dict], *, status: str = "complete") -> Path:
    d.mkdir(parents=True)
    keep = ("schema", "eval_id", "purpose", "unit_key", "task_id", "group_id", "split", "panel", "kind", "constituents", "program",
            "locality", "input_source", "input_index", "replicate", "status", "checks", "subcalls_dispatched", "subcalls_answered",
            "cost_usd")
    (d / "probe_runs.jsonl").write_text("".join(json.dumps({k: r.get(k) for k in keep}) + "\n" for r in rows))
    (d / "probe.json").write_text(json.dumps({"status": status, "state_versions": {"s": {"verified": True}}}))
    return d


def test_checkpoint_v2_reports_the_five_criteria_feasibility_only(tmp_path: Path) -> None:
    runs = e2e_runs(random.Random(16))
    ev = tmp_path / "a3"
    ev.mkdir()
    (ev / "runs.jsonl").write_text("".join(json.dumps({k: v for k, v in r.items() if k not in ("key", "completed", "outcome", "full", "family")},
                                                      default=str) + "\n" for r in runs))
    (ev / "eval.json").write_text(json.dumps({"status": "complete", "state_versions": {"s": {"verified": True}}}))
    probe, labels = e2e_probe(random.Random(17))
    pdir = _write_probe_dir(tmp_path / "a1", probe + [dict(probe[0], unit_key="extra", status="infra_error", checks=[])])
    lab = tmp_path / "labels.jsonl"
    lab.write_text("".join(json.dumps({"schema": PA.LABEL_SCHEMA, "label": "check", "source": src, "record": rec, "call_index": ci,
                                       "check": cid, **v}) + "\n" for (src, rec, ci, cid), v in labels.checks.items()))
    stream = tmp_path / "s1"
    (stream / "blocks" / "b0" / "staging").mkdir(parents=True)
    for i, c in enumerate((4.5, 5.5)):
        (stream / "blocks" / "b0" / "staging" / f"t{i}.json").write_text(json.dumps({"task_id": f"t{i}", "cost_usd": c}))
    res = A.checkpoint([ev], tmp_path / "cp", spec_path=_small_spec(tmp_path), stream_dirs=[stream], probe_dirs=[pdir],
                       label_files=[lab], sims=10, development_evidence=True)
    c = res["criteria"]
    assert c["1_runner"]["holds"] and c["1_runner"]["probe_records"] == 1 and c["2_lid1"]["holds"]
    assert c["4_stream_cost"]["holds"] and c["4_stream_cost"]["streams"][str(stream)]["mean_cost_usd"] == pytest.approx(5.0)
    assert c["5_infra"]["probe_units"] == len(probe) + 1 and c["5_infra"]["infra_errors"] == 1 and c["5_infra"]["holds"]
    obs = c["3_condition2"]["observed"]
    assert obs["micro"]["dev_tasks"] == 8 and obs["micro"]["subcalls_per_task_replicate"] == pytest.approx(4.0)  # per locality
    assert obs["micro"]["accuracy"] == pytest.approx(0.9, abs=0.08) and obs["semantic"]["accuracy"] == pytest.approx(0.8, abs=0.1)
    assert obs["micro"]["composite_multiplier"] == {"2": pytest.approx(1.0)}  # counts only, from the pilot composites
    assert 0 <= c["3_condition2"]["lid2_power"] <= 1 and c["3_condition2"]["coverage"]
    assert set(c["3_condition2"]["lid2_power_by_family"]) == {"micro", "semantic"} and c["3_condition2"]["alpha"] == "holm_worst"
    assert c["3_condition2"]["lid2_power"] <= min(c["3_condition2"]["lid2_power_by_family"].values())  # both must hold
    assert c["3_condition2"]["power_source"]["micro"].startswith("observed")
    text = (tmp_path / "cp" / "checkpoint.md").read_text()
    assert "Stage A' checkpoint: go criteria" in text and "LID coverage in natural use" in text
    crit = json.loads(json.dumps(res["criteria"]))
    for k in ("alpha_allocation", "spec_changes"):  # the design rule names every primary test's level, no estimate
        crit["3_condition2"]["selection"].pop(k)
    for forbidden in ("estimate", "RET-1", "CG-1", "LID-4", "contrast\":", "heldout_accuracy"):
        assert forbidden not in json.dumps(crit), forbidden
    assert (tmp_path / "cp" / "development_evidence" / "README.md").read_text().startswith("# DEVELOPMENT EVIDENCE")
    # the development evidence computes no probe-mode effect (variance components only at A')
    dev = json.loads((tmp_path / "cp" / "development_evidence" / "results.json").read_text())
    for hid in ("LID-2", "LID-5"):
        assert not dev["primary"][hid]["available"] and "variance components only" in dev["primary"][hid]["reason"]
    assert not dev["secondary"]["CG-M"]["available"] and "variance components only" in dev["secondary"]["CG-M"]["reason"]
    assert not dev["secondary"]["CG-M:rule"]["available"] and not dev["secondary"]["C2-PE"]["available"]
    assert dev["data"]["probe_rows_read"] == 0 and dev["omitted"] == sorted(A.PROBE_EFFECT_TESTS)
    # protected rows (a confirmatory-panel probe) and content in a probe row fail criterion 1
    blind = probe + [dict(probe[-1], panel="confirmatory", key="b")]
    res2 = A.checkpoint([], tmp_path / "cp2", spec_path=_small_spec(tmp_path), runs=runs, probe_rows=blind, labels=labels, sims=5)
    assert not res2["criteria"]["1_runner"]["holds"] and res2["criteria"]["1_runner"]["protected_rows"] == 1
    leak = [dict(probe[0], checks=[dict(probe[0]["checks"][1], model_answer="Foo.bar")])] + probe[1:]
    res3 = A.checkpoint([], tmp_path / "cp3", spec_path=_small_spec(tmp_path), runs=runs, probe_rows=leak, labels=labels, sims=5)
    assert res3["criteria"]["1_runner"]["probe_rows_with_content"] == 1 and not res3["criteria"]["1_runner"]["holds"]
    # without labels the semantic family falls back to the assumptions and says so
    res4 = A.checkpoint([], tmp_path / "cp4", spec_path=_small_spec(tmp_path), runs=runs, probe_rows=probe, sims=5)
    assert res4["criteria"]["3_condition2"]["power_source"]["semantic"].startswith("assumed")


def cp_probe(rng: random.Random, *, pilot_tasks: int = 10) -> tuple[list[dict], PA.Labels]:
    """A'1-like probe rows: DEV singles all 0.8 accurate (low task ICC); pilot singles 0.95 or 0.35 by task (high task
    ICC, the held-out stand-in); pilot composites with twice the sub-calls; 6 sub-calls per call, 2 replicates."""
    rows, labels = [], PA.Labels()
    tasks = [(f"gson-fault-d{i}", "DEV", None, "single", (), 0.8, 6) for i in range(10)]
    tasks += [(f"gson-fault-p{i}", "PROSPECTIVE", "pilot", "single", (), 0.95 if i % 2 else 0.35, 6) for i in range(pilot_tasks)]
    tasks += [(f"gson-cmp-p{c}", "PROSPECTIVE", "pilot", "composite2", (f"gson-fault-p{2 * c}", f"gson-fault-p{2 * c + 1}"), 0.65, 12)
              for c in range(2)]
    for task, split, panel, kind, cons, acc, n in tasks:
        for rep_ in (1, 2):
            checks = [c for i in range(n) for c in ({"sub_call": i, "oracle_kind": "build_failure_category", "linked": True,
                                                      "oracle_passed": rng.random() < acc, "semantic": False},
                                                     {"sub_call": i, "oracle_kind": "triage_fault_site", "linked": True,
                                                      "oracle_passed": None, "semantic": True, "semantic_kind": "fault_site"})]
            r = PA.normalize_probe({"schema": PA.PROBE_SCHEMA, "eval_id": "a1", "purpose": "reference" if split == "DEV" else "pilot",
                                    "task_id": task, "unit_key": f"{task}|hidden_log|triage_build_log|i0|bounded|r{rep_}",
                                    "split": split, "panel": panel, "kind": kind, "constituents": list(cons),
                                    "program": "triage_build_log", "locality": "bounded", "input_source": "hidden_log",
                                    "input_index": 0, "replicate": rep_, "status": "completed", "checks": checks,
                                    "subcalls_dispatched": n, "subcalls_answered": n})
            for cid, c in zip(LE.check_ids(checks), checks):
                if c["semantic"]:
                    labels.checks[("probe", r["key"], 0, cid)] = {"correct": rng.random() < acc}
            rows.append(r)
    return rows, labels


def test_checkpoint_criterion3_lid2_power_by_design_from_measured_variance(tmp_path: Path) -> None:
    runs = e2e_runs(random.Random(18))
    probe, labels = cp_probe(random.Random(19))
    res = A.checkpoint([], tmp_path / "cp", spec_path=_small_spec(tmp_path), runs=runs, probe_rows=probe, labels=labels, sims=10)
    c3 = res["criteria"]["3_condition2"]
    for fam in ("micro", "semantic"):
        o = c3["observed"][fam]
        h = o["heldout_standin"]
        assert o["dev_tasks"] == 10 and h["tasks"] == 10 and o["subcalls_per_task_replicate"] == pytest.approx(6.0)
        assert o["icc"] < 0.1 < h["icc"] and h["var_between"] > o["var_between"]  # the pilot panel's tasks differ more
        assert "accuracy" not in h and o["composite_multiplier"] == {"2": pytest.approx(2.0)}
        assert "pilot panel" in c3["power_source"][fam]
    designs = {r["design"]: r for r in c3["designs"]}
    assert list(designs) == ["S0", "S1", "S2-40"] and c3["design"].startswith("S0")  # no 80-single panel (amended rule)
    # S2-40: the probe-only panel's 40 singles, 38 of them in 19 pairs as sealed (each pair with its two singles one
    # cluster, the 2 unpaired singles their own): 21 + 21 = 42 held-out clusters
    assert [designs[d]["heldout_clusters"] for d in designs] == [21, 33, 42] and {r["dev_tasks"] for r in designs.values()} == {40}
    assert designs["S0"]["lid2_power_holm_worst"] == c3["lid2_power"]
    assert c3["holds"]  # both families measured: the design rule applies
    sel = c3["selection"]
    first = next((d for d in designs if designs[d]["lid2_power_holm_worst"] >= 0.8), None)
    assert sel["design"] == (first or "S2-40") and sel["row"] == designs[sel["design"]]
    for r in designs.values():  # the same simulated data sets at three levels: power rises with the level
        assert r["lid2_power_holm_worst"] <= r["lid2_power_weighted_holm"] <= r["lid2_power_nominal"]
        assert r["lid2_power_nominal"] <= min(r["micro_power_nominal"], r["semantic_power_nominal"])
    w = c3["weighted_holm"]
    assert w["lid2_share"] == 0.5 and w["lid2_worst_level"] == pytest.approx(0.025)
    assert w["others_share_each"] == pytest.approx(1 / 12) and w["others_worst_level"] == pytest.approx(0.05 / 12)  # 6 other primary tests
    for fam in ("micro", "semantic"):  # the power uses each family's task ICC at its upper 80% bound
        o = c3["observed"][fam]
        assert o["icc_upper"] >= o["icc"] and o["heldout_standin"]["icc_upper"] >= o["heldout_standin"]["icc"]
        assert c3["power_source"][fam].startswith("observed (DEV probe rows; task ICC at its upper bound)")
    crit = json.loads(json.dumps(res["criteria"]))
    for k in ("alpha_allocation", "spec_changes"):
        crit["3_condition2"]["selection"].pop(k)
    for forbidden in ("estimate", "heldout_accuracy", "contrast", "p_noninferiority"):
        assert forbidden not in json.dumps(crit), forbidden
    text = (tmp_path / "cp" / "checkpoint.md").read_text()
    assert "LID-2 power by design" in text and "| 42 | 40 |" in text and "LID-2 design rule" in text and "S2-80" not in text
    assert "7 primary Holm tests" in text and "LID-2 power, alpha/7" in text and "probe-only panel" in text
    assert f"selected: **{sel['design']}**" in text and "alpha allocation" in text and "spec changes before the freeze" in text
    assert "level 0.0250" in text and "pilot stand-in 10 tasks" in text
    # decision 4: the semantic family is the fault-site question; same change's prevalence is counts only, no rule
    scp = c3["same_change_prevalence"]
    assert scp["semantic_kinds"] == ["fault_site"] and scp["applied"] is False and "same_change_rule" not in c3
    assert "LID-2's semantic family: fault_site (decision 4); same change is descriptive" in text
    # fewer than 5 pilot tasks: the held-out ICC falls back to DEV's, and says so
    few, few_labels = cp_probe(random.Random(19), pilot_tasks=4)
    res2 = A.checkpoint([], tmp_path / "cp2", spec_path=_small_spec(tmp_path), runs=runs, probe_rows=few, labels=few_labels, sims=5)
    assert "as DEV" in res2["criteria"]["3_condition2"]["power_source"]["micro"]


def test_lid2_power_uses_the_held_out_sides_own_task_icc() -> None:
    def se(icc_h: float) -> float:
        a = A._merge(A.POWER_ASSUMPTIONS, {"probe": {"semantic": {"icc": 0.05, "icc_heldout": icc_h}}})
        return A._power_lid2_iut(A._power_ctx(a, sims=40, seed=3))["families"]["semantic"]["mean_se"]

    assert se(0.5) > se(0.05) * 1.3
    same = A._power_lid2_iut(A._power_ctx(A.POWER_ASSUMPTIONS, sims=20, seed=3))
    assert same["families"]["semantic"]["icc_heldout"] == same["families"]["semantic"]["icc"]
    assert same["families"]["semantic"]["true_difference"] == pytest.approx(0.0, abs=1e-6)
    shifted = A._merge(A.POWER_ASSUMPTIONS, {"probe": {"micro": {"icc_heldout": 0.4}}})
    assert A._power_lid2_iut(A._power_ctx(shifted, sims=4, seed=3))["families"]["micro"]["true_difference"] == pytest.approx(0.0, abs=1e-6)


def test_power_structure_and_calibration() -> None:
    assert A.panel_structure(45, pairs=14, triples=5) == {"confirmatory_singles": 45, "pairs": 14, "triples": 5,
                                                         "free_singles": 2, "tasks": 64, "clusters": 21}
    assert A._alphas(A.POWER_ASSUMPTIONS) == {"nominal": 0.05, "holm_worst": pytest.approx(0.05 / 7),
                                              "holm_after_3": pytest.approx(0.05 / 4), "holm_worst_secondary": pytest.approx(0.05 / 11)}
    res = A.power_simulation(sims=12, sensitivity=False, scenarios=False)
    s = res["fitted"]["singles"]
    assert s["mean"] == pytest.approx(0.842, abs=1e-3) and s["p_two_of_two"] == pytest.approx(0.792, abs=1e-3)
    r = res["results"]
    assert {"RET-1", "CG-1", "LID-2", "LID-5", "CG-M", "LID-3a", "C1-NI", "LID-3b"} <= set(r)
    # CG-1 runs on the evaluated composites; CG-M adds the probe-only panel's 19 sealed pairs (50 composite clusters)
    assert r["RET-1"]["clusters"] == 21 and r["CG-1"]["composites"] == 14 + 5 + 12 and r["CG-M"]["composite_clusters"] == 50
    assert r["CG-M"]["probe_replicates"] == 4 and r["LID-2"]["probe_replicates"] == 2
    assert r["LID-2"]["dev_tasks"] == 40 and r["LID-2"]["heldout_clusters"] == 21
    assert r["LID-2"]["families"]["micro"]["true_difference"] == pytest.approx(0.0, abs=1e-6)
    for k in ("nominal", "holm_worst"):  # intersection-union: never more powerful than either family
        assert r["LID-2"][f"iut_power_{k}"] <= min(r["LID-2"]["families"][f][f"noninferiority_power_{k}"] for f in ("micro", "semantic"))
    assert r["LID-5"]["grid"][-1]["mean_effect"] > r["LID-5"]["grid"][0]["mean_effect"] + 0.1
    low = A._fit_singles(A._merge(A.POWER_ASSUMPTIONS, A.POWER_SENSITIVITY["low_icc_replicate_agreement_18_of_21"]))
    m, s_ = A.logitnormal_moments(*low)
    assert 1 - 2 * (m - s_) == pytest.approx(18 / 21, abs=1e-3)
    # scenarios: HOLDOUT and probe-only panels join the held-out side (S3, a fresh DEV-side batch, is gone)
    assert len(list(itertools.product(*A.LID2_SEMANTIC_GRID.values()))) == 18 and set(A.LID2_SCENARIOS) == {
        "S0", "S1", "S2-40"}
    sc = A.lid2_scenarios(A._merge(A.POWER_ASSUMPTIONS, {}), sims=4, seed=1,
                          grid={"icc": (0.1, 0.3), "accuracy": (0.6, 0.75), "subcalls_per_task_replicate": (2.0, 10.0)})
    assert len(sc["rows"]) == len(A.LID2_SCENARIOS) * 8
    by = {(x["scenario"], x["semantic_icc"], x["semantic_accuracy"], x["semantic_subcalls"]): x for x in sc["rows"]}
    assert by[("S1", 0.1, 0.6, 2.0)]["heldout_clusters"] == 33 and by[("S2-40", 0.1, 0.6, 2.0)]["heldout_clusters"] == 42
    assert by[("S2-40", 0.1, 0.6, 2.0)]["dev_tasks"] == 40 and by[("S0", 0.3, 0.75, 10.0)]["dev_tasks"] == 40
    # a held-out GAIN is no Condition-2 failure: non-inferiority rejects, while a drop beyond the margin never does
    up = A._power_lid2_iut(A._power_ctx(A.POWER_ASSUMPTIONS, sims=20, seed=2), shift=1.0)
    down = A._power_lid2_iut(A._power_ctx(A.POWER_ASSUMPTIONS, sims=20, seed=2), shift=-1.5)
    assert up["families"]["micro"]["noninferiority_power_nominal"] == 1.0 and down["iut_power_nominal"] == 0.0
    cp = A.checkpoint_lid2_power({"micro": {"accuracy": 0.8, "icc": 0.0, "dev_tasks": 40, "subcalls_per_task_replicate": 12.0}},
                                 None, sims=8, seed=1)
    assert cp["source"]["micro"].startswith("observed") and cp["assumptions"]["micro"]["icc"] == 0.01
    assert cp["families"]["micro"]["accuracy"] == 0.8 and cp["source"]["semantic"].startswith("assumed")
    assert "iut_power_holm_worst" in cp


def test_cli_registers_lid_eval_commands(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from core.lid_eval_cli import add_lid_eval_commands

    parser = argparse.ArgumentParser(prog="evoh")
    add_lid_eval_commands(parser.add_subparsers(dest="cmd", required=True))
    sp, thr = _small_spec(tmp_path), _thresholds(tmp_path)
    args = parser.parse_args(["lid-eval", "hash", "--spec", str(sp), "--thresholds", str(thr)])
    assert args.func(args) == 0
    assert capsys.readouterr().out.strip() == A.analysis_code_sha256(spec_path=sp, thresholds_path=thr)
    args = parser.parse_args(["lid-eval", "spec", "--out", str(tmp_path / "s.json")])
    assert args.func(args) == 0 and json.loads((tmp_path / "s.json").read_text())["schema"] == A.SPEC_SCHEMA
    with pytest.raises(SystemExit):
        parser.parse_args(["lid-eval", "analyze", "--out", "x", "--confirmatory", "--allow-unfrozen"])
    assert parser.parse_args(["lid-eval", "checkpoint", "--eval", "a", "--out", "b"]).lid_eval_action == "checkpoint"
    ck = parser.parse_args(["lid-eval", "checkpoint", "--probe", "p", "--labels", "l.jsonl", "--epoch", "e2", "--out", "b"])
    assert ck.probe == ["p"] and ck.labels == ["l.jsonl"] and ck.epoch == "e2"
    lb = parser.parse_args(["lid-eval", "label", "--probe", "p", "--task-root", "t", "--out", "l.jsonl", "--confirmatory"])
    assert lb.lid_eval_action == "label" and lb.task_root == ["t"] and lb.confirmatory
    an = parser.parse_args(["lid-eval", "analyze", "--out", "o", "--probe", "p", "--labels", "l.jsonl"])
    assert an.probe == ["p"] and an.labels == ["l.jsonl"]


def test_confirmatory_analysis_reads_both_pool_manifests_the_probe_only_one_included(tmp_path: Path) -> None:
    """The sealed panels (coordinator, 2026-12-19): the spec declares the pool manifest (confirmatory and pilot panels)
    and the probe-only manifest (40 singles, 19 pairs); confirmatory mode reads both, verifies their hashes, and
    refuses a PROSPECTIVE row no declared manifest lists, so a probe-only row needs the probe-only manifest. After
    Stage B the repository holds the public re-seal (2026-12-22): the frozen declarations still name the sealed
    originals, the re-seal record maps them to the public manifests, and confirmatory mode refuses the public
    manifests under the frozen declarations but reads the same rows under declarations naming them."""
    decl = A.DEFAULT_SPEC["inputs"]["pool_manifests"]
    assert [Path(d["path"]).name for d in decl] == ["pool-manifest.json", "probe-pool-manifest.json"]
    assert decl[1]["manifest_sha256"].startswith("f78b27438ac077c6") and decl[1]["panels"] == ["probe_only"]
    assignment = Path(A.SPEC_PATH).resolve().parents[1] / "assignment"
    reseal = json.loads((assignment / "public-reseal-2026-12-22.json").read_text(encoding="utf-8"))["manifests"]
    public = {}
    for d in decl:
        name = Path(d["path"]).name
        public[name] = json.loads((assignment / name).read_text(encoding="utf-8"))["manifest_sha256"]
        assert reseal[name]["original_manifest_sha256"] == d["manifest_sha256"]
        assert reseal[name]["manifest_sha256"] == public[name] != d["manifest_sha256"]
    with pytest.raises(A.InputRefused, match="not the declared manifest"):
        A.load_pool_manifests([], A.load_spec(None), confirmatory=True)
    frozen = A.load_spec(None)
    resealed = {**frozen, "inputs": {**frozen["inputs"], "pool_manifests": [
        {**d, "manifest_sha256": public[Path(d["path"]).name]} for d in decl]}}
    rows, info = A.load_pool_manifests([], resealed, confirmatory=True)  # the public manifests (ids only)
    assert [(m["name"], m["rows"], m["self_consistent"]) for m in info] == [("pool-manifest.json", 85, True),
                                                                           ("probe-pool-manifest.json", 59, True)]
    po = Counter(r["kind"] for r in rows if r["panel"] == "probe_only")
    assert po == {"single": 40, "composite2": 19} and A.DEFAULT_SPEC["probe_only_panel"]["pairs"] == 19
    # synthetic: a confirmatory run, a probe-only probe row
    run = {"split": "PROSPECTIVE", "panel": "confirmatory", "task_id": "gson-fault-c0", "kind": "single"}
    single = {"split": "PROSPECTIVE", "panel": "probe_only", "task_id": "gson-fault-o0", "kind": "single"}
    pair = {"split": "PROSPECTIVE", "panel": "probe_only", "task_id": "gson-cmp-o0", "kind": "composite2",
            "constituents": ["gson-fault-o0", "gson-fault-o1"]}
    main = _write_pool_manifest(tmp_path / "pool-manifest.json", [run])
    probe_only = _write_pool_manifest(tmp_path / "probe-pool-manifest.json", [single, pair])
    both = {**spec(), "inputs": {**spec()["inputs"], "pool_manifests": [main, probe_only]}}
    pool_rows, info = A.load_pool_manifests([], both, confirmatory=True)
    assert len(pool_rows) == 3 and [m["panels"] for m in info] == [["confirmatory"], ["probe_only"]]
    assert A.check_pool_coverage([run], [single, pair], pool_rows) == {"evaluation|confirmatory": 1, "probe|probe_only": 2}
    only_main = {**both, "inputs": {**both["inputs"], "pool_manifests": [main]}}
    with pytest.raises(A.InputRefused, match="in no declared pool manifest"):
        A.check_pool_coverage([run], [pair], A.load_pool_manifests([], only_main, confirmatory=True)[0])
    with pytest.raises(A.InputRefused, match="pool manifest says"):
        A.check_pool_coverage([], [dict(single, panel="confirmatory")], pool_rows)
    with pytest.raises(A.InputRefused, match="not declared"):
        A.load_pool_manifests([tmp_path / "other.json"], both, confirmatory=True)
    with pytest.raises(A.InputRefused, match="not the declared manifest"):
        A.load_pool_manifests([], {**both, "inputs": {**both["inputs"], "pool_manifests": [dict(main, manifest_sha256="0" * 64)]}},
                              confirmatory=True)
    with pytest.raises(A.InputRefused, match="holds panels"):
        A.load_pool_manifests([], {**both, "inputs": {**both["inputs"], "pool_manifests": [dict(probe_only, panels=["pilot"])]}},
                              confirmatory=True)
    tampered = json.loads((tmp_path / "probe-pool-manifest.json").read_text())
    tampered["rows"].append({"task_id": "gson-fault-o9", "split": "PROSPECTIVE", "panel": "probe_only", "kind": "single"})
    (tmp_path / "probe-pool-manifest.json").write_text(json.dumps(tampered))
    with pytest.raises(A.InputRefused, match="does not match its manifest_sha256"):
        A.load_pool_manifests([], both, confirmatory=True)
    assert A.load_pool_manifests([tmp_path / "probe-pool-manifest.json"], both, confirmatory=False)[1][0]["self_consistent"] is False
    (tmp_path / "missing").mkdir()
    with pytest.raises(A.InputRefused, match="is missing"):
        A.load_pool_manifests([], {**both, "inputs": {**both["inputs"], "pool_manifests": [
            dict(main, path=str(tmp_path / "missing" / "pool-manifest.json"))]}}, confirmatory=True)
    # wired into the analysis: a confirmatory probe-only row without the probe-only manifest is refused
    prow = PA.normalize_probe({"schema": PA.PROBE_SCHEMA, "eval_id": "probe-conf", "purpose": "confirmatory", "unit_key": "u0",
                               "task_id": "gson-cmp-o0", "split": "PROSPECTIVE", "panel": "probe_only", "kind": "composite2",
                               "constituents": ["gson-fault-o0", "gson-fault-o1"], "program": "triage_build_log",
                               "locality": "bounded", "input_source": "hidden_log", "status": "completed", "checks": []})
    sp = _small_spec(tmp_path, inputs={"confirmatory_eval_ids": ["eval-conf"], "confirmatory_probe_ids": ["probe-conf"],
                                       "dev_reference_tasks": ["gson-fault-d0"], "pool_manifests": [main]})
    thr = _thresholds(tmp_path)
    A.write_freeze(tmp_path / "freeze.json", spec_path=sp, thresholds_path=thr)
    with pytest.raises(A.InputRefused, match="probe row of task 'gson-cmp-o0'.*in no declared pool manifest"):
        A.analyze([], [], tmp_path / "out", confirmatory=True, spec_path=sp, thresholds_path=thr,
                  freeze_path=tmp_path / "freeze.json", runs=[], probe_rows=[prow], labels=PA.Labels(), bayes=False)

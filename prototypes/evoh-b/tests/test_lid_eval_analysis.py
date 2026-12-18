"""P6 analysis package (`core/lid_eval_analysis.py`): statistics primitives, every pre-registered estimator on synthetic
data with KNOWN effects (recovered) and with no effect or an effect on the margin (nominal error kept, small fixed-seed
simulations), serial gatekeeping (FWER), the LID verdict, blinding and frozen inputs, the write-once freeze, the
feasibility-only checkpoint, the power simulation, and the CLI."""
from __future__ import annotations

import argparse
import inspect
import itertools
import json
from pathlib import Path
import random
import sys
import types
from typing import Mapping

import pytest

from core import gate
from core import lid_eval as LE
from core import lid_eval_analysis as A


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


def test_lid2_tost_declares_equivalence_and_keeps_error_at_the_margin() -> None:
    res = A.est_lid2(make_data(lid2_runs(random.Random(3), dev_acc=0.88, held_acc=0.88, n_dev=40, n_held=60),
                               s=spec(pvalue_iters=600)))
    assert res["available"] and res["p"] <= 0.05 and abs(res["estimate"]) < 0.05 and res["p_mc_se"] is not None
    assert res["ci90"][0] > -0.10 and res["ci90"][1] < 0.10 and not res["materially_lower"]
    assert res["program_rates"]["h0p"]["program_call_rate"] == 1.0 and res["program_rates"]["h0p"]["answer_rate"] == 1.0
    low = A.est_lid2(make_data(lid2_runs(random.Random(4), dev_acc=0.9, held_acc=0.6), s=spec(pvalue_iters=200)))
    assert low["materially_lower"] and low["p"] > 0.5
    pvals = [A.est_lid2(make_data(lid2_runs(random.Random(300 + i), dev_acc=0.75, held_acc=0.65),
                                  s=spec(pvalue_iters=200, bootstrap_iters=5)))["p"] for i in range(50)]
    assert rejection_rate(pvals) <= 0.12  # the true difference sits on the margin: nominal 0.05


def test_lid2_counts_unanswered_dispatched_subcalls_as_not_correct_and_flags_strata() -> None:
    res = A.est_lid2(make_data(lid2_runs(random.Random(5), dev_acc=0.9, held_acc=0.9, n_dev=30, n_held=30, held_unanswered=2),
                               s=spec(pvalue_iters=300)))
    # 3 answered + 2 unanswered per held-out run: primary accuracy about 0.9 * 3 / 5 = 0.54
    assert res["heldout_accuracy"] == pytest.approx(0.54, abs=0.05) and res["estimate"] < -0.3 and res["materially_lower"]
    assert abs(res["answered_only"]["estimate"]) < 0.05
    assert res["program_rates"]["h0p"]["answer_rate"] < 0.8
    comp = A.est_lid2(make_data(lid2_runs(random.Random(6), dev_acc=0.9, held_acc=0.9, n_dev=30, n_held=30, comp_acc=0.6),
                                s=spec(pvalue_iters=300)))
    # pooled held-out accuracy about (0.9 x 270 + 0.6 x 90) / 360 = 0.825: not materially lower; composites are
    assert comp["materially_lower_strata"]["composites"] and not comp["materially_lower"]
    assert comp["strata"]["composites"]["estimate"] < -0.2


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


def test_lid5_locality_contrast_and_kind_interaction() -> None:
    runs = []
    for i in range(20):
        comp = i % 2 == 0
        kind, cons = ("composite2", [f"gson-fault-x{i}", f"gson-fault-y{i}"]) if comp else ("single", [])
        for arm, acc in (("h0p", 0.9), ("h0p-unbounded", 0.6 if comp else 0.8)):
            for k in range(2):
                correct = [j < round(acc * 10) for j in range(10)]
                runs.append(row(f"gson-t{i}", arm, k, kind=kind, constituents=cons, program_calls=[program_call(correct)],
                                full=random.Random(i * 10 + k).random() < 0.7))
    l5 = A.est_lid5(make_data(runs))
    assert l5["available"] and l5["p"] < 0.001 and l5["estimate"] == pytest.approx(0.2, abs=0.01)  # (0.1 + 0.3) / 2
    inter = l5["kind_interaction"]["accuracy"]["composite_minus_single"]
    assert inter["diff"] == pytest.approx(0.2, abs=0.01) and inter["p_two_sided"] < 0.01
    assert l5["answered_only"]["available"]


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


def test_gatekeeping_opens_stages_in_sequence() -> None:
    gk = A.gatekeeping(_prim(), 0.05)
    assert all(d["holds"] for d in gk["decisions"].values()) and all(s["gate_passed"] for s in gk["stages"])
    closed = A.gatekeeping(_prim(LID_1={"extra_condition": False}), 0.05)  # AUC below 0.6
    assert closed["decisions"]["LID-1"]["reject"] and not closed["decisions"]["LID-1"]["holds"]
    assert not any(closed["decisions"][h]["tested"] for h in ("LID-2", "LID-4", "CG-1"))
    st2 = A.gatekeeping(_prim(C1_NI=0.4), 0.05)
    assert st2["decisions"]["LID-2"]["holds"] and not st2["decisions"]["C1-NI"]["holds"]
    assert not st2["decisions"]["CG-1"]["tested"]  # stage 3 needs every stage-2 hypothesis
    holm3 = A.gatekeeping(_prim(LID_4=0.01, LID_5=0.01, LID_3b=0.01, CG_1=0.01), 0.05)
    assert all(holm3["decisions"][h]["holds"] for h in ("LID-4", "LID-5", "LID-3b", "CG-1"))  # 0.01 <= 0.05 / 4
    flat = A.gatekeeping(_prim(LID_4=0.02, LID_5=0.02, LID_3b=0.02, CG_1=0.02), 0.05)
    assert not any(flat["decisions"][h]["holds"] for h in ("LID-4", "LID-5", "LID-3b", "CG-1"))  # 0.02 > 0.0125: Holm stops


def test_gatekeeping_controls_familywise_error() -> None:
    """Strong FWER: a true null placed in each stage in turn; false nulls get small p-values."""
    rng = random.Random(15)
    for true_null in ("LID-1", "C1-NI", "CG-1"):
        false_rejections = 0
        for _ in range(2000):
            prim = {h: {"available": True, "extra_condition": True,
                        "p": rng.random() if h == true_null else rng.random() * 0.002} for h in A.PRIMARY_FAMILY}
            gk = A.gatekeeping(prim, 0.05)
            false_rejections += gk["decisions"][true_null]["holds"]
        assert false_rejections / 2000 <= 0.05 + 0.015, true_null


def test_lid_verdict_joint_patterns() -> None:
    def verdict(primary=None, **holds):
        gk = {"decisions": {h: {"holds": holds.get(h.replace("-", "_"), False)} for h in A.PRIMARY_FAMILY}}
        return A.lid_verdict(primary or {}, gk)

    all_ok = dict(LID_1=True, C1_NI=True, LID_2=True, LID_3a=True, LID_4=True, LID_5=True)
    assert verdict(**all_ok)["verdict"].startswith("supported:")
    assert verdict(**{**all_ok, "C1_NI": False})["verdict"].startswith("partially supported: Condition 2 and transfer hold, Condition 1")
    assert verdict(**{**all_ok, "LID_4": False})["verdict"].startswith("supported with partial mechanism")
    assert verdict({"LID-2": {"materially_lower": True}}, LID_3a=True)["verdict"].startswith("falsified: sub-calls")
    assert verdict({"LID-3a": {"refuted": True}}, LID_2=True)["verdict"].startswith("falsified: held-out reward")
    strata = verdict({"LID-2": {"materially_lower_strata": {"composites": True, "depth3": False}}}, **all_ok)
    assert strata["verdict"].startswith("falsified for composition") and strata["condition_2_strata_lower"] == ["composites"]
    none = verdict()
    assert none["verdict"] == "inconclusive" and "LID-1 does not hold" in none["notes"][0]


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
    sp, thr = _small_spec(tmp_path), _thresholds(tmp_path)
    res = A.analyze([], [], tmp_path / "out", confirmatory=False, spec_path=sp, thresholds_path=thr, runs=runs, bayes=False)
    assert res["mode"].startswith("pilot") and res["data"]["dropped"] == {"purpose:confirmatory": 2}
    assert res["lid_inputs"]["prefix_k"] == 4 and res["primary_representation"] == "prefix_abstract"
    assert set(res["gatekeeping"]["decisions"]) == set(A.PRIMARY_FAMILY)
    p = res["primary"]
    assert p["LID-1"]["available"] and p["LID-1"]["estimate"] > 0.8 and p["LID-1"]["representation"] == "prefix_abstract"
    assert p["LID-5"]["available"] and p["LID-5"]["estimate"] > 0.15
    assert p["CG-1"]["available"] and p["LID-2"]["available"] and p["C1-NI"]["available"] and p["LID-3a"]["available"]
    assert p["LID-4"]["available"] and p["LID-3b"]["available"]
    assert res["descriptive"]["composition_shift"].get("descriptive")
    assert res["lid_verdict"]["verdict"]
    out = tmp_path / "out"
    assert json.loads((out / "results.json").read_text())["schema"] == A.RESULTS_SCHEMA
    report = (out / "report.md").read_text()
    assert "## Primary family (serial gatekeeping" in report and "LID verdict" in report and "(control)" in report
    measured = [json.loads(x) for x in (out / "measures.jsonl").read_text().splitlines()]
    assert len(measured) == len(runs) - 2 and all(m["panel"] != "confirmatory" for m in measured)
    assert all(m["prefix_k"] == 4 for m in measured)


def test_confirmatory_needs_frozen_hash_declared_inputs_and_excludes_exposed_dev_composites(tmp_path: Path) -> None:
    runs = e2e_runs(random.Random(11), purpose_dev="confirmatory", purpose_pilot="confirmatory", panel="confirmatory",
                    eval_id="eval-conf", dev_composites=True)
    dev_tasks = sorted({r["task_id"] for r in runs if r["split"] == "DEV" and not LE.is_composite(r["kind"])})
    sp = _small_spec(tmp_path, inputs={"confirmatory_eval_ids": ["eval-conf"], "dev_reference_tasks": dev_tasks,
                                       "arms": list(A.DECLARED_ARMS)})
    thr = _thresholds(tmp_path)
    freeze = tmp_path / "freeze.json"
    with pytest.raises(A.InputRefused, match="does not match the frozen"):
        A.analyze([], [], tmp_path / "o1", confirmatory=True, spec_path=sp, thresholds_path=thr, freeze_path=freeze, runs=runs, bayes=False)
    assert "allow_unfrozen" not in inspect.signature(A.analyze).parameters  # no override exists
    A.write_freeze(freeze, spec_path=sp, thresholds_path=thr)
    with pytest.raises(FileExistsError):
        A.write_freeze(freeze, spec_path=sp, thresholds_path=thr)
    earlier = [dict(r, purpose="reference", eval_id="eval-a4", key="a4" + r["key"]) for r in runs if r["task_id"] == "gson-cmp-d01"][:1]
    ok = A.analyze([], [], tmp_path / "o2", confirmatory=True, spec_path=sp, thresholds_path=thr, freeze_path=freeze,
                   runs=runs + earlier, bayes=False)
    assert ok["frozen_match"] is True and ok["data"]["dropped"] == {"purpose:reference": 1}
    assert ok["data"]["excluded_composites"] == ["gson-cmp-d01"] and "gson-cmp-d01" not in ok["primary"]["CG-1"].get("per_composite", {})
    clean = A.analyze([], [], tmp_path / "o3", confirmatory=True, spec_path=sp, thresholds_path=thr, freeze_path=freeze,
                      runs=runs, bayes=False)
    assert "gson-cmp-d01" in clean["primary"]["CG-1"]["per_composite"]
    with pytest.raises(A.InputRefused, match="thresholds"):
        A._resolve_lid_inputs(A.load_spec(sp), None, runs, confirmatory=True)
    h1 = A.analysis_code_sha256(spec_path=sp, thresholds_path=thr)
    sp.write_text(json.dumps(spec(bootstrap_iters=41)))
    assert A.analysis_code_sha256(spec_path=sp, thresholds_path=thr) != h1
    names = [n for n, _ in A.analysis_code_manifest(spec_path=sp, thresholds_path=thr)]
    assert {"core/lid_eval.py", "core/lid_eval_analysis.py", "core/lid_eval_cli.py", "core/lesson_randomization.py",
            "protocol/analysis_spec.json", "protocol/lid_thresholds.json", "core.gate.permutation_p_values",
            "core.lid_telemetry.simlib_tokenize"} <= set(names)


def test_checkpoint_reports_feasibility_only(tmp_path: Path) -> None:
    runs = e2e_runs(random.Random(16))
    ev = tmp_path / "a5"
    ev.mkdir()
    (ev / "runs.jsonl").write_text("".join(json.dumps({k: v for k, v in r.items() if k not in ("key", "completed", "outcome", "full", "family")},
                                                      default=str) + "\n" for r in runs))
    (ev / "eval.json").write_text(json.dumps({"status": "complete", "state_versions": {"s": {"verified": True}}}))
    stream = tmp_path / "s1"
    (stream / "blocks" / "b0" / "staging").mkdir(parents=True)
    for i, c in enumerate((4.5, 5.5)):
        (stream / "blocks" / "b0" / "staging" / f"t{i}.json").write_text(json.dumps({"task_id": f"t{i}", "cost_usd": c}))
    res = A.checkpoint([ev], tmp_path / "cp", spec_path=_small_spec(tmp_path), stream_dirs=[stream],
                       design={"pool_singles_grid": [40]}, sims=10, development_evidence=True)
    c = res["criteria"]
    assert c["1_runner"]["holds"] and c["4_stream_cost"]["holds"] and c["5_infra"]["holds"]
    assert c["4_stream_cost"]["streams"][str(stream)]["mean_cost_usd"] == pytest.approx(5.0)
    assert c["3_programs"]["applicable_runs"] > 0 and c["3_programs"]["program_call_share"] == 1.0
    assert c["3_programs"]["lid2_power_holm_stage2"] is not None and c["2_lid1"]["holds"]
    text = (tmp_path / "cp" / "checkpoint.md").read_text()
    assert "Go criteria" in text or "go criteria" in text
    for forbidden in ("estimate", "RET-1", "CG-1", "LID-4", "contrast\":"):
        assert forbidden not in json.dumps(res["criteria"]), forbidden
    assert (tmp_path / "cp" / "development_evidence" / "README.md").read_text().startswith("# DEVELOPMENT EVIDENCE")
    blind = runs + [row("gson-fault-c0", "h0p", 0, panel="confirmatory", purpose="confirmatory")]
    res2 = A.checkpoint([], tmp_path / "cp2", spec_path=_small_spec(tmp_path), runs=blind, sims=5)
    assert not res2["criteria"]["1_runner"]["holds"] and res2["criteria"]["1_runner"]["blinded_rows_present"] == 1


def test_power_structure_and_calibration() -> None:
    assert A.panel_structure(50, pilot_share=0.25, pairs=14, triples=4) == {
        "pool_singles": 50, "confirmatory_singles": 38, "pairs": 14, "triples": 3, "free_singles": 1, "tasks": 55, "clusters": 18}
    assert A.panel_structure(40, pilot_share=0.25, pairs=14, triples=4)["triples"] == 0
    assert A.panel_structure(60, pilot_share=0.25, pairs=14, triples=4)["free_singles"] == 5
    a = A._merge(A.POWER_ASSUMPTIONS, {"design": {"pool_singles_grid": [50]}})
    res = A.power_simulation(sims=12, sensitivity=False, assumptions=a)
    s = res["fitted"]["singles"]
    assert s["mean"] == pytest.approx(0.875, abs=1e-3) and s["p_two_of_two"] == pytest.approx(0.85, abs=1e-3)
    assert s["implied_replicate_agreement"] == pytest.approx(38 / 40, abs=1e-3)
    r50 = res["by_pool_size"]["50"]["results"]
    assert {"RET-1", "RET-1:HOLDOUT", "CG-1", "LID-2", "LID-3a", "C1-NI", "LID-3b"} <= set(r50)
    assert r50["RET-1"]["clusters"] == 18 and r50["CG-1"]["composites"] == 14 + 3 + 10
    grid = r50["RET-1"]["grid"]
    assert grid[-1]["mean_effect"] > grid[0]["mean_effect"] + 0.05
    low = A._fit_singles(A._merge(A.POWER_ASSUMPTIONS, A.POWER_SENSITIVITY["low_icc_replicate_agreement_18_of_21"]))
    m, s_ = A.logitnormal_moments(*low)
    assert 1 - 2 * (m - s_) == pytest.approx(18 / 21, abs=1e-3)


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

"""Q4 probe-mode estimators (`core/lid_probe_analysis.py`, `core/lid_eval_analysis.py`) on SYNTHETIC rows with KNOWN
effects and with no effect or an effect on the margin (nominal error kept, small fixed-seed simulations): the
per-dispatched-sub-call rule for probe calls, LID-2 per family (micro, semantic) with its strata, rule baseline and
realism check, LID-5 in probe mode with its depth and size interactions, the adjusted Rand index, CG-M and CG-M:rule,
LID coverage and C2-E."""
from __future__ import annotations

from collections import Counter
import json
import random

import pytest

from core import lid_eval as LE
from core import lid_eval_analysis as A
from core import lid_probe_analysis as PA


def spec(**over) -> dict:
    s = json.loads(json.dumps(A.DEFAULT_SPEC))
    s.update(bootstrap_iters=60, pvalue_iters=400, permutations=199)
    for k, v in over.items():
        s[k] = {**s[k], **v} if isinstance(v, dict) and isinstance(s.get(k), dict) else v
    return s


def prow(task: str, *, split: str = "DEV", panel: str | None = None, kind: str = "single", constituents=(),
         program: str = "triage_build_log", locality: str = "bounded", source: str = "hidden_log", idx: int = 0, rep: int = 0,
         checks=(), dispatched: int | None = None, answered: int | None = None, status: str = "completed",
         purpose: str | None = None, eval_id: str = "probe-a1", input_chars: int | None = None) -> dict:
    checks = [dict(c, input_chars=input_chars) if input_chars else dict(c) for c in checks]
    n = len({c.get("sub_call") for c in checks})
    return PA.normalize_probe({
        "schema": PA.PROBE_SCHEMA, "eval_id": eval_id, "purpose": purpose, "task_id": task, "group_id": f"g-{task}",
        "unit_key": f"{task}|{source}|{program}|i{idx}|{locality}|r{rep}", "split": split,
        "panel": panel if split == "PROSPECTIVE" else None, "kind": kind, "constituents": list(constituents),
        "program": program, "locality": locality, "input_source": source, "input_index": idx, "replicate": rep,
        "status": status, "checks": checks, "subcalls_dispatched": n if dispatched is None else dispatched,
        "subcalls_answered": n if answered is None else answered})


def micro(i: int, ok: bool | None) -> dict:
    return {"sub_call": i, "oracle_kind": "build_failure_category", "oracle_passed": ok, "linked": True, "semantic": False}


def sem(i: int, kind: str = "fault_site") -> dict:
    return {"sub_call": i, "oracle_kind": "triage_fault_site" if kind == "fault_site" else "locate_same_change",
            "oracle_passed": None, "linked": True, "semantic": True, "semantic_kind": kind}


def label(labels: PA.Labels, row: dict, correct: dict[int, tuple[bool, bool | None]]) -> None:
    """Semantic labels of a probe row: sub-call -> (LM correct, rule correct)."""
    for cid, c in zip(LE.check_ids(row["checks"]), row["checks"]):
        if LE.is_semantic_check(c) and c["sub_call"] in correct:
            lm, rule = correct[c["sub_call"]]
            labels.checks[("probe", row["key"], 0, cid)] = {"correct": lm, "rule_correct": rule}


def make_data(probe_rows: list[dict], labels: PA.Labels | None = None, runs: list[dict] = (), s: dict | None = None,
              panel: str = "pilot", measures: dict | None = None) -> A.Data:
    labels = labels or PA.Labels()
    info = A.task_info([*runs, *probe_rows])
    return A.Data(spec=s or spec(), rep="prefix_abstract", panel=panel, runs=list(runs), measures=measures or {},
                  calls=LE.subcall_rows(list(runs), labels=labels.checks), info=info, cluster=A.task_clusters(info),
                  probe_runs=list(probe_rows), probe=PA.probe_subcall_rows(probe_rows, labels),
                  decomp=PA.decomposition_rows(probe_rows, labels))


def rejection_rate(pvals: list[float], alpha: float = 0.05) -> float:
    return sum(1 for p in pvals if p is not None and p <= alpha) / len(pvals)


def clamp(x: float) -> float:
    return min(1.0, max(0.0, x))


def test_probe_subcalls_follow_the_dispatched_rule_and_split_families() -> None:
    checks = [micro(0, True), sem(0), micro(1, False), sem(1), micro(2, True)]
    r = prow("gson-fault-d0", checks=checks, dispatched=6, answered=4)
    labels = PA.Labels()
    label(labels, r, {0: (True, False), 1: (False, True)})
    rows = PA.probe_subcall_rows([r], labels)
    assert len(rows) == 6  # 3 with checks + 1 answered without a check + 2 dispatched, never answered
    fam = [x["family"] for x in rows]
    assert fam == ["mixed", "mixed", "micro", "unknown", "mixed", "mixed"]  # unanswered: the calls' majority family
    assert [x["correct_micro"] for x in rows] == [True, False, True, None, False, False]
    assert [x["correct_semantic"] for x in rows] == [True, False, None, None, False, False]
    assert [x["correct"] for x in rows] == [True, False, True, None, False, False]
    assert [x["rule_correct"] for x in rows[:3]] == [False, True, None]
    assert LE.accuracy(rows) == (2, 5)
    assert A.value_accuracy(rows, A._family_value("semantic")) == (1, 4)
    assert A.value_accuracy(rows, A._family_value("micro")) == (2, 5)
    # unlabelled semantic checks never count; a failed or skipped probe unit has no sub-call rows
    assert A.value_accuracy(PA.probe_subcall_rows([r]), A._family_value("semantic")) == (0, 2)
    assert PA.probe_subcall_rows([prow("gson-fault-d1", checks=checks, status="infra_error")]) == []
    assert PA.probe_subcall_rows([prow("gson-fault-d1", checks=checks, status="abstained")])  # abstained calls count
    assert r["key"] == PA.probe_key(r) and "gson-fault-d0|hidden_log|triage_build_log|i0|bounded|r0" in r["key"]


def lid2_rows(rng: random.Random, *, dev: tuple[float, float], held: tuple[float, float], n_dev: int = 30, n_held: int = 30,
              calls: int = 4, reps: int = 2, task_sd: float = 0.05, comp: tuple[float, float] | None = None,
              unanswered: int = 0, public_shift: float | None = None) -> tuple[list[dict], PA.Labels]:
    """Probe triage calls: each sub-call has a micro (category) and a semantic (fault-site) check; `dev`/`held` give
    the (micro, semantic) accuracy; composites pair consecutive held-out singles."""
    rows, labels = [], PA.Labels()

    def add(task: str, split: str, panel, kind: str, cons, acc: tuple[float, float], source: str = "hidden_log") -> None:
        a, s = clamp(acc[0] + rng.gauss(0, task_sd)), clamp(acc[1] + rng.gauss(0, task_sd))
        for rep in range(reps):
            checks = [c for i in range(calls) for c in (micro(i, rng.random() < a), sem(i))]
            r = prow(task, split=split, panel=panel, kind=kind, constituents=cons, rep=rep, checks=checks, source=source,
                     dispatched=calls + unanswered if split != "DEV" else calls, answered=calls)
            label(labels, r, {i: (rng.random() < s, rng.random() < 0.5) for i in range(calls)})
            rows.append(r)

    for i in range(n_dev):
        add(f"gson-fault-d{i}", "DEV", None, "single", (), dev)
    for i in range(n_held):
        add(f"gson-fault-p{i}", "PROSPECTIVE", "pilot", "single", (), held)
        if public_shift is not None and i < n_held // 2:
            add(f"gson-fault-p{i}", "PROSPECTIVE", "pilot", "single", (), (held[0], held[1] + public_shift), source="public_probe")
    if comp is not None:
        for i in range(n_held // 2):
            add(f"gson-cmp-p{i}", "PROSPECTIVE", "pilot", "composite2", [f"gson-fault-p{2 * i}", f"gson-fault-p{2 * i + 1}"], comp)
    return rows, labels


def test_lid2_per_family_noninferiority_intersection_union_known_effects_and_strata() -> None:
    rows, labels = lid2_rows(random.Random(3), dev=(0.85, 0.7), held=(0.85, 0.7), n_dev=40, n_held=45, public_shift=-0.2)
    d = make_data(rows, labels, s=spec(pvalue_iters=600))
    for fam in ("micro", "semantic"):
        res = A.est_lid2_probe(d, fam)
        assert res["available"] and res["id"] == f"LID-2:{fam}" and res["p"] <= 0.05 and abs(res["estimate"]) < 0.05, fam
        assert not res["materially_lower"] and res["p_mc_se"] is not None and res["dev_tasks"] == 40
    both = A.est_lid2(d)
    assert both["available"] and both["p"] == max(both["p_by_family"].values()) <= 0.05 and not both["materially_lower"]
    sem_res = A.est_lid2_probe(d, "semantic")
    assert sem_res["dev_accuracy"] == pytest.approx(0.7, abs=0.04) and sem_res["rule_baseline"]["heldout"] == pytest.approx(0.5, abs=0.05)
    assert sem_res["rule_baseline"]["heldout_lm_minus_rule"] == pytest.approx(0.2, abs=0.06)
    # realism: public-derived inputs 0.2 lower than the measurement-only ones on the same tasks (descriptive)
    assert sem_res["realism"]["available"] and sem_res["realism"]["estimate"] == pytest.approx(-0.2, abs=0.06)
    assert A.est_lid2_probe(d, "micro")["realism"]["estimate"] == pytest.approx(0.0, abs=0.06)
    # the semantic family alone falls: only it is materially lower, and LID-2 (both families) is not rejected
    rows, labels = lid2_rows(random.Random(4), dev=(0.85, 0.8), held=(0.85, 0.4))
    d = make_data(rows, labels, s=spec(pvalue_iters=300))
    assert A.est_lid2_probe(d, "semantic")["materially_lower"] and not A.est_lid2_probe(d, "micro")["materially_lower"]
    iut = A.est_lid2(d)
    assert iut["p"] > 0.5 and iut["materially_lower"] and iut["p_by_family"]["micro"] <= 0.05
    # a held-out GAIN is no Condition-2 failure (one-sided non-inferiority; the two-sided interval is descriptive)
    rows, labels = lid2_rows(random.Random(14), dev=(0.6, 0.5), held=(0.9, 0.85))
    gain = A.est_lid2(make_data(rows, labels, s=spec(pvalue_iters=300)))
    assert gain["p"] <= 0.01 and all(ci[0] > 0.1 for ci in gain["ci90_by_family"].values())
    # composites much worse: the stratum rule fires while the pooled test does not
    rows, labels = lid2_rows(random.Random(5), dev=(0.85, 0.8), held=(0.85, 0.8), comp=(0.85, 0.55))
    res = A.est_lid2_probe(make_data(rows, labels, s=spec(pvalue_iters=300)), "semantic")
    assert res["materially_lower_strata"]["composites"] and not res["materially_lower"]
    assert res["by_kind"]["heldout|composite2"]["accuracy"] == pytest.approx(0.55, abs=0.07)
    # unanswered dispatched sub-calls are not correct (4 answered + 2 unanswered per held-out call)
    rows, labels = lid2_rows(random.Random(6), dev=(0.9, 0.9), held=(0.9, 0.9), unanswered=2)
    res = A.est_lid2_probe(make_data(rows, labels, s=spec(pvalue_iters=300)), "micro")
    assert res["heldout_accuracy"] == pytest.approx(0.6, abs=0.05) and res["materially_lower"]
    assert abs(res["answered_only"]["estimate"]) < 0.05
    # nothing to compare: unavailable, never 0; LID-2 needs both families
    assert not A.est_lid2_probe(make_data(rows[:4], labels), "semantic")["available"]
    no_sem = A.est_lid2(make_data(rows, PA.Labels(), s=spec(pvalue_iters=100)))
    assert not no_sem["available"] and "semantic" in no_sem["reason"] and no_sem["families"]["micro"]["available"]


def test_lid2_semantic_noninferiority_keeps_nominal_error_with_the_difference_on_the_margin() -> None:
    pvals = []
    for i in range(40):
        rows, labels = lid2_rows(random.Random(400 + i), dev=(0.8, 0.75), held=(0.8, 0.65), n_dev=20, n_held=20, reps=1)
        pvals.append(A.est_lid2_probe(make_data(rows, labels, s=spec(pvalue_iters=200, bootstrap_iters=5)), "semantic")["p"])
    assert rejection_rate(pvals) <= 0.125  # nominal 0.05 at the margin


def lid5_rows(rng: random.Random, *, bounded: float, unbounded_single: float, unbounded_comp: float, n: int = 24,
              calls: int = 10, split: str = "PROSPECTIVE") -> list[dict]:
    rows = []
    for i in range(n):
        comp = i % 2 == 0
        kind, cons = ("composite2", [f"gson-fault-x{i}", f"gson-fault-y{i}"]) if comp else ("single", [])
        for loc, acc, chars in (("bounded", bounded, 2000), ("whole_file", unbounded_comp if comp else unbounded_single,
                                                             40000 if comp else 10000)):
            for idx in range(2):
                for rep in range(2):
                    rows.append(prow(f"gson-t{i}", split=split, panel="pilot", kind=kind, constituents=cons, locality=loc,
                                     idx=idx, rep=rep, input_chars=chars,
                                     checks=[micro(j, rng.random() < acc) for j in range(calls)]))
    return rows


def test_lid5_probe_locality_contrast_with_depth_and_size_interactions() -> None:
    rows = lid5_rows(random.Random(7), bounded=0.9, unbounded_single=0.8, unbounded_comp=0.6)
    l5 = A.est_lid5(make_data(rows))
    assert l5["available"] and l5["p"] < 0.001 and l5["estimate"] == pytest.approx(0.2, abs=0.05)  # (0.1 + 0.3) / 2
    inter = l5["kind_interaction"]["composite_minus_single"]
    assert inter["diff"] == pytest.approx(0.2, abs=0.08) and inter["p_two_sided"] < 0.01
    assert l5["size_interaction"]["r_log_size_damage"] > 0.5 and l5["size_interaction"]["p_r_greater_0"] < 0.01
    assert l5["by_family"]["micro"]["mean_damage"] == pytest.approx(0.2, abs=0.05) and l5["by_family"]["semantic"]["tasks"] == 0
    # the DEV contrast is supporting only
    dev = A.est_lid5(make_data(lid5_rows(random.Random(8), bounded=0.9, unbounded_single=0.9, unbounded_comp=0.9, split="DEV")))
    assert not dev["available"]
    pvals = [A.est_lid5(make_data(lid5_rows(random.Random(500 + i), bounded=0.8, unbounded_single=0.8, unbounded_comp=0.8,
                                            calls=3)))["p"] for i in range(40)]
    assert rejection_rate(pvals) <= 0.1


def test_adjusted_rand_index_known_values() -> None:
    ari = PA.adjusted_rand_index
    assert ari([0, 0, 1, 1], [1, 1, 0, 0]) == pytest.approx(1.0)
    assert ari([0, 0, 1, 1], [0, 0, 1, 2]) == pytest.approx(0.5714285714)  # sklearn's documented example
    assert ari([0, 0, 0, 0], [0, 1, 2, 3]) == pytest.approx(0.0)
    assert ari([0, 0, 1, 1], [0, 1, 0, 1]) == pytest.approx(-0.5)
    assert ari(["a", "a"], ["x", "x"]) == 1.0 and ari([0, 1], [0, 0]) == 0.0 and ari([0], [0]) is None
    with pytest.raises(ValueError):
        ari([0, 1], [0])


def decomp(k: int, found_lm: list[bool], found_rule: list[bool], *, lm_grouping_ok: bool = True,
           rule_grouping_ok: bool = False, records_per: int = 2) -> dict:
    """A decomposition label: `records_per` records per constituent; record j's LM site is constituent j's when
    found_lm[j]; the LM's defects follow the constituents (or merge everything), the rule's merge everything (or not)."""
    recs = []
    for j in range(k):
        for _ in range(records_per):
            recs.append({"constituent": j, "lm_defect": j if lm_grouping_ok else 0, "rule_defect": j if rule_grouping_ok else 0,
                         "lm_hits": [j] if found_lm[j] else [], "rule_hits": [j] if found_rule[j] else []})
    return {"records": recs, "listed": [True] * k, "n_constituents": k}


def cgm_rows(rng: random.Random, *, p_single: float, p_comp: float, n_comp: int = 30, reps: int = 2,
             rule_single: float = 0.5, rule_comp: float = 0.5, lm_grouping_ok: bool = True, split: str = "PROSPECTIVE",
             prefix: str = "p") -> tuple[list[dict], PA.Labels]:
    rows, labels = [], PA.Labels()
    panel = "pilot" if split == "PROSPECTIVE" else None

    def add(task: str, kind: str, cons, k: int, p: float, pr: float) -> None:
        for rep in range(reps):
            r = prow(task, split=split, panel=panel, kind=kind, constituents=cons, rep=rep)
            labels.decompositions[("probe", r["key"], 0)] = decomp(k, [rng.random() < p for _ in range(k)],
                                                                   [rng.random() < pr for _ in range(k)],
                                                                   lm_grouping_ok=lm_grouping_ok)
            rows.append(r)

    for c in range(n_comp):
        a, b = f"gson-fault-{prefix}a{c}", f"gson-fault-{prefix}b{c}"
        add(a, "single", (), 1, p_single, rule_single)
        add(b, "single", (), 1, p_single, rule_single)
        add(f"gson-cmp-{prefix}{c}", "composite2", [a, b], 2, p_comp, rule_comp)
    return rows, labels


def test_cgm_noninferiority_known_effects_null_calibration_and_rule_baseline() -> None:
    rows, labels = cgm_rows(random.Random(9), p_single=1.0, p_comp=1.0)
    res = A.est_cgm(make_data(rows, labels))
    # 30 composite clusters, every difference exactly 0: Gaffke's bound gives p = P(no drop | rate 0.10) = 0.9^30
    assert res["available"] and res["estimate"] == 0.0 and res["p"] == pytest.approx(0.9 ** 30, abs=0.01)
    assert not res["materially_lower"] and res["p_sign_flip"] < 0.001
    assert res["absolute"]["composite_recall_lm"] == 1.0 and res["absolute"]["composite_ari_lm"] == pytest.approx(1.0)
    assert res["absolute"]["composite_ari_rule"] == pytest.approx(0.0) and res["n_clusters"] == 30
    assert res["strata"]["panel"]["composites"] == 30 and res["strata"]["DEV"]["composites"] == 0
    assert res["strata"]["probe_only"]["composites"] == 0
    low = A.est_cgm(make_data(*cgm_rows(random.Random(10), p_single=0.9, p_comp=0.3)))
    assert low["materially_lower"] and low["estimate"] == pytest.approx(-0.6, abs=0.1) and low["p"] > 0.5
    pvals = [A.est_cgm(make_data(*cgm_rows(random.Random(600 + i), p_single=0.6, p_comp=0.5, n_comp=25)))["p"]
             for i in range(40)]
    assert rejection_rate(pvals) <= 0.125  # the true difference sits on the margin (-0.10)
    rule = A.est_cgm_rule(make_data(rows, labels))
    assert rule["available"] and rule["estimate"] == pytest.approx(1.0) and rule["p"] < 0.001
    same = A.est_cgm_rule(make_data(*cgm_rows(random.Random(11), p_single=0.5, p_comp=0.5, lm_grouping_ok=False)))
    assert same["estimate"] == pytest.approx(0.0) and same["p"] > 0.5
    # DEV composites join (pilot mode never has them: custody); a composite without labelled constituent singles drops
    dev_rows, dev_labels = cgm_rows(random.Random(12), p_single=1.0, p_comp=1.0, n_comp=3, split="DEV", prefix="d")
    both = A.est_cgm(make_data(rows + dev_rows, PA.Labels(decompositions={**labels.decompositions, **dev_labels.decompositions})))
    assert both["n_clusters"] == 33 and both["strata"]["DEV"]["composites"] == 3
    only_comp = [r for r in rows if r["kind"] != "single"]
    assert not A.est_cgm(make_data(only_comp, labels))["available"]


def test_coverage_splits_executor_and_hook_work_and_composite_constituents() -> None:
    def run(task: str, arm: str, calls: list[dict], kind: str = "single", cons=()) -> dict:
        return LE.normalize_run({"schema": LE.RUN_SCHEMA, "eval_id": "a3", "unit_key": f"{task}|{arm}", "task_id": task,
                                 "split": "DEV", "arm": arm, "kind": kind, "constituents": list(cons), "status": "completed",
                                 "full_pass": True, "program_calls": calls, "program_calls_hook": 1})

    def call(who: str, accepted: bool, n: int, sub: int = 0) -> dict:
        return {"program": "triage_build_log", "invoked_by": who, "accepted": accepted, "subcalls_dispatched": n,
                "subcalls_answered": n, "subcall_checks": [micro(sub + i, True) for i in range(n)]}

    runs = [run("gson-fault-d0", "h0p", [call("executor", True, 2)]),
            run("gson-fault-d1", "h0p", [call("hook:triage", True, 1), call("executor", False, 3)]),
            run("gson-fault-d2", "h0p", []),
            run("gson-fault-d3", "h0p", [call("hook:finish", False, 2)]),
            run("gson-cmp-d0", "h0p", [call("hook:triage", True, 2)], kind="composite2", cons=["gson-fault-d0", "gson-fault-d1"])]
    labels = PA.Labels()
    cmp_ = runs[-1]
    for cid, c in zip(LE.check_ids(cmp_["program_calls"][0]["subcall_checks"]), cmp_["program_calls"][0]["subcall_checks"]):
        labels.checks[("eval", cmp_["key"], 0, cid)] = {"constituent": 1}
    calls = LE.subcall_rows(runs, labels=labels.checks)
    tab = {r["kind"]: r for r in PA.coverage_table(runs, calls)}
    s = tab["single"]
    assert s["runs"] == 4 and s["runs_with_program_calls"] == 3 and s["covered_share"] == 0.5
    assert s["covered_by_executor_share"] == 0.25 and s["covered_by_hook_share"] == 0.25
    assert s["program_calls_executor_per_run"] == 0.5 and s["verified_subcalls_hook_per_run"] == 0.25
    c = tab["composite"]
    assert c["covered_by_hook_share"] == 1.0 and c["constituents"] == 2 and c["constituents_covered_share"] == 0.5
    cov = PA.run_coverage(runs[1], [x for x in calls if x["run_key"] == runs[1]["key"]])
    assert cov["program_calls_by"] == {"hook": 1, "executor": 1} and cov["row_level_calls"]["hook"] == 1
    # C2-E's per-invoker table counts calls, acceptance and accuracy (descriptive)
    d = make_data([], runs=runs)
    nat = {(r["arm"], r["invoked_by"]): r for r in A.natural_use_table(d)}
    assert nat[("h0p", "hook")]["program_calls"] == 3 and nat[("h0p", "hook")]["accepted_share"] == pytest.approx(2 / 3)
    assert nat[("h0p", "executor")]["subcalls_dispatched"] == 5 and nat[("h0p", "executor")]["accuracy"] == 1.0


def test_executor_and_hook_invoked_calls_are_counted_apart_and_combined() -> None:
    """Rows mixing invokers: `invoked_by` "executor" | "hook:<name>"; a call without it is the executor's (Stage A
    records, arms without hooks) unless P1 recorded both row-level counts as null (hooks on, invoker missing)."""
    def call(who: str | None, accepted: bool, oks: list[bool], sub: int = 0) -> dict:
        c = {"program": "triage_build_log", "accepted": accepted, "subcalls_dispatched": len(oks), "subcalls_answered": len(oks),
             "subcall_checks": [micro(sub + i, ok) for i, ok in enumerate(oks)]}
        return c if who is None else dict(c, invoked_by=who)

    def run(task: str, calls: list[dict], *, split: str = "PROSPECTIVE", kind: str = "single", cons=(), **row) -> dict:
        return LE.normalize_run({"schema": LE.RUN_SCHEMA, "eval_id": "a8", "unit_key": f"{task}|h0p", "task_id": task,
                                 "split": split, "panel": "pilot" if split == "PROSPECTIVE" else None, "arm": "h0p",
                                 "kind": kind, "constituents": list(cons), "status": "completed", "full_pass": True,
                                 "programs": True, "program_calls": calls, **row})

    assert LE.invoked_by({"invoked_by": "hook:triage_on_test_failure"}) == "hook"
    assert LE.invoked_by({"invoked_by": "executor"}) == "executor" and LE.invoked_by({}) == "executor"
    assert LE.invoked_by({}, {"program_calls_executor": None, "program_calls_hook": None}) == "unknown"
    assert LE.invoked_by({}, {"program_calls_executor": 1, "program_calls_hook": 0}) == "executor"
    runs = [run("gson-fault-p0", [call("executor", True, [True, True])]),                         # executor only
            run("gson-fault-p1", [call("hook:triage_on_test_failure", True, [False]),
                                  call("executor", True, [True, False, True], sub=1)]),          # both
            run("gson-fault-p2", [call("hook:triage_on_test_failure", True, [True, True])]),     # hook only
            run("gson-fault-p3", []),                                                             # none
            run("gson-fault-p4", [call(None, True, [True])]),                                     # Stage A shape
            run("gson-fault-p5", [call(None, True, [False])], program_calls_executor=None, program_calls_hook=None),
            run("gson-cmp-p0", [call("hook:triage_on_test_failure", True, [True]),
                                call("executor", True, [True], sub=1)], kind="composite2",
                cons=["gson-fault-p0", "gson-fault-p1"])]
    labels = PA.Labels()
    cmp_ = runs[-1]
    for ci, pc in enumerate(cmp_["program_calls"]):
        for cid, _c in zip(LE.check_ids(pc["subcall_checks"]), pc["subcall_checks"]):
            labels.checks[("eval", cmp_["key"], ci, cid)] = {"constituent": ci}
    d = make_data([], labels=labels, runs=runs)
    # sub-call rows carry the invoker
    who = Counter((x["task_id"], x["invoked_by"]) for x in d.calls)
    assert who[("gson-fault-p1", "hook")] == 1 and who[("gson-fault-p1", "executor")] == 3
    assert who[("gson-fault-p4", "executor")] == 1 and who[("gson-fault-p5", "unknown")] == 1
    # per-run oracle summary
    o = LE.oracle_summary(runs[1])
    assert o["program_calls"] == 2 and o["program_calls_by"] == {"executor": 1, "hook": 1, "unknown": 0}
    assert o["subcalls_by"] == {"executor": 3, "hook": 1, "unknown": 0}
    # call rates: the executor's (the Stage A meaning), the hooks', and any
    pr = A.program_rates(d, d.runs)["h0p"]
    assert pr["runs"] == 7 and pr["runs_with_program_calls"] == 6
    assert pr["runs_with_executor_calls"] == 4 and pr["runs_with_hook_calls"] == 3
    assert pr["program_call_rate"] == pytest.approx(4 / 7) and pr["hook_call_rate"] == pytest.approx(3 / 7)
    assert pr["any_call_rate"] == pytest.approx(6 / 7)
    assert pr["by_invoker"]["executor"]["subcalls"] == 7 and pr["by_invoker"]["hook"]["subcalls"] == 4
    assert pr["by_invoker"]["unknown"]["subcalls"] == 1 and pr["subcalls"] == 12
    # natural use (C2-E descriptive): per invoker and combined
    nat = {r["invoked_by"]: r for r in A.natural_use_table(d)}
    assert nat["all"]["program_calls"] == 8 and nat["all"]["subcalls_dispatched"] == 12
    assert nat["executor"]["program_calls"] == 4 and nat["hook"]["program_calls"] == 3 and nat["unknown"]["program_calls"] == 1
    assert nat["hook"]["accuracy"] == pytest.approx(3 / 4) and nat["executor"]["accuracy"] == pytest.approx(6 / 7)
    # coverage: executor-invoked, hook-invoked, and combined
    tab = {r["kind"]: r for r in PA.coverage_table(d.runs, d.calls)}
    s = tab["single"]
    assert s["runs"] == 6 and s["runs_with_program_calls"] == 5
    assert (s["runs_with_executor_calls"], s["runs_with_hook_calls"], s["runs_with_unknown_calls"]) == (3, 2, 1)
    assert s["covered_share"] == pytest.approx(5 / 6) and s["covered_by_executor_share"] == pytest.approx(3 / 6)
    assert s["covered_by_hook_share"] == pytest.approx(2 / 6)
    assert s["verified_subcalls_per_run"] == pytest.approx(10 / 6)
    assert s["verified_subcalls_executor_per_run"] == pytest.approx(6 / 6) and s["verified_subcalls_hook_per_run"] == pytest.approx(3 / 6)
    c = tab["composite"]
    assert c["constituents_covered_share"] == 1.0
    assert c["constituents_covered_by_hook_share"] == 0.5 and c["constituents_covered_by_executor_share"] == 0.5
    cov = PA.run_coverage(runs[5], [x for x in d.calls if x["run_key"] == runs[5]["key"]])
    assert cov["program_calls_by"] == {"unknown": 1} and cov["covered_by"]["unknown"] and not cov["covered_by"]["executor"]
    cells = A._coverage_cells(s)
    assert "| 5 / 3 / 2 |" in cells and "| 0.833 / 0.500 / 0.333 |" in cells and "| 1.67 / 1.00 / 0.50 |" in cells
    assert "| 1.000 / 0.500 / 0.500 |" in A._coverage_cells(c)


def test_lid3b_measures_sub_call_error_in_probe_mode_at_each_arms_locality() -> None:
    rng = random.Random(13)
    runs, ms, probe = [], {}, []
    for i in range(40):
        task = f"gson-fault-p{i}"
        b_loc = {"bounded": rng.choice([0.0, 0.1, 0.2]), "unbounded": rng.choice([0.2, 0.3, 0.4])}
        for loc, b in b_loc.items():  # exact error rates from 20 probe sub-calls per locality
            probe.append(prow(task, split="PROSPECTIVE", panel="pilot", locality=loc,
                              checks=[micro(j, j >= round(b * 20)) for j in range(20)]))
        for arm, loc in (("h0p", "bounded"), ("h0p-unbounded", "unbounded")):
            a = rng.uniform(0.0, 0.5)
            drop = 0.05 + 0.5 * a + 0.8 * b_loc[loc] + rng.gauss(0, 0.03)
            for k in range(2):
                r = LE.normalize_run({"schema": LE.RUN_SCHEMA, "eval_id": f"{task}|{arm}|{k}", "task_id": task,
                                      "split": "PROSPECTIVE", "panel": "pilot", "arm": arm, "replicate": k, "status": "completed",
                                      "graded_outcome": min(1.0, max(0.0, 0.95 - drop)), "full_pass": None})
                runs.append(r)
                m = {"neighbor_reward": 0.95, "sim_knn_success": 1 - a}
                ms[r["key"]] = {"key": r["key"], "measures": {"prefix_abstract": m, "abstract": m}, "oracle": {}}
    res = A.est_lid3b(make_data(probe, runs=runs, measures=ms, s=spec(pvalue_iters=600)))
    assert res["available"] and res["b_source"].startswith("probe mode") and res["p"] < 0.01
    assert res["estimate"]["beta_A"] == pytest.approx(0.5, abs=0.1) and res["estimate"]["beta_B"] == pytest.approx(0.8, abs=0.1)
    natural = A.est_lid3b(make_data([], runs=runs, measures=ms, s=spec(pvalue_iters=100)))
    assert not natural["available"]  # no probe rows and no natural-use sub-calls: unavailable, never 0


def test_lid2_uses_the_common_replicates_and_probe_only_panels_join_only_when_declared() -> None:
    rows = [prow("gson-fault-d0", rep=r, eval_id=e, checks=[micro(0, True)]) for e, reps in (("main", (1, 2)), ("cgm", (1, 2, 3, 4)))
            for r in reps]
    kept = PA.common_replicates(rows, 2, ["main", "cgm"])
    assert sorted((r["eval_id"], r["replicate"]) for r in kept) == [("main", 1), ("main", 2)]
    assert sorted((r["eval_id"], r["replicate"]) for r in PA.common_replicates(rows, 2)) == [("cgm", 1), ("cgm", 2)]
    probe_only = prow("gson-fault-n0", split="PROSPECTIVE", panel="probe-only", checks=[micro(0, True)])
    d = make_data([probe_only])
    assert not A.lid2_heldout(d, probe_only)
    d2 = make_data([probe_only], s=spec(lid2={"extra_heldout_panels": ["probe-only"]}))
    assert A.lid2_heldout(d2, probe_only)
    sel = spec(lid2={"extra_heldout_panels": ["probe-only"]},
               inputs={"confirmatory_probe_ids": ["probe-a1"], "dev_reference_tasks": ["gson-fault-d0"]})
    conf = PA.normalize_probe(dict(probe_only, purpose="confirmatory"))
    assert len(A.select_probe_rows([conf], confirmatory=True, spec=sel)[0]) == 1
    assert A.select_probe_rows([conf], confirmatory=True, spec={**sel, "lid2": {"extra_heldout_panels": []}})[1] == {
        "PROSPECTIVE/probe-only": 1}

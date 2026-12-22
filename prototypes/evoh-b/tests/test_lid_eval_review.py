"""Q4 review round (2026-12-18): the science- and code-review fixes of the analysis on SYNTHETIC rows with KNOWN effects,
no effect and effects on the margin. LID-2's semantic strata by truth class and balanced accuracy for same change (C1),
the level condition (M1), the determinable share and worst case (H1), program-level effectiveness C2-PE (H1), the
composite stratum against its own constituents (M2), CG-M's bounded-mean test under structural zeros (H3), LID-5 on
superset prompts (H4), C2-E by program x invoker (M4), weighted Holm and the checkpoint's LID-2 design rule, the
verdict scope from stream program edits (M5)."""
from __future__ import annotations

import json
from pathlib import Path
import random

import pytest

from core import lid_eval as LE
from core import lid_eval_analysis as A
from core import lid_probe_analysis as PA
from core import programs as P
from tests.test_lid_eval_probe import make_data, micro, prow, rejection_rate, spec

CLASS_FLAG = {"attainable": ("attainable", True), "unattainable": ("attainable", False), "yes": ("truth_yes", True),
              "no": ("truth_yes", False)}


def sem_task(rng: random.Random, rows: list, labels: PA.Labels, task: str, split: str, *, prevalence: float,
             acc: dict[str, float], kind: str = "fault_site", n: int = 6, reps: int = 2, rule: dict[str, float] | None = None,
             micro_acc: float | None = None, unlabelled: float = 0.0, **kw) -> None:
    """Probe calls of one task whose sub-calls carry one semantic check of `kind` (and a micro check when `micro_acc`):
    a sub-call's truth class is the positive one (attainable / yes) with probability `prevalence`; the LM is right with
    `acc[class]`, the rule with `rule[class]`; `unlabelled` of the semantic checks stay unlabelled."""
    pos, neg = ("attainable", "unattainable") if kind == "fault_site" else ("yes", "no")
    program = "triage_build_log" if kind == "fault_site" else "locate_entry_points"
    panel = "pilot" if split == "PROSPECTIVE" else None
    for rep in range(reps):
        checks = []
        for i in range(n):
            if micro_acc is not None:
                checks.append(micro(i, rng.random() < micro_acc))
            checks.append({"sub_call": i, "oracle_kind": "triage_fault_site" if kind == "fault_site" else "locate_same_change",
                           "oracle_passed": None, "linked": True, "semantic": True, "semantic_kind": kind})
        r = prow(task, split=split, panel=panel, program=program, rep=rep, checks=checks, **kw)
        for cid, c in zip(LE.check_ids(r["checks"]), r["checks"]):
            if not LE.is_semantic_check(c) or rng.random() < unlabelled:
                continue
            cls = pos if rng.random() < prevalence else neg
            key, flag = CLASS_FLAG[cls]
            labels.checks[("probe", r["key"], 0, cid)] = {
                "semantic_kind": kind, "correct": rng.random() < acc[cls], key: flag,
                "rule_correct": None if rule is None else rng.random() < rule[cls],
                "answer_none": (rng.random() < 0.3) if kind == "fault_site" else None, "n_options": 4}
        rows.append(r)


def sem_data(rng: random.Random, *, dev: dict, held: dict, n_dev: int = 30, n_held: int = 30, s: dict | None = None,
             **common) -> A.Data:
    rows, labels = [], PA.Labels()
    for i in range(n_dev):
        sem_task(rng, rows, labels, f"gson-fault-d{i}", "DEV", **{**common, **dev})
    for i in range(n_held):
        sem_task(rng, rows, labels, f"gson-fault-p{i}", "PROSPECTIVE", **{**common, **held})
    return make_data(rows, labels, s=s or spec(pvalue_iters=600))


def test_lid2_semantic_strata_by_truth_class_remove_a_shift_in_question_difficulty() -> None:
    """C1: DEV and held-out with the SAME per-class accuracy but different shares of attainable questions: the old
    program x kind strata show a 0.2 drop; standardized by truth class the difference is 0 (the unstandardized one is
    reported)."""
    acc = {"attainable": 0.8, "unattainable": 0.4}
    d = sem_data(random.Random(21), dev={"prevalence": 0.8, "acc": acc}, held={"prevalence": 0.3, "acc": acc}, n_dev=40, n_held=40)
    res = A.est_lid2_probe(d, "semantic")
    assert res["available"] and abs(res["estimate"]) < 0.07 and res["p"] <= 0.05 and not res["materially_lower"]
    assert res["unstandardized"]["estimate"] == pytest.approx(-0.2, abs=0.05)
    assert {k.split("|")[2] for k in res["by_stratum"]} == {"attainable", "unattainable"}
    prof = res["fault_site_profile"]  # the attainable ceiling and the always-NONE baseline by split (descriptive)
    assert prof["dev"]["attainable_ceiling"] == pytest.approx(0.8, abs=0.05)
    assert prof["heldout"]["always_none_accuracy"] == pytest.approx(0.7, abs=0.05)
    assert prof["heldout"]["lm_none_rate"] == pytest.approx(0.3, abs=0.06) and prof["heldout"]["listed_rate"] == 1.0
    # a real drop within the classes is still found
    low = sem_data(random.Random(22), dev={"prevalence": 0.8, "acc": acc},
                   held={"prevalence": 0.3, "acc": {"attainable": 0.5, "unattainable": 0.1}}, s=spec(pvalue_iters=300))
    assert A.est_lid2_probe(low, "semantic")["materially_lower"]


def test_same_change_is_scored_by_balanced_accuracy() -> None:
    """C1: a YES-prevalence shift with the same TPR and TNR leaves balanced accuracy unchanged (plain accuracy would
    show a spurious gain); a TPR drop that plain accuracy at the held-out prevalence hides is found. Since decision 4
    (2026-12-19) same change is descriptive: the balanced-accuracy machinery runs only under a spec that lists it
    (here explicitly) and in `same_change_descriptive`; the default semantic family is the fault-site question."""
    common = {"kind": "same_change", "n": 10}
    both = spec(lid2={"semantic_kinds": ["fault_site", "same_change"]})
    same = sem_data(random.Random(23), dev={"prevalence": 0.5, "acc": {"yes": 0.5, "no": 0.9}},
                    held={"prevalence": 0.1, "acc": {"yes": 0.5, "no": 0.9}}, n_dev=40, n_held=40, s={**both, "pvalue_iters": 600},
                    **common)
    r = A.est_lid2_probe(same, "semantic")
    assert abs(r["estimate"]) < 0.06 and r["p"] <= 0.05 and r["unstandardized"]["estimate"] == pytest.approx(0.16, abs=0.04)
    drop = sem_data(random.Random(24), dev={"prevalence": 0.5, "acc": {"yes": 0.5, "no": 0.9}},
                    held={"prevalence": 0.1, "acc": {"yes": 0.1, "no": 0.9}}, n_dev=40, n_held=40,
                    s={**both, "pvalue_iters": 300}, **common)
    r = A.est_lid2_probe(drop, "semantic")
    assert r["estimate"] == pytest.approx(-0.2, abs=0.07) and r["materially_lower"] and r["p"] > 0.5
    assert r["unstandardized"]["estimate"] > 0.05  # plain accuracy would call it a gain
    # the default spec (decision 4): same change is not in LID-2's semantic family, whatever its prevalence
    assert not A.est_lid2_probe(make_data(drop.probe_runs, None, s=spec(pvalue_iters=100)), "semantic")["available"]
    rare = sem_data(random.Random(25), dev={"prevalence": 0.05, "acc": {"yes": 0.5, "no": 0.9}},
                    held={"prevalence": 0.05, "acc": {"yes": 0.5, "no": 0.9}}, n_dev=10, n_held=2, **common)
    labels = PA.Labels(checks={k: v for k, v in _labels_of(rare).items()})
    prev = A.probe_design(rare.probe_runs, labels, A.load_spec(None))["same_change_prevalence"]
    assert prev["prevalence"] < 0.10 and prev["semantic_kinds"] == ["fault_site"] and prev["applied"] is False


def _labels_of(d: A.Data) -> dict:
    """Rebuild the label lookup of a Data's probe rows from its sub-call rows (tests only)."""
    out = {}
    for r in d.probe_runs:
        subs = [x for x in d.probe if x["run_key"] == r["key"] and x.get("sub_call") is not None]
        by_sc = {x["sub_call"]: x for x in subs}
        for cid, c in zip(LE.check_ids(r["checks"]), r["checks"]):
            x = by_sc.get(c.get("sub_call"))
            if x and LE.is_semantic_check(c) and x.get("truth_class") in ("yes", "no"):
                out[("probe", r["key"], 0, cid)] = {"semantic_kind": "same_change", "correct": x["correct_semantic"],
                                                    "truth_yes": x["truth_class"] == "yes"}
    return out


def test_condition_2_needs_the_held_out_lm_above_the_rule_and_always_none() -> None:
    """M1: LID-2 non-inferior, but the LM no better than the rule baseline: the level condition fails, LID-2 does not
    hold (claims-removing; Holm's step is unchanged) and the verdict says why."""
    fam = {"prevalence": 0.8, "acc": {"attainable": 0.75, "unattainable": 0.75}, "micro_acc": 0.9}
    tie = sem_data(random.Random(26), dev={**fam, "rule": {"attainable": 0.75, "unattainable": 0.75}},
                   held={**fam, "rule": {"attainable": 0.75, "unattainable": 0.75}})
    lid2 = A.est_lid2(tie)
    assert lid2["available"] and lid2["p"] <= 0.05 and lid2["families"]["micro"]["level"]["applicable"] is False
    lev = lid2["families"]["semantic"]["level"]
    assert not lev["baselines"]["rule"]["holds"] and lev["baselines"]["always_none"]["holds"] and not lid2["extra_condition"]
    gk = A.gatekeeping({"LID-1": {"available": True, "p": 0.001}, "LID-2": lid2}, 0.05, [("LID-1",), ("LID-2",)])
    assert gk["decisions"]["LID-2"]["reject"] and not gk["decisions"]["LID-2"]["holds"]
    v = A.lid_verdict({"LID-2": lid2}, gk)
    assert v["condition_2"].startswith("non-inferior, but the level condition fails")
    # the LM beats both baselines: the condition holds
    good = sem_data(random.Random(27), dev={**fam, "rule": {"attainable": 0.4, "unattainable": 0.4}},
                    held={**fam, "rule": {"attainable": 0.4, "unattainable": 0.4}})
    assert A.est_lid2(good)["extra_condition"]
    # mostly unattainable questions: always-NONE (0.9) beats an LM at 0.75
    nones = sem_data(random.Random(28), dev={**fam, "prevalence": 0.1, "rule": {"attainable": 0.4, "unattainable": 0.4}},
                     held={**fam, "prevalence": 0.1, "rule": {"attainable": 0.4, "unattainable": 0.4}})
    lev = A.est_lid2_probe(nones, "semantic")["level"]
    assert lev["baselines"]["rule"]["holds"] and not lev["baselines"]["always_none"]["holds"] and not lev["holds"]
    g = A.est_lid2_probe(good, "semantic")["margin_vs_dev_gain"]
    assert g["dev_lm_minus_rule_standardized"] == pytest.approx(0.35, abs=0.06) and g["margin_exceeds_gain"] is False


def test_determinable_share_flag_and_the_worst_case_sensitivity() -> None:
    """H1: 30% of the held-out semantic checks undeterminable (none on DEV): flagged; scoring them incorrect moves the
    difference to about -0.21 (0.7 x 0.7 - 0.7)."""
    fam = {"prevalence": 0.5, "acc": {"attainable": 0.7, "unattainable": 0.7}, "micro_acc": 0.9}
    d = sem_data(random.Random(29), dev=fam, held={**fam, "unlabelled": 0.3})
    r = A.est_lid2_probe(d, "semantic")
    det = r["determinable"]
    assert det["dev"]["share"] == 1.0 and det["heldout"]["share"] == pytest.approx(0.7, abs=0.05) and det["flag"]
    assert abs(r["estimate"]) < 0.06 and r["worst_case"]["estimate"] == pytest.approx(-0.21, abs=0.05)
    assert abs(r["worst_case"]["same_strata_without_it"]) < 0.06
    assert not A.est_lid2_probe(d, "micro")["determinable"]["flag"] and A.est_lid2(d)["determinable_flag"]


def test_the_composite_stratum_compares_each_composite_with_its_own_constituents() -> None:
    """M2: held-out composites as good as their own constituents are not 'materially lower', even when the held-out
    side as a whole is lower than DEV; composites much worse than their constituents are."""
    from tests.test_lid_eval_probe import lid2_rows

    rows, labels = lid2_rows(random.Random(30), dev=(0.85, 0.85), held=(0.85, 0.6), comp=(0.85, 0.6))
    r = A.est_lid2_probe(make_data(rows, labels, s=spec(pvalue_iters=300)), "semantic")
    assert r["materially_lower"] and not r["materially_lower_strata"]["composites"]
    assert abs(r["strata"]["composites"]["estimate"]) < 0.08 and r["strata"]["composites"]["composites"] == 15
    rows, labels = lid2_rows(random.Random(31), dev=(0.85, 0.85), held=(0.85, 0.85), comp=(0.85, 0.5))
    r = A.est_lid2_probe(make_data(rows, labels, s=spec(pvalue_iters=300)), "semantic")
    assert r["materially_lower_strata"]["composites"] and r["strata"]["composites"]["estimate"] == pytest.approx(-0.35, abs=0.08)
    assert not r["strata"]["depth3"]["available"]


def c2pe_rows(rng: random.Random, *, dev: float, held: float, n: int = 30) -> list[dict]:
    rows = []
    for split, eff, pre in (("DEV", dev, "d"), ("PROSPECTIVE", held, "p")):
        for i in range(n):
            for prog in ("triage_build_log", "decode_diagnostic"):
                for rep in range(2):
                    ok = rng.random() < eff
                    rows.append(prow(f"gson-fault-{pre}{i}", split=split, panel="pilot" if split != "DEV" else None,
                                     program=prog, rep=rep, checks=[micro(0, True)] if ok else [],
                                     dispatched=1 if ok else 0, answered=1 if ok else 0,
                                     status="completed" if ok or rng.random() < 0.5 else "abstained")
                                | {"program_outcome": "accepted" if ok else "abstained"})
    return rows


def test_c2pe_program_level_effectiveness_known_effects_and_the_margin() -> None:
    """H1: a held-out program that stops producing checkable sub-calls fails C2-PE although every sub-call it makes is
    right; nominal error with the difference on the margin."""
    good = A.est_c2pe(make_data(c2pe_rows(random.Random(32), dev=0.9, held=0.9), s=spec(pvalue_iters=600)))
    assert good["available"] and good["id"] == "C2-PE" and good["p"] <= 0.05 and abs(good["estimate"]) < 0.06
    assert good["program_outcomes"]["dev"]["accepted"] > 90
    bad = make_data(c2pe_rows(random.Random(33), dev=0.9, held=0.5), s=spec(pvalue_iters=300))
    res = A.est_c2pe(bad)
    assert res["materially_lower"] and res["p"] > 0.5
    assert A.est_lid2_probe(bad, "micro")["heldout_accuracy"] == 1.0  # what the sub-calls answer stays right
    pvals = [A.est_c2pe(make_data(c2pe_rows(random.Random(700 + i), dev=0.9, held=0.8), s=spec(pvalue_iters=200,
                                                                                               bootstrap_iters=5)))["p"]
             for i in range(40)]
    assert rejection_rate(pvals) <= 0.125
    assert "C2-PE" in A.SECONDARY_FAMILY and "C2-PE" in A.PROBE_EFFECT_TESTS


def two_point_cgm(rng: random.Random, *, drop_rate: float, n_comp: int = 31) -> tuple[list[dict], PA.Labels]:
    """Structural zeros with rare large drops: every constituent found as a single; a composite loses BOTH its
    constituents with probability `drop_rate` (difference -1), else finds both (difference 0)."""
    from tests.test_lid_eval_probe import decomp

    rows, labels = [], PA.Labels()
    for c in range(n_comp):
        a, b = f"gson-fault-a{c}", f"gson-fault-b{c}"
        lost = rng.random() < drop_rate
        for task, kind, cons, k, found in ((a, "single", (), 1, [True]), (b, "single", (), 1, [True]),
                                           (f"gson-cmp-{c}", "composite2", [a, b], 2, [not lost, not lost])):
            r = prow(task, split="PROSPECTIVE", panel="pilot", kind=kind, constituents=cons)
            labels.decompositions[("probe", r["key"], 0)] = decomp(k, found, found)
            rows.append(r)
    return rows, labels


def test_cgm_keeps_its_level_under_structural_zeros_with_rare_large_drops() -> None:
    """H3: the null with the mean ON the margin (-0.10) made of exact zeros and rare drops of -1: the exact sign-flip
    rejects far too often (any sample with at most one drop), Gaffke's bounded-mean test keeps the level."""
    gaffke, signflip = [], []
    for i in range(120):
        res = A.est_cgm(make_data(*two_point_cgm(random.Random(800 + i), drop_rate=0.1), s=spec(pvalue_iters=400)))
        gaffke.append(res["p"])
        signflip.append(res["p_sign_flip"])
    assert rejection_rate(gaffke) <= 0.08 and rejection_rate(signflip) >= 0.12
    # bounded-mean test: exact on the two-point worst case, and it finds a clear non-inferiority
    t = A.bounded_mean_test([0.0] * 31, -0.1, lower=-1.0, upper=1.0, iters=4000, seed=1)
    assert t["p"] == pytest.approx(0.9 ** 31, abs=0.01) and t["lcb95"] > -0.1
    assert A.bounded_mean_test([0.0] * 20, -0.1, lower=-1.0, upper=1.0, iters=2000, seed=1)["p"] > 0.05
    assert A.bounded_mean_test([0.2] * 31 + [-1.0], -0.1, lower=-1.0, upper=1.0, iters=2000, seed=1)["p"] < 0.05


def test_cgm_reports_reach_counts_attainable_only_and_whole_file() -> None:
    from tests.test_lid_eval_probe import cgm_rows

    rows, labels = cgm_rows(random.Random(34), p_single=1.0, p_comp=1.0, n_comp=10)
    for key, lab in labels.decompositions.items():
        for j, rec in enumerate(lab["records"]):
            rec["asked"] = rec["constituent"] == 0  # constituent 1 never asked
        lab.update(records_total=6, records_asked=2, omitted_failures=1)
    wf = [dict(r, locality="whole_file", unit_key=r["unit_key"].replace("bounded", "whole_file")) for r in rows]
    wf = [PA.normalize_probe(r) for r in wf]
    for r_b, r_w in zip(rows, wf):
        labels.decompositions[("probe", r_w["key"], 0)] = labels.decompositions[("probe", r_b["key"], 0)]
    res = A.est_cgm(make_data(rows + wf, labels))
    reach = res["reach"]
    assert reach["reach"] == pytest.approx(0.5) and reach["constituents_never_reached"] == 10
    assert reach["records_total_mean"] == 6.0 and reach["omitted_failures_mean"] == 1.0
    assert res["attainable_only"]["composites"] == 10 and res["whole_file"]["composites"] == 10
    assert res["whole_file"]["estimate"] == 0.0 and "Gaffke" in res["test"]


def lid5_superset_rows(rng: random.Random, n: int = 24) -> list[dict]:
    """Two input units per task: unit 0's whole-file prompts hold the bounded content (no damage), unit 1's do not
    (the log was cut: damage 0.6)."""
    rows = []
    for i in range(n):
        for idx, sup, unb in ((0, True, 0.8), (1, False, 0.2)):
            for loc, acc in (("bounded", 0.8), ("whole_file", unb)):
                for rep in range(2):
                    checks = [dict(micro(j, rng.random() < acc), **({"prompt_superset": sup, "prompt_log_windowed": not sup}
                                                                   if loc == "whole_file" else {})) for j in range(8)]
                    rows.append(prow(f"gson-fault-t{i}", split="PROSPECTIVE", panel="pilot", locality=loc, idx=idx, rep=rep,
                                     checks=checks, dispatched=10, answered=8) | {"subcalls_refused": 2 if loc == "whole_file" else 0})
    return [PA.normalize_probe(r) for r in rows]


def test_lid5_uses_units_whose_whole_file_prompts_are_supersets() -> None:
    """H4: only units whose whole-file prompt holds the bounded content enter LID-5 (no damage there); every unit,
    the answered-only damage and the answer / refusal rates by locality are reported."""
    d = make_data(lid5_superset_rows(random.Random(35)))
    r = A.est_lid5(d)
    assert r["superset_filter"].startswith("prompt_superset true") and r["units_by_superset"] == {"superset": 24, "not_superset": 24}
    assert abs(r["estimate"]) < 0.06 and r["every_unit"]["estimate"] == pytest.approx(0.24, abs=0.06)
    assert r["answered_only"]["estimate"] == pytest.approx(0.0, abs=0.06)
    rates = r["rates_by_locality"]
    assert rates["heldout|bounded"]["answer_rate"] == pytest.approx(0.8) and rates["heldout|unbounded"]["refusal_rate"] == pytest.approx(0.2)
    assert rates["heldout|unbounded"]["log_windowed_share"] == pytest.approx(0.5) and rates["heldout|bounded"]["log_windowed_share"] is None
    # without the flag (rows before Q1's field) every unit enters, and the result says so
    plain = [PA.normalize_probe({k: v for k, v in r.items() if k != "key"} | {"checks": [{k: v for k, v in c.items() if not k.startswith("prompt_")}
                                                                                       for c in r["checks"]]})
             for r in lid5_superset_rows(random.Random(35))]
    r2 = A.est_lid5(make_data(plain))
    assert r2["superset_filter"].startswith("none") and r2["estimate"] == pytest.approx(0.24, abs=0.06)


def test_c2e_is_standardized_by_program_and_invoker() -> None:
    """M4: hooks call programs on other inputs than the executor; a shift in the invoker mix between DEV and held-out
    is no Condition-2 drop."""
    rng = random.Random(36)
    runs = []
    for split, share_hook, pre in (("DEV", 0.1, "d"), ("PROSPECTIVE", 0.5, "p")):
        for i in range(40):
            for k in range(3):
                hook = rng.random() < share_hook
                acc = 0.6 if hook else 0.9
                checks = [{"sub_call": j, "oracle_kind": "build_failure_category", "oracle_passed": rng.random() < acc,
                           "linked": True} for j in range(4)]
                runs.append(LE.normalize_run({"schema": LE.RUN_SCHEMA, "eval_id": "a8", "unit_key": f"{pre}{i}|h0p|{k}",
                                              "task_id": f"gson-fault-{pre}{i}", "split": split,
                                              "panel": "pilot" if split != "DEV" else None, "arm": "h0p", "replicate": k,
                                              "status": "completed", "full_pass": True,
                                              "program_calls": [{"program": "triage_build_log", "accepted": True,
                                                                 "invoked_by": "hook:triage_on_test_failure" if hook else "executor",
                                                                 "subcalls_dispatched": 4, "subcalls_answered": 4,
                                                                 "subcall_checks": checks}]}))
    res = A.est_c2e(make_data([], runs=runs, s=spec(pvalue_iters=600)))
    assert res["available"] and abs(res["estimate"]) < 0.05 and res["p"] <= 0.05
    assert "invoker" in res["estimand"]


def test_weighted_holm_and_the_lid2_design_rule() -> None:
    ps = {h: 0.5 for h in A.PRIMARY_HOLM} | {"LID-2": 0.02}
    assert not A.holm(ps)["LID-2"]["reject"]  # 0.02 > 0.05 / 7
    w = {"LID-2": 6.0, **{h: 1.0 for h in A.PRIMARY_HOLM if h != "LID-2"}}  # LID-2 1/2 of alpha, each other test 1/12
    hw = A.holm_weighted(ps, w)
    assert hw["LID-2"]["reject"] and hw["LID-2"]["p_holm"] == pytest.approx(0.04) and not hw["CG-1"]["reject"]
    assert {k: v["reject"] for k, v in A.holm_weighted(ps, {h: 1.0 for h in ps}).items()} == {k: v["reject"] for k, v in A.holm(ps).items()}
    gk = A.gatekeeping({"LID-1": {"available": True, "p": 0.01}, "LID-2": {"available": True, "p": 0.02}}, 0.05, weights=w)
    assert gk["decisions"]["LID-2"]["holds"] and "weighted Holm" in gk["procedure"]

    al = {"nominal": 0.05, "holm_worst": 0.05 / 7, "weighted_holm": 0.025}
    weighted = {"lid2_share": 0.5, "lid2_worst_level": 0.025, "others_worst_level": 0.05 * 0.5 / 6}

    def rows(*powers: tuple[float, float]) -> list[dict]:
        return [{"design": d, "lid2_power_holm_worst": eq, "lid2_power_weighted_holm": wt, "heldout_clusters": 0, "dev_tasks": 40}
                for d, (eq, wt) in zip(A.CHECKPOINT_LID2_DESIGNS, powers)]

    assert A.CHECKPOINT_LID2_DESIGNS == ("S0", "S1", "S2-40") and "S2-80" not in A.LID2_SCENARIOS  # amended rule
    s1 = A.lid2_design_rule(rows((0.5, 0.7), (0.82, 0.9), (0.9, 0.95)), weighted, al)
    assert s1["design"] == "S1" and s1["holm"] == "equal weights" and s1["spec_changes"] == {"lid2": {"include_holdout": True}}
    assert set(s1["alpha_allocation"].values()) == {0.05 / 7} and s1["reaches_target"] and set(s1["alpha_allocation"]) == set(A.PRIMARY_HOLM)
    s2 = A.lid2_design_rule(rows((0.5, 0.7), (0.6, 0.8), (0.81, 0.9)), weighted, al)
    assert s2["design"] == "S2-40" and s2["holm"] == "equal weights"
    assert s2["spec_changes"] == {"lid2": {"extra_heldout_panels": ["probe_only"]}}  # the panel itself is always built
    s2w = A.lid2_design_rule(rows((0.3, 0.5), (0.4, 0.6), (0.6, 0.85)), weighted, al)
    assert s2w["design"] == "S2-40" and s2w["holm"].startswith("weighted") and s2w["reaches_target"]
    assert s2w["alpha_allocation"]["LID-2"] == 0.025 and s2w["alpha_allocation"]["CG-1"] == pytest.approx(0.05 / 12)
    assert s2w["spec_changes"]["lid2"] == {"extra_heldout_panels": ["probe_only"]} and "CG-M" not in s2w["alpha_allocation"]
    hw = s2w["spec_changes"]["holm_weights"]
    assert hw == {"LID-2": 6.0, **{h: 1.0 for h in A.PRIMARY_HOLM if h != "LID-2"}}
    assert hw["LID-2"] / sum(hw.values()) == pytest.approx(0.5) and hw["CG-1"] / sum(hw.values()) == pytest.approx(1 / 12)
    low = A.lid2_design_rule(rows((0.1, 0.2), (0.1, 0.2), (0.2, 0.5)), weighted, al)
    assert low["design"] == "S2-40" and low["expected_inconclusive"] and "inconclusive" in low["rule"]
    # the spec changes are what the analysis then reads
    sp = A._merge(A.DEFAULT_SPEC, s2w["spec_changes"])
    assert A.lid2_heldout(A.Data(spec=sp, rep="", panel="confirmatory", runs=[], measures={}, calls=[]),
                          {"split": "PROSPECTIVE", "panel": "probe_only"})


def test_stream_program_edits_set_the_verdict_scope(tmp_path: Path) -> None:
    seed = {k: v for k, v in P.seed_program_tree().items() if k.startswith("programs/")}
    key = next(iter(seed))

    def stream(name: str, tree: dict) -> Path:
        d = tmp_path / name / "state"
        (d / "v0001" / "archive").mkdir(parents=True)
        (d / "CURRENT").write_text("v0001\n")
        (d / "v0001" / "archive" / "archive.json").write_text(json.dumps({"entries": {"t1": {"tree": tree}}}))
        return tmp_path / name

    same = stream("s1", {"systemprompt.md": "x", key: seed[key]})
    edited = stream("s2", {key: seed[key] + "\n# edited\n"})
    assert A.stream_program_edits([same])["scope"] == "seed programs plus hooks"
    both = A.stream_program_edits([same, edited])
    assert both["scope"] is None and both["any_program_edit"] and both["streams"][str(edited)]["trees_with_program_edits"] == 1
    assert A.stream_program_edits([tmp_path / "missing"])["scope"] is None
    v = A.lid_verdict({}, {"decisions": {}}, scope="seed programs plus hooks")
    assert v["scope"] == "seed programs plus hooks" and any("Scope of the verdict" in n for n in v["notes"])


def test_infrastructure_failures_by_task_kind_and_the_hooks_contrast() -> None:
    runs = [{"status": "completed", "kind": "single"}, {"status": "infra_error", "kind": "single"},
            {"status": "completed", "kind": "composite2", "constituents": ["a", "b"]}]
    probe = [{"status": "infra_error", "kind": "composite3", "constituents": ["a", "b", "c"], "locality": "whole_file"},
             {"status": "completed", "kind": "composite3", "constituents": ["a", "b", "c"], "locality": "bounded"},
             {"status": "skipped", "kind": "single", "locality": "bounded"}]
    by = A.infra_by_kind(runs, probe)
    assert by["evaluation"]["single"] == {"dispatched": 2, "infra_errors": 1, "share": 0.5}
    assert by["probe"]["composite3"]["share"] == 0.5 and by["probe"]["composite3|whole_file"]["share"] == 1.0
    assert "single" not in by["probe"]
    rng = random.Random(37)
    runs = [LE.normalize_run({"schema": LE.RUN_SCHEMA, "eval_id": "e", "unit_key": f"t{i}|{arm}|{k}", "task_id": f"gson-fault-p{i}",
                              "split": "PROSPECTIVE", "panel": "pilot", "arm": arm, "replicate": k, "status": "completed",
                              "full_pass": rng.random() < (0.9 if arm == "h0p" else 0.6)})
            for i in range(20) for arm in ("h0p", "h0p-nohooks") for k in range(3)]
    hc = A.hooks_contrast(make_data([], runs=runs))
    assert hc["available"] and hc["estimate"] == pytest.approx(0.3, abs=0.12)
    v = A.lid_verdict({}, {"decisions": {}}, hooks_contrast=hc)
    assert any("h0p - h0p-nohooks" in n and "programs + hooks" in n for n in v["notes"])


def test_the_stratum_scores_unanswered_sub_calls_and_balanced_accuracy() -> None:
    """The cluster-level estimator of §4.4 on hand-made rows: a stratum's ratio, the (1 - u) share of its program's
    unanswered dispatched sub-calls, and balanced accuracy over YES and NO (None without both)."""
    v = lambda c: c["correct"]  # noqa: E731
    rows = ([{"program": "a", "answered": True, "correct": True}] * 3 + [{"program": "a", "answered": False, "correct": False}]
            + [{"program": "b", "answered": True, "correct": False}] * 2)
    sc = A._strata_scores(rows, v, A._program)
    assert sc["a"] == (pytest.approx(0.75), 3) and sc["b"] == (0.0, 2)  # a: 3 correct of 4 dispatched
    assert A._strata_scores(rows, v, lambda c: "all", pool=lambda c: "all")["all"][0] == pytest.approx(3 / 6)
    sc_rows = ([{"program": "l", "truth_class": "yes", "correct": True}] * 1 + [{"program": "l", "truth_class": "yes", "correct": False}] * 3
               + [{"program": "l", "truth_class": "no", "correct": True}] * 9 + [{"program": "l", "truth_class": "no", "correct": False}])
    bal = A._strata_scores(sc_rows, v, A._program, balance=lambda c: c["truth_class"])
    assert bal["l"] == (pytest.approx((0.25 + 0.9) / 2), 14)  # plain accuracy would be 10 / 14
    assert A._strata_scores(sc_rows[4:], v, A._program, balance=lambda c: c["truth_class"])["l"][0] is None


def test_lid2_reports_the_method_length_stratum_of_the_probe_only_panel() -> None:
    """The probe-only panel allows 3-line target methods (the confirmatory pool does not): held-out minus DEV is
    reported by method length (< 4 vs >= 4 lines, the labeller's `task` rows), descriptively."""
    acc = {"attainable": 0.8, "unattainable": 0.8}
    rng = random.Random(38)
    rows, labels = [], PA.Labels()
    for i in range(20):
        sem_task(rng, rows, labels, f"gson-fault-d{i}", "DEV", prevalence=0.5, acc=acc)
    for i in range(30):  # tasks p0..p14 are 3-line methods and harder
        sem_task(rng, rows, labels, f"gson-fault-p{i}", "PROSPECTIVE", prevalence=0.5,
                 acc={"attainable": 0.5, "unattainable": 0.5} if i < 15 else acc)
        labels.tasks[f"gson-fault-p{i}"] = {"task_id": f"gson-fault-p{i}", "target_method_lines": 3 if i < 15 else 7}
    d = make_data(rows, labels, s=spec(pvalue_iters=200))
    A.add_method_lines(d.info, labels)
    ml = A.est_lid2_probe(d, "semantic")["method_length"]["strata"]
    assert set(ml) == {"short (< 4 lines)", "long (>= 4 lines)"}
    assert ml["short (< 4 lines)"]["estimate"] == pytest.approx(-0.3, abs=0.08) and ml["short (< 4 lines)"]["heldout_tasks"] == 15
    assert abs(ml["long (>= 4 lines)"]["estimate"]) < 0.08
    # a composite takes its shortest constituent's length
    info = {"c": {"kind": "composite2", "constituents": ["a", "b"]}, "a": {"target_method_lines": 3}, "b": {"target_method_lines": 9}}
    A.add_method_lines(info, None)
    assert info["c"]["target_method_lines"] == 3


def _cgm_panel(rng: random.Random, labels: PA.Labels, rows: list, *, panel: str, prefix: str, n_comp: int,
               lose_both: float = 0.0) -> None:
    """Composite clusters of one panel: two singles (always found) and their pair (both constituents lost together
    with probability `lose_both`), replicates 0 and 1."""
    from tests.test_lid_eval_probe import decomp

    for c in range(n_comp):
        a, b = f"gson-fault-{prefix}a{c}", f"gson-fault-{prefix}b{c}"
        lost = rng.random() < lose_both
        for task, kind, cons, k, found in ((a, "single", (), 1, [True]), (b, "single", (), 1, [True]),
                                           (f"gson-cmp-{prefix}{c}", "composite2", [a, b], 2, [not lost, not lost])):
            for rep in range(2):
                r = prow(task, split="PROSPECTIVE", panel=panel, kind=kind, constituents=cons, rep=rep, purpose="confirmatory")
                labels.decompositions[("probe", r["key"], 0)] = decomp(k, found, found)
                rows.append(r)


def test_cgm_is_secondary_and_reads_the_probe_only_pairs_lid2_only_under_s2_40() -> None:
    """Operator decision (2026-12-18): CG-M is in the secondary family and uses the panel's, DEV's and the probe-only
    panel's composites (19 + 12 + 19 = 50 as sealed on 2026-12-19); the probe-only panel is kept in confirmatory mode for
    CG-M, while LID-2 reads it only when the design rule selected S2-40."""
    assert "CG-M" in A.SECONDARY_FAMILY and "CG-M" not in A.PRIMARY_HOLM and len(A.PRIMARY_HOLM) == 7 and len(A.SECONDARY_FAMILY) == 11
    assert A.DEFAULT_SPEC["cgm"]["extra_panels"] == ["probe_only"]
    assert A.DEFAULT_SPEC["probe_only_panel"] == {"panel": "probe_only", "singles": 40, "pairs": 19, "min_method_lines": 3}
    rows, labels = [], PA.Labels()
    _cgm_panel(random.Random(40), labels, rows, panel="confirmatory", prefix="c", n_comp=19)
    _cgm_panel(random.Random(41), labels, rows, panel="probe_only", prefix="o", n_comp=19)
    d = make_data(rows, labels, panel="confirmatory", s=spec(pvalue_iters=2000))
    res = A.est_cgm(d)
    assert res["n_clusters"] == 38 and res["strata"]["panel"]["composites"] == 19 and res["strata"]["probe_only"]["composites"] == 19
    assert res["p"] == pytest.approx(0.9 ** 38, abs=0.006)  # every difference 0: the all-zero bound at 38 clusters
    probe_only = next(x for x in d.probe_runs if x["panel"] == "probe_only")
    assert not A.lid2_heldout(d, probe_only)  # S0 / S1: LID-2's held-out side stays the confirmatory pool's
    s2 = make_data(rows, labels, panel="confirmatory", s=spec(lid2={"extra_heldout_panels": ["probe_only"]}))
    assert A.lid2_heldout(s2, probe_only)
    # confirmatory custody keeps the probe-only rows (CG-M reads them whatever the design rule selected)
    sp = spec(inputs={"confirmatory_probe_ids": ["probe-a1"], "dev_reference_tasks": ["gson-fault-d0"]})
    kept, dropped = A.select_probe_rows(rows, confirmatory=True, spec=sp)
    assert len(kept) == len(rows) and not dropped
    assert A.select_probe_rows(rows, confirmatory=False, spec=sp)[0] == []  # never in pilot mode


def test_cgm_constituent_level_tests_are_descriptive_beside_the_within_composite_loss_correlation() -> None:
    rows, labels = [], PA.Labels()
    _cgm_panel(random.Random(42), labels, rows, panel="pilot", prefix="p", n_comp=30, lose_both=0.3)
    res = A.est_cgm(make_data(rows, labels, s=spec(pvalue_iters=1000)))
    cl = res["constituent_level"]
    assert cl["available"] and cl["constituents"] == 60 and cl["gains"] == 0 and cl["losses"] == 2 * round(cl["losses"] / 2)
    assert cl["within_composite_icc_loss"] > 0.9  # whole composites lose: the independence the tests assume fails
    assert cl["p_gaffke_constituents"] is not None and cl["p_tango_mcnemar"] is not None and "descriptive" in cl["note"]
    # Tango's score test on hand-made counts: no discordant pair among 67 -> z = sqrt(67) / 3
    import math
    import statistics as st
    assert A.paired_noninferiority_score_p(0, 0, 67, 0.10) == pytest.approx(1 - st.NormalDist().cdf(math.sqrt(67) / 3), rel=1e-6)
    assert A.paired_noninferiority_score_p(20, 0, 67, 0.10) > 0.5 and A.paired_noninferiority_score_p(2, 3, 67, 0.10) < 0.05


def test_checkpoint_reach_is_measured_on_the_input_with_a_constituent_map() -> None:
    """Stage A' diagnosis (2026-12-19): reach pooled the public-probe composites, whose failing tests are the
    reproduction probes' own (outside the composition map, so no record can reach a constituent), with the hidden-log
    ones: 112 of 256. Reach is defined where records map to constituents (CG-M's input, hidden_log); the public-probe
    calls are counted apart with their unmapped records; a missing `omitted_failures` (the program writes it only when
    positive) is records in the log minus records listed."""
    rows, labels = [], PA.Labels()
    for c in range(3):
        cons = [f"gson-fault-a{c}", f"gson-fault-b{c}"]
        for src, idx_max in (("hidden_log", 1), ("public_probe", 2)):
            for loc in ("bounded", "whole_file"):
                for idx in range(idx_max):
                    for rep in range(2):
                        r = prow(f"gson-cmp-{c}", split="PROSPECTIVE", panel="pilot", kind="composite2", constituents=cons,
                                 source=src, locality=loc, idx=idx, rep=rep)
                        mapped = src == "hidden_log"
                        recs = [{"constituent": j if mapped else None, "constituents": [j] if mapped else [], "asked": True,
                                 "lm_defect": j, "rule_defect": j, "lm_hits": [], "rule_hits": [], "rule_frame_hits": []}
                                for j in range(2)]
                        labels.decompositions[("probe", r["key"], 0)] = {"records": recs, "listed": [False, False],
                                                                         "n_constituents": 2, "records_total": 2, "records_asked": 2}
                        rows.append(r)
    pc = A.checkpoint_probe_counts(rows, labels, A.load_spec(None))
    assert pc["input_source"] == "hidden_log" and pc["pilot_composite_calls"] == 12
    assert (pc["constituents_reached"], pc["constituent_calls"], pc["reach"]) == (24, 24, 1.0)  # was pooled: 24 of 72
    assert pc["omitted_failures_mean"] == 0.0 and pc["records_asked_mean"] == 2.0
    pp = pc["by_input_source"]["public_probe"]
    assert pp["calls"] == 24 and pp["reach"] is None and pp["records_unmapped"] == 48 and pp["records"] == 48
    assert pc["by_input_source"]["hidden_log"]["by_locality"]["unbounded"]["reach"] == 1.0
    lab = next(iter(labels.decompositions.values()))
    assert PA.decomposition_summary(dict(lab, records_total=5))["omitted_failures"] == 3
    assert PA.decomposition_summary(dict(lab, omitted_failures=1))["omitted_failures"] == 1
    assert PA.decomposition_summary({k: v for k, v in lab.items() if k != "records_total"})["omitted_failures"] is None

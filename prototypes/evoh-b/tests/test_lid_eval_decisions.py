"""Pre-Stage-B decisions 3 and 4 (2026-12-19; pre-freeze design changes made after DEV, pilot and pilot-B evidence) on
SYNTHETIC rows with known effects.

Decision 3: LID-5 stays one-sided; beside it, descriptively, the reverse direction (whole-file - bounded) per family
and stratum, a deadline-refusal sensitivity and whether both localities had the same deadline, in every verdict
output. Decision 4: LID-2's semantic family is the fault-site question only; same change (`locate_same_change`) is
descriptive (accuracy, balanced accuracy, prevalence, held-out - DEV), and "every labelled check" (C2-E, LID-5,
LID-3b) means the micro and fault-site checks."""
from __future__ import annotations

import random

import pytest

from core import lid_eval as LE
from core import lid_eval_analysis as A
from core import lid_probe_analysis as PA
from tests.test_lid_eval_probe import make_data, micro, prow, spec
from tests.test_lid_eval_review import sem_task


def _fs_and_sc(rng: random.Random, *, n_dev: int = 30, n_held: int = 30, held_sc_yes: float = 0.1) -> tuple[list, PA.Labels]:
    """Per task a triage unit (fault site, the same accuracy on both sides) and a locate unit (same change: YES right
    with 0.8 on DEV but `held_sc_yes` held-out; NO right with 0.9 everywhere)."""
    rows, labels = [], PA.Labels()
    fs = {"prevalence": 0.6, "acc": {"attainable": 0.8, "unattainable": 0.5}, "rule": {"attainable": 0.6, "unattainable": 0.2}}
    for i in range(n_dev):
        sem_task(rng, rows, labels, f"gson-fault-d{i}", "DEV", kind="fault_site", micro_acc=0.8, **fs)
        sem_task(rng, rows, labels, f"gson-fault-d{i}", "DEV", kind="same_change", micro_acc=0.8, prevalence=0.4,
                 acc={"yes": 0.8, "no": 0.9}, rule={"yes": 0.5, "no": 0.5})
    for i in range(n_held):
        sem_task(rng, rows, labels, f"gson-fault-p{i}", "PROSPECTIVE", kind="fault_site", micro_acc=0.8, **fs)
        sem_task(rng, rows, labels, f"gson-fault-p{i}", "PROSPECTIVE", kind="same_change", micro_acc=0.8, prevalence=0.4,
                 acc={"yes": held_sc_yes, "no": 0.9}, rule={"yes": 0.5, "no": 0.5})
    return rows, labels


# --------------------------------------------------------------------------------------------------
# Decision 4: the semantic family is the fault-site question; same change is descriptive
# --------------------------------------------------------------------------------------------------


def test_the_semantic_family_is_the_fault_site_question_and_same_change_is_reported_beside_it() -> None:
    """A same-change collapse on held-out tasks (YES right 0.8 on DEV, 0.1 held-out) with fault sites unchanged: LID-2's
    semantic family (fault site only, by default) is not lower, and the collapse is reported descriptively (balanced
    accuracy, prevalence, held-out - DEV, the superseded rule's numbers). With same change in the family (the old
    default) the family is materially lower."""
    assert A.DEFAULT_SPEC["lid2"]["semantic_kinds"] == ["fault_site"] and "same_change_min_dev_yes" not in A.DEFAULT_SPEC["checkpoint"]
    rows, labels = _fs_and_sc(random.Random(41))
    d = make_data(rows, labels, s=spec(pvalue_iters=400))
    sem = A.est_lid2_probe(d, "semantic")
    assert sem["available"] and abs(sem["estimate"]) < 0.08 and not sem["materially_lower"]
    assert sem["semantic_kinds"] == ["fault_site"] and not any("same_change" in k for k in sem["by_stratum"])
    # the level condition is computed on the fault-site questions (always-NONE: right iff unattainable)
    assert sem["level"]["applicable"] and sem["level"]["baselines"]["always_none"]["available"]
    old = make_data(rows, labels, s=spec(pvalue_iters=300, lid2={"semantic_kinds": ["fault_site", "same_change"]}))
    assert A.est_lid2_probe(old, "semantic")["estimate"] < sem["estimate"] - 0.1
    lid2 = A.est_lid2(d)
    sc = lid2["same_change_descriptive"]
    assert lid2["semantic_kinds"] == ["fault_site"] and sc["descriptive"]
    assert sc["dev"]["balanced_accuracy"] == pytest.approx(0.85, abs=0.05) and sc["dev"]["yes_prevalence"] == pytest.approx(0.4, abs=0.06)
    assert sc["heldout"]["tpr"] == pytest.approx(0.1, abs=0.06) and sc["heldout"]["rule_balanced_accuracy"] == pytest.approx(0.5, abs=0.08)
    ba = sc["heldout_minus_dev"]["balanced_accuracy"]
    assert ba["estimate"] == pytest.approx(-0.35, abs=0.07) and ba["ci95"][1] < 0
    rule = sc["superseded_prevalence_rule"]
    assert rule["applied"] is False and rule["former_floor"] == 0.10 and rule["former_outcome"] == "would have kept same change"
    # the verdict states it beside Condition 2, never as part of it
    gk = {"decisions": {}, "alpha": 0.05}
    v = A.lid_verdict({"LID-2": lid2}, gk)
    assert v["condition_2_semantic_kinds"] == ["fault_site"] and v["same_change_descriptive"]["descriptive"]
    assert any(n.startswith("Same change (descriptive since decision 4") for n in v["notes"])


def test_unanswered_subcalls_of_same_change_calls_leave_the_semantic_family() -> None:
    """A dispatched locate sub-call never answered belongs to its call's kinds: same change only, so it is out of the
    semantic family (it stays in the micro family, its relation question)."""
    rows, labels = [], PA.Labels()
    for i in range(6):
        for split, panel in (("DEV", None), ("PROSPECTIVE", "pilot")):
            t = f"gson-fault-{split[0].lower()}{i}"
            checks = [c for j in range(3) for c in (micro(j, True), {"sub_call": j, "oracle_kind": "locate_same_change",
                                                                    "oracle_passed": None, "linked": True, "semantic": True,
                                                                    "semantic_kind": "same_change"})]
            r = prow(t, split=split, panel=panel, program="locate_entry_points", checks=checks, dispatched=5, answered=3)
            rows.append(r)
            tr = prow(t, split=split, panel=panel, checks=[micro(0, True), {"sub_call": 0, "oracle_kind": "triage_fault_site",
                                                                            "oracle_passed": None, "linked": True, "semantic": True,
                                                                            "semantic_kind": "fault_site"}],
                      dispatched=2, answered=1)
            rows.append(tr)
            for cid, c in zip(LE.check_ids(tr["checks"]), tr["checks"]):
                if LE.is_semantic_check(c):
                    labels.checks[("probe", tr["key"], 0, cid)] = {"semantic_kind": "fault_site", "correct": True, "attainable": True}
    obs = A.probe_design(rows, labels, spec())
    # semantic: the triage sub-calls only (1 answered + 1 unanswered per call); the locate calls' 2 unanswered are out
    assert obs["semantic"]["determinable_share"]["dev"]["dispatched"] == 6 * 2
    assert obs["micro"]["determinable_share"]["dev"]["dispatched"] == 6 * (5 + 2)
    calls = PA.probe_subcall_rows(rows, labels)
    unanswered_locate = [c for c in calls if c["program"] == "locate_entry_points" and c["answered"] is False]
    assert unanswered_locate and all(c["call_semantic_kinds"] == ["same_change"] for c in unanswered_locate)


def test_every_labelled_check_means_the_micro_and_fault_site_checks() -> None:
    """`checks_value` (C2-E, LID-5, LID-3b): a locate sub-call whose relation check is right and whose same-change answer
    is wrong is right; a fault-site error still counts; a sub-call asking only same change, and an unanswered one of a
    same-change-only call, are out; an unanswered triage sub-call is not correct."""
    v = A.checks_value(spec())
    base = {"answered": True, "family": "mixed"}
    assert v({**base, "correct_micro": True, "correct_by_kind": {"same_change": False}, "semantic_kinds": ["same_change"]}) is True
    assert v({**base, "correct_micro": True, "correct_by_kind": {"fault_site": False}, "semantic_kinds": ["fault_site"]}) is False
    assert v({"answered": True, "family": "semantic", "correct_micro": None, "correct_by_kind": {"same_change": True},
              "semantic_kinds": ["same_change"]}) is None
    assert v({"answered": False, "family": "semantic", "correct": False, "call_semantic_kinds": ["same_change"]}) is None
    assert v({"answered": False, "family": "mixed", "correct": False, "call_semantic_kinds": ["fault_site"]}) is False
    # C2-E: same-change answers collapse on held-out tasks while the relation checks stay right
    rng = random.Random(43)
    runs, labels = [], PA.Labels()
    for split, pre, yes_acc in (("DEV", "d", 0.9), ("PROSPECTIVE", "p", 0.1)):
        for i in range(30):
            for k in range(2):
                checks = [c for j in range(3) for c in (
                    {"sub_call": j, "oracle_kind": "java_relation", "oracle_passed": rng.random() < 0.85, "linked": True},
                    {"sub_call": j, "oracle_kind": "locate_same_change", "oracle_passed": None, "linked": True, "semantic": True,
                     "semantic_kind": "same_change"})]
                r = LE.normalize_run({"schema": LE.RUN_SCHEMA, "eval_id": "a8", "unit_key": f"{pre}{i}|h0p|{k}",
                                      "task_id": f"gson-fault-{pre}{i}", "split": split, "panel": "pilot" if split != "DEV" else None,
                                      "arm": "h0p", "replicate": k, "status": "completed", "full_pass": True,
                                      "program_calls": [{"program": "locate_entry_points", "accepted": True, "invoked_by": "executor",
                                                         "subcalls_dispatched": 3, "subcalls_answered": 3, "subcall_checks": checks}]})
                for cid, c in zip(LE.check_ids(checks), checks):
                    if LE.is_semantic_check(c):
                        labels.checks[("eval", r["key"], 0, cid)] = {"semantic_kind": "same_change", "truth_yes": True,
                                                                     "correct": rng.random() < yes_acc}
                runs.append(r)
    d = make_data([], labels, runs=runs, s=spec(pvalue_iters=400))
    res = A.est_c2e(d)
    assert res["available"] and abs(res["estimate"]) < 0.06 and not res["materially_lower"]
    table = {(x["arm"], x["invoked_by"]): x for x in res["by_invoker"]}
    assert table[("h0p", "all")]["accuracy_same_change"] is not None and table[("h0p", "all")]["accuracy_semantic"] is None


# --------------------------------------------------------------------------------------------------
# Decision 3: LID-5 one-sided, with its descriptive companions
# --------------------------------------------------------------------------------------------------


def _locality_data(rng: random.Random, *, timeouts: tuple[float | None, float | None] = (90.0, 90.0), refusing: int = 8
                   ) -> A.Data:
    """Held-out singles and pairs and DEV singles, each with one triage input in both localities (2 replicates):
    whole-file sub-calls are right with 0.8, bounded ones with 0.5; on `refusing` held-out tasks the bounded calls hit
    the deadline (2 sub-calls refused, 1 dispatched and never answered)."""
    rows, labels = [], PA.Labels()
    tasks = ([(f"gson-fault-d{i}", "DEV", None, "single", ()) for i in range(12)]
             + [(f"gson-fault-p{i}", "PROSPECTIVE", "pilot", "single", ()) for i in range(16)]
             + [(f"gson-cmp-p{i}", "PROSPECTIVE", "pilot", "composite2", (f"gson-fault-c{i}a", f"gson-fault-c{i}b")) for i in range(8)])
    for n, (t, split, panel, kind, cons) in enumerate(tasks):
        for loc, acc, tmo in (("bounded", 0.5, timeouts[0]), ("unbounded", 0.8, timeouts[1])):
            for rep in range(2):
                refuse = loc == "bounded" and split == "PROSPECTIVE" and n % 3 == 0 and n < 3 * refusing + 12
                checks = [c for j in range(4) for c in (micro(j, rng.random() < acc), {
                    "sub_call": j, "oracle_kind": "triage_fault_site", "oracle_passed": None, "linked": True, "semantic": True,
                    "semantic_kind": "fault_site", "prompt_superset": True if loc == "unbounded" else None})]
                r = prow(t, split=split, panel=panel, kind=kind, constituents=cons, locality=loc, rep=rep, checks=checks,
                         dispatched=5 if refuse else 4, answered=4)
                r.update(subcalls_refused_deadline=2 if refuse else 0, subcalls_refused=2 if refuse else 0)
                if tmo is not None:
                    r["timeout_s"] = tmo
                for cid, c in zip(LE.check_ids(r["checks"]), r["checks"]):
                    if LE.is_semantic_check(c):
                        labels.checks[("probe", r["key"], 0, cid)] = {"semantic_kind": "fault_site", "correct": rng.random() < acc,
                                                                      "attainable": True}
                rows.append(r)
    return make_data(rows, labels, s=spec(bootstrap_iters=300, permutations=999))


def test_lid5_stays_one_sided_with_the_reverse_direction_refusal_sensitivity_and_deadlines_beside_it() -> None:
    d = _locality_data(random.Random(44))
    res = A.est_lid5(d)
    assert res["available"] and res["estimate"] < -0.2 and res["p"] > 0.5  # one-sided: no support for "bounded better"
    rev = res["reverse_direction"]["by_family"]
    assert set(rev) == {"all_checks", "micro", "semantic", "same_change"} and res["reverse_direction"]["descriptive"]
    whole = rev["all_checks"]["heldout|all"]
    assert whole["estimate"] == pytest.approx(-res["estimate"], abs=1e-9) and whole["ci95"][0] > 0
    assert {"heldout|singles", "heldout|composites", "heldout|depth2", "dev|singles"} <= set(rev["all_checks"])
    assert rev["semantic"]["heldout|composites"]["tasks"] == 8 and rev["semantic"]["dev|singles"]["estimate"] > 0.15
    assert rev["same_change"]["heldout|all"]["tasks"] == 0  # no same-change sub-calls here
    sens = res["refusal_sensitivity"]
    c = sens["counts"]["bounded"]
    assert c["calls_with_deadline_refusals"] > 0 and c["deadline_refused_subcalls"] == 2 * c["calls_with_deadline_refusals"]
    assert c["unanswered_in_refusing_calls"] == c["calls_with_deadline_refusals"] and sens["counts"]["unbounded"]["deadline_refused_subcalls"] == 0
    # the deadline's casualties counted as incorrect (primary) < as missing; refused sub-calls as incorrect is lower still
    assert sens["refused_as_incorrect"]["estimate"] < res["estimate"] < sens["refused_as_missing"]["estimate"]
    assert sens["units_without_refusals"]["available"] and sens["units_without_refusals"]["n_tasks"] < res["n_tasks"]
    assert res["deadlines"]["equal"] is True and res["deadlines"]["by_program"]["triage_build_log"]["bounded"] == [90.0]
    assert A.est_lid5(_locality_data(random.Random(44), timeouts=(30.0, 90.0)))["deadlines"]["equal"] is False
    assert A.est_lid5(_locality_data(random.Random(44), timeouts=(None, None)))["deadlines"]["equal"] is None
    # in every verdict output: the verdict's fields and notes, and the report
    v = A.lid_verdict({"LID-5": res}, {"decisions": {}, "alpha": 0.05})
    ld = v["lid5_descriptive"]
    assert ld["reverse_direction_heldout"]["estimate"] == whole["estimate"] and ld["deadlines_equal"] is True
    assert ld["refused_as_missing"]["estimate"] == sens["refused_as_missing"]["estimate"]
    assert any("whole-file - bounded on held-out tasks" in n for n in v["notes"])
    text = "\n".join(A._render_lid5_companions(res))
    assert "Reverse direction, whole-file - bounded" in text and "refused_as_missing" in text and "same deadline" in text
    assert "| all_checks | heldout, all | 24 | 24 |" in text  # table cells never hold a bare "|"

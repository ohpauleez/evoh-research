"""WP-D: Fitness v2 completion and selection integration (evoh-b §B-1, §B-3, Phase 2 L1/L3).

Fast tests use recorded data read-only (copies or rebuilds go to tmp); the real-Maven test is slow and is
skipped with `EVOH_SKIP_SLOW=1`. No provider call is made anywhere: model roles are scripted functions.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
from typing import Any

import pytest

from core import h2_selection as S
from core import prompts_v2 as P
from core.candidate_tests import (
    CandidateTestSuite,
    CandidateTestWriters,
    build_candidate_test_suite,
    enumerate_entry_points,
    live_writers,
    parse_named_api,
)
from core.fitness import (
    ADVISORY_FEATURES,
    ConditionedTestResult,
    FeatureValue,
    FitnessReport,
    FitnessVersion,
    GateResult,
    aggregate_conditioned_tests,
    build_fitness_report,
    build_selection_pools,
    dominance_from_statuses,
    evaluate_fitness_on_pools,
    extract_registry_fitness_features,
    extract_t1_features,
    fit_fitness_v2_on_registry,
    load_calibration_rows,
    load_recorded_probe_results,
    main as fitness_main,
    order_groups_by_time,
    probe_dominance_filter,
    rank_candidates,
    render_fitness_md,
    score_candidate_conservative,
    select_with_fitness,
    select_with_fitness_v2,
    selector_inputs,
    task_time_index,
)
from core.improver_adapter import ScriptedProposer
from core.ledger import BudgetLedger, ObservableUnits
from core.records import SelectionRecord, SignalStatus, SplitKind
from core.registry import REPO_ROOT, RegistryEntry, build_default_registry
from core.substrate_v2 import RunView
from core.symptom_probe import ClassRun, ProbeRun
from core.task_spec import AssessmentResult, build_frontier_task_specs, build_vek_task_specs

PILOT = REPO_ROOT / "work" / "evoh-a-pilot"
CALIB = REPO_ROOT / "work" / "evoh-p-track" / "p3" / "calibration"
P_V1 = PILOT / "author-study-20261204T230000Z" / "probe_eval" / "probe_eval.json"
P_V2 = PILOT / "author-study-20261204T230000Z" / "probe_eval_v2" / "probe_eval.json"
P_LEAN = PILOT / "author-study-lean-20261205T112951Z" / "probe_eval" / "probe_eval.json"
TASK_56 = PILOT / "tasks" / "gson-56283e3343"

needs_calibration = pytest.mark.skipif(not (CALIB / "rows.jsonl").is_file(), reason="P3 calibration rows missing")
needs_pilot = pytest.mark.skipif(not (P_V1.is_file() and P_V2.is_file() and P_LEAN.is_file()), reason="recorded probe evaluations missing")
slow = pytest.mark.skipif(os.environ.get("EVOH_SKIP_SLOW") == "1", reason="real offline Maven (EVOH_SKIP_SLOW=1)")


def _ledger() -> BudgetLedger:
    return BudgetLedger(ObservableUnits(requests=1000, max_output_tokens=10_000_000, wall_seconds=100_000.0))


def _rep(label: str, *, gates: dict[str, str] | None = None, feats: dict[str, float | None] | None = None,
         probes: dict[str, str] | None = None, valid: frozenset[str] = frozenset(), incumbent: bool = False,
         t0_failures: int | None = None) -> FitnessReport:
    g = {k: GateResult(k, v, "test", "reason" if v == "not-applicable" else "")
         for k, v in (gates if gates is not None else {"t0": "pass"}).items()}
    f = {k: FeatureValue(k, v, True, "test") for k, v in (feats or {}).items()}
    return FitnessReport(label, f"run-{label}", "t", "maven", "v", g, f, valid_probe_readings=valid,
                         probe_results=dict(probes or {}), is_incumbent=incumbent, t0_failures=t0_failures)


# ── 1. Feature extraction on the real registry / T1 schema ────────────────────────────────────


@needs_calibration
def test_feature_extraction_matches_real_calibration_rows_and_polarity() -> None:
    import re

    raw = [json.loads(ln) for ln in (CALIB / "rows.jsonl").read_text().splitlines() if ln.strip()]
    merged = load_calibration_rows(CALIB / "rows.jsonl", CALIB / "rows_rerun.jsonl")
    assert len(merged) == len(raw)
    rerun = [json.loads(ln) for ln in (CALIB / "rows_rerun.jsonl").read_text().splitlines() if ln.strip()]
    by_key = {r["key"]: r for r in merged}
    # Re-run workers replace their own signal in the merged row (per worker), and only theirs.
    rr = rerun[0]
    worker = rr["signals"][0]["worker"]
    got = [s for s in by_key[rr["key"]]["signals"] if s["worker"] == worker]
    assert got == rr["signals"]

    t0p = [r for r in merged if r["label"].get("t0_passed") and r["label"].get("hidden_passed") is not None]
    assert len(t0p) >= 130
    jac = fuzz = 0
    pairs_fuzz: list[tuple[float, int]] = []
    pairs_jac: list[tuple[float, int]] = []
    for r in t0p:
        feats = extract_t1_features(r["signals"])
        y = 1 if r["label"]["hidden_passed"] else 0
        sigs = {s["signal_kind"]: s for s in r["signals"]}
        j = feats["jacoco_changed_lines"].value
        if j is not None:
            jac += 1
            pairs_jac.append((j, y))
            # Independent check against the worker's own summary line.
            m = re.search(r"changed executable lines (\d+): covered (\d+)", sigs["jacoco_changed_lines"]["summary"])
            assert m and j == pytest.approx(int(m.group(2)) / int(m.group(1)), abs=1e-6)
        fz = feats["has_fuzz_delta"].value
        if fz is not None:
            fuzz += 1
            pairs_fuzz.append((fz, y))
            # A categorized delta is exactly what the fuzz worker flags as `failed`.
            assert fz == (1.0 if sigs["gson_diff_fuzz"]["status"] == "failed" else 0.0)
        # Rows re-run for the test-writer extract the same advisory features as the raw rows.
        raw_row = next(x for x in raw if x["key"] == r["key"])
        assert extract_t1_features(raw_row["signals"])["has_fuzz_delta"].value == fz
    assert jac / len(t0p) >= 0.9 and fuzz / len(t0p) >= 0.95

    from core.fitness import _roc_auc

    # README polarity: "no fuzz delta" predicts hidden failure with AUC 0.64, so a delta predicts a pass.
    assert 0.60 <= _roc_auc(pairs_fuzz) <= 0.68
    assert _roc_auc(pairs_jac) > 0.5


@needs_calibration
def test_registry_features_equal_calibration_row_features_and_missing_is_never_zero() -> None:
    reg = build_default_registry()
    rows = {r["key"]: r for r in load_calibration_rows(CALIB / "rows.jsonl", CALIB / "rows_rerun.jsonl")}
    checked = 0
    for e in reg.filter(split="DEV", has_signals=True):
        key = e.metadata.get("calibration_key", e.canonical_key)
        if key not in rows:
            continue
        a = extract_registry_fitness_features(e)
        b = extract_t1_features(rows[key]["signals"], cost_usd=e.cost_usd)
        for name in ADVISORY_FEATURES:
            assert a[name].value == b[name].value, (key, name)
        checked += 1
    assert checked >= 120
    # Skipped / no-executable-line / not-run signals are missing, never 0.
    skipped = {"jacoco_changed_lines": {"signal_kind": "jacoco_changed_lines", "status": "skipped", "detail": "not applicable"}}
    assert extract_t1_features(skipped)["jacoco_changed_lines"].value is None
    zero_exec = {"jacoco_changed_lines": {"signal_kind": "jacoco_changed_lines", "status": "inconclusive",
                                          "findings": [{"covered": 0, "executable": 0, "file": "A.java"}]}}
    assert extract_t1_features(zero_exec)["jacoco_changed_lines"].value is None
    assert extract_t1_features({})["has_fuzz_delta"].value is None
    frontier = extract_t1_features({}, task_type="frontier_script", cost_usd=0.2)
    assert frontier["jacoco_changed_lines"].applicable is False and frontier["neg_cost_usd"].value == -0.2


# ── 2./3. Gates and eligibility ──────────────────────────────────────────────────────────────


def test_empty_gate_set_and_missing_t0_are_never_eligible() -> None:
    assert not _rep("a", gates={}).mandatory_eligible
    assert not _rep("a", gates={"public_check": "pass"}).mandatory_eligible  # no T0 gate at all
    no_reason = FitnessReport("a", "r", "t", "frontier_script", "v",
                              {"t0": GateResult("t0", "not-applicable", "x"), "public_check": GateResult("public_check", "pass", "x")}, {})
    assert not no_reason.mandatory_eligible
    assert _rep("a", gates={"t0": "not-applicable", "public_check": "pass"}).mandatory_eligible
    assert not _rep("a", gates={"t0": "not-applicable"}).mandatory_eligible  # nothing passed
    assert not _rep("a", gates={"t0": "inconclusive"}).mandatory_eligible
    assert _rep("a").mandatory_eligible
    # Round trip keeps the decision.
    r = _rep("a", gates={"t0": "pass", "openjml_esc": "inconclusive"})
    assert FitnessReport.from_dict(json.loads(json.dumps(r.to_dict()))) == r and not r.mandatory_eligible


def test_build_fitness_report_gates_by_task_kind() -> None:
    from tests.support.research_paths import CON1_V2_GRADER_DIR, FRONTIER_ROOT, VEK_BUNDLES

    specs = {s.task_id: s for s in build_frontier_task_specs(FRONTIER_ROOT, con1_grader_dir=CON1_V2_GRADER_DIR)}
    vek_specs = [s for s in build_vek_task_specs(VEK_BUNDLES) if s.task_type == "vek_openjml"]
    if not ({"frontier-jml1", "frontier-con1"} <= set(specs) and vek_specs):
        pytest.skip("frontier / VEK bundles missing")
    specs["vek"] = vek_specs[0]
    ok = AssessmentResult("frontier-jml1", "frontier_script", "public", SignalStatus.PASSED, "public_pass")
    esc_ok = AssessmentResult("frontier-jml1", "frontier_script", "hidden", SignalStatus.PASSED, "complete")
    jml = build_fitness_report(candidate_label="c1", run_id="r1", task=specs["frontier-jml1"],
                               assessor_results={"public_check": ok, "openjml_esc": esc_ok, "openjml_feasibility": esc_ok,
                                                 "edit_guard": True})
    assert set(jml.gates) == {"t0", "public_check", "openjml_esc", "openjml_feasibility", "edit_guard"}
    assert jml.gates["t0"].status == "not-applicable" and jml.gates["t0"].detail
    assert jml.mandatory_eligible
    assert jml.feature_value("jacoco_changed_lines") is None and not jml.features["jacoco_changed_lines"].applicable
    # Missing ESC result is inconclusive, and inconclusive is not a pass.
    jml_missing = build_fitness_report(candidate_label="c1", run_id="r1", task=specs["frontier-jml1"],
                                       assessor_results={"public_check": ok, "edit_guard": True})
    assert jml_missing.gates["openjml_esc"].status == "inconclusive" and not jml_missing.mandatory_eligible
    con = build_fitness_report(candidate_label="c1", run_id="r1", task=specs["frontier-con1"], assessor_results={"public_check": ok})
    assert set(con.gates) == {"t0", "public_check"} and con.mandatory_eligible
    bad_guard = AssessmentResult(specs["vek"].task_id, "vek_openjml", "public", SignalStatus.FAILED, "invalid_edit", False, ("edited policy",))
    vek = build_fitness_report(candidate_label="c1", run_id="r1", task=specs["vek"],
                               assessor_results={"openjml_esc": "passed", "openjml_feasibility": "passed", "edit_guard": bad_guard})
    assert set(vek.gates) == {"t0", "openjml_esc", "openjml_feasibility", "edit_guard"}
    assert vek.gates["edit_guard"].status == "fail" and "edited policy" in vek.gates["edit_guard"].detail
    assert not vek.mandatory_eligible
    # Maven: T0 from the run's own assessment; the override rule is advisory only.
    rv = RunView(label="c1", run_id="r1", run_dir=Path("."), ok=True, delivered=True, harness_fingerprint="h",
                 t0_mandatory_passed=True, t0_summary="mandatory_passed=True")
    signals = [{"signal_kind": "override_completeness", "status": "failed", "summary": "incomplete=1"},
               {"signal_kind": "gson_diff_fuzz", "status": "failed",
                "findings": [{"kind": "counts", "by_category": {"value_changed": 3}, "by_op": {}, "cases": 10, "compared": 10}]}]
    mv = build_fitness_report(candidate_label="c1", run_id="r1", task_id="gson-x", task_type="maven", t0=rv, t1_signals=signals, cost_usd=0.5)
    assert set(mv.gates) == {"t0"} and mv.mandatory_eligible
    assert mv.advisory_diagnostics["override_completeness"]["status"] == "failed"
    assert mv.feature_value("has_fuzz_delta") == 1.0 and mv.feature_value("neg_cost_usd") == -0.5
    failing = build_fitness_report(candidate_label="b", run_id="r2", task_type="maven",
                                   t0={"mandatory_passed": False, "regressions": ["A#a", "B#b"]})
    assert failing.gates["t0"].status == "fail" and failing.t0_failures == 2
    assert build_fitness_report(candidate_label="b", run_id="r2", task_type="maven").gates["t0"].status == "inconclusive"
    md = render_fitness_md(mv)
    assert "t0: **pass**" in md and "has_fuzz_delta: 1.0" in md and "hidden" not in md.lower()


# ── 4. Probe dominance ───────────────────────────────────────────────────────────────────────


def test_dominance_unknown_is_never_a_failure_and_readings_are_per_task() -> None:
    R = frozenset({"r1", "r2"})
    a = _rep("a", probes={"r1": "passed", "r2": "passed"}, valid=R)
    b = _rep("b", probes={"r1": "passed", "r2": "failed"}, valid=R)
    out = probe_dominance_filter([a, b])
    assert out.eliminated == ("b",) and out.dominance_pairs == (("a", "b"),)
    # b's r2 result is unknown (error / not run): it could pass, so nothing is removed.
    for st in ({"r1": "passed", "r2": "error"}, {"r1": "passed", "r2": "timeout"}, {"r1": "passed"}):
        b2 = _rep("b", probes=st, valid=R)
        out = probe_dominance_filter([a, b2])
        assert out.abstained and "b" in out.incomplete
    # A candidate with no probe results at all is never removed.
    assert probe_dominance_filter([a, _rep("c", valid=R)]).abstained
    # A dominator's own unknown result blocks the decision (it might fail that reading).
    a_unknown = _rep("a", probes={"r1": "passed", "r2": "timeout"}, valid=R)
    c = _rep("c", probes={"r1": "failed", "r2": "passed"}, valid=R)
    assert probe_dominance_filter([a_unknown, c]).abstained
    # ...but not when the other candidate surely fails that reading.
    d = _rep("d", probes={"r1": "failed", "r2": "failed"}, valid=R)
    assert probe_dominance_filter([a_unknown, d]).eliminated == ("d",)
    # Alternative readings: incomparable pass sets never dominate each other.
    x = _rep("x", probes={"r1": "passed", "r2": "compile_error"}, valid=R)
    y = _rep("y", probes={"r1": "compile_error", "r2": "passed"}, valid=R)
    out = probe_dominance_filter([x, y])
    assert out.abstained and out.alternatives == (("x", "y"),)
    # Readings outside the task's validated set are ignored; inconsistent task sets abstain.
    e = _rep("e", probes={"r1": "passed", "r2": "passed", "bogus": "passed"}, valid=R)
    f = _rep("f", probes={"r1": "passed", "r2": "passed", "bogus": "failed"}, valid=R)
    assert probe_dominance_filter([e, f]).abstained
    assert probe_dominance_filter([a, _rep("g", probes={"r1": "failed"}, valid=frozenset({"r1"}))]).abstained


@needs_pilot
def test_dominance_on_recorded_probe_evaluations_and_seven_fixtures() -> None:
    probes = load_recorded_probe_results([P_V1, P_V2, P_LEAN])
    reg = build_default_registry()
    hidden_pass = {e.run_id: e.hidden_passed for e in reg.entries() if e.hidden_passed is not None}
    checked = informative = 0
    for path, tids in ((P_V2, ["gson-b8bc58254c"]), (P_V1, ["gson-56283e3343"]), (P_LEAN, ["gson-2bc8b5ea5b", "gson-c616243d1d"])):
        data = json.loads(path.read_text())["tasks"]
        for tid in tids:
            td = data[tid]
            by_lbl = {c["label"]: c for c in td["candidates"]}
            for dec in td["decisions"]:
                def lookup(lbl: str) -> dict[str, Any]:
                    arm = dec["decision"].split(":")[0] if ":" in dec["decision"] else ""
                    key = {"cand_opus": "opus:c1", "cand_sol": "sol:c1"}.get(lbl, f"{arm}:{lbl}" if f"{arm}:{lbl}" in by_lbl else lbl)
                    return by_lbl[key]
                stat = {lbl: lookup(lbl)["statuses"] for lbl in dec["eligible"]}
                dom = dominance_from_statuses(stat, probes[tid].valid_readings)
                for lbl in dom.eliminated:
                    assert hidden_pass.get(lookup(lbl)["run_id"]) is not True, (tid, dec["decision"], lbl)
                if dec.get("informative"):
                    informative += 1
                    best = max(dec["hidden"][lbl] for lbl in dec["eligible"])
                    assert set(dom.kept) & {lbl for lbl in dec["eligible"] if dec["hidden"][lbl] == best}
                    assert not any(dec["hidden"][lbl] == best for lbl in dom.eliminated)
                if tid == "gson-b8bc58254c":
                    assert dom.abstained, dec["decision"]
                    if len(dec["eligible"]) > 1 and len({tuple(sorted(s.items())) for s in stat.values()}) > 1:
                        assert dom.alternatives
                if tid == "gson-56283e3343" and dec["decision"] == "cross":
                    assert dom.eliminated == ("cand_sol",) and set(dom.kept) == {"base2", "cand_opus"}
                if tid == "gson-56283e3343" and dec["decision"] == "sol:r1":
                    assert dom.eliminated == ("c1",)
                checked += 1
            # Whole task as one pool: still never removes a hidden-passing candidate.
            stat_all = {c["label"]: c["statuses"] for c in td["candidates"] if c.get("t0")}
            dom_all = dominance_from_statuses(stat_all, probes[tid].valid_readings)
            assert not [lbl for lbl in dom_all.eliminated if hidden_pass.get(by_lbl[lbl]["run_id"]) is True]
            if tid == "gson-56283e3343":
                assert "sol:c1" in dom_all.eliminated and "opus:c1" in dom_all.kept
    assert informative == 7 and checked >= 20


# ── 6. Candidate-conditioned tests ───────────────────────────────────────────────────────────


def test_conditioned_tests_dedupe_never_drops_a_source_and_never_self_scores() -> None:
    tests = [
        ConditionedTestResult("c1", "t1", "shaX", {"c1": True, "c2": True, "c3": False}),
        ConditionedTestResult("c1", "t1b", "shaX", {"c1": True, "c2": True, "c3": False}),  # within-source duplicate
        ConditionedTestResult("c2", "t2", "shaX", {"c1": True, "c2": True, "c3": False}),  # same body from another source
        ConditionedTestResult("c3", "t3", "shaY", {"c1": False, "c2": True, "c3": True}),
    ]
    s = aggregate_conditioned_tests(["c1", "c2", "c3"], tests)
    assert set(s.source_weights) == {"c1", "c2", "c3"} and s.tests_by_source == {"c1": 1, "c2": 1, "c3": 1}
    assert s.deduplicated_test_count == 2
    # c1 is never scored on shaX (its own body, also written by c2): only c3's test counts.
    assert s.scores_by_candidate["c1"] == 0.0
    # c3 fails shaX from both c1 and c2: each source keeps its weight.
    assert s.scores_by_candidate["c3"] == 0.0 and s.scores_by_candidate["c2"] == 1.0
    assert s.advisory is True and s.loso_score_range["c2"] == 0.0
    assert set(s.loso_top_by_omitted_source) == {"c1", "c2", "c3"}


# ── 3./8. Selection ──────────────────────────────────────────────────────────────────────────


def test_select_with_fitness_decides_ties_and_falls_back() -> None:
    fv = FitnessVersion("fv", ("DEV",), None, {"has_fuzz_delta": 0.14}, {}, margin_threshold=0.05)
    # All ineligible: exact incumbent with the best T0 result, no selector.
    reps = {"base1": _rep("base1", gates={"t0": "fail"}, incumbent=True, t0_failures=3),
            "base2": _rep("base2", gates={"t0": "fail"}, incumbent=True, t0_failures=1),
            "c1": _rep("c1", gates={"t0": "fail"}, t0_failures=0)}
    sel = select_with_fitness(reps, fitness_version=fv)
    assert sel.all_ineligible and sel.fallback_label == "base2" and sel.chosen_label == "base2"
    assert any("no eligible improvement" in n for n in sel.notes) and not sel.needs_selector
    assert select_with_fitness(reps, fitness_version=fv, incumbent_labels=["c1"]).fallback_label == "c1"
    # Decisive ranking beyond ε.
    reps = {"a": _rep("a", feats={"has_fuzz_delta": 1.0}), "b": _rep("b", feats={"has_fuzz_delta": 0.0}),
            "x": _rep("x", gates={"t0": "fail"}, feats={"has_fuzz_delta": 1.0})}
    sel = select_with_fitness(reps, fitness_version=fv)
    assert sel.decided_label == "a" and sel.tie_labels == () and "x" in sel.excluded and sel.eligible == ("a", "b")
    # Within ε: the selector chooses among the tied labels.
    sel = select_with_fitness(reps, fitness_version=fv, epsilon=0.2)
    assert sel.decided_label is None and set(sel.tie_labels) == {"a", "b"} and sel.needs_selector
    # Missing feature for one candidate: never zero; fitness is uninformative and the selector decides.
    reps2 = {"a": _rep("a", feats={"has_fuzz_delta": 0.0}), "b": _rep("b", feats={"has_fuzz_delta": None})}
    sel = select_with_fitness(reps2, fitness_version=fv)
    assert sel.ranking_features == () and set(sel.tie_labels) == {"a", "b"}
    assert score_candidate_conservative(reps2["a"], fv) == 0.0 and score_candidate_conservative(reps2["b"], fv) is None
    # Probe dominance runs before the ranking and is reported as an exclusion.
    R = frozenset({"r1", "r2"})
    reps3 = {"a": _rep("a", probes={"r1": "passed", "r2": "passed"}, valid=R, feats={"has_fuzz_delta": 0.0}),
             "b": _rep("b", probes={"r1": "passed", "r2": "failed"}, valid=R, feats={"has_fuzz_delta": 1.0})}
    sel = select_with_fitness(reps3, fitness_version=fv)
    assert sel.dominance_removed == ("b",) and sel.decided_label == "a" and sel.excluded["b"].startswith("probe dominance")
    assert json.loads(json.dumps(sel.to_dict()))["decided_label"] == "a"
    # Compatibility wrapper: a zero score is a real score (leader among ties without a selector).
    ranked, used, _ = rank_candidates({"a": reps["a"], "b": reps["b"]}, fv)
    assert used == ("has_fuzz_delta",) and dict(ranked)["b"] == 0.0
    dec = select_with_fitness_v2([reps["a"], reps["b"]], fitness_version=FitnessVersion(**{**fv.__dict__, "margin_threshold": 0.5}))
    assert dec.chosen_label == "a" and not dec.used_selector_fallback


def _rv(tmp: Path, label: str, *, t0: bool | None = True, regressions: tuple[str, ...] = ()) -> RunView:
    d = tmp / "runs" / label
    d.mkdir(parents=True, exist_ok=True)
    traj = d / "trajectory.md"
    traj.write_text(f"# Trajectory {label}\nACTION edit Foo.java\n", encoding="utf-8")
    return RunView(label=label, run_id=f"t-{label}", run_dir=d, ok=True, delivered=True, harness_fingerprint="h",
                   deliverable_text=f"diff for {label}", t0_mandatory_passed=t0, t0_checks_md=f"checks {label}",
                   t0_regressions=regressions, trajectory_path=traj)


def _proposer(tmp: Path, seen: dict[str, Any], reply: str = "```choice\nA\n```\n<why>A is best.</why>") -> ScriptedProposer:
    def handler(mission: str, ctx: Path | None, label: str, role: str, harvest: str | None) -> tuple[str, None]:
        seen.setdefault("missions", []).append(mission)
        seen.setdefault("roles", []).append(role)
        seen.setdefault("files", []).append(sorted(p.relative_to(ctx).as_posix() for p in ctx.rglob("*")
                                                   if p.is_file() and "source" not in p.parts) if ctx else [])
        return reply, None

    return ScriptedProposer(handler=handler, ledger=_ledger(), audit_dir=tmp / f"audit{len(seen)}")


_LEGACY_SELECTION_KEYS = {
    "task_id", "mode", "tag", "chosen_id", "chosen_label", "chosen_run_id", "chosen_is_base", "why", "id_map",
    "pool_labels", "dropped", "filtered_by_t0", "gate_relaxed", "all_ineligible", "n_candidates", "ok", "fallback",
    "trivial", "error", "usd", "experience", "committed_at", "chosen_run_dir",
}


def test_run_selection_restrict_to_and_fitness_view(tmp_path: Path) -> None:
    pool = {lbl: _rv(tmp_path, lbl) for lbl in ("base1", "c1", "c2")}
    R = frozenset({"r1", "r2"})
    reports = {"base1": _rep("base1", probes={"r1": "failed", "r2": "passed"}, valid=R, incumbent=True),
               "c1": _rep("c1", probes={"r1": "passed", "r2": "passed"}, valid=R),
               "c2": _rep("c2", probes={"r1": "passed", "r2": "passed"}, valid=R)}
    fsel = select_with_fitness(reports, fitness_version=FitnessVersion("v", ("DEV",), None, {}, {}), incumbent_labels=["base1"])
    assert fsel.needs_selector and fsel.dominance_removed == ("base1",)
    inputs = selector_inputs(fsel, reports)
    assert inputs["restrict_to"] == ["c1", "c2"] and "r1: **pass**" in inputs["fitness_md"]["c1"]
    seen: dict[str, Any] = {}
    sel = S.run_selection(task_id="t", mode=P.MODE_ADAPTED, tag="r1", k=2, candidates=pool, task_prompt="brief", source_dir=None,
                          proposer=_proposer(tmp_path, seen), work_dir=tmp_path / "w", pool_kind="mixed", t0_evidence=True,
                          **inputs)
    files = seen["files"][0]
    assert sorted(f for f in files if f.count("/") == 1 and f.startswith("candidates/")) == ["candidates/A.md", "candidates/B.md"]
    assert sum(1 for f in files if f.endswith("/fitness.md")) == 2
    assert "checks.md, fitness.md" in seen["missions"][0] and "Choose exactly one of: A, B." in seen["missions"][0]
    assert set(sel.id_map.values()) == {"c1", "c2"} and sel.chosen_label in {"c1", "c2"}
    rec = sel.to_record()
    assert isinstance(rec, S.FitnessSelectionRecord) and rec.filtered_by_fitness == ("base1",)
    assert "fitness restricted" in rec.decision_evidence
    stored = json.loads((tmp_path / "w" / "selection" / "r1" / "selection.json").read_text())
    assert stored["filtered_by_fitness"] == ["base1"]


def test_all_ineligible_delivers_best_t0_incumbent_without_selector(tmp_path: Path) -> None:
    pool = {"base1": _rv(tmp_path, "base1", t0=False, regressions=("A#a", "B#b", "C#c")),
            "base2": _rv(tmp_path, "base2", t0=False, regressions=("A#a",)),
            "c1": _rv(tmp_path, "c1", t0=False)}
    seen: dict[str, Any] = {}
    sel = S.run_selection(task_id="t", mode=P.MODE_ADAPTED, tag="r1", k=2, candidates=pool, task_prompt="brief", source_dir=None,
                          proposer=_proposer(tmp_path, seen), work_dir=tmp_path / "w", pool_kind="mixed", t0_evidence=True)
    assert "missions" not in seen  # no selector session among failing bases
    assert sel.ok and sel.chosen_label == "base2" and sel.chosen_is_base and sel.all_ineligible
    rec = sel.to_record()
    assert isinstance(rec, S.FitnessSelectionRecord) and rec.all_ineligible is True
    assert "no eligible improvement" in rec.decision_evidence and rec.chosen_label == "base2"
    # A single failing incumbent goes through the same path; the note survives.
    sel1 = S.run_selection(task_id="t", mode=P.MODE_ADAPTED, tag="r2", k=2, candidates={"base1": pool["base1"], "c1": pool["c1"]},
                           task_prompt="brief", source_dir=None, proposer=_proposer(tmp_path, seen), work_dir=tmp_path / "w",
                           pool_kind="mixed", t0_evidence=True)
    assert sel1.chosen_label == "base1" and "no eligible improvement" in sel1.to_record().decision_evidence


def test_code_faithful_selection_unchanged_without_new_params(tmp_path: Path) -> None:
    pool = {lbl: _rv(tmp_path, lbl, t0=None) for lbl in ("inv1", "dom1")}
    kw = dict(task_id="t", mode=P.MODE_CODE_FAITHFUL, tag="seq1", k=1, candidates=pool, task_prompt="brief", source_dir=None,
              pool_kind="finals", t0_evidence=False)
    seen_a: dict[str, Any] = {}
    seen_b: dict[str, Any] = {}
    a = S.run_selection(**kw, proposer=_proposer(tmp_path, seen_a), work_dir=tmp_path / "a")
    b = S.run_selection(**kw, proposer=_proposer(tmp_path, seen_b), work_dir=tmp_path / "b", restrict_to=None, fitness_md={"inv1": "x"})
    assert seen_a["missions"] == seen_b["missions"] and seen_a["files"] == seen_b["files"]
    assert not any("fitness" in f for f in seen_b["files"][0])
    assert type(a.to_record()) is SelectionRecord and a.to_record().decision_evidence == a.why
    stored = json.loads((tmp_path / "a" / "selection" / "seq1" / "selection.json").read_text())
    assert set(stored) == _LEGACY_SELECTION_KEYS


def test_reflection_receives_outcomes_and_fitness_only_when_present(tmp_path: Path) -> None:
    pool = {lbl: _rv(tmp_path, lbl) for lbl in ("base1", "c1")}
    sel = S.Selection(task_id="t", mode=P.MODE_ADAPTED, tag="r1", chosen_label="c1", chosen_id="A", ok=True,
                      id_map={"A": "c1", "B": "base1"}, why="A is best", committed_at=1.0)
    kw = dict(task_id="t", sel=sel, candidates=pool, trees={}, base_tree={}, task_prompt="brief", source_dir=None)
    reply = "<experience>NO_ENTRY</experience>"
    seen: dict[str, Any] = {}
    S.reflect_adoption(**kw, mode=P.MODE_ADAPTED, proposer=_proposer(tmp_path, seen, reply), work_dir=tmp_path / "plain")
    plain = seen["missions"][-1]
    assert "context/outcomes/" not in plain and "fitness reports per rollout" not in plain
    S.reflect_adoption(**kw, mode=P.MODE_ADAPTED, proposer=_proposer(tmp_path, seen, reply), work_dir=tmp_path / "with",
                       outcomes_md={"c1": "fail-to-pass 3/3; no pass-to-pass regression", "base1": "fail-to-pass 0/3"},
                       fitness_md={"c1": "# Fitness report\n", "base1": "# Fitness report\n"}, outcomes_split=SplitKind.DEV)
    with_m, files = seen["missions"][-1], seen["files"][-1]
    assert "context/outcomes/<label>.md" in with_m and "fitness reports per rollout" in with_m
    assert {"outcomes/c1.md", "outcomes/base1.md", "fitness/c1.md", "fitness/base1.md"} <= set(files)
    with pytest.raises(ValueError, match="DEV"):
        S.reflect_adoption(**kw, mode=P.MODE_ADAPTED, proposer=_proposer(tmp_path, seen, reply), work_dir=tmp_path / "h",
                           outcomes_md={"c1": "x"}, outcomes_split="HOLDOUT")
    with pytest.raises(ValueError, match="held-out"):
        S.reflect_adoption(**kw, mode=P.MODE_ADAPTED, proposer=_proposer(tmp_path, seen, reply), work_dir=tmp_path / "v",
                           outcomes_md={"c1": "EVOH_TRIPWIRE_V_123"}, outcomes_split="DEV")
    uncommitted = S.Selection(**{**sel.__dict__, "committed_at": 0.0})
    with pytest.raises(ValueError, match="committed"):
        S.reflect_adoption(**{**kw, "sel": uncommitted}, mode=P.MODE_ADAPTED, proposer=_proposer(tmp_path, seen, reply),
                           work_dir=tmp_path / "u", outcomes_md={"c1": "x"}, outcomes_split="DEV")
    # Code-faithful reflection ignores both.
    n = len(seen["missions"])
    S.reflect_adoption(**kw, mode=P.MODE_CODE_FAITHFUL, proposer=_proposer(tmp_path, seen, reply), work_dir=tmp_path / "cf1")
    S.reflect_adoption(**kw, mode=P.MODE_CODE_FAITHFUL, proposer=_proposer(tmp_path, seen, reply), work_dir=tmp_path / "cf2",
                       outcomes_md={"c1": "x"}, fitness_md={"c1": "y"}, outcomes_split="DEV")
    assert seen["missions"][n] == seen["missions"][n + 1]
    assert not (tmp_path / "cf2" / "reflection" / "r1" / "outcomes").exists()


# ── 2. Fitting: incremental selection value, time order, persistence ─────────────────────────


def _entry(task: str, group: str, run: str, *, hidden: bool, fuzz: int | None = None, cov: tuple[int, int] | None = None,
           cost: float = 1.0, t0: bool = True, split: str = "DEV") -> RegistryEntry:
    sig: dict[str, Any] = {}
    if fuzz is not None:
        sig["gson_diff_fuzz"] = {"signal_kind": "gson_diff_fuzz", "status": "failed" if fuzz else "passed", "wall_s": 3.0,
                                 "findings": [{"kind": "counts", "by_category": {"value_changed": 4} if fuzz else {}, "by_op": {},
                                               "cases": 100, "compared": 100}]}
    if cov is not None:
        sig["jacoco_changed_lines"] = {"signal_kind": "jacoco_changed_lines", "status": "passed" if cov[0] == cov[1] else "failed",
                                       "wall_s": 12.0, "findings": [{"covered": cov[0], "executable": cov[1], "file": "A.java"}]}
    return RegistryEntry(canonical_key=f"synth/{task}/{run}", task_id=task, group_id=group, split=split, run_id=run,
                         primary_study="synth", t0_passed=t0, hidden_passed=hidden, f2p_fraction=1.0 if hidden else 0.0,
                         p2p_regressions=0, full_pass=t0 and hidden, cost_usd=cost, signals=sig)


def _synthetic_registry() -> tuple[list[RegistryEntry], dict[str, dict[str, Any]]]:
    entries: list[RegistryEntry] = []
    times: dict[str, dict[str, Any]] = {}
    # 8 contested tasks: one correct run with a fuzz delta, two wrong runs without; cost equal within the task.
    for i in range(8):
        tid, gid = f"task{i}", f"grp-{chr(ord('z') - i)}"  # group ids sort opposite to time
        times[tid] = {"time": 1000.0 + i, "iso": f"t{i}", "source": "synthetic"}
        cov = (4, 4) if i == 0 else (2, 4)  # coverage helps in one group only
        entries.append(_entry(tid, gid, f"{tid}-ok", hidden=True, fuzz=1, cov=cov))
        entries.append(_entry(tid, gid, f"{tid}-w1", hidden=False, fuzz=0, cov=(2, 4)))
        entries.append(_entry(tid, gid, f"{tid}-w2", hidden=False, fuzz=0, cov=(2, 4)))
    # Uncontested tasks make cost predictive across tasks (cheap tasks pass, costly ones fail) and fuzz noisier.
    for i, (hidden, cost, fuzz) in enumerate([(True, 0.1, 0), (True, 0.1, 0), (False, 5.0, 1), (False, 5.0, 1)]):
        tid = f"flat{i}"
        times[tid] = {"time": 2000.0 + i, "iso": f"f{i}", "source": "synthetic"}
        for r in range(3):
            entries.append(_entry(tid, f"grp-flat{i}", f"{tid}-r{r}", hidden=hidden, fuzz=fuzz, cov=(4, 4), cost=cost))
    return entries, times


def test_admission_requires_incremental_selection_value_not_univariate_auc() -> None:
    entries, times = _synthetic_registry()
    fv, m = fit_fitness_v2_on_registry(entries, block_id="b1", task_times=times, probe_results={}, pilot_dir=None,
                                       forward_min_train_rows=6)
    auc = m["univariate_auc_dev_secondary"]
    assert auc["neg_cost_usd"] > auc["has_fuzz_delta"] > 0.5  # cost looks better univariately...
    assert m["admission"]["admitted"] == ["has_fuzz_delta"]  # ...but only fuzz changes selections
    assert set(fv.admitted_features) == {"has_fuzz_delta"} and fv.admitted_features["has_fuzz_delta"] > 0
    first = {t["feature"]: t for t in m["admission"]["steps"][0]["trials"]}
    assert first["neg_cost_usd"]["groups_changed"] == 0 and not first["neg_cost_usd"]["passes"]
    assert first["jacoco_changed_lines"]["groups_changed"] == 1 and not first["jacoco_changed_lines"]["passes"]
    assert first["has_fuzz_delta"]["lgo_gain"] >= fv.admission_margin and first["has_fuzz_delta"]["groups_changed"] == 8
    lgo = m["leave_group_out"]
    assert lgo["mean_selection_regret_contested"] == 0.0
    assert lgo["baseline_gates_and_dominance_only"]["mean_selection_regret_contested"] == pytest.approx(2 / 3, abs=1e-3)
    assert lgo["admitted_in_folds"]["has_fuzz_delta"] == lgo["folds"]
    assert lgo["eval_wall_s"] > 0  # fuzz signals were needed for the ranking
    # Forward split runs in task-time order, not in group-id order.
    order = [g["group_id"] for g in m["forward_split"]["group_order"]]
    assert order[:8] == [f"grp-{chr(ord('z') - i)}" for i in range(8)] and order != sorted(order)
    assert m["forward_split"]["test_groups"] == order[2:]  # expanding window once 6 training rows exist
    with pytest.raises(ValueError, match="P18"):
        fit_fitness_v2_on_registry([*entries, _entry("h", "grp-h", "h1", hidden=True, split="HOLDOUT")], task_times=times,
                                   probe_results={}, pilot_dir=None)


def test_fitness_version_persists_and_round_trips(tmp_path: Path) -> None:
    entries, times = _synthetic_registry()
    fv, _ = fit_fitness_v2_on_registry(entries, block_id="b7", task_times=times, probe_results={}, pilot_dir=None,
                                       margin_threshold=0.07, admission_margin=0.03, min_informative_groups=4, forward_min_train_rows=6)
    d = json.loads(json.dumps(fv.to_dict()))
    back = FitnessVersion.from_dict(d)
    assert back.to_dict() == fv.to_dict()
    assert (back.margin_threshold, back.admission_margin, back.min_informative_groups, back.frozen_for_block) == (0.07, 0.03, 4, "b7")
    assert back.admitted_features == fv.admitted_features and back.admission_evidence
    assert FitnessVersion.load(fv.save(tmp_path / "fv.json")).to_dict() == fv.to_dict()
    legacy = FitnessVersion.from_dict({"version": "fit-v2:init", "fitted_splits": ["DEV"], "frozen_for_block": None,
                                       "admitted_features": {}, "feature_aucs_dev": {}, "min_auc_admission": 0.55})
    assert legacy.min_weight_auc == 0.55 and legacy.margin_threshold == 0.05


def test_task_time_index_orders_real_tasks_by_commit_time() -> None:
    t = task_time_index(["gson-raf-af21798436", "gson-b8bc58254c", "gson-2bc8b5ea5b", "gson-unknown-x"],
                        task_roots=[PILOT / "tasks", REPO_ROOT / "work" / "evoh-p-track" / "tasks"])
    assert t["gson-raf-af21798436"]["time"] < t["gson-b8bc58254c"]["time"] < t["gson-2bc8b5ea5b"]["time"]
    assert t["gson-b8bc58254c"]["source"] == "bundle_commit_timestamp" and t["gson-unknown-x"]["source"] == "unknown"
    order = order_groups_by_time({"grp-000": {"gson-2bc8b5ea5b"}, "grp-fff": {"gson-raf-af21798436"}, "grp-777": {"gson-unknown-x"}}, t)
    assert order == ["grp-fff", "grp-000", "grp-777"]


# ── 3./9. Metrics on real pools and the report ───────────────────────────────────────────────


@needs_pilot
def test_real_pool_metrics_false_exclusions_regret_and_recorded_fixtures() -> None:
    dev = [e for e in build_default_registry().filter(split="DEV") if e.signals]
    pools = build_selection_pools(dev, pilot_dir=PILOT)
    decisions = {p.pool_id: p for p in pools if p.source == "recorded_decision"}
    assert len(decisions) >= 20
    empty = FitnessVersion("gates-only", ("DEV",), None, {}, {})
    res = evaluate_fitness_on_pools(dev, empty, pools=pools, probe_results=load_recorded_probe_results([P_V1, P_V2, P_LEAN]))
    rows = {r["pool_id"]: r for r in res["rows"]}
    # False gate exclusions counted independently from the pool members.
    expected = sum(1 for p in pools for m in p.members if m.entry.t0_passed is False and m.entry.hidden_passed is True)
    assert expected > 0 and res["summary"]["false_gate_exclusions"] == expected
    assert res["summary"]["false_gate_exclusions_by_gate"]["probe_dominance"] == 0
    regrets = {r["regret"] for r in res["rows"]}
    assert len(regrets) > 2
    # gson-56283e3343 sol:r1: the recorded selector took the partial fix (regret 1); dominance removes it.
    r = rows["author-study-20261204T230000Z/gson-56283e3343/sol:r1"]
    assert r["decided_label"] == "base2" and r["regret"] == 0.0 and r["regret_recorded_choice"] == 1.0
    # gson-b8bc58254c cross: alternative readings, the gate abstains and the selector is modelled uniformly.
    r = rows["author-study-20261204T230000Z/gson-b8bc58254c/cross"]
    assert r["dominance_removed"] == 0 and r["decided_label"] is None and r["regret"] == pytest.approx(0.9333 / 2, abs=1e-3)
    # 2bc8b5ea5b: the incumbents failed T0 but passed the hidden tests (false exclusions, no regret).
    r = rows["author-study-lean-20261205T112951Z/gson-2bc8b5ea5b/opus:r1"]
    assert r["false_gate_exclusions_t0"] == 2 and r["regret"] == 0.0


@needs_calibration
def test_fitness_report_cli_writes_real_metrics(tmp_path: Path) -> None:
    out = tmp_path / "fitness"
    # Registry roots, task roots and manifests from the research configuration; the recorded probe evaluations explicitly.
    probes = [x for p in (P_V1, P_V2, P_LEAN) for x in ("--probe-eval", str(p))]
    assert fitness_main(["report", "--out", str(out), "--block-id", "test-block", *probes]) == 0
    report = json.loads((out / "fitness_report.json").read_text())
    m = report["metrics"]
    fv = FitnessVersion.load(out / "fitness_version.json")
    assert fv.to_dict() == report["fitness_version"] and fv.frozen_for_block == "test-block" and fv.fitted_splits == ("DEV",)
    rows = [json.loads(ln) for ln in (out / "pool_rows.jsonl").read_text().splitlines()]
    lgo_rows = [r for r in rows if r["split"] == "leave_group_out"]
    fwd_rows = [r for r in rows if r["split"] == "forward_split"]
    lgo, fwd = m["leave_group_out"], m["forward_split"]
    assert lgo["pools"] == len(lgo_rows) >= 40 and fwd["pools"] == len(fwd_rows) >= 20
    # Aggregates are computed from the per-pool rows (no constants).
    assert lgo["false_gate_exclusions"] == sum(r["false_gate_exclusions_t0"] + r["false_gate_exclusions_dominance"] for r in lgo_rows) > 0
    assert lgo["mean_selection_regret"] == pytest.approx(sum(r["regret"] for r in lgo_rows) / len(lgo_rows), abs=1e-4)
    assert len({r["regret"] for r in lgo_rows}) > 2 and len({r["selected_full_pass"] for r in lgo_rows}) > 1
    assert 0.0 < lgo["selected_full_pass_rate"] < 1.0 and lgo["dominance_removed"] > 0
    assert m["feature_presence_t0_passed"]["has_fuzz_delta"]["present"] >= 100
    assert set(m["admission"]["admitted"]) <= set(ADVISORY_FEATURES) and m["admission"]["steps"]
    assert m["gates_and_dominance_on_all_dev_pools"]["summary"]["pools"] > lgo["pools"]
    readme = (out / "README.md").read_text()
    assert "Leave-group-out (nested)" in readme and "Forward, task-time order (nested)" in readme and fv.version in readme


# ── 5. Candidate-independent tests ───────────────────────────────────────────────────────────


@pytest.mark.skipif(not TASK_56.is_dir(), reason="pilot task bundles missing")
def test_named_api_and_entry_points_on_real_gson_sources() -> None:
    def api_eps(tid: str) -> tuple[Any, list[dict[str, Any]]]:
        root = PILOT / "tasks" / tid
        api = parse_named_api((root / "brief_hard.md").read_text(), root / "workspace")
        return api, enumerate_entry_points(root / "workspace", api)

    api, eps = api_eps("gson-56283e3343")
    assert api.files == ("gson/src/main/java/com/google/gson/JsonParser.java",) and "parseString" in api.methods
    assert {e["method_name"] for e in eps} == {"parseString", "parseReader", "parse"}
    assert eps[0]["method_name"] == "parseString" and eps[0]["relation"] == "target"
    api, eps = api_eps("gson-c616243d1d")
    assert api.files == ("gson/src/main/java/com/google/gson/TypeAdapter.java",)
    assert [(e["method_name"], e["relation"]) for e in eps][:2] == [("fromJson", "overload"), ("fromJson", "overload")]
    api, eps = api_eps("gson-b8bc58254c")  # the named method does not exist yet: no entry point to reproduce through
    assert api.classes == ("JsonElement",) and api.methods == ("newJsonStringBuilder",) and eps == []


def test_class_run_statuses_keep_unknowns_apart() -> None:
    cr = ClassRun(ProbeRun("failed", "x"), ("p.K#keep_a", "p.K#keep_b", "p.K#keep_c"), ("p.K#keep_b",), {}, ("p.K#keep_c",))
    assert [cr.method_status(m) for m in ("keep_a", "keep_b", "keep_c", "keep_d")] == ["passed", "failed", "skipped", "not_run"]
    assert ClassRun(ProbeRun("timeout", "t")).method_status("keep_a") == "timeout"
    from core.fitness import normalize_probe_status

    assert [normalize_probe_status(s) for s in ("passed", "failed", "compile_error", "timeout", "error", "skipped", "not_run")] == [
        "pass", "fail", "fail", "unknown", "unknown", "unknown", "unknown"]


def test_live_writer_factory_uses_configured_roles_without_calling(tmp_path: Path) -> None:
    w = live_writers(ledger=_ledger(), audit_dir=tmp_path)
    assert w.test_writer_model.startswith("github-copilot/gpt-6-luna")
    assert w.probe_proposer.role_models["probe_writer"].canonical.startswith("github-copilot/gpt-6.1-sol")
    assert callable(w.preservation_fn) and w.preservation_fn is w.entry_point_fn


_PRESERVATION_CLASS = """package com.google.gson;

import static com.google.common.truth.Truth.assertThat;

import org.junit.Test;

public class SomethingElse {
  @Test
  public void keep_smallParsedIntegersEqual() {
    JsonElement a = JsonParser.parseString("12");
    assertThat(a).isEqualTo(JsonParser.parseString("12"));
  }

  @Test
  public void keep_differentStringsNotEqual() {
    assertThat(new JsonPrimitive("a")).isNotEqualTo(new JsonPrimitive("b"));
  }

  @Test
  public void keep_wrongClaim() {
    assertThat(JsonParser.parseString("1")).isEqualTo(JsonParser.parseString("2"));
  }
}
"""

_ENTRY_REPRO = """package com.google.gson;

import static com.google.common.truth.Truth.assertThat;

%simport org.junit.Test;

public class Whatever {
%s  @Test
  public void hiddenTest1() {
    JsonElement other = %s("9007199254740992");
    assertThat(%s("9007199254740993")).isNotEqualTo(other);
  }
}
"""
_READER_HELPER = """  private static JsonElement parseReader(String s) {
    return JsonParser.parseReader(new StringReader(s));
  }

"""

_ENTRY_NOT_REPRO = """package com.google.gson;

import static com.google.common.truth.Truth.assertThat;

import org.junit.Test;

public class Whatever {
  @Test
  public void hiddenTest1() {
    assertThat(JsonParser.parseString("1")).isEqualTo(JsonParser.parseString("1"));
  }
}
"""


@slow
@needs_pilot
def test_candidate_independent_suite_zero_spend_on_real_gson_task(tmp_path: Path) -> None:
    from core.recorded_runs import load_recorded_run
    from core.symptom_probe import ProbeSet
    from core.tasks import PreparedJavaTask

    bundle = tmp_path / "gson-56283e3343"
    bundle.mkdir()
    for f in ("task_meta.json", "brief_hard.md"):
        shutil.copy2(TASK_56 / f, bundle / f)
    shutil.copytree(TASK_56 / "workspace", bundle / "workspace", ignore=shutil.ignore_patterns("target", ".git"))
    task = PreparedJavaTask.load(bundle)
    assert not (bundle / "hidden").exists()  # the suite never needs hidden material

    recorded = ProbeSet.from_dict(json.loads((PILOT / "author-study-20261204T230000Z" / "probe_eval" / "gson-56283e3343"
                                              / "probes" / "probe_set.json").read_text()))
    r1, r2 = recorded.readings[0], recorded.readings[1]
    bogus = r1.source.replace("EvohProbe1Test", "EvohProbe3Test").replace('"9007199254740993"', '"9007199254740992"').replace(
        "isNotEqualTo", "isEqualTo")

    def probe_handler(mission: str, ctx: Path | None, label: str, role: str, harvest: str | None) -> tuple[str, dict[str, str]]:
        assert role == "probe_writer" and ctx is not None
        assert not any("hidden" in p.as_posix().lower() for p in ctx.rglob("*") if p.is_file())
        pkg_dir = "gson/src/test/java/com/google/gson"
        man = [{"class": r1.class_fqn, "path": r1.rel_path, "reading": r1.description},
               {"class": r2.class_fqn, "path": r2.rel_path, "reading": r2.description},
               {"class": "com.google.gson.EvohProbe3Test", "path": f"{pkg_dir}/EvohProbe3Test.java", "reading": "a reading that does not reproduce"}]
        return "three readings", {"probes.json": json.dumps(man), "probes/EvohProbe1Test.java": r1.source,
                                  "probes/EvohProbe2Test.java": r2.source, "probes/EvohProbe3Test.java": bogus}

    calls: list[str] = []

    def luna(system: str, user: str) -> tuple[str, float]:
        calls.append(system[:40])
        assert "hidden" not in user.lower() or "hiddenTest" in user  # the brief names the hidden test, nothing more
        if "pins the CURRENT behaviour" in system:
            return f"```java\n{_PRESERVATION_CLASS}```", 0.0
        if "JsonParser.parseString(String json)" in user:
            return f"```java\n{_ENTRY_REPRO % ('', '', 'JsonParser.parseString', 'JsonParser.parseString')}```", 0.0
        if "JsonParser.parseReader(Reader reader)" in user:
            body = _ENTRY_REPRO % ("import java.io.StringReader;\n", _READER_HELPER, "parseReader", "parseReader")
            return f"```java\n{body}```", 0.0
        return f"```java\n{_ENTRY_NOT_REPRO}```", 0.0

    writers = CandidateTestWriters(ScriptedProposer(handler=probe_handler, ledger=_ledger(), audit_dir=tmp_path / "audit"), luna, luna)
    suite = build_candidate_test_suite(task, out_dir=tmp_path / "cit", writers=writers, probe_attempts=1, max_entry_points=3, workers=3)

    by_id = {t.test_id: t for t in suite.tests}
    assert by_id[r1.reading_id].valid and by_id[r2.reading_id].valid and by_id[r1.reading_id].base_status == "failed"
    assert not by_id["a1r3"].valid  # does not reproduce on the start state
    assert by_id["keep:keep_smallParsedIntegersEqual"].valid and by_id["keep:keep_differentStringsNotEqual"].valid
    assert not by_id["keep:keep_wrongClaim"].valid  # fails on the base: dropped
    assert by_id["keep:keep_smallParsedIntegersEqual"].class_fqn == "com.google.gson.EvohKeepTest"
    assert '@Ignore("evoh mutant gate") @Test' in by_id["keep:keep_smallParsedIntegersEqual"].source
    assert [(e["method_name"], e["params"]) for e in suite.entry_points] == [
        ("parseString", "String json"), ("parse", "String json"), ("parseReader", "Reader reader")]
    eps = {t.entry_point["method_name"] + "(" + t.entry_point["params"] + ")": t for t in suite.tests if t.kind == "entry_point"}
    assert eps["parseString(String json)"].valid and eps["parseReader(Reader reader)"].valid
    assert not eps["parse(String json)"].valid  # the writer's class passes on the base: not a reproduction
    valid = suite.valid_readings()
    assert valid == frozenset({r1.reading_id, r2.reading_id, "keep:keep_smallParsedIntegersEqual",
                               "keep:keep_differentStringsNotEqual"})
    all_tests = valid | {eps["parseString(String json)"].test_id, eps["parseReader(Reader reader)"].test_id}
    assert CandidateTestSuite.load(tmp_path / "cit" / "candidate_tests.json").to_dict() == suite.to_dict()

    # Score two recorded candidates rebuilt from their patches: Opus's complete fix and Sol's partial one.
    study = PILOT / "author-study-20261204T230000Z" / "tasks" / "gson-56283e3343"
    results = {}
    for lbl, run_dir in (("opus_c1", study / "opus/h2/runs/gson-56283e3343-opus-c1"), ("sol_c1", study / "sol/h2/runs/gson-56283e3343-sol-c1")):
        ws = load_recorded_run(run_dir, label=lbl).materialize_workspace(task.workspace_dir, tmp_path / "ws" / lbl)
        assert str(ws).startswith(str(tmp_path))
        results[lbl] = suite.score(ws, task=task, workers=3)
    opus, sol = results["opus_c1"], results["sol_c1"]
    assert set(opus.readings) == set(all_tests) and not opus.unknown
    assert opus.failed == () and opus.passed == tuple(sorted(all_tests))
    assert r1.reading_id in sol.failed and r2.reading_id in sol.passed  # parsed-vs-parsed is the missed case
    assert sol.preservation_failures == ()
    reps = {lbl: build_fitness_report(candidate_label=lbl, run_id=lbl, task_id=task.task_id, task_type="maven", t0=True,
                                      candidate_tests=res) for lbl, res in results.items()}
    sel = select_with_fitness(reps, fitness_version=FitnessVersion("v", ("DEV",), None, {}, {}))
    assert sel.dominance_removed == ("sol_c1",) and sel.decided_label == "opus_c1"

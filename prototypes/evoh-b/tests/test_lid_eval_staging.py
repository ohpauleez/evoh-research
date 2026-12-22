"""Staged Stage B (operator decisions 2026-12-20; preregistration §5, §10): LID-1 gates only the similarity-based
tests, slices are decided at fixed worst-case levels (weighted Bonferroni), later analyses carry decided tests
forward, and the final weighted Holm can add rejections but never withdraw one."""
from __future__ import annotations

import json
from pathlib import Path
import random

import pytest

from core import lid_eval as LE
from core import lid_eval_analysis as A
from core import lid_probe_analysis as PA
from tests.test_lid_eval_analysis import _small_spec, _thresholds, _write_pool_manifest, e2e_probe

SELECTED_WEIGHTS = {"C1-NI": 1.0, "CG-1": 1.0, "LID-2": 6.0, "LID-3a": 1.0, "LID-3b": 1.0, "LID-4": 1.0, "LID-5": 1.0}
PROBE_TESTS = {"LID-2", "LID-5", "CG-M", "CG-M:rule", "C2-PE"}


def _prim(**ps) -> dict:
    out = {h: {"available": True, "p": 0.001, "extra_condition": True} for h in A.PRIMARY_FAMILY}
    for k, v in ps.items():
        out[k.replace("_", "-")] = {**out[k.replace("_", "-")], **(v if isinstance(v, dict) else {"p": v})}
    return out


def _spec(**over) -> dict:
    s = json.loads(json.dumps(A.DEFAULT_SPEC))
    s.update(holm_weights=dict(SELECTED_WEIGHTS), **over)
    return s


def _gk(prim: dict) -> dict:
    return A.gatekeeping(prim, 0.05, weights=SELECTED_WEIGHTS, gated=A.LID1_GATED, gate_alpha=0.005)


def test_lid1_at_0005_gates_only_the_similarity_based_tests_and_passes_its_level_to_them() -> None:
    assert A.LID1_GATED == ("C1-NI", "LID-3a", "LID-4", "LID-3b")
    closed = _gk(_prim(LID_1=0.2, LID_2=0.02, LID_5=0.007))
    d = closed["decisions"]
    assert not d["LID-1"]["holds"] and not any(d[h]["tested"] or d[h]["holds"] for h in A.LID1_GATED)
    # the ungated tests stay in weighted Holm on 0.045, the gated ones count as p = 1 with their weight kept:
    # LID-2 at 0.045 x 6/12 = 0.0225, then LID-5 and CG-1 at 0.045 x 1/6 = 0.0075
    assert d["LID-2"]["holds"] and d["LID-5"]["holds"] and d["CG-1"]["holds"]
    assert d["LID-2"]["level"] == pytest.approx(0.045 * 6 / 11) and closed["gate_alpha"] == 0.005  # after CG-1
    assert "the gate applies to LID-3a, C1-NI, LID-4, LID-3b only" in closed["procedure"] and "LID-1 at 0.005" in closed["procedure"]
    assert not _gk(_prim(LID_1=0.2, LID_2=0.023, LID_5=0.9, CG_1=0.9))["decisions"]["LID-2"]["reject"]  # > 0.0225
    assert _gk(_prim(LID_1=0.2, LID_2=0.026))["decisions"]["LID-2"]["reject"]  # after LID-5, CG-1: 0.045 x 6/10 = 0.027
    assert not _gk(_prim(LID_1=0.2, LID_2=0.028))["decisions"]["LID-2"]["reject"]
    # LID-1 itself at 0.005 (and AUC >= 0.6)
    assert not _gk(_prim(LID_1=0.006))["decisions"]["LID-1"]["holds"] and _gk(_prim(LID_1=0.004))["decisions"]["LID-1"]["holds"]
    # when LID-1 holds, each gated test gains 0.00125: 0.00375 + 0.00125 = 0.005 at the first step; ungated tests gain nothing
    rest = {h: 0.9 for h in ("LID_2", "LID_3a", "LID_4", "LID_5", "LID_3b", "CG_1")}
    gained = _gk(_prim(LID_1=0.001, C1_NI=0.0045, **rest))["decisions"]
    assert gained["C1-NI"]["holds"] and gained["C1-NI"]["level"] == pytest.approx(0.005)
    assert not _gk(_prim(LID_1=0.2, C1_NI=0.0045, **rest))["decisions"]["C1-NI"]["tested"]
    auc_fails = _gk(_prim(LID_1={"p": 0.001, "extra_condition": False}, C1_NI=0.0001, **rest))["decisions"]
    assert auc_fails["LID-1"]["reject"] and not auc_fails["C1-NI"]["tested"]  # rejected without AUC >= 0.6: nothing passes on
    ungated = _gk(_prim(LID_1=0.001, LID_5=0.0045, **{k: v for k, v in rest.items() if k != "LID_5"}, C1_NI=0.9))["decisions"]
    assert not ungated["LID-5"]["reject"] and ungated["LID-5"]["level"] == pytest.approx(0.00375)
    opened = _gk(_prim())["decisions"]
    assert all(opened[h]["tested"] and opened[h]["holds"] for h in A.PRIMARY_FAMILY)
    # without `gate_alpha` and `gated` the original serial gatekeeping is unchanged
    assert not any(A.gatekeeping(_prim(LID_1=0.2), 0.05)["decisions"][h]["tested"] for h in A.PRIMARY_HOLM)


FALSE = 0.00002  # a strongly false null


def _fwer(nulls: set[str], rng: random.Random, n: int = 4000) -> float:
    bad = 0
    for _ in range(n):
        prim = {h: {"available": True, "extra_condition": True, "p": rng.random() if h in nulls else rng.random() * FALSE}
                for h in A.PRIMARY_FAMILY}
        d = _gk(prim)["decisions"]
        bad += any(d[h]["holds"] for h in nulls)
    return bad / n


@pytest.mark.parametrize("nulls", [
    set(A.PRIMARY_FAMILY),                                     # global null
    {"LID-1", "LID-2", "LID-5", "CG-1"},                       # LID-1 true, the ungated tests true, the gated false
    {"LID-1", "C1-NI", "LID-3a", "LID-4", "LID-3b"},           # LID-1 true, the gated tests true
    {"LID-1", "LID-2"},                                        # LID-1 and LID-2 true (the case that broke before)
    {"C1-NI", "LID-3a", "LID-4", "LID-3b"},                    # LID-1 false: the gated tests receive its share
    {"LID-3b"},                                                # one gated null after every other rejection
    set(A.PRIMARY_HOLM),                                       # LID-1 false, the seven true
])
def test_graphical_gate_controls_the_fwer_over_all_eight(nulls: set[str]) -> None:
    rate = _fwer(nulls, random.Random(sum(map(ord, "".join(sorted(nulls))))))
    assert rate <= 0.05 + 0.01, (sorted(nulls), rate)


def test_slice_carry_forward_keeps_the_fwer_over_all_eight() -> None:
    """Slice 1 decides the probe tests at fixed levels; the final procedure runs on every p-value and keeps the
    slice's rejections (`carry_forward_holds`). Union of both: FWER <= alpha (global null; LID-1 and LID-2 null)."""
    spec = _spec()
    done = {h for h, v in A.TEST_INPUTS.items() if set(v) <= {"probe"}}
    assert done == PROBE_TESTS
    for nulls, seed in ((set(A.PRIMARY_FAMILY) | set(A.SECONDARY_FAMILY), 1), ({"LID-1", "LID-2", "LID-5"}, 2)):
        rng, n, bad = random.Random(seed), 4000, 0
        for _ in range(n):
            ps = {h: round(rng.random() if h in nulls else rng.random() * FALSE, 6) for h in (*A.PRIMARY_FAMILY, *A.SECONDARY_FAMILY)}
            prim1 = {h: ({"available": True, "p": ps[h]} if h in done else {"not_yet_run": True}) for h in A.PRIMARY_FAMILY}
            sec1 = {h: ({"available": True, "p": ps[h]} if h in done else {"not_yet_run": True}) for h in A.SECONDARY_FAMILY}
            gk1, hs1, _ = A.slice_decisions(prim1, sec1, spec, {"probe"}, {})
            carried = {h: {"decision": (gk1["decisions"].get(h) or hs1[h]), "source": {"path": "s1"}} for h in done}
            gk = _gk({h: {"available": True, "extra_condition": True, "p": ps[h]} for h in A.PRIMARY_FAMILY})
            hs = A.holm({h: ps[h] for h in A.SECONDARY_FAMILY})
            A.carry_forward_holds(gk, hs, carried)
            bad += any(gk["decisions"][h]["holds"] for h in nulls if h in gk["decisions"])
            assert all(gk["decisions"][h]["holds"] or not gk1["decisions"][h]["holds"] for h in A.PRIMARY_FAMILY)
        assert bad / n <= 0.05 + 0.01, (sorted(nulls), bad / n)


def test_slice_levels_are_the_weighted_bonferroni_levels_of_the_selected_design() -> None:
    lv = A.slice_levels(_spec())
    assert lv["LID-1"] == 0.005 and lv["LID-2"] == pytest.approx(0.0225)
    assert all(lv[h] == pytest.approx(0.00375) for h in A.PRIMARY_HOLM if h != "LID-2")
    assert all(lv[h] == pytest.approx(0.05 / 11) for h in A.SECONDARY_FAMILY)
    assert sum(lv[h] for h in A.PRIMARY_FAMILY) == pytest.approx(0.05)  # the eight primary tests spend alpha exactly
    assert A.slice_levels(json.loads(json.dumps(A.DEFAULT_SPEC)))["LID-2"] == pytest.approx(0.045 / 7)  # equal weights


def test_final_procedure_never_withdraws_a_slice_rejection() -> None:
    rng = random.Random(7)
    spec = _spec()
    for _ in range(1500):
        prim = {h: {"available": True, "extra_condition": rng.random() > 0.1, "p": round(rng.random() ** 3 * 0.05, 6)}
                for h in A.PRIMARY_FAMILY}
        sec = {h: {"available": True, "p": round(rng.random() ** 3 * 0.05, 6)} for h in A.SECONDARY_FAMILY}
        complete = {g for v in A.TEST_INPUTS.values() for g in v}
        gk_s, hs_s, _ = A.slice_decisions(prim, sec, spec, complete, {})
        gk_f = _gk(prim)
        hs_f = A.holm({h: sec[h]["p"] for h in A.SECONDARY_FAMILY})
        for h in A.PRIMARY_FAMILY:
            assert not gk_s["decisions"][h]["holds"] or gk_f["decisions"][h]["holds"], h
        for h in A.SECONDARY_FAMILY:
            assert not hs_s[h]["reject"] or hs_f[h]["reject"], h


def _confirmatory_probe_setup(tmp_path: Path):
    probe, labels = e2e_probe(random.Random(31), purpose_dev="confirmatory", purpose_pilot="confirmatory",
                              panel="confirmatory", eval_id="stageb-s1-probe")
    dev = sorted({r["task_id"] for r in probe if r["split"] == "DEV"})
    sp = _small_spec(tmp_path, holm_weights=dict(SELECTED_WEIGHTS),
                     inputs={"confirmatory_eval_ids": ["stageb-conf-eval"], "dev_reference_tasks": dev,
                             "confirmatory_probe_ids": ["stageb-s1-probe", "stageb-conf-probe-public"],
                             "arms": list(A.DECLARED_ARMS),
                             "pool_manifests": [_write_pool_manifest(tmp_path / "pool-manifest.json", probe)]})
    thr = _thresholds(tmp_path)
    freeze = tmp_path / "freeze.json"
    A.write_freeze(freeze, spec_path=sp, thresholds_path=thr)
    frozen = A.analysis_code_sha256(spec_path=sp, thresholds_path=thr)
    labels = PA.Labels(checks=labels.checks, decompositions=labels.decompositions,
                       meta=[{"labeller_sha256": frozen, "confirmatory": True}])
    return probe, labels, sp, thr, freeze


def test_slice_mode_on_a_probe_only_slice_decides_the_probe_tests_at_fixed_levels(tmp_path: Path) -> None:
    probe, labels, sp, thr, freeze = _confirmatory_probe_setup(tmp_path)
    kw = dict(confirmatory=True, spec_path=sp, thresholds_path=thr, freeze_path=freeze, runs=[], probe_rows=probe,
              labels=labels, bayes=False, slice_mode=True, slice_name="stageb-slice-1")
    res = A.analyze([], [], tmp_path / "s1", complete={"probe"}, **kw)
    st = res["slice"]["status"]
    assert {h for h, s in st.items() if s == A.SLICE_DECIDED} == PROBE_TESTS
    assert all(s == A.SLICE_NOT_RUN for h, s in st.items() if h not in PROBE_TESTS)
    assert res["slice"]["complete_inputs"] == ["probe"] and res["slice"]["name"] == "stageb-slice-1"
    d, hs = res["gatekeeping"]["decisions"], res["holm_secondary"]
    assert d["LID-2"]["level"] == pytest.approx(0.0225) and d["LID-5"]["level"] == pytest.approx(0.00375)
    assert hs["CG-M"]["level"] == pytest.approx(0.05 / 11) and d["LID-1"]["level"] == 0.005
    for h in ("LID-2", "LID-5"):
        r = res["primary"][h]
        assert r["available"] and d[h]["p"] == round(r["p"], 6)
        assert d[h]["reject"] == (r["p"] <= d[h]["level"]) and d[h]["holds"] == (d[h]["reject"] and r.get("extra_condition", True))
    for h in ("LID-1", "C1-NI", "LID-3a", "LID-4", "LID-3b", "CG-1"):
        assert res["primary"][h]["not_yet_run"] and not d[h]["tested"] and d[h]["slice_status"] == A.SLICE_NOT_RUN
    assert res["secondary"]["C2-E"]["not_yet_run"] and hs["CAUS-2"]["slice_status"] == A.SLICE_NOT_RUN
    assert res["lid_verdict"]["verdict"].startswith("deferred (slice analysis)")
    report = (tmp_path / "s1" / "report.md").read_text()
    assert "**Slice analysis** stageb-slice-1" in report and "not yet run" in report and "at fixed level 0.0225" in report
    # nothing is complete: nothing is decided
    none = A.analyze([], [], tmp_path / "s0", complete=set(), **kw)
    assert set(none["slice"]["status"].values()) == {A.SLICE_NOT_RUN}
    # confirmatory mode reads completeness from the runners' records only
    with pytest.raises(A.InputRefused, match="no override"):
        A.analyze([], [], tmp_path / "sx", **{**kw, "runs": None, "probe_rows": None}, complete={"probe"})
    # from the records: no probe directory, so the probe is not complete
    assert A.inputs_complete([], [], [], [], probe, A.load_spec(sp)) == set()


def test_completeness_is_read_per_evaluation_from_the_runners_records(tmp_path: Path) -> None:
    def rec(d: Path, name: str, eval_id: str, status: str) -> Path:
        d.mkdir()
        (d / name).write_text(json.dumps({"eval_id": eval_id, "status": status}))
        return d

    s = A.load_spec(None)
    hidden = rec(tmp_path / "probe", "probe.json", "stageb-s1-probe", "complete")
    public = rec(tmp_path / "public", "probe.json", "stageb-conf-probe-public", "incomplete")
    rows = [{"eval_id": "stageb-s1-probe", "input_source": "hidden_log"},
            {"eval_id": "stageb-conf-probe-public", "input_source": "public_probe"}]
    assert A.inputs_complete([], [hidden, public], [], [], rows, s) == {"probe"}  # the realism probe does not hold it back
    unfinished = rec(tmp_path / "probe2", "probe.json", "stageb-s1-probe", "incomplete")
    assert A.inputs_complete([], [unfinished], [], [], rows[:1], s) == set()
    ev = rec(tmp_path / "eval", "eval.json", "stageb-conf-eval", "complete")
    st = rec(tmp_path / "streams-eval", "eval.json", "stageb-conf-eval-streams", "incomplete")
    runs = [{"eval_id": "stageb-conf-eval", "arm": a} for a in A.SIMILARITY_ARMS] + [{"eval_id": "stageb-conf-eval-streams", "arm": "s1"}]
    got = A.inputs_complete([ev, st], [], [], runs, [], s)
    assert got == {f"eval:{a}" for a in A.SIMILARITY_ARMS}
    assert set(A.TEST_INPUTS["LID-1"]) <= got and not set(A.TEST_INPUTS["RET-1:s1"]) <= got


def test_slices_carry_decided_tests_forward_and_the_final_analysis_keeps_them(tmp_path: Path) -> None:
    probe, labels, sp, thr, freeze = _confirmatory_probe_setup(tmp_path)
    kw = dict(confirmatory=True, spec_path=sp, thresholds_path=thr, freeze_path=freeze, runs=[], probe_rows=probe,
              labels=labels, bayes=False)
    s1 = A.analyze([], [], tmp_path / "s1", slice_mode=True, complete={"probe"}, **kw)
    prior = tmp_path / "s1" / "results.json"
    rec1 = json.loads(prior.read_text())
    s2 = A.analyze([], [], tmp_path / "s2", slice_mode=True, complete={"probe"}, prior_slices=[prior], **kw)
    for h in PROBE_TESTS:
        assert s2["slice"]["status"][h] == A.SLICE_CARRIED
        entry = s2["primary"].get(h) or s2["secondary"][h]
        assert entry["carried_forward_from"]["path"] == str(prior)
        assert entry["p"] == (rec1["primary"].get(h) or rec1["secondary"][h])["p"]
        dec = s1["gatekeeping"]["decisions"].get(h) or s1["holm_secondary"][h]
        assert dec["p"] == entry["p"]  # the slice decided on the recorded p-value
    # carried transitively: slice 3 reads only slice 2's record
    s3 = A.analyze([], [], tmp_path / "s3", slice_mode=True, complete=set(), prior_slices=[tmp_path / "s2" / "results.json"], **kw)
    assert all(s3["slice"]["status"][h] == A.SLICE_CARRIED for h in PROBE_TESTS)
    assert (s3["primary"]["LID-2"]["carried_forward_from"]["path"]) == str(prior)
    final = A.analyze([], [], tmp_path / "final", prior_slices=[prior], **kw)
    assert final["slice"] is None and final["primary"]["LID-2"]["p"] == rec1["primary"]["LID-2"]["p"]
    assert final["gatekeeping"]["decisions"]["LID-2"]["carried_forward_from"]["path"] == str(prior)
    # a non-slice record, a record of other code, and one test decided twice with different p-values are refused
    with pytest.raises(A.InputRefused, match="not a slice analysis"):
        A.analyze([], [], tmp_path / "bad", prior_slices=[tmp_path / "final" / "results.json"], **kw)
    other = json.loads(prior.read_text())
    other["analysis_code_sha256"] = "0" * 64
    (tmp_path / "other.json").write_text(json.dumps(other))
    with pytest.raises(A.InputRefused, match="frozen code"):
        A.load_prior_slices([tmp_path / "other.json"], code_hash=final["analysis_code_sha256"], confirmatory=True)
    twice = json.loads(prior.read_text())
    twice["primary"]["LID-2"]["p"] = 0.5
    (tmp_path / "twice.json").write_text(json.dumps(twice))
    with pytest.raises(A.InputRefused, match="two slices"):
        A.load_prior_slices([prior, tmp_path / "twice.json"], code_hash=final["analysis_code_sha256"], confirmatory=True)


def test_carry_forward_makes_a_slice_rejection_structural() -> None:
    gk = A.gatekeeping(_prim(LID_2=0.9), 0.05, weights=SELECTED_WEIGHTS, gated=A.LID1_GATED)
    hs = A.holm({h: 0.9 for h in A.SECONDARY_FAMILY})
    carried = {"LID-2": {"decision": {"holds": True, "reject": True}, "source": {"path": "s1"}},
               "CG-M": {"decision": {"reject": True}, "source": {"path": "s1"}}}
    A.carry_forward_holds(gk, hs, carried)
    assert gk["decisions"]["LID-2"]["holds"] and gk["decisions"]["LID-2"]["held_at_slice_level"] and hs["CG-M"]["reject"]


def test_verdict_without_lid1_still_states_condition_2() -> None:
    def lid2(**extra):
        return {"LID-2": {"families": {"micro": {"p": 0.001}, "semantic": {"p": 0.001}}, **extra}}

    no_gate = {"alpha": 0.05, "decisions": {h: {"holds": h in {"LID-2", "LID-5", "CG-1"}} for h in A.PRIMARY_FAMILY}}
    v = A.lid_verdict(lid2(), no_gate, secondary={"CG-M": {}}, holm_secondary={"CG-M": {"reject": True}})
    assert v["verdict"].startswith("not tested: LID-1") and v["verdict"].endswith("Condition 2: holds")
    assert v["condition_2"] == "holds" and not v["condition_1"] and v["composition_claims"]["mechanism_level_secondary"]
    assert any(n.endswith("not tested (LID-1 gate)") for n in v["notes"])
    low = A.lid_verdict(lid2(families={"micro": {"p": 0.9, "materially_lower": True}, "semantic": {"p": 0.001}}), no_gate)
    assert low["verdict"].startswith("falsified: sub-calls are less reliable") and "LID-1 does not hold" in low["verdict"]
    strata = A.lid_verdict(lid2(materially_lower_strata={"micro:composites": True}), no_gate)
    assert strata["verdict"].startswith("falsified for composition") and not strata["composition_claims"]["mechanism_level_secondary"]


def test_freeze_dry_run_writes_nothing_and_reports_the_checks(tmp_path: Path) -> None:
    sp, thr = _small_spec(tmp_path, holm_weights=dict(SELECTED_WEIGHTS)), _thresholds(tmp_path)
    out = A.write_freeze(tmp_path / "freeze.json", spec_path=sp, thresholds_path=thr, dry_run=True)
    assert not (tmp_path / "freeze.json").exists() and out["dry_run"]
    assert out["analysis_code_sha256"] == A.analysis_code_sha256(spec_path=sp, thresholds_path=thr)
    c = out["checks"]
    assert not c["ok"] and not c["thresholds_final"] and not c["confirmatory_eval_ids"]  # provisional, undeclared
    assert c["slice_levels"]["LID-2"] == 0.0225 and c["slice_levels"]["LID-1"] == 0.005 and c["lid1_gates"] == list(A.LID1_GATED)


def test_protocol_spec_declares_the_staged_stage_b_inputs() -> None:
    s = A.load_spec(A.SPEC_PATH)
    assert s["holm_weights"] == SELECTED_WEIGHTS and s["lid2"]["extra_heldout_panels"] == ["probe_only"]
    assert s["verdict_scope"] == "seed programs plus hooks"
    assert s["inputs"]["confirmatory_probe_ids"][0] == "stageb-s1-probe"
    assert "stageb-conf-eval" in s["inputs"]["confirmatory_eval_ids"]
    ref = sorted(x.strip() for x in (A.PROTOCOL_DIR.parent / "evals" / "a4-reference-tasks.txt").read_text().splitlines()
                 if x.strip() and not x.startswith("#"))
    assert s["inputs"]["dev_reference_tasks"] == ref and len(ref) == 60
    assert s["staging"] == A.DEFAULT_SPEC["staging"]
    th = LE.load_thresholds(LE.THRESHOLDS_PATH)
    assert th["provisional"] is False and th["primary_representation"] == "prefix_abstract" and th["prefix_k"] == 11
    assert A.freeze_checks()["ok"]

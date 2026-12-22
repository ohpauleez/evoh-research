"""Pilot B (2026-12-19): custody of the pilot-development DEV composites (`cg_role: pilot_development`: labelled in
pilot mode, never in a confirmatory analysis) and the content-free pilot-B analysis script
(`work/evoh-b/lid-eval/pilot-b/analyze_pilot_b.py`) on SYNTHETIC directories with known values."""
from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import shutil

import pytest

from core import frozen_eval as FE
from core import lid_eval as LE
from core import lid_eval_analysis as A
from core import lid_label as L
from core import lid_probe_analysis as PA
from core import harness_tree as HT
from core import programs as P
from tests.test_lid_eval_label import PLUS_FIX, TIMES_FIX, _probe, _probe_dir, _triage_private, write_bundle, write_composite

SCRIPT = A.PROTOCOL_DIR.parent / "pilot-b" / "analyze_pilot_b.py"
SECRET = "com.secret.Klass#leakyMethod"


def _script():
    spec = importlib.util.spec_from_file_location("analyze_pilot_b", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


# --------------------------------------------------------------------------------------------------
# 1. Custody: pilot-development DEV composites
# --------------------------------------------------------------------------------------------------


def test_the_labeller_mirrors_the_runners_pilot_development_rule() -> None:
    assert (L.PILOT_DEVELOPMENT, L.PILOT_DEVELOPMENT_PURPOSES) == (FE.PILOT_DEVELOPMENT, FE.PILOT_DEVELOPMENT_PURPOSES)
    assert A.EXCLUDED_CG_ROLES == (FE.PILOT_DEVELOPMENT,)
    assert L.UNSEEN_COMBINATION == A.PROTECTED_CG_ROLE == FE.UNSEEN_COMBINATION


def test_pilot_development_composites_are_labelled_under_purpose_pilot_and_otherwise_protected() -> None:
    # the runner's row of a pilot-development triple (`frozen_eval`: not evaluation-only, both markers)
    row = {"split": "DEV", "kind": "composite3", "cg_role": "pilot_development", "pilot_development": True, "purpose": "pilot",
           "evaluation_only": False}
    assert L.protection(row) is None and L.is_pilot_development(row)
    assert L.protection(dict(row, purpose="reference")) is None and L.protection(row, {"pilot_development"}) is None
    # strict booleans: `pilot_development` must be true and `evaluation_only` not true
    assert L.protection(dict(row, evaluation_only=True)) == "an evaluation-only DEV task"
    for flag in (None, 1, "true"):
        assert L.protection(dict(row, pilot_development=flag)) is not None
    assert L.protection({k: v for k, v in row.items() if k != "pilot_development"}) is not None
    # the analysis's routing decides: a task it gives `unseen_combination` is protected whatever the row claims
    assert L.protection(row, {"unseen_combination"}) == "an evaluation-only DEV task"
    assert L.protection(row, {"pilot_development", "unseen_combination"}) is not None  # disagreeing manifests: closed
    for purpose in ("checkpoint", "confirmatory", None):  # the runner never runs them under these purposes
        assert L.protection(dict(row, purpose=purpose)) == "an evaluation-only DEV task"
    assert L.protection(dict(row, confirmatory=True)) is not None
    assert L.protection(dict(row, pilot_development=False)) is not None  # contradictory markers fail closed
    assert L.protection(dict(row, cg_role="unseen_combination", pilot_development=False)) is not None  # the 12 protected
    assert L.protection({k: v for k, v in row.items() if k != "cg_role"}) is not None  # the role opens, the flag alone not
    assert L.is_pilot_development({k: v for k, v in row.items() if k != "cg_role"})  # but either marker excludes
    assert L.protection(dict(row, split="PROSPECTIVE", panel="confirmatory")) is not None  # the role opens no held-out task
    assert L.protection(dict(row, split="HOLDOUT")) is not None


def test_the_labeller_labels_them_in_pilot_mode_and_never_in_a_confirmatory_run(tmp_path: Path) -> None:
    roots = tmp_path / "tasks"
    roots.mkdir()
    write_composite(roots, "gson-composed-pd1", {"gson-fault-a": (PLUS_FIX, "plus", ("com.x.FooTest#testPlus",)),
                                                 "gson-fault-b": (TIMES_FIX, "times", ("com.x.FooTest#testTimes",))})
    write_bundle(roots, "gson-fault-d1", PLUS_FIX)
    priv = _triage_private([("com.x.FooTest#testPlus", "Foo.plus", "Foo.plus"), ("com.x.FooTest#testTimes", "Foo.times", "Util.g")])
    pd = dict(_probe("gson-composed-pd1", kind="composite2", constituents=["gson-fault-a", "gson-fault-b"], purpose="pilot"),
              cg_role="pilot_development", pilot_development=True, evaluation_only=False)
    d = _probe_dir(tmp_path, [(pd, priv)], name="pilot")
    res = L.label(probe_dirs=[d], task_roots=[roots], out=tmp_path / "l.jsonl")  # refused before this change
    labels = PA.load_labels([tmp_path / "l.jsonl"])
    assert res["skipped"] == {} and len(labels.decompositions) == 1
    assert {v["constituent"] for v in labels.checks.values()} == {0, 1}
    ref = _probe_dir(tmp_path, [(dict(pd, purpose="reference"), priv)], name="reference")
    assert L.label(probe_dirs=[ref], task_roots=[roots], out=tmp_path / "r.jsonl")["skipped"] == {}
    for purpose in ("checkpoint", "confirmatory"):  # any other purpose: protected as before
        bad = _probe_dir(tmp_path, [(dict(pd, purpose=purpose), priv)], name=f"bad-{purpose}")
        with pytest.raises(L.LabelRefused, match="opens only after the analysis freeze"):
            L.label(probe_dirs=[bad], task_roots=[roots], out=tmp_path / f"{purpose}.jsonl")
    # a confirmatory labelling run skips them, whatever their purpose
    freeze = tmp_path / "freeze.json"
    freeze.write_text(json.dumps({"analysis_code_sha256": A.analysis_code_sha256()}))
    conf = _probe_dir(tmp_path, [(dict(pd, purpose="confirmatory"), priv),
                                 (_probe("gson-fault-d1", purpose="confirmatory", split="PROSPECTIVE", panel="confirmatory"), priv)],
                      name="conf")
    write_bundle(roots, "gson-fault-d1-copy", PLUS_FIX)
    out = L.label(probe_dirs=[conf], task_roots=[roots], out=tmp_path / "c.jsonl", confirmatory=True, freeze_path=freeze)
    assert out["skipped"] == {"cg_role:pilot_development": 1}
    assert "gson-composed-pd1" not in (tmp_path / "c.jsonl").read_text()


def test_no_analysis_ever_includes_a_pilot_development_composite() -> None:
    """Explicit exclusion by `cg_role`, in both modes and whatever the purpose: a confirmatory-purpose row of a
    pilot-development composite from a declared evaluation is dropped before anything else (it was kept before)."""
    spec = A.load_spec(None)
    assert "pilot_development" in spec["excluded_cg_roles"] and A.EXCLUDED_CG_ROLES == ("pilot_development",)
    base = {"schema": LE.RUN_SCHEMA, "eval_id": "e-conf", "arm": "h0p", "status": "completed", "full_pass": True,
            "split": "DEV", "kind": "composite3", "constituents": ["gson-fault-a", "gson-fault-b", "gson-fault-c"]}
    pd = LE.normalize_run({**base, "unit_key": "pd|h0p|r1", "task_id": "gson-composed-pd1", "cg_role": "pilot_development",
                           "purpose": "confirmatory"})
    dev = LE.normalize_run({**base, "unit_key": "dv|h0p|r1", "task_id": "gson-composed-dv1", "purpose": "confirmatory"})
    sp = {**spec, "inputs": {**spec["inputs"], "confirmatory_eval_ids": ["e-conf"], "dev_reference_tasks": ["gson-fault-a"],
                             "confirmatory_probe_ids": ["e-conf"]}}
    kept, dropped = A.select_runs([pd, dev], confirmatory=True, spec=sp)
    assert [r["task_id"] for r in kept] == ["gson-composed-dv1"] and dropped == {"cg_role:pilot_development": 1}
    kept, dropped = A.select_runs([dict(pd, purpose="pilot")], confirmatory=False, spec=sp)
    assert kept == [] and dropped == {"cg_role:pilot_development": 1}
    # a spec cannot readmit them
    assert A.select_runs([pd], confirmatory=True, spec={**sp, "excluded_cg_roles": []})[0] == []
    # the runner's other marker alone excludes too
    flag = LE.normalize_run({**base, "unit_key": "pf|h0p|r1", "task_id": "gson-composed-pf1", "pilot_development": True,
                             "purpose": "confirmatory"})
    assert A.select_runs([flag], confirmatory=True, spec=sp) == ([], {"cg_role:pilot_development": 1})
    prow = PA.normalize_probe({"schema": PA.PROBE_SCHEMA, "eval_id": "e-conf", "unit_key": "u", "task_id": "gson-composed-pd1",
                               "split": "DEV", "kind": "composite3", "constituents": base["constituents"], "program": "triage_build_log",
                               "status": "completed", "purpose": "confirmatory", "cg_role": "pilot_development"})
    for confirmatory in (True, False):
        kept, dropped = A.select_probe_rows([prow], confirmatory=confirmatory, spec=sp)
        assert kept == [] and dropped == {"cg_role:pilot_development": 1}


# --------------------------------------------------------------------------------------------------
# 2. The pilot-B analysis script
# --------------------------------------------------------------------------------------------------

T1, T2, PAIR, RC, HF, HR = ("gson-composed-t1", "gson-composed-t2", "gson-composed-p1", "gson-2bc8b5ea5b",
                            "gson-fault-hh1", "gson-raf-hh2")
CONS = {T1: ["gson-fault-h1", "gson-fault-e1", "gson-fault-e2"], T2: ["gson-fault-e3", "gson-fault-e4", "gson-fault-e5"],
        PAIR: ["gson-fault-ps1", "gson-fault-ps2"]}
PASSES = {  # task -> arm -> full pass per replicate
    T1: {"h0p": [1, 0], "h0": [0, 0], "h0p-nohooks": [0], "stock": [0]},
    T2: {"h0p": [1, 1], "h0": [1, 1], "h0p-nohooks": [1], "stock": [1]},
    PAIR: {"h0p": [1, 1], "h0": [0, 1], "h0p-nohooks": [1], "stock": [0]},
    RC: {"h0p": [0, 0], "h0": [0, 0], "h0p-nohooks": [0], "stock": [0]},
    HF: {"h0p": [1, 0], "h0": [0, 0], "h0p-nohooks": [0], "stock": [0]},
    HR: {"h0p": [0, 0], "h0": [0, 0], "h0p-nohooks": [0], "stock": [0]},
}


def _run(task: str, arm: str, rep: int, ok: int, *, eval_id: str, **extra) -> dict:
    split = "PROSPECTIVE" if task == PAIR or task.startswith("gson-fault-ps") else "DEV"
    cons = CONS.get(task, [])
    kind = "single" if not cons else f"composite{len(cons)}"
    row = {"schema": LE.RUN_SCHEMA, "eval_id": eval_id, "unit_key": f"{task}|{arm}|r{rep}", "task_id": task, "arm": arm,
           "replicate": rep, "split": split, "panel": "pilot" if split == "PROSPECTIVE" else None, "kind": kind,
           "constituents": cons, "group_id": f"g-{task}", "status": "completed", "full_pass": bool(ok),
           "graded_outcome": float(ok), "purpose": "pilot", "wall_s": 200.0 if arm == "h0p" else 100.0,
           "cost_usd": 0.03 if arm == "h0p" else 0.02, "started_at": "2026-12-19T10:00:00+00:00",
           "finished_at": "2026-12-19T10:05:00+00:00", "program_calls": []}
    if kind == "composite3":
        row["cg_role"] = "pilot_development"
    if arm == "h0p":
        row["program_calls"] = [{"program": "triage_build_log", "invoked_by": "executor", "accepted": True, "subcalls_dispatched": 2,
                                 "subcalls_answered": 2, "subcall_checks": [
                                     {"sub_call": i, "oracle_kind": "build_failure_category", "oracle_passed": True, "linked": True}
                                     for i in range(2)]},
                                {"program": "triage_build_log", "invoked_by": "hook:triage_on_test_failure", "accepted": True,
                                 "subcalls_dispatched": 1, "subcalls_answered": 1, "subcall_checks": [
                                     {"sub_call": 0, "oracle_kind": "build_failure_category", "oracle_passed": True, "linked": True}]}]
    row.update(extra)
    return row


def _write(d: Path, name: str, rows: list[dict]) -> Path:
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_text("".join(json.dumps(r) + "\n" for r in rows))
    return d


def _stream(d: Path, task: str, *, changed: bool, old_seed: bool = False) -> Path:
    """A one-task stream. Its start tree is the current seed, or (`old_seed`, like S1) an older seed whose triage
    program differs and which carries no hooks policy: the base-selected task of the first block runs it."""
    seed = {k: v for k, v in P.seed_program_tree().items()}
    if old_seed:
        seed = {k: (v + "\n# OLDER_SEED_TEXT\n" if k.endswith("triage_build_log/program.py") else v) for k, v in seed.items()
                if not k.startswith("policies/")}
    tree = dict(seed)
    if changed:  # an editor rewrote one seed program and wrote a new one (their texts never reach the report)
        key = next(k for k in tree if k.endswith("triage_build_log/program.py"))
        tree[key] = tree[key] + "\n# SECRET_PROGRAM_TEXT\n"
        tree["programs/new_prog/program.py"] = "SECRET_PROGRAM_TEXT = 1\n"
    nohooks = {k: v for k, v in tree.items() if not k.startswith("policies/")}
    staging = d / "blocks" / "block-000" / "staging"
    staging.mkdir(parents=True)
    rewards = {f"{task}-main-base1": 0.0, f"{task}-main-base2": 0.0, f"{task}-main-agg1": 1.0, f"{task}-main-agg1rep": 1.0,
               f"{task}-main-dom1": 0.0, f"{task}-main-abl1-1": 0.0, f"{task}-main-rx1": 1.0, f"{task}-main-a2-agg2": 0.0,
               f"{task}-main-a2-abl-u1": 1.0}  # a second attempt's labels carry an attempt prefix
    (staging / f"{task}.json").write_text(json.dumps({
        "task_id": task, "ok": True, "spend_capped": False, "cost_usd": 4.25, "base_run_outcomes": [0.0, 0.0],
        "hidden_quality": 1.0, "reexecution_outcomes": [1.0, 1.0], "reexecution": {"cost_usd": 0.5, "outcomes": [1.0, 1.0]},
        "derived_candidate": {"generic_tree": tree, "genericity_verified": True, "rejection_reasons": []},
        "error": SECRET, "telemetry": {"rewards": rewards, "selected_label": "agg1rep" if changed else "base1",
                                       "selected_tree": tree, "attempts": {"agg1": 1, "dom1": 1}}}))
    (d / "stream.json").write_text(json.dumps({"identity": {"start_tree": "h0p", "start_tree_id": "tree:" + HT.tree_fingerprint(seed)[:16]}}))
    (d / "ledger.jsonl").write_text(json.dumps({"at": 0.0, "op": "reserve", "records": [
        {"task_id": task, "created_at": 1000.0, "closed_at": None}, {"task_id": task, "created_at": 2000.0, "closed_at": 4600.0}]}) + "\n")
    (d / "state" / "v0001" / "archive").mkdir(parents=True)
    (d / "state" / "CURRENT").write_text("v0001\n")
    (d / "state" / "v0001" / "archive" / "archive.json").write_text(json.dumps({"entries": {
        "a": {"tree": tree}, "b": {"tree": seed}, "c": {"tree": nohooks}}}))
    return d


def pilot_b_dirs(tmp_path: Path) -> dict:
    a1 = [_run(t, arm, rep, ok, eval_id="pilotb-a1-main") for t, arms in PASSES.items() for arm in ("h0", "h0p")
          for rep, ok in enumerate(arms[arm], start=1)]
    capped = next(r for r in a1 if r["arm"] == "h0p")
    capped["status_detail"] = f"episode stop=wall_cap exit=1: {SECRET}"  # wall-capped; its text never reaches the report
    a2 = [_run(t, arm, 1, arms[arm][0], eval_id="pilotb-a2-secondary") for t, arms in PASSES.items()
          for arm in ("h0p-nohooks", "stock")]
    ref = []
    for c, rates in (("gson-fault-h1", {"h0": [0, 0, 0, 0, 0, 1], "h0p": [1, 0, 0, 0, 0, 0]}),
                     *((c, {"h0": [1, 1], "h0p": [1, 1]}) for c in CONS[T1][1:] + CONS[T2])):
        ref += [_run(c, arm, i, ok, eval_id="a4-ref") for arm, oks in rates.items() for i, ok in enumerate(oks, start=1)]
    ref += [_run(c, arm, i, ok, eval_id="a5-ref") for c in CONS[PAIR] for arm, oks in (("h0", [1, 1]), ("h0p", [1, 0]))
            for i, ok in enumerate(oks, start=1)]
    ref.append(_run(HF, "h0p", 1, 0, eval_id="a4-ref", wall_s=80.0))  # Stage A's run time on a hard single
    # probe track C: the hard triple's triage calls in both localities (two replicates), a hard single's infra error
    probe, labels = [], []
    for loc in ("bounded", "whole_file"):
        for rep in (1, 2):
            key = f"{T1}|hidden_log|triage_build_log|i0|{loc}|r{rep}"
            row = {"schema": PA.PROBE_SCHEMA, "eval_id": "pilotb-c-probe", "unit_key": key, "task_id": T1, "split": "DEV",
                   "kind": "composite3", "constituents": CONS[T1], "cg_role": "pilot_development", "purpose": "pilot",
                   "program": "triage_build_log", "locality": loc, "input_source": "hidden_log", "input_index": 0,
                   "replicate": rep, "status": "completed", "subcalls_dispatched": 3, "subcalls_answered": 3,
                   "subcalls_refused_deadline": 1 if loc == "whole_file" else 0, "records_total": 3, "records_asked": 3,
                   "checks": [c for i in range(3) for c in (
                       {"sub_call": i, "oracle_kind": "build_failure_category", "oracle_passed": True, "linked": True},
                       {"sub_call": i, "oracle_kind": "triage_fault_site", "oracle_passed": None, "linked": True, "semantic": True,
                        "semantic_kind": "fault_site", "model_answer": "leaky_message"})]}
            probe.append(row)
            k = PA.normalize_probe(row)["key"]
            labels.append({"schema": PA.LABEL_SCHEMA, "label": "decomposition", "source": "probe", "record": k, "call_index": 0,
                           "n_constituents": 3, "records": [{"constituent": j, "constituents": [j], "asked": j < 2, "lm_defect": j,
                                                              "rule_defect": j, "lm_hits": [j], "rule_hits": [], "rule_frame_hits": []}
                                                             for j in range(3)], "listed": [True, True, True]})
            for i, cid in enumerate(LE.check_ids(row["checks"])):
                if "fault_site" in cid:
                    labels.append({"schema": PA.LABEL_SCHEMA, "label": "check", "source": "probe", "record": k, "call_index": 0,
                                   "check": cid, "semantic_kind": "fault_site", "correct": i % 4 != 1, "attainable": True})
    probe.append({"schema": PA.PROBE_SCHEMA, "eval_id": "pilotb-c-probe", "unit_key": f"{HF}|hidden_log|triage_build_log|i0|bounded|r1",
                  "task_id": HF, "split": "DEV", "kind": "single", "program": "triage_build_log", "locality": "bounded",
                  "input_source": "hidden_log", "status": "infra_error", "purpose": "pilot"})
    dirs = {"a1": _write(tmp_path / "a1", "runs.jsonl", a1), "a2": _write(tmp_path / "a2", "runs.jsonl", a2),
            "ref": _write(tmp_path / "ref", "runs.jsonl", ref), "probe": _write(tmp_path / "probe", "probe_runs.jsonl", probe),
            "labels": _write(tmp_path / "labels", "l.jsonl", labels) / "l.jsonl",
            "stream": _stream(tmp_path / "stream", "gson-fault-4a3a8e2586", changed=True),
            "s1": _stream(tmp_path / "s1", "gson-fault-4a3a8e2586", changed=False, old_seed=True)}
    return dirs


def _main(mod, dirs: dict, out: Path, *extra: str) -> list[str]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = mod.main(["--eval", str(dirs["a1"]), "--eval", str(dirs["a2"]), "--probe", str(dirs["probe"]),
                         "--stream", str(dirs["stream"]), "--labels", str(dirs["labels"]), "--ref-eval", str(dirs["ref"]),
                         "--timing-ref-eval", str(dirs["ref"]), "--ref-stream", str(dirs["s1"]), "--ref-probe", str(dirs["probe"]), "--ref-labels", str(dirs["labels"]),
                         "--addendum", str(out.parent / "absent.json"), "--iters", "200", "--out", str(out), *extra])
    assert code == 0
    return buf.getvalue().splitlines()


def test_pilot_b_report_on_synthetic_directories_known_values_and_content_free(tmp_path: Path) -> None:
    mod = _script()
    dirs = pilot_b_dirs(tmp_path)
    out = tmp_path / "report" / "report.md"
    printed = _main(mod, dirs, out)
    assert printed == [str(out), str(out.with_suffix(".json"))]  # nothing but the output paths
    rep = json.loads(out.with_suffix(".json").read_text())
    md = out.read_text()
    for secret in (SECRET, "leakyMethod", "SECRET_PROGRAM_TEXT", "OLDER_SEED_TEXT", "leaky_message"):
        assert secret not in md and secret not in json.dumps(rep), secret
    assert rep["sources"] == {"triple_hard": [T1], "triple_easy": [T2], "pilot_pair": [PAIR], "real_commit": [RC],
                              "hard_fault": [HF], "hard_raf": [HR]}
    # a. difficulty
    a = rep["a_difficulty"]["all"]["arms"]
    assert a["h0p"]["pass_rate"] == pytest.approx(6 / 12) and a["h0"]["pass_rate"] == pytest.approx(3 / 12)
    assert a["h0p"]["wall_capped"] == 1 and a["h0p"]["tasks_never_passed"] == 2 and a["h0"]["tasks_always_passed"] == 1
    assert (rep["a_difficulty"]["all"]["tasks"], rep["a_difficulty"]["all"]["clusters"]) == (6, 6)
    assert rep["a_difficulty"]["all"]["tasks_never_passed_any_arm"] == 2 and rep["a_difficulty"]["triple_easy"]["tasks_passed_every_run"] == 1
    # b. contrasts: per-task differences 0.5, 0, 0.5, 0, 0.5, 0
    c = rep["b_contrasts"]["h0p - h0"]
    assert c["all"]["estimate"] == pytest.approx(0.25) and (c["all"]["tasks_better"], c["all"]["tasks_worse"], c["all"]["tasks_tied"]) == (3, 0, 3)
    assert c["triple_hard"]["estimate"] == pytest.approx(0.5) and rep["b_contrasts"]["h0p - stock"]["all"]["tasks"] == 6
    # c. variance: replicate-level MDE rows for 21 / 40 / 64 tasks and 1-3 replicates
    v = rep["c_variance"]
    assert v["icc"]["h0p"]["tasks"] == 6 and len(v["mde"]) == 9
    m = {(x["tasks"], x["replicates"]): x for x in v["mde"]}
    assert m[(64, 3)]["mde_primary_worst"] < m[(21, 1)]["mde_primary_worst"] and m[(40, 2)]["mde_nominal"] < m[(40, 2)]["mde_primary_worst"]
    # d. gap: triples in h0p: (0.5 + 1) / (1/6 x 1 x 1 + 1); pairs: p 1.0 vs 0.5 x 0.5 in h0p
    g = rep["d_gap"]["triples"]["gamma_by_arm"]["h0p"]
    assert g["composites"] == 2 and g["gamma"] == pytest.approx(1 - 1.5 / (1 / 6 + 1), abs=1e-3)
    assert rep["d_gap"]["pilot_pairs"]["gamma_by_arm"]["h0p"]["gamma"] == pytest.approx(1 - 1.0 / 0.25)
    assert rep["d_gap"]["pilot_pairs"]["per_composite"][PAIR]["h0"]["constituent_rates"] == "arm-matched"
    assert rep["d_gap"]["triples"]["gamma_by_arm"]["h0p-nohooks"]["composites"] == 2  # constituent rates pooled over arms
    # e. timing and cost
    t = rep["e_timing"]["all"]["h0p"]
    assert t["wall_s"]["median"] == 200.0 and t["unit_elapsed_s"]["median"] == 300.0 and t["per_100_runs"]["cost_usd"] == pytest.approx(3.0)
    assert rep["e_timing"]["hard_fault"]["h0p"]["median_wall_ratio_to_reference"] == 2.5
    assert rep["e_timing"]["hard_fault"]["h0"]["median_wall_ratio_to_reference"] is None
    assert any(r["measurement"] == "median wall_s / reference median, h0p" and r["value"] == 2.5 for r in rep["i_implications"])
    # f. engagement: every h0p run has an executor and a hook call, 3 verified sub-calls
    e = rep["f_engagement"]["all"]["h0p"]
    assert e["runs_with_executor_calls"] == 12 and e["runs_with_hook_calls"] == 12 and e["verified_subcalls_per_run"] == 3.0
    assert rep["f_engagement"]["all"]["h0"]["verified_subcalls_per_run"] == 0.0
    # g. stream: cost, wall, candidates, the program edits against the seed (and S1, unedited, beside it)
    s = rep["g_stream"]["pilot_b"]["tasks"]["gson-fault-4a3a8e2586"]
    assert s["cost_usd"] == 4.25 and s["wall_s"] == 3600.0 and s["selected_kind"] == "candidate_replicate"
    assert s["runs_by_kind"]["candidate"] == {"runs": 3, "mean_reward": pytest.approx(1 / 3, abs=1e-3), "passed": 1}
    assert s["runs_by_kind"]["base"]["runs"] == 2 and s["runs_by_kind"]["ablation"]["runs"] == 2 and "other_run" not in s["runs_by_kind"]
    assert s["selected_tree_programs"] == {"programs_added": 1, "programs_edited": 1, "programs_removed": 0, "program_files_added": 1,
                                           "program_files_changed": 1, "program_files_removed": 0, "hooks_policy": "same"}
    assert rep["g_stream"]["pilot_b"]["start_tree"] == "current seed, same id as the stream's start tree"
    assert rep["g_stream"]["pilot_b"]["archive"] == {"trees": 3, "trees_with_program_edits": 2, "trees_with_hooks_policy_edits": 1}
    # S1 started from an older seed: the baseline is its own start tree (found in the stream), not the current seed
    s1 = rep["g_stream"]["s1_same_tasks"]
    assert s1["start_tree"] == "a tree of the stream with the start tree's id"
    assert s1["tasks"]["gson-fault-4a3a8e2586"]["selected_tree_programs"] == {
        "programs_added": 0, "programs_edited": 0, "programs_removed": 0, "program_files_added": 0, "program_files_changed": 0,
        "program_files_removed": 0, "hooks_policy": "absent"}
    assert s1["tasks"]["gson-fault-4a3a8e2586"]["selected_kind"] == "base"
    # h. probe: reach (2 of 3 constituents asked per call), records per call, deadline refusals, accuracy with labels
    h = rep["h_probe"]["by_source_locality"]
    assert h["triple_hard|bounded"]["reach"] == pytest.approx(2 / 3, abs=1e-3) and h["triple_hard|bounded"]["records_per_call"] == 3.0
    assert h["triple_hard|whole_file"]["deadline_refusal_rate"] == pytest.approx(1 / 3, abs=1e-3) and h["hard_fault|bounded"]["infra_errors"] == 1
    assert h["triple_hard|bounded"]["accuracy"]["fault_site"]["labelled"] == 6
    assert h["triple_hard|bounded"]["determinable"]["semantic"]["share"] == 1.0
    # i. implications: numbers only, the threshold column left blank
    imp = rep["i_implications"]
    assert any(r["measurement"] == "h0p - h0" and r["value"] == pytest.approx(0.25) for r in imp)
    assert "| decision | measurement | group | value | interval | threshold |" in md and "development evidence" in md


def test_the_report_refuses_anything_that_is_no_identifier_or_vocabulary(tmp_path: Path) -> None:
    mod = _script()
    ids = {"gson-fault-a", "h0p"}
    mod.assert_content_free({"gson-fault-a": {"h0p": [0.5, None, True], "pass_rate": 0.3}, "h0p - h0": "0.25"}, ids)
    for bad in ({"x": SECRET}, {SECRET: 1}, {"x": ["ok", "leakyMethod"]}, {"x": object()}):
        with pytest.raises(mod.ContentRefused) as e:
            mod.assert_content_free(bad, ids)
        assert "leaky" not in str(e.value) and "secret" not in str(e.value)
    # the script refuses to write a report holding content (and writes nothing)
    rep, ids = {"schema": mod.SCHEMA, "leak": SECRET}, {"h0p"}
    with pytest.raises(mod.ContentRefused):
        mod.assert_content_free(rep, ids)
    out = tmp_path / "r.md"
    with pytest.raises((mod.ContentRefused, KeyError)):
        mod.write_report(rep, ids, out)
    assert not out.exists() and not out.with_suffix(".json").exists()


def test_the_script_runs_with_partial_inputs_and_bands_from_the_addendum(tmp_path: Path) -> None:
    mod = _script()
    dirs = pilot_b_dirs(tmp_path)
    add = tmp_path / "addendum.json"
    add.write_text(json.dumps({  # the addendum's shape (`pilot-b/addendum-pilot-b-triples.json`)
        "kind": "evoh.assignment_addendum/v1",
        "assignments": [{"group_id": "g-t", "source": "composed", "band": "pilot_b", "task_ids": [T1], "split": "DEV",
                         "cg_role": "pilot_development", "learning_eligible": False},
                        {"group_id": "g-u", "source": "composed", "band": "pilot_b", "task_ids": [T2], "split": "DEV",
                         "cg_role": "pilot_development", "learning_eligible": False}],
        "selection": {"triples": [{"task_id": T1, "difficulty": "easy", "constituents": CONS[T1], "pass_rates": [1.0, 1.0, 1.0],
                                   "expected_pass_product": 1.0},
                                  {"task_id": T2, "difficulty": "hard", "constituents": CONS[T2], "pass_rates": [1.0, 1.0, 0.5],
                                   "expected_pass_product": 0.5}]}}))
    out = tmp_path / "r2" / "r.md"
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        assert mod.main(["--eval", str(dirs["a1"]), "--probe", str(tmp_path / "none"), "--stream", str(tmp_path / "none"),
                         "--ref-eval", str(dirs["ref"]), "--timing-ref-eval", str(tmp_path / "none"),
                         "--addendum", str(add),
                         "--ref-stream", str(tmp_path / "none"), "--ref-probe", str(tmp_path / "none"),
                         "--ref-labels", str(tmp_path / "none.jsonl"), "--iters", "50", "--out", str(out)]) == 0
    rep = json.loads(out.with_suffix(".json").read_text())
    assert rep["sources"]["triple_easy"] == [T1] and rep["sources"]["triple_hard"] == [T2]
    assert rep["inputs"]["triple_band_rule"] == "addendum band" and rep["g_stream"]["pilot_b"] == {"available": False}
    assert rep["d_gap"]["triples"]["addendum_pooled_product"] == {T1: 1.0, T2: 0.5}
    assert rep["h_probe"]["by_source_locality"] == {} and rep["inputs"]["labels"] is False
    shutil.rmtree(tmp_path / "r2")


def test_triples_sharing_constituents_and_their_hard_single_form_one_cluster() -> None:
    """Pilot B's 6 triples form 2 clusters by shared constituents, and a hard single that is a triple's constituent
    joins its cluster: the bootstrap resamples clusters, not tasks."""
    mod = _script()
    cons = {"gson-composed-x1": ["gson-fault-hh1", "gson-fault-e1", "gson-fault-e2"],
            "gson-composed-x2": ["gson-fault-e2", "gson-fault-e3", "gson-fault-e4"],
            "gson-composed-x3": ["gson-fault-e5", "gson-fault-e6", "gson-fault-e7"]}
    runs = [LE.normalize_run({"schema": LE.RUN_SCHEMA, "eval_id": "e", "unit_key": f"{t}|h0p|r1", "task_id": t, "arm": "h0p",
                              "split": "DEV", "kind": "composite3" if t in cons else "single", "constituents": cons.get(t, []),
                              "group_id": f"g-{t}", "status": "completed", "full_pass": True, "purpose": "pilot"})
            for t in [*cons, "gson-fault-hh1"]]
    src = {t: "triple_hard" for t in cons} | {"gson-fault-hh1": "hard_fault"}
    d = mod.difficulty(runs, src, iters=50, seed=1)
    assert (d["all"]["tasks"], d["all"]["clusters"]) == (4, 2) and d["triple_hard"]["clusters"] == 2


def _addendum(path: Path, groups: dict[str, list[str]]) -> dict:
    """A routing addendum (role -> task ids) and its declaration for `inputs.routing_manifests`."""
    doc = {"kind": "evoh.assignment_addendum/v1", "assignments": [
        {"group_id": f"g-{t}", "split": "DEV", "source": "composed", "cg_role": role, "task_ids": [t]}
        for role, ts in groups.items() for t in ts]}
    path.write_text(json.dumps(doc))
    return {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def spoofed(task: str) -> dict:
    """The row a runner writes for a task a spoofed manifest routed as pilot development."""
    return {"task_id": task, "split": "DEV", "kind": "composite2", "purpose": "pilot", "cg_role": "pilot_development",
            "pilot_development": True, "evaluation_only": False}


def test_exposure_of_protected_composites_follows_the_analysis_routing_not_the_row(tmp_path: Path) -> None:
    """Review H2: whether a task is a protected DEV composite is decided by the analysis's own routing (the declared
    addenda), so any run of such a task before the freeze counts as an exposure whatever its row claims. A row that
    says `pilot_development` for a task the routing gives `unseen_combination` (a composite opened under a spoofed
    routing) is counted; a task the routing gives `pilot_development` only is no CG-1 composite; without a routing
    entry a DEV composite row counts, whatever its markers."""
    decl = _addendum(tmp_path / "add.json", {"unseen_combination": ["gson-cmp-d07"], "pilot_development": ["gson-composed-pd1"]})
    roles, info = A.load_routing({"inputs": {"routing_manifests": [decl]}})
    assert roles == {"gson-cmp-d07": {"unseen_combination"}, "gson-composed-pd1": {"pilot_development"}} and info[0]["tasks"] == 2
    exposures = [spoofed("gson-cmp-d07"), spoofed("gson-composed-pd1"), spoofed("gson-composed-unrouted")]
    assert A.prior_exposed_composites([], exposures, roles) == {"gson-cmp-d07", "gson-composed-unrouted"}
    # the routing beats the row's split and kind too; a confirmatory run is no prior exposure
    assert A.prior_exposed_composites([dict(spoofed("gson-cmp-d07"), split="DEV", kind="single")], [], roles) == {"gson-cmp-d07"}
    assert A.prior_exposed_composites([dict(spoofed("gson-cmp-d07"), purpose="confirmatory")], [], roles) == set()
    assert A.prior_exposed_composites([], [spoofed("gson-composed-pd1")]) == {"gson-composed-pd1"}  # no routing: the row
    # the declared routing is verified: a changed or missing addendum refuses
    with pytest.raises(A.InputRefused, match="differs from its declared SHA-256"):
        A.load_routing({"inputs": {"routing_manifests": [dict(decl, sha256="0" * 64)]}})
    with pytest.raises(A.InputRefused, match="is missing"):
        A.load_routing({"inputs": {"routing_manifests": [dict(decl, path=str(tmp_path / "none.json"))]}})
    # the spec declares the three addenda that carry a composite role: the 12 protected composites, pilot B's 6 triples
    roles, info = A.load_routing(A.load_spec(None))
    assert sum(1 for r in roles.values() if "unseen_combination" in r) == 12
    assert sum(1 for r in roles.values() if r == {"pilot_development"}) == 6 and len(info) == 3


def test_the_labeller_refuses_a_pilot_development_claim_for_a_task_the_routing_protects(tmp_path: Path) -> None:
    """Review H2: a probe row that claims pilot development (every marker set, purpose pilot) for one of the 12
    protected DEV composites refuses the labelling run before any bundle is read; a changed routing addendum refuses
    it too."""
    roles, _ = A.load_routing(A.load_spec(None))
    protected = sorted(t for t, r in roles.items() if "unseen_combination" in r)[0]
    row = dict(_probe(protected, kind="composite2", constituents=["gson-fault-a", "gson-fault-b"], purpose="pilot"),
               cg_role="pilot_development", pilot_development=True, evaluation_only=False)
    d = _probe_dir(tmp_path, [(row, _triage_private([("com.x.FooTest#testPlus", "Foo.plus", "Foo.plus")]))], name="spoof")
    with pytest.raises(L.LabelRefused, match="opens only after the analysis freeze"):
        L.label(probe_dirs=[d], task_roots=[tmp_path], out=tmp_path / "l.jsonl")
    assert not (tmp_path / "l.jsonl").exists()
    sp = tmp_path / "spec.json"
    decl = _addendum(tmp_path / "add.json", {"unseen_combination": ["gson-cmp-d07"]})
    sp.write_text(json.dumps({**A.load_spec(None), "inputs": {**A.load_spec(None)["inputs"],
                                                              "routing_manifests": [dict(decl, sha256="1" * 64)]}}))
    with pytest.raises(L.LabelRefused, match="differs from its declared SHA-256"):
        L.label(probe_dirs=[d], task_roots=[tmp_path], out=tmp_path / "l2.jsonl", spec_path=sp)

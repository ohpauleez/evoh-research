"""Zero-spend tests for P3 T1 calibration: corpus labels, the table, the decision rule and the v3 draft."""
from __future__ import annotations

import json
from pathlib import Path
import tomllib

import pytest

from core.records import SignalStatus
from core.t1_base import Dispatch, T1Context, T1Result, WorkerKind, make_t1_signal
from core.t1_calibration import (
    CalibRun,
    DecisionRule,
    Label,
    auc,
    calibrate,
    calibration_table,
    load_corpus,
    test_writer_validity as tw_validity,
    write_assessment_v3_draft,
)
from core.tasks import JavaToolchain

PILOT = Path(__file__).resolve().parents[3] / "work" / "evoh-a-pilot"
V2 = Path(__file__).resolve().parents[1] / "policies" / "assessment_v2.toml"


@pytest.mark.skipif(not (PILOT / "author-study-20261204T230000Z" / "study_report.json").is_file(), reason="pilot archive not extracted")
def test_recorded_corpus_has_hidden_labels() -> None:
    roots = [PILOT / n for n in ("live-20261204T203721Z", "author-study-20261204T230000Z", "author-study-lean-20261205T112951Z")]
    corpus = load_corpus([r for r in roots if r.is_dir()])
    assert len(corpus) >= 100 and len({c.key for c in corpus}) == len(corpus)
    assert any(c.label.hidden_passed for c in corpus) and any(c.label.hidden_passed is False for c in corpus)
    assert all(c.task_id.startswith("gson-") for c in corpus)


def _row(key: str, status: str, hidden: bool, t0: bool = True, reg: int | None = 0, kind: str = "deterministic", wall: float = 5.0) -> dict:
    return {"key": key, "label": {"hidden_passed": hidden, "t0_passed": t0, "f2p_fraction": None, "p2p_regressions": reg},
            "signals": [{"worker": "w", "signal_kind": "sig", "status": status, "n_findings": 1 if status == "failed" else 0,
                         "wall_s": wall, "cost_usd": 0.0, "kind": kind}]}


def test_table_and_decision_rule() -> None:
    rows = [_row(f"f{i}", "failed", False) for i in range(4)] + [_row(f"p{i}", "passed", True) for i in range(20)]
    rows += [_row("x", "passed", False)]
    repeats = [_row(f"f{i}", "failed", False) for i in range(4)]
    t = calibration_table(rows, repeats=repeats)
    e = t["signals"]["sig"]
    assert e["vs_hidden_fail_t0_passed"]["precision"] == 1.0 and e["vs_hidden_fail"]["recall"] == 0.8
    assert e["noise"] == {"pairs": 4, "agreement": 1.0}
    assert e["decision"] == "mandatory", e["reasons"]
    # Without repeats, noisy, imprecise or model-backed signals stay advisory.
    assert calibration_table(rows)["signals"]["sig"]["decision"] == "advisory"
    noisy = calibration_table(rows, repeats=[_row("f0", "passed", False)])["signals"]["sig"]
    assert noisy["decision"] == "advisory" and any("agreement" in r for r in noisy["reasons"])
    model = calibration_table([{**r, "signals": [{**r["signals"][0], "kind": "model"}]} for r in rows], repeats=repeats)
    assert model["signals"]["sig"]["decision"] == "advisory"
    alarms = rows + [_row(f"fa{i}", "failed", True) for i in range(3)]
    assert calibration_table(alarms, repeats=repeats)["signals"]["sig"]["decision"] == "advisory"
    assert auc([1, 0, 1, 0], [True, False, True, False]) == 1.0 and auc([1], [True]) is None


def test_calibrate_runs_dispatch_and_resumes(tmp_path: Path) -> None:
    calls: list[str] = []

    class W:
        name, version, kind, dispatch = "w", "1", WorkerKind.DETERMINISTIC, Dispatch.ALWAYS

        def applicable(self, ctx: T1Context) -> bool:
            return True

        def run(self, ctx: T1Context) -> T1Result:
            calls.append(ctx.run_id)
            sig = make_t1_signal(ctx, producer="w", producer_version="1", signal_kind="sig", status=SignalStatus.PASSED,
                                 command="x", config={}, coverage="all", summary="ok")
            return T1Result("w", "ok", (sig,), 1.0)

    def ctx_fn(run: CalibRun, wd: Path) -> T1Context:
        return T1Context(run_id=run.key, task_id=run.task_id, base_workspace=wd, candidate_workspace=wd, diff_text="",
                         changed_files=(), maven_module=None,
                         toolchain=JavaToolchain(java_home=wd, mvn_bin=wd / "mvn", m2_repo=wd), work_dir=wd / "w")

    corpus = [CalibRun(f"s/r{i}", "s", tmp_path, "gson-x", Label(i % 2 == 0, True)) for i in range(4)]
    rows = calibrate(corpus, tmp_path / "cal", tasks_root=tmp_path, workers=lambda c: {"w": W()}, context_fn=ctx_fn)
    assert len(rows.read_text().splitlines()) == 4 and len(calls) == 4
    calibrate(corpus, tmp_path / "cal", tasks_root=tmp_path, workers=lambda c: {"w": W()}, context_fn=ctx_fn)
    assert len(calls) == 4  # resumed: nothing re-run


def test_v3_draft_is_valid_toml_with_v2_intact(tmp_path: Path) -> None:
    rows = [_row(f"f{i}", "failed", False) for i in range(4)] + [_row(f"p{i}", "passed", True) for i in range(10)]
    table = calibration_table(rows, repeats=rows)
    dest = write_assessment_v3_draft(table, tmp_path / "v3.toml", v2_path=V2, dispatch={"w": "always"}, table_path="t.json")
    d = tomllib.loads(dest.read_text())
    v2 = tomllib.loads(V2.read_text())
    assert d["protocol_version"] == "evoh.assessment.v3-draft" and d["t1"]["status"] == "draft"
    assert d["regression_tests"] == v2["regression_tests"] and d["build"] == v2["build"]
    assert d["t1"]["sig"]["mandatory"] is True and d["t1"]["sig"]["dispatch"] == "always"
    assert "registration" not in d["t1"]["sig"]  # a generic worker is always registered


def test_v3_draft_marks_library_specific_workers_and_reproduces_the_recorded_draft(tmp_path: Path) -> None:
    from core.t1_base import BuildCache
    from core.t1_calibration import LIBRARY_WORKERS, SPIKE_DISPATCH, default_workers

    assert "gson_diff_fuzz" in LIBRARY_WORKERS
    plain = default_workers(BuildCache(tmp_path, None), include_optional=True)  # type: ignore[arg-type]
    assert "gson_diff_fuzz" not in plain  # registered only on request
    asked = default_workers(BuildCache(tmp_path, None), include_optional=True, extra=["gson_diff_fuzz"])  # type: ignore[arg-type]
    assert asked["gson_diff_fuzz"].dispatch.value == "always"
    table_file = Path(__file__).resolve().parents[3] / "work" / "evoh-p-track" / "p3" / "calibration" / "calibration_table.json"
    if not table_file.is_file():
        pytest.skip("recorded calibration table missing")
    dispatch = {n: w.dispatch.value for n, w in asked.items()} | SPIKE_DISPATCH | {"test_writer": "purchasable", "reviewer": "purchasable"}
    dest = write_assessment_v3_draft(json.loads(table_file.read_text()), tmp_path / "v3.toml", v2_path=V2, dispatch=dispatch,
                                     table_path="work/evoh-p-track/p3/calibration/calibration_table.json")
    # policies/assessment_v3_draft.toml is exactly this draft: the recorded calibration with `--with-worker gson_diff_fuzz`.
    assert dest.read_text() == (V2.parent / "assessment_v3_draft.toml").read_text()
    t1 = tomllib.loads(dest.read_text())["t1"]
    assert t1["gson_diff_fuzz"]["registration"] == "with-worker"
    assert all("registration" not in v for k, v in t1.items() if isinstance(v, dict) and k != "gson_diff_fuzz")


def test_writer_validity_counts() -> None:
    rows = [{"signals": [{"signal_kind": "generated_tests", "findings": [
        {"mode": "bug_repro", "valid": True, "valid_strict": False}, {"mode": "preservation", "valid": False, "valid_strict": False},
        {"mode": "pit", "valid": False, "mutant_gate": "no_mutants_on_changed_lines"}]}]},
        {"signals": [{"signal_kind": "generated_tests", "findings": [{"mode": "compile", "valid": False}]}]}]
    v = tw_validity(rows)
    assert v["tests"] == 2 and v["test_validity"] == 0.5 and v["test_validity_strict"] == 0.0
    assert v["runs_with_valid_bug_test"] == 0.5 and v["runs_with_valid_bug_test_strict"] == 0.0
    assert v["mutant_gate_outcomes"] == {"no_mutants_on_changed_lines": 1}


def test_model_worker_spend_cap_refuses_calls_past_the_cap() -> None:
    from core.t1_calibration import SpendCap

    cap = SpendCap(0.3, reserve_usd=0.1)
    fn = cap.wrap(lambda s, u: ("ok", 0.12))
    assert fn("a", "b") == ("ok", 0.12) and fn("a", "b") == ("ok", 0.12)
    with pytest.raises(RuntimeError):
        fn("a", "b")  # 0.24 spent + 0.1 reserve > 0.3
    failing = SpendCap(1.0, reserve_usd=0.2).wrap(lambda s, u: (_ for _ in ()).throw(TimeoutError()))
    with pytest.raises(TimeoutError):
        failing("a", "b")


def test_merge_reruns_applies_each_worker_in_order() -> None:
    from core.t1_calibration import merge_reruns

    rows = [{"key": "k", "signals": [{"worker": "reviewer", "status": "error"}, {"worker": "test_writer", "status": "ok", "v": 1},
                                     {"worker": "pit", "status": "ok"}]}]
    reruns = [{"key": "k", "signals": [{"worker": "test_writer", "status": "ok", "v": 2}]},
              {"key": "k", "signals": [{"worker": "reviewer", "status": "ok"}]}]
    m = merge_reruns(rows, reruns)[0]["signals"]
    assert {(s["worker"], s["status"], s.get("v")) for s in m} == {("pit", "ok", None), ("test_writer", "ok", 2), ("reviewer", "ok", None)}

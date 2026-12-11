"""Zero-spend tests for T1 dispatch, routing and the model-backed workers (scripted model functions)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from core.records import SignalStatus
from core.t1_base import Dispatch, T1Context, T1Result, WorkerKind, make_t1_signal
from core.t1_dispatch import (
    DispatchPolicy,
    dispatch_t1,
    operator_report,
    plan_dispatch,
    purchase_draw,
    render_signals_md,
    selector_summary,
    write_run_artifacts,
)
from core.t1_model_workers import ReviewerT1Worker, SpecCheckWorker
from core.tasks import JavaToolchain

DIFF = """diff --git a/src/main/java/a/Foo.java b/src/main/java/a/Foo.java
--- a/src/main/java/a/Foo.java
+++ b/src/main/java/a/Foo.java
@@ -10,4 +10,4 @@ class Foo {
-  //@ requires x > 0;
+  // no contract
   int f(int x) {
-    return x;
+    return x + 1;
   }
"""


def _ctx(tmp_path: Path, run_id: str = "run-1", diff: str = DIFF) -> T1Context:
    base, cand = tmp_path / "base", tmp_path / "cand"
    for root, body in ((base, "class Foo {\n  //@ requires x > 0;\n  int f(int x) { return x; }\n}\n"),
                       (cand, "class Foo {\n  // no contract\n  int f(int x) { return x + 1; }\n}\n")):
        p = root / "src/main/java/a/Foo.java"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")
    return T1Context(run_id=run_id, task_id="t", base_workspace=base, candidate_workspace=cand, diff_text=diff,
                     changed_files=("src/main/java/a/Foo.java",), maven_module=None,
                     toolchain=JavaToolchain(java_home=tmp_path, mvn_bin=tmp_path / "mvn", m2_repo=tmp_path),
                     work_dir=tmp_path / "work" / run_id, brief_text="f returns the wrong value")


class _Fake:
    def __init__(self, name: str, dispatch: Dispatch, *, fail: bool = False) -> None:
        self.name, self.dispatch, self.fail = name, dispatch, fail
        self.version, self.kind = "1", WorkerKind.DETERMINISTIC

    def applicable(self, ctx: T1Context) -> bool:
        return True

    def run(self, ctx: T1Context) -> T1Result:
        if self.fail:
            raise RuntimeError("tool crashed")
        sig = make_t1_signal(ctx, producer=self.name, producer_version="1", signal_kind=self.name, status=SignalStatus.FAILED,
                             command="x", config={}, coverage="all", findings=[{"line": 11}], summary=f"{self.name} finding")
        return T1Result(self.name, "ok", (sig,), 0.1, 0.02)


def test_dispatch_always_purchasable_spikes_and_logged_propensities(tmp_path: Path) -> None:
    workers = {"api": _Fake("api", Dispatch.ALWAYS), "pit": _Fake("pit", Dispatch.PURCHASABLE),
               "jbmc": _Fake("jbmc", Dispatch.PURCHASABLE), "jfr": _Fake("jfr", Dispatch.SPIKE),
               "crash": _Fake("crash", Dispatch.ALWAYS, fail=True)}
    policy = DispatchPolicy(always=("api", "crash"), purchasable=("pit", "jbmc"), purchase_probability=0.0)
    res = dispatch_t1(_ctx(tmp_path), workers, policy, buy=["pit"])
    assert [r.worker for r in res.results] == ["api", "crash", "pit"]  # spike not enabled, jbmc not bought
    assert res.results[1].status == "error" and "tool crashed" in res.results[1].detail
    assert {p.worker: (p.bought, p.propensity, p.reason) for p in res.purchases} == {
        "jbmc": (False, 0.0, "not bought"), "pit": (True, 1.0, "explicit")}
    assert json.loads((tmp_path / "work/run-1/t1_dispatch.json").read_text())["cost_usd"] == pytest.approx(0.04)
    # Randomized purchases are keyed draws: reproducible per (run, worker) and near the target rate.
    policy = DispatchPolicy(purchasable=("pit",), purchase_probability=0.3, enabled_spikes=("jfr",))
    bought = 0
    for i in range(400):
        sel, dec = plan_dispatch(_ctx(tmp_path, f"r{i}"), workers, policy)
        assert dec[0].propensity == 0.3 and dec[0].bought == (purchase_draw(policy.seed, f"r{i}", "pit") < 0.3)
        assert "jfr" in [w.name for w in sel]
        bought += dec[0].bought
    assert 80 <= bought <= 160


def test_routing_outputs(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    res = dispatch_t1(ctx, {"api": _Fake("api", Dispatch.ALWAYS)}, DispatchPolicy(always=("api",)))
    md = render_signals_md(res, label="A")
    assert md.startswith("# Harness signals (T1) for `A`") and "api finding" in md and "line=11" in md
    assert selector_summary(res) == "api: failed — api finding"
    assert operator_report(res).startswith("T1 advisory: api failed")
    (tmp_path / "run").mkdir()
    write_run_artifacts(tmp_path / "run", res, label="A")
    assert (tmp_path / "run" / "t1_signals.md").is_file() and (tmp_path / "run" / "t1_signals.json").is_file()


def test_reviewer_family_rule_and_pointer_checks(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        ReviewerT1Worker(lambda s, u: ("", 0.0), reviewer="github-copilot/gpt-6-luna", author="github-copilot/gpt-6-luna",
                         selector="github-copilot/gpt-6.1-sol")
    reply = ("FINDING: high src/main/java/a/Foo.java:12 — off by one changes the result\n"
             "FINDING: low src/main/java/a/Bar.java:3 — unrelated\nVERDICT: CONCERNS")
    w = ReviewerT1Worker(lambda s, u: (reply, 0.01), reviewer="github-copilot/kimi-k3", author="github-copilot/gpt-6-luna",
                         selector="github-copilot/gpt-6.1-sol")
    res = w.run(_ctx(tmp_path))
    sig = res.signals[0]
    assert sig.status == SignalStatus.FAILED and res.cost_usd == 0.01
    assert [(f["pointer_valid"], f["near_change"]) for f in sig.findings] == [(True, True), (False, False)]


def test_spec_checker_flags_removed_jml(tmp_path: Path) -> None:
    w = SpecCheckWorker(openjml=None)
    ctx = _ctx(tmp_path)
    assert w.applicable(ctx)
    sig = w.run(ctx).signals[0]
    assert sig.status == SignalStatus.FAILED and sig.findings[0]["removed_clause"].startswith("//@ requires")

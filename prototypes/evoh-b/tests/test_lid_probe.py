"""Program probe mode (`core/lid_probe.py`, `evoh eval probe`): critical properties P1-P6 and the input derivation.

Fast tests run the real planner and runner on synthetic task bundles (a small Java workspace), synthetic split and pool
manifests, a fake hidden-test runner (synthetic Maven/Surefire logs), a fake program runtime that drives the real
sub-call bridge, and a fake gateway client. One test runs the real sandboxed `ProgramRuntime` with the real seed
programs on a DEV Gson workspace (fake sub-model replies). The slow end-to-end test runs `evoh eval probe run --mock` on
one DEV Gson task: real sandboxed Maven for the hidden-test log, real programs, mock sub-calls behind real OpenCode.

Each critical property has a test that fails without its guard: P1 `test_p1_*` (custody, exposure, freeze), P2
`test_p2_*`, P3 `test_p3_*`, P4 `test_p4_*`, P5 `test_p5_*`, P6 `test_p6_*`. No held-out bundle is opened: HOLDOUT and
PROSPECTIVE tasks are synthetic.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
import subprocess
import threading
from typing import Any, Callable, Mapping

import pytest

from core import frozen_eval as FE
from core import lid_probe as LP
from core.config import ModelRef
from core.gateway import GenerateResult
from core.ledger import BudgetLedger, ObservableUnits, ReservationState, SpendCapReached
from core.pilot import SpendGuard
from core.programs import ProgramResult
from tests.test_frozen_eval import (FROZEN, _bundle, _cfg, _frozen_with_addendum, _manifest, _pool,
                                    persistent_private_cases)

SUB = ModelRef(provider_id="evoh-mock", model_id="mock-model")
UNITS = ObservableUnits(requests=10**6, max_output_tokens=10**9, wall_seconds=10**7)
SECRETS = ("SECRET_EXPECTED_A", "SECRET_MESSAGE_B", "SECRET_MESSAGE_C", "SECRET_REPLY", "SECRET_TRUTH", "SECRET_ANSWER",
           "SECRET_ITEM", "SECRET_OUTPUT", "SECRET_HIDDEN_TEST", "FooTest#testA", "com.example.Foo", "bar(int)")

FOO = "\n".join(["package com.example;", "", "public class Foo {", "  public int bar(int x) {", "    return x + 1;", "  }",
                 "  public void baz() {", "    throw new IllegalStateException();", "  }", "  public Runnable qux() {",
                 "    return new Runnable() {", "      public void run() {", "        bar(1);", "      }", "    };", "  }",
                 "  public int bar(String s) {", "    return s.length();", "  }", "}", ""])


def fix_patch(*edits: tuple[int, str, str], test_hunk: bool = False) -> str:
    """A reference fix of `Foo.java`: `(line, old, new)` one-line edits (git format); `test_hunk` also edits a test."""
    out = ["diff --git a/src/main/java/com/example/Foo.java b/src/main/java/com/example/Foo.java",
           "--- a/src/main/java/com/example/Foo.java", "+++ b/src/main/java/com/example/Foo.java"]
    for line, old, new in edits:
        out += [f"@@ -{line},1 +{line},1 @@", f"-{old}", f"+{new}"]
    if test_hunk:
        out += ["diff --git a/src/test/java/com/example/FooTest.java b/src/test/java/com/example/FooTest.java",
                "--- a/src/test/java/com/example/FooTest.java", "+++ b/src/test/java/com/example/FooTest.java",
                "@@ -4,1 +4,1 @@", "-  // line 4", "+  // line four"]
    return "\n".join(out) + "\n"


FIX_BAR_BAZ = fix_patch((5, "    return x + 1;", "    return x + 2;"), (8, "    throw new IllegalStateException();", "    return;"),
                        test_hunk=True)  # Foo.bar(int), Foo.baz()
FIX_BAR_STRING = fix_patch((18, "    return s.length();", "    return s.length() + 1;"))  # the overload Foo.bar(String)
FOO_TEST = "\n".join(["package com.example;", "", "public class FooTest {", *[f"  // line {i}" for i in range(4, 21)], "}", ""])


def surefire_log(task_id: str, *, pad: int = 0) -> str:
    """A Maven/Surefire log with three failing tests (assertion, exception, anonymous-class frame) of `Foo`."""
    head = ["[INFO] -------------------------------------------------------", "[INFO]  T E S T S", f"[INFO] Running {task_id}",
            *(f"[INFO] padding line {i} for {task_id}" for i in range(pad)),
            "[ERROR] Tests run: 3, Failures: 2, Errors: 1, Skipped: 0, Time elapsed: 0.1 s <<< FAILURE! -- in com.example.FooTest"]
    recs = [
        ["[ERROR] com.example.FooTest.testA -- Time elapsed: 0.01 s <<< FAILURE!",
         "java.lang.AssertionError: expected:<SECRET_EXPECTED_A> but was:<other>",
         "\tat org.junit.Assert.fail(Assert.java:89)", "\tat com.example.Foo.bar(Foo.java:5)",
         "\tat com.example.FooTest.testA(FooTest.java:8)", ""],
        ["[ERROR] com.example.FooTest.testB -- Time elapsed: 0.01 s <<< ERROR!",
         "java.lang.IllegalStateException: SECRET_MESSAGE_B", "\tat com.example.Foo.baz(Foo.java:8)",
         "\tat com.example.FooTest.testB(FooTest.java:12)", ""],
        ["[ERROR] com.example.FooTest.testC -- Time elapsed: 0.01 s <<< FAILURE!", "java.lang.AssertionError: SECRET_MESSAGE_C",
         "\tat com.example.Foo$1.run(Foo.java:13)", "\tat com.example.Foo.qux(Foo.java:11)",
         "\tat com.example.FooTest.testC(FooTest.java:16)", ""],
    ]
    return "\n".join([*head, *(ln for r in recs for ln in r), "[INFO] Results:", "[ERROR] BUILD FAILURE", ""])


# ── fixtures ─────────────────────────────────────────────────────────────────────────────────


@pytest.fixture(autouse=True)
def _research_records_untouched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """No test reaches the research exposure log or freeze record (as in `tests/test_frozen_eval.py`); the evaluation
    code digest is pinned (other packages edit the analysis modules while these tests run)."""
    import core.infra_identity as II

    default_log = tmp_path / "default-exposure-log-unused.jsonl"
    monkeypatch.setattr(FE, "DEFAULT_EXPOSURE_LOG", default_log)
    monkeypatch.setattr(FE, "DEFAULT_FREEZE_PATH", tmp_path / "default-freeze-absent.json")
    pinned = II.evaluation_code_sha256()
    monkeypatch.setattr(II, "evaluation_code_sha256", lambda *a, **k: pinned)
    seeds = FE.seed_program_tree()  # the seed programs as this test starts (other packages edit them meanwhile)
    monkeypatch.setattr(FE, "seed_program_tree", lambda: dict(seeds))
    yield
    assert not default_log.exists()


@dataclass
class PEnv:
    root: Path
    bundles: dict[str, Path]
    manifest: Path
    pool: Path
    log: Path
    freeze: Path

    def task(self, tid: str, split: str, **kw: Any) -> dict[str, Any]:
        return {"task_id": tid, "bundle": str(self.bundles[tid]), "split": split, **kw}

    def spec(self, tasks: list[dict[str, Any]], **kw: Any) -> dict[str, Any]:
        return {"schema": LP.PROBE_SPEC_SCHEMA, "purpose": "pilot", "seed": 3, "tasks": tasks,
                "manifests": [str(self.manifest)], "pool_manifests": [str(self.pool)], **kw}

    def conf(self, tasks: list[dict[str, Any]], **kw: Any) -> dict[str, Any]:
        return self.spec(tasks, **{"purpose": "confirmatory", "confirmatory": True, "analysis_code_sha256": FROZEN, **kw})

    def cfg(self, **kw: Any) -> Any:
        return _cfg(self.log, **kw)

    @property
    def out(self) -> Path:
        return self.root / "probe"


def _java(bundle: Path) -> None:
    for rel, text in (("src/main/java/com/example/Foo.java", FOO), ("src/test/java/com/example/FooTest.java", FOO_TEST)):
        p = bundle / "workspace" / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    hidden = bundle / "hidden"
    if (hidden / "composition.json").is_file():  # a composite: each constituent's own fix
        for cid, fix in (("dev-a", FIX_BAR_BAZ), ("dev-b", FIX_BAR_STRING)):
            (hidden / "constituents" / cid).mkdir(parents=True, exist_ok=True)
            (hidden / "constituents" / cid / "reference_fix.patch").write_text(fix, encoding="utf-8")
    elif bundle.name != "dev-b":
        (hidden / "reference_fix.patch").write_text(FIX_BAR_BAZ, encoding="utf-8")
    else:
        (hidden / "reference_fix.patch").write_text(FIX_BAR_STRING, encoding="utf-8")


@pytest.fixture
def penv(tmp_path: Path) -> PEnv:
    tasks = tmp_path / "tasks"
    ids = ("dev-a", "dev-b", "ho-a", "pr-a", "pr-c", "pr-p", "vault-a")
    bundles = {tid: _bundle(tasks, tid) for tid in ids}
    bundles["dev-ab"] = _bundle(tasks, "dev-ab", composition={
        "constituents": ["dev-a", "dev-b"], "constituent_hidden_tests": {"dev-a": ["T#a"], "dev-b": ["T#b"]}})
    for b in bundles.values():
        _java(b)
    manifest = _manifest(tmp_path / "manifest.json", [
        ("dev-a", "DEV", "g-dev-a"), ("dev-b", "DEV", "g-dev-b"), ("dev-ab", "DEV", "g-dev-ab"),
        ("ho-a", "HOLDOUT", "g-ho-a"), ("vault-a", "VAULT", "g-vault-a")], extra={"dev-ab": {"learning_eligible": False}})
    pool = _pool(tmp_path / "pool.json", [
        {"task_id": "pr-a", "group_id": "g-pr-a", "panel": "pilot", "kind": "single"},
        {"task_id": "pr-c", "group_id": "g-pr-c", "panel": "confirmatory", "kind": "single"},
        {"task_id": "pr-p", "group_id": "g-pr-p", "panel": "probe_only", "kind": "single"}])
    freeze = tmp_path / "freeze.json"
    freeze.write_text(json.dumps({"schema": "evoh.lid_eval_freeze/v1", "analysis_code_sha256": FROZEN}), encoding="utf-8")
    return PEnv(tmp_path, bundles, manifest, pool, tmp_path / "exposures.jsonl", freeze)


# ── fakes ────────────────────────────────────────────────────────────────────────────────────


class FakeHidden:
    """`hidden_runner`: a synthetic hidden-test log per task (written privately where the real runner writes)."""

    def __init__(self, *, pad: int = 0, status: str = "ok", raise_: BaseException | None = None,
                 on_call: Callable[[LP.TaskCtx], None] | None = None) -> None:
        self.pad, self.status, self.raise_, self.on_call = pad, status, raise_, on_call
        self.calls: list[str] = []

    def __call__(self, ctx: LP.TaskCtx) -> LP.LogSet:
        self.calls.append(ctx.task.task_id)
        if self.on_call is not None:
            self.on_call(ctx)
        if self.raise_ is not None:
            raise self.raise_
        if self.status != "ok":
            return LP.LogSet(self.status, detail="the hidden run on the start state was inconclusive", origin="hidden_run")
        p = ctx.private_dir / "hidden.log"
        p.write_text(surefire_log(ctx.task.task_id, pad=self.pad), encoding="utf-8")
        return LP.LogSet("ok", (p,), origin="hidden_run")


HIDDEN_TEST = "src/test/java/com/example/FooHiddenTest.java"
HIDDEN_TEST_SRC = "\n".join(["package com.example;", "", "public class FooHiddenTest {", "  // SECRET_HIDDEN_TEST",
                             "  public void testH() {", "    new Foo().baz();", "  }", "}", ""])


def hidden_test_log() -> str:
    """A failing hidden test with no production frame: only its test code names the fault site (`new Foo().baz()`)."""
    return "\n".join(["[INFO]  T E S T S", "[ERROR] Tests run: 1, Failures: 1, Errors: 0, Skipped: 0, Time elapsed: 0.1 s "
                      "<<< FAILURE! -- in com.example.FooHiddenTest",
                      "[ERROR] com.example.FooHiddenTest.testH -- Time elapsed: 0.01 s <<< FAILURE!",
                      "java.lang.AssertionError: SECRET_EXPECTED_H", "\tat org.junit.Assert.fail(Assert.java:89)",
                      "\tat com.example.FooHiddenTest.testH(FooHiddenTest.java:6)", "", "[INFO] Results:", ""])


class FakeApply:
    """`apply_hidden`: the start state with a hidden test source added (the real one `git apply`s the reference tests)."""

    def __init__(self, *, raise_: BaseException | None = None) -> None:
        self.raise_ = raise_
        self.calls: list[str] = []

    def __call__(self, adapter: Any, dest: Path) -> None:
        self.calls.append(adapter.task.task_id)
        if self.raise_ is not None:
            raise self.raise_
        shutil.copytree(adapter.task.workspace_dir, dest)
        (dest / HIDDEN_TEST).parent.mkdir(parents=True, exist_ok=True)
        (dest / HIDDEN_TEST).write_text(HIDDEN_TEST_SRC, encoding="utf-8")


class FakeClient:
    """A gateway client: replies, costs the call in the ledger like `GatewayClient.generate_exact`, records prompts."""

    def __init__(self, ledger: BudgetLedger, *, reply: str = "SECRET_REPLY", cost: float | None = 0.001,
                 fail: BaseException | None = None) -> None:
        self.ledger, self.reply, self.cost, self.fail = ledger, reply, cost, fail
        self.prompts: list[str] = []
        self.lock = threading.Lock()

    def generate_exact(self, *, role: str, model: ModelRef, system: Any, messages: Any, options: Any = None,
                       task_id: str = "adhoc", purpose: str = "", max_output_tokens: int = 4096, replayed: bool = False,
                       timeout_s: float = 120.0, round_index: int | None = None) -> GenerateResult:
        with self.lock:
            self.prompts.append("\n".join(m["text"] for m in messages))
        if self.fail is not None:
            raise self.fail
        res = self.ledger.reserve(ObservableUnits(requests=1, max_output_tokens=max_output_tokens, wall_seconds=1.0),
                                  role=role, purpose=purpose, task_id=task_id)
        self.ledger.dispatch(res.reservation_id, model=model.model_id)
        self.ledger.finish(res.reservation_id, outcome=ReservationState.SETTLED, copilot_cost_usd=self.cost)
        return GenerateResult(text=self.reply, tokens={"output": 4}, cost=self.cost, session_id="s", role=role,
                              model=model.canonical, replayed=False, latency_s=0.0)


class FakeRuntime:
    """`ProgramRuntime` stand-in: `subcalls` sub-calls through the real bridge (so the guard, the client wrapper and
    the accounting run), then a `ProgramResult` whose checks carry items, ground truth and answers (content)."""

    def __init__(self, behave: Callable[[str, Mapping[str, Any], str], Mapping[str, Any]] | None = None) -> None:
        self.behave = behave or (lambda program, args, locality: {})
        self.calls: list[dict[str, Any]] = []
        self.lock = threading.Lock()

    def execute(self, spec: Any, *, args: Mapping[str, Any], workspace_root: Path, bridge: Any, rollout_id: str | None = None,
                locality: str = "bounded", **_kw: Any) -> ProgramResult:
        b = dict(self.behave(spec.name, args, locality))
        root = Path(workspace_root)
        with self.lock:
            self.calls.append({"program": spec.name, "args": dict(args), "locality": locality, "ws": root,
                               "timeout_s": spec.limits.timeout_s, "per_call_timeout_s": getattr(bridge, "per_call_timeout_s", None),
                               "files": sorted(p.relative_to(root).as_posix() for p in root.rglob("*.log")),
                               "tests": sorted(p.relative_to(root).as_posix() for p in root.rglob("*Test.java"))})
        if b.get("raise") is not None:
            raise b["raise"]
        replies = [bridge.invoke(f"Question {i} on {json.dumps(dict(args))[:300]}", rollout_id=rollout_id or "r")
                   for i in range(int(b.get("subcalls", 2)))]
        import time as _time

        late = bridge.scoped(deadline_monotonic=_time.monotonic() - 1.0)  # past the program's deadline: refused
        for i in range(int(b.get("late", 0))):
            late.invoke(f"Late question {i}", rollout_id=rollout_id or "r")
        answered = [r for r in replies if r.get("response") is not None]
        refused = [r for r in replies if r.get("budget_exceeded")]
        checks = tuple({"call_id": f"c{i}", "program_hash": spec.content_hash, "program_name": spec.name, "sub_call": i,
                        "oracle_kind": "build_failure_category", "item": "test:com.example.FooTest#testA SECRET_ITEM",
                        "ground_truth": "SECRET_TRUTH", "model_answer": "SECRET_ANSWER", "input_digest": "0123456789abcdef",
                        "input_chars": 120, "locality": locality, "linked": True, "link_reason": "",
                        "oracle_passed": i == 0, "semantic": i == 1, "semantic_kind": "fault_site" if i == 1 else None,
                        "prompt_superset": locality == "unbounded", "prompt_log_windowed": False,
                        "prompt_sources_included": "yes"}
                       for i in range(len(answered)))
        return ProgramResult(
            program_name=spec.name, program_hash=spec.content_hash, ok=b.get("ok", True), abstained=b.get("abstained", False),
            output=b.get("output") or {"summary": "SECRET_OUTPUT", "rule_fault_site": "com.example.Foo.bar"}, pointers=(),
            verified_pointers=(),
            invalid_pointers=(), sub_calls_used=len(replies), wall_s=0.25, error=b.get("error", ""), oracle_verified=True,
            oracle_kind="build_log_triage", subcall_checks=checks, accepted=b.get("accepted", True), locality=locality,
            sandboxed=b.get("sandboxed", True), limit_violations=tuple(b.get("violations", ())),
            subcall_counts={"subcalls_dispatched": len(replies) - len(refused), "subcalls_answered": len(answered),
                            "subcalls_refused": len(refused), "checks_linked": len(checks), "checks_unlinked": 0})


@dataclass
class Run:
    result: LP.ProbeResult
    plan: LP.ProbePlan
    runtime: FakeRuntime
    client: FakeClient
    hidden: FakeHidden
    apply: FakeApply


def _plan(penv: PEnv, doc: Mapping[str, Any], *, out: Path | None = None, cfg: Any = None, mock: bool = False,
          freeze_path: Path | None = None) -> LP.ProbePlan:
    path = penv.root / "probe-spec.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    _doc, spec = LP.load_probe_spec(path)
    out = out or penv.out
    return LP.plan_probe(spec, out, config=cfg or penv.cfg(), views_root=out / "state_views", mock=mock, sub_model=SUB,
                         freeze_path=freeze_path or penv.freeze)


def _probe(penv: PEnv, doc: Mapping[str, Any], *, runtime: FakeRuntime | None = None, hidden: FakeHidden | None = None,
           client: Callable[[BudgetLedger], FakeClient] | None = None, public: Callable[[LP.TaskCtx], LP.LogSet] | None = None,
           guard: Any = None, cap: float = 100.0, cfg: Any = None, out: Path | None = None, retry_infra: bool = False,
           parallel: int = 1, disk_gb: float | None = None, epoch: str = "epoch:test",
           proposer_factory: Any = None, stop_event: Any = None, apply: FakeApply | None = None) -> Run:
    cfg = cfg or penv.cfg()
    plan = _plan(penv, doc, out=out, cfg=cfg)
    ledger = BudgetLedger(UNITS)
    fake = (client or (lambda led: FakeClient(led)))(ledger)
    runtime = runtime or FakeRuntime()
    hidden = hidden or FakeHidden()
    apply = apply or FakeApply()
    deps = LP.ProbeDeps(ledger=ledger, guard=guard or SpendGuard(ledger, cap_usd=cap, margin_usd=0.0),
                        client_factory=lambda: fake, runtime=runtime, hidden_runner=hidden, public_runner=public,
                        proposer_factory=proposer_factory, mode="test", infra_epoch=epoch, config_digest=cfg.digest(),
                        cap_usd=cap, min_free_disk_gb=disk_gb, stop_event=stop_event, apply_hidden=apply)
    res = LP.ProbeEvaluation(plan, deps).run(parallel=parallel, retry_infra=retry_infra)
    return Run(res, plan, runtime, fake, hidden, apply)


def _rows(out: Path) -> list[dict[str, Any]]:
    return FE.read_jsonl(out / "probe_runs.jsonl")


def _final(out: Path) -> dict[str, dict[str, Any]]:
    return LP.final_probe_rows(_rows(out))


ONE = {"programs": [LP.TRIAGE], "localities": ["bounded"], "replicates": 1}


# ── spec ─────────────────────────────────────────────────────────────────────────────────────


def test_spec_defaults_and_refusals(penv: PEnv) -> None:
    spec = LP.parse_probe_spec(penv.spec([penv.task("dev-a", "DEV")]), base_dir=penv.root)
    assert spec.programs == LP.PROBE_PROGRAMS and spec.localities == ("bounded", "unbounded")
    assert spec.input_sources == ("hidden_log",) and spec.replicates == 2 and dict(spec.caps) == dict(LP.DEFAULT_CAPS)
    assert spec.program_source == FE.TreeSource(kind="h0p") and spec.eval_id.startswith("probe-")
    assert [spec.slots("hidden_log", p) for p in LP.PROBE_PROGRAMS] == [1, 4, 2, 1]  # locate: the fix targets only
    assert [spec.slots("public_probe", p) for p in LP.PROBE_PROGRAMS] == [2, 4, 0, 0]  # rule_top is off by default (M3)
    assert spec.unbounded_timeout_factor == 3 and spec.timeout_s(60, "unbounded") == 180 and spec.timeout_s(60, "bounded") == 60
    rule = LP.parse_probe_spec(penv.spec([penv.task("dev-a", "DEV")], caps={"locate_rule_top": 2}), base_dir=penv.root)
    assert rule.slots("hidden_log", LP.LOCATE, 3) == 2 * 3 + 2 and rule.slots("public_probe", LP.LOCATE, 3) == 2
    assert rule.locate_layout("hidden_log", 2) == ["fix_target"] * 4 + ["rule_top"] * 2
    assert spec.replicates_by_program == {} and spec.replicates_for(LP.TRIAGE, in_cluster=True) == 2
    base = penv.spec([penv.task("dev-a", "DEV")])
    cases = {
        "VAULT tasks are never evaluated": {"tasks": [penv.task("vault-a", "VAULT")]},
        "programs: unknown": {"programs": ["rm_rf"]},
        "localities: unknown": {"localities": ["whole"]},
        "input_sources: unknown": {"input_sources": ["hidden_tests"]},
        "caps.decode_messages must be": {"caps": {"decode_messages": 99}},
        "caps: unknown key": {"caps": {"everything": 1}},
        "needs analysis_code_sha256": {"purpose": "confirmatory", "confirmatory": True},
        "unknown probe spec field 'arms'": {"arms": []},
        "public_probe may only set": {"public_probe": {"cache_roots": [], "model": "sol"}},
        "program_source must be": {"program_source": "h0"},
        "replicates_by_program: 'rm_rf' is not one": {"replicates_by_program": {"rm_rf": 2}},
        "replicates_by_program.triage_build_log must be": {"replicates_by_program": {LP.TRIAGE: 0}},
        "replicates_scope must be one of": {"replicates_scope": "clusters"},
        "unknown probe spec field 'locate_source'": {"locate_source": "production_frame"},
        "unbounded_timeout_factor must be": {"unbounded_timeout_factor": 0.5},
        "bounded_timeout_factor must be": {"bounded_timeout_factor": 11},
    }
    for needle, patch in cases.items():
        with pytest.raises(FE.EvalSpecError, match=needle):
            LP.parse_probe_spec({**base, **patch}, base_dir=penv.root)


# ── P3 schedule ──────────────────────────────────────────────────────────────────────────────


def test_p3_schedule_is_declared_reproducible_task_major_and_written_first(penv: PEnv) -> None:
    spec = LP.parse_probe_spec(penv.spec([penv.task("dev-a", "DEV")]), base_dir=penv.root)
    kw = dict(sources=["hidden_log", "public_probe"], programs=list(LP.PROBE_PROGRAMS), localities=["bounded", "unbounded"],
              replicates=2, slots=lambda t, s, p: spec.slots(s, p))
    s1 = LP.build_probe_schedule(["t1", "t2", "t3"], seed=7, **kw)
    assert s1 == LP.build_probe_schedule(["t3", "t1", "t2"], seed=7, **kw)  # spec order is irrelevant
    assert [u.key for u in s1] != [u.key for u in LP.build_probe_schedule(["t1", "t2", "t3"], seed=8, **kw)]
    per_task = (1 + 4 + 2 + 1 + 2 + 4 + 0 + 0) * 2 * 2  # declared slots x localities x replicates: nothing derived
    assert len(s1) == 3 * per_task and len({u.key for u in s1}) == len(s1)
    order = [u.task_id for u in s1]
    assert [order[i * per_task] for i in range(3)] == list(dict.fromkeys(order))  # task-major: each task contiguous
    task_orders = {tuple(dict.fromkeys(u.task_id for u in LP.build_probe_schedule(["t1", "t2", "t3"], seed=s, **kw)))
                   for s in range(20)}
    assert len(task_orders) > 1  # the task order itself is randomized (drift spreads over DEV and held-out tasks)
    blocks: dict[int, list[LP.ProbeUnit]] = {}
    for u in s1:
        blocks.setdefault(u.block_index, []).append(u)
    assert all(sorted(u.locality for u in b) == ["bounded", "unbounded"] and
               len({(u.task_id, u.source, u.program, u.slot, u.replicate) for b2 in [b] for u in b2}) == 1 for b in blocks.values())
    seen: list[bool] = []

    def check(program: str, args: Mapping[str, Any], locality: str) -> Mapping[str, Any]:
        seen.append((penv.out / "schedule.jsonl").is_file())
        return {}

    doc = penv.spec([penv.task("dev-a", "DEV")], **ONE)
    run = _probe(penv, doc, runtime=FakeRuntime(check))
    assert seen == [True] and run.result.status == "complete"
    sched = FE.read_jsonl(penv.out / "schedule.jsonl")
    assert [r["unit_key"] for r in sched] == [u.key for u in run.plan.schedule]
    (penv.out / "schedule.jsonl").write_text("".join(json.dumps(r) + "\n" for r in reversed(sched + sched)))
    with pytest.raises(FE.EvalSpecError, match="differs from the schedule"):
        _probe(penv, doc)


def test_a_programs_replicate_override_applies_to_the_composite_clusters(penv: PEnv) -> None:
    """`replicates_by_program` (the Stage A' design: triage at 4) on the composites and their constituents only, or on
    every task; without an override the schedule is the plain design."""
    from collections import Counter

    tasks = [penv.task("dev-ab", "DEV", kind="composite2", constituents=["dev-a", "dev-b"]), penv.task("dev-a", "DEV"),
             penv.task("ho-a", "HOLDOUT")]
    doc = penv.conf(tasks, programs=[LP.TRIAGE, LP.DECODE], localities=["bounded"], caps={"decode_messages": 1},
                    replicates_by_program={LP.TRIAGE: 4}, replicates_scope="composite_clusters")
    plan = _plan(penv, doc)
    assert LP.composite_clusters(list(plan.tasks.values())) == {"dev-ab", "dev-a"}
    assert Counter((u.task_id, u.program) for u in plan.schedule) == {
        ("dev-ab", LP.TRIAGE): 4, ("dev-a", LP.TRIAGE): 4, ("ho-a", LP.TRIAGE): 2,
        ("dev-ab", LP.DECODE): 2, ("dev-a", LP.DECODE): 2, ("ho-a", LP.DECODE): 2}
    every = _plan(penv, {**doc, "replicates_scope": "all"})
    assert Counter((u.task_id, u.program) for u in every.schedule)[("ho-a", LP.TRIAGE)] == 4
    assert plan.describe()["replicates_by_program"] == {LP.TRIAGE: 4} and plan.describe()["composite_clusters"] == 2
    kw = dict(sources=["hidden_log"], programs=[LP.TRIAGE], localities=["bounded"], replicates=2, seed=1,
              slots=lambda t, s, p: 1)
    assert LP.build_probe_schedule(["a", "b"], reps_for=lambda t, p: 2, **kw) == LP.build_probe_schedule(["a", "b"], **kw)
    assert LP.build_probe_schedule(["a", "b"], reps_for=lambda t, p: 4 if t == "a" else 2, **kw) != \
        LP.build_probe_schedule(["a", "b"], **kw)


def test_p3_a_resume_runs_the_same_programs_configuration_and_mode(penv: PEnv, monkeypatch: pytest.MonkeyPatch) -> None:
    """A probe evaluation measures one set of programs: a resume after the program source changed (an edited seed
    program, another tree), under another configuration or in another mode is refused."""
    doc = penv.spec([penv.task("dev-a", "DEV"), penv.task("dev-b", "DEV")], **ONE)

    def refuse_second(kind: str, label: str) -> None:
        if kind == "probe_unit" and len(_rows(penv.out)) >= 1:
            raise SpendCapReached("cap")

    run = _probe(penv, doc, guard=refuse_second)
    assert run.result.status == "spend_capped"
    rec = json.loads((penv.out / "probe.json").read_text())
    assert rec["program_source"]["programs"][LP.TRIAGE] == run.plan.program_specs[LP.TRIAGE].content_hash
    real = FE.seed_program_tree
    with monkeypatch.context() as m:
        md = f"programs/{LP.TRIAGE}/PROGRAM.md"
        m.setattr(FE, "seed_program_tree", lambda: {**real(), md: real()[md] + "\nEdited since the first invocation.\n"})
        with pytest.raises(FE.EvalSpecError, match="program source"):
            _probe(penv, doc)
    with pytest.raises(FE.EvalSpecError, match="resolved configuration"):
        _probe(penv, doc, cfg=penv.cfg(mechanisms={"c12_call_budget": False}))
    plan = _plan(penv, doc)
    led = BudgetLedger(UNITS)
    deps = LP.ProbeDeps(ledger=led, guard=lambda k, l: None, client_factory=lambda: FakeClient(led), runtime=FakeRuntime(),
                        hidden_runner=FakeHidden(), mode="mock", infra_epoch="epoch:test", config_digest=penv.cfg().digest(),
                        apply_hidden=FakeApply())
    with pytest.raises(FE.EvalSpecError, match="the mode differs"):
        LP.ProbeEvaluation(plan, deps).run()
    assert _probe(penv, doc).result.status == "complete"


# ── input derivation ─────────────────────────────────────────────────────────────────────────


def test_inputs_are_derived_once_from_the_kernel_parse_and_reused(penv: PEnv) -> None:
    """One hidden run per task serves every program, slot, locality, replicate and resume; triage gets the log, decode
    the failure records, locate the reference fix's methods (`fix_target`) then the triage rule's top-ranked candidate
    per record (`rule_top`; an anonymous-class top candidate gives none), each as `name(param types)`."""
    doc = penv.spec([penv.task("dev-a", "DEV")], programs=[LP.TRIAGE, LP.DECODE, LP.LOCATE], caps={"locate_rule_top": 2})
    run = _probe(penv, doc)
    assert run.hidden.calls == ["dev-a"] and run.result.status == "complete"
    by = {(c["program"], tuple(sorted(c["args"].items()))) for c in run.runtime.calls}
    assert {p for p, _ in by} == {LP.TRIAGE, LP.DECODE, LP.LOCATE}
    derived = json.loads((penv.out / "private" / "inputs" / "dev-a" / "hidden_log" / "inputs.json").read_text())
    locate = [(i["index"], i["args"], i["meta"]["locate_input_source"]) for i in derived["inputs"][LP.LOCATE]]
    bar, baz = ({"class_name": "com.example.Foo", "method_name": m, "same_change": True} for m in ("bar(int)", "baz()"))
    assert locate == [(0, bar, "fix_target"), (1, baz, "fix_target"), (2, bar, "rule_top"), (3, baz, "rule_top")]
    assert [i["meta"]["record"] for i in derived["inputs"][LP.LOCATE][2:]] == [
        "test:com.example.FooTest#testA", "test:com.example.FooTest#testB"]  # testC's top frame is an anonymous class
    decode = [dict(a) for p, a in by if p == LP.DECODE]
    assert len(decode) == 3 and all(d["use_lm"] is True and "Time elapsed" in d["message"] for d in decode)
    assert any("SECRET_MESSAGE_B" in d["message"] and "Foo.baz" in d["message"] for d in decode)
    (triage,) = {dict(a)["log_text"] for p, a in by if p == LP.TRIAGE}
    assert "SECRET_EXPECTED_A" in triage and len(run.runtime.calls) == (1 + 3 + 4) * 2 * 2
    final = _final(penv.out)
    assert sum(1 for r in final.values() if r["status"] == "skipped") == 1 * 2 * 2  # decode slot 4: three records only
    assert {r["status_detail"] for r in final.values() if r["status"] == "skipped"} == {"no input at slot 3 (3 derived)"}
    assert {(r["program"], r["input_index"], r["locate_input_source"], r["input_origin"]) for r in final.values()
            if r["status"] == "completed"} == {
        (LP.TRIAGE, 0, None, "log"), *((LP.DECODE, i, None, "failure_record") for i in range(3)),
        (LP.LOCATE, 0, "fix_target", "fix_target"), (LP.LOCATE, 1, "fix_target", "fix_target"),
        (LP.LOCATE, 2, "rule_top", "rule_top"), (LP.LOCATE, 3, "rule_top", "rule_top")}
    (drow,) = FE.read_jsonl(penv.out / "derivations.jsonl")
    assert drow["inputs"] == {LP.DECODE: 3, LP.LOCATE: 4, LP.TRIAGE: 1} and drow["locate_inputs"] == {
        "fix_target": 2, "rule_top": 2}
    done = [r for r in _rows(penv.out) if r["status"] == "completed"][:3]
    with (penv.out / "probe_runs.jsonl").open("a") as fh:  # pretend three units were capped: a resume runs them again
        for r in done:
            fh.write(json.dumps({**r, "status": "spend_capped"}) + "\n")
    again = _probe(penv, doc)
    assert again.hidden.calls == [] and len(again.runtime.calls) == 3  # the stored inputs, never re-derived
    assert json.loads((penv.out / "private" / "inputs" / "dev-a" / "hidden_log" / "inputs.json").read_text()) == derived


def test_fix_targets_are_the_labellers_fault_sites_with_their_parameter_types(penv: PEnv) -> None:
    """`fix_target`: the methods the reference fix touches in the start state, read as the labeller reads them
    (`lid_label.touched_methods`; never a test source), the validated target first, an overload by its own parameter
    types; a composite's per constituent from its own fix, `caps.locate_fix_targets` each at its declared slots."""
    import core.lid_label as LL

    ws = penv.bundles["dev-a"] / "workspace"
    got = LP.fix_target_candidates(FIX_BAR_BAZ, ws, constituent="dev-a")
    assert [(c.class_name, c.method_name, c.source) for c in got] == [
        ("com.example.Foo", "bar(int)", "fix_target"), ("com.example.Foo", "baz()", "fix_target")]
    assert {LL.site_key(f"Foo.{c.method_name}") for c in got} == LL.touched_methods(FIX_BAR_BAZ, ws)[0]
    first = LP.fix_target_candidates(FIX_BAR_BAZ, ws, constituent="dev-a",
                                     target=("src/main/java/com/example/Foo.java", "baz", 7))
    assert [c.method_name for c in first] == ["baz()", "bar(int)"]  # the validated target method first
    assert [c.method_name for c in LP.fix_target_candidates(FIX_BAR_STRING, ws, constituent="dev-b")] == ["bar(String)"]
    assert LP.fix_target_candidates(fix_patch((3, "public class Foo {", "public final class Foo {")), ws,
                                    constituent="x") == []  # a line outside every method
    insert = "\n".join(["--- a/src/main/java/com/example/Foo.java", "+++ b/src/main/java/com/example/Foo.java",
                        "@@ -7,2 +7,3 @@", "   public void baz() {", "+    check();", "     throw new IllegalStateException();",
                        "@@ -9,2 +10,3 @@", "   }", "+  // between two methods", "   public Runnable qux() {", ""])
    assert [c.method_name for c in LP.fix_target_candidates(insert, ws, constituent="x")] == ["baz()"]  # inside only
    alone = LP.fix_target_candidates(FIX_BAR_STRING, ws, constituent="x",
                                     target=("src/main/java/com/example/Foo.java", "baz", None))
    assert [c.method_name for c in alone] == ["baz()", "bar(String)"]  # the target counts even where no hunk is
    overload = LP.fix_target_candidates(FIX_BAR_BAZ, ws, constituent="x",
                                        target=("src/main/java/com/example/Foo.java", "bar", 17))
    assert [c.method_name for c in overload] == ["bar(String)", "bar(int)", "baz()"]  # the target's own overload
    anon = fix_patch((13, "        bar(1);", "        bar(2);"))  # inside the anonymous Runnable's run(), inside qux()
    assert [(d.member.name, d.member.direct_owner) for d in LL.touched_declarations(anon, ws)] == [("qux", "Foo"), ("run", "")]
    assert [c.method_name for c in LP.fix_target_candidates(anon, ws, constituent="x")] == ["qux()"]  # named methods only
    ctor_ws = penv.root / "ctor"
    (ctor_ws / "src/main/java/com/example").mkdir(parents=True)
    (ctor_ws / "src/main/java/com/example/Foo.java").write_text("\n".join([
        "package com.example;", "", "public class Foo {", "  private final int x;", "  public Foo(int x) {",
        "    this.x = x;", "  }", "  public int get() {", "    return x;", "  }", "}", ""]), encoding="utf-8")
    ctor = fix_patch((6, "    this.x = x;", "    this.x = x + 1;"), (9, "    return x;", "    return x * 2;"))
    assert [d.member.name for d in LL.touched_declarations(ctor, ctor_ws)] == ["<init>", "get"]
    assert [c.method_name for c in LP.fix_target_candidates(ctor, ctor_ws, constituent="x")] == ["get()"]  # not <init>
    # A composite: each constituent's own fix (the labeller's per-constituent truth), in the task's constituent order.
    per = LP.task_fix_targets(penv.bundles["dev-ab"], penv.bundles["dev-ab"] / "workspace", task_id="dev-ab",
                              constituents=("dev-a", "dev-b"))
    assert [(cid, [c.method_name for c in found], why) for cid, found, why in per] == [
        ("dev-a", ["bar(int)", "baz()"], None), ("dev-b", ["bar(String)"], None)]
    truth = LL.load_task_truth(penv.bundles["dev-ab"])
    assert all(LL.site_key(f"Foo.{c.method_name}") in truth.touched[j] for j, (_, found, _w) in enumerate(per) for c in found)
    (penv.bundles["dev-b"] / "hidden" / "reference_fix.patch").unlink()
    assert LP.task_fix_targets(penv.bundles["dev-b"], ws, task_id="dev-b", constituents=()) == [
        ("dev-b", [], "no reference fix in the bundle")]
    # In a run: the composite's locate slots are 2 per constituent then the rule's 2; a short constituent is skipped.
    doc = penv.conf([penv.task("dev-ab", "DEV", kind="composite2", constituents=["dev-a", "dev-b"])],
                    programs=[LP.LOCATE], localities=["bounded"], replicates=1, caps={"locate_rule_top": 2})
    run = _probe(penv, doc)
    assert run.result.status == "complete" and len(run.plan.schedule) == 2 * 2 + 2
    final = sorted(_final(penv.out).values(), key=lambda r: r["input_index"])
    assert [(r["input_index"], r["locate_input_source"], r["status"]) for r in final] == [
        (0, "fix_target", "completed"), (1, "fix_target", "completed"), (2, "fix_target", "completed"),
        (3, "fix_target", "skipped"), (4, "rule_top", "completed"), (5, "rule_top", "completed")]
    assert final[3]["status_detail"] == "the reference fix touches fewer locatable methods than the declared slots"
    private = json.loads(Path(final[2]["private_record"]).read_text())
    assert private["input"]["args"]["method_name"] == "bar(String)" and private["input"]["meta"]["constituent"] == "dev-b"


NESTED = "\n".join(["package p;", "", "public class Outer {", "  public int value(int x) { return x; }", "",
                    "  public static class Inner {", "    public int value(int x) { return x + 1; }",
                    "    public int value(long x) { return value((int) x); }",
                    "    public int valueOf(String s) { return value(Integer.parseInt(s)); }",
                    "    static class Deep {", "      int value(int x) { return x - 1; }", "    }", "  }", "}", ""])
OTHER = "\n".join(["package p;", "", "public class Inner {", "  public int value(int x) { return x * 2; }", "}", ""])


def _nested_ws(root: Path) -> Path:
    for rel, text in (("src/main/java/p/Outer.java", NESTED), ("src/main/java/p/Other.java", OTHER)):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


def test_locate_inputs_name_nested_types_by_their_nesting_chain(tmp_path: Path) -> None:
    """Review M1: a fix target or rule candidate in a nested type is passed as its nesting chain `pkg.Outer$Inner` (the
    binary name; a top-level type stays `pkg.Type`), never `pkg.Inner` (another top-level `p.Inner` exists here) or
    `pkg.Outer.Inner`; the kernel and the real seed program resolve that spelling to the declaration the fix touched."""
    import importlib.util

    from core import programs as P

    ws = _nested_ws(tmp_path / "ws")
    rel = "src/main/java/p/Outer.java"
    fix = "\n".join([f"--- a/{rel}", f"+++ b/{rel}", "@@ -7,1 +7,1 @@", "-    public int value(int x) { return x + 1; }",
                     "+    public int value(int x) { return x + 2; }", "@@ -11,1 +11,1 @@",
                     "-      int value(int x) { return x - 1; }", "+      int value(int x) { return x - 2; }",
                     "@@ -4,1 +4,1 @@", "-  public int value(int x) { return x; }", "+  public int value(int x) { return -x; }", ""])
    got = LP.fix_target_candidates(fix, ws, constituent="c1", target=(rel, "value", 7))
    assert [(c.class_name, c.method_name) for c in got] == [
        ("p.Outer$Inner", "value(int)"), ("p.Outer$Inner$Deep", "value(int)"), ("p.Outer", "value(int)")]
    assert LP.locate_class_name(OTHER, 4, "Inner") == "p.Inner"  # a top-level type keeps its plain name
    log = surefire_log("x").replace("\tat com.example.Foo.bar(Foo.java:5)", "\tat p.Outer$Inner.value(Outer.java:7)")
    (c,) = [c for c in LP.rule_top_candidates([log], ws) if c.record.endswith("#testA")]
    assert (c.class_name, c.method_name, c.via) == ("p.Outer$Inner", "value(int)", "frame")
    # The kernel's same-change target and the real seed program both resolve the chain to the touched declaration.
    assert P.same_change_target(ws, "p.Outer$Inner", "value", ("int",)) == f"{rel}:7"
    spec = importlib.util.spec_from_file_location("seed_locate", P.SEED_PROGRAMS_DIR / LP.LOCATE / "program.py")
    program = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(program)  # type: ignore[union-attr]
    files = {p.relative_to(ws).as_posix(): p.read_text(encoding="utf-8") for p in ws.rglob("*.java")}
    args = {"class_name": "p.Outer$Inner", "method_name": "value(int)", "same_change": False}
    out = program.run(args, {"files": files, "limits": {"max_sub_calls": 4, "max_output_chars": 4000}},
                      lambda prompt: "SAME_CHANGE: NO")
    assert not out.get("abstained"), out.get("reason")
    report = P.oracle_java_entry_point(ws, args, out, "h")
    assert report.relations_valid, [d.get("reason") for d in report.details if not d.get("ok")]


def test_rule_top_is_the_triage_rules_first_candidate_per_record(penv: PEnv) -> None:
    """`rule_top`: per failure record, the triage oracle's first fault-site candidate (`fault_site_candidates`: frames,
    then methods its failing test code calls) on the tree triage runs on, as a locate input (a lambda body is its
    enclosing method; an initializer or an anonymous class gives none); distinct by (class, method)."""
    ws = penv.bundles["dev-a"] / "workspace"
    got = LP.rule_top_candidates([surefire_log("dev-a")], ws)
    assert [(c.class_name, c.method_name, c.record, c.pointer, c.via) for c in got] == [
        ("com.example.Foo", "bar(int)", "test:com.example.FooTest#testA", "src/main/java/com/example/Foo.java:5", "frame"),
        ("com.example.Foo", "baz()", "test:com.example.FooTest#testB", "src/main/java/com/example/Foo.java:8", "frame")]
    log = surefire_log("dev-a").replace("\tat com.example.Foo.bar(Foo.java:5)", "\tat com.example.Foo.lambda$qux$0(Foo.java:13)")
    log = log.replace("\tat com.example.Foo.baz(Foo.java:8)", "\tat com.example.Foo.<init>(Foo.java:3)")
    assert [(c.method_name, c.record) for c in LP.rule_top_candidates([log], ws)] == [
        ("qux()", "test:com.example.FooTest#testA")]
    assert LP.rule_top_candidates([surefire_log("a"), surefire_log("b")], ws) == got  # distinct by (class, method)
    # A constructor (as `<init>` or as the type's own name, should the rule list one) is not a locate target.
    assert [LP._locatable(c, m) for c, m in (("com.example.Foo", "<init>"), ("com.example.Foo", "Foo"),
                                             ("com.example.Foo$Inner", "Inner"), ("com.example.Foo$1", "run"),
                                             ("Foo$anon", "run"), ("com.example.Foo", "bar"))] == [
        None, None, None, None, None, ("com.example.Foo", "bar")]
    # A record with no production frame: the rule reads the failing test's code, so the tree matters.
    assert LP.rule_top_candidates([hidden_test_log()], ws) == []
    tree = penv.root / "tree"
    shutil.copytree(ws, tree)
    (tree / HIDDEN_TEST).write_text(HIDDEN_TEST_SRC, encoding="utf-8")
    (c,) = LP.rule_top_candidates([hidden_test_log()], tree)
    assert (c.class_name, c.method_name, c.via, c.record) == ("com.example.Foo", "baz()", "line_call",
                                                              "test:com.example.FooHiddenTest#testH")
    # In a run, hidden_log ranks on the hidden test tree; a tree that cannot be built leaves the rule's slots skipped.
    class Hidden(FakeHidden):
        def __call__(self, ctx: LP.TaskCtx) -> LP.LogSet:
            p = ctx.private_dir / "hidden.log"
            p.write_text(hidden_test_log(), encoding="utf-8")
            return LP.LogSet("ok", (p,), origin="hidden_run")

    doc = penv.spec([penv.task("dev-a", "DEV")], programs=[LP.LOCATE], localities=["bounded"], replicates=1,
                    caps={"locate_rule_top": 2})
    run = _probe(penv, doc, hidden=Hidden())
    derived = json.loads((penv.out / "private" / "inputs" / "dev-a" / "hidden_log" / "inputs.json").read_text())
    assert [(i["index"], i["args"]["method_name"], i["meta"]["locate_input_source"], i["meta"]["via"])
            for i in derived["inputs"][LP.LOCATE]] == [(0, "bar(int)", "fix_target", ""), (1, "baz()", "fix_target", ""),
                                                       (2, "baz()", "rule_top", "line_call")]
    assert run.apply.calls == ["dev-a"] and all(c["ws"].name == "start" for c in run.runtime.calls)  # locate: start
    shutil.rmtree(penv.out)
    run = _probe(penv, doc, hidden=Hidden(), apply=FakeApply(raise_=RuntimeError("patch: Secret")))
    final = sorted(_final(penv.out).values(), key=lambda r: r["input_index"])
    assert [(r["locate_input_source"], r["status"]) for r in final] == [
        ("fix_target", "completed"), ("fix_target", "completed"), ("rule_top", "skipped"), ("rule_top", "skipped")]
    assert final[2]["status_detail"] == "the hidden test tree could not be built (RuntimeError)"


def test_triage_runs_on_the_input_sources_test_tree_and_the_rest_on_the_start_state(penv: PEnv) -> None:
    """Triage reads the failing tests its log names from the workspace (Q1's `failing_tests`): on hidden_log the start
    state with the hidden reference tests applied, on public_probe with the probe suite placed (`test_sources`); every
    other program runs on the start state. A test tree that cannot be built is the triage units' `infra_error` (tried
    once per run); an unavailable sandbox stops the run."""
    from core.kernel_sandbox import KernelSandboxUnavailable

    suite: dict[str, Path] = {}

    def public(ctx: LP.TaskCtx) -> LP.LogSet:
        p = ctx.private_dir / "probe.log"
        p.write_text(surefire_log(ctx.task.task_id), encoding="utf-8")
        r = type("R", (), {"rel_path": "src/test/java/com/example/ProbeTest.java", "source": "class ProbeTest {}"})()
        files = LP.probe_suite_files([r], ctx.private_dir)
        suite.update(files)
        return LP.LogSet("ok", (p,), origin="cache", test_files=files)

    doc = penv.spec([penv.task("dev-a", "DEV")], programs=[LP.TRIAGE, LP.DECODE], localities=["bounded"], replicates=1,
                    input_sources=["hidden_log", "public_probe"], caps={"decode_messages": 1, "triage_logs": 1})
    run = _probe(penv, doc, public=public)
    assert run.result.status == "complete" and run.apply.calls == ["dev-a"]
    trees = {(c["program"], c["ws"].name, frozenset(c["tests"])) for c in run.runtime.calls}
    probe_test, visible = "src/test/java/com/example/ProbeTest.java", "src/test/java/com/example/FooTest.java"
    assert trees == {(LP.TRIAGE, "hidden", frozenset({visible, HIDDEN_TEST})),
                     (LP.TRIAGE, "public_probe", frozenset({visible, probe_test})),
                     (LP.DECODE, "start", frozenset({visible}))}
    assert {(r["input_source"], r["program"], r["test_sources"]) for r in _final(penv.out).values()} == {
        ("hidden_log", LP.TRIAGE, "hidden"), ("public_probe", LP.TRIAGE, "public_probe"),
        ("hidden_log", LP.DECODE, None), ("public_probe", LP.DECODE, None)}
    derived = json.loads((penv.out / "private" / "inputs" / "dev-a" / "public_probe" / "inputs.json").read_text())
    assert derived["test_files"] == {probe_test: str(suite[probe_test])}  # kept privately for a resume
    shutil.rmtree(penv.out)
    doc2 = {**doc, "input_sources": ["hidden_log"], "replicates": 2}
    run = _probe(penv, doc2, apply=FakeApply(raise_=RuntimeError("patch does not apply: Secret")))
    final = _final(penv.out)
    assert {(r["program"], r["status"]) for r in final.values()} == {(LP.TRIAGE, "infra_error"), (LP.DECODE, "completed")}
    assert {r["status_detail"] for r in final.values() if r["program"] == LP.TRIAGE} == {
        "the hidden workspace could not be built (RuntimeError)"}
    assert run.apply.calls == ["dev-a"] and "Secret" not in (penv.out / "probe_runs.jsonl").read_text()
    shutil.rmtree(penv.out)
    run = _probe(penv, doc2, apply=FakeApply(raise_=KernelSandboxUnavailable("bwrap missing")))
    assert run.result.status == "sandbox_unavailable" and all(
        r["program"] != LP.TRIAGE for r in _final(penv.out).values())  # triage units stay pending


def test_spread_and_long_logs_and_profiles(penv: PEnv, tmp_path: Path) -> None:
    assert LP.spread(3, 4) == [0, 1, 2] and LP.spread(10, 4) == [0, 2, 5, 7] and LP.spread(5, 0) == []
    assert all(len(set(LP.spread(n, c))) == min(n, c) for n in range(1, 30) for c in range(1, 8))
    ws = penv.bundles["dev-a"] / "workspace"
    log = tmp_path / "long.log"
    log.write_text(surefire_log("dev-a", pad=600), encoding="utf-8")
    d = LP.derive_from_logs(task_id="dev-a", source="hidden_log", logs=[log], workspace=ws,
                            limits={LP.TRIAGE: 16000, LP.DECODE: 300}, programs=[LP.TRIAGE, LP.DECODE], slots=lambda p: 4)
    (t,) = d.inputs[LP.TRIAGE]
    assert t.input_form == "log_path" and t.args == {"log_path": "evoh-probe-inputs/hidden_log-0.log", "use_lm": True}
    assert t.files == {"evoh-probe-inputs/hidden_log-0.log": str(log)}
    assert all(len(json.dumps(i.args)) <= 300 for i in d.inputs[LP.DECODE])  # cut at a line to the program's limit
    assert any(i.meta["truncated"] for i in d.inputs[LP.DECODE])
    passing = tmp_path / "passing.log"
    passing.write_text("[INFO] Tests run: 3, Failures: 0, Errors: 0, Skipped: 0\n[INFO] BUILD SUCCESS\n", encoding="utf-8")
    d = LP.derive_from_logs(task_id="dev-a", source="public_probe", logs=[passing, log], workspace=ws,
                            limits={LP.TRIAGE: 100_000, LP.DECODE: 8000}, programs=[LP.TRIAGE, LP.DECODE, LP.LOCATE],
                            slots=lambda p: 2)
    assert [i.meta["log_index"] for i in d.inputs[LP.TRIAGE]] == [1]  # a log without a failure record is not an input
    none = LP.derive_from_logs(task_id="dev-a", source="hidden_log", logs=[passing], workspace=ws,
                               limits={LP.TRIAGE: 16000, LP.DECODE: 8000},
                               programs=[LP.TRIAGE, LP.DECODE, LP.LOCATE], slots=lambda p: 2)
    assert none.inputs == {} and none.unavailable == {
        LP.TRIAGE: "no failure record the kernel parses in the log", LP.DECODE: "no failure record in the log",
        f"{LP.LOCATE}:rule_top": "no failure record whose top-ranked fault site is a method"}
    (ws / "profile.jfr").write_bytes(b"\0jfr")
    (ws / "src" / "deep.jfr").write_bytes(b"\0")  # never under the source tree
    p = LP.Derived("dev-a", "hidden_log", "ok")
    LP.derive_profiles(p, ws, slots=1)
    assert [i.args for i in p.inputs[LP.PROFILE]] == [{"profile_path": "profile.jfr", "use_lm": True}]
    q = LP.Derived("dev-b", "hidden_log", "ok")
    LP.derive_profiles(q, penv.bundles["dev-b"] / "workspace", slots=1)
    assert q.unavailable[LP.PROFILE] == "no profile recording in the start state"
    # The triage log by path is placed in the private start-state copy before the program runs.
    doc = penv.spec([penv.task("dev-a", "DEV")], **ONE)
    run = _probe(penv, doc, hidden=FakeHidden(pad=600))
    (call,) = run.runtime.calls
    assert call["args"]["log_path"] == "evoh-probe-inputs/hidden_log-0.log" and call["files"] == [call["args"]["log_path"]]
    assert call["ws"].is_relative_to(penv.out / "ws") and not (penv.out / "ws" / "dev-a").exists()  # removed after its units


def test_public_probe_logs_reuse_a_dev_cache_and_write_otherwise(penv: PEnv, monkeypatch: pytest.MonkeyPatch) -> None:
    """A DEV task's stream-cached suite (same start fingerprint) is re-run on the start state with no model call; a
    held-out or evaluation-only task never uses a cache; without one the Sol probe writer runs (spend-guarded)."""
    import core.symptom_probe as SP
    from core.candidate_tests import CandidateTestSuite
    from core.tasks import PreparedJavaTask

    task = PreparedJavaTask.load(penv.bundles["dev-a"])
    cache = penv.root / "cit"
    ps = SP.ProbeSet(task_id="dev-a", readings=[SP.Reading("a1r2", "x.P2", "p/P2.java", "src2", "d", valid=True),
                                                 SP.Reading("a1r1", "x.P1", "p/P1.java", "src1", "d", valid=True),
                                                 SP.Reading("a1r3", "x.P3", "p/P3.java", "src3", "d", valid=False)])
    CandidateTestSuite("dev-a", str(penv.bundles["dev-a"]), task.start_source_fingerprint,
                       probe_set=ps.to_dict()).save(cache / "dev-a" / "suite.json")
    ran: list[str] = []

    def run_reading(t: Any, ws: Path, r: Any, *, toolchain: Any = None, log_path: Path | None = None, **_: Any) -> Any:
        ran.append(r.reading_id)
        assert log_path is not None
        log_path.write_text(surefire_log("dev-a"), encoding="utf-8")
        return SP.ProbeRun("failed", "detail")

    monkeypatch.setattr(SP, "run_reading", run_reading)
    written: list[Any] = []

    def write_probes(t: Any, proposer: Any, out_dir: Path, *, brief: str, attempts: int, toolchain: Any = None, **_: Any) -> Any:
        written.append((proposer, attempts))
        (out_dir / "logs").mkdir(parents=True, exist_ok=True)
        (out_dir / "context" / "source").mkdir(parents=True, exist_ok=True)
        (out_dir / "logs" / "a1r1.parent.log").write_text(surefire_log("x"), encoding="utf-8")
        return SP.ProbeSet(task_id=t.task_id, readings=[SP.Reading("a1r1", "x.P", "p.java", "s", "d", valid=True)], cost_usd=0.2)

    monkeypatch.setattr(SP, "write_probes", write_probes)

    def ctx(tid: str, split: str, **kw: Any) -> LP.TaskCtx:
        from types import SimpleNamespace

        from core.task_adapters import classify_bundle, load_task_adapter

        t = FE.EvalTask(tid, penv.bundles[tid], FE.SplitKind(split), group_id=f"g-{tid}", **kw)
        adapter = load_task_adapter(SimpleNamespace(task_id=tid, group_id=t.group_id, split=t.split,
                                                    task_type=classify_bundle(t.bundle).task_type,
                                                    payload={"bundle": str(t.bundle)}))
        priv = penv.root / "priv" / tid
        priv.mkdir(parents=True, exist_ok=True)
        return LP.TaskCtx(task=t, adapter=adapter, private_dir=priv, toolchain=None, timeout_s=60, attempts=1,
                          cache_roots=(cache,), guard=lambda k, l: None, proposer_factory=lambda d: f"proposer@{d.name}",
                          caps=LP.DEFAULT_CAPS)

    got = LP.public_probe_logs(ctx("dev-a", "DEV"))
    assert (got.status, got.origin, got.cost_usd, ran) == ("ok", "cache", 0.0, ["a1r1", "a1r2"]) and not written
    assert [p.name for p in got.logs] == ["a1r1.start.log", "a1r2.start.log"]
    for tid, split, kw in (("pr-a", "PROSPECTIVE", {"panel": "pilot"}), ("dev-ab", "DEV", {"evaluation_only": True})):
        own = PreparedJavaTask.load(penv.bundles[tid])  # a cache that would match this task exactly is still not used
        CandidateTestSuite(tid, str(penv.bundles[tid]), own.start_source_fingerprint,
                           probe_set=ps.to_dict()).save(cache / tid / "suite.json")
        assert LP.find_cached_suite([cache], tid, own.start_source_fingerprint) is not None
        got = LP.public_probe_logs(ctx(tid, split, **kw))
        assert got.origin == "written" and got.cost_usd == 0.2 and written[-1] == ("proposer@writer_audit", 1)
        assert not (penv.root / "priv" / tid / "writer" / "context").exists()  # the writer's source copy is removed
    assert LP.find_cached_suite([cache], "dev-a", "another-start-state") is None


# ── P1 custody, exposure, freeze ─────────────────────────────────────────────────────────────


def test_p1_the_output_directory_is_always_private(penv: PEnv) -> None:
    """Hidden-test logs and model answers live in the probe directory: outside the repository and every git work
    tree even for ordinary DEV tasks (stricter than `evoh eval`), never under a task root."""
    if shutil.which("git") is None:
        pytest.skip("git missing")
    repo = penv.root / "checkout"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    doc = penv.spec([penv.task("dev-a", "DEV")], **ONE)
    with pytest.raises(FE.EvalSpecError, match="lies in the git work tree .*probe mode keeps hidden-test logs"):
        _plan(penv, doc, out=repo / "probe")
    inside = FE.REPO_ROOT / "work" / "evoh-b" / "lid-eval" / f"probe-never-made-{os.getpid()}"
    with pytest.raises(FE.EvalSpecError, match="lies in the repository"):
        _plan(penv, doc, out=inside)
    with pytest.raises(FE.EvalSpecError, match="under the stream task root"):
        _plan(penv, doc, out=penv.root / "tasks" / "probe", cfg=penv.cfg(task_roots=[str(penv.root / "tasks")]))
    assert not inside.exists() and not (repo / "probe").exists()
    assert _plan(penv, doc).schedule  # a private directory


def test_p1_a_persistent_private_directory_in_a_git_work_tree_is_private(penv: PEnv) -> None:
    """A git-ignored (committed rule), owner-only, untracked directory with no symlink on its path keeps probe records
    persistently; any other directory in a git work tree is refused as before."""
    if shutil.which("git") is None:
        pytest.skip("git missing")
    _repo, cases = persistent_private_cases(penv.root)
    doc = penv.spec([penv.task("dev-a", "DEV")], **ONE)
    assert _plan(penv, doc, out=cases["ok"]).schedule
    for name, out in cases.items():
        if name != "ok":
            with pytest.raises(FE.EvalSpecError, match="lies in the git work tree .*not a persistent private directory"):
                _plan(penv, doc, out=out)


@pytest.mark.parametrize("tid, split, kw, why", [
    ("ho-a", "HOLDOUT", {}, "a HOLDOUT task"), ("pr-c", "PROSPECTIVE", {}, "a confirmatory-panel task"),
    ("pr-p", "PROSPECTIVE", {}, "a probe-only-panel task"),
    ("dev-ab", "DEV", {"kind": "composite2", "constituents": ["dev-a", "dev-b"]}, "an evaluation-only DEV task")])
def test_p1_protected_tasks_need_the_frozen_confirmatory_spec(penv: PEnv, tid: str, split: str, kw: dict[str, Any],
                                                             why: str) -> None:
    with pytest.raises(FE.EvalSpecError, match=f"{tid} \\({why}\\)"):
        _probe(penv, penv.spec([penv.task(tid, split, **kw)], **ONE))
    with pytest.raises(FE.EvalSpecError, match="needs the analysis freeze record"):
        _plan(penv, penv.conf([penv.task(tid, split, **kw)], **ONE), freeze_path=penv.root / "no-freeze.json")
    assert not penv.log.exists() and not penv.out.exists()
    run = _probe(penv, penv.conf([penv.task(tid, split, **kw)], **ONE))
    assert run.result.status == "complete" and len(FE.read_jsonl(penv.log)) == 1
    with pytest.raises(FE.EvalSpecError, match="DEV tasks only"):
        _plan(penv, penv.conf([penv.task(tid, split, **kw)], **ONE), mock=True)


def test_p1_every_held_out_unit_is_an_exposure_row_before_anything_runs(penv: PEnv) -> None:
    """The exposure row precedes the task's derivation (the hidden run) and every program run; ordinary DEV units are
    not exposures; a flagged group is refused before anything runs."""
    seen: list[tuple[str, bool]] = []

    def logged(task: str) -> set[str]:
        return {r["task_id"] for r in FE.read_jsonl(penv.log)}

    def on_hidden(ctx: LP.TaskCtx) -> None:
        seen.append((f"derive:{ctx.task.task_id}", ctx.task.task_id in logged(ctx.task.task_id)))

    def behave(program: str, args: Mapping[str, Any], locality: str) -> Mapping[str, Any]:
        if "SECRET" in json.dumps(dict(args)) and "pr-a" in json.dumps(dict(args)):  # a pr-a run: its row is logged first
            seen.append(("run:pr-a", len(FE.read_jsonl(penv.log)) > 0))
        return {}

    doc = penv.spec([penv.task("pr-a", "PROSPECTIVE"), penv.task("dev-a", "DEV")], programs=[LP.TRIAGE], replicates=2)
    run = _probe(penv, doc, hidden=FakeHidden(on_call=on_hidden), runtime=FakeRuntime(behave))
    assert ("run:pr-a", False) not in seen and ("run:pr-a", True) in seen
    assert run.result.status == "complete" and ("derive:pr-a", True) in seen and ("derive:dev-a", False) in seen
    log = FE.read_jsonl(penv.log)
    assert len(log) == 4 and {r["task_id"] for r in log} == {"pr-a"}  # 1 slot x 2 localities x 2 replicates
    assert all(r["arm"].startswith("probe:hidden_log:triage_build_log:") and r["spec_digest"] == run.plan.spec.digest
               and r["out_dir"] == str(penv.out) for r in log)
    flags = penv.root / "flags.json"
    flags.write_text(json.dumps({"schema": "evoh.heldout_exposure/v1", "events": [{"group_id": "g-pr-a", "flag": True}]}))
    other = penv.root / "probe2"
    hidden = FakeHidden()
    run = _probe(penv, {**doc, "heldout_exposure": [str(flags)], "eval_id": "probe-flagged"}, out=other, hidden=hidden)
    rows = _final(other)
    assert {r["status"] for r in rows.values() if r["task_id"] == "pr-a"} == {"refused"} and hidden.calls == ["dev-a"]
    assert run.result.exit_code == 2


def test_p1_pilot_development_composites_probe_under_pilot_only(penv: PEnv) -> None:
    """Probe mode applies `evoh eval`'s pilot-development rule: a `cg_role: pilot_development` DEV composite runs under
    purpose pilot or reference (every unit an exposure row first, derivation included), never in a confirmatory spec or
    `--mock`; an `unseen_combination` DEV composite stays refused."""
    comp = {"constituents": ["dev-a", "dev-b"], "constituent_hidden_tests": {"dev-a": ["T#a"], "dev-b": ["T#b"]},
            "cg_role": "unseen_combination"}  # the bundle's own role never decides custody: the addendum row does
    for tid in ("pb-t1", "pb-u1"):
        penv.bundles[tid] = _bundle(penv.root / "tasks", tid, composition=comp)
        _java(penv.bundles[tid])
    manifests = [str(m) for m in _frozen_with_addendum(penv.root, [
        {"group_id": "g-pb-t1", "task_ids": ["pb-t1"], "cg_role": "pilot_development"},
        {"group_id": "g-pb-u1", "task_ids": ["pb-u1"], "cg_role": "unseen_combination"}])]
    row = {"kind": "composite2", "constituents": ["dev-a", "dev-b"]}
    seen: list[bool] = []

    def on_hidden(ctx: LP.TaskCtx) -> None:
        seen.append(any(r["task_id"] == "pb-t1" for r in FE.read_jsonl(penv.log)))

    doc = {**penv.spec([penv.task("pb-t1", "DEV", **row)], **ONE), "manifests": manifests}
    run = _probe(penv, doc, hidden=FakeHidden(on_call=on_hidden))
    assert run.result.status == "complete" and seen == [True]  # the exposure row precedes the derivation
    assert {(r["pilot_development"], r["cg_role"]) for r in _rows(penv.out)} == {(True, "pilot_development")}
    assert run.plan.tasks["pb-t1"].pilot_development and not run.plan.tasks["pb-t1"].evaluation_only
    log = FE.read_jsonl(penv.log)
    assert log and all(r["pilot_development"] and r["arm"].startswith("probe:") for r in log)
    for kw, why in (({"purpose": "screening"}, "run only under purpose pilot or reference"),
                    ({"purpose": "confirmatory", "confirmatory": True, "analysis_code_sha256": FROZEN},
                     "never in a confirmatory evaluation")):
        with pytest.raises(FE.EvalSpecError, match=why):
            _plan(penv, {**doc, **kw}, out=penv.root / "probe-x")
    with pytest.raises(FE.EvalSpecError, match="would spend exposures"):
        _plan(penv, doc, out=penv.root / "probe-m", mock=True)
    with pytest.raises(FE.EvalSpecError, match=r"pb-u1 \(an evaluation-only DEV task\)"):
        _plan(penv, {**doc, "tasks": [penv.task("pb-u1", "DEV", **row)]}, out=penv.root / "probe-u")


# ── P2 nothing learns, state versions byte-identical ─────────────────────────────────────────


def test_p2_a_state_version_program_source_is_read_from_a_private_copy_and_verified(penv: PEnv, tmp_path: Path) -> None:
    from core.block_stream import BlockFrozenStreamRunner
    from core.programs import load_program_from_tree

    s = BlockFrozenStreamRunner(out_dir=tmp_path / "stream", require_manifest=False, clock=lambda: 1000.0)
    s.take_block_snapshot(0, "block-000")
    s.commit_block_atomic(0, "block-000", [])
    v = s.current_dir()
    (tmp_path / "stream" / "stream.json").write_text(json.dumps({"identity": {"start_tree": "h0p"}}), encoding="utf-8")
    before = FE.state_tree_digest(v)

    def tamper(program: str, args: Mapping[str, Any], locality: str) -> Mapping[str, Any]:
        for p in (penv.out / "state_views").rglob("commit.json"):
            p.write_text("{}", encoding="utf-8")  # the private view, never the version
        return {}

    doc = penv.spec([penv.task("dev-a", "DEV")], program_source={"state": str(v)}, **ONE)
    run = _probe(penv, doc, runtime=FakeRuntime(tamper))
    assert run.result.status == "complete" and FE.state_tree_digest(v) == before
    assert run.plan.program_tree.tree_source.endswith("no-active-entry:h0p")
    assert run.plan.program_specs[LP.TRIAGE].content_hash == load_program_from_tree(FE.seed_program_tree(), LP.TRIAGE).content_hash
    rec = json.loads((penv.out / "probe.json").read_text())
    assert rec["state_versions"][str(v)] == {"digest_before": before, "digest_after": before, "verified": True}

    def write_version(program: str, args: Mapping[str, Any], locality: str) -> Mapping[str, Any]:
        (v / "learners.json").write_text("{}", encoding="utf-8")
        return {}

    with pytest.raises(FE.StateVersionModified):
        _probe(penv, {**doc, "eval_id": "probe-tamper"}, out=penv.root / "probe-t", runtime=FakeRuntime(write_version))


# ── P4 infrastructure is missing, never 0 ────────────────────────────────────────────────────


def test_p4_infrastructure_failures_are_missing_never_zero(penv: PEnv) -> None:
    doc = penv.spec([penv.task("dev-a", "DEV"), penv.task("dev-b", "DEV")], programs=[LP.TRIAGE, LP.DECODE],
                    localities=["bounded"], replicates=1)
    # A hidden run that is inconclusive: every unit of that task is infra_error (never a completed 0), others run.
    run = _probe(penv, doc, hidden=FakeHidden(status="infra_error"))
    final = _final(penv.out)
    assert {r["status"] for r in final.values()} == {"infra_error"} and not run.runtime.calls
    assert all(r["program_outcome"] is None and r["checks"] == [] and r["subcalls_dispatched"] is None for r in final.values())
    assert run.result.totals["infra_error"] == len(final) and run.result.exit_code == 0
    # --retry-infra-errors re-derives (a failed derivation is never stored) and runs them.
    run = _probe(penv, doc, retry_infra=True)
    assert sorted(run.hidden.calls) == ["dev-a", "dev-b"]
    assert {r["status"] for r in _final(penv.out).values()} <= {"completed", "skipped"}
    shutil.rmtree(penv.out)
    # A derivation that raises, the runtime that raises, a sub-call transport failure: missing, the error type only.
    run = _probe(penv, doc, hidden=FakeHidden(raise_=RuntimeError("mvn died on /held/out/Secret.java")))
    assert {r["status_detail"] for r in _final(penv.out).values()} == {"input derivation failed (RuntimeError)"}
    shutil.rmtree(penv.out)
    run = _probe(penv, doc, runtime=FakeRuntime(lambda p, a, l: {"raise": OSError("worker gone: Secret")}))
    assert {r["status"] for r in _final(penv.out).values() if r["status"] != "skipped"} == {"infra_error"}
    shutil.rmtree(penv.out)
    run = _probe(penv, doc, client=lambda led: FakeClient(led, fail=TimeoutError("socket: Secret")))
    rows = [r for r in _final(penv.out).values() if r["status"] != "skipped"]
    assert {r["status"] for r in rows} == {"infra_error"}
    assert all("failed in transport" in r["status_detail"] for r in rows)
    assert all(r["program_outcome"] is None and r["accepted"] is None for r in rows)  # missing: no outcome
    assert "Secret" not in json.dumps(_rows(penv.out))
    shutil.rmtree(penv.out)
    # A program that fails on its input is a result (the root failed), not infrastructure.
    run = _probe(penv, doc, runtime=FakeRuntime(lambda p, a, l: {"ok": False, "error": "SECRET_MESSAGE_B"}))
    rows = [r for r in _final(penv.out).values() if r["status"] != "skipped"]
    assert {(r["status"], r["program_outcome"], r["status_detail"]) for r in rows} == {
        ("completed", "failed", "the program failed on this input (error)")}  # never the error text
    assert LP.program_failure_kind("Traceback (most recent call last):\n  File \"x\", line 1\nKeyError: 'SECRET'") == "KeyError"
    assert LP.program_failure_kind("program produced no answer") == "no_answer"
    assert LP.program_failure_kind("wall 70.0s exceeded timeout_s=60") == "wall_timeout"


def test_p4_an_unavailable_sandbox_or_credentials_stop_the_run_and_leave_units_pending(penv: PEnv) -> None:
    from core.gateway import ProviderAuthError

    doc = penv.spec([penv.task("dev-a", "DEV"), penv.task("dev-b", "DEV")], **ONE)
    run = _probe(penv, doc, runtime=FakeRuntime(lambda p, a, l: {"ok": False, "sandboxed": False,
                                                                  "error": "sandbox unavailable: bwrap is not installed"}))
    assert (run.result.status, run.result.exit_code, _rows(penv.out)) == ("sandbox_unavailable", 1, [])
    assert run.result.totals["pending"] == 2 and len(run.runtime.calls) == 1
    run = _probe(penv, doc, client=lambda led: FakeClient(led, fail=ProviderAuthError("401")))
    assert (run.result.status, run.result.exit_code, _rows(penv.out)) == ("provider_auth", 4, [])
    run = _probe(penv, doc)
    assert run.result.status == "complete" and run.result.totals["completed"] == 2


# ── P5 spend ─────────────────────────────────────────────────────────────────────────────────


def test_p5_the_guard_runs_before_every_unit_derivation_and_sub_call_and_a_capped_run_resumes(penv: PEnv) -> None:
    kinds: list[str] = []

    class Spy:
        def __init__(self, guard: SpendGuard) -> None:
            self.guard = guard

        def __call__(self, kind: str, label: str) -> None:
            kinds.append(kind)
            self.guard(kind, label)

        def spent(self) -> float:
            return self.guard.spent()

    doc = penv.spec([penv.task("dev-a", "DEV"), penv.task("dev-b", "DEV")], programs=[LP.TRIAGE], localities=["bounded"],
                    replicates=2)
    plan = _plan(penv, doc)
    led = BudgetLedger(UNITS)
    fake = FakeClient(led, cost=0.01)
    spy = Spy(SpendGuard(led, cap_usd=0.045, margin_usd=0.0))
    deps = LP.ProbeDeps(ledger=led, guard=spy, client_factory=lambda: fake, runtime=FakeRuntime(), hidden_runner=FakeHidden(),
                        mode="test", infra_epoch="epoch:test", config_digest=penv.cfg().digest(), apply_hidden=FakeApply())
    res = LP.ProbeEvaluation(plan, deps).run()
    assert (res.status, res.exit_code) == ("spend_capped", 3)
    rows = _rows(penv.out)
    assert [r["status"] for r in rows] == ["completed", "completed", "spend_capped"]
    assert rows[-1]["status_detail"].startswith("the spend cap refused a sub-call")  # mid-unit: its result discarded
    assert kinds[:4] == ["probe_unit", "probe_derive", "probe_subcall", "probe_subcall"]
    assert kinds.count("probe_unit") == 3 and kinds.count("probe_derive") == 2 and len(fake.prompts) == 5
    assert sum(r["cost_usd"] for r in rows[:2]) == pytest.approx(0.04)
    run = _probe(penv, doc, cap=100.0)  # a higher cap: the capped unit and the rest run, nothing twice
    final = _final(penv.out)
    assert run.result.status == "complete" and {r["status"] for r in final.values()} == {"completed"}
    assert len(run.runtime.calls) == 2 and run.hidden.calls == []  # both tasks' inputs were stored by the first run
    # A guard refusal before a unit is a `spend_capped` row and a clean stop (exit 3).
    shutil.rmtree(penv.out)

    def refuse(kind: str, label: str) -> None:
        raise SpendCapReached("cap")

    run = _probe(penv, doc, guard=refuse)
    assert (run.result.status, [r["status"] for r in _rows(penv.out)]) == ("spend_capped", ["spend_capped"])


# ── P6 content-free rows ─────────────────────────────────────────────────────────────────────


def test_p6_rows_are_content_free_and_the_private_record_holds_the_content(penv: PEnv) -> None:
    doc = penv.spec([penv.task("dev-a", "DEV")], programs=[LP.TRIAGE, LP.DECODE, LP.LOCATE], localities=["bounded"],
                    replicates=1)
    run = _probe(penv, doc)
    rows = _rows(penv.out)
    public = "".join((penv.out / n).read_text() for n in ("probe_runs.jsonl", "derivations.jsonl", "probe.json",
                                                          "summary.md", "schedule.jsonl"))
    for s in SECRETS:
        assert s not in public, s
    for r in rows:
        assert set(r) == set(LP.PROBE_ROW_FIELDS) and r["schema"] == LP.PROBE_RUN_SCHEMA
        if r["status"] == "completed":
            assert r["checks"] and all(set(c) == set(LP.PROBE_CHECK_KEYS) for c in r["checks"])
            n = r["subcalls_answered"]
            assert [(c["oracle_passed"], c["semantic"], c["semantic_kind"]) for c in r["checks"]] == [
                (True, False, None), (False, True, "fault_site")][:n]
            assert all((c["prompt_superset"], c["prompt_log_windowed"], c["prompt_sources_included"]) == (False, False, None)
                       for c in r["checks"])  # booleans only (bounded here)
            assert r["program_outcome"] in LP.PROGRAM_OUTCOMES and r["subcalls_refused_deadline"] == 0
            # The fake asks twice: decode declares max_sub_calls 1, so the bridge refuses its second call.
            assert (r["subcalls_dispatched"], r["subcalls_refused"]) == ((1, 1) if r["program"] == LP.DECODE else (2, 0))
            assert (r["checks_linked"], r["checks_semantic"]) == (n, n - 1)
            assert r["cost_usd"] == pytest.approx(0.001 * n) and r["sub_call_model"] == SUB.canonical
            private = json.loads(Path(r["private_record"]).read_text())
            text = json.dumps(private)
            assert "SECRET_TRUTH" in text and "SECRET_ANSWER" in text and "SECRET_REPLY" in text and "SECRET_OUTPUT" in text
            assert private["input"]["args"] and len(private["subcalls"]) == n
            assert oct(Path(r["private_record"]).stat().st_mode & 0o777) == "0o600"
        else:
            assert r["program_outcome"] is None
    assert oct((penv.out / "private").stat().st_mode & 0o777) == "0o700"
    summary = (penv.out / "summary.md").read_text()
    assert "accuracy is computed by the analysis" in summary and "oracle_passed" not in summary
    ev = LP.ProbeEvaluation(run.plan, LP.ProbeDeps(ledger=None, guard=lambda k, l: None, client_factory=lambda: None))
    with pytest.raises(AssertionError, match="probe row fields differ"):
        ev._write_row({**rows[0], "model_answer": "x"})
    done = next(r for r in rows if r["status"] == "completed")
    for bad in ({"program_outcome": "great"}, {"status": "infra_error"}, {"status": "skipped"}, {"program_outcome": None},
                {"status": "ok"}):  # the fixed vocabularies the analysis reads (by split)
        with pytest.raises(AssertionError, match="outside the fixed vocabulary"):
            ev._write_row({**done, **bad})


# ── disk, mock, stream isolation, CLI ────────────────────────────────────────────────────────


def test_unbounded_units_get_the_declared_longer_timeout_and_rows_count_what_bounds_them(penv: PEnv) -> None:
    """Science review H4: an unbounded unit runs with the program's declared `timeout_s` x `unbounded_timeout_factor`
    (declared in the spec, recorded per row and in `probe.json`); rows count the sub-calls refused undispatched past
    the deadline (the real bridge's refusal), carry Q1's prompt flags per check and Q1's triage counts (triage only)."""
    counts = {"records_total": 3, "records_asked": 2, "omitted_failures": 1, "test_classes_total": 1,
              "test_classes_asked": "1"}  # not a count: null

    def behave(program: str, args: Mapping[str, Any], locality: str) -> Mapping[str, Any]:
        return {"late": 2 if locality == "unbounded" else 0, "output": {**counts, "summary": "SECRET_OUTPUT"}}

    doc = penv.spec([penv.task("dev-a", "DEV")], programs=[LP.TRIAGE, LP.DECODE], replicates=1,
                    caps={"decode_messages": 1}, unbounded_timeout_factor=2.5)
    run = _probe(penv, doc, runtime=FakeRuntime(behave))
    declared = {p: run.plan.program_specs[p].limits.timeout_s for p in (LP.TRIAGE, LP.DECODE)}
    assert {(c["program"], c["locality"], c["timeout_s"]) for c in run.runtime.calls} == {
        (p, loc, declared[p] * (2.5 if loc == "unbounded" else 1)) for p in declared for loc in ("bounded", "unbounded")}
    rows = list(_final(penv.out).values())
    assert all(r["timeout_s"] == declared[r["program"]] * (2.5 if r["locality"] == "unbounded" else 1) for r in rows)
    assert {(r["locality"], r["subcalls_refused_deadline"]) for r in rows} == {("bounded", 0), ("unbounded", 2)}
    assert all(r["subcalls_dispatched"] == 2 for r in rows if r["program"] == LP.TRIAGE)  # refusals never dispatched
    for r in rows:
        want = ({**counts, "test_classes_asked": None} if r["program"] == LP.TRIAGE else dict.fromkeys(counts))
        assert {k: r[k] for k in LP.TRIAGE_COUNT_FIELDS} == want
        assert {c["prompt_superset"] for c in r["checks"]} == {r["locality"] == "unbounded"}
    rec = json.loads((penv.out / "probe.json").read_text())
    assert rec["unbounded_timeout_factor"] == 2.5 and rec["timeouts_s"][LP.TRIAGE] == {
        "bounded": declared[LP.TRIAGE], "unbounded": 2.5 * declared[LP.TRIAGE]}
    assert LP.with_timeout(run.plan.program_specs[LP.TRIAGE], 99.0).content_hash == run.plan.program_specs[LP.TRIAGE].content_hash


def test_both_localities_get_the_same_generous_deadline_and_old_specs_resume_unchanged(penv: PEnv) -> None:
    """Pre-Stage-B decision 3: a spec the builder writes gives bounded units the same deadline as unbounded ones (both 3x
    the program's `timeout_s`: the program's wall limit, the sub-call deadline and the per-call timeout), recorded in
    `probe.json`, the dry-run plan and the rows. A spec written before `bounded_timeout_factor` existed keeps factor 1
    for bounded units, and resuming its directory finds the same schedule (the factor never enters the schedule)."""
    built, _report = LP.build_probe_spec(task_ids=["dev-a"], source="tasks", manifests=[penv.manifest],
                                         pool_manifests=[penv.pool], task_roots=[penv.root / "tasks"], purpose="pilot",
                                         replicates=1, seed=3, programs=[LP.TRIAGE, LP.DECODE], caps={"decode_messages": 1})
    assert (built["bounded_timeout_factor"], built["unbounded_timeout_factor"]) == (3, 3)
    doc = {**built, "manifests": [str(penv.manifest)], "pool_manifests": [str(penv.pool)]}
    run = _probe(penv, doc)
    declared = {p: run.plan.program_specs[p].limits.timeout_s for p in (LP.TRIAGE, LP.DECODE)}
    got = {(c["program"], c["locality"], c["timeout_s"], c["per_call_timeout_s"]) for c in run.runtime.calls}
    assert got == {(p, loc, 3 * declared[p], 3 * declared[p]) for p in declared for loc in ("bounded", "unbounded")}
    rows = list(_final(penv.out).values())
    assert {(r["program"], r["locality"], r["timeout_s"]) for r in rows} == {(p, loc, 3 * declared[p]) for p in declared
                                                                            for loc in ("bounded", "unbounded")}
    rec = json.loads((penv.out / "probe.json").read_text())
    assert (rec["bounded_timeout_factor"], rec["unbounded_timeout_factor"]) == (3, 3)
    assert rec["schedule"]["timeout_factors"] == {"bounded": 3, "unbounded": 3}
    assert rec["timeouts_s"][LP.TRIAGE] == {"bounded": 3 * declared[LP.TRIAGE], "unbounded": 3 * declared[LP.TRIAGE]}
    plan = run.plan.describe()
    assert (plan["bounded_timeout_factor"], plan["timeouts_s"][LP.DECODE]["bounded"]) == (3, 3 * declared[LP.DECODE])
    # A spec written before the field: bounded units keep factor 1; the schedule (and its digest) is the same as a spec
    # that differs only by the factor, so an existing directory resumes with nothing refused and nothing re-run.
    old = penv.spec([penv.task("dev-a", "DEV")], programs=[LP.TRIAGE, LP.DECODE], replicates=1, caps={"decode_messages": 1},
                    unbounded_timeout_factor=3, eval_id="probe-old-spec")
    out = penv.root / "probe-old"
    assert LP.parse_probe_spec(old, base_dir=penv.root).bounded_timeout_factor == 1
    assert [u.key for u in _plan(penv, old, out=out).schedule] == [
        u.key for u in _plan(penv, {**old, "bounded_timeout_factor": 3}, out=out).schedule]

    def refuse_after_two(kind: str, label: str) -> None:
        if kind == "probe_unit" and len(FE.read_jsonl(out / "probe_runs.jsonl") if (out / "probe_runs.jsonl").is_file()
                                         else []) >= 2:
            raise SpendCapReached("cap")

    first = _probe(penv, old, out=out, guard=refuse_after_two)
    assert first.result.status == "spend_capped"
    schedule = (out / "schedule.jsonl").read_bytes()
    digest = json.loads((out / "probe.json").read_text())["schedule"]["digest"]
    again = _probe(penv, old, out=out)
    assert again.result.status == "complete" and (out / "schedule.jsonl").read_bytes() == schedule
    rec = json.loads((out / "probe.json").read_text())
    assert rec["schedule"]["digest"] == digest and rec["bounded_timeout_factor"] == 1
    assert all(r["timeout_s"] == declared[r["program"]] * (3 if r["locality"] == "unbounded" else 1)
               for r in _final(out).values())
    assert len(again.runtime.calls) == len(_final(out)) - 2  # the two finished units were not run again


def test_disk_preflight_stops_the_probe_cleanly(penv: PEnv, monkeypatch: pytest.MonkeyPatch) -> None:
    from core.runs import EXIT_DISK_LOW

    doc = penv.spec([penv.task("dev-a", "DEV")], **ONE)
    real = shutil.disk_usage
    with monkeypatch.context() as m:
        m.setattr(shutil, "disk_usage", lambda p: real(p)._replace(free=1 << 30))
        run = _probe(penv, doc, disk_gb=4.0)
    assert (run.result.status, run.result.exit_code, _rows(penv.out), run.hidden.calls) == ("disk_low", EXIT_DISK_LOW, [], [])
    assert _probe(penv, doc, disk_gb=0.001).result.status == "complete"


def test_the_probe_module_stays_outside_the_stream_epoch() -> None:
    from core.infra_identity import HARNESS_DIGEST_EXCLUDED

    assert {"lid_probe.py", "lid_label.py", "lid_probe_analysis.py"} <= HARNESS_DIGEST_EXCLUDED  # tests/test_lid_eval_
    # stream_order.py checks no stream module imports any of them


def test_the_detached_supervisor_counts_finished_probe_units(tmp_path: Path) -> None:
    """`evoh eval probe run --detach` is supervised with `--progress eval_units`: finished probe units are progress."""
    from core.runs import eval_units_done

    rows = [("u1", "spend_capped"), ("u1", "completed"), ("u2", "abstained"), ("u3", "skipped"), ("u4", "infra_error"),
            ("u5", "refused"), ("u6", "completed"), ("u6", "spend_capped")]
    (tmp_path / "probe_runs.jsonl").write_text("".join(json.dumps({"unit_key": k, "status": s}) + "\n" for k, s in rows))
    assert eval_units_done(tmp_path) == 4
    (tmp_path / "runs.jsonl").write_text(json.dumps({"unit_key": "u1", "status": "completed"}) + "\n")
    assert eval_units_done(tmp_path) == 5  # an evaluation directory's own runs are counted apart


def test_cli_probe_spec_and_dry_run(penv: PEnv, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    from core.eval_cli import main

    monkeypatch.setenv("EVOH_ALLOW_RAM_RUNS", "1")
    spec_path = penv.root / "probe.json"
    assert main(["eval", "probe", "spec", "--out", str(spec_path), "--purpose", "pilot", "--from", "tasks", "--task", "dev-a",
                 "--task", "pr-a", "--manifest", str(penv.manifest), "--pool-manifest", str(penv.pool), "--task-root",
                 str(penv.root / "tasks"), "--program", LP.TRIAGE, "--locality", "bounded", "--decode-messages", "2",
                 "--input-source", "hidden_log", "--input-source", "public_probe", "--cache-root", str(penv.root / "cit")]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["tasks"] == 2 and report["programs"] == [LP.TRIAGE] and report["caps"]["decode_messages"] == 2
    doc = json.loads(spec_path.read_text())
    assert doc["replicates"] == 2 and doc["public_probe"] == {"cache_roots": [str((penv.root / "cit").resolve())], "attempts": 1}
    assert (doc["replicates_by_program"], doc["replicates_scope"]) == ({LP.TRIAGE: 4}, "composite_clusters")
    assert main(["eval", "probe", "spec", "--out", str(penv.root / "plain.json"), "--purpose", "pilot", "--from", "tasks",
                 "--task", "dev-a", "--manifest", str(penv.manifest), "--pool-manifest", str(penv.pool), "--task-root",
                 str(penv.root / "tasks"), "--no-replicate-override", "--locate-fix-targets", "1"]) == 0
    capsys.readouterr()
    plain = json.loads((penv.root / "plain.json").read_text())
    assert "replicates_by_program" not in plain and plain["caps"]["locate_fix_targets"] == 1
    # Both localities' deadline factors are written out (decision 3: the same generous deadline by default).
    assert (doc["bounded_timeout_factor"], doc["unbounded_timeout_factor"]) == (3, 3) == (
        plain["bounded_timeout_factor"], plain["unbounded_timeout_factor"])
    assert main(["eval", "probe", "spec", "--out", str(penv.root / "b1.json"), "--purpose", "pilot", "--from", "tasks",
                 "--task", "dev-a", "--manifest", str(penv.manifest), "--pool-manifest", str(penv.pool), "--task-root",
                 str(penv.root / "tasks"), "--bounded-timeout-factor", "1"]) == 0
    capsys.readouterr()
    assert json.loads((penv.root / "b1.json").read_text())["bounded_timeout_factor"] == 1
    doc["manifests"], doc["pool_manifests"] = [str(penv.manifest)], [str(penv.pool)]
    spec_path.write_text(json.dumps(doc))
    out = penv.root / "probe-out"
    assert main(["eval", "probe", "run", "--spec", str(spec_path), "--out", str(out), "--dry-run", "--cap-usd", "1"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["status"] == "planned" and plan["units"] == 2 * (1 + 2) * 1 * 2 and plan["sub_call_model"]
    assert not out.exists()  # a dry run writes nothing
    assert main(["eval", "probe", "run", "--spec", str(spec_path), "--out", str(out), "--dry-run"]) == 2
    assert "spend cap" in json.loads(capsys.readouterr().out)["error"]
    assert main(["eval", "probe", "run", "--spec", str(spec_path), "--out", str(out), "--mock", "--dry-run"]) == 2
    assert "DEV tasks only" in json.loads(capsys.readouterr().out)["error"]


def test_cli_probe_detach_supervises_with_the_unit_progress_measure(penv: PEnv, capsys: pytest.CaptureFixture[str],
                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    """`evoh eval probe run --detach` plans in the foreground (`--dry-run`, a child process), then starts the supervisor on
    `python -m core.eval_cli eval probe run ...` with the finished-units progress measure."""
    import core.runs as RUNS
    from core.eval_cli import main

    monkeypatch.setenv("EVOH_ALLOW_RAM_RUNS", "1")
    got: dict[str, Any] = {}

    def fake_start(out: Path, cmd: Any, **kw: Any) -> dict[str, Any]:
        got.update(cmd=list(cmd), **kw)
        return {"status": "detached", "out_dir": str(out)}

    monkeypatch.setattr(RUNS, "start_supervisor", fake_start)
    spec_path = penv.root / "probe.json"
    spec_path.write_text(json.dumps(penv.spec([penv.task("dev-a", "DEV")], **ONE)))
    out = penv.root / "detached"
    assert main(["eval", "probe", "run", "--spec", str(spec_path), "--out", str(out), "--detach"]) == 2  # no cap: refused
    assert "spend cap" in json.loads(capsys.readouterr().out)["detail"] and not got
    assert main(["eval", "probe", "run", "--spec", str(spec_path), "--out", str(out), "--cap-usd", "1", "--detach"]) == 0
    capsys.readouterr()
    i = got["cmd"].index("core.eval_cli")
    assert got["progress"] == "eval_units" and got["cmd"][i + 1:i + 4] == ["eval", "probe", "run"]
    assert "--detach" not in got["cmd"] and "--cap-usd" in got["cmd"]


# ── the real program runtime on a DEV Gson workspace ─────────────────────────────────────────

GSON_TASKS = FE.REPO_ROOT / "work" / "evoh-a-pilot" / "tasks"
GSON_DEV = "gson-e83ef91dc7"
GSON_LOG = "\n".join([
    "[ERROR] Tests run: 1, Failures: 1, Errors: 0, Skipped: 0, Time elapsed: 0.1 s <<< FAILURE! -- in com.google.gson.GsonTest",
    "[ERROR] com.google.gson.GsonTest.testProbe -- Time elapsed: 0.01 s <<< FAILURE!",
    "java.lang.AssertionError: expected:<1> but was:<2>",
    "\tat com.google.gson.Gson.toJson(Gson.java:100)",
    "\tat com.google.gson.GsonTest.testProbe(GsonTest.java:10)", "", "[INFO] Results:", ""])


@pytest.mark.skipif(shutil.which("bwrap") is None, reason="bubblewrap missing")
@pytest.mark.skipif(not (GSON_TASKS / GSON_DEV / "workspace").is_dir(), reason="the recorded DEV Gson bundle is missing")
def test_real_seed_programs_in_the_sandbox_on_a_dev_workspace(penv: PEnv) -> None:
    """The real `ProgramRuntime` with the seed programs: the derived arguments are accepted, every sub-call passes the
    unit's client (counted, costed, kept private), rows stay content-free."""
    b = penv.bundles["dev-b"]
    shutil.rmtree(b / "workspace")
    shutil.copytree(GSON_TASKS / GSON_DEV / "workspace", b / "workspace")

    rel = "gson/src/main/java/com/google/gson/Gson.java"
    lines = (b / "workspace" / rel).read_text(encoding="utf-8").splitlines()
    at = lines.index("  public String toJson(Object src) {") + 5  # `return toJson(src, src.getClass());`
    (b / "hidden" / "reference_fix.patch").write_text("\n".join([
        f"diff --git a/{rel} b/{rel}", f"--- a/{rel}", f"+++ b/{rel}", f"@@ -{at},1 +{at},1 @@", f"-{lines[at - 1]}",
        f"+{lines[at - 1].replace('src.getClass()', 'src.getClass() /* fixed */')}", ""]), encoding="utf-8")

    def hidden(ctx: LP.TaskCtx) -> LP.LogSet:
        p = ctx.private_dir / "hidden.log"
        p.write_text(GSON_LOG.replace("Gson.java:100", f"Gson.java:{at}"), encoding="utf-8")
        return LP.LogSet("ok", (p,), origin="hidden_run")

    doc = penv.spec([penv.task("dev-b", "DEV")], programs=[LP.TRIAGE, LP.DECODE, LP.LOCATE], replicates=1,
                    caps={"decode_messages": 1, "locate_fix_targets": 1, "locate_rule_top": 1})
    plan = _plan(penv, doc)
    led = BudgetLedger(UNITS)
    fake = FakeClient(led, reply="CATEGORY: ASSERTION_FAILURE\nFRAME: Gson.toJson\nANSWER: yes")
    deps = LP.ProbeDeps(ledger=led, guard=SpendGuard(led, cap_usd=10.0, margin_usd=0.0), client_factory=lambda: fake,
                        hidden_runner=hidden, mode="test", infra_epoch="epoch:test", config_digest=penv.cfg().digest(),
                        apply_hidden=FakeApply())
    res = LP.ProbeEvaluation(plan, deps).run()
    rows = list(_final(penv.out).values())
    assert res.status == "complete" and {r["status"] for r in rows} <= {"completed", "abstained"}, \
        [(r["unit_key"], r["status"], r["status_detail"]) for r in rows]
    assert {r["program"] for r in rows} == {LP.TRIAGE, LP.DECODE, LP.LOCATE}
    assert {r["locate_input_source"] for r in rows if r["program"] == LP.LOCATE} == {"fix_target", "rule_top"}
    derived = json.loads((penv.out / "private" / "inputs" / "dev-b" / "hidden_log" / "inputs.json").read_text())
    assert [i["args"]["method_name"] for i in derived["inputs"][LP.LOCATE]] == ["toJson(Object)", "toJson(Object)"]
    assert sum(int(r["subcalls_dispatched"] or 0) for r in rows) == len(fake.prompts) > 0
    for r in rows:
        assert r["program_outcome"] in LP.PROGRAM_OUTCOMES and all(set(c) == set(LP.PROBE_CHECK_KEYS) for c in r["checks"])
        assert "expected:<1>" not in json.dumps(r) and "Gson.java:100" not in json.dumps(r)
    unb = [r for r in rows if r["locality"] == "unbounded" and r["program"] == LP.TRIAGE]
    assert unb and all(c["locality"] == "unbounded" for r in unb for c in r["checks"])


# ── slow: `evoh eval probe run --mock` end to end ────────────────────────────────────────────


GSON_FAULT_TASKS = FE.REPO_ROOT / "work" / "evoh-p-track" / "tasks"
GSON_FAULT_DEV = "gson-fault-27c39d9537"  # a DEV fault task: a reference fix and its validated target method


@pytest.mark.skipif(os.environ.get("EVOH_SKIP_SLOW") == "1", reason="real OpenCode + Maven (EVOH_SKIP_SLOW=1)")
@pytest.mark.skipif(not (GSON_TASKS / GSON_DEV).is_dir() or not (GSON_FAULT_TASKS / GSON_FAULT_DEV).is_dir(),
                    reason="recorded Gson DEV bundles missing")
@pytest.mark.skipif(shutil.which("bwrap") is None, reason="bubblewrap missing")
def test_slow_probe_run_mock_on_two_dev_gson_tasks(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """`evoh eval probe run --mock` on two ordinary DEV tasks with the default caps: the real sandboxed hidden run per
    task, the real hidden test tree (`git apply` in the kernel sandbox) for triage, the real programs, mock sub-calls
    behind real OpenCode. A real-commit task has no reference fix (its fix-target slots are skipped); the fault task's
    fix targets start with its validated target method."""
    from core.eval_cli import main
    from core.gateway import DEFAULT_OPENCODE_BIN

    if not DEFAULT_OPENCODE_BIN.is_file():
        pytest.skip("opencode v2.4.4 binary missing")
    tasks = tmp_path / "tasks"
    for root, tid in ((GSON_TASKS, GSON_DEV), (GSON_FAULT_TASKS, GSON_FAULT_DEV)):
        shutil.copytree(root / tid, tasks / tid, ignore=shutil.ignore_patterns("hidden_eval_logs", "t0_baseline", "target"))
    spec = {"schema": LP.PROBE_SPEC_SCHEMA, "eval_id": "probe-mock-rehearsal", "purpose": "reference", "seed": 1,
            "replicates": 1, "pool_manifests": [], "programs": [LP.TRIAGE, LP.DECODE, LP.LOCATE],
            "replicates_by_program": {LP.TRIAGE: 4}, "replicates_scope": "composite_clusters",
            "tasks": [{"task_id": t, "bundle": str(tasks / t), "split": "DEV"} for t in (GSON_DEV, GSON_FAULT_DEV)]}
    spec_path = tmp_path / "probe-spec.json"
    spec_path.write_text(json.dumps(spec))
    out = tmp_path / "probe"
    rc = main(["eval", "probe", "run", "--spec", str(spec_path), "--out", str(out), "--mock", "--parallel", "2"])
    summary = json.loads(capsys.readouterr().out)
    rows = list(LP.final_probe_rows(FE.read_jsonl(out / "probe_runs.jsonl")).values())
    assert rc == 0 and summary["status"] == "complete", (summary, [(r["unit_key"], r["status"], r["status_detail"]) for r in rows])
    per_task = (1 + 4 + 2) * 2  # triage 1, decode 4, locate 2 fix targets (rule_top off); two localities; no composite
    assert len(rows) == 2 * per_task and {r["status"] for r in rows} <= {"completed", "abstained", "skipped"}
    assert {r["locate_input_source"] for r in rows if r["program"] == LP.LOCATE} == {"fix_target"}
    factor = json.loads(spec_path.read_text()).get("unbounded_timeout_factor", LP.DEFAULT_UNBOUNDED_TIMEOUT_FACTOR)
    assert all(r["timeout_s"] > 0 and isinstance(r["subcalls_refused_deadline"], int) for r in rows if r["status"] == "completed")
    by_loc = {(r["program"], r["locality"]): r["timeout_s"] for r in rows}
    assert all(by_loc[(p, "unbounded")] == factor * by_loc[(p, "bounded")] for p, _ in by_loc)
    assert all(isinstance(r["records_total"], int) for r in rows if r["program"] == LP.TRIAGE and r["status"] == "completed") \
        or all(r["records_total"] is None for r in rows)  # Q1's triage counts, once its program reports them
    derivation = {d["task_id"]: d for d in FE.read_jsonl(out / "derivations.jsonl")}
    assert {t: d["status"] for t, d in derivation.items()} == {GSON_DEV: "ok", GSON_FAULT_DEV: "ok"}
    assert derivation[GSON_DEV]["locate_inputs"]["fix_target"] == 0
    assert derivation[GSON_DEV]["unavailable"]["locate_entry_points:fix_target"] == "no reference fix in the bundle"
    fault = json.loads((out / "private" / "inputs" / GSON_FAULT_DEV / "hidden_log" / "inputs.json").read_text())
    first = fault["inputs"][LP.LOCATE][0]
    assert (first["index"], first["meta"]["locate_input_source"], first["args"]) == (
        0, "fix_target", {"class_name": "com.google.gson.JsonPrimitive", "method_name": "getAsBoolean()", "same_change": True})
    triage = [r for r in rows if r["program"] == LP.TRIAGE]
    assert triage and all(r["test_sources"] == "hidden" for r in triage)
    assert all(r["test_sources"] is None for r in rows if r["program"] != LP.TRIAGE)
    assert any(r["status"] in ("completed", "abstained") for r in triage)
    hidden_logs = list((out / "private" / "inputs" / GSON_DEV / "hidden_log").glob("sig_*.log"))
    assert hidden_logs and "Tests run" in hidden_logs[0].read_text()  # the real sandboxed hidden run on the start state
    assert all(r["cost_usd"] in (0.0, None) and r["sub_call_model"] == "evoh-mock/mock-model" for r in rows)
    assert sum(int(r["subcalls_dispatched"] or 0) for r in rows) > 0  # mock sub-calls went through real OpenCode
    rec = json.loads((out / "probe.json").read_text())
    assert rec["mode"] == "mock" and rec["status"] == "complete" and rec["infra_epoch"].startswith("epoch:")
    assert not (out / "ws").exists() or not any((out / "ws").iterdir())  # workspace copies removed
    assert not any((tasks / t / "hidden_eval_logs").exists() for t in (GSON_DEV, GSON_FAULT_DEV))  # nothing in the bundles
    assert main(["eval", "probe", "run", "--spec", str(spec_path), "--out", str(out), "--mock"]) == 0  # a resume runs nothing
    capsys.readouterr()
    assert len(FE.read_jsonl(out / "probe_runs.jsonl")) == 2 * per_task

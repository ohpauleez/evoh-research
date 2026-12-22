"""`evoh eval` frozen evaluation runner (P1, `core/frozen_eval.py`, `core/eval_cli.py`): critical properties E1-E6.

Fast tests run the real planner and runner with synthetic task bundles (valid `task_meta.json`, no Maven), synthetic
split and pool manifests, a real published state version built by `BlockFrozenStreamRunner`, and a fake executor
launcher (the `launcher_factory` seam). Each critical property has a test that fails without its guard:

- E1 nothing learns: `test_e1_*`; E2 frozen state: `test_e2_*`; E3 exposure: `test_e3_*`; E4 schedule: `test_e4_*`;
  E5 missing, never 0: `test_e5_*`; E6 spend cap and resume: `test_e6_*`.
- Stream equivalence of the executor configuration (differential against `evo_runner.EvoTaskRunner`):
  `test_executor_settings_equal_the_stream_main_arm`, `test_launcher_configuration_equals_the_stream_main_arm`.

The slow end-to-end test runs `evoh eval run --mock` on two DEV Gson tasks with real OpenCode and Maven (zero spend).
No held-out bundle is opened anywhere: HOLDOUT and PROSPECTIVE routing uses synthetic bundles and manifests.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
import json
import os
from pathlib import Path
import shutil
import sys
import threading
import types
from typing import Any, Callable, Mapping

import pytest

from core import frozen_eval as FE
from core.config import ModelRef, resolve_config
from core.ledger import BudgetLedger, ObservableUnits, ReservationState
from core.pilot import SpendGuard
from core.records import SignalRecord, SignalStatus, SignalTag, SplitKind
from core.substrate_v2 import Install, RunView
from core.tasks import split_to_hidden_evidence_class

MOCK = ModelRef(provider_id="evoh-mock", model_id="mock-model")
ROLES = {r: MOCK for r in ("executor", "program_sub", "rlm_root", "rlm_sub", "reflector")}
EXECUTOR = FE.ExecutorConfig(model=MOCK, roles=ROLES)
UNITS = ObservableUnits(requests=10**6, max_output_tokens=10**9, wall_seconds=10**7)
# The research records as the module defines them (tests patch the module defaults to private paths).
RESEARCH_FREEZE_PATH = FE.DEFAULT_FREEZE_PATH
RESEARCH_EXPOSURE_LOG = FE.DEFAULT_EXPOSURE_LOG


# ── fixtures ─────────────────────────────────────────────────────────────────────────────────


def _bundle(root: Path, tid: str, *, composition: Mapping[str, Any] | None = None) -> Path:
    """A synthetic Maven bundle the adapter loads (`PreparedJavaTask`); the fake launcher never builds it."""
    b = root / tid
    (b / "workspace").mkdir(parents=True)
    (b / "hidden").mkdir()
    (b / "workspace" / "README.md").write_text(f"synthetic start state of {tid}\n", encoding="utf-8")
    for name in ("brief_hard.md", "brief_easy.md"):
        (b / name).write_text(f"Fix the reported failure in {tid}.\n", encoding="utf-8")
    vs: dict[str, Any] = {}
    if composition is not None:
        (b / "hidden" / "composition.json").write_text(json.dumps(composition), encoding="utf-8")
        vs = {"source": "composed", "composition": {"constituents": list(composition["constituents"])}}
    meta = {"task_id": tid, "repository": "synthetic", "commit_sha": "c" * 40, "parent_sha": "p" * 40,
            "timestamp": "2026-01-01T00:00:00Z", "bundle_dir": str(b), "workspace_dir": str(b / "workspace"),
            "hidden_dir": str(b / "hidden"), "reference_patch_path": str(b / "hidden" / "reference_tests.patch"),
            "reference_test_files": [], "reference_test_classes": [], "main_files": [], "maven_module": None,
            "start_source_fingerprint": "fp", "brief_easy_path": str(b / "brief_easy.md"),
            "brief_hard_path": str(b / "brief_hard.md"), "parent_failure_excerpt": "", "validation_summary": vs}
    (b / "task_meta.json").write_text(json.dumps(meta), encoding="utf-8")
    return b


def _manifest(path: Path, rows: list[tuple[str, str, str]], extra: Mapping[str, Mapping[str, Any]] | None = None) -> Path:
    """A split manifest (user-manifest kind, any split) from `(task_id, split, group_id)` rows; `extra` adds fields to
    the row of a task id (e.g. `learning_eligible: false`, as P2's DEV-composites addendum marks them)."""
    groups: dict[tuple[str, str], list[str]] = {}
    for tid, split, gid in rows:
        groups.setdefault((gid, split), []).append(tid)
    doc = {"kind": "evoh.user_manifest/v1", "protocol_id": "synthetic", "manifest_sha256": "0" * 64, "excluded": [],
           "assignments": [{"group_id": g, "split": s, "task_ids": ids, "source": "synthetic", "band": "band",
                            "representative_time": "2026-01-01T00:00:00Z",
                            **{k: v for t in ids for k, v in (extra or {}).get(t, {}).items()}}
                           for (g, s), ids in groups.items()]}
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


def _pool(path: Path, rows: list[dict[str, Any]]) -> Path:
    """A pool manifest in P2's sealed format (`rows`)."""
    path.write_text(json.dumps({"schema": FE.POOL_MANIFEST_SCHEMA, "split": "PROSPECTIVE", "rows": rows}), encoding="utf-8")
    return path


def _cfg(log: Path | None = None, *, mechanisms: Mapping[str, bool] | None = None, **paths: Any) -> Any:
    """A hermetic configuration: no research manifests, no held-out exposure record unless given, the exposure log `log`
    (`[paths] eval_exposure_log`)."""
    override: dict[str, Any] = {"paths": {"manifests": [], "heldout_exposure": "",
                                          **({"eval_exposure_log": str(log)} if log is not None else {}), **paths}}
    if mechanisms:
        override["mechanisms"] = dict(mechanisms)
    return resolve_config(protocol_override=override)


FROZEN = "ab" * 32  # the analysis-code hash of the test freeze record


@pytest.fixture(autouse=True)
def _research_records_untouched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """No test reaches the research exposure log or freeze record: their defaults point into the test's directory, and
    nothing may be written to the default log (every test names its log through `[paths] eval_exposure_log`). The
    evaluation-code digest is pinned for the test: other packages edit the analysis modules while these tests run, and
    a confirmatory resume refuses a changed digest (that guard has its own test)."""
    import core.infra_identity as II

    default_log = tmp_path / "default-exposure-log-unused.jsonl"
    monkeypatch.setattr(FE, "DEFAULT_EXPOSURE_LOG", default_log)
    monkeypatch.setattr(FE, "DEFAULT_FREEZE_PATH", tmp_path / "default-freeze-absent.json")
    pinned = II.evaluation_code_sha256()
    monkeypatch.setattr(II, "evaluation_code_sha256", lambda *a, **k: pinned)
    yield
    assert not default_log.exists()


@dataclass
class Env:
    root: Path
    bundles: dict[str, Path]
    manifest: Path
    pool: Path
    log: Path
    freeze: Path

    def task(self, tid: str, split: str, **kw: Any) -> dict[str, Any]:
        return {"task_id": tid, "bundle": str(self.bundles[tid]), "split": split, **kw}

    def spec(self, tasks: list[dict[str, Any]], arms: list[dict[str, Any]], **kw: Any) -> dict[str, Any]:
        return {"schema": FE.SPEC_SCHEMA, "purpose": "pilot", "seed": 7, "replicates": 1, "tasks": tasks, "arms": arms,
                "manifests": [str(self.manifest)], "pool_manifests": [str(self.pool)], **kw}

    def conf(self, tasks: list[dict[str, Any]], arms: list[dict[str, Any]], **kw: Any) -> dict[str, Any]:
        """A confirmatory spec with the frozen analysis-code hash (what HOLDOUT, the confirmatory panel and
        evaluation-only DEV tasks need)."""
        return self.spec(tasks, arms, **{"purpose": "confirmatory", "confirmatory": True, "analysis_code_sha256": FROZEN, **kw})

    def cfg(self, **kw: Any) -> Any:
        return _cfg(self.log, **kw)


@pytest.fixture
def env(tmp_path: Path) -> Env:
    tasks = tmp_path / "tasks"
    ids = ("dev-a", "dev-b", "ho-a", "ho-b", "vault-a", "pr-a", "pr-c", "pr-p", "pr-x", "pr-y")
    bundles = {tid: _bundle(tasks, tid) for tid in ids}
    bundles["dev-ab"] = _bundle(tasks, "dev-ab", composition={
        "constituents": ["dev-a", "dev-b"], "constituent_hidden_tests": {"dev-a": ["T#a"], "dev-b": ["T#b"]}})
    manifest = _manifest(tmp_path / "manifest.json", [
        ("dev-a", "DEV", "g-dev-a"), ("dev-b", "DEV", "g-dev-b"), ("dev-ab", "DEV", "g-dev-ab"),
        ("ho-a", "HOLDOUT", "g-ho-a"), ("ho-b", "HOLDOUT", "g-ho-b"), ("vault-a", "VAULT", "g-vault-a")],
        extra={"dev-ab": {"learning_eligible": False}})
    pool = _pool(tmp_path / "pool.json", [
        {"task_id": "pr-a", "group_id": "g-pr-a", "panel": "pilot", "kind": "single"},
        {"task_id": "pr-c", "group_id": "g-pr-c", "panel": "confirmatory", "kind": "single"},
        {"task_id": "pr-p", "group_id": "g-pr-p", "panel": "probe_only", "kind": "single"},
        {"task_id": "pr-x", "group_id": "g-pr-x", "panel": "pilot", "kind": "composite2", "constituents": ["pr-a", "pr-c"],
         "ancestry_group_ids": ["g-pr-a", "g-pr-c"]},
        {"task_id": "pr-y", "group_id": "g-pr-y", "panel": "pilot", "kind": "composite2", "constituents": ["pr-a", "pr-c"]}])
    freeze = tmp_path / "freeze.json"
    freeze.write_text(json.dumps({"schema": "evoh.lid_eval_freeze/v1", "analysis_code_sha256": FROZEN}), encoding="utf-8")
    return Env(tmp_path, bundles, manifest, pool, tmp_path / "exposures.jsonl", freeze)


def _evidence(task_id: str, rule: str) -> Any:
    from core.archive import derive_generic_candidate
    from core.block_stream import StagedTaskArtifacts

    cand = derive_generic_candidate({"guardrails.md": rule}, fix_identifiers=(), splitter_fn=lambda _: [], task_id=task_id)
    return StagedTaskArtifacts.from_dict({
        "task_id": task_id, "group_id": f"g:{task_id}", "task_time": 1.0, "split": "DEV", "ok": True, "t0_passed": True,
        "hidden_quality": 1.0, "base_run_outcomes": [0.0, 0.0], "parent_decision": {"action": "h0"},
        "b3_decision": {"agg_k": 1, "randomized": True, "features": {}},
        "derived_candidate": cand.to_dict(), "reexecution": {"tree_id": cand.tree_id, "outcomes": [1.0, 1.0]},
    })


@pytest.fixture
def frozen_state(tmp_path: Path) -> Path:
    """A published state version (`<stream>/state/v0001`) with one active archive entry and an experience bank."""
    from core.block_stream import BlockFrozenStreamRunner

    s = BlockFrozenStreamRunner(out_dir=tmp_path / "stream", require_manifest=False, clock=lambda: 1000.0)
    s.take_block_snapshot(0, "block-000")
    s.commit_block_atomic(0, "block-000", [_evidence("first", "- First retained rule.\n")])
    v = s.current_dir()
    assert v.name == "v0001" and (v / "experience_bank").is_dir()
    return v


@pytest.fixture
def seed_tree(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """H0p's seed programs: P3's `core.programs.seed_program_tree()` when present, else a stand-in built the same way
    from the pre-existing seed program."""
    import core.programs as P

    real = getattr(P, "seed_program_tree", None)
    if real is not None:
        return dict(real())
    tree = {f"programs/locate_entry_points/{f}": (P.SEED_PROGRAMS_DIR / "locate_entry_points" / f).read_text(encoding="utf-8")
            for f in ("program.py", "PROGRAM.md")}
    monkeypatch.setattr(P, "seed_program_tree", lambda: dict(tree), raising=False)
    return tree


def test_p3_interface_assumptions_hold_when_present() -> None:
    """The interfaces this runner assumes of P3 (`seed_program_tree()`, the locality modes) match when they exist."""
    import core.programs as P

    if hasattr(P, "LOCALITY_MODES"):
        assert tuple(P.LOCALITY_MODES) == FE.PROGRAM_LOCALITIES
        assert FE.program_locality_supported()
    if hasattr(P, "seed_program_tree"):
        tree = P.seed_program_tree()
        assert tree == FE.seed_program_tree() and all(k.startswith("programs/") or k == FE.HOOKS_POLICY_PATH for k in tree)
        assert {k.split("/")[1] for k in tree if k.startswith("programs/")} == set(
            getattr(P, "SEED_PROGRAM_NAMES", {k.split("/")[1] for k in tree if k.startswith("programs/")}))
    hooks = pytest.importorskip("core.c11_hooks")
    assert FE.HOOKS_POLICY_PATH == hooks.TREE_C11_HOOKS_REL  # the policy path Q2a's sidecar reads
    assert FE.hooks_supported()


def test_hooks_support_is_the_sidecars_behaviour_not_its_text(monkeypatch: pytest.MonkeyPatch) -> None:
    """`hooks_supported()` (code review L3) runs a throwaway sidecar: a sidecar that ignores `c11_hooks: false`, an
    envelope that keeps the hooks' demand with it, or a sidecar that cannot start is unsupported (an `h0p-nohooks` arm
    is then refused), whatever the source text says."""
    import core.sidecar as SC

    assert FE.hooks_supported()
    real_env = SC.plan_subcall_envelope
    with monkeypatch.context() as m:
        m.setattr(SC.SidecarApp, "_load_hooks", lambda self: setattr(self, "hooks_provenance", {"source": "delivered"}))
        assert not FE.hooks_supported()
    with monkeypatch.context() as m:
        m.setattr(SC, "plan_subcall_envelope", lambda forced, **kw: real_env(
            {k: v for k, v in forced.items() if k != FE.HOOKS_SETTING}, **kw))
        assert not FE.hooks_supported()
    with monkeypatch.context() as m:
        m.setattr(SC.SidecarApp, "__init__", lambda self, **kw: (_ for _ in ()).throw(OSError("no sidecar")))
        assert not FE.hooks_supported()
    assert FE.hooks_supported()


# ── fake launcher ────────────────────────────────────────────────────────────────────────────


@dataclass
class Behaviour:
    t0: bool | None = True
    hidden: str | None = "passed"  # SignalStatus value, or None: no hidden evaluation
    f2p: tuple[int, int] = (2, 2)
    evaluable: bool = True
    error: str = ""
    ok: bool = True
    raise_: BaseException | None = None
    cost_usd: float | None = None
    program_calls: list[dict[str, Any]] | None = None
    side_effect: Callable[[Path, Mapping[str, Any]], None] | None = None
    per_test: dict[str, str] = field(default_factory=lambda: {"T#a": "passed"})


class FakeFactory:
    """`launcher_factory` seam: launchers behaving like `JavaOpencodeLauncher` for the runner."""

    def __init__(self, behave: Callable[[str, str], Behaviour] | None = None,
                 on_call: Callable[[str, str, str, Path], None] | None = None) -> None:
        self.behave = behave or (lambda task, arm: Behaviour())
        self.on_call = on_call
        self.calls: list[dict[str, Any]] = []
        self.built: list[dict[str, Any]] = []
        self.returned: dict[str, tuple[Any, RunView]] = {}  # run id -> (launcher, the RunView it returned)
        self.lock = threading.Lock()
        self.ledger: Any = None

    def __call__(self, *, task: Any, adapter: Any, arm: str, split: SplitKind, settings_fn: Any, c10: bool, features: bool,
                 workspace_root: Path) -> "FakeLauncher":
        with self.lock:
            self.built.append({"arm": arm, "split": split, "c10": c10, "features": features, "task_id": task.task_id})
        return FakeLauncher(self, arm, split, settings_fn, c10, features)


@dataclass
class FakeLauncher:
    factory: FakeFactory
    arm: str
    split: SplitKind
    settings_fn: Any
    c10: bool
    features: bool
    hidden_signals_by_run: dict[str, SignalRecord] = field(default_factory=dict)
    signals_by_run: dict[str, Any] = field(default_factory=dict)
    traces_by_run: dict[str, Any] = field(default_factory=dict)
    adapter: Any = None
    step_cap: int = 128
    wall_timeout_s: int = 1500

    def ensure_baseline(self) -> None:
        return None

    def __call__(self, task_ref: str, install: Install, run_id: str, run_dir: Path, timeout: int, round_index: int | None = None) -> RunView:
        run_dir = Path(run_dir)
        run_dir.mkdir(parents=True, exist_ok=True)
        b = self.factory.behave(task_ref, self.arm)
        settings = dict(self.settings_fn(run_dir, install)) if self.settings_fn is not None else {}
        with self.factory.lock:
            self.factory.calls.append({"task": task_ref, "arm": self.arm, "run_id": run_id, "tree": dict(install.tree),
                                       "settings": settings, "split": self.split, "c10": self.c10, "features": self.features})
        if self.factory.on_call is not None:
            self.factory.on_call(task_ref, self.arm, run_id, run_dir)
        if b.raise_ is not None:
            raise b.raise_
        if b.cost_usd is not None:
            led = self.factory.ledger
            res = led.reserve(ObservableUnits(requests=1, max_output_tokens=1, wall_seconds=1.0), role="executor",
                              purpose=f"episode:{run_id}", task_id=task_ref, run_id=run_id)
            led.dispatch(res.reservation_id, model="mock")
            led.finish(res.reservation_id, outcome=ReservationState.SETTLED, copilot_cost_usd=b.cost_usd)
        if b.program_calls is not None:
            sess = run_dir / "evoh" / "repos" / "r" / "sessions"
            sess.mkdir(parents=True)
            (sess / "s.json").write_text(json.dumps({"program_calls": b.program_calls}), encoding="utf-8")
        if b.side_effect is not None:
            b.side_effect(run_dir, settings)
        traj = run_dir / "trajectory.md"
        traj.write_text(f"# {run_id}\n<ev:{run_id}:1:aa> ACTION shell edit\n", encoding="utf-8")
        if b.hidden is not None:
            passed, total = b.f2p
            self.hidden_signals_by_run[run_id] = SignalRecord(
                signal_id=f"sig:{run_id}:hidden", run_id=run_id, signal_kind="hidden_reference_tests", producer="fake",
                producer_version="1", command="", config_hash="", source_fingerprint="", dependency_fingerprint="",
                coverage="", status=SignalStatus(b.hidden), tag=SignalTag.HARNESS_ADDED,
                evidence_class=split_to_hidden_evidence_class(self.split),
                findings=({"f2p_total": total, "f2p_passed": passed, "p2p_regressions": [], "evaluable": b.evaluable,
                           "per_test": dict(b.per_test)},))
        rv = RunView(label=run_id, run_id=run_id, run_dir=run_dir, ok=b.ok, delivered=True,
                     harness_fingerprint=install.fingerprint, deliverable_text="diff --git a/A b/A\n", cost_usd=b.cost_usd,
                     t0_mandatory_passed=b.t0, trajectory_path=traj, error=b.error, executor_settings=settings,
                     steps=3, wall_seconds=1.5)
        with self.factory.lock:
            self.factory.returned[run_id] = (self, rv)
        return rv


def _plan(env: Env, spec_doc: Mapping[str, Any], *, out: Path | None = None, cfg: Any = None, mock: bool = False,
          freeze_path: Path | None = None) -> FE.EvalPlan:
    path = env.root / "spec.json"
    path.write_text(json.dumps(spec_doc), encoding="utf-8")
    _doc, spec = FE.load_spec(path)
    out = out or env.root / "eval"
    return FE.plan_evaluation(spec, out, config=cfg or env.cfg(), views_root=out / "state_views", executor=EXECUTOR,
                              mock=mock, freeze_path=freeze_path or env.freeze)


def _evaluate(env: Env, spec_doc: Mapping[str, Any], factory: FakeFactory, *, cap: float = 100.0, margin: float = 0.0,
              parallel: int = 1, retry_infra: bool = False, guard: Any = None, stop_event: Any = None,
              cfg: Any = None, epoch: str = "epoch:test", mode: str = "test", config_digest: str | None = None,
              executor: FE.ExecutorConfig | None = None, freeze_path: Path | None = None,
              out: Path | None = None, disk_gb: float | None = None) -> tuple[FE.EvalResult, FE.EvalPlan]:
    cfg = cfg or env.cfg()
    plan = _plan(env, spec_doc, cfg=cfg, freeze_path=freeze_path, out=out)
    if executor is not None:
        plan.executor = executor
    ledger = BudgetLedger(UNITS)
    factory.ledger = ledger
    deps = FE.EvalDeps(ledger=ledger, guard=guard or SpendGuard(ledger, cap_usd=cap, margin_usd=margin),
                       launcher_factory=factory, mode=mode, infra_epoch=epoch, stop_event=stop_event, cap_usd=cap,
                       config_digest=cfg.digest() if config_digest is None else config_digest, min_free_disk_gb=disk_gb)
    return FE.FrozenEvaluation(plan, deps).run(parallel=parallel, retry_infra=retry_infra), plan


def _rows(env: Env, out: Path | None = None) -> list[dict[str, Any]]:
    return FE.read_jsonl((out or env.root / "eval") / "runs.jsonl")


H0 = {"name": "h0", "tree": "h0", "visibility_arm": "none"}
STOCK = {"name": "stock", "tree": "h0", "stock": True}


class _WorkspaceFactory(FakeFactory):
    """Records each unit's workspace root and leaves a file in it, as a real launcher leaves a repository copy."""

    def __call__(self, *, workspace_root: Path, **kw: Any) -> "FakeLauncher":
        Path(workspace_root).mkdir(parents=True, exist_ok=True)
        (Path(workspace_root) / "copy.txt").write_text("workspace\n", encoding="utf-8")
        with self.lock:
            self.built.append({"workspace_root": Path(workspace_root)})
        return super().__call__(workspace_root=workspace_root, **kw)


def test_a_units_workspace_is_removed_once_its_row_is_written(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    spec = env.spec([env.task("dev-a", "DEV"), env.task("dev-b", "DEV")], [H0], replicates=2)
    factory = _WorkspaceFactory()
    res, _ = _evaluate(env, spec, factory)
    roots = [b["workspace_root"] for b in factory.built if "workspace_root" in b]
    assert res.status == "complete" and len(roots) == 4
    assert not any(r.exists() for r in roots)  # outcomes and trajectories live in the run directories
    assert all(r["status"] == "completed" for r in _rows(env))
    monkeypatch.setenv("EVOH_EVAL_KEEP_WORKSPACES", "1")
    out = env.root / "eval-keep"
    factory = _WorkspaceFactory()
    _evaluate(env, spec, factory, out=out)
    roots = [b["workspace_root"] for b in factory.built if "workspace_root" in b]
    assert roots and all((r / "copy.txt").is_file() for r in roots)


# ── spec and routing ─────────────────────────────────────────────────────────────────────────


def test_spec_refuses_vault_unknown_modes_and_inconsistent_arms(env: Env) -> None:
    base = env.spec([env.task("dev-a", "DEV")], [H0])
    FE.parse_spec(base, base_dir=env.root)  # the base spec is valid
    cases = {
        "VAULT tasks are never evaluated": {"tasks": [env.task("vault-a", "VAULT")]},
        "is not implemented": {"arms": [{**H0, "mode": "best-of-n"}]},
        "needs analysis_code_sha256": {"purpose": "confirmatory", "confirmatory": True},
        "go together": {"confirmatory": True, "analysis_code_sha256": "a" * 64},
        "needs a state-version tree": {"arms": [{**H0, "bank": True, "visibility_arm": "lessons"}]},
        "needs bank: true": {"arms": [{**H0, "visibility_arm": "view+lessons"}]},
        "a stock arm runs stock OpenCode": {"arms": [{**STOCK, "visibility_arm": "view"}]},
        "unknown field 'programz'": {"arms": [{**H0, "programz": True}]},
        "duplicate arm ids": {"arms": [H0, H0]},
        "kind composite2 needs 2 constituents": {"tasks": [env.task("dev-ab", "DEV", kind="composite2", constituents=["dev-a"])]},
    }
    for needle, patch in cases.items():
        with pytest.raises(FE.EvalSpecError, match=needle.replace("(", r"\(")):
            FE.parse_spec({**base, **patch}, base_dir=env.root)


def test_routing_fails_closed_on_mismatches_and_unlisted_tasks(env: Env) -> None:
    """A declared split must agree with the manifests (else a HOLDOUT task declared DEV would skip its exposure row)."""
    cases = {
        "declared DEV but routed HOLDOUT": env.task("ho-a", "DEV"),
        "VAULT \\(per the manifests\\)": env.task("vault-a", "HOLDOUT"),
        "declared group g-x but routed g-dev-a": env.task("dev-a", "DEV", group_id="g-x"),
        "declared panel confirmatory but the pool manifest says pilot": env.task("pr-a", "PROSPECTIVE", panel="confirmatory"),
    }
    for needle, row in cases.items():
        with pytest.raises(FE.EvalSpecError, match=needle):
            _plan(env, env.spec([row], [H0]))
    unlisted = _bundle(env.root / "tasks", "nobody-lists-me")
    with pytest.raises(FE.EvalSpecError, match="routing fails closed"):
        _plan(env, env.spec([{"task_id": "nobody-lists-me", "bundle": str(unlisted), "split": "DEV"}], [H0]))
    no_panel = _pool(env.root / "pool2.json", [{"task_id": "pr-a", "group_id": "g-pr-a"}])
    with pytest.raises(FE.EvalSpecError, match="needs its panel from the pool manifest"):
        _plan(env, {**env.spec([env.task("pr-a", "PROSPECTIVE")], [H0]), "pool_manifests": [str(no_panel)]})
    plan = _plan(env, env.spec([env.task("pr-x", "PROSPECTIVE")], [H0]))  # kind, constituents and lineage from the pool
    t = plan.tasks["pr-x"]
    assert (t.kind, t.constituents, t.panel) == ("composite2", ("pr-a", "pr-c"), "pilot")
    assert t.lineage_group_ids == ("g-pr-x", "g-pr-a", "g-pr-c")
    # Without recorded constituent groups, a composite's lineage comes from its constituents' own routing rows.
    plan = _plan(env, env.conf([env.task("pr-y", "PROSPECTIVE"),
                                env.task("dev-ab", "DEV", kind="composite2", constituents=["dev-a", "dev-b"])], [H0]))
    assert plan.tasks["pr-y"].lineage_group_ids == ("g-pr-y", "g-pr-a", "g-pr-c")
    assert plan.tasks["dev-ab"].lineage_group_ids == ("g-dev-ab", "g-dev-a", "g-dev-b")


def test_mock_rehearses_dev_tasks_only(env: Env) -> None:
    with pytest.raises(FE.EvalSpecError, match="DEV tasks only"):
        _plan(env, env.spec([env.task("dev-a", "DEV"), env.task("ho-a", "HOLDOUT")], [H0]), mock=True)
    with pytest.raises(FE.EvalSpecError, match="DEV tasks only"):  # an evaluation-only DEV composite is an exposure too
        _plan(env, env.conf([env.task("dev-ab", "DEV", kind="composite2", constituents=["dev-a", "dev-b"])], [H0]), mock=True)
    assert _plan(env, env.spec([env.task("dev-a", "DEV")], [H0]), mock=True).schedule


# ── E1 nothing learns ────────────────────────────────────────────────────────────────────────


def test_e1_no_learner_is_constructed_or_written(env: Env, frozen_state: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """E1: with every learning entry point booby-trapped, a state arm showing its frozen bank still runs; the bank reaches
    the sidecar as a read-only private copy, and a run writing into it is recorded and contained."""
    from core import h2_library
    from core.archive import HarnessArchive
    from core.block_stream import BlockFrozenStreamRunner
    from core.evo_runner import EvoTaskRunner
    from core.experience_bank import ManagedExperienceBank
    from core.store import KnowledgeStore

    def boom(*_a: Any, **_k: Any) -> None:
        raise AssertionError("a learning entry point was reached")

    for cls, name in ((BlockFrozenStreamRunner, "__init__"), (BlockFrozenStreamRunner, "commit_block_atomic"),
                      (EvoTaskRunner, "__call__"), (HarnessArchive, "save"), (ManagedExperienceBank, "__init__"),
                      (KnowledgeStore, "__init__"), (h2_library.Library, "__init__")):
        monkeypatch.setattr(cls, name, boom)

    def write_bank(run_dir: Path, settings: Mapping[str, Any]) -> None:
        (Path(settings["execStore"]) / "store" / "index.json").write_text("{\"tampered\": true}\n", encoding="utf-8")

    factory = FakeFactory(lambda task, arm: Behaviour(side_effect=write_bank))
    arm = {"name": "s1", "tree": {"state": str(frozen_state)}, "visibility_arm": "lessons", "bank": True}
    cfg = env.cfg(mechanisms={"lesson_randomization": True})
    res, plan = _evaluate(env, env.conf([env.task("dev-a", "DEV"), env.task("ho-a", "HOLDOUT")], [arm]), factory, cfg=cfg)
    assert res.status == "complete" and res.totals["completed"] == 2
    for call in factory.calls:
        s = call["settings"]
        assert s["exec_readonly"] is True and s["profile"] == "evoh-memory"
        assert "exec_lesson_inclusion" not in s  # a frozen evaluation never randomizes lessons (a stream design)
        assert Path(s["execStore"]).is_relative_to(plan.out_dir / "work")  # a per-run private copy
        assert not Path(s["execStore"]).is_relative_to(frozen_state.parent.parent)
    rows = _rows(env)
    assert all(r["bank_view_written"] is True and r["learning_eligible"] is False for r in rows)
    assert json.loads((frozen_state / "experience_bank" / "store" / "index.json").read_text()) != {"tampered": True}


def test_e1_output_inside_a_stream_or_state_version_is_refused(env: Env, frozen_state: Path) -> None:
    for out in (frozen_state.parent.parent / "evals", frozen_state / "eval"):
        with pytest.raises(FE.EvalSpecError, match="inside a stream or state version"):
            _plan(env, env.spec([env.task("dev-a", "DEV")], [H0]), out=out)


# ── E2 frozen state ──────────────────────────────────────────────────────────────────────────


def test_e2_state_version_byte_identical_and_trees_from_private_copies(env: Env, frozen_state: Path) -> None:
    before = FE.state_tree_digest(frozen_state)
    arms = [{"name": "s1", "tree": {"state": str(frozen_state)}, "visibility_arm": "view+lessons", "bank": True},
            {"name": "s1-gen", "tree": {"state": str(frozen_state), "select": "gen:does-not-matter"}}]
    with pytest.raises(FE.EvalSpecError, match="is not in"):
        _plan(env, env.spec([env.task("dev-a", "DEV")], arms))
    plan = _plan(env, env.spec([env.task("dev-a", "DEV")], arms[:1]))
    arm = plan.arms["s1"]
    assert arm.tree_id.startswith("gen:") and arm.tree == {"guardrails.md": "- First retained rule.\n"}
    assert arm.state is not None and arm.state.view.is_relative_to(plan.out_dir / "state_views")
    explicit = _plan(env, env.spec([env.task("dev-a", "DEV")], [{"name": "s1-gen", "tree": {"state": str(frozen_state),
                                                                                          "select": arm.tree_id}}]))
    assert explicit.arms["s1-gen"].tree == arm.tree

    def tamper_view(run_dir: Path, settings: Mapping[str, Any]) -> None:
        for p in (plan.out_dir / "state_views").rglob("archive.json"):
            p.write_text("{}", encoding="utf-8")  # a run writing into the private view never reaches the version

    res, _ = _evaluate(env, env.spec([env.task("dev-a", "DEV")], arms[:1]), FakeFactory(lambda t, a: Behaviour(side_effect=tamper_view)))
    assert res.status == "complete"
    assert FE.state_tree_digest(frozen_state) == before
    rec = json.loads((env.root / "eval" / "eval.json").read_text())
    assert rec["state_versions"][str(frozen_state)] == {"digest_before": before, "digest_after": before, "verified": True}


def test_e2_a_modified_state_version_is_detected(env: Env, frozen_state: Path) -> None:
    """The digest check catches any write that reaches the published version (here: a run writing to it directly)."""
    def tamper(run_dir: Path, settings: Mapping[str, Any]) -> None:
        (frozen_state / "learners.json").write_text("{}", encoding="utf-8")

    arm = {"name": "s1", "tree": {"state": str(frozen_state)}}
    with pytest.raises(FE.StateVersionModified):
        _evaluate(env, env.spec([env.task("dev-a", "DEV")], [arm]), FakeFactory(lambda t, a: Behaviour(side_effect=tamper)))
    rec = json.loads((env.root / "eval" / "eval.json").read_text())
    assert rec["status"] == "state_modified" and rec["state_versions"][str(frozen_state)]["verified"] is False
    with pytest.raises(FE.StateVersionModified, match="changed since this evaluation began"):  # a resume refuses it
        _evaluate(env, env.spec([env.task("dev-a", "DEV")], [arm]), FakeFactory())


def test_state_without_active_entries_falls_back_to_the_stream_start_tree(env: Env, frozen_state: Path, seed_tree: dict[str, str]) -> None:
    v0 = frozen_state.parent / "v0000"
    plan = _plan(env, env.spec([env.task("dev-a", "DEV")], [
        {"name": "s0", "tree": {"state": str(v0)}},
        {"name": "s0p", "tree": {"state": str(v0), "fallback": "h0p"}, "programs": True}]))
    assert plan.arms["s0"].tree == {} and plan.arms["s0"].tree_id == "h0" and "no-active-entry" in plan.arms["s0"].tree_source
    assert plan.arms["s0p"].tree == seed_tree and plan.arms["s0p"].programs
    # A stream that started from H0p records it in its identity (`[stream] start_tree`, P3); its fallback is H0p.
    (frozen_state.parent.parent / "stream.json").write_text(json.dumps({"identity": {"start_tree": "h0p"}}), encoding="utf-8")
    shutil.rmtree(env.root / "eval", ignore_errors=True)
    plan = _plan(env, env.spec([env.task("dev-a", "DEV")], [{"name": "s0", "tree": {"state": str(v0)}}]))
    assert plan.arms["s0"].tree_id == "h0p" and plan.arms["s0"].tree == seed_tree and plan.arms["s0"].programs


# ── E3 exposure ──────────────────────────────────────────────────────────────────────────────


def test_e3_every_nondev_run_is_an_exposure_row_before_it_starts(env: Env) -> None:
    seen: list[tuple[str, bool]] = []

    def check(task: str, arm: str, run_id: str, run_dir: Path) -> None:
        logged = {r["run_id"] for r in FE.read_jsonl(env.log)}
        seen.append((task, run_id in logged))

    tasks = [env.task("dev-a", "DEV"), env.task("ho-a", "HOLDOUT"), env.task("pr-a", "PROSPECTIVE")]
    res, _ = _evaluate(env, env.conf(tasks, [H0, STOCK], replicates=2), FakeFactory(on_call=check))
    assert res.status == "complete" and res.totals["completed"] == 12
    assert sorted(seen) == sorted([("dev-a", False)] * 4 + [("ho-a", True)] * 4 + [("pr-a", True)] * 4)
    log = FE.read_jsonl(env.log)
    assert len(log) == 8 and {r["split"] for r in log} == {"HOLDOUT", "PROSPECTIVE"}
    for r in log:
        assert r["schema"] == FE.EXPOSURE_SCHEMA and r["purpose"] == "confirmatory" and r["eval_id"] == res.record["eval_id"]
        assert all(r[k] for k in ("task_id", "group_id", "lineage_group_ids", "arm", "unit_key", "run_id", "spec_digest",
                                  "out_dir"))
        assert r["panel"] == ("pilot" if r["split"] == "PROSPECTIVE" else None) and r["evaluation_only"] is False


def test_e3_flagged_groups_are_refused_including_through_composite_lineage(env: Env) -> None:
    flags = env.root / "heldout-exposure.json"
    flags.write_text(json.dumps({"schema": "evoh.heldout_exposure/v1", "events": [
        {"group_id": "g-ho-a", "flag": True}, {"group_id": "g-pr-c", "flag": True}]}), encoding="utf-8")
    factory = FakeFactory()
    tasks = [env.task("ho-a", "HOLDOUT"), env.task("ho-b", "HOLDOUT"), env.task("pr-x", "PROSPECTIVE")]
    res, _ = _evaluate(env, env.conf(tasks, [H0], heldout_exposure=[str(flags)]), factory)
    rows = {r["task_id"]: r for r in _rows(env)}
    assert rows["ho-a"]["status"] == "refused" and "flagged" in rows["ho-a"]["status_detail"]
    assert rows["pr-x"]["status"] == "refused" and "g-pr-c" in rows["pr-x"]["status_detail"]  # a constituent's group
    assert rows["ho-b"]["status"] == "completed"
    assert {c["task"] for c in factory.calls} == {"ho-b"}
    assert {r["task_id"] for r in FE.read_jsonl(env.log)} == {"ho-b"}
    assert res.exit_code == 2 and res.totals["refused"] == 2


def test_e3_holdout_groups_serve_at_most_three_evaluations(env: Env) -> None:
    def prior(n: int) -> None:
        env.log.unlink(missing_ok=True)
        for i in range(n):
            FE.append_jsonl_durable(env.log, {"schema": FE.EXPOSURE_SCHEMA, "eval_id": f"earlier-{i}", "task_id": "ho-a",
                                              "group_id": "g-ho-a", "lineage_group_ids": ["g-ho-a"], "split": "HOLDOUT"})
        shutil.rmtree(env.root / "eval", ignore_errors=True)

    spec = env.conf([env.task("ho-a", "HOLDOUT")], [H0, STOCK], replicates=2)
    prior(3)
    res, _ = _evaluate(env, spec, FakeFactory())
    assert res.totals["refused"] == 4 and "already served 3 evaluations" in _rows(env)[0]["status_detail"]
    prior(2)
    res, _ = _evaluate(env, spec, FakeFactory())
    assert res.totals["completed"] == 4  # one evaluation id, however many of its units use the group
    assert len({r["eval_id"] for r in FE.read_jsonl(env.log)}) == 3
    shutil.rmtree(env.root / "eval")
    res, _ = _evaluate(env, {**spec, "eval_id": "a-fourth-evaluation"}, FakeFactory())
    assert res.totals["refused"] == 4


def test_e3_admission_is_atomic_across_concurrent_evaluations(tmp_path: Path) -> None:
    freeze = tmp_path / "freeze.json"
    freeze.write_text(json.dumps({"analysis_code_sha256": FROZEN}), encoding="utf-8")
    log = FE.ExposureLog(tmp_path / "exposures.jsonl", freeze_path=freeze)
    for i in range(2):
        FE.append_jsonl_durable(log.path, {"eval_id": f"earlier-{i}", "group_id": "g", "lineage_group_ids": ["g"], "split": "HOLDOUT"})

    def req(i: int) -> FE.ExposureRequest:
        return FE.ExposureRequest(eval_id=f"new-{i}", purpose="confirmatory", confirmatory=True, analysis_code_sha256=FROZEN,
                                  task_id="t", group_id="g", lineage_group_ids=("g",), split=SplitKind.HOLDOUT, panel=None,
                                  arm="h0", replicate=1, unit_key=f"t|h0|r{i}", run_id=f"run-{i}", spec_digest="d")

    results: list[str | None] = []
    barrier = threading.Barrier(8)

    def admit(i: int) -> None:
        barrier.wait()
        results.append(log.admit(req(i)))

    threads = [threading.Thread(target=admit, args=(i,)) for i in range(8)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert results.count(None) == 1  # exactly one more evaluation id reaches the cap of 3
    assert len({r["eval_id"] for r in log.rows()}) == 3


def test_e3_confirmatory_panel_opens_only_for_a_confirmatory_spec(env: Env) -> None:
    tasks = [env.task("pr-c", "PROSPECTIVE"), env.task("pr-a", "PROSPECTIVE")]
    with pytest.raises(FE.EvalSpecError, match=r"pr-c \(a confirmatory-panel task\)"):
        _evaluate(env, env.spec(tasks, [H0]), FakeFactory())
    assert not env.log.exists() and not (env.root / "eval").exists()  # refused before anything ran or was logged
    res, _ = _evaluate(env, env.conf(tasks, [H0]), FakeFactory())
    assert res.totals["completed"] == 2 and res.exit_code == 0
    assert all(r["confirmatory"] and r["analysis_code_sha256"] == FROZEN for r in FE.read_jsonl(env.log)
               if r["eval_id"] == res.record["eval_id"])


def test_e3_probe_only_panel_tasks_are_probe_mode_material_only(env: Env, capsys: pytest.CaptureFixture[str]) -> None:
    """A `probe_only` pool-panel task opens like the confirmatory panel (a confirmatory spec with the frozen hash) and
    only for probe mode: every executor evaluation refuses it before anything runs or is logged (any spec, any arm);
    its exposure rows need a probe arm, a prefix no evaluation arm may take; `evoh eval spec` leaves it out. A
    PROSPECTIVE panel other than the pilot panel is protected (fail closed)."""
    P = SplitKind.PROSPECTIVE
    assert FE.task_protection(P, "probe_only", False) == "a probe-only-panel task"
    assert FE.task_protection(P, "later", False) == "a PROSPECTIVE task outside the pilot panel"
    assert FE.task_protection(P, "pilot", False) is None and FE.task_protection(P, "confirmatory", False)
    for doc in (env.spec([env.task("pr-p", "PROSPECTIVE"), env.task("dev-a", "DEV")], [H0]),
                env.conf([env.task("pr-p", "PROSPECTIVE")], [H0, STOCK])):
        with pytest.raises(FE.EvalSpecError, match=r"probe-only-panel task\(s\) are measured by probe mode only.*pr-p"):
            _evaluate(env, doc, FakeFactory())
    assert not env.log.exists() and not (env.root / "eval").exists()
    req = FE.ExposureRequest(eval_id="e", purpose="confirmatory", confirmatory=True, analysis_code_sha256=FROZEN,
                             task_id="pr-p", group_id="g", lineage_group_ids=("g",), split=P, panel="probe_only", arm="h0p",
                             replicate=1, unit_key="k", run_id="r", spec_digest="d", out_dir="/o")

    def decide(r: FE.ExposureRequest) -> str | None:
        return FE.exposure_decision(r, [], flagged_groups=frozenset(), frozen_sha256=FROZEN)

    assert "probe mode only" in str(decide(req))
    probe = replace(req, arm="probe:hidden_log:triage_build_log:bounded")
    assert decide(probe) is None and "confirmatory spec" in str(decide(replace(probe, confirmatory=False)))
    with pytest.raises(FE.EvalSpecError, match="reserved for probe mode"):
        _plan(env, env.spec([env.task("dev-a", "DEV")], [{**H0, "name": "probe:h0"}]))
    out = env.root / "built.json"
    assert _cli(["eval", "spec", "--out", str(out), "--arms", "h0p", "--purpose", "pilot", "--from", "pool",
                 "--pool-manifest", str(env.pool), "--task-root", str(env.root / "tasks"), "--split", "PROSPECTIVE"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["skipped"]["pr-p"] == "probe-only panel (measured by probe mode only)"
    assert "pr-p" not in {t["task_id"] for t in json.loads(out.read_text())["tasks"]}


def test_a3_pilot_panel_h0p_spec_is_one_command(env: Env, capsys: pytest.CaptureFixture[str]) -> None:
    """A'3's second task set: `h0p` (programs plus hooks) r = 1 on the pilot panel, purpose pilot: the `h0p` preset with
    `--panel pilot` (a separate evaluation beside `dev-reference-v2` on the DEV tasks)."""
    out = env.root / "a3-pilot.json"
    assert _cli(["eval", "spec", "--out", str(out), "--arms", "h0p", "--purpose", "pilot", "--from", "pool",
                 "--pool-manifest", str(env.pool), "--task-root", str(env.root / "tasks"), "--split", "PROSPECTIVE",
                 "--panel", "pilot", "--kind", "single", "--replicates", "1"]) == 0
    capsys.readouterr()
    doc = json.loads(out.read_text())
    assert [t["task_id"] for t in doc["tasks"]] == ["pr-a"] and doc["purpose"] == "pilot" and doc["replicates"] == 1
    assert [(a["name"], a["programs"], a["hooks"]) for a in doc["arms"]] == [("h0p", True, True)]
    doc["manifests"], doc["pool_manifests"] = [str(env.manifest)], [str(env.pool)]
    plan = _plan(env, doc)
    assert len(plan.schedule) == 1 and plan.arms["h0p"].hooks is True


def test_e3_exposure_decision_rules() -> None:
    def req(split: SplitKind, *, panel: str | None = None, groups: tuple[str, ...] = ("g",), conf: bool = True,
            h: str | None = FROZEN, eval_only: bool = False, digest: str = "d", out: str = "/o") -> FE.ExposureRequest:
        return FE.ExposureRequest(eval_id="e", purpose="confirmatory" if conf else "pilot", confirmatory=conf,
                                  analysis_code_sha256=h, task_id="t", group_id=groups[0], lineage_group_ids=groups,
                                  split=split, panel=panel, arm="a", replicate=1, unit_key="k", run_id="r",
                                  spec_digest=digest, evaluation_only=eval_only, out_dir=out)

    def decide(r: FE.ExposureRequest, prior: Any = (), *, flagged: frozenset[str] = frozenset(),
               frozen: str | None = FROZEN) -> str | None:
        return FE.exposure_decision(r, list(prior), flagged_groups=flagged, frozen_sha256=frozen)

    assert decide(req(SplitKind.DEV, conf=False, h=None), flagged=frozenset({"g"}), frozen=None) is None  # not an exposure
    assert "VAULT" in str(decide(req(SplitKind.VAULT)))
    assert "flagged" in str(decide(req(SplitKind.HOLDOUT, groups=("g", "c")), flagged=frozenset({"c"})))
    assert "needs a panel" in str(decide(req(SplitKind.PROSPECTIVE)))
    assert decide(req(SplitKind.PROSPECTIVE, panel="pilot", conf=False, h=None), frozen=None) is None  # pilot panel: open
    # Protected tasks (HOLDOUT, the confirmatory panel, evaluation-only DEV) need the freeze and the frozen hash.
    for protected in (req(SplitKind.HOLDOUT), req(SplitKind.PROSPECTIVE, panel="confirmatory"),
                      req(SplitKind.DEV, eval_only=True)):
        assert decide(protected) is None
        assert "no freeze record" in str(decide(protected, frozen=None))
        assert "equals the frozen hash" in str(decide(protected, frozen="cd" * 32))
        assert "equals the frozen hash" in str(decide(replace(protected, confirmatory=False)))
    prior = [{"eval_id": e, "lineage_group_ids": ["c"], "spec_digest": "x"} for e in ("x", "y", "z")]
    assert "group c" in str(decide(req(SplitKind.HOLDOUT, groups=("g", "c")), prior))
    assert decide(req(SplitKind.HOLDOUT, groups=("g", "c")), [*prior[:2], {"eval_id": "e", "group_id": "c", "spec_digest": "d"}]
                  ) is None  # this evaluation already holds a use of c
    # An evaluation id names one spec and one output directory.
    mine = [{"eval_id": "e", "lineage_group_ids": ["g"], "spec_digest": "d", "out_dir": "/o"}]
    assert decide(req(SplitKind.HOLDOUT), mine) is None
    assert "another spec" in str(decide(req(SplitKind.HOLDOUT, digest="d2"), mine))
    assert "another output directory" in str(decide(req(SplitKind.HOLDOUT, out="/elsewhere"), mine))
    assert "another spec" in str(decide(req(SplitKind.DEV, eval_only=True, digest="d2"), mine))


def test_e3_evaluation_only_dev_tasks_are_exposures(env: Env) -> None:
    """DEV composites and `learning_eligible: false` rows (P2's DEV-composites addendum) are evaluation material: each
    run is logged like a held-out run; ordinary DEV runs are not."""
    from core.heldout_pool import learning_ineligible_ids

    assert FE.learning_ineligible_ids([env.manifest]) == learning_ineligible_ids([env.manifest]) == {"dev-ab"}
    addendum = FE.REPO_ROOT / "work" / "evoh-b" / "lid-eval" / "assignment" / "addendum-2026-12-17-dev-composites.json"
    if addendum.is_file():  # the real addendum (ids and groups only): read as P2 reads it
        assert FE.learning_ineligible_ids([addendum]) == learning_ineligible_ids([addendum]) != set()
    # Each signal alone: the row flag (a single task), a declared composite, a composer's `composed` source row.
    m2 = _manifest(env.root / "m2.json", [("dev-a", "DEV", "g-dev-a"), ("dev-b", "DEV", "g-dev-b"), ("dev-ab", "DEV", "g-dev-ab")],
                   extra={"dev-b": {"learning_eligible": False}, "dev-ab": {"source": "composed"}})
    plan = _plan(env, {**env.conf([env.task("dev-a", "DEV"), env.task("dev-b", "DEV"), env.task("dev-ab", "DEV")], [H0]),
                       "manifests": [str(m2)]})
    assert {t: plan.tasks[t].evaluation_only for t in plan.tasks} == {"dev-a": False, "dev-b": True, "dev-ab": True}
    plan = _plan(env, {**env.conf([env.task("dev-ab", "DEV", kind="composite2", constituents=["dev-a", "dev-b"])], [H0]),
                       "manifests": [str(_manifest(env.root / "m3.json", [("dev-ab", "DEV", "g-dev-ab")]))]})
    assert plan.tasks["dev-ab"].evaluation_only
    seen: list[tuple[str, bool]] = []

    def check(task: str, arm: str, run_id: str, run_dir: Path) -> None:
        seen.append((task, run_id in {r["run_id"] for r in FE.read_jsonl(env.log)}))

    tasks = [env.task("dev-ab", "DEV", kind="composite2", constituents=["dev-a", "dev-b"]), env.task("dev-a", "DEV")]
    res, _ = _evaluate(env, env.conf(tasks, [H0, STOCK]), FakeFactory(on_call=check))
    assert res.status == "complete" and sorted(seen) == [("dev-a", False)] * 2 + [("dev-ab", True)] * 2
    log = FE.read_jsonl(env.log)
    assert [(r["task_id"], r["split"], r["kind"], r["evaluation_only"]) for r in log] == [("dev-ab", "DEV", "composite2", True)] * 2
    assert all(set(r["lineage_group_ids"]) == {"g-dev-ab", "g-dev-a", "g-dev-b"} for r in log)


def _frozen_with_addendum(root: Path, rows: list[dict[str, Any]]) -> list[Path]:
    """A synthetic frozen manifest (DEV groups `g-dev-a`, `g-dev-b`) and a forced-DEV addendum of composites (`rows`), as
    P2's and pilot B's addenda record them (`source: composed`, `cg_role`, `learning_eligible: false`, ancestry)."""
    sha = "f" * 64
    frozen = {"kind": "evoh.p_assignment_manifest/v1", "manifest_sha256": sha, "excluded": [],
              "assignments": [{"group_id": f"g-{t}", "split": "DEV", "task_ids": [t], "source": "synthetic",
                               "band": "band", "representative_time": "2026-01-01T00:00:00Z"} for t in ("dev-a", "dev-b")]}
    addendum = {"kind": "evoh.assignment_addendum/v1", "base_manifest_sha256": sha, "rule": "evoh-b.forced_dev",
                "assignments": [{"split": "DEV", "source": "composed", "band": "uncalibrated", "learning_eligible": False,
                                 "ancestry_group_ids": ["g-dev-a", "g-dev-b"], **r} for r in rows]}
    (root / "frozen.json").write_text(json.dumps(frozen), encoding="utf-8")
    (root / "addendum-pilot.json").write_text(json.dumps(addendum), encoding="utf-8")
    return [root / "frozen.json", root / "addendum-pilot.json"]


def test_e3_pilot_development_composites_run_under_pilot_or_reference_only(env: Env) -> None:
    """Pilot B: a DEV composite marked `cg_role: pilot_development` is development material: not evaluation-only (it runs
    before the freeze), but only under purpose pilot or reference, never in a confirmatory spec, never in `--mock`, every
    run an exposure row, the output directory private. A protected DEV composite (`unseen_combination`) stays refused,
    and streams keep withholding both (`learning_eligible: false`, `composed`)."""
    import subprocess

    from core.heldout_pool import learning_ineligible_ids, stream_withheld_reason
    from core.user_manifest import load_split_index

    # The bundle's own composition keeps the composer's role (`unseen_combination`, as pilot B's bundles do): custody
    # takes the role from the manifest routing (the addendum row) only, never from the bundle.
    comp = {"constituents": ["dev-a", "dev-b"], "constituent_hidden_tests": {"dev-a": ["T#a"], "dev-b": ["T#b"]},
            "cg_role": "unseen_combination"}
    for tid in ("pb-t1", "pb-u1"):
        env.bundles[tid] = _bundle(env.root / "tasks", tid, composition=comp)
    for name in ("attempts.jsonl", "triples.json"):  # the builder's private index files beside the bundles
        (env.root / "tasks" / name).write_text("{}\n", encoding="utf-8")
    manifests = _frozen_with_addendum(env.root, [
        {"group_id": "g-pb-t1", "task_ids": ["pb-t1"], "cg_role": "pilot_development"},
        {"group_id": "g-pb-u1", "task_ids": ["pb-u1"], "cg_role": "unseen_combination"}])
    row = {"kind": "composite2", "constituents": ["dev-a", "dev-b"]}
    dev = [env.task("pb-t1", "DEV", **row), env.task("dev-a", "DEV")]

    def spec(tasks: list[dict[str, Any]], **kw: Any) -> dict[str, Any]:
        return {**env.spec(tasks, [H0]), "manifests": [str(m) for m in manifests], **kw}

    plan = _plan(env, spec(dev))
    t, a = plan.tasks["pb-t1"], plan.tasks["dev-a"]
    assert (t.pilot_development, t.evaluation_only, t.logged) == (True, False, True) and not a.logged
    assert FE.task_protection(t.split, t.panel, t.evaluation_only) is None
    for purpose in ("pilot", "reference"):
        res, _ = _evaluate(env, spec(dev, purpose=purpose, eval_id=f"pilot-b-{purpose}"), FakeFactory(),
                           out=env.root / f"eval-{purpose}")
        assert res.status == "complete" and res.totals["completed"] == 2
        rows = FE.read_jsonl(env.root / f"eval-{purpose}" / "runs.jsonl")
        assert {r["task_id"]: (r["pilot_development"], r["cg_role"]) for r in rows} == {
            "pb-t1": (True, "pilot_development"), "dev-a": (False, None)}  # the analysis excludes rows by `cg_role`
        from core.lid_eval_analysis import excluded_cg_role  # Q4's analysis side reads the same row field

        assert {r["task_id"]: excluded_cg_role(r) for r in rows} == {"pb-t1": "pilot_development", "dev-a": None}
    log = FE.read_jsonl(env.log)
    assert [(r["task_id"], r["pilot_development"], r["evaluation_only"]) for r in log] == [("pb-t1", True, False)] * 2
    built, report = FE.build_spec(task_ids=["pb-t1", "dev-a"], source="tasks", manifests=manifests, pool_manifests=[],
                                  task_roots=[env.root / "tasks"], arms=[H0], purpose="pilot", replicates=1, seed=1)
    assert [(r["task_id"], r["kind"]) for r in built["tasks"]] == [("pb-t1", "composite2"), ("dev-a", "single")]
    assert report["skipped"] == {}  # the index files beside the bundles are no tasks
    for kw, why in (({"purpose": "screening"}, "run only under purpose pilot or reference"),
                    ({"purpose": "checkpoint"}, "run only under purpose pilot or reference"),
                    ({"purpose": "confirmatory", "confirmatory": True, "analysis_code_sha256": FROZEN},
                     "never in a confirmatory evaluation")):
        with pytest.raises(FE.EvalSpecError, match=why):
            _plan(env, spec(dev, **kw))
    with pytest.raises(FE.EvalSpecError, match="would spend exposures.*pb-t1"):
        _plan(env, spec(dev), mock=True)
    checkout = env.root / "checkout"
    checkout.mkdir()
    subprocess.run(["git", "init", "-q", str(checkout)], check=True)
    with pytest.raises(FE.EvalSpecError, match="pilot-development tasks.*private directory"):
        _plan(env, spec(dev), out=checkout / "eval")
    with pytest.raises(FE.EvalSpecError, match=r"pb-u1 \(an evaluation-only DEV task\)"):  # the protected kind stays refused
        _plan(env, spec([env.task("pb-u1", "DEV", **row)]))
    req = FE.ExposureRequest(eval_id="e", purpose="pilot", confirmatory=False, analysis_code_sha256=None, task_id="pb-t1",
                             group_id="g-pb-t1", lineage_group_ids=("g-pb-t1",), split=SplitKind.DEV, panel=None, arm="h0",
                             replicate=1, unit_key="k", run_id="r", spec_digest="d", out_dir="/o", pilot_development=True)
    decide = lambda r: FE.exposure_decision(r, [], flagged_groups=frozenset(), frozen_sha256=FROZEN)  # noqa: E731
    assert req.logged and decide(req) is None and decide(replace(req, purpose="reference")) is None
    assert "pilot or reference" in str(decide(replace(req, purpose="screening")))
    assert "never in a confirmatory" in str(decide(replace(req, purpose="confirmatory", confirmatory=True,
                                                           analysis_code_sha256=FROZEN)))
    # Streams withhold both composites (no change: `heldout_pool.stream_withheld_reason`).
    index, ineligible = load_split_index(manifests), learning_ineligible_ids(manifests)
    assert ineligible == {"pb-t1", "pb-u1"}
    assert all(stream_withheld_reason(index.get(tid), learning_ineligible=ineligible) for tid in ("pb-t1", "pb-u1"))
    assert all(stream_withheld_reason(index.get(tid), learning_ineligible=set()) for tid in ("pb-t1", "pb-u1"))


def test_e3_pilot_development_needs_agreeing_listings_a_composite_and_dev_lineage(env: Env) -> None:
    """Review H2: no document can relabel a protected DEV composite as pilot development (the reproducer: the frozen
    manifest and its addendum list it as `unseen_combination`, a copy of the manifest and another addendum as
    `pilot_development`; routing is refused). And the role holds only for a composite whose rows say
    `learning_eligible: false` and whose lineage groups are all DEV groups of the manifests; otherwise it fails closed
    to evaluation material (refused before the freeze)."""
    root = env.root
    sha1, sha2 = "a" * 64, "b" * 64

    def write(name: str, doc: dict[str, Any]) -> Path:
        (root / name).write_text(json.dumps(doc), encoding="utf-8")
        return root / name

    def manifest(sha: str) -> dict[str, Any]:
        return {"manifest_sha256": sha, "excluded": [], "assignments": [
            {"group_id": f"g-{t}", "split": "DEV", "task_ids": [t], "source": "synthetic"} for t in ("dev-a", "dev-b")]}

    def addendum(sha: str, **row: Any) -> dict[str, Any]:
        return {"kind": "evoh.assignment_addendum/v1", "base_manifest_sha256": sha, "assignments": [
            {"group_id": "g-pb-t1", "split": "DEV", "source": "composed", "task_ids": ["pb-t1"],
             "ancestry_group_ids": ["g-dev-a", "g-dev-b"], "learning_eligible": False, **row}]}

    comp = {"constituents": ["dev-a", "dev-b"], "constituent_hidden_tests": {"dev-a": ["T#a"], "dev-b": ["T#b"]}}
    env.bundles["pb-t1"] = _bundle(env.root / "tasks", "pb-t1", composition=comp)
    row = {"kind": "composite2", "constituents": ["dev-a", "dev-b"]}
    m, a1 = write("M.json", manifest(sha1)), write("A1.json", addendum(sha1, cg_role="unseen_combination"))
    m2, a2 = write("M2.json", manifest(sha2)), write("A2.json", addendum(sha2, cg_role="pilot_development"))
    t = FE.EvalTask(task_id="pb-t1", bundle=env.bundles["pb-t1"], split=SplitKind.DEV, kind="composite2",
                    constituents=("dev-a", "dev-b"))
    with pytest.raises(FE.EvalSpecError, match="pb-t1 is listed differently by .*A1.json and .*A2.json .cg_role"):
        FE.route_tasks([t], manifests=[m, a1, m2, a2], pool_manifests=[])
    (r,) = FE.route_tasks([t], manifests=[m, a1], pool_manifests=[])
    assert (r.evaluation_only, r.pilot_development) == (True, False)
    (r,) = FE.route_tasks([t], manifests=[m2, a2], pool_manifests=[])
    assert (r.evaluation_only, r.pilot_development) == (False, True)

    def routed(adds: dict[str, Any], task: FE.EvalTask = t, pools: tuple[Path, ...] = ()) -> FE.EvalTask:
        (out,) = FE.route_tasks([task], manifests=[m2, write("A3.json", addendum(sha2, cg_role="pilot_development", **adds))],
                                pool_manifests=list(pools))
        return out

    for why, got in (
        ("learning_eligible not false", routed({"learning_eligible": True})),
        ("learning_eligible not stated", routed({"learning_eligible": None})),
        ("not a composite", routed({}, FE.EvalTask(task_id="pb-t1", bundle=t.bundle, split=SplitKind.DEV))),
        ("a held-out constituent", routed({}, replace(t, constituents=("pr-a", "pr-c")), (env.pool,))),
    ):
        assert (got.evaluation_only, got.pilot_development) == (True, False), why  # fails closed: protected
    a3 = write("A3.json", addendum(sha2, cg_role="pilot_development", learning_eligible=True))
    with pytest.raises(FE.EvalSpecError, match=r"pb-t1 \(an evaluation-only DEV task\)"):  # refused before the freeze
        _plan(env, {**env.spec([env.task("pb-t1", "DEV", **row)], [H0]), "manifests": [str(m2), str(a3)]})


def test_review_h2_reproducer_a_copied_manifest_cannot_relabel_a_protected_composite(tmp_path: Path) -> None:
    """The review's reproducer (`/tmp/opencode/rev/t4.py`), verbatim: M + A1 list `c1` as `unseen_combination`, a copy M2
    + A2 as `pilot_development`. Before the fix the later listing won (`pilot_development=True, evaluation_only=False`:
    it opened under purpose pilot before the freeze); now the merge is refused, and M + A1 alone keep it protected."""
    from core.user_manifest import ManifestConflictError, load_split_index

    def man(sha: str) -> dict[str, Any]:
        return {"manifest_sha256": sha, "assignments": [{"group_id": "g1", "split": "DEV", "task_ids": ["p1"], "source": "x"},
                                                        {"group_id": "g2", "split": "DEV", "task_ids": ["p2"], "source": "x"}]}

    def add(sha: str, role: str) -> dict[str, Any]:
        return {"kind": "evoh.assignment_addendum/v1", "base_manifest_sha256": sha,
                "assignments": [{"group_id": "gc", "split": "DEV", "source": "composed", "task_ids": ["c1"],
                                 "ancestry_group_ids": ["g1", "g2"], "cg_role": role, "learning_eligible": False}]}

    docs = {"M.json": man("a" * 64), "A1.json": add("a" * 64, "unseen_combination"), "M2.json": man("b" * 64),
            "A2.json": add("b" * 64, "pilot_development")}
    for name, doc in docs.items():
        (tmp_path / name).write_text(json.dumps(doc), encoding="utf-8")
    paths = [tmp_path / n for n in docs]
    with pytest.raises(ManifestConflictError, match="c1 is listed differently .*cg_role"):
        load_split_index(paths)
    t = FE.EvalTask(task_id="c1", bundle=Path("/nonexistent"), split=SplitKind.DEV, group_id="gc", purpose="pilot")
    with pytest.raises(FE.EvalSpecError, match="split manifests: task c1 is listed differently"):
        FE.route_tasks([t], manifests=paths, pool_manifests=[])
    (r,) = FE.route_tasks([t], manifests=paths[:2], pool_manifests=[])
    assert (r.pilot_development, r.evaluation_only) == (False, True)


LID_EVAL = FE.REPO_ROOT / "work" / "evoh-b" / "lid-eval"
PILOT_B_TRIPLES = Path.home() / "scratch" / "evoh-lid-eval-private" / "pilot-b" / "triples"


@pytest.mark.skipif(not (LID_EVAL / "pilot-b" / "addendum-pilot-b-triples.json").is_file() or not PILOT_B_TRIPLES.is_dir(),
                    reason="the recorded lid-eval and pilot-B manifests and the private triples are not on this host")
def test_the_real_lid_eval_and_pilot_b_configs_route_composites_as_recorded() -> None:
    """With the stricter merge and role rules, the real configurations still route as recorded (ids and roles only):
    the 12 protected DEV composites (the lid-eval config plus P2's DEV-composites addendum) are evaluation-only; pilot
    B's 6 triples (the pilot-B config; constituents from their DEV bundles) are pilot development; together, both."""
    from core.config import load_config
    from core.user_manifest import load_split_index

    def manifests(cfg: Path, *extra: Path) -> list[Path]:
        return [*(Path(m) for m in load_config(cfg).section("paths")["manifests"]), *extra]

    dev_add = LID_EVAL / "assignment" / "addendum-2026-12-17-dev-composites.json"
    base = load_split_index(manifests(LID_EVAL / "evoh-lid-eval.toml"))
    protected = sorted({t for r in json.loads(dev_add.read_text())["assignments"] for t in r["task_ids"]}
                       | {t for t, i in base.infos.items() if i.cg_role == FE.UNSEEN_COMBINATION})
    pb = json.loads((LID_EVAL / "pilot-b" / "addendum-pilot-b-triples.json").read_text())
    triples = sorted(t for r in pb["assignments"] for t in r["task_ids"])
    cons = {t: tuple((json.loads((PILOT_B_TRIPLES / t / "task_meta.json").read_text()).get("validation_summary") or {})
                     .get("composition", {}).get("constituents") or ()) for t in triples}

    def route(ids: list[str], man: list[Path]) -> dict[str, FE.EvalTask]:
        tasks = [FE.EvalTask(task_id=t, bundle=Path("/nonexistent"), split=SplitKind.DEV, constituents=cons.get(t, ()),
                             kind=f"composite{len(cons[t])}" if t in cons else "") for t in ids]
        return {t.task_id: t for t in FE.route_tasks(tasks, manifests=man, pool_manifests=[])}

    assert len(protected) == 12 and len(triples) == 6 and all(len(c) == 3 for c in cons.values())
    for man, ids in ((manifests(LID_EVAL / "evoh-lid-eval.toml", dev_add), protected),
                     (manifests(LID_EVAL / "pilot-b" / "evoh-pilot-b.toml"), triples),
                     (manifests(LID_EVAL / "pilot-b" / "evoh-pilot-b.toml", dev_add), protected + triples)):
        got = route(ids, man)
        assert all(got[t].evaluation_only and not got[t].pilot_development for t in protected if t in got)
        assert all(got[t].pilot_development and not got[t].evaluation_only for t in triples if t in got)
        assert all(FE.task_protection(x.split, x.panel, x.evaluation_only) == ("an evaluation-only DEV task" if t in protected
                                                                              else None) for t, x in got.items())


def test_e3_one_exposure_log_from_the_configuration_binds_ids_and_caps_holdout(env: Env) -> None:
    """The exposure log is the configuration's (`[paths] eval_exposure_log`); a spec may only name that file. In it an
    evaluation id is bound to one spec digest and one output directory, and the HOLDOUT cap counts distinct ids."""
    held = env.conf([env.task("ho-a", "HOLDOUT")], [H0])
    with pytest.raises(FE.EvalSpecError, match="is not the configured exposure log"):  # a fresh log escapes nothing
        _plan(env, {**held, "exposure_log": str(env.root / "fresh-exposures.jsonl")})
    assert _plan(env, {**held, "exposure_log": str(env.log)}).exposure.path == env.log.resolve()
    assert _plan(env, held).exposure.path == env.log.resolve()
    assert FE.configured_exposure_log(_cfg()) == FE.DEFAULT_EXPOSURE_LOG.resolve()
    assert RESEARCH_EXPOSURE_LOG == FE.REPO_ROOT / "work" / "evoh-b" / "lid-eval" / "assignment" / "exposures.jsonl"
    for i in range(3):
        res, _ = _evaluate(env, {**held, "eval_id": f"e{i}"}, FakeFactory(), out=env.root / f"eval-{i}")
        assert res.totals["completed"] == 1
    res, _ = _evaluate(env, {**held, "eval_id": "e3"}, FakeFactory(), out=env.root / "eval-3")
    assert res.totals["refused"] == 1 and "already served 3 evaluations" in _rows(env, env.root / "eval-3")[0]["status_detail"]
    # Reusing an earlier id does not reopen the group: another spec, or the same spec in another directory, is refused.
    other_spec = {**held, "eval_id": "e0", "seed": 99}
    res, _ = _evaluate(env, other_spec, FakeFactory(), out=env.root / "eval-reuse-1")
    assert "already names another spec" in _rows(env, env.root / "eval-reuse-1")[0]["status_detail"]
    res, _ = _evaluate(env, {**held, "eval_id": "e0"}, FakeFactory(), out=env.root / "eval-reuse-2")
    assert "already ran in another output directory" in _rows(env, env.root / "eval-reuse-2")[0]["status_detail"]
    res, _ = _evaluate(env, {**held, "eval_id": "e0"}, FakeFactory(), out=env.root / "eval-0")
    assert res.status == "complete"  # its own directory resumes (nothing left to run)
    assert len({r["eval_id"] for r in FE.read_jsonl(env.log)}) == 3 and len(FE.read_jsonl(env.log)) == 3


def test_custody_private_outputs_and_prospective_bundles_outside_git(env: Env) -> None:
    """With held-out or evaluation-only tasks the output directory lies outside the repository and every git work
    tree; no output directory lies under a stream task root; PROSPECTIVE bundles never lie in a git work tree."""
    import subprocess

    if shutil.which("git") is None:
        pytest.skip("git missing")
    repo = env.root / "checkout"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    composite = env.task("dev-ab", "DEV", kind="composite2", constituents=["dev-a", "dev-b"])
    for spec in (env.conf([env.task("ho-a", "HOLDOUT")], [H0]), env.conf([composite], [H0]),
                 env.spec([env.task("pr-a", "PROSPECTIVE")], [H0])):
        with pytest.raises(FE.EvalSpecError, match="lies in the git work tree"):
            _plan(env, spec, out=repo / "evals" / "not-yet-made")
    inside = FE.REPO_ROOT / "work" / "evoh-b" / "lid-eval" / f"evals-never-made-{os.getpid()}"
    with pytest.raises(FE.EvalSpecError, match="lies in the repository"):
        _plan(env, env.conf([env.task("ho-a", "HOLDOUT")], [H0]), out=inside)
    assert not inside.exists() and not (repo / "evals").exists()  # refused before anything is written
    assert _plan(env, env.spec([env.task("dev-a", "DEV")], [H0]), out=repo / "evals" / "dev").schedule  # ordinary DEV
    with pytest.raises(FE.EvalSpecError, match="under the stream task root"):
        _plan(env, env.spec([env.task("dev-a", "DEV")], [H0]), out=env.root / "tasks" / "evals",
              cfg=env.cfg(task_roots=[str(env.root / "tasks")]))
    shutil.copytree(env.bundles["pr-a"], repo / "pr-a")
    shutil.copytree(env.bundles["ho-a"], repo / "ho-a")
    with pytest.raises(FE.EvalSpecError, match="PROSPECTIVE bundle of pr-a lies in the git work tree"):
        _plan(env, env.spec([{**env.task("pr-a", "PROSPECTIVE"), "bundle": str(repo / "pr-a")}], [H0]))
    assert _plan(env, env.conf([{**env.task("ho-a", "HOLDOUT"), "bundle": str(repo / "ho-a")}], [H0])).schedule
    assert FE.git_work_tree(repo / "a" / "b") == repo.resolve() and FE.git_work_tree(env.root / "eval") is None


def persistent_private_cases(root: Path) -> tuple[Path, dict[str, Path]]:
    """A git repository with committed `.gitignore` rules and one output path per case (its directory not yet made):
    `ok` lies in a git-ignored, owner-only, untracked directory; every other case breaks exactly one condition."""
    import subprocess

    repo = root / "persist-repo"
    repo.mkdir()

    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@example.org", "-c", "user.name=t",
                        "-c", "commit.gpgsign=false", *args], check=True, capture_output=True)

    git("init", "-q")
    (repo / ".gitignore").write_text("/.evoh-private/\n/.open-private/\n/.tracked-private/\n", encoding="utf-8")
    git("add", ".gitignore")
    git("commit", "-q", "-m", "rules")
    names = (".evoh-private", ".open-private", ".tracked-private", ".excluded-private", ".uncommitted-private", "plain")
    for name in names:
        (repo / name).mkdir()
        os.chmod(repo / name, 0o700)
    os.chmod(repo / ".open-private", 0o755)
    (repo / ".tracked-private" / "kept.txt").write_text("x\n", encoding="utf-8")
    git("add", "-f", ".tracked-private/kept.txt")
    git("commit", "-q", "-m", "tracked")
    (repo / ".git" / "info").mkdir(parents=True, exist_ok=True)
    with (repo / ".git" / "info" / "exclude").open("a", encoding="utf-8") as fh:
        fh.write("/.excluded-private/\n")
    with (repo / ".gitignore").open("a", encoding="utf-8") as fh:
        fh.write("/.uncommitted-private/\n")
    (repo / "link").symlink_to(repo / ".evoh-private", target_is_directory=True)
    return repo, {"ok": repo / ".evoh-private" / "stage-b" / "out", "not_ignored": repo / "plain" / "out",
                  "exclude_only": repo / ".excluded-private" / "out", "uncommitted_rule": repo / ".uncommitted-private" / "out",
                  "mode_0755": repo / ".open-private" / "out", "symlink": repo / "link" / "out",
                  "tracked": repo / ".tracked-private" / "out"}


def test_persistent_private_directory_conditions(tmp_path: Path) -> None:
    """Accepted only when every condition holds: inside a git work tree, git-ignored by a committed `.gitignore` rule
    (not `.git/info/exclude`, not an uncommitted rule), owner-only, untracked, no symlink on the path."""
    if shutil.which("git") is None:
        pytest.skip("git missing")
    repo, cases = persistent_private_cases(tmp_path)
    for name, out in cases.items():
        ok, reason = FE.persistent_private_dir_ok(out)
        assert ok == (name == "ok"), (name, reason)
    assert FE.persistent_private_dir_ok(repo / ".evoh-private")[0]
    assert not FE.persistent_private_dir_ok(repo)[0] and not FE.persistent_private_dir_ok(tmp_path / "elsewhere")[0]
    assert FE.persistent_private_dir_ok(cases["symlink"])[1].endswith("is a symlink")
    assert "not 700" in FE.persistent_private_dir_ok(cases["mode_0755"])[1]
    assert "holds tracked files" in FE.persistent_private_dir_ok(cases["tracked"])[1]
    assert "only by .git/info/exclude" in FE.persistent_private_dir_ok(cases["exclude_only"])[1]
    assert "uncommitted rule" in FE.persistent_private_dir_ok(cases["uncommitted_rule"])[1]


def test_custody_accepts_a_persistent_private_directory_in_a_git_work_tree(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    """Private outputs may persist in a git-ignored (committed rule), owner-only, untracked directory with no symlink on
    its path; any other directory in a git work tree is refused as before. Under an enclosing `.opencode/` executor
    workspaces move to the workspace root, which must itself be outside every git work tree."""
    if shutil.which("git") is None:
        pytest.skip("git missing")
    repo, cases = persistent_private_cases(env.root)
    specs = (env.conf([env.task("ho-a", "HOLDOUT")], [H0]), env.spec([env.task("pr-a", "PROSPECTIVE")], [H0]))
    for spec in specs:
        assert _plan(env, spec, out=cases["ok"]).schedule
        for name, out in cases.items():
            if name != "ok":
                with pytest.raises(FE.EvalSpecError, match="lies in the git work tree .*not a persistent private directory"):
                    _plan(env, spec, out=out)
    (repo / ".opencode").mkdir()
    monkeypatch.setenv("EVOH_WORKSPACE_ROOT", str(env.root / "ws-root"))
    assert _plan(env, specs[0], out=cases["ok"]).schedule
    monkeypatch.setenv("EVOH_WORKSPACE_ROOT", str(repo / "plain" / "ws-root"))
    with pytest.raises(FE.EvalSpecError, match="enclosing .opencode"):
        _plan(env, specs[0], out=cases["ok"])
    import subprocess

    other = env.root / "other-repo"
    subprocess.run(["git", "init", "-q", str(other)], check=True)
    monkeypatch.setenv("EVOH_WORKSPACE_ROOT", str(other / "ws-root"))
    with pytest.raises(FE.EvalSpecError, match="enclosing .opencode"):
        _plan(env, specs[0], out=cases["ok"])


def test_jsonl_skips_only_a_torn_final_line(env: Env, tmp_path: Path) -> None:
    """A crash's torn final line is skipped (and cut before the next append, so it never becomes a middle line);
    an unparsable line before the last one is corruption and is never read past."""
    p = tmp_path / "rows.jsonl"
    p.write_text('{"a": 1}\n{"a": 2}\n{"a": 3', encoding="utf-8")
    assert FE.read_jsonl(p) == [{"a": 1}, {"a": 2}]
    FE.append_jsonl_durable(p, {"a": 4})
    assert p.read_text() == '{"a": 1}\n{"a": 2}\n{"a": 4}\n'
    long = tmp_path / "long.jsonl"
    long.write_text("x" * 200_000, encoding="utf-8")  # a torn line longer than one read
    FE.append_jsonl_durable(long, {"b": 1})
    assert long.read_text() == '{"b": 1}\n'
    p.write_text('{"a": 1}\n{"a": 2\n{"a": 3}\n', encoding="utf-8")
    with pytest.raises(FE.TornJsonlError, match="line 2 of 3"):
        FE.read_jsonl(p)
    spec = env.spec([env.task("dev-a", "DEV"), env.task("dev-b", "DEV")], [H0])
    _evaluate(env, spec, FakeFactory())
    runs = env.root / "eval" / "runs.jsonl"
    first, second = runs.read_text().splitlines()
    runs.write_text(first + "\n" + second[:40], encoding="utf-8")  # the second row torn by a crash: that unit re-runs
    factory = FakeFactory()
    res, _ = _evaluate(env, spec, factory)
    assert res.status == "complete" and len(factory.calls) == 1 and len(_rows(env)) == 2
    runs.write_text(first[:40] + "\n" + runs.read_text().split("\n", 1)[1], encoding="utf-8")
    with pytest.raises(FE.TornJsonlError):
        _evaluate(env, spec, FakeFactory())


# ── E4 schedule ──────────────────────────────────────────────────────────────────────────────


def test_e4_schedule_is_reproducible_balanced_and_written_before_any_run(env: Env) -> None:
    tasks, arms = ["t1", "t2", "t3"], ["a", "b", "c"]
    s1 = FE.build_schedule(tasks, arms, 2, seed=11)
    assert s1 == FE.build_schedule(list(reversed(tasks)), list(reversed(arms)), 2, seed=11)  # spec order is irrelevant
    assert [u.key for u in s1] != [u.key for u in FE.build_schedule(tasks, arms, 2, seed=12)]
    assert sorted(u.key for u in s1) == sorted(FE.unit_key(t, a, r) for t in tasks for a in arms for r in (1, 2))
    blocks: dict[int, list[FE.ScheduleUnit]] = {}
    for u in s1:
        blocks.setdefault(u.block_index, []).append(u)
    assert all(sorted(u.arm for u in b) == arms and len({(u.task_id, u.replicate) for u in b}) == 1 for b in blocks.values())
    assert [u.index for u in s1] == list(range(len(s1))) and {u.propensity for u in s1} == {1.0}

    seen: list[bool] = []

    def check(task: str, arm: str, run_id: str, run_dir: Path) -> None:
        seen.append((env.root / "eval" / "schedule.jsonl").is_file())

    spec = env.spec([env.task("dev-a", "DEV"), env.task("dev-b", "DEV")], [H0, STOCK], replicates=2)
    res, plan = _evaluate(env, spec, FakeFactory(on_call=check))
    assert seen and all(seen)
    rows = FE.read_jsonl(env.root / "eval" / "schedule.jsonl")
    assert [r["unit_key"] for r in rows] == [u.key for u in plan.schedule]
    assert all(r["propensity"] == 1.0 and r["design"] == FE.DESIGN and r["seed"] == 7 for r in rows)
    order = [r["unit_key"] for r in sorted(_rows(env), key=lambda r: r["schedule_index"])]
    assert order == [u.key for u in plan.schedule]  # parallel 1: runs follow the schedule
    (env.root / "eval" / "schedule.jsonl").write_text("".join(json.dumps(r) + "\n" for r in reversed(rows)))
    with pytest.raises(FE.EvalSpecError, match="differs from the schedule"):
        _evaluate(env, spec, FakeFactory())


# ── E5 outcomes by the stream's rules; infrastructure missing, never 0 ───────────────────────


class SetupFailed(RuntimeError):
    """A declared task setup that failed on the start state (`task_spec`'s `infra_error = True` convention)."""

    infra_error = True


# Run fixtures for the equality with the stream's own functions (name -> the fake launcher's behaviour).
STREAM_CASES: dict[str, Behaviour] = {
    "full pass": Behaviour(),
    "partial repair": Behaviour(f2p=(1, 2), hidden="failed"),
    "T0 failed": Behaviour(t0=False, hidden="failed", f2p=(0, 2)),
    "T0 inconclusive (Maven)": Behaviour(t0=None),
    "hidden inconclusive": Behaviour(hidden="inconclusive"),
    "hidden not evaluable": Behaviour(evaluable=False, hidden="failed", f2p=(0, 2)),
    "unsettled: no hidden outcome": Behaviour(hidden=None),
    "wall cap": Behaviour(error="episode stop=wall_cap exit=-9"),
    "non-zero executor exit": Behaviour(error="episode stop=completed exit=1"),
    "episode did not run": Behaviour(ok=False, error="episode stop=completed exit=0"),
    "infra_error setup": Behaviour(error="infra_error: SetupFailed: setup failed on the start state"),
}


@pytest.mark.parametrize("case", sorted(STREAM_CASES))
def test_e5_outcomes_equal_the_stream_functions_on_the_same_runs(env: Env, case: str) -> None:
    """Single source of truth: a row's outcome is `evo_runner.graded_outcome` of the run it recorded, and `full_pass`
    is `evo_runner._full_pass` of it unless the rollout failed (an errored or not-ok rollout is no full pass, as its
    graded outcome is 0; an infrastructure failure is missing)."""
    from core.evo_runner import _full_pass, graded_outcome

    factory = FakeFactory(lambda t, a: STREAM_CASES[case])
    res, _ = _evaluate(env, env.spec([env.task("dev-a", "DEV")], [H0]), factory)
    (row,) = _rows(env)
    launcher, rv = factory.returned[row["run_id"]]
    infra = rv.error.startswith("infra_error: ")
    errored = bool(rv.error) or not rv.ok
    assert row["graded_outcome"] == graded_outcome(launcher, rv)
    assert row["full_pass"] == (None if infra else False if errored else _full_pass(launcher, rv))
    if errored and not infra:
        assert row["graded_outcome"] == 0.0 and row["full_pass"] is False  # consistent: a failed rollout fully fails
    assert row["status"] == ("infra_error" if infra else "completed") and res.totals[row["status"]] == 1
    assert row["label_settled"] == (graded_outcome(launcher, rv) is not None)
    if infra:  # E5: the stream's infrastructure failure is missing, never 0
        assert all(row[k] is None for k in ("graded_outcome", "full_pass", "f2p_fraction", "constituent_outcomes"))


def test_e5_stream_rules_pinned_values_and_diagnostics(env: Env) -> None:
    """The cases where the stream's rule differs from a naive reading: errored episodes and Maven T0 are scored 0, and
    a failed rollout is never a full pass, whatever its workspace holds."""
    want = {"non-zero executor exit": (0.0, False), "episode did not run": (0.0, False), "wall cap": (0.0, False),
            "T0 inconclusive (Maven)": (0.0, False), "T0 failed": (0.0, False), "full pass": (1.0, True),
            "unsettled: no hidden outcome": (None, None), "infra_error setup": (None, None)}
    for case, (graded, full) in want.items():
        shutil.rmtree(env.root / "eval", ignore_errors=True)
        _evaluate(env, env.spec([env.task("dev-a", "DEV")], [H0]), FakeFactory(lambda t, a, c=case: STREAM_CASES[c]))
        (row,) = _rows(env)
        assert (row["graded_outcome"], row["full_pass"]) == (graded, full), case
        if case == "wall cap":  # diagnostics: what the workspace it left would score
            assert "would score 1.0 (full pass True)" in row["status_detail"]
            assert row["episode_error"] == "episode stop=wall_cap exit=-9"
    # The reviewer's reproductions: a wall-cap stop with exit 0, and a crashed episode, on fully repaired workspaces.
    for beh in (Behaviour(error="episode stop=wall_cap exit=0"), Behaviour(error="RuntimeError: opencode crashed", ok=False)):
        shutil.rmtree(env.root / "eval", ignore_errors=True)
        _evaluate(env, env.spec([env.task("dev-a", "DEV")], [H0]), FakeFactory(lambda t, a, b=beh: b))
        (row,) = _rows(env)
        assert (row["status"], row["graded_outcome"], row["full_pass"]) == ("completed", 0.0, False), row


def test_e5_errored_composites_repair_no_constituent(env: Env) -> None:
    """A composite whose rollout failed is 0 with no full pass, so no constituent counts as repaired (all false, the
    totals as P2 reports them); an infrastructure failure has no constituent outcomes at all."""
    task = env.task("dev-ab", "DEV", kind="composite2", constituents=["dev-a", "dev-b"])
    repaired = {"T#a": "passed", "T#b": "passed"}
    for beh in (Behaviour(error="episode stop=wall_cap exit=-9", per_test=repaired),
                Behaviour(ok=False, error="episode stop=completed exit=0", per_test=repaired)):
        shutil.rmtree(env.root / "eval", ignore_errors=True)
        _evaluate(env, env.conf([task], [H0]), FakeFactory(lambda t, a, b=beh: b))
        (row,) = _rows(env)
        assert (row["graded_outcome"], row["full_pass"]) == (0.0, False)
        cons = row["constituent_outcomes"]
        assert set(cons) == {"dev-a", "dev-b"} and all(c["full"] is False and c["f2p_passed"] == 0 for c in cons.values())
        assert "errored rollout" in row["constituent_outcomes_note"]
    shutil.rmtree(env.root / "eval")
    _evaluate(env, env.conf([task], [H0]), FakeFactory(lambda t, a: STREAM_CASES["infra_error setup"]))
    (row,) = _rows(env)
    assert row["status"] == "infra_error" and row["constituent_outcomes"] is None


def test_e5_a_rollout_that_raises_is_recorded_as_the_stream_records_it(env: Env) -> None:
    """A launcher exception becomes `recursion_v2._roll`'s RunView: 0 for the arm, missing only for `infra_error`."""
    from core import recursion_v2 as R
    from core.evo_runner import graded_outcome

    class Raising:
        def __init__(self, exc: BaseException) -> None:
            self.exc = exc

        def materialise(self, tree: Any, **_kw: Any) -> Any:
            raise self.exc

    for exc, status, graded in ((RuntimeError("gateway did not start: /held/out/Secret.java"), "completed", 0.0),
                                (SetupFailed("setup failed: /held/out/Secret.java"), "infra_error", None)):
        stream_rv = R._roll(Raising(exc), task_id="dev-a", label="a1", tree={}, runs_root=env.root / "r", timeout=60,
                            hooks=R.RecursionHooks(), allow_subagents=True, run_prefix="h0-r1-")
        ours = FE.exception_run_view(exc, run_id=stream_rv.run_id, run_dir=stream_rv.run_dir, tree={})
        assert (ours.error, ours.ok, ours.delivered, ours.harness_fingerprint) == \
            (stream_rv.error, stream_rv.ok, stream_rv.delivered, stream_rv.harness_fingerprint)
        shutil.rmtree(env.root / "eval", ignore_errors=True)
        _evaluate(env, env.spec([env.task("dev-a", "DEV")], [H0]), FakeFactory(lambda t, a, e=exc: Behaviour(raise_=e)))
        (row,) = _rows(env)
        assert (row["status"], row["graded_outcome"]) == (status, graded) == (status, graded_outcome(FE._NoLauncher(), stream_rv))
        assert "Secret" not in json.dumps(row)  # the message stays next to the run, rows carry the type only
        assert "Secret" in (Path(row["run_dir"]) / "eval_error.txt").read_text()
        assert Path(row["run_dir"]).is_relative_to(env.root / "eval")  # inside the (private) output directory


def test_e5_failures_before_the_rollout_are_infrastructure(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    """Adapter load, launcher construction, the T0 baseline and materialising the tree come before the rollout: their
    failure is `infra_error` (missing), never the arm's 0. A failure inside the rollout stays the stream's 0."""
    from core.substrate_v2 import OpencodeV2Substrate

    class Boom(RuntimeError):
        pass

    def boom(*_a: Any, **_k: Any) -> Any:
        raise Boom("T0 baseline: mvn offline resolution failed for /held/out/Secret.java")

    class NoLauncher(FakeFactory):
        def __call__(self, **kw: Any) -> Any:  # type: ignore[override]
            boom()

    spec = env.spec([env.task("dev-a", "DEV")], [H0])
    stages: dict[str, Callable[[pytest.MonkeyPatch], FakeFactory]] = {
        "launcher construction": lambda m: NoLauncher(),
        "adapter load": lambda m: (m.setattr(FE.FrozenEvaluation, "_adapter", boom), FakeFactory())[1],
        "T0 baseline": lambda m: (m.setattr(FakeLauncher, "ensure_baseline", boom), FakeFactory())[1],
        "materialise": lambda m: (m.setattr(OpencodeV2Substrate, "materialise", boom), FakeFactory())[1],
    }
    for stage, make in stages.items():
        shutil.rmtree(env.root / "eval", ignore_errors=True)
        with monkeypatch.context() as m:  # each stage's patch is undone before the next
            factory = make(m)
            res, _ = _evaluate(env, spec, factory)
        (row,) = _rows(env)
        assert (row["status"], row["graded_outcome"], row["full_pass"], row["label_settled"]) == \
            ("infra_error", None, None, False), stage
        assert row["episode_error"] == "infra_error: Boom" and "Secret" not in json.dumps(row), stage
        assert res.totals["infra_error"] == 1 and not factory.calls, stage
    shutil.rmtree(env.root / "eval")
    _evaluate(env, spec, FakeFactory(lambda t, a: Behaviour(raise_=Boom("inside the rollout"))))
    (row,) = _rows(env)
    assert (row["status"], row["graded_outcome"], row["full_pass"]) == ("completed", 0.0, False)


def test_e5_kernel_sandbox_unavailable_fails_closed(env: Env) -> None:
    """No sandbox: nothing is scored (neither 0 nor missing), the unit stays pending and the evaluation stops."""
    from core.kernel_sandbox import KernelSandboxUnavailable

    spec = env.conf([env.task("ho-a", "HOLDOUT"), env.task("dev-a", "DEV")], [H0])
    factory = FakeFactory(lambda t, a: Behaviour(raise_=KernelSandboxUnavailable("no working bwrap")))
    res, _ = _evaluate(env, spec, factory)
    assert res.status == "sandbox_unavailable" and res.exit_code == 1 and _rows(env) == []
    assert len(factory.calls) == 1 and res.totals["pending"] == 2  # nothing more was dispatched
    res, _ = _evaluate(env, spec, FakeFactory())  # the host has a sandbox again: the resume runs both
    assert res.status == "complete" and res.totals["completed"] == 2


def test_e5_retry_infra_errors_runs_a_new_attempt(env: Env) -> None:
    spec = env.spec([env.task("dev-a", "DEV")], [H0])
    _evaluate(env, spec, FakeFactory(lambda t, a: Behaviour(raise_=SetupFailed("flaky setup"))))
    res, _ = _evaluate(env, spec, FakeFactory())  # infra_error is terminal by default
    assert res.totals["infra_error"] == 1 and len(_rows(env)) == 1
    res, _ = _evaluate(env, spec, FakeFactory(), retry_infra=True)
    rows = _rows(env)
    assert res.totals["completed"] == 1 and [r["attempt"] for r in rows] == [1, 2]
    assert FE.final_rows(rows)["dev-a|h0|r1"]["status"] == "completed"


# ── E6 spend cap and resume ──────────────────────────────────────────────────────────────────


def test_e6_spend_cap_checked_before_every_dispatch_then_resume_skips_completed(env: Env) -> None:
    calls: list[str] = []

    class Spy:
        def __init__(self, guard: SpendGuard) -> None:
            self.guard = guard

        def __call__(self, kind: str, label: str) -> None:
            calls.append(label)
            self.guard(kind, label)

        def spent(self) -> float:
            return self.guard.spent()

    spec = env.conf([env.task("dev-a", "DEV"), env.task("dev-b", "DEV"), env.task("ho-a", "HOLDOUT")], [H0, STOCK])
    plan = _plan(env, spec)
    ledger = BudgetLedger(UNITS)
    factory = FakeFactory(lambda t, a: Behaviour(cost_usd=1.0))
    factory.ledger = ledger
    deps = FE.EvalDeps(ledger=ledger, guard=Spy(SpendGuard(ledger, cap_usd=3.1, margin_usd=0.0)), launcher_factory=factory,
                       mode="test", infra_epoch="epoch:test", config_digest=env.cfg().digest())
    res = FE.FrozenEvaluation(plan, deps).run()
    assert res.status == "spend_capped" and res.exit_code == 3
    assert len(factory.calls) == 4 and len(calls) == 5  # four dispatched, the fifth refused by the guard
    rows = _rows(env)
    assert [r["status"] for r in rows] == ["completed"] * 4 + ["spend_capped"]
    assert all(r["cost_usd"] == 1.0 for r in rows[:4]) and res.totals["pending"] == 2
    capped_key = rows[-1]["unit_key"]

    factory2 = FakeFactory(lambda t, a: Behaviour(cost_usd=1.0))
    res2, plan2 = _evaluate(env, spec, factory2, cap=100.0)  # same spec and directory, a higher cap: resume
    assert res2.status == "complete" and res2.exit_code == 0
    done_before = {r["unit_key"] for r in rows[:4]}
    assert {f"{c['task']}|{c['arm']}|r1" for c in factory2.calls} == {u.key for u in plan2.schedule} - done_before
    assert capped_key in {f"{c['task']}|{c['arm']}|r1" for c in factory2.calls}
    final = FE.final_rows(_rows(env))
    assert set(final) == {u.key for u in plan2.schedule} and {r["status"] for r in final.values()} == {"completed"}
    res3, _ = _evaluate(env, spec, FakeFactory())  # idempotent: nothing left to run
    assert res3.status == "complete" and len(_rows(env)) == 7
    rec = json.loads((env.root / "eval" / "eval.json").read_text())
    assert [i["status"] for i in rec["invocations"]] == ["spend_capped", "complete", "complete"]


def test_e6_a_resume_with_another_spec_or_a_held_directory_is_refused(env: Env) -> None:
    spec = env.spec([env.task("dev-a", "DEV")], [H0])
    _evaluate(env, spec, FakeFactory())
    with pytest.raises(FE.EvalSpecError, match="of another spec"):
        _evaluate(env, {**spec, "seed": 8}, FakeFactory())
    _evaluate(env, {**spec, "cap_usd": 9.0, "parallel": 2}, FakeFactory())  # operational keys may change
    with FE._flock(env.root / "eval" / "eval.lock"):
        with pytest.raises(FE.EvalLocked):
            _evaluate(env, spec, FakeFactory())


def test_e6_resume_keeps_the_first_identity_and_refuses_mode_or_executor_changes(env: Env) -> None:
    spec = env.spec([env.task("dev-a", "DEV"), env.task("dev-b", "DEV")], [H0])
    res, _ = _evaluate(env, spec, FakeFactory(lambda t, a: Behaviour(cost_usd=1.0)), cap=0.5, epoch="epoch:one")
    assert res.status == "spend_capped" and res.totals["completed"] == 1
    with pytest.raises(FE.EvalSpecError, match="mix"):
        _evaluate(env, spec, FakeFactory(), epoch="epoch:one", mode="mock")
    with pytest.raises(FE.EvalSpecError, match="executor configuration differs"):
        _evaluate(env, spec, FakeFactory(), epoch="epoch:one", executor=FE.ExecutorConfig(model=MOCK, roles=ROLES, step_cap=16))
    res, _ = _evaluate(env, spec, FakeFactory(), epoch="epoch:two")  # e.g. the harness code changed in between
    assert res.status == "complete"
    rec = json.loads((env.root / "eval" / "eval.json").read_text())
    assert rec["infra_epoch"] == "epoch:one" and rec["infra_epochs"] == ["epoch:one", "epoch:two"]
    assert [i["infra_epoch"] for i in rec["invocations"]] == ["epoch:one", "epoch:two"]
    assert sorted(r["infra_epoch"] for r in _rows(env) if r["status"] == "completed") == ["epoch:one", "epoch:two"]
    assert "infra epoch changed" in (env.root / "eval" / "summary.md").read_text()


def test_e6_confirmatory_resume_refuses_another_epoch_or_analysis_hash(env: Env) -> None:
    conf = env.conf([env.task("pr-c", "PROSPECTIVE"), env.task("pr-a", "PROSPECTIVE")], [H0])
    res, _ = _evaluate(env, conf, FakeFactory(lambda t, a: Behaviour(cost_usd=1.0)), cap=0.5, epoch="epoch:one")
    assert res.status == "spend_capped" and res.totals["completed"] == 1
    with pytest.raises(FE.EvalSpecError, match="began under infra epoch epoch:one"):
        _evaluate(env, conf, FakeFactory(), epoch="epoch:two")
    refrozen = env.root / "refrozen.json"  # even a re-freeze does not move a confirmatory evaluation that began
    refrozen.write_text(json.dumps({"analysis_code_sha256": "cd" * 32}), encoding="utf-8")
    with pytest.raises(FE.EvalSpecError, match="analysis_code_sha256 changed"):
        _evaluate(env, {**conf, "analysis_code_sha256": "cd" * 32}, FakeFactory(), epoch="epoch:one", freeze_path=refrozen)
    # The evaluation modules are outside the stream epoch, so a change to them is refused on its own.
    import core.infra_identity as II

    real = II.evaluation_code_sha256
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(II, "evaluation_code_sha256", lambda *a, **k: "ef" * 32)
        with pytest.raises(FE.EvalSpecError, match="evaluation code changed"):
            _evaluate(env, conf, FakeFactory(), epoch="epoch:one")
    assert II.evaluation_code_sha256 is real
    res, _ = _evaluate(env, conf, FakeFactory(), epoch="epoch:one")  # the pinned epoch resumes
    assert res.status == "complete" and res.totals["completed"] == 2
    rec = json.loads((env.root / "eval" / "eval.json").read_text())
    assert rec["infra_epochs"] == ["epoch:one"] and {i["infra_epoch"] for i in rec["invocations"]} == {"epoch:one"}


def test_e6_resume_refuses_other_resolved_arms_or_configuration(env: Env, seed_tree: dict[str, str],
                                                                monkeypatch: pytest.MonkeyPatch) -> None:
    """A resume runs the arms as first resolved (frozen in eval.json) under the first configuration: other mechanisms
    (C10, C12, ...) or another tree are refused, never silently mixed into one evaluation (any purpose)."""
    monkeypatch.setattr(FE, "seed_program_tree", lambda: dict(seed_tree))  # other packages edit the seeds meanwhile

    class OneThenCap:
        def __init__(self) -> None:
            self.n = 0

        def __call__(self, kind: str, label: str) -> None:
            from core.ledger import SpendCapReached

            self.n += 1
            if self.n > 1:
                raise SpendCapReached("cap")

    spec = env.spec([env.task("dev-a", "DEV"), env.task("dev-b", "DEV")], [H0, {"name": "h0p", "tree": "h0p"}])
    first = FakeFactory()
    res, _ = _evaluate(env, spec, first, guard=OneThenCap())
    assert res.status == "spend_capped" and res.totals["completed"] == 1
    rec = json.loads((env.root / "eval" / "eval.json").read_text())
    assert rec["arms"]["h0"]["c10"] is True and rec["arms"]["h0"]["c12"] is True and rec["config_digest"] == env.cfg().digest()
    other = env.cfg(mechanisms={"c12_call_budget": False, "c10_required_checks": False})
    with pytest.raises(FE.EvalSpecError, match="resolved configuration differs"):  # the config digest
        _evaluate(env, spec, FakeFactory(), cfg=other)
    with pytest.raises(FE.EvalSpecError, match=r"arm h0 resolves differently.*c10 True -> False.*c12 True -> False"):
        _evaluate(env, spec, FakeFactory(), cfg=other, config_digest=env.cfg().digest())  # the arms themselves
    with monkeypatch.context() as m:
        md = next(k for k in seed_tree if k.endswith("PROGRAM.md"))
        m.setattr(FE, "seed_program_tree", lambda: {**seed_tree, md: seed_tree[md] + "\nChanged since the first invocation.\n"})
        with pytest.raises(FE.EvalSpecError, match="arm h0p resolves differently.*tree_fingerprint"):
            _evaluate(env, spec, FakeFactory())
    assert json.loads((env.root / "eval" / "eval.json").read_text())["arms"] == rec["arms"]
    second = FakeFactory()
    res, _ = _evaluate(env, spec, second)  # the same configuration resumes with the same switches
    assert res.status == "complete" and {c["settings"]["c12"] for c in first.calls + second.calls} == {True}
    assert {c["c10"] for c in first.calls + second.calls} == {True}


def test_confirmatory_analysis_hash_is_checked_against_the_freeze_record(env: Env) -> None:
    conf = env.conf([env.task("pr-c", "PROSPECTIVE")], [H0])
    with pytest.raises(FE.EvalSpecError, match="needs the analysis freeze record"):  # before the freeze: refused
        _plan(env, conf, freeze_path=env.root / "no-freeze.json")
    with pytest.raises(FE.EvalSpecError, match="needs the analysis freeze record"):  # whatever the tasks
        _plan(env, env.conf([env.task("dev-a", "DEV")], [H0]), freeze_path=env.root / "no-freeze.json")
    other = env.root / "other-freeze.json"
    other.write_text(json.dumps({"schema": "evoh.lid_eval_freeze/v1", "analysis_code_sha256": "cd" * 32}))
    with pytest.raises(FE.EvalSpecError, match="differs from the frozen"):
        _plan(env, conf, freeze_path=other)
    other.write_text(json.dumps({"schema": "evoh.lid_eval_freeze/v1"}))
    with pytest.raises(FE.EvalSpecError, match="holds no analysis_code_sha256"):
        _plan(env, conf, freeze_path=other)
    _evaluate(env, conf, FakeFactory())
    rec = json.loads((env.root / "eval" / "eval.json").read_text())
    assert rec["analysis_code_check"] == {"status": "verified", "freeze_path": str(env.freeze), "frozen_sha256": FROZEN}
    assert _plan(env, env.spec([env.task("dev-a", "DEV")], [H0]), freeze_path=env.root / "none.json").analysis_check is None


def test_freeze_record_is_the_analysis_packages() -> None:
    """The record checked by default is the one `evoh lid-eval freeze` writes (`core.lid_eval_analysis.FREEZE_PATH`)."""
    import inspect

    analysis = pytest.importorskip("core.lid_eval_analysis")
    assert RESEARCH_FREEZE_PATH == analysis.FREEZE_PATH
    assert RESEARCH_EXPOSURE_LOG == analysis.EXPOSURE_LOG  # the log the analysis reads is the one evaluations append to
    assert inspect.signature(FE.plan_evaluation).parameters["freeze_path"].default is None  # resolved at call time


@pytest.mark.parametrize("task, why", [(("ho-a", "HOLDOUT", {}), "a HOLDOUT task"),
                                       (("pr-c", "PROSPECTIVE", {}), "a confirmatory-panel task"),
                                       (("dev-ab", "DEV", {"kind": "composite2", "constituents": ["dev-a", "dev-b"]}),
                                        "an evaluation-only DEV task")])
@pytest.mark.parametrize("purpose", ["screening", "pilot", "reference", "checkpoint"])
def test_protected_tasks_fail_closed_before_the_freeze(env: Env, task: tuple[str, str, dict[str, Any]], why: str,
                                                       purpose: str) -> None:
    """HOLDOUT, the confirmatory panel and evaluation-only DEV tasks open only for a confirmatory evaluation whose hash
    equals the frozen one: any other purpose is refused before anything runs (no `not_frozen`-and-proceed path)."""
    tid, split, kw = task
    with pytest.raises(FE.EvalSpecError, match=f"{tid} \\({why}\\)"):
        _evaluate(env, env.spec([env.task(tid, split, **kw), env.task("dev-a", "DEV")], [H0], purpose=purpose), FakeFactory())
    assert not env.log.exists() and not (env.root / "eval").exists()


def test_protected_tasks_are_rechecked_against_the_freeze_at_admission(env: Env) -> None:
    """The freeze is read again inside the exposure lock at every admission: a record that disappears or changes after
    planning refuses the remaining protected units (ordinary DEV units still run)."""
    spec = env.conf([env.task("ho-a", "HOLDOUT"), env.task("dev-ab", "DEV", kind="composite2", constituents=["dev-a", "dev-b"]),
                     env.task("pr-c", "PROSPECTIVE"), env.task("dev-a", "DEV")], [H0])
    plan = _plan(env, spec)
    env.freeze.write_text(json.dumps({"analysis_code_sha256": "cd" * 32}), encoding="utf-8")  # re-frozen after planning
    ledger = BudgetLedger(UNITS)
    res = FE.FrozenEvaluation(plan, FE.EvalDeps(ledger=ledger, guard=SpendGuard(ledger, cap_usd=10.0, margin_usd=0.0),
                                                 launcher_factory=FakeFactory(), mode="test")).run()
    rows = {r["task_id"]: r for r in _rows(env)}
    assert {t: r["status"] for t, r in rows.items()} == {"ho-a": "refused", "dev-ab": "refused", "pr-c": "refused",
                                                         "dev-a": "completed"}
    assert all("equals the frozen hash" in rows[t]["status_detail"] for t in ("ho-a", "dev-ab", "pr-c"))
    assert not env.log.exists() and res.exit_code == 2
    env.freeze.unlink()
    shutil.rmtree(env.root / "eval")
    res = FE.FrozenEvaluation(plan, FE.EvalDeps(ledger=ledger, guard=SpendGuard(ledger, cap_usd=10.0, margin_usd=0.0),
                                                 launcher_factory=FakeFactory(), mode="test")).run()
    assert {r["task_id"] for r in _rows(env) if r["status"] == "refused"} == {"ho-a", "dev-ab", "pr-c"}
    assert all("no freeze record" in r["status_detail"] for r in _rows(env) if r["status"] == "refused")


# ── detached supervisor progress for evaluation directories (core/runs.py) ───────────────────

FAKE_EVAL = r'''
import json, sys
from pathlib import Path
out = Path(sys.argv[1]); n_ok = int(sys.argv[2])
counter = out / "fake_attempts"
n = int(counter.read_text()) if counter.exists() else 0
counter.write_text(str(n + 1))
with (out / "runs.jsonl").open("a") as fh:  # every attempt finishes one more unit, then crashes until the last
    fh.write(json.dumps({"schema": "evoh.eval_run/v1", "unit_key": f"t|a|r{n + 1}", "status": "completed"}) + "\n")
sys.exit(0 if n + 1 >= n_ok else 1)
'''


def _supervise_eval(tmp_path: Path, out: Path, progress: str | None) -> Any:
    import subprocess

    script = tmp_path / "fake_eval.py"
    script.write_text(FAKE_EVAL)
    out.mkdir(parents=True, exist_ok=True)
    pkg = Path(FE.__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": str(pkg), "PYTHONDONTWRITEBYTECODE": "1"}
    return subprocess.run([sys.executable, "-m", "core.runs", "supervise", "--out-dir", str(out), "--restart-delay", "0.1",
                           "--max-crashes", "3", *(("--progress", progress) if progress else ()), "--", sys.executable,
                           str(script), str(out), "5"], cwd=str(pkg), env=env, capture_output=True, text=True, timeout=120)


def test_supervisor_counts_finished_units_as_progress_for_evaluations(tmp_path: Path) -> None:
    from core.runs import eval_units_done, run_progress

    res = _supervise_eval(tmp_path, tmp_path / "eval", "eval_units")
    st = json.loads((tmp_path / "eval" / "status.json").read_text())
    assert res.returncode == 0 and (tmp_path / "eval" / "COMPLETE").is_file(), res.stdout + res.stderr
    assert [a["classification"] for a in st["attempts"]] == ["crash"] * 4 + ["complete"]
    assert [(a["units_before"], a["units_after"]) for a in st["attempts"]] == [(i, i + 1) for i in range(5)]
    assert json.loads((tmp_path / "eval" / "COMPLETE").read_text())["eval_units_done"] == 5
    # Streams keep their measure (committed blocks): the same crashes without a new block stop after three.
    res = _supervise_eval(tmp_path, tmp_path / "stream-like", None)
    stopped = json.loads((tmp_path / "stream-like" / "STOPPED").read_text())
    assert res.returncode == 1 and stopped["reason"] == "crash_loop" and stopped["blocks_committed"] == 0
    assert "blocks_before" in json.loads((tmp_path / "stream-like" / "status.json").read_text())["attempts"][0]
    # The count: the last row of each unit, finished runs only (a refusal or a spend cap ran nothing).
    d = tmp_path / "count"
    d.mkdir()
    rows = [("u1", "spend_capped"), ("u1", "completed"), ("u2", "infra_error"), ("u3", "refused"), ("u4", "completed"),
            ("u4", "spend_capped")]
    (d / "runs.jsonl").write_text("".join(json.dumps({"unit_key": k, "status": s}) + "\n" for k, s in rows) + "{torn")
    assert eval_units_done(d) == 2 == run_progress(d, "eval_units") and run_progress(d) == 0


def test_interrupted_units_stay_pending(env: Env) -> None:
    from core.gateway import GatewayShutdown

    stop = threading.Event()

    def behave(task: str, arm: str) -> Behaviour:
        stop.set()
        return Behaviour(raise_=GatewayShutdown("stop requested"))

    res, _ = _evaluate(env, env.spec([env.task("dev-a", "DEV"), env.task("dev-b", "DEV")], [H0]), FakeFactory(behave), stop_event=stop)
    assert res.status == "interrupted" and _rows(env) == [] and res.totals["pending"] == 2
    res, _ = _evaluate(env, env.spec([env.task("dev-a", "DEV"), env.task("dev-b", "DEV")], [H0]), FakeFactory())
    assert res.totals["completed"] == 2


def test_a_runner_defect_is_raised_not_swallowed(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("defect")

    monkeypatch.setattr(FE, "program_calls_of", broken)
    with pytest.raises(RuntimeError, match="defect"):
        _evaluate(env, env.spec([env.task("dev-a", "DEV"), env.task("dev-b", "DEV")], [H0]), FakeFactory())
    rec = json.loads((env.root / "eval" / "eval.json").read_text())
    assert rec["status"] == "crashed" and rec["exit_code"] == 1 and rec["totals"]["pending"] == 2


# ── rows, arms, settings ─────────────────────────────────────────────────────────────────────


def test_rows_have_the_schema_identity_stamp_program_calls_and_hidden_class(env: Env) -> None:
    from core.block_stream import identity_stamp_problems

    calls = [{"call": 1, "program": "locate_entry_points", "program_hash": "h1", "accepted": True, "abstained": False,
              "oracle_verified": True, "oracle_kind": "java_entry_point", "oracle_claims": {"pointer": "src/Secret.java:12"},
              "subcall_checks": [{"call_id": "c1", "program_hash": "h1", "oracle_kind": "java_entry_point", "oracle_passed": True}],
              "error": "held-out text", "args_digest": "x"}]
    tasks = [env.task("dev-a", "DEV"), env.task("ho-a", "HOLDOUT"), env.task("pr-a", "PROSPECTIVE")]
    res, _ = _evaluate(env, env.conf(tasks, [H0, STOCK]), FakeFactory(lambda t, a: Behaviour(program_calls=calls)))
    rows = _rows(env)
    assert res.totals["completed"] == 6
    for r in rows:
        assert set(r) == set(FE.RUN_ROW_FIELDS) and r["schema"] == FE.RUN_SCHEMA
        assert identity_stamp_problems(r["identity_stamp"]) == []
        assert r["identity_stamp"]["candidate_tree_id"] == "tree:" + r["tree_fingerprint"][:16]
        assert Path(r["trajectory_path"]).is_file() and (Path(r["run_dir"]) / "identity_stamp.json").is_file()
        assert r["hidden_evidence_class"] == {"DEV": "D", "HOLDOUT": "V", "PROSPECTIVE": "F"}[r["split"]]
        (pc,) = r["program_calls"]
        assert set(pc) <= set(FE.PROGRAM_CALL_KEYS) | ROW_CALL_EXTRAS and pc["failed"] is True and pc["locality"] == "bounded"
        assert (pc["subcalls_dispatched"], pc["subcalls_answered"]) == (None, None)  # not recorded by this sidecar
        assert [set(c) for c in pc["subcall_checks"]] == [set(FE.SUBCALL_CHECK_KEYS)]
        assert "oracle_claims" not in pc and "Secret" not in json.dumps(r)
    stock = [r for r in rows if r["arm"] == "stock"]
    assert all(r["executor_settings"] == {} and r["visibility_arm"] is None for r in stock)
    h0 = [r for r in rows if r["arm"] == "h0"]
    assert all(r["executor_settings"]["profile"] == "stock" and r["executor_settings"]["c12"] is True for r in h0)


ROW_CALL_EXTRAS = {"failed", "subcalls_dispatched", "subcalls_answered", "subcall_checks"}


def test_rows_reduce_subcall_checks_to_content_free_fields(env: Env) -> None:
    """A row keeps who asked, the check kind, its verdict, whether it is linked to an input, the input size, the
    locality and whether it is a semantic check (Q1's `semantic`, `semantic_kind`): never the item, the ground truth, the
    model's or the rule's answer, the test id, the target or the input digest. Per program call, the sub-calls
    dispatched and answered (P3's call counts, else its `subcall_inputs` records)."""
    check = {"call_id": "c1", "program_hash": "h", "program_name": "triage_build_log", "sub_call": 0,
             "oracle_kind": "build_fault_frame", "item": "test:com.x.SecretTest#hidden", "ground_truth": "Secret.targetMethod",
             "model_answer": "Secret.targetMethod", "oracle_passed": True, "input_digest": "0123456789abcdef",
             "input_chars": 812, "locality": "unbounded", "linked": True, "link_reason": "Secret named in the input"}
    unlinked = {**check, "sub_call": 1, "linked": False, "oracle_passed": None}  # an input, but not naming the item
    legacy = {k: v for k, v in check.items() if k not in ("linked", "link_reason")}  # before P3 recorded `linked`
    semantic = {**check, "sub_call": 2, "oracle_kind": "triage_fault_site", "oracle_passed": None, "semantic": True,
                "semantic_kind": "fault_site", "rule_answer": "Secret.ruleSite", "test_id": "com.x.SecretTest#t2",
                "target": "Secret.fixSite", "prompt_superset": True, "prompt_log_windowed": False,
                "prompt_sources_included": "Secret"}  # labelled at analysis time from the private record
    inputs = [{"call": 0, "digest": "0123456789abcdef", "chars": 812, "dispatched": True, "answered": True, "refused": False},
              {"call": 1, "digest": "fedcba9876543210", "chars": 90, "dispatched": True, "answered": False, "refused": False},
              {"call": 2, "digest": "00000000000000ff", "chars": 70, "dispatched": False, "answered": False, "refused": True}]
    calls = [{"call": 1, "program": "triage_build_log", "program_hash": "h", "accepted": True, "locality": "unbounded",
              "subcall_checks": [check, unlinked, legacy, "not a mapping", semantic], "subcall_inputs": inputs},
             {"call": 2, "program": "triage_build_log", "program_hash": "h", "accepted": True, "subcalls_dispatched": 7,
              "subcalls_answered": 5, "subcall_inputs": inputs, "subcall_checks": [{"oracle_kind": "Secret answer text"}]}]
    _evaluate(env, env.spec([env.task("dev-a", "DEV")], [H0]), FakeFactory(lambda t, a: Behaviour(program_calls=calls)))
    (row,) = _rows(env)
    text = json.dumps(row)
    for leaked in ("Secret", "SecretTest#hidden", "0123456789abcdef", "fedcba9876543210", "ground_truth", "model_answer",
                   "input_digest", "\"item\"", "link_reason", "rule_answer", "test_id", "\"target\""):
        assert leaked not in text, leaked
    first, second = row["program_calls"]
    assert (first["subcalls_dispatched"], first["subcalls_answered"]) == (2, 1)  # from the subcall_inputs records
    assert (second["subcalls_dispatched"], second["subcalls_answered"]) == (7, 5)  # the call's own counts win
    assert "subcall_inputs" not in first
    plain = {"semantic": None, "semantic_kind": None, **dict.fromkeys(FE.SUBCALL_PROMPT_FLAGS)}
    assert first["subcall_checks"] == [
        {"program_name": "triage_build_log", "sub_call": 0, "oracle_kind": "build_fault_frame", "oracle_passed": True,
         "passed": None, "linked": True, "input_chars": 812, "locality": "unbounded", **plain},
        {"program_name": "triage_build_log", "sub_call": 1, "oracle_kind": "build_fault_frame", "oracle_passed": None,
         "passed": None, "linked": False, "input_chars": 812, "locality": "unbounded", **plain},
        {"program_name": "triage_build_log", "sub_call": 0, "oracle_kind": "build_fault_frame", "oracle_passed": True,
         "passed": None, "linked": True, "input_chars": 812, "locality": "unbounded", **plain},  # linked: an input digest
        {"program_name": "triage_build_log", "sub_call": 2, "oracle_kind": "triage_fault_site", "oracle_passed": None,
         "passed": None, "linked": True, "input_chars": 812, "locality": "unbounded", "semantic": True,
         "semantic_kind": "fault_site", "prompt_superset": True, "prompt_log_windowed": False,
         "prompt_sources_included": None},  # Q1's prompt flags: booleans only
    ]
    assert all(set(c) == set(FE.SUBCALL_CHECK_KEYS) for c in first["subcall_checks"])
    assert second["subcall_checks"] == [dict.fromkeys(FE.SUBCALL_CHECK_KEYS) | {"linked": False, "locality": "bounded"}]
    from core.lid_eval import subcall_correct

    assert [subcall_correct(c) for c in first["subcall_checks"]][:3] == [True, None, True]  # LID reads the reduced checks


def test_h0p_trees_programs_and_the_locality_ablation(env: Env, seed_tree: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    arms = [{"name": "h0p", "tree": "h0p", "programs": True},
            {"name": "h0p-unbounded", "tree": "h0p", "programs": True, "program_locality": "unbounded"},
            {"name": "h0p-noprog", "tree": "h0p", "strip_programs": True}]
    monkeypatch.setattr(FE, "program_locality_supported", lambda: False)
    with pytest.raises(FE.EvalSpecError, match="does not interpret program_locality"):
        _plan(env, env.spec([env.task("dev-a", "DEV")], arms))
    monkeypatch.setattr(FE, "program_locality_supported", lambda: True)
    factory = FakeFactory()
    res, plan = _evaluate(env, env.spec([env.task("dev-a", "DEV")], arms), factory)
    settings = {c["arm"]: c["settings"] for c in factory.calls}
    trees = {c["arm"]: c["tree"] for c in factory.calls}
    assert settings["h0p"]["profile"] == "stock+programs" and "program_locality" not in settings["h0p"]
    assert settings["h0p-unbounded"]["program_locality"] == "unbounded"
    assert {k: v for k, v in settings["h0p-unbounded"].items() if k != "program_locality"} == settings["h0p"]
    assert settings["h0p-noprog"]["profile"] == "stock" and not any(k.startswith("programs/") for k in trees["h0p-noprog"])
    assert all(k in trees["h0p"] for k in seed_tree) and plan.arms["h0p"].programs and not plan.arms["h0p-noprog"].programs
    assert {settings[a]["program_sub_model"] for a in settings} == {MOCK.canonical}
    with pytest.raises(FE.EvalSpecError, match="delivers no programs"):
        _plan(env, env.spec([env.task("dev-a", "DEV")], [{"name": "h0", "tree": "h0", "programs": True}]))
    import core.programs as P

    monkeypatch.delattr(P, "seed_program_tree")
    with pytest.raises(FE.EvalSpecError, match="seed_program_tree"):
        _plan(env, env.spec([env.task("dev-a", "DEV")], arms[:1]))


H0P_HOOKS = {"name": "h0p", "tree": "h0p", "programs": True, "hooks": True}
H0P_NOHOOKS = {"name": "h0p-nohooks", "tree": "h0p", "programs": True, "hooks": False}


def test_hooks_arms_resolve_like_the_stream_and_reach_the_executor(env: Env, seed_tree: dict[str, str],
                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    """Arm `hooks` (Q2a): on by default where programs run and the tree delivers the hooks policy; `hooks: false` sends
    `c11_hooks: false` (the stream's own rule with `--off c11_hooks`); rows record whether hooks ran."""
    if FE.HOOKS_POLICY_PATH not in seed_tree:
        pytest.skip("this checkout's H0p delivers no hooks policy (package Q2a)")
    arms = [H0P_HOOKS, H0P_NOHOOKS, {"name": "h0p-default", "tree": "h0p", "programs": True},
            {"name": "h0p-noprog", "tree": "h0p", "strip_programs": True}, H0]
    plan = _plan(env, env.spec([env.task("dev-a", "DEV")], arms))
    got = {n: (a.hooks, a.hooks_off) for n, a in plan.arms.items()}
    assert got == {"h0p": (True, False), "h0p-nohooks": (False, True), "h0p-default": (True, False),
                   "h0p-noprog": (False, False), "h0": (False, False)}
    assert FE.HOOKS_POLICY_PATH not in plan.arms["h0p-noprog"].tree  # stripped with the programs it names
    off = _plan(env, env.spec([env.task("dev-a", "DEV")], [{"name": "h0p-default", "tree": "h0p", "programs": True}]),
                cfg=env.cfg(mechanisms={"c11_hooks": False}))
    assert (off.arms["h0p-default"].hooks, off.arms["h0p-default"].hooks_off) == (False, True)  # as `--off c11_hooks`
    for bad in ({"name": "h0-hooks", "tree": "h0", "hooks": True}, {**H0P_HOOKS, "programs": False}):
        with pytest.raises(FE.EvalSpecError, match="hooks: true needs programs on"):
            _plan(env, env.spec([env.task("dev-a", "DEV")], [bad]))
    with pytest.raises(FE.EvalSpecError, match="a stock arm"):
        FE.parse_spec(env.spec([env.task("dev-a", "DEV")], [{**STOCK, "hooks": True}]), base_dir=env.root)
    with monkeypatch.context() as m:
        m.setattr(FE, "hooks_supported", lambda: False)
        with pytest.raises(FE.EvalSpecError, match="does not interpret c11_hooks"):
            _plan(env, env.spec([env.task("dev-a", "DEV")], [H0P_NOHOOKS]))
    factory = FakeFactory()
    _evaluate(env, env.spec([env.task("dev-a", "DEV")], [H0P_HOOKS, H0P_NOHOOKS, H0]), factory)
    settings = {c["arm"]: c["settings"] for c in factory.calls}
    assert settings["h0p-nohooks"]["c11_hooks"] is False
    assert "c11_hooks" not in settings["h0p"] and "c11_hooks" not in settings["h0"]
    assert {k: v for k, v in settings["h0p-nohooks"].items() if k != "c11_hooks"} == settings["h0p"]  # nothing else differs
    assert {r["arm"]: r["hooks"] for r in _rows(env)} == {"h0p": True, "h0p-nohooks": False, "h0": False}


def test_rows_record_who_invoked_each_program_call(env: Env, seed_tree: dict[str, str]) -> None:
    """LID coverage (descriptive): `invoked_by` per call (only `executor` or `hook:<name>`), and the counts per row. A
    call without `invoked_by` is the executor's only where no hook can run; with hooks on it is not attributed."""
    calls = [{"call": 1, "program": "triage_build_log", "program_hash": "h", "accepted": True, "invoked_by": "executor"},
             {"call": 2, "program": "triage_build_log", "program_hash": "h", "accepted": True,
              "invoked_by": "hook:triage_on_test_failure"},
             {"call": 3, "program": "locate_entry_points", "program_hash": "h", "accepted": False,
              "invoked_by": "hook:entry_points_on_finish"},
             {"call": 4, "program": "decode_diagnostic", "program_hash": "h", "accepted": True,
              "invoked_by": "hook:$(cat /held/out/Secret.java)"}]
    arms = [H0P_HOOKS, H0P_NOHOOKS] if FE.HOOKS_POLICY_PATH in seed_tree else [{"name": "h0p", "tree": "h0p", "programs": True}]
    _evaluate(env, env.spec([env.task("dev-a", "DEV")], arms), FakeFactory(lambda t, a: Behaviour(program_calls=calls)))
    for r in _rows(env):
        assert [c["invoked_by"] for c in r["program_calls"]] == ["executor", "hook:triage_on_test_failure",
                                                                 "hook:entry_points_on_finish", None]
        assert "Secret" not in json.dumps(r)
        if r["hooks"]:  # the unattributable fourth call makes the counts unknown, never a guess
            assert (r["program_calls_executor"], r["program_calls_hook"]) == (None, None)
        else:
            assert (r["program_calls_executor"], r["program_calls_hook"]) == (2, 2)
    assert FE.program_call_coverage(calls[:3], hooks=True) == (1, 2)
    legacy = [{k: v for k, v in c.items() if k != "invoked_by"} for c in calls[:2]]
    assert FE.program_call_coverage(legacy, hooks=False) == (2, 0)
    assert FE.program_call_coverage(legacy, hooks=True) == (None, None)
    assert FE.program_call_coverage([], hooks=True) == (0, 0)


def test_per_arm_replicates_and_the_stage_a_prime_presets() -> None:
    """A'3 runs `h0p` twice and the other arms once (`dev-reference-v2`): replicate block r holds the arms with at least
    r replicates; with uniform replicates the schedule is the unchanged design."""
    tasks, arms = ["t1", "t2", "t3"], ["a", "b", "c"]
    plain = FE.build_schedule(tasks, arms, 2, seed=5)
    assert FE.build_schedule(tasks, arms, 2, seed=5, arm_replicates={"a": 2, "b": 2}) == plain
    mixed = FE.build_schedule(tasks, arms, 1, seed=5, arm_replicates={"a": 2})
    assert sorted(u.key for u in mixed) == sorted([FE.unit_key(t, a, 1) for t in tasks for a in arms]
                                                  + [FE.unit_key(t, "a", 2) for t in tasks])
    assert all(u.arm == "a" for u in mixed if u.replicate == 2)
    assert mixed == FE.build_schedule(list(reversed(tasks)), arms, 1, seed=5, arm_replicates={"a": 2})
    preset = {a["name"]: a for a in FE.load_arms("dev-reference-v2")}
    assert {n: (a.get("hooks"), a.get("replicates")) for n, a in preset.items()} == {
        "h0p": (True, 2), "h0p-nohooks": (False, 1), "h0": (None, 1)}
    assert FE.load_arms("h0p")[0]["hooks"] is True and FE.load_arms("h0p-nohooks")[0]["hooks"] is False
    assert FE.load_arms("h0p-unbounded")[0]["hooks"] is True
    with pytest.raises(FE.EvalSpecError, match="replicates must be an integer"):
        FE.parse_spec({"schema": FE.SPEC_SCHEMA, "purpose": "pilot", "tasks": [{"task_id": "t", "bundle": "b", "split": "DEV"}],
                       "arms": [{**H0, "replicates": 0}]}, base_dir=Path("/"))


def test_disk_preflight_stops_the_evaluation_cleanly(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    """Below `[runtime] min_free_disk_gb` (the streams' key and check, `block_stream.disk_check`) no unit starts:
    status `disk_low`, the streams' exit code 5 (the supervisor stops, no restart), every unit pending (no 0, no missing
    label); with space again the same command resumes."""
    from core.runs import EXIT_DISK_LOW

    assert FE.configured_min_free_disk_gb(env.cfg()) == FE.DEFAULT_MIN_FREE_DISK_GB == 4.0
    assert FE.configured_min_free_disk_gb(resolve_config(protocol_override={"runtime": {"min_free_disk_gb": 9}})) == 9.0
    spec = env.spec([env.task("dev-a", "DEV"), env.task("dev-b", "DEV")], [H0])
    real = shutil.disk_usage
    with monkeypatch.context() as m:
        m.setattr(shutil, "disk_usage", lambda p: real(p)._replace(free=3 << 30))
        factory = FakeFactory()
        res, _ = _evaluate(env, spec, factory, disk_gb=4.0)
        assert (res.status, res.exit_code, res.totals["pending"]) == ("disk_low", EXIT_DISK_LOW, 2) and not factory.calls
        assert _rows(env) == [] and "below the 4 GiB floor" in res.record["invocations"][-1]["fatal"]
        res, _ = _evaluate(env, spec, FakeFactory(), disk_gb=0.0)  # 0 turns the preflight off
        assert res.status == "complete"
    shutil.rmtree(env.root / "eval")
    res, _ = _evaluate(env, spec, FakeFactory(), disk_gb=0.001)  # the real free-space reading, a floor any host clears
    assert res.status == "complete" and res.totals["completed"] == 2


def test_composite_constituent_outcomes_from_p2_or_null(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    import core.compositional_tasks as CT

    task = env.task("dev-ab", "DEV", kind="composite2", constituents=["dev-a", "dev-b"])
    behave = Behaviour(hidden="failed", f2p=(1, 2), per_test={"T#a": "passed", "T#b": "failed"})
    if hasattr(CT, "constituent_outcomes"):  # P2's scorer: counts and a full-repair flag per constituent
        _evaluate(env, env.conf([task, env.task("dev-a", "DEV")], [H0]), FakeFactory(lambda t, a: behave))
        rows = {r["task_id"]: r for r in _rows(env)}
        assert rows["dev-ab"]["constituent_outcomes"] == {"dev-a": {"f2p_passed": 1, "f2p_total": 1, "full": True},
                                                          "dev-b": {"f2p_passed": 0, "f2p_total": 1, "full": False}}
        assert rows["dev-a"]["constituent_outcomes"] is None and rows["dev-a"]["constituent_outcomes_note"] is None
        assert "T#" not in json.dumps(rows["dev-ab"])  # hidden test ids never reach a row
        shutil.rmtree(env.root / "eval")
    got: list[Mapping[str, Any]] = []

    def stand_in(composition: Mapping[str, Any], finding: Mapping[str, Any]) -> dict[str, Any]:
        got.append(dict(finding))
        return {c: {"full": True} for c in composition["constituents"]}

    monkeypatch.setattr(CT, "constituent_outcomes", stand_in, raising=False)
    _evaluate(env, env.conf([task], [H0]), FakeFactory(lambda t, a: behave))
    assert _rows(env)[0]["constituent_outcomes"] == {"dev-a": {"full": True}, "dev-b": {"full": True}}
    assert got and "per_test" in got[0] and isinstance(got[0]["p2p_regressions"], list)  # the raw finding
    shutil.rmtree(env.root / "eval")
    monkeypatch.delattr(CT, "constituent_outcomes")  # P2's scorer absent
    _evaluate(env, env.conf([task], [H0]), FakeFactory(lambda t, a: behave))
    (row,) = _rows(env)
    assert row["constituent_outcomes"] is None and "unavailable" in row["constituent_outcomes_note"]


def test_pool_tasks_must_be_the_sealed_bundles(env: Env) -> None:
    from core.block_stream import task_content_digest

    sealed = task_content_digest(env.bundles["pr-a"])
    for digest, status in ((sealed, "completed"), ("sha256:" + "0" * 64, "refused")):
        shutil.rmtree(env.root / "eval", ignore_errors=True)
        env.log.unlink(missing_ok=True)
        _pool(env.pool, [{"task_id": "pr-a", "group_id": "g-pr-a", "panel": "pilot", "kind": "single", "content_digest": digest,
                          "bundle_relpath": "singles/pr-a"}])
        factory = FakeFactory()
        _evaluate(env, env.spec([env.task("pr-a", "PROSPECTIVE")], [H0, STOCK]), factory)
        assert {r["status"] for r in _rows(env)} == {status}
        if status == "refused":
            assert "not the sealed one" in _rows(env)[0]["status_detail"] and not factory.calls and not env.log.exists()


def test_confirmatory_outcomes_are_blinded_outside_runs_jsonl(env: Env) -> None:
    res, _ = _evaluate(env, env.conf([env.task("pr-c", "PROSPECTIVE")], [H0, STOCK]), FakeFactory())
    out = env.root / "eval"
    summary = (out / "summary.md").read_text()
    assert "mean graded" not in summary and "blinded" in summary
    rec = (out / "eval.json").read_text()
    assert "graded" not in rec and "full_pass" not in rec
    assert all(r["graded_outcome"] == 1.0 for r in _rows(env))
    shutil.rmtree(out)
    _evaluate(env, env.spec([env.task("dev-a", "DEV")], [H0, STOCK]), FakeFactory())
    assert "mean graded" in (out / "summary.md").read_text()


# ── stream equivalence (differential against evo_runner) ─────────────────────────────────────


FULL_ROLES = {r: ModelRef("github-copilot", "gpt-6-luna", "medium") for r in ("executor", "program_sub", "rlm_root", "rlm_sub")}
FULL_ROLES["reflector"] = ModelRef("github-copilot", "gpt-6.1-sol", "high")


def _stream_settings_fn(tmp_path: Path, bundle: Path, *, vis: str, seed_programs: bool, mechanisms: Mapping[str, bool],
                        bank_root: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Callable[[Path, Install], Mapping[str, Any]], Path]:
    """The stream main arm's `settings_fn` (captured at its launcher), with the run-start visibility arm forced to `vis`."""
    from core.archive import HarnessArchive
    from core.block_stream import BlockSnapshot, BlockTaskInput, load_initial_fitness_version
    from core.evo_runner import EvoRunnerConfig, EvoRunnerDeps, EvoTaskRunner

    class Captured(Exception):
        pass

    got: dict[str, Any] = {}

    def factory(**kw: Any) -> Any:
        got.update(kw)
        raise Captured

    class Policy:
        def with_c9(self, _c9: Any) -> "Policy":
            return self

        def decide(self, _ctx: Any, *, seed: int, allowed_arms: Any = None) -> Any:
            return types.SimpleNamespace(action=vis, propensity=1.0, to_dict=lambda: {"action": vis, "propensity": 1.0})

    monkeypatch.setattr(BlockSnapshot, "visibility_policy", lambda self: Policy())
    snap = BlockSnapshot(block_index=0, block_id="block-000", as_of_time=1.0, archive_active_ids=(), archive_trees={},
                         research_champion_id=None, bank_snapshot_id="snap-x", fitness_version=load_initial_fitness_version(None),
                         visibility_policy_state={}, b3_policy_state={}, bank_root=str(bank_root), bank_scope="evoh/exec/java")
    stage = tmp_path / f"stage-{len(list(tmp_path.glob('stage-*')))}"
    runner = EvoTaskRunner(EvoRunnerConfig(arm="main", roles=FULL_ROLES, mechanisms=dict(mechanisms), seed_programs=seed_programs),
                           EvoRunnerDeps(ledger=BudgetLedger(UNITS), workspace_root=tmp_path / "ws",
                                         archive=HarnessArchive(tmp_path / "arch"), launcher_factory=factory))
    t = BlockTaskInput("dev-a", "g-dev-a", 1.0, SplitKind.DEV, payload={"bundle": str(bundle)}, task_type="maven")
    with pytest.raises(Captured):
        runner(t, snap, stage)
    return got["settings_fn"], stage / "dev-a" / "attempt-1" / "state_view" / bank_root.name


@pytest.mark.parametrize("vis", ["none", "view", "lessons", "view+lessons"])
@pytest.mark.parametrize("seed_programs", [False, True])
@pytest.mark.parametrize("mech", [{}, {"c11_programs": False}, {"c12_call_budget": False}, {"experience_bank": False},
                                  {"lesson_randomization": True}, {"c11_hooks": False}])
def test_executor_settings_equal_the_stream_main_arm(env: Env, frozen_state: Path, seed_tree: dict[str, str], vis: str,
                                                     seed_programs: bool, mech: dict[str, bool],
                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    """Differential: `executor_forced_settings` produces the stream main arm's forced settings for the same inputs.

    The one intended difference: a stream with randomized lesson inclusion (P5) adds its per-task inclusion setting
    where it passes the bank; a frozen evaluation shows every retrieved lesson."""
    from core.config import DEFAULT_MECHANISMS

    on = {**DEFAULT_MECHANISMS, **mech}
    if on.get("lesson_randomization"):
        lr = pytest.importorskip("core.lesson_randomization")
    fn, bank_view = _stream_settings_fn(env.root, env.bundles["dev-a"], vis=vis, seed_programs=seed_programs, mechanisms=on,
                                        bank_root=frozen_state / "experience_bank", monkeypatch=monkeypatch)
    for tree in ({}, dict(seed_tree), {"guardrails.md": "- rule\n"}):
        delivered = any(k.startswith("programs/") for k in tree)
        stream = dict(fn(env.root / "run", Install(staging_dir=env.root, fingerprint="f", tree=tree)))
        programs = on["c11_programs"] and (delivered or seed_programs)
        ours = FE.executor_forced_settings(
            visibility_arm=vis, programs=programs, c12=on["c12_call_budget"],
            roles=FULL_ROLES, seed_programs=seed_programs,
            bank=FE.BankView(bank_view, "evoh/exec/java", "snap-x") if on["experience_bank"] else None,
            hooks_off=programs and not on.get("c11_hooks", True))
        if on.get("lesson_randomization") and vis in ("lessons", "view+lessons"):
            assert set(stream) - set(ours) == {lr.SETTING_KEY}
            stream.pop(lr.SETTING_KEY)
        assert ours == stream


def _capture_launcher(monkeypatch: pytest.MonkeyPatch, module: Any) -> list[dict[str, Any]]:
    got: list[dict[str, Any]] = []

    class Capture:
        def __init__(self, **kw: Any) -> None:
            got.append(kw)

        def ensure_baseline(self) -> None:
            return None

    monkeypatch.setattr(module, "JavaOpencodeLauncher", Capture)
    return got


@pytest.mark.parametrize("arm_spec, features", [(H0, True), (STOCK, False)])
def test_launcher_configuration_equals_the_stream_main_arm(env: Env, monkeypatch: pytest.MonkeyPatch,
                                                           arm_spec: dict[str, Any], features: bool) -> None:
    """Differential: the eval's launcher is built as `EvoTaskRunner._launcher` builds the stream's (live config:
    `[stream]` variant, step cap, timeout, plugin mode, C10, features), except the task's own split and the paths."""
    import core.evo_runner as ER
    import core.launcher as LA
    from core.block_stream import BlockTaskInput

    cfg = _cfg()
    st = cfg.section("stream")
    toolchain = object()
    stream_cfg = ER.EvoRunnerConfig(arm="main", roles=cfg.roles, executor_variant=st["executor_variant"] or None,
                                    step_cap=st["step_cap"], rollout_timeout_s=st["rollout_timeout_s"], plugin_mode="record",
                                    seed_copilot=True, custom_providers=None, mechanisms=cfg.mechanisms)
    runner = ER.EvoTaskRunner(stream_cfg, ER.EvoRunnerDeps(ledger=BudgetLedger(UNITS), workspace_root=env.root / "sws",
                                                           toolchain=toolchain))
    plan = _plan(env, env.conf([env.task("ho-a", "HOLDOUT")], [arm_spec]))
    ev = FE.FrozenEvaluation(plan, FE.EvalDeps(ledger=runner.deps.ledger, guard=lambda k, l: None, toolchain=toolchain))
    ev.plan.executor = FE.stream_executor_config(cfg)
    task = plan.tasks["ho-a"]
    adapter = ev._adapter(task)
    t = BlockTaskInput("ho-a", "g-ho-a", 1.0, SplitKind.DEV, payload={"bundle": str(task.bundle)}, task_type="maven")
    ctx = ER._TaskCtx(t=t, snap=None, task=adapter.task, work=env.root, started=0.0, seed=0, adapter=adapter)  # type: ignore[arg-type]

    stream_got = _capture_launcher(monkeypatch, ER)
    runner._launcher(ctx, settings_fn=(lambda r, i: {}) if features else None, c10=features, features=features)
    eval_got = _capture_launcher(monkeypatch, LA)
    ev.build_launcher(task=task, adapter=adapter, arm=plan.arms[arm_spec["name"]], bank=None, unit_ws=env.root / "uws")
    (s,), (e,) = stream_got, eval_got
    assert set(s) == set(e)
    for key in ("task", "task_brief", "model", "ledger", "toolchain", "plugin_mode", "seed_copilot", "custom_providers",
                "evaluate_hidden", "step_cap", "wall_timeout_s", "c10_enabled", "task_kind", "thinking", "replayed",
                "allow_subagents", "adapter"):
        assert s[key] == e[key], key
    assert s["model"].variant == st["executor_variant"] == "medium" and s["step_cap"] == 128 and s["wall_timeout_s"] == 1500
    assert s["split"] == SplitKind.DEV and e["split"] == SplitKind.HOLDOUT and e["evaluate_hidden"] is True
    so, eo = s["plugin_options_extra"](env.root / "run"), e["plugin_options_extra"](env.root / "run")
    assert set(so) == set(eo) and {k: v for k, v in so.items() if k != "secretPath"} == {k: v for k, v in eo.items() if k != "secretPath"}
    assert (s["executor_settings_fn"] is None) == (e["executor_settings_fn"] is None) == (not features)


def test_stream_executor_config_maps_mock_and_variants() -> None:
    cfg = _cfg()
    live = FE.stream_executor_config(cfg)
    assert live.model.variant == "medium" and live.seed_copilot and live.step_cap == 128 and live.rollout_timeout_s == 1500
    assert FE.stream_executor_config(cfg, overrides={"variant": ""}).model == cfg.roles["executor"]
    mock = FE.stream_executor_config(cfg, mock=True, overrides={"step_cap": 16, "rollout_timeout_s": 600})
    assert mock.model == MOCK and not mock.seed_copilot and {r.provider_id for r in mock.roles.values()} == {"evoh-mock"}
    assert (mock.step_cap, mock.rollout_timeout_s) == (16, 600)


# ── spec builder and CLI ─────────────────────────────────────────────────────────────────────


def test_build_spec_from_pool_and_manifests(env: Env) -> None:
    spec, report = FE.build_spec(task_ids=None, source="pool", manifests=[], pool_manifests=[env.pool],
                                 task_roots=[env.root / "tasks"], arms=FE.load_arms("lid-pilot"), purpose="pilot",
                                 replicates=3, seed=5, panels=["pilot"])
    assert [t["task_id"] for t in spec["tasks"]] == ["pr-a", "pr-x", "pr-y"] and report["by_kind"] == {"single": 1, "composite2": 2}
    assert [a["name"] for a in spec["arms"]] == ["stock", "h0", "h0p", "h0p-unbounded"]
    FE.parse_spec({**spec, "exposure_log": str(env.log)}, base_dir=env.root)
    spec, report = FE.build_spec(task_ids=None, source="manifests", manifests=[env.manifest], pool_manifests=[],
                                 task_roots=[env.root / "tasks"], arms=FE.load_arms("h0"), purpose="reference",
                                 replicates=1, seed=0, splits=["DEV", "HOLDOUT"])
    rows = {t["task_id"]: t for t in spec["tasks"]}
    assert set(rows) == {"dev-a", "dev-b", "dev-ab", "ho-a", "ho-b"} and "vault-a" in report["skipped"]
    assert rows["dev-ab"]["kind"] == "composite2" and rows["dev-ab"]["constituents"] == ["dev-a", "dev-b"]
    # P2's sealed rows locate bundles by `bundle_relpath` in the extracted archive.
    nested = _bundle(env.root / "pool-root" / "singles", "pr-z")
    pool2 = _pool(env.root / "pool2.json", [{"task_id": "pr-z", "group_id": "g-pr-z", "panel": "pilot", "kind": "single",
                                             "bundle_relpath": "singles/pr-z"}])
    spec, report = FE.build_spec(task_ids=None, source="pool", manifests=[], pool_manifests=[pool2],
                                 task_roots=[env.root / "pool-root"], arms=FE.load_arms("stock"), purpose="screening",
                                 replicates=2, seed=0)
    assert [t["bundle"] for t in spec["tasks"]] == [str(nested.resolve())] and not report["skipped"]


def _cli(argv: list[str]) -> int:
    from core.eval_cli import main

    return main(argv)


def test_cli_spec_dry_run_and_refusals(env: Env, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(FE, "DEFAULT_FREEZE_PATH", env.freeze)  # the analysis freeze, as `evoh lid-eval freeze` writes it
    spec_path = env.root / "built.json"
    base = ["eval", "spec", "--out", str(spec_path), "--arms", "screening", "--from", "tasks", "--task", "dev-a",
            "--task", "ho-a", "--manifest", str(env.manifest), "--task-root", str(env.root / "tasks"), "--replicates", "2"]
    assert _cli([*base, "--purpose", "screening", "--exposure-log", str(env.log)]) == 2  # only the configured log
    assert "not the configured exposure log" in json.loads(capsys.readouterr().out)["error"]
    rc = _cli([*base, "--purpose", "confirmatory", "--confirmatory", "--analysis-code-sha256", FROZEN,
               "--exposure-log", str(FE.DEFAULT_EXPOSURE_LOG)])
    report = json.loads(capsys.readouterr().out)
    assert rc == 0 and report["tasks"] == 2 and report["arms"] == ["stock"]
    doc = json.loads(spec_path.read_text())
    doc["manifests"], doc["pool_manifests"] = [str(env.manifest)], []
    spec_path.write_text(json.dumps(doc))
    out = env.root / "eval"
    assert _cli(["eval", "run", "--spec", str(spec_path), "--out", str(out), "--dry-run", "--cap-usd", "1"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["status"] == "planned" and plan["units"] == 4 and plan["tasks"]["by_split"] == {"DEV": 1, "HOLDOUT": 1}
    assert plan["analysis_code_check"]["status"] == "verified" and plan["exposure_log"] == str(FE.DEFAULT_EXPOSURE_LOG)
    assert not out.exists() and not env.log.exists()  # a dry run writes nothing
    assert _cli(["eval", "run", "--spec", str(spec_path), "--out", str(out), "--dry-run"]) == 2  # live without a cap
    assert "spend cap" in json.loads(capsys.readouterr().out)["error"]
    assert _cli(["eval", "run", "--spec", str(spec_path), "--out", str(out), "--mock", "--dry-run"]) == 2  # mock: DEV only
    assert "DEV tasks only" in json.loads(capsys.readouterr().out)["error"]
    # A refused plan writes nothing, with or without --dry-run (the plan runs before the directory is made).
    screening = {k: v for k, v in doc.items() if k not in ("confirmatory", "analysis_code_sha256")} | {"purpose": "screening"}
    spec_path.write_text(json.dumps(screening))
    assert _cli(["eval", "run", "--spec", str(spec_path), "--out", str(out), "--cap-usd", "1"]) == 2
    assert "open only for a confirmatory evaluation" in json.loads(capsys.readouterr().out)["error"]
    assert not out.exists()


def test_cli_detach_starts_nothing_when_the_foreground_plan_fails(env: Env, capsys: pytest.CaptureFixture[str],
                                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    """`--detach` first runs `python -m core.eval_cli eval run ... --dry-run` (the supervisor's own command)."""
    monkeypatch.setenv("EVOH_ALLOW_RAM_RUNS", "1")
    spec_path = env.root / "spec.json"
    spec_path.write_text(json.dumps(env.spec([env.task("dev-a", "DEV")], [H0])))
    out = env.root / "detached"
    assert _cli(["eval", "run", "--spec", str(spec_path), "--out", str(out), "--detach"]) == 2  # no cap: the plan refuses
    res = json.loads(capsys.readouterr().out)
    assert res["status"] == "refused" and "spend cap" in res["detail"]
    assert not (out / "run.pid").exists() and not (out / "runs.jsonl").exists()


def test_cli_detach_supervises_with_the_evaluation_progress_measure(env: Env, capsys: pytest.CaptureFixture[str],
                                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    import core.runs as RUNS

    monkeypatch.setenv("EVOH_ALLOW_RAM_RUNS", "1")
    got: dict[str, Any] = {}

    def fake_start(out: Path, cmd: Any, **kw: Any) -> dict[str, Any]:
        got.update(cmd=list(cmd), **kw)
        return {"status": "detached", "out_dir": str(out)}

    monkeypatch.setattr(RUNS, "start_supervisor", fake_start)
    spec_path = env.root / "spec.json"
    spec_path.write_text(json.dumps(env.spec([env.task("dev-a", "DEV")], [H0])))
    assert _cli(["eval", "run", "--spec", str(spec_path), "--out", str(env.root / "detached"), "--cap-usd", "1", "--detach"]) == 0
    capsys.readouterr()
    i = got["cmd"].index("core.eval_cli")
    assert got["progress"] == "eval_units" and got["cmd"][i + 1:i + 3] == ["eval", "run"]
    assert "--detach" not in got["cmd"] and "--cap-usd" in got["cmd"]


# ── slow: `evoh eval run --mock` end to end ──────────────────────────────────────────────────

GSON_TASKS = FE.REPO_ROOT / "work" / "evoh-a-pilot" / "tasks"
E2E_TASKS = ("gson-e83ef91dc7", "gson-56283e3343")


@pytest.mark.skipif(os.environ.get("EVOH_SKIP_SLOW") == "1", reason="real OpenCode + Maven (EVOH_SKIP_SLOW=1)")
@pytest.mark.skipif(not all((GSON_TASKS / t).is_dir() for t in E2E_TASKS), reason="recorded Gson DEV bundles missing")
@pytest.mark.skipif(shutil.which("bwrap") is None, reason="bubblewrap missing")
def test_slow_eval_run_mock_on_dev_gson_tasks(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from core.gateway import DEFAULT_OPENCODE_BIN

    if not DEFAULT_OPENCODE_BIN.is_file():
        pytest.skip("opencode v2.4.4 binary missing")
    tasks = tmp_path / "tasks"
    for t in E2E_TASKS:  # copies: nothing may be written into a recorded bundle
        shutil.copytree(GSON_TASKS / t, tasks / t, ignore=shutil.ignore_patterns("hidden_eval_logs", "t0_baseline", "target"))
    spec = {"schema": FE.SPEC_SCHEMA, "eval_id": "mock-rehearsal", "purpose": "reference", "seed": 3, "replicates": 1,
            "pool_manifests": [], "executor": {"step_cap": 16, "rollout_timeout_s": 600},
            "tasks": [{"task_id": t, "bundle": str(tasks / t), "split": "DEV", "purpose": "rehearsal"} for t in E2E_TASKS],
            "arms": [{"name": "stock", "tree": "h0", "stock": True}, {"name": "h0-view", "tree": "h0", "visibility_arm": "view"}]}
    spec_path = tmp_path / "spec.json"
    spec_path.write_text(json.dumps(spec))
    out = tmp_path / "eval"
    rc = _cli(["eval", "run", "--spec", str(spec_path), "--out", str(out), "--mock", "--parallel", "2"])
    summary = json.loads(capsys.readouterr().out)
    rows = FE.read_jsonl(out / "runs.jsonl")
    assert rc == 0 and summary["status"] == "complete", (summary, [(r["unit_key"], r["status"], r["status_detail"]) for r in rows])
    assert len(rows) == 4 and {r["status"] for r in rows} == {"completed"}
    for r in rows:
        assert set(r) == set(FE.RUN_ROW_FIELDS) and r["split"] == "DEV" and r["hidden_evidence_class"] == "D"
        assert r["label_settled"] and r["graded_outcome"] is not None and Path(r["trajectory_path"]).is_file()
        assert r["cost_usd"] in (0.0, None) and r["steps"] is not None
    by_arm = {r["arm"]: r for r in rows}
    assert by_arm["stock"]["executor_settings"] == {} and by_arm["h0-view"]["executor_settings"]["profile"] == "evoh-views"
    assert by_arm["h0-view"]["executor_settings"]["program_sub_model"] == "evoh-mock/mock-model"
    rec = json.loads((out / "eval.json").read_text())
    assert rec["mode"] == "mock" and rec["status"] == "complete" and rec["infra_epoch"].startswith("epoch:")
    assert {r["unit_key"] for r in FE.read_jsonl(out / "schedule.jsonl")} == {r["unit_key"] for r in rows}
    assert not FE.DEFAULT_EXPOSURE_LOG.exists()  # ordinary DEV runs are not exposures (the configured log is untouched)
    assert not any((tasks / t / "hidden_eval_logs").exists() or (tasks / t / "t0_baseline").exists() for t in E2E_TASKS)
    assert _cli(["eval", "run", "--spec", str(spec_path), "--out", str(out), "--mock"]) == 0  # a resume runs nothing
    capsys.readouterr()
    assert len(FE.read_jsonl(out / "runs.jsonl")) == 4

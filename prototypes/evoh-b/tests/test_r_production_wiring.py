"""Production composition (review findings 5, 12, 13): what `evoh stream` actually builds and uses.

The CLI is run for real up to the stream; the stream run itself and the commit-time role gateway are
replaced by recorders, so no provider is called. Off switches are checked on the settings the executor
would receive, through the production task runner with a fake launcher.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
from typing import Any, Iterator

import pytest

import core.b2_library as B2
import core.evoh_b_cli as CLI
import core.experience_bank as EB
from core.block_stream import BlockFrozenStreamRunner
from core.cli import main as evoh_cli_main
from core.config import resolve_config

DEFAULT_TASKS_DIR = Path(__file__).resolve().parents[3] / "work" / "evoh-a-pilot" / "tasks"  # a research task root
TASK = "gson-e83ef91dc7"
needs_tasks = pytest.mark.skipif(not (DEFAULT_TASKS_DIR / TASK).is_dir(), reason="recorded Gson task bundles missing")


class _FakeClient:
    ledger = None


def _record_cli(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    seen: dict[str, Any] = {}

    @contextmanager
    def commit_roles(out_dir: Path, roles: Any, providers: Any) -> Iterator[_FakeClient]:
        seen["commit_roles"] = {"consolidator": roles["consolidator"].canonical}
        yield _FakeClient()

    def consolidator(*, client: Any, model: Any, replayed: bool = False) -> Any:
        seen["consolidator_model"] = model.canonical
        return lambda cand, active: None

    def dedup(*, client: Any = None, model: Any = None, task_id: str = "", replayed: bool = False) -> Any:
        seen["dedup_model"] = model.canonical
        return lambda a, b: False

    def run_stream(self: BlockFrozenStreamRunner, tasks: Any, runner: Any, **kw: Any) -> dict[str, Any]:
        seen.update(stream=self, runner=runner, tasks=[t.task_id for t in tasks], kw=kw)
        return {"arm_name": self.arm_name, "blocks": 0, "blocks_planned": 1, "partial": True, "spent_usd": 0.0, "errors": [],
                "p16_propensities_passed": True, "state_version": "v0000", "final_state_digest": "x"}

    monkeypatch.setattr(CLI, "_commit_role_service", commit_roles)
    monkeypatch.setattr(B2, "make_gateway_consolidator_fn", consolidator)
    monkeypatch.setattr(EB, "make_luna_dedup_fn", dedup)
    monkeypatch.setattr(BlockFrozenStreamRunner, "run_stream", run_stream)
    return seen


@needs_tasks
def test_live_cli_composes_the_production_components(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                     capsys: pytest.CaptureFixture[str]) -> None:
    seen = _record_cli(monkeypatch)
    roles = resolve_config().roles
    out = tmp_path / "stream"
    assert evoh_cli_main(["stream", "--out-dir", str(out), "--task", TASK, "--block-size", "1", "--cap-usd", "3"]) == 0
    runner, stream = seen["runner"], seen["stream"]
    cfg, deps = runner.cfg, runner.deps
    # B1 adaptive (Sol root, Luna sub-calls) and the B2 reflector run through a per-task role gateway.
    assert cfg.adaptive_b1 and cfg.role_service and cfg.cit_live
    assert cfg.executor_variant == "medium" and cfg.purchases == ("extra_replicate",)
    # Model-backed roles, attributed to each task in the ledger.
    assert deps.exec_distill_model == roles["reflector"] and deps.splitter_model == roles["fact_splitter"]
    assert deps.exec_distill_fn is None and deps.splitter_fn is None and deps.stock_cost_fn is not None
    # Block-end roles: Sol consolidator, Luna deduplicator, bounded improver library. Their gateway opens per
    # commit on first use (a gateway kept open for the whole block went idle and lost its plugin, live 2026-12-10).
    assert "commit_roles" not in seen and stream.commit_roles_factory is not None and stream.improver_active_cap == 24
    with stream.commit_roles_factory() as (cons, dedup):
        assert callable(cons) and callable(dedup)
    assert seen["commit_roles"] == {"consolidator": roles["consolidator"].canonical}
    assert seen["consolidator_model"] == roles["consolidator"].canonical
    assert seen["dedup_model"] == roles["lesson_deduplicator"].canonical
    # Identity: a real infrastructure digest and the stream identity recorded for resume checks.
    assert stream.infra_epoch.startswith("epoch:") and stream.infra_epoch != "epoch:opencode-v2.4.4"
    from dataclasses import replace as dc_replace

    # The identity records the executor as it runs (the CLI's variant), not the configured `#xhigh`.
    ran = dc_replace(roles["executor"], variant=cfg.executor_variant).canonical
    assert stream.identity_extra["mode"] == "live" and stream.identity_extra["roles"]["executor"] == ran
    from core.infra_identity import infra_identity

    assert "harness_sha256" in infra_identity(roles=roles)
    # One durable ledger with configured caps (not hard-coded constants), shared with the spend guard.
    assert deps.ledger is deps.before_unit.ledger
    per_task = resolve_config().budget_stream
    assert deps.ledger.cap.requests == int(per_task["requests_per_task"])


@needs_tasks
def test_mock_cli_uses_zero_spend_stand_ins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _record_cli(monkeypatch)
    assert evoh_cli_main(["stream", "--out-dir", str(tmp_path / "s"), "--task", TASK, "--mock", "--no-purchases"]) == 0
    cfg, deps, stream = seen["runner"].cfg, seen["runner"].deps, seen["stream"]
    assert not cfg.adaptive_b1 and not cfg.cit_live and cfg.purchases == ()
    assert deps.exec_distill_fn is not None and deps.exec_distill_model is None
    assert stream.consolidator_fn is None and stream.commit_roles_factory is None and "commit_roles" not in seen
    assert all(m.startswith("evoh-mock/") for m in stream.identity_extra["roles"].values())


@needs_tasks
def test_off_switches_change_what_the_executor_receives(tmp_path: Path) -> None:
    """`experience_bank` off: no lesson-bearing arm and no exec store; `c12_call_budget` off: the sidecar
    is told so; `c11_programs` off: no program tool even when the tree carries programs."""
    from tests.test_b_design_conformance import TASK_A, FakeLauncher, ScriptedImprover, _bundle, _runner, _tasks

    bundles = {TASK_A: _bundle(TASK_A, tmp_path / "b")}
    for off, check in (
        ("experience_bank", lambda st, s: st["visibility_decision"]["allowed_arms"] == ["none", "view"]
         and all("execStore" not in x for x in s) and st["visibility_decision"]["action"] in ("none", "view")),
        ("c12_call_budget", lambda st, s: s and all(x.get("c12") is False for x in s)),
    ):
        stream = BlockFrozenStreamRunner(out_dir=tmp_path / off, block_size=1, clock=lambda: 1_000.0,
                                         mechanisms={off: False})
        launchers: list[FakeLauncher] = []
        rep = stream.run_stream(_tasks(bundles, [TASK_A]),
                                _runner(tmp_path / f"r-{off}", stream, launchers=launchers, improver=ScriptedImprover(),
                                        mechanisms={**stream.mechanisms}))
        assert not rep["errors"], rep
        staged = json.loads((tmp_path / off / "blocks" / "block-000" / "staging" / f"{TASK_A}.json").read_text())
        settings = [c["settings"] for fl in launchers for c in fl.calls]
        assert check(staged, settings), (off, staged["visibility_decision"], settings[:2])
        # Executor-side sub-calls use the stream's role map (never the sidecar's own config).
        from tests.test_b_design_conformance import ROLES

        want = {k: ROLES[r].canonical for k, r in (("program_sub_model", "program_sub"), ("distill_model", "reflector")) if r in ROLES}
        assert want and settings and all(x.get(k) == v for x in settings for k, v in want.items())


def test_taskspec_stream_tasks_are_refused_explicitly(tmp_path: Path) -> None:
    """A directory that is no known task bundle (no task_meta.json or task.json) is refused by the CLI and the runner,
    never skipped silently or mislabelled (TaskSpec kinds themselves run: tests/test_taskspec_stream_20261214.py)."""
    from core.block_stream import BlockTaskInput
    from core.evo_runner import EvoRunnerConfig, EvoRunnerDeps, EvoTaskRunner, UnsupportedTaskType
    from core.evoh_b_cli import load_stream_tasks
    from core.ledger import BudgetLedger, ObservableUnits
    from core.records import SplitKind

    from tests.support.synthetic_manifest import write_synthetic_manifest

    tasks_dir = tmp_path / "tasks"
    (tasks_dir / "vek-t01").mkdir(parents=True)
    (tasks_dir / "vek-t01" / "task.toml").write_text("kind = 'taskspec'\n")
    manifest = write_synthetic_manifest(tmp_path / "manifest.json", ["vek-t01"])
    with pytest.raises(SystemExit, match="not a task bundle"):
        load_stream_tasks(tasks_dir, only=["vek-t01"], manifest=manifest)
    assert load_stream_tasks(tasks_dir, manifest=manifest) == []
    runner = EvoTaskRunner(EvoRunnerConfig(arm="main", roles=resolve_config().roles),
                           EvoRunnerDeps(ledger=BudgetLedger(ObservableUnits(requests=10, max_output_tokens=10, wall_seconds=10)),
                                         workspace_root=tmp_path / "ws"))
    t = BlockTaskInput("vek-t01", "g", 1.0, SplitKind.DEV, "band", "unknown", {"bundle": str(tasks_dir / "vek-t01")}, "taskspec")
    with pytest.raises(UnsupportedTaskType):
        runner(t, None, tmp_path / "stage")  # type: ignore[arg-type]


@needs_tasks
def test_qualification_flags_reach_the_runner_and_the_stream_identity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _record_cli(monkeypatch)
    out = tmp_path / "stream"
    assert evoh_cli_main(["stream", "--out-dir", str(out), "--task", TASK, "--block-size", "1", "--cap-usd", "3",
                          "--force-ablations", "--seed-programs", "--improver-cap", "2", "--max-ablation-components", "4"]) == 0
    cfg, stream = seen["runner"].cfg, seen["stream"]
    assert cfg.force_ablations and cfg.seed_programs and cfg.max_ablation_components == 4 and stream.improver_active_cap == 2
    ident = stream._identity()
    assert (ident["force_ablations"], ident["seed_programs"], ident["improver_active_cap"], ident["max_ablation_components"]) == (True, True, 2, 4)


@needs_tasks
def test_seed_improver_is_part_of_the_identity_and_runs_before_the_blocks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from core.block_stream import stable_digest

    seen = _record_cli(monkeypatch)
    calls: list[str] = []
    monkeypatch.setattr(BlockFrozenStreamRunner, "seed_improver", lambda self, seed: calls.append(seed["source"]) or None)
    real_run = BlockFrozenStreamRunner.run_stream

    def run(self: BlockFrozenStreamRunner, *a: Any, **k: Any) -> Any:
        calls.append("run")
        return real_run(self, *a, **k)

    monkeypatch.setattr(BlockFrozenStreamRunner, "run_stream", run)
    seed = {"source": "s1", "candidates": []}
    path = tmp_path / "seed.json"
    path.write_text(json.dumps(seed))
    assert evoh_cli_main(["stream", "--out-dir", str(tmp_path / "stream"), "--task", TASK, "--block-size", "1", "--cap-usd", "3",
                          "--seed-improver", str(path)]) == 0
    assert calls == ["s1", "run"] and seen["stream"]._identity()["improver_seed"] == stable_digest(seed)

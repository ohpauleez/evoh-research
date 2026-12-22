"""Q2b (pre-Stage-B plan §2): editor program authoring and the stream disk guard. Zero provider spend.

Program authoring (decision H, option 2): the template (`policies/templates/`), the surface text, the kernel
`run-program` service (`editor_sandbox.EditorProgramService`: the program run as the executor's `evoh_program` runs
it, budgeted `program_sub` sub-calls under a per-session cap drawn from one stream-ledger envelope, the kernel oracle)
with its sandbox capability and containment, the editors' `telemetry/programs.md`, and a mock stream (real OpenCode,
the mock model) in which a scripted editor writes a program from the template, tests it with `run-program`, and the
derived tree carries it, validated.

Disk guard: the free-disk preflight before every dispatch (`[runtime] min_free_disk_gb`), a stop like a spend-cap
stop that resumes, and the pruning of committed tasks' executor workspaces strictly after publication.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import os
from pathlib import Path
import shutil
import socket
import stat
import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest

from core import block_stream as BS
from core.block_stream import BlockFrozenStreamRunner, BlockTaskInput, StagedTaskArtifacts, task_work_slug
from core.config import (DEFAULT_MIN_FREE_DISK_GB, ConfigError, ModelRef, identity_runtime, legacy_config_digest,
                         min_free_disk_gb, resolve_config)
from core.editor_sandbox import (
    EDITOR_PROGRAM_CALL_BOUND_USD,
    EDITOR_PROGRAM_CAP_USD,
    EDITOR_PROGRAM_SOCKET,
    EDITOR_PROGRAM_SUBCALL_CAP,
    PROGRAM_TEMPLATE_DIR,
    EditorProgramService,
    EditorSandbox,
    EditorShellConfig,
    ResourceLimits,
    harvest_and_revalidate,
    materialize_editor_context_views,
)
from core.ledger import SIDECAR_ENVELOPE_ROLE, BudgetLedger, ObservableUnits, SpendCapReached
from core.records import SplitKind
from tests.test_b_design_conformance import _art

PKG_ROOT = Path(__file__).resolve().parents[1]
LUNA = ModelRef.parse("github-copilot/gpt-6-luna#medium")
HAS_BWRAP = shutil.which("bwrap") is not None
needs_bwrap = pytest.mark.skipif(not HAS_BWRAP, reason="C11 programs never run without Bubblewrap (fail closed)")
SLOW = pytest.mark.skipif(os.environ.get("EVOH_SKIP_SLOW") == "1", reason="real bwrap/OpenCode (EVOH_SKIP_SLOW=1)")

CALC = """package demo;
public class Calc {
  public int add(int a, int b) { return a + b; }
  public int twice(int a) { return add(a, a); }
}
"""


def _bt(i: int) -> BlockTaskInput:
    return BlockTaskInput(f"t{i:02d}", f"g{i:02d}", float(i), SplitKind.DEV, "band", "u", {})


def _ledger() -> BudgetLedger:
    return BudgetLedger(ObservableUnits(requests=10_000, max_output_tokens=10**9, wall_seconds=10**8))


def _template_tree(name: str = "find_ident") -> dict[str, str]:
    return {f"programs/{name}/{f}": (PROGRAM_TEMPLATE_DIR / f).read_text(encoding="utf-8") for f in ("program.py", "PROGRAM.md")}


def _source(root: Path) -> Path:
    d = root / "src" / "main" / "java" / "demo"
    d.mkdir(parents=True)
    (d / "Calc.java").write_text(CALC, encoding="utf-8")
    return root


# ══ Configuration: `[runtime] min_free_disk_gb` ═══════════════════════════════════════════════════════════════════


def test_free_disk_floor_is_a_validated_runtime_key_outside_every_digest() -> None:
    from core.config import ResolvedConfig

    base = resolve_config()
    assert base.runtime["min_free_disk_gb"] == DEFAULT_MIN_FREE_DISK_GB == 4.0 and min_free_disk_gb(base) == 4.0
    eight = resolve_config(protocol_override={"runtime": {"min_free_disk_gb": 8}})
    off = resolve_config(protocol_override={"runtime": {"min_free_disk_gb": 0}})
    assert min_free_disk_gb(eight) == 8.0 and min_free_disk_gb(off) == 0.0
    # Operational: changing the floor changes no digest a resume or an evaluation compares.
    assert base.digest() == eight.digest() == off.digest()
    assert legacy_config_digest(base) == legacy_config_digest(eight)
    assert "min_free_disk_gb" not in identity_runtime(eight) and "default_step_cap" in identity_runtime(eight)
    for bad in (-1, "4", True, float("nan"), float("inf")):
        with pytest.raises(ConfigError, match="min_free_disk_gb"):
            resolve_config(protocol_override={"runtime": {"min_free_disk_gb": bad}})
    legacy = ResolvedConfig(roles=base.roles, judge_panel=base.judge_panel, controlled_executor="calibrated",
                            runtime={"opencode_version": "v2.4.4"}, budget_defaults={})
    assert min_free_disk_gb(legacy) == DEFAULT_MIN_FREE_DISK_GB  # a config built without the key gets the default


def test_free_disk_floor_stays_out_of_the_v4_stream_identity(tmp_path: Path) -> None:
    import core.evoh_b_cli as CLI
    from core.config import load_config
    from core.tasks import toolchain_from_config
    from tests.test_config_and_supply_20261214 import _stream_args, _toml

    def digest(text: str) -> str:
        cfg = load_config(_toml(tmp_path / f"c{abs(hash(text))}.toml", text), isolated=True)
        parts = CLI.stream_identity_parts(_stream_args(), cfg, toolchain=toolchain_from_config(load_config()))
        assert "min_free_disk_gb" not in parts.identity_extra["settings"]["runtime"]
        return parts.identity_extra["settings_digest"]

    assert digest("") == digest("[runtime]\nmin_free_disk_gb = 9\n") == digest("[runtime]\nmin_free_disk_gb = 0\n")
    assert digest("") != digest("[runtime]\ndefault_step_cap = 64\n")  # behaviour keys still enter it


def test_a_disk_low_stop_is_a_supervised_stop_not_a_crash_or_completion() -> None:
    from core import runs as R

    assert R.exit_code_for_report({"disk_low": True, "partial": True, "errors": []}) == R.EXIT_DISK_LOW == 5
    assert R.STOP_EXIT_CODES[R.EXIT_DISK_LOW] == "disk_low"
    assert R.exit_code_for_report({"disk_low": False, "partial": True, "errors": []}) == R.EXIT_OK
    assert R.exit_code_for_report({"disk_low": True, "partial": True, "errors": ["t01: boom"]}) == R.EXIT_FAILED


# ══ Disk preflight ═════════════════════════════════════════════════════════════════════════════════════════════════


class _Disk:
    """A controllable `_disk_free_bytes`, recording where it was consulted."""

    def __init__(self, free_gib: float) -> None:
        self.free_gib = free_gib
        self.calls = 0
        self.in_commit = False
        self.during_commit = 0

    def __call__(self, path: Path) -> int:
        self.calls += 1
        self.during_commit += int(self.in_commit)
        return int(self.free_gib * (1 << 30))


def _spy_commits(monkeypatch: pytest.MonkeyPatch, disk: _Disk) -> None:
    real = BlockFrozenStreamRunner.commit_block_atomic

    def commit(self: BlockFrozenStreamRunner, *a: Any, **kw: Any) -> dict[str, Any]:
        disk.in_commit = True
        try:
            return real(self, *a, **kw)
        finally:
            disk.in_commit = False

    monkeypatch.setattr(BlockFrozenStreamRunner, "commit_block_atomic", commit)


def test_preflight_below_the_floor_dispatches_nothing_and_a_resume_completes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from core import runs as R

    disk = _Disk(1.0)
    monkeypatch.setattr(BS, "_disk_free_bytes", disk)
    _spy_commits(monkeypatch, disk)
    ran: list[str] = []

    def runner(t: BlockTaskInput, snap: Any, work: Path) -> StagedTaskArtifacts:
        ran.append(t.task_id)
        return _art(t.task_id, t.task_time, group_id=t.group_id)

    s = BlockFrozenStreamRunner(out_dir=tmp_path / "s", block_size=2, parallel=1, require_manifest=False, min_free_disk_gb=4)
    rep = s.run_stream([_bt(1), _bt(2)], runner)
    assert ran == [] and rep["disk_low"] and rep["blocks"] == 0 and rep["partial"] and s.blocks_committed() == 0
    assert not rep["spend_capped"] and rep["errors"] == [] and "below the 4 GiB floor" in rep["disk_preflight"]["reason"]
    assert R.exit_code_for_report(rep) == R.EXIT_DISK_LOW
    marker = json.loads((s.out_dir / BS.DISK_LOW_MARKER).read_text())
    assert not marker["ok"] and marker["floor_gb"] == 4.0 and marker["filesystems"] and marker["before"] == "block-000"
    assert not list((s.blocks_dir / "block-000" / "staging").glob("*.json"))  # nothing scored, nothing staged

    disk.free_gib = 100.0  # space freed: the same request resumes and completes
    rep2 = s.run_stream([_bt(1), _bt(2)], runner)
    assert ran == ["t01", "t02"] and rep2["blocks"] == 1 and not rep2["disk_low"] and rep2["disk_preflight"] is None
    assert not (s.out_dir / BS.DISK_LOW_MARKER).exists()
    assert disk.during_commit == 0  # the preflight never ran inside a commit


def test_preflight_refuses_each_dispatch_never_a_running_task(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    disk = _Disk(50.0)
    monkeypatch.setattr(BS, "_disk_free_bytes", disk)
    ran: list[str] = []

    def runner(t: BlockTaskInput, snap: Any, work: Path) -> StagedTaskArtifacts:
        ran.append(t.task_id)
        disk.free_gib = 1.0  # the disk fills while this task runs; it still finishes and is staged
        return _art(t.task_id, t.task_time, group_id=t.group_id)

    s = BlockFrozenStreamRunner(out_dir=tmp_path / "s", block_size=3, parallel=1, require_manifest=False)
    rep = s.run_stream([_bt(1), _bt(2), _bt(3)], runner)
    assert ran == ["t01"] and rep["disk_low"] and s.blocks_committed() == 0 and not rep["spend_capped"]
    assert (s.blocks_dir / "block-000" / "staging" / "t01.json").is_file()  # staged evidence kept for the resume
    disk.free_gib = 50.0
    ran_before = len(ran)

    def runner2(t: BlockTaskInput, snap: Any, work: Path) -> StagedTaskArtifacts:
        ran.append(t.task_id)
        return _art(t.task_id, t.task_time, group_id=t.group_id)

    rep2 = s.run_stream([_bt(1), _bt(2), _bt(3)], runner2)
    assert ran[ran_before:] == ["t02", "t03"] and rep2["blocks"] == 1  # t01 was not re-run


def test_a_staged_block_commits_below_the_floor_and_the_floor_zero_is_off(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    disk = _Disk(100.0)
    monkeypatch.setattr(BS, "_disk_free_bytes", disk)
    _spy_commits(monkeypatch, disk)
    real_apply = BS._apply_block
    crash = {"once": True}

    def apply_once(*a: Any, **kw: Any) -> Any:
        if crash.pop("once", False):
            raise RuntimeError("crash inside the commit")
        return real_apply(*a, **kw)

    monkeypatch.setattr(BS, "_apply_block", apply_once)

    def runner(t: BlockTaskInput, snap: Any, work: Path) -> StagedTaskArtifacts:
        return _art(t.task_id, t.task_time, group_id=t.group_id)

    s = BlockFrozenStreamRunner(out_dir=tmp_path / "s", block_size=2, parallel=1, require_manifest=False)
    with pytest.raises(RuntimeError, match="crash inside the commit"):
        s.run_stream([_bt(1), _bt(2)], runner)
    disk.free_gib = 0.5  # every task is staged: the commit needs no dispatch, so it proceeds below the floor
    rep = s.run_stream([_bt(1), _bt(2)], runner)
    assert rep["blocks"] == 1 and not rep["disk_low"] and disk.during_commit == 0

    off = BlockFrozenStreamRunner(out_dir=tmp_path / "off", block_size=1, parallel=1, require_manifest=False, min_free_disk_gb=0)
    disk.free_gib = 0.0
    assert off.run_stream([_bt(1)], runner)["blocks"] == 1
    with pytest.raises(ValueError, match="min_free_disk_gb"):
        BlockFrozenStreamRunner(out_dir=tmp_path / "bad", require_manifest=False, min_free_disk_gb=-1)


def test_disk_check_reports_each_filesystem_once() -> None:
    import tempfile

    tmp = Path(tempfile.gettempdir())
    check = BS.disk_check([tmp, tmp / "does" / "not" / "exist", tmp], 0.000001)
    assert check["ok"] and len(check["filesystems"]) == 1 and check["filesystems"][0]["path"] == str(tmp.resolve())
    assert BS.disk_check([tmp], 0) == {"floor_gb": 0.0, "ok": True, "filesystems": [], "reason": ""}


# ══ Pruning after publication ═══════════════════════════════════════════════════════════════════════════════════


def _fake_run(work_dir: Path, ws_root: Path, task_id: str, label: str) -> dict[str, Path]:
    """What a launcher run leaves: a run directory with `executor_env.json` under the block's work directory, and the
    repository copy, Maven repository and gateway state under the stream's workspace root."""
    slug = task_work_slug(task_id)
    run_dir = work_dir / slug / "attempt-1" / "staging" / label
    run_dir.mkdir(parents=True)
    tag = "w" + hashlib.sha256(str(run_dir.resolve()).encode()).hexdigest()[:10]
    ws_attempt = ws_root / "main" / slug / "attempt-1"
    ws, m2, state = ws_attempt / tag, ws_attempt / f"{tag}.m2", ws_attempt / f"{tag}.state"
    (ws / "src").mkdir(parents=True)
    (ws / "src" / "A.java").write_text("class A {}\n", encoding="utf-8")
    (ws / ".git" / "objects" / "ab").mkdir(parents=True)
    (ws / ".git" / "objects" / "ab" / "obj").write_bytes(b"x" * 1000)
    os.chmod(ws / ".git" / "objects" / "ab", 0o555)  # read-only directories, as git and Maven leave them
    (m2 / "repo").mkdir(parents=True)
    (m2 / "repo" / "x.jar").write_bytes(b"j" * 2000)
    (state / "captures").mkdir(parents=True)
    (state / "captures" / "gateway-captures.jsonl").write_text("{}\n", encoding="utf-8")
    (ws_attempt / "secret").write_text("s", encoding="utf-8")
    (run_dir / "gateway_state").symlink_to(state, target_is_directory=True)
    (run_dir / "executor_env.json").write_text(json.dumps({"run_id": label, "workspace_dir": str(ws), "gateway_state_dir": str(state),
                                                          "maven_local_repo": str(m2)}), encoding="utf-8")
    return {"run_dir": run_dir, "ws": ws, "m2": m2, "state": state, "secret": ws_attempt / "secret"}


def _pruning_runner(ws_root_of: Any, made: dict[str, list[dict[str, Path]]], fail: set[str] | None = None) -> Any:
    counter = {"n": 0}

    def runner(t: BlockTaskInput, snap: Any, work: Path) -> StagedTaskArtifacts:
        counter["n"] += 1
        made.setdefault(t.task_id, []).append(_fake_run(work, ws_root_of(), t.task_id, f"r{counter['n']}"))
        if fail and t.task_id in fail:
            raise RuntimeError(f"{t.task_id} failed")
        return _art(t.task_id, t.task_time, group_id=t.group_id)

    return runner


def _shared_dirs(ws_root: Path) -> tuple[Path, Path]:
    t0 = ws_root / "t0_baseline" / "t01" / "pristine"
    logs = ws_root / "hidden_eval_logs" / "t01"
    for d in (t0, logs):
        d.mkdir(parents=True, exist_ok=True)
        (d / "keep.txt").write_text("keep", encoding="utf-8")
    return t0, logs


def test_pruning_removes_committed_workspaces_only_after_publication(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    s = BlockFrozenStreamRunner(out_dir=tmp_path / "s", block_size=2, parallel=1, require_manifest=False, keep_workspaces=False)
    made: dict[str, list[dict[str, Path]]] = {}
    t0, logs = _shared_dirs(s.workspace_root)
    seen_at_publish: list[bool] = []
    real_publish = BlockFrozenStreamRunner._publish

    def publish(self: BlockFrozenStreamRunner, tmp: Path, k: int, meta: Any) -> None:
        seen_at_publish.append(all(r["ws"].is_dir() and r["m2"].is_dir() for rs in made.values() for r in rs))
        real_publish(self, tmp, k, meta)

    real_prune = BlockFrozenStreamRunner.prune_committed_workspaces
    pruned_after: list[int] = []

    def prune(self: BlockFrozenStreamRunner, block_id: str) -> dict[str, Any]:
        pruned_after.append(self.blocks_committed())  # CURRENT already names the published version
        return real_prune(self, block_id)

    monkeypatch.setattr(BlockFrozenStreamRunner, "_publish", publish)
    monkeypatch.setattr(BlockFrozenStreamRunner, "prune_committed_workspaces", prune)
    rep = s.run_stream([_bt(1), _bt(2)], _pruning_runner(lambda: s.workspace_root, made))
    assert rep["blocks"] == 1 and seen_at_publish == [True] and pruned_after == [1]
    for rs in made.values():
        for r in rs:
            assert not r["ws"].exists() and not r["m2"].exists()  # the repository copy and its Maven repository
            assert r["state"].is_dir() and (r["run_dir"] / "gateway_state" / "captures").is_dir()  # captures stay reachable
            assert r["secret"].is_file() and (r["run_dir"] / "executor_env.json").is_file()
    assert (t0 / "keep.txt").is_file() and (logs / "keep.txt").is_file()  # T0 baselines and hidden-evaluation logs stay
    assert (s.blocks_dir / "block-000" / "staging" / "t01.json").is_file()
    rec = [json.loads(x) for x in (s.blocks_dir / "block-000" / BS.WORKSPACE_PRUNE_RECORD).read_text().splitlines()]
    assert len(rec) == 1 and len(rec[0]["removed"]) == 4 and rec[0]["bytes_freed"] >= 2 * (1000 + 2000) and not rec[0]["errors"]
    assert rep["workspace_prune"] == [{"block_id": "block-000", "removed": 4, "bytes_freed": rec[0]["bytes_freed"], "refused": 0,
                                       "errors": []}]


def test_pruning_never_touches_staged_uncommitted_or_skipped_tasks(tmp_path: Path) -> None:
    s = BlockFrozenStreamRunner(out_dir=tmp_path / "s", block_size=2, parallel=1, require_manifest=False, keep_workspaces=False)
    made: dict[str, list[dict[str, Path]]] = {}
    rep = s.run_stream([_bt(1), _bt(2)], _pruning_runner(lambda: s.workspace_root, made, fail={"t02"}))
    assert rep["blocks"] == 0 and rep["errors"] and rep["workspace_prune"] == []
    assert all(r["ws"].is_dir() and r["m2"].is_dir() for rs in made.values() for r in rs)  # t01 staged, t02 failed: kept
    assert s.prune_committed_workspaces("block-000")["skipped"] == "block not published"
    assert all(r["ws"].is_dir() for rs in made.values() for r in rs)
    # The operator closes the block with t01 only: t01's workspaces go, the skipped t02's stay.
    s.close_partial(0)
    assert not made["t01"][0]["ws"].exists() and made["t02"][0]["ws"].is_dir() and made["t02"][0]["m2"].is_dir()


def test_pruning_refuses_anything_outside_the_stream_workspace_root(tmp_path: Path) -> None:
    s = BlockFrozenStreamRunner(out_dir=tmp_path / "s", block_size=1, parallel=1, require_manifest=False, keep_workspaces=False)
    outside = tmp_path / "elsewhere" / "w0123456789"
    outside.mkdir(parents=True)
    (outside / "precious.txt").write_text("x", encoding="utf-8")
    inside_link = s.workspace_root / "main" / "t01" / "attempt-1" / "wabcdefabcd"
    inside_link.parent.mkdir(parents=True)
    inside_link.symlink_to(outside, target_is_directory=True)
    odd = s.workspace_root / "main" / "t01" / "attempt-1" / "not-a-run-dir"
    odd.mkdir()

    def runner(t: BlockTaskInput, snap: Any, work: Path) -> StagedTaskArtifacts:
        run_dir = work / task_work_slug(t.task_id) / "attempt-1" / "staging" / "r1"
        run_dir.mkdir(parents=True)
        (run_dir / "executor_env.json").write_text(json.dumps({"workspace_dir": str(outside), "maven_local_repo": str(inside_link)}))
        nested = run_dir / "nested"
        nested.mkdir()
        (nested / "executor_env.json").write_text(json.dumps({"workspace_dir": str(odd), "maven_local_repo": "relative/w0123456789"}))
        return _art(t.task_id, t.task_time, group_id=t.group_id)

    rep = s.run_stream([_bt(1)], runner)
    assert rep["blocks"] == 1
    assert (outside / "precious.txt").is_file() and inside_link.is_symlink() and odd.is_dir()
    assert rep["workspace_prune"][0]["removed"] == 0 and rep["workspace_prune"][0]["refused"] == 3


def test_keep_switch_keeps_every_workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(BS.KEEP_STREAM_WORKSPACES_ENV, "1")
    s = BlockFrozenStreamRunner(out_dir=tmp_path / "s", block_size=1, parallel=1, require_manifest=False)
    assert s.keep_workspaces
    made: dict[str, list[dict[str, Path]]] = {}
    rep = s.run_stream([_bt(1)], _pruning_runner(lambda: s.workspace_root, made))
    assert rep["blocks"] == 1 and made["t01"][0]["ws"].is_dir() and rep["workspace_prune"] == []
    assert s.prune_committed_workspaces("block-000")["kept"]
    monkeypatch.setenv(BS.KEEP_STREAM_WORKSPACES_ENV, "0")
    assert not BlockFrozenStreamRunner(out_dir=tmp_path / "s2", require_manifest=False).keep_workspaces


def test_a_resume_after_a_crash_between_publication_and_pruning_prunes_and_is_otherwise_unaffected(tmp_path: Path) -> None:
    tasks = [_bt(1), _bt(2)]
    # Reference: the same stream with pruning off from the start.
    ref = BlockFrozenStreamRunner(out_dir=tmp_path / "ref", block_size=1, parallel=1, require_manifest=False,
                                  keep_workspaces=True, clock=lambda: 1_000.0)
    ref_made: dict[str, list[dict[str, Path]]] = {}
    ref_rep = ref.run_stream(tasks, _pruning_runner(lambda: ref.workspace_root, ref_made))
    # The crash: block 0 published, the process dies before pruning (modelled by a run that does not prune).
    s = BlockFrozenStreamRunner(out_dir=tmp_path / "s", block_size=1, parallel=1, require_manifest=False,
                                keep_workspaces=True, clock=lambda: 1_000.0)
    made: dict[str, list[dict[str, Path]]] = {}
    s.run_stream(tasks, _pruning_runner(lambda: s.workspace_root, made), stop_after_blocks=1)
    assert s.blocks_committed() == 1 and made["t01"][0]["ws"].is_dir()
    resumed = BlockFrozenStreamRunner(out_dir=tmp_path / "s", block_size=1, parallel=1, require_manifest=False,
                                      keep_workspaces=False, clock=lambda: 1_000.0)
    rep = resumed.run_stream(tasks, _pruning_runner(lambda: resumed.workspace_root, made))
    assert rep["blocks"] == 2 and not made["t01"][0]["ws"].exists() and not made["t02"][0]["ws"].exists()
    assert [p["block_id"] for p in rep["workspace_prune"]] == ["block-000", "block-001"]
    # Pruning touched nothing the state, the definition or the staged records depend on.
    assert rep["final_state_digest"] == ref_rep["final_state_digest"]
    assert rep["definition_digest"] == ref_rep["definition_digest"]
    assert (resumed.blocks_dir / "block-000" / "staging" / "t01.json").read_bytes() == \
        (ref.blocks_dir / "block-000" / "staging" / "t01.json").read_bytes()
    # A second resume finds nothing left to prune and changes nothing.
    again = resumed.run_stream(tasks, _pruning_runner(lambda: resumed.workspace_root, made))
    assert again["workspace_prune"] == [] and again["final_state_digest"] == rep["final_state_digest"]


def test_task_work_slug_is_the_evo_runners_task_directory_name() -> None:
    from core.evo_runner import _slug

    for tid in ("gson-56283e3343", "a b/c:d", "x..y", "ü-task", "t01"):
        assert task_work_slug(tid) == _slug(tid)


# ══ Program template and surface text ═══════════════════════════════════════════════════════════════════════════


def test_the_program_template_is_a_valid_program_with_every_d6_section() -> None:
    from core import harness_tree as HT
    from core.programs import CONTRACT_SECTIONS, load_program_from_tree, validate_program_tree

    tree = _template_tree("my_program")
    assert validate_program_tree(tree) == []
    errs, n_programs, _ = HT.validate_evoh_b_extensions(tree)
    assert errs == [] and n_programs == 1
    spec = load_program_from_tree(tree, "my_program")
    assert spec.contract is not None and spec.contract_errors == ()
    for key, _ in CONTRACT_SECTIONS:
        assert spec.contract.sections.get(key), key
    assert spec.contract.sub_call_contract and "llm_query(" in tree["programs/my_program/program.py"]
    assert "def run(args, context, llm_query)" in tree["programs/my_program/program.py"]
    assert {t.kind for t in spec.contract.tests} == {"known_local", "unseen_composition"}
    assert sorted(p.name for p in PROGRAM_TEMPLATE_DIR.iterdir() if p.is_file()) == ["PROGRAM.md", "program.py"]


def test_the_template_guide_follows_the_kernel_schemas() -> None:
    from core import c11_hooks as HK
    from core.programs import ALLOWED_IMPORTS, seed_program_tree, load_program_from_tree

    guide = (PROGRAM_TEMPLATE_DIR.parent / "README.md").read_text(encoding="utf-8")
    for mod in ALLOWED_IMPORTS:
        assert f"`{mod}`" in guide, mod
    assert HK.C11_HOOKS_SCHEMA in guide and HK.TREE_C11_HOOKS_REL.split("/", 1)[1] in guide
    lo, hi = HK.MAX_INJECTED_CHARS_BOUNDS
    assert f"{lo}-{hi}" in guide
    for t in HK.TRIGGERS.values():
        assert f"`{t.name}`" in guide and f"`max_per_run` {t.max_per_run[0]}-{t.max_per_run[1]}" in guide
        assert all(f"`{k}`" in guide for k in t.offers)
    # The example policy in the guide is valid against the seed programs it names.
    example = guide.split("    {\"schema\"", 1)[1].split("\n\n", 1)[0]
    doc = json.loads("{\"schema\"" + example)
    tree = seed_program_tree(hooks=False)
    programs = {n: load_program_from_tree(tree, n).contract.inputs for n in ("triage_build_log", "locate_entry_points")}
    assert HK.validate_c11_hooks_policy(doc, programs=programs) == []


def test_surface_text_offers_program_authoring_and_the_hooks_policy_and_the_faithful_text_is_unchanged() -> None:
    from core import c11_hooks as HK
    from core import h2_prompts as H2
    from core import prompts_v2 as P

    text = P.EVOH_B_SURFACE_ADDENDUM
    for needle in ("context/templates/", "templates/program/", "templates/README.md", "run-program <name>",
                   "context/telemetry/programs.md", "recurs across", "repeated manual triage or lookup", "abstains when unsure",
                   f"at most {EDITOR_PROGRAM_SUBCALL_CAP} per session", HK.C11_HOOKS_SCHEMA, f"`{HK.TREE_C11_HOOKS_REL}`",
                   "`enabled`", "point it at your own program"):
        assert needle in text, needle
    for t in HK.TRIGGERS.values():
        assert f"`{t.name}`" in text and f"{t.max_per_run[0]}–{t.max_per_run[1]}" in text
        if t.condition:
            assert t.condition in text, t.name
        if t.shows:
            assert t.shows in text, t.name
    assert any(t.condition for t in HK.TRIGGERS.values()), "the finish hook's C10 condition reaches editors"
    lo, hi = HK.MAX_INJECTED_CHARS_BOUNDS
    assert f"`max_injected_chars` ({lo}–{hi})" in text
    P.assert_prompt_p12_clean(text)
    adapted = P.propose_job("INV", mode=P.MODE_ADAPTED)
    assert "templates/program/" in adapted and "c11_hooks" in adapted
    # The faithful arm's jobs are the upstream text, untouched.
    bp = P.bench_prompts()
    assert P.propose_job("INV", mode=P.MODE_CODE_FAITHFUL) == H2.propose(bp, "INV", P.SURFACE, k=1, index=1, round_t=None)
    for job in (P.propose_job("DOM", mode=P.MODE_CODE_FAITHFUL), P.compose_job(mode=P.MODE_CODE_FAITHFUL, t=1),
                P.experience_job(mode=P.MODE_CODE_FAITHFUL)):
        assert "templates/program" not in job and "c11_hooks" not in job and "run-program" not in job


# ══ Workspace preparation and the sandbox capability ═════════════════════════════════════════════════════════════


def test_authoring_sessions_get_the_template_and_the_faithful_arm_does_not(tmp_path: Path) -> None:
    on = EditorShellConfig(enabled=True, program_authoring=True)
    root = tmp_path / "ws"
    (root / "context" / "harness").mkdir(parents=True)
    on.prepare_workspace(root)
    tpl = root / "context" / "templates"
    assert (tpl / "program" / "PROGRAM.md").read_bytes() == (PROGRAM_TEMPLATE_DIR / "PROGRAM.md").read_bytes()
    assert (tpl / "program" / "program.py").is_file() and (tpl / "README.md").is_file()
    assert stat.S_IMODE((tpl / "program" / "program.py").stat().st_mode) == 0o444
    # A straight copy of the template into the harness is harvested and revalidated as a valid program.
    dest = root / "context" / "harness" / "programs" / "find_ident"
    dest.mkdir(parents=True)
    for f in ("PROGRAM.md", "program.py"):
        (dest / f).write_bytes((tpl / "program" / f).read_bytes())
    res = harvest_and_revalidate(root)
    assert res.ok, res.errors
    assert set(res.tree) == {"programs/find_ident/PROGRAM.md", "programs/find_ident/program.py"}

    for cfg, authoring in ((EditorShellConfig(enabled=True), True), (on, False)):
        other = tmp_path / f"other-{authoring}-{cfg.program_authoring}"
        other.mkdir()
        cfg.prepare_workspace(other, authoring=authoring)
        assert not (other / "context" / "templates").exists()


def test_the_main_arm_proposer_enables_program_authoring_and_the_faithful_arm_does_not(tmp_path: Path) -> None:
    from core.evo_runner import EvoRunnerConfig, EvoRunnerDeps, EvoTaskRunner

    ctx = SimpleNamespace(adapter=SimpleNamespace(editor_shell_kwargs=lambda: {"maven_module": "gson"}), task=None)
    roles = {"improver_author": LUNA, "program_sub": LUNA}
    flags = {}
    for arm, mech in (("main", {}), ("faithful", {}), ("main", {"c11_programs": False})):
        runner = EvoTaskRunner(EvoRunnerConfig(arm=arm, roles=roles, mechanisms={**BS.DEFAULT_MECHANISMS, **mech}),
                               EvoRunnerDeps(ledger=_ledger(), workspace_root=tmp_path / "ws"))
        prop = runner._proposer(ctx, roles, tmp_path / f"audit-{arm}-{bool(mech)}", "p.")
        flags[(arm, bool(mech))] = (prop.editor_shell.program_authoring, prop.editor_shell.maven_module)
    assert flags == {("main", False): (True, "gson"), ("faithful", False): (False, "gson"), ("main", True): (False, "gson")}


def test_the_sandbox_config_carries_the_capability_only_with_a_service(tmp_path: Path) -> None:
    cfg = EditorShellConfig(enabled=True, program_authoring=True, java_home=tmp_path, m2_repo=tmp_path, mvn_bin=tmp_path / "mvn")
    root = tmp_path / "root"
    root.mkdir()
    plain = cfg.sandbox_config(root=root, state_dir=tmp_path / "st")
    assert "program_service" not in plain  # recorded configs of other sessions stay as they were
    svc = EditorProgramService(harness_dir=root / "context" / "harness", sandbox_root=root, scratch_dir=tmp_path / "st" / "scratch",
                               model=LUNA, task_id="t", label="l").start()
    try:
        path = cfg.write_sandbox_config(tmp_path / "audit" / "shell.json", root=root, state_dir=tmp_path / "st", program_service=svc)
        doc = json.loads(path.read_text())
        assert doc["program_service"] == {"socket": str(svc.socket_path), "rollout": svc.rollout}
        sb = EditorSandbox.from_config(doc)
        assert sb.program_socket == svc.socket_path and sb.program_rollout == svc.rollout
        assert sb._live_program_socket() == svc.socket_path
        assert stat.S_IMODE(svc.socket_path.stat().st_mode) == 0o600 and stat.S_IMODE(svc.socket_path.parent.stat().st_mode) == 0o700
    finally:
        svc.close()
    assert not svc.socket_path.exists() and sb._live_program_socket() is None  # a dead service is never bound in
    with pytest.raises(ValueError, match="rollout"):
        EditorSandbox(context_dir=root, state_dir=tmp_path / "st2", program_socket=tmp_path / "x.sock", program_rollout="nope")


def test_a_replay_does_not_count_the_program_service_as_editor_shell_drift(tmp_path: Path) -> None:
    from core.opus_replay import _editor_shell_drift

    root = tmp_path / "root"
    root.mkdir()
    svc = EditorProgramService(harness_dir=root / "context" / "harness", sandbox_root=root, scratch_dir=tmp_path / "st" / "scratch",
                               model=LUNA, task_id="t", label="l").start()
    try:
        cfg = EditorShellConfig(enabled=True, maven_module="gson", program_authoring=True)
        rec = cfg.write_sandbox_config(tmp_path / "audit" / "editor_shell.json", root=root, state_dir=tmp_path / "st",
                                       program_service=svc)
    finally:
        svc.close()
    assert "program_service" in json.loads(rec.read_text())
    assert _editor_shell_drift(rec, maven_module="gson", root=tmp_path / "replay") == {}
    drift = _editor_shell_drift(rec, maven_module="other", root=tmp_path / "replay")  # a real setting still drifts
    assert set(drift) == {"maven_module"}


# ══ The kernel run-program service ══════════════════════════════════════════════════════════════════════════════


class _Dispatch:
    def __init__(self, text: str = "RELEVANT: 1", cost: float | None = 0.0) -> None:
        self.text, self.cost, self.calls = text, cost, []

    def __call__(self, system: str, prompt: str, max_output_tokens: int, timeout_s: float) -> dict[str, Any]:
        self.calls.append({"system": system, "prompt": prompt, "max_output_tokens": max_output_tokens, "timeout_s": timeout_s})
        return {"text": self.text, "cost": self.cost, "tokens": {"output": 7, "reasoning": 3}}


def _ctx(tmp_path: Path, tree: dict[str, str] | None = None) -> Path:
    harness = {"systemprompt.md": "# x\n", **(_template_tree() if tree is None else tree)}
    return materialize_editor_context_views(tmp_path / "ctx", harness_tree=harness, source_dir=_source(tmp_path / "src"),
                                            program_template=True)


def _service(ctx: Path, tmp_path: Path, **kw: Any) -> EditorProgramService:
    kw.setdefault("dispatch", _Dispatch())
    return EditorProgramService(harness_dir=ctx / "harness", sandbox_root=ctx, scratch_dir=tmp_path / "state" / "scratch",
                                model=LUNA, task_id="t01", label="t01.inv1.a1", **kw).start()


@needs_bwrap
def test_run_program_runs_the_program_exactly_as_the_executor_would(tmp_path: Path) -> None:
    from core.programs import ProgramRuntime, load_program_from_tree
    from core.rlm_runtime import GatewaySubCallBridge

    ctx = _ctx(tmp_path)
    ledger = _ledger()
    disp = _Dispatch("RELEVANT: 2")
    svc = _service(ctx, tmp_path, ledger=ledger, dispatch=disp)
    try:
        args = {"symbol": "add", "question": "which lines call it?"}
        code, rep = svc.run_program({"name": "find_ident", "args": args, "dir": "source"})
        assert code == 200 and rep["mode"] == "kernel" and rep["ok"] and rep["accepted"] and not rep["abstained"]
        assert rep["oracle"]["kind"] == "file_line" and rep["oracle"]["verified"] is True
        assert rep["sub_calls"]["subcalls_dispatched"] == 1 and rep["sub_calls"]["subcalls_answered"] == 1
        assert rep["session"] == {"sub_calls_used": 1, "sub_call_cap": EDITOR_PROGRAM_SUBCALL_CAP, "refused": 0, "charged_usd": 0.0,
                                  "cap_usd": EDITOR_PROGRAM_CAP_USD}
        # The sub-call went out with the program's Sub-call Contract as the system prompt and its provider limit.
        spec = load_program_from_tree(_template_tree(), "find_ident")
        assert disp.calls[0]["system"] == spec.contract.sub_call_contract.strip() and disp.calls[0]["max_output_tokens"] == 2048
        assert "Candidate 2 (src/main/java/demo/Calc.java:4)" in disp.calls[0]["prompt"]
        # The executor's own path (the sidecar's bridge over ProgramRuntime) returns the same view on the same input.
        direct = ProgramRuntime().execute(spec, args=args, workspace_root=ctx / "source", locality="bounded", bridge=GatewaySubCallBridge(
            ledger=_ledger(), model=LUNA, role="program_sub", task_id="x", max_sub_calls=1, max_output_tokens_per_call=2048,
            custom_handler=lambda p, r, m: "RELEVANT: 2", system_prompt=spec.contract.sub_call_contract))
        assert rep["executor_view"] == direct.executor_view() and rep["program_hash"] == spec.content_hash
        assert rep["executor_view"]["lm_relevant"] == ["src/main/java/demo/Calc.java:4"]
        # The session envelope: one stream-ledger reservation, open (charged at its cap) until the session ends.
        from core.pilot import SpendGuard

        env = [r for r in ledger.records() if r["role"] == SIDECAR_ENVELOPE_ROLE]
        assert len(env) == 1 and env[0]["purpose"] == "editor_program:t01.inv1.a1" and env[0]["state"] == "dispatched"
        assert env[0]["task_id"] == "t01" and env[0]["reserved"]["requests"] == EDITOR_PROGRAM_SUBCALL_CAP
        assert SpendGuard(ledger, cap_usd=10, margin_usd=0).spent() == pytest.approx(EDITOR_PROGRAM_CAP_USD)
    finally:
        summary = svc.close(audit_path=tmp_path / "audit" / "program_service.json")
    env = [r for r in ledger.records() if r["role"] == SIDECAR_ENVELOPE_ROLE][0]
    assert env["state"] == "settled" and env["actual"]["requests"] == 1 and env["actual"]["max_output_tokens"] == 10
    assert env["copilot_cost_usd"] == 0.0 and env["unknown_cost_calls"] == 0
    assert summary["runs"][0]["accepted"] and json.loads((tmp_path / "audit" / "program_service.json").read_text())["sub_calls"] == 1


@needs_bwrap
def test_an_oracle_rejected_answer_is_withheld_as_the_executor_would_see_it(tmp_path: Path) -> None:
    tree = _template_tree()
    tree["programs/find_ident/program.py"] = tree["programs/find_ident/program.py"].replace(
        '"pointers": [m["pointer"] for m in matches]', '"pointers": [m["pointer"] for m in matches] + ["src/Nope.java:9"]')
    ctx = _ctx(tmp_path, tree)
    svc = _service(ctx, tmp_path)
    try:
        code, rep = svc.run_program({"name": "find_ident", "args": {"symbol": "add"}, "dir": "source"})
    finally:
        svc.close()
    assert code == 200 and rep["ok"] and not rep["accepted"] and rep["oracle_rejected"]
    assert rep["executor_view"]["unverified"] == "oracle rejected" and "src/Nope.java:9" in rep["oracle"]["invalid_pointers"]
    assert rep["output"]["pointers"][-1] == "src/Nope.java:9"  # the raw answer, for the editor only


@needs_bwrap
def test_the_session_cap_dollar_cap_and_spend_guard_refuse_before_dispatch(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    args = {"name": "find_ident", "args": {"symbol": "add", "question": "q"}, "dir": "source"}
    # Session cap: two sub-calls for the whole session, all runs together.
    disp = _Dispatch()
    ledger = _ledger()
    svc = _service(ctx, tmp_path, cap=2, ledger=ledger, dispatch=disp)
    try:
        counts = [svc.run_program(args)[1]["sub_calls"] for _ in range(3)]
    finally:
        svc.close()
    assert [c["subcalls_dispatched"] for c in counts] == [1, 1, 0] and counts[2]["subcalls_refused"] == 1 and len(disp.calls) == 2
    env = [r for r in ledger.records() if r["role"] == SIDECAR_ENVELOPE_ROLE][0]
    assert env["actual"]["requests"] == 2 and env["reserved"]["requests"] == 2
    # Dollar cap: $0.24 known per call against $0.50 with a $0.25 per-call bound: two calls, then fewer than one bound left.
    disp = _Dispatch(cost=0.24)
    svc = _service(ctx, tmp_path, dispatch=disp)
    try:
        assert [svc.run_program(args)[1]["sub_calls"]["subcalls_refused"] for _ in range(3)] == [0, 0, 1] and len(disp.calls) == 2
        assert svc.summary()["refused"] == 1 and svc.summary()["charged_usd"] == pytest.approx(0.48)
    finally:
        svc.close()
    # A reply without a cost is charged the per-call bound (the unknown-cost allowance).
    disp = _Dispatch(cost=None)
    svc = _service(ctx, tmp_path, dispatch=disp, ledger=_ledger())
    try:
        svc.run_program(args)
        assert svc.summary()["unknown_cost_calls"] == 1 and svc.summary()["charged_usd"] == pytest.approx(EDITOR_PROGRAM_CALL_BOUND_USD)
    finally:
        svc.close()
    # The stream's spend guard is consulted before every dispatch.
    disp = _Dispatch()

    def guard(kind: str, label: str) -> None:
        raise SpendCapReached(f"spend guard: cap reached before {kind} {label}")

    svc = _service(ctx, tmp_path, dispatch=disp, before_call=guard)
    try:
        rep = svc.run_program(args)[1]
    finally:
        svc.close()
    assert rep["sub_calls"]["subcalls_refused"] == 1 and disp.calls == [] and rep["accepted"]  # the program falls back
    # No gateway bound yet: refused, never dispatched.
    svc = EditorProgramService(harness_dir=ctx / "harness", sandbox_root=ctx, scratch_dir=tmp_path / "state" / "scratch",
                               model=LUNA, task_id="t01", label="x").start()
    try:
        assert svc.run_program(args)[1]["sub_calls"]["subcalls_refused"] == 1
    finally:
        svc.close()


@needs_bwrap
def test_the_envelope_cap_is_never_exceeded_whatever_a_reply_costs(tmp_path: Path) -> None:
    """Review L3: a fake broker reporting more than a small per-call reserve cannot push the session past its cap."""
    from core.pilot import SpendGuard

    ctx = _ctx(tmp_path)
    args = {"name": "find_ident", "args": {"symbol": "add", "question": "q"}, "dir": "source"}
    for cost in (0.03, 0.10, 0.15, 0.20, EDITOR_PROGRAM_CALL_BOUND_USD):
        ledger = _ledger()
        disp = _Dispatch(cost=cost)
        svc = _service(ctx, tmp_path, ledger=ledger, dispatch=disp, cap_usd=0.25)
        try:
            refused = [svc.run_program(args)[1]["sub_calls"]["subcalls_refused"] for _ in range(6)]
            assert svc.charged_usd <= 0.25 + 1e-9 and len(disp.calls) == 1, (cost, svc.summary())  # one bound fits once
            assert refused == [0, 1, 1, 1, 1, 1]
        finally:
            svc.close()
        env = [r for r in ledger.records() if r["role"] == SIDECAR_ENVELOPE_ROLE][0]
        assert env["copilot_cost_usd"] <= 0.25 + 1e-9 and SpendGuard(ledger, cap_usd=10, margin_usd=0).spent() <= 0.25 + 1e-9
    # At the default cap the session spends up to cap - bound before the bound stops it, and never passes the cap.
    for cost in (0.004, 0.06, 0.24):
        disp = _Dispatch(cost=cost)
        svc = _service(ctx, tmp_path, dispatch=disp)
        try:
            for _ in range(30):
                svc.run_program(args)
            assert svc.charged_usd <= EDITOR_PROGRAM_CAP_USD + 1e-9
            assert svc.charged_usd > EDITOR_PROGRAM_CAP_USD - EDITOR_PROGRAM_CALL_BOUND_USD - cost or len(disp.calls) == EDITOR_PROGRAM_SUBCALL_CAP
        finally:
            svc.close()
    # A reply reported above the declared bound is recorded and stops the session's sub-calls.
    disp = _Dispatch(cost=0.30)
    svc = _service(ctx, tmp_path, dispatch=disp)
    try:
        reps = [svc.run_program(args)[1] for _ in range(2)]
    finally:
        summary = svc.close()
    assert summary["bound_exceeded"] == 1 and len(disp.calls) == 1 and reps[1]["sub_calls"]["subcalls_refused"] == 1
    assert summary["charged_usd"] == pytest.approx(0.30) and summary["charged_usd"] <= EDITOR_PROGRAM_CAP_USD


def test_an_invalid_program_is_reported_whole_and_never_runs(tmp_path: Path) -> None:
    tree = _template_tree()
    tree["programs/find_ident/program.py"] = "import os\n" + tree["programs/find_ident/program.py"]
    tree["programs/find_ident/PROGRAM.md"] = tree["programs/find_ident/PROGRAM.md"].replace("- oracle: file_line", "- oracle: magic")
    ctx = _ctx(tmp_path, tree)
    disp = _Dispatch()
    svc = _service(ctx, tmp_path, dispatch=disp)
    try:
        code, rep = svc.run_program({"name": "find_ident", "args": {"symbol": "add", "question": "q"}, "dir": "source"})
        assert code == 200 and not rep["ok"] and not rep["ran"] and disp.calls == []
        assert any("import 'os' not allowed" in e for e in rep["contract_errors"])
        assert any("unknown oracle 'magic'" in e for e in rep["contract_errors"])
        assert svc.run_program({"name": "nothing_here", "args": {}, "dir": "source"})[0] == 404
        assert svc.run_program({"name": "Bad-Name", "args": {}})[0] == 400
        assert svc.run_program({"name": "find_ident", "args": [1]})[0] == 400
    finally:
        svc.close()


@needs_bwrap
def test_the_service_reads_only_plain_sandbox_directories_and_copies_no_link(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    secret_dir = tmp_path / "host-hidden"
    secret_dir.mkdir()
    (secret_dir / "Secret.java").write_text("class Secret { String SECRET_TOKEN_42 = \"x\"; }\n", encoding="utf-8")
    (secret_dir / "hidden.log").write_text("SECRET_TOKEN_42\n", encoding="utf-8")
    scratch = tmp_path / "state" / "scratch"
    probe = scratch / "probe"
    probe.mkdir(parents=True)
    (probe / "Leak.java").symlink_to(secret_dir / "Secret.java")
    (probe / "hidden").mkdir()
    (probe / "hidden" / "HiddenTest.java").write_text("class HiddenTest { int SECRET_TOKEN_42; }\n", encoding="utf-8")
    (probe / "Ok.java").write_text("class Ok { int visible_token; }\n", encoding="utf-8")
    (scratch / "linked").symlink_to(secret_dir, target_is_directory=True)
    svc = _service(ctx, tmp_path)
    try:
        for bad in ("../host-hidden", "/etc", "scratch/linked", "output", "scratch/../../host-hidden", ""):
            code, rep = svc.run_program({"name": "find_ident", "args": {"symbol": "x"}, "dir": bad or "."})
            assert code == 400, (bad, rep)
        code, rep = svc.run_program({"name": "find_ident", "args": {"symbol": "SECRET_TOKEN_42"}, "dir": "scratch/probe"})
        assert code == 200 and rep["abstained"] and "Leak.java (symlink)" in rep["workspace"]["not_copied"]
        code, rep = svc.run_program({"name": "find_ident", "args": {"symbol": "visible_token"}, "dir": "scratch/probe"})
        assert rep["accepted"] and rep["executor_view"]["pointers"] == ["Ok.java:1"]
    finally:
        svc.close()
    # A `path` input naming a host file outside the copied workspace is refused by the kernel's loader.
    md = (PROGRAM_TEMPLATE_DIR / "PROGRAM.md").read_text(encoding="utf-8").replace(
        "- `use_lm` (bool, optional)", "- `log_path` (path, optional): a log file in the workspace.\n- `use_lm` (bool, optional)")
    py = (PROGRAM_TEMPLATE_DIR / "program.py").read_text(encoding="utf-8").replace(
        "    symbol = str(args.get(\"symbol\") or \"\").strip()",
        "    loaded = (context.get(\"artifacts\") or {}).get(\"log_path\") or {}\n"
        "    if args.get(\"log_path\"):\n"
        "        return {\"abstained\": True, \"reason\": str(loaded.get(\"error\") or loaded.get(\"text\")), \"fallback\": fallback,\n"
        "                \"pointers\": []}\n"
        "    symbol = str(args.get(\"symbol\") or \"\").strip()")
    ctx2 = materialize_editor_context_views(tmp_path / "ctx2", harness_tree={"programs/loader/program.py": py, "programs/loader/PROGRAM.md": md},
                                            source_dir=_source(tmp_path / "src2"))
    svc = _service(ctx2, tmp_path)
    try:
        for path, why in ((str(secret_dir / "hidden.log"), "outside the session root"), ("../../host-hidden/hidden.log", "")):
            code, rep = svc.run_program({"name": "loader", "args": {"symbol": "add", "log_path": path}, "dir": "source"})
            assert code == 200 and rep["abstained"] and "SECRET_TOKEN" not in json.dumps(rep), rep["executor_view"]
            assert why in rep["executor_view"]["reason"]
    finally:
        svc.close()


class _UnixConn(http.client.HTTPConnection):
    def __init__(self, path: Path) -> None:
        super().__init__("evoh-program", timeout=30)
        self._path = str(path)

    def connect(self) -> None:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(self.timeout)
        s.connect(self._path)
        self.sock = s


def _post(path: Path, url: str, body: bytes | None, *, length: bool = True) -> tuple[int, dict[str, Any]]:
    conn = _UnixConn(path)
    try:
        conn.putrequest("POST", url)
        if length:
            conn.putheader("Content-Length", str(len(body or b"")))
        conn.endheaders()
        if body:
            conn.send(body)
        r = conn.getresponse()
        return r.status, json.loads(r.read() or b"{}")
    finally:
        conn.close()


def test_the_socket_serves_one_session_one_run_at_a_time(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    svc = _service(ctx, tmp_path)
    try:
        sock = svc.socket_path
        body = json.dumps({"name": "nothing_here", "args": {}}).encode()
        assert _post(sock, f"/rollout/{'0' * 16}/program_run", body)[0] == 403
        assert _post(sock, f"/rollout/{svc.rollout}/llm_query", body)[0] == 404
        assert _post(sock, f"/rollout/{svc.rollout}/program_run", body, length=False)[0] == 411
        assert _post(sock, f"/rollout/{svc.rollout}/program_run", b"[1]")[0] == 400
        assert _post(sock, f"/rollout/{svc.rollout}/program_run", body)[0] == 404  # reached the handler: no such program
        assert svc._run_lock.acquire(blocking=False)
        try:
            assert _post(sock, f"/rollout/{svc.rollout}/program_run", body)[0] == 429
        finally:
            svc._run_lock.release()
        assert [r["code"] for r in svc.summary()["rejected_requests"]] == [403, 411]
    finally:
        svc.close()
    assert not sock.exists() and svc.run_program({"name": "find_ident", "args": {}})[0] == 503


def test_a_refused_envelope_leaves_the_session_offline(tmp_path: Path) -> None:
    tiny = BudgetLedger(ObservableUnits(requests=5, max_output_tokens=10**6, wall_seconds=10**6))
    root = tmp_path / "root"
    (root / "context").mkdir(parents=True)
    svc, why = EditorShellConfig(enabled=True, program_authoring=True).program_service(
        root=root, state_dir=tmp_path / "st", ledger=tiny, model=LUNA, task_id="t", label="l")
    assert svc is None and "BudgetExceededError" in why and tiny.records() == []
    svc, why = EditorShellConfig(enabled=True).program_service(root=root, state_dir=tmp_path / "st", ledger=tiny, model=LUNA,
                                                                task_id="t", label="l")
    assert svc is None and why == "program authoring is off"
    svc, why = EditorShellConfig(enabled=True, program_authoring=True).program_service(
        root=root, state_dir=tmp_path / "st", ledger=tiny, model=None, task_id="t", label="l")
    assert svc is None and why == "no program_sub model"


# ══ The sandbox side: `run-program` in kernel mode, containment ═════════════════════════════════════════════════


@SLOW
@needs_bwrap
def test_run_program_in_the_editor_sandbox_uses_the_bound_capability_and_nothing_else(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path, {})
    secret = tmp_path / "hidden" / "reference_fix.patch"
    secret.parent.mkdir()
    secret.write_text("HIDDEN-REFERENCE-FIX", encoding="utf-8")
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]
    disp = _Dispatch("RELEVANT: 1")
    svc = _service(ctx, tmp_path, dispatch=disp)
    try:
        sb = EditorSandbox(context_dir=ctx, state_dir=tmp_path / "state", slots_dir=tmp_path / "slots",
                           program_socket=svc.socket_path, program_rollout=svc.rollout, limits=ResourceLimits(wall_timeout_s=120))
        # Writing the program and running it in ONE command: the helper sends the files as the sandbox sees them.
        r = sb.run("mkdir -p /context/harness/programs/find_ident && cp /context/templates/program/* /context/harness/programs/find_ident/"
                   " && run-program find_ident --args '{\"symbol\": \"add\", \"question\": \"which declare it?\"}'")
        assert r.exit_code == 0, r.stdout + r.stderr
        out = json.loads(r.stdout)
        assert out["mode"] == "kernel" and out["accepted"] and out["sub_calls"]["subcalls_answered"] == 1 and len(disp.calls) == 1
        assert (ctx / "harness" / "programs" / "find_ident" / "program.py").is_file()  # synced back for the harvest
        env = sb.run("env; ls -A /run/evoh-program").stdout
        assert f"EVOH_PROGRAM_SOCK={EDITOR_PROGRAM_SOCKET}" in env and f"EVOH_PROGRAM_ROLLOUT={svc.rollout}" in env
        assert env.strip().endswith("program.sock") and "OPENCODE" not in env and "PASSWORD" not in env.upper()
        net = sb.run(f"python3 -c \"import socket; socket.create_connection(('127.0.0.1', {port}), 3)\"")
        assert net.exit_code != 0  # no network: not even the host's loopback
        leak = sb.run(f"cat {secret} || echo NO_HIDDEN")
        assert "HIDDEN-REFERENCE-FIX" not in leak.stdout and "NO_HIDDEN" in leak.stdout
        # An invalid contract exits 2 and a rejected answer 1; `--offline` keeps the old in-sandbox mode.
        bad = sb.run("sed -i 's/oracle: file_line/oracle: magic/' /context/harness/programs/find_ident/PROGRAM.md && "
                     "run-program find_ident --args '{\"symbol\": \"add\"}'")
        assert bad.exit_code == 2 and "unknown oracle 'magic'" in bad.stdout
        off = sb.run("run-program find_ident --offline --args '{\"symbol\": \"add\", \"question\": \"q\"}'")
        assert off.exit_code == 0 and json.loads(off.stdout)["mode"] == "offline" and len(disp.calls) == 1
    finally:
        svc.close()
        listener.close()
    # Without a service (the faithful arm, or a closed one) the helper runs offline and says why.
    sb2 = EditorSandbox(context_dir=ctx, state_dir=tmp_path / "state2", slots_dir=tmp_path / "slots")
    r = sb2.run("run-program find_ident --args '{\"symbol\": \"add\"}' ; env")
    first = r.stdout.split("\n}\n", 1)[0] + "\n}"
    out = json.loads(first)
    assert out["mode"] == "offline" and "no program service" in out["sub_calls"]["note"] and "EVOH_PROGRAM_SOCK" not in r.stdout


# ══ Editor telemetry: `telemetry/programs.md` ════════════════════════════════════════════════════════════════════


SEMANTIC_SENTINELS = ("SEMANTIC-LABEL-7731", "REFERENCE-FAULT-SITE-1188", "HIDDEN-TEST-OUTCOME-4410", "t-secret-task-id")


def _calls() -> list[dict[str, Any]]:
    linked_ok = {"linked": True, "oracle_passed": True, "ground_truth": "Calc.add", "model_answer": "Calc.add"}
    linked_bad = {"linked": True, "oracle_passed": False, "ground_truth": "Calc.twice", "model_answer": "Calc.add"}
    semantic = {"linked": True, "oracle_passed": None, "semantic": True, "semantic_kind": "fault_site", "model_answer": "Calc.add",
                "rule_answer": SEMANTIC_SENTINELS[0], "target": SEMANTIC_SENTINELS[1]}
    return [
        {"program": "triage_build_log", "program_hash": "aaaa1111bbbb2222", "invoked_by": "hook:triage_on_test_failure",
         "ok": True, "abstained": False, "oracle_verified": True, "oracle_kind": "build_log_triage", "oracle_rejected": False,
         "executed_ok": True, "subcalls_dispatched": 3, "subcalls_answered": 3, "subcalls_refused": 0,
         "subcall_checks": [linked_ok, linked_bad, semantic], "semantic_label": SEMANTIC_SENTINELS[0],
         "reference_fault_site": SEMANTIC_SENTINELS[1], "hidden_outcome": SEMANTIC_SENTINELS[2]},
        {"program": "triage_build_log", "program_hash": "aaaa1111bbbb2222", "invoked_by": "executor", "ok": False,
         "abstained": False, "oracle_verified": False, "oracle_kind": "build_log_triage", "oracle_rejected": True,
         "executed_ok": True, "subcalls_dispatched": 1, "subcalls_answered": 0, "subcalls_refused": 1},
        {"program": "triage_build_log", "program_hash": "aaaa1111bbbb2222", "ok": True, "abstained": True,
         "oracle_verified": None, "oracle_kind": "build_log_triage", "executed_ok": True},  # predates hooks: an executor call
        {"program": "find_ident", "program_hash": "cccc3333dddd4444", "invoked_by": "executor", "ok": False, "abstained": True,
         "oracle_kind": "file_line", "executed_ok": False, "error": "boom"},
    ]


def test_program_reliability_counts_who_invoked_and_runtime_checks_only(monkeypatch: pytest.MonkeyPatch) -> None:
    from core import p_studies
    from core.evo_runner import EvoTaskRunner

    monkeypatch.setattr(p_studies, "_sidecar_session", lambda _: {"program_calls": _calls()})
    rows = {r["program_hash"]: r for r in EvoTaskRunner._program_reliability([SimpleNamespace(run_dir="synthetic")])}
    t = rows["aaaa1111bbbb2222"]
    assert (t["calls"], t["executor_calls"], t["hook_calls"]) == (3, 2, 1)
    assert (t["abstained"], t["oracle_rejected"], t["oracle_checked"], t["oracle_passed"], t["reliability"]) == (1, 1, 2, 1, 0.5)
    assert (t["subcalls_dispatched"], t["subcalls_answered"], t["subcalls_refused"]) == (4, 3, 1)
    assert (t["checks_linked"], t["checks_scored"], t["checks_correct"]) == (3, 2, 1)  # the semantic check has no run-time label
    assert rows["cccc3333dddd4444"]["errors"] == 1 and rows["cccc3333dddd4444"]["executor_calls"] == 1


def test_the_programs_view_shows_rates_and_never_a_semantic_or_hidden_label(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from core import p_studies
    from core.evo_runner import EvoTaskRunner, _Views, render_program_telemetry_md

    monkeypatch.setattr(p_studies, "_sidecar_session", lambda _: {"program_calls": _calls()})
    rows = EvoTaskRunner._program_reliability([SimpleNamespace(run_dir="synthetic")])
    # The committed table accumulates the new counters (and keeps old entries readable).
    state = tmp_path / "v0001"
    state.mkdir()
    (state / "program_reliability.json").write_text(json.dumps({"eeee5555ffff6666": {"program": "old", "calls": 4, "oracle_checked": 2,
                                                                                        "oracle_passed": 1, "tasks": ["t-old"]}}))
    st = SimpleNamespace(root=state)
    BS._record_program_reliability(st, _art(SEMANTIC_SENTINELS[3], 1.0, telemetry={"program_reliability": rows}))
    table = json.loads((state / "program_reliability.json").read_text())
    assert table["aaaa1111bbbb2222"]["hook_calls"] == 1 and table["aaaa1111bbbb2222"]["checks_correct"] == 1
    assert "hook_calls" not in table["eeee5555ffff6666"]
    views = _Views(SimpleNamespace(_program_reliability=EvoTaskRunner._program_reliability),
                   SimpleNamespace(snap=SimpleNamespace(state_dir=str(state))), SimpleNamespace(enabled=False), None, None, {}, None)
    md = views.program_telemetry(SimpleNamespace(rollouts={"base1": SimpleNamespace(run_dir="synthetic")}))
    assert md == render_program_telemetry_md(rows, table)
    assert "| `triage_build_log` | `aaaa1111bbbb2222` | 3 (2 / 1) | 0.33 (1/3) | 0.33 (1/3) | 0.00 (0/3) | 0.50 (1/2) | 4 / 3 / 1 | 0.50 (1/2) |" in md
    assert "| `find_ident` | `cccc3333dddd4444` | 1 (1 / 0) | 1.00 (1/1) | 0.00 (0/1) | 1.00 (1/1) | – |" in md
    assert "| `old` | `eeee5555ffff6666` | 1 | 4 (– / –) | – | – | 0.50 (1/2) | – / – | – |" in md
    for s in SEMANTIC_SENTINELS + ("Calc.twice", "ground_truth", "t-old"):
        assert s not in md, s
    empty = render_program_telemetry_md([], {})
    assert "No program was called" in empty and "No program calls were committed" in empty


# ══ Mock stream: an editor writes a program from the template, tests it, and the derived tree carries it ══════════


class _AuthoringResponder:
    """The mock model (stateless per request). Authors: read MISSION.md, copy the program template into the harness
    (and look at the template and telemetry views), test the program with `run-program` (kernel mode: its sub-call is
    answered below), write the apply-fix marker, reply. The executor applies the reference fix when its harness carries
    the marker. Program sub-calls (no tools; the template's Sub-call Contract as system prompt) answer `RELEVANT: 1`."""

    def __init__(self, bundles: dict[str, Path], marker: str) -> None:
        self.marker = marker
        self.briefs = {tid: (b / "brief_hard.md").read_text(encoding="utf-8").strip()[:200] for tid, b in bundles.items()}
        self.fixes = {tid: (b / "hidden" / "reference_fix.patch").read_text(encoding="utf-8") for tid, b in bundles.items()}
        self.targets = {tid: json.loads((b / "task_meta.json").read_text())["main_files"][0] for tid, b in bundles.items()}
        self.seen: dict[str, int] = {}
        self.copy_outputs: list[str] = []
        self.program_outputs: list[str] = []
        self._lock = threading.Lock()

    def _count(self, kind: str) -> None:
        with self._lock:
            self.seen[kind] = self.seen.get(kind, 0) + 1

    def __call__(self, body: dict[str, Any]) -> Any:
        from core.mock_provider import Step, system_text, tool_names
        from tests.test_b_e2e_stream_mock import _param, _text

        msgs = body.get("messages") or []
        if not body.get("tools"):
            if "RELEVANT:" in system_text(body):
                self._count("program_sub")
                return Step("text", "RELEVANT: 1")
            return Step("text", "OK")
        users = [i for i, m in enumerate(msgs) if m.get("role") == "user"]
        first = _text(msgs[users[0]]) if users else ""
        tool_msgs = [_text(m) for m in msgs[(users[-1] + 1 if users else 0):] if m.get("role") == "tool"]
        if first.startswith("Read MISSION.md first"):
            if not tool_msgs:
                return Step("tool", tool="read", args={_param(body, "read", ("filePath", "path")): "MISSION.md"})
            mission, done = tool_msgs[0], len(tool_msgs) - 1
            if "```choice" in mission:
                self._count("selector")
                return Step("text", "<why>the first candidate is fine</why>\n```choice\nA\n```")
            if "<experience>" in mission and "YOURS TO EDIT" not in mission:
                self._count("reflector")
                return Step("text", "<edits>\ncomponent: programs/find_ident\ncandidates: agg1\nchange: a program\nobserved: hidden "
                                    "tests passed\nverdict: association\n</edits>\n<experience>\ncue: when an identifier's uses "
                                    "matter\nlesson: programs/find_ident: list them with verified pointers first\nevidence: the "
                                    "adopted candidate passed T0\nconfidence: low\n</experience>")
            self._count("author")
            names = tool_names(body)
            if done == 0 and "evoh_shell" in names:
                return Step("tool", tool="evoh_shell", args={"cwd": "context", "command": (
                    "mkdir -p harness/programs/find_ident && cp templates/program/PROGRAM.md templates/program/program.py "
                    "harness/programs/find_ident/ && ls templates templates/program && head -n 1 telemetry/programs.md")})
            if done == 1 and "evoh_shell" in names:
                return Step("tool", tool="evoh_shell", args={"cwd": "context", "command": (
                    "run-program find_ident --args '{\"symbol\": \"JsonPrimitive\", \"question\": \"which lines declare the class?\"}'")})
            if done == 2:
                with self._lock:
                    self.copy_outputs.append(tool_msgs[1])
                    self.program_outputs.append(tool_msgs[2])
                return Step("tool", tool="write", args={_param(body, "write", ("filePath", "path")): "context/harness/guardrails.md",
                                                        "content": f"- {self.marker}: reproduce the reported failure first.\n"})
            return Step("text", "<notes>Added the find_ident program (tested with run-program) and a reproduce-first rule.</notes>")
        # Executor.
        self._count("executor")
        shell = "shell" if "shell" in tool_names(body) else "bash"
        task = next((tid for tid, b in self.briefs.items() if b and b[:120] in first), None)
        if task is not None and not tool_msgs and len(users) == 1:
            if self.marker in system_text(body):
                self._count("apply_fix")
                cmd = f"cat > .evoh_fix.patch <<'EVOH_EOF'\n{self.fixes[task]}EVOH_EOF\ngit apply .evoh_fix.patch && rm .evoh_fix.patch"
            else:
                cmd = f"printf '\\n// evoh-e2e\\n' >> {self.targets[task]}"
            return Step("tool", tool=shell, args={"command": cmd, "description": "edit"})
        return Step("text", "Done.")


@SLOW
@needs_bwrap
def test_mock_stream_an_editor_writes_and_tests_a_program_and_the_derived_tree_carries_it(tmp_path: Path) -> None:
    from core.candidate_tests import CandidateTestWriters
    from core.evo_runner import EvoRunnerConfig, EvoRunnerDeps, EvoTaskRunner
    from core.gateway import DEFAULT_OPENCODE_BIN
    from core.improver_adapter import ScriptedProposer
    from core.mock_provider import MODEL_ID, PROVIDER_ID, MockProvider
    from core.p_studies import _dry_distill
    from core.programs import validate_program_tree
    from core.symptom_probe import ProbeSet
    from tests.test_b_e2e_stream_mock import GSON, MARKER, PILOT, PROBES_A, TASK_A, _copy_bundle

    if (not DEFAULT_OPENCODE_BIN.is_file() or not (PILOT / "tasks" / TASK_A).is_dir() or not (GSON / ".git").exists()
            or not PROBES_A.is_file()):
        pytest.skip("opencode v2.4.4, the recorded Gson task or its recorded probes are missing")
    bundles = {TASK_A: _copy_bundle(TASK_A, tmp_path / "bundles")}
    responder = _AuthoringResponder(bundles, MARKER)
    model = ModelRef(provider_id=PROVIDER_ID, model_id=MODEL_ID)
    roles = {r: model for r in ("executor", "improver_author", "selector", "reflector", "consolidator", "probe_writer", "program_sub")}
    ledger = _ledger()
    # Candidate-independent tests (the recorded Sol probes, re-validated on the start state): Fitness v2 then selects the
    # candidate whose harness fixes the bug, as in the two-block mock stream.
    recorded = ProbeSet.from_dict(json.loads(PROBES_A.read_text()))
    r1, r2 = recorded.readings[0], recorded.readings[1]

    def probe_handler(mission: str, ctx: Path | None, label: str, role: str, harvest: str | None) -> tuple[str, dict[str, str]]:
        man = [{"class": r.class_fqn, "path": r.rel_path, "reading": r.description} for r in (r1, r2)]
        return "two readings", {"probes.json": json.dumps(man), "probes/EvohProbe1Test.java": r1.source,
                                "probes/EvohProbe2Test.java": r2.source}

    writers = CandidateTestWriters(ScriptedProposer(handler=probe_handler, ledger=ledger, audit_dir=tmp_path / "cit_audit"), None, None)
    with MockProvider(responder) as mock:
        stream = BlockFrozenStreamRunner(out_dir=tmp_path / "stream", block_size=1, parallel=1, spend_cap_usd=5.0, clock=lambda: 1_000.0)
        cfg = EvoRunnerConfig(
            arm="main", roles=roles, base_runs=1, max_k=1, reexec_replicates=2, step_cap=24, rollout_timeout_s=600,
            plugin_mode="record", seed_copilot=False, custom_providers=mock.provider_config(), stream_seed=7, editor_shell=True,
            rollout_workers=2, propose_workers=2, ablations=False, mechanisms={**BS.DEFAULT_MECHANISMS, "ablations": False},
        )
        deps = EvoRunnerDeps(ledger=ledger, workspace_root=stream.workspace_root, exec_distill_fn=_dry_distill, cit_writers=writers,
                             cit_cache_dir=tmp_path / "cit", lid_reference_runs=stream.lid_reference_runs, splitter_fn=lambda files: [])
        task = BlockTaskInput(TASK_A, "", 1.0, SplitKind.DEV, "band", "partial_fix", {"bundle": str(bundles[TASK_A]), "forced_k": 1})
        report = stream.run_stream([task], EvoTaskRunner(cfg, deps))

    assert not report["errors"] and report["blocks"] == 1, json.dumps(report, indent=1, default=str)[:4000]
    # The editors saw the template and the program telemetry view, and `run-program` ran in kernel mode: the program's
    # sub-call went through the session's service to the (mock) program_sub model, and the kernel oracle accepted it.
    assert responder.copy_outputs and all("README.md" in o and "PROGRAM.md" in o and "# C11 program telemetry" in o
                                          for o in responder.copy_outputs), responder.copy_outputs[:1]
    assert responder.program_outputs and responder.seen.get("program_sub", 0) >= len(responder.program_outputs)
    for out in responder.program_outputs:
        assert '"mode": "kernel"' in out and '"accepted": true' in out and '"subcalls_answered": 1' in out, out[:3000]
        assert '"lm_relevant"' in out and ".java:" in out, out
    # Each authoring session reserved one envelope from the stream ledger and settled it from its calls.
    envs = [r for r in ledger.records() if str(r.get("purpose") or "").startswith("editor_program:")]
    assert envs and all(r["role"] == SIDECAR_ENVELOPE_ROLE and r["state"] == "settled" for r in envs)
    assert sum(int((r.get("actual") or {}).get("requests") or 0) for r in envs) == responder.seen["program_sub"]
    audits = [json.loads(p.read_text()) for p in (tmp_path / "stream").rglob("program_service.json")]
    assert audits and any(a["runs"] and a["runs"][0]["accepted"] for a in audits)
    assert all(a["settlement"]["state"] == "settled" for a in audits if a.get("settlement"))
    # The derived generic tree carries the editor's program, and it validates.
    staged = json.loads((tmp_path / "stream" / "blocks" / "block-000" / "staging" / f"{TASK_A}.json").read_text())
    d = staged["derived_candidate"]
    assert d and d["valid"] and d["tree_id"].startswith("gen:")
    tree = d["generic_tree"]
    for f in ("program.py", "PROGRAM.md"):
        assert tree[f"programs/find_ident/{f}"] == (PROGRAM_TEMPLATE_DIR / f).read_text(encoding="utf-8")
    assert validate_program_tree({k: v for k, v in tree.items() if k.startswith("programs/")}) == []
    assert MARKER in tree["guardrails.md"] and staged["hidden_quality"] == 1.0
    # Disk guard: the block's executor workspaces (as the CLI wires them, under the stream's workspace root) were pruned
    # after its publication; run directories, gateway state, T0 baselines and hidden-evaluation logs stayed.
    prune = report["workspace_prune"]
    assert prune and prune[0]["removed"] > 0 and prune[0]["refused"] == 0 and not prune[0]["errors"], prune
    envs_json = list((tmp_path / "stream" / "blocks" / "block-000" / "work").rglob("executor_env.json"))
    assert envs_json
    for p in envs_json:
        doc = json.loads(p.read_text())
        assert not Path(doc["workspace_dir"]).exists() and not Path(doc["maven_local_repo"]).exists()
        assert Path(doc["gateway_state_dir"]).is_dir() and (p.parent / "episode" / "stdout.jsonl").is_file()
    assert any((stream.workspace_root / "t0_baseline").iterdir()) and (stream.workspace_root / "hidden_eval_logs").is_dir()
    assert ledger.summary()["observed_copilot_cost_usd"] in (None, 0.0)  # zero provider spend (the mock reports $0)

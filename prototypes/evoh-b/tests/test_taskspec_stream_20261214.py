"""Generic TaskSpec ("command") tasks in the stream (work package S2, 2026-12-14).

A user-authored `task.json` bundle (schema `evoh.task/v1`): schema and split enforcement, the content digest, the
sandboxed `CommandTaskAssessor` and its score modes, the launcher seam (Maven bundles unchanged), a fake-launcher stream
over a command task and a mixed Maven + command stream (profiles, not-applicable mechanisms, promotion routing),
discovery of VEK bundles without their tools, `evoh task new` / `evoh task validate`, C10 `command` checks, the diff
change model and the editor shell's check commands. Zero spend: no provider is called; checks and acceptance commands
run in the kernel sandbox (Bubblewrap) and are skipped where it is unavailable.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
import json
import os
from pathlib import Path
import shutil
import subprocess
import threading
from typing import Any, Callable, Mapping

import pytest

from core.block_stream import BlockFrozenStreamRunner, BlockTaskInput, task_content_digest
from core.c10_checks import C10Policy, RequiredCheck, evaluate_finish_from_trace, validate_c10_policy
from core.change_model import build_change_model
from core.cli import main as evoh_cli_main
from core.config import load_config
from core.evo_runner import EvoRunnerConfig, EvoRunnerDeps, EvoTaskRunner, UnsupportedTaskType, graded_outcome
from core.evoh_b_cli import discover_stream_tasks, stream_profile_kwargs
from core.lang_profiles import load_profile
from core.ledger import BudgetLedger, ObservableUnits
from core.p_assign import SplitRoutingError
from core import prompts_v2 as P
from core.records import SignalStatus, SplitKind
from core.signals import snapshot_text_files
from core.substrate_v2 import Install, RunView
from core.task_adapters import SpecLaunchAdapter, classify_bundle, load_task_adapter, repo_command
from core.task_cli import TaskCreationError, create_command_task, validate_command_task
from core.task_spec import (
    COMMAND_TASK_SCHEMA,
    CommandRun,
    CommandTaskAssessor,
    CommandTaskError,
    check_solver_view,
    command_task_digest,
    export_solver_workspace,
    load_command_task,
    read_command_task,
    score_acceptance,
)
from core.user_manifest import add_dev_tasks, init_user_manifest

from tests.support.synthetic_manifest import write_synthetic_manifest

needs_bwrap = pytest.mark.skipif(shutil.which("bwrap") is None, reason="the kernel sandbox needs bwrap")

CALC = """def add(a, b):
    return a + b


def mul(a, b):
    # bug: the sign is lost when one factor is negative
    if a < 0 or b < 0:
        return abs(a * b)
    return a * b
"""
CALC_FIXED = """def add(a, b):
    return a + b


fix = True  # signs follow plain multiplication


def mul(a, b):
    return a * b
"""
PUBLIC_TEST = """import unittest

from calc import add


class AddTest(unittest.TestCase):
    def test_add(self):
        self.assertEqual(add(2, 3), 5)
"""
HIDDEN_TEST = """import unittest

from calc import mul


class MulHiddenTest(unittest.TestCase):
    def test_positive(self):
        self.assertEqual(mul(2, 3), 6)

    def test_negative(self):
        self.assertEqual(mul(-2, 3), -6)
"""
PUBLIC_CHECK = "python3 -m unittest discover -s tests -t ."
ACCEPT = "python3 -m unittest tests.test_mul_hidden"


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def make_bundle(root: Path, task_id: str = "calc-sign", *, doc: Mapping[str, Any] | None = None, calc: str = CALC) -> Path:
    """A command bundle written by hand: brief, start state with a public test, a hidden test under `hidden/`."""
    b = root / task_id
    _write(b / "workspace" / "calc.py", calc)
    _write(b / "workspace" / "tests" / "__init__.py", "")
    _write(b / "workspace" / "tests" / "test_add.py", PUBLIC_TEST)
    _write(b / "hidden" / "tests" / "__init__.py", "")  # same bytes as the public one: no leak signature
    _write(b / "hidden" / "tests" / "test_mul_hidden.py", HIDDEN_TEST)
    _write(b / "brief.md", "mul() returns the wrong sign when one factor is negative. Fix it.\n")
    base = {
        "schema": COMMAND_TASK_SCHEMA, "task_id": task_id, "repository": "calc", "task_type": "command", "brief": "brief.md",
        "checks": [{"name": "unit", "command": PUBLIC_CHECK, "timeout_s": 120, "mandatory": True}],
        "acceptance": {"command": ACCEPT, "files": "hidden/", "timeout_s": 120, "score": "exit_code"},
        "task_time": "2026-01-02T03:04:05Z", "band": "easy",
    }
    _write(b / "task.json", json.dumps({**base, **dict(doc or {})}, indent=1))
    return b


def _manifest(tmp: Path, bundles: list[Path]) -> Path:
    m = init_user_manifest(tmp / "manifest.json")
    add_dev_tasks(m, bundles)
    return m


# ── schema, split and digest ─────────────────────────────────────────────────────────────────


def test_schema_loading_and_split_routing(tmp_path: Path) -> None:
    b = make_bundle(tmp_path / "tasks")
    doc = read_command_task(b)
    assert [c.name for c in doc["checks"]] == ["unit"] and doc["acceptance"].mode == ("exit_code", "")
    # Routed by the manifests BEFORE the bundle is read: an unlisted bundle is refused.
    other = write_synthetic_manifest(tmp_path / "m-other.json", ["something-else"])
    with pytest.raises(SplitRoutingError, match="not in the split manifests"):
        load_command_task(b, manifest_paths=[other])
    spec = load_command_task(b, manifest_paths=[_manifest(tmp_path, [b])])
    assert spec.task_type == "command" and spec.split == SplitKind.DEV and spec.group_id.startswith("grp-")
    assert spec.public.public_check_cmd == (PUBLIC_CHECK,) and spec.band == "easy"
    assert spec.hidden is not None and spec.hidden.extra["acceptance"]["command"] == ACCEPT
    # The acceptance never reaches the solver view of the spec.
    assert "acceptance" not in json.dumps(dict(spec.solver_view().metadata))

    def bad(doc: Mapping[str, Any], match: str, tid: str = "bad") -> None:
        bb = make_bundle(tmp_path / "bad", tid, doc=doc)
        with pytest.raises(CommandTaskError, match=match):
            read_command_task(bb)
        shutil.rmtree(bb)

    bad({"extra_key": 1}, "unknown")
    bad({"task_id": "renamed"}, "records task id")
    bad({"acceptance": {"command": ACCEPT, "score": "pass_at_k"}}, "unknown score mode")
    bad({"acceptance": {"command": ACCEPT, "score": "regex_fraction:(\\d+)"}}, "two groups")
    bad({"acceptance": {"command": ACCEPT, "files": "workspace/tests"}}, "outside the start state")
    bad({"acceptance": {"command": ACCEPT, "files": "../x"}}, "relative path inside the bundle")
    bad({"checks": [{"name": "a", "command": "x"}, {"name": "a", "command": "y"}]}, "unique slug")
    bad({"task_type": "maven"}, "task_type must be")


def test_hidden_files_are_never_exported_and_leaks_are_caught(tmp_path: Path) -> None:
    b = make_bundle(tmp_path / "tasks")
    _write(b / "workspace" / "reference" / "notes.md", "a directory a user repository may well have\n")
    spec = load_command_task(b, group_id="", split=SplitKind.DEV)
    out = export_solver_workspace(spec, tmp_path / "view")
    assert sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file()) == [
        "calc.py", "reference/notes.md", "tests/__init__.py", "tests/test_add.py"]
    # The empty hidden __init__.py has the bytes of a public file: it is no leak signature.
    assert all(p.name != "__init__.py" for p in spec.hidden.private_files)
    planted = tmp_path / "planted"
    shutil.copytree(out, planted)
    _write(planted / "docs" / "renamed.txt", HIDDEN_TEST)
    assert any("private file" in v for v in check_solver_view(spec, planted))
    # A start state that carries hidden bytes is refused at export.
    _write(b / "workspace" / "copy_of_hidden.py", HIDDEN_TEST)
    leaky = load_command_task(b, group_id="", split=SplitKind.DEV)
    with pytest.raises(RuntimeError, match="public/hidden separation violated"):
        export_solver_workspace(leaky, tmp_path / "view2")


def test_content_digest_covers_task_brief_workspace_hidden_and_assessor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import core.task_spec as TS

    b = make_bundle(tmp_path / "tasks")
    d0 = command_task_digest(b)
    assert d0 == command_task_digest(b) == task_content_digest(b)  # the stream binds this digest
    _write(b / "workspace" / "__pycache__" / "x.pyc", "cache")  # run-time noise is not content
    assert command_task_digest(b) == d0
    for rel, text in (("hidden/tests/test_mul_hidden.py", HIDDEN_TEST + "\n"), ("brief.md", "other brief\n"),
                      ("workspace/calc.py", CALC + "\n")):
        old = (b / rel).read_text()
        (b / rel).write_text(text)
        assert command_task_digest(b) != d0, rel
        (b / rel).write_text(old)
    assert command_task_digest(b) == d0
    doc = json.loads((b / "task.json").read_text())
    (b / "task.json").write_text(json.dumps({**doc, "band": "hard"}))
    assert command_task_digest(b) != d0
    (b / "task.json").write_text(json.dumps(doc, indent=1))
    monkeypatch.setattr(TS, "COMMAND_ASSESSOR_VERSION", "evoh.command-assessor/v3")
    assert command_task_digest(b) != d0


# ── assessor and scoring ─────────────────────────────────────────────────────────────────────


def _run(exit_code: int = 0, output: str = "", *, timed_out: bool = False, infra: bool = False) -> CommandRun:
    return CommandRun("acceptance", "cmd", exit_code, timed_out, 0.1, output, infra)


def test_score_modes_and_infrastructure_is_never_zero(tmp_path: Path) -> None:
    assert score_acceptance("exit_code", _run(0), tmp_path)["score"] == 1.0
    assert score_acceptance("exit_code", _run(1), tmp_path)["score"] == 0.0
    assert score_acceptance("exit_code", _run(124, timed_out=True), tmp_path)["score"] == 0.0
    infra = score_acceptance("exit_code", _run(127, infra=True), tmp_path)
    assert infra["score"] is None and "infrastructure" in infra["reason"]
    rx = "regex_fraction:passed (\\d+) of (\\d+)"
    assert score_acceptance(rx, _run(1, "passed 1 of 4\npassed 3 of 4\n"), tmp_path)["score"] == 0.75  # the last match
    assert score_acceptance(rx, _run(0, "no summary"), tmp_path)["score"] is None  # misconfigured, not the candidate's
    assert score_acceptance(rx, _run(2, "crash"), tmp_path)["score"] == 0.0
    _write(tmp_path / "reports" / "a.xml", '<testsuite tests="4" failures="1" errors="0" skipped="1"/>')
    _write(tmp_path / "reports" / "b.xml", '<testsuites><testsuite tests="2" failures="0" errors="0"/></testsuites>')
    j = score_acceptance("junit_xml:reports/*.xml", _run(1), tmp_path)
    assert (j["score"], j["passed"], j["total"]) == (0.8, 4, 5)
    assert score_acceptance("junit_xml:none/*.xml", _run(0), tmp_path)["score"] is None
    assert score_acceptance("junit_xml:none/*.xml", _run(1), tmp_path)["score"] == 0.0
    os.symlink("/etc/hostname", tmp_path / "reports" / "c.xml")  # a planted link is never read
    assert score_acceptance("junit_xml:reports/*.xml", _run(1), tmp_path)["total"] == 5


@needs_bwrap
def test_command_assessor_public_checks_and_hidden_acceptance(tmp_path: Path) -> None:
    b = make_bundle(tmp_path / "tasks", doc={"checks": [
        {"name": "unit", "command": PUBLIC_CHECK, "mandatory": True},
        {"name": "lint", "command": "false", "mandatory": False},
        {"name": "gone", "command": "no-such-tool-xyz --check", "mandatory": False}]})
    spec = load_command_task(b, group_id="", split=SplitKind.DEV)
    a = CommandTaskAssessor(profile=load_profile("generic"))
    pub = a.assess_public(spec, spec.public.workspace_dir)
    checks = {c["name"]: c for c in pub.details["checks"]}
    assert pub.status == SignalStatus.PASSED and checks["unit"]["status"] == "passed"  # advisory failures never gate
    assert checks["lint"]["status"] == "failed" and checks["gone"]["status"] == "inconclusive" and checks["gone"]["infrastructure"]
    start = a.assess_hidden(spec, spec.public.workspace_dir)
    assert (start.verdict, start.details["score"], start.details["overlaid_files"]) == ("semantic_failure", 0.0, 2)
    fixed = tmp_path / "fixed"
    shutil.copytree(spec.public.workspace_dir, fixed)
    (fixed / "calc.py").write_text(CALC_FIXED)
    assert a.assess_hidden(spec, fixed).details["score"] == 1.0
    # Grading never writes through a link the candidate planted where hidden files go.
    outside = tmp_path / "outside"
    outside.mkdir()
    shutil.rmtree(fixed / "tests")
    os.symlink(outside, fixed / "tests")
    a.assess_hidden(spec, fixed)
    assert list(outside.iterdir()) == []
    # Mandatory failures gate; a mandatory check that cannot run is inconclusive, never a pass.
    spec2 = load_command_task(make_bundle(tmp_path / "t2", doc={"checks": [{"name": "m", "command": "no-such-tool-xyz"}]}),
                              group_id="", split=SplitKind.DEV)
    assert a.assess_public(spec2, spec2.public.workspace_dir).status == SignalStatus.INCONCLUSIVE
    spec3 = load_command_task(make_bundle(tmp_path / "t3", doc={"acceptance": {"command": "exit 3", "score": "exit_code"},
                                                                 "checks": [{"name": "m", "command": "exit 1"}]}),
                              group_id="", split=SplitKind.DEV)
    assert a.assess_public(spec3, spec3.public.workspace_dir).status == SignalStatus.FAILED
    gone = load_command_task(make_bundle(tmp_path / "t4", doc={"acceptance": {"command": "no-such-grader-xyz"}}),
                             group_id="", split=SplitKind.DEV)
    res = a.assess_hidden(gone, gone.public.workspace_dir)
    assert res.status == SignalStatus.INCONCLUSIVE and res.details["score"] is None
    slow_acc = load_command_task(make_bundle(tmp_path / "t5", doc={"acceptance": {"command": "sleep 20", "timeout_s": 1}}),
                                 group_id="", split=SplitKind.DEV)
    assert a.assess_hidden(slow_acc, slow_acc.public.workspace_dir).verdict == "timeout"


# ── launcher seam ────────────────────────────────────────────────────────────────────────────


def _task_input(bundle: Path, kind: str = "command", **payload: Any) -> BlockTaskInput:
    return BlockTaskInput(bundle.name, "", 1.0, SplitKind.DEV, "band", "unknown", {"bundle": str(bundle), **payload}, kind)


def test_launcher_seam_maven_bundles_keep_the_maven_path(tmp_path: Path) -> None:
    from tests.test_b_design_conformance import MODEL, PILOT_TASKS, TASK_A, _bundle

    if not (PILOT_TASKS / TASK_A).is_dir():
        pytest.skip("recorded Gson task bundles missing")
    from core.evo_runner import fix_patch_text
    from core.launcher import JavaOpencodeLauncher
    from core.tasks import JavaToolchain, PreparedJavaTask

    mb = _bundle(TASK_A, tmp_path / "b")
    ad = load_task_adapter(_task_input(mb, "maven"))
    task = PreparedJavaTask.load(mb)
    assert ad.java and ad.launch is None and ad.task == task and ad.profile.name == "java-maven"
    assert ad.brief("hard") == Path(task.brief_hard_path).read_text() and ad.c10_task_kind == "maven"
    assert ad.env_hashes() == {"jdk": "21"} and ad.registry_fields() == {} and ad.not_applicable() == {}
    assert ad.editor_shell_kwargs() == {"maven_module": task.maven_module} and ad.change_model_kind == "java"
    assert ad.fix_patch("+ignored") == (fix_patch_text(task), "reference_fix") and ad.applicable_features is None
    with pytest.raises(UnsupportedTaskType, match="recorded as task type"):
        load_task_adapter(_task_input(mb, "command"))
    tc = JavaToolchain(java_home=Path("/opt/jdk21"), mvn_bin=Path("/opt/maven/bin/mvn"), m2_repo=Path("/opt/m2"))
    ledger = BudgetLedger(ObservableUnits(requests=10, max_output_tokens=10, wall_seconds=10))
    mvn = JavaOpencodeLauncher(task=task, task_brief="b", model=MODEL, ledger=ledger, toolchain=tc)
    env = mvn.executor_env(tmp_path / "m2")
    assert env["MAVEN_ARGS"] == tc.executor_maven_args(tmp_path / "m2") and env["JAVA_HOME"] == "/opt/jdk21"
    cmd = load_task_adapter(_task_input(make_bundle(tmp_path / "tasks")))
    seam = replace(mvn, task=cmd.task, adapter=cmd.launch)
    assert set(seam.executor_env(tmp_path / "m2")) == {"TMPDIR"}  # no Maven environment for a generic task
    assert cmd.change_model_kind == "diff" and not cmd.java and cmd.c10_task_kind == "command"


# ── fake-launcher streams ────────────────────────────────────────────────────────────────────


@dataclass
class FakeCommandLauncher:
    """A launcher without OpenCode for command tasks: the run 'fixes' calc.py when the harness carries the marker; T0
    and the hidden acceptance are the real seam (`SpecLaunchAdapter`, sandboxed)."""

    task: Any
    arm: str
    settings_fn: Callable[[Path, Install], Mapping[str, Any]] | None
    c10: bool
    features: bool
    workspace_root: Path
    step_cap: int = 128
    wall_timeout_s: int | None = 1500
    max_attempts_on_non_delivery: int = 1
    signals_by_run: dict[str, tuple] = field(default_factory=dict)
    traces_by_run: dict[str, Any] = field(default_factory=dict)
    hidden_signals_by_run: dict[str, Any] = field(default_factory=dict)
    workspaces_by_run: dict[str, Path] = field(default_factory=dict)
    adapter: Any = None
    lock: threading.Lock = field(default_factory=threading.Lock)

    def __post_init__(self) -> None:
        self.adapter = load_task_adapter(_task_input(Path(self.task.bundle_dir))).launch

    def baseline_cache(self) -> Path:
        return Path(self.workspace_root) / "t0_baseline"

    def ensure_baseline(self) -> Any:
        return self.adapter.ensure_baseline(self)

    def for_code_faithful_arm(self, limits: Mapping[str, Any]) -> "FakeCommandLauncher":
        return self

    def __call__(self, task_ref: str, install: Install, run_id: str, run_dir: Path, timeout: int, round_index: int | None = None) -> RunView:
        from tests.test_b_design_conformance import MARKER

        run_dir.mkdir(parents=True, exist_ok=True)
        settings = dict(self.settings_fn(run_dir, install)) if self.settings_fn is not None else {}
        ws = Path(self.workspace_root) / "runs" / run_id
        shutil.copytree(self.task.workspace_dir, ws)
        fixed = any(MARKER in body for body in install.tree.values())
        diff = ""
        if fixed:
            (ws / "calc.py").write_text(CALC_FIXED)
            diff = "diff --git a/calc.py b/calc.py\n--- a/calc.py\n+++ b/calc.py\n@@ -2,8 +2,7 @@\n+fix = True  # signs\n-    if a < 0:\n"
        a = self.adapter.assess(self, ws, run_id=run_id, run_dir=run_dir, baseline_files=snapshot_text_files(self.task.workspace_dir),
                                candidate_files=snapshot_text_files(ws))
        hid = self.adapter.evaluate_hidden(self, ws, run_id=run_id, split=SplitKind.DEV, log_dir=Path(self.workspace_root) / "hidden")
        with self.lock:
            self.signals_by_run[run_id] = a.signals
            self.hidden_signals_by_run[run_id] = hid
            self.workspaces_by_run[run_id] = ws
        (run_dir / "deliverable.diff").write_text(diff or "(no code diff produced)\n")
        traj = run_dir / "trajectory.md"
        traj.write_text(f"# {run_id}\n<ev:{run_id}:1:aa> ACTION shell {PUBLIC_CHECK}\n", encoding="utf-8")
        return RunView(label=run_id, run_id=run_id, run_dir=run_dir, ok=True, delivered=bool(diff), harness_fingerprint=install.fingerprint,
                       deliverable_text=diff or "(no code diff produced)", cost_usd=0.0, t0_mandatory_passed=a.mandatory_passed,
                       t0_checks_md=a.checks_md, trajectory_path=traj, start_source_fingerprint=self.task.start_source_fingerprint,
                       workspace_dir=ws, changed_files=a.changed_files, round_index=round_index, executor_settings=settings)


class MissionImprover:
    """The design-conformance scripted improver, recording every mission per task."""

    def __init__(self) -> None:
        from tests.test_b_design_conformance import ScriptedImprover

        self.inner = ScriptedImprover()
        self.missions: dict[str, list[str]] = {}
        self.lock = threading.Lock()

    def call(self, mission: str, context_dir: Path | None, label: str, **kw: Any) -> Any:
        with self.lock:
            self.missions.setdefault(str(kw.get("task_id")), []).append(mission)
        return self.inner.call(mission, context_dir, label, **kw)


def _mixed_runner(tmp_path: Path, stream: BlockFrozenStreamRunner, improver: MissionImprover) -> EvoTaskRunner:
    from tests.test_b_design_conformance import ROLES, FakeLauncher

    def factory(**kw: Any) -> Any:
        if (Path(kw["task"].bundle_dir) / "task_meta.json").is_file():
            return FakeLauncher(**kw)
        return FakeCommandLauncher(**kw)

    cfg = EvoRunnerConfig(arm="main", roles=ROLES, base_runs=1, max_k=1, reexec_replicates=2, editor_shell=False,
                          rollout_workers=1, propose_workers=1, purchases=())
    deps = EvoRunnerDeps(ledger=BudgetLedger(ObservableUnits(requests=10**6, max_output_tokens=10**10, wall_seconds=10**9)),
                         workspace_root=tmp_path / "ws", launcher_factory=factory,
                         proposer_factory=lambda task, audit, prefix, roles: improver,
                         lid_reference_runs=stream.lid_reference_runs, splitter_fn=lambda files: [])
    return EvoTaskRunner(cfg, deps)


@needs_bwrap
def test_fake_launcher_stream_over_a_command_task(tmp_path: Path) -> None:
    root = tmp_path / "tasks"
    b = make_bundle(root)
    manifest = _manifest(tmp_path, [b])
    supply = discover_stream_tasks([root], [manifest])
    assert [(t.task_id, t.task_type, t.band) for t in supply.tasks] == [(b.name, "command", "easy")]
    tasks = [replace(t, payload={**dict(t.payload), "forced_k": 1}) for t in supply.tasks]
    out = tmp_path / "stream"
    stream = BlockFrozenStreamRunner(out_dir=out, manifest_paths=[manifest], task_roots=[root], block_size=1, parallel=1,
                                     clock=lambda: 1_000.0, **stream_profile_kwargs(out, supply, tasks))
    improver = MissionImprover()
    report = stream.run_stream(tasks, _mixed_runner(tmp_path, stream, improver))
    assert not report["errors"] and report["blocks"] == 1, report
    d = json.loads((out / "stream.json").read_text())
    rec = d["blocks"][0]["tasks"][0]
    assert rec["task_type"] == "command" and rec["profile"] == "generic" and rec["content_digest"] == command_task_digest(b)
    assert d["identity"]["exec_scope"] == "evoh/exec/python" and d["identity"]["improver_scope"] == "evoh/improve/generic"
    a = json.loads((out / "blocks" / "block-000" / "staging" / f"{b.name}.json").read_text())
    assert a["t0_passed"] and a["base_run_outcomes"] == [0.0] and a["hidden_quality"] == 1.0  # the fixed agg run
    assert a["measured_failure_class"] == "passed" and a["telemetry"]["selected_label"] == "agg1"
    tel = a["telemetry"]
    assert tel["task_adapter"]["kind"] == "command" and tel["task_adapter"]["profile"] == "generic"
    assert tel["candidate_independent_tests"].startswith("not_applicable") and tel["suite"] is None
    assert set(tel["not_applicable"]) >= {"candidate_independent_tests", "java_change_model", "editor_run_probes", "maven_t1_features"}
    assert tel["fix_identifier_source"] == "selected_diff"  # no reference fix: the screen runs on the diff only
    assert all(r["metadata"]["task_kind"] == "command" for r in a["registry_entries"])
    missions = improver.missions[b.name]
    assert missions and not any("JAVA PROJECT LENS" in m for m in missions) and any("REPOSITORY LENS" in m for m in missions)
    # A changed bundle is refused under the same id (content digest).
    (b / "workspace" / "calc.py").write_text(CALC + "# edited\n")
    assert command_task_digest(b) != rec["content_digest"]
    changed = replace(tasks[0], payload={**dict(tasks[0].payload), "content_digest": rec["content_digest"]})
    with pytest.raises(Exception, match="contents changed"):
        _mixed_runner(tmp_path, stream, improver)(changed, stream.take_block_snapshot(1, "block-001"), tmp_path / "stage")


@needs_bwrap
def test_mixed_maven_and_command_stream_with_promotion_routing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from core.experience_bank import ManagedExperienceBank
    from tests.test_b_design_conformance import PILOT_TASKS, TASK_A, _bundle

    if not (PILOT_TASKS / TASK_A).is_dir():
        pytest.skip("recorded Gson task bundles missing")
    root = tmp_path / "tasks"
    mb = _bundle(TASK_A, root)
    cb = make_bundle(root, doc={"task_time": "2030-01-01T00:00:00Z"})  # after the Gson task
    manifest = _manifest(tmp_path, [mb, cb])
    supply = discover_stream_tasks([root], [manifest])
    assert [(t.task_id, t.task_type) for t in supply.tasks] == [(TASK_A, "maven"), (cb.name, "command")]
    assert "profile" not in supply.tasks[0].payload and supply.tasks[1].payload["profile"] == "generic"
    tasks = [replace(t, payload={**dict(t.payload), "forced_k": 1}) for t in supply.tasks]
    captured: list[dict[str, Any]] = []
    monkeypatch.setattr(ManagedExperienceBank, "find_promotion_candidates", lambda self, **kw: ["promo"])
    monkeypatch.setattr(ManagedExperienceBank, "promote_to_improver_library",
                        lambda self, promos, **kw: captured.append(kw) or {"promoted": []})
    out = tmp_path / "stream"
    kw = stream_profile_kwargs(out, supply, tasks)
    assert kw["profile"].name == "generic"  # a mixed-language stream
    stream = BlockFrozenStreamRunner(out_dir=out, manifest_paths=[manifest], task_roots=[root], block_size=1, parallel=1,
                                     clock=lambda: 1_000.0, repository=None, **kw)
    improver = MissionImprover()
    report = stream.run_stream(tasks, _mixed_runner(tmp_path, stream, improver))
    assert not report["errors"] and report["blocks"] == 2, report
    d = json.loads((out / "stream.json").read_text())
    recs = {t["task_id"]: t for blk in d["blocks"] for t in blk["tasks"]}
    assert "profile" not in recs[TASK_A] and recs[cb.name]["profile"] == "generic"  # Maven records unchanged
    a_mvn = json.loads((out / "blocks" / "block-000" / "staging" / f"{TASK_A}.json").read_text())
    a_cmd = json.loads((out / "blocks" / "block-001" / "staging" / f"{cb.name}.json").read_text())
    assert a_mvn["task_type"] == "maven" and a_mvn["telemetry"]["not_applicable"] == {} and a_mvn["hidden_quality"] == 1.0
    assert a_cmd["task_type"] == "command" and a_cmd["hidden_quality"] == 1.0 and a_cmd["t0_passed"]
    assert any("JAVA PROJECT LENS" in m for m in improver.missions[TASK_A])
    assert not any("JAVA PROJECT LENS" in m for m in improver.missions[cb.name])
    # Promotion in a mixed-repository stream routes each lesson by its supporting tasks' repositories.
    assert len(captured) == 2 and captured[-1]["improver_scope"] == "evoh/improve/generic"
    assert {TASK_A: "gson", cb.name: "calc"}.items() <= captured[-1]["repository_of"].items()
    assert stream.task_repositories()[cb.name] == "calc"


def test_graded_outcome_unknown_when_a_command_task_t0_cannot_run() -> None:
    from core.records import EvidenceClass, SignalRecord, SignalTag

    sig = SignalRecord("s", "r", "hidden_acceptance", "p", "1", "", "", "", "", "", SignalStatus.PASSED, SignalTag.HARNESS_ADDED,
                       EvidenceClass.D, findings=({"f2p_total": 2, "f2p_passed": 1, "p2p_regressions": []},))

    class L:
        adapter = object()
        hidden_signals_by_run = {"r": sig}

    rv = RunView("r", "r", Path("."), True, True, "f", t0_mandatory_passed=None)
    assert graded_outcome(L(), rv) is None  # T0 could not run: unknown, never 0
    assert graded_outcome(L(), replace(rv, t0_mandatory_passed=True)) == 0.5
    assert graded_outcome(L(), replace(rv, t0_mandatory_passed=False)) == 0.0
    L.adapter = None  # Maven launchers keep the T0 gate as it was
    assert graded_outcome(L(), rv) == 0.0


# ── discovery of TaskSpec kinds ──────────────────────────────────────────────────────────────


def _vek_bundle(root: Path, tid: str = "vek-t01-statekernel") -> Path:
    b = root / tid
    _write(b / "public" / "TASK.md", "implement the kernel\n")
    _write(b / "task.json", json.dumps({"schema": "evoh-b.vek_bundle/v1", "task_id": tid, "kind": "T01", "group_id": "g-vek",
                                        "split": "DEV", "editable": ["src/StateKernel.java"], "public_dir": "public",
                                        "evaluator_dir": "../evaluator", "reference_sha256": "0" * 64}))
    return b


def test_discovery_skips_vek_tasks_without_their_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for env in ("OPENJML_HOME", "EVOH_VEK_M2_REPO"):
        monkeypatch.delenv(env, raising=False)
    root = tmp_path / "tasks"
    vb = _vek_bundle(root)
    cb = make_bundle(root)
    (root / "not-a-task").mkdir()
    (root / "not-a-task" / "task.json").write_text("{}")
    manifest = write_synthetic_manifest(tmp_path / "m.json", [vb.name, cb.name, "not-a-task"])
    jdk = tmp_path / "jdk"
    _write(jdk / "bin" / "javac", "")
    bare = _write(tmp_path / "bare.toml", f'[toolchain]\njava_home = "{jdk}"\n')
    supply = discover_stream_tasks([root], [manifest], config=load_config(bare, isolated=True))
    skipped = {s["task_id"]: s for s in supply.skipped}
    assert skipped[vb.name]["reason"] == "tool-unavailable" and "openjml_home" in skipped[vb.name]["detail"]
    assert skipped["not-a-task"]["reason"] == "unsupported-kind"
    assert [t.task_id for t in supply.tasks] == [cb.name]
    with pytest.raises(UnsupportedTaskType, match="tool-unavailable"):
        load_task_adapter(_task_input(vb, "vek_openjml"), tools={"java_home": jdk})
    # Configured tools make the VEK bundle a runnable task (routed like the rest).
    oj, m2 = tmp_path / "openjml", tmp_path / "vek-m2"
    _write(oj / "openjml", "")
    m2.mkdir()
    full = _write(tmp_path / "full.toml", f'[toolchain]\njava_home = "{jdk}"\nopenjml_home = "{oj}"\nvek_m2_repo = "{m2}"\n')
    supply = discover_stream_tasks([root], [manifest], config=load_config(full, isolated=True))
    assert {t.task_id: t.task_type for t in supply.tasks} == {vb.name: "vek_openjml", cb.name: "command"}
    assert classify_bundle(vb, tools={}).skip_reason == "tool-unavailable"
    # An invalid command bundle is reported, never run.
    _write(root / "broken" / "task.json", json.dumps({"schema": COMMAND_TASK_SCHEMA, "task_id": "broken"}))
    m2f = write_synthetic_manifest(tmp_path / "m2.json", ["broken"])
    sup = discover_stream_tasks([root], [m2f], only=["broken"], config=load_config(full, isolated=True))
    assert sup.skipped[0]["reason"] == "invalid-task" and "missing" in sup.skipped[0]["detail"]


# ── `evoh task new` / `evoh task validate` ───────────────────────────────────────────────────


def _git_repo(path: Path) -> Path:
    _write(path / "calc.py", CALC)
    _write(path / "tests" / "__init__.py", "")
    _write(path / "tests" / "test_add.py", PUBLIC_TEST)
    _write(path / "build" / "out.txt", "build output\n")
    env = {"PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1", "HOME": str(path)}
    for cmd in (["init", "-q"], ["add", "calc.py", "tests"],
                ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "start"]):
        subprocess.run(["git", "-C", str(path), *cmd], check=True, capture_output=True, env=env)
    return path


@needs_bwrap
def test_task_new_and_validate_on_a_local_git_repo(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo = _git_repo(tmp_path / "repo")
    hidden = tmp_path / "hidden-tests"
    _write(hidden / "tests" / "test_mul_hidden.py", HIDDEN_TEST)
    (repo / "calc.py").write_text(CALC_FIXED)  # an uncommitted change: the start state is the commit
    out, man = tmp_path / "tasks", tmp_path / "tasks" / "manifest.json"
    argv = ["task", "new", "--repo", str(repo), "--brief-text", "Fix the sign of mul().", "--check", PUBLIC_CHECK,
            "--accept", ACCEPT, "--hidden", str(hidden), "--out", str(out), "--manifest", str(man), "--isolated-config"]
    assert evoh_cli_main(argv) == 0
    made = json.loads(capsys.readouterr().out)
    b = Path(made["bundle"])
    assert made["workspace_from"]["kind"] == "git" and made["workspace_from"]["working_tree_changes_ignored"]
    assert (b / "workspace" / "calc.py").read_text() == CALC and not (b / "workspace" / "build").exists()
    assert (b / "hidden" / "tests" / "test_mul_hidden.py").is_file() and made["manifest"]["added"] == [b.name]
    assert json.loads(man.read_text())["assignments"][0]["split"] == "DEV" and made["profile"] == "generic"
    assert evoh_cli_main(["task", "validate", str(b), "--manifest", str(man), "--isolated-config"]) == 0
    rep = json.loads(capsys.readouterr().out)
    assert rep["ok"] and rep["acceptance"]["score"] == 0.0 and rep["checks"][0]["status"] == "passed" and not rep["warnings"]
    # The same id again is refused; a stream discovers the task from the manifest.
    with pytest.raises(SystemExit, match="exists"):
        evoh_cli_main(argv)
    assert [t.task_id for t in discover_stream_tasks([out], [man]).tasks] == [b.name]
    # No headroom is a warning; a mandatory check that cannot run is an error.
    r2 = create_command_task(repo=repo, out_root=out, accept="true", checks=["no-such-tool-xyz"], brief_text="b",
                             task_id="calc-nohead")
    rep2 = validate_command_task(Path(r2["bundle"]))
    assert not rep2["ok"] and any("no headroom" in w for w in rep2["warnings"]) and any("cannot run" in e for e in rep2["errors"])
    # A hidden directory inside the repository is never part of the start state; hidden bytes elsewhere are refused.
    _write(repo / "grading" / "tests" / "test_mul_hidden.py", HIDDEN_TEST)
    env = {"PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1", "HOME": str(repo)}
    subprocess.run(["git", "-C", str(repo), "add", "grading"], check=True, env=env)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "g"], check=True, env=env)
    r3 = create_command_task(repo=repo, out_root=out, accept=ACCEPT, checks=[PUBLIC_CHECK], brief_text="b",
                             hidden=repo / "grading", task_id="calc-inside")
    assert r3["workspace_from"]["hidden_dir_removed_from_workspace"] == "grading"
    assert not (Path(r3["bundle"]) / "workspace" / "grading").exists()
    with pytest.raises(TaskCreationError, match="hidden material"):
        create_command_task(repo=repo, out_root=out, accept=ACCEPT, checks=[PUBLIC_CHECK], brief_text="b",
                            hidden=hidden, task_id="calc-leak")
    assert not (out / "calc-leak").exists()
    # Validation never opens a bundle the manifests hold out.
    held = write_synthetic_manifest(tmp_path / "held.json", [], holdout=["calc-inside"])
    rep4 = validate_command_task(Path(r3["bundle"]), manifests=[held])
    assert not rep4["ok"] and "HOLDOUT" in rep4["errors"][0] and "checks" not in rep4


def test_task_new_without_git_copies_and_expands_profile_checks(tmp_path: Path) -> None:
    src = tmp_path / "plain"
    _write(src / "pom.xml", "<project/>\n")
    _write(src / "src" / "main" / "java" / "A.java", "class A {}\n")
    _write(src / "target" / "classes" / "A.class", "x")
    _write(src / ".git" / "HEAD", "ref")  # not a work tree: copied without it
    out = create_command_task(repo=src, out_root=tmp_path / "tasks", accept="mvn -o -q test -Dtest=HiddenTest",
                              brief_text="b", task_id="plain-1", checks=["profile:build"])
    ws = Path(out["bundle"]) / "workspace"
    assert out["profile"] == "java-maven" and out["workspace_from"]["kind"] == "copy"
    assert (ws / "pom.xml").is_file() and not (ws / "target").exists() and not (ws / ".git").exists()
    assert out["checks"][0]["command"] == "mvn -o -q test-compile" == repo_command(load_profile("java-maven"), "build")
    no_check = create_command_task(repo=src, out_root=tmp_path / "tasks", accept="true", brief_text="b", task_id="plain-2")
    assert no_check["checks"][0]["command"] == "mvn -o -q test"  # the profile's test command by default
    ad = load_task_adapter(_task_input(Path(no_check["bundle"])))
    assert ad.profile.name == "java-maven" and "Maven runs offline" in ad.brief() and "-pl" not in ad.brief()
    with pytest.raises(TaskCreationError, match="names no test command"):
        create_command_task(repo=_write(tmp_path / "g" / "x.txt", "x").parent, out_root=tmp_path / "tasks", accept="true",
                            brief_text="b", task_id="plain-3")


@needs_bwrap
@pytest.mark.skipif(os.environ.get("EVOH_SKIP_SLOW") == "1", reason="slow: offline Maven builds in the kernel sandbox")
def test_command_task_over_a_maven_repository(tmp_path: Path) -> None:
    """A command task over a Maven repository (the recorded Gson pilot start state): the public check builds with
    Maven offline inside the sandbox (the java-maven profile's toolchain mounts), the acceptance runs a hidden test
    class and is scored from its JUnit XML report."""
    from tests.test_b_design_conformance import PILOT_TASKS, TASK_A

    src = PILOT_TASKS / TASK_A
    if not src.is_dir():
        pytest.skip("recorded Gson task bundles missing")
    repo, patched, hidden = tmp_path / "repo", tmp_path / "patched", tmp_path / "hidden"
    shutil.copytree(src / "workspace", repo)
    shutil.copytree(src / "workspace", patched)
    subprocess.run(["git", "apply", str(src / "hidden" / "reference_tests.patch")], cwd=patched, check=True, capture_output=True)
    rel = "gson/src/test/java/com/google/gson/JsonPrimitiveTest.java"
    _write(hidden / rel, (patched / rel).read_text())
    skip = "-Dspotless.check.skip=true -Dcheckstyle.skip=true -Drat.skip=true -Denforcer.skip=true"
    made = create_command_task(
        repo=repo, out_root=tmp_path / "tasks", brief_text="JsonPrimitive equality is wrong for large numbers.",
        checks=[f"mvn -q -pl gson -am {skip} test-compile"], hidden=hidden, task_id="gson-cmd",
        accept=(f"mvn -q -pl gson -am {skip} -DfailIfNoTests=false -Dsurefire.failIfNoSpecifiedTests=false "
                "-Dmaven.test.failure.ignore=true -DskipJavaTimeTest=true -Dtest=JsonPrimitiveTest test"),
        score="junit_xml:gson/target/surefire-reports/TEST-*.xml")
    assert made["profile"] == "java-maven"
    rep = validate_command_task(Path(made["bundle"]))
    assert rep["ok"], rep["errors"]
    assert rep["checks"][0]["status"] == "passed"
    acc = rep["acceptance"]
    assert acc["score_mode"] == "junit_xml" and acc["total"] and 0.0 < acc["score"] < 1.0  # the hidden test fails on the start


# ── profiles, C10, change model, editor shell ────────────────────────────────────────────────


def test_prompts_for_command_tasks_use_the_task_profile() -> None:
    from core.recursion_v2 import H2_FAITHFUL_DEVIATION_MANIFEST, prompt_profile_label

    generic, java = load_profile("generic"), load_profile("java-maven")
    for job in (P.propose_job("INV", mode=P.MODE_ADAPTED, profile=generic), P.compose_job(mode=P.MODE_ADAPTED, t=1, profile=generic),
                P.aggregate_job(mode=P.MODE_ADAPTED, k=1, index=1, profile=generic), P.select_job(2, pool_kind="finals", profile=generic)):
        assert "JAVA PROJECT LENS" not in job
    assert "JAVA PROJECT LENS" in P.propose_job("INV", mode=P.MODE_ADAPTED, profile=java)
    assert prompt_profile_label(None) == H2_FAITHFUL_DEVIATION_MANIFEST["prompt_profile"] == prompt_profile_label(java)
    assert "generic" in prompt_profile_label(generic)


def test_c10_command_checks_run_the_public_checks() -> None:
    assert validate_c10_policy({"required_checks": [{"kind": "command"}, {"kind": "command", "target": "unit"}]},
                               task_kind="command") == []
    errs = validate_c10_policy({"required_checks": [{"kind": "module_tests"}]}, task_kind="command")
    assert errs and "does not apply" in errs[0]
    assert validate_c10_policy({"required_checks": [{"kind": "command", "command": "rm -rf /"}]}, task_kind="command")
    policy = C10Policy(required_checks=(RequiredCheck("command", "unit"),), max_continuations=1)
    calls: list[str] = []

    def runner(status: SignalStatus) -> Callable[[str], Any]:
        return lambda target: (calls.append(target), (status, {"checks": []}))[1]

    d = evaluate_finish_from_trace([], policy, task_kind="command", command_runner=runner(SignalStatus.FAILED),
                                   command_checks={"unit": PUBLIC_CHECK})
    assert d.decision == "continue" and PUBLIC_CHECK in d.continuation_prompt and calls == ["unit"]
    assert evaluate_finish_from_trace([], policy, task_kind="command", command_runner=runner(SignalStatus.PASSED),
                                      command_checks={"unit": PUBLIC_CHECK}).decision == "accept"
    assert evaluate_finish_from_trace([], policy, task_kind="command", prior_continuations=1).decision == "invalid_delivery"


def test_diff_change_model_for_other_languages() -> None:
    py = ("diff --git a/calc.py b/calc.py\n--- a/calc.py\n+++ b/calc.py\n@@ -1,3 +1,3 @@\n def mul(a, b):\n"
          "-    return abs(a * b)\n+    return a * b\n def add(a, b):\n")
    m = build_change_model(RunView("r", "r", Path("."), True, True, "f", deliverable_text=py))
    assert m.model_kind == "diff" and m.touched_methods == () and m.line_stats() == {"calc.py": (1, 1)}
    assert m.to_dict()["model_kind"] == "diff"
    java = py.replace("calc.py", "A.java")
    jm = build_change_model(RunView("r", "r", Path("."), True, True, "f", deliverable_text=java))
    assert jm.model_kind == "java" and "model_kind" not in jm.to_dict()


def test_editor_shell_runs_public_checks_and_reports_probes_not_applicable(tmp_path: Path) -> None:
    from core.editor_sandbox import EditorSandbox, EditorShellConfig

    shell = EditorShellConfig(enabled=True, java_home=tmp_path, m2_repo=tmp_path, mvn_bin=tmp_path / "mvn",
                              check_commands=(PUBLIC_CHECK,), probes_applicable=False)
    ctx = tmp_path / "ctx"
    (ctx / "harness").mkdir(parents=True)
    cfg = shell.sandbox_config(root=ctx, state_dir=tmp_path / "state")
    assert cfg["check_commands"] == [PUBLIC_CHECK] and cfg["probes_applicable"] is False
    sb = EditorSandbox.from_config(cfg)
    argv = sb._bwrap_argv("bwrap", "true", "/evoh", stages=(), targets=(), etc_dir=tmp_path, scratch=tmp_path,
                          m2_local=tmp_path, started_dir=tmp_path)
    env = {argv[i + 1]: argv[i + 2] for i, a in enumerate(argv) if a == "--setenv"}
    assert json.loads(env["EVOH_CHECK_COMMANDS"]) == [PUBLIC_CHECK] and env["EVOH_PROBES"] == "0"
    maven = EditorSandbox.from_config(EditorShellConfig(enabled=True, java_home=tmp_path, m2_repo=tmp_path, mvn_bin=tmp_path / "mvn",
                                                        maven_module="gson").sandbox_config(root=ctx, state_dir=tmp_path / "s2"))
    argv = maven._bwrap_argv("bwrap", "true", "/evoh", stages=(), targets=(), etc_dir=tmp_path, scratch=tmp_path,
                             m2_local=tmp_path, started_dir=tmp_path)
    env = {argv[i + 1]: argv[i + 2] for i, a in enumerate(argv) if a == "--setenv"}
    assert env["EVOH_CHECK_COMMANDS"] == "" and env["EVOH_PROBES"] == "1" and env["EVOH_MAVEN_MODULE"] == "gson"

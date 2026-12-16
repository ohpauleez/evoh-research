"""Study spec files and the no-hardcoding rule for the measurement harnesses and task-supply tooling (2026-12-14).

Operator decision of 2026-12-14: nothing in `core/` is hardcoded for a specific task, repository, experiment or
recorded data set. Study-specific content (rubrics, stage lists, scenarios, pair lists, study roots, gates) lives
in spec files stored with each study under `work/evoh-b/<study>/`; every CLI takes it from `--spec` or from required
flags. These tests check that each spec reproduces what its recorded run used, that the CLIs refuse to run without
their spec, task and output directory, and (with `ast`) that no owned module defines a default path under `work/`,
a default repository name or a default task id. No provider call, no spend.
"""
from __future__ import annotations

import ast
import json
from pathlib import Path
import re

import pytest

from core import b1_l3, live_checks, opus_replay
from core.compositional_tasks import load_pairs
from core.study_spec import SpecError, load_spec

REPO = Path(__file__).resolve().parents[3]
WORK = REPO / "work" / "evoh-b"
CORE = Path(__file__).resolve().parents[1] / "core"

B1_SPEC = WORK / "b1-l3-20261211" / "spec.json"
B1_R2_SPEC = WORK / "b1-l3-20261211-r2" / "spec.json"
OPUS_SPEC = WORK / "opus-replay-20261211" / "spec.json"
C11_SPEC = WORK / "live-lifecycle-20261210" / "c11-spec.json"
PAIRS = WORK / "assignment" / "composed-pairs.json"

RECORDED_B1_KEYS = sorted(f"{t}/{arm}/{tag}" for t in ("gson-b8bc58254c", "gson-56283e3343", "gson-7dd3383124")
                          for arm, tag in (("shared", "pre_r1"), ("opus", "post_probe_r1"), ("sol", "post_probe_r1")))
RECORDED_OPUS_STAGES = [f"{t}:{s}" for t in ("gson-56283e3343", "gson-b8bc58254c") for s in ("inv1", "dom1", "agg1")]

# The planted lines of the recorded C11 matrix (before the scenarios moved into c11-spec.json).
RECORDED_PLANT = (
    '    # PLANTED (live-check c11, oracle_rejected): a fabricated entry the kernel oracle must reject.\n'
    '    entries.append({"file": "gson/src/main/java/com/google/gson/stream/Missing.java", "line": 1,\n'
    '                    "class_name": "Missing", "method": method or "missing", "modifiers": "public", "params": "",\n'
    '                    "relation": "overload", "pointer": "gson/src/main/java/com/google/gson/stream/Missing.java:1"})\n'
)


def _recorded(path: Path) -> dict:
    if not path.is_file():
        pytest.skip(f"recorded result {path} not extracted")
    return json.loads(path.read_text(encoding="utf-8"))


# ── spec files reproduce the recorded runs ───────────────────────────────────────────────────────


def test_b1_l3_specs_reproduce_both_recorded_runs() -> None:
    spec = b1_l3.B1L3Spec.load(B1_SPEC)
    r2 = b1_l3.B1L3Spec.load(B1_R2_SPEC)
    assert sorted(spec.rubric) == RECORDED_B1_KEYS and r2.rubric == spec.rubric  # r2 extends r1's spec
    assert (spec.complete_gate, spec.cost_gate_usd) == (r2.complete_gate, r2.cost_gate_usd) == (0.90, 0.25)
    assert spec.study_root == r2.study_root == (REPO / "work" / "evoh-a-pilot" / "author-study-20261204T230000Z").resolve()
    assert spec.tasks_root == (REPO / "work" / "evoh-a-pilot" / "tasks").resolve()
    for run in ("b1-l3-20261211", "b1-l3-20261211-r2"):
        rec = _recorded(WORK / run / "b1_l3.json")
        assert rec["rubric"] == dict(spec.rubric), run  # every difference and term group, verbatim
        assert Path(rec["study_root"]).name == spec.study_root.name
    for g in (spec.rubric[k]["groups"] for k in spec.rubric):
        assert all(isinstance(t, str) and t for grp in g for t in grp)


def test_opus_replay_spec_reproduces_the_recorded_stages_variant_and_limits() -> None:
    spec = opus_replay.ReplaySpec.load(OPUS_SPEC)
    stages = [opus_replay.StageSpec.parse(s) for s in spec.stages]
    assert [s.stage_id for s in stages] == RECORDED_OPUS_STAGES
    assert spec.variant == "github-copilot/claude-opus-5.5#high"
    assert spec.study_root == (WORK / "live-lifecycle-20261210").resolve()
    assert spec.tasks_dirs == ((REPO / "work" / "evoh-a-pilot" / "tasks").resolve(),)
    rec = _recorded(WORK / "opus-replay-20261211" / "opus_replay.json")
    assert [s["stage_id"] for s in rec["stages"]] == RECORDED_OPUS_STAGES
    assert [(s.stream, s.block) for s in stages] == [(r["source"]["stream"], r["source"]["block"]) for r in rec["stages"]]
    assert rec["variants"]["alternative"] == spec.variant
    assert list(spec.limits) == rec["limits"][len(opus_replay.LIMITS):]  # the study's own limit lines


def test_c11_spec_reproduces_the_recorded_matrix_and_planted_pointer() -> None:
    spec = live_checks.C11Spec.load(C11_SPEC)
    rec = _recorded(WORK / "live-lifecycle-20261210" / "c11-matrix" / "c11_check_report.json")
    assert [(r["scenario"], r["expect"]) for r in rec["runs"]] == [(n, s["expect"]) for n, s in spec.scenarios.items()]
    assert spec.program == "locate_entry_points" and rec["task_id"] == "gson-56283e3343"
    # The plant path is the task's Maven module joined with the spec's in-module path: `gson` gives the recorded lines.
    assert live_checks.plant_code(spec.plant, "gson") == RECORDED_PLANT
    assert '"file": "src/main/java/com/google/gson/stream/Missing.java"' in live_checks.plant_code(spec.plant, None)
    assert '"file": "core/src/main' in live_checks.plant_code(spec.plant, "core")
    staging = WORK / "live-lifecycle-20261210" / "c11-matrix" / "staging"
    for name in spec.scenarios:
        tree = live_checks.c11_tree(spec, name, maven_module="gson")
        recorded = next((staging / name).glob(f"{name}-*"), None)
        if recorded is None:
            pytest.skip("recorded c11-matrix staging not extracted")
        assert tree["systemprompt.md"] == (recorded / "systemprompt.md").read_text(encoding="utf-8"), name
        if spec.scenarios[name]["program"] == "planted":
            got = (recorded / "programs" / "locate_entry_points" / "program.py").read_text(encoding="utf-8")
            assert RECORDED_PLANT in got and RECORDED_PLANT in tree["programs/locate_entry_points/program.py"]


def test_composed_pairs_file_reproduces_the_recorded_compositions() -> None:
    pairs = load_pairs(PAIRS)
    root = WORK / "tasks" / "composed"
    if not root.is_dir():
        pytest.skip("composed task bundles not extracted")
    recorded = sorted(sorted(json.loads((d / "hidden" / "composition.json").read_text())["constituents"])
                      for d in root.iterdir() if (d / "task_meta.json").is_file())
    assert sorted(sorted(p) for p in pairs) == recorded and len(pairs) == 2


def test_spec_loader_checks_schema_extends_and_relative_paths(tmp_path: Path) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "spec.json").write_text(json.dumps({"schema": "k/v1", "root": "data", "x": 1}))
    (tmp_path / "b").mkdir()
    (tmp_path / "b" / "spec.json").write_text(json.dumps({"schema": "k/v1", "extends": "../a/spec.json", "x": 2}))
    from core.study_spec import resolve_path

    spec = load_spec(tmp_path / "b" / "spec.json", "k/v1")
    assert spec["x"] == 2 and resolve_path(spec, "root") == (tmp_path / "a" / "data").resolve()  # relative to the setter
    with pytest.raises(SpecError, match="schema"):
        load_spec(tmp_path / "b" / "spec.json", "other/v1")
    with pytest.raises(SpecError, match="does not exist"):
        load_spec(tmp_path / "missing.json", "k/v1")
    (tmp_path / "a" / "spec.json").write_text(json.dumps({"schema": "k/v1", "extends": "../b/spec.json"}))
    with pytest.raises(SpecError, match="cycle"):
        load_spec(tmp_path / "b" / "spec.json", "k/v1")


# ── the CLIs refuse to run without their spec, task and output directory ─────────────────────────


@pytest.mark.parametrize("argv, missing", [
    (["live-check", "b1-l3", "--out-dir", "/tmp/x"], "--spec"),
    (["live-check", "b1-l3", "--spec", str(B1_SPEC)], "--out-dir"),
    (["live-check", "opus-replay", "--dry-run"], "--spec"),
    (["live-check", "c10", "--out-dir", "/tmp/x", "--tasks-dir", "/tmp/t"], "--task"),
    (["live-check", "c10", "--out-dir", "/tmp/x", "--task", "t"], "--tasks-dir"),
    (["live-check", "c11", "--out-dir", "/tmp/x", "--task", "t", "--tasks-dir", "/tmp/t"], "--spec"),
    (["live-check", "c11", "--spec", str(C11_SPEC), "--out-dir", "/tmp/x", "--tasks-dir", "/tmp/t"], "--task"),
    (["live-check", "improver-reflect", "--source-stream", "s", "--block", "b", "--task", "t", "--out-dir", "/tmp/x"], "--tasks-dir"),
    (["pilot", "--task", "/tmp/t", "--dry-run"], "--out-dir"),
    (["author-study", "--task", "/tmp/t", "--dry-run"], "--out-dir"),
    (["scoreboard-snapshot", "--phase", "x"], "--out-dir"),
    (["assign", "--candidates", "c.json", "--secret-file", "s"], "--protocol-id"),
])
def test_cli_refuses_without_required_flags(argv: list[str], missing: str, capsys: pytest.CaptureFixture[str]) -> None:
    from core.cli import main

    with pytest.raises(SystemExit) as exc:
        main(argv)
    assert exc.value.code == 2 and missing in capsys.readouterr().err


def test_opus_replay_live_run_needs_an_out_dir() -> None:
    import argparse

    ap = argparse.ArgumentParser()
    opus_replay.add_opus_replay_parser(ap.add_subparsers())
    with pytest.raises(SystemExit, match="--out-dir is required"):
        opus_replay.run_opus_replay(ap.parse_args(["opus-replay", "--spec", str(OPUS_SPEC)]))


@pytest.mark.parametrize("module, argv, missing", [
    ("fault_inject", ["--repo-name", "x", "--module", "m", "--out", "o", "--supply-dir", "s", "--library-name", "X"], "--repo"),
    ("fault_inject", ["--repo", "r", "--module", "m", "--out", "o", "--supply-dir", "s", "--library-name", "X"], "--repo-name"),
    ("fault_inject", ["--repo", "r", "--repo-name", "x", "--module", "m", "--out", "o", "--supply-dir", "s"], "--library-name"),
    ("raf_tasks", ["--repo", "r", "--repo-name", "x", "--supply-dir", "s"], "--out"),
    ("logprof_tasks", ["--repo", "r", "--repo-name", "x", "--module", "m", "--out", "o", "--supply-dir", "s"], "--templates-dir"),
    ("logprof_tasks", ["--repo", "r", "--repo-name", "x", "--out", "o", "--supply-dir", "s", "--templates-dir", "t"], "--module"),
    ("supply_report", ["--supply-dir", "s"], "--out"),
    ("p1_gates", ["--work", "w", "--redaction-report", "r"], "--out"),
    ("qualify_p", ["--out", "o"], "--work"),
])
def test_supply_and_gate_clis_require_explicit_sources(module: str, argv: list[str], missing: str,
                                                        capsys: pytest.CaptureFixture[str]) -> None:
    import importlib

    mod = importlib.import_module(f"core.{module}")
    with pytest.raises(SystemExit) as exc:
        mod.main(argv)
    assert exc.value.code == 2 and missing in capsys.readouterr().err


def test_lid_validation_cli_requires_studies_epoch_and_out(capsys: pytest.CaptureFixture[str]) -> None:
    from core.lid_telemetry import main

    with pytest.raises(SystemExit) as exc:
        main(["validate", "--studies-dir", "d", "--study", "s", "--out", "o"])
    assert exc.value.code == 2 and "--epoch" in capsys.readouterr().err


# ── no module of this package defines a default under work/, a repository name or a task id ───────

OWNED = (
    "b1_l3", "opus_replay", "author_study", "live_checks", "cli", "compositional_tasks", "supply_common", "fault_inject",
    "raf_tasks", "logprof_tasks", "p_assign", "registry", "scoreboard", "lid_telemetry", "p1_gates", "qualify_p",
    "t1_calibration", "gson_fuzz", "mining", "task_screen", "study_spec", "supply_report",
)
TASK_ID_RE = re.compile(r"\bgson-(?:[0-9a-f]{10}\b|fault-|raf-|logprof-|composed-)")
REPO_NAMES = {"gson", "jackson-core"}
MODEL_REF_RE = re.compile(r"^[a-z0-9_-]+/[A-Za-z0-9._-]+#[A-Za-z0-9._-]+$")  # models come from the configured roles
# Library-specific by design (registered only on request, `t1_calibration.LIBRARY_WORKERS`): may name its library.
LIBRARY_SPECIFIC = {"gson_fuzz"}


def _docstring_ids(tree: ast.AST) -> set[int]:
    out: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                out.add(id(first.value))
    return out


def _path_chain(node: ast.AST) -> list[ast.AST]:
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        return _path_chain(node.left) + [node.right]
    return [node]


def hardcoding_findings(source: str, *, name: str, repo_names: bool = True) -> list[str]:
    """String constants (docstrings excepted) that name a recorded task, a repository, a model, or a
    repository-relative path under `work/` (one finding per line and kind)."""
    tree = ast.parse(source)
    docs = _docstring_ids(tree)
    inner = {id(n.left) for n in ast.walk(tree) if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Div)}
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs:
            v = node.value
            if TASK_ID_RE.search(v):
                found.add(f"{name}:{node.lineno}: task id")
            if repo_names and v in REPO_NAMES:
                found.add(f"{name}:{node.lineno}: repository name {v!r}")
            if re.search(r"(^|[\s/`'\"])work/evoh", v):
                found.add(f"{name}:{node.lineno}: recorded-data path")
            if MODEL_REF_RE.match(v):
                found.add(f"{name}:{node.lineno}: model literal {v!r}")
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div) and id(node) not in inner:
            chain = _path_chain(node)
            base = ast.unparse(chain[0])
            parts = [c.value for c in chain[1:] if isinstance(c, ast.Constant) and isinstance(c.value, str)]
            if "work" in parts and ("REPO_ROOT" in base or "__file__" in base or "parents[" in base):
                found.add(f"{name}:{node.lineno}: repository path under work/ ({ast.unparse(node)[:80]})")
    return sorted(found)


def test_the_scanner_catches_each_kind_of_hardcoding() -> None:
    src = (
        '"""doc: gson-56283e3343 under work/evoh-b is fine here"""\nfrom pathlib import Path\n'
        'REPO_ROOT = Path(__file__).resolve().parents[3]\n'
        'A = REPO_ROOT / "work" / "evoh-b" / "x"\n'
        'B = Path(__file__).resolve().parents[3] / "work" / "y"\n'
        'def f(task="gson-fdb93ae603", repo="gson", p="work/evoh-p-track/tasks"):\n    """gson-7dd3383124 in a docstring"""\n'
        'SCRATCH = Path("/tmp") / "work" / "x"\n'
        'MODEL = "github-copilot/kimi-k3#max"\n'
    )
    got = hardcoding_findings(src, name="m")
    assert len(got) == 6 and not any(g.startswith(("m:1:", "m:7:", "m:8:")) for g in got), got


@pytest.mark.parametrize("module", OWNED)
def test_owned_modules_define_no_recorded_defaults(module: str) -> None:
    path = CORE / f"{module}.py"
    assert hardcoding_findings(path.read_text(encoding="utf-8"), name=module, repo_names=module not in LIBRARY_SPECIFIC) == []


OWNED_COMMANDS = ("info", "mine", "prepare-task", "assign", "lid", "pilot", "screen-tasks", "author-study",
                  "scoreboard-snapshot", "forced-dev-tasks", "live-check", "t1-calibrate")


def test_owned_cli_defaults_point_nowhere_into_work(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every argparse default of the owned `evoh` commands (and their subcommands) is free of recorded-data paths,
    repository names and task ids."""
    import argparse

    from core import cli

    seen: list[str] = []
    visited: list[str] = []

    def walk(p: argparse.ArgumentParser, prefix: str, top: bool) -> None:
        for act in p._actions:
            if isinstance(act, argparse._SubParsersAction):
                for name, sp in act.choices.items():
                    if not top or name in OWNED_COMMANDS:
                        visited.append(f"{prefix} {name}")
                        walk(sp, f"{prefix} {name}", False)
            elif isinstance(act.default, (str, Path)):
                v = str(act.default)
                if TASK_ID_RE.search(v) or "/work/evoh" in v or v.startswith("work/") or v in REPO_NAMES:
                    seen.append(f"{prefix} {act.option_strings}: {v}")

    def capture(self: argparse.ArgumentParser, args: object = None, namespace: object = None) -> object:
        walk(self, "evoh", True)
        raise SystemExit(0)

    monkeypatch.setattr(argparse.ArgumentParser, "parse_args", capture)
    with pytest.raises(SystemExit):
        cli.main(["info"])
    assert {f"evoh {c}" for c in OWNED_COMMANDS} <= set(visited)
    assert {"evoh live-check b1-l3", "evoh live-check opus-replay", "evoh live-check c11"} <= set(visited)
    assert seen == []

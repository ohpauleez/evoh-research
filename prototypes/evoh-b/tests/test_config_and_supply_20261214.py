"""Configuration and task supply (operator decisions of 2026-12-14): one layered config for every command, stream
settings from `[stream]`, task supply across roots routed by manifests before any bundle is read, user manifests,
explicit fitness and stock-cost inputs, the toolchain from configuration, on-disk run locations, and the v4 stream
identity with `config from-stream` for v3 streams. Zero spend: no provider, no OpenCode, no Maven.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import io
import json
import os
from pathlib import Path
import shutil
import stat
import tomllib
from typing import Any, Iterator

import pytest

import core.evoh_b_cli as CLI
from core.block_stream import (
    BlockFrozenStreamRunner,
    BlockTaskInput,
    StagedTaskArtifacts,
    StreamDefinitionError,
    load_initial_fitness_version,
    task_content_digest,
)
from core.cli import main as evoh_cli_main
from core.config import ConfigError, config_layers, load_config, resolve_config
from core.p_assign import ManifestMissingError, SplitRoutingError
from core.records import SplitKind
from core.user_manifest import ManifestConflictError, load_split_index
from tests.support.synthetic_manifest import write_synthetic_manifest

REPO = Path(__file__).resolve().parents[3]
RESEARCH = REPO / "work" / "evoh-b" / "evoh-research.toml"
LIVE_CHECK_STREAM = REPO / "work" / "evoh-b" / "live-check-20261211" / "stream"
P_TRACK_TASKS = REPO / "work" / "evoh-p-track" / "tasks"
LOGPROF_DEV = "gson-logprof-slow-array-read"  # DEV in the P-track manifest (source logprof)


@pytest.fixture
def no_env_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Generic resolution: no EVOH_CONFIG / isolation from the session, and an empty user config home."""
    monkeypatch.delenv("EVOH_CONFIG", raising=False)
    monkeypatch.delenv("EVOH_ISOLATED_CONFIG", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    return tmp_path


def _toml(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _bundle(root: Path, task_id: str, *, timestamp: str = "2025-01-01T00:00:00Z", fix_timestamp: str | None = None,
            source: str = "fault_injection", repository: str = "demo") -> Path:
    """A minimal Maven-bundle stand-in: only `task_meta.json` (what task supply reads of a DEV bundle)."""
    d = root / task_id
    d.mkdir(parents=True, exist_ok=True)
    vs: dict[str, Any] = {"source": source}
    if fix_timestamp:
        vs["fix_timestamp"] = fix_timestamp
    (d / "task_meta.json").write_text(json.dumps({"task_id": task_id, "repository": repository, "timestamp": timestamp,
                                                  "validation_summary": vs}), encoding="utf-8")
    return d


def _stream_args(**over: Any) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd")
    CLI.add_evoh_b_commands(sub, live_checks=False)
    argv = ["stream", "--out-dir", "unused"]
    for k, v in over.items():
        flag = "--" + k.replace("_", "-")
        argv += [flag] if v is True else [flag, str(v)]
    return parser.parse_args(argv)


@contextmanager
def _no_reads_inside(*dirs: Path) -> Iterator[list[str]]:
    """Fail on any file opened under `dirs` (pathlib and builtins both open through `io.open`)."""
    seen: list[str] = []
    real = io.open
    roots = [str(Path(d).resolve()) for d in dirs]

    def spy(file: Any, *a: Any, **kw: Any) -> Any:
        p = str(Path(os.fspath(file)).resolve()) if isinstance(file, (str, os.PathLike)) else ""
        if any(p == r or p.startswith(r + os.sep) for r in roots):
            seen.append(p)
            raise AssertionError(f"held-out bundle file opened: {p}")
        return real(file, *a, **kw)

    mp = pytest.MonkeyPatch()
    mp.setattr(io, "open", spy)
    mp.setattr("builtins.open", spy)
    try:
        yield seen
    finally:
        mp.undo()


# ── one layered configuration ────────────────────────────────────────────────────────────────


def test_layering_order_anchoring_isolation_and_env_config(no_env_config: Path) -> None:
    tmp = no_env_config
    user = _toml(tmp / "xdg-config" / "evoh" / "evoh.toml",
                 '[stream]\nk = 2\nbase_runs = 5\n[paths]\ntask_roots = ["user-tasks"]\n[toolchain]\nm2_repo = "m2"\n')
    repo_cfg = _toml(tmp / "repo" / ".evoh" / "evoh.toml", "[stream]\nbase_runs = 3\nseed = 9\n")
    (tmp / "repo" / "sub").mkdir(parents=True)
    flag = _toml(tmp / "flag" / "run.toml", '[stream]\nseed = 11\n[paths]\nmanifests = ["../m/manifest.json"]\n')

    layers = config_layers(cwd=tmp / "repo" / "sub")
    assert [p.resolve() for p in layers][1:] == [user.resolve(), repo_cfg.resolve()]  # package file first
    cfg = load_config(cwd=tmp / "repo" / "sub")
    st = cfg.section("stream")
    assert (st["k"], st["base_runs"], st["seed"]) == (2, 3, 9)  # repository over user over package
    assert cfg.section("paths")["task_roots"] == [str((user.parent / "user-tasks").resolve())]  # anchored to its file
    assert cfg.section("toolchain")["m2_repo"] == str((user.parent / "m2").resolve())
    assert cfg.sources[-1] == str(repo_cfg.resolve())

    cfg2 = load_config(flag, cwd=tmp / "repo" / "sub")
    assert cfg2.section("stream")["seed"] == 11 and cfg2.sources[-1] == str(flag.resolve())  # --config is highest
    assert cfg2.section("paths")["manifests"] == [str((tmp / "m" / "manifest.json").resolve())]

    iso = load_config(flag, isolated=True, cwd=tmp / "repo" / "sub")
    assert iso.sources == (str(flag.resolve()),)  # built-ins + --config only
    assert (iso.section("stream")["k"], iso.section("stream")["base_runs"], iso.section("stream")["seed"]) == (1, 2, 11)

    os.environ["EVOH_CONFIG"] = str(flag)
    os.environ["EVOH_ISOLATED_CONFIG"] = "1"
    try:
        env = load_config(cwd=tmp / "repo" / "sub")
        assert env.sources == (str(flag.resolve()),) and env.section("stream")["seed"] == 11
    finally:
        del os.environ["EVOH_CONFIG"], os.environ["EVOH_ISOLATED_CONFIG"]
    with pytest.raises(ConfigError, match="does not exist"):
        load_config(tmp / "absent.toml")


def test_config_show_prints_resolved_settings_and_sources(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    f = _toml(tmp_path / "c.toml", '[stream]\nparallel = 3\n[allocation]\nstock_cost_usd = 0.07\n[paths]\ntask_roots = ["t"]\n')
    assert evoh_cli_main(["config", "show", "--isolated-config", "--config", str(f)]) == 0
    out = capsys.readouterr().out
    assert str(f.resolve()) in out.splitlines()[2]  # the sources header
    shown = tomllib.loads(out)
    assert shown["stream"]["parallel"] == 3 and shown["allocation"]["stock_cost_usd"] == 0.07
    assert shown["paths"]["task_roots"] == [str((tmp_path / "t").resolve())]
    assert shown["visibility"]["exploration_weights"]["view+lessons"] == 1.0 and "executor" in shown["models"]
    # The printed file is itself a valid configuration that resolves to the same settings.
    again = _toml(tmp_path / "again.toml", out)
    from core.config import resolved_settings

    assert resolved_settings(load_config(again, isolated=True)) == resolved_settings(load_config(f, isolated=True))
    assert evoh_cli_main(["config", "show", "--isolated-config", "--config", str(f), "--format", "json"]) == 0
    js = json.loads(capsys.readouterr().out)
    assert js["sources"] == [str(f.resolve())] and js["settings"]["stream"]["parallel"] == 3 and "workspace_root" in js["run_paths"]


# ── stream settings ──────────────────────────────────────────────────────────────────────────


def test_stream_settings_from_config_flags_override_and_block_size_two_waves(tmp_path: Path) -> None:
    base = resolve_config()  # built-in defaults only
    st, origin = CLI.resolve_stream_settings(_stream_args(), base)
    assert st["block_size"] == 2 * st["parallel"] == 4 and origin["block_size"] == "config:2x-parallel"
    assert all(v == "config" for k, v in origin.items() if k != "block_size")
    st, origin = CLI.resolve_stream_settings(_stream_args(parallel=3), base)
    assert st["block_size"] == 6 and origin["parallel"] == "flag"
    cfg = load_config(_toml(tmp_path / "s.toml", '[stream]\nblock_size = 5\nexecutor_variant = ""\nstep_cap = 64\n'), isolated=True)
    st, origin = CLI.resolve_stream_settings(_stream_args(step_cap=32, executor_variant="high"), cfg)
    assert (st["block_size"], st["step_cap"], st["executor_variant"]) == (5, 32, "high")
    assert (origin["block_size"], origin["step_cap"], origin["executor_variant"]) == ("config", "flag", "flag")
    assert CLI.resolve_stream_settings(_stream_args(), cfg)[0]["executor_variant"] == ""
    bad = load_config(_toml(tmp_path / "bad.toml", '[stream]\nb3_mode = "sometimes"\n'), isolated=True)
    with pytest.raises(SystemExit, match="b3_mode"):
        CLI.resolve_stream_settings(_stream_args(), bad)


def test_settings_digest_covers_behaviour_not_operational_settings(tmp_path: Path) -> None:
    from core.tasks import toolchain_from_config

    def parts(text: str, **flags: Any) -> CLI.StreamIdentityParts:
        cfg = load_config(_toml(tmp_path / f"c{abs(hash(text))}.toml", text), isolated=True)
        return CLI.stream_identity_parts(_stream_args(**flags), cfg, toolchain=toolchain_from_config(load_config()))

    base = parts("")
    assert base.identity_extra["settings_digest"] == parts("", cap_usd=99, parallel=2).identity_extra["settings_digest"]
    for text in ("[visibility]\nepsilon_min = 0.01\n", "[archive]\nrescreen_max_per_commit = 1\n", "[allocation]\nlambda_cost = 0.2\n",
                 "[stream]\noutcome_delta = 0.2\n", "[budget.stream]\nrequests_per_task = 10\n", "[mechanisms]\nb2_library = false\n"):
        assert parts(text).identity_extra["settings_digest"] != base.identity_extra["settings_digest"], text
    assert "config_digest" not in base.identity_extra and base.legacy_identity["config_digest"]
    assert set(base.identity_extra["settings"]) == {"stream", "allocation", "runtime", "budget", "mechanisms", "visibility",
                                                    "archive", "toolchain"}


# ── task supply across roots ─────────────────────────────────────────────────────────────────


def test_supply_across_roots_reports_every_skip_and_never_reads_held_out(tmp_path: Path) -> None:
    a, b = tmp_path / "root-a", tmp_path / "root-b"
    _bundle(a, "dev-1", timestamp="2025-03-01T00:00:00Z")
    _bundle(b, "dev-2", timestamp="2025-01-01T00:00:00Z")
    _bundle(b, "dev-1")  # the same id under a second root
    _bundle(a, "screened")  # DEV, but ineligible in the root's screen
    (a / "screen.jsonl").write_text(json.dumps({"task_id": "screened", "eligible": False, "reasons": ["x"]}) + "\n")
    _bundle(a, "excluded")
    (a / "taskspec-1").mkdir()
    (a / "taskspec-1" / "task.json").write_text("{}")
    (a / "unlisted").mkdir()
    held = _bundle(b, "held-1")
    vault = _bundle(b, "vault-1")
    m1 = write_synthetic_manifest(tmp_path / "m1.json", ["dev-1", "screened", "taskspec-1"], holdout=["held-1"])
    m2 = write_synthetic_manifest(tmp_path / "m2.json", ["dev-2"], vault=["vault-1"])
    raw = json.loads(m2.read_text())
    raw["excluded"] = [{"task_id": "excluded", "reason": "screen: message_pin"}]
    m2.write_text(json.dumps(raw))
    for p in (held, vault):  # unreadable: any read inside would fail (and the spy below catches it first)
        os.chmod(p / "task_meta.json", 0)
        os.chmod(p, 0)
    try:
        with _no_reads_inside(held, vault) as seen:
            supply = CLI.discover_stream_tasks([a, b], [m1, m2])
            BlockFrozenStreamRunner(out_dir=tmp_path / "s", manifest_paths=[m1, m2])._route(
                [t for t in supply.tasks])  # routing the DEV tasks reads nothing held out
            with pytest.raises(SplitRoutingError, match="HOLDOUT"):
                BlockFrozenStreamRunner(out_dir=tmp_path / "s2", manifest_paths=[m1, m2])._route(
                    [BlockTaskInput("held-1", "", 1.0, SplitKind.DEV, "b", "u", {"bundle": str(held)})])
        assert seen == []
    finally:
        for p in (held, vault):
            os.chmod(p, stat.S_IRWXU)
            os.chmod(p / "task_meta.json", stat.S_IRUSR | stat.S_IWUSR)
    assert [t.task_id for t in supply.tasks] == ["dev-2", "dev-1"]  # task-time order
    reasons = {(s["task_id"], s["reason"]) for s in supply.skipped}
    assert reasons == {("dev-1", "duplicate-id"), ("screened", "screen-excluded"), ("excluded", "screen-excluded"),
                       ("taskspec-1", "unsupported-kind"), ("unlisted", "not-in-any-manifest"), ("held-1", "held-out"),
                       ("vault-1", "held-out")}
    assert next(s for s in supply.skipped if s["task_id"] == "vault-1")["detail"].startswith("VAULT")
    assert supply.unavailable(["held-1", "dev-2", "nope"]) == {
        "held-1": "held-out: HOLDOUT (never opened)", "nope": "not-found: no directory of that name under the task roots"}


def test_stream_cli_repeatable_roots_and_manifests_report_skips(tmp_path: Path, capsys: pytest.CaptureFixture[str],
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    a, b = tmp_path / "a", tmp_path / "b"
    _bundle(a, "t-a")
    _bundle(b, "t-b", timestamp="2024-01-01T00:00:00Z")
    _bundle(b, "t-held")
    m1 = write_synthetic_manifest(tmp_path / "m1.json", ["t-a"])
    m2 = write_synthetic_manifest(tmp_path / "m2.json", ["t-b"], holdout=["t-held"])
    cfg = _toml(tmp_path / "c.toml", "")  # no task roots or manifests configured
    argv = ["stream", "--out-dir", str(tmp_path / "s"), "--dry-run", "--isolated-config", "--config", str(cfg)]
    with pytest.raises(SystemExit, match=r"no task roots: pass --tasks-dir .* or set \[paths\] task_roots"):
        evoh_cli_main(argv)
    with pytest.raises(SystemExit, match=r"no split manifests: pass --manifest .* or set \[paths\] manifests"):
        evoh_cli_main([*argv, "--tasks-dir", str(a)])
    assert evoh_cli_main([*argv, "--tasks-dir", str(a), "--tasks-dir", str(b), "--manifest", str(m1), "--manifest", str(m2)]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert [t["task_id"] for t in plan["tasks"]] == ["t-b", "t-a"]
    assert plan["supply"]["skipped_by_reason"] == {"held-out": 1} and plan["supply"]["skipped"][0]["task_id"] == "t-held"
    assert plan["block_size"] == 4 and plan["initial_fitness_version"] == "empty (fit-v2:init)"
    assert plan["stock_cost"] == {"source": "declared", "registry_roots": [], "declared_usd": 0.04}
    # Asking for the held-out task names the reason (nothing runs).
    monkeypatch.setattr(BlockFrozenStreamRunner, "run_stream", lambda *a, **k: pytest.fail("must not run"))
    run_argv = ["stream", "--out-dir", str(tmp_path / "s"), "--isolated-config", "--config", str(cfg),
                "--tasks-dir", str(b), "--manifest", str(m2), "--task", "t-held", "--task", "t-b"]
    with pytest.raises(SystemExit, match="t-held: held-out: HOLDOUT"):
        evoh_cli_main(run_argv)


def test_manifest_merge_refuses_conflicts_and_orphan_addenda(tmp_path: Path) -> None:
    m1 = write_synthetic_manifest(tmp_path / "m1.json", ["t1", "t2"])
    m2 = write_synthetic_manifest(tmp_path / "m2.json", [], holdout=["t1"])
    with pytest.raises(ManifestConflictError, match="t1"):
        load_split_index([m1, m2])
    # The same task in two manifests with the same assignment merges.
    assert set(load_split_index([m1, write_synthetic_manifest(tmp_path / "m3.json", ["t2", "t3"])]).infos) == {"t1", "t2", "t3"}
    # One group with two splits is refused.
    raw = json.loads(write_synthetic_manifest(tmp_path / "m4.json", [], holdout=["t9"]).read_text())
    raw["assignments"][0]["group_id"] = json.loads(m1.read_text())["assignments"][0]["group_id"]
    (tmp_path / "m4.json").write_text(json.dumps(raw))
    with pytest.raises(ManifestConflictError, match="group"):
        load_split_index([m1, tmp_path / "m4.json"])
    addendum = {"kind": "evoh.assignment_addendum/v1", "base_manifest_sha256": "f" * 64,
                "assignments": [{"group_id": "g-new", "task_ids": ["t5"], "split": "DEV", "source": "vek"}]}
    (tmp_path / "add.json").write_text(json.dumps(addendum))
    with pytest.raises(ManifestMissingError, match="not among the given manifests"):
        load_split_index([m1, tmp_path / "add.json"])
    with pytest.raises(ManifestMissingError):
        load_split_index([])


def test_a_later_document_never_relabels_a_task(tmp_path: Path) -> None:
    """Review H2: two documents listing one task must agree on split, group, composite role, ancestry, source and
    `learning_eligible`; any difference is refused (before, only split and group were compared and the later listing
    won, so a copy of the frozen manifest plus an addendum could turn a protected DEV composite into
    `pilot_development`). An agreeing duplicate merges and records every document."""
    def manifest(sha: str) -> dict:
        return {"manifest_sha256": sha, "assignments": [
            {"group_id": "g1", "split": "DEV", "task_ids": ["p1"], "source": "x"},
            {"group_id": "g2", "split": "DEV", "task_ids": ["p2"], "source": "x"}]}

    def addendum(sha: str, **row: object) -> dict:
        base = {"group_id": "gc", "split": "DEV", "source": "composed", "task_ids": ["c1"], "ancestry_group_ids": ["g1", "g2"],
                "cg_role": "unseen_combination", "learning_eligible": False}
        return {"kind": "evoh.assignment_addendum/v1", "base_manifest_sha256": sha, "assignments": [{**base, **row}]}

    def write(name: str, doc: dict) -> Path:
        (tmp_path / name).write_text(json.dumps(doc), encoding="utf-8")
        return tmp_path / name

    m, a1 = write("M.json", manifest("a" * 64)), write("A1.json", addendum("a" * 64))
    m2 = write("M2.json", manifest("b" * 64))
    for field, change in (("cg_role", {"cg_role": "pilot_development"}), ("learning_eligible", {"learning_eligible": True}),
                          ("ancestry_group_ids", {"ancestry_group_ids": ["g1"]}), ("source", {"source": "vek"}),
                          ("group_id", {"group_id": "gc2"})):
        a2 = write("A2.json", addendum("b" * 64, **change))
        with pytest.raises(ManifestConflictError, match=f"c1 is listed differently by .*A1.json and .*A2.json \\({field}"):
            load_split_index([m, a1, m2, a2])
    a2 = write("A2.json", addendum("b" * 64))  # the same listing twice merges
    index = load_split_index([m, a1, m2, a2])
    assert index.get("c1").cg_role == "unseen_combination" and index.learning_eligible["c1"] is False
    assert index.origins["c1"] == (str(a1), str(a2)) and index.origins["p1"] == (str(m), str(m2))


def test_research_manifests_reach_all_dev_maven_bundles_with_logprof_kind() -> None:
    cfg = load_config(RESEARCH, isolated=True)
    paths = cfg.section("paths")
    if not all(Path(r).is_dir() for r in paths["task_roots"]):
        pytest.skip("recorded task roots missing")
    supply = CLI.discover_stream_tasks([Path(r) for r in paths["task_roots"]], [Path(m) for m in paths["manifests"]])
    index = load_split_index([Path(m) for m in paths["manifests"]])
    kinds = {t.task_id: t.task_type for t in supply.tasks}
    assert all(index.get(t).split == SplitKind.DEV for t in kinds)
    p_track_dev_groups = {index.get(t).group_id for t in kinds
                          if index.get(t).source in ("fault", "raf", "logprof") and not index.get(t).addendum}
    assert len(p_track_dev_groups) == 52  # the P-track DEV groups the stream could not reach before
    assert kinds[LOGPROF_DEV] == "logprof" and kinds["gson-56283e3343"] == "maven"
    # Composites are evaluation-only (lid-eval, C6): discovery withholds them before any bundle is read.
    assert {k for k in kinds.values()} == {"maven", "logprof"}
    withheld = {s["task_id"] for s in supply.skipped if s["reason"] == "withheld-composite"}
    assert withheld and all(index.get(t).split == SplitKind.DEV and index.get(t).cg_role == "unseen_combination" for t in withheld)
    held = {s["task_id"] for s in supply.skipped if s["reason"] == "held-out"}
    assert held and all(index.get(t).split != SplitKind.DEV for t in held)
    times = [(t.task_time, t.group_id, t.task_id) for t in supply.tasks]
    assert times == sorted(times)


def test_logprof_kind_is_accepted_wherever_maven_kinds_are(tmp_path: Path) -> None:
    from core.evo_runner import MAVEN_TASK_TYPES
    from core.fitness import _MAVEN_KINDS, t0_gate
    from core.task_spec import maven_bundle_kind, task_spec_from_maven_bundle

    assert "logprof" in MAVEN_TASK_TYPES and "logprof" in _MAVEN_KINDS
    assert maven_bundle_kind({"source": "logprof"}) == "logprof" and maven_bundle_kind({"source": "raf"}) == "maven"
    assert maven_bundle_kind({"composition": {"constituents": ["a"]}}) == "composed_maven"
    assert t0_gate(None, task_type="logprof")[0].status == "inconclusive"  # a Maven kind: T0 applies
    src = P_TRACK_TASKS / LOGPROF_DEV
    if not src.is_dir():
        pytest.skip("recorded logprof bundle missing")
    shutil.copytree(src, tmp_path / LOGPROF_DEV, ignore=shutil.ignore_patterns("workspace", "t0_baseline", "hidden_eval_logs"))
    spec = task_spec_from_maven_bundle(tmp_path / LOGPROF_DEV)  # routed by the research manifests (conftest)
    assert spec.task_type == "logprof" and spec.split == SplitKind.DEV


def test_task_spec_routes_by_directory_name_before_reading(tmp_path: Path) -> None:
    from core.task_spec import task_spec_from_maven_bundle

    d = _bundle(tmp_path / "r", "held-x")
    m = write_synthetic_manifest(tmp_path / "m.json", [], holdout=["held-y"])
    os.chmod(d / "task_meta.json", 0)
    try:
        with _no_reads_inside(d) as seen, pytest.raises(SplitRoutingError, match="held-x"):
            task_spec_from_maven_bundle(d, manifest_path=m)
        assert seen == []
    finally:
        os.chmod(d / "task_meta.json", stat.S_IRUSR | stat.S_IWUSR)


def test_task_time_order_fix_timestamp_then_timestamp_ties_by_group_then_id(tmp_path: Path) -> None:
    root = tmp_path / "r"
    _bundle(root, "late-fix", timestamp="2020-01-01T00:00:00Z", fix_timestamp="2026-01-01T00:00:00Z")
    _bundle(root, "zz", timestamp="2025-01-01T00:00:00Z")
    _bundle(root, "aa", timestamp="2025-01-01T00:00:00+00:00")
    _bundle(root, "mm", timestamp="2025-01-01T00:00:00Z")
    m = write_synthetic_manifest(tmp_path / "m.json", ["late-fix", "zz", "aa", "mm"])
    raw = json.loads(m.read_text())
    for row in raw["assignments"]:  # ties: group ids decide before task ids
        row["group_id"] = {"zz": "grp-0", "aa": "grp-2", "mm": "grp-1", "late-fix": "grp-9"}[row["task_ids"][0]]
    m.write_text(json.dumps(raw))
    tasks = CLI.discover_stream_tasks([root], [m]).tasks
    assert [t.task_id for t in tasks] == ["zz", "mm", "aa", "late-fix"]
    stream = BlockFrozenStreamRunner(out_dir=tmp_path / "s", manifest_paths=[m], block_size=2)
    blocks = stream._blocks_of([t for t in reversed(tasks)], 0)
    assert [[r["task_id"] for r in b["tasks"]] for b in blocks] == [["zz", "mm"], ["aa", "late-fix"]]


def test_content_digest_skips_the_run_time_t0_baseline(tmp_path: Path) -> None:
    b = _bundle(tmp_path, "t")
    before = task_content_digest(b)
    (b / "t0_baseline").mkdir()
    (b / "t0_baseline" / "baseline.json").write_text("{}")
    (b / "hidden_eval_logs").mkdir()
    (b / "hidden_eval_logs" / "log.txt").write_text("x")
    assert task_content_digest(b) == before
    (b / "brief_hard.md").write_text("changed")
    assert task_content_digest(b) != before


# ── user manifests ───────────────────────────────────────────────────────────────────────────


def _staged(t: BlockTaskInput, snap: Any, stage_dir: Path) -> StagedTaskArtifacts:
    return StagedTaskArtifacts.from_dict({
        "task_id": t.task_id, "group_id": t.group_id, "task_time": t.task_time, "split": "DEV", "ok": True,
        "t0_passed": True, "hidden_quality": 1.0, "base_run_outcomes": [1.0], "parent_decision": {"action": "h0"},
        "b3_decision": {"agg_k": 1, "randomized": True, "features": {}},
    })


def test_user_manifest_init_add_and_a_stream_over_a_user_task(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    tasks = tmp_path / "my-tasks"
    one, two = _bundle(tasks, "fix-login", timestamp="2026-02-01T00:00:00Z"), _bundle(tasks, "fix-logout")
    _bundle(tasks, "fix-a"), _bundle(tasks, "fix-b")
    man = tmp_path / "my.json"
    assert evoh_cli_main(["task", "manifest", "init", "--out", str(man)]) == 0
    with pytest.raises(SystemExit, match="exists"):
        evoh_cli_main(["task", "manifest", "init", "--out", str(man)])
    assert evoh_cli_main(["task", "manifest", "add", str(man), "--dev", str(one), str(two)]) == 0
    assert evoh_cli_main(["task", "manifest", "add", str(man), "--dev", str(tasks / "fix-a"), str(tasks / "fix-b"),
                          "--group", "grp-pair"]) == 0
    capsys.readouterr()
    assert evoh_cli_main(["task", "manifest", "add", str(man), "--dev", str(one)]) == 0  # idempotent
    assert json.loads(capsys.readouterr().out)["unchanged"] == ["fix-login"]
    with pytest.raises(SystemExit, match="already in group"):
        evoh_cli_main(["task", "manifest", "add", str(man), "--dev", str(one), "--group", "grp-pair"])
    index = load_split_index([man])
    assert {t: (i.split, i.group_id) for t, i in index.infos.items()}["fix-a"] == (SplitKind.DEV, "grp-pair")
    assert len({index.get("fix-login").group_id, index.get("fix-logout").group_id, "grp-pair"}) == 3
    assert evoh_cli_main(["task", "manifest-summary", "--manifest", str(man)]) == 0
    assert json.loads(capsys.readouterr().out)["by_split"] == {"DEV": 4}

    supply = CLI.discover_stream_tasks([tasks], [man])
    stream = BlockFrozenStreamRunner(out_dir=tmp_path / "stream", manifest_paths=[man], block_size=2, parallel=1,
                                     clock=lambda: 1_000.0, exec_scope="evoh/exec/demo")
    rep = stream.run_stream(supply.tasks, _staged)
    assert rep["blocks"] == 2 and not rep["errors"]
    d = json.loads((tmp_path / "stream" / "stream.json").read_text())
    assert sorted(t["task_id"] for b in d["blocks"] for t in b["tasks"]) == ["fix-a", "fix-b", "fix-login", "fix-logout"]
    assert {t["group_id"] for b in d["blocks"] for t in b["tasks"] if t["task_id"] in ("fix-a", "fix-b")} == {"grp-pair"}


# ── stream wiring through the CLI ────────────────────────────────────────────────────────────


def _capture_stream(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    seen: dict[str, Any] = {}

    def run_stream(self: BlockFrozenStreamRunner, tasks: Any, runner: Any, **kw: Any) -> dict[str, Any]:
        self.define(tasks)
        seen.update(stream=self, runner=runner, tasks=[t.task_id for t in tasks])
        return {"arm_name": self.arm_name, "blocks": 0, "blocks_planned": 1, "partial": True, "spent_usd": 0.0, "errors": [],
                "p16_propensities_passed": True, "state_version": "v0000", "final_state_digest": "x"}

    monkeypatch.setattr(BlockFrozenStreamRunner, "run_stream", run_stream)
    return seen


def test_stream_cli_applies_allocation_settings_paths_and_records_metadata(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                         capsys: pytest.CaptureFixture[str]) -> None:
    seen = _capture_stream(monkeypatch)
    tasks = tmp_path / "tasks"
    _bundle(tasks, "u-1")
    man = write_synthetic_manifest(tmp_path / "m.json", ["u-1"])
    ws = tmp_path / "disk" / "ws"
    monkeypatch.delenv("EVOH_TMP_ROOT")
    cfg = _toml(tmp_path / "c.toml", f"""
[stream]
outcome_delta = 0.2
reexec_replicates = 3
step_cap = 77
[allocation]
lambda_cost = 0.11
exploration_epsilon = 0.21
visibility_lambda_cost = 0.07
default_agg_k = 2
stock_cost_usd = 0.09
[paths]
task_roots = ["tasks"]
manifests = ["m.json"]
tmp_root = "disk/tmp"
""")
    monkeypatch.setenv("EVOH_WORKSPACE_ROOT", str(ws))
    out = tmp_path / "s"
    assert evoh_cli_main(["stream", "--out-dir", str(out), "--mock", "--isolated-config", "--config", str(cfg), "--seed", "5"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["supply"]["tasks"] == 1 and summary["supply"]["skipped"] == []
    stream, runner = seen["stream"], seen["runner"]
    assert (runner.cfg.outcome_delta, runner.cfg.reexec_replicates, runner.cfg.step_cap, runner.cfg.stream_seed) == (0.2, 3, 77, 5)
    assert runner.cfg.stock_cost_usd == 0.09 and runner.deps.stock_cost_fn is None  # no registry roots: declared
    assert runner._stock_cost("u-1") == (0.09, "declared")
    assert (stream.b3.epsilon, stream.b3.lambda_cost, stream.b3.default_k, stream.visibility.lambda_cost) == (0.21, 0.11, 2, 0.07)
    assert runner.deps.toolchain is not None
    d = json.loads((out / "stream.json").read_text())
    ident, meta = d["identity"], d["metadata"]
    assert ident["schema"] == "evoh-b.stream/v4" and ident["b3_epsilon"] == 0.21 and "config_digest" not in ident
    assert ident["settings"]["stream"]["step_cap"] == 77 and "cap_usd" not in ident["settings"]["stream"]
    assert meta["config_sources"] == [str(cfg.resolve())]
    assert meta["settings_origin"]["seed"] == "flag" and meta["settings_origin"]["step_cap"] == "config"
    assert meta["run_paths"]["tmp_root"] == str((tmp_path / "disk" / "tmp").resolve()) and meta["run_paths"]["origin"]["tmp_root"] == "config"
    assert meta["workspace_root"] == str(stream.workspace_root)
    assert Path(stream.workspace_root) == (out / "ws").resolve()  # outside any repository: <out-dir>/ws
    assert (tmp_path / "disk" / "tmp").is_dir() and os.environ.get("TMPDIR") != str(tmp_path / "disk" / "tmp")  # restored
    # Metadata is not identity: the same stream resumes from another workspace root and records it.
    monkeypatch.setenv("EVOH_TMP_ROOT", str(tmp_path / "elsewhere"))
    assert evoh_cli_main(["stream", "--out-dir", str(out), "--mock", "--isolated-config", "--config", str(cfg), "--seed", "5"]) == 0
    capsys.readouterr()
    d2 = json.loads((out / "stream.json").read_text())
    assert d2["identity"] == ident and d2["metadata"]["run_paths"]["tmp_root"] == str((tmp_path / "elsewhere").resolve())
    from core.block_stream import definition_digest

    assert definition_digest(d2) == definition_digest(d)
    # A behaviour setting is identity: changing it refuses the resume.
    assert evoh_cli_main(["stream", "--out-dir", str(out), "--mock", "--isolated-config", "--config", str(cfg), "--seed", "6"]) == 2
    assert "different stream identity" in capsys.readouterr().out


def test_stock_cost_uses_registry_roots_when_configured(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[Any] = []

    class _E:
        def __init__(self, task_id: str, cost: float, arm: str) -> None:
            self.task_id, self.cost_usd, self.arm, self.run_id = task_id, cost, arm, f"{task_id}-{arm}"

    class _Reg:
        def entries(self) -> list[_E]:
            return [_E("t", 0.02, "stock"), _E("t", 0.04, "h0"), _E("t", 5.0, "main")]

    monkeypatch.setattr(CLI, "build_registry_from_roots", lambda roots, manifests: calls.append((roots, manifests)) or _Reg())
    assert CLI._stock_cost_fn([], []) is None
    fn = CLI._stock_cost_fn([tmp_path / "runs"], [tmp_path / "m.json"])
    assert fn("t") == (0.03, "registry:stock-runs(n=2)") and fn("other") is None and len(calls) == 1


# ── fitness, toolchain, run locations ────────────────────────────────────────────────────────


def test_initial_fitness_is_empty_unless_configured(tmp_path: Path) -> None:
    fv = load_initial_fitness_version()
    assert fv.version == "fit-v2:init" and not fv.admitted_features
    assert load_initial_fitness_version("").version == "fit-v2:init"
    with pytest.raises(FileNotFoundError):
        load_initial_fitness_version(tmp_path / "absent.json")
    import core.block_stream as BS
    import core.fitness as F

    assert not hasattr(BS, "INITIAL_FITNESS_VERSION_PATH")
    for name in ("DEFAULT_TASK_ROOTS", "DEFAULT_PROBE_EVAL_PATHS", "DEFAULT_REPORT_DIR"):
        assert not hasattr(F, name), name
    assert F.load_recorded_probe_results() == {}
    import inspect

    assert inspect.signature(F.build_selection_pools).parameters["pilot_dir"].default is None
    assert inspect.signature(F.fit_fitness_v2_on_registry).parameters["pilot_dir"].default is None
    assert inspect.signature(F.task_time_index).parameters["task_roots"].default == ()


def test_toolchain_from_config_else_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from core.tasks import discover_java_toolchain, toolchain_from_config

    def fake_tool(path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\nexit 0\n")
        path.chmod(0o755)
        return path

    fake_tool(tmp_path / "jdk" / "bin" / "javac")
    fake_tool(tmp_path / "maven" / "bin" / "mvn")
    cfg = load_config(_toml(tmp_path / "tc.toml", '[toolchain]\njava_home = "jdk"\nmvn = "maven/bin/mvn"\nm2_repo = "m2"\n'),
                      isolated=True)
    tc = toolchain_from_config(cfg)
    assert (tc.java_home, tc.mvn_bin, tc.m2_repo) == ((tmp_path / "jdk").resolve(), (tmp_path / "maven/bin/mvn").resolve(),
                                                      (tmp_path / "m2").resolve())
    assert discover_java_toolchain(m2_repo=tmp_path / "x", config=cfg).m2_repo == (tmp_path / "x").resolve()  # arguments win
    # Nothing configured: JAVA_HOME, mvn on PATH, ~/.m2/repository.
    monkeypatch.delenv("EVOH_CONFIG")
    monkeypatch.setenv("JAVA_HOME", str(tmp_path / "jdk"))
    monkeypatch.setenv("PATH", f"{tmp_path / 'maven' / 'bin'}:/usr/bin:/bin")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    env_tc = discover_java_toolchain(config=load_config(isolated=True))
    assert env_tc.java_home == (tmp_path / "jdk").resolve() and env_tc.mvn_bin == (tmp_path / "maven/bin/mvn").resolve()
    assert env_tc.m2_repo == (tmp_path / "home" / ".m2" / "repository").resolve()
    monkeypatch.setenv("PATH", "/nonexistent")
    with pytest.raises(RuntimeError, match=r"\[toolchain\] mvn"):
        discover_java_toolchain(config=load_config(isolated=True))
    # The research configuration's toolchain is what the session resolves (tests/conftest.py).
    research = load_config(RESEARCH, isolated=True).section("toolchain")
    monkeypatch.undo()
    assert str(discover_java_toolchain().m2_repo) == research["m2_repo"]


def test_run_locations_on_disk_configurable_and_never_tmp_by_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from core.editor_sandbox import _HELPERS_PY
    from core.launcher import JavaOpencodeLauncher, ensure_outside_repo_workspace_root
    from core.paths import ENV_VARS, resolve_run_paths, xdg_defaults

    for var in ENV_VARS.values():
        monkeypatch.delenv(var, raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.delenv("XDG_CACHE_HOME", raising=False)
    home = Path.home()
    rp = resolve_run_paths(resolve_config())
    assert rp.workspace_root == (home / ".local/share/evoh/ws").resolve() and rp.runs_root == (home / ".local/share/evoh/runs").resolve()
    assert rp.m2_local == (home / ".cache/evoh/m2").resolve() and rp.tmp_root == (home / ".cache/evoh/tmp").resolve()
    assert set(rp.origin.values()) == {"xdg-default"}
    assert all(not str(p).startswith("/tmp/") for p in xdg_defaults().values()) or str(home).startswith("/tmp/")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    assert resolve_run_paths(resolve_config()).workspace_root == (tmp_path / "data" / "evoh" / "ws").resolve()
    cfg = load_config(_toml(tmp_path / "p.toml", '[paths]\nworkspace_root = "disk/ws"\nm2_local = "disk/m2"\ntmp_root = "disk/tmp"\n'),
                      isolated=True)
    rp = resolve_run_paths(cfg)
    assert (rp.workspace_root, rp.m2_local, rp.tmp_root) == tuple((tmp_path / "disk" / x).resolve() for x in ("ws", "m2", "tmp"))
    assert set(rp.origin.values()) == {"config", "xdg-default"}
    monkeypatch.setenv("EVOH_WORKSPACE_ROOT", str(tmp_path / "env-ws"))
    rp = resolve_run_paths(cfg)
    assert rp.workspace_root == (tmp_path / "env-ws").resolve() and rp.origin["workspace_root"] == "env:EVOH_WORKSPACE_ROOT"
    # Inside a repository with .opencode/, workspaces move to <workspace_root>/<hash>, never /tmp/opencode/evoh-ws.
    inner = Path(__file__).resolve().parents[1] / "ws_test_inside"
    moved = ensure_outside_repo_workspace_root(inner)
    assert moved.parent == (tmp_path / "env-ws").resolve() and "evoh-ws" not in moved.parts
    outside = tmp_path / "out" / "ws"
    assert ensure_outside_repo_workspace_root(outside) == outside.resolve()
    monkeypatch.setenv("EVOH_WORKSPACE_ROOT", str(Path(__file__).resolve().parents[1] / "inside-ws"))
    with pytest.raises(ValueError, match="inside a repository"):
        ensure_outside_repo_workspace_root(inner)
    # Executor subprocesses get TMPDIR on the configured disk location; the editor helpers' Maven repo is not /tmp.
    monkeypatch.setenv("EVOH_TMP_ROOT", str(tmp_path / "exec-tmp"))
    launcher = JavaOpencodeLauncher.__new__(JavaOpencodeLauncher)
    from core.tasks import JavaToolchain

    launcher.toolchain = JavaToolchain(Path("/jdk"), Path("/mvn/bin/mvn"), Path("/m2"))
    env = launcher.executor_env(tmp_path / "m2run")
    assert env["TMPDIR"] == str((tmp_path / "exec-tmp").resolve()) and (tmp_path / "exec-tmp").is_dir()
    assert "/tmp/evoh-m2-local" not in _HELPERS_PY and 'XDG_CACHE_HOME' in _HELPERS_PY


# ── v4 identity and `config from-stream` ─────────────────────────────────────────────────────


@pytest.mark.skipif(not (LIVE_CHECK_STREAM / "stream.json").is_file(), reason="recorded live-check stream missing")
def test_config_from_stream_reproduces_the_recorded_v3_identity(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    before = (LIVE_CHECK_STREAM / "stream.json").read_bytes()
    out = tmp_path / "live-check.toml"
    assert evoh_cli_main(["config", "from-stream", str(LIVE_CHECK_STREAM), "--out", str(out)]) == 0
    res = json.loads(capsys.readouterr().out)
    assert res["identity_reproduced"] and res["identity_fields_differing"] == [], res
    assert (LIVE_CHECK_STREAM / "stream.json").read_bytes() == before  # read-only
    written = tomllib.loads(out.read_text())
    assert written["models"]["improver_author"] == "github-copilot/claude-opus-5.5#xhigh"
    assert written["stream"]["block_size"] == 1 and written["stream"]["executor_variant"] == "medium"
    assert "--seed-programs" in res["flags"] and "--forced-k 1" in res["flags"]
    recorded = json.loads(before)
    # The infrastructure epoch's configurable inputs (roles and toolchain) are the recorded ones.
    from core.infra_identity import infra_identity
    from core.paths import resolve_published_path
    from core.tasks import toolchain_from_config

    cfg = load_config(out, isolated=True)
    plan = json.loads((LIVE_CHECK_STREAM / "stream_report.json").read_text())["plan"]
    parts = CLI.stream_identity_parts(_stream_args(seed_programs=True), cfg, toolchain=toolchain_from_config(cfg))
    infra = infra_identity(roles=parts.effective_roles, toolchain=toolchain_from_config(cfg))
    assert infra["roles"] == plan["infra_identity"]["roles"]
    # Published observations use logical roots; resolve only the expected filesystem descriptions,
    # not the recorded stream identity, infrastructure stamp, or block membership.
    expected_toolchain = {k: str(resolve_published_path(plan["infra_identity"]["toolchain"][k], cfg=cfg))
                          for k in ("maven_home", "m2_repo")}
    assert {k: infra["toolchain"][k] for k in ("maven_home", "m2_repo")} == expected_toolchain

    # A v3 stream resumes through its v3 identity: copy only its definition and request its recorded tasks.
    sdir = tmp_path / "resume"
    sdir.mkdir()
    (sdir / "stream.json").write_bytes(before)
    stream = BlockFrozenStreamRunner(
        out_dir=sdir, arm_name=recorded["identity"]["arm"], block_size=parts.settings["block_size"], mechanisms=parts.mechanisms,
        infra_epoch=recorded["identity"]["infra_epoch"], repository="gson", b3_mode=parts.settings["b3_mode"],
        b3_epsilon=float(cfg.allocation["exploration_epsilon"]), identity=parts.identity_extra, legacy_identity=parts.legacy_identity,
        metadata={"config_sources": list(cfg.sources)})
    tasks = [BlockTaskInput(r["task_id"], r["group_id"], r["task_time"], SplitKind.DEV, r["band"], r["failure_class"],
                            {"bundle": "unused", "content_digest": r["content_digest"], "forced_k": r["forced_k"]}, r["task_type"])
             for b in recorded["blocks"] for r in b["tasks"]]
    d = stream.define(tasks)
    assert d["identity"] == recorded["identity"] and d["blocks"] == recorded["blocks"] and d["metadata"]["config_sources"]
    with pytest.raises(StreamDefinitionError, match="different stream identity"):
        BlockFrozenStreamRunner(out_dir=sdir, arm_name=recorded["identity"]["arm"], block_size=2, mechanisms=parts.mechanisms,
                                infra_epoch=recorded["identity"]["infra_epoch"], repository="gson",
                                identity=parts.identity_extra, legacy_identity=parts.legacy_identity).define(tasks)


def test_config_from_stream_round_trips_a_v4_stream(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                    capsys: pytest.CaptureFixture[str]) -> None:
    _capture_stream(monkeypatch)
    tasks = tmp_path / "tasks"
    _bundle(tasks, "u-1")
    man = write_synthetic_manifest(tmp_path / "m.json", ["u-1"])
    cfg = _toml(tmp_path / "c.toml", '[stream]\nrefine_rounds = 1\n[visibility]\nepsilon_min = 0.02\n[models]\n'
                                     'improver_author = "github-copilot/claude-opus-5.5#xhigh"\n')
    out = tmp_path / "s"
    argv = ["stream", "--out-dir", str(out), "--tasks-dir", str(tasks), "--manifest", str(man), "--isolated-config", "--config", str(cfg)]
    assert evoh_cli_main(argv) == 0
    capsys.readouterr()
    pinned = tmp_path / "pinned.toml"
    assert evoh_cli_main(["config", "from-stream", str(out), "--out", str(pinned)]) == 0
    res = json.loads(capsys.readouterr().out)
    assert res["identity_reproduced"] and res["infra_epoch"]["recorded"] == res["infra_epoch"]["this_host_and_code"]
    written = tomllib.loads(pinned.read_text())
    assert written["paths"]["task_roots"] == [str(tasks.resolve())] and written["visibility"]["epsilon_min"] == 0.02
    # The pinned file alone resumes the stream (its task roots and manifests are in it).
    assert evoh_cli_main(["stream", "--out-dir", str(out), "--isolated-config", "--config", str(pinned)]) == 0
    capsys.readouterr()


# ── held-out exposure record ─────────────────────────────────────────────────────────────────


def test_flagged_heldout_group_is_refused_as_vault() -> None:
    from core.assignment import (
        ExposureLedger,
        ExposureViolationError,
        TaskCandidate,
        assign_splits,
        group_tasks,
        load_heldout_exposure_flags,
    )

    record = REPO / "work" / "evoh-b" / "assignment" / "heldout-exposure.json"
    flags = load_heldout_exposure_flags(record)
    assert "grp-27875839ecfc" in flags
    candidates = [TaskCandidate(task_id=f"t-{i:02d}", repository="gson", presentation="hard", band="band",
                                timestamp=f"2024-01-{(i % 28) + 1:02d}T00:00:00Z", patch_id=f"p-{i}", normalized_diff_hash=f"n-{i}")
                  for i in range(20)]
    manifest = assign_splits(group_tasks(candidates), b"operator-held-test-secret-012345", protocol_id="flag-test",
                             min_tasks_per_block=10)
    ledger = ExposureLedger(manifest, flagged_groups=flags)
    with pytest.raises(ExposureViolationError, match="grp-27875839ecfc"):
        ledger.assert_vault_unused(["grp-27875839ecfc"])
    vault = manifest.groups_in_split(SplitKind.VAULT)[0].group_id
    ledger.assert_vault_unused([vault])  # an unflagged, unused VAULT group is fine

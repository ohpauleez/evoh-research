"""A8/B1 boundary scenarios. All bundles are synthetic DEV fixtures; zero providers.

Claims: snapshots do not mutate source state; creation/drafting executes no task
commands; setup failure prevents checks; checks are offline; harness scripts cannot
overwrite repository files; reports reach selection; metric trials use the median.
Container lifecycle/fault traces are mocked. Real isolation checks skip without a
working runtime (and real container checks need explicitly supplied pinned images).
"""
from __future__ import annotations

from dataclasses import replace
import json
import os
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from core import container_env as CE
from core import task_spec as TS
from core.container_env import ContainerSession
from core.kernel_sandbox import KernelSandboxUnavailable
from core.lang_profiles import load_profile
from core.launcher import JavaOpencodeLauncher, _workspace_git_diff
from core.projection import ProjectedTrace
from core.records import SignalStatus, SplitKind
from core.signals import init_base_repo, snapshot_text_files
from core.substrate_v2 import Install, apply_install_to_workspace, strip_install_from_workspace
from core.task_adapters import SpecLaunchAdapter, _command_view, command_brief
from core.task_cli import TaskCreationError, _export_git, create_command_task, validate_command_task
from core.task_spec import CommandRun, CommandTaskAssessor, CommandTaskError, command_task_digest, load_command_task, read_command_task, score_acceptance


IMAGE = "example.invalid/task@sha256:" + "a" * 64
SERVICE = "example.invalid/postgres@sha256:" + "b" * 64


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def bundle(tmp: Path, *, task_id: str = "task-one", **options) -> Path:
    b = tmp / task_id
    write(b / "workspace" / "app.py", "x = 1\n")
    write(b / "brief.md", "Investigate and deliver the result.\n")
    doc = {"schema": "evoh.task/v1", "task_id": b.name, "repository": "synthetic", "task_type": "command",
           "brief": "brief.md", "profile": "generic", "checks": [{"name": "unit", "command": "check-it"}],
           "acceptance": {"command": "accept-it", "score": "exit_code"}, **options}
    write(b / "task.json", json.dumps(doc))
    return b


def spec(b: Path):
    return load_command_task(b, group_id="synthetic", split=SplitKind.DEV)


def run(exit_code=0, output="", **kw):
    return CommandRun("acceptance", "cmd", exit_code, kw.get("timed_out", False), .01, output, kw.get("infra", False))


def git(repo: Path, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True).stdout


def fake_sandbox(calls: list, *, metric_values=(3, 100, 4), setup_exit=0):
    def execute(command, **kw):
        calls.append((command, kw))
        trial = kw.get("env", {}).get("EVOH_TRIAL")
        out = f"metric={metric_values[int(trial)-1]}\n" if trial else "ok\n"
        code = setup_exit if command[-1] == "setup-it" else 0
        return TS.SandboxResult(tuple(command), code, out, False, .01)
    return execute


def test_scripts_only_diff_and_exact_harness_exclusions(tmp_path):
    ws = tmp_path / "ws"
    write(ws / "scripts" / "real.py", "old\n")
    init_base_repo(ws)
    install = Install(tmp_path / "stage", "fp", {"scripts/helper.py": "helper\n"})
    written = apply_install_to_workspace(install, ws)
    write(ws / "scripts" / "real.py", "fixed\n")
    write(ws / "scripts" / "new.py", "new fix\n")
    strip_install_from_workspace(ws, written)
    diff = _workspace_git_diff(ws, delivered_paths=[p for ps in written.values() for p in ps])
    assert "scripts/real.py" in diff and "scripts/new.py" in diff
    assert "scripts/helper.py" not in diff


@pytest.mark.parametrize("collision", ["file", "symlink-parent", "directory"])
def test_script_collisions_refused_before_any_delivery(tmp_path, collision):
    ws = tmp_path / "ws"
    ws.mkdir()
    if collision == "symlink-parent":
        outside = tmp_path / "outside"
        outside.mkdir()
        (ws / "scripts").symlink_to(outside, target_is_directory=True)
    elif collision == "directory":
        (ws / "scripts" / "helper.py").mkdir(parents=True)
    else:
        write(ws / "scripts" / "helper.py", "repository-owned\n")
    install = Install(tmp_path / "stage", "fp", {"systemprompt.md": "must not be applied", "scripts/helper.py": "harness"})
    with pytest.raises(ValueError, match="collision"):
        apply_install_to_workspace(install, ws)
    assert not (ws / "AGENTS.md").exists()
    if collision == "file":
        assert (ws / "scripts/helper.py").read_text() == "repository-owned\n"


def test_junit_skips_not_failures_and_all_skipped_is_unknown(tmp_path):
    report = write(tmp_path / "report.xml", '<testsuite tests="6" failures="1" errors="0" skipped="1"/>')
    s = score_acceptance("junit_xml:*.xml", run(1), tmp_path)
    assert (s["passed"], s["total"], s["skipped"], s["score"]) == (4, 5, 1, .8)
    report.write_text('<testsuite tests="6" failures="0" skipped="6"/>')
    assert score_acceptance("junit_xml:*.xml", run(), tmp_path)["score"] is None
    report.write_text('<testsuite tests="6" failures="NaN"/>')
    assert score_acceptance("junit_xml:*.xml", run(), tmp_path)["score"] is None


@pytest.mark.parametrize("environment", [
    {"kind": "container", "image": "ubuntu:latest"},
    {"kind": "container", "image": IMAGE, "services": [{"name": "db", "image": "postgres:latest", "healthcheck": "true"}]},
    {"kind": "host-mounts", "mounts": [{"source": "/opt/tools", "target": "/work/override"}]},
    {"kind": "host-mounts", "mounts": [{"source": "/opt/tools", "target": "/opt/tools", "read_only": False}]},
    {"kind": "host-mounts", "network": {"checks": "services"}},
    {"kind": "container", "image": IMAGE, "network": {"checks": "host"}},
    {"kind": "container", "image": IMAGE, "setup_timeout_s": float("inf")},
])
def test_environment_schema_fails_closed(tmp_path, environment):
    b = bundle(tmp_path, environment=environment)
    with pytest.raises(CommandTaskError):
        read_command_task(b)


@pytest.mark.parametrize("relative", [".aws", ".aws/nested", ".AWS", ".kube", ".docker", ".ssh", ".gnupg",
                                     ".config", ".config/gh", ".config/gcloud", ".m2", ".cargo", ".gradle",
                                     ".env", "prod.env", "cluster.kubeconfig", "credentials.json", "ci/settings.xml"])
def test_credential_mount_source_files_and_directories_are_refused(tmp_path, relative):
    raw = {"mounts": [{"source": str(tmp_path / "home" / relative), "target": "/opt/toolchain"}]}
    with pytest.raises(CE.EnvironmentError, match="sensitive host mount source"):
        CE.validate_environment(raw)


@pytest.mark.parametrize("target", ["/opt/.aws", "/opt/.kube/config", "/opt/.config/gcloud", "/opt/user.key"])
def test_credential_mount_targets_are_refused(tmp_path, target):
    raw = {"mounts": [{"source": str(tmp_path / "tools"), "target": target}]}
    with pytest.raises(CE.EnvironmentError, match="sensitive host mount target"):
        CE.validate_environment(raw)


@pytest.mark.parametrize("which", ["source", "target"])
def test_mount_credential_symlink_alias_is_refused_without_reading_contents(tmp_path, which):
    credential_dir = tmp_path / "home/.aws"
    credential_dir.mkdir(parents=True)
    alias = tmp_path / "harmless-toolchain"
    alias.symlink_to(credential_dir, target_is_directory=True)
    mount = {"source": str(alias) if which == "source" else str(tmp_path / "tools"),
             "target": str(alias) if which == "target" else "/opt/toolchain"}
    with pytest.raises(CE.EnvironmentError, match=f"sensitive host mount {which}"):
        CE.validate_environment({"mounts": [mount]})


def test_ro_virtualenv_and_noncredential_cache_subdirectory_remain_allowed(tmp_path):
    mounts = [{"source": str(tmp_path / name), "target": f"/opt/tools{i}"}
              for i, name in enumerate((".venv", ".m2/repository", ".cargo/registry", ".gradle/caches"))]
    checked = CE.validate_environment({"mounts": mounts})
    assert len(checked["mounts"]) == 4 and all(m["read_only"] for m in checked["mounts"])


@pytest.mark.parametrize("environment", [
    {"env": {"AWS_SECRET_ACCESS_KEY": "AbCdEfGhIjKlMnOpQrStUvWxYz0123456789ABCD"}},
    {"env": {"PASSWORD": "real-production-password"}},
    {"env": {"PGPASSWORD": "real-production-password"}},
    {"env": {"PASSWORD": "pw"}},
    {"env": {"ORDINARY_VALUE": "ghp_" + "Ab12" * 10}},
    {"setup": "curl --password user:real-password https://example.invalid"},
    {"env": {"LOG_LEVEL": "<redacted:sensitive_field>"}},
    {"kind": "container", "image": IMAGE, "services": [{"name": "db", "image": SERVICE,
         "healthcheck": "pg_isready", "env": {"POSTGRES_PASSWORD": "real-production-password"}}]},
])
def test_environment_secrets_refused_before_task_json_is_written(tmp_path, environment):
    repo = tmp_path / "repo"
    write(repo / "app.py", "x\n")
    out = tmp_path / "tasks"
    with pytest.raises(TaskCreationError) as err:
        create_command_task(repo=repo, out_root=out, checks=["true"], accept="true", brief_text="test",
                            environment=environment)
    assert not list(out.rglob("task.json"))
    assert "real-production-password" not in str(err.value)
    assert "AbCdEfGh" not in str(err.value)


def test_public_postgres_fixture_placeholders_remain_unchanged():
    raw = {"kind": "container", "image": IMAGE, "env": {"PGPASSWORD": "example"},
           "services": [{"name": "db", "image": SERVICE, "healthcheck": "pg_isready -U postgres",
                         "env": {"POSTGRES_PASSWORD": "example"}}]}
    checked = CE.validate_environment(raw)
    assert checked["env"] == raw["env"]
    assert checked["services"][0]["env"] == raw["services"][0]["env"]


def test_redaction_failure_refuses_environment_instead_of_silently_rewriting(monkeypatch):
    monkeypatch.setattr(CE, "redact_capture", lambda _: SimpleNamespace(ok=False, value=None))
    with pytest.raises(CE.EnvironmentError, match="safely screened"):
        CE.validate_environment({"env": {"LOG_LEVEL": "debug"}})


def scope_supply(tmp: Path, commands: list[str]):
    from core.evoh_b_cli import discover_stream_tasks
    from core.user_manifest import add_dev_tasks, init_user_manifest

    root = tmp / "tasks"
    bundles = [bundle(root, task_id=f"scope-{i}", checks=[{"name": "unit", "command": command}])
               for i, command in enumerate(commands)]
    manifest = init_user_manifest(tmp / "manifest.json")
    add_dev_tasks(manifest, bundles)
    supply = discover_stream_tasks([root], [manifest])
    assert len(supply.tasks) == len(commands)
    return supply, manifest, root


@pytest.mark.parametrize("command,language", [("uv run pytest tests", "python"), ("npm test", "node"),
                                               ("go test ./...", "go"), ("cargo test", "rust")])
def test_new_generic_stream_infers_runner_scope_records_identity_and_resumes(tmp_path, monkeypatch, command, language):
    from core import task_adapters as TA
    from core.block_stream import BlockFrozenStreamRunner, definition_digest
    from core.evoh_b_cli import stream_profile_kwargs

    supply, manifest, root = scope_supply(tmp_path, [command])
    out = tmp_path / "stream"
    kw = stream_profile_kwargs(out, supply, supply.tasks)
    assert kw["profile"].name == "generic"
    assert kw["exec_scope"] == f"evoh/exec/{language}"
    assert kw["improver_scope"] == "evoh/improve/generic"
    runner = BlockFrozenStreamRunner(out_dir=out, manifest_paths=[manifest], task_roots=[root], **kw)
    definition = runner.define(supply.tasks)
    assert definition["identity"]["exec_scope"] == kw["exec_scope"]
    old_scope = {**definition, "identity": {**definition["identity"], "exec_scope": "evoh/exec/generic"}}
    assert definition_digest(definition) != definition_digest(old_scope)
    before = (out / "stream.json").read_bytes()
    monkeypatch.setattr(TA, "public_runner_exec_scope", lambda *a, **k: pytest.fail("resume attempted scope inference"))
    resumed_kw = stream_profile_kwargs(out, supply, supply.tasks)
    resumed = BlockFrozenStreamRunner(out_dir=out, manifest_paths=[manifest], task_roots=[root], **resumed_kw)
    assert resumed.define(supply.tasks) == definition
    assert (out / "stream.json").read_bytes() == before


@pytest.mark.parametrize("command", ["python3 -m unittest", "npm test", "go test ./...", "cargo test"])
def test_recorded_generic_stream_never_moves_scope_on_resume_or_append(tmp_path, monkeypatch, command):
    from core import task_adapters as TA
    from core.block_stream import BlockFrozenStreamRunner
    from core.evoh_b_cli import stream_profile_kwargs

    supply, manifest, root = scope_supply(tmp_path, [command])
    out = tmp_path / "legacy-stream"
    initial = BlockFrozenStreamRunner(out_dir=out, manifest_paths=[manifest], task_roots=[root],
        profile=load_profile("generic"), exec_scope="evoh/exec/generic", improver_scope="evoh/improve/generic")
    definition = initial.define(supply.tasks)
    monkeypatch.setattr(TA, "public_runner_exec_scope", lambda *a, **k: pytest.fail("historical scope was re-inferred"))
    kw = stream_profile_kwargs(out, supply, supply.tasks)
    assert kw["exec_scope"] == "evoh/exec/generic"
    again = BlockFrozenStreamRunner(out_dir=out, manifest_paths=[manifest], task_roots=[root], **kw)
    assert again.define(supply.tasks) == definition
    assert again.define(supply.tasks, append=True) == definition


@pytest.mark.parametrize("commands", [["python3 -m unittest", "npm test"], ["go test ./...", "cargo test"],
                                      ["python3 -m unittest", "unknown-runner --check"]])
def test_mixed_or_unknown_generic_task_scopes_do_not_borrow_one_language(tmp_path, commands):
    from core.evoh_b_cli import stream_profile_kwargs

    supply, _, _ = scope_supply(tmp_path, commands)
    assert stream_profile_kwargs(tmp_path / "stream", supply, supply.tasks)["exec_scope"] == "evoh/exec/generic"


def test_conflicting_checks_in_one_task_keep_the_generic_scope(tmp_path):
    from core.block_stream import BlockTaskInput
    from core.task_adapters import public_runner_exec_scope

    b = bundle(tmp_path, checks=[{"name": "python", "command": "python3 -m unittest"},
                                 {"name": "node", "command": "npm test"}])
    task = BlockTaskInput(b.name, "generated", 1, SplitKind.DEV, payload={"bundle": str(b)}, task_type="command")
    assert public_runner_exec_scope(task, load_profile("generic")) == "evoh/exec/generic"


def test_scope_inference_uses_public_markers_but_never_task_commands(tmp_path):
    from core.block_stream import BlockTaskInput
    from core.task_adapters import public_runner_exec_scope

    marker = tmp_path / "must-not-exist"
    b = bundle(tmp_path / "tasks", checks=[{"command": "unknown-wrapper check"}],
               environment={"setup": f"touch {marker}"}, acceptance={"command": f"touch {marker}"})
    write(b / "workspace/pyproject.toml", "[project]\nname = 'generated'\n")
    task = BlockTaskInput(b.name, "generated", 1, SplitKind.DEV, payload={"bundle": str(b)}, task_type="command")
    assert public_runner_exec_scope(task, load_profile("generic")) == "evoh/exec/python"
    assert not marker.exists()


def test_scope_inference_never_opens_non_dev_or_forced_historical_bundles(tmp_path, monkeypatch):
    from core import task_adapters as TA
    from core.block_stream import BlockTaskInput

    task = BlockTaskInput("unopened", "generated", 1, SplitKind.HOLDOUT,
                          payload={"bundle": str(tmp_path / "never-opened")}, task_type="command")
    monkeypatch.setattr(TA, "read_command_task", lambda *a: pytest.fail("non-DEV bundle was opened"))
    with pytest.raises(TA.UnsupportedTaskType, match="DEV-routed"):
        TA.public_runner_exec_scope(task, load_profile("generic"))
    assert TA.public_runner_exec_scope(task, "generic", recorded_scope="evoh/exec/generic") == "evoh/exec/generic"
    with pytest.raises(ValueError, match="disagree"):
        TA.public_runner_exec_scope(task, "generic", recorded_scope="evoh/exec/generic", forced_scope="evoh/exec/python")


def test_imported_published_state_preserves_known_historical_scopes(tmp_path, monkeypatch):
    from core import task_adapters as TA
    from core.block_stream import BlockFrozenStreamRunner
    from core.evoh_b_cli import stream_profile_kwargs

    supply, manifest, root = scope_supply(tmp_path, ["python3 -m unittest"])
    source_dir = tmp_path / "source"
    source = BlockFrozenStreamRunner(out_dir=source_dir, manifest_paths=[manifest], task_roots=[root],
        profile=load_profile("generic"), exec_scope="evoh/exec/generic", improver_scope="evoh/improve/generic")
    source.define(supply.tasks)
    original = (source_dir / "stream.json").read_bytes()
    state = source.current_dir()
    monkeypatch.setattr(TA, "public_runner_exec_scope", lambda *a, **k: pytest.fail("import was re-inferred"))
    out = tmp_path / "continued"
    kw = stream_profile_kwargs(out, supply, supply.tasks, from_state=state)
    assert kw["exec_scope"] == "evoh/exec/generic"
    continued = BlockFrozenStreamRunner(out_dir=out, manifest_paths=[manifest], task_roots=[root], from_state=state, **kw)
    definition = continued.define(supply.tasks)
    assert definition["identity"]["exec_scope"] == "evoh/exec/generic"
    assert (source_dir / "stream.json").read_bytes() == original


def test_initialized_state_without_identity_cannot_silently_infer_a_new_scope(tmp_path, monkeypatch):
    from core import task_adapters as TA
    from core.evoh_b_cli import stream_profile_kwargs

    supply, _, _ = scope_supply(tmp_path, ["python3 -m unittest"])
    out = tmp_path / "historical"
    write(out / "state/CURRENT", "v0000\n")
    monkeypatch.setattr(TA, "public_runner_exec_scope", lambda *a, **k: pytest.fail("historical state was re-inferred"))
    with pytest.raises(ValueError, match="explicit recovery/migration"):
        stream_profile_kwargs(out, supply, supply.tasks)
    write(out / "blocks/block-000/snapshot.json", json.dumps({"bank_scope": "evoh/exec/generic",
                                                             "improver_scope": "evoh/improve/generic"}))
    assert stream_profile_kwargs(out, supply, supply.tasks)["exec_scope"] == "evoh/exec/generic"


@pytest.mark.parametrize("identity", [{}, {"exec_scope": "evoh/exec/generic"},
                                      {"exec_scope": "", "improver_scope": "evoh/improve/generic"}])
def test_incomplete_recorded_scope_identity_is_not_replaced_by_inference(tmp_path, monkeypatch, identity):
    from core import task_adapters as TA
    from core.evoh_b_cli import stream_profile_kwargs

    supply, _, _ = scope_supply(tmp_path, ["python3 -m unittest"])
    out = tmp_path / "historical"
    write(out / "stream.json", json.dumps({"identity": identity}))
    monkeypatch.setattr(TA, "public_runner_exec_scope", lambda *a, **k: pytest.fail("invalid recorded identity was re-inferred"))
    with pytest.raises(ValueError, match="explicit recovery/migration"):
        stream_profile_kwargs(out, supply, supply.tasks)


def test_host_mounts_env_path_setup_online_then_checks_offline(tmp_path, monkeypatch):
    mount = tmp_path / "venv"
    write(mount / "bin" / "python", "tool bytes")
    env = {"kind": "host-mounts", "mounts": [{"source": str(mount), "target": "/opt/venv"}],
           "env": {"VIRTUAL_ENV": "/opt/venv"}, "path_prefix": ["/opt/venv/bin"], "setup": "setup-it"}
    b = bundle(tmp_path / "tasks", environment=env)
    calls = []
    monkeypatch.setattr(TS, "run_sandboxed", fake_sandbox(calls))
    a = CommandTaskAssessor(profile=load_profile("generic"))
    checks = a.run_checks(spec(b), b / "workspace")
    assert checks[0].status == SignalStatus.PASSED
    assert [c[0][-1] for c in calls] == ["setup-it", "check-it"]
    assert calls[0][1]["allow_network"] is True
    assert not calls[1][1].get("allow_network", False)
    assert calls[1][1]["ro_binds"] == [("/opt/venv", mount)]
    assert calls[1][1]["env"]["PATH"].startswith("/opt/venv/bin:")
    assert calls[1][1]["env"]["VIRTUAL_ENV"] == "/opt/venv"


def test_setup_failure_stops_all_checks(tmp_path, monkeypatch):
    b = bundle(tmp_path, environment={"setup": "setup-it"})
    calls = []
    monkeypatch.setattr(TS, "run_sandboxed", fake_sandbox(calls, setup_exit=1))
    with pytest.raises(TS.TaskSetupFailed, match="setup failed") as err:
        CommandTaskAssessor(profile=load_profile("generic")).run_checks(spec(b), b / "workspace")
    # Re-run once on the start state before it is called infrastructure; no check ever ran.
    assert [c[0][-1] for c in calls] == ["setup-it", "setup-it"]
    assert isinstance(err.value, KernelSandboxUnavailable) and err.value.infra_error
    assert len(err.value.attempts) == 2


def test_validation_binds_environment_digest_and_changed_mount_is_refused(tmp_path, monkeypatch):
    mount = tmp_path / "tool"
    write(mount / "bin" / "tool", "v1")
    b = bundle(tmp_path / "tasks", environment={"mounts": [{"source": str(mount), "target": "/opt/tool"}]})
    calls = []
    monkeypatch.setattr(TS, "run_sandboxed", fake_sandbox(calls))
    old = command_task_digest(b)
    result = validate_command_task(b)
    assert result["ok"] and result["environment_digest"].startswith("sha256:")
    assert old != result["digest"] == command_task_digest(b)
    assert json.loads((b / "task.json").read_text())["environment_digest"] == result["environment_digest"]
    write(mount / "bin" / "tool", "v2")
    calls.clear()
    with pytest.raises(KernelSandboxUnavailable, match="changed since validation"):
        CommandTaskAssessor(profile=load_profile("generic")).run_checks(spec(b), b / "workspace")
    assert calls == []


def test_dirty_untracked_snapshots_preserve_head_index_and_worktree(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "app.py", "committed\n")
    init_base_repo(repo)
    write(repo / "app.py", "staged\n")
    git(repo, "add", "app.py")
    write(repo / "app.py", "working\n")
    write(repo / "extra.txt", "untracked\n")
    head, index, state = git(repo, "rev-parse", "HEAD"), git(repo, "show", ":app.py"), git(repo, "status", "--porcelain")
    _export_git(repo, "HEAD", tmp_path / "snapshot", include_dirty=True, include_untracked=True)
    assert (tmp_path / "snapshot/app.py").read_text() == "working\n"
    assert (tmp_path / "snapshot/extra.txt").read_text() == "untracked\n"
    assert (head, index, state) == (git(repo, "rev-parse", "HEAD"), git(repo, "show", ":app.py"), git(repo, "status", "--porcelain"))
    with pytest.warns(UserWarning) as warns:
        source = _export_git(repo, "HEAD", tmp_path / "clean")
    assert len(warns) == 2 and len(source["warnings"]) == 2
    assert (tmp_path / "clean/app.py").read_text() == "committed\n"


@pytest.mark.parametrize("name", [".hidden", "prod.env", "SECRETS.yaml", "dir/.private", "cluster.kubeconfig"])
def test_untracked_hidden_or_sensitive_files_are_refused(tmp_path, name):
    repo = tmp_path / "repo"
    write(repo / "app.py", "x\n")
    init_base_repo(repo)
    write(repo / name, "not to be exported\n")
    with pytest.raises(TaskCreationError, match="refusing snapshot path"):
        _export_git(repo, "HEAD", tmp_path / "snapshot", include_untracked=True)


def test_recursive_submodules_export_recorded_state(tmp_path):
    leaf = tmp_path / "leaf"
    write(leaf / "leaf.py", "nested\n")
    init_base_repo(leaf)
    child = tmp_path / "child"
    write(child / "child.py", "child\n")
    init_base_repo(child)
    git(child, "-c", "protocol.file.allow=always", "submodule", "add", str(leaf), "nested")
    git(child, "commit", "-am", "synthetic nested submodule")
    parent = tmp_path / "parent"
    write(parent / "app.py", "parent\n")
    init_base_repo(parent)
    git(parent, "-c", "protocol.file.allow=always", "submodule", "add", str(child), "lib")
    git(parent, "commit", "-am", "synthetic submodule")
    git(parent, "-c", "protocol.file.allow=always", "submodule", "update", "--init", "--recursive")
    _export_git(parent, "HEAD", tmp_path / "snapshot", submodules=True)
    assert (tmp_path / "snapshot/lib/child.py").read_text() == "child\n"
    assert (tmp_path / "snapshot/lib/nested/leaf.py").read_text() == "nested\n"
    assert not list((tmp_path / "snapshot").rglob(".git"))


def test_creation_never_runs_model_authored_setup_or_acceptance(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    write(repo / "app.py", "x\n")
    init_base_repo(repo)
    monkeypatch.setattr(TS, "run_sandboxed", lambda *a, **k: pytest.fail("creation ran a task command"))
    monkeypatch.setattr(ContainerSession, "__enter__", lambda *a: pytest.fail("creation started a container"))
    result = create_command_task(repo=repo, out_root=tmp_path / "tasks", brief_text="draft", checks=["untrusted check"],
                                 accept="untrusted acceptance", environment={"kind": "container", "image": IMAGE,
                                 "setup": "untrusted setup"}, include_dirty=True, include_untracked=True)
    assert Path(result["bundle"]).is_dir()
    assert "environment_digest" not in json.loads((Path(result["bundle"]) / "task.json").read_text())


def test_snapshot_of_repository_subdirectory_and_in_repo_destination(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "sub/app.py", "committed\n")
    write(repo / "outside.py", "outside\n")
    init_base_repo(repo)
    write(repo / "sub/app.py", "working\n")
    write(repo / "sub/extra.py", "new\n")
    dest = repo / "sub/snapshot"
    _export_git(repo / "sub", "HEAD", dest, include_dirty=True, include_untracked=True)
    assert sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file()) == ["app.py", "extra.py"]
    assert (dest / "app.py").read_text() == "working\n"


@pytest.mark.parametrize("setting", ["filter.evil.clean", "tar.tar.command"])
def test_snapshot_does_not_execute_repository_configured_commands(tmp_path, setting):
    repo = tmp_path / "repo"
    write(repo / "app.py", "committed\n")
    write(repo / ".gitattributes", "*.py filter=evil\n")
    init_base_repo(repo)
    marker = tmp_path / "must-not-exist"
    git(repo, "config", setting, f"touch {marker}")
    git(repo, "config", "core.fsmonitor", f"touch {marker}")
    write(repo / "app.py", "working\n")
    with pytest.raises(TaskCreationError, match="refusing"):
        _export_git(repo, "HEAD", tmp_path / "snapshot", include_dirty=True)
    assert not marker.exists()


@pytest.mark.parametrize("allow,override", [(False, False), (True, False), (False, True)])
def test_build_ci_permissions_and_t0_guard_follow_task_rule(tmp_path, allow, override):
    # Only the explicit allow_build_edits flag lifts the rule (P8-L2); custom brief rules change wording only.
    b = bundle(tmp_path, allow_build_edits=allow, **({"profile_overrides": {"brief": {"rules": "Build maintenance is allowed."}}} if override else {}))
    s = spec(b)
    adapter = SpecLaunchAdapter(s, CommandTaskAssessor(), "command", load_profile("generic"))
    permissions = adapter.executor_permissions([{"action": "edit", "resource": "pom.xml", "effect": "deny"},
                                                {"action": "edit", "resource": ".evoh/**", "effect": "deny"}])
    resources = {p["resource"] for p in permissions}
    assert ".evoh/**" in resources
    assert ("pom.xml" in resources) == (not allow)
    assert (".github/*" in resources) == (not allow)
    flags = adapter._lane_flags(["package.json", ".github/workflows/ci.yml", "sub/pom.xml", "app.py"])
    assert bool(flags) == (not allow)
    if flags:
        assert len(flags) == 3
    if override:
        assert "not permitted for this task (enforced)" in command_brief(s, load_profile("generic"))


def test_new_symlink_ci_directory_cannot_bypass_the_production_t0_guard(tmp_path, monkeypatch):
    b = bundle(tmp_path / "tasks")
    s = spec(b)
    candidate = tmp_path / "candidate"
    shutil.copytree(s.public.workspace_dir, candidate)
    outside = tmp_path / "outside"
    write(outside / "ci.yml", "new CI policy")
    (candidate / ".github").symlink_to(outside, target_is_directory=True)
    profile = load_profile("generic")
    adapter = SpecLaunchAdapter(s, CommandTaskAssessor(profile=profile), "command", profile)
    monkeypatch.setattr(TS, "run_sandboxed", fake_sandbox([]))
    result = adapter.assess(SimpleNamespace(baseline_cache=lambda: tmp_path / "baseline"), candidate,
                            run_id="guard", run_dir=tmp_path / "run", baseline_files=snapshot_text_files(s.public.workspace_dir),
                            candidate_files=snapshot_text_files(candidate))
    assert result.mandatory_passed is False
    assert any("build/CI configuration edit: .github" in f for f in result.forbidden_edit_flags)


@pytest.mark.parametrize("direction,threshold,expected", [("min", 5, 1.0), ("max", 5, 0.0)])
def test_metric_three_trials_use_raw_median_not_best_or_mean(tmp_path, monkeypatch, direction, threshold, expected):
    b = bundle(tmp_path, acceptance={"command": "benchmark", "score": r"metric:metric=(\d+)",
                                    "direction": direction, "threshold": threshold, "trials": 3})
    calls = []
    monkeypatch.setattr(TS, "run_sandboxed", fake_sandbox(calls))
    result = CommandTaskAssessor(profile=load_profile("generic")).assess_hidden(spec(b), b / "workspace")
    assert result.details["median"] == 4
    assert result.details["metric"] == 4 and result.details["score"] == expected
    assert len(result.details["trials"]) == len(result.commands) == 3
    assert len({str(c[1]["work_dir"]) for c in calls}) == 3  # independent candidate copies


def test_one_ungradable_metric_trial_is_not_silently_discarded(tmp_path, monkeypatch):
    b = bundle(tmp_path, acceptance={"command": "benchmark", "score": r"metric:metric=(\d+)",
                                    "direction": "min", "threshold": 5, "trials": 3})
    execute = fake_sandbox([])
    def fake(command, **kw):
        result = execute(command, **kw)
        return replace(result, output="no metric") if kw.get("env", {}).get("EVOH_TRIAL") == "2" else result
    monkeypatch.setattr(TS, "run_sandboxed", fake)
    result = CommandTaskAssessor(profile=load_profile("generic")).assess_hidden(spec(b), b / "workspace")
    assert result.status == SignalStatus.INCONCLUSIVE and result.details["score"] is None


def test_report_reaches_real_launcher_runview_selection_and_acceptance(tmp_path, monkeypatch):
    import core.launcher as L

    b = bundle(tmp_path / "tasks", deliverable="report")
    s = spec(b)
    profile = load_profile("generic")
    adapter = SpecLaunchAdapter(s, CommandTaskAssessor(profile=profile), "command", profile)
    monkeypatch.setattr(TS, "run_sandboxed", fake_sandbox([]))
    class Gateway:
        def __init__(self, **kw):
            self.kw = kw
        def __enter__(self):
            return SimpleNamespace(ledger=None)
        def __exit__(self, *exc):
            pass
    def episode(**kw):
        write(kw["working_dir"] / "EVOH_REPORT.md", "# Result\nEvidence and recommendation.\n")
        return SimpleNamespace(projection=ProjectedTrace("evoh-trace-v1", "report", "fp", (), ()), stop_reason="completed",
                               exit_code=0, cost_usd=0, input_tokens=0, output_tokens=0, wall_seconds=.01, replayed=False,
                               scaffolding_sha256="fp")
    monkeypatch.setattr(L, "OpenCodeGatewayService", Gateway)
    monkeypatch.setattr(L, "run_episode", episode)
    monkeypatch.setattr(L, "ensure_outside_repo_workspace_root", lambda p: p)
    launcher = JavaOpencodeLauncher(_command_view(s), command_brief(s, profile), None, None, toolchain=None, adapter=adapter,
                                    workspace_root=tmp_path / "ws", baseline_cache_dir=tmp_path / "baseline",
                                    evaluate_hidden=True, split=SplitKind.DEV, hidden_log_dir=tmp_path / "hidden-logs")
    rv = launcher("task-one", Install(tmp_path / "stage", "fp", {}), "report", tmp_path / "run", 30)
    assert rv.ok and rv.delivered and rv.deliverable_text.startswith("# Result")
    assert (tmp_path / "run/EVOH_REPORT.md").read_text() == rv.deliverable_text
    assert "EVOH_REPORT.md" in (tmp_path / "run/deliverable.diff").read_text()
    assert launcher.hidden_signals_by_run["report"].findings[0]["score"] == 1.0
    report_path = rv.workspace_dir / "EVOH_REPORT.md"
    report_path.unlink()
    report_path.symlink_to(b / "brief.md")
    assert adapter.collect_deliverable(rv.workspace_dir, "")[0] is False


def fake_container_runtime(calls: list, *, fail_setup=False, timeout_check=False):
    def invoke(argv, timeout):
        args = argv[1:]
        calls.append(args)
        if timeout_check and args[0] == "exec" and args[-1] == "accept-it":
            raise subprocess.TimeoutExpired(argv, 1)
        code = 1 if fail_setup and args[0] == "exec" and args[-1] == "setup-it" else 0
        return CE.ContainerResult(code, "ok\n", False, .01)
    return invoke


def container_environment():
    return {"kind": "container", "image": IMAGE, "setup": "setup-it", "env": {"DATABASE_HOST": "db"},
            "services": [{"name": "db", "image": SERVICE, "healthcheck": "pg_isready"}]}


def test_container_service_setup_offline_grading_cleanup_trace(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(CE, "_runtime_call", fake_container_runtime(calls))
    b = bundle(tmp_path, environment=container_environment())
    a = CommandTaskAssessor(profile=load_profile("generic"), container_runtime="docker", layer_root=tmp_path / "layers")
    result = a.assess_hidden(spec(b), b / "workspace")
    assert result.details["score"] == 1
    assert sum(c[0] == "pull" for c in calls) == 0  # present by digest (inspect succeeds): never pulled again
    assert all("--pull" in c and c[c.index("--pull") + 1] == "never" for c in calls if c[0] == "run")
    runs = [c for c in calls if c[0] == "run"]
    setup_ctr = runs[0][runs[0].index("--name") + 1]
    setup = next(i for i, c in enumerate(calls) if c[0] == "exec" and c[-1] == "setup-it")
    acceptance = next(i for i, c in enumerate(calls) if c[0] == "exec" and c[-1] == "accept-it")
    # Setup ran once, in its own service-free container on the pristine copy, before any service started.
    assert sum(c[0] == "exec" and c[-1] == "setup-it" for c in calls) == 1 and calls[setup][-4] == setup_ctr
    assert not any("--network-alias" in c for c in calls[:setup])
    assert calls[acceptance][-4] != setup_ctr
    internal = next(c for c in calls if c[:2] == ["network", "create"] and "--internal" in c)
    task_run = runs[-1]
    assert task_run[task_run.index("--network") + 1] == internal[-1]
    assert sum(c[0] == "rm" for c in calls) == 3  # setup container, service, task container
    assert sum(c[:2] == ["network", "rm"] for c in calls) == 2  # docker setup bridge, private network
    assert not any("--publish" in c or "--privileged" in c or "--network=host" in c for c in calls)


def test_container_setup_failure_cleans_up_and_never_grades(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(CE, "_runtime_call", fake_container_runtime(calls, fail_setup=True))
    b = bundle(tmp_path, environment=container_environment())
    with pytest.raises(TS.TaskSetupFailed, match="setup failed"):
        CommandTaskAssessor(profile=load_profile("generic"), container_runtime="podman",
                            layer_root=tmp_path / "layers").assess_hidden(spec(b), b / "workspace")
    assert not any(c[0] == "exec" and c[-1] == "accept-it" for c in calls)
    assert sum(c[0] == "exec" and c[-1] == "setup-it" for c in calls) == 2  # re-run once on the start state
    assert sum(c[0] == "rm" for c in calls) == sum(c[0] == "run" for c in calls) == 2


def test_container_timeout_removes_entire_process_container(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(CE, "_runtime_call", fake_container_runtime(calls, timeout_check=True))
    env = container_environment()
    with ContainerSession(env, tmp_path, runtime="docker") as session:
        r = session.run("accept-it", 1)
        assert r.timed_out and session.closed
        with pytest.raises(KernelSandboxUnavailable, match="closed"):
            session.run("must-not-run", 1)
    assert sum(c[0] == "rm" for c in calls) == 2


def test_advisory_container_timeout_cannot_hide_a_later_mandatory_check(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(CE, "_runtime_call", fake_container_runtime(calls, timeout_check=True))
    b = bundle(tmp_path, environment=container_environment(), checks=[
        {"name": "advisory", "command": "accept-it", "mandatory": False},
        {"name": "mandatory", "command": "must-not-run", "mandatory": True}])
    a = CommandTaskAssessor(profile=load_profile("generic"), container_runtime="docker", layer_root=tmp_path / "layers")
    runs = a.run_checks(spec(b), b / "workspace")
    assert len(runs) == 2 and a.public_status(runs) == SignalStatus.INCONCLUSIVE
    assert not any(c[0] == "exec" and c[-1] == "must-not-run" for c in calls)


def test_container_cleanup_failure_is_reported_after_all_resources_attempted(tmp_path, monkeypatch):
    calls = []
    invoke = fake_container_runtime(calls)
    def fake(argv, timeout):
        result = invoke(argv, timeout)
        return CE.ContainerResult(1, "runtime failure", False, .01) if argv[1] == "rm" else result
    monkeypatch.setattr(CE, "_runtime_call", fake)
    with pytest.raises(KernelSandboxUnavailable, match="cleanup failed"):
        with ContainerSession(container_environment(), tmp_path, runtime="docker"):
            pass
    assert sum(c[0] == "rm" for c in calls) == 2
    assert sum(c[:2] == ["network", "rm"] for c in calls) == 1  # an assessment session has only its private network


def test_container_runtime_missing_never_falls_back_to_host(monkeypatch):
    monkeypatch.setattr(CE.shutil, "which", lambda _: None)
    with pytest.raises(KernelSandboxUnavailable, match="no host fallback"):
        CE.configured_runtime(SimpleNamespace(section=lambda _: {"container_runtime": "docker"}))


def test_container_daemon_failure_is_unknown_but_candidate_timeout_is_zero(tmp_path):
    result = CE.ContainerResult(1, "Error response from daemon: container xyz is not running", False, .1)
    assert result.infrastructure_error
    timeout = CE.ContainerResult(-1, "", True, .1)
    assert not timeout.infrastructure_error
    r = CommandRun("acceptance", "cmd", timeout.exit_code, timeout.timed_out, timeout.wall_s, timeout.output, False)
    assert score_acceptance("exit_code", r, tmp_path)["score"] == 0


def test_declared_virtualenv_runs_in_real_host_mount_sandbox(tmp_path):
    from core.kernel_sandbox import sandbox_mode
    try:
        sandbox_mode()
    except KernelSandboxUnavailable as exc:
        pytest.skip(str(exc))
    venv = tmp_path / "venv"
    subprocess.run([shutil.which("python3"), "-m", "venv", "--without-pip", str(venv)], check=True)
    b = bundle(tmp_path / "tasks", environment={"mounts": [{"source": str(venv), "target": "/opt/venv"}],
                  "path_prefix": ["/opt/venv/bin"], "env": {"VIRTUAL_ENV": "/opt/venv"},
                  "setup": "python -c 'import os; open(\"setup-net\", \"w\").write(os.readlink(\"/proc/self/ns/net\"))'"},
               checks=[{"name": "venv", "command": "python -c 'import sys, os; assert sys.prefix == \"/opt/venv\"; "
                        "assert os.readlink(\"/proc/self/ns/net\") != open(\"setup-net\").read()'"}])
    result = CommandTaskAssessor(profile=load_profile("generic")).run_checks(spec(b), b / "workspace")
    assert result[0].status == SignalStatus.PASSED, result[0].output


def test_real_postgres_container_acceptance_when_explicitly_configured(tmp_path):
    image = os.environ.get("EVOH_TEST_CONTAINER_IMAGE", "")
    postgres = os.environ.get("EVOH_TEST_POSTGRES_IMAGE", "")
    runtime = shutil.which(os.environ.get("EVOH_TEST_CONTAINER_RUNTIME", "podman"))
    if not runtime or not image or not postgres:
        pytest.skip("real container test needs a runtime and EVOH_TEST_CONTAINER_IMAGE/EVOH_TEST_POSTGRES_IMAGE digest-pinned images")
    try:
        ready = subprocess.run([runtime, "info"], capture_output=True, timeout=20)
    except (OSError, subprocess.SubprocessError) as exc:
        pytest.skip(f"container runtime unavailable: {exc}")
    if ready.returncode:
        pytest.skip("container runtime is not functional on this host")
    b = bundle(tmp_path, environment={"kind": "container", "image": image,
        "env": {"PGPASSWORD": "example"},
        "services": [{"name": "db", "image": postgres, "healthcheck": "pg_isready -U postgres",
                      "env": {"POSTGRES_PASSWORD": "example"}}]},
        acceptance={"command": "psql -h db -U postgres -c 'SELECT 1'", "score": "exit_code"})
    r = CommandTaskAssessor(profile=load_profile("generic"), container_runtime=runtime).assess_hidden(spec(b), b / "workspace")
    assert r.details["score"] == 1, r.details

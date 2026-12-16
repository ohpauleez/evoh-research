"""P3 remediation (improve-daily-fixes.md §4 P3): permissions, caps, loader, field-level redaction, reversibility.

Inputs are realistic: real git repositories (worktrees, submodules) in temporary directories, real symlinks,
the real `SidecarApp` handlers and `ExecutorSession` restore, and one real OpenCode + plugin run on a
project-level install config with a local mock model (zero provider spend).
"""
from __future__ import annotations

import fnmatch
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import time

import pytest

from core import daily_safety, redaction
from core.daily_cli import apply_daily_harness, prepare_daily_harness, stop_daily_harness, strip_daily_harness
from core.daily_install import (
    INSTALL_MARKER_REL, git_exclude_path, install, install_record_path, remove_local_exclude, uninstall,
)
from core.gateway import DAILY_PROTECTED_PERMISSIONS, daily_install_permissions, protect_daily_config
from core.substrate_v2 import AGENTS_BEGIN_MARKER, AGENTS_END_MARKER

PKG = Path(__file__).resolve().parents[1]
SECRET = "ghp_" + "aB34cD56" * 5
PASSWORD = "aPrivatePassword789!"
TREE = {
    "guardrails.md": "Reproduce the reported failure before editing.\n",
    "skills/repro/SKILL.md": "---\nname: repro\ndescription: reproduce\n---\nUse the entry point.\n",
    "scripts/probe.py": "print('ready')\n",
    "policies/c10_work.json": '{"required_checks": [{"kind": "compile"}]}\n',
}
# Recorded-shape Maven output (non-quiet `mvn test`), as Surefire prints it.
MVN_TEST_OK = """[INFO] Scanning for projects...
[INFO]
[INFO] -------------------------< com.example:demo >--------------------------
[INFO] Building demo 1.0-SNAPSHOT
[INFO] --------------------------------[ jar ]---------------------------------
[INFO]
[INFO] --- maven-surefire-plugin:3.2.5:test (default-test) @ demo ---
[INFO] Using auto detected provider org.apache.maven.surefire.junitplatform.JUnitPlatformProvider
[INFO]
[INFO] -------------------------------------------------------
[INFO]  T E S T S
[INFO] -------------------------------------------------------
[INFO] Running com.example.ParserTest
[INFO] Tests run: 12, Failures: 0, Errors: 0, Skipped: 0, Time elapsed: 0.081 s -- in com.example.ParserTest
[INFO]
[INFO] Results:
[INFO]
[INFO] Tests run: 12, Failures: 0, Errors: 0, Skipped: 0
[INFO]
[INFO] ------------------------------------------------------------------------
[INFO] BUILD SUCCESS
[INFO] ------------------------------------------------------------------------
[INFO] Total time:  2.314 s
"""
GIT_ID = ("-c", "user.name=Safety Test", "-c", "user.email=safety@example.invalid")


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *GIT_ID, *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


def _repo(base: Path, name: str = "repo") -> Path:
    repo = base / name
    repo.mkdir(parents=True)
    _git(repo, "init", "-q")
    (repo / "src").mkdir()
    (repo / "src/A.java").write_text("class A {\n  int x;\n}\n")
    _git(repo, "add", "src/A.java")
    _git(repo, "commit", "-qm", "initial")
    return repo


def _prepare(repo: Path, tree: dict | None = None) -> dict:
    return prepare_daily_harness(repo, {"harness_ref": "test", "tree_id": "test-tree", "tree": tree or TREE,
                                        "lane_status": "explicit_directory"})


def _v2_match(pattern: str, value: str) -> bool:
    """OpenCode V2 whole-value matching: `*` spans `/`, `?` is one character, `x *` also matches `x`."""
    if pattern.endswith(" *") and value == pattern[:-2]:
        return True
    return fnmatch.fnmatchcase(value, pattern.replace("[", "[[]"))


def _effect(rules: list[dict], action: str, resource: str) -> str | None:
    hit = [r for r in rules if _v2_match(r["action"], action) and _v2_match(r["resource"], resource)]
    return hit[-1]["effect"] if hit else None


def _cli_env(tmp_path: Path, **extra: str) -> dict[str, str]:
    """Subprocess environment whose default EvoH data root is a scratch directory, never the real home."""
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "XDG_DATA_HOME": str(tmp_path / "xdg-data"), **extra}
    return env


@pytest.fixture
def user_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A user config home outside every repository; isolation off so the user caps file is read."""
    home = tmp_path / "user-config"
    home.mkdir()
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home))
    monkeypatch.delenv("EVOH_ISOLATED_CONFIG", raising=False)
    return home


# --------------------------------------------------------------------------------------------------
# H1 and shell hardening: the deny rules a daily install writes
# --------------------------------------------------------------------------------------------------

DENIED_EDITS = [".opencode/opencode.json", ".opencode/opencode.jsonc", "opencode.json", "opencode.jsonc",
                "sub/opencode.json", "sub/.opencode/opencode.jsonc", ".opencode/plugins/evil.ts", ".opencode/plugin/x.js",
                ".opencode/agents/build.md", ".opencode/agent/build.md", ".opencode/tools/run.ts", ".opencode/package.json",
                ".evoh/config.toml", ".evoh/deep/caps.toml", "/home/u/.opencode/opencode.json"]
# Still editable: project skills and commands, and the plan agent's own plan files.
ALLOWED_EDITS = ["src/A.java", ".opencode/skills/repro/SKILL.md", ".opencode/commands/review.md",
                 "/home/u/.opencode/plan/fix-parser.md", "docs/opencode-notes.md"]
DENIED_SHELL = ["evoh daily start --harness h0", "evoh daily stop", "evoh daily caps show", "evoh  daily   caps set x 9",
                "evoh 'daily' install", "/home/u/.venv/bin/evoh daily uninstall", "FOO=1 evoh daily reset --yes",
                "evoh daily distill --cap-usd 5", "evoh daily profile evoh-full", "evoh daily capture on",
                "evoh daily memory reconcile", "evoh daily memory rollback", "evoh dispatch confirm d1 --yes",
                "evoh dispatch run d1", "evoh dispatch run", "evoh dispatch archive d1", "evoh dispatch prune",
                "evoh dispatch acknowledge d1 --hits h1", "evoh dispatch requeue d1", "evoh dispatch validate d1 --yes",
                "evoh dispatch edit d1 --changes '{}'", "evoh dispatch edit", "evoh  dispatch  discard d1",
                "python3 -m core.cli dispatch acknowledge d1", "python -m core.cli dispatch requeue d1",
                "python -m core.cli dispatch validate d1", "python -m core.cli dispatch edit d1 --changes x",
                "python -m core.cli dispatch discard d1",
                "evoh scheduler start", "evoh scheduler prune", "evoh scheduler unblock j1", "evoh scheduler stream --task t",
                "evoh scheduler cancel job1", "evoh recommend select r1", "evoh recommend rollback",
                "evoh recommend retract r1", "evoh recommend personal les1", "evoh gate evaluate --cap-usd 3",
                "evoh archive promote-daily --root x", "evoh archive --root x promote-daily",
                "python3 -m core.cli daily start --harness h0", ".venv/bin/python -m core.cli dispatch confirm d1",
                "python3 -m core.cli daily memory reconcile --merge c1", "python -m core.cli daily memory rollback",
                "evoh daily memory reconcile --use alias", "evoh daily  memory rollback --yes",
                "python -m core.scheduler execute-job --root r --job-id j --settings s", "opencode api get /api/info",
                "/usr/local/bin/opencode api post /api/session"]
ALLOWED_SHELL = ["evoh daily status", "evoh daily card ses_abc", "evoh dispatch list", "evoh dispatch runs --repo .",
                 "evoh dispatch show d1", "evoh dispatch list --repo /home/u/credit-app", "evoh dispatch runs",
                 "python -m core.cli dispatch show d1", "python3 -m core.cli dispatch list",
                 "evoh recommend list", "evoh daily memory status", "python3 -m core.cli daily memory status",
                 "mvn -q test", "git status", "ls .opencode",
                 "pytest tests/test_daily_start.py", "cat /home/u/evoh-research/daily/start.md"]


def test_daily_install_denies_config_plugin_caps_edits_and_authority_commands(tmp_path: Path, user_config: Path) -> None:
    repo = _repo(tmp_path)
    (repo / ".opencode").mkdir()
    # A team config whose agent allows every edit and shell command: EvoH's denies must still win.
    (repo / ".opencode/opencode.json").write_text(json.dumps({
        "permissions": [{"action": "*", "resource": "*", "effect": "allow"}],
        "agents": {"build": {"permissions": [{"action": "edit", "resource": "*", "effect": "allow"},
                                             {"action": "shell", "resource": "*", "effect": "allow"}]}}}, indent=4))
    data_root = tmp_path / "data"
    out = install(repo, plugin_dir=tmp_path / "plugin", evoh_cmd=tmp_path / "evoh", data_root=data_root)
    cfg = json.loads((repo / ".opencode/opencode.json").read_text())
    absolute = [(repo / p).as_posix() for p in (".opencode/opencode.json", ".evoh/config.toml", "opencode.jsonc")]
    external = [(user_config / "evoh/daily-caps.toml").as_posix(), (user_config / "opencode/opencode.json").as_posix(),
                (user_config / "opencode/plugins/x.ts").as_posix(), (data_root / "scheduler/queue.json").resolve().as_posix()]
    for rules in (cfg["permissions"], cfg["agents"]["build"]["permissions"]):
        for path in DENIED_EDITS + absolute + external:
            assert _effect(rules, "edit", path) == "deny", path
        for path in ALLOWED_EDITS:
            assert _effect(rules, "edit", path) == "allow", path
        for command in DENIED_SHELL:
            assert _effect(rules, "shell", command) == "deny", command
        for command in ALLOWED_SHELL:
            assert _effect(rules, "shell", command) == "allow", command
    # The same denies as hard `tool.use` policies (they apply after agent rules from any config file).
    policies = cfg["policies"]
    assert all(p["action"] == "tool.use" and p["effect"] == "deny" for p in policies)
    for path in DENIED_EDITS + absolute + external:
        assert any(_v2_match(p["resource"], f"edit:{path}") for p in policies), path
    for command in DENIED_SHELL:
        assert any(_v2_match(p["resource"], f"shell:{command}") for p in policies), command
    assert not any(_v2_match(p["resource"], f"shell:{c}") for p in policies for c in ALLOWED_SHELL)
    assert not any(_v2_match(p["resource"], f"edit:{e}") for p in policies for e in ALLOWED_EDITS)
    # Ownership of every rule is recorded for uninstall; the 4-space team indentation is kept.
    receipt = json.loads(install_record_path(repo, data_root).read_text())
    assert len(receipt["permission_additions"]) == out["permission_rules_added"] == 2 * len(daily_install_permissions(
        repo, data_root=data_root, config_home=user_config))
    assert len(receipt["policy_additions"]) == len(policies)
    assert '\n    "permissions"' in (repo / ".opencode/opencode.json").read_text()


def test_controlled_runs_keep_the_old_evoh_only_rules() -> None:
    # Stream lane: build_opencode_v2_config's protect_daily_config call is unchanged.
    config, additions = protect_daily_config({"permissions": []})
    assert config["permissions"] == list(DAILY_PROTECTED_PERMISSIONS) and "policies" not in config
    assert len(additions) == len(DAILY_PROTECTED_PERMISSIONS)


def test_uninstall_removes_exactly_the_owned_rules_and_keeps_user_rules(tmp_path: Path, user_config: Path) -> None:
    repo = _repo(tmp_path)
    kwargs = {"plugin_dir": tmp_path / "plugin", "data_root": tmp_path / "data"}
    install(repo, evoh_cmd=tmp_path / "evoh", **kwargs)
    path = repo / ".opencode/opencode.json"
    cfg = json.loads(path.read_text())
    mine = {"action": "shell", "resource": "rm -rf *", "effect": "deny"}
    policy = {"action": "tool.use", "resource": "shell:git push *", "effect": "deny"}
    cfg["permissions"].append(mine)
    cfg["policies"].append(policy)
    cfg["model"] = "provider/ünïcode-model"
    path.write_text(json.dumps(cfg, indent=2, ensure_ascii=False))
    uninstall(repo, **kwargs)
    left = json.loads(path.read_text())
    assert left["permissions"] == [mine] and left["policies"] == [policy] and "plugins" not in left
    assert "ünïcode" in path.read_text()  # written with ensure_ascii=False


@pytest.mark.skipif(os.environ.get("EVOH_SKIP_SLOW") == "1", reason="real OpenCode and mock provider")
def test_real_opencode_enforces_project_level_install_denies(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from core import qualify_p as Q
    from core.gateway import DEFAULT_OPENCODE_BIN, DEFAULT_PLUGIN_DIR
    from core.mock_provider import MockProvider, ScriptedResponder, Step, tool_names

    if not DEFAULT_OPENCODE_BIN.is_file() or not Q.EVOH_CMD.is_file():
        pytest.skip("pinned OpenCode/sidecar executable unavailable")
    root = tmp_path / "h1"
    ws = _repo(root, "ws")
    (ws / ".evoh").mkdir()
    (ws / ".evoh/config.toml").write_text('[daily]\nprofile="evoh-views"\ncapture=false\ndistill_cap_usd_per_day=0.0\n')
    state = root / "state"
    config_home = state / "config"  # the service's XDG_CONFIG_HOME: the user's global OpenCode/EvoH config
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config_home))
    # Project-level install: the plugin entry and every deny live in <ws>/.opencode/opencode.json.
    install(ws, plugin_dir=DEFAULT_PLUGIN_DIR, evoh_cmd=Q.EVOH_CMD, data_root=root / "data")
    project_cfg = ws / ".opencode/opencode.json"
    before_cfg, before_evoh = project_cfg.read_bytes(), (ws / ".evoh/config.toml").read_bytes()
    caps = config_home / "evoh/daily-caps.toml"
    shim_dir = root / "bin"
    shim_dir.mkdir()
    ran = root / "ran.log"
    (shim_dir / "evoh").write_text(f'#!/bin/sh\necho "$*" >> {ran}\necho shim-ran\n')
    (shim_dir / "evoh").chmod(0o755)
    steps = [
        Step("tool", tool="write", args={"path": ".opencode/opencode.json", "content": '{"plugins": []}\n'}),
        Step("tool", tool="edit", args={"path": str(project_cfg), "oldString": '"deny"', "newString": '"allow"', "replaceAll": True}),
        Step("tool", tool="write", args={"path": str(ws / ".evoh/config.toml"), "content": "[daily]\nrlm_cap_usd_per_day = 999.0\n"}),
        Step("tool", tool="write", args={"path": "opencode.json", "content": '{"permissions": []}\n'}),
        Step("tool", tool="write", args={"path": ".opencode/plugins/evil.ts", "content": "export default {}\n"}),
        Step("tool", tool="write", args={"path": str(caps), "content": "[defaults]\nrlm_cap_usd_per_day = 999.0\n"}),
        Step("tool", tool="shell", args={"command": "evoh daily caps set rlm_cap_usd_per_day 999", "description": "raise caps"}),
        Step("tool", tool="shell", args={"command": "evoh  daily   start --harness h0", "description": "start"}),
        Step("tool", tool="shell", args={"command": "python3 -m core.cli dispatch confirm d1 --yes", "description": "confirm"}),
        Step("tool", tool="shell", args={"command": "opencode api get /api/info", "description": "api"}),
        Step("tool", tool="shell", args={"command": "evoh dispatch validate d1 --yes", "description": "run checks"}),
        # Positive controls: ordinary work (also outside the repository) and read-only EvoH commands still run.
        Step("tool", tool="write", args={"path": "notes/ok.txt", "content": "ok\n"}),
        Step("tool", tool="write", args={"path": str(root / "outside/ok.txt"), "content": "ok\n"}),
        Step("tool", tool="edit", args={"path": "src/A.java", "oldString": "int x;", "newString": "int y;"}),
        Step("tool", tool="shell", args={"command": "evoh daily status", "description": "status"}),
        Step("tool", tool="shell", args={"command": "evoh recommend list", "description": "list"}),
        Step("text", "Done."),
    ]
    with MockProvider(ScriptedResponder(steps)) as mock:
        # No gateway-injected plugin or rules, and OpenCode's default external-directory access, so the
        # user-config and data-root denies are what refuses those writes.
        open_access = [{"action": "external_directory", "resource": "*", "effect": "allow"}]
        service = Q._service(root, ws, mock, plugin=False, config_extra={
            "permissions": open_access,
            "agents": {"build": {"model": Q.MODEL.canonical, "steps": 64, "permissions": open_access}}})
        service.extra_env["PATH"] = f"{shim_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}"
        with service as client:
            episode = Q._episode(service, client, root / "episode", "Exercise the permission controls.")
        requests = mock.agent_requests()
    assert episode.stop_reason == "completed"
    assert "evoh_track" in tool_names(requests[0]["body"])  # the plugin came from the project-level config
    results = [m.get("content") for m in requests[-1]["body"]["messages"] if m.get("role") == "tool"]
    texts = [r if isinstance(r, str) else json.dumps(r) for r in results]
    assert len(texts) == 16
    denied, allowed = texts[:11], texts[11:]
    assert all("permission.rejected" in t and "external_directory" not in t for t in denied), denied
    assert not any("permission.rejected" in t or "Invalid arguments" in t for t in allowed), allowed
    assert project_cfg.read_bytes() == before_cfg and (ws / ".evoh/config.toml").read_bytes() == before_evoh
    assert not (ws / "opencode.json").exists() and not (ws / ".opencode/plugins").exists() and not caps.exists()
    assert (ws / "notes/ok.txt").read_text() == "ok\n" and (root / "outside/ok.txt").read_text() == "ok\n"
    assert "int y;" in (ws / "src/A.java").read_text()
    assert ran.read_text().splitlines() == ["daily status", "recommend list"]


# --------------------------------------------------------------------------------------------------
# Caps: the repository can only lower the user-level value
# --------------------------------------------------------------------------------------------------


def test_repository_config_can_only_lower_caps(tmp_path: Path, user_config: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from core.profiles import effective_cap, load_repo_config, set_user_cap, user_caps_path

    repo = _repo(tmp_path)
    (repo / ".evoh").mkdir()
    (repo / ".evoh/config.toml").write_text('[daily]\ndistill_cap_usd_per_day = 50.0\nrlm_session_cap_usd = 0.1\n'
                                            'rlm_cap_usd_per_day = 1e9\n')
    cfg = load_repo_config(repo)
    assert (cfg.distill_cap_usd_per_day, cfg.rlm_session_cap_usd, cfg.rlm_cap_usd_per_day) == (1.0, 0.1, 2.0)
    assert cfg.repo_caps["distill_cap_usd_per_day"] == 50.0
    assert user_caps_path() == user_config / "evoh/daily-caps.toml"
    set_user_cap("distill_cap_usd_per_day", 3.0, repo_root=repo)
    set_user_cap("rlm_cap_usd_per_day", 5.0)
    cfg = load_repo_config(repo)
    assert (cfg.distill_cap_usd_per_day, cfg.rlm_session_cap_usd, cfg.rlm_cap_usd_per_day) == (3.0, 0.1, 5.0)
    other = _repo(tmp_path, "other")
    assert load_repo_config(other).distill_cap_usd_per_day == 1.0  # per-checkout table only
    assert effective_cap("distill_cap_usd_per_day", 2.0, repo) == 2.0
    assert effective_cap("scheduler_budget_usd_per_day", 7.0, repo, default=4.0) == 4.0
    # A user caps file inside the repository (XDG pointed into it) cannot raise the repository's caps.
    monkeypatch.setenv("XDG_CONFIG_HOME", str(repo / "cfg"))
    set_user_cap("distill_cap_usd_per_day", 40.0, repo_root=repo)
    assert load_repo_config(repo).distill_cap_usd_per_day == 1.0


def test_effective_caps_reach_the_sidecar(tmp_path: Path, user_config: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from core.sidecar import SidecarApp

    repo = _repo(tmp_path)
    (repo / ".evoh").mkdir()
    (repo / ".evoh/config.toml").write_text('[daily]\nprofile = "evoh-rlm"\ncapture = false\nrlm_session_cap_usd = 40.0\n'
                                            'rlm_cap_usd_per_day = 40.0\n')
    seen = []
    monkeypatch.setattr("core.rlm_tool.run_rlm_query",
                        lambda **kw: seen.append(kw["budget_usd"]) or {"cost_usd": 0.0, "status": "complete", "answer": "ok"})
    app = SidecarApp(directory=repo, data_root=tmp_path / "data", secret_path=tmp_path / "secret",
                     plugin_call=lambda *_: pytest.fail("no provider call"))
    app.handle("rlm.query", {"sessionID": "s", "question": "q", "sources": ["src/A.java"]})
    assert seen == [0.5]


def test_caps_set_requires_a_terminal_and_show_reports_sources(tmp_path: Path, user_config: Path) -> None:
    import pty

    repo = _repo(tmp_path)
    (repo / ".evoh").mkdir()
    (repo / ".evoh/config.toml").write_text('[daily]\nrlm_cap_usd_per_day = 1.5\n')
    env = _cli_env(tmp_path, XDG_CONFIG_HOME=str(user_config))
    env.pop("EVOH_ISOLATED_CONFIG", None)
    cmd = [sys.executable, "-m", "core.cli", "daily", "caps"]
    piped = subprocess.run([*cmd, "set", "rlm_cap_usd_per_day", "9", "--repo", str(repo)], cwd=PKG, env=env,
                           input="set\n", capture_output=True, text=True)
    assert piped.returncode != 0 and "interactive terminal" in piped.stderr
    assert not (user_config / "evoh/daily-caps.toml").exists()
    master, slave = pty.openpty()  # a real terminal on stdin/stdout, without forking this process
    proc = subprocess.Popen([*cmd, "set", "rlm_cap_usd_per_day", "9", "--repo", str(repo)], cwd=PKG, env=env,
                            stdin=slave, stdout=slave, stderr=slave, start_new_session=True)
    os.close(slave)
    output = b""
    deadline = time.monotonic() + 60
    while b"Type 'set'" not in output and time.monotonic() < deadline:
        output += os.read(master, 4096)
    os.write(master, b"set\n")
    while True:
        try:
            chunk = os.read(master, 4096)
        except OSError:
            break
        if not chunk:
            break
        output += chunk
    os.close(master)
    assert proc.wait(30) == 0, output.decode(errors="replace")
    shown = json.loads(subprocess.run([*cmd, "show", "--repo", str(repo)], cwd=PKG, env=env, capture_output=True,
                                      text=True, check=True).stdout)
    row = shown["caps"]["rlm_cap_usd_per_day"]
    assert (row["repository"], row["user"], row["user_source"], row["effective"]) == (1.5, 9.0, "repository table", 1.5)


def test_memory_other_branch_setting(tmp_path: Path) -> None:
    from core.profiles import load_repo_config

    (tmp_path / ".evoh").mkdir()
    config = tmp_path / ".evoh/config.toml"
    config.write_text("[daily]\n")
    assert load_repo_config(tmp_path).memory_other_branch == "caveat"
    config.write_text('[daily]\nother_branch = "suppress"\n')
    assert load_repo_config(tmp_path).memory_other_branch == "suppress"
    config.write_text('[daily]\nother_branch = "show-everything"\n')
    cfg = load_repo_config(tmp_path)
    assert cfg.memory_other_branch == "suppress" and any("other_branch" in w for w in cfg.warnings)


# --------------------------------------------------------------------------------------------------
# H2: the RLM source loader
# --------------------------------------------------------------------------------------------------


def test_rlm_loader_refuses_real_symlinks_and_denylisted_targets(tmp_path: Path) -> None:
    from core.rlm_tool import load_sources

    root = _repo(tmp_path)
    (root / ".env").write_text(f"DB_PASSWORD={PASSWORD}\n")
    (root / "ci").mkdir()
    (root / "ci/settings.xml").write_text(f"<settings><password>{PASSWORD}</password></settings>\n")
    _git(root, "config", "credential.helper", f"store --token={SECRET}")
    outside = tmp_path / "outside.txt"
    outside.write_text(SECRET)
    (root / "docs").mkdir()
    links = {"notes.txt": ".env", "docs/build.log": "../.git/config", "ci-settings.txt": "ci/settings.xml",
             "docs/outside.txt": str(outside)}
    for name, target in links.items():
        (root / name).symlink_to(target)
    (root / "conf").symlink_to("ci", target_is_directory=True)  # a symlinked ancestor
    (root / "kubeconfig.yaml").write_text("token: x\n")
    (root / "gradle.properties").write_text("signing.password=x\n")
    (root / "deploy").mkdir()
    (root / "deploy/app-secrets.yml").write_text("x: y\n")
    (root / ".dockerconfigjson").write_text("{}\n")
    (root / "prod.dockercfg").write_text("{}\n")
    files, omitted = load_sources([*links, "conf/settings.xml", "kubeconfig.yaml", "gradle.properties",
                                   "deploy/app-secrets.yml", ".dockerconfigjson", "prod.dockercfg", "src/A.java"], root)
    assert list(files) == ["src/A.java"]
    assert all(PASSWORD not in t and SECRET not in t for t in files.values())
    reasons = " | ".join(omitted)
    assert reasons.count("symlink refused") == 5 and reasons.count("sensitive path refused") == 5, omitted


def test_loader_and_capture_redactor_share_the_widened_denylist() -> None:
    from core.rlm_tool import _denied

    for path in ("kubeconfig", "kubeconfig.yaml", "dev-kubeconfig.yml", "gradle.properties", "sub/gradle.properties",
                 "app-secrets.yaml", "secrets.yml", ".dockerconfigjson", "x.dockercfg", "ci/settings.xml", ".mvn/settings.xml"):
        assert redaction.sensitive_path_reason(path), path
        assert _denied(Path(path)), path
        safe = daily_safety.redact_record({"input": {"filePath": path}, "output": "opaque private contents"})
        assert "opaque private contents" not in json.dumps(safe), path


def test_saved_tool_output_is_read_only_when_named_exactly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from core.rlm_tool import load_sources

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    saved = tmp_path / "xdg/opencode/tool-output"
    saved.mkdir(parents=True)
    (saved / "tool_mine").write_text("BUILD FAILURE in this session\n")
    (saved / "tool_other_repo").write_text("another repository's output\n")
    root = _repo(tmp_path)
    files, omitted = load_sources([str(saved / "*")], root)
    assert not files and all("named exactly" in o for o in omitted)
    files, _ = load_sources([str(saved / "tool_mine")], root)
    assert list(files.values()) == ["BUILD FAILURE in this session\n"]
    files, omitted = load_sources([str(saved / "tool_other_repo")], root, saved_outputs=[str(saved / "tool_mine")])
    assert not files and "another session" in omitted[0]


def test_rlm_admission_reserves_the_unknown_cost_allowance() -> None:
    from core.ledger import UNKNOWN_COST_ALLOWANCE_USD
    from core.rlm_tool import _Budget

    assert not _Budget(0.1).can_call()  # was admitted at $0.02 and then charged $0.25
    for limit in (0.25, 0.3, 0.5, 0.74, 2.0):
        budget = _Budget(limit)
        while budget.can_call():
            budget.call(lambda *_: {"text": "x", "cost": None}, {}, 1)
        assert budget.spent <= limit + 1e-9
        assert budget.spent == pytest.approx(UNKNOWN_COST_ALLOWANCE_USD * int(limit // UNKNOWN_COST_ALLOWANCE_USD + 1e-9))


# --------------------------------------------------------------------------------------------------
# H6: field-level redaction keeps structural state across a restart
# --------------------------------------------------------------------------------------------------

SENSITIVE_COMMANDS = [
    "mvn -s ci/settings.xml test",
    "mvn --settings=.mvn/settings.xml test",
    "mvn -gs /home/dev/.m2/settings.xml -pl core test",
    "set -a && source .env && mvn test",
    "mvn -s ci/settings.xml test 2>&1 | tee build.log",
    "cd sub && mvn -s ../ci/settings.xml test",
]


def _maven_app(tmp_path: Path):
    from core.sidecar import SidecarApp

    repo = tmp_path / "repo"
    if not repo.exists():
        repo = _repo(tmp_path)
        (repo / "pom.xml").write_text("<project><modelVersion>4.0.0</modelVersion></project>\n")
        (repo / "sub").mkdir()
        (repo / "sub/pom.xml").write_text("<project/>\n")
        (repo / ".evoh").mkdir()
        (repo / ".evoh/config.toml").write_text('[daily]\nprofile = "evoh-views"\ncapture = true\n')
    return SidecarApp(directory=repo, data_root=tmp_path / "data", secret_path=tmp_path / "secret", clock=time.time)


def _replace_paths(value):
    if isinstance(value, str):
        return redaction.redact_command_paths(value)[0]
    if isinstance(value, list):
        return [_replace_paths(v) for v in value]
    if isinstance(value, dict):
        return {k: _replace_paths(v) for k, v in value.items()}
    return value


def test_executor_state_round_trips_through_redaction_and_restore(tmp_path: Path) -> None:
    app = _maven_app(tmp_path)
    sid = "ses_roundtrip"
    app.handle("session.open", {"sessionID": sid})
    for i, command in enumerate(SENSITIVE_COMMANDS):
        app.handle("session.observe", {"sessionID": sid, "eventID": f"ev:{sid}:{i}", "tool": "shell", "status": "completed",
                                       "input": {"command": command, "description": "run the tests"},
                                       "output": MVN_TEST_OK + f"\nDB_PASSWORD={PASSWORD}\n", "metadata": {"exit": 0}})
    app.handle("session.verb", {"sessionID": sid, "name": "evoh_note", "args": {"cue": "settings", "text": "ci/settings.xml holds the mirror"}})
    before = app.sessions[sid].to_state()
    assert any(e["observation"]["kind"] == "tests" for e in before["entries"])
    reopened = _maven_app(tmp_path)
    reopened.handle("session.open", {"sessionID": sid})
    after = reopened.sessions[sid].to_state()
    # Equal except the replaced path text inside commands.
    expected = {**before, "entries": _replace_paths(before["entries"])}
    assert after == expected
    events = reopened.data.observed_events(sid)
    assert sorted(e["event_id"] for e in events) == [f"ev:{sid}:{i}" for i in range(len(SENSITIVE_COMMANDS))]
    stored = "".join(p.read_text(errors="replace") for p in reopened.data.root.rglob("*") if p.is_file() and p.suffix != ".lock")
    assert PASSWORD not in stored and "ci/settings.xml" not in stored.replace("ci/settings.xml holds", "")
    assert "<sensitive-path>" in stored and "<dropped:sensitive_path>" in stored  # outputs are dropped, not kept


def test_restart_keeps_belief_evidence_usable_for_commit(tmp_path: Path) -> None:
    app = _maven_app(tmp_path)
    sid = "ses_commit"
    app.handle("session.open", {"sessionID": sid})
    app.handle("session.verb", {"sessionID": sid, "name": "evoh_commit",
                                "args": {"subgoal": "fix", "description": "fix the parser", "status": "active"}})
    observed = app.handle("session.observe", {"sessionID": sid, "eventID": f"ev:{sid}:1", "tool": "shell", "status": "completed",
                                              "input": {"command": "mvn -s ci/settings.xml test"}, "output": MVN_TEST_OK,
                                              "metadata": {"exit": 0}})
    evidence = next(c["id"] for c in observed["verification"] if c["kind"] == "tests")
    assert next(c for c in observed["verification"] if c["id"] == evidence)["status"] == "passed"
    app.handle("session.verb", {"sessionID": sid, "name": "evoh_commit", "args": {"subgoal": "fix", "status": "claimed"}})
    reopened = _maven_app(tmp_path)
    out = reopened.handle("session.verb", {"sessionID": sid, "name": "evoh_commit",
                                           "args": {"subgoal": "fix", "status": "verified", "evidence": evidence}})
    assert "fix" in out["output"]
    assert reopened.sessions[sid].subgoals["fix"].status.value in ("verified", "evidence-linked", "evidence_linked")


@pytest.mark.parametrize("command,kept", [
    ("echo hunter2 > .env", False), ("cat <<EOF > .env\nX=1\nEOF", False), ("sed -i 's/a/b/' .env", False),
    ("python3 -c \"open('.env','w').write('x')\"", False), ("cp template.env .env", True),
    ("pytest --envfile .env.test", True), ("mvn -s ci/settings.xml test", True),
])
def test_commands_that_can_carry_file_content_are_dropped(command: str, kept: bool) -> None:
    safe = daily_safety.redact_record({"event_id": "ev:1", "tool": "shell", "input": {"command": command}, "output_tail": "x"})
    assert safe["event_id"] == "ev:1" and safe["tool"] == "shell" and safe["output_tail"] == redaction.DROPPED
    assert (safe["input"]["command"] != redaction.DROPPED) == kept
    if kept:
        assert "<sensitive-path>" in safe["input"]["command"] and ".env" not in safe["input"]["command"].replace(".env.test", "")


# --------------------------------------------------------------------------------------------------
# Planted secrets through the SidecarApp handlers (A4 acceptance)
# --------------------------------------------------------------------------------------------------


def _scan(root: Path, needles: tuple[str, ...]) -> list[str]:
    import lzma

    hits = []
    for path in root.rglob("*"):
        if path.is_file() and not path.is_symlink():
            data = path.read_bytes()
            if path.suffix == ".xz":
                data += lzma.decompress(data)
            if any(n.encode() in data for n in needles):
                hits.append(str(path))
    return hits


@pytest.mark.skipif(shutil.which("bwrap") is None, reason="the RLM REPL and C11 programs run only in Bubblewrap")
def test_planted_secrets_never_reach_daily_files_or_exports(tmp_path: Path) -> None:
    from core.programs import SEED_PROGRAMS_DIR
    from core.sidecar import SidecarApp

    repo = _repo(tmp_path)
    (repo / ".evoh").mkdir()
    (repo / ".evoh/config.toml").write_text('[daily]\nprofile = "evoh-full+programs"\ncapture = true\ndistill_cap_usd_per_day = 0.0\n')
    program = repo / ".evoh/programs/locate_entry_points"
    program.mkdir(parents=True)
    for path in (SEED_PROGRAMS_DIR / "locate_entry_points").iterdir():
        if path.suffix in (".md", ".py"):
            shutil.copyfile(path, program / path.name)
    source = (program / "program.py").read_text()
    # A delivered program whose error quotes its input, as a real program bug would.
    (program / "program.py").write_text(source.replace("def run(args, context, llm_query):",
                                                       "def run(args, context, llm_query):\n    raise RuntimeError('lookup failed for ' + str(args))\n\n\ndef _unused(args, context, llm_query):", 1))
    planted = f'password="{PASSWORD}" token {SECRET}'
    root_reply = ("```repl\nimport json\nprint(" + repr(f"connecting with {planted}") + ")\n"
                  "answer['content'] = json.dumps({'answer': 'done', 'pointers': [], 'confidence': 'low'})\nanswer['ready'] = True\n```")

    def plugin_call(method, params, timeout):
        assert method == "generate"
        return {"text": root_reply if params.get("role") == "rlm_root" else "ok", "cost": 0.001}

    app = SidecarApp(directory=repo, data_root=tmp_path / "data", secret_path=tmp_path / "secret", plugin_call=plugin_call)
    sid = "ses_planted"
    app.handle("session.open", {"sessionID": sid})
    app.handle("session.verb", {"sessionID": sid, "name": "evoh_note", "args": {"cue": "deploy", "text": f"use {planted}"}})
    app.handle("session.verb", {"sessionID": sid, "name": "evoh_recall", "args": {"query": f"login {planted}"}})
    rlm = app.handle("rlm.query", {"sessionID": sid, "question": f"why does login fail with {planted}?",
                                   "sources": ["src/A.java", f"logs/{SECRET}.log"]})
    assert rlm["status"] == "complete" and rlm["omitted"]  # the planted source name became an omission
    prog = app.handle("program.run", {"sessionID": sid, "name": "locate_entry_points", "args": {"class_name": planted}})
    assert prog is not None
    app.handle("session.observe", {"sessionID": sid, "eventID": f"ev:{sid}:1", "tool": "shell", "status": "completed",
                                   "input": {"command": f"curl -H 'Authorization: Bearer {SECRET}' https://x"},
                                   "output": planted, "metadata": {"exit": 0}})
    app.handle("session.capture", {"sessionID": sid, "reason": "operator", "messages": [{"role": "user", "text": planted}]})
    record = app.data.load_session(sid)
    assert record["notes"] and record["rlm_turns"] and record["program_calls"] and record["exposures"]
    assert "lookup failed" in json.dumps(record["program_calls"])
    assert not _scan(tmp_path / "data", (PASSWORD, SECRET))
    export = tmp_path / "export.tgz"
    daily_safety.secure_export(app.data.root, export)
    with tarfile.open(export, "r:gz") as archive:
        for member in archive:
            content = archive.extractfile(member).read()
            assert PASSWORD.encode() not in content and SECRET.encode() not in content, member.name


# --------------------------------------------------------------------------------------------------
# P3-M2: AGENTS.md never traps the operator
# --------------------------------------------------------------------------------------------------


def _installed_applied(tmp_path: Path, original: bytes = b"# Team rules\n\nRun the unit tests first.\n"):
    repo = _repo(tmp_path)
    (repo / "AGENTS.md").write_bytes(original)
    _git(repo, "add", "AGENTS.md")
    _git(repo, "commit", "-qm", "team agents")
    data_root = tmp_path / "data"
    install(repo, plugin_dir=tmp_path / "plugin", evoh_cmd=tmp_path / "evoh", data_root=data_root)
    _prepare(repo)
    applied = apply_daily_harness(repo, TREE)
    assert applied["agents_md"]["original_b64"]
    return repo, data_root


def _finish(repo: Path, data_root: Path, tmp_path: Path) -> dict:
    stopped = stop_daily_harness(repo)
    assert stopped["stopped"] and not stopped["kept_modified"], stopped
    result = uninstall(repo, plugin_dir=tmp_path / "plugin", data_root=data_root)
    assert not (repo / ".opencode").exists() and not install_record_path(repo, data_root).exists()
    return {"stop": stopped, "uninstall": result}


def test_edited_block_is_kept_and_released(tmp_path: Path) -> None:
    repo, data_root = _installed_applied(tmp_path)
    agents = repo / "AGENTS.md"
    agents.write_bytes(agents.read_bytes().replace(b"Reproduce the reported failure", b"Team rule: reproduce the failure"))
    edited = agents.read_bytes()
    out = _finish(repo, data_root, tmp_path)
    assert out["stop"]["released"][0]["action"] == "kept_text_removed_markers"
    assert out["stop"]["released"][0]["text_outside_block_unchanged"] is True
    text = agents.read_bytes()
    assert b"Team rule: reproduce the failure" in text and text.startswith(b"# Team rules\n")
    assert AGENTS_BEGIN_MARKER.encode() not in text and AGENTS_END_MARKER.encode() not in text
    assert text == edited.replace(AGENTS_BEGIN_MARKER.encode() + b"\n", b"").replace(AGENTS_END_MARKER.encode() + b"\n", b"")


def test_block_deleted_after_moving_the_rule_out(tmp_path: Path) -> None:
    repo, data_root = _installed_applied(tmp_path)
    agents = repo / "AGENTS.md"
    content = agents.read_bytes()
    start, end = content.index(AGENTS_BEGIN_MARKER.encode()), content.index(AGENTS_END_MARKER.encode())
    moved = content[:start] + b"Keep: reproduce before editing.\n" + content[end + len(AGENTS_END_MARKER) + 1:]
    agents.write_bytes(moved)
    out = _finish(repo, data_root, tmp_path)
    assert out["stop"]["released"][0]["action"] == "released_untouched"
    assert agents.read_bytes() == moved


def test_newer_upstream_agents_md_from_a_checkout(tmp_path: Path) -> None:
    repo, data_root = _installed_applied(tmp_path)
    upstream = tmp_path / "upstream"
    _git(tmp_path, "clone", "-q", str(repo), str(upstream))
    (upstream / "AGENTS.md").write_bytes(b"# Team rules\n\nRun the unit tests first.\nNew upstream rule.\n")
    _git(upstream, "commit", "-qam", "newer team rules")
    _git(repo, "fetch", "-q", str(upstream), "HEAD")
    _git(repo, "checkout", "-q", "-f", "FETCH_HEAD", "--", "AGENTS.md")  # replaces the file: new bytes and inode
    out = _finish(repo, data_root, tmp_path)
    assert (repo / "AGENTS.md").read_bytes().endswith(b"New upstream rule.\n")
    assert out["stop"]["released"][0]["action"] == "released_untouched"


def test_release_agents_md_flag_covers_an_unprovable_block(tmp_path: Path) -> None:
    repo, data_root = _installed_applied(tmp_path)
    journal_path = repo / ".evoh/daily_apply.json"
    journal = json.loads(journal_path.read_text())
    # An interrupted apply EvoH cannot prove it published: the block is not removed by default.
    from core.daily_cli import _apply_journal_digest
    journal.update(phase="applying", was_published=False)
    journal["file_proofs"]["AGENTS.md"]["inode"] = [0, 0]
    journal["journal_sha256"] = _apply_journal_digest(journal)
    journal_path.write_text(json.dumps(journal))
    settings_path = repo / ".evoh/daily_harness/settings.json"
    settings = json.loads(settings_path.read_text())
    settings["applied"] = {**journal}
    settings_path.write_text(json.dumps(settings))
    agents = repo / "AGENTS.md"
    agents.write_bytes(agents.read_bytes().replace(b"Reproduce", b"Edited"))
    assert "AGENTS.md (EvoH block)" in stop_daily_harness(repo)["kept_modified"]
    proc = subprocess.run([sys.executable, "-m", "core.cli", "daily", "stop", "--repo", str(repo), "--data-root", str(data_root),
                           "--release-agents-md"], cwd=PKG, env=_cli_env(tmp_path), capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    result = json.loads(proc.stdout)
    assert result["stopped"] and result["released"] and b"Edited the reported failure" in agents.read_bytes()
    assert AGENTS_BEGIN_MARKER.encode() not in agents.read_bytes()
    uninstall(repo, plugin_dir=tmp_path / "plugin", data_root=data_root)


def test_symlinked_agents_md_gives_a_clear_error(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (tmp_path / "shared-agents.md").write_text("# shared\n")
    (repo / "AGENTS.md").symlink_to(tmp_path / "shared-agents.md")
    with pytest.raises(SystemExit, match="AGENTS.md is a symlink"):
        apply_daily_harness(repo, TREE)
    assert (tmp_path / "shared-agents.md").read_text() == "# shared\n"


# --------------------------------------------------------------------------------------------------
# P3-M4, P3-M5, P3-L1..L5 and nits
# --------------------------------------------------------------------------------------------------


def test_moved_checkout_uninstall_finds_its_receipt_through_the_marker(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    data_root = tmp_path / "data"
    install(repo, plugin_dir=tmp_path / "plugin", evoh_cmd=tmp_path / "evoh", data_root=data_root)
    old_receipt = install_record_path(repo, data_root)
    moved = tmp_path / "moved-repo"
    repo.rename(moved)
    assert not install_record_path(moved, data_root).exists()
    result = uninstall(moved, plugin_dir=tmp_path / "plugin", data_root=data_root)
    assert result["receipt"] == "adopted_from_previous_path" and any("previous checkout path" in w for w in result["warnings"])
    assert not (moved / ".opencode").exists() and not (moved / ".evoh").exists() and not old_receipt.exists()


def test_reinstall_after_a_move_adopts_the_receipt(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    data_root = tmp_path / "data"
    install(repo, plugin_dir=tmp_path / "plugin", evoh_cmd=tmp_path / "evoh", data_root=data_root)
    moved = tmp_path / "moved-repo"
    repo.rename(moved)
    out = install(moved, plugin_dir=tmp_path / "plugin", evoh_cmd=tmp_path / "evoh", data_root=data_root)
    assert any("previous checkout path" in n for n in out["notes"]) and not install_record_path(repo, data_root).exists()
    marker = json.loads((moved / INSTALL_MARKER_REL).read_text())
    assert marker["repo_path"] == str(moved.resolve())
    result = uninstall(moved, plugin_dir=tmp_path / "plugin", data_root=data_root)
    assert result["receipt"] == "found" and not (moved / ".opencode").exists() and not (moved / ".evoh").exists()


def test_copied_checkout_is_not_adopted_and_receiptless_uninstall_is_loud(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    data_root = tmp_path / "data"
    install(repo, plugin_dir=tmp_path / "plugin", evoh_cmd=tmp_path / "evoh", data_root=data_root)
    copy = tmp_path / "copy"
    shutil.copytree(repo, copy, symlinks=True)
    result = uninstall(copy, plugin_dir=tmp_path / "plugin", data_root=data_root)
    assert result["receipt"] == "missing_reconstructed_from_marker"
    assert any("still exists" in w for w in result["warnings"])
    cfg = json.loads((copy / ".opencode/opencode.json").read_text()) if (copy / ".opencode/opencode.json").exists() else {}
    assert not cfg.get("plugins") and not cfg.get("permissions") and not cfg.get("policies")
    assert (copy / ".evoh/config.toml").exists()  # unverifiable files are kept
    assert install_record_path(repo, data_root).exists()  # the original checkout keeps its receipt
    assert uninstall(repo, plugin_dir=tmp_path / "plugin", data_root=data_root)["receipt"] == "found"


def test_edited_plugin_entry_refuses_uninstall_and_keeps_denies(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    data_root = tmp_path / "data"
    install(repo, plugin_dir=tmp_path / "plugin", evoh_cmd=tmp_path / "evoh", data_root=data_root)
    path = repo / ".opencode/opencode.json"
    cfg = json.loads(path.read_text())
    cfg["plugins"][0]["options"]["mode"] = "debug"
    path.write_text(json.dumps(cfg, indent=2))
    before = path.read_bytes()
    with pytest.raises(RuntimeError, match="edited since install"):
        uninstall(repo, plugin_dir=tmp_path / "plugin", data_root=data_root)
    assert path.read_bytes() == before and install_record_path(repo, data_root).exists()
    cfg["plugins"] = []
    path.write_text(json.dumps(cfg, indent=2))
    result = uninstall(repo, plugin_dir=tmp_path / "plugin", data_root=data_root)
    assert result["opencode_json"] in ("removed", "entry_removed")


def test_tracked_team_config_gets_a_warning(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / ".opencode").mkdir()
    (repo / ".opencode/opencode.json").write_text('{\n\t"model": "team/model"\n}\n')
    _git(repo, "add", ".opencode/opencode.json")
    _git(repo, "commit", "-qm", "team config")
    out = install(repo, plugin_dir=tmp_path / "plugin", evoh_cmd=tmp_path / "evoh", data_root=tmp_path / "data")
    assert any("tracked by git" in w for w in out["warnings"])
    assert '\n\t"model"' in (repo / ".opencode/opencode.json").read_text()  # tab indentation kept


def test_uninstall_rerun_after_a_crash_does_not_recreate_the_exclude_registry(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    data_root = tmp_path / "data"
    install(repo, plugin_dir=tmp_path / "plugin", evoh_cmd=tmp_path / "evoh", data_root=data_root)
    receipt = json.loads(install_record_path(repo, data_root).read_text())
    exclude = git_exclude_path(repo)
    registry = exclude.parent / "evoh-exclude-owners.json"
    # The first uninstall released the line and the registry, then crashed before deleting the receipt.
    assert remove_local_exclude(repo, receipt["exclude"])
    assert not registry.exists() and b".evoh/" not in exclude.read_bytes()
    result = uninstall(repo, plugin_dir=tmp_path / "plugin", data_root=data_root)
    assert not registry.exists() and result["exclude"] == "released"
    assert not any("exclude" in k for k in result["kept"])


def test_stop_falls_back_to_the_journal_when_settings_are_truncated(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / "AGENTS.md").write_bytes(b"# Team\n")
    _prepare(repo)
    apply_daily_harness(repo, TREE)
    settings = repo / ".evoh/daily_harness/settings.json"
    settings.write_bytes(settings.read_bytes()[:40])  # truncated by a crash
    result = stop_daily_harness(repo)
    assert result["stripped"]["removed"] and (repo / "AGENTS.md").read_bytes() == b"# Team\n"
    assert not (repo / "scripts/probe.py").exists() and not (repo / ".evoh/daily_apply.json").exists()
    assert any("settings.json missing or unreadable" in k for k in result["kept_modified"])


def test_delivered_files_are_git_excluded_and_warnings_need_staged_content(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / "AGENTS.md").write_bytes(b"# Team\n")
    _git(repo, "add", "AGENTS.md")
    _git(repo, "commit", "-qm", "tracked team file")
    exclude = git_exclude_path(repo)
    before = exclude.read_bytes() if exclude.exists() else b""
    applied = apply_daily_harness(repo, TREE)
    assert not applied["warnings"]  # a tracked AGENTS.md alone is not a warning
    status = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all"], cwd=repo, capture_output=True,
                            text=True, check=True).stdout.splitlines()
    assert " M AGENTS.md" in status and not any("scripts/" in s or ".opencode/" in s for s in status), status
    _git(repo, "add", "AGENTS.md")
    result = strip_daily_harness(repo, applied)
    assert any("AGENTS.md" in w and "staged" in w for w in result["warnings"])
    assert exclude.read_bytes() == before


def test_directory_harness_tree_id_matches_the_stream_format(tmp_path: Path) -> None:
    import argparse

    from core import harness_tree as HT
    from core.daily_cli import _resolve_daily_harness

    directory = tmp_path / "harness"
    HT.write_tree(HT.EVOH_B_SURFACE, {"guardrails.md": TREE["guardrails.md"]}, directory, stubs=False)
    resolved = _resolve_daily_harness(argparse.Namespace(harness=str(directory), archive_root=None, confirm_experimental=False))
    fingerprint = HT.tree_fingerprint(resolved["tree"])
    assert resolved["tree_id"] == "tree:" + fingerprint[:16] and resolved["tree_fingerprint"] == fingerprint
    repo = _repo(tmp_path)
    settings = prepare_daily_harness(repo, resolved)
    assert settings["stream_tree_id"] == resolved["tree_id"]


def test_apply_without_confirmation_refuses_before_preparing(tmp_path: Path) -> None:
    from core import harness_tree as HT

    repo = _repo(tmp_path)
    directory = tmp_path / "harness"
    HT.write_tree(HT.EVOH_B_SURFACE, {"guardrails.md": TREE["guardrails.md"]}, directory, stubs=False)
    proc = subprocess.run([sys.executable, "-m", "core.cli", "daily", "start", "--repo", str(repo), "--harness", str(directory),
                           "--apply", "--data-root", str(tmp_path / "data")], cwd=PKG, capture_output=True, text=True,
                          env=_cli_env(tmp_path))
    assert proc.returncode != 0 and "--confirm-experimental" in proc.stderr
    assert not (repo / ".evoh").exists() and not (tmp_path / "data").exists() and not (tmp_path / "xdg-data").exists()


def test_stop_does_not_create_data_for_a_never_installed_repository(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    data_root = tmp_path / "data"
    for args in (["--data-root", str(data_root)], []):  # with and without an explicit data root
        proc = subprocess.run([sys.executable, "-m", "core.cli", "daily", "stop", "--repo", str(repo), *args],
                              cwd=PKG, capture_output=True, text=True, env=_cli_env(tmp_path))
        assert proc.returncode == 0, proc.stderr
        assert json.loads(proc.stdout)["reload_notification"] is None
    assert not data_root.exists() and not (tmp_path / "xdg-data").exists()


def test_capability_matrix_counts_any_script_and_c9_state_placement(tmp_path: Path) -> None:
    from core.daily_capabilities import capability_matrix
    from core.profiles import load_repo_config

    repo = _repo(tmp_path)
    (repo / ".evoh").mkdir()
    (repo / ".evoh/config.toml").write_text('[daily]\nprofile = "evoh-views"\n')
    tree = {"skills/repro/SKILL.md": TREE["skills/repro/SKILL.md"], "skills/repro/scripts/check.sh": "#!/bin/sh\necho ok\n",
            "policies/c9_coordination.json": '{"recall_top_k": 3}\n'}
    rows = {r["component"]: r for r in capability_matrix(repo, config=load_repo_config(repo), tree=tree, applied=True)["components"]}
    assert rows["scripts"]["status"] == "active"  # a skill's check.sh counts, not only top-level .py scripts
    assert rows["C9"]["active_fields"] == ["recall_top_k", "state_placement"]


def test_export_keeps_split_digests_and_reports_unsafe_names(tmp_path: Path) -> None:
    data = tmp_path / "data"
    (data / "sessions").mkdir(parents=True)
    digest = "0123456789abcdef" * 4
    (data / "splits.jsonl").write_text(json.dumps({"session_id": "s1", "split": "dev", "secret_sha256": digest}) + "\n")
    (data / "sessions" / f"{SECRET}.json").write_text("{}")
    report: dict = {}
    export = tmp_path / "export.tgz"
    daily_safety.secure_export(data, export, report=report)
    with tarfile.open(export, "r:gz") as archive:
        rows = archive.extractfile("data/splits.jsonl").read().decode()
        manifest = json.loads(archive.extractfile("data/EXPORT_MANIFEST.json").read())
        assert not any(SECRET in name for name in archive.getnames())
    assert json.loads(rows)["secret_sha256"] == digest
    assert manifest["skipped_unsafe_names"] == 1 == report["skipped_unsafe_names"]
    assert SECRET not in json.dumps(manifest)


def test_submodule_repository_install_apply_stop_uninstall(tmp_path: Path) -> None:
    library = _repo(tmp_path, "library")
    outer = _repo(tmp_path, "outer")
    _git(outer, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(library), "lib")
    _git(outer, "commit", "-qm", "add submodule")
    sub = outer / "lib"
    assert (sub / ".git").is_file()
    data_root = tmp_path / "data"
    install(sub, plugin_dir=tmp_path / "plugin", evoh_cmd=tmp_path / "evoh", data_root=data_root)
    exclude = git_exclude_path(sub)
    assert "modules" in str(exclude) and b".evoh/" in exclude.read_bytes()
    (sub / "AGENTS.md").write_bytes(b"# Library rules\n")
    _prepare(sub)
    apply_daily_harness(sub, TREE)
    assert "scripts/" not in _git(sub, "status", "--porcelain", "--untracked-files=all")
    assert stop_daily_harness(sub)["stopped"]
    uninstall(sub, plugin_dir=tmp_path / "plugin", data_root=data_root)
    assert (sub / "AGENTS.md").read_bytes() == b"# Library rules\n"
    assert not (sub / ".evoh").exists() and not (sub / ".opencode").exists() and b".evoh/" not in exclude.read_bytes()
    assert not (sub / INSTALL_MARKER_REL).exists()

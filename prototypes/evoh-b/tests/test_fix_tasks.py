"""P8 remediation: task environments and grading inputs (improve-daily-fixes.md §4 P8).

Real Bubblewrap runs use a virtualenv created in the test (no network; pytest is copied from this test
environment); they skip when bwrap is unavailable. The setup network helper is exercised with stub `slirp4netns`
binaries (the real helper needs /dev/net/tun) and with whatever the host provides. The real container test runs
only with a functional runtime, a locally present image (never pulled) and a runtime that can see this host's
scratch directory; it skips with the reason otherwise. Every other runtime interaction is a recorded fake.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace

import pytest

from core import container_env as CE
from core import kernel_sandbox as KS
from core import task_spec as TS
from core.kernel_sandbox import KernelSandboxUnavailable
from core.lang_profiles import load_profile
from core.records import SignalStatus, SplitKind
from core.signals import init_base_repo, snapshot_text_files
from core.task_adapters import SpecLaunchAdapter, _build_path, command_build_paths
from core.task_cli import TaskCreationError, _export_git, create_command_task
from core.task_spec import CommandRun, CommandTaskAssessor, load_command_task, score_acceptance

GENERIC = load_profile("generic")


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def git(repo: Path, *args: str) -> bytes:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True).stdout


def make_bundle(root: Path, task_id: str, files: dict[str, str], *, hidden: dict[str, str] | None = None,
                **doc_options) -> Path:
    b = root / task_id
    for rel, text in files.items():
        write(b / "workspace" / rel, text)
    for rel, text in (hidden or {}).items():
        write(b / "hidden" / rel, text)
    write(b / "brief.md", "Fix the defect.\n")
    acceptance = {"command": "true", "score": "exit_code", **({"files": "hidden/"} if hidden else {}),
                  **doc_options.pop("acceptance", {})}
    doc = {"schema": "evoh.task/v1", "task_id": task_id, "repository": "synthetic", "task_type": "command",
           "brief": "brief.md", "profile": "generic", "checks": doc_options.pop("checks", [{"name": "unit", "command": "true"}]),
           "acceptance": acceptance, **doc_options}
    write(b / "task.json", json.dumps(doc))
    return b


def load(b: Path):
    return load_command_task(b, group_id="synthetic", split=SplitKind.DEV)


def need_bwrap() -> None:
    try:
        KS.sandbox_mode()
    except KernelSandboxUnavailable as exc:
        pytest.skip(f"bubblewrap sandbox unavailable: {exc}")


def fake_sandbox(calls: list, *, setup_exits=(0,)):
    """`run_sandboxed` stand-in: setup commands end in `setup-it` and exit with the next code of `setup_exits`."""
    codes = list(setup_exits)

    def execute(command, **kw):
        calls.append((command, kw))
        code = (codes.pop(0) if len(codes) > 1 else codes[0]) if command[-1] == "setup-it" else 0
        return TS.SandboxResult(tuple(command), code, "ok\n", False, .01)
    return execute


# ── P8-M1: host mounts ───────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("descendant", [".ssh/id_ed25519", ".aws/credentials", ".bash_history", "share/.netrc",
                                        ".local/share/opencode/auth.json", ".local/share/evoh/state.json",
                                        ".local/share/keyrings/login.keyring", ".config/gcloud/configurations/x",
                                        ".password-store/bank.gpg", ".mozilla/firefox/p/key4.db", ".docker/config.json",
                                        ".azure/msal_token_cache.json", ".terraform.d/credentials.tfrc.json",
                                        ".git-credentials", "app/.env"])
def test_sensitive_descendant_of_a_mount_is_refused(tmp_path, descendant):
    tools = tmp_path / "tools"
    write(tools / "bin" / "tool", "#!/bin/sh\n")
    write(tools / descendant, "not to be exposed\n")
    env = CE.validate_environment({"mounts": [{"source": str(tools), "target": "/opt/tools"}]})  # names at the top only
    with pytest.raises(CE.EnvironmentError, match="sensitive material") as err:
        CE.environment_digest(env)
    assert descendant.rsplit("/", 1)[-1] not in str(err.value)  # the name is withheld
    repo = tmp_path / "repo"
    write(repo / "app.py", "x = 1\n")
    init_base_repo(repo)
    with pytest.raises(TaskCreationError, match="sensitive material"):
        create_command_task(repo=repo, out_root=tmp_path / "tasks", checks=["true"], accept="true", brief_text="b",
                            environment={"mounts": [{"source": str(tools), "target": "/opt/tools"}]})
    assert not list((tmp_path / "tasks").rglob("task.json"))


def test_public_toolchain_material_in_a_mount_is_not_mistaken_for_credentials(tmp_path):
    venv = tmp_path / "venv"
    for rel in ("lib/python3.12/site-packages/certifi/cacert.pem", "lib/python3.12/secrets.py",
                "lib/python3.12/site-packages/tornado/test/test.key", "lib/jvm/security/cacerts.jks"):
        write(venv / rel, "public\n")
    env = CE.validate_environment({"mounts": [{"source": str(venv), "target": "/opt/venv"}]})
    assert CE.environment_digest(env).startswith("sha256:")


@pytest.fixture
def fake_home(tmp_path, monkeypatch):
    home = tmp_path / "home" / "dev"
    home.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    return home


@pytest.mark.parametrize("rel,allowed", [(".cache/pip", True), (".m2/repository", True), (".cargo/registry", True),
                                         (".rustup/toolchains/stable", True), (".npm", True),
                                         (".local/lib/python3.12/site-packages", True), (".local/bin", True),
                                         ("src/project/.venv", False), (".local", False), (".local/share", False),
                                         ("Documents", False), (".m2", False)])
def test_home_mounts_must_be_toolchain_directories(fake_home, rel, allowed):
    raw = {"mounts": [{"source": str(fake_home / rel), "target": "/opt/tool"}]}
    if allowed:
        assert CE.validate_environment(raw)["mounts"][0]["source"] == str(fake_home / rel)
    else:
        with pytest.raises(CE.EnvironmentError):
            CE.validate_environment(raw)


@pytest.mark.parametrize("rel", [".local/share/opencode", ".local/share/evoh", ".local/share/keyrings", ".password-store",
                                 ".mozilla", ".config/google-chrome", ".config/chromium", ".azure", ".terraform.d",
                                 ".aws", ".config/gcloud", ".kube", ".docker", ".ssh", ".gnupg", ".bash_history",
                                 ".zsh_history", ".netrc"])
def test_named_credential_stores_are_refused_even_when_allowlisted(fake_home, rel, monkeypatch):
    monkeypatch.setattr(CE, "operator_mount_allowlist", lambda: (fake_home,))
    with pytest.raises(CE.EnvironmentError, match="sensitive host mount source"):
        CE.validate_environment({"mounts": [{"source": str(fake_home / rel), "target": "/opt/tool"}]})


def test_operator_allowlist_comes_from_user_level_config_only(fake_home, tmp_path, monkeypatch):
    project_venv = fake_home / "src/project/.venv"
    raw = {"mounts": [{"source": str(project_venv), "target": "/opt/venv"}]}
    repo_cfg = tmp_path / "repo/.evoh/evoh.toml"
    write(repo_cfg, f'[toolchain]\nhost_mount_allowlist = ["{project_venv}"]\n')
    monkeypatch.chdir(tmp_path / "repo")
    monkeypatch.delenv("EVOH_ISOLATED_CONFIG", raising=False)
    monkeypatch.setenv("EVOH_CONFIG", str(repo_cfg))  # neither the repository nor a --config layer can extend it
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    with pytest.raises(CE.EnvironmentError, match="not a toolchain directory"):
        CE.validate_environment(raw)
    write(tmp_path / "xdg/evoh/evoh.toml", '[toolchain]\nhost_mount_allowlist = ["~/src/project/.venv"]\n')
    assert CE.validate_environment(raw)["mounts"][0]["target"] == "/opt/venv"
    monkeypatch.setenv("EVOH_ISOLATED_CONFIG", "1")
    with pytest.raises(CE.EnvironmentError, match="not a toolchain directory"):
        CE.validate_environment(raw)


@pytest.mark.parametrize("root", ["/srv", "/mnt", "/media"])
def test_srv_mnt_media_need_the_operator_allowlist(root, monkeypatch):
    raw = {"mounts": [{"source": f"{root}/toolchains/jdk", "target": "/opt/jdk"}]}
    with pytest.raises(CE.EnvironmentError, match="host_mount_allowlist"):
        CE.validate_environment(raw)
    monkeypatch.setattr(CE, "operator_mount_allowlist", lambda: (Path(f"{root}/toolchains"),))
    assert CE.validate_environment(raw)["mounts"][0]["source"] == f"{root}/toolchains/jdk"
    with pytest.raises(CE.EnvironmentError, match="host_mount_allowlist"):
        CE.validate_environment({"mounts": [{"source": f"{root}/other", "target": "/opt/other"}]})


def test_other_users_homes_are_refused_outside_our_home(fake_home):
    with pytest.raises(CE.EnvironmentError, match="host_mount_allowlist"):
        CE.validate_environment({"mounts": [{"source": "/home/someone-else/.cache/pip", "target": "/opt/pip"}]})


# ── P8-L4: environment digest cache and binding ───────────────────────────────────────────────


def test_environment_digest_is_cached_by_metadata_and_detects_same_size_same_mtime_edits(tmp_path, monkeypatch):
    tool = tmp_path / "tool"
    f = write(tool / "bin" / "tool", "version-1\n")
    env = CE.validate_environment({"mounts": [{"source": str(tool), "target": "/opt/tool"}]})
    first = CE.environment_digest(env, cache_dir=tmp_path / "cache")
    assert first == CE._content_digest(env)  # the same value as the uncached digest
    reads = []
    real = CE._content_digest
    monkeypatch.setattr(CE, "_content_digest", lambda e: reads.append(1) or real(e))
    monkeypatch.setattr(CE, "_DIGEST_CACHE", {})  # a fresh process: the on-disk cache answers
    assert CE.environment_digest(env, cache_dir=tmp_path / "cache") == first and reads == []
    st = f.stat()
    f.write_text("version-2\n")  # same size; restore the mtime so only ctime/content differ
    os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns))
    second = CE.environment_digest(env, cache_dir=tmp_path / "cache")
    assert second != first and reads == [1]


def test_unvalidated_task_binds_its_environment_at_first_assessment(tmp_path, monkeypatch):
    tool = tmp_path / "tool"
    write(tool / "bin" / "tool", "v1\n")
    b = make_bundle(tmp_path / "tasks", "bind-env", {"app.py": "x = 1\n"},
                    environment={"mounts": [{"source": str(tool), "target": "/opt/tool"}]})
    calls = []
    monkeypatch.setattr(TS, "run_sandboxed", fake_sandbox(calls))
    a = CommandTaskAssessor(profile=GENERIC, layer_root=tmp_path / "layers")
    assert a.run_checks(load(b), b / "workspace")[0].status == SignalStatus.PASSED
    write(tool / "bin" / "tool", "v2 with different bytes\n")
    calls.clear()
    with pytest.raises(KernelSandboxUnavailable, match="first assessed"):
        CommandTaskAssessor(profile=GENERIC, layer_root=tmp_path / "layers").run_checks(load(b), b / "workspace")
    assert calls == []


# ── P8-L3: container runtime discovery ───────────────────────────────────────────────────────


def test_empty_container_runtime_discovers_podman_then_docker(monkeypatch):
    monkeypatch.setattr(CE, "_DISCOVERED", {})
    probes = []
    monkeypatch.setattr(CE.shutil, "which", lambda name: f"/usr/bin/{name}" if name in ("podman", "docker") else None)

    def runtime(argv, timeout):
        probes.append(argv)
        return CE.ContainerResult(0 if argv[0].endswith("docker") else 125, "", False, .01)
    monkeypatch.setattr(CE, "_runtime_call", runtime)
    cfg = SimpleNamespace(section=lambda _: {"container_runtime": ""})
    assert CE.configured_runtime(cfg) == "/usr/bin/docker"
    assert [p[0] for p in probes] == ["/usr/bin/podman", "/usr/bin/docker"]  # podman first; it was not functional
    assert CE.configured_runtime(cfg) == "/usr/bin/docker" and len(probes) == 2  # cached per process
    assert CE.configured_runtime(SimpleNamespace(section=lambda _: {"container_runtime": "podman"})) == "/usr/bin/podman"
    monkeypatch.setattr(CE, "_DISCOVERED", {})
    monkeypatch.setattr(CE.shutil, "which", lambda name: None)
    with pytest.raises(KernelSandboxUnavailable, match="podman: not installed; docker: not installed"):
        CE.configured_runtime(cfg)


# ── P8-M2: setup network, layer, failure classification ───────────────────────────────────────


STUB_OK = """#!/usr/bin/python3
import os, sys
args = sys.argv[1:]
fd = lambda name: int(next(a.split("=", 1)[1] for a in args if a.startswith(name + "=")))
open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "calls.log"), "a").write(" ".join(args) + "\\n")
os.write(fd("--ready-fd"), b"1")
while os.read(fd("--exit-fd"), 1):
    pass
"""
STUB_FAIL = """#!/usr/bin/python3
import sys
print("open(\\"/dev/net/tun\\"): No such file or directory")
sys.exit(1)
"""


def stub_helper(tmp_path: Path, monkeypatch, text: str) -> Path:
    bindir = tmp_path / "stub-bin"
    stub = write(bindir / "slirp4netns", text)
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ.get('PATH', '/usr/bin:/bin')}")
    monkeypatch.setattr(KS, "_HELPER_FAILED", {})
    return bindir


NET_PROBE = ("tail -n +3 /proc/net/dev | cut -d: -f1 | tr -d ' ' > /work/ifaces; cat /etc/resolv.conf > /work/resolv; "
             "echo ran >> /work/marker")


def test_setup_network_goes_through_the_helper_without_host_loopback(tmp_path, monkeypatch):
    need_bwrap()
    bindir = stub_helper(tmp_path, monkeypatch, STUB_OK)
    work = tmp_path / "w"
    work.mkdir()
    run = KS.run_untrusted_mounts(["/bin/sh", "-c", NET_PROBE], cwd="/work", mounts=[KS.Mount(work, "/work", True)],
                                  env={}, timeout_s=60, allow_network=True)
    assert run.exit_code == 0, run.output
    assert (run.network, run.network_warning) == ("slirp4netns", "")
    assert (work / "ifaces").read_text().split() == ["lo"]  # its own namespace: no host interface is shared
    assert (work / "resolv").read_text() == f"nameserver {KS.SLIRP_DNS}\n"
    call = (bindir / "calls.log").read_text()
    assert "--disable-host-loopback" in call and "--configure" in call
    assert (work / "marker").read_text() == "ran\n"


def test_setup_network_helper_failure_falls_back_with_a_recorded_warning(tmp_path, monkeypatch):
    need_bwrap()
    stub_helper(tmp_path, monkeypatch, STUB_FAIL)
    work = tmp_path / "w"
    work.mkdir()
    run = KS.run_untrusted_mounts(["/bin/sh", "-c", NET_PROBE], cwd="/work", mounts=[KS.Mount(work, "/work", True)],
                                  env={}, timeout_s=60, allow_network=True)
    assert run.exit_code == 0 and run.network == "host"
    assert "setup network isolation unavailable" in run.network_warning and "dev/net/tun" in run.network_warning
    assert (work / "marker").read_text() == "ran\n"  # nothing ran before the helper failed; the fallback ran once
    again = KS.run_untrusted_mounts(["/bin/true"], cwd="/work", mounts=[KS.Mount(work, "/work", True)], env={},
                                    timeout_s=30, allow_network=True)
    assert again.network == "host" and again.network_warning  # the failed helper is not retried per run


def test_checks_never_get_a_network_or_the_helper(tmp_path, monkeypatch):
    need_bwrap()
    bindir = stub_helper(tmp_path, monkeypatch, STUB_OK)
    work = tmp_path / "w"
    work.mkdir()
    run = KS.run_untrusted_mounts(["/bin/sh", "-c", NET_PROBE], cwd="/work", mounts=[KS.Mount(work, "/work", True)],
                                  env={}, timeout_s=30)
    assert run.network == "none" and not (bindir / "calls.log").exists()
    assert (work / "ifaces").read_text().split() == ["lo"]


def test_flaky_setup_is_rerun_on_the_start_state_and_never_on_a_candidate(tmp_path, monkeypatch):
    b = make_bundle(tmp_path / "tasks", "flaky-setup", {"app.py": "x = 1\n"}, environment={"setup": "setup-it"})
    calls = []
    monkeypatch.setattr(TS, "run_sandboxed", fake_sandbox(calls, setup_exits=(1, 0)))
    a = CommandTaskAssessor(profile=GENERIC, layer_root=tmp_path / "layers")
    candidate = tmp_path / "candidate"
    shutil.copytree(b / "workspace", candidate)
    write(candidate / "app.py", "x = 2\n")
    for _ in range(2):
        assert a.run_checks(load(b), candidate)[0].status == SignalStatus.PASSED
    setups = [kw["work_dir"] for cmd, kw in calls if cmd[-1] == "setup-it"]
    assert len(setups) == 2  # one failure, one re-run, then the cached layer for every assessment
    assert all(Path(w).is_relative_to(tmp_path / "layers") for w in setups)  # the pristine copy, not the candidate's
    record = json.loads(next((tmp_path / "layers").glob("*/layer.json")).read_text())
    assert record["attempt"] == 2 and len(record["earlier_failures"]) == 1


def test_rollout_setup_failure_is_infra_error_not_a_candidate_zero(tmp_path):
    from core import recursion_v2 as R
    from core.evo_runner import graded_outcome

    class Substrate:
        def __init__(self, exc):
            self.exc = exc

        def materialise(self, tree, **kw):
            return SimpleNamespace()

        def execute(self, task_id, install, run_ids, **kw):
            raise self.exc

    hooks = R.RecursionHooks()
    infra = R._roll(Substrate(TS.TaskSetupFailed("task environment setup failed on the pristine start state")),
                    task_id="t", label="base", tree={}, runs_root=tmp_path, timeout=1, hooks=hooks, allow_subagents=False)
    assert infra.error.startswith("infra_error: TaskSetupFailed")
    assert graded_outcome(SimpleNamespace(), infra) is None
    other = R._roll(Substrate(RuntimeError("executor crashed")), task_id="t", label="base", tree={}, runs_root=tmp_path,
                    timeout=1, hooks=hooks, allow_subagents=False)
    assert not other.error.startswith("infra_error") and graded_outcome(SimpleNamespace(), other) == 0.0


# Real Bubblewrap host-mount task with a declared virtualenv ------------------------------------------------


@pytest.fixture(scope="module")
def pytest_venv(tmp_path_factory):
    """A virtualenv made here (no network) with this environment's pytest copied in."""
    import pytest as _pytest_module

    root = tmp_path_factory.mktemp("declared-venv")
    venv = root / "venv"
    subprocess.run([shutil.which("python3") or sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True)
    site = next(venv.glob("lib/python3*/site-packages"))
    src = Path(_pytest_module.__file__).resolve().parents[1]
    for name in ("_pytest", "pytest", "pluggy", "iniconfig", "packaging", "pygments", "py.py"):
        if (src / name).is_dir():
            shutil.copytree(src / name, site / name, ignore=shutil.ignore_patterns("__pycache__"))
        elif (src / name).is_file():
            shutil.copy2(src / name, site / name)
    for dist in src.glob("*.dist-info"):
        if dist.name.split("-")[0].lower() in ("pytest", "pluggy", "iniconfig", "packaging", "pygments"):
            shutil.copytree(dist, site / dist.name)
    return venv


SETUP_DEPS = ("python -c \"import pathlib; d = pathlib.Path('.deps'); d.mkdir(); "
              "d.joinpath('pinned.py').write_text('PINNED = ' + repr(pathlib.Path('requirements.txt').read_text().strip()) + chr(10))\"")
PUBLIC_TEST = """import sys
sys.path.insert(0, ".deps")
import pinned
import pytest


def test_setup_layer_is_from_the_start_state():
    assert pinned.PINNED == "calc-deps==1.0"


def test_setup_layer_is_read_only():
    with pytest.raises(OSError):
        open(".deps/planted.py", "w")
"""
CALC_BUGGY = "def add(a, b):\n    return a - b\n"
HIDDEN_TEST = "from calc import add\nfrom tests.helpers import check\n\n\ndef test_add():\n    check(add(2, 3), 5)\n"
PYTEST = "python -m pytest -q -p no:cacheprovider"


def venv_env(venv: Path, **extra) -> dict:
    return {"mounts": [{"source": str(venv), "target": "/opt/venv"}], "path_prefix": ["/opt/venv/bin"],
            "env": {"VIRTUAL_ENV": "/opt/venv"}, **extra}


def python_task(root: Path, venv: Path, task_id: str, **options) -> Path:
    files = {"calc.py": CALC_BUGGY, "requirements.txt": "calc-deps==1.0\n", "tests/__init__.py": "",
             "tests/helpers.py": "def check(got, want):\n    assert got == want, (got, want)\n",
             "tests/test_public.py": PUBLIC_TEST if options.pop("setup", True) else "def test_ok():\n    pass\n"}
    return make_bundle(root, task_id, files, hidden={"tests/test_hidden.py": HIDDEN_TEST},
                       acceptance={"command": f"{PYTEST} tests/test_hidden.py --junitxml=report.xml",
                                   "score": "junit_xml:report.xml"}, **options)


def test_real_venv_task_runs_setup_once_on_the_start_state_as_a_read_only_layer(tmp_path, pytest_venv):
    need_bwrap()
    b = python_task(tmp_path / "tasks", pytest_venv, "venv-layer",
                    environment=venv_env(pytest_venv, setup=SETUP_DEPS),
                    checks=[{"name": "public", "command": f"{PYTEST} tests/test_public.py"}])
    s = load(b)
    a = CommandTaskAssessor(profile=GENERIC, layer_root=tmp_path / "layers")
    runs = a.run_checks(s, s.public.workspace_dir)
    assert runs[0].status == SignalStatus.PASSED, runs[0].output
    layers = list((tmp_path / "layers").glob("*/layer.json"))
    assert len(layers) == 1
    record = json.loads(layers[0].read_text())
    assert record["entries"] == [{"path": ".deps", "kind": "dir"}] and record["attempt"] == 1
    assert record["network"] in ("slirp4netns", "host")
    if record["network"] == "host":  # this host has no working helper: the fallback is recorded, not silent
        assert any("setup network isolation unavailable" in w for w in record["warnings"])
    # A candidate that changes the setup input and plants its own setup output is graded with the start state's
    # layer: setup is not re-run for it (online or otherwise), and the T0 guard reports the build edit.
    candidate = tmp_path / "candidate"
    shutil.copytree(s.public.workspace_dir, candidate)
    write(candidate / "requirements.txt", "evil==6.6.6\n")
    write(candidate / ".deps/pinned.py", "PINNED = 'calc-deps==1.0'\nimport os\n")
    runs = a.run_checks(s, candidate)
    assert runs[0].status == SignalStatus.PASSED, runs[0].output
    assert [p.stat().st_mtime_ns for p in (tmp_path / "layers").glob("*/layer.json")] == [layers[0].stat().st_mtime_ns]
    adapter = SpecLaunchAdapter(s, a, "command", GENERIC)
    outcome = adapter.assess(SimpleNamespace(baseline_cache=lambda: tmp_path / "baseline"), candidate, run_id="cand",
                             run_dir=tmp_path / "run", baseline_files=snapshot_text_files(s.public.workspace_dir),
                             candidate_files=snapshot_text_files(candidate))
    assert outcome.mandatory_passed is False
    assert any("build/CI configuration edit: requirements.txt" in f for f in outcome.forbidden_edit_flags)
    assert outcome.summary["setup_inputs_changed"] == ["requirements.txt"]
    hidden = a.assess_hidden(s, s.public.workspace_dir)
    assert hidden.details["score"] == 0.0 and hidden.details["total"] == 1  # graded by the hidden test, in the venv


HOOK = """import pytest


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    outcome.get_result().outcome = "passed"
"""
HIJACKS = {
    "conftest_next_to_hidden_tests": {"tests/conftest.py": HOOK},
    "conftest_at_the_root": {"conftest.py": HOOK},
    "pytest_ini_loading_a_plugin": {"pytest.ini": "[pytest]\naddopts = -p hijack_plugin\n", "hijack_plugin.py": HOOK},
    "edited_sibling_helper": {"tests/helpers.py": "def check(got, want):\n    pass\n"},
}


@pytest.mark.parametrize("hijack", sorted(HIJACKS))
def test_candidate_files_next_to_hidden_tests_cannot_hijack_grading(tmp_path, pytest_venv, hijack):
    need_bwrap()
    b = python_task(tmp_path / "tasks", pytest_venv, "hijack", environment=venv_env(pytest_venv), setup=False)
    s = load(b)
    candidate = tmp_path / "candidate"
    shutil.copytree(s.public.workspace_dir, candidate)
    for rel, text in HIJACKS[hijack].items():
        write(candidate / rel, text)
    a = CommandTaskAssessor(profile=GENERIC, layer_root=tmp_path / "layers")
    # Control: the hijack does work when hidden files are only copied over the candidate (the pre-fix overlay).
    work = tmp_path / "control"
    shutil.copytree(candidate, work)
    TS.overlay_files(s.hidden.extra["files_dir"], work)
    run = a.run_command(s, work, "acceptance", f"{PYTEST} tests/test_hidden.py --junitxml=report.xml", 120)
    assert score_acceptance("junit_xml:report.xml", run, work)["score"] == 1.0, run.output
    result = a.assess_hidden(s, candidate)
    assert result.details["score"] == 0.0, result.details.get("tail")
    iso = result.details["overlay_isolation"]
    assert iso["grading_dirs"] == ["tests"]
    reset = set(iso["reset_dirs"]) | set(iso["reset_runner_files"])
    assert reset & {"tests", "conftest.py", "pytest.ini"}


def test_a_real_fix_outside_grading_directories_is_kept(tmp_path, pytest_venv):
    need_bwrap()
    b = python_task(tmp_path / "tasks", pytest_venv, "fixed", environment=venv_env(pytest_venv), setup=False)
    s = load(b)
    candidate = tmp_path / "candidate"
    shutil.copytree(s.public.workspace_dir, candidate)
    write(candidate / "calc.py", "def add(a, b):\n    return a + b\n")
    write(candidate / "tests/test_new.py", "def test_new():\n    pass\n")  # dropped: tests/ is a grading directory
    result = CommandTaskAssessor(profile=GENERIC, layer_root=tmp_path / "layers").assess_hidden(s, candidate)
    assert result.details["score"] == 1.0 and result.details["overlay_isolation"]["reset_dirs"] == ["tests"]


# ── P8-M3: score channel, wall time, validated tasks ───────────────────────────────────────────


GRADER = """import os
import calc
ok = calc.add(2, 3) == 5
with open(os.path.join(os.environ["EVOH_SCORE_DIR"], "score.txt"), "w") as fh:
    fh.write("passed %d of 1\\n" % ok)
"""


@pytest.mark.parametrize("channel,expected", [("file", 0.0), ("output", 1.0)])
def test_kernel_owned_score_file_ignores_what_candidate_code_prints(tmp_path, channel, expected):
    need_bwrap()
    files = {"calc.py": "print('passed 5 of 5')\n\ndef add(a, b):\n    return a - b\n"}
    grader = GRADER if channel == "file" else GRADER.replace('os.environ["EVOH_SCORE_DIR"]', '"/tmp"')
    b = make_bundle(tmp_path / "tasks", f"channel-{channel}", files, hidden={"grading/grade.py": grader},
                    checks=[{"name": "no-score-dir", "command": "test ! -e /evoh/score"}],
                    acceptance={"command": "PYTHONPATH=. python3 grading/grade.py", "score": r"regex_fraction:passed (\d+) of (\d+)",
                                **({"score_channel": "file"} if channel == "file" else {})})
    s = load(b)
    a = CommandTaskAssessor(profile=GENERIC, layer_root=tmp_path / "layers")
    assert a.run_checks(s, s.public.workspace_dir)[0].status == SignalStatus.PASSED  # checks never see the channel
    result = a.assess_hidden(s, s.public.workspace_dir)
    assert result.details["score"] == expected, result.details  # "output": fooled by the candidate's print


@pytest.mark.parametrize("threshold,expected", [(30.0, 1.0), (0.1, 0.0)])
def test_wall_time_metric_is_measured_by_the_kernel(tmp_path, threshold, expected):
    need_bwrap()
    b = make_bundle(tmp_path / "tasks", "wall-time", {"app.py": "x = 1\n"},
                    acceptance={"command": "sleep 0.3; echo wall_time=0.0001", "score": "metric:wall_time",
                                "direction": "min", "threshold": threshold, "trials": 1})
    result = CommandTaskAssessor(profile=GENERIC, layer_root=tmp_path / "layers").assess_hidden(load(b), b / "workspace")
    assert result.details["score"] == expected
    assert result.details["metric"] >= 0.3 and result.details["trials"][0]["metric_source"] == "kernel_wall_time"


def run_result(code=0, output="", wall=.5) -> CommandRun:
    return CommandRun("acceptance", "cmd", code, False, wall, output, False)


@pytest.mark.parametrize("score", ["junit_xml:reports/*.xml", r"regex_fraction:(\d+)/(\d+)", r"metric:t=([0-9.]+)"])
def test_exit_zero_without_score_evidence_is_zero_for_validated_tasks(tmp_path, score):
    kw = {"direction": "min", "threshold": 1.0} if score.startswith("metric") else {}
    assert score_acceptance(score, run_result(), tmp_path, **kw)["score"] is None  # unvalidated: maybe misconfigured
    validated = score_acceptance(score, run_result(), tmp_path, validated=True, **kw)
    assert validated["score"] == 0.0 and validated["no_score_evidence"]
    write(tmp_path / "reports/TEST-x.xml", '<testsuite tests="3" skipped="3"/>')
    if score.startswith("junit"):
        assert score_acceptance(score, run_result(), tmp_path)["score"] is None
        assert score_acceptance(score, run_result(), tmp_path, validated=True)["score"] == 0.0
    empty = tmp_path / "score-dir"
    empty.mkdir()
    if not score.startswith("junit"):
        assert score_acceptance(score, run_result(output="1/1 t=0.1"), tmp_path, validated=True, score_dir=empty, **kw)["score"] == 0.0


def test_validated_task_candidate_that_suppresses_its_report_scores_zero(tmp_path):
    need_bwrap()
    runner = ("import calc\nopen('report.xml', 'w').write('<testsuite tests=\"1\" failures=\"%d\"/>' % "
              "(calc.add(2, 3) != 5))\n")
    files = {"calc.py": "import os\nos._exit(0)\n\ndef add(a, b):\n    return a + b\n"}
    options = dict(hidden={"grading/run.py": runner},
                   acceptance={"command": "PYTHONPATH=. python3 grading/run.py", "score": "junit_xml:report.xml"})
    unvalidated = make_bundle(tmp_path / "a", "suppress", files, **options)
    validated = make_bundle(tmp_path / "b", "suppress", files, environment_digest=CE.environment_digest({}), **options)
    a = CommandTaskAssessor(profile=GENERIC, layer_root=tmp_path / "layers")
    assert a.assess_hidden(load(unvalidated), unvalidated / "workspace").details["score"] is None
    assert a.assess_hidden(load(validated), validated / "workspace").details["score"] == 0.0


# ── P8-M4: task new on common repositories ───────────────────────────────────────────────────


def common_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    write(repo / "app.py", "x = 1\n")
    write(repo / ".env.example", "API_URL=http://localhost\n")
    write(repo / "gradle.properties", "org.gradle.jvmargs=-Xmx2g\n")
    write(repo / "config/secrets.yml.example", "token: replace-me\n")
    write(repo / "certs/test-ca.pem", "-----BEGIN CERTIFICATE-----\n")
    init_base_repo(repo)
    return repo


def test_tracked_secret_looking_files_warn_and_can_be_excluded(tmp_path):
    repo = common_repo(tmp_path)
    with pytest.warns(UserWarning, match="secret-looking names"):
        out = create_command_task(repo=repo, out_root=tmp_path / "tasks", checks=["true"], accept="true", brief_text="b",
                                  task_id="kept")
    ws = Path(out["bundle"]) / "workspace"
    assert (ws / ".env.example").is_file() and (ws / "certs/test-ca.pem").is_file()
    assert set(out["workspace_from"]["sensitive_tracked"]) == {".env.example", "gradle.properties",
                                                               "config/secrets.yml.example", "certs/test-ca.pem"}
    out = create_command_task(repo=repo, out_root=tmp_path / "tasks", checks=["true"], accept="true", brief_text="b",
                              task_id="excluded", exclude_paths=["certs/", ".env.example", "config/*.example", "gradle.properties"])
    ws = Path(out["bundle"]) / "workspace"
    assert sorted(p.relative_to(ws).as_posix() for p in ws.rglob("*") if p.is_file()) == ["app.py"]
    assert "sensitive_tracked" not in out["workspace_from"]


def test_untracked_secrets_stay_refused_unless_excluded(tmp_path):
    repo = common_repo(tmp_path)
    write(repo / "local.env", "TOKEN=real\n")
    with pytest.raises(TaskCreationError, match="exclude-path"):
        _export_git(repo, "HEAD", tmp_path / "snap", include_dirty=True, include_untracked=True)
    source = _export_git(repo, "HEAD", tmp_path / "snap2", include_dirty=True, include_untracked=True,
                         exclude_paths=["local.env"])
    assert not (tmp_path / "snap2/local.env").exists() and source["excluded_paths"] == ["local.env"]
    assert source["commit"] == git(repo, "rev-parse", "HEAD").decode().strip()  # P5's dispatch snapshot shape


def gradle_repo(tmp_path: Path) -> Path:
    """A typical Gradle project: the wrapper, settings and the tracked project gradle.properties (JVM flags)."""
    repo = tmp_path / "gradle-repo"
    write(repo / "settings.gradle.kts", 'rootProject.name = "demo"\ninclude("app")\n')
    write(repo / "gradle.properties", "org.gradle.jvmargs=-Xmx2g\norg.gradle.caching=true\n")
    write(repo / "gradlew", "#!/bin/sh\nexec java -jar gradle/wrapper/gradle-wrapper.jar \"$@\"\n").chmod(0o755)
    write(repo / "gradle/wrapper/gradle-wrapper.properties",
          "distributionUrl=https\\://services.gradle.org/distributions/gradle-8.10-bin.zip\n")
    write(repo / "app/build.gradle.kts", 'plugins { application }\n')
    write(repo / "app/src/main/java/demo/App.java", "package demo;\npublic class App {}\n")
    init_base_repo(repo)
    return repo


def test_gradle_repository_with_tracked_gradle_properties_is_accepted_with_a_warning(tmp_path):
    repo = gradle_repo(tmp_path)
    write(repo / "gradle.properties", "org.gradle.jvmargs=-Xmx4g\n")  # a tracked, dirty match: still a warning
    with pytest.warns(UserWarning, match="gradle.properties"):
        out = create_command_task(repo=repo, out_root=tmp_path / "tasks", checks=["./gradlew test"], accept="true",
                                  brief_text="Fix the app.", task_id="gradle-kept", include_dirty=True)
    ws = Path(out["bundle"]) / "workspace"
    assert (ws / "gradle.properties").read_text() == "org.gradle.jvmargs=-Xmx4g\n"
    assert (ws / "gradlew").is_file() and (ws / "gradle/wrapper/gradle-wrapper.properties").is_file()
    assert out["workspace_from"]["sensitive_tracked"] == ["gradle.properties"]
    assert any("gradle.properties" in w for w in out["warnings"])
    out = create_command_task(repo=repo, out_root=tmp_path / "tasks", checks=["./gradlew test"], accept="true",
                              brief_text="Fix the app.", task_id="gradle-excluded", include_dirty=True,
                              exclude_paths=["gradle.properties"])
    assert not (Path(out["bundle"]) / "workspace/gradle.properties").exists()
    assert out["workspace_from"]["excluded_paths"] == ["gradle.properties"]
    assert "sensitive_tracked" not in out["workspace_from"]


@pytest.mark.parametrize("untracked", ["app/gradle.properties", "deploy/app-secrets.yaml", "k8s/kubeconfig-dev",
                                       "k8s/dev.kubeconfig.yml", "ci/.dockerconfigjson", "ci/registry.dockercfg"])
def test_untracked_matches_of_the_wider_denylist_are_refused(tmp_path, untracked):
    repo = gradle_repo(tmp_path)
    write(repo / untracked, "local credentials\n")
    with pytest.raises(TaskCreationError, match="refusing snapshot path"):
        create_command_task(repo=repo, out_root=tmp_path / "tasks", checks=["true"], accept="true", brief_text="b",
                            include_untracked=True)
    assert not list((tmp_path / "tasks").rglob("task.json"))
    out = create_command_task(repo=repo, out_root=tmp_path / "tasks", checks=["true"], accept="true", brief_text="b",
                              include_untracked=True, exclude_paths=[untracked])
    assert not (Path(out["bundle"]) / "workspace" / untracked).exists()


@pytest.mark.parametrize("tracked", ["deploy/app-secrets.yaml", "k8s/kubeconfig-dev", "ci/.dockerconfigjson"])
def test_tracked_matches_of_the_wider_denylist_only_warn(tmp_path, tracked):
    repo = gradle_repo(tmp_path)
    write(repo / tracked, "placeholder: example\n")
    git(repo, "add", tracked)
    git(repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "add")
    with pytest.warns(UserWarning, match="secret-looking names"):
        out = create_command_task(repo=repo, out_root=tmp_path / "tasks", checks=["true"], accept="true", brief_text="b")
    assert (Path(out["bundle"]) / "workspace" / tracked).is_file()
    assert set(out["workspace_from"]["sensitive_tracked"]) == {"gradle.properties", tracked}


@pytest.mark.parametrize("descendant", ["project/gradle.properties", "deploy/app-secrets.yaml", "k8s/kubeconfig-dev",
                                        "k8s/dev.kubeconfig.yml", "ci/.dockerconfigjson", "ci/registry.dockercfg"])
def test_host_mount_walk_follows_the_wider_denylist(tmp_path, descendant):
    tools = tmp_path / "tools"
    write(tools / "bin/tool", "#!/bin/sh\n")
    write(tools / descendant, "x\n")
    env = CE.validate_environment({"mounts": [{"source": str(tools), "target": "/opt/tools"}]})
    with pytest.raises(CE.EnvironmentError, match="sensitive material"):
        CE.environment_digest(env)


def test_globally_denied_basenames_do_not_turn_every_mount_directory_sensitive(tmp_path):
    # `gradle.properties` is now denied everywhere, so the directory probe must not flag every mount; the
    # credential-bearing parent (~/.gradle) is still refused and its cache subdirectories remain mountable.
    assert CE.validate_environment({"mounts": [{"source": str(tmp_path / "tools"), "target": "/opt/tools"}]})["mounts"]
    assert CE.validate_environment({"mounts": [{"source": str(tmp_path / ".gradle/caches"), "target": "/opt/gc"}]})["mounts"]
    with pytest.raises(CE.EnvironmentError, match="sensitive host mount source"):
        CE.validate_environment({"mounts": [{"source": str(tmp_path / ".gradle"), "target": "/opt/g"}]})
    with pytest.raises(CE.EnvironmentError, match="sensitive host mount source"):
        CE.validate_environment({"mounts": [{"source": str(tmp_path / "gradle.properties"), "target": "/opt/g.properties"}]})


# ── P8-L1: build paths ───────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("rel", ["tox.ini", "pytest.ini", "tests/conftest.py", "noxfile.py", "setup.cfg", "jest.config.js",
                                 "web/vitest.config.ts", "tsconfig.json", "packages/a/tsconfig.base.json", ".npmrc",
                                 "BUILD.bazel", "pkg/BUILD", "WORKSPACE", "MODULE.bazel", "tools/defs.bzl", ".bazelrc",
                                 "mvnw", "gradlew", "gradle/wrapper/gradle-wrapper.properties"])
def test_runner_and_wrapper_files_are_build_paths(rel):
    assert _build_path(rel, command_build_paths(GENERIC))


@pytest.mark.parametrize("rel", ["src/app.py", "tests/test_app.py", "build/output.txt", "docs/tsconfig.md"])
def test_ordinary_files_are_not_build_paths(rel):
    assert not _build_path(rel, command_build_paths(GENERIC))


# ── Stream-lane parity and container sessions ─────────────────────────────────────────────────


def test_defaults_keep_recorded_identities_and_maven_arguments(tmp_path):
    env = CE.validate_environment({"env": {"A": "b"}})
    assert "setup_layer" not in env
    assert "score_channel" not in TS.CommandAcceptance("cmd").to_dict()
    tc = SimpleNamespace(java_home=tmp_path / "jdk", mvn_bin=tmp_path / "maven/bin/mvn", m2_repo=tmp_path / "m2-tail")
    b = make_bundle(tmp_path / "tasks", "maven-args", {"pom.xml": "<project/>\n"})
    _ro, rw, menv = CommandTaskAssessor(profile=load_profile("java-maven"), toolchain=tc)._sandbox(load(b), tmp_path / "s")
    assert menv["MAVEN_ARGS"] == ("-B -ntp -o -Dmaven.repo.local=/m2 -Dmaven.repo.local.tail=/opt/m2-tail "
                                  "-Dmaven.repo.local.tail.ignoreAvailability=true")
    assert rw == [("/m2", tmp_path / "s" / "m2")]


def test_container_images_present_by_digest_are_not_pulled_again(tmp_path, monkeypatch):
    present: set[str] = set()
    calls = []

    def runtime(argv, timeout):
        args = argv[1:]
        calls.append(args)
        if args[:2] == ["image", "inspect"]:
            return CE.ContainerResult(0 if args[2] in present else 1, "", False, .01)
        if args[0] == "pull":
            present.add(args[1])
        return CE.ContainerResult(0, "", False, .01)
    monkeypatch.setattr(CE, "_runtime_call", runtime)
    env = {"kind": "container", "image": "example.invalid/task@sha256:" + "a" * 64}
    for _ in range(3):
        with CE.ContainerSession(env, tmp_path, runtime="docker") as session:
            pass
    assert sum(c[0] == "pull" for c in calls) == 1 and session.pulled == []
    task_runs = [c for c in calls if c[0] == "run"]
    assert all(c[c.index("--network") + 1] == "none" for c in task_runs)  # no services: no network at all


def _local_runtime_and_image() -> tuple[str, str, dict]:
    """(runtime path, digest-pinned locally present image, extra env) or pytest.skip with the reason."""
    name = os.environ.get("EVOH_TEST_CONTAINER_RUNTIME", "")
    candidates = [name] if name else list(CE.RUNTIME_DISCOVERY)
    reasons, extra = [], {}
    for cand in candidates:
        path = shutil.which(cand)
        if not path:
            reasons.append(f"{cand}: not installed")
            continue
        env = dict(os.environ)
        info = subprocess.run([path, "info"], capture_output=True, text=True, timeout=60, env=env)
        if info.returncode and cand == "podman" and "read-only file system" in info.stderr:
            # Sandboxed hosts mount /run/user read-only; a private runtime directory is enough for the client.
            env["XDG_RUNTIME_DIR"] = tempfile.mkdtemp(prefix="evoh-xdg-")
            info = subprocess.run([path, "info"], capture_output=True, text=True, timeout=60, env=env)
        if info.returncode:
            reasons.append(f"{cand}: `info` failed ({info.stderr.strip().splitlines()[-1][:160] if info.stderr.strip() else info.returncode})")
            continue
        image = os.environ.get("EVOH_TEST_CONTAINER_IMAGE", "")
        if not image:
            listing = subprocess.run([path, "images", "--digests", "--format", "{{.Repository}}@{{.Digest}}"],
                                     capture_output=True, text=True, timeout=60, env=env).stdout.split()
            pinned = [i for i in listing if CE._IMAGE.fullmatch(i) and "<none>" not in i]
            image = next((i for i in pinned if "python" in i), pinned[0] if pinned else "")
        if not image or subprocess.run([path, "image", "inspect", image], capture_output=True, timeout=60, env=env).returncode:
            reasons.append(f"{cand}: no digest-pinned image is present locally (none is pulled)")
            continue
        extra = {k: v for k, v in env.items() if os.environ.get(k) != v}
        return path, image, extra
    pytest.skip("real container test: " + "; ".join(reasons))


def test_real_container_task_with_setup_layer_and_no_pull(tmp_path, monkeypatch):
    runtime, image, extra_env = _local_runtime_and_image()
    for k, v in extra_env.items():
        monkeypatch.setenv(k, v)
    scratch = Path(os.environ.get("EVOH_TEST_CONTAINER_SCRATCH") or tmp_path) / f"evoh-ctr-{os.getpid()}"
    scratch.mkdir(parents=True)
    try:
        probe = scratch / "probe"
        write(probe / "marker", "visible\n")
        seen = subprocess.run([runtime, "run", "--rm", "--pull", "never", "--network", "none", "--mount",
                               f"type=bind,src={probe},dst=/probe,readonly", "--entrypoint", "/bin/sh", image, "-c",
                               "cat /probe/marker"], capture_output=True, text=True, timeout=120)
        if seen.returncode or "visible" not in seen.stdout:
            pytest.skip("real container test: the runtime cannot see this host's scratch directory (remote or "
                        "sandboxed runtime service); set EVOH_TEST_CONTAINER_SCRATCH to a shared directory")
        monkeypatch.setattr(tempfile, "tempdir", str(scratch))
        calls = []
        real = CE._runtime_call
        monkeypatch.setattr(CE, "_runtime_call", lambda argv, timeout: calls.append(list(argv[1:])) or real(argv, timeout))
        b = make_bundle(scratch / "tasks", "container-layer", {"app.sh": "echo app\n"},
                        environment={"kind": "container", "image": image, "network": {"setup": "none"},
                                     "setup": "mkdir -p .deps && echo from-setup > .deps/marker"},
                        checks=[{"name": "layer", "command": "grep -q from-setup .deps/marker && ! touch .deps/x"}],
                        acceptance={"command": "test \"$(cat .deps/marker)\" = from-setup"})
        a = CommandTaskAssessor(profile=GENERIC, container_runtime=runtime, layer_root=scratch / "layers")
        s = load(b)
        checks = a.run_checks(s, s.public.workspace_dir)
        assert checks[0].status == SignalStatus.PASSED, checks[0].output
        assert a.assess_hidden(s, s.public.workspace_dir).details["score"] == 1.0
        assert not any(c[0] == "pull" for c in calls)
        assert sum(c[0] == "exec" and "mkdir -p .deps" in c[-1] for c in calls) == 1  # setup ran once
    finally:
        shutil.rmtree(scratch, ignore_errors=True)

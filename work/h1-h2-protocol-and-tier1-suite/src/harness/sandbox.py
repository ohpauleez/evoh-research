"""Isolated episode workspace builder (clean OPENCODE_CONFIG_DIR + bwrap filesystem isolation,
realistic online_logged network preserved) and adversarial-proof hidden pytest oracle grader."""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[4]
ITEM2B_DIR = REPO_ROOT / "work" / "h1-h2-protocol-and-tier1-suite"
PLUGIN_DIR = ITEM2B_DIR / "plugin"
FEAS_TOOLING = REPO_ROOT / "tooling" / "h1-h2-feasibility"
VENV_DIR = FEAS_TOOLING / ".venv"
RUNS_TMP_ROOT = Path("/tmp/opencode/h1-h2-runs")

FORBIDDEN_SOLVER_CONFIG_NAMES = {
    "conftest.py",
    "pytest.ini",
    "pyproject.toml",
    "setup.cfg",
    "tox.ini",
}


@dataclass(frozen=True)
class EpisodeSandbox:
    run_id: str
    episode_id: str
    root_dir: Path
    workspace_dir: Path
    opencode_config_dir: Path
    telemetry_path: Path

    def cleanup(self) -> None:
        shutil.rmtree(self.root_dir, ignore_errors=True)
        parent = self.root_dir.parent
        try:
            if parent.exists() and not any(parent.iterdir()):
                parent.rmdir()
        except OSError:
            pass


def build_bwrap_argv(
    command: str,
    workspace_dir: Path,
    *,
    venv_dir: Path = VENV_DIR,
    extra_ro_binds: list[tuple[Path, str]] | None = None,
    extra_rw_binds: list[tuple[Path, str]] | None = None,
) -> list[str]:
    """Build Bubblewrap argv isolating filesystem from hidden repo/oracle/config paths while
    preserving network access (`network_mode: online_logged`)."""
    abs_ws = os.path.abspath(str(workspace_dir))
    abs_venv = os.path.abspath(str(venv_dir))
    inner_path = f"/workspace/.sandbox_bin:{abs_venv}/bin:/usr/local/bin:/usr/bin:/bin"
    argv = [
        "/usr/bin/bwrap",
        "--die-with-parent",
        "--unshare-pid",
        "--proc", "/proc",
        "--dev", "/dev",
        "--tmpfs", "/tmp",
        "--ro-bind", "/usr", "/usr",
        "--ro-bind", "/lib", "/lib",
        "--ro-bind-try", "/lib64", "/lib64",
        "--ro-bind", "/bin", "/bin",
        "--ro-bind", "/etc", "/etc",
        "--ro-bind", abs_venv, abs_venv,
        "--bind", abs_ws, "/workspace",
    ]
    for src, dst in extra_ro_binds or []:
        argv.extend(["--ro-bind", os.path.abspath(str(src)), dst])
    for src, dst in extra_rw_binds or []:
        argv.extend(["--bind", os.path.abspath(str(src)), dst])
    argv.extend([
        "--chdir", "/workspace",
        "--clearenv",
        "--setenv", "PATH", inner_path,
        "--setenv", "HOME", "/workspace",
        "--setenv", "TMPDIR", "/tmp",
        "--setenv", "PYTHONDONTWRITEBYTECODE", "1",
        "/bin/sh", "-c", command,
    ])
    return argv


def run_in_bwrap(
    command: str,
    workspace_dir: Path,
    *,
    timeout_s: float = 60.0,
    venv_dir: Path = VENV_DIR,
    extra_ro_binds: list[tuple[Path, str]] | None = None,
    extra_rw_binds: list[tuple[Path, str]] | None = None,
) -> dict[str, Any]:
    argv = build_bwrap_argv(
        command,
        workspace_dir,
        venv_dir=venv_dir,
        extra_ro_binds=extra_ro_binds,
        extra_rw_binds=extra_rw_binds,
    )
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout_s)
        return {
            "returncode": proc.returncode,
            "stdout": proc.stdout,
            "stderr": proc.stderr,
            "timed_out": False,
        }
    except subprocess.TimeoutExpired as exc:
        return {
            "returncode": 124,
            "stdout": (exc.stdout or "") if isinstance(exc.stdout, str) else "",
            "stderr": f"Command timed out after {timeout_s}s",
            "timed_out": True,
        }


def _install_pytest_shim(workspace_dir: Path, venv_dir: Path = VENV_DIR) -> None:
    shim_dir = workspace_dir / ".sandbox_bin"
    shim_dir.mkdir(parents=True, exist_ok=True)
    abs_py = os.path.abspath(str(venv_dir / "bin" / "python"))
    shim = shim_dir / "pytest"
    shim.write_text(f"#!/bin/sh\nexec '{abs_py}' -m pytest \"$@\"\n", encoding="utf-8")
    shim.chmod(shim.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def create_episode_sandbox(
    *,
    run_id: str,
    episode_id: str,
    starter_dir: Path,
    plugin_options: dict[str, Any] | None = None,
    enable_plugin: bool = True,
    max_steps: int = 12,
) -> EpisodeSandbox:
    """Create strictly separated `workspace/` (solver-visible, zero secrets) and
    `opencode-global/opencode.json` (passed via OPENCODE_CONFIG_DIR, never mounted into bwrap)."""
    root_dir = RUNS_TMP_ROOT / run_id / episode_id
    if root_dir.exists():
        shutil.rmtree(root_dir)
    workspace_dir = root_dir / "workspace"
    opencode_config_dir = root_dir / "opencode-global"
    telemetry_dir = root_dir / "telemetry"
    opencode_config_dir.mkdir(parents=True, exist_ok=True)
    telemetry_dir.mkdir(parents=True, exist_ok=True)
    telemetry_path = telemetry_dir / "plugin_telemetry.jsonl"

    shutil.copytree(starter_dir, workspace_dir)
    _install_pytest_shim(workspace_dir)

    abs_plugin = os.path.abspath(str(PLUGIN_DIR))
    abs_venv = os.path.abspath(str(VENV_DIR))

    plugins_cfg: list[Any] = []
    policies: list[dict[str, str]] = [
        {"action": "mcp.use", "resource": "*", "effect": "deny"},
        {"action": "skill.use", "resource": "*", "effect": "deny"},
        {"action": "plugin.use", "resource": "*", "effect": "deny"},
    ]
    if enable_plugin and plugin_options is not None:
        merged_opts = {
            **plugin_options,
            "workspaceDir": os.path.abspath(str(workspace_dir)),
            "venvDir": abs_venv,
            "telemetryOutPath": os.path.abspath(str(telemetry_path)),
        }
        plugins_cfg.append({"package": abs_plugin, "options": merged_opts})
        policies.append({"action": "plugin.use", "resource": abs_plugin, "effect": "allow"})
        policies.append({"action": "plugin.use", "resource": "evoh.h1_h2.memory", "effect": "allow"})

    # Realistic minimal harness: keep webfetch & websearch available (`online_logged`),
    # isolate external directories, unrelated MCPs/skills/plugins, and OpenCode config files!
    opencode_cfg: dict[str, Any] = {
        "$schema": "https://opencode.ai/config.json",
        "update": "disable",
        "share": "disabled",
        "snapshots": False,
        "automations": False,
        "lsp": False,
        "formatter": False,
        "default_agent": "build",
        "agents": {
            "build": {
                "steps": int(max_steps),
            }
        },
        "permissions": [
            {"action": "external_directory", "resource": "*", "effect": "deny"},
            {"action": "subagent", "resource": "*", "effect": "deny"},
            {"action": "question", "resource": "*", "effect": "deny"},
            {"action": "skill", "resource": "*", "effect": "deny"},
            {"action": "browser", "resource": "*", "effect": "deny"},
            {"action": "edit", "resource": ".opencode/**", "effect": "deny"},
            {"action": "edit", "resource": "opencode.json*", "effect": "deny"},
            {"action": "write", "resource": ".opencode/**", "effect": "deny"},
            {"action": "write", "resource": "opencode.json*", "effect": "deny"},
        ],
        "policies": policies,
        "plugins": plugins_cfg,
    }
    (opencode_config_dir / "opencode.json").write_text(
        json.dumps(opencode_cfg, indent=2), encoding="utf-8"
    )

    return EpisodeSandbox(
        run_id=run_id,
        episode_id=episode_id,
        root_dir=root_dir,
        workspace_dir=workspace_dir,
        opencode_config_dir=opencode_config_dir,
        telemetry_path=telemetry_path,
    )


def _copy_allowlisted_sources(
    workspace_dir: Path,
    grade_dir: Path,
    package_source_allowlist: list[str],
) -> list[str]:
    """Copy ONLY declared package `.py` files from solver workspace; NEVER conftest/pytest.ini/pyproject/pth."""
    copied: list[str] = []
    for pattern in package_source_allowlist:
        for src in sorted(workspace_dir.glob(pattern)):
            if not src.is_file() or src.is_symlink():
                continue
            if src.name in FORBIDDEN_SOLVER_CONFIG_NAMES or src.suffix == ".pth":
                continue
            rel = src.relative_to(workspace_dir)
            if any(part.startswith(".opencode") for part in rel.parts):
                continue
            dst = grade_dir / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            copied.append(str(rel))
    return copied


def _parse_junit_xml(xml_path: Path) -> dict[str, Any]:
    if not xml_path.exists():
        return {"tests": 0, "failures": 0, "errors": 0, "skipped": 0, "passed_names": []}
    tree = ET.parse(xml_path)
    root = tree.getroot()
    suites = [root] if root.tag == "testsuite" else list(root.findall("testsuite"))
    tests = sum(int(s.attrib.get("tests", 0)) for s in suites)
    failures = sum(int(s.attrib.get("failures", 0)) for s in suites)
    errors = sum(int(s.attrib.get("errors", 0)) for s in suites)
    skipped = sum(int(s.attrib.get("skipped", 0)) for s in suites)
    passed_names: list[str] = []
    for s in suites:
        for tc in s.findall("testcase"):
            has_bad = (
                tc.find("failure") is not None
                or tc.find("error") is not None
                or tc.find("skipped") is not None
            )
            if not has_bad and tc.attrib.get("name"):
                passed_names.append(str(tc.attrib["name"]))
    return {
        "tests": tests,
        "failures": failures,
        "errors": errors,
        "skipped": skipped,
        "passed_names": sorted(passed_names),
    }


def _extract_expected_test_names(oracle_test_file: Path) -> list[str]:
    import ast

    tree = ast.parse(oracle_test_file.read_text(encoding="utf-8"))
    names = [
        node.name
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_")
    ]
    return sorted(names)


def grade_workspace_against_oracle(
    *,
    workspace_dir: Path,
    oracle_test_file: Path,
    package_source_allowlist: list[str],
    expected_oracle_test_count: int,
    timeout_s: float = 45.0,
) -> dict[str, Any]:
    """Hardened hidden oracle grading inside bwrap:
    - Copies ONLY allowlisted candidate package `.py` files into `/workspace` (no conftest/pytest.ini/pth).
    - Mounts trusted `test_oracle_hidden.py` + `pytest.ini` READ-ONLY at `/grader_ro` (separate from `/workspace`).
    - Writes JUnit XML to a per-run random-nonce path under separate `/grader_out` (never `/workspace`).
    - Verifies exact JUnit count, zero failures/errors/skips, EVERY expected `test_*` function name in
      `<testcase>` elements, AND pytest's stdout completion summary (`<N> passed`) so forged XML + `os._exit(0)` fails."""
    import secrets

    grade_root = workspace_dir.parent / f"_trusted_grade_{secrets.token_hex(4)}"
    cand_dir = grade_root / "cand"
    ro_dir = grade_root / "grader_ro"
    out_dir = grade_root / "grader_out"
    for d in (cand_dir, ro_dir, out_dir):
        d.mkdir(parents=True, exist_ok=True)
    nonce = secrets.token_hex(8)
    expected_names = _extract_expected_test_names(oracle_test_file)

    try:
        copied = _copy_allowlisted_sources(workspace_dir, cand_dir, package_source_allowlist)
        (ro_dir / "pytest.ini").write_text("[pytest]\naddopts =\n", encoding="utf-8")
        shutil.copy2(oracle_test_file, ro_dir / "test_oracle_hidden.py")

        abs_py = os.path.abspath(str(VENV_DIR / "bin" / "python"))
        report_inner = f"/grader_out/report_{nonce}.xml"
        cmd = (
            f"PYTHONPATH=/workspace '{abs_py}' -m pytest -q --noconftest -c /grader_ro/pytest.ini "
            f"-o addopts='' -p no:cacheprovider --strict-markers "
            f"--junitxml={report_inner} /grader_ro/test_oracle_hidden.py"
        )
        res = run_in_bwrap(
            cmd,
            cand_dir,
            timeout_s=timeout_s,
            extra_ro_binds=[(ro_dir, "/grader_ro")],
            extra_rw_binds=[(out_dir, "/grader_out")],
        )
        xml_path = out_dir / f"report_{nonce}.xml"
        junit = _parse_junit_xml(xml_path)
        xml_raw = xml_path.read_text(encoding="utf-8") if xml_path.exists() else ""

        names_ok = (junit["passed_names"] == expected_names) if expected_names else True
        stdout_summary_ok = f"{int(expected_oracle_test_count)} passed" in res["stdout"]
        passed = (
            res["returncode"] == 0
            and junit["tests"] == int(expected_oracle_test_count)
            and junit["failures"] == 0
            and junit["errors"] == 0
            and junit["skipped"] == 0
            and names_ok
            and stdout_summary_ok
        )
        return {
            "passed": passed,
            "returncode": res["returncode"],
            "timed_out": res["timed_out"],
            "copied_files": copied,
            "expected_tests": int(expected_oracle_test_count),
            "junit": junit,
            "junit_xml": xml_raw,
            "stdout": res["stdout"][-4000:],
            "stderr": res["stderr"][-2000:],
        }
    finally:
        shutil.rmtree(grade_root, ignore_errors=True)


def score_workspace_on_immutable_visible_tests(
    *,
    workspace_dir: Path,
    pristine_starter_dir: Path,
    package_source_allowlist: list[str],
    timeout_s: float = 30.0,
) -> dict[str, Any]:
    """Score candidate workspace strictly against immutable authoritative visible starter tests
    (used by H1 multi-attempt selectors so solver edits to visible tests cannot game selection)."""
    vis_dir = workspace_dir.parent / "_trusted_visible_check"
    if vis_dir.exists():
        shutil.rmtree(vis_dir)
    vis_dir.mkdir(parents=True, exist_ok=True)
    try:
        _copy_allowlisted_sources(workspace_dir, vis_dir, package_source_allowlist)
        # Copy pristine visible test files from starter_dir
        vis_tests: list[str] = []
        for tf in sorted(pristine_starter_dir.rglob("test_*.py")):
            rel = tf.relative_to(pristine_starter_dir)
            dst = vis_dir / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(tf, dst)
            vis_tests.append(f"/workspace/{rel}")
        (vis_dir / "pytest.ini").write_text("[pytest]\naddopts =\n", encoding="utf-8")
        abs_py = os.path.abspath(str(VENV_DIR / "bin" / "python"))
        targets = " ".join(f"'{t}'" for t in vis_tests)
        cmd = (
            f"'{abs_py}' -m pytest -q --noconftest -c /workspace/pytest.ini "
            f"-o addopts='' -p no:cacheprovider --junitxml=/workspace/vis_report.xml {targets}"
        )
        res = run_in_bwrap(cmd, vis_dir, timeout_s=timeout_s)
        junit = _parse_junit_xml(vis_dir / "vis_report.xml")
        n_pass = max(0, junit["tests"] - junit["failures"] - junit["errors"] - junit["skipped"])
        pass_rate = float(n_pass) / float(max(junit["tests"], 1))
        return {
            "all_visible_passed": res["returncode"] == 0 and junit["tests"] > 0 and junit["skipped"] == 0,
            "pass_rate": round(pass_rate, 4),
            "junit": junit,
            "stdout": res["stdout"][-2000:],
        }
    finally:
        shutil.rmtree(vis_dir, ignore_errors=True)

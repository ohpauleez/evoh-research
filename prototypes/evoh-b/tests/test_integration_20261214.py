"""Integration checks of the 2026-12-14 work (general harness): generic streams need no Java toolchain. No provider calls."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from core.cli import main as evoh_cli_main
from tests.test_taskspec_stream_20261214 import _manifest, make_bundle


def _no_jdk(*_a, **_k):
    raise RuntimeError("no JDK found (test)")


def test_a_command_task_stream_needs_no_java_toolchain(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                         capsys: pytest.CaptureFixture[str]) -> None:
    root = tmp_path / "tasks"
    bundle = make_bundle(root)
    man = _manifest(tmp_path, [bundle])
    monkeypatch.setattr("core.tasks.toolchain_from_config", _no_jdk)
    rc = evoh_cli_main(["stream", "--isolated-config", "--tasks-dir", str(root), "--manifest", str(man),
                        "--out-dir", str(tmp_path / "out"), "--dry-run"])
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "not-required" in out


def test_a_maven_task_stream_still_requires_the_toolchain(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.support.research_paths import WORK

    research_config = WORK / "evoh-b" / "evoh-research.toml"  # the research task roots and manifests
    if not research_config.is_file():
        pytest.skip("research configuration not present")
    monkeypatch.setattr("core.tasks.toolchain_from_config", _no_jdk)
    with pytest.raises(SystemExit, match="toolchain"):
        evoh_cli_main(["stream", "--isolated-config", "--config", str(research_config), "--task", "gson-56283e3343",
                       "--out-dir", str(tmp_path / "out"), "--dry-run"])

"""Test-session configuration: every test resolves the research configuration in isolation.

`EVOH_ISOLATED_CONFIG=1` and `EVOH_CONFIG=<repo>/work/evoh-b/evoh-research.toml` keep the research task roots,
manifests and toolchain without depending on the machine's user (`$XDG_CONFIG_HOME/evoh/evoh.toml`) or repository
(`.evoh/evoh.toml`) files. Run locations (`core/paths.py`) go under the session's base temporary directory, so tests
never write to `~/.local/share/evoh` or `~/.cache/evoh`. Tests of generic defaults override these with `monkeypatch`.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Iterator

import pytest

RESEARCH_CONFIG = Path(__file__).resolve().parents[3] / "work" / "evoh-b" / "evoh-research.toml"

os.environ["EVOH_ISOLATED_CONFIG"] = "1"
os.environ["EVOH_CONFIG"] = str(RESEARCH_CONFIG)


@pytest.fixture(scope="session", autouse=True)
def _evoh_run_paths(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    root = tmp_path_factory.mktemp("evoh-run-paths")
    saved = {k: os.environ.get(k) for k in ("EVOH_RUNS_ROOT", "EVOH_WORKSPACE_ROOT", "EVOH_M2_LOCAL", "EVOH_TMP_ROOT")}
    for key, sub in (("EVOH_RUNS_ROOT", "runs"), ("EVOH_WORKSPACE_ROOT", "ws"), ("EVOH_M2_LOCAL", "m2"), ("EVOH_TMP_ROOT", "tmp")):
        os.environ[key] = str(root / sub)
    yield root
    for k, v in saved.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v

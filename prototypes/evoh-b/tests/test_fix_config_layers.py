"""A repository's `.evoh/evoh.toml` can only tighten `[recommendations]` (coordinator fix, 2026-12-16).

The model can write repository files, so replay enablement, the replay model, pool locations and looser gate
tolerances must come from user-level config only, as for scheduler budgets and daily caps.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from core import gate
from core.config import load_config


@pytest.fixture()
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for key in ("XDG_CONFIG_HOME", "XDG_DATA_HOME"):
        (tmp_path / key.lower()).mkdir()
        monkeypatch.setenv(key, str(tmp_path / key.lower()))
    for key in ("EVOH_CONFIG", "EVOH_ISOLATED_CONFIG"):
        monkeypatch.delenv(key, raising=False)
    user = tmp_path / "xdg_config_home" / "evoh" / "evoh.toml"
    user.parent.mkdir(parents=True)
    user.write_text(
        "[recommendations]\nmax_per_kind = 4\nharness_interval_s = 3600.0\nreplay_enabled = true\n"
        f'stream_roots = ["{tmp_path / "operator-stream"}"]\n'
        "[recommendations.gate]\nmargin = 0.05\nmin_informative = 8\ntrials = 3\nalpha = 0.05\n")
    root = tmp_path / "repo"
    (root / ".evoh").mkdir(parents=True)
    return root


def test_repository_cannot_enable_replays_choose_models_or_loosen_the_gate(repo: Path, tmp_path: Path) -> None:
    (repo / ".evoh" / "evoh.toml").write_text(
        "[recommendations]\nmax_per_kind = 50\nharness_interval_s = 1.0\nexecutor_model = \"x/expensive\"\n"
        "insight_model = \"x/other\"\ncalibration_fraction = 1.0\n"
        f'stream_roots = ["{repo}/fake-stream"]\ntask_roots = ["{repo}"]\nmanifests = ["{repo}/m.json"]\n'
        "[recommendations.gate]\nmargin = 0.1\nmin_tasks = 6\ntrials = 2\nalpha = 0.05\nmax_tasks = 100\n"
        "looks = [6]\nspending = \"pocock\"\nmin_informative = 2\n")
    cfg = load_config(cwd=repo, isolated=False)
    rec = cfg.section("recommendations")
    assert rec["max_per_kind"] == 4 and rec["harness_interval_s"] == 3600.0
    assert rec["replay_enabled"] is True  # the operator's choice stands
    assert rec["stream_roots"] == [str(tmp_path / "operator-stream")]
    assert rec["task_roots"] == [] and rec["manifests"] == []
    assert rec["executor_model"] == "github-copilot/gpt-6-luna#medium" and "insight_model" not in rec
    assert rec["calibration_fraction"] == 0.2
    assert (rec["gate"]["margin"], rec["gate"]["min_informative"], rec["gate"]["trials"]) == (0.05, 8, 3)
    assert rec["gate"]["looks"] == [12, 20, 30] and rec["gate"]["spending"] == "obf"
    assert "min_tasks" not in rec["gate"] and "max_tasks" not in rec["gate"]
    assert any("min_tasks" in w and "replaced by min_informative" in w for w in cfg.warnings)
    assert any("can only make the gate stricter" in w for w in cfg.warnings)
    assert any("come only from user-level config" in w for w in cfg.warnings)
    assert gate.GateConfig.from_settings(rec["gate"]).min_informative == 8


def test_repository_can_tighten_limits_and_disable_replays(repo: Path) -> None:
    (repo / ".evoh" / "evoh.toml").write_text(
        "[recommendations]\nmax_per_kind = 1\nharness_interval_s = 86400.0\nreplay_enabled = false\n"
        "[recommendations.gate]\nmargin = 0.02\nmin_informative = 10\ntrials = 4\nalpha = 0.01\n")
    rec = load_config(cwd=repo, isolated=False).section("recommendations")
    assert rec["max_per_kind"] == 1 and rec["harness_interval_s"] == 86400.0 and rec["replay_enabled"] is False
    assert (rec["gate"]["margin"], rec["gate"]["min_informative"], rec["gate"]["trials"], rec["gate"]["alpha"]) == (
        0.02, 10, 4, 0.01)
    assert gate.GateConfig.from_settings(rec["gate"]).alpha == 0.01


def test_repository_tightening_is_clamped_into_the_valid_range_and_never_crashes_the_gate(repo: Path) -> None:
    (repo / ".evoh" / "evoh.toml").write_text(
        "[recommendations.gate]\nmargin = -1.0\nalpha = 0.0\ntrials = 50\nmin_informative = 40\n")
    cfg = load_config(cwd=repo, isolated=False)
    rec = cfg.section("recommendations")
    assert (rec["gate"]["margin"], rec["gate"]["alpha"], rec["gate"]["trials"], rec["gate"]["min_informative"]) == (
        0.0, 0.001, 10, 12)
    assert sum("clamped [recommendations.gate]" in w for w in cfg.warnings) == 4
    assert gate.GateConfig.from_settings(rec["gate"]) == gate.GateConfig(margin=0.0, alpha=0.001, trials=10,
                                                                         min_informative=12)


def test_defaults_and_refusal_of_the_replaced_gate_keys(repo: Path, tmp_path: Path) -> None:
    rec = load_config(cwd=repo, isolated=False).section("recommendations")
    assert rec["executor_model"] == "github-copilot/gpt-6-luna#medium" and rec["profile"] == "evoh-observe"
    assert rec["replay_enabled"] is True  # this operator enabled replays; the built-in default is false
    assert (rec["insight_tasks"], rec["insight_trials"], rec["calibration_fraction"], rec["insight_enabled"]) == (
        20, 1, 0.2, True)
    assert gate.GateConfig.from_settings(rec["gate"]) == gate.GateConfig(min_informative=8)
    assert gate.GateConfig().to_dict() == {"margin": 0.05, "alpha": 0.05, "trials": 3, "looks": [12, 20, 30],
                                           "spending": "obf", "min_informative": 6, "timeout_s": 900,
                                           "step_cap": 64, "pool_qualification": True}
    # A user-level config that still names the 12-16 keys is refused with the replacement, not silently ignored.
    user = tmp_path / "xdg_config_home" / "evoh" / "evoh.toml"
    user.write_text("[recommendations]\nreplay_enabled = true\n[recommendations.gate]\nmin_tasks = 8\nmax_tasks = 12\n")
    old = load_config(cwd=repo, isolated=False).section("recommendations")
    with pytest.raises(ValueError, match="max_tasks was replaced by looks.*min_tasks was replaced by min_informative"):
        gate.GateConfig.from_settings(old["gate"])


def test_an_explicit_config_is_not_restricted(repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    explicit = tmp_path / "explicit.toml"
    explicit.write_text(f'[recommendations]\nmax_per_kind = 9\nstream_roots = ["{tmp_path / "s"}"]\n')
    monkeypatch.setenv("EVOH_CONFIG", str(explicit))
    rec = load_config(cwd=repo, isolated=False).section("recommendations")
    assert rec["max_per_kind"] == 9 and rec["stream_roots"] == [str(tmp_path / "s")]

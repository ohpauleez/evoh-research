"""Scenario: scratch overrides work without changing Prototype A's run layout or calling a provider."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from core import belief_check, gateway, paths, role_model, t1_calibration
from core.config import ModelRef


def test_scratch_parent_uses_override_then_system_temp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    configured = tmp_path / 'configured scratch' / 'nested'
    monkeypatch.setenv('EVOH_TMP_ROOT', str(configured))
    assert paths.tmp_root() == configured and configured.is_dir()
    monkeypatch.delenv('EVOH_TMP_ROOT')
    monkeypatch.setattr(paths.tempfile, 'gettempdir', lambda: str(tmp_path / 'system-temp'))
    assert paths.tmp_root() == tmp_path / 'system-temp'


def test_role_session_uses_configured_scratch_and_cleans_up(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    configured = tmp_path / 'configured scratch'
    monkeypatch.setenv('EVOH_TMP_ROOT', str(configured))
    seen = []

    class Service:
        def __init__(self, **kwargs):
            root = kwargs['state_root'].parent
            assert root.parent == configured and root.is_dir()
            assert kwargs['workspace_dir'].parent == root
            seen.append(root)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return None

        def generate_exact(self, **kwargs):
            return SimpleNamespace(text='offline', cost=0.0)

    monkeypatch.setattr(gateway, 'OpenCodeGatewayService', Service)
    call = role_model.role_model_fn(ModelRef.parse('fixture/model'), 'test_writer', seed_copilot=False)
    assert call('system', 'user') == ('offline', 0.0)
    assert seen and not seen[0].exists()


@pytest.mark.parametrize('operation', ['calibration', 'belief'])
@pytest.mark.parametrize('explicit_scratch', [False, True])
def test_replay_scratch_uses_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str, explicit_scratch: bool) -> None:
    configured = tmp_path / 'configured scratch'
    monkeypatch.setenv('EVOH_TMP_ROOT', str(configured))
    seen = []
    mkdtemp = paths.tempfile.mkdtemp

    def capture(*args, **kwargs):
        assert not explicit_scratch, 'an explicit scratch directory must bypass the default allocation'
        assert Path(kwargs['dir']) == configured
        result = Path(mkdtemp(*args, **kwargs))
        seen.append(result)
        return str(result)

    monkeypatch.setattr(paths.tempfile, 'mkdtemp', capture)
    scratch = tmp_path/'explicit' if explicit_scratch else None
    if operation == 'calibration':
        t1_calibration.calibrate([], tmp_path/'output', tasks_root=tmp_path, context_fn=lambda *_: None, scratch=scratch)
    else:
        belief_check.belief_check([], tmp_path, tmp_path/'output', run_oracle=False, scratch=scratch)
    if explicit_scratch:
        assert not seen and not configured.exists()
    else:
        assert seen and not seen[0].exists()


def test_gate_cli_explicit_work_does_not_touch_default_scratch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from core import p1_gates

    def unexpected():
        pytest.fail('explicit --work must not resolve or create the default scratch parent')

    monkeypatch.setattr(paths, 'tmp_root', unexpected)
    seen = []
    monkeypatch.setattr(p1_gates, 'run_gates', lambda out, *, work: seen.append(work) or {'summary': {'automated_gates_pass': True}})
    assert p1_gates.main(['--work', str(tmp_path/'explicit')]) == 0
    assert seen == [tmp_path/'explicit']

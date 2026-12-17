"""Scenario: existing scratch configuration governs auxiliary work, without provider calls."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace

import pytest

from core import belief_check, gateway, opus_replay, role_model, t1_calibration
from core.config import ModelRef


@pytest.mark.parametrize('explicit_config', [False, True])
def test_role_session_uses_configured_scratch_and_cleans_up(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, explicit_config: bool) -> None:
    configured = tmp_path / 'configured scratch'
    cfg = None
    if explicit_config:
        monkeypatch.delenv('EVOH_TMP_ROOT', raising=False)
        cfg = SimpleNamespace(section=lambda _: {'tmp_root': str(configured)})
    else:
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
    call = role_model.role_model_fn(ModelRef.parse('fixture/model'), 'test_writer', seed_copilot=False, cfg=cfg)
    assert call('system', 'user') == ('offline', 0.0)
    assert seen and not seen[0].exists()


@pytest.mark.parametrize('operation', ['calibration', 'belief'])
@pytest.mark.parametrize('explicit_scratch', [False, True])
def test_replay_scratch_uses_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str, explicit_scratch: bool) -> None:
    configured = tmp_path / 'configured scratch'
    monkeypatch.setenv('EVOH_TMP_ROOT', str(configured))
    seen = []
    mkdtemp = tempfile.mkdtemp

    def capture(*args, **kwargs):
        assert not explicit_scratch, 'an explicit scratch directory must bypass the default allocation'
        assert Path(kwargs['dir']) == configured
        result = Path(mkdtemp(*args, **kwargs))
        seen.append(result)
        return str(result)

    monkeypatch.setattr(tempfile, 'mkdtemp', capture)
    scratch = tmp_path/'explicit' if explicit_scratch else None
    if operation == 'calibration':
        t1_calibration.calibrate([], tmp_path/'output', tasks_root=tmp_path, context_fn=lambda *_: None, scratch=scratch)
    else:
        belief_check.belief_check([], tmp_path, tmp_path/'output', run_oracle=False, scratch=scratch)
    if explicit_scratch:
        assert not seen and not configured.exists()
    else:
        assert seen and not seen[0].exists()


def test_stage_replay_uses_resolved_config_for_mock_output_and_dry_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    configured = tmp_path / 'config scratch'
    monkeypatch.delenv('EVOH_TMP_ROOT', raising=False)
    model = ModelRef.parse('fixture/model')
    cfg = SimpleNamespace(roles={'improver_author': model, 'executor': model},
                          section=lambda name: {'tmp_root': str(configured)} if name == 'paths' else {})
    spec = SimpleNamespace(variant=model.canonical, source='fixture spec')
    monkeypatch.setattr(opus_replay.ReplaySpec, 'load', lambda _: spec)
    monkeypatch.setattr(opus_replay, 'config_from_args', lambda _: cfg)
    seen = []

    def plan(args, folder, **kwargs):
        assert folder.parent == configured and folder.is_dir()
        seen.append(folder)
        return []

    monkeypatch.setattr(opus_replay, 'plan_stages', plan)
    args = argparse.Namespace(spec='fixture', mock=True, dry_run=True, out_dir=None, variant=None, executor_variant=None,
                              replicates=1, cap_usd=1.0, margin_usd=0.0)
    report = opus_replay.run_opus_replay(args)
    assert report['out_dir'] == str(configured/'opus-replay-mock')
    assert report['status'] == 'planned' and seen and not seen[0].exists()
    args.out_dir = str(tmp_path/'explicit-output')
    assert opus_replay.run_opus_replay(args)['out_dir'] == args.out_dir


@pytest.mark.parametrize('environment_override', [False, True])
@pytest.mark.parametrize('dry_run', [False, True])
def test_stage_replay_cli_anchors_scratch_and_honors_environment_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, environment_override: bool, dry_run: bool,
) -> None:
    """Real CLI/config/spec loading; stub only stage work so no model or archived source is touched."""
    settings = tmp_path/'settings'
    settings.mkdir()
    config = settings/'evoh.toml'
    config.write_text('[paths]\ntmp_root = "scratch with spaces"\n')
    spec = settings/'spec.json'
    spec.write_text(json.dumps({'schema': opus_replay.SPEC_SCHEMA, 'study_root': 'recorded', 'tasks_dirs': ['tasks'],
                               'stages': ['fixture:inv1'], 'variant': 'fixture/model'}))
    expected = tmp_path/'environment scratch' if environment_override else settings/'scratch with spaces'
    if environment_override:
        monkeypatch.setenv('EVOH_TMP_ROOT', str(expected))
    else:
        monkeypatch.delenv('EVOH_TMP_ROOT', raising=False)
    elsewhere = tmp_path/'unrelated-cwd'
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    seen = []
    output = tmp_path/'explicit output'

    def plan(args, folder, *, spec, cfg):
        assert spec.study_root == settings/'recorded' and spec.tasks_dirs == (settings/'tasks',)
        assert cfg.section('paths')['tmp_root'] == str(settings/'scratch with spaces')
        assert folder.is_dir()
        assert (folder.parent == expected if args.dry_run else folder == output)
        seen.append(folder)
        return []

    monkeypatch.setattr(opus_replay, 'plan_stages', plan)
    monkeypatch.setattr(opus_replay, 'gateway_session_fn', lambda **_: None)

    def run_stages(plans, **kwargs):
        from core.paths import tmp_root

        assert not plans and kwargs['out_dir'] == output
        assert tmp_root() == expected and Path(tempfile.gettempdir()) == expected
        return {'status': 'stubbed', 'out_dir': str(output)}

    monkeypatch.setattr(opus_replay, 'run_stages', run_stages)
    parser = argparse.ArgumentParser()
    opus_replay.add_opus_replay_parser(parser.add_subparsers())
    mode = ['--mock', '--dry-run'] if dry_run else ['--out-dir', str(output)]
    args = parser.parse_args(['opus-replay', '--spec', str(spec), '--config', str(config), '--isolated-config', *mode])
    saved_root, saved_tmp = opus_replay.os.environ.get('EVOH_TMP_ROOT'), tempfile.tempdir
    report = opus_replay.run_opus_replay(args)
    assert report['out_dir'] == str(expected/'opus-replay-mock' if dry_run else output)
    assert seen and (not seen[0].exists() if dry_run else seen[0].is_dir())
    assert opus_replay.os.environ.get('EVOH_TMP_ROOT') == saved_root and tempfile.tempdir == saved_tmp


@pytest.mark.parametrize('prior_override', [False, True])
def test_stream_scratch_context_uses_paths_contract_and_restores_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, prior_override: bool,
) -> None:
    import os
    from core.evoh_b_cli import _tmp_on_disk
    from core.paths import tmp_root

    if prior_override:
        monkeypatch.setenv('EVOH_TMP_ROOT', str(tmp_path/'prior'))
    else:
        monkeypatch.delenv('EVOH_TMP_ROOT', raising=False)
    saved = (os.environ.get('EVOH_TMP_ROOT'), os.environ.get('TMPDIR'), tempfile.tempdir)
    configured = tmp_path/'stream scratch'
    with pytest.raises(RuntimeError, match='fixture interruption'):
        with _tmp_on_disk(configured):
            assert tmp_root() == configured and Path(tempfile.gettempdir()) == configured
            with _tmp_on_disk(configured/'nested'):
                assert tmp_root() == configured/'nested'
            assert tmp_root() == configured
            raise RuntimeError('fixture interruption')
    assert (os.environ.get('EVOH_TMP_ROOT'), os.environ.get('TMPDIR'), tempfile.tempdir) == saved


@pytest.mark.parametrize('mode', ['repeats', 'rerun'])
def test_calibration_cli_propagates_scratch_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    monkeypatch.delenv('EVOH_TMP_ROOT', raising=False)
    config = tmp_path/'evoh.toml'
    config.write_text('[paths]\ntmp_root = "calibration scratch"\n')
    expected = tmp_path/'calibration scratch'
    allocations = []
    mkdtemp = tempfile.mkdtemp

    def capture(*args, **kwargs):
        assert Path(kwargs['dir']) == expected
        result = Path(mkdtemp(*args, **kwargs))
        allocations.append(result)
        return str(result)

    monkeypatch.setattr(tempfile, 'mkdtemp', capture)
    monkeypatch.setattr(t1_calibration, 'load_corpus', lambda _: [])
    calibrate = t1_calibration.calibrate

    def offline_calibrate(*args, **kwargs):
        return calibrate(*args, **kwargs, context_fn=lambda *_: None)

    monkeypatch.setattr(t1_calibration, 'calibrate', offline_calibrate)
    options = ['--repeats', '1'] if mode == 'repeats' else ['--rerun-worker', 'fixture']
    assert t1_calibration.main(['t1-calibrate', '--study-roots', str(tmp_path), '--tasks-root', str(tmp_path),
                                '--out', str(tmp_path/'output'), '--config', str(config), '--isolated-config', *options]) == 0
    assert len(allocations) == (2 if mode == 'repeats' else 1)
    assert all(not path.exists() for path in allocations)

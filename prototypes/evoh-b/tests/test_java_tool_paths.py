"""Generated public VEK checks use explicit/PATH JDKs and fail closed on the wrong major."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from core.vek_tasks import _CHECK_SH
from core import rlm_tool


def _jdk(root: Path, major: int) -> Path:
    home = root/f'vendor jdk {major}'
    (home/'bin').mkdir(parents=True)
    compiler = home/'bin/javac'
    compiler.write_text(f'#!/bin/sh\nif [ "$1" = "-version" ]; then echo "javac {major}.0.1"; fi\n')
    compiler.chmod(0o755)
    return home


@pytest.mark.parametrize('selection', ['JAVA_HOME', 'EVOH_JAVA21_HOME', 'PATH'])
def test_public_vek_check_discovers_jdk_with_spaces(tmp_path: Path, selection: str) -> None:
    java = _jdk(tmp_path, 21)
    (tmp_path/'src').mkdir()
    (tmp_path/'src/StateKernel.java').write_text('class StateKernel {}')
    openjml = tmp_path/'openjml'
    openjml.mkdir()
    verifier = openjml/'openjml'
    verifier.write_text('#!/bin/sh\nprintf "Valid: 1\\nInvalid: 0\\nInfeasible: 0\\nTimeout: 0\\nError: 0\\nSkipped: 0\\n"\n')
    verifier.chmod(0o755)
    script = tmp_path/'check.sh'
    script.write_text(_CHECK_SH.replace('__N_METHODS__', '1'))
    env = {k: v for k, v in os.environ.items() if k not in ('JAVA_HOME', 'EVOH_JAVA21_HOME')}
    env.update(OPENJML_HOME=str(openjml), PATH='/usr/bin:/bin')
    if selection == 'PATH':
        env['PATH'] = str(java/'bin')+':'+env['PATH']
    else:
        env[selection] = str(java)
    if selection == 'EVOH_JAVA21_HOME':
        env['JAVA_HOME'] = str(tmp_path/'invalid lower precedence home')
    result = subprocess.run(['/bin/bash', str(script)], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stdout+result.stderr
    assert 'PUBLIC_CHECK_PASS' in result.stdout


def test_public_vek_check_refuses_an_explicit_wrong_major(tmp_path: Path) -> None:
    java = _jdk(tmp_path, 25)
    script = tmp_path/'check.sh'
    script.write_text(_CHECK_SH.replace('__N_METHODS__', '1'))
    env = dict(os.environ, JAVA_HOME=str(java), EVOH_JAVA21_HOME='', PATH='/usr/bin:/bin')
    result = subprocess.run(['/bin/bash', str(script)], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=15)
    assert result.returncode == 2 and 'JDK 21 required' in result.stdout
    assert not (tmp_path/'out').exists()


def test_missing_jfr_is_an_explicit_omission(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('EVOH_JAVA21_HOME', str(tmp_path/'missing jdk'))
    assert 'jfr unavailable: FileNotFoundError' in rlm_tool._jfr_text(tmp_path/'recording.jfr')


def test_jfr_calls_mount_only_the_explicit_jdk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from core import kernel_sandbox

    home = _jdk(tmp_path, 21)
    jfr = home/'bin/jfr'
    jfr.write_text('#!/bin/sh\nexit 0\n')
    jfr.chmod(0o755)
    recording = tmp_path/'recording.jfr'
    recording.write_bytes(b'fixture recording')
    monkeypatch.setenv('EVOH_JAVA21_HOME', str(home))
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        assert argv[0] == str(jfr)
        assert kwargs['readonly'] == [kwargs['cwd'], home]
        assert Path.home() not in kwargs['readonly']
        return SimpleNamespace(output='fixture JFR output')

    monkeypatch.setattr(kernel_sandbox, 'run_untrusted', run)
    assert '# Hot methods' in rlm_tool._jfr_text(recording)
    assert len(calls) == 2

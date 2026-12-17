"""Java overrides are honored at use; unavailable optional JFR evidence stays an omission."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from core import java_tools, rlm_tool, tasks


def test_task_toolchain_uses_explicit_jdk_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path/'selected jdk'
    (home/'bin').mkdir(parents=True)
    (home/'release').write_text('JAVA_VERSION="21.0.1"\n')
    for name in ('java', 'javac'):
        tool = home/'bin'/name
        tool.write_text('#!/bin/sh\nexit 0\n')
        tool.chmod(0o755)
    monkeypatch.delenv('EVOH_JAVA21_HOME', raising=False)
    monkeypatch.setenv('JAVA_HOME', str(home))
    toolchain = tasks.discover_java_toolchain(mvn_bin=tmp_path/'maven/bin/mvn', m2_repo=tmp_path/'m2')
    assert toolchain.java_home == home
    (home/'release').write_text('JAVA_VERSION="25.0.1"\n')
    with pytest.raises(RuntimeError, match='required JDK 21, found 25'):
        tasks.discover_java_toolchain(mvn_bin=tmp_path/'mvn')


def test_missing_jfr_is_an_explicit_omission(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('EVOH_JAVA21_HOME', str(tmp_path/'missing jdk'))
    assert 'jfr unavailable: FileNotFoundError' in rlm_tool._jfr_text(tmp_path/'recording.jfr')
    with pytest.raises(FileNotFoundError):
        java_tools.java_tool('jfr')


def test_jfr_calls_use_the_explicit_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path/'explicit jdk'
    (home/'bin').mkdir(parents=True)
    jfr = home/'bin/jfr'
    jfr.write_text('#!/bin/sh\nexit 0\n')
    jfr.chmod(0o755)
    monkeypatch.setenv('EVOH_JAVA21_HOME', str(home))
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(stdout='fixture JFR output')

    monkeypatch.setattr(rlm_tool.subprocess, 'run', run)
    assert '# Hot methods' in rlm_tool._jfr_text(tmp_path/'recording.jfr')
    assert len(calls) == 2 and all(argv[0] == str(jfr) for argv in calls)

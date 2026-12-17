"""Published paths resolve explicitly; recorded identities and command text are not rewritten."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from core import config
from core.paths import ENV_VARS, resolve_published_path, resolve_run_paths
from core.registry import REPO_ROOT


@pytest.fixture
def isolated_roots(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    for variable in (*ENV_VARS.values(), 'XDG_CACHE_HOME', 'XDG_DATA_HOME', 'JAVA_HOME'):
        monkeypatch.delenv(variable, raising=False)
    home = tmp_path/'environment home'
    monkeypatch.setenv('HOME', str(home))
    return home


def test_repository_root_is_relocatable_and_preserves_spaces(tmp_path: Path) -> None:
    relocated = tmp_path/'relocated checkout'
    elsewhere = tmp_path/'config location'
    assert resolve_published_path('${REPO_ROOT}/work/source tree', repo_root=relocated, base=elsewhere) == relocated/'work/source tree'
    assert resolve_published_path('${REPO_ROOT}/work') == REPO_ROOT/'work'


def test_ordinary_paths_keep_file_relative_anchoring(tmp_path: Path) -> None:
    base = tmp_path/'config location'
    assert resolve_published_path('relative folder/file name', base=base) == base/'relative folder/file name'
    assert resolve_published_path('../sibling/file name', base=base) == tmp_path/'sibling/file name'
    absolute = tmp_path/'absolute file'
    assert resolve_published_path(absolute, base=base) == absolute


def test_home_and_default_run_roots_follow_current_environment(isolated_roots: Path) -> None:
    home = isolated_roots
    assert resolve_published_path('${HOME}/.config/settings') == home/'.config/settings'
    assert resolve_published_path('~/local data') == home/'local data'
    assert resolve_published_path('${XDG_CACHE_HOME}/evoh') == home/'.cache/evoh'
    assert resolve_published_path('${XDG_DATA_HOME}/evoh') == home/'.local/share/evoh'
    assert resolve_published_path('${M2_REPO}') == home/'.m2/repository'
    defaults = resolve_run_paths({})
    for field in ENV_VARS:
        assert resolve_published_path('${'+field.upper()+'}') == getattr(defaults, field)


@pytest.mark.parametrize('resolved_config', [False, True])
def test_configured_run_cache_and_toolchain_roots(
    isolated_roots: Path, tmp_path: Path, resolved_config: bool, monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path/'checkout with spaces'
    settings = {
        'paths': {'runs_root': '${REPO_ROOT}/runs', 'workspace_root': '${RUNS_ROOT}/workspaces',
                  'cache_root': '${REPO_ROOT}/cache', 'm2_local': '${CACHE_ROOT}/writable m2', 'tmp_root': '${CACHE_ROOT}/tmp'},
        'toolchain': {'java_home': '${REPO_ROOT}/vendor jdk', 'mvn': '${REPO_ROOT}/vendor maven/bin/mvn',
                      'm2_repo': '${CACHE_ROOT}/answer free m2'},
    }
    cfg = SimpleNamespace(section=lambda name: settings.get(name, {})) if resolved_config else settings
    expected = {
        'RUNS_ROOT': repo/'runs', 'WORKSPACE_ROOT': repo/'runs/workspaces', 'CACHE_ROOT': repo/'cache',
        'TMP_ROOT': repo/'cache/tmp', 'M2_LOCAL': repo/'cache/writable m2', 'JAVA_HOME': repo/'vendor jdk',
        'MVN': repo/'vendor maven/bin/mvn', 'MAVEN_BIN': repo/'vendor maven/bin/mvn',
        'MAVEN_HOME': repo/'vendor maven', 'M2_REPO': repo/'cache/answer free m2',
    }
    for marker, directory in expected.items():
        assert resolve_published_path('${'+marker+'}/child', cfg=cfg, repo_root=repo) == directory/'child'
    monkeypatch.setenv('EVOH_TMP_ROOT', str(tmp_path/'environment override'))
    assert resolve_published_path('${TMP_ROOT}/child', cfg=cfg, repo_root=repo) == tmp_path/'environment override/child'


def test_explicit_bindings_can_resolve_unknown_roots_and_override_inference(isolated_roots: Path, tmp_path: Path) -> None:
    bindings = {'HOST_PATH': '${REPO_ROOT}/external mount', 'REPO_ROOT': tmp_path/'bound checkout',
                'MVN': tmp_path/'explicit maven/bin/mvn'}
    assert resolve_published_path('${HOST_PATH}/file', bindings=bindings) == tmp_path/'bound checkout/external mount/file'
    assert resolve_published_path('${MAVEN_HOME}', bindings=bindings) == tmp_path/'explicit maven'
    assert resolve_published_path('${PRIVATE_TOOL}/file', base=tmp_path, bindings={'PRIVATE_TOOL': 'relative root'}) == tmp_path/'relative root/file'


@pytest.mark.parametrize('marker', ['HOST_PATH', 'UNKNOWN_ROOT', 'PATH', 'CACHE_ROOT', 'MAVEN_HOME'])
def test_unknown_or_undetermined_roots_require_bindings(
    isolated_roots: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, marker: str,
) -> None:
    monkeypatch.setenv(marker, str(tmp_path/'must not be read from arbitrary environment'))
    with pytest.raises(ValueError, match='explicit binding'):
        resolve_published_path('${'+marker+'}/file')


@pytest.mark.parametrize('value', [
    '${HOME:-/fallback}/file', '${HOME}suffix', '${HOME}/nested/${UNKNOWN}',
    'relative/${HOME}/file', '$HOME/file', '$(touch unwanted)', '${HOME', '${}/file',
])
def test_shell_or_embedded_marker_expressions_are_not_supported(isolated_roots: Path, value: str) -> None:
    with pytest.raises(ValueError, match='one leading'):
        resolve_published_path(value)


def test_cycles_are_errors_not_recursion_or_guessed_roots(isolated_roots: Path) -> None:
    with pytest.raises(ValueError, match='cyclic published path roots'):
        resolve_published_path('${FIRST}', bindings={'FIRST': '${SECOND}', 'SECOND': '${FIRST}'})
    with pytest.raises(ValueError, match='cyclic published path roots'):
        resolve_published_path('${TMP_ROOT}', cfg={'paths': {'tmp_root': '${WORKSPACE_ROOT}/tmp',
                                                            'workspace_root': '${TMP_ROOT}/ws'}})


def test_config_path_fields_resolve_published_roots_but_commands_stay_literal(isolated_roots: Path, tmp_path: Path) -> None:
    file = tmp_path/'settings.toml'
    file.write_text('''[paths]
cache_root = "${HOME}/cache directory"
tmp_root = "${CACHE_ROOT}/tmp"
task_roots = ["${REPO_ROOT}/tasks", "relative tasks"]
[toolchain]
java_home = "${HOME}/selected jdk"
mvn = "${REPO_ROOT}/vendor maven/bin/mvn"
m2_repo = "${CACHE_ROOT}/m2"
container_runtime = "podman"
[runtime]
command = "echo ${UNKNOWN_COMMAND_VARIABLE}"
''')
    cfg = config.load_config(file, isolated=True)
    assert cfg.section('paths')['tmp_root'] == str(isolated_roots/'cache directory/tmp')
    assert cfg.section('paths')['task_roots'] == [str(REPO_ROOT/'tasks'), str(tmp_path/'relative tasks')]
    assert cfg.section('toolchain')['mvn'] == str(REPO_ROOT/'vendor maven/bin/mvn')
    assert cfg.section('toolchain')['java_home'] == str(isolated_roots/'selected jdk')
    assert cfg.section('toolchain')['m2_repo'] == str(isolated_roots/'cache directory/m2')
    assert cfg.section('toolchain')['container_runtime'] == 'podman'
    assert cfg.runtime['command'] == 'echo ${UNKNOWN_COMMAND_VARIABLE}'


def test_logical_roots_can_use_already_anchored_lower_config_layers(
    isolated_roots: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    lower = tmp_path/'lower/settings.toml'
    upper = tmp_path/'upper/settings.toml'
    lower.parent.mkdir()
    upper.parent.mkdir()
    lower.write_text('[paths]\ncache_root = "cache directory"\nruns_root = "runs"\n')
    upper.write_text('[paths]\ntmp_root = "${CACHE_ROOT}/tmp"\nworkspace_root = "${RUNS_ROOT}/ws"\n')
    monkeypatch.setattr(config, 'config_layers', lambda *args, **kwargs: [lower, upper])
    cfg = config.load_config(upper, isolated=True)
    assert cfg.section('paths')['tmp_root'] == str(lower.parent/'cache directory/tmp')
    assert cfg.section('paths')['workspace_root'] == str(lower.parent/'runs/ws')


def test_config_path_rejects_an_unbound_marker(isolated_roots: Path, tmp_path: Path) -> None:
    file = tmp_path/'settings.toml'
    file.write_text('[toolchain]\nm2_repo = "${HOST_PATH}/m2"\n')
    with pytest.raises(config.ConfigError, match='HOST_PATH.*explicit binding'):
        config.load_config(file, isolated=True)

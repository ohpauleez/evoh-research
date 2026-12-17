"""On-disk run locations (decision K, part 1): detached runs, executor workspaces, the writable Maven local
repository and temporary files never default to RAM-backed `/tmp`.

Each location resolves, highest precedence first: the environment variable (`EVOH_RUNS_ROOT`,
`EVOH_WORKSPACE_ROOT`, `EVOH_M2_LOCAL`, `EVOH_TMP_ROOT`), then `[paths]` in the resolved configuration, then the
XDG default:
    runs_root       $XDG_DATA_HOME/evoh/runs   (~/.local/share/evoh/runs)
    workspace_root  $XDG_DATA_HOME/evoh/ws     (~/.local/share/evoh/ws)
    m2_local        $XDG_CACHE_HOME/evoh/m2    (~/.cache/evoh/m2)
    tmp_root        $XDG_CACHE_HOME/evoh/tmp   (~/.cache/evoh/tmp)
A location under `/tmp` is used only when it is configured explicitly.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import re
from typing import Any, Mapping

ENV_VARS: dict[str, str] = {
    "runs_root": "EVOH_RUNS_ROOT",
    "workspace_root": "EVOH_WORKSPACE_ROOT",
    "m2_local": "EVOH_M2_LOCAL",
    "tmp_root": "EVOH_TMP_ROOT",
}


def data_home() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))


def cache_home() -> Path:
    return Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache"))


def xdg_defaults() -> dict[str, Path]:
    return {
        "runs_root": data_home() / "evoh" / "runs",
        "workspace_root": data_home() / "evoh" / "ws",
        "m2_local": cache_home() / "evoh" / "m2",
        "tmp_root": cache_home() / "evoh" / "tmp",
    }


def resolve_published_path(
    value: str | Path, *, base: Path | None = None, repo_root: Path | None = None,
    cfg: Any | None = None, bindings: Mapping[str, str | Path] | None = None,
) -> Path:
    """Resolve a published logical *path*, never a command or shell expression.

    Supports one leading `${NAME}` root, with an optional relative suffix. REPO_ROOT defaults
    to the checkout location used by registry.REPO_ROOT; `repo_root` permits relocation.
    HOME/XDG homes use the current environment. RUNS_ROOT, WORKSPACE_ROOT, M2_LOCAL and TMP_ROOT
    use the usual EVOH_* override, supplied `cfg`'s [paths], then XDG defaults. CACHE_ROOT is
    available only with an explicit [paths].cache_root. Toolchain roots JAVA_HOME, MVN (also
    MAVEN_BIN), MAVEN_HOME and M2_REPO come from supplied [toolchain]; JAVA_HOME may use its
    named environment variable, and M2_REPO defaults to ~/.m2/repository. No tool is executed.

    `cfg` is a resolved config or section mapping; this helper never loads config recursively.
    Explicit `bindings` override inferred roots and can supply otherwise unknown roots such as
    HOST_PATH. Unknown/cyclic/malformed markers raise ValueError. There is no expandvars, shell
    evaluation, or arbitrary environment lookup. Ordinary relative paths (and relative root
    bindings) are anchored at `base`, or the current directory; spaces are preserved.
    """
    def section(name: str) -> Mapping[str, Any]:
        return cfg.section(name) if hasattr(cfg, 'section') else (cfg or {}).get(name, {})

    configured, toolchain = section('paths'), section('toolchain')
    roots: dict[str, str | Path] = {
        'REPO_ROOT': repo_root if repo_root is not None else Path(__file__).resolve().parents[3],
        'HOME': Path.home(), 'XDG_CACHE_HOME': cache_home(), 'XDG_DATA_HOME': data_home(),
        'M2_REPO': toolchain.get('m2_repo') or Path.home()/'.m2/repository',
    }
    for key, default in xdg_defaults().items():
        roots[key.upper()] = os.environ.get(ENV_VARS[key]) or configured.get(key) or default
    for name, val in (
        ('CACHE_ROOT', configured.get('cache_root')),
        ('JAVA_HOME', toolchain.get('java_home') or os.environ.get('JAVA_HOME')),
        ('MVN', toolchain.get('mvn')), ('MAVEN_BIN', toolchain.get('mvn')),
    ):
        if val:
            roots[name] = val
    roots.update(bindings or {})
    if roots.get('MVN'):
        roots.setdefault('MAVEN_HOME', '${MVN}/../..')
    anchor = Path(base if base is not None else Path.cwd()).expanduser().resolve()

    def resolve(raw: str | Path, trail: tuple[str, ...] = ()) -> Path:
        text = str(raw)
        marker = re.match(r'^\$\{([A-Za-z_][A-Za-z0-9_]*)\}(?=/|$)', text)
        suffix = text[marker.end():] if marker else text
        if re.search(r'\$(?:\{|[A-Za-z_(])', suffix):
            raise ValueError('unsupported published path expression: use one leading ${NAME} root')
        if marker:
            name = marker.group(1)
            if name in trail:
                raise ValueError('cyclic published path roots: ' + ' -> '.join((*trail, name)))
            if name not in roots or not str(roots[name]):
                raise ValueError(f'unbound published path marker ${{{name}}}; supply an explicit binding')
            return (resolve(roots[name], (*trail, name))/suffix.lstrip('/')).resolve()
        path = Path(text).expanduser()
        return (path if path.is_absolute() else anchor/path).resolve()

    return resolve(value)


@dataclass(frozen=True)
class RunPaths:
    """Resolved on-disk locations and where each came from (`env:<VAR>`, `config` or `xdg-default`)."""

    runs_root: Path
    workspace_root: Path
    m2_local: Path
    tmp_root: Path
    origin: Mapping[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"runs_root": str(self.runs_root), "workspace_root": str(self.workspace_root), "m2_local": str(self.m2_local),
                "tmp_root": str(self.tmp_root), "origin": dict(self.origin)}


def resolve_run_paths(cfg: Any | None = None) -> RunPaths:
    """The run locations for `cfg` (a `ResolvedConfig`; default: `config.load_config()`)."""
    if cfg is None:
        from .config import load_config

        cfg = load_config()
    paths = cfg.section("paths") if hasattr(cfg, "section") else dict(cfg or {})
    defaults = xdg_defaults()
    out: dict[str, Path] = {}
    origin: dict[str, str] = {}
    for key, var in ENV_VARS.items():
        if os.environ.get(var):
            out[key], origin[key] = Path(os.environ[var]).expanduser(), f"env:{var}"
        elif str(paths.get(key) or ""):
            out[key], origin[key] = Path(str(paths[key])).expanduser(), "config"
        else:
            out[key], origin[key] = defaults[key], "xdg-default"
        out[key] = out[key].resolve()
    return RunPaths(origin=origin, **out)


def workspace_root(cfg: Any | None = None) -> Path:
    return resolve_run_paths(cfg).workspace_root


def m2_local(cfg: Any | None = None) -> Path:
    return resolve_run_paths(cfg).m2_local


def tmp_root(cfg: Any | None = None) -> Path:
    return resolve_run_paths(cfg).tmp_root


def runs_root(cfg: Any | None = None) -> Path:
    return resolve_run_paths(cfg).runs_root

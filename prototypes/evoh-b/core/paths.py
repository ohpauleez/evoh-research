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

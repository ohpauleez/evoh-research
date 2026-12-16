"""Study spec files: the study-specific content of a measurement harness, stored with the study.

A harness in `core/` (`evoh live-check b1-l3`, `opus-replay`, `c11`, ...) is generic. What it measures on
which recorded data (rubrics, stage lists, scenarios, task lists, study roots, gates) comes from a JSON spec
file passed with `--spec`, kept next to the study's results under `work/evoh-b/<study>/`.

- `schema` names the harness's spec kind (`evoh-b.<harness>_spec/v1`) and is checked on load.
- `extends` (optional) names another spec file whose keys this one inherits; its own keys win. A re-run
  that used the same inputs points at the first run's spec instead of copying it.
- Relative paths inside a spec are relative to the file that sets them (`resolve_path`).
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping


class SpecError(ValueError):
    """A spec file is missing, malformed, of the wrong kind, or lacks a required key."""


def load_spec(path: Path | str, schema: str, *, _seen: tuple[Path, ...] = ()) -> dict[str, Any]:
    """Load the spec at `path` (following `extends`) and check its schema.

    Returns the merged mapping with `_spec_path` (this file) and `_base_dirs` (key -> directory of the
    file that set it, for `resolve_path`)."""
    p = Path(path).expanduser()
    if not p.is_file():
        raise SpecError(f"spec file {p} does not exist")
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SpecError(f"{p}: not valid JSON ({exc})") from exc
    if not isinstance(raw, dict):
        raise SpecError(f"{p}: a spec is a JSON object")
    base: dict[str, Any] = {"_base_dirs": {}}
    if raw.get("extends"):
        parent_path = (p.resolve().parent / str(raw["extends"])).resolve()
        if parent_path in (*_seen, p.resolve()):
            raise SpecError(f"{p}: `extends` cycle")
        base = load_spec(parent_path, schema, _seen=(*_seen, p.resolve()))
    if raw.get("schema") != schema:
        raise SpecError(f"{p}: schema {raw.get('schema')!r}, expected {schema!r}")
    out = {k: v for k, v in base.items() if k not in ("_spec_path", "_base_dirs")}
    dirs = dict(base.get("_base_dirs") or {})
    for k, v in raw.items():
        if k == "extends":
            continue
        out[k] = v
        dirs[k] = str(p.resolve().parent)
    out["_spec_path"] = str(p.resolve())
    out["_base_dirs"] = dirs
    if base.get("_spec_path"):
        out["_extends"] = base["_spec_path"]
    return out


def require(spec: Mapping[str, Any], key: str) -> Any:
    if key not in spec or spec[key] in (None, "", [], {}):
        raise SpecError(f"{spec.get('_spec_path', 'spec')}: missing required key {key!r}")
    return spec[key]


def resolve_path(spec: Mapping[str, Any], key: str, value: str | None = None) -> Path:
    """`spec[key]` (or `value`, set under `key`) as a path, relative paths taken from the setting file's directory."""
    raw = value if value is not None else require(spec, key)
    q = Path(str(raw)).expanduser()
    if q.is_absolute():
        return q
    base = Path((spec.get("_base_dirs") or {}).get(key) or Path(str(spec.get("_spec_path", "."))).parent)
    return (base / q).resolve()


def public_view(spec: Mapping[str, Any]) -> dict[str, Any]:
    """The spec without loader bookkeeping, for reports."""
    return {k: v for k, v in spec.items() if not k.startswith("_")}


# ── CLI plumbing shared by the harness commands ─────────────────────────────────────────────────


def add_config_args(p: Any) -> None:
    """`--config FILE` and `--isolated-config` (the layered resolver of `core/config.py`)."""
    p.add_argument("--config", default=None, help="configuration file layered over the package, user and repository files "
                                                  "(default: $EVOH_CONFIG)")
    p.add_argument("--isolated-config", action="store_true", default=None,
                   help="use only the built-in defaults and --config (ignore user and repository files)")


def config_from_args(args: Any) -> Any:
    """`load_config(args.config, isolated=args.isolated_config)` for a command with `add_config_args`."""
    from .config import load_config

    cfg_path = getattr(args, "config", None)
    return load_config(Path(cfg_path) if cfg_path else None, isolated=getattr(args, "isolated_config", None))


def toolchain_from_config(cfg: Any, *, java_home: str | None = None, mvn: str | None = None, m2_repo: str | None = None) -> Any:
    """`tasks.discover_java_toolchain` with the explicit values first, then the configuration's `[toolchain]`;
    empty values are discovered from the environment."""
    from .tasks import discover_java_toolchain

    tc = cfg.section("toolchain") if cfg is not None else {}

    def pick(flag: str | None, key: str) -> Path | None:
        val = flag or str(tc.get(key) or "")
        return Path(val).expanduser() if val else None

    return discover_java_toolchain(java_home=pick(java_home, "java_home"), mvn_bin=pick(mvn, "mvn"), m2_repo=pick(m2_repo, "m2_repo"))


def add_spec_arg(p: Any, what: str) -> None:
    p.add_argument("--spec", required=True, metavar="FILE",
                   help=f"study spec file ({what}); kept with the study under work/<prototype>/<study>/")

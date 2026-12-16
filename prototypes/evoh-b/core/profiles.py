"""Named profiles, per-repository configuration, and the per-repository data location (full-p-plan §3.1, §7.1).

A profile decides what the executor sees in one session. Nothing evolves automatically, and
dropping the profile (or selecting `stock`) restores stock behaviour:

| Profile        | Executor sees                                         | Capture / reports |
|----------------|-------------------------------------------------------|-------------------|
| `stock`        | nothing added                                         | no                |
| `evoh-observe` | nothing added                                         | yes (if opted in) |
| `evoh-memory`  | prepared memory block (daily memory + exec experience) | yes               |
| `evoh-views`   | Belief/Progress/Experience views and the verbs        | yes               |
| `evoh-rlm`     | the `rlm_query` tool                                  | yes               |
| `evoh-full`    | all of the above                                      | yes               |

C11 programs are an orthogonal feature flag, not a profile: `programs` adds the `evoh_program` tool
to any profile (existing profiles' tool sets are unchanged without it). Controlled runs enable it with
the forced setting `"programs": true`, or with a profile spec suffix, `"profile": "evoh-views+programs"`
(the suffix form passes through plugin versions that forward only the `profile` key).

A repository holds only `.evoh/config.toml` (and the plugin entry in `.opencode/opencode.json`);
captures, stores, splits, ledgers and cards live under `~/.local/share/evoh/repos/<repo-key>/`.

Daily-lane models (`daily_model`): an optional `[models]` table in `.evoh/config.toml` names the model for
`distill` (daily distillation), `rlm_root`, `rlm_sub` (`rlm_query`) and `program_sub` (C11 sub-calls) as
`provider/model#variant`; anything not named there comes from the resolved role map (`config.load_config`, run
from the repository): `distill` from the `reflector` role, the others from the role of the same name.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import StrEnum
import hashlib
import json
import math
import os
from pathlib import Path
import tomllib
from typing import Any, Mapping

from .bpe_se import VisibilityArm
from .config import ConfigError, ModelRef


class Profile(StrEnum):
    STOCK = "stock"
    OBSERVE = "evoh-observe"
    MEMORY = "evoh-memory"
    VIEWS = "evoh-views"
    RLM = "evoh-rlm"
    FULL = "evoh-full"


@dataclass(frozen=True)
class Features:
    capture: bool = False  # capture completed sessions (daily) and keep T1 advisory reports
    memory: bool = False  # prepared memory block in the system instructions
    views: bool = False  # BPE-SE views/verbs (shape decided by the visibility arm)
    rlm: bool = False  # the rlm_query tool
    programs: bool = False  # the evoh_program tool (C11 programs) and their listing

    def any_model_visible(self) -> bool:
        return self.memory or self.views or self.rlm or self.programs

    def to_dict(self) -> dict[str, bool]:
        return {"capture": self.capture, "memory": self.memory, "views": self.views, "rlm": self.rlm,
                "programs": self.programs}


PROFILE_FEATURES: Mapping[Profile, Features] = {
    Profile.STOCK: Features(),
    Profile.OBSERVE: Features(capture=True),
    Profile.MEMORY: Features(capture=True, memory=True),
    Profile.VIEWS: Features(capture=True, views=True),
    Profile.RLM: Features(capture=True, rlm=True),
    Profile.FULL: Features(capture=True, memory=True, views=True, rlm=True),
}

VERB_TOOLS = ("evoh_track", "evoh_commit", "evoh_recall", "evoh_note")
# Memory profiles get the experience verbs without the state views (2026-12-06 decision).
MEMORY_TOOLS = ("evoh_recall", "evoh_note")
RLM_TOOL = "evoh_rlm_query"
PROGRAM_TOOL = "evoh_program"
ALL_EVOH_TOOLS = (*VERB_TOOLS, RLM_TOOL)  # every profile tool; `evoh_program` comes only with the programs flag
PROFILE_FLAGS = frozenset({"programs"})

# Which arms expose the verbs as tools and which render views (design §10.3). The two summary
# arms are views without verbs; the tool arms let the executor pull state on demand.
_ARM_HAS_VERBS: Mapping[VisibilityArm, bool] = {
    VisibilityArm.NO_VIEWS: False,
    VisibilityArm.PLAIN_SUMMARY: False,
    VisibilityArm.ALWAYS_ON: True,
    VisibilityArm.SELECTIVE_TOOLS: True,
    VisibilityArm.HYBRID: True,
}


def allowed_tools(features: Features, arm: VisibilityArm) -> tuple[str, ...]:
    """evoh tools visible to the model for this session; every other evoh tool is removed."""
    out: list[str] = []
    if features.views and _ARM_HAS_VERBS[arm]:
        out.extend(VERB_TOOLS)
    if features.memory:
        out.extend(t for t in MEMORY_TOOLS if t not in out)
    if features.rlm:
        out.append(RLM_TOOL)
    if features.programs:
        out.append(PROGRAM_TOOL)
    return tuple(out)


def parse_profile_spec(spec: str) -> tuple[Profile, frozenset[str]]:
    """`"evoh-views+programs"` -> (Profile.VIEWS, {"programs"}). Raises ValueError on unknown parts."""
    base, *flags = [p.strip() for p in str(spec).split("+")]
    unknown = [f for f in flags if f not in PROFILE_FLAGS]
    if unknown:
        raise ValueError(f"unknown profile flag(s) {unknown}; known: {sorted(PROFILE_FLAGS)}")
    if len(flags) != len(set(flags)):
        raise ValueError("profile flags must not be repeated")
    return Profile(base), frozenset(flags)


DEFAULT_DATA_ROOT = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share")) / "evoh"
CONFIG_REL = Path(".evoh") / "config.toml"

DEFAULT_CONFIG_TOML = """\
# EvoH daily configuration for this repository (full-p-plan §7.1).
# Removing the evoh plugin entry from .opencode/opencode.json restores stock OpenCode.

[daily]
# Default profile for new sessions: stock | evoh-observe | evoh-memory | evoh-views | evoh-rlm | evoh-full
# Append +programs to opt in to delivered C11 programs, e.g. evoh-views+programs.
profile = "evoh-observe"
# Standing opt-in: capture completed sessions of this repository (per-session opt-out: /evoh-capture off).
capture = true
# A session is captured when it ends, or after this many idle minutes.
idle_minutes = 30
# Spend caps (USD). These can only LOWER the user-level caps kept outside the repository
# ($XDG_CONFIG_HOME/evoh/daily-caps.toml, set with `evoh daily caps set`); the lower value applies.
# Daily background spend cap for distillation.
distill_cap_usd_per_day = 1.0
# Per-session cap for rlm_query sub-calls.
rlm_session_cap_usd = 0.5
# Daily cap for rlm_query sub-calls across sessions (a call of unknown cost is charged $0.25).
rlm_cap_usd_per_day = 2.0
# Lessons learned on another branch that shares history: caveat (default; shown with a note) or suppress.
other_branch = "caveat"

[views]
# RQ-A1 visibility arm used by evoh-views / evoh-full: no_views | plain_summary | always_on | selective_tools | hybrid
arm = "hybrid"

# Optional daily-lane models (provider/model#variant); unset keys use the configured role map
# (distill: the reflector role; rlm_root, rlm_sub, program_sub: the roles of the same name).
# [models]
# distill = "provider/model#variant"
"""

# Daily-lane model keys of `[models]` in `.evoh/config.toml` -> the role-map role they default to.
DAILY_MODEL_ROLES: Mapping[str, str] = {"distill": "reflector", "rlm_root": "rlm_root", "rlm_sub": "rlm_sub",
                                        "program_sub": "program_sub"}


@dataclass(frozen=True)
class RepoConfig:
    repo_root: Path
    profile: Profile = Profile.OBSERVE
    capture: bool = False
    idle_minutes: int = 30
    distill_cap_usd_per_day: float = 1.0
    rlm_session_cap_usd: float = 0.5
    arm: VisibilityArm = VisibilityArm.HYBRID
    installed: bool = False  # `.evoh/config.toml` exists
    warnings: tuple[str, ...] = field(default=())
    models: Mapping[str, str] = field(default_factory=dict)  # validated `[models]` overrides (DAILY_MODEL_ROLES keys)
    programs: bool = False
    rlm_cap_usd_per_day: float = 2.0
    other_branch: str = "caveat"
    # P6 reads this name; `other_branch` is the same value under its older field name.
    memory_other_branch: str = "caveat"
    # Repository values of the caps before the user-level rule (`effective_cap`) is applied.
    repo_caps: Mapping[str, float] = field(default_factory=dict)

    @property
    def profile_spec(self) -> str:
        return self.profile.value + ("+programs" if self.programs else "")

    def to_dict(self) -> dict[str, Any]:
        return {
            "repo_root": str(self.repo_root),
            "profile": self.profile.value,
            "profile_spec": self.profile_spec,
            "programs": self.programs,
            "capture": self.capture,
            "idle_minutes": self.idle_minutes,
            "distill_cap_usd_per_day": self.distill_cap_usd_per_day,
            "rlm_session_cap_usd": self.rlm_session_cap_usd,
            "rlm_cap_usd_per_day": self.rlm_cap_usd_per_day,
            "caps": {name: {"repository": self.repo_caps.get(name), "effective": getattr(self, name)} for name in CAP_NAMES},
            "other_branch": self.other_branch,
            "memory_other_branch": self.memory_other_branch,
            "arm": self.arm.value,
            "installed": self.installed,
            "warnings": list(self.warnings),
            "models": dict(self.models),
        }


def find_repo_root(directory: Path) -> Path:
    """The nearest ancestor holding `.evoh/config.toml`, else the nearest git root, else `directory`."""
    d = Path(directory).resolve()
    git_root: Path | None = None
    for p in (d, *d.parents):
        if (p / CONFIG_REL).is_file():
            return p
        if git_root is None and (p / ".git").exists():
            git_root = p
    return git_root or d


def repo_key(repo_root: Path, data_root: Path | None = None) -> str:
    """Read-only git identity/alias key; non-git workspaces retain their path key."""
    from .repo_memory import repository_data_layout

    return repository_data_layout(repo_root, Path(data_root or DEFAULT_DATA_ROOT)).key


def repo_data_dir(repo_root: Path, data_root: Path | None = None) -> Path:
    """Resolve daily routing without migrating or creating a data directory."""
    from .repo_memory import repository_data_layout

    return repository_data_layout(repo_root, Path(data_root or DEFAULT_DATA_ROOT)).root


def _coerce(raw: Mapping[str, Any], key: str, kind: type, default: Any, warnings: list[str]) -> Any:
    if key not in raw:
        return default
    value = raw[key]
    if kind is float and isinstance(value, int) and not isinstance(value, bool):
        try:
            value = float(value)
        except OverflowError:
            warnings.append(f"ignored {key}: number is too large")
            return default
    if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
        warnings.append(f"ignored {key}={value!r}: expected {kind.__name__}")
        return default
    return value


# --------------------------------------------------------------------------------------------------
# Spend caps: the repository can only lower the user-level value (operator decision 2026-12-16)
# --------------------------------------------------------------------------------------------------

CAP_NAMES = ("distill_cap_usd_per_day", "rlm_session_cap_usd", "rlm_cap_usd_per_day")
# Built-in user-level values: what applies when the user file names no value.
CAP_DEFAULTS: Mapping[str, float] = {"distill_cap_usd_per_day": 1.0, "rlm_session_cap_usd": 0.5, "rlm_cap_usd_per_day": 2.0}
USER_CAPS_HEADER = """\
# EvoH user-level spend caps (USD), outside every repository. Written by `evoh daily caps set`.
# The effective cap is the LOWER of this value and the repository's `.evoh/config.toml` value,
# so a repository (or an agent editing it) can only lower a cap. [defaults] applies to every
# repository; a [repos."<resolved checkout path>"] table overrides it for one checkout.
"""


def user_caps_path() -> Path:
    """`$XDG_CONFIG_HOME/evoh/daily-caps.toml` (default `~/.config/evoh/daily-caps.toml`)."""
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "evoh" / "daily-caps.toml"


def _cap_value(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        value = float(value)
    except OverflowError:
        return None
    return value if math.isfinite(value) and value >= 0 else None


def load_user_caps(path: Path | None = None) -> tuple[dict[str, Any], list[str]]:
    """`({"defaults": {name: usd}, "repos": {checkout path: {name: usd}}}, warnings)`. Invalid entries
    are ignored with a warning. Isolated configuration (`EVOH_ISOLATED_CONFIG`) ignores the file,
    which leaves the built-in values: never higher than the defaults."""
    out: dict[str, Any] = {"defaults": {}, "repos": {}}
    warnings: list[str] = []
    if path is None and os.environ.get("EVOH_ISOLATED_CONFIG", "") not in ("", "0", "false"):
        return out, warnings
    p = Path(path) if path is not None else user_caps_path()
    if not p.is_file():
        return out, warnings
    try:
        raw = tomllib.loads(p.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as exc:
        return out, [f"user caps file unreadable ({type(exc).__name__}); using built-in caps"]

    def table(rows: Any, where: str) -> dict[str, float]:
        good: dict[str, float] = {}
        for name, value in (rows.items() if isinstance(rows, dict) else ()):
            usd = _cap_value(value)
            if usd is None:
                warnings.append(f"ignored {where}.{name}: must be a finite nonnegative number")
            else:
                good[str(name)] = usd
        return good

    out["defaults"] = table(raw.get("defaults", {}), "defaults")
    for key, rows in (raw.get("repos", {}) if isinstance(raw.get("repos"), dict) else {}).items():
        out["repos"][str(key)] = table(rows, f"repos.{key}")
    return out, warnings


def user_cap(name: str, repo_root: Path | None = None, *, caps: Mapping[str, Any] | None = None) -> tuple[float | None, str]:
    """The user-level value of a cap and where it came from (`repository table`, `defaults table`,
    `built-in`), or `(None, "none")` for a name without a built-in value and no user entry."""
    if caps is None:
        caps, _ = load_user_caps()
    if repo_root is not None:
        try:
            root = Path(repo_root).resolve()
            if user_caps_path().resolve().is_relative_to(root):
                # A user file inside the repository would let the repository raise its own caps.
                caps = {"defaults": {}, "repos": {}}
        except OSError:
            caps = {"defaults": {}, "repos": {}}
        else:
            per_repo = caps["repos"].get(str(root)) or {}
            if name in per_repo:
                return per_repo[name], "repository table"
    if name in caps["defaults"]:
        return caps["defaults"][name], "defaults table"
    if name in CAP_DEFAULTS:
        return CAP_DEFAULTS[name], "built-in"
    return None, "none"


def effective_cap(name: str, repo_value: float | None, repo_root: Path | None = None, *,
                  default: float | None = None, caps: Mapping[str, Any] | None = None) -> float:
    """min(repository value, user-level value). The user-level value comes from `user_caps_path()`
    (per-checkout table, then `[defaults]`), else `default`, else the built-in `CAP_DEFAULTS`."""
    user, source = user_cap(name, repo_root, caps=caps)
    if source in ("built-in", "none") and default is not None:
        user = _cap_value(default)
    repo = _cap_value(repo_value) if repo_value is not None else None
    if user is None:
        if repo is None:
            raise ValueError(f"no repository or user-level value for cap {name!r}")
        return repo
    return user if repo is None else min(repo, user)


def set_user_cap(name: str, value: float, *, repo_root: Path | None = None, path: Path | None = None) -> Path:
    """Write one user-level cap (per checkout when `repo_root` is given, else `[defaults]`), atomically,
    owner-only. CLI use only: `evoh daily caps set` requires an interactive terminal."""
    import tempfile

    if name not in CAP_NAMES:
        raise ValueError(f"unknown cap {name!r}; known: {', '.join(CAP_NAMES)}")
    usd = _cap_value(value)
    if usd is None:
        raise ValueError("a cap must be a finite nonnegative number")
    p = Path(path) if path is not None else user_caps_path()
    caps, _ = load_user_caps(p)
    if repo_root is not None:
        caps["repos"].setdefault(str(Path(repo_root).resolve()), {})[name] = usd
    else:
        caps["defaults"][name] = usd
    lines = [USER_CAPS_HEADER.rstrip("\n"), "", "[defaults]"]
    lines += [f"{k} = {v!r}" for k, v in sorted(caps["defaults"].items())]
    for key, rows in sorted(caps["repos"].items()):
        if rows:
            lines += ["", f"[repos.{json.dumps(key)}]"] + [f"{k} = {v!r}" for k, v in sorted(rows.items())]
    body = "\n".join(lines) + "\n"
    tomllib.loads(body)
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(prefix=".daily-caps-", dir=p.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(body)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, p)
    finally:
        Path(tmp).unlink(missing_ok=True)
    return p


def caps_report(cfg: RepoConfig) -> dict[str, Any]:
    """`evoh daily caps show`: each cap's repository, user-level and effective value."""
    caps, warnings = load_user_caps()
    rows = {}
    for name in CAP_NAMES:
        user, source = user_cap(name, cfg.repo_root, caps=caps)
        rows[name] = {"repository": cfg.repo_caps.get(name), "user": user, "user_source": source,
                      "effective": getattr(cfg, name)}
    return {"user_caps_path": str(user_caps_path()), "user_caps_exists": user_caps_path().is_file(),
            "repo_root": str(cfg.repo_root), "caps": rows, "warnings": warnings,
            "rule": "effective = min(repository, user-level); .evoh/config.toml can only lower a cap"}


def _apply_caps(cfg: RepoConfig) -> RepoConfig:
    caps, warnings = load_user_caps()
    repo_caps = {name: getattr(cfg, name) for name in CAP_NAMES}
    return replace(cfg, repo_caps=repo_caps, warnings=(*cfg.warnings, *warnings),
                   **{name: effective_cap(name, value, cfg.repo_root, caps=caps) for name, value in repo_caps.items()})


def load_repo_config(directory: Path) -> RepoConfig:
    """Resolve the repository configuration. Invalid entries fall back to defaults with a warning.

    A repository without `.evoh/config.toml` is not opted in: profile `stock`, capture off. Caps are
    effective values: the lower of the repository value and the user-level value (`effective_cap`).
    """
    root = find_repo_root(directory)
    path = root / CONFIG_REL
    if not path.is_file():
        return _apply_caps(RepoConfig(repo_root=root, profile=Profile.STOCK, capture=False, installed=False))
    warnings: list[str] = []
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, OSError) as exc:
        # A broken config must not silently enable anything.
        return _apply_caps(RepoConfig(repo_root=root, profile=Profile.STOCK, capture=False, installed=True,
                                      warnings=(f"config unreadable, using stock: {exc}",)))
    daily = raw.get("daily", {}) if isinstance(raw.get("daily"), dict) else {}
    views = raw.get("views", {}) if isinstance(raw.get("views"), dict) else {}
    models: dict[str, str] = {}
    for key, value in (raw.get("models", {}) if isinstance(raw.get("models"), dict) else {}).items():
        if key not in DAILY_MODEL_ROLES:
            warnings.append(f"ignored models.{key}: known keys are {', '.join(DAILY_MODEL_ROLES)}")
            continue
        try:
            models[key] = ModelRef.parse(str(value)).canonical
        except ConfigError as exc:
            warnings.append(f"ignored models.{key}: {exc}")
    profile_raw = _coerce(daily, "profile", str, Profile.OBSERVE.value, warnings)
    try:
        profile, flags = parse_profile_spec(profile_raw)
    except ValueError:
        warnings.append(f"unknown profile {profile_raw!r}; using evoh-observe")
        profile = Profile.OBSERVE
        flags = frozenset()
    arm_raw = _coerce(views, "arm", str, VisibilityArm.HYBRID.value, warnings)
    try:
        arm = VisibilityArm(arm_raw)
    except ValueError:
        warnings.append(f"unknown views.arm {arm_raw!r}; using hybrid")
        arm = VisibilityArm.HYBRID
    idle = _coerce(daily, "idle_minutes", int, 30, warnings)
    if idle < 1 or idle > 24 * 60:
        warnings.append(f"idle_minutes={idle} out of range [1, 1440]; using 30")
        idle = 30
    rlm_daily_cap = _coerce(daily, "rlm_cap_usd_per_day", float, 2.0, warnings)
    if not math.isfinite(rlm_daily_cap) or rlm_daily_cap < 0:
        warnings.append("rlm_cap_usd_per_day must be finite and nonnegative; using 2.0")
        rlm_daily_cap = 2.0
    other_branch = _coerce(daily, "other_branch", str, "caveat", warnings)
    if other_branch not in ("suppress", "caveat"):
        # An explicit but unknown policy fails closed: other-branch lessons are hidden.
        warnings.append("other_branch must be caveat or suppress; using suppress")
        other_branch = "suppress"
    return _apply_caps(RepoConfig(
        repo_root=root,
        profile=profile,
        capture=_coerce(daily, "capture", bool, True, warnings),
        idle_minutes=idle,
        distill_cap_usd_per_day=max(0.0, _coerce(daily, "distill_cap_usd_per_day", float, 1.0, warnings)),
        rlm_session_cap_usd=max(0.0, _coerce(daily, "rlm_session_cap_usd", float, 0.5, warnings)),
        arm=arm,
        installed=True,
        warnings=tuple(warnings),
        models=models,
        programs="programs" in flags,
        rlm_cap_usd_per_day=rlm_daily_cap,
        other_branch=other_branch,
        memory_other_branch=other_branch,
    ))


def daily_model(key: str, *, repo_config: RepoConfig | None = None, directory: Path | None = None, cfg: Any = None) -> ModelRef:
    """The model of a daily-lane call (`distill`, `rlm_root`, `rlm_sub`, `program_sub`): the repository's
    `.evoh/config.toml` `[models]` entry, else its role in `cfg` (default: `load_config` run from the repository)."""
    if key not in DAILY_MODEL_ROLES:
        raise ValueError(f"unknown daily model {key!r}; known: {', '.join(DAILY_MODEL_ROLES)}")
    rc = repo_config if repo_config is not None else (load_repo_config(Path(directory)) if directory is not None else None)
    if rc is not None and rc.models.get(key):
        return ModelRef.parse(rc.models[key])
    if cfg is None:
        from .config import load_config

        cfg = load_config(cwd=rc.repo_root if rc is not None else (Path(directory) if directory is not None else None))
    return cfg.role(DAILY_MODEL_ROLES[key])


def set_config_value(repo_root: Path, section: str, key: str, value: str | bool | int | float) -> Path:
    """Set one `[section] key = value` in `.evoh/config.toml`, preserving other lines and comments."""
    path = Path(repo_root) / CONFIG_REL
    if not path.is_file():
        raise FileNotFoundError(f"{path} not found; run `evoh daily install` first")
    rendered = (
        ("true" if value else "false") if isinstance(value, bool)
        else f'"{value}"' if isinstance(value, str) else repr(value)
    )
    lines = path.read_text(encoding="utf-8").splitlines()
    out: list[str] = []
    current = ""
    done = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if current == section and not done:
                out.append(f"{key} = {rendered}")
                done = True
            current = stripped[1:-1].strip()
        elif current == section and not done and stripped.split("=", 1)[0].strip() == key and "=" in stripped:
            out.append(f"{key} = {rendered}")
            done = True
            continue
        out.append(line)
    if not done:
        if current != section:
            out.extend(["", f"[{section}]"])
        out.append(f"{key} = {rendered}")
    path.write_text("\n".join(out) + "\n", encoding="utf-8")
    tomllib.loads(path.read_text(encoding="utf-8"))  # never leave an unparseable file behind
    return path


@dataclass(frozen=True)
class SessionSettings:
    """Effective per-session settings: repository defaults plus operator overrides for this session."""

    profile: Profile
    capture: bool
    arm: VisibilityArm
    forced: bool = False  # set by a controlled run; operator overrides are rejected
    programs: bool = False  # the C11 `evoh_program` tool, on top of any profile

    @property
    def features(self) -> Features:
        f = PROFILE_FEATURES[Profile(self.profile)]
        return replace(f, capture=f.capture and self.capture, programs=f.programs or self.programs)

    @property
    def profile_spec(self) -> str:
        return Profile(self.profile).value + ("+programs" if self.programs else "")

    def tools(self) -> tuple[str, ...]:
        return allowed_tools(self.features, VisibilityArm(self.arm))

    def to_dict(self) -> dict[str, Any]:
        return {
            "profile": Profile(self.profile).value,
            "profile_spec": self.profile_spec,
            "capture": self.features.capture,
            "arm": VisibilityArm(self.arm).value,
            "forced": self.forced,
            "programs": self.features.programs,
            "features": self.features.to_dict(),
            "tools": list(self.tools()),
        }

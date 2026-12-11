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
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import StrEnum
import hashlib
import os
from pathlib import Path
import tomllib
from typing import Any, Mapping

from .bpe_se import VisibilityArm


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
    return Profile(base), frozenset(flags)


DEFAULT_DATA_ROOT = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share")) / "evoh"
CONFIG_REL = Path(".evoh") / "config.toml"

DEFAULT_CONFIG_TOML = """\
# EvoH daily configuration for this repository (full-p-plan §7.1).
# Removing the evoh plugin entry from .opencode/opencode.json restores stock OpenCode.

[daily]
# Default profile for new sessions: stock | evoh-observe | evoh-memory | evoh-views | evoh-rlm | evoh-full
profile = "evoh-observe"
# Standing opt-in: capture completed sessions of this repository (per-session opt-out: /evoh-capture off).
capture = true
# A session is captured when it ends, or after this many idle minutes.
idle_minutes = 30
# Daily background spend cap for distillation (USD).
distill_cap_usd_per_day = 1.0
# Per-session cap for rlm_query sub-calls (USD).
rlm_session_cap_usd = 0.5

[views]
# RQ-A1 visibility arm used by evoh-views / evoh-full: no_views | plain_summary | always_on | selective_tools | hybrid
arm = "hybrid"
"""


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

    def to_dict(self) -> dict[str, Any]:
        return {
            "repo_root": str(self.repo_root),
            "profile": self.profile.value,
            "capture": self.capture,
            "idle_minutes": self.idle_minutes,
            "distill_cap_usd_per_day": self.distill_cap_usd_per_day,
            "rlm_session_cap_usd": self.rlm_session_cap_usd,
            "arm": self.arm.value,
            "installed": self.installed,
            "warnings": list(self.warnings),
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


def repo_key(repo_root: Path) -> str:
    """Stable, filesystem-safe key for a repository: `<name>-<12 hex of sha256(realpath)>`."""
    real = str(Path(repo_root).resolve())
    name = "".join(c if c.isalnum() or c in "-_." else "_" for c in Path(real).name)[:40] or "repo"
    return f"{name}-{hashlib.sha256(real.encode('utf-8')).hexdigest()[:12]}"


def repo_data_dir(repo_root: Path, data_root: Path | None = None) -> Path:
    return Path(data_root or DEFAULT_DATA_ROOT) / "repos" / repo_key(repo_root)


def _coerce(raw: Mapping[str, Any], key: str, kind: type, default: Any, warnings: list[str]) -> Any:
    if key not in raw:
        return default
    value = raw[key]
    if kind is float and isinstance(value, int) and not isinstance(value, bool):
        value = float(value)
    if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
        warnings.append(f"ignored {key}={value!r}: expected {kind.__name__}")
        return default
    return value


def load_repo_config(directory: Path) -> RepoConfig:
    """Resolve the repository configuration. Invalid entries fall back to defaults with a warning.

    A repository without `.evoh/config.toml` is not opted in: profile `stock`, capture off.
    """
    root = find_repo_root(directory)
    path = root / CONFIG_REL
    if not path.is_file():
        return RepoConfig(repo_root=root, profile=Profile.STOCK, capture=False, installed=False)
    warnings: list[str] = []
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, OSError) as exc:
        # A broken config must not silently enable anything.
        return RepoConfig(repo_root=root, profile=Profile.STOCK, capture=False, installed=True,
                          warnings=(f"config unreadable, using stock: {exc}",))
    daily = raw.get("daily", {}) if isinstance(raw.get("daily"), dict) else {}
    views = raw.get("views", {}) if isinstance(raw.get("views"), dict) else {}
    profile_raw = _coerce(daily, "profile", str, Profile.OBSERVE.value, warnings)
    try:
        profile = Profile(profile_raw)
    except ValueError:
        warnings.append(f"unknown profile {profile_raw!r}; using evoh-observe")
        profile = Profile.OBSERVE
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
    return RepoConfig(
        repo_root=root,
        profile=profile,
        capture=_coerce(daily, "capture", bool, True, warnings),
        idle_minutes=idle,
        distill_cap_usd_per_day=max(0.0, _coerce(daily, "distill_cap_usd_per_day", float, 1.0, warnings)),
        rlm_session_cap_usd=max(0.0, _coerce(daily, "rlm_session_cap_usd", float, 0.5, warnings)),
        arm=arm,
        installed=True,
        warnings=tuple(warnings),
    )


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

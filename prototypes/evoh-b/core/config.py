"""Layered configuration, freezing, and cross-family independence (§12.4).

Resolution precedence (`load_config`, used by every command):
  built-in defaults < package `evoh.toml` < user (`$XDG_CONFIG_HOME/evoh/evoh.toml`)
  < repository (nearest `.evoh/evoh.toml` above the working directory) < `--config FILE`
  < experiment protocol < daily session override
`--isolated-config` (or `EVOH_ISOLATED_CONFIG=1`) keeps only the built-in defaults and `--config FILE`, so a run does
not depend on the machine's user or repository files (tests, and resuming a stream pinned to an exact identity).
`EVOH_CONFIG=FILE` supplies the `--config` layer when no flag is given. Relative paths in a file's `[paths]` and
`[toolchain]` sections are relative to that file.

Invariants:
- Controlled experiments freeze the resolved role map; session overrides are rejected.
- No silent substitution: missing or malformed model references fail with diagnostics.
- Cross-family independence: reviewers and judges must not share a model family with
  the author or selector of the same decision (error in experiments, warning in daily mode).
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
import tomllib
from typing import Any, Iterator, Mapping, Sequence


DEFAULT_ROLES: dict[str, str] = {
    "executor": "github-copilot/gpt-6-luna#xhigh",
    "executor_subagent": "github-copilot/gpt-6-luna#xhigh",
    "signal_worker": "github-copilot/gpt-6-luna#xhigh",
    # `#high` since 2026-12-11 (operator decision after Step 8's paired replay: 0.45x the session cost of `#xhigh`,
    # all trees valid, outcomes tied on 6 stages). The role map is part of the infrastructure epoch.
    "improver_author": "github-copilot/claude-opus-5.5#high",
    "rlm_root": "github-copilot/gpt-6.1-sol#high",
    "rlm_sub": "github-copilot/gpt-6-luna#medium",
    "selector": "github-copilot/gpt-6.1-sol#high",
    "reflector": "github-copilot/gpt-6.1-sol#high",
    "consolidator": "github-copilot/gpt-6.1-sol#high",
    "probe_writer": "github-copilot/gpt-6.1-sol#high",
    "reviewer": "github-copilot/gemini-4-neon",  # Kimi K3 retired on Copilot (2026-12-18)
    "fact_splitter": "github-copilot/gpt-6-luna#medium",
    "lesson_deduplicator": "github-copilot/gpt-6-luna#medium",
    "subcall_crosschecker": "github-copilot/gpt-6-luna#medium",
    "preservation_test_writer": "github-copilot/gpt-6-luna#medium",
    "program_sub": "github-copilot/gpt-6-luna#medium",
}

DEFAULT_MECHANISMS: dict[str, bool] = {
    "fitness_v2": True,
    "b1_analyzer": True,
    "b2_library": True,
    "ablations": True,
    "experience_bank": True,
    "visibility_control": True,
    "c10_required_checks": True,
    "c11_programs": True,
    "c12_call_budget": True,
    "parent_inheritance": True,
    "b3_allocator": True,
    "transfer_panel": False,
    # P5: randomized per-lesson inclusion in the main arm (`core/lesson_randomization.py`; B-4's causal arm).
    "lesson_randomization": False,
    # Q2a: harness-driven C11 program hooks (`core/c11_hooks.py`); off: programs are listed, no hook runs.
    "c11_hooks": True,
}

# Switches added after streams were recorded, with their defaults. At its default a late switch stays out of a
# stream's identity mechanism map (`identity_mechanisms`), so the legacy (v3) identities recorded before it are
# reproduced unchanged; at the other value it enters the map like any other switch. The v4 `settings` block records
# the full resolved configuration (every mechanism and `[allocation]` key), so its digest does change; any code
# change also changes the infrastructure epoch.
LATE_MECHANISM_DEFAULTS: Mapping[str, bool] = {"lesson_randomization": False, "c11_hooks": True}
OPT_IN_MECHANISMS: frozenset[str] = frozenset(k for k, v in LATE_MECHANISM_DEFAULTS.items() if not v)


def identity_mechanisms(mechanisms: Mapping[str, bool]) -> dict[str, bool]:
    """The mechanism switches a stream identity records (sorted): every one except late switches at their default."""
    return {k: v for k, v in sorted(dict(mechanisms).items())
            if k not in LATE_MECHANISM_DEFAULTS or bool(v) != LATE_MECHANISM_DEFAULTS[k]}

DEFAULT_JUDGE_PANEL: tuple[str, ...] = (
    "github-copilot/gemini-4-neon",
    "github-copilot/claude-opus-5.5#xhigh",
    "github-copilot/gpt-6.1-sol#high",
)

# Settings sections beyond models, budgets and mechanisms. Built-in values are generic: nothing here names a task,
# repository, study or recorded data set (those belong in a config file passed with `--config`).
DEFAULT_SECTIONS: dict[str, dict[str, Any]] = {
    # `evoh stream` defaults (CLI flags override them; the resolved values are stamped into the stream identity).
    "stream": {
        "k": 1,
        "base_runs": 2,
        "refine_rounds": 0,
        "parallel": 2,
        "block_size": 0,  # 0: two waves of `parallel` tasks (2 x parallel), the block-size decision of 2026-12-14
        # The first blocks of a stream definition hold `warmup_block_size` tasks each (denser early updates; commits cost
        # cents and seconds against about an hour per task); `--append` adds regular blocks. 0 disables.
        "warmup_blocks": 3,
        "warmup_block_size": 0,  # 0: one wave (`parallel`)
        "cap_usd": 25.0,
        "margin_usd": 1.0,
        "executor_variant": "medium",  # the executor role's variant in streams; "" keeps the role's own variant
        "step_cap": 128,
        "rollout_timeout_s": 1500,
        "b3_mode": "logged",
        "seed": 0,
        "improver_cap": 24,
        "max_ablation_components": 4,
        "faithful_k": 1,
        "faithful_schedule": "agg",
        "outcome_delta": 0.10,
        "reexec_replicates": 2,
        # The main arm's start tree wherever it would start from H0 (cold start, `--start h0`, parent inheritance off):
        # "h0" (the empty tree) or "h0p" (H0 plus the seed C11 programs as tree components, `seed_program_tree`).
        "start_tree": "h0",
    },
    # Where tasks, manifests and run data live. Empty values mean "none" or an XDG default (see `core/paths.py`).
    "paths": {
        "task_roots": [],
        "manifests": [],
        "runs_root": "",
        "workspace_root": "",
        "m2_local": "",
        "tmp_root": "",
        "initial_fitness_version": "",
        "registry_roots": [],
        "probe_evals": [],  # recorded probe evaluations (`probe_eval.json`) for fitness reports; later files win per task
        "heldout_exposure": "",  # an `evoh.heldout_exposure/v1` record: flagged groups never serve as VAULT
    },
    # Build toolchain. Empty values are discovered from the environment (JAVA_HOME, PATH, ~/.m2/repository).
    "toolchain": {
        "java_home": "",
        "mvn": "",
        "m2_repo": "",
        "container_runtime": "",  # auto | podman | docker; an executable name, not a path
    },
    # Run-start visibility control (B-5; decision I of 2026-12-14).
    "visibility": {
        "mode": "default-arm",  # "default-arm" | "softmax"
        "default_arm": "none",
        "epsilon_start": 0.20,
        "epsilon_end": 0.10,
        "epsilon_hold_blocks": 3,
        "epsilon_anneal_blocks": 3,
        "epsilon_min": 0.05,
        "exploration_weights": {"view": 2.0, "lessons": 2.0, "view+lessons": 1.0},
        "switch_min_rows": 6,
        "switch_confidence": 0.95,
        "temperature": 0.35,
    },
    # Language/repository profile selection (`core/lang_profiles.py`): `name` forces a profile, `default` is the
    # fallback, and `[profile.<name>.<section>]` tables override a profile's fields.
    "profile": {},
    # Archive maintenance (decision L of 2026-12-14).
    "archive": {
        "rescreen_research": True,
        "rescreen_max_per_commit": 3,
        "rescreen_classes": ["defect", "screen_unverified"],
    },
    # Background work is opt-in. A zero budget forbids provider work of that kind. These values come from
    # user-level config (`scheduler_settings`); a repository's `[scheduler]` can only lower budgets.
    "scheduler": {
        "enabled": False,
        "daily_budgets": {"distill": 0.0, "dispatch": 0.0, "recommend": 0.0, "stream": 0.0},
        "foreground_stale_s": 120.0,
        "foreground_idle_s": 600.0,
        "poll_interval_s": 5.0,
        "max_jobs": 1000,
        "retention_s": 604800.0,
        "background_streams": [],
    },
    "recommendations": {
        "max_per_kind": 5,
        "harness_interval_s": 86400.0,
        "stream_roots": [],
        "replay_enabled": False,
        "manifests": [],
        "task_roots": [],
        "max_new_harness": 1,
        "max_session_validations": 10,
        # The gate model decides (operator decision 2026-12-16); replays still need replay_enabled = true.
        "executor_model": "github-copilot/gpt-6-luna#medium",
        "profile": "evoh-observe",
        # Daily-model insight: no default model (recommended: github-copilot/gpt-6.1-sol#high); its profile
        # defaults to the repository's [daily] profile. Shown as data, never a gate.
        "insight_tasks": 20,
        "insight_trials": 1,
        "calibration_fraction": 0.2,
        "insight_enabled": True,
        # Accumulated sequential gate: exact sign-flip permutation test on per-task mean deltas against the
        # margin, alpha spending over fixed looks (task counts), >= min_informative informative tasks for
        # non_inferior. A gate costs at most looks[-1] x trials x 2 replays (fewer with cached baselines).
        "gate": {"margin": 0.05, "alpha": 0.05, "trials": 3, "looks": [12, 20, 30], "spending": "obf",
                 "min_informative": 6, "timeout_s": 900, "step_cap": 64, "pool_qualification": True},
    },
}

# `[runtime] min_free_disk_gb`: the free-disk floor (GiB) checked before a stream dispatches a task (and before a frozen
# evaluation dispatches a unit); 0 turns the preflight off. The Stage A runs filled the host's 16 GB tmpfs (2026-12-18).
DEFAULT_MIN_FREE_DISK_GB = 4.0
# `[runtime]` keys that protect the host, never change what a run does or learns: outside every identity and config
# digest, so an operator may change them on a resume.
OPERATIONAL_RUNTIME_KEYS: frozenset[str] = frozenset({"min_free_disk_gb"})

# `[stream] start_tree` values. A `[stream]` key added after stream identities were recorded stays out of a stream's
# identity at its default (`STREAM_IDENTITY_DEFAULTS`), so the identities recorded before it are reproduced unchanged
# in that respect; any other value enters it like any other setting.
STREAM_START_TREES: tuple[str, ...] = ("h0", "h0p")
STREAM_IDENTITY_DEFAULTS: Mapping[str, Any] = {"start_tree": "h0"}

_MODEL_REF_RE = re.compile(r"^[a-z0-9_-]+/[A-Za-z0-9._-]+(?:#[A-Za-z0-9._-]+)?$")


class ConfigError(ValueError):
    """Raised when configuration violates freezing, syntax, availability, or independence rules."""


@dataclass(frozen=True)
class ModelRef:
    """Parsed `provider/model#variant` reference."""

    provider_id: str
    model_id: str
    variant: str | None = None

    @classmethod
    def parse(cls, raw: str) -> "ModelRef":
        if not isinstance(raw, str) or not _MODEL_REF_RE.fullmatch(raw.strip()):
            raise ConfigError(
                f"invalid model reference {raw!r}; expected 'provider/model' or 'provider/model#variant'"
            )
        text = raw.strip()
        provider_id, rest = text.split("/", 1)
        if "#" in rest:
            model_id, variant = rest.split("#", 1)
            return cls(provider_id=provider_id, model_id=model_id, variant=variant)
        return cls(provider_id=provider_id, model_id=rest, variant=None)

    @property
    def canonical(self) -> str:
        if self.variant:
            return f"{self.provider_id}/{self.model_id}#{self.variant}"
        return f"{self.provider_id}/{self.model_id}"

    @property
    def family(self) -> str:
        low = self.model_id.lower()
        if low.startswith(("gpt-", "o1", "o3", "o4", "codex")):
            return "openai"
        if low.startswith("claude"):
            return "anthropic"
        if low.startswith("kimi"):
            return "moonshot"
        if low.startswith("gemini"):
            return "google"
        if low.startswith("qwen"):
            return "qwen"
        if low.startswith("glm"):
            return "zhipu"
        return low.split("-", 1)[0]

    def to_opencode_ref(self) -> dict[str, str]:
        out = {"providerID": self.provider_id, "id": self.model_id}
        if self.variant:
            out["variant"] = self.variant
        return out


@dataclass(frozen=True)
class ResolvedConfig:
    """Resolved and validated model role map and runtime limits."""

    roles: Mapping[str, ModelRef]
    judge_panel: tuple[ModelRef, ...]
    controlled_executor: str
    runtime: Mapping[str, Any]
    budget_defaults: Mapping[str, Any]
    frozen: bool = False
    budget_stream: Mapping[str, Any] = field(default_factory=dict)
    warnings: tuple[str, ...] = field(default_factory=tuple)
    mechanisms: Mapping[str, bool] = field(default_factory=lambda: dict(DEFAULT_MECHANISMS))
    allocation: Mapping[str, Any] = field(default_factory=dict)
    sections: Mapping[str, Mapping[str, Any]] = field(default_factory=lambda: {k: dict(v) for k, v in DEFAULT_SECTIONS.items()})
    sources: tuple[str, ...] = ()  # the configuration files applied, in order

    def section(self, name: str) -> dict[str, Any]:
        """A settings section (`stream`, `paths`, `toolchain`, `visibility`, `archive`, ...) with built-in defaults."""
        return dict(self.sections.get(name) or DEFAULT_SECTIONS.get(name) or {})

    def role(self, name: str) -> ModelRef:
        if name not in self.roles:
            raise ConfigError(f"unknown model role {name!r}; no silent substitution allowed")
        return self.roles[name]

    def mechanism_enabled(self, name: str) -> bool:
        return bool(self.mechanisms.get(name, DEFAULT_MECHANISMS.get(name, False)))

    def to_canonical_dict(self) -> dict[str, Any]:
        return {
            "roles": {k: v.canonical for k, v in sorted(self.roles.items())},
            "judge_panel": [m.canonical for m in self.judge_panel],
            "controlled_executor": self.controlled_executor,
            "runtime": identity_runtime(self),
            "budget_defaults": dict(sorted(self.budget_defaults.items())),
            "mechanisms": {k: bool(v) for k, v in sorted(self.mechanisms.items())},
            "allocation": dict(sorted(self.allocation.items())),
            "sections": {k: dict(sorted(dict(v).items())) for k, v in sorted(self.sections.items())},
            "frozen": self.frozen,
        }

    def digest(self) -> str:
        raw = json.dumps(self.to_canonical_dict(), sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()


def identity_runtime(cfg: ResolvedConfig) -> dict[str, Any]:
    """`[runtime]` without its operational keys (`OPERATIONAL_RUNTIME_KEYS`): what identities and digests cover."""
    return {k: v for k, v in sorted(cfg.runtime.items()) if k not in OPERATIONAL_RUNTIME_KEYS}


def min_free_disk_gb(cfg: ResolvedConfig) -> float:
    """The validated `[runtime] min_free_disk_gb` (GiB; 0 turns the free-disk preflight off)."""
    raw = dict(cfg.runtime).get("min_free_disk_gb", DEFAULT_MIN_FREE_DISK_GB)
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not raw >= 0 or raw == float("inf"):
        raise ConfigError(f"[runtime] min_free_disk_gb must be a finite number >= 0, got {raw!r}")
    return float(raw)


def check_family_independence(
    *,
    author: ModelRef,
    selector: ModelRef,
    reviewer: ModelRef,
    judge_panel: Sequence[ModelRef],
    strict: bool,
) -> list[str]:
    """Enforce §12.4 family independence between decision makers and reviewers/judges.

    In controlled experiments (`strict=True`), sharing a family between reviewer and
    author/selector raises ConfigError, and a judge panel must contain at least one
    family distinct from both author and selector. In daily mode (`strict=False`),
    violations are returned as recorded warnings.
    """
    issues: list[str] = []
    if reviewer.family in {author.family, selector.family}:
        issues.append(
            f"reviewer family {reviewer.family!r} ({reviewer.canonical}) overlaps "
            f"author ({author.family!r}) or selector ({selector.family!r})"
        )
    if judge_panel and all(j.family in {author.family, selector.family} for j in judge_panel):
        issues.append("judge_panel has no model family independent of author and selector")
    if strict and issues:
        raise ConfigError("family independence violation: " + "; ".join(issues))
    return issues


def load_toml_layer(path: Path | None) -> dict[str, Any]:
    if path is None or not path.is_file():
        return {}
    return tomllib.loads(path.read_text(encoding="utf-8"))


def _merge_dict(base: dict[str, Any], overlay: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in overlay.items():
        if isinstance(v, Mapping) and isinstance(out.get(k), dict):
            out[k] = _merge_dict(out[k], v)
        else:
            out[k] = v
    return out


PACKAGE_CONFIG_PATH = Path(__file__).resolve().parents[1] / "evoh.toml"
ISOLATED_ENV = "EVOH_ISOLATED_CONFIG"
CONFIG_ENV = "EVOH_CONFIG"  # the `--config` layer when no flag is given


def user_config_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "evoh" / "evoh.toml"


def repo_config_path(cwd: Path | None = None) -> Path | None:
    """The nearest `.evoh/evoh.toml` at or above `cwd` (the working directory by default), if any."""
    here = Path(cwd or Path.cwd()).resolve()
    for d in (here, *here.parents):
        cand = d / ".evoh" / "evoh.toml"
        if cand.is_file():
            return cand
    return None


def config_layers(config_path: Path | None = None, *, isolated: bool | None = None, cwd: Path | None = None) -> list[Path]:
    """The configuration files `load_config` applies, lowest precedence first."""
    if isolated is None:
        isolated = os.environ.get(ISOLATED_ENV, "") not in ("", "0", "false")
    if config_path is None and os.environ.get(CONFIG_ENV):
        config_path = Path(os.environ[CONFIG_ENV])
    layers: list[Path] = []
    if not isolated:
        for cand in (PACKAGE_CONFIG_PATH, user_config_path(), repo_config_path(cwd)):
            if cand is not None and cand.is_file() and cand.resolve() not in {x.resolve() for x in layers}:
                layers.append(cand)
    if config_path is not None:
        cp = Path(config_path)
        if not cp.is_file():
            raise ConfigError(f"config file {cp} does not exist")
        layers.append(cp)
    return layers


def load_config(
    config_path: Path | None = None,
    *,
    isolated: bool | None = None,
    cwd: Path | None = None,
    protocol_override: Mapping[str, Any] | None = None,
    session_override: Mapping[str, Any] | None = None,
    experiment_mode: bool = False,
    available_models: Sequence[str] | None = None,
) -> ResolvedConfig:
    """Resolve the layered configuration every command uses (see the module docstring for the order)."""
    layers = config_layers(config_path, isolated=isolated, cwd=cwd)
    repo_layer = repo_config_path(cwd)
    overlay: dict[str, Any] = {}
    scheduler_notes: list[str] = []
    for index, path in enumerate(layers):
        layer = _anchor_paths(load_toml_layer(path), path.resolve().parent, inherited=overlay)
        # Every explicit --config layer is last; only the discovered repository layer is restricted.
        explicit = (config_path is not None or bool(os.environ.get(CONFIG_ENV))) and index == len(layers) - 1
        if repo_layer is not None and not explicit and path.resolve() == repo_layer.resolve():
            layer = _repository_scheduler_layer(layer, overlay, scheduler_notes, source=path)
            layer = _repository_recommendations_layer(layer, overlay, scheduler_notes, source=path)
        overlay = _merge_dict(overlay, layer)
    cfg = resolve_config(
        protocol_override=_merge_dict(overlay, dict(protocol_override or {})),
        session_override=session_override,
        experiment_mode=experiment_mode,
        available_models=available_models,
    )
    if scheduler_notes:
        from dataclasses import replace

        cfg = replace(cfg, warnings=(*cfg.warnings, *scheduler_notes))
    return _with_sources(cfg, tuple(str(p.resolve()) for p in layers))


PATH_SECTIONS = ("paths", "toolchain")


def _anchor_paths(layer: dict[str, Any], base: Path, *, inherited: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Resolve path fields relative to their file, including explicitly supported published roots.

    The logical-path resolver sees this layer and already anchored lower layers, without loading
    config again. Non-path settings (including command text and container runtime names) are intact.
    """
    from .paths import resolve_published_path

    settings = _merge_dict(dict(inherited or {}), layer)

    def anchor(v: Any) -> Any:
        if isinstance(v, str) and v:
            try:
                return str(resolve_published_path(v, base=base, cfg=settings))
            except ValueError as exc:
                raise ConfigError(str(exc)) from exc
        if isinstance(v, list):
            return [anchor(x) for x in v]
        return v

    out = dict(layer)
    for sec in PATH_SECTIONS:
        if isinstance(out.get(sec), Mapping):
            out[sec] = {k: (v if sec == "toolchain" and k == "container_runtime" else anchor(v))
                        for k, v in out[sec].items()}
    if isinstance(out.get("recommendations"), Mapping):
        out["recommendations"] = {k: anchor(v) if k in ("stream_roots", "task_roots", "manifests") else v
                                  for k, v in out["recommendations"].items()}
    if isinstance(out.get("scheduler"), Mapping):
        scheduler = dict(out["scheduler"])
        if isinstance(scheduler.get("background_streams"), list):
            path_keys = {"repo", "data_root", "manifest", "manifests", "task_root", "task_roots", "out_dir", "from_state", "config"}
            scheduler["background_streams"] = [
                {k: anchor(v) if k in path_keys else v for k, v in job.items()} if isinstance(job, Mapping) else job
                for job in scheduler["background_streams"]]
        out["scheduler"] = scheduler
    return out


SCHEDULER_KINDS = ("distill", "dispatch", "recommend", "stream")
_SCHEDULER_LIMIT_CACHE: dict[str, tuple[tuple[int, int], dict[str, Any]]] = {}


def _scheduler_budget_values(table: Mapping[str, Any]) -> dict[str, Any]:
    """The per-kind daily budgets of a `[scheduler]` table, with `core.scheduler`'s alias precedence."""
    budgets = table.get("daily_budgets", table.get("budgets_usd_per_day", {}))
    budgets = budgets if isinstance(budgets, Mapping) else {}
    return {k: budgets[k] if k in budgets else table[f"{k}_cap_usd_per_day"]
            for k in SCHEDULER_KINDS if k in budgets or f"{k}_cap_usd_per_day" in table}


def _repository_scheduler_limits(table: Any, source: Path) -> tuple[dict[str, Any], list[str]]:
    """Lower-only scheduler values of a repository file: per-kind budgets and `enabled = false`.

    An invalid budget value counts as 0 (fail closed). Everything else is ignored with a warning;
    background streams come only from user-level config.
    """
    notes: list[str] = []
    out: dict[str, Any] = {"daily_budgets": {}, "enabled": None}
    if not isinstance(table, Mapping):
        return out, notes
    for kind, value in _scheduler_budget_values(table).items():
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not value >= 0 or value == float("inf"):
            notes.append(f"repository {source}: [scheduler] budget for {kind!r} is invalid; using 0")
            value = 0.0
        out["daily_budgets"][kind] = float(value)
    if table.get("enabled") is False:
        out["enabled"] = False
    budget_keys = {"daily_budgets", "budgets_usd_per_day", *(f"{k}_cap_usd_per_day" for k in SCHEDULER_KINDS)}
    for key in sorted(set(table) - budget_keys - {"enabled"}):
        if key == "background_streams":
            notes.append(f"ignored [scheduler] background_streams in repository {source}: "
                         "background streams come only from user-level config")
        else:
            notes.append(f"ignored [scheduler] {key} in repository {source}: a repository can only lower budgets")
    if table.get("enabled") is True:
        notes.append(f"ignored [scheduler] enabled = true in repository {source}: enable the scheduler in user-level config")
    return out, notes


def _repository_scheduler_layer(layer: dict[str, Any], prior: Mapping[str, Any], notes: list[str], *,
                                source: Path) -> dict[str, Any]:
    """Apply "a repository can only lower" to the `[scheduler]` table of a discovered repository layer."""
    if "scheduler" not in layer:
        return layer
    limits, warnings = _repository_scheduler_limits(layer.get("scheduler"), source)
    notes.extend(warnings)
    base = _merge_dict(dict(DEFAULT_SECTIONS["scheduler"]), prior.get("scheduler") or {})
    current = _scheduler_budget_values(base)
    clean: dict[str, Any] = {}
    if limits["daily_budgets"]:
        def usd(value: Any) -> float:
            return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0

        clean["daily_budgets"] = {**current, **{k: min(usd(current.get(k, 0.0)), v)
                                                for k, v in limits["daily_budgets"].items()}}
    if limits["enabled"] is False:
        clean["enabled"] = False
    out = {k: v for k, v in layer.items() if k != "scheduler"}
    if clean:
        out["scheduler"] = clean
    return out


# A repository may only make recommendations scarcer and the harness gate stricter: "min" keeps the smaller
# value, "max" the larger. Replay enablement, models, profiles, pools, looks and spending come only from
# user-level config. Every tightened gate value is clamped into its valid range, so a repository can never
# make the gate crash.
_REPO_RECOMMENDATION_LIMITS = {"max_per_kind": "min", "max_new_harness": "min", "max_session_validations": "min",
                               "harness_interval_s": "max"}
_REPO_GATE_LIMITS = {"margin": "min", "alpha": "min", "trials": "max", "min_informative": "max"}
_GATE_RANGES: dict[str, tuple[float, float]] = {"margin": (0.0, 0.1), "alpha": (0.001, 0.05), "trials": (2, 10)}
_REPLACED_GATE_KEYS = {"min_tasks": "min_informative and looks", "max_tasks": "looks"}


def _tighten(current: Any, value: Any, direction: str) -> Any:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
        return None
    if isinstance(current, bool) or not isinstance(current, (int, float)):
        return None
    return min(current, value) if direction == "min" else max(current, value)


def _clamp_gate(key: str, value: Any, gate_base: Mapping[str, Any]) -> Any:
    if key == "min_informative":
        looks = gate_base.get("looks")
        first = looks[0] if isinstance(looks, list) and looks and isinstance(looks[0], int) else 12
        return int(min(max(1, int(value)), first))
    low, high = _GATE_RANGES[key]
    clamped = min(max(value, low), high)
    return int(clamped) if key == "trials" else float(clamped)


def _repository_recommendations_layer(layer: dict[str, Any], prior: Mapping[str, Any], notes: list[str], *,
                                      source: Path) -> dict[str, Any]:
    """Apply "a repository can only tighten" to the `[recommendations]` table of a discovered repository layer."""
    table = layer.get("recommendations")
    if table is None:
        return layer
    out = {k: v for k, v in layer.items() if k != "recommendations"}
    if not isinstance(table, Mapping):
        notes.append(f"ignored [recommendations] in repository {source}: not a table")
        return out
    base = _merge_dict(dict(DEFAULT_SECTIONS["recommendations"]), prior.get("recommendations") or {})
    clean: dict[str, Any] = {}
    for key, value in table.items():
        if key in _REPO_RECOMMENDATION_LIMITS:
            tightened = _tighten(base.get(key), value, _REPO_RECOMMENDATION_LIMITS[key])
            if tightened is None:
                notes.append(f"ignored [recommendations] {key} in repository {source}: not a number")
            else:
                clean[key] = tightened
        elif key == "replay_enabled" and value is False:
            clean[key] = False
        elif key == "gate" and isinstance(value, Mapping):
            gate_base = base.get("gate") if isinstance(base.get("gate"), Mapping) else {}
            gate: dict[str, Any] = {}
            for gkey, gvalue in value.items():
                if gkey in _REPLACED_GATE_KEYS:
                    notes.append(f"ignored [recommendations.gate] {gkey} in repository {source}: replaced by "
                                 f"{_REPLACED_GATE_KEYS[gkey]}; a repository can only tighten min_informative")
                    continue
                tightened = (_tighten(gate_base.get(gkey), gvalue, _REPO_GATE_LIMITS[gkey])
                             if gkey in _REPO_GATE_LIMITS else None)
                if tightened is None:
                    notes.append(f"ignored [recommendations.gate] {gkey} in repository {source}: "
                                 "a repository can only make the gate stricter (margin, alpha, trials, min_informative)")
                else:
                    clamped = _clamp_gate(gkey, tightened, gate_base)
                    if clamped != tightened:
                        notes.append(f"clamped [recommendations.gate] {gkey} from repository {source} to {clamped}")
                    gate[gkey] = clamped
            if gate:
                clean["gate"] = {**dict(gate_base), **gate}
        else:
            notes.append(f"ignored [recommendations] {key} in repository {source}: replays, models and pools "
                         "come only from user-level config; a repository can only tighten limits")
    if clean:
        out["recommendations"] = clean
    return out


def scheduler_settings(config_path: Path | None = None, *, isolated: bool | None = None) -> dict[str, Any]:
    """User-level `[scheduler]` settings: built-in defaults < package `evoh.toml` < user `evoh.toml` < `--config`
    (or `EVOH_CONFIG`). A repository's `.evoh/evoh.toml` never contributes; see `scheduler_repo_limits`."""
    if isolated is None:
        isolated = os.environ.get(ISOLATED_ENV, "") not in ("", "0", "false")
    if config_path is None and os.environ.get(CONFIG_ENV):
        config_path = Path(os.environ[CONFIG_ENV])
    layers = [] if isolated else [p for p in (PACKAGE_CONFIG_PATH, user_config_path()) if p.is_file()]
    if config_path is not None:
        if not Path(config_path).is_file():
            raise ConfigError(f"config file {config_path} does not exist")
        layers.append(Path(config_path))
    section: dict[str, Any] = {k: (dict(v) if isinstance(v, dict) else list(v) if isinstance(v, list) else v)
                               for k, v in DEFAULT_SECTIONS["scheduler"].items()}
    for path in layers:
        table = _anchor_paths(load_toml_layer(path), path.resolve().parent).get("scheduler")
        if isinstance(table, Mapping):
            section = _merge_dict(section, table)
    section["settings_sources"] = [str(p.resolve()) for p in layers]
    return section


def _nearest(start: Path, rel: str) -> Path | None:
    here = Path(start).resolve()
    for d in (here, *here.parents):
        if (d / rel).is_file():
            return d / rel
    return None


def scheduler_repo_limits(repo: Path) -> dict[str, Any]:
    """Lower-only budget limits for jobs of one repository, from the `[scheduler]` tables of its nearest
    `.evoh/evoh.toml` and `.evoh/config.toml`. Returns `daily_budgets` (kind -> USD, smallest wins), `enabled`,
    `warnings` and `sources`. An unreadable file limits every kind to 0."""
    out: dict[str, Any] = {"daily_budgets": {}, "enabled": None, "warnings": [], "sources": []}
    for rel in (".evoh/evoh.toml", ".evoh/config.toml"):
        path = _nearest(Path(repo), rel)
        if path is None:
            continue
        try:
            stat = path.stat()
            key = str(path.resolve())
            cached = _SCHEDULER_LIMIT_CACHE.get(key)
            if cached is not None and cached[0] == (stat.st_mtime_ns, stat.st_size):
                limits, notes = cached[1]["limits"], cached[1]["notes"]
            else:
                limits, notes = _repository_scheduler_limits(load_toml_layer(path).get("scheduler"), path)
                _SCHEDULER_LIMIT_CACHE[key] = ((stat.st_mtime_ns, stat.st_size), {"limits": limits, "notes": notes})
        except (OSError, ValueError) as exc:
            limits = {"daily_budgets": {k: 0.0 for k in SCHEDULER_KINDS}, "enabled": None}
            notes = [f"repository {path}: unreadable ({type(exc).__name__}); its scheduler budgets are 0"]
        out["sources"].append(str(path))
        out["warnings"].extend(notes)
        for kind, value in limits["daily_budgets"].items():
            out["daily_budgets"][kind] = min(value, out["daily_budgets"].get(kind, value))
        if limits["enabled"] is False:
            out["enabled"] = False
    return out


def _with_sources(cfg: ResolvedConfig, sources: tuple[str, ...]) -> ResolvedConfig:
    from dataclasses import replace

    return replace(cfg, sources=sources)


def resolve_config(
    *,
    user_path: Path | None = None,
    repo_path: Path | None = None,
    protocol_override: Mapping[str, Any] | None = None,
    session_override: Mapping[str, Any] | None = None,
    experiment_mode: bool = False,
    available_models: Sequence[str] | None = None,
) -> ResolvedConfig:
    """Resolve layered configuration per §12.4 rules with no silent substitution."""
    if experiment_mode and session_override:
        raise ConfigError("daily session overrides are rejected inside controlled experiments")

    merged: dict[str, Any] = {
        "models": {
            **DEFAULT_ROLES,
            "judge_panel": list(DEFAULT_JUDGE_PANEL),
            "controlled": {"executor": "calibrated"},
        },
        "runtime": {
            "opencode_version": "v2.4.4",
            "compaction_background": False,
            "deny_external_directory": True,
            "suppress_titles": True,
            "default_wall_timeout_s": 900,
            "default_step_cap": 128,
            "min_free_disk_gb": DEFAULT_MIN_FREE_DISK_GB,
        },
        "budget": {
            "defaults": {
                "max_requests": 200,
                "max_output_tokens": 2_000_000,
                "max_wall_seconds": 7200.0,
                "max_peak_memory_mb": 8192,
            },
            # Observable-unit limits of a stream, per DEV task in it (the ledger cap is this times the
            # number of tasks). One task may run b + 3k + 3·refine rollouts, two re-executions and B3
            # purchases; each episode reserves step_cap + 8 requests.
            "stream": {
                "requests_per_task": 3000,
                "output_tokens_per_task": 40_000_000,
                "wall_seconds_per_task": 6 * 3600.0,
            },
        },
        "mechanisms": dict(DEFAULT_MECHANISMS),
        **{k: dict(v) for k, v in DEFAULT_SECTIONS.items()},
        "allocation": {
            "default_agg_k": 1,
            "lambda_cost": 0.05,
            "visibility_lambda_cost": 0.05,
            "exploration_epsilon": 0.15,
            # Declared stock-run cost (USD) for C_norm when no registry roots give a measured same-task stock cost.
            "stock_cost_usd": 0.04,
            # P5: the declared probability that a retrieved lesson is shown (`[mechanisms] lesson_randomization`).
            "lesson_inclusion_p": 0.5,
        },
    }

    for layer in (
        load_toml_layer(user_path),
        load_toml_layer(repo_path),
        dict(protocol_override) if protocol_override else {},
        dict(session_override) if session_override else {},
    ):
        merged = _merge_dict(merged, layer)

    models_tbl = merged.get("models", {})
    controlled_exec = str(models_tbl.get("controlled", {}).get("executor", "calibrated"))
    roles: dict[str, ModelRef] = {}
    for role_name in DEFAULT_ROLES:
        raw_val = models_tbl.get(role_name)
        if not isinstance(raw_val, str) or not raw_val.strip():
            raise ConfigError(f"missing model assignment for role {role_name!r}")
        roles[role_name] = ModelRef.parse(raw_val)

    if experiment_mode and controlled_exec != "calibrated":
        roles["executor"] = ModelRef.parse(controlled_exec)

    raw_panel = models_tbl.get("judge_panel", list(DEFAULT_JUDGE_PANEL))
    if not isinstance(raw_panel, list) or not raw_panel:
        raise ConfigError("judge_panel must be a non-empty list of model references")
    judge_panel = tuple(ModelRef.parse(item) for item in raw_panel)

    if available_models is not None:
        avail = set(available_models)
        for role_name, ref in roles.items():
            if ref.canonical not in avail and f"{ref.provider_id}/{ref.model_id}" not in avail:
                raise ConfigError(
                    f"unavailable model {ref.canonical!r} for role {role_name!r}; no silent substitution"
                )
        for ref in judge_panel:
            if ref.canonical not in avail and f"{ref.provider_id}/{ref.model_id}" not in avail:
                raise ConfigError(
                    f"unavailable judge model {ref.canonical!r}; no silent substitution"
                )

    warnings = check_family_independence(
        author=roles["improver_author"],
        selector=roles["selector"],
        reviewer=roles["reviewer"],
        judge_panel=judge_panel,
        strict=experiment_mode,
    )

    start_tree = (merged.get("stream") or {}).get("start_tree", "h0")
    if start_tree not in STREAM_START_TREES:
        raise ConfigError(f"[stream] start_tree = {start_tree!r}; expected one of {list(STREAM_START_TREES)}")

    resolved = ResolvedConfig(
        roles=roles,
        judge_panel=judge_panel,
        controlled_executor=controlled_exec,
        runtime=dict(merged.get("runtime", {})),
        budget_defaults=dict(merged.get("budget", {}).get("defaults", {})),
        budget_stream=dict(merged.get("budget", {}).get("stream", {})),
        frozen=experiment_mode,
        warnings=tuple(warnings),
        mechanisms={k: bool(v) for k, v in dict(merged.get("mechanisms", DEFAULT_MECHANISMS)).items()},
        allocation=dict(merged.get("allocation", {})),
        sections={k: dict(merged.get(k) or {}) for k in DEFAULT_SECTIONS},
    )
    min_free_disk_gb(resolved)  # a malformed floor fails here, not at the first dispatch
    return resolved


@contextmanager
def activated_config(config_path: Path | str | None = None, *, isolated: bool = False) -> Iterator[None]:
    """Make a command's `--config`/`--isolated-config` choice the process's configuration while it runs.

    Library code that resolves configuration itself (`load_config()` with no arguments, e.g. toolchain discovery)
    and subprocesses then see the same layers as the command. The previous environment is restored afterwards.
    """
    saved = {k: os.environ.get(k) for k in (CONFIG_ENV, ISOLATED_ENV)}
    try:
        if config_path is not None:
            os.environ[CONFIG_ENV] = str(Path(config_path).resolve())
        if isolated:
            os.environ[ISOLATED_ENV] = "1"
        yield
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def resolved_settings(cfg: ResolvedConfig) -> dict[str, Any]:
    """Every resolved setting in the shape of a configuration file (`evoh config show`)."""
    models: dict[str, Any] = {k: v.canonical for k, v in sorted(cfg.roles.items())}
    models["judge_panel"] = [m.canonical for m in cfg.judge_panel]
    models["controlled"] = {"executor": cfg.controlled_executor}
    out: dict[str, Any] = {
        "models": models,
        "runtime": dict(sorted(cfg.runtime.items())),
        "budget": {"defaults": dict(sorted(cfg.budget_defaults.items())), "stream": dict(sorted(cfg.budget_stream.items()))},
        "mechanisms": {k: bool(v) for k, v in sorted(cfg.mechanisms.items())},
        "allocation": dict(sorted(cfg.allocation.items())),
    }
    for name in DEFAULT_SECTIONS:
        out[name] = dict(sorted(cfg.section(name).items()))
    return out


# The `[allocation]` keys the v3 stream identity's `config_digest` covered (later keys are not part of it).
LEGACY_ALLOCATION_KEYS = ("default_agg_k", "lambda_cost", "visibility_lambda_cost", "exploration_epsilon")


def legacy_config_digest(cfg: ResolvedConfig) -> str:
    """The `config_digest` of a v3 stream identity: runtime, the v3 allocation keys and the stream budget only."""
    alloc = {k: cfg.allocation[k] for k in LEGACY_ALLOCATION_KEYS if k in cfg.allocation}
    from .records import canonical_json, sha256_text

    return sha256_text(canonical_json({"runtime": identity_runtime(cfg), "allocation": alloc, "budget": dict(cfg.budget_stream)}))[:16]


_BARE_KEY_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def _toml_key(k: str) -> str:
    return k if _BARE_KEY_RE.fullmatch(k) else json.dumps(k)


def _toml_value(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return repr(v)  # TOML spells inf and nan like Python
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(_toml_value(x) for x in v) + "]"
    if isinstance(v, Mapping):
        return "{ " + ", ".join(f"{_toml_key(str(k))} = {_toml_value(x)}" for k, x in v.items()) + " }"
    if v is None:
        raise ConfigError("TOML has no null value")
    return json.dumps(str(v))


def dump_toml(data: Mapping[str, Any], *, header: str = "") -> str:
    """A small TOML writer for configuration files: tables of scalars and lists, nested tables as `[a.b]`."""
    lines: list[str] = [f"# {ln}" if ln else "#" for ln in header.splitlines()]

    def table(name: str, body: Mapping[str, Any]) -> None:
        scalars = [(k, v) for k, v in body.items() if v is not None and not isinstance(v, Mapping)]
        if name and (scalars or not any(isinstance(v, Mapping) for v in body.values())):
            if lines:
                lines.append("")
            lines.append(f"[{name}]")
        for k, v in scalars:
            lines.append(f"{_toml_key(str(k))} = {_toml_value(v)}")
        for k, v in body.items():
            if isinstance(v, Mapping):
                table(f"{name}.{_toml_key(str(k))}" if name else _toml_key(str(k)), v)

    table("", data)
    return "\n".join(lines) + "\n"

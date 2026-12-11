"""Layered model-role configuration, freezing, and cross-family independence (§12.4).

Resolution precedence:
  built-in defaults < user < repository < experiment protocol < daily session override

Invariants:
- Controlled experiments freeze the resolved role map; session overrides are rejected.
- No silent substitution: missing or malformed model references fail with diagnostics.
- Cross-family independence: reviewers and judges must not share a model family with
  the author or selector of the same decision (error in experiments, warning in daily mode).
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import re
import tomllib
from typing import Any, Mapping, Sequence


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
    "reviewer": "github-copilot/kimi-k3#max",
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
}

DEFAULT_JUDGE_PANEL: tuple[str, ...] = (
    "github-copilot/kimi-k3#max",
    "github-copilot/claude-opus-5.5#xhigh",
    "github-copilot/gpt-6.1-sol#high",
)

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
            "runtime": dict(sorted(self.runtime.items())),
            "budget_defaults": dict(sorted(self.budget_defaults.items())),
            "mechanisms": {k: bool(v) for k, v in sorted(self.mechanisms.items())},
            "allocation": dict(sorted(self.allocation.items())),
            "frozen": self.frozen,
        }

    def digest(self) -> str:
        raw = json.dumps(self.to_canonical_dict(), sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()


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
        "allocation": {
            "default_agg_k": 1,
            "lambda_cost": 0.05,
            "visibility_lambda_cost": 0.05,
            "exploration_epsilon": 0.15,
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

    return ResolvedConfig(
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
    )

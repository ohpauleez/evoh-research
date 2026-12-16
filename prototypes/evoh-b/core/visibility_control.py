"""Learned visibility control v1: run-start contextual policy, C9 loader, executor settings, offline DM (evoh-b §B-5).

Contracts:

- **One randomized decision per run, at run start**, over `VISIBILITY_ARMS = ("none", "view",
  "lessons", "view+lessons")`. `arm_to_executor_settings(action)` maps an arm to the sidecar's
  controlled settings (the same profile/arm/experience-store combinations as the Phase 4 2x2 study,
  with per-turn state placed after the history).
- **Fixed kernel features** (`VisibilityContext.as_vector`): task type, band, retrieval top score and
  no-match flag, the parent tree's stratum (hashed one-hot, `STRATUM_BUCKETS` buckets) and prior
  visibility outcomes for that parent. C9 can never add, drop or reweight features.
- **Policy modes** (`[visibility] mode`, `VisibilitySettings`; decision I of 2026-12-14):
  - `default-arm` (the default): p(default arm) = 1 - epsilon; the other allowed arms share epsilon in
    proportion to `exploration_weights` (view 2 : lessons 2 : view+lessons 1; an arm missing from the
    table, e.g. `none` after a switch, gets the largest configured weight). Epsilon follows a schedule by
    the 1-based block index: `epsilon_start` for blocks 1..`epsilon_hold_blocks`, then cosine-annealed
    (`end + (start - end) * (1 + cos(pi * t)) / 2`, t = (block - hold) / `epsilon_anneal_blocks`) to
    `epsilon_end`, then held; never below `epsilon_min` or the C9 lower bound. A tree's C9 document that
    sets `epsilon` explicitly replaces the scheduled value (`epsilon_source = "c9"`). Arm priors and the
    temperature do not enter this mode (the posterior means are still logged).
    The default arm changes only at the block-end refit (`update_block`): another arm replaces it when
    its mean task-level reward exceeds the default arm's with a one-sided `switch_confidence` lower
    confidence bound above 0, each arm with at least `switch_min_rows` settled task rows. Estimator:
    per-arm self-normalized importance-weighted (Hajek) means with weights 1/propensity (the logged P16
    propensities, which change with the epsilon schedule and across modes), delta-method standard errors
    `sqrt(n/(n-1) * sum(w^2 (r - m)^2)) / sum(w)`, and the Welch-style difference `m_a - m_d` with
    standard error `sqrt(se_a^2 + se_d^2)`; z = the normal quantile at `switch_confidence` (1.645 at
    0.95). Every evaluation is recorded (`last_switch`, `switch_history`).
  - `softmax`: per-arm ridge posterior means, softmax at a C9 temperature, mixed with an exploration
    floor epsilon (unchanged; a policy state without a mode is a softmax policy).
  The logged propensity is the EXACT mixture probability of the chosen arm (P16). `decide` returns the
  action, propensity, all arm probabilities, the policy and C9 versions, the context (and feature
  vector) and, for every mode, the mode, epsilon, its source, the default arm and the block index.
- **Observations need an explicit propensity** (a number in (0, 1]); a missing one is rejected.
  Updates happen at block ends only, on DEV observations only (P1, P7).
- **Reward** `R = Q - lambda * C_norm`: Q = T0-gated graded DEV hidden outcome (the only quality
  term), C_norm = run ledger cost / stock-run cost on the same task.
- **C9 schema** (`validate_c9_config`) is defined ONCE here and used by editor validation
  (`harness_tree`), archive admission (`archive`), delivery and runtime interpretation: unknown keys
  (including the legacy `priors`/`anchors`/`triggers`), wrong types and out-of-bound values are
  errors, never silent clamps. `c9_from_mapping` interprets exactly the keys the validator accepts
  and raises `ValueError` on an invalid document; `load_c9_coordination` (the sidecar's delivered
  `.evoh/policies/c9_coordination.json`) refuses an invalid document as a whole and falls back to
  the kernel defaults with an explicit error record; `c9_config_from_tree` parses a harness tree's
  `policies/c9_coordination.json`. `VisibilityPolicyV1.with_c9` applies a tree's C9 (priors,
  epsilon, temperature) to the run-start decision without touching the learned model.
- **State placement is a fixed kernel setting** (`KERNEL_STATE_PLACEMENT = "tail"`: per-turn state
  after the conversation history; operator decision, may be revisited). It is not a C9 key: the
  validator rejects `state_placement` with that reason, `C9VisibilityConfig.state_placement` is
  always "tail" and `arm_to_executor_settings` always forces it.
- **Allowed arms**: `decide(..., allowed_arms=...)` restricts the softmax/epsilon mixture to the
  arms the caller can execute (e.g. no lesson-bearing arm when the experience bank is off); the
  recorded probabilities cover only those arms and the propensity is the executed arm's probability.
- **Offline evaluation** (`evaluate_visibility_offline_dm`, `write_visibility_offline_report`,
  CLI `python -m core.visibility_control offline-eval --out DIR [--assignment-dir DIR]...` and
  `evoh replay-eval --assignment-dir DIR`): direct method with a per-arm ridge outcome model,
  leave-task-out cross-fitting, pre-treatment context only, task-bootstrap intervals, on recorded
  Phase 4 RQ-A1 and experience 2x2 runs (read-only). Task covariates (band, source) come only from the
  assignment directories passed explicitly; there is no built-in research location. Recorded arms
  outside the v1 action set (`always_on`, `plain_summary`, `selective_tools`, ...) are excluded and
  counted, never relabelled.
- **Feature changes**: a saved policy whose feature names are a subset of `FEATURE_NAMES` (e.g. before
  the `command` task type) is migrated exactly (the new one-hot features were 0 in every earlier row);
  any other feature change resets the learned model.
"""
from __future__ import annotations

import copy
from dataclasses import asdict, dataclass, field, replace
import hashlib
import json
import math
from pathlib import Path
import random
from statistics import NormalDist
import time
from typing import Any, Mapping, Sequence

from .records import SplitKind, canonical_json, sha256_text
from .registry import RegistryEntry

VISIBILITY_ARMS: tuple[str, ...] = ("none", "view", "lessons", "view+lessons")
DEFAULT_VISIBILITY_LAMBDA: float = 0.05
DEFAULT_EXPLORATION_EPSILON: float = 0.15
DEFAULT_TEMPERATURE: float = 0.35
STRATUM_BUCKETS = 8
# `command`: generic TaskSpec tasks (a command decides the outcome); `composed_maven` counts as `maven`.
TASK_TYPES: tuple[str, ...] = ("maven", "frontier_script", "vek_openjml", "logprof", "command")
BANDS: tuple[str, ...] = ("hard", "band", "trivial")
VISIBILITY_MODES: tuple[str, ...] = ("default-arm", "softmax")
# Probabilities are exact multiples of 1e-6, so they sum to 1 exactly (P16 logs them verbatim).
_PROB_UNITS = 1_000_000

# Kernel bounds for C9-editable knobs.
C9_EPSILON_BOUNDS = (0.05, 0.50)
C9_TEMPERATURE_BOUNDS = (0.10, 2.0)
C9_PRIOR_BOUNDS = (-0.5, 0.5)
C9_RECALL_TOP_K_BOUNDS = (1, 10)
C9_ANCHOR_MAX_CHARS = 300
# Per-turn state placement is a FIXED kernel setting in this prototype (operator decision; may be
# revisited): state is rendered after the conversation history. It is not a C9 key.
KERNEL_STATE_PLACEMENT = "tail"
DELIVERED_C9_REL = Path(".evoh") / "policies" / "c9_coordination.json"
TREE_C9_REL = "policies/c9_coordination.json"
C9_SCHEMA_VERSION = "c9-schema/v3"
# The complete C9 schema: every key the runtime interprets, nothing else.
C9_KEYS: tuple[str, ...] = (
    "epsilon", "temperature", "arm_priors", "positional_first_turn_anchor", "recall_top_k",
)
_C9_FIXED_FEATURE_KEYS = frozenset({"features", "kernel_features", "context_features", "feature_weights"})
_C9_REJECTED_KEY_HINTS: Mapping[str, str] = {
    "priors": "renamed: use 'arm_priors'",
    "anchors": "renamed: use 'positional_first_turn_anchor' (one string)",
    "triggers": "not part of the C9 schema: the runtime has no trigger interpretation",
    "lambda_cost": "lambda is declared in the protocol, not editable by C9",
    "visibility": "the visibility arm is chosen at run start by the B-5 policy, not by C9",
}
# Kernel settings a C9 document may not set (rejected with the reason).
_C9_FIXED_KERNEL_SETTINGS: Mapping[str, str] = {
    "state_placement": "fixed kernel setting: state is rendered after the conversation history",
}


# --------------------------------------------------------------------------------------------------
# Arms -> executor (sidecar) settings
# --------------------------------------------------------------------------------------------------

# The Phase 4 experience 2x2 arm each v1 action reproduces (core/p_studies.py STUDIES["experience"]).
ARM_PHASE4_EQUIVALENT: Mapping[str, str] = {"none": "stock", "view": "views", "lessons": "memory_exp", "view+lessons": "views_exp"}


def arm_to_executor_settings(action: str, *, programs: bool = False, capture: bool = False) -> dict[str, Any]:
    """Controlled executor settings for a v1 visibility arm.

    Returns `{"forced": {...}, "requires_exec_store": bool, "action": ..., "phase4_equivalent": ...}`.
    `forced` holds the sidecar's controlled settings (pass them as plugin options, which become
    `--forced-json`): `profile` (with a `+programs` suffix when C11 programs are enabled), `arm`,
    `capture`, `state_placement`. When `requires_exec_store` is true the runner must also pass the
    arm's experience store (`execStore`, `execScope`, `execSnapshot`); lessons come only from there.

    - `none`: profile `stock`: nothing evoh-rendered, no evoh state tools (P6 byte-identical requests).
    - `view`: `evoh-views` with the `hybrid` arm (compact Belief/Progress state each turn after the
      history, plus the verbs), as the 2x2 `views` arm.
    - `lessons`: `evoh-memory` (a lesson block retrieved once at session start, `evoh_recall` and
      `evoh_note`), as `memory_exp`.
    - `view+lessons`: `evoh-views` + `hybrid` with the experience block, as `views_exp`.

    Per-turn state is placed after the conversation history (`state_placement="tail"`, the fixed
    kernel setting `KERNEL_STATE_PLACEMENT`; C9 cannot change it); the lesson
    block is session-constant and stays in the system prompt, which keeps the prompt prefix cacheable.
    """
    if action not in VISIBILITY_ARMS:
        raise ValueError(f"unknown visibility action {action!r}; expected one of {VISIBILITY_ARMS}")
    suffix = "+programs" if programs else ""
    if action == "none":
        forced: dict[str, Any] = {"profile": "stock" + suffix, "capture": capture}
    elif action == "view":
        forced = {"profile": "evoh-views" + suffix, "arm": "hybrid", "capture": capture}
    elif action == "lessons":
        forced = {"profile": "evoh-memory" + suffix, "capture": capture}
    else:
        forced = {"profile": "evoh-views" + suffix, "arm": "hybrid", "capture": capture}
    forced["state_placement"] = KERNEL_STATE_PLACEMENT
    return {
        "action": action,
        "forced": forced,
        "requires_exec_store": action in ("lessons", "view+lessons"),
        "phase4_equivalent": ARM_PHASE4_EQUIVALENT[action],
    }


# --------------------------------------------------------------------------------------------------
# C9
# --------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class C9VisibilityConfig:
    """Bounded C9-editable knobs (priors, exploration, temperature); features are fixed.

    `state_placement` is the FIXED kernel setting `KERNEL_STATE_PLACEMENT` (state after the
    conversation history), not a C9 knob: it cannot be passed in and is always "tail".
    """

    state_placement: str = field(default=KERNEL_STATE_PLACEMENT, init=False)
    arm_priors: Mapping[str, float] = field(default_factory=lambda: {a: 0.0 for a in VISIBILITY_ARMS})
    epsilon: float = DEFAULT_EXPLORATION_EPSILON
    temperature: float = DEFAULT_TEMPERATURE
    # The keys a C9 document set explicitly (not part of the version): an explicit `epsilon` replaces the
    # default-arm mode's scheduled epsilon.
    explicit_keys: frozenset[str] = field(default=frozenset(), compare=False)

    def __post_init__(self) -> None:
        if not (C9_EPSILON_BOUNDS[0] <= self.epsilon <= C9_EPSILON_BOUNDS[1]):
            raise ValueError(f"C9 epsilon {self.epsilon} out of declared bounds {list(C9_EPSILON_BOUNDS)}")
        if not (C9_TEMPERATURE_BOUNDS[0] <= self.temperature <= C9_TEMPERATURE_BOUNDS[1]):
            raise ValueError(f"C9 temperature {self.temperature} out of declared bounds {list(C9_TEMPERATURE_BOUNDS)}")
        for a, v in self.arm_priors.items():
            if a not in VISIBILITY_ARMS:
                raise ValueError(f"unknown C9 visibility arm {a!r}")
            if not (C9_PRIOR_BOUNDS[0] <= float(v) <= C9_PRIOR_BOUNDS[1]):
                raise ValueError(f"C9 prior for {a!r} ({v}) out of declared bounds {list(C9_PRIOR_BOUNDS)}")

    def version_digest(self) -> str:
        return "c9:" + sha256_text(
            canonical_json(
                {
                    "state_placement": self.state_placement,
                    "arm_priors": dict(sorted(self.arm_priors.items())),
                    "epsilon": self.epsilon,
                    "temperature": self.temperature,
                }
            )
        )[:12]


@dataclass(frozen=True)
class C9Coordination:
    """A loaded C9 coordination policy (validated against `validate_c9_config`, never clamped).

    `errors` is non-empty only for a refused document: then `source == "defaults"` and every value
    is the kernel default (a refused document is never partially applied).
    """

    visibility: C9VisibilityConfig
    positional_first_turn_anchor: str | None
    recall_top_k: int | None
    source: str  # "delivered" | "mapping" | "tree" | "defaults"
    warnings: tuple[str, ...] = ()
    path: str = ""
    errors: tuple[str, ...] = ()

    @property
    def version(self) -> str:
        return self.visibility.version_digest()

    def provenance(self) -> dict[str, Any]:
        return {"source": self.source, "path": self.path, "version": self.visibility.version_digest(),
                "schema": C9_SCHEMA_VERSION, "warnings": list(self.warnings), "errors": list(self.errors),
                "rejected": bool(self.errors)}


def _c9_number_error(key: str, raw: Any, lo: float, hi: float) -> str | None:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return f"{key} must be a number in [{lo}, {hi}], got {raw!r}"
    try:
        val = float(raw)
    except OverflowError:
        val = math.inf
    if not math.isfinite(val) or not lo <= val <= hi:
        return f"{key}={raw!r} is outside the kernel bounds [{lo}, {hi}]"
    return None


def validate_c9_config(doc: Any) -> list[str]:
    """THE C9 schema: every problem in a C9 coordination document (empty list: valid).

    Keys (all optional; an absent key means the kernel default):
    - `epsilon`: number in `C9_EPSILON_BOUNDS`; `temperature`: number in `C9_TEMPERATURE_BOUNDS`;
    - `arm_priors`: object mapping v1 arms (`VISIBILITY_ARMS`) to numbers in `C9_PRIOR_BOUNDS`;
    - `positional_first_turn_anchor`: one non-empty line of at most `C9_ANCHOR_MAX_CHARS` chars with
      normalized whitespace (the runtime renders it verbatim);
    - `recall_top_k`: integer in `C9_RECALL_TOP_K_BOUNDS`.
    Unknown keys (including legacy `priors`/`anchors`/`triggers` and any attempt to set kernel
    features or fixed kernel settings such as `state_placement`, whatever its value), wrong types and
    out-of-bound values are errors.
    """
    if not isinstance(doc, Mapping):
        return [f"C9 policy must be a JSON object, got {type(doc).__name__}"]
    errs: list[str] = []
    for key in sorted(doc, key=str):
        if key in C9_KEYS:
            continue
        if key in _C9_FIXED_FEATURE_KEYS:
            errs.append(f"{key!r} is not editable: visibility kernel features are fixed")
        elif key in _C9_FIXED_KERNEL_SETTINGS:
            errs.append(f"{key!r} is not editable ({_C9_FIXED_KERNEL_SETTINGS[key]})")
        elif key in _C9_REJECTED_KEY_HINTS:
            errs.append(f"unknown key {key!r} ({_C9_REJECTED_KEY_HINTS[key]})")
        else:
            errs.append(f"unknown key {key!r}; allowed: {list(C9_KEYS)}")
    for key, (lo, hi) in (("epsilon", C9_EPSILON_BOUNDS), ("temperature", C9_TEMPERATURE_BOUNDS)):
        if key in doc and (e := _c9_number_error(key, doc[key], lo, hi)):
            errs.append(e)
    if "arm_priors" in doc:
        pri = doc["arm_priors"]
        if not isinstance(pri, Mapping):
            errs.append(f"arm_priors must be an object mapping arms {list(VISIBILITY_ARMS)} to numbers")
        else:
            for arm in sorted(pri, key=str):
                if arm not in VISIBILITY_ARMS:
                    errs.append(f"arm_priors: unknown arm {arm!r}; arms: {list(VISIBILITY_ARMS)}")
                elif e := _c9_number_error(f"arm_priors[{arm}]", pri[arm], *C9_PRIOR_BOUNDS):
                    errs.append(e)
    if "positional_first_turn_anchor" in doc:
        anchor = doc["positional_first_turn_anchor"]
        if not isinstance(anchor, str):
            errs.append(f"positional_first_turn_anchor must be a string, got {type(anchor).__name__}")
        elif not anchor:
            errs.append("positional_first_turn_anchor must not be empty (omit the key for the default)")
        elif " ".join(anchor.split()) != anchor:
            errs.append("positional_first_turn_anchor must be one line with single spaces and no leading/trailing whitespace")
        elif len(anchor) > C9_ANCHOR_MAX_CHARS:
            errs.append(f"positional_first_turn_anchor is {len(anchor)} chars, over the {C9_ANCHOR_MAX_CHARS} cap")
    if "recall_top_k" in doc:
        k = doc["recall_top_k"]
        lo, hi = C9_RECALL_TOP_K_BOUNDS
        if isinstance(k, bool) or not isinstance(k, int):
            errs.append(f"recall_top_k must be an integer in [{lo}, {hi}], got {k!r}")
        elif not lo <= k <= hi:
            errs.append(f"recall_top_k={k} is outside the kernel bounds [{lo}, {hi}]")
    return errs


def c9_from_mapping(doc: Mapping[str, Any], *, source: str = "mapping", path: str = "") -> C9Coordination:
    """Interpret a C9 document: exactly the keys `validate_c9_config` accepts, verbatim.

    Raises `ValueError` (listing every problem) for an invalid document; absent keys take the
    kernel defaults.
    """
    errs = validate_c9_config(doc)
    if errs:
        raise ValueError("invalid C9 policy: " + "; ".join(errs))
    priors: dict[str, float] = {a: 0.0 for a in VISIBILITY_ARMS}
    priors.update({a: float(v) for a, v in (doc.get("arm_priors") or {}).items()})
    vis = C9VisibilityConfig(
        arm_priors=priors,
        epsilon=float(doc.get("epsilon", DEFAULT_EXPLORATION_EPSILON)),
        temperature=float(doc.get("temperature", DEFAULT_TEMPERATURE)),
        explicit_keys=frozenset(k for k in ("epsilon", "temperature", "arm_priors") if k in doc),
    )
    top_k = doc.get("recall_top_k")
    return C9Coordination(vis, doc.get("positional_first_turn_anchor"), None if top_k is None else int(top_k), source, (), path)


def _c9_refused(path: str, errors: Sequence[str]) -> C9Coordination:
    return C9Coordination(C9VisibilityConfig(), None, None, "defaults", (), path,
                          tuple(f"c9: refused ({e}); kernel defaults used" for e in errors))


def load_c9_coordination(source: Path | Mapping[str, Any] | None) -> C9Coordination:
    """C9 from a workspace (its delivered `.evoh/policies/c9_coordination.json`), a mapping, or defaults.

    Never raises: an unreadable or invalid document is refused AS A WHOLE and the kernel defaults
    are returned with `source="defaults"` and the problems in `errors` (and `provenance()`).
    """
    if isinstance(source, Mapping):
        errs = validate_c9_config(source)
        return _c9_refused("", errs) if errs else c9_from_mapping(source)
    if source is not None:
        path = Path(source) / DELIVERED_C9_REL if Path(source).is_dir() else Path(source)
        if path.is_file():
            try:
                doc = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                return _c9_refused(str(path), [f"unreadable: {type(exc).__name__}: {exc}"])
            errs = validate_c9_config(doc)
            if errs:
                return _c9_refused(str(path), errs)
            return c9_from_mapping(doc, source="delivered", path=str(path))
    return C9Coordination(C9VisibilityConfig(), None, None, "defaults")


def c9_config_from_tree(tree: Mapping[str, str]) -> C9Coordination | None:
    """The C9 policy a harness tree carries (`policies/c9_coordination.json`), or None when absent.

    Raises `ValueError` when the document is not JSON, not an object, or fails `validate_c9_config`.
    """
    body = tree.get(TREE_C9_REL)
    if body is None:
        return None
    try:
        doc = json.loads(body)
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid C9 policy: {TREE_C9_REL} is not valid JSON: {exc.msg} (line {exc.lineno})") from exc
    return c9_from_mapping(doc, source="tree", path=TREE_C9_REL)


# --------------------------------------------------------------------------------------------------
# Run-start policy settings (`[visibility]`, decision I of 2026-12-14)
# --------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class VisibilitySettings:
    """The `[visibility]` settings of the run-start policy (see the module docstring for the modes).

    The defaults equal `config.DEFAULT_SECTIONS["visibility"]`. `from_mapping` refuses unknown keys, wrong types
    and out-of-range values (no silent substitution).
    """

    mode: str = "default-arm"
    default_arm: str = "none"
    epsilon_start: float = 0.20
    epsilon_end: float = 0.10
    epsilon_hold_blocks: int = 3
    epsilon_anneal_blocks: int = 3
    epsilon_min: float = 0.05
    exploration_weights: Mapping[str, float] = field(default_factory=lambda: {"view": 2.0, "lessons": 2.0, "view+lessons": 1.0})
    switch_min_rows: int = 6
    switch_confidence: float = 0.95
    temperature: float = DEFAULT_TEMPERATURE

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any] | None) -> "VisibilitySettings":
        raw = dict(raw or {})
        names = {f for f in cls.__dataclass_fields__}
        errs = [f"unknown key {k!r}; known: {sorted(names)}" for k in sorted(raw, key=str) if k not in names]
        kw: dict[str, Any] = {}
        for k, v in raw.items():
            if k not in names:
                continue
            if k in ("mode", "default_arm"):
                if not isinstance(v, str):
                    errs.append(f"{k} must be a string, got {v!r}")
                kw[k] = str(v)
            elif k in ("epsilon_hold_blocks", "epsilon_anneal_blocks", "switch_min_rows"):
                if isinstance(v, bool) or not isinstance(v, int) or v < 0:
                    errs.append(f"{k} must be an integer >= 0, got {v!r}")
                kw[k] = v
            elif k == "exploration_weights":
                if not isinstance(v, Mapping):
                    errs.append(f"exploration_weights must map arms to non-negative numbers, got {v!r}")
                    continue
                for arm, w in v.items():
                    if arm not in VISIBILITY_ARMS:
                        errs.append(f"exploration_weights: unknown arm {arm!r}; arms: {list(VISIBILITY_ARMS)}")
                    elif isinstance(w, bool) or not isinstance(w, (int, float)) or not math.isfinite(float(w)) or float(w) < 0:
                        errs.append(f"exploration_weights[{arm}] must be a non-negative number, got {w!r}")
                kw[k] = {str(a): float(w) for a, w in v.items() if a in VISIBILITY_ARMS and isinstance(w, (int, float))
                         and not isinstance(w, bool)}
            else:
                if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)):
                    errs.append(f"{k} must be a number, got {v!r}")
                    continue
                kw[k] = float(v)
        if errs:
            raise ValueError("[visibility] settings: " + "; ".join(errs))
        out = cls(**kw)
        errs = out.problems()
        if errs:
            raise ValueError("[visibility] settings: " + "; ".join(errs))
        return out

    def problems(self) -> list[str]:
        errs: list[str] = []
        if self.mode not in VISIBILITY_MODES:
            errs.append(f"mode {self.mode!r}; expected one of {list(VISIBILITY_MODES)}")
        if self.default_arm not in VISIBILITY_ARMS:
            errs.append(f"default_arm {self.default_arm!r}; expected one of {list(VISIBILITY_ARMS)}")
        for k in ("epsilon_start", "epsilon_end", "epsilon_min"):
            if not 0.0 <= float(getattr(self, k)) <= C9_EPSILON_BOUNDS[1]:
                errs.append(f"{k} = {getattr(self, k)} is outside [0, {C9_EPSILON_BOUNDS[1]}]")
        if not 0.5 < float(self.switch_confidence) < 1.0:
            errs.append(f"switch_confidence = {self.switch_confidence} must lie in (0.5, 1)")
        if self.switch_min_rows < 2:
            errs.append(f"switch_min_rows = {self.switch_min_rows} must be >= 2 (a standard error needs two rows)")
        if not C9_TEMPERATURE_BOUNDS[0] <= float(self.temperature) <= C9_TEMPERATURE_BOUNDS[1]:
            errs.append(f"temperature = {self.temperature} is outside {list(C9_TEMPERATURE_BOUNDS)}")
        return errs

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["exploration_weights"] = dict(sorted(dict(self.exploration_weights).items()))
        return d

    @property
    def epsilon_floor(self) -> float:
        """Epsilon never goes below `epsilon_min` or the C9 lower bound."""
        return max(float(self.epsilon_min), C9_EPSILON_BOUNDS[0])

    def scheduled_epsilon(self, block_index: int | None) -> tuple[float, str]:
        """`(epsilon, phase)` for the 1-based `block_index` (None: block 1), before the floor.

        Phases: `hold` (blocks 1..hold), `anneal` (cosine from start to end over the next `anneal` blocks), `end`.
        """
        b = max(1, int(block_index or 1))
        start, end = float(self.epsilon_start), float(self.epsilon_end)
        hold, anneal = int(self.epsilon_hold_blocks), int(self.epsilon_anneal_blocks)
        if b <= hold:
            return start, "hold"
        if anneal > 0 and b <= hold + anneal:
            t = (b - hold) / anneal
            return end + (start - end) * 0.5 * (1.0 + math.cos(math.pi * t)), "anneal"
        return end, "end"

    def exploration_weight(self, arm: str) -> float:
        weights = dict(self.exploration_weights)
        if arm in weights:
            return float(weights[arm])
        return max(weights.values()) if weights else 1.0


def default_visibility_settings() -> VisibilitySettings:
    """The built-in `[visibility]` section (`config.DEFAULT_SECTIONS`)."""
    from .config import DEFAULT_SECTIONS

    return VisibilitySettings.from_mapping(DEFAULT_SECTIONS["visibility"])


# --------------------------------------------------------------------------------------------------
# Context, decisions, observations
# --------------------------------------------------------------------------------------------------


def stratum_bucket(stratum: str) -> int:
    return int(hashlib.sha256(str(stratum).encode("utf-8")).hexdigest(), 16) % STRATUM_BUCKETS


FEATURE_NAMES: tuple[str, ...] = (
    "intercept", *(f"band={b}" for b in BANDS), *(f"task_type={t}" for t in TASK_TYPES),
    "retrieval_top_score", "retrieval_no_match", "parent_prior_outcome", *(f"stratum_bucket={i}" for i in range(STRATUM_BUCKETS)),
)
FEATURE_DIM = len(FEATURE_NAMES)


@dataclass(frozen=True)
class VisibilityContext:
    """Fixed kernel features for visibility control v1 (§B-5)."""

    task_type: str  # "maven" | "frontier_script" | "vek_openjml" | "logprof" | "command" ("composed_maven" counts as maven)
    band: str  # "trivial" | "band" | "hard" | "unknown"
    retrieval_top_score: float  # 0.0 when no match
    retrieval_no_match: bool
    parent_stratum: str = "h0"
    parent_prior_outcome: float = 0.5

    def as_vector(self) -> list[float]:
        """Fixed kernel feature vector (`FEATURE_NAMES`; never altered by C9)."""
        tt = "maven" if self.task_type == "composed_maven" else self.task_type
        bucket = stratum_bucket(self.parent_stratum)
        return [
            1.0,
            *(1.0 if self.band == b else 0.0 for b in BANDS),
            *(1.0 if tt == t else 0.0 for t in TASK_TYPES),
            max(0.0, min(1.0, float(self.retrieval_top_score))),
            1.0 if self.retrieval_no_match else 0.0,
            max(0.0, min(1.0, float(self.parent_prior_outcome))),
            *(1.0 if i == bucket else 0.0 for i in range(STRATUM_BUCKETS)),
        ]


@dataclass(frozen=True)
class VisibilityDecision:
    """Logged run-start visibility choice with exact explicit mixture propensity (P16)."""

    action: str
    propensity: float
    arm_probabilities: Mapping[str, float]
    posterior_means: Mapping[str, float]
    policy_version: str
    c9_version: str
    context: Mapping[str, Any]
    feature_vector: tuple[float, ...] = ()
    seed: int | None = None
    allowed_arms: tuple[str, ...] = VISIBILITY_ARMS
    mode: str = "softmax"
    epsilon: float | None = None
    epsilon_source: str = ""
    default_arm: str | None = None
    block_index: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "propensity": self.propensity,
            "arm_probabilities": dict(self.arm_probabilities),
            "posterior_means": dict(self.posterior_means),
            "policy_version": self.policy_version,
            "c9_version": self.c9_version,
            "context": dict(self.context),
            "feature_vector": list(self.feature_vector),
            "seed": self.seed,
            "allowed_arms": list(self.allowed_arms),
            "mode": self.mode,
            "epsilon": self.epsilon,
            "epsilon_source": self.epsilon_source,
            "default_arm": self.default_arm,
            "block_index": self.block_index,
        }

    def executor_settings(self, *, programs: bool = False) -> dict[str, Any]:
        return arm_to_executor_settings(self.action, programs=programs)


@dataclass(frozen=True)
class VisibilityObservation:
    task_id: str
    group_id: str
    split: SplitKind
    action: str
    propensity: float  # REQUIRED: the logged mixture probability of `action` (in (0, 1])
    context: VisibilityContext
    t0_passed: bool
    hidden_quality: float  # single quality term Q in [0, 1]
    run_cost_usd: float
    stock_cost_usd: float

    def __post_init__(self) -> None:
        p = self.propensity
        if p is None or isinstance(p, bool) or not isinstance(p, (int, float)) or not math.isfinite(float(p)) or not 0.0 < float(p) <= 1.0:
            raise ValueError(f"visibility observation {self.task_id}: explicit propensity in (0, 1] required, got {p!r}")


def compute_visibility_reward(
    *,
    t0_passed: bool,
    hidden_quality: float,
    run_cost_usd: float,
    stock_cost_usd: float,
    lambda_cost: float = DEFAULT_VISIBILITY_LAMBDA,
) -> float:
    """Single quality term reward `R = Q - lambda * C_norm` (§B-5)."""
    q = max(0.0, min(1.0, float(hidden_quality))) if t0_passed else 0.0
    denom = max(float(stock_cost_usd), 1e-4)
    c_norm = max(0.0, float(run_cost_usd) / denom)
    return round(q - lambda_cost * c_norm, 6)


def _solve_ridge(xtx: list[list[float]], xty: list[float]) -> list[float]:
    n = len(xty)
    mat = [row[:] + [xty[i]] for i, row in enumerate(xtx)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(mat[r][col]))
        mat[col], mat[piv] = mat[piv], mat[col]
        denom = mat[col][col]
        if abs(denom) < 1e-12:
            continue
        for j in range(col, n + 1):
            mat[col][j] /= denom
        for r in range(n):
            if r == col:
                continue
            f = mat[r][col]
            if f == 0.0:
                continue
            for j in range(col, n + 1):
                mat[r][j] -= f * mat[col][j]
    return [mat[i][n] for i in range(n)]


class RidgeArmModel:
    """Per-arm ridge regression on the kernel feature vector (outcome model and policy means)."""

    def __init__(self, dim: int = FEATURE_DIM, l2: float = 2.0) -> None:
        self.dim, self.l2 = dim, float(l2)
        self.xtx = {a: [[self.l2 if i == j else 0.0 for j in range(dim)] for i in range(dim)] for a in VISIBILITY_ARMS}
        self.xty = {a: [0.0] * dim for a in VISIBILITY_ARMS}
        self.counts = {a: 0 for a in VISIBILITY_ARMS}
        self._w: dict[str, list[float]] = {}

    def add(self, arm: str, x: Sequence[float], y: float, weight: float = 1.0) -> None:
        xtx, xty = self.xtx[arm], self.xty[arm]
        for i in range(self.dim):
            xty[i] += weight * y * x[i]
            row = xtx[i]
            for j in range(self.dim):
                row[j] += weight * x[i] * x[j]
        self.counts[arm] += 1
        self._w.pop(arm, None)

    def weights(self, arm: str) -> list[float]:
        if self.counts[arm] == 0:
            return [0.0] * self.dim
        if arm not in self._w:
            self._w[arm] = _solve_ridge(self.xtx[arm], self.xty[arm])
        return self._w[arm]

    def predict(self, arm: str, x: Sequence[float]) -> float:
        return sum(w * v for w, v in zip(self.weights(arm), x))


class VisibilityPolicyV1:
    """Run-start visibility policy (§B-5): `default-arm` (decision I) or contextual `softmax` mode.

    Both modes keep the per-arm ridge model (posterior means are logged in every decision); see the module
    docstring for the probability rules, the epsilon schedule and the default-arm switch rule. `settings=None`
    is a `softmax` policy (the behaviour of every policy state recorded before decision I). `block_index` is
    the 1-based index of the block being run; `BlockSnapshot.visibility_policy()` sets it.
    """

    def __init__(
        self,
        *,
        c9: C9VisibilityConfig | None = None,
        lambda_cost: float = DEFAULT_VISIBILITY_LAMBDA,
        l2_reg: float = 2.0,
        enabled: bool = True,
        settings: VisibilitySettings | None = None,
    ) -> None:
        self.c9 = c9 or C9VisibilityConfig(temperature=settings.temperature if settings is not None else DEFAULT_TEMPERATURE)
        self.lambda_cost = float(lambda_cost)
        self.l2_reg = float(l2_reg)
        self.enabled = enabled
        self._model = RidgeArmModel(FEATURE_DIM, l2_reg)
        self.version = "vis-v1:init"
        self.settings = settings
        self.default_arm = settings.default_arm if settings is not None else "none"
        self.block_index: int | None = None
        self.rows: list[dict[str, Any]] = []  # settled task-level rows: arm, reward, propensity, block, task
        self.switch_history: list[dict[str, Any]] = []
        self.last_switch: dict[str, Any] | None = None

    @property
    def mode(self) -> str:
        return self.settings.mode if self.settings is not None else "softmax"

    @property
    def _counts(self) -> dict[str, int]:
        return self._model.counts

    def configure(self, settings: VisibilitySettings) -> "VisibilityPolicyV1":
        """Apply a stream's `[visibility]` settings (execution controls) to this policy; learned state is kept.

        The default arm becomes `settings.default_arm` unless an earlier block-end refit switched it.
        """
        self.settings = settings
        if not self.switch_history:
            self.default_arm = settings.default_arm
        if "temperature" not in self.c9.explicit_keys and self.c9.temperature != settings.temperature:
            self.c9 = replace(self.c9, temperature=settings.temperature)
        return self

    def predict_means(self, ctx: VisibilityContext) -> dict[str, float]:
        x = ctx.as_vector()
        return {a: round(self._model.predict(a, x) + float(self.c9.arm_priors.get(a, 0.0)), 6) for a in VISIBILITY_ARMS}

    def with_c9(self, c9: "C9Coordination | C9VisibilityConfig | None") -> "VisibilityPolicyV1":
        """A COPY whose decisions use `c9` (priors, epsilon, temperature) and record its `c9_version`.

        The learned model (counts, sufficient statistics, rows, default arm, policy version) is copied unchanged;
        the original policy is never modified. `None` returns a plain copy (the policy's own C9).
        """
        vis = c9.visibility if isinstance(c9, C9Coordination) else c9
        clone = copy.copy(self)
        clone._model = copy.deepcopy(self._model)
        clone.rows = copy.deepcopy(self.rows)
        clone.switch_history = copy.deepcopy(self.switch_history)
        clone.last_switch = copy.deepcopy(self.last_switch)
        if vis is not None:
            if not isinstance(vis, C9VisibilityConfig):
                raise TypeError(f"with_c9 expects a C9Coordination or C9VisibilityConfig, got {type(c9).__name__}")
            clone.c9 = vis
        return clone

    @staticmethod
    def _allowed(allowed_arms: Sequence[str] | None) -> tuple[str, ...]:
        if allowed_arms is None:
            return VISIBILITY_ARMS
        if isinstance(allowed_arms, str):
            raise ValueError("allowed_arms must be a sequence of arm names, not a string")
        wanted = set(allowed_arms)
        unknown = sorted(str(a) for a in wanted - set(VISIBILITY_ARMS))
        if unknown:
            raise ValueError(f"unknown visibility arm(s) {unknown}; expected a subset of {VISIBILITY_ARMS}")
        if not wanted:
            raise ValueError("allowed_arms must name at least one visibility arm")
        return tuple(a for a in VISIBILITY_ARMS if a in wanted)

    def epsilon(self) -> tuple[float, str]:
        """`(epsilon, source)` of the next decision.

        Default-arm mode: the scheduled value for `block_index` (`schedule:hold|anneal|end`), replaced by an explicit
        C9 `epsilon` (`c9`), raised to the floor when below it (`+floor`). Softmax mode: the C9 epsilon (`c9` when a
        tree set it, else `c9-default`).
        """
        if self.mode != "default-arm" or self.settings is None:
            return float(self.c9.epsilon), ("c9" if "epsilon" in self.c9.explicit_keys else "c9-default")
        if "epsilon" in self.c9.explicit_keys:
            eps, source = float(self.c9.epsilon), "c9"
        else:
            eps, phase = self.settings.scheduled_epsilon(self.block_index)
            source = f"schedule:{phase}"
        floor = self.settings.epsilon_floor
        if eps < floor:
            eps, source = floor, f"{source}+floor"
        return round(eps, 6), source

    def effective_default(self, arms: Sequence[str]) -> str:
        """The default arm among `arms` (`none`, else the first allowed arm, when the default is not allowed)."""
        if self.default_arm in arms:
            return self.default_arm
        return "none" if "none" in arms else arms[0]

    def _mixture(self, ctx: VisibilityContext, arms: tuple[str, ...]) -> tuple[dict[str, float], dict[str, float], dict[str, Any]]:
        means = self.predict_means(ctx)
        eps, source = self.epsilon()
        info: dict[str, Any] = {"mode": self.mode, "epsilon": eps, "epsilon_source": source,
                                "default_arm": self.effective_default(arms) if self.mode == "default-arm" else None}
        if not self.enabled:
            return {**{a: 0.0 for a in arms}, "none": 1.0}, means, {**info, "epsilon_source": "disabled"}
        if self.mode == "default-arm" and self.settings is not None:
            default = info["default_arm"]
            others = [a for a in arms if a != default]
            if not others:
                return {default: 1.0}, means, {**info, "epsilon_source": f"{source} (single allowed arm)"}
            weights = {a: self.settings.exploration_weight(a) for a in others}
            total = sum(weights.values())
            if total <= 0:
                weights, total = {a: 1.0 for a in others}, float(len(others))
            eps_units = int(round(eps * _PROB_UNITS))
            units = {a: int(round(eps_units * weights[a] / total)) for a in others}
            units[default] = _PROB_UNITS - sum(units.values())
            return {a: units[a] / _PROB_UNITS for a in arms}, means, info
        max_m = max(means[a] for a in arms)
        exps = {a: math.exp((means[a] - max_m) / max(self.c9.temperature, 1e-4)) for a in arms}
        sum_e = sum(exps.values()) or 1.0
        n = len(arms)
        probs = {a: round((1.0 - eps) * (exps[a] / sum_e) + eps / n, 6) for a in arms}
        resid = round(1.0 - sum(probs.values()), 6)
        top_a = max(probs, key=lambda k: probs[k])
        probs[top_a] = round(probs[top_a] + resid, 6)
        return probs, means, info

    def arm_probabilities(self, ctx: VisibilityContext, *, allowed_arms: Sequence[str] | None = None,
                          ) -> tuple[dict[str, float], dict[str, float]]:
        """Return `(exact_mixture_probs, posterior_means)`; probabilities sum to 1 exactly (6 decimals).

        With `allowed_arms`, the mixture is computed over those arms only and the probabilities cover only them.
        A disabled policy always puts probability 1 on `none`.
        """
        probs, means, _info = self._mixture(ctx, self._allowed(allowed_arms))
        return probs, means

    def decide(self, ctx: VisibilityContext, *, seed: int, allowed_arms: Sequence[str] | None = None) -> VisibilityDecision:
        """Sample one run-start arm reproducibly from `seed`; log its exact mixture propensity (P16).

        `allowed_arms` restricts the choice to the arms the caller can execute; the logged
        propensity is then the probability of the executed arm under the restricted mixture.
        """
        arms = self._allowed(allowed_arms)
        probs, means, info = self._mixture(ctx, arms)
        common = dict(arm_probabilities=probs, posterior_means=means, policy_version=self.version,
                      c9_version=self.c9.version_digest(), context=asdict(ctx), feature_vector=tuple(ctx.as_vector()), seed=seed,
                      allowed_arms=arms, mode=info["mode"], epsilon=info["epsilon"], epsilon_source=info["epsilon_source"],
                      default_arm=info["default_arm"], block_index=self.block_index)
        if not self.enabled:
            return VisibilityDecision(action="none", propensity=1.0, **common)
        r = random.Random(seed).random()
        cum = 0.0
        chosen = arms[-1]
        for a in arms:
            cum += probs[a]
            if r <= cum and probs[a] > 0:
                chosen = a
                break
        return VisibilityDecision(action=chosen, propensity=probs[chosen], **common)

    def update_block(self, observations: Sequence[VisibilityObservation], *, block_id: str) -> None:
        """Block-end only update from settled DEV outcomes (P1, P7); in default-arm mode, the switch rule."""
        for obs in observations:
            if obs.split != SplitKind.DEV:
                raise ValueError(f"P1 violation: VisibilityPolicyV1 refused {obs.split.value} observation {obs.task_id}")
            if obs.action not in VISIBILITY_ARMS:
                continue
            r = compute_visibility_reward(t0_passed=obs.t0_passed, hidden_quality=obs.hidden_quality,
                                          run_cost_usd=obs.run_cost_usd, stock_cost_usd=obs.stock_cost_usd,
                                          lambda_cost=self.lambda_cost)
            self._model.add(obs.action, obs.context.as_vector(), r)
            self.rows.append({"task_id": obs.task_id, "arm": obs.action, "reward": r, "propensity": float(obs.propensity),
                              "block": block_id})
        payload: dict[str, Any] = {"block": block_id, "counts": self._model.counts}
        if self.mode == "default-arm" and self.settings is not None:
            self.last_switch = self.switch_decision(block_id)
            if self.last_switch["switched"]:
                self.default_arm = str(self.last_switch["default_after"])
                self.switch_history.append({k: self.last_switch[k] for k in ("block", "default_before", "default_after")})
            payload["default_arm"] = self.default_arm
        digest = sha256_text(canonical_json(payload))[:8]
        self.version = f"vis-v1:{block_id}:{digest}"

    update = update_block

    def arm_estimates(self) -> dict[str, dict[str, Any]]:
        """Per-arm self-normalized importance-weighted (Hajek) mean task-level reward and its standard error."""
        out: dict[str, dict[str, Any]] = {}
        for arm in VISIBILITY_ARMS:
            rows = [r for r in self.rows if r["arm"] == arm]
            n = len(rows)
            if not n:
                out[arm] = {"n": 0, "mean": None, "se": None}
                continue
            w = [1.0 / max(float(r["propensity"]), 1e-9) for r in rows]
            sw = sum(w)
            m = sum(wi * float(r["reward"]) for wi, r in zip(w, rows)) / sw
            se = None
            if n >= 2:
                var = (n / (n - 1)) * sum(wi * wi * (float(r["reward"]) - m) ** 2 for wi, r in zip(w, rows)) / (sw * sw)
                se = math.sqrt(max(0.0, var))
            out[arm] = {"n": n, "mean": round(m, 6), "se": None if se is None else round(se, 6)}
        return out

    def switch_decision(self, block_id: str) -> dict[str, Any]:
        """The block-end default-arm decision (recorded whether or not the default changes)."""
        assert self.settings is not None
        s = self.settings
        z = NormalDist().inv_cdf(float(s.switch_confidence))
        est = self.arm_estimates()
        default = self.default_arm
        d = est[default]
        comparisons: dict[str, dict[str, Any]] = {}
        best: tuple[float, str] | None = None
        for arm in VISIBILITY_ARMS:
            if arm == default:
                continue
            a = est[arm]
            row: dict[str, Any] = {"n": a["n"], "default_n": d["n"]}
            if a["n"] < s.switch_min_rows or d["n"] < s.switch_min_rows:
                row.update(eligible=False, reason=f"too few settled rows (need {s.switch_min_rows} for each arm)")
            else:
                diff = float(a["mean"]) - float(d["mean"])
                se = math.sqrt(float(a["se"] or 0.0) ** 2 + float(d["se"] or 0.0) ** 2)
                lb = diff - z * se
                row.update(diff=round(diff, 6), se=round(se, 6), lower_bound=round(lb, 6), eligible=lb > 0.0,
                           reason="lower bound above 0" if lb > 0.0 else "lower bound not above 0")
                if lb > 0.0 and (best is None or lb > best[0]):
                    best = (lb, arm)
            comparisons[arm] = row
        after = best[1] if best is not None else default
        return {
            "block": block_id, "default_before": default, "default_after": after, "switched": after != default,
            "rule": {"estimator": "hajek-ipw-difference", "confidence": float(s.switch_confidence), "z": round(z, 6),
                     "min_rows": int(s.switch_min_rows)},
            "arms": est, "comparisons": comparisons,
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "enabled": self.enabled,
            "lambda_cost": self.lambda_cost,
            "l2_reg": self.l2_reg,
            "feature_names": list(FEATURE_NAMES),
            "c9": {
                "state_placement": self.c9.state_placement,
                "arm_priors": dict(self.c9.arm_priors),
                "epsilon": self.c9.epsilon,
                "temperature": self.c9.temperature,
            },
            "counts": dict(self._model.counts),
            "xtx": self._model.xtx,
            "xty": self._model.xty,
            "mode": self.mode,
            "settings": self.settings.to_dict() if self.settings is not None else None,
            "default_arm": self.default_arm,
            "rows": [dict(r) for r in self.rows],
            "switch_history": [dict(r) for r in self.switch_history],
            "last_switch": dict(self.last_switch) if self.last_switch is not None else None,
        }

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "VisibilityPolicyV1":
        c9_raw = d.get("c9") or {}
        # A saved `state_placement` is ignored: placement is the fixed kernel setting.
        c9 = C9VisibilityConfig(
            arm_priors=dict(c9_raw.get("arm_priors") or {a: 0.0 for a in VISIBILITY_ARMS}),
            epsilon=float(c9_raw.get("epsilon", DEFAULT_EXPLORATION_EPSILON)),
            temperature=float(c9_raw.get("temperature", DEFAULT_TEMPERATURE)),
        )
        # A state without `settings` predates decision I: a softmax policy.
        settings = VisibilitySettings.from_mapping(d["settings"]) if d.get("settings") else None
        pol = cls(c9=c9, lambda_cost=float(d.get("lambda_cost", DEFAULT_VISIBILITY_LAMBDA)),
                  l2_reg=float(d.get("l2_reg", 2.0)), enabled=bool(d.get("enabled", True)), settings=settings)
        pol.version = str(d.get("version", "vis-v1:loaded"))
        pol.default_arm = str(d.get("default_arm") or pol.default_arm)
        pol.rows = [dict(r) for r in d.get("rows") or ()]
        pol.switch_history = [dict(r) for r in d.get("switch_history") or ()]
        pol.last_switch = dict(d["last_switch"]) if d.get("last_switch") else None
        saved = list(d.get("feature_names") or [])
        if saved == list(FEATURE_NAMES) and "xtx" in d and "xty" in d:
            pol._model.counts = {a: int((d.get("counts") or {}).get(a, 0)) for a in VISIBILITY_ARMS}
            pol._model.xtx = {a: [[float(v) for v in row] for row in d["xtx"][a]] for a in VISIBILITY_ARMS}
            pol._model.xty = {a: [float(v) for v in d["xty"][a]] for a in VISIBILITY_ARMS}
        elif saved and set(saved) <= set(FEATURE_NAMES) and len(set(saved)) == len(saved) and "xtx" in d and "xty" in d:
            # New features (e.g. a new task type) were 0 in every earlier row: the sufficient statistics carry over
            # exactly into their positions; the new rows and columns hold only the ridge penalty.
            idx = [FEATURE_NAMES.index(n) for n in saved]
            pol._model.counts = {a: int((d.get("counts") or {}).get(a, 0)) for a in VISIBILITY_ARMS}
            for a in VISIBILITY_ARMS:
                xtx = [[pol.l2_reg if i == j else 0.0 for j in range(FEATURE_DIM)] for i in range(FEATURE_DIM)]
                xty = [0.0] * FEATURE_DIM
                for i_old, i_new in enumerate(idx):
                    xty[i_new] = float(d["xty"][a][i_old])
                    for j_old, j_new in enumerate(idx):
                        xtx[i_new][j_new] = float(d["xtx"][a][i_old][j_old])
                pol._model.xtx[a], pol._model.xty[a] = xtx, xty
            pol.version = f"{pol.version}:features-migrated"
        else:
            pol.version = f"{pol.version}:reset-feature-change"
        return pol


# --------------------------------------------------------------------------------------------------
# Offline direct-method evaluation on the recorded RQ-A1 and experience 2x2 runs
# --------------------------------------------------------------------------------------------------

# (study, recorded arm) -> v1 action, with the reason. Every other recorded arm is outside the v1
# action set and is excluded (and counted), never relabelled.
RECORDED_ARM_TO_V1: Mapping[tuple[str, str], tuple[str, str]] = {
    ("rqa1", "no_views"): ("none", "evoh-views with the no_views arm renders nothing and exposes no evoh tools: "
                                   "the model's input is the stock input"),
    ("rqa1", "hybrid"): ("view", "the v1 `view` action is the hybrid arm (arm_to_executor_settings)"),
    ("experience", "stock"): ("none", "profile stock"),
    ("experience", "views"): ("view", "evoh-views + hybrid"),
    ("experience", "memory_exp"): ("lessons", "evoh-memory with the arm's experience store"),
    ("experience", "views_exp"): ("view+lessons", "evoh-views + hybrid with the experience block"),
}
# Kept for older callers: recorded arm name -> v1 action (only unambiguous arms).
PHASE4_ARM_TO_VISIBILITY: Mapping[str, str] = {arm: v1 for (_s, arm), (v1, _why) in RECORDED_ARM_TO_V1.items()}
OFFLINE_STUDIES = ("rqa1", "experience")


def _task_covariates(assignment_dirs: Sequence[Path] = ()) -> dict[str, dict[str, Any]]:
    """Pre-treatment task covariates (band and source) from frozen assignment directories (manifest and addenda
    `*.json`), passed explicitly; none given: no covariates (band `unknown`, source from the task id)."""
    out: dict[str, dict[str, Any]] = {}
    for assignment_dir in assignment_dirs:
        for path in sorted(Path(assignment_dir).glob("*.json")):
            try:
                doc = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            for a in doc.get("assignments") or ():
                for tid in a.get("task_ids") or ():
                    out.setdefault(str(tid), {"band": a.get("band"), "source": a.get("source")})
    return out


def offline_context(entry: RegistryEntry, covariates: Mapping[str, Mapping[str, Any]]) -> VisibilityContext:
    """Pre-treatment context of a recorded run (never post-treatment fields such as `injected_ids`).

    Phase 4 started every run from H0 (stratum `h0`, no prior outcome). The retrieval no-match flag
    is the store state known before the run: no store in RQ-A1, an empty store in the experience
    study's first block, a non-empty block snapshot afterwards. The retrieval score itself was not
    recorded pre-treatment, so it is the constant 0.
    """
    cov = covariates.get(entry.task_id) or {}
    source = str(cov.get("source") or (entry.task_id.split("-")[1] if "-" in entry.task_id else ""))
    band = str(cov.get("band") or "unknown")
    block = int((entry.metadata or {}).get("block") or 0)
    no_match = entry.primary_study != "experience" or block == 0
    return VisibilityContext(task_type="logprof" if source == "logprof" else "maven", band=band,
                             retrieval_top_score=0.0, retrieval_no_match=no_match, parent_stratum="h0", parent_prior_outcome=0.5)


def _quality(e: RegistryEntry) -> float:
    q = float(e.f2p_fraction) if e.f2p_fraction is not None else (1.0 if e.hidden_passed else 0.0)
    if (e.p2p_regressions or 0) > 0:
        q = max(0.0, q - 0.5 * int(e.p2p_regressions or 0))
    return q


def _percentile_ci(vals: Sequence[float]) -> list[float]:
    s = sorted(vals)
    if not s:
        return [0.0, 0.0]
    return [round(s[int(0.025 * (len(s) - 1))], 4), round(s[int(0.975 * (len(s) - 1))], 4)]


def evaluate_visibility_offline_dm(
    registry_entries: Sequence[RegistryEntry],
    *,
    lambda_cost: float = DEFAULT_VISIBILITY_LAMBDA,
    seed: int = 71,
    n_boot: int = 1000,
    l2: float = 2.0,
    covariates: Mapping[str, Mapping[str, Any]] | None = None,
    assignment_dirs: Sequence[Path] = (),
) -> dict[str, Any]:
    """Direct-method offline estimate of run-start visibility policies (B-5; Phase 7 L3).

    Outcome model: one ridge regression per v1 arm on the pre-treatment kernel features, fitted with
    leave-task-out cross-fitting (the prediction for a task never uses that task's runs). Policies:
    each fixed arm, the v1 contextual policy (softmax + epsilon, trained on the other tasks with the
    default C9) and its greedy version. Value = mean over evaluation tasks of the cross-fitted
    prediction for the policy's (expected) action. Intervals: 95% percentile bootstrap over tasks.
    Also reported: the observed-cell value (each task's own mean reward for the chosen arm, where the
    factorial design observed it), which does not depend on the outcome model. Task covariates come from
    `covariates`, else from the explicitly passed `assignment_dirs` (none: no covariates).
    """
    cov = covariates if covariates is not None else _task_covariates(assignment_dirs)
    excluded: dict[str, int] = {}
    rows: list[dict[str, Any]] = []
    for e in registry_entries:
        if e.primary_study not in OFFLINE_STUDIES or e.split != SplitKind.DEV.value:
            continue
        key = (e.primary_study, e.arm)
        if key not in RECORDED_ARM_TO_V1:
            excluded[f"{e.primary_study}/{e.arm}"] = excluded.get(f"{e.primary_study}/{e.arm}", 0) + 1
            continue
        if e.hidden_passed is None or e.cost_usd is None:
            excluded[f"{e.primary_study}/{e.arm}:unlabelled"] = excluded.get(f"{e.primary_study}/{e.arm}:unlabelled", 0) + 1
            continue
        rows.append({"entry": e, "action": RECORDED_ARM_TO_V1[key][0], "ctx": offline_context(e, cov)})
    stock_costs: dict[str, list[float]] = {}
    for r in rows:
        e = r["entry"]
        if r["action"] == "none" and e.cost_usd and e.cost_usd > 0:
            stock_costs.setdefault(e.task_id, []).append(float(e.cost_usd))
    all_stock = [c for cs in stock_costs.values() for c in cs]
    default_stock = (sum(all_stock) / len(all_stock)) if all_stock else 0.04
    for r in rows:
        e = r["entry"]
        sc = sum(stock_costs[e.task_id]) / len(stock_costs[e.task_id]) if e.task_id in stock_costs else default_stock
        r["reward"] = compute_visibility_reward(t0_passed=bool(e.t0_passed), hidden_quality=_quality(e),
                                                run_cost_usd=float(e.cost_usd or 0.0), stock_cost_usd=sc, lambda_cost=lambda_cost)
        r["x"] = r["ctx"].as_vector()

    tasks = sorted({r["entry"].task_id for r in rows})
    groups = sorted({r["entry"].group_id for r in rows})
    # Evaluation population: one decision context per task, from the experience study (all four
    # arms observed there); tasks only in RQ-A1 use their RQ-A1 context.
    eval_ctx: dict[str, VisibilityContext] = {}
    for r in sorted(rows, key=lambda r: (r["entry"].primary_study != "experience", r["entry"].run_id)):
        eval_ctx.setdefault(r["entry"].task_id, r["ctx"])
    observed: dict[tuple[str, str], list[float]] = {}
    for r in rows:
        observed.setdefault((r["entry"].task_id, r["action"]), []).append(r["reward"])

    per_task: dict[str, dict[str, Any]] = {}
    for t in tasks:
        model = RidgeArmModel(FEATURE_DIM, l2)
        pol = VisibilityPolicyV1(lambda_cost=lambda_cost, l2_reg=l2)
        train = [r for r in rows if r["entry"].task_id != t]
        for r in train:
            model.add(r["action"], r["x"], r["reward"])
        pol.update_block([VisibilityObservation(r["entry"].task_id, r["entry"].group_id, SplitKind.DEV, r["action"], 1.0, r["ctx"],
                                                bool(r["entry"].t0_passed), _quality(r["entry"]), float(r["entry"].cost_usd or 0.0),
                                                (sum(stock_costs[r["entry"].task_id]) / len(stock_costs[r["entry"].task_id])
                                                 if r["entry"].task_id in stock_costs else default_stock))
                          for r in train], block_id=f"lto-{t}")
        x = eval_ctx[t].as_vector()
        mu = {a: model.predict(a, x) for a in VISIBILITY_ARMS}
        probs, means = pol.arm_probabilities(eval_ctx[t])
        greedy = max(VISIBILITY_ARMS, key=lambda a: (means[a], -VISIBILITY_ARMS.index(a)))
        obs_mean = {a: (sum(observed[(t, a)]) / len(observed[(t, a)])) for a in VISIBILITY_ARMS if (t, a) in observed}
        per_task[t] = {
            "mu": mu, "probs": probs, "greedy": greedy, "observed": obs_mean,
            "dm": {**{f"fixed:{a}": mu[a] for a in VISIBILITY_ARMS},
                   "learned:contextual-v1": sum(probs[a] * mu[a] for a in VISIBILITY_ARMS),
                   "learned:greedy": mu[greedy]},
        }
        full_obs = all(a in obs_mean for a in VISIBILITY_ARMS)
        per_task[t]["obs"] = {**{f"fixed:{a}": obs_mean.get(a) for a in VISIBILITY_ARMS},
                              "learned:contextual-v1": sum(probs[a] * obs_mean[a] for a in VISIBILITY_ARMS) if full_obs else None,
                              "learned:greedy": obs_mean.get(greedy)}

    policy_names = [*(f"fixed:{a}" for a in VISIBILITY_ARMS), "learned:contextual-v1", "learned:greedy"]
    rng = random.Random(seed)
    boots = [[tasks[rng.randrange(len(tasks))] for _ in tasks] for _ in range(n_boot)] if tasks else []
    policies: dict[str, dict[str, Any]] = {}
    for name in policy_names:
        dm_vals = [per_task[t]["dm"][name] for t in tasks]
        obs_tasks = [t for t in tasks if per_task[t]["obs"][name] is not None]
        obs_vals = [per_task[t]["obs"][name] for t in obs_tasks]
        dm_boot = [sum(per_task[t]["dm"][name] for t in b) / len(b) for b in boots]
        diff_boot = [sum(per_task[t]["dm"][name] - per_task[t]["dm"]["fixed:none"] for t in b) / len(b) for b in boots]
        obs_boot = []
        for b in boots:
            vals = [per_task[t]["obs"][name] for t in b if per_task[t]["obs"][name] is not None]
            if vals:
                obs_boot.append(sum(vals) / len(vals))
        policies[name] = {
            "n_tasks": len(dm_vals),
            "dm_mean_reward": round(sum(dm_vals) / max(1, len(dm_vals)), 4),
            "ci_95": _percentile_ci(dm_boot),
            "dm_minus_none": round(sum(per_task[t]["dm"][name] - per_task[t]["dm"]["fixed:none"] for t in tasks) / max(1, len(tasks)), 4),
            "dm_minus_none_ci_95": _percentile_ci(diff_boot),
            "observed_n_tasks": len(obs_vals),
            "observed_mean_reward": round(sum(obs_vals) / len(obs_vals), 4) if obs_vals else None,
            "observed_ci_95": _percentile_ci(obs_boot) if obs_boot else None,
        }
    policies["learned:contextual-v1"]["mean_arm_probabilities"] = {
        a: round(sum(per_task[t]["probs"][a] for t in tasks) / max(1, len(tasks)), 4) for a in VISIBILITY_ARMS}
    greedy_counts: dict[str, int] = {}
    for t in tasks:
        greedy_counts[per_task[t]["greedy"]] = greedy_counts.get(per_task[t]["greedy"], 0) + 1
    policies["learned:greedy"]["arm_choices"] = dict(sorted(greedy_counts.items()))
    policies["learned:contextual-v1"]["arm_choices"] = dict(sorted(greedy_counts.items()))

    best_fixed = max(VISIBILITY_ARMS, key=lambda a: policies[f"fixed:{a}"]["dm_mean_reward"])
    learned = policies["learned:contextual-v1"]
    noop = learned["dm_minus_none_ci_95"][0] <= 0.0
    recommended = "none" if noop and policies[f"fixed:{best_fixed}"]["dm_minus_none_ci_95"][0] <= 0.0 else best_fixed
    return {
        "n_runs_evaluated": len(rows),
        "n_tasks": len(tasks),
        "n_groups": len(groups),
        "lambda_cost": lambda_cost,
        "policies": policies,
        "best_fixed_arm": best_fixed,
        "noop_default_acceptable": noop,
        "recommended_default": recommended,
        "excluded_runs_by_arm": dict(sorted(excluded.items())),
        "arm_mapping": {f"{s}/{a}": {"v1_action": v, "why": why} for (s, a), (v, why) in RECORDED_ARM_TO_V1.items()},
        "context_features": list(FEATURE_NAMES),
        "context_source": "pre-treatment only: assignment band and source, store state at block start (experience block > 0), "
                          "stratum h0 and neutral prior (Phase 4 ran H0); never injected or recalled ids",
        "outcome_model": {"kind": "per-arm ridge", "l2": l2, "cross_fitting": "leave-task-out", "bootstrap": f"{n_boot} task resamples, "
                          "cross-fitted predictions held fixed"},
        "caveat": (
            "Phase 4 RQ-A1 and Experience 2x2 rendered per-turn state into the system prompt; v1 places it after the history "
            "(p4b's after-history placement covers only 4 tasks). The factorial design observed arms deterministically (no "
            "randomized propensities), and both studies ran H0 only, so stratum and prior-outcome features are constant. "
            "DM values of the learned policies are optimistic: the same cross-fitted outcome model chooses and scores their "
            "actions, so compare them with the observed-cell values, which do not use the model. "
            "The offline DM estimate is indicative only (acceptance level 3); a no-op policy is an acceptable result."
        ),
    }


def write_visibility_offline_report(out_dir: Path, *, registry_entries: Sequence[RegistryEntry] | None = None,
                                    lambda_cost: float = DEFAULT_VISIBILITY_LAMBDA, n_boot: int = 1000,
                                    assignment_dirs: Sequence[Path] = (), registry_roots: Sequence[Path] | None = None,
                                    manifests: Sequence[Path] | None = None) -> dict[str, Any]:
    """Run the offline evaluation on a recorded registry (read-only) and write JSON + a short README into `out_dir`.

    Without `registry_entries`, the registry is built from `registry_roots` and `manifests` (default: the
    configuration's `[paths] registry_roots` and `manifests`). Task covariates come from `assignment_dirs`.
    """
    if registry_entries is None:
        from .registry import build_default_registry

        registry_entries = build_default_registry(roots=registry_roots, manifest_paths=manifests).entries()
    res = evaluate_visibility_offline_dm(registry_entries, lambda_cost=lambda_cost, n_boot=n_boot, assignment_dirs=assignment_dirs)
    res["assignment_dirs"] = [str(Path(p).resolve()) for p in assignment_dirs]
    res["generated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "visibility_offline.json").write_text(json.dumps(res, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    lines = ["# Visibility control v1: offline direct-method evaluation", "",
             f"Runs: {res['n_runs_evaluated']} from {res['n_tasks']} tasks ({res['n_groups']} groups); lambda = {res['lambda_cost']}.",
             f"Excluded (outside the v1 action set or unlabelled): {res['excluded_runs_by_arm']}.", "",
             "| policy | DM mean reward [95% CI] | minus `none` [95% CI] | observed-cell mean [95% CI] (n) |", "|---|---|---|---|"]
    for name, p in res["policies"].items():
        lines.append(f"| {name} | {p['dm_mean_reward']} {p['ci_95']} | {p['dm_minus_none']} {p['dm_minus_none_ci_95']} | "
                     f"{p['observed_mean_reward']} {p['observed_ci_95']} ({p['observed_n_tasks']}) |")
    lines += ["", f"Best fixed arm: `{res['best_fixed_arm']}`. No-op acceptable: {res['noop_default_acceptable']}. "
              f"Recommended default: `{res['recommended_default']}`.", "", f"Caveat: {res['caveat']}", ""]
    (out / "README.md").write_text("\n".join(lines), encoding="utf-8")
    return res


def main(argv: Sequence[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="python -m core.visibility_control")
    sub = ap.add_subparsers(dest="cmd", required=True)
    o = sub.add_parser("offline-eval", help="Direct-method offline evaluation on recorded RQ-A1 + experience 2x2 runs")
    o.add_argument("--out", type=Path, required=True, help="output directory (visibility_offline.json, README.md)")
    o.add_argument("--assignment-dir", type=Path, action="append", default=[],
                   help="frozen assignment directory (manifest and addenda *.json) giving task band and source (repeatable)")
    o.add_argument("--registry-root", type=Path, action="append", default=None,
                   help="recorded-run root (repeatable; default [paths] registry_roots)")
    o.add_argument("--manifest", type=Path, action="append", default=None,
                   help="split manifest, then its addenda (repeatable; default [paths] manifests)")
    o.add_argument("--lambda-cost", type=float, default=DEFAULT_VISIBILITY_LAMBDA)
    o.add_argument("--n-boot", type=int, default=1000)
    a = ap.parse_args(argv)
    res = write_visibility_offline_report(a.out, lambda_cost=a.lambda_cost, n_boot=a.n_boot, assignment_dirs=a.assignment_dir,
                                          registry_roots=a.registry_root, manifests=a.manifest)
    print(json.dumps({k: res[k] for k in ("n_runs_evaluated", "n_tasks", "best_fixed_arm", "noop_default_acceptable",
                                          "recommended_default", "excluded_runs_by_arm")}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

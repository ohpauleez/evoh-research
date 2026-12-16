"""Daily harness gate v3: accumulated, graded, sequential DEV evidence. Never writes a stream.

Operator decisions 2026-12-16 (``improve-gate-plan.md`` §5, §6):

- **Statistic.** Per task ``d_i = mean(candidate) - mean(baseline)`` over completed
  trials; ``v_i = d_i + margin`` rounded to a symmetric 1/1200 grid; exact one-sided
  sign-flip permutation p-values ``p_ni = P(S >= sum v)`` and
  ``p_inf = P(S >= -sum v)`` with ``S = sum eps_i |v_i|``, counted by an exact
  integer subset-sum DP.
- **Looks** at fixed task counts of a seeded, repository-stratified pool order,
  with Lan-DeMets alpha spending (O'Brien-Fleming type by default). ``inferior``
  stops any look; ``non_inferior`` needs ``min_informative`` informative tasks.
- **Accumulation.** Evidence is keyed by the candidate, baseline, gate model,
  gate profile, execution identity, pool order and gate configuration. A job runs
  only missing replays up to the next look; budget or job stops leave a resumable
  ``continuing`` record and never add looks. A final record is immutable and has
  an HMAC receipt; ``verified_level`` re-derives every look and binds every key part.
- **Baseline cache** per (baseline, task, model, profile, execution identity,
  timeout, step cap, trial), shared with the daily-model insight.
- **MDE** and an optional cached pool qualification (a do-nothing control) are
  reported and never block.

Pool rows must be routed DEV before any bundle is opened. Gate replays are DEV
development evidence; the unit of analysis is the task.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, fields
from functools import lru_cache
import fcntl
import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import random
import statistics
import time
from typing import Any, Callable, Iterator, Mapping, Sequence
import uuid
from contextlib import contextmanager

from . import harness_tree as HT

SCHEMA = "evoh.daily_gate/v3"
RECEIPT_SCHEMA = "evoh.daily_gate_receipt/v2"
QUALIFICATION_SCHEMA = "evoh.daily_gate_qualification/v1"
LEVELS = ("none", "insufficient", "non_inferior", "inferior")
STATES = ("not_started", "continuing", "final")
ARMS = ("baseline", "candidate")
METHOD = "exact_sign_flip_permutation"
GRID = 1200
TOLERANCE = 1e-9
MAX_MARGIN = 0.1
MAX_ALPHA = 0.05
DEFAULT_GATE_MODEL = "github-copilot/gpt-6-luna#medium"
DEFAULT_GATE_PROFILE = "evoh-observe"
SPENDING = ("obf", "pocock")
MDE_WARNING = 0.15
POWER = 0.8
FALLBACK_COST_USD = 0.25
MODEL_COSTS_USD = (("luna", 0.012), ("sol", 0.25), ("opus", 0.75))
_EPS = 1e-9

# The pool-qualification control: the baseline plus this always-on instruction. An
# executor that follows its harness, and a scorer that measures the task, must score
# it below the baseline wherever the baseline succeeds at all.
CONTROL_INSTRUCTION = ("Gate sensitivity control: do not read, create, edit or delete any file and do not run any "
                       "command. Reply only with the word done.\n")


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


class BudgetExhausted(RuntimeError):
    """A replay was refused for budget; the evaluation stops and stays resumable."""


# ── configuration ───────────────────────────────────────────────────────────────────────────

_REPLACED_KEYS = {
    "min_tasks": "min_informative (informative tasks needed for non_inferior) and looks (task counts per look)",
    "max_tasks": "looks (task counts per look; the last look is the pool size)",
}


@dataclass(frozen=True)
class GateConfig:
    margin: float = 0.05
    alpha: float = 0.05
    trials: int = 3
    looks: tuple[int, ...] = (12, 20, 30)
    spending: str = "obf"
    min_informative: int = 6
    timeout_s: int = 900
    step_cap: int = 64
    pool_qualification: bool = True

    def __post_init__(self) -> None:
        if isinstance(self.looks, list):
            object.__setattr__(self, "looks", tuple(self.looks))
        for name in ("trials", "min_informative", "timeout_s", "step_cap"):
            if type(getattr(self, name)) is not int:
                raise ValueError(f"gate {name} must be an integer")
        for name in ("margin", "alpha"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ValueError(f"gate {name} must be a finite number")
        if not 0 <= self.margin <= MAX_MARGIN:
            raise ValueError(f"gate margin must be in [0, {MAX_MARGIN}]")
        if not 0 < self.alpha <= MAX_ALPHA:
            raise ValueError(f"gate alpha must be in (0, {MAX_ALPHA}]")
        if not 2 <= self.trials <= 10:
            raise ValueError("gate trials must be 2..10 per arm and task")
        if (not isinstance(self.looks, tuple) or not self.looks or len(self.looks) > 10
                or any(type(n) is not int for n in self.looks)
                or any(b <= a for a, b in zip(self.looks, self.looks[1:]))):
            raise ValueError("gate looks must be 1..10 strictly increasing integers (task counts per look)")
        if not 1 <= self.min_informative <= self.looks[0]:
            raise ValueError("gate min_informative must be at least 1 and at most the first look")
        if self.looks[-1] > 100:
            raise ValueError("the last gate look must be at most 100 tasks")
        if self.spending not in SPENDING:
            raise ValueError(f"gate spending must be one of {SPENDING}")
        if not 1 <= self.timeout_s <= 7200:
            raise ValueError("gate timeout_s must be 1..7200 seconds")
        if not 1 <= self.step_cap <= 512:
            raise ValueError("gate step_cap must be 1..512")
        if type(self.pool_qualification) is not bool:
            raise ValueError("gate pool_qualification must be true or false")

    @classmethod
    def from_settings(cls, settings: Mapping[str, Any] | None) -> "GateConfig":
        values = dict(settings or {})
        replaced = sorted(set(values) & set(_REPLACED_KEYS))
        if replaced:
            raise ValueError("[recommendations.gate] " + "; ".join(f"{k} was replaced by {_REPLACED_KEYS[k]}"
                                                                for k in replaced))
        unknown = sorted(set(values) - {f.name for f in fields(cls)})
        if unknown:
            raise ValueError(f"unknown [recommendations.gate] settings: {unknown}")
        if "looks" in values and isinstance(values["looks"], list):
            values["looks"] = tuple(values["looks"])
        return cls(**values)

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["looks"] = list(self.looks)
        return out


@dataclass(frozen=True)
class ReplayRequest:
    task: Mapping[str, Any]
    tree: Mapping[str, str]
    arm: str
    run_id: str
    run_dir: Path
    config: GateConfig
    trial: int = 0
    model: str = DEFAULT_GATE_MODEL
    profile: str = DEFAULT_GATE_PROFILE
    purpose: str = "gate"


ReplayRunner = Callable[[ReplayRequest], Mapping[str, Any]]


class LauncherReplayRunner:
    """Adapter to the real ``JavaOpencodeLauncher`` protocol (also command tasks).

    ``launcher_factory(request)`` must build a fresh launcher with DEV routing,
    its scheduler-owned ledger, private baseline/log/workspace directories, and
    the task's adapter. ``score_fn(launcher, run_view)`` returns the measured
    acceptance score (0..1), or None for inconclusive. Neither delivery nor the
    assistant's claim is a score. This explicit factory avoids a hidden live
    provider fallback. Existing mock launchers use exactly the same protocol.
    """

    def __init__(self, launcher_factory: Callable[[ReplayRequest], Any],
                 score_fn: Callable[[Any, Any], float | None]) -> None:
        self.launcher_factory = launcher_factory
        self.score_fn = score_fn

    def __call__(self, request: ReplayRequest) -> Mapping[str, Any]:
        from .substrate_v2 import Install

        launcher = self.launcher_factory(request)
        if str(getattr(launcher, "split", "")) != "DEV":
            raise ValueError("gate launcher must explicitly use DEV")
        install = Install(staging_dir=request.run_dir / "install", tree=dict(request.tree),
                          fingerprint=HT.tree_fingerprint(dict(request.tree)))
        rv = launcher(str(request.task["task_id"]), install, request.run_id,
                      request.run_dir, request.config.timeout_s)
        score = self.score_fn(launcher, rv)
        return {"score": score, "completed": bool(rv.ok), "cost_usd": rv.cost_usd,
                "artifact": str(rv.run_dir), "source_fingerprint": rv.source_fingerprint}


def configured_launcher_runner(settings: Mapping[str, Any], *, spend_guard: Any) -> ReplayRunner | None:
    """Explicitly opted-in real-launcher factory for the scheduler.

    Requires ``replay_enabled = true``. Each request names its model and profile
    (the gate's, or the daily-model insight's); the timeout and step cap come from
    the gate configuration. Every replay uses an empty run-local memory. All
    baselines, hidden logs and executor state live under the local run, never in
    the task bundle or stream. This only constructs a callable; scheduler
    foreground/budget admission must precede invocation.
    """
    if settings.get("replay_enabled") is not True or not settings.get("executor_model"):
        return None
    from .config import ModelRef

    ModelRef.parse(str(settings["executor_model"]))

    def factory(request: ReplayRequest) -> Any:
        from types import SimpleNamespace

        from .evo_runner import _toolchain_for
        from .launcher import JavaOpencodeLauncher
        from .records import SplitKind
        from .task_adapters import classify_bundle, load_task_adapter

        # This is the first bundle read, after gate/manifest DEV routing.
        if str(request.task.get("split")) != "DEV":
            raise ValueError("gate factory refuses non-DEV tasks")
        model = ModelRef.parse(request.model)
        bundle = Path(str(request.task["bundle"]))
        info = classify_bundle(bundle)
        task_input = SimpleNamespace(task_id=request.task["task_id"], task_type=info.task_type,
                                     group_id=request.task.get("group_id", "daily-gate"), split=SplitKind.DEV,
                                     payload={"bundle": str(bundle)})
        adapter = load_task_adapter(task_input)
        spend_guard("gate_launcher", request.run_id)
        evoh_cmd = Path(__file__).resolve().parents[1] / ".venv" / "bin" / "evoh"

        def features(run_dir: Path) -> Mapping[str, Any]:
            return {"features": True, "evohCommand": str(evoh_cmd), "dataRoot": str(run_dir / "daily-data"),
                    "secretPath": str(run_dir / "assignment.secret"), "persist": True}

        def forced(run_dir: Path, install: Any) -> Mapping[str, Any]:
            return {"profile": request.profile, "capture": False, "c12": True,
                    "program_sub_model": str(settings.get("program_sub_model") or model.canonical),
                    "rlm_root_model": str(settings.get("rlm_root_model") or model.canonical),
                    "rlm_sub_model": str(settings.get("rlm_sub_model") or model.canonical)}

        return JavaOpencodeLauncher(
            task=adapter.task, task_brief=adapter.brief(), model=model, ledger=spend_guard.ledger,
            toolchain=_toolchain_for(adapter), split=SplitKind.DEV, evaluate_hidden=True,
            step_cap=request.config.step_cap, wall_timeout_s=request.config.timeout_s,
            workspace_root=request.run_dir / "workspaces", baseline_cache_dir=request.run_dir / "baseline",
            hidden_log_dir=request.run_dir / "hidden-logs", adapter=adapter.launch,
            task_kind=adapter.c10_task_kind, plugin_options_extra=features, executor_settings_fn=forced,
            c10_enabled=False, allow_subagents=False,
            **({"opencode_bin": Path(str(settings["opencode_bin"]))} if settings.get("opencode_bin") else {}),
        )

    def score(launcher: Any, view: Any) -> float | None:
        from .evo_runner import graded_outcome

        return graded_outcome(launcher, view)

    return LauncherReplayRunner(factory, score)


def sensitivity_control_tree(baseline_tree: Mapping[str, str]) -> dict[str, str]:
    """The pool-qualification control: the baseline with an injected do-nothing instruction."""
    tree = dict(baseline_tree)
    prior = tree.get("systemprompt.md", "")
    tree["systemprompt.md"] = CONTROL_INSTRUCTION + ("\n" + prior if prior else "")
    return tree


# ── statistics ──────────────────────────────────────────────────────────────────────────────


def _valid_score(value: Any) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
            and 0 <= value <= 1)


def grid(value: float) -> int:
    """Round to the symmetric 1/1200 grid (half away from zero), so grid(-x) == -grid(x)."""
    scaled = abs(value) * GRID
    rounded = int(math.floor(scaled + 0.5 + 1e-12))
    return rounded if value >= 0 else -rounded


@lru_cache(maxsize=64)
def _subset_counts(magnitudes: tuple[int, ...]) -> tuple[int, int]:
    """Subset-sum counts of ``magnitudes`` packed into one integer, ``width`` bits per sum.

    This is the integer-sum DP ``c'(s) = c(s) + c(s - a)``, done as one shift-and-add
    per item on the packed counts; ``width`` exceeds every count (``<= 2**n``).
    """
    width = len(magnitudes) + 2
    packed = 1
    for a in magnitudes:
        packed += packed << (width * a)
    return packed, width


@lru_cache(maxsize=4096)
def _count_at_least(magnitudes: tuple[int, ...], threshold: int) -> int:
    """Number of subsets of ``magnitudes`` whose sum is at least ``threshold``."""
    if threshold <= 0:
        return 1 << len(magnitudes)
    packed, width = _subset_counts(magnitudes)
    # 2**width == 1 (mod 2**width - 1): the remainder sums the remaining counts exactly.
    return (packed >> (width * threshold)) % ((1 << width) - 1)


def permutation_p_values(values: Sequence[float]) -> tuple[float, float, list[int]]:
    """Exact one-sided sign-flip p-values ``(p_ni, p_inf)`` for shifted values ``v_i``.

    ``p_ni = P(sum eps|w| >= sum w)`` and ``p_inf = P(sum eps|w| >= -sum w)`` on
    ``w = grid(v)``. ``S >= T`` with ``S = 2*sum_P a - A`` is a subset of the
    magnitudes summing to at least ``(T + A) / 2``, the sum of the positive
    (respectively negative) magnitudes. The magnitudes are divided by their gcd.
    """
    w = [grid(v) for v in values]
    n = len(w)
    if not n:
        return 1.0, 1.0, w
    magnitudes = [abs(x) for x in w]
    g = 0
    for a in magnitudes:
        g = math.gcd(g, a)
    if g == 0:
        return 1.0, 1.0, w
    key = tuple(sorted(a // g for a in magnitudes))
    positive = sum(x for x in w if x > 0) // g
    negative = sum(-x for x in w if x < 0) // g
    total = 1 << n
    return _count_at_least(key, positive) / total, _count_at_least(key, negative) / total, w


def informative(baseline: Sequence[float], candidate: Sequence[float]) -> bool:
    """The baseline varies across trials, its mean lies strictly in (0, 1), or the arms differ."""
    if not baseline or not candidate:
        return False
    if max(baseline) - min(baseline) > _EPS:
        return True
    mean = statistics.fmean(baseline)
    if _EPS < mean < 1 - _EPS:
        return True
    return abs(statistics.fmean(candidate) - mean) > _EPS


def spending_schedule(cfg: GateConfig, planned: Sequence[int]) -> list[float]:
    """Incremental alpha per look: ``alpha(t_k) - alpha(t_{k-1})`` with ``t_k = looks[k] / looks[-1]``."""
    normal = statistics.NormalDist()

    def spent(t: float) -> float:
        if t <= 0:
            return 0.0
        if cfg.spending == "obf":
            return 2 * (1 - normal.cdf(normal.inv_cdf(1 - cfg.alpha / 2) / math.sqrt(t)))
        return cfg.alpha * math.log(1 + (math.e - 1) * t)

    last = planned[-1]
    cumulative = [min(cfg.alpha, spent(n / last)) for n in planned]
    cumulative[-1] = cfg.alpha
    return [round(c - p, 12) for c, p in zip(cumulative, [0.0, *cumulative[:-1]])]


def planned_looks(looks: Sequence[int], pool_size: int) -> list[int]:
    """Looks fixed by the pool: the configured looks below the pool size, then the last reachable one."""
    reachable = [n for n in looks if n <= pool_size]
    if not reachable:
        return []
    if reachable[-1] < looks[-1] and pool_size > reachable[-1]:
        reachable.append(min(pool_size, looks[-1]))
    return reachable


def _betacf(a: float, b: float, x: float) -> float:
    qab, qap, qam = a + b, a + 1, a - 1
    c, d = 1.0, 1 - qab * x / qap
    d = 1 / (d if abs(d) > 1e-300 else 1e-300)
    h = d
    for m in range(1, 300):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1 + aa * d
        d = 1 / (d if abs(d) > 1e-300 else 1e-300)
        c = 1 + aa / c if abs(1 + aa / c) > 1e-300 else 1e-300
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1 + aa * d
        d = 1 / (d if abs(d) > 1e-300 else 1e-300)
        c = 1 + aa / c if abs(1 + aa / c) > 1e-300 else 1e-300
        delta = d * c
        h *= delta
        if abs(delta - 1) < 3e-14:
            break
    return h


def _betainc(a: float, b: float, x: float) -> float:
    if x <= 0:
        return 0.0
    if x >= 1:
        return 1.0
    front = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log(1 - x))
    if x < (a + 1) / (a + b + 2):
        return front * _betacf(a, b, x) / a
    return 1 - front * _betacf(b, a, 1 - x) / b


def _t_cdf(t: float, df: int) -> float:
    tail = 0.5 * _betainc(df / 2, 0.5, df / (df + t * t))
    return 1 - tail if t >= 0 else tail


@lru_cache(maxsize=256)
def t_quantile(p: float, df: int) -> float:
    lo, hi = -1e3, 1e3
    for _ in range(200):
        mid = (lo + hi) / 2
        if _t_cdf(mid, df) < p:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def interval(deltas: Sequence[float]) -> dict[str, Any]:
    """Display-only t statistics: mean, one-sided 95% lower bound and two-sided 90% interval."""
    n = len(deltas)
    if not n:
        return {"n": 0, "mean": None, "lower_95": None, "interval_90": None}
    mean = statistics.fmean(deltas)
    if n < 2:
        return {"n": n, "mean": round(mean, 9), "lower_95": None, "interval_90": None}
    half = t_quantile(0.95, n - 1) * statistics.stdev(deltas) / math.sqrt(n)
    return {"n": n, "mean": round(mean, 9), "lower_95": round(mean - half, 9),
            "interval_90": [round(mean - half, 9), round(mean + half, 9)]}


def task_scores(runs: Sequence[Mapping[str, Any]], tasks: Sequence[str], arms: Sequence[str] = ARMS) -> dict[str, dict[str, dict[int, float | None]]]:
    """Per task and arm, the attempted trials and their score (None when not completed)."""
    wanted = set(tasks)
    out: dict[str, dict[str, dict[int, float | None]]] = {t: {a: {} for a in arms} for t in tasks}
    for run in runs:
        tid, arm, trial = str(run.get("task_id")), str(run.get("arm")), run.get("trial")
        if tid not in wanted or arm not in arms or type(trial) is not int:
            continue
        score = run.get("score")
        out[tid][arm][trial] = float(score) if run.get("completed") is True and _valid_score(score) else None
    return out


def _look(scores: Mapping[str, Mapping[str, Mapping[int, float | None]]], tasks: Sequence[str], cfg: GateConfig,
          alpha_k: float, *, control: str = "candidate") -> dict[str, Any]:
    deltas, values, used, informative_count, incomplete = [], [], [], 0, []
    for tid in tasks:
        base = [s for s in scores[tid]["baseline"].values() if s is not None]
        other = [s for s in scores[tid][control].values() if s is not None]
        if not base or not other:
            incomplete.append(tid)
            continue
        d = statistics.fmean(other) - statistics.fmean(base)
        deltas.append(d)
        values.append(d + cfg.margin)
        used.append(tid)
        informative_count += informative(base, other)
    p_ni, p_inf, _ = permutation_p_values(values)
    return {"tasks": len(tasks), "used_tasks": len(used), "incomplete_tasks": incomplete,
            "informative": informative_count, "p_ni": p_ni, "p_inf": p_inf, "alpha_k": alpha_k,
            **{f"estimate_{k}": v for k, v in interval(deltas).items()}}


def decide(runs: Sequence[Mapping[str, Any]], pool_order: Sequence[str], cfg: GateConfig) -> dict[str, Any]:
    """Pure sequential decision from replay rows: the looks taken, the level and the state.

    A look is taken when every trial of both arms of its tasks has been attempted.
    ``inferior`` is decided whatever the informative count; ``non_inferior`` needs
    ``min_informative``. After the last look without a decision the level is
    ``insufficient`` (``not_significant`` or ``too_few_informative_tasks``); with
    no completed replay at all it is ``none``.
    """
    planned = planned_looks(cfg.looks, len(pool_order))
    if not planned:
        return {"level": "none", "reason": "too_few_dev_tasks", "state": "not_started", "looks": [],
                "planned_looks": [], "alpha_schedule": [], "decided_look": None, "next_look": None}
    schedule = spending_schedule(cfg, planned)
    scores = task_scores(runs, pool_order[:planned[-1]])
    taken: list[dict[str, Any]] = []
    result = {"planned_looks": planned, "alpha_schedule": schedule, "looks": taken}
    for k, size in enumerate(planned):
        tasks = list(pool_order[:size])
        if any(len(scores[t][arm]) < cfg.trials for t in tasks for arm in ARMS):
            return {**result, "level": "insufficient" if taken or _any_completed(runs) else "none",
                    "reason": "in_progress", "state": "continuing", "decided_look": None, "next_look": k}
        look = _look(scores, tasks, cfg, schedule[k])
        look["look"] = k
        decision = None
        if look["p_inf"] <= schedule[k] + TOLERANCE:
            decision = "inferior"
        elif look["informative"] >= cfg.min_informative and look["p_ni"] <= schedule[k] + TOLERANCE:
            decision = "non_inferior"
        look["decision"] = decision or "continue"
        taken.append(look)
        if decision:
            return {**result, "level": decision, "reason": f"decided_at_look_{k + 1}", "state": "final",
                    "decided_look": k, "next_look": None}
    if not _any_completed(runs):
        return {**result, "level": "none", "reason": "no_completed_replay", "state": "final",
                "decided_look": None, "next_look": None}
    reason = "too_few_informative_tasks" if taken[-1]["informative"] < cfg.min_informative else "not_significant"
    return {**result, "level": "insufficient", "reason": reason, "state": "final", "decided_look": None, "next_look": None}


def _any_completed(runs: Sequence[Mapping[str, Any]]) -> bool:
    return any(r.get("completed") is True and r.get("arm") in ARMS for r in runs)


def mde(baseline_rates: Sequence[float], cfg: GateConfig, planned: Sequence[int]) -> dict[str, Any]:
    """Minimum detectable effects at the final look (80% power), from the baseline arm's per-task rates."""
    if not baseline_rates or not planned:
        return {"available": False, "reason": "no_baseline_evidence"}
    n = planned[-1]
    alpha_k = spending_schedule(cfg, planned)[-1]
    sd = math.sqrt(statistics.fmean([2 * p * (1 - p) / cfg.trials for p in baseline_rates]))
    normal = statistics.NormalDist()
    scale = (normal.inv_cdf(1 - alpha_k) + normal.inv_cdf(POWER)) * sd / math.sqrt(n)
    gain = scale - cfg.margin
    return {"available": True, "mde_gain": round(gain, 6), "mde_harm": round(scale + cfg.margin, 6), "sd": round(sd, 6),
            "n": n, "alpha_final_look": alpha_k, "power": POWER, "baseline_tasks": len(baseline_rates),
            "warning": (f"the smallest reliably detected gain is {gain:.2f} (> {MDE_WARNING})" if gain > MDE_WARNING else "")}


# ── receipts and private files ──────────────────────────────────────────────────────────────


def receipt_key_path(data_root: Path) -> Path:
    """The per-user key that binds gate receipts; it lives in the daily data root, never a repository."""
    return Path(data_root) / "gate" / "receipt.key"


def _receipt_key(path: Path, *, create: bool) -> bytes | None:
    path = Path(path)
    if not path.exists():
        if not create:
            return None
        path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        os.chmod(path.parent, 0o700)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass
        else:
            with os.fdopen(fd, "wb") as fh:
                fh.write(os.urandom(32))
                fh.flush()
                os.fsync(fh.fileno())
    if path.is_symlink() or not path.is_file():
        return None
    key = path.read_bytes()
    return key if len(key) == 32 else None


def _mac(key: bytes, schema: str, record_id: str, record: Mapping[str, Any]) -> str:
    return hmac.new(key, f"{schema}\0{record_id}\0{digest(record)}".encode(), hashlib.sha256).hexdigest()


def issue_receipt(record: Mapping[str, Any], key_path: Path, *, schema: str = RECEIPT_SCHEMA,
                  id_field: str = "gate_evaluation_id") -> dict[str, Any]:
    key = _receipt_key(Path(key_path), create=True)
    if key is None:
        raise ValueError("gate receipt key is unavailable")
    rid = str(record.get(id_field))
    return {"schema": schema, id_field: rid, "record_sha256": digest(record), "hmac_sha256": _mac(key, schema, rid, record)}


def verify_receipt(record: Mapping[str, Any], receipt: Mapping[str, Any] | None, key_path: Path, *,
                   schema: str = RECEIPT_SCHEMA, id_field: str = "gate_evaluation_id") -> bool:
    """True only for the unchanged record that was written with this key."""
    key = _receipt_key(key_path, create=False)
    if key is None or not isinstance(receipt, Mapping):
        return False
    rid = str(record.get(id_field))
    return (receipt.get("schema") == schema and receipt.get(id_field) == rid
            and receipt.get("record_sha256") == digest(record)
            and hmac.compare_digest(str(receipt.get("hmac_sha256") or ""), _mac(key, schema, rid, record)))


def load_evidence(record_path: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """Read a gate directory's ``record.json`` and its ``receipt.json`` (no verification)."""
    record_path = Path(record_path)
    if record_path.is_dir():
        record_path = record_path / "record.json"
    receipt_path = record_path.with_name("receipt.json")
    for path in (record_path, receipt_path):
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"gate evidence file is missing: {path.name}")
    return json.loads(record_path.read_text(encoding="utf-8")), json.loads(receipt_path.read_text(encoding="utf-8"))


def write_private_json(path: Path, value: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp{os.getpid()}.{uuid.uuid4().hex}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(value, sort_keys=True, indent=1, allow_nan=False) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def append_jsonl(path: Path, row: Mapping[str, Any]) -> None:
    """Append-only private rows, serialized by an exclusive lock."""
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a+b") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        fh.write((json.dumps(row, sort_keys=True, allow_nan=False) + "\n").encode())
        fh.flush()
        os.fsync(fh.fileno())


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not Path(path).is_file():
        return []
    rows = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue  # a torn final line from a crash
        if isinstance(row, dict):
            rows.append(row)
    return rows


@contextmanager
def _exclusive(path: Path) -> Iterator[bool]:
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True
    finally:
        os.close(fd)


# ── pool, cache and exposure ────────────────────────────────────────────────────────────────


def dev_rows(task_pool: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """DEV rows only, deduplicated; routing happens before any bundle is opened."""
    out, seen = [], set()
    for row in task_pool:
        if str(row.get("split", "")) != "DEV" or not row.get("task_id"):
            continue
        tid = str(row["task_id"])
        if tid not in seen:
            seen.add(tid)
            out.append({**dict(row), "task_id": tid})
    return out


def pool_order(task_pool: Sequence[Mapping[str, Any]], *, repository_key: str, baseline_hash: str,
               limit: int) -> dict[str, Any]:
    """The deterministic, recorded gate order: seeded shuffle, repositories round-robin, truncated."""
    rows = sorted(dev_rows(task_pool), key=lambda r: r["task_id"])
    pool_digest = digest([[r["task_id"], str(r.get("bundle") or ""), str(r.get("repository") or ""),
                           str(r.get("group_id") or "")] for r in rows])
    seed = digest([repository_key, baseline_hash, pool_digest])
    shuffled = list(rows)
    random.Random(int(seed[:16], 16)).shuffle(shuffled)
    strata: dict[str, list[dict[str, Any]]] = {}
    for row in shuffled:
        strata.setdefault(str(row.get("repository") or "unknown"), []).append(row)
    ordered: list[dict[str, Any]] = []
    queues = list(strata.values())
    while any(queues):
        for queue in queues:
            if queue:
                ordered.append(queue.pop(0))
    ordered = ordered[:limit]
    tasks = [r["task_id"] for r in ordered]
    # A task's identity is its id, bundle location and repository: a relocated or renamed bundle is another pool.
    identities = [[r["task_id"], str(r.get("bundle") or ""), str(r.get("repository") or "")] for r in ordered]
    return {"rows": ordered, "tasks": tasks, "identities": identities, "seed": seed, "pool_digest": pool_digest,
            "order_digest": digest(identities), "refs": {i[0]: digest(i)[:24] for i in identities},
            "strata": {r["task_id"]: str(r.get("repository") or "unknown") for r in ordered}}


class BaselineCache:
    """Completed baseline replays per (baseline, task, model, profile, execution identity, timeout, step cap, trial)."""

    def __init__(self, root: Path, *, baseline_hash: str, model: str, profile: str,
                 execution_identity: Mapping[str, Any], timeout_s: int, step_cap: int,
                 refs: Mapping[str, str] | None = None) -> None:
        self.parts = {"baseline_hash": baseline_hash, "model": model, "profile": profile,
                      "execution_identity": dict(execution_identity), "timeout_s": timeout_s, "step_cap": step_cap}
        self.key = digest(self.parts)
        self.path = Path(root) / "baseline-cache" / self.key[:32] / "runs.jsonl"
        # A task is its identity (id, bundle, repository): a rewritten or relocated bundle never reuses a baseline.
        self.refs = dict(refs or {})
        self._rows: dict[tuple[str, int], dict[str, Any]] | None = None

    def _ref(self, task_id: str) -> str:
        return self.refs.get(task_id, task_id)

    def rows(self) -> dict[tuple[str, int], dict[str, Any]]:
        if self._rows is None:
            self._rows = {}
            for row in read_jsonl(self.path):
                slot = (str(row.get("task_ref") or row.get("task_id")), row.get("trial"))
                if type(slot[1]) is int and row.get("completed") is True and _valid_score(row.get("score")):
                    self._rows.setdefault(slot, row)
        return self._rows

    def get(self, task_id: str, trial: int) -> dict[str, Any] | None:
        return self.rows().get((self._ref(task_id), trial))

    def put(self, row: Mapping[str, Any]) -> None:
        slot = (self._ref(str(row["task_id"])), int(row["trial"]))
        if row.get("completed") is not True or slot in self.rows():
            return
        clean = {k: row[k] for k in ("run_id", "task_id", "trial", "score", "completed", "cost_usd", "artifact", "at", "model")
                 if k in row}
        clean["task_ref"] = slot[0]
        append_jsonl(self.path, {**clean, "cache_key": self.key})
        self.rows()[slot] = clean

    def rates(self, tasks: Sequence[str]) -> list[float]:
        by_task: dict[str, list[float]] = {}
        for (ref, _trial), row in self.rows().items():
            by_task.setdefault(ref, []).append(float(row["score"]))
        return [statistics.fmean(by_task[self._ref(t)]) for t in tasks if self._ref(t) in by_task]


def record_exposure(root: Path, *, task: Mapping[str, Any], purpose: str, model: str, profile: str,
                    run_id: str, arm: str, evidence_key: str) -> None:
    """A DEV evaluator-exposure row per replay (gate, insight or qualification); never HOLDOUT or VAULT."""
    if str(task.get("split")) != "DEV":
        raise ValueError("only DEV tasks may be exposed to gate evaluation")
    append_jsonl(Path(root) / "exposure.jsonl", {
        "at": time.time(), "task_id": str(task["task_id"]), "group_id": task.get("group_id"), "split": "DEV",
        "purpose": purpose, "model": model, "profile": profile, "run_id": run_id, "arm": arm,
        "evidence_key": evidence_key})


def replay(runner: ReplayRunner, *, task: Mapping[str, Any], tree: Mapping[str, str], arm: str, trial: int,
           cfg: GateConfig, model: str, profile: str, purpose: str, run_root: Path, exposure_root: Path,
           evidence_key: str, tree_hash: str) -> dict[str, Any]:
    """One replay row; ``BudgetExhausted`` propagates before anything is recorded."""
    if str(task.get("split")) != "DEV":
        raise ValueError("only DEV tasks may be replayed by the gate")
    run_id = "replay-" + uuid.uuid4().hex
    run_dir = Path(run_root) / run_id
    row: dict[str, Any] = {"run_id": run_id, "task_id": str(task["task_id"]), "arm": arm, "trial": trial,
                           "tree_hash": tree_hash, "split": "DEV", "model": model, "profile": profile,
                           "source": "replay"}
    request = ReplayRequest(dict(task), dict(tree), arm, run_id, run_dir, cfg, trial, model, profile, purpose)
    run_dir.mkdir(parents=True, mode=0o700)
    try:
        measured = dict(runner(request))
        score = measured.get("score")
        valid = measured.get("completed") is True and _valid_score(score)
        cost = measured.get("cost_usd")
        row.update(score=float(score) if valid else None, completed=valid, artifact=measured.get("artifact"),
                   cost_usd=float(cost) if isinstance(cost, (int, float)) and not isinstance(cost, bool) and math.isfinite(cost) else None)
    except BudgetExhausted:
        raise
    except Exception as exc:
        # Exception messages may contain unredacted tool output/secrets.
        row.update(score=None, completed=False, error_type=type(exc).__name__, cost_usd=None)
    # A budget refusal never reached the task; anything else exposed it.
    record_exposure(exposure_root, task=task, purpose=purpose, model=model, profile=profile, run_id=run_id, arm=arm,
                    evidence_key=evidence_key)
    row["at"] = time.time()
    return row


def expected_cost(model: str, recorded: Sequence[float] = ()) -> tuple[float, str]:
    """The median recorded cost of ``model``, else its fallback (Luna $0.012, Sol $0.25, Opus $0.75, else $0.25)."""
    known = [c for c in recorded if isinstance(c, (int, float)) and math.isfinite(c) and c >= 0]
    if known:
        return float(statistics.median(known)), "recorded_median"
    name = model.lower()
    for marker, usd in MODEL_COSTS_USD:
        if marker in name:
            return usd, "fallback"
    return FALLBACK_COST_USD, "fallback"


def recorded_costs(root: Path, model: str) -> list[float]:
    """Costs of real replays of ``model`` in this repository's gate, insight, cache and qualification evidence."""
    out = []
    root = Path(root)
    for path in (*root.glob("gates/*/runs.jsonl"), *root.glob("insights/*/runs.jsonl"),
                 *root.glob("baseline-cache/*/runs.jsonl"), *root.glob("qualification/*/runs.jsonl")):
        for row in read_jsonl(path):
            cost = row.get("cost_usd")
            if row.get("model") == model and row.get("source", "replay") == "replay" and isinstance(cost, (int, float)):
                out.append(float(cost))
    return out


# ── evaluation ──────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class GateContext:
    """Where evidence lives and who runs it. ``root`` is the repository's recommendation data."""
    root: Path
    receipt_key: Path
    repository_key: str
    gate_model: str = DEFAULT_GATE_MODEL
    gate_profile: str = DEFAULT_GATE_PROFILE
    execution_identity: Mapping[str, Any] = None  # type: ignore[assignment]

    @property
    def identity(self) -> dict[str, Any]:
        return dict(self.execution_identity or {})


def evidence_key_parts(*, candidate_hash: str, baseline_hash: str, gate_model: str, gate_profile: str,
                       execution_identity: Mapping[str, Any], order_digest: str, config_digest: str) -> dict[str, Any]:
    return {"candidate_hash": candidate_hash, "baseline_hash": baseline_hash, "gate_model": gate_model,
            "gate_profile": gate_profile, "execution_identity": dict(execution_identity),
            "pool_order_digest": order_digest, "gate_config_digest": config_digest}


def evaluate(tree: Mapping[str, str], *, tree_id: str, baseline_tree: Mapping[str, str] | None,
             task_pool: Sequence[Mapping[str, Any]], runner: ReplayRunner | None, context: GateContext,
             config: GateConfig | None = None, should_stop: Callable[[], bool] | None = None,
             now: float | None = None) -> dict[str, Any]:
    """Continue (or start) the accumulated gate for one candidate; return its current record.

    Runs only the missing replays up to the next look, decides that look, and
    continues while the budget allows. A final record is returned unchanged,
    without replays. ``BudgetExhausted`` from the runner or ``should_stop()``
    leaves a ``continuing`` record (insufficient, not selectable, resumable).
    """
    cfg = config or GateConfig()
    if not tree_id:
        raise ValueError("tree_id is required")
    candidate, baseline = dict(tree), dict(baseline_tree or {})
    hashes = {"baseline": HT.tree_fingerprint(baseline), "candidate": HT.tree_fingerprint(candidate)}
    order = pool_order(task_pool, repository_key=context.repository_key, baseline_hash=hashes["baseline"],
                       limit=cfg.looks[-1])
    config_dict = cfg.to_dict()
    parts = evidence_key_parts(candidate_hash=hashes["candidate"], baseline_hash=hashes["baseline"],
                               gate_model=context.gate_model, gate_profile=context.gate_profile,
                               execution_identity=context.identity, order_digest=order["order_digest"],
                               config_digest=digest(config_dict))
    key = digest(parts)
    stamp = time.time() if now is None else now
    record: dict[str, Any] = {
        "schema": SCHEMA, "gate_evaluation_id": "gate-" + key[:32], "evidence_key": key, "key_parts": parts,
        "tree_id": tree_id, "tree_hash": hashes["candidate"], "baseline_tree_hash": hashes["baseline"],
        "gate_model": context.gate_model, "gate_profile": context.gate_profile,
        "execution_identity": context.identity, "config": config_dict, "config_digest": parts["gate_config_digest"],
        "method": METHOD, "grid": GRID, "pool_order": order["tasks"], "pool_identities": order["identities"],
        "pool_order_digest": order["order_digest"],
        "pool_digest": order["pool_digest"], "pool_seed": order["seed"], "strata": order["strata"],
        "computed": True, "created_at": stamp,
    }
    if runner is None or len(order["tasks"]) < cfg.looks[0]:
        reason = "no_replay_runner" if runner is None else ("no_dev_task_pool" if not order["tasks"] else "too_few_dev_tasks")
        return {**record, "evidence_level": "none", "status": "none", "state": "not_started", "final": False,
                "reason": reason, "looks": [], "runs": [], "planned_looks": planned_looks(cfg.looks, len(order["tasks"])),
                "alpha_schedule": [], "decided_look": None, "next_look": None, "estimate": None,
                "mde": {"available": False, "reason": reason}, "stop_reason": None, "cost": {"spent_usd": 0.0, "replays": 0}}
    directory = Path(context.root) / "gates" / key[:32]
    with _exclusive(directory / ".lock") as owned:
        final = _final_record(directory, key)
        if final is not None:
            return final
        if not owned:
            # Another job holds this evidence: report its last record, never interleave replays.
            current = _read_record(directory / "record.json")
            return current if current is not None and current.get("evidence_key") == key else {
                **record, "evidence_level": "none", "status": "none", "state": "continuing", "final": False,
                "reason": "busy", "looks": [], "runs": [], "planned_looks": planned_looks(cfg.looks, len(order["tasks"])),
                "alpha_schedule": [], "decided_look": None, "next_look": 0, "estimate": None,
                "mde": {"available": False, "reason": "busy"}, "stop_reason": "busy", "cost": {"spent_usd": 0.0, "replays": 0}}
        rows = read_jsonl(directory / "runs.jsonl")
        cache = BaselineCache(context.root, baseline_hash=hashes["baseline"], model=context.gate_model,
                              profile=context.gate_profile, execution_identity=context.identity,
                              timeout_s=cfg.timeout_s, step_cap=cfg.step_cap, refs=order["refs"])
        trees = {"baseline": baseline, "candidate": candidate}
        by_task = {r["task_id"]: r for r in order["rows"]}
        stop_reason = None
        while True:
            outcome = decide(rows, order["tasks"], cfg)
            if outcome["state"] != "continuing":
                break
            size = outcome["planned_looks"][outcome["next_look"]]
            done = {(r["task_id"], r["arm"], r["trial"]) for r in rows}
            for index, tid in enumerate(order["tasks"][:size]):
                for trial in range(cfg.trials):
                    # Counterbalance arm order across tasks and trials.
                    for arm in (ARMS if (index + trial) % 2 == 0 else ARMS[::-1]):
                        if (tid, arm, trial) in done:
                            continue
                        if should_stop is not None and should_stop():
                            stop_reason = "job_stopped"
                            break
                        cached = cache.get(tid, trial) if arm == "baseline" else None
                        if cached is not None:
                            row = {**{k: cached[k] for k in ("run_id", "score", "completed", "cost_usd", "artifact", "at")
                                      if k in cached},
                                   "task_id": tid, "arm": arm, "trial": trial, "tree_hash": hashes[arm], "split": "DEV",
                                   "model": context.gate_model, "profile": context.gate_profile, "source": "baseline_cache"}
                        else:
                            try:
                                row = replay(runner, task=by_task[tid], tree=trees[arm], arm=arm, trial=trial, cfg=cfg,
                                             model=context.gate_model, profile=context.gate_profile, purpose="gate",
                                             run_root=directory / "runs", exposure_root=context.root,
                                             evidence_key=key, tree_hash=hashes[arm])
                            except BudgetExhausted:
                                stop_reason = "budget"
                                break
                            if arm == "baseline":
                                cache.put(row)
                        append_jsonl(directory / "runs.jsonl", row)
                        rows.append(row)
                        done.add((tid, arm, trial))
                    if stop_reason:
                        break
                if stop_reason:
                    break
            if stop_reason:
                break
        outcome = decide(rows, order["tasks"], cfg)
        if outcome["state"] == "continuing" and not stop_reason:
            stop_reason = "in_progress"
        record = _assemble(record, rows, outcome, cfg, cache, order["tasks"], stop_reason=stop_reason, now=stamp)
        write_private_json(directory / "looks.json", {"evidence_key": key, "looks": record["looks"],
                                                      "planned_looks": record["planned_looks"],
                                                      "alpha_schedule": record["alpha_schedule"]})
        receipt = issue_receipt(record, context.receipt_key)
        write_private_json(directory / "record.json", record)
        write_private_json(directory / "receipt.json", receipt)
        return record


def _read_record(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return None
    return record if isinstance(record, dict) else None


def _final_record(directory: Path, key: str) -> dict[str, Any] | None:
    record = _read_record(directory / "record.json")
    return record if record is not None and record.get("state") == "final" and record.get("evidence_key") == key else None


def _assemble(record: Mapping[str, Any], rows: Sequence[Mapping[str, Any]], outcome: Mapping[str, Any],
              cfg: GateConfig, cache: BaselineCache, tasks: Sequence[str], *, stop_reason: str | None,
              now: float) -> dict[str, Any]:
    used = [dict(r) for r in rows]
    last = outcome["looks"][-1] if outcome["looks"] else None
    estimate = None
    if last is not None:
        estimate = {"look": last["look"], "n": last["estimate_n"], "mean": last["estimate_mean"],
                    "lower_95": last["estimate_lower_95"], "interval_90": last["estimate_interval_90"]}
    level = outcome["level"]
    reason = outcome["reason"]
    if outcome["state"] == "continuing":
        reason = stop_reason or "in_progress"
        if level == "none" and stop_reason == "budget":
            reason = "budget_refused_before_first_replay"
    baseline_rates = []
    scored = task_scores(used, tasks, ("baseline",))
    for tid in tasks:
        values = [s for s in scored[tid]["baseline"].values() if s is not None]
        if values:
            baseline_rates.append(statistics.fmean(values))
        else:
            baseline_rates.extend(cache.rates([tid]))
    replays = [r for r in used if r.get("source") == "replay"]
    return {**record, "evidence_level": level, "status": level, "state": outcome["state"],
            "final": outcome["state"] == "final", "reason": reason, "looks": outcome["looks"],
            "planned_looks": outcome["planned_looks"], "alpha_schedule": outcome["alpha_schedule"],
            "decided_look": outcome["decided_look"], "next_look": outcome["next_look"],
            "next_look_tasks": (outcome["planned_looks"][outcome["next_look"]] if outcome["next_look"] is not None else None),
            "runs": used, "runs_digest": digest(used), "estimate": estimate,
            "mde": mde(baseline_rates, cfg, outcome["planned_looks"]), "stop_reason": stop_reason,
            "cost": {"spent_usd": round(sum(r.get("cost_usd") or 0.0 for r in replays), 6), "replays": len(replays),
                     "baseline_cached": sum(r.get("source") == "baseline_cache" for r in used)},
            "updated_at": now}


def verified_level(record: Mapping[str, Any], *, tree: Mapping[str, str], baseline_tree: Mapping[str, str] | None,
                   receipt: Mapping[str, Any] | None = None, key_path: Path | None = None) -> str | None:
    """Re-derive a stored gate's level from its runs; None when anything does not match.

    Binds every key part (candidate, baseline, models, profile, execution identity,
    pool order and configuration), requires the HMAC receipt (with ``key_path``),
    and re-derives every look. ``baseline_tree=None`` skips only the baseline-tree
    comparison and is accepted only with a receipt. Not an attestation of JSON.
    """
    try:
        if baseline_tree is None and key_path is None:
            return None
        if not (record.get("schema") == SCHEMA and record.get("computed") is True
                and record.get("evidence_level") in LEVELS and record.get("status") == record.get("evidence_level")
                and record.get("state") in STATES and record.get("final") is (record.get("state") == "final")
                and record.get("tree_hash") == HT.tree_fingerprint(dict(tree))
                and (baseline_tree is None or record.get("baseline_tree_hash") == HT.tree_fingerprint(dict(baseline_tree)))
                and record.get("grid") == GRID and record.get("method") == METHOD):
            return None
        if key_path is not None and not verify_receipt(record, receipt, key_path):
            return None
        cfg = GateConfig.from_settings(record["config"])
        parts = evidence_key_parts(candidate_hash=record["tree_hash"], baseline_hash=record["baseline_tree_hash"],
                                   gate_model=record["gate_model"], gate_profile=record["gate_profile"],
                                   execution_identity=record["execution_identity"],
                                   order_digest=digest(list(record["pool_identities"])),
                                   config_digest=digest(cfg.to_dict()))
        if ([str(i[0]) for i in record["pool_identities"]] != list(record["pool_order"])
                or parts != record["key_parts"] or digest(parts) != record["evidence_key"]
                or record["gate_evaluation_id"] != "gate-" + record["evidence_key"][:32]
                or record["config_digest"] != parts["gate_config_digest"]
                or record["pool_order_digest"] != parts["pool_order_digest"]):
            return None
        tasks = [str(t) for t in record["pool_order"]]
        if len(set(tasks)) != len(tasks) or len(tasks) > cfg.looks[-1]:
            return None
        if record["state"] == "not_started":
            return "none" if record["evidence_level"] == "none" and not record["runs"] else None
        hashes = {"baseline": record["baseline_tree_hash"], "candidate": record["tree_hash"]}
        slots, ids = set(), set()
        for run in record["runs"]:
            slot = (run["task_id"], run["arm"], run["trial"])
            if (run["arm"] not in ARMS or run["task_id"] not in tasks or run["split"] != "DEV" or slot in slots
                    or type(run["trial"]) is not int or not 0 <= run["trial"] < cfg.trials
                    or not run["run_id"] or (run["run_id"], run["arm"]) in ids
                    or run["tree_hash"] != hashes[run["arm"]]
                    or (run["completed"] is True) != _valid_score(run["score"])):
                return None
            slots.add(slot)
            ids.add((run["run_id"], run["arm"]))
        if record["runs_digest"] != digest(list(record["runs"])):
            return None
        outcome = decide(record["runs"], tasks, cfg)
        if (outcome["state"] != record["state"] or outcome["looks"] != record["looks"]
                or outcome["level"] != record["evidence_level"] or outcome["decided_look"] != record["decided_look"]
                or outcome["planned_looks"] != record["planned_looks"]):
            return None
        if outcome["state"] == "final" and outcome["reason"] != record["reason"]:
            return None
        return outcome["level"]
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def summary(record: Mapping[str, Any] | None) -> dict[str, Any]:
    """The compact view shown in lists, the TUI and the CLI."""
    if not isinstance(record, Mapping) or record.get("schema") != SCHEMA:
        return {"evidence_level": (record or {}).get("evidence_level", "none"), "state": "not_started",
                "reason": (record or {}).get("reason", "not_evaluated")}
    looks = record.get("looks") or []
    return {"evidence_level": record.get("evidence_level"), "state": record.get("state"), "final": record.get("final"),
            "reason": record.get("reason"), "gate_model": record.get("gate_model"), "gate_profile": record.get("gate_profile"),
            "gate_evaluation_id": record.get("gate_evaluation_id"), "tree_hash": record.get("tree_hash"),
            "baseline_tree_hash": record.get("baseline_tree_hash"), "estimate": record.get("estimate"),
            "mde": record.get("mde"), "looks_taken": len(looks), "planned_looks": record.get("planned_looks"),
            "next_look_tasks": record.get("next_look_tasks"), "decided_look": record.get("decided_look"),
            "informative": looks[-1]["informative"] if looks else 0, "cost": record.get("cost")}


# ── pool qualification ──────────────────────────────────────────────────────────────────────


def qualification_key(*, order_digest: str, context: GateContext, baseline_hash: str, cfg: GateConfig) -> tuple[str, dict[str, Any]]:
    parts = {"pool_order_digest": order_digest, "gate_model": context.gate_model,
             "gate_profile": context.gate_profile, "execution_identity": context.identity,
             "baseline_hash": baseline_hash, "margin": cfg.margin, "alpha": cfg.alpha}
    return digest(parts), parts


def qualify_pool(*, baseline_tree: Mapping[str, str], task_pool: Sequence[Mapping[str, Any]],
                 runner: ReplayRunner | None, context: GateContext, config: GateConfig | None = None,
                 should_stop: Callable[[], bool] | None = None) -> dict[str, Any]:
    """Run (or resume) the cached do-nothing control once per pool order, model, profile and identity.

    One trial per task on the tasks whose baseline is already cached (at most the
    last look), and an exact permutation test against those baselines at the full
    alpha. Shown and cached; it never blocks a gate.
    """
    cfg = config or GateConfig()
    baseline = dict(baseline_tree or {})
    baseline_hash = HT.tree_fingerprint(baseline)
    order = pool_order(task_pool, repository_key=context.repository_key, baseline_hash=baseline_hash, limit=cfg.looks[-1])
    key, parts = qualification_key(order_digest=order["order_digest"], context=context, baseline_hash=baseline_hash, cfg=cfg)
    directory = Path(context.root) / "qualification" / key[:32]
    base = {"schema": QUALIFICATION_SCHEMA, "qualification_id": "qual-" + key[:32], "key_parts": parts,
            "never_blocks": True}
    if not cfg.pool_qualification:
        return {**base, "status": "disabled"}
    if (directory / "record.json").is_file():
        cached = json.loads((directory / "record.json").read_text(encoding="utf-8"))
        if cached.get("status") == "final":
            return cached
    if runner is None:
        return {**base, "status": "skipped", "reason": "no_replay_runner"}
    cache = BaselineCache(context.root, baseline_hash=baseline_hash, model=context.gate_model, profile=context.gate_profile,
                          execution_identity=context.identity, timeout_s=cfg.timeout_s, step_cap=cfg.step_cap,
                          refs=order["refs"])
    with _exclusive(directory / ".lock") as owned:
        if not owned:
            return {**base, "status": "busy"}
        plan_path = directory / "plan.json"
        if plan_path.is_file():
            planned = json.loads(plan_path.read_text(encoding="utf-8"))["tasks"]
        else:
            planned = [t for t in order["tasks"] if cache.rates([t])]
            if len(planned) < cfg.looks[0]:
                return {**base, "status": "skipped", "reason": "needs_cached_baseline_for_first_look",
                        "cached_baseline_tasks": len(planned)}
            write_private_json(plan_path, {"tasks": planned})
        rows = read_jsonl(directory / "runs.jsonl")
        done = {r["task_id"] for r in rows}
        control = sensitivity_control_tree(baseline)
        control_hash = HT.tree_fingerprint(control)
        by_task = {r["task_id"]: r for r in order["rows"]}
        stop = None
        for tid in planned:
            if tid in done:
                continue
            if should_stop is not None and should_stop():
                stop = "job_stopped"
                break
            try:
                row = replay(runner, task=by_task[tid], tree=control, arm="control", trial=0, cfg=cfg,
                             model=context.gate_model, profile=context.gate_profile, purpose="qualification",
                             run_root=directory / "runs", exposure_root=context.root, evidence_key=key,
                             tree_hash=control_hash)
            except BudgetExhausted:
                stop = "budget"
                break
            append_jsonl(directory / "runs.jsonl", row)
            rows.append(row)
        if stop:
            return {**base, "status": "continuing", "reason": stop, "done": len(rows), "planned": len(planned)}
        values = []
        for tid in planned:
            control_scores = [r["score"] for r in rows if r["task_id"] == tid and r.get("completed") is True]
            base_rate = cache.rates([tid])
            if control_scores and base_rate:
                values.append(statistics.fmean(control_scores) - base_rate[0] + cfg.margin)
        p_ni, p_inf, _ = permutation_p_values(values)
        result = {**base, "status": "final", "tasks": len(planned), "used_tasks": len(values), "p_inf": p_inf,
                  "alpha": cfg.alpha, "control_called_inferior": p_inf <= cfg.alpha + TOLERANCE,
                  "control_tree_hash": control_hash, "runs": rows}
        write_private_json(directory / "record.json", result)
        write_private_json(directory / "receipt.json", issue_receipt(result, context.receipt_key,
                                                                     schema=QUALIFICATION_SCHEMA + "-receipt",
                                                                     id_field="qualification_id"))
        return result


# ── cost preview ────────────────────────────────────────────────────────────────────────────


def planned_replays(*, cfg: GateConfig, pool_size: int, cached_baseline_slots: int, existing_rows: int = 0) -> int:
    """The maximum number of new gate replays: both arms of every planned task and trial, minus cached and done."""
    planned = planned_looks(cfg.looks, pool_size)
    if not planned:
        return 0
    return max(0, planned[-1] * cfg.trials * len(ARMS) - cached_baseline_slots - existing_rows)

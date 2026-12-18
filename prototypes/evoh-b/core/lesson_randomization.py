"""Randomized lesson inclusion: the B-4 causal arm (evaluation package P5).

`[mechanisms] lesson_randomization` (default off) makes, in the main arm, one randomized decision per retrieved
lesson: it is shown with the declared probability `p` (`[allocation] lesson_inclusion_p`, default 0.5) and omitted
otherwise, independently of every other lesson, from a seed derived from the task's seed and the decision's identity
(`shown = random.Random(seed).random() < p`).

- **Improver scope** (B-3). `evo_runner._Lessons.lessons(stage, t)` decides once per (editor stage, round, lesson)
  retrieved from the improver library. Omitted lessons are not rendered, record no exposure and cannot be cited.
- **Executor scope** (B-4, B-5). When the task's run-start visibility arm shows lessons, the sidecar applies one
  decision per (task, lesson) to every executor-bank retrieval (the session's lesson block and `evoh_recall`), so all
  runs of the task see the same lesson set, as they share the visibility arm. The runner passes the task's scope seed
  and `p` as the forced setting `exec_lesson_inclusion`; an omitted lesson is dropped from the retrieval (nothing takes
  its place), and every applied decision is recorded in the session record (`lesson_inclusion`). The runner stages one
  decision row per lesson from those records (`executor_decision_rows`).

Every decision is staged as a decision row; `propensity` is the probability of the executed action (P16):

    {"kind": "lesson_inclusion", "scope": "improver" | "executor", "stage": str, "round": int | None,
     "lesson_id": str, "action": "show" | "omit", "shown": bool, "probabilities": {"show": p, "omit": 1 - p},
     "propensity": float, "p": float, "seed": int, "randomized": true, ...}

Improver rows add `rank` (position in the retrieval) and, once the stage ran, `candidates` (the stage's candidate
labels and their run ids); executor rows add `retrieved_via` (`block`; post-treatment: `recall`, `subagent_block`),
`rank` (position in the block's retrieval), `run_ids` and `given_visibility` (the run-start arm the decision is
conditional on).

**Estimand** (B-4): Δ_l = E[Y | do(show l), x] − E[Y | do(omit l), x]. The primary estimand is the pooled shown-vs-
omitted difference over lesson-decision units (Hajek, inverse-propensity weighted). Outcomes:
- improver: the mean, over the stage's candidates with a settled label, of the graded outcome minus the task's settled
  base-run mean (the base-relative quantity of B-3);
- executor: the task's mean graded outcome over its settled base runs (B-5's task-level row).
Missing outcomes stay missing: the unit is excluded and counted, never scored 0. Lessons of one task are dependent
(several stages; lessons of one stage share their outcome): intervals are task-cluster bootstrap intervals. Executor
units are the lessons retrieved for the lesson block of a run's main (first-opened) session, whose query is the task
brief, fixed before treatment; lessons met only through `evoh_recall` or a subagent session's block (queries the
executor wrote after seeing its lessons) are logged decisions but post-treatment units, excluded unless asked for.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import math
from pathlib import Path
import random
from typing import Any, Callable, Iterable, Mapping, Sequence

from .records import canonical_json, sha256_text

DECISION_KIND = "lesson_inclusion"
SCOPES = ("improver", "executor")
DEFAULT_INCLUSION_P = 0.5
SETTING_KEY = "exec_lesson_inclusion"  # the sidecar's forced setting: {"seed": int, "p": float}
DEFAULT_WEIGHT_CLIP = 20.0  # declared cap on an inverse-propensity weight (propensities below 0.05 are clipped)
REPORT_SCHEMA = "evoh.lesson_randomization_report/v1"
ESTIMAND = "Delta_l = E[Y | do(show l), x] - E[Y | do(omit l), x]"
OUTCOME_MODELS = ("stratum", "ridge")


# ── decisions ───────────────────────────────────────────────────────────────────────────────


def derive_seed(*parts: Any) -> int:
    """A 32-bit seed from `parts` (the construction of the runner's `_seed`)."""
    return int(sha256_text(canonical_json([str(p) for p in parts]))[:8], 16)


def validate_inclusion_p(p: Any) -> float:
    """The declared inclusion probability, refused unless it is a number strictly between 0 and 1."""
    if isinstance(p, bool) or not isinstance(p, (int, float)) or not math.isfinite(float(p)) or not 0.0 < float(p) < 1.0:
        raise ValueError(f"lesson_inclusion_p must be a number in (0, 1), got {p!r}")
    return float(p)


def draw_shown(seed: int, p: float) -> bool:
    """The seeded inclusion draw: shown with probability `p`."""
    return random.Random(int(seed)).random() < float(p)


def improver_decision_seed(task_seed: int, stage: str, round_index: int, lesson_id: str) -> int:
    return derive_seed(task_seed, DECISION_KIND, "improver", stage, round_index, lesson_id)


def executor_scope_seed(task_seed: int) -> int:
    """The task-level seed the sidecar receives; one lesson's decision is `executor_decision_seed(it, lesson)`."""
    return derive_seed(task_seed, DECISION_KIND, "executor")


def executor_decision_seed(scope_seed: int, lesson_id: str) -> int:
    return derive_seed(scope_seed, lesson_id)


def decision_row(*, scope: str, stage: str, round_index: int | None, lesson_id: str, seed: int, p: float,
                 **extra: Any) -> dict[str, Any]:
    """One staged inclusion decision; its `propensity` is the probability of the executed action (P16)."""
    if scope not in SCOPES:
        raise ValueError(f"unknown lesson-inclusion scope {scope!r}; expected one of {SCOPES}")
    p = validate_inclusion_p(p)
    shown = draw_shown(seed, p)
    omit = round(1.0 - p, 12)
    return {"kind": DECISION_KIND, "scope": scope, "stage": stage, "round": round_index, "lesson_id": str(lesson_id),
            "action": "show" if shown else "omit", "shown": shown, "probabilities": {"show": p, "omit": omit},
            "propensity": p if shown else omit, "p": p, "seed": int(seed), "randomized": True, **extra}


def executor_setting(task_seed: int, p: float) -> dict[str, Any]:
    """The forced sidecar setting of one task (the same for every run of it)."""
    return {"seed": executor_scope_seed(task_seed), "p": validate_inclusion_p(p)}


@dataclass(frozen=True)
class ExecutorInclusion:
    """The sidecar's view of `exec_lesson_inclusion`: one seeded decision per lesson id."""

    seed: int
    p: float

    @classmethod
    def from_setting(cls, raw: Any) -> "ExecutorInclusion":
        if not isinstance(raw, Mapping) or set(raw) != {"seed", "p"}:
            raise ValueError(f"forced setting {SETTING_KEY!r} must be an object {{\"seed\": int, \"p\": number}}, got {raw!r}")
        seed = raw["seed"]
        if isinstance(seed, bool) or not isinstance(seed, int) or seed < 0:
            raise ValueError(f"forced setting {SETTING_KEY!r}: seed must be a non-negative integer, got {seed!r}")
        return cls(int(seed), validate_inclusion_p(raw["p"]))

    def decide(self, lesson_id: str) -> tuple[bool, int]:
        """`(shown, seed)` of `lesson_id`."""
        seed = executor_decision_seed(self.seed, lesson_id)
        return draw_shown(seed, self.p), seed


def session_lesson_records(run_dir: Path) -> list[dict[str, Any]]:
    """Per sidecar session of one run (`<run_dir>/evoh`): its open time, inclusion entries and the executor lessons
    it exposed (the injected block and `evoh_recall` results)."""
    out: list[dict[str, Any]] = []
    for p in sorted((Path(run_dir) / "evoh").glob("repos/*/sessions/*.json")):
        try:
            rec = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(rec, Mapping):
            continue
        exposed = {str(i) for i in rec.get("injected_ids") or ()}
        exposed |= {str(i) for e in rec.get("exposures") or () if isinstance(e, Mapping) and e.get("via") == "recall"
                    for i in e.get("ids") or ()}
        opened = rec.get("opened_at")
        out.append({"session_id": str(rec.get("session_id") or p.stem),
                    "opened_at": float(opened) if isinstance(opened, (int, float)) and not isinstance(opened, bool) else None,
                    "lesson_inclusion": [dict(e) for e in rec.get("lesson_inclusion") or () if isinstance(e, Mapping)],
                    "exposed_ids": sorted(exposed)})
    return out


def executor_decision_rows(setting: Mapping[str, Any], sessions_by_run: Mapping[str, Sequence[Mapping[str, Any]]], *,
                           given_visibility: Mapping[str, Any] | None = None) -> tuple[list[dict[str, Any]], list[str]]:
    """One decision row per lesson the sidecar decided for any run of the task, and the conformance problems.

    Each row's decision is recomputed from the task's setting; a sidecar entry that applied another decision, an
    exposed lesson without a `shown` entry (the setting did not reach the sidecar, or a retrieval escaped the filter)
    and an omitted lesson that was exposed are problems. The run's first-opened session is its main session: the
    lesson block of a later (subagent) session answers a prompt the executor wrote, so it is recorded as
    `subagent_block`, a post-treatment path like `recall`."""
    inc = ExecutorInclusion.from_setting(setting)
    rows: dict[str, dict[str, Any]] = {}
    problems: list[str] = []
    for run_id in sorted(sessions_by_run):
        sessions = sorted(sessions_by_run[run_id], key=lambda s: (s.get("opened_at") is None, s.get("opened_at") or 0.0,
                                                                  str(s.get("session_id"))))
        for pos, sess in enumerate(sessions):
            shown_here: set[str] = set()
            for e in sess.get("lesson_inclusion") or ():
                lid = str(e.get("item_id") or "")
                if not lid:
                    problems.append(f"{run_id}: an inclusion entry without a lesson id")
                    continue
                row = rows.get(lid)
                if row is None:
                    _, seed = inc.decide(lid)
                    row = rows[lid] = decision_row(scope="executor", stage="task", round_index=None, lesson_id=lid, seed=seed,
                                                   p=inc.p, retrieved_via=[], rank=None, run_ids=[],
                                                   given_visibility=dict(given_visibility or {}))
                if e.get("shown") is not row["shown"]:
                    problems.append(f"{run_id}: the sidecar applied shown={e.get('shown')!r} to {lid}; the task's decision is "
                                    f"{row['shown']}")
                via = str(e.get("via") or "")
                if via == "block" and pos > 0:
                    via = "subagent_block"
                if via and via not in row["retrieved_via"]:
                    row["retrieved_via"].append(via)
                if run_id not in row["run_ids"]:
                    row["run_ids"].append(run_id)
                rank = e.get("rank")
                if via == "block" and isinstance(rank, int) and not isinstance(rank, bool):
                    row["rank"] = rank if row["rank"] is None else min(int(row["rank"]), rank)
                if e.get("shown") is True:
                    shown_here.add(lid)
            for lid in sess.get("exposed_ids") or ():
                if lid in rows and not rows[lid]["shown"]:
                    problems.append(f"{run_id}: omitted lesson {lid} was exposed")
                elif lid not in shown_here:
                    problems.append(f"{run_id}: lesson {lid} was exposed without a logged inclusion decision")
    out = [rows[k] for k in sorted(rows)]
    for row in out:
        row["retrieved_via"].sort()
        row["run_ids"].sort()
    return out, sorted(set(problems))


# ── estimation ──────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class InclusionUnit:
    """One randomized lesson decision joined with its outcome (None: no settled label; excluded, never 0)."""

    task_id: str
    scope: str
    lesson_id: str
    stage: str  # improver: `<stage><round>` (e.g. `propose1`); executor: `task`
    shown: bool
    p_show: float  # P(show) of this decision
    outcome: float | None
    covariates: Mapping[str, float] = field(default_factory=dict)
    stratum: str = ""
    pre_treatment: bool = True  # False: an executor lesson met only through `evoh_recall`
    seed: int | None = None

    @property
    def propensity(self) -> float:
        """The probability of the executed action."""
        return self.p_show if self.shown else 1.0 - self.p_show


def _clipped(w: float, clip: float) -> tuple[float, bool]:
    """`w` capped at `clip` (a weight within rounding of the cap, such as 1 / 0.05, is not counted as clipped)."""
    if w > clip * (1.0 + 1e-9):
        return float(clip), True
    return w, False


def _weight(u: InclusionUnit, clip: float) -> tuple[float, bool]:
    """The (clipped) inverse-propensity weight of the executed action, and whether clipping changed it."""
    return _clipped(1.0 / u.propensity, clip)


def kish_ess(weights: Sequence[float]) -> float:
    """Kish's effective sample size (Σw)² / Σw² (0 for no weights)."""
    s2 = sum(w * w for w in weights)
    return round(sum(weights) ** 2 / s2, 6) if s2 > 0 else 0.0


def _hajek_means(units: Sequence[InclusionUnit], clip: float) -> tuple[float | None, float | None]:
    num = {True: 0.0, False: 0.0}
    den = {True: 0.0, False: 0.0}
    for u in units:
        w, _ = _weight(u, clip)
        num[u.shown] += w * float(u.outcome)  # type: ignore[arg-type]
        den[u.shown] += w
    return (num[True] / den[True] if den[True] > 0 else None, num[False] / den[False] if den[False] > 0 else None)


def _hajek_diff(units: Sequence[InclusionUnit], clip: float) -> float | None:
    m1, m0 = _hajek_means(units, clip)
    return None if m1 is None or m0 is None else m1 - m0


def _quantile(sorted_vals: Sequence[float], q: float) -> float:
    """Linear-interpolation quantile of sorted values."""
    pos = (len(sorted_vals) - 1) * q
    lo = math.floor(pos)
    hi = min(lo + 1, len(sorted_vals) - 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo)


def cluster_bootstrap(units: Sequence[Any], stat: Callable[[list[Any]], float | None], *, n_boot: int, seed: int,
                      alpha: float = 0.05, cluster: Callable[[Any], str] = lambda u: u.task_id) -> dict[str, Any]:
    """Percentile interval of `stat` over resamples of whole clusters (tasks) with replacement.

    A replicate whose statistic is undefined (for example, one arm empty) is skipped and counted; with fewer than two
    clusters, or fewer than half the replicates valid, there is no interval."""
    groups: dict[str, list[Any]] = {}
    for u in units:
        groups.setdefault(cluster(u), []).append(u)
    keys = sorted(groups)
    out: dict[str, Any] = {"unit": "task", "replicates": int(n_boot), "valid": 0, "seed": int(seed), "level": round(1.0 - alpha, 6),
                           "ci": None}
    if len(keys) < 2 or n_boot <= 0:
        out["note"] = "fewer than two tasks" if len(keys) < 2 else "no replicates"
        return out
    rng = random.Random(seed)
    vals: list[float] = []
    for _ in range(int(n_boot)):
        sample = [u for _k in keys for u in groups[keys[rng.randrange(len(keys))]]]
        v = stat(sample)
        if v is not None and math.isfinite(v):
            vals.append(float(v))
    vals.sort()
    out["valid"] = len(vals)
    if len(vals) * 2 < n_boot:
        out["note"] = "fewer than half the replicates had both arms"
        return out
    out["ci"] = [round(_quantile(vals, alpha / 2), 6), round(_quantile(vals, 1 - alpha / 2), 6)]
    return out


def _split(units: Iterable[InclusionUnit], include_post_treatment: bool) -> tuple[list[InclusionUnit], dict[str, int]]:
    kept: list[InclusionUnit] = []
    excluded = {"missing_outcome": 0, "post_treatment": 0}
    for u in units:
        if not u.pre_treatment and not include_post_treatment:
            excluded["post_treatment"] += 1
        elif u.outcome is None or not math.isfinite(float(u.outcome)):
            excluded["missing_outcome"] += 1
        else:
            kept.append(u)
    return kept, excluded


def _diagnostics(units: Sequence[InclusionUnit], clip: float) -> dict[str, Any]:
    """Effective sample size, overlap and clipping of `units` (task-level dependence: tasks and cluster sizes)."""
    w: dict[bool, list[float]] = {True: [], False: []}
    clipped = 0
    for u in units:
        wi, c = _weight(u, clip)
        w[u.shown].append(wi)
        clipped += int(c)
    per_task: dict[str, int] = {}
    for u in units:
        per_task[u.task_id] = per_task.get(u.task_id, 0) + 1
    return {
        "ess": {"shown": kish_ess(w[True]), "omitted": kish_ess(w[False]), "total": kish_ess(w[True] + w[False])},
        "overlap": {"min_p_show": min((u.p_show for u in units), default=None), "max_p_show": max((u.p_show for u in units), default=None),
                    "min_propensity": min((u.propensity for u in units), default=None),
                    "max_propensity": max((u.propensity for u in units), default=None)},
        "clipping": {"clip": float(clip), "clipped": clipped, "share_clipped": round(clipped / len(units), 6) if units else 0.0},
        "dependence": {"tasks": len(per_task), "max_units_per_task": max(per_task.values(), default=0),
                       "mean_units_per_task": round(len(units) / len(per_task), 6) if per_task else 0.0},
    }


def pooled_effect(units: Sequence[InclusionUnit], *, clip: float = DEFAULT_WEIGHT_CLIP, n_boot: int = 2000, seed: int = 0,
                  alpha: float = 0.05, include_post_treatment: bool = False) -> dict[str, Any]:
    """The primary estimand: pooled shown-vs-omitted difference of Hajek (inverse-propensity weighted) means over
    lesson-decision units, with a task-cluster bootstrap interval, effective sample sizes, overlap and clipping.

    Pass the units of one scope: improver and executor outcomes are different quantities."""
    if clip <= 1.0:
        raise ValueError(f"the weight clip must exceed 1 (a weight is 1 / propensity >= 1), got {clip}")
    kept, excluded = _split(units, include_post_treatment)
    m1, m0 = _hajek_means(kept, clip)
    out: dict[str, Any] = {
        "estimand": "pooled shown vs omitted",
        "estimator": "hajek",
        "channel": "randomized_treatment_effect",
        "scopes": sorted({u.scope for u in kept}),
        "units": len(kept),
        "tasks": len({u.task_id for u in kept}),
        "lessons": len({(u.scope, u.lesson_id) for u in kept}),
        "shown": sum(1 for u in kept if u.shown),
        "omitted": sum(1 for u in kept if not u.shown),
        "excluded": excluded,
        "mean_shown": None if m1 is None else round(m1, 6),
        "mean_omitted": None if m0 is None else round(m0, 6),
        "estimate": None if m1 is None or m0 is None else round(m1 - m0, 6),
        "estimable": m1 is not None and m0 is not None,
        **_diagnostics(kept, clip),
    }
    out["bootstrap"] = cluster_bootstrap(kept, lambda s: _hajek_diff(s, clip), n_boot=n_boot, seed=seed, alpha=alpha) \
        if out["estimable"] else {"unit": "task", "replicates": 0, "valid": 0, "ci": None, "note": "an arm is empty"}
    return out


# Outcome models for the doubly robust estimator. Each is fitted on the units of OTHER tasks (leave-one-task-out
# cross-fitting), so a unit's prediction never depends on its own task's assignments or outcomes.


def _solve(a: list[list[float]], b: list[float]) -> list[float]:
    """Gaussian elimination with partial pivoting (small, well-conditioned ridge systems)."""
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(m[r][col]))
        if abs(m[piv][col]) < 1e-12:
            raise ValueError("singular outcome-model system")
        m[col], m[piv] = m[piv], m[col]
        for r in range(n):
            if r != col and m[r][col] != 0.0:
                f = m[r][col] / m[col][col]
                for c in range(col, n + 1):
                    m[r][c] -= f * m[col][c]
    return [m[i][n] / m[i][i] for i in range(n)]


def _ridge(rows: Sequence[Sequence[float]], ys: Sequence[float], lam: float) -> list[float]:
    """Ridge coefficients with an unpenalized intercept (`rows` carry the leading 1)."""
    k = len(rows[0])
    a = [[sum(r[i] * r[j] for r in rows) + (lam if i == j and i > 0 else 0.0) for j in range(k)] for i in range(k)]
    b = [sum(r[i] * y for r, y in zip(rows, ys)) for i in range(k)]
    return _solve(a, b)


def _mean(xs: Sequence[float]) -> float | None:
    return sum(xs) / len(xs) if xs else None


def _stratum_prediction(train: Sequence[InclusionUnit], u: InclusionUnit, arm: bool) -> tuple[float, bool]:
    """`(prediction, exact)`: the arm's mean outcome in `u`'s stratum (exact), else the arm's, else the overall mean,
    else 0 (the last three are fallbacks)."""
    pools = ([t for t in train if t.shown is arm and t.stratum == u.stratum], [t for t in train if t.shown is arm], list(train))
    for level, pool in enumerate(pools):
        m = _mean([float(t.outcome) for t in pool])  # type: ignore[arg-type]
        if m is not None:
            return m, level == 0
    return 0.0, False


def _cross_fit(units: Sequence[InclusionUnit], *, model: str, features: Sequence[str], ridge_lambda: float) -> list[tuple[float, float, int]]:
    """Per unit: (m1, m0, fallbacks), the predicted outcomes under show and omit from the other tasks' units."""
    preds: list[tuple[float, float, int]] = []
    cache: dict[tuple[str, bool], list[float] | None] = {}
    for u in units:
        train = [t for t in units if t.task_id != u.task_id]
        pair: list[float] = []
        fallbacks = 0
        for arm in (True, False):
            if model == "ridge":
                key = (u.task_id, arm)
                if key not in cache:
                    tr = [t for t in train if t.shown is arm]
                    cache[key] = _ridge([[1.0, *[float(t.covariates.get(f, 0.0)) for f in features]] for t in tr],
                                        [float(t.outcome) for t in tr], ridge_lambda) if tr else None  # type: ignore[arg-type]
                beta = cache[key]
                if beta is not None:
                    pair.append(beta[0] + sum(b * float(u.covariates.get(f, 0.0)) for b, f in zip(beta[1:], features)))
                    continue
            pred, exact = _stratum_prediction(train, u, arm)
            pair.append(pred)
            fallbacks += int(model == "ridge" or not exact)
        preds.append((pair[0], pair[1], fallbacks))
    return preds


def _lesson_estimates(units: Sequence[InclusionUnit], preds: Sequence[tuple[float, float, int]], clip: float) -> dict[str, float | None]:
    """Horvitz-Thompson IPS, Hajek and AIPW (doubly robust) estimates of Δ_l on one lesson's units."""
    n = len(units)
    if n == 0:
        return {"ips": None, "hajek": None, "dr": None}
    ht = dr = 0.0
    for u, (m1, m0, _f) in zip(units, preds):
        w1, _ = _clipped(1.0 / u.p_show, clip)
        w0, _ = _clipped(1.0 / (1.0 - u.p_show), clip)
        y = float(u.outcome)  # type: ignore[arg-type]
        a = 1.0 if u.shown else 0.0
        ht += a * w1 * y - (1.0 - a) * w0 * y
        dr += m1 - m0 + a * w1 * (y - m1) - (1.0 - a) * w0 * (y - m0)
    return {"ips": ht / n, "hajek": _hajek_diff(units, clip), "dr": dr / n}


def per_lesson_effects(units: Sequence[InclusionUnit], *, clip: float = DEFAULT_WEIGHT_CLIP, outcome_model: str = "stratum",
                       features: Sequence[str] | None = None, ridge_lambda: float = 1.0, n_boot: int = 1000, seed: int = 0,
                       alpha: float = 0.05, include_post_treatment: bool = False) -> list[dict[str, Any]]:
    """Per-lesson estimates of Δ_l: Horvitz-Thompson IPS, Hajek and doubly robust (AIPW), each with a task-cluster
    bootstrap interval, plus effective sample sizes, overlap, clipping and task-level dependence.

    The DR outcome model (`stratum` means or `ridge` on the declared `features`, default: every covariate present) is
    fitted per scope on the other tasks' units of every lesson (leave-one-task-out); its predictions are held fixed
    across bootstrap replicates. A lesson needs units in both arms to be `estimable`."""
    if outcome_model not in OUTCOME_MODELS:
        raise ValueError(f"unknown outcome model {outcome_model!r}; expected one of {OUTCOME_MODELS}")
    if clip <= 1.0:
        raise ValueError(f"the weight clip must exceed 1 (a weight is 1 / propensity >= 1), got {clip}")
    if outcome_model == "ridge" and ridge_lambda <= 0:
        raise ValueError(f"ridge_lambda must be > 0, got {ridge_lambda}")
    out: list[dict[str, Any]] = []
    all_units = list(units)
    for scope in sorted({u.scope for u in all_units}):
        kept, _ = _split((u for u in all_units if u.scope == scope), include_post_treatment)
        feats = sorted({k for u in kept for k in u.covariates}) if features is None else list(features)
        preds = _cross_fit(kept, model=outcome_model, features=feats, ridge_lambda=ridge_lambda)
        by_lesson: dict[str, list[int]] = {}
        for i, u in enumerate(kept):
            by_lesson.setdefault(u.lesson_id, []).append(i)
        all_scope = [u for u in all_units if u.scope == scope]
        for lid in sorted(by_lesson):
            idx = by_lesson[lid]
            lu = [kept[i] for i in idx]
            lp = [preds[i] for i in idx]
            est = _lesson_estimates(lu, lp, clip)
            estimable = any(u.shown for u in lu) and any(not u.shown for u in lu)
            _, excl = _split((u for u in all_scope if u.lesson_id == lid), include_post_treatment)
            pairs = list(zip(lu, lp))
            boots: dict[str, Any] = {}
            for name in ("ips", "hajek", "dr"):
                def stat(sample: list[tuple[InclusionUnit, tuple[float, float, int]]], name: str = name) -> float | None:
                    if not (any(u.shown for u, _ in sample) and any(not u.shown for u, _ in sample)):
                        return None
                    return _lesson_estimates([u for u, _ in sample], [p for _, p in sample], clip)[name]
                boots[name] = cluster_bootstrap(pairs, stat, n_boot=n_boot, seed=derive_seed(seed, scope, lid, name), alpha=alpha,
                                                cluster=lambda pr: pr[0].task_id) if estimable else \
                    {"unit": "task", "replicates": 0, "valid": 0, "ci": None, "note": "an arm is empty"}
            out.append({
                "scope": scope,
                "lesson_id": lid,
                "estimand": ESTIMAND,
                "channel": "randomized_treatment_effect",
                "units": len(lu),
                "tasks": len({u.task_id for u in lu}),
                "shown": sum(1 for u in lu if u.shown),
                "omitted": sum(1 for u in lu if not u.shown),
                "excluded": excl,
                "estimable": estimable,
                "ips": None if not estimable or est["ips"] is None else round(est["ips"], 6),
                "hajek": None if not estimable or est["hajek"] is None else round(est["hajek"], 6),
                "dr": None if not estimable or est["dr"] is None else round(est["dr"], 6),
                "intervals": {name: b.get("ci") for name, b in boots.items()},
                "bootstrap": boots,
                "outcome_model": {"kind": outcome_model, "features": feats if outcome_model == "ridge" else ["stratum"],
                                  "ridge_lambda": ridge_lambda if outcome_model == "ridge" else None,
                                  "fallbacks": sum(p[2] for p in lp), "cross_fit": "leave-one-task-out"},
                **_diagnostics(lu, clip),
            })
    return out


# ── extraction from a stream directory ───────────────────────────────────────────────────────


def staged_artifacts(stream_dir: Path, *, committed_only: bool = True) -> list[dict[str, Any]]:
    """The staged task artifacts of a stream directory (`blocks/<block>/staging/<task>.json`).

    `committed_only`: only the tasks of blocks committed up to `state/CURRENT` (each `state/vNNNN/commit.json` of kind
    `block` names its block and tasks); otherwise every staged file, without the audit copies of capped attempts."""
    sdir = Path(stream_dir)
    if not committed_only:
        return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(sdir.glob("blocks/*/staging/*.json"))
                if ".capped-" not in p.name]
    cur = sdir / "state" / "CURRENT"
    if not cur.is_file():
        raise FileNotFoundError(f"{sdir} has no published state (state/CURRENT)")
    upto = int(cur.read_text(encoding="utf-8").strip().lstrip("v"))
    out: list[dict[str, Any]] = []
    for n in range(1, upto + 1):
        meta_path = sdir / "state" / f"v{n:04d}" / "commit.json"
        if not meta_path.is_file():
            continue
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if meta.get("kind", "block") != "block":
            continue
        for tid in meta.get("tasks") or ():
            sp = sdir / "blocks" / str(meta.get("block_id")) / "staging" / f"{tid}.json"
            if sp.is_file():
                out.append(json.loads(sp.read_text(encoding="utf-8")))
    return out


def units_from_artifact(art: Mapping[str, Any]) -> tuple[list[InclusionUnit], list[str]]:
    """The inclusion units of one staged task, joined with their outcomes, and the task's conformance problems.

    Executor units of a task with conformance problems (an omitted lesson exposed, a lesson exposed without a
    decision, a decision the sidecar applied differently) are dropped: their treatment is not what was logged."""
    rows = [d for d in art.get("decisions") or () if isinstance(d, Mapping) and d.get("kind") == DECISION_KIND]
    tele = art.get("telemetry") or {}
    problems = [str(p) for p in ((tele.get("lesson_randomization") or {}).get("problems") or ())]
    if not rows:
        return [], problems
    task_id = str(art.get("task_id"))
    base = [float(x) for x in art.get("base_run_outcomes") or () if x is not None]
    base_mean = sum(base) / len(base) if base else None
    rewards = tele.get("rewards") or {}
    units: list[InclusionUnit] = []

    imp = [r for r in rows if r.get("scope") == "improver"]
    groups: dict[tuple[str, Any], list[Mapping[str, Any]]] = {}
    for r in imp:
        groups.setdefault((str(r.get("stage")), r.get("round")), []).append(r)
    for (stage, rnd), grp in sorted(groups.items(), key=lambda kv: (kv[0][0], str(kv[0][1]))):
        n_shown = sum(1 for r in grp if r.get("shown") is True)
        for r in grp:
            diffs = [float(q) - base_mean for rid in (r.get("candidates") or {}).values()
                     if rid is not None and (q := rewards.get(rid)) is not None and base_mean is not None]
            units.append(InclusionUnit(
                task_id=task_id, scope="improver", lesson_id=str(r.get("lesson_id")), stage=f"{stage}{rnd}",
                shown=r.get("shown") is True, p_show=float((r.get("probabilities") or {}).get("show", r.get("p"))),
                outcome=round(sum(diffs) / len(diffs), 6) if diffs else None,
                covariates={"rank": float(r.get("rank") or 0), "n_retrieved": float(len(grp)),
                            "n_other_shown": float(n_shown - int(r.get("shown") is True)), "round": float(rnd or 0),
                            "compose": 1.0 if stage == "compose" else 0.0},
                stratum=f"improver:{stage}", seed=r.get("seed"),
            ))

    exe = [r for r in rows if r.get("scope") == "executor"]
    if exe and not problems:
        block = [r for r in exe if "block" in (r.get("retrieved_via") or ())]
        n_shown = sum(1 for r in block if r.get("shown") is True)
        for r in exe:
            in_block = "block" in (r.get("retrieved_via") or ())
            units.append(InclusionUnit(
                task_id=task_id, scope="executor", lesson_id=str(r.get("lesson_id")), stage="task",
                shown=r.get("shown") is True, p_show=float((r.get("probabilities") or {}).get("show", r.get("p"))),
                outcome=None if base_mean is None else round(base_mean, 6),
                covariates={"rank": float(r.get("rank") if r.get("rank") is not None else len(block)),
                            "n_retrieved": float(len(block)),
                            "n_other_shown": float(n_shown - int(in_block and r.get("shown") is True))},
                stratum="executor:task", pre_treatment=in_block, seed=r.get("seed"),
            ))
    return units, problems


def extract_units(stream_dir: Path, *, committed_only: bool = True) -> tuple[list[InclusionUnit], dict[str, list[str]]]:
    """Every inclusion unit of a stream directory and the conformance problems per task."""
    units: list[InclusionUnit] = []
    problems: dict[str, list[str]] = {}
    for art in staged_artifacts(stream_dir, committed_only=committed_only):
        us, probs = units_from_artifact(art)
        units.extend(us)
        if probs:
            problems[str(art.get("task_id"))] = probs
    return units, problems


def analyze_units(units: Sequence[InclusionUnit], *, clip: float = DEFAULT_WEIGHT_CLIP, n_boot: int = 2000, seed: int = 0,
                  alpha: float = 0.05, outcome_model: str = "stratum", features: Sequence[str] | None = None,
                  ridge_lambda: float = 1.0, include_post_treatment: bool = False) -> dict[str, Any]:
    """The P5 report: pooled shown-vs-omitted per scope (primary) and per-lesson IPS, Hajek and DR estimates."""
    by_scope = {s: [u for u in units if u.scope == s] for s in SCOPES}
    return {
        "schema": REPORT_SCHEMA,
        "estimand": ESTIMAND,
        "primary": "pooled shown vs omitted (Hajek), per scope",
        "settings": {"clip": clip, "n_boot": n_boot, "seed": seed, "alpha": alpha, "outcome_model": outcome_model,
                     "features": None if features is None else list(features), "ridge_lambda": ridge_lambda,
                     "include_post_treatment": include_post_treatment},
        "units": {s: len(us) for s, us in by_scope.items()},
        "pooled": {s: pooled_effect(us, clip=clip, n_boot=n_boot, seed=derive_seed(seed, "pooled", s), alpha=alpha,
                                    include_post_treatment=include_post_treatment) for s, us in by_scope.items()},
        "per_lesson": per_lesson_effects(units, clip=clip, outcome_model=outcome_model, features=features,
                                         ridge_lambda=ridge_lambda, n_boot=n_boot, seed=seed, alpha=alpha,
                                         include_post_treatment=include_post_treatment),
    }


def analyze_stream(stream_dir: Path, *, committed_only: bool = True, **kw: Any) -> dict[str, Any]:
    """`analyze_units` over a stream directory's staged decisions and outcomes, with the conformance problems."""
    units, problems = extract_units(stream_dir, committed_only=committed_only)
    return {**analyze_units(units, **kw), "stream_dir": str(Path(stream_dir).resolve()), "committed_only": committed_only,
            "conformance_problems": problems}

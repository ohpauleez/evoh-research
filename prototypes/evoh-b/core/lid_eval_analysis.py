"""Analysis package of the evoh-b final evaluation (P6 of `work/evoh-b/lid-eval/README.md`).

Estimators for every pre-registered hypothesis (`work/evoh-b/lid-eval/protocol/preregistration.md`), the gatekept
primary family, the overall LID verdict, the feasibility-only checkpoint report, the power simulation and the
analysis-code hash. Pure standard library (the project venv has no numpy or scipy); no model calls.

Conventions (all pre-registered):

- **Unit of analysis: the task.** Per-task values are means over a task's completed replicates; tasks that share a
  manifest group, and a composite with its constituents (P1 `lineage_group_ids`), form one CLUSTER (union-find), and
  tests and bootstraps work on cluster means.
- **Outcome-free predictors.** Condition-1 and transfer predictors use the pre-outcome PREFIX of each trajectory (the
  tool calls before the first edit, capped at the frozen k); full-trajectory versions are secondary and labelled
  concurrent association.
- **Missing outcomes are excluded, never 0.** Sub-call accuracy is correct / dispatched: a dispatched sub-call that was
  never answered counts as not correct; only `linked: true` checks count.
- **Tests.** Paired arm contrasts use the exact sign-flip permutation test of the daily gate
  (`gate.permutation_p_values`) on cluster means; bootstrap p-values use `pvalue_iters` (>= 10,000) draws and report
  their Monte Carlo error. The primary family is a fixed-sequence gatekeeping procedure (`STAGES`, `gatekeeping`).
- **Blinding and frozen inputs.** Pilot mode reads DEV single-task rows and pilot-panel rows of non-confirmatory
  purposes. Confirmatory mode reads only rows of `purpose: confirmatory` from the evaluation ids, arms and DEV task list
  declared in `analysis_spec.json`, refuses anything undeclared, and refuses to run unless `analysis_code_sha256()`
  equals the frozen hash.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field, is_dataclass, replace
import datetime as _dt
import hashlib
import inspect
import itertools
import json
import math
from pathlib import Path
import random
import statistics
import types
from typing import Any, Callable, Iterable, Mapping, Sequence

from . import gate
from . import lid_eval as LE
from . import lid_telemetry as LT

SPEC_SCHEMA = "evoh.lid_eval_analysis_spec/v2"
RESULTS_SCHEMA = "evoh.lid_eval_results/v2"
POWER_SCHEMA = "evoh.lid_eval_power/v2"
FREEZE_SCHEMA = "evoh.lid_eval_freeze/v1"
CHECKPOINT_SCHEMA = "evoh.lid_eval_checkpoint/v1"
PROTOCOL_DIR = LE.PROTOCOL_DIR
SPEC_PATH = PROTOCOL_DIR / "analysis_spec.json"
FREEZE_PATH = PROTOCOL_DIR / "freeze.json"
POWER_PATH = PROTOCOL_DIR / "power.json"
CORE_DIR = Path(__file__).resolve().parent
EXPOSURE_LOG = PROTOCOL_DIR.parent / "assignment" / "exposures.jsonl"

# Fixed-sequence gatekeeping (preregistration §5): stage s is tested, with Holm at alpha within the stage, only when
# EVERY hypothesis of stage s - 1 holds. C1-NI is the Condition-1 non-inferiority test on held-out tasks.
STAGES = (("LID-1",), ("LID-2", "LID-3a", "C1-NI"), ("LID-4", "LID-5", "LID-3b", "CG-1"))
PRIMARY_FAMILY = tuple(h for stage in STAGES for h in stage)
SECONDARY_FAMILY = ("RET-1:s1", "RET-1:s2", "RET-2", "CAUS-1:tree", "CAUS-1:programs", "CAUS-1:interaction", "CAUS-2")
LID_ARMS = ("stock", "h0", "h0p", "h0p-unbounded", "s1", "s1-noprog", "s2")
DECLARED_ARMS = LID_ARMS + ("s1-lessons", "bo4:h0p", "bo4:s1", "prep:s1", "prep:f", "rec:s1", "rec:f")
PILOT_PURPOSES = ("reference", "pilot", "checkpoint")

DEFAULT_SPEC: dict[str, Any] = {
    "schema": SPEC_SCHEMA,
    "alpha": 0.05,
    "k": LE.K_NEIGHBORS,
    "bootstrap_iters": 2000,
    "pvalue_iters": 10000,
    "permutations": 9999,
    "seed": LE.DEFAULT_SEED,
    "reference_families": list(LE.DEFAULT_REFERENCE_FAMILIES),
    "primary_representation_fallback": "prefix_abstract",
    # Filled before the freeze: confirmatory mode refuses to run while any of these is null.
    "inputs": {"confirmatory_eval_ids": None, "dev_reference_tasks": None, "arms": list(DECLARED_ARMS),
               "replicates": {"heldout": 3, "dev": {"h0p": 4, "default": 2}},
               "note": "evaluation ids and the DEV reference task list are declared before the freeze"},
    "lid_arms": list(LID_ARMS),
    "stages": [list(s) for s in STAGES],
    "lid1": {"id_families": ["fault"], "ood_families": ["raf", "logprof"], "measure": "sim_knn_success", "min_auc": 0.6},
    "lid2": {"arms": ["h0p"], "margin": 0.10},
    "cond1": {"arm": "h0p", "margin_fallback": 0.05},
    "lid3a": {"level_arm": "h0p", "margin": 0.10, "corr_arms": ["stock", "h0", "h0p", "h0p-unbounded"]},
    "lid3b": {"arms": ["h0p", "h0p-unbounded"]},
    "lid4": {"treatment": "h0p", "control": "h0", "measure": "sim_knn_success",
             "supporting": [{"treatment": "s1", "control": "h0p", "measure": "sim_knn_success"},
                            {"treatment": "s1", "control": "s1-noprog", "measure": "sim_knn_success"},
                            {"treatment": "h0p", "control": "h0", "measure": "sim_combined", "composites_only": True},
                            {"treatment": "s1", "control": "h0p", "measure": "oracle_accuracy"}]},
    "lid5": {"bounded": "h0p", "unbounded": "h0p-unbounded"},
    "cg1": {"treatment": "h0p", "control": "h0", "solved_threshold": 0.6667},
    "ret1": {"champions": ["s1", "s2"], "baseline": "h0p"},
    "ret2": {"retention": "s1", "search": "bo4:h0p", "baseline": "h0p", "noninferiority_margin": 0.05,
             "learning_cost_usd": {}, "value_per_pass_usd": None},
    "caus1": {"factors": ["tree", "programs"],
              "cells": {"h0": [], "h0p": ["programs"], "s1-noprog": ["tree"], "s1": ["tree", "programs"]}},
    "caus2": {"scope": "improver"},
    "proc1": {"pairs": [["rec:s1", "rec:f"], ["prep:s1", "prep:f"]]},
    "families": {"secondary": list(SECONDARY_FAMILY)},
    "bayes": {"iters": 3000, "warmup": 1000, "chains": 2},
    "checkpoint": {"min_lid1_auc": 0.6, "min_program_call_share": 0.30, "min_checked_subcalls": 30,
                   "max_stream_task_cost_usd": 6.0, "max_infra_failure_share": 0.05, "min_lid2_power": 0.8},
}


# --------------------------------------------------------------------------------------------------
# Statistics primitives (pure Python)
# --------------------------------------------------------------------------------------------------


def fmean(xs: Iterable[float]) -> float | None:
    v = list(xs)
    return sum(v) / len(v) if v else None


def _r(x: Any, nd: int = 4) -> Any:
    if isinstance(x, float):
        return round(x, nd) if math.isfinite(x) else None
    if isinstance(x, list):
        return [_r(v, nd) for v in x]
    return x


def quantile(sorted_vals: Sequence[float], q: float) -> float:
    return LE._quantile(sorted_vals, q)


def holm(pvalues: Mapping[str, float | None], alpha: float = 0.05) -> dict[str, dict[str, Any]]:
    """Holm step-down over a planned family; a missing p (test not computable) counts as 1 and is never rejected."""
    items = [(name, 1.0 if p is None or not math.isfinite(float(p)) else min(1.0, max(0.0, float(p))))
             for name, p in pvalues.items()]
    m = len(items)
    order = sorted(range(m), key=lambda i: (items[i][1], items[i][0]))
    out: dict[str, dict[str, Any]] = {}
    running = 0.0
    still = True
    for rank, i in enumerate(order):
        name, p = items[i]
        adj = min(1.0, (m - rank) * p)
        running = max(running, adj)
        reject = still and p <= alpha / (m - rank) + 1e-12 and pvalues.get(name) is not None
        if not reject:
            still = False
        out[name] = {"p": None if pvalues.get(name) is None else p, "p_holm": running, "reject": bool(reject),
                     "available": pvalues.get(name) is not None}
    return out


def sign_flip(values: Sequence[float]) -> dict[str, Any]:
    """Exact sign-flip permutation p-values of the mean of `values` (the daily gate's statistic, margin 0)."""
    vals = [float(v) for v in values]
    if not vals:
        return {"n": 0, "mean": None, "p_greater": None, "p_less": None, "p_two_sided": None}
    p_greater, p_less, _ = gate.permutation_p_values(vals)
    return {"n": len(vals), "mean": statistics.fmean(vals), "p_greater": p_greater, "p_less": p_less,
            "p_two_sided": min(1.0, 2 * min(p_greater, p_less))}


def cluster_bootstrap(items: Sequence[tuple[str, Any]], stat: Callable[[list[Any]], float | None], *, iters: int,
                      seed: int, strata: Callable[[str], str] | None = None) -> dict[str, Any]:
    """Percentile bootstrap over clusters (items are `(cluster, payload)`; a drawn cluster brings all its payloads).
    With `strata`, clusters are resampled within each stratum (e.g. DEV and held-out separately)."""
    by: dict[str, list[Any]] = {}
    for c, x in items:
        by.setdefault(c, []).append(x)
    groups: dict[str, list[str]] = {}
    for c in sorted(by):
        groups.setdefault(strata(c) if strata else "", []).append(c)
    rng = random.Random(seed)
    draws: list[float] = []
    for _ in range(iters):
        sample: list[Any] = []
        for cl in groups.values():
            for _ in range(len(cl)):
                sample.extend(by[cl[rng.randrange(len(cl))]])
        v = stat(sample)
        if v is not None and math.isfinite(v):
            draws.append(float(v))
    draws.sort()
    if not draws:
        return {"draws": [], "ci95": None, "ci90": None, "se": None, "n_draws": 0}
    return {"draws": draws, "ci95": [quantile(draws, 0.025), quantile(draws, 0.975)],
            "ci90": [quantile(draws, 0.05), quantile(draws, 0.95)],
            "se": statistics.stdev(draws) if len(draws) > 1 else None, "n_draws": len(draws)}


def mc_se(p: float | None, b: int) -> float | None:
    return LE.mc_se(p, b)


def bootstrap_p_greater(draws: Sequence[float], null: float = 0.0) -> float | None:
    """One-sided percentile-bootstrap p for `theta > null`: (1 + #{draw <= null}) / (1 + B)."""
    if not draws:
        return None
    return (1 + sum(1 for d in draws if d <= null)) / (1 + len(draws))


def tost_bootstrap(draws: Sequence[float], margin: float) -> float | None:
    """TOST p-value from bootstrap draws: max(P*(d <= -margin), P*(d >= margin)) (add-one); equivalence at level
    alpha iff the (1 - 2 alpha) percentile interval lies inside (-margin, margin)."""
    if not draws:
        return None
    b = len(draws)
    lo = (1 + sum(1 for d in draws if d <= -margin)) / (1 + b)
    hi = (1 + sum(1 for d in draws if d >= margin)) / (1 + b)
    return max(lo, hi)


def pearson(x: Sequence[float], y: Sequence[float]) -> float | None:
    n = len(x)
    if n < 3:
        return None
    mx, my = statistics.fmean(x), statistics.fmean(y)
    sxx = sum((a - mx) ** 2 for a in x)
    syy = sum((b - my) ** 2 for b in y)
    if sxx <= 0 or syy <= 0:
        return None
    return sum((a - mx) * (b - my) for a, b in zip(x, y)) / math.sqrt(sxx * syy)


def permutation_corr_greater(x: Sequence[float], y: Sequence[float], *, perms: int, seed: int) -> float | None:
    """One-sided Monte Carlo permutation p for corr(x, y) > 0 (x permuted; add-one estimate)."""
    r0 = pearson(x, y)
    if r0 is None:
        return None
    rng = random.Random(seed)
    xs = list(x)
    hits = 0
    for _ in range(perms):
        rng.shuffle(xs)
        r = pearson(xs, y)
        if r is not None and r >= r0 - 1e-12:
            hits += 1
    return (1 + hits) / (1 + perms)


def permutation_mean_diff(a: Sequence[float], b: Sequence[float], *, perms: int, seed: int) -> dict[str, Any]:
    """Two-sample Monte Carlo permutation test of mean(a) - mean(b): two-sided and one-sided (a > b) p (add-one)."""
    if not a or not b:
        return {"diff": None, "p_two_sided": None, "p_greater": None, "n_a": len(a), "n_b": len(b)}
    d0 = statistics.fmean(a) - statistics.fmean(b)
    pool = list(a) + list(b)
    rng = random.Random(seed)
    two = greater = 0
    for _ in range(perms):
        rng.shuffle(pool)
        d = statistics.fmean(pool[:len(a)]) - statistics.fmean(pool[len(a):])
        two += abs(d) >= abs(d0) - 1e-12
        greater += d >= d0 - 1e-12
    return {"diff": d0, "p_two_sided": (1 + two) / (1 + perms), "p_greater": (1 + greater) / (1 + perms),
            "n_a": len(a), "n_b": len(b), "permutations": perms}


def solve_linear(a: list[list[float]], b: list[float]) -> list[float] | None:
    """Gaussian elimination with partial pivoting; None when singular."""
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(m[r][col]))
        if abs(m[piv][col]) < 1e-12:
            return None
        m[col], m[piv] = m[piv], m[col]
        for r in range(n):
            if r != col and m[r][col] != 0.0:
                f = m[r][col] / m[col][col]
                for c in range(col, n + 1):
                    m[r][c] -= f * m[col][c]
    return [m[i][n] / m[i][i] for i in range(n)]


def ols(x_rows: Sequence[Sequence[float]], y: Sequence[float]) -> list[float] | None:
    """Least squares coefficients (normal equations); None when the design is singular or too small."""
    if not x_rows or len(x_rows) <= len(x_rows[0]):
        return None
    p = len(x_rows[0])
    xtx = [[sum(r[i] * r[j] for r in x_rows) for j in range(p)] for i in range(p)]
    xty = [sum(r[i] * yy for r, yy in zip(x_rows, y)) for i in range(p)]
    return solve_linear(xtx, xty)


def _expit(z: float) -> float:
    if z >= 0:
        return 1.0 / (1.0 + math.exp(-z))
    e = math.exp(z)
    return e / (1.0 + e)


def _log1pexp(z: float) -> float:
    return z + math.log1p(math.exp(-z)) if z > 0 else math.log1p(math.exp(z))


def logistic_map(x_rows: Sequence[Sequence[float]], y: Sequence[float], *, prior_sd: float = 2.5,
                 intercept_sd: float = 10.0, max_iter: int = 100) -> list[float] | None:
    """MAP logistic regression (Newton) with N(0, prior_sd^2) priors on the slopes (column 0 is the intercept,
    N(0, intercept_sd^2)): finite under separation, as in Gelman et al.'s weakly informative default. Identical
    covariate rows are aggregated to binomial cells first."""
    if not x_rows:
        return None
    agg: dict[tuple[float, ...], list[float]] = {}
    for r, yy in zip(x_rows, y):
        c = agg.setdefault(tuple(float(v) for v in r), [0.0, 0.0])
        c[0] += float(yy)
        c[1] += 1.0
    cells = [(list(x), k, n) for x, (k, n) in agg.items()]
    p = len(x_rows[0])
    beta = [0.0] * p
    prec = [1.0 / intercept_sd ** 2] + [1.0 / prior_sd ** 2] * (p - 1)
    for _ in range(max_iter):
        grad = [-prec[j] * beta[j] for j in range(p)]
        hess = [[(prec[i] if i == j else 0.0) for j in range(p)] for i in range(p)]
        for x, k, n in cells:
            mu = _expit(sum(b * v for b, v in zip(beta, x)))
            w = n * mu * (1 - mu)
            for i in range(p):
                grad[i] += (k - n * mu) * x[i]
                for j in range(p):
                    hess[i][j] += w * x[i] * x[j]
        step = solve_linear(hess, grad)
        if step is None:
            return None
        beta = [b + s for b, s in zip(beta, step)]
        if max(abs(s) for s in step) < 1e-9:
            break
    return beta


def icc_oneway(groups: Sequence[Sequence[float]]) -> dict[str, Any]:
    """One-way random-effects ANOVA ICC (unbalanced n0 correction; truncated at 0)."""
    gs = [list(g) for g in groups if len(g) >= 1]
    k = len(gs)
    n = sum(len(g) for g in gs)
    if k < 2 or n <= k:
        return {"icc": None, "groups": k, "n": n}
    grand = sum(sum(g) for g in gs) / n
    msb = sum(len(g) * (statistics.fmean(g) - grand) ** 2 for g in gs) / (k - 1)
    msw = sum((v - statistics.fmean(g)) ** 2 for g in gs for v in g) / (n - k)
    n0 = (n - sum(len(g) ** 2 for g in gs) / n) / (k - 1)
    var_b = max(0.0, (msb - msw) / n0) if n0 > 0 else 0.0
    tot = var_b + msw
    return {"icc": (var_b / tot) if tot > 0 else None, "var_between": var_b, "var_within": msw, "groups": k, "n": n}


def variance_components(cells: Mapping[tuple[str, str], Sequence[float]]) -> dict[str, Any]:
    """Two-way random-effects variance components (task, arm, task x arm, residual) by ANOVA moments on the balanced
    subset: tasks with at least r runs in every arm, r = the modal cell size (>= 2), first r replicates."""
    arms = sorted({a for _, a in cells})
    tasks = sorted({t for t, _ in cells})
    sizes = Counter(len(v) for v in cells.values() if len(v) >= 2)
    if len(arms) < 2 or not sizes:
        return {"available": False, "reason": "needs >= 2 arms and cells with >= 2 runs"}
    r = sizes.most_common(1)[0][0]
    keep = [t for t in tasks if all(len(cells.get((t, a), ())) >= r for a in arms)]
    if len(keep) < 2:
        return {"available": False, "reason": "fewer than 2 tasks complete in every arm"}
    T, A = len(keep), len(arms)
    y = {(t, a): list(cells[(t, a)])[:r] for t in keep for a in arms}
    grand = statistics.fmean(v for vs in y.values() for v in vs)
    mt = {t: statistics.fmean(v for a in arms for v in y[(t, a)]) for t in keep}
    ma = {a: statistics.fmean(v for t in keep for v in y[(t, a)]) for a in arms}
    mta = {k: statistics.fmean(v) for k, v in y.items()}
    ss_t = A * r * sum((mt[t] - grand) ** 2 for t in keep)
    ss_a = T * r * sum((ma[a] - grand) ** 2 for a in arms)
    ss_ta = r * sum((mta[(t, a)] - mt[t] - ma[a] + grand) ** 2 for t in keep for a in arms)
    ss_e = sum((v - mta[k]) ** 2 for k, vs in y.items() for v in vs)
    ms_t, ms_a = ss_t / (T - 1), ss_a / (A - 1)
    ms_ta = ss_ta / ((T - 1) * (A - 1))
    ms_e = ss_e / (T * A * (r - 1)) if r > 1 else 0.0
    comp = {"task": max(0.0, (ms_t - ms_ta) / (A * r)), "arm": max(0.0, (ms_a - ms_ta) / (T * r)),
            "task_x_arm": max(0.0, (ms_ta - ms_e) / r), "residual": ms_e}
    tot = sum(comp.values())
    return {"available": True, "tasks": T, "arms": arms, "replicates": r, "components": comp,
            "shares": {k: (v / tot if tot > 0 else None) for k, v in comp.items()}}


def shapley_exact(players: Sequence[str], value: Mapping[frozenset[str], float]) -> dict[str, float]:
    """Exact Shapley values of a value function over all subsets of `players` (2^k cells)."""
    n = len(players)
    out = {}
    for p in players:
        others = [q for q in players if q != p]
        phi = 0.0
        for size in range(n):
            w = math.factorial(size) * math.factorial(n - size - 1) / math.factorial(n)
            for s in itertools.combinations(others, size):
                fs = frozenset(s)
                phi += w * (value[fs | {p}] - value[fs])
        out[p] = phi
    return out


def wilson(k: int, n: int, z: float = 1.959964) -> list[float] | None:
    if n <= 0:
        return None
    ph = k / n
    den = 1 + z * z / n
    c = (ph + z * z / (2 * n)) / den
    h = z * math.sqrt(ph * (1 - ph) / n + z * z / (4 * n * n)) / den
    return [max(0.0, c - h), min(1.0, c + h)]


def clusters_from_groups(task_groups: Mapping[str, Iterable[str]]) -> dict[str, str]:
    """Union-find: tasks sharing any group label are one cluster (cluster id = smallest member label)."""
    parent: dict[str, str] = {}

    def find(x: str) -> str:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: str, b: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    for t, gs in task_groups.items():
        labels = ["task:" + t] + ["group:" + g for g in gs if g]
        for lab in labels[1:]:
            union(labels[0], lab)
        find(labels[0])
    return {t: find("task:" + t) for t in task_groups}


# --------------------------------------------------------------------------------------------------
# Hierarchical Bayesian logistic check (random task intercepts; Metropolis within Gibbs)
# --------------------------------------------------------------------------------------------------


def hier_logistic(x_rows: Sequence[Sequence[float]], y: Sequence[float], groups: Sequence[str], *, names: Sequence[str],
                  iters: int = 3000, warmup: int = 1000, chains: int = 2, seed: int = LE.DEFAULT_SEED,
                  prior_sd: float = 2.5, intercept_sd: float = 5.0, tau_sd: float = 1.0) -> dict[str, Any]:
    """Random-intercept logistic regression, a small-sample check (HiBayES-style), sampled by Metropolis within Gibbs.

    y ~ Bernoulli(expit(x beta + u_group)), u ~ N(0, tau^2); beta_0 ~ N(0, intercept_sd^2), beta_j ~ N(0, prior_sd^2),
    tau ~ HalfNormal(tau_sd). Identical (group, covariate) rows are aggregated to binomial cells. Proposal scales
    adapt during warmup only. Reports posterior means, 95% intervals, P(beta > 0) and split R-hat across chains.
    """
    if not x_rows:
        return {"available": False, "reason": "no rows"}
    p = len(x_rows[0])
    cells: dict[tuple[str, tuple[float, ...]], list[int]] = {}
    for r, yy, g in zip(x_rows, y, groups):
        c = cells.setdefault((str(g), tuple(float(v) for v in r)), [0, 0])
        c[0] += int(round(yy))
        c[1] += 1
    gnames = sorted({g for g, _ in cells})
    gi = {g: i for i, g in enumerate(gnames)}
    cl = [(gi[g], list(x), k, n) for (g, x), (k, n) in cells.items()]
    by_group: list[list[int]] = [[] for _ in gnames]
    for idx, c in enumerate(cl):
        by_group[c[0]].append(idx)
    prior_prec = [1.0 / intercept_sd ** 2] + [1.0 / prior_sd ** 2] * (p - 1)

    def cell_ll(eta: float, k: int, n: int) -> float:
        return k * eta - n * _log1pexp(eta)

    all_draws: list[dict[str, list[float]]] = []
    accept_rates: list[dict[str, float]] = []
    for ch in range(chains):
        rng = random.Random(f"{seed}|chain{ch}")
        # Dispersed starting points (S-L4): slopes N(0, 2^2), task intercepts N(0, 1), tau spread over [0.2, 2].
        beta = [rng.gauss(0, 2.0) for _ in range(p)]
        u = [rng.gauss(0, 1.0) for _ in gnames]
        log_tau = math.log(0.2) + (math.log(2.0) - math.log(0.2)) * (ch / max(1, chains - 1))
        eta = [sum(b * v for b, v in zip(beta, x)) + u[g] for g, x, _, _ in cl]
        sb = [0.3] * p
        su = 0.8
        st = 0.3
        acc = {"beta": [0, 0], "u": [0, 0], "tau": [0, 0]}
        draws: dict[str, list[float]] = {n: [] for n in names}
        draws["tau"] = []
        for it in range(iters + warmup):
            for j in range(p):
                d = rng.gauss(0, sb[j])
                new = [e + d * c[1][j] for e, c in zip(eta, cl)]
                old_ll = sum(cell_ll(e, c[2], c[3]) for e, c in zip(eta, cl)) - 0.5 * prior_prec[j] * beta[j] ** 2
                new_ll = sum(cell_ll(e, c[2], c[3]) for e, c in zip(new, cl)) - 0.5 * prior_prec[j] * (beta[j] + d) ** 2
                ok = math.log(rng.random() + 1e-300) < new_ll - old_ll
                if ok:
                    beta[j] += d
                    eta = new
                acc["beta"][0] += ok
                acc["beta"][1] += 1
                if it < warmup and it % 50 == 49:
                    sb[j] *= 1.1 if ok else 0.95
            tau = math.exp(log_tau)
            for g, members in enumerate(by_group):
                d = rng.gauss(0, su * max(tau, 0.05))
                old = sum(cell_ll(eta[i], cl[i][2], cl[i][3]) for i in members) - 0.5 * (u[g] / tau) ** 2
                new = sum(cell_ll(eta[i] + d, cl[i][2], cl[i][3]) for i in members) - 0.5 * ((u[g] + d) / tau) ** 2
                ok = math.log(rng.random() + 1e-300) < new - old
                if ok:
                    u[g] += d
                    for i in members:
                        eta[i] += d
                acc["u"][0] += ok
                acc["u"][1] += 1
            d = rng.gauss(0, st)
            nlt = log_tau + d

            def lp_tau(lt: float) -> float:
                t = math.exp(lt)
                return (-len(u) * lt - sum(v * v for v in u) / (2 * t * t)) - t * t / (2 * tau_sd ** 2) + lt

            ok = math.log(rng.random() + 1e-300) < lp_tau(nlt) - lp_tau(log_tau)
            if ok:
                log_tau = nlt
            acc["tau"][0] += ok
            acc["tau"][1] += 1
            if it < warmup and it % 50 == 49:
                st *= 1.1 if ok else 0.95
            if it >= warmup:
                for j, n in enumerate(names):
                    draws[n].append(beta[j])
                draws["tau"].append(math.exp(log_tau))
        all_draws.append(draws)
        accept_rates.append({k: (v[0] / v[1] if v[1] else None) for k, v in acc.items()})
    summary = {}
    for n in list(names) + ["tau"]:
        pooled = sorted(v for d in all_draws for v in d[n])
        summary[n] = {"mean": statistics.fmean(pooled), "ci95": [quantile(pooled, 0.025), quantile(pooled, 0.975)],
                      "p_gt_0": sum(1 for v in pooled if v > 0) / len(pooled),
                      "rhat": split_rhat([d[n] for d in all_draws])}
    return {"available": True, "model": "random-intercept logistic (task), Metropolis within Gibbs", "cells": len(cl),
            "groups": len(gnames), "iters": iters, "warmup": warmup, "chains": chains, "acceptance": accept_rates,
            "posterior": summary}


def split_rhat(chains: Sequence[Sequence[float]]) -> float | None:
    """Split R-hat (Gelman et al. BDA3): each chain halved; None with too few draws."""
    halves = []
    for c in chains:
        h = len(c) // 2
        if h < 2:
            return None
        halves += [list(c[:h]), list(c[h:2 * h])]
    m, n = len(halves), len(halves[0])
    means = [statistics.fmean(h) for h in halves]
    b = n * statistics.variance(means) if m > 1 else 0.0
    w = statistics.fmean([statistics.variance(h) for h in halves])
    if w <= 0:
        return None
    var = (n - 1) / n * w + b / n
    return math.sqrt(var / w)


# --------------------------------------------------------------------------------------------------
# Data assembly
# --------------------------------------------------------------------------------------------------


class InputRefused(RuntimeError):
    """Confirmatory inputs that the frozen spec does not declare (nothing is analysed)."""


@dataclass
class Data:
    spec: Mapping[str, Any]
    rep: str  # primary (prefix) representation
    panel: str
    runs: list[dict[str, Any]]
    measures: dict[str, dict[str, Any]]
    calls: list[dict[str, Any]]  # one row per dispatched sub-call (`lid_eval.subcall_rows`)
    info: dict[str, dict[str, Any]] = field(default_factory=dict)
    cluster: dict[str, str] = field(default_factory=dict)
    c1_margin: float = 0.05
    excluded_composites: set[str] = field(default_factory=set)

    @property
    def full_rep(self) -> str:
        return LE.parse_representation(self.rep)[0]

    @property
    def seed(self) -> int:
        return int(self.spec.get("seed", LE.DEFAULT_SEED))

    @property
    def iters(self) -> int:
        return int(self.spec.get("bootstrap_iters", 2000))

    @property
    def p_iters(self) -> int:
        return int(self.spec.get("pvalue_iters", 10000))

    @property
    def perms(self) -> int:
        return int(self.spec.get("permutations", 9999))

    def heldout(self, r: Mapping[str, Any]) -> bool:
        return r["split"] == "PROSPECTIVE" and r.get("panel") == self.panel

    def dev_single(self, r: Mapping[str, Any]) -> bool:
        return r["split"] == "DEV" and not LE.is_composite(r.get("kind")) and r.get("family") in self.spec["reference_families"]

    def cl(self, task: str) -> str:
        return self.cluster.get(task, "task:" + task)


def select_runs(runs: Sequence[Mapping[str, Any]], *, confirmatory: bool, spec: Mapping[str, Any] | None = None,
                ) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Blinding and frozen inputs (preregistration §2).

    Pilot mode: rows of purpose reference, pilot or checkpoint (or no purpose: recorded/synthetic rows); DEV single
    tasks and pilot-panel tasks only. Confirmatory mode: rows of purpose `confirmatory` only, from the declared
    evaluation ids, arms and DEV reference tasks (`spec.inputs`); DEV (with DEV composites), the confirmatory panel
    and HOLDOUT. Rows of other purposes are dropped and counted; an undeclared evaluation id, arm or DEV task refuses
    the analysis (`InputRefused`)."""
    spec = spec or DEFAULT_SPEC
    inputs = spec.get("inputs") or {}
    if confirmatory:
        missing = [k for k in ("confirmatory_eval_ids", "dev_reference_tasks", "arms") if not inputs.get(k)]
        if missing:
            raise InputRefused(f"confirmatory analysis refused: analysis_spec.json declares no {missing}")
        ids, arms, dev_tasks = set(inputs["confirmatory_eval_ids"]), set(inputs["arms"]), set(inputs["dev_reference_tasks"])
    kept, dropped = [], Counter()
    for r in runs:
        split, panel, purpose = r["split"], r.get("panel"), r.get("purpose")
        if confirmatory:
            if purpose != "confirmatory":
                dropped[f"purpose:{purpose}"] += 1
                continue
            if r.get("eval_id") not in ids:
                raise InputRefused(f"confirmatory analysis refused: evaluation {r.get('eval_id')!r} is not declared")
            if r["arm"] not in arms:
                raise InputRefused(f"confirmatory analysis refused: arm {r['arm']!r} is not declared")
            if split == "DEV" and not LE.is_composite(r.get("kind")) and r["task_id"] not in dev_tasks:
                raise InputRefused(f"confirmatory analysis refused: DEV task {r['task_id']!r} is not in the declared reference list")
            if split == "DEV" or (split == "PROSPECTIVE" and panel == "confirmatory") or split == "HOLDOUT":
                kept.append(dict(r))
            else:
                dropped[f"{split}/{panel}"] += 1
            continue
        if purpose is not None and purpose not in PILOT_PURPOSES:
            dropped[f"purpose:{purpose}"] += 1
        elif split == "DEV" and not LE.is_composite(r.get("kind")):
            kept.append(dict(r))
        elif split == "DEV":
            dropped["DEV/composite (final evaluation only)"] += 1
        elif split == "PROSPECTIVE" and panel == "pilot":
            kept.append(dict(r))
        else:
            dropped[f"{split}/{panel}"] += 1
    return kept, dict(dropped)


def load_exposures(path: Path | None) -> list[dict[str, Any]]:
    p = Path(path) if path else EXPOSURE_LOG
    if not p.is_file():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, Mapping):
            out.append(dict(row))
    return out


def prior_exposed_composites(all_runs: Sequence[Mapping[str, Any]], exposures: Sequence[Mapping[str, Any]] = ()) -> set[str]:
    """DEV composites that any non-confirmatory evaluation ran (rows of other purposes among the inputs, or exposure
    rows): their outcomes were open before the freeze, so CG-1 excludes them (preregistration §2)."""
    out = set()
    for r in list(all_runs) + list(exposures):
        if r.get("split") == "DEV" and LE.is_composite(r.get("kind")) and r.get("purpose") not in ("confirmatory",):
            out.add(str(r.get("task_id")))
    return out


def task_info(runs: Sequence[Mapping[str, Any]], pool_rows: Sequence[Mapping[str, Any]] = ()) -> dict[str, dict[str, Any]]:
    info: dict[str, dict[str, Any]] = {}
    for src in (pool_rows, runs):
        for r in src:
            t = str(r.get("task_id"))
            cur = info.setdefault(t, {})
            for k in ("split", "panel", "kind", "family", "group_id", "constituents", "lineage_group_ids"):
                if r.get(k) not in (None, "", []):
                    cur[k] = r[k]
    for t, cur in info.items():
        cur.setdefault("kind", "single")
        cur.setdefault("constituents", [])
        cur.setdefault("family", LE.task_family(t, cur["kind"]))
        cur["depth"] = LE.composite_depth(cur["kind"], cur["constituents"])
    return info


def task_clusters(info: Mapping[str, Mapping[str, Any]]) -> dict[str, str]:
    """Cluster per task: its manifest group, its lineage groups (P1 `lineage_group_ids`) and its constituents' groups."""
    groups: dict[str, set[str]] = {}
    for t, cur in info.items():
        gs = {str(cur.get("group_id") or "")} | {str(g) for g in cur.get("lineage_group_ids") or ()}
        for c in cur.get("constituents") or ():
            gs.add(str((info.get(c) or {}).get("group_id") or "const:" + c))
        groups[t] = {g for g in gs if g}
    return clusters_from_groups(groups)


def _full(r: Mapping[str, Any]) -> float | None:
    return None if r.get("full") is None else (1.0 if r["full"] else 0.0)


def _graded(r: Mapping[str, Any]) -> float | None:
    return r.get("outcome")


def _measure(data: Data, name: str, rep: str | None = None) -> Callable[[Mapping[str, Any]], float | None]:
    def f(r: Mapping[str, Any]) -> float | None:
        m = data.measures.get(r["key"])
        if not m:
            return None
        if name == "oracle_accuracy":
            return (m.get("oracle") or {}).get("accuracy")
        return ((m.get("measures") or {}).get(rep or data.rep) or {}).get(name)
    return f


def cell_values(runs: Iterable[Mapping[str, Any]], value: Callable[[Mapping[str, Any]], float | None]
                ) -> dict[tuple[str, str], list[float]]:
    out: dict[tuple[str, str], list[float]] = {}
    for r in sorted(runs, key=lambda x: (x["task_id"], x["arm"], str(x.get("replicate")), x["key"])):
        if not r.get("completed"):
            continue
        v = value(r)
        if v is None:
            continue
        out.setdefault((r["task_id"], r["arm"]), []).append(float(v))
    return out


def cell_accuracy(calls: Iterable[Mapping[str, Any]], field_name: str = "correct") -> dict[tuple[str, str], tuple[int, int]]:
    """Per (task, arm): (correct, determinable) sub-calls; `correct` = per dispatched sub-call (primary)."""
    out: dict[tuple[str, str], list[int]] = {}
    for c in calls:
        if c.get(field_name) is None:
            continue
        v = out.setdefault((c["task_id"], c["arm"]), [0, 0])
        v[0] += 1 if c[field_name] else 0
        v[1] += 1
    return {k: (a, b) for k, (a, b) in out.items()}


def cluster_means(data: Data, per_task: Mapping[str, float]) -> dict[str, float]:
    by: dict[str, list[float]] = {}
    for t, v in per_task.items():
        by.setdefault(data.cl(t), []).append(v)
    return {c: statistics.fmean(v) for c, v in by.items()}


def paired_cluster_values(data: Data, cells: Mapping[tuple[str, str], Sequence[float]], treat: str, ctrl: str,
                          tasks: Iterable[str]) -> tuple[dict[str, float], dict[str, float]]:
    """Per-task differences mean(treat) - mean(ctrl) and their cluster means."""
    per_task = {}
    for t in sorted(set(tasks)):
        a, b = cells.get((t, treat)), cells.get((t, ctrl))
        if a and b:
            per_task[t] = statistics.fmean(a) - statistics.fmean(b)
    return per_task, cluster_means(data, per_task)


def unavailable(hid: str, reason: str, **extra: Any) -> dict[str, Any]:
    return {"id": hid, "available": False, "reason": reason, "p": None, **extra}


def paired_contrast(data: Data, hid: str, cells: Mapping[tuple[str, str], Sequence[float]], treat: str, ctrl: str,
                    tasks: Iterable[str], *, alternative: str = "greater", estimand: str = "") -> dict[str, Any]:
    """Paired-by-task arm contrast: exact sign-flip test on cluster means, cluster bootstrap CI, gate t interval."""
    per_task, per_cl = paired_cluster_values(data, cells, treat, ctrl, tasks)
    if len(per_cl) < 2:
        return unavailable(hid, f"fewer than 2 clusters with both {treat} and {ctrl}", estimand=estimand,
                           n_tasks=len(per_task))
    test = sign_flip(list(per_cl.values()))
    boot = cluster_bootstrap([(c, v) for c, v in per_cl.items()], lambda xs: fmean(xs), iters=data.iters, seed=data.seed)
    p = {"greater": test["p_greater"], "less": test["p_less"], "two_sided": test["p_two_sided"]}[alternative]
    return {"id": hid, "available": True, "estimand": estimand, "treatment": treat, "control": ctrl,
            "estimate": statistics.fmean(per_cl.values()), "ci95": boot["ci95"], "t_interval": gate.interval(list(per_cl.values())),
            "test": f"exact sign-flip permutation on cluster means ({alternative})", "alternative": alternative, "p": p,
            "p_greater": test["p_greater"], "p_two_sided": test["p_two_sided"], "n_tasks": len(per_task),
            "n_clusters": len(per_cl), "per_task": {t: _r(v) for t, v in sorted(per_task.items())}}


def two_sample_cluster_contrast(data: Data, a: Mapping[str, float], b: Mapping[str, float], *, iters: int,
                                null: float = 0.0) -> dict[str, Any]:
    """mean(a) - mean(b) over two independent sets of cluster values: stratified cluster bootstrap (draws, CIs) and
    the one-sided bootstrap p for the difference <= `null`."""
    items = [("A|" + k, ("A", v)) for k, v in a.items()] + [("B|" + k, ("B", v)) for k, v in b.items()]

    def stat(xs: Sequence[tuple[str, float]]) -> float | None:
        aa = [v for s, v in xs if s == "A"]
        bb = [v for s, v in xs if s == "B"]
        return statistics.fmean(aa) - statistics.fmean(bb) if aa and bb else None

    boot = cluster_bootstrap(items, stat, iters=iters, seed=data.seed, strata=lambda c: c[:1])
    est = stat([x for _, x in items])
    p_le = (1 + sum(1 for d in boot["draws"] if d <= null)) / (1 + len(boot["draws"])) if boot["draws"] else None
    return {"estimate": est, "ci95": boot["ci95"], "ci90": boot["ci90"], "draws": boot["draws"],
            "p_le_null": p_le, "n_a": len(a), "n_b": len(b)}


# --------------------------------------------------------------------------------------------------
# Primary family
# --------------------------------------------------------------------------------------------------


def est_lid1(data: Data, measures: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """LID-1 (stage-1 gate, DEV/pilot data only; the confirmatory evaluation's own DEV runs in confirmatory mode):
    arm-stratified AUC of prefix (a1) similarity, ID (DEV single faults, leave-one-task-out) vs OOD (DEV raf/logprof);
    one-sided cluster-label permutation p. Holds if rejected at alpha AND AUC >= min_auc. Length controls and the
    full-trajectory representations are reported."""
    s = data.spec["lid1"]
    dev_like = [m for m in measures if m.get("split") == "DEV" or (m.get("split") == "PROSPECTIVE" and m.get("panel") == "pilot")]
    others = tuple(r for r in ("prefix_surface", "prefix_abstract", "surface", "abstract") if r != data.rep)
    cal = LE.lid1_calibration(dev_like, candidates=(data.rep,), secondary=others, measure=s["measure"],
                              id_families=s["id_families"], ood_families=s["ood_families"], min_auc=s["min_auc"],
                              iters=data.iters, perms=data.perms, seed=data.seed)
    prim = cal["representations"].get(data.rep) or {}
    if not prim.get("available"):
        return unavailable("LID-1", prim.get("reason") or "no DEV ID/OOD runs", calibration=cal, representation=data.rep)
    return {"id": "LID-1", "available": True, "representation": data.rep,
            "estimand": "arm-stratified AUC of prefix nearest-successful-DEV similarity, DEV faults (LOTO) vs DEV raf/logprof",
            "estimate": prim["auc"], "ci95": prim["ci95"], "p": prim["p_perm_one_sided"], "p_mc_se": prim.get("p_mc_se"),
            "test": "cluster-label permutation (one-sided, AUC > 0.5)", "min_auc": s["min_auc"],
            "extra_condition": prim["auc"] >= s["min_auc"], "extra_condition_text": f"AUC >= {s['min_auc']}",
            "length_controls": {c: {"auc": v.get("auc"), "ci95": v.get("ci95")} for c, v in (cal["length_controls"].get(data.rep) or {}).items()},
            "calibration": cal}


def _acc_by_prog(xs: Iterable[Mapping[str, Any]], field_name: str) -> dict[str, tuple[int, int]]:
    out: dict[str, list[int]] = {}
    for c in xs:
        if c.get(field_name) is None:
            continue
        v = out.setdefault(c["program"], [0, 0])
        v[0] += 1 if c[field_name] else 0
        v[1] += 1
    return {k: (a, b) for k, (a, b) in out.items()}


def _std_diff(xs: Sequence[tuple[str, Mapping[str, Any]]], field_name: str) -> float | None:
    """Held-out minus DEV accuracy, standardized to the held-out program mix (programs on both sides)."""
    d = _acc_by_prog([c for side, c in xs if side == "D"], field_name)
    h = _acc_by_prog([c for side, c in xs if side == "H"], field_name)
    common = [p for p in h if p in d]
    n = sum(h[p][1] for p in common)
    if not n:
        return None
    return sum(h[p][1] / n * (h[p][0] / h[p][1] - d[p][0] / d[p][1]) for p in common)


def _acc(v: tuple[int, int] | None) -> float | None:
    return None if not v or not v[1] else v[0] / v[1]


def lid2_difference(data: Data, dev: Sequence[Mapping[str, Any]], held: Sequence[Mapping[str, Any]], *, field_name: str,
                    iters: int, margin: float) -> dict[str, Any]:
    items = [("D|" + data.cl(c["task_id"]), ("D", c)) for c in dev] + [("H|" + data.cl(c["task_id"]), ("H", c)) for c in held]
    est = _std_diff([x for _, x in items], field_name)
    if est is None:
        return {"available": False, "reason": "no program with determinable sub-calls on both sides"}
    boot = cluster_bootstrap(items, lambda xs: _std_diff(xs, field_name), iters=iters, seed=data.seed, strata=lambda c: c[:1])
    p = tost_bootstrap(boot["draws"], margin)
    lower = bool(boot["ci90"] and boot["ci90"][1] < 0 and est < -margin)
    return {"available": True, "estimate": est, "ci90": boot["ci90"], "ci95": boot["ci95"], "p_tost": p,
            "p_mc_se": mc_se(p, len(boot["draws"])), "materially_lower": lower,
            "dev": _acc(accuracy_of(dev, field_name)), "heldout": _acc(accuracy_of(held, field_name)),
            "dev_subcalls": accuracy_of(dev, field_name)[1], "heldout_subcalls": accuracy_of(held, field_name)[1],
            "heldout_tasks": len({c["task_id"] for c in held})}


def accuracy_of(rows: Iterable[Mapping[str, Any]], field_name: str = "correct") -> tuple[int, int]:
    return LE.accuracy(list(rows), field_name)


def program_rates(data: Data, rows: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Per arm with programs on: program-call rate (runs with >= 1 program call / completed runs), dispatched and
    answered sub-calls, answer rate, and primary / answered-only accuracy."""
    out: dict[str, Any] = {}
    runs = [r for r in rows if r.get("completed") and (r.get("programs") is True or r.get("program_calls"))]
    for arm in sorted({r["arm"] for r in runs}):
        rs = [r for r in data.runs if r["arm"] == arm and r.get("completed")]
        calls = [c for c in data.calls if c["arm"] == arm]
        with_calls = sum(1 for r in rs if r.get("program_calls"))
        known = [c for c in calls if c.get("dispatch_known")]
        out[arm] = {"runs": len(rs), "runs_with_program_calls": with_calls,
                    "program_call_rate": with_calls / len(rs) if rs else None, "subcalls": len(calls),
                    "answer_rate": (sum(1 for c in known if c["answered"]) / len(known)) if known else None,
                    "accuracy": _acc(accuracy_of(calls)), "accuracy_answered": _acc(accuracy_of(calls, "correct_answered")),
                    "unlinked_checks": sum((data.measures.get(r["key"], {}).get("oracle") or {}).get("unlinked_checks") or 0 for r in rs)}
    return out


def est_lid2(data: Data) -> dict[str, Any]:
    """LID-2 (Condition 2): held-out minus DEV per-sub-call oracle accuracy in the program arm, correct / dispatched
    (unanswered dispatched sub-calls are not correct), standardized to the held-out program mix; TOST at the margin
    with a DEV/held-out-stratified cluster bootstrap. Strata (held-out composites, depth 3) carry the 'materially
    lower' falsification rule; the answered-only accuracy is secondary."""
    s = data.spec["lid2"]
    margin = float(s["margin"])
    calls = [c for c in data.calls if c["arm"] in s["arms"]]
    dev = [c for c in calls if c["split"] == "DEV" and not LE.is_composite(c["kind"]) and c["family"] in data.spec["reference_families"]]
    held = [c for c in calls if c["split"] == "PROSPECTIVE" and c.get("panel") == data.panel]
    if not accuracy_of(dev)[1] or not accuracy_of(held)[1]:
        return unavailable("LID-2", f"determinable sub-calls: {accuracy_of(dev)[1]} DEV, {accuracy_of(held)[1]} held-out in {s['arms']}")
    prim = lid2_difference(data, dev, held, field_name="correct", iters=data.p_iters, margin=margin)
    if not prim["available"]:
        return unavailable("LID-2", prim["reason"])
    strata = {}
    for name, sel in (("composites", lambda c: LE.is_composite(c["kind"])),
                      ("depth3", lambda c: (data.info.get(c["task_id"]) or {}).get("depth", 1) >= 3)):
        sub = [c for c in held if sel(c)]
        strata[name] = (lid2_difference(data, dev, sub, field_name="correct", iters=data.iters, margin=margin)
                        if accuracy_of(sub)[1] else {"available": False, "reason": "no determinable sub-calls"})
    per_prog = {}
    d_all, h_all = _acc_by_prog(dev, "correct"), _acc_by_prog(held, "correct")
    for prog in sorted(set(d_all) | set(h_all)):
        per_prog[prog] = {"dev": _acc(d_all.get(prog)), "heldout": _acc(h_all.get(prog)),
                          "dev_subcalls": (d_all.get(prog) or (0, 0))[1], "heldout_subcalls": (h_all.get(prog) or (0, 0))[1]}
    answered = lid2_difference(data, dev, held, field_name="correct_answered", iters=data.iters, margin=margin)
    return {"id": "LID-2", "available": True, "arms": s["arms"], "margin": margin,
            "estimand": "held-out minus DEV sub-call accuracy (correct / dispatched), standardized to the held-out program mix",
            "estimate": prim["estimate"], "ci90": prim["ci90"], "ci95": prim["ci95"], "p": prim["p_tost"],
            "p_mc_se": prim["p_mc_se"], "test": "TOST, DEV/held-out-stratified cluster bootstrap (percentile)",
            "materially_lower": prim["materially_lower"],
            "materially_lower_strata": {k: bool(v.get("materially_lower")) for k, v in strata.items()},
            "strata": strata, "answered_only": answered, "dev_accuracy": prim["dev"], "heldout_accuracy": prim["heldout"],
            "dev_subcalls": prim["dev_subcalls"], "heldout_subcalls": prim["heldout_subcalls"], "by_program": per_prog,
            "program_rates": program_rates(data, data.runs)}


def est_cond1(data: Data) -> dict[str, Any]:
    """C1-NI (Condition 1 on held-out tasks): in the program arm, mean prefix (a1) similarity of held-out clusters minus
    that of DEV single-fault clusters (leave-one-task-out), non-inferior at the frozen margin: H0 d <= -margin, one-sided
    stratified cluster-bootstrap p."""
    s = data.spec["cond1"]
    arm, m = s["arm"], float(data.c1_margin)
    sim = _measure(data, "sim_knn_success")

    def per_task(sel: Callable[[Mapping[str, Any]], bool], fn: Callable[[Mapping[str, Any]], float | None]) -> dict[str, float]:
        cells = cell_values([r for r in data.runs if r["arm"] == arm and sel(r)], fn)
        return {t: statistics.fmean(v) for (t, _a), v in cells.items()}

    held = cluster_means(data, per_task(data.heldout, sim))
    dev = cluster_means(data, per_task(data.dev_single, sim))
    if len(held) < 2 or len(dev) < 2:
        return unavailable("C1-NI", f"{len(held)} held-out and {len(dev)} DEV clusters with prefix similarity in {arm}")
    res = two_sample_cluster_contrast(data, held, dev, iters=data.p_iters, null=-m)
    by_kind = {}
    for kind, sel in (("single", lambda r: data.heldout(r) and not LE.is_composite(r.get("kind"))),
                      ("composite", lambda r: data.heldout(r) and LE.is_composite(r.get("kind")))):
        v = list(per_task(sel, sim).values())
        by_kind[kind] = {"tasks": len(v), "mean_similarity": fmean(v)}
    full = two_sample_cluster_contrast(data, cluster_means(data, per_task(data.heldout, _measure(data, "sim_knn_success", data.full_rep))),
                                       cluster_means(data, per_task(data.dev_single, _measure(data, "sim_knn_success", data.full_rep))),
                                       iters=data.iters, null=-m)
    return {"id": "C1-NI", "available": res["estimate"] is not None, "arm": arm, "margin": m, "representation": data.rep,
            "estimand": "held-out minus DEV (LOTO) mean prefix similarity in the program arm",
            "estimate": res["estimate"], "ci95": res["ci95"], "ci90": res["ci90"], "p": res["p_le_null"],
            "p_mc_se": mc_se(res["p_le_null"], len(res["draws"])),
            "test": "non-inferiority (H0: difference <= -margin), stratified cluster bootstrap",
            "heldout_clusters": len(held), "dev_clusters": len(dev), "mean_heldout": fmean(held.values()),
            "mean_dev": fmean(dev.values()), "by_kind": by_kind,
            "full_trajectory": {"estimate": full["estimate"], "ci95": full["ci95"], "label": "concurrent association"}}


def _centred_cluster_xy(data: Data, rows: Sequence[Mapping[str, Any]], xs: Sequence[str]) -> list[tuple[str, list[float], float]]:
    """Per cluster: within-arm-centred means of each x field and of y (cells = task x arm)."""
    cells: dict[tuple[str, str], list[Mapping[str, Any]]] = {}
    for r in rows:
        cells.setdefault((r["task"], r["arm"]), []).append(r)
    cm = {k: ([statistics.fmean(v[f] for v in vs) for f in xs], statistics.fmean(v["y"] for v in vs)) for k, vs in cells.items()}
    arms = {a for _, a in cm}
    mx = {a: [statistics.fmean(v[0][i] for (t, aa), v in cm.items() if aa == a) for i in range(len(xs))] for a in arms}
    my = {a: statistics.fmean(v[1] for (t, aa), v in cm.items() if aa == a) for a in arms}
    by_cl: dict[str, list[tuple[list[float], float]]] = {}
    for (t, a), (x, y) in cm.items():
        by_cl.setdefault(data.cl(t), []).append(([xi - mx[a][i] for i, xi in enumerate(x)], y - my[a]))
    return [(c, [statistics.fmean(v[0][i] for v in vs) for i in range(len(xs))], statistics.fmean(v[1] for v in vs))
            for c, vs in sorted(by_cl.items())]


def est_lid3a(data: Data) -> dict[str, Any]:
    """LID-3a (transfer, Fig. 5 analog), decided on the LEVEL on held-out SINGLE faults (like for like: the DEV
    neighbours are single faults; a composite's drop is its compositionality gap, measured by CG-1 and reported here
    descriptively): in the program arm, the mean over clusters of (prefix neighbour full-pass rate - held-out full pass)
    is below the margin (H0: drop >= margin; exact sign-flip on margin - drop). It holds only if, in addition, the prefix
    neighbour reward predicts held-out full pass better than neighbours chosen by token length alone (cluster
    correlation r > r_length, within-arm centred, LID arms). The correlation, its permutation p, the run-level AUC and the
    full-trajectory version are supporting evidence."""
    s = data.spec["lid3a"]
    m, arm = float(s["margin"]), s["level_arm"]
    nf, nfl = _measure(data, "neighbor_full_pass"), _measure(data, "neighbor_full_pass_len")
    def drops(sel: Callable[[Mapping[str, Any]], bool]) -> dict[str, float]:
        rs = [r for r in data.runs if data.heldout(r) and r["arm"] == arm and sel(r) and nf(r) is not None and _full(r) is not None]
        lc, oc = cell_values(rs, nf), cell_values(rs, _full)
        return {t: statistics.fmean(lc[(t, a)]) - statistics.fmean(oc[(t, a)]) for (t, a) in lc if (t, a) in oc}

    single = lambda r: not LE.is_composite(r.get("kind"))  # noqa: E731
    drop_cl = cluster_means(data, drops(single))
    comp_drop = list(drops(lambda r: LE.is_composite(r.get("kind"))).values())
    if len(drop_cl) < 2:
        return unavailable("LID-3a", f"{len(drop_cl)} held-out clusters with neighbour reward and outcome in {arm}")
    test = sign_flip([m - v for v in drop_cl.values()])
    boot = cluster_bootstrap(list(drop_cl.items()), lambda xs: fmean(xs), iters=data.iters, seed=data.seed)
    est = statistics.fmean(drop_cl.values())
    rows = []
    for r in data.runs:
        if not data.heldout(r) or r["arm"] not in s["corr_arms"] or not r.get("completed") or not single(r):
            continue
        x, xl, xf, y = nf(r), nfl(r), _measure(data, "neighbor_full_pass", data.full_rep)(r), _full(r)
        if x is None or xl is None or y is None:
            continue
        rows.append({"task": r["task_id"], "arm": r["arm"], "x": float(x), "xl": float(xl), "xf": xf, "y": y})
    corr: dict[str, Any] = {"available": False}
    if len(rows) >= 6:
        cxy = _centred_cluster_xy(data, rows, ("x", "xl"))
        cx, cxl, cy = [v[1][0] for v in cxy], [v[1][1] for v in cxy], [v[2] for v in cxy]
        r0, rl = pearson(cx, cy), pearson(cxl, cy)
        def r_diff(xs: Sequence[tuple[float, float, float]]) -> float | None:
            ra = pearson([v[0] for v in xs], [v[2] for v in xs])
            rb = pearson([v[1] for v in xs], [v[2] for v in xs])
            return None if ra is None or rb is None else ra - rb

        diff = cluster_bootstrap([(c, (x[0], x[1], y)) for c, x, y in cxy], r_diff, iters=data.iters, seed=data.seed)
        full_rows = [dict(r_, x=r_["xf"]) for r_ in rows if r_["xf"] is not None]
        rf = None
        if len(full_rows) >= 6:
            fxy = _centred_cluster_xy(data, full_rows, ("x",))
            rf = pearson([v[1][0] for v in fxy], [v[2] for v in fxy])
        corr = {"available": r0 is not None, "r": r0, "r_length_control": rl,
                "p_r_greater_0": permutation_corr_greater(cx, cy, perms=data.perms, seed=data.seed) if r0 is not None else None,
                "r_minus_length_ci95": diff["ci95"], "beats_length_control": bool(r0 is not None and (rl is None or r0 > rl)),
                "run_auc": LE.stratified_auc([v["x"] for v in rows], [v["y"] >= 0.5 for v in rows], [v["arm"] for v in rows]),
                "run_auc_length_control": LE.stratified_auc([v["xl"] for v in rows], [v["y"] >= 0.5 for v in rows], [v["arm"] for v in rows]),
                "full_trajectory_r": rf, "full_trajectory_label": "concurrent association", "clusters": len(cxy), "runs": len(rows)}
    beats = bool(corr.get("beats_length_control"))
    return {"id": "LID-3a", "available": True, "arm": arm, "margin": m, "representation": data.rep,
            "estimand": "mean over held-out single-fault clusters of (prefix neighbour full-pass rate - full pass), program arm",
            "estimate": est, "ci95": boot["ci95"], "p": test["p_greater"],
            "test": "level: exact sign-flip on (margin - drop), one-sided; plus r > r(length-only neighbours)",
            "extra_condition": beats, "extra_condition_text": "prefix neighbour reward beats the length-only neighbours (r > r_length)",
            "refuted": bool(boot["ci95"] and boot["ci95"][0] > m), "clusters": len(drop_cl), "supporting": corr,
            "composites_descriptive": {"tasks": len(comp_drop), "mean_drop": fmean(comp_drop),
                                       "note": "composite drop = compositionality gap relative to single-fault neighbours (see CG-1)"}}


def est_lid3b(data: Data) -> dict[str, Any]:
    """LID-3b (gap decomposition, harness-cg eqs. 7-13): per held-out (task, arm) cell of the program and ablation
    arms, drop = mean prefix neighbour graded reward - mean graded outcome, regressed on (A) 1 - mean prefix similarity
    and (B) the sub-call error rate (1 - correct / dispatched); both coefficients > 0 (intersection-union of one-sided
    cluster-bootstrap tests). The full-trajectory regression is secondary (concurrent association)."""
    arms = data.spec["lid3b"]["arms"]
    held = [r for r in data.runs if data.heldout(r) and r["arm"] in arms]
    acc = cell_accuracy([c for c in data.calls if c["arm"] in arms and c["split"] == "PROSPECTIVE" and c.get("panel") == data.panel])

    def cells_for(rep: str) -> list[dict[str, Any]]:
        nr = cell_values(held, _measure(data, "neighbor_reward", rep))
        sim = cell_values(held, _measure(data, "sim_knn_success", rep))
        out = cell_values(held, _graded)
        rows = []
        for key in sorted(set(nr) & set(sim) & set(out) & set(acc)):
            a, n = acc[key]
            rows.append({"cluster": data.cl(key[0]), "drop": statistics.fmean(nr[key]) - statistics.fmean(out[key]),
                         "A": 1 - statistics.fmean(sim[key]), "B": 1 - a / n})
        return rows

    def fit(xs: Sequence[Mapping[str, Any]]) -> list[float] | None:
        return ols([[1.0, v["A"], v["B"]] for v in xs], [v["drop"] for v in xs])

    rows = cells_for(data.rep)
    if len(rows) < 5:
        return unavailable("LID-3b", f"{len(rows)} held-out cells with neighbour reward, similarity, outcome and sub-calls")
    b = fit(rows)
    if b is None:
        return unavailable("LID-3b", "singular design (no variation in similarity or sub-call error)", cells=len(rows))
    items = [(r["cluster"], r) for r in rows]
    ba = cluster_bootstrap(items, lambda xs: (fit(xs) or [None, None, None])[1], iters=data.p_iters, seed=data.seed)
    bb = cluster_bootstrap(items, lambda xs: (fit(xs) or [None, None, None])[2], iters=data.p_iters, seed=data.seed + 1)
    pa, pb = bootstrap_p_greater(ba["draws"]), bootstrap_p_greater(bb["draws"])
    p = None if pa is None or pb is None else max(pa, pb)
    full_rows = cells_for(data.full_rep)
    bf = fit(full_rows) if len(full_rows) >= 5 else None
    return {"id": "LID-3b", "available": p is not None, "arms": arms, "representation": data.rep,
            "estimand": "OLS of per-cell reward drop on (A) 1 - prefix similarity and (B) sub-call error (correct / dispatched)",
            "estimate": {"intercept": b[0], "beta_A": b[1], "beta_B": b[2]}, "beta_A_ci95": ba["ci95"],
            "beta_B_ci95": bb["ci95"], "p_A": pa, "p_B": pb, "p": p, "p_mc_se": mc_se(p, len(bb["draws"])),
            "test": "intersection-union of one-sided cluster-bootstrap tests (beta_A > 0 and beta_B > 0)",
            "cells": len(rows), "clusters": len({r["cluster"] for r in rows}),
            "full_trajectory": {"estimate": None if bf is None else {"beta_A": bf[1], "beta_B": bf[2]},
                                "label": "concurrent association"}}


def did_similarity(data: Data, treat: str, ctrl: str, fn: Callable[[Mapping[str, Any]], float | None]) -> dict[str, Any]:
    """[held-out minus DEV (LOTO)] similarity in `treat` minus the same in `ctrl` = mean over held-out clusters of the
    paired arm difference minus the mean over DEV clusters of the paired arm difference; one-sided two-sample
    permutation p (DiD > 0) and a stratified cluster bootstrap interval."""
    hc = cell_values([r for r in data.runs if data.heldout(r)], fn)
    dc = cell_values([r for r in data.runs if data.dev_single(r)], fn)
    _ht, x = paired_cluster_values(data, hc, treat, ctrl, {t for t, _ in hc})
    _dt2, y = paired_cluster_values(data, dc, treat, ctrl, {t for t, _ in dc})
    if len(x) < 2 or len(y) < 2:
        return {"available": False, "reason": f"{len(x)} held-out and {len(y)} DEV clusters with both arms"}
    perm = permutation_mean_diff(list(x.values()), list(y.values()), perms=data.perms, seed=data.seed)
    boot = two_sample_cluster_contrast(data, x, y, iters=data.iters)
    return {"available": True, "estimate": perm["diff"], "ci95": boot["ci95"], "p": perm["p_greater"],
            "p_mc_se": mc_se(perm["p_greater"], data.perms), "heldout_arm_effect": fmean(x.values()),
            "dev_arm_effect": fmean(y.values()), "heldout_clusters": len(x), "dev_clusters": len(y)}


def est_lid4(data: Data) -> dict[str, Any]:
    """LID-4 (programs induce LID), a difference-in-differences: [held-out - DEV(LOTO)] prefix similarity in the program
    arm minus the same in the control arm, with reference sets equalized across arms; sensitivities without the
    `evoh_program` lines and on the token-length control; supporting contrasts are descriptive."""
    s = data.spec["lid4"]
    main = did_similarity(data, s["treatment"], s["control"], _measure(data, s["measure"]))
    if not main["available"]:
        return unavailable("LID-4", main["reason"])
    noprog = data.rep + "_noprog" if not data.rep.endswith("_noprog") else data.rep
    sens = {"without_program_lines": did_similarity(data, s["treatment"], s["control"], _measure(data, s["measure"], noprog)),
            "token_length_control": did_similarity(data, s["treatment"], s["control"], _measure(data, "len_tokens_knn_success"))}
    held = [r for r in data.runs if data.heldout(r)]
    supporting = []
    for sup in s.get("supporting") or ():
        sub = [r for r in held if not sup.get("composites_only") or LE.is_composite(r["kind"])]
        if sup["measure"] == "oracle_accuracy":
            acc = cell_accuracy([c for c in data.calls if c["split"] == "PROSPECTIVE" and c.get("panel") == data.panel])
            sc = {k: [a / n] for k, (a, n) in acc.items()}
        else:
            sc = cell_values(sub, _measure(data, sup["measure"]))
        c = paired_contrast(data, f"LID-4:{sup['treatment']}-{sup['control']}:{sup['measure']}", sc, sup["treatment"],
                            sup["control"], {r["task_id"] for r in sub}, alternative="two_sided",
                            estimand=f"mean {sup['measure']} {sup['treatment']} - {sup['control']} (held-out, not DiD)")
        c.pop("per_task", None)
        supporting.append(c)
    for v in sens.values():
        v.pop("draws", None)
    return {"id": "LID-4", "available": True, "treatment": s["treatment"], "control": s["control"], "representation": data.rep,
            "estimand": f"DiD: [held-out - DEV(LOTO)] prefix similarity, {s['treatment']} minus {s['control']}",
            "estimate": main["estimate"], "ci95": main["ci95"], "p": main["p"], "p_mc_se": main["p_mc_se"],
            "test": "two-sample cluster permutation (held-out vs DEV paired arm differences), one-sided",
            "heldout_arm_effect": main["heldout_arm_effect"], "dev_arm_effect": main["dev_arm_effect"],
            "heldout_clusters": main["heldout_clusters"], "dev_clusters": main["dev_clusters"],
            "sensitivity": sens, "supporting": supporting,
            "reference_equalization": next((m.get("reference_equalization") for m in data.measures.values()), None)}


def est_lid5(data: Data) -> dict[str, Any]:
    """LID-5 (locality ablation): per-task sub-call accuracy (correct / dispatched) bounded - unbounded on held-out
    tasks (exact sign-flip, one-sided); supporting: answered-only accuracy, outcome contrast, composite-vs-single and
    depth interactions of the per-task damage."""
    s = data.spec["lid5"]
    calls = [c for c in data.calls if c["split"] == "PROSPECTIVE" and c.get("panel") == data.panel]
    cells = {k: [a / n] for k, (a, n) in cell_accuracy(calls).items()}
    tasks = {k[0] for k in cells}
    res = paired_contrast(data, "LID-5", cells, s["bounded"], s["unbounded"], tasks, alternative="greater",
                          estimand=f"per-task sub-call accuracy (correct / dispatched) {s['bounded']} - {s['unbounded']}, held-out")
    ans = {k: [a / n] for k, (a, n) in cell_accuracy(calls, "correct_answered").items()}
    answered = paired_contrast(data, "LID-5:answered", ans, s["bounded"], s["unbounded"], {k[0] for k in ans}, alternative="two_sided")
    held = [r for r in data.runs if data.heldout(r)]
    out = paired_contrast(data, "LID-5:outcome", cell_values(held, _full), s["bounded"], s["unbounded"],
                          {r["task_id"] for r in held}, alternative="two_sided", estimand=f"full pass {s['bounded']} - {s['unbounded']}")
    inter = {}
    for name, src in (("accuracy", res), ("outcome", out)):
        per_task = src.get("per_task") or {}
        single = [v for t, v in per_task.items() if not LE.is_composite((data.info.get(t) or {}).get("kind"))]
        comp = [v for t, v in per_task.items() if LE.is_composite((data.info.get(t) or {}).get("kind"))]
        comp3 = [v for t, v in per_task.items() if (data.info.get(t) or {}).get("depth", 1) >= 3]
        comp2 = [v for t, v in per_task.items() if (data.info.get(t) or {}).get("depth", 1) == 2]
        inter[name] = {"composite_minus_single": _rd(permutation_mean_diff(comp, single, perms=data.perms, seed=data.seed)),
                       "depth3_minus_depth2": _rd(permutation_mean_diff(comp3, comp2, perms=data.perms, seed=data.seed)),
                       "mean_single": fmean(single), "mean_composite": fmean(comp)}
    for x in (out, answered):
        x.pop("per_task", None)
    res.update(answered_only=answered, outcome_contrast=out, kind_interaction=inter,
               note="the mediator (sub-call input locality) is manipulated; damage = bounded minus unbounded")
    return res


def _rd(d: Mapping[str, Any]) -> dict[str, Any]:
    return {k: _r(v, 6) for k, v in d.items()}


def composite_table(data: Data, arm: str) -> dict[str, dict[str, Any]]:
    """Per composite (DEV or this panel, not excluded): the arm's composite pass rate and its OWN constituent rates."""
    rates = {k: statistics.fmean(v) for k, v in cell_values(data.runs, _full).items()}
    out = {}
    for t, inf in sorted(data.info.items()):
        if not LE.is_composite(inf.get("kind")) or t in data.excluded_composites:
            continue
        if not (inf.get("split") == "DEV" or (inf.get("split") == "PROSPECTIVE" and inf.get("panel") == data.panel)):
            continue
        pc = rates.get((t, arm))
        ps = [rates.get((c, arm)) for c in inf.get("constituents") or ()]
        if pc is None or not ps or any(p is None for p in ps):
            continue
        prod = math.prod(ps)  # type: ignore[arg-type]
        out[t] = {"p_composite": pc, "p_constituents": ps, "product": prod, "g": prod - pc,
                  "stratum": "DEV" if inf.get("split") == "DEV" else f"PROSPECTIVE/depth{inf.get('depth')}"}
    return out


def _relative_gap(rows: Sequence[tuple[float, float]]) -> float | None:
    """gamma = 1 - sum(p_composite) / sum(product of constituent rates) (ratio estimator)."""
    den = sum(pr for _pc, pr in rows)
    return None if den <= 0 else 1 - sum(pc for pc, _pr in rows) / den


def est_cg1(data: Data, *, bayes: bool) -> dict[str, Any]:
    """CG-1: programs narrow the RELATIVE compositionality gap gamma = 1 - p_AB / prod(p_constituents) (ratio estimator
    over composites with prod > 0 in both arms, each arm using its own constituent rates). Delta = gamma(control) -
    gamma(treatment); one-sided arm-swap randomization test over composite clusters (the sharp null; arms are
    randomized within each task); cluster bootstrap CI. Sensitivity: the additive gap g = prod - p_AB (sign-flip).
    Secondary: MAP logistic program x composite interaction and the hierarchical Bayesian check."""
    s = data.spec["cg1"]
    gc, gt = composite_table(data, s["control"]), composite_table(data, s["treatment"])
    both = sorted(set(gc) & set(gt))
    common = [c for c in both if gc[c]["product"] > 0 and gt[c]["product"] > 0]
    if len({data.cl(c) for c in common}) < 2:
        return unavailable("CG-1", f"{len(common)} composites with positive constituent products in both arms",
                           excluded_composites=sorted(data.excluded_composites))
    rows = {c: ((gc[c]["p_composite"], gc[c]["product"]), (gt[c]["p_composite"], gt[c]["product"])) for c in common}
    by_cl: dict[str, list[str]] = {}
    for c in common:
        by_cl.setdefault(data.cl(c), []).append(c)

    def delta(sel: Mapping[str, tuple[tuple[float, float], tuple[float, float]]]) -> float | None:
        a = _relative_gap([v[0] for v in sel.values()])
        b = _relative_gap([v[1] for v in sel.values()])
        return None if a is None or b is None else a - b

    est = delta(rows)
    rng = random.Random(data.seed)
    hits = 0
    for _ in range(data.perms):
        swapped = {}
        for cl, cs in by_cl.items():
            flip = rng.random() < 0.5
            for c in cs:
                swapped[c] = (rows[c][1], rows[c][0]) if flip else rows[c]
        d = delta(swapped)
        hits += d is not None and est is not None and d >= est - 1e-12
    p = (1 + hits) / (1 + data.perms)
    boot = cluster_bootstrap([(data.cl(c), c) for c in common], lambda cs: delta({c: rows[c] for c in cs}),
                             iters=data.iters, seed=data.seed)
    add = {c: gc[c]["g"] - gt[c]["g"] for c in both}
    add_cl = cluster_means(data, add)
    add_test = sign_flip(list(add_cl.values())) if len(add_cl) >= 2 else {"p_greater": None}
    strata: dict[str, dict[str, Any]] = {}
    for c in common:
        st = strata.setdefault(gc[c]["stratum"], {"n": 0, "rows": {}})
        st["n"] += 1
        st["rows"][c] = rows[c]
    res = {"id": "CG-1", "available": est is not None, "treatment": s["treatment"], "control": s["control"],
           "estimand": "relative gap gamma = 1 - sum p_AB / sum prod(p_constituents): gamma(control) - gamma(treatment)",
           "estimate": est, "ci95": boot["ci95"], "p": p, "p_mc_se": mc_se(p, data.perms),
           "test": "arm-swap randomization over composite clusters (one-sided: programs narrow the gap)",
           "gamma": {s["control"]: _relative_gap([v[0] for v in rows.values()]),
                     s["treatment"]: _relative_gap([v[1] for v in rows.values()])},
           "n_composites": len(common), "n_clusters": len(by_cl),
           "dropped_zero_product": sorted(set(both) - set(common)), "excluded_composites": sorted(data.excluded_composites),
           "by_stratum": {k: {"n": v["n"], "delta": delta(v["rows"])} for k, v in sorted(strata.items())},
           "additive_gap": {"estimate": fmean(add_cl.values()), "p_sign_flip": add_test["p_greater"], "composites": len(both),
                            "label": "sensitivity"},
           "per_composite": {c: {"g_control": _r(gc[c]["g"]), "g_treatment": _r(gt[c]["g"]),
                                 "product_control": _r(gc[c]["product"]), "product_treatment": _r(gt[c]["product"])} for c in both}}
    res["conditional_failure"] = {arm: _conditional_failure(g, float(s.get("solved_threshold", 2 / 3)))
                                  for arm, g in ((s["control"], gc), (s["treatment"], gt))}
    res["logistic"] = _cg1_logistic(data, s, both, bayes=bayes)
    return res


def _conditional_failure(gaps: Mapping[str, Mapping[str, Any]], thr: float) -> dict[str, Any]:
    """P(fail composite | every constituent solved), constituents 'solved' when their pass rate >= thr."""
    sel = [g for g in gaps.values() if all(p >= thr for p in g["p_constituents"])]
    return {"composites": len(sel), "failure_rate": fmean(1 - g["p_composite"] for g in sel), "threshold": thr}


def _cg1_logistic(data: Data, s: Mapping[str, Any], composites: Sequence[str], *, bayes: bool) -> dict[str, Any]:
    tasks = set(composites) | {c for t in composites for c in (data.info.get(t) or {}).get("constituents") or ()}
    rows = []
    for r in data.runs:
        if r["task_id"] not in tasks or r["arm"] not in (s["control"], s["treatment"]) or _full(r) is None:
            continue
        prog = 1.0 if r["arm"] == s["treatment"] else 0.0
        comp = 1.0 if LE.is_composite(r["kind"]) else 0.0
        rows.append((data.cl(r["task_id"]), r["task_id"], [1.0, prog, comp, prog * comp], _full(r)))
    if len(rows) < 8:
        return {"available": False, "reason": f"{len(rows)} runs"}
    b = logistic_map([x for _, _, x, _ in rows], [y for *_, y in rows])
    boot = cluster_bootstrap([(c, (x, y)) for c, _, x, y in rows],
                             lambda xs: (logistic_map([x for x, _ in xs], [y for _, y in xs]) or [None] * 4)[3],
                             iters=data.iters, seed=data.seed)
    out = {"available": b is not None, "model": "logit P(pass) = b0 + b1 prog + b2 composite + b3 prog x composite (MAP, N(0, 2.5^2) slopes)",
           "coefficients": None if b is None else dict(zip(("b0", "b1_prog", "b2_composite", "b3_interaction"), b)),
           "interaction_ci95": boot["ci95"], "runs": len(rows)}
    if bayes:
        bs = data.spec.get("bayes") or {}
        out["bayes"] = hier_logistic([x for _, _, x, _ in rows], [y for *_, y in rows], [t for _, t, _, _ in rows],
                                     names=("b0", "b1_prog", "b2_composite", "b3_interaction"),
                                     iters=int(bs.get("iters", 3000)), warmup=int(bs.get("warmup", 1000)),
                                     chains=int(bs.get("chains", 2)), seed=data.seed)
    return out


# --------------------------------------------------------------------------------------------------
# Secondary family and descriptive analyses
# --------------------------------------------------------------------------------------------------


def est_ret1(data: Data, *, bayes: bool) -> list[dict[str, Any]]:
    """RET-1: frozen champion minus h0p full pass per held-out task (exact sign-flip, one-sided; cluster bootstrap),
    per stream; HOLDOUT (secondary set) and the DEV retention ratio are descriptive."""
    s = data.spec["ret1"]
    out = []
    full = cell_values(data.runs, _full)
    graded = cell_values(data.runs, _graded)
    held_tasks = {r["task_id"] for r in data.runs if data.heldout(r)}
    hold_tasks = {r["task_id"] for r in data.runs if r["split"] == "HOLDOUT"}
    dev_tasks = {r["task_id"] for r in data.runs if r["split"] == "DEV" and not LE.is_composite(r["kind"])}
    for champ in s["champions"]:
        res = paired_contrast(data, f"RET-1:{champ}", full, champ, s["baseline"], held_tasks, alternative="greater",
                              estimand=f"full pass {champ} - {s['baseline']}, held-out tasks")
        if res["available"]:
            g = paired_contrast(data, "graded", graded, champ, s["baseline"], held_tasks, alternative="two_sided")
            h = paired_contrast(data, "holdout", full, champ, s["baseline"], hold_tasks, alternative="two_sided")
            d = paired_contrast(data, "dev", full, champ, s["baseline"], dev_tasks, alternative="two_sided")
            res["graded"] = {k: g.get(k) for k in ("estimate", "ci95", "p_two_sided", "n_tasks")}
            res["holdout"] = {k: h.get(k) for k in ("available", "estimate", "ci95", "p_two_sided", "n_tasks", "reason")}
            res["dev_gain"] = {k: d.get(k) for k in ("available", "estimate", "ci95", "n_tasks", "reason")}
            if d.get("available") and d["estimate"]:
                res["retention_ratio"] = res["estimate"] / d["estimate"]
            if bayes:
                res["bayes"] = _arm_bayes(data, champ, s["baseline"], held_tasks)
            res.pop("per_task", None)
        out.append(res)
    return out


def _arm_bayes(data: Data, treat: str, ctrl: str, tasks: set[str]) -> dict[str, Any]:
    rows = [(r["task_id"], [1.0, 1.0 if r["arm"] == treat else 0.0], _full(r)) for r in data.runs
            if r["task_id"] in tasks and r["arm"] in (treat, ctrl) and _full(r) is not None]
    if len(rows) < 8:
        return {"available": False, "reason": f"{len(rows)} runs"}
    bs = data.spec.get("bayes") or {}
    return hier_logistic([x for _, x, _ in rows], [y for *_, y in rows], [t for t, _, _ in rows], names=("b0", "b1_arm"),
                         iters=int(bs.get("iters", 3000)), warmup=int(bs.get("warmup", 1000)),
                         chains=int(bs.get("chains", 2)), seed=data.seed)


def est_ret2(data: Data) -> dict[str, Any]:
    """RET-2: retention vs equal-budget best-of-n on held-out tasks (two-sided sign-flip), costs per task, and the
    repayment horizon = learning cost / per-task saving relative to the search arm (only when retention is not worse
    than search by more than the non-inferiority margin)."""
    s = data.spec["ret2"]
    held = [r for r in data.runs if data.heldout(r)]
    tasks = {r["task_id"] for r in held}
    full = cell_values(held, _full)
    res = paired_contrast(data, "RET-2", full, s["retention"], s["search"], tasks, alternative="two_sided",
                          estimand=f"full pass {s['retention']} - {s['search']}, held-out tasks")
    cost = cell_values(held, lambda r: _float(r.get("cost_usd")))
    mean_cost = {a: fmean(statistics.fmean(v) for (t, aa), v in cost.items() if aa == a)
                 for a in (s["retention"], s["search"], s["baseline"])}
    gain = paired_contrast(data, "gain", full, s["retention"], s["baseline"], tasks, alternative="two_sided")
    res.pop("per_task", None)
    res["cost_per_run_usd"] = mean_cost
    res["gain_vs_baseline"] = gain.get("estimate")
    c_learn = _float((s.get("learning_cost_usd") or {}).get(s["retention"]))
    horizon: dict[str, Any] = {"learning_cost_usd": c_learn}
    if c_learn is None:
        horizon["status"] = "unavailable: no learning cost declared"
    elif not res.get("available"):
        horizon["status"] = "unavailable: no paired retention/search tasks"
    elif res["estimate"] < -float(s["noninferiority_margin"]):
        horizon["status"] = "not repaid: retention is worse than equal-budget search by more than the margin"
    else:
        cs, cr = mean_cost.get(s["search"]), mean_cost.get(s["retention"])
        if cs is None or cr is None:
            horizon["status"] = "unavailable: missing costs"
        elif cs <= cr:
            horizon.update(status="never: retention saves nothing per task relative to search", tasks=None)
        else:
            horizon.update(status="repaid", tasks=c_learn / (cs - cr), saving_per_task_usd=cs - cr)
    v = _float(s.get("value_per_pass_usd"))
    g = gain.get("estimate")
    if c_learn is not None and v and g and g > 0:
        horizon["tasks_by_value"] = c_learn / (g * v)
    res["repayment_horizon"] = horizon
    return res


def _float(v: Any) -> float | None:
    return LE._float_or_none(v)


def est_caus1(data: Data) -> list[dict[str, Any]]:
    """CAUS-1: factorial main effects (average simple effects), the 2-way interaction and exact Shapley values per
    held-out task, averaged over clusters; two-sided sign-flip tests; Shapley shares of the full-vs-none gap."""
    s = data.spec["caus1"]
    factors = list(s["factors"])
    cells_spec = {arm: frozenset(f) for arm, f in s["cells"].items()}
    by_set = {v: a for a, v in cells_spec.items()}
    subsets = [frozenset(c) for n in range(len(factors) + 1) for c in itertools.combinations(factors, n)]
    names = factors + (["interaction"] if len(factors) == 2 else [])
    if set(subsets) != set(by_set):
        return [unavailable(f"CAUS-1:{n}", "the declared cells do not cover the full factorial") for n in names]
    full = cell_values([r for r in data.runs if data.heldout(r)], _full)
    per_task: dict[str, dict[str, float]] = {}
    for t in sorted({t for t, _ in full}):
        y = {sset: full.get((t, by_set[sset])) for sset in subsets}
        if any(not v for v in y.values()):
            continue
        val = {sset: statistics.fmean(v) for sset, v in y.items()}  # type: ignore[arg-type]
        eff = {}
        for f in factors:
            eff[f] = statistics.fmean([val[x] for x in subsets if f in x]) - statistics.fmean([val[x] for x in subsets if f not in x])
        if len(factors) == 2:
            a, b = factors
            eff["interaction"] = val[frozenset({a, b})] - val[frozenset({a})] - val[frozenset({b})] + val[frozenset()]
        for f, phi in shapley_exact(factors, val).items():
            eff["shapley:" + f] = phi
        eff["total"] = val[frozenset(factors)] - val[frozenset()]
        per_task[t] = eff
    if len({data.cl(t) for t in per_task}) < 2:
        return [unavailable(f"CAUS-1:{n}", f"{len(per_task)} held-out tasks with every factorial cell") for n in names]
    out = []
    for n in names:
        clv = cluster_means(data, {t: e[n] for t, e in per_task.items()})
        test = sign_flip(list(clv.values()))
        boot = cluster_bootstrap(list(clv.items()), lambda xs: fmean(xs), iters=data.iters, seed=data.seed)
        row = {"id": f"CAUS-1:{n}", "available": True,
               "estimand": f"factorial {'interaction' if n == 'interaction' else 'main effect of ' + n} (full pass)",
               "estimate": statistics.fmean(clv.values()), "ci95": boot["ci95"], "p": test["p_two_sided"],
               "test": "exact sign-flip on cluster means (two-sided)", "n_tasks": len(per_task), "n_clusters": len(clv)}
        if n != "interaction":
            items = [(data.cl(t), e) for t, e in per_task.items()]

            def share(xs: Sequence[Mapping[str, float]], f: str = n) -> float | None:
                tot = fmean(x["total"] for x in xs)
                return None if not tot or abs(tot) < 1e-9 else fmean(x["shapley:" + f] for x in xs) / tot  # type: ignore[operator]

            row["shapley"] = fmean(e["shapley:" + n] for e in per_task.values())
            row["shapley_share"] = share(list(per_task.values()))
            row["shapley_share_ci95"] = cluster_bootstrap(items, share, iters=data.iters, seed=data.seed)["ci95"]
        out.append(row)
    return out


def _redraw(u: Any, shown: bool) -> Any:
    if is_dataclass(u):
        return replace(u, shown=shown)
    return types.SimpleNamespace(**{**vars(u), "shown": shown})


def fisher_randomization(units: Sequence[Any], stat: Callable[[Sequence[Any]], float | None], *, draws: int,
                         seed: int) -> dict[str, Any]:
    """Fisher randomization test of the sharp null (no unit's outcome depends on its show/omit decision): re-draw every
    logged decision from its declared probability (`shown ~ Bernoulli(p_show)`, independently, as the design did),
    recompute `stat` with outcomes held fixed; two-sided p = (1 + #{|T*| >= |T|}) / (1 + B)."""
    t0 = stat(units)
    if t0 is None:
        return {"estimate": None, "p": None, "draws": 0}
    rng = random.Random(seed)
    hits = valid = 0
    for _ in range(draws):
        t = stat([_redraw(u, rng.random() < float(u.p_show)) for u in units])
        if t is None:
            continue
        valid += 1
        hits += abs(t) >= abs(t0) - 1e-12
    p = (1 + hits) / (1 + valid) if valid else None
    return {"estimate": t0, "p": p, "draws": valid, "p_mc_se": mc_se(p, valid)}


def est_caus2(stream_dirs: Sequence[Path], *, iters: int = 2000, perms: int = 9999, seed: int = LE.DEFAULT_SEED,
              scope: str = "improver") -> dict[str, Any]:
    """CAUS-2: randomized lesson inclusion. Units and the estimator are P5's (`core.lesson_randomization`:
    `extract_units`, the primary estimand `pooled_effect`, pooled shown vs omitted, Hajek); the test is a Fisher
    randomization test that re-draws the logged decisions (`fisher_randomization`). Primary data: every staged decision
    with a settled outcome (`committed_only=False`); the committed-only selection is reported as a check."""
    try:
        from . import lesson_randomization as LR  # type: ignore[attr-defined]
    except ImportError:
        return unavailable("CAUS-2", "core.lesson_randomization (P5) is not importable")
    missing = [n for n in ("extract_units", "pooled_effect", "analyze_units") if not callable(getattr(LR, n, None))]
    if missing:
        return unavailable("CAUS-2", f"core.lesson_randomization lacks {missing}")

    def collect(committed_only: bool) -> tuple[list[Any], dict[str, Any], list[str]]:
        units: list[Any] = []
        problems: dict[str, Any] = {}
        errors = []
        for d in stream_dirs:
            try:
                us, pr = LR.extract_units(Path(d), committed_only=committed_only)
            except (OSError, ValueError) as e:
                errors.append(f"{d}: {type(e).__name__}: {e}")
                continue
            units.extend(us)
            problems.update(pr)
        return units, problems, errors

    def stat(us: Sequence[Any]) -> float | None:
        return LR.pooled_effect(list(us), n_boot=0, seed=seed).get("estimate")

    units, problems, errors = collect(False)
    sel = [u for u in units if getattr(u, "scope", None) == scope and getattr(u, "outcome", None) is not None]
    if not sel:
        return unavailable("CAUS-2", f"no {scope}-scope lesson_inclusion units with a settled outcome ({len(units)} in total)"
                           + (f"; {'; '.join(errors)}" if errors else ""))
    primary = LR.pooled_effect(sel, n_boot=iters, seed=seed)
    if not primary.get("estimable"):
        return unavailable("CAUS-2", "an arm (shown or omitted) is empty", pooled=primary)
    frt = fisher_randomization(sel, stat, draws=perms, seed=seed)
    committed_units, _cp, _ce = collect(True)
    csel = [u for u in committed_units if getattr(u, "scope", None) == scope and getattr(u, "outcome", None) is not None]
    check = fisher_randomization(csel, stat, draws=min(perms, 1999), seed=seed) if csel else {"estimate": None, "p": None}
    return {"id": "CAUS-2", "available": frt["p"] is not None, "scope": scope,
            "estimand": f"pooled shown - omitted lesson outcome ({scope} scope, Hajek; P5 primary estimand)",
            "estimate": primary.get("estimate"), "ci95": (primary.get("bootstrap") or {}).get("ci"), "p": frt["p"],
            "p_mc_se": frt.get("p_mc_se"), "test": "Fisher randomization test re-drawing the logged decisions (two-sided)",
            "units": len(sel), "tasks": primary.get("tasks"), "pooled": primary, "conformance_problems": problems,
            "committed_only_check": {"units": len(csel), "estimate": check.get("estimate"), "p": check.get("p")},
            "report": LR.analyze_units(units, n_boot=min(iters, 500), seed=seed), "stream_errors": errors}


def est_proc1(data: Data) -> list[dict[str, Any]]:
    """PROC-1 (descriptive): inheritance vs Harness² library-only retention, paired by held-out task."""
    full = cell_values([r for r in data.runs if data.heldout(r)], _full)
    out = []
    for a, b in data.spec["proc1"]["pairs"]:
        c = paired_contrast(data, f"PROC-1:{a}-{b}", full, a, b, {t for t, _ in full}, alternative="two_sided",
                            estimand=f"full pass {a} - {b}")
        c.pop("per_task", None)
        c["descriptive"] = True
        out.append(c)
    return out


def est_icc(data: Data) -> dict[str, Any]:
    """ICC per arm (one-way ANOVA on full pass; held-out and DEV separately) and two-way variance components."""
    out: dict[str, Any] = {"per_arm": {}, "variance_components": {}}
    for label, sel in (("heldout", lambda r: data.heldout(r)), ("DEV", lambda r: r["split"] == "DEV")):
        cells = cell_values([r for r in data.runs if sel(r)], _full)
        for arm in sorted({a for _, a in cells}):
            out["per_arm"].setdefault(arm, {})[label] = _rd(icc_oneway([v for (t, a), v in cells.items() if a == arm]))
        out["variance_components"][label] = variance_components(cells)
    return out


def composition_shift(data: Data, measures: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Descriptive (development): how far composite trajectories sit from DEV single faults, as the arm-stratified AUC
    of prefix (a1) similarity, DEV single faults (LOTO) vs pilot-panel composites. 0.5: no shift."""
    rows = []
    for m in measures:
        score = ((m.get("measures") or {}).get(data.rep) or {}).get("sim_knn_success")
        if score is None:
            continue
        if m.get("split") == "DEV" and not LE.is_composite(m.get("kind")) and m.get("family") in data.spec["reference_families"]:
            label = True
        elif m.get("split") == "PROSPECTIVE" and m.get("panel") == "pilot" and LE.is_composite(m.get("kind")):
            label = False
        else:
            continue
        rows.append({"task_id": m["task_id"], "cluster": str(m.get("group_id") or m["task_id"]) + ("|s" if label else "|c"),
                     "arm": m["arm"], "score": float(score), "id": label})
    res = LE.lid1_auc(rows, iters=min(data.iters, 1000), perms=min(data.perms, 999), seed=data.seed)
    res["descriptive"] = "DEV single faults vs pilot composites (development only)"
    return res


# --------------------------------------------------------------------------------------------------
# Gatekeeping, verdict
# --------------------------------------------------------------------------------------------------


def gatekeeping(primary: Mapping[str, Mapping[str, Any]], alpha: float, stages: Sequence[Sequence[str]] = STAGES,
                ) -> dict[str, Any]:
    """Fixed-sequence (serial) gatekeeping: stage s is tested with Holm at alpha only when every hypothesis of stage
    s - 1 holds; a hypothesis holds when Holm rejects it AND its declared extra condition holds (LID-1: AUC >= 0.6;
    LID-3a: beats the length-only neighbours).

    Strong FWER control: let s* be the first stage containing a true null. Stages before s* contain only false nulls,
    so no false rejection happens there. A false rejection in a stage after s* needs the gate of s* open, which needs
    every hypothesis of s* rejected, including its true null; so any false rejection implies a false rejection within
    s*, whose Holm procedure has FWER <= alpha. Extra conditions only remove rejections."""
    decisions: dict[str, dict[str, Any]] = {}
    out_stages = []
    gate_open = True
    for i, hyps in enumerate(stages):
        if not gate_open:
            for h in hyps:
                decisions[h] = {"stage": i + 1, "tested": False, "reject": False, "holds": False, "p": (primary.get(h) or {}).get("p"),
                                "p_holm": None, "reason": f"stage {i + 1} not tested: the stage-{i} gate is closed"}
            out_stages.append({"stage": i + 1, "hypotheses": list(hyps), "tested": False, "gate_passed": False})
            continue
        ps = {h: (primary.get(h) or {}).get("p") if (primary.get(h) or {}).get("available") else None for h in hyps}
        hm = holm(ps, alpha)
        for h in hyps:
            extra = (primary.get(h) or {}).get("extra_condition", True)
            holds = bool(hm[h]["reject"] and extra)
            decisions[h] = {"stage": i + 1, "tested": True, "reject": bool(hm[h]["reject"]), "holds": holds,
                            "p": hm[h]["p"], "p_holm": hm[h]["p_holm"], "available": hm[h]["available"],
                            "extra_condition": (primary.get(h) or {}).get("extra_condition_text")}
        gate_open = all(decisions[h]["holds"] for h in hyps)
        out_stages.append({"stage": i + 1, "hypotheses": list(hyps), "tested": True, "gate_passed": gate_open})
    return {"alpha": alpha, "procedure": "serial gatekeeping, Holm within stage", "stages": out_stages, "decisions": decisions}


def lid_verdict(primary: Mapping[str, Mapping[str, Any]], gk: Mapping[str, Any]) -> dict[str, Any]:
    """The pre-registered joint pattern (preregistration §7). Condition 1 needs LID-1 AND C1-NI; LID-4 counts only
    with Condition 1."""
    held = {h: bool((gk["decisions"].get(h) or {}).get("holds")) for h in PRIMARY_FAMILY}
    lid2 = primary.get("LID-2") or {}
    c2 = "equivalent" if held["LID-2"] else ("materially_lower" if lid2.get("materially_lower") else "inconclusive")
    strata_lower = [k for k, v in (lid2.get("materially_lower_strata") or {}).items() if v]
    cond1 = held["LID-1"] and held["C1-NI"]
    transfer_refuted = bool((primary.get("LID-3a") or {}).get("refuted"))
    lid4 = held["LID-4"] and cond1
    if c2 == "materially_lower":
        verdict = "falsified: sub-calls are less reliable on new inputs (Condition 2 fails)"
    elif transfer_refuted:
        verdict = "falsified: held-out reward falls below DEV-neighbour reward by more than the margin (no transfer)"
    elif strata_lower:
        verdict = (f"falsified for composition: Condition 2 fails on {' and '.join(strata_lower)} although the pooled test "
                   "does not show it; no compositional LID claim")
    elif cond1 and held["LID-2"] and held["LID-3a"] and lid4 and held["LID-5"]:
        verdict = "supported: both conditions hold, transfer holds, and the harness and locality causally raise the LID measures"
    elif cond1 and held["LID-2"] and held["LID-3a"] and (lid4 or held["LID-5"]):
        verdict = "supported with partial mechanism: conditions and transfer hold; only one of LID-4/LID-5 shows the causal role"
    elif cond1 and held["LID-2"] and held["LID-3a"]:
        verdict = "conditions hold, harness role not shown: Condition 1, Condition 2 and transfer hold; LID-4 and LID-5 do not"
    elif held["LID-2"] and held["LID-3a"]:
        verdict = "partially supported: Condition 2 and transfer hold, Condition 1 is not established"
    elif held["LID-2"] or held["LID-3a"]:
        verdict = "partially supported: only one of Condition 2 (LID-2) and transfer (LID-3a) holds"
    else:
        verdict = "inconclusive"
    notes = []
    if not held["LID-1"]:
        notes.append("LID-1 does not hold: similarity is not a valid distribution measure here; Condition 1 and LID-4 "
                     "are not measurable, and later stages are not tested")
    elif not held["C1-NI"]:
        notes.append("Condition 1 on held-out tasks (C1-NI) is not established")
    notes.append("LID-3b (gap explained by both 1 - similarity and sub-call error): " + ("holds" if held["LID-3b"] else "not shown"))
    if held["CG-1"]:
        notes.append("CG-1 holds: programs narrow the relative compositionality gap")
    return {"verdict": verdict, "condition_1": cond1, "condition_2": c2, "condition_2_strata_lower": strata_lower,
            "holds": held, "lid4_counts": lid4, "notes": notes}


# --------------------------------------------------------------------------------------------------
# Analysis entry point and report
# --------------------------------------------------------------------------------------------------


def load_spec(path: Path | None = None) -> dict[str, Any]:
    p = Path(path) if path else SPEC_PATH
    if p.is_file():
        spec = json.loads(p.read_text(encoding="utf-8"))
        if spec.get("schema") != SPEC_SCHEMA:
            raise ValueError(f"{p}: not an {SPEC_SCHEMA} file")
        return {**json.loads(json.dumps(DEFAULT_SPEC)), **spec}
    return json.loads(json.dumps(DEFAULT_SPEC))


def write_spec(path: Path = SPEC_PATH) -> Path:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(DEFAULT_SPEC, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return Path(path)


def _resolve_lid_inputs(spec: Mapping[str, Any], thresholds: Mapping[str, Any] | None, runs: Sequence[Mapping[str, Any]],
                        *, confirmatory: bool) -> dict[str, Any]:
    """Prefix k, primary representation and Condition-1 margin: from the frozen thresholds file; in pilot mode without
    one, fitted on the DEV data in hand (development only)."""
    if thresholds and thresholds.get("prefix_k"):
        cm = (thresholds.get("condition1_margin") or {}).get("margin")
        return {"prefix_k": int(thresholds["prefix_k"]), "rep": thresholds.get("primary_representation") or spec["primary_representation_fallback"],
                "c1_margin": float(cm) if cm is not None else float(spec["cond1"]["margin_fallback"]), "source": "thresholds file"}
    if confirmatory:
        raise InputRefused("confirmatory analysis refused: no frozen thresholds file with a prefix cap")
    prefix = LE.prefix_rule_k(runs, reference_families=spec["reference_families"])
    return {"prefix_k": prefix.get("k") or LE.DEFAULT_PREFIX_K, "rep": spec["primary_representation_fallback"],
            "c1_margin": float(spec["cond1"]["margin_fallback"]), "source": "fitted on the DEV data in hand (pilot only)"}


def analyze(eval_dirs: Sequence[Path], reference_dirs: Sequence[Path], out_dir: Path, *, confirmatory: bool,
            spec_path: Path | None = None, thresholds_path: Path | None = None, stream_dirs: Sequence[Path] = (),
            pool_manifest: Path | None = None, freeze_path: Path | None = None, exposure_log: Path | None = None,
            bayes: bool = True, runs: Sequence[Mapping[str, Any]] | None = None) -> dict[str, Any]:
    """`evoh lid-eval analyze`: every estimator, the gatekept primary family, Holm on the secondary family, the LID
    verdict; writes results.json, report.md, measures.jsonl and subcalls.jsonl. `runs` (normalized rows) replaces the
    directories in tests. Confirmatory mode needs the frozen hash and declared inputs; there is no override."""
    spec = load_spec(spec_path)
    tpath = Path(thresholds_path) if thresholds_path else (LE.THRESHOLDS_PATH if LE.THRESHOLDS_PATH.is_file() else None)
    thresholds = LE.load_thresholds(tpath) if tpath else None
    code_hash = analysis_code_sha256(spec_path=Path(spec_path) if spec_path else SPEC_PATH, thresholds_path=tpath)
    frozen = _frozen_hash(freeze_path)
    if confirmatory and frozen != code_hash:
        raise InputRefused(f"confirmatory analysis refused: analysis code hash {code_hash} does not match the frozen "
                           f"hash {frozen!r} in {freeze_path or FREEZE_PATH}")
    all_runs = list(runs) if runs is not None else LE.load_eval_dirs([*eval_dirs, *reference_dirs])
    selected, dropped = select_runs(all_runs, confirmatory=confirmatory, spec=spec)
    lid = _resolve_lid_inputs(spec, thresholds, selected, confirmatory=confirmatory)
    excluded = prior_exposed_composites(all_runs, load_exposures(exposure_log)) if confirmatory else set()
    pool_rows = _pool_rows(pool_manifest)
    measures = LE.measure_runs(selected, k=int(spec["k"]), prefix_k=lid["prefix_k"], seed=int(spec["seed"]),
                               reference_families=spec["reference_families"], equalize_arms=spec["lid_arms"])
    calls = LE.subcall_rows(selected)
    info = task_info(selected, pool_rows)
    data = Data(spec=spec, rep=lid["rep"], panel="confirmatory" if confirmatory else "pilot", runs=selected,
                measures={m["key"]: m for m in measures}, calls=calls, info=info, cluster=task_clusters(info),
                c1_margin=lid["c1_margin"], excluded_composites=excluded)
    primary = {"LID-1": est_lid1(data, measures), "LID-2": est_lid2(data), "LID-3a": est_lid3a(data),
               "C1-NI": est_cond1(data), "LID-4": est_lid4(data), "LID-5": est_lid5(data), "LID-3b": est_lid3b(data),
               "CG-1": est_cg1(data, bayes=bayes)}
    gk = gatekeeping(primary, float(spec["alpha"]), [tuple(s) for s in spec["stages"]])
    secondary: dict[str, dict[str, Any]] = {r["id"]: r for r in est_ret1(data, bayes=bayes)}
    secondary["RET-2"] = est_ret2(data)
    secondary.update({r["id"]: r for r in est_caus1(data)})
    secondary["CAUS-2"] = est_caus2(stream_dirs, iters=data.iters, perms=data.perms, seed=data.seed,
                                    scope=str((spec.get("caus2") or {}).get("scope", "improver")))
    fam_s = list(spec["families"]["secondary"])
    holm_s = holm({h: (secondary.get(h) or {}).get("p") if (secondary.get(h) or {}).get("available") else None for h in fam_s},
                  float(spec["alpha"]))
    descriptive = {"PROC-1": est_proc1(data), "ICC": est_icc(data),
                   "oracle_accuracy": LE.oracle_accuracy_table(calls, by=("arm", "program", "split", "kind", "locality")),
                   "check_accuracy": LE.oracle_accuracy_table([dict(c, answered=True, dispatch_known=False, correct_answered=c["correct"])
                                                               for c in LE.check_rows(selected)],
                                                              by=("arm", "program", "check_kind", "split")),
                   "lid_measures": _measure_summary(data, measures)}
    if not confirmatory:
        descriptive["composition_shift"] = composition_shift(data, measures)
    results = {
        "schema": RESULTS_SCHEMA, "created": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
        "mode": "confirmatory" if confirmatory else "pilot (development evidence; not confirmatory)",
        "analysis_code_sha256": code_hash, "frozen_sha256": frozen, "frozen_match": frozen == code_hash,
        "thresholds": {"path": str(tpath) if tpath else None, "digest": (thresholds or {}).get("digest"),
                       "provisional": (thresholds or {}).get("provisional")},
        "lid_inputs": lid, "primary_representation": lid["rep"], "alpha": float(spec["alpha"]),
        "data": {"rows_read": len(all_runs), "rows_used": len(selected), "dropped": dropped,
                 "excluded_not_completed": sum(1 for r in selected if not r.get("completed")),
                 "excluded_no_outcome": sum(1 for r in selected if r.get("completed") and r.get("full") is None),
                 "missing_by_arm": _missing_by_arm(selected), "excluded_composites": sorted(excluded),
                 "runs_by_split_arm": {f"{k[0]}|{k[1]}": v for k, v in sorted(Counter((r["split"], r["arm"]) for r in selected).items())},
                 "subcalls_dispatched": len(calls), "subcalls_determinable": accuracy_of(calls)[1]},
        "primary": primary, "gatekeeping": gk, "secondary": secondary, "holm_secondary": holm_s,
        "descriptive": descriptive, "lid_verdict": lid_verdict(primary, gk), "not_a_predictor": LE.NOT_A_PREDICTOR,
    }
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "results.json").write_text(json.dumps(_jsonable(results), indent=1, sort_keys=True) + "\n", encoding="utf-8")
    (out / "measures.jsonl").write_text("".join(json.dumps(m, sort_keys=True, default=str) + "\n" for m in measures), encoding="utf-8")
    (out / "subcalls.jsonl").write_text("".join(json.dumps(c, sort_keys=True, default=str) + "\n" for c in calls), encoding="utf-8")
    (out / "report.md").write_text(render_report(results), encoding="utf-8")
    return results


def _missing_by_arm(runs: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Per arm: held-out runs, runs without a usable outcome (not completed, or no full-pass label) and that share;
    a spread of more than 5 points between arms is flagged (preregistration §3)."""
    out: dict[str, Any] = {}
    for arm in sorted({r["arm"] for r in runs}):
        rs = [r for r in runs if r["arm"] == arm and r["split"] != "DEV"]
        if not rs:
            continue
        miss = sum(1 for r in rs if r.get("full") is None)
        out[arm] = {"runs": len(rs), "missing": miss, "share": miss / len(rs)}
    shares = [v["share"] for v in out.values()]
    return {"held_out_by_arm": out, "differential_flag": bool(shares) and max(shares) - min(shares) > 0.05}


def _pool_rows(path: Path | None) -> list[dict[str, Any]]:
    if not path:
        return []
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    rows = (raw.get("rows") or raw.get("tasks") or []) if isinstance(raw, Mapping) else raw
    return [dict(r) for r in rows if isinstance(r, Mapping)]


def _frozen_hash(path: Path | None) -> str | None:
    p = Path(path) if path else FREEZE_PATH
    if not p.is_file():
        return None
    return json.loads(p.read_text(encoding="utf-8")).get("analysis_code_sha256")


def _measure_summary(data: Data, measures: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    cells: dict[tuple[str, str, str], list[Mapping[str, Any]]] = {}
    for m in measures:
        if not m.get("trajectory_available"):
            continue
        kind = "composite" if LE.is_composite(m.get("kind")) else "single"
        cells.setdefault((m["arm"], f"{m['split']}/{m.get('panel') or '-'}", kind), []).append(m)
    out = []
    for (arm, split, kind), ms in sorted(cells.items()):
        row: dict[str, Any] = {"arm": arm, "split": split, "kind": kind, "runs": len(ms)}
        for name in ("sim_knn_success", "neighbor_reward", "neighbor_full_pass", "sim_combined", "len_tokens_knn_success"):
            vals = [((m.get("measures") or {}).get(data.rep) or {}).get(name) for m in ms]
            vals = [v for v in vals if v is not None]
            row[name] = fmean(vals)
        row["pre_edit_calls"] = fmean(m["pre_edit_calls"] for m in ms if m.get("pre_edit_calls") is not None)
        accs = [(m.get("oracle") or {}) for m in ms]
        chk = sum(a.get("checked_subcalls") or 0 for a in accs)
        row["checked_subcalls"] = chk
        row["oracle_accuracy"] = (sum(a.get("correct_subcalls") or 0 for a in accs) / chk) if chk else None
        out.append(row)
    return out


def _jsonable(x: Any) -> Any:
    if isinstance(x, Mapping):
        return {str(k): _jsonable(v) for k, v in x.items() if k != "draws"}
    if isinstance(x, (list, tuple)):
        return [_jsonable(v) for v in x]
    if isinstance(x, float):
        return round(x, 6) if math.isfinite(x) else None
    if isinstance(x, (set, frozenset)):
        return sorted(x)
    return x


def _fmt(v: Any, nd: int = 3) -> str:
    if v is None:
        return "n/a"
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, float):
        return f"{v:.{nd}f}"
    if isinstance(v, list) and len(v) == 2 and all(isinstance(x, (int, float)) for x in v):
        return f"[{v[0]:.{nd}f}, {v[1]:.{nd}f}]"
    return str(v)


def _est_text(r: Mapping[str, Any]) -> str:
    est = r.get("estimate")
    return ", ".join(f"{k} {_fmt(v)}" for k, v in est.items()) if isinstance(est, Mapping) else _fmt(est)


def render_report(results: Mapping[str, Any]) -> str:
    """`report.md`: the gatekept primary family, the secondary family with Holm, the LID verdict, descriptive tables."""
    lines = [f"# evoh-b LID evaluation: {results['mode']}", "",
             f"- analysis code SHA-256: `{results['analysis_code_sha256']}` (frozen: `{results.get('frozen_sha256')}`, "
             f"match: {results.get('frozen_match')})",
             f"- thresholds: `{(results.get('thresholds') or {}).get('path')}` digest `{(results.get('thresholds') or {}).get('digest')}`"
             f" (provisional: {(results.get('thresholds') or {}).get('provisional')})",
             f"- LID inputs: {json.dumps(results['lid_inputs'], sort_keys=True)}; alpha {results['alpha']}",
             f"- data: {json.dumps(_jsonable(results['data']), sort_keys=True)}", "",
             f"**LID verdict:** {results['lid_verdict']['verdict']}", ""]
    if (results["data"].get("missing_by_arm") or {}).get("differential_flag"):
        lines += ["**Missing outcomes differ between arms by more than 5 points**: contrasts may be biased by missingness.", ""]
    lines += [f"- {n}" for n in results["lid_verdict"].get("notes") or ()]
    lines += ["", "## Primary family (serial gatekeeping, Holm within stage)", "",
              "| stage | ID | estimand | estimate | 95% CI | test | p (MC SE) | p (Holm) | decision |", "|---|---|---|---|---|---|---|---|---|"]
    gk = results["gatekeeping"]["decisions"]
    for stage in results["gatekeeping"]["stages"]:
        for hid in stage["hypotheses"]:
            r, d = results["primary"].get(hid) or {}, gk.get(hid) or {}
            dec = ("holds" if d.get("holds") else ("rejected, extra condition fails" if d.get("reject") else
                   ("not computable" if d.get("tested") and not d.get("available") else ("not tested (gate closed)" if not d.get("tested") else "not rejected"))))
            lines.append(f"| {stage['stage']} | {hid} | {r.get('estimand') or r.get('reason') or ''} | {_est_text(r)} | "
                         f"{_fmt(r.get('ci95') or r.get('ci90'))} | {r.get('test') or ''} | {_fmt(r.get('p'), 4)} ({_fmt(r.get('p_mc_se'), 4)}) "
                         f"| {_fmt(d.get('p_holm'), 4)} | {dec} |")
    lines += ["", "## Secondary family (Holm)", "", "| ID | estimand | estimate | 95% CI | test | p | p (Holm) | decision |",
              "|---|---|---|---|---|---|---|---|"]
    for hid in [h for h in SECONDARY_FAMILY if h in results["holm_secondary"]] + [h for h in results["holm_secondary"] if h not in SECONDARY_FAMILY]:
        h, r = results["holm_secondary"][hid], results["secondary"].get(hid) or {}
        dec = "reject H0" if h.get("reject") else ("not computable" if not h.get("available") else "not rejected")
        lines.append(f"| {hid} | {r.get('estimand') or r.get('reason') or ''} | {_est_text(r)} | {_fmt(r.get('ci95'))} "
                     f"| {r.get('test') or ''} | {_fmt(h.get('p'), 4)} | {_fmt(h.get('p_holm'), 4)} | {dec} |")
    lid1 = results["primary"].get("LID-1") or {}
    cal = lid1.get("calibration") or {}
    if cal:
        lines += ["", "## LID-1 by representation (DEV/pilot only)", "", "| representation | AUC | 95% CI | p (perm) | ID runs | OOD runs |",
                  "|---|---|---|---|---|---|"]
        for rep, r in (cal.get("representations") or {}).items():
            lines.append(f"| {rep} | {_fmt(r.get('auc'))} | {_fmt(r.get('ci95'))} | {_fmt(r.get('p_perm_one_sided'), 4)} "
                         f"| {r.get('n_id_runs', 'n/a')} | {r.get('n_ood_runs', 'n/a')} |")
        for rep, cs in (cal.get("length_controls") or {}).items():
            for c, r in cs.items():
                lines.append(f"| {rep}: {c} (control) | {_fmt(r.get('auc'))} | {_fmt(r.get('ci95'))} | {_fmt(r.get('p_perm_one_sided'), 4)} "
                             f"| {r.get('n_id_runs', 'n/a')} | {r.get('n_ood_runs', 'n/a')} |")
    lines += ["", "## LID measures by arm, split and kind (primary representation)", "",
              "| arm | split | kind | runs | pre-edit calls | sim (a1) | neighbour reward (a2) | combined sim (a3) | token-length control | determinable sub-calls | accuracy (correct/dispatched) |",
              "|---|---|---|---|---|---|---|---|---|---|---|"]
    for row in results["descriptive"]["lid_measures"]:
        lines.append(f"| {row['arm']} | {row['split']} | {row['kind']} | {row['runs']} | {_fmt(row['pre_edit_calls'], 1)} "
                     f"| {_fmt(row['sim_knn_success'])} | {_fmt(row['neighbor_reward'])} | {_fmt(row['sim_combined'])} "
                     f"| {_fmt(row['len_tokens_knn_success'])} | {row['checked_subcalls']} | {_fmt(row['oracle_accuracy'])} |")
    lines += ["", "## Sub-call accuracy (per dispatched sub-call)", "",
              "| arm | program | split | kind | locality | dispatched | answer rate | accuracy | answered-only | tasks |",
              "|---|---|---|---|---|---|---|---|---|---|"]
    for row in results["descriptive"]["oracle_accuracy"]:
        lines.append(f"| {row['arm']} | {row['program']} | {row['split']} | {row['kind']} | {row['locality']} | {row['subcalls']} "
                     f"| {_fmt(row['answer_rate'])} | {_fmt(row['accuracy'])} | {_fmt(row['accuracy_answered'])} | {row['tasks']} |")
    icc = results["descriptive"]["ICC"]
    lines += ["", "## ICC and variance components", ""]
    for arm, v in icc["per_arm"].items():
        lines.append(f"- {arm}: " + "; ".join(f"{k} ICC {_fmt(x.get('icc'))} ({x.get('groups')} tasks)" for k, x in v.items()))
    for k, v in icc["variance_components"].items():
        lines.append(f"- variance components ({k}): " + (json.dumps({a: _r(b) for a, b in (v.get('shares') or {}).items()})
                                                         if v.get("available") else str(v.get("reason"))))
    lines += ["", "## Descriptive", ""]
    for r in results["descriptive"]["PROC-1"]:
        lines.append(f"- {r['id']}: {_fmt(r.get('estimate'))} {_fmt(r.get('ci95'))}" + ("" if r.get("available") else f" ({r.get('reason')})"))
    cs = results["descriptive"].get("composition_shift")
    if cs:
        lines.append(f"- composition shift (DEV singles vs pilot composites, AUC of prefix similarity): {_fmt(cs.get('auc'))} {_fmt(cs.get('ci95'))}")
    lines += ["", f"_{results['not_a_predictor']}._", ""]
    return "\n".join(lines)


# --------------------------------------------------------------------------------------------------
# Analysis-code hash and freeze
# --------------------------------------------------------------------------------------------------


DEPENDENCIES = (
    (gate, ("grid", "_subset_counts", "_count_at_least", "permutation_p_values", "_betacf", "_betainc", "_t_cdf",
            "t_quantile", "interval")),
    (LT, ("simlib_tokenize", "weighted_jaccard_similarity", "_compact_input", "tool_records_from_stream",
          "tool_trajectory_text", "WeightedNeighborIndex", "k_nearest", "auc")),
)
HASHED_FILES = ("lid_eval.py", "lid_eval_analysis.py", "lid_eval_cli.py", "lesson_randomization.py")


def analysis_code_manifest(*, spec_path: Path | None = SPEC_PATH, thresholds_path: Path | None = LE.THRESHOLDS_PATH,
                           ) -> list[tuple[str, str]]:
    """(name, SHA-256) of every hashed input: the analysis modules, the CLI, P5's estimator module (CAUS-2), the frozen
    spec and thresholds files, and the source of the functions used from `core.gate` and `core.lid_telemetry` (plus
    simlib's token pattern)."""
    items = []
    for name in HASHED_FILES:
        p = CORE_DIR / name
        items.append((f"core/{name}", hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else "<missing>"))
    for label, p in (("protocol/analysis_spec.json", spec_path), ("protocol/lid_thresholds.json", thresholds_path)):
        items.append((label, hashlib.sha256(Path(p).read_bytes()).hexdigest() if p and Path(p).is_file() else "<missing>"))
    for mod, names in DEPENDENCIES:
        for n in names:
            items.append((f"{mod.__name__}.{n}", hashlib.sha256(inspect.getsource(getattr(mod, n)).encode()).hexdigest()))
    items.append(("core.lid_telemetry._TOK_RE", hashlib.sha256(LT._TOK_RE.pattern.encode()).hexdigest()))
    return items


def analysis_code_sha256(*, spec_path: Path | None = SPEC_PATH, thresholds_path: Path | None = LE.THRESHOLDS_PATH) -> str:
    """SHA-256 over `analysis_code_manifest` (recorded in the pre-registration before the confirmatory panel opens)."""
    body = "".join(f"{n}\0{h}\n" for n, h in analysis_code_manifest(spec_path=spec_path, thresholds_path=thresholds_path))
    return hashlib.sha256(body.encode()).hexdigest()


def write_freeze(path: Path = FREEZE_PATH, *, spec_path: Path = SPEC_PATH, thresholds_path: Path = LE.THRESHOLDS_PATH,
                 note: str = "") -> dict[str, Any]:
    """Record the analysis-code hash once, when the code is frozen; an existing freeze record is never overwritten
    (a post-freeze change is a deviation with its own record)."""
    p = Path(path)
    if p.exists():
        raise FileExistsError(f"{p} exists: a freeze record is written once (record a deviation instead)")
    payload = {"schema": FREEZE_SCHEMA, "created": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
               "analysis_code_sha256": analysis_code_sha256(spec_path=spec_path, thresholds_path=thresholds_path),
               "manifest": dict(analysis_code_manifest(spec_path=spec_path, thresholds_path=thresholds_path)), "note": note}
    with p.open("x", encoding="utf-8") as fh:
        fh.write(json.dumps(payload, indent=1, sort_keys=True) + "\n")
    return payload


# --------------------------------------------------------------------------------------------------
# Checkpoint report (feasibility only; no arm contrasts)
# --------------------------------------------------------------------------------------------------


def stream_task_costs(stream_dirs: Sequence[Path]) -> dict[str, Any]:
    """Cost per staged stream task (`blocks/*/staging/<task>.json` `cost_usd`; capped-attempt audit copies skipped)."""
    out = {}
    for d in stream_dirs:
        costs = []
        for p in sorted(Path(d).glob("blocks/*/staging/*.json")):
            if ".capped-" in p.name:
                continue
            try:
                c = _float(json.loads(p.read_text(encoding="utf-8")).get("cost_usd"))
            except (OSError, ValueError):
                continue
            if c is not None:
                costs.append(c)
        out[str(d)] = {"tasks": len(costs), "mean_cost_usd": fmean(costs), "max_cost_usd": max(costs) if costs else None}
    return out


def applicable_runs(runs: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """Criterion 3's applicable runs: completed runs of arms with programs on (`programs: true`, not `stock`) on DEV
    single-fault or pilot-panel tasks (every pool task is a Gson Maven task)."""
    return [r for r in runs if r.get("completed") and r.get("programs") is True and not r.get("stock")
            and ((r["split"] == "DEV" and not LE.is_composite(r.get("kind")) and r.get("family") == "fault")
                 or (r["split"] == "PROSPECTIVE" and r.get("panel") == "pilot"))]


def observed_design(runs: Sequence[Mapping[str, Any]], calls: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Variance and call parameters the power simulation needs, from the pilot and Stage A DEV runs: single-fault pass
    rate and share of replicate pairs both passing (per task x arm), sub-calls dispatched per applicable run, the
    per-sub-call accuracy (correct / dispatched) and its task ICC (one-way ANOVA)."""
    singles = [r for r in runs if r.get("completed") and r.get("full") is not None and not LE.is_composite(r.get("kind"))
               and r.get("family") == "fault"]
    cells: dict[tuple[str, str], list[float]] = {}
    for r in singles:
        cells.setdefault((r["task_id"], r["arm"]), []).append(1.0 if r["full"] else 0.0)
    pairs = [(a, b) for v in cells.values() for a, b in itertools.combinations(v, 2)]
    app = applicable_runs(runs)
    app_keys = {r["key"] for r in app}
    app_calls = [c for c in calls if c["run_key"] in app_keys]
    by_task: dict[str, list[float]] = {}
    for c in app_calls:
        if c.get("correct") is not None:
            by_task.setdefault(c["task_id"], []).append(1.0 if c["correct"] else 0.0)
    icc = icc_oneway(list(by_task.values()))
    acc = accuracy_of(app_calls)
    return {"single_pass_mean": fmean(v for vs in cells.values() for v in vs), "pairs": len(pairs),
            "pairs_both_pass": fmean(a * b for a, b in pairs), "pairs_agree": fmean(1.0 if a == b else 0.0 for a, b in pairs),
            "applicable_runs": len(app), "subcalls_per_applicable_run": (len(app_calls) / len(app)) if app else None,
            "call_accuracy": _acc(acc), "call_icc": icc.get("icc"), "determinable_subcalls": acc[1]}


def checkpoint(eval_dirs: Sequence[Path], out_dir: Path, *, spec_path: Path | None = None, stream_dirs: Sequence[Path] = (),
               design: Mapping[str, Any] | None = None, sims: int = 200, development_evidence: bool = False,
               runs: Sequence[Mapping[str, Any]] | None = None) -> dict[str, Any]:
    """The $100 checkpoint section (`evoh lid-eval checkpoint`): the five go criteria computed from the data, costs,
    ICC, program-call and answer rates, and power recomputed with the observed variance and call parameters. No arm
    contrast is computed here. With `development_evidence`, the pilot analysis goes to a separate, labelled directory."""
    spec = load_spec(spec_path)
    cp = spec["checkpoint"]
    all_runs = list(runs) if runs is not None else LE.load_eval_dirs(eval_dirs)
    records = [json.loads((Path(d) / "eval.json").read_text(encoding="utf-8")) for d in eval_dirs if (Path(d) / "eval.json").is_file()]
    blind = [r for r in all_runs if r.get("purpose") == "confirmatory" or r["split"] == "HOLDOUT"
             or (r["split"] == "PROSPECTIVE" and r.get("panel") == "confirmatory") or (r["split"] == "DEV" and LE.is_composite(r.get("kind")))]
    selected, _dropped = select_runs(all_runs, confirmatory=False, spec=spec)
    # 1. runner properties (what the data can show; E1-E6 themselves are test-backed in tests/test_frozen_eval.py)
    states_ok = all(all((v or {}).get("verified") is not False for v in (rec.get("state_versions") or {}).values()) for rec in records)
    c1 = {"evaluation_records": len(records), "all_complete": all(rec.get("status") == "complete" for rec in records) if records else None,
          "state_versions_verified": states_ok, "learning_eligible_rows": sum(1 for r in all_runs if r.get("learning_eligible")),
          "blinded_rows_present": len(blind)}
    c1["holds"] = bool(records) and c1["all_complete"] and states_ok and not c1["learning_eligible_rows"] and not blind
    # 2. LID-1
    try:
        prefix, measures, cal = LE.fit_lid_inputs(selected, iters=min(spec["bootstrap_iters"], 1000), perms=min(spec["permutations"], 1999),
                                                  equalize_arms=spec["lid_arms"])
        aucs = {rep: v.get("auc") for rep, v in cal["representations"].items()}
        c2 = {"prefix": prefix, "auc": aucs, "primary_representation": cal["primary_representation"],
              "holds": any((a or 0) >= cp["min_lid1_auc"] for rep, a in aucs.items() if rep in LE.PRIMARY_CANDIDATES)}
    except ValueError as e:
        measures, c2 = [], {"holds": False, "reason": str(e)}
    # 3. programs and LID-2 power
    calls = LE.subcall_rows(selected)
    app = applicable_runs(selected)
    obs = observed_design(selected, calls)
    share = (sum(1 for r in app if r.get("program_calls")) / len(app)) if app else None
    power = _checkpoint_power(obs, design, sims=sims, seed=int(spec["seed"]))
    c3 = {"applicable_runs": len(app), "program_call_share": share, "determinable_subcalls": obs["determinable_subcalls"],
          "lid2_power_holm_stage2": power.get("lid2_power"), "observed": obs,
          "holds": bool(share is not None and share >= cp["min_program_call_share"] and obs["determinable_subcalls"] >= cp["min_checked_subcalls"]
                        and (power.get("lid2_power") or 0) >= cp["min_lid2_power"])}
    # 4. stream cost
    costs = stream_task_costs(stream_dirs)
    means = [v["mean_cost_usd"] for v in costs.values() if v["mean_cost_usd"] is not None]
    c4 = {"streams": costs, "holds": bool(means) and max(means) <= cp["max_stream_task_cost_usd"]}
    # 5. infrastructure failures
    dispatched = [r for r in all_runs if r.get("status") in ("completed", "infra_error")]
    infra = sum(1 for r in dispatched if r.get("status") == "infra_error")
    c5 = {"dispatched": len(dispatched), "infra_errors": infra, "share": (infra / len(dispatched)) if dispatched else None}
    c5["holds"] = c5["share"] is not None and c5["share"] < cp["max_infra_failure_share"]
    cost_by = Counter()
    for r in all_runs:
        c = _float(r.get("cost_usd"))
        if c is not None:
            cost_by[(r.get("eval_id"), r["arm"])] += c
    info = task_info(selected)
    data = Data(spec=spec, rep=c2.get("primary_representation") or spec["primary_representation_fallback"], panel="pilot",
                runs=selected, measures={m["key"]: m for m in measures}, calls=calls, info=info, cluster=task_clusters(info))
    result = {"schema": CHECKPOINT_SCHEMA, "created": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
              "criteria": {"1_runner": c1, "2_lid1": c2, "3_programs": c3, "4_stream_cost": c4, "5_infra": c5},
              "go": all(c["holds"] for c in (c1, c2, c3, c4, c5)),
              "costs_usd": {f"{e}|{a}": round(v, 4) for (e, a), v in sorted(cost_by.items(), key=lambda kv: str(kv[0]))},
              "costs_total_usd": round(sum(cost_by.values()), 4), "icc": est_icc(data)["per_arm"],
              "program_rates": program_rates(data, selected), "recomputed_power": power,
              "note": "feasibility and variance only; no arm contrast or effect estimate is computed here"}
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "checkpoint.json").write_text(json.dumps(_jsonable(result), indent=1, sort_keys=True) + "\n", encoding="utf-8")
    (out / "checkpoint.md").write_text(render_checkpoint(result), encoding="utf-8")
    if development_evidence:
        dev = out / "development_evidence"
        analyze([], [], dev, confirmatory=False, spec_path=spec_path, runs=all_runs, bayes=False)
        (dev / "README.md").write_text("# DEVELOPMENT EVIDENCE: pilot effect estimates\n\nNot part of the checkpoint decision; "
                                       "the go criteria use feasibility and variance only. Never merged into confirmatory "
                                       "evidence.\n", encoding="utf-8")
    return result


def _checkpoint_power(obs: Mapping[str, Any], design: Mapping[str, Any] | None, *, sims: int, seed: int) -> dict[str, Any]:
    a = json.loads(json.dumps(POWER_ASSUMPTIONS))
    if design:
        a = _merge(a, {"design": dict(design)})
    if obs.get("single_pass_mean") and obs.get("pairs_both_pass") is not None and obs["pairs"] >= 5:
        mean, both = float(obs["single_pass_mean"]), float(obs["pairs_both_pass"])
        if 0 < mean < 1 and mean * mean < both < mean:
            a["singles_target"] = {"mean": mean, "two_of_two": both}
    if obs.get("subcalls_per_applicable_run"):
        a["calls_per_run"] = float(obs["subcalls_per_applicable_run"])
    if obs.get("call_accuracy") and 0 < obs["call_accuracy"] < 1:
        a["call_accuracy"] = float(obs["call_accuracy"])
    if obs.get("call_icc") is not None:
        a["call_icc"] = max(0.01, float(obs["call_icc"]))
    res = _power_core(a, sims=sims, seed=seed, n_singles=int(a["design"]["pool_singles"]), only={"RET-1", "CG-1", "LID-2"})
    lid2 = res["results"].get("LID-2") or {}
    return {"assumptions": {k: a[k] for k in ("singles_target", "calls_per_run", "call_accuracy", "call_icc")},
            "design": a["design"], "summary": res["summary"],
            "lid2_power": lid2.get("tost_power_margin_0.10_holm_worst_stage2")}


def render_checkpoint(result: Mapping[str, Any]) -> str:
    c = result["criteria"]
    lines = ["## Checkpoint ($100): go criteria (feasibility only)", "",
             f"**Go:** {result['go']}", "", "| criterion | value | holds |", "|---|---|---|",
             f"| 1. runner properties | records {c['1_runner']['evaluation_records']}, complete {c['1_runner']['all_complete']}, "
             f"state versions verified {c['1_runner']['state_versions_verified']}, blinded rows {c['1_runner']['blinded_rows_present']} | {c['1_runner']['holds']} |",
             f"| 2. LID-1 AUC >= 0.6 (prefix representations) | {json.dumps(_jsonable(c['2_lid1'].get('auc')))} | {c['2_lid1']['holds']} |",
             f"| 3. programs called in >= 30% of applicable runs, >= 30 checked sub-calls, LID-2 power >= 0.8 | share {_fmt(c['3_programs']['program_call_share'])}, "
             f"sub-calls {c['3_programs']['determinable_subcalls']}, power {_fmt(c['3_programs']['lid2_power_holm_stage2'])} | {c['3_programs']['holds']} |",
             f"| 4. stream task cost <= $6 | {json.dumps(_jsonable({k: v['mean_cost_usd'] for k, v in c['4_stream_cost']['streams'].items()}))} | {c['4_stream_cost']['holds']} |",
             f"| 5. infrastructure failures < 5% | {_fmt(c['5_infra']['share'])} ({c['5_infra']['infra_errors']}/{c['5_infra']['dispatched']}) | {c['5_infra']['holds']} |",
             "", f"- total cost: ${result['costs_total_usd']}",
             f"- recomputed power (observed variance and call parameters): {json.dumps(_jsonable(result['recomputed_power']['summary']))}",
             f"- ICC per arm: {json.dumps(_jsonable(result['icc']))}",
             f"- program-call and answer rates: {json.dumps(_jsonable(result['program_rates']))}",
             "", f"_{result['note']}._", ""]
    return "\n".join(lines)


# --------------------------------------------------------------------------------------------------
# Power simulation (replaces the README's rough numbers; recomputed at the checkpoint)
# --------------------------------------------------------------------------------------------------


POWER_ASSUMPTIONS: dict[str, Any] = {
    "design": {"pool_singles": 50, "pool_singles_grid": [40, 50, 60], "pilot_share": 0.25,
               "pairs": 14, "triples": 4, "dev_composites": 10, "holdout": 12, "dev_reference_tasks": 40,
               "replicates": 3, "dev_replicates_treatment": 4, "dev_replicates_control": 2, "arms": 8,
               "composition": ("confirmatory pairs first, then triples, from the confirmatory singles; each primitive in at "
                               "most one composite; a composite and its constituents form one cluster (P2, P1 lineage)")},
    "recorded": {"dev_stock_pass": 0.83, "holdout_pass": 0.625, "fault_tasks_two_of_two": [45, 55],
                 "replicate_agreement_pairs": [18, 21],
                 "dev_fault_calibration": {"tasks": 40, "runs": 80, "passes": 70, "two_of_two": 34, "agree": 38},
                 "prefix_similarity": {"sd_task_means_r2": 0.044, "within_task_sd": 0.038, "id_minus_ood": 0.046,
                                       "source": "recorded P-track DEV, calibration epoch, stock arm, prefix_surface, k = 19"},
                 "sources": ["work/evoh-b/lid-eval/README.md (Gaps, item 6)",
                             "work/evoh-p-track/studies/calibration-fault (DEV fault tasks only, stock, 2 replicates)",
                             "work/evoh-p-track/studies/experience stock arm (18 of 21 replicate pairs agree)",
                             "work/evoh-b/lid-eval/protocol/lid1_recorded_dev.json"]},
    "singles_target": {"mean": 0.875, "two_of_two": 0.85,
                       "why": ("fresh single faults come from the fault-injection population: DEV fault calibration "
                               "(70/80 passes, 34/40 tasks 2 of 2, implied agreement 0.95 = observed 38/40)")},
    "task_x_arm_share": 0.15,
    "gamma0": 0.25,
    "calls_per_run": 4.0,
    "call_accuracy": 0.85,
    "call_icc": 0.10,
    "lid3a": {"margin": 0.10, "rho_neighbours": 0.3},
    "cond1": {"margin": 0.023, "between_task_sd": 0.035, "within_task_sd": 0.038},
    "lid3b": {"sigma_drop": 0.25, "locality_effect": 0.10, "a_between_sd": 0.035, "a_within_sd": 0.038},
    "alpha": 0.05,
    "power": 0.8,
    "stage_sizes": {"stage2": 3, "stage3": 4, "secondary": len(SECONDARY_FAMILY)},
}
POWER_SENSITIVITY: dict[str, dict[str, Any]] = {
    "low_icc_replicate_agreement_18_of_21": {"singles_target": {"mean": 0.875, "two_of_two": 0.875 - (1 - 18 / 21) / 2}},
    "task_x_arm_share_0.30": {"task_x_arm_share": 0.30},
    "gamma0_0.40": {"gamma0": 0.40},
    "call_icc_0.20": {"call_icc": 0.20},
    "calls_per_run_2": {"calls_per_run": 2.0},
}

_ZGRID = [(-8.0 + 16.0 * i / 800) for i in range(801)]
_ZW = [math.exp(-z * z / 2) for z in _ZGRID]
_ZW = [w / sum(_ZW) for w in _ZW]


def logitnormal_moments(m: float, s: float) -> tuple[float, float]:
    e1 = e2 = 0.0
    for z, w in zip(_ZGRID, _ZW):
        p = _expit(m + s * z)
        e1 += w * p
        e2 += w * p * p
    return e1, e2


def fit_logitnormal(mean: float, second: float | None = None, *, s: float | None = None) -> tuple[float, float]:
    """(m, s) of a logit-normal with E[p] = mean and E[p^2] = second (or a fixed s)."""
    def m_for(sd: float) -> float:
        lo, hi = -80.0, 80.0
        for _ in range(90):
            mid = (lo + hi) / 2
            if logitnormal_moments(mid, sd)[0] < mean:
                lo = mid
            else:
                hi = mid
        return (lo + hi) / 2
    if s is not None:
        return m_for(s), s
    lo, hi = 1e-3, 30.0
    for _ in range(60):
        mid = (lo + hi) / 2
        if logitnormal_moments(m_for(mid), mid)[1] < second:  # type: ignore[operator]
            lo = mid
        else:
            hi = mid
    sd = (lo + hi) / 2
    return m_for(sd), sd


def _binom_mean(rng: random.Random, p: float, n: int) -> float:
    return sum(1 for _ in range(n) if rng.random() < p) / n


def _interp_mde(points: Sequence[tuple[float, float]], target: float) -> float | None:
    """Smallest effect with power >= target, linearly interpolated over (effect, power) points sorted by effect."""
    pts = sorted(points)
    for (e0, p0), (e1, p1) in zip(pts, pts[1:]):
        if p0 < target <= p1:
            return e0 + (e1 - e0) * (target - p0) / (p1 - p0) if p1 > p0 else e1
    if pts and pts[0][1] >= target:
        return pts[0][0]
    return None


def _merge(base: Mapping[str, Any], over: Mapping[str, Any]) -> dict[str, Any]:
    out = json.loads(json.dumps(base))
    for k, v in over.items():
        out[k] = _merge(out[k], v) if isinstance(v, Mapping) and isinstance(out.get(k), Mapping) else v
    return out


def panel_structure(pool_singles: int, *, pilot_share: float, pairs: int, triples: int) -> dict[str, Any]:
    """The confirmatory panel P2 builds from `pool_singles` fresh single faults: pilot = round(share x singles) (as
    `heldout_pool.panel_assignment`), then disjoint pairs, then disjoint triples from the remaining confirmatory
    singles; free singles are singleton clusters, each composite with its constituents is one cluster."""
    n_conf = pool_singles - round(pilot_share * pool_singles)
    p2 = min(pairs, n_conf // 2)
    t3 = min(triples, (n_conf - 2 * p2) // 3)
    free = n_conf - 2 * p2 - 3 * t3
    return {"pool_singles": pool_singles, "confirmatory_singles": n_conf, "pairs": p2, "triples": t3, "free_singles": free,
            "tasks": n_conf + p2 + t3, "clusters": free + p2 + t3}


def _alphas(a: Mapping[str, Any]) -> dict[str, float]:
    al, st = float(a["alpha"]), a["stage_sizes"]
    return {"nominal": al, "holm_worst_stage2": al / st["stage2"], "holm_worst_stage3": al / st["stage3"],
            "holm_worst_secondary": al / st["secondary"]}


def _fit_singles(a: Mapping[str, Any]) -> tuple[float, float]:
    tgt = a["singles_target"]
    return fit_logitnormal(float(tgt["mean"]), float(tgt["two_of_two"]))


def power_simulation(*, sims: int = 300, seed: int = LE.DEFAULT_SEED, assumptions: Mapping[str, Any] | None = None,
                     sensitivity: bool = True) -> dict[str, Any]:
    """Monte Carlo power of the confirmatory design (preregistration §9) for each pool size in the grid, plus a
    sensitivity block at the middle pool size (half the simulations).

    Task model: run outcome ~ Bernoulli(expit(m + z_task + u_task,arm + effect)), z ~ N(0, s_t^2), u ~ N(0, s_i^2),
    s_t^2 + s_i^2 = s^2 fitted to the recorded DEV fault calibration; composites INHERIT their constituents' z and u:
    p_AB = prod(p_constituent) x (1 - gamma). Units are clusters (composite + constituents)."""
    a = json.loads(json.dumps(assumptions or POWER_ASSUMPTIONS))
    grid = list(a["design"].get("pool_singles_grid") or [a["design"]["pool_singles"]])
    out: dict[str, Any] = {"schema": POWER_SCHEMA, "created": _dt.date.today().isoformat(), "seed": seed, "sims": sims,
                           "assumptions": a, "alphas": _alphas(a), "by_pool_size": {}}
    for n in grid:
        out["by_pool_size"][str(n)] = _power_core(a, sims=sims, seed=seed, n_singles=int(n))
    mid = int(a["design"]["pool_singles"])
    out["fitted"] = out["by_pool_size"].get(str(mid), next(iter(out["by_pool_size"].values())))["fitted"]
    out["summary"] = {str(n): r["summary"] for n, r in out["by_pool_size"].items()}
    if sensitivity:
        out["sensitivity"] = {}
        for name, over in POWER_SENSITIVITY.items():
            res = _power_core(_merge(a, over), sims=max(20, sims // 2), seed=seed, n_singles=mid, only=_sensitivity_targets(over))
            out["sensitivity"][name] = {"override": over, "summary": res["summary"], "fitted_singles": res["fitted"]["singles"]}
    return out


def _sensitivity_targets(over: Mapping[str, Any]) -> set[str]:
    if "call_icc" in over or "calls_per_run" in over:
        return {"LID-2", "LID-3b"}
    if "gamma0" in over:
        return {"CG-1"}
    return {"RET-1", "CG-1", "LID-3a"}


def _power_core(a: Mapping[str, Any], *, sims: int, seed: int, n_singles: int, only: set[str] | None = None) -> dict[str, Any]:
    d, rec = a["design"], a["recorded"]
    m1, s_tot = _fit_singles(a)
    m_hold, _ = fit_logitnormal(rec["holdout_pass"], s=s_tot)
    share = float(a["task_x_arm_share"])
    s_task, s_int = s_tot * math.sqrt(1 - share), s_tot * math.sqrt(share)
    e1, e2 = logitnormal_moments(m1, s_tot)
    panel = panel_structure(n_singles, pilot_share=float(d["pilot_share"]), pairs=int(d["pairs"]), triples=int(d["triples"]))
    fitted = {"singles": {"m": m1, "s": s_tot, "s_task": s_task, "s_task_x_arm": s_int, "mean": e1, "p_two_of_two": e2,
                          "implied_replicate_agreement": 1 - 2 * (e1 - e2),
                          "probability_scale_icc": (e2 - e1 * e1) / (e1 * (1 - e1))},
              "holdout": {"m": m_hold, "s": s_tot, "mean": logitnormal_moments(m_hold, s_tot)[0]}}
    alphas = _alphas(a)
    ctx = {"a": a, "m1": m1, "m_hold": m_hold, "s_task": s_task, "s_int": s_int, "panel": panel, "alphas": alphas,
           "r": int(d["replicates"]), "seed": seed, "sims": sims, "n": n_singles}
    want = only or {"RET-1", "CG-1", "LID-2", "LID-3a", "C1-NI", "LID-3b"}
    res: dict[str, Any] = {}
    summary: dict[str, Any] = {}
    if "RET-1" in want:
        res["RET-1"] = _power_ret1(ctx)
        summary["RET-1 MDE (nominal / secondary Holm worst)"] = [res["RET-1"]["mde_nominal"], res["RET-1"]["mde_holm_worst_secondary"]]
        if only is None:
            res["RET-1:HOLDOUT"] = _power_ret1(ctx, holdout=True)
            summary["RET-1 HOLDOUT-only MDE (nominal)"] = res["RET-1:HOLDOUT"]["mde_nominal"]
    if "CG-1" in want:
        res["CG-1"] = _power_cg1(ctx)
        summary["CG-1 relative-gap MDE (nominal / stage-3 Holm worst)"] = [res["CG-1"]["mde_nominal"], res["CG-1"]["mde_holm_worst_stage3"]]
    if "LID-2" in want:
        res["LID-2"] = _power_lid2(ctx)
        summary["LID-2 power at margin 0.10 (nominal / stage-2 Holm worst)"] = [res["LID-2"]["tost_power_margin_0.10_nominal"],
                                                                               res["LID-2"]["tost_power_margin_0.10_holm_worst_stage2"]]
        summary["LID-2 margin with 80% power (stage-2 Holm worst)"] = res["LID-2"]["equivalence_margin_80_holm_worst_stage2"]
    if "LID-3a" in want:
        res["LID-3a"] = _power_lid3a(ctx)
        summary["LID-3a level: power at margin 0.10 (stage-2 Holm worst)"] = res["LID-3a"]["power_at_margin_holm_worst_stage2"]
        summary["LID-3a level: margin with 80% power (stage-2 Holm worst)"] = res["LID-3a"]["margin_80_holm_worst_stage2"]
    if "C1-NI" in want:
        res["C1-NI"] = _power_cond1(ctx)
        summary["C1-NI power at the declared margin (stage-2 Holm worst)"] = res["C1-NI"]["power_at_margin_holm_worst_stage2"]
        summary["C1-NI margin with 80% power (stage-2 Holm worst)"] = res["C1-NI"]["margin_80_holm_worst_stage2"]
    if "LID-3b" in want:
        res["LID-3b"] = _power_lid3b(ctx)
        summary["LID-3b MDE true partial r, both terms (nominal / stage-3 Holm worst)"] = [res["LID-3b"]["mde_nominal"],
                                                                                          res["LID-3b"]["mde_holm_worst_stage3"]]
    if {"LID-2", "LID-3a", "C1-NI"} <= set(res):
        p2 = (res["LID-2"]["tost_power_margin_0.10_holm_worst_stage2"] or 0) * (res["LID-3a"]["power_at_margin_holm_worst_stage2"] or 0) \
            * (res["C1-NI"]["power_at_margin_holm_worst_stage2"] or 0)
        summary["P(stage-3 gate opens) if every stage-2 effect is as assumed (independence approximation)"] = round(p2, 4)
    return {"panel": panel, "fitted": fitted, "results": res, "summary": summary}


def _cluster_layout(panel: Mapping[str, Any]) -> list[list[int]]:
    """Constituent index lists per cluster: [i] free singles, [i, j] pair clusters, [i, j, k] triple clusters."""
    out, i = [], 0
    for size, count in ((2, panel["pairs"]), (3, panel["triples"]), (1, panel["free_singles"])):
        for _ in range(count):
            out.append(list(range(i, i + size)))
            i += size
    return out


def _power_ret1(ctx: Mapping[str, Any], *, holdout: bool = False) -> dict[str, Any]:
    a, alphas, r = ctx["a"], ctx["alphas"], ctx["r"]
    layout = [[i] for i in range(a["design"]["holdout"])] if holdout else _cluster_layout(ctx["panel"])
    mm = ctx["m_hold"] if holdout else ctx["m1"]
    gamma = float(a["gamma0"])
    sims = max(20, ctx["sims"] // 2) if holdout else ctx["sims"]
    rows = []
    for shift in (0.0, 0.5, 1.0, 1.5, 2.0, 3.0, 4.0, 5.0, 6.0, 8.0, 10.0, 14.0):
        rng = random.Random(f"{ctx['seed']}|ret1|{holdout}|{ctx['n']}|{shift}")
        ps_, eff = [], []
        for _ in range(sims):
            vals, true = [], []
            for cl in layout:
                z = [rng.gauss(0, ctx["s_task"]) for _ in cl]
                pb = [_expit(mm + zz + rng.gauss(0, ctx["s_int"])) for zz in z]
                pt = [_expit(mm + zz + rng.gauss(0, ctx["s_int"]) + shift) for zz in z]
                tasks = [(pb[i], pt[i]) for i in range(len(cl))]
                if len(cl) > 1:
                    tasks.append((math.prod(pb) * (1 - gamma), math.prod(pt) * (1 - gamma)))
                vals.append(statistics.fmean(_binom_mean(rng, t, r) - _binom_mean(rng, b, r) for b, t in tasks))
                true.append(statistics.fmean(t - b for b, t in tasks))
            ps_.append(sign_flip(vals)["p_greater"])
            eff.append(statistics.fmean(true))
        rows.append({"logit_shift": shift, "mean_effect": statistics.fmean(eff),
                     **{f"power_{k}": sum(1 for p in ps_ if p <= al + 1e-12) / sims for k, al in alphas.items()}})
    return {"test": "exact sign-flip over clusters, one-sided", "clusters": len(layout),
            "effect": "mean per-cluster difference in full-pass probability (champion - h0p)",
            "grid": [{k: _r(v) for k, v in row.items()} for row in rows],
            **{f"mde_{k}": _r(_interp_mde([(row["mean_effect"], row[f"power_{k}"]) for row in rows], a["power"])) for k in alphas}}


def _power_cg1(ctx: Mapping[str, Any]) -> dict[str, Any]:
    """Relative gap: Delta gamma = gamma(h0) - gamma(h0p) by the ratio estimator over composites with positive products
    in both arms; arm-swap randomization test (199 swaps per simulated data set)."""
    a, alphas, r, panel = ctx["a"], ctx["alphas"], ctx["r"], ctx["panel"]
    d = a["design"]
    g0 = float(a["gamma0"])
    comps = [(2, r, r)] * panel["pairs"] + [(3, r, r)] * panel["triples"] + \
            [(2, int(d["dev_replicates_control"]), int(d["dev_replicates_treatment"]))] * int(d["dev_composites"])
    rows = []
    for dg in (0.0, 0.05, 0.1, 0.15, 0.2, 0.25):
        if dg > g0 + 1e-9:
            continue
        rng = random.Random(f"{ctx['seed']}|cg1|{ctx['n']}|{dg}")
        ps_, eff = [], []
        for _ in range(ctx["sims"]):
            data_rows, true_c, true_t = [], [], []
            for n, rc, rt in comps:
                z = [rng.gauss(0, ctx["s_task"]) for _ in range(n)]
                arms = []
                for gamma, rr in ((g0, rc), (g0 - dg, rt)):
                    pc = [_expit(ctx["m1"] + zz + rng.gauss(0, ctx["s_int"])) for zz in z]
                    prod = math.prod(pc)
                    arms.append((_binom_mean(rng, prod * (1 - gamma), r), math.prod(_binom_mean(rng, p, rr) for p in pc), prod, gamma))
                if arms[0][1] > 0 and arms[1][1] > 0:
                    data_rows.append(((arms[0][0], arms[0][1]), (arms[1][0], arms[1][1])))
                true_c.append(arms[0][2] * arms[0][3])
                true_t.append(arms[1][2] * arms[1][3])
            if len(data_rows) < 2:
                ps_.append(1.0)
                continue

            def delta(rows_: Sequence[tuple[tuple[float, float], tuple[float, float]]]) -> float | None:
                x, y = _relative_gap([v[0] for v in rows_]), _relative_gap([v[1] for v in rows_])
                return None if x is None or y is None else x - y

            est = delta(data_rows)
            hits = 0
            for _ in range(199):
                sw = [(v[1], v[0]) if rng.random() < 0.5 else v for v in data_rows]
                dd = delta(sw)
                hits += dd is not None and est is not None and dd >= est - 1e-12
            ps_.append((1 + hits) / 200)
            eff.append(dg)
        rows.append({"delta_gamma": dg, **{f"power_{k}": sum(1 for p in ps_ if p <= al + 1e-12) / ctx["sims"] for k, al in alphas.items()}})
    return {"test": "arm-swap randomization over composite clusters (199 swaps), one-sided", "composites": len(comps),
            "gamma0": g0, "effect": "narrowing of the relative gap gamma",
            "grid": [{k: _r(v) for k, v in row.items()} for row in rows],
            **{f"mde_{k}": _r(_interp_mde([(row["delta_gamma"], row[f"power_{k}"]) for row in rows], a["power"])) for k in alphas}}


def _poisson(rng: random.Random, lam: float) -> int:
    lim, k, p = math.exp(-lam), 0, 1.0
    while True:
        p *= rng.random()
        if p <= lim:
            return k
        k += 1


def _power_lid2(ctx: Mapping[str, Any]) -> dict[str, Any]:
    """TOST of held-out minus DEV per-sub-call accuracy, cluster-robust (delta-method) SE in place of the bootstrap;
    composites inherit their constituents' accuracy latents (mean)."""
    a, alphas, panel = ctx["a"], ctx["alphas"], ctx["panel"]
    d = a["design"]
    acc, icc, lam = float(a["call_accuracy"]), float(a["call_icc"]), float(a["calls_per_run"])
    mc, sc = fit_logitnormal(acc, acc * acc + icc * acc * (1 - acc))
    nd = statistics.NormalDist()
    layout = _cluster_layout(panel)

    def ratio_var(ys: Sequence[float], ns: Sequence[float]) -> tuple[float, float] | None:
        if len(ns) < 2 or not sum(ns):
            return None
        R = sum(ys) / sum(ns)
        return R, len(ns) / (len(ns) - 1) * sum((y - R * n) ** 2 for y, n in zip(ys, ns)) / sum(ns) ** 2

    def calls(rng: random.Random, p: float, reps: int) -> tuple[int, int]:
        n = sum(_poisson(rng, lam) for _ in range(reps))
        return sum(1 for _ in range(n) if rng.random() < p), n

    out_rows = []
    for shift in (0.0, -0.3, -0.6):
        rng = random.Random(f"{ctx['seed']}|lid2|{ctx['n']}|{shift}")
        draws = []
        for _ in range(ctx["sims"]):
            dy, dn = [], []
            for _t in range(int(d["dev_reference_tasks"])):
                y, n = calls(rng, _expit(mc + rng.gauss(0, sc)), int(d["dev_replicates_treatment"]))
                if n:
                    dy.append(y)
                    dn.append(n)
            hy, hn = [], []
            for cl in layout:
                w = [rng.gauss(0, sc) for _ in cl]
                ps = [_expit(mc + x + shift) for x in w] + ([_expit(mc + statistics.fmean(w) + shift)] if len(cl) > 1 else [])
                ys = ns = 0
                for p in ps:
                    y, n = calls(rng, p, ctx["r"])
                    ys, ns = ys + y, ns + n
                if ns:
                    hy.append(ys)
                    hn.append(ns)
            dv, hv = ratio_var(dy, dn), ratio_var(hy, hn)
            if dv and hv:
                draws.append((hv[0] - dv[0], math.sqrt(dv[1] + hv[1])))
        row: dict[str, Any] = {"logit_shift": shift, "true_difference": logitnormal_moments(mc + shift, sc)[0] - acc,
                               "mean_se": statistics.fmean(s for _, s in draws)}
        for k, al in alphas.items():
            z = nd.inv_cdf(1 - al)
            row[f"tost_power_margin_0.10_{k}"] = sum(1 for e, s in draws if e - z * s > -0.10 and e + z * s < 0.10) / len(draws)
            row[f"equivalence_margin_80_{k}"] = quantile(sorted(abs(e) + z * s for e, s in draws), a["power"])
        out_rows.append({k: _r(v) for k, v in row.items()})
    null = out_rows[0]
    return {"test": "TOST, cluster-robust SE (delta method) in place of the cluster bootstrap", "dev_tasks": d["dev_reference_tasks"],
            "dev_replicates": d["dev_replicates_treatment"], "heldout_clusters": len(layout), "calls_per_run": lam,
            "accuracy_correct_over_dispatched": acc, "call_icc": icc, "grid": out_rows,
            **{f"tost_power_margin_0.10_{k}": null[f"tost_power_margin_0.10_{k}"] for k in alphas},
            **{f"equivalence_margin_80_{k}": null[f"equivalence_margin_80_{k}"] for k in alphas}}


def _power_lid3a(ctx: Mapping[str, Any]) -> dict[str, Any]:
    """Level test on held-out single faults in h0p: per cluster, drop = mean over its single faults of (neighbour
    full-pass rate - full pass), neighbours being 3 DEV runs whose latent correlates rho with the task's; true mean drop
    0 (held-out singles from the DEV distribution). Exact sign-flip on (margin - drop)."""
    a, alphas, r = ctx["a"], ctx["alphas"], ctx["r"]
    rho = float(a["lid3a"]["rho_neighbours"])
    layout = _cluster_layout(ctx["panel"])
    rng = random.Random(f"{ctx['seed']}|lid3a|{ctx['n']}")
    drops = []
    for _ in range(ctx["sims"]):
        vals = []
        for cl in layout:
            per = []
            for _i in cl:
                z = rng.gauss(0, ctx["s_task"])
                p = _expit(ctx["m1"] + z + rng.gauss(0, ctx["s_int"]))
                nf = statistics.fmean(statistics.fmean(1.0 if rng.random() < _expit(ctx["m1"] + rho * z + math.sqrt(1 - rho * rho) * rng.gauss(0, ctx["s_task"])) else 0.0
                                                       for _ in range(3)) for _ in range(r))
                per.append(nf - _binom_mean(rng, p, r))
            vals.append(statistics.fmean(per))
        drops.append(vals)
    m = float(a["lid3a"]["margin"])
    out: dict[str, Any] = {"test": "exact sign-flip on (margin - drop) over clusters, one-sided", "clusters": len(layout),
                           "true_mean_drop": 0.0, "rho_neighbours": rho, "margin": m}
    margins = sorted({m} | {round(0.02 * i, 2) for i in range(1, 21)})
    pvals = {mg: [sign_flip([mg - x for x in v])["p_greater"] for v in drops] for mg in margins}
    for k, al in alphas.items():
        pw = {mg: sum(1 for p in ps if p <= al + 1e-12) / len(drops) for mg, ps in pvals.items()}
        out[f"power_at_margin_{k}"] = _r(pw[m])
        out[f"margin_80_{k}"] = _r(_interp_mde([(mg, pw[mg]) for mg in margins], a["power"]))
    return out


def _power_cond1(ctx: Mapping[str, Any]) -> dict[str, Any]:
    """C1-NI: held-out cluster means vs DEV task means of prefix similarity, true difference 0; analytic normal power of
    the one-sided non-inferiority test (the analysis uses the stratified cluster bootstrap)."""
    a, alphas = ctx["a"], ctx["alphas"]
    c = a["cond1"]
    d = a["design"]
    nd = statistics.NormalDist()
    sd_h = math.sqrt(c["between_task_sd"] ** 2 + c["within_task_sd"] ** 2 / ctx["r"])
    sd_d = math.sqrt(c["between_task_sd"] ** 2 + c["within_task_sd"] ** 2 / d["dev_replicates_treatment"])
    n_h, n_d = ctx["panel"]["clusters"], int(d["dev_reference_tasks"])
    se = math.sqrt(sd_h ** 2 / n_h + sd_d ** 2 / n_d)
    m = float(c["margin"])
    out: dict[str, Any] = {"test": "one-sided non-inferiority, normal approximation", "heldout_clusters": n_h, "dev_tasks": n_d,
                           "se": _r(se), "margin": m, "true_difference": 0.0,
                           "note": "held-out composites are assumed not to shift prefix similarity; any shift lowers power"}
    for k, al in alphas.items():
        out[f"power_at_margin_{k}"] = _r(nd.cdf(m / se - nd.inv_cdf(1 - al)))
        out[f"margin_80_{k}"] = _r((nd.inv_cdf(1 - al) + nd.inv_cdf(a["power"])) * se)
    return out


def _ols_cluster_robust(rows: Sequence[tuple[str, list[float], float]]) -> tuple[list[float], list[float]] | None:
    """OLS coefficients and cluster-robust (CR1) standard errors; rows are (cluster, x, y)."""
    xs = [x for _, x, _ in rows]
    beta = ols(xs, [y for _, _, y in rows])
    if beta is None:
        return None
    p = len(beta)
    xtx = [[sum(x[i] * x[j] for x in xs) for j in range(p)] for i in range(p)]
    inv = [solve_linear(xtx, [1.0 if i == j else 0.0 for i in range(p)]) for j in range(p)]
    if any(v is None for v in inv):
        return None
    inv_m = [[inv[j][i] for j in range(p)] for i in range(p)]  # type: ignore[index]
    by: dict[str, list[float]] = {}
    for c, x, y in rows:
        e = y - sum(b * v for b, v in zip(beta, x))
        s = by.setdefault(c, [0.0] * p)
        for i in range(p):
            s[i] += x[i] * e
    meat = [[sum(s[i] * s[j] for s in by.values()) for j in range(p)] for i in range(p)]
    g = len(by)
    adj = g / (g - 1) if g > 1 else 1.0
    v = [[adj * sum(inv_m[i][a_] * meat[a_][b_] * inv_m[b_][j] for a_ in range(p) for b_ in range(p)) for j in range(p)] for i in range(p)]
    return beta, [math.sqrt(max(v[i][i], 0.0)) for i in range(p)]


def _power_lid3b(ctx: Mapping[str, Any]) -> dict[str, Any]:
    """LID-3b with measurement error: per held-out (task, arm) cell of h0p and h0p-unbounded, A = 1 - similarity measured
    from r runs and B = sub-call error measured from Poisson(lambda r) sub-calls; drop = beta_A A + beta_B B + e with
    both TRUE partial correlations equal to rho; OLS with cluster-robust SEs, intersection-union of one-sided t tests."""
    a, alphas, r = ctx["a"], ctx["alphas"], ctx["r"]
    c = a["lid3b"]
    acc, icc, lam = float(a["call_accuracy"]), float(a["call_icc"]), float(a["calls_per_run"])
    sd_b_task = math.sqrt(icc * acc * (1 - acc))
    sd_b = math.sqrt(sd_b_task ** 2 + c["locality_effect"] ** 2 / 4)
    sd_a = float(c["a_between_sd"])
    layout = _cluster_layout(ctx["panel"])
    rows_out = []
    for rho in (0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7):
        rng = random.Random(f"{ctx['seed']}|lid3b|{ctx['n']}|{rho}")
        beta_a = rho * c["sigma_drop"] / (sd_a * math.sqrt(1 - rho * rho)) if rho < 1 else 0.0
        beta_b = rho * c["sigma_drop"] / (sd_b * math.sqrt(1 - rho * rho)) if rho < 1 else 0.0
        ps_: list[float] = []
        for _ in range(ctx["sims"]):
            rows = []
            for ci, cl in enumerate(layout):
                for _t in range(len(cl) + (1 if len(cl) > 1 else 0)):
                    a_task = rng.gauss(0.35, sd_a)
                    b_task = rng.gauss(0, sd_b_task)
                    for arm in (0, 1):
                        b_true = min(0.95, max(0.0, (1 - acc) + b_task + c["locality_effect"] * (arm - 0.5)))
                        a_hat = a_task + rng.gauss(0, c["a_within_sd"] / math.sqrt(r))
                        n = sum(_poisson(rng, lam) for _ in range(r))
                        if not n:
                            continue
                        b_hat = sum(1 for _ in range(n) if rng.random() < b_true) / n
                        drop = beta_a * (a_task - 0.35) + beta_b * (b_true - (1 - acc)) + rng.gauss(0, c["sigma_drop"])
                        rows.append((str(ci), [1.0, a_hat, b_hat], drop))
            fit = _ols_cluster_robust(rows)
            if fit is None:
                ps_.append(1.0)
                continue
            beta, se = fit
            g = len({c_ for c_, _, _ in rows})
            pa = 1 - gate._t_cdf(beta[1] / se[1], g - 1) if se[1] > 0 else 1.0
            pb = 1 - gate._t_cdf(beta[2] / se[2], g - 1) if se[2] > 0 else 1.0
            ps_.append(max(pa, pb))
        rows_out.append({"rho_true": rho, **{f"power_{k}": sum(1 for p in ps_ if p <= al + 1e-12) / ctx["sims"] for k, al in alphas.items()}})
    reliability = sd_b ** 2 / (sd_b ** 2 + acc * (1 - acc) / (lam * r))
    return {"test": "intersection-union of one-sided cluster-robust t tests (beta_A > 0, beta_B > 0)", "clusters": len(layout),
            "measurement": f"B from Poisson({lam} x {r}) sub-calls per cell; reliability of B about {reliability:.2f}",
            "grid": [{k: _r(v) for k, v in row.items()} for row in rows_out],
            **{f"mde_{k}": _r(_interp_mde([(row["rho_true"], row[f"power_{k}"]) for row in rows_out], a["power"])) for k in alphas}}


def write_power(path: Path = POWER_PATH, *, sims: int = 300, seed: int = LE.DEFAULT_SEED) -> dict[str, Any]:
    res = power_simulation(sims=sims, seed=seed)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(_jsonable(res), indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return res

#!/usr/bin/env python3
"""Pilot B analysis (development evidence; zero spend; `pilot-b/README.md`).

Reads pilot B's private rows MECHANICALLY (evaluation rows of A1 `pilotb-a1-main` and A2 `pilotb-a2-secondary`, the
probe rows of track C, the stream directory of track B, optional labels) and Stage A / A' reference rows, and writes a
CONTENT-FREE report: `<out>` (markdown; default `pilot-b/report.md`) and `<out>` with the suffix `.json`. It prints
nothing but the two paths (errors: the exception's type and line only).

Content-free: every string the report holds is an identifier of the inputs (task, evaluation, group ids; arms, splits,
panels, kinds, localities, input sources, programs) or a word of this script's own text (its fixed vocabulary), and
every other value is a number, a bool or null; the check (`assert_content_free`, the labeller's rule generalized to a
nested report) runs on the JSON and on the markdown before anything is written, and refuses otherwise.

Sections: (a) difficulty per source; (b) paired arm contrasts; (c) variance and the replicates a Stage B contrast
needs; (d) the compositionality gap on the triples and the pilot pairs; (e) timing and cost; (f) program engagement;
(g) the live stream against S1 on the same tasks; (h) probe mode; (i) the numbers Stage B's decisions use.

Run from `prototypes/evoh-b` (the defaults are the runbook's directories: `$PB/a1`, `$PB/a2`, `$PB/c`,
`streams/pilot-b`, the addendum beside this script, the Stage A / A' references):

    .venv/bin/python ../../work/evoh-b/lid-eval/pilot-b/analyze_pilot_b.py [--labels $PB/labels/pilot-b-labels.jsonl]
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import datetime as _dt
import json
import math
from pathlib import Path
import re
import statistics
import sys
from typing import Any, Callable, Iterable, Mapping, Sequence

HERE = Path(__file__).resolve()
REPO = HERE.parents[4]
sys.path.insert(0, str(REPO / "prototypes" / "evoh-b"))

from core import gate  # noqa: E402
from core import lid_eval as LE  # noqa: E402
from core import lid_eval_analysis as A  # noqa: E402
from core import lid_label as L  # noqa: E402
from core import lid_probe_analysis as PA  # noqa: E402

SCHEMA = "evoh.pilot_b_report/v1"
PRIV = Path.home() / "scratch" / "evoh-lid-eval-private"
DEFAULT_REF_EVALS = tuple(str(p) for p in (
    PRIV / "evals" / "a4-h0p", PRIV / "evals" / "a4-h0-unbounded", PRIV / "evals" / "a4-stock",
    PRIV / "stage-a-prime" / "a3-dev", PRIV / "stage-a-prime" / "a3-pilot", PRIV / "evals" / "a5-pilot",
    PRIV / "evals" / "a8-checkpoint"))
DEFAULT_TIMING_REF_EVALS = tuple(str(PRIV / "stage-a-prime" / d) for d in ("a3-dev", "a3-pilot"))
DEFAULT_REF_STREAM = str(REPO / "work" / "evoh-b" / "lid-eval" / "streams" / "s1")
DEFAULT_REF_PROBE = str(PRIV / "stage-a-prime" / "a1-probe")
DEFAULT_REF_LABELS = str(PRIV / "stage-a-prime" / "labels" / "aprime-labels.jsonl")
DEFAULT_ADDENDUM = str(HERE.parent / "addendum-pilot-b-triples.json")
PB = PRIV / "pilot-b"
DEFAULT_EVALS = (str(PB / "a1"), str(PB / "a2"))
DEFAULT_PROBES = (str(PB / "c"),)
DEFAULT_STREAM = str(REPO / "work" / "evoh-b" / "lid-eval" / "streams" / "pilot-b")
DEFAULT_OUT = str(HERE.parent / "report.md")
STREAM_TASKS = ("gson-fault-4a3a8e2586", "gson-56283e3343")

# Sources of pilot B's tasks (README "Track A tasks").
SOURCES = ("triple_hard", "triple_easy", "pilot_pair", "pilot_triple", "real_commit", "hard_fault", "hard_raf", "other")
ARMS = ("h0", "h0p", "h0p-nohooks", "stock")
CONTRASTS = (("h0p", "h0"), ("h0p", "h0p-nohooks"), ("h0p", "stock"), ("h0p-nohooks", "h0"))
HARD_CONSTITUENT_PASS = 0.67  # a triple is "hard" when a constituent's pooled DEV pass rate is at most this
MDE_TASKS = (21, 40, 64)
MDE_REPLICATES = (1, 2, 3)
PRIMARY_LEVEL = 0.05 / 7  # the primary Holm family's worst case (7 tests)
WALL_CAP_TOKEN = "stop=wall_cap"
PARALLEL = 4


class ContentRefused(RuntimeError):
    """The report would hold something that is neither an identifier of the inputs nor this script's vocabulary."""


# ------------------------------------------------------------------------------------------------------------------
# Small statistics
# ------------------------------------------------------------------------------------------------------------------


def _mean(xs: Iterable[float]) -> float | None:
    v = [float(x) for x in xs]
    return statistics.fmean(v) if v else None


def _quant(xs: Sequence[float], q: float) -> float | None:
    v = sorted(float(x) for x in xs)
    return A.quantile(v, q) if v else None


def _r(x: Any, nd: int = 4) -> Any:
    if isinstance(x, float):
        return round(x, nd) if math.isfinite(x) else None
    if isinstance(x, (list, tuple)):
        return [_r(v, nd) for v in x]
    if isinstance(x, dict):
        return {k: _r(v, nd) for k, v in x.items()}
    return x


def _boot_mean(items: Sequence[tuple[str, float]], *, iters: int, seed: int) -> list[float] | None:
    """95% cluster-bootstrap interval of the mean over clusters (`items`: (cluster, value); a cluster's values are
    averaged first)."""
    by: dict[str, list[float]] = defaultdict(list)
    for c, v in items:
        by[c].append(v)
    cl = [(c, statistics.fmean(v)) for c, v in by.items()]
    if len(cl) < 2:
        return None
    return A.cluster_bootstrap(cl, lambda xs: _mean(xs), iters=iters, seed=seed)["ci95"]


def _elapsed(r: Mapping[str, Any]) -> float | None:
    try:
        a = _dt.datetime.fromisoformat(str(r.get("started_at")))
        b = _dt.datetime.fromisoformat(str(r.get("finished_at")))
    except (TypeError, ValueError):
        return None
    return (b - a).total_seconds()


def _summary(xs: Sequence[float]) -> dict[str, Any]:
    return {"n": len(xs), "mean": _mean(xs), "median": _quant(xs, 0.5), "p90": _quant(xs, 0.9)}


# ------------------------------------------------------------------------------------------------------------------
# Inputs
# ------------------------------------------------------------------------------------------------------------------


def load_runs(dirs: Sequence[str]) -> list[dict[str, Any]]:
    return LE.load_eval_dirs([Path(d) for d in dirs if (Path(d) / "runs.jsonl").is_file()]) if dirs else []


def load_probe(dirs: Sequence[str]) -> list[dict[str, Any]]:
    ok = [Path(d) for d in dirs if (Path(d) / PA.PROBE_FILE).is_file()]
    return PA.load_probe_dirs(ok) if ok else []


def load_addendum(path: str | None) -> tuple[dict[str, str], dict[str, float]]:
    """Pilot B's triples from the addendum (`addendum-pilot-b-triples.json`): their difficulty (`hard` / `easy`, from
    `selection.triples[].difficulty`, else an assignment's `band` when it says so) and the product of their
    constituents' pooled DEV pass rates the selection recorded (`expected_pass_product`)."""
    if not path or not Path(path).is_file():
        return {}, {}
    doc = json.loads(Path(path).read_text(encoding="utf-8"))

    def band(v: Any) -> str:
        v = str(v or "").lower()
        return v if v in ("hard", "easy") else ""

    bands: dict[str, str] = {}
    expected: dict[str, float] = {}
    for g in doc.get("assignments") or ():
        if isinstance(g, Mapping) and str(g.get("cg_role") or "") == L.PILOT_DEVELOPMENT:
            for t in g.get("task_ids") or ():
                bands[str(t)] = band(g.get("band") or g.get("difficulty"))
    for t in (doc.get("selection") or {}).get("triples") or ():
        if isinstance(t, Mapping) and t.get("task_id"):
            tid = str(t["task_id"])
            bands[tid] = band(t.get("difficulty")) or bands.get(tid, "")
            if isinstance(t.get("expected_pass_product"), (int, float)) and not isinstance(t.get("expected_pass_product"), bool):
                expected[tid] = float(t["expected_pass_product"])
    return bands, expected


def pass_rates(runs: Iterable[Mapping[str, Any]]) -> dict[str, dict[str, list[float]]]:
    """task -> arm -> full-pass values (completed runs with a label)."""
    out: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    for r in runs:
        if r.get("completed") and r.get("full") is not None:
            out[r["task_id"]][r["arm"]].append(1.0 if r["full"] else 0.0)
    return out


def _rate(vals: Mapping[str, list[float]], arm: str | None) -> tuple[float | None, str]:
    """A task's pass rate in `arm` (arm-matched), else pooled over every arm (flagged), else None."""
    if arm is not None and vals.get(arm):
        return statistics.fmean(vals[arm]), "arm"
    pooled = [v for vs in vals.values() for v in vs]
    return (statistics.fmean(pooled), "pooled") if pooled else (None, "missing")


def classify_sources(rows: Iterable[Mapping[str, Any]], ref: Mapping[str, Mapping[str, list[float]]],
                     bands: Mapping[str, str]) -> tuple[dict[str, str], str]:
    """task -> source. A pilot-development triple is hard or easy by the addendum's band when it records one, else hard
    when one of its constituents' pooled DEV pass rate (Stage A / A' reference runs) is at most 0.67."""
    out: dict[str, str] = {}
    rule = "addendum band" if any(bands.values()) else f"a constituent's pooled DEV pass rate <= {HARD_CONSTITUENT_PASS}"
    for r in rows:
        t = r["task_id"]
        if t in out:
            continue
        kind, split = r.get("kind"), r.get("split")
        if LE.is_composite(kind) and split == "DEV":
            band = bands.get(t)
            if not band:
                rates = [_rate(ref.get(c) or {}, None)[0] for c in r.get("constituents") or ()]
                band = "hard" if any(x is not None and x <= HARD_CONSTITUENT_PASS for x in rates) else "easy"
            out[t] = f"triple_{band}"
        elif LE.is_composite(kind) and split == "PROSPECTIVE":
            out[t] = "pilot_pair" if LE.composite_depth(kind, r.get("constituents") or ()) == 2 else "pilot_triple"
        elif split == "DEV":
            fam = LE.task_family(t, kind)
            out[t] = {"other": "real_commit", "fault": "hard_fault", "raf": "hard_raf"}.get(fam, "other")
        else:
            out[t] = "other"
    return out, rule


# ------------------------------------------------------------------------------------------------------------------
# (a) difficulty, (b) contrasts, (c) variance
# ------------------------------------------------------------------------------------------------------------------


def _clusters(rows: Sequence[Mapping[str, Any]]) -> Callable[[str], str]:
    info = A.task_info(rows)
    cl = A.task_clusters(info)
    return lambda t: cl.get(t, "task:" + t)


def difficulty(runs: Sequence[Mapping[str, Any]], src: Mapping[str, str], *, iters: int, seed: int) -> dict[str, Any]:
    cl = _clusters(runs)
    out: dict[str, Any] = {}
    for source in ["all", *SOURCES]:
        rs = [r for r in runs if source == "all" or src.get(r["task_id"]) == source]
        if not rs:
            continue
        cell: dict[str, Any] = {"tasks": len({r["task_id"] for r in rs}), "clusters": len({cl(r["task_id"]) for r in rs})}
        per_arm = {}
        for arm in sorted({r["arm"] for r in rs}):
            ra = [r for r in rs if r["arm"] == arm]
            done = [r for r in ra if r.get("full") is not None]
            k = sum(1 for r in done if r["full"])
            by_task = pass_rates(done)
            task_means = {t: statistics.fmean(v[arm]) for t, v in by_task.items() if v.get(arm)}
            per_arm[arm] = {"runs": len(ra), "scored": len(done), "passed": k, "pass_rate": k / len(done) if done else None,
                            "wilson95": A.wilson(k, len(done)) if done else None,
                            "task_bootstrap95": _boot_mean([(cl(t), v) for t, v in task_means.items()], iters=iters, seed=seed),
                            "tasks_never_passed": sum(1 for v in task_means.values() if v == 0.0),
                            "tasks_always_passed": sum(1 for v in task_means.values() if v == 1.0),
                            "share_never_passed": _mean(1.0 if v == 0.0 else 0.0 for v in task_means.values()),
                            "share_always_passed": _mean(1.0 if v == 1.0 else 0.0 for v in task_means.values()),
                            "wall_capped": sum(1 for r in ra if _wall_capped(r)),
                            "share_wall_capped": _mean(1.0 if _wall_capped(r) else 0.0 for r in ra),
                            "infra_errors": sum(1 for r in ra if r.get("status") == "infra_error")}
        all_task = pass_rates(rs)
        cell["arms"] = per_arm
        cell["tasks_never_passed_any_arm"] = sum(1 for v in all_task.values() if not any(x for vs in v.values() for x in vs))
        cell["tasks_passed_every_run"] = sum(1 for v in all_task.values() if all(x == 1.0 for vs in v.values() for x in vs))
        out[source] = cell
    return out


def _wall_capped(r: Mapping[str, Any]) -> bool:
    return WALL_CAP_TOKEN in str(r.get("status_detail") or "") or WALL_CAP_TOKEN in str(r.get("episode_error") or "")


def contrasts(runs: Sequence[Mapping[str, Any]], src: Mapping[str, str], *, iters: int, seed: int) -> dict[str, Any]:
    """Paired by task: per task, mean full pass in arm a minus arm b; the mean over clusters with a 95% cluster
    bootstrap; tasks better / worse / tied."""
    cl = _clusters(runs)
    rates = pass_rates(runs)
    out: dict[str, Any] = {}
    for a, b in CONTRASTS:
        name = f"{a} - {b}"
        cells: dict[str, Any] = {}
        for source in ["all", *SOURCES]:
            diffs = {t: statistics.fmean(v[a]) - statistics.fmean(v[b]) for t, v in rates.items()
                     if v.get(a) and v.get(b) and (source == "all" or src.get(t) == source)}
            if not diffs:
                continue
            by_cl: dict[str, list[float]] = defaultdict(list)
            for t, d in diffs.items():
                by_cl[cl(t)].append(d)
            cm = [statistics.fmean(v) for v in by_cl.values()]
            cells[source] = {"tasks": len(diffs), "clusters": len(cm), "estimate": statistics.fmean(cm),
                             "ci95": _boot_mean([(cl(t), d) for t, d in diffs.items()], iters=iters, seed=seed),
                             "tasks_better": sum(1 for d in diffs.values() if d > 0),
                             "tasks_worse": sum(1 for d in diffs.values() if d < 0),
                             "tasks_tied": sum(1 for d in diffs.values() if d == 0)}
        out[name] = cells
    return out


def variance(runs: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Task ICC per arm (one-way ANOVA on full pass, arms with replicates) and the MDE of a paired h0p - h0 contrast:
    tau^2, the between-task variance of the true difference, = Var(per-task difference) - the replicate share;
    MDE = (t(1 - alpha/2) + t(0.8)) x sqrt((tau^2 + (s2_h0p + s2_h0) / r) / n), two-sided, tasks independent."""
    rates = pass_rates(runs)
    icc = {}
    within: dict[str, float | None] = {}
    for arm in ARMS:
        groups = [v[arm] for v in rates.values() if len(v.get(arm) or ()) >= 1]
        res = A.icc_oneway(groups)
        icc[arm] = {"tasks": res.get("groups"), "runs": res.get("n"), "icc": res.get("icc"),
                    "var_between": res.get("var_between"), "var_within": res.get("var_within")}
        within[arm] = res.get("var_within")
    pairs = [(v["h0p"], v["h0"]) for v in rates.values() if v.get("h0p") and v.get("h0")]
    out: dict[str, Any] = {"icc": icc, "paired_tasks": len(pairs)}
    if len(pairs) < 3 or within.get("h0p") is None or within.get("h0") is None:
        out["mde"] = None
        out["mde_reason"] = "fewer than 3 tasks with both arms and replicates"
        return out
    d = [statistics.fmean(a) - statistics.fmean(b) for a, b in pairs]
    noise = statistics.fmean(within["h0p"] / len(a) + within["h0"] / len(b) for a, b in pairs)  # type: ignore[operator]
    tau2 = max(0.0, statistics.variance(d) - noise)
    rows = []
    for n in MDE_TASKS:
        for r in MDE_REPLICATES:
            se = math.sqrt((tau2 + (within["h0p"] + within["h0"]) / r) / n)  # type: ignore[operator]
            row = {"tasks": n, "replicates": r, "se": se}
            for name, al in (("nominal", 0.05), ("primary_worst", PRIMARY_LEVEL)):
                row[f"mde_{name}"] = (gate.t_quantile(1 - al / 2, n - 1) + gate.t_quantile(0.8, n - 1)) * se
            rows.append(row)
    out.update(mde=rows, tau2=tau2, var_within_h0p=within["h0p"], var_within_h0=within["h0"], mean_difference=statistics.fmean(d))
    return out


# ------------------------------------------------------------------------------------------------------------------
# (d) compositionality gap
# ------------------------------------------------------------------------------------------------------------------


def gap(runs: Sequence[Mapping[str, Any]], src: Mapping[str, str], ref: Mapping[str, Mapping[str, list[float]]],
        expected: Mapping[str, float] | None = None) -> dict[str, Any]:
    """Per composite and arm: its pilot-B pass rate p and the product of its constituents' single-task pass rates
    (reference runs, arm-matched where available, else pooled over arms and flagged); per arm the relative gap
    gamma = 1 - sum(p) / sum(product) over the composites (ratio estimator). The addendum's pooled product (what the
    triples' selection recorded) stands beside it."""
    rates = pass_rates(runs)
    comp = {r["task_id"]: r for r in runs if LE.is_composite(r.get("kind"))}
    out: dict[str, Any] = {}
    for group, sources in (("triples", ("triple_hard", "triple_easy")), ("pilot_pairs", ("pilot_pair",))):
        tasks = sorted(t for t in comp if src.get(t) in sources)
        per_task = {}
        gam: dict[str, Any] = {}
        for arm in ARMS:
            ps, prods = [], []
            for t in tasks:
                vals = rates.get(t, {}).get(arm)
                if not vals:
                    continue
                cons = [_rate(ref.get(c) or {}, arm) for c in comp[t].get("constituents") or ()]
                if not cons or any(x is None for x, _ in cons):
                    continue
                prod = math.prod(x for x, _ in cons)  # type: ignore[misc]
                p = statistics.fmean(vals)
                ps.append(p)
                prods.append(prod)
                per_task.setdefault(t, {})[arm] = {"p_composite": p, "product_of_constituents": prod, "runs": len(vals),
                                                   "constituent_rates": "arm-matched" if all(k == "arm" for _, k in cons)
                                                   else "pooled over arms"}
            den = sum(prods)
            gam[arm] = {"composites": len(ps), "sum_p": sum(ps), "sum_product": den,
                        "gamma": (1 - sum(ps) / den) if den > 0 else None}
        out[group] = {"composites": tasks, "gamma_by_arm": gam, "per_composite": per_task,
                      "addendum_pooled_product": {t: (expected or {}).get(t) for t in tasks if t in (expected or {})},
                      "source_of_constituent_rates": ("Stage A A4 and Stage A' A'3 DEV singles" if group == "triples"
                                                      else "pilot singles in A5, A8 and A'3")}
    return out


# ------------------------------------------------------------------------------------------------------------------
# (e) timing and cost, (f) program engagement
# ------------------------------------------------------------------------------------------------------------------


def timing(runs: Sequence[Mapping[str, Any]], src: Mapping[str, str], ref_runs: Sequence[Mapping[str, Any]],
           timing_ref_runs: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Per source and arm: wall_s, unit elapsed and cost per run, projections per 100 runs, and the median wall_s
    against Stage A′'s on the same tasks and arm (`timing_ref_runs`; the README's pause guard)."""
    out: dict[str, Any] = {}
    ref_wall: dict[tuple[str, str], list[float]] = defaultdict(list)
    for r in timing_ref_runs:
        if isinstance(r.get("wall_s"), (int, float)) and r.get("status") in ("completed", "infra_error"):
            ref_wall[(r["task_id"], r["arm"])].append(float(r["wall_s"]))
    for source in ["all", *SOURCES]:
        rs = [r for r in runs if source == "all" or src.get(r["task_id"]) == source]
        if not rs:
            continue
        cell = {}
        for arm in sorted({r["arm"] for r in rs}):
            ra = [r for r in rs if r["arm"] == arm and r.get("status") in ("completed", "infra_error")]
            wall = [float(r["wall_s"]) for r in ra if isinstance(r.get("wall_s"), (int, float))]
            same = [w for t in sorted({r["task_id"] for r in ra}) for w in ref_wall.get((t, arm), ())]
            el = [e for e in (_elapsed(r) for r in ra) if e is not None]
            cost = [float(r["cost_usd"]) for r in ra if isinstance(r.get("cost_usd"), (int, float))]
            mc = _mean(cost)
            mw = _mean(wall)
            med, ref_med = _quant(wall, 0.5), _quant(same, 0.5)
            cell[arm] = {"runs": len(ra), "wall_s": _summary(wall), "unit_elapsed_s": _summary(el), "cost_usd": _summary(cost),
                         "reference_wall_s_same_tasks": _summary(same),
                         "median_wall_ratio_to_reference": med / ref_med if med is not None and ref_med else None,
                         "cost_unknown_runs": sum(1 for r in ra if (r.get("cost_unknown_calls") or 0) > 0),
                         "per_100_runs": {"cost_usd": None if mc is None else 100 * mc,
                                          "wall_hours_sequential": None if mw is None else 100 * mw / 3600,
                                          "wall_hours_parallel_4": None if mw is None else 100 * mw / 3600 / PARALLEL}}
        out[source] = cell
    ref = [r for r in ref_runs if r.get("split") == "DEV" and not LE.is_composite(r.get("kind"))]
    out["reference_dev_singles"] = {arm: _summary([float(r["wall_s"]) for r in ref if r["arm"] == arm and isinstance(r.get("wall_s"), (int, float))])
                                    for arm in sorted({r["arm"] for r in ref})}
    return out


def engagement(runs: Sequence[Mapping[str, Any]], src: Mapping[str, str]) -> dict[str, Any]:
    """Per source and arm: completed runs, runs with an executor-invoked / hook-invoked program call, verified
    sub-calls per run (`lid_probe_analysis.run_coverage`: accepted calls' answered, linked sub-calls)."""
    out: dict[str, Any] = {}
    cov = {r["key"]: PA.run_coverage(r, LE.subcall_rows([r])) for r in runs if r.get("completed")}
    for source in ["all", *SOURCES]:
        rs = [r for r in runs if r.get("completed") and (source == "all" or src.get(r["task_id"]) == source)]
        if not rs:
            continue
        cell = {}
        for arm in sorted({r["arm"] for r in rs}):
            cs = [cov[r["key"]] for r in rs if r["arm"] == arm]
            n = len(cs)
            cell[arm] = {"runs": n,
                         "runs_with_executor_calls": sum(1 for c in cs if c["program_calls_by"].get("executor")),
                         "runs_with_hook_calls": sum(1 for c in cs if c["program_calls_by"].get("hook")),
                         "program_calls_per_run": sum(c["program_calls"] for c in cs) / n,
                         "verified_subcalls_per_run": sum(sum(c["verified_subcalls_by"].values()) for c in cs) / n,
                         "verified_subcalls_executor_per_run": sum(c["verified_subcalls_by"].get("executor", 0) for c in cs) / n,
                         "verified_subcalls_hook_per_run": sum(c["verified_subcalls_by"].get("hook", 0) for c in cs) / n,
                         "covered_share": sum(1 for c in cs if c["covered"]) / n}
        out[source] = cell
    return out


# ------------------------------------------------------------------------------------------------------------------
# (g) the live stream
# ------------------------------------------------------------------------------------------------------------------


_LABEL_KINDS = (("base", r"^base\d+$"), ("candidate", r"^(agg|dom|inv)\d+$"), ("candidate_replicate", r"^(agg|dom|inv)\d+rep\d*$"),
                ("ablation", r"^abl"), ("addition", r"^add"), ("reexecution", r"^rx\d+$"))


def _run_label(key: str, task: str) -> str:
    """A reward key's run label: `<task>-<arm>-[a<attempt>-]<label>` -> `<label>`."""
    if not key.startswith(task + "-"):
        return ""
    return re.sub(r"^a\d+-", "", key[len(task) + 1:].split("-", 1)[-1])


def _label_kind(label: str) -> str:
    return next((k for k, pat in _LABEL_KINDS if re.match(pat, label)), "other_run")


def _seed_tree() -> dict[str, str] | None:
    try:
        from core import programs as P
        return dict(P.seed_program_tree())
    except (ImportError, OSError, KeyError):
        return None


def _tree_id(tree: Mapping[str, Any]) -> str:
    from core import harness_tree as HT
    return "tree:" + HT.tree_fingerprint(dict(tree))[:16]


def _program_hashes(tree: Mapping[str, Any]) -> dict[str, str]:
    from core.block_stream import tree_policy_versions
    return dict(tree_policy_versions(dict(tree))["c11_program_hashes"])


def start_tree(stream: Path, trees: Iterable[Any]) -> tuple[dict[str, Any] | None, str]:
    """The stream's start tree: the tree whose content id is the identity's `start_tree_id`: the current seed when it
    matches, else a tree of the stream itself (a base-selected task of the first block runs it), else the current seed,
    flagged."""
    try:
        sid = json.loads((stream / "stream.json").read_text(encoding="utf-8"))["identity"]["start_tree_id"]
    except (OSError, ValueError, KeyError, TypeError):
        sid = None
    seed = _seed_tree()
    if seed is not None and sid == _tree_id(seed):
        return seed, "current seed, same id as the stream's start tree"
    for tr in trees:
        if isinstance(tr, Mapping) and tr and sid == _tree_id(tr):
            return dict(tr), "a tree of the stream with the start tree's id"
    return seed, "current seed; the stream's start tree was not found"


def program_diff(tree: Mapping[str, Any] | None, base: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """A tree's programs and hooks policy against the start tree's: programs (by content hash) and program files
    added, edited, removed; the hooks policy same, changed, added, removed or absent."""
    if not isinstance(tree, Mapping) or not tree or base is None:
        return None
    from core.c11_hooks import TREE_C11_HOOKS_REL as hooks
    ph, bh = _program_hashes(tree), _program_hashes(base)
    pf = {k: v for k, v in tree.items() if str(k).startswith("programs/")}
    bf = {k: v for k, v in base.items() if str(k).startswith("programs/")}
    return {"programs_added": sum(1 for k in ph if k not in bh), "programs_edited": sum(1 for k in ph if k in bh and ph[k] != bh[k]),
            "programs_removed": sum(1 for k in bh if k not in ph),
            "program_files_added": sum(1 for k in pf if k not in bf), "program_files_changed": sum(1 for k in pf if k in bf and pf[k] != bf[k]),
            "program_files_removed": sum(1 for k in bf if k not in pf),
            "hooks_policy": ("absent" if hooks not in tree and hooks not in base else "added" if hooks not in base else
                             "removed" if hooks not in tree else "same" if tree[hooks] == base[hooks] else "changed")}


def _edits(x: Mapping[str, Any] | None) -> bool:
    return bool(x) and bool(x["programs_added"] or x["programs_edited"] or x["programs_removed"])  # type: ignore[index]


def _ledger_wall(stream: Path) -> dict[str, float]:
    """Per stream task: seconds between its first ledger reservation and its last closed one."""
    first: dict[str, float] = {}
    last: dict[str, float] = {}
    path = stream / "ledger.jsonl"
    if not path.is_file():
        return {}
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        recs = row.get("records")
        for rec in recs if isinstance(recs, list) else [recs]:
            if not isinstance(rec, Mapping) or not rec.get("task_id"):
                continue
            t = str(rec["task_id"])
            for k in ("created_at", "closed_at"):
                v = rec.get(k)
                if isinstance(v, (int, float)):
                    first[t] = min(first.get(t, v), v)
                    last[t] = max(last.get(t, v), v)
    return {t: last[t] - first[t] for t in first}


def stream_tasks(stream_dir: str | None, tasks: Sequence[str] | None = None) -> dict[str, Any]:
    """Per staged task of a stream: cost, wall time, base outcomes, the editors' candidates (runs by kind and their
    rewards), the selected run's kind, derivation and re-execution, and the programs and hooks of its selected and
    derived trees against the stream's start tree (`program_diff`), plus the stream's archive trees with such edits."""
    if not stream_dir or not Path(stream_dir).is_dir():
        return {"available": False}
    d = Path(stream_dir)
    wall = _ledger_wall(d)
    docs = [json.loads(f.read_text(encoding="utf-8")) for f in sorted(d.glob("blocks/*/staging/*.json")) if ".capped-" not in f.name]
    state = d / "state"
    cur = (state / "CURRENT").read_text(encoding="utf-8").strip() if (state / "CURRENT").is_file() else None
    arch = state / cur / "archive" / "archive.json" if cur else None
    trees: list[Any] = []
    if arch is not None and arch.is_file():
        entries = json.loads(arch.read_text(encoding="utf-8")).get("entries") or {}
        trees = [e.get("tree") for e in (entries.values() if isinstance(entries, Mapping) else entries) if isinstance(e, Mapping)]
    seed, basis = start_tree(d, [(doc.get("telemetry") or {}).get("selected_tree") for doc in docs] + trees)
    out: dict[str, Any] = {"available": True, "start_tree": basis, "tasks": {}}
    for doc in docs:
        t = str(doc.get("task_id"))
        if tasks and t not in tasks:
            continue
        tel = doc.get("telemetry") or {}
        rewards = tel.get("rewards") or {}
        kinds: dict[str, list[float]] = defaultdict(list)
        for key, v in rewards.items():
            label = _run_label(str(key), t)
            if isinstance(v, (int, float)):
                kinds[_label_kind(label)].append(float(v))
        sel = str(tel.get("selected_label") or "")
        dc = doc.get("derived_candidate") if isinstance(doc.get("derived_candidate"), Mapping) else None
        rx = doc.get("reexecution") if isinstance(doc.get("reexecution"), Mapping) else None
        out["tasks"][t] = {
            "ok": doc.get("ok"), "spend_capped": doc.get("spend_capped"), "cost_usd": doc.get("cost_usd"),
            "wall_s": wall.get(t), "base_run_outcomes": [o for o in doc.get("base_run_outcomes") or () if isinstance(o, (int, float))],
            "hidden_quality": doc.get("hidden_quality"),
            "runs_by_kind": {k: {"runs": len(v), "mean_reward": _mean(v), "passed": sum(1 for x in v if x >= 1.0)} for k, v in sorted(kinds.items())},
            "selected_kind": _label_kind(sel) if sel else None,
            "derived_candidate": dc is not None,
            "derived_genericity_verified": bool(dc.get("genericity_verified")) if dc else None,
            "derived_rejections": len(dc.get("rejection_reasons") or ()) if dc else None,
            "reexecution_outcomes": [o for o in doc.get("reexecution_outcomes") or () if isinstance(o, (int, float))],
            "reexecution_cost_usd": rx.get("cost_usd") if rx else None,
            "selected_tree_programs": program_diff(tel.get("selected_tree"), seed),
            "derived_tree_programs": program_diff(dc.get("generic_tree") if dc else None, seed)}
    diffs = [program_diff(tr, seed) for tr in trees]
    out["archive"] = {"trees": len(trees), "trees_with_program_edits": sum(1 for x in diffs if _edits(x)),
                      "trees_with_hooks_policy_edits": sum(1 for x in diffs if x and x["hooks_policy"] in ("changed", "added", "removed"))}
    return out


# ------------------------------------------------------------------------------------------------------------------
# (h) probe mode
# ------------------------------------------------------------------------------------------------------------------


def _kind_value(kind: str) -> Callable[[Mapping[str, Any]], bool | None]:
    return lambda x: x.get("correct_semantic") if x.get("semantic_kinds") == [kind] else None


def probe_summary(rows: Sequence[Mapping[str, Any]], labels: PA.Labels | None, src: Mapping[str, str],
                  key: Callable[[Mapping[str, Any]], str]) -> dict[str, Any]:
    """Per group (`key`: source x locality): probe calls and statuses, infrastructure errors, sub-calls dispatched per
    task, deadline refusals, determinable share per family, triage reach and records per call (labels), fault-site
    accuracy and same-change accuracy and balanced accuracy (labels; development evidence)."""
    subs = PA.probe_subcall_rows(rows, labels)
    dec = PA.decomposition_rows(rows, labels) if labels else []
    out: dict[str, Any] = {}
    for g in sorted({key(r) for r in rows}):
        rs = [r for r in rows if key(r) == g]
        ss = [x for x in subs if key(x) == g]
        done = [r for r in rs if r.get("completed")]
        disp = sum(r.get("subcalls_dispatched") or 0 for r in done)
        per_task: dict[str, int] = defaultdict(int)
        for r in done:
            per_task[r["task_id"]] += r.get("subcalls_dispatched") or 0
        det = {}
        for fam in LE.CHECK_FAMILIES:
            att = [x for x in ss if x.get("family") in (fam, "mixed")]
            det[fam] = {"dispatched": len(att), "determinable": sum(1 for x in att if LE.family_correct(x, fam) is not None)}
            det[fam]["share"] = det[fam]["determinable"] / len(att) if att else None
        acc = {}
        for kind in ("fault_site", "same_change"):
            vals = [v for v in (_kind_value(kind)(x) for x in ss) if v is not None]
            k = sum(1 for v in vals if v)
            acc[kind] = {"labelled": len(vals), "accuracy": k / len(vals) if vals else None,
                         "wilson95": A.wilson(k, len(vals)) if vals else None}
        sc = [x for x in ss if x.get("semantic_kinds") == ["same_change"] and isinstance(x.get("correct_semantic"), bool)]
        by_cls = {c: [x["correct_semantic"] for x in sc if x.get("truth_class") == c] for c in ("yes", "no")}
        acc["same_change"]["balanced_accuracy"] = (statistics.fmean([statistics.fmean(1.0 if v else 0.0 for v in by_cls[c]) for c in ("yes", "no")])
                                                   if all(by_cls.values()) else None)
        tri = [x for x in dec if key(x) == g and LE.is_composite(x.get("kind"))]
        reached = [y for x in tri if x.get("reached") is not None and (x.get("n_attributed") or 0) > 0 for y in x["reached"]]
        trows = [r for r in done if r.get("program") == "triage_build_log" and LE.is_composite(r.get("kind"))]
        out[g] = {"calls": len(rs), "status": dict(Counter(str(r.get("status")) for r in rs)),
                  "infra_errors": sum(1 for r in rs if r.get("infra")), "tasks": len({r["task_id"] for r in rs}),
                  "subcalls_dispatched": disp, "subcalls_per_task": _mean(per_task.values()),
                  "deadline_refusals": sum(r.get("subcalls_refused_deadline") or 0 for r in done),
                  "deadline_refusal_rate": (sum(r.get("subcalls_refused_deadline") or 0 for r in done) / disp) if disp else None,
                  "determinable": det, "accuracy": acc,
                  "composite_triage_calls": len(trows),
                  "records_per_call": _mean(float(r["records_total"]) for r in trows if isinstance(r.get("records_total"), int)),
                  "records_asked_per_call": _mean(float(r["records_asked"]) for r in trows if isinstance(r.get("records_asked"), int)),
                  "reach": _mean(1.0 if y else 0.0 for y in reached), "reach_constituent_calls": len(reached)}
    return out


# ------------------------------------------------------------------------------------------------------------------
# (i) implications, assembly
# ------------------------------------------------------------------------------------------------------------------


def implications(rep: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The numbers Stage B's decisions use (README "Stage B decisions it informs"); the threshold column is left for
    the operator."""
    rows: list[dict[str, Any]] = []
    diff = rep.get("a_difficulty") or {}
    for source in SOURCES:
        arms = ((diff.get(source) or {}).get("arms") or {})
        for arm in ("h0p", "h0"):
            if arm in arms:
                rows.append({"decision": "sources", "measurement": f"pass rate {arm}", "group": source,
                             "value": arms[arm].get("pass_rate"), "interval": arms[arm].get("wilson95")})
    con = rep.get("b_contrasts") or {}
    for name in ("h0p - h0", "h0p - h0p-nohooks", "h0p - stock"):
        c = (con.get(name) or {}).get("all")
        if c:
            rows.append({"decision": "effect size and arms", "measurement": name, "group": "all", "value": c.get("estimate"),
                         "interval": c.get("ci95")})
    var = rep.get("c_variance") or {}
    for arm in ("h0p", "h0"):
        if (var.get("icc") or {}).get(arm):
            rows.append({"decision": "replicates", "measurement": f"task ICC {arm}", "group": "all",
                         "value": var["icc"][arm].get("icc"), "interval": None})
    for m in var.get("mde") or ():
        if m["tasks"] == 64:
            rows.append({"decision": "replicates", "measurement": f"MDE h0p - h0 at alpha/7, r = {m['replicates']}",
                         "group": "64 tasks", "value": m.get("mde_primary_worst"), "interval": None})
    for group in ("triples", "pilot_pairs"):
        g = (((rep.get("d_gap") or {}).get(group) or {}).get("gamma_by_arm") or {}).get("h0p") or {}
        if g.get("composites"):
            rows.append({"decision": "compositionality gap", "measurement": "gamma h0p", "group": group,
                         "value": g.get("gamma"), "interval": None})
    t = ((rep.get("e_timing") or {}).get("all") or {}).get("h0p") or {}
    if t:
        rows.append({"decision": "caps and budget", "measurement": "median wall_s h0p", "group": "all",
                     "value": (t.get("wall_s") or {}).get("median"), "interval": None})
        rows.append({"decision": "caps and budget", "measurement": "cost per 100 runs h0p", "group": "all",
                     "value": (t.get("per_100_runs") or {}).get("cost_usd"), "interval": None})
    for source in ("hard_fault", "hard_raf", "triple_hard"):
        for arm, cell in (((rep.get("e_timing") or {}).get(source) or {}).items()):
            if cell.get("median_wall_ratio_to_reference") is not None:
                rows.append({"decision": "caps and budget", "measurement": f"median wall_s / reference median, {arm}", "group": source,
                             "value": cell["median_wall_ratio_to_reference"], "interval": None})
    a_all = ((diff.get("all") or {}).get("arms") or {})
    for arm, cell in a_all.items():
        rows.append({"decision": "caps and budget", "measurement": f"share wall-capped {arm}", "group": "all",
                     "value": cell.get("share_wall_capped"), "interval": None})
    st = ((rep.get("g_stream") or {}).get("pilot_b") or {}).get("tasks") or {}
    for task, s in st.items():
        rows.append({"decision": "stream budget", "measurement": "stream cost per task", "group": task,
                     "value": s.get("cost_usd"), "interval": None})
    pr = (rep.get("h_probe") or {}).get("by_source_locality") or {}
    for g, cell in pr.items():
        if cell.get("reach") is not None:
            rows.append({"decision": "CG-M at depth 3", "measurement": "reach", "group": g, "value": cell["reach"], "interval": None})
        if cell.get("deadline_refusal_rate") is not None:
            rows.append({"decision": "CG-M at depth 3", "measurement": "deadline refusal rate", "group": g,
                         "value": cell["deadline_refusal_rate"], "interval": None})
    return rows


def build_report(*, evals: Sequence[str], probes: Sequence[str], stream: str | None, labels: Sequence[str],
                 addendum: str | None, ref_evals: Sequence[str], ref_stream: str | None, ref_probe: str | None,
                 ref_labels: str | None, timing_ref_evals: Sequence[str] = (), iters: int = 2000, seed: int = LE.DEFAULT_SEED) -> tuple[dict[str, Any], set[str]]:
    """The report and the identifiers of its inputs (for the content check)."""
    runs = load_runs(evals)
    probe = load_probe(probes)
    labs = PA.load_labels([Path(p) for p in labels if Path(p).is_file()]) if labels else None
    ref_runs = load_runs(ref_evals)
    ref = pass_rates(ref_runs)
    bands, expected = load_addendum(addendum)
    src, rule = classify_sources([*runs, *probe], ref, bands)
    ids = _identifiers([*runs, *probe, *ref_runs])
    rep: dict[str, Any] = {
        "schema": SCHEMA, "label": "development evidence (pilot B); not confirmatory",
        "inputs": {"evaluations": sorted({str(r.get("eval_id")) for r in runs}), "evaluation_runs": len(runs),
                   "probe_evaluations": sorted({str(r.get("eval_id")) for r in probe}), "probe_calls": len(probe),
                   "labels": labs is not None, "reference_runs": len(ref_runs), "triple_band_rule": rule,
                   "excluded_from_confirmatory_analyses": L.PILOT_DEVELOPMENT},
        "sources": {s: sorted(t for t, v in src.items() if v == s) for s in SOURCES if any(v == s for v in src.values())},
    }
    rep["a_difficulty"] = difficulty(runs, src, iters=iters, seed=seed)
    rep["b_contrasts"] = contrasts(runs, src, iters=iters, seed=seed)
    rep["c_variance"] = variance(runs)
    rep["d_gap"] = gap(runs, src, ref, expected)
    rep["e_timing"] = timing(runs, src, ref_runs, load_runs(timing_ref_evals))
    rep["f_engagement"] = engagement(runs, src)
    rep["g_stream"] = {"pilot_b": stream_tasks(stream), "s1_same_tasks": stream_tasks(ref_stream, STREAM_TASKS)}
    for s in rep["g_stream"].values():  # the streams' staged task ids are identifiers of the inputs too
        ids |= set((s.get("tasks") or {}).keys())
    ref_probe_rows = load_probe([ref_probe]) if ref_probe else []
    ref_labs = PA.load_labels([Path(ref_labels)]) if ref_labels and Path(ref_labels).is_file() else None
    ref_dev = [r for r in ref_probe_rows if r["split"] == "DEV" and not LE.is_composite(r.get("kind"))
               and r.get("input_source") == "hidden_log"]
    rep["h_probe"] = {
        "by_source_locality": probe_summary(probe, labs, src, lambda x: f"{src.get(x['task_id'], 'other')}|{x.get('locality')}"),
        "reference_stage_a_prime_dev_singles": probe_summary(ref_dev, ref_labs, {}, lambda x: f"dev_singles|{x.get('locality')}")
        if ref_dev else {}}
    rep["i_implications"] = implications(rep)
    return _r(rep), ids


def _identifiers(rows: Iterable[Mapping[str, Any]]) -> set[str]:
    out: set[str] = set(ARMS) | set(SOURCES) | set(STREAM_TASKS) | {L.PILOT_DEVELOPMENT} | set(LE.CHECK_FAMILIES)
    for r in rows:
        for k in ("task_id", "eval_id", "arm", "split", "panel", "kind", "locality", "input_source", "program", "group_id",
                  "status", "family", "task_family"):
            if isinstance(r.get(k), str):
                out.add(r[k])
        for c in r.get("constituents") or ():
            out.add(str(c))
    return out


# ------------------------------------------------------------------------------------------------------------------
# Content check and rendering
# ------------------------------------------------------------------------------------------------------------------


_SPLIT = re.compile(r"[\s|:,;()\[\]{}=/'\"*`#<>!?]+")
# Fixed status and outcome words of evaluation and probe rows (`frozen_eval`, `lid_probe`): vocabulary, not content.
ROW_STATUS_VOCABULARY = ("completed", "abstained", "skipped", "infra_error", "refused", "spend_capped", "pending",
                         "accepted", "oracle_rejected", "failed", "interrupted", "disk_low")
_NUM = re.compile(r"[-+−]?\d+(\.\d+)?(e[-+]?\d+)?%?")


def _source_vocabulary() -> set[str]:
    """Every token of this script's own text: its fixed vocabulary (keys, labels, template words)."""
    return {t for t in _SPLIT.split(HERE.read_text(encoding="utf-8")) if t}


def assert_content_free(obj: Any, ids: set[str], vocab: set[str] | None = None, path: str = "$") -> None:
    """The labeller's rule for its rows (`lid_label.assert_content_free`: identifiers of the inputs, fixed vocabulary,
    numbers, bools, None), applied to a nested report: every key and every string is an input identifier or made of
    tokens that are input identifiers, words of this script's text, or numbers. Raises `ContentRefused` naming only the
    path of the offending value's parent."""
    vocab = vocab if vocab is not None else _source_vocabulary()

    def ok(s: str) -> bool:
        if s in ids or s in vocab:
            return True
        return all(t in ids or t in vocab or _NUM.fullmatch(t) for t in _SPLIT.split(s) if t)

    if isinstance(obj, Mapping):
        for k, v in obj.items():
            if not ok(str(k)):
                raise ContentRefused(f"refusing to write the report: a key under {path} is neither an identifier nor vocabulary")
            assert_content_free(v, ids, vocab, f"{path}.{k}" if ok(str(k)) else path)
    elif isinstance(obj, (list, tuple)):
        for i, v in enumerate(obj):
            assert_content_free(v, ids, vocab, f"{path}[{i}]")
    elif isinstance(obj, str):
        if not ok(obj):
            raise ContentRefused(f"refusing to write the report: a string under {path} is neither an identifier nor vocabulary")
    elif not (obj is None or isinstance(obj, (bool, int, float))):
        raise ContentRefused(f"refusing to write the report: a value under {path} is not a number, a bool or null")


def _f(v: Any, nd: int = 3) -> str:
    if v is None:
        return "n/a"
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, float):
        return f"{v:.{nd}f}"
    if isinstance(v, list) and len(v) == 2 and all(isinstance(x, (int, float)) for x in v):
        return f"[{v[0]:.{nd}f}, {v[1]:.{nd}f}]"
    return str(v)


def render(rep: Mapping[str, Any]) -> str:
    L_: list[str] = ["# Pilot B report (development evidence; not confirmatory)", "",
                     f"- inputs: {rep['inputs']['evaluation_runs']} evaluation runs ({', '.join(rep['inputs']['evaluations']) or 'none'}), "
                     f"{rep['inputs']['probe_calls']} probe calls ({', '.join(rep['inputs']['probe_evaluations']) or 'none'}), labels "
                     f"{rep['inputs']['labels']}, {rep['inputs']['reference_runs']} reference runs; triple band rule: "
                     f"{rep['inputs']['triple_band_rule']}",
                     "- sources: " + "; ".join(f"{s} {len(ts)}" for s, ts in rep["sources"].items()), ""]
    L_ += ["## a. Difficulty per source", "",
           "| source | tasks (clusters) | arm | runs | pass rate | Wilson 95% | cluster bootstrap 95% | tasks never / always passed | wall-capped share |",
           "|---|---|---|---|---|---|---|---|---|"]
    for s, cell in rep["a_difficulty"].items():
        for arm, a in cell["arms"].items():
            L_.append(f"| {s} | {cell['tasks']} ({cell['clusters']}) | {arm} | {a['runs']} | {_f(a['pass_rate'])} | {_f(a['wilson95'])} | {_f(a['task_bootstrap95'])} "
                      f"| {a['tasks_never_passed']} / {a['tasks_always_passed']} | {_f(a['share_wall_capped'])} |")
    L_ += ["", "## b. Arm contrasts, paired by task (development evidence)", "",
           "| contrast | source | tasks | estimate | 95% cluster bootstrap | better / worse / tied |", "|---|---|---|---|---|---|"]
    for name, cells in rep["b_contrasts"].items():
        for s, c in cells.items():
            L_.append(f"| {name} | {s} | {c['tasks']} | {_f(c['estimate'])} | {_f(c['ci95'])} | {c['tasks_better']} / "
                      f"{c['tasks_worse']} / {c['tasks_tied']} |")
    v = rep["c_variance"]
    L_ += ["", "## c. Variance and replicates", "", "| arm | tasks | runs | task ICC | var between | var within |", "|---|---|---|---|---|---|"]
    for arm, c in v["icc"].items():
        L_.append(f"| {arm} | {c['tasks']} | {c['runs']} | {_f(c['icc'])} | {_f(c['var_between'])} | {_f(c['var_within'])} |")
    L_ += ["", "MDE of a paired h0p − h0 contrast (two-sided, power 0.8, tasks independent):", "",
           "| tasks | replicates | MDE nominal | MDE alpha/7 |", "|---|---|---|---|"]
    for m in v.get("mde") or ():
        L_.append(f"| {m['tasks']} | {m['replicates']} | {_f(m['mde_nominal'])} | {_f(m['mde_primary_worst'])} |")
    if v.get("mde") is None:
        L_.append(f"| n/a | n/a | n/a | n/a ({v.get('mde_reason')}) |")
    L_ += ["", "## d. Compositionality gap", ""]
    for group, g in rep["d_gap"].items():
        L_.append(f"- {group} ({g['source_of_constituent_rates']}): " + "; ".join(
            f"{arm} gamma {_f(x['gamma'])} over {x['composites']}" for arm, x in g["gamma_by_arm"].items() if x["composites"]))
        for t, arms in g["per_composite"].items():
            L_.append(f"  - {t}: " + "; ".join(f"{arm} p {_f(x['p_composite'])} vs product {_f(x['product_of_constituents'])} "
                                                 f"({x['constituent_rates']})" for arm, x in arms.items())
                      + (f"; addendum pooled product {_f(g['addendum_pooled_product'][t])}" if t in g["addendum_pooled_product"] else ""))
    L_ += ["", "## e. Timing and cost", "", "| source | arm | runs | wall_s mean / median / p90 | median / Stage A′ median (same tasks and arm) | unit elapsed median | cost mean | per 100 runs: cost, wall hours (parallel 4) |",
           "|---|---|---|---|---|---|---|---|"]
    for s, cell in rep["e_timing"].items():
        if s == "reference_dev_singles":
            continue
        for arm, t in cell.items():
            w = t["wall_s"]
            L_.append(f"| {s} | {arm} | {t['runs']} | {_f(w['mean'], 0)} / {_f(w['median'], 0)} / {_f(w['p90'], 0)} "
                      f"| {_f(t['median_wall_ratio_to_reference'], 2)} (n {t['reference_wall_s_same_tasks']['n']}) "
                      f"| {_f(t['unit_elapsed_s']['median'], 0)} | {_f(t['cost_usd']['mean'], 4)} | {_f(t['per_100_runs']['cost_usd'], 2)}, "
                      f"{_f(t['per_100_runs']['wall_hours_parallel_4'], 2)} |")
    L_.append("- reference wall_s, Stage A and A′ DEV singles: " + "; ".join(
        f"{arm} median {_f(x['median'], 0)}" for arm, x in rep["e_timing"].get("reference_dev_singles", {}).items()))
    L_ += ["", "## f. Program engagement", "", "| source | arm | runs | with executor calls | with hook calls | verified sub-calls per run (all / executor / hooks) | covered |",
           "|---|---|---|---|---|---|---|"]
    for s, cell in rep["f_engagement"].items():
        for arm, e in cell.items():
            L_.append(f"| {s} | {arm} | {e['runs']} | {e['runs_with_executor_calls']} | {e['runs_with_hook_calls']} "
                      f"| {_f(e['verified_subcalls_per_run'], 2)} / {_f(e['verified_subcalls_executor_per_run'], 2)} / "
                      f"{_f(e['verified_subcalls_hook_per_run'], 2)} | {_f(e['covered_share'])} |")
    L_ += ["", "## g. Stream track B (and S1 on the same tasks)", "",
           "| stream | task | cost | wall_s | base outcomes | runs by kind (runs, mean reward) | selected | derived | re-execution | programs vs start tree (selected tree) |",
           "|---|---|---|---|---|---|---|---|---|---|"]
    for name, s in rep["g_stream"].items():
        for t, x in (s.get("tasks") or {}).items():
            p = x.get("selected_tree_programs") or {}
            L_.append(f"| {name} | {t} | {_f(x['cost_usd'], 2)} | {_f(x['wall_s'], 0)} | {x['base_run_outcomes']} | "
                      + "; ".join(f"{k} {c['runs']}, {_f(c['mean_reward'], 2)}" for k, c in x["runs_by_kind"].items())
                      + f" | {x['selected_kind']} | {x['derived_candidate']} | {x['reexecution_outcomes']} | added "
                      f"{p.get('programs_added')}, edited {p.get('programs_edited')}, removed {p.get('programs_removed')}, "
                      f"hooks {p.get('hooks_policy')} |")
        if s.get("archive"):
            L_.append(f"- {name}: start tree {s['start_tree']}; archive {s['archive']['trees']} trees, "
                      f"{s['archive']['trees_with_program_edits']} with program edits, "
                      f"{s['archive']['trees_with_hooks_policy_edits']} with hooks policy edits")
    L_ += ["", "## h. Probe track C", "",
           "| source and locality | calls | infra errors | sub-calls per task | deadline refusal rate | determinable micro / semantic | fault-site accuracy (n) | same-change accuracy (n), balanced | triage on composites: records per call, reach |",
           "|---|---|---|---|---|---|---|---|---|"]
    for part in ("by_source_locality", "reference_stage_a_prime_dev_singles"):
        for g, c in (rep["h_probe"].get(part) or {}).items():
            a = c["accuracy"]
            L_.append(f"| {g} | {c['calls']} | {c['infra_errors']} | {_f(c['subcalls_per_task'], 1)} | {_f(c['deadline_refusal_rate'])} "
                      f"| {_f(c['determinable']['micro']['share'])} / {_f(c['determinable']['semantic']['share'])} "
                      f"| {_f(a['fault_site']['accuracy'])} ({a['fault_site']['labelled']}) | {_f(a['same_change']['accuracy'])} "
                      f"({a['same_change']['labelled']}), {_f(a['same_change']['balanced_accuracy'])} | {_f(c['records_per_call'], 2)}, {_f(c['reach'])} |")
    L_ += ["", "## i. Implications for Stage B (numbers; thresholds are the operator's)", "",
           "| decision | measurement | group | value | interval | threshold |", "|---|---|---|---|---|---|"]
    for row in rep["i_implications"]:
        L_.append(f"| {row['decision']} | {row['measurement']} | {row['group']} | {_f(row['value'])} | {_f(row['interval'])} | — |")
    return "\n".join(L_) + "\n"


def write_report(rep: Mapping[str, Any], ids: set[str], out: Path) -> tuple[Path, Path]:
    vocab = _source_vocabulary()
    md = render(rep)
    assert_content_free(rep, ids, vocab)
    assert_content_free([line for line in md.splitlines()], ids, vocab)
    out = Path(out)  # content-free (checked above): the report may live in the repository
    out.parent.mkdir(parents=True, exist_ok=True)
    js = out.with_suffix(".json")
    js.write_text(json.dumps(rep, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    out.write_text(md, encoding="utf-8")
    return out, js


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Pilot B analysis: content-free development-evidence report")
    ap.add_argument("--eval", action="append", default=None, help="evaluation directory with runs.jsonl (repeatable; default: "
                    "$PB/a1 and $PB/a2)")
    ap.add_argument("--probe", action="append", default=None, help="probe directory with probe_runs.jsonl (repeatable; default: "
                    "$PB/c)")
    ap.add_argument("--stream", default=DEFAULT_STREAM, help="the pilot-B stream directory (default: streams/pilot-b)")
    ap.add_argument("--labels", action="append", default=[], help="labels JSONL from `evoh lid-eval label` (optional; repeatable)")
    ap.add_argument("--addendum", default=DEFAULT_ADDENDUM, help="the pilot-B triples addendum (the triples' difficulty and recorded products; optional)")
    ap.add_argument("--ref-eval", action="append", default=None, help="reference evaluation directories (default: Stage A A4, "
                    "A5, A8 and Stage A' A'3)")
    ap.add_argument("--timing-ref-eval", action="append", default=None, help="evaluation directories whose run times on the "
                    "same tasks and arms the report compares with (default: Stage A' A'3)")
    ap.add_argument("--ref-stream", default=DEFAULT_REF_STREAM, help="the stream to compare with (default: Stage A's S1)")
    ap.add_argument("--ref-probe", default=DEFAULT_REF_PROBE, help="reference probe directory (default: Stage A' A'1)")
    ap.add_argument("--ref-labels", default=DEFAULT_REF_LABELS, help="labels of the reference probe directory")
    ap.add_argument("--iters", type=int, default=2000, help="bootstrap draws")
    ap.add_argument("--seed", type=int, default=LE.DEFAULT_SEED)
    ap.add_argument("--out", default=DEFAULT_OUT, help="the markdown report (default: pilot-b/report.md); the JSON report is "
                    "written beside it (.json)")
    args = ap.parse_args(argv)
    try:
        rep, ids = build_report(evals=args.eval if args.eval is not None else DEFAULT_EVALS,
                                probes=args.probe if args.probe is not None else DEFAULT_PROBES, stream=args.stream, labels=args.labels,
                                addendum=args.addendum, ref_evals=args.ref_eval if args.ref_eval is not None else DEFAULT_REF_EVALS,
                                ref_stream=args.ref_stream, ref_probe=args.ref_probe, ref_labels=args.ref_labels,
                                timing_ref_evals=args.timing_ref_eval if args.timing_ref_eval is not None else DEFAULT_TIMING_REF_EVALS,
                                iters=args.iters, seed=args.seed)
        md, js = write_report(rep, ids, Path(args.out))
    except ContentRefused as e:
        print(str(e), file=sys.stderr)
        return 2
    except Exception as e:  # never echo content: the exception's type and line only
        import traceback
        tb = traceback.extract_tb(e.__traceback__)[-1]
        print(f"error: {type(e).__name__} at {Path(tb.filename).name}:{tb.lineno}", file=sys.stderr)
        return 1
    print(md)
    print(js)
    return 0


if __name__ == "__main__":
    sys.exit(main())

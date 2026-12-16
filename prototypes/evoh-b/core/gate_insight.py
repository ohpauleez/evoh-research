"""Daily-model insight and the gate-to-daily-model transfer report (improve-gate-plan.md §6.8, §6.9).

The gate decides under the gate model (Luna by default). For each candidate the
gate presents (a final ``non_inferior``), and for a seeded random
``calibration_fraction`` of final ``insufficient`` or ``inferior`` candidates, the
insight replays ``insight_tasks x insight_trials x 2`` arms under the daily model
and profile. It is shown as data with its own receipt and **never changes the
level**. Every (gate model, daily model) pair is aggregated into a transfer report.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
from pathlib import Path
import statistics
import time
from typing import Any, Callable, Mapping, Sequence

from . import gate, harness_tree as HT

INSIGHT_SCHEMA = "evoh.daily_gate_insight/v1"
INSIGHT_RECEIPT_SCHEMA = "evoh.daily_gate_insight_receipt/v1"
HEADROOM = 0.9
AGREEMENT_MIN_PAIRS = 10
SLOPE_MIN_PAIRS = 15


@dataclass(frozen=True)
class InsightSettings:
    model: str | None = None
    profile: str = gate.DEFAULT_GATE_PROFILE
    tasks: int = 20
    trials: int = 1
    calibration_fraction: float = 0.2
    enabled: bool = True

    def __post_init__(self) -> None:
        if type(self.tasks) is not int or not 1 <= self.tasks <= 100:
            raise ValueError("[recommendations] insight_tasks must be 1..100")
        if type(self.trials) is not int or not 1 <= self.trials <= 10:
            raise ValueError("[recommendations] insight_trials must be 1..10")
        if (isinstance(self.calibration_fraction, bool) or not isinstance(self.calibration_fraction, (int, float))
                or not 0 <= self.calibration_fraction <= 1):
            raise ValueError("[recommendations] calibration_fraction must be in [0, 1]")
        if type(self.enabled) is not bool:
            raise ValueError("[recommendations] insight_enabled must be true or false")
        if self.model is not None:
            from .config import ModelRef

            ModelRef.parse(self.model)

    @classmethod
    def from_settings(cls, settings: Mapping[str, Any], *, default_profile: str) -> "InsightSettings":
        model = settings.get("insight_model")
        return cls(model=str(model) if model else None,
                   profile=str(settings.get("insight_profile") or default_profile),
                   tasks=int(settings.get("insight_tasks", 20)), trials=int(settings.get("insight_trials", 1)),
                   calibration_fraction=float(settings.get("calibration_fraction", 0.2)),
                   enabled=bool(settings.get("insight_enabled", True)))


def calibration_draw(candidate_hash: str, baseline_hash: str) -> float:
    """A reproducible uniform draw in [0, 1) seeded by ``digest(candidate hash, baseline hash)``."""
    return int(gate.digest([candidate_hash, baseline_hash])[:13], 16) / 16 ** 13


def insight_purpose(record: Mapping[str, Any], settings: InsightSettings) -> str | None:
    """``presented`` for a final non_inferior gate; ``calibration`` for the seeded fraction of the rest."""
    if record.get("schema") != gate.SCHEMA or record.get("state") != "final":
        return None
    level = record.get("evidence_level")
    if level == "non_inferior":
        return "presented"
    if level in ("insufficient", "inferior"):
        draw = calibration_draw(str(record["tree_hash"]), str(record["baseline_tree_hash"]))
        return "calibration" if draw < settings.calibration_fraction else None
    return None


def _gate_view(record: Mapping[str, Any]) -> dict[str, Any]:
    estimate = record.get("estimate") or {}
    return {"gate_evaluation_id": record.get("gate_evaluation_id"), "level": record.get("evidence_level"),
            "gate_model": record.get("gate_model"), "gate_profile": record.get("gate_profile"),
            "estimate": estimate.get("mean"), "lower_95": estimate.get("lower_95"), "n": estimate.get("n")}


def insight_key(*, gate_record: Mapping[str, Any], identities: Sequence[Sequence[str]], settings: InsightSettings,
                context: gate.GateContext, cfg: gate.GateConfig) -> tuple[str, dict[str, Any]]:
    """The insight's evidence key: trees, insight model and profile, identity, its task prefix, trials, the gate."""
    parts = {"candidate_hash": gate_record["tree_hash"], "baseline_hash": gate_record["baseline_tree_hash"],
             "insight_model": settings.model, "insight_profile": settings.profile,
             "execution_identity": context.identity, "pool_order_digest": gate.digest([list(i) for i in identities[:settings.tasks]]),
             "trials": settings.trials, "gate_evaluation_id": gate_record["gate_evaluation_id"],
             "timeout_s": cfg.timeout_s, "step_cap": cfg.step_cap}
    return gate.digest(parts), parts


def run_insight(*, gate_record: Mapping[str, Any], tree: Mapping[str, str], baseline_tree: Mapping[str, str] | None,
                task_pool: Sequence[Mapping[str, Any]], runner: gate.ReplayRunner | None, context: gate.GateContext,
                settings: InsightSettings, config: gate.GateConfig | None = None,
                should_stop: Callable[[], bool] | None = None, now: float | None = None) -> dict[str, Any] | None:
    """Run (or resume) the daily-model insight for one final gate; None when none is due.

    Uses the first ``insight_tasks`` tasks of the gate's pool order and the shared
    baseline cache under the insight model and profile. Replays use an empty
    run-local memory, as gate replays do. Budget or job stops leave it
    ``continuing``; a finished insight is immutable and has its own receipt.
    """
    cfg = config or gate.GateConfig()
    purpose = insight_purpose(gate_record, settings)
    if purpose is None:
        return None
    candidate, baseline = dict(tree), dict(baseline_tree or {})
    hashes = {"baseline": HT.tree_fingerprint(baseline), "candidate": HT.tree_fingerprint(candidate)}
    if hashes["candidate"] != gate_record.get("tree_hash") or hashes["baseline"] != gate_record.get("baseline_tree_hash"):
        raise ValueError("insight trees differ from the gate record")
    order = gate.pool_order(task_pool, repository_key=context.repository_key, baseline_hash=hashes["baseline"],
                            limit=max(settings.tasks, len(gate_record.get("pool_order") or ())))
    if order["tasks"][:len(gate_record["pool_order"])] != list(gate_record["pool_order"]):
        raise ValueError("the configured pool changed since the gate; the insight needs the gate's pool order")
    tasks = order["tasks"][:settings.tasks]
    key, parts = insight_key(gate_record=gate_record, identities=order["identities"], settings=settings,
                             context=context, cfg=cfg)
    stamp = time.time() if now is None else now
    record: dict[str, Any] = {
        "schema": INSIGHT_SCHEMA, "insight_id": "insight-" + key[:32], "key_parts": parts, "purpose": purpose,
        "calibration": purpose == "calibration", "presented": purpose == "presented",
        "gate": _gate_view(gate_record), "model": settings.model, "profile": settings.profile,
        "tasks": tasks, "trials": settings.trials, "tree_hash": hashes["candidate"], "baseline_tree_hash": hashes["baseline"],
        "never_changes_level": True, "created_at": stamp}
    directory = Path(context.root) / "insights" / key[:32]
    existing = gate._read_record(directory / "record.json")
    if existing is not None and existing.get("status") in ("final", "skipped") and existing.get("insight_id") == record["insight_id"]:
        return existing
    if not settings.enabled or not settings.model:
        note = "insight_disabled" if not settings.enabled else "insight_model_not_configured"
        return _finish(directory, {**record, "status": "skipped", "note": note, "runs": []}, context)
    if runner is None:
        return {**record, "status": "not_started", "note": "no_replay_runner", "runs": []}
    cache = gate.BaselineCache(context.root, baseline_hash=hashes["baseline"], model=settings.model,
                               profile=settings.profile, execution_identity=context.identity,
                               timeout_s=cfg.timeout_s, step_cap=cfg.step_cap, refs=order["refs"])
    with gate._exclusive(directory / ".lock") as owned:
        if not owned:
            return {**record, "status": "continuing", "note": "busy", "runs": []}
        rows = gate.read_jsonl(directory / "runs.jsonl")
        done = {(r["task_id"], r["arm"], r["trial"]) for r in rows}
        by_task = {r["task_id"]: r for r in order["rows"]}
        trees = {"baseline": baseline, "candidate": candidate}
        stop = None
        for index, tid in enumerate(tasks):
            for trial in range(settings.trials):
                for arm in (gate.ARMS if (index + trial) % 2 == 0 else gate.ARMS[::-1]):
                    if (tid, arm, trial) in done:
                        continue
                    if should_stop is not None and should_stop():
                        stop = "job_stopped"
                        break
                    cached = cache.get(tid, trial) if arm == "baseline" else None
                    if cached is not None:
                        row = {**{k: cached[k] for k in ("run_id", "score", "completed", "cost_usd", "artifact", "at") if k in cached},
                               "task_id": tid, "arm": arm, "trial": trial, "tree_hash": hashes[arm], "split": "DEV",
                               "model": settings.model, "profile": settings.profile, "source": "baseline_cache"}
                    else:
                        try:
                            row = gate.replay(runner, task=by_task[tid], tree=trees[arm], arm=arm, trial=trial,
                                              cfg=cfg, model=settings.model, profile=settings.profile,
                                              purpose="insight", run_root=directory / "runs",
                                              exposure_root=context.root, evidence_key=key, tree_hash=hashes[arm])
                        except gate.BudgetExhausted:
                            stop = "budget"
                            break
                        if arm == "baseline":
                            cache.put(row)
                    gate.append_jsonl(directory / "runs.jsonl", row)
                    rows.append(row)
                    done.add((tid, arm, trial))
                if stop:
                    break
            if stop:
                break
        if stop:
            progress = {**record, "status": "continuing", "note": stop, "runs": rows}
            gate.write_private_json(directory / "record.json", progress)
            return progress
        return _finish(directory, {**record, **measure(rows, tasks, settings), "runs": rows}, context)


def measure(rows: Sequence[Mapping[str, Any]], tasks: Sequence[str], settings: InsightSettings) -> dict[str, Any]:
    """Estimate, 90% interval, flag, arm means and MDE of a completed insight."""
    scores = gate.task_scores(rows, tasks)
    deltas, base_means, cand_means = [], [], []
    for tid in tasks:
        base = [s for s in scores[tid]["baseline"].values() if s is not None]
        cand = [s for s in scores[tid]["candidate"].values() if s is not None]
        if base and cand:
            deltas.append(statistics.fmean(cand) - statistics.fmean(base))
            base_means.append(statistics.fmean(base))
            cand_means.append(statistics.fmean(cand))
    stats = gate.interval(deltas)
    if not deltas:
        return {"status": "final", "flag": "unclear", "note": "no_completed_pairs", "estimate": None,
                "interval_90": None, "n": 0, "baseline_mean": None, "candidate_mean": None, "mde": None}
    baseline_mean, candidate_mean = statistics.fmean(base_means), statistics.fmean(cand_means)
    # The paired SD of the per-task differences; with one trial the baseline-rate formula of the gate's MDE is 0.
    sd = statistics.stdev(deltas) if len(deltas) >= 2 else math.sqrt(
        statistics.fmean([2 * p * (1 - p) / settings.trials for p in base_means]))
    normal = statistics.NormalDist()
    detectable = (normal.inv_cdf(0.95) + normal.inv_cdf(gate.POWER)) * sd / math.sqrt(len(deltas))
    low_high = stats["interval_90"]
    flag = "unclear"
    if low_high is not None and low_high[1] < 0:
        flag = "harm"
    elif low_high is not None and low_high[0] > 0:
        flag = "help"
    out = {"status": "final", "flag": flag, "note": "", "estimate": stats["mean"], "interval_90": low_high,
           "n": len(deltas), "baseline_mean": round(baseline_mean, 6), "candidate_mean": round(candidate_mean, 6),
           "mde": round(detectable, 6)}
    if baseline_mean >= HEADROOM and candidate_mean >= HEADROOM:
        out.update(status="skipped", flag=None, note="little_headroom_for_daily_model")
    return out


def _finish(directory: Path, record: dict[str, Any], context: gate.GateContext) -> dict[str, Any]:
    gate.write_private_json(directory / "record.json", record)
    gate.write_private_json(directory / "receipt.json", gate.issue_receipt(record, context.receipt_key,
                                                                          schema=INSIGHT_RECEIPT_SCHEMA, id_field="insight_id"))
    return record


def verify_insight(record: Mapping[str, Any] | None, receipt: Mapping[str, Any] | None, key_path: Path) -> bool:
    return (isinstance(record, Mapping) and record.get("schema") == INSIGHT_SCHEMA
            and gate.verify_receipt(record, receipt, key_path, schema=INSIGHT_RECEIPT_SCHEMA, id_field="insight_id"))


def load_insight(root: Path, insight_id: str) -> tuple[dict[str, Any], dict[str, Any]] | None:
    directory = Path(root) / "insights" / str(insight_id).removeprefix("insight-")
    try:
        return gate.load_evidence(directory)
    except (OSError, ValueError):
        return None


def summary(record: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(record, Mapping):
        return None
    return {k: record.get(k) for k in ("insight_id", "status", "note", "purpose", "model", "profile", "flag", "estimate",
                                        "interval_90", "n", "baseline_mean", "candidate_mean", "mde")}


# ── transfer report ─────────────────────────────────────────────────────────────────────────


def wilson(successes: int, n: int, z: float = 1.6448536269514722) -> list[float]:
    """Wilson score interval (90% by default) for a binomial proportion."""
    if n <= 0:
        return [0.0, 1.0]
    p = successes / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return [round(max(0.0, centre - half), 6), round(min(1.0, centre + half), 6)]


def _sign(x: float) -> int:
    return (x > 1e-12) - (x < -1e-12)


def pair_statistics(pairs: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Direction agreement (>= 10 pairs) and the OLS slope of insight on gate estimate (>= 15 pairs)."""
    n = len(pairs)
    out: dict[str, Any] = {"pairs": n, "calibration_pairs": sum(bool(p.get("calibration")) for p in pairs),
                           "agreement": None, "slope": None}
    if n >= AGREEMENT_MIN_PAIRS:
        agree = sum(_sign(p["gate_estimate"]) == _sign(p["insight_estimate"]) for p in pairs)
        out["agreement"] = {"agree": agree, "n": n, "rate": round(agree / n, 6), "interval_90": wilson(agree, n),
                            "method": "wilson"}
    else:
        out["agreement_needs"] = AGREEMENT_MIN_PAIRS
    if n >= SLOPE_MIN_PAIRS:
        xs = [float(p["gate_estimate"]) for p in pairs]
        ys = [float(p["insight_estimate"]) for p in pairs]
        mx, my = statistics.fmean(xs), statistics.fmean(ys)
        sxx = sum((x - mx) ** 2 for x in xs)
        if sxx > 0:
            slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
            intercept = my - slope * mx
            residual = sum((y - intercept - slope * x) ** 2 for x, y in zip(xs, ys)) / (n - 2)
            se = math.sqrt(residual / sxx)
            half = gate.t_quantile(0.95, n - 2) * se
            out["slope"] = {"slope": round(slope, 6), "intercept": round(intercept, 6), "se": round(se, 6),
                            "interval_90": [round(slope - half, 6), round(slope + half, 6)],
                            "note": "measurement error in the gate estimate biases this slope toward 0"}
        else:
            out["slope"] = {"slope": None, "note": "gate estimates do not vary"}
    else:
        out["slope_needs"] = SLOPE_MIN_PAIRS
    return out


def transfer_report(data_root: Path, *, repository_root: Path | None = None) -> dict[str, Any]:
    """Every gate/daily-model pair with a finished, receipted insight, grouped by model pair."""
    key_path = gate.receipt_key_path(data_root)
    roots = [Path(repository_root)] if repository_root is not None else sorted(Path(data_root).glob("repos/*/recommendations"))
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for root in roots:
        for path in sorted(root.glob("insights/*/record.json")):
            try:
                record, receipt = gate.load_evidence(path)
            except (OSError, ValueError):
                continue
            if not verify_insight(record, receipt, key_path) or record.get("status") != "final":
                continue
            view = record.get("gate") or {}
            if view.get("estimate") is None or record.get("estimate") is None:
                continue
            pair = {"insight_id": record["insight_id"], "gate_evaluation_id": view.get("gate_evaluation_id"),
                    "level": view.get("level"), "presented": bool(record.get("presented")),
                    "calibration": bool(record.get("calibration")), "gate_estimate": view["estimate"],
                    "gate_lower_95": view.get("lower_95"), "insight_estimate": record["estimate"],
                    "insight_interval_90": record.get("interval_90"), "insight_flag": record.get("flag"),
                    "repository": root.parent.name}
            groups.setdefault((str(view.get("gate_model")), str(record.get("model"))), []).append(pair)
    report = []
    for (gate_model, insight_model), pairs in sorted(groups.items()):
        report.append({"gate_model": gate_model, "insight_model": insight_model, **pair_statistics(pairs),
                       "rows": pairs[-200:]})
    return {"schema": "evoh.daily_gate_transfer/v1", "groups": report, "line": status_line(report)}


def status_line(groups: Sequence[Mapping[str, Any]]) -> str:
    """One line for /evoh-status."""
    if not groups:
        return "Gate transfer: no gate/daily-model pairs yet"
    parts = []
    for g in groups:
        text = f"{_short(g['gate_model'])}→{_short(g['insight_model'])}: {g['pairs']} pairs"
        if g.get("agreement"):
            low, high = g["agreement"]["interval_90"]
            text += f", direction agreement {g['agreement']['rate']:.2f} [{low:.2f}, {high:.2f}]"
        else:
            text += f" (agreement needs {AGREEMENT_MIN_PAIRS})"
        if g.get("slope") and g["slope"].get("slope") is not None:
            text += f", slope {g['slope']['slope']:.2f}"
        parts.append(text)
    return "Gate transfer: " + "; ".join(parts)


def _short(model: str) -> str:
    return str(model).split("/")[-1]

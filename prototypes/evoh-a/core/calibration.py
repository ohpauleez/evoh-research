"""Stage 1 difficulty banding and controlled-stream executor selection (§7.4, Operator Decisions 1 & 2).

Updated per 2026-12-04 decisions:
- Compares executor variants strictly on the **paired task subset** (tasks run by every variant).
- Maximizes **band share** (`band / total` — tasks with headroom where harness edits can change outcomes)
  within `max_mean_wall_s`, rather than `band + hard` (which wrongly rewards a weaker executor that fails everything).
- Held-out assignment is frozen AFTER Stage 1 calibration (calibration runs stock H0 with zero learning).
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Mapping, Sequence


@dataclass(frozen=True)
class CalibrationRun:
    task_id: str
    executor_variant: str
    passed: bool
    wall_seconds: float
    steps: int


@dataclass(frozen=True)
class VariantSummary:
    executor_variant: str
    total_tasks: int
    paired_tasks: int
    trivial: int
    band: int
    hard: int
    band_share: float
    band_plus_hard_share: float
    median_wall_seconds: float
    mean_wall_seconds: float


@dataclass(frozen=True)
class ExecutorSelection:
    chosen_variant: str
    reason: str
    paired_task_ids: tuple[str, ...]
    summaries: tuple[VariantSummary, ...]
    task_bands: Mapping[str, str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "chosen_variant": self.chosen_variant,
            "reason": self.reason,
            "paired_task_ids": list(self.paired_task_ids),
            "summaries": [asdict(s) for s in self.summaries],
            "task_bands": dict(sorted(self.task_bands.items())),
        }


def classify_task_band(
    runs: Sequence[CalibrationRun],
    *,
    trivial_max_wall_s: float = 90.0,
    trivial_max_steps: int = 20,
) -> str:
    """Assign `trivial`, `band`, or `hard` from 2 stock runs of one task (§7.4.3)."""
    if not runs:
        raise ValueError("at least one calibration run is required")
    passes = sum(1 for r in runs if r.passed)
    if passes == 0:
        return "hard"
    if passes == len(runs):
        if all(r.wall_seconds <= trivial_max_wall_s and r.steps <= trivial_max_steps for r in runs):
            return "trivial"
        return "band"
    return "band"


def select_controlled_executor(
    runs: Sequence[CalibrationRun],
    *,
    max_mean_wall_s: float = 300.0,
    trivial_max_wall_s: float = 90.0,
    trivial_max_steps: int = 20,
    require_paired: bool = True,
) -> ExecutorSelection:
    """Choose the controlled-stream executor variant maximizing **band share** on the paired task subset."""
    by_variant: dict[str, dict[str, list[CalibrationRun]]] = {}
    for run in runs:
        by_variant.setdefault(run.executor_variant, {}).setdefault(run.task_id, []).append(run)

    if not by_variant:
        raise ValueError("no calibration runs provided")

    # Compute paired task intersection across all variants (Operator Decision 2)
    task_sets = [set(tmap.keys()) for tmap in by_variant.values()]
    paired_ids = tuple(sorted(set.intersection(*task_sets))) if len(task_sets) > 1 else tuple(sorted(task_sets[0]))
    if len(by_variant) > 1 and require_paired and not paired_ids:
        raise ValueError("calibration variants have zero overlapping paired tasks; cannot compare fairly")

    summaries: list[VariantSummary] = []
    bands_by_variant: dict[str, dict[str, str]] = {}
    for variant, tasks_map in sorted(by_variant.items()):
        all_bands: dict[str, str] = {}
        for tid, truns in sorted(tasks_map.items()):
            all_bands[tid] = classify_task_band(
                truns, trivial_max_wall_s=trivial_max_wall_s, trivial_max_steps=trivial_max_steps
            )
        bands_by_variant[variant] = all_bands

        eval_tids = paired_ids if paired_ids else tuple(sorted(tasks_map.keys()))
        eval_walls: list[float] = []
        for tid in eval_tids:
            eval_walls.extend(r.wall_seconds for r in tasks_map[tid])

        paired_n = len(eval_tids)
        trivial = sum(1 for tid in eval_tids if all_bands[tid] == "trivial")
        band = sum(1 for tid in eval_tids if all_bands[tid] == "band")
        hard = sum(1 for tid in eval_tids if all_bands[tid] == "hard")
        walls_sorted = sorted(eval_walls)
        mid = len(walls_sorted) // 2
        median_w = (
            walls_sorted[mid]
            if len(walls_sorted) % 2 == 1
            else (walls_sorted[mid - 1] + walls_sorted[mid]) / 2.0
        )
        summaries.append(
            VariantSummary(
                executor_variant=variant,
                total_tasks=len(all_bands),
                paired_tasks=paired_n,
                trivial=trivial,
                band=band,
                hard=hard,
                band_share=round(band / paired_n, 4) if paired_n else 0.0,
                band_plus_hard_share=round((band + hard) / paired_n, 4) if paired_n else 0.0,
                median_wall_seconds=round(median_w, 3),
                mean_wall_seconds=round(sum(eval_walls) / len(eval_walls), 3) if eval_walls else 0.0,
            )
        )

    feasible = [s for s in summaries if s.mean_wall_seconds <= max_mean_wall_s]
    pool = feasible if feasible else summaries
    # Maximize band_share (headroom where edits can improve outcomes), tie-break by lower latency
    chosen = max(pool, key=lambda s: (s.band_share, -s.mean_wall_seconds, s.executor_variant))
    reason = (
        f"highest paired band share ({chosen.band_share:.2%} on {chosen.paired_tasks} paired tasks) "
        f"within latency budget (mean {chosen.mean_wall_seconds:.1f}s <= {max_mean_wall_s:.1f}s)"
        if feasible
        else f"no variant met latency cap {max_mean_wall_s:.1f}s; selected highest band share ({chosen.executor_variant})"
    )
    return ExecutorSelection(
        chosen_variant=chosen.executor_variant,
        reason=reason,
        paired_task_ids=paired_ids,
        summaries=tuple(summaries),
        task_bands=bands_by_variant[chosen.executor_variant],
    )

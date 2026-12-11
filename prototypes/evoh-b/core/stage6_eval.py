"""Stage 6 HB Final Single-Use Confirmatory Evaluation Runner (§16.2, §17.2, P10, P13).

Enforces:
- P13 generic-component freeze & V/F fix-identifier hygiene BEFORE any VAULT/prospective run.
- P10 single-use VAULT accounting via `ExposureLedger.record_vault_final_use` (never re-runnable).
- Full §16.2 comparator suite (`stock`, `repeated_sampling`, `best_of_n_t0`, `continuation_s`,
  `same_facts_retry`, `h2_code_faithful`, `h2_adapted`, `b_full`).
- `(repository, group_id)` cluster-bootstrap effect sizes and paired-difference confidence intervals.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import random
from typing import Any, Callable, Mapping, Sequence

from .assignment import ExposureLedger
from .records import SplitKind, utc_now_iso
from .verifiers import verify_p13_generic_hygiene


STANDARD_COMPARATORS: tuple[str, ...] = (
    "stock",
    "repeated_sampling",
    "best_of_n_t0",
    "continuation_s",
    "same_facts_retry",
    "h2_code_faithful",
    "h2_adapted",
    "b_full",
)


@dataclass(frozen=True)
class FinalTaskSpec:
    task_id: str
    group_id: str
    repository: str
    block_id: str
    split: SplitKind  # VAULT or PROSPECTIVE
    as_of_snapshot_id: str
    restricted_fix_identifiers: tuple[str, ...] = ()


@dataclass(frozen=True)
class FinalArmObservation:
    task_id: str
    group_id: str
    repository: str
    arm: str
    replicate: int
    passed_final: bool
    normalized_cost: float
    wall_seconds: float


ArmRunnerFn = Callable[[FinalTaskSpec, str, int], FinalArmObservation]


def _cluster_paired_diff_ci(
    pairs_by_cluster: Mapping[tuple[str, str], Sequence[float]],
    *,
    n_boot: int = 400,
    seed: int = 61,
) -> tuple[float, float]:
    clusters = [c for c, vals in pairs_by_cluster.items() if vals]
    if not clusters:
        return (0.0, 0.0)
    if len(clusters) == 1:
        m = sum(pairs_by_cluster[clusters[0]]) / len(pairs_by_cluster[clusters[0]])
        return (round(m, 4), round(m, 4))
    rng = random.Random(seed)
    means: list[float] = []
    for _ in range(n_boot):
        picked: list[float] = []
        for _ in range(len(clusters)):
            picked.extend(pairs_by_cluster[clusters[rng.randrange(len(clusters))]])
        means.append(sum(picked) / len(picked))
    means.sort()
    return (round(means[int(0.025 * (n_boot - 1))], 4), round(means[int(0.975 * (n_boot - 1))], 4))


def run_stage6_final_evaluation(
    *,
    protocol_id: str,
    tasks: Sequence[FinalTaskSpec],
    arms: Sequence[str] = STANDARD_COMPARATORS,
    replicates: int = 2,
    generic_component_texts: Mapping[str, str],
    exposure_ledger: ExposureLedger,
    arm_runner: ArmRunnerFn,
    seed: int = 61,
) -> dict[str, Any]:
    """Run single-use Stage 6 final confirmatory evaluation enforcing P10 and P13."""
    for t in tasks:
        if t.split not in (SplitKind.VAULT, SplitKind.PROSPECTIVE):
            raise ValueError(
                f"Stage 6 final evaluation accepts only VAULT/PROSPECTIVE tasks, got {t.split.value} for {t.task_id}"
            )

    # 1. P13: Freeze generic components & verify ZERO V/F fix-identifier contamination BEFORE running!
    restricted_ids = sorted({ident for t in tasks for ident in t.restricted_fix_identifiers})
    p13 = verify_p13_generic_hygiene(generic_component_texts, restricted_fix_identifiers=restricted_ids)
    if not p13.passed:
        raise RuntimeError(f"P13 freeze hygiene failed before Stage 6 evaluation: {p13.detail}")

    # 1b. P10 (Tier A1): Check VAULT single-use BEFORE running any arm!
    vault_groups = sorted({t.group_id for t in tasks if t.split == SplitKind.VAULT})
    exposure_ledger.assert_vault_unused(vault_groups)

    freeze_digest = hashlib.sha256(
        "\n".join(f"{k}:{v}" for k, v in sorted(generic_component_texts.items())).encode("utf-8")
    ).hexdigest()

    # 2. Execute all arms × tasks × replicates
    observations: dict[str, list[FinalArmObservation]] = {a: [] for a in arms}
    for task in tasks:
        for arm in arms:
            for rep in range(1, replicates + 1):
                obs = arm_runner(task, arm, rep)
                observations[arm].append(obs)

    # 3. Record single-use VAULT consumption in ExposureLedger (P10)
    ts = utc_now_iso()
    b_full_rate = (
        sum(1.0 for o in observations.get("b_full", ()) if o.passed_final) / max(1, len(observations.get("b_full", ())))
    )
    h2_rate = (
        sum(1.0 for o in observations.get("h2_code_faithful", ()) if o.passed_final)
        / max(1, len(observations.get("h2_code_faithful", ())))
    )
    for vg in vault_groups:
        exposure_ledger.record_vault_final_use(
            vg,
            decision_id=f"stage6-final:{protocol_id}",
            observed_delta=round(b_full_rate - h2_rate, 4),
            timestamp=ts,
        )

    # 4. Aggregate arm metrics + paired-difference CIs vs `h2_code_faithful` and `stock`
    arm_summaries: dict[str, dict[str, Any]] = {}
    for arm in arms:
        obs_list = observations[arm]
        n = max(1, len(obs_list))
        by_cluster: dict[tuple[str, str], list[float]] = {}
        for o in obs_list:
            by_cluster.setdefault((o.repository, o.group_id), []).append(1.0 if o.passed_final else 0.0)
        arm_summaries[arm] = {
            "observations": len(obs_list),
            "pass_rate": round(sum(1.0 for o in obs_list if o.passed_final) / n, 4),
            "pass_rate_ci": list(_cluster_paired_diff_ci(by_cluster, seed=seed)),
            "mean_cost": round(sum(o.normalized_cost for o in obs_list) / n, 4),
            "mean_wall_seconds": round(sum(o.wall_seconds for o in obs_list) / n, 4),
        }

    paired_contrasts: dict[str, dict[str, Any]] = {}
    if "b_full" in observations:
        b_map = {(o.task_id, o.replicate): o for o in observations["b_full"]}
        for ref_arm in ("h2_code_faithful", "stock", "same_facts_retry", "best_of_n_t0"):
            if ref_arm not in observations:
                continue
            diffs_by_cluster: dict[tuple[str, str], list[float]] = {}
            all_diffs: list[float] = []
            for o in observations[ref_arm]:
                bo = b_map.get((o.task_id, o.replicate))
                if bo is None:
                    continue
                d = (1.0 if bo.passed_final else 0.0) - (1.0 if o.passed_final else 0.0)
                all_diffs.append(d)
                diffs_by_cluster.setdefault((o.repository, o.group_id), []).append(d)
            paired_contrasts[f"b_full_minus_{ref_arm}"] = {
                "mean_delta": round(sum(all_diffs) / max(1, len(all_diffs)), 4),
                "ci": list(_cluster_paired_diff_ci(diffs_by_cluster, seed=seed + 7)),
            }

    return {
        "protocol_id": protocol_id,
        "p13_freeze_passed": True,
        "generic_freeze_sha256": freeze_digest,
        "vault_groups_consumed": vault_groups,
        "prospective_tasks": sum(1 for t in tasks if t.split == SplitKind.PROSPECTIVE),
        "replicates": replicates,
        "arms": arm_summaries,
        "paired_contrasts": paired_contrasts,
    }

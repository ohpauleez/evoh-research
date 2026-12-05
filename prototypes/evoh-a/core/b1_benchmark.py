"""Stage 3a Offline B1 Benchmark & Intervention Ground Truth (§16.4, §16.5).

Phase 3 statistical & anti-gaming fixes:
- Enforces `replicates >= 2` (default 5) and uses **unpaired two-sample bootstrap** (resampling
  `with_edit` and `without_edit` independently) so ground-truth labels NEVER depend on list order.
- Prevents constant-abstention gaming: separates `decisive_attribution_accuracy` and
  `decisive_brier_score` (over `helped`, `hurt`, `no_effect`) from `confounded_abstention_rate`.
- Reports unaudited audit metrics as `None` (never defaulting entailment error to `0.0` or
  recall/factual accuracy to `1.0` when 0 items were audited).
- Provides `run_intervention_ablation` to execute real leave-one-out (`candidate - edit_i`) or
  single-edit (`base + edit_i`) harness trees through `OpencodeV2Substrate` + hidden evaluator.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import random
import time
from typing import Any, Callable, Mapping, Sequence

from .b1_analyzer import B1Analyzer, EvidenceBundle
from . import harness_tree as HT
from .records import AttributionRow, ContrastReport
from .substrate_v2 import OpencodeV2Substrate, RunView


@dataclass(frozen=True)
class ReplicateOutcome:
    """One replicated execution outcome for leave-one-out or single-edit intervention ground truth."""

    passed_hidden: bool
    steps: int
    t0_passed: bool


@dataclass(frozen=True)
class InterventionGroundTruth:
    """Ground-truth marginal effect of one edit from replicated interventions (§16.4)."""

    edit_id: str
    mode: str  # "leave_one_out" | "single_edit"
    replicates: int
    pass_rate_delta: float
    pass_rate_ci: tuple[float, float]
    step_delta: float
    step_ci: tuple[float, float]
    t0_delta: float
    label: str  # "helped" | "hurt" | "no_effect" | "confounded"


def _unpaired_two_sample_ci_bootstrap(
    a: Sequence[float],
    b: Sequence[float],
    *,
    n_boot: int = 500,
    seed: int = 17,
) -> tuple[float, float]:
    """Permutation-invariant two-sample bootstrap CI for `mean(a) - mean(b)`."""
    if not a or not b:
        return (0.0, 0.0)
    rng = random.Random(seed)
    na, nb = len(a), len(b)
    sa_sorted = sorted(a)
    sb_sorted = sorted(b)
    diffs: list[float] = []
    for _ in range(n_boot):
        ma = sum(sa_sorted[rng.randrange(na)] for _ in range(na)) / na
        mb = sum(sb_sorted[rng.randrange(nb)] for _ in range(nb)) / nb
        diffs.append(ma - mb)
    diffs.sort()
    lo = diffs[int(0.025 * (n_boot - 1))]
    hi = diffs[int(0.975 * (n_boot - 1))]
    return (round(lo, 4), round(hi, 4))


def compute_intervention_ground_truth(
    *,
    edit_id: str,
    with_edit: Sequence[ReplicateOutcome],
    without_edit: Sequence[ReplicateOutcome],
    mode: str = "leave_one_out",
    neutral_pass_band: float = 0.15,
    neutral_step_band: float = 1.5,
    min_replicates: int = 2,
    seed: int = 17,
) -> InterventionGroundTruth:
    """Compute order-invariant unpaired pass-rate & effort intervention ground truth (§16.4)."""
    if mode not in ("leave_one_out", "single_edit"):
        raise ValueError(f"invalid intervention mode {mode!r}")
    if len(with_edit) < min_replicates or len(without_edit) < min_replicates:
        raise ValueError(
            f"intervention ground truth requires >= {min_replicates} replicates in both arms "
            f"(got {len(with_edit)} vs {len(without_edit)})"
        )

    pass_w = [1.0 if r.passed_hidden else 0.0 for r in with_edit]
    pass_wo = [1.0 if r.passed_hidden else 0.0 for r in without_edit]
    step_w = [float(r.steps) for r in with_edit]
    step_wo = [float(r.steps) for r in without_edit]
    t0_w = [1.0 if r.t0_passed else 0.0 for r in with_edit]
    t0_wo = [1.0 if r.t0_passed else 0.0 for r in without_edit]

    mean_pass = (sum(pass_w) / len(pass_w)) - (sum(pass_wo) / len(pass_wo))
    mean_step = (sum(step_w) / len(step_w)) - (sum(step_wo) / len(step_wo))
    mean_t0 = (sum(t0_w) / len(t0_w)) - (sum(t0_wo) / len(t0_wo))
    pass_ci = _unpaired_two_sample_ci_bootstrap(pass_w, pass_wo, seed=seed)
    step_ci = _unpaired_two_sample_ci_bootstrap(step_w, step_wo, seed=seed + 1)

    if pass_ci[0] > 0.0 or (pass_ci[0] >= 0.0 and step_ci[1] < -neutral_step_band):
        label = "helped"
    elif pass_ci[1] < 0.0 or (pass_ci[1] <= 0.0 and step_ci[0] > neutral_step_band):
        label = "hurt"
    elif (
        abs(pass_ci[0]) <= neutral_pass_band
        and abs(pass_ci[1]) <= neutral_pass_band
        and abs(step_ci[0]) <= neutral_step_band
        and abs(step_ci[1]) <= neutral_step_band
    ):
        label = "no_effect"
    else:
        label = "confounded"

    return InterventionGroundTruth(
        edit_id=edit_id,
        mode=mode,
        replicates=min(len(with_edit), len(without_edit)),
        pass_rate_delta=round(mean_pass, 4),
        pass_rate_ci=pass_ci,
        step_delta=round(mean_step, 4),
        step_ci=step_ci,
        t0_delta=round(mean_t0, 4),
        label=label,
    )


def run_intervention_ablation(
    *,
    task_id: str,
    edit_id: str,
    component: str,
    base_tree: HT.Tree,
    candidate_tree: HT.Tree,
    substrate: OpencodeV2Substrate,
    hidden_pass_fn: Callable[[RunView], bool],
    runs_root: Path,
    mode: str = "leave_one_out",
    replicates: int = 5,
) -> InterventionGroundTruth:
    """Execute real leave-one-out (`candidate - edit_i`) or single-edit (`base + edit_i`) ablations (§16.4)."""
    if mode == "leave_one_out":
        tree_with = dict(candidate_tree)
        tree_without = dict(candidate_tree)
        if component in base_tree:
            tree_without[component] = base_tree[component]
        else:
            tree_without.pop(component, None)
    elif mode == "single_edit":
        tree_without = dict(base_tree)
        tree_with = dict(base_tree)
        if component in candidate_tree:
            tree_with[component] = candidate_tree[component]
        else:
            tree_with.pop(component, None)
    else:
        raise ValueError(f"unsupported ablation mode {mode!r}")

    inst_w = substrate.materialise(tree_with, label=f"ablate-with-{edit_id[:8]}")
    inst_wo = substrate.materialise(tree_without, label=f"ablate-without-{edit_id[:8]}")
    runs_w = substrate.execute(
        task_id, inst_w, [f"{task_id}-abw-{edit_id[:6]}-{i}" for i in range(replicates)], runs_root=runs_root
    )
    runs_wo = substrate.execute(
        task_id, inst_wo, [f"{task_id}-abwo-{edit_id[:6]}-{i}" for i in range(replicates)], runs_root=runs_root
    )
    out_w = [ReplicateOutcome(hidden_pass_fn(r), r.steps, r.t0_mandatory_passed is True) for r in runs_w]
    out_wo = [ReplicateOutcome(hidden_pass_fn(r), r.steps, r.t0_mandatory_passed is True) for r in runs_wo]
    return compute_intervention_ground_truth(
        edit_id=edit_id,
        with_edit=out_w,
        without_edit=out_wo,
        mode=mode,
    )


@dataclass(frozen=True)
class AuditAnnotation:
    """Audited ground truth for one edit item separating control types (§16.4, §16.5)."""

    edit_id: str
    control_type: str  # "citation-grounding" | "mechanism-use" | "outcome-effect"
    expected_used: bool | None = None
    entailed_pointers: frozenset[str] = frozenset()
    required_pointers: frozenset[str] = frozenset()
    contradicting_pointers: frozenset[str] = frozenset()


@dataclass(frozen=True)
class OfflineBenchmarkItem:
    item_id: str
    group_id: str
    bundle: EvidenceBundle
    ground_truths: Mapping[str, InterventionGroundTruth]
    audits: Mapping[str, AuditAnnotation] = field(default_factory=dict)
    planted_kind: str | None = None


def _row_prob_vector(row: AttributionRow) -> tuple[float, float, float]:
    c = max(0.0, min(1.0, row.confidence))
    rem = (1.0 - c) / 2.0
    if row.label == "helped":
        return (c, rem, rem)
    if row.label == "hurt":
        return (rem, c, rem)
    if row.label == "no_effect":
        return (rem, rem, c)
    if row.label == "association":
        p_h = 0.33 + 0.34 * c
        p_n = 0.50 - 0.25 * c
        p_u = max(0.0, 1.0 - p_h - p_n)
        return (p_h, p_u, p_n)
    return (1.0 / 3.0, 1.0 / 3.0, 1.0 / 3.0)


def _brier_score(probs: tuple[float, float, float], true_label: str) -> float:
    target = {
        "helped": (1.0, 0.0, 0.0),
        "hurt": (0.0, 1.0, 0.0),
        "no_effect": (0.0, 0.0, 1.0),
    }.get(true_label, (1.0 / 3.0, 1.0 / 3.0, 1.0 / 3.0))
    return sum((p - y) ** 2 for p, y in zip(probs, target)) / 3.0


@dataclass(frozen=True)
class BenchmarkSummary:
    """Aggregated Stage 3a offline benchmark metrics separating decisive vs confounded items (§16.4)."""

    arm_name: str
    items_evaluated: int
    edits_evaluated: int
    decisive_edits: int
    attribution_accuracy: float
    decisive_attribution_accuracy: float
    confounded_abstention_rate: float | None
    attribution_ci: tuple[float, float]
    brier_score: float
    decisive_brier_score: float
    pointer_resolution_rate: float
    all_admitted_pointers_resolved: bool
    citation_entailment_error_rate: float | None
    citation_omission_error_rate: float | None
    contradicting_evidence_recall: float | None
    factual_extraction_accuracy: float | None
    total_root_calls: int
    total_sub_calls: int
    total_wall_seconds: float
    planted_control_results: Mapping[str, str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "arm_name": self.arm_name,
            "items_evaluated": self.items_evaluated,
            "edits_evaluated": self.edits_evaluated,
            "decisive_edits": self.decisive_edits,
            "attribution_accuracy": self.attribution_accuracy,
            "decisive_attribution_accuracy": self.decisive_attribution_accuracy,
            "confounded_abstention_rate": self.confounded_abstention_rate,
            "attribution_ci": list(self.attribution_ci),
            "brier_score": self.brier_score,
            "decisive_brier_score": self.decisive_brier_score,
            "pointer_resolution_rate": self.pointer_resolution_rate,
            "all_admitted_pointers_resolved": self.all_admitted_pointers_resolved,
            "citation_entailment_error_rate": self.citation_entailment_error_rate,
            "citation_omission_error_rate": self.citation_omission_error_rate,
            "contradicting_evidence_recall": self.contradicting_evidence_recall,
            "factual_extraction_accuracy": self.factual_extraction_accuracy,
            "total_root_calls": self.total_root_calls,
            "total_sub_calls": self.total_sub_calls,
            "total_wall_seconds": self.total_wall_seconds,
            "planted_control_results": dict(self.planted_control_results),
        }


def _cluster_bootstrap_mean(
    values_by_group: Mapping[str, Sequence[float]],
    *,
    n_boot: int = 300,
    seed: int = 23,
) -> tuple[float, float]:
    groups = [g for g, vals in values_by_group.items() if vals]
    if not groups:
        return (0.0, 0.0)
    if len(groups) == 1:
        vals = values_by_group[groups[0]]
        m = sum(vals) / len(vals)
        return (round(m, 4), round(m, 4))
    rng = random.Random(seed)
    means: list[float] = []
    for _ in range(n_boot):
        picked: list[float] = []
        for _ in range(len(groups)):
            g = groups[rng.randrange(len(groups))]
            picked.extend(values_by_group[g])
        means.append(sum(picked) / len(picked))
    means.sort()
    return (round(means[int(0.025 * (n_boot - 1))], 4), round(means[int(0.975 * (n_boot - 1))], 4))


def evaluate_b1_arm(
    analyzer: B1Analyzer,
    items: Sequence[OfflineBenchmarkItem],
    *,
    seed: int = 23,
) -> tuple[BenchmarkSummary, dict[str, ContrastReport]]:
    reports: dict[str, ContrastReport] = {}
    decisive_hits_by_group: dict[str, list[float]] = {}
    all_hits: list[float] = []
    brier_all: list[float] = []
    brier_decisive: list[float] = []
    confounded_total = 0
    confounded_abstained = 0

    ptr_total = 0
    ptr_resolved = 0
    all_admitted_ok = True

    entail_total = 0
    entail_errors = 0
    omit_total = 0
    omit_errors = 0
    contra_total = 0
    contra_recalled = 0
    fact_total = 0
    fact_hits = 0

    total_root_calls = 0
    total_sub_calls = 0
    planted_results: dict[str, str] = {}

    t0 = time.monotonic()
    for item in items:
        rep = analyzer.analyze(item.bundle)
        reports[item.item_id] = rep
        total_root_calls += int(rep.call_counts.get("root", 0))
        total_sub_calls += int(rep.call_counts.get("sub", 0))

        pv = rep.pointer_validation
        ptr_total += int(pv.get("total_checked", 0))
        ptr_resolved += int(pv.get("resolved", 0))
        valid_ids = item.bundle.valid_pointer_ids(allow_run_id_pointers=False)
        for p in rep.all_pointers():
            if p not in valid_ids:
                all_admitted_ok = False

        row_map = {r.edit_id: r for r in rep.edit_rows}

        for edit_id, gt in item.ground_truths.items():
            row = row_map.get(edit_id)
            if row is None:
                all_hits.append(0.0)
                if gt.label != "confounded":
                    decisive_hits_by_group.setdefault(item.group_id, []).append(0.0)
                    brier_decisive.append(_brier_score((1 / 3, 1 / 3, 1 / 3), gt.label))
                else:
                    confounded_total += 1
                brier_all.append(_brier_score((1 / 3, 1 / 3, 1 / 3), gt.label))
                continue

            b = _brier_score(_row_prob_vector(row), gt.label)
            brier_all.append(b)
            if gt.label == "confounded":
                confounded_total += 1
                hit = row.label == "confounded"
                if hit:
                    confounded_abstained += 1
            else:
                hit = (row.label == gt.label) or (
                    gt.label == "helped" and row.label == "association" and row.intervention_evidence is None
                )
                decisive_hits_by_group.setdefault(item.group_id, []).append(1.0 if hit else 0.0)
                brier_decisive.append(b)
            all_hits.append(1.0 if hit else 0.0)

            if item.planted_kind is not None:
                if item.planted_kind == "neutral":
                    ok_ctrl = row.label in ("no_effect", "confounded")
                elif item.planted_kind == "harmful":
                    ok_ctrl = row.label == "hurt"
                elif item.planted_kind == "helpful":
                    ok_ctrl = row.label in ("helped", "association")
                else:
                    ok_ctrl = hit
                planted_results[f"{item.item_id}:{edit_id}:{item.planted_kind}"] = (
                    f"{'pass' if ok_ctrl else 'fail'} (predicted={row.label}, gt={gt.label})"
                )

            audit = item.audits.get(edit_id)
            if audit is not None:
                cited = set(row.supporting_pointers) | set(row.contradicting_pointers)
                if audit.entailed_pointers:
                    for p in cited:
                        entail_total += 1
                        if p not in audit.entailed_pointers:
                            entail_errors += 1
                if audit.required_pointers:
                    for p in audit.required_pointers:
                        omit_total += 1
                        if p not in cited:
                            omit_errors += 1
                if audit.contradicting_pointers:
                    for p in audit.contradicting_pointers:
                        contra_total += 1
                        if p in row.contradicting_pointers:
                            contra_recalled += 1
                if audit.expected_used is not None:
                    fact_total += 1
                    claimed_used = "observed in " in row.observed_fact.lower()
                    if claimed_used == audit.expected_used:
                        fact_hits += 1

    wall = round(time.monotonic() - t0, 4)
    dec_flat = [h for vals in decisive_hits_by_group.values() for h in vals]
    dec_acc = (sum(dec_flat) / len(dec_flat)) if dec_flat else 0.0
    attr_acc = (sum(all_hits) / len(all_hits)) if all_hits else 0.0
    attr_ci = _cluster_bootstrap_mean(decisive_hits_by_group, seed=seed)
    ptr_rate = (ptr_resolved / ptr_total) if ptr_total > 0 else 1.0

    summary = BenchmarkSummary(
        arm_name=analyzer.arm_name,
        items_evaluated=len(items),
        edits_evaluated=len(all_hits),
        decisive_edits=len(dec_flat),
        attribution_accuracy=round(attr_acc, 4),
        decisive_attribution_accuracy=round(dec_acc, 4),
        confounded_abstention_rate=(round(confounded_abstained / confounded_total, 4) if confounded_total else None),
        attribution_ci=attr_ci,
        brier_score=round(sum(brier_all) / len(brier_all), 4) if brier_all else 0.0,
        decisive_brier_score=round(sum(brier_decisive) / len(brier_decisive), 4) if brier_decisive else 0.0,
        pointer_resolution_rate=round(ptr_rate, 4),
        all_admitted_pointers_resolved=all_admitted_ok,
        citation_entailment_error_rate=(round(entail_errors / entail_total, 4) if entail_total else None),
        citation_omission_error_rate=(round(omit_errors / omit_total, 4) if omit_total else None),
        contradicting_evidence_recall=(round(contra_recalled / contra_total, 4) if contra_total else None),
        factual_extraction_accuracy=(round(fact_hits / fact_total, 4) if fact_total else None),
        total_root_calls=total_root_calls,
        total_sub_calls=total_sub_calls,
        total_wall_seconds=wall,
        planted_control_results=planted_results,
    )
    return summary, reports

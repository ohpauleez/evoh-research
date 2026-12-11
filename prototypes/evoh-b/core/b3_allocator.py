"""Stage 5 B3 Allocation over Nested Sequential Logs & Off-Policy Signal Evaluation (§9.6, P1/P4/P7/P9/P12).

Phase 3 hardening:
- Fixes `t0_mandatory_passed=None` asymmetry: `None` is NEVER treated as a pass in labels OR features
  (crashed/unassessed runs always receive `Q=0.0`).
- Fixes `accept` cost accounting: `accept` depends strictly on base run 1's observable T0 outcome
  (`base1_t0_passed`), never peeking at base2/retry while charging only 1.0 run.
- Unifies training and live `make_recursion_allocator_hook` feature extraction (both use selector-chosen
  `current_best` / `prev_best`, selector-inclusive cost, and post-analysis B1 `ContrastReport`).
- Uses exact posterior covariance `Σ = Λ⁻¹` + Cholesky factorization `w = μ + L z` in
  `ContextualThompsonPolicy` (replacing the narrow diagonal approximation).
- Enforces P12 (`verify_p12_nested_log_validity`) on `NestedTaskLog.from_recursion_outcome`,
  supports observable `BudgetLedger` cost units, clusters bootstrap by `(group_id, repository)`,
  uses group-based folds in Doubly Robust (DR) cross-fitting, and keeps `reference_ips_dr`
  completely independent from production `evaluate_optional_signal_offpolicy`.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import math
from pathlib import Path
import random
from typing import Any, Callable, Mapping, Protocol, Sequence

from .assignment import ExposureLedger
from .ledger import BudgetLedger
from .prompts_v2 import assert_prompt_p12_clean
from .records import (
    ContrastReport,
    EvidenceClass,
    EvidenceConsumer,
    SplitKind,
    is_evidence_allowed,
    utc_now_iso,
)
from .recursion_v2 import RecursionOutcome
from .store import RetrievalResult
from .substrate_v2 import RunView


@dataclass(frozen=True)
class DecisionFeatures:
    """Decision-time feature vector at round boundary `t` (strictly T0/T1/retrieval/cost; never D/V/F)."""

    boundary_round: int  # 0 = after base runs (before r=1), 1 = after r=1, ...
    base_t0_pass_rate: float
    base_step_variance: float
    current_best_t0_passed: float
    retrieval_top_score: float
    retrieval_no_match: float
    actionable_edit_rows: float
    t0_pass_delta_last_round: float
    cost_so_far_norm: float
    task_band_hard: float
    base1_t0_passed: float = 0.0
    evidence_classes: tuple[EvidenceClass, ...] = (EvidenceClass.T0, EvidenceClass.T1)

    def __post_init__(self) -> None:
        if not is_evidence_allowed(EvidenceConsumer.B3_FEATURES, self.evidence_classes):
            raise ValueError(
                f"P1 violation: B3 decision features contain disallowed evidence classes "
                f"{[c.value for c in self.evidence_classes]}"
            )

    def as_vector(self) -> tuple[float, ...]:
        return (
            1.0,  # bias intercept
            float(self.boundary_round) / 3.0,
            self.base_t0_pass_rate,
            min(1.0, self.base_step_variance / 25.0),
            self.current_best_t0_passed,
            min(1.0, self.retrieval_top_score / 5.0),
            self.retrieval_no_match,
            min(1.0, self.actionable_edit_rows / 4.0),
            self.t0_pass_delta_last_round,
            min(2.0, self.cost_so_far_norm / 10.0),
            self.task_band_hard,
        )


def extract_decision_features(
    *,
    boundary_round: int,
    base_runs: Sequence[RunView],
    current_best: RunView,
    prev_best: RunView | None = None,
    report: ContrastReport | None = None,
    retrieval: RetrievalResult | None = None,
    cost_so_far_norm: float = 0.0,
    band: str = "band",
) -> DecisionFeatures:
    """Build P1-safe decision-time features strictly from observable T0/T1/retrieval/cost signals."""
    if base_runs:
        base_pass = sum(1.0 for r in base_runs if r.t0_mandatory_passed is True) / len(base_runs)
        mean_steps = sum(r.steps for r in base_runs) / len(base_runs)
        step_var = sum((r.steps - mean_steps) ** 2 for r in base_runs) / len(base_runs)
        base1_pass = 1.0 if base_runs[0].t0_mandatory_passed is True else 0.0
    else:
        base_pass = 0.0
        step_var = 0.0
        base1_pass = 0.0

    cur_pass = 1.0 if current_best.t0_mandatory_passed is True else 0.0
    prev_pass = (
        (1.0 if prev_best.t0_mandatory_passed is True else 0.0)
        if prev_best is not None
        else base_pass
    )
    top_score = retrieval.candidates[0].score if (retrieval and retrieval.candidates) else 0.0
    no_match = 1.0 if (retrieval is None or retrieval.no_match) else 0.0
    actionable = float(len(report.actionable_rows())) if report is not None else 0.0

    return DecisionFeatures(
        boundary_round=boundary_round,
        base_t0_pass_rate=round(base_pass, 4),
        base_step_variance=round(step_var, 4),
        current_best_t0_passed=cur_pass,
        retrieval_top_score=round(top_score, 4),
        retrieval_no_match=no_match,
        actionable_edit_rows=actionable,
        t0_pass_delta_last_round=round(cur_pass - prev_pass, 4),
        cost_so_far_norm=round(cost_so_far_norm, 4),
        task_band_hard=1.0 if band == "hard" else 0.0,
        base1_t0_passed=base1_pass,
    )


# Declared Tier A4 protocol defaults (cost ratios measured in Pilot/Author Study:
# Opus stage ~$2.0 vs Luna rollout ~$0.04 => ~45x; Sol selector ~$0.30 vs Luna rollout => ~8x).
DEFAULT_LAMBDA_COST: float = 0.05
DEFAULT_STAGE_COST_WEIGHT: float = 45.0
DEFAULT_SELECTOR_COST_WEIGHT: float = 8.0

# Conservative fallback USD per role when a ledger record lacks observed copilot_cost_usd.
ROLE_DEFAULT_USD: Mapping[str, float] = {
    "executor": 0.04,
    "executor_subagent": 0.04,
    "improver_author": 2.00,
    "selector": 0.30,
    "reflector": 0.25,
    "consolidator": 0.15,
    "rlm_root": 0.20,
    "rlm_sub": 0.002,
    "probe_writer": 0.25,
    "reviewer": 0.35,
}


@dataclass(frozen=True)
class ArmOutcome:
    arm_name: str  # "accept" | "retry" | "r=1" | "r=2" | "r=3" | "prep"
    stopping_round: int  # -1=accept, 0=retry, 1..R_max=r=k, -2=prep
    selected_run_id: str
    t0_mandatory_passed: bool
    hidden_passed: bool | None
    normalized_cost: float
    quality_score: float | None  # None when hidden outcome is missing/inconclusive (Tier A4)
    cost_usd: float | None = None
    cost_by_role_usd: Mapping[str, float] = ()  # type: ignore[assignment]
    p2p_regressions: int = 0
    excluded: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "arm_name": self.arm_name,
            "stopping_round": self.stopping_round,
            "selected_run_id": self.selected_run_id,
            "t0_mandatory_passed": self.t0_mandatory_passed,
            "hidden_passed": self.hidden_passed,
            "normalized_cost": self.normalized_cost,
            "quality_score": self.quality_score,
            "cost_usd": self.cost_usd,
            "cost_by_role_usd": dict(self.cost_by_role_usd) if isinstance(self.cost_by_role_usd, Mapping) else {},
            "p2p_regressions": self.p2p_regressions,
            "excluded": self.excluded,
        }

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "ArmOutcome":
        return cls(
            arm_name=str(d["arm_name"]),
            stopping_round=int(d["stopping_round"]),
            selected_run_id=str(d.get("selected_run_id", "")),
            t0_mandatory_passed=bool(d.get("t0_mandatory_passed", False)),
            hidden_passed=d.get("hidden_passed"),
            normalized_cost=float(d["normalized_cost"]),
            quality_score=None if d.get("quality_score") is None else float(d["quality_score"]),
            cost_usd=None if d.get("cost_usd") is None else float(d["cost_usd"]),
            cost_by_role_usd=dict(d.get("cost_by_role_usd") or {}),
            p2p_regressions=int(d.get("p2p_regressions", 0)),
            excluded=bool(d.get("excluded", d.get("quality_score") is None)),
        )


def compute_quality_score(
    *,
    t0_mandatory_passed: bool,
    hidden_passed: bool | None,
    t0_weight: float = 0.25,
    hidden_fraction: float | None = None,
    p2p_regressions: int = 0,
) -> float | None:
    """Compute fixed-protocol quality Q(selected): mandatory T0 gates first (None/False -> 0.0).

    Tier A4 fixes:
    - Missing or inconclusive hidden outcomes (`hidden_passed is None and hidden_fraction is None`)
      return `None` (excluded from B3 labels; NEVER scored as 1.0!).
    - Graded labels penalize pass-to-pass regressions (`p2p_regressions > 0`).
    """
    if t0_mandatory_passed is not True:
        return 0.0
    if hidden_fraction is not None:
        frac = max(0.0, min(1.0, float(hidden_fraction)))
        if p2p_regressions > 0:
            # Each pass-to-pass regression halves/penalizes hidden credit (2+ regressions => 0 hidden credit).
            frac = max(0.0, frac - 0.5 * int(p2p_regressions))
        return round(t0_weight + (1.0 - t0_weight) * frac, 4)
    if hidden_passed is None:
        return None
    hid_val = 1.0 if (hidden_passed and p2p_regressions == 0) else 0.0
    return round(t0_weight * 1.0 + (1.0 - t0_weight) * hid_val, 4)


def compute_allocation_reward(
    quality: float | None,
    normalized_cost: float,
    *,
    lambda_cost: float = DEFAULT_LAMBDA_COST,
) -> float | None:
    if quality is None:
        return None
    return round(quality - lambda_cost * normalized_cost, 6)


@dataclass(frozen=True)
class NestedTaskLog:
    """Full-information nested stopping log for one task run to `R_max` (§9.6, P12)."""

    task_id: str
    group_id: str
    block_id: str
    split: SplitKind
    max_rounds: int
    arm_outcomes: Mapping[str, ArmOutcome]
    boundary_features: Mapping[int, DecisionFeatures]
    repository: str = "java"
    lambda_cost: float = DEFAULT_LAMBDA_COST

    def arm(self, name: str) -> ArmOutcome:
        if name not in self.arm_outcomes:
            raise KeyError(f"arm {name!r} missing from NestedTaskLog {self.task_id}")
        return self.arm_outcomes[name]

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": 2,
            "task_id": self.task_id,
            "group_id": self.group_id,
            "block_id": self.block_id,
            "split": self.split.value,
            "max_rounds": self.max_rounds,
            "repository": self.repository,
            "lambda_cost": self.lambda_cost,
            "arm_outcomes": {k: v.to_dict() for k, v in sorted(self.arm_outcomes.items())},
            "boundary_features": {str(k): asdict(v) for k, v in sorted(self.boundary_features.items())},
        }

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "NestedTaskLog":
        arms = {k: ArmOutcome.from_dict(v) for k, v in (d.get("arm_outcomes") or {}).items()}
        feats = {int(k): DecisionFeatures(**v) for k, v in (d.get("boundary_features") or {}).items()}
        return cls(
            task_id=str(d["task_id"]),
            group_id=str(d["group_id"]),
            block_id=str(d["block_id"]),
            split=SplitKind(str(d["split"])),
            max_rounds=int(d["max_rounds"]),
            arm_outcomes=arms,
            boundary_features=feats,
            repository=str(d.get("repository", "java")),
            lambda_cost=float(d.get("lambda_cost", DEFAULT_LAMBDA_COST)),
        )

    @classmethod
    def from_recursion_outcome(
        cls,
        outcome: RecursionOutcome,
        *,
        group_id: str,
        block_id: str,
        split: SplitKind,
        repository: str = "java",
        hidden_pass_by_run_id: Mapping[str, bool] | None = None,
        hidden_fraction_by_run_id: Mapping[str, float] | None = None,
        p2p_regressions_by_run_id: Mapping[str, int] | None = None,
        retrieval: RetrievalResult | None = None,
        reports_by_round: Mapping[int, ContrastReport] | None = None,
        band: str = "band",
        stage_cost_weight: float = DEFAULT_STAGE_COST_WEIGHT,
        selector_cost_weight: float = DEFAULT_SELECTOR_COST_WEIGHT,
        lambda_cost: float = DEFAULT_LAMBDA_COST,
        expected_max_rounds: int | None = None,
        ledger: BudgetLedger | None = None,
        prep_outcome: ArmOutcome | None = None,
    ) -> "NestedTaskLog":
        """Extract all nested stopping arms (`accept`, `retry`, `r=1..R_max`, optional `prep`) verifying P12."""
        for idx, p in enumerate(outcome.prompts_sent):
            assert_prompt_p12_clean(p)
        if expected_max_rounds is not None and outcome.rounds != expected_max_rounds:
            raise ValueError(
                f"P12 violation: outcome {outcome.task_id} stopped at rounds={outcome.rounds} "
                f"!= expected_max_rounds={expected_max_rounds}"
            )

        hidden_map = hidden_pass_by_run_id or {}
        frac_map = hidden_fraction_by_run_id or {}
        p2p_map = p2p_regressions_by_run_id or {}
        reports_map = dict(outcome.reports_by_boundary)
        if reports_by_round:
            reports_map.update(reports_by_round)

        base_runs = [
            outcome.rollouts[f"base{i}"]
            for i in range(1, outcome.base_runs + 1)
            if f"base{i}" in outcome.rollouts
        ]
        if not base_runs:
            raise ValueError(f"RecursionOutcome {outcome.task_id} has no base runs")

        ledger_records = ledger.records() if ledger is not None else []

        def _ledger_cost_by_role(max_round_idx: int) -> tuple[float, dict[str, float]]:
            if ledger is None:
                return 0.0, {}
            total, by_role, _detail = ledger_cost_by_role(
                ledger_records, task_id=outcome.task_id, max_round_idx=max_round_idx
            )
            return total, by_role

        # Base1 normalization baseline (prefer observed USD, then observable requests)
        b1 = base_runs[0]
        base1_usd = float(b1.cost_usd) if b1.cost_usd and b1.cost_usd > 0 else 0.0
        base1_ledger_reqs = 1.0
        if ledger is not None:
            b1_recs = [r for r in ledger.records() if r.get("run_id") == b1.run_id]
            if b1_recs:
                if base1_usd <= 0.0:
                    base1_usd = sum(float(r.get("copilot_cost_usd") or 0.0) for r in b1_recs)
                if b1_recs[0].get("actual"):
                    base1_ledger_reqs = max(1.0, float(b1_recs[0]["actual"].get("requests", 1)))

        arms: dict[str, ArmOutcome] = {}
        b1_t0 = b1.t0_mandatory_passed is True
        b1_hid = hidden_map.get(b1.run_id)
        b1_p2p = int(p2p_map.get(b1.run_id, 0))
        b1_q = compute_quality_score(
            t0_mandatory_passed=b1_t0,
            hidden_passed=b1_hid,
            hidden_fraction=frac_map.get(b1.run_id),
            p2p_regressions=b1_p2p,
        )
        arms["accept"] = ArmOutcome(
            arm_name="accept",
            stopping_round=-1,
            selected_run_id=b1.run_id,
            t0_mandatory_passed=b1_t0,
            hidden_passed=b1_hid,
            normalized_cost=1.0,
            quality_score=b1_q,
            cost_usd=round(base1_usd, 6) if base1_usd > 0 else None,
            cost_by_role_usd={"executor": round(base1_usd, 6)} if base1_usd > 0 else {},
            p2p_regressions=b1_p2p,
            excluded=(b1_q is None),
        )
        if prep_outcome is not None:
            arms["prep"] = prep_outcome

        cp_by_round = {cp.stopping_round: cp for cp in outcome.nested_checkpoints}
        boundary_features: dict[int, DecisionFeatures] = {}
        prev_best: RunView | None = None

        for r in range(0, outcome.rounds + 1):
            cp = cp_by_round.get(r)
            if cp is None:
                raise ValueError(f"P12 violation: missing nested checkpoint for round {r}")
            usd_total, by_role = _ledger_cost_by_role(r)
            fallback_norm = round(
                float(cp.cumulative_rollouts)
                + stage_cost_weight * float(cp.cumulative_stages)
                + selector_cost_weight,
                4,
            )
            chosen = outcome.rollouts.get(cp.selection.chosen_label)
            if chosen is None:
                norm_cost = round(usd_total / base1_usd, 4) if (usd_total > 0 and base1_usd > 0) else fallback_norm
                arms[cp.arm_name] = ArmOutcome(
                    arm_name=cp.arm_name,
                    stopping_round=r,
                    selected_run_id="",
                    t0_mandatory_passed=False,
                    hidden_passed=None,
                    normalized_cost=norm_cost,
                    quality_score=0.0,
                    cost_usd=usd_total if usd_total > 0 else None,
                    cost_by_role_usd=by_role,
                    p2p_regressions=0,
                    excluded=False,
                )
                if r < outcome.rounds:
                    boundary_features[r] = extract_decision_features(
                        boundary_round=r,
                        base_runs=base_runs,
                        current_best=base_runs[0],
                        prev_best=prev_best,
                        report=reports_map.get(r),
                        retrieval=retrieval,
                        cost_so_far_norm=norm_cost,
                        band=band,
                    )
                continue
            t0_ok = chosen.t0_mandatory_passed is True
            hid = hidden_map.get(chosen.run_id)
            p2p = int(p2p_map.get(chosen.run_id, 0))
            if usd_total > 0 and base1_usd > 0:
                norm_cost = round(max(1.0, usd_total / base1_usd), 4)
            elif ledger is not None:
                task_recs = [
                    rec
                    for rec in ledger_records
                    if rec.get("task_id") == outcome.task_id
                    and _record_round(rec) is not None
                    and _record_round(rec) <= r
                    and rec.get("actual") is not None
                ]
                obs_reqs = sum(float(rec["actual"].get("requests", 0)) for rec in task_recs)
                norm_cost = round(max(1.0, obs_reqs / base1_ledger_reqs), 4) if obs_reqs > 0 else fallback_norm
            else:
                norm_cost = fallback_norm
            q_val = compute_quality_score(
                t0_mandatory_passed=t0_ok,
                hidden_passed=hid,
                hidden_fraction=frac_map.get(chosen.run_id),
                p2p_regressions=p2p,
            )
            arms[cp.arm_name] = ArmOutcome(
                arm_name=cp.arm_name,
                stopping_round=r,
                selected_run_id=chosen.run_id,
                t0_mandatory_passed=t0_ok,
                hidden_passed=hid,
                normalized_cost=norm_cost,
                quality_score=q_val,
                cost_usd=usd_total if usd_total > 0 else None,
                cost_by_role_usd=by_role,
                p2p_regressions=p2p,
                excluded=(q_val is None),
            )
            if r < outcome.rounds:
                boundary_features[r] = extract_decision_features(
                    boundary_round=r,
                    base_runs=base_runs,
                    current_best=chosen,
                    prev_best=prev_best,
                    report=reports_map.get(r),
                    retrieval=retrieval,
                    cost_so_far_norm=norm_cost,
                    band=band,
                )
            prev_best = chosen

        return cls(
            task_id=outcome.task_id,
            group_id=group_id,
            block_id=block_id,
            split=split,
            max_rounds=outcome.rounds,
            arm_outcomes=arms,
            boundary_features=boundary_features,
            repository=repository,
            lambda_cost=lambda_cost,
        )


def save_nested_task_log(log: NestedTaskLog, path: Path) -> Path:
    """Persist a `NestedTaskLog` to disk (Tier A4)."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(log.to_dict(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return p


def load_nested_task_log(path: Path) -> NestedTaskLog:
    """Load a persisted `NestedTaskLog` from disk (Tier A4)."""
    return NestedTaskLog.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


class AllocatorPolicy(Protocol):
    name: str

    def should_continue(self, next_round: int, features: DecisionFeatures) -> bool: ...

    def select_arm(self, log: NestedTaskLog) -> str: ...


class FixedBudgetPolicy:
    """Tier 1 baseline: always stop at a fixed arm (`accept`, `retry`, `r=1`, `r=2`, `r=3`, or `prep`)."""

    def __init__(self, target_arm: str) -> None:
        self.target_arm = target_arm
        self.name = f"fixed:{target_arm}"

    def should_continue(self, next_round: int, features: DecisionFeatures) -> bool:
        del features
        if self.target_arm.startswith("r="):
            target_r = int(self.target_arm.split("=", 1)[1])
            return next_round <= target_r
        return False

    def select_arm(self, log: NestedTaskLog) -> str:
        if self.target_arm not in log.arm_outcomes:
            raise KeyError(
                f"FixedBudgetPolicy({self.target_arm!r}) cannot evaluate truncated log "
                f"{log.task_id} (available={sorted(log.arm_outcomes)})"
            )
        return self.target_arm


class HeuristicStoppingPolicy:
    """Tier 2 baseline (§9.6): accept after base1 if base1 passes T0; else continue iff T0 fails or B1 has actionable rows."""

    def __init__(self, *, max_rounds: int = 3, accept_if_base1_passes: bool = True) -> None:
        self.max_rounds = max_rounds
        self.accept_if_base1_passes = accept_if_base1_passes
        self.name = "heuristic:t0-or-actionable"

    def should_continue(self, next_round: int, features: DecisionFeatures) -> bool:
        if next_round > self.max_rounds:
            return False
        if features.current_best_t0_passed < 0.5:
            return True
        if features.actionable_edit_rows >= 1.0:
            return True
        return False

    def select_arm(self, log: NestedTaskLog) -> str:
        # Legitimate `accept` decision uses ONLY base1's T0 pass (never peeking at base2/retry!)
        if (
            self.accept_if_base1_passes
            and "accept" in log.arm_outcomes
            and log.arm_outcomes["accept"].t0_mandatory_passed is True
        ):
            return "accept"
        chosen_r = 0
        for r in range(1, min(self.max_rounds, log.max_rounds) + 1):
            feats = log.boundary_features.get(r - 1)
            if feats is None:
                break
            if self.should_continue(r, feats):
                chosen_r = r
            else:
                break
        return "retry" if chosen_r == 0 else f"r={chosen_r}"


def _sigmoid(z: float) -> float:
    if z >= 0:
        ez = math.exp(-min(z, 60.0))
        return 1.0 / (1.0 + ez)
    ez = math.exp(max(z, -60.0))
    return ez / (1.0 + ez)


class LogisticStoppingPolicy:
    """Tier 3a learned policy: L2-regularized logistic classifier predicting positive next-round net gain."""

    def __init__(
        self,
        *,
        lambda_cost: float = 0.05,
        l2_reg: float = 0.5,
        lr: float = 0.25,
        epochs: int = 120,
        threshold: float = 0.5,
        max_rounds: int = 3,
    ) -> None:
        self.lambda_cost = lambda_cost
        self.l2_reg = l2_reg
        self.lr = lr
        self.epochs = epochs
        self.threshold = threshold
        self.max_rounds = max_rounds
        self.name = "learned:logistic-stopping"
        self.weights: list[float] = []

    def fit(self, dev_logs: Sequence[NestedTaskLog]) -> None:
        examples: list[tuple[tuple[float, ...], float]] = []
        for log in dev_logs:
            if log.split != SplitKind.DEV:
                raise ValueError(f"P1 violation: cannot train B3 allocator on {log.split.value} log {log.task_id}")
            for r in range(0, log.max_rounds):
                feats = log.boundary_features.get(r)
                if feats is None:
                    continue
                cur_arm = "retry" if r == 0 else f"r={r}"
                nxt_arm = f"r={r + 1}"
                if cur_arm not in log.arm_outcomes or nxt_arm not in log.arm_outcomes:
                    continue
                cur = log.arm_outcomes[cur_arm]
                nxt = log.arm_outcomes[nxt_arm]
                r_cur = compute_allocation_reward(cur.quality_score, cur.normalized_cost, lambda_cost=self.lambda_cost)
                r_nxt = compute_allocation_reward(nxt.quality_score, nxt.normalized_cost, lambda_cost=self.lambda_cost)
                if r_cur is None or r_nxt is None:
                    continue
                y = 1.0 if (r_nxt > r_cur) else 0.0
                examples.append((feats.as_vector(), y))

        if not examples:
            self.weights = []
            return
        dim = len(examples[0][0])
        w = [0.0] * dim
        n = float(len(examples))
        for _ in range(self.epochs):
            grad = [0.0] * dim
            for x, y in examples:
                pred = _sigmoid(sum(wi * xi for wi, xi in zip(w, x)))
                diff = pred - y
                for j in range(dim):
                    grad[j] += diff * x[j]
            for j in range(dim):
                reg = self.l2_reg * w[j] if j > 0 else 0.0
                w[j] -= self.lr * (grad[j] / n + reg / max(n, 1.0))
        self.weights = w

    def predict_continue_prob(self, features: DecisionFeatures) -> float:
        if not self.weights:
            return 0.0 if features.current_best_t0_passed >= 0.5 else 1.0
        x = features.as_vector()
        return _sigmoid(sum(wi * xi for wi, xi in zip(self.weights, x)))

    def should_continue(self, next_round: int, features: DecisionFeatures) -> bool:
        if next_round > self.max_rounds:
            return False
        return self.predict_continue_prob(features) >= self.threshold

    def select_arm(self, log: NestedTaskLog) -> str:
        # Legitimate `accept` decision uses ONLY base1's T0 pass (cost 1.0)
        if "accept" in log.arm_outcomes and log.arm_outcomes["accept"].t0_mandatory_passed is True:
            return "accept"
        chosen_r = 0
        for r in range(1, min(self.max_rounds, log.max_rounds) + 1):
            feats = log.boundary_features.get(r - 1)
            if feats is None:
                break
            if self.should_continue(r, feats):
                chosen_r = r
            else:
                break
        return "retry" if chosen_r == 0 else f"r={chosen_r}"


def _solve_linear_system(a: list[list[float]], b: list[float]) -> list[float]:
    n = len(b)
    mat = [row[:] + [b[i]] for i, row in enumerate(a)]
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
            factor = mat[r][col]
            if factor == 0.0:
                continue
            for j in range(col, n + 1):
                mat[r][j] -= factor * mat[col][j]
    return [mat[i][n] for i in range(n)]


def _invert_spd_matrix(a: list[list[float]]) -> list[list[float]]:
    """Exact Gauss-Jordan inverse of a small SPD precision matrix `Λ` to obtain posterior covariance `Σ = Λ⁻¹`."""
    n = len(a)
    aug = [a[i][:] + [1.0 if i == j else 0.0 for j in range(n)] for i in range(n)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(aug[r][col]))
        aug[col], aug[piv] = aug[piv], aug[col]
        denom = aug[col][col]
        if abs(denom) < 1e-12:
            denom = 1e-12
        for j in range(2 * n):
            aug[col][j] /= denom
        for r in range(n):
            if r == col:
                continue
            factor = aug[r][col]
            if factor == 0.0:
                continue
            for j in range(2 * n):
                aug[r][j] -= factor * aug[col][j]
    return [row[n:] for row in aug]


def _cholesky_lower(mat: list[list[float]]) -> list[list[float]]:
    """Cholesky factor `L` such that `L @ L.T == mat` (with tiny diagonal jitter for numerical stability)."""
    n = len(mat)
    L = [[0.0] * n for _ in range(n)]
    for i in range(n):
        for j in range(i + 1):
            s = sum(L[i][k] * L[j][k] for k in range(j))
            if i == j:
                val = max(1e-10, mat[i][i] - s)
                L[i][j] = math.sqrt(val)
            else:
                L[i][j] = (mat[i][j] - s) / max(L[j][j], 1e-10)
    return L


class ContextualThompsonPolicy:
    """Tier 3b learned policy (§9.6): exact Bayesian ridge contextual Thompson sampling with full covariance `Σ = Λ⁻¹`."""

    def __init__(
        self,
        *,
        lambda_cost: float = 0.05,
        prior_precision: float = 2.0,
        noise_std: float = 0.25,
        max_rounds: int = 3,
        seed: int = 31,
        sample_on_select: bool = True,
    ) -> None:
        self.lambda_cost = lambda_cost
        self.prior_precision = prior_precision
        self.noise_std = noise_std
        self.max_rounds = max_rounds
        self.sample_on_select = sample_on_select
        self.name = "learned:contextual-thompson"
        self._rng = random.Random(seed)
        self._dim = 11
        self._precision: list[list[float]] = [
            [prior_precision if i == j else 0.0 for j in range(self._dim)] for i in range(self._dim)
        ]
        self._b: list[float] = [0.0] * self._dim
        self._updates = 0
        self._active_tasks: set[str] = set()
        self.timescale_events: list[dict[str, Any]] = []

    def mark_task_start(self, task_id: str) -> None:
        self._active_tasks.add(task_id)
        self.timescale_events.append({"type": "task_start", "task_id": task_id})

    def mark_task_end(self, task_id: str) -> None:
        self._active_tasks.discard(task_id)
        self.timescale_events.append({"type": "task_end", "task_id": task_id})

    def update_between_tasks(self, log: NestedTaskLog) -> None:
        if self._active_tasks:
            raise RuntimeError(
                f"P7 violation: allocation update attempted while task(s) {sorted(self._active_tasks)} are active"
            )
        if log.split != SplitKind.DEV:
            raise ValueError(f"P1 violation: cannot update B3 Thompson policy from {log.split.value} log")
        self.timescale_events.append({"type": "allocation_update", "task_id": log.task_id})
        inv_var = 1.0 / max(self.noise_std * self.noise_std, 1e-6)
        for r in range(0, log.max_rounds):
            feats = log.boundary_features.get(r)
            if feats is None:
                continue
            cur_arm = "retry" if r == 0 else f"r={r}"
            nxt_arm = f"r={r + 1}"
            if cur_arm not in log.arm_outcomes or nxt_arm not in log.arm_outcomes:
                continue
            cur = log.arm_outcomes[cur_arm]
            nxt = log.arm_outcomes[nxt_arm]
            r_nxt = compute_allocation_reward(
                nxt.quality_score, nxt.normalized_cost, lambda_cost=self.lambda_cost
            )
            r_cur = compute_allocation_reward(
                cur.quality_score, cur.normalized_cost, lambda_cost=self.lambda_cost
            )
            if r_nxt is None or r_cur is None:
                continue
            gain = r_nxt - r_cur
            x = feats.as_vector()
            for i in range(self._dim):
                self._b[i] += inv_var * gain * x[i]
                for j in range(self._dim):
                    self._precision[i][j] += inv_var * x[i] * x[j]
            self._updates += 1

    def fit(self, dev_logs: Sequence[NestedTaskLog]) -> None:
        for log in dev_logs:
            self.update_between_tasks(log)

    def posterior_mean_and_covariance(self) -> tuple[list[float], list[list[float]]]:
        cov = _invert_spd_matrix(self._precision)
        mean = [sum(cov[i][j] * self._b[j] for j in range(self._dim)) for i in range(self._dim)]
        return mean, cov

    def predicted_net_gain(self, features: DecisionFeatures, *, sample: bool = True) -> float:
        if self._updates == 0:
            return 0.25 if features.current_best_t0_passed < 0.5 else -0.05
        mean, cov = self.posterior_mean_and_covariance()
        if sample:
            L = _cholesky_lower(cov)
            z = [self._rng.gauss(0.0, 1.0) for _ in range(self._dim)]
            w = [mean[i] + sum(L[i][k] * z[k] for k in range(i + 1)) for i in range(self._dim)]
        else:
            w = mean
        return sum(wi * xi for wi, xi in zip(w, features.as_vector()))

    def should_continue(self, next_round: int, features: DecisionFeatures, *, sample: bool | None = None) -> bool:
        if next_round > self.max_rounds:
            return False
        use_sample = self.sample_on_select if sample is None else sample
        return self.predicted_net_gain(features, sample=use_sample) > 0.0

    def select_arm(self, log: NestedTaskLog, *, sample: bool | None = None) -> str:
        if "accept" in log.arm_outcomes and log.arm_outcomes["accept"].t0_mandatory_passed is True:
            return "accept"
        chosen_r = 0
        for r in range(1, min(self.max_rounds, log.max_rounds) + 1):
            feats = log.boundary_features.get(r - 1)
            if feats is None:
                break
            if self.should_continue(r, feats, sample=sample):
                chosen_r = r
            else:
                break
        return "retry" if chosen_r == 0 else f"r={chosen_r}"


class OraclePolicy:
    """Tier 4 upper bound (§9.6): retrospective oracle selecting the maximum-reward arm per task."""

    def __init__(self, *, lambda_cost: float = 0.05) -> None:
        self.lambda_cost = lambda_cost
        self.name = "oracle"

    def should_continue(self, next_round: int, features: DecisionFeatures) -> bool:
        del next_round, features
        return True

    def select_arm(self, log: NestedTaskLog) -> str:
        best_arm = "accept"
        best_reward = -1e18
        for name, outcome in sorted(log.arm_outcomes.items()):
            rew = compute_allocation_reward(
                outcome.quality_score, outcome.normalized_cost, lambda_cost=self.lambda_cost
            )
            if rew is None:
                continue
            if rew > best_reward:
                best_reward = rew
                best_arm = name
        return best_arm


def make_recursion_allocator_hook(
    policy: AllocatorPolicy,
    *,
    retrieval: RetrievalResult | None = None,
    band: str = "band",
    report_provider: Callable[[int], ContrastReport | None] | None = None,
    selection_provider: Callable[[int], str | None] | None = None,
    stage_cost_weight: float = DEFAULT_STAGE_COST_WEIGHT,
    selector_cost_weight: float = DEFAULT_SELECTOR_COST_WEIGHT,
    detail_sink: list[dict[str, Any]] | None = None,
) -> Callable[[int, Sequence[RunView]], bool]:
    """Adapt any Stage 5 `AllocatorPolicy` to `run_adapted_nested_sequential` with exact training-feature parity."""

    def _hook(next_round: int, rollouts: Sequence[RunView]) -> bool:
        base_runs = [r for r in rollouts if r.label.startswith("base")]
        if not rollouts:
            return True
        by_lbl = {r.label: r for r in rollouts}
        completed_rounds = next_round - 1

        # Match training: prefer selector-chosen checkpoint label when available, else best eligible checkpoint/base
        chosen_lbl = selection_provider(completed_rounds) if selection_provider is not None else None
        if chosen_lbl and chosen_lbl in by_lbl:
            current_best = by_lbl[chosen_lbl]
        else:
            candidates = [r for r in rollouts if r.label.startswith("c") or r.label.startswith("base")]
            passing = [r for r in candidates if r.t0_mandatory_passed is True]
            current_best = passing[-1] if passing else candidates[-1]

        prev_lbl = selection_provider(completed_rounds - 1) if (selection_provider and completed_rounds > 0) else None
        prev_best = by_lbl.get(prev_lbl) if prev_lbl else None

        cost_norm = round(
            float(len(rollouts)) + stage_cost_weight * (3.0 * completed_rounds) + selector_cost_weight,
            4,
        )
        feats = extract_decision_features(
            boundary_round=completed_rounds,
            base_runs=base_runs,
            current_best=current_best,
            prev_best=prev_best,
            report=report_provider(completed_rounds) if report_provider is not None else None,
            retrieval=retrieval,
            cost_so_far_norm=cost_norm,
            band=band,
        )
        decision = policy.should_continue(next_round, feats)
        if detail_sink is not None:
            detail_sink.append(asdict(feats))
        return decision

    return _hook


@dataclass(frozen=True)
class PolicyEvaluationReport:
    policy_name: str
    tasks_evaluated: int
    mean_quality: float
    mean_cost: float
    mean_reward: float
    mean_regret_vs_oracle: float
    reward_ci: tuple[float, float]
    arm_distribution: Mapping[str, int]

    def to_dict(self) -> dict[str, Any]:
        return {
            "policy_name": self.policy_name,
            "tasks_evaluated": self.tasks_evaluated,
            "mean_quality": self.mean_quality,
            "mean_cost": self.mean_cost,
            "mean_reward": self.mean_reward,
            "mean_regret_vs_oracle": self.mean_regret_vs_oracle,
            "reward_ci": list(self.reward_ci),
            "arm_distribution": dict(self.arm_distribution),
        }


def _cluster_ci(
    by_cluster: Mapping[tuple[str, str] | str, Sequence[float]],
    *,
    n_boot: int = 300,
    seed: int = 41,
) -> tuple[float, float]:
    clusters = [c for c, vals in by_cluster.items() if vals]
    if not clusters:
        return (0.0, 0.0)
    if len(clusters) == 1:
        m = sum(by_cluster[clusters[0]]) / len(by_cluster[clusters[0]])
        return (round(m, 4), round(m, 4))
    rng = random.Random(seed)
    means: list[float] = []
    for _ in range(n_boot):
        picked: list[float] = []
        for _ in range(len(clusters)):
            picked.extend(by_cluster[clusters[rng.randrange(len(clusters))]])
        means.append(sum(picked) / len(picked))
    means.sort()
    return (round(means[int(0.025 * (n_boot - 1))], 4), round(means[int(0.975 * (n_boot - 1))], 4))


def _summarize_policy_selections(
    policy_name: str,
    selections: Sequence[tuple[NestedTaskLog, str]],
    *,
    lambda_cost: float,
    seed: int = 41,
) -> PolicyEvaluationReport:
    oracle = OraclePolicy(lambda_cost=lambda_cost)
    qualities: list[float] = []
    costs: list[float] = []
    rewards: list[float] = []
    regrets: list[float] = []
    rewards_by_cluster: dict[tuple[str, str], list[float]] = {}
    arm_counts: dict[str, int] = {}

    for log, arm_name in selections:
        arm_counts[arm_name] = arm_counts.get(arm_name, 0) + 1
        out = log.arm(arm_name)
        rew = compute_allocation_reward(out.quality_score, out.normalized_cost, lambda_cost=lambda_cost)
        o_out = log.arm(oracle.select_arm(log))
        o_rew = compute_allocation_reward(o_out.quality_score, o_out.normalized_cost, lambda_cost=lambda_cost)
        if rew is None or o_rew is None or out.quality_score is None:
            continue
        qualities.append(out.quality_score)
        costs.append(out.normalized_cost)
        rewards.append(rew)
        regrets.append(max(0.0, o_rew - rew))
        rewards_by_cluster.setdefault((log.repository, log.group_id), []).append(rew)

    n = max(1, len(qualities))
    return PolicyEvaluationReport(
        policy_name=policy_name,
        tasks_evaluated=len(qualities),
        mean_quality=round(sum(qualities) / n, 4),
        mean_cost=round(sum(costs) / n, 4),
        mean_reward=round(sum(rewards) / n, 4),
        mean_regret_vs_oracle=round(sum(regrets) / n, 4),
        reward_ci=_cluster_ci(rewards_by_cluster, seed=seed),
        arm_distribution=dict(sorted(arm_counts.items())),
    )


def evaluate_allocator_forward_chained(
    dev_logs: Sequence[NestedTaskLog],
    *,
    lambda_cost: float = 0.05,
    max_rounds: int = 3,
    seed: int = 41,
) -> dict[str, PolicyEvaluationReport]:
    """Forward-chained cross-fitting over chronological DEV blocks (§9.6)."""
    for log in dev_logs:
        if log.split != SplitKind.DEV:
            raise ValueError(f"P1 violation: forward-chained DEV fitting received {log.split.value} log")

    blocks = sorted({l.block_id for l in dev_logs})
    if len(blocks) < 2:
        raise ValueError("forward-chained cross-fitting requires at least 2 chronological blocks")

    by_block: dict[str, list[NestedTaskLog]] = {b: [] for b in blocks}
    for log in dev_logs:
        by_block[log.block_id].append(log)

    fixed_arms = ["accept", "retry"] + [f"r={r}" for r in range(1, max_rounds + 1)]
    selections: dict[str, list[tuple[NestedTaskLog, str]]] = {f"fixed:{a}": [] for a in fixed_arms}
    selections["heuristic:t0-or-actionable"] = []
    selections["learned:logistic-stopping"] = []
    selections["learned:contextual-thompson"] = []
    selections["oracle"] = []

    heuristic = HeuristicStoppingPolicy(max_rounds=max_rounds)
    oracle = OraclePolicy(lambda_cost=lambda_cost)

    for idx in range(1, len(blocks)):
        train_logs = [l for b in blocks[:idx] for l in by_block[b]]
        eval_logs = by_block[blocks[idx]]

        logistic = LogisticStoppingPolicy(lambda_cost=lambda_cost, max_rounds=max_rounds)
        logistic.fit(train_logs)
        thompson = ContextualThompsonPolicy(
            lambda_cost=lambda_cost, max_rounds=max_rounds, seed=seed + idx, sample_on_select=True
        )
        thompson.fit(train_logs)

        for log in eval_logs:
            for a in fixed_arms:
                selections[f"fixed:{a}"].append((log, FixedBudgetPolicy(a).select_arm(log)))
            selections["heuristic:t0-or-actionable"].append((log, heuristic.select_arm(log)))
            selections["learned:logistic-stopping"].append((log, logistic.select_arm(log)))
            selections["learned:contextual-thompson"].append((log, thompson.select_arm(log, sample=True)))
            selections["oracle"].append((log, oracle.select_arm(log)))

    return {
        name: _summarize_policy_selections(name, sel, lambda_cost=lambda_cost, seed=seed)
        for name, sel in selections.items()
    }


def confirm_allocator_on_holdout(
    *,
    policies: Sequence[AllocatorPolicy],
    holdout_logs: Sequence[NestedTaskLog],
    exposure_ledger: ExposureLedger,
    decision_id: str,
    baseline_policy_name: str | None = None,
    candidate_policy_name: str | None = None,
    lambda_cost: float = 0.05,
    margin_required: float = 0.0,
    seed: int = 41,
) -> dict[str, PolicyEvaluationReport]:
    """Confirm trained policies on HOLDOUT tasks run once at `R_max`, enforcing HOLDOUT split & P9 exposure."""
    for log in holdout_logs:
        if log.split != SplitKind.HOLDOUT:
            raise ValueError(f"P1/P9 violation: confirm_allocator_on_holdout received {log.split.value} log {log.task_id}")

    reports: dict[str, PolicyEvaluationReport] = {}
    for pol in policies:
        sel = [(log, pol.select_arm(log)) for log in holdout_logs]
        reports[pol.name] = _summarize_policy_selections(pol.name, sel, lambda_cost=lambda_cost, seed=seed)

    # Compute meaningful Ladder delta between candidate policy and baseline (excluding oracle!)
    non_oracle = [r for name, r in reports.items() if name != "oracle"]
    if baseline_policy_name and candidate_policy_name and baseline_policy_name in reports and candidate_policy_name in reports:
        obs_delta = reports[candidate_policy_name].mean_reward - reports[baseline_policy_name].mean_reward
    elif len(non_oracle) >= 2:
        obs_delta = max(r.mean_reward for r in non_oracle) - non_oracle[0].mean_reward
    else:
        obs_delta = 0.0

    exposure_ledger.record_decision_batch(
        [log.group_id for log in holdout_logs],
        decision_id=decision_id,
        margin_required=margin_required,
        observed_delta=round(obs_delta, 4),
        timestamp=utc_now_iso(),
    )
    return reports


@dataclass(frozen=True)
class SignalPurchaseLog:
    task_id: str
    group_id: str
    signal_name: str
    action_purchased: bool
    propensity: float
    reward: float
    features: tuple[float, ...] = ()
    repository: str = "java"


@dataclass(frozen=True)
class OffPolicyEstimate:
    signal_name: str
    n_observations: int
    ips_value_purchase: float
    ips_value_skip: float
    ips_lift: float
    hajek_lift: float
    dr_value_purchase: float
    dr_value_skip: float
    dr_lift: float
    dr_lift_ci: tuple[float, float]

    def to_dict(self) -> dict[str, Any]:
        return {
            "signal_name": self.signal_name,
            "n_observations": self.n_observations,
            "ips_value_purchase": self.ips_value_purchase,
            "ips_value_skip": self.ips_value_skip,
            "ips_lift": self.ips_lift,
            "hajek_lift": self.hajek_lift,
            "dr_value_purchase": self.dr_value_purchase,
            "dr_value_skip": self.dr_value_skip,
            "dr_lift": self.dr_lift,
            "dr_lift_ci": list(self.dr_lift_ci),
        }


def _fit_ridge_outcome_model(rows: Sequence[tuple[tuple[float, ...], float]], reg: float = 1.0) -> list[float]:
    if not rows:
        return []
    dim = len(rows[0][0])
    if dim == 0:
        return [sum(y for _x, y in rows) / len(rows)]
    a = [[reg if i == j else 0.0 for j in range(dim)] for i in range(dim)]
    b = [0.0] * dim
    for x, y in rows:
        for i in range(dim):
            b[i] += x[i] * y
            for j in range(dim):
                a[i][j] += x[i] * x[j]
    return _solve_linear_system(a, b)


def _predict_outcome(weights: Sequence[float], x: Sequence[float], fallback: float) -> float:
    if not weights:
        return fallback
    if not x:
        return weights[0]
    return sum(wi * xi for wi, xi in zip(weights, x))


def reference_ips_dr(
    logs: Sequence[SignalPurchaseLog],
    *,
    mu1: Sequence[float],
    mu0: Sequence[float],
) -> tuple[float, float, float, float]:
    """Independent minimal executable reference oracle for IPS and Doubly Robust estimators (LFM).

    Never called by production `evaluate_optional_signal_offpolicy`.
    """
    n = len(logs)
    if n == 0:
        return (0.0, 0.0, 0.0, 0.0)
    ips1 = 0.0
    ips0 = 0.0
    dr1 = 0.0
    dr0 = 0.0
    for log, m1, m0 in zip(logs, mu1, mu0):
        p = log.propensity
        if not (0.0 < p < 1.0):
            raise ValueError(f"invalid propensity {p}; must be strictly in (0, 1)")
        a = 1.0 if log.action_purchased else 0.0
        ips1 += (a / p) * log.reward
        ips0 += ((1.0 - a) / (1.0 - p)) * log.reward
        dr1 += m1 + (a / p) * (log.reward - m1)
        dr0 += m0 + ((1.0 - a) / (1.0 - p)) * (log.reward - m0)
    return (ips1 / n, ips0 / n, dr1 / n, dr0 / n)


def _group_fold(group_id: str) -> int:
    return int(hashlib.sha256(group_id.encode("utf-8")).hexdigest()[:4], 16) % 2


def evaluate_optional_signal_offpolicy(
    logs: Sequence[SignalPurchaseLog],
    *,
    signal_name: str = "reviewer",
    seed: int = 53,
) -> OffPolicyEstimate:
    """Compute IPS, Hájek IPS, and group-cross-fitted Doubly Robust (DR) lift independently of `reference_ips_dr`."""
    n = len(logs)
    if n == 0:
        return OffPolicyEstimate(signal_name, 0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, (0.0, 0.0))

    for l in logs:
        if not (0.0 < l.propensity < 1.0):
            raise ValueError(f"propensity must be strictly in (0, 1), got {l.propensity}")

    treated = [(l.features, l.reward) for l in logs if l.action_purchased]
    control = [(l.features, l.reward) for l in logs if not l.action_purchased]
    mean_t = sum(y for _x, y in treated) / len(treated) if treated else 0.0
    mean_c = sum(y for _x, y in control) / len(control) if control else 0.0

    # Group-based 2-fold cross-fitting so same-group tasks never split across train & eval folds
    folds = [_group_fold(l.group_id) for l in logs]
    w1_f0 = _fit_ridge_outcome_model([(l.features, l.reward) for l, f in zip(logs, folds) if f == 0 and l.action_purchased])
    w1_f1 = _fit_ridge_outcome_model([(l.features, l.reward) for l, f in zip(logs, folds) if f == 1 and l.action_purchased])
    w0_f0 = _fit_ridge_outcome_model([(l.features, l.reward) for l, f in zip(logs, folds) if f == 0 and not l.action_purchased])
    w0_f1 = _fit_ridge_outcome_model([(l.features, l.reward) for l, f in zip(logs, folds) if f == 1 and not l.action_purchased])

    ips1_sum = 0.0
    ips0_sum = 0.0
    w_sum1 = 0.0
    w_sum0 = 0.0
    dr1_sum = 0.0
    dr0_sum = 0.0
    dr_terms_by_cluster: dict[tuple[str, str], list[float]] = {}

    for l, fold in zip(logs, folds):
        w1 = w1_f1 if fold == 0 else w1_f0
        w0 = w0_f1 if fold == 0 else w0_f0
        m1 = _predict_outcome(w1, l.features, mean_t)
        m0 = _predict_outcome(w0, l.features, mean_c)

        if l.action_purchased:
            wt = 1.0 / l.propensity
            ips1_sum += wt * l.reward
            w_sum1 += wt
            psi1 = m1 + wt * (l.reward - m1)
            psi0 = m0
        else:
            wc = 1.0 / (1.0 - l.propensity)
            ips0_sum += wc * l.reward
            w_sum0 += wc
            psi1 = m1
            psi0 = m0 + wc * (l.reward - m0)

        dr1_sum += psi1
        dr0_sum += psi0
        dr_terms_by_cluster.setdefault((l.repository, l.group_id), []).append(psi1 - psi0)

    ips1 = ips1_sum / n
    ips0 = ips0_sum / n
    hajek1 = (ips1_sum / w_sum1) if w_sum1 > 0 else 0.0
    hajek0 = (ips0_sum / w_sum0) if w_sum0 > 0 else 0.0
    dr1 = dr1_sum / n
    dr0 = dr0_sum / n

    return OffPolicyEstimate(
        signal_name=signal_name,
        n_observations=n,
        ips_value_purchase=round(ips1, 4),
        ips_value_skip=round(ips0, 4),
        ips_lift=round(ips1 - ips0, 4),
        hajek_lift=round(hajek1 - hajek0, 4),
        dr_value_purchase=round(dr1, 4),
        dr_value_skip=round(dr0, 4),
        dr_lift=round(dr1 - dr0, 4),
        dr_lift_ci=_cluster_ci(dr_terms_by_cluster, seed=seed),
    )


# ── D-9: EvoH-B ε-randomized B3 allocation (width k ∈ {0,1,2}, seq continue, purchases) ──────


VALID_B3_PURCHASES = frozenset({"pit", "extra_replicate", "conditioned_tests", "ablation"})
# Purchases the runner executes via B3 (D-9). Ablations are a fixed, logged step of every main-arm
# task whose selected tree differs from its parent, so B3 keeps width, continue and extra replicates.
# `decide_purchase` refuses any non-executable kind, so no propensity is ever logged for an
# unexecuted purchase.
EXECUTABLE_PURCHASES = frozenset({"extra_replicate"})
AGG_WIDTHS: tuple[int, ...] = (0, 1, 2)


@dataclass(frozen=True)
class B3AllocationContext:
    """D-9 decision-time features (T0/T1/archive/LID only — never D/V/F).

    `lid_satisfied` is three-valued (`lid_telemetry.combine_lid_status`): None means the LID
    measurement is unavailable. The feature vector encodes it as a missing value — the LID feature
    is 0 and the separate `lid_unavailable` indicator is 1 — never as a measured False.
    """

    base_disagreement_count: int = 0
    fitness_spread: float = 0.0
    probe_pass_fraction: float | None = None
    b1_divergence_count: int = 0
    retrieval_top_score: float = 0.0
    lid_satisfied: bool | None = None
    parent_value: float = 0.5
    base_t0_all_passed: bool = False

    def as_vector(self) -> list[float]:
        lid = self.lid_satisfied
        return [
            1.0,
            min(1.0, float(self.base_disagreement_count) / 5.0),
            max(0.0, min(1.0, float(self.fitness_spread))),
            float(self.probe_pass_fraction) if self.probe_pass_fraction is not None else 0.5,
            min(1.0, float(self.b1_divergence_count) / 5.0),
            max(0.0, min(1.0, float(self.retrieval_top_score))),
            1.0 if (lid is not None and bool(lid)) else 0.0,
            max(0.0, min(1.0, float(self.parent_value))),
            1.0 if self.base_t0_all_passed else 0.0,
            1.0 if lid is None else 0.0,
        ]


# Names of `B3AllocationContext.as_vector` entries. `lid_unavailable` (index 9) was added after the
# first trained states: `EpsilonRandomizedB3Allocator.from_dict` pads a 9-feature state with it.
B3_FEATURE_NAMES: tuple[str, ...] = (
    "intercept", "base_disagreement", "fitness_spread", "probe_pass_fraction", "b1_divergence",
    "retrieval_top_score", "lid_satisfied", "parent_value", "base_t0_all_passed", "lid_unavailable",
)
B3_FEATURE_DIM = len(B3_FEATURE_NAMES)
_B3_LEGACY_FEATURE_DIM = 9


# Declared D-9 reward constants. λ comes from `evoh.toml [allocation] lambda_cost` (passed in by the
# caller; `lambda_from_config`); DEFAULT_LAMBDA_COST is the declared protocol default. The cost is
# normalized by the stock-run cost on the same task; when the caller cannot supply it, the declared
# stock Luna #medium rollout cost measured in the pilot (ROLE_DEFAULT_USD["executor"]) is used.
DEFAULT_STOCK_RUN_COST_USD: float = 0.04


def lambda_from_config(cfg: Any | None = None) -> float:
    """λ for R = Q − λ·C_norm from `[allocation] lambda_cost` (declared default 0.05)."""
    if cfg is None:
        from .config import resolve_config

        cfg = resolve_config()
    alloc = getattr(cfg, "allocation", None) or {}
    try:
        return float(alloc.get("lambda_cost", DEFAULT_LAMBDA_COST))
    except (TypeError, ValueError):
        return DEFAULT_LAMBDA_COST


def normalized_cost(cost_usd: float, stock_cost_usd: float | None) -> float:
    """C_norm = task cost USD / stock-run cost USD on the same task (declared fallback when unknown)."""
    stock = float(stock_cost_usd) if stock_cost_usd is not None and float(stock_cost_usd) > 0 else DEFAULT_STOCK_RUN_COST_USD
    return round(max(0.0, float(cost_usd)) / stock, 6)


def compute_b3_reward(
    quality: float | None,
    *,
    cost_usd: float,
    stock_cost_usd: float | None,
    lambda_cost: float = DEFAULT_LAMBDA_COST,
) -> float | None:
    """D-9 reward R = Q − λ·C_norm (None when the settled quality is missing: excluded)."""
    if quality is None:
        return None
    return round(float(quality) - float(lambda_cost) * normalized_cost(cost_usd, stock_cost_usd), 6)


def _record_round(rec: Mapping[str, Any]) -> int | None:
    """Round index of a ledger record: None/empty -> 0 (task-level setup); unparseable -> None."""
    raw = rec.get("round_index")
    if raw is None or raw == "":
        return 0
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def ledger_cost_by_role(
    records: Sequence[Mapping[str, Any]],
    *,
    task_id: str,
    max_round_idx: int,
    role_default_usd: Mapping[str, float] = ROLE_DEFAULT_USD,
) -> tuple[float, dict[str, float], dict[str, Any]]:
    """Ledger dollars by role for one stopping point: records with `round_index <= max_round_idx`.

    - `round_index` may be an int or a numeric string; records without one are task-level setup
      (base runs, pre-propose analysis) and count from round 0 on; unparseable values are skipped
      and reported.
    - Only closed records count (`actual` present or an observed `copilot_cost_usd`). A closed record
      without an observed cost uses the declared per-role fallback and is reported as estimated.
    """
    by_role: dict[str, float] = {}
    total = 0.0
    detail: dict[str, Any] = {"records": 0, "unattributed_round": 0, "estimated": 0, "skipped_bad_round": 0}
    for rec in records:
        if rec.get("task_id") != task_id:
            continue
        r_raw = rec.get("round_index")
        if r_raw is None or r_raw == "":
            r_idx = 0
            detail["unattributed_round"] += 1
        else:
            try:
                r_idx = int(r_raw)
            except (TypeError, ValueError):
                detail["skipped_bad_round"] += 1
                continue
        if r_idx > max_round_idx:
            continue
        usd = rec.get("copilot_cost_usd")
        if usd is None and isinstance(rec.get("actual"), Mapping):
            usd = rec["actual"].get("cost_usd")
        role = str(rec.get("role") or "unknown")
        if usd is None:
            if rec.get("actual") is None or rec.get("replayed"):
                continue
            usd = float(role_default_usd.get(role, 0.0))
            detail["estimated"] += 1
        try:
            val = float(usd)
        except (TypeError, ValueError):
            continue
        detail["records"] += 1
        if val > 0.0:
            by_role[role] = round(by_role.get(role, 0.0) + val, 6)
            total += val
    return round(total, 6), by_role, detail


@dataclass(frozen=True)
class B3WidthDecision:
    action: str  # "agg_k=0" | "agg_k=1" | "agg_k=2" (the EXECUTED action)
    agg_k: int
    propensity: float  # == probabilities[action]: the executed action's probability under the behaviour policy
    mode: str  # "logged" | "acting"
    policy_version: str
    probabilities: Mapping[str, float]  # behaviour policy over the ALLOWED widths only
    features: Mapping[str, Any]
    enforced: bool = True  # True when the learned policy's choice is the executed action
    policy_action: str | None = None  # learned-policy choice (logged arm: recorded, not enforced)
    policy_propensity: float | None = None
    behavior: str = "heuristic-eps"
    allowed_widths: tuple[int, ...] = AGG_WIDTHS
    policy_probabilities: Mapping[str, float] | None = None  # learned policy over the allowed widths (logged arm)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class B3ContinueDecision:
    action: str  # "continue" | "stop" (the EXECUTED action)
    propensity: float  # == probabilities[action]
    round_index: int
    mode: str
    policy_version: str
    probabilities: Mapping[str, float]
    features: Mapping[str, Any]
    enforced: bool = True
    policy_action: str | None = None
    policy_propensity: float | None = None
    behavior: str = "heuristic-eps"
    policy_probabilities: Mapping[str, float] | None = None  # learned policy (logged arm)

    @property
    def continue_round(self) -> bool:
        return self.action == "continue"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class B3PurchaseDecision:
    action: str  # "buy:<kind>" | "skip:<kind>"
    purchase_kind: str
    buy: bool
    propensity: float  # == probabilities[action]
    mode: str
    policy_version: str
    enforced: bool = True
    probabilities: Mapping[str, float] | None = None  # {"buy:<kind>": p, "skip:<kind>": 1 - p}

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _sample(probs: Mapping[Any, float], order: Sequence[Any], seed: int) -> Any:
    r = random.Random(seed).random()
    cum = 0.0
    for k in order:
        cum += probs[k]
        if r <= cum and probs[k] > 0:
            return k
    return max((k for k in order if probs[k] > 0), key=lambda k: order.index(k), default=order[-1])


def _restrict(probs: Mapping[Any, float], allowed: Sequence[Any], order: Sequence[Any]) -> dict[Any, float]:
    """`probs` renormalized over `allowed` (6-decimal exact sum, like the policies' own mixtures).

    With every action allowed the distribution is returned unchanged.
    """
    if set(allowed) == set(order):
        return {k: probs[k] for k in order}
    keep = [k for k in order if k in set(allowed)]
    total = sum(float(probs[k]) for k in keep)
    if total <= 0.0:
        out = {k: round(1.0 / len(keep), 6) for k in keep}
    else:
        out = {k: round(float(probs[k]) / total, 6) for k in keep}
    resid = round(1.0 - sum(out.values()), 6)
    top = max(keep, key=lambda k: out[k])
    out[top] = round(out[top] + resid, 6)
    return out


def _ridge_new(dim: int, reg: float = 2.0) -> list[list[float]]:
    return [[reg if i == j else 0.0 for j in range(dim)] for i in range(dim)]


def _pad_ridge(mat: list[list[float]], at: int, reg: float = 2.0) -> list[list[float]]:
    """Insert a feature at index `at` that was 0 in every past observation (prior `reg` only)."""
    out = [row[:at] + [0.0] + row[at:] for row in mat]
    out.insert(at, [0.0] * (len(mat) + 1))
    out[at][at] = reg
    return out


def _pad_vec(vec: list[float], at: int) -> list[float]:
    return vec[:at] + [0.0] + vec[at:]


class EpsilonRandomizedB3Allocator:
    """D-9 allocator: ε-randomized heuristic first, then softmax contextual policy after >= 2 blocks.

    - Reward R = Q − λ·C_norm with C_norm = task cost USD / stock-run cost USD (`compute_b3_reward`).
    - `mode="acting"` executes the policy's sampled action (`enforced=True`). `mode="logged"` keeps the
      ε-randomized heuristic as the executed behaviour policy and records the learned policy's choice
      and propensity alongside (`enforced=False` once a learned policy exists). The two are separate arms.
    - The full learned model (xtx/xty/counts, ε, λ, temperature, versions) round-trips through
      `to_dict`/`from_dict`; a restored allocator decides identically.
    """

    WIDTHS = AGG_WIDTHS
    CONT_ACTIONS = ("stop", "continue")

    def __init__(
        self,
        *,
        epsilon: float = 0.15,
        lambda_cost: float = DEFAULT_LAMBDA_COST,
        mode: str = "logged",  # "logged" | "acting"
        default_k: int = 1,
        enabled: bool = True,
        temperature: float = 0.35,
    ) -> None:
        if mode not in ("logged", "acting"):
            raise ValueError(f"B3 mode must be 'logged' or 'acting', got {mode!r}")
        self.epsilon = max(0.05, min(0.50, float(epsilon)))
        self.lambda_cost = float(lambda_cost)
        self.mode = mode
        self.default_k = default_k
        self.enabled = enabled
        self.temperature = float(temperature)
        self._dim = B3_FEATURE_DIM
        self._xtx: dict[int, list[list[float]]] = {k: _ridge_new(self._dim) for k in self.WIDTHS}
        self._xty: dict[int, list[float]] = {k: [0.0] * self._dim for k in self.WIDTHS}
        self._counts: dict[int, int] = {k: 0 for k in self.WIDTHS}
        self._cdim = self._dim + 1
        self._cxtx: dict[str, list[list[float]]] = {a: _ridge_new(self._cdim) for a in self.CONT_ACTIONS}
        self._cxty: dict[str, list[float]] = {a: [0.0] * self._cdim for a in self.CONT_ACTIONS}
        self._ccounts: dict[str, int] = {a: 0 for a in self.CONT_ACTIONS}
        self.blocks_observed = 0
        self.blocks_seen: list[str] = []
        self.version = "b3-d9:heuristic-eps"

    @property
    def uses_learned_policy(self) -> bool:
        return self.blocks_observed >= 2

    # ── width ───────────────────────────────────────────────────────────────────────────────

    def _heuristic_preferred_k(self, ctx: B3AllocationContext) -> int:
        # k=0 only on POSITIVE evidence that the base already solves the task: every probe reading
        # passes (not merely "no probe"), all base runs pass T0 and they agree. T0 is compile plus
        # visible tests, so T0 alone is not evidence; unknown probes fall back to `default_k`.
        if (
            ctx.probe_pass_fraction is not None
            and float(ctx.probe_pass_fraction) >= 1.0
            and ctx.base_t0_all_passed
            and ctx.base_disagreement_count == 0
        ):
            return 0
        if ctx.base_disagreement_count >= 2 or ctx.fitness_spread >= 0.35:
            return 1
        return self.default_k

    def _heuristic_width_probabilities(self, ctx: B3AllocationContext) -> dict[int, float]:
        eps = self.epsilon
        pref = self._heuristic_preferred_k(ctx)
        return {k: round((1.0 - eps) + eps / 3.0 if k == pref else eps / 3.0, 6) for k in self.WIDTHS}

    def _softmax_probs(self, scores: Mapping[Any, float], order: Sequence[Any]) -> dict[Any, float]:
        eps = self.epsilon
        n = len(order)
        max_s = max(scores.values())
        exps = {k: math.exp((scores[k] - max_s) / max(self.temperature, 1e-4)) for k in order}
        sum_e = sum(exps.values()) or 1.0
        probs = {k: round((1.0 - eps) * (exps[k] / sum_e) + eps / n, 6) for k in order}
        resid = round(1.0 - sum(probs.values()), 6)
        top = max(order, key=lambda k: probs[k])
        probs[top] = round(probs[top] + resid, 6)
        return probs

    def _learned_width_probabilities(self, ctx: B3AllocationContext) -> dict[int, float]:
        x = ctx.as_vector()
        scores: dict[int, float] = {}
        for k in self.WIDTHS:
            if self._counts[k] == 0:
                scores[k] = 0.0
            else:
                w = _solve_linear_system(self._xtx[k], self._xty[k])
                scores[k] = sum(wi * xi for wi, xi in zip(w, x))
        return self._softmax_probs(scores, self.WIDTHS)

    def _width_probabilities(self, ctx: B3AllocationContext) -> dict[int, float]:
        """Probabilities of the policy that EXECUTES under the current mode (over all widths)."""
        if not self.enabled:
            return {k: (1.0 if k == self.default_k else 0.0) for k in self.WIDTHS}
        if self.uses_learned_policy and self.mode == "acting":
            return self._learned_width_probabilities(ctx)
        return self._heuristic_width_probabilities(ctx)

    def _allowed_widths(self, allowed_widths: Sequence[int]) -> tuple[int, ...]:
        if isinstance(allowed_widths, (str, bytes)):
            raise ValueError("allowed_widths must be a sequence of integers")
        wanted: set[int] = set()
        for k in allowed_widths:
            if isinstance(k, bool) or not isinstance(k, int) or k not in self.WIDTHS:
                raise ValueError(f"allowed width {k!r} is not one of {self.WIDTHS}")
            wanted.add(k)
        if not wanted:
            raise ValueError(f"allowed_widths must name at least one width of {self.WIDTHS}")
        return tuple(k for k in self.WIDTHS if k in wanted)

    def decide_agg_width(self, ctx: B3AllocationContext, *, seed: int, allowed_widths: Sequence[int] = AGG_WIDTHS) -> B3WidthDecision:
        """Randomized agg width over the widths the caller can EXECUTE (P16).

        The behaviour policy (ε-heuristic, or the learned softmax in `acting` mode) is renormalized
        over `allowed_widths` and sampled there, so the recorded `probabilities` cover only allowed
        widths and `propensity == probabilities[action]` for the executed width (never a sampled
        width the caller then caps). In `logged` mode the learned recommendation is drawn from the
        learned policy restricted the same way (`policy_probabilities`). A disabled allocator
        executes `default_k` (or the nearest allowed width below it, else the smallest) with
        propensity 1. Deterministic for a seed.
        """
        allowed = self._allowed_widths(allowed_widths)
        if not self.enabled:
            below = [k for k in allowed if k <= self.default_k]
            k_exec = below[-1] if below else allowed[0]
            return B3WidthDecision(
                action=f"agg_k={k_exec}", agg_k=k_exec, propensity=1.0, mode=self.mode,
                policy_version=self.version, probabilities={f"agg_k={k}": (1.0 if k == k_exec else 0.0) for k in allowed},
                features=asdict(ctx), enforced=True, behavior="disabled", allowed_widths=allowed,
            )
        probs = _restrict(self._width_probabilities(ctx), allowed, self.WIDTHS)
        chosen = _sample(probs, allowed, seed)
        policy_action = policy_prop = policy_probs = None
        enforced = True
        behavior = "learned-softmax" if (self.uses_learned_policy and self.mode == "acting") else "heuristic-eps"
        if self.uses_learned_policy and self.mode == "logged":
            lp = _restrict(self._learned_width_probabilities(ctx), allowed, self.WIDTHS)
            pk = _sample(lp, allowed, seed + 7919)
            policy_action, policy_prop, enforced = f"agg_k={pk}", lp[pk], False
            policy_probs = {f"agg_k={k}": v for k, v in lp.items()}
        return B3WidthDecision(
            action=f"agg_k={chosen}",
            agg_k=chosen,
            propensity=probs[chosen],
            mode=self.mode,
            policy_version=self.version,
            probabilities={f"agg_k={k}": v for k, v in probs.items()},
            features=asdict(ctx),
            enforced=enforced,
            policy_action=policy_action,
            policy_propensity=policy_prop,
            behavior=behavior,
            allowed_widths=allowed,
            policy_probabilities=policy_probs,
        )

    # ── sequential continue ─────────────────────────────────────────────────────────────────

    def _cont_vector(self, ctx: B3AllocationContext, round_index: int) -> list[float]:
        return ctx.as_vector() + [min(1.0, max(0, int(round_index)) / 3.0)]

    def _heuristic_continue_probabilities(self, ctx: B3AllocationContext, round_index: int) -> dict[str, float]:
        eps = self.epsilon
        want_continue = (not ctx.base_t0_all_passed) or ctx.base_disagreement_count > 0 or (
            ctx.probe_pass_fraction is not None and ctx.probe_pass_fraction < 1.0
        )
        if round_index >= 3:
            want_continue = False
        pref = "continue" if want_continue else "stop"
        return {a: round((1.0 - eps) + eps / 2.0 if a == pref else eps / 2.0, 6) for a in self.CONT_ACTIONS}

    def _learned_continue_probabilities(self, ctx: B3AllocationContext, round_index: int) -> dict[str, float]:
        x = self._cont_vector(ctx, round_index)
        scores: dict[str, float] = {}
        for a in self.CONT_ACTIONS:
            if self._ccounts[a] == 0:
                scores[a] = 0.0
            else:
                w = _solve_linear_system(self._cxtx[a], self._cxty[a])
                scores[a] = sum(wi * xi for wi, xi in zip(w, x))
        return self._softmax_probs(scores, self.CONT_ACTIONS)

    def decide_continue(self, ctx: B3AllocationContext, *, round_index: int, seed: int) -> B3ContinueDecision:
        """Randomized decision whether to run sequential round `round_index` (logged propensity, P16).

        `action` is the behaviour policy's sample and `propensity == probabilities[action]`; the
        caller must EXECUTE `action` for the propensity to describe what happened. The learned
        recommendation (`logged` mode) is recorded separately in `policy_action` /
        `policy_propensity` / `policy_probabilities` and is never the executed action.
        """
        if not self.enabled:
            return B3ContinueDecision("continue", 1.0, int(round_index), self.mode, self.version,
                                      {"continue": 1.0, "stop": 0.0}, asdict(ctx), True, None, None, "disabled")
        learned_acting = self.uses_learned_policy and self.mode == "acting"
        probs = (
            self._learned_continue_probabilities(ctx, round_index)
            if learned_acting
            else self._heuristic_continue_probabilities(ctx, round_index)
        )
        chosen = _sample(probs, self.CONT_ACTIONS, seed)
        policy_action = policy_prop = policy_probs = None
        enforced = True
        if self.uses_learned_policy and self.mode == "logged":
            lp = self._learned_continue_probabilities(ctx, round_index)
            pa = _sample(lp, self.CONT_ACTIONS, seed + 7919)
            policy_action, policy_prop, enforced, policy_probs = pa, lp[pa], False, dict(lp)
        return B3ContinueDecision(
            action=chosen,
            propensity=probs[chosen],
            round_index=int(round_index),
            mode=self.mode,
            policy_version=self.version,
            probabilities=dict(probs),
            features={**asdict(ctx), "round_index": int(round_index)},
            enforced=enforced,
            policy_action=policy_action,
            policy_propensity=policy_prop,
            behavior="learned-softmax" if learned_acting else "heuristic-eps",
            policy_probabilities=policy_probs,
        )

    # ── purchases ───────────────────────────────────────────────────────────────────────────

    def decide_purchase(
        self,
        purchase_kind: str,
        ctx: B3AllocationContext,
        *,
        seed: int,
        allowed_kinds: frozenset[str] | Sequence[str] = EXECUTABLE_PURCHASES,
    ) -> B3PurchaseDecision:
        """Randomized buy/skip of one purchase the caller can EXECUTE (`allowed_kinds`, default
        `EXECUTABLE_PURCHASES`); any other kind raises `ValueError`, so no propensity is logged for
        a purchase that cannot be executed. `propensity == probabilities[action]`."""
        if purchase_kind not in VALID_B3_PURCHASES:
            raise ValueError(f"unknown B3 purchase kind {purchase_kind!r}; valid: {sorted(VALID_B3_PURCHASES)}")
        allowed = frozenset(allowed_kinds)
        unknown = sorted(allowed - VALID_B3_PURCHASES)
        if unknown:
            raise ValueError(f"allowed_kinds names unknown purchase kind(s) {unknown}; valid: {sorted(VALID_B3_PURCHASES)}")
        if purchase_kind not in allowed:
            raise ValueError(f"B3 purchase {purchase_kind!r} is not executable by this caller (allowed: {sorted(allowed)}); "
                             f"no decision or propensity is logged for it")
        buy_a, skip_a = f"buy:{purchase_kind}", f"skip:{purchase_kind}"
        if not self.enabled:
            return B3PurchaseDecision(skip_a, purchase_kind, False, 1.0, self.mode, self.version,
                                      probabilities={buy_a: 0.0, skip_a: 1.0})
        # Heuristic purchase probability mixed with exploration floor ε
        want = (
            (purchase_kind in ("pit", "extra_replicate") and ctx.base_disagreement_count > 0)
            or (purchase_kind == "conditioned_tests" and ctx.fitness_spread >= 0.2)
            or (purchase_kind == "ablation" and ctx.b1_divergence_count > 0)
        )
        p_buy = round((1.0 - self.epsilon) + 0.5 * self.epsilon if want else 0.5 * self.epsilon, 6)
        p_skip = round(1.0 - p_buy, 6)
        rng = random.Random(seed)
        buy = rng.random() < p_buy
        return B3PurchaseDecision(
            action=buy_a if buy else skip_a,
            purchase_kind=purchase_kind,
            buy=buy,
            propensity=p_buy if buy else p_skip,
            mode=self.mode,
            policy_version=self.version,
            probabilities={buy_a: p_buy, skip_a: p_skip},
        )

    # ── block-end update ────────────────────────────────────────────────────────────────────

    def observation_reward(self, obs: Mapping[str, Any]) -> float | None:
        """R = Q − λ·C_norm for one observation (`cost_norm`, else `cost_usd / stock_cost_usd`)."""
        q = obs.get("quality")
        if q is None:
            return None
        if obs.get("cost_norm") is not None:
            return round(float(q) - self.lambda_cost * float(obs["cost_norm"]), 6)
        return compute_b3_reward(
            float(q),
            cost_usd=float(obs.get("cost_usd") or 0.0),
            stock_cost_usd=obs.get("stock_cost_usd"),
            lambda_cost=self.lambda_cost,
        )

    def update_block(self, *, block_id: str, observations: Sequence[Mapping[str, Any]]) -> None:
        """Block-end only update from settled DEV outcomes (P1, P7); idempotent per `block_id` (P20).

        Width observations: `{"split", "agg_k", "quality", "cost_usd", "stock_cost_usd"|"cost_norm", "ctx"}`.
        Continue observations: `{"kind": "continue", "action": "continue"|"stop", "round_index", ...}`.
        Observations with `quality=None` (missing/inconclusive labels) are excluded.
        """
        if block_id in self.blocks_seen:
            return
        for obs in observations:
            if str(obs.get("split", "DEV")) != SplitKind.DEV.value:
                raise ValueError(f"P1 violation: B3 update refused non-DEV split {obs.get('split')!r}")
        for obs in observations:
            rew = self.observation_reward(obs)
            if rew is None:
                continue
            ctx = obs["ctx"]
            if not isinstance(ctx, B3AllocationContext):
                ctx = B3AllocationContext(**{k: v for k, v in dict(ctx).items() if k in B3AllocationContext.__dataclass_fields__})
            if obs.get("kind") == "continue":
                a = str(obs.get("action"))
                if a not in self.CONT_ACTIONS:
                    continue
                x = self._cont_vector(ctx, int(obs.get("round_index", 0)))
                for i in range(self._cdim):
                    self._cxty[a][i] += rew * x[i]
                    for j in range(self._cdim):
                        self._cxtx[a][i][j] += x[i] * x[j]
                self._ccounts[a] += 1
                continue
            k = int(obs["agg_k"])
            if k not in self.WIDTHS:
                continue
            x = ctx.as_vector()
            for i in range(self._dim):
                self._xty[k][i] += rew * x[i]
                for j in range(self._dim):
                    self._xtx[k][i][j] += x[i] * x[j]
            self._counts[k] += 1
        self.blocks_observed += 1
        self.blocks_seen.append(block_id)
        kind = "learned-softmax" if self.uses_learned_policy else "heuristic-eps"
        self.version = f"b3-d9:{kind}:{block_id}"

    # ── persistence ─────────────────────────────────────────────────────────────────────────

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": "evoh-b.b3_allocator/v3",
            "feature_names": list(B3_FEATURE_NAMES),
            "version": self.version,
            "epsilon": self.epsilon,
            "lambda_cost": self.lambda_cost,
            "mode": self.mode,
            "default_k": self.default_k,
            "enabled": self.enabled,
            "temperature": self.temperature,
            "blocks_observed": self.blocks_observed,
            "blocks_seen": list(self.blocks_seen),
            "counts": {str(k): v for k, v in self._counts.items()},
            "xtx": {str(k): [list(r) for r in v] for k, v in self._xtx.items()},
            "xty": {str(k): list(v) for k, v in self._xty.items()},
            "continue_counts": dict(self._ccounts),
            "continue_xtx": {a: [list(r) for r in v] for a, v in self._cxtx.items()},
            "continue_xty": {a: list(v) for a, v in self._cxty.items()},
            "stock_cost_usd_default": DEFAULT_STOCK_RUN_COST_USD,
        }

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "EpsilonRandomizedB3Allocator":
        """Restore the FULL learned model; the restored allocator decides identically.

        A state trained before the `lid_unavailable` feature (9 width / 10 continue features) is
        padded with that feature as 0 in every past observation, so its decisions are unchanged
        for contexts with a measured LID status.
        """
        a = cls(
            epsilon=float(d.get("epsilon", 0.15)),
            lambda_cost=float(d.get("lambda_cost", DEFAULT_LAMBDA_COST)),
            mode=str(d.get("mode", "logged")),
            default_k=int(d.get("default_k", 1)),
            enabled=bool(d.get("enabled", True)),
            temperature=float(d.get("temperature", 0.35)),
        )
        a.epsilon = float(d.get("epsilon", a.epsilon))
        a.blocks_observed = int(d.get("blocks_observed", 0))
        a.blocks_seen = [str(x) for x in (d.get("blocks_seen") or ())]
        a.version = str(d.get("version", a.version))
        at = _B3_LEGACY_FEATURE_DIM  # where `lid_unavailable` sits (before the continue round feature)
        if d.get("xtx"):
            a._xtx = {int(k): [[float(x) for x in row] for row in v] for k, v in d["xtx"].items()}
            a._xtx = {k: (_pad_ridge(m, at) if len(m) == _B3_LEGACY_FEATURE_DIM else m) for k, m in a._xtx.items()}
        if d.get("xty"):
            a._xty = {int(k): [float(x) for x in v] for k, v in d["xty"].items()}
            a._xty = {k: (_pad_vec(v, at) if len(v) == _B3_LEGACY_FEATURE_DIM else v) for k, v in a._xty.items()}
        if d.get("counts"):
            a._counts = {int(k): int(v) for k, v in d["counts"].items()}
        if d.get("continue_xtx"):
            a._cxtx = {str(k): [[float(x) for x in row] for row in v] for k, v in d["continue_xtx"].items()}
            a._cxtx = {k: (_pad_ridge(m, at) if len(m) == _B3_LEGACY_FEATURE_DIM + 1 else m) for k, m in a._cxtx.items()}
        if d.get("continue_xty"):
            a._cxty = {str(k): [float(x) for x in v] for k, v in d["continue_xty"].items()}
            a._cxty = {k: (_pad_vec(v, at) if len(v) == _B3_LEGACY_FEATURE_DIM + 1 else v) for k, v in a._cxty.items()}
        if d.get("continue_counts"):
            a._ccounts = {str(k): int(v) for k, v in d["continue_counts"].items()}
        return a

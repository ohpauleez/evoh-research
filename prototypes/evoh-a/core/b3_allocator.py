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

from dataclasses import dataclass
import hashlib
import math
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


@dataclass(frozen=True)
class ArmOutcome:
    arm_name: str  # "accept" | "retry" | "r=1" | "r=2" | "r=3" | "prep"
    stopping_round: int  # -1=accept, 0=retry, 1..R_max=r=k, -2=prep
    selected_run_id: str
    t0_mandatory_passed: bool
    hidden_passed: bool | None
    normalized_cost: float
    quality_score: float


def compute_quality_score(
    *,
    t0_mandatory_passed: bool,
    hidden_passed: bool | None,
    t0_weight: float = 0.25,
    hidden_fraction: float | None = None,
) -> float:
    """Compute fixed-protocol quality Q(selected): mandatory T0 gates first (None/False -> 0.0).

    `hidden_fraction` (fail-to-pass tests passed / total) replaces the binary hidden label when
    given, so arms that fix more of the hidden behavior score higher even when none passes all.
    """
    if t0_mandatory_passed is not True:
        return 0.0
    if hidden_fraction is not None:
        return round(t0_weight + (1.0 - t0_weight) * max(0.0, min(1.0, float(hidden_fraction))), 4)
    if hidden_passed is None:
        return 1.0
    return round(t0_weight * 1.0 + (1.0 - t0_weight) * (1.0 if hidden_passed else 0.0), 4)


def compute_allocation_reward(quality: float, normalized_cost: float, *, lambda_cost: float = 0.05) -> float:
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

    def arm(self, name: str) -> ArmOutcome:
        if name not in self.arm_outcomes:
            raise KeyError(f"arm {name!r} missing from NestedTaskLog {self.task_id}")
        return self.arm_outcomes[name]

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
        retrieval: RetrievalResult | None = None,
        reports_by_round: Mapping[int, ContrastReport] | None = None,
        band: str = "band",
        stage_cost_weight: float = 0.35,
        selector_cost_weight: float = 0.10,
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

        # Observable unit normalization baseline when a `BudgetLedger` is supplied
        base1_ledger_reqs = 1.0
        if ledger is not None:
            b1_recs = [r for r in ledger.records() if r.get("run_id") == base_runs[0].run_id]
            if b1_recs and b1_recs[0].get("actual"):
                base1_ledger_reqs = max(1.0, float(b1_recs[0]["actual"].get("requests", 1)))

        arms: dict[str, ArmOutcome] = {}
        b1 = base_runs[0]
        # STRICT: `t0_mandatory_passed is True` ONLY (None/False -> False, fixing crashed-run Q=1.0 bug!)
        b1_t0 = b1.t0_mandatory_passed is True
        b1_hid = hidden_map.get(b1.run_id)
        arms["accept"] = ArmOutcome(
            arm_name="accept",
            stopping_round=-1,
            selected_run_id=b1.run_id,
            t0_mandatory_passed=b1_t0,
            hidden_passed=b1_hid,
            normalized_cost=1.0,
            quality_score=compute_quality_score(
                t0_mandatory_passed=b1_t0, hidden_passed=b1_hid, hidden_fraction=frac_map.get(b1.run_id)
            ),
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
            chosen = outcome.rollouts.get(cp.selection.chosen_label)
            if chosen is None:
                # The selector had no delivered candidate at this stopping point: the arm delivers
                # nothing, which is a valid (zero-quality) outcome rather than a missing log entry.
                norm_cost = round(
                    float(cp.cumulative_rollouts) + stage_cost_weight * float(cp.cumulative_stages) + selector_cost_weight,
                    4,
                )
                arms[cp.arm_name] = ArmOutcome(
                    arm_name=cp.arm_name,
                    stopping_round=r,
                    selected_run_id="",
                    t0_mandatory_passed=False,
                    hidden_passed=None,
                    normalized_cost=norm_cost,
                    quality_score=0.0,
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
            if ledger is not None:
                # Sum observable requests up to round r normalized by 1 stock run
                task_recs = [
                    rec
                    for rec in ledger.records()
                    if rec.get("task_id") == outcome.task_id
                    and (rec.get("round_index") is None or int(rec["round_index"]) <= r)
                    and rec.get("actual") is not None
                ]
                obs_reqs = sum(float(rec["actual"].get("requests", 0)) for rec in task_recs)
                norm_cost = round(max(1.0, obs_reqs / base1_ledger_reqs), 4) if obs_reqs > 0 else round(
                    float(cp.cumulative_rollouts) + stage_cost_weight * float(cp.cumulative_stages) + selector_cost_weight,
                    4,
                )
            else:
                norm_cost = round(
                    float(cp.cumulative_rollouts)
                    + stage_cost_weight * float(cp.cumulative_stages)
                    + selector_cost_weight,
                    4,
                )
            arms[cp.arm_name] = ArmOutcome(
                arm_name=cp.arm_name,
                stopping_round=r,
                selected_run_id=chosen.run_id,
                t0_mandatory_passed=t0_ok,
                hidden_passed=hid,
                normalized_cost=norm_cost,
                quality_score=compute_quality_score(
                    t0_mandatory_passed=t0_ok, hidden_passed=hid, hidden_fraction=frac_map.get(chosen.run_id)
                ),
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
        )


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
            gain = compute_allocation_reward(
                nxt.quality_score, nxt.normalized_cost, lambda_cost=self.lambda_cost
            ) - compute_allocation_reward(
                cur.quality_score, cur.normalized_cost, lambda_cost=self.lambda_cost
            )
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
    stage_cost_weight: float = 0.35,
    selector_cost_weight: float = 0.10,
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
        return policy.should_continue(next_round, feats)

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
        qualities.append(out.quality_score)
        costs.append(out.normalized_cost)
        rewards.append(rew)
        regrets.append(max(0.0, o_rew - rew))
        rewards_by_cluster.setdefault((log.repository, log.group_id), []).append(rew)

    n = max(1, len(selections))
    return PolicyEvaluationReport(
        policy_name=policy_name,
        tasks_evaluated=len(selections),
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

"""Analysis package of the evoh-b final evaluation (P6 of `work/evoh-b/lid-eval/README.md`; Q4 of
`work/evoh-b/lid-eval/pre-stage-b-plan.md`).

Estimators for every pre-registered hypothesis (`work/evoh-b/lid-eval/protocol/preregistration.md`), the primary
family (LID-1 as the only gate, then Holm), the overall LID verdict, the feasibility-only checkpoint report, the power
simulation and the analysis-code hash. Pure standard library (the project venv has no numpy or scipy); no model calls.

Conventions (all pre-registered):

- **Unit of analysis: the task.** Per-task values are means over a task's completed replicates; tasks that share a
  manifest group, and a composite with its constituents (P1 `lineage_group_ids`), form one CLUSTER (union-find), and
  tests and bootstraps work on cluster means.
- **Outcome-free predictors.** Condition-1 and transfer predictors use the pre-outcome PREFIX of each trajectory (the
  tool calls before the first edit, capped at the frozen k); full-trajectory versions are secondary and labelled
  concurrent association.
- **Condition 2 over two roots.** C2-P (primary): programs invoked by the kernel on fixed inputs from every task
  (probe mode, `lid_probe_analysis`), micro checks labelled by the kernel at run time and semantic checks labelled at
  analysis time (`lid_label`); the semantic family is the fault-site question only (decision 4, 2026-12-19: same change
  is descriptive, `same_change_descriptive`), standardized by truth class, and needs the held-out LM above the rule
  and always-NONE baselines (the level condition). "Every labelled check" (C2-E, LID-5, LID-3b) means the micro checks
  and the semantic checks of the declared kinds (`checks_value`). C2-PE (secondary): the
  programs' effectiveness (accepted with a dispatched sub-call). C2-E (secondary): the sub-calls of executor- and
  hook-invoked program calls in real runs. LID coverage (how much natural-use work passes through verified sub-calls)
  is descriptive, with no floor.
- **Missing outcomes are excluded, never 0.** Sub-call accuracy is correct / dispatched: a dispatched sub-call that was
  never answered counts as not correct; only `linked: true` checks count.
- **Tests.** Paired arm contrasts use the exact sign-flip permutation test of the daily gate
  (`gate.permutation_p_values`) on cluster means; bootstrap p-values use `pvalue_iters` (>= 10,000) draws and report
  their Monte Carlo error. The primary family is LID-1 as the only gate, then Holm across `PRIMARY_HOLM` (`STAGES`,
  `gatekeeping`).
- **Blinding and frozen inputs.** Pilot mode reads DEV single-task rows and pilot-panel rows of non-confirmatory
  purposes. Confirmatory mode reads only rows of `purpose: confirmatory` from the evaluation and probe ids, arms and
  DEV task list declared in `analysis_spec.json`, refuses anything undeclared, refuses labels not made by the frozen
  code, and refuses to run unless `analysis_code_sha256()` equals the frozen hash.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field, is_dataclass, replace
import datetime as _dt
import functools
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
from . import lid_probe_analysis as PA
from . import lid_telemetry as LT
from . import programs as P

SPEC_SCHEMA = "evoh.lid_eval_analysis_spec/v6"
RESULTS_SCHEMA = "evoh.lid_eval_results/v4"
POWER_SCHEMA = "evoh.lid_eval_power/v5"
FREEZE_SCHEMA = "evoh.lid_eval_freeze/v1"
CHECKPOINT_SCHEMA = "evoh.lid_eval_checkpoint/v4"
PROTOCOL_DIR = LE.PROTOCOL_DIR
SPEC_PATH = PROTOCOL_DIR / "analysis_spec.json"
FREEZE_PATH = PROTOCOL_DIR / "freeze.json"
POWER_PATH = PROTOCOL_DIR / "power.json"
CORE_DIR = Path(__file__).resolve().parent
EXPOSURE_LOG = PROTOCOL_DIR.parent / "assignment" / "exposures.jsonl"

# The primary family (preregistration §5): LID-1 is the only gate (it holds when rejected at alpha AND its AUC is at
# least 0.60); when it holds, Holm at alpha across the 7 tests of PRIMARY_HOLM. C1-NI is the Condition-1
# non-inferiority test on held-out tasks; LID-2 (Condition 2, probe mode) is the intersection-union of one-sided
# non-inferiority tests in the micro and the semantic sub-task family (one Holm slot). CG-M, the semantic decomposition
# of composites, is in the SECONDARY family (operator decision 2026-12-18: no valid test reaches useful power at the
# primary family's levels), so compositional claims at the mechanism level are secondary evidence.
GATE = "LID-1"
PRIMARY_HOLM = ("LID-2", "LID-3a", "C1-NI", "LID-4", "LID-5", "LID-3b", "CG-1")
STAGES = ((GATE,), PRIMARY_HOLM)
PRIMARY_FAMILY = tuple(h for stage in STAGES for h in stage)
SECONDARY_FAMILY = ("RET-1:s1", "RET-1:s2", "RET-2", "CAUS-1:tree", "CAUS-1:programs", "CAUS-1:interaction", "CAUS-2",
                    "C2-E", "C2-PE", "CG-M", "CG-M:rule")
# Composite roles that no analysis of this module ever includes, in either mode: pilot B's DEV composites
# (`cg_role: pilot_development`, or the runner's `pilot_development: true`; development evidence,
# `pilot-b/analyze_pilot_b.py`). Unioned with the spec's `excluded_cg_roles`, so a spec cannot readmit them.
EXCLUDED_CG_ROLES = ("pilot_development",)
# Tests that use probe-mode accuracy contrasts: never computed at the Stage A' checkpoint (variance components only).
PROBE_EFFECT_TESTS = ("LID-2", "LID-5", "CG-M", "CG-M:rule", "C2-PE")
LID_ARMS = ("stock", "h0", "h0p", "h0p-nohooks", "h0p-unbounded", "s1", "s1-noprog", "s2")
DECLARED_ARMS = LID_ARMS + ("s1-lessons", "bo4:h0p", "bo4:s1", "prep:s1", "prep:f", "rec:s1", "rec:f")
PILOT_PURPOSES = ("reference", "pilot", "checkpoint")
# Staged Stage B (operator decisions 2026-12-20; preregistration §5, §10). LID-1 gates only the tests that use
# trajectory similarity; LID-2, LID-5, CG-1 and the secondary family do not use it and are not gated.
LID1_GATED = ("C1-NI", "LID-3a", "LID-4", "LID-3b")
# The arms whose DEV references enter the similarity measures (equalized across the arms of one evaluation) when the
# similarity tests are decided: the executor arms that need no stream.
SIMILARITY_ARMS = ("stock", "h0", "h0p", "h0p-nohooks", "h0p-unbounded")
# Slice mode: the input groups each test needs before it is computed. "probe" = the confirmatory probe on the
# hidden-test logs (every declared probe record complete); "eval:<arm>" = that arm's runs in complete confirmatory
# evaluation records; "streams" = the stream directories (CAUS-2).
TEST_INPUTS: dict[str, tuple[str, ...]] = {
    "LID-1": tuple(f"eval:{a}" for a in SIMILARITY_ARMS),
    "LID-2": ("probe",), "LID-5": ("probe",),
    "LID-3a": tuple(f"eval:{a}" for a in SIMILARITY_ARMS), "C1-NI": tuple(f"eval:{a}" for a in SIMILARITY_ARMS),
    "LID-4": tuple(f"eval:{a}" for a in SIMILARITY_ARMS),
    "LID-3b": ("probe", *(f"eval:{a}" for a in SIMILARITY_ARMS)),
    "CG-1": ("eval:h0", "eval:h0p"),
    "RET-1:s1": ("eval:h0p", "eval:s1"), "RET-1:s2": ("eval:h0p", "eval:s2"), "RET-2": ("eval:h0p", "eval:s1", "eval:bo4:h0p"),
    "CAUS-1:tree": ("eval:h0", "eval:h0p", "eval:s1-noprog", "eval:s1"),
    "CAUS-1:programs": ("eval:h0", "eval:h0p", "eval:s1-noprog", "eval:s1"),
    "CAUS-1:interaction": ("eval:h0", "eval:h0p", "eval:s1-noprog", "eval:s1"),
    "CAUS-2": ("streams",), "C2-E": ("eval:h0p",),
    "C2-PE": ("probe",), "CG-M": ("probe",), "CG-M:rule": ("probe",)}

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
    "inputs": {"confirmatory_eval_ids": None, "confirmatory_probe_ids": None, "dev_reference_tasks": None,
               "arms": list(DECLARED_ARMS),
               "replicates": {"heldout": 3, "dev": {"h0p": 4, "default": 2},
                              "probe": {"default": 2, "triage_composite_clusters": 4}},
               # The sealed pool manifests (paths relative to work/evoh-b/lid-eval): confirmatory mode reads every one,
               # verifies its `manifest_sha256`, and refuses a PROSPECTIVE row whose task (and panel) no declared
               # manifest lists: the confirmatory and pilot panels, and the probe-only panel (sealed 2026-12-19).
               "pool_manifests": [
                   {"path": "assignment/pool-manifest.json", "panels": ["confirmatory", "pilot"],
                    "manifest_sha256": "58034170f448c826cb4b34ecd0ec7c68889a2a6c20429888cfc471186b9ab775"},
                   {"path": "assignment/probe-pool-manifest.json", "panels": ["probe_only"],
                    "manifest_sha256": "f78b27438ac077c66c492e58d8943113f880c73700642e189c6dc3168bb9a2dc"}],
               # The analysis's own routing of DEV composites (`load_routing`): the addenda that carry a composite role,
               # with their file SHA-256. A task any of them gives `unseen_combination` is a protected DEV composite
               # (the 12: 2 in the evoh-b addendum, 10 in the lid-eval one), whatever a row claims; pilot B's triples
               # are `pilot_development`. The P-track manifest and its logprof addendum carry no composite role.
               "routing_manifests": [
                   {"path": "../assignment/addendum-2026-12-08-evoh-b.json",
                    "sha256": "4af3608781630566128e614f2cff6c03821cda036d6e16fa2d2a905548a666d2"},
                   {"path": "assignment/addendum-2026-12-17-dev-composites.json",
                    "sha256": "d608ee9c4c662a5f793a6104326b89a2dc58e762888c19e0ca6c21c8a3a5d5cc"},
                   {"path": "pilot-b/addendum-pilot-b-triples.json",
                    "sha256": "14c330e306f99573aec89c5f4730125d3e704e62ad8044f8380a3e6927f8b928"}],
               "note": "evaluation and probe ids and the DEV reference task list are declared before the freeze"},
    "lid_arms": list(LID_ARMS),
    "gate": GATE,
    "primary_holm": list(PRIMARY_HOLM),
    "lid1": {"id_families": ["fault"], "ood_families": ["raf", "logprof"], "measure": "sim_knn_success", "min_auc": 0.6},
    # Probe mode (C2-P): the treatment locality, the ablation's, and the input sources.
    # LID-2, LID-5 and LID-3b use the first `common_replicates` replicates of every probe unit (the design every task
    # and program shares); CG-M uses every triage replicate (4 on the composites and their constituents).
    "probe": {"bounded": "bounded", "unbounded": ["unbounded", "whole_file", "whole-file"],
              "primary_input": "hidden_log", "realism_input": "public_probe", "decomposition_program": "triage_build_log",
              "common_replicates": 2},
    # Condition 2: one-sided non-inferiority per family (H0: held-out - DEV <= -margin), intersection-union over the
    # families. `extra_heldout_panels`: probe-only PROSPECTIVE panels that join LID-2's held-out side only.
    # Semantic strata: program x semantic kind x truth class x locate input source. `semantic_kinds`: the semantic check
    # kinds EVERY confirmatory analysis counts (LID-2's semantic family; "every labelled check" in LID-5, LID-3b and
    # C2-E, `checks_value`): the fault-site question only (decision 4, 2026-12-19; a pre-freeze design change made after
    # DEV and pilot evidence). `descriptive_semantic_kinds` are reported only (`same_change_descriptive`); a balanced
    # kind (`balanced_kinds`: same change) is scored by balanced accuracy wherever it is scored.
    "lid2": {"families": ["micro", "semantic"], "margin": {"micro": 0.10, "semantic": 0.10}, "include_holdout": False,
             "extra_heldout_panels": [], "semantic_kinds": ["fault_site"], "descriptive_semantic_kinds": ["same_change"],
             "balanced_kinds": ["same_change"], "determinable_gap_flag": 0.05},
    # Program-level effectiveness (secondary): a probe call is effective when the kernel accepted it and it dispatched
    # at least one sub-call; held-out minus DEV share, non-inferiority at the margin.
    "c2pe": {"margin": 0.10},
    "cond1": {"arm": "h0p", "margin_fallback": 0.05},
    "lid3a": {"level_arm": "h0p", "margin": 0.10, "corr_arms": ["stock", "h0", "h0p", "h0p-nohooks", "h0p-unbounded"]},
    "lid3b": {"arms": ["h0p", "h0p-unbounded"], "arm_locality": {"h0p": "bounded", "h0p-nohooks": "bounded",
                                                                  "h0p-unbounded": "unbounded"}},
    "lid4": {"treatment": "h0p", "control": "h0", "measure": "sim_knn_success",
             "supporting": [{"treatment": "h0p", "control": "h0p-nohooks", "measure": "sim_knn_success"},
                            {"treatment": "s1", "control": "h0p", "measure": "sim_knn_success"},
                            {"treatment": "s1", "control": "s1-noprog", "measure": "sim_knn_success"},
                            {"treatment": "h0p", "control": "h0", "measure": "sim_combined", "composites_only": True},
                            {"treatment": "s1", "control": "h0p", "measure": "oracle_accuracy"}]},
    # LID-5 stays one-sided (bounded better; decision 3, 2026-12-19). Beside it, descriptive only: the reverse direction
    # (whole-file - bounded, 95% cluster-bootstrap interval) per family and stratum, and the deadline-refusal
    # sensitivity (`lid5_refusal_sensitivity`).
    "lid5": {"natural": {"bounded": "h0p", "unbounded": "h0p-unbounded"}, "require_prompt_superset": True},
    "cg1": {"treatment": "h0p", "control": "h0", "solved_threshold": 0.6667},
    # CG-M pairs every composite with its own constituents: DEV composites (unseen combinations of known primitives,
    # never run before the freeze) and the panel's composites (unseen combinations of unseen primitives) pooled.
    # The test is Gaffke's bounded-mean test (values in `support`): valid for every null distribution on the interval,
    # including structural zeros with rare large drops, where the exact sign-flip is liberal (preregistration §11).
    "cgm": {"margin": 0.10, "splits": ["DEV", "PROSPECTIVE"], "test": "bounded_mean", "support": [-1.0, 1.0],
            "extra_panels": ["probe_only"]},
    # The probe-only panel (operator decisions 2026-12-18): 40 fresh singles generated with `--min-lines 3` (no
    # re-attempted targets) and a maximum set of disjoint valid pairs of them, built after the Stage A' go; probe mode
    # only, custody as the confirmatory panel. Sealed 2026-12-19 with 19 pairs (one single had no valid partner; a supply
    # outcome): `assignment/probe-pool-manifest.json`. The pairs serve CG-M (19 + 12 + 19 = 50 composite clusters);
    # LID-2 reads the panel only when the design rule selects S2-40 (`lid2.extra_heldout_panels`: 19 pair clusters and
    # 2 single clusters).
    "probe_only_panel": {"panel": "probe_only", "singles": 40, "pairs": 19, "min_method_lines": 3},
    "c2e": {"arms": ["h0p"], "margin": 0.10},
    "ret1": {"champions": ["s1", "s2"], "baseline": "h0p"},
    "ret2": {"retention": "s1", "search": "bo4:h0p", "baseline": "h0p", "noninferiority_margin": 0.05,
             "learning_cost_usd": {}, "value_per_pass_usd": None},
    "caus1": {"factors": ["tree", "programs"],
              "cells": {"h0": [], "h0p": ["programs"], "s1-noprog": ["tree"], "s1": ["tree", "programs"]}},
    "caus2": {"scope": "improver"},
    "proc1": {"pairs": [["rec:s1", "rec:f"], ["prep:s1", "prep:f"]]},
    "coverage": {"arms": ["h0p", "h0p-nohooks", "h0p-unbounded", "s1", "s2"]},
    "families": {"secondary": list(SECONDARY_FAMILY)},
    "bayes": {"iters": 3000, "warmup": 1000, "chains": 2},
    # Weighted Holm (`holm_weights`: hypothesis -> weight; null = equal weights) is set only by the checkpoint's LID-2
    # design rule (preregistration §8).
    "holm_weights": None,
    "excluded_cg_roles": list(EXCLUDED_CG_ROLES),
    # Pre-declared at the checkpoint: "seed programs plus hooks" when no stream wrote or edited a program.
    "verdict_scope": None,
    # Staged Stage B (operator decisions 2026-12-20; preregistration §5, §10). `lid1_gates`: the primary tests LID-1
    # gates (those that use trajectory similarity). `gate_alpha`: LID-1's share of alpha (0.005); the seven Holm tests
    # share the rest (0.045) by `holm_weights`, and when LID-1 holds its share passes to `lid1_gates` in equal parts in
    # the final weighted Holm (a graphical procedure; FWER <= alpha over all eight). Slice mode
    # (`analyze(..., slice_mode=True)`) computes every test whose `test_inputs` are complete and decides it at its fixed
    # worst-case level (weighted Bonferroni: the gate at `gate_alpha`, a primary Holm test at (alpha - gate_alpha) x w /
    # sum of the Holm weights, a secondary test at alpha / 11); a later analysis carries a decided test forward
    # (`prior_slices`) and can add rejections, never withdraw one.
    "staging": {"lid1_gates": list(LID1_GATED), "gate_alpha": 0.005, "slice_levels": "weighted_bonferroni",
                "levels_note": ("fixed slice levels under the selected design: LID-1 0.005; LID-2 0.045 x 6/12 = 0.0225; "
                                "every other primary test 0.045/12 = 0.00375; secondary tests 0.05/11; in the final "
                                "weighted Holm each of the four gated tests gains 0.00125 when LID-1 holds"),
                "test_inputs": {h: list(v) for h, v in TEST_INPUTS.items()},
                "schedule": [
                    {"slice": 1, "runs": ["confirmatory probe stageb-s1-probe (hidden-test logs; 195 tasks: the 60 DEV "
                                          "reference tasks, the 12 DEV composites, the 64-task confirmatory panel and the "
                                          "probe-only panel's 40 singles and 19 pairs; HOLDOUT not probed)",
                                          "S1' blocks 1-2 (DEV tasks only)"],
                     "decides": ["LID-2", "LID-5", "C2-PE", "CG-M", "CG-M:rule"]},
                    {"slice": "later", "runs": ["confirmatory evaluation stageb-conf-eval (the executor arms that need no "
                                                "stream)"],
                     "decides": ["LID-1", "C1-NI", "LID-3a", "LID-4", "LID-3b", "CG-1", "C2-E"]},
                    {"slice": "later", "runs": ["the rest of S1', S2 and F'", "their arms (stageb-conf-eval-streams, "
                                                "stageb-conf-bo4, stageb-conf-prep, stageb-conf-rec)",
                                                "realism probe stageb-conf-probe-public"],
                     "decides": ["RET-1:s1", "RET-1:s2", "RET-2", "CAUS-1:tree", "CAUS-1:programs",
                                 "CAUS-1:interaction", "CAUS-2"]}],
                "schedule_rule": ("after a slice, the remaining parts may be run as registered, reordered or dropped, "
                                  "never redesigned; a test is decided once, in the first slice where its inputs are "
                                  "complete")},
    "checkpoint": {"min_lid1_auc": 0.6, "max_stream_task_cost_usd": 6.0, "max_infra_failure_share": 0.05,
                   "min_lid2_power": 0.8, "lid2_power_alpha": "holm_worst", "weighted_holm_lid2_share": 0.5,
                   "design_order": ["S0", "S1", "S2-40"], "icc_bound_quantile": 0.8, "icc_bootstrap_iters": 1000},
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


def holm_weighted(pvalues: Mapping[str, float | None], weights: Mapping[str, float], alpha: float = 0.05
                  ) -> dict[str, dict[str, Any]]:
    """Weighted Holm (Holm 1979, weighted form): at each step, among the hypotheses not yet rejected, take the one with
    the smallest p / w and reject it when p <= alpha x w / (sum of the remaining weights); stop at the first
    non-rejection. Adjusted p: the running maximum of p x (remaining weight sum) / w. A missing p counts as 1.
    Equal weights give `holm`."""
    items = {name: 1.0 if p is None or not math.isfinite(float(p)) else min(1.0, max(0.0, float(p)))
             for name, p in pvalues.items()}
    w = {name: float(weights.get(name, 1.0)) for name in items}
    remaining = set(items)
    out: dict[str, dict[str, Any]] = {}
    running = 0.0
    still = True
    while remaining:
        name = min(remaining, key=lambda h: (items[h] / w[h] if w[h] > 0 else math.inf, h))
        total = sum(w[h] for h in remaining)
        adj = min(1.0, items[name] * total / w[name]) if w[name] > 0 else 1.0
        running = max(running, adj)
        reject = still and w[name] > 0 and items[name] <= alpha * w[name] / total + 1e-12 and pvalues.get(name) is not None
        if not reject:
            still = False
        out[name] = {"p": None if pvalues.get(name) is None else items[name], "p_holm": running, "reject": bool(reject),
                     "available": pvalues.get(name) is not None, "weight": w[name]}
        remaining.discard(name)
    return out


def holm_weighted_levels(pvalues: Mapping[str, float | None], weights: Mapping[str, float], budget: float,
                         bonus: Mapping[str, float] | None = None, alpha: float = 0.05) -> dict[str, dict[str, Any]]:
    """Weighted Holm on `budget` with a fixed extra level per hypothesis (`bonus`; a gate's level passed on in a
    graphical procedure, Bretz et al. 2009). With S the hypotheses not yet rejected, H_i's level is
    budget x w_i / (sum of w over S) + bonus_i; the hypothesis with the smallest p / level is rejected when
    p <= level, and the procedure stops at the first non-rejection. It is the shortcut of a consonant closed test
    (every local weighted Bonferroni test spends at most budget + the bonuses, and no level falls as S shrinks), so the
    FWER is <= budget + sum(bonus). Adjusted p: the running maximum of p x alpha / level (rejected iff <= alpha). A
    missing p counts as 1. Without bonuses and with budget = alpha it is `holm_weighted`."""
    items = {name: 1.0 if p is None or not math.isfinite(float(p)) else min(1.0, max(0.0, float(p)))
             for name, p in pvalues.items()}
    w = {name: float((weights or {}).get(name, 1.0)) for name in items}
    b = {name: float((bonus or {}).get(name, 0.0)) for name in items}
    remaining = set(items)
    out: dict[str, dict[str, Any]] = {}
    running = 0.0
    still = True
    while remaining:
        total = sum(w[h] for h in remaining)
        lv = {h: (budget * w[h] / total if total > 0 else 0.0) + b[h] for h in remaining}
        name = min(remaining, key=lambda h: (items[h] / lv[h] if lv[h] > 0 else math.inf, h))
        adj = min(1.0, items[name] * alpha / lv[name]) if lv[name] > 0 else 1.0
        running = max(running, adj)
        reject = still and lv[name] > 0 and items[name] <= lv[name] + 1e-12 and pvalues.get(name) is not None
        if not reject:
            still = False
        out[name] = {"p": None if pvalues.get(name) is None else items[name], "p_holm": running, "reject": bool(reject),
                     "available": pvalues.get(name) is not None, "weight": w[name], "level": lv[name]}
        remaining.discard(name)
    return out


def bounded_mean_test(values: Sequence[float], null: float, *, lower: float, upper: float, iters: int, seed: int
                      ) -> dict[str, Any]:
    """One-sided test of H0: mean <= `null` for independent values bounded in [lower, upper] (Gaffke 2005; Learned-
    Miller and Thomas 2019): T = the Dirichlet(1, ..., 1)-weighted mean of the n values together with one extra point
    at `lower`; p = P(T <= null) (Monte Carlo, `iters` draws, add-one); the one-sided lower confidence bounds are T's
    quantiles. Valid for EVERY distribution on the interval (no symmetry needed), so it keeps its level under
    structural zeros with rare large drops, where the exact sign-flip is liberal; conservative otherwise."""
    vals = [min(upper, max(lower, float(v))) for v in values]
    n = len(vals)
    if not n:
        return {"p": None, "n": 0}
    rng = random.Random(seed)
    hits = 0
    ts: list[float] = []
    for _ in range(iters):
        e = [rng.expovariate(1.0) for _ in range(n + 1)]
        t = (sum(a * v for a, v in zip(e, vals)) + e[n] * lower) / sum(e)
        ts.append(t)
        hits += t <= null
    ts.sort()
    p = (1 + hits) / (1 + iters)
    return {"p": p, "p_mc_se": mc_se(p, iters), "n": n, "lcb95": quantile(ts, 0.05), "lcb90": quantile(ts, 0.10),
            "lower": lower, "upper": upper, "iters": iters}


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


def bootstrap_p_le(draws: Sequence[float], null: float) -> float | None:
    """One-sided percentile-bootstrap p for `theta > null` (H0 theta <= null): (1 + #{draw <= null}) / (1 + B)."""
    if not draws:
        return None
    return (1 + sum(1 for d in draws if d <= null)) / (1 + len(draws))


def noninferiority_p(estimate: float | None, se: float | None, margin: float, clusters: int) -> float | None:
    """One-sided non-inferiority p (H0: difference <= -margin) from a studentized statistic: (estimate + margin) /
    (bootstrap SE x sqrt(k / (k - 1))) against Student's t with k - 1 df, k = the smaller side's number of clusters.
    The cluster bootstrap's variance runs low by about (k - 1) / k and the percentile p is slightly liberal at 20-30
    clusters per side (0.060 at alpha 0.05); this form keeps the level (0.047-0.048, 600 data sets each)."""
    if estimate is None or se is None or clusters < 2:
        return None
    if se <= 0:
        return 0.0 if estimate > -margin else 1.0
    return 1 - gate._t_cdf((estimate + margin) / (se * math.sqrt(clusters / (clusters - 1))), clusters - 1)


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
    calls: list[dict[str, Any]]  # one row per dispatched sub-call of an evaluation run (`lid_eval.subcall_rows`)
    info: dict[str, dict[str, Any]] = field(default_factory=dict)
    cluster: dict[str, str] = field(default_factory=dict)
    c1_margin: float = 0.05
    excluded_composites: set[str] = field(default_factory=set)
    probe_runs: list[dict[str, Any]] = field(default_factory=list)  # normalized probe rows (`lid_probe_analysis`)
    probe: list[dict[str, Any]] = field(default_factory=list)  # one row per dispatched probe sub-call
    decomp: list[dict[str, Any]] = field(default_factory=list)  # one CG-M row per labelled probe triage call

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
        fam = r.get("task_family", r.get("family"))
        return r["split"] == "DEV" and not LE.is_composite(r.get("kind")) and fam in self.spec["reference_families"]

    def cl(self, task: str) -> str:
        return self.cluster.get(task, "task:" + task)

    def loc_class(self, locality: Any) -> str:
        """`bounded` (the treatment locality), `unbounded` (the ablation's, e.g. whole-file) or the raw value."""
        p = self.spec.get("probe") or {}
        if locality == p.get("bounded", "bounded"):
            return "bounded"
        return "unbounded" if locality in (p.get("unbounded") or ("unbounded",)) else str(locality)

    def primary_probe(self, x: Mapping[str, Any]) -> bool:
        """A probe row of the primary input source (measurement-only hidden-test logs) in the bounded locality."""
        return (x.get("input_source") == (self.spec.get("probe") or {}).get("primary_input", "hidden_log")
                and self.loc_class(x.get("locality")) == "bounded")


def excluded_cg_role(row: Mapping[str, Any], spec: Mapping[str, Any] | None = None) -> str | None:
    """The row's `cg_role` when no analysis may include it (`EXCLUDED_CG_ROLES` and the spec's `excluded_cg_roles`);
    a row the runner marks `pilot_development: true` is excluded as `pilot_development` whatever its `cg_role`."""
    role = str(row.get("cg_role") or "")
    roles = set(EXCLUDED_CG_ROLES) | set((spec or {}).get("excluded_cg_roles") or ())
    if role in roles:
        return role
    return "pilot_development" if row.get("pilot_development") is True else None


def select_runs(runs: Sequence[Mapping[str, Any]], *, confirmatory: bool, spec: Mapping[str, Any] | None = None,
                ) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Blinding and frozen inputs (preregistration §2).

    Pilot mode: rows of purpose reference, pilot or checkpoint (or no purpose: recorded/synthetic rows); DEV single
    tasks and pilot-panel tasks only. Confirmatory mode: rows of purpose `confirmatory` only, from the declared
    evaluation ids, arms and DEV reference tasks (`spec.inputs`); DEV (with DEV composites), the confirmatory panel
    and HOLDOUT. Rows of other purposes are dropped and counted; an undeclared evaluation id, arm or DEV task refuses
    the analysis (`InputRefused`). In both modes, rows of an excluded composite role (`excluded_cg_role`: pilot B's
    `pilot_development` DEV composites) are dropped first and counted, whatever their purpose."""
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
        if (role := excluded_cg_role(r, spec)):
            dropped[f"cg_role:{role}"] += 1
            continue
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


def select_probe_rows(rows: Sequence[Mapping[str, Any]], *, confirmatory: bool, spec: Mapping[str, Any] | None = None,
                      ) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """`select_runs` for probe rows: pilot mode keeps DEV single tasks and pilot-panel tasks of non-confirmatory
    purposes; confirmatory mode keeps rows of purpose `confirmatory` from the declared probe ids (DEV with DEV
    composites, the confirmatory panel, HOLDOUT, and the probe-only panels of `lid2.extra_heldout_panels` and
    `cgm.extra_panels`) and refuses an undeclared probe id or DEV task. Excluded composite roles are dropped first in
    both modes (`excluded_cg_role`)."""
    spec = spec or DEFAULT_SPEC
    inputs = spec.get("inputs") or {}
    extra = set((spec.get("lid2") or {}).get("extra_heldout_panels") or ()) | set((spec.get("cgm") or {}).get("extra_panels") or ())
    if confirmatory and rows:
        missing = [k for k in ("confirmatory_probe_ids", "dev_reference_tasks") if not inputs.get(k)]
        if missing:
            raise InputRefused(f"confirmatory analysis refused: analysis_spec.json declares no {missing}")
        ids, dev_tasks = set(inputs["confirmatory_probe_ids"]), set(inputs["dev_reference_tasks"])
    kept, dropped = [], Counter()
    for r in rows:
        split, panel, purpose = r["split"], r.get("panel"), r.get("purpose")
        if (role := excluded_cg_role(r, spec)):
            dropped[f"cg_role:{role}"] += 1
            continue
        if confirmatory:
            if purpose != "confirmatory":
                dropped[f"purpose:{purpose}"] += 1
                continue
            if r.get("eval_id") not in ids:
                raise InputRefused(f"confirmatory analysis refused: probe evaluation {r.get('eval_id')!r} is not declared")
            if split == "DEV" and not LE.is_composite(r.get("kind")) and r["task_id"] not in dev_tasks:
                raise InputRefused(f"confirmatory analysis refused: DEV task {r['task_id']!r} is not in the declared reference list")
            if split in ("DEV", "HOLDOUT") or (split == "PROSPECTIVE" and (panel == "confirmatory" or panel in extra)):
                kept.append(dict(r))
            else:
                dropped[f"{split}/{panel}"] += 1
            continue
        if purpose is not None and purpose not in PILOT_PURPOSES:
            dropped[f"purpose:{purpose}"] += 1
        elif split == "DEV" and not LE.is_composite(r.get("kind")):
            kept.append(dict(r))
        elif split == "PROSPECTIVE" and panel == "pilot":
            kept.append(dict(r))
        else:
            dropped[f"{split}/{panel}"] += 1
    return kept, dict(dropped)


def check_label_custody(labels: PA.Labels, *, confirmatory: bool, frozen: str | None) -> dict[str, Any]:
    """Labels used in confirmatory mode must come from a confirmatory labelling run of the frozen code (every meta row
    carries `labeller_sha256`); in pilot mode any labels are development evidence."""
    info = {"files_meta_rows": len(labels.meta), "labeller_sha256": sorted(labels.labeller_hashes),
            "check_labels": len(labels.checks), "decomposition_labels": len(labels.decompositions)}
    if confirmatory and (labels.checks or labels.decompositions):
        if not labels.meta or labels.labeller_hashes != {frozen} or labels.confirmatory != {True}:
            raise InputRefused("confirmatory analysis refused: the labels were not made by a confirmatory labelling run "
                               f"of the frozen code (labeller hashes {sorted(labels.labeller_hashes)}, frozen {frozen!r})")
    return info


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


# The `cg_role` of the protected DEV composites (the composer's; `frozen_eval.UNSEEN_COMBINATION`, pinned by a test).
PROTECTED_CG_ROLE = "unseen_combination"


def load_routing(spec: Mapping[str, Any]) -> tuple[dict[str, set[str]], list[dict[str, Any]]]:
    """The analysis's OWN routing of DEV composites: task -> every `cg_role` the declared routing manifests give it
    (`inputs.routing_manifests`: the addenda that carry a composite role; each verified against its declared file
    SHA-256). It never takes a role from a row: what decides whether a task is a protected DEV composite is this routing
    (`PROTECTED_CG_ROLE` in any manifest), whatever a row claims. Refuses (`InputRefused`) a declared manifest that is
    missing or differs from its hash, in either mode (it is a custody input of the labeller too). Returns the roles and
    what was read."""
    roles: dict[str, set[str]] = {}
    info: list[dict[str, Any]] = []
    for d in (spec.get("inputs") or {}).get("routing_manifests") or ():
        if not isinstance(d, Mapping):
            continue
        path = _manifest_path(d["path"])
        if not path.is_file():
            raise InputRefused(f"refused: the declared routing manifest {path.name} is missing")
        data = path.read_bytes()
        sha = hashlib.sha256(data).hexdigest()
        if d.get("sha256") and sha != d["sha256"]:
            raise InputRefused(f"refused: routing manifest {path.name} differs from its declared SHA-256 "
                               f"({sha[:16]}, declared {str(d['sha256'])[:16]})")
        doc = json.loads(data.decode("utf-8"))
        n = 0
        for g in (doc.get("assignments") or doc.get("rows") or ()) if isinstance(doc, Mapping) else ():
            if not isinstance(g, Mapping):
                continue
            for t in g.get("task_ids") or ([g["task_id"]] if g.get("task_id") else []):
                roles.setdefault(str(t), set()).add(str(g.get("cg_role") or ""))
                n += 1
        info.append({"name": path.name, "sha256": sha[:16], "tasks": n})
    return roles, info


def protected_by_routing(task_id: str, roles: Mapping[str, set[str]] | None) -> bool | None:
    """True when the routing gives the task the protected role anywhere (a task whose manifests disagree is protected:
    fail closed); False when it routes the task, only as pilot development or other non-protected roles; None when the
    routing does not know the task."""
    rs = (roles or {}).get(str(task_id))
    if not rs:
        return None
    return PROTECTED_CG_ROLE in rs


def prior_exposed_composites(all_runs: Sequence[Mapping[str, Any]], exposures: Sequence[Mapping[str, Any]] = (),
                             roles: Mapping[str, set[str]] | None = None) -> set[str]:
    """DEV composites that any non-confirmatory evaluation ran (rows of other purposes among the inputs, or exposure
    rows): their outcomes were open before the freeze, so CG-1 excludes them (preregistration §2). Whether a task is a
    protected DEV composite is decided by the analysis's own routing (`load_routing`; `protected_by_routing`), never by
    what a row claims: every such row counts, whatever its split, kind, `cg_role` or `pilot_development` say (a
    composite opened under a spoofed pilot-development routing still counts). A task routed only as pilot development
    is no CG-1 composite and does not count; a task the routing does not know counts when its row is a DEV composite."""
    out = set()
    for r in list(all_runs) + list(exposures):
        if r.get("purpose") == "confirmatory":
            continue
        t = str(r.get("task_id"))
        routed = protected_by_routing(t, roles)
        if routed or (routed is None and r.get("split") == "DEV" and LE.is_composite(r.get("kind"))):
            out.add(t)
    return out


def task_info(runs: Sequence[Mapping[str, Any]], pool_rows: Sequence[Mapping[str, Any]] = ()) -> dict[str, dict[str, Any]]:
    info: dict[str, dict[str, Any]] = {}
    for src in (pool_rows, runs):
        for r in src:
            t = str(r.get("task_id"))
            cur = info.setdefault(t, {})
            for k in ("split", "panel", "kind", "family", "group_id", "constituents", "lineage_group_ids", "target_method_lines"):
                if r.get(k) not in (None, "", []):
                    cur[k] = r[k]
    for t, cur in info.items():
        cur.setdefault("kind", "single")
        cur.setdefault("constituents", [])
        cur.setdefault("family", LE.task_family(t, cur["kind"]))
        cur["depth"] = LE.composite_depth(cur["kind"], cur["constituents"])
    return info


def add_method_lines(info: dict[str, dict[str, Any]], labels: PA.Labels | None) -> None:
    """Each task's target method length in lines (`target_method_lines`: the labeller's `task` rows, else a row or
    pool field); a composite's is its shortest constituent's."""
    for t, row in ((labels.tasks if labels else {}) or {}).items():
        if isinstance(row.get("target_method_lines"), int):
            info.setdefault(t, {"kind": "single", "constituents": []})["target_method_lines"] = row["target_method_lines"]
    for t, cur in info.items():
        if LE.is_composite(cur.get("kind")) and not isinstance(cur.get("target_method_lines"), int):
            ns = [(info.get(c) or {}).get("target_method_lines") for c in cur.get("constituents") or ()]
            if ns and all(isinstance(n, int) for n in ns):
                cur["target_method_lines"] = min(ns)


SHORT_METHOD_LINES = 4  # the method-length stratum: < 4 lines (allowed only in the probe-only panel) vs >= 4


def method_length_stratum(data: "Data", task_id: str) -> str:
    n = (data.info.get(task_id) or {}).get("target_method_lines")
    return "unknown" if not isinstance(n, int) else ("short (< 4 lines)" if n < SHORT_METHOD_LINES else "long (>= 4 lines)")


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


def cell_accuracy(calls: Iterable[Mapping[str, Any]], field_name: str = "correct",
                  value: Callable[[Mapping[str, Any]], bool | None] | None = None) -> dict[tuple[str, str], tuple[int, int]]:
    """Per (task, arm): (correct, determinable) sub-calls; `correct` = per dispatched sub-call (primary); `value`
    (e.g. `checks_value`) replaces the field."""
    out: dict[tuple[str, str], list[int]] = {}
    for c in calls:
        x = value(c) if value is not None else c.get(field_name)
        if x is None:
            continue
        v = out.setdefault((c["task_id"], c["arm"]), [0, 0])
        v[0] += 1 if x else 0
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


def _acc_by(xs: Iterable[Mapping[str, Any]], value: Callable[[Mapping[str, Any]], bool | None],
            stratum: Callable[[Mapping[str, Any]], str]) -> dict[str, tuple[int, int]]:
    out: dict[str, list[int]] = {}
    for c in xs:
        v = value(c)
        if v is None:
            continue
        cell = out.setdefault(stratum(c), [0, 0])
        cell[0] += 1 if v else 0
        cell[1] += 1
    return {k: (a, b) for k, (a, b) in out.items()}


def _program(c: Mapping[str, Any]) -> str:
    return str(c.get("program"))


BALANCE_CLASSES = ("no", "yes")


def _strata_scores(rows: Iterable[Mapping[str, Any]], value: Callable[[Mapping[str, Any]], bool | None],
                   stratum: Callable[[Mapping[str, Any]], str], balance: Callable[[Mapping[str, Any]], str | None] | None = None,
                   pool: Callable[[Mapping[str, Any]], str] = _program) -> dict[str, tuple[float | None, int]]:
    """One side's score per stratum and its weight (determinable ANSWERED sub-calls), the cluster-level estimator of
    preregistration §4.4: within a stratum the accuracy is the sub-call-weighted ratio sum(correct) / sum(determinable)
    over the side's clusters; a BALANCED stratum (`balance` gives the row's truth class: same change) scores the mean
    of its classes' ratios (balanced accuracy, the mean of TPR and TNR; None unless both classes are present).
    Dispatched sub-calls never answered (`answered` False) carry no truth class: they enter as the share u of the
    pool's (`pool`, the program) determinable sub-calls and the pool's strata score (1 - u) x the answered score, so
    correct / dispatched keeps its meaning."""
    cells: dict[tuple[str, str | None], list[int]] = {}
    pools: dict[str, str] = {}
    answered: Counter[str] = Counter()
    unanswered: Counter[str] = Counter()
    for c in rows:
        v = value(c)
        if v is None:
            continue
        if c.get("answered") is False:
            unanswered[pool(c)] += 1
            continue
        s = stratum(c)
        pools.setdefault(s, pool(c))
        answered[pool(c)] += 1
        cell = cells.setdefault((s, balance(c) if balance else None), [0, 0])
        cell[0] += 1 if v else 0
        cell[1] += 1
    out: dict[str, tuple[float | None, int]] = {}
    for s in {s for s, _ in cells}:
        parts = {b: v for (ss, b), v in cells.items() if ss == s}
        n = sum(v[1] for v in parts.values())
        if None in parts:
            score: float | None = parts[None][0] / parts[None][1]
        else:
            score = (statistics.fmean(parts[b][0] / parts[b][1] for b in BALANCE_CLASSES)
                     if all(b in parts for b in BALANCE_CLASSES) else None)
        pl = pools[s]
        u = unanswered[pl] / (answered[pl] + unanswered[pl]) if unanswered[pl] else 0.0
        out[s] = (None if score is None else score * (1 - u), n)
    return out


def _std_diff(xs: Sequence[tuple[str, Mapping[str, Any]]], value: Callable[[Mapping[str, Any]], bool | None],
              stratum: Callable[[Mapping[str, Any]], str], balance: Callable[[Mapping[str, Any]], str | None] | None = None,
              pool: Callable[[Mapping[str, Any]], str] = _program) -> float | None:
    """Held-out minus DEV score, standardized to the held-out stratum mix over the strata scored on both sides
    (`_strata_scores`)."""
    d = _strata_scores([c for side, c in xs if side == "D"], value, stratum, balance, pool)
    h = _strata_scores([c for side, c in xs if side == "H"], value, stratum, balance, pool)
    common = [s for s, (sc, _n) in h.items() if sc is not None and (d.get(s) or (None,))[0] is not None]
    n = sum(h[s][1] for s in common)
    if not n:
        return None
    return sum(h[s][1] / n * (h[s][0] - d[s][0]) for s in common)  # type: ignore[operator]


def _paired_score_diff(rows: Sequence[Mapping[str, Any]], value_a: Callable[[Mapping[str, Any]], bool | None],
                       value_b: Callable[[Mapping[str, Any]], bool | None], stratum: Callable[[Mapping[str, Any]], str],
                       balance: Callable[[Mapping[str, Any]], str | None] | None = None,
                       pool: Callable[[Mapping[str, Any]], str] = _program) -> float | None:
    """Score of `value_a` (the LM) minus that of `value_b` (a baseline that always answers) on the SAME answered
    sub-calls (both determinable), standardized to their stratum mix; the LM's unanswered dispatched sub-calls count
    against it (`_strata_scores`)."""
    both = [c for c in rows if c.get("answered") is not False and value_a(c) is not None and value_b(c) is not None]
    sa = _strata_scores([*both, *(c for c in rows if c.get("answered") is False)], value_a, stratum, balance, pool)
    sb = _strata_scores(both, value_b, stratum, balance, pool)
    common = [s for s, (sc, _n) in sa.items() if sc is not None and (sb.get(s) or (None,))[0] is not None]
    n = sum(sa[s][1] for s in common)
    if not n:
        return None
    return sum(sa[s][1] / n * (sa[s][0] - sb[s][0]) for s in common)  # type: ignore[operator]


def _acc(v: tuple[int, int] | None) -> float | None:
    return None if not v or not v[1] else v[0] / v[1]


def accuracy_of(rows: Iterable[Mapping[str, Any]], field_name: str = "correct") -> tuple[int, int]:
    return LE.accuracy(list(rows), field_name)


def value_accuracy(rows: Iterable[Mapping[str, Any]], value: Callable[[Mapping[str, Any]], bool | None]) -> tuple[int, int]:
    vals = [v for v in (value(r) for r in rows) if v is not None]
    return sum(1 for v in vals if v), len(vals)


def lid2_difference(data: Data, dev: Sequence[Mapping[str, Any]], held: Sequence[Mapping[str, Any]], *,
                    value: Callable[[Mapping[str, Any]], bool | None], iters: int, margin: float,
                    stratum: Callable[[Mapping[str, Any]], str] = _program,
                    balance: Callable[[Mapping[str, Any]], str | None] | None = None,
                    pool: Callable[[Mapping[str, Any]], str] = _program) -> dict[str, Any]:
    """Held-out minus DEV per-sub-call score (accuracy; balanced accuracy in `balance`d strata) standardized to the
    held-out stratum mix (`_std_diff`), with a DEV/held-out-stratified cluster bootstrap: the one-sided
    NON-INFERIORITY p for H0 difference <= -margin (`noninferiority_p`: studentized with the bootstrap SE; Condition 2
    is falsified only by a held-out drop, a gain is no failure); the percentile p, the two-sided 90% and 95% intervals
    are descriptive; 'materially lower' when the 90% interval lies below 0 and the estimate below -margin."""
    items = [("D|" + data.cl(c["task_id"]), ("D", c)) for c in dev] + [("H|" + data.cl(c["task_id"]), ("H", c)) for c in held]
    est = _std_diff([x for _, x in items], value, stratum, balance, pool)
    if est is None:
        return {"available": False, "reason": "no stratum with determinable sub-calls on both sides"}
    boot = cluster_bootstrap(items, lambda xs: _std_diff(xs, value, stratum, balance, pool), iters=iters, seed=data.seed,
                             strata=lambda c: c[:1])
    k = min(len({c for c, _ in items if c.startswith("D|")}), len({c for c, _ in items if c.startswith("H|")}))
    p = noninferiority_p(est, boot["se"], margin, k)
    p_pct = bootstrap_p_le(boot["draws"], -margin)
    lower = bool(boot["ci90"] and boot["ci90"][1] < 0 and est < -margin)
    da, ha = value_accuracy(dev, value), value_accuracy(held, value)
    return {"available": True, "estimate": est, "ci90": boot["ci90"], "ci95": boot["ci95"], "p_noninferiority": p,
            "p_percentile": p_pct, "p_mc_se": mc_se(p_pct, len(boot["draws"])), "se": boot["se"], "clusters_min": k,
            "materially_lower": lower, "dev": _acc(da), "heldout": _acc(ha),
            "dev_subcalls": da[1], "heldout_subcalls": ha[1], "heldout_tasks": len({c["task_id"] for c in held}),
            "dev_tasks": len({c["task_id"] for c in dev})}


def program_rates(data: Data, rows: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Per arm with programs on: the EXECUTOR's program-call rate (`program_call_rate`: completed runs with at least
    one executor-invoked program call / completed runs; the Stage A meaning), the hook-invoked and the combined rates,
    dispatched and answered sub-calls (all, and by invoker), answer rate, and primary / answered-only accuracy (all
    invokers, and by invoker). A call without `invoked_by` is the executor's (`lid_eval.invoked_by`)."""
    out: dict[str, Any] = {}
    runs = [r for r in rows if r.get("completed") and (r.get("programs") is True or r.get("program_calls"))]
    for arm in sorted({r["arm"] for r in runs}):
        rs = [r for r in data.runs if r["arm"] == arm and r.get("completed")]
        calls = [c for c in data.calls if c["arm"] == arm]
        who = [{LE.invoked_by(pc, r) for pc in r.get("program_calls") or () if isinstance(pc, Mapping)} for r in rs]
        n = len(rs)
        known = [c for c in calls if c.get("dispatch_known")]
        row: dict[str, Any] = {"runs": n, "runs_with_program_calls": sum(1 for w in who if w),
                               "runs_with_executor_calls": sum(1 for w in who if "executor" in w),
                               "runs_with_hook_calls": sum(1 for w in who if "hook" in w),
                               "subcalls": len(calls),
                               "answer_rate": (sum(1 for c in known if c["answered"]) / len(known)) if known else None,
                               "accuracy": _acc(accuracy_of(calls)), "accuracy_answered": _acc(accuracy_of(calls, "correct_answered")),
                               "unlinked_checks": sum((data.measures.get(r["key"], {}).get("oracle") or {}).get("unlinked_checks") or 0 for r in rs)}
        row["program_call_rate"] = row["runs_with_executor_calls"] / n if n else None
        row["hook_call_rate"] = row["runs_with_hook_calls"] / n if n else None
        row["any_call_rate"] = row["runs_with_program_calls"] / n if n else None
        row["by_invoker"] = {k: {"subcalls": len(xs), "accuracy": _acc(accuracy_of(xs))}
                             for k in (*LE.INVOKERS, "unknown") if (xs := [c for c in calls if c.get("invoked_by") == k])}
        out[arm] = row
    return out


def _family_value(family: str | None) -> Callable[[Mapping[str, Any]], bool | None]:
    return lambda c: LE.family_correct(c, family)


def _sem_kind(c: Mapping[str, Any]) -> str:
    return ",".join(c.get("semantic_kinds") or ()) or "unattributed"


def _family_stratum(family: str, spec: Mapping[str, Any] | None = None) -> Callable[[Mapping[str, Any]], str]:
    """The LID-2 strata: micro by program; semantic by program x semantic kind x truth class x locate input source
    (a balanced kind, same change, without the truth class: its classes are averaged, `_family_balance`)."""
    if family == "semantic":
        balanced = set(((spec or DEFAULT_SPEC).get("lid2") or {}).get("balanced_kinds") or ())

        def st(c: Mapping[str, Any]) -> str:
            kind = _sem_kind(c)
            cls = "" if kind in balanced else f"|{c.get('truth_class') or 'unknown'}"
            return f"{c.get('program')}|{kind}{cls}|{c.get('locate_input_source') or '-'}"
        return st
    return _program


def _family_balance(family: str, spec: Mapping[str, Any] | None = None) -> Callable[[Mapping[str, Any]], str | None] | None:
    """The truth class of rows of a balanced semantic kind (same change: balanced accuracy over YES and NO); None."""
    if family != "semantic":
        return None
    balanced = set(((spec or DEFAULT_SPEC).get("lid2") or {}).get("balanced_kinds") or ())
    return lambda c: (c.get("truth_class") or "unknown") if _sem_kind(c) in balanced else None


def confirmatory_semantic_kinds(spec: Mapping[str, Any]) -> set[str]:
    """The semantic check kinds the confirmatory analyses count (`lid2.semantic_kinds`; the fault-site question since
    decision 4)."""
    return set((spec.get("lid2") or {}).get("semantic_kinds") or ("fault_site",))


def _row_kinds(c: Mapping[str, Any]) -> set[str]:
    """A sub-call row's semantic kinds; a dispatched sub-call never answered has its call's (`call_semantic_kinds`)."""
    own = c.get("semantic_kinds") or ()
    return set(own or (c.get("call_semantic_kinds") or () if c.get("answered") is False else ()))


def _lid2_value(spec: Mapping[str, Any], family: str | None) -> Callable[[Mapping[str, Any]], bool | None]:
    """A family's value on a sub-call row; the semantic family counts only the declared semantic kinds
    (`lid2.semantic_kinds`: the fault-site question since decision 4). An unanswered sub-call of a call that asks a
    descriptive kind only (same change) is out of the family."""
    base = _family_value(family)
    if family != "semantic":
        return base
    allowed = confirmatory_semantic_kinds(spec)
    return lambda c: base(c) if _row_kinds(c) <= allowed else None


def _family_attributed(spec: Mapping[str, Any], family: str) -> Callable[[Mapping[str, Any]], bool]:
    """A dispatched sub-call belongs to the family (its checks', or for an unanswered one its call's majority family),
    within the declared semantic kinds."""
    allowed = confirmatory_semantic_kinds(spec)
    return lambda c: c.get("family") in (family, "mixed") and (family != "semantic" or _row_kinds(c) <= allowed)


def checks_value(spec: Mapping[str, Any]) -> Callable[[Mapping[str, Any]], bool | None]:
    """"Every labelled check" of the confirmatory analyses (C2-E, LID-5, LID-3b): a sub-call is correct when its
    labelled micro checks and its labelled semantic checks of the declared kinds (`lid2.semantic_kinds`) are all
    correct; None without such a label (a sub-call that asks only same change is descriptive, decision 4). A dispatched
    sub-call never answered is not correct, unless its call asks no micro question and only descriptive kinds."""
    allowed = confirmatory_semantic_kinds(spec)

    def v(c: Mapping[str, Any]) -> bool | None:
        if c.get("answered") is False:
            kinds = set(c.get("call_semantic_kinds") or ())
            return None if c.get("family") == "semantic" and kinds and not kinds <= allowed else c.get("correct")
        parts = [c["correct_micro"]] if isinstance(c.get("correct_micro"), bool) else []
        by_kind = c.get("correct_by_kind")
        if isinstance(by_kind, Mapping):
            parts += [ok for k, ok in by_kind.items() if k in allowed and isinstance(ok, bool)]
        elif isinstance(c.get("correct_semantic"), bool) and set(c.get("semantic_kinds") or ()) <= allowed:
            parts.append(c["correct_semantic"])
        return all(parts) if parts else None
    return v


def _kind_value(kind: str) -> Callable[[Mapping[str, Any]], bool | None]:
    """One semantic kind's correctness on an answered sub-call (`correct_by_kind`), None otherwise."""
    def v(c: Mapping[str, Any]) -> bool | None:
        if c.get("answered") is False:
            return None
        by_kind = c.get("correct_by_kind")
        if isinstance(by_kind, Mapping):
            ok = by_kind.get(kind)
            return ok if isinstance(ok, bool) else None
        return c.get("correct_semantic") if c.get("semantic_kinds") == [kind] and isinstance(c.get("correct_semantic"), bool) else None
    return v


_NONE_BASELINE = {"attainable": False, "unattainable": True, "yes": False, "no": True}


def _baseline_value(name: str) -> Callable[[Mapping[str, Any]], bool | None]:
    """A semantic sub-call's baseline answer correctness: `rule` (the program's rule-only answer) or `always_none`
    (NONE for a fault site: right iff no option is a fault site; NO for same change)."""
    if name == "rule":
        return lambda c: c.get("rule_correct") if isinstance(c.get("correct_semantic"), bool) else None
    return lambda c: _NONE_BASELINE.get(str(c.get("truth_class"))) if isinstance(c.get("correct_semantic"), bool) else None


def lid2_level(data: Data, rows: Sequence[Mapping[str, Any]], value: Callable[[Mapping[str, Any]], bool | None],
               stratum: Callable[[Mapping[str, Any]], str], balance: Callable[[Mapping[str, Any]], str | None] | None,
               ) -> dict[str, Any]:
    """M1, the level condition of Condition 2 (semantic family, i.e. the fault-site questions since decision 4; a
    condition, not a Holm test): on the held-out sub-calls, the LM's score minus each baseline's (`rule`,
    `always_none`) on the same sub-calls, standardized as
    LID-2 (`_paired_score_diff`); one-sided paired test, H0 difference <= 0, studentized with the held-out cluster
    bootstrap SE (`noninferiority_p` at margin 0) at nominal alpha. It holds when the LM beats both."""
    alpha = float(data.spec.get("alpha", 0.05))
    items = [(data.cl(c["task_id"]), c) for c in rows]
    out: dict[str, Any] = {}
    for name in ("rule", "always_none"):
        b = _baseline_value(name)
        stat = lambda xs, b=b: _paired_score_diff(xs, value, b, stratum, balance)  # noqa: E731
        est = stat([c for _, c in items])
        if est is None:
            out[name] = {"available": False, "holds": False, "reason": "no held-out sub-call with both answers labelled"}
            continue
        boot = cluster_bootstrap(items, stat, iters=data.iters, seed=data.seed)
        k = len({cl for cl, _ in items})
        p = noninferiority_p(est, boot["se"], 0.0, k)
        out[name] = {"available": True, "estimate": est, "ci90": boot["ci90"], "p": p, "clusters": k,
                     "holds": p is not None and p <= alpha}
    return {"applicable": True, "baselines": out, "alpha": alpha, "holds": all(v.get("holds") for v in out.values()),
            "test": "one-sided paired difference LM - baseline on the held-out sub-calls (H0 <= 0), studentized cluster "
                    "bootstrap SE, nominal alpha; a condition, not a Holm test"}


MICRO_LEVEL_NOT_APPLICABLE = ("micro checks are labelled by the kernel's own rules (the category, pointer and relation "
                              "oracles): the rule baseline is their ground truth, and no other non-LM baseline is recorded")


def _determinable(data: Data, rows: Sequence[Mapping[str, Any]], family: str, value: Callable[[Mapping[str, Any]], bool | None]
                  ) -> dict[str, Any]:
    """H1: per side, the share of the family's dispatched sub-calls with a determinable value; flagged when DEV and
    held-out differ by more than `lid2.determinable_gap_flag`."""
    attributed = _family_attributed(data.spec, family)
    out: dict[str, Any] = {}
    for side, sel in (("dev", data.dev_single), ("heldout", lambda x: lid2_heldout(data, x)),
                      ("holdout", lambda x: x["split"] == "HOLDOUT")):
        xs = [x for x in rows if sel(x) and attributed(x)]
        det = sum(1 for x in xs if value(x) is not None)
        out[side] = {"dispatched": len(xs), "determinable": det, "share": det / len(xs) if xs else None}
    a, b = out["dev"]["share"], out["heldout"]["share"]
    gap = float((data.spec.get("lid2") or {}).get("determinable_gap_flag", 0.05))
    out["difference"] = None if a is None or b is None else b - a
    out["flag"] = out["difference"] is not None and abs(out["difference"]) > gap
    out["flag_rule"] = f"|held-out - DEV| > {gap}"
    return out


def _fault_site_profile(data: Data, rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """H2 and C1 (descriptive), fault-site sub-calls by split: the attainable ceiling (some option is a fault site),
    the listed rate (at least one option), the always-NONE baseline accuracy (= 1 - attainable), the LM's NONE rate,
    the rule baseline, the LM, and LM - rule on the same sub-calls."""
    fs = [x for x in rows if "fault_site" in (x.get("semantic_kinds") or ())]
    sides = (("dev", data.dev_single), ("heldout", lambda x: lid2_heldout(data, x)), ("holdout", lambda x: x["split"] == "HOLDOUT"),
             ("holdout_faults", lambda x: x["split"] == "HOLDOUT" and x.get("task_family") == "fault"))
    out = {}
    for side, sel in sides:
        xs = [x for x in fs if sel(x)]
        att = [x["truth_class"] == "attainable" for x in xs if x.get("truth_class") in ("attainable", "unattainable")]
        lst = [(x["n_options"] or 0) > 0 for x in xs if isinstance(x.get("n_options"), int)]
        none = [x["answer_none"] for x in xs if isinstance(x.get("answer_none"), bool)]
        lm = value_accuracy(xs, _family_value("semantic"))
        rule = value_accuracy(xs, _baseline_value("rule"))
        out[side] = {"subcalls": len(xs), "attainable_ceiling": fmean(1.0 if a else 0.0 for a in att),
                     "listed_rate": fmean(1.0 if a else 0.0 for a in lst),
                     "always_none_accuracy": fmean(0.0 if a else 1.0 for a in att),
                     "lm_none_rate": fmean(1.0 if a else 0.0 for a in none), "lm_accuracy": _acc(lm),
                     "rule_accuracy": _acc(rule), "lm_minus_rule": _paired_lm_rule(xs)}
    return out


def _composite_contrast(data: Data, held: Sequence[Mapping[str, Any]], value: Callable[[Mapping[str, Any]], bool | None],
                        stratum: Callable[[Mapping[str, Any]], str], balance: Callable[[Mapping[str, Any]], str | None] | None,
                        margin: float, sel: Callable[[Mapping[str, Any]], bool]) -> dict[str, Any]:
    """M2: within the held-out side, each composite's score minus that of its OWN constituents (as single tasks),
    standardized to the composite's stratum mix (`_std_diff`); the mean over composite clusters with a cluster
    bootstrap. 'Materially lower' when the 90% interval lies below 0 and the estimate below -margin."""
    by_task: dict[str, list[Mapping[str, Any]]] = {}
    for c in held:
        by_task.setdefault(c["task_id"], []).append(c)
    vals = {}
    for t, rows_t in by_task.items():
        if not LE.is_composite(rows_t[0].get("kind")) or not sel(rows_t[0]):
            continue
        cons = rows_t[0].get("constituents") or (data.info.get(t) or {}).get("constituents") or ()
        rows_c = [c for x in cons for c in by_task.get(x, ())]
        d = _std_diff([("D", c) for c in rows_c] + [("H", c) for c in rows_t], value, stratum, balance) if rows_c else None
        if d is not None:
            vals[t] = d
    cm = cluster_means(data, vals)
    if len(cm) < 2:
        return {"available": False, "reason": f"{len(cm)} held-out composite clusters with labelled constituents",
                "composites": len(vals), "materially_lower": False}
    boot = cluster_bootstrap(list(cm.items()), lambda xs: fmean(xs), iters=data.iters, seed=data.seed)
    est = statistics.fmean(cm.values())
    return {"available": True, "estimand": "held-out composite minus its own constituents (single tasks)", "estimate": est,
            "ci90": boot["ci90"], "ci95": boot["ci95"], "composites": len(vals), "clusters": len(cm),
            "materially_lower": bool(boot["ci90"] and boot["ci90"][1] < 0 and est < -margin)}


def _kind_label(c: Mapping[str, Any]) -> str:
    return "single" if not LE.is_composite(c.get("kind")) else f"composite{LE.composite_depth(c.get('kind'), c.get('constituents') or ())}"


def _realism(data: Data, value: Callable[[Mapping[str, Any]], bool | None], *, heldout_only: bool = False) -> dict[str, Any]:
    """Descriptive realism check: per task (bounded locality) accuracy on the public-derived inputs minus that on the
    measurement-only inputs, over the tasks that have both; cluster-bootstrap interval."""
    p = data.spec.get("probe") or {}
    src_h, src_p = p.get("primary_input", "hidden_log"), p.get("realism_input", "public_probe")
    cells: dict[tuple[str, str], list[int]] = {}
    for x in data.probe:
        if data.loc_class(x.get("locality")) != "bounded" or x.get("input_source") not in (src_h, src_p):
            continue
        if heldout_only and not data.heldout(x):
            continue
        v = value(x)
        if v is None:
            continue
        c = cells.setdefault((x["task_id"], x["input_source"]), [0, 0])
        c[0] += 1 if v else 0
        c[1] += 1
    per_task = {t: cells[(t, src_p)][0] / cells[(t, src_p)][1] - cells[(t, src_h)][0] / cells[(t, src_h)][1]
                for t, s in cells if s == src_p and (t, src_h) in cells}
    acc = {s: _acc((sum(v[0] for (t, ss), v in cells.items() if ss == s), sum(v[1] for (t, ss), v in cells.items() if ss == s)))
           for s in (src_h, src_p)}
    if len(per_task) < 2:
        return {"available": False, "reason": f"{len(per_task)} tasks with both input sources", "accuracy": acc}
    cm = cluster_means(data, per_task)
    boot = cluster_bootstrap(list(cm.items()), lambda xs: fmean(xs), iters=data.iters, seed=data.seed)
    return {"available": True, "descriptive": True, "estimand": f"accuracy {src_p} - {src_h} (bounded), paired by task",
            "estimate": fmean(cm.values()), "ci95": boot["ci95"], "tasks": len(per_task), "clusters": len(cm), "accuracy": acc}


def lid2_heldout(data: Data, x: Mapping[str, Any]) -> bool:
    """LID-2's held-out side: this panel, plus HOLDOUT (`lid2.include_holdout`) and probe-only panels
    (`lid2.extra_heldout_panels`) when declared."""
    s = data.spec["lid2"]
    return (data.heldout(x) or (bool(s.get("include_holdout")) and x["split"] == "HOLDOUT")
            or (x["split"] == "PROSPECTIVE" and x.get("panel") in (s.get("extra_heldout_panels") or ())))


def est_lid2_probe(data: Data, family: str) -> dict[str, Any]:
    """LID-2 (Condition 2, C2-P) for one sub-task family: held-out minus DEV probe-mode sub-call score (correct /
    dispatched; unanswered dispatched sub-calls are not correct; only linked checks) on the measurement-only inputs in
    the bounded locality, standardized to the held-out stratum mix: micro by program; semantic (the declared kinds,
    `lid2.semantic_kinds`: the fault-site question since decision 4) by program x semantic kind x truth class x locate
    input source, a balanced kind scored by balanced accuracy (`_strata_scores`); one-sided
    non-inferiority at the family's margin (H0: difference <= -margin) with a DEV/held-out-stratified cluster
    bootstrap; the two-sided intervals are descriptive. The held-out composite and depth-3 strata (each composite
    against its OWN constituents) carry the 'materially lower' falsification rule. Reported: the unstandardized
    difference, absolute accuracy by kind and stratum, the determinable share by split (H1, flagged), the worst-case
    sensitivity (held-out undeterminable sub-calls as incorrect), the answered-only difference, the realism check;
    semantic: the level condition (M1: the LM above the rule and always-NONE baselines on held-out tasks), the margin
    against the DEV LM - rule gain, the fault-site profile by split (C1, H2: attainable ceiling, listed rate, always-NONE
    accuracy, the LM's NONE rate, rule, LM - rule) and the HOLDOUT synthetic faults (same generator as DEV) as a
    descriptive stratum."""
    hid = f"LID-2:{family}"
    s = data.spec["lid2"]
    mg = s.get("margin")
    margin = float(mg.get(family, 0.10) if isinstance(mg, Mapping) else (mg if mg is not None else 0.10))
    value, stratum, balance = _lid2_value(data.spec, family), _family_stratum(family, data.spec), _family_balance(family, data.spec)
    primary = [x for x in data.probe if data.primary_probe(x)]
    rows = [x for x in primary if value(x) is not None]
    dev = [x for x in rows if data.dev_single(x)]
    held = [x for x in rows if lid2_heldout(data, x)]
    determinable = _determinable(data, primary, family, value)
    if not dev or not held:
        return unavailable(hid, f"determinable {family} probe sub-calls: {len(dev)} DEV, {len(held)} held-out "
                                "(measurement-only inputs, bounded locality)", family=family, margin=margin,
                           determinable=determinable)
    prim = lid2_difference(data, dev, held, value=value, stratum=stratum, balance=balance, iters=data.p_iters, margin=margin)
    if not prim["available"]:
        return unavailable(hid, prim["reason"], family=family, margin=margin, determinable=determinable)
    strata = {}
    for name, sel in (("composites", lambda c: True),
                      ("depth3", lambda c: (c.get("depth") or (data.info.get(c["task_id"]) or {}).get("depth", 1)) >= 3)):
        strata[name] = _composite_contrast(data, held, value, stratum, balance, margin, sel)
    by_kind = {}
    for side, xs in (("dev", dev), ("heldout", held)):
        for kind in sorted({_kind_label(c) for c in xs}):
            ka = value_accuracy([c for c in xs if _kind_label(c) == kind], value)
            by_kind[f"{side}|{kind}"] = {"accuracy": _acc(ka), "subcalls": ka[1]}
    d_all, h_all = _strata_scores(dev, value, stratum, balance), _strata_scores(held, value, stratum, balance)
    per_stratum = {k: {"dev": (d_all.get(k) or (None, 0))[0], "heldout": (h_all.get(k) or (None, 0))[0],
                       "dev_subcalls": (d_all.get(k) or (None, 0))[1], "heldout_subcalls": (h_all.get(k) or (None, 0))[1]}
                   for k in sorted(set(d_all) | set(h_all))}
    answered = lid2_difference(data, dev, held, value=lambda c: value(c) if c.get("answered") else None, stratum=stratum,
                               balance=balance, iters=data.iters, margin=margin)
    flat = lid2_difference(data, dev, held, value=value, stratum=lambda c: "all", pool=lambda c: "all", iters=data.iters,
                           margin=margin)
    coarse = (lambda c: f"{c.get('program')}|{_sem_kind(c)}|{c.get('locate_input_source') or '-'}") if family == "semantic" else _program
    attributed = _family_attributed(data.spec, family)
    held_all = [x for x in primary if lid2_heldout(data, x) and attributed(x)]
    worst = lid2_difference(data, dev, held_all, value=lambda c: (value(c) if value(c) is not None else False)
                            if lid2_heldout(data, c) else value(c), stratum=coarse, iters=data.iters, margin=margin)
    same_strata = lid2_difference(data, dev, held, value=value, stratum=coarse, iters=data.iters, margin=margin)
    out = {"id": hid, "available": True, "family": family, "margin": margin,
           "estimand": f"held-out minus DEV probe sub-call score, {family} checks (correct / dispatched; measurement-only "
                       "inputs, bounded locality), standardized to the held-out stratum mix"
                       + (f"; semantic kinds {sorted(confirmatory_semantic_kinds(data.spec))}" if family == "semantic" else ""),
           "estimate": prim["estimate"], "ci90": prim["ci90"], "ci95": prim["ci95"], "p": prim["p_noninferiority"],
           "p_mc_se": prim["p_mc_se"],
           "test": "one-sided non-inferiority (H0: difference <= -margin), studentized with the stratified cluster-bootstrap SE",
           "materially_lower": prim["materially_lower"],
           "materially_lower_strata": {k: bool(v.get("materially_lower")) for k, v in strata.items()},
           "strata": strata, "answered_only": answered, "dev_accuracy": prim["dev"], "heldout_accuracy": prim["heldout"],
           "unstandardized": {"estimate": flat.get("estimate"), "ci90": flat.get("ci90"), "dev": flat.get("dev"),
                              "heldout": flat.get("heldout")},
           "determinable": determinable,
           "worst_case": {"estimate": worst.get("estimate"), "ci90": worst.get("ci90"),
                          "same_strata_without_it": same_strata.get("estimate"),
                          "rule": "held-out undeterminable sub-calls of the family scored incorrect; strata without the "
                                  "truth class (it is unknown for them)"},
           "dev_subcalls": prim["dev_subcalls"], "heldout_subcalls": prim["heldout_subcalls"],
           "dev_tasks": prim["dev_tasks"], "heldout_tasks": prim["heldout_tasks"], "by_kind": by_kind,
           "by_stratum": per_stratum, "realism": _realism(data, value, heldout_only=False),
           "unattributed_unanswered": sum(1 for x in data.probe if data.primary_probe(x) and not x.get("answered")
                                          and x.get("family") == "unknown")}
    by_len: dict[str, Any] = {}
    for name in sorted({method_length_stratum(data, x["task_id"]) for x in held}):
        sub = [x for x in held if method_length_stratum(data, x["task_id"]) == name]
        d = lid2_difference(data, dev, sub, value=value, stratum=stratum, balance=balance, iters=data.iters, margin=margin)
        by_len[name] = {k: d.get(k) for k in ("available", "estimate", "ci90", "heldout", "heldout_tasks", "heldout_subcalls")}
    out["method_length"] = {"strata": by_len, "label": "held-out minus DEV by the target method's length (< 4 lines: allowed "
                                                       "only in the probe-only panel; descriptive)"}
    hold = [x for x in rows if x["split"] == "HOLDOUT" and x.get("task_family") == "fault"]
    if hold:
        h = lid2_difference(data, dev, hold, value=value, stratum=stratum, balance=balance, iters=data.iters, margin=margin)
        out["holdout_same_generator"] = {k: h.get(k) for k in ("available", "estimate", "ci90", "heldout_tasks", "heldout_subcalls")}
        out["holdout_same_generator"]["label"] = "HOLDOUT synthetic faults (DEV's generator) minus DEV (descriptive)"
    if family == "semantic":
        out["semantic_kinds"] = sorted(confirmatory_semantic_kinds(data.spec))
        rule, frame = _baseline_value("rule"), (lambda c: c.get("rule_frame_correct") if isinstance(c.get("correct_semantic"), bool) else None)
        dev_gain = _paired_score_diff(dev, value, rule, stratum, balance)
        out["rule_baseline"] = {"dev": _acc(value_accuracy(dev, rule)), "heldout": _acc(value_accuracy(held, rule)),
                                "dev_lm_minus_rule": _paired_lm_rule(dev), "heldout_lm_minus_rule": _paired_lm_rule(held),
                                "first_frame_rule": {"dev": _acc(value_accuracy(dev, frame)), "heldout": _acc(value_accuracy(held, frame)),
                                                     "label": "the older first-production-frame rule (descriptive)"}}
        out["level"] = lid2_level(data, held, value, stratum, balance)
        out["margin_vs_dev_gain"] = {"dev_lm_minus_rule_standardized": dev_gain, "margin": margin,
                                     "margin_exceeds_gain": None if dev_gain is None else margin >= dev_gain,
                                     "note": "a held-out drop of the whole margin leaves the LM no better than the rule when "
                                             "the margin exceeds the DEV gain; the level condition (M1) covers that case"}
        out["fault_site_profile"] = _fault_site_profile(data, primary)
    else:
        out["level"] = {"applicable": False, "holds": True, "reason": MICRO_LEVEL_NOT_APPLICABLE}
    dev_comp = [x for x in rows if x["split"] == "DEV" and LE.is_composite(x.get("kind"))]
    if dev_comp:
        out["dev_composites"] = {"accuracy": _acc(value_accuracy(dev_comp, value)), "subcalls": len(dev_comp),
                                 "descriptive": "DEV composites (run after the freeze only) vs DEV singles"}
    return out


# The prevalence rule that decision 4 superseded (checkpoint: same change left the semantic family when fewer than 10%
# of the DEV singles' labelled same-change sub-calls were YES). Its numbers are still reported; it is never applied.
SUPERSEDED_SAME_CHANGE_FLOOR = 0.10


def _yes_no_stats(xs: Sequence[Mapping[str, Any]], value: Callable[[Mapping[str, Any]], bool | None]) -> dict[str, Any]:
    """Accuracy, TPR (YES), TNR (NO), balanced accuracy and YES prevalence of labelled yes/no sub-calls (pooled)."""
    yes = [value(x) for x in xs if x.get("truth_class") == "yes" and value(x) is not None]
    no = [value(x) for x in xs if x.get("truth_class") == "no" and value(x) is not None]
    tpr = fmean(1.0 if v else 0.0 for v in yes)
    tnr = fmean(1.0 if v else 0.0 for v in no)
    n = len(yes) + len(no)
    return {"labelled": n, "yes": len(yes), "no": len(no), "yes_prevalence": len(yes) / n if n else None,
            "accuracy": (sum(1 for v in [*yes, *no] if v) / n) if n else None, "tpr": tpr, "tnr": tnr,
            "balanced_accuracy": None if tpr is None or tnr is None else (tpr + tnr) / 2}


def same_change_descriptive(data: Data) -> dict[str, Any]:
    """Same change (`locate_same_change`), DESCRIPTIVE since decision 4 (2026-12-19; the executor no longer sees the
    flag): on the probe rows LID-2 uses (measurement-only inputs, bounded, common replicates), per side (DEV singles,
    LID-2's held-out side, HOLDOUT): labelled sub-calls, accuracy, TPR, TNR, balanced accuracy, YES prevalence and the
    rule baseline's (always NO has balanced accuracy 0.5 by construction); the held-out minus DEV difference of balanced
    accuracy (standardized to the held-out program x locate input source mix, 90% and 95% cluster-bootstrap intervals;
    no test) and of plain accuracy; and the numbers of the superseded prevalence rule (never applied)."""
    value = _kind_value("same_change")
    rule = lambda c: c.get("rule_correct") if value(c) is not None and isinstance(c.get("rule_correct"), bool) else None  # noqa: E731
    rows = [x for x in data.probe if data.primary_probe(x) and value(x) is not None and x.get("truth_class") in ("yes", "no")]
    sides = {"dev": [x for x in rows if data.dev_single(x)], "heldout": [x for x in rows if lid2_heldout(data, x)],
             "holdout": [x for x in rows if x["split"] == "HOLDOUT"]}
    out: dict[str, Any] = {"descriptive": True, "decision": "decision 4 (2026-12-19): same change left LID-2's semantic "
                                                             "family; reported, never tested"}
    for side, xs in sides.items():
        st = _yes_no_stats(xs, value)
        rs = _yes_no_stats(xs, rule)
        out[side] = {**st, "tasks": len({x["task_id"] for x in xs}), "rule_accuracy": rs["accuracy"],
                     "rule_balanced_accuracy": rs["balanced_accuracy"]}
    dev, held = sides["dev"], sides["heldout"]
    stratum = lambda c: f"{c.get('program')}|same_change|{c.get('locate_input_source') or '-'}"  # noqa: E731
    if dev and held:
        ba = lid2_difference(data, dev, held, value=value, stratum=stratum, balance=lambda c: c.get("truth_class"),
                             iters=data.iters, margin=0.10)
        flat = lid2_difference(data, dev, held, value=value, stratum=lambda c: "all", pool=lambda c: "all",
                               iters=data.iters, margin=0.10)
        out["heldout_minus_dev"] = {
            "balanced_accuracy": {k: ba.get(k) for k in ("available", "estimate", "ci90", "ci95", "dev", "heldout", "reason")},
            "accuracy": {k: flat.get(k) for k in ("available", "estimate", "ci90", "ci95", "dev", "heldout")},
            "label": "held-out minus DEV (descriptive; no test)"}
    else:
        out["heldout_minus_dev"] = {"available": False, "reason": f"labelled same-change sub-calls: {len(dev)} DEV, "
                                                                  f"{len(held)} held-out"}
    d = out["dev"]
    out["superseded_prevalence_rule"] = {
        "dev_labelled": d["labelled"], "dev_yes": d["yes"], "prevalence": d["yes_prevalence"],
        "former_floor": SUPERSEDED_SAME_CHANGE_FLOOR, "applied": False,
        "former_outcome": (None if d["yes_prevalence"] is None else
                           "would have dropped same change" if d["yes_prevalence"] < SUPERSEDED_SAME_CHANGE_FLOOR
                           else "would have kept same change"),
        "note": "superseded by decision 4: same change is descriptive whatever its prevalence"}
    return out


def est_lid2(data: Data) -> dict[str, Any]:
    """LID-2 (Condition 2, probe mode): the intersection-union of the families' one-sided non-inferiority tests,
    p = max(p_micro, p_semantic) (level alpha for "every family is non-inferior"; no adjustment between the families).
    The semantic family is the fault-site question (`lid2.semantic_kinds`, decision 4); same change is reported beside
    it, descriptively (`same_change_descriptive`). It holds only as a whole, and only with the LEVEL condition (M1;
    `extra_condition`: held-out LM accuracy above the rule and always-NONE baselines in the semantic family, i.e. on
    the fault-site questions; micro has no non-LM baseline). One family alone is descriptive. Unavailable when either
    family is."""
    fams = {f: est_lid2_probe(data, f) for f in data.spec["lid2"].get("families") or LE.CHECK_FAMILIES}
    missing = [f for f, r in fams.items() if not r.get("available")]
    strata = {f"{f}:{k}": v for f, r in fams.items() for k, v in (r.get("materially_lower_strata") or {}).items()}
    level = {f: (r.get("level") or {}) for f, r in fams.items()}
    level_holds = all(v.get("holds", False) for v in level.values())
    common = {"families": fams, "materially_lower": any(r.get("materially_lower") for r in fams.values()),
              "materially_lower_strata": strata, "level": {"holds": level_holds, "families": level},
              "determinable_flag": any((r.get("determinable") or {}).get("flag") for r in fams.values()),
              "margin": {f: r.get("margin") for f, r in fams.items()},
              "semantic_kinds": sorted(confirmatory_semantic_kinds(data.spec)),
              "same_change_descriptive": same_change_descriptive(data)}
    if missing:
        return unavailable("LID-2", "; ".join(f"{f}: {fams[f].get('reason')}" for f in missing), **common)
    p = max(r["p"] for r in fams.values()) if all(r.get("p") is not None for r in fams.values()) else None
    return {"id": "LID-2", "available": p is not None, **common,
            "estimand": "held-out minus DEV probe sub-call score per family (micro, semantic); every family non-inferior",
            "estimate": {f: r["estimate"] for f, r in fams.items()}, "ci95": None,
            "ci90_by_family": {f: r["ci90"] for f, r in fams.items()}, "p": p,
            "p_by_family": {f: r["p"] for f, r in fams.items()},
            "p_mc_se": max((r.get("p_mc_se") or 0.0) for r in fams.values()),
            "extra_condition": level_holds,
            "extra_condition_text": "level: held-out LM above the rule and always-NONE baselines (semantic family: the "
                                    "fault-site questions; nominal alpha)",
            "test": "intersection-union of one-sided non-inferiority tests (p = max over families)"}


def _paired_lm_rule(rows: Sequence[Mapping[str, Any]]) -> float | None:
    """Mean over semantic sub-calls with both labels of (LM correct - rule correct)."""
    vals = [(1.0 if c["correct_semantic"] else 0.0) - (1.0 if c["rule_correct"] else 0.0) for c in rows
            if isinstance(c.get("correct_semantic"), bool) and isinstance(c.get("rule_correct"), bool)]
    return fmean(vals)


def natural_use_table(data: Data) -> list[dict[str, Any]]:
    """C2-E descriptive: per arm and invoker (executor, hook, and `all` combined), program calls, the share the kernel
    accepted, sub-calls dispatched and answered, and accuracy (the confirmatory checks, `checks_value`; micro; semantic,
    the declared kinds; same change, descriptive)."""
    calls_by: dict[tuple[str, str], list[Mapping[str, Any]]] = {}
    for r in data.runs:
        if not r.get("completed"):
            continue
        for pc in r.get("program_calls") or ():
            if isinstance(pc, Mapping):
                calls_by.setdefault((r["arm"], LE.invoked_by(pc, r)), []).append(pc)
                calls_by.setdefault((r["arm"], "all"), []).append(pc)
    subs_by: dict[tuple[str, str], list[Mapping[str, Any]]] = {}
    for c in data.calls:
        subs_by.setdefault((c["arm"], c.get("invoked_by") or "unknown"), []).append(c)
        subs_by.setdefault((c["arm"], "all"), []).append(c)
    out = []
    for key in sorted(set(calls_by) | set(subs_by)):
        pcs, subs = calls_by.get(key, []), subs_by.get(key, [])
        out.append({"arm": key[0], "invoked_by": key[1], "program_calls": len(pcs),
                    "accepted_share": (sum(1 for c in pcs if c.get("accepted") is True) / len(pcs)) if pcs else None,
                    "subcalls_dispatched": len(subs), "answered": sum(1 for c in subs if c.get("answered")),
                    "accuracy": _acc(value_accuracy(subs, checks_value(data.spec))),
                    "accuracy_micro": _acc(value_accuracy(subs, _family_value("micro"))),
                    "accuracy_semantic": _acc(value_accuracy(subs, _lid2_value(data.spec, "semantic"))),
                    "accuracy_same_change": _acc(value_accuracy(subs, _kind_value("same_change")))})
    return out


def est_c2e(data: Data) -> dict[str, Any]:
    """C2-E (natural use, secondary): held-out minus DEV per-sub-call accuracy of the program calls that occur in real
    runs of the program arm (executor- and hook-invoked COMBINED; every labelled check of the confirmatory kinds,
    `checks_value`: micro and fault site; same change is descriptive since decision 4), correct / dispatched,
    standardized to the held-out program x invoker mix (hooks call programs on other inputs than the executor does);
    one-sided non-inferiority at the margin, as LID-2. The same difference within each invoker and the per-invoker
    acceptance and accuracy table are descriptive."""
    s = data.spec["c2e"]
    margin = float(s["margin"])
    calls = [c for c in data.calls if c["arm"] in s["arms"]]
    dev = [c for c in calls if data.dev_single(c)]
    held = [c for c in calls if data.heldout(c)]
    value = checks_value(data.spec)
    table = natural_use_table(data)
    if not value_accuracy(dev, value)[1] or not value_accuracy(held, value)[1]:
        return unavailable("C2-E", f"determinable sub-calls in natural use: {value_accuracy(dev, value)[1]} DEV, "
                                   f"{value_accuracy(held, value)[1]} held-out in {s['arms']}", by_invoker=table)
    stratum = lambda c: f"{c.get('program')}|{c.get('invoked_by') or 'unknown'}"  # noqa: E731
    prim = lid2_difference(data, dev, held, value=value, iters=data.p_iters, margin=margin, stratum=stratum, pool=stratum)
    if not prim["available"]:
        return unavailable("C2-E", prim["reason"], by_invoker=table)
    split = {}
    for who in LE.INVOKERS:  # descriptive: the same contrast within one invoker (no test)
        d_w, h_w = [c for c in dev if c.get("invoked_by") == who], [c for c in held if c.get("invoked_by") == who]
        r = lid2_difference(data, d_w, h_w, value=value, iters=data.iters, margin=margin) if d_w and h_w else {"available": False}
        split[who] = {k: r.get(k) for k in ("available", "estimate", "ci90", "dev", "heldout", "dev_subcalls", "heldout_subcalls")}
    return {"id": "C2-E", "available": True, "arms": s["arms"], "margin": margin,
            "estimand": "held-out minus DEV natural-use sub-call accuracy (correct / dispatched; micro and fault-site "
                        "checks), program arm, standardized to the held-out program x invoker mix",
            "estimate": prim["estimate"], "ci90": prim["ci90"], "ci95": prim["ci95"], "p": prim["p_noninferiority"],
            "p_mc_se": prim["p_mc_se"],
            "test": "one-sided non-inferiority (H0: difference <= -margin), studentized with the stratified cluster-bootstrap SE",
            "materially_lower": prim["materially_lower"], "dev_accuracy": prim["dev"], "heldout_accuracy": prim["heldout"],
            "dev_subcalls": prim["dev_subcalls"], "heldout_subcalls": prim["heldout_subcalls"], "by_invoker": table,
            "by_invoker_difference": split, "program_rates": program_rates(data, data.runs)}


def probe_effective(x: Mapping[str, Any]) -> bool | None:
    """A probe call's program-level effectiveness: the kernel accepted its output (`program_outcome` accepted) and it
    dispatched at least one sub-call; None when the call did not run (infrastructure, skipped)."""
    if not x.get("completed"):
        return None
    return x.get("program_outcome") == "accepted" and (x.get("subcalls_dispatched") or 0) >= 1


def est_c2pe(data: Data) -> dict[str, Any]:
    """C2-PE (secondary; H1, selection on scorable items): held-out minus DEV share of EFFECTIVE probe calls (accepted
    with at least one dispatched sub-call, `probe_effective`) on the measurement-only inputs in the bounded locality,
    the common replicates, standardized to the held-out program mix; one-sided non-inferiority at the margin,
    studentized as LID-2. A program that stops producing checkable sub-calls on new tasks fails here even when the
    sub-calls it does produce stay accurate."""
    margin = float((data.spec.get("c2pe") or {}).get("margin", 0.10))
    calls = [x for x in _common(data.probe_runs, data.spec, data.panel == "confirmatory")
             if data.primary_probe(x) and probe_effective(x) is not None]
    dev = [x for x in calls if data.dev_single(x)]
    held = [x for x in calls if lid2_heldout(data, x)]
    if not dev or not held:
        return unavailable("C2-PE", f"probe calls: {len(dev)} DEV, {len(held)} held-out (measurement-only inputs, bounded)")
    prim = lid2_difference(data, dev, held, value=probe_effective, iters=data.p_iters, margin=margin)
    if not prim["available"]:
        return unavailable("C2-PE", prim["reason"])
    outcomes = {side: dict(Counter(str(x.get("program_outcome")) for x in xs)) for side, xs in (("dev", dev), ("heldout", held))}
    return {"id": "C2-PE", "available": True, "margin": margin,
            "estimand": "held-out minus DEV share of probe calls accepted with >= 1 dispatched sub-call (program mix)",
            "estimate": prim["estimate"], "ci90": prim["ci90"], "ci95": prim["ci95"], "p": prim["p_noninferiority"],
            "p_mc_se": prim["p_mc_se"],
            "test": "one-sided non-inferiority (H0: difference <= -margin), studentized with the stratified cluster-bootstrap SE",
            "materially_lower": prim["materially_lower"], "dev_share": prim["dev"], "heldout_share": prim["heldout"],
            "dev_calls": prim["dev_subcalls"], "heldout_calls": prim["heldout_subcalls"], "program_outcomes": outcomes}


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
    se = statistics.stdev(res["draws"]) if len(res["draws"]) > 1 else None
    p = noninferiority_p(res["estimate"], se, m, min(len(held), len(dev)))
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
            "estimate": res["estimate"], "ci95": res["ci95"], "ci90": res["ci90"], "p": p, "p_percentile": res["p_le_null"],
            "p_mc_se": mc_se(res["p_le_null"], len(res["draws"])),
            "test": "non-inferiority (H0: difference <= -margin), studentized with the stratified cluster-bootstrap SE",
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


def probe_cell_accuracy(data: Data, arm_locality: Mapping[str, str], arms: Sequence[str]) -> dict[tuple[str, str], tuple[int, int]]:
    """Per (held-out task, arm): (correct, determinable) probe sub-calls (`checks_value`: micro and the declared
    semantic kinds) on the measurement-only inputs in the arm's locality (`lid3b.arm_locality`): the arm's sub-call
    reliability measured on fixed inputs."""
    src = (data.spec.get("probe") or {}).get("primary_input", "hidden_log")
    by_loc: dict[tuple[str, str], list[int]] = {}
    value = checks_value(data.spec)
    for x in data.probe:
        v = value(x)
        if x.get("input_source") != src or not data.heldout(x) or v is None:
            continue
        c = by_loc.setdefault((x["task_id"], data.loc_class(x.get("locality"))), [0, 0])
        c[0] += 1 if v else 0
        c[1] += 1
    out = {}
    for (t, loc), (k, n) in by_loc.items():
        for arm in arms:
            if arm_locality.get(arm) == loc:
                out[(t, arm)] = (k, n)
    return out


def est_lid3b(data: Data) -> dict[str, Any]:
    """LID-3b (gap decomposition, harness-cg eqs. 7-13): per held-out (task, arm) cell of the program and ablation
    arms, drop = mean prefix neighbour graded reward - mean graded outcome, regressed on (A) 1 - mean prefix similarity
    and (B) the sub-call error rate (1 - correct / dispatched), B measured in probe mode on the task at the arm's
    locality (natural-use sub-calls when there is no probe data); both coefficients > 0 (intersection-union of
    one-sided cluster-bootstrap tests). The full-trajectory regression is secondary (concurrent association)."""
    s = data.spec["lid3b"]
    arms = s["arms"]
    held = [r for r in data.runs if data.heldout(r) and r["arm"] in arms]
    acc = probe_cell_accuracy(data, s.get("arm_locality") or {}, arms)
    b_source = "probe mode (measurement-only inputs, the arm's locality)"
    if not acc:
        acc = cell_accuracy([c for c in data.calls if c["arm"] in arms and c["split"] == "PROSPECTIVE" and c.get("panel") == data.panel],
                            value=checks_value(data.spec))
        b_source = "natural use, executor- and hook-invoked sub-calls combined (no probe data)"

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
    return {"id": "LID-3b", "available": p is not None, "arms": arms, "representation": data.rep, "b_source": b_source,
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
            acc = cell_accuracy([c for c in data.calls if c["split"] == "PROSPECTIVE" and c.get("panel") == data.panel],
                                value=checks_value(data.spec))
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
            "estimand": f"DiD: [held-out - DEV(LOTO)] prefix similarity, {s['treatment']} ({PROGRAMS_PLUS_HOOKS}) minus "
                        f"{s['control']}",
            "estimate": main["estimate"], "ci95": main["ci95"], "p": main["p"], "p_mc_se": main["p_mc_se"],
            "test": "two-sample cluster permutation (held-out vs DEV paired arm differences), one-sided",
            "heldout_arm_effect": main["heldout_arm_effect"], "dev_arm_effect": main["dev_arm_effect"],
            "heldout_clusters": main["heldout_clusters"], "dev_clusters": main["dev_clusters"],
            "sensitivity": sens, "supporting": supporting,
            "reference_equalization": next((m.get("reference_equalization") for m in data.measures.values()), None)}


def cluster_test(data: Data, hid: str, per_task: Mapping[str, float], *, alternative: str = "greater", null: float = 0.0,
                 estimand: str = "") -> dict[str, Any]:
    """One-sample test of per-task values on cluster means: exact sign-flip of (value - null), cluster bootstrap CI."""
    per_cl = cluster_means(data, per_task)
    if len(per_cl) < 2:
        return unavailable(hid, f"{len(per_cl)} clusters", estimand=estimand, n_tasks=len(per_task))
    test = sign_flip([v - null for v in per_cl.values()])
    boot = cluster_bootstrap(list(per_cl.items()), lambda xs: fmean(xs), iters=data.iters, seed=data.seed)
    p = {"greater": test["p_greater"], "less": test["p_less"], "two_sided": test["p_two_sided"]}[alternative]
    return {"id": hid, "available": True, "estimand": estimand, "estimate": statistics.fmean(per_cl.values()),
            "ci95": boot["ci95"], "ci90": boot["ci90"], "p": p, "alternative": alternative, "null": null,
            "test": f"exact sign-flip permutation on cluster means ({alternative}{'' if not null else f', null {null:+g}'})",
            "n_tasks": len(per_task), "n_clusters": len(per_cl), "per_task": {t: _r(v) for t, v in sorted(per_task.items())}}


def _locality_units(data: Data, rows: Iterable[Mapping[str, Any]], value: Callable[[Mapping[str, Any]], bool | None]
                    ) -> dict[tuple[str, str, str, int], dict[str, Any]]:
    """Per input unit (task, source, program, input index): correct / determinable sub-calls per locality class
    (replicates pooled), the whole-file inputs' mean size, and Q1's `prompt_superset` flags of the whole-file
    sub-calls (the whole-file prompt holds everything the bounded one does)."""
    units: dict[tuple[str, str, str, int], dict[str, Any]] = {}
    for x in rows:
        loc = data.loc_class(x.get("locality"))
        if loc not in ("bounded", "unbounded"):
            continue
        u = units.setdefault((x["task_id"], str(x.get("input_source")), str(x.get("program")), int(x.get("input_index") or 0)),
                             {"bounded": [0, 0], "unbounded": [0, 0], "chars": [], "superset": []})
        if loc == "unbounded" and isinstance(x.get("prompt_superset"), bool):
            u["superset"].append(x["prompt_superset"])
        v = value(x)
        if v is None:
            continue
        u[loc][0] += 1 if v else 0
        u[loc][1] += 1
        if loc == "unbounded" and isinstance(x.get("input_chars"), (int, float)) and x["input_chars"] > 0:
            u["chars"].append(float(x["input_chars"]))
    return units


def _superset(u: Mapping[str, Any]) -> bool | None:
    """A unit's whole-file prompts are supersets of its bounded ones: every recorded flag true (None: none recorded)."""
    return None if not u["superset"] else all(u["superset"])


def locality_damage(data: Data, rows: Sequence[Mapping[str, Any]], value: Callable[[Mapping[str, Any]], bool | None],
                    *, superset_only: bool = False) -> tuple[dict[str, float], dict[str, float]]:
    """Per task: mean over its input units of accuracy(bounded) - accuracy(unbounded), and the mean log size of the
    unbounded (whole-file) inputs; with `superset_only`, only units whose whole-file prompts are supersets of the
    bounded ones (`_superset` true)."""
    per_unit: dict[str, list[float]] = {}
    size: dict[str, list[float]] = {}
    for (t, _s, _p, _i), u in _locality_units(data, rows, value).items():
        if superset_only and _superset(u) is not True:
            continue
        if u["bounded"][1] and u["unbounded"][1]:
            per_unit.setdefault(t, []).append(u["bounded"][0] / u["bounded"][1] - u["unbounded"][0] / u["unbounded"][1])
            if u["chars"]:
                size.setdefault(t, []).append(math.log(statistics.fmean(u["chars"])))
    return ({t: statistics.fmean(v) for t, v in per_unit.items()}, {t: statistics.fmean(v) for t, v in size.items()})


def _lid5_strata(data: Data, side: str) -> dict[str, Callable[[str], bool]]:
    """The strata of LID-5's descriptive companions: held-out tasks (all, singles, composites, depth 2, depth 3), and
    the DEV singles."""
    if side == "dev":
        return {"singles": lambda t: True}
    kind = lambda t: (data.info.get(t) or {}).get("kind")  # noqa: E731
    depth = lambda t: int((data.info.get(t) or {}).get("depth") or 1)  # noqa: E731
    return {"all": lambda t: True, "singles": lambda t: not LE.is_composite(kind(t)),
            "composites": lambda t: LE.is_composite(kind(t)), "depth2": lambda t: LE.is_composite(kind(t)) and depth(t) == 2,
            "depth3": lambda t: LE.is_composite(kind(t)) and depth(t) >= 3}


def lid5_reverse(data: Data, held: Sequence[Mapping[str, Any]], dev: Sequence[Mapping[str, Any]],
                 families: Mapping[str, Callable[[Mapping[str, Any]], bool | None]], *, superset_only: bool) -> dict[str, Any]:
    """LID-5's pre-registered DESCRIPTIVE companion (decision 3, 2026-12-19): the reverse direction, whole-file minus
    bounded probe sub-call accuracy, paired by input unit exactly as LID-5 (`locality_damage`, the same superset
    filter), per family (`all_checks`: LID-5's own value; micro; semantic, the declared kinds; same change) and
    stratum (`_lid5_strata`); the mean over clusters of the per-task values with a 95% cluster-bootstrap interval. No
    test: LID-5 stays one-sided."""
    out: dict[str, Any] = {}
    for fam, value in families.items():
        cells: dict[str, Any] = {}
        for side, rows in (("heldout", held), ("dev", dev)):
            per_task, _ = locality_damage(data, rows, value, superset_only=superset_only)
            for name, sel in _lid5_strata(data, side).items():
                cm = cluster_means(data, {t: -v for t, v in per_task.items() if sel(t)})
                ci = (cluster_bootstrap(list(cm.items()), lambda xs: fmean(xs), iters=data.iters, seed=data.seed)["ci95"]
                      if len(cm) >= 2 else None)
                cells[f"{side}|{name}"] = {"tasks": sum(1 for t in per_task if sel(t)), "clusters": len(cm),
                                           "estimate": fmean(cm.values()), "ci95": ci}
        out[fam] = cells
    return {"estimand": "whole-file - bounded probe sub-call accuracy (the reverse of LID-5), paired by input unit, "
                        "cluster means", "descriptive": True, "by_family": out,
            "label": "pre-registered descriptive companion of LID-5 (decision 3); no test"}


def lid5_refusal_sensitivity(data: Data, held: Sequence[Mapping[str, Any]], value: Callable[[Mapping[str, Any]], bool | None],
                             *, superset_only: bool, source: str) -> dict[str, Any]:
    """LID-5 under deadline refusals (decision 3; reported, not a test). A sub-call the broker refused past the
    program's deadline (`subcalls_refused_deadline`) is never dispatched, so the primary rule (correct / dispatched)
    leaves it out; the dispatched sub-calls of such a call that got no answer count as incorrect there.
    `refused_as_missing`: those unanswered sub-calls of calls with a deadline refusal are missing too (the
    sensitivity of decision 3: deadline casualties excluded, never incorrect). `refused_as_incorrect`: the other
    bound, every deadline-refused sub-call an incorrect dispatched one. `units_without_refusals`: only input units
    with no deadline refusal in either locality (removes the refusals' selection of which questions get answered).
    Each is LID-5's estimate with its interval and one-sided sign-flip p (descriptive); the counts by locality."""
    calls = [x for x in _common(data.probe_runs, data.spec, data.panel == "confirmatory")
             if x.get("completed") and data.heldout(x) and x.get("input_source") == source]
    refused = {x["key"]: int(x.get("subcalls_refused_deadline") or 0) for x in calls}
    hit = {k for k, n in refused.items() if n > 0}

    def unit(x: Mapping[str, Any]) -> tuple[str, str, str, int]:
        return (x["task_id"], str(x.get("input_source")), str(x.get("program")), int(x.get("input_index") or 0))

    hit_units = {unit(x) for x in calls if x["key"] in hit}
    extra = [{"task_id": x["task_id"], "input_source": x.get("input_source"), "program": x.get("program"),
              "input_index": x.get("input_index"), "locality": x.get("locality"), "run_key": x["key"], "answered": False,
              "refused_deadline": True} for x in calls for _ in range(refused[x["key"]])]
    variants = {
        "refused_as_missing": locality_damage(
            data, held, lambda c: None if c.get("answered") is False and c.get("run_key") in hit else value(c),
            superset_only=superset_only)[0],
        "refused_as_incorrect": locality_damage(
            data, [*held, *extra], lambda c: False if c.get("refused_deadline") else value(c), superset_only=superset_only)[0],
        "units_without_refusals": locality_damage(data, [x for x in held if unit(x) not in hit_units], value,
                                                  superset_only=superset_only)[0]}
    out: dict[str, Any] = {"descriptive": True, "label": "LID-5 under deadline refusals (decision 3); reported, not a test"}
    for name, per_task in variants.items():
        r = cluster_test(data, f"LID-5:{name}", per_task, alternative="greater",
                         estimand="probe sub-call accuracy bounded - unbounded (whole-file), paired by input, held-out")
        out[name] = {k: r.get(k) for k in ("available", "estimate", "ci95", "p", "n_tasks", "n_clusters", "reason")}
    counts: dict[str, Any] = {}
    for loc in ("bounded", "unbounded"):
        cs = [x for x in calls if data.loc_class(x.get("locality")) == loc]
        counts[loc] = {"calls": len(cs), "calls_with_deadline_refusals": sum(1 for x in cs if x["key"] in hit),
                       "deadline_refused_subcalls": sum(refused[x["key"]] for x in cs),
                       "dispatched_subcalls": sum(int(x.get("subcalls_dispatched") or 0) for x in cs),
                       "unanswered_in_refusing_calls": sum(max(0, int(x.get("subcalls_dispatched") or 0)
                                                               - int(x.get("subcalls_answered") or 0))
                                                           for x in cs if x["key"] in hit)}
    out["counts"] = counts
    out["units_with_refusals"] = len(hit_units)
    return out


def locality_deadlines(data: Data, source: str) -> dict[str, Any]:
    """Whether both localities ran with the same deadline (decision 3: probe mode gives both localities the same
    generous deadline, the probe spec's `bounded_timeout_factor`): per program, the distinct `timeout_s` recorded by
    the held-out and DEV probe calls of `source` per locality class; `equal` is None when no call records it (rows
    written before the field)."""
    by: dict[str, dict[str, set[float]]] = {}
    for x in data.probe_runs:
        if x.get("input_source") != source or not (data.heldout(x) or data.dev_single(x)):
            continue
        loc = data.loc_class(x.get("locality"))
        t = x.get("timeout_s")
        if loc in ("bounded", "unbounded") and isinstance(t, (int, float)) and not isinstance(t, bool):
            by.setdefault(str(x.get("program")), {"bounded": set(), "unbounded": set()})[loc].add(float(t))
    per = {p: {"bounded": sorted(v["bounded"]), "unbounded": sorted(v["unbounded"]),
               "equal": (v["bounded"] == v["unbounded"]) if v["bounded"] and v["unbounded"] else None}
           for p, v in sorted(by.items())}
    eq = [v["equal"] for v in per.values() if v["equal"] is not None]
    return {"by_program": per, "recorded": bool(per), "equal": all(eq) if eq else None,
            "note": "decision 3: both localities get the same deadline in probe mode; None: no call records `timeout_s`"}


def est_lid5(data: Data) -> dict[str, Any]:
    """LID-5 (locality, C2-P; the mediator manipulated): probe-mode sub-call accuracy (correct / dispatched, every
    labelled check of the confirmatory kinds, `checks_value`: micro and fault site) in the bounded locality minus the
    unbounded (whole-file) one, paired by input unit (task, source, program, input) on the measurement-only inputs of
    held-out tasks; per-task means, exact sign-flip on cluster means (one-sided: bounded better; decision 3 keeps it
    one-sided). Only units whose whole-file prompts hold everything the bounded prompts do (Q1's
    `prompt_superset`; `lid5.require_prompt_superset`) enter, so the contrast adds context and removes nothing; when
    no flag is recorded every unit enters and the result says so. Supporting: every unit, the answered-only damage
    (H4), the answer, refusal (deadline included) and infrastructure rates by locality, the prompt flags by locality,
    interactions with composition depth (composite - single, depth 3 - depth 2) and with input size (correlation of
    the damage with the whole-file inputs' log size), per-family damage (same change descriptive), the DEV contrast,
    and the natural-use outcome contrast of the program arm with its unbounded ablation. Pre-registered descriptive
    companions (decision 3): the reverse direction per family and stratum (`lid5_reverse`), the deadline-refusal
    sensitivity (`lid5_refusal_sensitivity`) and whether both localities had the same deadline (`locality_deadlines`)."""
    src = (data.spec.get("probe") or {}).get("primary_input", "hidden_log")
    rows = [x for x in data.probe if x.get("input_source") == src]
    value = checks_value(data.spec)
    held = [x for x in rows if data.heldout(x)]
    recorded = any(isinstance(x.get("prompt_superset"), bool) for x in held if data.loc_class(x.get("locality")) == "unbounded")
    only = bool((data.spec.get("lid5") or {}).get("require_prompt_superset", True)) and recorded
    per_task, size = locality_damage(data, held, value, superset_only=only)
    res = cluster_test(data, "LID-5", per_task, alternative="greater",
                       estimand="probe sub-call accuracy bounded - unbounded (whole-file), paired by input, held-out")
    if not res["available"]:
        res["reason"] = f"{len(per_task)} held-out tasks with both localities on the same inputs"
    info = data.info
    kind = {t: (info.get(t) or {}).get("kind") for t in per_task}
    depth = {t: (info.get(t) or {}).get("depth", 1) for t in per_task}
    single = [v for t, v in per_task.items() if not LE.is_composite(kind[t])]
    comp = [v for t, v in per_task.items() if LE.is_composite(kind[t])]
    inter = {"composite_minus_single": _rd(permutation_mean_diff(comp, single, perms=data.perms, seed=data.seed)),
             "depth3_minus_depth2": _rd(permutation_mean_diff([v for t, v in per_task.items() if depth[t] >= 3],
                                                              [v for t, v in per_task.items() if depth[t] == 2],
                                                              perms=data.perms, seed=data.seed)),
             "mean_single": fmean(single), "mean_composite": fmean(comp)}
    both = sorted(t for t in per_task if t in size)
    sz = {"available": False}
    if len(both) >= 3:
        x, y = [size[t] for t in both], [per_task[t] for t in both]
        r0 = pearson(x, y)
        sz = {"available": r0 is not None, "r_log_size_damage": r0, "tasks": len(both),
              "p_r_greater_0": permutation_corr_greater(x, y, perms=data.perms, seed=data.seed) if r0 is not None else None}
    fam_values = {"all_checks": value, **{f: _lid2_value(data.spec, f) for f in LE.CHECK_FAMILIES},
                  "same_change": _kind_value("same_change")}
    fams = {}
    for f, fv in fam_values.items():
        if f == "all_checks":
            continue
        pt, _ = locality_damage(data, held, fv)
        fams[f] = {"tasks": len(pt), "mean_damage": fmean(cluster_means(data, pt).values()),
                   **({"descriptive": "same change (decision 4)"} if f == "same_change" else {})}
    dev_rows = [x for x in rows if data.dev_single(x)]
    dev_pt, _ = locality_damage(data, dev_rows, value)
    dev = cluster_test(data, "LID-5:DEV", dev_pt, alternative="two_sided", estimand="the same on DEV single faults")
    nat = data.spec["lid5"].get("natural") or {}
    hr = [r for r in data.runs if data.heldout(r)]
    out_c = paired_contrast(data, "LID-5:outcome", cell_values(hr, _full), nat.get("bounded", "h0p"),
                            nat.get("unbounded", "h0p-unbounded"), {r["task_id"] for r in hr}, alternative="two_sided",
                            estimand="natural use: full pass, program arm - its unbounded ablation (held-out)")
    for x in (dev, out_c):
        x.pop("per_task", None)
    units = _locality_units(data, held, value)
    sup = Counter("superset" if _superset(u) else ("not_superset" if _superset(u) is False else "not_recorded")
                  for u in units.values())
    every, _ = locality_damage(data, held, value)
    ans, _ = locality_damage(data, held, lambda c: value(c) if c.get("answered") else None, superset_only=only)
    res.update(kind_interaction=inter, size_interaction=sz, by_family=fams, dev=dev, outcome_contrast=out_c,
               superset_filter=("prompt_superset true (whole-file prompts hold the bounded content)" if only else
                                "none: prompt_superset not recorded, every unit enters" if not recorded else "off (spec)"),
               units_by_superset=dict(sup),
               every_unit={"tasks": len(every), "estimate": fmean(cluster_means(data, every).values())},
               answered_only={"tasks": len(ans), "estimate": fmean(cluster_means(data, ans).values()),
                              "label": "damage among answered sub-calls only (H4 sensitivity)"},
               rates_by_locality=locality_rates(data, src),
               reverse_direction=lid5_reverse(data, held, dev_rows, fam_values, superset_only=only),
               refusal_sensitivity=lid5_refusal_sensitivity(data, held, value, superset_only=only, source=src),
               deadlines=locality_deadlines(data, src),
               note="the mediator (sub-call input locality) is manipulated by the kernel on fixed inputs")
    return res


def locality_rates(data: Data, source: str) -> dict[str, Any]:
    """H4 (descriptive): per side (held-out, DEV singles) and locality class, over the probe calls of `source`: calls,
    the infrastructure-failure share, the answer rate and the refusal rate of dispatched sub-calls (`subcalls_refused`,
    of which `subcalls_refused_deadline`), and Q1's prompt flags (share of sub-calls with a windowed log, mean of
    `prompt_sources_included`)."""
    out: dict[str, Any] = {}
    calls = [x for x in data.probe_runs if x.get("input_source") == source]
    subs = [x for x in data.probe if x.get("input_source") == source]
    for side, sel in (("heldout", data.heldout), ("dev", data.dev_single)):
        for loc in ("bounded", "unbounded"):
            cs = [x for x in calls if sel(x) and data.loc_class(x.get("locality")) == loc]
            ran = [x for x in cs if x.get("completed") or x.get("infra")]
            disp = sum(x.get("subcalls_dispatched") or 0 for x in cs if x.get("completed"))
            ss = [x for x in subs if sel(x) and data.loc_class(x.get("locality")) == loc]
            win = [x["prompt_log_windowed"] for x in ss if isinstance(x.get("prompt_log_windowed"), bool)]
            inc = [float(x["prompt_sources_included"]) for x in ss if isinstance(x.get("prompt_sources_included"), (int, float))
                   and not isinstance(x.get("prompt_sources_included"), bool)]
            out[f"{side}|{loc}"] = {
                "calls": len(cs), "infra_share": (sum(1 for x in ran if x.get("infra")) / len(ran)) if ran else None,
                "subcalls_dispatched": disp,
                "answer_rate": (sum(x.get("subcalls_answered") or 0 for x in cs if x.get("completed")) / disp) if disp else None,
                "refusal_rate": (sum(x.get("subcalls_refused") or 0 for x in cs if x.get("completed")) / disp) if disp else None,
                "deadline_refusal_rate": (sum(x.get("subcalls_refused_deadline") or 0 for x in cs if x.get("completed")) / disp)
                if disp else None,
                "log_windowed_share": fmean(1.0 if w else 0.0 for w in win), "sources_included_mean": fmean(inc)}
    return out


def _cgm_tables(data: Data, rows: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """Per task (calls pooled over replicates): per-constituent found rates (LM, rule), recall, record accuracy, ARI,
    listed share, reach (the share of calls that asked about one of the constituent's records) and Q1's counts."""
    by: dict[str, list[Mapping[str, Any]]] = {}
    for d in rows:
        by.setdefault(d["task_id"], []).append(d)
    out = {}
    for t, ds in by.items():
        k = int(ds[0].get("n_constituents") or 1)
        tab: dict[str, Any] = {"calls": len(ds), "k": k, "kind": ds[0].get("kind"), "constituents": ds[0].get("constituents") or [],
                               "split": ds[0].get("split"), "panel": ds[0].get("panel")}
        tab["recall_rule_frame"] = fmean(d["recall_rule_frame"] for d in ds if d.get("recall_rule_frame") is not None)
        for who in ("lm", "rule"):
            tab[f"found_{who}"] = [statistics.fmean(1.0 if d[f"found_{who}"][j] else 0.0 for d in ds) for j in range(k)]
            tab[f"recall_{who}"] = statistics.fmean(tab[f"found_{who}"])
            ra = [d[f"record_acc_{who}"] for d in ds if d.get(f"record_acc_{who}") is not None]
            tab[f"record_acc_{who}"] = fmean(ra)
            ari = [d[f"ari_{who}"] for d in ds if d.get(f"ari_{who}") is not None]
            tab[f"ari_{who}"] = fmean(ari)
        ls = [d["listed"] for d in ds if d.get("listed") is not None]
        tab["listed"] = [statistics.fmean(1.0 if v[j] else 0.0 for v in ls) for j in range(k)] if ls else None
        rs = [d["reached"] for d in ds if d.get("reached") is not None]
        tab["reached"] = [statistics.fmean(1.0 if v[j] else 0.0 for v in rs) for j in range(k)] if rs else None
        for c in PA.TRIAGE_COUNTS:
            tab[c] = fmean(float(d[c]) for d in ds if isinstance(d.get(c), int))
        out[t] = tab
    return out


def _cgm_scope(data: Data) -> Callable[[Mapping[str, Any]], bool]:
    """Tasks CG-M uses: DEV (composites run after the freeze only, so never in pilot mode), this panel, and the
    probe-only panel's pairs (`cgm.extra_panels`; confirmatory custody, so never in pilot mode either)."""
    c = data.spec.get("cgm") or {}
    splits = set(c.get("splits") or ("DEV", "PROSPECTIVE"))
    panels = {data.panel, *(c.get("extra_panels") or ())}
    return lambda v: (v["split"] == "DEV" and "DEV" in splits) or (
        v["split"] == "PROSPECTIVE" and v["panel"] in panels and "PROSPECTIVE" in splits)


def _cgm_constituents(data: Data, tabs: Mapping[str, Mapping[str, Any]], sel: Callable[[Mapping[str, Any]], bool],
                      who: str = "lm", attainable_only: bool = False) -> dict[str, list[tuple[float, float]]]:
    """Per composite: (found rate in the composite's decomposition, found rate as a single task) of each constituent
    with a labelled single; with `attainable_only`, only the constituents whose fault site is a candidate option in
    both (listed in at least half the calls of each)."""
    single = {t: v for t, v in tabs.items() if not LE.is_composite(v["kind"])}
    out = {}
    for t, v in tabs.items():
        if not LE.is_composite(v["kind"]) or t in data.excluded_composites or not sel(v):
            continue
        cs = []
        for j, c in enumerate(v["constituents"][:v["k"]]):
            if c not in single:
                continue
            if attainable_only and not (v.get("listed") and single[c].get("listed")
                                        and v["listed"][j] >= 0.5 and single[c]["listed"][0] >= 0.5):
                continue
            cs.append((v[f"found_{who}"][j], single[c][f"recall_{who}"]))
        if cs:
            out[t] = cs
    return out


def _cgm_diffs(data: Data, tabs: Mapping[str, Mapping[str, Any]], sel: Callable[[Mapping[str, Any]], bool], who: str = "lm",
               attainable_only: bool = False) -> dict[str, float]:
    """Per composite: the mean over its constituents of (found in the composite's decomposition - found as a single
    task) (`_cgm_constituents`)."""
    return {t: statistics.fmean(fc - fs for fc, fs in cs)
            for t, cs in _cgm_constituents(data, tabs, sel, who, attainable_only).items()}


def paired_noninferiority_score_p(losses: int, gains: int, n: int, margin: float) -> float | None:
    """Tango's (1998) score test of non-inferiority for paired binary data: H0 p(after) - p(before) <= -margin, from
    `losses` (before yes, after no), `gains` (before no, after yes) among `n` independent pairs; the variance at the
    restricted maximum-likelihood estimate under H0; one-sided normal p. Pairs are assumed independent."""
    if n < 1:
        return None
    b, c, m = losses, gains, margin
    lo, hi = m + 1e-12, (1 + m) / 2 - 1e-12  # q = P(loss) under H0; P(gain) = q - m

    def deriv(q: float) -> float:
        return (b / q if b else 0.0) + (c / (q - m) if c else 0.0) - 2 * (n - b - c) / (1 - 2 * q + m)

    if deriv(lo) <= 0:
        q = lo
    else:
        for _ in range(100):
            mid = (lo + hi) / 2
            lo, hi = (mid, hi) if deriv(mid) > 0 else (lo, mid)
        q = (lo + hi) / 2
    var = (q + (q - m) - m * m) / n
    if var <= 0:
        return 0.0 if (c - b) / n > -m else 1.0
    return 1 - statistics.NormalDist().cdf(((c - b) / n + m) / math.sqrt(var))


def cgm_constituent_level(data: Data, cons: Mapping[str, Sequence[tuple[float, float]]], margin: float, *, lower: float
                          ) -> dict[str, Any]:
    """Descriptive constituent-level versions of CG-M (they assume losses independent across a composite's
    constituents, which fails when a composite loses all its constituents at once; liberal then): Gaffke's test on the
    per-constituent differences, Tango's paired score test on found-in-at-least-half-the-calls indicators, and the
    within-composite correlation of the constituents' differences and loss indicators (one-way ICC over composites),
    which says how far the independence assumption is from the data."""
    pairs = [x for cs in cons.values() for x in cs]
    diffs = [fc - fs for fc, fs in pairs]
    if not pairs:
        return {"available": False}
    g = bounded_mean_test(diffs, -margin, lower=lower, upper=1.0, iters=data.p_iters, seed=data.seed)
    losses = sum(1 for fc, fs in pairs if fs >= 0.5 > fc)
    gains = sum(1 for fc, fs in pairs if fc >= 0.5 > fs)
    groups = [[fc - fs for fc, fs in cs] for cs in cons.values() if len(cs) >= 2]
    return {"available": True, "constituents": len(pairs), "mean_difference": statistics.fmean(diffs),
            "p_gaffke_constituents": g["p"], "losses": losses, "gains": gains,
            "p_tango_mcnemar": paired_noninferiority_score_p(losses, gains, len(pairs), margin),
            "within_composite_icc_difference": icc_oneway(groups).get("icc"),
            "within_composite_icc_loss": icc_oneway([[1.0 if d < 0 else 0.0 for d in gr] for gr in groups]).get("icc"),
            "note": "descriptive: valid only if losses are independent across a composite's constituents"}


def est_cgm(data: Data) -> dict[str, Any]:
    """CG-M (SECONDARY family; semantic decomposition of composites, C2-P): per composite, the per-constituent
    fault-site recall of the LM's decomposition (`defects`: the constituent's fault site, a method its reference fix
    touches, is the fault site of a defect of one of the constituent's OWN failure records) minus the SAME
    constituents' fault-site recall as single tasks, averaged over its constituents; composite clusters of DEV (never
    run before the freeze), the panel and the probe-only panel's pairs (`cgm.extra_panels`), pooled (19 + 12 + 19 = 50);
    non-inferiority at the margin, H0: difference <= -margin, by Gaffke's bounded-mean test on the cluster values in
    [-1, 1] (`bounded_mean_test`: valid under structural zeros with rare large drops, where the exact sign-flip,
    reported descriptively, is liberal). 'Materially lower' when the 95% bootstrap interval lies below -margin.
    Measurement-only inputs, bounded locality, replicates pooled. Reported: the strata (DEV, panel, probe-only, depth
    2 and 3, short and long target methods), reach (constituents with an asked record) and Q1's counts, the
    attainable-only sensitivity, the whole-file locality, the constituent-level tests beside the within-composite loss
    correlation (all descriptive), the adjusted Rand index of the defects against the constituent map, per-record
    accuracy, the rule baseline (and CG-M:rule), and the attainable ceiling (the fault site among the options)."""
    c = data.spec.get("cgm") or {}
    m = float(c.get("margin", 0.10))
    lo, hi = (float(x) for x in (c.get("support") or (-1.0, 1.0)))
    rows = [d for d in data.decomp if data.primary_probe(d)]
    tabs = _cgm_tables(data, rows)
    scope = _cgm_scope(data)
    diffs = _cgm_diffs(data, tabs, scope)
    est = "per-constituent fault-site recall: composite - the same constituents as single tasks (LM decomposition; DEV and panel composites)"
    per_cl = cluster_means(data, diffs)
    if len(per_cl) < 2:
        return unavailable("CG-M", f"{len(diffs)} composites with labelled decompositions and labelled constituent singles",
                           estimand=est, margin=m)
    test = bounded_mean_test(list(per_cl.values()), -m, lower=lo, upper=hi, iters=data.p_iters, seed=data.seed)
    sf = sign_flip([v + m for v in per_cl.values()])
    boot = cluster_bootstrap(list(per_cl.items()), lambda xs: fmean(xs), iters=data.iters, seed=data.seed)
    res = {"id": "CG-M", "available": True, "estimand": est, "estimate": statistics.fmean(per_cl.values()),
           "ci95": boot["ci95"], "ci90": boot["ci90"], "p": test["p"], "p_mc_se": test["p_mc_se"], "margin": m,
           "test": f"Gaffke bounded-mean test (values in [{lo:g}, {hi:g}]), one-sided, H0: difference <= -{m:g}",
           "lower_confidence_bound_95": test["lcb95"], "p_sign_flip": sf["p_greater"],
           "p_sign_flip_note": "the exact sign-flip on (difference + margin), descriptive: liberal under structural zeros",
           "n_tasks": len(diffs), "n_clusters": len(per_cl)}
    res["materially_lower"] = bool(res["ci95"] and res["ci95"][1] < -m)
    comps = {t: v for t, v in tabs.items() if scope(v) and LE.is_composite(v["kind"]) and t not in data.excluded_composites}
    sings = {t: v for t, v in tabs.items() if scope(v) and not LE.is_composite(v["kind"])}
    res["absolute"] = {"composite_recall_lm": fmean(v["recall_lm"] for v in comps.values()),
                       "composite_recall_rule": fmean(v["recall_rule"] for v in comps.values()),
                       "single_recall_lm": fmean(v["recall_lm"] for v in sings.values()),
                       "single_recall_rule": fmean(v["recall_rule"] for v in sings.values()),
                       "composite_recall_first_frame_rule": fmean(v["recall_rule_frame"] for v in comps.values() if v["recall_rule_frame"] is not None),
                       "single_recall_first_frame_rule": fmean(v["recall_rule_frame"] for v in sings.values() if v["recall_rule_frame"] is not None),
                       "composite_record_acc_lm": fmean(v["record_acc_lm"] for v in comps.values() if v["record_acc_lm"] is not None),
                       "composite_record_acc_rule": fmean(v["record_acc_rule"] for v in comps.values() if v["record_acc_rule"] is not None),
                       "composite_ari_lm": fmean(v["ari_lm"] for v in comps.values() if v["ari_lm"] is not None),
                       "composite_ari_rule": fmean(v["ari_rule"] for v in comps.values() if v["ari_rule"] is not None),
                       "listed_share": fmean(x for v in comps.values() if v["listed"] for x in v["listed"]),
                       "composites": len(comps), "singles": len(sings)}
    res["reach"] = cgm_reach(comps)
    att = _cgm_diffs(data, tabs, scope, attainable_only=True)
    res["attainable_only"] = {"composites": len(att), "estimate": fmean(cluster_means(data, att).values()),
                              "label": "constituents whose fault site is a candidate option in the composite and as a single (descriptive)"}
    rule_d = _cgm_diffs(data, tabs, scope, "rule")
    res["rule_difference"] = {"estimate": fmean(cluster_means(data, rule_d).values()), "composites": len(rule_d),
                              "label": "the same contrast for the rule baseline (descriptive)"}
    wf = [d for d in data.decomp if d.get("input_source") == (data.spec.get("probe") or {}).get("primary_input", "hidden_log")
          and data.loc_class(d.get("locality")) == "unbounded"]
    wf_d = _cgm_diffs(data, _cgm_tables(data, wf), scope)
    res["whole_file"] = {"composites": len(wf_d), "estimate": fmean(cluster_means(data, wf_d).values()),
                         "label": "the same contrast in the whole-file locality (descriptive)"}
    res["constituent_level"] = cgm_constituent_level(data, _cgm_constituents(data, tabs, scope), m, lower=lo)
    strata = {"DEV": lambda t: tabs[t]["split"] == "DEV",
              "panel": lambda t: tabs[t]["split"] == "PROSPECTIVE" and tabs[t]["panel"] == data.panel,
              "probe_only": lambda t: tabs[t]["split"] == "PROSPECTIVE" and tabs[t]["panel"] != data.panel,
              "depth2": lambda t: (data.info.get(t) or {}).get("depth") == 2, "depth3": lambda t: (data.info.get(t) or {}).get("depth") == 3,
              "short_methods": lambda t: method_length_stratum(data, t).startswith("short"),
              "long_methods": lambda t: method_length_stratum(data, t).startswith("long")}
    res["strata"] = {k: {"composites": sum(1 for t in diffs if f(t)),
                         "estimate": fmean(cluster_means(data, {t: v for t, v in diffs.items() if f(t)}).values())}
                     for k, f in strata.items()}
    res["per_composite"] = {t: _r(v) for t, v in sorted(diffs.items())}
    return res


def cgm_reach(comps: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """H3 (descriptive): over composites, the share of constituents with an asked record (reach, mean over calls) and
    Q1's per-call counts (records in the log, records asked, failures omitted from the output, test classes)."""
    reached = [x for v in comps.values() if v.get("reached") for x in v["reached"]]
    return {"composites": len(comps), "constituents": sum(v["k"] for v in comps.values()),
            "reach": fmean(reached), "constituents_never_reached": sum(1 for x in reached if x == 0.0),
            **{f"{c}_mean": fmean(v[c] for v in comps.values() if v.get(c) is not None) for c in PA.TRIAGE_COUNTS}}


def est_cgm_rule(data: Data) -> dict[str, Any]:
    """CG-M:rule (secondary): over the CG-M composites, the adjusted Rand index of the LM's defects minus that of the
    rule-only defects (the first candidate option; no model), paired by composite; exact sign-flip on cluster means
    (one-sided: the sub-calls group failures better). The recall difference LM - rule is reported."""
    rows = [d for d in data.decomp if data.primary_probe(d)]
    tabs = _cgm_tables(data, rows)
    scope = _cgm_scope(data)
    sel = {t: v for t, v in tabs.items() if scope(v) and LE.is_composite(v["kind"]) and t not in data.excluded_composites}
    ari = {t: v["ari_lm"] - v["ari_rule"] for t, v in sel.items() if v["ari_lm"] is not None and v["ari_rule"] is not None}
    res = cluster_test(data, "CG-M:rule", ari, alternative="greater",
                       estimand="adjusted Rand index of the defects against the constituent map, LM - rule (CG-M composites)")
    rec = {t: v["recall_lm"] - v["recall_rule"] for t, v in sel.items()}
    res["recall_difference"] = {"estimate": fmean(cluster_means(data, rec).values()), "composites": len(rec)}
    res.pop("per_task", None)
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
           "estimand": f"relative gap gamma = 1 - sum p_AB / sum prod(p_constituents): gamma(control) - gamma(treatment, "
                       f"{PROGRAMS_PLUS_HOOKS})",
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


# `h0p` is the seed programs PLUS the C11 hooks (`h0p-nohooks` lists the programs with the hooks off): contrasts with
# `h0` measure both, and say so (M4).
PROGRAMS_PLUS_HOOKS = "programs + hooks"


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
        label = PROGRAMS_PLUS_HOOKS if n == "programs" else n
        row = {"id": f"CAUS-1:{n}", "available": True,
               "estimand": f"factorial {'interaction' if n == 'interaction' else 'main effect of ' + label} (full pass)",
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
                weights: Mapping[str, float] | None = None, gated: Sequence[str] | None = None,
                gate_alpha: float | None = None) -> dict[str, Any]:
    """Serial gatekeeping: stage s is tested with Holm at alpha only when every hypothesis of stage s - 1 holds; a
    hypothesis holds when Holm rejects it AND its declared extra condition holds (LID-1: AUC >= 0.6; LID-3a: beats the
    length-only neighbours). The pre-registered family has two stages: the gate (LID-1 alone, so tested at alpha) and
    the Holm family `PRIMARY_HOLM`.

    Strong FWER control: let s* be the first stage containing a true null. Stages before s* contain only false nulls,
    so no false rejection happens there. A false rejection in a stage after s* needs the gate of s* open, which needs
    every hypothesis of s* rejected, including its true null; so any false rejection implies a false rejection within
    s*, whose Holm procedure has FWER <= alpha. With two stages: if LID-1 is a true null, any false rejection needs
    LID-1 falsely rejected (probability <= alpha); otherwise the Holm family alone controls it. Extra conditions only
    remove rejections. With `weights` (the checkpoint's LID-2 design rule), each stage uses weighted Holm
    (`holm_weighted`), which controls the FWER the same way.

    `gated` (decision 2, 2026-12-20; `staging.lid1_gates`): only these hypotheses of the later stages need the gate;
    None gates every one. A gated hypothesis behind a closed gate is not tested and enters its stage's Holm procedure
    as p = 1 (never rejected, its weight kept); the others are tested whatever the gate gives.

    `gate_alpha` (operator decision 2026-12-20, `staging.gate_alpha`; two stages, one gate): a graphical procedure
    with FWER <= alpha over the gate and the later stage together. The gate is tested at `gate_alpha`; the later stage
    uses weighted Holm on the rest, alpha - gate_alpha (`holm_weighted_levels`); when the gate holds, its level passes
    to the gated hypotheses in equal shares (each gains gate_alpha / their number); when it does not, nothing passes
    on. It is the shortcut of a closed test whose local tests are weighted Bonferroni tests spending at most alpha with
    weights that never fall as hypotheses leave (consonant), so it controls the FWER strongly at alpha; setting gated
    p-values to 1 and the extra conditions only remove rejections."""
    decisions: dict[str, dict[str, Any]] = {}
    out_stages = []
    gate_open = True
    gated_set = None if gated is None else set(gated)
    graph = gate_alpha is not None and len(stages) == 2 and len(stages[0]) == 1
    for i, hyps in enumerate(stages):
        closed = set() if gate_open else (set(hyps) if gated_set is None else set(hyps) & gated_set)
        for h in closed:
            decisions[h] = {"stage": i + 1, "tested": False, "reject": False, "holds": False, "p": (primary.get(h) or {}).get("p"),
                            "p_holm": None, "reason": f"stage {i + 1} not tested: the stage-{i} gate is closed"}
        if closed == set(hyps):
            out_stages.append({"stage": i + 1, "hypotheses": list(hyps), "tested": False, "gate_passed": False})
            gate_open = False
            continue
        ps = {h: None if h in closed else ((primary.get(h) or {}).get("p") if (primary.get(h) or {}).get("available") else None)
              for h in hyps}
        if graph and i == 0:
            hm = holm_weighted_levels(ps, {}, 0.0, {h: float(gate_alpha) for h in hyps}, alpha)
        elif graph:
            share = [h for h in hyps if gated_set is None or h in gated_set]
            bonus = {h: float(gate_alpha) / len(share) for h in share} if gate_open and share else {}
            hm = holm_weighted_levels(ps, weights or {}, alpha - float(gate_alpha), bonus, alpha)
        else:
            hm = holm_weighted(ps, weights, alpha) if weights and len(hyps) > 1 else holm(ps, alpha)
        for h in hyps:
            if h in closed:
                continue
            extra = (primary.get(h) or {}).get("extra_condition", True)
            holds = bool(hm[h]["reject"] and extra)
            decisions[h] = {"stage": i + 1, "tested": True, "reject": bool(hm[h]["reject"]), "holds": holds,
                            "p": hm[h]["p"], "p_holm": hm[h]["p_holm"], "available": hm[h]["available"],
                            "extra_condition": (primary.get(h) or {}).get("extra_condition_text"),
                            **({"level": hm[h]["level"]} if "level" in hm[h] else {})}
        gate_open = not closed and all(decisions[h]["holds"] for h in hyps)
        out_stages.append({"stage": i + 1, "hypotheses": list(hyps), "tested": True, "gate_passed": gate_open,
                           **({"not_tested_gate_closed": sorted(closed)} if closed else {})})
    proc = "LID-1 gate, then Holm" if len(stages) == 2 and len(stages[0]) == 1 else "serial gatekeeping, Holm within stage"
    if gated_set is not None:
        proc += f" (the gate applies to {', '.join(h for h in (stages[-1] if stages else ()) if h in gated_set)} only)"
    if weights:
        proc = proc.replace("Holm", "weighted Holm", 1) + f" (weights {json.dumps(dict(weights), sort_keys=True)})"
    if graph:
        proc += (f"; graphical: LID-1 at {gate_alpha:g}, the Holm family at {alpha - float(gate_alpha):g}, LID-1's "
                 f"{gate_alpha:g} passes to the gated tests in equal shares when it holds")
    return {"alpha": alpha, "procedure": proc, "stages": out_stages, "decisions": decisions,
            "weights": dict(weights) if weights else None, "gated": None if gated_set is None else sorted(gated_set),
            "gate_alpha": gate_alpha if graph else None}


def lid_verdict(primary: Mapping[str, Mapping[str, Any]], gk: Mapping[str, Any],
                coverage: Sequence[Mapping[str, Any]] | None = None, *, hooks_contrast: Mapping[str, Any] | None = None,
                scope: str | None = None, secondary: Mapping[str, Mapping[str, Any]] | None = None,
                holm_secondary: Mapping[str, Mapping[str, Any]] | None = None) -> dict[str, Any]:
    """The pre-registered joint pattern (preregistration §7).

    Condition 1 needs LID-1 AND C1-NI. Condition 2 (probe mode) is LID-2, the intersection-union of the micro and the
    semantic family's non-inferiority tests, AND its level condition (M1: the held-out LM above the rule and
    always-NONE baselines): it holds only as a whole. It fails when either family's held-out accuracy is materially
    lower. A family's own result (non-inferior at nominal alpha, materially lower, inconclusive) is descriptive; one
    family alone is never a confirmatory claim ("partial (descriptive)"). LID-4 counts only with Condition 1. LID-1
    gates only the similarity-based claims (decision 2, 2026-12-20): without it, Condition 2's falsification rows still
    apply and Condition 2, LID-5, CG-1 and CG-M are stated.
    Composition: CG-1 (primary, the outcome level) and CG-M (SECONDARY family, the mechanism level: `secondary` and
    its Holm decisions `holm_secondary`): a compositional generalization claim at the outcome level needs CG-1 and a
    supported verdict; a compositional decomposition claim (secondary evidence) needs CG-M rejected by the secondary
    Holm and no composition falsification of Condition 2. Stated alongside, descriptively: LID coverage in natural use (executor-invoked as the
    headline figure, then combined and hook-invoked; whether the mechanism is active enough to matter is for the
    reader, never a rule), the hooks' own contrast `h0p - h0p-nohooks`, the verdict's scope (`scope`, e.g. "seed
    programs plus hooks" when no stream wrote or edited a program), and, in every verdict output, LID-5's descriptive
    companions (decision 3: the reverse direction whole-file - bounded, the deadline-refusal sensitivity, equal
    deadlines; `lid5_descriptive`) and same change (decision 4: descriptive, never part of Condition 2)."""
    held = {h: bool((gk["decisions"].get(h) or {}).get("holds")) for h in gk["decisions"]}
    for h in PRIMARY_FAMILY:
        held.setdefault(h, False)
    alpha = float(gk.get("alpha", 0.05))
    lid2 = primary.get("LID-2") or {}
    fams = lid2.get("families") or {}
    c2_family = {f: ("materially_lower" if p.get("materially_lower") else
                     ("non-inferior (nominal, descriptive)" if p.get("p") is not None and p["p"] <= alpha else "inconclusive"))
                 for f, p in fams.items()}
    strata_lower = sorted(k for k, v in (lid2.get("materially_lower_strata") or {}).items() if v)
    c2_holds = held["LID-2"]
    lower = [f for f, v in c2_family.items() if v == "materially_lower"]
    nominal = [f for f, v in c2_family.items() if v.startswith("non-inferior")]
    level_fails = bool((gk["decisions"].get("LID-2") or {}).get("reject")) and not (lid2.get("level") or {}).get("holds", True)
    c2 = "holds" if c2_holds else ("fails" if lower else (
        "non-inferior, but the level condition fails (the held-out LM does not beat the baselines)" if level_fails else
        ("partial (descriptive)" if nominal else "inconclusive")))
    gate_holds = held[GATE]
    cond1 = gate_holds and held["C1-NI"]
    transfer_refuted = bool((primary.get("LID-3a") or {}).get("refuted"))
    lid4 = held["LID-4"] and cond1
    cgm = (secondary or {}).get("CG-M") or {}
    cgm_holds = bool(((holm_secondary or {}).get("CG-M") or {}).get("reject"))
    # Decision 2 (2026-12-20): LID-1 gates only the similarity-based tests (C1-NI, LID-3a, LID-4, LID-3b). Without it,
    # Condition 1, transfer and the LID-4/LID-3b claims are not interpreted; Condition 2 (LID-2, its falsification
    # rows included), LID-5, CG-1 and CG-M are stated as usual.
    not_gate = "the similarity-based claims (Condition 1, transfer, LID-4, LID-3b) are not tested: LID-1 does not hold"
    if not gate_holds and lower:
        verdict = (f"falsified: sub-calls are less reliable on new inputs (Condition 2 fails in probe mode: {', '.join(lower)}); "
                   f"{not_gate}")
    elif not gate_holds and strata_lower:
        verdict = (f"falsified for composition: Condition 2 fails on {' and '.join(strata_lower)} although the pooled test "
                   f"does not show it; no compositional LID claim; {not_gate}")
    elif not gate_holds:
        verdict = ("not tested: LID-1 (the similarity measure separates in- from out-of-distribution runs) does not hold, "
                   "so the similarity-based tests (C1-NI, LID-3a, LID-4, LID-3b) are not interpreted; Condition 2: "
                   f"{c2}")
    elif lower:
        verdict = f"falsified: sub-calls are less reliable on new inputs (Condition 2 fails in probe mode: {', '.join(lower)})"
    elif transfer_refuted:
        verdict = "falsified: held-out reward falls below DEV-neighbour reward by more than the margin (no transfer)"
    elif strata_lower:
        verdict = (f"falsified for composition: Condition 2 fails on {' and '.join(strata_lower)} although the pooled test "
                   "does not show it; no compositional LID claim")
    elif cond1 and c2_holds and held["LID-3a"] and lid4 and held["LID-5"]:
        verdict = "supported: both conditions hold, transfer holds, and the harness and locality causally raise the LID measures"
    elif cond1 and c2_holds and held["LID-3a"] and (lid4 or held["LID-5"]):
        verdict = "supported with partial mechanism: conditions and transfer hold; only one of LID-4/LID-5 shows the causal role"
    elif cond1 and c2_holds and held["LID-3a"]:
        verdict = "conditions hold, harness role not shown: Condition 1, Condition 2 and transfer hold; LID-4 and LID-5 do not"
    elif c2_holds and held["LID-3a"]:
        verdict = "partially supported: Condition 2 and transfer hold, Condition 1 is not established"
    elif c2_holds or held["LID-3a"]:
        verdict = "partially supported: only one of Condition 2 (LID-2) and transfer (LID-3a) holds"
    else:
        verdict = "inconclusive"
    notes = []
    if gate_holds and not held["C1-NI"]:
        notes.append("Condition 1 on held-out tasks (C1-NI) is not established")
    notes.append("Condition 2 by family (descriptive): " + ", ".join(f"{f} {v}" for f, v in c2_family.items()))
    notes.append("LID-3b (gap explained by both 1 - similarity and sub-call error): " + (
        ("holds" if held["LID-3b"] else "not shown") if gate_holds else "not tested (LID-1 gate)"))
    if cgm_holds:
        notes.append("CG-M holds (secondary evidence): the semantic decomposition is not materially worse on compositions "
                     "than on their constituents")
    elif cgm.get("materially_lower"):
        notes.append("CG-M materially lower (secondary): the semantic decomposition fails on compositions (no "
                     "compositional decomposition claim)")
    if held["CG-1"]:
        notes.append("CG-1 holds: programs narrow the relative compositionality gap")
    if level_fails:
        notes.append("Condition 2: LID-2 rejected, but the held-out LM does not beat both the rule and the always-NONE "
                     "baselines (level condition): Condition 2 does not hold")
    cov = [c for c in coverage or () if c.get("arm") == "h0p" and str(c.get("split", "")).startswith("PROSPECTIVE")]
    exe = None
    if cov:
        runs = sum(c["runs"] for c in cov)
        share = sum(c["covered_share"] * c["runs"] for c in cov) / runs if runs else None
        hook = sum(c["covered_by_hook_share"] * c["runs"] for c in cov) / runs if runs else None
        exe = sum(c["covered_by_executor_share"] * c["runs"] for c in cov) / runs if runs else None
        notes.append(f"LID coverage in natural use (descriptive, h0p held-out): {_fmt(exe)} of runs pass work through "
                     f"executor-invoked verified sub-calls (combined with hooks {_fmt(share)}; hook-invoked {_fmt(hook)}); "
                     "whether that is enough for the mechanism to matter is for the reader")
    if hooks_contrast and hooks_contrast.get("available"):
        notes.append(f"The hooks' own contribution (descriptive): full pass h0p - h0p-nohooks on held-out tasks "
                     f"{_fmt(hooks_contrast.get('estimate'))} {_fmt(hooks_contrast.get('ci95'))}; LID-4, CG-1 and "
                     f"CAUS-1:programs measure {PROGRAMS_PLUS_HOOKS}")
    if scope:
        notes.append(f"Scope of the verdict: {scope}")
    l5 = primary.get("LID-5") or {}
    rev = ((((l5.get("reverse_direction") or {}).get("by_family") or {}).get("all_checks") or {}).get("heldout|all") or {})
    rsens = l5.get("refusal_sensitivity") or {}
    lid5_desc = {"lid5_holds": held["LID-5"], "reverse_direction_heldout": rev,
                 "reverse_direction_by_family": {f: (v or {}).get("heldout|all")
                                                 for f, v in (((l5.get("reverse_direction") or {}).get("by_family")) or {}).items()},
                 "refused_as_missing": rsens.get("refused_as_missing"), "refused_as_incorrect": rsens.get("refused_as_incorrect"),
                 "units_without_refusals": rsens.get("units_without_refusals"),
                 "deadlines_equal": (l5.get("deadlines") or {}).get("equal"),
                 "label": "beside LID-5 (one-sided, bounded better), descriptive: decision 3"}
    notes.append(f"LID-5 (one-sided: bounded better) {'holds' if held['LID-5'] else 'not shown'}; beside it, descriptive "
                 f"(decision 3): whole-file - bounded on held-out tasks {_fmt(rev.get('estimate'))} {_fmt(rev.get('ci95'))}; "
                 f"bounded - whole-file with deadline-refused sub-calls as missing "
                 f"{_fmt((rsens.get('refused_as_missing') or {}).get('estimate'))} "
                 f"{_fmt((rsens.get('refused_as_missing') or {}).get('ci95'))}; same deadline in both localities: "
                 f"{(l5.get('deadlines') or {}).get('equal')}")
    sc = lid2.get("same_change_descriptive") or {}
    if sc:
        ba = ((sc.get("heldout_minus_dev") or {}).get("balanced_accuracy") or {})
        notes.append(f"Same change (descriptive since decision 4; not part of Condition 2): balanced accuracy DEV "
                     f"{_fmt((sc.get('dev') or {}).get('balanced_accuracy'))}, held-out "
                     f"{_fmt((sc.get('heldout') or {}).get('balanced_accuracy'))}, held-out - DEV {_fmt(ba.get('estimate'))} "
                     f"{_fmt(ba.get('ci95'))}; DEV YES prevalence {_fmt((sc.get('dev') or {}).get('yes_prevalence'))}")
    return {"verdict": verdict, "condition_1": cond1, "condition_2": c2, "condition_2_by_family": c2_family,
            "condition_2_semantic_kinds": lid2.get("semantic_kinds"), "lid5_descriptive": lid5_desc,
            "same_change_descriptive": sc or None,
            "condition_2_strata_lower": strata_lower, "gate": gate_holds, "holds": held, "lid4_counts": lid4,
            "condition_2_level": lid2.get("level"), "coverage_headline_executor": exe, "scope": scope,
            "composition": {"CG-M (secondary)": "holds" if cgm_holds else ("materially_lower" if cgm.get("materially_lower")
                                                                            else "not shown"),
                            "CG-1": "holds" if held["CG-1"] else "not shown"},
            "composition_claims": {
                "outcome_level": bool(held["CG-1"] and verdict.startswith("supported")),
                "mechanism_level_secondary": bool(cgm_holds and not strata_lower and not lower)},
            "notes": notes}


# --------------------------------------------------------------------------------------------------
# Staged Stage B: slices decided at fixed levels (operator decisions 2026-12-20; preregistration §5, §10)
# --------------------------------------------------------------------------------------------------

SLICE_DECIDED, SLICE_CARRIED, SLICE_NOT_RUN = "decided", "carried forward", "not yet run"
SLICE_WAITING, SLICE_GATE_CLOSED = "not yet run (waits for the LID-1 gate)", "not tested (LID-1 gate closed)"


def lid1_gates(spec: Mapping[str, Any]) -> list[str]:
    return list(((spec.get("staging") or {}).get("lid1_gates")) or LID1_GATED)


def required_inputs(spec: Mapping[str, Any], hid: str) -> list[str]:
    return list((((spec.get("staging") or {}).get("test_inputs")) or {}).get(hid) or TEST_INPUTS.get(hid) or ())


def slice_levels(spec: Mapping[str, Any]) -> dict[str, float]:
    """The fixed worst-case level of every confirmatory test (weighted Bonferroni, the first step of the final
    procedure): the gate at `staging.gate_alpha` (alpha when null); a primary Holm test at
    (alpha - gate_alpha) x w / (sum of the Holm weights) (`holm_weights`; under the selected design LID-2 0.0225 and
    every other test 0.00375); a secondary test at alpha / (size of the family), 0.05/11. The final procedure's
    levels are never lower, so it rejects every hypothesis a slice rejected (same p-value)."""
    alpha = float(spec["alpha"])
    ga = gate_alpha(spec)
    hyps = list(spec.get("primary_holm") or PRIMARY_HOLM)
    w = spec.get("holm_weights") or {}
    ws = {h: float(w.get(h, 1.0)) for h in hyps}
    total = sum(ws.values())
    budget = alpha - ga if ga is not None else alpha
    levels = {str(spec.get("gate", GATE)): ga if ga is not None else alpha}
    levels.update({h: budget * ws[h] / total for h in hyps})
    sec = list((spec.get("families") or {}).get("secondary") or SECONDARY_FAMILY)
    levels.update({h: alpha / len(sec) for h in sec})
    return levels


def gate_alpha(spec: Mapping[str, Any]) -> float | None:
    """LID-1's share of alpha (`staging.gate_alpha`); None: the gate is tested at alpha (the earlier design)."""
    v = (spec.get("staging") or {}).get("gate_alpha")
    return None if v is None else float(v)


def inputs_complete(eval_dirs: Sequence[Path], probe_dirs: Sequence[Path], stream_dirs: Sequence[Path],
                    runs: Sequence[Mapping[str, Any]], probe_rows: Sequence[Mapping[str, Any]], spec: Mapping[str, Any]
                    ) -> set[str]:
    """Slice mode: the complete input groups, read from the runners' records (no override). `eval:<arm>`: the selected
    runs hold that arm and every evaluation that contributed them has a `complete` record (`eval.json`); `probe`: the
    selected rows hold the primary input (hidden-test logs) and every probe evaluation that contributed such rows has
    a `complete` record (`probe.json`); `streams`: stream directories given. An unfinished run elsewhere (e.g. the
    realism probe) does not hold back the groups it does not feed."""
    out: set[str] = set()
    done_ev = {rec.get("eval_id") for rec in _records(eval_dirs, "eval.json") if rec.get("status") == "complete"}
    done_pr = {rec.get("eval_id") for rec in _records(probe_dirs, "probe.json") if rec.get("status") == "complete"}
    by_arm: dict[str, set[Any]] = {}
    for r in runs:
        by_arm.setdefault(str(r["arm"]), set()).add(r.get("eval_id"))
    out |= {f"eval:{a}" for a, ids in by_arm.items() if ids <= done_ev}
    primary_input = str((spec.get("probe") or {}).get("primary_input", "hidden_log"))
    ids = {r.get("eval_id") for r in probe_rows if str(r.get("input_source") or "hidden_log") == primary_input}
    if ids and ids <= done_pr:
        out.add("probe")
    if stream_dirs:
        out.add("streams")
    return out


def load_prior_slices(paths: Sequence[Path], *, code_hash: str, confirmatory: bool) -> dict[str, dict[str, Any]]:
    """Tests decided by earlier slice analyses (their `results.json`), carried forward unchanged: a test is decided
    once, in the first slice where its inputs are complete. Confirmatory mode accepts only confirmatory slice results
    of the same (frozen) analysis code; one test decided with two different p-values refuses the analysis."""
    out: dict[str, dict[str, Any]] = {}
    for p in paths:
        res = json.loads(Path(p).read_text(encoding="utf-8"))
        sl = res.get("slice") or {}
        if not sl:
            raise InputRefused(f"{p}: not a slice analysis (no `slice` record)")
        if confirmatory and (res.get("mode") != "confirmatory" or res.get("analysis_code_sha256") != code_hash):
            raise InputRefused(f"{p}: a prior slice must be a confirmatory analysis of the frozen code {code_hash}")
        for h, st in (sl.get("status") or {}).items():
            if st not in (SLICE_DECIDED, SLICE_CARRIED):
                continue
            entry = dict((res.get("primary") or {}).get(h) or (res.get("secondary") or {}).get(h) or {})
            dec = dict((res.get("gatekeeping") or {}).get("decisions", {}).get(h) or (res.get("holm_secondary") or {}).get(h) or {})
            source = entry.pop("carried_forward_from", None) or {"path": str(p), "created": res.get("created"),
                                                                 "slice": sl.get("name")}
            if h in out and out[h]["entry"].get("p") != entry.get("p"):
                raise InputRefused(f"{h} was decided in two slices with different p-values ({p})")
            out.setdefault(h, {"entry": entry, "decision": dec, "source": source})
    return out


def slice_decisions(primary: Mapping[str, Mapping[str, Any]], secondary: Mapping[str, Mapping[str, Any]],
                    spec: Mapping[str, Any], complete: set[str], carried: Mapping[str, Mapping[str, Any]]
                    ) -> tuple[dict[str, Any], dict[str, dict[str, Any]], dict[str, Any]]:
    """Slice mode (decision 3, 2026-12-20): every test whose inputs are complete is decided at its fixed worst-case
    level (`slice_levels`): it holds when p <= level and its extra condition holds; a test behind the LID-1 gate
    (`lid1_gates`) also needs LID-1 to hold (decided in this slice or carried). The others are reported as not yet
    run. Valid whatever later slices run or drop: each decision is a weighted-Bonferroni test of the full family."""
    alpha, levels, gate = float(spec["alpha"]), slice_levels(spec), str(spec.get("gate", GATE))
    gated = set(lid1_gates(spec))
    status: dict[str, str] = {}

    def decide(h: str, r: Mapping[str, Any]) -> dict[str, Any]:
        if h in carried:
            status[h] = SLICE_CARRIED
            return {**carried[h]["decision"], "slice_status": SLICE_CARRIED, "carried_forward_from": carried[h]["source"]}
        if r.get("not_yet_run"):
            status[h] = SLICE_NOT_RUN
            return {"tested": False, "reject": False, "holds": False, "p": None, "p_holm": None, "level": levels.get(h),
                    "slice_status": SLICE_NOT_RUN, "needs": required_inputs(spec, h)}
        if h in gated and h != gate:
            g = decisions.get(gate) or {}
            if g.get("slice_status") not in (SLICE_DECIDED, SLICE_CARRIED):
                status[h] = SLICE_WAITING
                return {"tested": False, "reject": False, "holds": False, "p": r.get("p"), "p_holm": None,
                        "level": levels.get(h), "slice_status": SLICE_WAITING}
            if not g.get("holds"):
                status[h] = SLICE_GATE_CLOSED
                return {"tested": False, "reject": False, "holds": False, "p": r.get("p"), "p_holm": None,
                        "level": levels.get(h), "slice_status": SLICE_GATE_CLOSED}
        status[h] = SLICE_DECIDED
        # decided on the p-value as recorded in results.json (6 decimals), the value later analyses carry forward
        p = round(float(r["p"]), 6) if r.get("available") and r.get("p") is not None and math.isfinite(float(r["p"])) else None
        reject = p is not None and p <= levels[h] + 1e-12
        return {"tested": True, "available": p is not None, "reject": bool(reject),
                "holds": bool(reject and r.get("extra_condition", True)), "p": p, "p_holm": None, "level": levels[h],
                "extra_condition": r.get("extra_condition_text"), "slice_status": SLICE_DECIDED}

    decisions: dict[str, dict[str, Any]] = {}
    for h in (gate, *spec["primary_holm"]):
        decisions[h] = decide(h, primary.get(h) or {})
    holm_s = {h: decide(h, secondary.get(h) or {}) for h in spec["families"]["secondary"]}
    lv = ", ".join(f"{h} {levels[h]:.5g}" for h in (gate, *spec["primary_holm"]))
    gk = {"alpha": alpha, "weights": spec.get("holm_weights") or None, "gated": sorted(gated), "gate_alpha": gate_alpha(spec), "decisions": decisions,
          "procedure": (f"slice: fixed worst-case levels (weighted Bonferroni; {lv}; secondary "
                        f"{alpha / len(spec['families']['secondary']):.5g} each); LID-1 gates {', '.join(sorted(gated))} only"),
          "stages": [{"stage": 1, "hypotheses": [gate], "tested": decisions[gate].get("slice_status") in (SLICE_DECIDED, SLICE_CARRIED),
                      "gate_passed": bool(decisions[gate].get("holds"))},
                     {"stage": 2, "hypotheses": list(spec["primary_holm"]), "tested": True, "gate_passed": False}]}
    info = {"levels": levels, "status": status, "complete_inputs": sorted(complete),
            "rule": ("a test is decided once, in the first slice where its inputs are complete, at its fixed worst-case "
                     "level; later analyses carry it forward; the final analysis (weighted Holm) can add rejections, "
                     "never withdraw one")}
    return gk, holm_s, info


def carry_forward_holds(gk: dict[str, Any], holm_s: dict[str, dict[str, Any]], carried: Mapping[str, Mapping[str, Any]]) -> None:
    """Final analysis: a test that held at its fixed level in a slice keeps holding (weighted Holm on the same p-value
    rejects it anyway; this makes it structural)."""
    for h, c in carried.items():
        d = gk["decisions"].get(h) if h in gk["decisions"] else holm_s.get(h)
        if d is None:
            continue
        d["carried_forward_from"] = c["source"]
        if c["decision"].get("holds") or c["decision"].get("reject"):
            d["held_at_slice_level"] = bool(c["decision"].get("holds"))
            d["reject"] = True
            d["holds"] = bool(d.get("holds") or c["decision"].get("holds"))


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
            pool_manifest: Path | Sequence[Path] | None = None, freeze_path: Path | None = None, exposure_log: Path | None = None,
            bayes: bool = True, runs: Sequence[Mapping[str, Any]] | None = None, probe_dirs: Sequence[Path] = (),
            label_files: Sequence[Path] = (), probe_rows: Sequence[Mapping[str, Any]] | None = None,
            labels: PA.Labels | None = None, omit: Sequence[str] = (), slice_mode: bool = False,
            slice_name: str | None = None, prior_slices: Sequence[Path] = (),
            complete: Iterable[str] | None = None) -> dict[str, Any]:
    """`evoh lid-eval analyze`: every estimator, the primary family (LID-1 gate, then Holm; weighted Holm when the
    spec declares `holm_weights`), Holm on the secondary family, the LID verdict; writes results.json, report.md,
    measures.jsonl, subcalls.jsonl and probe_subcalls.jsonl (all content-free). `runs` / `probe_rows` (normalized rows)
    and `labels` replace the files in tests; `omit` names tests that are not computed (the checkpoint's development
    evidence omits `PROBE_EFFECT_TESTS`, and then reads no probe row). Confirmatory mode needs the frozen hash, the
    declared inputs (the pool manifests among them: `load_pool_manifests`, `check_pool_coverage`) and labels made by
    the frozen code; there is no override. `pool_manifest`: one path or several (pilot mode reads only these).

    Staged Stage B (decisions 2026-12-20): LID-1 gates only `staging.lid1_gates`. `slice_mode` computes only the tests
    whose inputs are complete (`inputs_complete`, from the runners' records; `complete` replaces it in tests), decides
    them at their fixed levels (`slice_decisions`) and reports the others as not yet run; the verdict is deferred to
    the final analysis. `prior_slices` (earlier slices' results.json) carries their decided tests forward unchanged."""
    if omit and confirmatory:
        raise InputRefused("confirmatory analysis computes every pre-registered test; nothing may be omitted")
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
    all_probe = list(probe_rows) if probe_rows is not None else (PA.load_probe_dirs(probe_dirs) if probe_dirs else [])
    if set(omit) & set(PROBE_EFFECT_TESTS):
        all_probe = []  # no probe-mode accuracy, locality or decomposition contrast is computed
    probe_sel, probe_dropped = select_probe_rows(all_probe, confirmatory=confirmatory, spec=spec)
    labels = labels if labels is not None else PA.load_labels(label_files)
    label_info = check_label_custody(labels, confirmatory=confirmatory, frozen=frozen)
    lid = _resolve_lid_inputs(spec, thresholds, selected, confirmatory=confirmatory)
    routing, routing_info = load_routing(spec) if confirmatory else ({}, [])
    excluded = prior_exposed_composites(all_runs, load_exposures(exposure_log), routing) if confirmatory else set()
    pool_paths = [pool_manifest] if isinstance(pool_manifest, (str, Path)) else list(pool_manifest or ())
    pool_rows, pool_info = load_pool_manifests(pool_paths, spec, confirmatory=confirmatory)
    pool_coverage = check_pool_coverage(selected, probe_sel, pool_rows) if confirmatory else None
    measures = LE.measure_runs(selected, k=int(spec["k"]), prefix_k=lid["prefix_k"], seed=int(spec["seed"]),
                               reference_families=spec["reference_families"], equalize_arms=spec["lid_arms"])
    calls = LE.subcall_rows(selected, labels=labels.checks)
    info = task_info([*selected, *probe_sel], pool_rows)
    add_method_lines(info, labels)
    data = Data(spec=spec, rep=lid["rep"], panel="confirmatory" if confirmatory else "pilot", runs=selected,
                measures={m["key"]: m for m in measures}, calls=calls, info=info, cluster=task_clusters(info),
                c1_margin=lid["c1_margin"], excluded_composites=excluded, probe_runs=probe_sel,
                probe=PA.probe_subcall_rows(_common(probe_sel, spec, confirmatory), labels),
                decomp=PA.decomposition_rows(probe_sel, labels))
    skipped = lambda hid: unavailable(hid, "not computed: the Stage A' checkpoint reads variance components only")  # noqa: E731
    if complete is not None and confirmatory and (runs is None or probe_rows is None):
        raise InputRefused("confirmatory analysis refused: the complete inputs are read from the runners' records (no override)")
    carried = load_prior_slices(prior_slices, code_hash=code_hash, confirmatory=confirmatory)
    done = (set(complete) if complete is not None else
            inputs_complete([*eval_dirs, *reference_dirs], probe_dirs, stream_dirs, selected, probe_sel, spec)) if slice_mode else None

    def ready(hid: str) -> bool:
        return hid not in carried and (done is None or set(required_inputs(spec, hid)) <= done)

    def pending(hid: str) -> dict[str, Any]:
        if hid in carried:
            return {**carried[hid]["entry"], "carried_forward_from": carried[hid]["source"]}
        return unavailable(hid, f"not yet run: inputs incomplete (needs {', '.join(required_inputs(spec, hid))})",
                           not_yet_run=True)

    estimators: dict[str, Callable[[], dict[str, Any]]] = {
        "LID-1": lambda: est_lid1(data, measures), "LID-2": lambda: est_lid2(data), "LID-3a": lambda: est_lid3a(data),
        "C1-NI": lambda: est_cond1(data), "LID-4": lambda: est_lid4(data), "LID-5": lambda: est_lid5(data),
        "LID-3b": lambda: est_lid3b(data), "CG-1": lambda: est_cg1(data, bayes=bayes)}
    primary = {h: (skipped(h) if h in omit else (f() if ready(h) else pending(h))) for h, f in estimators.items()}
    secondary: dict[str, dict[str, Any]] = {}
    if any(ready(h) for h in ("RET-1:s1", "RET-1:s2")):
        secondary.update({r["id"]: r for r in est_ret1(data, bayes=bayes)})
    secondary["RET-2"] = est_ret2(data) if ready("RET-2") else pending("RET-2")
    if any(ready(h) for h in ("CAUS-1:tree", "CAUS-1:programs", "CAUS-1:interaction")):
        secondary.update({r["id"]: r for r in est_caus1(data)})
    secondary["CAUS-2"] = (est_caus2(stream_dirs, iters=data.iters, perms=data.perms, seed=data.seed,
                                     scope=str((spec.get("caus2") or {}).get("scope", "improver")))
                           if ready("CAUS-2") else pending("CAUS-2"))
    secondary["C2-E"] = est_c2e(data) if ready("C2-E") else pending("C2-E")
    for h, f in (("C2-PE", est_c2pe), ("CG-M", est_cgm), ("CG-M:rule", est_cgm_rule)):
        secondary[h] = skipped(h) if h in omit else (f(data) if ready(h) else pending(h))
    for h in ("RET-1:s1", "RET-1:s2", "CAUS-1:tree", "CAUS-1:programs", "CAUS-1:interaction"):
        if not ready(h):
            secondary[h] = pending(h)
    fam_s = list(spec["families"]["secondary"])
    if slice_mode:
        gk, holm_s, slice_info = slice_decisions(primary, secondary, spec, done or set(), carried)
        slice_info.update(name=slice_name, prior_slices=[str(p) for p in prior_slices])
    else:
        gk = gatekeeping(primary, float(spec["alpha"]), [(str(spec.get("gate", GATE)),), tuple(spec["primary_holm"])],
                         weights=spec.get("holm_weights") or None, gated=lid1_gates(spec), gate_alpha=gate_alpha(spec))
        holm_s = holm({h: (secondary.get(h) or {}).get("p") if (secondary.get(h) or {}).get("available") else None for h in fam_s},
                      float(spec["alpha"]))
        carry_forward_holds(gk, holm_s, carried)
        slice_info = None
    coverage = PA.coverage_table(data.runs, data.calls, arms=(spec.get("coverage") or {}).get("arms"))
    descriptive = {"PROC-1": est_proc1(data), "ICC": est_icc(data),
                   "oracle_accuracy": LE.oracle_accuracy_table(calls, by=("arm", "invoked_by", "program", "split", "kind", "locality")),
                   "probe_accuracy": LE.oracle_accuracy_table(data.probe, by=("program", "family", "split", "kind", "locality",
                                                                              "input_source")),
                   "check_accuracy": LE.oracle_accuracy_table([dict(c, answered=True, dispatch_known=False, correct_answered=c["correct"])
                                                               for c in LE.check_rows(selected)],
                                                              by=("arm", "program", "check_kind", "split")),
                   "coverage": coverage, "natural_use": natural_use_table(data),
                   "lid_measures": _measure_summary(data, measures), "hooks_contrast": hooks_contrast(data),
                   "infra_by_kind": infra_by_kind(selected, probe_sel),
                   "probe_outcomes": probe_outcomes(data)}
    if not confirmatory:
        descriptive["composition_shift"] = composition_shift(data, measures)
    results = {
        "schema": RESULTS_SCHEMA, "created": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
        "mode": "confirmatory" if confirmatory else "pilot (development evidence; not confirmatory)",
        "analysis_code_sha256": code_hash, "frozen_sha256": frozen, "frozen_match": frozen == code_hash,
        "thresholds": {"path": str(tpath) if tpath else None, "digest": (thresholds or {}).get("digest"),
                       "provisional": (thresholds or {}).get("provisional")},
        "lid_inputs": lid, "primary_representation": lid["rep"], "alpha": float(spec["alpha"]), "labels": label_info,
        "data": {"rows_read": len(all_runs), "rows_used": len(selected), "dropped": dropped,
                 "excluded_not_completed": sum(1 for r in selected if not r.get("completed")),
                 "excluded_no_outcome": sum(1 for r in selected if r.get("completed") and r.get("full") is None),
                 "missing_by_arm": _missing_by_arm(selected), "excluded_composites": sorted(excluded),
                 "runs_by_split_arm": {f"{k[0]}|{k[1]}": v for k, v in sorted(Counter((r["split"], r["arm"]) for r in selected).items())},
                 "subcalls_dispatched": len(calls), "subcalls_determinable": accuracy_of(calls)[1],
                 "probe_rows_read": len(all_probe), "probe_rows_used": len(probe_sel), "probe_dropped": probe_dropped,
                 "probe_status": dict(Counter(str(r.get("status")) for r in probe_sel)),
                 "probe_subcalls_dispatched": len(data.probe), "probe_decompositions": len(data.decomp),
                 "pool_manifests": pool_info, "pool_coverage": pool_coverage, "routing_manifests": routing_info},
        "primary": primary, "gatekeeping": gk, "secondary": secondary, "holm_secondary": holm_s,
        "omitted": sorted(omit), "slice": slice_info,
        "descriptive": descriptive, "not_a_predictor": LE.NOT_A_PREDICTOR,
        "lid_verdict": lid_verdict(primary, gk, coverage, hooks_contrast=descriptive["hooks_contrast"],
                                   scope=spec.get("verdict_scope"), secondary=secondary, holm_secondary=holm_s),
    }
    if slice_info is not None:
        decided = sorted(h for h, s in slice_info["status"].items() if s in (SLICE_DECIDED, SLICE_CARRIED))
        results["lid_verdict"]["verdict"] = (
            "deferred (slice analysis): the LID verdict comes only from the final analysis; this slice decides "
            f"{', '.join(decided) or 'no test'} at fixed worst-case levels, and the other tests are not yet run")
        results["lid_verdict"]["slice"] = True
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "results.json").write_text(json.dumps(_jsonable(results), indent=1, sort_keys=True) + "\n", encoding="utf-8")
    (out / "measures.jsonl").write_text("".join(json.dumps(m, sort_keys=True, default=str) + "\n" for m in measures), encoding="utf-8")
    (out / "subcalls.jsonl").write_text("".join(json.dumps(c, sort_keys=True, default=str) + "\n" for c in calls), encoding="utf-8")
    (out / "probe_subcalls.jsonl").write_text("".join(json.dumps(c, sort_keys=True, default=str) + "\n" for c in data.probe),
                                              encoding="utf-8")
    (out / "report.md").write_text(render_report(results), encoding="utf-8")
    return results


def hooks_contrast(data: Data) -> dict[str, Any]:
    """M4 (descriptive, beside the verdict): full pass `h0p` (programs + hooks) minus `h0p-nohooks` (programs, hooks
    off) on held-out tasks, paired by task, two-sided."""
    hr = [r for r in data.runs if data.heldout(r)]
    res = paired_contrast(data, "hooks", cell_values(hr, _full), "h0p", "h0p-nohooks", {r["task_id"] for r in hr},
                          alternative="two_sided", estimand="full pass h0p - h0p-nohooks (held-out; descriptive)")
    res.pop("per_task", None)
    return res


def infra_by_kind(runs: Sequence[Mapping[str, Any]], probe_rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Infrastructure failures by task kind: evaluation runs (infra_error / (completed + infra_error)) and probe
    units (infra_error / (completed, abstained, infra_error)), the probe units also by locality."""
    out: dict[str, Any] = {}

    def kind(r: Mapping[str, Any]) -> str:
        return "single" if not LE.is_composite(r.get("kind")) else f"composite{LE.composite_depth(r.get('kind'), r.get('constituents') or ())}"

    for name, rows, ok in (("evaluation", runs, ("completed", "infra_error")),
                           ("probe", probe_rows, ("completed", "abstained", "infra_error"))):
        cells: dict[str, list[int]] = {}
        for r in rows:
            if r.get("status") not in ok:
                continue
            for key in (kind(r), *((f"{kind(r)}|{r.get('locality')}",) if name == "probe" else ())):
                c = cells.setdefault(key, [0, 0])
                c[0] += r.get("status") == "infra_error"
                c[1] += 1
        out[name] = {k: {"dispatched": n, "infra_errors": e, "share": e / n} for k, (e, n) in sorted(cells.items())}
    return out


def probe_outcomes(data: Data) -> dict[str, Any]:
    """H1 (descriptive): the probe calls' `program_outcome` (accepted, abstained, oracle_rejected, failed) by side and
    program, on the measurement-only inputs in the bounded locality."""
    out: dict[str, Any] = {}
    for side, sel in (("dev", data.dev_single), ("heldout", lambda x: lid2_heldout(data, x)), ("holdout", lambda x: x["split"] == "HOLDOUT")):
        for r in data.probe_runs:
            if sel(r) and data.primary_probe(r):
                cell = out.setdefault(f"{side}|{r.get('program')}", Counter())
                cell[str(r.get("program_outcome") if r.get("completed") else r.get("status"))] += 1
    return {k: dict(v) for k, v in sorted(out.items())}


def _common(rows: Sequence[Mapping[str, Any]], spec: Mapping[str, Any], confirmatory: bool) -> list[dict[str, Any]]:
    """The probe rows LID-2, LID-5 and LID-3b use: the first `probe.common_replicates` replicates of every unit, the
    declared probe evaluations in their declared order first."""
    order = list((spec.get("inputs") or {}).get("confirmatory_probe_ids") or ()) if confirmatory else []
    return PA.common_replicates(rows, int((spec.get("probe") or {}).get("common_replicates", 2)), order)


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


def _manifest_sha256(doc: Mapping[str, Any]) -> str:
    """The pool sealer's content hash (`records.sha256_json` of the document without its own `manifest_sha256`)."""
    body = {k: v for k, v in doc.items() if k != "manifest_sha256"}
    return hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _manifest_path(p: Any) -> Path:
    q = Path(p)
    return q if q.is_absolute() else PROTOCOL_DIR.parent / q


def load_pool_manifests(paths: Sequence[Path] | None, spec: Mapping[str, Any], *, confirmatory: bool
                        ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The pool manifests' rows (task ids, panels, kinds, constituents, groups; never content) and what was read.

    Confirmatory mode reads EVERY manifest the spec declares (`inputs.pool_manifests`: the confirmatory and pilot
    panels' and the probe-only panel's), and refuses a missing one, one whose content does not match its own
    `manifest_sha256` or whose hash is not the declared one, a row of a panel the declaration does not name, and a
    manifest given on the command line that is not declared. Pilot mode reads the manifests given (`paths`) and
    records whether each matches its hash."""
    declared = [d for d in ((spec.get("inputs") or {}).get("pool_manifests") or ()) if isinstance(d, Mapping)]
    if confirmatory:
        by_path = {_manifest_path(d["path"]).resolve(): d for d in declared}
        for p in paths or ():
            if Path(p).resolve() not in by_path:
                raise InputRefused(f"confirmatory analysis refused: pool manifest {Path(p).name} is not declared in "
                                   "analysis_spec.json (inputs.pool_manifests)")
        todo: list[tuple[Path, Mapping[str, Any] | None]] = [(_manifest_path(d["path"]), d) for d in declared]
    else:
        todo = [(Path(p), None) for p in paths or ()]
    rows: list[dict[str, Any]] = []
    info: list[dict[str, Any]] = []
    for path, decl in todo:
        if not path.is_file():
            if confirmatory:
                raise InputRefused(f"confirmatory analysis refused: the declared pool manifest {path.name} is missing")
            continue
        raw = json.loads(path.read_text(encoding="utf-8"))
        doc_rows = [dict(r) for r in ((raw.get("rows") or raw.get("tasks") or []) if isinstance(raw, Mapping) else raw)
                    if isinstance(r, Mapping)]
        own = raw.get("manifest_sha256") if isinstance(raw, Mapping) else None
        consistent = isinstance(raw, Mapping) and own == _manifest_sha256(raw)
        panels = sorted({str(r.get("panel")) for r in doc_rows})
        if confirmatory and decl is not None:
            if not consistent:
                raise InputRefused(f"confirmatory analysis refused: {path.name}: content does not match its manifest_sha256")
            if own != decl.get("manifest_sha256"):
                raise InputRefused(f"confirmatory analysis refused: {path.name} is not the declared manifest (manifest_sha256 "
                                   f"{str(own)[:16]}, declared {str(decl.get('manifest_sha256'))[:16]})")
            if decl.get("panels") and not set(panels) <= set(decl["panels"]):
                raise InputRefused(f"confirmatory analysis refused: {path.name} holds panels {panels}, declared {decl['panels']}")
        rows += doc_rows
        info.append({"name": path.name, "manifest_sha256": str(own or "")[:16], "rows": len(doc_rows), "panels": panels,
                     "self_consistent": consistent, "declared": decl is not None})
    return rows, info


def check_pool_coverage(runs: Sequence[Mapping[str, Any]], probe_rows: Sequence[Mapping[str, Any]],
                        pool_rows: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """Confirmatory mode: every PROSPECTIVE evaluation and probe row is a task a declared pool manifest lists, under
    the same panel (the probe-only panel's rows need the probe-only manifest); refuses otherwise. Returns the rows per
    panel."""
    listed = {str(r.get("task_id")): r.get("panel") for r in pool_rows}
    counts: Counter[str] = Counter()
    for source, rows in (("evaluation", runs), ("probe", probe_rows)):
        for r in rows:
            if r.get("split") != "PROSPECTIVE":
                continue
            t, panel = str(r.get("task_id")), r.get("panel")
            if t not in listed:
                raise InputRefused(f"confirmatory analysis refused: {source} row of task {t!r} (panel {panel!r}) is in no "
                                   "declared pool manifest")
            if listed[t] != panel:
                raise InputRefused(f"confirmatory analysis refused: {source} row of task {t!r} has panel {panel!r}; its "
                                   f"pool manifest says {listed[t]!r}")
            counts[f"{source}|{panel}"] += 1
    return dict(counts)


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


def _coverage_cells(row: Mapping[str, Any]) -> str:
    """One coverage table row: combined, executor-invoked and hook-invoked side by side."""
    cons = (f"{_fmt(row.get('constituents_covered_share'))} / {_fmt(row.get('constituents_covered_by_executor_share'))} / "
            f"{_fmt(row.get('constituents_covered_by_hook_share'))}" if row.get("constituents") else "n/a")
    return (f"| {row['arm']} | {row['split']} | {row['kind']} | {row['runs']} "
            f"| {row['runs_with_program_calls']} / {row.get('runs_with_executor_calls')} / {row.get('runs_with_hook_calls')} "
            f"| {_fmt(row['covered_share'])} / {_fmt(row['covered_by_executor_share'])} / {_fmt(row['covered_by_hook_share'])} "
            f"| {_fmt(row.get('verified_subcalls_per_run'), 2)} / {_fmt(row['verified_subcalls_executor_per_run'], 2)} / "
            f"{_fmt(row['verified_subcalls_hook_per_run'], 2)} | {cons} |")


def _render_lid5_companions(l5: Mapping[str, Any]) -> list[str]:
    """LID-5's pre-registered descriptive companions (decision 3): the reverse direction per family and stratum, the
    deadline-refusal sensitivity, and whether both localities had the same deadline."""
    rev = (l5.get("reverse_direction") or {}).get("by_family") or {}
    rs = l5.get("refusal_sensitivity") or {}
    if not rev and not rs:
        return []
    lines = ["", "### LID-5 beside the test (descriptive; decision 3: LID-5 stays one-sided, bounded better)", "",
             "Reverse direction, whole-file - bounded probe sub-call accuracy (paired by input unit, cluster means):", "",
             "| family | side and stratum | tasks | clusters | estimate | 95% CI |", "|---|---|---|---|---|---|"]
    for fam, cells in rev.items():
        for k, v in cells.items():
            if v.get("tasks"):
                lines.append(f"| {fam} | {k.replace('|', ', ')} | {v.get('tasks')} | {v.get('clusters')} | {_fmt(v.get('estimate'))} | {_fmt(v.get('ci95'))} |")
    lines += ["", "Deadline refusals (bounded - whole-file, as LID-5; reported, not a test):", "",
              "| variant | tasks | estimate | 95% CI | one-sided p (descriptive) |", "|---|---|---|---|---|"]
    for name in ("refused_as_missing", "refused_as_incorrect", "units_without_refusals"):
        v = rs.get(name) or {}
        lines.append(f"| {name} | {v.get('n_tasks')} | {_fmt(v.get('estimate'))} | {_fmt(v.get('ci95'))} | {_fmt(v.get('p'), 4)} |")
    lines.append("")
    lines.append("- counts (held-out, measurement-only inputs): " + "; ".join(
        f"{loc} {v.get('calls')} calls, {v.get('calls_with_deadline_refusals')} with deadline refusals, "
        f"{v.get('deadline_refused_subcalls')} refused of {v.get('dispatched_subcalls')} dispatched sub-calls, "
        f"{v.get('unanswered_in_refusing_calls')} unanswered in refusing calls" for loc, v in (rs.get("counts") or {}).items()))
    dl = l5.get("deadlines") or {}
    lines.append(f"- same deadline in both localities: {dl.get('equal')} (" + ("; ".join(
        f"{p} bounded {v.get('bounded')} s, whole-file {v.get('unbounded')} s" for p, v in (dl.get("by_program") or {}).items())
        or "no call records `timeout_s`") + ")")
    return lines


def _render_condition2(results: Mapping[str, Any]) -> list[str]:
    """Condition 2 in probe mode (per family), the realism check and CG-M."""
    lines = ["", "## Condition 2 in probe mode (C2-P; measurement-only inputs, bounded locality; semantic = fault site)", "",
             "| family | DEV accuracy (sub-calls) | held-out accuracy (sub-calls) | held-out - DEV | 90% CI | margin | p (NI) | by kind | "
             "rule baseline DEV / held-out | realism: public - hidden |", "|---|---|---|---|---|---|---|---|---|---|"]
    lid2 = results["primary"].get("LID-2") or {}
    lines.insert(2, f"- LID-2 (intersection-union of the families' non-inferiority tests): p {_fmt(lid2.get('p'), 4)}; "
                    f"per family {json.dumps(_jsonable(lid2.get('p_by_family') or {}))} (one family alone is descriptive)")
    lines.insert(3, "")
    for f in LE.CHECK_FAMILIES:
        r = (lid2.get("families") or {}).get(f) or {}
        if not r.get("available"):
            lines.append(f"| {f} | n/a | n/a | n/a | n/a | {_fmt(r.get('margin'))} | n/a | {r.get('reason', '')} | | |")
            continue
        kinds = "; ".join(f"{k} {_fmt(v['accuracy'])} ({v['subcalls']})" for k, v in (r.get("by_kind") or {}).items())
        rb = r.get("rule_baseline") or {}
        rl = r.get("realism") or {}
        lines.append(f"| {f} | {_fmt(r['dev_accuracy'])} ({r['dev_subcalls']}) | {_fmt(r['heldout_accuracy'])} ({r['heldout_subcalls']}) "
                     f"| {_fmt(r['estimate'])} | {_fmt(r.get('ci90'))} | {_fmt(r['margin'])} | {_fmt(r.get('p'), 4)} | {kinds} "
                     f"| {_fmt(rb.get('dev'))} / {_fmt(rb.get('heldout'))} | {_fmt(rl.get('estimate'))} {_fmt(rl.get('ci95'))} |")
    lines.append("")
    for f in LE.CHECK_FAMILIES:
        r = (lid2.get("families") or {}).get(f) or {}
        if not r.get("available"):
            continue
        det, wc, lev = r.get("determinable") or {}, r.get("worst_case") or {}, r.get("level") or {}
        lines.append(f"- {f}: unstandardized {_fmt((r.get('unstandardized') or {}).get('estimate'))}; determinable share DEV "
                     f"{_fmt((det.get('dev') or {}).get('share'))} / held-out {_fmt((det.get('heldout') or {}).get('share'))}"
                     f"{' (FLAG: differs by more than 5 points)' if det.get('flag') else ''}; worst case (held-out "
                     f"undeterminable as incorrect) {_fmt(wc.get('estimate'))}; composites vs their own constituents "
                     f"{_fmt(((r.get('strata') or {}).get('composites') or {}).get('estimate'))}; level condition: "
                     + ("; ".join(f"LM - {b} {_fmt(v.get('estimate'))} (p {_fmt(v.get('p'), 4)})"
                                  for b, v in (lev.get("baselines") or {}).items()) + f" -> holds {lev.get('holds')}"
                        if lev.get("applicable") else "not applicable (" + str(lev.get("reason")) + ")"))
        if f == "semantic":
            mg = r.get("margin_vs_dev_gain") or {}
            lines.append(f"- semantic: DEV LM - rule {_fmt(mg.get('dev_lm_minus_rule_standardized'))} against the margin "
                         f"{_fmt(mg.get('margin'))}; kinds {r.get('semantic_kinds')}; fault-site profile by split: "
                         + "; ".join(f"{side} ceiling {_fmt(v.get('attainable_ceiling'))}, listed {_fmt(v.get('listed_rate'))}, "
                                     f"always-NONE {_fmt(v.get('always_none_accuracy'))}, LM NONE rate {_fmt(v.get('lm_none_rate'))}, "
                                     f"rule {_fmt(v.get('rule_accuracy'))}, LM - rule {_fmt(v.get('lm_minus_rule'))}"
                                     for side, v in (r.get("fault_site_profile") or {}).items() if v.get("subcalls")))
        ml = (r.get("method_length") or {}).get("strata") or {}
        if ml:
            lines.append(f"- {f}: held-out minus DEV by target method length (descriptive): " + "; ".join(
                f"{k} {_fmt(v.get('estimate'))} {_fmt(v.get('ci90'))} ({v.get('heldout_tasks')} tasks)" for k, v in ml.items()))
        if r.get("holdout_same_generator"):
            lines.append(f"- {f}: {r['holdout_same_generator']['label']}: {_fmt(r['holdout_same_generator'].get('estimate'))} "
                         f"{_fmt(r['holdout_same_generator'].get('ci90'))}")
    sc = lid2.get("same_change_descriptive") or {}
    if sc:
        hd = sc.get("heldout_minus_dev") or {}
        sr = sc.get("superseded_prevalence_rule") or {}
        lines.append("- same change (`locate_same_change`; descriptive since decision 4, not part of Condition 2): " + "; ".join(
            f"{side} {v.get('labelled')} labelled, accuracy {_fmt(v.get('accuracy'))}, balanced {_fmt(v.get('balanced_accuracy'))} "
            f"(TPR {_fmt(v.get('tpr'))}, TNR {_fmt(v.get('tnr'))}), YES prevalence {_fmt(v.get('yes_prevalence'))}, rule "
            f"balanced {_fmt(v.get('rule_balanced_accuracy'))}"
            for side, v in ((k, sc.get(k) or {}) for k in ("dev", "heldout", "holdout")) if v.get("labelled"))
            + f"; held-out - DEV balanced accuracy {_fmt((hd.get('balanced_accuracy') or {}).get('estimate'))} "
              f"{_fmt((hd.get('balanced_accuracy') or {}).get('ci95'))}, accuracy {_fmt((hd.get('accuracy') or {}).get('estimate'))} "
              f"{_fmt((hd.get('accuracy') or {}).get('ci95'))}; superseded prevalence rule (not applied): DEV YES "
              f"{sr.get('dev_yes')} of {sr.get('dev_labelled')} ({_fmt(sr.get('prevalence'))}, former floor {_fmt(sr.get('former_floor'), 2)})")
    l5 = results["primary"].get("LID-5") or {}
    if l5.get("available"):
        lines.append(f"- LID-5 units: {l5.get('superset_filter')} ({json.dumps(l5.get('units_by_superset') or {}, sort_keys=True)}); "
                     f"every unit {_fmt((l5.get('every_unit') or {}).get('estimate'))}; answered only "
                     f"{_fmt((l5.get('answered_only') or {}).get('estimate'))}; rates by locality "
                     + "; ".join(f"{k} answer {_fmt(v.get('answer_rate'))}, refused {_fmt(v.get('refusal_rate'))} (deadline "
                                 f"{_fmt(v.get('deadline_refusal_rate'))}), infrastructure {_fmt(v.get('infra_share'))}"
                                 for k, v in (l5.get("rates_by_locality") or {}).items() if v.get("calls")))
    lines += _render_lid5_companions(l5)
    g = results["secondary"].get("CG-M") or {}
    ab = g.get("absolute") or {}
    rc = g.get("reach") or {}
    cl = g.get("constituent_level") or {}
    lines += ["", "## CG-M (secondary family): semantic decomposition of composites", "",
              f"- estimand: {g.get('estimand') or g.get('reason')}; estimate {_fmt(g.get('estimate'))} {_fmt(g.get('ci95'))} "
              f"(margin {_fmt(g.get('margin'))}; materially lower: {g.get('materially_lower')}); test: {g.get('test')}, p "
              f"{_fmt(g.get('p'), 4)}, 95% lower bound {_fmt(g.get('lower_confidence_bound_95'))}; exact sign-flip p (descriptive) "
              f"{_fmt(g.get('p_sign_flip'), 4)}",
              f"- reach: {_fmt(rc.get('reach'))} of constituents have an asked record ({rc.get('constituents_never_reached')} never); "
              f"records in the log / asked / omitted per call {_fmt(rc.get('records_total_mean'), 2)} / "
              f"{_fmt(rc.get('records_asked_mean'), 2)} / {_fmt(rc.get('omitted_failures_mean'), 2)}; attainable only "
              f"{_fmt((g.get('attainable_only') or {}).get('estimate'))}; whole-file locality {_fmt((g.get('whole_file') or {}).get('estimate'))}",
              f"- strata: " + "; ".join(f"{k} {_fmt(v.get('estimate'))} ({v.get('composites')})" for k, v in (g.get("strata") or {}).items()),
              f"- constituent level (descriptive; assumes independent losses within a composite): {cl.get('constituents')} "
              f"constituents, Gaffke p {_fmt(cl.get('p_gaffke_constituents'), 4)}, McNemar-type (Tango) p "
              f"{_fmt(cl.get('p_tango_mcnemar'), 4)} ({cl.get('losses')} losses, {cl.get('gains')} gains); within-composite "
              f"correlation of the differences {_fmt(cl.get('within_composite_icc_difference'))}, of the losses "
              f"{_fmt(cl.get('within_composite_icc_loss'))}",
              f"- recall LM / rule: composites {_fmt(ab.get('composite_recall_lm'))} / {_fmt(ab.get('composite_recall_rule'))}, "
              f"singles {_fmt(ab.get('single_recall_lm'))} / {_fmt(ab.get('single_recall_rule'))}; fault site listed "
              f"{_fmt(ab.get('listed_share'))}",
              f"- adjusted Rand index LM / rule (composites): {_fmt(ab.get('composite_ari_lm'))} / {_fmt(ab.get('composite_ari_rule'))}; "
              f"record accuracy LM / rule: {_fmt(ab.get('composite_record_acc_lm'))} / {_fmt(ab.get('composite_record_acc_rule'))}"]
    return lines


def _slice_decision_text(d: Mapping[str, Any], dec: str) -> str:
    st = d.get("slice_status")
    if st in (SLICE_DECIDED, SLICE_CARRIED):
        return f"{dec} at fixed level {_fmt(d.get('level'), 5)}" + (" (carried forward)" if st == SLICE_CARRIED else "")
    if st:
        return st
    if d.get("carried_forward_from"):
        return f"{dec} (p carried forward from a slice)"
    return dec


def render_report(results: Mapping[str, Any]) -> str:
    """`report.md`: the primary family (LID-1 gate, then Holm), the secondary family with Holm, the LID verdict,
    Condition 2 in probe mode, CG-M, LID coverage and the other descriptive tables."""
    lines = [f"# evoh-b LID evaluation: {results['mode']}", "",
             f"- analysis code SHA-256: `{results['analysis_code_sha256']}` (frozen: `{results.get('frozen_sha256')}`, "
             f"match: {results.get('frozen_match')})",
             f"- thresholds: `{(results.get('thresholds') or {}).get('path')}` digest `{(results.get('thresholds') or {}).get('digest')}`"
             f" (provisional: {(results.get('thresholds') or {}).get('provisional')})",
             f"- LID inputs: {json.dumps(results['lid_inputs'], sort_keys=True)}; alpha {results['alpha']}",
             f"- data: {json.dumps(_jsonable(results['data']), sort_keys=True)}", "",
             f"**LID verdict:** {results['lid_verdict']['verdict']}", ""]
    sl = results.get("slice")
    if sl:
        lines += [f"**Slice analysis** {sl.get('name') or ''}: {sl.get('rule')}.",
                  f"- complete inputs: {', '.join(sl.get('complete_inputs') or ()) or 'none'}",
                  f"- prior slices: {', '.join(sl.get('prior_slices') or ()) or 'none'}",
                  "- status: " + "; ".join(f"{h} {s}" for h, s in (sl.get("status") or {}).items()), ""]
    if (results["data"].get("missing_by_arm") or {}).get("differential_flag"):
        lines += ["**Missing outcomes differ between arms by more than 5 points**: contrasts may be biased by missingness.", ""]
    lines += [f"- {n}" for n in results["lid_verdict"].get("notes") or ()]
    lines += ["", f"## Primary family ({results['gatekeeping'].get('procedure')}, alpha {results['alpha']})", "",
              "| step | ID | estimand | estimate | 95% CI | test | p (MC SE) | p (Holm) | decision |", "|---|---|---|---|---|---|---|---|---|"]
    gk = results["gatekeeping"]["decisions"]
    for stage in results["gatekeeping"]["stages"]:
        for hid in stage["hypotheses"]:
            r, d = results["primary"].get(hid) or {}, gk.get(hid) or {}
            dec = ("holds" if d.get("holds") else ("rejected, extra condition fails" if d.get("reject") else
                   ("not computable" if d.get("tested") and not d.get("available") else ("not tested (gate closed)" if not d.get("tested") else "not rejected"))))
            dec = _slice_decision_text(d, dec)
            step = "gate" if stage["stage"] == 1 and len(results["gatekeeping"]["stages"]) == 2 else (
                "Holm" if len(results["gatekeeping"]["stages"]) == 2 else str(stage["stage"]))
            lines.append(f"| {step} | {hid} | {r.get('estimand') or r.get('reason') or ''} | {_est_text(r)} | "
                         f"{_fmt(r.get('ci95') or r.get('ci90'))} | {r.get('test') or ''} | {_fmt(r.get('p'), 4)} ({_fmt(r.get('p_mc_se'), 4)}) "
                         f"| {_fmt(d.get('p_holm'), 4)} | {dec} |")
    lines += ["", "## Secondary family (Holm)", "", "| ID | estimand | estimate | 95% CI | test | p | p (Holm) | decision |",
              "|---|---|---|---|---|---|---|---|"]
    for hid in [h for h in SECONDARY_FAMILY if h in results["holm_secondary"]] + [h for h in results["holm_secondary"] if h not in SECONDARY_FAMILY]:
        h, r = results["holm_secondary"][hid], results["secondary"].get(hid) or {}
        dec = "reject H0" if h.get("reject") else ("not computable" if not h.get("available") else "not rejected")
        dec = _slice_decision_text(h, dec)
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
    lines += _render_condition2(results)
    lines += ["", "## LID measures by arm, split and kind (primary representation)", "",
              "| arm | split | kind | runs | pre-edit calls | sim (a1) | neighbour reward (a2) | combined sim (a3) | token-length control | determinable sub-calls | accuracy (correct/dispatched) |",
              "|---|---|---|---|---|---|---|---|---|---|---|"]
    for row in results["descriptive"]["lid_measures"]:
        lines.append(f"| {row['arm']} | {row['split']} | {row['kind']} | {row['runs']} | {_fmt(row['pre_edit_calls'], 1)} "
                     f"| {_fmt(row['sim_knn_success'])} | {_fmt(row['neighbor_reward'])} | {_fmt(row['sim_combined'])} "
                     f"| {_fmt(row['len_tokens_knn_success'])} | {row['checked_subcalls']} | {_fmt(row['oracle_accuracy'])} |")
    lines += ["", "## Sub-call accuracy (per dispatched sub-call)", "",
              "| arm | invoked by | program | split | kind | locality | dispatched | answer rate | accuracy | answered-only | tasks |",
              "|---|---|---|---|---|---|---|---|---|---|---|"]
    for row in results["descriptive"]["oracle_accuracy"]:
        lines.append(f"| {row['arm']} | {row.get('invoked_by')} | {row['program']} | {row['split']} | {row['kind']} | {row['locality']} | {row['subcalls']} "
                     f"| {_fmt(row['answer_rate'])} | {_fmt(row['accuracy'])} | {_fmt(row['accuracy_answered'])} | {row['tasks']} |")
    icc = results["descriptive"]["ICC"]
    lines += ["", "## ICC and variance components", ""]
    for arm, v in icc["per_arm"].items():
        lines.append(f"- {arm}: " + "; ".join(f"{k} ICC {_fmt(x.get('icc'))} ({x.get('groups')} tasks)" for k, x in v.items()))
    for k, v in icc["variance_components"].items():
        lines.append(f"- variance components ({k}): " + (json.dumps({a: _r(b) for a, b in (v.get('shares') or {}).items()})
                                                         if v.get("available") else str(v.get("reason"))))
    lines += ["", "## LID coverage in natural use (descriptive; no floor)", "",
              "| arm | split | kind | runs | runs with calls (all / executor / hooks) | covered (all / executor / hooks) | "
              "verified sub-calls per run (all / executor / hooks) | constituents covered (all / executor / hooks) |",
              "|---|---|---|---|---|---|---|---|"]
    for row in results["descriptive"].get("coverage") or ():
        lines.append(_coverage_cells(row))
    lines += ["", "## Natural use (C2-E, descriptive by invoker)", "",
              "| arm | invoked by | program calls | accepted | sub-calls dispatched | answered | accuracy (micro and fault site) "
              "| micro | fault site | same change (descriptive) |",
              "|---|---|---|---|---|---|---|---|---|---|"]
    for row in results["descriptive"].get("natural_use") or ():
        lines.append(f"| {row['arm']} | {row['invoked_by']} | {row['program_calls']} | {_fmt(row['accepted_share'])} "
                     f"| {row['subcalls_dispatched']} | {row['answered']} | {_fmt(row['accuracy'])} | {_fmt(row['accuracy_micro'])} "
                     f"| {_fmt(row['accuracy_semantic'])} | {_fmt(row.get('accuracy_same_change'))} |")
    hc = results["descriptive"].get("hooks_contrast") or {}
    lines += ["", "## Descriptive", "",
              f"- hooks (h0p - h0p-nohooks, full pass, held-out): {_fmt(hc.get('estimate'))} {_fmt(hc.get('ci95'))}"
              + ("" if hc.get("available") else f" ({hc.get('reason')})"),
              f"- infrastructure failures by task kind: {json.dumps(_jsonable(results['descriptive'].get('infra_by_kind') or {}), sort_keys=True)}",
              f"- probe program outcomes by side and program: {json.dumps(results['descriptive'].get('probe_outcomes') or {}, sort_keys=True)}"]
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
    # The labeller's Java declaration finder (`lid_label.java_members`).
    (P, ("java_method_declarations", "JavaMethodDecl", "_mask_java", "_mask_annotation_args", "_match_close",
         "_strip_generics", "site_identity", "_decl_param_types", "_simple_type")),
)
DEPENDENCY_CONSTANTS = ((P, ("_JAVA_KEYWORDS", "_JAVA_MODIFIERS")),)
HASHED_FILES = ("lid_eval.py", "lid_eval_analysis.py", "lid_eval_cli.py", "lid_label.py", "lid_probe_analysis.py",
                "lesson_randomization.py")


def analysis_code_manifest(*, spec_path: Path | None = SPEC_PATH, thresholds_path: Path | None = LE.THRESHOLDS_PATH,
                           ) -> list[tuple[str, str]]:
    """(name, SHA-256) of every hashed input: the analysis modules (estimators, probe-mode rows, the semantic
    labeller), the CLI, P5's estimator module (CAUS-2), the frozen spec and thresholds files, and the source of the
    functions (and constants) used from `core.gate`, `core.lid_telemetry` (plus simlib's token pattern) and
    `core.programs` (the labeller's Java declaration finder)."""
    items = []
    for name in HASHED_FILES:
        p = CORE_DIR / name
        items.append((f"core/{name}", hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else "<missing>"))
    for label, p in (("protocol/analysis_spec.json", spec_path), ("protocol/lid_thresholds.json", thresholds_path)):
        items.append((label, hashlib.sha256(Path(p).read_bytes()).hexdigest() if p and Path(p).is_file() else "<missing>"))
    for mod, names in DEPENDENCIES:
        for n in names:
            items.append((f"{mod.__name__}.{n}", hashlib.sha256(inspect.getsource(getattr(mod, n)).encode()).hexdigest()))
    for mod, names in DEPENDENCY_CONSTANTS:
        for n in names:
            items.append((f"{mod.__name__}.{n}", hashlib.sha256(repr(sorted(getattr(mod, n))).encode()).hexdigest()))
    items.append(("core.lid_telemetry._TOK_RE", hashlib.sha256(LT._TOK_RE.pattern.encode()).hexdigest()))
    return items


def analysis_code_sha256(*, spec_path: Path | None = SPEC_PATH, thresholds_path: Path | None = LE.THRESHOLDS_PATH) -> str:
    """SHA-256 over `analysis_code_manifest` (recorded in the pre-registration before the confirmatory panel opens)."""
    body = "".join(f"{n}\0{h}\n" for n, h in analysis_code_manifest(spec_path=spec_path, thresholds_path=thresholds_path))
    return hashlib.sha256(body.encode()).hexdigest()


def freeze_checks(spec_path: Path = SPEC_PATH, thresholds_path: Path = LE.THRESHOLDS_PATH) -> dict[str, Any]:
    """What the freeze needs (preregistration §11; the Stage B runbook, step 1): the declared inputs, final (not
    provisional) thresholds, and the staged-Stage-B keys."""
    spec = load_spec(spec_path)
    inputs = spec.get("inputs") or {}
    th = json.loads(Path(thresholds_path).read_text(encoding="utf-8")) if Path(thresholds_path).is_file() else {}
    checks = {"confirmatory_eval_ids": bool(inputs.get("confirmatory_eval_ids")),
              "confirmatory_probe_ids": bool(inputs.get("confirmatory_probe_ids")),
              "dev_reference_tasks": len(inputs.get("dev_reference_tasks") or ()),
              "pool_manifests": len(inputs.get("pool_manifests") or ()),
              "thresholds_final": th.get("provisional") is False and bool(th.get("prefix_k")),
              "thresholds_digest": th.get("digest"), "holm_weights": spec.get("holm_weights"),
              "lid2_extra_heldout_panels": (spec.get("lid2") or {}).get("extra_heldout_panels"),
              "verdict_scope": spec.get("verdict_scope"), "lid1_gates": lid1_gates(spec), "gate_alpha": gate_alpha(spec),
              "slice_levels": {h: _r(v, 6) for h, v in slice_levels(spec).items()}}
    checks["ok"] = bool(checks["confirmatory_eval_ids"] and checks["confirmatory_probe_ids"] and checks["dev_reference_tasks"]
                        and checks["pool_manifests"] and checks["thresholds_final"])
    return checks


def write_freeze(path: Path = FREEZE_PATH, *, spec_path: Path = SPEC_PATH, thresholds_path: Path = LE.THRESHOLDS_PATH,
                 note: str = "", dry_run: bool = False) -> dict[str, Any]:
    """Record the analysis-code hash once, when the code is frozen; an existing freeze record is never overwritten
    (a post-freeze change is a deviation with its own record). `dry_run` builds the record and the checks of
    `freeze_checks` without writing anything."""
    p = Path(path)
    if p.exists():
        raise FileExistsError(f"{p} exists: a freeze record is written once (record a deviation instead)")
    payload = {"schema": FREEZE_SCHEMA, "created": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
               "analysis_code_sha256": analysis_code_sha256(spec_path=spec_path, thresholds_path=thresholds_path),
               "manifest": dict(analysis_code_manifest(spec_path=spec_path, thresholds_path=thresholds_path)),
               "excluded_cg_roles": sorted(set(EXCLUDED_CG_ROLES) | set(load_spec(spec_path).get("excluded_cg_roles") or ())),
               "note": note}
    if dry_run:
        return {**payload, "dry_run": True, "would_write": str(p),
                "checks": freeze_checks(spec_path=spec_path, thresholds_path=thresholds_path)}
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


# What a probe row must never hold (lid_probe P6: content stays in the private record).
FORBIDDEN_PROBE_KEYS = frozenset({"item", "model_answer", "answer", "ground_truth", "label", "rule_answer", "test_id", "target",
                                  "candidate", "input_digest", "options", "listed_frames", "prompt", "reply", "output",
                                  "result", "logs", "log_text", "input", "message", "subcalls"})


def _records(dirs: Sequence[Path], name: str) -> list[dict[str, Any]]:
    return [json.loads((Path(d) / name).read_text(encoding="utf-8")) for d in dirs if (Path(d) / name).is_file()]


def _protected_row(r: Mapping[str, Any]) -> bool:
    from . import lid_label as LL

    return r.get("purpose") == "confirmatory" or LL.protection(r) is not None


def runner_properties(eval_dirs: Sequence[Path], probe_dirs: Sequence[Path], runs: Sequence[Mapping[str, Any]],
                      probe_rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Criterion 1 (what the records can show; E1-E6 and the probe runner's P1-P6 are test-backed in
    tests/test_frozen_eval.py and tests/test_lid_probe.py): evaluation and probe records complete, state versions
    verified byte-identical, no protected or confirmatory rows before the freeze, no learning-eligible rows, probe rows
    content-free, private records outside every git work tree (or in a persistent private directory)."""
    from . import lid_label as LL
    from .frozen_eval import persistent_private_dir_ok

    ev, pr = _records(eval_dirs, "eval.json"), _records(probe_dirs, "probe.json")
    records = ev + pr
    states_ok = all(all((v or {}).get("verified") is not False for v in (rec.get("state_versions") or {}).values())
                    for rec in records)
    leaked = sum(1 for r in probe_rows if (set(r) - {"checks", "subcall_checks"}) & FORBIDDEN_PROBE_KEYS
                 or any(set(c) & FORBIDDEN_PROBE_KEYS for c in r.get("checks") or ()))
    parents = sorted({str(Path(str(r["private_record"])).parent) for r in probe_rows if r.get("private_record")})
    in_git = [p for p in parents
              if LL.git_work_tree(Path(p)) is not None and not persistent_private_dir_ok(Path(p))[0]]
    out = {"evaluation_records": len(ev), "probe_records": len(pr),
           "all_complete": all(rec.get("status") == "complete" for rec in records) if records else None,
           "state_versions_verified": states_ok, "learning_eligible_rows": sum(1 for r in runs if r.get("learning_eligible")),
           "protected_rows": sum(1 for r in [*runs, *probe_rows] if _protected_row(r)),
           "probe_rows_with_content": leaked, "private_record_dirs_in_git": len(in_git),
           "probe_status": dict(Counter(str(r.get("status")) for r in probe_rows))}
    out["holds"] = bool(records and out["all_complete"] and states_ok and not out["learning_eligible_rows"]
                        and not out["protected_rows"] and not leaked and not in_git)
    return out


def icc_upper_bound(groups: Sequence[Sequence[float]], *, q: float = 0.8, iters: int = 1000, seed: int = LE.DEFAULT_SEED
                    ) -> float | None:
    """The one-sided upper `q` confidence bound of the one-way task ICC: the q-quantile of its task-bootstrap
    distribution (tasks resampled with replacement; percentile bootstrap)."""
    gs = [list(g) for g in groups if g]
    if len(gs) < 2:
        return None
    rng = random.Random(f"{seed}|icc|{len(gs)}")
    draws = []
    for _ in range(iters):
        v = icc_oneway([gs[rng.randrange(len(gs))] for _ in gs]).get("icc")
        if v is not None:
            draws.append(v)
    return quantile(sorted(draws), q) if draws else None


def _variance_components(groups: Sequence[Sequence[float]], *, q: float = 0.8, iters: int = 1000,
                         seed: int = LE.DEFAULT_SEED) -> dict[str, Any]:
    icc = icc_oneway(groups)
    return {"tasks": len(groups), "determinable_subcalls": sum(len(g) for g in groups), "icc": icc.get("icc"),
            "icc_upper": icc_upper_bound(groups, q=q, iters=iters, seed=seed), "icc_upper_quantile": q,
            "var_between": icc.get("var_between"), "var_within": icc.get("var_within")}


def probe_design(probe_rows: Sequence[Mapping[str, Any]], labels: PA.Labels | None, spec: Mapping[str, Any]) -> dict[str, Any]:
    """Count and variance parameters of probe mode for the LID-2 power, per check family, on the rows LID-2 uses (the
    first common replicates; measurement-only inputs, bounded locality):

    - DEV single faults: per-sub-call accuracy, the task ICC with its variance components, sub-calls per task and
      replicate;
    - pilot-panel single faults, the held-out stand-in: the task ICC with its variance components and the sub-calls per
      task and replicate ONLY (no held-out accuracy, no contrast is computed or reported);
    - composites (pilot): only the COUNT of sub-calls per task and replicate relative to the pilot singles;
    - each ICC's upper confidence bound (`checkpoint.icc_bound_quantile`, task bootstrap), which the power uses;
    - per family and side the determinable share of the family's dispatched sub-calls (counts, M5); the semantic
      family is the declared kinds (`lid2.semantic_kinds`: the fault-site question since decision 4);
    - same change's YES prevalence among the DEV singles' labelled same-change sub-calls (counts only; the prevalence
      rule it fed was superseded by decision 4 and is never applied)."""
    cp = spec.get("checkpoint") or {}
    q, b_iters = float(cp.get("icc_bound_quantile", 0.8)), int(cp.get("icc_bootstrap_iters", 1000))
    seed = int(spec.get("seed", LE.DEFAULT_SEED))
    k = int((spec.get("probe") or {}).get("common_replicates", 2))
    rows_all = PA.common_replicates([r for r in probe_rows if r.get("completed")], k)
    probe = PA.probe_subcall_rows(rows_all, labels)
    d = Data(spec=spec, rep="", panel="pilot", runs=[], measures={}, calls=[])
    reps: dict[str, set[int]] = {}
    for r in rows_all:
        if d.primary_probe(r):
            reps.setdefault(r["task_id"], set()).add(int(r.get("replicate") or 0))
    pilot_single = lambda x: d.heldout(x) and not LE.is_composite(x.get("kind"))  # noqa: E731
    out: dict[str, Any] = {}
    for fam in LE.CHECK_FAMILIES:
        value = _lid2_value(spec, fam)
        attributed = _family_attributed(spec, fam)
        det_share = {}
        for side, sel in (("dev", d.dev_single), ("pilot", d.heldout)):
            xs = [x for x in probe if d.primary_probe(x) and sel(x) and attributed(x)]
            n_det = sum(1 for x in xs if value(x) is not None)
            det_share[side] = {"dispatched": len(xs), "determinable": n_det, "share": n_det / len(xs) if xs else None}
        rows = [x for x in probe if d.primary_probe(x) and value(x) is not None]
        dev_by: dict[str, list[float]] = {}
        pilot_by: dict[str, list[float]] = {}
        count: Counter[str] = Counter()
        for x in rows:
            count[x["task_id"]] += 1
            if d.dev_single(x):
                dev_by.setdefault(x["task_id"], []).append(1.0 if value(x) else 0.0)
            elif pilot_single(x):
                pilot_by.setdefault(x["task_id"], []).append(1.0 if value(x) else 0.0)
        per_rep = {t: n / max(1, len(reps.get(t) or {0})) for t, n in count.items()}
        base_dev = fmean(per_rep[t] for t in dev_by)
        base_pilot = fmean(per_rep[t] for t in pilot_by)
        mult: dict[str, float] = {}
        for depth in (2, 3):
            comp = [per_rep[t] for t in {x["task_id"] for x in rows if LE.is_composite(x.get("kind")) and int(x.get("depth") or 1) == depth}]
            if comp and (base_pilot or base_dev):
                mult[str(depth)] = statistics.fmean(comp) / (base_pilot or base_dev)
        dev_vc = _variance_components(list(dev_by.values()), q=q, iters=b_iters, seed=seed)
        out[fam] = {"dev_tasks": dev_vc["tasks"], "determinable_subcalls": dev_vc["determinable_subcalls"],
                    "accuracy": fmean(v for vs in dev_by.values() for v in vs), "icc": dev_vc["icc"],
                    "icc_upper": dev_vc["icc_upper"], "icc_upper_quantile": q,
                    "var_between": dev_vc["var_between"], "var_within": dev_vc["var_within"],
                    "subcalls_per_task_replicate": base_dev, "composite_multiplier": mult or None,
                    "determinable_share": det_share,
                    "heldout_standin": {**_variance_components(list(pilot_by.values()), q=q, iters=b_iters, seed=seed),
                                        "subcalls_per_task_replicate": base_pilot,
                                        "source": "pilot-panel single faults (variance and counts only)"}}
    sc = [x for x in probe if d.primary_probe(x) and d.dev_single(x) and x.get("semantic_kinds") == ["same_change"]
          and x.get("truth_class") in ("yes", "no")]
    yes = sum(1 for x in sc if x["truth_class"] == "yes")
    prev = yes / len(sc) if sc else None
    out["same_change_prevalence"] = {"dev_labelled": len(sc), "dev_yes": yes, "prevalence": prev,
                                     "former_floor": SUPERSEDED_SAME_CHANGE_FLOOR, "applied": False,
                                     "semantic_kinds": sorted(confirmatory_semantic_kinds(spec)),
                                     "note": "same change is descriptive (decision 4); the prevalence rule is superseded"}
    out["answer_rate"] = (sum(1 for x in probe if x.get("answered")) / len(probe)) if probe else None
    out["unlinked_checks"] = sum(int(r.get("checks_linked") is not None and len(r.get("checks") or ()) - int(r["checks_linked"]))
                                 for r in rows_all)
    return out


CHECKPOINT_LID2_DESIGNS = ("S0", "S1", "S2-40")
# What each design changes in analysis_spec.json. The probe-only panel (`probe_only_panel`: 40 singles generated with
# `--min-lines 3` and no re-attempted targets, and their 19 disjoint pairs; operator decisions 2026-12-18, sealed
# 2026-12-19) is always built after the go and serves CG-M; S2-40 adds it (singles and pairs) to LID-2's held-out side.
LID2_DESIGN_SPEC = {"S0": {}, "S1": {"lid2": {"include_holdout": True}},
                    "S2-40": {"lid2": {"extra_heldout_panels": ["probe_only"]}}}


def lid2_design_rule(rows: Sequence[Mapping[str, Any]], weighted: Mapping[str, Any], alphas: Mapping[str, float], *,
                     order: Sequence[str] = CHECKPOINT_LID2_DESIGNS, target: float = 0.8) -> dict[str, Any]:
    """The pre-registered LID-2 design rule (operator decision 2026-12-18, amended the same day; preregistration §8):
    the cheapest design in `order` (S0, S1, S2-40) whose joint LID-2 power at its own worst-case Holm level with equal
    weights (alpha/m, m = 7 primary Holm tests) reaches `target`; if none does, the last design (S2-40) with weighted
    Holm (LID-2 1/2 of alpha, each other primary test 1/12); if even that is below `target`, S2-40 weighted all the
    same, with LID-2 pre-stated as expected to end inconclusive unless effects are small. The probe-only panel is
    built whatever the rule selects (it serves CG-M); LID-2 reads it only under S2-40. Returns the design, the power row that justified it, the
    alpha allocation and the spec changes; an operator override is a logged deviation."""
    by = {r["design"]: r for r in rows}
    others = [h for h in PRIMARY_HOLM if h != "LID-2"]
    equal = {h: alphas["holm_worst"] for h in PRIMARY_HOLM}
    for name in order:
        r = by.get(name)
        if r and (r.get("lid2_power_holm_worst") or 0.0) >= target:
            return {"design": name, "holm": "equal weights", "lid2_power": r["lid2_power_holm_worst"],
                    "lid2_level": alphas["holm_worst"], "reaches_target": True, "expected_inconclusive": False,
                    "row": dict(r), "alpha_allocation": equal, "spec_changes": dict(LID2_DESIGN_SPEC.get(name) or {}),
                    "rule": f"the first of {list(order)} with joint LID-2 power >= {target} at alpha/{len(PRIMARY_HOLM)} "
                            "(equal weights)"}
    last = order[-1]
    r = by.get(last) or {}
    pw = r.get("lid2_power_weighted_holm")
    share = float(weighted["lid2_share"])
    weights = {"LID-2": share / (1 - share) * len(others), **{h: 1.0 for h in others}}  # 6 : 1 x 6 for share 1/2
    alloc = {"LID-2": weighted["lid2_worst_level"], **{h: weighted["others_worst_level"] for h in others}}
    reaches = pw is not None and pw >= target
    return {"design": last, "holm": f"weighted Holm (LID-2 share {share:g})", "lid2_power": pw,
            "lid2_level": weighted["lid2_worst_level"], "reaches_target": reaches, "expected_inconclusive": not reaches,
            "row": dict(r), "alpha_allocation": alloc,
            "spec_changes": {**dict(LID2_DESIGN_SPEC.get(last) or {}), "holm_weights": weights},
            "rule": (f"no design reaches {target} at alpha/{len(PRIMARY_HOLM)}: {last} with weighted Holm"
                     + ("" if reaches else f"; its power is below {target} too: LID-2 is pre-stated as expected to end "
                                           "inconclusive unless effects are small"))}


def checkpoint_lid2_power(obs: Mapping[str, Any], design: Mapping[str, Any] | None, *, sims: int, seed: int,
                          weighted_share: float = 0.5, order: Sequence[str] = CHECKPOINT_LID2_DESIGNS,
                          target: float = 0.8) -> dict[str, Any]:
    """LID-2 power (both families non-inferior at the margin, and each family alone) with the observed probe parameters
    (fallback: the pre-registered assumptions, flagged): the DEV accuracy and sub-calls, each family's task ICC at its
    UPPER confidence bound (`icc_upper`; the point estimate when no bound is available); the held-out side's task ICC
    (upper bound) and sub-calls from the pilot-panel stand-in (5 or more tasks), never its accuracy. For each design in
    `order` (S0 current, S1 + the 12 HOLDOUT tasks, S2-40 + the probe-only panel's 40 singles and 19 pairs), at alpha/7,
    nominal alpha and the weighted-Holm worst case of LID-2 (`weighted_share` of alpha); then the design rule
    (`lid2_design_rule`) selects the design. The top-level fields are S0's."""
    a = json.loads(json.dumps(POWER_ASSUMPTIONS))
    if design:
        a = _merge(a, {"design": dict(design)})
    used: dict[str, str] = {}
    observed = True
    for fam in LE.CHECK_FAMILIES:
        o = obs.get(fam) or {}
        p = a["probe"][fam]
        if o.get("accuracy") is not None and 0 < o["accuracy"] < 1 and (o.get("dev_tasks") or 0) >= 5 and o.get("subcalls_per_task_replicate"):
            icc = o.get("icc_upper") if o.get("icc_upper") is not None else o.get("icc")
            p.update(accuracy=float(o["accuracy"]), icc=max(0.01, float(icc or 0.0)),
                     subcalls_per_task_replicate=float(o["subcalls_per_task_replicate"]))
            if o.get("composite_multiplier"):
                p["composite_multiplier"] = dict(o["composite_multiplier"])
            used[fam] = ("observed (DEV probe rows; task ICC at its upper bound)" if o.get("icc_upper") is not None
                         else "observed (DEV probe rows; task ICC point estimate)")
            h = o.get("heldout_standin") or {}
            if (h.get("tasks") or 0) >= 5 and h.get("icc") is not None:
                p["icc_heldout"] = max(0.01, float(h["icc_upper"] if h.get("icc_upper") is not None else h["icc"]))
                if h.get("subcalls_per_task_replicate"):
                    p["subcalls_heldout"] = float(h["subcalls_per_task_replicate"])
                used[fam] += "; held-out ICC (upper bound) and sub-calls from the pilot panel"
            else:
                used[fam] += "; held-out ICC as DEV (fewer than 5 pilot tasks)"
        else:
            observed = False
            used[fam] = "assumed (too few labelled DEV probe sub-calls)"
    al = float(a["alpha"])
    m = int(a["family_sizes"]["primary_holm"])
    weighted = {"lid2_share": weighted_share, "lid2_worst_level": al * weighted_share,
                "others_share_each": (1 - weighted_share) / (m - 1), "others_worst_level": al * (1 - weighted_share) / (m - 1),
                "rule": "weighted Holm: reject the hypothesis with the smallest p / w when p <= alpha x w / (sum of the "
                        "remaining weights); LID-2's worst case is alpha x its share"}
    alphas = {"nominal": al, "holm_worst": al / m, "weighted_holm": weighted["lid2_worst_level"]}
    rows = []
    s0: dict[str, Any] = {}
    for name in order:
        a2 = _merge(a, {"design": LID2_SCENARIOS[name]})
        ctx = {**_power_ctx(a2, sims=sims, seed=seed), "alphas": alphas}
        r = _power_lid2_iut(ctx)
        if name == "S0":
            s0 = r
        rows.append({"design": name, "heldout_clusters": r["heldout_clusters"], "dev_tasks": r["dev_tasks"],
                     **{f"lid2_power_{k}": r[f"iut_power_{k}"] for k in alphas},
                     **{f"{f}_power_{k}": r["families"][f][f"noninferiority_power_{k}"] for f in LE.CHECK_FAMILIES for k in alphas}})
    selection = lid2_design_rule(rows, weighted, alphas, order=order, target=target)
    return {"assumptions": a["probe"], "source": used, "observed": observed, "design": a["design"], "alphas": alphas,
            "weighted_holm": weighted, "designs": rows, "selection": selection, "criterion_design": selection["design"],
            **{k: v for k, v in s0.items() if k != "grid"}}


def stream_program_edits(stream_dirs: Sequence[Path]) -> dict[str, Any]:
    """M5: whether any stream wrote or edited a program: per stream, the archive trees of its current state version
    whose `programs/...` files differ from the seed programs' (or add a program). With none in every stream, the
    verdict's scope is pre-declared "seed programs plus hooks"."""
    try:
        seed = {k: v for k, v in P.seed_program_tree().items() if k.startswith("programs/")}
    except (OSError, KeyError):
        seed = None
    out: dict[str, Any] = {}
    for d in stream_dirs:
        state = Path(d) / "state"
        cur = (state / "CURRENT").read_text(encoding="utf-8").strip() if (state / "CURRENT").is_file() else None
        path = state / cur / "archive" / "archive.json" if cur else None
        if seed is None or path is None or not path.is_file():
            out[str(d)] = {"readable": False, "trees": 0, "trees_with_program_edits": None}
            continue
        entries = json.loads(path.read_text(encoding="utf-8")).get("entries") or {}
        trees = [e.get("tree") or {} for e in (entries.values() if isinstance(entries, Mapping) else entries) if isinstance(e, Mapping)]
        edited = sum(1 for t in trees if any(k.startswith("programs/") and seed.get(k) != v for k, v in t.items()))
        out[str(d)] = {"readable": True, "state_version": cur, "trees": len(trees), "trees_with_program_edits": edited}
    readable = [v for v in out.values() if v["readable"]]
    none = bool(readable) and len(readable) == len(out) and all(v["trees_with_program_edits"] == 0 for v in readable)
    return {"streams": out, "any_program_edit": None if not readable else any(v["trees_with_program_edits"] for v in readable),
            "scope": "seed programs plus hooks" if none else None}


def _reach_counts(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Reach over decomposition rows, per call x constituent (replicates and localities as given): defined only when
    some record maps to a constituent; with Q1's counts and the records mapped to no constituent."""
    reached = [x for r in rows if r.get("reached") is not None for x in r["reached"]]
    records = sum(int(r.get("n_records") or 0) for r in rows)
    attributed = sum(int(r.get("n_attributed") or 0) for r in rows)
    defined = attributed > 0
    return {"calls": len(rows), "constituent_calls": len(reached) if defined else None,
            "constituents_reached": sum(1 for x in reached if x) if defined else None,
            "reach": fmean(1.0 if x else 0.0 for x in reached) if defined else None,
            "records": records, "records_unmapped": records - attributed,
            **{f"{c}_mean": fmean(float(r[c]) for r in rows if isinstance(r.get(c), int)) for c in PA.TRIAGE_COUNTS}}


def checkpoint_probe_counts(probe_rows: Sequence[Mapping[str, Any]], labels: PA.Labels | None, spec: Mapping[str, Any]
                            ) -> dict[str, Any]:
    """M5 (counts only; no accuracy, no contrast): reach and Q1's counts on the pilot composites' triage calls, and
    the infrastructure and refusal rates of the probe calls by locality class.

    Reach is measured on CG-M's input, the measurement-only hidden-test logs (`probe.primary_input`), where every
    failing test is a hidden test the composition map assigns to a constituent: per call x constituent, both
    localities and every replicate. Other input sources are counted apart (`by_input_source`): on the public
    reproduction probes the failing tests are the probes' own, which no composition map covers, so no record can reach
    a constituent and reach is not defined there (Stage A' diagnosis, 2026-12-19: pooling them gave 112 of 256)."""
    d = Data(spec=spec, rep="", panel="pilot", runs=[], measures={}, calls=[])
    primary = (spec.get("probe") or {}).get("primary_input", "hidden_log")
    comp = [r for r in PA.decomposition_rows(probe_rows, labels) if d.heldout(r) and LE.is_composite(r.get("kind"))]
    by_source: dict[str, Any] = {}
    for src in sorted({str(r.get("input_source")) for r in comp} | {primary}):
        rs = [r for r in comp if str(r.get("input_source")) == src]
        by_source[src] = {**_reach_counts(rs), "by_locality": {
            loc: _reach_counts([r for r in rs if d.loc_class(r.get("locality")) == loc]) for loc in ("bounded", "unbounded")}}
    head = by_source[primary]
    by_loc: dict[str, Any] = {}
    for loc in ("bounded", "unbounded"):
        cs = [r for r in probe_rows if d.loc_class(r.get("locality")) == loc and (r.get("completed") or r.get("infra"))]
        disp = sum(r.get("subcalls_dispatched") or 0 for r in cs if r.get("completed"))
        by_loc[loc] = {"calls": len(cs), "infra_share": (sum(1 for r in cs if r.get("infra")) / len(cs)) if cs else None,
                       "subcalls_dispatched": disp,
                       "refusal_rate": (sum(r.get("subcalls_refused") or 0 for r in cs if r.get("completed")) / disp) if disp else None,
                       "deadline_refusal_rate": (sum(r.get("subcalls_refused_deadline") or 0 for r in cs if r.get("completed")) / disp)
                       if disp else None}
    return {"input_source": primary, "pilot_composite_calls": head["calls"], "constituent_calls": head["constituent_calls"],
            "constituents_reached": head["constituents_reached"], "reach": head["reach"],
            **{k: v for k, v in head.items() if k.endswith("_mean")}, "by_input_source": by_source, "by_locality": by_loc}


def checkpoint(eval_dirs: Sequence[Path], out_dir: Path, *, spec_path: Path | None = None, stream_dirs: Sequence[Path] = (),
               probe_dirs: Sequence[Path] = (), label_files: Sequence[Path] = (), epoch: str | None = None,
               design: Mapping[str, Any] | None = None, sims: int = 200, development_evidence: bool = False,
               runs: Sequence[Mapping[str, Any]] | None = None, probe_rows: Sequence[Mapping[str, Any]] | None = None,
               labels: PA.Labels | None = None) -> dict[str, Any]:
    """The Stage A' checkpoint (`evoh lid-eval checkpoint`; pre-stage-b-plan §4): the five re-recorded go criteria.

    1. Runner and probe-mode critical properties on the Stage A' records (`runner_properties`).
    2. LID-1 >= 0.60 for some prefix representation on the new epoch's DEV reference runs (`epoch`: only rows of that
       infrastructure epoch).
    3. Condition 2 testable: the LID-2 design rule (`lid2_design_rule`) on the power recomputed from the measured
       probe-mode counts and variance components, each family's task ICC at its upper 80% bound (`probe_design`):
       it holds when both families' parameters are measured (not assumed); the selected design, its power row, the
       alpha allocation and the spec changes are reported. Also (counts only): same change's DEV YES prevalence
       (descriptive; its rule is superseded by decision 4), the determinable share per family, reach and Q1's counts on
       the pilot composites, infrastructure
       and refusal rates by locality, the labeller's hash, the stream program edits (the verdict's scope); LID
       coverage in natural use (executor-invoked first), no floor.
    4. Stream task cost <= $6 with hooks on.
    5. Infrastructure failures < 5% across the Stage A' evaluation and probe rows (also by task kind).
    Feasibility only: no arm contrast or effect estimate. With `development_evidence`, the pilot analysis goes to a
    separate, labelled directory WITHOUT any probe-mode effect (`PROBE_EFFECT_TESTS`: no LID-2, LID-5, CG-M, CG-M:rule
    or C2-PE estimate, no probe row read)."""
    spec = load_spec(spec_path)
    cp = spec["checkpoint"]
    all_runs = list(runs) if runs is not None else (LE.load_eval_dirs(eval_dirs) if eval_dirs else [])
    all_probe = list(probe_rows) if probe_rows is not None else (PA.load_probe_dirs(probe_dirs) if probe_dirs else [])
    labels = labels if labels is not None else PA.load_labels(label_files)
    selected, _dropped = select_runs(all_runs, confirmatory=False, spec=spec)
    probe_sel, _pd = select_probe_rows(all_probe, confirmatory=False, spec=spec)
    c1 = runner_properties(eval_dirs, probe_dirs, all_runs, all_probe)
    # 2. LID-1 on the new epoch's DEV reference runs
    dev_runs = [r for r in selected if r["split"] == "DEV" and (epoch is None or r.get("infra_epoch") == epoch)]
    try:
        prefix, measures, cal = LE.fit_lid_inputs(dev_runs, iters=min(spec["bootstrap_iters"], 1000),
                                                  perms=min(spec["permutations"], 1999), equalize_arms=spec["lid_arms"])
        aucs = {rep: v.get("auc") for rep, v in cal["representations"].items()}
        c2 = {"epoch": epoch, "dev_runs": len(dev_runs), "prefix": prefix, "auc": aucs,
              "primary_representation": cal["primary_representation"],
              "holds": any((a or 0) >= cp["min_lid1_auc"] for rep, a in aucs.items() if rep in LE.PRIMARY_CANDIDATES)}
    except ValueError as e:
        measures, c2 = [], {"epoch": epoch, "dev_runs": len(dev_runs), "holds": False, "reason": str(e)}
    # 3. Condition 2 testable (probe mode) and LID coverage (natural use, no floor)
    obs = probe_design(probe_sel, labels, spec)
    power = checkpoint_lid2_power(obs, design, sims=sims, seed=int(spec["seed"]),
                                  weighted_share=float(cp.get("weighted_holm_lid2_share", 0.5)),
                                  order=tuple(cp.get("design_order") or CHECKPOINT_LID2_DESIGNS),
                                  target=float(cp["min_lid2_power"]))
    lvl = cp["lid2_power_alpha"]
    iut = power.get(f"iut_power_{lvl}")
    fam_power = {f: (power["families"].get(f) or {}).get(f"noninferiority_power_{lvl}") for f in LE.CHECK_FAMILIES}
    calls = LE.subcall_rows(selected, labels=labels.checks)
    coverage = PA.coverage_table(selected, calls, arms=(spec.get("coverage") or {}).get("arms"))
    edits = stream_program_edits(stream_dirs)
    c3 = {"lid2_power": iut, "lid2_power_by_family": fam_power, "alpha": lvl, "design": "S0 (current)", "observed": obs,
          "power_source": power["source"], "designs": power["designs"], "weighted_holm": power["weighted_holm"],
          "selection": power["selection"], "same_change_prevalence": obs.get("same_change_prevalence"),
          "probe_counts": checkpoint_probe_counts(probe_sel, labels, spec), "labeller_sha256": sorted(labels.labeller_hashes),
          "stream_program_edits": edits, "verdict_scope": edits["scope"],
          "coverage": coverage, "holds": bool(power["observed"])}
    # 4. stream cost
    costs = stream_task_costs(stream_dirs)
    means = [v["mean_cost_usd"] for v in costs.values() if v["mean_cost_usd"] is not None]
    c4 = {"streams": costs, "holds": bool(means) and max(means) <= cp["max_stream_task_cost_usd"]}
    # 5. infrastructure failures (evaluation and probe units)
    disp = [r for r in all_runs if r.get("status") in ("completed", "infra_error")]
    pdisp = [r for r in all_probe if r.get("status") in ("completed", "abstained", "infra_error")]
    infra = sum(1 for r in disp if r.get("status") == "infra_error") + sum(1 for r in pdisp if r.get("status") == "infra_error")
    n = len(disp) + len(pdisp)
    c5 = {"dispatched": n, "evaluation_units": len(disp), "probe_units": len(pdisp), "infra_errors": infra,
          "share": (infra / n) if n else None, "by_kind": infra_by_kind(all_runs, all_probe)}
    c5["holds"] = c5["share"] is not None and c5["share"] < cp["max_infra_failure_share"]
    cost_by: Counter[tuple[Any, Any]] = Counter()
    for r in [*all_runs, *all_probe]:
        c = _float(r.get("cost_usd"))
        if c is not None:
            cost_by[(r.get("eval_id"), r.get("arm") or f"probe:{r.get('program')}")] += c
    info = task_info(selected)
    data = Data(spec=spec, rep=c2.get("primary_representation") or spec["primary_representation_fallback"], panel="pilot",
                runs=selected, measures={m["key"]: m for m in measures}, calls=calls, info=info, cluster=task_clusters(info))
    result = {"schema": CHECKPOINT_SCHEMA, "created": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
              "criteria": {"1_runner": c1, "2_lid1": c2, "3_condition2": c3, "4_stream_cost": c4, "5_infra": c5},
              "go": all(c["holds"] for c in (c1, c2, c3, c4, c5)),
              "costs_usd": {f"{e}|{a}": round(v, 4) for (e, a), v in sorted(cost_by.items(), key=lambda kv: str(kv[0]))},
              "costs_total_usd": round(sum(cost_by.values()), 4), "icc": est_icc(data)["per_arm"],
              "recomputed_power": power, "labels": {"check_labels": len(labels.checks), "decompositions": len(labels.decompositions)},
              "note": "feasibility and variance only; no arm contrast or effect estimate is computed here"}
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "checkpoint.json").write_text(json.dumps(_jsonable(result), indent=1, sort_keys=True) + "\n", encoding="utf-8")
    (out / "checkpoint.md").write_text(render_checkpoint(result), encoding="utf-8")
    if development_evidence:
        dev = out / "development_evidence"
        analyze([], [], dev, confirmatory=False, spec_path=spec_path, runs=all_runs, probe_rows=[], labels=labels,
                bayes=False, omit=PROBE_EFFECT_TESTS)
        (dev / "README.md").write_text("# DEVELOPMENT EVIDENCE: pilot effect estimates\n\nNot part of the checkpoint decision; "
                                       "the go criteria use feasibility and variance only. No probe-mode effect (LID-2, "
                                       "LID-5, CG-M, CG-M:rule, C2-PE) is computed at the checkpoint. Never merged into "
                                       "confirmatory evidence.\n", encoding="utf-8")
    return result


def _alloc_text(alloc: Mapping[str, float]) -> str:
    others = sorted({round(v, 6) for h, v in alloc.items() if h != "LID-2"})
    return (f"LID-2 {_fmt(alloc.get('LID-2'), 5)}; each other primary Holm test "
            + " / ".join(_fmt(v, 5) for v in others))


def render_checkpoint(result: Mapping[str, Any]) -> str:
    m = len(PRIMARY_HOLM)
    c = result["criteria"]
    c1, c3 = c["1_runner"], c["3_condition2"]
    obs = c3["observed"]
    sel = c3.get("selection") or {}
    row = sel.get("row") or {}
    pc = c3.get("probe_counts") or {}
    scr = c3.get("same_change_prevalence") or {}
    lines = ["## Stage A' checkpoint: go criteria (feasibility only)", "",
             f"**Go:** {result['go']}", "", "| criterion | value | holds |", "|---|---|---|",
             f"| 1. runner and probe-mode properties | records {c1['evaluation_records']} evaluation + {c1['probe_records']} probe, "
             f"complete {c1['all_complete']}, state versions verified {c1['state_versions_verified']}, protected rows "
             f"{c1['protected_rows']}, probe rows with content {c1['probe_rows_with_content']}, private dirs in git "
             f"{c1['private_record_dirs_in_git']} | {c1['holds']} |",
             f"| 2. LID-1 AUC >= 0.6 (prefix representations; epoch {c['2_lid1'].get('epoch')}) "
             f"| {json.dumps(_jsonable(c['2_lid1'].get('auc')))} | {c['2_lid1']['holds']} |",
             f"| 3. Condition 2 testable: the LID-2 design rule on measured parameters | **{sel.get('design')}**, {sel.get('holm')}: "
             f"LID-2 power {_fmt(sel.get('lid2_power'))} at level {_fmt(sel.get('lid2_level'), 5)}"
             f"{'' if sel.get('reaches_target') else ' (below 0.8: LID-2 expected to end inconclusive unless effects are small)'} "
             f"| {c3['holds']} |",
             f"| 4. stream task cost <= $6 (hooks on) | {json.dumps(_jsonable({k: v['mean_cost_usd'] for k, v in c['4_stream_cost']['streams'].items()}))} "
             f"| {c['4_stream_cost']['holds']} |",
             f"| 5. infrastructure failures < 5% | {_fmt(c['5_infra']['share'])} ({c['5_infra']['infra_errors']}/{c['5_infra']['dispatched']}) "
             f"| {c['5_infra']['holds']} |", "",
             f"### LID-2 design rule (pre-registered, §8; {m} primary Holm tests; an operator override is a logged deviation)", "",
             "- the probe-only panel (40 singles with `--min-lines 3`, 19 disjoint pairs) is built after the go whatever "
             "the rule selects: its pairs serve CG-M (secondary family); LID-2 reads it only under S2-40",
             f"- rule: {sel.get('rule')}",
             f"- selected: **{sel.get('design')}** with {sel.get('holm')}; justifying row: held-out clusters "
             f"{row.get('heldout_clusters')}, DEV tasks {row.get('dev_tasks')}, joint LID-2 power alpha/{m} "
             f"{_fmt(row.get('lid2_power_holm_worst'))}, weighted Holm {_fmt(row.get('lid2_power_weighted_holm'))}, nominal "
             f"{_fmt(row.get('lid2_power_nominal'))}; micro alone {_fmt(row.get('micro_power_holm_worst'))}, semantic alone "
             f"{_fmt(row.get('semantic_power_holm_worst'))} (alpha/{m})",
             f"- alpha allocation (worst-case levels): {_alloc_text(sel.get('alpha_allocation') or {})}",
             f"- spec changes before the freeze: `{json.dumps(_jsonable(sel.get('spec_changes') or {}), sort_keys=True)}`",
             f"- LID-2's semantic family: {', '.join(scr.get('semantic_kinds') or ['fault_site'])} (decision 4); same change is "
             f"descriptive (counts only): DEV YES {scr.get('dev_yes')} of {scr.get('dev_labelled')} labelled (prevalence "
             f"{_fmt(scr.get('prevalence'))}; the superseded prevalence rule's floor {_fmt(scr.get('former_floor'), 2)} is not applied)",
             f"- verdict scope: {c3.get('verdict_scope') or 'programs written or edited by a stream (or not determinable)'}; "
             f"labeller hash(es): {', '.join(str(h)[:12] for h in c3.get('labeller_sha256') or ()) or 'none'}", "",
             f"- probe parameters (measurement-only inputs, bounded, common replicates; variance and counts only): " + "; ".join(
                 f"{f}: DEV {(obs.get(f) or {}).get('dev_tasks')} tasks, {_fmt((obs.get(f) or {}).get('subcalls_per_task_replicate'), 1)} "
                 f"sub-calls per task and replicate, ICC {_fmt((obs.get(f) or {}).get('icc'))} (upper "
                 f"{_fmt((obs.get(f) or {}).get('icc_upper'))}), determinable {_fmt((((obs.get(f) or {}).get('determinable_share') or {}).get('dev') or {}).get('share'))}"
                 f" DEV / {_fmt((((obs.get(f) or {}).get('determinable_share') or {}).get('pilot') or {}).get('share'))} pilot; pilot stand-in "
                 f"{((obs.get(f) or {}).get('heldout_standin') or {}).get('tasks')} tasks, "
                 f"{_fmt(((obs.get(f) or {}).get('heldout_standin') or {}).get('subcalls_per_task_replicate'), 1)} sub-calls, ICC "
                 f"{_fmt(((obs.get(f) or {}).get('heldout_standin') or {}).get('icc'))} (upper "
                 f"{_fmt(((obs.get(f) or {}).get('heldout_standin') or {}).get('icc_upper'))}) ({c3['power_source'].get(f)})"
                 for f in LE.CHECK_FAMILIES),
             f"- pilot composites (counts only; CG-M's input `{pc.get('input_source')}`, per call x constituent, both "
             f"localities, every replicate): {pc.get('pilot_composite_calls')} triage calls, constituents reached "
             f"{pc.get('constituents_reached')} of {pc.get('constituent_calls')} (reach {_fmt(pc.get('reach'))}); omitted "
             f"failures per call {_fmt(pc.get('omitted_failures_mean'), 2)}, records asked / in the log "
             f"{_fmt(pc.get('records_asked_mean'), 2)} / {_fmt(pc.get('records_total_mean'), 2)}"
             + "".join(f"; `{src}`: {v.get('calls')} triage calls, {v.get('records_unmapped')} of {v.get('records')} test "
                       "records map to no constituent (" + (f"reach {_fmt(v.get('reach'))}" if v.get("reach") is not None else
                                                             "the probes' own tests, outside the composition map: reach "
                                                             "not defined") + ")"
                       for src, v in (pc.get("by_input_source") or {}).items() if src != pc.get("input_source") and v.get("calls")),
             "- probe calls by locality: " + "; ".join(
                 f"{loc} {v.get('calls')} calls, infrastructure {_fmt(v.get('infra_share'))}, refused {_fmt(v.get('refusal_rate'))} "
                 f"(deadline {_fmt(v.get('deadline_refusal_rate'))})" for loc, v in (pc.get("by_locality") or {}).items()),
             f"- probe status counts: {json.dumps(c1['probe_status'], sort_keys=True)}; infrastructure failures by kind: "
             f"{json.dumps(_jsonable(c['5_infra'].get('by_kind') or {}), sort_keys=True)}", "",
             "LID-2 power by design (each family's task ICC at its upper bound):", "",
             f"| design | held-out clusters | DEV tasks | LID-2 power, alpha/{m} | nominal | weighted Holm "
             f"(LID-2 share {_fmt(c3['weighted_holm']['lid2_share'], 2)}: level {_fmt(c3['weighted_holm']['lid2_worst_level'], 4)}) "
             f"| micro alone, alpha/{m} | semantic alone, alpha/{m} |", "|---|---|---|---|---|---|---|---|",
             *[f"| {r['design']}{' (selected)' if r['design'] == sel.get('design') else ''} | {r['heldout_clusters']} | {r['dev_tasks']} "
               f"| {_fmt(r['lid2_power_holm_worst'])} | {_fmt(r['lid2_power_nominal'])} | {_fmt(r['lid2_power_weighted_holm'])} "
               f"| {_fmt(r['micro_power_holm_worst'])} | {_fmt(r['semantic_power_holm_worst'])} |" for r in c3["designs"]], "",
             f"- LID-2 non-inferiority margin with 80% power per family at S0 ({c3['alpha']}): " + ", ".join(
                 f"{f} {_fmt((result['recomputed_power']['families'].get(f) or {}).get('margin_80_' + c3['alpha']))}"
                 for f in LE.CHECK_FAMILIES),
             f"- total cost: ${result['costs_total_usd']}", "",
             "LID coverage in natural use (descriptive; no floor; executor-invoked is the headline figure):", "",
             "| arm | split | kind | runs | runs with calls (all / executor / hooks) | covered (all / executor / hooks) | "
             "verified sub-calls per run (all / executor / hooks) | constituents covered (all / executor / hooks) |",
             "|---|---|---|---|---|---|---|---|"]
    for r in c3.get("coverage") or ():
        lines.append(_coverage_cells(r))
    lines += ["", f"- ICC per arm: {json.dumps(_jsonable(result['icc']))}", "", f"_{result['note']}._", ""]
    return "\n".join(lines)


# --------------------------------------------------------------------------------------------------
# Power simulation (recomputed from the Stage A observations and the planned probe counts)
# --------------------------------------------------------------------------------------------------


POWER_ASSUMPTIONS: dict[str, Any] = {
    "design": {"dev_reference_tasks": 40, "dev_probe_tasks": 60, "confirmatory_singles": 45, "pairs": 14, "triples": 5,
               "dev_composites": 12, "lid2_include_holdout": False, "probe_only_heldout": 0, "probe_only_dev": 0,
               "probe_only_pairs": 0, "cgm_probe_only_pairs": 19,
               "holdout": 12, "replicates": 3, "dev_replicates_treatment": 4, "dev_replicates_control": 2,
               "probe_replicates": 2, "cgm_triage_replicates": 4,
               "composition": ("the Stage A confirmatory panel: 45 fresh single faults, 14 pairs and 5 triples composed from "
                               "them (each primitive in at most one composite), so 21 clusters of 64 tasks; 40 DEV single "
                               "faults as the LID-2 and C1-NI reference (singleton clusters; the 60 DEV tasks are probed); "
                               "12 DEV composites (pairs) join CG-1 and CG-M; the probe-only panel (40 singles, 19 "
                               "disjoint pairs as sealed; probe mode only) is always built: its pairs join CG-M (50 "
                               "composite clusters), its singles and pairs join LID-2 only under S2-40")},
    "recorded": {"source": "work/evoh-b/lid-eval/checkpoint/checkpoint.json (Stage A, 2026-12-18) and the A4 DEV runs",
                 "single_pass_mean": 0.842, "pairs_both_pass": 0.792, "replicate_agreement": 0.937,
                 "icc_full_pass_per_arm": [0.75, 0.84],
                 "natural_use_accuracy": {"h0p": [0.744, 92], "h0p-unbounded": [0.712, 57]},
                 "natural_use_call_icc": [0.11, 24], "subcalls_per_h0p_run": 0.3,
                 "prefix_similarity_h0p": {"representation": "prefix_abstract", "k": 11, "var_between": 0.00082,
                                           "var_within": 0.00706, "tasks": 40, "runs": 120}},
    "singles_target": {"mean": 0.842, "two_of_two": 0.792,
                       "why": "Stage A pass rate of single faults over the A4/A5/A8 runs and the share of replicate pairs both passing"},
    "task_x_arm_share": 0.15,
    "gamma0": 0.25,
    "probe": {"micro": {"accuracy": 0.72, "icc": 0.10, "subcalls_per_task_replicate": 10.0,
                        "composite_multiplier": {"2": 2.0, "3": 3.0}},
              "semantic": {"accuracy": 0.60, "icc": 0.30, "subcalls_per_task_replicate": 2.7,
                           "composite_multiplier": {"2": 2.0, "3": 3.0}},
              "locality_interaction_sd_logit": 0.3,
              "why": ("micro: Stage A natural-use accuracy 0.71-0.74 and call ICC 0.11; about 10 sub-calls per task, locality "
                      "and replicate (triage per record, decode 4 messages, locate 3 frames); semantic: the fault-site "
                      "question only (decision 4, 2026-12-19; same change is descriptive): accuracy 0.60 and ICC 0.30 as "
                      "assumed before any data (fault sites are a task property, so a higher ICC), 2.7 fault-site "
                      "sub-calls per task and replicate (Stage A' A'1 DEV singles, counts only; with same change the "
                      "assumption was 5); a composite's log holds every constituent's failures")},
    "cgm": {"recall": 0.6, "task_sd_logit": 1.5, "composite_sd_logit": 0.5, "margin": 0.10,
            "why": "no data yet: whether a fault site is on the failing stack is a task property (large task SD)"},
    "lid2": {"margin": 0.10},
    "lid3a": {"margin": 0.10, "rho_neighbours": 0.3},
    "cond1": {"margin": 0.037, "between_task_sd": 0.029, "within_task_sd": 0.084},
    "lid3b": {"sigma_drop": 0.25, "locality_effect": 0.10, "a_between_sd": 0.029, "a_within_sd": 0.084},
    "alpha": 0.05,
    "power": 0.8,
    "family_sizes": {"primary_holm": len(PRIMARY_HOLM), "secondary": len(SECONDARY_FAMILY)},
}
POWER_SENSITIVITY: dict[str, dict[str, Any]] = {
    "low_icc_replicate_agreement_18_of_21": {"singles_target": {"mean": 0.842, "two_of_two": 0.842 - (1 - 18 / 21) / 2}},
    "task_x_arm_share_0.30": {"task_x_arm_share": 0.30},
    "gamma0_0.40": {"gamma0": 0.40},
    "micro_icc_0.25": {"probe": {"micro": {"icc": 0.25}}},
    "semantic_icc_0.50": {"probe": {"semantic": {"icc": 0.50}}},
    "semantic_5_subcalls_as_with_same_change": {"probe": {"semantic": {"subcalls_per_task_replicate": 5.0}}},
    "cgm_recall_0.4_composite_sd_1.0": {"cgm": {"recall": 0.4, "composite_sd_logit": 1.0}},
    "cgm_triage_replicates_2": {"design": {"cgm_triage_replicates": 2}},
}
# The LID-2 design scenarios of the checkpoint's design rule (2026-12-18, amended): S0 the current design; S1 with the
# 12 HOLDOUT tasks on LID-2's held-out side; S2-40 plus the probe-only panel on the held-out side: 40 singles, 38 of
# them composed into 19 disjoint pairs as sealed (each pair with its two singles one cluster; the 2 unpaired singles
# their own: 21 clusters). Crossed with the semantic family's unknowns. (S3, a fresh DEV-side batch, was rejected; S2-80
# cannot be built under the target filters and is not part of the rule.)
LID2_SCENARIOS: dict[str, dict[str, Any]] = {
    "S0": {}, "S1": {"lid2_include_holdout": True}, "S2-40": {"probe_only_heldout": 40, "probe_only_pairs": 19},
}
LID2_SEMANTIC_GRID = {"icc": (0.10, 0.20, 0.30), "accuracy": (0.60, 0.75), "subcalls_per_task_replicate": (2.0, 5.0, 10.0)}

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


@functools.lru_cache(maxsize=4096)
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


def _binom(rng: random.Random, p: float, n: int) -> int:
    return sum(1 for _ in range(n) if rng.random() < p)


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


def panel_structure(confirmatory_singles: int, *, pairs: int, triples: int) -> dict[str, Any]:
    """The confirmatory panel: disjoint pairs, then disjoint triples, from the confirmatory singles; free singles are
    singleton clusters, each composite with its constituents is one cluster."""
    p2 = min(pairs, confirmatory_singles // 2)
    t3 = min(triples, (confirmatory_singles - 2 * p2) // 3)
    free = confirmatory_singles - 2 * p2 - 3 * t3
    return {"confirmatory_singles": confirmatory_singles, "pairs": p2, "triples": t3, "free_singles": free,
            "tasks": confirmatory_singles + p2 + t3, "clusters": free + p2 + t3}


def _alphas(a: Mapping[str, Any]) -> dict[str, float]:
    """Per-test levels: nominal; the Holm worst case of the primary family (the smallest step, alpha / m); the step
    after three rejections (alpha / (m - 3), e.g. when LID-5 and two other tests are rejected first); the secondary
    family's worst case."""
    al, f = float(a["alpha"]), a["family_sizes"]
    m = int(f["primary_holm"])
    return {"nominal": al, "holm_worst": al / m, "holm_after_3": al / max(1, m - 3),
            "holm_worst_secondary": al / int(f["secondary"])}


def _fit_singles(a: Mapping[str, Any]) -> tuple[float, float]:
    tgt = a["singles_target"]
    return fit_logitnormal(float(tgt["mean"]), float(tgt["two_of_two"]))


def _power_ctx(a: Mapping[str, Any], *, sims: int, seed: int, probe_replicates: int | None = None) -> dict[str, Any]:
    d = a["design"]
    m1, s_tot = _fit_singles(a)
    m_hold, _ = fit_logitnormal(0.625, s=s_tot)
    share = float(a["task_x_arm_share"])
    panel = panel_structure(int(d["confirmatory_singles"]), pairs=int(d["pairs"]), triples=int(d["triples"]))
    return {"a": a, "m1": m1, "s_tot": s_tot, "m_hold": m_hold, "s_task": s_tot * math.sqrt(1 - share),
            "s_int": s_tot * math.sqrt(share), "panel": panel, "alphas": _alphas(a), "r": int(d["replicates"]),
            "rp": int(probe_replicates or d["probe_replicates"]), "rp_cgm": int(d.get("cgm_triage_replicates") or d["probe_replicates"]),
            "seed": seed, "sims": sims, "n": int(d["confirmatory_singles"])}


def power_simulation(*, sims: int = 300, seed: int = LE.DEFAULT_SEED, assumptions: Mapping[str, Any] | None = None,
                     sensitivity: bool = True, scenarios: bool = True, scenario_sims: int = 200) -> dict[str, Any]:
    """Monte Carlo power of the confirmatory design (preregistration §9): every test (LID-2, LID-5 and LID-3b at the
    common probe replicates, CG-M at its triage replicates), a sensitivity block (half the simulations), and the LID-2
    design scenarios (`LID2_SCENARIOS` x `LID2_SEMANTIC_GRID`).

    Run model: outcome ~ Bernoulli(expit(m + z_task + u_task,arm + effect)), fitted to the Stage A single-fault pass
    rate and replicate agreement; composites INHERIT their constituents' z and u (p_AB = prod(p) x (1 - gamma)). Probe
    model: per task a logit-normal sub-call accuracy fitted to the family's accuracy and ICC, Poisson(lambda x
    replicates) sub-calls (x the composite multiplier), a composite's latent the mean of its constituents'. Units are
    clusters (a composite with its constituents)."""
    a = json.loads(json.dumps(assumptions or POWER_ASSUMPTIONS))
    out: dict[str, Any] = {"schema": POWER_SCHEMA, "created": _dt.date.today().isoformat(), "seed": seed, "sims": sims,
                           "assumptions": a, "alphas": _alphas(a)}
    main = _power_core(a, sims=sims, seed=seed)
    out["panel"], out["fitted"], out["results"] = main["panel"], main["fitted"], main["results"]
    out["summary"] = main["summary"]
    if scenarios:
        out["lid2_scenarios"] = lid2_scenarios(a, sims=scenario_sims, seed=seed)
    if sensitivity:
        out["sensitivity"] = {}
        for name, over in POWER_SENSITIVITY.items():
            res = _power_core(_merge(a, over), sims=max(20, sims // 2), seed=seed, only=_sensitivity_targets(over))
            out["sensitivity"][name] = {"override": over, "summary": res["summary"]}
    return out


PROBE_TESTS = ("LID-2", "LID-5", "CG-M")


def lid2_scenarios(a: Mapping[str, Any], *, sims: int, seed: int, scenarios: Mapping[str, Mapping[str, Any]] | None = None,
                   grid: Mapping[str, Sequence[float]] | None = None) -> dict[str, Any]:
    """LID-2 power (both families non-inferior at the margin; nominal and Holm worst) for each design scenario and
    each semantic setting (ICC x accuracy x sub-calls per task and replicate); the micro family at its assumptions."""
    rows = []
    scenarios = scenarios if scenarios is not None else LID2_SCENARIOS
    grid = grid if grid is not None else LID2_SEMANTIC_GRID
    for name, over in scenarios.items():
        for icc, acc, n in itertools.product(*grid.values()):
            a2 = _merge(a, {"design": over, "probe": {"semantic": {"icc": icc, "accuracy": acc, "subcalls_per_task_replicate": n}}})
            r = _power_lid2_iut(_power_ctx(a2, sims=sims, seed=seed))
            rows.append({"scenario": name, "semantic_icc": icc, "semantic_accuracy": acc, "semantic_subcalls": n,
                         "dev_tasks": r["dev_tasks"], "heldout_clusters": r["heldout_clusters"],
                         **{f"iut_{k}": r[f"iut_power_{k}"] for k in ("nominal", "holm_worst")},
                         **{f"{f}_{k}": r["families"][f][f"noninferiority_power_{k}"] for f in LE.CHECK_FAMILIES
                            for k in ("nominal", "holm_worst")},
                         "semantic_margin_80_holm_worst": r["families"]["semantic"]["margin_80_holm_worst"]})
    return {"sims": sims, "scenarios": dict(scenarios), "semantic_grid": dict(grid),
            "micro": dict(a["probe"]["micro"]), "rows": [{k: _r(v) for k, v in row.items()} for row in rows]}


def _sensitivity_targets(over: Mapping[str, Any]) -> set[str]:
    if "probe" in over:
        return {"LID-2", "LID-5"}
    if "cgm" in over or "cgm_triage_replicates" in (over.get("design") or {}):
        return {"CG-M"}
    if "gamma0" in over:
        return {"CG-1"}
    return {"RET-1", "CG-1", "LID-3a"}


def _power_core(a: Mapping[str, Any], *, sims: int, seed: int, only: set[str] | None = None,
                probe_replicates: int | None = None) -> dict[str, Any]:
    ctx = _power_ctx(a, sims=sims, seed=seed, probe_replicates=probe_replicates)
    e1, e2 = logitnormal_moments(ctx["m1"], ctx["s_tot"])
    fitted = {"singles": {"m": ctx["m1"], "s": ctx["s_tot"], "s_task": ctx["s_task"], "s_task_x_arm": ctx["s_int"],
                          "mean": e1, "p_two_of_two": e2, "implied_replicate_agreement": 1 - 2 * (e1 - e2),
                          "probability_scale_icc": (e2 - e1 * e1) / (e1 * (1 - e1))}}
    want = only or {"RET-1", "CG-1", "LID-3a", "C1-NI", "LID-3b", *PROBE_TESTS}
    res: dict[str, Any] = {}
    summary: dict[str, Any] = {}
    if "RET-1" in want:
        res["RET-1"] = _power_ret1(ctx)
        summary["RET-1 MDE (nominal / secondary Holm worst)"] = [res["RET-1"]["mde_nominal"], res["RET-1"]["mde_holm_worst_secondary"]]
    if "CG-1" in want:
        res["CG-1"] = _power_cg1(ctx)
        summary["CG-1 relative-gap MDE (nominal / primary Holm worst)"] = [res["CG-1"]["mde_nominal"], res["CG-1"]["mde_holm_worst"]]
    if "LID-2" in want:
        res["LID-2"] = r2 = _power_lid2_iut(ctx)
        summary["LID-2 power, both families non-inferior at 0.10 (nominal / Holm worst)"] = [r2["iut_power_nominal"],
                                                                                            r2["iut_power_holm_worst"]]
        for fam in LE.CHECK_FAMILIES:
            f = r2["families"][fam]
            summary[f"LID-2 {fam} alone: power at 0.10 (nominal / Holm worst); margin with 80% power (Holm worst)"] = [
                f["noninferiority_power_nominal"], f["noninferiority_power_holm_worst"], f["margin_80_holm_worst"]]
    if "LID-5" in want:
        res["LID-5"] = _power_lid5_probe(ctx)
        summary["LID-5 MDE, bounded - unbounded accuracy (nominal / Holm worst)"] = [res["LID-5"]["mde_nominal"],
                                                                                    res["LID-5"]["mde_holm_worst"]]
    if "CG-M" in want:
        res["CG-M"] = _power_cgm(ctx)
        summary["CG-M (secondary) NI power at margin 0.10 (nominal / secondary Holm worst)"] = [
            res["CG-M"]["power_at_margin_nominal"], res["CG-M"]["power_at_margin_holm_worst_secondary"]]
        summary["CG-M (secondary) margin with 80% power (nominal / secondary Holm worst)"] = [
            res["CG-M"]["margin_80_nominal"], res["CG-M"]["margin_80_holm_worst_secondary"]]
    if "LID-3a" in want:
        res["LID-3a"] = _power_lid3a(ctx)
        summary["LID-3a level: power at margin 0.10 (nominal / Holm worst)"] = [res["LID-3a"]["power_at_margin_nominal"],
                                                                               res["LID-3a"]["power_at_margin_holm_worst"]]
        summary["LID-3a level: margin with 80% power (Holm worst)"] = res["LID-3a"]["margin_80_holm_worst"]
    if "C1-NI" in want:
        res["C1-NI"] = _power_cond1(ctx)
        summary["C1-NI power at the declared margin (nominal / Holm worst)"] = [res["C1-NI"]["power_at_margin_nominal"],
                                                                               res["C1-NI"]["power_at_margin_holm_worst"]]
        summary["C1-NI margin with 80% power (Holm worst)"] = res["C1-NI"]["margin_80_holm_worst"]
    if "LID-3b" in want:
        res["LID-3b"] = _power_lid3b(ctx)
        summary["LID-3b MDE true partial r, both terms (nominal / Holm worst)"] = [res["LID-3b"]["mde_nominal"],
                                                                                  res["LID-3b"]["mde_holm_worst"]]
    return {"panel": ctx["panel"], "fitted": fitted, "results": res, "summary": summary}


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
        ps_ = []
        for _ in range(ctx["sims"]):
            data_rows = []
            for n, rc, rt in comps:
                z = [rng.gauss(0, ctx["s_task"]) for _ in range(n)]
                arms = []
                for gamma, rr in ((g0, rc), (g0 - dg, rt)):
                    pc = [_expit(ctx["m1"] + zz + rng.gauss(0, ctx["s_int"])) for zz in z]
                    prod = math.prod(pc)
                    arms.append((_binom_mean(rng, prod * (1 - gamma), r), math.prod(_binom_mean(rng, p, rr) for p in pc)))
                if arms[0][1] > 0 and arms[1][1] > 0:
                    data_rows.append((arms[0], arms[1]))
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


def _probe_params(a: Mapping[str, Any], family: str, side: str = "dev") -> tuple[float, float, float, float, dict[int, float]]:
    """(accuracy, logit mean, logit SD, sub-calls per task and replicate, composite multipliers) of one family; the
    held-out side may carry its own task ICC (`icc_heldout`) and sub-call count (`subcalls_heldout`), never its own
    accuracy (no true difference)."""
    p = a["probe"][family]
    held = side == "heldout"
    acc = float(p["accuracy"])
    icc = float(p["icc_heldout"] if held and p.get("icc_heldout") is not None else p["icc"])
    lam = float(p["subcalls_heldout"] if held and p.get("subcalls_heldout") else p["subcalls_per_task_replicate"])
    mc, sc = fit_logitnormal(acc, acc * acc + icc * acc * (1 - acc))
    mult = {int(k): float(v) for k, v in (p.get("composite_multiplier") or {}).items()}
    return acc, mc, sc, lam, mult


def _ratio_var(ys: Sequence[float], ns: Sequence[float]) -> tuple[float, float] | None:
    """Ratio estimator sum(y) / sum(n) over clusters and its cluster-robust (delta-method) variance."""
    if len(ns) < 2 or not sum(ns):
        return None
    R = sum(ys) / sum(ns)
    return R, len(ns) / (len(ns) - 1) * sum((y - R * n) ** 2 for y, n in zip(ys, ns)) / sum(ns) ** 2


def _power_lid2_iut(ctx: Mapping[str, Any], shift: float = 0.0) -> dict[str, Any]:
    """LID-2 as analysed: per family, a one-sided non-inferiority test of held-out minus DEV probe accuracy at the
    margin (cluster-robust delta-method SE of the ratio estimators, with its k / (k - 1) correction, in place of the
    corrected bootstrap SE; Student's t on the smaller side's k clusters); LID-2 holds when
    BOTH families reject in the same data set (intersection-union). DEV: `dev_reference_tasks` (+ `probe_only_dev`)
    singleton clusters. Held-out: the panel's clusters, plus HOLDOUT (`lid2_include_holdout`) and a probe-only panel
    (`probe_only_heldout`) as singleton clusters. Per task and family a logit-normal latent fitted to the family's
    accuracy and ICC; the families' latents are independent. A cluster holds its singles' INDEPENDENT latents and the
    composite, whose latent is the mean of its constituents' (no composite-specific effect); its value is the
    sub-call-weighted mean. Poisson(lambda x common replicates) sub-calls per task (x the composite multiplier).
    `shift` moves the held-out logit of both families (0: no true difference)."""
    a, alphas, rp = ctx["a"], ctx["alphas"], ctx["rp"]
    d = a["design"]
    margin = float((a.get("lid2") or {}).get("margin", 0.10))
    params = {f: _probe_params(a, f) for f in LE.CHECK_FAMILIES}
    held_params = {f: _probe_params(a, f, "heldout") for f in LE.CHECK_FAMILIES}
    pairs = int(d.get("probe_only_pairs") or 0)  # probe-only singles composed into disjoint pairs (each with its two)
    layout = (_cluster_layout(ctx["panel"]) + ([[0]] * int(d["holdout"]) if d.get("lid2_include_holdout") else [])
              + [[0]] * (int(d.get("probe_only_heldout") or 0) - 2 * pairs) + [[0, 0]] * pairs)
    n_dev = int(d["dev_reference_tasks"]) + int(d.get("probe_only_dev") or 0)
    tag = sorted(params.items()) if held_params == params else (sorted(params.items()), sorted(held_params.items()))
    rng = random.Random(f"{ctx['seed']}|lid2iut|{rp}|{n_dev}|{len(layout)}|{tag}|{shift}")
    draws: dict[str, list[tuple[float, float] | None]] = {f: [] for f in params}
    for _ in range(ctx["sims"]):
        for f, (_acc_f, mc, sc, lam, mult) in params.items():
            _acc_h, mc_h, sc_h, lam_h, _mult_h = held_params[f]
            dy, dn = [], []
            for _t in range(n_dev):
                n = _poisson(rng, lam * rp)
                if n:
                    dy.append(_binom(rng, _expit(mc + rng.gauss(0, sc)), n))
                    dn.append(n)
            hy, hn = [], []
            for cl in layout:
                w = [rng.gauss(0, sc_h) for _ in cl]
                units = [(x, 1.0) for x in w] + ([(statistics.fmean(w), mult.get(len(cl), float(len(cl))))] if len(cl) > 1 else [])
                ys = ns = 0
                for x, k in units:
                    n = _poisson(rng, lam_h * rp * k)
                    ys += _binom(rng, _expit(mc_h + x + shift), n)
                    ns += n
                if ns:
                    hy.append(ys)
                    hn.append(ns)
            dv, hv = _ratio_var(dy, dn), _ratio_var(hy, hn)
            draws[f].append((hv[0] - dv[0], math.sqrt(dv[1] + hv[1])) if dv and hv else None)
    out: dict[str, Any] = {"test": "intersection-union of one-sided non-inferiority tests, cluster-robust SE (delta method)",
                           "margin": margin, "dev_tasks": n_dev, "heldout_clusters": len(layout), "probe_replicates": rp,
                           "shift": shift, "families": {}}
    for f, (acc_f, mc, sc, lam, _m) in params.items():
        ok = [x for x in draws[f] if x is not None]
        out["families"][f] = {"accuracy": acc_f, "icc": float(a["probe"][f]["icc"]), "subcalls_per_task_replicate": lam,
                              "icc_heldout": float(a["probe"][f].get("icc_heldout") if a["probe"][f].get("icc_heldout") is not None
                                                   else a["probe"][f]["icc"]),
                              "true_difference": _r(logitnormal_moments(held_params[f][1] + shift, held_params[f][2])[0] - acc_f),
                              "mean_se": _r(statistics.fmean(s_ for _, s_ in ok)) if ok else None}
    df = min(n_dev, len(layout)) - 1
    out["t_df"] = df
    for k, al in alphas.items():
        z = gate.t_quantile(1 - al, df)  # as `noninferiority_p`: Student's t on the smaller side's clusters
        rej = {f: [x is not None and x[0] - z * x[1] > -margin for x in draws[f]] for f in params}
        for f in params:
            out["families"][f][f"noninferiority_power_{k}"] = _r(sum(rej[f]) / ctx["sims"])
            out["families"][f][f"margin_80_{k}"] = _r(quantile(sorted(z * x[1] - x[0] for x in draws[f] if x is not None),
                                                                a["power"]))
        out[f"iut_power_{k}"] = _r(sum(1 for i in range(ctx["sims"]) if all(rej[f][i] for f in params)) / ctx["sims"])
    return out


def _t_test_greater(vals: Sequence[float], null: float = 0.0) -> float:
    """One-sided one-sample t-test p (the analysis uses the exact sign-flip; the t test stands in for speed)."""
    k = len(vals)
    if k < 2:
        return 1.0
    sd = statistics.stdev(vals)
    if sd <= 0:
        return 0.0 if statistics.fmean(vals) > null else 1.0
    return 1 - gate._t_cdf((statistics.fmean(vals) - null) / (sd / math.sqrt(k)), k - 1)


def _power_lid5_probe(ctx: Mapping[str, Any]) -> dict[str, Any]:
    """Bounded - unbounded probe accuracy per held-out task (both localities on the same inputs), cluster means,
    one-sided test; the unbounded locality lowers the logit by delta plus a task-specific N(0, s_u) interaction."""
    a, alphas, rp = ctx["a"], ctx["alphas"], ctx["rp"]
    acc, mc, sc, lam, mult = _probe_params(a, "micro")
    s_u = float(a["probe"]["locality_interaction_sd_logit"])
    layout = _cluster_layout(ctx["panel"])
    rows = []
    for delta in (0.0, 0.1, 0.2, 0.3, 0.45, 0.6, 0.8, 1.0):
        rng = random.Random(f"{ctx['seed']}|lid5p|{rp}|{delta}")
        ps_, eff = [], []
        for _ in range(ctx["sims"]):
            vals, true = [], []
            for cl in layout:
                w = [rng.gauss(0, sc) for _ in cl]
                units = [(x, 1.0) for x in w] + ([(statistics.fmean(w), mult.get(len(cl), float(len(cl))))] if len(cl) > 1 else [])
                diffs = []
                for x, k in units:
                    pb, pu = _expit(mc + x), _expit(mc + x - delta + rng.gauss(0, s_u))
                    nb, nu = _poisson(rng, lam * rp * k), _poisson(rng, lam * rp * k)
                    if nb and nu:
                        diffs.append(_binom(rng, pb, nb) / nb - _binom(rng, pu, nu) / nu)
                        true.append(pb - pu)
                if diffs:
                    vals.append(statistics.fmean(diffs))
            ps_.append(_t_test_greater(vals))
            eff.append(statistics.fmean(true) if true else 0.0)
        rows.append({"logit_drop": delta, "mean_effect": statistics.fmean(eff),
                     **{f"power_{k}": sum(1 for p in ps_ if p <= al + 1e-12) / ctx["sims"] for k, al in alphas.items()}})
    return {"test": "one-sided test of per-cluster mean damage (t approximation of the exact sign-flip)",
            "clusters": len(layout), "probe_replicates": rp, "effect": "bounded - unbounded probe sub-call accuracy",
            "grid": [{k: _r(v) for k, v in row.items()} for row in rows],
            **{f"mde_{k}": _r(_interp_mde([(row["mean_effect"], row[f"power_{k}"]) for row in rows], a["power"])) for k in alphas}}


def _power_cgm(ctx: Mapping[str, Any], *, bounded_iters: int = 1000) -> dict[str, Any]:
    """CG-M non-inferiority with no true difference: per composite cluster (the panel's, DEV's and the probe-only
    panel's pairs, `cgm_probe_only_pairs`), the mean over constituents of (found in the composite's decomposition - found as a single task), each from the triage
    replicates; constituent recall logit-normal (task SD), the composite context adds an N(0, composite SD) logit
    perturbation. The analysis test: Gaffke's bounded-mean test on [-1, 1] (`bounded_mean_test`; power at the margin
    and the margin with 80% power from its lower confidence bound, `bounded_iters` Dirichlet draws per data set);
    the t approximation of the sign-flip (the earlier test) is reported beside it."""
    a, alphas, rp = ctx["a"], ctx["alphas"], ctx["rp_cgm"]
    c = a["cgm"]
    m_r, _ = fit_logitnormal(float(c["recall"]), s=float(c["task_sd_logit"]))
    extra = int(a["design"].get("cgm_probe_only_pairs") or 0)
    sizes = ([2] * ctx["panel"]["pairs"] + [3] * ctx["panel"]["triples"] + [2] * int(a["design"]["dev_composites"])
             + [2] * extra)
    margin = float(c["margin"])
    rng = random.Random(f"{ctx['seed']}|cgm|{rp}" + (f"|pairs{extra}" if extra else ""))
    sims = []
    lcbs: dict[str, list[float]] = {k: [] for k in alphas}
    for _ in range(ctx["sims"]):
        vals = []
        for k in sizes:
            ds = []
            for _j in range(k):
                z = rng.gauss(0, float(c["task_sd_logit"]))
                ps, pc = _expit(m_r + z), _expit(m_r + z + rng.gauss(0, float(c["composite_sd_logit"])))
                ds.append(_binom(rng, pc, rp) / rp - _binom(rng, ps, rp) / rp)
            vals.append(statistics.fmean(ds))
        sims.append((statistics.fmean(vals), statistics.stdev(vals) / math.sqrt(len(vals))))
        ts = []
        for _b in range(bounded_iters):
            e = [rng.expovariate(1.0) for _ in range(len(vals) + 1)]
            ts.append((sum(w * v for w, v in zip(e, vals)) - e[-1]) / sum(e))
        ts.sort()
        for k, al in alphas.items():
            lcbs[k].append(quantile(ts, al))
    out: dict[str, Any] = {"test": "Gaffke bounded-mean test on cluster values in [-1, 1] (non-inferiority at the margin)",
                           "composite_clusters": len(sizes), "probe_replicates": rp, "margin": margin,
                           "true_mean_difference": _r(statistics.fmean(e for e, _ in sims)), "sign_flip_t_approximation": {}}
    for k, al in alphas.items():
        out[f"power_at_margin_{k}"] = _r(sum(1 for lb in lcbs[k] if lb > -margin) / len(sims))
        out[f"margin_80_{k}"] = _r(quantile(sorted(-lb for lb in lcbs[k]), a["power"]))
        t = gate.t_quantile(1 - al, len(sizes) - 1)
        out["sign_flip_t_approximation"][f"power_at_margin_{k}"] = _r(sum(1 for e, s in sims if s > 0 and (e + margin) / s > t) / len(sims))
    return out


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
    out: dict[str, Any] = {"test": "one-sided non-inferiority, normal approximation with Student's t critical values "
                                   "(k - 1 df, k the smaller side's clusters)", "heldout_clusters": n_h, "dev_tasks": n_d,
                           "se": _r(se), "margin": m, "true_difference": 0.0,
                           "note": "held-out composites are assumed not to shift prefix similarity; any shift lowers power"}
    for k, al in alphas.items():
        crit = gate.t_quantile(1 - al, min(n_h, n_d) - 1)
        out[f"power_at_margin_{k}"] = _r(nd.cdf(m / se - crit))
        out[f"margin_80_{k}"] = _r((crit + nd.inv_cdf(a["power"])) * se)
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
    from r runs and B = sub-call error measured IN PROBE MODE from Poisson(lambda x probe replicates) sub-calls at the
    arm's locality; drop = beta_A A + beta_B B + e with both TRUE partial correlations equal to rho; OLS with
    cluster-robust SEs, intersection-union of one-sided t tests."""
    a, alphas, r, rp = ctx["a"], ctx["alphas"], ctx["r"], ctx["rp"]
    c = a["lid3b"]
    acc, _mc, _sc, lam, _mult = _probe_params(a, "micro")
    icc = float(a["probe"]["micro"]["icc"])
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
                        n = _poisson(rng, lam * rp)
                        if not n:
                            continue
                        b_hat = _binom(rng, b_true, n) / n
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
    reliability = sd_b ** 2 / (sd_b ** 2 + acc * (1 - acc) / (lam * rp))
    return {"test": "intersection-union of one-sided cluster-robust t tests (beta_A > 0, beta_B > 0)", "clusters": len(layout),
            "measurement": f"B from Poisson({lam} x {rp}) probe sub-calls per cell; reliability of B about {reliability:.2f}",
            "grid": [{k: _r(v) for k, v in row.items()} for row in rows_out],
            **{f"mde_{k}": _r(_interp_mde([(row["rho_true"], row[f"power_{k}"]) for row in rows_out], a["power"])) for k in alphas}}


def write_power(path: Path = POWER_PATH, *, sims: int = 300, seed: int = LE.DEFAULT_SEED) -> dict[str, Any]:
    res = power_simulation(sims=sims, seed=seed)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(_jsonable(res), indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return res

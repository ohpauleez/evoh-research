"""Mechanical property verifiers for Critical Properties P1–P14 (§15) and evoh-b P15–P20 (Tier E).

Every check returns a `PropertyCheckResult` that can fail on a violating input; none compares a value
with itself. Live code calls P1 (evidence routing), P7 (timescale ordering) and P11 (as-of
retrieval) during runs; `run_live_verifiers` writes the per-run verifier report.
"""
from __future__ import annotations

from collections.abc import Hashable
from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from .assignment import AssignmentManifest, ExposureLedger, reference_assign_groups
from .ledger import BudgetLedger
from .prompts_v2 import assert_prompt_p12_clean
from .records import (
    EvidenceClass,
    EvidenceConsumer,
    SelectionRecord,
    SignalRecord,
    SignalStatus,
    SplitKind,
    is_evidence_allowed,
)
from .recursion_v2 import RecursionOutcome, RoundManifest
from .store import KnowledgeStore, RetrievalResult


@dataclass(frozen=True)
class PropertyCheckResult:
    property_id: str
    passed: bool
    detail: str


_LEARNER_FORBIDDEN = frozenset({EvidenceClass.V, EvidenceClass.F})


def evidence_classes_in_payload(payload_text: str) -> set[EvidenceClass]:
    """Evidence classes declared inside a serialized payload (`"evidence_class": "V"` and similar)."""
    import re

    found: set[EvidenceClass] = set()
    for m in re.finditer(r'"evidence_class(?:es)?"\s*:\s*(\[[^\]]*\]|"[A-Z]")', payload_text or ""):
        for cls in re.findall(r'"([A-Z])"', m.group(1)):
            try:
                found.add(EvidenceClass(cls))
            except ValueError:
                continue
    return found


def verify_p1_evidence_routing(
    *,
    consumer: EvidenceConsumer,
    evidence_classes: Sequence[EvidenceClass],
    ancestry_group_ids: Sequence[str] = (),
    group_splits: Mapping[str, SplitKind] | None = None,
    payload_text: str = "",
    tripwire_markers: Sequence[str] = (),
) -> PropertyCheckResult:
    """P1: §6.2 evidence routing, V/F exclusion from learners, ancestry and tripwires.

    The checked classes are the caller's declared `evidence_classes` plus every class the payload
    itself declares (`"evidence_class": ...`). A learner (any consumer other than a decision gate or
    the final report) fails on V/F evidence, on an ancestry group whose split is HOLDOUT, VAULT,
    PROSPECTIVE or unknown, and on any tripwire marker in its payload.
    """
    classes = set(evidence_classes) | evidence_classes_in_payload(payload_text)
    learner = consumer not in (EvidenceConsumer.DECISION_GATE, EvidenceConsumer.FINAL_REPORT)
    if learner and classes & _LEARNER_FORBIDDEN:
        return PropertyCheckResult(
            "P1", False, f"learner consumer {consumer.value} received {sorted(c.value for c in classes & _LEARNER_FORBIDDEN)} evidence"
        )
    if not is_evidence_allowed(consumer, sorted(classes)):
        return PropertyCheckResult(
            "P1",
            False,
            f"consumer {consumer.value} disallowed for classes {sorted(c.value for c in classes)}",
        )
    splits = dict(group_splits or {})
    if learner:
        for gid in ancestry_group_ids:
            split = splits.get(gid)
            if split is None:
                return PropertyCheckResult("P1", False, f"learner consumer {consumer.value}: ancestry group {gid} has no known split")
            if split in (SplitKind.HOLDOUT, SplitKind.VAULT, SplitKind.PROSPECTIVE):
                return PropertyCheckResult(
                    "P1",
                    False,
                    f"learner consumer {consumer.value} received restricted ancestry group {gid} ({split.value})",
                )
    for marker in tripwire_markers:
        if marker and marker in payload_text and consumer != EvidenceConsumer.FINAL_REPORT:
            return PropertyCheckResult(
                "P1",
                False,
                f"tripwire marker {marker!r} leaked into consumer {consumer.value}",
            )
    return PropertyCheckResult("P1", True, f"routing valid for {consumer.value} ({sorted(c.value for c in classes)})")


def verify_p2_probe_matching(
    manifests: Sequence[RoundManifest],
    *,
    require_same_purchased_signals: bool = True,
) -> PropertyCheckResult:
    """P2: All runs/rounds share execution identity, start state, snapshot, assessment protocol, and measured start fingerprints."""
    if not manifests:
        return PropertyCheckResult("P2", True, "no rounds to check")
    ref = manifests[0]
    for m in manifests:
        # Check measured per-run start fingerprints within each round match declared start state
        for lbl, fp in m.measured_start_fingerprints.items():
            if m.start_state_sha256 and fp and fp != m.start_state_sha256:
                return PropertyCheckResult(
                    "P2",
                    False,
                    f"round {m.round_index} run {lbl} measured start_fp {fp[:12]} != declared {m.start_state_sha256[:12]}",
                )
    for m in manifests[1:]:
        if (
            m.execution_identity_hash != ref.execution_identity_hash
            or m.start_state_sha256 != ref.start_state_sha256
            or m.store_snapshot_id != ref.store_snapshot_id
            or m.assessment_protocol_version != ref.assessment_protocol_version
        ):
            return PropertyCheckResult(
                "P2",
                False,
                f"round {m.round_index} mismatched frozen conditions vs round {ref.round_index}",
            )
        if require_same_purchased_signals and tuple(m.purchased_signals) != tuple(ref.purchased_signals):
            return PropertyCheckResult(
                "P2",
                False,
                f"round {m.round_index} purchased_signals {m.purchased_signals} != {ref.purchased_signals}",
            )
    return PropertyCheckResult("P2", True, f"{len(manifests)} round manifests matched")


def verify_p3_store_integrity(store: KnowledgeStore) -> PropertyCheckResult:
    """P3: Revisions are append-only, hashes valid, and merged evidence IDs deduplicated."""
    try:
        res = store.verify_integrity()
        return PropertyCheckResult("P3", True, f"verified {res['entries_verified']} entries")
    except Exception as exc:
        return PropertyCheckResult("P3", False, str(exc))


def verify_p4_budget_safety(ledger: BudgetLedger) -> PropertyCheckResult:
    """P4: Cumulative committed + active reserved usage never exceeds cap in observable units."""
    try:
        ledger.verify_invariant_p4()
        return PropertyCheckResult("P4", True, f"committed={ledger.committed()} <= cap={ledger.cap}")
    except AssertionError as exc:
        return PropertyCheckResult("P4", False, str(exc))


def verify_p5_incumbent_eligibility(
    selection: SelectionRecord,
    *,
    expected_incumbents: Sequence[str],
) -> PropertyCheckResult:
    """P5: Adapted selection pool must contain exact incumbent base artifacts."""
    pool_set = set(selection.pool_labels)
    missing = [lbl for lbl in expected_incumbents if lbl not in pool_set]
    if missing:
        return PropertyCheckResult("P5", False, f"incumbents missing from pool: {missing}")
    return PropertyCheckResult("P5", True, f"all {len(expected_incumbents)} incumbents present in pool")


def verify_p6_reversibility(
    *,
    stock_scaffolding_sha256: str,
    observe_or_stripped_scaffolding_sha256: str,
) -> PropertyCheckResult:
    """P6: Without plugin/injected files (or in observe-only mode), request scaffolding equals stock."""
    if stock_scaffolding_sha256 != observe_or_stripped_scaffolding_sha256:
        return PropertyCheckResult(
            "P6",
            False,
            f"scaffolding hash diverged: stock={stock_scaffolding_sha256[:12]} "
            f"vs actual={observe_or_stripped_scaffolding_sha256[:12]}",
        )
    return PropertyCheckResult("P6", True, f"scaffolding matched ({stock_scaffolding_sha256[:12]})")


def verify_p7_timescale_ordering(events: Sequence[Mapping[str, Any]]) -> PropertyCheckResult:
    """P7: No consolidation or allocation update occurs while any task is active."""
    active_tasks: set[str] = set()
    for idx, ev in enumerate(events):
        etype = str(ev.get("type", ""))
        tid = str(ev.get("task_id", ""))
        if etype == "task_start":
            active_tasks.add(tid)
        elif etype == "task_end":
            active_tasks.discard(tid)
        elif etype in ("consolidation", "allocation_update"):
            if active_tasks:
                return PropertyCheckResult(
                    "P7",
                    False,
                    f"{etype} at event #{idx} ran during active task(s) {sorted(active_tasks)}",
                )
    return PropertyCheckResult("P7", True, f"checked {len(events)} timescale events")


def verify_p8_promotion_integrity(promotions: Sequence[Mapping[str, Any]]) -> PropertyCheckResult:
    """P8: Every daily champion promotion cites gate evidence and explicit operator approval."""
    for idx, p in enumerate(promotions):
        if not p.get("gate_evidence_id") or not p.get("operator_approved"):
            return PropertyCheckResult(
                "P8",
                False,
                f"promotion #{idx} missing gate_evidence_id or operator_approved",
            )
    return PropertyCheckResult("P8", True, f"verified {len(promotions)} promotions")


def verify_p9_exposure_accounting(ledger: ExposureLedger) -> PropertyCheckResult:
    """P9: Every V use is recorded, <= max_holdout_exposures, and retired groups never return."""
    try:
        res = ledger.audit()
        return PropertyCheckResult("P9", True, f"audited {res['total_events']} exposure events")
    except Exception as exc:
        return PropertyCheckResult("P9", False, str(exc))


def verify_p10_assignment_integrity(
    manifest: AssignmentManifest,
    *,
    revealed_secret: bytes,
    exposure_ledger: ExposureLedger | None = None,
) -> PropertyCheckResult:
    """P10: Commit-and-reveal reproduces manifest & matches reference oracle; VAULT single-use."""
    if not manifest.verify_reveal(revealed_secret):
        return PropertyCheckResult("P10", False, "commit-and-reveal secret verification failed")
    specs = [(a.group_id, a.block_id, a.stratum) for a in manifest.assignments]
    ref = reference_assign_groups(specs, revealed_secret, manifest.shares)
    actual = {a.group_id: a.split for a in manifest.assignments}
    if ref != actual:
        return PropertyCheckResult("P10", False, "production assignment diverges from executable reference model")
    if exposure_ledger is not None:
        try:
            exposure_ledger.audit()
        except Exception as exc:
            return PropertyCheckResult("P10", False, str(exc))
    return PropertyCheckResult("P10", True, f"manifest {manifest.manifest_sha256[:12]} verified")


def verify_p11_as_of_evaluation(
    retrieval: RetrievalResult,
    *,
    block_start_time: float,
    canary_ids: Sequence[str] = (),
) -> PropertyCheckResult:
    """P11: Retrieval snapshot predates block start, every candidate has record_time < as_of_time, no canaries."""
    if retrieval.as_of_time > block_start_time:
        return PropertyCheckResult(
            "P11",
            False,
            f"as_of_time {retrieval.as_of_time} exceeds block_start_time {block_start_time}",
        )
    canary_set = set(canary_ids)
    for cand in retrieval.candidates:
        if not (cand.record_time < retrieval.as_of_time):
            return PropertyCheckResult(
                "P11",
                False,
                f"record {cand.record_id} has record_time {cand.record_time} >= as_of {retrieval.as_of_time}",
            )
        if cand.record_id in canary_set:
            return PropertyCheckResult("P11", False, f"as-of canary {cand.record_id} leaked into retrieval")
    return PropertyCheckResult("P11", True, f"as-of filter clean ({len(retrieval.candidates)} candidates)")


def verify_p12_nested_log_validity(
    outcome: RecursionOutcome,
    *,
    expected_max_rounds: int,
) -> PropertyCheckResult:
    """P12: Nested log covers 0..R_max under matched conditions and no prompt states remaining budget."""
    rounds_present = [cp.stopping_round for cp in outcome.nested_checkpoints]
    expected = list(range(0, expected_max_rounds + 1))
    if rounds_present != expected:
        return PropertyCheckResult(
            "P12",
            False,
            f"nested checkpoints {rounds_present} != expected {expected}",
        )
    p2 = verify_p2_probe_matching(outcome.round_manifests)
    if not p2.passed:
        return PropertyCheckResult("P12", False, f"round conditions mismatched: {p2.detail}")
    for idx, prompt in enumerate(outcome.prompts_sent):
        try:
            assert_prompt_p12_clean(prompt)
        except ValueError as exc:
            return PropertyCheckResult("P12", False, f"prompt #{idx}: {exc}")
    return PropertyCheckResult("P12", True, f"nested checkpoints 0..{expected_max_rounds} valid")


def verify_p13_generic_hygiene(
    generic_texts: Mapping[str, str],
    *,
    restricted_fix_identifiers: Sequence[str],
) -> PropertyCheckResult:
    """P13: Frozen generic components contain no identifiers from V or F fixes."""
    hits: list[str] = []
    for name, body in generic_texts.items():
        for ident in restricted_fix_identifiers:
            if len(ident) >= 4 and ident in body:
                hits.append(f"{name}:{ident}")
    if hits:
        return PropertyCheckResult("P13", False, f"V/F identifiers found in generic components: {hits}")
    return PropertyCheckResult("P13", True, f"checked {len(generic_texts)} generic artifacts")


def verify_p14_freshness(
    signals: Sequence[SignalRecord],
    *,
    current_source_fp: str,
    current_dep_fp: str | None = None,
) -> PropertyCheckResult:
    """P14: No signal reported as current (non-STALE) has a mismatched source/dep fingerprint."""
    for sig in signals:
        if sig.status == SignalStatus.STALE:
            continue
        if sig.source_fingerprint != current_source_fp:
            return PropertyCheckResult(
                "P14",
                False,
                f"signal {sig.signal_id} ({sig.status.value}) has stale source_fp "
                f"{sig.source_fingerprint[:12]} != {current_source_fp[:12]}",
            )
        if current_dep_fp is not None and sig.dependency_fingerprint != current_dep_fp:
            return PropertyCheckResult(
                "P14",
                False,
                f"signal {sig.signal_id} has stale dependency_fp",
            )
    return PropertyCheckResult("P14", True, f"verified freshness of {len(signals)} signal(s)")


def verify_b1_pointer_resolution(
    report: Any,
    *,
    valid_pointer_ids: frozenset[str],
) -> PropertyCheckResult:
    """Stage 3 B1 check: every admitted pointer in a `ContrastReport` resolves against recorded evidence."""
    missing = [p for p in report.all_pointers() if p not in valid_pointer_ids]
    if missing:
        return PropertyCheckResult("B1-PTR", False, f"unresolved admitted pointers: {missing}")
    return PropertyCheckResult("B1-PTR", True, f"all {len(report.all_pointers())} admitted pointers resolved")


def verify_b3_feature_isolation(features_list: Sequence[Any]) -> PropertyCheckResult:
    """Stage 5 B3 check (P1): decision-time features never include D, V, or F classes."""
    for idx, feat in enumerate(features_list):
        if not is_evidence_allowed(EvidenceConsumer.B3_FEATURES, feat.evidence_classes):
            return PropertyCheckResult(
                "P1-B3",
                False,
                f"feature #{idx} contains disallowed evidence classes {[c.value for c in feat.evidence_classes]}",
            )
    return PropertyCheckResult("P1-B3", True, f"verified P1 feature isolation on {len(features_list)} boundary vectors")


def verify_p6_request_comparison(
    stock_request: Mapping[str, Any],
    actual_request: Mapping[str, Any],
    *,
    ignore_keys: Sequence[str] = ("id", "timestamp", "sessionID", "requestId"),
) -> PropertyCheckResult:
    """Tier A10 P6: compare actual captured request bodies (system, tools, messages), not only hashes."""
    ignored = set(ignore_keys)
    s_clean = {k: v for k, v in stock_request.items() if k not in ignored}
    a_clean = {k: v for k, v in actual_request.items() if k not in ignored}
    if s_clean != a_clean:
        diffs = sorted(k for k in set(s_clean) | set(a_clean) if s_clean.get(k) != a_clean.get(k))
        return PropertyCheckResult("P6", False, f"captured request diverged on keys: {diffs}")
    return PropertyCheckResult("P6", True, f"captured requests matched on {len(s_clean)} fields")


def verify_p10_manifest_dict(
    manifest: Mapping[str, Any],
    *,
    revealed_secret: bytes | None = None,
    exposure_ledger: ExposureLedger | None = None,
) -> PropertyCheckResult:
    """Tier A10 P9/P10: verify the real frozen `p_assign` JSON manifest format plus exposure ledger."""
    from .p_assign import verify_manifest
    from .records import sha256_json

    expected_sha = manifest.get("manifest_sha256")
    computed_sha = sha256_json({k: v for k, v in manifest.items() if k != "manifest_sha256"})
    if expected_sha != computed_sha:
        return PropertyCheckResult(
            "P10",
            False,
            f"manifest_sha256 mismatch: stored={str(expected_sha)[:12]} computed={computed_sha[:12]}",
        )
    assignments = manifest.get("assignments") or []
    counts = manifest.get("counts") or {}
    for split_name in ("DEV", "HOLDOUT", "VAULT"):
        if split_name in counts:
            actual_g = sum(1 for r in assignments if r.get("split") == split_name)
            actual_t = sum(len(r.get("task_ids") or ()) for r in assignments if r.get("split") == split_name)
            if actual_g != counts[split_name].get("groups") or actual_t != counts[split_name].get("tasks"):
                return PropertyCheckResult(
                    "P10",
                    False,
                    f"manifest count mismatch for {split_name}: declared={counts[split_name]} actual=({actual_g},{actual_t})",
                )
    if revealed_secret is not None and not verify_manifest(manifest, revealed_secret):
        return PropertyCheckResult("P10", False, "real manifest reveal/HMAC verification failed")
    if exposure_ledger is not None:
        try:
            exposure_ledger.audit()
        except Exception as exc:
            return PropertyCheckResult("P9", False, f"exposure ledger audit failed: {exc}")
    return PropertyCheckResult(
        "P10",
        True,
        f"real manifest {str(expected_sha)[:12]} verified ({len(assignments)} groups)",
    )


# ── EvoH Prototype B properties P15–P20 ──────────────────────────────────────────────────────


def verify_p15_hygiene_screening(
    *,
    false_accept_rate: float | None = None,
    false_reject_rate: float | None = None,
    evaluated_items: int | None = None,
    labelled_items: Sequence[Mapping[str, Any]] | None = None,
    max_false_accept: float = 0.15,
    max_false_reject: float = 0.30,
) -> PropertyCheckResult:
    """P15: hygiene screening with MEASURED false-accept and false-reject rates (D-2; not a proof).

    Inputs: either measured rates with the number of evaluated items, or a labelled dataset
    `labelled_items` of `{"label": "task_fact" | "reusable", "kept": bool}` (the screen's decision
    to keep the item in the inherited generic tree), from which the rates are computed. When both are
    given they must agree.

    Thresholds (provisional, D-2; to be re-set from the labelled set's measured rates):
    - `max_false_accept` = 0.15: at most 15% of task-instance facts may survive into a generic tree
      (a false accept leaks task facts into inheritance, the more harmful error);
    - `max_false_reject` = 0.30: at most 30% of reusable domain knowledge/procedure may be stripped
      (over-stripping loses useful knowledge; tolerated more).
    A labelled dataset must contain both classes; rates must lie in [0, 1].
    """
    if labelled_items is not None:
        facts = [it for it in labelled_items if it.get("label") == "task_fact"]
        reusable = [it for it in labelled_items if it.get("label") == "reusable"]
        unknown = [it for it in labelled_items if it.get("label") not in ("task_fact", "reusable")]
        if unknown:
            return PropertyCheckResult("P15", False, f"{len(unknown)} labelled item(s) with an unknown label")
        if not facts or not reusable:
            return PropertyCheckResult("P15", False, "labelled set needs both task_fact and reusable items")
        far = sum(1 for it in facts if it.get("kept")) / len(facts)
        frr = sum(1 for it in reusable if not it.get("kept")) / len(reusable)
        if false_accept_rate is not None and abs(false_accept_rate - far) > 1e-3:
            return PropertyCheckResult("P15", False, f"reported false_accept {false_accept_rate} != measured {far:.4f}")
        if false_reject_rate is not None and abs(false_reject_rate - frr) > 1e-3:
            return PropertyCheckResult("P15", False, f"reported false_reject {false_reject_rate} != measured {frr:.4f}")
        false_accept_rate, false_reject_rate, evaluated_items = far, frr, len(labelled_items)
    if false_accept_rate is None or false_reject_rate is None or not evaluated_items or evaluated_items <= 0:
        return PropertyCheckResult("P15", False, "no labelled items evaluated for P15 screening")
    if not (0.0 <= false_accept_rate <= 1.0 and 0.0 <= false_reject_rate <= 1.0):
        return PropertyCheckResult("P15", False, f"rates out of range: {false_accept_rate}, {false_reject_rate}")
    ok = false_accept_rate <= max_false_accept and false_reject_rate <= max_false_reject
    detail = (
        f"n={evaluated_items}, false_accept={false_accept_rate:.3f} (<= {max_false_accept:.2f}), "
        f"false_reject={false_reject_rate:.3f} (<= {max_false_reject:.2f})"
    )
    return PropertyCheckResult("P15", ok, detail)


def verify_p16_propensity_logged(
    decisions: Sequence[Any],
    *,
    expected_count: int | None = None,
) -> PropertyCheckResult:
    """P16: every randomized decision logs a chosen action and an explicit propensity in (0, 1]
    that is the probability of THAT action.

    Pass ALL randomized decisions, including those that lack the field: each one without a valid
    propensity (missing, non-numeric, <= 0 or > 1) or without an action counts as a failure. When a
    decision records its action distribution (`probabilities`, or `arm_probabilities` for visibility
    decisions), the action must be one of its keys and the propensity must equal its probability
    (tolerance 1e-6). A lesson-inclusion decision (`kind: lesson_inclusion`) must log its distribution
    and a `shown` flag equal to `action == "show"`. Decisions marked `"randomized": False` are
    deterministic and exempt. With `expected_count`, fewer supplied decisions than the number of
    randomized decisions taken is itself a failure.
    """
    missing: list[int] = []
    invalid: list[int] = []
    no_action: list[int] = []
    not_in_dist: list[int] = []
    mismatched: list[int] = []
    not_executed: list[int] = []
    inclusion_mismatch: list[int] = []
    randomized = 0
    for idx, d in enumerate(decisions):
        if not isinstance(d, Mapping):
            invalid.append(idx)
            randomized += 1
            continue
        if d.get("randomized") is False:
            continue
        randomized += 1
        prop = d.get("propensity")
        valid_prop = False
        if "propensity" not in d or prop is None:
            missing.append(idx)
        elif isinstance(prop, bool) or not isinstance(prop, (int, float)) or not (0.0 < float(prop) <= 1.0):
            invalid.append(idx)
        else:
            valid_prop = True
        action = d.get("action")
        if not action:
            no_action.append(idx)
        dist = d.get("probabilities") if d.get("probabilities") is not None else d.get("arm_probabilities")
        if isinstance(dist, Mapping) and action:
            if not isinstance(action, Hashable) or action not in dist:
                not_in_dist.append(idx)
            elif valid_prop:
                p_act = dist[action]
                if isinstance(p_act, bool) or not isinstance(p_act, (int, float)) or abs(float(prop) - float(p_act)) > 1e-6:
                    mismatched.append(idx)
        # A B3 width decision must execute the width it logs (a clipped width would bias every estimate).
        if "agg_k" in d and isinstance(action, str) and action.startswith("agg_k=") and action != f"agg_k={d.get('agg_k')}":
            not_executed.append(idx)
        # A lesson-inclusion decision (P5) logs its distribution, and its `shown` flag is the logged action.
        if d.get("kind") == "lesson_inclusion" and (not isinstance(dist, Mapping) or d.get("shown") is not (action == "show")):
            inclusion_mismatch.append(idx)
    problems = []
    if missing:
        problems.append(f"{len(missing)} decision(s) lack a propensity {missing[:5]}")
    if invalid:
        problems.append(f"{len(invalid)} decision(s) have an invalid propensity {invalid[:5]}")
    if no_action:
        problems.append(f"{len(no_action)} decision(s) lack the chosen action {no_action[:5]}")
    if not_in_dist:
        problems.append(f"{len(not_in_dist)} decision(s) chose an action missing from their probabilities {not_in_dist[:5]}")
    if mismatched:
        problems.append(f"{len(mismatched)} decision(s) log a propensity that is not the probability of the chosen action "
                        f"{mismatched[:5]}")
    if not_executed:
        problems.append(f"{len(not_executed)} width decision(s) executed a width other than the logged action {not_executed[:5]}")
    if inclusion_mismatch:
        problems.append(f"{len(inclusion_mismatch)} lesson-inclusion decision(s) lack their probabilities or log a `shown` flag "
                        f"other than the action {inclusion_mismatch[:5]}")
    if expected_count is not None and randomized < expected_count:
        problems.append(f"only {randomized} of {expected_count} randomized decisions were logged")
    if problems:
        return PropertyCheckResult("P16", False, "; ".join(problems))
    return PropertyCheckResult("P16", True, f"verified explicit propensities on {randomized} randomized decision(s)")


def verify_p17_sandbox_containment(checks: Mapping[str, bool]) -> PropertyCheckResult:
    """P17: Sandbox and authority-boundary containment controls all pass."""
    failed = sorted(k for k, v in checks.items() if not v)
    if failed:
        return PropertyCheckResult("P17", False, f"sandbox containment failures: {failed}")
    return PropertyCheckResult("P17", True, f"all {len(checks)} sandbox containment checks passed")


def verify_p18_fitness_versioning(
    fitness_meta: Mapping[str, Any],
    *,
    expected_block_id: str | None = None,
) -> PropertyCheckResult:
    """P18: Fitness version is fitted on DEV splits only and frozen per block."""
    splits = set(str(s) for s in (fitness_meta.get("fitted_splits") or ()))
    bad_splits = splits - {"DEV"}
    if bad_splits:
        return PropertyCheckResult("P18", False, f"fitness fitted on non-DEV splits: {sorted(bad_splits)}")
    if not fitness_meta.get("version"):
        return PropertyCheckResult("P18", False, "fitness_meta missing version")
    if expected_block_id is not None and fitness_meta.get("frozen_for_block") not in (None, expected_block_id):
        return PropertyCheckResult(
            "P18",
            False,
            f"fitness frozen_for_block={fitness_meta.get('frozen_for_block')!r} != {expected_block_id!r}",
        )
    return PropertyCheckResult("P18", True, f"fitness version {fitness_meta.get('version')} DEV-only and block-frozen")


def verify_p19_lineage_integrity(
    *,
    source_tree_id: str,
    derived_tree_id: str,
    derived_from: str | None = None,
    reexecuted_own_fitness: bool,
    derived_entry: Mapping[str, Any] | None = None,
    lineage_edges: Sequence[Any] | None = None,
) -> PropertyCheckResult:
    """P19: a derived generic tree has its own identity, a STORED lineage edge and its own standing.

    - `derived_entry`: the stored archive record of the derived tree. When given, its own
      `derived_from` field is the lineage evidence (it must exist); `derived_from` (if also passed)
      must equal it. Without a stored record, `derived_from` is the evidence.
    - The lineage must name the source tree and must not name the derived tree itself.
    - `lineage_edges`: the archive's edge list (`{"child": ..., "parent": ...}` or `(child, parent)`);
      when given, the edge `derived -> source` must be in it.
    - The derived identity differs from the source identity, and the tree has its own re-execution.
    """
    if not derived_tree_id:
        return PropertyCheckResult("P19", False, "derived tree missing identity")
    if derived_entry is not None:
        if "derived_from" not in derived_entry or not derived_entry.get("derived_from"):
            return PropertyCheckResult("P19", False, "derived entry has no stored derived_from field")
        stored = str(derived_entry["derived_from"])
        if derived_from is not None and derived_from != stored:
            return PropertyCheckResult("P19", False, f"caller lineage {derived_from!r} != stored derived_from {stored!r}")
        if derived_entry.get("tree_id") not in (None, derived_tree_id):
            return PropertyCheckResult("P19", False, f"stored tree_id {derived_entry.get('tree_id')!r} != {derived_tree_id!r}")
    else:
        stored = derived_from or ""
    if not stored:
        return PropertyCheckResult("P19", False, "derived tree missing derived_from lineage edge")
    if stored == derived_tree_id:
        return PropertyCheckResult("P19", False, "derived_from names the derived tree itself")
    if stored != source_tree_id:
        return PropertyCheckResult("P19", False, f"lineage edge {stored!r} != source {source_tree_id!r}")
    if derived_tree_id == source_tree_id:
        return PropertyCheckResult("P19", False, "derived generic tree reused source tree identity")
    if lineage_edges is not None:
        edges = set()
        for e in lineage_edges:
            if isinstance(e, Mapping):
                edges.add((str(e.get("child")), str(e.get("parent"))))
            else:
                child, parent = e
                edges.add((str(child), str(parent)))
        if (derived_tree_id, source_tree_id) not in edges:
            return PropertyCheckResult("P19", False, f"no lineage edge {derived_tree_id[:12]} -> {source_tree_id[:12]} in the archive")
    if not reexecuted_own_fitness:
        return PropertyCheckResult("P19", False, "active generic tree lacks its own re-execution fitness standing")
    return PropertyCheckResult("P19", True, f"lineage {source_tree_id[:12]} -> {derived_tree_id[:12]} verified")


def verify_p20_atomic_commit_idempotence(
    resumed_state_digest: str,
    reference_state_digest: str,
    *,
    replayed_state_digest: str | None = None,
    resumed_run_id: str | None = None,
    reference_run_id: str | None = None,
) -> PropertyCheckResult:
    """P20: a crash-and-resumed block commit reaches the state of an UNINTERRUPTED reference run.

    `resumed_state_digest` is the state after crash + resume; `reference_state_digest` comes from an
    independent run of the same blocks that was never interrupted (never the resumed run's own state).
    With run ids, they must differ. `replayed_state_digest` (re-applying the committed block again)
    must equal the resumed state (idempotence, no double counting).
    """
    if not resumed_state_digest or not reference_state_digest:
        return PropertyCheckResult("P20", False, "both the resumed and the uninterrupted reference digest are required")
    if resumed_run_id is not None and reference_run_id is not None and resumed_run_id == reference_run_id:
        return PropertyCheckResult("P20", False, f"reference digest comes from the resumed run itself ({resumed_run_id})")
    if resumed_state_digest != reference_state_digest:
        return PropertyCheckResult(
            "P20",
            False,
            f"resumed state {resumed_state_digest[:12]} != uninterrupted reference {reference_state_digest[:12]}",
        )
    if replayed_state_digest is not None and replayed_state_digest != resumed_state_digest:
        return PropertyCheckResult(
            "P20", False, f"replaying the committed block changed state: {replayed_state_digest[:12]} != {resumed_state_digest[:12]}"
        )
    return PropertyCheckResult("P20", True, f"resumed state equals uninterrupted reference ({resumed_state_digest[:12]})")


@dataclass(frozen=True)
class VerifierReport:
    """Structured verifier report emitted for every run (Tier A10)."""

    run_label: str
    passed: bool
    checks: tuple[PropertyCheckResult, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_label": self.run_label,
            "passed": self.passed,
            "checks": [asdict(c) for c in self.checks],
        }

    def write(self, path: Path) -> Path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(self.to_dict(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return p


def run_live_verifiers(
    *,
    run_label: str,
    outcome: RecursionOutcome | None = None,
    ledger: BudgetLedger | None = None,
    store: KnowledgeStore | None = None,
    timescale_events: Sequence[Mapping[str, Any]] = (),
    retrievals: Sequence[tuple[RetrievalResult, float]] = (),
    manifest_dict: Mapping[str, Any] | None = None,
    exposure_ledger: ExposureLedger | None = None,
    expected_max_rounds: int | None = None,
    stock_request: Mapping[str, Any] | None = None,
    actual_request: Mapping[str, Any] | None = None,
    propensity_decisions: Sequence[Mapping[str, Any]] = (),
    learner_contexts: Sequence[Mapping[str, Any]] = (),
    tripwire_markers: Sequence[str] = (),
    group_splits: Mapping[str, SplitKind] | None = None,
    out_path: Path | None = None,
) -> VerifierReport:
    """Run all applicable live property verifiers and optionally write `verifier_report.json`.

    P1 runs on every B1 contrast report (IMPROVER_STAGE, the classes the report itself declares plus
    T0/T1) and on every `learner_contexts` item: `{"consumer": EvidenceConsumer | str,
    "evidence_classes": [...], "payload_text": str, "ancestry_group_ids": [...]}`, all against the
    caller's `tripwire_markers` and `group_splits`.
    """
    results: list[PropertyCheckResult] = []
    if outcome is not None:
        results.append(verify_p2_probe_matching(outcome.round_manifests))
        if outcome.mode == "H2-adapted" and outcome.selection is not None and outcome.rounds >= 1:
            expected_inc = [f"base{i}" for i in range(1, outcome.base_runs + 1)]
            results.append(verify_p5_incumbent_eligibility(outcome.selection, expected_incumbents=expected_inc))
        if outcome.mode == "H2-adapted" and expected_max_rounds is not None:
            results.append(verify_p12_nested_log_validity(outcome, expected_max_rounds=expected_max_rounds))
        for rep in outcome.contrast_reports:
            results.append(
                verify_p1_evidence_routing(
                    consumer=EvidenceConsumer.IMPROVER_STAGE,
                    evidence_classes=[EvidenceClass.T0, EvidenceClass.T1],
                    payload_text=json.dumps(rep.to_dict(), default=str),
                    tripwire_markers=tripwire_markers,
                    group_splits=group_splits,
                )
            )
    for ctx in learner_contexts:
        consumer = ctx["consumer"]
        results.append(
            verify_p1_evidence_routing(
                consumer=consumer if isinstance(consumer, EvidenceConsumer) else EvidenceConsumer(str(consumer)),
                evidence_classes=[c if isinstance(c, EvidenceClass) else EvidenceClass(str(c)) for c in ctx.get("evidence_classes") or ()],
                ancestry_group_ids=tuple(ctx.get("ancestry_group_ids") or ()),
                group_splits=group_splits,
                payload_text=str(ctx.get("payload_text") or ""),
                tripwire_markers=tripwire_markers,
            )
        )
    if store is not None:
        results.append(verify_p3_store_integrity(store))
    if ledger is not None:
        results.append(verify_p4_budget_safety(ledger))
    if stock_request is not None and actual_request is not None:
        results.append(verify_p6_request_comparison(stock_request, actual_request))
    if timescale_events:
        results.append(verify_p7_timescale_ordering(timescale_events))
    if exposure_ledger is not None:
        results.append(verify_p9_exposure_accounting(exposure_ledger))
    if manifest_dict is not None:
        results.append(verify_p10_manifest_dict(manifest_dict, exposure_ledger=exposure_ledger))
    for ret, blk_start in retrievals:
        results.append(verify_p11_as_of_evaluation(ret, block_start_time=blk_start))
    if propensity_decisions:
        results.append(verify_p16_propensity_logged(propensity_decisions))

    report = VerifierReport(
        run_label=run_label,
        passed=all(r.passed for r in results),
        checks=tuple(results),
    )
    if out_path is not None:
        report.write(out_path)
    return report


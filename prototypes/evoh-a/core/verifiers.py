"""Mechanical property verifiers for Critical Properties P1–P14 (§15)."""
from __future__ import annotations

from dataclasses import dataclass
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


def verify_p1_evidence_routing(
    *,
    consumer: EvidenceConsumer,
    evidence_classes: Sequence[EvidenceClass],
    ancestry_group_ids: Sequence[str] = (),
    group_splits: Mapping[str, SplitKind] = (),
    payload_text: str = "",
    tripwire_markers: Sequence[str] = (),
) -> PropertyCheckResult:
    """P1: Enforce §6.2 evidence routing matrix, V/F ancestry exclusion from learners, and tripwires."""
    if not is_evidence_allowed(consumer, evidence_classes):
        return PropertyCheckResult(
            "P1",
            False,
            f"consumer {consumer.value} disallowed for classes {[c.value for c in evidence_classes]}",
        )
    if consumer not in (EvidenceConsumer.DECISION_GATE, EvidenceConsumer.FINAL_REPORT):
        for gid in ancestry_group_ids:
            split = group_splits.get(gid)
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
    return PropertyCheckResult("P1", True, f"routing valid for {consumer.value}")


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


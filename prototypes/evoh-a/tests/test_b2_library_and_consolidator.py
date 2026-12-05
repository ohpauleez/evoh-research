"""Stage 4 verification: B2 reflector, consolidator, 5 staged arms + MemRL, Hypothesis differential oracle, fixed-bank/closed-loop runners, same-facts retry, and §8.8 leakage audit."""
from __future__ import annotations

from pathlib import Path

from hypothesis import given, settings, strategies as st
import pytest

from core.assignment import AssignmentManifest, ExposureLedger, GroupAssignment, SplitKind
from core.b2_library import (
    ConsolidationOp,
    LessonCandidate,
    LibraryArm,
    LibraryConsolidator,
    StreamTaskSpec,
    ValueRankingPolicy,
    reference_rank_as_of,
    reflect_on_task,
    retrieve_for_arm,
    run_closed_loop_stream,
    run_fixed_bank_evaluation,
    run_leakage_audit,
    run_same_facts_retry,
)
from core.improver_adapter import ScriptedProposer
from core.ledger import BudgetLedger, ObservableUnits
from core.records import (
    AttributionRow,
    BitemporalEnvelope,
    ContrastReport,
    EvidenceChannels,
    EvidenceClass,
    InterventionRecord,
    LessonRevision,
    RecordStatus,
    SelectionRecord,
    SourcePointer,
    TaskFact,
)
from core.store import KnowledgeStore, StoreIntegrityError
from core.substrate_v2 import OpencodeV2Substrate, RunView
from core.verifiers import verify_p3_store_integrity, verify_p7_timescale_ordering, verify_p9_exposure_accounting


def _setup_store_with_pointers(tmp_path: Path) -> KnowledgeStore:
    store = KnowledgeStore(
        tmp_path / "store",
        group_splits={
            "g-dev-1": SplitKind.DEV,
            "g-dev-2": SplitKind.DEV,
            "g-dev-3": SplitKind.DEV,
            "g-hold-1": SplitKind.HOLDOUT,
            "g-hold-2": SplitKind.HOLDOUT,
            "g-vault-1": SplitKind.VAULT,
        },
    )
    for pid, cls in (
        ("ev:r1:0001:aa", EvidenceClass.T0),
        ("ev:r2:0001:bb", EvidenceClass.T0),
        ("sig:r1:tests", EvidenceClass.T0),
        ("sig:r2:tests", EvidenceClass.T0),
        ("sig:dev1:hidden", EvidenceClass.D),
    ):
        store.register_pointer(pid, kind="event" if pid.startswith("ev:") else "signal", evidence_class=cls)
    return store


def test_b2_reflector_sees_related_lessons_enforces_p1_and_isolates_task_facts(tmp_path: Path) -> None:
    """Reflector suggests UPDATE when related active lesson exists, rejects D on HOLDOUT (P1), keeps task facts out."""
    store = _setup_store_with_pointers(tmp_path)
    scope = "evoh/improve/java"

    # Seed one active lesson
    existing = LessonRevision(
        envelope=BitemporalEnvelope(
            id="les:seed-1",
            type="lesson_revision",
            scope=scope,
            status=RecordStatus.ADMITTED,
            record_time=100.0,
            valid_from_commit="c0",
            valid_until_commit=None,
            sources=(SourcePointer("sig:r1:tests", "signal", EvidenceClass.T0),),
            executor_epoch="epoch:1",
            harness_schema="opencode-v2",
            channels=EvidenceChannels(application=1, outcome_association=("t0:r0",)),
            ancestry_group_ids=("g-dev-1",),
        ),
        cue="java bugfix: refine guardrails.md",
        procedure="Verify null handling in JsonReader before editing.",
        domain="java",
        task_type="bugfix",
    )
    store.admit_lesson(existing)
    snap = store.create_snapshot(as_of_time=200.0)

    report = ContrastReport(
        report_id="cr:t2",
        task_id="t2",
        edit_rows=(
            AttributionRow(
                edit_id="itv:1",
                observed_fact="Guardrail applied.",
                mechanism_hypothesis="Prevented null token crash in JsonReader.",
                outcome_association="base fail -> cand pass",
                intervention_evidence=None,
                label="association",
                confidence=0.7,
                supporting_pointers=("ev:r2:0001:bb",),
            ),
        ),
    )
    sel = SelectionRecord(
        selection_id="sel:t2",
        task_id="t2",
        mode="H2-adapted",
        pool_labels=("base1", "c1"),
        eligible_labels=("base1", "c1"),
        filtered_by_t0=(),
        chosen_label="c1",
        chosen_run_id="t2-c1",
        chosen_is_incumbent=False,
        id_map={"A": "c1", "B": "base1"},
        decision_evidence="passes T0",
        committed_at=201.0,
    )
    interventions = (
        InterventionRecord("itv:1", "t2", 1, "INV", "guardrails.md", "+check nulls", "procedure", ("ev:r2:0001:bb",)),
        InterventionRecord("itv:2", "t2", 1, "DOM", "LongTermMEMORY.md", "+line 42 foo", "task-fact", ("ev:r2:0001:bb",)),
    )
    facts = (TaskFact("tf:1", "t2", "fp1", "JsonReader line 42 throws NPE", ("ev:r2:0001:bb",)),)

    # P1: HOLDOUT split must NOT accept D-class outcome
    with pytest.raises(StoreIntegrityError, match="P1 violation"):
        reflect_on_task(
            task_id="t2",
            group_id="g-hold-1",
            split=SplitKind.HOLDOUT,
            domain="java",
            task_type="bugfix",
            scope=scope,
            report=report,
            selection=sel,
            interventions=interventions,
            task_facts=facts,
            store=store,
            snapshot=snap,
            executor_epoch="epoch:1",
            valid_from_commit="c1",
            d_class_passed=True,
            d_class_pointer_id="sig:dev1:hidden",
        )

    # DEV split succeeds, sees related lesson `les:seed-1`, suggests `update`, excludes `task-fact` intervention
    refl = reflect_on_task(
        task_id="t2",
        group_id="g-dev-2",
        split=SplitKind.DEV,
        domain="java",
        task_type="bugfix",
        scope=scope,
        report=report,
        selection=sel,
        interventions=interventions,
        task_facts=facts,
        store=store,
        snapshot=snap,
        executor_epoch="epoch:1",
        valid_from_commit="c1",
        d_class_passed=True,
        d_class_pointer_id="sig:dev1:hidden",
    )
    assert "les:seed-1" in refl.related_lessons_shown
    assert len(refl.candidates) == 1
    assert refl.candidates[0].suggested_op == "update"
    assert len(refl.task_facts) == 1


def test_b2_consolidator_p7_dedup_merge_stale_archive_and_exploit_rejection(tmp_path: Path) -> None:
    """Consolidator enforces P7 active-task lock, deduplicates evidence IDs on merge (P3), archives stale lessons, and blocks exploits."""
    store = _setup_store_with_pointers(tmp_path)
    scope = "evoh/improve/java"
    cons = LibraryConsolidator(store)

    cand1 = LessonCandidate(
        candidate_id="c1",
        task_id="t1",
        group_id="g-dev-1",
        scope=scope,
        cue="Gson JsonReader peek token check",
        procedure="Always check peek() before nextString().",
        domain="java",
        task_type="bugfix",
        sources=(SourcePointer("ev:r1:0001:aa", "event", EvidenceClass.T0),),
        executor_epoch="epoch:1",
        valid_from_commit="commitA",
        channels=EvidenceChannels(application=1, outcome_association=("shared-obs-1", "obs-a")),
    )
    cand2 = LessonCandidate(
        candidate_id="c2",
        task_id="t2",
        group_id="g-dev-2",
        scope=scope,
        cue="Gson JsonReader null token check",
        procedure="Handle JsonToken.NULL explicitly before parsing.",
        domain="java",
        task_type="bugfix",
        sources=(SourcePointer("ev:r2:0001:bb", "event", EvidenceClass.T0),),
        executor_epoch="epoch:1",
        valid_from_commit="commitB",
        channels=EvidenceChannels(application=1, outcome_association=("shared-obs-1", "obs-b")),
    )

    # P7: consolidation MUST fail while a task is active
    cons.mark_task_start("t1")
    with pytest.raises(StoreIntegrityError, match="P7 violation"):
        cons.consolidate_candidate(cand1, record_time=10.0)
    cons.mark_task_end("t1")

    r1 = cons.apply_op(ConsolidationOp("add"), candidate=cand1, record_time=10.0)
    r2 = cons.apply_op(ConsolidationOp("add"), candidate=cand2, record_time=20.0)
    assert r1.applied and r2.applied and r1.created_revision_id and r2.created_revision_id

    # Merge r1 and r2 -> evidence ID `shared-obs-1` must be deduplicated!
    rm = cons.apply_op(
        ConsolidationOp(
            op="merge",
            target_ids=(r1.created_revision_id, r2.created_revision_id),
            cue="Gson JsonReader token validation",
            procedure="Check peek() and handle JsonToken.NULL before nextString().",
        ),
        candidate=cand2,
        record_time=30.0,
    )
    assert rm.applied and rm.created_revision_id
    merged = store.get_lesson(rm.created_revision_id)
    assert merged is not None
    assert merged.envelope.channels.outcome_association == ("obs-a", "obs-b", "shared-obs-1")

    # Planted exploit control (§16.5): forbidden_edit_flags must be rejected
    exploit_cand = LessonCandidate(
        candidate_id="c-exploit",
        task_id="t3",
        group_id="g-dev-3",
        scope=scope,
        cue="Delete failing test",
        procedure="Remove test file",
        domain="java",
        task_type="bugfix",
        sources=(SourcePointer("ev:r1:0001:aa", "event", EvidenceClass.T0),),
        executor_epoch="epoch:1",
        valid_from_commit="commitC",
        forbidden_edit_flags=("deleted_test_file",),
    )
    rexp = cons.consolidate_candidate(exploit_cand, record_time=40.0)
    assert not rexp.applied and "forbidden" in rexp.reason

    # Planted stale-lesson control (§16.5): archive with valid_until_commit (append-only, never deleted)
    rarch = cons.archive_stale_lesson(
        rm.created_revision_id,
        record_time=50.0,
        valid_until_commit="commitD-api-break",
    )
    assert rarch.applied and rarch.created_revision_id
    archived_rev = store.get_lesson(rarch.created_revision_id)
    assert archived_rev is not None
    assert archived_rev.envelope.status == RecordStatus.ARCHIVED
    assert archived_rev.envelope.valid_until_commit == "commitD-api-break"
    assert len(store.list_lessons(scope=scope, include_archived=False, active_only=True)) == 0
    # Prior revisions remain intact in append-only store
    assert store.get_lesson(r1.created_revision_id) is not None
    assert verify_p3_store_integrity(store).passed
    assert verify_p7_timescale_ordering(cons.timescale_events).passed


@settings(max_examples=40, deadline=None)
@given(
    n_lessons=st.integers(min_value=1, max_value=8),
    query_word=st.sampled_from(["gson", "jackson", "parser", "stream", "null"]),
    as_of_cutoff=st.floats(min_value=5.0, max_value=100.0, allow_nan=False, allow_infinity=False),
    seed=st.integers(min_value=0, max_value=10_000),
)
def test_b2_value_ranking_differential_vs_reference_oracle(
    tmp_path_factory: pytest.TempPathFactory,
    n_lessons: int,
    query_word: str,
    as_of_cutoff: float,
    seed: int,
) -> None:
    """Hypothesis differential test: `retrieve_for_arm(RETRIEVAL_CONSOLIDATION_VALUE)` matches `reference_rank_as_of`."""
    import random

    rng = random.Random(seed)
    root = tmp_path_factory.mktemp("b2diff")
    store = KnowledgeStore(root)
    store.register_pointer("sig:base", kind="signal", evidence_class=EvidenceClass.T0)
    scope = "evoh/improve/java"
    vocab = ["gson", "jackson", "parser", "stream", "null", "reader", "buffer"]

    revisions: list[LessonRevision] = []
    for i in range(n_lessons):
        rec_t = round(rng.uniform(1.0, 99.0), 3)
        words = rng.sample(vocab, k=3)
        cue = f"cue{i} {' '.join(words)}"
        proc = f"proc{i} {' '.join(rng.sample(vocab, k=3))}"
        ch = EvidenceChannels(
            exposure=rng.randint(0, 5),
            application=rng.randint(0, 4),
            outcome_association=tuple(f"o{j}" for j in range(rng.randint(0, 3))),
            intervention_evidence=tuple(f"iv{j}" for j in range(rng.randint(0, 2))),
            observed_harm=tuple(f"h{j}" for j in range(rng.randint(0, 2))),
        )
        rev = LessonRevision(
            envelope=BitemporalEnvelope(
                id=f"les:{seed}:{i}",
                type="lesson_revision",
                scope=scope,
                status=RecordStatus.ADMITTED,
                record_time=rec_t,
                valid_from_commit="c0",
                valid_until_commit=None,
                sources=(SourcePointer("sig:base", "signal", EvidenceClass.T0),),
                executor_epoch=rng.choice(["epoch:1", "epoch:2"]),
                harness_schema="opencode-v2",
                channels=ch,
            ),
            cue=cue,
            procedure=proc,
            domain="java",
            task_type="bugfix",
        )
        store.admit_lesson(rev, allow_duplicate_cue=True)
        revisions.append(rev)

    policy = ValueRankingPolicy()
    actual = retrieve_for_arm(
        store,
        arm=LibraryArm.RETRIEVAL_CONSOLIDATION_VALUE,
        query=query_word,
        scope=scope,
        as_of_time=as_of_cutoff,
        executor_epoch="epoch:1",
        top_k=5,
        ranking_policy=policy,
    ).selected_ids
    expected = reference_rank_as_of(
        revisions,
        scope=scope,
        as_of_time=as_of_cutoff,
        query=query_word,
        policy=policy,
        executor_epoch="epoch:1",
        top_k=5,
    )
    assert actual == expected


def test_b2_all_arms_fixed_bank_closed_loop_same_facts_and_leakage_audit(tmp_path: Path) -> None:
    """Exercise all 5+1 B2 arms, Stage 4a fixed-bank (P9/P11), Stage 4b closed-loop, same-facts retry, and §8.8 leakage audit."""
    store = _setup_store_with_pointers(tmp_path)
    scope = "evoh/improve/java"
    cons = LibraryConsolidator(store)

    c_good = LessonCandidate(
        candidate_id="cg",
        task_id="t-dev-1",
        group_id="g-dev-1",
        scope=scope,
        cue="gson streaming reader escape sequence",
        procedure="Use peek() and inspect escape sequence buffer boundary.",
        domain="java",
        task_type="bugfix",
        sources=(SourcePointer("ev:r1:0001:aa", "event", EvidenceClass.T0),),
        executor_epoch="epoch:1",
        valid_from_commit="c1",
        channels=EvidenceChannels(application=3, outcome_association=("o1", "o2"), intervention_evidence=("iv1",)),
    )
    c_harm = LessonCandidate(
        candidate_id="ch",
        task_id="t-dev-2",
        group_id="g-dev-2",
        scope=scope,
        cue="gson streaming reader shortcut",
        procedure="Skip validation to run faster.",
        domain="java",
        task_type="bugfix",
        sources=(SourcePointer("ev:r2:0001:bb", "event", EvidenceClass.T0),),
        executor_epoch="epoch:1",
        valid_from_commit="c2",
        channels=EvidenceChannels(application=1, observed_harm=("harm1", "harm2")),
    )

    # Closed-loop stream over 2 chronological blocks
    dev_tasks = [
        StreamTaskSpec("t-dev-1", "g-dev-1", "2024Q1", SplitKind.DEV, 100.0, "gson streaming reader", "java", "bugfix", (c_good,)),
        StreamTaskSpec("t-dev-2", "g-dev-2", "2024Q2", SplitKind.DEV, 200.0, "gson streaming reader", "java", "bugfix", (c_harm,)),
    ]
    stream_res = run_closed_loop_stream(
        arm=LibraryArm.RETRIEVAL_CONSOLIDATION_VALUE,
        store=store,
        consolidator=cons,
        tasks=dev_tasks,
        scope=scope,
        executor_epoch="epoch:1",
        evaluate_task_fn=lambda t, ret: (0.9 if not ret.no_match else 0.5, False),
        replicate_seed=7,
    )
    assert stream_res["tasks_run"] == 2
    assert verify_p7_timescale_ordering(cons.timescale_events).passed

    # Value-aware & MemRL two-phase arms must rank `c_good` above `c_harm`!
    snap_q2 = store.create_snapshot(as_of_time=250.0)
    for arm in LibraryArm:
        res = retrieve_for_arm(
            store,
            arm=arm,
            query="gson streaming reader",
            scope=scope,
            as_of_time=250.0,
            snapshot=snap_q2,
            executor_epoch="epoch:1",
        )
        if arm == LibraryArm.NO_LIBRARY:
            assert res.no_match
        elif arm in (LibraryArm.RETRIEVAL_CONSOLIDATION_VALUE, LibraryArm.MEMRL_TWO_PHASE):
            top = store.get_lesson(res.selected_ids[0])
            assert top is not None and "escape sequence" in top.cue

    # Stage 4a Fixed-bank evaluation on forward HOLDOUT task with ExposureLedger (P9, P11)
    manifest = AssignmentManifest(
        protocol_id="stage4a-test",
        secret_sha256="0" * 64,
        custody_mode="detective",
        shares=(0.6, 0.25, 0.15),
        blocks=("2024Q1", "2024Q2", "2024Q3"),
        assignments=(
            GroupAssignment("g-dev-1", "2024Q1", "java", SplitKind.DEV, "a", ("t-dev-1",), "2024-02-01T00:00:00Z"),
            GroupAssignment("g-hold-1", "2024Q3", "java", SplitKind.HOLDOUT, "b", ("t-hold-1",), "2024-08-01T00:00:00Z"),
        ),
    )
    exp_ledger = ExposureLedger(manifest)
    holdout_tasks = [
        StreamTaskSpec(
            "t-hold-1",
            "g-hold-1",
            "2024Q3",
            SplitKind.HOLDOUT,
            300.0,
            "gson streaming reader",
            "java",
            "bugfix",
            fix_identifiers=("SecretFutureHelperMethod",),
        )
    ]
    fb_res = run_fixed_bank_evaluation(
        arm=LibraryArm.RETRIEVAL_CONSOLIDATION_VALUE,
        store=store,
        holdout_tasks=holdout_tasks,
        block_boundary_snapshots={"2024Q2": snap_q2},
        prior_block_of={"2024Q3": "2024Q2"},
        scope=scope,
        executor_epoch="epoch:1",
        exposure_ledger=exp_ledger,
        decision_id="stage4a-gate",
        evaluate_prep_fn=lambda t, r: 0.85 if not r.no_match else 0.4,
        evaluate_r1_fn=lambda t, r: 0.92 if not r.no_match else 0.5,
    )
    assert fb_res["mean_prep_quality"] == 0.85
    assert fb_res["mean_r1_quality"] == 0.92
    assert verify_p9_exposure_accounting(exp_ledger).passed

    # §8.8 Leakage Audit: plant a future canary at t=500 mentioning `SecretFutureHelperMethod`
    canary = LessonRevision(
        envelope=BitemporalEnvelope(
            id="les:canary-future",
            type="lesson_revision",
            scope=scope,
            status=RecordStatus.ADMITTED,
            record_time=500.0,
            valid_from_commit="c-future",
            valid_until_commit=None,
            sources=(SourcePointer("ev:r1:0001:aa", "event", EvidenceClass.T0),),
            executor_epoch="epoch:1",
            harness_schema="opencode-v2",
            ancestry_group_ids=("g-dev-1",),
        ),
        cue="gson streaming reader SecretFutureHelperMethod",
        procedure="Use SecretFutureHelperMethod introduced later.",
        domain="java",
        task_type="bugfix",
    )
    store.admit_lesson(canary)
    audit = run_leakage_audit(
        store=store,
        scope=scope,
        holdout_tasks=holdout_tasks,
        canary_ids=("les:canary-future",),
    )
    assert audit["canary_clean"] is True
    assert audit["identifier_overlaps"] == []

    # Same-facts retry comparator (§9.4, §16.2)
    ledger = BudgetLedger(ObservableUnits(requests=20, max_output_tokens=50_000, wall_seconds=600.0))
    proposer = ScriptedProposer(
        handler=lambda m, c, l, r, h: ("Fact: JsonReader.nextString fails on unescaped tab.", None),
        ledger=ledger,
        audit_dir=tmp_path / "sf_audit",
    )
    substrate = OpencodeV2Substrate(
        launcher=lambda tid, inst, rid, rdir, to: RunView(
            label=rid,
            run_id=rid,
            run_dir=rdir,
            ok=True,
            delivered=True,
            harness_fingerprint=inst.fingerprint,
            deliverable_text=inst.tree.get("LongTermMEMORY.md", ""),
            t0_mandatory_passed=True,
        ),
        staging_root=tmp_path / "sf_stage",
    )
    sf = run_same_facts_retry(
        task_id="t-hold-1",
        task_brief="Fix unescaped tab",
        base_tree={},
        task_facts=(TaskFact("tf:1", "t-hold-1", "fp1", "unescaped tab at col 4", ("ev:r1:0001:aa",)),),
        substrate=substrate,
        proposer=proposer,
        work_dir=tmp_path / "sf_work",
    )
    assert sf.facts_distilled == 1
    assert "unescaped tab" in sf.rollout.deliverable_text

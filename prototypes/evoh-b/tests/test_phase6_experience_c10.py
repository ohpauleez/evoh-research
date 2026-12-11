"""Phase 6 L1 tests: managed heuristic experience bank, Phase 4 store re-folding, loop guard, and C10 lifecycle."""
from __future__ import annotations

from pathlib import Path

import pytest

from core.b2_library import LessonCandidate, LibraryConsolidator
from core.c10_checks import C10LifecycleController, C10Policy, RequiredCheck, validate_c10_policy
from core.executor_state import ExecutorSession, SessionSettings
from core.experience_bank import (
    ManagedExperienceBank,
    build_feature_retrieval_query,
    check_loop_guard,
    refold_phase4_store,
)
from core.records import EvidenceChannels, EvidenceClass, SourcePointer
from core.registry import REPO_ROOT


def test_phase6_l1_experience_bank_channels_pruning_retrieval_and_loop_guard(tmp_path: Path) -> None:
    bank = ManagedExperienceBank(
        tmp_path / "bank",
        scope="evoh/exec/gson",
        active_cap=4,
        max_lesson_chars=300,
        prune_min_exposures=3,
        prune_min_applications=2,
        prune_value_threshold=0.35,
    )
    cons = LibraryConsolidator(bank.backend.store, require_pointers=False)
    ids: list[str] = []
    cues = [
        "gson number parsing overflow handling",
        "jsonwriter null value serialization contract",
        "reflection type adapter generic bounds",
        "date format locale timezone strictness",
        "collection deserialization empty array behavior",
        "stream reader lenient comment skipping",
    ]
    for i, cue in enumerate(cues):
        cand = LessonCandidate(
            candidate_id=f"c-{i}",
            task_id=f"t-{i}",
            group_id=f"g-{i}",
            scope="evoh/exec/gson",
            cue=cue,
            procedure=f"Step {i}: inspect sibling overloads for {cue}. " + ("detail " * 80 if i == 0 else ""),
            domain="java",
            task_type="bugfix",
            sources=(SourcePointer(f"ev:r{i}:1:aaa", "event", EvidenceClass.T0),),
            executor_epoch="epoch:1",
            valid_from_commit=None,
            channels=EvidenceChannels(),
        )
        res = cons.consolidate_candidate(cand, record_time=10.0 + i)
        assert res.applied and res.created_revision_id
        ids.append(res.created_revision_id)

    # Record negative associations on ids[1] -> MUST NOT assign observed_harm (§2.3), WILL prune below threshold!
    for j in range(3):
        bank.record_outcome_association(ids[1], task_id=f"fail-{j}", exposed=True, applied=True, outcome_passed=False, record_time=30.0 + j)
    # Record positive associations on ids[2] across 2 distinct tasks -> promotion candidate!
    bank.record_outcome_association(ids[2], task_id="win-1", exposed=True, applied=True, outcome_passed=True, record_time=40.0)
    bank.record_outcome_association(ids[2], task_id="win-2", exposed=True, applied=True, outcome_passed=True, record_time=41.0)
    bank.record_support_decision({"task_id": "win-1", "lesson_id": ids[2], "decision": "support"})
    assert len(bank.support_decisions()) == 1

    # Prune at block end: trims oversized lesson ids[0], archives low-value ids[1], enforces active_cap=4
    pr = bank.prune_block(record_time=50.0)
    assert pr["trimmed_length"] == 1
    assert ids[1] in pr["archived_threshold"]
    assert pr["active_after"] <= 4

    # Two-phase retrieval ranks positive-association ids[2] ahead of unverified entries
    got = bank.retrieve_two_phase("reflection type adapter generic bounds", as_of_time=100.0, top_k=4)
    assert got and got[0].item_id.startswith(ids[2].split(":ch:")[0])
    assert all(len(it.procedure) <= 300 for it in got)

    # D-5 promotion candidates require >=2 positive tasks
    promos = bank.find_promotion_candidates(min_positive_tasks=2)
    assert len(promos) == 1
    assert promos[0].evidence_label == "association"
    assert len(promos[0].supporting_tasks) == 2

    # Live loop guard rejects improver lesson supported solely by its own exec lesson
    ok_bad, _ = check_loop_guard(
        improver_scope="evoh/improve/java/gson",
        candidate_sources=(SourcePointer(ids[2], "lesson", EvidenceClass.T0),),
        candidate_derived_under=(f"promo:{ids[2]}",),
        exec_lesson_ids=[ids[2]],
    )
    assert ok_bad is False
    ok_good, _ = check_loop_guard(
        improver_scope="evoh/improve/java/gson",
        candidate_sources=(
            SourcePointer(ids[2], "lesson", EvidenceClass.T0),
            SourcePointer("ev:run-win-1:4:abc", "event", EvidenceClass.T0),
        ),
        candidate_derived_under=(f"promo:{ids[2]}",),
        exec_lesson_ids=[ids[2]],
    )
    assert ok_good is True

    # B-3 feature-based query construction
    q = build_feature_retrieval_query(repository="gson", task_type="bugfix", failure_class="partial_fix", band="hard")
    assert "gson" in q and "partial fix" in q


def test_phase6_l1_refold_recorded_phase4_store(tmp_path: Path) -> None:
    p4_mem = REPO_ROOT / "work" / "evoh-p-track" / "studies" / "experience" / "arms" / "views_exp" / "r0" / "memory"
    if not p4_mem.is_dir():
        pytest.skip("recorded Phase 4 experience store not present")

    def _listing(root: Path) -> dict[str, tuple[int, int]]:
        return {p.relative_to(root).as_posix(): (p.stat().st_size, p.stat().st_mtime_ns) for p in sorted(root.rglob("*"))}

    before = _listing(p4_mem)
    # Never open recorded data in place: copy it to tmp first (opening a store takes a lock file).
    import shutil

    src_copy = tmp_path / "p4_copy"
    shutil.copytree(p4_mem, src_copy)
    report = refold_phase4_store(src_copy, tmp_path / "refolded")
    assert _listing(p4_mem) == before  # recorded data untouched
    assert report["source_active"] > 0
    assert report["active_after"] <= 24
    assert report["max_procedure_len"] <= 600
    assert report["any_creation_harm"] is False
    assert report["any_creation_application"] is False
    assert report["render_non_empty"] is True
    assert report["distinct_lineages"] == report["active_after"]
    assert report["prune"]["total_pruned"] > 0 or report["source_active"] <= 24


def test_phase6_l1_c10_policy_validation_and_lifecycle(tmp_path: Path) -> None:
    # Arbitrary command & untrusted check kind rejected
    assert validate_c10_policy({"required_checks": [{"kind": "custom_bash", "command": "rm -rf /"}]})
    assert validate_c10_policy({"required_checks": [{"kind": "compile"}], "max_continuations": 5})
    assert not validate_c10_policy({"required_checks": [{"kind": "compile"}, {"kind": "module_tests"}], "max_continuations": 1})

    state_fp = ["fp1"]
    sess = ExecutorSession(
        session_id="c10-s1",
        root=tmp_path,
        settings=SessionSettings("hybrid", False, "hybrid"),
        state_fn=lambda _: state_fp[0],
    )
    pol = C10Policy(required_checks=(RequiredCheck("compile"), RequiredCheck("module_tests")), max_continuations=1)
    ctrl = C10LifecycleController(pol)

    # 1. Targeted test only -> unmet module_tests -> continuation 1/1
    sess.observe_tool(
        tool="bash",
        status="completed",
        tool_input={"command": "mvn -o test -Dtest=FooTest"},
        output="Tests run: 2, Failures: 0, Errors: 0, Skipped: 0\nBUILD SUCCESS",
        metadata={"exit": 0},
    )
    o1 = ctrl.on_finish_requested(sess)
    assert o1.decision == "continue" and "module_tests:not_run" in o1.unmet_checks

    # 2. Still unmet on second finish_requested -> invalid_delivery (still scored, flagged incomplete)
    o2 = ctrl.on_finish_requested(sess)
    assert o2.decision == "invalid_delivery" and o2.deliverable_still_scored is True and o2.incomplete_flag is True

    # 3. Fresh full module suite passing + no pending tools -> accept!
    ctrl2 = C10LifecycleController(pol)
    sess.observe_tool(
        tool="bash",
        status="completed",
        tool_input={"command": "mvn -o -pl gson test"},
        output="Tests run: 50, Failures: 0, Errors: 0, Skipped: 0\nBUILD SUCCESS",
        metadata={"exit": 0},
    )
    # Pending background subagent still blocks accept!
    o_pend = ctrl2.on_finish_requested(sess, active_subagents=1)
    assert o_pend.decision == "continue" and "active_subagents:1" in o_pend.unmet_checks
    o_ok = ctrl2.on_finish_requested(sess, pending_tools=0, active_subagents=0)
    assert o_ok.decision == "accept" and o_ok.incomplete_flag is False

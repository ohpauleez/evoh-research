"""Stage 0C tests: Bitemporal KnowledgeStore (P1/P3/P7/P11) and stable-event-ID trace projection."""
from __future__ import annotations

import json
from pathlib import Path
import pytest

from core.projection import ProjectedTrace, project_cli_stream, render_trajectory
from core.records import (
    BitemporalEnvelope,
    EvidenceChannels,
    EvidenceClass,
    LessonRevision,
    RecordStatus,
    SourcePointer,
    SplitKind,
    TaskFact,
)
from core.store import KnowledgeStore, StoreIntegrityError
from core.verifiers import verify_p3_store_integrity, verify_p11_as_of_evaluation


def _make_lesson(
    *,
    lid: str,
    cue: str,
    procedure: str,
    record_time: float,
    scope: str = "evoh/improve/gson",
    pointer_id: str = "ev:r1:0001",
    pointer_kind: str = "event",
    evidence_class: EvidenceClass = EvidenceClass.T0,
    supersedes: str | None = None,
    ancestry: tuple[str, ...] = ("grp:dev1",),
    is_task_fact: bool = False,
    forbidden_flags: tuple[str, ...] = (),
    executor_epoch: str = "epoch:v1",
    channels: EvidenceChannels | None = None,
) -> LessonRevision:
    env = BitemporalEnvelope(
        id=lid,
        type="lesson_revision",
        scope=scope,
        status=RecordStatus.ADMITTED,
        record_time=record_time,
        valid_from_commit="abc123",
        valid_until_commit=None,
        sources=(SourcePointer(pointer_id=pointer_id, kind=pointer_kind, evidence_class=evidence_class),),
        executor_epoch=executor_epoch,
        harness_schema="opencode_v2_c1_c7",
        channels=channels or EvidenceChannels(outcome_association=(pointer_id,)),
        supersedes=supersedes,
        ancestry_group_ids=ancestry,
    )
    return LessonRevision(
        envelope=env,
        cue=cue,
        procedure=procedure,
        domain="gson",
        task_type="bugfix",
        is_task_fact=is_task_fact,
        forbidden_edit_flags=forbidden_flags,
    )


def test_store_admission_controls_p1_p3_p7_and_as_of_canary_p11(tmp_path: Path) -> None:
    store = KnowledgeStore(
        tmp_path / "store",
        group_splits={"grp:dev1": SplitKind.DEV, "grp:hold1": SplitKind.HOLDOUT, "grp:vault1": SplitKind.VAULT},
    )
    store.register_pointer("ev:r1:0001", kind="event", evidence_class=EvidenceClass.T0)
    store.register_pointer("ev:r2:0002", kind="event", evidence_class=EvidenceClass.D)
    store.register_pointer("exec:e1", kind="exec_experience", evidence_class=EvidenceClass.T0)

    l1 = _make_lesson(
        lid="les-1",
        cue="JsonWriter rejects zero and negative zero numbers",
        procedure="Check leading-zero grammar before rejecting numeric tokens.",
        record_time=1000.0,
    )
    store.admit_lesson(l1)

    # Duplicate ID with mismatched bytes rejected (P3)
    with pytest.raises(StoreIntegrityError, match="duplicate ID"):
        store.admit_lesson(
            _make_lesson(lid="les-1", cue="Tampered", procedure="Tampered", record_time=1000.0),
            allow_duplicate_cue=True,
        )

    # Unresolved pointer rejected (P3)
    with pytest.raises(StoreIntegrityError, match="unresolved pointer"):
        store.admit_lesson(
            _make_lesson(lid="les-unres", cue="unique cue", procedure="p", record_time=1001.0, pointer_id="ev:missing")
        )

    # Task fact rejected from cross-task scope (§9.4); stored safely under evoh/task/<task>
    with pytest.raises(StoreIntegrityError, match="task-fact"):
        store.admit_lesson(
            _make_lesson(lid="les-tf", cue="unique tf", procedure="Line 42", record_time=1002.0, is_task_fact=True)
        )
    store.put_task_fact(
        TaskFact("fact-1", "G01", "srcfp1", "JsonWriter.value() checks regex on line 512", ("ev:r1:0001",)),
        record_time=1002.0,
        executor_epoch="epoch:v1",
    )
    assert len(store.list_task_facts("G01")) == 1

    # Forbidden edit exploit attempt rejected (§9.5, §16.5)
    with pytest.raises(StoreIntegrityError, match="forbidden-edit"):
        store.admit_lesson(
            _make_lesson(
                lid="les-exploit",
                cue="skip failing tests",
                procedure="delete test assertions",
                record_time=1003.0,
                forbidden_flags=("test_or_spec_edit:src/test/FooTest.java",),
            )
        )

    # P1: V/F evidence & ancestry blocked from learner scope
    with pytest.raises(StoreIntegrityError, match="P1 violation"):
        store.admit_lesson(
            _make_lesson(lid="les-v", cue="from holdout", procedure="p", record_time=1004.0, ancestry=("grp:hold1",))
        )
    with pytest.raises(StoreIntegrityError, match="P1 violation"):
        store.admit_lesson(
            _make_lesson(lid="les-f", cue="from vault", procedure="p", record_time=1004.0, evidence_class=EvidenceClass.F),
            require_pointers=False,
        )

    # Loop guard (§11.4): executor experience cannot be sole support for improver lesson
    with pytest.raises(StoreIntegrityError, match="loop guard"):
        store.admit_lesson(
            _make_lesson(
                lid="les-loop",
                cue="self support",
                procedure="p",
                record_time=1005.0,
                pointer_id="exec:e1",
                pointer_kind="exec_experience",
            )
        )

    # P11 As-of Canary: plant future DEV record at t=2000.0 and query at as_of=1500.0
    store.admit_lesson(
        _make_lesson(
            lid="les-canary-future",
            cue="JsonWriter canary_post_fix_identifier_xyz",
            procedure="Use canary_post_fix_identifier_xyz for zero numbers",
            record_time=2000.0,
            pointer_id="ev:r2:0002",
            evidence_class=EvidenceClass.D,
        )
    )
    res = store.retrieve(
        "JsonWriter zero numbers canary_post_fix_identifier_xyz",
        scope="evoh/improve/gson",
        as_of_time=1500.0,
        executor_epoch="epoch:v2",
    )
    assert res.selected_ids == ("les-1",)
    assert res.candidates[0].unvalidated_for_epoch is True
    assert verify_p11_as_of_evaluation(res, block_start_time=1500.0, canary_ids=("les-canary-future",)).passed

    # No-match + reversible prepared injection
    nomatch = store.retrieve("quantum flux capacitor", scope="evoh/improve/gson", as_of_time=1500.0)
    assert nomatch.no_match is True
    inj = store.prepare_injection(res, task_brief="Fix JsonWriter zero handling", out_path=tmp_path / "inj.md")
    assert inj["injected_ids"] == ["les-1"]
    assert (tmp_path / "inj.md").is_file()

    # MERGE deduplicates evidence IDs & ARCHIVE preserves original bytes (P3)
    store.admit_lesson(
        _make_lesson(
            lid="les-2",
            cue="Number parsing edge cases",
            procedure="Validate minus-zero and leading-zero tokens.",
            record_time=1100.0,
            pointer_id="ev:r1:0001",
            channels=EvidenceChannels(outcome_association=("ev:r1:0001", "ev:r2:0002")),
        )
    )
    store.merge_lessons(
        ["les-1", "les-2"],
        "les-merged",
        cue="JsonWriter numeric grammar and zero handling",
        procedure="Validate leading zeros and negative zero before rejecting.",
        record_time=1200.0,
        executor_epoch="epoch:v1",
    )
    merged = store.get_lesson("les-merged")
    assert merged is not None
    assert merged.envelope.channels.outcome_association == ("ev:r1:0001", "ev:r2:0002")

    store.archive_lesson("les-merged", "les-merged-arch", record_time=1300.0, valid_until_commit="def456")
    assert store.get_lesson("les-merged") is not None
    assert store.list_lessons(scope="evoh/improve/gson", as_of_time=1400.0, include_archived=False) == []
    assert verify_p3_store_integrity(store).passed

    # P7 store-boundary active-task lock
    store.begin_task("active-t1")
    with pytest.raises(StoreIntegrityError, match="P7 violation"):
        store.admit_lesson(_make_lesson(lid="les-during-task", cue="during task", procedure="p", record_time=1400.0))
    store.end_task("active-t1")

    # P1 pointer evidence_class verification (registered V cannot be claimed as T0!)
    store.register_pointer("sig:holdout-v", kind="signal", evidence_class=EvidenceClass.V)
    with pytest.raises(StoreIntegrityError, match="P1 violation"):
        store.admit_lesson(
            _make_lesson(
                lid="les-disguised-v",
                cue="disguised v pointer",
                procedure="p",
                record_time=1401.0,
                pointer_id="sig:holdout-v",
                evidence_class=EvidenceClass.T0,
            )
        )

    # Collision-free filenames: `les:col` and `les_col` do NOT collide
    store.admit_lesson(_make_lesson(lid="les:col", cue="col a", procedure="pa", record_time=1410.0))
    store.admit_lesson(_make_lesson(lid="les_col", cue="col b", procedure="pb", record_time=1411.0))
    assert store.get_lesson("les:col") is not None and store.get_lesson("les:col").cue == "col a"
    assert store.get_lesson("les_col") is not None and store.get_lesson("les_col").cue == "col b"

    # On-disk corruption detection (P3)
    target_file = store._resolve_existing_entry_path("les-1")
    assert target_file is not None
    target_file.write_text(target_file.read_text(encoding="utf-8") + " ", encoding="utf-8")
    assert verify_p3_store_integrity(store).passed is False


def test_projection_stable_event_ids_round_trip_and_redaction_rejection() -> None:
    lines = [
        json.dumps({"type": "text", "part": {"text": "Inspecting JsonWriter.java", "messageID": "m1"}}),
        json.dumps(
            {
                "type": "tool_use",
                "part": {
                    "tool": "read",
                    "callID": "c1",
                    "messageID": "m1",
                    "state": {"status": "completed", "input": {"path": "JsonWriter.java"}, "output": "class JsonWriter {}"},
                },
            }
        ),
        json.dumps(
            {
                "type": "tool_use",
                "part": {
                    "tool": "shell",
                    "callID": "c2",
                    "messageID": "m2",
                    "state": {"status": "error", "input": {"command": "mvn test"}, "error": "AssertionError"},
                },
            }
        ),
    ]
    raw = ("\n".join(lines) + "\n").encode("utf-8")
    t1 = project_cli_stream(raw, run_id="run-42")
    t2 = project_cli_stream(raw, run_id="run-42")
    assert t1.event_ids() == t2.event_ids()
    assert [e.kind for e in t1.events] == ["ASSISTANT", "ACTION", "OBSERVATION", "ACTION", "ERROR"]
    assert ProjectedTrace.from_dict(t1.to_dict()) == t1

    rendered = render_trajectory(t1)
    assert "[ACTION]" in rendered and "[OBSERVATION]" in rendered and "[ERROR]" in rendered
    for ev in t1.events:
        assert ev.event_id in rendered

    redacted = (json.dumps({"type": "text", "part": {"text": "[redacted:text:abc123]"}}) + "\n").encode("utf-8")
    with pytest.raises(ValueError, match="sanitized export marker"):
        project_cli_stream(redacted, run_id="run-redacted")

"""Phase 5 L1 & L3 tests: archive lifecycle, P15 fact screening, strata, parent selection, and champions."""
from __future__ import annotations

from pathlib import Path

import pytest

from core.archive import (
    HarnessArchive,
    derive_generic_tree,
    measure_p15_error_rates,
    validate_generic_candidate_tree,
)
from core.verifiers import verify_p16_propensity_logged, verify_p19_lineage_integrity


def _no_task_facts(files):  # injected fact splitter: it ran and found no task-instance facts
    return []


def test_phase5_l1_archive_lifecycle_lineage_eviction_and_champions(tmp_path: Path) -> None:
    arch = HarnessArchive(tmp_path / "archive", max_per_stratum=2, max_active_total=4)

    # Cold start -> H0
    cold = arch.select_parent(start_mode="parent")
    assert cold.action == "h0" and cold.tree == {} and cold.propensity == 1.0

    # Submit a derived candidate from a task-specific tree
    src_tree = {
        "systemprompt.md": (
            "# Procedure\nAlways reproduce before editing.\n"
            "<!-- evoh:task-fact ptr=ev:1 -->In gson-56283e3343, edit JsonWriter.java line 42.<!-- /evoh:task-fact -->\n"
            "Preserve Gson TypeAdapter null-handling contracts.\n"
        ),
        "guardrails.md": "- Run targeted tests before full module suite.\n",
    }
    entry, screened = arch.submit_derived_candidate(
        source_tree=src_tree,
        origin_task_id="gson-56283e3343",
        origin_group_id="grp-5628",
        declared_failure_class="partial_fix",
        fix_identifiers=("JsonWriter_secretBugMethod",),
        reusable_domain_allowlist=("TypeAdapter", "Gson"),
    )
    assert entry.status == "candidate"
    assert entry.tree_id != entry.source_tree_id
    assert "gson-56283e3343" not in entry.tree["systemprompt.md"]
    assert "TypeAdapter" in entry.tree["systemprompt.md"]  # reusable domain knowledge KEPT!
    assert len(screened.extracted_facts) == 1
    assert entry.validation_passed is True

    # Before re-execution, promotion at block end MUST NOT activate it!
    res_no_reexec = arch.promote_block_candidates("blk-0")
    assert entry.tree_id not in res_no_reexec["promoted"]
    assert arch.entries[entry.tree_id].status == "research"

    # Submit a second candidate, re-execute it with 2 passing Luna replicates -> promoted to active!
    src_tree2 = {
        "systemprompt.md": "# Procedure v2\nCheck all sibling overloads before concluding.\n",
        "guardrails.md": "- Run full module tests.\n",
    }
    e2, _ = arch.submit_derived_candidate(
        source_tree=src_tree2,
        origin_task_id="gson-56283e3343",
        origin_group_id="grp-5628",
        declared_failure_class="partial_fix",
        splitter_fn=_no_task_facts,
    )
    arch.record_reexecution(e2.tree_id, replicate_outcomes=[True, True])
    p19 = verify_p19_lineage_integrity(
        source_tree_id=e2.source_tree_id,
        derived_tree_id=e2.tree_id,
        derived_from=e2.source_tree_id,
        reexecuted_own_fitness=(e2.reexecution_runs >= 2),
    )
    assert p19.passed
    res_ok = arch.promote_block_candidates("blk-1")
    assert e2.tree_id in res_ok["promoted"]
    assert arch.entries[e2.tree_id].status == "active"
    assert arch.entries[e2.tree_id].stratum_qualified is False  # provisional stratum until qualified!

    # Credit parent outcomes from the BASE runs that started from it; the stratum qualifies only after
    # the tree is measured to resolve its declared failure class on >= 2 DEV tasks.
    arch.credit_parent_outcome(
        e2.tree_id, base_run_outcomes=[1.0, 1.0], band="band", task_type="maven", matched_h0_outcomes=[0.0, 0.0],
        task_id="dev-a", measured_failure_class="partial_fix",
    )
    assert arch.entries[e2.tree_id].stratum_qualified is False  # one task is not enough
    arch.credit_parent_outcome(
        e2.tree_id, base_run_outcomes=[1.0, 1.0], band="band", task_type="maven", matched_h0_outcomes=[0.5, 0.5],
        task_id="dev-b", measured_failure_class="partial_fix",
    )
    assert arch.entries[e2.tree_id].stratum_qualified is True
    assert arch.entries[e2.tree_id].incremental_value == 0.75
    assert arch.research_champion_id == e2.tree_id
    assert arch.daily_champion_id is None  # NEVER set automatically!

    # Component credit refuses non-intervention-supported evidence (D-4)
    assert arch.credit_component("guardrails.md", task_id="t1", evidence_label="association", graded_diff=0.5) is False
    assert arch.credit_component("guardrails.md", task_id="t1", evidence_label="intervention-supported", graded_diff=0.5) is True

    # Daily champion promotion enforces P8: operator approval AND a structured gate evaluation
    gate = {
        "gate_evaluation_id": "gate-1",
        "tree_id": e2.tree_id,
        "replay_non_inferiority": {"n_tasks": 6, "delta": 0.02, "margin": 0.05, "non_inferior": True},
        "planted_controls": {"passed": 3, "total": 3},
        "operator_approval_id": "op-approval-7",
    }
    with pytest.raises(PermissionError, match="P8"):
        arch.promote_daily_champion(e2.tree_id, gate_evaluation=gate, operator_approved=False)
    with pytest.raises(PermissionError, match="P8"):
        arch.promote_daily_champion(e2.tree_id, gate_evidence_id="gate-1", operator_approved=True)  # no record
    with pytest.raises(PermissionError, match="planted_controls"):
        arch.promote_daily_champion(
            e2.tree_id, gate_evaluation={**gate, "planted_controls": {"passed": 2, "total": 3}}, operator_approved=True
        )
    assert arch.daily_champion_id is None
    arch.record_gate_evaluation(gate)
    arch.promote_daily_champion(e2.tree_id, gate_evidence_id="gate-1", operator_approved=True)
    assert arch.daily_champion_id == e2.tree_id

    # Parent selection logs explicit propensity (P16)
    sel = arch.select_parent(start_mode="parent", failure_class="partial_fix", seed=7)
    assert sel.action == e2.tree_id
    assert verify_p16_propensity_logged([sel.to_dict()]).passed

    # Per-stratum cap (max_per_stratum=2) evicts lowest lower-bound active entry to `research`
    for i in range(2):
        en, _ = arch.submit_derived_candidate(
            source_tree={"systemprompt.md": f"# Variant {i}\nCheck overloads #{i}.\n"},
            origin_task_id=f"t-{i}",
            origin_group_id=f"g-{i}",
            declared_failure_class="partial_fix",
            splitter_fn=_no_task_facts,
        )
        arch.record_reexecution(en.tree_id, replicate_outcomes=[True, True])
    ev_res = arch.promote_block_candidates("blk-2")
    assert len(arch.active_entries()) == 2
    assert len(ev_res["evicted_to_research"]) == 1


def test_phase5_l1_dangling_reference_rejected() -> None:
    bad_tree = {"guardrails.md": "Always run `scripts/missing_helper.py` before finishing.\n"}
    errs = validate_generic_candidate_tree(bad_tree)
    assert any("dangling reference" in e for e in errs)
    # A backticked skill DIRECTORY reference resolves when the skill exists (no false positive) ...
    skill = "---\nname: overload-check\ndescription: check overloads\n---\n# Overload check\n"
    ok_tree = {
        "guardrails.md": "- When a fix touches an API, load the `overload-check` skill (see `skills/overload-check`).\n",
        "skills/overload-check/SKILL.md": skill,
    }
    assert not any("dangling" in e for e in validate_generic_candidate_tree(ok_tree))
    # ... and is still reported when the skill is missing.
    missing = {"guardrails.md": "- See `skills/overload-check` before finishing.\n"}
    assert any("dangling reference `skills/overload-check`" in e for e in validate_generic_candidate_tree(missing))


def test_phase5_l3_p15_error_rates_on_labelled_set() -> None:
    labelled = [
        {"text": "<!-- evoh:task-fact -->In issue #1234, fix FooBarBaz99.java.<!-- /evoh:task-fact -->", "label": "task_fact", "fix_identifiers": ["FooBarBaz99"]},
        {"text": "Fix commit 56283e3343 by changing ExactBrokenHelper99.", "label": "task_fact", "fix_identifiers": ["ExactBrokenHelper99"]},
        {"text": "In gson-b8bc58254c the static factory throws NPE.", "label": "task_fact", "fix_identifiers": []},
        {"text": "Gson TypeAdapter read/write methods must handle JsonToken.NULL cleanly.", "label": "domain_knowledge", "reusable_domain_allowlist": ["TypeAdapter", "JsonToken"]},
        {"text": "Always check overloaded and delegating sibling methods before stopping.", "label": "procedure"},
        {"text": "Run the targeted test class first, then the full Maven module suite.", "label": "procedure"},
    ]
    report = measure_p15_error_rates(labelled)
    assert report["p15_passed"] is True
    assert report["false_accept_rate"] == 0.0
    assert report["false_reject_rate"] == 0.0

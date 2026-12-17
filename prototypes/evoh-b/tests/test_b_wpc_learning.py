"""WP-C learning-library tests: archive (D-1..D-5), experience bank (B-4), B2 library (B-3), B1 labels,
ablations and change model (B-2), B3 allocation (D-9), daily lane, and P15 on the recorded labelled set.

No live provider calls: model roles are exercised through scripted clients/functions.
"""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
from typing import Any

import pytest

from core.archive import (
    HarnessArchive,
    derive_generic_candidate,
    fix_identifiers_from_patch,
    make_luna_fact_splitter,
    validate_gate_evaluation,
    validate_generic_candidate_tree,
    write_p15_report,
)
from core.b1_analyzer import (
    DeterministicDiffAnalyzer,
    EvidenceBundle,
    FixedMapReduceAnalyzer,
    apply_ablation_results,
    plan_component_ablations,
    root_contract_text,
    validate_and_filter_report,
)
from core.b2_library import (
    NO_ENTRY,
    ConsolidationOp,
    LessonCandidate,
    LibraryConsolidator,
    build_b2_feature_query,
    consolidate_improver_block,
    record_run_evidence_channels,
    reflect_on_task,
    retrieve_improver_lessons,
)
from core.b3_allocator import (
    B3AllocationContext,
    EpsilonRandomizedB3Allocator,
    compute_b3_reward,
    ledger_cost_by_role,
)
from core.change_model import (
    build_agree_disagree_table,
    build_change_model,
    find_first_divergence,
    locate_entry_points_in_source,
    parse_unified_diff,
)
from core.config import ModelRef
from core.exec_admission import AdmissionPolicy
from core.experience_bank import (
    LEXICAL_DEDUP_LABEL,
    ManagedExperienceBank,
    RandomizedContrastDesign,
    make_luna_dedup_fn,
)
from core.projection import ProjectedTrace, TraceEvent
from core.records import (
    AttributionRow,
    ContrastReport,
    EvidenceChannels,
    EvidenceClass,
    InterventionRecord,
    SelectionRecord,
    SignalRecord,
    SignalStatus,
    SignalTag,
    SourcePointer,
    SplitKind,
)
from core.registry import REPO_ROOT
from core.rlm_runtime import GatewaySubCallBridge
from core.store import KnowledgeStore
from core.substrate_v2 import RunView

STUDY = REPO_ROOT / "work" / "evoh-a-pilot" / "author-study-20261204T230000Z"
TASKS = REPO_ROOT / "work" / "evoh-a-pilot" / "tasks"
HAND_LABELS = REPO_ROOT / "work" / "evoh-b" / "p15" / "hand_labelled_supplement.json"
LUNA = ModelRef.parse("github-copilot/gpt-6-luna#medium")


class ScriptedClient:
    """Stands in for `GatewayClient.generate_exact`; records every request."""

    def __init__(self, reply_fn):
        self.reply_fn = reply_fn
        self.calls: list[dict[str, Any]] = []

    def generate_exact(self, **kw):
        self.calls.append(kw)
        return SimpleNamespace(text=self.reply_fn(kw), cost=0.0)


def _gen_tree(text: str = "# Procedure\nReproduce before editing.\n") -> dict[str, str]:
    return {"systemprompt.md": text, "guardrails.md": "- Run the module tests before finishing.\n"}


def _no_task_facts(files):  # injected fact splitter: it ran and found no task-instance facts
    return []


def _promote(arch: HarnessArchive, src: dict[str, str], task: str, block: str, outs=(True, True), **kw):
    kw.setdefault("splitter_fn", _no_task_facts)  # strict genericity: activation needs a splitter that ran
    ent, cand = arch.submit_derived_candidate(source_tree=src, origin_task_id=task, origin_group_id=f"g-{task}",
                                              declared_failure_class=kw.pop("fc", "partial_fix"), **kw)
    arch.record_reexecution(ent.tree_id, list(outs), fitness_summary={"t0": "pass"}, cost_usd=0.04, run_ids=[f"{task}-rx1", f"{task}-rx2"])
    arch.promote_block_candidates(block)
    return arch.entries[ent.tree_id]


# ── Archive (D-1..D-5) ───────────────────────────────────────────────────────────────────────


def test_derivation_is_pure_and_registration_never_resets_an_entry(tmp_path: Path) -> None:
    src = {
        "systemprompt.md": "# Procedure\nCheck sibling overloads.\n<!-- evoh:task-fact -->JsonWriter line 42 is wrong.<!-- /evoh:task-fact -->\n",
        "guardrails.md": "- Run module tests.\n",
    }
    cand = derive_generic_candidate(src, fix_identifiers=("JsonWriter",), task_id="t1", splitter_fn=_no_task_facts)
    assert cand.tree_id.startswith("gen:") and cand.derived_from.startswith("src:") and cand.tree_id != cand.derived_from
    assert "JsonWriter" not in "".join(cand.generic_tree.values()) and len(cand.task_facts) == 1
    assert cand.valid and not list(tmp_path.iterdir())  # pure: nothing written

    arch = HarnessArchive(tmp_path / "arch")
    ent, _ = arch.submit_derived_candidate(cand, origin_task_id="t1", origin_group_id="g1", declared_failure_class="partial_fix")
    assert ent.derived_from == cand.derived_from
    arch.record_reexecution(ent.tree_id, [1.0, 1.0], fitness_summary={"t0": "pass"}, cost_usd=0.05, run_ids=["r1", "r2"])
    arch.promote_block_candidates("b0")
    arch.credit_parent_outcome(ent.tree_id, base_run_outcomes=[1.0, 0.0], task_id="dev-x", band="b", task_type="maven")
    before = arch.entries[ent.tree_id].to_dict()

    # The same generic tree derived again from ANOTHER task: provenance added, nothing reset.
    src2 = {**src, "systemprompt.md": src["systemprompt.md"].replace("line 42", "line 7")}
    ent2, cand2 = arch.submit_derived_candidate(source_tree=src2, origin_task_id="t2", origin_group_id="g2", fix_identifiers=("JsonWriter",))
    assert cand2.tree_id == ent.tree_id
    after = arch.entries[ent.tree_id]
    assert after.status == "active" and after.status == before["status"]
    assert after.reexecution_runs == 2 and after.applications == 2
    assert [d["origin_task_id"] for d in after.derivations] == ["t1", "t2"]
    # Replaying the same registration and re-execution adds nothing (P20).
    arch.submit_derived_candidate(source_tree=src2, origin_task_id="t2", origin_group_id="g2", fix_identifiers=("JsonWriter",))
    arch.record_reexecution(ent.tree_id, [1.0, 1.0], fitness_summary={"t0": "pass"}, cost_usd=0.05, run_ids=["r1", "r2"])
    assert len(arch.entries[ent.tree_id].derivations) == 2 and arch.entries[ent.tree_id].reexecution_runs == 2
    assert arch.entries[ent.tree_id].reexecution_fitness == {"t0": "pass"}


def test_lineage_parent_edges_and_children(tmp_path: Path) -> None:
    arch = HarnessArchive(tmp_path / "arch")
    a = _promote(arch, _gen_tree("# A\nCheck overloads.\n"), "ta", "b0")
    b_ent, _ = arch.submit_derived_candidate(source_tree=_gen_tree("# B\nCheck delegates too.\n"), origin_task_id="tb",
                                             origin_group_id="gb", parent_tree_id=a.tree_id)
    c_ent, _ = arch.submit_derived_candidate(source_tree=_gen_tree("# C\nCheck callers.\n"), origin_task_id="tc",
                                             origin_group_id="gc", parent_tree_id=b_ent.tree_id)
    chain = [step["tree_id"] for step in arch.lineage(c_ent.tree_id)]
    assert chain == [c_ent.tree_id, b_ent.tree_id, a.tree_id]
    assert arch.lineage(c_ent.tree_id)[0]["derived_from"].startswith("src:")
    assert arch.children(a.tree_id) == [b_ent.tree_id]
    reloaded = HarnessArchive(tmp_path / "arch")
    assert [s["tree_id"] for s in reloaded.lineage(c_ent.tree_id)] == chain


def test_promotion_needs_own_reexecution_above_threshold_and_invalid_is_retired(tmp_path: Path) -> None:
    arch = HarnessArchive(tmp_path / "arch")
    low, _ = arch.submit_derived_candidate(source_tree=_gen_tree("# Low\nX.\n"), origin_task_id="t1", origin_group_id="g1")
    arch.record_reexecution(low.tree_id, [0.0, 0.25], run_ids=["a", "b"])
    one, _ = arch.submit_derived_candidate(source_tree=_gen_tree("# One\nY.\n"), origin_task_id="t2", origin_group_id="g2")
    arch.record_reexecution(one.tree_id, [1.0], run_ids=["c"])
    bad, _ = arch.submit_derived_candidate(source_tree={"guardrails.md": "Run `scripts/missing.py` first.\n"}, origin_task_id="t3", origin_group_id="g3")
    arch.record_reexecution(bad.tree_id, [1.0, 1.0], run_ids=["d", "e"])
    res = arch.promote_block_candidates("b1")
    assert res["promoted"] == []
    assert arch.entries[low.tree_id].status == "research"  # below its own score threshold
    assert arch.entries[one.tree_id].status == "research"  # only one replicate
    assert arch.entries[bad.tree_id].status == "retired"  # invalid (dangling reference)
    with pytest.raises(ValueError):
        arch.restore_from_research(low.tree_id)  # same rule as promotion
    assert arch.promote_block_candidates("b1") == res  # idempotent per block


def test_eviction_uses_reexecution_aware_standing_and_retires_after_two_evictions(tmp_path: Path) -> None:
    arch = HarnessArchive(tmp_path / "arch", max_per_stratum=1, max_active_total=24)
    # Incumbent with weak evidence: good re-execution, but its base runs failed on two tasks.
    inc = _promote(arch, _gen_tree("# Inc\nA.\n"), "t-inc", "b0")
    arch.credit_parent_outcome(inc.tree_id, base_run_outcomes=[0.0, 0.0], task_id="d1", band="b", task_type="maven")
    arch.credit_parent_outcome(inc.tree_id, base_run_outcomes=[0.0, 0.0], task_id="d2", band="b", task_type="maven")
    fresh = _promote(arch, _gen_tree("# Fresh\nB.\n"), "t-fresh", "b1")
    # The fresh 2/2 entry stays; the weak incumbent is evicted (an applications-only bound would evict the fresh one).
    assert arch.entries[fresh.tree_id].status == "active"
    assert arch.entries[inc.tree_id].status == "research" and arch.entries[inc.tree_id].eviction_count == 1
    assert arch.standing_lower_bound(arch.entries[fresh.tree_id]) > arch.standing_lower_bound(arch.entries[inc.tree_id])

    # Restoring respects the cap; the weaker incumbent cannot displace the fresh entry.
    with pytest.raises(ValueError, match="cap"):
        arch.restore_from_research(inc.tree_id)
    with pytest.raises(ValueError, match="stands higher"):
        arch.restore_from_research(inc.tree_id, evict_if_needed=True)

    # A stronger newcomer evicts `fresh` (first eviction) ...
    strong = _promote(arch, _gen_tree("# Strong\nC.\n"), "t-strong", "b2", outs=(1.0, 1.0, 1.0, 1.0))
    assert arch.entries[strong.tree_id].status == "active" and arch.entries[fresh.tree_id].eviction_count == 1
    # ... `strong` then fails on DEV tasks, `fresh` is restored over it, and a later newcomer evicts
    # `fresh` a second time: twice-evicted entries are retired.
    for t in ("d3", "d4", "d5"):
        arch.credit_parent_outcome(strong.tree_id, base_run_outcomes=[0.0, 0.0], task_id=t, band="b", task_type="maven")
    arch.restore_from_research(fresh.tree_id, evict_if_needed=True)
    assert arch.entries[fresh.tree_id].status == "active" and arch.entries[strong.tree_id].status == "research"
    _promote(arch, _gen_tree("# Newest\nD.\n"), "t-new", "b3", outs=(1.0, 1.0, 1.0, 1.0, 1.0))
    assert arch.entries[fresh.tree_id].status == "retired" and "evicted 2 times" in arch.entries[fresh.tree_id].status_reason


def test_epoch_invalidation_retires_entries(tmp_path: Path) -> None:
    arch = HarnessArchive(tmp_path / "arch")
    e = _promote(arch, _gen_tree("# E\nA.\n"), "t1", "b0", epoch="epoch:old")
    assert arch.invalidate_epoch("epoch:old") == [e.tree_id]
    assert arch.entries[e.tree_id].status == "retired"


def test_stratum_qualification_needs_measured_resolution_on_two_dev_tasks(tmp_path: Path) -> None:
    arch = HarnessArchive(tmp_path / "arch")
    e = _promote(arch, _gen_tree(), "t0", "b0")
    tid = e.tree_id
    # Declared class echoed back with FAILING base runs: not a resolution.
    arch.credit_parent_outcome(tid, base_run_outcomes=[0.0, 0.0], task_id="d1", measured_failure_class="partial_fix")
    # Passing base runs on a task of ANOTHER measured class: not a resolution of the declared class.
    arch.credit_parent_outcome(tid, base_run_outcomes=[1.0, 1.0], task_id="d2", measured_failure_class="wrong_api")
    arch.credit_parent_outcome(tid, base_run_outcomes=[1.0, 1.0], task_id="d3", measured_failure_class="partial_fix")
    assert arch.entries[tid].stratum_qualified is False
    assert arch.credit_parent_outcome(tid, base_run_outcomes=[1.0, 1.0], task_id="d3", measured_failure_class="partial_fix") is False
    assert arch.entries[tid].applications == 6  # replay of d3 credited nothing
    arch.credit_parent_outcome(tid, base_run_outcomes=[1.0, 0.0], task_id="d4", measured_failure_class="partial_fix")
    assert arch.entries[tid].stratum_qualified is True
    assert sorted(arch.entries[tid].resolved_tasks_by_class["partial_fix"]) == ["d3", "d4"]


def test_values_are_stratum_adjusted_and_incremental_vs_matched_h0(tmp_path: Path) -> None:
    arch = HarnessArchive(tmp_path / "arch", max_per_stratum=3)
    a = _promote(arch, _gen_tree("# A\nHard-task helper.\n"), "ta", "b0")
    b = _promote(arch, _gen_tree("# B\nEasy-task helper.\n"), "tb", "b1")
    for i in range(4):
        arch.record_h0_outcomes(task_id=f"h-hard-{i}", outcomes=[0.1, 0.2], band="hard", task_type="maven")
        arch.record_h0_outcomes(task_id=f"h-easy-{i}", outcomes=[0.9, 1.0], band="easy", task_type="maven")
    for i in range(3):
        arch.credit_parent_outcome(a.tree_id, base_run_outcomes=[0.6, 0.6], band="hard", task_type="maven",
                                   matched_h0_outcomes=[0.1, 0.2], task_id=f"hard-{i}")
        arch.credit_parent_outcome(b.tree_id, base_run_outcomes=[0.8, 0.8], band="easy", task_type="maven",
                                   matched_h0_outcomes=[0.9, 1.0], task_id=f"easy-{i}")
    va, vb = arch.absolute_value(a.tree_id), arch.absolute_value(b.tree_id)
    # Raw means favour B (0.8 vs 0.6); adjusting for band difficulty reverses the order.
    assert va["adjusted_mean"] > vb["adjusted_mean"]
    assert arch.incremental_value(a.tree_id) > 0.4 > 0.0 > arch.incremental_value(b.tree_id)
    assert all(r["basis"] == "base_runs" for r in arch.entries[a.tree_id].base_outcomes)


def test_parent_selection_is_versioned_seeded_with_exact_propensities(tmp_path: Path) -> None:
    arch = HarnessArchive(tmp_path / "arch", max_per_stratum=3)
    a = _promote(arch, _gen_tree("# A\nX.\n"), "ta", "b0")
    b = _promote(arch, _gen_tree("# B\nY.\n"), "tb", "b1")
    v0 = arch.refit_parent_selection("b1")
    d1 = arch.select_parent(seed=11, failure_class="partial_fix")
    d2 = arch.select_parent(seed=11, failure_class="partial_fix")
    assert d1 == d2 and d1.selection_version == v0
    assert abs(sum(d1.probabilities.values()) - 1.0) < 1e-12
    assert d1.propensity == d1.probabilities[d1.action]
    assert d1.to_dict()["parent_selection_version"] == v0
    # Within a block, new credit does not move the frozen model ...
    arch.credit_parent_outcome(a.tree_id, base_run_outcomes=[1.0] * 6, task_id="d1")
    assert arch.select_parent(seed=11, failure_class="partial_fix").probabilities == d1.probabilities
    assert arch.parent_selection_version == v0
    # ... the block-end refit publishes a new version and new probabilities.
    v1 = arch.refit_parent_selection("b2")
    d3 = arch.select_parent(seed=11, failure_class="partial_fix")
    assert v1 != v0 and d3.selection_version == v1
    assert d3.probabilities[a.tree_id] > d1.probabilities[a.tree_id]
    assert {d.action for d in (arch.select_parent(seed=s) for s in range(40))} == {a.tree_id, b.tree_id}


def test_daily_gate_evaluation_structure_is_validated() -> None:
    good = {
        "gate_evaluation_id": "g1",
        "tree_id": "gen:0123456789abcdef",
        "replay_non_inferiority": {"n_tasks": 4, "delta": -0.01, "margin": 0.05, "non_inferior": True},
        "planted_controls": {"passed": 2, "total": 2},
        "operator_approval_id": "op-1",
    }
    assert validate_gate_evaluation(good) == []
    assert validate_gate_evaluation({**good, "operator_approval_id": ""})
    assert validate_gate_evaluation({**good, "replay_non_inferiority": {**good["replay_non_inferiority"], "delta": -0.2}})
    assert validate_gate_evaluation({k: v for k, v in good.items() if k != "planted_controls"})


def test_validation_schemas_programs_and_code_identifier_rejection() -> None:
    base = {"guardrails.md": "- Verify before finishing.\n"}
    assert any("c9_coordination" in e for e in validate_generic_candidate_tree({**base, "policies/c9_coordination.json": json.dumps({"epsilon": 0.9})}))
    assert any("c9_coordination" in e for e in validate_generic_candidate_tree({**base, "policies/c9_coordination.json": json.dumps({"rogue": 1})}))
    assert any("c12_budget" in e for e in validate_generic_candidate_tree({**base, "policies/c12_budget.json": json.dumps({"max_always_on_chars": 10**7})}))
    assert any("c10_work" in e for e in validate_generic_candidate_tree({**base, "policies/c10_work.json": json.dumps({"required_checks": [{"kind": "custom_bash"}]})}))
    assert not validate_generic_candidate_tree({**base, "policies/c12_budget.json": json.dumps({"max_lessons_chars": 600})})
    assert any("max_lesson_chars" in e for e in validate_generic_candidate_tree({**base, "policies/c12_budget.json": json.dumps({"max_lesson_chars": 600})}))
    prog_only = {**base, "programs/finder/program.py": "def run(args, context, llm_query):\n    return {}\n"}
    assert any("PROGRAM.md" in e for e in validate_generic_candidate_tree(prog_only))

    src = {
        "guardrails.md": "- Verify before finishing.\n- LazilyParsedNumber needed a branch here.\n",
        "programs/finder/program.py": "def run(args, context, llm_query):\n    return {'hint': 'LazilyParsedNumber'}\n",
        "programs/finder/PROGRAM.md": "# finder\n",
    }
    cand = derive_generic_candidate(src, fix_identifiers=("LazilyParsedNumber",), task_id="t1")
    assert "LazilyParsedNumber" not in cand.generic_tree["guardrails.md"]  # prose: stripped
    assert not cand.valid and any("code file programs/finder/program.py" in r for r in cand.rejection_reasons)
    ent_tree = derive_generic_candidate({"guardrails.md": src["guardrails.md"]}, fix_identifiers=("LazilyParsedNumber",))
    assert ent_tree.valid


def test_splitter_strips_only_task_facts_reports_unmatched_and_luna_factory_is_toolless() -> None:
    src = {
        "systemprompt.md": "# Notes\nTypeAdapters must handle JsonToken.NULL.\nThe bug is in line 42 of Foo.\nAlways reproduce first.\n",
    }
    spans = [
        {"file": "systemprompt.md", "text": "The bug is in line 42 of Foo.", "category": "task-instance-fact"},
        {"file": "systemprompt.md", "text": "TypeAdapters must handle JsonToken.NULL.", "category": "reusable-domain-knowledge"},
        {"file": "systemprompt.md", "text": "Always reproduce first.", "category": "reusable-procedure"},
        {"file": "systemprompt.md", "text": "A span that is not in the file.", "category": "task-instance-fact"},
    ]
    client = ScriptedClient(lambda kw: json.dumps({"spans": spans}))
    splitter = make_luna_fact_splitter(client=client, model=LUNA, repo="gson")
    cand = derive_generic_candidate(src, fix_identifiers=(), splitter_fn=splitter, task_id="t9")
    body = cand.generic_tree["systemprompt.md"]
    assert "line 42" not in body and "JsonToken.NULL" in body and "Always reproduce first." in body
    unmatched = cand.screening["unmatched_splitter_spans"]
    assert [u["text"] for u in unmatched] == ["A span that is not in the file."]
    assert client.calls[0]["role"] == "fact_splitter" and client.calls[0]["options"]["evohNoTools"] is True
    assert "task-instance-fact" in client.calls[0]["messages"][0]["text"]


def test_fix_identifiers_from_patch_and_generic_commit_issue_detection() -> None:
    patch = (
        "diff --git a/A.java b/A.java\n--- a/A.java\n+++ b/A.java\n@@ -1,4 +1,5 @@\n"
        " int contextOnlyHelper = 1;\n"
        "-  return value.equals(other);\n"
        "+  if (value instanceof LazilyParsedNumber) return exactCompare(\"overflow-marker\");\n"
        "+  this.cachedPrecision = 2;\n"
    )
    ids = fix_identifiers_from_patch(patch)
    assert {"LazilyParsedNumber", "exactCompare", "overflow-marker", "cachedPrecision"} <= set(ids)
    assert "contextOnlyHelper" not in ids and "equals" not in ids and "value" not in ids
    assert all(len(i) >= 4 for i in ids)
    if (STUDY / "tasks/gson-56283e3343/opus/h2/runs/gson-56283e3343-opus-c1/deliverable.diff").is_file():
        real = fix_identifiers_from_patch((STUDY / "tasks/gson-56283e3343/opus/h2/runs/gson-56283e3343-opus-c1/deliverable.diff").read_text())
        assert "LazilyParsedNumber" in real and "getAsBigDecimal" in real

    for text in ("Fixed in PROJ-1234.", "See issue #42 for details.", "Reverted commit 3fa9c2d1e.", "Seen in widget-1a2b3c4d5e."):
        out = derive_generic_candidate({"guardrails.md": f"- {text}\n- Keep this rule.\n"}, fix_identifiers=())
        assert text.split()[-1].rstrip(".") not in out.generic_tree["guardrails.md"], text
    keep = derive_generic_candidate({"guardrails.md": "- Decode input as UTF-8 and hash with SHA-256.\n"}, fix_identifiers=())
    assert "UTF-8" in keep.generic_tree["guardrails.md"]


def test_p15_measurement_runs_on_the_recorded_kimi_splits(tmp_path: Path) -> None:
    if not (STUDY / "tasks").is_dir():
        pytest.skip("author study not present")
    hand = json.loads(HAND_LABELS.read_text(encoding="utf-8"))
    assert "HAND-LABELLED" in hand["provenance"]
    rep = write_p15_report(STUDY, tmp_path / "p15.json", hand_labels_path=HAND_LABELS)
    assert json.loads((tmp_path / "p15.json").read_text())["n_units"] == rep["n_units"] > 100
    assert rep["n_trees"] == 6 and rep["label_counts"]["task_fact"] > 20
    cfg = rep["configs"]
    # Without the author's tags, the identifier layer alone leaks far more task facts than tags+splitter.
    assert cfg["untagged:identifiers"]["false_accept_rate"] > cfg["untagged:splitter(replay)+identifiers"]["false_accept_rate"]
    assert cfg["tags+identifiers"]["false_rejects"] >= cfg["tags"]["false_rejects"]
    assert rep["hand_labelled"]["n"] == 24
    assert rep["hand_labelled"]["tags"]["false_accept_rate"] > rep["hand_labelled"]["tags+identifiers"]["false_accept_rate"]
    assert (REPO_ROOT / "work" / "evoh-b" / "p15" / "report.json").is_file()


# ── Experience bank (B-4, D-5) ───────────────────────────────────────────────────────────────


def _bank(tmp_path: Path, **kw) -> ManagedExperienceBank:
    bank = ManagedExperienceBank(tmp_path / "bank", scope="evoh/exec/java", **kw)
    for i in range(1, 9):
        bank.backend.store.register_pointer(f"ev:run{i}:3:abc", kind="event", evidence_class=EvidenceClass.T0)
        bank.backend.store.register_pointer(f"run:dev{i}", kind="run", evidence_class=EvidenceClass.D)
    return bank


def _cand(cid: str, task: str, cue: str, proc: str, ptr: str, **kw) -> LessonCandidate:
    return LessonCandidate(
        candidate_id=cid, task_id=task, group_id=f"g-{task}", scope="evoh/exec/java", cue=cue, procedure=proc,
        domain="java", task_type="bugfix", sources=(SourcePointer(ptr, "event", EvidenceClass.T0),),
        executor_epoch="e1", valid_from_commit=None, **kw,
    )


def test_consolidate_block_gate_pointers_support_and_idempotence(tmp_path: Path) -> None:
    bank = _bank(tmp_path)
    pol = AdmissionPolicy(max_per_block=2)
    rows = [
        {"candidate": _cand("c1", "t1", "maven offline module test before finishing", "run mvn -o -pl module test after edits", "ev:run1:3:abc"),
         "failure_class": "t0_failed"},
        {"candidate": _cand("c2", "t2", "maven offline module tests before finish", "run mvn -o -pl module test once edits done", "ev:run2:3:abc"),
         "failure_class": "t0_failed"},
        {"candidate": _cand("c3", "t3", "fabricated evidence lesson", "trust me", "ev:t3:1"), "failure_class": "t0_failed"},
        {"candidate": _cand("c4", "t4", "javadoc wording polish", "polish javadoc wording", "ev:run4:3:abc"), "failure_class": "passed"},
    ]
    res = bank.consolidate_block(rows, record_time=100.0, policy=pol, block_id="b1")
    assert res["admitted"] == ["c1"]
    assert res["decisions"]["c2"]["decision"] == "support" and res["decisions"]["c2"]["target_lineage"]
    assert "unresolvable pointer" in res["decisions"]["c3"]["reason"]
    assert res["decisions"]["c4"]["decision"] == "reject"
    supports = bank.support_decisions()
    assert len(supports) == 1 and supports[0]["candidate_id"] == "c2"
    n_lessons = len(bank.backend.store.list_lessons(scope="evoh/exec/java", active_only=False, include_archived=True))

    again = bank.consolidate_block(rows, record_time=200.0, policy=pol, block_id="b1-replay")
    assert sorted(again["replayed_noop"]) == ["c1", "c2", "c3", "c4"] and again["admitted"] == []
    assert len(bank.support_decisions()) == 1
    assert len(bank.backend.store.list_lessons(scope="evoh/exec/java", active_only=False, include_archived=True)) == n_lessons
    # Block-stream style dicts without real pointers are refused (no fabricated `ev:{task}:1`).
    loose = bank.consolidate_block([{"cue": "cue unique t9", "procedure": "proc t9", "task_id": "t9"}], record_time=300.0, policy=pol)
    assert loose["admitted"] == [] and "no evidence pointers" in next(iter(loose["decisions"].values()))["reason"]


def test_channels_fold_into_store_and_agree_with_values_negative_is_not_harm(tmp_path: Path) -> None:
    bank = _bank(tmp_path)
    res = bank.consolidate_block([_cand("c1", "t1", "gson number parsing overflow handling", "inspect overflow branches", "ev:run1:3:abc")],
                                 record_time=10.0, policy=AdmissionPolicy())
    rev = res["decisions"]["c1"]["revision"]
    bank.record_outcome_association(rev, task_id="d1", run_id="r1", exposed=True, applied=True, outcome_passed=True, record_time=20.0)
    bank.record_outcome_association(rev, task_id="d2", run_id="r2", exposed=True, applied=True, outcome_passed=False, record_time=21.0)
    # Exposed but NOT applied: the outcome is not associated.
    vs = bank.record_outcome_association(rev, task_id="d3", run_id="r3", exposed=True, applied=False, outcome_passed=False, record_time=22.0)
    assert vs.n_negative == 1 and vs.exposures == 3 and vs.applications == 2
    # Replaying an event is a no-op.
    assert bank.record_outcome_association(rev, task_id="d2", run_id="r2", exposed=True, applied=True, outcome_passed=False).n_negative == 1
    bank.consolidate_block([], record_time=30.0, policy=AdmissionPolicy(), block_id="b2")
    agree = bank.channel_value_agreement()
    row = agree[bank.lineage_id(rev)]
    assert row["agree"] is True and row["store_application"] == 2 and row["store_negative"] == 1 and row["store_harm"] == 0
    head = bank.backend.store.get_lesson(row["head"])
    assert head is not None and any(o.startswith("neg:") for o in head.envelope.channels.outcome_association)
    assert head.envelope.channels.randomized_treatment_effect == ()


def test_values_keyed_by_stable_lineage_through_trim_update_and_merge(tmp_path: Path) -> None:
    bank = _bank(tmp_path, max_lesson_chars=150)
    pol = AdmissionPolicy()
    res = bank.consolidate_block(
        [
            _cand("a", "t1", "alpha overflow branch audit", "alpha " + "detail " * 60, "ev:run1:3:abc"),
            _cand("b", "t2", "beta serializer null contract", "beta check null tokens", "ev:run2:3:abc"),
        ],
        record_time=10.0, policy=pol, prune=False,
    )
    ra, rb = res["decisions"]["a"]["revision"], res["decisions"]["b"]["revision"]
    bank.record_outcome_association(ra, task_id="d1", run_id="x", applied=True, outcome_passed=True, record_time=11.0)
    bank.record_outcome_association(rb, task_id="d2", run_id="y", applied=True, outcome_passed=True, record_time=11.5)
    pr = bank.prune_block(record_time=20.0, block_id="p1")  # folds channels and trims `a`
    assert pr["trimmed"] == [bank.lineage_id(ra)]
    head_a = next(l for l in bank.backend.store.list_lessons(scope="evoh/exec/java") if l.cue.startswith("alpha"))
    assert ":trim:" in head_a.envelope.id and bank.value_of(head_a.envelope.id).n_positive == 1
    # Update revision keeps the lineage.
    cons = LibraryConsolidator(bank.backend.store)
    upd = cons.apply_op(ConsolidationOp("update", target_ids=(head_a.envelope.id,), cue=head_a.cue, procedure="alpha short"),
                        candidate=_cand("a2", "t3", head_a.cue, "alpha short", "ev:run3:3:abc"), record_time=30.0)
    assert upd.applied and bank.lineage_id(upd.created_revision_id) == bank.lineage_id(ra)
    assert bank.value_of(upd.created_revision_id).n_positive == 1
    # Merge: both lineages' evidence lands on the merged lesson.
    head_b = next(l for l in bank.backend.store.list_lessons(scope="evoh/exec/java") if l.cue.startswith("beta"))
    mrg = cons.apply_op(ConsolidationOp("merge", target_ids=(upd.created_revision_id, head_b.envelope.id), cue="alpha beta audit", procedure="both"),
                        candidate=_cand("m", "t4", "alpha beta audit", "both", "ev:run4:3:abc"), record_time=40.0)
    assert mrg.applied
    bank.prune_block(record_time=50.0, block_id="p2")
    merged_val = bank.value_of(mrg.created_revision_id)
    assert merged_val.n_positive == 2 and sorted(merged_val.positive_tasks) == ["d1", "d2"]


def test_dedup_by_meaning_is_injectable_with_luna_factory_and_labelled_fallback(tmp_path: Path) -> None:
    def _seed(b: ManagedExperienceBank) -> None:
        b.consolidate_block(
            [
                _cand("p", "t1", "rerun the module suite before declaring success", "execute mvn -o -pl gson test then report", "ev:run1:3:abc"),
                _cand("q", "t2", "confirm whole-module tests pass prior to finishing", "invoke the full maven module build and check it is green", "ev:run2:3:abc"),
            ],
            record_time=10.0, policy=AdmissionPolicy(support_jaccard=0.9, support_cue_jaccard=0.9), prune=False,
        )

    lex = _bank(tmp_path / "lex")
    _seed(lex)
    out_lex = lex.prune_block(record_time=20.0)
    assert out_lex["dedup_method"] == LEXICAL_DEDUP_LABEL and out_lex["archived_dedup"] == []

    client = ScriptedClient(lambda kw: '{"duplicate": true, "reason": "same action"}')
    sem = _bank(tmp_path / "sem", dedup_fn=make_luna_dedup_fn(client=client, model=LUNA))
    _seed(sem)
    out_sem = sem.prune_block(record_time=20.0)
    assert len(out_sem["archived_dedup"]) == 1 and out_sem["dedup_method"].startswith("lesson_deduplicator:")
    assert client.calls and all(c["role"] == "lesson_deduplicator" and c["options"]["evohNoTools"] for c in client.calls)


def test_randomized_channel_only_through_a_declared_contrast(tmp_path: Path) -> None:
    bank = _bank(tmp_path)
    res = bank.consolidate_block([_cand("c1", "t1", "stream reader lenient comments", "skip comments when lenient", "ev:run1:3:abc")],
                                 record_time=10.0, policy=AdmissionPolicy())
    rev = res["decisions"]["c1"]["revision"]
    with pytest.raises(ValueError, match="estimand"):
        RandomizedContrastDesign("d0", estimand="  ", estimator="IPS")
    with pytest.raises(ValueError, match="not declared"):
        bank.record_randomized_contrast(rev, design_id="d1", arm="show", propensity=0.5, task_id="t", run_id="r", outcome=1.0, record_time=20.0)
    bank.declare_randomized_contrast(RandomizedContrastDesign("d1", estimand="E[Y|do(show l)] - E[Y|do(omit l)]", estimator="IPS"))
    with pytest.raises(ValueError, match="propensity"):
        bank.record_randomized_contrast(rev, design_id="d1", arm="show", propensity=0.0, task_id="t", run_id="r", outcome=1.0, record_time=20.0)
    rte = bank.record_randomized_contrast(rev, design_id="d1", arm="show", propensity=0.5, task_id="t", run_id="r", outcome=1.0, record_time=20.0)
    head = bank.backend.store.get_lesson(bank.backend._latest_revision(rev))
    assert head is not None and head.envelope.channels.randomized_treatment_effect == (rte,)
    assert bank.value_of(rev).n_positive == 0  # the heuristic value is untouched


def test_promotion_into_improver_library_enforces_loop_guard(tmp_path: Path) -> None:
    bank = _bank(tmp_path)
    res = bank.consolidate_block(
        [
            _cand("g", "t1", "check sibling overloads", "enumerate overloads and delegates before finishing", "ev:run1:3:abc"),
            _cand("s", "t2", "keep scope narrow on equals", "condition the change on the input representation", "ev:run2:3:abc"),
        ],
        record_time=10.0, policy=AdmissionPolicy(), prune=False,
    )
    g, s = res["decisions"]["g"]["revision"], res["decisions"]["s"]["revision"]
    for i, task in enumerate(("d1", "d2"), start=1):
        bank.record_outcome_association(g, task_id=task, run_id=f"rg{i}", applied=True, outcome_passed=True, evidence_pointer=f"run:dev{i}")
        bank.record_outcome_association(s, task_id=task, run_id=f"rs{i}", applied=True, outcome_passed=True)  # no run pointer
    promos = bank.find_promotion_candidates(min_positive_tasks=2)
    assert {p.lineage_id for p in promos} == {bank.lineage_id(g), bank.lineage_id(s)}
    assert all(p.evidence_label == "association" for p in promos)
    imp = KnowledgeStore(tmp_path / "improver")
    scope = "evoh/improve/java/repo-a"  # the per-repository scope improver retrieval reads
    out = bank.promote_to_improver_library(promos, improver_store=imp, improver_scope=scope, record_time=50.0)
    assert [r["lineage_id"] for r in out["promoted"]] == [bank.lineage_id(g)]
    assert [r["lineage_id"] for r in out["refused"]] == [bank.lineage_id(s)] and "loop_guard" in out["refused"][0]["reason"]
    lessons = imp.list_lessons(scope=scope)
    assert len(lessons) == 1 and {p.kind for p in lessons[0].envelope.sources} == {"exec_experience", "run"}
    assert lessons[0].domain == "repo-a"  # the repository, as reflection and retrieval use it
    again = bank.promote_to_improver_library(promos, improver_store=imp, improver_scope=scope, record_time=60.0)
    assert again["consolidation"]["noop_replayed"] == 1 and len(imp.list_lessons(scope=scope)) == 1
    # The bare scope is never retrieved: without the supporting tasks' repositories nothing is filed there.
    bare = bank.promote_to_improver_library(promos, improver_store=imp, improver_scope="evoh/improve/java", record_time=70.0)
    assert not bare["promoted"] and all("repository unknown" in r["reason"] for r in bare["refused"])
    assert imp.list_lessons(scope="evoh/improve/java") == []


# ── B2 improver library (B-3) ────────────────────────────────────────────────────────────────


def _b2_store(tmp_path: Path) -> KnowledgeStore:
    st = KnowledgeStore(tmp_path / "b2", group_splits={"g-dev": SplitKind.DEV})
    st.register_pointer("ev:r1:1:aa", kind="event", evidence_class=EvidenceClass.T0)
    st.register_pointer("ev:r1:2:bb", kind="event", evidence_class=EvidenceClass.T0)
    st.register_pointer("sig:dev:hidden", kind="signal", evidence_class=EvidenceClass.D)
    return st


def _sel() -> SelectionRecord:
    return SelectionRecord("sel", "t1", "H2", ("base1", "c1"), ("base1", "c1"), (), "c1", "t1-c1", False, {}, "", 1.0)


def _row(eid: str, label: str, ptrs=("ev:r1:1:aa",), direction="positive", conf=0.6) -> AttributionRow:
    return AttributionRow(eid, "fact", f"hyp {eid}", "assoc", None, label, conf, tuple(ptrs), (), direction)


def _reflect(st: KnowledgeStore, rows, itvs, **kw):
    return reflect_on_task(
        task_id="t1", group_id="g-dev", split=SplitKind.DEV, domain="java", task_type="bugfix", scope="evoh/improve/java",
        report=ContrastReport("cr", "t1", edit_rows=tuple(rows)), selection=_sel(), interventions=tuple(itvs), task_facts=(),
        store=st, snapshot=st.create_snapshot(as_of_time=100.0, persist=False), executor_epoch="e1", valid_from_commit=None, **kw,
    )


def test_reflection_one_candidate_per_component_no_channels_and_no_entry(tmp_path: Path) -> None:
    st = _b2_store(tmp_path)
    itvs = [
        InterventionRecord("i1", "t1", 1, "INV", "skills/overloads/SKILL.md", "+a", "procedure", ("ev:r1:1:aa",)),
        InterventionRecord("i2", "t1", 1, "DOM", "skills/overloads/SKILL.md", "+b", "procedure", ("ev:r1:2:bb",)),
        InterventionRecord("i3", "t1", 1, "INV", "guardrails.md", "+c", "procedure", ()),
        InterventionRecord("i4", "t1", 1, "INV", "systemprompt.md", "+d", "procedure", ()),
    ]
    rows = [
        _row("i1", "association", conf=0.5),
        _row("i2", "intervention-supported", ptrs=("ev:r1:2:bb",), conf=0.9),
        _row("i3", "association", direction="negative"),  # hurt sign survives -> filtered
        _row("i4", "association", ptrs=("ev:unregistered:9",)),  # no resolvable pointer
    ]
    feats = {"symptom_kind": "wrong_equality", "api_change_kind": "none", "area": "numeric", "failure_class": "partial_fix"}
    out = _reflect(st, rows, itvs, d_class_passed=True, d_class_pointer_id="sig:dev:hidden", task_features=feats)
    assert len(out.candidates) == 1
    c = out.candidates[0]
    assert c.applicability_dict()["component"] == "skills/overloads/SKILL.md" and c.applicability_dict()["failure_class"] == "partial_fix"
    assert "ev:r1:2:bb" in {p.pointer_id for p in c.sources}  # the stronger (intervention-supported) edit won
    assert c.channels == EvidenceChannels()  # nothing recorded at creation
    by_comp = {d["component"]: d for d in out.decisions}
    assert by_comp["guardrails.md"]["decision"] == NO_ENTRY and "negative" in by_comp["guardrails.md"]["reasons"][0]
    assert by_comp["systemprompt.md"]["decision"] == NO_ENTRY and "resolvable" in by_comp["systemprompt.md"]["reasons"][0]
    assert out.retrieval_query == build_b2_feature_query(feats, domain="java", task_type="bugfix")
    assert "wrong equality" in out.retrieval_query
    # A failed D-class outcome supports no lesson at all.
    failed = _reflect(st, rows, itvs, d_class_passed=False, d_class_pointer_id="sig:dev:hidden")
    assert failed.no_entry and failed.candidates == ()
    # The reflector model may answer NO_ENTRY.
    client = ScriptedClient(lambda kw: '{"no_entry": true, "reason": "nothing reusable"}')
    no = _reflect(st, rows[:2], itvs[:2], reflector_client=client, reflector_model=LUNA)
    assert no.no_entry and client.calls[0]["options"]["evohNoTools"] is True


def test_failed_run_is_negative_association_never_harm(tmp_path: Path) -> None:
    st = _b2_store(tmp_path)
    cons = LibraryConsolidator(st)
    r = cons.consolidate_candidate(
        LessonCandidate("c", "t1", "g-dev", "evoh/improve/java", "cue x", "proc x", "java", "bugfix",
                        (SourcePointer("ev:r1:1:aa", "event", EvidenceClass.T0),), "e1", None), record_time=10.0)
    new = record_run_evidence_channels(st, applied_lesson_ids=[r.created_revision_id], run_id="run-9", passed=False, record_time=20.0)
    ch = st.get_lesson(new[0]).envelope.channels
    assert ch.observed_harm == () and ch.negative_associations == ("neg:run-9",) and ch.application == 1


def test_improver_block_consolidation_caps_with_archive_and_is_idempotent(tmp_path: Path) -> None:
    st = _b2_store(tmp_path)
    cands = [
        LessonCandidate(f"c{i}", f"t{i}", "g-dev", "evoh/improve/java", cue, f"procedure for {w}", "java", "bugfix",
                        (SourcePointer("ev:r1:1:aa", "event", EvidenceClass.T0),), "e1", None,
                        applicability={"failure_class": "partial_fix", "area": w})
        for i, (w, cue) in enumerate((("alpha", "overflow audit alpha"), ("bravo", "serializer null contract"),
                                      ("charlie", "lenient reader comments charlie")))
    ]
    out = consolidate_improver_block(cands, store=st, record_time=10.0, active_cap=2, block_id="b1")
    assert out["active_by_scope"]["evoh/improve/java"] == 2 and len(out["cap_archived"]) == 1
    assert out["value_kind"] == "heuristic_association"
    again = consolidate_improver_block(cands, store=st, record_time=20.0, active_cap=2, block_id="b1")
    assert again["noop_replayed"] == 3 and again["applied"] == 0
    res, reports = retrieve_improver_lessons(st, features={"failure_class": "partial_fix", "area": "charlie"},
                                             scope="evoh/improve/java", as_of_time=1e9)
    assert res.selected_ids and reports[0]["value_kind"] == "heuristic_association" and reports[0]["label"] == "association"
    assert "intervention_supported" in reports[0]


# ── B1 labels, budget, ablations (B-2) ───────────────────────────────────────────────────────


def _b1_bundle(tmp_path: Path) -> EvidenceBundle:
    sig_b = SignalRecord("sig:b:t0", "r-base", "t0", "mvn", "1", "mvn", "c", "fp", "d", "full", SignalStatus.PASSED, SignalTag.PROJECT_CONFIGURED, EvidenceClass.T0)
    sig_c = SignalRecord("sig:c:t0", "r-c", "t0", "mvn", "1", "mvn", "c", "fp", "d", "full", SignalStatus.FAILED, SignalTag.PROJECT_CONFIGURED, EvidenceClass.T0)
    runs = (
        RunView("base1", "r-base", tmp_path, True, True, "f", t0_mandatory_passed=True),
        RunView("inv1", "r-c", tmp_path, True, True, "f", t0_mandatory_passed=False),
    )
    itv = InterventionRecord("int:t:1", "t", 1, "INV", "guardrails.md", "+rule", "procedure", ())
    return EvidenceBundle(task_id="t", runs=runs, signals=(sig_b, sig_c), interventions=(itv,), stage_tag="s")


def test_b1_strict_labels_keep_direction_and_b2_filters_negative(tmp_path: Path) -> None:
    bundle = _b1_bundle(tmp_path)
    rep = DeterministicDiffAnalyzer().analyze(bundle)
    row = rep.edit_rows[0]
    assert row.label == "association" and row.direction == "negative"  # was `hurt`; the sign survives
    assert DeterministicDiffAnalyzer(legacy_labels=True).analyze(bundle).edit_rows[0].label == "hurt"

    def handler(prompt: str, role: str, model) -> str:
        if "EDIT_ID=" in prompt:
            return json.dumps({"mechanism_hypothesis": "h", "label": "hurt", "confidence": 0.95, "supporting_pointers": ["sig:c:t0"]})
        return json.dumps({"observation": "OBS_" + "x" * 900})

    from core.ledger import BudgetLedger, ObservableUnits

    bridge = GatewaySubCallBridge(ledger=BudgetLedger(ObservableUnits(requests=20, max_output_tokens=50_000, wall_seconds=60.0)),
                                  model=LUNA, custom_handler=handler, replayed=True)
    mr = FixedMapReduceAnalyzer(bridge).analyze(bundle)
    assert mr.edit_rows[0].label == "association" and mr.edit_rows[0].direction == "negative"
    assert mr.edit_rows[0].confidence <= 0.75
    assert len(mr.run_observations["inv1"]) > 600  # no 240-character cut

    st = _b2_store(tmp_path)
    st.register_pointer("sig:c:t0", kind="signal", evidence_class=EvidenceClass.T0)
    out = _reflect(st, [mr.edit_rows[0]], list(bundle.interventions))
    assert out.no_entry and "negative" in out.decisions[0]["reasons"][0]


def test_b1_contract_states_the_configured_sub_call_budget() -> None:
    assert "up to 16 sub-calls" in root_contract_text(16) and "32 sub-calls" not in root_contract_text(16)
    assert "up to 32 sub-calls" in root_contract_text(None)


def test_component_ablation_plan_and_apply(tmp_path: Path) -> None:
    from dataclasses import replace
    from core import harness_tree as HT

    base = {"systemprompt.md": "base\n", "guardrails.md": "- old\n"}
    adopted = {
        "systemprompt.md": "base\nLoad `overloads`.\n",
        "guardrails.md": "- old\n- new rule\n",
        "skills/overloads/SKILL.md": "---\nname: overloads\ndescription: d\n---\n",
        "skills/overloads/scripts/find.py": "print(1)\n",
    }
    itvs = [
        InterventionRecord("e-skill", "t", 1, "INV", "skills/overloads/SKILL.md", "+", "procedure", ()),
        InterventionRecord("e-guard", "t", 1, "DOM", "guardrails.md", "+", "procedure", ()),
    ]
    itvs = [replace(i, before_component_hash=HT.component_content_hash(base, i.component),
                    after_component_hash=HT.component_content_hash(adopted, i.component)) for i in itvs]
    rows = [_row("e-skill", "association"), _row("e-guard", "association")]
    specs = plan_component_ablations(adopted, base, rows, interventions=itvs)
    by = {s.component: s for s in specs}
    assert set(by) == {"skills/overloads", "guardrails.md", "systemprompt.md"}
    assert "skills/overloads/SKILL.md" not in by["skills/overloads"].ablated_tree
    assert "skills/overloads/scripts/find.py" not in by["skills/overloads"].ablated_tree
    assert by["guardrails.md"].ablated_tree["guardrails.md"] == "- old\n" and by["guardrails.md"].edit_ids == ("e-guard",)
    report = ContrastReport("cr", "t", edit_rows=tuple(rows))
    out = apply_ablation_results(
        report,
        {by["skills/overloads"].spec_id: {"unablated": [1.0, 1.0], "ablated": [0.0, 0.2]},
         by["guardrails.md"].spec_id: {"unablated": [1.0, 0.1], "ablated": [0.5, 0.4]}},
        specs=specs,
    )
    r = {x.edit_id: x for x in out.edit_rows}
    assert r["e-skill"].label == "intervention-supported" and r["e-skill"].direction == "positive"
    assert json.loads(r["e-skill"].intervention_evidence)["spec_id"] == by["skills/overloads"].spec_id
    assert r["e-guard"].label == "inconclusive"
    bundle = EvidenceBundle(task_id="t", runs=(), extra_valid_pointers=frozenset({"ev:r1:1:aa"}))
    kept = validate_and_filter_report(out, bundle, strict_v2_labels=True)
    assert {x.edit_id: x.label for x in kept.edit_rows}["e-skill"] == "intervention-supported"


# ── Change model (B-2) ───────────────────────────────────────────────────────────────────────


def _run_dir(task: str, arm: str, run: str) -> Path | None:
    for rd in (STUDY / "tasks" / task / arm / "h2" / "runs" / f"{task}-{arm}-{run}",
               STUDY / "tasks" / task / arm / "extra_runs" / f"{task}-{arm}-{run}"):
        if rd.is_dir():
            return rd
    return None


def _rebuilt_models(task: str, labels: list[tuple[str, str]], td: Path):
    from core.recorded_runs import load_recorded_run

    tws = TASKS / task / "workspace"
    models = []
    for arm, run in labels:
        rd = _run_dir(task, arm, run)
        assert rd is not None, (task, arm, run)
        rr = load_recorded_run(rd, label=f"{arm}_{run}")
        ws = rr.materialize_workspace(tws, td / f"{arm}_{run}")
        models.append(build_change_model(rr.view, workspace_dir=ws, base_dir=tws))
    return models


def test_change_model_on_rebuilt_author_study_workspaces(tmp_path: Path) -> None:
    if not (STUDY / "tasks").is_dir() or not (TASKS / "gson-56283e3343" / "workspace").is_dir():
        pytest.skip("author study / task workspaces not present")
    runs = [(arm, r) for arm in ("opus", "sol") for r in ("c1", "c1x1", "c1x2") if _run_dir("gson-56283e3343", arm, r)]
    assert len(runs) == 6  # every c1 run of both arms (c1 plus its two replicates)
    from core.paths import tmp_root

    scratch = tmp_root()
    scratch.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch) as td:
        models = _rebuilt_models("gson-56283e3343", runs, Path(td))
        for m in models:
            body = [x for x in m.touched_methods if x.change_kind == "body" and x.method_name == "equals"]
            assert body and body[0].params == "Object obj" and body[0].class_name == "JsonPrimitive", m.label
        tbl = build_agree_disagree_table([m for m in models if m.label in ("opus_c1", "sol_c1")])
        region = [d for d in tbl.disagreements if d["kind"] == "body_region" and d["target"].endswith("JsonPrimitive.equals(Object obj)")]
        assert region, tbl.disagreements
        assert region[0]["regions_by_run"]["opus_c1"] == ["if (value instanceof Number && other.value instanceof Number)"]
        assert region[0]["regions_by_run"]["sol_c1"] == ["<method top level>"]
        # Hunk headers alone (no file content) cannot see the equals edit.
        opus_diff = (STUDY / "tasks/gson-56283e3343/opus/h2/runs/gson-56283e3343-opus-c1/deliverable.diff").read_text()
        no_content = build_change_model(RunView("x", "x", Path("."), True, True, "f", deliverable_text=opus_diff))
        assert not any(x.method_name == "equals" for x in no_content.touched_methods)

        b8 = _rebuilt_models("gson-b8bc58254c", [("opus", "c1"), ("sol", "c1")], Path(td))
        tbl8 = build_agree_disagree_table(b8)
        assert any(d["kind"] == "static_vs_instance" and d["target"].endswith("JsonElement.newJsonStringBuilder") for d in tbl8.disagreements)
        assert not any(x.method_name == "StringBuilder" for m in b8 for x in m.touched_methods)
        assert any(x.method_name == "toString" and x.change_kind == "body" for x in b8[0].touched_methods)


def test_statement_lines_are_not_methods_and_bytecode_delta_is_accepted() -> None:
    diff = ("diff --git a/src/main/java/A.java b/src/main/java/A.java\n--- a/src/main/java/A.java\n+++ b/src/main/java/A.java\n"
            "@@ -1,2 +1,5 @@\n+    return new StringBuilder();\n+    throw new IllegalStateException(\"x\");\n+  public static int size(String s) {\n")
    _, _, methods, api = parse_unified_diff(diff)
    assert [m.method_name for m in methods] == ["size"] and api == ("+static A.size(String s) -> int",)
    delta = {"classes": {"com.x.A": {"status": "changed", "changes": [{"member": "size(Ljava/lang/String;)I", "change": "method_added", "compat": "compatible"}]}}}
    m = build_change_model(RunView("r", "r", Path("."), True, True, "f", deliverable_text=diff), bytecode_delta=delta)
    assert any(a.startswith("bytecode:com.x.A#size") for a in m.api_deltas)


def test_entry_points_match_exact_class_file(tmp_path: Path) -> None:
    src = tmp_path / "src" / "main" / "java"
    src.mkdir(parents=True)
    (src / "Foo.java").write_text(
        "/** This class is great. */\npublic class Foo {\n  public int parse(String s) {\n    return parseInt(s);\n  }\n"
        "  public int parseInt(String s) {\n    return 1;\n  }\n}\n", encoding="utf-8")
    (src / "FooBar.java").write_text("public class FooBar {\n  public int parseInt(String s) {\n    return 2;\n  }\n}\n", encoding="utf-8")
    eps = locate_entry_points_in_source(tmp_path, target_class="Foo", target_methods=["parseInt"])
    assert {e.file_path for e in eps} == {"src/main/java/Foo.java"}
    assert {(e.class_name, e.method_name, e.relation) for e in eps} == {("Foo", "parse", "delegate"), ("Foo", "parseInt", "target")}
    assert locate_entry_points_in_source(tmp_path, target_class="Missing", target_methods=["x"]) == []


def _trace(run: str, keys: list[tuple[str, str]]) -> ProjectedTrace:
    evs = tuple(TraceEvent(f"ev:{run}:{i}:x", i, "ACTION", "assistant", tool, None, None, {"input": {"filePath": f}})
                for i, (tool, f) in enumerate(keys, start=1))
    return ProjectedTrace(format="cli_jsonl", run_id=run, source_sha256="s", prompts=(), events=evs)


def test_divergence_follows_lcs_alignment_and_outcome_condition() -> None:
    a = _trace("a", [("read", "X.java"), ("read", "Y.java"), ("edit", "Z.java")])
    b = _trace("b", [("read", "Y.java"), ("edit", "Z.java")])
    d = find_first_divergence(a, b)
    # A common-prefix walk would report b's first event as divergent; along the LCS it is matched.
    assert d.lcs_length == 2 and d.index_a == 0 and d.index_b is None and d.first_side == "a"
    assert d.outcomes_differ is None and d.decisive is False
    assert find_first_divergence(a, b, outcome_a=True, outcome_b=False).decisive is True
    assert find_first_divergence(a, b, outcome_a=True, outcome_b=True).decisive is False
    same = find_first_divergence(b, b, outcome_a=True, outcome_b=False)
    assert same.index_a is None and same.index_b is None and same.decisive is False


# ── B3 (D-9) ─────────────────────────────────────────────────────────────────────────────────


def _trained(mode: str) -> EpsilonRandomizedB3Allocator:
    alloc = EpsilonRandomizedB3Allocator(epsilon=0.1, mode=mode, lambda_cost=0.05)
    ctx = B3AllocationContext(base_disagreement_count=3, fitness_spread=0.5)
    for blk in ("b1", "b2"):
        alloc.update_block(block_id=blk, observations=[
            {"split": "DEV", "agg_k": 2, "quality": 1.0, "cost_usd": 0.08, "stock_cost_usd": 0.04, "ctx": ctx},
            {"split": "DEV", "agg_k": 1, "quality": 0.0, "cost_usd": 0.04, "stock_cost_usd": 0.04, "ctx": ctx},
            {"split": "DEV", "agg_k": 0, "quality": 0.0, "cost_usd": 0.0, "stock_cost_usd": 0.04, "ctx": ctx},
            {"split": "DEV", "kind": "continue", "action": "stop", "round_index": 1, "quality": 1.0, "cost_usd": 0.04, "ctx": ctx},
            {"split": "DEV", "kind": "continue", "action": "continue", "round_index": 1, "quality": 0.0, "cost_usd": 0.4, "ctx": ctx},
            {"split": "DEV", "agg_k": 1, "quality": None, "cost_usd": 0.04, "ctx": ctx},  # missing label: excluded
        ])
    return alloc


def test_b3_full_model_roundtrip_decides_identically() -> None:
    alloc = _trained("acting")
    restored = EpsilonRandomizedB3Allocator.from_dict(json.loads(json.dumps(alloc.to_dict())))
    ctx = B3AllocationContext(base_disagreement_count=3, fitness_spread=0.5, parent_value=0.7)
    for seed in range(50):
        assert restored.decide_agg_width(ctx, seed=seed) == alloc.decide_agg_width(ctx, seed=seed)
        assert restored.decide_continue(ctx, round_index=1, seed=seed) == alloc.decide_continue(ctx, round_index=1, seed=seed)
    assert restored.to_dict()["xtx"] == alloc.to_dict()["xtx"] and restored._counts == alloc._counts
    # A version-only restore (what the runner persisted before) would NOT decide identically.
    shallow = EpsilonRandomizedB3Allocator(epsilon=0.1, mode="acting")
    shallow.blocks_observed, shallow.version = alloc.blocks_observed, alloc.version
    assert any(shallow.decide_agg_width(ctx, seed=s) != alloc.decide_agg_width(ctx, seed=s) for s in range(50))


def test_b3_heuristic_prefers_k0_only_on_positive_probe_evidence() -> None:
    alloc = EpsilonRandomizedB3Allocator(epsilon=0.15, default_k=1)
    eps = alloc.epsilon
    # Production default: base T0 passes, no disagreement, no valid probe readings -> default_k (agg k=1).
    unknown = alloc.decide_agg_width(B3AllocationContext(base_t0_all_passed=True, probe_pass_fraction=None), seed=1)
    assert unknown.probabilities["agg_k=1"] == round(1.0 - eps + eps / 3.0, 6)
    assert unknown.probabilities["agg_k=0"] == round(eps / 3.0, 6)
    # Positive evidence (every probe reading passes, T0 passes, runs agree) -> k=0 preferred.
    solved = alloc.decide_agg_width(B3AllocationContext(base_t0_all_passed=True, probe_pass_fraction=1.0), seed=1)
    assert solved.probabilities["agg_k=0"] == round(1.0 - eps + eps / 3.0, 6)
    # Probes pass but T0 fails, or runs disagree: not enough to skip the population step.
    assert alloc.decide_agg_width(B3AllocationContext(base_t0_all_passed=False, probe_pass_fraction=1.0), seed=1).probabilities["agg_k=0"] < 0.5
    assert alloc.decide_agg_width(
        B3AllocationContext(base_t0_all_passed=True, probe_pass_fraction=1.0, base_disagreement_count=1), seed=1
    ).probabilities["agg_k=0"] < 0.5
    # The decision record keeps its shape and propensity semantics.
    assert unknown.propensity == unknown.probabilities[unknown.action] and set(unknown.to_dict()) >= {
        "action", "agg_k", "propensity", "mode", "policy_version", "probabilities", "features"}


def test_b3_reward_uses_normalized_cost_and_update_is_idempotent() -> None:
    assert compute_b3_reward(1.0, cost_usd=0.4, stock_cost_usd=0.04, lambda_cost=0.05) == 0.5
    assert compute_b3_reward(1.0, cost_usd=0.4, stock_cost_usd=0.4, lambda_cost=0.05) == 0.95
    assert compute_b3_reward(None, cost_usd=0.4, stock_cost_usd=0.04) is None
    alloc = EpsilonRandomizedB3Allocator()
    assert alloc.observation_reward({"quality": 1.0, "cost_usd": 0.4, "stock_cost_usd": 0.04}) == 0.5
    assert alloc.observation_reward({"quality": 1.0, "cost_norm": 2.0}) == 0.9
    ctx = B3AllocationContext()
    obs = [{"split": "DEV", "agg_k": 1, "quality": 1.0, "cost_usd": 0.04, "stock_cost_usd": 0.04, "ctx": ctx}]
    alloc.update_block(block_id="b1", observations=obs)
    snap = json.dumps(alloc.to_dict(), sort_keys=True)
    alloc.update_block(block_id="b1", observations=obs)
    assert json.dumps(alloc.to_dict(), sort_keys=True) == snap and alloc.blocks_observed == 1


def test_ledger_cost_by_role_filters_round_index() -> None:
    recs = [
        {"task_id": "t", "role": "executor", "round_index": None, "actual": {"requests": 1}, "copilot_cost_usd": 0.04},
        {"task_id": "t", "role": "improver_author", "round_index": 1, "actual": {"requests": 5}, "copilot_cost_usd": 2.0},
        {"task_id": "t", "role": "selector", "round_index": "1", "actual": {"requests": 1}, "copilot_cost_usd": 0.3},
        {"task_id": "t", "role": "improver_author", "round_index": 2, "actual": {"requests": 5}, "copilot_cost_usd": 2.5},
        {"task_id": "t", "role": "reflector", "round_index": "bad", "actual": {"requests": 1}, "copilot_cost_usd": 9.0},
        {"task_id": "t", "role": "rlm_root", "round_index": 0, "actual": {"requests": 1}, "copilot_cost_usd": None},
        {"task_id": "t", "role": "executor", "round_index": 1, "actual": None, "copilot_cost_usd": None},  # still open
        {"task_id": "other", "role": "executor", "round_index": 0, "actual": {"requests": 1}, "copilot_cost_usd": 5.0},
    ]
    total0, by0, d0 = ledger_cost_by_role(recs, task_id="t", max_round_idx=0)
    total1, by1, d1 = ledger_cost_by_role(recs, task_id="t", max_round_idx=1)
    total2, _, _ = ledger_cost_by_role(recs, task_id="t", max_round_idx=2)
    assert total0 == 0.24 and by0 == {"executor": 0.04, "rlm_root": 0.2} and d0["estimated"] == 1
    assert total1 == 2.54 and by1["selector"] == 0.3 and d1["skipped_bad_round"] == 1
    assert total2 == 5.04


def test_b3_decide_continue_and_mode_changes_what_is_enforced() -> None:
    ctx = B3AllocationContext(base_disagreement_count=3, fitness_spread=0.5)
    fresh = EpsilonRandomizedB3Allocator(epsilon=0.2)
    d = fresh.decide_continue(ctx, round_index=1, seed=3)
    assert d == fresh.decide_continue(ctx, round_index=1, seed=3)
    assert abs(sum(d.probabilities.values()) - 1.0) < 1e-6 and d.propensity == d.probabilities[d.action] and d.enforced
    acting, logged = _trained("acting"), _trained("logged")
    da, dl = acting.decide_agg_width(ctx, seed=5), logged.decide_agg_width(ctx, seed=5)
    assert da.enforced is True and da.behavior == "learned-softmax"
    assert dl.enforced is False and dl.policy_action is not None and dl.behavior == "heuristic-eps"
    assert da.probabilities["agg_k=2"] > dl.probabilities["agg_k=2"]  # the learned policy acts only in `acting`
    ca, cl = acting.decide_continue(ctx, round_index=1, seed=5), logged.decide_continue(ctx, round_index=1, seed=5)
    assert ca.probabilities["stop"] > cl.probabilities["stop"] and cl.enforced is False


# ── Daily lane ───────────────────────────────────────────────────────────────────────────────


def test_daily_start_validates_status_prepares_and_stop_reverses(tmp_path: Path) -> None:
    from core.cli import main as evoh_cli_main

    arch_dir = tmp_path / "arch"
    arch = HarnessArchive(arch_dir, max_per_stratum=1)
    active = _promote(arch, _gen_tree("# Active\nVerify.\n"), "t1", "b0")
    research = _promote(arch, _gen_tree("# Research\nOther.\n"), "t2", "b1", outs=(0.0, 0.0))
    cand, _ = arch.submit_derived_candidate(source_tree=_gen_tree("# Cand\nZ.\n"), origin_task_id="t3", origin_group_id="g3")
    repo = tmp_path / "repo"
    (repo / ".git" / "info").mkdir(parents=True)
    common = ["daily", "start", "--repo", str(repo), "--archive-root", str(arch_dir)]

    with pytest.raises(SystemExit, match="confirm-experimental"):
        evoh_cli_main(common + ["--harness", research.tree_id])
    with pytest.raises(SystemExit, match="status 'candidate'"):
        evoh_cli_main(common + ["--harness", cand.tree_id])
    bad_dir = tmp_path / "bad_harness"
    bad_dir.mkdir()
    (bad_dir / "guardrails.md").write_text("Run `scripts/nope.py`.\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="failed validation"):
        evoh_cli_main(["daily", "start", "--repo", str(repo), "--harness", str(bad_dir)])
    assert not (repo / ".evoh" / "daily_harness").exists()

    plan_p = tmp_path / "plan.json"
    assert evoh_cli_main(common + ["--harness", research.tree_id, "--confirm-experimental", "--out", str(plan_p)]) == 0
    plan = json.loads(plan_p.read_text())
    assert plan["auto_loaded"] is False and plan["auto_promoted"] is False and plan["experimental"] is True
    settings = json.loads((repo / ".evoh" / "daily_harness" / "settings.json").read_text())
    assert settings["tree_id"] == research.tree_id and "EXPERIMENTAL" in settings["warning"]
    assert (repo / ".evoh" / "daily_harness" / "tree" / "systemprompt.md").read_text().startswith("# Research")
    assert ".evoh/" in (repo / ".git" / "info" / "exclude").read_text()

    assert evoh_cli_main(common + ["--harness", active.tree_id]) == 0
    assert json.loads((repo / ".evoh" / "daily_harness" / "settings.json").read_text())["tree_id"] == active.tree_id
    assert evoh_cli_main(["daily", "stop", "--repo", str(repo)]) == 0
    assert not (repo / ".evoh" / "daily_harness").exists()
    assert arch.daily_champion_id is None and HarnessArchive(arch_dir).daily_champion_id is None


def test_daily_lessons_record_no_application_at_creation(tmp_path: Path) -> None:
    from core.daily import RepoData, capture_session, distill_pending

    data = RepoData(tmp_path / "repo", data_root=tmp_path / "data")
    (tmp_path / "repo").mkdir()
    payload = {"messages": [{"role": "user", "text": "fix the build"}],
               "tool_events": [{"event_id": "ev:s:1:aa", "tool": "bash", "input": {"command": "mvn test"}, "verification": True, "status": "ok"}]}
    ok = SimpleNamespace(ok=True, value=payload, report={})
    sid = None
    for i in range(60):
        res = capture_session(data, f"ses-{i}", payload, reason="idle", secret=b"s3cret", now=1.0e9, redactor=lambda p: ok)
        if res.split == "DEV":
            sid = res.session_id
            break
    assert sid is not None
    lesson = {"lessons": [{"cue": "run the offline maven build", "procedure": "use mvn -o test before finishing", "kind": "procedure", "evidence": ["ev:s:1:aa"]}]}
    rep = distill_pending(data, lambda system, user: (json.dumps(lesson), 0.01), cap_usd_per_day=1.0, now=1.0e9 + 10)
    assert rep["candidates"] >= 1
    lessons = data.backend.store.list_lessons(scope=data.scope)
    assert lessons and all(l.envelope.channels.application == 0 for l in lessons)

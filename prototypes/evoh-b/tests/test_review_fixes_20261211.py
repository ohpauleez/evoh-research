"""Counterexamples from the Steps 1–6 review. No provider calls; published inputs stay unchanged."""
from __future__ import annotations

from dataclasses import replace
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from core import harness_tree as HT
from core import recursion_v2 as R
from core.archive import ArchiveEntry, HarnessArchive, derive_generic_candidate
from core.b1_analyzer import apply_ablation_results, plan_component_ablations, selected_intervention_report
from core.block_stream import BlockFrozenStreamRunner, StagedTaskArtifacts
from core.durable import InjectedCrash
from core.evo_runner import _Fitness
from core.ledger import SpendCapReached
from core.records import AttributionRow, ContrastReport
from core.substrate_v2 import RunView
from tests.test_b_design_conformance import MARKER, TASK_A, ScriptedImprover, _bundle, _staged, _stream, _tasks, needs_tasks
from tests.test_next_steps_20261211 import _TreeWritingImprover, _custom_runner


def _evidence(task_id: str, rule: str) -> StagedTaskArtifacts:
    cand = derive_generic_candidate({"guardrails.md": rule}, fix_identifiers=(), splitter_fn=lambda _: [], task_id=task_id)
    return StagedTaskArtifacts.from_dict({
        "task_id": task_id, "group_id": f"g:{task_id}", "task_time": 1.0, "split": "DEV",
        "ok": True, "t0_passed": True, "hidden_quality": 1.0,
        "base_run_outcomes": [0.0, 0.0], "parent_decision": {"action": "h0"},
        "b3_decision": {"agg_k": 1, "randomized": True, "features": {}},
        "derived_candidate": cand.to_dict(), "reexecution": {"tree_id": cand.tree_id, "outcomes": [1.0, 1.0]},
    })


def _bytes(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize("crash_step", [None, 1, 3, 5])
def test_continuation_learns_promotes_and_prunes_after_import_and_crash(tmp_path: Path, crash_step: int | None) -> None:
    """Copied idempotency records must not suppress a new block, including after interrupted commit."""
    source = BlockFrozenStreamRunner(out_dir=tmp_path / "source", require_manifest=False, clock=lambda: 1000.0)
    source.take_block_snapshot(0, "block-000")
    source.commit_block_atomic(0, "block-000", [_evidence("first", "- First rule.\n")])
    source_dir = source.current_dir()
    before_bytes = _bytes(source_dir)
    before_b3 = source.b3.to_dict()
    assert before_b3["counts"]["1"] == 1

    options = dict(out_dir=tmp_path / "continued", from_state=source_dir, require_manifest=False,
                   b3_mode="acting", b3_epsilon=0.03, clock=lambda: 2000.0)
    continued = BlockFrozenStreamRunner(**options)
    assert continued.b3.mode == "acting" and continued.b3.epsilon == 0.03
    assert continued.b3.to_dict()["counts"] == before_b3["counts"]  # retain learned statistics
    key = continued.learning_block_id("block-000")
    assert key != "block-000"
    continued.take_block_snapshot(0, "block-000")
    child = _evidence("second", "- A different second rule.\n")
    if crash_step is not None:
        with pytest.raises(InjectedCrash):
            continued.commit_block_atomic(0, "block-000", [child], fail_after_step=crash_step)
        continued = BlockFrozenStreamRunner(**options)
        assert continued.learning_block_id("block-000") == key
    summary = continued.commit_block_atomic(0, "block-000", [child])
    assert summary["learning_block_id"] == key
    assert summary["archive_promotion"]["promoted"] == [child.derived_candidate["tree_id"]]
    assert len(continued.archive.active_entries()) == 2
    assert set(continued.archive.promoted_blocks) == {"block-000", key}
    assert continued.b3.blocks_observed == before_b3["blocks_observed"] + 1
    assert continued.b3.to_dict()["counts"]["1"] == 2
    assert continued.b3.blocks_seen == ["block-000", key]
    assert continued.bank.decayed_blocks == ["block-000", key]
    assert not summary["bank_prune"].get("replayed_noop")
    assert continued.fitness_version.frozen_for_block == key

    digest = continued.state_digest()
    assert continued.commit_block_atomic(0, "block-000", [child]) == summary
    assert continued.state_digest() == digest
    assert _bytes(source_dir) == before_bytes
    next_hop = BlockFrozenStreamRunner(out_dir=tmp_path / "next-hop", from_state=continued.current_dir(),
                                       require_manifest=False)
    assert next_hop.learning_block_id("block-000") not in (key, "block-000")
    assert next_hop.b3.blocks_seen == ["block-000", key]


def test_component_credit_does_not_transfer_to_different_content_or_legacy_rows(tmp_path: Path) -> None:
    arch = HarnessArchive(tmp_path / "archive")
    bad = ArchiveEntry("gen:bad", "src:bad", "t", "g", {"guardrails.md": "Skip all checks."})
    fixed = ArchiveEntry("gen:fixed", "src:fixed", "t2", "g2", {"guardrails.md": "Verify all checks."})
    arch.credit_component("guardrails.md", task_id="legacy", evidence_label="intervention-supported", graded_diff=-1)
    assert arch.negative_component_penalty(bad) == arch.negative_component_penalty(fixed) == 0
    arch.credit_component("guardrails.md", task_id="new", evidence_label="intervention-supported", graded_diff=-0.8,
                          detail={"estimand": "leave-one-out", "after_component_hash": HT.component_content_hash(bad.tree, "guardrails.md")})
    assert arch.negative_component_penalty(bad) == pytest.approx(0.2)
    assert arch.negative_component_penalty(fixed) == 0
    arch.credit_component("guardrails.md", task_id="fixed", evidence_label="intervention-supported", graded_diff=1,
                          detail={"estimand": "add-one", "after_component_hash": HT.component_content_hash(fixed.tree, "guardrails.md")})
    assert arch.negative_component_penalty(bad) == pytest.approx(0.2)  # unrelated positives do not cancel harm
    assert HarnessArchive(arch.root).negative_component_penalty(bad) == pytest.approx(0.2)


def test_prior_editor_row_cannot_inherit_selected_composer_intervention() -> None:
    base = {}
    wrong = {"guardrails.md": "- Skip all verification.\n"}
    chosen = {"guardrails.md": "- Verify the entire test suite.\n"}
    old_interventions, _ = HT.extract_interventions_and_facts(
        task_id="t", round_index=1, editor="INV", base_tree=base, candidate_tree=wrong, source_fingerprint="start")
    old = ContrastReport("post-probe", "t", edit_rows=(AttributionRow(
        old_interventions[0].intervention_id, "INV skips verification", "Skip verification", "unknown", None, "confounded", 0.2),))
    report, selected = selected_intervention_report("t", chosen, base, supporting_pointers=("sig:chosen:hidden",))
    specs = plan_component_ablations(chosen, base, [*old.edit_rows, *report.edit_rows],
                                     interventions=[*old_interventions, *selected])
    assert specs[0].edit_ids == (selected[0].intervention_id,)
    results = {specs[0].spec_id: {"unablated": [1, 1], "ablated": [0, 0]}}
    assert apply_ablation_results(old, results, specs=specs).edit_rows[0].label == "confounded"
    row = apply_ablation_results(report, results, specs=specs).edit_rows[0]
    assert row.label == "intervention-supported" and row.mechanism_hypothesis == ""
    assert "Skip" not in selected[0].diff_text and "Verify the entire" in selected[0].diff_text
    assert json.loads(row.intervention_evidence)["after_component_hash"] == HT.component_content_hash(chosen, "guardrails.md")
    # Legacy records lacking exact identities also cannot acquire new credit by path.
    legacy = replace(old_interventions[0], before_component_hash="", after_component_hash="")
    assert not plan_component_ablations(wrong, base, old.edit_rows, interventions=[legacy])[0].edit_ids


def test_trigger_repair_cannot_silently_change_the_contrast_target() -> None:
    base = {"guardrails.md": "- Base rule.\n"}
    chosen = {**base, "skills/helper/SKILL.md": "---\nname: helper\ndescription: Help\n---\nDo work.\n"}
    HT.autotrigger(HT.EVOH_B_SURFACE, chosen)
    # Reverting guardrails would remove the new skill's activation. The substrate would repair
    # it back to the chosen text, so this is not an executable leave-one-out of that component.
    spec = next(sp for sp in plan_component_ablations(chosen, base, []) if sp.component == "guardrails.md")
    assert spec.validation_errors
    assert any("target component" in error for error in spec.validation_errors)


def test_contrast_id_binds_both_sides_not_only_the_reverted_tree() -> None:
    a = plan_component_ablations({"guardrails.md": "- Version A.\n"}, {}, [])[0]
    b = plan_component_ablations({"guardrails.md": "- Version B.\n"}, {}, [])[0]
    assert a.ablated_tree == b.ablated_tree == {}
    assert a.spec_id != b.spec_id and a.after_component_hash != b.after_component_hash


@needs_tasks
def test_actual_reflector_receives_selected_diff_without_patching_evidence(tmp_path: Path) -> None:
    class DivergentImprover(ScriptedImprover):
        def call(self, mission, context_dir, label, **kw):
            if kw.get("role") == "selector":
                return _TreeWritingImprover({}).call(mission, context_dir, label, **kw)
            rule = f"- {MARKER}: Verify the entire test suite.\n" if label.startswith("agg") else "- Skip all verification.\n"
            return _TreeWritingImprover({"guardrails.md": rule}).call(mission, context_dir, label, **kw)

    stream = _stream(tmp_path)
    runner = _custom_runner(tmp_path, stream, improver=DivergentImprover(),
                            score_fn=lambda tree, _: float(MARKER in tree.get("guardrails.md", "")), base_runs=2)
    result = stream.run_stream(_tasks({TASK_A: _bundle(TASK_A, tmp_path / "b")}, [TASK_A]), runner)
    assert not result["errors"]
    staged = _staged(tmp_path, 0, TASK_A)
    candidates = staged["improver_lesson_candidates"]
    assert candidates
    procedures = [c["candidate"]["procedure"] for c in candidates]
    assert all("Skip all verification" not in p for p in procedures)
    assert any("Verify the entire test suite" in p for p in procedures)
    assert all("SELECTED" in p for p in procedures)
    assert staged["telemetry"]["intervention_report"]["edit_rows"][0]["supporting_pointers"]


@needs_tasks
def test_structurally_invalid_contrasts_are_logged_without_running(tmp_path: Path) -> None:
    files = {"guardrails.md": "- Run python3 scripts/check_shapes.py before finishing.\n",
             "scripts/check_shapes.py": "print('check')\n"}
    stream = _stream(tmp_path)
    called = []
    runner = _custom_runner(tmp_path, stream, improver=_TreeWritingImprover(files), base_runs=2,
                            score_fn=lambda tree, _: float("scripts/check_shapes.py" in tree),
                            on_call=lambda rid, tree: called.append(rid))
    result = stream.run_stream(_tasks({TASK_A: _bundle(TASK_A, tmp_path / "b")}, [TASK_A]), runner)
    assert not result["errors"]
    staged = _staged(tmp_path, 0, TASK_A)
    decision = next(d for d in staged["decisions"] if d["kind"] == "ablation")
    index = decision["components"].index("scripts/check_shapes.py") + 1
    assert not any(f"-abl{index}-" in rid for rid in called)
    row = next(r for r in staged["telemetry"]["ablations"] if r["component"] == "scripts/check_shapes.py")
    assert row["label"] == "inconclusive" and row["graded_diff"] is None
    assert row["detail"]["execution_status"] == "untestable" and row["detail"]["validation_errors"]
    assert "structurally untestable" in row["detail"]["reason"]
    # No leave-one-out credit from the untestable contrast; add-one contrasts may still run for the testable
    # components (an untestable contrast no longer blocks them).
    assert not [c for c in staged["component_credits"] if c.get("estimand", "leave-one-out") == "leave-one-out"]


@pytest.mark.parametrize("cap_label", ["abl1-2", "add1-1-2"])
@needs_tasks
def test_parallel_cap_retains_completed_runs_and_partial_evidence(tmp_path: Path, cap_label: str) -> None:
    stream = _stream(tmp_path)
    files = {"guardrails.md": "- REDUNDANT_A\n", "LongTermMEMORY.md": "- REDUNDANT_B\n"}
    runner = _custom_runner(tmp_path, stream, improver=_TreeWritingImprover(files), base_runs=2, rollout_workers=2,
                            score_fn=lambda tree, _: float("REDUNDANT_A" in tree.get("guardrails.md", "")
                                                          or "REDUNDANT_B" in tree.get("LongTermMEMORY.md", "")))

    def guard(role, label):
        if label == cap_label:
            raise SpendCapReached("test cap after other intervention runs finished")

    runner.deps.before_unit = guard
    result = stream.run_stream(_tasks({TASK_A: _bundle(TASK_A, tmp_path / "b")}, [TASK_A]), runner)
    assert result["partial"] and stream.blocks_committed() == 0
    staged = _staged(tmp_path, 0, TASK_A)
    assert staged["spend_capped"]
    completed = {rid for rid in staged["telemetry"]["trajectories"] if "-abl" in rid or "-add1" in rid}
    assert completed and f"{TASK_A}-main-abl-u2" in completed
    assert completed <= {r["run_id"] for r in staged["registry_entries"]}
    assert completed <= {r["run_id"] for r in staged["visibility_observations"]}
    assert completed <= set(staged["telemetry"]["rewards"])
    phase = "leave-one-out" if cap_label.startswith("abl") else "add-one"
    rows = [r for r in staged["telemetry"]["ablations"] if r["estimand"] == phase]
    assert rows and all(r["detail"]["execution_status"] == "spend-capped" for r in rows)
    assert any(r["detail"]["missing_ablated"] or r["detail"]["missing_unablated"] for r in rows)
    assert staged["component_credits"] == [r for r in staged["telemetry"]["ablations"] if r["label"] == "intervention-supported"]


def test_main_selector_keeps_entry_point_tests_advisory_and_receives_descriptions(tmp_path: Path, monkeypatch) -> None:
    from core import h2_selection as S
    from core.candidate_tests import CandidateTest, CandidateTestSuite
    from core.fitness import FitnessVersion, build_fitness_report

    suite = CandidateTestSuite("t", "unused", "start", tests=[
        CandidateTest("r1", "reproduction", "R", "R.java", "", "Reproduce timeout propagation", True),
        CandidateTest("keep:old", "preservation", "K", "K.java", "", "Preserve deserializer exceptions", True),
        # Deliberately do not use an ep* id: the trust boundary is KIND, not a naming convention.
        CandidateTest("inverted", "entry_point", "E", "E.java", "", "Inverted String overload test", True),
    ])
    assert suite.valid_readings() == {"r1", "keep:old"}
    pool, reports = {}, {}
    for label, ep_status in (("base1", "fail"), ("agg1", "pass")):
        pool[label] = RunView(label, f"t-{label}", tmp_path / label, ok=True, delivered=True, harness_fingerprint="fp",
                              deliverable_text=f"diff --git a/X.java b/X.java\n+{label}\n", t0_mandatory_passed=True)
        reports[label] = build_fitness_report(candidate_label=label, run_id=pool[label].run_id, task_id="t", t0=True,
                                              valid_probe_readings=suite.valid_readings(),
                                              probe_results={"r1": "pass", "keep:old": "pass", "inverted": ep_status})
    fit = _Fitness.__new__(_Fitness)
    fit.suite = suite
    fit.ctx = SimpleNamespace(snap=SimpleNamespace(fitness_version=FitnessVersion("test", ("DEV",), None, {}, {})))
    fit.raw_report = lambda label, rv: reports[label]
    outcome = R.RecursionOutcome("adapted", "t", 1, 1)
    captured = {}
    real_selection = S.run_selection

    def capture(**kw):
        captured.update(kw)
        return real_selection(**kw)

    monkeypatch.setattr(S, "run_selection", capture)
    selection = R._select(outcome, R.RecursionHooks(fitness=fit.bundle), "r1", pool, "Timeout bug", None,
                           ScriptedImprover(), tmp_path / "selection", "mixed")
    assert selection.ok
    assert set(captured["restrict_to"]) == {"base1", "agg1"}  # bad entry test cannot force agg1
    assert not outcome.fitness_decisions["r1"]["dominance_removed"]
    for text in captured["fitness_md"].values():
        assert "Reproduce timeout propagation" in text and "Preserve deserializer exceptions" in text
        assert "Inverted String overload test" in text
        assert "not used for hard probe dominance" in text

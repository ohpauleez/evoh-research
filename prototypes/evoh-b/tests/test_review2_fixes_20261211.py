"""Regression tests for the second review of Steps 1–6 (2026-12-11). No provider calls.

1. Intervention runs (ablation, add-one) and re-execution runs record no executor-bank events, carry a
   `run_role` in their registry rows, and stay out of the Fitness v2 refit's pools (operator decision).
2. A continued stream that re-runs a source stream's task keeps the new H0 outcomes and parent credit under
   namespaced, epoch-tagged keys, and reports the repeat (operator decision).
3. B2 reflects on the content-bound selected report even when ablations are switched off.
4. Stripping a harmful skill redacts mentions in other skills' frontmatter instead of dropping the field.
5. The component cap tests the largest changes first and logs the untested components.
6. The leave-one-out reference is two fresh replicates of the selected tree, never the selected run.
7. An untestable leave-one-out contrast no longer blocks add-one contrasts for the testable components.
8. B2's decision record lists only the selected components.
9. Contrasts record the paths trigger repair changes outside the target component (`auxiliary_paths`).
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from core import harness_tree as HT
from core.archive import ArchiveEntry, HarnessArchive, strip_harmful_components
from core.b1_analyzer import plan_add_one_contrasts, plan_component_ablations, selected_intervention_report
from core.block_stream import BlockFrozenStreamRunner, StagedTaskArtifacts, default_fitness_refit, load_initial_fitness_version
from core.evo_runner import EvoTaskRunner
from core.fitness import build_selection_pools
from core.registry import RegistryEntry
from tests.test_b_design_conformance import MARKER, TASK_A, _bundle, _staged, _stream, _tasks, needs_tasks
from tests.test_next_steps_20261211 import _TreeWritingImprover, _custom_runner
from tests.test_review_fixes_20261211 import _evidence

TWO_COMPONENTS = {
    "guardrails.md": f"- {MARKER}: rule 1.\n",
    "LongTermMEMORY.md": "- A short note.\n",
}


def _marker_score(tree: dict[str, str], _run_id: str) -> float:
    return 1.0 if MARKER in tree.get("guardrails.md", "") else 0.0


# ── 1. run roles: no bank events, tagged registry rows, task runs only in fitness pools ─────────


@needs_tasks
def test_intervention_and_reexecution_runs_record_no_bank_events_and_are_tagged(tmp_path: Path,
                                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    real = EvoTaskRunner._channel_events

    def spy(self: EvoTaskRunner, launcher: Any, rollouts: Any) -> Any:
        seen.extend(rv.run_id for rv in rollouts.values())
        return real(self, launcher, rollouts)

    monkeypatch.setattr(EvoTaskRunner, "_channel_events", spy)
    stream = _stream(tmp_path)
    runner = _custom_runner(tmp_path, stream, improver=_TreeWritingImprover(TWO_COMPONENTS), score_fn=_marker_score)
    rep = stream.run_stream(_tasks({TASK_A: _bundle(TASK_A, tmp_path / "b")}, [TASK_A]), runner)
    assert not rep["errors"], rep
    art = _staged(tmp_path, 0, TASK_A)
    roles = art["telemetry"]["run_roles"]
    assert any("-abl" in rid for rid in roles) and any("-rx" in rid for rid in roles)
    for rid, role in roles.items():
        want = "intervention" if "-abl" in rid or "-add1" in rid else ("reexecution" if "-rx" in rid else "selection")
        assert role == want, (rid, role)
    assert seen and all(roles[rid] == "selection" for rid in seen)  # bank events from the task's own runs only
    by_run = {e["run_id"]: e["metadata"]["run_role"] for e in art["registry_entries"]}
    assert by_run == {rid: roles[rid] for rid in by_run}
    assert set(by_run.values()) == {"selection", "intervention", "reexecution"}


def _row(run_id: str, role: str | None, passed: bool) -> RegistryEntry:
    meta = {"label": run_id} | ({"run_role": role} if role else {})
    return RegistryEntry(canonical_key=f"t|g|{run_id}|x", task_id="t", group_id="g", split="DEV", run_id=run_id,
                         primary_study="evoh-b-stream:main", ok=True, delivered=True, t0_passed=True,
                         hidden_passed=passed, f2p_fraction=1.0 if passed else 0.0, p2p_regressions=0, full_pass=passed,
                         metadata=meta)


def test_fitness_pools_and_refit_use_the_task_runs_only() -> None:
    rows = [_row("base1", "selection", False), _row("agg1", None, True), _row("abl1-1", "intervention", False),
            _row("rx1", "reexecution", True)]
    pools = build_selection_pools(rows, pilot_dir=None, include_study_task=True)
    members = [str(m) for p in pools for m in p.members]
    assert any("base1" in m for m in members) and any("agg1" in m for m in members)
    assert not any("abl1-1" in m or "rx1" in m for m in members)
    fv = default_fitness_refit(rows, "block-x", load_initial_fitness_version())
    refit = (fv.fitted_on or {}).get("block_refit") or {}
    assert refit.get("rows") in (None, 2)  # below min_train_rows the kept-weights record counts the task runs only


# ── 2. continued streams keep repeated tasks' evidence ───────────────────────────────────────────


def test_continued_stream_keeps_a_repeated_tasks_new_outcomes_and_reports_it(tmp_path: Path) -> None:
    src = BlockFrozenStreamRunner(out_dir=tmp_path / "source", require_manifest=False, clock=lambda: 1000.0)
    src.take_block_snapshot(0, "block-000")
    src.commit_block_atomic(0, "block-000", [_evidence("gson-56283e3343", "- First rule.\n")])
    assert src.learning_task_key("gson-56283e3343") == "gson-56283e3343"  # empty-start streams: unchanged keys
    cont = BlockFrozenStreamRunner(out_dir=tmp_path / "cont", from_state=src.current_dir(), require_manifest=False,
                                   clock=lambda: 2000.0)
    assert cont.from_state_lineage()["source_task_ids"] == ["gson-56283e3343"]
    cont.take_block_snapshot(0, "block-000")
    again = _evidence("gson-56283e3343", "- A different rule.\n").to_dict()
    again["base_run_outcomes"] = [1.0, 1.0]
    summary = cont.commit_block_atomic(0, "block-000", [StagedTaskArtifacts.from_dict(again)])
    rows = cont.archive.h0_outcomes
    assert [r["outcomes"] for r in rows] == [[0.0, 0.0], [1.0, 1.0]]
    assert rows[1]["op_key"] == cont.learning_task_key("gson-56283e3343") != "gson-56283e3343"
    assert rows[1]["epoch"] == cont.infra_epoch
    assert summary["repeated_source_tasks"] == ["gson-56283e3343"]
    # A retried commit of the same block stays idempotent under the new key.
    assert cont.commit_block_atomic(0, "block-000", [StagedTaskArtifacts.from_dict(again)]) == summary
    assert len(cont.archive.h0_outcomes) == 2


def test_parent_credit_is_idempotent_per_operation_key(tmp_path: Path) -> None:
    arch = HarnessArchive(tmp_path / "a")
    arch.entries["gen:p"] = ArchiveEntry("gen:p", "src:p", "t0", "g0", {"guardrails.md": "- Rule.\n"})
    assert arch.credit_parent_outcome("gen:p", base_run_outcomes=[0.0], task_id="t1")
    assert not arch.credit_parent_outcome("gen:p", base_run_outcomes=[0.0], task_id="t1")  # replay
    assert arch.credit_parent_outcome("gen:p", base_run_outcomes=[1.0], task_id="t1", op_key="continued-x--t1", epoch="e2")
    assert not arch.credit_parent_outcome("gen:p", base_run_outcomes=[1.0], task_id="t1", op_key="continued-x--t1")
    recs = arch.entries["gen:p"].base_outcomes
    assert [(r["task_id"], r.get("op_key"), r.get("epoch")) for r in recs] == [("t1", None, None), ("t1", "continued-x--t1", "e2")]


# ── 3 and 8. B2 reflects on the selected report, with or without ablations ──────────────────────


@pytest.mark.parametrize("ablations", [True, False])
@needs_tasks
def test_reflection_uses_the_selected_report_and_components_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                  ablations: bool) -> None:
    import core.b2_library as B2

    captured: dict[str, Any] = {}
    real = B2.reflect_on_task

    def spy(**kw: Any) -> Any:
        captured.update(report=kw["report"], interventions=list(kw["interventions"]))
        out = real(**kw)
        captured["decisions"] = [dict(d) for d in out.decisions]
        return out

    monkeypatch.setattr(B2, "reflect_on_task", spy)
    files = {**TWO_COMPONENTS, "skills/s1/SKILL.md": "---\nname: s1\ndescription: One\n---\nOne.\n",
             "systemprompt.md": "When it helps, load the `s1` skill.\n"}
    stream = _stream(tmp_path, mechanisms={"ablations": ablations})
    runner = _custom_runner(tmp_path, stream, improver=_TreeWritingImprover(files), score_fn=_marker_score,
                            mechanisms={"ablations": ablations})
    rep = stream.run_stream(_tasks({TASK_A: _bundle(TASK_A, tmp_path / "b")}, [TASK_A]), runner)
    assert not rep["errors"], rep
    assert captured["report"].analyzer_version.startswith("selected-content-v1")
    assert captured["interventions"] and all(i.editor == "SELECTED" for i in captured["interventions"])
    comps = {d["component"] for d in captured["decisions"]}
    assert "skills/s1" in comps and "skills/s1/SKILL.md" not in comps
    assert not any("no B1 attribution row" in r for d in captured["decisions"] for r in d.get("reasons") or ())
    if not ablations:  # nothing intervened: every selected row stays unsupported, so no lesson
        assert all(d["decision"] == "NO_ENTRY" for d in captured["decisions"])
        assert _staged(tmp_path, 0, TASK_A)["telemetry"]["ablations"] == []


# ── 4. frontmatter-aware stripping ───────────────────────────────────────────────────────────────


def test_stripping_a_harmful_skill_keeps_other_skills_valid() -> None:
    chosen = {
        "systemprompt.md": "When isolating a symptom, load the `entry-point-matrix` skill.\nWhen changing equality, load the `value-equality` skill.\n",
        "skills/entry-point-matrix/SKILL.md": "---\nname: entry-point-matrix\ndescription: Enumerate entry points.\n---\n\nSteps.\n",
        "skills/value-equality/SKILL.md": ("---\nname: value-equality\ndescription: Equality checks; run after entry-point-matrix.\n---\n\n"
                                           "- Check symmetry.\n- Re-read the `entry-point-matrix` output.\n"),
    }
    out, stripped = strip_harmful_components(chosen, {}, ["skills/entry-point-matrix"])
    assert stripped == ["skills/entry-point-matrix"]
    HT.validate_tree(HT.EVOH_B_SURFACE, out, allow_subagents=True)
    skill = out["skills/value-equality/SKILL.md"]
    assert "description: Equality checks; run after." in skill and "entry-point-matrix" not in skill
    assert "Check symmetry." in skill
    assert "entry-point-matrix" not in out["systemprompt.md"] and "value-equality" in out["systemprompt.md"]
    # A field that redaction would empty keeps its text: a mention is not a trigger.
    only = {**chosen, "skills/value-equality/SKILL.md": "---\nname: value-equality\ndescription: entry-point-matrix\n---\n\nBody.\n"}
    out2, _ = strip_harmful_components(only, {}, ["skills/entry-point-matrix"])
    assert "description: entry-point-matrix" in out2["skills/value-equality/SKILL.md"]


# ── 5. cap order and logging ─────────────────────────────────────────────────────────────────────


def test_component_cap_tests_the_largest_changes_and_logs_the_rest() -> None:
    chosen = {"guardrails.md": "- a\n- b\n- c\n- d\n", "LongTermMEMORY.md": "- x\n", "systemprompt.md": "- p\n- q\n"}
    report, itvs = selected_intervention_report("t", chosen, {})
    specs = plan_component_ablations(chosen, {}, list(report.edit_rows), interventions=itvs)
    assert [(sp.component, sp.changed_lines) for sp in specs] == [("guardrails.md", 4), ("systemprompt.md", 2), ("LongTermMEMORY.md", 1)]


@needs_tasks
def test_runner_logs_components_left_untested_by_the_cap(tmp_path: Path) -> None:
    files = {**TWO_COMPONENTS, "systemprompt.md": "- One.\n- Two.\n- Three.\n"}
    stream = _stream(tmp_path)
    runner = _custom_runner(tmp_path, stream, improver=_TreeWritingImprover(files), score_fn=_marker_score,
                            max_ablation_components=2)
    rep = stream.run_stream(_tasks({TASK_A: _bundle(TASK_A, tmp_path / "b")}, [TASK_A]), runner)
    assert not rep["errors"], rep
    art = _staged(tmp_path, 0, TASK_A)
    dec = next(d for d in art["decisions"] if d["kind"] == "ablation")
    tele = art["telemetry"]
    report, itvs = selected_intervention_report(TASK_A, tele["selected_tree"], {})
    ordered = [sp.component for sp in plan_component_ablations(tele["selected_tree"], {}, list(report.edit_rows), interventions=itvs)]
    assert len(ordered) >= 3
    assert dec["components"] == ordered[:2] and dec["untested_components"] == ordered[2:]
    assert dec["untested_reason"].startswith("component cap 2")
    assert ordered[0] == "systemprompt.md"  # the largest change (3 lines) is tested first


# ── 6. fresh reference replicates ────────────────────────────────────────────────────────────────


@needs_tasks
def test_leave_one_out_reference_is_two_fresh_replicates(tmp_path: Path) -> None:
    called: list[str] = []
    stream = _stream(tmp_path)
    runner = _custom_runner(tmp_path, stream, improver=_TreeWritingImprover(TWO_COMPONENTS), score_fn=_marker_score,
                            on_call=lambda rid, tree: called.append(rid))
    rep = stream.run_stream(_tasks({TASK_A: _bundle(TASK_A, tmp_path / "b")}, [TASK_A]), runner)
    assert not rep["errors"], rep
    art = _staged(tmp_path, 0, TASK_A)
    assert any(r.endswith("abl-u1") for r in called) and any(r.endswith("abl-u2") for r in called)
    selected_run = next(r for r in art["telemetry"]["run_roles"] if r.endswith("-" + art["telemetry"]["selected_label"]))
    for row in art["telemetry"]["ablations"]:
        if row["estimand"] == "leave-one-out":
            ids = row["detail"]["unablated_run_ids"]
            assert len(ids) == 2 and all(i.endswith(("abl-u1", "abl-u2")) for i in ids) and selected_run not in ids


# ── 7. an untestable contrast does not block add-one ────────────────────────────────────────────


@needs_tasks
def test_untestable_contrast_does_not_block_add_one(tmp_path: Path) -> None:
    files = {"guardrails.md": "- Run python3 scripts/check_shapes.py before finishing.\n",
             "scripts/check_shapes.py": "print('check')\n"}
    stream = _stream(tmp_path)
    runner = _custom_runner(tmp_path, stream, improver=_TreeWritingImprover(files),
                            score_fn=lambda tree, _: float("scripts/check_shapes.py" in tree))
    rep = stream.run_stream(_tasks({TASK_A: _bundle(TASK_A, tmp_path / "b")}, [TASK_A]), runner)
    assert not rep["errors"], rep
    art = _staged(tmp_path, 0, TASK_A)
    loo = {r["component"]: r for r in art["telemetry"]["ablations"] if r["estimand"] == "leave-one-out"}
    assert loo["scripts/check_shapes.py"]["detail"]["execution_status"] == "untestable"
    assert any(d["kind"] == "add_one_contrast" for d in art["decisions"])
    add = {r["component"]: r for r in art["telemetry"]["ablations"] if r["estimand"] == "add-one"}
    assert add["scripts/check_shapes.py"]["label"] == "intervention-supported"


# ── 9. auxiliary paths of trigger repair ─────────────────────────────────────────────────────────


def test_contrasts_record_paths_changed_outside_the_target() -> None:
    chosen = {"systemprompt.md": "When it helps, load the `s1` skill.\n",
              "skills/s1/SKILL.md": "---\nname: s1\ndescription: One\n---\nOne.\n"}
    report, itvs = selected_intervention_report("t", chosen, {})
    add = {sp.component: sp for sp in plan_add_one_contrasts(chosen, {}, list(report.edit_rows), interventions=itvs)}
    assert add["skills/s1"].auxiliary_paths and all(HT.component_key(p) != "skills/s1" for p in add["skills/s1"].auxiliary_paths)
    loo = {sp.component: sp for sp in plan_component_ablations(chosen, {}, list(report.edit_rows), interventions=itvs)}
    assert loo["systemprompt.md"].auxiliary_paths == add["skills/s1"].auxiliary_paths
    assert "auxiliary_paths" in json.dumps(loo["systemprompt.md"].to_dict())

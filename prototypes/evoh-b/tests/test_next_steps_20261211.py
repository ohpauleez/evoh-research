"""Regression tests for the 2026-12-11 decisions (Steps 2–6: D, A, C, B, F).

- Step 2 (D): ablations run before generic derivation; components with negative leave-one-out
  intervention-supported evidence are stripped before derivation/re-execution/promotion; negative
  component credit is recorded and penalizes active parents carrying those components in selection.
- Step 3 (A): fixed, logged leave-one-out ablations on every main-arm task whose selected tree differs
  from its parent (default up to 4 components, parallel execution), with off-switch; B3 keeps width
  and replicates.
- Step 4 (C): base-relative outcome association for the improver library (margin δ = 0.10); neutral
  outcomes record exposure and application only, no outcome association.
- Step 5 (B): add-one contrasts (parent + component, 2 replicates) when a multi-component bundle beats
  base by δ and leave-one-out finds nothing, labelled as a separate `add-one` estimand and feeding B2.
- Step 6 (F): `evoh stream --from-state <stream>/state/vNNNN` starting a new stream from a published
  state version with lineage and epoch-boundary recording.
"""
from __future__ import annotations

import dataclasses
import json
from pathlib import Path
import shutil
import threading
import time
from typing import Any, Mapping

import pytest

from core.archive import HarnessArchive, strip_harmful_components
from core.harness_tree import component_content_hash
from core.b1_analyzer import apply_ablation_results, evaluate_ablation_intervention, plan_add_one_contrasts, plan_component_ablations
from core.block_stream import BlockFrozenStreamRunner, StreamDefinitionError, _record_improver_channels
from core.cli import main as evoh_cli_main
from core.evo_runner import EvoRunnerConfig, EvoRunnerDeps, EvoTaskRunner, improver_channel_events
from core.improver_adapter import ProposerReply
from core.records import EvidenceClass, SignalRecord, SignalStatus, SignalTag, SourcePointer
from core.recursion_v2 import RecursionOutcome, StageRecord
from core.store import KnowledgeStore
from core.substrate_v2 import Install, RunView
from tests.test_b_design_conformance import (
    FakeLauncher,
    MARKER,
    ROLES,
    ScriptedImprover,
    TASK_A,
    TASK_B,
    _bundle,
    _runner,
    _staged,
    _stream,
    _tasks,
    needs_tasks,
)


def _custom_runner(tmp_path: Path, stream: BlockFrozenStreamRunner, *, improver: ScriptedImprover,
                   score_fn: Any, on_call: Any = None, base_runs: int = 2, rollout_workers: int = 1,
                   **cfg_kw: Any) -> EvoTaskRunner:
    from core.ledger import BudgetLedger, ObservableUnits

    cfg_kw.setdefault("purchases", ())
    cfg = EvoRunnerConfig(arm="main", roles=ROLES, base_runs=base_runs, max_k=1, reexec_replicates=2,
                          editor_shell=False, rollout_workers=rollout_workers, propose_workers=1, **cfg_kw)
    deps = EvoRunnerDeps(
        ledger=BudgetLedger(ObservableUnits(requests=10**6, max_output_tokens=10**10, wall_seconds=10**9)),
        workspace_root=tmp_path / "ws",
        launcher_factory=lambda **kw: _ScoredLauncher(score_fn=score_fn, on_call=on_call, **kw),
        proposer_factory=lambda task, audit, prefix, roles: improver,
        lid_reference_runs=stream.lid_reference_runs,
        splitter_fn=lambda files: [],
    )
    return EvoTaskRunner(cfg, deps)


def _with_pointers(monkeypatch: pytest.MonkeyPatch) -> None:
    import core.b2_library as B2

    real = B2.reflect_on_task

    def reflect(**kw: Any) -> Any:
        rep, ptr = kw["report"], kw["d_class_pointer_id"]
        rows = tuple(dataclasses.replace(r, supporting_pointers=(ptr,)) for r in rep.edit_rows)
        return real(**{**kw, "report": dataclasses.replace(rep, edit_rows=rows)})

    monkeypatch.setattr(B2, "reflect_on_task", reflect)


# ── Step 2 (D): strip proven-harmful components + negative credit & selection penalty ────────


class _ScoredLauncher(FakeLauncher):
    """FakeLauncher whose hidden f2p_fraction is computed from the delivered tree by `score_fn(tree, run_id)`."""

    def __init__(self, *, score_fn: Any, on_call: Any = None, **kw: Any) -> None:
        super().__init__(**kw)
        self._score_fn = score_fn
        self._on_call = on_call

    def __call__(self, task_ref: str, install: Install, run_id: str, run_dir: Path, timeout: int, round_index: int | None = None) -> RunView:
        if self._on_call is not None:
            self._on_call(run_id, dict(install.tree))
        rv = super().__call__(task_ref, install, run_id, run_dir, timeout, round_index)
        if install.tree:
            rv = dataclasses.replace(rv, deliverable_text=f"diff --git a/X.java b/X.java\n+CAND {run_id}\n")
        score = self._score_fn(dict(install.tree), run_id)
        with self.lock:
            if score is None:
                self.hidden_signals_by_run.pop(run_id, None)
            else:
                passed = float(score) >= 1.0
                self.hidden_signals_by_run[run_id] = SignalRecord(
                    signal_id=f"sig:{run_id}:hidden",
                    run_id=run_id,
                    signal_kind="hidden_tests",
                    producer="fake",
                    producer_version="1",
                    command="",
                    config_hash="",
                    source_fingerprint="",
                    dependency_fingerprint="",
                    coverage="",
                    status=SignalStatus.PASSED if passed else SignalStatus.FAILED,
                    tag=SignalTag.PROJECT_CONFIGURED,
                    evidence_class=EvidenceClass.D,
                    findings=({"f2p_total": 100, "f2p_passed": int(round(float(score) * 100)), "p2p_regressions": []},),
                )
        return rv


class _TreeWritingImprover(ScriptedImprover):
    """Improver that writes an explicit file map into `context/harness/` for every editor stage."""

    def __init__(self, files: Mapping[str, str]) -> None:
        super().__init__()
        self._files = dict(files)

    def call(self, mission: str, context_dir: Path | None, label: str, *, role: str = "improver_author",
             harvest: str | None = None, timeout: int = 3600, task_id: str = "adhoc", round_index: int | None = None,
             read_only_workspace: bool = False) -> ProposerReply:
        if role == "selector" or "```choice" in mission:
            # Prefer a candidate that ran with an edited tree (`+CAND`), else A.
            pick = "A"
            cdir = Path(context_dir) / "candidates" if context_dir is not None else None
            if cdir is not None and cdir.is_dir():
                cands = sorted(p.stem for p in cdir.glob("*.md") if "+CAND " in p.read_text(encoding="utf-8", errors="replace"))
                pick = cands[0] if cands else "A"
            return ProposerReply(label=label, text=f"<why>{pick}</why>\n```choice\n{pick}\n```", ok=True, replayed=True)
        hdir = Path(context_dir) / "harness" if context_dir is not None else None
        if hdir is not None and harvest:
            for rel, body in self._files.items():
                p = hdir / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(body, encoding="utf-8")
        return ProposerReply(label=label, text="<notes>wrote configured tree</notes>", ok=True, replayed=True, harvested_dir=hdir)


@needs_tasks
def test_step2_ablations_run_before_derivation_strip_harmful_component_and_record_negative_credit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D: ablations run BEFORE generic derivation; a negative intervention-supported skill (and its
    trigger line) is stripped before deriving and re-executing; the stripped tree promotes clean and
    negative component credit is recorded in the archive."""
    _with_pointers(monkeypatch)
    files = {
        "guardrails.md": f"- {MARKER}: reproduce first.\n",
        "systemprompt.md": "- When editing entry points, load `entry-point-matrix` (`skills/entry-point-matrix/SKILL.md`).\n- Always verify tests.\n",
        "skills/entry-point-matrix/SKILL.md": "---\nname: entry-point-matrix\ndescription: Check entry points\n---\nBad rule.\n",
    }

    call_order: list[str] = []

    def score_fn(tree: Mapping[str, str], _run_id: str) -> float:
        has_good = MARKER in tree.get("guardrails.md", "")
        has_bad = "skills/entry-point-matrix/SKILL.md" in tree
        if has_good and has_bad:
            return 0.5
        if has_good and not has_bad:
            return 1.0
        return 0.0

    bundles = {TASK_A: _bundle(TASK_A, tmp_path / "b")}
    stream = _stream(tmp_path)
    runner = _custom_runner(tmp_path, stream, improver=_TreeWritingImprover(files), score_fn=score_fn,
                            on_call=lambda rid, _t: call_order.append(rid), base_runs=2)
    rep = stream.run_stream(_tasks(bundles, [TASK_A]), runner)
    assert not rep["errors"] and rep["p16_propensities_passed"], rep

    # 1. Ablations executed BEFORE re-execution (`-abl` precedes `-rx`).
    abl_idx = [i for i, r in enumerate(call_order) if "-abl" in r]
    rx_idx = [i for i, r in enumerate(call_order) if "-rx" in r]
    assert abl_idx and rx_idx and max(abl_idx) < min(rx_idx), call_order

    art = _staged(tmp_path, 0, TASK_A)
    # 2. Harmful skill identified and stripped before derivation.
    assert art["telemetry"]["harmful_components_stripped"] == ["skills/entry-point-matrix"]
    derived = art["derived_candidate"]
    assert derived is not None and derived["valid"]
    assert "skills/entry-point-matrix/SKILL.md" not in derived["generic_tree"]
    assert "entry-point-matrix" not in derived["generic_tree"].get("systemprompt.md", "")
    assert "Always verify tests." in derived["generic_tree"].get("systemprompt.md", "")
    assert derived["harmful_components_stripped"] == ["skills/entry-point-matrix"]
    # 3. Re-execution ran on the STRIPPED tree and scored 1.0, 1.0 (not 0.5, 0.5), then promoted.
    assert art["reexecution"]["outcomes"] == [1.0, 1.0]
    active = stream.archive.active_entries()
    assert len(active) == 1 and "skills/entry-point-matrix/SKILL.md" not in active[0].tree
    # 4. Negative component credit recorded in the archive.
    neg_rows = stream.archive.component_credits.get("skills/entry-point-matrix", [])
    assert neg_rows and neg_rows[0]["label"] == "intervention-supported" and neg_rows[0]["graded_diff"] == -0.5


@needs_tasks
def test_step2_stripping_only_component_skips_derivation_cleanly(tmp_path: Path) -> None:
    """When the only changed component is proven harmful, stripping reverts to parent and skips derivation."""
    files = {"skills/bad-only/SKILL.md": "---\nname: bad-only\ndescription: Bad\n---\nHarmful.\n",
             "systemprompt.md": "- Load `bad-only`.\n"}

    def score_fn(tree: Mapping[str, str], _run_id: str) -> float:
        return 0.5 if "skills/bad-only/SKILL.md" in tree else 1.0

    bundles = {TASK_A: _bundle(TASK_A, tmp_path / "b")}
    stream = _stream(tmp_path)
    runner = _custom_runner(tmp_path, stream, improver=_TreeWritingImprover(files), score_fn=score_fn, base_runs=2)
    rep = stream.run_stream(_tasks(bundles, [TASK_A]), runner)
    assert not rep["errors"], rep
    art = _staged(tmp_path, 0, TASK_A)
    assert art["telemetry"]["harmful_components_stripped"] == ["skills/bad-only"]
    assert art["telemetry"]["derivation_skipped"] == "harmful_components_stripped_to_parent"
    assert art["derived_candidate"] is None
    assert stream.archive.component_credits["skills/bad-only"][0]["graded_diff"] == -0.5


def test_step2_negative_component_credit_penalizes_active_parent_selection(tmp_path: Path) -> None:
    """D: active parents carrying components with net negative intervention-supported credit receive a
    bounded penalty in parent selection (`_selection_scores` and selection probabilities)."""
    arch = HarnessArchive(tmp_path / "arch")
    good_tree = {"guardrails.md": "- Good rule.\n", "skills/good-skill/SKILL.md": "---\nname: good-skill\ndescription: Good\n---\nBody.\n",
                 "systemprompt.md": "- Load `good-skill`.\n"}
    bad_tree = {"guardrails.md": "- Good rule.\n", "skills/bad-skill/SKILL.md": "---\nname: bad-skill\ndescription: Bad\n---\nBody.\n",
                "systemprompt.md": "- Load `bad-skill`.\n"}
    e_good, _ = arch.submit_derived_candidate(source_tree=good_tree, splitter_fn=lambda _: [], origin_task_id="t1", origin_group_id="g1")
    e_bad, _ = arch.submit_derived_candidate(source_tree=bad_tree, splitter_fn=lambda _: [], origin_task_id="t2", origin_group_id="g2")
    arch.record_reexecution(e_good.tree_id, replicate_outcomes=[1.0, 1.0])
    arch.record_reexecution(e_bad.tree_id, replicate_outcomes=[1.0, 1.0])
    arch.promote_block_candidates("block-000")
    assert set(e.tree_id for e in arch.active_entries()) == {e_good.tree_id, e_bad.tree_id}

    # Before negative credit, scores are equal.
    scores_before = arch._selection_scores(arch.active_entries())
    assert scores_before[e_good.tree_id] == scores_before[e_bad.tree_id]
    assert arch.negative_component_penalty(e_bad) == 0.0

    # Non-intervention-supported credit never applies a penalty.
    assert arch.credit_component("skills/bad-skill", task_id="t3", evidence_label="association", graded_diff=-1.0) is False
    assert arch.negative_component_penalty(e_bad) == 0.0

    # Negative intervention-supported credit penalizes `e_bad` and lowers its selection probability.
    assert arch.credit_component("skills/bad-skill", task_id="t3", evidence_label="intervention-supported", graded_diff=-0.6,
                                 detail={"after_component_hash": component_content_hash(e_bad.tree, "skills/bad-skill")}) is True
    arch.refit_parent_selection("block-001")
    assert arch.negative_component_penalty(e_bad) == pytest.approx(0.15)
    assert arch.negative_component_penalty(e_good) == 0.0
    scores_after = arch._selection_scores(arch.active_entries())
    assert scores_after[e_bad.tree_id] < scores_after[e_good.tree_id]
    dec = arch.select_parent(start_mode="parent", seed=7)
    assert dec.probabilities[e_good.tree_id] > dec.probabilities[e_bad.tree_id]


def test_strip_harmful_components_removes_files_and_dangling_triggers() -> None:
    parent = {"guardrails.md": "- Base rule.\n"}
    chosen = {
        "guardrails.md": "- Base rule.\n- Extra rule.\n",
        "skills/bad/SKILL.md": "---\nname: bad\ndescription: Bad\n---\nDo bad.\n",
        "systemprompt.md": "- Load `bad` (`skills/bad/SKILL.md`).\n- Keep this line.\n",
    }
    stripped, names = strip_harmful_components(chosen, parent, ["skills/bad"])
    assert names == ["skills/bad"]
    assert "skills/bad/SKILL.md" not in stripped
    assert stripped["systemprompt.md"] == "- Keep this line.\n"
    assert stripped["guardrails.md"] == chosen["guardrails.md"]


# ── Step 3 (A): fixed parallel ablations, default up to 4 components, off switch ────────────


@needs_tasks
def test_step3_fixed_ablations_run_in_parallel_default_4_components_and_off_switch(tmp_path: Path) -> None:
    """A: ablations default to up to 4 components, execute concurrently under `rollout_workers > 1`,
    and respect the `ablations` off-switch."""
    files = {
        "guardrails.md": f"- {MARKER}: rule 1.\n",
        "systemprompt.md": "- Load `s1`, `s2`, `s3`.\n",
        "skills/s1/SKILL.md": "---\nname: s1\ndescription: One\n---\nOne.\n",
        "skills/s2/SKILL.md": "---\nname: s2\ndescription: Two\n---\nTwo.\n",
        "skills/s3/SKILL.md": "---\nname: s3\ndescription: Three\n---\nThree.\n",
        "LongTermMEMORY.md": "- Note.\n",
    }
    in_flight = 0
    max_in_flight = 0
    mu = threading.Lock()
    barrier = threading.Barrier(2, timeout=10)

    def on_call(run_id: str, _tree: Mapping[str, str]) -> None:
        nonlocal in_flight, max_in_flight
        if "-abl" not in run_id:
            return
        with mu:
            in_flight += 1
            max_in_flight = max(max_in_flight, in_flight)
        try:
            barrier.wait()
        except threading.BrokenBarrierError:
            pass
        time.sleep(0.01)
        with mu:
            in_flight -= 1

    bundles = {TASK_A: _bundle(TASK_A, tmp_path / "b")}
    stream = _stream(tmp_path / "on")
    runner = _custom_runner(
        tmp_path / "on", stream, improver=_TreeWritingImprover(files),
        score_fn=lambda tree, _r: 1.0 if MARKER in tree.get("guardrails.md", "") else 0.0,
        on_call=on_call, rollout_workers=4, base_runs=2,
    )
    assert runner.cfg.max_ablation_components == 4 and runner.cfg.ablations is True
    rep = stream.run_stream(_tasks(bundles, [TASK_A]), runner)
    assert not rep["errors"] and rep["p16_propensities_passed"], rep
    art = _staged(tmp_path / "on", 0, TASK_A)
    loo = [r for r in art["telemetry"]["ablations"] if r.get("estimand") == "leave-one-out"]
    assert len(loo) == 4  # 6 changed components capped at default 4
    assert max_in_flight >= 2, f"expected parallel ablation rollouts, saw max_in_flight={max_in_flight}"

    # Off switch disables fixed ablations completely.
    stream_off = _stream(tmp_path / "off", mechanisms={"ablations": False})
    runner_off = _custom_runner(
        tmp_path / "off", stream_off, improver=_TreeWritingImprover(files),
        score_fn=lambda tree, _r: 1.0 if MARKER in tree.get("guardrails.md", "") else 0.0,
        mechanisms={"ablations": False}, base_runs=2,
    )
    rep_off = stream_off.run_stream(_tasks(bundles, [TASK_A]), runner_off)
    assert not rep_off["errors"], rep_off
    art_off = _staged(tmp_path / "off", 0, TASK_A)
    assert art_off["telemetry"]["ablations"] == []
    assert not [d for d in art_off["decisions"] if d.get("kind") == "ablation"]


# ── Step 4 (C): base-relative outcome association for the improver library ───────────────────


def test_step4_base_relative_outcome_association_and_neutral_channel_recording(tmp_path: Path) -> None:
    """C: improver outcome association compares candidate outcome to base mean with margin δ = 0.10;
    neutral results (e.g. 0.93 vs 0.93 on gson-b8bc58254c) record exposure and application ONLY."""
    out = RecursionOutcome(task_id="t", mode="adapted", base_runs=2, rounds=1)
    out.stages = [
        StageRecord(label="inv1", dim="INV", tree={}, notes="applied-lesson: les:1"),
        StageRecord(label="dom1", dim="DOM", tree={}, notes="applied-lesson: les:1"),
        StageRecord(label="agg1", dim="AGG", tree={}, notes="applied-lesson: les:1"),
    ]
    for lbl in ("base1", "base2", "inv1", "dom1", "agg1"):
        out.rollouts[lbl] = RunView(label=lbl, run_id=f"r-{lbl}", run_dir=Path("/nonexistent"),
                                    ok=True, delivered=True, harness_fingerprint="h")
    log = [{"stage": "propose", "t": 1, "selected": ["les:1"]}, {"stage": "compose", "t": 1, "selected": ["les:1"]}]

    # Case 1: base = 0.50; inv1 = 0.90 (positive), dom1 = 0.55 (neutral, within 0.10), agg1 = 0.20 (negative).
    q_map = {"r-base1": 0.5, "r-base2": 0.5, "r-inv1": 0.9, "r-dom1": 0.55, "r-agg1": 0.2}
    events = {e["stage_label"]: e for e in improver_channel_events(log, out, lambda rv: q_map[rv.run_id], delta=0.10)}
    assert (events["inv1"]["outcome_association"], events["inv1"]["outcome_passed"]) == ("positive", True)
    assert (events["dom1"]["outcome_association"], events["dom1"]["outcome_passed"]) == ("neutral", None)
    assert (events["agg1"]["outcome_association"], events["agg1"]["outcome_passed"]) == ("negative", False)

    # Case 2: base = 0.9333 and all candidates = 0.9333 (the live gson-b8bc58254c scenario) -> all neutral.
    q_flat = {k: 0.9333 for k in q_map}
    flat_events = improver_channel_events(log, out, lambda rv: q_flat[rv.run_id], delta=0.10)
    assert all(e["applied"] and e["outcome_association"] == "neutral" and e["outcome_passed"] is None for e in flat_events)

    # Case 3: missing base labels -> unavailable (never treated as 0).
    miss_events = improver_channel_events(log, out, lambda rv: 1.0, base_outcomes=[None, None], delta=0.10)
    assert all(e["outcome_association"] == "unavailable" and e["outcome_passed"] is None for e in miss_events)

    # Commit-time recording: neutral applications increment exposure + application ONLY, zero associations.
    from types import SimpleNamespace
    from core.b2_library import LessonCandidate, LibraryConsolidator

    store = KnowledgeStore(tmp_path / "imp_store")
    store.register_pointer("ev:1", kind="event", evidence_class=EvidenceClass.T0)
    cons = LibraryConsolidator(store, require_pointers=True)
    res = cons.consolidate_candidate(
        LessonCandidate("c1", "t0", "g0", "evoh/improve/java", "cue", "proc", "java", "bugfix",
                        (SourcePointer("ev:1", "event", EvidenceClass.T0),), "epoch:1", None),
        record_time=10.0,
    )
    lid = res.created_revision_id
    neutral_evs = [{**e, "lesson_id": lid} for e in flat_events]
    rec = _record_improver_channels(SimpleNamespace(improver_store=store), [(None, e) for e in neutral_evs], record_time=20.0)
    assert rec["exposures"] == 3 and rec["applications"] == 3 and rec["neutral_applications"] == 3
    assert rec["positive_associations"] == 0 and rec["negative_associations"] == 0
    head = max(store.list_lessons(active_only=False, include_archived=True), key=lambda l: l.envelope.record_time)
    ch = head.envelope.channels
    assert (ch.exposure, ch.application, ch.outcome_association, ch.negative_associations, ch.observed_harm) == (3, 3, (), (), ())


# ── Step 5 (B): add-one contrasts for redundant winning bundles ──────────────────────────────


@needs_tasks
def test_step5_add_one_contrasts_fire_for_redundant_winning_bundle_and_feed_b2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B: when a multi-component bundle beats base by >= δ (0 -> 1) and all leave-one-out ablations are
    inconclusive (redundant components: either alone suffices), add-one contrasts run (parent + comp),
    are labelled `estimand="add-one"`, credit components, and enable B2 reflection."""
    _with_pointers(monkeypatch)
    files = {
        "guardrails.md": "- REDUNDANT_A: rule A.\n",
        "skills/helper/SKILL.md": "---\nname: helper\ndescription: Helper\n---\nREDUNDANT_B: rule B.\n",
        "systemprompt.md": "- Load `helper`.\n",
    }

    def score_fn(tree: Mapping[str, str], _run_id: str) -> float:
        has_a = "REDUNDANT_A" in tree.get("guardrails.md", "")
        has_b = "REDUNDANT_B" in tree.get("skills/helper/SKILL.md", "")
        return 1.0 if (has_a or has_b) else 0.0

    bundles = {TASK_A: _bundle(TASK_A, tmp_path / "b")}
    stream = _stream(tmp_path)
    runner = _custom_runner(tmp_path, stream, improver=_TreeWritingImprover(files), score_fn=score_fn, base_runs=2, rollout_workers=2)
    rep = stream.run_stream(_tasks(bundles, [TASK_A]), runner)
    assert not rep["errors"] and rep["p16_propensities_passed"], rep

    art = _staged(tmp_path, 0, TASK_A)
    # Leave-one-out ran and found nothing; add-one contrast then ran and supported both redundant components.
    loo = [r for r in art["telemetry"]["ablations"] if r.get("estimand") == "leave-one-out"]
    add1 = [r for r in art["telemetry"]["ablations"] if r.get("estimand") == "add-one"]
    assert loo and all(r["label"] == "inconclusive" for r in loo), loo
    assert add1, "expected add-one contrasts to run when redundant bundle beat base"
    add1_by_comp = {r["component"]: r for r in add1}
    assert add1_by_comp["guardrails.md"]["label"] == "intervention-supported"
    assert add1_by_comp["guardrails.md"]["detail"]["estimand"] == "add-one"
    assert add1_by_comp["skills/helper"]["label"] == "intervention-supported"
    assert add1_by_comp["skills/helper"]["detail"]["estimand"] == "add-one"
    assert add1_by_comp["systemprompt.md"]["label"] == "inconclusive"

    # Fixed add-one decision logged; B2 reflection wrote candidates backed by add-one evidence; credits recorded.
    assert any(d.get("kind") == "add_one_contrast" and d.get("randomized") is False for d in art["decisions"])
    assert any(c.get("estimand") == "add-one" and c["component"] == "guardrails.md" for c in art["component_credits"])
    assert stream.archive.component_credits["guardrails.md"][0]["detail"]["estimand"] == "add-one"
    refl_decs = {d["component"]: d["decision"] for d in art["telemetry"]["b2_reflection"]["decisions"]}
    assert refl_decs.get("guardrails.md") == "candidate"
    applied = rep["block_reports"][0]["improver_consolidation"]["applied"]
    assert any(r["op"] == "add" and r["applied"] for r in applied), applied


@needs_tasks
def test_step5_add_one_does_not_fire_when_bundle_does_not_beat_base(tmp_path: Path) -> None:
    """When base already passes (1.0) and the bundle also passes (1.0), add-one contrasts do not run."""
    files = {"guardrails.md": "- Rule A.\n", "LongTermMEMORY.md": "- Note B.\n"}
    bundles = {TASK_A: _bundle(TASK_A, tmp_path / "b")}
    stream = _stream(tmp_path)
    runner = _custom_runner(tmp_path, stream, improver=_TreeWritingImprover(files), score_fn=lambda _t, _r: 1.0, base_runs=2)
    rep = stream.run_stream(_tasks(bundles, [TASK_A]), runner)
    assert not rep["errors"], rep
    art = _staged(tmp_path, 0, TASK_A)
    assert not [r for r in art["telemetry"]["ablations"] if r.get("estimand") == "add-one"]
    assert not [d for d in art["decisions"] if d.get("kind") == "add_one_contrast"]


def test_plan_add_one_contrasts_builds_single_component_trees() -> None:
    base = {"guardrails.md": "- base\n"}
    adopted = {"guardrails.md": "- base\n- extra\n", "skills/s1/SKILL.md": "---\nname: s1\ndescription: S1\n---\nBody\n"}
    specs = plan_add_one_contrasts(adopted, base, [])
    by_comp = {s.component: s for s in specs}
    assert set(by_comp) == {"guardrails.md", "skills/s1"}
    assert by_comp["guardrails.md"].estimand == "add-one" and by_comp["guardrails.md"].spec_id.startswith("add1:")
    assert by_comp["guardrails.md"].ablated_tree == {"guardrails.md": "- base\n- extra\n"}
    assert by_comp["skills/s1"].ablated_tree == {
        "guardrails.md": "- base\n- When S1, load the `s1` skill.\n",
        "skills/s1/SKILL.md": "---\nname: s1\ndescription: S1\n---\nBody\n",
    }
    assert by_comp["skills/s1"].intervention_paths == ("guardrails.md", "skills/s1/SKILL.md")


# ── Step 6 (F): continue a stream from another stream's published state ──────────────────────


@needs_tasks
def test_step6_from_state_preserves_state_records_lineage_and_epoch_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """F: a new stream initialized with `from_state=<stream1>/state/v0001` under a new epoch copies
    archive, bank, library and learners, records lineage & epoch boundary, inherits stream1's active
    parent and flags earlier-epoch lessons/parents as unvalidated_for_epoch, while leaving stream1 immutable."""
    _with_pointers(monkeypatch)
    bundles = {t: _bundle(t, tmp_path / "b") for t in (TASK_A, TASK_B)}

    # Stream 1 under epoch:v1 commits block 0 (promotes active parent + admits improver lesson).
    s1 = BlockFrozenStreamRunner(out_dir=tmp_path / "s1", block_size=1, parallel=1, clock=lambda: 1_000.0, infra_epoch="epoch:v1")
    r1 = s1.run_stream(_tasks(bundles, [TASK_A]), _runner(tmp_path / "r1", s1, infra_epoch="epoch:v1"))
    assert not r1["errors"] and r1["blocks"] == 1
    v1_dir = tmp_path / "s1" / "state" / "v0001"
    s1_digest_before = s1.state_digest()
    s1_parent_ids = [e.tree_id for e in s1.archive.active_entries()]
    assert len(s1_parent_ids) == 1

    # Stream 2 under epoch:v2 starts from s1/state/v0001.
    s2 = BlockFrozenStreamRunner(
        out_dir=tmp_path / "s2", block_size=1, parallel=1, clock=lambda: 2_000.0,
        infra_epoch="epoch:v2", from_state=v1_dir,
    )
    lineage = s2.from_state_lineage()
    assert lineage is not None
    assert lineage["source_version"] == "v0001"
    assert lineage["source_infra_epoch"] == "epoch:v1"
    assert lineage["target_infra_epoch"] == "epoch:v2"
    assert lineage["epoch_boundary"] is True
    assert lineage["source_state_digest"] == s1_digest_before
    assert len(lineage["lineage"]) == 1
    assert s2.blocks_committed() == 0
    assert [e.tree_id for e in s2.archive.active_entries()] == s1_parent_ids

    # Stream 2 block 0 inherits s1's active parent and retrieves s1's improver lesson flagged unvalidated_for_epoch.
    imp2 = ScriptedImprover()
    r2 = s2.run_stream(_tasks(bundles, [TASK_B]), _runner(tmp_path / "r2", s2, improver=imp2, infra_epoch="epoch:v2"))
    assert not r2["errors"] and r2["blocks"] == 1 and r2["from_state"]["epoch_boundary"] is True
    art_b = json.loads((tmp_path / "s2" / "blocks" / "block-000" / "staging" / f"{TASK_B}.json").read_text())
    assert art_b["parent_decision"]["action"] == s1_parent_ids[0]
    # Editor context views flag both earlier-epoch archive parent and earlier-epoch improver lesson.
    seen_ctxs = [p for role, tid, p in imp2.contexts if tid == TASK_B and role == "improver_author" and p is not None]
    assert seen_ctxs
    assert "[unvalidated_for_epoch]" in (seen_ctxs[0] / "archive" / "README.md").read_text()
    assert any((p / "lessons.md").is_file() and "(unvalidated for this epoch)" in (p / "lessons.md").read_text() for p in seen_ctxs)

    # Stream 1's published version is completely untouched.
    assert BlockFrozenStreamRunner(out_dir=tmp_path / "s1", block_size=1, clock=lambda: 1_000.0, infra_epoch="epoch:v1").state_digest() == s1_digest_before

    # Resume with the SAME from_state is idempotent; resuming with a DIFFERENT from_state is refused.
    s2_same = BlockFrozenStreamRunner(out_dir=tmp_path / "s2", block_size=1, parallel=1, clock=lambda: 2_000.0,
                                      infra_epoch="epoch:v2", from_state=v1_dir)
    assert s2_same.blocks_committed() == 1
    with pytest.raises(StreamDefinitionError):
        BlockFrozenStreamRunner(out_dir=tmp_path / "s2", block_size=1, parallel=1, clock=lambda: 2_000.0,
                                infra_epoch="epoch:v2", from_state=tmp_path / "s1" / "state" / "v0000")

    # Chaining Stream 3 from Stream 2's v0001 preserves a 2-hop lineage.
    s3 = BlockFrozenStreamRunner(out_dir=tmp_path / "s3", block_size=1, parallel=1, clock=lambda: 3_000.0,
                                 infra_epoch="epoch:v3", from_state=tmp_path / "s2" / "state" / "v0001")
    assert len(s3.from_state_lineage()["lineage"]) == 2
    assert [e["source_infra_epoch"] for e in s3.from_state_lineage()["lineage"]] == ["epoch:v1", "epoch:v2"]


@needs_tasks
def test_step6_cli_from_state_validation_and_dry_run(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """CLI rejects invalid --from-state paths cleanly and wires valid ones into --dry-run plans."""
    # Invalid paths: missing dir and .tmp dir.
    rc = evoh_cli_main(["stream", "--out-dir", str(tmp_path / "out"), "--task", TASK_A, "--dry-run",
                        "--from-state", str(tmp_path / "nonexistent")])
    assert rc == 2 and "refused" in capsys.readouterr().out

    bad_tmp = tmp_path / "v0001.tmp"
    bad_tmp.mkdir()
    rc = evoh_cli_main(["stream", "--out-dir", str(tmp_path / "out"), "--task", TASK_A, "--dry-run",
                        "--from-state", str(bad_tmp)])
    assert rc == 2 and "refused" in capsys.readouterr().out

    # Valid published state version from a fresh stream's v0000.
    src = BlockFrozenStreamRunner(out_dir=tmp_path / "src", block_size=1, clock=lambda: 1_000.0, infra_epoch="epoch:src")
    v0 = src.out_dir / "state" / "v0000"
    rc = evoh_cli_main(["stream", "--out-dir", str(tmp_path / "dst"), "--task", TASK_A, "--dry-run",
                        "--from-state", str(v0)])
    assert rc == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["from_state"]["source_version"] == "v0000"
    assert plan["from_state"]["source_infra_epoch"] == "epoch:src"
    assert plan["qualification"]["max_ablation_components"] == 4
    assert plan["qualification"]["ablations"] is True


LIVE_IC = Path(__file__).resolve().parents[3] / "work" / "evoh-b" / "live-lifecycle-20261210" / "improver-check" / "stream2"


@pytest.mark.skipif(
    not (LIVE_IC / "blocks" / "block-000" / "work" / "gson-b8bc58254c" / "attempt-2" / "improver_audit"
         / "gson-b8bc58254c.agg1.a1.response.md").is_file(),
    reason="recorded improver check runs missing",
)
def test_step4_live_gson_b8bc58254c_replay_records_neutral_applications_not_negative(tmp_path: Path) -> None:
    """Decision C on the recorded 2026-12-10 live improver-check data (`gson-b8bc58254c`): every run
    (base and candidates) scored 0.9333 (14/15). With base-relative outcome association (δ=0.10), all
    three editor citations record exposure + application ONLY and zero negative associations."""
    from types import SimpleNamespace
    import re

    def notes_of(label: str) -> str:
        raw = (LIVE_IC / "blocks" / "block-000" / "work" / "gson-b8bc58254c" / "attempt-2" / "improver_audit"
               / f"gson-b8bc58254c.{label}.a1.response.md").read_text(encoding="utf-8")
        m = re.search(r"<notes>(.*?)</notes>", raw, re.S)
        return m.group(1) if m else raw

    staged = json.loads((LIVE_IC / "blocks" / "block-000" / "staging" / "gson-b8bc58254c.json").read_text())
    quality = {o["label"].split("-main-")[-1]: o["quality"] for o in staged["visibility_observations"]}
    stages = [SimpleNamespace(label=lbl, notes=notes_of(lbl)) for lbl in ("inv1", "dom1", "agg1")]
    rollouts = {lbl: SimpleNamespace(run_id=f"gson-b8bc58254c-main-{lbl}") for lbl in ("base1", "base2", "inv1", "dom1", "agg1")}
    outcome = SimpleNamespace(stages=stages, rollouts=rollouts)
    events = improver_channel_events(
        staged["telemetry"]["improver_retrieval"],
        outcome,
        lambda rv: quality[rv.run_id.split("-main-")[-1]],
        base_outcomes=staged["base_run_outcomes"],
        delta=0.10,
    )
    assert len(events) == 3
    assert all(e["applied"] and e["outcome_association"] == "neutral" and e["outcome_passed"] is None for e in events), events

    root = tmp_path / "v"
    shutil.copytree(LIVE_IC / "state" / "v0001", root)
    st = SimpleNamespace(improver_store=KnowledgeStore(root / "improver_store"))
    out = _record_improver_channels(st, [(None, e) for e in events], record_time=2e9)
    assert out["exposures"] == 3 and out["applications"] == 3 and out["neutral_applications"] == 3
    assert out["positive_associations"] == 0 and out["negative_associations"] == 0 and not out["skipped"]
    head = max(st.improver_store.list_lessons(active_only=False, include_archived=True), key=lambda l: l.envelope.record_time)
    ch = head.envelope.channels
    assert (ch.exposure, ch.application, ch.outcome_association, ch.negative_associations, ch.observed_harm) == (3, 3, (), (), ())

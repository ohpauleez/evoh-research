"""C11 and improver-library lifecycle wiring (zero spend): ablation evidence reaches B2, forced vs randomized
ablation purchases, the seed C11 program offered to executor runs, refused sub-calls kept out of LID (b), and
the lifecycle coverage report."""
from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any

import pytest

from core.block_stream import BlockFrozenStreamRunner
from tests.test_b_design_conformance import TASK_A, _bundle, _runner, _stream, _tasks, needs_tasks


def _with_pointers(monkeypatch: pytest.MonkeyPatch) -> None:
    """The fake executor leaves no trajectory events, so B1 rows cite nothing. Give every row the selected
    run's registered hidden-outcome pointer, keeping each row's LABEL: lessons then depend on the label only."""
    import core.b2_library as B2

    real = B2.reflect_on_task

    def reflect(**kw: Any) -> Any:
        rep, ptr = kw["report"], kw["d_class_pointer_id"]
        rows = tuple(dataclasses.replace(r, supporting_pointers=(ptr,)) for r in rep.edit_rows)
        return real(**{**kw, "report": dataclasses.replace(rep, edit_rows=rows)})

    monkeypatch.setattr(B2, "reflect_on_task", reflect)


def _staged(tmp: Path) -> dict[str, Any]:
    return json.loads((tmp / "stream" / "blocks" / "block-000" / "staging" / f"{TASK_A}.json").read_text())


@needs_tasks
def test_forced_ablations_turn_b1_rows_into_intervention_evidence_and_b2_writes_a_lesson(tmp_path: Path,
                                                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    """The fake executor passes only with the editor-written MARKER rule (`guardrails.md`). Ablating that
    component fails both replicates: the rows of the edits that wrote it become intervention-supported, B2
    reflection writes a lesson for exactly that component, and the block end admits it. Without ablations every
    row stays unsupported and B2 answers NO_ENTRY (the live outcome of 2026-12-09)."""
    from core.lifecycle_report import lifecycle_report

    _with_pointers(monkeypatch)
    bundles = {TASK_A: _bundle(TASK_A, tmp_path / "b")}

    control = _stream(tmp_path / "control")
    rep0 = control.run_stream(_tasks(bundles, [TASK_A]), _runner(tmp_path / "control", control, ablations=False))
    assert not rep0["errors"], rep0
    c0 = _staged(tmp_path / "control")
    assert {d["decision"] for d in c0["telemetry"]["b2_reflection"]["decisions"]} == {"NO_ENTRY"}
    assert not c0["improver_lesson_candidates"] and not c0["telemetry"]["ablations"]

    stream = _stream(tmp_path)
    rep = stream.run_stream(_tasks(bundles, [TASK_A]), _runner(tmp_path, stream))
    assert not rep["errors"] and rep["p16_propensities_passed"], rep
    a = _staged(tmp_path)
    fixed = [d for d in a["decisions"] if d.get("kind") == "ablation"]
    assert len(fixed) == 1 and fixed[0]["behavior"] == "fixed" and fixed[0]["randomized"] is False and fixed[0]["propensity"] == 1.0
    abl = {r["component"]: r for r in a["telemetry"]["ablations"]}
    assert abl["guardrails.md"]["label"] == "intervention-supported" and abl["guardrails.md"]["graded_diff"] == 1.0
    assert all(v["label"] != "intervention-supported" for k, v in abl.items() if k != "guardrails.md")
    decisions = {d["component"]: d["decision"] for d in a["telemetry"]["b2_reflection"]["decisions"]}
    assert decisions["guardrails.md"] == "candidate" and decisions.get("policies/c10_work.json", "NO_ENTRY") == "NO_ENTRY"
    assert a["improver_lesson_candidates"] and a["component_credits"]
    applied = rep["block_reports"][0]["improver_consolidation"]["applied"]
    assert any(r["op"] == "add" and r["applied"] for r in applied), applied

    cov = {r["transition"]: r["observed"] for r in lifecycle_report([tmp_path / "stream"])["transitions"]}
    assert cov["imp.ablation.fixed"] == 1 and cov["imp.intervention_supported"] >= 1
    assert cov["imp.reflection_candidate"] >= 1 and cov["imp.admitted"] >= 1


@needs_tasks
def test_fixed_ablations_are_non_randomized_while_b3_keeps_randomized_replicates(tmp_path: Path) -> None:
    """Decision A: ablations run as a fixed non-randomized main-arm step; B3 keeps randomized replicate purchases."""
    bundles = {TASK_A: _bundle(TASK_A, tmp_path / "b")}
    stream = _stream(tmp_path)
    rep = stream.run_stream(_tasks(bundles, [TASK_A]), _runner(tmp_path, stream, purchases=("extra_replicate",)))
    assert not rep["errors"] and rep["p16_propensities_passed"], rep
    decs = _staged(tmp_path)["decisions"]
    abl = [x for x in decs if x.get("kind") == "ablation"]
    assert len(abl) == 1 and abl[0]["randomized"] is False and abl[0]["behavior"] == "fixed" and abl[0]["propensity"] == 1.0
    rep_d = [x for x in decs if x.get("kind") == "b3_purchase" and x.get("purchase_kind") == "extra_replicate"]
    assert len(rep_d) == 1 and rep_d[0]["randomized"] is True
    assert rep_d[0]["propensity"] == rep_d[0]["probabilities"][rep_d[0]["action"]]
    assert "lid_satisfied" in rep_d[0]["features"]  # the context B3 decided on is logged with the decision


@needs_tasks
def test_seed_programs_are_offered_to_executor_runs_only_when_c11_is_on(tmp_path: Path) -> None:
    from tests.test_b_design_conformance import FakeLauncher

    bundles = {TASK_A: _bundle(TASK_A, tmp_path / "b")}
    for name, kw, offered in (("seed", {"seed_programs": True}, True), ("off", {"seed_programs": True,
                                                                             "mechanisms": {"c11_programs": False}}, False),
                              ("default", {}, False)):
        stream = BlockFrozenStreamRunner(out_dir=tmp_path / name, block_size=1, clock=lambda: 1_000.0,
                                         mechanisms=kw.get("mechanisms"))
        made: list[FakeLauncher] = []
        rep = stream.run_stream(_tasks(bundles, [TASK_A]), _runner(tmp_path / f"r-{name}", stream, launchers=made, **kw))
        assert not rep["errors"], rep
        settings = [c["settings"] for fl in made for c in fl.calls]
        assert settings and all(s["profile"].endswith("+programs") is offered for s in settings), (name, settings[:1])
        assert all(bool(s.get("seed_programs")) is offered for s in settings), name


def test_a_refused_sub_call_is_not_an_oracle_checked_sub_call(tmp_path: Path) -> None:
    """A sub-call the envelope refused returns no answer: it is not a failed oracle check for LID condition (b); an
    answer outside the contract (`unparsed`) still is. Only checks linked to a dispatched call that names the entry
    count (M4, 2026-12-17): the program's own `lm_relation` without such a call is recorded unlinked, never counted."""
    import hashlib

    from core.programs import OracleEvidence, oracle_java_entry_point

    src = tmp_path / "src" / "main" / "java" / "p" / "A.java"
    src.parent.mkdir(parents=True)
    src.write_text("package p;\npublic class A {\n  public void value(int x) {}\n  public void value(String s) {}\n"
                   "  public void value(long y) {}\n}\n")
    rel = "src/main/java/p/A.java"

    def entry(line: int, lm: str, call: int) -> dict[str, Any]:
        return {"file": rel, "line": line, "class_name": "A", "method": "value", "modifiers": "public", "params": "",
                "relation": "overload", "pointer": f"{rel}:{line}", "lm_relation": lm, "lm_call": call}

    out = {"abstained": False, "entry_points": [entry(4, "overload", 0), entry(5, "error", 1), entry(3, "unparsed", 2)]}
    out["pointers"] = [e["pointer"] for e in out["entry_points"]]
    prompts = [f"Target method: A.value\nCandidate: value() declared in {rel}:{line}\n" for line in (4, 5, 3)]
    replies = ["OVERLOAD", None, "maybe"]  # the second call was refused: no reply
    digest = [hashlib.sha256(p.encode()).hexdigest()[:16] for p in prompts]
    ev = OracleEvidence(
        subcall_inputs=tuple({"call": i, "digest": d, "chars": len(p)} for i, (d, p) in enumerate(zip(digest, prompts))),
        host_calls=tuple({"digest": d, "chars": len(p), "response": r, "outcome": "answered" if r else "refused"}
                         for d, p, r in zip(digest, prompts, replies)),
        prompts=dict(zip(digest, prompts)))
    report = oracle_java_entry_point(tmp_path, {"class_name": "A", "method_name": "value"}, out, "h", evidence=ev)
    passed = sorted(c.oracle_passed for c in report.subcall_checks)
    assert passed == [False, True], report.subcall_checks  # the refused call contributes no check
    assert all(c.linked for c in report.subcall_checks)
    unlinked = oracle_java_entry_point(tmp_path, {"class_name": "A", "method_name": "value"}, out, "h")  # no runtime evidence
    assert [(c.linked, c.oracle_passed) for c in unlinked.subcall_checks] == [(False, None), (False, None)]


@needs_tasks
def test_a_failing_b2_reflection_is_recorded_and_the_task_keeps_its_results(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from core.evo_runner import EvoTaskRunner
    from core.lifecycle_report import lifecycle_report

    def boom(self: Any, *a: Any, **k: Any) -> Any:
        raise RuntimeError("OpenCode API POST /api/rpc/evoh/registerPayload failed (400): rpc.unavailable")

    monkeypatch.setattr(EvoTaskRunner, "_reflect", boom)
    bundles = {TASK_A: _bundle(TASK_A, tmp_path / "b")}
    _with_pointers(monkeypatch)
    stream = _stream(tmp_path)
    rep = stream.run_stream(_tasks(bundles, [TASK_A]), _runner(tmp_path, stream, force_ablations=True))
    assert not rep["errors"] and rep["blocks"] == 1, rep
    a = _staged(tmp_path)
    refl = a["telemetry"]["b2_reflection"]
    assert refl["failed"] and "rpc.unavailable" in refl["error"] and a["derived_candidate"] and a["telemetry"]["ablations"]
    cov = {r["transition"]: r["observed"] for r in lifecycle_report([tmp_path / "stream"])["transitions"]}
    assert cov["imp.reflection_failed"] == 1


@needs_tasks
def test_forced_ablations_of_several_components_each_get_their_own_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _with_pointers(monkeypatch)
    bundles = {TASK_A: _bundle(TASK_A, tmp_path / "b")}
    stream = _stream(tmp_path)
    rep = stream.run_stream(_tasks(bundles, [TASK_A]), _runner(tmp_path, stream, force_ablations=True, max_ablation_components=4))
    assert not rep["errors"], rep
    a = _staged(tmp_path)
    abl = {r["component"]: r for r in a["telemetry"]["ablations"]}
    assert len(abl) >= 2 and abl["guardrails.md"]["label"] == "intervention-supported", abl
    labels = [o["label"] for o in a["visibility_observations"] if "-abl" in o["label"]]
    assert len(labels) == len(set(labels)) and len(labels) >= 2 * len(abl), labels
    assert [d for d in a["decisions"] if d.get("purchase_kind") == "ablation"][0]["forced"] is True


def _seed(cue: str = "Decide a new member's visibility from the repository's tests") -> dict[str, Any]:
    from core.b2_library import LessonCandidate
    from core.memory_backend import _candidate_to_dict
    from core.records import EvidenceClass, SourcePointer

    cand = LessonCandidate("cand:seed1", "gson-2bc8b5ea5b", "g-dev", "evoh/improve/gson", cue,
                           "Grep the tests for API-surface audits before choosing a visibility.", "gson", "bugfix",
                           (SourcePointer("ev:seed-run:0001:aa", "event", EvidenceClass.T0),), "epoch:seed", None)
    return {"source": {"test": True}, "candidates": [{"candidate": _candidate_to_dict(cand), "pointers": [["ev:seed-run:0001:aa", "event", "T0"]]}]}


@needs_tasks
def test_a_seeded_improver_lesson_is_admitted_retrieved_cited_and_credited(tmp_path: Path) -> None:
    """The qualification seed goes through the block-end consolidator as its own version; block 1's editors
    retrieve it (its text names neither the repository nor the task type: metadata scoring), the editor that
    cites it records an application, and the commit records exposure and outcome association."""
    from core.block_stream import StreamCorruptionError
    from core.lifecycle_report import lifecycle_report

    bundles = {TASK_A: _bundle(TASK_A, tmp_path / "b")}
    stream = _stream(tmp_path, improver_active_cap=2)
    seed = _seed()
    first = stream.seed_improver(seed)
    assert first["state_version"] == "v0001"
    applied = first["result"]["improver_consolidation"]["applied"]
    assert [r["op"] for r in applied] == ["add"] and applied[0]["applied"]
    assert stream.seed_improver(seed) is None  # idempotent on resume
    with pytest.raises(StreamCorruptionError):
        stream.seed_improver(_seed("another lesson"))
    rep = stream.run_stream(_tasks(bundles, [TASK_A]), _runner(tmp_path, stream))
    assert not rep["errors"] and rep["blocks"] == 1, rep
    a = _staged(tmp_path)
    assert any(applied[0]["revision"] in e.get("selected", ()) for e in a["telemetry"]["improver_retrieval"])
    assert any(ev["applied"] for ev in a["improver_channel_events"])
    cov = {r["transition"]: r["observed"] for r in lifecycle_report([tmp_path / "stream"])["transitions"]}
    for key in ("imp.admitted", "imp.retrieved", "imp.exposure", "imp.application", "imp.outcome_association"):
        assert cov[key] >= 1, (key, cov)
    with pytest.raises(StreamCorruptionError):  # only before the first block
        stream.seed_improver(seed | {"source": {"late": True}})


LIVE_F2 = Path(__file__).resolve().parents[3] / "work" / "evoh-b" / "live-lifecycle-20261210" / "stream-f2"


@pytest.mark.skipif(not (LIVE_F2 / "blocks" / "block-003" / "work" / "gson-2bc8b5ea5b" / "attempt-1" / "h2" / "summary.json").is_file(),
                    reason="recorded lifecycle stream F2 runs missing (release archive; scripts/fetch_data.py)")
def test_recorded_reflection_is_recomputed_from_selected_content_not_old_path_credit(tmp_path: Path) -> None:
    from core.live_checks import rebuild_reflection_inputs

    inp = rebuild_reflection_inputs(LIVE_F2, "block-003", "gson-2bc8b5ea5b", store_dir=tmp_path / "view")
    assert inp["component"] == "skills/hidden-test-compile-error" and not inp["row_matches_recorded"]
    itv = next(i for i in inp["interventions"] if i.component == inp["component"])
    rows = {r.edit_id: r for r in inp["report"].edit_rows}
    assert itv.editor == "SELECTED" and itv.after_component_hash
    assert rows[itv.intervention_id].label == "intervention-supported"
    assert "int:gson-2bc8b5ea5b:r1:DOM:01" not in rows
    assert inp["hidden"] and inp["store"].has_pointer(inp["hidden"][0])
    diff = itv.diff_text
    assert len(diff) > 4000  # the whole diff, not the 500-character cut


@pytest.mark.skipif(not (LIVE_F2 / "blocks" / "block-003" / "work" / "gson-2bc8b5ea5b" / "attempt-1" / "h2" / "summary.json").is_file(),
                    reason="recorded lifecycle stream F2 runs missing")
def test_modern_reflection_replay_preserves_content_bound_report_after_harmful_stripping(tmp_path: Path) -> None:
    from core.live_checks import rebuild_reflection_inputs

    task, block = "gson-2bc8b5ea5b", "block-003"
    old = rebuild_reflection_inputs(LIVE_F2, block, task, store_dir=tmp_path / "old-view")
    staged = json.loads(json.dumps(old["staged"]))
    staged["telemetry"]["selected_tree"] = staged["derived_candidate"]["source_tree"]
    staged["telemetry"]["intervention_report"] = old["report"].to_dict()
    staged["telemetry"]["selected_interventions"] = [i.to_dict() for i in old["interventions"]]
    # Stripping may revert to the parent and skip derivation altogether. Its absence must not
    # make the reflection helper lose or reinterpret the preserved selected-content evidence.
    staged["derived_candidate"] = None
    replay = tmp_path / "modern"
    original_block = LIVE_F2 / "blocks" / block
    dest_block = replay / "blocks" / block
    dest_work = dest_block / "work" / task / "attempt-1"
    for rel in ("h2/summary.json", "state_view/improver_store/pointers/registry.json"):
        dest = dest_work / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes((original_block / "work" / task / "attempt-1" / rel).read_bytes())
    (dest_block / "snapshot.json").write_bytes((original_block / "snapshot.json").read_bytes())
    (dest_block / "staging").mkdir()
    (dest_block / "staging" / f"{task}.json").write_text(json.dumps(staged))
    restored = rebuild_reflection_inputs(replay, block, task, store_dir=tmp_path / "new-view")
    assert restored["report"].to_dict() == old["report"].to_dict()
    assert restored["interventions"] == old["interventions"]

"""Hardening regressions for the follow-up review (`followup_review.md`), stream side.

Ownership (finding 1), resume after a short-block append (5), task content binding (6), capped retries
that keep earlier attempts (7), journaled commit decisions under crashes (9), acquisition cost counted
once (3), improver-lesson channels and the task-level visibility estimand (feedback paths).
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import threading
from typing import Any

import pytest

from core.block_stream import (
    BlockFrozenStreamRunner,
    BlockTaskInput,
    StagedTaskArtifacts,
    StreamDefinitionError,
    StreamLockedError,
    TaskContentChanged,
    _visibility_observations,
)
from core.ledger import BudgetLedger, ObservableUnits, ReservationState, SpendCapReached
from tests.test_b_design_conformance import (
    TASK_A,
    TASK_B,
    TASK_C,
    FakeLauncher,
    ScriptedImprover,
    _art,
    _bundle,
    _runner,
    _stream,
    _tasks,
    needs_tasks,
)


def _hashes(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(Path(root).rglob("*")) if p.is_file() and not p.is_symlink()}


# ── finding 1: one owner ─────────────────────────────────────────────────────────────────────


@needs_tasks
def test_a_second_cli_invocation_never_touches_the_running_streams_ledger(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from core.cli import main as evoh_cli_main

    out = tmp_path / "s"
    out.mkdir()
    led = BudgetLedger(ObservableUnits(requests=100, max_output_tokens=10**6, wall_seconds=10**5), journal_path=out / "ledger.jsonl")
    res = led.reserve(ObservableUnits(requests=1, max_output_tokens=100, wall_seconds=10), role="executor", purpose="run",
                      task_id=TASK_A)
    led.dispatch(res.reservation_id, model="m")  # a call in flight in the running process
    before = (out / "ledger.jsonl").read_bytes()
    holder = BlockFrozenStreamRunner(out_dir=out, clock=lambda: 1_000.0)
    with holder.writer():  # the running stream owns the directory
        rc = evoh_cli_main(["stream", "--out-dir", str(out), "--task", TASK_A, "--mock", "--block-size", "1"])
    assert rc == 2 and "refused" in capsys.readouterr().out
    assert (out / "ledger.jsonl").read_bytes() == before  # no recovery transition was journaled
    close = getattr(led, "close", None)
    if callable(close):
        close()


def test_writer_lock_is_owned_by_one_thread(tmp_path: Path) -> None:
    stream = BlockFrozenStreamRunner(out_dir=tmp_path / "s", clock=lambda: 1_000.0)
    held, release, seen = threading.Event(), threading.Event(), []

    def owner() -> None:
        with stream.writer():
            with stream.writer():  # re-entrant for the owning thread
                held.set()
                release.wait(10)

    th = threading.Thread(target=owner)
    th.start()
    held.wait(10)
    try:
        with stream.writer():
            seen.append("entered")
    except StreamLockedError:
        seen.append("refused")
    release.set()
    th.join(10)
    assert seen == ["refused"]
    with stream.writer():  # free again once the owner is done
        pass


# ── finding 5: membership, not re-chunking ────────────────────────────────────────────────────


def test_full_list_resume_after_a_short_block_append_is_accepted(tmp_path: Path) -> None:
    def staged(t: BlockTaskInput, snap: Any, stage: Path) -> StagedTaskArtifacts:
        return _art(t.task_id, t.task_time, group_id=t.group_id)

    a, b, c = (BlockTaskInput(TASK_A, "", 1.0), BlockTaskInput(TASK_B, "", 2.0), BlockTaskInput(TASK_C, "", 3.0))
    stream = BlockFrozenStreamRunner(out_dir=tmp_path / "s", block_size=2, clock=lambda: 1_000.0)
    assert stream.run_stream([a], staged)["blocks"] == 1  # block-000 = [A] (short)
    assert stream.run_stream([b], staged, append=True)["blocks"] == 2  # block-001 = [B]
    rep = BlockFrozenStreamRunner(out_dir=tmp_path / "s", block_size=2, clock=lambda: 1_000.0).run_stream([a, b], staged)
    assert rep["blocks"] == 2 and not rep["partial"]  # re-chunking would have asked for [[A, B]] and refused
    d = json.loads((tmp_path / "s" / "stream.json").read_text())
    assert [[t["task_id"] for t in blk["tasks"]] for blk in d["blocks"]] == [[TASK_A], [TASK_B]]
    with pytest.raises(StreamDefinitionError, match="missing"):
        stream.run_stream([a], staged)
    with pytest.raises(StreamDefinitionError, match="changed"):
        stream.run_stream([a, BlockTaskInput(TASK_B, "", 2.0, failure_class="other")], staged)
    assert stream.run_stream([c], staged, append=True)["blocks"] == 3


# ── finding 6: content binding ────────────────────────────────────────────────────────────────


@needs_tasks
def test_changed_task_bytes_under_the_same_id_are_refused(tmp_path: Path) -> None:
    bundles = {TASK_A: _bundle(TASK_A, tmp_path / "b")}
    stream = _stream(tmp_path)
    tasks = _tasks(bundles, [TASK_A])
    d = stream.define(tasks)
    assert d["blocks"][0]["tasks"][0]["content_digest"].startswith("sha256:")
    brief = bundles[TASK_A] / "brief_easy.md"
    brief.write_text(brief.read_text() + "\nA changed presentation.\n")
    with pytest.raises(StreamDefinitionError, match="changed"):
        _stream(tmp_path).define(_tasks(bundles, [TASK_A]))
    # A change after the definition (between define and the task start) is caught by the runner itself.
    routed = stream._route(tasks)[0]
    runner = _runner(tmp_path / "r", stream)
    stale = BlockTaskInput(routed.task_id, routed.group_id, routed.task_time, routed.split, routed.band, routed.failure_class,
                           {**dict(routed.payload), "content_digest": "sha256:" + "0" * 64}, routed.task_type)
    with pytest.raises(TaskContentChanged):
        runner(stale, stream.take_block_snapshot(0, "block-000"), tmp_path / "stage")


def test_a_harness_code_change_changes_the_infrastructure_epoch(tmp_path: Path) -> None:
    from core.infra_identity import HARNESS_ROOT, harness_sha256

    copy = tmp_path / "h"
    for part in ("core", "policies"):
        shutil.copytree(HARNESS_ROOT / part, copy / part, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy(HARNESS_ROOT / "pyproject.toml", copy / "pyproject.toml")
    before = harness_sha256(copy)
    assert before == harness_sha256(HARNESS_ROOT)
    (copy / "core" / "fitness.py").write_text((copy / "core" / "fitness.py").read_text() + "\n# changed\n")
    assert harness_sha256(copy) != before


# ── finding 7: attempts ───────────────────────────────────────────────────────────────────────


@needs_tasks
def test_a_capped_retry_keeps_the_earlier_attempts_artifacts_byte_for_byte(tmp_path: Path) -> None:
    bundles = {t: _bundle(t, tmp_path / "b") for t in (TASK_A,)}
    calls = {"n": 0, "trip_at": None}

    def guard(kind: str, label: str) -> None:
        calls["n"] += 1
        if calls["trip_at"] is not None and calls["n"] >= calls["trip_at"]:
            raise SpendCapReached("test cap")

    probe = _stream(tmp_path / "probe")
    probe.run_stream(_tasks(bundles, [TASK_A]), _runner(tmp_path / "probe", probe, before_unit=guard))
    per_task, calls["n"] = calls["n"], 0
    calls["trip_at"] = max(2, per_task // 2)

    stream = _stream(tmp_path)
    tasks = _tasks(bundles, [TASK_A])
    rep = stream.run_stream(tasks, _runner(tmp_path, stream, before_unit=guard))
    assert rep["spend_capped"] and rep["blocks"] == 0
    staged_path = tmp_path / "stream" / "blocks" / "block-000" / "staging" / f"{TASK_A}.json"
    first = json.loads(staged_path.read_text())
    work1 = Path(first["telemetry"]["work_dir"])
    assert first["spend_capped"] and work1.name == "attempt-1" and first["telemetry"]["attempt"] == 1
    # The partial outcome is staged with structure: the runs completed before the cap are there.
    assert first["visibility_observations"] and first["telemetry"]["trajectories"]
    snapshot1 = _hashes(work1)
    ws1 = {rid: _hashes(Path(p).parent) for rid, p in first["telemetry"]["trajectories"].items()}

    calls["trip_at"] = None
    rep2 = BlockFrozenStreamRunner(out_dir=tmp_path / "stream", block_size=1, parallel=1, clock=lambda: 1_000.0).run_stream(
        tasks, _runner(tmp_path / "r2", stream))
    assert rep2["blocks"] == 1 and not rep2["errors"]
    second = json.loads(staged_path.read_text())
    assert second["telemetry"]["attempt"] == 2 and Path(second["telemetry"]["work_dir"]).name == "attempt-2"
    assert set(second["telemetry"]["trajectories"]).isdisjoint(first["telemetry"]["trajectories"])  # new run ids
    assert _hashes(work1) == snapshot1  # the first attempt's artifacts are untouched
    assert {rid: _hashes(Path(p).parent) for rid, p in first["telemetry"]["trajectories"].items()} == ws1
    kept = json.loads((staged_path.parent / f"{TASK_A}.capped-1.json").read_text())
    assert kept == first


# ── finding 9: journaled commit decisions ─────────────────────────────────────────────────────


_CUES = {
    "t1": ("a serializer fix passes JsonWriter but not JsonTreeWriter", "diff JsonTreeWriter against JsonWriter per overload"),
    "t2": ("a date adapter test fails only under a non-UTC default timezone", "run the adapter tests with -Duser.timezone=UTC"),
    "t3": ("a reflective field lookup misses fields inherited from a superclass", "walk getSuperclass() until Object"),
}


def _cand(tag: str) -> dict[str, Any]:
    cue, proc = _CUES[tag]
    return {"cue": cue, "procedure": proc, "pointers": [[f"ev:{tag}:1", "event", "T0"]], "task_id": tag, "failure_class": "partial"}


def _staged_block() -> list[StagedTaskArtifacts]:
    return [_art(t, i + 1.0, lesson_candidates=(_cand(t),), exec_pointers=((f"ev:{t}:1", "event", "T0"),))
            for i, t in enumerate(("t1", "t2", "t3"))]


class _Coin:
    """Nondeterministic model stand-ins: every call gives a different answer than the previous one."""

    def __init__(self) -> None:
        self.calls = 0

    def consolidator(self, cand: Any, active: Any) -> Any:
        import dataclasses

        from core.b2_library import _default_rule_consolidator

        self.calls += 1
        op = _default_rule_consolidator(cand, active)
        # A different wording on every call: a repurchased decision would change the published lesson.
        return dataclasses.replace(op, procedure=f"{op.procedure or cand.procedure} [variant {self.calls}]")

    def dedup(self, a: Any, b: Any) -> bool:
        self.calls += 1
        return self.calls % 2 == 0


def test_a_crashed_commit_replays_journaled_model_decisions_instead_of_buying_new_ones(tmp_path: Path, monkeypatch) -> None:
    import builtins
    import os

    from core.durable import InjectedCrash

    template = tmp_path / "template"
    BlockFrozenStreamRunner(out_dir=template, block_size=3, clock=lambda: 1_000.0).take_block_snapshot(0, "block-000")
    state = {"n": 0, "at": None}
    real_replace, real_write_text, real_open = os.replace, Path.write_text, builtins.open

    def tick() -> None:
        state["n"] += 1
        if state["at"] is not None and state["n"] == state["at"]:
            raise InjectedCrash(f"crash at write {state['n']}")

    def replace(src: Any, dst: Any, *a: Any, **k: Any) -> Any:
        tick()
        return real_replace(src, dst, *a, **k)

    def write_text(self: Path, *a: Any, **k: Any) -> Any:
        tick()
        return real_write_text(self, *a, **k)

    def opener(file: Any, mode: str = "r", *a: Any, **k: Any) -> Any:
        if any(c in mode for c in "wax+"):
            tick()
        return real_open(file, mode, *a, **k)

    def runner(out: Path, coin: Any) -> BlockFrozenStreamRunner:
        return BlockFrozenStreamRunner(out_dir=out, block_size=3, clock=lambda: 1_000.0, consolidator_fn=coin.consolidator,
                                       bank_dedup_fn=coin.dedup)

    def commit(out: Path, coin: Any, at: int | None) -> bool:
        state.update(n=0, at=at)
        with monkeypatch.context() as m:
            m.setattr(os, "replace", replace)
            m.setattr(Path, "write_text", write_text)
            m.setattr(builtins, "open", opener)
            try:
                runner(out, coin).commit_block_atomic(0, "block-000", _staged_block())
                return False
            except InjectedCrash:
                return True

    probe = tmp_path / "probe"
    shutil.copytree(template, probe)
    probe_coin = _Coin()
    commit(probe, probe_coin, None)
    total = state["n"]
    assert probe_coin.calls >= 3, "the commit must exercise the consolidator and the deduplicator"

    class _Forbidden:
        def consolidator(self, cand: Any, active: Any) -> Any:
            raise AssertionError("a journaled decision was bought again")

        def dedup(self, a: Any, b: Any) -> bool:
            raise AssertionError("a journaled decision was bought again")

    journal_rel = Path("blocks") / "block-000" / "decisions.jsonl"
    for at in range(1, total + 1):
        out = tmp_path / f"crash-{at}"
        shutil.copytree(template, out)
        coin = _Coin()
        assert commit(out, coin, at), f"no crash at write {at}"
        journaled_at_crash = len((out / journal_rel).read_text().splitlines()) if (out / journal_rel).is_file() else 0
        before_resume = coin.calls
        r = runner(out, coin)
        r.commit_block_atomic(0, "block-000", _staged_block())
        lines = (out / journal_rel).read_text().splitlines()
        # Only decisions not yet journaled were bought on resume; at most the one in flight was bought twice.
        assert coin.calls - before_resume == len(lines) - journaled_at_crash, at
        assert coin.calls <= len(lines) + 1, at
        # The published state is a function of the staged evidence and the journaled decisions.
        ref = tmp_path / f"ref-{at}"
        shutil.copytree(template, ref)
        (ref / journal_rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(out / journal_rel, ref / journal_rel)
        replayed = runner(ref, _Forbidden())
        replayed.commit_block_atomic(0, "block-000", _staged_block())
        assert replayed.state_digest() == r.state_digest(), f"crash at write {at}: state differs from its journal replay"
        shutil.rmtree(out)
        shutil.rmtree(ref)


def test_commit_time_model_calls_consult_the_spend_guard(tmp_path: Path) -> None:
    coin = _Coin()
    seen: list[tuple[str, str]] = []

    def guard(kind: str, label: str) -> None:
        seen.append((kind, label))
        if len(seen) >= 2:
            raise SpendCapReached("cap at commit")

    stream = BlockFrozenStreamRunner(out_dir=tmp_path / "s", block_size=3, clock=lambda: 1_000.0, consolidator_fn=coin.consolidator,
                                     bank_dedup_fn=coin.dedup, before_model_call=guard)
    stream.take_block_snapshot(0, "block-000")
    with pytest.raises(SpendCapReached):
        stream.commit_block_atomic(0, "block-000", _staged_block())
    assert stream.current_index() == 0 and seen[0][0] == "commit_role" and coin.calls == 1
    # The decision bought before the cap is journaled and replayed by the next attempt.
    stream.before_model_call = None
    stream.commit_block_atomic(0, "block-000", _staged_block())
    assert stream.blocks_committed() == 1


# ── feedback paths ────────────────────────────────────────────────────────────────────────────


def test_visibility_learns_one_task_level_observation_from_base_runs_only() -> None:
    rows = ({"label": "base1", "quality": 0.0, "t0_passed": True, "cost_usd": 0.2, "stock_cost_usd": 0.1},
            {"label": "base2", "quality": None, "t0_passed": True, "cost_usd": 0.3, "stock_cost_usd": 0.1},
            {"label": "agg1", "quality": 1.0, "t0_passed": True, "cost_usd": 0.5, "stock_cost_usd": 0.1},
            {"label": "agg1rep", "quality": 1.0, "t0_passed": True, "cost_usd": 0.5, "stock_cost_usd": 0.1})
    obs = _visibility_observations(_art("t1", 1.0, visibility_observations=rows))
    assert len(obs) == 1 and obs[0].hidden_quality == 0.0 and obs[0].run_cost_usd == pytest.approx(0.2)
    assert obs[0].action == "view" and obs[0].propensity == 0.4
    unlabelled = tuple({**r, "quality": None} if r["label"].startswith("base") else r for r in rows)
    assert _visibility_observations(_art("t1", 1.0, visibility_observations=unlabelled)) == []  # missing, not 0


def test_improver_channel_events_follow_citations_and_settled_outcomes() -> None:
    from core.evo_runner import improver_channel_events
    from core.recursion_v2 import RecursionOutcome, StageRecord
    from core.substrate_v2 import RunView

    out = RecursionOutcome(task_id="t", mode="adapted", base_runs=1, rounds=1)
    out.stages = [StageRecord(label="inv1", dim="INV", tree={}, notes="Used it. applied-lesson: `les:a`"),
                  StageRecord(label="dom1", dim="DOM", tree={}, notes="nothing applied"),
                  StageRecord(label="agg1", dim="AGG", tree={}, notes="applied-lesson: les:b")]
    for lbl in ("inv1", "dom1", "agg1"):
        out.rollouts[lbl] = RunView(label=lbl, run_id=f"r-{lbl}", run_dir=Path("/nonexistent"), ok=True, delivered=True,
                                    harness_fingerprint="h")
    quality = {"r-inv1": 1.0, "r-dom1": None, "r-agg1": 0.0}
    log = [{"stage": "propose", "t": 1, "selected": ["les:a"]}, {"stage": "compose", "t": 1, "selected": ["les:b"]},
           {"stage": "reflect", "t": 1, "selected": ["les:a"]}]
    ev = {(e["lesson_id"], e["stage_label"]): e for e in improver_channel_events(log, out, lambda rv: quality[rv.run_id])}
    assert set(ev) == {("les:a", "inv1"), ("les:a", "dom1"), ("les:b", "agg1")}  # reflection has no run of its own
    assert ev[("les:a", "inv1")]["applied"] and ev[("les:a", "inv1")]["outcome_passed"] is True
    assert not ev[("les:a", "dom1")]["applied"] and ev[("les:a", "dom1")]["outcome_passed"] is None
    assert ev[("les:b", "agg1")]["applied"] and ev[("les:b", "agg1")]["outcome_passed"] is False


@needs_tasks
def test_test_writing_cost_is_counted_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Live test writers record their calls in the ledger under the task; the suite's own cost must not
    be added again (the review's $0.20 → $0.40)."""
    from core.candidate_tests import CandidateTestWriters
    from core.evo_runner import EvoTaskRunner

    bundles = {TASK_A: _bundle(TASK_A, tmp_path / "b")}
    stream = _stream(tmp_path)
    runner = _runner(tmp_path, stream, cit_live=True)
    ledger = runner.deps.ledger

    def live_writers(self: EvoTaskRunner, ctx: Any) -> Any:
        def writer(system: str, user: str, **kw: Any) -> tuple[str, float]:
            res = ledger.reserve(ObservableUnits(requests=1, max_output_tokens=100, wall_seconds=10), role="preservation_test_writer",
                                 purpose="cit", task_id=ctx.task.task_id)
            ledger.dispatch(res.reservation_id, model="m")
            ledger.finish(res.reservation_id, outcome=ReservationState.SETTLED, copilot_cost_usd=0.20)
            return "", 0.20

        class _Probe:  # the Sol probe writer, attributed to the task in the ledger like the live proposer
            def call(self, *a: Any, **k: Any) -> Any:
                from core.improver_adapter import ProposerReply

                res = ledger.reserve(ObservableUnits(requests=1, max_output_tokens=100, wall_seconds=10), role="probe_writer",
                                     purpose="cit", task_id=ctx.task.task_id)
                ledger.dispatch(res.reservation_id, model="m")
                ledger.finish(res.reservation_id, outcome=ReservationState.SETTLED, copilot_cost_usd=0.20)
                return ProposerReply(label="p", text="", ok=True, replayed=False, cost_usd=0.20)

        return CandidateTestWriters(_Probe(), writer, writer, "m")

    monkeypatch.setattr(EvoTaskRunner, "_live_cit_writers", live_writers)
    rep = stream.run_stream(_tasks(bundles, [TASK_A]), runner)
    assert not rep["errors"], rep
    art = json.loads((tmp_path / "stream" / "blocks" / "block-000" / "staging" / f"{TASK_A}.json").read_text())
    by_role = art["telemetry"]["cost_by_role"]
    assert by_role.get("probe_writer", 0.0) > 0 and art["telemetry"]["acquisition_cost_usd"] >= by_role["probe_writer"]
    # Staged cost = ledger records of the task + executor-side sub-calls; the suite's cost is not added again.
    assert art["cost_usd"] == pytest.approx(sum(by_role.values()) + art["telemetry"]["sidecar_cost_unledgered_usd"])


@needs_tasks
def test_missing_ablation_outcomes_never_become_intervention_supported_credit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review finding 8 on the production runner: ablated runs without a settled label (here: no hidden
    result) keep `None`, the intervention is inconclusive, and no component credit is staged."""
    from core.b3_allocator import B3PurchaseDecision, EpsilonRandomizedB3Allocator

    real = EpsilonRandomizedB3Allocator.decide_purchase

    def buy_ablations(self: Any, kind: str, ctx: Any, *, seed: int, **kw: Any) -> Any:
        if kind == "ablation":
            return B3PurchaseDecision(action="buy:ablation", purchase_kind="ablation", buy=True, propensity=1.0, mode="logged",
                                      policy_version="test", probabilities={"buy:ablation": 1.0, "skip:ablation": 0.0})
        return real(self, kind, ctx, seed=seed, **kw)

    monkeypatch.setattr(EpsilonRandomizedB3Allocator, "decide_purchase", buy_ablations)

    class Unlabelled(FakeLauncher):
        def __call__(self, task_ref: str, install: Any, run_id: str, run_dir: Path, timeout: int, round_index: int | None = None) -> Any:
            rv = super().__call__(task_ref, install, run_id, run_dir, timeout, round_index)
            if "-abl" in run_id:
                with self.lock:
                    self.hidden_signals_by_run.pop(run_id, None)  # the ablated run's label never settles
            return rv

    made: list[Any] = []
    bundles = {TASK_A: _bundle(TASK_A, tmp_path / "b")}
    stream = _stream(tmp_path)
    runner = _runner(tmp_path, stream, ablations=True, launchers=made)
    runner.deps.launcher_factory = lambda **kw: made.append(Unlabelled(**kw)) or made[-1]
    rep = stream.run_stream(_tasks(bundles, [TASK_A]), runner)
    assert not rep["errors"], rep
    art = json.loads((tmp_path / "stream" / "blocks" / "block-000" / "staging" / f"{TASK_A}.json").read_text())
    abl_runs = [rid for rid in art["telemetry"]["rewards"] if "-abl" in rid and "abl-u" not in rid]
    assert abl_runs and all(art["telemetry"]["rewards"][rid] is None for rid in abl_runs)
    assert art["component_credits"] == []  # 0, 0 from missing labels would have supported the component
    evaluated = art["telemetry"]["ablations"]
    assert evaluated and all(r["label"] == "inconclusive" and r["graded_diff"] is None for r in evaluated), evaluated
    assert all(r["detail"]["missing_ablated"] >= 1 for r in evaluated)
    rows = [d for d in art["decisions"] if d.get("purchase_kind") == "ablation"]
    assert rows and rows[0]["buy"]


# ── formal/ findings F1–F3 ────────────────────────────────────────────────────────────────────


def test_recovery_rolls_forward_through_every_pending_version(tmp_path: Path) -> None:
    """F1: lost CURRENT updates can leave two complete pending versions; recovery must reach the newest."""
    from core.durable import atomic_write_text

    stream = BlockFrozenStreamRunner(out_dir=tmp_path / "s", block_size=1, clock=lambda: 1_000.0)
    for i, t in enumerate(("t1", "t2")):
        stream.take_block_snapshot(i, f"block-00{i}")
        stream.commit_block_atomic(i, f"block-00{i}", [_art(t, i + 1.0)])
    digest = stream.state_digest()
    atomic_write_text(tmp_path / "s" / "state" / "CURRENT", "v0000\n")  # both switches lost
    again = BlockFrozenStreamRunner(out_dir=tmp_path / "s", block_size=1, clock=lambda: 1_000.0)
    assert again.current_index() == 2 and again.blocks_committed() == 2 and again.state_digest() == digest


def test_decision_journal_cuts_a_torn_tail_and_makes_its_entries_durable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """F3: a torn last line is cut before the next append (else that paid decision is unreadable);
    F2: creating the journal flushes its directory entries."""
    import core.block_stream as BS

    flushed: list[Path] = []
    real = BS.fsync_dir
    monkeypatch.setattr(BS, "fsync_dir", lambda p: (flushed.append(Path(p)), real(p))[1])
    path = tmp_path / "blocks" / "block-000" / "decisions.jsonl"
    j = BS.DecisionJournal(path, identity="id")
    assert j.call("r", {"x": 1}, lambda: "first", encode=str, decode=str) == "first"
    assert flushed == [tmp_path / "blocks", tmp_path / "blocks" / "block-000"]
    with path.open("a") as fh:
        fh.write('{"key": "torn", "role": "r", "ans')  # power loss mid-append
    j2 = BS.DecisionJournal(path, identity="id")
    assert j2.call("r", {"x": 1}, lambda: "bought again?", encode=str, decode=str) == "first"  # replayed
    assert j2.call("r", {"x": 2}, lambda: "second", encode=str, decode=str) == "second"
    j3 = BS.DecisionJournal(path, identity="id")
    calls: list[str] = []
    assert j3.call("r", {"x": 2}, lambda: calls.append("x") or "other", encode=str, decode=str) == "second" and not calls
    assert path.read_text().endswith("\n") and len(path.read_text().splitlines()) == 2

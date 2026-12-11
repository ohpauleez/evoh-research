"""Zero-spend tests for the block-parallel stream runner (P7 timing, as-of snapshots, resume, spend guard)."""
from __future__ import annotations

from pathlib import Path
import threading

from core.memory_backend import ExplicitStoreBackend, _candidate_to_dict
from core.b2_library import LessonCandidate
from core.records import EvidenceClass, SourcePointer
from core.stream import StreamRunner, StreamTask, TaskContext, TaskOutcome, latest_rows
from tests.support.synthetic_manifest import write_synthetic_manifest


def _manifest(tmp_path: Path) -> Path:
    """Tier A1: learning arms only run tasks the frozen manifest lists; synthetic ids need a manifest."""
    return write_synthetic_manifest(tmp_path.parent / f"{tmp_path.name}-manifest.json", [f"t{i}" for i in range(60)] + ["t"])


def _cand(task_id: str) -> dict:
    ptr = f"ev:{task_id}:1"
    c = LessonCandidate(
        candidate_id=f"cand:{task_id}", task_id=task_id, group_id=task_id, scope="evoh/exec/java",
        cue=f"build trick {task_id}", procedure="run mvn -o -q test", domain="java", task_type="fix",
        sources=(SourcePointer(ptr, "event", EvidenceClass.T0),), executor_epoch="e1", valid_from_commit=None,
    )
    return {"candidate": _candidate_to_dict(c), "pointers": [[ptr, "event", "T0"]]}


def test_blocks_learn_only_at_block_end_and_later_blocks_see_earlier_lessons(tmp_path: Path) -> None:
    seen: dict[str, int] = {}
    lock = threading.Lock()

    def runner(ctx: TaskContext) -> TaskOutcome:
        visible = 0
        if ctx.snapshot_id is not None:
            b = ExplicitStoreBackend(ctx.memory_dir)
            snap = b.store.load_snapshot(ctx.snapshot_id)
            visible = len(b.store.list_lessons(snapshot=snap))
        with lock:
            seen[f"{ctx.arm}:{ctx.task.task_id}"] = visible
        cands = (_cand(ctx.task.task_id),) if ctx.arm == "exp" else ()
        return TaskOutcome(True, 0.1, {"visible": visible}, candidates=cands)

    tasks = [StreamTask(f"t{i}", float(i)) for i in range(6)]
    sr = StreamRunner(manifest_path=_manifest(tmp_path), out_dir=tmp_path, arms=["stock", "exp"], tasks=tasks, runner=runner, block_size=3,
                      parallel=3, spend_cap_usd=10, reserve_usd_per_unit=0.1, learning_arms=["exp"])
    rep = sr.run()
    assert not rep["partial"] and rep["per_arm"]["exp"]["units"] == 6
    # Block 0 tasks saw an empty library; block 1 tasks saw the three lessons admitted at block 0's end.
    assert [seen[f"exp:t{i}"] for i in range(6)] == [0, 0, 0, 3, 3, 3]
    assert all(seen[f"stock:t{i}"] == 0 for i in range(6))
    assert [b["admitted"] for b in rep["block_consolidations"]] == [3, 3]


def test_resume_skips_done_units_and_retries_failures_on_request(tmp_path: Path) -> None:
    calls: list[str] = []
    fail = {"t1"}

    def runner(ctx: TaskContext) -> TaskOutcome:
        calls.append(ctx.task.task_id)
        if ctx.task.task_id in fail:
            raise RuntimeError("infrastructure flaw")
        return TaskOutcome(True, 0.0)

    tasks = [StreamTask(f"t{i}", float(i)) for i in range(3)]
    StreamRunner(manifest_path=_manifest(tmp_path), out_dir=tmp_path, arms=["a"], tasks=tasks, runner=runner, block_size=3).run()
    assert sorted(calls) == ["t0", "t1", "t2"]
    calls.clear()
    StreamRunner(manifest_path=_manifest(tmp_path), out_dir=tmp_path, arms=["a"], tasks=tasks, runner=runner, block_size=3).run()
    assert calls == []  # everything recorded, nothing reruns
    fail.clear()
    rep = StreamRunner(manifest_path=_manifest(tmp_path), out_dir=tmp_path, arms=["a"], tasks=tasks, runner=runner, block_size=3, retry_failed=True).run()
    assert calls == ["t1"] and rep["per_arm"]["a"]["ok"] == 3
    assert len(latest_rows(tmp_path / "progress.jsonl")) == 3


def test_spend_guard_stops_before_overspending(tmp_path: Path) -> None:
    def runner(ctx: TaskContext) -> TaskOutcome:
        return TaskOutcome(True, 1.0)

    tasks = [StreamTask(f"t{i}", float(i)) for i in range(10)]
    rep = StreamRunner(manifest_path=_manifest(tmp_path), out_dir=tmp_path, arms=["a"], tasks=tasks, runner=runner, block_size=2, parallel=1,
                       spend_cap_usd=3.5, reserve_usd_per_unit=1.0).run()
    assert rep["partial"] and rep["spent_usd"] <= 3.5 and "spend guard" in rep["stopped"]


def test_parallel_units_queue_without_tripping_the_guard(tmp_path: Path) -> None:
    """Regression: queued units used to count as in flight, so a large block stopped at cap / reserve units."""
    import time as _t

    def runner(ctx: TaskContext) -> TaskOutcome:
        _t.sleep(0.02)
        return TaskOutcome(True, 0.01)

    tasks = [StreamTask(f"t{i}", float(i)) for i in range(40)]
    rep = StreamRunner(manifest_path=_manifest(tmp_path), out_dir=tmp_path, arms=["a"], tasks=tasks, runner=runner, block_size=40, parallel=3,
                       spend_cap_usd=5.0, reserve_usd_per_unit=0.3).run()
    assert not rep["stopped"] and rep["per_arm"]["a"]["units"] == 40


def test_stop_time_starts_no_new_units_and_resume_continues(tmp_path: Path) -> None:
    import time as _t

    def runner(ctx: TaskContext) -> TaskOutcome:
        _t.sleep(0.05)
        return TaskOutcome(True, 0.0)

    tasks = [StreamTask(f"t{i}", float(i)) for i in range(20)]
    rep = StreamRunner(manifest_path=_manifest(tmp_path), out_dir=tmp_path, arms=["a"], tasks=tasks, runner=runner, block_size=20, parallel=1,
                       stop_at=_t.time() + 0.12).run()
    done = rep["per_arm"]["a"]["units"]
    assert rep["partial"] and "stop time" in rep["stopped"] and 1 <= done < 20
    rep = StreamRunner(manifest_path=_manifest(tmp_path), out_dir=tmp_path, arms=["a"], tasks=tasks, runner=runner, block_size=20, parallel=4).run()
    assert not rep["stopped"] and rep["per_arm"]["a"]["units"] == 20  # resumed: only the rest ran


def test_memory_dirs_are_absolute_even_for_a_relative_out_dir(tmp_path: Path, monkeypatch) -> None:
    """Regression: a relative out dir made sidecars (running in the run's workspace) open empty stores."""
    monkeypatch.chdir(tmp_path)
    sr = StreamRunner(manifest_path=_manifest(tmp_path), out_dir=Path("rel/study"), arms=["a"], tasks=[StreamTask("t", 0.0)], runner=lambda c: TaskOutcome(True, 0.0))
    assert sr.memory_dir("a", 0).is_absolute() and str(sr.memory_dir("a", 0)).startswith(str(tmp_path))


def test_admission_gate_selects_candidates_and_logs_decisions(tmp_path: Path) -> None:
    import json

    def runner(ctx: TaskContext) -> TaskOutcome:
        return TaskOutcome(True, 0.1, {}, candidates=(_cand(ctx.task.task_id),))

    def gate(rows, backend):
        assert [r["task_id"] for r in rows] == ["t0", "t1", "t2"]  # task-time order, with task ids attached
        return [{"candidate_id": r["candidate"]["candidate_id"], "decision": "admit" if r["task_id"] == "t1" else "reject"} for r in rows]

    sr = StreamRunner(manifest_path=_manifest(tmp_path), out_dir=tmp_path, arms=["exp"], tasks=[StreamTask(f"t{i}", float(i)) for i in range(3)], runner=runner,
                      block_size=3, parallel=3, spend_cap_usd=10, reserve_usd_per_unit=0.1, learning_arms=["exp"], admission_gate=gate)
    rep = sr.run()
    b = rep["block_consolidations"][0]
    assert b["candidates"] == 3 and b["candidates_written"] == 1 and b["gate"] == {"admit": 1, "reject": 2} and b["admitted"] == 1
    log = [json.loads(l) for l in (sr.memory_dir("exp", 0) / "admission.jsonl").read_text().splitlines()]
    assert [x["decision"] for x in log] == ["reject", "admit", "reject"] and all(x["block"] == 0 for x in log)

"""Block-parallel chronological streams with persistent per-arm memory (full-p-plan §4.3; minimal-b-plan §1).

Tasks are sorted by task time and cut into blocks. Within a block, every (arm, replicate, task)
runs in parallel against that arm's **block-start snapshot**; candidates and channel events produced
by the block are written to the arm's memory and consolidated only at the block end, in task-time
order (property P7: no store writes during a task). The next block reads the new snapshot, so
learning is retained across blocks and evaluation stays as-of (P11).

Every finished unit is appended to `progress.jsonl` and every block-end consolidation to
`blocks.jsonl`, so an interrupted stream resumes where it stopped. A spend guard stops starting new
units once spent + reserved would exceed the cap, and the report is written after every block.
"""
from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, as_completed, wait
from dataclasses import dataclass, field
import json
from pathlib import Path
import threading
import time
from typing import Any, Callable, Mapping, Sequence

from .b2_library import ConsolidatorProposalFn
from .launcher import ensure_outside_repo_workspace_root
from .memory_backend import ExplicitStoreBackend, _candidate_from_dict
from .p_assign import resolve_task_splits
from .records import EvidenceClass


# (block candidate rows in task-time order, the arm's store) -> one decision per row: {"candidate_id", "decision", ...}
AdmissionGate = Callable[[Sequence[Mapping[str, Any]], ExplicitStoreBackend], Sequence[Mapping[str, Any]]]


@dataclass(frozen=True)
class StreamTask:
    task_id: str
    time: float  # task time: fix commit time, or a synthetic position for generated tasks
    payload: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class TaskContext:
    arm: str
    replicate: int
    block_index: int
    task: StreamTask
    memory_dir: Path  # the arm's MemoryBackend root; read-only for the task (the sidecar only logs events)
    snapshot_id: str | None  # block-start snapshot (None for arms that do not learn)
    out_dir: Path
    workspace_root: Path | None = None  # Tier A2: outside-repo workspace root for executor runs


@dataclass(frozen=True)
class TaskOutcome:
    ok: bool
    cost_usd: float
    metrics: Mapping[str, Any] = field(default_factory=dict)
    # Serialized LessonCandidates (`memory_backend._candidate_to_dict`) with their pointers [id, kind, class].
    candidates: tuple[Mapping[str, Any], ...] = ()
    # Channel events to log at the block end: {"item_id", "kind", "pointer"}.
    events: tuple[Mapping[str, Any], ...] = ()
    error: str = ""


TaskRunner = Callable[[TaskContext], TaskOutcome]


def make_blocks(tasks: Sequence[StreamTask], block_size: int) -> list[list[StreamTask]]:
    if block_size < 1:
        raise ValueError("block_size must be >= 1")
    ordered = sorted(tasks, key=lambda t: (t.time, t.task_id))
    return [ordered[i : i + block_size] for i in range(0, len(ordered), block_size)]


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out


def latest_rows(path: Path) -> list[dict[str, Any]]:
    """The last progress row per (arm, replicate, task): a retried unit replaces its failed attempt."""
    latest: dict[tuple[str, int, str], dict[str, Any]] = {}
    for r in _read_jsonl(path):
        if r.get("status") == "done":
            latest[(r["arm"], int(r["replicate"]), r["task_id"])] = r
    return list(latest.values())


class StreamRunner:
    def __init__(
        self,
        *,
        out_dir: Path,
        arms: Sequence[str],
        tasks: Sequence[StreamTask],
        runner: TaskRunner,
        block_size: int = 5,
        replicates: int = 1,
        parallel: int = 4,
        spend_cap_usd: float = 10.0,
        reserve_usd_per_unit: float = 0.5,
        learning_arms: Sequence[str] = (),
        proposal_fn: ConsolidatorProposalFn | None = None,
        admission_gate: AdmissionGate | None = None,
        retry_failed: bool = False,
        stop_at: float | None = None,
        clock: Callable[[], float] = time.time,
        manifest_path: Path | None = None,
        manifest_addenda: Sequence[Path] = (),
        workspace_root: Path | None = None,
    ) -> None:
        # Absolute: paths derived from it (memory stores) are handed to sidecars that run in other directories.
        self.out_dir = Path(out_dir).resolve()
        self.arms = list(arms)
        self.learning_arms = set(learning_arms)
        # Tier A1: refuse non-DEV (HOLDOUT/VAULT/PROSPECTIVE) tasks for learning arms.
        self.task_splits = resolve_task_splits(
            [t.task_id for t in tasks],
            manifest_path=manifest_path,
            addenda=manifest_addenda,
            learning_arm=bool(self.learning_arms),
        )
        # Tier A2: ensure study executor workspaces sit outside any `.opencode` repository.
        self.workspace_root = ensure_outside_repo_workspace_root(
            Path(workspace_root) if workspace_root is not None else self.out_dir / "ws"
        )
        self.blocks = make_blocks(tasks, block_size)
        self.runner = runner
        self.replicates = replicates
        self.parallel = max(1, parallel)
        self.spend_cap_usd = spend_cap_usd
        self.reserve = reserve_usd_per_unit
        self.proposal_fn = proposal_fn
        # Optional block-end selection before consolidation (experience loop, plan §6.2); None writes every candidate.
        self.admission_gate = admission_gate
        # Re-run units that failed (after fixing an infrastructure flaw); method never changes mid-study.
        self.retry_failed = retry_failed
        # Wall-clock stop (epoch seconds): no unit starts after it; units in flight finish and are recorded.
        self.stop_at = stop_at
        self.clock = clock
        self._lock = threading.Lock()
        self.progress_path = self.out_dir / "progress.jsonl"
        self.blocks_path = self.out_dir / "blocks.jsonl"
        self.out_dir.mkdir(parents=True, exist_ok=True)

    def memory_dir(self, arm: str, replicate: int) -> Path:
        return self.out_dir / "arms" / arm / f"r{replicate}" / "memory"

    def _append(self, path: Path, row: Mapping[str, Any]) -> None:
        with self._lock, path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(dict(row), sort_keys=True, default=str) + "\n")

    def spent(self) -> float:
        return sum(float(r.get("cost_usd") or 0.0) for r in _read_jsonl(self.progress_path))

    def _done_units(self) -> set[tuple[str, int, str]]:
        return {
            (r["arm"], int(r["replicate"]), r["task_id"])
            for r in _read_jsonl(self.progress_path)
            if r.get("status") == "done" and (r.get("ok") or not self.retry_failed)
        }

    def _block_snapshot(self, arm: str, replicate: int, block_index: int) -> str | None:
        """Snapshot this arm-replicate reads during `block_index` (taken at the previous block end)."""
        if arm not in self.learning_arms:
            return None
        for r in _read_jsonl(self.blocks_path):
            if r["arm"] == arm and int(r["replicate"]) == replicate and int(r["block"]) == block_index - 1:
                return r.get("next_snapshot")
        backend = ExplicitStoreBackend(self.memory_dir(arm, replicate))
        return backend.snapshot(as_of_time=self.clock())

    def _consolidated(self, arm: str, replicate: int, block_index: int) -> bool:
        return any(r["arm"] == arm and int(r["replicate"]) == replicate and int(r["block"]) == block_index
                   for r in _read_jsonl(self.blocks_path))

    def _run_unit(self, ctx: TaskContext) -> None:
        t0 = time.monotonic()
        try:
            outcome = self.runner(ctx)
        except Exception as exc:  # a failed unit is recorded, never fatal to the stream
            outcome = TaskOutcome(False, 0.0, error=f"{type(exc).__name__}: {str(exc)[:300]}")
        self._append(self.progress_path, {
            "status": "done", "arm": ctx.arm, "replicate": ctx.replicate, "task_id": ctx.task.task_id,
            "task_time": ctx.task.time, "block": ctx.block_index, "snapshot_id": ctx.snapshot_id,
            "ok": outcome.ok, "cost_usd": outcome.cost_usd, "metrics": dict(outcome.metrics),
            "candidates": list(outcome.candidates), "events": list(outcome.events), "error": outcome.error,
            "wall_s": round(time.monotonic() - t0, 1),
        })

    def _consolidate_block(self, arm: str, replicate: int, block_index: int) -> None:
        """Write the block's candidates and events in task-time order, consolidate, take the next snapshot."""
        backend = ExplicitStoreBackend(self.memory_dir(arm, replicate))
        rows = sorted(
            (r for r in latest_rows(self.progress_path)
             if r["arm"] == arm and int(r["replicate"]) == replicate and int(r["block"]) == block_index),
            key=lambda r: (float(r["task_time"]), r["task_id"]),
        )
        cand_rows = [{**c, "task_id": r["task_id"], "task_time": r["task_time"]} for r in rows for c in r.get("candidates") or ()]
        keep: set[str] | None = None
        gate: dict[str, int] = {}
        if self.admission_gate is not None and cand_rows:
            decisions = self.admission_gate(cand_rows, backend)
            keep = {d["candidate_id"] for d in decisions if d["decision"] == "admit"}
            for d in decisions:
                gate[d["decision"]] = gate.get(d["decision"], 0) + 1
                self._append(self.memory_dir(arm, replicate) / "admission.jsonl", {**d, "block": block_index, "at": self.clock()})
        written = 0
        for c in cand_rows:
            if keep is not None and str(c["candidate"]["candidate_id"]) not in keep:
                continue
            cand = _candidate_from_dict(c["candidate"])
            pointers = [(p[0], p[1], EvidenceClass(p[2])) for p in c.get("pointers") or ()]
            backend.write_candidate(cand, pointers=pointers)
            written += 1
        for r in rows:
            for e in r.get("events") or ():
                backend.record_event(str(e["item_id"]), e["kind"], pointer=str(e["pointer"]), record_time=self.clock())
        summary = backend.consolidate(record_time=self.clock(), proposal_fn=self.proposal_fn)
        next_snap = backend.snapshot(as_of_time=self.clock())
        active = len(backend.store.list_lessons())
        self._append(self.blocks_path, {
            "arm": arm, "replicate": replicate, "block": block_index, "candidates": len(cand_rows), "candidates_written": written,
            "gate": gate,
            "admitted": summary.admitted, "skipped": summary.skipped, "rejected": summary.rejected,
            "active_lessons": active, "next_snapshot": next_snap, "at": self.clock(),
        })

    def run(self) -> dict[str, Any]:
        done = self._done_units()
        stopped = ""
        for bi, block in enumerate(self.blocks):
            units: list[TaskContext] = []
            for arm in self.arms:
                for rep in range(self.replicates):
                    snap = self._block_snapshot(arm, rep, bi)
                    for task in block:
                        if (arm, rep, task.task_id) in done:
                            continue
                        units.append(TaskContext(arm, rep, bi, task, self.memory_dir(arm, rep), snap,
                                                 self.out_dir / "runs" / arm / f"r{rep}" / task.task_id,
                                                 workspace_root=self.workspace_root))
            with ThreadPoolExecutor(max_workers=self.parallel) as pool:
                # At most `parallel` units in flight; each new unit needs spent + in-flight reserves under the cap.
                running: set = set()
                for ctx in units:
                    if self.stop_at is not None and time.time() >= self.stop_at:
                        stopped = f"stop time reached in block {bi}"
                        break
                    while True:
                        running = {f for f in running if not f.done()}
                        if len(running) < self.parallel and self.spent() + self.reserve * (len(running) + 1) <= self.spend_cap_usd:
                            break
                        if not running:  # nothing left to wait for: the cap is reached
                            stopped = f"spend guard in block {bi}: spent ${self.spent():.2f} of ${self.spend_cap_usd:.2f}"
                            break
                        wait(running, return_when=FIRST_COMPLETED)
                    if stopped:
                        break
                    running.add(pool.submit(self._run_unit, ctx))
                for f in as_completed(running):
                    f.result()
            if stopped:
                break
            for arm in self.learning_arms & set(self.arms):
                for rep in range(self.replicates):
                    if not self._consolidated(arm, rep, bi):
                        self._consolidate_block(arm, rep, bi)
            self.write_report(partial=bi < len(self.blocks) - 1)
        return self.write_report(partial=bool(stopped), stopped=stopped)

    def write_report(self, *, partial: bool, stopped: str = "") -> dict[str, Any]:
        rows = latest_rows(self.progress_path)
        per_arm: dict[str, dict[str, Any]] = {}
        for r in rows:
            a = per_arm.setdefault(r["arm"], {"units": 0, "ok": 0, "cost_usd": 0.0, "errors": 0})
            a["units"] += 1
            a["ok"] += 1 if r.get("ok") else 0
            a["errors"] += 1 if r.get("error") else 0
            a["cost_usd"] = round(a["cost_usd"] + float(r.get("cost_usd") or 0.0), 4)
        report = {
            "partial": partial,
            "stopped": stopped,
            "blocks": len(self.blocks),
            "spent_usd": round(self.spent(), 4),
            "per_arm": per_arm,
            "block_consolidations": _read_jsonl(self.blocks_path),
        }
        (self.out_dir / "stream_report.json").write_text(json.dumps(report, indent=1, default=str) + "\n", encoding="utf-8")
        return report

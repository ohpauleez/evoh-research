"""Parallel Track P1: Daily Memory Tool (`capture`, `distill`, `inject`) atop hardened `KnowledgeStore` (§11.1, §18.2).

Enforces all §18.2 daily-use rules:
- Operates ONLY on an explicitly selected completed session (never sweeps host session stores).
- Assigns captured sessions to DEV/HOLDOUT/VAULT at capture time over weekly blocks (§8.3).
- Writes standalone reversible prepared injection files; omitting the file restores stock behavior (P6).
- Never modifies user OpenCode prompts or config automatically.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import time
from typing import Any, Mapping, Sequence

from .assignment import TaskCandidate, assign_splits, group_tasks
from .config import ModelRef
from .gateway import GatewayClient
from .projection import ProjectedTrace, project_cli_file
from .records import (
    BitemporalEnvelope,
    EvidenceChannels,
    EvidenceClass,
    LessonRevision,
    RecordStatus,
    SourcePointer,
    SplitKind,
    sha256_text,
    utc_now_iso,
)
from .store import KnowledgeStore


@dataclass(frozen=True)
class CapturedDailySession:
    session_id: str
    project: str
    captured_at: str
    assigned_split: SplitKind
    block_id: str
    trace_path: Path
    event_ids: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "project": self.project,
            "captured_at": self.captured_at,
            "assigned_split": self.assigned_split.value,
            "block_id": self.block_id,
            "trace_path": str(self.trace_path),
            "event_count": len(self.event_ids),
        }


def capture_daily_session(
    *,
    project: str,
    session_id: str,
    cli_jsonl_path: Path,
    store: KnowledgeStore,
    capture_root: Path,
    assignment_secret: bytes,
    session_timestamp_iso: str | None = None,
) -> CapturedDailySession:
    """Explicitly capture one completed OpenCode session and assign its weekly split before any learner reads it."""
    ts = session_timestamp_iso or utc_now_iso()
    trace: ProjectedTrace = project_cli_file(cli_jsonl_path, run_id=session_id)

    # Keyed weekly-block assignment at capture time (§8.3, §18.2)
    cand = TaskCandidate(
        task_id=session_id,
        repository=project,
        presentation="daily",
        band="daily",
        timestamp=ts,
        patch_id=hashlib.sha256(f"{project}:{session_id}".encode("utf-8")).hexdigest(),
        normalized_diff_hash=trace.source_sha256,
    )
    groups = group_tasks([cand])
    manifest = assign_splits(
        groups,
        assignment_secret,
        protocol_id=f"daily-{project}",
        cadence="week",
        min_tasks_per_block=1,
    )
    ga = manifest.assignments[0]
    store.set_group_splits({ga.group_id: ga.split})

    # Register captured event pointers with T0 class
    for ev in trace.events:
        store.register_pointer(ev.event_id, kind="event", evidence_class=EvidenceClass.T0)

    out_dir = Path(capture_root) / project / session_id
    out_dir.mkdir(parents=True, exist_ok=True)
    trace_path = out_dir / "projected_trace.json"
    trace_path.write_text(json.dumps(trace.to_dict(), indent=2) + "\n", encoding="utf-8")

    captured = CapturedDailySession(
        session_id=session_id,
        project=project,
        captured_at=ts,
        assigned_split=ga.split,
        block_id=ga.block_id,
        trace_path=trace_path,
        event_ids=tuple(trace.event_ids()),
    )
    (out_dir / "capture_meta.json").write_text(
        json.dumps(captured.to_dict(), indent=2) + "\n", encoding="utf-8"
    )
    return captured


def distill_daily_lesson(
    *,
    captured: CapturedDailySession,
    store: KnowledgeStore,
    cue: str,
    procedure: str,
    executor_epoch: str,
    valid_from_commit: str | None = None,
    record_time: float | None = None,
    client: GatewayClient | None = None,
    model: ModelRef | None = None,
    replayed: bool = False,
) -> LessonRevision:
    """Legacy explicit capture adapter: retain an unreviewed DEV lesson, not active memory.

    This format has no outcome-bearing grounding contract. Use core.daily for new
    captures; an operator must review legacy lessons before daily retrieval.
    """
    if captured.assigned_split != SplitKind.DEV:
        raise ValueError(
            f"P1 violation: daily session {captured.session_id} assigned to {captured.assigned_split.value} "
            "cannot be distilled into active daily memory"
        )
    if not captured.event_ids:
        raise ValueError("captured session has no projected events to cite")

    final_cue = cue
    final_proc = procedure
    if client is not None and model is not None:
        trace_txt = captured.trace_path.read_text(encoding="utf-8")[:3000]
        reply = client.generate_exact(
            role="reflector",
            model=model,
            system=["Distill one concise reusable project lesson from the completed session. Return JSON {cue, procedure}."],
            messages=[{"role": "user", "text": f"Hint cue={cue}\nTrace:\n{trace_txt}"}],
            options={"evohNoTools": True},
            task_id=captured.session_id,
            purpose="daily_distill",
            replayed=replayed,
        )
        try:
            parsed = json.loads(reply.text.strip())
            if isinstance(parsed, dict):
                final_cue = str(parsed.get("cue") or final_cue)
                final_proc = str(parsed.get("procedure") or final_proc)
        except json.JSONDecodeError:
            pass

    now = record_time if record_time is not None else time.time()
    scope = f"daily/{captured.project}"
    rev_id = f"daily:{sha256_text(f'{scope}:{captured.session_id}:{final_cue}:{now}')[:12]}"
    lesson = LessonRevision(
        envelope=BitemporalEnvelope(
            id=rev_id,
            type="lesson_revision",
            scope=scope,
            status=RecordStatus.ADMITTED,
            record_time=now,
            valid_from_commit=valid_from_commit,
            valid_until_commit=None,
            sources=(SourcePointer(captured.event_ids[0], "event", EvidenceClass.T0),),
            executor_epoch=executor_epoch,
            harness_schema="daily-memory-v1",
            channels=EvidenceChannels(),  # §2.3: nothing at creation; application only from observed use
            ancestry_group_ids=(),
        ),
        cue=final_cue,
        procedure=final_proc,
        domain=captured.project,
        task_type="daily",
        judge_only=True,
        confidence_cap=0.6,
        applicability=(("daily_status", "pending"), ("grounding", "legacy_unverified"),
                       ("session_id", captured.session_id)),
    )
    store.admit_lesson(lesson, require_pointers=True)
    return lesson


def prepare_daily_injection(
    *,
    project: str,
    store: KnowledgeStore,
    task_brief: str,
    out_path: Path,
    as_of_time: float | None = None,
    executor_epoch: str | None = None,
    top_k: int = 5,
    max_bytes: int = 8192,
) -> dict[str, Any]:
    """Retrieve as-of lessons from `daily/<project>` and emit a reversible prepared injection file."""
    now = as_of_time if as_of_time is not None else time.time() + 1.0
    sel = store.retrieve(
        task_brief,
        scope=f"daily/{project}",
        as_of_time=now,
        executor_epoch=executor_epoch,
        top_k=top_k,
    )
    return store.prepare_injection(sel, task_brief=task_brief, out_path=out_path, max_bytes=max_bytes)

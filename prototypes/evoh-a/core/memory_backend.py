"""The `MemoryBackend` interface and its first implementation, the explicit bitemporal store (full-p-plan §3.2, §11).

Five operations: write a candidate, consolidate, retrieve as of a time, render, and record
exposure / application / outcome / harm events. P1 (daily memory) and P2 (executor experience) use
only this interface, so learned memories (MeMo, Metis, MEM1, Mem-alpha) can replace the explicit
store in the next experiment, and every record kept here is usable as their training data.

Candidates are appended to `candidates.jsonl` and never touch the store until `consolidate` runs
between tasks (P7); admission goes through the B2 machinery (`LibraryConsolidator`): mechanical
gates, append-only revisions, evidence channels.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import fcntl
import json
from pathlib import Path
import time
from typing import Any, Literal, Protocol, Sequence

from .b2_library import ConsolidatorProposalFn, LessonCandidate, LibraryConsolidator
from .records import EvidenceChannels, EvidenceClass, SourcePointer
from .store import KnowledgeStore, StoreSnapshot

EventKind = Literal["exposure", "application", "outcome", "harm"]


@dataclass(frozen=True)
class MemoryItem:
    item_id: str
    scope: str
    cue: str
    procedure: str
    score: float
    record_time: float


@dataclass(frozen=True)
class ConsolidationSummary:
    considered: int
    admitted: int  # add/update/merge revisions created
    skipped: int
    rejected: int
    results: tuple[dict[str, Any], ...] = field(default=())


class MemoryBackend(Protocol):
    name: str

    def write_candidate(self, candidate: LessonCandidate, *, pointers: Sequence[tuple[str, str, EvidenceClass]] = ()) -> str: ...

    def consolidate(self, *, record_time: float, proposal_fn: ConsolidatorProposalFn | None = None) -> ConsolidationSummary: ...

    def snapshot(self, *, as_of_time: float) -> str: ...

    def retrieve_as_of(self, query: str, *, scopes: Sequence[str], as_of_time: float, top_k: int = 5,
                       snapshot_id: str | None = None) -> list[MemoryItem]: ...

    def render(self, items: Sequence[MemoryItem], *, max_chars: int = 4000) -> str: ...

    def record_event(self, item_id: str, kind: EventKind, *, pointer: str, record_time: float) -> str | None: ...


def _candidate_to_dict(c: LessonCandidate) -> dict[str, Any]:
    d = asdict(c)
    d["sources"] = [{"pointer_id": s.pointer_id, "kind": s.kind, "evidence_class": s.evidence_class.value} for s in c.sources]
    d["channels"] = {
        "exposure": c.channels.exposure,
        "application": c.channels.application,
        "outcome_association": list(c.channels.outcome_association),
        "intervention_evidence": list(c.channels.intervention_evidence),
        "observed_harm": list(c.channels.observed_harm),
    }
    return d


def _candidate_from_dict(d: dict[str, Any]) -> LessonCandidate:
    ch = d.get("channels") or {}
    return LessonCandidate(
        candidate_id=str(d["candidate_id"]),
        task_id=str(d["task_id"]),
        group_id=str(d["group_id"]),
        scope=str(d["scope"]),
        cue=str(d["cue"]),
        procedure=str(d["procedure"]),
        domain=str(d["domain"]),
        task_type=str(d["task_type"]),
        sources=tuple(SourcePointer(s["pointer_id"], s["kind"], EvidenceClass(s["evidence_class"])) for s in d.get("sources") or ()),
        executor_epoch=str(d["executor_epoch"]),
        valid_from_commit=d.get("valid_from_commit"),
        related_lesson_ids=tuple(d.get("related_lesson_ids") or ()),
        suggested_op=str(d.get("suggested_op") or "add"),
        is_task_fact=bool(d.get("is_task_fact")),
        forbidden_edit_flags=tuple(d.get("forbidden_edit_flags") or ()),
        judge_only=bool(d.get("judge_only")),
        confidence_cap=d.get("confidence_cap"),
        channels=EvidenceChannels(
            exposure=int(ch.get("exposure") or 0),
            application=int(ch.get("application") or 0),
            outcome_association=tuple(ch.get("outcome_association") or ()),
            intervention_evidence=tuple(ch.get("intervention_evidence") or ()),
            observed_harm=tuple(ch.get("observed_harm") or ()),
        ),
        derived_under=tuple(d.get("derived_under") or ()),
    )


class ExplicitStoreBackend:
    """`KnowledgeStore` + append-only candidate queue + B2 consolidation."""

    name = "explicit-bitemporal-store-v1"

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.store = KnowledgeStore(self.root / "store")
        self._candidates = self.root / "candidates.jsonl"
        self._done = self.root / "candidates_done.jsonl"
        self._events = self.root / "events.jsonl"

    def _append(self, path: Path, row: dict[str, Any]) -> None:
        with path.open("a", encoding="utf-8") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            fh.write(json.dumps(row, sort_keys=True) + "\n")

    def _rows(self, path: Path) -> list[dict[str, Any]]:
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

    def write_candidate(self, candidate: LessonCandidate, *, pointers: Sequence[tuple[str, str, EvidenceClass]] = ()) -> str:
        """Queue a candidate; `pointers` (id, kind, class) are registered so admission can resolve them."""
        for pid, kind, cls in pointers:
            if not self.store.has_pointer(pid):
                self.store.register_pointer(pid, kind=kind, evidence_class=cls)
        self._append(self._candidates, {"at": time.time(), "candidate": _candidate_to_dict(candidate)})
        return candidate.candidate_id

    def pending_candidates(self) -> list[LessonCandidate]:
        done = {r.get("candidate_id") for r in self._rows(self._done)}
        out: list[LessonCandidate] = []
        seen: set[str] = set()
        for row in self._rows(self._candidates):
            c = _candidate_from_dict(row["candidate"])
            if c.candidate_id in done or c.candidate_id in seen:
                continue
            seen.add(c.candidate_id)
            out.append(c)
        return out

    def consolidate(self, *, record_time: float, proposal_fn: ConsolidatorProposalFn | None = None) -> ConsolidationSummary:
        """Apply every pending candidate in queue order. Must run between tasks (P7 is enforced by the store)."""
        consolidator = LibraryConsolidator(self.store, proposal_fn=proposal_fn)
        admitted = skipped = rejected = 0
        results: list[dict[str, Any]] = []
        pending = self.pending_candidates()
        for i, cand in enumerate(pending):
            res = consolidator.consolidate_candidate(cand, record_time=record_time + i * 1e-6)
            if res.op == "skip" and res.applied:
                skipped += 1
            elif res.applied:
                admitted += 1
            else:
                rejected += 1
            row = {"candidate_id": cand.candidate_id, "op": res.op, "applied": res.applied,
                   "revision": res.created_revision_id, "reason": res.reason, "at": record_time}
            results.append(row)
            self._append(self._done, row)
        folded = self.fold_events(record_time=record_time + len(pending) * 1e-6 + 1e-3)
        results.append({"events_folded": folded})
        return ConsolidationSummary(len(pending), admitted, skipped, rejected, tuple(results))

    def snapshot(self, *, as_of_time: float) -> str:
        return self.store.create_snapshot(as_of_time=as_of_time, persist=True).snapshot_id

    def _snapshot(self, snapshot_id: str | None) -> StoreSnapshot | None:
        return self.store.load_snapshot(snapshot_id) if snapshot_id else None

    def retrieve_as_of(self, query: str, *, scopes: Sequence[str], as_of_time: float, top_k: int = 5,
                       snapshot_id: str | None = None) -> list[MemoryItem]:
        snap = self._snapshot(snapshot_id)
        items: list[MemoryItem] = []
        for scope in scopes:
            res = self.store.retrieve(query, scope=scope, as_of_time=as_of_time, snapshot=snap, top_k=top_k)
            by_id = {c.record_id: c for c in res.candidates}
            for rid in res.selected_ids:
                lesson = self.store.get_lesson(rid)
                if lesson is None:
                    continue
                items.append(MemoryItem(rid, scope, lesson.cue, lesson.procedure, by_id[rid].score, lesson.envelope.record_time))
        items.sort(key=lambda m: (-m.score, m.item_id))
        return items[:top_k]

    def render(self, items: Sequence[MemoryItem], *, max_chars: int = 4000) -> str:
        if not items:
            return ""
        lines = ["Prior experience in this repository (retrieved, may be outdated; verify before relying on it):"]
        for it in items:
            line = f"- [{it.item_id}] {it.cue}: {it.procedure}"
            if sum(len(x) + 1 for x in lines) + len(line) > max_chars:
                break
            lines.append(line)
        return "\n".join(lines) if len(lines) > 1 else ""

    def record_event(self, item_id: str, kind: EventKind, *, pointer: str, record_time: float) -> str | None:
        """Log one event. Channels are folded into the store in a batch at the next consolidation."""
        self._append(self._events, {"item_id": item_id, "kind": kind, "pointer": pointer, "at": record_time})
        return None

    def events(self) -> list[dict[str, Any]]:
        return self._rows(self._events)

    def _latest_revision(self, item_id: str) -> str | None:
        """The active revision that descends from `item_id` (revisions supersede their predecessors)."""
        successor: dict[str, str] = {}
        for lesson in self.store.list_lessons(active_only=False, include_archived=True):
            for sid in (lesson.envelope.supersedes or "").split(","):
                if sid.strip():
                    successor[sid.strip()] = lesson.envelope.id
        current, hops = item_id, 0
        while current in successor and hops < 1000:
            current, hops = successor[current], hops + 1
        lesson = self.store.get_lesson(current)
        if lesson is None or lesson.envelope.status.value == "archived":
            return None
        return current

    def fold_events(self, *, record_time: float) -> dict[str, int]:
        """Fold events logged since the last fold into each item's evidence channels (between tasks)."""
        marker = self.root / "events_folded.json"
        folded = json.loads(marker.read_text(encoding="utf-8"))["count"] if marker.is_file() else 0
        rows = self.events()
        new = rows[folded:]
        per_item: dict[str, dict[str, Any]] = {}
        for r in new:
            agg = per_item.setdefault(r["item_id"], {"exposure": 0, "application": 0, "outcome": [], "harm": []})
            if r["kind"] in ("exposure", "application"):
                agg[r["kind"]] += 1
            else:
                agg[r["kind"]].append(r["pointer"])
        updated = missing = 0
        for i, (item_id, agg) in enumerate(sorted(per_item.items())):
            target = self._latest_revision(item_id)
            if target is None:
                missing += 1
                continue
            self.store.record_channel_event(
                target,
                record_time=record_time + i * 1e-6,
                add_exposure=agg["exposure"],
                add_application=agg["application"],
                add_outcome_association=agg["outcome"],
                add_observed_harm=agg["harm"],
            )
            updated += 1
        marker.write_text(json.dumps({"count": len(rows)}) + "\n", encoding="utf-8")
        return {"events": len(new), "items_updated": updated, "items_missing": missing}

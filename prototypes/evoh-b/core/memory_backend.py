"""The `MemoryBackend` interface and its first implementation, the explicit bitemporal store (full-p-plan §3.2, §11).

Five operations: write a candidate, consolidate, retrieve as of a time, render, and record
exposure / application / outcome / harm events. P1 (daily memory) and P2 (executor experience) use
only this interface, so learned memories (MeMo, Metis, MEM1, Mem-alpha) can replace the explicit
store in the next experiment, and every record kept here is usable as their training data.

Candidates are appended to `candidates.jsonl` and never touch the store until `consolidate` runs
between tasks (P7); admission goes through the B2 machinery (`LibraryConsolidator`): mechanical
gates, append-only revisions, evidence channels.

Crash safety (P20 for the daily lane, which uses these operations directly):
- Appends (`candidates.jsonl`, `candidates_done.jsonl`, `events.jsonl`) are flushed and fsynced and
  always start on a fresh line, so a torn tail is skipped and never merges with the next row.
- `consolidate` writes a `begin` intent (with the store's revision high-water mark) before applying
  a candidate and a `done` row after. On resume, a begun candidate whose application already reached
  the store (the store grew past the mark) is recovered from the store, never applied twice.
- `record_event` rows may carry an `event_id`; `fold_events` counts each id once.
- `fold_events` persists an intent (`events_folded.json`: the event range and, per item, the target
  revision and record time) before touching the store, and the new count after. On resume, an item
  whose channel revision already exists (a `:ch:` revision superseding the recorded target at the
  recorded time) is not folded again. A crash at any point leaves every count unchanged on re-run.

Read-only use: `ExplicitStoreBackend(root, readonly=True)` opens an existing store without creating,
locking or writing anything (`ReadOnlyKnowledgeStore`); every write raises `ReadOnlyStoreError`.
The executor sidecar reads a frozen experience store this way.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
import fcntl
import json
import os
from pathlib import Path
import threading
import time
from typing import Any, Iterator, Literal, Mapping, Protocol, Sequence

from .b2_library import ConsolidatorProposalFn, LessonCandidate, LibraryConsolidator
from .records import EvidenceChannels, EvidenceClass, SourcePointer
from .store import KnowledgeStore, StoreSnapshot

EventKind = Literal["exposure", "application", "outcome", "harm"]
FOLD_STATE_FILE = "events_folded.json"


class ReadOnlyStoreError(PermissionError):
    """Raised when a read-only store or backend is asked to write."""


class ReadOnlyKnowledgeStore(KnowledgeStore):
    """A `KnowledgeStore` over an existing directory that never creates, locks or writes a file.

    Safe for a frozen store (no concurrent writer). Reads use only the in-process lock; every write
    path (`_write_json`, `_append_immutable_locked`) raises `ReadOnlyStoreError`.
    """

    REQUIRED = ("index.json", "pointers/registry.json", "entries", "snapshots")

    def __init__(self, root: Path) -> None:
        root = Path(root)
        missing = [rel for rel in self.REQUIRED if not (root / rel).exists()]
        if missing:
            raise FileNotFoundError(f"not a knowledge store (missing {missing}): {root}")
        super().__init__(root)  # every directory and file exists, so the base constructor writes nothing

    @contextmanager
    def _exclusive_lock(self) -> Iterator[None]:
        with self._tlock:
            yield

    @staticmethod
    def _write_json(path: Path, data: Mapping[str, Any]) -> None:
        raise ReadOnlyStoreError(f"read-only store: refused to write {path}")

    def _append_immutable_locked(self, record_id: str, payload: Mapping[str, Any]) -> str:
        raise ReadOnlyStoreError(f"read-only store: refused to append {record_id!r}")


def atomic_write_json(path: Path, data: Any) -> None:
    """Write JSON through an fsynced temp file and an atomic rename (the old or the new file, never a mix)."""
    path = Path(path)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        fh.write(json.dumps(data, indent=2, sort_keys=True, default=str) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def append_jsonl_durable(path: Path, row: Mapping[str, Any]) -> None:
    """Append one JSON line under an exclusive lock, on a fresh line, flushed and fsynced."""
    with Path(path).open("a+b") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        fh.seek(0, os.SEEK_END)
        size = fh.tell()
        prefix = b""
        if size > 0:
            fh.seek(size - 1)
            prefix = b"" if fh.read(1) == b"\n" else b"\n"
            fh.seek(0, os.SEEK_END)
        fh.write(prefix + (json.dumps(row, sort_keys=True, default=str) + "\n").encode("utf-8"))
        fh.flush()
        os.fsync(fh.fileno())


def store_revision_order(store: KnowledgeStore) -> list[str]:
    """The store's append order of record ids (its high-water mark is `len(...)`)."""
    with store._exclusive_lock():
        return list(store._read_index_locked(bypass_cache=True).get("order") or ())


@dataclass(frozen=True)
class MemoryItem:
    item_id: str
    scope: str
    cue: str
    procedure: str
    score: float
    record_time: float
    # Daily applicability notes ("other_branch", "unknown", "dependency_changed"); rendering only.
    notes: tuple[str, ...] = ()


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

    def record_event(self, item_id: str, kind: EventKind, *, pointer: str, record_time: float,
                     event_id: str | None = None) -> str | None: ...


def _candidate_to_dict(c: LessonCandidate) -> dict[str, Any]:
    d = asdict(c)
    d["sources"] = [{"pointer_id": s.pointer_id, "kind": s.kind, "evidence_class": s.evidence_class.value} for s in c.sources]
    d["channels"] = c.channels.to_dict()
    d["applicability"] = dict(c.applicability) if c.applicability else {}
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
        channels=EvidenceChannels.from_dict(ch),
        derived_under=tuple(d.get("derived_under") or ()),
        applicability=dict(d.get("applicability") or {}),
    )


class ExplicitStoreBackend:
    """`KnowledgeStore` + append-only candidate queue + B2 consolidation."""

    name = "explicit-bitemporal-store-v1"

    def __init__(self, root: Path, *, readonly: bool = False) -> None:
        self.root = Path(root)
        self.readonly = bool(readonly)
        if self.readonly:
            self.store: KnowledgeStore = ReadOnlyKnowledgeStore(self.root / "store")
        else:
            self.root.mkdir(parents=True, exist_ok=True)
            self.store = KnowledgeStore(self.root / "store")
        self._candidates = self.root / "candidates.jsonl"
        self._done = self.root / "candidates_done.jsonl"
        self._events = self.root / "events.jsonl"
        self._fold_state = self.root / FOLD_STATE_FILE

    def _require_writable(self, op: str) -> None:
        if self.readonly:
            raise ReadOnlyStoreError(f"read-only backend {self.root}: refused {op}")

    def _append(self, path: Path, row: dict[str, Any]) -> None:
        self._require_writable(f"append to {path.name}")
        append_jsonl_durable(path, row)

    def _rows(self, path: Path) -> list[dict[str, Any]]:
        if not path.is_file():
            return []
        out = []
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue  # a torn line from a crash mid-append
                if isinstance(row, dict):
                    out.append(row)
        return out

    def write_candidate(self, candidate: LessonCandidate, *, pointers: Sequence[tuple[str, str, EvidenceClass]] = ()) -> str:
        """Queue a candidate; `pointers` (id, kind, class) are registered so admission can resolve them."""
        self._require_writable("write_candidate")
        for pid, kind, cls in pointers:
            if not self.store.has_pointer(pid):
                self.store.register_pointer(pid, kind=kind, evidence_class=cls)
        self._append(self._candidates, {"at": time.time(), "candidate": _candidate_to_dict(candidate)})
        return candidate.candidate_id

    def _done_rows(self) -> tuple[set[str], dict[str, dict[str, Any]]]:
        """(candidate ids with a completion row, candidate id -> latest `begin` intent without one)."""
        done: set[str] = set()
        begun: dict[str, dict[str, Any]] = {}
        for r in self._rows(self._done):
            cid = str(r.get("candidate_id"))
            if r.get("phase") == "begin":
                begun[cid] = r
            else:
                done.add(cid)
        return done, {k: v for k, v in begun.items() if k not in done}

    def pending_candidates(self) -> list[LessonCandidate]:
        done, _begun = self._done_rows()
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
        """Apply every pending candidate in queue order. Must run between tasks (P7 is enforced by the store).

        Crash-safe: a `begin` intent with the store's high-water mark precedes each application; a
        candidate begun before a crash whose revisions reached the store is recovered, not re-applied.
        """
        self._require_writable("consolidate")
        consolidator = LibraryConsolidator(self.store, proposal_fn=proposal_fn)
        admitted = skipped = rejected = 0
        results: list[dict[str, Any]] = []
        pending = self.pending_candidates()
        _done, begun = self._done_rows()
        for i, cand in enumerate(pending):
            intent = begun.get(cand.candidate_id)
            t = float(intent["t"]) if intent is not None and "t" in intent else record_time + i * 1e-6
            order = store_revision_order(self.store)
            if intent is not None and len(order) > int(intent.get("hwm", len(order))):
                # Applied before a crash: the revisions it appended are in the store, its done row is not.
                new_ids = order[int(intent["hwm"]):]
                rev = next((rid for rid in new_ids if self.store.get_lesson(rid) is not None), None)
                row = {"candidate_id": cand.candidate_id, "op": "recovered", "applied": True, "revision": rev,
                       "reason": f"applied before a crash; recovered from {len(new_ids)} store revision(s)", "at": record_time,
                       "recovered": True}
                admitted += 1
            else:
                self._append(self._done, {"candidate_id": cand.candidate_id, "phase": "begin", "hwm": len(order), "t": t,
                                          "at": record_time})
                res = consolidator.consolidate_candidate(cand, record_time=t)
                if res.op == "skip" and res.applied:
                    skipped += 1
                elif res.applied:
                    admitted += 1
                else:
                    rejected += 1
                row = {"candidate_id": cand.candidate_id, "op": res.op, "applied": res.applied,
                       "revision": res.created_revision_id, "reason": res.reason, "at": record_time}
            results.append(row)
            self._append(self._done, {**row, "phase": "done"})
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
        used = len(lines[0])
        for it in items:
            line = f"- [{it.item_id}] {it.cue}: {it.procedure}"
            if used + 1 + len(line) > max_chars:
                continue  # Tier A5: skip lessons that don't fit instead of stopping (never render empty on one large item)
            lines.append(line)
            used += 1 + len(line)
        return "\n".join(lines) if len(lines) > 1 else ""

    def record_event(self, item_id: str, kind: EventKind, *, pointer: str, record_time: float,
                     event_id: str | None = None) -> str | None:
        """Log one event. Channels are folded into the store in a batch at the next consolidation.

        `outcome` events are outcome associations of runs that applied the item; a pointer starting
        with `neg:` is a negative association (failed run). `harm` is reserved for intervention-
        supported harm (ablation or a demonstrated regression), never a failed run (§2.3).
        `event_id` (optional) makes the event idempotent: the fold counts each id once.
        """
        if kind not in ("exposure", "application", "outcome", "harm"):
            raise ValueError(f"unknown memory event kind {kind!r}")
        row: dict[str, Any] = {"item_id": item_id, "kind": kind, "pointer": pointer, "at": record_time}
        if event_id:
            row["event_id"] = event_id
        self._append(self._events, row)
        return event_id

    def events(self) -> list[dict[str, Any]]:
        return self._rows(self._events)

    def event_ids(self) -> set[str]:
        return {str(r["event_id"]) for r in self.events() if r.get("event_id")}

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

    def _read_fold_state(self) -> dict[str, Any]:
        if not self._fold_state.is_file():
            return {"count": 0, "intent": None}
        try:
            raw = json.loads(self._fold_state.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:  # written atomically, so this is corruption, not a crash
            raise RuntimeError(f"corrupt fold state {self._fold_state}: {exc}") from exc
        return {"count": int(raw.get("count", 0)), "intent": raw.get("intent")}

    def _fold_applied(self, target: str, *, record_time: float) -> bool:
        """True when a channel revision of this fold (supersedes `target`, at the recorded time) exists."""
        prior = self.store.get_lesson(target)
        if prior is None:
            return False
        new_t = max(float(record_time), prior.envelope.record_time)
        for lesson in self.store.list_lessons(active_only=False, include_archived=True):
            env = lesson.envelope
            if ":ch:" in env.id and target in (s.strip() for s in (env.supersedes or "").split(",")) and env.record_time == new_t:
                return True
        return False

    def fold_events(self, *, record_time: float) -> dict[str, int]:
        """Fold events logged since the last fold into each item's evidence channels (between tasks).

        Idempotent under a crash at any point: the batch (event range, per-item target revision and
        record time) is persisted as an intent before the store is touched; on resume the intent is
        finished, skipping items whose channel revision already exists. Events carrying an
        `event_id` are counted once even if they were appended twice.
        """
        self._require_writable("fold_events")
        state = self._read_fold_state()
        folded = int(state["count"])
        intent = state.get("intent")
        resumed = isinstance(intent, dict) and int(intent.get("to", 0)) > folded
        if not resumed:
            rows = self.events()
            seen = {str(r["event_id"]) for r in rows[:folded] if r.get("event_id")}
            per_item: dict[str, dict[str, Any]] = {}
            for r in rows[folded:]:
                eid = r.get("event_id")
                if eid:
                    if eid in seen:
                        continue
                    seen.add(str(eid))
                agg = per_item.setdefault(str(r["item_id"]), {"exposure": 0, "application": 0, "outcome": [], "harm": []})
                if r["kind"] in ("exposure", "application"):
                    agg[r["kind"]] += 1
                elif r["kind"] in ("outcome", "harm"):
                    agg[r["kind"]].append(r["pointer"])
            items: dict[str, dict[str, Any]] = {}
            for i, (item_id, agg) in enumerate(sorted(per_item.items())):
                items[item_id] = {"target": self._latest_revision(item_id), "t": record_time + i * 1e-6, **agg}
            intent = {"from": folded, "to": len(rows), "events": len(rows) - folded, "items": items}
            if items:
                atomic_write_json(self._fold_state, {"count": folded, "intent": intent})
        assert isinstance(intent, dict)
        updated = missing = 0
        for item_id in sorted(intent["items"]):
            spec = intent["items"][item_id]
            target = spec.get("target")
            if target is None:
                missing += 1
                continue
            if resumed and self._fold_applied(str(target), record_time=float(spec["t"])):
                updated += 1
                continue
            self.store.record_channel_event(
                str(target),
                record_time=float(spec["t"]),
                add_exposure=int(spec["exposure"]),
                add_application=int(spec["application"]),
                add_outcome_association=list(spec["outcome"]),
                add_observed_harm=list(spec["harm"]),
            )
            updated += 1
        atomic_write_json(self._fold_state, {"count": int(intent["to"]), "intent": None})
        out = {"events": int(intent["events"]), "items_updated": updated, "items_missing": missing}
        if resumed:  # the interrupted batch is finished; fold what was logged after it
            rest = self.fold_events(record_time=record_time + 1e-3)
            out = {k: out[k] + int(rest.get(k, 0)) for k in out} | {"resumed": 1}
        return out

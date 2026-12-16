"""Shared bitemporal Knowledge Store core with append-only revisions, locking, and as-of BM25 (§11, §9.5, P1/P3/P7/P11).

Hardened guarantees:
- Cross-thread + cross-process locking (`threading.RLock` + `fcntl.flock`) with unique temp files
  so concurrent admissions never lose updates or corrupt `index.json`.
- Collision-free entry filenames (`<safe>_<sha256[:8]>.json`) preventing ID sanitization collisions.
- Strict P1 enforcement: pointer `evidence_class` is verified against `pointers/registry.json`
  (a V/F pointer can never be disguised as T0), `group_splits` ancestry is enforced (with optional
  `strict_splits=True` fail-closed on unknown groups), and merges preserve ancestry & flags.
- Strict P3 revision-graph discipline: `update_lesson`, `archive_lesson`, and `merge_lessons`
  require active, non-archived target revisions; self-merge is forbidden; `record_time` must be
  monotonic (`>= max(prior.record_time)`) across `supersedes` chains (preventing back-dated P11 leaks).
- Store-boundary P7 active-task lock (`begin_task` / `end_task`).
- Cached O(n) index/entry reads with mtime invalidation; read-only `retrieve()` does not write
  snapshot files to disk unless `persist_snapshot=True`.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import threading
from typing import Any, Iterator, Mapping, Sequence
import uuid

from .records import (
    BitemporalEnvelope,
    EvidenceChannels,
    EvidenceClass,
    LessonRevision,
    RecordStatus,
    SplitKind,
    TaskFact,
    canonical_json,
    sha256_text,
)

STOP_WORDS = frozenset(
    "a an and are as at be been both by can could do does for from has have in into is it "
    "its may no of on or our should some than that the their these this those to was were when "
    "which with without would your restore preserve preserving symptoms unexpectedly ordinary".split()
)

LEARNER_SCOPE_PREFIXES: tuple[str, ...] = ("evoh/improve/", "evoh/exec/", "daily/")


class StoreIntegrityError(ValueError):
    """Raised on duplicate ID collision, corruption, unresolved pointers, or admission/P1/P3/P7 failure."""


def _metadata_text(item: Any) -> str:
    return " ".join([str(item.domain or ""), str(item.task_type or "")] + [str(v) for _k, v in (item.applicability or ())])


def tokenize(text: str) -> list[str]:
    """Deterministic tokenizer matching `memory_contract.py`."""
    return [tok for tok in re.findall(r"[a-z0-9_]+", text.lower()) if tok not in STOP_WORDS]


@dataclass(frozen=True)
class RetrievalCandidate:
    record_id: str
    score: float
    cue: str
    record_time: float
    executor_epoch: str
    unvalidated_for_epoch: bool


@dataclass(frozen=True)
class RetrievalResult:
    query: str
    scope: str
    as_of_time: float
    snapshot_id: str
    method: str
    query_tokens: tuple[str, ...]
    candidates: tuple[RetrievalCandidate, ...]
    selected_ids: tuple[str, ...]
    no_match: bool
    ties: tuple[tuple[str, str], ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "query": self.query,
            "scope": self.scope,
            "as_of_time": self.as_of_time,
            "snapshot_id": self.snapshot_id,
            "method": self.method,
            "query_tokens": list(self.query_tokens),
            "candidates": [
                {
                    "record_id": c.record_id,
                    "score": round(c.score, 6),
                    "cue": c.cue,
                    "record_time": c.record_time,
                    "executor_epoch": c.executor_epoch,
                    "unvalidated_for_epoch": c.unvalidated_for_epoch,
                }
                for c in self.candidates
            ],
            "selected_ids": list(self.selected_ids),
            "no_match": self.no_match,
            "ties": [list(t) for t in self.ties],
        }


@dataclass(frozen=True)
class StoreSnapshot:
    """Immutable point-in-time snapshot frozen at block boundaries or task start (P7, P11)."""

    snapshot_id: str
    as_of_time: float
    entry_hashes: Mapping[str, str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "snapshot_id": self.snapshot_id,
            "as_of_time": self.as_of_time,
            "entry_hashes": dict(sorted(self.entry_hashes.items())),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "StoreSnapshot":
        return cls(
            snapshot_id=str(data["snapshot_id"]),
            as_of_time=float(data["as_of_time"]),
            entry_hashes={str(k): str(v) for k, v in dict(data.get("entry_hashes", {})).items()},
        )


class KnowledgeStore:
    """Append-only, hash-verified, concurrency-safe bitemporal store shared across EvoH and daily memory."""

    def __init__(
        self,
        root: Path,
        *,
        group_splits: Mapping[str, SplitKind] | None = None,
        strict_splits: bool = False,
    ) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "entries").mkdir(exist_ok=True)
        (self.root / "pointers").mkdir(exist_ok=True)
        (self.root / "snapshots").mkdir(exist_ok=True)
        self._group_splits: dict[str, SplitKind] = dict(group_splits or {})
        self._strict_splits = strict_splits
        self._index_path = self.root / "index.json"
        self._pointers_path = self.root / "pointers" / "registry.json"
        self._lock_path = self.root / ".store.lock"
        self._tlock = threading.RLock()
        self._lock_depth = 0
        self._lock_fh: Any = None
        self._active_tasks: set[str] = set()
        self._index_cache: tuple[float, dict[str, Any]] | None = None
        self._entry_cache: dict[tuple[str, str], dict[str, Any]] = {}

        with self._exclusive_lock():
            if not self._index_path.exists():
                self._write_json(self._index_path, {"entries": {}, "order": []})
            if not self._pointers_path.exists():
                self._write_json(self._pointers_path, {"pointers": {}})

    @contextmanager
    def _exclusive_lock(self) -> Iterator[None]:
        with self._tlock:
            if self._lock_depth == 0:
                self._lock_path.parent.mkdir(parents=True, exist_ok=True)
                fh = self._lock_path.open("a+")
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
                self._lock_fh = fh
            self._lock_depth += 1
            try:
                yield
            finally:
                self._lock_depth -= 1
                if self._lock_depth == 0 and self._lock_fh is not None:
                    fh = self._lock_fh
                    self._lock_fh = None
                    try:
                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                    finally:
                        fh.close()

    def set_group_splits(self, group_splits: Mapping[str, SplitKind]) -> None:
        with self._tlock:
            self._group_splits.update(group_splits)

    def begin_task(self, task_id: str) -> None:
        """Mark a task active at the store boundary (enforces P7: no consolidation during active task)."""
        with self._tlock:
            self._active_tasks.add(task_id)

    def end_task(self, task_id: str) -> None:
        with self._tlock:
            self._active_tasks.discard(task_id)

    def active_tasks(self) -> frozenset[str]:
        with self._tlock:
            return frozenset(self._active_tasks)

    def _assert_no_active_task_p7(self, op: str) -> None:
        if self._active_tasks:
            raise StoreIntegrityError(
                f"P7 violation: store operation {op!r} attempted while task(s) {sorted(self._active_tasks)} are active"
            )

    def register_pointer(
        self,
        pointer_id: str,
        *,
        kind: str,
        evidence_class: EvidenceClass,
        metadata: Mapping[str, Any] | None = None,
    ) -> None:
        if not pointer_id.strip():
            raise StoreIntegrityError("pointer_id must be non-empty")
        with self._exclusive_lock():
            reg = self._read_json(self._pointers_path)
            pointers = reg["pointers"]
            new_entry = {
                "kind": kind,
                "evidence_class": evidence_class.value,
                "metadata": dict(metadata or {}),
            }
            if pointer_id in pointers and pointers[pointer_id] != new_entry:
                raise StoreIntegrityError(f"conflicting re-registration of pointer {pointer_id!r}")
            pointers[pointer_id] = new_entry
            self._write_json(self._pointers_path, reg)

    def get_pointer(self, pointer_id: str) -> dict[str, Any] | None:
        with self._exclusive_lock():
            reg = self._read_json(self._pointers_path)
            entry = reg["pointers"].get(pointer_id)
            return dict(entry) if isinstance(entry, dict) else None

    def has_pointer(self, pointer_id: str) -> bool:
        return self.get_pointer(pointer_id) is not None

    def put_task_fact(self, fact: TaskFact, *, record_time: float, executor_epoch: str) -> str:
        scope = f"evoh/task/{fact.task_id}"
        payload = {
            "kind": "task_fact",
            "scope": scope,
            "record_time": record_time,
            "executor_epoch": executor_epoch,
            "fact": fact.to_dict(),
        }
        with self._exclusive_lock():
            return self._append_immutable_locked(fact.fact_id, payload)

    def list_task_facts(self, task_id: str, *, source_fingerprint: str | None = None) -> list[TaskFact]:
        scope = f"evoh/task/{task_id}"
        out: list[TaskFact] = []
        with self._exclusive_lock():
            for _eid, entry in self._iter_entries_locked():
                if entry.get("kind") != "task_fact" or entry.get("scope") != scope:
                    continue
                f = entry["fact"]
                if source_fingerprint is not None and f["source_fingerprint"] != source_fingerprint:
                    continue
                out.append(
                    TaskFact(
                        fact_id=f["fact_id"],
                        task_id=f["task_id"],
                        source_fingerprint=f["source_fingerprint"],
                        fact_text=f["fact_text"],
                        evidence_pointers=tuple(f["evidence_pointers"]),
                    )
                )
        return out

    def admit_lesson(
        self,
        lesson: LessonRevision,
        *,
        require_pointers: bool = True,
        allow_duplicate_cue: bool = False,
        enforce_p7: bool = True,
    ) -> str:
        with self._exclusive_lock():
            if enforce_p7:
                self._assert_no_active_task_p7("admit_lesson")
            env = lesson.envelope
            self._check_admission_rules_locked(lesson, require_pointers=require_pointers)

            if not allow_duplicate_cue and env.supersedes is None and env.status == RecordStatus.ADMITTED:
                norm_cue = " ".join(tokenize(lesson.cue))
                for existing in self._list_lessons_locked(scope=env.scope, include_archived=False, active_only=True):
                    if " ".join(tokenize(existing.cue)) == norm_cue:
                        raise StoreIntegrityError(
                            f"duplicate active cue in scope {env.scope!r} (matches {existing.envelope.id!r}); "
                            "use update_lesson or merge_lessons instead"
                        )

            payload = {
                "kind": "lesson_revision",
                "scope": env.scope,
                "record_time": env.record_time,
                "lesson": lesson.to_dict(),
            }
            return self._append_immutable_locked(env.id, payload)

    def _active_ids_in_scope_locked(self, scope: str) -> set[str]:
        return {
            l.envelope.id
            for l in self._list_lessons_locked(scope=scope, include_archived=False, active_only=True)
        }

    def update_lesson(
        self,
        prior_id: str,
        new_lesson: LessonRevision,
        *,
        require_pointers: bool = True,
    ) -> str:
        with self._exclusive_lock():
            self._assert_no_active_task_p7("update_lesson")
            prior = self._get_lesson_locked(prior_id)
            if prior is None:
                raise StoreIntegrityError(f"cannot update unknown lesson {prior_id!r}")
            if prior.envelope.status == RecordStatus.ARCHIVED:
                raise StoreIntegrityError(f"cannot update archived lesson {prior_id!r} (P3)")
            active_ids = self._active_ids_in_scope_locked(prior.envelope.scope)
            if prior_id not in active_ids:
                raise StoreIntegrityError(
                    f"cannot branch from superseded lesson {prior_id!r}; update the active head revision (P3)"
                )
            if new_lesson.envelope.supersedes != prior_id:
                raise StoreIntegrityError(
                    f"update revision {new_lesson.envelope.id!r} must set supersedes={prior_id!r}"
                )
            if new_lesson.envelope.record_time < prior.envelope.record_time:
                raise StoreIntegrityError(
                    f"P11 violation: update record_time {new_lesson.envelope.record_time} < "
                    f"prior record_time {prior.envelope.record_time}"
                )
            return self.admit_lesson(
                new_lesson, require_pointers=require_pointers, allow_duplicate_cue=True, enforce_p7=False
            )

    def merge_lessons(
        self,
        source_ids: Sequence[str],
        merged_id: str,
        *,
        cue: str,
        procedure: str,
        record_time: float,
        executor_epoch: str,
        extra_ancestry_group_ids: Sequence[str] = (),
        extra_forbidden_flags: Sequence[str] = (),
        require_pointers: bool = True,
    ) -> str:
        with self._exclusive_lock():
            self._assert_no_active_task_p7("merge_lessons")
            unique_ids = list(dict.fromkeys(source_ids))
            if len(unique_ids) < 2:
                raise StoreIntegrityError("merge_lessons requires at least two distinct source lessons (P3)")

            sources_lessons: list[LessonRevision] = []
            for sid in unique_ids:
                got = self._get_lesson_locked(sid)
                if got is None:
                    raise StoreIntegrityError(f"cannot merge unknown lesson {sid!r}")
                if got.envelope.status == RecordStatus.ARCHIVED:
                    raise StoreIntegrityError(f"cannot resurrect archived lesson {sid!r} via merge (P3)")
                sources_lessons.append(got)

            first = sources_lessons[0]
            scope = first.envelope.scope
            if any(item.envelope.scope != scope for item in sources_lessons):
                raise StoreIntegrityError("cross-scope merge requires explicit promotion (§11.4)")

            active_ids = self._active_ids_in_scope_locked(scope)
            for item in sources_lessons:
                if item.envelope.id not in active_ids:
                    raise StoreIntegrityError(
                        f"cannot merge non-active/superseded lesson {item.envelope.id!r} (P3)"
                    )
                if record_time < item.envelope.record_time:
                    raise StoreIntegrityError(
                        f"P11 violation: merge record_time {record_time} < prior {item.envelope.record_time}"
                    )

            channels = EvidenceChannels()
            all_sources: dict[str, Any] = {}
            derived: set[str] = set()
            ancestry: set[str] = set(extra_ancestry_group_ids)
            forbidden: set[str] = set(extra_forbidden_flags)
            for item in sources_lessons:
                channels = channels.deduplicated_merge(item.envelope.channels)
                for ptr in item.envelope.sources:
                    all_sources[ptr.pointer_id] = ptr
                derived.update(item.envelope.derived_under)
                ancestry.update(item.envelope.ancestry_group_ids)
                forbidden.update(item.forbidden_edit_flags)

            applicability: dict[str, str] = {}
            for item in sources_lessons:
                for k, v in item.applicability:
                    applicability.setdefault(k, v)
            all_judge_only = all(item.judge_only for item in sources_lessons)
            caps = [item.confidence_cap for item in sources_lessons if item.confidence_cap is not None]
            merged_cap = min(caps) if caps else None

            merged_env = BitemporalEnvelope(
                id=merged_id,
                type="lesson_revision",
                scope=scope,
                status=RecordStatus.ADMITTED,
                record_time=record_time,
                valid_from_commit=first.envelope.valid_from_commit,
                valid_until_commit=None,
                sources=tuple(all_sources[k] for k in sorted(all_sources)),
                executor_epoch=executor_epoch,
                harness_schema=first.envelope.harness_schema,
                channels=channels,
                supersedes=",".join(sorted(unique_ids)),
                derived_under=tuple(sorted(derived)),
                ancestry_group_ids=tuple(sorted(ancestry)),
            )
            merged = LessonRevision(
                envelope=merged_env,
                cue=cue,
                procedure=procedure,
                domain=first.domain,
                task_type=first.task_type,
                confidence_cap=merged_cap,
                judge_only=all_judge_only,
                forbidden_edit_flags=tuple(sorted(forbidden)),
                applicability=tuple(sorted(applicability.items())),
            )
            return self.admit_lesson(
                merged, require_pointers=require_pointers, allow_duplicate_cue=True, enforce_p7=False
            )

    def archive_lesson(
        self,
        prior_id: str,
        archive_rev_id: str,
        *,
        record_time: float,
        valid_until_commit: str | None = None,
    ) -> str:
        with self._exclusive_lock():
            self._assert_no_active_task_p7("archive_lesson")
            prior = self._get_lesson_locked(prior_id)
            if prior is None:
                raise StoreIntegrityError(f"cannot archive unknown lesson {prior_id!r}")
            if prior.envelope.status == RecordStatus.ARCHIVED:
                raise StoreIntegrityError(f"lesson {prior_id!r} is already archived")
            active_ids = self._active_ids_in_scope_locked(prior.envelope.scope)
            if prior_id not in active_ids:
                raise StoreIntegrityError(
                    f"cannot archive superseded revision {prior_id!r}; archive active head instead (P3)"
                )
            if record_time < prior.envelope.record_time:
                raise StoreIntegrityError(
                    f"P11 violation: archive record_time {record_time} < prior {prior.envelope.record_time}"
                )
            env = prior.envelope
            archived_env = BitemporalEnvelope(
                id=archive_rev_id,
                type=env.type,
                scope=env.scope,
                status=RecordStatus.ARCHIVED,
                record_time=record_time,
                valid_from_commit=env.valid_from_commit,
                valid_until_commit=valid_until_commit or env.valid_until_commit,
                sources=env.sources,
                executor_epoch=env.executor_epoch,
                harness_schema=env.harness_schema,
                channels=env.channels,
                supersedes=prior_id,
                derived_under=env.derived_under,
                ancestry_group_ids=env.ancestry_group_ids,
            )
            archived = LessonRevision(
                envelope=archived_env,
                cue=prior.cue,
                procedure=prior.procedure,
                domain=prior.domain,
                task_type=prior.task_type,
                confidence_cap=prior.confidence_cap,
                judge_only=prior.judge_only,
                forbidden_edit_flags=prior.forbidden_edit_flags,
                is_task_fact=prior.is_task_fact,
                applicability=prior.applicability,
            )
            payload = {
                "kind": "lesson_revision",
                "scope": env.scope,
                "record_time": record_time,
                "lesson": archived.to_dict(),
            }
            return self._append_immutable_locked(archive_rev_id, payload)

    def record_channel_event(
        self,
        lesson_id: str,
        *,
        record_time: float,
        add_exposure: int = 0,
        add_application: int = 0,
        add_outcome_association: Sequence[str] = (),
        add_intervention_evidence: Sequence[str] = (),
        add_observed_harm: Sequence[str] = (),
        add_randomized_treatment_effect: Sequence[str] = (),
    ) -> str:
        """Append an updated revision incrementing/deduplicating the §2.3 evidence channels (§9.5).

        `add_randomized_treatment_effect` must only be fed by a declared randomized contrast
        (`experience_bank.record_randomized_contrast`), never by outcome associations.
        """
        with self._exclusive_lock():
            prior = self._get_lesson_locked(lesson_id)
            if prior is None:
                raise StoreIntegrityError(f"unknown lesson {lesson_id!r}")
            if prior.envelope.status == RecordStatus.ARCHIVED:
                raise StoreIntegrityError(f"cannot update channels on archived lesson {lesson_id!r}")
            delta = EvidenceChannels(
                exposure=add_exposure,
                application=add_application,
                outcome_association=tuple(add_outcome_association),
                intervention_evidence=tuple(add_intervention_evidence),
                observed_harm=tuple(add_observed_harm),
                randomized_treatment_effect=tuple(add_randomized_treatment_effect),
            )
            merged_ch = prior.envelope.channels.deduplicated_merge(delta)
            new_t = max(record_time, prior.envelope.record_time)
            # Tier A5: strip any previous `:ch:<hex>` suffix so channel folds never grow revision IDs unboundedly.
            base_lesson_id = re.sub(r":ch:[0-9a-f]{8,}$", "", lesson_id)
            rev_id = f"{base_lesson_id}:ch:{sha256_text(f'{lesson_id}:{new_t}:{merged_ch}')[:8]}"
            env = prior.envelope
            updated = LessonRevision(
                envelope=BitemporalEnvelope(
                    id=rev_id,
                    type=env.type,
                    scope=env.scope,
                    status=env.status,
                    record_time=new_t,
                    valid_from_commit=env.valid_from_commit,
                    valid_until_commit=env.valid_until_commit,
                    sources=env.sources,
                    executor_epoch=env.executor_epoch,
                    harness_schema=env.harness_schema,
                    channels=merged_ch,
                    supersedes=lesson_id,
                    derived_under=env.derived_under,
                    ancestry_group_ids=env.ancestry_group_ids,
                ),
                cue=prior.cue,
                procedure=prior.procedure,
                domain=prior.domain,
                task_type=prior.task_type,
                confidence_cap=prior.confidence_cap,
                judge_only=prior.judge_only,
                forbidden_edit_flags=prior.forbidden_edit_flags,
                is_task_fact=prior.is_task_fact,
                applicability=prior.applicability,
            )
            # Channel telemetry updates happen between tasks (or exposure logging); enforce_p7=False for pure exposure
            enforce = bool(
                add_application
                or add_outcome_association
                or add_intervention_evidence
                or add_observed_harm
                or add_randomized_treatment_effect
            )
            if enforce:
                self._assert_no_active_task_p7("record_channel_event")
            self.admit_lesson(updated, require_pointers=False, allow_duplicate_cue=True, enforce_p7=False)
            return rev_id  # the new head revision id (callers chain further channel events on it)

    def get_lesson(self, record_id: str) -> LessonRevision | None:
        with self._exclusive_lock():
            return self._get_lesson_locked(record_id)

    def lineage_index(self) -> dict[str, tuple[str, ...]]:
        """Map every lesson revision id to its sorted lineage roots (revisions with no `supersedes`).

        Channel folds, trims, updates and archive revisions have one parent, so they keep their
        root. A merge has several parents; its roots are the union of theirs. Values keyed by a
        lineage id (see `lineage_id`) therefore survive every revision kind.
        """
        with self._exclusive_lock():
            order: list[str] = []
            parents: dict[str, tuple[str, ...]] = {}
            for _eid, entry in self._iter_entries_locked():
                if entry.get("kind") != "lesson_revision":
                    continue
                env = entry["lesson"]["envelope"]
                sup = str(env.get("supersedes") or "")
                rid = str(env["id"])
                parents[rid] = tuple(s.strip() for s in sup.split(",") if s.strip())
                order.append(rid)
        # Append-only: a revision is always stored after every revision it supersedes.
        roots: dict[str, tuple[str, ...]] = {}
        for rid in order:
            ps = parents.get(rid, ())
            if not ps:
                roots[rid] = (rid,)
                continue
            acc: set[str] = set()
            for p in ps:
                acc.update(roots.get(p, (p,)))
            roots[rid] = tuple(sorted(acc))
        return roots

    def lineage_id(self, record_id: str, *, index: Mapping[str, tuple[str, ...]] | None = None) -> str:
        """Stable lineage id of a revision: its smallest root id (the id itself when unknown)."""
        idx = index if index is not None else self.lineage_index()
        roots = idx.get(record_id)
        return roots[0] if roots else record_id

    def _get_lesson_locked(self, record_id: str) -> LessonRevision | None:
        entry = self._read_entry_locked(record_id)
        if entry is None or entry.get("kind") != "lesson_revision":
            return None
        return LessonRevision.from_dict(entry["lesson"])

    def list_lessons(
        self,
        *,
        scope: str | None = None,
        as_of_time: float | None = None,
        snapshot: StoreSnapshot | None = None,
        include_archived: bool = False,
        active_only: bool = True,
    ) -> list[LessonRevision]:
        with self._exclusive_lock():
            return self._list_lessons_locked(
                scope=scope,
                as_of_time=as_of_time,
                snapshot=snapshot,
                include_archived=include_archived,
                active_only=active_only,
            )

    def _list_lessons_locked(
        self,
        *,
        scope: str | None = None,
        as_of_time: float | None = None,
        snapshot: StoreSnapshot | None = None,
        include_archived: bool = False,
        active_only: bool = True,
    ) -> list[LessonRevision]:
        allowed_ids = set(snapshot.entry_hashes) if snapshot is not None else None
        effective_as_of = as_of_time
        if snapshot is not None:
            effective_as_of = (
                min(effective_as_of, snapshot.as_of_time)
                if effective_as_of is not None
                else snapshot.as_of_time
            )

        revisions: list[LessonRevision] = []
        superseded_ids: set[str] = set()
        for entry_id, entry in self._iter_entries_locked():
            if allowed_ids is not None and entry_id not in allowed_ids:
                continue
            if entry.get("kind") != "lesson_revision":
                continue
            lesson = LessonRevision.from_dict(entry["lesson"])
            if scope is not None and lesson.envelope.scope != scope:
                continue
            if effective_as_of is not None and not (lesson.envelope.record_time < effective_as_of):
                continue
            revisions.append(lesson)
            if lesson.envelope.supersedes:
                for sid in lesson.envelope.supersedes.split(","):
                    if sid.strip():
                        superseded_ids.add(sid.strip())

        out: list[LessonRevision] = []
        for lesson in revisions:
            if active_only and lesson.envelope.id in superseded_ids:
                continue
            if not include_archived and lesson.envelope.status == RecordStatus.ARCHIVED:
                continue
            out.append(lesson)
        return out

    def retrieve(
        self,
        query: str,
        *,
        scope: str,
        as_of_time: float,
        snapshot: StoreSnapshot | None = None,
        domain: str | None = None,
        task_type: str | None = None,
        executor_epoch: str | None = None,
        top_k: int = 5,
        persist_snapshot: bool = False,
        metadata_terms: bool = False,
    ) -> RetrievalResult:
        """BM25 over each admitted lesson's cue and procedure. With `metadata_terms` the lesson's domain, task type
        and applicability values are scored too: a query built from structured task features (the improver
        library's) then reaches a lesson whose model-written text names none of them (found while preparing the
        improver live check, 2026-12-10: the live reflector's lesson was never retrieved by `"gson bugfix propose"`)."""
        with self._exclusive_lock():
            snap = snapshot or self._create_snapshot_locked(as_of_time=as_of_time, persist=persist_snapshot)
            lessons = self._list_lessons_locked(
                scope=scope,
                as_of_time=as_of_time,
                snapshot=snap,
                include_archived=False,
                active_only=True,
            )
        filtered = [
            item
            for item in lessons
            if item.envelope.status == RecordStatus.ADMITTED
            and (not scope.startswith("daily/") or item.applicability_dict().get("daily_status") == "active")
            and (domain is None or item.domain == domain)
            and (task_type is None or item.task_type == task_type)
        ]

        docs = [tokenize(f"{_metadata_text(item) if metadata_terms else ''} {item.cue} {item.procedure}") for item in filtered]
        q_terms = sorted(set(tokenize(query)))
        mean_len = (sum(len(d) for d in docs) / len(docs)) if docs else 0.0

        scored: list[RetrievalCandidate] = []
        for item, doc in zip(filtered, docs):
            score = 0.0
            if doc and mean_len > 0:
                for term in q_terms:
                    tf = doc.count(term)
                    if tf == 0:
                        continue
                    df = sum(1 for d in docs if term in d)
                    idf = math.log(1.0 + (len(docs) - df + 0.5) / (df + 0.5))
                    score += idf * tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * len(doc) / mean_len))
            scored.append(
                RetrievalCandidate(
                    record_id=item.envelope.id,
                    score=score,
                    cue=item.cue,
                    record_time=item.envelope.record_time,
                    executor_epoch=item.envelope.executor_epoch,
                    unvalidated_for_epoch=(
                        executor_epoch is not None and item.envelope.executor_epoch != executor_epoch
                    ),
                )
            )

        scored.sort(key=lambda c: (-c.score, c.record_id))
        ties: list[tuple[str, str]] = []
        for a, b in zip(scored, scored[1:]):
            if a.score > 0 and abs(a.score - b.score) < 1e-12:
                ties.append((a.record_id, b.record_id))

        positive = [c for c in scored if c.score > 0]
        selected = tuple(c.record_id for c in positive[:top_k])
        return RetrievalResult(
            query=query,
            scope=scope,
            as_of_time=as_of_time,
            snapshot_id=snap.snapshot_id,
            method="cue-procedure-bm25-k1=1.2-b=0.75-asof-v1",
            query_tokens=tuple(q_terms),
            candidates=tuple(scored),
            selected_ids=selected,
            no_match=(len(selected) == 0),
            ties=tuple(ties),
        )

    def create_snapshot(self, *, as_of_time: float, persist: bool = True) -> StoreSnapshot:
        with self._exclusive_lock():
            return self._create_snapshot_locked(as_of_time=as_of_time, persist=persist)

    def load_snapshot(self, snapshot_id: str) -> StoreSnapshot | None:
        p = self.root / "snapshots" / f"{snapshot_id.replace(':', '_')}.json"
        if not p.is_file():
            return None
        return StoreSnapshot.from_dict(self._read_json(p))

    def _create_snapshot_locked(self, *, as_of_time: float, persist: bool) -> StoreSnapshot:
        idx = self._read_index_locked()
        entry_hashes: dict[str, str] = {}
        for eid, digest in idx["entries"].items():
            entry = self._read_entry_locked(eid, expected_sha=digest)
            if entry is not None and float(entry.get("record_time", 0.0)) < as_of_time:
                entry_hashes[eid] = digest
        snap_body = {"as_of_time": as_of_time, "entry_hashes": dict(sorted(entry_hashes.items()))}
        snap_id = "snap:" + sha256_text(canonical_json(snap_body))[:16]
        snap = StoreSnapshot(snapshot_id=snap_id, as_of_time=as_of_time, entry_hashes=entry_hashes)
        if persist:
            self._write_json(self.root / "snapshots" / f"{snap_id.replace(':', '_')}.json", snap.to_dict())
        return snap

    def prepare_injection(
        self,
        selection: RetrievalResult,
        *,
        task_brief: str,
        out_path: Path,
        max_bytes: int = 8192,
    ) -> dict[str, Any]:
        sections: list[str] = [f"# Task\n\n{task_brief.strip()}\n"]
        injected_ids: list[str] = []
        if not selection.no_match:
            sections.append("# Retrieved Experience (Frozen Snapshot)\n")
            for rid in selection.selected_ids:
                lesson = self.get_lesson(rid)
                if lesson is None:
                    continue
                block = (
                    f"## {lesson.envelope.id} — {lesson.cue}\n"
                    f"- Epoch: `{lesson.envelope.executor_epoch}`\n"
                    f"- Procedure: {lesson.procedure}\n"
                )
                candidate = "\n".join(sections + [block])
                if len(candidate.encode("utf-8")) <= max_bytes:
                    sections.append(block)
                    injected_ids.append(rid)
        content = "\n".join(sections)
        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(content, encoding="utf-8")
        return {
            "path": str(out_path),
            "sha256": sha256_text(content),
            "bytes": len(content.encode("utf-8")),
            "snapshot_id": selection.snapshot_id,
            "injected_ids": injected_ids,
            "no_match": selection.no_match,
        }

    def verify_integrity(self) -> dict[str, Any]:
        with self._exclusive_lock():
            idx = self._read_index_locked(bypass_cache=True)
            entries_map = idx["entries"]
            checked = 0
            for eid, expected_sha in entries_map.items():
                entry_path = self._resolve_existing_entry_path(eid)
                if entry_path is None or not entry_path.is_file():
                    raise StoreIntegrityError(f"missing stored object for {eid!r}")
                raw = entry_path.read_bytes()
                actual_sha = hashlib.sha256(raw).hexdigest()
                if actual_sha != expected_sha:
                    raise StoreIntegrityError(
                        f"corrupted store object {eid!r}: expected {expected_sha}, got {actual_sha}"
                    )
                data = json.loads(raw.decode("utf-8"))
                if data.get("kind") == "lesson_revision":
                    lesson = LessonRevision.from_dict(data["lesson"])
                    ch = lesson.envelope.channels
                    for field_name, items in (
                        ("outcome_association", ch.outcome_association),
                        ("intervention_evidence", ch.intervention_evidence),
                        ("observed_harm", ch.observed_harm),
                    ):
                        if len(items) != len(set(items)):
                            raise StoreIntegrityError(
                                f"duplicate evidence IDs in {eid!r}.{field_name} (P3)"
                            )
                    if lesson.envelope.supersedes:
                        for sid in lesson.envelope.supersedes.split(","):
                            sid = sid.strip()
                            if sid and sid not in entries_map:
                                raise StoreIntegrityError(
                                    f"broken supersedes pointer {sid!r} on {eid!r} (P3)"
                                )
                checked += 1
            return {"ok": True, "entries_verified": checked}

    def _check_admission_rules_locked(self, lesson: LessonRevision, *, require_pointers: bool) -> None:
        env = lesson.envelope
        is_learner_scope = env.scope.startswith(LEARNER_SCOPE_PREFIXES)

        if lesson.is_task_fact and is_learner_scope:
            raise StoreIntegrityError(
                f"task-fact {env.id!r} cannot be admitted to cross-task scope {env.scope!r} (§9.4)"
            )
        if lesson.forbidden_edit_flags:
            raise StoreIntegrityError(
                f"lesson {env.id!r} carries forbidden-edit flags {lesson.forbidden_edit_flags!r} (§9.5)"
            )

        classes = set(env.evidence_classes())
        reg_pointers = self._read_json(self._pointers_path).get("pointers", {})

        if env.status == RecordStatus.ADMITTED:
            if not env.sources:
                raise StoreIntegrityError(f"admitted lesson {env.id!r} has no source pointers")
            for ptr in env.sources:
                registered = reg_pointers.get(ptr.pointer_id)
                if require_pointers and registered is None:
                    raise StoreIntegrityError(
                        f"unresolved pointer {ptr.pointer_id!r} on lesson {env.id!r} (P3)"
                    )
                if registered is not None:
                    reg_cls = EvidenceClass(registered["evidence_class"])
                    classes.add(reg_cls)
                    if reg_cls != ptr.evidence_class:
                        raise StoreIntegrityError(
                            f"P1 violation: pointer {ptr.pointer_id!r} registered as {reg_cls.value} "
                            f"but claimed as {ptr.evidence_class.value} on {env.id!r}"
                        )

        if is_learner_scope and (EvidenceClass.V in classes or EvidenceClass.F in classes):
            raise StoreIntegrityError(
                f"P1 violation: V/F evidence cannot enter learner scope {env.scope!r} ({env.id!r})"
            )
        if is_learner_scope:
            for gid in env.ancestry_group_ids:
                split = self._group_splits.get(gid)
                if split is None and self._strict_splits:
                    raise StoreIntegrityError(
                        f"P1 violation: unknown ancestry group {gid!r} rejected under strict_splits=True"
                    )
                if split in (SplitKind.HOLDOUT, SplitKind.VAULT, SplitKind.PROSPECTIVE):
                    raise StoreIntegrityError(
                        f"P1 violation: ancestry group {gid!r} ({split.value}) cannot enter learner scope"
                    )

        if env.status == RecordStatus.ADMITTED:
            has_grounded = bool(classes & {EvidenceClass.T0, EvidenceClass.D, EvidenceClass.H})
            # Daily A1 explicitly admits operator/model notes. They remain labelled T1 notes,
            # never relabelled as T0 checks or settled H outcomes. Stream admission is unchanged.
            daily_note = (env.scope.startswith("daily/") and lesson.applicability_dict().get("daily_status") == "active"
                          and lesson.applicability_dict().get("grounding") == "note"
                          and any(p.kind == "note" and p.evidence_class == EvidenceClass.T1 for p in env.sources))
            has_grounded = has_grounded or daily_note
            if not has_grounded:
                if not (lesson.judge_only and lesson.confidence_cap is not None):
                    raise StoreIntegrityError(
                        f"lesson {env.id!r} lacks T0/D/H support and is not capped judge-only (§9.5)"
                    )

        if env.scope.startswith("evoh/improve/") and env.sources:
            if all(ptr.kind == "exec_experience" for ptr in env.sources):
                raise StoreIntegrityError(
                    f"loop guard (§11.4): improver lesson {env.id!r} cannot rely solely on executor experience"
                )

    def _entry_path(self, record_id: str) -> Path:
        safe = re.sub(r"[^A-Za-z0-9._-]", "_", record_id)
        suffix = hashlib.sha256(record_id.encode("utf-8")).hexdigest()[:8]
        return self.root / "entries" / f"{safe}_{suffix}.json"

    def _legacy_entry_path(self, record_id: str) -> Path:
        safe = re.sub(r"[^A-Za-z0-9._-]", "_", record_id)
        return self.root / "entries" / f"{safe}.json"

    def _resolve_existing_entry_path(self, record_id: str) -> Path | None:
        primary = self._entry_path(record_id)
        if primary.is_file():
            return primary
        legacy = self._legacy_entry_path(record_id)
        if legacy.is_file():
            return legacy
        return None

    def _append_immutable_locked(self, record_id: str, payload: Mapping[str, Any]) -> str:
        if not record_id.strip():
            raise StoreIntegrityError("record_id must be non-empty")
        encoded = (canonical_json(payload) + "\n").encode("utf-8")
        digest = hashlib.sha256(encoded).hexdigest()
        idx = self._read_index_locked(bypass_cache=True)
        entry_path = self._entry_path(record_id)

        if record_id in idx["entries"]:
            existing_sha = idx["entries"][record_id]
            existing_path = self._resolve_existing_entry_path(record_id)
            if existing_sha != digest or (existing_path is not None and existing_path.read_bytes() != encoded):
                raise StoreIntegrityError(
                    f"duplicate ID {record_id!r} with mismatched bytes; store is strictly append-only (P3)"
                )
            return digest

        tmp = entry_path.with_name(f".{entry_path.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp")
        tmp.write_bytes(encoded)
        tmp.replace(entry_path)
        idx["entries"][record_id] = digest
        idx["order"].append(record_id)
        self._write_json(self._index_path, idx)
        self._index_cache = None
        self._entry_cache[(record_id, digest)] = json.loads(encoded.decode("utf-8"))
        return digest

    def _read_index_locked(self, *, bypass_cache: bool = False) -> dict[str, Any]:
        mtime = self._index_path.stat().st_mtime
        if not bypass_cache and self._index_cache is not None and self._index_cache[0] == mtime:
            return self._index_cache[1]
        data = self._read_json(self._index_path)
        self._index_cache = (mtime, data)
        return data

    def _read_entry_locked(self, record_id: str, *, expected_sha: str | None = None) -> dict[str, Any] | None:
        if expected_sha is None:
            idx = self._read_index_locked()
            expected_sha = idx["entries"].get(record_id)
            if expected_sha is None:
                return None
        cached = self._entry_cache.get((record_id, expected_sha))
        if cached is not None:
            return cached
        path = self._resolve_existing_entry_path(record_id)
        if path is None:
            raise StoreIntegrityError(f"missing stored object for {record_id!r} (P3)")
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != expected_sha:
            raise StoreIntegrityError(f"hash mismatch reading {record_id!r} (P3)")
        parsed = json.loads(raw.decode("utf-8"))
        self._entry_cache[(record_id, expected_sha)] = parsed
        return parsed

    def _iter_entries_locked(self):
        idx = self._read_index_locked()
        entries_map = idx["entries"]
        for eid in idx["order"]:
            expected_sha = entries_map.get(eid)
            entry = self._read_entry_locked(eid, expected_sha=expected_sha)
            if entry is not None:
                yield eid, entry

    @staticmethod
    def _read_json(path: Path) -> dict[str, Any]:
        return json.loads(path.read_text(encoding="utf-8"))

    @staticmethod
    def _write_json(path: Path, data: Mapping[str, Any]) -> None:
        tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp")
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        tmp.replace(path)

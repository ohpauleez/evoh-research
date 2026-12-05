"""Stage 4 B2 Managed Library, Model-Backed Reflector & Consolidator, 5 Staged Arms, and Leakage Audit (§9.4, §9.5, §8.8, §16.2).

Phase 3 hardening:
- Real model-backed reflector (`reflector_client` + `reflector_model`) and consolidator
  (`make_gateway_consolidator_fn`) via `GatewayClient.generate_exact`, with mechanical validation
  before any `KnowledgeStore` mutation (plus deterministic fallback for unit tests).
- All 5 evidence channels (`exposure`, `application`, `outcome_association`, `intervention_evidence`,
  `observed_harm`) update dynamically across retrievals and runs via `record_retrieval_exposures`
  and `record_run_evidence_channels`.
- P1 fixes: pointer evidence classes are looked up from `store.get_pointer()`, `d_class_passed=None`
  never credits positive `outcome_association`, and `merge` preserves candidate `ancestry_group_ids`
  and `forbidden_edit_flags`.
- P11 fix: `run_closed_loop_stream` advances a strictly monotonic `record_time` clock so shuffled
  within-block tasks never back-date updates across an as-of boundary.
- P9 fix: `run_fixed_bank_evaluation` uses `ExposureLedger.record_decision_batch` so multi-arm
  comparisons count as ONE decision exposure per HOLDOUT group (fixing the 4th-arm crash).
- Genuinely independent executable reference oracle `reference_rank_as_of` (shares zero code with
  `KnowledgeStore` or `ValueRankingPolicy`).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
import json
import math
from pathlib import Path
import random
import re
from typing import Any, Callable, Mapping, Sequence

from .assignment import ExposureLedger
from .config import ModelRef
from .gateway import GatewayClient
from . import harness_tree as HT
from .improver_adapter import ImproverProposer
from .records import (
    BitemporalEnvelope,
    ContrastReport,
    EvidenceChannels,
    EvidenceClass,
    EvidenceConsumer,
    InterventionRecord,
    LessonRevision,
    RecordStatus,
    SelectionRecord,
    SourcePointer,
    SplitKind,
    TaskFact,
    is_evidence_allowed,
    sha256_text,
    utc_now_iso,
)
from .store import KnowledgeStore, RetrievalCandidate, RetrievalResult, StoreIntegrityError, StoreSnapshot, tokenize
from .substrate_v2 import OpencodeV2Substrate, RunView


class LibraryArm(StrEnum):
    """Five staged B2 arms (§9.5) plus the MemRL two-phase sensitivity arm."""

    NO_LIBRARY = "no_library"
    WHOLE_COPY = "whole_copy"
    RETRIEVAL_ONLY = "retrieval_only"
    RETRIEVAL_CONSOLIDATION = "retrieval_consolidation"
    RETRIEVAL_CONSOLIDATION_VALUE = "retrieval_consolidation_value"
    MEMRL_TWO_PHASE = "memrl_two_phase"


@dataclass(frozen=True)
class ValueRankingPolicy:
    """Declared, frozen protocol rule combining the five separate evidence channels at query time (§9.5)."""

    policy_id: str = "evoh-b2-value-v1"
    w_bm25: float = 1.0
    w_application: float = 0.15
    w_outcome_assoc: float = 0.35
    w_intervention: float = 0.75
    w_harm_penalty: float = 1.25
    unvalidated_epoch_penalty: float = 0.20
    judge_only_cap: float = 0.60

    def policy_hash(self) -> str:
        return sha256_text(
            f"{self.policy_id}|{self.w_bm25}|{self.w_application}|{self.w_outcome_assoc}|"
            f"{self.w_intervention}|{self.w_harm_penalty}|{self.unvalidated_epoch_penalty}|{self.judge_only_cap}"
        )[:16]

    def channel_utility(self, lesson: LessonRevision, *, current_epoch: str | None = None) -> float:
        ch = lesson.envelope.channels
        util = (
            self.w_application * min(5, ch.application)
            + self.w_outcome_assoc * len(ch.outcome_association)
            + self.w_intervention * len(ch.intervention_evidence)
            - self.w_harm_penalty * len(ch.observed_harm)
        )
        if lesson.judge_only:
            cap = lesson.confidence_cap if lesson.confidence_cap is not None else self.judge_only_cap
            util = min(util, cap)
        if current_epoch is not None and lesson.envelope.executor_epoch != current_epoch:
            util -= self.unvalidated_epoch_penalty
        return round(util, 6)

    def combined_score(
        self,
        bm25_score: float,
        lesson: LessonRevision,
        *,
        current_epoch: str | None = None,
    ) -> float:
        if bm25_score <= 0.0:
            return 0.0
        util = self.channel_utility(lesson, current_epoch=current_epoch)
        return round(max(0.0, self.w_bm25 * bm25_score + util), 6)


def record_retrieval_exposures(
    store: KnowledgeStore,
    retrieval: RetrievalResult,
    *,
    record_time: float,
) -> list[str]:
    """Increment `exposure` channel on retrieved lessons (logs exposure only, never protects from archiving)."""
    created: list[str] = []
    for idx, rid in enumerate(retrieval.selected_ids):
        try:
            new_id = store.record_channel_event(rid, record_time=record_time + idx * 1e-4, add_exposure=1)
            created.append(new_id)
        except StoreIntegrityError:
            pass
    return created


def record_run_evidence_channels(
    store: KnowledgeStore,
    *,
    applied_lesson_ids: Sequence[str],
    run_id: str,
    passed: bool,
    record_time: float,
    intervention_id: str | None = None,
) -> list[str]:
    """Update `application`, `outcome_association`, `intervention_evidence`, and `observed_harm` between tasks (§9.5)."""
    created: list[str] = []
    for idx, rid in enumerate(applied_lesson_ids):
        try:
            new_id = store.record_channel_event(
                rid,
                record_time=record_time + idx * 1e-4,
                add_application=1,
                add_outcome_association=(run_id,) if passed else (),
                add_intervention_evidence=(intervention_id,) if intervention_id else (),
                add_observed_harm=(run_id,) if not passed else (),
            )
            created.append(new_id)
        except StoreIntegrityError:
            pass
    return created


def retrieve_for_arm(
    store: KnowledgeStore,
    *,
    arm: LibraryArm,
    query: str,
    scope: str,
    as_of_time: float,
    snapshot: StoreSnapshot | None = None,
    domain: str | None = None,
    task_type: str | None = None,
    executor_epoch: str | None = None,
    top_k: int = 5,
    memrl_shortlist_k: int = 15,
    ranking_policy: ValueRankingPolicy | None = None,
) -> RetrievalResult:
    """Retrieve lessons according to one of the §9.5 B2 arms against a frozen as-of snapshot."""
    snap = snapshot or store.create_snapshot(as_of_time=as_of_time, persist=False)
    policy = ranking_policy or ValueRankingPolicy()

    if arm == LibraryArm.NO_LIBRARY:
        return RetrievalResult(
            query=query,
            scope=scope,
            as_of_time=as_of_time,
            snapshot_id=snap.snapshot_id,
            method="no_library",
            query_tokens=tuple(sorted(set(tokenize(query)))),
            candidates=(),
            selected_ids=(),
            no_match=True,
            ties=(),
        )

    if arm == LibraryArm.WHOLE_COPY:
        active = store.list_lessons(
            scope=scope,
            as_of_time=as_of_time,
            snapshot=snap,
            include_archived=False,
            active_only=True,
        )
        admitted = [
            item
            for item in active
            if item.envelope.status == RecordStatus.ADMITTED
            and (domain is None or item.domain == domain)
            and (task_type is None or item.task_type == task_type)
        ]
        admitted.sort(key=lambda x: (x.envelope.record_time, x.envelope.id))
        cands = tuple(
            RetrievalCandidate(
                record_id=item.envelope.id,
                score=1.0,
                cue=item.cue,
                record_time=item.envelope.record_time,
                executor_epoch=item.envelope.executor_epoch,
                unvalidated_for_epoch=(
                    executor_epoch is not None and item.envelope.executor_epoch != executor_epoch
                ),
            )
            for item in admitted
        )
        return RetrievalResult(
            query=query,
            scope=scope,
            as_of_time=as_of_time,
            snapshot_id=snap.snapshot_id,
            method="whole_library_copy",
            query_tokens=tuple(sorted(set(tokenize(query)))),
            candidates=cands,
            selected_ids=tuple(c.record_id for c in cands),
            no_match=(len(cands) == 0),
            ties=(),
        )

    base_res = store.retrieve(
        query,
        scope=scope,
        as_of_time=as_of_time,
        snapshot=snap,
        domain=domain,
        task_type=task_type,
        executor_epoch=executor_epoch,
        top_k=memrl_shortlist_k if arm == LibraryArm.MEMRL_TWO_PHASE else max(top_k, 25),
    )

    if arm in (LibraryArm.RETRIEVAL_ONLY, LibraryArm.RETRIEVAL_CONSOLIDATION):
        selected = base_res.selected_ids[:top_k]
        return RetrievalResult(
            query=base_res.query,
            scope=base_res.scope,
            as_of_time=base_res.as_of_time,
            snapshot_id=base_res.snapshot_id,
            method=f"{arm.value}:bm25-asof-v1",
            query_tokens=base_res.query_tokens,
            candidates=base_res.candidates,
            selected_ids=selected,
            no_match=(len(selected) == 0),
            ties=base_res.ties,
        )

    if arm == LibraryArm.RETRIEVAL_CONSOLIDATION_VALUE:
        reranked: list[RetrievalCandidate] = []
        for cand in base_res.candidates:
            lesson = store.get_lesson(cand.record_id)
            if lesson is None:
                continue
            new_score = policy.combined_score(cand.score, lesson, current_epoch=executor_epoch)
            reranked.append(
                RetrievalCandidate(
                    record_id=cand.record_id,
                    score=new_score,
                    cue=cand.cue,
                    record_time=cand.record_time,
                    executor_epoch=cand.executor_epoch,
                    unvalidated_for_epoch=cand.unvalidated_for_epoch,
                )
            )
        reranked.sort(key=lambda c: (-c.score, c.record_id))
        positive = [c for c in reranked if c.score > 0.0]
        selected = tuple(c.record_id for c in positive[:top_k])
        ties = tuple(
            (a.record_id, b.record_id)
            for a, b in zip(reranked, reranked[1:])
            if a.score > 0.0 and abs(a.score - b.score) < 1e-12
        )
        return RetrievalResult(
            query=query,
            scope=scope,
            as_of_time=as_of_time,
            snapshot_id=snap.snapshot_id,
            method=f"retrieval_consolidation_value:{policy.policy_id}",
            query_tokens=base_res.query_tokens,
            candidates=tuple(reranked),
            selected_ids=selected,
            no_match=(len(selected) == 0),
            ties=ties,
        )

    if arm == LibraryArm.MEMRL_TWO_PHASE:
        shortlist = [c for c in base_res.candidates if c.record_id in set(base_res.selected_ids)]
        phase2: list[tuple[float, float, RetrievalCandidate]] = []
        for cand in shortlist:
            lesson = store.get_lesson(cand.record_id)
            if lesson is None:
                continue
            util = policy.channel_utility(lesson, current_epoch=executor_epoch)
            phase2.append((util, cand.score, cand))
        phase2.sort(key=lambda t: (-t[0], -t[1], t[2].record_id))
        ordered_cands = tuple(
            RetrievalCandidate(
                record_id=c.record_id,
                score=round(util, 6),
                cue=c.cue,
                record_time=c.record_time,
                executor_epoch=c.executor_epoch,
                unvalidated_for_epoch=c.unvalidated_for_epoch,
            )
            for util, _bm25, c in phase2
        )
        selected = tuple(c.record_id for c in ordered_cands[:top_k])
        return RetrievalResult(
            query=query,
            scope=scope,
            as_of_time=as_of_time,
            snapshot_id=snap.snapshot_id,
            method=f"memrl_two_phase:{policy.policy_id}",
            query_tokens=base_res.query_tokens,
            candidates=ordered_cands,
            selected_ids=selected,
            no_match=(len(selected) == 0),
            ties=(),
        )

    raise ValueError(f"unsupported library arm: {arm}")


_REF_STOP = frozenset(
    "a an and are as at be been both by can could do does for from has have in into is it "
    "its may no of on or our should some than that the their these this those to was were when "
    "which with without would your reproduce restore preserve preserving symptoms unexpectedly ordinary".split()
)


def reference_rank_as_of(
    revisions: Sequence[LessonRevision],
    *,
    scope: str,
    as_of_time: float,
    query: str,
    policy: ValueRankingPolicy,
    executor_epoch: str | None = None,
    top_k: int = 5,
) -> tuple[str, ...]:
    """Genuinely independent executable reference oracle for B2 as-of resolution + value ranking (LFM).

    Does NOT call production `tokenize()` or `ValueRankingPolicy.combined_score()`.
    """
    def _ref_toks(s: str) -> list[str]:
        return [w for w in re.findall(r"[a-z0-9_]+", s.lower()) if w not in _REF_STOP]

    visible = [r for r in revisions if r.envelope.scope == scope and r.envelope.record_time < as_of_time]
    superseded: set[str] = set()
    for r in visible:
        if r.envelope.supersedes:
            for s in r.envelope.supersedes.split(","):
                if s.strip():
                    superseded.add(s.strip())
    active = [r for r in visible if r.envelope.id not in superseded and r.envelope.status == RecordStatus.ADMITTED]
    if not active:
        return ()

    docs = [_ref_toks(f"{r.cue} {r.procedure}") for r in active]
    q_terms = sorted(set(_ref_toks(query)))
    avgdl = sum(len(d) for d in docs) / len(docs)
    n_docs = len(docs)

    ranked: list[tuple[float, str]] = []
    for rev, doc in zip(active, docs):
        bm25 = 0.0
        if doc and avgdl > 0:
            for t in q_terms:
                tf = doc.count(t)
                if tf <= 0:
                    continue
                df = sum(1 for d in docs if t in d)
                idf = math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))
                bm25 += idf * (tf * 2.2) / (tf + 1.2 * (0.25 + 0.75 * (len(doc) / avgdl)))
        if bm25 <= 0.0:
            continue
        ch = rev.envelope.channels
        util = (
            policy.w_application * min(5, ch.application)
            + policy.w_outcome_assoc * len(ch.outcome_association)
            + policy.w_intervention * len(ch.intervention_evidence)
            - policy.w_harm_penalty * len(ch.observed_harm)
        )
        if rev.judge_only:
            cap = rev.confidence_cap if rev.confidence_cap is not None else policy.judge_only_cap
            util = min(util, cap)
        if executor_epoch is not None and rev.envelope.executor_epoch != executor_epoch:
            util -= policy.unvalidated_epoch_penalty
        score = round(max(0.0, policy.w_bm25 * bm25 + round(util, 6)), 6)
        if score > 0.0:
            ranked.append((score, rev.envelope.id))
    ranked.sort(key=lambda pair: (-pair[0], pair[1]))
    return tuple(rid for _s, rid in ranked[:top_k])


@dataclass(frozen=True)
class LessonCandidate:
    candidate_id: str
    task_id: str
    group_id: str
    scope: str
    cue: str
    procedure: str
    domain: str
    task_type: str
    sources: tuple[SourcePointer, ...]
    executor_epoch: str
    valid_from_commit: str | None
    related_lesson_ids: tuple[str, ...] = ()
    suggested_op: str = "add"
    is_task_fact: bool = False
    forbidden_edit_flags: tuple[str, ...] = ()
    judge_only: bool = False
    confidence_cap: float | None = None
    channels: EvidenceChannels = field(default_factory=EvidenceChannels)
    derived_under: tuple[str, ...] = ()


@dataclass(frozen=True)
class ReflectionOutput:
    task_id: str
    candidates: tuple[LessonCandidate, ...]
    task_facts: tuple[TaskFact, ...]
    related_lessons_shown: tuple[str, ...]


def _parse_json_obj(text: str) -> dict[str, Any] | None:
    text = text.strip()
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    blob = m.group(1) if m else text
    try:
        parsed = json.loads(blob)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        s, e = blob.find("{"), blob.rfind("}")
        if s != -1 and e > s:
            try:
                parsed = json.loads(blob[s : e + 1])
                return parsed if isinstance(parsed, dict) else None
            except json.JSONDecodeError:
                return None
        return None


def reflect_on_task(
    *,
    task_id: str,
    group_id: str,
    split: SplitKind,
    domain: str,
    task_type: str,
    scope: str,
    report: ContrastReport,
    selection: SelectionRecord,
    interventions: Sequence[InterventionRecord],
    task_facts: Sequence[TaskFact],
    store: KnowledgeStore,
    snapshot: StoreSnapshot,
    executor_epoch: str,
    valid_from_commit: str | None,
    d_class_passed: bool | None = None,
    d_class_pointer_id: str | None = None,
    derived_under: Sequence[str] = (),
    forbidden_edit_flags: Sequence[str] = (),
    reflector_client: GatewayClient | None = None,
    reflector_model: ModelRef | None = None,
    replayed: bool = False,
) -> ReflectionOutput:
    """Reflect on a completed task with retrieved related lessons, optional model synthesis, and DEV-only D-class P1 check."""
    if d_class_passed is not None:
        if split != SplitKind.DEV:
            raise StoreIntegrityError(
                f"P1 violation: reflector cannot consume D/V/F reference outcome for split={split.value}"
            )
        if not is_evidence_allowed(EvidenceConsumer.REFLECTOR_DEV, [EvidenceClass.D]):
            raise StoreIntegrityError("P1 violation: reflector disallowed for D")

    query_text = " ".join([domain, task_type] + [i.component for i in interventions] + list(report.shared_failures))
    related = store.retrieve(
        query_text,
        scope=scope,
        as_of_time=snapshot.as_of_time,
        snapshot=snapshot,
        domain=domain,
        executor_epoch=executor_epoch,
        top_k=5,
    )
    related_ids = related.selected_ids
    related_lessons = [l for rid in related_ids if (l := store.get_lesson(rid)) is not None]

    row_by_edit = {r.edit_id: r for r in report.edit_rows}
    candidates: list[LessonCandidate] = []

    for itv in interventions:
        if itv.kind == "task-fact":
            continue
        row = row_by_edit.get(itv.intervention_id)
        if row is not None and row.label == "hurt":
            continue

        # Look up actual registered evidence_class in `store` (never blindly stamp T0!)
        ptrs: list[SourcePointer] = []
        raw_ptr_ids = list(row.supporting_pointers if row else ()) + list(itv.cited_pointers)
        for p in raw_ptr_ids:
            reg = store.get_pointer(p)
            ev_cls = EvidenceClass(reg["evidence_class"]) if reg else EvidenceClass.T0
            kind = str(reg["kind"]) if reg else ("signal" if p.startswith("sig:") else ("event" if p.startswith("ev:") else "run"))
            ptrs.append(SourcePointer(pointer_id=p, kind=kind, evidence_class=ev_cls))
        if d_class_passed is not None and d_class_pointer_id:
            ptrs.append(SourcePointer(pointer_id=d_class_pointer_id, kind="signal", evidence_class=EvidenceClass.D))
        dedup_ptrs = tuple({p.pointer_id: p for p in ptrs}.values())

        cue = f"{domain} {task_type}: refine {itv.component}"
        procedure = (
            f"Apply {itv.editor} procedure on `{itv.component}`: "
            f"{(row.mechanism_hypothesis if row else itv.diff_text[:180])}"
        )
        suggested_op = "add"

        # Model-backed reflection synthesis when `reflector_client` is provided (§9.4)
        if reflector_client is not None and reflector_model is not None:
            rel_txt = "\n".join(f"- {l.envelope.id}: cue={l.cue!r} | proc={l.procedure[:120]!r}" for l in related_lessons)
            prompt = (
                f"TASK={task_id} DOMAIN={domain} EDIT={itv.component}\n"
                f"DIFF={itv.diff_text[:500]}\n"
                f"REPORT_ROW={row}\n"
                f"RELATED_ACTIVE_LESSONS:\n{rel_txt or '(none)'}\n"
                'Return JSON: {"cue": str, "procedure": str, "suggested_op": "add|update|merge|skip"}'
            )
            gen = reflector_client.generate_exact(
                role="reflector",
                model=reflector_model,
                system=["You are the EvoH B2 reflector. Synthesize a concise reusable procedure, never task facts."],
                messages=[{"role": "user", "text": prompt}],
                task_id=task_id,
                purpose=f"reflect:{itv.intervention_id}",
                replayed=replayed,
            )
            parsed = _parse_json_obj(gen.text)
            if parsed:
                cue = str(parsed.get("cue") or cue)
                procedure = str(parsed.get("procedure") or procedure)
                if parsed.get("suggested_op") in ("add", "update", "merge", "skip"):
                    suggested_op = str(parsed["suggested_op"])

        cue_tokens = set(tokenize(cue))
        overlapping = [
            l.envelope.id
            for l in related_lessons
            if cue_tokens and len(cue_tokens & set(tokenize(l.cue))) / max(1, len(cue_tokens)) >= 0.5
        ]
        if suggested_op == "add":
            suggested_op = "update" if len(overlapping) == 1 else ("merge" if len(overlapping) >= 2 else "add")

        # Only credit positive `outcome_association` when D-class actually passed (never on None!)
        assoc_ids = (f"{task_id}:{selection.chosen_run_id}",) if d_class_passed is True else ()
        harm_ids = (f"{task_id}:{selection.chosen_run_id}",) if d_class_passed is False else ()
        has_grounded = any(p.evidence_class in (EvidenceClass.T0, EvidenceClass.D, EvidenceClass.H) for p in dedup_ptrs)
        judge_only = not has_grounded
        ch = EvidenceChannels(
            exposure=0,
            application=1 if (row and "observed in " in row.observed_fact.lower()) else 0,
            outcome_association=assoc_ids,
            intervention_evidence=(),
            observed_harm=harm_ids,
        )
        cid = "cand:" + sha256_text(f"{task_id}:{itv.intervention_id}:{cue}")[:12]
        candidates.append(
            LessonCandidate(
                candidate_id=cid,
                task_id=task_id,
                group_id=group_id,
                scope=scope,
                cue=cue,
                procedure=procedure,
                domain=domain,
                task_type=task_type,
                sources=dedup_ptrs,
                executor_epoch=executor_epoch,
                valid_from_commit=valid_from_commit,
                related_lesson_ids=tuple(overlapping or related_ids[:2]),
                suggested_op=suggested_op,
                is_task_fact=False,
                forbidden_edit_flags=tuple(forbidden_edit_flags),
                judge_only=judge_only,
                confidence_cap=0.6 if judge_only else None,
                channels=ch,
                derived_under=tuple(derived_under),
            )
        )

    return ReflectionOutput(
        task_id=task_id,
        candidates=tuple(candidates),
        task_facts=tuple(task_facts),
        related_lessons_shown=related_ids,
    )


@dataclass(frozen=True)
class ConsolidationOp:
    op: str  # "add" | "update" | "merge" | "archive" | "skip"
    candidate_id: str | None = None
    target_ids: tuple[str, ...] = ()
    cue: str = ""
    procedure: str = ""
    valid_until_commit: str | None = None
    reason: str = ""


@dataclass(frozen=True)
class ConsolidationResult:
    op: str
    applied: bool
    created_revision_id: str | None
    reason: str


ConsolidatorProposalFn = Callable[[LessonCandidate, Sequence[LessonRevision]], ConsolidationOp]


def make_gateway_consolidator_fn(
    *,
    client: GatewayClient,
    model: ModelRef,
    replayed: bool = False,
) -> ConsolidatorProposalFn:
    """Create a real model-backed B2 consolidator proposal function routed via `GatewayClient.generate_exact` (§9.5)."""

    def _propose(candidate: LessonCandidate, active_lessons: Sequence[LessonRevision]) -> ConsolidationOp:
        active_summary = "\n".join(
            f"- id={l.envelope.id} cue={l.cue!r} proc={l.procedure[:140]!r}"
            for l in active_lessons[:12]
        )
        prompt = (
            f"CANDIDATE: id={candidate.candidate_id} cue={candidate.cue!r} proc={candidate.procedure!r}\n"
            f"ACTIVE LESSONS IN SCOPE `{candidate.scope}`:\n{active_summary or '(empty)'}\n"
            'Choose ONE operation (`add`, `update`, `merge`, `archive`, `skip`) and return JSON:\n'
            '{"op": "add|update|merge|archive|skip", "target_ids": [str], "cue": str, "procedure": str, "reason": str}'
        )
        reply = client.generate_exact(
            role="consolidator",
            model=model,
            system=[
                "You are the EvoH B2 library consolidator. Deduplicate overlapping lessons via update/merge; "
                "never lose evidence; return strictly valid JSON."
            ],
            messages=[{"role": "user", "text": prompt}],
            task_id=candidate.task_id,
            purpose=f"consolidate:{candidate.candidate_id}",
            replayed=replayed,
        )
        parsed = _parse_json_obj(reply.text)
        if not parsed or parsed.get("op") not in ("add", "update", "merge", "archive", "skip"):
            return _default_rule_consolidator(candidate, active_lessons)
        return ConsolidationOp(
            op=str(parsed["op"]),
            candidate_id=candidate.candidate_id,
            target_ids=tuple(str(x) for x in parsed.get("target_ids", ())),
            cue=str(parsed.get("cue") or candidate.cue),
            procedure=str(parsed.get("procedure") or candidate.procedure),
            reason=str(parsed.get("reason") or "consolidator model decision"),
        )

    return _propose


def _default_rule_consolidator(
    candidate: LessonCandidate,
    active_lessons: Sequence[LessonRevision],
) -> ConsolidationOp:
    cand_norm = " ".join(tokenize(candidate.cue))
    exact_matches = [l for l in active_lessons if " ".join(tokenize(l.cue)) == cand_norm]
    if exact_matches:
        return ConsolidationOp(
            op="update",
            candidate_id=candidate.candidate_id,
            target_ids=(exact_matches[0].envelope.id,),
            cue=candidate.cue,
            procedure=candidate.procedure,
            reason="matching active cue -> append-only update",
        )
    cand_toks = set(tokenize(candidate.cue))
    near_matches = [
        l
        for l in active_lessons
        if cand_toks
        and len(cand_toks & set(tokenize(l.cue))) / max(1, len(cand_toks | set(tokenize(l.cue)))) >= 0.6
    ]
    if len(near_matches) >= 2:
        return ConsolidationOp(
            op="merge",
            candidate_id=candidate.candidate_id,
            target_ids=tuple(l.envelope.id for l in near_matches[:2]),
            cue=candidate.cue,
            procedure=candidate.procedure,
            reason="two overlapping active lessons -> deduplicated merge",
        )
    if len(near_matches) == 1:
        return ConsolidationOp(
            op="update",
            candidate_id=candidate.candidate_id,
            target_ids=(near_matches[0].envelope.id,),
            cue=candidate.cue,
            procedure=f"{near_matches[0].procedure} | Refined: {candidate.procedure}",
            reason="overlapping active lesson -> update revision",
        )
    return ConsolidationOp(
        op="add",
        candidate_id=candidate.candidate_id,
        cue=candidate.cue,
        procedure=candidate.procedure,
        reason="novel cue -> admit new lesson",
    )


class LibraryConsolidator:
    """Between-task B2 consolidator enforcing P1, P3, P7 (also synced to `KnowledgeStore`), and §9.5 gates."""

    def __init__(
        self,
        store: KnowledgeStore,
        *,
        proposal_fn: ConsolidatorProposalFn | None = None,
        require_pointers: bool = True,
    ) -> None:
        self.store = store
        self._proposal_fn = proposal_fn or _default_rule_consolidator
        self._require_pointers = require_pointers
        self._active_tasks: set[str] = set()
        self.timescale_events: list[dict[str, Any]] = []
        self.stats: dict[str, int] = {
            "proposed": 0,
            "add": 0,
            "update": 0,
            "merge": 0,
            "archive": 0,
            "skip": 0,
            "rejected": 0,
        }

    def mark_task_start(self, task_id: str) -> None:
        self._active_tasks.add(task_id)
        self.store.begin_task(task_id)
        self.timescale_events.append({"type": "task_start", "task_id": task_id})

    def mark_task_end(self, task_id: str) -> None:
        self._active_tasks.discard(task_id)
        self.store.end_task(task_id)
        self.timescale_events.append({"type": "task_end", "task_id": task_id})

    def _assert_between_tasks(self) -> None:
        active = self._active_tasks | set(self.store.active_tasks())
        if active:
            raise StoreIntegrityError(
                f"P7 violation: consolidation attempted while task(s) {sorted(active)} are active"
            )

    def consolidate_candidate(
        self,
        candidate: LessonCandidate,
        *,
        record_time: float,
        harness_schema: str = "opencode-v2-c1-c7",
        current_commit: str | None = None,
    ) -> ConsolidationResult:
        self._assert_between_tasks()
        self.timescale_events.append({"type": "consolidation", "task_id": candidate.task_id})
        self.stats["proposed"] += 1

        if candidate.is_task_fact:
            self.stats["rejected"] += 1
            return ConsolidationResult("skip", False, None, "rejected: task-fact cannot enter cross-task library")
        if candidate.forbidden_edit_flags:
            self.stats["rejected"] += 1
            return ConsolidationResult(
                "skip", False, None, f"rejected: forbidden edit flags {candidate.forbidden_edit_flags}"
            )

        active = self.store.list_lessons(scope=candidate.scope, include_archived=False, active_only=True)
        op = self._proposal_fn(candidate, active)
        return self.apply_op(
            op,
            candidate=candidate,
            record_time=record_time,
            harness_schema=harness_schema,
            current_commit=current_commit,
        )

    def archive_stale_lesson(
        self,
        lesson_id: str,
        *,
        record_time: float,
        valid_until_commit: str,
        reason: str = "superseded by newer API/commit",
    ) -> ConsolidationResult:
        self._assert_between_tasks()
        self.timescale_events.append({"type": "consolidation", "task_id": f"archive:{lesson_id}"})
        self.stats["proposed"] += 1
        op = ConsolidationOp(
            op="archive",
            target_ids=(lesson_id,),
            valid_until_commit=valid_until_commit,
            reason=reason,
        )
        return self.apply_op(op, candidate=None, record_time=record_time)

    def apply_op(
        self,
        op: ConsolidationOp,
        *,
        candidate: LessonCandidate | None,
        record_time: float,
        harness_schema: str = "opencode-v2-c1-c7",
        current_commit: str | None = None,
    ) -> ConsolidationResult:
        self._assert_between_tasks()
        if op.op not in ("add", "update", "merge", "archive", "skip"):
            self.stats["rejected"] += 1
            return ConsolidationResult(op.op, False, None, f"unknown consolidation op {op.op!r}")

        if op.op == "skip":
            self.stats["skip"] += 1
            return ConsolidationResult("skip", True, None, op.reason or "skipped")

        if op.op == "archive":
            if len(op.target_ids) != 1:
                self.stats["rejected"] += 1
                return ConsolidationResult("archive", False, None, "archive requires exactly one target_id")
            prior_id = op.target_ids[0]
            arch_id = f"{prior_id}:arch:{sha256_text(f'{prior_id}:{record_time}:{op.valid_until_commit}')[:8]}"
            try:
                self.store.archive_lesson(
                    prior_id,
                    arch_id,
                    record_time=record_time,
                    valid_until_commit=op.valid_until_commit or current_commit,
                )
                self.stats["archive"] += 1
                return ConsolidationResult("archive", True, arch_id, op.reason or "archived")
            except StoreIntegrityError as exc:
                self.stats["rejected"] += 1
                return ConsolidationResult("archive", False, None, str(exc))

        if candidate is None:
            self.stats["rejected"] += 1
            return ConsolidationResult(op.op, False, None, f"op {op.op} requires a LessonCandidate")

        if op.op == "add":
            rev_id = f"les:{sha256_text(f'{candidate.scope}:{candidate.cue}:{record_time}')[:12]}"
            lesson = LessonRevision(
                envelope=BitemporalEnvelope(
                    id=rev_id,
                    type="lesson_revision",
                    scope=candidate.scope,
                    status=RecordStatus.ADMITTED,
                    record_time=record_time,
                    valid_from_commit=candidate.valid_from_commit,
                    valid_until_commit=None,
                    sources=candidate.sources,
                    executor_epoch=candidate.executor_epoch,
                    harness_schema=harness_schema,
                    channels=candidate.channels,
                    supersedes=None,
                    derived_under=candidate.derived_under,
                    ancestry_group_ids=(candidate.group_id,),
                ),
                cue=op.cue or candidate.cue,
                procedure=op.procedure or candidate.procedure,
                domain=candidate.domain,
                task_type=candidate.task_type,
                confidence_cap=candidate.confidence_cap,
                judge_only=candidate.judge_only,
                forbidden_edit_flags=candidate.forbidden_edit_flags,
                is_task_fact=candidate.is_task_fact,
            )
            try:
                self.store.admit_lesson(lesson, require_pointers=self._require_pointers)
                self.stats["add"] += 1
                return ConsolidationResult("add", True, rev_id, op.reason or "admitted")
            except StoreIntegrityError as exc:
                self.stats["rejected"] += 1
                return ConsolidationResult("add", False, None, str(exc))

        if op.op == "update":
            if len(op.target_ids) != 1:
                self.stats["rejected"] += 1
                return ConsolidationResult("update", False, None, "update requires exactly one target_id")
            prior_id = op.target_ids[0]
            prior = self.store.get_lesson(prior_id)
            if prior is None:
                self.stats["rejected"] += 1
                return ConsolidationResult("update", False, None, f"unknown prior lesson {prior_id!r}")
            merged_channels = prior.envelope.channels.deduplicated_merge(candidate.channels)
            all_sources = {s.pointer_id: s for s in prior.envelope.sources}
            for s in candidate.sources:
                all_sources[s.pointer_id] = s
            rev_id = f"les:{sha256_text(f'upd:{prior_id}:{candidate.candidate_id}:{record_time}')[:12]}"
            updated = LessonRevision(
                envelope=BitemporalEnvelope(
                    id=rev_id,
                    type="lesson_revision",
                    scope=prior.envelope.scope,
                    status=RecordStatus.ADMITTED,
                    record_time=record_time,
                    valid_from_commit=candidate.valid_from_commit or prior.envelope.valid_from_commit,
                    valid_until_commit=None,
                    sources=tuple(all_sources[k] for k in sorted(all_sources)),
                    executor_epoch=candidate.executor_epoch,
                    harness_schema=harness_schema,
                    channels=merged_channels,
                    supersedes=prior_id,
                    derived_under=tuple(sorted(set(prior.envelope.derived_under) | set(candidate.derived_under))),
                    ancestry_group_ids=tuple(
                        sorted(set(prior.envelope.ancestry_group_ids) | {candidate.group_id})
                    ),
                ),
                cue=op.cue or prior.cue,
                procedure=op.procedure or candidate.procedure,
                domain=prior.domain,
                task_type=prior.task_type,
                confidence_cap=candidate.confidence_cap,
                judge_only=candidate.judge_only and prior.judge_only,
                forbidden_edit_flags=candidate.forbidden_edit_flags,
                is_task_fact=candidate.is_task_fact,
            )
            try:
                self.store.update_lesson(prior_id, updated, require_pointers=self._require_pointers)
                self.stats["update"] += 1
                return ConsolidationResult("update", True, rev_id, op.reason or "updated")
            except StoreIntegrityError as exc:
                self.stats["rejected"] += 1
                return ConsolidationResult("update", False, None, str(exc))

        if op.op == "merge":
            if len(op.target_ids) < 2:
                self.stats["rejected"] += 1
                return ConsolidationResult("merge", False, None, "merge requires at least two target_ids")
            merged_id = f"les:mrg:{sha256_text(f'{sorted(op.target_ids)}:{record_time}')[:10]}"
            try:
                # Forward candidate ancestry and forbidden flags so P1/§9.5 cannot be bypassed via merge!
                self.store.merge_lessons(
                    op.target_ids,
                    merged_id,
                    cue=op.cue or candidate.cue,
                    procedure=op.procedure or candidate.procedure,
                    record_time=record_time,
                    executor_epoch=candidate.executor_epoch,
                    extra_ancestry_group_ids=(candidate.group_id,),
                    extra_forbidden_flags=candidate.forbidden_edit_flags,
                    require_pointers=self._require_pointers,
                )
                self.stats["merge"] += 1
                return ConsolidationResult("merge", True, merged_id, op.reason or "merged")
            except StoreIntegrityError as exc:
                self.stats["rejected"] += 1
                return ConsolidationResult("merge", False, None, str(exc))

        self.stats["rejected"] += 1
        return ConsolidationResult(op.op, False, None, "unhandled op")

    def summary_metrics(self, *, scope: str) -> dict[str, Any]:
        active = self.store.list_lessons(scope=scope, include_archived=False, active_only=True)
        all_revs = self.store.list_lessons(scope=scope, include_archived=True, active_only=False)
        proposed = max(1, self.stats["proposed"])
        return {
            **self.stats,
            "active_library_size": len(active),
            "total_revisions": len(all_revs),
            "merge_rate": round(self.stats["merge"] / proposed, 4),
            "archive_rate": round(self.stats["archive"] / proposed, 4),
        }


@dataclass(frozen=True)
class SameFactsRetryOutcome:
    task_id: str
    facts_distilled: int
    distilled_summary: str
    rollout: RunView


def run_same_facts_retry(
    *,
    task_id: str,
    task_brief: str,
    base_tree: HT.Tree,
    task_facts: Sequence[TaskFact],
    substrate: OpencodeV2Substrate,
    proposer: ImproverProposer,
    work_dir: Path,
    expected_source_fingerprint: str | None = None,
) -> SameFactsRetryOutcome:
    """Same-facts retry comparator (§9.4, §16.2) verifying task-fact source fingerprints."""
    valid_facts = [
        f
        for f in task_facts
        if expected_source_fingerprint is None or f.source_fingerprint == expected_source_fingerprint
    ]
    facts_block = "\n".join(
        f"- [{f.fact_id}] {f.fact_text} (ptrs={list(f.evidence_pointers)})" for f in valid_facts
    )
    prompt = (
        "Distill the verified workspace facts below into a concise factual appendix for a single retry.\n"
        "Do NOT add new workflows, skills, scripts, or general procedures—facts only.\n\n"
        f"# TASK\n{task_brief.strip()}\n\n"
        f"# DISCOVERED TASK FACTS\n{facts_block or '(none)'}\n"
    )
    reply = proposer.call(
        prompt,
        None,
        f"same_facts_distill.{task_id}",
        role="reflector",
        harvest=None,
        task_id=task_id,
    )
    distilled = reply.text.strip() or facts_block

    tree_with_facts = dict(base_tree)
    existing_mem = tree_with_facts.get("LongTermMEMORY.md", "").strip()
    fact_appendix = f"\n\n# Verified Task Facts (Retry Only)\n{distilled}\n"
    tree_with_facts["LongTermMEMORY.md"] = (existing_mem + fact_appendix).strip() + "\n"

    inst = substrate.materialise(tree_with_facts, label=f"samefacts-{task_id}")
    rv = substrate.execute(
        task_id,
        inst,
        [f"{task_id}-samefacts"],
        runs_root=Path(work_dir) / "same_facts_runs",
    )[0]
    return SameFactsRetryOutcome(
        task_id=task_id,
        facts_distilled=len(valid_facts),
        distilled_summary=distilled,
        rollout=rv,
    )


@dataclass(frozen=True)
class StreamTaskSpec:
    task_id: str
    group_id: str
    block_id: str
    split: SplitKind
    task_time: float
    query: str
    domain: str
    task_type: str
    candidates: tuple[LessonCandidate, ...] = ()
    fix_identifiers: tuple[str, ...] = ()


@dataclass(frozen=True)
class LearningCurvePoint:
    block_id: str
    task_id: str
    library_size: int
    retrieved_ids: tuple[str, ...]
    no_match: bool
    quality_score: float
    harmful_reuse: bool
    purchased_t1_signal: bool


def run_closed_loop_stream(
    *,
    arm: LibraryArm,
    store: KnowledgeStore,
    consolidator: LibraryConsolidator,
    tasks: Sequence[StreamTaskSpec],
    scope: str,
    executor_epoch: str,
    evaluate_task_fn: Callable[[StreamTaskSpec, RetrievalResult], tuple[float, bool]],
    replicate_seed: int = 42,
    t1_purchase_prob: float = 0.5,
    ranking_policy: ValueRankingPolicy | None = None,
    exposure_ledger: ExposureLedger | None = None,
) -> dict[str, Any]:
    """Stage 4b closed-loop stream: chronological blocks, shuffled within-block order, monotonic clock (P7/P11)."""
    rng = random.Random(replicate_seed)
    block_order: list[str] = []
    by_block: dict[str, list[StreamTaskSpec]] = {}
    for t in sorted(tasks, key=lambda x: (x.block_id, x.task_time, x.task_id)):
        if t.block_id not in by_block:
            block_order.append(t.block_id)
            by_block[t.block_id] = []
        by_block[t.block_id].append(t)

    curve: list[LearningCurvePoint] = []
    block_snapshots: dict[str, StoreSnapshot] = {}
    monotonic_clock = 0.0

    for block_id in block_order:
        block_tasks = list(by_block[block_id])
        rng.shuffle(block_tasks)
        for task in block_tasks:
            as_of = max(monotonic_clock, task.task_time)
            snap = store.create_snapshot(as_of_time=as_of, persist=False)
            consolidator.mark_task_start(task.task_id)
            try:
                ret = retrieve_for_arm(
                    store,
                    arm=arm,
                    query=task.query,
                    scope=scope,
                    as_of_time=as_of,
                    snapshot=snap,
                    domain=task.domain,
                    task_type=task.task_type,
                    executor_epoch=executor_epoch,
                    ranking_policy=ranking_policy,
                )
                purchased_t1 = rng.random() < t1_purchase_prob
                quality, harmful = evaluate_task_fn(task, ret)
            finally:
                consolidator.mark_task_end(task.task_id)

            # Strictly monotonic write clock prevents back-dated updates across shuffled within-block order (P11)
            monotonic_clock = max(monotonic_clock + 1.0, task.task_time + 1.0)
            if not ret.no_match and arm != LibraryArm.NO_LIBRARY:
                record_retrieval_exposures(store, ret, record_time=monotonic_clock)
                monotonic_clock += 0.1

            if task.split == SplitKind.DEV and arm != LibraryArm.NO_LIBRARY:
                if exposure_ledger is not None:
                    exposure_ledger.record_learner_ingestion(task.group_id)
                for idx, cand in enumerate(task.candidates):
                    monotonic_clock += 0.05
                    if arm in (LibraryArm.WHOLE_COPY, LibraryArm.RETRIEVAL_ONLY):
                        op = ConsolidationOp(op="add", candidate_id=cand.candidate_id, reason="unconsolidated")
                        consolidator.apply_op(op, candidate=cand, record_time=monotonic_clock)
                    else:
                        consolidator.consolidate_candidate(cand, record_time=monotonic_clock)

            lib_size = len(store.list_lessons(scope=scope, include_archived=False, active_only=True))
            curve.append(
                LearningCurvePoint(
                    block_id=block_id,
                    task_id=task.task_id,
                    library_size=lib_size,
                    retrieved_ids=ret.selected_ids,
                    no_match=ret.no_match,
                    quality_score=quality,
                    harmful_reuse=harmful,
                    purchased_t1_signal=purchased_t1,
                )
            )
        monotonic_clock = max(monotonic_clock + 1.0, max(t.task_time for t in block_tasks) + 10.0)
        block_snapshots[block_id] = store.create_snapshot(as_of_time=monotonic_clock, persist=True)

    avg_q = sum(p.quality_score for p in curve) / len(curve) if curve else 0.0
    harm_rate = sum(1 for p in curve if p.harmful_reuse) / len(curve) if curve else 0.0
    return {
        "arm": arm.value,
        "replicate_seed": replicate_seed,
        "tasks_run": len(curve),
        "mean_quality": round(avg_q, 4),
        "harmful_reuse_rate": round(harm_rate, 4),
        "library_metrics": consolidator.summary_metrics(scope=scope),
        "learning_curve": [
            {
                "block_id": p.block_id,
                "task_id": p.task_id,
                "library_size": p.library_size,
                "retrieved_ids": list(p.retrieved_ids),
                "no_match": p.no_match,
                "quality_score": p.quality_score,
                "harmful_reuse": p.harmful_reuse,
                "purchased_t1_signal": p.purchased_t1_signal,
            }
            for p in curve
        ],
        "block_snapshots": {bid: snap.snapshot_id for bid, snap in block_snapshots.items()},
    }


def run_fixed_bank_evaluation(
    *,
    arm: LibraryArm,
    store: KnowledgeStore,
    holdout_tasks: Sequence[StreamTaskSpec],
    block_boundary_snapshots: Mapping[str, StoreSnapshot],
    prior_block_of: Mapping[str, str],
    scope: str,
    executor_epoch: str,
    exposure_ledger: ExposureLedger | None,
    decision_id: str,
    evaluate_prep_fn: Callable[[StreamTaskSpec, RetrievalResult], float],
    evaluate_r1_fn: Callable[[StreamTaskSpec, RetrievalResult], float] | None = None,
    ranking_policy: ValueRankingPolicy | None = None,
    margin_required: float = 0.0,
    baseline_quality: float = 0.0,
    record_exposure: bool = True,
) -> dict[str, Any]:
    """Stage 4a fixed-bank evaluation on forward HOLDOUT tasks with block j-1 snapshots & batched P9 exposure."""
    prep_scores: list[float] = []
    r1_scores: list[float] = []
    per_task: list[dict[str, Any]] = []
    holdout_group_ids: list[str] = []

    for task in holdout_tasks:
        prev_block = prior_block_of.get(task.block_id)
        if prev_block is not None and prev_block in block_boundary_snapshots:
            snap = block_boundary_snapshots[prev_block]
        else:
            # First block has no prior block -> empty pre-block snapshot (zero intra-block leakage!)
            snap = StoreSnapshot(snapshot_id=f"snap:empty:{task.block_id}", as_of_time=0.0, entry_hashes={})
        if snap.as_of_time > task.task_time:
            raise StoreIntegrityError(
                f"P11 violation: snapshot {snap.snapshot_id} ({snap.as_of_time}) > task_time ({task.task_time})"
            )

        ret = retrieve_for_arm(
            store,
            arm=arm,
            query=task.query,
            scope=scope,
            as_of_time=snap.as_of_time,
            snapshot=snap,
            domain=task.domain,
            task_type=task.task_type,
            executor_epoch=executor_epoch,
            ranking_policy=ranking_policy,
        )
        holdout_group_ids.append(task.group_id)
        prep_q = evaluate_prep_fn(task, ret)
        prep_scores.append(prep_q)
        r1_q = evaluate_r1_fn(task, ret) if evaluate_r1_fn is not None else None
        if r1_q is not None:
            r1_scores.append(r1_q)
        per_task.append(
            {
                "task_id": task.task_id,
                "group_id": task.group_id,
                "block_id": task.block_id,
                "snapshot_id": snap.snapshot_id,
                "retrieved_ids": list(ret.selected_ids),
                "no_match": ret.no_match,
                "prep_quality": prep_q,
                "r1_quality": r1_q,
            }
        )

    mean_prep = round(sum(prep_scores) / len(prep_scores), 4) if prep_scores else 0.0
    if exposure_ledger is not None and record_exposure and holdout_group_ids:
        exposure_ledger.record_decision_batch(
            holdout_group_ids,
            decision_id=decision_id,
            margin_required=margin_required,
            observed_delta=round(mean_prep - baseline_quality, 4),
            timestamp=utc_now_iso(),
        )

    return {
        "arm": arm.value,
        "decision_id": decision_id,
        "holdout_tasks": len(per_task),
        "mean_prep_quality": mean_prep,
        "mean_r1_quality": round(sum(r1_scores) / len(r1_scores), 4) if r1_scores else None,
        "per_task": per_task,
    }


def extract_added_identifiers_from_diff(diff_text: str) -> tuple[str, ...]:
    """Extract newly added Java identifiers (methods/classes/fields >= 5 chars) from a fix diff for §8.8 audit."""
    added_ids: set[str] = set()
    removed_ids: set[str] = set()
    tok_re = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]{4,}\b")
    for line in diff_text.splitlines():
        if line.startswith(("+++", "---", "@@ ")):
            continue
        if line.startswith("+"):
            added_ids.update(tok_re.findall(line[1:]))
        elif line.startswith("-"):
            removed_ids.update(tok_re.findall(line[1:]))
    return tuple(sorted(added_ids - removed_ids))


def compute_retained_net_value(
    *,
    mean_future_benefit_per_task: float,
    horizon_tasks: int,
    discovery_cost: float,
    maintenance_cost: float,
) -> dict[str, Any]:
    """§16.6 net value over a pre-declared future-use horizon."""
    gross = mean_future_benefit_per_task * horizon_tasks
    net = gross - discovery_cost - maintenance_cost
    return {
        "horizon_tasks": horizon_tasks,
        "gross_future_benefit": round(gross, 4),
        "discovery_cost": round(discovery_cost, 4),
        "maintenance_cost": round(maintenance_cost, 4),
        "net_value": round(net, 4),
        "repays_cost": net > 0.0,
    }


def run_leakage_audit(
    *,
    store: KnowledgeStore,
    scope: str,
    holdout_tasks: Sequence[StreamTaskSpec],
    canary_ids: Sequence[str] = (),
    arm: LibraryArm = LibraryArm.RETRIEVAL_CONSOLIDATION_VALUE,
    executor_epoch: str | None = None,
    naive_future_time: float | None = None,
) -> dict[str, Any]:
    """Execute all three §8.8 leakage audit checks: canaries, naive-split optimism, identifier overlap."""
    canary_set = set(canary_ids)
    canary_leaks: list[str] = []
    identifier_overlaps: list[dict[str, Any]] = []
    forward_hit_rates: list[float] = []
    naive_hit_rates: list[float] = []

    max_time = naive_future_time or (max((t.task_time for t in holdout_tasks), default=0.0) + 1e9)

    for task in holdout_tasks:
        fwd = retrieve_for_arm(
            store,
            arm=arm,
            query=task.query,
            scope=scope,
            as_of_time=task.task_time,
            executor_epoch=executor_epoch,
        )
        forward_hit_rates.append(0.0 if fwd.no_match else 1.0)

        for cand in fwd.candidates:
            if cand.record_id in canary_set:
                canary_leaks.append(f"{task.task_id}:{cand.record_id}")

        for rid in fwd.selected_ids:
            lesson = store.get_lesson(rid)
            if lesson is None:
                continue
            blob = f"{lesson.cue}\n{lesson.procedure}"
            hits = [ident for ident in task.fix_identifiers if len(ident) >= 4 and ident in blob]
            if hits:
                identifier_overlaps.append(
                    {"task_id": task.task_id, "lesson_id": rid, "identifiers": sorted(hits)}
                )

        naive = retrieve_for_arm(
            store,
            arm=arm,
            query=task.query,
            scope=scope,
            as_of_time=max_time,
            executor_epoch=executor_epoch,
        )
        naive_hit_rates.append(0.0 if naive.no_match else 1.0)

    fwd_rate = sum(forward_hit_rates) / len(forward_hit_rates) if forward_hit_rates else 0.0
    naive_rate = sum(naive_hit_rates) / len(naive_hit_rates) if naive_hit_rates else 0.0
    return {
        "canary_clean": len(canary_leaks) == 0,
        "canary_leaks": canary_leaks,
        "identifier_overlaps": identifier_overlaps,
        "forward_retrieval_rate": round(fwd_rate, 4),
        "naive_split_retrieval_rate": round(naive_rate, 4),
        "naive_optimism_delta": round(naive_rate - fwd_rate, 4),
    }

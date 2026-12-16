"""Parallel Track P2: Executor-side BPE-SE workspace, declarative C9–C12 policies, and `rlm_query` (§10.2–10.5).

Key fixes over EvoHarness-RL (§2.4, §10.2):
- `BeliefState` is strictly deterministic & freshness-aware (P14): editing the workspace marks
  prior `SignalRecord`s `STALE` immediately.
- `ProgressState` enforces explicit transitions `open -> active -> claimed -> verified | abandoned`.
  Calling `commit` to focus a new subgoal NEVER marks open subgoals verified.
- `Experience` uses `recall` over the task's frozen snapshot (logging exposure only) and `note`
  emits candidate records only (never directly mutating active experience).
- Supports all 5 RQ-A1 visibility arms (`no_views`, `plain_summary`, `always_on`, `selective_tools`,
  `hybrid`), C12 per-call character budget enforcement across scaffolding/state/history/context,
  and `rlm_query(question, sources)` backed by `HarnessCGRuntime` or `PrimeAgentRuntime`.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
import glob as pyglob
import json
from pathlib import Path
import time
import tomllib
from typing import Any, Mapping, Sequence

from .lang_profiles import exec_scope as default_exec_scope
from .records import SignalRecord, SignalStatus
from .rlm_runtime import GatewaySubCallBridge, create_rlm_runtime
from .signals import SignalRegistry
from .store import KnowledgeStore, StoreSnapshot


DEFAULT_C9_C12_TOML = Path(__file__).resolve().parents[1] / "policies" / "c9_c12_defaults.toml"


class VisibilityArm(StrEnum):
    NO_VIEWS = "no_views"
    PLAIN_SUMMARY = "plain_summary"
    ALWAYS_ON = "always_on"
    SELECTIVE_TOOLS = "selective_tools"
    HYBRID = "hybrid"


class StatePlacement(StrEnum):
    """Where per-turn executor state goes in the model request (C9). `tail`: one message after the
    conversation history, so the system prompt and history stay a stable, cacheable prefix; `system`:
    appended to the system prompt (Phase 4; changes the prompt prefix on every turn)."""

    TAIL = "tail"
    SYSTEM = "system"


class SubgoalStatus(StrEnum):
    OPEN = "open"
    ACTIVE = "active"
    CLAIMED = "claimed"
    VERIFIED = "verified"
    EVIDENCE_LINKED = "evidence-linked"
    ABANDONED = "abandoned"


_LEGAL_TRANSITIONS: Mapping[SubgoalStatus, frozenset[SubgoalStatus]] = {
    SubgoalStatus.OPEN: frozenset({SubgoalStatus.ACTIVE, SubgoalStatus.ABANDONED}),
    SubgoalStatus.ACTIVE: frozenset({SubgoalStatus.CLAIMED, SubgoalStatus.OPEN, SubgoalStatus.ABANDONED}),
    SubgoalStatus.CLAIMED: frozenset({SubgoalStatus.VERIFIED, SubgoalStatus.EVIDENCE_LINKED, SubgoalStatus.ACTIVE, SubgoalStatus.ABANDONED}),
    SubgoalStatus.VERIFIED: frozenset({SubgoalStatus.OPEN}),  # Re-opened if verification becomes stale
    SubgoalStatus.EVIDENCE_LINKED: frozenset({SubgoalStatus.OPEN}),
    SubgoalStatus.ABANDONED: frozenset(),
}


def _signal_scope(signal: SignalRecord) -> str:
    """Infer only the scope explicitly encoded in a signal's coverage."""
    coverage = signal.coverage
    if coverage in ("all", "full"):
        return "full"
    if coverage.startswith("module:"):
        return "module"
    if coverage.startswith(("tests:", "targeted:")):
        return "targeted"
    return "unknown"


@dataclass
class Subgoal:
    subgoal_id: str
    description: str
    status: SubgoalStatus = SubgoalStatus.OPEN
    evidence_pointer: str | None = None
    auto_obligation: bool = False
    required_kinds: tuple[str, ...] = ()
    required_scope: str | None = None
    evidence_pointers: tuple[str, ...] = ()
    required_coverage: str | None = None


@dataclass(frozen=True)
class PerCallBudgetPolicy:
    """Declarative Policy C12 caps (§3.1, §10.4). Configuration only: enforcement is `core.call_budget`
    (`to_c12_policy()` gives the enforced, kernel-clamped policy)."""

    max_total_chars: int = 120_000
    max_scaffolding_chars: int = 24_000
    max_state_chars: int = 8_000
    max_history_chars: int = 56_000
    max_context_chars: int = 32_000
    offload_threshold_chars: int = 6_000
    max_lessons_chars: int = 4_000
    max_programs_chars: int = 2_000

    def to_c12_policy(self) -> "Any":
        from .call_budget import C12BudgetPolicy

        return C12BudgetPolicy.from_dict({
            "max_always_on_chars": self.max_scaffolding_chars,
            "max_state_chars": self.max_state_chars,
            "max_lessons_chars": self.max_lessons_chars,
            "max_programs_chars": self.max_programs_chars,
            "compaction_trigger_chars": self.max_total_chars,
        })


@dataclass(frozen=True)
class DeclarativePolicies:
    """Schema-validated declarative C9–C12 executor policies (§10.4; plugin code is never editable)."""

    visibility: VisibilityArm = VisibilityArm.ALWAYS_ON
    recall_top_k: int = 5
    positional_first_turn_anchor: str = "FIRST turn: inspect Belief signals and commit an initial subgoal."
    state_placement: StatePlacement = StatePlacement.TAIL
    extra_checks: tuple[str, ...] = ()
    revise_on_introduced_failure: bool = True
    rlm_notes_version: str = "b1-program-v1"
    budget: PerCallBudgetPolicy = field(default_factory=PerCallBudgetPolicy)

    @classmethod
    def load_toml(cls, path: Path = DEFAULT_C9_C12_TOML) -> "DeclarativePolicies":
        raw = tomllib.loads(Path(path).read_text(encoding="utf-8"))
        c9 = raw.get("c9_coordination", {})
        c10 = raw.get("c10_work_policy", {})
        c11 = raw.get("c11_rlm_notes", {})
        c12 = raw.get("c12_per_call_budget", {})
        return cls(
            visibility=VisibilityArm(c9.get("visibility", "always_on")),
            recall_top_k=int(c9.get("recall_top_k", 5)),
            positional_first_turn_anchor=str(c9.get("positional_first_turn_anchor", "")),
            state_placement=StatePlacement(str(c9.get("state_placement", StatePlacement.TAIL.value))),
            extra_checks=tuple(str(x) for x in c10.get("extra_checks", ())),
            revise_on_introduced_failure=bool(c10.get("revise_on_introduced_failure", True)),
            rlm_notes_version=str(c11.get("version", "b1-program-v1")),
            budget=PerCallBudgetPolicy(
                max_total_chars=int(c12.get("max_total_chars", 120_000)),
                max_scaffolding_chars=int(c12.get("max_scaffolding_chars", 24_000)),
                max_state_chars=int(c12.get("max_state_chars", 8_000)),
                max_history_chars=int(c12.get("max_history_chars", 56_000)),
                max_context_chars=int(c12.get("max_context_chars", 32_000)),
                offload_threshold_chars=int(c12.get("offload_threshold_chars", 6_000)),
                max_lessons_chars=int(c12.get("max_lessons_chars", 4_000)),
                max_programs_chars=int(c12.get("max_programs_chars", 2_000)),
            ),
        )


@dataclass(frozen=True)
class NoteCandidate:
    note_id: str
    cue: str
    text: str
    source_fingerprint: str
    recorded_at: float


class BPESEManager:
    """Deterministic zero-LLM Belief-Progress-Experience workspace for coding episodes (§10.2–10.3).

    `exec_scope` defaults to the default language profile's executor scope (`lang_profiles.exec_scope()`)."""

    def __init__(
        self,
        *,
        task_id: str,
        initial_source_fp: str,
        store: KnowledgeStore | None = None,
        snapshot: StoreSnapshot | None = None,
        exec_scope: str | None = None,
        policies: DeclarativePolicies | None = None,
    ) -> None:
        self.task_id = task_id
        self.current_source_fp = initial_source_fp
        self.changed_files: set[str] = set()
        self.signal_registry = SignalRegistry()
        self.subgoals: dict[str, Subgoal] = {}
        self.note_candidates: list[NoteCandidate] = []
        self.recall_exposure_log: list[dict[str, Any]] = []
        self._store = store
        self._snapshot = snapshot
        self._exec_scope = exec_scope or default_exec_scope()
        self.policies = policies or DeclarativePolicies()
        self._seq = 0

    def record_workspace_edit(self, rel_path: str, new_source_fp: str) -> None:
        """Update Belief on edit: invalidates stale SignalRecords (P14) and adds automatic re-verify obligations."""
        self.changed_files.add(rel_path)
        self.current_source_fp = new_source_fp
        for sg in self.subgoals.values():
            if sg.status in (SubgoalStatus.VERIFIED, SubgoalStatus.EVIDENCE_LINKED):
                sg.status = SubgoalStatus.OPEN

    def record_signal(self, signal: SignalRecord) -> None:
        self.signal_registry.put(signal)
        if signal.status == SignalStatus.FAILED:
            for sg in self.subgoals.values():
                if sg.status in (SubgoalStatus.VERIFIED, SubgoalStatus.EVIDENCE_LINKED):
                    if not sg.required_kinds or signal.signal_kind in sg.required_kinds or signal.signal_kind in ("compile", "tests", "openjml", "visible_tests"):
                        sg.status = SubgoalStatus.OPEN
            oid = f"ob:{signal.signal_kind}"
            if oid not in self.subgoals:
                self.subgoals[oid] = Subgoal(
                    subgoal_id=oid,
                    description=f"Resolve failing verification `{signal.signal_kind}` ({signal.summary[:80]})",
                    status=SubgoalStatus.OPEN,
                    evidence_pointer=signal.signal_id,
                    auto_obligation=True,
                    required_kinds=(signal.signal_kind,), required_scope=_signal_scope(signal),
                    required_coverage=signal.coverage,
                )

    def current_belief_signals(self) -> list[SignalRecord]:
        return list(
            self.signal_registry.all_current_for_workspace(current_source_fp=self.current_source_fp).values()
        )

    # --- Four zero-LLM BPE-SE verbs (§10.2) ---

    def track(self, *, changed_files: Sequence[str] = (), source_fp: str | None = None) -> dict[str, Any]:
        """`track` verb: record observed workspace state and return fresh Belief summary."""
        if source_fp is not None and source_fp != self.current_source_fp:
            for f in changed_files:
                self.record_workspace_edit(f, source_fp)
            if not changed_files:
                self.current_source_fp = source_fp
                for sg in self.subgoals.values():
                    if sg.status in (SubgoalStatus.VERIFIED, SubgoalStatus.EVIDENCE_LINKED):
                        sg.status = SubgoalStatus.OPEN
        else:
            self.changed_files.update(changed_files)
        sigs = self.current_belief_signals()
        return {
            "source_fingerprint": self.current_source_fp,
            "changed_files": sorted(self.changed_files),
            "signals": {s.signal_kind: s.status.value for s in sigs},
        }

    def commit(
        self,
        subgoal_id: str,
        *,
        description: str | None = None,
        status: SubgoalStatus = SubgoalStatus.ACTIVE,
        evidence_pointer: str | None = None,
        required_kinds: Sequence[str] | None = None,
        required_scope: str | None = None,
        evidence_pointers: Sequence[str] = (),
    ) -> Subgoal:
        """`commit` verb: create or transition ONE subgoal explicitly (never auto-completes other subgoals!)."""
        if required_scope is not None and required_scope not in ("targeted", "module", "full"):
            raise ValueError("required_scope must be targeted, module or full")
        if subgoal_id not in self.subgoals:
            if not description:
                raise ValueError("creating a new subgoal requires `description`")
            if status not in (SubgoalStatus.OPEN, SubgoalStatus.ACTIVE):
                raise ValueError(f"new subgoal cannot jump directly to {status.value}; start at open/active")
            sg = Subgoal(subgoal_id=subgoal_id, description=description, status=SubgoalStatus.OPEN,
                         required_kinds=tuple(required_kinds or ()), required_scope=required_scope)
            self.subgoals[subgoal_id] = sg
            if status == SubgoalStatus.ACTIVE:
                sg.status = SubgoalStatus.ACTIVE
            elif status != SubgoalStatus.OPEN:
                raise ValueError(f"new subgoal cannot jump directly to {status.value}; start at open/active")
            return sg

        sg = self.subgoals[subgoal_id]
        if required_kinds is not None or required_scope is not None:
            if sg.status in (SubgoalStatus.VERIFIED, SubgoalStatus.EVIDENCE_LINKED):
                raise ValueError("reopen the subgoal before changing evidence requirements")
            if required_kinds is not None:
                sg.required_kinds = tuple(required_kinds)
            if required_scope is not None:
                sg.required_scope = required_scope
        if status == SubgoalStatus.VERIFIED and not sg.required_kinds and not sg.auto_obligation:
            status = SubgoalStatus.EVIDENCE_LINKED
        if status == sg.status:
            return sg
        if status not in _LEGAL_TRANSITIONS[sg.status]:
            raise ValueError(
                f"illegal subgoal transition {sg.status.value} -> {status.value} for {subgoal_id!r}"
            )
        if status in (SubgoalStatus.VERIFIED, SubgoalStatus.EVIDENCE_LINKED):
            pointers = tuple(evidence_pointers) or ((evidence_pointer,) if evidence_pointer else ())
            if not pointers or len(pointers) > 3:
                raise ValueError("completion requires one to three fresh, passing evidence_pointer values")
            signals = []
            for pointer in pointers:
                signal = self.signal_registry.get(pointer)
                if signal is None or signal.status != SignalStatus.PASSED or not signal.is_fresh_for(self.current_source_fp):
                    raise ValueError("completion requires a fresh, passing evidence_pointer")
                latest = self.signal_registry.latest_for_workspace(signal.signal_kind, current_source_fp=self.current_source_fp)
                if latest is None or latest.signal_id != signal.signal_id:
                    raise ValueError("evidence_pointer was superseded")
                signals.append(signal)
            ranks = {"unknown": -1, "targeted": 0, "module": 1, "full": 2}
            matching = {s.signal_kind for s in signals if ranks[_signal_scope(s)] >= ranks[sg.required_scope or "full"]
                        and (not sg.required_coverage or _signal_scope(s) == "full" or s.coverage == sg.required_coverage)}
            if not set(sg.required_kinds) <= matching:
                raise ValueError("evidence does not match declared kinds and minimum scope")
            sg.evidence_pointers = pointers
            evidence_pointer = pointers[0]
        sg.status = status
        if evidence_pointer:
            sg.evidence_pointer = evidence_pointer
        return sg

    def recall(self, query: str, *, top_k: int | None = None) -> dict[str, Any]:
        """`recall` verb: query frozen task snapshot in `evoh/exec` scope; logs exposure only."""
        k = top_k if top_k is not None else self.policies.recall_top_k
        if self._store is None or self._snapshot is None:
            return {"snapshot_id": None, "selected_ids": [], "entries": [], "no_match": True}
        res = self._store.retrieve(
            query,
            scope=self._exec_scope,
            as_of_time=self._snapshot.as_of_time,
            snapshot=self._snapshot,
            top_k=k,
        )
        self.recall_exposure_log.append(
            {"query": query, "snapshot_id": res.snapshot_id, "selected_ids": list(res.selected_ids)}
        )
        entries = []
        for rid in res.selected_ids:
            les = self._store.get_lesson(rid)
            if les is not None:
                entries.append({"id": rid, "cue": les.cue, "procedure": les.procedure})
        return {
            "snapshot_id": res.snapshot_id,
            "selected_ids": list(res.selected_ids),
            "entries": entries,
            "no_match": res.no_match,
        }

    def note(self, cue: str, text: str) -> NoteCandidate:
        """`note` verb: produce an unvalidated candidate note (never admitted directly during an episode)."""
        self._seq += 1
        cand = NoteCandidate(
            note_id=f"note:{self.task_id}:{self._seq:03d}",
            cue=cue.strip(),
            text=text.strip(),
            source_fingerprint=self.current_source_fp,
            recorded_at=time.time(),
        )
        self.note_candidates.append(cand)
        return cand

    def render_view(self, *, arm: VisibilityArm | None = None) -> str:
        """Render BPE-SE state panel according to RQ-A1 visibility arm (§10.3)."""
        mode = arm or self.policies.visibility
        if mode == VisibilityArm.NO_VIEWS:
            return ""
        sigs = self.current_belief_signals()
        if mode == VisibilityArm.PLAIN_SUMMARY:
            sig_line = ", ".join(f"{s.signal_kind}={s.status.value}" for s in sigs) or "none"
            closed = (SubgoalStatus.VERIFIED, SubgoalStatus.EVIDENCE_LINKED, SubgoalStatus.ABANDONED)
            return (
                f"Workspace fp={self.current_source_fp[:12]}; changed={len(self.changed_files)}; "
                f"checks=[{sig_line}]; open_subgoals={sum(1 for g in self.subgoals.values() if g.status not in closed)}"
            )
        if mode == VisibilityArm.SELECTIVE_TOOLS:
            return "Tools available: `track`, `commit`, `recall`, `note` (invoke when needed)."

        lines = [
            "<!-- EVOH-BPE-STATE -->",
            f"## Belief (`fp={self.current_source_fp[:12]}`)",
            f"- Changed files: {', '.join(sorted(self.changed_files)) or '(none)'}",
        ]
        for s in sigs:
            lines.append(f"- Signal `{s.signal_kind}`: **{s.status.value}** ({s.summary[:80]})")
        lines.append("## Progress")
        for g in self.subgoals.values():
            signal = self.signal_registry.get(g.evidence_pointer or "")
            evidence = f"; `{signal.command}`; coverage {signal.coverage}" if signal else ""
            lines.append(f"- [{g.status.value}] `{g.subgoal_id}`: {g.description}{evidence}")
        if self.policies.positional_first_turn_anchor:
            lines.append(f"- Anchor: {self.policies.positional_first_turn_anchor}")
        rendered = "\n".join(lines)
        return rendered[: self.policies.budget.max_state_chars]


def rlm_query_sources(
    *,
    question: str,
    sources: Sequence[Path | str],
    bridge: GatewaySubCallBridge,
    backend: str = "harness-cg",
    max_file_chars: int = 32_000,
) -> dict[str, Any]:
    """Executor `rlm_query(question, sources)` tool running a Stage-3a runtime over named files/logs (§10.5)."""
    loaded: dict[str, str] = {}
    for src in sources:
        pattern = str(src)
        matches = pyglob.glob(pattern, recursive=True) or ([pattern] if Path(pattern).is_file() else [])
        for m in matches[:20]:
            p = Path(m)
            if p.is_file():
                try:
                    loaded[str(p)] = p.read_text(encoding="utf-8", errors="replace")[:max_file_chars]
                except OSError:
                    pass

    scoped = bridge.scoped(max_sub_calls=8, task_id="rlm_query")
    rt = create_rlm_runtime(backend, scoped)
    is_async = backend in ("prime-agent", "prime_agent", "prime")
    await_kw = "await " if is_async else ""
    code = (
        "import json\n"
        "q = context['question']\n"
        "files = context['files']\n"
        "snippets = {k: v[:1800] for k, v in files.items()}\n"
        f"resp = {await_kw}llm_query(f'QUESTION={{q}}\\nFILES={{json.dumps(snippets)}}')\n"
        "answer['content'] = json.dumps({'answer': resp, 'sources_read': sorted(files.keys())})\n"
        "answer['ready'] = True\n"
    )
    with rt:
        rt.start("rlm-query", context={"question": question, "files": loaded})
        res = rt.execute(code)
    if res.ok and res.final_answer:
        try:
            parsed = json.loads(res.final_answer)
            return {"ok": True, "sub_calls": scoped.call_count, **parsed}
        except json.JSONDecodeError:
            return {"ok": True, "sub_calls": scoped.call_count, "answer": res.final_answer, "sources_read": sorted(loaded)}
    return {"ok": False, "sub_calls": scoped.call_count, "error": res.error or res.stderr[:300], "sources_read": sorted(loaded)}

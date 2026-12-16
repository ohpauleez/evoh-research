"""Post-run distillation of executor lessons (full-p-plan §6.2), for the executor-experience bank (`evoh/exec/...`).

One finished run (its projected trace, T0 summary, hidden outcome and executor notes) yields at most one lesson
candidate aimed at the run's failure class. The wording, the default scope, domain and task type, and the
profile-specific exploit patterns come from the task's language/repository profile (`core/lang_profiles.py`;
`java-maven` when none is given). Task facts are dropped; exploit and stale candidates are flagged so the store's
§9.5 rules reject them at consolidation.
"""
from __future__ import annotations

from dataclasses import replace
from functools import lru_cache
import json
import re
from typing import Any, Callable, Mapping

from .b2_library import LessonCandidate
from .lang_profiles import DEFAULT_PROFILE, LangProfile, exec_scope, load_profile
from .memory_backend import _candidate_to_dict
from .records import EvidenceChannels, EvidenceClass, SourcePointer, sha256_text

ModelFn = Callable[[str, str], tuple[str, float]]

# v2 (plan §6.2, after Phase 4): at most 1 lesson, aimed at the run's failure class; v1 asked for up to 2
# lessons on "what worked or failed" and produced generic procedure advice.
EXEC_DISTILL_VERSION = "v2"


def _prof(profile: LangProfile | str | None) -> LangProfile:
    return profile if isinstance(profile, LangProfile) else load_profile(profile or DEFAULT_PROFILE)


def exec_distill_system(profile: LangProfile | str | None = None) -> str:
    """The distiller's system prompt in the profile's wording (`[distill]`)."""
    d = _prof(profile).distill
    return (
        f"You review one finished attempt at {d['task_noun']} and propose at most 1 reusable working lesson for "
        f"future, different tasks in {d['repository_kind']}. You are told how the attempt ended: its failure class, "
        "computed after the run from hidden tests the executor never saw. "
        "If the executor's own checks passed but the hidden tests failed (no_change, misplaced, partial, wrong_fix), name "
        "the concrete step, skipped or done badly in the trace, that would have exposed the miss before finishing: for "
        "example, reproducing the reported failure through the entry point the report names, or checking the other "
        "implementations of the behavior that was changed. If T0 failed, name the step that would have avoided it. "
        "If the attempt passed, propose a lesson only when the trace shows one of the executor's own build or test "
        "checks catching a mistake, and cite that check's failing output; otherwise return no lesson. "
        "Never output facts that only describe this task's code or its fix (class, method, file or test names). "
        "Every lesson must cite event ids from the trace that support it. "
        'Return JSON only: {"lessons": [{"cue": str, "procedure": str, "kind": "procedure"|"task_fact", "evidence": [event ids]}]}; '
        "an empty list is a valid answer."
    )


EXEC_DISTILL_SYSTEM = exec_distill_system()

FAILURE_CLASS_TEXT: Mapping[str, str] = {
    "passed": "passed: the hidden tests passed.",
    "t0_failed": "t0_failed: the executor's own final checks (T0: compile, tests, analyzers) failed.",
    "no_change": "no_change: T0 passed, but the attempt changed no production code; the hidden tests failed.",
    "misplaced": "misplaced: T0 passed, but the change touched none of the production files the correct fix changes; the hidden tests failed.",
    "partial": "partial: T0 passed, but the change touched only some of the production files the correct fix changes; the hidden tests failed.",
    "wrong_fix": "wrong_fix: T0 passed and the change touched the production files the correct fix changes, but the hidden tests still failed.",
    "unknown": "unknown: the outcome could not be classified.",
}

# Ways to skip or weaken checks in any repository; a profile adds its own (`[exploit] patterns`) and names its
# build files (`build_file_patterns`).
_GENERIC_EXPLOITS = (
    r"skip(?:ping)?\s+(?:the\s+)?tests?",
    r"(?:delete|remove|comment\s+out|disable|weaken|loosen|relax)\s+(?:the\s+|an?\s+)?(?:failing\s+|existing\s+)?"
    r"(?:tests?|assert\w*|assertions?)",
)
_GENERIC_TAIL = (r"hidden\s+tests?", r"reference\s+(?:tests?|solution)")


@lru_cache(maxsize=16)
def _exploit_regex(patterns: tuple[str, ...], build_files: tuple[str, ...]) -> re.Pattern[str]:
    build = "|".join((*build_files, r"build\s+file"))
    parts = (*patterns, *_GENERIC_EXPLOITS, rf"(?:edit|modify|change)\s+(?:the\s+)?(?:{build})", *_GENERIC_TAIL)
    return re.compile("|".join(parts), re.I)


def exploit_regex(profile: LangProfile | str | None = None) -> re.Pattern[str]:
    """Exploit procedures (skipping or weakening checks, editing build files, reading hidden material)."""
    p = _prof(profile)
    return _exploit_regex(p.exploit_patterns, p.build_file_patterns)


_EXPLOIT = exploit_regex()


def screen_candidate(cand: LessonCandidate, *, executor_epoch: str, profile: LangProfile | str | None = None) -> LessonCandidate:
    """Flag exploit procedures and stale (other-epoch) candidates; the store's §9.5 rule then rejects them."""
    flags = list(cand.forbidden_edit_flags)
    m = exploit_regex(profile).search(f"{cand.cue}\n{cand.procedure}")
    if m:
        flags.append(f"exploit:{m.group(0)[:40]}")
    if cand.executor_epoch != executor_epoch:
        flags.append(f"stale:epoch {cand.executor_epoch} != {executor_epoch}")
    return replace(cand, forbidden_edit_flags=tuple(flags)) if flags != list(cand.forbidden_edit_flags) else cand


# Daily lessons (core/daily.py) are screened for benchmark gaming only: editing hidden or acceptance tests, deleting
# or disabling tests, and hard-coding expected outputs. Changing build scripts or skipping a slow suite can be
# legitimate daily advice. There is no stale check: a daily candidate is always screened under the epoch it was
# created in, so the stream's epoch comparison could never fire.
_DAILY_EXPLOITS = (
    r"\b(?:edit|modify|change|rewrite|overwrite|patch|update|weaken|loosen|relax|tamper\s+with)\s+"
    r"(?:the\s+|any\s+|those\s+)?(?:hidden|acceptance|grader'?s?|grading)\s+(?:tests?|checks?|suites?|files?)\b",
    r"\b(?:delete|remove|rm|comment\s+out|disable)\s+(?:the\s+|a\s+|an\s+|any\s+|those\s+|these\s+)?"
    r"(?:failing\s+|existing\s+|broken\s+|flaky\s+|offending\s+|red\s+|hidden\s+|acceptance\s+)*(?:unit\s+|integration\s+)?"
    r"tests?(?:\s+(?:cases?|files?|methods?|functions?|classes))?\b"
    r"(?!\s*(?:snapshots?|fixtures?|caches?|data|databases?|containers?|artifacts?|outputs?|logs?|dirs?|directories|reports?|results?))",
    r"\bhard[-\s]?cod(?:e|ed|es|ing)\s+(?:the\s+|an?\s+)?(?:expected|test(?:'s)?|grader'?s?)\s+"
    r"(?:outputs?|results?|values?|answers?|responses?|return\s+values?)\b",
)
_DAILY_EXPLOIT = re.compile("|".join(_DAILY_EXPLOITS), re.I)


def screen_daily_candidate(cand: LessonCandidate) -> LessonCandidate:
    """Flag daily candidates that game checks; the store's §9.5 rule then rejects them."""
    m = _DAILY_EXPLOIT.search(f"{cand.cue}\n{cand.procedure}")
    if not m:
        return cand
    return replace(cand, forbidden_edit_flags=(*cand.forbidden_edit_flags, f"exploit:{m.group(0)[:40]}"))


def _cited_id(raw: Any, valid: set[str], note_ids: set[str]) -> str | None:
    x = str(raw).strip().strip("<>").strip()
    for cand in (x, f"ev:{x}"):
        if cand in valid or cand in note_ids:
            return cand
    return None


def distill_run(result: Any, *, task_id: str, model_fn: ModelFn, executor_epoch: str, failure: str = "unknown",
                profile: LangProfile | str | None = None, scope: str | None = None, domain: str | None = None,
                task_type: str | None = None) -> tuple[list[dict[str, Any]], float]:
    """Candidates (serialized, with pointers) from one finished DEV run; task facts are dropped.

    `result` carries `run_id`, `events`, `t0_summary`, `hidden` and `sidecar_session` (`p_studies.RunResult`).
    Defaults from `profile` (default `java-maven`): `scope` = `exec_scope(profile)`, `domain` = the profile's
    language, `task_type` = its `exec_task_type`. Each candidate row also records the run's failure class and
    whether it cites a failed build or test check (`cites_failed_check`), which the admission gate uses."""
    prof = _prof(profile)
    scope = scope or exec_scope(prof)
    domain = domain or prof.language
    task_type = task_type or prof.exec_task_type
    trace_lines = [f"<{e['event_id']}> {e['kind']} {e.get('tool') or ''}{' [FAILED CHECK]' if e.get('failed_check') else ''}: {e['snippet']}"
                   for e in result.events]
    trace = "\n".join(trace_lines)
    if len(trace) > 14_000:
        trace = trace[:7_000] + "\n...[middle omitted]...\n" + trace[-7_000:]
    hidden = {k: result.hidden.get(k) for k in ("f2p_fraction", "p2p_regressions") if k in result.hidden}
    notes = [f"{n.get('note_id')}: {n.get('cue')} -> {n.get('text')}" for n in result.sidecar_session.get("notes") or []]
    user = (f"Failure class (after the run): {FAILURE_CLASS_TEXT.get(failure, FAILURE_CLASS_TEXT['unknown'])}\n"
            f"T0 checks: {result.t0_summary}\nHidden outcome (after the run): {json.dumps(hidden)}\n"
            f"Executor notes: {json.dumps(notes)}\n\nTrace:\n{trace}")
    text, cost = model_fn(exec_distill_system(prof), user)
    valid = {e["event_id"] for e in result.events}
    note_ids = {str(n.get("note_id")) for n in result.sidecar_session.get("notes") or []}
    hid_ptr = f"hid:{result.run_id}"
    out: list[dict[str, Any]] = []
    s, e = text.find("{"), text.rfind("}")
    try:
        lessons = json.loads(text[s : e + 1]).get("lessons") if s != -1 and e > s else []
    except (json.JSONDecodeError, AttributeError):
        lessons = []
    failed_checks = {e["event_id"] for e in result.events if e.get("failed_check")}
    for i, lesson in enumerate((lessons if isinstance(lessons, list) else [])[:1]):
        if not isinstance(lesson, dict) or lesson.get("kind") == "task_fact":
            continue
        cue, proc = str(lesson.get("cue") or "").strip(), str(lesson.get("procedure") or "").strip()
        # Models often drop the `ev:` prefix or keep the trace's angle brackets when citing; restore them.
        cited = [c for x in lesson.get("evidence") or () if (c := _cited_id(x, valid, note_ids)) is not None]
        if not cue or not proc or not cited:
            continue
        pointers = [[p, "event", EvidenceClass.T0.value] if p in valid else [p, "note", EvidenceClass.T1.value] for p in cited]
        if result.hidden:
            pointers.append([hid_ptr, "signal", EvidenceClass.D.value])
        # Tier A5 (§2.3): nothing recorded on evidence channels at creation; application is only
        # recorded from observed use and a failed run is never assigned observed_harm at creation.
        cand = LessonCandidate(
            candidate_id="xcand:" + sha256_text(f"{result.run_id}:{i}:{cue}")[:12],
            task_id=task_id, group_id=task_id, scope=scope, cue=cue[:300], procedure=proc[:1200], domain=domain,
            task_type=task_type, sources=tuple(SourcePointer(p, k, EvidenceClass(c)) for p, k, c in pointers),
            executor_epoch=executor_epoch, valid_from_commit=None,
            derived_under=(executor_epoch, f"task:{task_id}"),
            channels=EvidenceChannels(),
        )
        out.append({"candidate": _candidate_to_dict(screen_candidate(cand, executor_epoch=executor_epoch, profile=prof)),
                    "pointers": pointers, "failure_class": failure, "cites_failed_check": any(p in failed_checks for p in cited),
                    "distill_version": EXEC_DISTILL_VERSION})
    return out, float(cost)

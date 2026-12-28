"""Deterministic offline ($0.00) solver-visible trace -> EpisodeRecord extractor.

Strictly uses ONLY solver-visible inputs (task brief, diff summary, initial/final visible pytest
output, declared authoritative spec updates, pass/fail flag). NEVER reads hidden oracle tests.
Failed episodes (outcome_passed=False) NEVER emit positive REMPhases or positive QAPairs; they
emit only an explicit FailureWarning record.
"""
from __future__ import annotations

import ast
import hashlib
import re
from typing import Any, Callable

from memory_service.schemas import (
    EpisodeRecord,
    FailureWarning,
    ProvenanceRecord,
    QAPair,
    REMPhases,
    RetrievalDecision,
    SplitName,
)


SynthesizerFn = Callable[[dict[str, Any]], dict[str, Any]]


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _extract_changed_symbols(modified_files: dict[str, str]) -> list[str]:
    symbols: list[str] = []
    for rel_path in sorted(modified_files.keys()):
        src = modified_files[rel_path]
        if not rel_path.endswith(".py"):
            symbols.append(rel_path)
            continue
        names: list[str] = []
        try:
            tree = ast.parse(src)
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    names.append(node.name)
        except SyntaxError:
            pass
        if names:
            symbols.append(f"{rel_path}: {', '.join(sorted(set(names))[:6])}")
        else:
            symbols.append(rel_path)
    return symbols


def _first_line(text: str, max_len: int = 180) -> str:
    for line in text.splitlines():
        s = line.strip()
        if s:
            return s[:max_len]
    return ""


def _extract_failure_headline(pytest_output: str) -> str:
    for line in pytest_output.splitlines():
        s = line.strip()
        if s.startswith(("FAILED ", "E   ", "AssertionError", "ValueError", "TypeError", "KeyError")):
            return s[:220]
    return _first_line(pytest_output, 220) or "visible test failure"


def build_episode_record(
    *,
    episode_id: str,
    task_id: str,
    family: str,
    split: SplitName,
    era: str,
    task_brief: str,
    trace_text: str,
    diff_summary: str,
    outcome_passed: bool,
    visible_tests_passed: bool,
    step_index: int,
    modified_files: dict[str, str] | None = None,
    initial_visible_pytest: str = "",
    final_visible_pytest: str = "",
    authoritative_facts: list[dict[str, Any]] | None = None,
    retrieved_provenance_ids: list[str] | None = None,
    retrieval_decisions: list[RetrievalDecision] | None = None,
    synthesizer_fn: SynthesizerFn | None = None,
) -> EpisodeRecord:
    """Deterministically convert a completed solver-visible EpisodeResult into an EpisodeRecord."""
    mod_files = modified_files or {}
    brief_headline = _first_line(task_brief, 160) or f"{family} ({era}) task {task_id}"
    compact_diff = diff_summary.strip()[:400]

    # 1. Authoritative facts (strictly from episode's declared authoritative spec updates)
    facts: list[ProvenanceRecord] = []
    for raw_f in authoritative_facts or []:
        content = str(raw_f.get("content", "")).strip()
        fid = str(raw_f["fact_id"])
        ver = int(raw_f.get("version", 1))
        facts.append(
            ProvenanceRecord(
                fact_id=fid,
                version=ver,
                supersedes_id=raw_f.get("supersedes_id"),
                valid_from_step=int(raw_f.get("valid_from_step", step_index)),
                valid_until_step=raw_f.get("valid_until_step"),
                source_episode_id=episode_id,
                observed_at_step=step_index,
                authoritative=bool(raw_f.get("authoritative", True)),
                content=content,
                sha256=raw_f.get("sha256") or _sha256_text(f"{fid}:v{ver}:{content}"),
            )
        )

    # 2. REM 4-phase doc vs FailureWarning (failed episodes NEVER emit positive procedural advice!)
    rem_phases: REMPhases | None = None
    failure_warning: FailureWarning | None = None
    qa_pairs: list[QAPair] = []

    if outcome_passed:
        loc_list = _extract_changed_symbols(mod_files)
        localize = "; ".join(loc_list) if loc_list else f"{family} module files"
        understand = f"{brief_headline} | initial signal: {_extract_failure_headline(initial_visible_pytest)}"
        fix = compact_diff if compact_diff else f"Verified fix applied for {task_id} ({era})."
        verify = _first_line(final_visible_pytest, 180) or "visible pytest suite passed"
        rem_phases = REMPhases(
            localize=localize[:320],
            understand=understand[:320],
            fix=fix[:400],
            verify=verify[:200],
        )
        qa_pairs.append(
            QAPair(
                question=f"[{family} {era}] How should {brief_headline} be implemented?",
                answer=f"Modify {localize[:160]}: {fix[:240]}",
                fact_id=facts[0].fact_id if facts else None,
                era=era,
            )
        )
    else:
        failure_sig = _extract_failure_headline(final_visible_pytest or initial_visible_pytest or trace_text)
        failure_warning = FailureWarning(
            failure_signature=failure_sig[:240],
            attempted_diff_summary=compact_diff[:300] or "no diff applied",
        )

    # Authoritative spec facts always produce factual QAPairs (independent of solver failure)
    for f in facts:
        if f.authoritative and f.content:
            qa_pairs.append(
                QAPair(
                    question=f"[{family} {era}] What is the authoritative rule for {f.fact_id}?",
                    answer=f.content[:280],
                    fact_id=f.fact_id,
                    era=era,
                )
            )

    # Optional pluggable synthesizer hook for future Items 3-4 LLM-assisted reflection
    if synthesizer_fn is not None:
        extra = synthesizer_fn(
            {
                "episode_id": episode_id,
                "family": family,
                "era": era,
                "outcome_passed": outcome_passed,
                "task_brief": task_brief,
                "diff_summary": compact_diff,
            }
        )
        if outcome_passed and isinstance(extra.get("rem_phases"), dict):
            rem_phases = REMPhases(**extra["rem_phases"])
        if isinstance(extra.get("qa_pairs"), list):
            for qp in extra["qa_pairs"]:
                if outcome_passed or qp.get("fact_id"):
                    qa_pairs.append(QAPair(**qp))

    return EpisodeRecord(
        episode_id=episode_id,
        task_id=task_id,
        family=family,
        split=split,
        era=era,
        task_brief=task_brief,
        trace_text=re.sub(r"\s+", " ", trace_text).strip()[:2000],
        diff_summary=compact_diff,
        outcome_passed=outcome_passed,
        visible_tests_passed=visible_tests_passed,
        retrieved_provenance_ids=list(retrieved_provenance_ids or []),
        retrieval_decisions=list(retrieval_decisions or []),
        facts=facts,
        rem_phases=rem_phases,
        failure_warning=failure_warning,
        qa_pairs=qa_pairs,
        step_index=step_index,
    )

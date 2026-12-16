"""Admission gate for the executor-experience loop (full-p-plan §6.2, revised after Phase 4).

Phase 4 admitted about 1 lesson per task, nearly every candidate the distiller proposed, and the
lessons were generic procedure advice that did not help. This gate runs at each block end, before
the B2 consolidator (whose §9.5 rules still reject task facts, exploit and stale entries), and decides
for each of the block's candidates:

- **reject** a candidate from a passed run unless it cites a build or test check that failed (the
  executor's own check catching a mistake);
- **reject** a candidate that restates the executor's standing instructions (the share of its words
  found in them at or above `standing_containment`);
- **support** an active lesson it matches, instead of adding a near-duplicate entry;
- otherwise cluster the remaining candidates by similarity, rank clusters by the number of distinct
  tasks behind them, then failure-derived first, and **admit** one representative per cluster for at
  most `max_per_block` clusters; other members **support** their representative, and clusters beyond
  the cap are **rejected**.

Every decision is returned with its reason, so the stream logs it. Mechanical and deterministic.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from .lang_profiles import DEFAULT_PROFILE, LangProfile, load_profile
from .store import tokenize

ADMISSION_VERSION = "v2"
FAILURE_DERIVED = frozenset({"t0_failed", "no_change", "misplaced", "partial", "wrong_fix"})
# The OpenCode harness part of the standing instructions; the brief part comes from the task's profile.
DEFAULT_STANDING_INSTRUCTIONS = Path(__file__).resolve().parents[1] / "policies" / "exec_standing_instructions.md"

_STOP = frozenset(
    "the a an to of and or in on for with is are be by it this that as at from into not your you before after "
    "when then if its than so do does any all each only".split()
)


def standing_instructions(profile: LangProfile | str | None = None, *, module: str | None = None,
                          harness_text: str | None = None) -> str:
    """The executor's standing instructions: the harness system prompt plus the brief's fixed environment section
    and rules from the task's language/repository profile (for `module`, or a placeholder module)."""
    prof = profile if isinstance(profile, LangProfile) else load_profile(profile or DEFAULT_PROFILE)
    if harness_text is None:
        p = DEFAULT_STANDING_INSTRUCTIONS
        harness_text = p.read_text(encoding="utf-8") if p.is_file() else ""
    brief = "\n".join(x for x in (prof.environment_section(module=module).strip(), prof.brief_rules.strip()) if x)
    parts = [harness_text.strip(), f"# Task brief: fixed environment section\n\n{brief}" if brief else ""]
    return "\n\n".join(x for x in parts if x) + "\n"


def content_tokens(text: str) -> frozenset[str]:
    return frozenset(t for t in tokenize(text) if t not in _STOP and len(t) > 2)


def jaccard(a: frozenset[str], b: frozenset[str]) -> float:
    return len(a & b) / max(1, len(a | b))


@dataclass(frozen=True)
class AdmissionPolicy:
    max_per_block: int = 2
    # Calibrated on Phase 4's 89 candidates: pairs at or above these are restatements of one lesson.
    support_jaccard: float = 0.25  # cue + procedure words
    support_cue_jaccard: float = 0.5  # cue words alone
    standing_containment: float = 0.5
    standing_instructions: str = ""

    @classmethod
    def default(cls, profile: LangProfile | str | None = None, *, module: str | None = None) -> "AdmissionPolicy":
        """The calibrated policy with the standing instructions of `profile` (default `java-maven`)."""
        return cls(standing_instructions=standing_instructions(profile, module=module))


@dataclass(frozen=True)
class _Cand:
    row: Mapping[str, Any]
    cid: str
    task_id: str
    order: int
    words: frozenset[str]
    cue_words: frozenset[str]
    failure_derived: bool


def _similar(a_words: frozenset[str], a_cue: frozenset[str], b_words: frozenset[str], b_cue: frozenset[str],
             policy: AdmissionPolicy) -> bool:
    return jaccard(a_words, b_words) >= policy.support_jaccard or jaccard(a_cue, b_cue) >= policy.support_cue_jaccard


def gate_block(rows: Sequence[Mapping[str, Any]], active: Sequence[Mapping[str, str]], policy: AdmissionPolicy) -> list[dict[str, Any]]:
    """Decide on one block's candidate rows (in task-time order) against the store's active lessons.

    `rows` are distillation rows (`candidate`, `failure_class`, `cites_failed_check`, `task_id`);
    `active` holds `{"id", "cue", "procedure"}` per active lesson. Returns one decision per row.
    """
    standing = content_tokens(policy.standing_instructions) if policy.standing_instructions else frozenset()
    lessons = [(str(l["id"]), content_tokens(f"{l['cue']} {l['procedure']}"), content_tokens(str(l["cue"]))) for l in active]
    decisions: dict[str, dict[str, Any]] = {}
    pool: list[_Cand] = []
    for i, row in enumerate(rows):
        c = row["candidate"]
        cid = str(c["candidate_id"])
        fclass = str(row.get("failure_class") or "unknown")
        base = {"candidate_id": cid, "task_id": str(row.get("task_id") or c.get("task_id")), "failure_class": fclass}
        words = content_tokens(f"{c['cue']} {c['procedure']}")
        cue_words = content_tokens(str(c["cue"]))
        if fclass == "passed" and not row.get("cites_failed_check"):
            decisions[cid] = {**base, "decision": "reject", "reason": "passed run without a caught mistake"}
            continue
        if standing and words and len(words & standing) / len(words) >= policy.standing_containment:
            decisions[cid] = {**base, "decision": "reject", "reason": "restates standing instructions"}
            continue
        match = next((lid for lid, lw, lc in lessons if _similar(words, cue_words, lw, lc, policy)), None)
        if match is not None:
            decisions[cid] = {**base, "decision": "support", "reason": "matches an active lesson", "target": match}
            continue
        pool.append(_Cand(row, cid, base["task_id"], i, words, cue_words, fclass in FAILURE_DERIVED))
    # Single-link clusters of the remaining candidates.
    clusters: list[list[_Cand]] = []
    for cand in pool:
        hits = [cl for cl in clusters if any(_similar(cand.words, cand.cue_words, o.words, o.cue_words, policy) for o in cl)]
        merged = [cand] + [m for cl in hits for m in cl]
        clusters = [cl for cl in clusters if cl not in hits] + [sorted(merged, key=lambda x: x.order)]
    clusters.sort(key=lambda cl: (-len({m.task_id for m in cl}), not any(m.failure_derived for m in cl), cl[0].order))
    for rank, cl in enumerate(clusters):
        tasks = len({m.task_id for m in cl})
        rep = next((m for m in cl if m.failure_derived), cl[0])
        for m in cl:
            base = {"candidate_id": m.cid, "task_id": m.task_id, "failure_class": str(m.row.get("failure_class") or "unknown"),
                    "support_tasks": tasks}
            if rank >= policy.max_per_block:
                decisions[m.cid] = {**base, "decision": "reject", "reason": f"over the block cap ({policy.max_per_block})"}
            elif m is rep:
                decisions[m.cid] = {**base, "decision": "admit", "reason": "cluster representative"}
            else:
                decisions[m.cid] = {**base, "decision": "support", "reason": "same cluster as an admitted candidate", "target": rep.cid}
    return [decisions[str(r["candidate"]["candidate_id"])] for r in rows]

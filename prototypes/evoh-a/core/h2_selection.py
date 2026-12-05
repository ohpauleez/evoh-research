"""Blind selection and adoption reflection (port of Harness2 `core/selection.py`).

Selection is an agentic, read-only, file-reading session over anonymised COMPLETE candidate
artifacts (`context/candidates/<id>.md`) plus the task and the start-state source. A selector
failure falls back to a delivered incumbent (`base*`) and never raises. Reflection reads the whole
task-local improvement record and distils edit rows plus at most one transferable lesson.

EvoH additions (adapted mode only, §9.4): mandatory T0 gates filter candidates before the model
chooses (forbidden edits, failed compile/regression gate), and each candidate carries its fixed
post-run checks as rendered evidence (`context/candidates/<id>/checks.md`) using Harness2's own
asset-note mechanism.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import random
import re
import shutil
import time
from pathlib import Path
from typing import Mapping, Sequence

from . import h2_context as C
from . import harness_tree as HT
from . import prompts_v2 as P
from .improver_adapter import ImproverProposer, ProposerError
from .records import SelectionRecord
from .substrate_v2 import RunView

_CHOICE = re.compile(r"```choice\s*\n?\s*([A-Za-z0-9_-]+)\s*\n?\s*```", re.S)
_WHY = re.compile(r"<why>(.*?)</why>", re.S)
_EXP = re.compile(r"<experience>(.*?)</experience>", re.S)
_EDITS = re.compile(r"<edits>(.*?)</edits>", re.S)

_DEFAULT_ASSETS_NOTE = (
    "     Rendered evidence for this candidate is in `{anon}/`: {names}. "
    "OPEN THESE -- they show what the artifact actually does when run, "
    "which its source alone does not tell you.\n"
)
_DEFAULT_ASSETS_LINE = (
    "    context/candidates/<id>/     RENDERED EVIDENCE for that candidate "
    "({shown}) -- what the\n"
    "                                artifact actually DOES when run. Source "
    "alone does not show this.\n"
)


@dataclass
class Selection:
    task_id: str
    mode: str
    tag: str
    chosen_id: str = ""
    chosen_label: str = ""
    chosen_run_id: str = ""
    chosen_is_base: bool = False
    why: str = ""
    id_map: dict[str, str] = field(default_factory=dict)
    pool_labels: tuple[str, ...] = ()
    dropped: list[str] = field(default_factory=list)
    filtered_by_t0: list[str] = field(default_factory=list)
    gate_relaxed: bool = False
    n_candidates: int = 0
    ok: bool = False
    fallback: bool = False
    trivial: bool = False
    error: str = ""
    usd: float = 0.0
    experience: dict = field(default_factory=dict)
    committed_at: float = 0.0

    def to_dict(self) -> dict:
        d = dict(self.__dict__)
        d["pool_labels"] = list(self.pool_labels)
        return d

    def to_record(self) -> SelectionRecord:
        return SelectionRecord(
            selection_id=f"sel:{self.task_id}:{self.tag}",
            task_id=self.task_id,
            mode=self.mode,
            pool_labels=tuple(self.pool_labels),
            eligible_labels=tuple(sorted(self.id_map.values())),
            filtered_by_t0=tuple(sorted(self.filtered_by_t0 + self.dropped)),
            chosen_label=self.chosen_label,
            chosen_run_id=self.chosen_run_id,
            chosen_is_incumbent=self.chosen_is_base,
            id_map=dict(self.id_map),
            decision_evidence=self.why or self.error,
            committed_at=self.committed_at,
        )


def assign_ids(labels: Sequence[str], *, task_id: str, k: int, mode: str) -> dict[str, str]:
    """anon id -> label, by canonical sort then a seeded shuffle: stable across reruns."""
    seed = int(hashlib.sha1(f"{task_id}|{k}|{mode}".encode()).hexdigest()[:12], 16)
    ordered = sorted(labels)
    random.Random(seed).shuffle(ordered)
    return {_anon_id(i): lbl for i, lbl in enumerate(ordered)}


def _anon_id(index: int) -> str:
    out = ""
    n = int(index) + 1
    while n:
        n, rem = divmod(n - 1, 26)
        out = chr(ord("A") + rem) + out
    return out


def _is_base(label: str) -> bool:
    return label.startswith("base")


def _render_pool(
    candidates: Mapping[str, RunView], sel: Selection, *, t0_gate: bool
) -> tuple[dict[str, RunView], dict[str, str]]:
    """Drop non-answers (and, in adapted mode, T0-gate failures) before anonymising."""
    delivered: dict[str, RunView] = {}
    for lbl, rv in candidates.items():
        text = C.produced_text(rv)
        if not (rv.ok and rv.delivered) or text.startswith("(no deliverable"):
            sel.dropped.append(lbl)
            continue
        delivered[lbl] = rv
    pool = dict(delivered)
    if t0_gate:
        gated = {
            lbl: rv
            for lbl, rv in delivered.items()
            if not rv.forbidden_edit_flags and rv.t0_mandatory_passed is not False
        }
        sel.filtered_by_t0 = sorted(set(delivered) - set(gated))
        if gated:
            pool = gated
        elif delivered:
            sel.gate_relaxed = True
    return pool, {lbl: C.produced_text(rv) for lbl, rv in pool.items()}


def _fallback(sel: Selection, pool: Mapping[str, RunView], pool_kind: str, exc: Exception) -> bool:
    base = sorted(label for label in pool if _is_base(label))
    if base:
        sel.chosen_label = base[0]
    elif pool_kind == "finals" and pool:
        sel.chosen_label = sorted(pool)[0]
    else:
        sel.error = str(exc)[:350] + "; no delivered base artifact was available for a neutral fallback"
        return False
    sel.chosen_id = next((a for a, label in sel.id_map.items() if label == sel.chosen_label), "")
    sel.fallback = True
    sel.error = str(exc)[:400]
    return True


def _persist(sel: Selection, root: Path, run_dir: str) -> None:
    rec = sel.to_dict()
    rec["chosen_run_dir"] = run_dir
    root.mkdir(parents=True, exist_ok=True)
    (root / "selection.json").write_text(json.dumps(rec, indent=2, default=str), encoding="utf-8")


def run_selection(
    *,
    task_id: str,
    mode: str,
    tag: str,
    k: int,
    candidates: Mapping[str, RunView],
    task_prompt: str,
    source_dir: Path | None,
    proposer: ImproverProposer,
    work_dir: Path,
    pool_kind: str,
    t0_evidence: bool,
    extra_evidence: Mapping[str, Mapping[str, str]] | None = None,
) -> Selection:
    """Pick one output. Failures fall back to a delivered base and never raise.

    `extra_evidence` (EvoH, adapted mode) maps a candidate label to additional rendered evidence
    files placed beside its `checks.md`, e.g. `probe.md` from symptom-reproduction probes.
    """
    sel = Selection(task_id=task_id, mode=mode, tag=tag, pool_labels=tuple(sorted(candidates)))
    pool, artifacts = _render_pool(candidates, sel, t0_gate=t0_evidence)
    sel.n_candidates = len(pool)
    root = Path(work_dir) / "selection" / tag
    if not pool:
        sel.error = "no candidate produced an artifact"
        sel.committed_at = time.time()
        _persist(sel, root, "")
        return sel

    sel.id_map = assign_ids(list(pool), task_id=task_id, k=k, mode=f"{mode}:{tag}")
    if len(pool) == 1:
        label = next(iter(pool))
        sel.ok = True
        sel.trivial = True
        sel.chosen_id = "A"
        sel.chosen_label = label
        sel.id_map = {"A": label}
        sel.chosen_run_id = pool[label].run_id
        sel.chosen_is_base = _is_base(label)
        sel.why = "trivial pool: a single eligible candidate; delivered without a selector session"
        sel.committed_at = time.time()
        shutil.rmtree(root, ignore_errors=True)
        _persist(sel, root, str(pool[label].run_dir))
        return sel

    shutil.rmtree(root, ignore_errors=True)
    root.mkdir(parents=True, exist_ok=True)
    (root / "task.md").write_text(task_prompt, encoding="utf-8")
    C.copy_source(source_dir, root)
    cand_dir = root / "candidates"
    cand_dir.mkdir(exist_ok=True)
    asset_names: set[str] = set()
    for anon, lbl in sel.id_map.items():
        text = artifacts[lbl]
        note = ""
        if t0_evidence:
            adir = cand_dir / anon
            adir.mkdir(parents=True, exist_ok=True)
            rv = pool[lbl]
            body = rv.t0_checks_md.strip() or f"mandatory_passed={rv.t0_mandatory_passed}\n{rv.t0_summary}"
            (adir / "checks.md").write_text(f"# Post-run checks\n\n{body}\n", encoding="utf-8")
            names = ["checks.md"]
            for fname, text in sorted(((extra_evidence or {}).get(lbl) or {}).items()):
                (adir / fname).write_text(text, encoding="utf-8")
                names.append(fname)
            note = _DEFAULT_ASSETS_NOTE.format(anon=anon, names=", ".join(names))
            asset_names.update(names)
        header = (
            f"<!-- candidate {anon}: {len(text):,} chars, {text.count(chr(10)) + 1:,} lines. "
            f"COMPLETE -- nothing trimmed. Navigate with grep/offsets; evaluating a "
            f"candidate means opening the part that determines whether it works.\n"
            f"{note}-->\n"
        )
        (cand_dir / f"{anon}.md").write_text(header + text, encoding="utf-8")

    ids = ", ".join(sorted(sel.id_map))
    shown = ", ".join(sorted(asset_names))
    a_line = _DEFAULT_ASSETS_LINE.format(shown=shown) if asset_names else ""
    a_evid = f"context/candidates/<id>/        rendered evidence per candidate: {shown}\n" if asset_names else ""
    mission = "\n\n".join(
        [
            P.select_job(len(pool), pool_kind=pool_kind, assets_note=a_line),
            "# YOUR EVIDENCE\n\nIt is on disk. Read it -- do not answer from this message alone.\n\n"
            "context/task.md                 the instructions\n"
            "context/source/                 task source materials, when supplied\n"
            f"context/candidates/<id>.md      one file per candidate: {ids}\n"
            + a_evid
            + (
                "\nOpen every candidate before choosing"
                + (", INCLUDING the rendered evidence in its directory" if asset_names else "")
                + f". Choose exactly one of: {ids}."
            ),
        ]
    )
    C.assert_no_grader_verdicts(root)

    try:
        reply = proposer.call(
            mission, root, f"select.{tag}", role="selector", read_only_workspace=True, task_id=task_id
        )
        sel.usd += reply.cost_usd or 0.0
        if not reply.ok:
            raise ValueError(reply.error or "empty selector reply")
        m = _CHOICE.search(reply.text)
        if not m:
            raise ValueError("no ```choice block in the reply")
        anon = m.group(1).strip()
        if anon not in sel.id_map:
            raise ValueError(f"chose {anon!r}, which is not one of {ids}")
        w = _WHY.search(reply.text)
        sel.why = (w.group(1).strip() if w else "")[:2000]
        sel.chosen_id = anon
        sel.chosen_label = sel.id_map[anon]
        sel.ok = True
    except (ProposerError, ValueError) as exc:
        if isinstance(exc, ProposerError):
            sel.usd += exc.cost_usd
        if not _fallback(sel, pool, pool_kind, exc):
            sel.committed_at = time.time()
            _persist(sel, root, "")
            return sel

    sel.chosen_run_id = pool[sel.chosen_label].run_id
    sel.chosen_is_base = _is_base(sel.chosen_label)
    sel.committed_at = time.time()
    _persist(sel, root, str(pool[sel.chosen_label].run_dir))
    return sel


def reflect_adoption(
    *,
    task_id: str,
    mode: str,
    sel: Selection,
    candidates: Mapping[str, RunView],
    trees: Mapping[str, HT.Tree],
    base_tree: HT.Tree,
    task_prompt: str,
    source_dir: Path | None,
    proposer: ImproverProposer,
    work_dir: Path,
    decisions: Mapping[str, str] | None = None,
    analysis: Mapping[str, str] | None = None,
    lessons_md: str | None = None,
) -> dict:
    """Learn from harness edits, decisions, trajectories and deliverables after adoption."""
    chosen = candidates.get(sel.chosen_label)
    if not sel.ok or chosen is None:
        return {}
    adapted = mode == P.MODE_ADAPTED
    root = Path(work_dir) / "reflection" / sel.tag
    evidence = C.build(
        root,
        task_id=task_id,
        task_prompt=task_prompt,
        rollouts=list(candidates.values()),
        harness_tree=dict(trees.get(sel.chosen_label, base_tree)),
        pool=[
            (label, dict(trees.get(label, base_tree)), rollout)
            for label, rollout in candidates.items()
            if not _is_base(label)
        ],
        decisions=decisions,
        source_dir=source_dir,
        checks=adapted,
        analysis=analysis if adapted else None,
        lessons_md=lessons_md if adapted else None,
    )
    HT.write_tree(HT.OPENCODE_V2_SURFACE, base_tree, root / "base_harness", stubs=False)
    (root / "adoption.json").write_text(
        json.dumps({"chosen_label": sel.chosen_label, "candidate_ids": sel.id_map, "reason": sel.why}, indent=2)
        + "\n",
        encoding="utf-8",
    )
    C.assert_no_leak_paths(root, C.LEAK_GLOBS)
    C.assert_no_grader_verdicts(root)
    mission = "\n\n".join(
        [
            P.experience_job(mode=mode, has_lessons=adapted and lessons_md is not None),
            "# WHAT HAPPENED\n\n"
            f"Harness {sel.chosen_label} was adopted. The selection reasoning was:\n\n{sel.why}\n\n"
            "context/adoption.json maps any anonymous IDs in that reasoning to rollout labels. "
            "Compare context/harness/ with context/base_harness/ and the candidates in "
            "context/pool/. Read the decisions and execution contrasts before writing.\n\n" + evidence.layout,
        ]
    )
    try:
        reply = proposer.call(
            mission, root, f"experience.{sel.tag}", role="reflector", read_only_workspace=True, task_id=task_id
        )
    except ProposerError as exc:
        sel.usd += exc.cost_usd
        return {}
    sel.usd += reply.cost_usd or 0.0
    edits = _EDITS.search(reply.text)
    if edits:
        (root / "edits.md").write_text(edits.group(1).strip() + "\n", encoding="utf-8")
    out: dict = {"raw": reply.text}
    m = _EXP.search(reply.text)
    if m:
        for line in m.group(1).strip().splitlines():
            if ":" in line:
                key, _, val = line.partition(":")
                key = key.strip().lower()
                if key in ("cue", "lesson", "evidence", "confidence"):
                    out[key] = val.strip()
    if edits:
        out["edits"] = edits.group(1).strip()
    if not all(out.get(key) for key in ("cue", "lesson", "evidence")):
        sel.experience = {k: v for k, v in out.items() if k in ("edits", "raw")}
        return sel.experience
    C.assert_tree_has_no_grader_verdicts({"EXPERIENCE.md": json.dumps(out)})
    sel.experience = out
    return out

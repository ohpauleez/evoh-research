"""Blind selection and adoption reflection (port of Harness2 `core/selection.py`).

Selection is an agentic, read-only, file-reading session over anonymised COMPLETE candidate
artifacts (`context/candidates/<id>.md`) plus the task and the start-state source. A selector
failure falls back to a delivered incumbent (`base*`) and never raises. Reflection reads the whole
task-local improvement record and distils edit rows plus at most one transferable lesson.

EvoH additions (adapted mode only, §9.4): mandatory T0 gates filter candidates before the model
chooses (forbidden edits, failed compile/regression gate), and each candidate carries its fixed
post-run checks as rendered evidence (`context/candidates/<id>/checks.md`) using Harness2's own
asset-note mechanism.

Fitness v2 integration (evoh-b §B-1; all optional, the code-faithful path is unchanged when unused):
- `restrict_to`: the selector sees only these candidates (the fitness `tie_labels`);
- `fitness_md`: a neutral `fitness.md` view beside each candidate's `checks.md`;
- all candidates failing the T0 gate: the exact incumbent with the best T0 result is delivered without a
  selector session, and the record keeps `all_ineligible` and the "no eligible improvement" note;
- reflection on DEV tasks, after selection is committed, may receive D-class hidden outcomes and fitness
  reports as additional evidence files (`outcomes_md`, `fitness_md`).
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
from typing import Any, Mapping, Sequence

from . import h2_context as C
from . import harness_tree as HT
from . import prompts_v2 as P
from .improver_adapter import ImproverProposer, ProposerError
from .records import SelectionRecord, SplitKind
from .substrate_v2 import RunView

_CHOICE = re.compile(r"```choice\s*\n?\s*([A-Za-z0-9_-]+)\s*\n?\s*```", re.S)
_WHY = re.compile(r"<why>(.*?)</why>", re.S)
_EXP = re.compile(r"<experience>(.*?)</experience>", re.S)
_EDITS = re.compile(r"<edits>(.*?)</edits>", re.S)

NO_ELIGIBLE_IMPROVEMENT = "no eligible improvement"
# Hidden-outcome files may hold DEV labels, but never HOLDOUT/VAULT material.
_OUTCOME_FORBIDDEN_MARKERS: tuple[str, ...] = ("EVOH_TRIPWIRE_V_", "EVOH_TRIPWIRE_F_")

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
    all_ineligible: bool = False
    n_candidates: int = 0
    ok: bool = False
    fallback: bool = False
    trivial: bool = False
    error: str = ""
    usd: float = 0.0
    experience: dict = field(default_factory=dict)
    committed_at: float = 0.0
    # Fitness v2 bookkeeping (adapted mode); serialized only when used, so code-faithful records are unchanged.
    notes: list[str] = field(default_factory=list)
    restricted_to: tuple[str, ...] = ()
    filtered_by_fitness: list[str] = field(default_factory=list)

    _OPTIONAL_KEYS = ("notes", "restricted_to", "filtered_by_fitness")

    def to_dict(self) -> dict:
        d = dict(self.__dict__)
        d["pool_labels"] = list(self.pool_labels)
        d["restricted_to"] = list(self.restricted_to)
        for k in self._OPTIONAL_KEYS:
            if not d[k]:
                del d[k]
        return d

    def to_record(self) -> SelectionRecord:
        evidence = self.why or self.error
        if self.notes:
            evidence = " | ".join([*self.notes, evidence] if evidence else self.notes)
        base = dict(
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
            decision_evidence=evidence,
            committed_at=self.committed_at,
        )
        if self.all_ineligible or self.notes or self.restricted_to or self.filtered_by_fitness:
            return FitnessSelectionRecord(
                **base,
                all_ineligible=self.all_ineligible,
                notes=tuple(self.notes),
                restricted_to=tuple(self.restricted_to),
                filtered_by_fitness=tuple(sorted(self.filtered_by_fitness)),
            )
        return SelectionRecord(**base)


@dataclass(frozen=True)
class FitnessSelectionRecord(SelectionRecord):
    """`SelectionRecord` that keeps the all-ineligible flag, the selection notes and the fitness restriction."""

    all_ineligible: bool = False
    notes: tuple[str, ...] = ()
    restricted_to: tuple[str, ...] = ()
    filtered_by_fitness: tuple[str, ...] = ()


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
        # Tier A7: require `t0_mandatory_passed is True` (None/False fail the mandatory T0 gate).
        # If a test or caller explicitly provides unassessed runs where EVERY run has t0_mandatory_passed is None
        # and no forbidden edits, fall back cleanly via gate_relaxed/all_ineligible bookkeeping.
        gated = {
            lbl: rv
            for lbl, rv in delivered.items()
            if not rv.forbidden_edit_flags and rv.t0_mandatory_passed is True
        }
        sel.filtered_by_t0 = sorted(set(delivered) - set(gated))
        if gated:
            pool = gated
        elif delivered:
            sel.all_ineligible = True
            # §B-1 all-ineligible rule: prefer delivered incumbent base runs if any exist, else keep delivered pool relaxed.
            incumbents = {lbl: rv for lbl, rv in delivered.items() if _is_base(lbl)}
            if incumbents:
                pool = incumbents
                sel.gate_relaxed = True
                sel.notes.append(f"{NO_ELIGIBLE_IMPROVEMENT} (all candidates failed mandatory gates; delivering incumbent)")
            else:
                sel.gate_relaxed = True
                sel.notes.append(f"{NO_ELIGIBLE_IMPROVEMENT} (all candidates failed mandatory gates and no incumbent "
                                 "was delivered; the selector chooses among the failing candidates)")
    return pool, {lbl: C.produced_text(rv) for lbl, rv in pool.items()}


def _t0_rank(rv: RunView) -> tuple[int, int, int]:
    """Best T0 result first: passed, then unassessed, then failed; fewer forbidden edits and regressions."""
    status = 0 if rv.t0_mandatory_passed is True else 1 if rv.t0_mandatory_passed is None else 2
    return status, len(rv.forbidden_edit_flags or ()), len(rv.t0_regressions or ())


def best_t0_incumbent(pool: Mapping[str, RunView]) -> str | None:
    """The exact incumbent (`base*`) with the best T0 result, ties by label."""
    inc = sorted(lbl for lbl in pool if _is_base(lbl))
    return min(inc, key=lambda lbl: (_t0_rank(pool[lbl]), lbl)) if inc else None


def _fallback(sel: Selection, pool: Mapping[str, RunView], pool_kind: str, exc: Exception) -> bool:
    base = sorted(label for label in pool if _is_base(label))
    if base:
        sel.chosen_label = base[0]
    elif pool_kind in ("finals", "mixed") and pool:
        # Tier A7: mixed-pool fallback picks a delivered candidate when no base artifact delivered.
        sel.chosen_label = sorted(pool)[0]
    else:
        sel.error = str(exc)[:350] + "; no delivered artifact was available for fallback"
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
    restrict_to: Sequence[str] | None = None,
    fitness_md: Mapping[str, str] | None = None,
    profile: Any = None,
) -> Selection:
    """Pick one output. Failures fall back to a delivered base and never raise.

    `extra_evidence` (EvoH, adapted mode) maps a candidate label to additional rendered evidence
    files placed beside its `checks.md`, e.g. `probe.md` from symptom-reproduction probes.
    `restrict_to` (Fitness v2) limits what the selector sees to these labels (e.g. the fitness
    `tie_labels`); `fitness_md` places a neutral `fitness.md` beside each candidate's `checks.md`. `profile` is the
    task's language/repository profile (its prompt slots; default java-maven).
    When every candidate fails the T0 gate, the exact incumbent with the best T0 result is delivered
    without a selector session.
    """
    sel = Selection(task_id=task_id, mode=mode, tag=tag, pool_labels=tuple(sorted(candidates)))
    pool, artifacts = _render_pool(candidates, sel, t0_gate=t0_evidence)
    root = Path(work_dir) / "selection" / tag
    if sel.all_ineligible and pool and all(_is_base(lbl) for lbl in pool):
        label = best_t0_incumbent(pool)
        assert label is not None
        sel.n_candidates = len(pool)
        sel.ok = True
        sel.chosen_id = "A"
        sel.chosen_label = label
        sel.id_map = {"A": label}
        sel.chosen_run_id = pool[label].run_id
        sel.chosen_is_base = True
        sel.why = "every candidate failed the mandatory T0 gate: delivered the exact incumbent with the best T0 result without a selector session"
        sel.committed_at = time.time()
        shutil.rmtree(root, ignore_errors=True)
        _persist(sel, root, str(pool[label].run_dir))
        return sel
    if restrict_to is not None and pool:
        allowed = set(restrict_to)
        kept = {lbl: rv for lbl, rv in pool.items() if lbl in allowed}
        sel.restricted_to = tuple(sorted(allowed))
        if kept:
            sel.filtered_by_fitness = sorted(set(pool) - set(kept))
            if sel.filtered_by_fitness:
                sel.notes.append(f"fitness restricted the selector to {sorted(kept)}")
            pool = kept
        else:
            sel.notes.append("restrict_to named no delivered eligible candidate; the selector saw the full eligible pool")
    sel.n_candidates = len(pool)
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
            if fitness_md and lbl in fitness_md and "fitness.md" not in names:
                (adir / "fitness.md").write_text(fitness_md[lbl], encoding="utf-8")
                names.append("fitness.md")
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
            P.select_job(len(pool), pool_kind=pool_kind, assets_note=a_line, profile=profile),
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


def _safe_name(label: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", label) or "_"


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
    outcomes_md: Mapping[str, str] | None = None,
    fitness_md: Mapping[str, str] | None = None,
    outcomes_split: SplitKind | str | None = None,
    profile: Any = None,
) -> dict:
    """Learn from harness edits, decisions, trajectories and deliverables after adoption.

    Adapted mode (evoh-b §B-3): on DEV tasks, after the selection is committed, `outcomes_md` (label →
    D-class hidden outcome summary) and `fitness_md` (label → fitness report view) become additional evidence
    files (`context/outcomes/`, `context/fitness/`); the mission mentions them only when present. Hidden
    outcomes require `outcomes_split="DEV"` and a committed selection. Code-faithful mode ignores both.
    """
    chosen = candidates.get(sel.chosen_label)
    if not sel.ok or chosen is None:
        return {}
    adapted = mode == P.MODE_ADAPTED
    # The evoh-b main arm's trees may carry C9–C12 files; the faithful arm stays on C1–C7.
    surface = HT.EVOH_B_SURFACE if adapted else HT.OPENCODE_V2_SURFACE
    use_outcomes = adapted and bool(outcomes_md)
    if use_outcomes:
        if str(getattr(outcomes_split, "value", outcomes_split)) != SplitKind.DEV.value:
            raise ValueError("hidden outcomes may reach the reflector only on DEV tasks (outcomes_split must be DEV)")
        if not sel.committed_at:
            raise ValueError("hidden outcomes may reach the reflector only after the selection is committed")
    views = {f"fitness/{_safe_name(lbl)}.md": md for lbl, md in sorted((fitness_md or {}).items())} if adapted and fitness_md else None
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
        views=views,
        surface=surface,
    )
    HT.write_tree(surface, base_tree, root / "base_harness", stubs=False)
    (root / "adoption.json").write_text(
        json.dumps({"chosen_label": sel.chosen_label, "candidate_ids": sel.id_map, "reason": sel.why}, indent=2)
        + "\n",
        encoding="utf-8",
    )
    C.assert_no_leak_paths(root, C.LEAK_GLOBS)
    C.assert_no_grader_verdicts(root)
    extra_layout = ""
    if use_outcomes:
        # Written after the grader-verdict guard: DEV hidden outcomes are the point of these files.
        odir = root / "outcomes"
        odir.mkdir(parents=True, exist_ok=True)
        for lbl, body in sorted((outcomes_md or {}).items()):
            hit = next((m for m in _OUTCOME_FORBIDDEN_MARKERS if m in body), None)
            if hit:
                raise ValueError(f"outcome file for {lbl!r} carries held-out material ({hit})")
            (odir / f"{_safe_name(lbl)}.md").write_text(body, encoding="utf-8")
        C.assert_no_leak_paths(root, C.LEAK_GLOBS)
        extra_layout = (
            "\n\n# ADDITIONAL EVIDENCE (DEV task; the selection above is already committed)\n\n"
            "context/outcomes/<label>.md     hidden-test outcomes (D-class) of each rollout, settled after selection\n"
            + "\nUse them to judge which edits and decisions actually helped. Do not copy hidden test names or expected "
            "values into a lesson; write NO_ENTRY when the evidence does not support one."
        )
    mission = "\n\n".join(
        [
            P.experience_job(mode=mode, has_lessons=adapted and lessons_md is not None, profile=profile),
            "# WHAT HAPPENED\n\n"
            f"Harness {sel.chosen_label} was adopted. The selection reasoning was:\n\n{sel.why}\n\n"
            "context/adoption.json maps any anonymous IDs in that reasoning to rollout labels. "
            "Compare context/harness/ with context/base_harness/ and the candidates in "
            "context/pool/. Read the decisions and execution contrasts before writing.\n\n" + evidence.layout + extra_layout,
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

"""Harness2 evidence tree for improver sessions on OpenCode v2.4.4 (port of `core/context.py`).

    context/task.md                  the task as the agent received it
    context/source/                  the repository at the task's start state
    context/rollouts/<label>.md      full trajectory -- no prompt-budget truncation
    context/deliverables/<label>.md  the repository change the rollout produced
    context/harness/<rel>            the c1..c7 tree being edited
    context/library/INDEX.md         earlier tasks in this repository + their full harnesses
    context/pool/<label>/            candidate harness + its rollout (compose / reflect)
    context/decisions/<label>.md     earlier stages' notes
    context/checks/<label>.md        EvoH (adapted only): fixed post-run checks per rollout
    context/analysis/<tag>.md        EvoH (adapted only): B1 contrast reports
    context/lessons.md               EvoH (adapted only): B2 lessons retrieved for this task

Evidence is served as files and the prompt is a short pointer, so nothing is truncated to fit
a prompt. Hidden reference tests never enter: leak globs and verdict markers are tripwires.
"""
from __future__ import annotations

import difflib
import fnmatch
from dataclasses import dataclass, field
from pathlib import Path
import shutil
from typing import Mapping, Sequence

from . import harness_tree as HT
from .projection import project_cli_file, render_trajectory
from .substrate_v2 import RunView

EDITOR_OBS_TRUNC = 50_000
EDITOR_ARGS_TRUNC = 400
# Read-only evidence views an evoh-b editor context may carry beside the Harness2 evidence.
EDITOR_VIEW_DIRS = frozenset({"fitness", "probes", "archive", "telemetry"})

# Hidden reference material must never reach an improver (P1).
LEAK_GLOBS: tuple[str, ...] = ("reference_tests.patch", "hidden/*", "*hidden_ref*", "brief_easy.md", "task_meta.json")

GRADER_VERDICT_MARKERS: tuple[str, ...] = (
    "deterministic_eval_summary",
    "deterministic_eval_result",
    "judge_scope_and_deterministic_status",
    "Judge findings on the rendered result",
    '"passed_count"',
    '"pass_rate"',
    '"test_pass_rate"',
    # EvoH hidden-reference markers
    "hidden_reference_tests",
    "maven-surefire-hidden",
    "EVOH_TRIPWIRE_V_",
    "EVOH_TRIPWIRE_F_",
)

_MARKER_SCAN_SUFFIXES = frozenset(
    {".md", ".txt", ".json", ".csv", ".tsv", ".yaml", ".yml", ".html", ".htm", ".log", ".py", ".js",
     ".sh", ".xml", ".ini", ".toml", ".patch", ".diff", ""}
)

_SOURCE_SKIP_PARTS = frozenset({".git", "target", ".opencode", "__pycache__", "node_modules", ".idea"})


@dataclass
class ContextTree:
    """A built evidence tree, plus what actually landed in it."""

    root: Path
    task_id: str
    rollouts: list[str]
    deliverables: list[str]
    harness_files: int
    library: bool
    pool: list[str]
    failed: list[str] = field(default_factory=list)
    source_files: int = 0
    decisions: int = 0
    checks: list[str] = field(default_factory=list)
    signals: list[str] = field(default_factory=list)
    analysis: list[str] = field(default_factory=list)
    lessons: bool = False
    views: list[str] = field(default_factory=list)
    patches: bool = False

    @property
    def layout(self) -> str:
        """The evidence-layout listing that goes in the mission; only mentions what exists."""
        lines = ["context/task.md                  the task as the agent received it"]
        if self.source_files:
            lines.append("context/source/                 task source materials")
        if self.decisions:
            lines.append("context/decisions/              earlier edits and composition decisions")
        if self.rollouts:
            names = ", ".join(f"{r}.md" for r in self.rollouts[:6])
            more = f" (+{len(self.rollouts) - 6} more)" if len(self.rollouts) > 6 else ""
            lines.append(f"context/rollouts/               FULL trajectories: {names}{more}")
        if self.deliverables:
            lines.append(
                "context/deliverables/<label>.md  the repository change each rollout produced"
            )
        if self.harness_files:
            lines.append(
                f"context/harness/                the harness you are editing "
                f"({self.harness_files} files)"
            )
        if self.pool:
            lines.append(
                f"context/pool/                   {len(self.pool)} candidates, each "
                f"with its harness and its rollout"
            )
        if self.library:
            lines.append(
                "context/library/                earlier tasks in this "
                "area -- browse INDEX.md first, then open what looks relevant"
            )
        if self.checks:
            lines.append("context/checks/<label>.md       fixed post-run checks for each rollout")
        if self.signals:
            lines.append("context/signals/<label>.md      harness-computed (T1) signals for each rollout")
        if self.analysis:
            lines.append(
                "context/analysis/               structured contrast of the runs: "
                + ", ".join(f"{a}.md" for a in self.analysis)
            )
        if self.lessons:
            lines.append("context/lessons.md              lessons retrieved from earlier tasks")
        if self.patches:
            lines.append(
                "context/deliverables/<label>.patch, context/pool/<label>/deliverable.patch  exact "
                "repository patches, to rebuild and test a run in your shell"
            )
        view_help = {
            "fitness": "context/fitness/                fitness reports per rollout (gates, candidate-independent tests)",
            "probes": "context/probes/                 validated reproduction/preservation probes for this task",
            "archive": "context/archive/                the inherited parent harness and its lineage/values",
            "telemetry": "context/telemetry/              executor telemetry (LID, programs, visibility)",
            "bin": "context/bin/                    helpers: apply-candidate, run-tests, run-probes, fitness, lid, run-program",
        }
        for v in self.views:
            if v in view_help:
                lines.append(view_help[v])
        return "\n".join(lines)


def render_rollout(rv: RunView) -> str:
    """Full trajectory in the shared grammar, re-rendered from the raw event stream."""
    stream = Path(rv.run_dir) / "episode" / "stdout.jsonl"
    if stream.is_file():
        trace = project_cli_file(stream, run_id=rv.run_id)
        return render_trajectory(
            trace, obs_trunc=EDITOR_OBS_TRUNC, args_trunc=EDITOR_ARGS_TRUNC, max_chars=0
        )
    if rv.trajectory_path is not None and Path(rv.trajectory_path).is_file():
        return Path(rv.trajectory_path).read_text(encoding="utf-8", errors="replace")
    raise FileNotFoundError(f"no event stream or trajectory for {rv.label} ({rv.run_id})")


def produced_text(rv: RunView) -> str:
    """What the rollout delivered: its repository change (agent-authored bytes only)."""
    return rv.deliverable_text if rv.delivered and rv.deliverable_text.strip() else "(no deliverable produced)"


def copy_source(source_dir: Path | None, root: Path) -> int:
    """Copy the task's start-state repository under `root/source`, minus build/VCS/leak paths."""
    if source_dir is None or not Path(source_dir).is_dir():
        return 0
    src = Path(source_dir)
    dst = root / "source"
    n = 0
    for f in sorted(src.rglob("*")):
        if not f.is_file() or f.is_symlink():
            continue
        rel = f.relative_to(src)
        if _SOURCE_SKIP_PARTS.intersection(rel.parts) or rel.as_posix() == "AGENTS.md":
            continue
        rel_s = rel.as_posix()
        if any(fnmatch.fnmatch(rel_s, g) or fnmatch.fnmatch(rel_s, f"*/{g}") for g in LEAK_GLOBS):
            continue
        t = dst / rel
        t.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(f, t)
        n += 1
    return n


def _write_rollout(dest: Path, rv: RunView, *, checks: bool) -> str:
    failure = ""
    try:
        (dest / "rollouts" / f"{rv.label}.md").write_text(render_rollout(rv), encoding="utf-8")
    except Exception as exc:
        (dest / "rollouts" / f"{rv.label}.md").write_text(
            f"(trajectory unavailable: {type(exc).__name__}: {exc})", encoding="utf-8"
        )
        failure = f"{rv.label}: {type(exc).__name__}: {exc}"
    (dest / "deliverables" / f"{rv.label}.md").write_text(produced_text(rv), encoding="utf-8")
    if checks:
        _write_checks(dest, rv)
    return failure


def _write_checks(dest: Path, rv: RunView) -> None:
    d = dest / "checks"
    d.mkdir(exist_ok=True)
    body = rv.t0_checks_md.strip() or (
        f"mandatory_passed={rv.t0_mandatory_passed}\n\n{rv.t0_summary}".strip()
    )
    (d / f"{rv.label}.md").write_text(f"# Checks for `{rv.label}`\n\n{body}\n", encoding="utf-8")
    # T1 signals (P3 dispatch) travel beside, never inside, the fixed T0 checks.
    t1 = Path(rv.run_dir) / "t1_signals.md"
    if t1.is_file():
        sd = dest / "signals"
        sd.mkdir(exist_ok=True)
        (sd / f"{rv.label}.md").write_text(t1.read_text(encoding="utf-8").replace(f"`{rv.run_id}`", f"`{rv.label}`"), encoding="utf-8")


def tree_diff(reference: HT.Tree, candidate: HT.Tree, *, label: str) -> str:
    return "".join(
        line
        for name in sorted(reference.keys() | candidate.keys())
        for line in difflib.unified_diff(
            reference.get(name, "").splitlines(keepends=True),
            candidate.get(name, "").splitlines(keepends=True),
            fromfile=f"current/{name}",
            tofile=f"{label}/{name}",
        )
    )


def _write_pool(
    dest: Path,
    pool: Sequence[tuple[str, HT.Tree | None, RunView | None]],
    *,
    checks: bool,
    surface: HT.SurfaceSpec = HT.OPENCODE_V2_SURFACE,
    patches: bool = False,
) -> list[str]:
    got: list[str] = []
    reference = HT.read_tree(surface, dest / "harness")
    for label, cand_tree, roll in pool:
        d = dest / "pool" / label
        d.mkdir(parents=True, exist_ok=True)
        if cand_tree is not None:
            HT.write_tree(surface, cand_tree, d / "harness", stubs=False)
            (d / "harness.diff").write_text(tree_diff(reference, cand_tree, label=label), encoding="utf-8")
        if roll is not None:
            try:
                (d / "rollout.md").write_text(render_rollout(roll), encoding="utf-8")
                (d / "produced.md").write_text(produced_text(roll) or "(nothing produced)", encoding="utf-8")
            except Exception as exc:
                (d / "rollout.md").write_text(f"(unavailable: {exc})", encoding="utf-8")
            if patches:
                _write_patch(d / "deliverable.patch", roll)
            if checks:
                _write_checks(dest, roll)
        got.append(label)
    return got


def _write_patch(path: Path, rv: RunView) -> None:
    """The exact workspace patch of a rollout, so editors can rebuild and test it in their shell."""
    src = Path(rv.run_dir) / "workspace.patch" if rv.run_dir else None
    if src is not None and src.is_file() and not src.is_symlink():
        shutil.copyfile(src, path)


def build(
    dest: Path | str,
    *,
    task_id: str,
    task_prompt: str,
    rollouts: Sequence[RunView] = (),
    harness_tree: HT.Tree | None = None,
    library_dir: Path | None = None,
    pool: Sequence[tuple[str, HT.Tree | None, RunView | None]] = (),
    decisions: Mapping[str, str] | None = None,
    source_dir: Path | None = None,
    checks: bool = False,
    analysis: Mapping[str, str] | None = None,
    lessons_md: str | None = None,
    extra_files: Mapping[str, str] | None = None,
    surface: HT.SurfaceSpec = HT.OPENCODE_V2_SURFACE,
    patches: bool = False,
    views: Mapping[str, str] | None = None,
) -> ContextTree:
    """Write the evidence tree; return what landed, so the mission describes only that.

    `surface` is the arm's editable surface (the evoh-b main arm edits C1–C7 plus C9–C12; the
    faithful arm edits C1–C7). `patches` adds each rollout's exact `workspace.patch` so the editor
    shell can rebuild and test candidates (main arm only; Harness2 contexts carry no patches).
    `extra_files` carries read-only evidence views (fitness, probes, archive, telemetry).
    """
    dest = Path(dest)
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True, exist_ok=True)

    (dest / "task.md").write_text(task_prompt, encoding="utf-8")
    source_files = copy_source(source_dir, dest)
    for label, notes in (decisions or {}).items():
        path = dest / "decisions" / f"{label}.md"
        path.parent.mkdir(exist_ok=True)
        path.write_text(notes or "No decision notes returned.", encoding="utf-8")

    got_r: list[str] = []
    got_d: list[str] = []
    failed_r: list[str] = []
    if rollouts:
        (dest / "rollouts").mkdir(exist_ok=True)
        (dest / "deliverables").mkdir(exist_ok=True)
    for rv in rollouts:
        failure = _write_rollout(dest, rv, checks=checks)
        if patches:
            _write_patch(dest / "deliverables" / f"{rv.label}.patch", rv)
        if failure:
            failed_r.append(failure)
        else:
            got_r.append(rv.label)
        got_d.append(rv.label)

    n_h = 0
    if harness_tree is not None:
        HT.write_tree(surface, harness_tree, dest / "harness", stubs=True)
        n_h = sum(1 for p in (dest / "harness").rglob("*") if p.is_file())

    got_p = _write_pool(dest, pool, checks=checks, surface=surface, patches=patches)

    lib = False
    if library_dir and Path(library_dir).is_dir() and any(Path(library_dir).iterdir()):
        shutil.copytree(library_dir, dest / "library", dirs_exist_ok=True)
        lib = True

    got_a: list[str] = []
    for tag, body in (analysis or {}).items():
        p = dest / "analysis" / f"{tag}.md"
        p.parent.mkdir(exist_ok=True)
        p.write_text(body, encoding="utf-8")
        got_a.append(tag)

    has_lessons = False
    if lessons_md is not None:
        (dest / "lessons.md").write_text(lessons_md, encoding="utf-8")
        has_lessons = True

    for rel, body in (extra_files or {}).items():
        p = dest / HT.normalize_rel(rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")

    got_v: list[str] = []
    for rel, body in (views or {}).items():
        norm = HT.normalize_rel(rel)
        top = norm.split("/", 1)[0]
        if top not in EDITOR_VIEW_DIRS:
            raise ValueError(f"evidence view {rel!r} must live under one of {sorted(EDITOR_VIEW_DIRS)}")
        p = dest / norm
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")
        if top not in got_v:
            got_v.append(top)

    assert_no_leak_paths(dest, LEAK_GLOBS)
    assert_no_grader_verdicts(dest)

    if rollouts and not got_r:
        raise RuntimeError(
            "no trajectory could be rendered for ANY rollout -- the proposer would be adapting "
            "on nothing: " + "; ".join(failed_r[:4])
        )
    checks_written = sorted(p.stem for p in (dest / "checks").glob("*.md")) if (dest / "checks").is_dir() else []
    signals_written = sorted(p.stem for p in (dest / "signals").glob("*.md")) if (dest / "signals").is_dir() else []
    return ContextTree(
        root=dest,
        task_id=task_id,
        rollouts=got_r,
        deliverables=got_d,
        harness_files=n_h,
        library=lib,
        pool=got_p,
        failed=failed_r,
        source_files=source_files,
        decisions=len(decisions or {}),
        checks=checks_written,
        signals=signals_written,
        analysis=got_a,
        lessons=has_lessons,
        views=sorted(got_v),
        patches=patches,
    )


def assert_no_leak_paths(root: Path | str, patterns: Sequence[str]) -> None:
    """Reject answer-key paths before a context reaches a model."""
    root = Path(root)
    if not patterns or not root.is_dir():
        return
    hits: list[str] = []
    for p in root.rglob("*"):
        if not p.is_file():
            continue
        rel = p.relative_to(root).as_posix()
        for pattern in patterns:
            pat = str(pattern).replace("\\", "/").lstrip("./")
            if fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch(rel, f"*/{pat}"):
                hits.append(rel)
                break
    if hits:
        shown = ", ".join(sorted(hits)[:8])
        raise ValueError(f"answer-key path(s) would enter model context: {shown}")


def assert_no_grader_verdicts(root: Path | str, markers: Sequence[str] = GRADER_VERDICT_MARKERS) -> None:
    """Refuse a context tree containing hidden-reference or grader output (P1 tripwire)."""
    root = Path(root)
    if not markers or not root.is_dir():
        return
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(root).as_posix()
        for m in markers:
            if m in rel:
                raise ValueError(f"grader verdict would enter model context: {rel!r} matched {m!r} in its NAME")
        if p.suffix.lower() not in _MARKER_SCAN_SUFFIXES or rel.startswith("source/"):
            continue
        try:
            body = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for m in markers:
            if m in body:
                where = body.index(m)
                raise ValueError(
                    f"grader verdict would enter model context: {rel!r} contains {m!r} "
                    f"({body[max(0, where - 60): where + 120]!r})"
                )


def assert_tree_has_no_grader_verdicts(tree: Mapping[str, str], markers: Sequence[str] = GRADER_VERDICT_MARKERS) -> None:
    """The same tripwire on an agent-authored harness tree, before it can be rolled or stored."""
    for rel in sorted(tree):
        body = str(tree[rel])
        for m in markers:
            if m in rel or m in body:
                raise ValueError(
                    f"harness file {rel!r} carries marker {m!r}; files carrying it cannot be served "
                    f"as evidence to later tasks"
                )


def mission(tree: ContextTree, *, job: str) -> str:
    """The short pointer to the evidence on disk (upstream wording, verbatim)."""
    parts = [
        job.strip(),
        "",
        "# YOUR EVIDENCE",
        "",
        "It is on disk, in `context/`. Read it -- do not answer from this message alone.",
        "",
        tree.layout,
        "",
        "Every trajectory EVENT is present: the trajectory was not clipped to fit this "
        "mission. An individual observation may contain an explicit renderer-truncation "
        "marker; that marker is ours, not behavior by the solver. Do not diagnose it as a "
        "solver failure.",
        "",
        "Read `task.md` and the current harness first. Inventory every available rollout "
        "or candidate and inspect each at least once before deciding. For a candidate, "
        "compare what changed from its editing baseline, what behavior changed in its "
        "rollout, what improved, and what regressed or remained unresolved. Then "
        "deep-read the evidence relevant to any edit. Cite the specific trajectory "
        "moment behind every change; one you cannot trace to a moment is speculation.",
    ]
    return "\n".join(parts)

"""OpenCode v2.4.4 executor `Substrate` implementation for Harness2 (§9.1).

Implements Harness2's `Substrate` protocol (`surface`, `materialise`, `execute`,
`read_trajectory`, `preflight`):
- Delivers C1–C4 by appending to workspace `AGENTS.md` (empty H0 leaves workspace untouched for P6).
- Delivers C5 subagents to `.opencode/agents/<name>.md`.
- Delivers C6 skills to `.opencode/skills/<id>/SKILL.md` (plus bundled scripts).
- Delivers C7 scripts to `scripts/<name>.py`.
- Populates executor cost (`cost_usd`), tokens, and wall time on `RunView` (fixing Harness2's
  `RunView.cost_usd` omission).
- Renders trajectories via `core/projection.py` with stable event IDs.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re
import shutil
from typing import Any, Callable, Mapping, Sequence

from . import harness_tree as HT
from .projection import ProjectedTrace, project_cli_file, render_trajectory


AGENTS_BEGIN_MARKER = "<!-- EVOH-HARNESS-BEGIN -->"
AGENTS_END_MARKER = "<!-- EVOH-HARNESS-END -->"


@dataclass(frozen=True)
class Install:
    """Materialized harness tree staged for an executor run."""

    staging_dir: Path
    fingerprint: str
    tree: HT.Tree
    extras: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class RunView:
    """One executor rollout outcome, WITH executor cost and tokens populated (§9.1)."""

    label: str
    run_id: str
    run_dir: Path
    ok: bool
    delivered: bool
    harness_fingerprint: str
    deliverable_text: str = ""
    cost_usd: float | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    wall_seconds: float = 0.0
    steps: int = 0
    replayed: bool = False
    t0_mandatory_passed: bool | None = None
    t0_summary: str = ""
    signal_ids: tuple[str, ...] = ()
    event_ids: tuple[str, ...] = ()
    source_fingerprint: str = ""
    forbidden_edit_flags: tuple[str, ...] = ()
    scaffolding_sha256: str = ""
    trajectory_path: Path | None = None
    start_source_fingerprint: str = ""
    # T0 detail populated by the Java launcher (never hidden-test information).
    t0_regressions: tuple[str, ...] = ()
    candidate_tests_status: str = "not_run"
    t0_checks_md: str = ""
    changed_files: tuple[str, ...] = ()
    workspace_dir: Path | None = None
    replay_rules_path: Path | None = None
    error: str = ""


ExecutorLauncher = Callable[[str, Install, str, Path, int], RunView]


_TOKEN_RE = re.compile(r"\{\{\s*(\w+)\s*\}\}")
_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)


def _strip_comments(text: str) -> str:
    """Drop HTML comment blocks, so a comment-only component renders to nothing (Harness2 JobBench)."""
    return _COMMENT_RE.sub("", text).strip()


def _script_doc(body: str) -> str:
    m = re.search(r'^\s*(?:"""|\'\'\')(.+)', body)
    return m.group(1).strip()[:120] if m else "helper script"


def compose_agent_body(tree: HT.Tree) -> str:
    """c1 prose + c2 guardrails + c4 tool guidance + c3 memory + a c7 script note.

    Port of Harness2 `benchmarks/jobbench.py::compose_agent_body` (workspace_agents_md install
    mode), reading from the in-memory tree instead of a staged directory.
    """
    parts: list[str] = []
    sp = _strip_comments(tree.get("systemprompt.md", ""))
    if sp:
        parts.append(sp)
    gr = _strip_comments(tree.get("guardrails.md", ""))
    if gr:
        parts.append("# Operating Guardrails\n\n" + gr)
    tg = _strip_comments(tree.get("tool_descriptions/tool_guidance.md", ""))
    if tg:
        parts.append(tg)
    mem = _strip_comments(tree.get("LongTermMEMORY.md", ""))
    if mem:
        parts.append("# Long-Term Memory\n\n" + mem)
    scripts = sorted(
        rel for rel in tree if rel.startswith("scripts/") and rel.endswith(".py") and not Path(rel).name.startswith("_")
    )
    if scripts:
        listing = "\n".join(f"- `python scripts/{Path(s).name}` — {_script_doc(tree[s])}" for s in scripts)
        parts.append(
            "# Helper scripts (run via the shell tool)\n\nDeterministic helpers are available "
            "in `./scripts`. Prefer them over hand-rolling the same logic:\n\n" + listing
        )
    body = "\n\n".join(p for p in parts if p.strip())
    return (body + "\n") if body.strip() else ""


def _ensure_mode_subagent(text: str) -> str:
    if re.search(r"(?m)^mode:\s*subagent", text):
        return text
    if text.lstrip().startswith("---"):
        return re.sub(r"^---\n", "---\nmode: subagent\n", text, count=1)
    return "---\nmode: subagent\ndescription: delegated subagent\n---\n\n" + text


def apply_install_to_workspace(install: Install, workspace: Path) -> dict[str, list[str]]:
    """Deliver C1–C7 from `install` into a fresh task `workspace` reversibly (§9.1, P6).

    Mirrors Harness2's `workspace_agents_md` install mode on OpenCode V2 paths: the composed
    always-on body is appended to `AGENTS.md`, skills are copied whole to
    `.opencode/skills/<name>/`, subagents to `.opencode/agents/<name>.md`, scripts to `scripts/`.
    If the composed body is empty (stock H0), `AGENTS.md` is NOT created or modified (P6).
    """
    workspace = Path(workspace)
    workspace.mkdir(parents=True, exist_ok=True)
    written: dict[str, list[str]] = {"agents_md": [], "subagents": [], "skills": [], "scripts": []}

    ao_text = compose_agent_body(install.tree).strip()
    if ao_text:
        agents_md = workspace / "AGENTS.md"
        existing = agents_md.read_text(encoding="utf-8") if agents_md.is_file() else ""
        # Strip any prior injected block before appending cleanly
        if AGENTS_BEGIN_MARKER in existing and AGENTS_END_MARKER in existing:
            pre = existing.split(AGENTS_BEGIN_MARKER, 1)[0].rstrip()
            post = existing.split(AGENTS_END_MARKER, 1)[1].lstrip()
            existing = (pre + ("\n\n" + post if post else "")).strip()
        block = f"{AGENTS_BEGIN_MARKER}\n{ao_text}\n{AGENTS_END_MARKER}\n"
        combined = (existing + "\n\n" + block) if existing else block
        agents_md.write_text(combined, encoding="utf-8")
        written["agents_md"].append("AGENTS.md")

    for rel, content in sorted(install.tree.items()):
        if rel.startswith("sub_agents/") and rel.endswith("/AGENT.md"):
            name = Path(rel).parent.name
            dest = workspace / ".opencode" / "agents" / f"{name}.md"
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(_ensure_mode_subagent(content), encoding="utf-8")
            written["subagents"].append(dest.relative_to(workspace).as_posix())
        elif rel.startswith("skills/"):
            dest = workspace / ".opencode" / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(content, encoding="utf-8")
            written["skills"].append(dest.relative_to(workspace).as_posix())
        elif rel.startswith("scripts/"):
            dest = workspace / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(content, encoding="utf-8")
            written["scripts"].append(dest.relative_to(workspace).as_posix())

    return written


def strip_install_from_workspace(workspace: Path, written: Mapping[str, Sequence[str]]) -> None:
    """Reverse `apply_install_to_workspace` so workspace returns to stock H0 state (P6)."""
    workspace = Path(workspace)
    agents_md = workspace / "AGENTS.md"
    if agents_md.is_file():
        text = agents_md.read_text(encoding="utf-8")
        if AGENTS_BEGIN_MARKER in text and AGENTS_END_MARKER in text:
            pre = text.split(AGENTS_BEGIN_MARKER, 1)[0].rstrip()
            post = text.split(AGENTS_END_MARKER, 1)[1].lstrip()
            cleaned = (pre + ("\n\n" + post if post else "")).strip()
            if cleaned:
                agents_md.write_text(cleaned + "\n", encoding="utf-8")
            else:
                agents_md.unlink()
    for key in ("subagents", "skills", "scripts"):
        for rel in written.get(key, ()):
            p = workspace / rel
            if p.is_file():
                p.unlink()


class OpencodeV2Substrate:
    """OpenCode v2.4.4 executor host behind Harness2's `Substrate` protocol (§9.1)."""

    name = "opencode_v2"

    def __init__(
        self,
        *,
        launcher: ExecutorLauncher,
        staging_root: Path,
        opencode_bin: Path | None = None,
    ) -> None:
        self._launcher = launcher
        self._staging_root = Path(staging_root)
        self._staging_root.mkdir(parents=True, exist_ok=True)
        self._opencode_bin = opencode_bin

    def surface(self) -> HT.SurfaceSpec:
        return HT.OPENCODE_V2_SURFACE

    def materialise(
        self,
        tree: HT.Tree,
        *,
        label: str = "candidate",
        allow_subagents: bool = True,
    ) -> Install:
        """Validate C1–C7 tree and stage it to an immutable directory with fingerprint."""
        copy_tree = dict(tree)
        HT.autotrigger(HT.OPENCODE_V2_SURFACE, copy_tree)
        HT.validate_tree(HT.OPENCODE_V2_SURFACE, copy_tree, allow_subagents=allow_subagents)
        fp = HT.tree_fingerprint(copy_tree)
        dest = self._staging_root / f"{label}-{fp[:12]}"
        if dest.exists():
            shutil.rmtree(dest)
        HT.write_tree(HT.OPENCODE_V2_SURFACE, copy_tree, dest, stubs=False)
        return Install(staging_dir=dest, fingerprint=fp, tree=copy_tree)

    def execute(
        self,
        task_ref: str,
        install: Install,
        run_ids: Sequence[str],
        *,
        runs_root: Path,
        timeout: int = 900,
    ) -> list[RunView]:
        """Run one or more executor rollouts for `install` via the configured launcher."""
        out: list[RunView] = []
        for rid in run_ids:
            run_dir = Path(runs_root) / rid
            run_dir.mkdir(parents=True, exist_ok=True)
            rv = self._launcher(task_ref, install, rid, run_dir, timeout)
            out.append(rv)
        return out

    def read_trajectory(
        self,
        stream_path: Path,
        *,
        run_id: str,
        obs_trunc: int = 2000,
        max_chars: int = 120_000,
        args_trunc: int = 400,
    ) -> tuple[str, ProjectedTrace]:
        """Render OpenCode v2.4.4 CLI JSONL into `[ACTION]`/`[OBSERVATION]`/`[ERROR]` with stable IDs."""
        trace = project_cli_file(stream_path, run_id=run_id)
        text = render_trajectory(
            trace,
            obs_trunc=obs_trunc,
            args_trunc=args_trunc,
            max_chars=max_chars,
        )
        return text, trace

    def preflight(self) -> None:
        if self._opencode_bin is not None and not Path(self._opencode_bin).is_file():
            raise RuntimeError(f"OpenCode v2.4.4 binary missing at {self._opencode_bin}")

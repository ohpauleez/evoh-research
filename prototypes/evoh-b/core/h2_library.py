"""Harness2 per-domain experience library (port of `core/library.py`).

    <root>/<domain>/INDEX.md
    <root>/<domain>/harnesses/<task>/harness/<rel>   the full adopted tree
    <root>/<domain>/harnesses/<task>/EXPERIENCE.md   why picked + lesson

Retrieval is by construction: a domain's directory only ever holds same-domain entries, and the
whole directory is copied into every proposer and composer context (Harness2's whole-library
copy). The whole tree is carried, never a summary. Used as the code-faithful library and as the
`whole_copy` arm of B2.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
import shutil
from pathlib import Path
from typing import Sequence

from . import harness_tree as HT
from .h2_context import assert_tree_has_no_grader_verdicts


def slug(task_id: str) -> str:
    return task_id.replace("/", "__")


def has_experience(experience: dict | None) -> bool:
    return isinstance(experience, dict) and all(
        isinstance(experience.get(key), str) and experience[key].strip() for key in ("cue", "lesson", "evidence")
    )


def domain_dir(domain: str) -> str:
    return re.sub(r"\s*[/\\]\s*", "__", domain).strip() or "unknown"


@dataclass
class Library:
    """One (run, domain) library: read before each task, appended after."""

    root: Path
    domain: str
    surface: HT.SurfaceSpec = HT.OPENCODE_V2_SURFACE

    @property
    def dir(self) -> Path:
        return Path(self.root) / domain_dir(self.domain)

    @property
    def index(self) -> Path:
        return self.dir / "INDEX.md"

    def entry_dir(self, task_id: str) -> Path:
        return self.dir / "harnesses" / slug(task_id)

    def exists(self) -> bool:
        return self.index.is_file()

    def context_dir(self) -> Path | None:
        """The directory handed to an improver session, or None when this domain is empty."""
        return self.dir if self.exists() and any(self.dir.rglob("EXPERIENCE.md")) else None

    def entries(self) -> list[str]:
        d = self.dir / "harnesses"
        return sorted(p.name for p in d.iterdir() if p.is_dir()) if d.is_dir() else []

    def tree_of(self, task_id: str) -> HT.Tree:
        return HT.read_tree(self.surface, self.entry_dir(task_id) / "harness")

    def snapshot_for_earlier_blocks(
        self,
        allowed_task_ids: Sequence[str],
        dest_root: Path,
    ) -> "Library":
        """Materialize a block-frozen copy trimmed strictly to tasks from earlier blocks (§2.1).

        The copy is written to a separate `dest_root`; snapshotting onto the live library itself is
        refused because the destination is cleared first.
        """
        snap = Library(root=Path(dest_root), domain=self.domain, surface=self.surface)
        if snap.dir.resolve() == self.dir.resolve() or self.dir.resolve() in snap.dir.resolve().parents:
            raise ValueError("library snapshot destination must differ from (and not nest in) the live library")
        allowed = {slug(t) for t in allowed_task_ids}
        if snap.dir.exists():
            shutil.rmtree(snap.dir)
        snap.dir.mkdir(parents=True, exist_ok=True)
        src_h = self.dir / "harnesses"
        if src_h.is_dir():
            for ent in sorted(src_h.iterdir()):
                if ent.is_dir() and not ent.is_symlink() and ent.name in allowed:
                    shutil.copytree(ent, snap.dir / "harnesses" / ent.name, symlinks=True)
        snap.rebuild_index()
        return snap

    def retain(self, task_ids: Sequence[str]) -> None:
        """Keep only the entries preceding the current task in this stream (Harness2 `retain`)."""
        keep = {slug(task_id) for task_id in task_ids}
        self.forget([entry for entry in self.entries() if entry not in keep])

    def forget(self, task_ids: Sequence[str]) -> None:
        removed = False
        for tid in task_ids:
            d = self.entry_dir(tid)
            if d.is_dir():
                shutil.rmtree(d, ignore_errors=True)
                removed = True
        if removed:
            self.rebuild_index()

    def add(
        self,
        task_id: str,
        harness: HT.Tree,
        *,
        why: str = "",
        label: str = "",
        run_id: str = "",
        experience: dict | None = None,
    ) -> Path | None:
        """Store one adopted harness plus why it was adopted, and rebuild INDEX.md from disk."""
        if not has_experience(experience):
            return None
        assert_tree_has_no_grader_verdicts(harness)
        assert_tree_has_no_grader_verdicts({"EXPERIENCE.md": str(experience) + why})
        d = self.entry_dir(task_id)
        shutil.rmtree(d / "harness", ignore_errors=True)
        (d / "harness").mkdir(parents=True, exist_ok=True)
        HT.write_tree(self.surface, harness, d / "harness", stubs=False)

        exp = experience or {}
        lines = [
            f"# {task_id}",
            "",
            f"- adopted: `{label}`" + (f"  (run `{run_id}`)" if run_id else ""),
            f"- components: {_inventory(self.surface, harness)}",
            "",
        ]
        if why.strip():
            lines += ["## Why this was chosen", why.strip(), ""]
        if exp.get("edits"):
            lines += ["## What each edit did", str(exp["edits"]).strip(), ""]
        if exp.get("lesson"):
            lines += ["## Transferable lesson"]
            lines += [
                f"- **{f}**: {str(exp[f]).strip()}" for f in ("cue", "lesson", "evidence", "confidence") if exp.get(f)
            ]
            lines += [""]
        (d / "EXPERIENCE.md").write_text("\n".join(lines), encoding="utf-8")
        self.rebuild_index()
        return d

    def rebuild_index(self) -> Path:
        rows = [
            f"# Library — {self.domain}",
            "",
            "Each entry is an earlier task in THIS domain whose harness was chosen, stored "
            "with its FULL component tree and why it was picked. Browse this index, then "
            "open the entries that look relevant to the matter in front of you.",
            "",
        ]
        names = self.entries()
        if not names:
            rows.append("_(empty — this is the first task in this domain)_")
        for name in names:
            ed = self.dir / "harnesses" / name
            cue = _field(ed / "EXPERIENCE.md", "cue")
            tree = HT.read_tree(self.surface, ed / "harness")
            rows += [
                f"## `harnesses/{name}/`",
                f"- harness: `harnesses/{name}/harness/` — {_inventory(self.surface, tree)}",
                f"- why:     `harnesses/{name}/EXPERIENCE.md`",
            ]
            if cue:
                rows.append(f"- cue:     {cue}")
            rows.append("")
        self.dir.mkdir(parents=True, exist_ok=True)
        self.index.write_text("\n".join(rows), encoding="utf-8")
        return self.index


def _inventory(surface: HT.SurfaceSpec, tree: HT.Tree) -> str:
    st: dict[str, int] = {"skills": 0, "sub_agents": 0, "scripts": 0}
    skill_prefix = surface.skill_dir + "/"
    for rel in tree:
        if rel.startswith(skill_prefix) and rel.endswith("SKILL.md"):
            st["skills"] += 1
        elif rel.startswith("sub_agents/"):
            st["sub_agents"] += 1
        elif rel.startswith("scripts/"):
            st["scripts"] += 1
    on = len(HT.always_on_text(surface, tree))
    bits = [f"{v} {k}" for k, v in st.items() if v] or ["always-on edits only"]
    return f"{', '.join(bits)}; {on:,} always-on chars"


def _field(path: Path, name: str) -> str:
    if not path.is_file():
        return ""
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith(f"- **{name}**:"):
            return line.split(":", 1)[1].strip()
    return ""

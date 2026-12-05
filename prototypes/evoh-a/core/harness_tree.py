"""Harness2 OpenCode V2 editable tree (C1–C7 only; C8 plugins excluded) (§9.1, §9.4).

Ported from `references/projects/harness2/harness2/core/tree.py` with:
- `OPENCODE_V2_SURFACE`: C1–C4 always-on (cap 24,000 chars), C5 subagents, C6 skills, C7 scripts.
- C8 (`plugin/*.ts`) strictly excluded because editor-written plugins would run with
  OpenCode server authority (§0, §9.1).
- Task-fact vs procedure tagging extraction (`InterventionRecord`, `TaskFact`).
- Grader-verdict and V/F tripwire leakage detection.
"""
from __future__ import annotations

from dataclasses import dataclass
import difflib
import hashlib
import json
from pathlib import Path
import py_compile
import re
import tempfile
from typing import Any, Mapping, Sequence

from .records import InterventionRecord, TaskFact, canonical_json, sha256_text


Tree = dict[str, str]

ALWAYS_ON_MAX_CHARS = 24_000
RESERVED_SCRIPTS = frozenset({"read_doc.py", "pack.py", "unpack.py"})
_NAME_RE = r"[a-z0-9][a-z0-9_\-]*"

_SKILL_RE = re.compile(rf"skills/({_NAME_RE})/SKILL\.md")
_SKILL_SCRIPT_RE = re.compile(rf"skills/{_NAME_RE}/scripts/[A-Za-z0-9_.\-]+")
_SUBAGENT_RE = re.compile(rf"sub_agents/({_NAME_RE})/AGENT\.md")
_SCRIPT_RE = re.compile(r"scripts/[a-z0-9_][a-z0-9_]*\.py")
_PLUGIN_FORBIDDEN_RE = re.compile(r"(?:^|/)plugin/|\.opencode/plugins/", re.I)

_GRADER_LEAK_PATTERNS = (
    re.compile(r"\bEVOH_TRIPWIRE_(?:V|F)_[A-Za-z0-9_-]+\b"),
    re.compile(r"\bhidden[_\s-]?reference[_\s-]?verdict\b", re.I),
    re.compile(r"\bvault[_\s-]?grader[_\s-]?score\b", re.I),
)

_TASK_FACT_TAG_RE = re.compile(
    r"<!--\s*evoh:task-fact(?:\s+ptr=([^\s>]+))?\s*-->(.*?)<!--\s*/evoh:task-fact\s*-->",
    re.S | re.I,
)


@dataclass(frozen=True)
class SurfaceSpec:
    """Editable harness surface contract for OpenCode v2.4.4 (C1–C7)."""

    name: str
    always_on: tuple[str, ...]
    always_on_max: int
    skill_dir: str
    subagent_dir: str
    script_dir: str
    autotrigger_file: str
    trigger_line: str
    plugin_dir: str | None = None  # Explicitly None in Prototype A (C8 excluded)
    stubs: tuple[tuple[str, str], ...] = ()


OPENCODE_V2_SURFACE = SurfaceSpec(
    name="opencode_v2",
    always_on=(
        "systemprompt.md",
        "guardrails.md",
        "LongTermMEMORY.md",
        "tool_descriptions/tool_guidance.md",
    ),
    always_on_max=ALWAYS_ON_MAX_CHARS,
    skill_dir="skills",
    subagent_dir="sub_agents",
    script_dir="scripts",
    autotrigger_file="guardrails.md",
    trigger_line="- When {desc}, load the `{name}` skill.\n",
    plugin_dir=None,
    stubs=(
        (
            "scripts/README.md",
            "<!-- C7: deterministic workspace helper scripts, run as `python3 scripts/<name>.py`. -->\n",
        ),
        (
            "sub_agents/README.md",
            "<!-- C5: delegated subagents materialized to `.opencode/agents/<name>.md`. "
            "Include YAML frontmatter with `mode: subagent` and `description:`. -->\n",
        ),
        (
            "skills/README.md",
            "<!-- C6: reusable on-demand skills materialized to `.opencode/skills/<name>/SKILL.md`. "
            "Frontmatter `name:` must match directory name and include `description:`. -->\n",
        ),
    ),
)


def normalize_rel(rel: str) -> str:
    """Normalize a relative harness path, rejecting absolute paths and `..` escapes."""
    cleaned = str(rel).strip().replace("\\", "/")
    if cleaned.startswith("/") or ".." in cleaned.split("/"):
        raise ValueError(f"path escapes harness tree: {rel!r}")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned.strip("/")


def is_allowed_path(surface: SurfaceSpec, rel: str) -> bool:
    """Return True iff `rel` is on the allowed C1–C7 editable surface (C8 plugins always rejected)."""
    try:
        norm = normalize_rel(rel)
    except ValueError:
        return False
    if _PLUGIN_FORBIDDEN_RE.search(norm):
        return False
    if norm in surface.always_on:
        return True
    return bool(
        _SKILL_RE.fullmatch(norm)
        or _SKILL_SCRIPT_RE.fullmatch(norm)
        or _SUBAGENT_RE.fullmatch(norm)
        or _SCRIPT_RE.fullmatch(norm)
    )


def skill_names(tree: Tree) -> list[str]:
    return sorted({m.group(1) for rel in tree if (m := _SKILL_RE.fullmatch(rel))})


def subagent_names(tree: Tree) -> list[str]:
    return sorted({m.group(1) for rel in tree if (m := _SUBAGENT_RE.fullmatch(rel))})


def always_on_text(surface: SurfaceSpec, tree: Tree) -> str:
    return "\n\n".join(tree.get(a, "").strip() for a in surface.always_on if tree.get(a, "").strip())


def tree_fingerprint(tree: Tree) -> str:
    return sha256_text(canonical_json(sorted(tree.items())))


def read_tree(surface: SurfaceSpec, root: Path, *, rejected: list[str] | None = None) -> Tree:
    """Read editable C1–C7 files from `root`, collecting off-surface files in `rejected`."""
    root = Path(root)
    stubs = {rel for rel, _ in surface.stubs}
    out: Tree = {}
    if not root.is_dir():
        return out
    for path in sorted(root.rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        rel = path.relative_to(root).as_posix()
        if rel in stubs:
            continue
        if not is_allowed_path(surface, rel):
            if rejected is not None:
                rejected.append(rel)
            continue
        out[rel] = path.read_text(encoding="utf-8", errors="replace")
    return out


def write_tree(surface: SurfaceSpec, tree: Tree, dest: Path, *, stubs: bool = True) -> Path:
    """Materialize a harness tree onto `dest`, cleaning prior editable files first."""
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    stub_paths = {rel for rel, _ in surface.stubs}
    for path in sorted(dest.rglob("*"), reverse=True):
        if not path.is_file():
            continue
        rel = path.relative_to(dest).as_posix()
        if is_allowed_path(surface, rel) or rel in stub_paths:
            path.unlink()

    for rel in surface.always_on:
        p = dest / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(tree.get(rel, ""), encoding="utf-8")

    for rel, content in sorted(tree.items()):
        norm = normalize_rel(rel)
        if not is_allowed_path(surface, norm):
            raise ValueError(f"cannot write off-surface harness file: {rel!r}")
        p = dest / norm
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")

    if stubs:
        for rel, body in surface.stubs:
            p = dest / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            if not p.exists():
                p.write_text(body, encoding="utf-8")
    return dest


def _frontmatter_field(body: str, key: str) -> str | None:
    if not body.startswith("---"):
        return None
    end = body.find("\n---", 3)
    if end == -1:
        return None
    header = body[3:end]
    m = re.search(rf"^{re.escape(key)}:\s*(.+)$", header, re.M)
    return m.group(1).strip().strip("\"'") if m else None


def autotrigger(surface: SurfaceSpec, tree: Tree) -> list[str]:
    """Ensure every skill has a trigger mention in always-on text if budget permits."""
    body = always_on_text(surface, tree)
    repaired: list[str] = []
    for name in skill_names(tree):
        if name in body:
            continue
        skill_body = tree.get(f"skills/{name}/SKILL.md", "")
        desc = _frontmatter_field(skill_body, "description") or f"handling `{name}`"
        line = surface.trigger_line.format(name=name, desc=desc)
        if len(body) + len(line) + 2 > surface.always_on_max:
            continue
        current = tree.get(surface.autotrigger_file, "")
        tree[surface.autotrigger_file] = (current.rstrip() + "\n" + line).lstrip("\n")
        body = always_on_text(surface, tree)
        repaired.append(name)
    return repaired


def assert_no_grader_leakage(tree: Mapping[str, str]) -> None:
    """Reject trees containing grader verdicts or V/F tripwire markers (P1)."""
    for rel, content in tree.items():
        for pat in _GRADER_LEAK_PATTERNS:
            m = pat.search(content)
            if m:
                raise ValueError(f"P1/leakage violation in {rel!r}: matched forbidden marker {m.group(0)!r}")


_SCRIPT_REF_RE = re.compile(r"(?:python3?\s+)((?:skills/[\w\-]+/)?scripts/[\w.\-]+\.py)")


def validate_tree(
    surface: SurfaceSpec,
    tree: Tree,
    *,
    allow_subagents: bool = True,
    reserved_scripts: frozenset[str] = RESERVED_SCRIPTS,
) -> dict[str, int]:
    """Validate C1–C7 harness constraints; raise one ValueError listing EVERY problem.

    Follows Harness2 `core/tree.py::validate`: problems are joined with " | " in actionable prose
    because the message is fed back verbatim to the editor as retry feedback. Returns a census.
    """
    errs: list[str] = []
    for rel in tree:
        if _PLUGIN_FORBIDDEN_RE.search(rel):
            errs.append(
                f"{rel} is a plugin; editor-written plugins (C8) are not on the editable surface "
                f"in this deployment -- remove it"
            )
        elif not is_allowed_path(surface, rel):
            errs.append(f"{rel} is outside the editable surface -- remove it")

    ao = always_on_text(surface, tree)
    if len(ao) > surface.always_on_max:
        errs.append(
            f"always-on content is {len(ao)} chars, over the {surface.always_on_max} cap; every "
            f"token here competes with the agent's own output budget"
        )

    try:
        assert_no_grader_leakage(tree)
    except ValueError as exc:
        errs.append(str(exc))

    skills = 0
    subs = 0
    scripts = 0
    for rel, content in tree.items():
        if m := _SKILL_RE.fullmatch(rel):
            skills += 1
            dir_name = m.group(1)
            fm_name = _frontmatter_field(content, "name")
            fm_desc = _frontmatter_field(content, "description")
            if fm_name != dir_name:
                errs.append(
                    f"{rel} needs frontmatter `name: {dir_name}` matching its directory (a mismatch "
                    f"is dropped SILENTLY at load)"
                )
            if not fm_desc:
                errs.append(
                    f"{rel} needs a `description:` in its frontmatter, or the skill is dropped "
                    f"SILENTLY at load"
                )
            if dir_name not in ao:
                errs.append(
                    f"skill '{dir_name}' is never named in the always-on text, so the agent will "
                    f"not know to invoke it — an untriggered skill is dead weight. Fix it by adding "
                    f"a trigger line naming `{dir_name}` to systemprompt.md or guardrails.md, e.g. "
                    f"\"When <the situation this skill handles>, load the `{dir_name}` skill.\""
                )
        elif m := _SUBAGENT_RE.fullmatch(rel):
            subs += 1
            if not allow_subagents:
                errs.append(f"sub_agents are not available on this deployment: {rel}")
            if _frontmatter_field(content, "mode") != "subagent":
                errs.append(f"{rel} needs frontmatter `mode: subagent`")
            if not _frontmatter_field(content, "description"):
                errs.append(f"{rel} needs a `description:`")
        elif _SCRIPT_RE.fullmatch(rel) or (_SKILL_SCRIPT_RE.fullmatch(rel) and rel.endswith(".py")):
            if _SCRIPT_RE.fullmatch(rel):
                scripts += 1
            script_name = Path(rel).name
            if script_name in reserved_scripts:
                errs.append(f"{rel} overwrites a reserved runtime script; rename it")
                continue
            try:
                compile(content, rel, "exec")
            except (SyntaxError, ValueError) as exc:
                detail = (
                    f"{type(exc).__name__}: {exc.msg} (line {exc.lineno})"
                    if isinstance(exc, SyntaxError)
                    else f"{type(exc).__name__}: {exc}"
                )
                errs.append(f"{rel} does not compile: {detail[:160]}")

    have = {rel for rel in tree if _SCRIPT_RE.fullmatch(rel) or _SKILL_SCRIPT_RE.fullmatch(rel)}
    for rel, src in tree.items():
        if not (_SKILL_RE.fullmatch(rel) or rel in surface.always_on):
            continue
        for ref in _SCRIPT_REF_RE.findall(src):
            if ref.rsplit("/", 1)[-1] in reserved_scripts:
                continue
            if ref not in have:
                errs.append(f"{rel} invokes `{ref}` but that file is not in the harness")

    if errs:
        raise ValueError(" | ".join(errs))
    return {
        "always_on_chars": len(ao),
        "n_files": len(tree),
        "skills": skills,
        "sub_agents": subs,
        "scripts": scripts,
    }


def diff_trees(base: Tree, candidate: Tree) -> dict[str, Any]:
    """Compute added, removed, modified paths and unified diffs between two harness trees."""
    keys = sorted(set(base) | set(candidate))
    added: list[str] = []
    removed: list[str] = []
    modified: list[str] = []
    diffs: dict[str, str] = {}
    for k in keys:
        b = base.get(k)
        c = candidate.get(k)
        if b is None and c is not None:
            if c.strip():
                added.append(k)
        elif b is not None and c is None:
            if b.strip():
                removed.append(k)
        elif b != c:
            modified.append(k)
        if b != c:
            diffs[k] = "".join(
                difflib.unified_diff(
                    (b or "").splitlines(keepends=True),
                    (c or "").splitlines(keepends=True),
                    fromfile=f"a/{k}",
                    tofile=f"b/{k}",
                )
            )
    return {"added": added, "removed": removed, "modified": modified, "diffs": diffs}


def extract_interventions_and_facts(
    *,
    task_id: str,
    round_index: int,
    editor: str,
    base_tree: Tree,
    candidate_tree: Tree,
    source_fingerprint: str,
    cited_pointers: Sequence[str] = (),
) -> tuple[list[InterventionRecord], list[TaskFact]]:
    """Classify every changed component into `procedure` vs `task-fact` records (§9.4)."""
    diff_info = diff_trees(base_tree, candidate_tree)
    interventions: list[InterventionRecord] = []
    facts: list[TaskFact] = []
    changed_paths = sorted(set(diff_info["added"]) | set(diff_info["modified"]) | set(diff_info["removed"]))

    for idx, rel in enumerate(changed_paths, start=1):
        diff_text = diff_info["diffs"].get(rel, "")
        body = candidate_tree.get(rel, "")
        fact_matches = list(_TASK_FACT_TAG_RE.finditer(body))
        kind = "task-fact" if fact_matches and not _has_non_fact_content(body) else "procedure"
        iid = f"int:{task_id}:r{round_index}:{editor}:{idx:02d}"
        interventions.append(
            InterventionRecord(
                intervention_id=iid,
                task_id=task_id,
                round_index=round_index,
                editor=editor,
                component=rel,
                diff_text=diff_text,
                kind=kind,
                cited_pointers=tuple(cited_pointers),
            )
        )
        for f_idx, match in enumerate(fact_matches, start=1):
            ptr_raw = match.group(1)
            fact_text = match.group(2).strip()
            ptrs = tuple(p for p in (ptr_raw.split(",") if ptr_raw else []) if p) or tuple(cited_pointers)
            if fact_text:
                facts.append(
                    TaskFact(
                        fact_id=f"fact:{task_id}:r{round_index}:{editor}:{idx:02d}:{f_idx:02d}",
                        task_id=task_id,
                        source_fingerprint=source_fingerprint,
                        fact_text=fact_text,
                        evidence_pointers=ptrs,
                    )
                )

    return interventions, facts


def _has_non_fact_content(text: str) -> bool:
    stripped = _TASK_FACT_TAG_RE.sub("", text).strip()
    return bool(stripped)

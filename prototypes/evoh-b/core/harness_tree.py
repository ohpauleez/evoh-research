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
import os
from pathlib import Path
import py_compile
import re
import stat
import tempfile
from typing import Any, Mapping, Sequence

from .c11_hooks import C11_HOOKS_SCHEMA, TREE_C11_HOOKS_REL, validate_c11_hooks_in_tree  # noqa: F401  (C11 hooks policy)
from .records import InterventionRecord, TaskFact, canonical_json, sha256_text


Tree = dict[str, str]

ALWAYS_ON_MAX_CHARS = 24_000
RESERVED_SCRIPTS = frozenset({"read_doc.py", "pack.py", "unpack.py"})
_NAME_RE = r"[a-z0-9][a-z0-9_\-]*"

_SKILL_RE = re.compile(rf"skills/({_NAME_RE})/SKILL\.md")
_SKILL_SCRIPT_RE = re.compile(rf"skills/{_NAME_RE}/scripts/[A-Za-z0-9_.\-]+")
_SUBAGENT_RE = re.compile(rf"sub_agents/({_NAME_RE})/AGENT\.md")
_SCRIPT_RE = re.compile(r"scripts/[a-z0-9_][a-z0-9_]*\.py")
_PROGRAM_PY_RE = re.compile(rf"programs/({_NAME_RE})/program\.py")
_PROGRAM_MD_RE = re.compile(rf"programs/({_NAME_RE})/PROGRAM\.md")
_POLICY_C9_C10_C12 = frozenset(
    {
        "policies/c9_coordination.json",
        "policies/c10_work.json",
        "policies/c12_budget.json",
    }
)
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
    plugin_dir: str | None = None  # Explicitly None in Prototype A/B (C8 excluded)
    stubs: tuple[tuple[str, str], ...] = ()
    allow_evoh_b_extensions: bool = False  # True enables C9, C10, C11 programs, C12 budget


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
    allow_evoh_b_extensions=False,
)

EVOH_B_SURFACE = SurfaceSpec(
    name="evoh_b",
    always_on=OPENCODE_V2_SURFACE.always_on,
    always_on_max=ALWAYS_ON_MAX_CHARS,
    skill_dir="skills",
    subagent_dir="sub_agents",
    script_dir="scripts",
    autotrigger_file="guardrails.md",
    trigger_line="- When {desc}, load the `{name}` skill.\n",
    plugin_dir=None,
    stubs=(
        *OPENCODE_V2_SURFACE.stubs,
        (
            "programs/README.md",
            "<!-- C11: executable LM programs (`programs/<name>/program.py` + `PROGRAM.md`), invoked via `evoh_program`. -->\n",
        ),
    ),
    allow_evoh_b_extensions=True,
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
    """Return True iff `rel` is on the allowed editable surface (C8 plugins always rejected)."""
    try:
        norm = normalize_rel(rel)
    except ValueError:
        return False
    if _PLUGIN_FORBIDDEN_RE.search(norm):
        return False
    if norm in surface.always_on:
        return True
    if (
        _SKILL_RE.fullmatch(norm)
        or _SKILL_SCRIPT_RE.fullmatch(norm)
        or _SUBAGENT_RE.fullmatch(norm)
        or _SCRIPT_RE.fullmatch(norm)
    ):
        return True
    if surface.allow_evoh_b_extensions:
        return bool(_PROGRAM_PY_RE.fullmatch(norm) or _PROGRAM_MD_RE.fullmatch(norm) or norm in _POLICY_C9_C10_C12
                    or norm == TREE_C11_HOOKS_REL)
    return False


def program_names(tree: Tree) -> list[str]:
    return sorted({m.group(1) for rel in tree if (m := _PROGRAM_PY_RE.fullmatch(rel))})


def diversity(trees: Mapping[str, Tree]) -> dict[str, Any]:
    """Pairwise line-Jaccard over candidate trees (faithful port of Harness2 `core/tree.py::diversity`)."""
    names = sorted(trees)
    if len(names) < 2:
        return {"n": len(names), "n_distinct": len(names), "mean_line_jaccard": 1.0}

    def _lines(t: Tree) -> set[str]:
        return {f"{rel}:{ln}" for rel, c in t.items() for ln in c.splitlines() if ln.strip()}

    sets = {n: _lines(trees[n]) for n in names}
    sims = []
    for i, a in enumerate(names):
        for b in names[i + 1 :]:
            u = sets[a] | sets[b]
            sims.append(len(sets[a] & sets[b]) / len(u) if u else 1.0)
    distinct = len({tuple(sorted(t.items())) for t in trees.values()})
    return {
        "n": len(names),
        "n_distinct": distinct,
        "mean_line_jaccard": round(sum(sims) / len(sims), 4),
    }


def skill_names(tree: Tree) -> list[str]:
    return sorted({m.group(1) for rel in tree if (m := _SKILL_RE.fullmatch(rel))})


def subagent_names(tree: Tree) -> list[str]:
    return sorted({m.group(1) for rel in tree if (m := _SUBAGENT_RE.fullmatch(rel))})


def always_on_text(surface: SurfaceSpec, tree: Tree) -> str:
    return "\n\n".join(tree.get(a, "").strip() for a in surface.always_on if tree.get(a, "").strip())


def tree_fingerprint(tree: Tree) -> str:
    return sha256_text(canonical_json(sorted(tree.items())))


MAX_HARVEST_FILE_BYTES = 512_000


def read_tree(surface: SurfaceSpec, root: Path, *, rejected: list[str] | None = None) -> Tree:
    """Read editable files from `root`, collecting off-surface files in `rejected`.

    Authority boundary (§2.5): this is the host-side harvest of an editor-writable directory, so
    it never follows symlinks. A symlink, a non-regular file, a path resolving outside `root`, or
    an oversized file is rejected (reported as `<rel> (symlink)` etc.) and its target is never read.
    """
    root = Path(root)
    stubs = {rel for rel, _ in surface.stubs}
    out: Tree = {}
    if not root.is_dir() or root.is_symlink():
        return out
    root_real = root.resolve()
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        base = Path(dirpath)
        kept_dirs = []
        for d in dirnames:
            p = base / d
            if p.is_symlink():
                if rejected is not None:
                    rejected.append(f"{p.relative_to(root).as_posix()} (symlink)")
                continue
            if d != "__pycache__":
                kept_dirs.append(d)
        dirnames[:] = sorted(kept_dirs)
        for name in sorted(filenames):
            path = base / name
            rel = path.relative_to(root).as_posix()
            try:
                st = path.lstat()
            except OSError:
                continue
            if stat.S_ISLNK(st.st_mode):
                if rejected is not None:
                    rejected.append(f"{rel} (symlink)")
                continue
            if not stat.S_ISREG(st.st_mode):
                if rejected is not None:
                    rejected.append(f"{rel} (not a regular file)")
                continue
            if not str(path.resolve()).startswith(str(root_real) + os.sep):
                if rejected is not None:
                    rejected.append(f"{rel} (outside harvest root)")
                continue
            if rel in stubs:
                continue
            if not is_allowed_path(surface, rel):
                if rejected is not None:
                    rejected.append(rel)
                continue
            if st.st_size > MAX_HARVEST_FILE_BYTES:
                if rejected is not None:
                    rejected.append(f"{rel} (over {MAX_HARVEST_FILE_BYTES} bytes)")
                continue
            with open(path, "rb", opener=lambda p, flags: os.open(p, flags | os.O_NOFOLLOW)) as fh:
                out[rel] = fh.read().decode("utf-8", errors="replace")
    return out


def write_tree(surface: SurfaceSpec, tree: Tree, dest: Path, *, stubs: bool = True) -> Path:
    """Materialize a harness tree onto `dest`, cleaning prior editable files first."""
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    stub_paths = {rel for rel, _ in surface.stubs}
    for path in sorted(dest.rglob("*"), reverse=True):
        if not (path.is_file() or path.is_symlink()):
            continue
        rel = path.relative_to(dest).as_posix()
        if path.is_symlink() or is_allowed_path(surface, rel) or rel in stub_paths:
            path.unlink()

    def _safe_write(p: Path, content: str) -> None:
        # Never write through a (possibly dangling) symlink planted in an editor-writable tree.
        p.parent.mkdir(parents=True, exist_ok=True)
        if p.is_symlink():
            p.unlink()
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o644)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)

    for rel in surface.always_on:
        _safe_write(dest / rel, tree.get(rel, ""))

    for rel, content in sorted(tree.items()):
        norm = normalize_rel(rel)
        if not is_allowed_path(surface, norm):
            raise ValueError(f"cannot write off-surface harness file: {rel!r}")
        _safe_write(dest / norm, content)

    if stubs:
        for rel, body in surface.stubs:
            p = dest / rel
            if not p.exists() and not p.is_symlink():
                _safe_write(p, body)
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

    programs = 0
    policies = 0
    if surface.allow_evoh_b_extensions:
        ext_errs, programs, policies = validate_evoh_b_extensions(tree)
        errs.extend(ext_errs)

    if errs:
        raise ValueError(" | ".join(errs))
    return {
        "always_on_chars": len(ao),
        "n_files": len(tree),
        "skills": skills,
        "sub_agents": subs,
        "scripts": scripts,
        "programs": programs,
        "policies": policies,
    }


def validate_evoh_b_extensions(tree: Mapping[str, str]) -> tuple[list[str], int, int]:
    """Validate the evoh-b extension surface (C9, C10, C11, C12): returns (errors, programs, policies).

    - C11: every `programs/<name>/` needs both `program.py` and `PROGRAM.md` and must satisfy the
      D-6 program contract (`core.programs.validate_program_tree`).
    - C9/C10/C12: each policy file must be a JSON object accepted by its kernel validator
      (bounded keys and values; trusted C10 check kinds only).
    - C11 hooks (`policies/c11_hooks.json`, schema `C11_HOOKS_SCHEMA`, `core.c11_hooks`): which tree program the
      harness runs at each kernel-defined trigger (`test_command_failed`: the executor's test or build command
      failed; `finish_requested`: the executor finished a turn, before the C10 decision), with per-run caps within
      kernel bounds and `max_injected_chars` for the block placed after the history. Each hook's program must be
      in this tree and accept its trigger's inputs. One validator (`validate_c11_hooks_policy`) serves this check,
      archive admission and the sidecar, which refuses an invalid file as a whole.
    """
    errs: list[str] = []
    prog_tree = {rel: body for rel, body in tree.items() if rel.startswith("programs/")}
    names = sorted({rel.split("/")[1] for rel in prog_tree if rel.count("/") >= 2})
    if prog_tree:
        from . import programs as _programs

        validator = getattr(_programs, "validate_program_tree", None)
        if validator is not None:
            errs.extend(str(e) for e in validator(prog_tree))
        else:  # pragma: no cover - older programs module
            for name in names:
                for need in ("program.py", "PROGRAM.md"):
                    if f"programs/{name}/{need}" not in prog_tree:
                        errs.append(f"programs/{name}/ needs {need} (C11 contract)")
                src = prog_tree.get(f"programs/{name}/program.py")
                if src is not None:
                    errs.extend(_programs.validate_program_source(src, f"programs/{name}/program.py"))
    n_pol = 0
    for rel in sorted(_POLICY_C9_C10_C12):
        if rel not in tree:
            continue
        n_pol += 1
        try:
            doc = json.loads(tree[rel])
        except json.JSONDecodeError as exc:
            errs.append(f"{rel} is not valid JSON: {exc.msg} (line {exc.lineno})")
            continue
        if not isinstance(doc, dict):
            errs.append(f"{rel} must be a JSON object")
            continue
        errs.extend(f"{rel}: {e}" for e in _validate_policy_doc(rel, doc))
    if TREE_C11_HOOKS_REL in tree:
        n_pol += 1
        errs.extend(f"{TREE_C11_HOOKS_REL}: {e}" for e in validate_c11_hooks_in_tree(tree))
    return errs, len(names), n_pol


def _validate_policy_doc(rel: str, doc: Mapping[str, Any]) -> list[str]:
    """The ONE kernel schema of each declarative policy (shared with archive admission and runtime)."""
    if rel.endswith("c10_work.json"):
        from .c10_checks import validate_c10_policy

        return list(validate_c10_policy(doc))
    if rel.endswith("c9_coordination.json"):
        from .visibility_control import validate_c9_config

        return list(validate_c9_config(doc))
    if rel.endswith("c12_budget.json"):
        from .call_budget import validate_c12_policy

        return list(validate_c12_policy(doc))
    return []


def component_key(path: str) -> str:
    """The intervention unit: an entire skill/program/subagent directory, else one file."""
    parts = str(path).strip().lstrip("./").split("/")
    if len(parts) >= 2 and parts[0] in ("skills", "sub_agents", "programs"):
        return "/".join(parts[:2])
    return "/".join(parts)


def component_content_hash(tree: Mapping[str, str], component: str) -> str:
    """Content identity, including paths and explicit absence, for one logical component."""
    comp = component_key(component)
    files = {p: tree[p] for p in sorted(tree) if component_key(p) == comp}
    return "component:" + sha256_text(canonical_json({"component": comp, "files": files}))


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
                before_component_hash=component_content_hash(base_tree, rel),
                after_component_hash=component_content_hash(candidate_tree, rel),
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

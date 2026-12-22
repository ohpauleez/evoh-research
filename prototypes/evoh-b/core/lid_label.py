"""Analysis-time semantic labelling of program sub-calls (`evoh lid-eval label`; Q4 of
`work/evoh-b/lid-eval/pre-stage-b-plan.md`).

PRIVATE, run by the coordinator: it reads task bundles' hidden material and private sub-call records MECHANICALLY and
writes CONTENT-FREE labels only. It never prints or writes a method, test, answer or log line: label rows hold
identifiers taken from the content-free input rows (record keys, evaluation and task ids), fixed vocabularies, booleans
and integer indices (validated by `assert_content_free` before anything is written).

**Ground truth** (analysis time only; never shown to executors or editors):

- *Fault sites*: the methods a task's reference fix touches. Every hunk of `hidden/reference_fix.patch` is located in
  the start workspace (at its header line, else by the unique nearest exact match of its old-side lines) and mapped
  onto the declarations enclosing each removed line (an insertion counts when the lines on both sides lie in one
  declaration): `Class.method`, constructors `Class.<init>`, `Class` the innermost named type. The fault target
  recorded at generation (`validation_summary.target`; a composite's `composition.json` `target_methods`) is added.
  A composite constituent's fault sites come from its own fix (`hidden/constituents/<task>/reference_fix.patch`).
- *Constituent of a failure*: `composition.json` `constituent_hidden_tests` (in a single task every failure is its
  own); constituent indices refer to the probe or evaluation row's `constituents` order.
- *Same change*: a related entry point needs the same change iff its method is a fault site of the constituent
  whose fault sites include the target (all constituents' sites when the target is none of them).

Sites compare by file-qualified method identity (`programs.site_identity`) when the answer's or option's pointer is
known, else on `site_key`: the simple class name (the last non-numeric `$`/`.` segment, so `Outer$Inner` and
`Outer$1` compare as `Inner` and `Outer`) and the method (`lambda$m$0` as `m`).

**Rules** (preregistration §4.4):

- `fault_site` check (one per test record of a triage call, `triage_fault_site`): correct iff the answer names a fault
  site of the failing test's constituent, or is NONE when none of the question's candidate options is one (the
  check's `options`, else the record's `candidates` in the triage output; without them, a NONE answer is wrong when
  the first option, the rule's answer, is a fault site, else unlabelled); `unlisted:` and `unparsed` answers are not
  correct. The rule baseline's answer (`rule_answer`: the first candidate, or NONE) gets the same rule
  (`rule_correct`). Truth class (content-free): `attainable`, some option is a fault site of the failure's
  constituent (None when the options are unknown); `answer_none`, the LM answered NONE; `n_options`.
- `same_change` check (`locate_same_change`): defined only when the target is a fault site of some constituent
  (else unlabelled, `target_not_fault_site`: the question has no true answer); correct iff the YES/NO answer
  matches the truth (an unparseable answer is not correct); the candidate and the target are resolved from their
  `name@path:line` pointers. Truth class: `truth_yes`.
- Any check of a composite: `constituent`, the constituent its test or method belongs to (coverage attribution).
- Per labelled task (`task` rows): `target_method_lines`, the generation-time target method's length in lines
  (`validation_summary.target` end - start + 1; None for a composite or when not recorded), for the method-length
  stratum of LID-2 (the probe-only panel allows 3-line methods).
- Triage outputs (`decomposition` rows): per failure record, its constituents (`constituent` when exactly one), the
  LM's and the rule's defect index (`defects`, `rule_defects`), whether the LM was asked about it (`asked`), and the
  OWN constituents whose fault sites the LM's and the rule's fault site belong to (`lm_hits`, `rule_hits`: a record
  credits only its own constituent); `listed[j]`: constituent j's fault site is among the candidate options of one of
  j's own records; Q1's counts (`records_total`, `records_asked`, `omitted_failures`, `test_classes_total`,
  `test_classes_asked`) when the output has them.

**Custody** (mirrors the runner's purpose rules, `frozen_eval.exposure_decision`): before any bundle or private record
is read, every input row is checked. Without `confirmatory`, rows of a protected task (HOLDOUT, the confirmatory
panel, a DEV composite or evaluation-only DEV task) or of purpose `confirmatory` refuse the whole run (`LabelRefused`);
rows of other non-pilot purposes are skipped. With `confirmatory`, the freeze record must exist and its hash must equal
`lid_eval_analysis.analysis_code_sha256()` (which covers this module); only rows of purpose `confirmatory` are
labelled. Pilot-development DEV composites (`cg_role: pilot_development`, pilot B's 3-fault composites,
`pilot-b/addendum-pilot-b-triples.json`) are the one exception to "a DEV composite is protected": their rows of purpose
`pilot` or `reference` are labelled in pilot mode (the runner's and probe mode's rule, `frozen_eval.exposure_decision`:
`PILOT_DEVELOPMENT_PURPOSES`, never confirmatory); a confirmatory run never labels them. Which DEV tasks are protected
composites is decided by the analysis's own routing (`lid_eval_analysis.load_routing`: the declared addenda, each
verified by its SHA-256): a task it gives `unseen_combination` is protected whatever its rows claim, so a row that says
`pilot_development` for such a task refuses the run. The
output must lie outside the repository and outside every git work tree, or in a persistent private directory
(`frozen_eval.persistent_private_dir_ok`; labels derive from hidden
reference fixes; `frozen_eval.check_custody`'s rule for private outputs): checked first, before anything is read.
Every row is also checked content-free before it is written.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import subprocess
from typing import Any, Iterable, Mapping, Sequence

from . import lid_eval as LE
from . import lid_probe_analysis as PA
from . import programs as P

LABEL_SCHEMA = PA.LABEL_SCHEMA
PILOT_PURPOSES = ("reference", "pilot", "checkpoint")
# The `cg_role` of pilot B's DEV composites (development evidence only) and the purposes they run, are probed and are
# labelled under (the runner's `frozen_eval.PILOT_DEVELOPMENT` and `PILOT_DEVELOPMENT_PURPOSES`, pinned by a test);
# never in a confirmatory analysis (`lid_eval_analysis.EXCLUDED_CG_ROLES`) and never learned from.
PILOT_DEVELOPMENT = "pilot_development"
PILOT_DEVELOPMENT_PURPOSES = ("pilot", "reference")
# The protected DEV composites' role (`frozen_eval.UNSEEN_COMBINATION`): a task the analysis's routing gives it is
# protected whatever its rows claim (`protection`, `lid_eval_analysis.load_routing`).
UNSEEN_COMBINATION = "unseen_combination"
FAULT_SITE, SAME_CHANGE = "fault_site", "same_change"
REASONS = frozenset({"labelled", "no_truth", "no_reference_fix", "test_unmapped", "no_options", "unresolved_candidate",
                     "unresolved_target", "target_not_fault_site", "unknown_semantic_kind", "no_answer", "attribution"})
REPO_ROOT = Path(__file__).resolve().parents[3]
# Q1's content-free counts of a triage output, copied onto its decomposition label when present.
TRIAGE_COUNTS = ("records_total", "records_asked", "omitted_failures", "test_classes_total", "test_classes_asked")


class LabelRefused(RuntimeError):
    """The labeller refuses (custody, freeze, or content in an output)."""


# --------------------------------------------------------------------------------------------------
# Java declarations and site keys
# --------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Member:
    label: str  # `Class.method` | `Class.<init>`: Class the innermost enclosing NAMED type
    start: int  # first line of the declaration (modifiers and annotations included)
    end: int  # last line (the closing brace, or the `;`)
    ident: str = ""  # `Owner.method` with Owner the DIRECT owner ("" inside an anonymous class), as `programs.site_identity`
    name: str = ""  # the method name, or `<init>`
    name_line: int = 0  # the line of the name
    params: tuple[str, ...] = ()  # erased simple parameter types (`programs._decl_param_types`)

    @property
    def owner(self) -> str:
        """The innermost enclosing named type's simple name."""
        return self.label.rpartition(".")[0]

    @property
    def direct_owner(self) -> str:
        """The declaring type's simple name; "" for a method of an anonymous class."""
        return self.ident.rpartition(".")[0]

    @property
    def constructor(self) -> bool:
        return self.name == "<init>"


_TYPE_RE = re.compile(r"\b(class|interface|enum|record)\s+([\w$]+)[^;{}]*\{")


def java_members(text: str) -> list[Member]:
    """Every method (`programs.java_method_declarations`) and constructor declaration of a Java source, labelled with
    the innermost enclosing named type's simple name, with its 1-based line span."""
    masked = P._mask_annotation_args(P._mask_java(text))

    def line_of(off: int) -> int:
        return masked.count("\n", 0, off) + 1

    types = []
    for m in _TYPE_RE.finditer(masked):
        o = m.end() - 1
        c = P._match_close(masked, o, "{", "}")
        if c >= 0:
            types.append((o, c, m.group(2), line_of(o), line_of(c)))

    def owner_at(line: int) -> str:
        inner = [t for t in types if t[3] <= line <= t[4]]
        return max(inner, key=lambda t: t[0])[2] if inner else ""

    out = []
    for d in P.java_method_declarations(text):
        owner = d.owner or owner_at(d.name_line)
        out.append(Member(f"{owner}.{d.name}" if owner else d.name, d.start_line, d.end_line or d.name_line, f"{d.owner}.{d.name}",
                          d.name, d.name_line, tuple(P._decl_param_types(d.params))))
    for o, c, name, _l0, _l1 in types:
        for m in re.finditer(r"(?<![\w$.])" + re.escape(name) + r"\s*\(", masked[o + 1:c]):
            pos = o + 1 + m.start()
            if max((t for t in types if t[0] < pos < t[1]), key=lambda t: t[0])[0] != o:
                continue  # inside a nested type
            seg_start = max(masked.rfind(";", 0, pos), masked.rfind("{", 0, pos), masked.rfind("}", 0, pos)) + 1
            prefix = P._strip_generics(re.sub(r"@[\w.$]+(\s*\(\s*\))?", " ", masked[seg_start:pos]))
            if any(t not in ("public", "protected", "private") for t in prefix.split()):
                continue  # `new Name(`, a field, an expression
            open_idx = o + 1 + m.end() - 1
            close = P._match_close(masked, open_idx, "(", ")")
            if close < 0:
                continue
            tm = re.match(r"\s*(?:throws\s+[\w$.<>,\s]+?)?\s*\{", masked[close + 1:])
            if not tm:
                continue
            b_close = P._match_close(masked, close + tm.end(), "{", "}")
            lead = len(masked[seg_start:pos]) - len(masked[seg_start:pos].lstrip())
            out.append(Member(f"{name}.<init>", line_of(seg_start + lead), line_of(b_close if b_close >= 0 else len(masked) - 1),
                              f"{name}.<init>", "<init>", line_of(pos), tuple(P._decl_param_types(masked[open_idx + 1:close]))))
    return out


def members_at(members: Sequence[Member], line: int) -> set[str]:
    return {m.label for m in members if m.start <= line <= m.end}


def idents_at(members: Sequence[Member], rel: str, line: int) -> set[str]:
    """File-qualified method identities (`<file>#<owner>.<method>`) of the declarations enclosing a line."""
    return {f"{rel}#{m.ident}" for m in members if m.start <= line <= m.end}


def site_ident(label: Any, pointer: Any) -> str | None:
    """The method a fault-site label names at a pointer (`programs.site_identity`: `<file>#<owner>.<method>`, the
    owner the innermost named type, "" for an anonymous class, lambdas reduced to their method; a site named by the
    class itself is its constructor); None without a pointer or a `Class.method` label."""
    if not isinstance(label, str) or not isinstance(pointer, str) or ":" not in pointer:
        return None
    lab = re.sub(r"^at\s+", "", label.strip()).split("(")[0].strip()
    if not lab or lab.upper() == "NONE" or lab.startswith(("unlisted:", "unparsed")) or "." not in lab:
        return None
    ident = P.site_identity(lab, pointer)
    rel, _, om = ident.partition("#")
    owner, _, meth = om.rpartition(".")
    if owner and meth == owner:
        ident = f"{rel}#{owner}.<init>"
    return ident


def site_key(label: Any) -> str | None:
    """`Class.method` comparison key of a frame label, a declaration label or an answer (None for NONE or no
    `Class.method`)."""
    if not isinstance(label, str):
        return None
    s = re.sub(r"^at\s+", "", label.strip().strip("`*_ ").strip())
    s = s.split("(")[0].strip().rstrip(".")
    if not s or s.upper() == "NONE" or s.startswith(("unlisted:", "unparsed")):
        return None
    cls, _, meth = s.rpartition("#") if "#" in s else s.rpartition(".")
    cls = re.sub(r"\.java$", "", cls)
    if not cls or not meth:
        return None
    lam = re.fullmatch(r"lambda\$(.+?)\$\d+", meth)
    if lam:
        meth = lam.group(1)
    segs = [p for p in re.split(r"[.$/]", cls) if p and not p.isdigit()]
    if not segs:
        return None
    simple = segs[-1]
    if meth == simple:
        meth = "<init>"
    return f"{simple}.{meth}"


def test_key(test_id: Any) -> str | None:
    """`SimpleClass#method` of a test id (`pkg.Cls#m`, `test:pkg.Cls#m`, `pkg.Cls.m`, `m(pkg.Cls)`; parameters
    dropped)."""
    if not isinstance(test_id, str) or not test_id.strip():
        return None
    s = test_id.strip()
    if s.startswith("test:"):
        s = s[5:]
    m = re.fullmatch(r"([\w$]+)(?:\[[^\]]*\])?\(([\w.$]+)\)", s)
    if m:
        cls, meth = m.group(2), m.group(1)
    elif "#" in s:
        cls, _, meth = s.partition("#")
    else:
        cls, _, meth = s.rpartition(".")
    meth = re.sub(r"\[.*$", "", meth).split("(")[0].strip()
    cls = cls.strip().rsplit(".", 1)[-1]
    return f"{cls}#{meth}" if cls and meth else None


# --------------------------------------------------------------------------------------------------
# Reference fixes
# --------------------------------------------------------------------------------------------------


@dataclass
class Hunk:
    path: str
    old_start: int
    old: list[str] = field(default_factory=list)
    removed: list[int] = field(default_factory=list)  # indices into `old`
    inserted_before: list[int] = field(default_factory=list)  # insertion points (indices into `old`)


_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def parse_patch(text: str) -> list[Hunk]:
    """Hunks of a unified diff (git format), counting each hunk's declared lines so a removed line starting with
    `--` is never taken for a file header."""
    hunks: list[Hunk] = []
    path: str | None = None
    cur: Hunk | None = None
    old_left = new_left = 0
    for line in text.splitlines():
        if cur is not None and (old_left > 0 or new_left > 0):
            if line.startswith("\\"):
                continue
            tag, body = (line[:1], line[1:]) if line else (" ", "")
            if tag == "-":
                cur.removed.append(len(cur.old))
                cur.old.append(body)
                old_left -= 1
            elif tag == "+":
                cur.inserted_before.append(len(cur.old))
                new_left -= 1
            else:
                cur.old.append(body)
                old_left -= 1
                new_left -= 1
            continue
        if line.startswith("diff --git "):
            path, cur = None, None
        elif line.startswith("+++ "):
            p = line[4:].strip().split("\t")[0]
            path = None if p == "/dev/null" else (p[2:] if p.startswith("b/") else p)
        elif (m := _HUNK_RE.match(line)) and path is not None:
            cur = Hunk(path, int(m.group(1)))
            hunks.append(cur)
            old_left = int(m.group(2)) if m.group(2) is not None else 1
            new_left = int(m.group(4)) if m.group(4) is not None else 1
    return hunks


def _locate(h: Hunk, lines: Sequence[str]) -> int | None:
    """0-based file index of the hunk's first old line: its header position when the old lines match there, else the
    nearest exact match (trailing whitespace ignored); None when absent."""
    n = len(h.old)
    want = [s.rstrip() for s in h.old]
    if n == 0:
        return max(0, h.old_start - 1) if h.old_start <= len(lines) + 1 else None
    stripped = [s.rstrip() for s in lines]
    exp = max(0, h.old_start - 1)
    if stripped[exp:exp + n] == want:
        return exp
    hits = [i for i in range(0, len(stripped) - n + 1) if stripped[i] == want[0] and stripped[i:i + n] == want]
    return min(hits, key=lambda i: abs(i - exp)) if hits else None


@dataclass(frozen=True)
class TouchedDeclaration:
    """A declaration a reference fix touches in the start workspace (`touched_declarations`)."""

    path: str  # workspace-relative file
    member: Member  # its name, owners, parameter types and line span
    hunk: int  # index (patch order) of the first hunk touching it

    @property
    def site_key(self) -> str | None:
        """The labeller's `Class.method` key (`site_key`)."""
        return site_key(self.member.label)

    @property
    def ident(self) -> str:
        """The file-qualified method identity `<file>#<owner>.<method>` (`programs.site_identity`)."""
        return f"{self.path}#{self.member.ident}"


def _touched(patch_text: str, workspace: Path) -> tuple[list[TouchedDeclaration], int]:
    """The single reading of which declarations a fix touches (Java sources outside `src/test/`): each hunk is located
    in the start workspace (`_locate`: at its header line, else the nearest exact match of its old-side lines); a
    declaration is touched when it encloses a removed line, or encloses the lines on both sides of an insertion. Every
    enclosing declaration counts (a method of an anonymous class and its enclosing method). In hunk order, each
    declaration once (at its first hunk; within a hunk by first line, then label); with the number of unresolved hunks."""
    out: list[TouchedDeclaration] = []
    seen: set[tuple[str, int, str]] = set()
    unresolved = 0
    cache: dict[str, tuple[list[str], list[Member]] | None] = {}
    for hi, h in enumerate(parse_patch(patch_text)):
        if not h.path.endswith(".java") or "/src/test/" in f"/{h.path}":
            continue
        if h.path not in cache:
            p = Path(workspace) / h.path
            if p.is_file():
                text = p.read_text(encoding="utf-8", errors="replace")
                cache[h.path] = (text.splitlines(), java_members(text))
            else:
                cache[h.path] = None
        got = cache[h.path]
        if got is None:
            unresolved += 1
            continue
        lines, members = got
        s = _locate(h, lines)
        if s is None:
            unresolved += 1
            continue
        hit: set[Member] = set()
        for i in h.removed:
            hit |= {m for m in members if m.start <= s + i + 1 <= m.end}
        for p_ in h.inserted_before:
            hit |= {m for m in members if m.start <= s + p_ and s + p_ + 1 <= m.end}
        for m in sorted(hit, key=lambda m: (m.start, m.label)):
            key = (h.path, m.start, m.label)
            if key not in seen:
                seen.add(key)
                out.append(TouchedDeclaration(h.path, m, hi))
    return out, unresolved


def touched_declarations(patch_text: str, workspace_root: Path) -> list[TouchedDeclaration]:
    """PUBLIC (probe-mode fix-target derivation and the labeller share it): the declarations a reference fix touches
    in the start workspace, in hunk order, each once: `path`, `member` (`label` `Class.method` with the innermost
    named type, `name`, `owner`, `direct_owner`, `params` erased simple types, `start`, `name_line`, `end`,
    `constructor`), `hunk`, `site_key`, `ident`. The labeller's fault sites are exactly these declarations' `site_key`s
    and `ident`s (plus the generation-time target), so derivation and labelling agree by construction."""
    return _touched(patch_text, Path(workspace_root))[0]


def touched_methods(patch_text: str, workspace: Path) -> tuple[set[str], int]:
    """Site keys (`Class.method`) of the declarations a fix touches in the start workspace, and the number of
    unresolved hunks (Java main sources only)."""
    keys, _idents, unresolved = touched_sites(patch_text, workspace)
    return keys, unresolved


def touched_sites(patch_text: str, workspace: Path) -> tuple[set[str], set[str], int]:
    """(site keys, file-qualified method identities, unresolved hunks) of `touched_declarations`."""
    decls, unresolved = _touched(patch_text, Path(workspace))
    return {k for k in (d.site_key for d in decls) if k}, {d.ident for d in decls}, unresolved


locate_hunk = _locate  # stable name of the hunk locator for callers outside this module


def _target_key(file_and_method: str) -> str | None:
    """`path/Foo.java:method` (a composition's `target_methods` entry) as a site key."""
    path, _, meth = str(file_and_method).rpartition(":")
    cls = Path(path).stem
    return site_key(f"{cls}.{meth}") if cls and meth else None


def _target_ident(path: str, cls: str, meth: str) -> str | None:
    owner = re.split(r"[.$]", cls)[-1] if cls else ""
    return f"{path}#{owner}.{'<init>' if meth == owner else meth}" if path and owner and meth else None


@dataclass
class TaskTruth:
    task_id: str
    constituents: tuple[str, ...]  # composition order (a single task: itself)
    touched: tuple[frozenset[str], ...]  # per constituent: `Class.method` site keys
    tests: dict[str, frozenset[int]]
    workspace: Path
    unresolved_hunks: int = 0
    idents: tuple[frozenset[str], ...] = ()  # per constituent: `<file>#<owner>.<method>` identities
    fixed: tuple[bool, ...] = ()  # per constituent: it has a reference fix (a real-commit DEV bundle has none)

    def __post_init__(self) -> None:
        if len(self.idents) != len(self.touched):
            self.idents = tuple(frozenset() for _ in self.touched)
        if len(self.fixed) != len(self.touched):
            self.fixed = tuple(True for _ in self.touched)

    @property
    def union(self) -> frozenset[str]:
        return frozenset().union(*self.touched) if self.touched else frozenset()

    def test_constituents(self, test_id: Any) -> frozenset[int]:
        if len(self.constituents) == 1:
            return frozenset({0})
        k = test_key(test_id)
        return self.tests.get(k, frozenset()) if k else frozenset()

    def hit(self, label: Any, pointer: Any, js: Iterable[int]) -> bool:
        """Whether a site (label, pointer) is a fault site of any constituent in `js`: by file-qualified method identity
        when a pointer is known and the constituent has identities, else by `Class.method` key."""
        ident = site_ident(label, pointer)
        key = site_key(label)
        for j in js:
            if ident is not None and self.idents[j]:
                if ident in self.idents[j]:
                    return True
            elif key is not None and key in self.touched[j]:
                return True
        return False

    def reorder(self, row_constituents: Sequence[str]) -> "TaskTruth":
        """Indices in the row's `constituents` order (the row and composition.json name the same tasks)."""
        if len(self.constituents) < 2 or not row_constituents or list(row_constituents) == list(self.constituents):
            return self
        if sorted(row_constituents) != sorted(self.constituents):
            raise LabelRefused(f"{self.task_id}: the row's constituents differ from composition.json")
        pos = [self.constituents.index(c) for c in row_constituents]
        inv = {old: new for new, old in enumerate(pos)}
        return TaskTruth(self.task_id, tuple(row_constituents), tuple(self.touched[i] for i in pos),
                         {k: frozenset(inv[j] for j in v) for k, v in self.tests.items()}, self.workspace, self.unresolved_hunks,
                         tuple(self.idents[i] for i in pos), tuple(self.fixed[i] for i in pos))


def load_task_truth(bundle: Path) -> TaskTruth:
    """Fault sites and the failure-to-constituent map of one bundle (`<bundle>/hidden`, `<bundle>/workspace`)."""
    bundle = Path(bundle)
    hidden, ws = bundle / "hidden", bundle / "workspace"
    comp_path = hidden / "composition.json"
    if comp_path.is_file():
        comp = json.loads(comp_path.read_text(encoding="utf-8"))
        cids = tuple(str(c) for c in comp["constituents"])
        targets = list(comp.get("target_methods") or ())
        touched, idents, fixed, unresolved = [], [], [], 0
        for j, cid in enumerate(cids):
            fix = hidden / "constituents" / cid / "reference_fix.patch"
            fixed.append(fix.is_file())
            keys, ids, un = touched_sites(fix.read_text(encoding="utf-8"), ws) if fix.is_file() else (set(), set(), 0)
            unresolved += un
            if j < len(targets):
                if (t := _target_key(targets[j])):
                    keys.add(t)
                path, _, meth = str(targets[j]).rpartition(":")
                if (ti := _target_ident(path, Path(path).stem, meth)):
                    ids.add(ti)
            touched.append(frozenset(keys))
            idents.append(frozenset(ids))
        tests: dict[str, set[int]] = {}
        tmap = comp.get("constituent_hidden_tests") or comp.get("hidden_failing_tests") or {}
        for j, cid in enumerate(cids):
            for t in tmap.get(cid) or ():
                if (k := test_key(t)):
                    tests.setdefault(k, set()).add(j)
        return TaskTruth(str(comp.get("task_id") or bundle.name), cids, tuple(touched),
                         {k: frozenset(v) for k, v in tests.items()}, ws, unresolved, tuple(idents), tuple(fixed))
    meta_path = bundle / "task_meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.is_file() else {}
    fix = hidden / "reference_fix.patch"
    keys, ids, un = touched_sites(fix.read_text(encoding="utf-8"), ws) if fix.is_file() else (set(), set(), 0)
    target = (meta.get("validation_summary") or {}).get("target") or {}
    if target.get("method") and fix.is_file():
        cls = str(target.get("class_name") or Path(str(target.get("file") or "")).stem)
        if (t := site_key(f"{cls}.{target['method']}")):
            keys.add(t)
        if (ti := _target_ident(str(target.get("file") or ""), cls, str(target["method"]))):
            ids.add(ti)
    tid = str(meta.get("task_id") or bundle.name)
    return TaskTruth(tid, (tid,), (frozenset(keys),), {}, ws, un, (frozenset(ids),), (fix.is_file(),))


def target_method_lines(bundle: Path) -> int | None:
    """The generation-time target method's length in lines (`task_meta.json` `validation_summary.target`: end_line -
    start_line + 1, as `fault_inject.select_target_methods` counts it); None for a composite or when not recorded."""
    meta_path = Path(bundle) / "task_meta.json"
    if (Path(bundle) / "hidden" / "composition.json").is_file() or not meta_path.is_file():
        return None
    target = (json.loads(meta_path.read_text(encoding="utf-8")).get("validation_summary") or {}).get("target") or {}
    a, b = target.get("start_line"), target.get("end_line")
    ok = all(isinstance(x, int) and not isinstance(x, bool) for x in (a, b)) and b >= a  # type: ignore[operator]
    return b - a + 1 if ok else None  # type: ignore[operator]


def find_bundle(task_id: str, roots: Sequence[Path]) -> Path | None:
    """`<root>/<task_id>` (or up to two directory levels below a root) holding a `hidden/` directory."""
    for root in roots:
        for pattern in (task_id, f"*/{task_id}", f"*/*/{task_id}"):
            for cand in sorted(Path(root).glob(pattern)):
                if (cand / "hidden").is_dir():
                    return cand
    return None


# --------------------------------------------------------------------------------------------------
# Labelling rules (pure: content in, content-free out)
# --------------------------------------------------------------------------------------------------


Site = tuple[str, "str | None"]  # (label, pointer)


def _site(v: Any) -> tuple[Any, Any]:
    """(label, pointer) of an option or an answer: a `{site|frame|label, pointer}` mapping or a bare label."""
    if isinstance(v, Mapping):
        return v.get("site") or v.get("frame") or v.get("label"), v.get("pointer")
    return v, None


def _options(check: Mapping[str, Any]) -> list[tuple[Any, Any]] | None:
    """The fault-site question's options in order: `options` (Q1: the candidates `{site, pointer, via}`), else the
    older `listed_frames` labels; None when not recorded."""
    raw = check.get("options", check.get("candidates", check.get("listed_frames")))
    if not isinstance(raw, (list, tuple)):
        return None
    return [_site(o) for o in raw]


def is_fault_site_check(check: Mapping[str, Any]) -> bool:
    return check.get("semantic_kind") == FAULT_SITE or check.get("oracle_kind") == "triage_fault_site"


def _pointer_of(label: Any, options: Sequence[tuple[Any, Any]] | None) -> Any:
    """The pointer of a listed option with this label (the first), else None."""
    for lab, ptr in options or ():
        if lab == label:
            return ptr
    return None


def site_answer_correct(answer: Any, truth: TaskTruth, js: Iterable[int], options: Sequence[tuple[Any, Any]] | None,
                        first_option: Any = None) -> bool | None:
    """The fault-site rule for one answer (None: not determinable). A named answer is correct when it is a fault site
    of the constituents `js` (its pointer: the answer's own, else the listed option's); NONE is correct when no option
    is one; without the options, NONE is still wrong when `first_option` (the rule's answer) is one."""
    js = list(js)
    label, pointer = _site(answer)
    if label is None:
        return None
    a = str(label).strip()
    if not a or a.upper() == "NONE":
        if options is None:
            return False if first_option is not None and truth.hit(*_site(first_option), js) else None
        return not any(truth.hit(lab, ptr, js) for lab, ptr in options if lab)
    if a.startswith("unlisted:") or a == "unparsed":
        return False
    return truth.hit(a, pointer if pointer is not None else _pointer_of(a, options), js)


def _yes_no(answer: Any) -> bool | None:
    if answer is None:
        return None
    a = str(answer).strip().strip("`*_ .").upper()
    if a.startswith("YES"):
        return True
    if a.startswith("NO"):
        return False
    return None


_PTR_RE = re.compile(r"(?P<path>[\w./$-]+\.java):(?P<line>\d+)")


def _resolve(ref: Any, truth: TaskTruth, cache: dict[str, list[Member] | None]) -> set[str]:
    """What a reference names: for a `path.java:line` pointer the file-qualified identities of the declarations
    enclosing that line of the start workspace (`<file>#<owner>.<method>`); else a `Class.method` key, or a bare
    method name (`*.name`)."""
    if not isinstance(ref, str) or not ref.strip():
        return set()
    m = _PTR_RE.search(ref)
    if m:
        rel = m.group("path").lstrip("./")
        if rel not in cache:
            p = truth.workspace / rel
            cache[rel] = java_members(p.read_text(encoding="utf-8", errors="replace")) if p.is_file() else None
        mem = cache[rel]
        if mem:
            return idents_at(mem, rel, int(m.group("line")))
    k = site_key(ref.split("@")[0])
    if k:
        return {k}
    name = ref.strip().split("@")[0].split("(")[0].strip()
    return {f"*.{name}"} if re.fullmatch(r"[\w$<>]+", name) else set()


def _matches(keys: set[str], truth: TaskTruth, js: Iterable[int]) -> bool:
    for j in js:
        for k in keys:
            if "#" in k:
                if k in truth.idents[j] or (not truth.idents[j] and site_key(k) in truth.touched[j]):
                    return True
            elif k.startswith("*."):
                if any(s.split(".", 1)[1] == k[2:] for s in truth.touched[j]):
                    return True
            elif k in truth.touched[j]:
                return True
    return False


def label_check(check: Mapping[str, Any], truth: TaskTruth, cache: dict[str, list[Member] | None]) -> dict[str, Any]:
    """Label of one check: `semantic_kind`, `correct`, `rule_correct` (the rule baseline: Q1's first candidate),
    `rule_frame_correct` (the older first-production-frame rule, a second, descriptive baseline), `constituent`,
    `reason` (content-free)."""
    k = len(truth.constituents)
    every = range(k)
    blank = {"rule_frame_correct": None, "attainable": None, "answer_none": None, "n_options": None, "truth_yes": None}
    if not LE.is_semantic_check(check):
        js = truth.test_constituents(check.get("test_id") or check.get("item"))
        if not js:
            keys = _resolve(check.get("item"), truth, cache)
            js = frozenset(j for j in every if _matches(keys, truth, [j]))
        return {"semantic_kind": None, "correct": None, "rule_correct": None, **blank,
                "constituent": next(iter(js)) if len(js) == 1 else None, "reason": "attribution"}
    kind = str(check.get("semantic_kind") or {"triage_fault_site": FAULT_SITE, "locate_same_change": SAME_CHANGE}.get(
        str(check.get("oracle_kind") or ""), ""))
    if kind in (FAULT_SITE, SAME_CHANGE) and not all(truth.fixed):
        # A task (or a constituent) without a reference fix (a real-commit DEV bundle) has no semantic ground truth.
        return {"semantic_kind": kind, "correct": None, "rule_correct": None, **blank, "constituent": None,
                "reason": "no_reference_fix"}
    if kind == FAULT_SITE:
        js = truth.test_constituents(check.get("test_id") or check.get("item"))
        if not js:
            return {"semantic_kind": kind, "correct": None, "rule_correct": None, **blank, "constituent": None,
                    "reason": "test_unmapped"}
        if not any(truth.touched[j] or truth.idents[j] for j in js):
            return {"semantic_kind": kind, "correct": None, "rule_correct": None, **blank, "constituent": None, "reason": "no_truth"}
        opts = _options(check)
        rule_answer = check.get("rule_answer")
        if opts is None and isinstance(rule_answer, str) and rule_answer.strip().upper() == "NONE":
            opts = []  # the rule answers NONE exactly when no option is listed
        first = (opts[0] if opts else None) if opts is not None else rule_answer
        answer = check.get("model_answer", check.get("answer"))
        correct = site_answer_correct(answer, truth, js, opts, first)
        rule = site_answer_correct(rule_answer, truth, js, opts, first) if rule_answer is not None else None
        frame_answer = check.get("rule_answer_frame")
        rule_frame = site_answer_correct(frame_answer, truth, js, opts, first) if frame_answer is not None else None
        reason = "labelled" if correct is not None else ("no_options" if opts is None else "no_answer")
        if opts is not None:
            attainable: bool | None = any(truth.hit(lab, ptr, js) for lab, ptr in opts if lab)
        else:  # without the options only a fault-site first option (the rule's answer) settles it
            attainable = True if first is not None and truth.hit(*_site(first), js) else None
        a_label = _site(answer)[0]
        return {"semantic_kind": kind, "correct": correct, "rule_correct": rule, "rule_frame_correct": rule_frame,
                "attainable": attainable,
                "answer_none": None if a_label is None else str(a_label).strip().upper() in ("", "NONE"),
                "n_options": len(opts) if opts is not None else None, "truth_yes": None,
                "constituent": next(iter(js)) if len(js) == 1 and k > 1 else (0 if k == 1 else None), "reason": reason}
    if kind == SAME_CHANGE:
        if not any(truth.touched[j] or truth.idents[j] for j in every):
            return {"semantic_kind": kind, "correct": None, "rule_correct": None, **blank, "constituent": None, "reason": "no_truth"}
        tkeys = _resolve(check.get("target"), truth, cache)
        if not tkeys:
            return {"semantic_kind": kind, "correct": None, "rule_correct": None, **blank, "constituent": None,
                    "reason": "unresolved_target"}
        js = frozenset(j for j in every if _matches(tkeys, truth, [j]))
        if not js:  # "the same change as the target" has no true answer when the target needs no change
            return {"semantic_kind": kind, "correct": None, "rule_correct": None, **blank, "constituent": None,
                    "reason": "target_not_fault_site"}
        ckeys = _resolve(check.get("candidate") or check.get("item"), truth, cache)
        if not ckeys:
            return {"semantic_kind": kind, "correct": None, "rule_correct": None, **blank, "constituent": None,
                    "reason": "unresolved_candidate"}
        truth_yes = _matches(ckeys, truth, js)
        ans = _yes_no(check.get("model_answer", check.get("answer")))
        rule_ans = _yes_no(check.get("rule_answer")) if check.get("rule_answer") is not None else None
        return {"semantic_kind": kind,
                "correct": None if check.get("model_answer", check.get("answer")) is None else (ans is not None and ans == truth_yes),
                "rule_correct": None if check.get("rule_answer") is None else (rule_ans is not None and rule_ans == truth_yes),
                **blank, "truth_yes": truth_yes,
                "constituent": next(iter(js)) if len(js) == 1 and k > 1 else (0 if k == 1 else None), "reason": "labelled"}
    return {"semantic_kind": None, "correct": None, "rule_correct": None, **blank, "constituent": None,
            "reason": "unknown_semantic_kind"}


def _defect_index(defects: Any) -> dict[str, int]:
    out: dict[str, int] = {}
    for i, d in enumerate(defects if isinstance(defects, list) else ()):
        if isinstance(d, Mapping):
            for rk in d.get("records") or ():
                out.setdefault(str(rk), i)
    return out


def label_decomposition(output: Mapping[str, Any], truth: TaskTruth) -> dict[str, Any] | None:
    """Content-free decomposition label of one triage output (its `failures`; None when it has none): per record, its
    own constituents (`constituents`; `constituent` when exactly one), whether the LM was asked about it (`asked`: it
    carries an `lm_fault_site`), the LM's and the rule's defect, and which of its OWN constituents' fault sites the
    LM's, the rule's (first candidate) and the first-frame rule's site hit (a record never credits another
    constituent); `listed[j]`: constituent j's fault site is among the candidate options of one of j's own records;
    Q1's counts (`TRIAGE_COUNTS`) when the output has them."""
    recs = output.get("failures", output.get("records"))
    if not isinstance(recs, list) or not recs:
        return None
    k = len(truth.constituents)
    lm_idx, rule_idx = _defect_index(output.get("defects")), _defect_index(output.get("rule_defects"))
    listed: set[int] = set()
    saw_options = False
    rows = []
    for rec in recs:
        if not isinstance(rec, Mapping):
            continue
        key = str(rec.get("key") or rec.get("record") or rec.get("id") or "")
        is_test = key.startswith("test:") or rec.get("kind") == "test" or bool(rec.get("test"))
        js = sorted(truth.test_constituents(rec.get("test") or key) if is_test else frozenset())
        opts = _options(rec)
        hits = {}
        for who, field_ in (("lm", "lm_fault_site"), ("rule", "rule_fault_site"), ("rule_frame", "rule_fault_site_frame")):
            label_, ptr = _site(rec.get(field_))
            ptr = ptr if ptr is not None else _pointer_of(label_, opts)
            hits[who] = [j for j in js if label_ and str(label_).upper() != "NONE" and truth.hit(label_, ptr, [j])]
        if opts is not None:
            saw_options = True
            listed |= {j for j in js if any(truth.hit(lab, ptr, [j]) for lab, ptr in opts if lab)}
        rows.append({"constituent": js[0] if len(js) == 1 else None, "constituents": js,
                     "asked": isinstance(rec.get("lm_fault_site"), Mapping) if is_test else False,
                     "lm_defect": lm_idx.get(key), "rule_defect": rule_idx.get(key),
                     "lm_hits": hits["lm"], "rule_hits": hits["rule"], "rule_frame_hits": hits["rule_frame"]})
    counts = {c: output[c] for c in TRIAGE_COUNTS if isinstance(output.get(c), int) and not isinstance(output.get(c), bool)}
    return {"records": rows, "listed": [j in listed for j in range(k)] if saw_options else None, "n_constituents": k,
            **counts}


def is_pilot_development(row: Mapping[str, Any]) -> bool:
    """A row of one of pilot B's DEV composites: the runner marks it `cg_role: pilot_development` and
    `pilot_development: true`; either marker counts (exclusion fails safe)."""
    return row.get("split") == "DEV" and (str(row.get("cg_role") or "") == PILOT_DEVELOPMENT or row.get("pilot_development") is True)


def protection(row: Mapping[str, Any], roles: Iterable[str] | None = None) -> str | None:
    """Why a row's task opens only after the analysis freeze (the runner's `task_protection`, on content-free rows).
    `roles`: the task's composite roles in the analysis's own routing (`lid_eval_analysis.load_routing`); a task it
    gives `unseen_combination` is protected whatever the row claims. Otherwise a pilot-development DEV row is not
    protected only when it says so in every field, strictly: `cg_role: pilot_development`, `pilot_development` true,
    `evaluation_only` not true, purpose `pilot` or `reference`, not confirmatory (pilot B; the runner's rule); every
    other DEV composite or evaluation-only DEV row is."""
    if UNSEEN_COMBINATION in set(roles or ()):
        return "an evaluation-only DEV task"
    split, panel = row.get("split"), row.get("panel")
    if split == "HOLDOUT":
        return "a HOLDOUT task"
    if split == "PROSPECTIVE" and panel != "pilot":
        return "a confirmatory-panel task" if panel == "confirmatory" else "a PROSPECTIVE task outside the pilot panel"
    if split == "DEV" and (LE.is_composite(row.get("kind")) or row.get("evaluation_only") is True):
        if (str(row.get("cg_role") or "") == PILOT_DEVELOPMENT and row.get("pilot_development") is True
                and row.get("evaluation_only") is not True and row.get("purpose") in PILOT_DEVELOPMENT_PURPOSES
                and row.get("confirmatory") is not True):
            return None
        return "an evaluation-only DEV task"
    return None


def check_output_private(out: Path) -> None:
    """Labels derive from hidden reference fixes: refuse an output inside the repository or inside any git work tree
    unless it is in a persistent private directory, and never a symlink there (`frozen_eval.check_custody`'s rule for
    private outputs), whatever the rows hold."""
    given = Path(out).expanduser()
    p = given.resolve()
    in_repo = p == REPO_ROOT or REPO_ROOT in p.parents
    tree = git_work_tree(p)
    if not in_repo and tree is None:
        return
    from .frozen_eval import persistent_private_dir_ok

    ok, reason = persistent_private_dir_ok(given.parent)
    if ok and given.is_symlink():
        ok, reason = False, f"{given} is a symlink"
    if ok:
        return
    if in_repo:
        raise LabelRefused(f"refusing to write labels to {p}: it lies in the repository; labels live in a private directory "
                           f"(not a persistent private directory: {reason})")
    raise LabelRefused(f"refusing to write labels to {p}: it lies in the git work tree {tree}; labels live in a "
                       f"private directory (not a persistent private directory: {reason})")


def git_work_tree(path: Path) -> Path | None:
    """The git work tree holding `path` (nearest existing ancestor), or None."""
    p = Path(path).expanduser().resolve()
    while not p.exists() and p != p.parent:
        p = p.parent
    if p.is_file():
        p = p.parent
    try:
        r = subprocess.run(["git", "-C", str(p), "rev-parse", "--show-toplevel"], capture_output=True, text=True, timeout=30)
        if r.returncode == 0 and r.stdout.strip():
            return Path(r.stdout.strip()).resolve()
    except (OSError, subprocess.SubprocessError):
        pass
    return next((q for q in (p, *p.parents) if (q / ".git").exists()), None)


_ROW_KEYS = frozenset({"schema", "label", "source", "record", "eval_id", "task_id", "split", "panel", "kind", "call_index",
                       "check", "sub_call", "oracle_kind", "semantic_kind", "correct", "rule_correct", "rule_frame_correct", "constituent",
                       "attainable", "answer_none", "n_options", "truth_yes",
                       "n_constituents", "reason", "records", "listed", "labeller_sha256", "confirmatory", "rows", "skipped",
                       "unresolved_hunks", "tasks_without_reference_fix", "target_method_lines", *TRIAGE_COUNTS})
_REC_KEYS = frozenset({"constituent", "constituents", "asked", "lm_defect", "rule_defect", "lm_hits", "rule_hits", "rule_frame_hits"})
_PATTERNS = {"check": re.compile(r"^\d*:[a-z][a-z0-9_]{0,63}:\d+$"), "oracle_kind": re.compile(r"^[a-z][a-z0-9_]{0,63}$"),
             "semantic_kind": re.compile(r"^[a-z][a-z0-9_]{0,63}$"), "labeller_sha256": re.compile(r"^[0-9a-f]{64}$"),
             "kind": re.compile(r"^(single|composite[2-9])$")}
_ENUMS = {"schema": {LABEL_SCHEMA}, "label": {"meta", "task", "check", "decomposition"}, "source": {"probe", "eval"},
          "reason": set(REASONS), "split": set(LE.SPLITS), "panel": {"pilot", "confirmatory", "probe_only"}}
_IDS = ("record", "eval_id", "task_id")


def _int_or_none(v: Any) -> bool:
    return v is None or (isinstance(v, int) and not isinstance(v, bool))


def assert_content_free(rows: Sequence[Mapping[str, Any]], known: Mapping[str, set[str]]) -> None:
    """Every key is declared, every string is an identifier of the content-free inputs (`known`), a fixed vocabulary
    or a pattern-checked kind/id, and every other value is a bool, an int, None or a list of those; raises
    `LabelRefused` otherwise."""
    def bad(why: str) -> LabelRefused:
        return LabelRefused(f"refusing to write labels: {why}")

    for row in rows:
        for k, v in row.items():
            if k not in _ROW_KEYS:
                raise bad(f"undeclared key {k!r}")
            if k in _IDS:
                if v not in known.get(k, set()):
                    raise bad(f"{k} is not an identifier of the content-free inputs")
            elif k in _ENUMS:
                if v is not None and v not in _ENUMS[k]:
                    raise bad(f"{k} outside its vocabulary")
            elif k in _PATTERNS:
                if v is not None and not (isinstance(v, str) and _PATTERNS[k].fullmatch(v)):
                    raise bad(f"{k} does not match its pattern")
            elif k == "records":
                for rec in v or ():
                    if not isinstance(rec, Mapping) or set(rec) - _REC_KEYS:
                        raise bad("a decomposition record with undeclared keys")
                    for rk, rv in rec.items():
                        if isinstance(rv, list):
                            if not all(_int_or_none(x) for x in rv):
                                raise bad("a non-integer index")
                        elif rk == "asked":
                            if not isinstance(rv, bool):
                                raise bad("asked must be a bool")
                        elif not _int_or_none(rv):
                            raise bad("a non-integer index")
            elif k == "listed":
                if v is not None and not (isinstance(v, list) and all(isinstance(x, bool) for x in v)):
                    raise bad("listed must be booleans")
            elif k == "skipped":
                if not (isinstance(v, Mapping) and all(re.fullmatch(r"[a-z_]+(:[a-z_]*)?", str(kk)) and isinstance(vv, int)
                                                       for kk, vv in v.items())):
                    raise bad("skipped must count fixed reasons")
            elif not (v is None or isinstance(v, (bool, int))):
                raise bad(f"{k} must be a bool, an int or None")


def _json_file(path: Path) -> Any:
    text = Path(path).read_text(encoding="utf-8")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return [json.loads(ln) for ln in text.splitlines() if ln.strip()]


def _private_probe_record(path: Any) -> tuple[list[Mapping[str, Any]], Mapping[str, Any] | None] | None:
    """(full checks, program output) of a probe call's private record (`evoh.probe_private/v1`: the program result
    under `result`); None when it is missing."""
    if not path or not Path(str(path)).is_file():
        return None
    raw = _json_file(Path(str(path)))
    if isinstance(raw, list):
        raw = raw[-1] if raw else {}
    if not isinstance(raw, Mapping):
        return None
    res = raw.get("result") if isinstance(raw.get("result"), Mapping) else raw
    checks = [c for c in (res.get("subcall_checks") or raw.get("subcall_checks") or raw.get("checks") or ())
              if isinstance(c, Mapping)]
    out = res.get("output", raw.get("output"))
    return checks, out if isinstance(out, Mapping) else None


def _failure_options(output: Mapping[str, Any] | None) -> dict[str, list[Any]]:
    """Per failure record key of a triage output: the fault-site question's options (`candidates`, else the older
    `listed_frames`)."""
    out: dict[str, list[Any]] = {}
    for f in (output or {}).get("failures", (output or {}).get("records")) or ():
        if not isinstance(f, Mapping):
            continue
        opts = next((f[k] for k in ("candidates", "options", "listed_frames") if isinstance(f.get(k), list)), None)
        if opts is not None:
            out[str(f.get("key") or "")] = list(opts)
    return out


def _sidecar_program_calls(run_dir: Any) -> list[Mapping[str, Any]] | None:
    if not run_dir:
        return None
    for p in sorted((Path(str(run_dir)) / "evoh").glob("repos/*/sessions/*.json")):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        return [c for c in data.get("program_calls") or () if isinstance(c, Mapping)]
    return None


def _same_checks(private: Sequence[Mapping[str, Any]], summary: Sequence[Mapping[str, Any]]) -> bool:
    return LE.check_ids(private) == LE.check_ids(summary)


def label(*, probe_dirs: Sequence[Path] = (), eval_dirs: Sequence[Path] = (), task_roots: Sequence[Path] = (),
          out: Path, confirmatory: bool = False, freeze_path: Path | None = None, spec_path: Path | None = None,
          thresholds_path: Path | None = None) -> dict[str, Any]:
    """`evoh lid-eval label`: content-free labels of every probe call (checks and triage decompositions) and every
    evaluation run's program-call checks. Returns counts only."""
    from . import lid_eval_analysis as A

    check_output_private(Path(out))
    probe_rows = PA.load_probe_dirs(probe_dirs) if probe_dirs else []
    eval_rows = LE.load_eval_dirs(eval_dirs) if eval_dirs else []
    code_hash = A.analysis_code_sha256(spec_path=Path(spec_path) if spec_path else A.SPEC_PATH,
                                       thresholds_path=Path(thresholds_path) if thresholds_path else LE.THRESHOLDS_PATH)
    if confirmatory:
        frozen = A._frozen_hash(freeze_path)
        if frozen is None:
            raise LabelRefused(f"confirmatory labelling refused: no freeze record at {freeze_path or A.FREEZE_PATH}")
        if frozen != code_hash:
            raise LabelRefused(f"confirmatory labelling refused: analysis code hash {code_hash} differs from the frozen {frozen}")
    try:  # the analysis's own routing decides which DEV tasks are protected composites, never a row's claim
        roles, _info = A.load_routing(A.load_spec(Path(spec_path) if spec_path else None))
    except A.InputRefused as e:
        raise LabelRefused(f"labelling {e}") from None
    skipped: Counter[str] = Counter()
    todo: list[tuple[str, Mapping[str, Any]]] = []
    for source, rows in (("probe", probe_rows), ("eval", eval_rows)):
        for r in rows:
            purpose = r.get("purpose")
            if confirmatory:
                if is_pilot_development(r):  # development evidence only, whatever its purpose
                    skipped[f"cg_role:{PILOT_DEVELOPMENT}"] += 1
                    continue
                if purpose != "confirmatory":
                    skipped[f"purpose:{purpose or 'none'}"] += 1
                    continue
            else:
                why = protection(r, roles.get(str(r.get("task_id"))))
                if why is not None or purpose == "confirmatory":
                    raise LabelRefused(f"labelling refused without --confirmatory: {source} row of {r.get('task_id')} "
                                       f"({why or 'purpose confirmatory'}) opens only after the analysis freeze")
                if purpose is not None and purpose not in PILOT_PURPOSES:
                    skipped[f"purpose:{purpose}"] += 1
                    continue
            if not r.get("completed"):
                skipped["not_completed"] += 1
                continue
            todo.append((source, r))
    truths: dict[str, TaskTruth | None] = {}
    lines_of: dict[str, int | None] = {}
    no_fix: set[str] = set()
    caches: dict[str, dict[str, list[Member] | None]] = {}
    labels: list[dict[str, Any]] = []
    unresolved = 0
    for source, r in todo:
        tid = r["task_id"]
        if tid not in truths:
            b = find_bundle(tid, [Path(x) for x in task_roots])
            truths[tid] = load_task_truth(b) if b is not None else None
            if b is not None:
                lines_of[tid] = target_method_lines(b)
            if truths[tid] is not None:
                unresolved += truths[tid].unresolved_hunks  # type: ignore[union-attr]
        truth = truths[tid]
        if truth is None:
            skipped["no_bundle"] += 1
            continue
        truth = truth.reorder(r.get("constituents") or ()) if len(truth.constituents) > 1 else truth
        if not all(truth.fixed):
            no_fix.add(tid)
        cache = caches.setdefault(tid, {})
        base = {"schema": LABEL_SCHEMA, "source": source, "record": r["key"], "eval_id": r.get("eval_id"), "task_id": tid,
                "split": r["split"], "panel": r.get("panel"), "kind": r["kind"], "n_constituents": len(truth.constituents)}
        if source == "probe":
            got = _private_probe_record(r.get("private_record"))
            if got is None:
                skipped["no_private_record"] += 1
                continue
            checks, output = got
            if not _same_checks(checks, r.get("checks") or ()):
                skipped["check_mismatch"] += 1
                continue
            opts = _failure_options(output)
            checks = [dict(c, options=opts[str(c.get("item"))]) if is_fault_site_check(c) and "options" not in c
                      and str(c.get("item")) in opts else c for c in checks]
            calls = [(0, checks)]
            if output is not None and all(truth.fixed) and (d := label_decomposition(output, truth)) is not None:
                labels.append({**base, "label": "decomposition", "call_index": 0, **d})
        else:
            row_calls = [c for c in r.get("program_calls") or () if isinstance(c, Mapping)]
            if not row_calls:
                continue
            pcs = _sidecar_program_calls(r.get("run_dir"))
            if pcs is None:
                skipped["no_private_record"] += 1
                continue
            if len(pcs) != len(row_calls):
                skipped["check_mismatch"] += 1
                continue
            calls = []
            for ci, (pc, rc) in enumerate(zip(pcs, row_calls)):
                full = [c for c in pc.get("subcall_checks") or () if isinstance(c, Mapping)]
                if not _same_checks(full, [c for c in rc.get("subcall_checks") or () if isinstance(c, Mapping)]):
                    skipped["check_mismatch"] += 1
                    continue
                calls.append((ci, full))
        for ci, checks in calls:
            for cid, c in zip(LE.check_ids(checks), checks):
                if c.get("linked") is not True:
                    continue
                if not LE.is_semantic_check(c) and len(truth.constituents) < 2:
                    continue
                lab = label_check(c, truth, cache)
                sc = LE._int(c.get("sub_call"))
                labels.append({**base, "label": "check", "call_index": ci, "check": cid, "sub_call": sc,
                               "oracle_kind": str(c.get("oracle_kind") or "unknown"), **lab})
    meta = {"schema": LABEL_SCHEMA, "label": "meta", "labeller_sha256": code_hash, "confirmatory": bool(confirmatory),
            "rows": len(labels), "skipped": dict(skipped), "unresolved_hunks": unresolved,
            "tasks_without_reference_fix": len(no_fix)}
    tasks = [{"schema": LABEL_SCHEMA, "label": "task", "task_id": t, "target_method_lines": n} for t, n in sorted(lines_of.items())]
    rows = [meta, *tasks, *labels]
    known = {"record": {r["key"] for _, r in todo}, "eval_id": {r.get("eval_id") for _, r in todo} | {None},
             "task_id": {r["task_id"] for _, r in todo}}
    # Content-free or nothing is written (the output's privacy was checked before anything was read).
    assert_content_free(rows, known)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    tmp.write_text("".join(json.dumps(x, sort_keys=True) + "\n" for x in rows), encoding="utf-8")
    os.replace(tmp, out)
    by_kind = Counter((x["label"], x.get("semantic_kind") or "-", x.get("reason") or "-") for x in labels)
    return {"out": str(out), "rows": len(labels), "skipped": dict(skipped), "unresolved_hunks": unresolved,
            "tasks_without_reference_fix": len(no_fix),
            "labeller_sha256": code_hash,
            "by_kind": {"|".join(k): v for k, v in sorted(by_kind.items())}}

"""Deterministic per-run change model, entry-point locator, and LCS divergence finder (evoh-b §B-2, Phase 2).

Builds structured, zero-LLM observations before any adaptive analysis runs:
- Normalized diff hunks and touched files, with each hunk's added/removed line numbers;
- Touched methods with modifiers (`static` vs instance, visibility, return type, parameter signature).
  Declarations come from changed lines; BODY-ONLY edits are found by mapping hunk line ranges onto
  the enclosing method of the post-change (and pre-change) FILE CONTENT, never from hunk headers;
- Per-hunk enclosing block (the innermost control statement around the edit) and added guards, so
  two runs that edit the same method on different comparison paths are told apart;
- Deterministic API delta (source declarations plus an optional bytecode delta from
  `core/bytecode_api.change_model_dict`);
- Sibling, overloaded, and delegating entry-point enumeration (`locate_entry_points_in_source`,
  exact `<Class>.java` file match);
- Cross-run agree/disagree table (explicitly labelled `"observation"`, never `"mechanism"`);
- For code in other languages, a diff-level model (`kind="diff"`: changed files, hunks and their added/removed
  lines; no method, entry-point or API parsing), so B1 runs on any task;
- LCS alignment over normalized `(tool, target)` event keys; the first divergence is the first
  unmatched event along that alignment, reported as decisive only when the runs' outcomes differ.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

from .projection import ProjectedTrace, TraceEvent
from .records import sha256_text
from .substrate_v2 import RunView

_DIFF_FILE_RE = re.compile(r"^\+\+\+ b/(.+)$")
_HUNK_HDR_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(?:\s*(.*))?$")
_JAVA_METHOD_RE = re.compile(
    r"^\s*(?:@\w+(?:\([^)]*\))?\s*)*"
    r"(?P<mods>(?:(?:public|protected|private|static|final|synchronized|abstract|default|native|strictfp)\s+)*)"
    r"(?:<[^>]+>\s+)?"
    r"(?P<ret>[A-Za-z0-9_$.<>?,\[\]\s]+?)\s+"
    r"(?P<name>[A-Za-z_][A-Za-z0-9_]*)\s*"
    r"\((?P<params>[^)]*)\)\s*(?:throws\s+[A-Za-z0-9_$,.\s]+)?\{?"
)
_JAVA_DECL_START_RE = re.compile(
    r"^\s*(?:@\w+(?:\([^)]*\))?\s*)*"
    r"(?:(?:public|protected|private|static|final|synchronized|abstract|default|native|strictfp)\s+)*"
    r"(?:<[^>]+>\s+)?[A-Za-z0-9_$.<>?,\[\]\s]*?[A-Za-z_][A-Za-z0-9_]*\s*\([^)]*$"
)
_JAVA_CLASS_DECL_RE = re.compile(
    r"^\s*(?:@\w+(?:\([^)]*\))?\s*)*(?:(?:public|protected|private|static|final|abstract|sealed|non-sealed|strictfp)\s+)*"
    r"(?:class|interface|enum|record)\s+([A-Za-z_][A-Za-z0-9_]*)",
    re.M,
)
_NON_METHODS = frozenset({"if", "for", "while", "switch", "catch", "try", "else", "return", "new", "throw", "assert", "synchronized"})
# Statement keywords that can never be part of a declaration's return type (`return new StringBuilder()`).
_STATEMENT_KEYWORDS = frozenset(
    {"return", "new", "throw", "else", "case", "yield", "assert", "await", "goto", "import", "package", "do", "this", "super"}
)
_MODIFIERS = frozenset({"public", "protected", "private", "static", "final", "synchronized", "abstract", "default", "native", "strictfp"})
_CONTROL_HEADER_RE = re.compile(r"\b(if|else\s+if|else|for|while|switch|try|catch|finally|do|synchronized)\b")


@dataclass(frozen=True)
class DiffHunk:
    file_path: str
    old_start: int
    old_count: int
    new_start: int
    new_count: int
    context_header: str
    added_lines: tuple[str, ...]
    removed_lines: tuple[str, ...]
    hunk_sha256: str
    added_line_numbers: tuple[int, ...] = ()  # post-change line numbers of added lines
    removed_line_numbers: tuple[int, ...] = ()  # pre-change line numbers of removed lines
    body: tuple[str, ...] = ()  # raw hunk body lines with their ' ', '+', '-' prefixes
    enclosing_methods: tuple[str, ...] = ()  # filled when file content is available
    enclosing_blocks: tuple[str, ...] = ()  # innermost control statement(s) around the added/removed lines
    added_guards: tuple[str, ...] = ()  # `if (...)` conditions introduced by the hunk


@dataclass(frozen=True)
class MethodSignature:
    file_path: str
    class_name: str
    method_name: str
    modifiers: tuple[str, ...]
    is_static: bool
    return_type: str
    params: str
    line: int = 0
    change_kind: str = "modified"  # "added" | "removed" | "modified" | "existing" | "body"

    @property
    def qualified(self) -> str:
        mod = "static " if self.is_static else "instance "
        cls_prefix = f"{self.class_name}." if self.class_name else ""
        return f"{mod}{cls_prefix}{self.method_name}({self.params})"


@dataclass(frozen=True)
class EntryPointInfo:
    file_path: str
    class_name: str
    method_name: str
    is_static: bool
    params: str
    relation: str  # "target" | "overload" | "delegate" | "sibling"
    line: int
    delegates_to: str | None = None


@dataclass(frozen=True)
class MethodRange:
    """A method/constructor declaration and its body line range in one file's content."""

    signature: MethodSignature
    decl_line: int
    body_start: int  # line holding the opening brace
    body_end: int  # line holding the matching closing brace


@dataclass(frozen=True)
class RunChangeModel:
    """Deterministic change model for one candidate rollout."""

    run_id: str
    label: str
    changed_files: tuple[str, ...]
    hunks: tuple[DiffHunk, ...]
    touched_methods: tuple[MethodSignature, ...]
    api_deltas: tuple[str, ...]
    entry_points: tuple[EntryPointInfo, ...] = ()
    bytecode_api_delta: Mapping[str, Any] = field(default_factory=dict)
    observation_kind: str = "observation"  # Never "mechanism"
    content_mapped_files: tuple[str, ...] = ()  # files whose hunks were mapped onto file content
    model_kind: str = "java"  # "java" (methods, entry points, API delta) | "diff" (files and hunks only)

    def line_stats(self) -> dict[str, tuple[int, int]]:
        """`file -> (added lines, removed lines)` over the hunks."""
        out: dict[str, tuple[int, int]] = {}
        for h in self.hunks:
            a, r = out.get(h.file_path, (0, 0))
            out[h.file_path] = (a + len(h.added_lines), r + len(h.removed_lines))
        return out

    def body_edited_methods(self) -> tuple[MethodSignature, ...]:
        return tuple(m for m in self.touched_methods if m.change_kind == "body")

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "label": self.label,
            "observation_kind": self.observation_kind,
            "changed_files": list(self.changed_files),
            "hunks": [{k: v for k, v in asdict(h).items() if k != "body"} for h in self.hunks],
            "touched_methods": [asdict(m) for m in self.touched_methods],
            "api_deltas": list(self.api_deltas),
            "entry_points": [asdict(ep) for ep in self.entry_points],
            "bytecode_api_delta": dict(self.bytecode_api_delta),
            "content_mapped_files": list(self.content_mapped_files),
            **({"model_kind": self.model_kind, "line_stats": {k: list(v) for k, v in self.line_stats().items()}}
               if self.model_kind != "java" else {}),
        }


def _parse_method_line(line: str, *, file_path: str, class_name: str, line_no: int, change_kind: str) -> MethodSignature | None:
    stripped = line.strip()
    if not stripped or stripped.startswith(("//", "*", "/*", "import ", "package ", "@interface")):
        return None
    if "=" in stripped.split("(", 1)[0] or "->" in stripped.split("(", 1)[0]:
        return None  # assignment or lambda, not a declaration
    m = _JAVA_METHOD_RE.match(stripped)
    if not m:
        return None
    name = m.group("name")
    if name in _NON_METHODS:
        return None
    mods = [tok for tok in m.group("mods").split() if tok]
    ret_tokens = " ".join(m.group("ret").split()).split(" ")
    if any(tok in _STATEMENT_KEYWORDS for tok in ret_tokens) or "=" in " ".join(ret_tokens) or ";" in " ".join(ret_tokens):
        return None  # e.g. `return new StringBuilder();` is a statement, not a method `StringBuilder`
    while ret_tokens and ret_tokens[0] in _MODIFIERS:  # optional-mods backtracking: modifiers landed in `ret`
        mods.append(ret_tokens.pop(0))
    ret = " ".join(t for t in ret_tokens if t)
    if not ret:
        if name != class_name:
            return None
        ret = "<init>"  # constructor
    if ret in _NON_METHODS:
        return None
    rest = stripped[m.end():].strip()
    if not m.group(0).rstrip().endswith("{") and rest and not rest.startswith(("{", "//", "/*", ";")):
        return None  # trailing code (`foo(x).bar()`, `x) + y;`) means a call expression
    if stripped.endswith(";") and not ({"abstract", "native"} & set(mods)) and "{" not in stripped:
        # Interface/abstract declarations end with `;` but call statements also do; accept only
        # when the "return type" is a plain type token (no dots/keywords), as in `String name();`.
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_<>?,\[\]\s]*", ret):
            return None
    params = " ".join(m.group("params").split())
    return MethodSignature(
        file_path=file_path,
        class_name=class_name,
        method_name=name,
        modifiers=tuple(mods),
        is_static="static" in mods,
        return_type=ret,
        params=params,
        line=line_no,
        change_kind=change_kind,
    )


def primary_class_name(text: str, *, file_stem: str = "") -> str:
    """The class a Java file declares: the declaration named like the file, else the first real one."""
    names = _JAVA_CLASS_DECL_RE.findall(_strip_comments_keep_lines(text))
    if file_stem and file_stem in names:
        return file_stem
    return names[0] if names else file_stem


def _strip_comments_keep_lines(text: str) -> str:
    """Remove comments and string/char literal contents, preserving line structure."""
    out: list[str] = []
    i, n = 0, len(text)
    state = "code"
    while i < n:
        c = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if state == "code":
            if c == "/" and nxt == "/":
                state = "line"
                i += 2
                continue
            if c == "/" and nxt == "*":
                state = "block"
                i += 2
                continue
            if c == '"':
                if text.startswith('"""', i):
                    state = "textblock"
                    out.append('""')
                    i += 3
                    continue
                state = "str"
                out.append('"')
                i += 1
                continue
            if c == "'":
                state = "chr"
                out.append("'")
                i += 1
                continue
            out.append(c)
            i += 1
            continue
        if state == "line":
            if c == "\n":
                state = "code"
                out.append("\n")
            i += 1
            continue
        if state == "block":
            if c == "*" and nxt == "/":
                state = "code"
                i += 2
                continue
            if c == "\n":
                out.append("\n")
            i += 1
            continue
        if state in ("str", "chr"):
            if c == "\\":
                i += 2
                continue
            if (state == "str" and c == '"') or (state == "chr" and c == "'"):
                out.append(c)
                state = "code"
            elif c == "\n":
                out.append("\n")
                state = "code"
            i += 1
            continue
        if state == "textblock":
            if text.startswith('"""', i):
                state = "code"
                i += 3
                continue
            if c == "\n":
                out.append("\n")
            i += 1
            continue
    return "".join(out)


def java_method_ranges(text: str, *, file_path: str = "", class_name: str = "") -> list[MethodRange]:
    """Method/constructor declarations with body line ranges (brace matching outside comments/strings)."""
    clean = _strip_comments_keep_lines(text)
    lines = clean.splitlines()
    cls = class_name or primary_class_name(text, file_stem=Path(file_path).stem)
    # Line -> brace events, to match bodies.
    ranges: list[MethodRange] = []
    n = len(lines)
    idx = 0
    while idx < n:
        line = lines[idx]
        sig = _parse_method_line(line, file_path=file_path, class_name=cls, line_no=idx + 1, change_kind="existing")
        decl_end = idx
        if sig is None and _JAVA_DECL_START_RE.match(line) and not line.strip().endswith(";"):
            joined = line
            j = idx
            while j + 1 < n and ")" not in joined and j - idx < 8:
                j += 1
                joined += " " + lines[j].strip()
            sig = _parse_method_line(joined, file_path=file_path, class_name=cls, line_no=idx + 1, change_kind="existing")
            decl_end = j
        if sig is None:
            idx += 1
            continue
        # Find the opening brace at or after the declaration (before any `;`).
        k = decl_end
        open_line = None
        while k < n and k - decl_end < 6:
            seg = lines[k] if k != idx else line[line.find("(") :]
            if "{" in seg:
                open_line = k
                break
            if ";" in seg:
                break
            k += 1
        if open_line is None:
            idx = decl_end + 1
            continue
        depth = 0
        end_line = None
        started = False
        for k2 in range(open_line, n):
            seg = lines[k2]
            if k2 == open_line:
                seg = seg[seg.find("{") :]
            for ch in seg:
                if ch == "{":
                    depth += 1
                    started = True
                elif ch == "}":
                    depth -= 1
                    if started and depth == 0:
                        end_line = k2
                        break
            if end_line is not None:
                break
        if end_line is None:
            idx = decl_end + 1
            continue
        ranges.append(MethodRange(signature=sig, decl_line=idx + 1, body_start=open_line + 1, body_end=end_line + 1))
        idx = decl_end + 1  # nested methods (anonymous classes) are found by continuing inside
    return ranges


def _enclosing_method(ranges: Sequence[MethodRange], line_no: int) -> MethodRange | None:
    best: MethodRange | None = None
    for r in ranges:
        if r.decl_line <= line_no <= r.body_end:
            if best is None or (r.body_end - r.decl_line) < (best.body_end - best.decl_line):
                best = r
    return best


def _enclosing_block(clean_lines: Sequence[str], method: MethodRange, line_no: int) -> str:
    """Innermost control-statement header enclosing `line_no` inside `method` ('' = method top level)."""
    stack: list[str] = []
    header_buf = ""
    for k in range(method.body_start - 1, min(line_no - 1, method.body_end)):
        seg = clean_lines[k]
        if k == method.body_start - 1:
            seg = seg[seg.find("{") + 1 :]
        for ch in seg:
            if ch == "{":
                stack.append(" ".join(header_buf.split()))
                header_buf = ""
            elif ch == "}":
                if stack:
                    stack.pop()
                header_buf = ""
            elif ch == ";":
                header_buf = ""
            else:
                header_buf += ch
        header_buf += " "
    for hdr in reversed(stack):
        m = _CONTROL_HEADER_RE.search(hdr)
        if m:
            return hdr[m.start() :].strip()
    return ""


def _added_guards(added: Sequence[str]) -> tuple[str, ...]:
    guards: list[str] = []
    joined = " ".join(l.strip() for l in added)
    for m in re.finditer(r"\bif\s*\(", joined):
        depth = 0
        start = m.end() - 1
        for j in range(start, len(joined)):
            if joined[j] == "(":
                depth += 1
            elif joined[j] == ")":
                depth -= 1
                if depth == 0:
                    guards.append(" ".join(joined[start + 1 : j].split()))
                    break
    return tuple(dict.fromkeys(guards))


def parse_unified_diff(diff_text: str) -> tuple[tuple[str, ...], tuple[DiffHunk, ...], tuple[MethodSignature, ...], tuple[str, ...]]:
    """Parse a unified git diff into normalized hunks, declared methods, and source-level API deltas.

    Hunk headers are NOT used to infer touched methods (they name the enclosing class or a
    neighbouring declaration, not the edited method); body edits come from `map_hunks_to_methods`.
    """
    files: list[str] = []
    hunks: list[DiffHunk] = []
    methods: list[MethodSignature] = []
    api_deltas: list[str] = []

    cur_file = ""
    cur_class = ""
    cur_hdr: tuple[int, int, int, int, str] | None = None
    added: list[str] = []
    removed: list[str] = []
    added_nos: list[int] = []
    removed_nos: list[int] = []
    body: list[str] = []
    old_ln = new_ln = 0

    def _flush_hunk() -> None:
        nonlocal cur_hdr, added, removed, added_nos, removed_nos, body
        if cur_hdr is None or not cur_file:
            cur_hdr = None
            return
        os_, oc, ns, nc, ctx = cur_hdr
        norm_body = "\n".join([f"+{l.strip()}" for l in added] + [f"-{l.strip()}" for l in removed])
        hunks.append(
            DiffHunk(
                file_path=cur_file,
                old_start=os_,
                old_count=oc,
                new_start=ns,
                new_count=nc,
                context_header=ctx.strip(),
                added_lines=tuple(added),
                removed_lines=tuple(removed),
                hunk_sha256=sha256_text(f"{cur_file}:{norm_body}")[:12],
                added_line_numbers=tuple(added_nos),
                removed_line_numbers=tuple(removed_nos),
                body=tuple(body),
                added_guards=_added_guards(added),
            )
        )
        # Declarations on added/removed lines (exposes static-vs-instance and new/changed APIs).
        for line, no in zip(added, added_nos):
            ms = _parse_method_line(line, file_path=cur_file, class_name=cur_class, line_no=no, change_kind="added")
            if ms is not None:
                methods.append(ms)
                if any(v in ms.modifiers for v in ("public", "protected")) or ms.is_static:
                    api_deltas.append(f"+{ms.qualified} -> {ms.return_type}")
        for line, no in zip(removed, removed_nos):
            ms = _parse_method_line(line, file_path=cur_file, class_name=cur_class, line_no=no, change_kind="removed")
            if ms is not None:
                methods.append(ms)
                if any(v in ms.modifiers for v in ("public", "protected")) or ms.is_static:
                    api_deltas.append(f"-{ms.qualified} -> {ms.return_type}")
        cur_hdr = None
        added, removed, added_nos, removed_nos, body = [], [], [], [], []

    old_rem = new_rem = 0
    for raw_line in (diff_text or "").splitlines():
        if cur_hdr is not None and (old_rem > 0 or new_rem > 0):
            # Inside a hunk body: classify strictly by prefix, bounded by the header's line counts.
            if raw_line.startswith("+"):
                added.append(raw_line[1:])
                added_nos.append(new_ln)
                body.append(raw_line)
                new_ln += 1
                new_rem -= 1
                continue
            if raw_line.startswith("-"):
                removed.append(raw_line[1:])
                removed_nos.append(old_ln)
                body.append(raw_line)
                old_ln += 1
                old_rem -= 1
                continue
            if raw_line.startswith(" ") or raw_line == "":
                body.append(raw_line if raw_line else " ")
                old_ln += 1
                new_ln += 1
                old_rem -= 1
                new_rem -= 1
                continue
            if raw_line.startswith("\\"):
                continue  # "\ No newline at end of file"
        if raw_line.startswith("\\"):
            continue
        if raw_line.startswith("diff --git "):
            _flush_hunk()
            continue
        fm = _DIFF_FILE_RE.match(raw_line)
        if fm:
            _flush_hunk()
            cur_file = fm.group(1).strip()
            if cur_file not in files:
                files.append(cur_file)
            cur_class = Path(cur_file).stem if cur_file.endswith(".java") else ""
            continue
        hm = _HUNK_HDR_RE.match(raw_line)
        if hm:
            _flush_hunk()
            cur_hdr = (
                int(hm.group(1)),
                int(hm.group(2) if hm.group(2) is not None else "1"),
                int(hm.group(3)),
                int(hm.group(4) if hm.group(4) is not None else "1"),
                hm.group(5) or "",
            )
            old_ln, new_ln = cur_hdr[0], cur_hdr[2]
            old_rem, new_rem = cur_hdr[1], cur_hdr[3]
            continue

    _flush_hunk()
    return tuple(files), tuple(hunks), _dedup_methods(methods), tuple(dict.fromkeys(api_deltas))


def _dedup_methods(methods: Sequence[MethodSignature]) -> tuple[MethodSignature, ...]:
    seen_m: set[tuple[str, str, str, bool, str]] = set()
    uniq: list[MethodSignature] = []
    for m in methods:
        k = (m.file_path, m.class_name, m.method_name, m.is_static, m.params)
        if k not in seen_m:
            seen_m.add(k)
            uniq.append(m)
    return tuple(uniq)


def reverse_apply_hunks(post_text: str, hunks: Sequence[DiffHunk]) -> str:
    """Pre-change content of one file from its post-change content and the file's hunks."""
    lines = post_text.split("\n")
    for h in sorted(hunks, key=lambda x: -x.new_start):
        old_seg = [b[1:] for b in h.body if b[:1] in (" ", "-")]
        start = max(0, h.new_start - 1) if h.new_count > 0 else h.new_start
        lines[start : start + h.new_count] = old_seg
    return "\n".join(lines)


def map_hunks_to_methods(
    hunks: Sequence[DiffHunk],
    *,
    post_texts: Mapping[str, str],
    pre_texts: Mapping[str, str] | None = None,
) -> tuple[tuple[DiffHunk, ...], tuple[MethodSignature, ...], tuple[str, ...]]:
    """Map each hunk's changed lines onto enclosing methods using file CONTENT.

    Added lines are located in the post-change file; removed lines in the pre-change file (given,
    or rebuilt by reverse-applying the hunks). Returns (annotated hunks, body-edited methods,
    files mapped). A method counts as body-edited when a changed line falls inside it but its
    declaration line is not itself changed.
    """
    pre_texts = dict(pre_texts or {})
    by_file: dict[str, list[DiffHunk]] = {}
    for h in hunks:
        by_file.setdefault(h.file_path, []).append(h)
    out_hunks: list[DiffHunk] = []
    body_methods: list[MethodSignature] = []
    mapped: list[str] = []
    for h in hunks:
        out_hunks.append(h)
    index = {id(h): i for i, h in enumerate(out_hunks)}
    for rel, fh in by_file.items():
        if not rel.endswith(".java") or rel not in post_texts:
            continue
        post = post_texts[rel]
        pre = pre_texts.get(rel)
        if pre is None:
            pre = reverse_apply_hunks(post, fh)
        stem = Path(rel).stem
        post_cls = primary_class_name(post, file_stem=stem)
        pre_cls = primary_class_name(pre, file_stem=stem) if pre else post_cls
        post_ranges = java_method_ranges(post, file_path=rel, class_name=post_cls)
        pre_ranges = java_method_ranges(pre, file_path=rel, class_name=pre_cls) if pre else []
        post_clean = _strip_comments_keep_lines(post).splitlines()
        pre_clean = _strip_comments_keep_lines(pre).splitlines() if pre else []
        mapped.append(rel)
        for h in fh:
            enc_methods: list[str] = []
            blocks: list[str] = []
            changed_new = set(h.added_line_numbers)
            changed_old = set(h.removed_line_numbers)
            # The edit's insertion point is the first line of each contiguous added/removed segment;
            # blocks opened by the added lines themselves are not the context the edit was placed in.
            seg_new = {no for no in h.added_line_numbers if no - 1 not in changed_new}
            seg_old = {no for no in h.removed_line_numbers if no - 1 not in changed_old}
            for no in h.added_line_numbers:
                r = _enclosing_method(post_ranges, no)
                if r is None:
                    continue
                enc_methods.append(r.signature.qualified)
                if no in seg_new:
                    blocks.append(_enclosing_block(post_clean, r, no) or "<method top level>")
                if r.decl_line not in changed_new:
                    body_methods.append(_as_body(r.signature, r.decl_line))
            for no in h.removed_line_numbers:
                r = _enclosing_method(pre_ranges, no)
                if r is None:
                    continue
                enc_methods.append(r.signature.qualified)
                if no in seg_old:
                    blocks.append(_enclosing_block(pre_clean, r, no) or "<method top level>")
                if r.decl_line not in changed_old:
                    body_methods.append(_as_body(r.signature, r.decl_line))
            i = index[id(h)]
            out_hunks[i] = DiffHunk(
                **{
                    **{k: getattr(h, k) for k in h.__dataclass_fields__},
                    "enclosing_methods": tuple(dict.fromkeys(enc_methods)),
                    "enclosing_blocks": tuple(dict.fromkeys(blocks)),
                }
            )
    return tuple(out_hunks), _dedup_methods(body_methods), tuple(mapped)


def _as_body(sig: MethodSignature, decl_line: int) -> MethodSignature:
    return MethodSignature(
        file_path=sig.file_path,
        class_name=sig.class_name,
        method_name=sig.method_name,
        modifiers=sig.modifiers,
        is_static=sig.is_static,
        return_type=sig.return_type,
        params=sig.params,
        line=decl_line,
        change_kind="body",
    )


def locate_entry_points_in_source(
    source_root: Path,
    *,
    target_class: str | None = None,
    target_methods: Sequence[str] = (),
    file_paths: Sequence[str] = (),
    max_fallback_files: int = 40,
) -> list[EntryPointInfo]:
    """Deterministically enumerate target, overloaded, delegating, and sibling entry points in Java source.

    With `target_class`, only main-source files named exactly `<target_class>.java` are read (no
    fallback to unrelated files when none exists).
    """
    root = Path(source_root)
    if not root.is_dir():
        return []
    candidate_files: list[Path] = []
    if file_paths:
        for rel in file_paths:
            p = root / rel
            if p.is_file() and p.suffix == ".java":
                if target_class and p.name != f"{target_class}.java":
                    continue
                candidate_files.append(p)
    if not candidate_files and target_class:
        candidate_files = sorted(
            p for p in root.rglob(f"{target_class}.java") if p.name == f"{target_class}.java" and "/test/" not in p.as_posix()
        )
        if not candidate_files:
            return []
    if not candidate_files:
        candidate_files = sorted(p for p in root.rglob("*.java") if "/test/" not in p.as_posix())[:max_fallback_files]

    target_set = set(target_methods)
    entries: list[EntryPointInfo] = []
    for fpath in candidate_files:
        rel = fpath.relative_to(root).as_posix()
        text = fpath.read_text(encoding="utf-8", errors="replace")
        cls_name = primary_class_name(text, file_stem=fpath.stem)
        ranges = [r for r in java_method_ranges(text, file_path=rel, class_name=cls_name)]
        lines = _strip_comments_keep_lines(text).splitlines()
        decls = [(r, r.signature) for r in ranges if any(v in r.signature.modifiers for v in ("public", "protected"))]
        for r, ms in decls:
            body = "\n".join(lines[r.body_start - 1 : r.body_end])
            delegates_to = None
            for tm in sorted(target_set):
                if ms.method_name != tm and re.search(rf"\b{re.escape(tm)}\s*\(", body):
                    delegates_to = tm
                    break
            if ms.method_name in target_set:
                same_name = [d for _, d in decls if d.method_name == ms.method_name]
                rel_kind = "overload" if len(same_name) > 1 else "target"
            elif delegates_to is not None:
                rel_kind = "delegate"
            else:
                if target_set and any(
                    ms.method_name.startswith(tm[:4]) or tm.startswith(ms.method_name[:4])
                    for tm in target_set
                    if len(tm) >= 4 and len(ms.method_name) >= 4
                ):
                    rel_kind = "sibling"
                elif not target_set:
                    rel_kind = "target"
                else:
                    continue
            entries.append(
                EntryPointInfo(
                    file_path=rel,
                    class_name=cls_name,
                    method_name=ms.method_name,
                    is_static=ms.is_static,
                    params=ms.params,
                    relation=rel_kind,
                    line=r.decl_line,
                    delegates_to=delegates_to,
                )
            )
    return entries


def _bytecode_api_lines(delta: Mapping[str, Any]) -> list[str]:
    out: list[str] = []
    for cls, info in sorted((delta.get("classes") or {}).items()):
        if not isinstance(info, Mapping):
            continue
        for ch in info.get("changes") or ():
            if isinstance(ch, Mapping):
                member = ch.get("member") or "<class>"
                out.append(f"bytecode:{cls}#{member}:{ch.get('change')}({ch.get('compat')})")
        if info.get("status") in ("added", "removed"):
            out.append(f"bytecode:{cls}:{info.get('status')}")
    return out


def _read_texts(root: Path | None, rels: Sequence[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    if root is None or not Path(root).is_dir():
        return out
    for rel in rels:
        p = Path(root) / rel
        if p.is_file():
            out[rel] = p.read_text(encoding="utf-8", errors="replace")
    return out


def build_change_model(
    rv: RunView,
    *,
    source_root: Path | None = None,
    bytecode_delta: Mapping[str, Any] | None = None,
    bytecode_analysis: Any | None = None,
    file_texts: Mapping[str, str] | None = None,
    pre_file_texts: Mapping[str, str] | None = None,
    workspace_dir: Path | None = None,
    base_dir: Path | None = None,
    entry_point_class: str | None = None,
    kind: str = "auto",
) -> RunChangeModel:
    """Build a deterministic `RunChangeModel` for one rollout.

    `kind`: `java` (touched methods, entry points, API delta), `diff` (changed files, hunks and their added/removed
    lines only, for any language), or `auto` (`java` when the run changed a `.java` file or nothing, else `diff`).

    Post-change file content comes from `file_texts`, else `workspace_dir`, else `rv.workspace_dir`,
    else `source_root` (a rebuilt run workspace). Pre-change content comes from `pre_file_texts`,
    else `base_dir` (the task start state), else reverse-applied hunks. `bytecode_analysis` (a
    `bytecode_api.BytecodeAnalysis`) or a ready `bytecode_delta` dict adds the bytecode API delta.
    """
    files, hunks, methods, api_deltas = parse_unified_diff(rv.deliverable_text or "")
    changed = tuple(sorted(set(files) | set(rv.changed_files)))
    if kind == "auto":
        kind = "java" if not changed or any(f.endswith(".java") for f in changed) else "diff"
    if kind == "diff":
        return RunChangeModel(run_id=rv.run_id, label=rv.label, changed_files=changed, hunks=hunks, touched_methods=(),
                              api_deltas=(), model_kind="diff")
    if kind != "java":
        raise ValueError(f"unknown change-model kind {kind!r}")
    java_files = [f for f in files if f.endswith(".java")]
    post_texts = dict(file_texts or {})
    if not post_texts:
        root = workspace_dir or rv.workspace_dir or source_root
        post_texts = _read_texts(Path(root) if root is not None else None, java_files)
    pre_texts = dict(pre_file_texts or {}) or _read_texts(Path(base_dir) if base_dir is not None else None, java_files)
    mapped: tuple[str, ...] = ()
    if post_texts:
        hunks, body_methods, mapped = map_hunks_to_methods(hunks, post_texts=post_texts, pre_texts=pre_texts)
        declared = {(m.file_path, m.method_name, m.params) for m in methods}
        methods = _dedup_methods(
            list(methods) + [b for b in body_methods if (b.file_path, b.method_name, b.params) not in declared]
        )

    bc: dict[str, Any] = dict(bytecode_delta or {})
    if bytecode_analysis is not None:
        from .bytecode_api import change_model_dict

        main_files = [f for f in changed if f.endswith(".java") and "/test/" not in f]
        bc = change_model_dict(bytecode_analysis, main_files)
    if bc:
        api_deltas = tuple(dict.fromkeys(list(api_deltas) + _bytecode_api_lines(bc)))

    eps: tuple[EntryPointInfo, ...] = ()
    ep_root = source_root if source_root is not None else (workspace_dir or rv.workspace_dir)
    if ep_root is not None and Path(ep_root).is_dir():
        main_java = [f for f in changed if f.endswith(".java") and "/test/" not in f]
        t_names = sorted({m.method_name for m in methods if "/test/" not in m.file_path})
        if main_java or entry_point_class:
            eps = tuple(
                locate_entry_points_in_source(
                    Path(ep_root), target_class=entry_point_class, target_methods=t_names, file_paths=main_java
                )
            )
    return RunChangeModel(
        run_id=rv.run_id,
        label=rv.label,
        changed_files=changed,
        hunks=hunks,
        touched_methods=methods,
        api_deltas=api_deltas,
        entry_points=eps,
        bytecode_api_delta=bc,
        content_mapped_files=mapped,
    )


# ── Cross-run agree/disagree table & LCS divergence finder ───────────────────────────────────


@dataclass(frozen=True)
class AgreeDisagreeTable:
    """Cross-run comparison over deterministic change models (observations, never mechanisms)."""

    run_labels: tuple[str, ...]
    all_changed_files: tuple[str, ...]
    files_by_run: Mapping[str, tuple[str, ...]]
    methods_by_run: Mapping[str, tuple[str, ...]]
    api_deltas_by_run: Mapping[str, tuple[str, ...]]
    disagreements: tuple[dict[str, Any], ...]
    coverage_gaps: tuple[dict[str, Any], ...]  # entry points touched by some runs but omitted by others
    observation_kind: str = "observation"

    def to_dict(self) -> dict[str, Any]:
        return {
            "observation_kind": self.observation_kind,
            "run_labels": list(self.run_labels),
            "all_changed_files": list(self.all_changed_files),
            "files_by_run": {k: list(v) for k, v in self.files_by_run.items()},
            "methods_by_run": {k: list(v) for k, v in self.methods_by_run.items()},
            "api_deltas_by_run": {k: list(v) for k, v in self.api_deltas_by_run.items()},
            "disagreements": list(self.disagreements),
            "coverage_gaps": list(self.coverage_gaps),
        }


def build_agree_disagree_table(models: Sequence[RunChangeModel]) -> AgreeDisagreeTable:
    """Compare candidate change models deterministically, surfacing modifier & partial-fix differences."""
    labels = tuple(m.label for m in models)
    files_by = {m.label: m.changed_files for m in models}
    methods_by = {m.label: tuple(sorted({ms.qualified for ms in m.touched_methods})) for m in models}
    api_by = {m.label: m.api_deltas for m in models}
    all_files = tuple(sorted({f for m in models for f in m.changed_files}))

    disagreements: list[dict[str, Any]] = []
    # 1. File-level disagreements
    for f in all_files:
        present = [m.label for m in models if f in m.changed_files]
        absent = [m.label for m in models if f not in m.changed_files]
        if present and absent:
            disagreements.append(
                {
                    "kind": "file_presence",
                    "observation_kind": "observation",
                    "target": f,
                    "present_in": present,
                    "absent_in": absent,
                }
            )

    # 2. Method-level & static-vs-instance disagreements
    by_method_name: dict[str, dict[str, set[str]]] = {}
    for m in models:
        for ms in m.touched_methods:
            key = f"{ms.file_path}:{ms.class_name}.{ms.method_name}"
            by_method_name.setdefault(key, {}).setdefault(m.label, set()).add(ms.qualified)

    for key, per_run in sorted(by_method_name.items()):
        all_sigs = sorted({s for sigs in per_run.values() for s in sigs})
        has_static = any(s.startswith("static ") for s in all_sigs)
        has_instance = any(s.startswith("instance ") for s in all_sigs)
        if has_static and has_instance:
            disagreements.append(
                {
                    "kind": "static_vs_instance",
                    "observation_kind": "observation",
                    "target": key,
                    "variants_by_run": {lbl: sorted(sigs) for lbl, sigs in per_run.items()},
                }
            )
        elif len(per_run) < len(models):
            disagreements.append(
                {
                    "kind": "method_coverage",
                    "observation_kind": "observation",
                    "target": key,
                    "touched_by": sorted(per_run),
                    "untouched_by": sorted(set(labels) - set(per_run)),
                }
            )

    # 3. Same method, different comparison path: enclosing block / added guards differ.
    regions: dict[str, dict[str, dict[str, set[str]]]] = {}
    for m in models:
        for h in m.hunks:
            if "/test/" in h.file_path or not h.enclosing_methods:
                continue
            for meth in h.enclosing_methods:
                key = f"{h.file_path}:{meth}"
                slot = regions.setdefault(key, {}).setdefault(m.label, {"blocks": set(), "guards": set()})
                slot["blocks"].update(h.enclosing_blocks)
                slot["guards"].update(h.added_guards)
    for key, per_run in sorted(regions.items()):
        if len(per_run) < 2:
            continue
        block_sets = {lbl: tuple(sorted(v["blocks"])) for lbl, v in per_run.items()}
        guard_sets = {lbl: tuple(sorted(v["guards"])) for lbl, v in per_run.items()}
        if len(set(block_sets.values())) > 1 or len(set(guard_sets.values())) > 1:
            disagreements.append(
                {
                    "kind": "body_region",
                    "observation_kind": "observation",
                    "target": key,
                    "regions_by_run": {k: list(v) for k, v in sorted(block_sets.items())},
                    "guards_by_run": {k: list(v) for k, v in sorted(guard_sets.items())},
                }
            )

    # 4. Partial-fix coverage gaps: methods (incl. body edits) touched by peers but not by this run
    coverage_gaps: list[dict[str, Any]] = []
    main_methods_by_run = {
        m.label: {
            f"{ms.file_path}:{ms.method_name}"
            for ms in m.touched_methods
            if "/test/" not in ms.file_path
        }
        for m in models
    }
    union_main = set().union(*main_methods_by_run.values()) if main_methods_by_run else set()
    for lbl, touched in sorted(main_methods_by_run.items()):
        missing = sorted(union_main - touched)
        if touched and missing:
            coverage_gaps.append(
                {
                    "run_label": lbl,
                    "observation_kind": "observation",
                    "touched_methods": sorted(touched),
                    "omitted_methods_touched_by_peers": missing,
                }
            )

    return AgreeDisagreeTable(
        run_labels=labels,
        all_changed_files=all_files,
        files_by_run=files_by,
        methods_by_run=methods_by,
        api_deltas_by_run=api_by,
        disagreements=tuple(disagreements),
        coverage_gaps=tuple(coverage_gaps),
    )


def _event_key(ev: TraceEvent) -> tuple[str, str]:
    """Normalized `(tool, target_file_or_test)` event key for LCS trajectory alignment."""
    p = ev.payload or {}
    tool = str(ev.tool or p.get("tool") or ev.kind).lower()
    inp = p.get("input") if isinstance(p.get("input"), Mapping) else {}
    target = ""
    for k in ("filePath", "file_path", "path", "pattern"):
        v = inp.get(k) or p.get(k)
        if isinstance(v, str) and v.strip():
            target = Path(v.strip()).name
            break
    if not target and isinstance(inp.get("command"), str):
        cmd = inp["command"]
        dm = re.search(r"-Dtest=([^\s]+)", cmd)
        if dm:
            target = f"test:{dm.group(1)}"
        elif "mvn" in cmd:
            target = "mvn"
        else:
            target = cmd.strip().split()[0] if cmd.strip() else ""
    return (tool, target)


@dataclass(frozen=True)
class DivergencePoint:
    """First unmatched `(tool, target)` event of each run along the LCS alignment."""

    run_a: str
    run_b: str
    lcs_length: int
    total_a: int
    total_b: int
    index_a: int | None
    index_b: int | None
    event_id_a: str | None
    event_id_b: str | None
    key_a: tuple[str, str] | None
    key_b: tuple[str, str] | None
    observation_kind: str = "observation"
    matched_before: int = 0  # aligned (matched) pairs before the first unmatched event
    first_side: str | None = None  # "a" | "b" | "both" | None (identical keys)
    outcome_a: Any = None
    outcome_b: Any = None
    outcomes_differ: bool | None = None  # None when outcomes were not given
    decisive: bool = False  # True only when outcomes differ and a divergence exists

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def lcs_alignment(keys_a: Sequence[Any], keys_b: Sequence[Any]) -> tuple[int, list[tuple[int | None, int | None]]]:
    """LCS length and the alignment path as (i or None, j or None) steps (deterministic tie-breaks)."""
    m, n = len(keys_a), len(keys_b)
    dp = [[0] * (n + 1) for _ in range(m + 1)]
    for i in range(m - 1, -1, -1):
        for j in range(n - 1, -1, -1):
            if keys_a[i] == keys_b[j]:
                dp[i][j] = 1 + dp[i + 1][j + 1]
            else:
                dp[i][j] = dp[i + 1][j] if dp[i + 1][j] >= dp[i][j + 1] else dp[i][j + 1]
    path: list[tuple[int | None, int | None]] = []
    i = j = 0
    while i < m and j < n:
        if keys_a[i] == keys_b[j] and dp[i][j] == 1 + dp[i + 1][j + 1]:
            path.append((i, j))
            i += 1
            j += 1
        elif dp[i + 1][j] >= dp[i][j + 1]:
            path.append((i, None))
            i += 1
        else:
            path.append((None, j))
            j += 1
    while i < m:
        path.append((i, None))
        i += 1
    while j < n:
        path.append((None, j))
        j += 1
    return dp[0][0] if (m and n) else 0, path


def find_first_divergence(
    trace_a: ProjectedTrace,
    trace_b: ProjectedTrace,
    *,
    max_events: int = 200,
    outcome_a: Any = None,
    outcome_b: Any = None,
) -> DivergencePoint:
    """Align two runs by LCS over normalized `(tool, target)` keys and return the first divergence.

    The divergence is read off the LCS alignment path (not a common-prefix walk): for each run,
    the first event the alignment leaves unmatched. With per-run outcomes (`outcome_a`,
    `outcome_b`), the point is `decisive` only when the outcomes differ; runs with equal outcomes
    yield a non-decisive observation.
    """
    evs_a = [e for e in trace_a.events if e.kind in ("ACTION", "ERROR")][:max_events]
    evs_b = [e for e in trace_b.events if e.kind in ("ACTION", "ERROR")][:max_events]
    keys_a = [_event_key(e) for e in evs_a]
    keys_b = [_event_key(e) for e in evs_b]
    lcs, path = lcs_alignment(keys_a, keys_b)

    first_a = first_b = None
    matched_before = 0
    first_step: int | None = None
    for step, (i, j) in enumerate(path):
        if i is not None and j is not None:
            if first_step is None:
                matched_before += 1
            continue
        if first_step is None:
            first_step = step
        if i is not None and j is None and first_a is None:
            first_a = i
        if j is not None and i is None and first_b is None:
            first_b = j
        if first_a is not None and first_b is not None:
            break
    if first_step is None:
        side = None
    else:
        i0, j0 = path[first_step]
        side = "a" if i0 is not None else "b"
        nxt = path[first_step + 1] if first_step + 1 < len(path) else (None, None)
        if side == "a" and nxt[1] is not None and nxt[0] is None:
            side = "both"
        elif side == "b" and nxt[0] is not None and nxt[1] is None:
            side = "both"
    differ = None if (outcome_a is None or outcome_b is None) else (outcome_a != outcome_b)
    return DivergencePoint(
        run_a=trace_a.run_id,
        run_b=trace_b.run_id,
        lcs_length=lcs,
        total_a=len(keys_a),
        total_b=len(keys_b),
        index_a=first_a,
        index_b=first_b,
        event_id_a=evs_a[first_a].event_id if first_a is not None else None,
        event_id_b=evs_b[first_b].event_id if first_b is not None else None,
        key_a=keys_a[first_a] if first_a is not None else None,
        key_b=keys_b[first_b] if first_b is not None else None,
        matched_before=matched_before,
        first_side=side,
        outcome_a=outcome_a,
        outcome_b=outcome_b,
        outcomes_differ=differ,
        decisive=bool(differ) and first_step is not None,
    )

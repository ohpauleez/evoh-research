"""Semantic task screen (§7.3 step 4): can the hidden tests be satisfied from what the brief conveys?

A mined task is only a fair measurement if an executor working from the (hard) brief could, in
principle, make the hidden fail-to-pass tests pass. The pilot task `gson-d9b5079eaa` was not: its
hidden tests asserted the reference fix's exact NEW exception messages, which no symptom brief
reveals, so every executor fails it regardless of behavior.

The screen inspects the added lines of the hidden reference-test patch and flags:

- `message_pin`: a prose string literal asserted against an exception message (`getMessage()`,
  `hasMessageThat()`, `hasMessage(`, `expectMessage(`) that appears neither in the parent's sources
  nor in the brief;
- `new_identifier`: a method called in the added test code that exists nowhere in the parent
  checkout, is not declared in the patch itself, and is not named in the brief;
- `t0_conflict`: the patch removes assertions from tests that exist in the parent. The fix then
  changes behavior that pre-existing tests pin, so the T0 non-regression gate fails every correct
  fix (pilot task `gson-7dd3383124`).

A task with any flag is ineligible for controlled streams. The screen is deliberately conservative;
its output lists every flagged literal or identifier so a reviewer can override it.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
import re
from typing import Any, Iterable, Mapping

from .tasks import PreparedJavaTask

SCREEN_VERSION = "evoh.screen.v1"

_MESSAGE_CONTEXT = ("getMessage()", "hasMessageThat()", ".hasMessage(", "expectMessage(", "messageThat()")
_STRING_LIT = re.compile(r'"((?:[^"\\]|\\.)*)"')
_CALL = re.compile(r"\.([a-zA-Z_][A-Za-z0-9_]*)\s*\(")
_DECL = re.compile(r"\b(?:void|[A-Z][A-Za-z0-9_<>\[\], ?]*)\s+([a-zA-Z_][A-Za-z0-9_]*)\s*\([^;]*\)\s*(?:throws [^{]*)?\{")


@dataclass(frozen=True)
class ScreenResult:
    task_id: str
    eligible: bool
    reasons: tuple[str, ...]
    message_pins: tuple[str, ...] = ()
    new_identifiers: tuple[str, ...] = ()
    named_in_brief: tuple[str, ...] = ()
    stats: Mapping[str, Any] = field(default_factory=dict)
    version: str = SCREEN_VERSION

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["stats"] = dict(self.stats)
        return d


_ASSERTION = re.compile(r"\b(assert\w*|hasMessage\w*|isEqualTo|isTrue|isFalse|isNull|isNotNull|expect\w*|fail)\s*\(")


def _removed_assertions(patch: str) -> int:
    """Assertion lines the patch deletes from files that already existed (not `new file` hunks)."""
    n = 0
    new_file = False
    for ln in patch.splitlines():
        if ln.startswith("diff --git"):
            new_file = False
        elif ln.startswith("new file mode") or ln.startswith("--- /dev/null"):
            new_file = True
        elif ln.startswith("-") and not ln.startswith("---") and not new_file and _ASSERTION.search(ln):
            n += 1
    return n


def _added_lines(patch: str) -> list[str]:
    return [ln[1:] for ln in patch.splitlines() if ln.startswith("+") and not ln.startswith("+++")]


def _source_corpus(workspace: Path, *, tests: bool) -> str:
    parts: list[str] = []
    pattern = "src/test/java" if tests else "src/main/java"
    for p in sorted(Path(workspace).rglob("*.java")):
        if pattern in p.as_posix() and "/target/" not in p.as_posix():
            try:
                parts.append(p.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                continue
    return "\n".join(parts)


def _message_literals(added: list[str]) -> list[str]:
    """Message-like string literals (raw source form) asserted near an exception-message accessor."""
    out: list[str] = []
    for i, line in enumerate(added):
        if not any(tok in line for tok in _MESSAGE_CONTEXT):
            continue
        window = " ".join(added[i : i + 3])
        for m in _STRING_LIT.finditer(window):
            lit = m.group(1).strip()
            # Prose, not test input such as "\uD834\uDD1E": at least two words.
            if len(lit) >= 8 and len(re.findall(r"[A-Za-z]{2,}", lit)) >= 2 and " " in lit:
                out.append(lit)
    return list(dict.fromkeys(out))


_CHAR_LIT = re.compile(r"'(?:\\.|[^'\\])'")


def _string_literals(source: str) -> set[str]:
    """String literals of Java sources, matched per line after removing char literals like '"'."""
    out: set[str] = set()
    for line in source.splitlines():
        for m in _STRING_LIT.finditer(_CHAR_LIT.sub("''", line)):
            if len(m.group(1)) >= 5:
                out.add(m.group(1))
    return out


def _coverage(literal: str, fragments: Iterable[str]) -> float:
    """Share of `literal`'s characters covered by source string-literal fragments.

    Production messages are usually built by concatenation (`"Failed parsing '" + s + "' as URL;
    at path " + path`), so an asserted message is conveyed when the fixed parts already exist in
    the parent's sources and only the dynamic values differ.
    """
    covered = [False] * len(literal)
    for frag in fragments:
        start = literal.find(frag)
        while start != -1:
            for k in range(start, start + len(frag)):
                covered[k] = True
            start = literal.find(frag, start + 1)
    return sum(covered) / max(1, len(literal))


def _conveyed(literal: str, brief: str, fragments: set[str], *, min_coverage: float = 0.6) -> bool:
    if literal in brief or literal.strip(" .:;") in brief:
        return True
    return _coverage(literal, fragments) >= min_coverage


def screen_task(task: PreparedJavaTask) -> ScreenResult:
    patch = Path(task.reference_patch_path).read_text(encoding="utf-8", errors="replace")
    brief = Path(task.brief_hard_path).read_text(encoding="utf-8", errors="replace")
    added = _added_lines(patch)
    main_src = _source_corpus(task.workspace_dir, tests=False)
    test_src = _source_corpus(task.workspace_dir, tests=True)

    pins = [lit for lit in _message_literals(added) if not _conveyed(lit, brief, _string_literals(main_src))]

    # New API: only possible when the hidden tests did not compile on the parent. Their compile
    # errors name the missing symbols; the hard brief keeps `symbol:` lines, so check each is named.
    kind = str(task.validation_summary.get("parent_failure_kind") or "")
    missing: list[str] = []
    if kind == "test_compile":
        missing = sorted(set(re.findall(r"symbol:\s+(?:method|variable|class)\s+([A-Za-z_][A-Za-z0-9_]*)", task.parent_failure_excerpt)))
        if not missing:
            declared = {m.group(1) for line in added for m in _DECL.finditer(line)}
            called = {m.group(1) for line in added for m in _CALL.finditer(line)}
            missing = sorted(
                n
                for n in called - declared
                if not re.search(rf"\b{re.escape(n)}\s*\(", main_src) and not re.search(rf"\b{re.escape(n)}\b", test_src)
            )
    named = tuple(n for n in missing if re.search(rf"\b{re.escape(n)}\b", brief))
    new_ids = tuple(n for n in missing if n not in named)

    removed = _removed_assertions(patch)
    reasons: list[str] = []
    if removed:
        reasons.append(f"t0_conflict: the reference changes {removed} assertion line(s) of pre-existing tests")
    if pins:
        reasons.append(f"message_pin: {len(pins)} asserted message literal(s) not conveyed by brief or sources")
    if new_ids:
        reasons.append(f"new_identifier: {len(new_ids)} missing symbol(s) not named in the brief")
    return ScreenResult(
        task_id=task.task_id,
        eligible=not reasons,
        reasons=tuple(reasons),
        message_pins=tuple(pins[:20]),
        new_identifiers=new_ids[:20],
        named_in_brief=named[:20],
        stats={
            "added_test_lines": len(added),
            "f2p_tests": len(task.validation_summary.get("hidden_failing_tests") or ()),
            "message_assertion_literals": len(_message_literals(added)),
            "parent_failure_kind": kind,
            "api_addition": bool(missing),
            "removed_existing_assertions": removed,
        },
    )


def screen_registry(out_root: Path) -> list[ScreenResult]:
    """Screen every task in `<out_root>/registry.jsonl`; write `<out_root>/screen.jsonl`."""
    out_root = Path(out_root)
    results: list[ScreenResult] = []
    reg = out_root / "registry.jsonl"
    for line in reg.read_text(encoding="utf-8").splitlines() if reg.is_file() else []:
        if not line.strip():
            continue
        meta = json.loads(line)
        local = out_root / meta["task_id"]  # the bundle sits next to its registry
        bundle = local if local.is_dir() else Path(meta.get("bundle_dir") or local)
        task = PreparedJavaTask.load(bundle)
        results.append(screen_task(task))
    (out_root / "screen.jsonl").write_text(
        "".join(json.dumps(r.to_dict()) + "\n" for r in results), encoding="utf-8"
    )
    return results

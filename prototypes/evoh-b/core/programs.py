"""C11 LM programs: contract, tree validation, sandboxed runtime and kernel oracles (evoh-b D-6, D-7).

Form: `programs/<name>/program.py` + `programs/<name>/PROGRAM.md` in a harness tree. The kernel delivers
them to `<workspace>/.evoh/programs/<name>/` (outside the executor's editable sources); the sidecar
reads them from there.

**Contract.** `PROGRAM.md` must contain all seven sections (headings are matched by keyword):

| Section | Heading keyword | Parsed into |
|---|---|---|
| initiation / applicability | `Applicability` or `Initiation` | `applicability` (first sentence = listing one-liner) |
| input schema + sufficient-context rules | `Input` | `inputs` (``- `name` (type, required|optional): ...``) |
| bounded output with evidence pointers | `Output` | `bounded_output`; must mention pointers |
| independent correctness checks | `Correctness` | `oracle` (``oracle: <kind>``, a kernel oracle) |
| abstention and fallback | `Abstention` or `Fallback` | `abstention`; must name a fallback |
| limits | `Limits` | `ProgramLimits` (every key required, kernel-bounded) |
| tests on known local tasks and unseen compositions | `Tests` | `ProgramTestCase`s (both kinds required) |

A program that calls `llm_query` / `llm_query_batched` also needs a `Sub-call Contract` section; it is
the system prompt of every sub-call (the broker serves one role and model, `program_sub`).

**Safety.** Programs are untrusted code. Safety comes from the sandbox only: execution FAILS CLOSED
when Bubblewrap is unavailable, and there is no unsandboxed path. `validate_program_source` is
hygiene (an AST allowlist that rejects obvious escapes), not a security boundary.

**Limits enforced at run time.** `max_sub_calls` (bridge cap and ledger requests),
`timeout_s` (worker cell timeout, CPU rlimit, sub-call deadline and host wall check), `max_fan_out`
(prompts per batched call and concurrent sub-call requests at the broker),
`max_tokens_per_call` (the accepted answer: responses capped at 4 chars per token; the provider
request and the ledger reservation use `program_provider_output_limit`, floored at
`PROGRAM_SUB_MIN_OUTPUT_TOKENS` for reasoning tokens),
`max_input_chars` (broker prompt cap) and `max_output_chars` (program result cap).

**Acceptance.** `ProgramResult.ok` is execution success only; `accepted` is what may reach the
executor: an abstention, or an answer the kernel oracle verified. An answer the oracle rejected
(`oracle_verified=False`) is never shown as program output: `executor_view()` turns it into an
abstention with an `unverified: oracle rejected` diagnostic listing the rejected pointers.

**Oracles.** Correctness is checked by the kernel, independently of the program's code
(`KERNEL_ORACLES`). `file_line` establishes pointer existence only, not answer correctness.
`java_entry_point` re-parses Java sources and checks that every entry is a direct member of the named
type (a nested type is its own named type; anonymous-class members belong to no named type), that a
`public_entry` is public or protected (or an implicitly public interface member), and that the relation
is the one it recomputes. It reports completeness against its own bounded declaration index as the
separate `complete` claim, which does not withhold a correct partial answer. `oracle_claims` separates
`pointers_valid`, `relations_valid`, `complete` and `answer_verified` (relations valid and complete).
Completeness is relative to this syntactic index, not a proof of Java dispatch, reflection or behavioral
correctness.

LID (D-7) lives in `lid_telemetry`; `measure_lid_status` and `render_lid_telemetry_md` here are thin
wrappers kept for existing callers.
"""
from __future__ import annotations

import ast
from dataclasses import asdict, dataclass, field
import hashlib
import json
from pathlib import Path
import re
import time
from typing import Any, Callable, Mapping, Sequence

from .lid_telemetry import (
    LIDMeasurement,
    SubCallOracleCheck,
    measure_lid_status,
    render_lid_md,
)
from .records import sha256_text
from .rlm_runtime import GatewaySubCallBridge, HarnessCGRuntime, RLMRuntimeError, bwrap_available

__all__ = [
    "KERNEL_ORACLES",
    "LIDMeasurement",
    "PROGRAM_NAME_RE",
    "PROGRAM_SUB_MIN_OUTPUT_TOKENS",
    "ProgramContract",
    "ProgramLimits",
    "ProgramResult",
    "ProgramRuntime",
    "ProgramSpec",
    "ProgramTestCase",
    "SEED_PROGRAMS_DIR",
    "SubCallOracleCheck",
    "collect_java_sources",
    "load_delivered_programs",
    "load_program_from_dir",
    "load_program_from_tree",
    "measure_lid_status",
    "parse_program_contract",
    "program_provider_output_limit",
    "render_lid_telemetry_md",
    "run_program_contract_tests",
    "validate_program_contract",
    "validate_program_source",
    "validate_program_tree",
    "verify_path_line_pointers",
]

SEED_PROGRAMS_DIR = Path(__file__).resolve().parents[1] / "policies" / "programs"
DELIVERED_PROGRAMS_REL = Path(".evoh") / "programs"
PROGRAM_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")

# Section keys, in the order they are reported, with the heading keywords that select them.
CONTRACT_SECTIONS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("applicability", ("applicab", "initiation")),
    ("input", ("input",)),
    ("output", ("output",)),
    ("correctness", ("correctness",)),
    ("abstention", ("abstention", "fallback")),
    ("limits", ("limit",)),
    ("tests", ("test",)),
)
SUBCALL_SECTION_KEYWORDS = ("sub-call", "subcall", "sub call")

# Kernel bounds on declared limits (a contract outside them is invalid, never clamped silently).
LIMIT_BOUNDS: Mapping[str, tuple[float, float]] = {
    "max_sub_calls": (0, 32),
    "max_fan_out": (1, 8),
    "max_input_chars": (200, 60_000),
    "max_output_chars": (200, 20_000),
    "max_tokens_per_call": (16, 4_096),
    "timeout_s": (1, 300),
}
CHARS_PER_TOKEN = 4  # observable proxy for the token cap on sub-call responses
# Provider output limit floor for program sub-calls: on reasoning models the limit includes reasoning
# tokens, so a program's small answer budget (e.g. 64) would otherwise end most calls with no answer.
# The ledger reserves this provider limit; the program's `max_tokens_per_call` bounds the ACCEPTED
# answer (responses are cut to `max_tokens_per_call * CHARS_PER_TOKEN` chars).
PROGRAM_SUB_MIN_OUTPUT_TOKENS = 2048


def program_provider_output_limit(limits: "ProgramLimits") -> int:
    """Output limit sent to the provider (and reserved) for one sub-call of a program with `limits`."""
    return max(int(limits.max_tokens_per_call), PROGRAM_SUB_MIN_OUTPUT_TOKENS)

# Hygiene allowlist for program imports; everything else is rejected.
ALLOWED_IMPORTS = frozenset({
    "re", "json", "math", "collections", "itertools", "functools", "string", "textwrap", "difflib",
    "bisect", "heapq", "statistics", "operator", "copy", "enum", "fnmatch", "dataclasses", "typing",
})
DENIED_NAMES = frozenset({
    "eval", "exec", "compile", "open", "globals", "locals", "vars", "getattr", "setattr", "delattr",
    "breakpoint", "input", "help", "memoryview", "exit", "quit",
})
_DUNDER = re.compile(r"^__\w+__$")


# --------------------------------------------------------------------------------------------------
# Contract
# --------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ProgramLimits:
    max_sub_calls: int = 8
    max_fan_out: int = 4
    max_input_chars: int = 30_000
    max_output_chars: int = 4_000
    max_tokens_per_call: int = 512
    timeout_s: float = 60.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class InputField:
    name: str
    type: str
    required: bool
    description: str


@dataclass(frozen=True)
class ProgramTestCase:
    kind: str  # "known_local" | "unseen_composition"
    task_ref: str
    args: tuple[Mapping[str, Any], ...]  # one call, or several for a composition
    expect: Mapping[str, Any]


@dataclass(frozen=True)
class ProgramContract:
    applicability: str
    applicability_line: str
    inputs: tuple[InputField, ...]
    sufficient_context: str
    bounded_output: str
    oracle: str
    correctness: str
    abstention: str
    limits: ProgramLimits
    tests: tuple[ProgramTestCase, ...]
    sub_call_contract: str
    sections: Mapping[str, str] = field(default_factory=dict)

    def listing_line(self, name: str) -> str:
        req = [f.name for f in self.inputs if f.required]
        opt = [f.name for f in self.inputs if not f.required]
        sig = ", ".join(req) + (("[, " if req else "[") + ", ".join(opt) + "]" if opt else "")
        return f"- {name}({sig}): {self.applicability_line}"


def _split_sections(md: str) -> dict[str, str]:
    """Markdown `#`-headings (level >= 2) mapped to their bodies; first match per section key wins."""
    out: dict[str, str] = {}
    current: str | None = None
    buf: list[str] = []

    def flush() -> None:
        if current is not None and current not in out:
            out[current] = "\n".join(buf).strip()

    for line in md.splitlines():
        m = re.match(r"^#{2,6}\s+(.+?)\s*#*\s*$", line)
        if m:
            flush()
            heading = m.group(1).lower()
            current = None
            buf = []
            if any(k in heading for k in SUBCALL_SECTION_KEYWORDS):
                current = "sub_call"
            else:
                for key, kws in CONTRACT_SECTIONS:
                    if any(k in heading for k in kws):
                        current = key
                        break
            continue
        if current is not None:
            buf.append(line)
    flush()
    return out


def _first_sentence(text: str, cap: int = 160) -> str:
    flat = " ".join(text.split())
    m = re.match(r"(.+?[.!?])(\s|$)", flat)
    s = m.group(1) if m else flat
    return s if len(s) <= cap else s[: cap - 1].rstrip() + "…"


_INPUT_LINE = re.compile(r"^\s*[-*]\s*`([A-Za-z_][\w]*)`\s*\(([^)]*)\)\s*:?\s*(.*)$")
_LIMIT_LINE = re.compile(r"^\s*[-*]\s*`?([a-z_]+)`?\s*[:=]\s*([0-9][0-9_,.]*)")
_TEST_LINE = re.compile(r"^\s*[-*]\s*(known_local|unseen_composition)\s+(\S+?):?\s+args=(.+?)\s+expect=(\{.*\})\s*$")


def parse_program_contract(md: str, *, name: str = "?") -> tuple[ProgramContract, list[str]]:
    """Parse `PROGRAM.md` into a `ProgramContract`; returns `(contract, errors)` (errors empty when valid)."""
    errors: list[str] = []
    where = f"programs/{name}/PROGRAM.md"
    sections = _split_sections(md)
    for key, _kws in CONTRACT_SECTIONS:
        if not sections.get(key):
            errors.append(f"{where}: missing required section {key!r}")

    applicability = sections.get("applicability", "")
    inputs: list[InputField] = []
    context_rules: list[str] = []
    for line in sections.get("input", "").splitlines():
        m = _INPUT_LINE.match(line)
        if m:
            meta = m.group(2).lower()
            inputs.append(InputField(m.group(1), m.group(2).split(",")[0].strip(), "required" in meta and "optional" not in meta,
                                     m.group(3).strip()))
        elif "sufficient context" in line.lower():
            context_rules.append(line.strip(" -*"))
    if sections.get("input") and not inputs:
        errors.append(f"{where}: input schema lists no fields (- `name` (type, required|optional): ...)")
    if sections.get("input") and not context_rules:
        errors.append(f"{where}: input section must state its sufficient-context rules ('Sufficient context: ...')")

    output = sections.get("output", "")
    if output and "pointer" not in output.lower():
        errors.append(f"{where}: bounded output must include evidence pointers")

    correctness = sections.get("correctness", "")
    om = re.search(r"(?im)^\s*[-*]?\s*`?oracle`?\s*:\s*`?([a-z_]+)`?", correctness)
    oracle = om.group(1) if om else ""
    if correctness and not oracle:
        errors.append(f"{where}: correctness section must name a kernel oracle ('oracle: <kind>')")
    elif oracle and oracle not in KERNEL_ORACLES:
        errors.append(f"{where}: unknown oracle {oracle!r}; kernel oracles: {sorted(KERNEL_ORACLES)}")

    abstention = sections.get("abstention", "")
    if abstention and "fallback" not in abstention.lower():
        errors.append(f"{where}: abstention section must state a fallback")

    found: dict[str, float] = {}
    for line in sections.get("limits", "").splitlines():
        m = _LIMIT_LINE.match(line)
        if m and m.group(1) in LIMIT_BOUNDS:
            try:
                found[m.group(1)] = float(m.group(2).replace(",", "").replace("_", ""))
            except ValueError:
                errors.append(f"{where}: unparseable limit {line.strip()!r}")
    if sections.get("limits"):
        for key, (lo, hi) in LIMIT_BOUNDS.items():
            if key not in found:
                errors.append(f"{where}: limits must declare `{key}`")
            elif not lo <= found[key] <= hi:
                errors.append(f"{where}: {key}={found[key]:g} outside kernel bounds [{lo:g}, {hi:g}]")
    defaults = ProgramLimits()
    limits = ProgramLimits(
        max_sub_calls=int(found.get("max_sub_calls", defaults.max_sub_calls)),
        max_fan_out=int(found.get("max_fan_out", defaults.max_fan_out)),
        max_input_chars=int(found.get("max_input_chars", defaults.max_input_chars)),
        max_output_chars=int(found.get("max_output_chars", defaults.max_output_chars)),
        max_tokens_per_call=int(found.get("max_tokens_per_call", defaults.max_tokens_per_call)),
        timeout_s=float(found.get("timeout_s", defaults.timeout_s)),
    )
    if limits.max_fan_out > max(1, limits.max_sub_calls) and limits.max_sub_calls > 0:
        errors.append(f"{where}: max_fan_out ({limits.max_fan_out}) cannot exceed max_sub_calls ({limits.max_sub_calls})")

    tests: list[ProgramTestCase] = []
    for line in sections.get("tests", "").splitlines():
        if not re.match(r"^\s*[-*]\s*(known_local|unseen_composition)\b", line):
            continue
        m = _TEST_LINE.match(line)
        if not m:
            errors.append(f"{where}: malformed test line {line.strip()[:120]!r}")
            continue
        try:
            raw_args = json.loads(m.group(3))
            expect = json.loads(m.group(4))
        except json.JSONDecodeError as exc:
            errors.append(f"{where}: test line JSON error ({exc.msg}): {line.strip()[:120]!r}")
            continue
        args_list = tuple(raw_args) if isinstance(raw_args, list) else (raw_args,)
        if not args_list or not all(isinstance(a, Mapping) for a in args_list) or not isinstance(expect, Mapping):
            errors.append(f"{where}: test args must be an object or a list of objects, expect an object")
            continue
        tests.append(ProgramTestCase(m.group(1), m.group(2), args_list, expect))
    if sections.get("tests"):
        kinds = {t.kind for t in tests}
        for k in ("known_local", "unseen_composition"):
            if k not in kinds:
                errors.append(f"{where}: tests must include at least one `{k}` case")

    contract = ProgramContract(
        applicability=applicability,
        applicability_line=_first_sentence(applicability),
        inputs=tuple(inputs),
        sufficient_context=" ".join(context_rules),
        bounded_output=output,
        oracle=oracle,
        correctness=correctness,
        abstention=abstention,
        limits=limits,
        tests=tuple(tests),
        sub_call_contract=sections.get("sub_call", ""),
        sections=dict(sections),
    )
    return contract, errors


# --------------------------------------------------------------------------------------------------
# Source hygiene (NOT a security boundary: the sandbox is)
# --------------------------------------------------------------------------------------------------


def _uses_sub_calls(tree: ast.AST) -> bool:
    return any(
        isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in ("llm_query", "llm_query_batched")
        for n in ast.walk(tree)
    )


def validate_program_source(source: str, label: str = "program.py") -> list[str]:
    """Hygiene check of a C11 `program.py`: syntax, `run(args, context, llm_query)`, and an AST allowlist.

    Rejects imports outside `ALLOWED_IMPORTS` (so `importlib`, `sys`, `os`, `pathlib`, `builtins`,
    `subprocess`, `threading`, ... are refused), any dunder name, attribute or string key
    (`__builtins__`, `__import__`, `().__class__`, `x['__import__']`), and introspection or I/O names
    (`getattr`, `vars`, `open`, `eval`, ...). Programs read files only through `context["files"]`.
    This is hygiene: a determined program could still find a way out of Python, which is why every
    program runs inside Bubblewrap and never without it.
    """
    errors: list[str] = []
    try:
        tree = ast.parse(source, filename=label)
    except SyntaxError as exc:
        return [f"{label}: syntax error: {exc}"]

    has_run = False
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "run":
            has_run = len(node.args.args) == 3 and not node.args.vararg and not node.args.kwarg
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root_mod = alias.name.split(".")[0]
                if root_mod not in ALLOWED_IMPORTS:
                    errors.append(f"{label}:{node.lineno}: import {alias.name!r} not allowed (allowed: {sorted(ALLOWED_IMPORTS)})")
        elif isinstance(node, ast.ImportFrom):
            root_mod = (node.module or "").split(".")[0]
            if node.level or root_mod not in ALLOWED_IMPORTS:
                errors.append(f"{label}:{node.lineno}: import from {node.module!r} not allowed")
        elif isinstance(node, ast.Name):
            if node.id in DENIED_NAMES:
                errors.append(f"{label}:{node.lineno}: name {node.id!r} not allowed")
            elif _DUNDER.match(node.id):
                errors.append(f"{label}:{node.lineno}: dunder name {node.id!r} not allowed")
        elif isinstance(node, ast.Attribute) and _DUNDER.match(node.attr):
            errors.append(f"{label}:{node.lineno}: dunder attribute access .{node.attr} not allowed")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and _DUNDER.match(node.value.strip()):
            errors.append(f"{label}:{node.lineno}: dunder string {node.value!r} not allowed")
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            errors.append(f"{label}:{node.lineno}: global/nonlocal not allowed")
    if not has_run:
        errors.append(f"{label}: missing required top-level `def run(args, context, llm_query)` entrypoint")
    return errors


# --------------------------------------------------------------------------------------------------
# Specs, loading and tree validation
# --------------------------------------------------------------------------------------------------


def program_content_hash(program_py: str, program_md: str) -> str:
    return sha256_text(program_py + "\n---\n" + program_md)[:16]


@dataclass(frozen=True)
class ProgramSpec:
    name: str
    program_py: str
    program_md: str
    content_hash: str
    contract: ProgramContract | None = None
    contract_errors: tuple[str, ...] = ()
    source: str = ""  # where it was loaded from: "delivered" | "seed" | "tree" | a path

    @property
    def limits(self) -> ProgramLimits:
        return self.contract.limits if self.contract is not None else ProgramLimits()

    @classmethod
    def from_texts(cls, name: str, program_py: str, program_md: str, *, source: str = "") -> "ProgramSpec":
        contract, errs = parse_program_contract(program_md, name=name)
        return cls(name=name, program_py=program_py, program_md=program_md,
                   content_hash=program_content_hash(program_py, program_md), contract=contract,
                   contract_errors=tuple(errs), source=source)


def validate_program_contract(spec: ProgramSpec) -> list[str]:
    """Every D-6 contract clause plus source hygiene; empty when the program may run."""
    errors = list(validate_program_source(spec.program_py, f"programs/{spec.name}/program.py"))
    contract = spec.contract
    if contract is None:
        contract, errs = parse_program_contract(spec.program_md, name=spec.name)
        errors.extend(errs)
    else:
        errors.extend(spec.contract_errors)
    if not PROGRAM_NAME_RE.match(spec.name):
        errors.append(f"invalid program name {spec.name!r} (expected {PROGRAM_NAME_RE.pattern})")
    try:
        tree = ast.parse(spec.program_py)
    except SyntaxError:
        tree = None
    if tree is not None and _uses_sub_calls(tree):
        if not contract.sub_call_contract.strip():
            errors.append(f"programs/{spec.name}/PROGRAM.md: program makes sub-calls but has no `Sub-call Contract` section")
        if contract.limits.max_sub_calls < 1:
            errors.append(f"programs/{spec.name}/PROGRAM.md: program makes sub-calls but declares max_sub_calls=0")
    return errors


def load_program_from_dir(program_dir: Path, *, source: str = "") -> ProgramSpec:
    pdir = Path(program_dir)
    py_path = pdir / "program.py"
    md_path = pdir / "PROGRAM.md"
    if not py_path.is_file() or not md_path.is_file():
        raise FileNotFoundError(f"C11 program directory {pdir} requires both program.py and PROGRAM.md")
    return ProgramSpec.from_texts(pdir.name, py_path.read_text(encoding="utf-8"), md_path.read_text(encoding="utf-8"),
                                  source=source or str(pdir))


def load_program_from_tree(tree: Mapping[str, str], name: str) -> ProgramSpec:
    py = tree.get(f"programs/{name}/program.py")
    md = tree.get(f"programs/{name}/PROGRAM.md")
    if py is None or md is None:
        raise KeyError(f"programs/{name}/ needs both program.py and PROGRAM.md")
    return ProgramSpec.from_texts(name, py, md, source="tree")


def program_limits_in_tree(tree: Mapping[str, str]) -> list[ProgramLimits]:
    """Declared limits of every complete `programs/<name>/` in a harness tree (for budget planning)."""
    names = sorted({p.split("/")[1] for p in tree if p.startswith("programs/") and p.count("/") >= 2})
    out: list[ProgramLimits] = []
    for name in names:
        try:
            out.append(load_program_from_tree(tree, name).limits)
        except KeyError:
            continue
    return out


def validate_program_tree(tree: Mapping[str, str]) -> list[str]:
    """Errors for every `programs/<name>/` entry of a harness tree (for archive / harvest validation).

    Each program directory must hold exactly `program.py` and `PROGRAM.md` (no other files, no
    deeper paths), have a valid name, a complete contract (all seven sections, kernel-bounded
    limits, a kernel oracle, tests of both kinds) and pass source hygiene.
    """
    errors: list[str] = []
    by_name: dict[str, set[str]] = {}
    for rel in sorted(tree):
        if not rel.startswith("programs/"):
            continue
        parts = rel.split("/")
        if len(parts) != 3 or not parts[1] or not parts[2]:
            errors.append(f"{rel}: programs must be `programs/<name>/program.py` or `programs/<name>/PROGRAM.md`")
            continue
        by_name.setdefault(parts[1], set()).add(parts[2])
    for name, files in sorted(by_name.items()):
        if not PROGRAM_NAME_RE.match(name):
            errors.append(f"programs/{name}/: invalid program name (expected {PROGRAM_NAME_RE.pattern})")
        for f in sorted(files - {"program.py", "PROGRAM.md"}):
            errors.append(f"programs/{name}/{f}: unexpected file (a program is program.py + PROGRAM.md)")
        missing = [f for f in ("program.py", "PROGRAM.md") if f not in files]
        for f in missing:
            errors.append(f"programs/{name}/: missing {f}")
        if missing:
            continue
        spec = load_program_from_tree(tree, name)
        errors.extend(validate_program_contract(spec))
    return errors


def load_delivered_programs(workspace: Path, *, allow_seed: bool = False) -> tuple[dict[str, ProgramSpec], list[str]]:
    """Programs delivered to `<workspace>/.evoh/programs/` (valid ones only) and the load errors.

    Seed programs (`policies/programs/`) are used only when `allow_seed` is set and nothing was
    delivered; an invalid delivered program is reported and never replaced by a seed.
    """
    root = Path(workspace) / DELIVERED_PROGRAMS_REL
    specs: dict[str, ProgramSpec] = {}
    errors: list[str] = []
    delivered = sorted(p for p in root.iterdir() if p.is_dir()) if root.is_dir() else []
    candidates = [(p, "delivered") for p in delivered]
    if not delivered and allow_seed and SEED_PROGRAMS_DIR.is_dir():
        candidates = [(p, "seed") for p in sorted(SEED_PROGRAMS_DIR.iterdir()) if p.is_dir()]
    for pdir, src in candidates:
        try:
            spec = load_program_from_dir(pdir, source=src)
        except (FileNotFoundError, OSError, UnicodeDecodeError) as exc:
            errors.append(f"{pdir.name}: {exc}")
            continue
        errs = validate_program_contract(spec)
        if errs:
            errors.extend(errs)
            continue
        specs[spec.name] = spec
    return specs, errors


# --------------------------------------------------------------------------------------------------
# Workspace sources for programs
# --------------------------------------------------------------------------------------------------

_SKIP_PARTS = frozenset({".git", "target", "build", "node_modules", ".evoh", ".opencode", "out", ".gradle"})


def collect_java_sources(
    workspace_root: Path,
    *,
    max_total_bytes: int = 3_000_000,
    max_file_bytes: int = 400_000,
    include_tests: bool = False,
) -> tuple[dict[str, str], dict[str, Any]]:
    """Java sources for a program's `context["files"]`, bounded by BYTES (not by file count).

    Order: every `src/main/` file first (sorted), then other non-test sources, then (optionally)
    tests. Returns `(files, index_report)`; the report counts what was omitted and why.
    """
    root = Path(workspace_root).resolve()
    main: list[Path] = []
    other: list[Path] = []
    tests: list[Path] = []
    omitted_safety = 0
    for p in sorted(root.rglob("*.java")):
        rel_parts = p.relative_to(root).parts
        if any(part in _SKIP_PARTS for part in rel_parts) or not p.is_file():
            continue
        if p.is_symlink() or not p.resolve().is_relative_to(root):
            omitted_safety += 1
            continue
        rel = "/".join(rel_parts)
        if "/src/test/" in f"/{rel}" or "/test/" in f"/{rel}":
            tests.append(p)
        elif "/src/main/" in f"/{rel}":
            main.append(p)
        else:
            other.append(p)
    ordered = main + other + (tests if include_tests else [])
    files: dict[str, str] = {}
    total = 0
    omitted_budget: list[str] = []
    truncated: list[str] = []
    unreadable = 0
    for p in ordered:
        try:
            data = p.read_bytes()
        except OSError:
            unreadable += 1
            continue
        if len(data) > max_file_bytes:
            truncated.append(p.relative_to(root).as_posix())
            data = data[:max_file_bytes]
        if total + len(data) > max_total_bytes:
            omitted_budget.append(p.relative_to(root).as_posix())
            continue
        total += len(data)
        files[p.relative_to(root).as_posix()] = data.decode("utf-8", errors="replace")
    report = {
        "files": len(files), "bytes": total, "main_files": sum(1 for p in main if p.relative_to(root).as_posix() in files),
        "main_files_total": len(main), "omitted_for_budget": len(omitted_budget), "omitted_examples": omitted_budget[:5],
        "truncated_files": truncated[:5], "tests_included": include_tests,
        "unreadable_files": unreadable, "omitted_for_safety": omitted_safety,
    }
    return files, report


# --------------------------------------------------------------------------------------------------
# Kernel oracles (independent of any program's code)
# --------------------------------------------------------------------------------------------------


def verify_path_line_pointers(pointers: Sequence[str], workspace_root: Path) -> tuple[list[str], list[str]]:
    """Deterministic file:line oracle: every pointer resolves to a real line inside the workspace."""
    root = Path(workspace_root).resolve()
    valid: list[str] = []
    invalid: list[str] = []
    for ptr in pointers:
        m = re.match(r"^([^:]+):(\d+)$", str(ptr).strip())
        if not m:
            invalid.append(str(ptr))
            continue
        rel, line_no = m.group(1), int(m.group(2))
        fpath = (root / rel).resolve()
        try:
            fpath.relative_to(root)
        except ValueError:
            invalid.append(str(ptr))
            continue
        if not fpath.is_file():
            invalid.append(str(ptr))
            continue
        lines = fpath.read_text(encoding="utf-8", errors="replace").splitlines()
        if 1 <= line_no <= len(lines):
            valid.append(f"{rel}:{line_no}")
        else:
            invalid.append(str(ptr))
    return valid, invalid


_JAVA_KEYWORDS = frozenset({
    "if", "for", "while", "switch", "catch", "try", "else", "return", "new", "throw", "do", "case", "default",
    "synchronized", "assert", "break", "continue", "instanceof", "this", "super", "class", "interface", "enum",
    "record", "import", "package", "goto", "const", "finally", "yield", "var",
})
_JAVA_MODIFIERS = frozenset({
    "public", "protected", "private", "static", "final", "abstract", "synchronized", "native", "default",
    "strictfp", "transient", "volatile", "sealed", "non-sealed",
})


def _mask_java(text: str) -> str:
    """Comments and string/char literal contents replaced by spaces; offsets and newlines kept."""
    out = list(text)
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == "/" and i + 1 < n and text[i + 1] == "/":
            j = text.find("\n", i)
            j = n if j == -1 else j
            for k in range(i, j):
                out[k] = " "
            i = j
        elif c == "/" and i + 1 < n and text[i + 1] == "*":
            j = text.find("*/", i + 2)
            j = n if j == -1 else j + 2
            for k in range(i, j):
                if out[k] != "\n":
                    out[k] = " "
            i = j
        elif text.startswith('"""', i):
            j = text.find('"""', i + 3)
            j = n if j == -1 else j + 3
            for k in range(i + 3, max(i + 3, j - 3)):
                if out[k] != "\n":
                    out[k] = " "
            i = j
        elif c in ('"', "'"):
            j = i + 1
            while j < n and text[j] != c and text[j] != "\n":
                j += 2 if text[j] == "\\" else 1
            for k in range(i + 1, min(j, n)):
                out[k] = " "
            i = j + 1
        else:
            i += 1
    return "".join(out)


def _match_close(s: str, open_idx: int, op: str, cl: str) -> int:
    depth = 0
    for k in range(open_idx, len(s)):
        if s[k] == op:
            depth += 1
        elif s[k] == cl:
            depth -= 1
            if depth == 0:
                return k
    return -1


def _strip_generics(s: str) -> str:
    prev = None
    while prev != s:
        prev = s
        s = re.sub(r"<[^<>]*>", " ", s)
    return s


@dataclass(frozen=True)
class JavaMethodDecl:
    name: str
    name_line: int
    start_line: int  # first line of modifiers/annotations of the signature
    modifiers: tuple[str, ...]
    body: str  # masked body text ("" for abstract/interface declarations)
    owner: str = ""
    implicit_public: bool = False


def _mask_annotation_args(masked: str) -> str:
    """Blank the argument list of every annotation (`@SuppressWarnings({"a", "b"})`), keeping offsets and newlines,
    so braces inside annotation arguments are not taken for declaration or body boundaries."""
    out = list(masked)
    for m in re.finditer(r"@[\w.$]+\s*\(", masked):
        close = _match_close(masked, m.end() - 1, "(", ")")
        for k in range(m.end(), close if close >= 0 else len(masked)):
            if out[k] != "\n":
                out[k] = " "
    return "".join(out)


def java_method_declarations(text: str) -> list[JavaMethodDecl]:
    """Kernel-side Java method declaration finder (multi-line signatures, comments/strings masked)."""
    masked = _mask_annotation_args(_mask_java(text))
    decls: list[JavaMethodDecl] = []
    owners = []
    for type_match in re.finditer(r"\b(class|interface|enum|record)\s+([\w$]+)[^;{}]*\{", masked):
        opening = type_match.end() - 1
        closing = _match_close(masked, opening, "{", "}")
        if closing >= 0:
            owners.append((opening, closing, type_match.group(2), type_match.group(1)))
    for m in re.finditer(r"\b([A-Za-z_$][\w$]*)\s*\(", masked):
        name = m.group(1)
        if name in _JAVA_KEYWORDS:
            continue
        back = m.start() - 1
        while back >= 0 and masked[back].isspace():
            back -= 1
        if back >= 0 and masked[back] in ".$":
            continue  # a qualified call (`out.write(`), never a declaration
        seg_start = max(masked.rfind(";", 0, m.start()), masked.rfind("{", 0, m.start()), masked.rfind("}", 0, m.start())) + 1
        prefix = masked[seg_start:m.start()]
        cleaned = re.sub(r"@[\w.$]+(\s*\([^()]*(\([^()]*\)[^()]*)*\))?", " ", prefix)
        cleaned = _strip_generics(cleaned).replace("[", " ").replace("]", " ")
        toks = cleaned.split()
        if not toks or any(t in ("=", "->", "(", ")", "?", ":", "+", "-", "!", ".", ",", "&&", "||") for t in toks):
            continue
        if any(not re.match(r"^[\w$.]+$", t) for t in toks):
            continue
        mods = tuple(t for t in toks[:-1])
        type_tok = toks[-1]
        if type_tok in _JAVA_KEYWORDS or type_tok in _JAVA_MODIFIERS or any(t not in _JAVA_MODIFIERS for t in mods):
            continue
        open_idx = m.end() - 1
        close_idx = _match_close(masked, open_idx, "(", ")")
        if close_idx < 0:
            continue
        rest = masked[close_idx + 1:]
        tm = re.match(r"\s*(?:throws\s+[\w$.<>,\s]+?)?\s*([{;])", rest)
        if not tm:
            dm = re.match(r"\s*default\b[^;{}]*;", rest)
            if not dm:
                continue
            body = ""
        else:
            body = ""
            if tm.group(1) == "{":
                b_open = close_idx + 1 + tm.end() - 1
                b_close = _match_close(masked, b_open, "{", "}")
                body = masked[b_open:b_close + 1] if b_close > 0 else masked[b_open:]
        lead = len(prefix) - len(prefix.lstrip())
        start_off = seg_start + lead
        owner = next((o for o in reversed(owners) if o[0] < m.start() < o[1]), None)
        direct_member = bool(owner and masked.count("{", 0, m.start()) - masked.count("}", 0, m.start()) ==
                             masked.count("{", 0, owner[0]) - masked.count("}", 0, owner[0]) + 1)
        decls.append(JavaMethodDecl(name, masked.count("\n", 0, m.start()) + 1, masked.count("\n", 0, start_off) + 1, mods, body,
                                    owner[2] if owner and direct_member else "",
                                    bool(owner and direct_member and owner[3] == "interface" and "private" not in mods)))
    return decls


def _simple_class(class_name: str) -> str:
    return class_name.strip().split(".")[-1].split("$")[-1]


def _declares_type(text: str, simple: str) -> bool:
    return re.search(r"\b(class|interface|enum|record)\s+" + re.escape(simple) + r"\b", _mask_java(text)) is not None


def kernel_relation(decl: JavaMethodDecl, method_name: str, same_name_count: int) -> str:
    """The relation the kernel computes for a declaration with respect to `method_name`.

    Without a method, a public or protected declaration (or an implicitly public interface member) is a
    `public_entry`; private and package-private ones are unrelated.
    """
    if not method_name:
        visible = "public" in decl.modifiers or "protected" in decl.modifiers or decl.implicit_public
        return "public_entry" if visible else "unrelated"
    if decl.name == method_name:
        return "overload" if same_name_count > 1 else "target"
    if re.search(r"\b" + re.escape(method_name) + r"\s*\(", decl.body):
        return "delegate"
    if len(method_name) >= 4 and (decl.name.startswith(method_name[:4]) or method_name.startswith(decl.name[:4])):
        return "sibling"
    return "unrelated"


@dataclass(frozen=True)
class OracleReport:
    oracle: str
    verified: tuple[str, ...]
    invalid: tuple[str, ...]
    details: tuple[Mapping[str, Any], ...]
    subcall_checks: tuple[SubCallOracleCheck, ...] = ()
    pointers_valid: bool = False
    relations_valid: bool | None = None
    complete: bool | None = None
    answer_verified: bool = False

    def __post_init__(self) -> None:
        """Pointer summaries are ordered sets; details retain every individual claim/check."""
        object.__setattr__(self, "verified", tuple(dict.fromkeys(self.verified)))
        object.__setattr__(self, "invalid", tuple(dict.fromkeys(self.invalid)))

    @property
    def passed(self) -> bool:
        """Every claimed entry verified. Completeness is the separate `complete` claim; it never withholds a
        correct partial answer (a bounded program may shorten its output)."""
        return not self.invalid and bool(self.verified)

    def claims(self) -> dict[str, Any]:
        """Explicitly separate pointer existence from semantic correctness and completeness."""
        return {k: getattr(self, k) for k in ("pointers_valid", "relations_valid", "complete", "answer_verified")}


def oracle_file_line(workspace_root: Path, args: Mapping[str, Any], output: Mapping[str, Any], program_hash: str) -> OracleReport:
    raw = _output_pointers(output)
    ok, bad = verify_path_line_pointers(raw, workspace_root)
    return OracleReport("file_line", tuple(ok), tuple(bad), tuple({"pointer": p, "ok": p in ok} for p in raw),
                        pointers_valid=bool(ok) and not bad)


def _output_pointers(output: Mapping[str, Any]) -> list[str]:
    raw = output.get("pointers") or ()
    if not isinstance(raw, (list, tuple)):
        return ["<malformed pointers array>"]
    return [str(p) for p in raw]


def _entry_point_index(root: Path, class_name: str, method: str) -> tuple[set[tuple[str, str, int, str]], bool]:
    """Independent bounded declaration index; incompletely indexed sources cannot certify completeness."""
    files, report = collect_java_sources(root)
    simple = _simple_class(class_name)
    expected: set[tuple[str, str, int, str]] = set()
    for rel, text in files.items():
        if "." in class_name:
            package = re.search(r"\bpackage\s+([\w.]+)\s*;", _mask_java(text))
            if not package or not class_name.startswith(package.group(1) + "."):
                continue
            # `pkg.Type`, or `pkg.Outer.Inner` for a nested type: every part after the package is a type here.
            if not all(_declares_type(text, part) for part in class_name[len(package.group(1)) + 1:].split(".")):
                continue
        decls = [d for d in java_method_declarations(text) if d.owner == simple]
        same = sum(d.name == method for d in decls)
        for decl in decls:
            relation = kernel_relation(decl, method, same)
            if relation != "unrelated":
                expected.add((rel, decl.name, decl.name_line, relation))
    indexed = bool(simple) and not any(report[k] for k in ("omitted_for_budget", "truncated_files", "unreadable_files", "omitted_for_safety"))
    return expected, indexed


def oracle_java_entry_point(workspace_root: Path, args: Mapping[str, Any], output: Mapping[str, Any],
                            program_hash: str) -> OracleReport:
    """Every entry must be a real method declaration of the requested type, with the right relation.

    - The file must resolve inside the workspace and be `<Class>.java` (or declare the class).
    - The pointer line must fall on the signature of a declaration of `entry["method"]` that is a direct
      member of the named type (kernel parser); members of nested or anonymous classes are refused.
    - `target`/`overload` entries must name the requested method; `delegate` entries must call it;
      `public_entry` entries must be public or protected. The claimed relation must equal the relation
      the kernel recomputes.
    - `complete` (reported, not required): the answer equals the kernel's index of the named type.
    - An optional `lm_relation` (a sub-call's classification) is checked against the kernel relation
      and recorded as a sub-call oracle check (D-7 condition b).
    """
    root = Path(workspace_root).resolve()
    simple = _simple_class(str(args.get("class_name") or ""))
    method = str(args.get("method_name") or "").strip()
    verified: list[str] = []
    invalid: list[str] = []
    details: list[dict[str, Any]] = []
    checks: list[SubCallOracleCheck] = []
    cache: dict[str, tuple[str, list[JavaMethodDecl]] | None] = {}
    expected, indexed = _entry_point_index(root, str(args.get("class_name") or ""), method)
    found: set[tuple[str, str, int, str]] = set()
    entry_pointers: list[str] = []
    entries = output.get("entry_points") or ()
    if not isinstance(entries, (list, tuple)):
        invalid.append("malformed entry_points array")
        entries = ()
    for idx, entry in enumerate(entries):
        if not isinstance(entry, Mapping):
            invalid.append(f"entry[{idx}]")
            entry_pointers.append("")
            details.append({"entry": idx, "ok": False, "reason": "not an object"})
            continue
        ptr = str(entry.get("pointer") or f"{entry.get('file')}:{entry.get('line')}")
        entry_pointers.append(ptr)
        reason = ""
        m = re.match(r"^([^:]+):(\d+)$", ptr)
        if not m:
            reason = "pointer is not path:line"
        else:
            rel, line = m.group(1), int(m.group(2))
            fpath = (root / rel).resolve()
            try:
                fpath.relative_to(root)
                inside = True
            except ValueError:
                inside = False
            if not inside or not fpath.is_file() or fpath.suffix != ".java":
                reason = "file not in workspace"
            else:
                if rel not in cache:
                    text = fpath.read_text(encoding="utf-8", errors="replace")
                    cache[rel] = (text, java_method_declarations(text))
                text, decls = cache[rel]  # type: ignore[misc]
                if simple and fpath.name != f"{simple}.java" and not _declares_type(text, simple):
                    reason = f"not in class {simple}"
                else:
                    name = str(entry.get("method") or "")
                    hit = next((d for d in decls if d.name == name and d.owner == simple and d.start_line <= line <= d.name_line), None)
                    if hit is None:
                        other = next((d for d in decls if d.name == name and d.start_line <= line <= d.name_line), None)
                        reason = (f"{name}() at line {line} is a member of {other.owner or 'an anonymous class'}, not {simple}"
                                  if other is not None else f"no declaration of {name or '?'}() at line {line}")
                    else:
                        same = sum(1 for d in decls if d.name == method and d.owner == simple) if method else 0
                        rel_k = kernel_relation(hit, method, same)
                        claimed = str(entry.get("relation") or "")
                        if method and claimed in ("target", "overload") and name != method:
                            reason = f"relation {claimed} but method {name} != {method}"
                        elif claimed != rel_k or rel_k == "unrelated":
                            reason = f"relation {claimed!r} != kernel {rel_k!r}"
                        if not reason:
                            key = (rel, name, hit.name_line, rel_k)
                            if key not in expected:
                                reason = "declaration is outside the requested class index"
                            else:
                                found.add(key)
                        lm_rel = entry.get("lm_relation")
                        # "error": the sub-call returned no answer (e.g. refused by the budget): nothing to check.
                        if isinstance(lm_rel, str) and lm_rel and lm_rel.strip().lower() != "error":
                            checks.append(SubCallOracleCheck(
                                call_id=f"{program_hash}:entry{idx}", program_hash=program_hash,
                                oracle_kind="java_relation", oracle_passed=lm_rel.strip().lower() == rel_k,
                            ))
        ok = not reason
        (verified if ok else invalid).append(ptr)
        details.append({"entry": idx, "pointer": ptr, "ok": ok, **({"reason": reason} if reason else {})})
    complete = indexed and found == expected and bool(expected) and not output.get("truncated", False)
    for rel, name, line, relation in sorted(expected - found)[:40]:
        details.append({"pointer": f"{rel}:{line}", "method": name, "relation": relation, "ok": False,
                        "reason": "missing declaration from answer"})
    raw_pointers = _output_pointers(output)
    good_pointers, bad_pointers = verify_path_line_pointers([*raw_pointers, *entry_pointers], root)
    invalid.extend(bad_pointers)
    valid = not invalid and bool(verified)
    return OracleReport("java_entry_point", tuple(verified), tuple(invalid), tuple(details), tuple(checks),
                        pointers_valid=bool(good_pointers) and not bad_pointers, relations_valid=valid, complete=complete,
                        answer_verified=valid and complete)


OracleFn = Callable[[Path, Mapping[str, Any], Mapping[str, Any], str], OracleReport]
KERNEL_ORACLES: dict[str, OracleFn] = {
    "file_line": oracle_file_line,
    "java_entry_point": oracle_java_entry_point,
}


# --------------------------------------------------------------------------------------------------
# Runtime
# --------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ProgramResult:
    program_name: str
    program_hash: str
    ok: bool
    abstained: bool
    output: Any
    pointers: tuple[str, ...]
    verified_pointers: tuple[str, ...]
    invalid_pointers: tuple[str, ...]
    sub_calls_used: int
    wall_s: float
    error: str = ""
    oracle_verified: bool | None = None
    oracle_kind: str = ""
    oracle_details: tuple[Mapping[str, Any], ...] = ()
    subcall_checks: tuple[Mapping[str, Any], ...] = ()
    limits: Mapping[str, Any] = field(default_factory=dict)
    limit_violations: tuple[str, ...] = ()
    broker: Mapping[str, Any] = field(default_factory=dict)
    sources: Mapping[str, Any] = field(default_factory=dict)
    sandboxed: bool = True
    # Accepted semantic output (what may reach the executor): ran (`ok`) AND either abstained without
    # oracle-rejected claims or returned an answer the kernel oracle verified. `ok` alone is execution.
    accepted: bool = False
    oracle_claims: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Keep output/telemetry pointer lists unique without discarding oracle diagnostics."""
        for name in ("pointers", "verified_pointers", "invalid_pointers"):
            object.__setattr__(self, name, tuple(dict.fromkeys(getattr(self, name))))

    @property
    def oracle_rejected(self) -> bool:
        """The program ran and answered, but the kernel oracle rejected its output."""
        return self.ok and not self.accepted

    def to_dict(self) -> dict[str, Any]:
        return asdict(self) | {"oracle_rejected": self.oracle_rejected}

    def result_digest(self) -> str:
        return hashlib.sha256(json.dumps(self.output, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:16]

    def executor_view(self) -> dict[str, Any]:
        """What the executor may see: the output when accepted, else an abstention with a diagnostic.

        An oracle-rejected answer is never returned as results: only the rejected pointers and the
        kernel's reasons are listed (bounded), under `unverified: oracle rejected`.
        """
        if self.accepted and isinstance(self.output, Mapping):
            return dict(self.output) | {"oracle_claims": dict(self.oracle_claims)}
        if self.accepted:
            return {"result": self.output}
        if not self.ok:
            return {"error": self.error, "abstained": True}
        reasons = [{"pointer": str(d.get("pointer") or d.get("entry")), "reason": str(d.get("reason") or "not verified")}
                   for d in self.oracle_details if not d.get("ok")][:20]
        return {
            "abstained": True,
            "unverified": "oracle rejected",
            "oracle": self.oracle_kind,
            "oracle_claims": dict(self.oracle_claims),
            "rejected_pointers": list(self.invalid_pointers)[:20],
            "rejected": reasons,
            "note": "The program's answer failed the kernel correctness check and is withheld; "
                    "use the fallback in its PROGRAM.md (read the code directly).",
        }


def _failed(spec: ProgramSpec, t0: float, error: str, *, sub_calls: int = 0, sandboxed: bool = True,
            **extra: Any) -> ProgramResult:
    return ProgramResult(
        program_name=spec.name, program_hash=spec.content_hash, ok=False, abstained=True, output=None, pointers=(),
        verified_pointers=(), invalid_pointers=(), sub_calls_used=sub_calls, wall_s=round(time.monotonic() - t0, 3),
        error=error[:600], oracle_verified=False, oracle_kind=spec.contract.oracle if spec.contract else "",
        limits=spec.limits.to_dict(), sandboxed=sandboxed, **extra,
    )


def _bound_output(parsed: Mapping[str, Any], cap: int) -> tuple[dict[str, Any], bool]:
    """Deterministically shrink a program result to `cap` JSON chars (entries dropped from the end)."""
    out = dict(parsed)
    if len(json.dumps(out, default=str)) <= cap:
        return out, False
    entries = list(out.get("entry_points") or [])
    pointers = list(out.get("pointers") or [])
    while entries and len(json.dumps(out, default=str)) > cap:
        entries.pop()
        if pointers:
            pointers.pop()
        out["entry_points"], out["pointers"] = entries, pointers
    out["truncated"] = True
    if len(json.dumps(out, default=str)) > cap:
        out = {"abstained": bool(parsed.get("abstained", False)), "truncated": True,
               "summary": str(parsed.get("summary") or "")[: max(0, cap // 2)], "entry_points": [], "pointers": []}
    return out, True


class ProgramRuntime:
    """Runs C11 programs on the Bubblewrap-sandboxed harness-cg worker, through the §2.5 broker.

    There is no unsandboxed mode: without `bwrap` on PATH (or if the sandbox cannot start) the
    result is `ok=False` with a `sandbox unavailable` error and the program never runs.
    """

    def __init__(self, *, oracles: Mapping[str, OracleFn] | None = None, max_source_bytes: int = 3_000_000) -> None:
        self.oracles = dict(oracles or KERNEL_ORACLES)
        self.max_source_bytes = max_source_bytes

    def execute(
        self,
        spec: ProgramSpec,
        *,
        args: Mapping[str, Any],
        workspace_root: Path,
        bridge: GatewaySubCallBridge,
        rollout_id: str | None = None,
        files: Mapping[str, str] | None = None,
    ) -> ProgramResult:
        t0 = time.monotonic()
        errs = validate_program_contract(spec)
        if errs:
            return _failed(spec, t0, "contract validation failed: " + "; ".join(errs[:6]))
        if not bwrap_available():
            return _failed(spec, t0, "sandbox unavailable: bwrap is not installed; C11 programs never run unsandboxed",
                           sandboxed=False)
        contract = spec.contract
        assert contract is not None
        lim = contract.limits
        if not isinstance(args, Mapping) or len(json.dumps(dict(args), default=str)) > lim.max_input_chars:
            return _failed(spec, t0, f"program args must be an object of at most {lim.max_input_chars} JSON chars")
        deadline = t0 + lim.timeout_s
        # The ledger reserves (and the provider is asked for) the provider limit; the accepted answer
        # is cut to the program's own `max_tokens_per_call`.
        scoped = bridge.scoped(
            max_sub_calls=lim.max_sub_calls,
            system_prompt=contract.sub_call_contract.strip() or bridge.system_prompt,
            max_output_tokens_per_call=program_provider_output_limit(lim),
            max_response_chars=lim.max_tokens_per_call * CHARS_PER_TOKEN,
            deadline_monotonic=deadline,
        )
        if files is None:
            files, src_report = collect_java_sources(workspace_root, max_total_bytes=self.max_source_bytes)
        else:
            src_report = {"files": len(files), "bytes": sum(len(v) for v in files.values()), "supplied": True}
        context = {"args": dict(args), "files": dict(files), "limits": lim.to_dict()}
        rid = rollout_id or f"prog-{spec.name}-{spec.content_hash[:8]}"
        driver_code = (
            "import json as _json\n"
            f"{spec.program_py}\n"
            "_res = run(context['args'], context, llm_query)\n"
            "answer['content'] = _json.dumps(_res, default=str)\n"
            "answer['ready'] = True\n"
        )
        broker_stats: dict[str, Any] = {}
        try:
            with HarnessCGRuntime(
                scoped,
                exec_timeout_s=lim.timeout_s,
                use_bwrap=True,
                max_input_chars=lim.max_input_chars,
                max_output_chars=min(lim.max_output_chars, lim.max_tokens_per_call * CHARS_PER_TOKEN),
                cpu_seconds=int(lim.timeout_s) + 10,
                max_procs=16,
                max_batch=lim.max_fan_out,
                max_concurrent=lim.max_fan_out,
            ) as rt:
                rt.start(rid, context=context)
                ex = rt.execute(driver_code)
                broker_stats = rt.broker_stats()
        except (RLMRuntimeError, OSError) as exc:
            return _failed(spec, t0, f"sandbox unavailable or failed: {type(exc).__name__}: {exc}",
                           sub_calls=scoped.call_count, broker=broker_stats, sources=src_report)
        wall = time.monotonic() - t0
        violations: list[str] = []
        if wall > lim.timeout_s + 5.0:
            violations.append(f"wall {wall:.1f}s exceeded timeout_s={lim.timeout_s:g}")
        if scoped.call_count > lim.max_sub_calls:
            violations.append(f"sub-calls {scoped.call_count} > max_sub_calls={lim.max_sub_calls}")
        for r in broker_stats.get("rejected_requests") or ():
            if r.get("code") in (413, 429):
                violations.append(f"broker refused: {r.get('reason')}")
        if not ex.ok or ex.final_answer is None:
            return _failed(spec, t0, (ex.error or ex.stderr or "program produced no answer"), sub_calls=scoped.call_count,
                           broker=broker_stats, sources=src_report, limit_violations=tuple(violations))
        if violations and any(v.startswith("wall") for v in violations):
            return _failed(spec, t0, "; ".join(violations), sub_calls=scoped.call_count, broker=broker_stats,
                           sources=src_report, limit_violations=tuple(violations))
        try:
            parsed = json.loads(ex.final_answer)
        except json.JSONDecodeError as exc:
            return _failed(spec, t0, f"program result is not JSON: {exc}", sub_calls=scoped.call_count, broker=broker_stats)
        if not isinstance(parsed, Mapping):
            return _failed(spec, t0, "program result must be a JSON object", sub_calls=scoped.call_count, broker=broker_stats)
        bounded, truncated = _bound_output(parsed, lim.max_output_chars)
        if truncated:
            violations.append(f"output exceeded max_output_chars={lim.max_output_chars}; truncated")
        abstained = bool(bounded.get("abstained", False))
        raw_ptrs = [str(p) for p in (bounded.get("pointers") or ()) if isinstance(p, str)]
        oracle_fn = self.oracles.get(contract.oracle)
        if oracle_fn is None:
            return _failed(spec, t0, f"no kernel oracle {contract.oracle!r}", sub_calls=scoped.call_count)
        report = oracle_fn(Path(workspace_root), args, bounded, spec.content_hash)
        if abstained:
            oracle_ok: bool | None = None if not report.invalid else False
        else:
            oracle_ok = report.passed
        return ProgramResult(
            program_name=spec.name,
            program_hash=spec.content_hash,
            ok=True,
            abstained=abstained,
            output=bounded,
            pointers=tuple(raw_ptrs),
            verified_pointers=report.verified,
            invalid_pointers=report.invalid,
            sub_calls_used=scoped.call_count,
            wall_s=round(wall, 3),
            oracle_verified=oracle_ok,
            oracle_kind=report.oracle,
            oracle_details=report.details,
            oracle_claims=report.claims(),
            subcall_checks=tuple(asdict(c) for c in report.subcall_checks),
            limits=lim.to_dict(),
            limit_violations=tuple(violations),
            broker=broker_stats,
            sources=src_report,
            accepted=oracle_ok is not False,  # abstention without rejected claims, or an oracle-verified answer
        )


def run_program_contract_tests(
    spec: ProgramSpec,
    workspaces: Mapping[str, Path],
    *,
    bridge: GatewaySubCallBridge,
    kinds: Sequence[str] = ("known_local", "unseen_composition"),
    runtime: ProgramRuntime | None = None,
) -> list[dict[str, Any]]:
    """Run the contract's test cases whose `task_ref` has a workspace; unresolved refs are reported.

    `expect` keys: `file` (exact path of every entry), `file_suffix`, `min_entries`, `relations`
    (each must occur), `abstained`, `oracle_verified` (default true unless abstaining).
    """
    rt = runtime or ProgramRuntime()
    assert spec.contract is not None
    rows: list[dict[str, Any]] = []
    for case in spec.contract.tests:
        if case.kind not in kinds:
            continue
        ws = workspaces.get(case.task_ref)
        if ws is None:
            rows.append({"kind": case.kind, "task_ref": case.task_ref, "status": "unresolved"})
            continue
        for i, args in enumerate(case.args):
            res = rt.execute(spec, args=args, workspace_root=ws, bridge=bridge, rollout_id=f"t-{spec.name}-{i}")
            exp = case.expect
            out = res.output if isinstance(res.output, Mapping) else {}
            entries = list(out.get("entry_points") or [])
            fails: list[str] = []
            if not res.ok:
                fails.append(f"error: {res.error}")
            if "abstained" in exp and bool(exp["abstained"]) != res.abstained:
                fails.append(f"abstained={res.abstained}")
            if not exp.get("abstained"):
                if exp.get("oracle_verified", True) and res.oracle_verified is not True:
                    fails.append("oracle not verified")
                if len(entries) < int(exp.get("min_entries", 1)):
                    fails.append(f"{len(entries)} entries < {exp.get('min_entries', 1)}")
                if exp.get("file") and any(e.get("file") != exp["file"] for e in entries):
                    fails.append("entry outside expected file")
                if exp.get("file_suffix") and any(not str(e.get("file", "")).endswith(exp["file_suffix"]) for e in entries):
                    fails.append("entry outside expected file suffix")
                for r in exp.get("relations") or ():
                    if not any(e.get("relation") == r for e in entries):
                        fails.append(f"no {r} entry")
            rows.append({"kind": case.kind, "task_ref": case.task_ref, "call": i, "status": "fail" if fails else "pass",
                         "failures": fails, "entries": len(entries), "oracle_verified": res.oracle_verified})
    return rows


# --------------------------------------------------------------------------------------------------
# LID compatibility wrappers (one implementation in lid_telemetry)
# --------------------------------------------------------------------------------------------------


def render_lid_telemetry_md(measurements: Sequence[LIDMeasurement]) -> str:
    """Editor-facing `context/telemetry/lid.md` (delegates to `lid_telemetry.render_lid_md`)."""
    return render_lid_md(measurements)

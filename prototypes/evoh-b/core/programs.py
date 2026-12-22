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
separate `complete` claim, which does not withhold a correct partial answer, and requires the answer's counts (the
summary's `<shown> of <total>` and `omitted_entries`, when stated) to match that index. `oracle_claims` separates
`pointers_valid`, `relations_valid`, `complete` and `answer_verified` (relations valid and complete).
Completeness is relative to this syntactic index, not a proof of Java dispatch, reflection or behavioral
correctness. `build_log_triage`, `diagnostic_fields` and `profile_hotspot` re-parse the program's input
(a build log, one diagnostic, a profile) with the kernel's own parsers and the workspace's Java sources:
every pointer must exist in the workspace AND be the location the input names (a frame, a compiler
location, a hot method's declaration), and every deterministic claim (category, extracted field, sample
count) must equal the kernel's.

**Sub-call checks (D-7 condition b).** Every sub-call a program reports (`lm_calls`, or `lm_call` on a
`locate_entry_points` entry) is checked against a deterministic ground-truth label the kernel computes
(accuracy, never agreement). The kernel parses the model's answer from the reply the broker actually
returned (host side), linked to the program's call order by the sub-call input digest the driver records
inside the sandbox. A check is `linked` only when that dispatched input also NAMES the item the program
declares for it (`SUBCALL_LINK_RULES`, one rule per check kind; the input text is kept on the kernel side
only, never in a row or record), so a program cannot relabel replies after seeing them; an unlinked check
(no dispatched call behind it, or an item its input does not name) is recorded with its `link_reason` and
`oracle_passed = None`, and never counts toward accuracy. Each row (`ProgramSubCallCheck`) carries the
program name and content hash, the check kind (`oracle_kind`), the verdict, the ground-truth label, the
model's answer, the input digest and size, the locality mode and `linked`. A call that returned no answer
(refused, failed) is not a check; `ProgramResult.subcall_counts` counts, from the host broker, the
sub-calls dispatched to the model, answered and refused, and the linked and unlinked checks (the primary
accuracy is correct linked checks over dispatched sub-calls).

**Semantic checks (Q1).** Some sub-calls ask questions whose answer is not knowable at run time: which listed
production frame is a failing test's fault site (`triage_fault_site`), and whether an entry point needs the same
change as the method being changed (`locate_same_change`). Their rows carry `semantic: true`, a `semantic_kind`
(`fault_site`, `same_change`), no verdict (`oracle_passed = None`) and no ground truth, plus the private fields
the later analysis labels them with (`model_answer`, `rule_answer` = the rule-only answer to the same question,
`test_id`, `target`; for fault sites also `rule_answer_frame`, the first-frame rule, and `options`, the listed
candidates with their provenance, so a NONE answer can be labelled). The oracles still verify the program's use of
these answers (a listed candidate and its pointer, the deterministic defect grouping, the reply's same-change answer).
The fault-site candidates (`fault_site_candidates`) are recomputed by the kernel: the stack's production frames, then
the production methods the failing test statements and the failing test method call (the `failing_tests` context),
then one call hop, resolved by name and filtered by the classes the calling file names, at most 8. Like every row,
they are kept in the program record (the sidecar's session record), never in the executor's view.

**Locality (LID-5 ablation).** `ProgramRuntime.execute(locality=...)`: in `bounded` mode (default) each
sub-call input is bounded by the program's declared `max_input_chars`; in `unbounded` mode the seed programs send
their bounded input and then the whole relevant files or log (a strict superset), bounded by the declared ablation
bound `UNBOUNDED_MAX_INPUT_CHARS` (enforced by the same broker). Programs read the mode from `context["locality"]` and
the bound from `context["input_bound_chars"]`. Every check row records, from its dispatched input, whether it held the
bounded input's sections, a windowed log and every whole source (`prompt_superset`, `prompt_log_windowed`,
`prompt_sources_included`).

**Executor-facing reasons.** An oracle reason about a sub-model's answer is a fixed text (`_Why`); the claimed and
replied answers are kept in the detail row's `detail`, which `ProgramResult.executor_view` never shows.

**Executor view of entry points (decision 2c, 2026-12-19).** Of a `java_entry_point` answer (and of any
`locate_entry_points` answer) the executor sees only what the kernel itself checked: `_entry_point_view` writes the view
from the oracle's `kernel_view` (per verified entry the declaration the kernel parsed: file, line, class, method, erased
parameter types, modifiers, the kernel's relation and pointer; a summary and `omitted_entries` from the kernel's own
shown and total counts), never from the program's text, so the sub-model's answers (`lm_same_change`, `lm_relation`,
`lm_call`), the same-change notes and any completeness wording stay out; an abstention shows only its bounded `reason`
and `fallback`, a failed run a fixed error category. `EXECUTOR_HIDDEN_CLAIMS` drops the oracle's `complete` and
`answer_verified` (relations valid and complete) claims, and a rejection reason about a sub-call answer becomes one
fixed text. The same-change and relation sub-calls still run for measurement: the full output, its oracle verdict and
claims and the sub-call checks stay in the private result (`ProgramResult.output`, `oracle_claims`, `subcall_checks`).

**Context.** `context["files"]` holds the Java sources the contract's `Context sources` declare
(`java_main`, the default, or `java_main+test`); `context["index"]` maps every Java source path (main
and test) to its line count; `context["artifacts"][<input>]` holds each `path`-typed input the kernel
loaded (confined to the workspace and this session's saved tool output; JFR recordings are converted
to execution-sample stacks). With `+failing_tests` (`java_main+failing_tests`), `context["failing_tests"]` holds,
per failing test of the build-log input, the code of that test (`failing_tests_context`): the kernel reads only the
test methods the log's frames name, from the run workspace's test roots, bounded; the program never names a path.
In natural use that is the executor's workspace (its visible and own tests); in probe mode, the workspace the probe
runs (the start state with the evaluation's tests applied).

**Seed programs.** `SEED_PROGRAM_NAMES` under `policies/programs/`; `seed_program_tree()` is the H0p
start tree (the seeds as ordinary tree components, plus the seed C11 hooks policy `policies/c11_hooks.json`). The
sidecar's legacy `seed_programs` fallback serves only the qualification seed (`QUALIFICATION_SEED_PROGRAMS`), as
before.

LID (D-7) lives in `lid_telemetry`; `measure_lid_status` and `render_lid_telemetry_md` here are thin
wrappers kept for existing callers.
"""
from __future__ import annotations

import ast
from collections import Counter
from dataclasses import asdict, dataclass, field, replace
import glob as pyglob
import hashlib
import json
import os
from pathlib import Path
import re
import threading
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
    "BUILD_FAILURE_CATEGORIES",
    "DEFAULT_LOCALITY",
    "KERNEL_ORACLES",
    "LIDMeasurement",
    "LOCALITY_MODES",
    "OracleEvidence",
    "PROGRAM_NAME_RE",
    "PROGRAM_SUB_MIN_OUTPUT_TOKENS",
    "ProgramContract",
    "ProgramLimits",
    "ProgramResult",
    "ProgramRuntime",
    "ProgramSpec",
    "ProgramSubCallCheck",
    "ProgramTestCase",
    "QUALIFICATION_SEED_PROGRAMS",
    "SEED_PROGRAMS_DIR",
    "SEED_PROGRAM_NAMES",
    "SUBCALL_LINK_RULES",
    "SubCallOracleCheck",
    "UNBOUNDED_MAX_INPUT_CHARS",
    "collect_java_sources",
    "call_names",
    "diagnostic_labels",
    "failing_tests_context",
    "fault_site_answer",
    "fault_site_candidates",
    "group_defects",
    "java_source_index",
    "listed_production_frames",
    "MainDeclarationIndex",
    "named_types",
    "program_log_text",
    "site_identity",
    "load_delivered_programs",
    "load_program_artifacts",
    "load_program_from_dir",
    "load_program_from_tree",
    "locality_input_bound",
    "locate_target_args",
    "measure_lid_status",
    "parse_build_log",
    "parse_diagnostic",
    "parse_profile",
    "parse_program_contract",
    "program_provider_output_limit",
    "render_lid_telemetry_md",
    "run_program_contract_tests",
    "same_change_answer",
    "same_change_target",
    "seed_program_tree",
    "validate_program_contract",
    "validate_program_source",
    "validate_program_tree",
    "verify_path_line_pointers",
]

SEED_PROGRAMS_DIR = Path(__file__).resolve().parents[1] / "policies" / "programs"
DELIVERED_PROGRAMS_REL = Path(".evoh") / "programs"
PROGRAM_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
# The four seed programs (D-6): the H0p start tree. Order is the listing order.
SEED_PROGRAM_NAMES: tuple[str, ...] = ("locate_entry_points", "triage_build_log", "decode_diagnostic", "profile_hotspots")
# The legacy sidecar fallback (`seed_programs: true`, `evoh stream --seed-programs`) serves only the
# qualification seed, so that setting keeps the program set it always had (decision H).
QUALIFICATION_SEED_PROGRAMS: tuple[str, ...] = ("locate_entry_points",)

# LID-5 locality ablation: in `unbounded` mode a sub-call receives the whole relevant file or log. The
# declared bound of that mode (enforced by the same broker) holds the largest Gson source file whole, with
# line numbers (about 75,000 characters).
LOCALITY_MODES: tuple[str, ...] = ("bounded", "unbounded")
DEFAULT_LOCALITY = "bounded"
UNBOUNDED_MAX_INPUT_CHARS = 120_000
# `Context sources` a contract may declare: what `context["files"]` holds (`java_main`, plus the test sources with
# `+test`), and with `+failing_tests` the kernel-derived `context["failing_tests"]` (`failing_tests_context`: only the
# failing test methods a build-log input names, read from the run workspace's test roots).
CONTEXT_SOURCES: tuple[str, ...] = ("java_main", "java_main+test", "java_main+failing_tests", "java_main+test+failing_tests")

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


def locality_input_bound(limits: "ProgramLimits", locality: str = DEFAULT_LOCALITY) -> int:
    """Per-sub-call input bound (chars) for `locality`: the program's declared `max_input_chars` when
    `bounded`; the declared ablation bound `UNBOUNDED_MAX_INPUT_CHARS` when `unbounded`."""
    if locality not in LOCALITY_MODES:
        raise ValueError(f"program_locality must be one of {list(LOCALITY_MODES)}, got {locality!r}")
    declared = int(limits.max_input_chars)
    return max(declared, UNBOUNDED_MAX_INPUT_CHARS) if locality == "unbounded" else declared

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
    context_sources: str = "java_main"  # what `context["files"]` holds (`Context sources:` in the Input section)

    @property
    def path_inputs(self) -> tuple[str, ...]:
        """Inputs of type `path`: the kernel loads them (confined) into `context["artifacts"]`."""
        return tuple(f.name for f in self.inputs if f.type.strip().lower() == "path")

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
_CONTEXT_SOURCES_LINE = re.compile(r"^\s*[-*]\s*context sources?\s*:\s*`?([\w+]+)`?", re.I)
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
    context_sources = "java_main"
    for line in sections.get("input", "").splitlines():
        m = _INPUT_LINE.match(line)
        cs = _CONTEXT_SOURCES_LINE.match(line)
        if m:
            meta = m.group(2).lower()
            inputs.append(InputField(m.group(1), m.group(2).split(",")[0].strip(), "required" in meta and "optional" not in meta,
                                     m.group(3).strip()))
        elif cs:
            context_sources = cs.group(1).lower()
            if context_sources not in CONTEXT_SOURCES:
                errors.append(f"{where}: unknown context sources {context_sources!r}; expected one of {list(CONTEXT_SOURCES)}")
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
        context_sources=context_sources if context_sources in CONTEXT_SOURCES else "java_main",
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


def seed_program_tree(names: Sequence[str] | None = None, *, hooks: bool | None = None) -> dict[str, str]:
    """The H0p start tree: `{"programs/<name>/program.py": text, "programs/<name>/PROGRAM.md": text}` for the
    seed programs `names` (default: all of `SEED_PROGRAM_NAMES`), read from `policies/programs/`, plus the seed
    C11 hooks policy `policies/c11_hooks.json` (`core.c11_hooks`; the triage hook only, pre-Stage-B decision 2b) when
    `hooks` is true (default: only for the full seed set, so H0p = the seed programs + the hooks policy).

    Only those two files per program (never caches or other files). Raises `KeyError` for a name that is
    not a seed program and `FileNotFoundError` when a seed file is missing.
    """
    chosen = tuple(SEED_PROGRAM_NAMES if names is None else names)
    unknown = [n for n in chosen if n not in SEED_PROGRAM_NAMES]
    if unknown:
        raise KeyError(f"not seed programs: {unknown}; seeds: {list(SEED_PROGRAM_NAMES)}")
    tree: dict[str, str] = {}
    for name in chosen:
        for fname in ("program.py", "PROGRAM.md"):
            path = SEED_PROGRAMS_DIR / name / fname
            if not path.is_file() or path.is_symlink():
                raise FileNotFoundError(f"seed program file missing: {path}")
            tree[f"programs/{name}/{fname}"] = path.read_text(encoding="utf-8")
    if (names is None) if hooks is None else hooks:
        from .c11_hooks import TREE_C11_HOOKS_REL, seed_c11_hooks_text

        tree[TREE_C11_HOOKS_REL] = seed_c11_hooks_text()
    return tree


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

    The qualification seed (`QUALIFICATION_SEED_PROGRAMS` under `policies/programs/`) is used only when
    `allow_seed` is set and nothing was delivered; an invalid delivered program is reported and never
    replaced by a seed. The other seeds reach a run only as tree components (`seed_program_tree`).
    """
    root = Path(workspace) / DELIVERED_PROGRAMS_REL
    specs: dict[str, ProgramSpec] = {}
    errors: list[str] = []
    delivered = sorted(p for p in root.iterdir() if p.is_dir()) if root.is_dir() else []
    candidates = [(p, "delivered") for p in delivered]
    if not delivered and allow_seed and SEED_PROGRAMS_DIR.is_dir():
        candidates = [(SEED_PROGRAMS_DIR / n, "seed") for n in QUALIFICATION_SEED_PROGRAMS if (SEED_PROGRAMS_DIR / n).is_dir()]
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


def java_source_index(workspace_root: Path, *, max_files: int = 20_000, max_file_bytes: int = 2_000_000) -> dict[str, int]:
    """Line count of every Java source of the workspace (main, test and others), keyed by relative path.

    Same exclusions as `collect_java_sources` (build output, VCS, harness directories); symlinks and paths
    resolving outside the workspace are refused. Programs receive it as `context["index"]`; the kernel's
    oracles build their own copy.
    """
    root = Path(workspace_root).resolve()
    out: dict[str, int] = {}
    if not root.is_dir():
        return out
    for p in sorted(root.rglob("*.java")):
        rel_parts = p.relative_to(root).parts
        if any(part in _SKIP_PARTS for part in rel_parts) or p.is_symlink() or not p.is_file():
            continue
        if not p.resolve().is_relative_to(root):
            continue
        try:
            data = p.read_bytes()
        except OSError:
            continue
        if len(data) > max_file_bytes:
            continue
        out["/".join(rel_parts)] = len(data.decode("utf-8", errors="replace").splitlines())
        if len(out) >= max_files:
            break
    return out


def _java_package_paths(index: Mapping[str, int]) -> dict[str, list[tuple[str, str]]]:
    """`<package path>/<File>.java` -> `[(relative path, "main"|"test")]` over the Maven source roots, sorted."""
    out: dict[str, list[tuple[str, str]]] = {}
    for rel in sorted(index):
        probe = "/" + rel
        for marker, role in (("/src/main/java/", "main"), ("/src/test/java/", "test")):
            i = probe.find(marker)
            if i >= 0:
                out.setdefault(probe[i + len(marker):], []).append((rel, role))
                break
    return out


def _frame_source(cls: str, file_name: str | None, packages: Mapping[str, list[tuple[str, str]]]) -> tuple[str, str] | None:
    """(relative path, role) of the source of a frame's class: package path of the outer class plus the
    frame's file name (or `<Outer>.java`); the first match in sorted path order."""
    outer = cls.split("$", 1)[0]
    pkg, _, simple = outer.rpartition(".")
    fname = file_name or f"{simple}.java"
    hits = packages.get(f"{pkg.replace('.', '/')}/{fname}" if pkg else fname) or []
    return hits[0] if hits else None


def _resolve_path_suffix(path: str, index: Mapping[str, int]) -> str | None:
    """The longest indexed relative path that `path` (as printed, often absolute) ends with."""
    probe = "/" + str(path).strip().replace("\\", "/").lstrip("/")
    best: str | None = None
    for rel in index:
        if probe.endswith("/" + rel) and (best is None or len(rel) > len(best)):
            best = rel
    return best


MAX_ARTIFACT_CHARS = 400_000  # per path-typed input; beyond it the middle is omitted (head and tail kept)


def jfr_stack_text(path: Path, *, stack_depth: int = 24, max_stacks: int = 4_000) -> str:
    """A JFR recording as aggregated execution-sample stacks (the `evoh-stacks` text format).

    `jfr print --events jdk.ExecutionSample` runs in the kernel sandbox on a private copy (the recording may
    be executor-written). Output: a `#` header, then one line per distinct stack, most frequent first:
    `<count>\\t<frame> line: <n> <- <caller frame> line: <n> <- ...` (top frame first).
    """
    import shutil
    import subprocess
    import tempfile

    from .java_tools import java_tool
    from .kernel_sandbox import KernelSandboxUnavailable, run_untrusted, tool_env

    try:
        jfr = str(java_tool("jfr"))
        java_home = Path(jfr).parent.parent
        with tempfile.TemporaryDirectory(prefix="evoh-prog-jfr-") as tmp:
            copy = Path(tmp) / "rec.jfr"
            shutil.copyfile(path, copy, follow_symlinks=False)
            res = run_untrusted([jfr, "print", "--events", "jdk.ExecutionSample", "--stack-depth", str(int(stack_depth)), str(copy)],
                                cwd=Path(tmp), writable=[], readonly=[Path(tmp), java_home],
                                env=tool_env(java_home / "bin", JAVA_HOME=str(java_home)), timeout_s=120, merge_stderr=False)
            text = res.output
    except (OSError, subprocess.SubprocessError, KernelSandboxUnavailable, RuntimeError) as exc:
        return f"# jfr unavailable: {type(exc).__name__}"
    stacks: Counter[tuple[str, ...]] = Counter()
    for block in text.split("jdk.ExecutionSample")[1:]:
        m = re.search(r"stackTrace = \[\s*\n(.*?)\n\s*\]", block, re.S)
        if not m:
            continue
        frames = tuple(ln.strip() for ln in m.group(1).splitlines() if ln.strip() and ln.strip() != "...")
        if frames:
            stacks[frames] += 1
    total = sum(stacks.values())
    lines = [f"# evoh-stacks: jdk.ExecutionSample, {total} samples, {len(stacks)} distinct stacks, top frame first"]
    for frames, n in sorted(stacks.items(), key=lambda kv: (-kv[1], kv[0]))[:max_stacks]:
        lines.append(f"{n}\t" + " <- ".join(frames))
    return "\n".join(lines) + "\n"


def load_program_artifacts(
    spec: "ProgramSpec",
    args: Mapping[str, Any],
    workspace_root: Path,
    *,
    saved_outputs: Sequence[str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Load every `path`-typed input of `spec` named in `args` into `{input: {"path", "text", "chars", ...}}`.

    A path names one file (no patterns) inside the workspace, or, when `saved_outputs` is given, one of
    this session's saved tool-output files. Symlinks (also in ancestors), sensitive paths and anything
    else are refused with `{"error": ...}`. JFR recordings (`.jfr`) are converted by `jfr_stack_text`;
    other files are read as UTF-8. Texts longer than `MAX_ARTIFACT_CHARS` keep their head and tail.
    """
    from .rlm_tool import _opencode_output_roots, _refusal

    contract = spec.contract
    if contract is None:
        return {}
    root = Path(workspace_root).resolve()
    output_roots = list(dict.fromkeys(p for r in _opencode_output_roots() for p in (r, r.resolve()))) if saved_outputs is not None else []
    allowed_saved = {str(Path(p).resolve()) for p in saved_outputs or ()}
    out: dict[str, dict[str, Any]] = {}
    for name in contract.path_inputs:
        raw = args.get(name)
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            continue
        value = str(raw).strip()
        if pyglob.has_magic(value):
            out[name] = {"path": value, "error": "a single file path is required, not a pattern"}
            continue
        base = Path(value).expanduser()
        p = Path(os.path.normpath(base if base.is_absolute() else root / base))
        refusal: str | None = None
        if p.is_symlink():
            refusal = "symlink refused"
        elif not p.is_file():
            refusal = "not a file"
        else:
            refusal = _refusal(p, [root, *output_roots])
            if refusal is None and not p.is_relative_to(root) and str(p.resolve()) not in allowed_saved:
                refusal = "saved tool output of another session"
        if refusal:
            out[name] = {"path": value, "error": refusal}
            continue
        try:
            text = jfr_stack_text(p) if p.suffix == ".jfr" else p.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            out[name] = {"path": value, "error": type(exc).__name__}
            continue
        truncated = len(text) > MAX_ARTIFACT_CHARS
        if truncated:
            half = MAX_ARTIFACT_CHARS // 2
            text = text[:half] + f"\n...[{len(text) - MAX_ARTIFACT_CHARS} chars omitted]...\n" + text[-half:]
        key = p.resolve().relative_to(root).as_posix() if p.resolve().is_relative_to(root) else str(p.resolve())
        out[name] = {"path": key, "text": text, "chars": len(text), "truncated": truncated,
                     "format": "evoh-stacks" if p.suffix == ".jfr" else "text"}
    return out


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
    params: str = ""  # masked parameter-list text (between the parentheses)
    end_line: int = 0  # last line of the declaration (the closing brace, or the `;`)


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
        end_off = close_idx
        if not tm:
            dm = re.match(r"\s*default\b[^;{}]*;", rest)
            if not dm:
                continue
            body = ""
            end_off = close_idx + dm.end()
        else:
            body = ""
            end_off = close_idx + tm.end()
            if tm.group(1) == "{":
                b_open = close_idx + 1 + tm.end() - 1
                b_close = _match_close(masked, b_open, "{", "}")
                body = masked[b_open:b_close + 1] if b_close > 0 else masked[b_open:]
                end_off = b_close if b_close > 0 else len(masked) - 1
        lead = len(prefix) - len(prefix.lstrip())
        start_off = seg_start + lead
        owner = next((o for o in reversed(owners) if o[0] < m.start() < o[1]), None)
        direct_member = bool(owner and masked.count("{", 0, m.start()) - masked.count("}", 0, m.start()) ==
                             masked.count("{", 0, owner[0]) - masked.count("}", 0, owner[0]) + 1)
        decls.append(JavaMethodDecl(name, masked.count("\n", 0, m.start()) + 1, masked.count("\n", 0, start_off) + 1, mods, body,
                                    owner[2] if owner and direct_member else "",
                                    bool(owner and direct_member and owner[3] == "interface" and "private" not in mods),
                                    masked[open_idx + 1:close_idx], masked.count("\n", 0, end_off) + 1))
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
    # A non-pointer claim the kernel verified (decode's extracted fields): with it an answer may pass without any
    # pointer, the pointer being a separate claim.
    fields_verified: bool = False
    # What the executor's view of an accepted answer is written from, by the kernel alone (`java_entry_point`: the
    # target, the index's total and files, and the declarations it verified; `_entry_point_view`).
    kernel_view: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Pointer summaries are ordered sets; details retain every individual claim/check."""
        object.__setattr__(self, "verified", tuple(dict.fromkeys(self.verified)))
        object.__setattr__(self, "invalid", tuple(dict.fromkeys(self.invalid)))

    @property
    def passed(self) -> bool:
        """Every claimed entry verified. Completeness is the separate `complete` claim; it never withholds a
        correct partial answer (a bounded program may shorten its output)."""
        return not self.invalid and (bool(self.verified) or self.fields_verified)

    def claims(self) -> dict[str, Any]:
        """Explicitly separate pointer existence from semantic correctness and completeness."""
        return {k: getattr(self, k) for k in ("pointers_valid", "relations_valid", "complete", "answer_verified")}


@dataclass(frozen=True)
class ProgramSubCallCheck(SubCallOracleCheck):
    """One sub-call checked against a deterministic ground-truth label (D-7 condition b, accuracy).

    `oracle_kind` is the check kind (`java_relation`, `build_failure_category`, ...). `model_answer` is the
    kernel's parse of the reply the broker returned; `input_digest`/`input_chars` describe the exact sub-call
    input. `linked` is true only when the check is tied to a dispatched, answered call whose input names the
    declared `item` (the per-kind rule in `SUBCALL_LINK_RULES`); an unlinked check is kept for transparency
    with its `link_reason`, and has `oracle_passed = None` so it never counts toward accuracy. `oracle_passed`
    is also None when the kernel has no label for the item.
    """

    program_name: str = ""
    sub_call: int | None = None  # the program's call index (0-based, program call order)
    item: str = ""
    ground_truth: str | None = None
    model_answer: str | None = None
    input_digest: str = ""
    input_chars: int | None = None
    locality: str = DEFAULT_LOCALITY
    linked: bool = False
    link_reason: str = ""
    # Semantic checks (Q1, 2026-12-18): correctness is not knowable at run time (`oracle_passed` None); the analysis
    # labels them later against reference fixes and composition maps. `rule_answer` is the rule-only baseline's answer
    # to the same question, `test_id` the failing test, `target` the method the question compares with. Like `item`
    # and `model_answer`, these live in private records only (the sidecar's program record), never in executor views.
    semantic: bool = False
    semantic_kind: str = ""  # "fault_site" | "same_change"
    rule_answer: str | None = None
    test_id: str = ""
    target: str = ""
    # Fault-site checks (Q1b): the rule-only answer of the pre-Q1b rule (the first production frame) and the listed
    # candidates in order (`{site, pointer, via}`), so the analysis can label a NONE answer.
    rule_answer_frame: str | None = None
    options: tuple[Mapping[str, Any], ...] = ()
    # The locality manipulation, per check (content-free, from the dispatched input): in `unbounded` mode, whether the
    # input holds everything the bounded input holds (`prompt_superset`), whether the build log had to be windowed to
    # fit (`prompt_log_windowed`) and whether every whole source the mode promises is in it (`prompt_sources_included`).
    # All False in `bounded` mode.
    prompt_superset: bool = False
    prompt_log_windowed: bool = False
    prompt_sources_included: bool = False


# How the kernel ties a check to the sub-call input it was asked in (the declared item must be NAMED in the dispatched
# input; a program cannot relabel a reply after the fact). The seeds' prompts follow these forms.
SUBCALL_LINK_RULES: Mapping[str, str] = {
    "java_relation": "the input contains `Candidate: <method>(` and `declared in <path>:<line>` (not followed by a digit) "
                     "for the entry's method and pointer",
    "locate_same_change": "as java_relation, and the input contains `Target method (being changed): <class>.<method>(` "
                          "followed on its line by `declared in <target pointer>` (not followed by a digit); semantic",
    "build_failure_category": "the item is a record of the log and the input contains `the failure <id>.`, where <id> is "
                              "`<class>#<method>` (test record) or `<path as printed>:[<line>,<col>]` (compiler record)",
    "build_fault_frame": "as build_failure_category (records before Q1)",
    "triage_fault_site": "as build_failure_category; semantic",
    "diagnostic_expected_actual": "the item is `message` and the input contains the first 200 characters of the "
                                  "whitespace-stripped `message` argument",
    "diagnostic_symbol": "as diagnostic_expected_actual",
    "diagnostic_exception": "as diagnostic_expected_actual",
    "diagnostic_fields": "as diagnostic_expected_actual (records before Q1)",
    "hotspot_declaration": "the item is a project method of the profile and the input contains `Hot frame: <item>` "
                           "followed by a newline",
}
# A refusal before the model saw the input: the bridge's own budget/deadline refusals (`budget_exceeded`) and the run's
# (the sidecar's session cap and sub-call envelope), whose errors name it so.
SUBCALL_REFUSED_MARK = "sub-call refused"


@dataclass(frozen=True)
class SubCallLink:
    """A program's sub-call, linked from its in-sandbox call record to what the broker dispatched."""

    call: int
    digest: str
    chars: int
    dispatched: bool  # the host broker saw this exact input and passed it to the model (not refused first)
    reply: str | None  # the reply the program received (None: refused, failed or not seen)
    seen: bool = False  # the host broker saw this exact input (dispatched or refused)
    refused: bool = False  # refused before the model saw it (budget, deadline, run cap or envelope)
    prompt: str | None = field(default=None, repr=False)  # the dispatched input; kernel side only, never recorded


@dataclass(frozen=True)
class OracleEvidence:
    """What the runtime observed, for kernel oracles: the loaded `path` inputs, every sub-call input in program
    order (`subcall_inputs`: `{call, digest, chars}` recorded inside the sandbox) matched to what the host
    broker saw (`host_calls`: `{digest, chars, response, error, outcome}`, outcome `answered`, `refused` or
    `failed`), and the dispatched input texts by digest (`prompts`: kernel side only, never written to rows,
    records or logs)."""

    program_name: str = ""
    locality: str = DEFAULT_LOCALITY
    artifacts: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    subcall_inputs: tuple[Mapping[str, Any], ...] = ()
    host_calls: tuple[Mapping[str, Any], ...] = ()
    prompts: Mapping[str, str] = field(default_factory=dict, repr=False)
    # The kernel-derived context the program received (None: the oracle derives its own): the `failing_tests`
    # context (`{}` when the contract does not declare it) and the Java sources of `context["files"]`.
    failing_tests: Mapping[str, Any] | None = field(default=None, repr=False)
    main_files: Mapping[str, str] | None = field(default=None, repr=False)

    def artifact_text(self, name: str) -> str | None:
        art = self.artifacts.get(name)
        text = art.get("text") if isinstance(art, Mapping) else None
        return text if isinstance(text, str) else None

    def links(self) -> dict[int, SubCallLink]:
        """Program call index -> link. The n-th program call with a digest pairs with the n-th host call
        with that digest (identical prompts are dispatched in program order)."""
        by_digest: dict[str, list[Mapping[str, Any]]] = {}
        for h in self.host_calls:
            by_digest.setdefault(str(h.get("digest")), []).append(h)
        used: Counter[str] = Counter()
        out: dict[int, SubCallLink] = {}
        for rec in self.subcall_inputs:
            try:
                call = int(rec["call"])
            except (KeyError, TypeError, ValueError):
                continue
            digest = str(rec.get("digest") or "")
            hosts = by_digest.get(digest) or []
            host = hosts[used[digest]] if used[digest] < len(hosts) else None
            used[digest] += 1
            chars = rec.get("chars")
            seen = host is not None and isinstance(chars, int) and host.get("chars") == chars
            refused = seen and host is not None and host.get("outcome") == "refused"
            reply = host.get("response") if seen and host is not None else None
            out[call] = SubCallLink(call, digest, chars if isinstance(chars, int) else 0, seen and not refused,
                                    reply if isinstance(reply, str) and not refused else None, seen=seen, refused=refused,
                                    prompt=self.prompts.get(digest) if seen else None)
        return out


def _program_calls(output: Mapping[str, Any]) -> list[tuple[int, str]]:
    """`(call index, item)` of every `lm_calls` entry of a program's output (malformed entries skipped)."""
    raw = output.get("lm_calls") or ()
    out: list[tuple[int, str]] = []
    if not isinstance(raw, (list, tuple)):
        return out
    for e in raw:
        if isinstance(e, Mapping) and isinstance(e.get("call"), int) and not isinstance(e.get("call"), bool):
            out.append((int(e["call"]), str(e.get("item") or "")))
    return out


def _check_row(program_hash: str, evidence: OracleEvidence, link: SubCallLink, kind: str, item: str,
               truth: str | None, answer: str, correct: bool | None, link_reason: str, **semantic: Any) -> ProgramSubCallCheck:
    """A check row; `link_reason` empty means linked (an unlinked check never counts: `oracle_passed` None). A semantic
    check (`semantic_kind=...`, with `rule_answer`, `test_id`, `target`) has no run-time label: `oracle_passed` None."""
    is_semantic = bool(semantic.get("semantic_kind"))
    return ProgramSubCallCheck(
        call_id=f"{program_hash}:{kind}:{link.call}", program_hash=program_hash, oracle_kind=kind,
        oracle_passed=None if truth is None or link_reason or is_semantic else correct, program_name=evidence.program_name,
        sub_call=link.call, item=item[:300], ground_truth=None if is_semantic else truth, model_answer=answer[:300],
        input_digest=link.digest, input_chars=link.chars, locality=evidence.locality, linked=not link_reason,
        link_reason=link_reason, semantic=is_semantic, **semantic,
    )


def _unnamed(link: SubCallLink, named: bool) -> str:
    """The link reason of an answered sub-call: empty when its dispatched input names the declared item."""
    if link.prompt is None:
        return "dispatched input unavailable"
    return "" if named else "item not named in the dispatched input"


def _prompt_flags(link: SubCallLink | None, locality: str, markers: Sequence[str], wholes: Sequence[str],
                  log_text: str | None = None) -> dict[str, bool]:
    """The per-check locality flags (`ProgramSubCallCheck.prompt_*`), read from the dispatched input: in `unbounded`
    mode, `prompt_superset` when every marker of the bounded input's sections is in it, `prompt_log_windowed` when a
    build log was given and is not in it whole, `prompt_sources_included` when every whole source of the mode is."""
    prompt = link.prompt if link is not None else None
    if locality != "unbounded" or prompt is None:
        return {"prompt_superset": False, "prompt_log_windowed": False, "prompt_sources_included": False}
    return {"prompt_superset": all(m in prompt for m in markers),
            "prompt_log_windowed": bool(log_text) and str(log_text) not in prompt,
            "prompt_sources_included": all(w in prompt for w in wholes)}


DECODE_HEAD_CHARS = 1500  # the message head of decode's bounded input (its program's HEAD_CHARS)


def _read_workspace_text(root: Path, rel: str, files: Mapping[str, str] | None = None) -> str | None:
    """A workspace file's text as the program received it: from `files` (the evidence's copy of `context["files"]`)
    when it holds the file, else read as `collect_java_sources` reads it (raw bytes, so line ends are kept; confined:
    no symlink, inside the root)."""
    if files is not None and isinstance(files.get(rel), str):
        return files[rel]
    p = Path(root) / rel
    try:
        real = p.resolve()
        if p.is_symlink() or not real.is_relative_to(Path(root).resolve()) or not real.is_file():
            return None
        return real.read_bytes()[:400_000].decode("utf-8", errors="replace")
    except OSError:
        return None


def _numbered_whole(rel: str, text: str) -> list[str]:
    """What a whole numbered source file in an input must show (its header and last numbered line)."""
    lines = text.splitlines()
    return [f"Source file {rel} (whole file):\n"] + ([f"{len(lines)}: {lines[-1]}"] if lines else [])


def _reply_field(reply: str, name: str) -> str | None:
    """The value of a `NAME: value` line of a sub-call reply (markdown emphasis and backticks tolerated)."""
    m = re.search(rf"(?im)^[\s*_`>-]*{re.escape(name)}[\s*_`]*:\s*(.*?)\s*$", reply)
    return m.group(1).strip().strip("`*_").strip() if m else None


def oracle_file_line(workspace_root: Path, args: Mapping[str, Any], output: Mapping[str, Any], program_hash: str,
                     *, evidence: OracleEvidence | None = None) -> OracleReport:
    raw = _output_pointers(output)
    ok, bad = verify_path_line_pointers(raw, workspace_root)
    return OracleReport("file_line", tuple(ok), tuple(bad), tuple({"pointer": p, "ok": p in ok} for p in raw),
                        pointers_valid=bool(ok) and not bad)


def _output_pointers(output: Mapping[str, Any]) -> list[str]:
    raw = output.get("pointers") or ()
    if not isinstance(raw, (list, tuple)):
        return ["<malformed pointers array>"]
    return [str(p) for p in raw]


def locate_target_args(args: Mapping[str, Any]) -> tuple[str, str, tuple[str, ...] | None]:
    """(class name, method name, erased simple parameter types or None) of a `locate_entry_points` call:
    `class_name` may carry the method as `Class#method`, and a method may carry its parameter types as
    `value(long)` (types with or without parameter names)."""
    cls = str(args.get("class_name") or "").strip()
    method = str(args.get("method_name") or "").strip()
    if "#" in cls:
        cls, _, rest = cls.partition("#")
        cls = cls.strip()
        method = method or rest.strip()
    params: tuple[str, ...] | None = None
    m = re.fullmatch(r"([A-Za-z_$][\w$]*)\s*\((.*)\)", method, re.S)
    if m:
        method = m.group(1)
        out: list[str] = []
        for part in _strip_generics(m.group(2)).split(","):
            toks = [t for t in re.sub(r"@[\w.$]+", " ", part).replace("...", "[] ").split() if t != "final"]
            if toks:
                out.append(_simple_type("".join(toks[:-1]) if len(toks) > 1 and not toks[-1].startswith("[") else "".join(toks)))
        params = tuple(out)
    return cls, method, params


def _declares_chain(file_name: str, text: str, chain: Sequence[str]) -> bool:
    """Whether a source file holds the type at the end of a nesting chain (`["Outer", "Inner"]` for `Outer$Inner`): it
    declares every type of the chain (a one-type chain may instead be the file's own name, `<Type>.java`)."""
    if len(chain) == 1 and file_name == f"{chain[0]}.java":
        return True
    return bool(chain) and all(_declares_type(text, part) for part in chain)


def _type_declarations(root: Path, class_name: str) -> tuple[list[tuple[str, JavaMethodDecl]], bool]:
    """Direct-member declarations of the named type, in (path, line) order, from an independent bounded index;
    with whether the sources were fully indexed. Only files that hold the whole nesting chain count: `Outer$Inner` is
    the `Inner` declared beside `Outer`, never another file's `Inner`. A one-type name (`Inner`, `p.Inner`) is the
    type's own file `<Type>.java` when there is one, else the one file that declares the type; several such files (the
    same-named nested types of a package) are ambiguous and match none, never merged."""
    files, report = collect_java_sources(root)
    simple = _simple_class(class_name)
    q = class_name.strip()
    chained: list[tuple[str, str]] = []  # files holding a nesting chain of two or more types
    own: list[tuple[str, str]] = []  # a one-type name: the file `<Type>.java`
    other: list[tuple[str, str]] = []  # a one-type name: another file declaring the type (a nested type, mostly)
    for rel, text in sorted(files.items()):
        if "." in q:
            package = re.search(r"\bpackage\s+([\w.]+)\s*;", _mask_java(text))
            if not package or not q.startswith(package.group(1) + "."):
                continue
            # `pkg.Type`, or `pkg.Outer.Inner` / `pkg.Outer$Inner` for a nested type: every part after the package.
            chain = re.split(r"[.$]", q[len(package.group(1)) + 1:])
        else:
            chain = q.split("$")
        name = rel.rsplit("/", 1)[-1]
        if not _declares_chain(name, text, chain):
            continue
        (chained if len(chain) > 1 else own if name == f"{chain[0]}.java" else other).append((rel, text))
    out: list[tuple[str, JavaMethodDecl]] = []
    for rel, text in sorted(chained + (own or (other if len(other) == 1 else []))):
        out.extend((rel, d) for d in sorted(java_method_declarations(text), key=lambda d: d.name_line) if d.owner == simple)
    indexed = bool(simple) and not any(report[k] for k in ("omitted_for_budget", "truncated_files", "unreadable_files", "omitted_for_safety"))
    return out, indexed


def _entry_point_index(root: Path, class_name: str, method: str) -> tuple[set[tuple[str, str, int, str]], bool]:
    """Independent bounded declaration index; incompletely indexed sources cannot certify completeness."""
    decls, indexed = _type_declarations(root, class_name)
    expected: set[tuple[str, str, int, str]] = set()
    same_by_file = Counter(rel for rel, d in decls if d.name == method)
    for rel, decl in decls:
        relation = kernel_relation(decl, method, same_by_file[rel])
        if relation != "unrelated":
            expected.add((rel, decl.name, decl.name_line, relation))
    return expected, indexed


def same_change_target(root: Path, class_name: str, method: str, params: tuple[str, ...] | None) -> str | None:
    """The pointer (`path:line` of the method name) of the declaration a same-change question compares with: among
    the named type's direct-member declarations of `method` in (path, line) order, the first whose erased parameter
    types match `params` (any, without `params`). None when there is none."""
    if not method:
        return None
    for rel, d in _type_declarations(root, class_name)[0]:
        if d.name == method and (params is None or _params_match(_decl_param_types(d.params), params)):
            return f"{rel}:{d.name_line}"
    return None


SAME_CHANGE_ANSWERS = ("yes", "no")


def same_change_answer(reply: str | None) -> str:
    """A sub-model's same-change answer: `yes`, `no`, `unparsed`, or `error` without an answer. Read from a
    `SAME_CHANGE:` line, else from the reply's first word."""
    if reply is None or reply.startswith("Error:"):
        return "error"
    v = _reply_field(reply, "SAME_CHANGE")
    word = re.match(r"^[^A-Za-z]*([A-Za-z]+)", v if v is not None else reply)
    w = word.group(1).lower() if word else ""
    return w if w in SAME_CHANGE_ANSWERS else "unparsed"


_RELATION_QUESTION = "OVERLOAD, DELEGATE, SIBLING or UNRELATED"


def oracle_java_entry_point(workspace_root: Path, args: Mapping[str, Any], output: Mapping[str, Any],
                            program_hash: str, *, evidence: OracleEvidence | None = None) -> OracleReport:
    """Every entry must be a real method declaration of the requested type, with the right relation.

    - The class and method come from `locate_target_args` (`Class#method`, `method(types)` accepted).
    - The file must resolve inside the workspace and be `<Class>.java` (or declare the class).
    - The pointer line must fall on the signature of a declaration of `entry["method"]` that is a direct
      member of the named type (kernel parser); members of nested or anonymous classes are refused.
    - `target`/`overload` entries must name the requested method; `delegate` entries must call it;
      `public_entry` entries must be public or protected. The claimed relation must equal the relation
      the kernel recomputes.
    - `complete` (reported, not required): the answer equals the kernel's index of the named type.
    - Counts (a non-abstaining answer that states them): a summary beginning `<shown>[ of <total>] entry point` must
      give the entries listed and the kernel's index of the named type's related entry points, and
      `omitted_entries` must be `total - shown` (`_entry_count_reasons`).
    - An optional `lm_relation` (a sub-call's classification) is checked against the kernel relation
      and recorded as a sub-call oracle check (D-7 condition b). With runtime `evidence` and the entry's
      `lm_call`, the answer is parsed from the reply the broker returned and the check is linked when that
      call's dispatched input names the entry (`SUBCALL_LINK_RULES["java_relation"]`); without a dispatched
      call behind it the program's `lm_relation` is recorded unlinked and never counts. A call whose input does
      not ask the relation question (`OVERLOAD, DELEGATE, SIBLING or UNRELATED`) gives no relation check.
    - Same change (Q1): `same_change_target.pointer` must be `same_change_target(...)`; an entry's
      `lm_same_change` needs that target, is not the target itself and, with runtime evidence, must be the answer of
      its `lm_call` (`same_change_answer`) to an input that names the entry. Each answered call whose input asks `SAME_CHANGE` gives a
      semantic `locate_same_change` row (no run-time label; private `model_answer`, `rule_answer` = `yes` for an
      overload else `no`, `target`), linked when the input also names the target
      (`SUBCALL_LINK_RULES["locate_same_change"]`).
    """
    root = Path(workspace_root).resolve()
    class_name, method, params = locate_target_args(args)
    simple = _simple_class(class_name)
    verified: list[str] = []
    invalid: list[str] = []
    details: list[dict[str, Any]] = []
    checks: list[SubCallOracleCheck] = []
    links = evidence.links() if evidence is not None else {}
    ev = evidence or OracleEvidence()
    cache: dict[str, tuple[str, list[JavaMethodDecl]] | None] = {}
    expected, indexed = _entry_point_index(root, class_name, method)
    found: set[tuple[str, str, int, str]] = set()
    entry_pointers: list[str] = []
    shown: dict[str, dict[str, Any]] = {}  # kernel pointer -> the kernel's fields of a verified entry, in answer order
    entries = output.get("entry_points") or ()
    if not isinstance(entries, (list, tuple)):
        invalid.append("malformed entry_points array")
        entries = ()
    claimed_target = output.get("same_change_target")
    target_ptr = same_change_target(root, class_name, method, params) if claimed_target is not None else None
    target_ok = isinstance(claimed_target, Mapping) and target_ptr is not None and claimed_target.get("pointer") == target_ptr
    if claimed_target is not None and not target_ok:
        invalid.append("same_change_target")
        details.append({"entry": "same_change_target", "ok": False,
                        "reason": f"same_change_target {claimed_target!r} is not the kernel's {target_ptr!r}"})
    for idx, entry in enumerate(entries):
        if not isinstance(entry, Mapping):
            invalid.append(f"entry[{idx}]")
            entry_pointers.append("")
            details.append({"entry": idx, "ok": False, "reason": "not an object"})
            continue
        ptr = str(entry.get("pointer") or f"{entry.get('file')}:{entry.get('line')}")
        entry_pointers.append(ptr)
        reason = ""
        declared: dict[str, Any] | None = None  # the kernel's own fields of the declaration the entry names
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
                if simple and not _declares_chain(fpath.name, text, class_name.strip().split(".")[-1].split("$")):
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
                                declared = {"file": rel, "line": hit.name_line, "class_name": hit.owner, "method": hit.name,
                                            "param_types": list(_decl_param_types(hit.params)),
                                            "modifiers": " ".join(hit.modifiers), "relation": rel_k,
                                            "pointer": f"{rel}:{hit.name_line}"}
                        lm_rel = entry.get("lm_relation")
                        lm_call = entry.get("lm_call")
                        link = links.get(lm_call) if isinstance(lm_call, int) and not isinstance(lm_call, bool) else None
                        prompt = (link.prompt or "") if link is not None and link.seen else ""
                        candidate_named = f"Candidate: {name}(" in prompt and re.search(
                            r"declared in " + re.escape(ptr) + r"(?!\d)", prompt) is not None
                        asked_relation = "lm_relation" in entry or _RELATION_QUESTION in prompt
                        if link is not None and link.seen:
                            # The broker's reply decides, not the program's report; no reply is no check.
                            word = re.search(r"\b(OVERLOAD|DELEGATE|SIBLING|UNRELATED)\b", link.reply.upper()) if link.reply else None
                            lm_rel = ("error" if link.reply is None or link.reply.startswith("Error:")
                                      else word.group(1).lower() if word else "unparsed")
                            link_reason = _unnamed(link, candidate_named)
                        else:
                            # The program's own report, with no dispatched input behind it: recorded, never counted.
                            link_reason = "no linked sub-call" if link is None else "sub-call not seen by the broker"
                        # "error": the sub-call returned no answer (e.g. refused by the budget): nothing to check.
                        same = "SAME_CHANGE" in prompt
                        wholes = [_read_workspace_text(root, rel, ev.main_files) or "\0"]
                        if same and target_ptr is not None and target_ptr.rpartition(":")[0] != rel:
                            wholes.append(_read_workspace_text(root, target_ptr.rpartition(":")[0], ev.main_files) or "\0")
                        flags = _prompt_flags(link if link is not None and link.seen else None, ev.locality,
                                              ["\nTarget:\n", "\n\nCandidate:\n"] if same else ["Candidate body:\n"], wholes)
                        if asked_relation and isinstance(lm_rel, str) and lm_rel and lm_rel.strip().lower() != "error":
                            answer = lm_rel.strip().lower()
                            checks.append(ProgramSubCallCheck(
                                call_id=f"{program_hash}:entry{idx}", program_hash=program_hash,
                                oracle_kind="java_relation", oracle_passed=None if link_reason else answer == rel_k,
                                program_name=ev.program_name, sub_call=link.call if link is not None else None,
                                item=f"{name}@{ptr}", ground_truth=rel_k, model_answer=answer,
                                input_digest=link.digest if link is not None and link.seen else "",
                                input_chars=link.chars if link is not None and link.seen else None, locality=ev.locality,
                                linked=not link_reason, link_reason=link_reason, **flags,
                            ))
                        if not reason and "lm_same_change" in entry:
                            reason = _same_change_claim_reason(entry, ptr, target_ok, target_ptr, link, evidence is not None,
                                                               candidate_named)
                        if link is not None and _answered(link) and "SAME_CHANGE" in prompt and target_ptr is not None:
                            target_named = re.search(rf"Target method \(being changed\): {re.escape(simple)}\.{re.escape(method)}\("
                                                     rf"[^\n]* declared in {re.escape(target_ptr)}(?!\d)", prompt) is not None
                            checks.append(_check_row(
                                program_hash, ev, link, "locate_same_change", f"{name}@{ptr}", None,
                                same_change_answer(link.reply), None, _unnamed(link, candidate_named and target_named),
                                semantic_kind="same_change", rule_answer="yes" if rel_k == "overload" else "no",
                                target=f"{simple}.{method}@{target_ptr}", **flags))
        ok = not reason
        (verified if ok else invalid).append(ptr)
        details.append({"entry": idx, "pointer": ptr, "ok": ok, **_reason_fields(reason)})
        if ok and declared is not None:
            shown.setdefault(declared["pointer"], declared)
    if not output.get("abstained"):
        for why in _entry_count_reasons(output, len(entries), len(expected)):
            invalid.append("entry_count")
            details.append({"entry": "entry_count", "ok": False, "reason": why})
    complete = indexed and found == expected and bool(expected) and not output.get("truncated", False)
    for rel, name, line, relation in sorted(expected - found)[:40]:
        details.append({"pointer": f"{rel}:{line}", "method": name, "relation": relation, "ok": False,
                        "reason": "missing declaration from answer"})
    raw_pointers = _output_pointers(output)
    good_pointers, bad_pointers = verify_path_line_pointers([*raw_pointers, *entry_pointers], root)
    invalid.extend(bad_pointers)
    valid = not invalid and bool(verified)
    target = class_name + (f".{method}" if method else "") + (f"({', '.join(params)})" if params is not None else "")
    kernel_view = {"target": target[:200], "total": len(expected), "files": sorted({k[0] for k in expected}),
                   "entries": list(shown.values())}
    return OracleReport("java_entry_point", tuple(verified), tuple(invalid), tuple(details), tuple(checks),
                        pointers_valid=bool(good_pointers) and not bad_pointers, relations_valid=valid, complete=complete,
                        answer_verified=valid and complete, kernel_view=kernel_view)


_ENTRY_COUNT_RE = re.compile(r"\s*(\d+)(?: of (\d+))? entry point")


def _entry_count_reasons(output: Mapping[str, Any], shown: int, total: int) -> list[str]:
    """Why the counts a `java_entry_point` answer states are not the kernel's ([] when they are, or when it states
    none): a summary that begins `<shown>[ of <total>] entry point` must give the number of entries listed and the
    kernel's own count of the named type's related entry points, and `omitted_entries`, when present, their
    difference. (The seed states both; an answer that states no count makes no claim to check.)"""
    why: list[str] = []
    m = _ENTRY_COUNT_RE.match(str(output.get("summary") or ""))
    if m is not None:
        if int(m.group(1)) != shown:
            why.append(f"the summary shows {m.group(1)} entry points, the answer lists {shown}")
        if m.group(2) is not None and int(m.group(2)) != total:
            why.append(f"the summary's total {m.group(2)} != kernel {total}")
    if "omitted_entries" in output:
        omitted = output["omitted_entries"]
        if omitted != total - shown or isinstance(omitted, bool):
            why.append(f"omitted_entries {omitted if isinstance(omitted, int) else str(omitted)[:20]!r} != kernel "
                       f"{total - shown}")
    return why


class _Why(str):
    """An oracle reason as the executor may see it (`executor_view().rejected`): fixed text and record keys, never a
    sub-model's answer. `detail` (the claimed and the replied answer) goes only to `oracle_details[*].detail`."""

    detail: str

    def __new__(cls, reason: str, detail: str = "") -> "_Why":
        obj = super().__new__(cls, reason)
        obj.detail = detail
        return obj


def _reason_fields(reason: str) -> dict[str, str]:
    """`{reason, detail?}` of an oracle detail row (`detail` private: never in `executor_view`)."""
    if not reason:
        return {}
    detail = getattr(reason, "detail", "")
    return {"reason": str(reason), **({"detail": detail} if detail else {})}


def _same_change_claim_reason(entry: Mapping[str, Any], ptr: str, target_ok: bool, target_ptr: str | None,
                              link: SubCallLink | None, with_evidence: bool, candidate_named: bool) -> str:
    """Why an entry's `lm_same_change` claim is invalid ("" when valid): it needs a verified same-change target, is
    never the target itself and, with runtime evidence, is the answer the reply of the entry's `lm_call` gives to a
    dispatched input that names the entry."""
    if not target_ok:
        return _Why("lm_same_change without a verified same_change_target")
    if ptr == target_ptr:
        return _Why("the same-change target is not its own candidate")
    claimed = entry.get("lm_same_change")
    if claimed not in (*SAME_CHANGE_ANSWERS, "unparsed", "error"):
        return _Why("lm_same_change is not yes, no, unparsed or error", f"claimed {str(claimed)[:40]!r}")
    if with_evidence:
        got = same_change_answer(link.reply) if link is not None and link.seen else None
        if got is None or claimed != got:
            return _Why("lm_same_change is not the sub-call's answer", f"claimed {claimed!r}, the reply gives {got!r}")
        if link is not None and link.prompt is not None and not candidate_named:
            return _Why("lm_same_change's sub-call does not name this entry")
    return ""


OracleFn = Callable[..., OracleReport]  # (workspace_root, args, output, program_hash, *, evidence=None)


# ---- build logs: `build_log_triage` ----------------------------------------------------------------

BUILD_FAILURE_CATEGORIES: tuple[str, ...] = ("COMPILE_ERROR", "ASSERTION_FAILURE", "EXCEPTION", "TIMEOUT", "OTHER")
_ASSERTION_TYPES = frozenset({"AssertionError", "AssertionFailedError", "ComparisonFailure", "AssertionErrorWithFacts",
                              "MultipleFailuresError", "ArrayComparisonFailure"})
_TIMEOUT_TYPES = frozenset({"TestTimedOutException", "TimeoutException"})
_QNAME = r"[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)+"
_LOG_PREFIX_RE = re.compile(r"^\[(?:ERROR|INFO|WARNING|WARN|DEBUG)\]")
_TEST_HEADER_RES = (
    re.compile(rf"^(?:\[ERROR\]\s+)?(?P<cls>{_QNAME})\.(?P<method>[A-Za-z_$][\w$]*)(?:\[[^\]]*\])?\s+--\s+Time elapsed\b.*?"
               r"<<<\s*(?P<marker>FAILURE|ERROR)!"),
    re.compile(rf"^(?:\[ERROR\]\s+)?(?P<method>[A-Za-z_$][\w$]*)(?:\[[^\]]*\])?\((?P<cls>{_QNAME})\)\s+Time elapsed\b.*?"
               r"<<<\s*(?P<marker>FAILURE|ERROR)!"),
)
_COMPILE_RES = (
    re.compile(r"^(?:\[ERROR\]\s+)?(?P<path>[^\s\[\]:][^\[\]:]*?\.java):\[(?P<line>\d+),(?P<col>\d+)\]\s*(?P<msg>.*)$"),
    re.compile(r"^(?P<path>[^\s\[\]:][^\[\]:]*?\.java):(?P<line>\d+):\s*error:\s*(?P<msg>.*)$"),
)
_COMPILE_DETAIL_RE = re.compile(r"^(?:\[ERROR\])?\s+(?P<key>symbol|location|required|found|reason)\s*:\s*(?P<val>.*)$")
_FRAME_RE = re.compile(r"^\s*at\s+(?P<target>[^\s(]+)\((?P<src>[^)]*)\)")
_EXCEPTION_RE = re.compile(rf"^(?:Caused by:\s*)?(?P<type>{_QNAME})(?::\s?(?P<msg>.*))?$")


@dataclass(frozen=True)
class LogFrame:
    cls: str
    method: str
    file: str | None
    line: int | None

    @property
    def label(self) -> str:
        """`Class.method` (the simple class name keeps `$Inner`)."""
        return f"{self.cls.rpartition('.')[2]}.{self.method}"


@dataclass(frozen=True)
class BuildFailureRecord:
    """One failure of a build log: a failing test (Surefire) or a compiler error (javac, Maven)."""

    key: str  # `test:<class>#<method>` | `compile:<path as printed>:<line>:<col>`
    kind: str  # "test" | "compile"
    first_line: int  # 1-based span in the log
    last_line: int
    test: str = ""
    marker: str = ""  # Surefire's FAILURE | ERROR
    exception: str = ""
    message: str = ""
    frames: tuple[LogFrame, ...] = ()
    path: str = ""
    line: int | None = None
    col: int | None = None


def _parse_log_frame(line: str) -> LogFrame | None:
    m = _FRAME_RE.match(line)
    if not m:
        return None
    target = m.group("target").rsplit("/", 1)[-1]  # drop module and class-loader prefixes (`java.base/`, `app//`)
    cls, dot, method = target.rpartition(".")
    if not dot or not cls or not method:
        return None
    sm = re.match(r"^\s*([\w$]+\.java)(?::(\d+))?\s*$", m.group("src"))
    return LogFrame(cls, method, sm.group(1) if sm else None, int(sm.group(2)) if sm and sm.group(2) else None)


def _test_header(line: str) -> re.Match[str] | None:
    return next((m for rx in _TEST_HEADER_RES if (m := rx.match(line))), None)


def parse_build_log(text: str) -> list[BuildFailureRecord]:
    """Kernel parser of Maven/Surefire/javac output (independent of any program's code).

    A test record starts at a Surefire result line (`<class>.<method> -- Time elapsed ... <<< FAILURE!` or
    `<method>(<class>)  Time elapsed ... <<< ERROR!`) and runs to the first blank line, Maven-prefixed line
    (`[ERROR]`, `[INFO]`, ...), next result line or `Tests run:` line. Its exception is the first line
    (`<type>: <message>`), its message the lines up to the first `at` frame, its frames every `at` line
    in printed order (including `Caused by` sections). A compiler record is a `<path>.java:[line,col] msg`
    (Maven) or `<path>.java:<line>: error: msg` (javac) line plus its `symbol:`/`location:` lines. Records
    are unique by key (the first occurrence is kept: Maven repeats compiler errors).
    """
    lines = str(text or "").splitlines()
    found: dict[str, BuildFailureRecord] = {}
    i = 0
    while i < len(lines):
        hm = _test_header(lines[i])
        if hm is not None:
            j, msg, frames = i + 1, [], []
            while j < len(lines):
                s = lines[j]
                if not s.strip() or _LOG_PREFIX_RE.match(s) or _test_header(s) is not None or s.lstrip().startswith("Tests run:"):
                    break
                fr = _parse_log_frame(s)
                if fr is not None:
                    frames.append(fr)
                elif not frames:
                    msg.append(s)
                j += 1
            em = _EXCEPTION_RE.match(msg[0].strip()) if msg else None
            message = "\n".join(([em.group("msg") or ""] if em else msg[:1]) + msg[1:]).strip()
            key = f"test:{hm.group('cls')}#{hm.group('method')}"
            found.setdefault(key, BuildFailureRecord(
                key, "test", i + 1, j, test=f"{hm.group('cls')}#{hm.group('method')}", marker=hm.group("marker"),
                exception=em.group("type") if em else "", message=message, frames=tuple(frames)))
            i = j
            continue
        cm = next((m for rx in _COMPILE_RES if (m := rx.match(lines[i]))), None)
        if cm is not None:
            j, details = i + 1, []
            while j < len(lines) and len(details) < 4 and (dm := _COMPILE_DETAIL_RE.match(lines[j])):
                details.append(f"{dm.group('key')}: {dm.group('val').strip()}")
                j += 1
            col = int(cm.groupdict().get("col") or 0)
            path = cm.group("path").strip()
            key = f"compile:{path}:{cm.group('line')}:{col}"
            found.setdefault(key, BuildFailureRecord(
                key, "compile", i + 1, j, message="\n".join([cm.group("msg").strip(), *details]), path=path,
                line=int(cm.group("line")), col=col))
            i = j
            continue
        i += 1
    return list(found.values())


def build_failure_category(rec: BuildFailureRecord) -> str:
    """Rule-based ground truth: compiler record; assertion types; timeouts; any other exception; else OTHER."""
    if rec.kind == "compile":
        return "COMPILE_ERROR"
    simple = re.split(r"[.$]", rec.exception)[-1] if rec.exception else ""
    if not simple:
        return "OTHER"
    if simple in _ASSERTION_TYPES:
        return "ASSERTION_FAILURE"
    return "TIMEOUT" if simple in _TIMEOUT_TYPES else "EXCEPTION"


def _frame_pointer(f: LogFrame, index: Mapping[str, int], packages: Mapping[str, list[tuple[str, str]]]) -> tuple[str, str] | None:
    """(pointer, role) of a frame whose class and line resolve to a workspace source line."""
    src = _frame_source(f.cls, f.file, packages)
    if src is None or f.line is None or not 1 <= f.line <= index.get(src[0], 0):
        return None
    return f"{src[0]}:{f.line}", src[1]


def _record_resolution(rec: BuildFailureRecord, index: Mapping[str, int],
                       packages: Mapping[str, list[tuple[str, str]]]) -> dict[str, Any]:
    """Kernel locations of a record: `location` (compiler), `fault` / `test` (the first production / test frame
    as `(Class.method, pointer)`), `trace` (every workspace pointer the record names)."""
    out: dict[str, Any] = {"location": None, "fault": None, "test": None, "trace": set()}
    if rec.kind == "compile":
        rel = _resolve_path_suffix(rec.path, index)
        if rel and rec.line is not None and 1 <= rec.line <= index.get(rel, 0):
            out["location"] = f"{rel}:{rec.line}"
            out["trace"].add(out["location"])
        return out
    for f in rec.frames:
        hit = _frame_pointer(f, index, packages)
        if hit is None:
            continue
        ptr, role = hit
        out["trace"].add(ptr)
        if role == "main" and out["fault"] is None:
            out["fault"] = (f.label, ptr)
        elif role == "test" and out["test"] is None:
            out["test"] = (f.label, ptr)
    return out


def _frame_answer(value: str | None) -> str:
    """A sub-model's FRAME answer as `Class.method`, `NONE`, or `unparsed`."""
    if value is None:
        return "unparsed"
    v = re.sub(r"^at\s+", "", value.strip().strip("`"), flags=re.I).split("(")[0].strip().rstrip(".")
    if v.upper() in ("NONE", "N/A", "NULL", "-"):
        return "NONE"
    parts = [p for p in v.rsplit("/", 1)[-1].split(".") if p]
    return ".".join(parts[-2:]) if len(parts) >= 2 and all(re.fullmatch(r"[\w$<>]+", p) for p in parts[-2:]) else "unparsed"


def _label_answer(value: str | None, labels: Sequence[str]) -> str:
    v = re.sub(r"[^A-Z_]", "", (value or "").upper().replace(" ", "_"))
    return v if v in labels else "unparsed"


def _answered(link: SubCallLink | None) -> bool:
    return link is not None and link.reply is not None and not link.reply.startswith("Error:")


MAX_LISTED_FRAMES = 8  # production frames listed per failure record: the options of the fault-site question
_NONE_ANSWERS = frozenset({"NONE", "N/A", "NULL", "-"})


def listed_production_frames(rec: BuildFailureRecord, index: Mapping[str, int],
                             packages: Mapping[str, list[tuple[str, str]]]) -> list[tuple[str, str]]:
    """The fault-site question's options for a test record: `(Class.method, pointer)` of its frames that resolve to a
    production source line, unique by `Class.method` (the first occurrence's pointer), in trace order (the exception's
    frames, then each `Caused by` section's), at most `MAX_LISTED_FRAMES`. The rule-only fault site is the first."""
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for f in rec.frames:
        hit = _frame_pointer(f, index, packages)
        if hit is None or hit[1] != "main" or f.label in seen:
            continue
        seen.add(f.label)
        out.append((f.label, hit[0]))
        if len(out) >= MAX_LISTED_FRAMES:
            break
    return out


def fault_site_answer(value: str | None, listed: Sequence[str]) -> str:
    """A sub-model's FAULT_SITE answer: a listed `Class.method`, `NONE`, `unlisted:<answer>` or `unparsed`. A list
    number (`2`, `2.`) names the listed frame with that number; a qualified name, a `(file:line)` suffix or any text
    after the first word is dropped, reducing the answer to `Class.method`."""
    if value is None:
        return "unparsed"
    v = re.sub(r"^at\s+", "", value.strip().strip("`*_").strip(), flags=re.I)
    num = re.fullmatch(r"(\d+)[.)]?", v)
    if num:
        n = int(num.group(1))
        return listed[n - 1] if 1 <= n <= len(listed) else f"unlisted:{v}"
    v = re.sub(r"^\d+[.)]\s*", "", v).split("(")[0].strip()
    v = (v.split() or [""])[0].rstrip(".")
    if v.upper() in _NONE_ANSWERS:
        return "NONE"
    parts = [p for p in v.rsplit("/", 1)[-1].split(".") if p]
    label = ".".join(parts[-2:]) if len(parts) >= 2 else v
    if not label:
        return "unparsed"
    return label if label in listed else f"unlisted:{label[:100]}"


def site_identity(label: str, pointer: str | None) -> str:
    """The method a fault-site candidate names, independent of how it was found: `<file>#<owner>.<method>`, with
    the owner the innermost named type (`Outer$Inner` -> `Inner`; an anonymous class `$7` or `$anon` -> "") and a
    lambda `lambda$m$0` reduced to its method `m`. A frame and a declaration of the same method share it."""
    cls, _, meth = str(label).rpartition(".")
    seg = cls.split("$")[-1]
    owner = "" if seg.isdigit() or seg == "anon" else seg
    lam = re.fullmatch(r"lambda\$([\w]+?)\$\d+", meth)
    return f"{str(pointer or '').rpartition(':')[0]}#{owner}.{lam.group(1) if lam else meth}"


def group_defects(sites: Sequence[tuple[str, str | None, str | None]]) -> list[dict[str, Any]]:
    """Failure records grouped into defects by fault site, deterministically. `sites` holds `(record key, Class.method
    or None, pointer)` in record order: records whose sites name the same method (`site_identity`) form one defect (its
    fault site is the first record's), and a record without a site (`NONE`, no answer, an unlisted candidate) is a
    defect of its own. Ids `D1`, `D2`, ... follow each defect's first record."""
    out: list[dict[str, Any]] = []
    by_site: dict[str, dict[str, Any]] = {}
    for key, frame, ptr in sites:
        named = bool(frame) and frame != "NONE"
        ident = site_identity(str(frame), ptr) if named else ""
        if named and ident in by_site:
            by_site[ident]["records"].append(key)
            continue
        d = {"id": f"D{len(out) + 1}", "records": [key],
             "fault_site": {"frame": frame if named else "NONE", "pointer": ptr if named else None}}
        if named:
            by_site[ident] = d
        out.append(d)
    return out


# ---- the `failing_tests` context source and the fault-site candidates (Q1b) ---------------------------------------

# What the kernel reads of the failing tests a build log names (`Context sources: java_main+failing_tests`), per test
# record: the statements at its test-source frames and its test method, from the run workspace's test roots only.
FAILING_TESTS_MAX_RECORDS = 16
FAILING_TEST_MAX_STATEMENTS = 4
FAILING_TEST_STATEMENT_LINES = 4
FAILING_TEST_STATEMENT_CHARS = 400
FAILING_TEST_METHOD_CHARS = 3_000
FAILING_TEST_NAMED_TYPES = 1_000
FAILING_TEST_FILE_BYTES = 400_000
FAULT_SITE_CANDIDATES = 8  # the fault-site question's options: at most this many, in rank order
FAULT_SITE_VIAS: tuple[str, ...] = ("frame", "line_call", "body_call", "hop")
_UPPER_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_CALL_NAME_RE = re.compile(r"(?<![\w$])([A-Za-z_$][\w$]*)\s*\(")


def named_types(masked: str) -> list[str]:
    """Type-like names of masked Java text: its identifiers (`$` separates them) that start with an upper-case letter."""
    return sorted({t for t in _UPPER_IDENT_RE.findall(masked) if t[0].isupper()})


def call_names(code: str) -> list[str]:
    """Names called in Java code, in order of first occurrence (comments and literals masked; keywords, constructor
    calls `new X(` and annotations `@X(` skipped). A name is not resolved here: `x.add(` and `add(` both give `add`."""
    masked = _mask_java(code)
    out: list[str] = []
    for m in _CALL_NAME_RE.finditer(masked):
        name = m.group(1)
        if name in _JAVA_KEYWORDS or name in out:
            continue
        before = masked[max(0, m.start() - 24):m.start()]
        if re.search(r"(?:^|[^\w$])new\s*$", before) or before.endswith("@"):
            continue
        out.append(name)
    return out


def _test_role_source(cls: str, file_name: str | None, packages: Mapping[str, list[tuple[str, str]]]) -> str | None:
    src = _frame_source(cls, file_name, packages)
    return src[0] if src is not None and src[1] == "test" else None


def triage_group(rec: BuildFailureRecord) -> str:
    """The group a failure record is served by in turn: its test class (a test record), its file (a compiler record)."""
    return f"test:{rec.test.partition('#')[0]}" if rec.kind == "test" else f"compile:{rec.path}"


def triage_round_robin(records: Sequence[BuildFailureRecord]) -> list[BuildFailureRecord]:
    """The records in the order triage lists and asks them: round robin across groups (`triage_group`, in order of
    first appearance), each group's records in log order; so a group whose failures come late in a long log (a later
    test class, another constituent of a composite) is served before an earlier group gets its next record."""
    groups: dict[str, list[BuildFailureRecord]] = {}
    for r in records:
        groups.setdefault(triage_group(r), []).append(r)
    lists = list(groups.values())
    out: list[BuildFailureRecord] = []
    for i in range(max((len(g) for g in lists), default=0)):
        out.extend(g[i] for g in lists if i < len(g))
    return out


def program_log_text(args: Mapping[str, Any], artifacts: Mapping[str, Mapping[str, Any]]) -> str:
    """The build-log input of a program call: the kernel-loaded `log_path` artifact, else `args["log_text"]`."""
    art = artifacts.get("log_path") if isinstance(artifacts, Mapping) else None
    text = art.get("text") if isinstance(art, Mapping) else None
    if isinstance(text, str):
        return text
    return args.get("log_text") if isinstance(args.get("log_text"), str) else ""


def failing_tests_context(log_text: str, workspace_root: Path, *, index: Mapping[str, int] | None = None,
                          locality: str = DEFAULT_LOCALITY) -> dict[str, dict[str, Any]]:
    """The `failing_tests` context: per test record of the log (`parse_build_log`, at most
    `FAILING_TESTS_MAX_RECORDS`, taken in `triage_round_robin` order so that every test class is served before any
    gets a second record), the failing test's code, read by the kernel from the run workspace's test sources.

    A record's test file is the source of its test class (package path and file name under a `src/test/java` root
    of the workspace index, `java_source_index`), else of its first frame in test code; nothing else is read. A
    class that resolves to no test source (a production class, a missing file, a path outside the test roots, a
    symlink) is ignored. Per record: `test_file`; `statements`, the source at each test-source frame of the record
    (`{file, line, text}`: the frame line and its continuation lines up to the statement's end, at most
    `FAILING_TEST_STATEMENT_LINES` lines and `FAILING_TEST_STATEMENT_CHARS` characters; at most
    `FAILING_TEST_MAX_STATEMENTS`); `method`, the failing test method (`{start_line, text, truncated}`, at most
    `FAILING_TEST_METHOD_CHARS`) or null; `named_types`, the type-like names of the test file (`named_types`); and in
    `unbounded` locality `file_text`, the whole test file (at most `UNBOUNDED_MAX_INPUT_CHARS`)."""
    root = Path(workspace_root).resolve()
    index = java_source_index(root) if index is None else index
    packages = _java_package_paths(index)
    cache: dict[str, tuple[str, str] | None] = {}

    def read(rel: str) -> tuple[str, str] | None:
        if rel not in cache:
            cache[rel] = None
            p = root / rel
            if "/src/test/java/" in f"/{rel}" and rel in index and not p.is_symlink():
                try:
                    real = p.resolve()
                    if real.is_relative_to(root) and real.is_file():
                        text = real.read_bytes()[:FAILING_TEST_FILE_BYTES].decode("utf-8", errors="replace")
                        cache[rel] = (text, _mask_java(text))
                except OSError:
                    cache[rel] = None
        return cache[rel]

    out: dict[str, dict[str, Any]] = {}
    for rec in triage_round_robin(parse_build_log(log_text or "")):
        if rec.kind != "test" or rec.key in out:
            continue
        if len(out) >= FAILING_TESTS_MAX_RECORDS:
            break
        cls, _, meth = rec.test.partition("#")
        meth = re.split(r"[\[(]", meth, maxsplit=1)[0]
        test_file = _test_role_source(cls, None, packages)
        statements: list[dict[str, Any]] = []
        seen: set[tuple[str, int]] = set()
        for f in rec.frames:
            rel = _test_role_source(f.cls, f.file, packages)
            got = read(rel) if rel is not None else None
            if got is None or f.line is None or (rel, f.line) in seen:
                continue
            lines, mlines = got[0].splitlines(), got[1].splitlines()
            if not 1 <= f.line <= len(lines):
                continue
            seen.add((rel, f.line))
            test_file = test_file or rel
            if len(statements) < FAILING_TEST_MAX_STATEMENTS:
                part: list[str] = []
                for i in range(f.line - 1, min(len(lines), f.line - 1 + FAILING_TEST_STATEMENT_LINES)):
                    part.append(lines[i])
                    if re.search(r"[;{}]", mlines[i]):
                        break
                statements.append({"file": rel, "line": f.line, "text": "\n".join(part)[:FAILING_TEST_STATEMENT_CHARS]})
        got = read(test_file) if test_file is not None else None
        if got is None:
            continue
        text, masked = got
        owner = cls.rpartition(".")[2].split("$")[-1]
        decl = next((d for d in java_method_declarations(text) if d.name == meth and d.owner == owner), None)
        method = None
        if decl is not None:
            body = "\n".join(text.splitlines()[decl.start_line - 1:decl.end_line])
            method = {"start_line": decl.start_line, "text": body[:FAILING_TEST_METHOD_CHARS],
                      "truncated": len(body) > FAILING_TEST_METHOD_CHARS}
        entry: dict[str, Any] = {"test_file": test_file, "statements": statements, "method": method,
                                 "named_types": named_types(masked)[:FAILING_TEST_NAMED_TYPES]}
        if locality == "unbounded":
            entry["file_text"] = text[:UNBOUNDED_MAX_INPUT_CHARS]
        out[rec.key] = entry
    return out


@dataclass(frozen=True)
class MainDeclarationIndex:
    """Production (`src/main/java`) method declarations by name, for the fault-site candidates: identities
    `(file, owner, name)` (overloads collapsed), each with its first overload's declaration line, its bodies (masked,
    in line order) and its file's type-like names."""

    by_name: Mapping[str, tuple[tuple[str, str, str], ...]]
    line: Mapping[tuple[str, str, str], int]
    bodies: Mapping[tuple[str, str, str], tuple[str, ...]]
    file_types: Mapping[str, frozenset[str]]

    @staticmethod
    def build(files: Mapping[str, str]) -> "MainDeclarationIndex":
        by_name: dict[str, list[tuple[str, str, str]]] = {}
        line: dict[tuple[str, str, str], int] = {}
        bodies: dict[tuple[str, str, str], list[str]] = {}
        file_types: dict[str, frozenset[str]] = {}
        for rel in sorted(files):
            if "/src/main/java/" not in f"/{rel}":
                continue
            file_types[rel] = frozenset(named_types(_mask_java(files[rel])))
            for d in sorted(java_method_declarations(files[rel]), key=lambda d: d.name_line):
                ident = (rel, d.owner, d.name)
                if ident not in line:
                    line[ident] = d.name_line
                    by_name.setdefault(d.name, []).append(ident)
                bodies.setdefault(ident, []).append(d.body)
        return MainDeclarationIndex({k: tuple(sorted(v)) for k, v in by_name.items()}, line,
                                    {k: tuple(v) for k, v in bodies.items()}, file_types)

    @staticmethod
    def label(ident: tuple[str, str, str]) -> str:
        rel, owner, name = ident
        return f"{owner}.{name}" if owner else f"{rel.rsplit('/', 1)[-1].removesuffix('.java')}$anon.{name}"


def _named_in(ident: tuple[str, str, str], names: frozenset[str] | set[str]) -> bool:
    return ident[1] in names or ident[0].rsplit("/", 1)[-1].removesuffix(".java") in names


def fault_site_candidates(rec: BuildFailureRecord, index: Mapping[str, int], packages: Mapping[str, list[tuple[str, str]]],
                          main: MainDeclarationIndex, test: Mapping[str, Any] | None,
                          cap: int = FAULT_SITE_CANDIDATES) -> list[dict[str, str]]:
    """The fault-site question's options for a test record, in rank order, unique by method (`site_identity`), at
    most `cap`: `{site, pointer, via}`.

    1. `frame`: its production stack frames (`listed_production_frames`; pointer = the frame line);
    2. `line_call`: production methods called in its failing statements (the `failing_tests` context's
       `statements`), in call order;
    3. `body_call`: production methods called in its failing test method (`method`), in call order;
    4. `hop`: production methods called in the bodies of the methods of 2 and 3 (in their order).
    A called name resolves to every production declaration with that name (`MainDeclarationIndex`, overloads
    collapsed; pointer = the first overload's declaration line), kept only when its class is named in the test file
    (2, 3: `named_types`) or in the calling method's file (4); a name's declarations are taken in path order. The rule
    fault site is the first option."""
    out: list[dict[str, str]] = []
    seen: set[str] = set()

    def add(site: str, pointer: str, via: str) -> None:
        ident = site_identity(site, pointer)
        if ident not in seen and len(out) < cap:
            seen.add(ident)
            out.append({"site": site, "pointer": pointer, "via": via})

    for label, ptr in listed_production_frames(rec, index, packages):
        add(label, ptr, "frame")
    ctx = test if isinstance(test, Mapping) else {}
    names = frozenset(str(t) for t in ctx.get("named_types") or ())
    method = ctx.get("method") if isinstance(ctx.get("method"), Mapping) else {}
    called: list[tuple[str, str, str]] = []
    for via, fragments in (("line_call", [str(s.get("text") or "") for s in ctx.get("statements") or () if isinstance(s, Mapping)]),
                           ("body_call", [str(method.get("text") or "")])):
        for name in call_names("\n".join(fragments)):
            for ident in main.by_name.get(name, ()):
                if _named_in(ident, names):
                    add(main.label(ident), f"{ident[0]}:{main.line[ident]}", via)
                    if ident not in called:
                        called.append(ident)
    for caller in called:
        if len(out) >= cap:
            break
        local = main.file_types.get(caller[0], frozenset())
        for body in main.bodies.get(caller, ()):
            for name in call_names(body):
                for ident in main.by_name.get(name, ()):
                    if _named_in(ident, local):
                        add(main.label(ident), f"{ident[0]}:{main.line[ident]}", "hop")
    return out


def _first_by_site(cands: Sequence[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    out: dict[str, Mapping[str, Any]] = {}
    for c in cands:
        out.setdefault(str(c.get("site")), c)
    return out


def _lm_site_reason(lm: Any, cands: Sequence[Mapping[str, Any]], links: Mapping[int, SubCallLink] | None,
                    ident: str = "") -> str:
    """Why a record's claimed `lm_fault_site` is invalid ("" when valid). It names a listed candidate (with that
    candidate's pointer and, when stated, its `via`), `NONE` (no pointer) or is an abstention; with runtime evidence it
    must be what the linked sub-call's reply says (`fault_site_answer`: an unlisted or unparsed answer, or no answer, is
    an abstention for the record), and that sub-call's input must name the record (`the failure <ident>.`)."""
    if lm is None:
        return ""
    if not isinstance(lm, Mapping):
        return _Why("lm_fault_site is not an object")
    first = _first_by_site(cands)
    frame = lm.get("frame")
    if frame is not None:
        if frame != "NONE" and frame not in first:
            return _Why("lm_fault_site names no listed candidate", f"named {str(frame)[:80]!r}")
        if lm.get("pointer") != (None if frame == "NONE" else first[frame].get("pointer")):
            return _Why("lm_fault_site pointer is not the listed candidate's", f"pointer {lm.get('pointer')!r} for {frame!r}")
        if frame != "NONE" and "via" in lm and lm.get("via") != first[frame].get("via"):
            return _Why("lm_fault_site via is not the listed candidate's", f"via {lm.get('via')!r} for {frame!r}")
    elif not lm.get("abstained"):
        return _Why("lm_fault_site has neither a frame nor an abstention")
    if links is None:
        return ""
    call = lm.get("lm_call")
    link = links.get(call) if isinstance(call, int) and not isinstance(call, bool) else None
    got = (fault_site_answer(_reply_field(link.reply, "FAULT_SITE"), [str(c.get("site")) for c in cands])
           if link is not None and _answered(link) else None)
    claimed = frame if frame is not None else "(abstained)"
    expected = got if got is not None and (got == "NONE" or got in first) else "(abstained)"
    if claimed != expected:
        return _Why("lm_fault_site is not the sub-call's answer", f"claimed {claimed!r}, the reply gives {expected!r}")
    if link is not None and link.prompt is not None and f"the failure {ident}." not in link.prompt:
        return _Why("lm_fault_site's sub-call is not about this failure")
    return ""


def _triage_selection_reasons(output: Mapping[str, Any], records: Mapping[str, BuildFailureRecord],
                              options: Mapping[str, Sequence[Mapping[str, Any]]], listed: Sequence[str]) -> list[str]:
    """Why a triage answer's record selection, sub-call order or counts are not the kernel's ([] when they are)."""
    order = triage_round_robin(list(records.values()))
    why: list[str] = []
    chosen = [r.key for r in order[:len(listed)]]
    if set(listed) != set(chosen) or len(set(listed)) != len(listed):
        why.append("the listed records are not the first ones in round-robin order across test classes")
    items = [item for _call, item in _program_calls(output)]
    askable = [r.key for r in order if r.kind == "test" and options.get(r.key)]  # asked before any record was dropped
    if items != askable[:len(items)]:
        why.append("the sub-calls do not follow the round-robin order across test classes")
    cls = {k: records[k].test.partition("#")[0] for k in records if records[k].kind == "test"}
    want = {"records_total": len(records), "records_asked": len(set(items)),
            "omitted_failures": len(records) - len(listed), "test_classes_total": len(set(cls.values())),
            "test_classes_asked": len({cls[k] for k in items if k in cls})}
    for name, value in want.items():
        got = output.get(name, 0 if name == "omitted_failures" else None)
        if got != value:
            why.append(f"{name} {got!r} != kernel {value!r}")
    return why


def _triage_prompt_flags(link: SubCallLink | None, ev: OracleEvidence, rec: BuildFailureRecord | None,
                         cands: Sequence[Mapping[str, Any]], ctx: Mapping[str, Any] | None,
                         files: Mapping[str, str], log_text: str) -> dict[str, bool]:
    if rec is None or rec.kind != "test":
        return _prompt_flags(link, ev.locality, (), (), log_text)
    ctx = ctx if isinstance(ctx, Mapping) else {}
    markers = [f"Failure record:\nFailing test: {rec.test} "]
    if ctx.get("statements"):
        markers.append("Failing test statements:\n")
    if ctx.get("method"):
        markers.append("Failing test method (")
    if cands:
        markers.append("Candidate code:\n1. ")
    wholes = [str(ctx["file_text"])] if ctx.get("file_text") else []
    wholes += [str(files.get(rel, "")) for rel in dict.fromkeys(str(c["pointer"]).rpartition(":")[0] for c in cands)]
    return _prompt_flags(link, ev.locality, markers, wholes, log_text)


def oracle_build_log_triage(workspace_root: Path, args: Mapping[str, Any], output: Mapping[str, Any], program_hash: str,
                            *, evidence: OracleEvidence | None = None) -> OracleReport:
    """Re-parse the log (`parse_build_log`) and check every claim and pointer of a triage answer.

    - Each listed failure's `key` must be a record of the log, its `category` the rule-based category, its
      `test_frame` / `location` pointers exactly the kernel's (the first frame in test code, the compiler
      location), or absent when the kernel has none.
    - Each test record's `candidates` must be the kernel's fault-site options (`fault_site_candidates`, from the
      kernel's own `failing_tests` context and production declaration index), its `listed_frames` the labels of
      its production frames, its `rule_fault_site` the first candidate (else `NONE`) and its
      `rule_fault_site_frame` the first production frame (the pre-Q1b rule, else `NONE`); its `lm_fault_site` must
      be a listed candidate, `NONE` or an abstention that, with runtime evidence, matches the linked sub-call's reply
      (`_lm_site_reason`). The true fault site is not knowable at run time.
      Its `candidates` may be shortened to fit the output bound: they must then be the first ones, with
      `candidates_omitted` counting the rest.
    - `defects` and `rule_defects`, when present, must be `group_defects` of the per-record sub-model and rule fault
      sites (the decomposition is computed deterministically from the per-record answers).
    - With `records_total` (the selection contract): the listed records must be the first ones in
      `triage_round_robin` order (as many as listed), the sub-calls (`lm_calls` items, in call order) the first test
      records of that selection with candidates in the same order, and `records_total`, `records_asked`,
      `omitted_failures`, `test_classes_total` and `test_classes_asked` the kernel's counts.
    - Every output pointer must be a real workspace line AND a location the log names or a listed candidate's
      declaration line.
    - `complete`: every record of the log is listed.
    - Sub-calls (`lm_calls`, item = a record key): `build_failure_category` against the rule-based category (a
      micro check), and for test records the semantic `triage_fault_site` (no run-time label; private
      `model_answer`, `rule_answer` (the first candidate), `rule_answer_frame` (the first production frame), `options`
      (the candidates, in order) and `test_id` for the analysis), parsed from the reply the broker returned. Every
      row carries the locality flags (`_prompt_flags`: the bounded sections are the failure head, its failing
      statements and test method when it has them, and the candidate code; the whole sources are the log, the test
      file and each candidate's file).
    Reasons that concern a sub-model's answer are fixed texts (`_Why`); the answers go to `detail` only.
    The log is the kernel-loaded `log_path` input, else `args["log_text"]`; the failing tests' code is the context the
    runtime gave the program (`evidence.failing_tests`), else the kernel's own `failing_tests_context`.
    """
    root = Path(workspace_root).resolve()
    ev = evidence or OracleEvidence()
    text = ev.artifact_text("log_path")
    if text is None:
        text = args.get("log_text") if isinstance(args.get("log_text"), str) else ""
    index = java_source_index(root)
    packages = _java_package_paths(index)
    records = {r.key: r for r in parse_build_log(text)}
    resolved = {k: _record_resolution(r, index, packages) for k, r in records.items()}
    frames_of = {k: listed_production_frames(r, index, packages) for k, r in records.items() if r.kind == "test"}
    tests_ctx = ev.failing_tests if ev.failing_tests is not None else failing_tests_context(text, root, index=index,
                                                                                            locality=ev.locality)
    src_files = ev.main_files if ev.main_files is not None else collect_java_sources(root)[0]
    main = MainDeclarationIndex.build(src_files)
    options = {k: fault_site_candidates(records[k], index, packages, main, tests_ctx.get(k)) for k in frames_of}
    trace: set[str] = set().union(*(r["trace"] for r in resolved.values())) if resolved else set()
    trace |= {c["pointer"] for cands in options.values() for c in cands}
    links = ev.links()
    verified: list[str] = []
    invalid: list[str] = []
    details: list[dict[str, Any]] = []
    claims_ok = True
    listed: set[str] = set()
    lm_sites: list[tuple[str, str | None, str | None]] = []
    rule_sites: list[tuple[str, str | None, str | None]] = []
    failures = output.get("failures") or ()
    if not isinstance(failures, (list, tuple)):
        invalid.append("malformed failures array")
        failures, claims_ok = (), False
    for idx, f in enumerate(failures):
        if not isinstance(f, Mapping):
            invalid.append(f"failure[{idx}]")
            details.append({"entry": idx, "ok": False, "reason": "not an object"})
            claims_ok = False
            continue
        key = str(f.get("key") or "")
        rec = records.get(key)
        reason = ""
        if rec is None:
            reason = "no such failure record in the log"
        else:
            listed.add(key)
            res = resolved[key]
            cat = build_failure_category(rec)
            if f.get("category") != cat:
                reason = f"category {f.get('category')!r} != kernel {cat!r}"
            fields = (("fault_frame", res["fault"]), ("test_frame", res["test"])) if "fault_frame" in f else (("test_frame", res["test"]),)
            for fld, want in fields:
                got = f.get(fld)
                got_ptr = got.get("pointer") if isinstance(got, Mapping) else None
                if not reason and (got_ptr or None) != (want[1] if want else None):
                    reason = f"{fld} {got_ptr!r} != kernel {want[1] if want else None!r}"
            if not reason and (f.get("location") or None) != res["location"]:
                reason = f"location {f.get('location')!r} != kernel {res['location']!r}"
            if rec.kind == "test":
                cands = options[key]
                first = _first_by_site(cands)
                frames = frames_of[key]
                rule = ({"frame": cands[0]["site"], "pointer": cands[0]["pointer"], "via": cands[0]["via"]} if cands
                        else {"frame": "NONE", "pointer": None})
                rule_frame = {"frame": frames[0][0], "pointer": frames[0][1]} if frames else {"frame": "NONE", "pointer": None}
                for fld, want in (("rule_fault_site", rule), ("rule_fault_site_frame", rule_frame),
                                  ("listed_frames", [label for label, _ in frames])):
                    if not reason and fld in f and f.get(fld) != want:
                        reason = f"{fld} are not the kernel's" if fld == "listed_frames" else (
                            f"{fld} {f.get(fld)!r} != kernel {want!r}")
                if not reason and "candidates" in f:
                    shown = f.get("candidates")
                    omitted = f.get("candidates_omitted", 0)
                    if (not isinstance(shown, list) or shown != cands[:len(shown)] or not isinstance(omitted, int)
                            or len(shown) + omitted != len(cands)):
                        reason = "candidates are not the kernel's"
                lm = f.get("lm_fault_site")
                if not reason:
                    reason = _lm_site_reason(lm, cands, links if evidence is not None else None, rec.test)
                lm_frame = lm.get("frame") if isinstance(lm, Mapping) else None
                rule_sites.append((key, rule["frame"], rule["pointer"]))
                lm_sites.append((key, lm_frame if lm_frame in first else None,
                                 first[lm_frame].get("pointer") if lm_frame in first else None))
        if reason:
            invalid.append(key or f"failure[{idx}]")
            claims_ok = False
        details.append({"entry": idx, "pointer": key, "ok": not reason, **_reason_fields(reason)})
    if "records_total" in output:
        for why in _triage_selection_reasons(output, records, options, [k for k in listed]):
            invalid.append("selection")
            details.append({"entry": "selection", "ok": False, "reason": why})
            claims_ok = False
    for name, sites in (("defects", lm_sites), ("rule_defects", rule_sites)):
        if name in output and output.get(name) != group_defects(sites):
            invalid.append(name)
            details.append({"entry": name, "ok": False, "reason": f"{name} do not follow from the per-record fault sites"})
            claims_ok = False
    raw = _output_pointers(output)
    good, _bad = verify_path_line_pointers(raw, root)
    for p in raw:
        if p in good and p in trace:
            verified.append(p)
        else:
            invalid.append(p)
            details.append({"pointer": p, "ok": False,
                            "reason": "not a location this log names" if p in good else "not a workspace file:line"})
    checks: list[SubCallOracleCheck] = []
    for call, item in _program_calls(output):
        link = links.get(call)
        if not _answered(link):
            continue
        assert link is not None and link.reply is not None
        rec = records.get(item)
        truth = build_failure_category(rec) if rec is not None else None
        if rec is None:
            link_reason = "item is not a failure record of the log"
        else:
            ident = rec.test if rec.kind == "test" else f"{rec.path}:[{rec.line},{rec.col}]"
            link_reason = _unnamed(link, f"the failure {ident}." in (link.prompt or ""))
        answer = _label_answer(_reply_field(link.reply, "CATEGORY"), BUILD_FAILURE_CATEGORIES)
        flags = _triage_prompt_flags(link, ev, rec, options.get(item, []), tests_ctx.get(item), src_files, text)
        checks.append(_check_row(program_hash, ev, link, "build_failure_category", item, truth, answer, answer == truth, link_reason,
                                 **flags))
        if rec is not None and rec.kind == "test":
            cands = options[item]
            frames = frames_of[item]
            site = fault_site_answer(_reply_field(link.reply, "FAULT_SITE"), [c["site"] for c in cands])
            checks.append(_check_row(program_hash, ev, link, "triage_fault_site", item, None, site, None, link_reason,
                                     semantic_kind="fault_site", rule_answer=cands[0]["site"] if cands else "NONE",
                                     rule_answer_frame=frames[0][0] if frames else "NONE",
                                     options=tuple(dict(c) for c in cands), test_id=rec.test, **flags))
    complete = bool(records) and listed == set(records)
    valid = not invalid and bool(verified)
    return OracleReport("build_log_triage", tuple(verified), tuple(invalid), tuple(details), tuple(checks),
                        pointers_valid=bool(verified) and len(verified) == len(raw), relations_valid=claims_ok,
                        complete=complete, answer_verified=valid and complete)


# ---- one diagnostic: `diagnostic_fields` ------------------------------------------------------------


@dataclass(frozen=True)
class Diagnostic:
    """Kernel parse of one compiler or test diagnostic."""

    kind: str  # "compiler" | "assertion" | "exception" | "unknown"
    fields: Mapping[str, str]  # exception, message, expected, actual, symbol, symbol_kind, location
    path: str = ""
    line: int | None = None
    frames: tuple[LogFrame, ...] = ()


# Compiler lines; the path may be a placeholder such as `<hidden test>` (then it resolves to no workspace line).
_DIAG_COMPILE_RES = (
    re.compile(r"^(?:\[ERROR\]\s+)?(?P<path>[^\s\[\]:<][^\[\]:]*?\.java|<[^<>\n]+>):\[(?P<line>\d+),(?P<col>\d+)\]\s*(?P<msg>.*)$"),
    re.compile(r"^(?P<path>[^\s\[\]:][^\[\]:]*?\.java):(?P<line>\d+):\s*error:\s*(?P<msg>.*)$"),
)
# A stack frame anywhere in a line (executors often paste traces joined into one line).
_INLINE_FRAME_RE = re.compile(r"(?:^|\s)at\s+(?P<target>[^\s(]+)\((?P<src>[^)]*)\)")
# The exception type in exception position: at a line start, after a Surefire result marker, or after `Caused by:`;
# a qualified Java type name (lower-case package parts, an upper-case simple name), followed by `:`, ` at ` or the end.
_EXCEPTION_AT_RE = re.compile(r"(?:^|<<<\s*(?:FAILURE|ERROR)!\s*|Caused by:\s*)"
                              r"(?P<type>(?:[a-z_$][\w$]*\.)+[A-Z][\w$]*)(?=:|\s+at\s|\s*$)")
# Expected/actual formats, earliest in the message first (ties: this order). Each gives (expected, actual).
_EXPECTED_ACTUAL_RES = (
    re.compile(r"expected:<(?P<e>.*?)> but was:<(?P<a>.*?)>(?=\s*$)", re.S | re.M),  # JUnit 4
    re.compile(r"expected: <(?P<e>.*?)> but was: <(?P<a>.*?)>(?=\s*$)", re.S | re.M),  # JUnit 5 / opentest4j
    re.compile(r"expected(?: to contain)?\s*: (?P<e>.+?)\s+but was\s*: (?P<a>.*?)\s*$", re.M),  # Truth / AssertJ, one line
    re.compile(r"expected (?P<e>[\w$.]+) to be thrown, but (?P<a>nothing was thrown)"),  # JUnit assertThrows
)


def _expected_actual(text: str) -> tuple[str, str] | None:
    """The first expected/actual pair of the message (`_EXPECTED_ACTUAL_RES`, or a Truth `expected: X` line followed
    by a `but was: Y` line), by position in the message."""
    found: list[tuple[int, int, str, str]] = []
    for rank, rx in enumerate(_EXPECTED_ACTUAL_RES):
        m = rx.search(text)
        if m:
            found.append((m.start(), rank, m.group("e"), m.group("a")))
    e = re.search(r"(?im)^\s*expected(?: to contain)?\s*:\s?(.*?)\s*$", text)  # Truth / AssertJ: one line each
    a = re.search(r"(?im)^\s*but was\s*:\s?(.*?)\s*$", text[e.end():]) if e else None
    if e and a:
        found.append((e.start(), len(_EXPECTED_ACTUAL_RES), e.group(1), a.group(1)))
    if not found:
        return None
    _, _, exp, act = min(found)
    return exp, act


def _diag_frames(lines: Sequence[str]) -> tuple[LogFrame, ...]:
    out: list[LogFrame] = []
    for ln in lines:
        for m in _INLINE_FRAME_RE.finditer(ln):
            fr = _parse_log_frame("at " + m.group("target") + "(" + m.group("src") + ")")
            if fr is not None:
                out.append(fr)
    return tuple(out)


_RESULT_MARKER_RE = re.compile(r"<<<\s*(?:FAILURE|ERROR)!")


def _first_failure(lines: Sequence[str]) -> list[str]:
    """The lines of the message's first failure: a message holding several Surefire results (`<<< FAILURE!` /
    `<<< ERROR!` lines) is cut before the second one."""
    marks = [i for i, ln in enumerate(lines) if _RESULT_MARKER_RE.search(ln)]
    return list(lines[:marks[1]]) if len(marks) > 1 else list(lines)


def _without_frames(line: str) -> str:
    """A message line without its stack frames: `at a.b.C.m(F.java:1)` lines are dropped, and a line holding a
    flattened trace is cut before its first frame."""
    m = _INLINE_FRAME_RE.search(line)
    return line if m is None else line[:m.start()].rstrip()


def parse_diagnostic(message: str) -> Diagnostic:
    """Kernel parser of one diagnostic (independent of any program's code).

    Compiler: the first `<path>.java:[line,col] msg` / `<path>.java:<line>: error: msg` line (the path may be a
    `<placeholder>`); `symbol:` gives `symbol` (the name) and `symbol_kind`, `location:` gives `location`;
    `incompatible types: A cannot be converted to B` gives `actual` A and `expected` B. Otherwise the first type in
    exception position (`_EXCEPTION_AT_RE`) gives `exception`, and the first expected/actual pair
    (`_expected_actual`: JUnit 4 and 5, Truth and AssertJ on one or two lines, `assertThrows`) gives `expected` and
    `actual`. Frames are read anywhere in a line. A message with several Surefire results is read for its first
    failure only (`_first_failure`). The kind is `assertion` when expected/actual were found or the exception is an
    assertion type, `exception` with an exception, else `unknown`.
    """
    lines = _first_failure(str(message or "").splitlines())
    frames = _diag_frames(lines)
    for i, ln in enumerate(lines):
        cm = next((m for rx in _DIAG_COMPILE_RES if (m := rx.match(ln.strip()))), None)
        if cm is None:
            continue
        fields: dict[str, str] = {"message": cm.group("msg").strip()}
        for rest in lines[i + 1:i + 6]:
            dm = _COMPILE_DETAIL_RE.match(rest)
            if not dm:
                break
            key, val = dm.group("key"), dm.group("val").strip()
            if key == "symbol":
                sm = re.match(r"^(?:(class|interface|enum|record|method|variable|constructor|field|package)\s+)?([A-Za-z_$][\w$.]*)", val)
                if sm:
                    fields["symbol"], fields["symbol_kind"] = sm.group(2), sm.group(1) or ""
            elif key == "location":
                fields["location"] = val
        it = re.search(r"incompatible types:\s*(.+?)\s+cannot be converted to\s+(.+?)\s*$", fields["message"])
        if it:
            fields["actual"], fields["expected"] = it.group(1), it.group(2)
        return Diagnostic("compiler", fields, path=cm.group("path").strip(), line=int(cm.group("line")), frames=frames)
    em = next((m for ln in lines if (m := _EXCEPTION_AT_RE.search(ln.strip()))), None)
    fields = {"exception": em.group("type")} if em else {}
    ea = _expected_actual("\n".join(_without_frames(ln) for ln in lines))
    if ea:
        fields["expected"], fields["actual"] = ea
    simple = re.split(r"[.$]", fields.get("exception", ""))[-1]
    kind = "assertion" if ea or simple in _ASSERTION_TYPES else ("exception" if em else "unknown")
    return Diagnostic(kind, fields, frames=frames)


def diagnostic_labels(diag: Diagnostic) -> dict[str, str | None]:
    """The run-time ground truth of decode's sub-call questions; `None` means no label (the check is counted and
    excluded from accuracy). `exception`: the type in exception position, else `NONE`, for any recognized
    diagnostic. `expected_actual`: the extracted pair, or `NONE`/`NONE` for a compiler diagnostic without one
    (exception messages may state expectations in prose: no label). `symbol`: for a compiler diagnostic, the missing
    symbol's name, else `NONE`."""
    f = diag.fields
    if "expected" in f and "actual" in f:
        ea: str | None = json.dumps({"expected": f["expected"], "actual": f["actual"]})
    else:
        ea = json.dumps({"expected": "NONE", "actual": "NONE"}) if diag.kind == "compiler" else None
    return {"exception": f.get("exception", "NONE") if diag.kind != "unknown" else None, "expected_actual": ea,
            "symbol": f.get("symbol", "NONE") if diag.kind == "compiler" else None}


def _value_variants(value: str, *, diff_markers: bool = False) -> set[str]:
    """Accepted spellings of an extracted value: as printed, without one pair of enclosing quotes or angle
    brackets, and (JUnit 4 ComparisonFailure) without its `[...]` difference markers."""
    s = value.strip()
    out = {s}
    for a, b in (('"', '"'), ("'", "'"), ("<", ">")):
        if len(s) >= 2 and s[0] == a and s[-1] == b:
            out.add(s[1:-1].strip())
    if diff_markers:
        out |= {re.sub(r"\[([^\[\]]*)\]", r"\1", v) for v in list(out)}
    return out


def _diagnostic_location(diag: Diagnostic, index: Mapping[str, int],
                         packages: Mapping[str, list[tuple[str, str]]]) -> tuple[str | None, set[str]]:
    """The diagnostic's workspace location (the compiler location, else its first frame in a workspace
    source) and every workspace pointer it names."""
    trace: set[str] = set()
    loc: str | None = None
    if diag.path:
        rel = _resolve_path_suffix(diag.path, index)
        if rel and diag.line is not None and 1 <= diag.line <= index.get(rel, 0):
            loc = f"{rel}:{diag.line}"
            trace.add(loc)
    for f in diag.frames:
        hit = _frame_pointer(f, index, packages)
        if hit is not None:
            trace.add(hit[0])
            loc = loc or hit[0]
    return loc, trace


_DIAG_FIELD_CLAIMS = ("exception", "expected", "actual", "symbol")


def _simple_exception(value: str | None) -> str:
    """`NONE`, `unparsed` or the simple name of an exception type answer (`java.lang.X: msg` -> `X`)."""
    v = (value or "").strip().strip("`*_'\"").strip()
    if not v:
        return "unparsed"
    if v.upper() in _NONE_ANSWERS:
        return "NONE"
    m = re.match(r"^((?:[A-Za-z_$][\w$]*\.)*[A-Za-z_$][\w$]*)", v)
    return re.split(r"[.$]", m.group(1))[-1] if m else "unparsed"


def oracle_diagnostic_fields(workspace_root: Path, args: Mapping[str, Any], output: Mapping[str, Any], program_hash: str,
                             *, evidence: OracleEvidence | None = None) -> OracleReport:
    """Re-parse `args["message"]` (`parse_diagnostic`) and check a decode answer's two claims separately.

    - Fields: `kind` must equal the kernel's, and every field the answer states among `exception`, `expected`,
      `actual`, `symbol` (and, for a compiler diagnostic, its `message`) must equal the kernel's value exactly
      (unstated fields are not claims). The fields are verified (`fields_verified`) when all match and one is stated.
    - Pointer: `pointer` (or the earlier `location`) must be the workspace line the diagnostic names (the compiler
      location, else the first frame in a workspace source), and null exactly when the kernel resolves none;
      `pointer_resolved`, when stated, must say which. Every `pointers` entry must be a workspace line the diagnostic
      names. A null pointer is a claim, not an abstention: verified fields pass without any pointer.
    - Sub-calls (item `message`), one row per question for each answered call: `diagnostic_exception`,
      `diagnostic_expected_actual` and `diagnostic_symbol`, against `diagnostic_labels` (no label: the row has no
      ground truth and is excluded from accuracy).
    """
    root = Path(workspace_root).resolve()
    ev = evidence or OracleEvidence()
    message = args.get("message") if isinstance(args.get("message"), str) else ""
    diag = parse_diagnostic(message)
    index = java_source_index(root)
    loc, trace = _diagnostic_location(diag, index, _java_package_paths(index))
    verified: list[str] = []
    invalid: list[str] = []
    details: list[dict[str, Any]] = []
    field_reasons: list[str] = []
    pointer_reasons: list[str] = []
    if output.get("kind") is not None and output.get("kind") != diag.kind:
        field_reasons.append(f"kind {output.get('kind')!r} != kernel {diag.kind!r}")
    claimed = output.get("fields") if isinstance(output.get("fields"), Mapping) else {}
    keys = (*_DIAG_FIELD_CLAIMS, "message") if diag.kind == "compiler" else _DIAG_FIELD_CLAIMS
    stated = [k for k in keys if claimed.get(k) is not None]
    for key in stated:
        if claimed.get(key) != diag.fields.get(key):
            field_reasons.append(f"{key} {str(claimed.get(key))[:80]!r} != kernel {str(diag.fields.get(key))[:80]!r}")
    pointer = output.get("pointer", output.get("location"))
    if (pointer or None) != loc and not (output.get("abstained") and not pointer):
        pointer_reasons.append(f"pointer {pointer!r} != kernel {loc!r}")
    if "pointer_resolved" in output and output.get("pointer_resolved") is not (loc is not None and pointer == loc):
        pointer_reasons.append(f"pointer_resolved {output.get('pointer_resolved')!r} but the kernel resolves {loc!r}")
    for entry, reasons in (("fields", field_reasons), ("pointer", pointer_reasons)):
        for r in reasons:
            invalid.append(entry)
            details.append({"entry": entry, "ok": False, "reason": r})
    raw = _output_pointers(output)
    good, _bad = verify_path_line_pointers(raw, root)
    for p in raw:
        if p in good and p in trace:
            verified.append(p)
        else:
            invalid.append(p)
            details.append({"pointer": p, "ok": False,
                            "reason": "not a location this diagnostic names" if p in good else "not a workspace file:line"})
    links = ev.links()
    checks: list[SubCallOracleCheck] = []
    comparison = re.split(r"[.$]", diag.fields.get("exception", ""))[-1] == "ComparisonFailure"
    labels = diagnostic_labels(diag)
    head = message.strip()[:200]
    for call, item in _program_calls(output):
        link = links.get(call)
        if not _answered(link):
            continue
        assert link is not None and link.reply is not None
        link_reason = ("item is not the message" if item != "message" or not head
                       else _unnamed(link, head in (link.prompt or "")))
        flags = _prompt_flags(link, ev.locality, [f"Diagnostic:\n{message[:DECODE_HEAD_CHARS]}",
                                                  *([f"Source around {loc}:\n"] if loc else [])],
                              ([message] if len(message) > DECODE_HEAD_CHARS else [])
                              + (_numbered_whole(loc.rpartition(":")[0], _read_workspace_text(root, loc.rpartition(":")[0], ev.main_files) or "")
                                 if loc else []))
        exc = _simple_exception(_reply_field(link.reply, "EXCEPTION"))
        truth = labels["exception"]
        checks.append(_check_row(program_hash, ev, link, "diagnostic_exception", item, truth, exc,
                                 truth is not None and exc == _simple_exception(truth), link_reason, **flags))
        e, a = _reply_field(link.reply, "EXPECTED"), _reply_field(link.reply, "ACTUAL")
        truth = labels["expected_actual"]
        ok = None
        if truth is not None:
            want = json.loads(truth)
            if want == {"expected": "NONE", "actual": "NONE"}:
                ok = all(v is not None and v.upper() in _NONE_ANSWERS for v in (e, a))
            else:
                ok = all(v is not None and v.upper() != "NONE"
                         and bool(_value_variants(v) & _value_variants(t, diff_markers=comparison))
                         for v, t in ((e, want["expected"]), (a, want["actual"])))
        checks.append(_check_row(program_hash, ev, link, "diagnostic_expected_actual", item, truth,
                                 json.dumps({"expected": e, "actual": a}), ok, link_reason, **flags))
        raw_sym = (_reply_field(link.reply, "SYMBOL") or "").strip().strip("`'\"").strip()
        sm = re.match(r"^([A-Za-z_$][\w$.]*)", raw_sym)
        sym = "NONE" if raw_sym.upper() in _NONE_ANSWERS else sm.group(1) if sm else "unparsed"
        truth = labels["symbol"]
        checks.append(_check_row(program_hash, ev, link, "diagnostic_symbol", item, truth, sym, sym == truth, link_reason, **flags))
    fields_ok = not field_reasons
    fields_verified = fields_ok and bool(stated)
    valid = not invalid and (bool(verified) or fields_verified)
    return OracleReport("diagnostic_fields", tuple(verified), tuple(invalid), tuple(details), tuple(checks),
                        pointers_valid=bool(verified) and len(verified) == len(raw), relations_valid=fields_ok,
                        complete=fields_ok and not pointer_reasons and (loc is None or loc in verified),
                        answer_verified=valid and fields_ok, fields_verified=fields_verified)


# ---- profiles: `profile_hotspot` ----------------------------------------------------------------------


@dataclass(frozen=True)
class ProfileFrame:
    cls: str
    method: str
    params: tuple[str, ...] | None  # simple type names; None when the format has no parameter list
    line: int | None

    @property
    def key(self) -> str:
        return f"{self.cls}.{self.method}" + ("" if self.params is None else f"({', '.join(self.params)})")


@dataclass(frozen=True)
class HotMethod:
    key: str
    cls: str
    method: str
    params: tuple[str, ...] | None
    samples: int  # project self time: samples whose topmost project frame is this method
    hot_line: int | None  # the method's most sampled line (ties: the smallest)


_PROFILE_FRAME_RE = re.compile(r"^(?P<cls>[A-Za-z_$][\w$]*(?:[./][A-Za-z_$][\w$]*)*)\.(?P<method>[A-Za-z_$<][\w$<>]*)"
                               r"(?:\((?P<params>[^)]*)\))?(?:\s+line:\s*(?P<line>\d+))?")


def _simple_type(t: str) -> str:
    t = re.sub(r"<.*>", "", t.strip()).replace("...", "[]")
    dims = t.count("[]")
    base = re.split(r"[.$/]", t.replace("[]", "").strip())[-1]
    return base + "[]" * dims


def _parse_profile_frame(text: str) -> ProfileFrame | None:
    t = re.sub(r"_\[[a-z0-9]\]$", "", text.strip())  # async-profiler frame-type suffixes
    m = _PROFILE_FRAME_RE.match(t)
    if not m:
        return None
    params = None if m.group("params") is None else tuple(_simple_type(p) for p in m.group("params").split(",") if p.strip())
    return ProfileFrame(m.group("cls").replace("/", "."), m.group("method"), params, int(m.group("line")) if m.group("line") else None)


def parse_profile(text: str) -> tuple[list[tuple[int, tuple[ProfileFrame, ...]]], str]:
    """Kernel parser of profiler output: `[(count, frames top first)]` and the format found.

    Formats: `evoh-stacks` (`<count>\\t<frame> <- <frame> ...`, the kernel's JFR conversion), `jfr-print`
    (`jfr print` blocks; only `jdk.ExecutionSample` events), `hot-methods` (`<count> <frame>(...)` rows or
    `jfr view hot-methods` rows `<frame>(...) <count> <pct>%`), `collapsed` (`root;...;leaf <count>`).
    """
    stacks: list[tuple[int, tuple[ProfileFrame, ...]]] = []
    fmt = ""
    lines = str(text or "").splitlines()
    event = ""
    i = 0
    while i < len(lines):
        s = lines[i]
        st = s.strip()
        if not st or st.startswith("#"):
            i += 1
            continue
        em = re.match(r"^([\w.]+)\s*\{$", st)
        if em:
            event = em.group(1)
            i += 1
            continue
        if st.startswith("stackTrace = ["):
            j, frames = i + 1, []
            while j < len(lines) and lines[j].strip() != "]":
                f = _parse_profile_frame(lines[j])
                if f is not None:
                    frames.append(f)
                j += 1
            if frames and event in ("", "jdk.ExecutionSample"):
                stacks.append((1, tuple(frames)))
                fmt = fmt or "jfr-print"
            i = j + 1
            continue
        m = re.match(r"^(\d+)\t(.+)$", s)
        if m:
            frames = [f for part in m.group(2).split(" <- ") if (f := _parse_profile_frame(part)) is not None]
            if frames:
                stacks.append((int(m.group(1)), tuple(frames)))
                fmt = fmt or "evoh-stacks"
            i += 1
            continue
        m = re.match(r"^\s*(\d+)\s+(\S.*\))\s*$", s) or re.match(r"^(\S.*\))\s+(\d+)\s+[\d.]+%\s*$", s)
        if m:
            count, frame = (m.group(1), m.group(2)) if m.group(1).isdigit() else (m.group(2), m.group(1))
            f = _parse_profile_frame(frame)
            if f is not None:
                stacks.append((int(count), (f,)))
                fmt = fmt or "hot-methods"
            i += 1
            continue
        m = re.match(r"^(\S+(?:;\S+)*)\s+(\d+)$", st)
        if m:
            frames = [f for part in reversed(m.group(1).split(";")) if (f := _parse_profile_frame(part)) is not None]
            if frames:
                stacks.append((int(m.group(2)), tuple(frames)))
                fmt = fmt or "collapsed"
        i += 1
    return stacks, fmt


def hot_methods(stacks: Sequence[tuple[int, Sequence[ProfileFrame]]],
                is_project: Callable[[str], bool]) -> tuple[list[HotMethod], int]:
    """Project self time: each stack's count is credited to its topmost project frame (the first frame, top
    first, whose class `is_project`: time in the method's own code or in library code it calls), with that
    frame's line. Ranked by samples (descending) then key; also returns the total sample count."""
    samples: Counter[str] = Counter()
    line_counts: dict[str, Counter[int]] = {}
    meta: dict[str, ProfileFrame] = {}
    total = 0
    for n, frames in stacks:
        total += n
        f = next((f for f in frames if is_project(f.cls)), None)
        if f is None:
            continue
        samples[f.key] += n
        meta.setdefault(f.key, f)
        if f.line is not None:
            line_counts.setdefault(f.key, Counter())[f.line] += n
    out = []
    for k, n in samples.items():
        lc = line_counts.get(k)
        out.append(HotMethod(k, meta[k].cls, meta[k].method, meta[k].params, n,
                             min(lc, key=lambda ln: (-lc[ln], ln)) if lc else None))
    out.sort(key=lambda h: (-h.samples, h.key))
    return out, total


def _decl_param_types(params: str) -> tuple[str, ...]:
    """Erased simple parameter types of a (masked) Java parameter list."""
    p = re.sub(r"@[\w.$]+", " ", _strip_generics(params))
    out: list[str] = []
    for part in p.split(","):
        toks = [t for t in part.replace("...", "[] ").split() if t != "final"]
        if len(toks) < 2:
            continue
        name = toks[-1]
        out.append(_simple_type("".join(toks[:-1]) + "[]" * name.count("[]")))
    return tuple(out)


def _params_match(decl: Sequence[str], frame: Sequence[str]) -> bool:
    if len(decl) != len(frame):
        return False
    for d, f in zip(decl, frame):
        dbase, fbase = d.replace("[]", ""), f.replace("[]", "")
        if d.count("[]") != f.count("[]"):
            return False
        if dbase != fbase and not re.fullmatch(r"[A-Z][0-9]?", dbase):  # a type variable erases to its bound
            return False
    return True


def _hot_declaration(h: HotMethod, root: Path, packages: Mapping[str, list[tuple[str, str]]],
                     decl_cache: dict[str, list[JavaMethodDecl]]) -> tuple[str, JavaMethodDecl] | None:
    """The single declaration a project hot method names: a direct member of its named type with the same
    name and (when the profile gives them) erased parameter types. None for constructors, lambdas,
    anonymous classes, non-production sources and ambiguous overloads."""
    src = _frame_source(h.cls, None, packages)
    if src is None or src[1] != "main" or h.method.startswith(("<", "lambda$")):
        return None
    owner = h.cls.rsplit("$", 1)[-1] if "$" in h.cls else h.cls.rpartition(".")[2]
    if not owner or owner[0].isdigit():
        return None
    rel = src[0]
    if rel not in decl_cache:
        fpath = root / rel
        decl_cache[rel] = java_method_declarations(fpath.read_text(encoding="utf-8", errors="replace")) if fpath.is_file() else []
    cands = [d for d in decl_cache[rel] if d.owner == owner and d.name == h.method]
    if h.params is not None:
        cands = [d for d in cands if _params_match(_decl_param_types(d.params), h.params)]
    return (rel, cands[0]) if len(cands) == 1 else None


def oracle_profile_hotspot(workspace_root: Path, args: Mapping[str, Any], output: Mapping[str, Any], program_hash: str,
                           *, evidence: OracleEvidence | None = None) -> OracleReport:
    """Re-parse the profile (`parse_profile`, `hot_methods`) and re-resolve each hot method in the sources.

    - Each listed hotspot's `method` must be a project method of the profile (its class resolves to a
      production source), its `samples` the kernel's project-self-time count (`hot_methods`), its `declaration` pointer the line
      naming its single matching declaration (`_hot_declaration`) and its `hot_line` the method's most
      sampled line when that lies inside the declaration (each absent when the kernel has none).
    - Every pointer must be one of those verified locations.
    - `complete`: the hotspots are exactly the most sampled project methods, as many as listed.
    - Sub-calls (item = a hotspot `method`): `hotspot_declaration`, the declaration line the reply names
      (`LINE: <n>` or `NONE`) against the kernel's.
    The profile is the kernel-loaded `profile_path` input, else `args["profile_text"]`.
    """
    root = Path(workspace_root).resolve()
    ev = evidence or OracleEvidence()
    text = ev.artifact_text("profile_path")
    if text is None:
        text = args.get("profile_text") if isinstance(args.get("profile_text"), str) else ""
    stacks, _fmt = parse_profile(text)
    packages = _java_package_paths(java_source_index(root))
    project, _total = hot_methods(stacks, lambda cls: (src := _frame_source(cls, None, packages)) is not None and src[1] == "main")
    by_key = {h.key: h for h in project}
    cache: dict[str, list[JavaMethodDecl]] = {}

    def locations(h: HotMethod) -> tuple[str | None, str | None]:
        found = _hot_declaration(h, root, packages, cache)
        if found is None:
            return None, None
        rel, d = found
        hot = f"{rel}:{h.hot_line}" if h.hot_line is not None and d.start_line <= h.hot_line <= d.end_line else None
        return f"{rel}:{d.name_line}", hot

    verified: list[str] = []
    invalid: list[str] = []
    details: list[dict[str, Any]] = []
    allowed: set[str] = set()
    claims_ok = True
    listed: list[str] = []
    hotspots = output.get("hotspots") or ()
    if not isinstance(hotspots, (list, tuple)):
        invalid.append("malformed hotspots array")
        hotspots, claims_ok = (), False
    for idx, hs in enumerate(hotspots):
        if not isinstance(hs, Mapping):
            invalid.append(f"hotspot[{idx}]")
            details.append({"entry": idx, "ok": False, "reason": "not an object"})
            claims_ok = False
            continue
        key = str(hs.get("method") or "")
        h = by_key.get(key)
        reason = ""
        if h is None:
            reason = "not a project method of this profile"
        else:
            listed.append(key)
            decl, hot = locations(h)
            allowed |= {p for p in (decl, hot) if p}
            if hs.get("samples") != h.samples:
                reason = f"samples {hs.get('samples')!r} != kernel {h.samples}"
            elif (hs.get("declaration") or None) != decl:
                reason = f"declaration {hs.get('declaration')!r} != kernel {decl!r}"
            elif (hs.get("hot_line") or None) != hot:
                reason = f"hot_line {hs.get('hot_line')!r} != kernel {hot!r}"
        if reason:
            invalid.append(key or f"hotspot[{idx}]")
            claims_ok = False
        details.append({"entry": idx, "pointer": key, "ok": not reason, **({"reason": reason} if reason else {})})
    raw = _output_pointers(output)
    good, _bad = verify_path_line_pointers(raw, root)
    for p in raw:
        if p in good and p in allowed:
            verified.append(p)
        else:
            invalid.append(p)
            details.append({"pointer": p, "ok": False,
                            "reason": "not a verified hot-method location" if p in good else "not a workspace file:line"})
    links = ev.links()
    checks: list[SubCallOracleCheck] = []
    for call, item in _program_calls(output):
        link = links.get(call)
        if not _answered(link):
            continue
        assert link is not None and link.reply is not None
        h = by_key.get(item)
        decl = locations(h)[0] if h is not None else None
        truth = decl.rsplit(":", 1)[1] if decl else None
        link_reason = ("item is not a project method of the profile" if h is None
                       else _unnamed(link, f"Hot frame: {item}\n" in (link.prompt or "")))
        raw_ans = (_reply_field(link.reply, "LINE") or "").strip()
        lm = re.match(r"^(\d+|NONE)\b", raw_ans, re.I)
        answer = lm.group(1).upper() if lm else "unparsed"
        src = _frame_source(h.cls, None, packages) if h is not None else None
        src_text = _read_workspace_text(root, src[0], ev.main_files) if src is not None else None
        flags = _prompt_flags(link, ev.locality, ["Declarations named "],
                              _numbered_whole(src[0], src_text) if src is not None and src_text is not None else ["\0"])
        checks.append(_check_row(program_hash, ev, link, "hotspot_declaration", item, truth, answer, answer == truth, link_reason,
                                 **flags))
    complete = bool(listed) and listed == [h.key for h in project[:len(listed)]]
    valid = not invalid and bool(verified)
    return OracleReport("profile_hotspot", tuple(verified), tuple(invalid), tuple(details), tuple(checks),
                        pointers_valid=bool(verified) and len(verified) == len(raw), relations_valid=claims_ok,
                        complete=complete, answer_verified=valid and complete)


KERNEL_ORACLES: dict[str, OracleFn] = {
    "file_line": oracle_file_line,
    "java_entry_point": oracle_java_entry_point,
    "build_log_triage": oracle_build_log_triage,
    "diagnostic_fields": oracle_diagnostic_fields,
    "profile_hotspot": oracle_profile_hotspot,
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
    locality: str = DEFAULT_LOCALITY
    input_bound_chars: int = 0  # the per-sub-call input bound the broker enforced
    # Every sub-call input in program order: {call, digest, chars, dispatched, answered, refused}.
    subcall_inputs: tuple[Mapping[str, Any], ...] = ()
    # From the host broker: subcalls_dispatched / _answered / _refused, checks_linked / _unlinked (`_subcall_counts`).
    subcall_counts: Mapping[str, int] = field(default_factory=dict)
    # The oracle's kernel-written data the executor's view is built from (`OracleReport.kernel_view`).
    kernel_view: Mapping[str, Any] = field(default_factory=dict)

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

    def _view_kind(self) -> str:
        """The oracle whose executor view applies (`locate_entry_points` keeps the entry-point view under any oracle)."""
        return "java_entry_point" if self.program_name == "locate_entry_points" else self.oracle_kind

    def executor_view(self) -> dict[str, Any]:
        """What the executor may see: the output when accepted, else an abstention with a diagnostic.

        An oracle-rejected answer is never returned as results: only the rejected pointers and the
        kernel's reasons are listed (bounded), under `unverified: oracle rejected`. A `java_entry_point` view is written
        by the kernel (`_entry_point_view`; a failed run shows a fixed error category), and `EXECUTOR_HIDDEN_CLAIMS`
        drops claims per oracle (decision 2c).
        """
        kind = self._view_kind()
        claims = {k: v for k, v in self.oracle_claims.items() if k not in EXECUTOR_HIDDEN_CLAIMS.get(kind, ())}
        if self.accepted and kind == "java_entry_point":
            output = self.output if isinstance(self.output, Mapping) else {}
            return _entry_point_view(output, self.kernel_view) | {"oracle_claims": claims}
        if self.accepted and isinstance(self.output, Mapping):
            return _executor_output(kind, self.output) | {"oracle_claims": claims}
        if self.accepted:
            return {"result": self.output}
        if not self.ok:
            return {"error": _error_category(self.error) if kind == "java_entry_point" else self.error, "abstained": True}
        reasons = [{"pointer": _executor_reason(kind, str(d.get("pointer") or d.get("entry")), SUBCALL_ANSWER_ENTRY),
                    "reason": _executor_reason(kind, str(d.get("reason") or "not verified"))}
                   for d in self.oracle_details if not d.get("ok")][:20]
        return {
            "abstained": True,
            "unverified": "oracle rejected",
            "oracle": self.oracle_kind,
            "oracle_claims": claims,
            "rejected_pointers": list(dict.fromkeys(_executor_reason(kind, p, SUBCALL_ANSWER_ENTRY)
                                                    for p in self.invalid_pointers))[:20],
            "rejected": reasons,
            "note": "The program's answer failed the kernel correctness check and is withheld; "
                    "use the fallback in its PROGRAM.md (read the code directly).",
        }


# What the executor sees of an accepted answer, per oracle: `(view keys, keys of each entry point)`. An oracle without
# a row shows its output minus `lm_calls`. `java_entry_point` (decision 2c, 2026-12-19; review M2): the view is written
# by the kernel (`_entry_point_view`) from its own index and the declarations it verified (`OracleReport.kernel_view`),
# never from the program's text: the oracle checks entries and counts, not prose, and an edited program could otherwise
# show the sub-model's same-change and relation answers (near chance; once backed a wrong fix target) or a completeness
# claim in a summary, a reason or an entry field. Only an abstention's `reason` and `fallback` are the program's
# (bounded, `_executor_reason`). The full output stays private (`ProgramResult.output`), checked as before.
EXECUTOR_VIEW_FIELDS: Mapping[str, tuple[frozenset[str], frozenset[str]]] = {
    "java_entry_point": (
        frozenset({"abstained", "summary", "entry_points", "pointers", "omitted_entries", "reason", "fallback"}),
        frozenset({"file", "line", "class_name", "method", "param_types", "modifiers", "relation", "pointer"})),
}
# Oracle claims the executor does not see, per oracle (they stay in `ProgramResult.oracle_claims`). `complete` of a
# `java_entry_point` answer covers the named type's own declarations only, and once read as "nothing else to fix";
# `answer_verified` is `relations_valid and complete`, so it would show `complete` as well.
EXECUTOR_HIDDEN_CLAIMS: Mapping[str, frozenset[str]] = {"java_entry_point": frozenset({"complete", "answer_verified"})}
_SUBCALL_ANSWER_REASON = "a sub-call answer is not reported as the kernel reads it"
SUBCALL_ANSWER_ENTRY = "sub-call answer"  # a rejected entry the narrowed view does not name (e.g. `same_change_target`)
VIEW_MAX_ENTRIES = 40  # entry points in a `java_entry_point` view; the rest are counted in `omitted_entries`
VIEW_ABSTENTION_CHARS = 300  # an abstention's `reason` and `fallback` in a `java_entry_point` view
# A failed run of a `java_entry_point` program as the executor sees it: one fixed category per error prefix (the
# error text may quote the program's own exception message).
_VIEW_ERROR_CATEGORIES = (
    ("contract validation failed", "contract validation failed"), ("sandbox unavailable", "sandbox unavailable"),
    ("program args must be", "invalid program args"), ("program_locality must be", "invalid locality setting"),
    ("wall ", "time limit exceeded"), ("program result", "malformed program result"), ("no kernel oracle", "no kernel oracle"),
)


def _error_category(error: str) -> str:
    return next((cat for prefix, cat in _VIEW_ERROR_CATEGORIES if str(error).startswith(prefix)), "program failed")


def _entry_point_view(output: Mapping[str, Any], kernel: Mapping[str, Any]) -> dict[str, Any]:
    """An accepted `java_entry_point` answer as the executor sees it, written by the kernel: per verified entry the
    declaration the kernel parsed (file, line, class, method, erased parameter types, modifiers, the kernel's relation
    and pointer), a summary and `omitted_entries` from the kernel's shown and total counts. An abstention shows its
    bounded `reason` and `fallback` only."""
    if output.get("abstained"):
        return {"abstained": True, "entry_points": [], "pointers": [],
                **{k: _executor_reason("java_entry_point", str(output[k]))[:VIEW_ABSTENTION_CHARS]
                   for k in ("reason", "fallback") if output.get(k)}}
    entry_keys = EXECUTOR_VIEW_FIELDS["java_entry_point"][1]
    entries = [{k: v for k, v in e.items() if k in entry_keys} for e in kernel.get("entries") or () if isinstance(e, Mapping)]
    entries = entries[:VIEW_MAX_ENTRIES]
    total = kernel.get("total")
    if not entries or not isinstance(total, int) or isinstance(total, bool):
        return {"abstained": True, "entry_points": [], "pointers": [], "reason": "no entry point the kernel verified"}
    files = [str(f) for f in kernel.get("files") or ()]
    where = f" in {', '.join(files[:3])}{', ...' if len(files) > 3 else ''}" if files else ""
    return {"abstained": False,
            "summary": f"{len(entries)} of {total} entry point(s) shown for {kernel.get('target')}{where}.",
            "entry_points": entries, "pointers": [e["pointer"] for e in entries], "omitted_entries": total - len(entries)}


def _executor_output(kind: str, output: Mapping[str, Any]) -> dict[str, Any]:
    """An accepted answer as shown under an oracle without a kernel-written view: its output minus `lm_calls`."""
    return {k: v for k, v in output.items() if k != "lm_calls"}


def _executor_reason(kind: str, text: str, fixed: str = _SUBCALL_ANSWER_REASON) -> str:
    """A rejection reason (or rejected entry name) as shown: under an oracle with a narrowed view, one fixed text for
    any that concerns a sub-call answer or field the view hides (`lm_*`; same change spelt with `_`, `-` or a space)."""
    if kind in EXECUTOR_VIEW_FIELDS and re.search(r"\blm_|same[\s_-]*change", text, re.IGNORECASE):
        return fixed
    return text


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
        # Keep an entry-point answer's counts true: one more entry is not shown.
        if isinstance(out.get("omitted_entries"), int) and not isinstance(out.get("omitted_entries"), bool):
            out["omitted_entries"] += 1
        m = _ENTRY_COUNT_RE.match(out["summary"]) if isinstance(out.get("summary"), str) else None
        if m is not None:
            out["summary"] = out["summary"][:m.start(1)] + str(len(entries)) + out["summary"][m.end(1):]
    out["truncated"] = True
    if len(json.dumps(out, default=str)) > cap:
        out = {"abstained": bool(parsed.get("abstained", False)), "truncated": True,
               "summary": str(parsed.get("summary") or "")[: max(0, cap // 2)], "entry_points": [], "pointers": []}
    return out, True


def _input_digest(text: str) -> str:
    """Digest of one sub-call input (the driver computes the same inside the sandbox)."""
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:16]


class _RecordingBridge:
    """Host-side view of a program's scoped sub-call bridge: delegates every call and records each input's
    digest, size, outcome (`answered`, `refused` before the model saw it, or `failed`) and reply. The broker
    serves this object, so the records are what was actually dispatched, whatever the sandboxed program
    reports. The input texts are kept privately by digest for the kernel's item checks
    (`dispatched_prompts`); they never enter a record."""

    def __init__(self, inner: GatewaySubCallBridge) -> None:
        self._inner = inner
        self._lock = threading.Lock()
        self.records: list[dict[str, Any]] = []
        self._prompts: dict[str, str] = {}

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def dispatched_prompts(self) -> dict[str, str]:
        with self._lock:
            return dict(self._prompts)

    def invoke(self, prompt: str, *, rollout_id: str = "default") -> dict[str, Any]:
        res = self._inner.invoke(prompt, rollout_id=rollout_id)
        error = str(res.get("error") or "")
        reply = res.get("response") if isinstance(res.get("response"), str) and not error else None
        outcome = ("answered" if reply is not None
                   else "refused" if res.get("budget_exceeded") or SUBCALL_REFUSED_MARK in error else "failed")
        digest = _input_digest(prompt)
        with self._lock:
            self._prompts.setdefault(digest, prompt)
            self.records.append({"digest": digest, "chars": len(prompt), "response": reply, "error": error[:200],
                                 "outcome": outcome})
        return res

    def invoke_batched(self, prompts: Sequence[str], *, rollout_id: str = "default") -> dict[str, Any]:
        responses: list[str] = []
        for p in prompts:
            res = self.invoke(str(p), rollout_id=rollout_id)
            responses.append(f"Error: {res['error']}" if res.get("error") else str(res.get("response", "")))
        return {"responses": responses}


# Kernel-written driver around the program, inside the sandbox: every sub-call input is recorded (digest,
# size) in the program's own call order before it is sent, and returned with the program's result.
_DRIVER_PRELUDE = (
    "import json as _json\n"
    "import hashlib as _evoh_hashlib\n"
    "_evoh_calls = []\n"
    "_evoh_q, _evoh_qb = llm_query, llm_query_batched\n"
    "def _evoh_note(p):\n"
    "    s = p if isinstance(p, str) else str(p)\n"
    "    _evoh_calls.append({'call': len(_evoh_calls), 'digest': _evoh_hashlib.sha256(s.encode('utf-8', 'replace')).hexdigest()[:16],"
    " 'chars': len(s)})\n"
    "    return s\n"
    "def llm_query(prompt, *_a, **_k):\n"
    "    return _evoh_q(_evoh_note(prompt))\n"
    "def llm_query_batched(prompts, *_a, **_k):\n"
    "    return _evoh_qb([_evoh_note(p) for p in prompts])\n"
)
_DRIVER_EPILOGUE = (
    "_res = run(context['args'], context, llm_query)\n"
    "answer['content'] = _json.dumps({'result': _res, 'subcall_inputs': _evoh_calls}, default=str)\n"
    "answer['ready'] = True\n"
)
MAX_RECORDED_SUBCALLS = 256


def _subcall_counts(host_records: Sequence[Mapping[str, Any]], checks: Sequence[SubCallOracleCheck]) -> dict[str, int]:
    """Per program call, from what the host broker saw (authoritative, whatever the program logged): sub-calls
    `dispatched` to the model (not refused first), `answered`, `refused`; and the checks `linked` / `unlinked`.
    Primary accuracy is correct linked checks over dispatched sub-calls (a dispatched call without a linked
    correct answer counts as not correct)."""
    outcomes = Counter(str(r.get("outcome")) for r in host_records)
    linked = sum(1 for c in checks if getattr(c, "linked", False))
    return {"subcalls_dispatched": outcomes["answered"] + outcomes["failed"], "subcalls_answered": outcomes["answered"],
            "subcalls_refused": outcomes["refused"], "checks_linked": linked, "checks_unlinked": len(checks) - linked}


def _subcall_inputs(raw: Any) -> tuple[dict[str, Any], ...]:
    out: list[dict[str, Any]] = []
    for rec in raw if isinstance(raw, list) else ():
        if (isinstance(rec, Mapping) and isinstance(rec.get("call"), int) and isinstance(rec.get("chars"), int)
                and isinstance(rec.get("digest"), str) and re.fullmatch(r"[0-9a-f]{16}", rec["digest"])):
            out.append({"call": rec["call"], "digest": rec["digest"], "chars": rec["chars"]})
        if len(out) >= MAX_RECORDED_SUBCALLS:
            break
    return tuple(out)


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
        locality: str = DEFAULT_LOCALITY,
        saved_outputs: Sequence[str] | None = None,
    ) -> ProgramResult:
        """Run `spec` on `args` and check its output with the contract's kernel oracle.

        `locality` (`bounded` | `unbounded`, LID-5) reaches the program as `context["locality"]` and sets
        the per-sub-call input bound the broker enforces (`locality_input_bound`, also
        `context["input_bound_chars"]`). `saved_outputs` are this session's saved tool-output files a
        `path` input may name (default: workspace files only).
        """
        bound = locality_input_bound(spec.limits, locality) if locality in LOCALITY_MODES else 0
        res = self._execute(spec, args=args, workspace_root=workspace_root, bridge=bridge, rollout_id=rollout_id,
                            files=files, locality=locality, bound=bound, saved_outputs=saved_outputs)
        return replace(res, locality=locality, input_bound_chars=bound)

    def _execute(
        self,
        spec: ProgramSpec,
        *,
        args: Mapping[str, Any],
        workspace_root: Path,
        bridge: GatewaySubCallBridge,
        rollout_id: str | None,
        files: Mapping[str, str] | None,
        locality: str,
        bound: int,
        saved_outputs: Sequence[str] | None,
    ) -> ProgramResult:
        t0 = time.monotonic()
        if locality not in LOCALITY_MODES:
            return _failed(spec, t0, f"program_locality must be one of {list(LOCALITY_MODES)}, got {locality!r}")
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
        sources = set(contract.context_sources.split("+"))
        if files is None:
            files, src_report = collect_java_sources(workspace_root, max_total_bytes=self.max_source_bytes,
                                                     include_tests="test" in sources)
        else:
            src_report = {"files": len(files), "bytes": sum(len(v) for v in files.values()), "supplied": True}
        index = java_source_index(workspace_root)
        artifacts = load_program_artifacts(spec, args, workspace_root, saved_outputs=saved_outputs)
        failing = (failing_tests_context(program_log_text(args, artifacts), workspace_root, index=index, locality=locality)
                   if "failing_tests" in sources and locality in LOCALITY_MODES else {})
        src_report = {**src_report, "context_sources": contract.context_sources, "index_files": len(index),
                      "artifacts": {k: {kk: vv for kk, vv in a.items() if kk != "text"} for k, a in artifacts.items()}}
        if "failing_tests" in sources:
            src_report["failing_tests"] = {"records": len(failing), "test_files": len({e["test_file"] for e in failing.values()}),
                                           "methods": sum(1 for e in failing.values() if e.get("method")),
                                           "statements": sum(len(e["statements"]) for e in failing.values())}
        # The declared time limit covers the program, not the kernel's loading of its inputs (a JFR conversion).
        t_run = time.monotonic()
        deadline = t_run + lim.timeout_s
        # The ledger reserves (and the provider is asked for) the provider limit; the accepted answer
        # is cut to the program's own `max_tokens_per_call`.
        scoped = bridge.scoped(
            max_sub_calls=lim.max_sub_calls,
            system_prompt=contract.sub_call_contract.strip() or bridge.system_prompt,
            max_output_tokens_per_call=program_provider_output_limit(lim),
            max_response_chars=lim.max_tokens_per_call * CHARS_PER_TOKEN,
            deadline_monotonic=deadline,
        )
        recorder = _RecordingBridge(scoped)

        def failed(error: str, **extra: Any) -> ProgramResult:
            """A failure after the program started: the sub-calls the broker saw are still counted."""
            return _failed(spec, t0, error, sub_calls=scoped.call_count, subcall_counts=_subcall_counts(recorder.records, ()),
                           **extra)

        context = {"args": dict(args), "files": dict(files), "limits": lim.to_dict(), "locality": locality,
                   "input_bound_chars": bound, "index": index, "artifacts": artifacts}
        if "failing_tests" in sources:
            context["failing_tests"] = failing
        rid = rollout_id or f"prog-{spec.name}-{spec.content_hash[:8]}"
        driver_code = f"{_DRIVER_PRELUDE}{spec.program_py}\n{_DRIVER_EPILOGUE}"
        broker_stats: dict[str, Any] = {}
        try:
            with HarnessCGRuntime(
                recorder,  # type: ignore[arg-type]  # delegates to the scoped bridge
                exec_timeout_s=lim.timeout_s,
                use_bwrap=True,
                max_input_chars=bound,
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
            return failed(f"sandbox unavailable or failed: {type(exc).__name__}: {exc}", broker=broker_stats, sources=src_report)
        wall = time.monotonic() - t0
        violations: list[str] = []
        if time.monotonic() - t_run > lim.timeout_s + 5.0:
            violations.append(f"wall {time.monotonic() - t_run:.1f}s exceeded timeout_s={lim.timeout_s:g}")
        if scoped.call_count > lim.max_sub_calls:
            violations.append(f"sub-calls {scoped.call_count} > max_sub_calls={lim.max_sub_calls}")
        for r in broker_stats.get("rejected_requests") or ():
            if r.get("code") in (413, 429):
                violations.append(f"broker refused: {r.get('reason')}")
        if not ex.ok or ex.final_answer is None:
            return failed(ex.error or ex.stderr or "program produced no answer", broker=broker_stats, sources=src_report,
                          limit_violations=tuple(violations))
        if violations and any(v.startswith("wall") for v in violations):
            return failed("; ".join(violations), broker=broker_stats, sources=src_report, limit_violations=tuple(violations))
        try:
            envelope = json.loads(ex.final_answer)
        except json.JSONDecodeError as exc:
            return failed(f"program result is not JSON: {exc}", broker=broker_stats)
        parsed = envelope.get("result") if isinstance(envelope, Mapping) else None
        if not isinstance(parsed, Mapping):
            return failed("program result must be a JSON object", broker=broker_stats)
        bounded, truncated = _bound_output(parsed, lim.max_output_chars)
        if truncated:
            violations.append(f"output exceeded max_output_chars={lim.max_output_chars}; truncated")
        abstained = bool(bounded.get("abstained", False))
        raw_ptrs = [str(p) for p in (bounded.get("pointers") or ()) if isinstance(p, str)]
        oracle_fn = self.oracles.get(contract.oracle)
        if oracle_fn is None:
            return failed(f"no kernel oracle {contract.oracle!r}")
        evidence = OracleEvidence(program_name=spec.name, locality=locality, artifacts=artifacts,
                                  subcall_inputs=_subcall_inputs(envelope.get("subcall_inputs")),
                                  host_calls=tuple(recorder.records), prompts=recorder.dispatched_prompts(),
                                  failing_tests=failing, main_files=files)
        report = oracle_fn(Path(workspace_root), args, bounded, spec.content_hash, evidence=evidence)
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
            subcall_inputs=tuple({"call": k.call, "digest": k.digest, "chars": k.chars, "dispatched": k.dispatched,
                                  "answered": _answered(k), "refused": k.refused} for k in evidence.links().values()),
            subcall_counts=_subcall_counts(recorder.records, report.subcall_checks),
            kernel_view=report.kernel_view,
        )


def run_program_contract_tests(
    spec: ProgramSpec,
    workspaces: Mapping[str, Path],
    *,
    bridge: GatewaySubCallBridge,
    kinds: Sequence[str] = ("known_local", "unseen_composition"),
    runtime: ProgramRuntime | None = None,
    locality: str = DEFAULT_LOCALITY,
) -> list[dict[str, Any]]:
    """Run the contract's test cases whose `task_ref` has a workspace; unresolved refs are reported.

    `expect` keys: `entries_key` (the output list the entry checks read, default `entry_points`), `file`
    (exact path of every entry), `file_suffix`, `min_entries`, `relations` (each must occur),
    `pointer_contains` (some verified pointer contains it), `abstained`, `oracle_verified` (default true
    unless abstaining), `min_sub_calls` (at least that many sub-calls made), `same_change_target` (the output's
    same-change target pointer contains it), `defects` (exactly that many `defects`) and `distinct_fault_sites`
    (that many distinct named fault sites among the `defects`: a semantic expectation, met only when the
    sub-model answers correctly, as the contract tests' fake does).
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
            res = rt.execute(spec, args=args, workspace_root=ws, bridge=bridge, rollout_id=f"t-{spec.name}-{i}",
                             locality=locality)
            exp = case.expect
            out = res.output if isinstance(res.output, Mapping) else {}
            entries = [e for e in (out.get(str(exp.get("entries_key") or "entry_points")) or []) if isinstance(e, Mapping)]
            fails: list[str] = []
            if not res.ok:
                fails.append(f"error: {res.error}")
            if "abstained" in exp and bool(exp["abstained"]) != res.abstained:
                fails.append(f"abstained={res.abstained}")
            if exp.get("pointer_contains") and not any(str(exp["pointer_contains"]) in p for p in res.verified_pointers):
                fails.append(f"no verified pointer containing {exp['pointer_contains']}")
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
                if "min_sub_calls" in exp and res.sub_calls_used < int(exp["min_sub_calls"]):
                    fails.append(f"{res.sub_calls_used} sub-calls < {exp['min_sub_calls']}")
                target = out.get("same_change_target") if isinstance(out.get("same_change_target"), Mapping) else {}
                if exp.get("same_change_target") and str(exp["same_change_target"]) not in str(target.get("pointer") or ""):
                    fails.append(f"same-change target {target.get('pointer')!r} does not contain {exp['same_change_target']}")
                defects = [d for d in out.get("defects") or () if isinstance(d, Mapping)]
                if "defects" in exp and len(defects) != int(exp["defects"]):
                    fails.append(f"{len(defects)} defects != {exp['defects']}")
                sites = {str((d.get("fault_site") or {}).get("frame")) for d in defects} - {"NONE", "None"}
                if "distinct_fault_sites" in exp and len(sites) != int(exp["distinct_fault_sites"]):
                    fails.append(f"{len(sites)} distinct fault sites != {exp['distinct_fault_sites']}")
            rows.append({"kind": case.kind, "task_ref": case.task_ref, "call": i, "status": "fail" if fails else "pass",
                         "failures": fails, "entries": len(entries), "oracle_verified": res.oracle_verified})
    return rows


# --------------------------------------------------------------------------------------------------
# LID compatibility wrappers (one implementation in lid_telemetry)
# --------------------------------------------------------------------------------------------------


def render_lid_telemetry_md(measurements: Sequence[LIDMeasurement]) -> str:
    """Editor-facing `context/telemetry/lid.md` (delegates to `lid_telemetry.render_lid_md`)."""
    return render_lid_md(measurements)

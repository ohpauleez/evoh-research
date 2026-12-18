"""Fault-injected task supply (full-p-plan §4.2, minimal-b-plan §4): model-written bugs.

A generator model from a different family than the executor (default: the configuration's `reviewer` role,
a neutral third-family model; the executor family is the `executor` role's) writes one plausible bug per selected
production method of the source repository (`--repo`, named `--repo-name`, Maven module `--module`, library
`--library-name` in the prompt) as a unified diff. The pipeline keeps a bug only if, mechanically:

1. the diff applies to pinned HEAD and touches only the target file, inside the target method;
2. the module still compiles with the project's own compiler settings (Error Prone,
   `failOnWarning`) and 1..`max_failing` existing tests that pass at HEAD now fail
   (full visible suite, one run; HEAD's own baseline failures are ignored);
3. the failing tests are removed from the workspace and become the hidden reference tests
   (`hidden/reference_tests.patch` re-adds them), and `supply_common.validate_states` passes 3x:
   start (HEAD + bug - failing tests) + patch fails for the right reason; solution (HEAD - failing
   tests) + patch passes;
4. the start state's visible suite adds no failure over HEAD's baseline.

**Removal level (documented choice).** Method level when every failing test of a class is a
uniquely named method declared directly in the top-level test class and at least one `@Test`
method stays behind; otherwise the whole test class file is removed (class level). Nested-class
and parameterized test ids (`Outer$Inner#m`, `m[1]`) are class level. The level is recorded per
class in `validation_summary.removed_tests`.

**Model calls.** Only through `GatewayClient.generate_exact` (role `fault_injector`) in
`GatewayFaultGenerator`, which enforces a dollar spend cap (`max_spend_usd`, settled from the
reported cost, or `assumed_cost_per_call_usd` when the provider reports none) and refuses to
start a call that could exceed it (`SpendCapReached`). `ScriptedFaultGenerator` (tests, replays)
and `DryRunFaultGenerator` (writes the prompts, makes no call) cost nothing. The CLI defaults to
the dry run; `--live` must be given explicitly and is not exercised by the test suite.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path
import re
import shutil
import tempfile
import threading
import time
from typing import Any, Callable, Mapping, Protocol, Sequence

from .config import ModelRef
from .ledger import SpendCapReached
from .mining import MinedCommit, build_task_brief, describe_toolchain
from .signals import run_maven
from .supply_common import (
    MAX_MAVEN_PARALLEL,
    SupplyRecorder,
    base_validation_summary,
    clone_tree,
    classify_start_failure,
    count_test_methods,
    ensure_test_compiles,
    export_tree,
    git,
    git_apply,
    java_methods,
    precompute_t0_baseline,
    rebase_tree,
    remove_java_methods,
    resolve_sha,
    validate_states,
    worktree_patch,
    write_bundle,
)
from .tasks import JavaToolchain, discover_java_toolchain, extract_maven_failure_excerpt

FAULT_VERSION = "evoh.fault.v1"
SOURCE = "fault_injection"
FAULT_ROLE = "fault_injector"
GENERATOR_CONFIG_ROLE = "reviewer"  # the configured role whose model writes the bugs by default
DEFAULT_SEED = "evoh-fault-v1"


def default_fault_model(cfg: Any = None) -> str:
    """The fault generator model: the configuration's `reviewer` role (`config.load_config()` by default)."""
    from .config import load_config

    return (cfg or load_config()).role(GENERATOR_CONFIG_ROLE).canonical


def default_executor_model(cfg: Any = None) -> str:
    """The executor whose family the generator must not share: the configuration's `executor` role."""
    from .config import load_config

    return (cfg or load_config()).role("executor").canonical
_EXCLUDED_PATH_PARTS = ("/annotations/", "/package-info.java", "/module-info.java")


# ── target selection ──────────────────────────────────────────────────────────

@dataclass(frozen=True)
class TargetMethod:
    file: str
    class_name: str
    method: str
    signature: str
    start_line: int
    end_line: int

    @property
    def target_id(self) -> str:
        return f"{self.file}#{self.method}@{self.start_line}"

    @property
    def simple_class(self) -> str:
        return self.class_name.rsplit(".", 1)[-1]


def _class_name(rel: str) -> str:
    marker = "src/main/java/"
    return rel[rel.index(marker) + len(marker):].removesuffix(".java").replace("/", ".")


def select_target_methods(
    tree: Path,
    *,
    module: str,
    seed: str = DEFAULT_SEED,
    limit: int = 40,
    min_lines: int = 5,
    max_lines: int = 60,
    per_file: int = 2,
    coverage: Mapping[str, Mapping[str, Sequence[int]]] | None = None,
    min_coverage: float = 0.0,
    exclude: Callable[["TargetMethod"], bool] | None = None,
) -> list[TargetMethod]:
    """Deterministic, seeded choice of production methods with a body of `min_lines..max_lines`.

    With `coverage` (HEAD line coverage), methods whose covered share of executable lines is below
    `min_coverage` are skipped: a bug there rarely makes an existing test fail. Methods for which
    `exclude(target)` is true (e.g. methods other tasks already touch) are dropped before the per-file cap.
    """
    root = Path(tree)
    pool: list[TargetMethod] = []
    for path in sorted((root / module / "src" / "main" / "java").rglob("*.java")):
        rel = path.relative_to(root).as_posix()
        if any(part in f"/{rel}" for part in _EXCLUDED_PATH_PARTS):
            continue
        source = path.read_text(encoding="utf-8", errors="replace")
        for jm in java_methods(source):
            start = source.count("\n", 0, jm.head_start) + 1
            end = source.count("\n", 0, jm.body_close) + 1
            if not (min_lines <= end - start + 1 <= max_lines):
                continue
            if jm.name in ("toString", "hashCode", "equals"):
                continue
            tm = TargetMethod(rel, _class_name(rel), jm.name, jm.signature, start, end)
            if coverage is not None and min_coverage > 0 and method_coverage(tm, coverage) < min_coverage:
                continue
            if exclude is not None and exclude(tm):
                continue
            pool.append(tm)
    ranked = sorted(pool, key=lambda t: hashlib.sha256(f"{seed}|{t.target_id}".encode()).hexdigest())
    out: list[TargetMethod] = []
    per: dict[str, int] = {}
    for t in ranked:
        if per.get(t.file, 0) >= per_file:
            continue
        per[t.file] = per.get(t.file, 0) + 1
        out.append(t)
        if len(out) >= limit:
            break
    return out


def head_line_coverage(head_tree: Path, toolchain: JavaToolchain, module: str, work: Path, *, cache_path: Path | None = None,
                       head_sha: str = "") -> dict[str, dict[str, list[int]]]:
    """Covered and executable lines of every main source file at HEAD (JaCoCo over the whole module suite).

    Returns `{rel_path: {"covered": [...], "missed": [...]}}`; cached in `cache_path` per HEAD sha.
    """
    if cache_path is not None and cache_path.is_file():
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
        if cached.get("head_sha") == head_sha:
            return cached["files"]
    from .java_analyzers import JACOCO_VERSION, parse_jacoco_lines, patch_surefire_argline, run_worker_maven
    from .t1_base import T1Context

    ws = clone_tree(head_tree, Path(work) / "jacoco-ws")
    ctx = T1Context(run_id="head-coverage", task_id="head", base_workspace=ws, candidate_workspace=ws, diff_text="",
                    changed_files=(), maven_module=module, toolchain=toolchain, work_dir=Path(work))
    patch_surefire_argline(ws, "@{argLine}")
    goals = [f"org.jacoco:jacoco-maven-plugin:{JACOCO_VERSION}:prepare-agent", "test",
             f"org.jacoco:jacoco-maven-plugin:{JACOCO_VERSION}:report"]
    run = run_worker_maven(ctx, ws, goals, local_repo=Path(work) / "jacoco-m2", log_path=Path(work) / "jacoco.log", timeout_s=1800)
    xml = ws / module / "target" / "site" / "jacoco" / "jacoco.xml"
    if not xml.is_file():
        raise RuntimeError(f"no jacoco.xml at HEAD (exit {run.exit_code}, timed out {run.timed_out})")
    cov = parse_jacoco_lines(xml.read_text(encoding="utf-8"))
    files: dict[str, dict[str, list[int]]] = {}
    for (pkg, name), lines in cov.items():
        rel = f"{module}/src/main/java/{pkg + '/' if pkg else ''}{name}"
        files[rel] = {"covered": sorted(n for n, (mi, ci, _mb, _cb) in lines.items() if ci > 0),
                      "missed": sorted(n for n, (mi, ci, _mb, _cb) in lines.items() if ci == 0 and mi > 0)}
    if cache_path is not None:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps({"head_sha": head_sha, "files": files}) + "\n", encoding="utf-8")
    shutil.rmtree(ws, ignore_errors=True)
    return files


def method_coverage(target: "TargetMethod", files: Mapping[str, Mapping[str, Sequence[int]]]) -> float:
    """Covered share of the executable lines of `target` (0 when nothing in it is executable)."""
    f = files.get(target.file) or {}
    cov = sum(1 for n in f.get("covered") or () if target.start_line <= n <= target.end_line)
    miss = sum(1 for n in f.get("missed") or () if target.start_line <= n <= target.end_line)
    return cov / (cov + miss) if cov + miss else 0.0


# ── prompt and reply ──────────────────────────────────────────────────────────

FAULT_SYSTEM_TEMPLATE = (
    "You write realistic regression bugs for a benchmark that evaluates debugging agents on the {library} "
    "Java library. You answer with exactly one unified diff and nothing that reveals the bug."
)


def fault_system(library_name: str) -> str:
    return FAULT_SYSTEM_TEMPLATE.format(library=library_name)


def _numbered_excerpt(file_text: str, target: TargetMethod, *, max_full_lines: int = 400, before: int = 80, after: int = 40) -> tuple[str, bool]:
    """The whole file with line numbers, or (for long files) its header plus a window around the method."""
    lines = file_text.splitlines()
    if len(lines) <= max_full_lines:
        return "\n".join(f"{i:5d}  {line}" for i, line in enumerate(lines, 1)), False
    header_end = next((i for i, ln in enumerate(lines) if re.match(r"^(public |final |abstract )*(class|interface|enum|record) ", ln)), 0)
    keep = set(range(0, min(header_end + 1, 80))) | set(range(max(0, target.start_line - 1 - before), min(len(lines), target.end_line + after)))
    out: list[str] = []
    prev = -1
    for i in sorted(keep):
        if prev >= 0 and i != prev + 1:
            out.append("  ...  (lines omitted)")
        out.append(f"{i + 1:5d}  {lines[i]}")
        prev = i
    return "\n".join(out), True


def build_fault_prompt(target: TargetMethod, file_text: str, *, library_name: str) -> tuple[list[str], str]:
    numbered, excerpt = _numbered_excerpt(file_text, target)
    what = "an excerpt of the file" if excerpt else "the file"
    user = f"""Introduce exactly one plausible bug into the method `{target.simple_class}.{target.method}` ({target.signature}),
declared in `{target.file}` at lines {target.start_line}-{target.end_line}.

Requirements:
- The bug looks like a real developer mistake: an off-by-one, a wrong boundary or comparison, a missing
  or inverted condition, a wrong operator, swapped arguments, a skipped case, or a wrong default.
- It changes observable behavior for some inputs only; the method must not fail for every input.
- Change only lines inside that method (lines {target.start_line}-{target.end_line}); keep its signature.
- The code must still compile under javac 21 with Error Prone and -Werror: no unused variables,
  imports or parameters, no new warnings.
- Do not add or change comments, and do not hint at the change anywhere.

Answer format:
DESCRIPTION: <one line, for the benchmark maintainers only>
```diff
--- a/{target.file}
+++ b/{target.file}
@@ ... @@
...
```
The diff must apply with `git apply` to the file (exact context lines with three lines of context
before and after each change, correct hunk line counts, no line numbers in the diff body).

{what.capitalize()} `{target.file}` (line numbers are for reference only):
```java
{numbered}
```
"""
    return [fault_system(library_name)], user


@dataclass(frozen=True)
class ParsedFault:
    diff: str
    description: str
    problems: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return bool(self.diff) and not self.problems


_DIFF_BLOCK_RE = re.compile(r"```(?:diff|patch)?\s*\n(.*?)```", re.S)
_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", re.M)


def parse_fault_reply(text: str, target: TargetMethod) -> ParsedFault:
    """Extract the diff and check it edits only the target file within the target method."""
    desc_m = re.search(r"^DESCRIPTION:\s*(.+)$", text, re.M)
    description = desc_m.group(1).strip() if desc_m else ""
    blocks = [b for b in _DIFF_BLOCK_RE.findall(text) if "@@" in b]
    if not blocks:
        return ParsedFault("", description, ("no_diff_block",))
    diff = blocks[0]
    if not diff.endswith("\n"):
        diff += "\n"
    problems: list[str] = []
    files = set(re.findall(r"^\+\+\+ (?:b/)?(\S+)", diff, re.M)) | set(re.findall(r"^--- (?:a/)?(\S+)", diff, re.M))
    files.discard("/dev/null")
    if files != {target.file}:
        problems.append(f"touches_other_files:{sorted(files)}")
    if not diff.startswith("diff --git") and not diff.startswith("---"):
        diff = diff[diff.index("---"):] if "---" in diff else diff
    hunks = _HUNK_RE.findall(diff)
    if not hunks:
        problems.append("no_hunks")
    changed = [ln for ln in diff.splitlines() if ln.startswith(("+", "-")) and not ln.startswith(("+++", "---"))]
    if not changed:
        problems.append("no_changed_lines")
    for ln in changed:
        body = ln[1:].strip()
        if ln.startswith("+") and (body.startswith(("//", "/*", "*")) or re.search(r"\bbug\b|\bBUG\b|injected", body)):
            problems.append("adds_comment_or_hint")
            break
    for line_no in _changed_old_lines(diff):
        if not (target.start_line <= line_no <= target.end_line):
            problems.append(f"change_outside_method:line {line_no}")
            break
    return ParsedFault(diff, description, tuple(dict.fromkeys(problems)))


def _changed_old_lines(diff: str) -> list[int]:
    """Old-file line numbers of removed lines and of insertion points of added lines."""
    out: list[int] = []
    old = 0
    in_hunk = False
    for ln in diff.splitlines():
        m = _HUNK_RE.match(ln)
        if m:
            old = int(m.group(1))
            in_hunk = True
            continue
        if not in_hunk or ln.startswith(("---", "+++", "diff --git", "index ")):
            continue
        if ln.startswith("-"):
            out.append(old)
            old += 1
        elif ln.startswith("+"):
            out.append(old)
        elif ln.startswith(" ") or ln == "":
            old += 1
    return out


# ── generators ────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class FaultReply:
    text: str
    model: str
    cost_usd: float = 0.0
    replayed: bool = False
    latency_s: float = 0.0


class FaultGenerator(Protocol):
    model: ModelRef

    def generate(self, target: TargetMethod, system: Sequence[str], user: str) -> FaultReply: ...


def check_cross_family(generator_model: ModelRef, executor_model: ModelRef) -> None:
    if generator_model.family == executor_model.family:
        raise ValueError(
            f"fault generator {generator_model.canonical} shares family {generator_model.family!r} "
            f"with executor {executor_model.canonical}"
        )


class ScriptedFaultGenerator:
    """Zero-spend generator for tests and replays: `handler(target, user_prompt) -> reply text`."""

    def __init__(self, handler: Callable[[TargetMethod, str], str], *, model: str | None = None) -> None:
        self.handler = handler
        self.model = ModelRef.parse(model or default_fault_model())
        self.calls: list[str] = []

    def generate(self, target: TargetMethod, system: Sequence[str], user: str) -> FaultReply:
        self.calls.append(target.target_id)
        return FaultReply(text=self.handler(target, user), model=self.model.canonical, replayed=True)


class DryRunFaultGenerator:
    """Writes each prompt to `<prompt_dir>/<n>.json` and returns no reply (no call, no spend)."""

    def __init__(self, prompt_dir: Path, *, model: str | None = None) -> None:
        self.prompt_dir = Path(prompt_dir)
        self.prompt_dir.mkdir(parents=True, exist_ok=True)
        self.model = ModelRef.parse(model or default_fault_model())
        self._n = 0
        self._lock = threading.Lock()

    def generate(self, target: TargetMethod, system: Sequence[str], user: str) -> FaultReply:
        with self._lock:
            self._n += 1
            n = self._n
        (self.prompt_dir / f"{n:03d}.json").write_text(
            json.dumps({"target": asdict(target), "role": FAULT_ROLE, "model": self.model.canonical, "system": list(system), "user": user}, indent=1),
            encoding="utf-8",
        )
        return FaultReply(text="", model=self.model.canonical, replayed=True)


class GatewayFaultGenerator:
    """Live generator: `GatewayClient.generate_exact(role="fault_injector")` under a dollar cap."""

    def __init__(
        self,
        client: Any,
        *,
        model: str | None = None,
        max_spend_usd: float,
        assumed_cost_per_call_usd: float = 0.05,
        max_output_tokens: int = 4096,
        timeout_s: float = 1500.0,
        slots: int = 1,
    ) -> None:
        if max_spend_usd <= 0:
            raise ValueError("max_spend_usd must be positive")
        self.client = client
        self.model = ModelRef.parse(model or default_fault_model())
        self.max_spend_usd = float(max_spend_usd)
        self.assumed = float(assumed_cost_per_call_usd)
        self.max_output_tokens = max_output_tokens
        self.timeout_s = float(timeout_s)
        self.spent_usd = 0.0
        self.calls = 0
        self._lock = threading.Lock()
        # One role session per concurrent call: generations never share a session.
        self._free = list(range(max(1, slots)))
        self._slot_cv = threading.Condition(self._lock)

    def generate(self, target: TargetMethod, system: Sequence[str], user: str) -> FaultReply:
        with self._lock:
            if self.spent_usd + self.assumed > self.max_spend_usd:
                raise SpendCapReached(f"fault injection spend cap ${self.max_spend_usd:.2f} reached (spent ${self.spent_usd:.4f})")
            self.spent_usd += self.assumed  # reserve; settled below
            self.calls += 1
        # A failed call keeps its reserved (assumed) cost: the cap stays conservative.
        with self._slot_cv:
            while not self._free:
                self._slot_cv.wait()
            slot = self._free.pop()
        try:
            reply = self.client.generate_exact(
                role=FAULT_ROLE if slot == 0 else f"{FAULT_ROLE}_{slot}",
                model=self.model,
                system=list(system),
                messages=[{"role": "user", "text": user}],
                task_id=f"fault:{target.target_id}",
                purpose="fault_injection",
                max_output_tokens=self.max_output_tokens,
                timeout_s=self.timeout_s,
                # A text-only call: offered tools, the model sometimes answers with a tool call and no text.
                options={"evohNoTools": True},
            )
        finally:
            with self._slot_cv:
                self._free.append(slot)
                self._slot_cv.notify()
        cost = float(reply.cost) if reply.cost is not None else self.assumed
        with self._lock:
            self.spent_usd += cost - self.assumed
        return FaultReply(text=reply.text, model=reply.model, cost_usd=cost, replayed=bool(reply.replayed), latency_s=reply.latency_s)


# ── evaluation of one bug ─────────────────────────────────────────────────────

def test_file_for_class(module: str, cls: str) -> str:
    return f"{module}/src/test/java/{cls.replace('.', '/')}.java"


@dataclass(frozen=True)
class RemovalPlan:
    """Per test class: `method` level (names) or `class` level (whole file removed)."""

    classes: Mapping[str, Mapping[str, Any]]

    @property
    def files(self) -> tuple[str, ...]:
        return tuple(sorted(str(c["file"]) for c in self.classes.values()))


def plan_test_removal(tree: Path, failing: Sequence[str], *, module: str) -> tuple[RemovalPlan | None, str]:
    """Group failing test ids by top-level class and choose the removal level per class."""
    by_class: dict[str, set[str]] = {}
    nested: set[str] = set()
    for tid in failing:
        cls, _, meth = tid.partition("#")
        outer = cls.split("$", 1)[0]
        by_class.setdefault(outer, set()).add(meth)
        if "$" in cls or "[" in meth or "(" in meth:
            nested.add(outer)
    plan: dict[str, dict[str, Any]] = {}
    for cls, methods in sorted(by_class.items()):
        rel = test_file_for_class(module, cls)
        path = Path(tree) / rel
        if not path.is_file():
            return None, f"test source not found for {cls}"
        source = path.read_text(encoding="utf-8")
        level, reason = "method", ""
        if cls in nested:
            level, reason = "class", "nested_or_parameterized"
        else:
            new, removed, problems = remove_java_methods(source, methods)
            if problems:
                level, reason = "class", "; ".join(problems)
            elif count_test_methods(new) == 0:
                level, reason = "class", "no_test_left"
        plan[cls] = {"file": rel, "level": level, "methods": sorted(methods), "reason": reason}
    return RemovalPlan(plan), ""


def apply_test_removal(tree: Path, plan: RemovalPlan) -> None:
    for c in plan.classes.values():
        path = Path(tree) / str(c["file"])
        if c["level"] == "class":
            path.unlink()
        else:
            new, _, problems = remove_java_methods(path.read_text(encoding="utf-8"), c["methods"])
            if problems:  # pragma: no cover - checked by plan_test_removal
                raise RuntimeError(f"cannot remove {c['methods']} from {c['file']}: {problems}")
            path.write_text(new, encoding="utf-8")


def fault_task_id(target: TargetMethod, diff: str, *, repository: str) -> str:
    return f"{repository}-fault-" + hashlib.sha256(f"{target.target_id}|{diff}".encode()).hexdigest()[:10]


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" \t"))


def fuzzy_apply_method_diff(text: str, diff: str, start_line: int, end_line: int, *, margin: int = 5) -> str | None:
    """Apply a unified diff whose context lines may have wrong indentation.

    Each hunk must match exactly once (lines compared without surrounding whitespace) within the target
    method's lines plus `margin`. Context lines keep the file's text; added lines are re-indented by the
    indentation shift seen on the nearest preceding context or removed line. None if anything is ambiguous.
    """
    lines = text.split("\n")
    hunks: list[list[tuple[str, str]]] = []
    for ln in diff.splitlines():
        if ln.startswith(("--- ", "+++ ", "diff ", "index ")):
            continue
        if ln.startswith("@@"):
            hunks.append([])
            continue
        if not hunks:
            continue
        tag, body = (ln[:1], ln[1:]) if ln[:1] in (" ", "-", "+") else (" ", ln)
        hunks[-1].append((tag, body))
    shift = 0
    for hunk in hunks:
        old = [b for t, b in hunk if t in " -"]
        if not old or not any(t in "+-" for t, _ in hunk):
            return None
        lo = max(0, start_line - 1 - margin + shift)
        hi = min(len(lines), end_line + margin + shift)
        hits = [i for i in range(lo, hi - len(old) + 1) if all(lines[i + k].strip() == old[k].strip() for k in range(len(old)))]
        if len(hits) != 1:
            return None
        i = hits[0]
        new: list[str] = []
        oi = 0
        delta = 0
        for t, b in hunk:
            if t in " -":
                orig = lines[i + oi]
                if b.strip():
                    delta = _indent(orig) - _indent(b)
                if t == " ":
                    new.append(orig)
                oi += 1
            else:
                new.append((" " * delta + b) if delta >= 0 else b[min(-delta, _indent(b)):])
        lines[i:i + len(old)] = new
        shift += len(new) - len(old)
    return "\n".join(lines)


def _changes_inside(patch_text: str, target: "TargetMethod") -> bool:
    """Every changed line of the normalized patch is in the target file, within the method (allowing growth)."""
    from .t1_base import changed_line_map

    cmap = changed_line_map(patch_text)
    if set(cmap) - {target.file}:
        return False
    added = sum(1 for ln in patch_text.splitlines() if ln.startswith("+") and not ln.startswith("+++"))
    return all(target.start_line <= n <= target.end_line + added for n in cmap.get(target.file, ()))


def evaluate_fault(
    target: TargetMethod,
    parsed: ParsedFault,
    reply: FaultReply,
    *,
    head_tree: Path,
    head_sha: str,
    head_time: str,
    head_failing: Sequence[str],
    stripped: Sequence[str],
    out_root: Path,
    toolchain: JavaToolchain,
    recorder: SupplyRecorder | None,
    executor_model: ModelRef,
    module: str,
    repository: str,
    max_failing: int = 20,
    flake_reruns: int = 3,
    timeout_s: float = 300.0,
    full_timeout_s: float = 900.0,
    work_root: Path | None = None,
) -> dict[str, Any]:
    t0 = time.monotonic()
    task_id = fault_task_id(target, parsed.diff, repository=repository)
    synthetic_sha = hashlib.sha1(f"fault:{task_id}".encode()).hexdigest()
    gen_model = ModelRef.parse(reply.model) if "/" in reply.model else ModelRef("unknown", reply.model or "unknown")
    row: dict[str, Any] = {
        "source": SOURCE,
        "task_id": task_id,
        "target": target.target_id,
        "generator_model": reply.model,
        "generator_family": gen_model.family,
        "fault_version": FAULT_VERSION,
        "description": parsed.description,
    }

    def reject(stage: str, reason: str, detail: str = "", **extra: Any) -> dict[str, Any]:
        row.update(stage=stage, reason=reason, detail=detail[:400], wall_s=round(time.monotonic() - t0, 2), **extra)
        if recorder is not None:
            recorder.rejected(task_id, synthetic_sha, {"reason": reason, "detail": detail[:200], "message": f"source=fault_injection stage={stage}"}, row)
        return {**row, "outcome": "rejected"}

    if not parsed.ok:
        return reject("parse", "invalid_reply", ", ".join(parsed.problems))
    work = Path(tempfile.mkdtemp(prefix="evoh-fi-", dir=str(work_root) if work_root else None))
    try:
        bugged = clone_tree(head_tree, work / "bugged")
        ok, err = git_apply(bugged, parsed.diff)
        apply_args: tuple[str, ...] = ()
        if not ok:  # model-written hunk headers often miscount lines
            apply_args = ("--recount",)
            ok, err = git_apply(bugged, parsed.diff, extra_args=apply_args)
        apply_mode = "strict" if not apply_args else "recount"
        if not ok:  # model-written context often has shifted indentation
            fuzzy = fuzzy_apply_method_diff((bugged / target.file).read_text(encoding="utf-8"), parsed.diff,
                                            target.start_line, target.end_line)
            if fuzzy is not None:
                (bugged / target.file).write_text(fuzzy, encoding="utf-8")
                ok, apply_mode = True, "whitespace_tolerant"
        if not ok:
            return reject("apply", "diff_does_not_apply", err)
        changed = worktree_patch(bugged, None)
        if not changed.strip():
            return reject("apply", "no_change")
        if apply_mode == "whitespace_tolerant" and not _changes_inside(changed, target):
            return reject("apply", "outside_target_method")
        row["apply_mode"] = apply_mode
        settings = toolchain.maven_settings(module)
        full = run_maven(bugged, settings, ["test"], local_repo=work / "m2", test_classes=None, timeout_s=full_timeout_s)
        if full.timed_out:
            return reject("suite", "suite_timeout", f"{full.wall_seconds}s")
        if full.exit_code != 0:
            return reject("suite", "does_not_compile", extract_maven_failure_excerpt(full.output))
        failing = sorted(set(full.report.failing) - set(head_failing))
        row["failing_tests"] = len(failing)
        if not failing:
            return reject("suite", "no_test_fails")
        if len(failing) > max_failing:
            return reject("suite", "too_many_failures", f"{len(failing)} > {max_failing}")

        plan, why = plan_test_removal(head_tree, failing, module=module)
        if plan is None:
            return reject("removal", "removal_not_possible", why)
        start = clone_tree(head_tree, work / "start")
        ok_s, err_s = git_apply(start, changed)  # the bug as applied to `bugged`, in normalized form
        if not ok_s:  # pragma: no cover - same tree, same patch
            return reject("apply", "start_apply_failed", err_s)
        apply_test_removal(start, plan)
        solution = clone_tree(head_tree, work / "solution")
        apply_test_removal(solution, plan)
        ok_c, detail_c, fixes = ensure_test_compiles(start, settings, work_root=work_root)
        if not ok_c:
            return reject("removal", classify_start_failure(detail_c), detail_c)
        for fix in fixes:  # same test sources on both sides
            rel = fix.split(":", 1)[0]
            (solution / rel).write_bytes((start / rel).read_bytes())
        for tree in (start, solution):
            rebase_tree(tree)
        probe = clone_tree(start, work / "probe")
        for rel in plan.files:
            (probe / rel).parent.mkdir(parents=True, exist_ok=True)
            (probe / rel).write_bytes((head_tree / rel).read_bytes())
        ref_patch = worktree_patch(probe, list(plan.files))
        fix_patch = _production_diff(start, solution, target.file, work)
        shutil.rmtree(probe, ignore_errors=True)

        ref_classes = tuple(sorted(plan.classes))
        v = validate_states(
            start, solution, ref_patch,
            reference_classes=ref_classes, reference_files=plan.files, settings=settings,
            flake_reruns=flake_reruns, timeout_s=timeout_s, work_root=work_root,
        )
        if not v.ok:
            return reject("validation", v.reason, f"{v.detail} {v.message}".strip())
        start_base = precompute_t0_baseline(start, toolchain, module, work / "t0_baseline", work_root=work_root)
        visible = sorted(set(start_base["failing_tests"]) - set(head_failing))
        if visible:
            return reject("visible", "visible_tests_fail_on_start", f"{len(visible)}: {', '.join(visible[:5])}")

        commit = MinedCommit(
            task_id=task_id, repository=repository, commit_sha=synthetic_sha, parent_sha=head_sha, timestamp=head_time,
            subject=f"Fix a behavior regression in `{target.simple_class}.{target.method}`",
            main_files=(target.file,), test_files=plan.files, diff_lines=len([l for l in parsed.diff.splitlines() if l[:1] in "+-"]),
            patch_id=hashlib.sha1(parsed.diff.encode()).hexdigest(), normalized_diff_hash=hashlib.sha256(parsed.diff.encode()).hexdigest(),
            issue_refs=(), reverts_commit=None, touched_methods=(f"{target.file}#{target.method}",), commit_year=int(head_time[:4]),
        )
        kw = dict(failing_test_output=v.symptom_source, maven_module=module, hidden_test_methods=v.hidden_methods, workspace_root=v.start_root,
                  runtime=describe_toolchain(toolchain))
        easy = build_task_brief(commit, presentation="easy", **kw)
        hard = build_task_brief(commit, presentation="hard", **kw)
        summary = base_validation_summary(v, flake_reruns=flake_reruns, stripped=stripped)
        summary.update(
            source=SOURCE, stratum="fault_injection", fault_version=FAULT_VERSION, head_sha=head_sha,
            generator_model=reply.model, generator_family=gen_model.family, executor_family=executor_model.family,
            generator_cost_usd=reply.cost_usd, generator_replayed=reply.replayed,
            target=asdict(target), bug_description=parsed.description,
            removed_tests={c: dict(info) for c, info in plan.classes.items()},
            removed_unused_imports=fixes,
            removal_levels=sorted({str(i["level"]) for i in plan.classes.values()}),
            failing_on_bug=failing, visible_start_failures=visible, head_baseline_failures=list(head_failing),
            t0_baseline={k: start_base[k] for k in ("compile_status", "tests_status", "tests_run", "wall_seconds")},
            patch_id=commit.patch_id, touched_methods=list(commit.touched_methods),
            start_state="head_plus_fault_minus_failing_tests", reference_state="head_minus_failing_tests",
            hidden_test_files=list(plan.files),
        )
        task = write_bundle(
            out_root=out_root, task_id=task_id, repository=repository, commit_sha=synthetic_sha, parent_sha=head_sha,
            timestamp=head_time, start_tree=start, reference_patch=ref_patch, reference_test_files=plan.files,
            reference_test_classes=ref_classes, main_files=(target.file,), maven_module=module,
            brief_easy=easy, brief_hard=hard, parent_failure_excerpt=v.raw_excerpt, validation_summary=summary,
            hidden_extra={"fault.patch": parsed.diff, "reference_fix.patch": fix_patch},
        )
        shutil.copytree(work / "t0_baseline", Path(task.bundle_dir) / "t0_baseline", dirs_exist_ok=True)
        row.update(stage="validated", hidden_failing=len(v.hidden_failing), removal_levels=summary["removal_levels"], wall_s=round(time.monotonic() - t0, 2))
        if recorder is not None:
            recorder.validated(task, row)
        return {**row, "outcome": "validated"}
    except SpendCapReached:
        raise
    except Exception as exc:
        return reject("error", "supply_error", f"{type(exc).__name__}: {exc}")
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _production_diff(start: Path, solution: Path, rel: str, work: Path) -> str:
    """start -> solution diff of the bugged production file (the reference fix)."""
    probe = clone_tree(start, work / "fixprobe")
    try:
        (probe / rel).write_bytes((solution / rel).read_bytes())
        return worktree_patch(probe, [rel])
    finally:
        shutil.rmtree(probe, ignore_errors=True)


# ── supply run ────────────────────────────────────────────────────────────────

def _done_targets(log_path: Path) -> set[str]:
    if not Path(log_path).is_file():
        return set()
    out: set[str] = set()
    for line in Path(log_path).read_text(encoding="utf-8").splitlines():
        try:
            t = json.loads(line).get("target")
        except json.JSONDecodeError:
            continue
        if isinstance(t, str):
            out.add(t)
    return out


def run_fault_injection(
    generator: FaultGenerator,
    repo: Path,
    *,
    repository: str,
    module: str,
    library_name: str,
    out_root: Path,
    supply_dir: Path,
    targets: Sequence[TargetMethod] | None = None,
    limit: int = 40,
    seed: str = DEFAULT_SEED,
    executor_model: str | None = None,
    max_parallel: int = MAX_MAVEN_PARALLEL,
    max_failing: int = 20,
    flake_reruns: int = 3,
    timeout_s: float = 300.0,
    toolchain: JavaToolchain | None = None,
    work_root: Path | None = None,
    head_ref: str = "HEAD",
    evaluate: bool = True,
    progress: Callable[[str], None] | None = None,
    skip_done: bool = True,
    gen_parallel: int = 1,
    min_coverage: float = 0.0,
    per_file: int = 2,
    exclude: Callable[[TargetMethod], bool] | None = None,
) -> dict[str, Any]:
    """Generate one bug per target (sequential model calls), then evaluate bugs in parallel.

    `repository` names the tasks (`<repository>-fault-<hash>`) and their bundles; `module` is the Maven module whose
    production methods are targets; `library_name` is the library's name in the generator prompt. `exclude` drops
    targets (selected or given) before any model call; the summary then counts them (`excluded_targets`)."""
    t0 = time.monotonic()
    executor = ModelRef.parse(executor_model or default_executor_model())
    check_cross_family(generator.model, executor)
    say = progress or (lambda _m: None)
    repo = Path(repo).resolve()
    out_root = Path(out_root).resolve()
    supply_dir = Path(supply_dir).resolve()
    supply_dir.mkdir(parents=True, exist_ok=True)
    head_sha = resolve_sha(repo, head_ref)
    head_time = git(repo, "show", "-s", "--format=%cI", head_sha).strip()
    recorder = SupplyRecorder(out_root, supply_dir / "fault_candidates.jsonl")
    root = Path(tempfile.mkdtemp(prefix="evoh-fi-head-", dir=str(work_root) if work_root else None))
    rows: list[dict[str, Any]] = []
    generated: list[tuple[TargetMethod, ParsedFault, FaultReply]] = []
    chosen: list[TargetMethod] = []
    excluded_count = 0
    stopped = ""

    def _excluded(t: TargetMethod) -> bool:
        nonlocal excluded_count
        hit = bool(exclude is not None and exclude(t))
        excluded_count += hit
        return hit

    try:
        head_tree = root / "head"
        stripped = export_tree(repo, head_sha, head_tree)
        cov = None
        if targets is None and min_coverage > 0:
            tc0 = toolchain or discover_java_toolchain()
            cov = head_line_coverage(head_tree, tc0, module, root / "cov", cache_path=supply_dir / "head_coverage.json", head_sha=head_sha)
        chosen = list(targets) if targets is not None else select_target_methods(head_tree, module=module, seed=seed, limit=limit,
                                                                                coverage=cov, min_coverage=min_coverage,
                                                                                per_file=per_file,
                                                                                exclude=_excluded if exclude is not None else None)
        if targets is not None and exclude is not None:
            chosen = [t for t in chosen if not _excluded(t)]
        if skip_done:
            # Scaling up re-selects the same seeded prefix: never pay twice for a target already evaluated.
            done = _done_targets(supply_dir / "fault_candidates.jsonl")
            before = len(chosen)
            chosen = [t for t in chosen if t.target_id not in done]
            if before != len(chosen):
                say(f"skipping {before - len(chosen)} targets already in fault_candidates.jsonl")
        replies_log = supply_dir / "fault_replies.jsonl"
        log_lock = threading.Lock()
        cap_hit = threading.Event()

        def _gen(target: TargetMethod) -> tuple[TargetMethod, FaultReply | None, str]:
            if cap_hit.is_set():
                return target, None, "skipped: spend cap"
            system, user = build_fault_prompt(target, (head_tree / target.file).read_text(encoding="utf-8"), library_name=library_name)
            try:
                reply = generator.generate(target, system, user)
            except SpendCapReached as exc:
                cap_hit.set()
                return target, None, f"stopped: {exc}"
            except Exception as exc:  # one failed call (timeout, provider error) never ends the run
                return target, None, f"error: {type(exc).__name__}: {str(exc)[:200]}"
            if evaluate and reply.text.strip():  # keep every paid reply, even if evaluation later crashes
                with log_lock, replies_log.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps({"target": target.target_id, "model": reply.model, "cost_usd": reply.cost_usd,
                                         "replayed": reply.replayed, "text": reply.text}) + "\n")
            return target, reply, ""

        with ThreadPoolExecutor(max_workers=max(1, gen_parallel)) as gpool:
            for target, reply, err in gpool.map(_gen, chosen):
                if err.startswith("stopped: "):
                    stopped = stopped or err[len("stopped: "):]
                    say(err)
                    continue
                if err:
                    rows.append({"source": SOURCE, "target": target.target_id, "outcome": "no_reply", "stage": "generate", "error": err})
                    say(f"{target.target_id}: {err}")
                    continue
                if reply is None or not reply.text.strip():
                    rows.append({"source": SOURCE, "target": target.target_id, "outcome": "no_reply", "stage": "generate",
                                 "generator_model": reply.model if reply else ""})
                    continue
                say(f"{target.target_id}: generated (${reply.cost_usd or 0:.4f}, {reply.latency_s or 0:.0f}s)")
                generated.append((target, parse_fault_reply(reply.text, target), reply))
        if evaluate and generated:
            tc = toolchain or discover_java_toolchain()
            head_failing = precompute_t0_baseline(head_tree, tc, module, supply_dir / "head_baseline" / module, work_root=work_root)["failing_tests"]
            with ThreadPoolExecutor(max_workers=max(1, min(max_parallel, MAX_MAVEN_PARALLEL))) as pool:
                futs = [
                    pool.submit(
                        evaluate_fault, target, parsed, reply,
                        head_tree=head_tree, head_sha=head_sha, head_time=head_time, head_failing=head_failing,
                        stripped=stripped, out_root=out_root, toolchain=tc, recorder=recorder, executor_model=executor,
                        module=module, repository=repository, max_failing=max_failing, flake_reruns=flake_reruns,
                        timeout_s=timeout_s, work_root=work_root,
                    )
                    for target, parsed, reply in generated
                ]
                for fut in as_completed(futs):
                    r = fut.result()
                    rows.append(r)
                    say(f"{r.get('task_id', r.get('target'))}: {r.get('outcome')} {r.get('stage', '')} {r.get('reason', '')} {r.get('detail', '')}"[:240])
    finally:
        shutil.rmtree(root, ignore_errors=True)
    reasons: dict[str, int] = {}
    for r in rows:
        if r.get("outcome") == "rejected":
            k = f"{r.get('stage')}:{r.get('reason')}"
            reasons[k] = reasons.get(k, 0) + 1
    summary = {
        "generator_model": generator.model.canonical,
        "generator_family": generator.model.family,
        "executor_family": executor.family,
        "targets": len(chosen),
        "generated": len(generated),
        "no_reply": sum(1 for r in rows if r.get("outcome") == "no_reply"),
        "validated": sum(1 for r in rows if r.get("outcome") == "validated"),
        "rejected": sum(1 for r in rows if r.get("outcome") == "rejected"),
        "rejected_by_reason": dict(sorted(reasons.items())),
        "spent_usd": round(float(getattr(generator, "spent_usd", 0.0)), 4),
        "stopped": stopped,
        "head_sha": head_sha,
        "wall_s": round(time.monotonic() - t0, 1),
        "fault_version": FAULT_VERSION,
        "evaluated": evaluate,
    }
    if exclude is not None:
        summary["excluded_targets"] = excluded_count
    name = "fault_summary.json" if evaluate else "fault_dryrun_summary.json"
    (supply_dir / name).write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary


def main(argv: Sequence[str] | None = None) -> int:
    from .study_spec import config_from_args, toolchain_from_config
    from .supply_common import add_supply_args

    ap = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    add_supply_args(ap)
    ap.add_argument("--library-name", required=True, help="the library's name in the generator prompt")
    ap.add_argument("--limit", type=int, default=40)
    ap.add_argument("--seed", default=DEFAULT_SEED)
    ap.add_argument("--model", default=None, help=f"generator model (default: the configuration's `{GENERATOR_CONFIG_ROLE}` role)")
    ap.add_argument("--scripted", type=Path, default=None, help="JSON object: target_id -> reply text (replay)")
    ap.add_argument("--live", action="store_true", help="call the model through a private OpenCode gateway (spends money)")
    ap.add_argument("--max-spend", type=float, default=0.0, help="dollar cap for --live (required)")
    ap.add_argument("--parallel", type=int, default=MAX_MAVEN_PARALLEL)
    ap.add_argument("--work-root", type=Path, default=None)
    ap.add_argument("--gen-parallel", type=int, default=4, help="concurrent model calls (each on its own role session)")
    ap.add_argument("--no-skip-done", action="store_true", help="re-evaluate targets already in fault_candidates.jsonl")
    ap.add_argument("--per-file", type=int, default=2, help="at most this many target methods per source file")
    ap.add_argument("--min-coverage", type=float, default=0.0,
                    help="only target methods whose executable lines are at least this share covered at HEAD (JaCoCo)")
    args = ap.parse_args(argv)
    cfg = config_from_args(args)
    model = args.model or default_fault_model(cfg)
    say = lambda m: print(m, flush=True)  # noqa: E731
    common = dict(repository=args.repo_name, module=args.module, library_name=args.library_name, out_root=args.out,
                  supply_dir=args.supply_dir, limit=args.limit, seed=args.seed, executor_model=default_executor_model(cfg),
                  work_root=args.work_root, progress=say)
    if args.scripted:
        replies = json.loads(args.scripted.read_text(encoding="utf-8"))
        gen: FaultGenerator = ScriptedFaultGenerator(lambda t, _u: str(replies.get(t.target_id, "")), model=model)
        res = run_fault_injection(gen, args.repo, max_parallel=args.parallel, skip_done=not args.no_skip_done,
                                  min_coverage=args.min_coverage, per_file=args.per_file, toolchain=toolchain_from_config(cfg), **common)
    elif args.live:
        if args.max_spend <= 0:
            ap.error("--live requires --max-spend > 0")
        from .gateway import OpenCodeGatewayService

        # Gateway state holds the seeded provider credential: keep it out of the repository.
        from .paths import tmp_root

        scratch = tmp_root(cfg)
        scratch.mkdir(parents=True, exist_ok=True)
        role_root = Path(tempfile.mkdtemp(prefix="evoh-fi-gateway-", dir=scratch))
        try:
            with OpenCodeGatewayService(
                workspace_dir=role_root / "ws",
                state_root=role_root / "state",
                model=ModelRef.parse(model),
                plugin_mode="record",
                seed_copilot=True,
                extra_permissions=(
                    {"action": "shell", "resource": "*", "effect": "deny"},
                    {"action": "edit", "resource": "*", "effect": "deny"},
                ),
            ) as client:
                gen = GatewayFaultGenerator(client, model=model, max_spend_usd=args.max_spend, slots=args.gen_parallel,
                                            assumed_cost_per_call_usd=0.25)
                res = run_fault_injection(gen, args.repo, max_parallel=args.parallel, gen_parallel=args.gen_parallel,
                                          min_coverage=args.min_coverage, per_file=args.per_file,
                                          toolchain=toolchain_from_config(cfg), **common)
        finally:
            shutil.rmtree(role_root, ignore_errors=True)
    else:
        gen = DryRunFaultGenerator(Path(args.supply_dir) / "fault_prompts", model=model)
        res = run_fault_injection(gen, args.repo, evaluate=False, **common)
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

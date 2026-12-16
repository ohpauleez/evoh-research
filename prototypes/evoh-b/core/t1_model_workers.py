"""Model-backed and probe-based P3 T1 workers (full-p-plan §5.1): test-writer, reviewer, symptom probe, spec-checker.

Model calls go through a `ModelFn` (system, user) -> (text, cost_usd), i.e. an OpenCode role session in
live use and a scripted function in tests. Model output is never trusted as evidence by itself:

- **test-writer**: a generated test is used only if it compiles, a bug test fails on the base and
  passes on the candidate, a preservation test passes on the base, and the class kills at least one
  mutant on the changed lines (PIT through `PitChangedLinesWorker`). Invalid tests are recorded, not used.
  A valid preservation test failing on the candidate is a regression signal.
- **test-writer, start-state mode** (`StartStatePreservationWriter`, `write_entry_point_reproduction`):
  candidate-independent tests written from the brief and the start-state sources only, before any
  candidate exists (evoh-b §B-1); preservation methods are kept only if they pass on the base.
- **reviewer**: a cross-family model (it must not share a family with the author or selector);
  findings carry `path:line` pointers that are checked against the candidate's changed lines.
- **symptom probe**: per-task probes (written once, validated on the start state) scored per candidate.
- **spec-checker**: JML weakening detection, plus OpenJML ESC where a binary is configured; applicable
  only where changed files carry JML.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
import os
from pathlib import Path
import re
import shutil
import time
from typing import Any, Callable, Mapping, Sequence

from .config import ModelRef
from .lang_profiles import DEFAULT_PROFILE, LangProfile, TestHints, load_profile
from .records import SignalStatus
from .kernel_sandbox import run_untrusted, tool_env
from .signals import copy_workspace, run_maven, write_plain_file
from .t1_base import Dispatch, T1Context, T1Result, WorkerKind, changed_line_map, java_class_of_source, make_t1_signal

ModelFn = Callable[[str, str], tuple[str, float]]

GEN_CLASS = "EvohGenTest"
MAX_SOURCE_CHARS = 16_000
MAX_DIFF_CHARS = 12_000


# The test-writer prompts take the test framework, assertion APIs and compiler strictness from the task's
# language/repository profile (`core/lang_profiles.py` `[tests]`, refined by detection over the repository's
# public build files and by task metadata `test_hints`); the module constants are the java-maven defaults.


def _profile_hints(profile: LangProfile | str | None = None) -> TestHints:
    prof = profile if isinstance(profile, LangProfile) else load_profile(profile or DEFAULT_PROFILE)
    return prof.tests


def workspace_test_hints(workspace: Path | None, module: str | None = None, *, profile: LangProfile | str | None = None,
                         meta: Mapping[str, Any] | None = None) -> TestHints:
    """The test hints for a task workspace (profile defaults, detection over its build files, task metadata)."""
    prof = profile if isinstance(profile, LangProfile) else load_profile(profile or DEFAULT_PROFILE)
    return prof.test_hints(workspace=workspace, module=module, meta=meta)


def _lang(h: TestHints) -> str:
    return f"a {h.language_name} repository" if h.language_name else "a repository"


def _apis(h: TestHints) -> str:
    return f" ({h.apis_text})" if h.apis_text else ""


def _fence_text(h: TestHints) -> str:
    return f"```{h.code_fence}" if h.code_fence else "```"


def generated_test_system(hints: TestHints | None = None) -> str:
    h = hints or _profile_hints()
    return (
        f"You write ONE {h.framework_text} test class for {_lang(h)} change. Methods named `bug_*` reproduce the "
        "reported failure: they must FAIL on the code before the change and PASS after it. Methods named `keep_*` "
        "pin existing behaviour the change must not alter: they must PASS before and after. Use only APIs that exist "
        f"in the given sources{_apis(h)}. Write 1-3 bug_ methods and 2-4 keep_ methods. {h.strictness_text}"
        f"Reply with a single {_fence_text(h)} fenced block containing the full class, declared in the package given, "
        "named exactly as given."
    )


def review_system(language_name: str = "") -> str:
    who = f"an independent {language_name} code reviewer" if language_name else "an independent code reviewer"
    return (
        f"You are {who} from a different model family than the author. Review the patch "
        "for behavioural regressions, API or binary-compatibility breaks, missed edge cases and test weakening. "
        "Report each finding on its own line as `FINDING: <high|medium|low> <path>:<line> — <description>` using "
        "paths and new-file line numbers from the diff. End with `VERDICT: APPROVE` or `VERDICT: CONCERNS`."
    )


TEST_WRITER_SYSTEM = generated_test_system()
REVIEW_SYSTEM = review_system(_profile_hints().language_name)


def _changed_sources(ctx: T1Context) -> str:
    parts: list[str] = []
    total = 0
    for rel in ctx.changed_main_files:
        p = Path(ctx.candidate_workspace) / rel
        if not p.is_file():
            continue
        text = p.read_text(encoding="utf-8", errors="replace")
        chunk = f"// FILE {rel}\n{text}"
        if total + len(chunk) > MAX_SOURCE_CHARS:
            chunk = chunk[: max(0, MAX_SOURCE_CHARS - total)]
        parts.append(chunk)
        total += len(chunk)
        if total >= MAX_SOURCE_CHARS:
            break
    return "\n\n".join(parts)


def _module_dir(ws: Path, ctx: T1Context) -> Path:
    return ws / ctx.maven_module if ctx.maven_module else ws


def ignore_methods(code: str, methods: Sequence[str]) -> str:
    """Mark the named test methods ignored: JUnit 4 `@Ignore`, or `@Disabled` for a JUnit 5 class (imported, as Error
    Prone flags qualified names)."""
    if not methods:
        return code
    jupiter = re.search(r"^import\s+(?:static\s+)?org\.junit\.jupiter\.", code, re.M) is not None
    ann, imp = ("Disabled", "org.junit.jupiter.api.Disabled") if jupiter else ("Ignore", "org.junit.Ignore")
    for m in methods:
        code = re.sub(rf"(@(?:org\.junit\.(?:jupiter\.api\.)?)?Test\b)(?=[^{{;]*?\bvoid\s+{re.escape(m)}\s*\()",
                      rf'@{ann}("evoh mutant gate") \1', code, count=1)
    if not re.search(rf"^import\s+{re.escape(imp)}\s*;", code, re.M):
        code = re.sub(r"^(package\s+[\w.]+\s*;)", rf"\1\n\nimport {imp};", code, count=1, flags=re.M)
    return code


class TestWriterWorker:
    """Generates reproduction and preservation tests and keeps only those that pass the validity gates."""

    __test__ = False  # not a pytest class
    name = "test_writer"
    version = "1.0"
    kind = WorkerKind.MODEL
    dispatch = Dispatch.PURCHASABLE

    def __init__(self, model_fn: ModelFn, *, model: str, pit_worker: Any | None = None, timeout_s: float = 600.0,
                 attempts: int = 2, hints: TestHints | None = None, profile: LangProfile | str | None = None) -> None:
        self.model_fn = model_fn
        self.model = model
        self.attempts = max(1, attempts)
        self.pit_worker = pit_worker
        self.timeout_s = timeout_s
        self.hints = hints  # None: the profile's hints, detected over the task's start workspace
        self.profile = profile

    def applicable(self, ctx: T1Context) -> bool:
        return bool(ctx.changed_main_files) and bool(ctx.brief_text.strip())

    def _package(self, ctx: T1Context) -> str:
        fq = java_class_of_source(ctx.changed_main_files[0]) or ""
        return fq.rsplit(".", 1)[0] if "." in fq else ""

    def _run_on(self, ctx: T1Context, workspace: Path, code: str, dest: Path) -> dict[str, Any]:
        ws = copy_workspace(workspace, dest, include_git=False)
        pkg = self._package(ctx)
        test_path = _module_dir(ws, ctx) / "src" / "test" / "java" / Path(*pkg.split(".")) / f"{GEN_CLASS}.java"
        write_plain_file(ws, test_path.relative_to(ws).as_posix(), code)
        run = run_maven(ws, ctx.toolchain.maven_settings(ctx.maven_module), ["test"], local_repo=dest.parent / f"{dest.name}.m2",
                        test_classes=[f"{pkg}.{GEN_CLASS}"], timeout_s=self.timeout_s, log_path=dest.parent / f"{dest.name}.log")
        rep = run.report.restricted_to([f"{pkg}.{GEN_CLASS}"])
        errors = [ln.strip()[:240] for ln in run.output.splitlines()
                  if GEN_CLASS in ln and ("[ERROR]" in ln or "[WARNING]" in ln)][:6]
        return {"ws": ws, "compiled": rep.tests_run > 0, "ids": sorted(rep.test_ids), "failing": set(rep.failing),
                "test_path": test_path.relative_to(ws).as_posix(), "errors": errors, "timed_out": run.timed_out}

    def run(self, ctx: T1Context) -> T1Result:
        t0 = time.monotonic()
        pkg = self._package(ctx)
        user = (f"Package: {pkg}\nClass name: {GEN_CLASS}\n\n# Reported problem\n{ctx.brief_text[:4000]}\n\n"
                f"# Change under test (diff)\n```diff\n{ctx.diff_text[:MAX_DIFF_CHARS]}\n```\n\n# Changed sources (after the change)\n{_changed_sources(ctx)}")
        work = ctx.work_dir / "test_writer"
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir(parents=True)
        hints = self.hints or workspace_test_hints(Path(ctx.base_workspace), ctx.maven_module, profile=self.profile)
        system = generated_test_system(hints)
        cost = 0.0
        for attempt in range(1, self.attempts + 1):
            text, c = self.model_fn(system, user)
            cost += float(c)
            code = _extract_code(text, hints.code_fence)
            (work / f"{GEN_CLASS}.attempt{attempt}.java").write_text(code + "\n", encoding="utf-8")
            if f"class {GEN_CLASS}" not in code:
                return self._result(ctx, t0, cost, [], "no test class in the reply", SignalStatus.INCONCLUSIVE)
            base = self._run_on(ctx, Path(ctx.base_workspace), code, work / f"base{attempt}")
            if base["compiled"] or base["timed_out"] or not base["errors"]:
                break
            # One repair round with the compiler's complaints (the base state compiles iff the test does).
            user += (f"\n\n# Your previous class did not compile\n{_fence_text(hints)}\n{code[:6000]}\n```\nCompiler output:\n"
                     + "\n".join(base["errors"]) + "\nReturn the corrected full class.")
        cand = self._run_on(ctx, Path(ctx.candidate_workspace), code, work / "cand")
        killed: int | None = None
        on_changed: int | None = None
        pit_note = "not run"
        cand_passing = [t.split("#", 1)[-1] for t in cand["ids"] if t not in cand["failing"]]
        if cand["compiled"] and cand_passing and self.pit_worker is not None:
            # PIT needs a green suite: methods failing on the candidate are ignored for the mutant gate, and
            # PIT sees only the generated class (never the executor's own tests).
            failing = sorted({t.split("#", 1)[-1] for t in cand["failing"]})
            # The copy is where sandboxed code just ran: never write through a link it planted.
            write_plain_file(Path(cand["ws"]), cand["test_path"], ignore_methods(code, failing))
            pit_ctx = replace(ctx, candidate_workspace=cand["ws"], changed_files=(*ctx.changed_main_files, cand["test_path"]),
                              work_dir=work / "pit", run_id=f"{ctx.run_id}:gen")
            pit = self.pit_worker.run(pit_ctx)
            pit_note = f"{pit.status}: {pit.detail or '; '.join(x.summary for x in pit.signals)}"[:400]
            for sig in pit.signals:
                for f in sig.findings:
                    if isinstance(f.get("killed"), int):
                        killed = (killed or 0) + int(f["killed"])
                    if isinstance(f.get("on_changed_lines"), int):
                        on_changed = (on_changed or 0) + int(f["on_changed_lines"])
        # The plan's gate needs >= 1 killed mutant on the changed lines. When PIT finds no mutant there at
        # all (e.g. a changed constant initializer), the gate cannot be applied: recorded, not failed.
        if killed is not None and killed >= 1:
            gate = "killed"
        elif on_changed == 0:
            gate = "no_mutants_on_changed_lines"
        elif killed == 0:
            gate = "none_killed"
        else:
            gate = "not_run"
        tests = []
        for tid in sorted(set(base["ids"]) | set(cand["ids"])):
            method = tid.split("#", 1)[-1]
            low = method.lower()
            # `bug_x`, `bugX`, `keep_x` and `keepX` all count (models do not always keep the underscore).
            mode = "bug_repro" if low.startswith("bug") else "preservation" if low.startswith("keep") else "other"
            base_pass = tid in base["ids"] and tid not in base["failing"]
            cand_pass = tid in cand["ids"] and tid not in cand["failing"]
            compiled = base["compiled"] and cand["compiled"]
            if mode == "bug_repro":
                behaviour = compiled and not base_pass and cand_pass
            elif mode == "preservation":
                behaviour = compiled and base_pass
            else:
                behaviour = False
            valid_strict = behaviour and gate == "killed"
            valid = behaviour and gate in ("killed", "no_mutants_on_changed_lines")
            tests.append({"test": method, "mode": mode, "compiles": compiled, "base_passed": base_pass, "candidate_passed": cand_pass,
                          "mutants_killed": killed, "mutant_gate": gate, "valid": valid, "valid_strict": valid_strict})
        if not base["compiled"] or not cand["compiled"]:
            where = [n for n, r in (("base", base), ("candidate", cand)) if not r["compiled"]]
            tests.append({"test": GEN_CLASS, "mode": "compile", "compiles": False, "failed_on": where,
                          "errors": (base if not base["compiled"] else cand)["errors"],
                          "timed_out": base["timed_out"] or cand["timed_out"], "valid": False})
        tests.append({"test": "(mutant gate)", "mode": "pit", "mutants_killed": killed, "mutants_on_changed_lines": on_changed,
                      "mutant_gate": gate, "pit": pit_note, "valid": False})
        valid = [t for t in tests if t["valid"]]
        broken_keep = [t for t in valid if t["mode"] == "preservation" and not t["candidate_passed"]]
        if not valid:
            status = SignalStatus.INCONCLUSIVE
        elif broken_keep:
            status = SignalStatus.FAILED
        else:
            status = SignalStatus.PASSED
        n_methods = sum(1 for t in tests if t["mode"] not in ("compile", "pit"))
        strict = sum(1 for t in tests if t.get("valid_strict"))
        summary = (f"{len(valid)}/{n_methods} generated tests valid ({strict} under the strict mutant gate; gate: {gate}); "
                   f"{len(broken_keep)} preservation failures"
                   + ("; generated class did not compile" if any(t["mode"] == "compile" for t in tests) else ""))
        return self._result(ctx, t0, cost, tests, summary, status)

    def _result(self, ctx: T1Context, t0: float, cost: float, tests: list[dict[str, Any]], summary: str, status: SignalStatus) -> T1Result:
        sig = make_t1_signal(ctx, producer=f"test-writer:{self.model}", producer_version=self.version, signal_kind="generated_tests",
                             status=status, command="model + mvn test + PIT", config={"model": self.model, "gen": GEN_CLASS},
                             coverage="generated", findings=tests, summary=summary,
                             raw_log_path=ctx.work_dir / "test_writer")
        return T1Result(self.name, "ok", (sig,), round(time.monotonic() - t0, 1), float(cost), summary)


# ── Start-state mode: candidate-independent tests (evoh-b §B-1) ───────────────────────────────

def start_state_preservation_system(hints: TestHints | None = None) -> str:
    h = hints or _profile_hints()
    return (
        f"You write ONE {h.framework_text} test class that pins the CURRENT behaviour of {_lang(h)} at its start state, "
        "before anyone changes it. No change exists yet and you will not see one. Every test method is named `keep_*` "
        "and must PASS on the code exactly as given. Pin behaviour of the named API that a correct fix for the reported "
        "problem must NOT change: other inputs, other overloads and ordinary cases next to the reported one. Do not test "
        "the reported failing behaviour itself, and assert only what you can read off the given sources. Use only APIs "
        f"that exist in the given sources{_apis(h)}. Write 3-6 keep_ methods. {h.strictness_text}"
        f"Reply with a single {_fence_text(h)} fenced block containing the full class, declared in the package given, "
        "named exactly as given."
    )


def entry_point_repro_system(hints: TestHints | None = None) -> str:
    h = hints or _profile_hints()
    return (
        f"You write ONE {h.framework_text} test class that reproduces a reported failure through ONE given entry point of "
        f"{_lang(h)} at its start state. No fix exists yet. The test must FAIL on the code as given with the reported "
        "symptom (the same exception type, values and message, or the same compiler diagnostic) and PASS once the defect "
        "is fixed for this entry point. Call the given entry point directly. Assert the behaviour the report implies was "
        "expected (for example isNotEqualTo or assertThrows with the expected exception type); never assert the failure "
        "text itself and never use fail(...). Use only APIs that exist in the given sources"
        f"{_apis(h)}. {h.strictness_text}Reply with a single {_fence_text(h)} fenced block containing the full class, "
        "declared in the package given, named exactly as given."
    )


START_STATE_PRESERVATION_SYSTEM = start_state_preservation_system()
ENTRY_POINT_REPRO_SYSTEM = entry_point_repro_system()


def _extract_code(text: str, fence: str = "java") -> str:
    """The first fenced block in the profile's fence language, else the first fenced block, else the reply."""
    m = re.search(rf"```{re.escape(fence)}\s*\n(.*?)```", text, re.S) if fence else None
    m = m or re.search(r"```[\w+-]*\s*\n(.*?)```", text, re.S)
    return (m.group(1) if m else text).strip()


def _extract_java(text: str) -> str:
    return _extract_code(text, "java")


def _with_class_name(code: str, package: str, class_name: str) -> str:
    """Force the declared package and the public class name (models sometimes rename the class)."""
    code = re.sub(r"^\s*package\s+[\w.]+\s*;", f"package {package};", code, count=1, flags=re.M) if package else code
    if package and not re.search(r"^\s*package\s+[\w.]+\s*;", code, re.M):
        code = f"package {package};\n\n{code}"
    return re.sub(r"(\bpublic\s+(?:final\s+)?class\s+)\w+", rf"\g<1>{class_name}", code, count=1)


def test_source_rel_path(maven_module: str | None, package: str, class_name: str) -> str:
    base = Path(maven_module) if maven_module else Path()
    return (base / "src" / "test" / "java" / Path(*package.split(".")) / f"{class_name}.java").as_posix()


def run_class_on_workspace(
    workspace: Path, *, maven_module: str | None, toolchain: Any, package: str, class_name: str, code: str, dest: Path,
    timeout_s: float = 600.0,
) -> dict[str, Any]:
    """Compile and run one generated class on a copy of `workspace` (its own tests untouched)."""
    ws = copy_workspace(workspace, dest, include_git=False)
    rel = test_source_rel_path(maven_module, package, class_name)
    write_plain_file(ws, rel, code)
    fqn = f"{package}.{class_name}" if package else class_name
    run = run_maven(ws, toolchain.maven_settings(maven_module), ["test"], local_repo=dest.parent / f"{dest.name}.m2",
                    test_classes=[fqn], timeout_s=timeout_s, log_path=dest.parent / f"{dest.name}.log")
    rep = run.report.restricted_to([fqn])
    errors = [ln.strip()[:240] for ln in run.output.splitlines() if class_name in ln and ("[ERROR]" in ln or "[WARNING]" in ln)][:6]
    return {"ws": ws, "compiled": rep.tests_run > 0, "ids": sorted(rep.test_ids), "failing": set(rep.failing),
            "skipped": set(rep.skipped), "test_path": rel, "errors": errors, "timed_out": run.timed_out}


@dataclass
class StartStateTests:
    """A validated start-state preservation class: methods that pass on the base are kept, others @Ignore'd."""

    class_fqn: str
    rel_path: str
    code: str  # final source: invalid methods marked @Ignore
    valid_methods: tuple[str, ...]
    invalid_methods: tuple[str, ...]
    compile_errors: tuple[str, ...] = ()
    attempts: int = 0
    cost_usd: float = 0.0
    model: str = ""

    @property
    def valid(self) -> bool:
        return bool(self.valid_methods)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class StartStatePreservationWriter:
    """The test-writer in START-STATE mode (Luna): preservation tests written from the brief and the start-state
    sources only, before any candidate exists. A method is kept only if it PASSES on the base."""

    __test__ = False
    name = "test_writer.start_state"
    version = "1.0"
    kind = WorkerKind.MODEL

    def __init__(self, model_fn: ModelFn, *, model: str, timeout_s: float = 600.0, attempts: int = 2,
                 class_name: str = "EvohKeepTest", hints: TestHints | None = None,
                 profile: LangProfile | str | None = None) -> None:
        self.model_fn = model_fn
        self.model = model
        self.timeout_s = timeout_s
        self.attempts = max(1, attempts)
        self.class_name = class_name
        self.hints = hints  # None: the profile's hints, detected over the task workspace
        self.profile = profile

    def write(self, *, task_workspace: Path, maven_module: str | None, toolchain: Any, brief: str,
              api_sources: Mapping[str, str], package: str, work_dir: Path) -> StartStateTests:
        work = Path(work_dir)
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir(parents=True)
        sources, total = [], 0
        for rel, text in sorted(api_sources.items()):
            chunk = f"// FILE {rel}\n{text}"[: max(0, MAX_SOURCE_CHARS - total)]
            sources.append(chunk)
            total += len(chunk)
        user = (f"Package: {package}\nClass name: {self.class_name}\n\n# Reported problem (the code below is BEFORE any fix)\n"
                f"{brief[:4000]}\n\n# Start-state sources of the named API\n" + "\n\n".join(sources))
        cost, code, base = 0.0, "", None
        attempts = 0
        hints = self.hints or workspace_test_hints(Path(task_workspace), maven_module, profile=self.profile)
        system = start_state_preservation_system(hints)
        for attempt in range(1, self.attempts + 1):
            attempts = attempt
            text, c = self.model_fn(system, user)
            cost += float(c)
            code = _with_class_name(_extract_code(text, hints.code_fence), package, self.class_name)
            (work / f"{self.class_name}.attempt{attempt}.java").write_text(code + "\n", encoding="utf-8")
            if f"class {self.class_name}" not in code:
                continue
            base = run_class_on_workspace(Path(task_workspace), maven_module=maven_module, toolchain=toolchain, package=package,
                                          class_name=self.class_name, code=code, dest=work / f"base{attempt}", timeout_s=self.timeout_s)
            if base["compiled"] or base["timed_out"] or not base["errors"]:
                break
            user += (f"\n\n# Your previous class did not compile\n{_fence_text(hints)}\n{code[:6000]}\n```\nCompiler output:\n"
                     + "\n".join(base["errors"]) + "\nReturn the corrected full class.")
        fqn = f"{package}.{self.class_name}" if package else self.class_name
        rel = test_source_rel_path(maven_module, package, self.class_name)
        if base is None or not base["compiled"]:
            return StartStateTests(fqn, rel, code, (), (), tuple(base["errors"]) if base else ("no test class in the reply",),
                                   attempts, round(cost, 6), self.model)
        valid: list[str] = []
        invalid: list[str] = []
        for tid in base["ids"]:
            method = tid.split("#", 1)[-1]
            ok = method.lower().startswith("keep") and tid not in base["failing"] and tid not in base["skipped"]
            (valid if ok else invalid).append(method)
        final = ignore_methods(code, sorted(set(invalid))) if invalid else code
        return StartStateTests(fqn, rel, final, tuple(sorted(set(valid))), tuple(sorted(set(invalid))), (), attempts,
                               round(cost, 6), self.model)


def write_entry_point_reproduction(
    model_fn: ModelFn, *, brief: str, entry_point: Mapping[str, Any], api_source: str, package: str, class_name: str,
    example_probe: str | None = None, hints: TestHints | None = None, task_workspace: Path | None = None,
    maven_module: str | None = None, profile: LangProfile | str | None = None,
) -> tuple[str, float]:
    """One reproduction class for one entry point; validated on the start state by the caller. The test hints are
    `hints`, else the profile's (detected over `task_workspace` when given)."""
    hints = hints or workspace_test_hints(Path(task_workspace) if task_workspace is not None else None, maven_module,
                                          profile=profile)
    ep = entry_point
    sig = f"{'static ' if ep.get('is_static') else ''}{ep.get('class_name')}.{ep.get('method_name')}({ep.get('params', '')})"
    user = (f"Package: {package}\nClass name: {class_name}\n\n# Reported problem (the code below is BEFORE any fix)\n{brief[:4000]}\n\n"
            f"# Entry point to reproduce it through\n{sig}  ({ep.get('relation', 'target')}"
            + (f", delegates to {ep.get('delegates_to')}" if ep.get("delegates_to") else "") + f"; {ep.get('file_path')}:{ep.get('line')})\n\n"
            f"# Start-state source of {ep.get('class_name')}\n{api_source[:MAX_SOURCE_CHARS]}\n")
    if example_probe:
        user += f"\n# A validated reproduction through another entry point (style reference)\n{_fence_text(hints)}\n{example_probe[:4000]}\n```\n"
    text, cost = model_fn(entry_point_repro_system(hints), user)
    return _with_class_name(_extract_code(text, hints.code_fence), package, class_name), float(cost)


class ReviewerT1Worker:
    """Cross-family review with checked `path:line` pointers."""

    name = "reviewer"
    version = "1.0"
    kind = WorkerKind.MODEL
    dispatch = Dispatch.PURCHASABLE

    def __init__(self, model_fn: ModelFn, *, reviewer: str, author: str, selector: str,
                 profile: LangProfile | str | None = None) -> None:
        r, a, s = ModelRef.parse(reviewer), ModelRef.parse(author), ModelRef.parse(selector)
        if r.family in (a.family, s.family):
            raise ValueError(f"reviewer {reviewer} shares a model family with the author or selector (design §12.4)")
        self.model_fn = model_fn
        self.reviewer = reviewer
        self.system = review_system(_profile_hints(profile).language_name)

    def applicable(self, ctx: T1Context) -> bool:
        return bool(ctx.diff_text.strip())

    def run(self, ctx: T1Context) -> T1Result:
        t0 = time.monotonic()
        user = f"# Task\n{ctx.brief_text[:3000]}\n\n# Patch\n```diff\n{ctx.diff_text[:MAX_DIFF_CHARS]}\n```"
        text, cost = self.model_fn(self.system, user)
        lines = changed_line_map(ctx.diff_text)
        findings = []
        for m in re.finditer(r"^FINDING:\s*(high|medium|low)\s+(\S+?):(\d+)\s*[—-]\s*(.+)$", text, re.M | re.I):
            path, line = m.group(2), int(m.group(3))
            near = any(abs(line - n) <= 3 for n in lines.get(path, ()))
            findings.append({"severity": m.group(1).lower(), "pointer": f"{path}:{line}", "pointer_valid": path in lines,
                             "near_change": near, "text": m.group(4).strip()[:300]})
        concerns = "VERDICT: CONCERNS" in text.upper()
        status = SignalStatus.FAILED if concerns else SignalStatus.PASSED if "VERDICT: APPROVE" in text.upper() else SignalStatus.INCONCLUSIVE
        summary = f"verdict={'concerns' if concerns else 'approve' if status == SignalStatus.PASSED else 'none'}; {len(findings)} findings"
        sig = make_t1_signal(ctx, producer=f"reviewer:{self.reviewer}", producer_version=self.version, signal_kind="cross_family_review",
                             status=status, command="review", config={"model": self.reviewer}, coverage="candidate_diff",
                             findings=findings, summary=summary)
        return T1Result(self.name, "ok", (sig,), round(time.monotonic() - t0, 1), float(cost), summary)


class SymptomProbeWorker:
    """Scores the candidate with the task's validated symptom probes (pass fraction)."""

    name = "symptom_probe"
    version = "1.0"
    kind = WorkerKind.DETERMINISTIC
    dispatch = Dispatch.ALWAYS

    def __init__(self, probes_for: Callable[[T1Context], tuple[Any, Any] | None]) -> None:
        self.probes_for = probes_for  # ctx -> (PreparedJavaTask, ProbeSet) or None

    def applicable(self, ctx: T1Context) -> bool:
        got = self.probes_for(ctx)
        return got is not None and bool(got[1].scoring_readings())

    def run(self, ctx: T1Context) -> T1Result:
        from .symptom_probe import evaluate_candidates

        t0 = time.monotonic()
        got = self.probes_for(ctx)
        assert got is not None
        task, probes = got
        scores = evaluate_candidates(task, probes, {"cand": Path(ctx.candidate_workspace)}, toolchain=ctx.toolchain,
                                     log_dir=ctx.work_dir / "probe_logs").get("cand", {})
        n = int(scores.get("n") or 0)
        passed = int(scores.get("passed") or 0)
        status = SignalStatus.INCONCLUSIVE if n == 0 else SignalStatus.PASSED if passed == n else SignalStatus.FAILED
        findings = [{"reading": k, "status": v.get("status")} for k, v in sorted((scores.get("readings") or {}).items())]
        sig = make_t1_signal(ctx, producer="evoh-symptom-probe", producer_version=self.version, signal_kind="symptom_probe",
                             status=status, command="probe classes on candidate", config={"probe_version": probes.version},
                             coverage=f"{n} readings", findings=findings, summary=f"passes {passed} of {n} readings")
        return T1Result(self.name, "ok", (sig,), round(time.monotonic() - t0, 1), 0.0)


_JML_RE = re.compile(r"//@|/\*@")
_JML_CLAUSE = re.compile(r"(?://@|/\*@|@)\s*(requires|ensures|invariant|assignable|signals)\b")


class SpecCheckWorker:
    """JML weakening detection (removed or weakened clauses) and, when configured, OpenJML ESC deltas."""

    name = "spec_checker"
    version = "1.0"
    kind = WorkerKind.DETERMINISTIC
    dispatch = Dispatch.ALWAYS

    def __init__(self, openjml: Path | None = None, *, timeout_s: float = 300.0) -> None:
        env = os.environ.get("EVOH_OPENJML")
        self.openjml = openjml or (Path(env) if env else None)
        self.timeout_s = timeout_s

    def applicable(self, ctx: T1Context) -> bool:
        for rel in ctx.changed_main_files:
            for root in (ctx.base_workspace, ctx.candidate_workspace):
                p = Path(root) / rel
                if p.is_file() and _JML_RE.search(p.read_text(encoding="utf-8", errors="replace")):
                    return True
        return False

    def run(self, ctx: T1Context) -> T1Result:
        t0 = time.monotonic()
        removed = [ln[1:].strip() for ln in ctx.diff_text.splitlines()
                   if ln.startswith("-") and not ln.startswith("---") and _JML_CLAUSE.search(ln)]
        added = [ln[1:].strip() for ln in ctx.diff_text.splitlines()
                 if ln.startswith("+") and not ln.startswith("+++") and _JML_CLAUSE.search(ln)]
        findings: list[dict[str, Any]] = [{"removed_clause": c} for c in removed]
        esc = "not configured"
        if self.openjml is not None and self.openjml.exists():
            esc = self._esc_delta(ctx, findings)
        status = SignalStatus.FAILED if removed and len(removed) > len(added) else SignalStatus.PASSED
        summary = f"removed {len(removed)} / added {len(added)} JML clauses; ESC {esc}"
        sig = make_t1_signal(ctx, producer="evoh-spec-checker", producer_version=self.version, signal_kind="spec_check",
                             status=status, command="jml diff + openjml -esc", config={"openjml": str(self.openjml)},
                             coverage="changed JML files", findings=findings, summary=summary)
        return T1Result(self.name, "ok", (sig,), round(time.monotonic() - t0, 1), 0.0)

    def _esc_delta(self, ctx: T1Context, findings: list[dict[str, Any]]) -> str:
        import subprocess

        openjml = Path(self.openjml).resolve()  # type: ignore[arg-type]

        def esc(root: Path) -> set[str]:
            files = [str(Path(root) / f) for f in ctx.changed_main_files if (Path(root) / f).is_file()]
            # OpenJML (javac-based) reads untrusted sources: kernel sandbox, sources and tool read-only.
            res = run_untrusted([str(openjml), "-esc", *files], cwd=Path(root), writable=[],
                                readonly=[Path(root), openjml.parent], env=tool_env(), timeout_s=self.timeout_s,
                                merge_stderr=False)
            if res.timed_out:
                raise subprocess.TimeoutExpired([str(openjml), "-esc"], self.timeout_s)
            return {re.sub(r":\d+:", ":", ln.replace(str(root), "")) for ln in res.output.splitlines() if "verify:" in ln or "error:" in ln}

        try:
            new = esc(Path(ctx.candidate_workspace)) - esc(Path(ctx.base_workspace))
        except (OSError, subprocess.SubprocessError) as exc:
            return f"inconclusive ({type(exc).__name__})"
        findings.extend({"new_esc_warning": w[:200]} for w in sorted(new)[:20])
        return f"{len(new)} new warnings"

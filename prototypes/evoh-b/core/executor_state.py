"""Live executor-side Belief / Progress / Experience for one OpenCode session (full-p-plan §6.1, design §10.2–10.3).

The plugin forwards tool events; this module turns them into state and renders it per visibility arm.
Everything here is deterministic and makes no model calls.

- **Belief** is derived from observed verification commands (compile, tests). Each result is bound
  to a fast source-state fingerprint taken when it was observed; any later change to source or build
  files (by an edit tool or by a shell command) makes it `stale` (P14). Timeouts and missing
  summaries are `inconclusive`, never `failed`.
- **Progress** subgoals move only along `open -> active -> claimed -> verified | abandoned`
  (`bpe_se._LEGAL_TRANSITIONS`). Activating one subgoal returns the previously active one to `open`;
  it never marks earlier work verified (the EvoHarness `commit` defect). `verified` needs a fresh,
  passing Belief entry as evidence. Failing or stale verifications open automatic obligations.
- **Experience** is a frozen, as-of retrieval over admitted entries; `recall` logs exposure only and
  `note` produces candidates, never admitted entries.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import os
from pathlib import Path
import re
import shlex
import shutil
import time
from typing import Any, Callable, Mapping, Sequence

from .bpe_se import _LEGAL_TRANSITIONS, DeclarativePolicies, SubgoalStatus, VisibilityArm
from .profiles import SessionSettings
from .records import SignalStatus

SHELL_TOOLS = frozenset({"shell", "bash"})
EDIT_TOOLS = frozenset({"edit", "write", "patch", "multiedit", "apply_patch"})

MAX_STATE_FILES = 50_000
MAX_FAILING_LISTED = 8
MAX_SUBGOALS = 64
MAX_NOTES = 32
MAX_DESCRIPTION_CHARS = 300
MAX_NOTE_CHARS = 1_200

_STATE_SKIP_DIRS = frozenset({".git", "target", "build", "out", "node_modules", ".gradle", ".idea", ".opencode", ".evoh", "__pycache__", ".venv"})
_STATE_EXTS = frozenset({".java", ".kt", ".kts", ".groovy", ".scala", ".xml", ".gradle", ".properties", ".jml", ".yaml", ".yml", ".json", ".toml"})


MAX_HASHED_BYTES = 32 * 1024 * 1024


def source_state(root: Path, *, hash_since_ns: int | None = None) -> str:
    """Fast fingerprint of source and build files; bounded to MAX_STATE_FILES.

    Every file contributes (path, size, mtime, ctime, inode), which detects edits made by any means
    (edit tools, `sed -i`, `git checkout`, `cp -p`) without reading contents. File timestamps are
    coarse (a few milliseconds), so two same-size writes in one tick look identical; as git does for
    "racily clean" files, files modified at or after `hash_since_ns` (the session start) also
    contribute a content hash, up to MAX_HASHED_BYTES per call.
    """
    h = hashlib.sha256()
    count = 0
    hashed = 0
    root = Path(root)
    for dp, dns, fns in os.walk(root):
        dns[:] = sorted(d for d in dns if d not in _STATE_SKIP_DIRS)
        for fn in sorted(fns):
            if Path(fn).suffix not in _STATE_EXTS:
                continue
            p = Path(dp) / fn
            try:
                st = p.stat()
            except OSError:
                continue
            h.update(f"{p.relative_to(root).as_posix()}\0{st.st_size}\0{st.st_mtime_ns}\0{st.st_ctime_ns}\0{st.st_ino}\n".encode())
            if hash_since_ns is not None and st.st_mtime_ns >= hash_since_ns and hashed + st.st_size <= MAX_HASHED_BYTES:
                try:
                    h.update(hashlib.sha256(p.read_bytes()).digest())
                    hashed += st.st_size
                except OSError:
                    pass
            count += 1
            if count >= MAX_STATE_FILES:
                h.update(b"truncated")
                return h.hexdigest()[:16]
    return h.hexdigest()[:16]


# --------------------------------------------------------------------------------------------------
# Verification parsing
# --------------------------------------------------------------------------------------------------
#
# Trusted verification (B-6). Belief comes only from recognized build tools, never from text that
# merely looks like their output. A shell command is split into segments (`&&`, `;`, `|`, ...) and a
# verification is recognized only when a segment's program IS the tool:
#
# - `mvn` (bare, i.e. the toolchain Maven on PATH, or an absolute path outside the workspace):
#   kernel-trusted (`trusted=True`) when the command is otherwise clean;
# - the configured OpenJML binary (`OPENJML_HOME/openjml`, `EVOH_OPENJML`) run with `-esc`/`--esc`:
#   kernel-trusted; PASSED needs OpenJML's own `--progress` summary (Valid >= 1, everything else 0);
# - `./mvnw`, `gradle`, `./gradlew`, `javac`: recognized for Belief (daily use) but never trusted
#   (workspace scripts can print anything; javac/gradle are not kernel-defined checks).
#
# Lookalikes (`echo openjml`, `cat old.log`, `grep "Tests run" ...`) create no Belief at all. A
# recognized tool whose output or exit status cannot be attributed to it (other printing commands
# in the chain, `||`, output filters or redirects, `-fn`, `-Dmaven.test.failure.ignore`, vacuous
# test selection, `-f`/`cd`/workdir outside the workspace, `PATH=` overrides) can record FAILED or
# INCONCLUSIVE but never PASSED, and is never trusted. Summary lines must be in the tool's own format
# at the start of a line (`[INFO] Tests run: N, Failures: F, Errors: E, Skipped: S`; Maven's level
# prefix is optional so quiet and plain logs parse), and a non-quiet Maven run must print its
# `BUILD SUCCESS` banner to pass.

_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_MVN_TEST_GOAL = re.compile(r"^(?:[\w.\-]+:)?(?:test|verify|install|integration-test|deploy)$")
_MVN_COMPILE_GOAL = re.compile(r"^(?:[\w.\-]+:)?(?:compile|test-compile|package|process-classes|process-test-classes)$")
_GRADLE_TEST_GOALS = re.compile(r"(?:^|\s|:)(?:test|check|build)(?=$|[\s;&|)])")
_ECHOED_EXIT = re.compile(r"\b(?:exit(?:\s*code)?|EXIT|rc)\s*[=:]\s*(-?\d+)\s*$", re.M)
_SUREFIRE_LINE = re.compile(
    r"^(?:\[(?:INFO|WARNING|ERROR)\]\s+)?Tests run:\s*(\d+),\s*Failures:\s*(\d+),\s*Errors:\s*(\d+),\s*Skipped:\s*(\d+)(.*)$", re.M
)
_BUILD_SUCCESS = re.compile(r"^(?:\[INFO\]\s+)?BUILD SUCCESS(?:FUL)?\s*$", re.M)
_BUILD_FAILURE = re.compile(r"^(?:\[(?:INFO|ERROR)\]\s+)?BUILD FAIL(?:URE|ED)\b|^\[ERROR\] Failed to execute goal", re.M)
_FAILED_TEST = re.compile(r"^\[ERROR\]\s+([\w.$]+[.#][\w$]+)(?::\d+)?\s", re.M)
_FAILED_TEST_ALT = re.compile(r"^(?:\[ERROR\]\s+)?([\w.$]+(?:\.|#)[\w$\[\]]+).*<<<\s*(?:FAILURE|ERROR)!", re.M)
_COMPILE_ERROR_LOC = re.compile(r"^\[ERROR\]\s+(\S+\.java):\[(\d+),(\d+)\]\s*(.*)$", re.M)
_GRADLE_TESTS = re.compile(r"(\d+)\s+tests? completed(?:,\s*(\d+)\s+failed)?")
_OPENJML_COUNT = re.compile(r"(?m)^\s*(Valid|Invalid|Infeasible|Timeout|Error|Skipped):\s+(\d+)\s*$")

_SHELL_OPS = frozenset({"&&", "||", ";", "|", "&", "|&", ";;"})
_PASS_THROUGH_PIPES = frozenset({"tail", "tee", "cat"})
_FILTER_PIPES = frozenset({"head", "grep", "egrep", "fgrep", "rg", "sed", "awk", "cut", "sort", "uniq", "wc", "less", "more", "tr"})
_MVN_VALUE_OPTS = frozenset({"-pl", "--projects", "-f", "--file", "-s", "--settings", "-gs", "--global-settings", "-t",
                             "--toolchains", "-P", "--activate-profiles", "-T", "--threads", "-rf", "--resume-from", "-l",
                             "--log-file", "-b", "--builder", "-D", "--define"})
_MVN_SUPPRESS_UNLESS_FALSE = frozenset({"-Dmaven.test.failure.ignore", "-DtestFailureIgnore", "-Dmaven.test.error.ignore"})
_MVN_SUPPRESS_IF_FALSE = frozenset({"-Dsurefire.failIfNoSpecifiedTests", "-DfailIfNoTests", "-Dsurefire.failIfNoTests",
                                    "-DfailIfNoSpecifiedTests"})


def configured_openjml_bins() -> tuple[str, ...]:
    """The OpenJML binaries the kernel trusts (resolved absolute paths)."""
    out: list[str] = []
    env_home = os.environ.get("OPENJML_HOME")
    default_home = Path(__file__).resolve().parents[3] / ".opencode" / "tooling" / "vek" / "openjml"
    for cand in (os.environ.get("EVOH_OPENJML"), str(Path(env_home) / "openjml") if env_home else None, str(default_home / "openjml")):
        if cand:
            p = Path(cand)
            out.append(str(p.resolve()) if p.exists() else str(p))
    return tuple(dict.fromkeys(out))


@dataclass(frozen=True)
class VerificationObservation:
    kind: str  # "compile" | "tests" | "openjml"
    status: SignalStatus  # PASSED | FAILED | INCONCLUSIVE
    coverage: str
    command: str
    summary: str
    failing: tuple[str, ...] = ()
    scope: str = "full"  # "targeted" | "module" | "full" (Tier A9)
    tool: str = ""  # "mvn" | "mvnw" | "gradle" | "gradlew" | "javac" | "openjml"
    trusted: bool = False  # a kernel-defined trusted verification (C10 may rely on it)
    module: str | None = None
    test_selector: str | None = None
    untrusted_reason: str = ""


@dataclass
class _Segment:
    argv: list[str]
    op_before: str
    stdout_redirected: bool = False
    path_override: bool = False


def _split_shell(command: str) -> list[_Segment] | None:
    """Shell command -> simple-command segments with the operator before each; None if not analysable."""
    if any(x in command for x in ("`", "$(", "<<", "<(", ">(")):
        return None
    lex = shlex.shlex(command.replace("\r", " ").replace("\n", " ; "), posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    try:
        tokens = list(lex)
    except ValueError:
        return None
    segs: list[_Segment] = []
    cur = _Segment([], "")
    i = 0
    while i < len(tokens):
        t = tokens[i]
        if t in ("(", ")", "{", "}"):
            return None
        if t in _SHELL_OPS:
            if cur.argv:
                segs.append(cur)
            cur = _Segment([], t)
            i += 1
            continue
        if t and set(t) <= set("<>&"):
            target = tokens[i + 1] if i + 1 < len(tokens) else ""
            fd = cur.argv.pop() if cur.argv and cur.argv[-1].isdigit() and t != "&>" else None
            if t in (">", ">>", "&>", ">|") or (t == ">&" and not target.isdigit()):
                if fd in (None, "1") or t == "&>":
                    cur.stdout_redirected = True
            i += 2
            continue
        cur.argv.append(t)
        i += 1
    if cur.argv:
        segs.append(cur)
    for s in segs:  # leading `VAR=value`, `env`, `timeout N`, `time`
        while s.argv:
            a0 = s.argv[0]
            if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", a0):
                if a0.startswith("PATH="):
                    s.path_override = True
                s.argv.pop(0)
            elif a0 in ("env", "time", "command", "exec"):
                s.argv.pop(0)
            elif a0 == "timeout":
                s.argv.pop(0)
                while s.argv and s.argv[0].startswith("-"):
                    s.argv.pop(0)
                if s.argv:
                    s.argv.pop(0)  # the duration
            else:
                break
    return [s for s in segs if s.argv]


def _tool_of(argv0: str, root: Path | None, openjml_bins: Sequence[str]) -> str | None:
    base = argv0.rsplit("/", 1)[-1]
    absolute = argv0.startswith("/")
    resolved = os.path.normpath(argv0) if absolute else argv0
    if absolute:
        cands = {resolved, str(Path(resolved).resolve()) if Path(resolved).exists() else resolved}
    elif "/" not in argv0 and base == "openjml":
        found = shutil.which("openjml")
        cands = {found, str(Path(found).resolve())} if found else set()
    else:
        cands = set()
    if cands & set(openjml_bins):
        return "openjml"
    if base == "mvn":
        if "/" not in argv0:
            return "mvn"
        if absolute and not (root is not None and _inside(resolved, [root])):
            return "mvn"
        return "mvn-script"  # a workspace file called mvn
    if base == "mvnw":
        return "mvnw"
    if base == "gradle":
        return "gradle" if "/" not in argv0 or absolute else "gradlew"
    if base == "gradlew":
        return "gradlew"
    if base == "javac":
        return "javac"
    return None


def _inside(path: str, roots: Sequence[Path | str]) -> bool:
    p = os.path.normpath(path)
    for r in roots:
        rs = os.path.normpath(str(r))
        if p == rs or p.startswith(rs.rstrip("/") + "/"):
            return True
        try:
            rr = str(Path(rs).resolve())
            pr = str(Path(p).resolve())
            if pr == rr or pr.startswith(rr.rstrip("/") + "/"):
                return True
        except OSError:
            pass
    return False


def _benign(argv: Sequence[str]) -> str | None:
    """Kind of a non-build segment that cannot print build-like output, else None."""
    a0 = argv[0]
    if a0 in ("cd", "pushd", "popd", "pwd", "touch", "sleep", "true", ":"):
        return a0
    if a0 == "set" and all(a.startswith(("-", "+")) or a in ("pipefail", "errexit") for a in argv[1:]):
        return "set"
    if a0 == "export" and all(re.match(r"^[A-Za-z_]\w*=", a) and not a.startswith("PATH=") for a in argv[1:]):
        return "export"
    if a0 == "git" and len(argv) >= 2 and argv[1] == "status":
        return "git"
    if a0 == "git" and len(argv) >= 3 and argv[1] == "diff" and set(argv[2:]) <= {"--check", "--stat", "--name-only", "--name-status", "--quiet"}:
        return "git"
    if a0 == "echo" and all(re.match(r"^[\w\- ]*[=:]?\s*\$\?$|^\$\?$", a) or re.match(r"^[\w\- ]+[=:]?$", a) for a in argv[1:]) and any("$?" in a for a in argv[1:]):
        return "echo-exit"
    return None


@dataclass
class _Build:
    tool: str
    argv: list[str]
    seg_index: int
    cwd: str | None
    piped_to: list[str] = field(default_factory=list)
    stdout_redirected: bool = False
    taint: list[str] = field(default_factory=list)


@dataclass
class _CommandAnalysis:
    builds: list[_Build]
    taint: list[str]  # reasons the output/exit cannot be attributed to the builds
    exits: list[int | None]  # per build: the build's exit status if attributable
    pipefail: bool = False


def _analyze_command(
    command: str, exit_code: int | None, output: str, *, root: Path | None, workdir: str | None,
    root_aliases: Sequence[Path | str], openjml_bins: Sequence[str],
) -> _CommandAnalysis | None:
    segs = _split_shell(command)
    if segs is None:
        return None
    roots: list[Path | str] = [*( [root] if root is not None else []), *root_aliases]
    cwd: str | None = None
    if workdir:
        cwd = os.path.normpath(workdir)
    elif root is not None:
        cwd = os.path.normpath(str(root))
    builds: list[_Build] = []
    taint: list[str] = []
    pipefail = False
    last_build: _Build | None = None
    for idx, s in enumerate(segs):
        if s.op_before in ("|", "|&"):
            consumer = s.argv[0].rsplit("/", 1)[-1]
            if last_build is not None and last_build.seg_index == idx - 1 - len(last_build.piped_to):
                last_build.piped_to.append(consumer)
                if consumer not in _PASS_THROUGH_PIPES and consumer not in _FILTER_PIPES:
                    taint.append(f"output piped into {consumer!r}")
            elif consumer not in _PASS_THROUGH_PIPES and consumer not in _FILTER_PIPES and _benign(s.argv) is None:
                taint.append(f"unrecognized pipeline stage {consumer!r}")
            continue
        tool = _tool_of(s.argv[0], root, openjml_bins)
        if tool == "openjml" and not any(a in ("-esc", "--esc") for a in s.argv[1:]):
            tool = None
        if tool is not None:
            b = _Build(tool, list(s.argv), idx, cwd, stdout_redirected=s.stdout_redirected)
            if s.path_override:
                b.taint.append("PATH overridden for the build")
            builds.append(b)
            last_build = b
            continue
        last_build = None
        kind = _benign(s.argv)
        if kind is None:
            taint.append(f"unrecognized command {s.argv[0]!r} in the chain")
            continue
        if kind in ("cd", "pushd") and len(s.argv) >= 2:
            dest = s.argv[1]
            if dest.startswith(("~", "$")) or dest == "-":
                cwd = None
                taint.append(f"cd to unresolvable {dest!r}")
            elif dest.startswith("/"):
                cwd = os.path.normpath(dest)
            elif cwd is not None:
                cwd = os.path.normpath(os.path.join(cwd, dest))
        elif kind == "set" and "pipefail" in s.argv:
            pipefail = True
    if not builds:
        return _CommandAnalysis([], taint, [], pipefail)
    if roots:
        for b in builds:
            if b.cwd is None or not _inside(b.cwd, roots):
                b.taint.append("runs outside the workspace")
    ops = [s.op_before for s in segs]
    has_or = any(op in ("||", "&", ";;") for op in ops)
    exits: list[int | None] = []
    for b in builds:
        last = b.seg_index + len(b.piped_to)
        after = ops[last + 1:]
        if has_or or (b.piped_to and not pipefail):
            exits.append(None)
        elif "$?" in command:
            found = _ECHOED_EXIT.findall(output)
            exits.append(int(found[-1]) if len(builds) == 1 and found else None)
        elif all(op == "&&" for op in after):
            exits.append(0 if exit_code == 0 else (exit_code if not after else None))
        else:
            exits.append(None)
    return _CommandAnalysis(builds, taint, exits, pipefail)


def _maven_details(argv: Sequence[str], cwd: str | None, root: Path | None, roots: Sequence[Path | str]) -> dict[str, Any]:
    goals: list[str] = []
    props: list[str] = []
    module: str | None = None
    selector: str | None = None
    file_arg: str | None = None
    quiet = False
    log_file = False
    taint: list[str] = []
    i = 1
    while i < len(argv):
        a = argv[i]
        if a in _MVN_VALUE_OPTS:
            val = argv[i + 1] if i + 1 < len(argv) else ""
            if a in ("-pl", "--projects"):
                module = val
            elif a in ("-f", "--file"):
                file_arg = val
            elif a in ("-l", "--log-file"):
                log_file = True
            elif a in ("-D", "--define"):
                props.append("-D" + val)
            i += 2
            continue
        if a.startswith("--projects=") or a.startswith("-pl="):
            module = a.split("=", 1)[1]
        elif a.startswith("--file="):
            file_arg = a.split("=", 1)[1]
        elif a.startswith("-D"):
            props.append(a)
        elif a in ("-q", "--quiet"):
            quiet = True
        elif not a.startswith("-"):
            goals.append(a)
        i += 1
    for p in props:
        if p.startswith("-Dtest="):
            selector = p.split("=", 1)[1] or None
    for x in [*argv[1:], *props]:
        name, _, val = x.partition("=")
        if x in ("-fn", "--fail-never") or (name in _MVN_SUPPRESS_UNLESS_FALSE and val.lower() != "false") or (
            name in _MVN_SUPPRESS_IF_FALSE and val.lower() == "false"
        ):
            taint.append(f"failure-suppressing or vacuous-pass flag {x}")
    if file_arg is not None:
        base = cwd or (str(root) if root is not None else ".")
        fpath = os.path.normpath(file_arg if file_arg.startswith("/") else os.path.join(base, file_arg))
        if roots and not _inside(fpath, roots):
            taint.append("-f points outside the workspace")
        elif root is not None:
            pom_dir = os.path.dirname(fpath) if fpath.endswith(".xml") else fpath
            rel = os.path.relpath(pom_dir, str(root))
            if rel not in (".", "") and module is None:
                module = rel
    if module is None and cwd is not None and root is not None and _inside(cwd, [root]):
        rel = os.path.relpath(cwd, os.path.normpath(str(root)))
        if rel not in (".", ""):
            module = rel
    skip_tests = any(p in ("-DskipTests", "-DskipTests=true", "-Dmaven.test.skip=true", "-Dmaven.test.skip") for p in props)
    return {"goals": goals, "module": module, "selector": selector, "quiet": quiet, "skip_tests": skip_tests,
            "log_file": log_file, "taint": taint}


def _scope_of(module: str | None, selector: str | None) -> tuple[str, str]:
    if selector:
        return f"tests:{selector}", "targeted"
    if module:
        return f"module:{module}", "module"
    return "all", "full"


def _test_totals(output: str, *, gradle: bool = False) -> tuple[int, int, int] | None:
    """(run, failures+errors, skipped) from the aggregate surefire line, else the per-class sum.

    Per-class lines continue with ", Time elapsed"; the aggregate line after "Results:" does not.
    """
    matches = list(_SUREFIRE_LINE.finditer(output))
    totals = [m for m in matches if not m.group(5).lstrip().startswith(", Time elapsed") and "Time elapsed" not in m.group(5)]
    if totals:
        m = totals[-1]
        return int(m.group(1)), int(m.group(2)) + int(m.group(3)), int(m.group(4))
    if matches:
        run = sum(int(m.group(1)) for m in matches)
        bad = sum(int(m.group(2)) + int(m.group(3)) for m in matches)
        return run, bad, sum(int(m.group(4)) for m in matches)
    if gradle:
        g = _GRADLE_TESTS.search(output)
        if g:
            return int(g.group(1)), int(g.group(2) or 0), 0
    return None


def _failing_tests(output: str) -> tuple[str, ...]:
    seen: dict[str, None] = {}
    for rx in (_FAILED_TEST_ALT, _FAILED_TEST):
        for m in rx.finditer(output):
            name = m.group(1)
            if "." in name and not name.endswith(".java"):
                seen.setdefault(name, None)
            if len(seen) >= MAX_FAILING_LISTED:
                return tuple(seen)
    return tuple(seen)


def _compile_errors(output: str) -> tuple[str, ...]:
    out: list[str] = []
    for m in _COMPILE_ERROR_LOC.finditer(output):
        out.append(f"{Path(m.group(1)).name}:{m.group(2)} {m.group(4)[:80]}")
        if len(out) >= MAX_FAILING_LISTED:
            break
    return tuple(out)


def _classify_build(
    *, tool: str, wants_tests: bool, wants_compile: bool, output: str, exit_status: int | None, truncated: bool,
    quiet: bool, coverage: str, scope: str, cmd: str, output_trusted: bool, filtered: bool, javac: bool = False,
) -> list[tuple[str, SignalStatus, str, tuple[str, ...]]]:
    """(kind, status, summary, failing) for one recognized build, before trust downgrades."""
    out: list[tuple[str, SignalStatus, str, tuple[str, ...]]] = []
    text = output if output_trusted else ""
    timed_out = bool(re.search(r"timed? ?out|Command was killed|exceeded the timeout", output, re.I)) or exit_status in (124, 137)
    build_ok = _BUILD_SUCCESS.search(text) is not None
    build_failed = _BUILD_FAILURE.search(text) is not None
    test_failures_flagged = "There are test failures" in text or "There were test failures" in text
    compile_failed = "COMPILATION ERROR" in text or "Compilation failure" in text or (
        javac and re.search(r"^\S+\.java:\d+: error:", text, re.M) is not None
    )
    # A non-quiet Maven run that exits 0 prints its BUILD SUCCESS banner; without it the output is not Maven's.
    banner_needed = tool in ("mvn", "mvnw", "mvn-script") and not quiet and not truncated and not filtered and output_trusted
    if compile_failed:
        errs = _compile_errors(text)
        out.append(("compile", SignalStatus.FAILED, f"compilation failed ({len(errs)} error locations)", errs))
        if wants_tests:
            out.append(("tests", SignalStatus.INCONCLUSIVE, "tests not run: compilation failed", ()))
        return out
    totals = _test_totals(text, gradle=tool in ("gradle", "gradlew"))
    if wants_tests:
        if totals is not None:
            run, bad, skipped = totals
            out.append(("compile", SignalStatus.PASSED, "compiled (tests ran)", ()))
            if run == 0:
                out.append(("tests", SignalStatus.INCONCLUSIVE, "no tests executed", ()))
            elif bad > 0:
                out.append(("tests", SignalStatus.FAILED, f"{bad} of {run} failed ({skipped} skipped)", _failing_tests(text)))
            elif (build_failed and not build_ok) or (exit_status not in (None, 0)):
                out.append(("tests", SignalStatus.FAILED, f"{run} ran, build failed after tests", ()))
            elif filtered:
                out.append(("tests", SignalStatus.INCONCLUSIVE, f"{run} ran; output filtered, totals may be partial", ()))
            elif banner_needed and not build_ok:
                out.append(("tests", SignalStatus.INCONCLUSIVE, f"{run} ran but no BUILD SUCCESS banner", ()))
            else:
                out.append(("tests", SignalStatus.PASSED, f"{run} passed ({skipped} skipped)", ()))
            return out
        if timed_out:
            return [("tests", SignalStatus.INCONCLUSIVE, "timed out", ())]
        if test_failures_flagged:
            return [("compile", SignalStatus.PASSED, "compiled (tests ran)", ()),
                    ("tests", SignalStatus.FAILED, "test failures reported", _failing_tests(text))]
        if ("No tests" in text and "were executed" in text) or "No tests matching" in text:
            return [("compile", SignalStatus.PASSED, "compiled", ()), ("tests", SignalStatus.INCONCLUSIVE, "no tests matched", ())]
        if exit_status == 0 and not build_failed and not truncated and not (banner_needed and not build_ok):
            return [("compile", SignalStatus.PASSED, "compiled", ()),
                    ("tests", SignalStatus.PASSED, "exit 0 (quiet build, no failures reported)" if quiet else "exit 0, BUILD SUCCESS", ())]
        if build_failed or exit_status not in (None, 0):
            return [("tests", SignalStatus.INCONCLUSIVE, "build failed before a test summary", ())]
        return [("tests", SignalStatus.INCONCLUSIVE, "no test summary and no exit status", ())]
    if timed_out:
        return [("compile", SignalStatus.INCONCLUSIVE, "timed out", ())]
    if build_failed or exit_status not in (None, 0):
        return [("compile", SignalStatus.FAILED, "build failed", ())]
    if exit_status == 0 and not (banner_needed and not build_ok):
        return [("compile", SignalStatus.PASSED, "compiled", ())]
    if build_ok and exit_status is None and not filtered:
        return [("compile", SignalStatus.PASSED, "compiled (BUILD SUCCESS)", ())]
    return [("compile", SignalStatus.INCONCLUSIVE, "no build summary and no exit status", ())]


def _classify_openjml(output: str, exit_status: int | None, output_trusted: bool) -> tuple[SignalStatus, str]:
    text = output if output_trusted else ""
    counts = {k: int(v) for k, v in _OPENJML_COUNT.findall(text)}
    # Diagnostics (`A.java:12: error: ...`, `warning: ...`), never the summary's `Error:  0` count line.
    complaints = re.search(r"(?im)\.java:\d+:\s*(?:error|warning|verify)\b|^\s*(?:error|warning|verify):(?!\s*\d+\s*$)", text) is not None
    if exit_status not in (None, 0) and (complaints or counts.get("Invalid", 0) > 0 or counts.get("Error", 0) > 0):
        return SignalStatus.FAILED, f"openjml esc failed (exit {exit_status})"
    if counts.get("Invalid", 0) > 0 or counts.get("Infeasible", 0) > 0 or counts.get("Error", 0) > 0:
        return SignalStatus.FAILED, f"openjml esc: {counts}"
    if exit_status == 0 and counts.get("Valid", 0) >= 1 and not complaints and all(
        counts.get(k, -1) == 0 for k in ("Invalid", "Infeasible", "Timeout", "Error", "Skipped")
    ):
        return SignalStatus.PASSED, f"openjml esc passed ({counts['Valid']} valid)"
    if exit_status not in (None, 0):
        return SignalStatus.FAILED, f"openjml failed (exit {exit_status})"
    return SignalStatus.INCONCLUSIVE, "openjml: no --progress summary (Valid/Invalid/... counts) or nonzero timeouts/skips"


def classify_shell_verification(
    command: str,
    output: str,
    *,
    exit_code: int | None = None,
    truncated: bool = False,
    root: Path | None = None,
    workdir: str | None = None,
    root_aliases: Sequence[Path | str] = (),
    openjml_bins: Sequence[str] | None = None,
) -> list[VerificationObservation]:
    """Verification results carried by one shell call (zero or more observations; see the rules above).

    A test run that compiled also yields a passing `compile` observation; a compilation error inside
    a test run yields a failing `compile` and an `inconclusive` `tests` observation. Quiet builds
    (`mvn -q`) print nothing on success, so a clean, attributable exit status counts as a pass.
    """
    cmd = command.strip()
    bins = tuple(openjml_bins) if openjml_bins is not None else configured_openjml_bins()
    output = _ANSI.sub("", output or "")
    ana = _analyze_command(cmd, exit_code, output, root=Path(root) if root is not None else None, workdir=workdir,
                           root_aliases=root_aliases, openjml_bins=bins)
    if ana is None or not ana.builds:
        return []
    roots: list[Path | str] = [*([Path(root)] if root is not None else []), *root_aliases]
    single = len(ana.builds) == 1
    obs: list[VerificationObservation] = []
    for b, exit_status in zip(ana.builds, ana.exits):
        filtered = any(p not in _PASS_THROUGH_PIPES for p in b.piped_to)
        reasons = list(ana.taint) + list(b.taint)
        if filtered:
            reasons.append(f"output filtered through {', '.join(p for p in b.piped_to if p not in _PASS_THROUGH_PIPES)}")
        details: dict[str, Any] = {}
        if b.tool in ("mvn", "mvnw", "mvn-script"):
            details = _maven_details(b.argv, b.cwd, Path(root) if root is not None else None, roots)
            reasons += details["taint"]
        output_trusted = not b.stdout_redirected and not details.get("log_file") and (single or not output.strip())
        if b.tool == "openjml":
            status, summary = _classify_openjml(output, exit_status, output_trusted and not filtered)
            files = [a for a in b.argv[1:] if a.endswith(".java")]
            items = [("openjml", status, summary, ())]
            coverage, scope, module, selector = f"openjml:{','.join(files) or '?'}", "full", None, None
        else:
            if b.tool in ("mvn", "mvnw", "mvn-script"):
                goals = details["goals"]
                if not goals:
                    continue  # `mvn -v`, `mvn help:...` without a lifecycle goal
                skip = details["skip_tests"]
                wants_tests = not skip and any(_MVN_TEST_GOAL.match(g) for g in goals)
                wants_compile = wants_tests or any(_MVN_COMPILE_GOAL.match(g) for g in goals)
                module, selector, quiet = details["module"], details["selector"], details["quiet"]
            elif b.tool in ("gradle", "gradlew"):
                joined = " ".join(b.argv[1:])
                skip = re.search(r"-x\s+test\b", joined) is not None
                wants_tests = not skip and _GRADLE_TEST_GOALS.search(" " + joined) is not None
                wants_compile = wants_tests or re.search(r"compile\w*|classes|assemble", joined) is not None
                module, selector, quiet = None, None, "-q" in b.argv or "--quiet" in b.argv
                m = re.search(r"--tests\s+(\S+)", joined)
                selector = m.group(1) if m else None
            else:  # javac
                wants_tests, wants_compile, module, selector, quiet = False, True, None, None, True
            if not (wants_tests or wants_compile):
                continue
            coverage, scope = _scope_of(module, selector)
            items = _classify_build(tool=b.tool, wants_tests=wants_tests, wants_compile=wants_compile, output=output,
                                    exit_status=exit_status, truncated=truncated, quiet=quiet, coverage=coverage, scope=scope,
                                    cmd=cmd, output_trusted=output_trusted, filtered=filtered, javac=b.tool == "javac")
        if b.tool == "mvn-script":
            reasons.append("mvn is a workspace script")
        kernel_tool = b.tool in ("mvn", "openjml")
        trusted = kernel_tool and not reasons
        for kind, status, summary, failing in items:
            if status == SignalStatus.PASSED and reasons:
                status, summary = SignalStatus.INCONCLUSIVE, f"{summary}; not attributable: {reasons[0]}"
            obs.append(VerificationObservation(kind, status, coverage, cmd, summary, failing, scope=scope, tool=b.tool,
                                               trusted=trusted, module=module, test_selector=selector,
                                               untrusted_reason="; ".join(reasons[:3]) if not trusted else ""))
    return obs


# --------------------------------------------------------------------------------------------------
# Session state
# --------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class BeliefEntry:
    entry_id: str  # pointer usable as verification evidence: "belief:<kind>:<seq>"
    observation: VerificationObservation
    state_fp: str
    observed_at: float


@dataclass
class Subgoal:
    subgoal_id: str
    description: str
    status: SubgoalStatus = SubgoalStatus.OPEN
    evidence: str | None = None
    auto: bool = False
    required_scope: str | None = None  # Tier A9: "full" | "module" | "targeted" for auto obligations
    required_coverage: str | None = None
    abandoned_at_evidence: str | None = None


@dataclass(frozen=True)
class ExperienceItem:
    item_id: str
    cue: str
    procedure: str
    score: float = 0.0


class VerbError(ValueError):
    """A verb call the executor can correct (shown to the model as the tool's error text)."""


RecallFn = Callable[[str, int], Sequence[ExperienceItem]]


@dataclass
class SessionTelemetry:
    model_calls: int = 0
    rendered_chars: int = 0
    verbs: dict[str, int] = field(default_factory=dict)
    verb_errors: int = 0
    tool_events: int = 0
    verifications: int = 0
    composition: list[dict[str, Any]] = field(default_factory=list)  # bounded per-call input composition (C12 telemetry)


class ExecutorSession:
    """State for one session; single-threaded use (the sidecar serializes calls per session)."""

    def __init__(
        self,
        *,
        session_id: str,
        root: Path,
        settings: SessionSettings,
        policies: DeclarativePolicies | None = None,
        experience_block: Sequence[ExperienceItem] = (),
        recall_fn: RecallFn | None = None,
        state_fn: Callable[[Path], str] | None = None,
        clock: Callable[[], float] = time.time,
        root_aliases: Sequence[Path | str] = (),
        openjml_bins: Sequence[str] | None = None,
    ) -> None:
        self.session_id = session_id
        self.root = Path(root)
        # Other spellings of the same workspace (e.g. the recorded path when a trace is replayed
        # elsewhere): shell `workdir`/`cd` inside any of them counts as inside the workspace.
        self.root_aliases = tuple(root_aliases)
        self.openjml_bins = tuple(openjml_bins) if openjml_bins is not None else None
        self.settings = settings
        self.policies = policies or DeclarativePolicies()
        # Files written since shortly before the session started are content-hashed (see source_state).
        since = time.time_ns() - 2_000_000_000
        self._state_fn = state_fn or (lambda r: source_state(r, hash_since_ns=since))
        self._clock = clock
        self._seq = 0
        self.belief: dict[str, BeliefEntry] = {}
        self.belief_history: dict[str, BeliefEntry] = {}
        self.belief_by_scope: dict[tuple[str, str], BeliefEntry] = {}
        self.changed_files: dict[str, None] = {}
        self.subgoals: dict[str, Subgoal] = {}
        self.notes: list[dict[str, Any]] = []
        self.exposures: list[dict[str, Any]] = []
        self.experience_block = tuple(experience_block)
        self._recall_fn = recall_fn
        self.telemetry = SessionTelemetry()

    # ---- observation ------------------------------------------------------------------------

    def observe_tool(
        self,
        *,
        tool: str,
        status: str,
        tool_input: Mapping[str, Any],
        output: str,
        metadata: Mapping[str, Any] | None = None,
    ) -> list[str]:
        """Update Belief from one completed tool call. Returns the Belief entry ids it created."""
        self.telemetry.tool_events += 1
        name = tool.split(".")[-1].lower()
        if name in EDIT_TOOLS:
            for key in ("path", "filePath", "file_path"):
                p = tool_input.get(key)
                if isinstance(p, str) and p:
                    self._note_changed(p)
            if isinstance(tool_input.get("patchText"), str):
                for m in re.finditer(r"^\*\*\* (?:Add|Update|Delete) File: (.+)$", tool_input["patchText"], re.M):
                    self._note_changed(m.group(1).strip())
            self._sync_obligations()
            return []
        if name not in SHELL_TOOLS or status != "completed":
            return []
        command = str(tool_input.get("command") or "")
        meta = dict(metadata or {})
        if isinstance(meta.get("metadata"), Mapping):  # recorded streams nest the shell metadata one level
            meta = dict(meta["metadata"])
        exit_raw = meta.get("exit", meta.get("exitCode"))
        exit_code = int(exit_raw) if isinstance(exit_raw, (int, float)) and not isinstance(exit_raw, bool) else None
        workdir = tool_input.get("workdir") if isinstance(tool_input.get("workdir"), str) else None
        created: list[str] = []
        state = self._state_fn(self.root)
        for ob in classify_shell_verification(command, output, exit_code=exit_code, truncated=bool(meta.get("truncated")),
                                              root=self.root, workdir=workdir, root_aliases=self.root_aliases,
                                              openjml_bins=self.openjml_bins):
            self._seq += 1
            entry = BeliefEntry(f"belief:{ob.kind}:{self._seq}", ob, state, self._clock())
            self.belief_history[entry.entry_id] = entry
            self.belief_by_scope[(ob.kind, ob.scope)] = entry
            # Tier A9: a targeted test pass must not erase a fresh full/module failure on the same state.
            prev = self.belief.get(ob.kind)
            if (
                ob.kind == "tests"
                and ob.scope == "targeted"
                and ob.status == SignalStatus.PASSED
                and prev is not None
                and prev.state_fp == state
                and prev.observation.scope in ("module", "full")
                and prev.observation.status == SignalStatus.FAILED
            ):
                pass  # keep broader failure visible on self.belief["tests"], targeted pass is in belief_by_scope/history
            else:
                self.belief[ob.kind] = entry
            created.append(entry.entry_id)
            self.telemetry.verifications += 1
        self._sync_obligations(state)
        return created

    def _note_changed(self, path: str) -> None:
        p = Path(path)
        try:
            rel = p.resolve().relative_to(self.root.resolve()).as_posix() if p.is_absolute() else p.as_posix()
        except ValueError:
            rel = p.as_posix()
        self.changed_files.pop(rel, None)
        self.changed_files[rel] = None
        while len(self.changed_files) > 200:
            self.changed_files.pop(next(iter(self.changed_files)))

    def current_state(self) -> str:
        return self._state_fn(self.root)

    def belief_status(self, kind: str, state: str | None = None) -> tuple[SignalStatus, BeliefEntry | None]:
        entry = self.belief.get(kind)
        if entry is None:
            return SignalStatus.NOT_RUN, None
        current = state if state is not None else self._state_fn(self.root)
        if entry.state_fp != current:
            return SignalStatus.STALE, entry
        return entry.observation.status, entry

    def belief_status_for_scope(
        self, kind: str, *, required_scope: str | None = None, state: str | None = None
    ) -> tuple[SignalStatus, BeliefEntry | None]:
        """Tier A9: check freshness & status honoring scope (`targeted` < `module` < `full`)."""
        current = state if state is not None else self._state_fn(self.root)
        if required_scope is None:
            return self.belief_status(kind, current)
        scope_order = {"targeted": 0, "module": 1, "full": 2}
        req_rank = scope_order.get(required_scope, 0)
        # Find the newest entry whose scope >= required_scope
        best: BeliefEntry | None = None
        for (k, sc), ent in self.belief_by_scope.items():
            if k != kind:
                continue
            if scope_order.get(sc, 0) >= req_rank:
                if best is None or ent.observed_at >= best.observed_at:
                    best = ent
        if best is None:
            return SignalStatus.NOT_RUN, None
        if best.state_fp != current:
            return SignalStatus.STALE, best
        return best.observation.status, best

    def trusted_status(
        self,
        kind: str,
        *,
        min_scope: str = "targeted",
        module: str | None = None,
        target: str | None = None,
        state: str | None = None,
    ) -> tuple[SignalStatus, BeliefEntry | None]:
        """C10 view of Belief: the newest KERNEL-TRUSTED entry of `kind` that covers the requirement.

        Coverage: scope at least `min_scope` (`targeted` < `module` < `full`); a `module` entry must
        be for `module` when one is required; a `targeted` entry must select `target`. Freshness: a
        stale entry is `stale`. A newer failure of the same kind on the current state (trusted or
        not) overrides an older pass. Untrusted entries never satisfy a check.
        """
        current = state if state is not None else self._state_fn(self.root)
        order = {"targeted": 0, "module": 1, "full": 2}
        need = order.get(min_scope, 0)

        def covers(ob: VerificationObservation) -> bool:
            if order.get(ob.scope, 0) < need:
                return False
            if ob.scope == "module" and module and (ob.module or "").strip("/") not in (module.strip("/"),):
                return False
            if ob.scope == "targeted" and target:
                sel = re.split(r"[,+]", ob.test_selector or "")
                names = {s.split("#")[0].split(".")[-1].strip() for s in sel if s.strip()}
                if target.split(".")[-1] not in names:
                    return False
            return True

        entries = [e for e in self.belief_history.values() if e.observation.kind == kind]
        best: BeliefEntry | None = None
        for e in entries:  # insertion order == observation order
            if e.observation.trusted and covers(e.observation):
                best = e
        if best is None:
            return SignalStatus.NOT_RUN, None
        if best.state_fp != current:
            return SignalStatus.STALE, best
        later = list(entries)[list(entries).index(best) + 1:]
        if any(e.state_fp == current and e.observation.status == SignalStatus.FAILED for e in later):
            newer = next(e for e in reversed(later) if e.state_fp == current and e.observation.status == SignalStatus.FAILED)
            return SignalStatus.FAILED, newer
        return best.observation.status, best

    def _sync_obligations(self, state: str | None = None) -> None:
        current = state if state is not None else self._state_fn(self.root)
        scope_rank = {"targeted": 0, "module": 1, "full": 2}
        for kind in ("compile", "tests"):
            status, entry = self.belief_status(kind, current)
            oid = f"ob:{kind}"
            ob = self.subgoals.get(oid)
            if status in (SignalStatus.FAILED, SignalStatus.STALE):
                why = "failing" if status == SignalStatus.FAILED else "stale after edits"
                desc = f"Re-establish {kind}: last result {why}"
                obs_scope = entry.observation.scope if entry is not None else "full"
                obs_cov = entry.observation.coverage if entry is not None else "all"
                if ob is None:
                    if len(self.subgoals) < MAX_SUBGOALS:
                        self.subgoals[oid] = Subgoal(
                            oid, desc, auto=True, required_scope=obs_scope, required_coverage=obs_cov
                        )
                else:
                    ob.description = desc
                    # Never narrow required_scope on subsequent failures/stale states
                    if ob.required_scope is None or scope_rank.get(obs_scope, 0) > scope_rank.get(ob.required_scope, 0):
                        ob.required_scope = obs_scope
                        ob.required_coverage = obs_cov
                    # Tier A9: abandoned obligations reopen on a NEW failure (distinct from the failure when abandoned).
                    is_new_failure = (
                        status == SignalStatus.FAILED
                        and entry is not None
                        and entry.entry_id != ob.abandoned_at_evidence
                    )
                    reopen_statuses = (
                        (SubgoalStatus.VERIFIED, SubgoalStatus.CLAIMED, SubgoalStatus.ABANDONED)
                        if is_new_failure
                        else (SubgoalStatus.VERIFIED, SubgoalStatus.CLAIMED)
                    )
                    if ob.status in reopen_statuses:
                        ob.status = SubgoalStatus.OPEN
                        ob.evidence = None
                        if is_new_failure:
                            ob.abandoned_at_evidence = None
            elif status == SignalStatus.PASSED and ob is not None and ob.status not in (SubgoalStatus.VERIFIED, SubgoalStatus.ABANDONED):
                assert entry is not None
                # Tier A9: a targeted test pass cannot close an obligation that requires module/full scope
                # (or a different targeted test class).
                can_close = True
                if kind == "tests" and ob.required_scope is not None:
                    if scope_rank.get(entry.observation.scope, 0) < scope_rank.get(ob.required_scope, 0):
                        can_close = False
                    elif (
                        ob.required_scope == "targeted"
                        and entry.observation.scope == "targeted"
                        and ob.required_coverage
                        and entry.observation.coverage != ob.required_coverage
                    ):
                        can_close = False
                if can_close:
                    ob.status = SubgoalStatus.VERIFIED
                    ob.evidence = entry.entry_id
        # Verified user subgoals whose evidence went stale or failed return to `open` (P14).
        # Tier A9: a newer pass on the SAME workspace state does NOT reopen a verified user subgoal.
        for sg in self.subgoals.values():
            if sg.auto or sg.status != SubgoalStatus.VERIFIED or not sg.evidence:
                continue
            kind = sg.evidence.split(":")[1] if sg.evidence.count(":") >= 2 else ""
            orig = self.belief_history.get(sg.evidence)
            status, entry = self.belief_status(kind, current)
            if orig is not None and orig.state_fp == current and orig.observation.status == SignalStatus.PASSED:
                if status == SignalStatus.FAILED:
                    sg.status = SubgoalStatus.OPEN
            elif entry is None or entry.entry_id != sg.evidence or status != SignalStatus.PASSED:
                sg.status = SubgoalStatus.OPEN

    # ---- verbs ------------------------------------------------------------------------------

    def verb(self, name: str, args: Mapping[str, Any]) -> str:
        """Run one verb; returns the tool output text. Raises VerbError for correctable misuse."""
        self.telemetry.verbs[name] = self.telemetry.verbs.get(name, 0) + 1
        try:
            if name == "evoh_track":
                self._sync_obligations()
                return self.render_full()
            if name == "evoh_commit":
                return self._commit(args)
            if name == "evoh_recall":
                return self._recall(args)
            if name == "evoh_note":
                return self._note(args)
        except VerbError:
            self.telemetry.verb_errors += 1
            raise
        self.telemetry.verb_errors += 1
        raise VerbError(f"unknown verb {name!r}")

    def _commit(self, args: Mapping[str, Any]) -> str:
        sid = str(args.get("subgoal") or "").strip()
        if not sid or len(sid) > 64 or sid.startswith("ob:") and sid not in self.subgoals:
            raise VerbError("`subgoal` must be a short id (1-64 chars); `ob:` ids are created automatically")
        try:
            target = SubgoalStatus(str(args.get("status") or "active"))
        except ValueError:
            raise VerbError("`status` must be one of open, active, claimed, verified, abandoned") from None
        desc = str(args.get("description") or "").strip()[:MAX_DESCRIPTION_CHARS]
        evidence = str(args.get("evidence") or "").strip() or None
        state = self._state_fn(self.root)
        sg = self.subgoals.get(sid)
        if sg is None:
            if not desc:
                raise VerbError("a new subgoal needs a `description`")
            if target not in (SubgoalStatus.OPEN, SubgoalStatus.ACTIVE):
                raise VerbError("a new subgoal starts as `open` or `active`")
            if len(self.subgoals) >= MAX_SUBGOALS:
                raise VerbError(f"at most {MAX_SUBGOALS} subgoals")
            sg = Subgoal(sid, desc)
            self.subgoals[sid] = sg
        elif desc:
            sg.description = desc
        if target != sg.status:
            if target not in _LEGAL_TRANSITIONS[sg.status]:
                raise VerbError(f"illegal transition {sg.status.value} -> {target.value} for {sid}")
            if target == SubgoalStatus.VERIFIED:
                self._check_evidence(evidence, state)
                sg.evidence = evidence
            if target == SubgoalStatus.ACTIVE:
                # Focus moves; the previously active subgoal goes back to `open`, never to `verified`.
                for other in self.subgoals.values():
                    if other is not sg and other.status == SubgoalStatus.ACTIVE:
                        other.status = SubgoalStatus.OPEN
            if target == SubgoalStatus.ABANDONED and sid.startswith("ob:"):
                cur_ent = self.belief.get(sid.split(":", 1)[1])
                sg.abandoned_at_evidence = cur_ent.entry_id if cur_ent is not None else None
            sg.status = target
        self._sync_obligations(state)
        return f"{sid}: {sg.status.value}\n\n" + self.render_progress()

    def _check_evidence(self, evidence: str | None, state: str) -> None:
        if not evidence:
            raise VerbError("`verified` needs `evidence`: the id of a fresh, passing Belief entry (see evoh_track)")
        kind = evidence.split(":")[1] if evidence.count(":") >= 2 else ""
        status, entry = self.belief_status(kind, state)
        if entry is None or entry.entry_id != evidence:
            raise VerbError(f"unknown or superseded evidence {evidence!r}; use the latest id from evoh_track")
        if status != SignalStatus.PASSED:
            raise VerbError(f"evidence {evidence} is {status.value}, not a fresh pass")

    def _recall(self, args: Mapping[str, Any]) -> str:
        query = str(args.get("query") or "").strip()
        if not query:
            raise VerbError("`recall` needs a `query`")
        k = args.get("top_k")
        top_k = int(k) if isinstance(k, int) and 1 <= k <= 10 else self.policies.recall_top_k
        items = list(self._recall_fn(query, top_k)) if self._recall_fn is not None else []
        self.exposures.append({"query": query[:200], "ids": [i.item_id for i in items], "at": self._clock(), "via": "recall"})
        if not items:
            return "No matching experience."
        return "\n".join(f"- [{i.item_id}] {i.cue}: {i.procedure}" for i in items)

    def _note(self, args: Mapping[str, Any]) -> str:
        cue = str(args.get("cue") or "").strip()[:MAX_DESCRIPTION_CHARS]
        text = str(args.get("text") or "").strip()[:MAX_NOTE_CHARS]
        if not cue or not text:
            raise VerbError("`note` needs `cue` and `text`")
        if len(self.notes) >= MAX_NOTES:
            raise VerbError(f"at most {MAX_NOTES} notes per session")
        self.notes.append({"note_id": f"note:{self.session_id}:{len(self.notes) + 1}", "cue": cue, "text": text,
                           "state_fp": self._state_fn(self.root), "at": self._clock()})
        return "Noted as a candidate (it is reviewed between tasks before anyone sees it)."

    # ---- rendering --------------------------------------------------------------------------

    def _belief_lines(self, state: str) -> list[str]:
        lines = []
        for kind in ("compile", "tests"):
            status, entry = self.belief_status(kind, state)
            if entry is None:
                lines.append(f"- {kind}: not run")
                continue
            ob = entry.observation
            fail = f"; failing: {', '.join(ob.failing[:4])}" if ob.failing and status != SignalStatus.STALE else ""
            lines.append(f"- {kind}: {status.value} [{entry.entry_id}] ({ob.summary}; coverage {ob.coverage}){fail}")
        return lines

    def render_progress(self) -> str:
        if not self.subgoals:
            return "## Progress\n- (no subgoals)"
        rows = [f"- [{g.status.value}] {g.subgoal_id}: {g.description}" + (f" (evidence {g.evidence})" if g.evidence else "")
                for g in self.subgoals.values()]
        return "## Progress\n" + "\n".join(rows)

    def render_full(self) -> str:
        state = self._state_fn(self.root)
        changed = list(self.changed_files)[-10:]
        parts = [
            f"## Belief (workspace state {state[:8]})",
            *self._belief_lines(state),
            f"- changed files ({len(self.changed_files)}): {', '.join(changed) or '(none)'}",
            self.render_progress(),
        ]
        if self.experience_block:
            parts.append("## Experience\n" + "\n".join(f"- [{i.item_id}] {i.cue}: {i.procedure}" for i in self.experience_block))
        return "\n".join(parts)

    def _plain_summary(self, state: str) -> str:
        bits = []
        for kind in ("compile", "tests"):
            status, entry = self.belief_status(kind, state)
            bits.append(f"{kind}={status.value}" + (f" ({entry.observation.summary})" if entry and status != SignalStatus.STALE else ""))
        open_goals = sum(1 for g in self.subgoals.values() if g.status not in (SubgoalStatus.VERIFIED, SubgoalStatus.ABANDONED))
        return f"Workspace summary: {'; '.join(bits)}; changed files={len(self.changed_files)}; open items={open_goals}."

    def render(self, *, turn: int) -> list[tuple[str, str]]:
        """System blocks for this model call, per the session's visibility arm. `turn` is 1-based."""
        self.telemetry.model_calls += 1
        if not self.settings.features.views:
            return []
        arm = self.settings.arm
        state = self._state_fn(self.root)
        self._sync_obligations(state)
        anchor = self.policies.positional_first_turn_anchor if turn == 1 else ""
        blocks: list[tuple[str, str]] = []
        if arm == VisibilityArm.NO_VIEWS:
            return []
        if arm == VisibilityArm.PLAIN_SUMMARY:
            blocks.append(("evoh.summary", self._plain_summary(state)))
        elif arm == VisibilityArm.ALWAYS_ON:
            body = self.render_full()
            blocks.append(("evoh.state", f"<evoh-state>\n{body}\n</evoh-state>"))
        elif arm == VisibilityArm.HYBRID:
            open_items = [g for g in self.subgoals.values() if g.status not in (SubgoalStatus.VERIFIED, SubgoalStatus.ABANDONED)]
            compact = self._plain_summary(state)
            if open_items:
                compact += " Open: " + "; ".join(f"{g.subgoal_id} ({g.status.value})" for g in open_items[:5]) + "."
            blocks.append(("evoh.state", compact + " Details: evoh_track; subgoals: evoh_commit; experience: evoh_recall."))
        if anchor and arm in (VisibilityArm.ALWAYS_ON, VisibilityArm.HYBRID, VisibilityArm.SELECTIVE_TOOLS):
            tools_hint = " Tools: evoh_track, evoh_commit, evoh_recall, evoh_note." if arm == VisibilityArm.SELECTIVE_TOOLS else ""
            blocks.append(("evoh.anchor", anchor + tools_hint))
        # Not truncated here: the sidecar applies the C12 caps (core.call_budget) and logs every omission.
        out = list(blocks)
        self.telemetry.rendered_chars += sum(len(t) for _k, t in out)
        return out

    def record_composition(self, comp: Mapping[str, Any]) -> None:
        if len(self.telemetry.composition) < 400:
            self.telemetry.composition.append({k: comp[k] for k in sorted(comp) if isinstance(comp[k], (int, float, str))})

    def summary(self) -> dict[str, Any]:
        state = self._state_fn(self.root)
        return {
            "session_id": self.session_id,
            "settings": self.settings.to_dict(),
            "belief": {k: self.belief_status(k, state)[0].value for k in ("compile", "tests")},
            "subgoals": {g.subgoal_id: g.status.value for g in self.subgoals.values()},
            "changed_files": len(self.changed_files),
            "notes": len(self.notes),
            "exposures": len(self.exposures),
            "experience_block_ids": [i.item_id for i in self.experience_block],
            "telemetry": {
                "model_calls": self.telemetry.model_calls,
                "rendered_chars": self.telemetry.rendered_chars,
                "verbs": dict(self.telemetry.verbs),
                "verb_errors": self.telemetry.verb_errors,
                "tool_events": self.telemetry.tool_events,
                "verifications": self.telemetry.verifications,
            },
        }

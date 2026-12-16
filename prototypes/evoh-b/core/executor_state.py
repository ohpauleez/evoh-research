"""Live executor-side Belief / Progress / Experience for one OpenCode session (full-p-plan §6.1, design §10.2–10.3).

The plugin forwards tool events; this module turns them into state and renders it per visibility arm.
Everything here is deterministic and makes no model calls.

- **Belief** is derived from observed verification commands (compile, tests). Each result is bound
  to a fast source-state fingerprint taken when it was observed; any later change to source or build
  files (by an edit tool or by a shell command) makes it `stale` (P14). Timeouts and missing
  summaries are `inconclusive`, never `failed`.
- **Progress** subgoals move only along `open -> active -> claimed -> verified | abandoned`
  (`bpe_se._LEGAL_TRANSITIONS`). Activating one subgoal returns the previously active one to `open`;
  it never marks earlier work verified (the EvoHarness `commit` defect). `verified` needs declared
  evidence kinds and minimum scope matched by fresh passing Belief. Undeclared goals can only be
  `evidence-linked`, not verified descriptions. Failing or stale checks open automatic obligations.
- **Experience** is a frozen, as-of retrieval over admitted entries; `recall` logs exposure only and
  `note` produces candidates, never admitted entries.
- **Profiles.** The repository's language/repository profile (`core/lang_profiles.py`, detected from the
  session root unless given) decides which files make Belief stale (`[files] state_extensions`,
  `state_filenames`, `skip_dirs`) and which build and test runners create Belief (`[build]
  verification_tools`): `java-maven` keeps Maven, Gradle, javac and OpenJML; `generic` adds pytest,
  npm/yarn/pnpm (and `node --test`), cargo, go and make at a basic level (exit status plus the runner's own
  summary line, never kernel-trusted).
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
from .lang_profiles import DEFAULT_PROFILE, LangProfile, detect_profile, load_profile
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

# The default (java-maven) file sets; a session uses its profile's.
_DEFAULT_FILES = load_profile(DEFAULT_PROFILE).files
_STATE_SKIP_DIRS = frozenset(_DEFAULT_FILES.skip_dirs)
_STATE_EXTS = frozenset(_DEFAULT_FILES.state_extensions)


MAX_HASHED_BYTES = 32 * 1024 * 1024


def source_state(root: Path, *, hash_since_ns: int | None = None, extensions: frozenset[str] | None = None,
                 filenames: frozenset[str] = frozenset(), skip_dirs: frozenset[str] | None = None) -> str:
    """Fast fingerprint of source and build files; bounded to MAX_STATE_FILES.

    Every file contributes (path, size, mtime, ctime, inode), which detects edits made by any means
    (edit tools, `sed -i`, `git checkout`, `cp -p`) without reading contents. File timestamps are
    coarse (a few milliseconds), so two same-size writes in one tick look identical; as git does for
    "racily clean" files, files modified at or after `hash_since_ns` (the session start) also
    contribute a content hash, up to MAX_HASHED_BYTES per call. `extensions`, `filenames` and `skip_dirs`
    default to the java-maven profile's sets (`profile_source_state` uses a profile's).
    """
    h = hashlib.sha256()
    count = 0
    hashed = 0
    root = Path(root)
    exts = _STATE_EXTS if extensions is None else extensions
    skip = _STATE_SKIP_DIRS if skip_dirs is None else skip_dirs
    # String paths, not pathlib: the same digest at about a tenth of the cost (pathlib dominated the walk).
    top = os.fspath(root)
    cut = len(os.path.join(top, ""))
    for dp, dns, fns in os.walk(root):
        dns[:] = sorted(d for d in dns if d not in skip)
        rel_dir = dp[cut:] + "/" if len(dp) > len(top) else ""
        for fn in sorted(fns):
            dot = fn.rfind(".")  # Path(fn).suffix
            if (fn[dot:] if 0 < dot < len(fn) - 1 else "") not in exts and fn not in filenames:
                continue
            p = os.path.join(dp, fn)
            try:
                st = os.stat(p)
            except OSError:
                continue
            h.update(f"{rel_dir}{fn}\0{st.st_size}\0{st.st_mtime_ns}\0{st.st_ctime_ns}\0{st.st_ino}\n".encode())
            if hash_since_ns is not None and st.st_mtime_ns >= hash_since_ns and hashed + st.st_size <= MAX_HASHED_BYTES:
                try:
                    with open(p, "rb") as fh:
                        h.update(hashlib.sha256(fh.read()).digest())
                    hashed += st.st_size
                except OSError:
                    pass
            count += 1
            if count >= MAX_STATE_FILES:
                h.update(b"truncated")
                return h.hexdigest()[:16]
    return h.hexdigest()[:16]


def profile_source_state(root: Path, profile: LangProfile, *, hash_since_ns: int | None = None) -> str:
    """`source_state` over the files of a language/repository profile."""
    f = profile.files
    return source_state(root, hash_since_ns=hash_since_ns, extensions=frozenset(f.state_extensions),
                        filenames=frozenset(f.state_filenames), skip_dirs=frozenset(f.skip_dirs))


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
#
# Test counts (S1): the build's own summary; else, for Maven and Gradle, the JUnit XML reports
# (`target/surefire-reports`, `target/failsafe-reports`, `build/test-results/**`) written while the
# command ran (never older ones; only when the start time is known); else a clean exit 0 counts only
# when every argument was understood and nothing narrows the run. Comments start only at the start of
# a word (`test#x` is one word). Environment assignments and `export`s outside `_ENV_ALLOWLIST`, and a
# changed `.mvn/maven.config` / `.mvn/jvm.config` for Maven, make the scope `unknown` and untrusted.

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
# Properties that change only Maven's console output, never which tests run or how results are reported.
_MVN_BENIGN_PROPS = frozenset({"-Dstyle.color"})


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
    assignments: list[str] = field(default_factory=list)  # names of leading `VAR=value` words
    redirect_targets: list[str] = field(default_factory=list)


# Environment variables a command may set without changing what a build or test runner does.
_ENV_ALLOWLIST = frozenset({"CI", "LANG", "TZ", "NO_COLOR", "TERM", "FORCE_COLOR", "JAVA_HOME"})


def _env_allowed(name: str) -> bool:
    return name in _ENV_ALLOWLIST or name.startswith("LC_")


_WORD_BREAKS = frozenset(" \t\n;&|()<>")


def _strip_shell_comments(command: str) -> str | None:
    """Drop comments as bash does: `#` starts one only at the start of an unquoted word (`test#x` is a word).

    None when the quoting cannot be followed (the command is then not analysable).
    """
    out: list[str] = []
    i, n = 0, len(command)
    quote = ""
    word_start = True
    while i < n:
        c = command[i]
        if quote:
            out.append(c)
            if quote == '"' and c == "\\" and i + 1 < n:
                out.append(command[i + 1])
                i += 2
                continue
            if c == quote:
                quote = ""
            i += 1
            continue
        if c == "\\":
            out.append(command[i:i + 2])
            i += 2
            word_start = False
            continue
        if c == "$" and command[i + 1:i + 2] == "'":
            return None  # ANSI-C quoting (`$'...'`) escapes quotes; not followed here
        if c in ("'", '"'):
            quote = c
            out.append(c)
            word_start = False
            i += 1
            continue
        if c == "#" and word_start:
            j = command.find("\n", i)
            if j < 0:
                break
            i = j
            continue
        out.append(c)
        word_start = c in _WORD_BREAKS
        i += 1
    if quote:
        return None
    return "".join(out)


def _split_shell(command: str) -> list[_Segment] | None:
    """Shell command -> simple-command segments with the operator before each; None if not analysable.

    Segments that only assign variables (`X=1; ...`) are kept with an empty `argv`.
    """
    if any(x in command for x in ("`", "$(", "<<", "<(", ">(")):
        return None
    stripped = _strip_shell_comments(command.replace("\r", " "))
    if stripped is None:
        return None
    lex = shlex.shlex(stripped.replace("\n", " ; "), posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    lex.commenters = ""  # comments were removed above; a mid-word `#` is part of the word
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
            if target and not target.isdigit():
                cur.redirect_targets.append(target)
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
                s.assignments.append(a0.split("=", 1)[0])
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
    return [s for s in segs if s.argv or s.assignments]


# Build and test runners beyond the JVM ones (generic profile): recognized for Belief, never kernel-trusted.
GENERIC_TOOLS = frozenset({"pytest", "unittest", "tox", "jest", "vitest", "npm", "yarn", "pnpm", "cargo", "go", "make", "node"})
JVM_TOOLS = frozenset({"mvn", "mvnw", "gradle", "gradlew", "javac", "openjml"})
# `node --test` (Node's built-in test runner) counts wherever the profile counts the npm family.
_TOOL_FAMILY = {"mvn-script": "mvn", "unittest": "pytest", "tox": "pytest", "jest": "npm", "vitest": "npm", "node": "npm"}
# Node options that take a separate value; preloading code (`--require`, `--import`, loaders) can print anything.
_NODE_VALUE_OPTS = frozenset({"-r", "--require", "--import", "--loader", "--experimental-loader", "--env-file", "-C",
                              "--conditions", "--test-reporter", "--test-reporter-destination", "--test-name-pattern",
                              "--test-skip-pattern", "--test-concurrency", "--test-timeout", "--test-shard"})
_NODE_PRELOAD_OPTS = frozenset({"-r", "--require", "--import", "--loader", "--experimental-loader"})


def _node_options(argv: Sequence[str]) -> list[str]:
    """The options given to `node` itself: everything before the first positional (script or test path)."""
    out: list[str] = []
    i = 1
    while i < len(argv) and argv[i].startswith("-"):
        out.append(argv[i])
        if argv[i] in _NODE_VALUE_OPTS and i + 1 < len(argv):
            out.append(argv[i + 1])
            i += 1
        i += 1
    return out


def _runner_argv(argv: Sequence[str]) -> list[str]:
    """Unwrap only exact, recognized runner prefixes; unknown wrapper flags stay unrecognized."""
    out = list(argv)
    if out[:2] in (["uv", "run"], ["poetry", "run"]):
        out = out[2:]
    if out[:1] == ["npx"] and len(out) > 1 and out[1] in ("jest", "vitest"):
        out = out[1:]
    if out and re.fullmatch(r"python(?:3(?:\.\d+)?)?", out[0].rsplit("/", 1)[-1]):
        if out[1:3] in (["-m", "pytest"], ["-m", "unittest"]):
            out = [out[2], *out[3:]]
    return out


def _tool_of(argv0: str, root: Path | None, openjml_bins: Sequence[str], argv: Sequence[str] = ()) -> str | None:
    base = argv0.rsplit("/", 1)[-1]
    if "/" not in argv0:
        if base in ("pytest", "py.test"):
            return "pytest"
        if base in ("npm", "yarn", "pnpm", "cargo", "go", "unittest", "tox", "jest", "vitest"):
            return base
        if base in ("make", "gmake"):
            return "make"
        if base == "node" and "--test" in _node_options(argv):
            return "node"  # `node --test`: the built-in test runner (any other `node` call is not a check)
    if re.fullmatch(r"python(?:3(?:\.\d+)?)?", base) and list(argv[1:3]) == ["-m", "pytest"]:
        return "pytest"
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


_MAVEN_CONFIG_PATH = re.compile(r"(?:^|/)\.mvn/(?:maven|jvm)\.config$")
_MAVEN_CONFIG_MENTION = re.compile(r"\.mvn/(?:maven|jvm)\.config\b")
_READ_ONLY_COMMANDS = frozenset({"cat", "head", "tail", "less", "more", "grep", "egrep", "fgrep", "rg", "ls", "wc", "stat",
                                 "file", "diff", "cmp", "md5sum", "sha256sum"})


def _writes_maven_config(command: str) -> bool:
    """True unless every mention of `.mvn/maven.config` / `.mvn/jvm.config` is an argument of a read-only command."""
    mentions = len(_MAVEN_CONFIG_MENTION.findall(command))
    if not mentions:
        return False
    segs = _split_shell(command)
    if segs is None:
        return True
    read_only = sum(sum(1 for a in s.argv[1:] if _MAVEN_CONFIG_MENTION.search(a)) for s in segs
                    if s.argv and s.argv[0].rsplit("/", 1)[-1] in _READ_ONLY_COMMANDS
                    and not any(_MAVEN_CONFIG_MENTION.search(t) for t in s.redirect_targets))
    return read_only < mentions


@dataclass
class _Build:
    tool: str
    argv: list[str]
    seg_index: int
    cwd: str | None
    piped_to: list[str] = field(default_factory=list)
    stdout_redirected: bool = False
    taint: list[str] = field(default_factory=list)
    # Reasons the build's scope is unknown (environment overrides): never trusted, never broader than `unknown`.
    scope_taint: list[str] = field(default_factory=list)


@dataclass
class _CommandAnalysis:
    builds: list[_Build]
    taint: list[str]  # reasons the output/exit cannot be attributed to the builds
    exits: list[int | None]  # per build: the build's exit status if attributable
    pipefail: bool = False


def _analyze_command(
    command: str, exit_code: int | None, output: str, *, root: Path | None, workdir: str | None,
    root_aliases: Sequence[Path | str], openjml_bins: Sequence[str], tools: frozenset[str] = JVM_TOOLS,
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
    env_changed: list[str] = []  # variables assigned or exported earlier in this command
    for idx, s in enumerate(segs):
        if not s.argv:  # `X=value` alone sets a shell variable; an already exported one reaches later commands
            env_changed.extend(a for a in s.assignments if not _env_allowed(a))
            if s.op_before in ("|", "|&"):
                taint.append("unrecognized pipeline stage (variable assignment)")
            last_build = None
            continue
        if s.op_before in ("|", "|&"):
            consumer = s.argv[0].rsplit("/", 1)[-1]
            if last_build is not None and last_build.seg_index == idx - 1 - len(last_build.piped_to):
                last_build.piped_to.append(consumer)
                if consumer not in _PASS_THROUGH_PIPES and consumer not in _FILTER_PIPES:
                    taint.append(f"output piped into {consumer!r}")
            elif consumer not in _PASS_THROUGH_PIPES and consumer not in _FILTER_PIPES and _benign(s.argv) is None:
                taint.append(f"unrecognized pipeline stage {consumer!r}")
            continue
        runner_argv = _runner_argv(s.argv)
        tool = _tool_of(runner_argv[0], root, openjml_bins, runner_argv) if runner_argv else None
        if tool == "openjml" and not any(a in ("-esc", "--esc") for a in runner_argv[1:]):
            tool = None
        if tool is not None and tool not in tools and _TOOL_FAMILY.get(tool, tool) not in tools:
            tool = None
        if tool is not None:
            b = _Build(tool, runner_argv, idx, cwd, stdout_redirected=s.stdout_redirected)
            if s.path_override:
                b.taint.append("PATH overridden for the build")
            overrides = [a for a in s.assignments if a != "PATH" and not _env_allowed(a)]
            if overrides:
                b.scope_taint.append(f"environment override {', '.join(dict.fromkeys(overrides))}")
            if env_changed:
                b.scope_taint.append(f"environment changed earlier in the command: {', '.join(dict.fromkeys(env_changed))}")
            builds.append(b)
            last_build = b
            continue
        last_build = None
        kind = _benign(s.argv)
        if kind is None:
            taint.append(f"unrecognized command {s.argv[0]!r} in the chain")
            continue
        if kind == "export":
            env_changed.extend(n for n in (a.split("=", 1)[0] for a in s.argv[1:]) if not _env_allowed(n))
        elif kind in ("cd", "pushd") and len(s.argv) >= 2:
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
    unparsed: list[str] = []
    benign_flags = frozenset({"-o", "--offline", "-q", "--quiet", "-B", "--batch-mode", "-ntp", "--no-transfer-progress",
                              "-am", "--also-make", "-amd", "--also-make-dependents", "-U", "--update-snapshots",
                              "-e", "--errors", "-X", "--debug", "-ff", "--fail-fast", "-fae", "--fail-at-end"})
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
            elif a in ("-P", "--activate-profiles"):
                unparsed.append(f"{a} {val}")  # profiles can change which tests run
            elif a in ("-rf", "--resume-from"):
                module = val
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
        elif a in ("-N", "--non-recursive"):
            module = "."
        elif a.startswith("-") and a not in benign_flags:
            unparsed.append(a)
        elif not a.startswith("-"):
            goals.append(a)
        i += 1
    for p in props:
        if p.startswith("-Dtest="):
            selector = p.split("=", 1)[1] or None
            if not selector:
                taint.append("empty -Dtest selection")
        name = p.split("=", 1)[0]
        if name in ("-Dgroups", "-DexcludedGroups", "-Dit.test", "-Dsurefire.excludesFile"):
            selector = p
            taint.append(f"narrowing test property {name}")
        if name == "-Dmaven.test.skip.exec" and p.partition("=")[2].lower() != "false":
            taint.append("test execution disabled by -Dmaven.test.skip.exec")
        known_props = {"-Dtest", "-DskipTests", "-Dmaven.test.skip", "-Dmaven.test.skip.exec", "-Dgroups", "-DexcludedGroups",
                       "-Dit.test", "-Dsurefire.excludesFile"} | _MVN_SUPPRESS_UNLESS_FALSE | _MVN_SUPPRESS_IF_FALSE | _MVN_BENIGN_PROPS
        if name not in known_props:
            unparsed.append(p)
    if unparsed:
        selector = "unparsed: " + " ".join(unparsed)
    unknown_goals = [g for g in goals if g != "clean" and not _MVN_TEST_GOAL.match(g) and not _MVN_COMPILE_GOAL.match(g)]
    if unknown_goals:
        selector = "unparsed goals: " + " ".join(unknown_goals)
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
            "log_file": log_file, "taint": taint, "fully_parsed": not unparsed and not unknown_goals}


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


# Surefire/Failsafe (`target/surefire-reports`, `target/failsafe-reports`) and Gradle (`build/test-results/**`)
# JUnit XML reports. Quiet builds (`mvn -q`) print no test summary on success, so these give the counts.
_REPORT_SKIP_DIRS = frozenset({".git", "node_modules", ".evoh", ".opencode", "src", ".idea", ".gradle", ".mvn",
                               "__pycache__", ".venv"})
MAX_REPORT_DIRS = 4_000
MAX_REPORT_FILES = 20_000
REPORT_END_SLACK_S = 1.0
_TESTSUITE_TAG = re.compile(r"<testsuite\b([^>]*)>")
_XML_ATTR = re.compile(r"""([\w:.-]+)\s*=\s*(?:"([^"]*)"|'([^']*)')""")
_TESTCASE = re.compile(r"<testcase\b([^>]*?)(/?)>")


@dataclass(frozen=True)
class TestReportTotals:
    """Counts from the JUnit XML reports one build wrote (only files written while it ran)."""

    tests: int
    bad: int  # failures + errors
    skipped: int
    files: int
    unreadable: int = 0
    failing: tuple[str, ...] = ()


def _report_dirs(root: Path) -> list[Path]:
    out: list[Path] = []
    stack = [root]
    seen = 0
    while stack and seen < MAX_REPORT_DIRS:
        d = stack.pop()
        seen += 1
        try:
            entries = sorted(os.scandir(d), key=lambda e: e.name)
        except OSError:
            continue
        for e in entries:
            try:
                if not e.is_dir(follow_symlinks=False) or e.name in _REPORT_SKIP_DIRS:
                    continue
            except OSError:
                continue
            here = Path(e.path)
            if e.name == "target":
                out.extend(p for p in (here / "surefire-reports", here / "failsafe-reports") if p.is_dir() and not p.is_symlink())
                continue  # build output: never searched further
            if e.name == "build":
                results = here / "test-results"
                if results.is_dir() and not results.is_symlink():
                    out.append(results)
                continue
            stack.append(here)
    return out


def _report_failing(text: str) -> list[str]:
    names: list[str] = []
    for m in _TESTCASE.finditer(text):
        if m.group(2):
            continue
        end = text.find("</testcase>", m.end())
        body = text[m.end(): end if end >= 0 else len(text)]
        if "<failure" in body or "<error" in body:
            attrs = {k: a or b for k, a, b in _XML_ATTR.findall(m.group(1))}
            name = ".".join(x for x in (attrs.get("classname", ""), attrs.get("name", "")) if x)
            if name:
                names.append(name)
    return names


def fresh_test_reports(root: Path | str, *, started_at: float, ended_at: float | None) -> TestReportTotals | None:
    """Totals of the JUnit XML reports under `root` written at or after `started_at` (and by `ended_at`).

    Reports are kept between builds, so only files modified while the command ran count; older ones belong to
    an earlier build and are ignored. None when no such report exists.
    """
    base = Path(root)
    if not base.is_dir():
        return None
    start_ns = int(started_at * 1_000_000_000)
    end_ns = int((ended_at + REPORT_END_SLACK_S) * 1_000_000_000) if ended_at is not None else None
    tests = bad = skipped = files = unreadable = 0
    failing: dict[str, None] = {}
    seen = 0
    for rd in _report_dirs(base):
        for f in sorted(rd.rglob("TEST-*.xml") if rd.name == "test-results" else rd.glob("TEST-*.xml")):
            seen += 1
            if seen > MAX_REPORT_FILES:
                break
            try:
                st = f.lstat()
            except OSError:
                continue
            if f.is_symlink() or st.st_mtime_ns < start_ns or (end_ns is not None and st.st_mtime_ns > end_ns):
                continue
            files += 1
            try:
                with f.open("rb") as fh:
                    head = fh.read(16_384).decode("utf-8", errors="replace")
                tag = _TESTSUITE_TAG.search(head)
                attrs = {k: a or b for k, a, b in _XML_ATTR.findall(tag.group(1))} if tag else {}
                n, fl, er, sk = (int(attrs.get(k) or 0) for k in ("tests", "failures", "errors", "skipped"))
                if tag is None or "tests" not in attrs or min(n, fl, er, sk) < 0:
                    raise ValueError("no testsuite counts")
            except (OSError, ValueError):
                unreadable += 1
                continue
            tests, bad, skipped = tests + n, bad + fl + er, skipped + sk
            if fl + er and len(failing) < MAX_FAILING_LISTED and st.st_size <= 4_000_000:
                try:
                    for name in _report_failing(f.read_text(encoding="utf-8", errors="replace")):
                        failing.setdefault(name, None)
                except OSError:
                    pass
    if not files:
        return None
    return TestReportTotals(tests, bad, skipped, files, unreadable, tuple(failing)[:MAX_FAILING_LISTED])


def _classify_build(
    *, tool: str, wants_tests: bool, wants_compile: bool, output: str, exit_status: int | None, truncated: bool,
    quiet: bool, coverage: str, scope: str, cmd: str, output_trusted: bool, filtered: bool, javac: bool = False,
    reports: TestReportTotals | None = None, fully_parsed: bool = True, killed: bool = False,
) -> list[tuple[str, SignalStatus, str, tuple[str, ...]]]:
    """(kind, status, summary, failing) for one recognized build, before trust downgrades.

    Test counts come from the build's own summary, else from `reports` (fresh JUnit XML files). Without
    either, a clean exit 0 counts as a pass only when every argument was understood (`fully_parsed`).
    """
    out: list[tuple[str, SignalStatus, str, tuple[str, ...]]] = []
    text = output if output_trusted else ""
    timed_out = _timed_out(output, exit_status, killed)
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
            if run <= skipped:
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
                    ("tests", SignalStatus.FAILED, "test failures reported", _failing_tests(text) or (reports.failing if reports else ()))]
        if reports is not None:
            run, bad, skipped = reports.tests, reports.bad, reports.skipped
            src = f"{reports.files} fresh test report(s)"
            out.append(("compile", SignalStatus.PASSED, "compiled (tests ran)", ()))
            if reports.unreadable:
                out.append(("tests", SignalStatus.INCONCLUSIVE, f"{reports.unreadable} fresh test report(s) unreadable", ()))
            elif bad > 0:
                out.append(("tests", SignalStatus.FAILED, f"{bad} of {run} failed ({skipped} skipped; {src})",
                            _failing_tests(text) or reports.failing))
            elif run - skipped <= 0:
                out.append(("tests", SignalStatus.INCONCLUSIVE, f"no tests executed ({src})", ()))
            elif (build_failed and not build_ok) or exit_status not in (None, 0):
                out.append(("tests", SignalStatus.FAILED, f"{run - skipped} ran, build failed after tests ({src})", ()))
            elif exit_status is None:
                out.append(("tests", SignalStatus.INCONCLUSIVE, f"{run - skipped} ran ({src}); no attributable exit status", ()))
            else:
                out.append(("tests", SignalStatus.PASSED, f"{run - skipped} passed ({skipped} skipped; {src})", ()))
            return out
        if ("No tests" in text and "were executed" in text) or "No tests matching" in text:
            return [("compile", SignalStatus.PASSED, "compiled", ()), ("tests", SignalStatus.INCONCLUSIVE, "no tests matched", ())]
        if exit_status == 0 and not build_failed and not truncated and not (banner_needed and not build_ok):
            if not fully_parsed:
                return [("compile", SignalStatus.PASSED, "compiled", ()),
                        ("tests", SignalStatus.INCONCLUSIVE, "exit 0 with unparsed arguments and no test count", ())]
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


# Generic runners: what a command asks for, and the runner's own summary line.
_PYTEST_SUMMARY = re.compile(r"^=+ (.*?) in [\d.]+s(?: \([^)]*\))? =+\s*$", re.M)
_PYTEST_COUNT = re.compile(r"(\d+) (passed|failed|errors?|skipped|xfailed|xpassed|deselected)")
_PYTEST_FAILED = re.compile(r"^(?:FAILED|ERROR) (\S+)", re.M)
_CARGO_RESULT = re.compile(r"^test result: (?:ok|FAILED)\. (\d+) passed; (\d+) failed; (\d+) ignored", re.M)
_CARGO_FAILED = re.compile(r"^test (\S+) \.\.\. FAILED$", re.M)
_GO_FAILED = re.compile(r"^--- FAIL: (\S+)", re.M)
_GO_PKG = re.compile(r"^(ok|FAIL|\?)\s+\S+", re.M)
_JEST_TESTS = re.compile(r"^Tests:\s+(?:(\d+) failed, )?(?:(\d+) skipped, )?(?:(\d+) passed, )?(\d+) total", re.M)
# `node --test` counters: TAP (`# pass 2`) and spec (`ℹ pass 2`) reporters; failing tests: TAP `not ok N - name`
# (also nested, indented) and the spec reporter's `✖ name (1.2ms)`.
_NODE_COUNT = re.compile(r"(?m)^(?:#|ℹ) (tests|suites|pass|fail|cancelled|skipped|todo) (\d+)\s*$")
_NODE_FAILED = re.compile(r"(?m)^\s*not ok \d+ - (.+?)(?: # .*)?\s*$|^✖ (.+?) \([\d.]+m?s\)\s*$")


def _generic_request(tool: str, argv: Sequence[str]) -> tuple[bool, bool, str | None]:
    """Compatibility projection of the fail-closed request parser."""
    tests, compile_, _, selector = _generic_details(tool, _runner_argv(argv))
    return tests, compile_, selector


def _scope_args(args: Sequence[str], *, module_opts: frozenset[str] = frozenset(),
                benign: frozenset[str] = frozenset()) -> tuple[str | None, str | None]:
    """All unconsumed input narrows scope; never guess that an unknown flag is harmless."""
    module = None
    selectors: list[str] = []
    i = 0
    while i < len(args):
        arg = args[i]
        key, sep, value = arg.partition("=")
        if key in module_opts:
            module = value if sep else args[i + 1] if i + 1 < len(args) else "?"
            i += 1 if sep else 2
            continue
        if arg not in benign:
            selectors.append(arg)
        i += 1
    return module, " ".join(selectors) or None


def _generic_details(tool: str, argv: Sequence[str]) -> tuple[bool, bool, str | None, str | None]:
    """(tests, compile, module, selector). A full scope requires every token to be understood."""
    args = list(argv[1:])
    quiet = frozenset({"-q", "--quiet", "-v", "--verbose"})
    if tool in ("pytest", "unittest", "tox", "jest", "vitest"):
        benign = quiet | ({"discover"} if tool == "unittest" else {"run"} if tool == "vitest" else set())
        module, selector = _scope_args(args, benign=frozenset(benign))
        return True, False, module, selector
    if tool == "node":
        # Bare `node --test` runs the default test-file patterns (full); paths, name/skip patterns, `--test-only`,
        # shards and every other argument narrow it. Only the parseable reporters (tap, spec) are understood.
        known = {"--test", "--test-reporter=tap", "--test-reporter=spec", "--experimental-test-coverage", "--no-warnings"}
        rest: list[str] = []
        i = 0
        while i < len(args):
            a = args[i]
            if a == "--test-reporter" and i + 1 < len(args) and args[i + 1] in ("tap", "spec"):
                i += 2
                continue
            if a not in known and not re.fullmatch(r"--test-(?:concurrency|timeout)=\d+", a):
                rest.append(a)
            i += 1
        return True, False, None, " ".join(rest) or None
    if tool in ("npm", "yarn", "pnpm"):
        actions = {"test", "t", "build", "compile", "typecheck", "tsc"}
        idx = next((i for i, a in enumerate(args) if a in actions or a.startswith("test:")), None)
        if idx is None:
            return False, False, None, None
        action = args[idx]
        rest = args[:idx] + args[idx + 1:]
        if rest[:1] == ["run"]:
            rest = rest[1:]
        module, selector = _scope_args(rest, module_opts=frozenset({"--workspace", "-w", "--prefix", "--filter"}), benign=quiet)
        if action.startswith("test:"):
            selector = selector or action
        return action in ("test", "t") or action.startswith("test:"), action in actions - {"test", "t"}, module, selector
    if tool in ("cargo", "go"):
        action = args[0] if args else ""
        rest = args[1:]
        module, selector = _scope_args(rest, module_opts=frozenset({"-p", "--package", "--manifest-path"}) if tool == "cargo" else frozenset(),
                                       benign=quiet | ({"./..."} if tool == "go" else set()))
        if tool == "go" and rest and selector is not None:
            paths = [a for a in rest if a.startswith("./") and a != "./..."]
            if paths and all(a in paths or a in quiet for a in rest):
                module, selector = ",".join(paths), None
        if tool == "go" and "./..." not in rest and module is None and selector is None:
            module = "."  # without an explicit ./..., go test covers only the current package
        return action == "test", action in ("test", "build", "check", "vet"), module, selector
    if tool == "make":
        targets = [a for a in args if a in ("test", "tests", "check", "all", "build", "compile")]
        rest = [a for a in args if a not in targets]
        module, selector = _scope_args(rest, module_opts=frozenset({"-C", "--directory"}), benign=quiet)
        return bool(set(targets) & {"test", "tests", "check"}), not targets or bool(set(targets) & {"all", "build", "compile"}), module, selector
    return False, False, None, None


def _gradle_details(argv: Sequence[str]) -> tuple[bool, bool, str | None, str | None, bool]:
    """Gradle task paths and project switches identify modules; `--tests X` selects; all other unknowns narrow.

    The last item says whether every argument was understood.
    """
    args = list(argv[1:])
    tasks = [a for a in args if re.fullmatch(r"(?::?[\w.-]+:)*(?:test|check|build|classes|assemble|compile\w*)", a)]
    rest = [a for a in args if a not in tasks]
    selections: list[str] = []
    others: list[str] = []
    i = 0
    while i < len(rest):
        key, sep, value = rest[i].partition("=")
        if key == "--tests":
            selections.append(value if sep else rest[i + 1] if i + 1 < len(rest) else "?")
            i += 1 if sep else 2
            continue
        others.append(rest[i])
        i += 1
    module, unparsed = _scope_args(others, module_opts=frozenset({"-p", "--project-dir"}),
                                   benign=frozenset({"-q", "--quiet", "--offline", "--no-daemon"}))
    task_modules = [t.rsplit(":", 1)[0].strip(":").replace(":", "/") for t in tasks if ":" in t.strip(":")]
    module = module or (",".join(task_modules) if task_modules else None)
    tests = any(t.rsplit(":", 1)[-1] in ("test", "check", "build") for t in tasks)
    if "-x" in args or "--exclude-task" in args:
        tests = False
    selector = " ".join([*(f"--tests {s}" for s in selections), *([unparsed] if unparsed else [])]) or None
    return tests, bool(tasks), module, selector, unparsed is None


def _generic_totals(tool: str, text: str) -> tuple[int, int, int] | None:
    """(run, failed, skipped) from the runner's own summary, when it printed one."""
    if tool == "pytest":
        found = _PYTEST_SUMMARY.findall(text)
        if not found:
            return None
        counts: dict[str, int] = {}
        for n, kind in _PYTEST_COUNT.findall(found[-1]):
            counts[kind.rstrip("s") if kind.startswith("error") else kind] = int(n)
        bad = counts.get("failed", 0) + counts.get("error", 0)
        return counts.get("passed", 0) + bad + counts.get("xfailed", 0) + counts.get("xpassed", 0), bad, counts.get("skipped", 0)
    if tool == "cargo":
        rows = _CARGO_RESULT.findall(text)
        if not rows:
            return None
        p, f, i = (sum(int(r[k]) for r in rows) for k in range(3))
        return p + f, f, i
    if tool == "go":
        pkgs = _GO_PKG.findall(text)  # per package: ok | FAIL | ? (no test files)
        if not pkgs:
            return None
        return sum(1 for x in pkgs if x in ("ok", "FAIL")), sum(1 for x in pkgs if x == "FAIL"), sum(1 for x in pkgs if x == "?")
    if tool == "unittest":
        run = re.search(r"(?m)^Ran (\d+) tests? in [\d.]+s", text)
        if run:
            bad = sum(int(n) for n in re.findall(r"(?:failures|errors)=(\d+)", text))
            skipped = re.search(r"skipped=(\d+)", text)
            omitted = int(skipped.group(1)) if skipped else 0
            return max(0, int(run.group(1)) - omitted), bad, omitted
    m = _JEST_TESTS.search(text)
    if m:
        failed, skipped, total = int(m.group(1) or 0), int(m.group(2) or 0), int(m.group(4))
        return total - skipped, failed, skipped
    return None


def _node_test_totals(text: str) -> tuple[int, int, int] | None:
    """`node --test` summary: TAP (`# pass N`) or spec (`ℹ pass N`) counter lines; the last value of each counts."""
    counts = {k: int(n) for k, n in _NODE_COUNT.findall(text)}
    if "pass" not in counts or "fail" not in counts:
        return None
    bad = counts["fail"] + counts.get("cancelled", 0)
    return counts["pass"] + bad, bad, counts.get("skipped", 0) + counts.get("todo", 0)


def _generic_failing(tool: str, text: str) -> tuple[str, ...]:
    if tool == "node":
        names = [a or b for a, b in _NODE_FAILED.findall(text)]
        return tuple(dict.fromkeys(n for n in names if n))[:MAX_FAILING_LISTED]
    rx = {"pytest": _PYTEST_FAILED, "cargo": _CARGO_FAILED, "go": _GO_FAILED}.get(tool)
    return tuple(dict.fromkeys(rx.findall(text)))[:MAX_FAILING_LISTED] if rx is not None else ()


# A run that timed out or was killed is inconclusive, never failed. The signals are the tool's metadata
# (`timeout`, `killed`, a terminating signal), the exit statuses of `timeout(1)` and SIGKILL, and explicit
# run-level timeout reports at the start of a line: the shell tool's own message, Surefire's fork timeout,
# Go's test-binary timeout, pytest-timeout's run abort and Gradle's task timeout. A word such as `timeout`
# anywhere else (a test name, a temporary path, `SocketTimeoutException`) is not a timeout.
_TIMEOUT_REPORT = re.compile(
    r"(?m)^(?:Command timed out(?: after [\d.]+ seconds)?\.|Command was killed\b"
    r"|(?:bash|shell) tool terminated command after exceeding timeout"
    r"|(?:\[ERROR\]\s+)?There (?:was|were) (?:a )?timeouts? (?:or other error )?in the fork"
    r"|panic: test timed out after\b|\+{5,} Timeout \+{5,}\s*$|Timeout has been exceeded)")


def _timed_out(output: str, exit_status: int | None, killed: bool = False) -> bool:
    return killed or exit_status in (124, 137) or _TIMEOUT_REPORT.search(output) is not None


def _classify_generic(
    *, tool: str, wants_tests: bool, wants_compile: bool, output: str, exit_status: int | None, truncated: bool,
    output_trusted: bool, filtered: bool, killed: bool = False,
) -> list[tuple[str, SignalStatus, str, tuple[str, ...]]]:
    """Basic Belief for a generic runner: its summary line when it printed one, else its exit status."""
    text = output if output_trusted else ""
    if _timed_out(output, exit_status, killed):
        return [("tests" if wants_tests else "compile", SignalStatus.INCONCLUSIVE, "timed out", ())]
    compiled_lang = tool in ("cargo", "go")
    if wants_tests:
        totals = _node_test_totals(text) if tool == "node" else _generic_totals(tool, text)
        out: list[tuple[str, SignalStatus, str, tuple[str, ...]]] = []
        if totals is not None:
            run, bad, skipped = totals
            if compiled_lang:
                out.append(("compile", SignalStatus.PASSED, "compiled (tests ran)", ()))
            if bad > 0:
                return out + [("tests", SignalStatus.FAILED, f"{bad} of {run} failed ({skipped} skipped)", _generic_failing(tool, text))]
            if run == 0:
                return out + [("tests", SignalStatus.INCONCLUSIVE, "no tests executed", ())]
            if exit_status not in (None, 0):
                return out + [("tests", SignalStatus.FAILED, f"{run} ran, exit {exit_status}", ())]
            if exit_status is None or filtered or truncated:
                return out + [("tests", SignalStatus.INCONCLUSIVE, f"{run} ran; no attributable exit status or full output", ())]
            return out + [("tests", SignalStatus.PASSED, f"{run} passed ({skipped} skipped)", ())]
        if exit_status is None:
            return [("tests", SignalStatus.INCONCLUSIVE, "no test summary and no exit status", ())]
        if exit_status != 0:
            return [("tests", SignalStatus.FAILED, f"exit {exit_status}", _generic_failing(tool, text))]
        if tool in ("pytest", "unittest", "node") or truncated:
            return [("tests", SignalStatus.INCONCLUSIVE, "exit 0 without the runner's summary line", ())]
        return [("tests", SignalStatus.PASSED, "exit 0", ())]
    if exit_status is None:
        return [("compile", SignalStatus.INCONCLUSIVE, "no exit status", ())]
    if exit_status != 0:
        return [("compile", SignalStatus.FAILED, f"build failed (exit {exit_status})", ())]
    return [("compile", SignalStatus.PASSED, "built (exit 0)", ())]


_LOCATION_OPTS: Mapping[str, tuple[str, ...]] = {
    "npm": ("--prefix",), "yarn": ("--cwd",), "pnpm": ("--dir", "-C"), "make": ("-C", "--directory"),
    "cargo": ("--manifest-path",), "gradle": ("-p", "--project-dir"), "gradlew": ("-p", "--project-dir"),
}


def _location_args(tool: str, argv: Sequence[str]) -> list[str]:
    """Values of the options that move a runner to another directory or project file."""
    opts = _LOCATION_OPTS.get(tool, ())
    out: list[str] = []
    args = list(argv[1:])
    i = 0
    while i < len(args):
        key, sep, val = args[i].partition("=")
        if key in opts:
            if sep:
                out.append(val)
            elif i + 1 < len(args):
                out.append(args[i + 1])
                i += 1
        elif tool == "make" and args[i].startswith("-C") and len(args[i]) > 2:
            out.append(args[i][2:])
        i += 1
    return out


def _pytest_deselected(text: str) -> int:
    found = _PYTEST_SUMMARY.findall(text)
    if not found:
        return 0
    return sum(int(n) for n, kind in _PYTEST_COUNT.findall(found[-1]) if kind == "deselected")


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
    tools: Sequence[str] | None = None,
    started_at: float | None = None,
    ended_at: float | None = None,
    maven_scope_taint: Sequence[str] = (),
    timed_out: bool = False,
) -> list[VerificationObservation]:
    """Verification results carried by one shell call (zero or more observations; see the rules above).

    A test run that compiled also yields a passing `compile` observation; a compilation error inside
    a test run yields a failing `compile` and an `inconclusive` `tests` observation. Test counts come
    from the runner's own summary; for Maven and Gradle, else from the JUnit XML reports written while
    the command ran (`started_at`..`ended_at`, epoch seconds; ignored when the start is unknown). Without
    counts, a clean attributable exit 0 passes only when every argument was understood (quiet Maven
    builds print nothing on success). `tools` are the runners that count (a profile's
    `verification_tools`; default: the JVM ones). `maven_scope_taint` (e.g. a changed `.mvn/maven.config`)
    makes every Maven build's scope `unknown` and untrusted. `timed_out` is the shell tool's own report that the
    call timed out or was killed (its metadata); such a run is inconclusive.
    """
    cmd = command.strip()
    bins = tuple(openjml_bins) if openjml_bins is not None else configured_openjml_bins()
    output = _ANSI.sub("", output or "")
    ana = _analyze_command(cmd, exit_code, output, root=Path(root) if root is not None else None, workdir=workdir,
                           root_aliases=root_aliases, openjml_bins=bins,
                           tools=JVM_TOOLS if tools is None else frozenset(tools))
    if ana is None or not ana.builds:
        return []
    roots: list[Path | str] = [*([Path(root)] if root is not None else []), *root_aliases]
    single = len(ana.builds) == 1
    obs: list[VerificationObservation] = []
    for b, exit_status in zip(ana.builds, ana.exits):
        filtered = any(p not in _PASS_THROUGH_PIPES for p in b.piped_to)
        reasons = list(ana.taint) + list(b.taint)
        scope_reasons = list(b.scope_taint)
        if filtered:
            reasons.append(f"output filtered through {', '.join(p for p in b.piped_to if p not in _PASS_THROUGH_PIPES)}")
        details: dict[str, Any] = {}
        fully_parsed = True
        if b.tool in ("mvn", "mvnw", "mvn-script"):
            details = _maven_details(b.argv, b.cwd, Path(root) if root is not None else None, roots)
            reasons += details["taint"]
            scope_reasons += list(maven_scope_taint)
            fully_parsed = details["fully_parsed"]
        if b.tool == "node":
            preload = [a for a in _node_options(b.argv) if a.split("=", 1)[0] in _NODE_PRELOAD_OPTS]
            if preload:
                scope_reasons.append(f"code preloaded into the test runner ({preload[0]})")
        for loc in _location_args(b.tool, b.argv):
            if loc.startswith(("~", "$")):
                reasons.append(f"{b.tool} location {loc!r} cannot be resolved")
            elif roots:
                path = os.path.normpath(loc if loc.startswith("/") else os.path.join(b.cwd or str(roots[0]), loc))
                if not _inside(path, roots):
                    reasons.append(f"{b.tool} location {loc!r} points outside the workspace")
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
                wants_tests, wants_compile, module, selector, fully_parsed = _gradle_details(b.argv)
                quiet = "-q" in b.argv or "--quiet" in b.argv
            elif b.tool in GENERIC_TOOLS:
                wants_tests, wants_compile, module, selector = _generic_details(b.tool, b.argv)
                quiet = False
            else:  # javac
                wants_tests, wants_compile, module, selector, quiet = False, True, None, None, True
            if not (wants_tests or wants_compile):
                continue
            if not module and b.cwd:
                matched_root = next((r for r in roots if _inside(b.cwd, [r])), None)
                if matched_root is not None:
                    relative = os.path.relpath(b.cwd, str(matched_root))
                    module = relative if relative != "." else None
                elif not roots:
                    module = b.cwd
            if not module and root is None and re.search(r"(?:^|[;&|]\s*)\s*(?:cd|pushd)\s", cmd):
                module = "?"  # an unresolved working-directory change cannot prove repository-wide scope
            if b.tool == "pytest" and not selector and output_trusted:
                deselected = _pytest_deselected(output)
                if deselected:
                    selector = f"deselected: {deselected}"  # configuration (addopts, hooks) narrowed the run
            coverage, scope = _scope_of(module, selector)
            if b.tool in GENERIC_TOOLS:
                items = _classify_generic(tool=b.tool, wants_tests=wants_tests, wants_compile=wants_compile, output=output,
                                          exit_status=exit_status, truncated=truncated, output_trusted=output_trusted,
                                          filtered=filtered, killed=timed_out)
            else:
                reports = None
                if wants_tests and started_at is not None and root is not None and b.tool != "javac":
                    reports = fresh_test_reports(root, started_at=started_at, ended_at=ended_at)
                items = _classify_build(tool=b.tool, wants_tests=wants_tests, wants_compile=wants_compile, output=output,
                                        exit_status=exit_status, truncated=truncated, quiet=quiet, coverage=coverage,
                                        scope=scope, cmd=cmd, output_trusted=output_trusted, filtered=filtered,
                                        javac=b.tool == "javac", reports=reports, fully_parsed=fully_parsed,
                                        killed=timed_out)
        if scope_reasons:
            coverage, scope = f"unknown: {scope_reasons[0]}", "unknown"
        if b.tool == "mvn-script":
            reasons.append("mvn is a workspace script")
        kernel_tool = b.tool in ("mvn", "openjml")
        trusted = kernel_tool and not reasons and not scope_reasons
        for kind, status, summary, failing in items:
            if status == SignalStatus.PASSED and reasons:
                status, summary = SignalStatus.INCONCLUSIVE, f"{summary}; not attributable: {reasons[0]}"
            obs.append(VerificationObservation(kind, status, coverage, cmd, summary, failing, scope=scope, tool=b.tool,
                                               trusted=trusted, module=module, test_selector=selector,
                                               untrusted_reason="; ".join([*reasons, *scope_reasons][:3]) if not trusted else ""))
    return obs


# --------------------------------------------------------------------------------------------------
# Session state
# --------------------------------------------------------------------------------------------------


def _detect(root: Path) -> LangProfile:
    """The root's profile; an unreadable configuration leaves the decision to the repository's marker files."""
    from .config import ConfigError
    from .lang_profiles import ProfileError

    try:
        return detect_profile(root)
    except (ConfigError, ProfileError):
        return detect_profile(root, profile_cfg={})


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
    required_kinds: tuple[str, ...] = ()
    evidence_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class ExperienceItem:
    item_id: str
    cue: str
    procedure: str
    score: float = 0.0
    scope: str = ""  # preserve source identity when independent stores reuse an id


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
        profile: LangProfile | None = None,
    ) -> None:
        self.session_id = session_id
        self.root = Path(root)
        # The repository's language/repository profile: the files that make Belief stale, the runners that count.
        self.profile = profile if profile is not None else _detect(self.root)
        self.verification_tools = frozenset(self.profile.build.verification_tools)
        # Other spellings of the same workspace (e.g. the recorded path when a trace is replayed
        # elsewhere): shell `workdir`/`cd` inside any of them counts as inside the workspace.
        self.root_aliases = tuple(root_aliases)
        self.openjml_bins = tuple(openjml_bins) if openjml_bins is not None else None
        self.settings = settings
        self.policies = policies or DeclarativePolicies()
        # Files written since shortly before the session started are content-hashed (see source_state).
        since = time.time_ns() - 2_000_000_000
        self._state_fn = state_fn or (lambda r: profile_source_state(r, self.profile, hash_since_ns=since))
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
        # `.mvn/maven.config` and `.mvn/jvm.config` add arguments to every Maven build: a change during the
        # session (against this first fingerprint, or any edit or shell write that touches them) taints Maven.
        self.maven_config_baseline = self._maven_config_fp()
        self.maven_config_touched = False

    # ---- durable state (transport independent; parsing/transition rules remain below) ---------

    def to_state(self) -> dict[str, Any]:
        """Lossless JSON-ready state, including evidence fingerprints and historical references.

        Settings, callbacks and policy are supplied by the owner on reopen; they are not executable
        data in a saved record. Keep all dataclass fields so new evidence requirements survive too.
        """
        from dataclasses import asdict

        def entry(e: BeliefEntry) -> dict[str, Any]:
            row = asdict(e)
            row["observation"]["status"] = e.observation.status.value
            return row

        entries = {e.entry_id: entry(e) for e in [*self.belief_history.values(), *self.belief.values(), *self.belief_by_scope.values()]}
        return {"schema": "evoh.executor_session/v1", "seq": self._seq,
                "entries": list(entries.values()), "history_ids": list(self.belief_history),
                "belief_ids": {k: e.entry_id for k, e in self.belief.items()},
                "scope_ids": [{"kind": k, "scope": s, "id": e.entry_id} for (k, s), e in self.belief_by_scope.items()],
                "changed_files": list(self.changed_files),
                "subgoals": [{**asdict(g), "status": g.status.value} for g in self.subgoals.values()],
                "notes": list(self.notes), "exposures": list(self.exposures),
                "experience_block": [asdict(x) for x in self.experience_block], "telemetry": asdict(self.telemetry),
                "maven_config": {"baseline": self.maven_config_baseline, "touched": self.maven_config_touched}}

    def restore_state(self, raw: Mapping[str, Any]) -> None:
        """Rehydrate a state written by `to_state`; never infer passes from a lossy summary.

        The owner must use the original fingerprint epoch when constructing the session's state_fn.
        Unknown dataclass fields are ignored for rolling upgrades, but invalid evidence is refused.
        """
        from dataclasses import fields

        def known(cls: Any, row: Mapping[str, Any]) -> dict[str, Any]:
            declared = {f.name: f for f in fields(cls)}
            return {k: tuple(v) if isinstance(declared[k].default, tuple) and isinstance(v, list) else v
                    for k, v in row.items() if k in declared}

        if raw.get("schema") != "evoh.executor_session/v1":
            raise ValueError("unsupported executor session state schema")
        entries: dict[str, BeliefEntry] = {}
        for row in raw.get("entries") or ():
            ob = dict(row["observation"])
            ob["status"] = SignalStatus(ob["status"])
            ob["failing"] = tuple(ob.get("failing") or ())
            ent = BeliefEntry(str(row["entry_id"]), VerificationObservation(**known(VerificationObservation, ob)),
                              str(row["state_fp"]), float(row["observed_at"]))
            entries[ent.entry_id] = ent
        belief = {str(k): entries[str(e)] for k, e in (raw.get("belief_ids") or {}).items()}
        scoped = {(str(r["kind"]), str(r["scope"])): entries[str(r["id"])] for r in raw.get("scope_ids") or ()}
        history = {str(e): entries[str(e)] for e in raw.get("history_ids") or ()}
        goals = {}
        for row in raw.get("subgoals") or ():
            g = dict(row)
            g["status"] = SubgoalStatus(g["status"])
            goal = Subgoal(**known(Subgoal, g))
            goals[goal.subgoal_id] = goal
        self.belief, self.belief_by_scope, self.belief_history = belief, scoped, history
        self.subgoals = goals
        self._seq = max(int(raw.get("seq") or 0), max((int(e.rsplit(":", 1)[-1]) for e in entries), default=0))
        self.changed_files = dict.fromkeys(str(p) for p in raw.get("changed_files") or ())
        self.notes = [dict(n) for n in raw.get("notes") or ()]
        self.exposures = [dict(e) for e in raw.get("exposures") or ()]
        self.experience_block = tuple(ExperienceItem(**known(ExperienceItem, x)) for x in raw.get("experience_block") or ())
        self.telemetry = SessionTelemetry(**known(SessionTelemetry, raw.get("telemetry") or {}))
        mvn_cfg = raw.get("maven_config")
        if isinstance(mvn_cfg, Mapping):
            if isinstance(mvn_cfg.get("baseline"), str):
                self.maven_config_baseline = mvn_cfg["baseline"]
            self.maven_config_touched = bool(mvn_cfg.get("touched"))

    # ---- observation ------------------------------------------------------------------------

    def observe_tool(
        self,
        *,
        tool: str,
        status: str,
        tool_input: Mapping[str, Any],
        output: str,
        metadata: Mapping[str, Any] | None = None,
        started_at: float | None = None,
        ended_at: float | None = None,
    ) -> list[str]:
        """Update Belief from one completed tool call. Returns the Belief entry ids it created.

        `started_at`/`ended_at` (epoch seconds) bound the call; with a known start, Maven and Gradle test
        counts may come from the JUnit XML reports written during the call.
        """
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
        # The shell tool reports a timeout, a kill or a terminating signal in its metadata (OpenCode V2: `timeout`,
        # `killed`, `signal`); output text is never taken as a timeout signal on its own.
        stopped = meta.get("timeout") is True or bool(meta.get("killed")) or (exit_code is None and bool(meta.get("signal")))
        workdir = tool_input.get("workdir") if isinstance(tool_input.get("workdir"), str) else None
        if _writes_maven_config(command):
            self.maven_config_touched = True
        created: list[str] = []
        state = self._state_fn(self.root)
        for ob in classify_shell_verification(command, output, exit_code=exit_code, truncated=bool(meta.get("truncated")),
                                              root=self.root, workdir=workdir, root_aliases=self.root_aliases,
                                              openjml_bins=self.openjml_bins, tools=self.verification_tools,
                                              started_at=started_at, ended_at=ended_at,
                                              maven_scope_taint=self._maven_scope_taint(), timed_out=stopped):
            self._seq += 1
            entry = BeliefEntry(f"belief:{ob.kind}:{self._seq}", ob, state, self._clock())
            self.belief_history[entry.entry_id] = entry
            self.belief_by_scope[(ob.kind, ob.scope)] = entry
            # Tier A9: a targeted test pass must not erase a fresh full/module failure on the same state.
            prev = self.belief.get(ob.kind)
            if (
                ob.kind == "tests"
                and ob.scope != "full"
                and ob.status == SignalStatus.PASSED
                and prev is not None
                and prev.state_fp == state
                and (prev.observation.scope == "full" or
                     prev.observation.scope == "module" and ob.scope != "module")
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
        if _MAVEN_CONFIG_PATH.search(rel):
            self.maven_config_touched = True
        self.changed_files.pop(rel, None)
        self.changed_files[rel] = None
        while len(self.changed_files) > 200:
            self.changed_files.pop(next(iter(self.changed_files)))

    def _maven_config_fp(self) -> str:
        h = hashlib.sha256()
        for name in ("maven.config", "jvm.config"):
            p = self.root / ".mvn" / name
            try:
                h.update(name.encode() + b"\0" + p.read_bytes() + b"\0")
            except OSError:
                h.update(name.encode() + b"\0absent\0")
        return h.hexdigest()[:16]

    def _maven_scope_taint(self) -> list[str]:
        if self.maven_config_touched or self._maven_config_fp() != self.maven_config_baseline:
            return [".mvn/maven.config or .mvn/jvm.config changed during the session"]
        return []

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
        scope_order = {"unknown": -1, "targeted": 0, "module": 1, "full": 2}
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
        order = {"unknown": -1, "targeted": 0, "module": 1, "full": 2}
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
        scope_rank = {"unknown": -1, "targeted": 0, "module": 1, "full": 2}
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
                if ob.required_scope is not None:
                    if scope_rank.get(entry.observation.scope, 0) < scope_rank.get(ob.required_scope, 0):
                        can_close = False
                    elif (
                        ob.required_scope in ("targeted", "module")
                        and entry.observation.scope == ob.required_scope
                        and ob.required_coverage
                        and entry.observation.coverage != ob.required_coverage
                    ):
                        can_close = False
                if can_close:
                    ob.status = SubgoalStatus.VERIFIED
                    ob.evidence = entry.entry_id
        # Undeclared goals make no adequacy claim; any later workspace check failure is relevant.
        # Declared goals additionally follow every declared evidence kind, not only the primary id.
        for sg in self.subgoals.values():
            if sg.auto or sg.status not in (SubgoalStatus.VERIFIED, SubgoalStatus.EVIDENCE_LINKED) or not sg.evidence:
                continue
            ids = sg.evidence_ids or (sg.evidence,)
            entries = [self.belief_history.get(eid) for eid in ids]
            stale = any(e is None or e.state_fp != current for e in entries)
            history = list(self.belief_history)
            first = max((history.index(eid) for eid in ids if eid in self.belief_history), default=-1)
            relevant = set(sg.required_kinds) | {e.observation.kind for e in entries if e}
            if relevant & {"compile", "tests", "openjml"}:
                relevant |= {"compile", "tests", "openjml"}  # checks share the same source-state boundary
            failed = any(e.state_fp == current and e.observation.status == SignalStatus.FAILED
                         and (not sg.required_kinds or e.observation.kind in relevant)
                         for e in list(self.belief_history.values())[first + 1:])
            if stale or failed:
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
        raw_evidence = args.get("evidence")
        evidence_ids = tuple(str(e).strip() for e in raw_evidence if isinstance(e, str) and e.strip()) if isinstance(raw_evidence, list) else (
            (str(raw_evidence).strip(),) if raw_evidence else ())
        if len(evidence_ids) > 3:
            raise VerbError("at most three evidence ids")
        evidence = evidence_ids[0] if evidence_ids else None
        requirement = args.get("required_evidence")
        required_kinds: tuple[str, ...] | None = None
        required_scope: str | None = None
        if requirement is not None:
            if not isinstance(requirement, Mapping):
                raise VerbError("required_evidence must declare kinds and min_scope")
            kinds = requirement.get("kinds")
            required_scope = str(requirement.get("min_scope") or "full")
            if not isinstance(kinds, list) or not kinds or len(kinds) > 3 or any(k not in ("compile", "tests", "openjml") for k in kinds):
                raise VerbError("required_evidence.kinds must contain compile, tests or openjml")
            if required_scope not in ("targeted", "module", "full"):
                raise VerbError("required_evidence.min_scope must be targeted, module or full")
            required_kinds = tuple(dict.fromkeys(kinds))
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
        if required_kinds is not None:
            if sg.auto or sg.status in (SubgoalStatus.VERIFIED, SubgoalStatus.EVIDENCE_LINKED):
                raise VerbError("reopen the subgoal before changing evidence requirements")
            sg.required_kinds, sg.required_scope = required_kinds, required_scope
        if target == SubgoalStatus.VERIFIED and not sg.auto and not sg.required_kinds:
            target = SubgoalStatus.EVIDENCE_LINKED
        if target != sg.status:
            if target not in _LEGAL_TRANSITIONS[sg.status]:
                raise VerbError(f"illegal transition {sg.status.value} -> {target.value} for {sid}")
            if target in (SubgoalStatus.VERIFIED, SubgoalStatus.EVIDENCE_LINKED):
                self._check_evidence(evidence, state, subgoal=sg, evidence_ids=evidence_ids)
                sg.evidence = evidence
                sg.evidence_ids = evidence_ids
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

    def _check_evidence(self, evidence: str | None, state: str, *, subgoal: Subgoal | None = None,
                        evidence_ids: tuple[str, ...] = ()) -> None:
        if not evidence:
            raise VerbError("`verified` needs `evidence`: the id of a fresh, passing Belief entry (see evoh_track)")
        kind = evidence.split(":")[1] if evidence.count(":") >= 2 else ""
        status, entry = self.belief_status(kind, state)
        if entry is None or entry.entry_id != evidence:
            raise VerbError(f"unknown or superseded evidence {evidence!r}; use the latest id from evoh_track")
        if status != SignalStatus.PASSED:
            raise VerbError(f"evidence {evidence} is {status.value}, not a fresh pass")
        entries = []
        for eid in evidence_ids or (evidence,):
            e = self.belief_history.get(eid)
            if e is None or e.state_fp != state or e.observation.status != SignalStatus.PASSED:
                raise VerbError(f"evidence {eid!r} is not a fresh passing check")
            latest = self.belief.get(e.observation.kind)
            if latest is None or latest.entry_id != eid:
                raise VerbError(f"evidence {eid!r} is superseded")
            entries.append(e)
        if subgoal is not None:
            ranks = {"unknown": -1, "targeted": 0, "module": 1, "full": 2}
            needed = subgoal.required_kinds or ((subgoal.subgoal_id.split(":", 1)[1],) if subgoal.auto else ())
            for kind in needed:
                if not any(e.observation.kind == kind and ranks.get(e.observation.scope, -1) >= ranks.get(subgoal.required_scope or "targeted", 0)
                           and (not subgoal.required_coverage or e.observation.scope == "full" or e.observation.coverage == subgoal.required_coverage)
                           for e in entries):
                    raise VerbError(f"evidence does not satisfy required {kind} scope {subgoal.required_scope}")

    def _recall(self, args: Mapping[str, Any]) -> str:
        query = str(args.get("query") or "").strip()
        if not query:
            raise VerbError("`recall` needs a `query`")
        k = args.get("top_k")
        top_k = int(k) if isinstance(k, int) and 1 <= k <= 10 else self.policies.recall_top_k
        items = list(self._recall_fn(query, top_k)) if self._recall_fn is not None else []
        exposure = {"query": query[:200], "ids": [i.item_id for i in items], "at": self._clock(), "via": "recall"}
        if any(i.scope for i in items):
            exposure["sources"] = [{"item_id": i.item_id, "scope": i.scope} for i in items]
        self.exposures.append(exposure)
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
        rows = []
        for g in self.subgoals.values():
            detail = ""
            if g.required_kinds and not g.auto:
                detail += f" (requires {', '.join(g.required_kinds)} at scope {g.required_scope or 'targeted'} or broader)"
            if g.evidence:
                ent = self.belief_history.get(g.evidence)
                detail += f" (evidence {g.evidence}" + (f"; command `{ent.observation.command}`; scope {ent.observation.scope}" if ent else "") + ")"
            rows.append(f"- [{g.status.value}] {g.subgoal_id}: {g.description}" + detail)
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
        open_goals = sum(1 for g in self.subgoals.values() if g.status not in (SubgoalStatus.VERIFIED, SubgoalStatus.EVIDENCE_LINKED, SubgoalStatus.ABANDONED))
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
            open_items = [g for g in self.subgoals.values() if g.status not in (SubgoalStatus.VERIFIED, SubgoalStatus.EVIDENCE_LINKED, SubgoalStatus.ABANDONED)]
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

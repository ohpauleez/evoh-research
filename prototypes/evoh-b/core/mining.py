"""Java task mining pipeline over local Git repositories (Stage 0B, §7).

Fixes:
- Uses Java-aware git diff `xfuncname` + context method-header fallback so `touched_methods`
  actually populates on Gson and Jackson-core commits (enabling §8.3.1 30-day same-method grouping).
- Excludes code-formatting chores (`spotless`, `checkstyle`, `reformat code`, `google-java-format`)
  without dropping legitimate functional date/number formatting bug fixes.
- Hard (`symptom-only`) briefs NEVER emit the fix commit subject; they use failing reference-test
  output passed through `redact_symptom` and optional redacted issue text (§7.3.3).
- Neither brief contains the task id or commit SHA; both carry an `## Environment` section.
- Decision 4: supports generating paired `easy` and `hard` presentations sharing the same group.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import re
import subprocess
from pathlib import Path
from typing import Any, Sequence

from .assignment import TaskCandidate


_ISSUE_RE = re.compile(r"(?:fixes|closes|resolves|issue|pr)?\s*#(\d+)", re.I)
_REVERT_RE = re.compile(r"This reverts commit ([0-9a-f]{7,40})", re.I)
_METHOD_HUNK_RE = re.compile(r"^@@ .*? @@\s*(.+)$")
_JAVA_METHOD_SIG_RE = re.compile(
    r"(?:(?:public|protected|private|static|final|synchronized|abstract|native|default)\s+)*"
    r"(?:<[^>]+>\s+)?"
    r"(?:[\w.$]+(?:<[^>()]*>)?(?:\[\])*\s+)?"
    r"([A-Za-z_][A-Za-z0-9_]*)\s*\([^;{}]*\)"
)
_JAVA_KEYWORDS = frozenset(
    {
        "if", "for", "while", "switch", "catch", "synchronized", "return", "new",
        "throw", "super", "this", "assert", "class", "interface", "enum", "record",
    }
)
_EXCLUDED_SUBJECT_RE = re.compile(
    r"\b(bump|dependabot|code\s+formatting|reformat\s+code|google-java-format|checkstyle|spotless|"
    r"chore\(deps\)|release\s+\d|prepare for next development)\b",
    re.I,
)
_JAVA_XFUNCNAME = (
    r"^[[:space:]]*((public|protected|private|static|final|synchronized|abstract|native|default)"
    r"[[:space:]]+)*([A-Za-z0-9_<>,?\[\].]+[[:space:]]+)?[A-Za-z_][A-Za-z0-9_]*[[:space:]]*\([^;]*$"
)


@dataclass(frozen=True)
class MinedCommit:
    task_id: str
    repository: str
    commit_sha: str
    parent_sha: str
    timestamp: str
    subject: str
    main_files: tuple[str, ...]
    test_files: tuple[str, ...]
    diff_lines: int
    patch_id: str
    normalized_diff_hash: str
    issue_refs: tuple[str, ...]
    reverts_commit: str | None
    touched_methods: tuple[str, ...]
    commit_year: int

    def to_task_candidate(self, *, presentation: str = "hard", band: str = "uncalibrated") -> TaskCandidate:
        return TaskCandidate(
            task_id=f"{self.task_id}-{presentation}",
            repository=self.repository,
            presentation=presentation,
            band=band,
            timestamp=self.timestamp,
            patch_id=self.patch_id,
            normalized_diff_hash=self.normalized_diff_hash,
            issue_refs=self.issue_refs,
            reverts_commit=self.reverts_commit,
            commit_sha=self.commit_sha,
            touched_methods=self.touched_methods,
            touched_files=self.main_files,
        )

    def to_paired_candidates(self, *, band: str = "uncalibrated") -> tuple[TaskCandidate, TaskCandidate]:
        """Emit both `easy` and `hard` presentations sharing `patch_id` so they stay in one group (Decision 4)."""
        return (
            self.to_task_candidate(presentation="easy", band=band),
            self.to_task_candidate(presentation="hard", band=band),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout


def normalize_java_diff(diff_text: str) -> str:
    kept: list[str] = []
    for line in diff_text.splitlines():
        if line.startswith(("+++", "---", "@@ ", "diff --git", "index ")):
            continue
        if line.startswith(("+", "-")):
            stripped = re.sub(r"\s+", " ", line[1:].strip())
            if stripped and not stripped.startswith(("//", "*", "/*")):
                kept.append(line[0] + stripped)
    return "\n".join(kept)


def _extract_method_name_from_line(snippet: str) -> str | None:
    m = _JAVA_METHOD_SIG_RE.search(snippet)
    if not m:
        return None
    name = m.group(1)
    if name in _JAVA_KEYWORDS:
        return None
    return name


def extract_touched_methods(diff_text: str) -> tuple[str, ...]:
    """Extract `file#method` identifiers from Java diff hunk headers and changed/context method signatures."""
    current_file = ""
    methods: set[str] = set()
    for line in diff_text.splitlines():
        if line.startswith("+++ b/"):
            current_file = line[6:].strip()
            continue
        if not current_file.endswith(".java") or "/src/test/" in current_file:
            continue
        hunk = _METHOD_HUNK_RE.match(line)
        if hunk:
            name = _extract_method_name_from_line(hunk.group(1))
            if name:
                methods.add(f"{current_file}#{name}")
            continue
        # Fallback: detect method/constructor declarations inside hunk lines (handles class-level hunk headers)
        if line.startswith(("+", "-", " ")) and "{" in line and "(" in line and ")" in line:
            body = line[1:].strip()
            if not body.startswith(("//", "*", "/*", "return ", "throw ", "if ", "for ", "while ", "catch ")):
                name = _extract_method_name_from_line(body)
                if name:
                    methods.add(f"{current_file}#{name}")
    return tuple(sorted(methods))


def compute_patch_id(repo: Path, commit_sha: str) -> str:
    diff = _git(repo, "show", "--format=", commit_sha)
    proc = subprocess.run(
        ["git", "patch-id", "--stable"],
        input=diff,
        capture_output=True,
        text=True,
        check=True,
    )
    parts = proc.stdout.strip().split()
    return parts[0] if parts else hashlib.sha256(diff.encode("utf-8")).hexdigest()


def mine_git_candidates(
    repo_path: Path | str,
    repository_name: str,
    *,
    since: str | None = None,
    max_commits: int = 50,
    min_diff_lines: int = 3,
    max_diff_lines: int = 400,
) -> list[MinedCommit]:
    repo = Path(repo_path)
    cmd = ["log", "--no-merges", "--format=%H%x1f%P%x1f%cI%x1f%s"]
    if since:
        cmd.append(f"--since={since}")
    raw_log = _git(repo, *cmd)

    mined: list[MinedCommit] = []
    for line in raw_log.splitlines():
        if not line.strip():
            continue
        fields = line.split("\x1f")
        if len(fields) != 4:
            continue
        sha, parents_raw, ts, subject = fields
        parents = parents_raw.split()
        if len(parents) != 1:
            continue
        if _EXCLUDED_SUBJECT_RE.search(subject):
            continue

        changed = _git(repo, "diff-tree", "--no-commit-id", "--name-only", "-r", sha).splitlines()
        main_files = tuple(sorted(f for f in changed if "src/main/java/" in f and f.endswith(".java")))
        test_files = tuple(sorted(f for f in changed if "src/test/java/" in f and f.endswith(".java")))
        if not main_files or not test_files:
            continue

        # Pass Java xfuncname directly so hunk headers capture enclosing Java methods reliably.
        main_diff = _git(
            repo,
            "-c",
            f"diff.java.xfuncname={_JAVA_XFUNCNAME}",
            "show",
            "--format=",
            "-U6",
            sha,
            "--",
            *main_files,
        )
        diff_lines = sum(
            1
            for ln in main_diff.splitlines()
            if ln.startswith(("+", "-")) and not ln.startswith(("+++", "---"))
        )
        if diff_lines < min_diff_lines or diff_lines > max_diff_lines:
            continue
        norm_diff = normalize_java_diff(main_diff)
        if not norm_diff:
            continue

        body = _git(repo, "show", "-s", "--format=%B", sha)
        issue_refs = tuple(sorted(set(f"#{m}" for m in _ISSUE_RE.findall(body))))
        revert_match = _REVERT_RE.search(body)
        reverts_commit = revert_match.group(1) if revert_match else None
        patch_id = compute_patch_id(repo, sha)
        touched_methods = extract_touched_methods(main_diff)
        year = int(ts[:4])

        mined.append(
            MinedCommit(
                task_id=f"{repository_name}-{sha[:10]}",
                repository=repository_name,
                commit_sha=sha,
                parent_sha=parents[0],
                timestamp=ts,
                subject=subject.strip(),
                main_files=main_files,
                test_files=test_files,
                diff_lines=diff_lines,
                patch_id=patch_id,
                normalized_diff_hash=hashlib.sha256(norm_diff.encode("utf-8")).hexdigest(),
                issue_refs=issue_refs,
                reverts_commit=reverts_commit,
                touched_methods=touched_methods,
                commit_year=year,
            )
        )
        if len(mined) >= max_commits:
            break
    return mined


def test_file_to_class_name(rel_path: str) -> str:
    """Convert `mod/src/test/java/com/example/FooTest.java` -> `com.example.FooTest`."""
    marker = "src/test/java/"
    idx = rel_path.find(marker)
    sub = rel_path[idx + len(marker) :] if idx != -1 else rel_path
    return sub.removesuffix(".java").replace("/", ".")


def maven_module_for_files(paths: Sequence[str]) -> str | None:
    """Detect the Maven submodule prefix (`<mod>`) when files live under `<mod>/src/...`."""
    mods: set[str] = set()
    for p in paths:
        if "/src/" in p:
            prefix = p.split("/src/", 1)[0]
            if prefix:
                mods.add(prefix)
    if len(mods) == 1:
        return next(iter(mods))
    return None


# ── Hard-brief symptom redaction (operator decision, §7.3.3) ──────────────────

HIDDEN_TEST_CLASS_TOKEN = "HiddenTest"
HIDDEN_TEST_FILE_TOKEN = "<hidden test>"
HIDDEN_TEST_METHOD_PREFIX = "hiddenTest"
_FRAMEWORK_FRAME_PREFIXES = (
    "org.junit.",
    "junit.",
    "java.base/java.lang.reflect.",
    "java.base/jdk.internal.",
    "java.lang.reflect.",
    "jdk.internal.",
    "sun.reflect.",
    "com.google.testing.",
    "org.apache.maven.surefire.",
)
_MAVEN_NOISE_RE = re.compile(
    r"To see the full stack trace|Re-run Maven using the -X switch|For more information about the errors"
    r"|After correcting the problems|-rf :|\[Help \d+\]|-> \[Help|cwiki\.apache\.org"
    r"|^BUILD (?:FAILURE|SUCCESS)|^Total time:|^Finished at:|^Reactor Summary|\.{3,} (?:SUCCESS|FAILURE|SKIPPED)"
    r"|^-{5,}$|^Results:$"
)
_LOG_PREFIX_RE = re.compile(r"^\[(?:ERROR|WARNING|INFO)\]\s?")
_FRAME_RE = re.compile(r"^at\s+([\w$./<>-]+)\((.*)\)$")
_MORE_FRAMES_RE = re.compile(r"^\.\.\. \d+ more$")
_TIME_ELAPSED_RE = re.compile(r",?\s*(?:--\s*)?Time elapsed:\s*[\d.]+\s*s\b")
_ABS_PATH_RE = re.compile(r"(?<![\w./])/[^\s:\[\]()'\"<>,;]+")
_HEX_RUN_RE = re.compile(r"\b[0-9a-f]{7,40}\b")
_NOT_METHOD_NAMES = frozenset({"java", "class", "this", "<init>", "<clinit>"})


def _redact_secret_tokens(text: str, secret_tokens: Sequence[str]) -> str:
    """Replace task ids and any >=7-char prefix of a secret commit SHA with `<redacted>`."""
    out = text
    for tok in sorted((t for t in secret_tokens if t and not re.fullmatch(r"[0-9a-f]{7,40}", t)), key=len, reverse=True):
        out = out.replace(tok, "<redacted>")
    shas = [t.lower() for t in secret_tokens if t and re.fullmatch(r"[0-9a-f]{7,40}", t.lower())]
    if shas:
        out = _HEX_RUN_RE.sub(lambda m: "<redacted>" if any(s.startswith(m.group(0)) for s in shas) else m.group(0), out)
    return out


def _method_from_frame(meth: str) -> str | None:
    if meth.startswith("lambda$"):
        parts = meth.split("$")
        return parts[1] if len(parts) > 2 and parts[1] else None
    if meth.startswith("access$") or meth in _NOT_METHOD_NAMES:
        return None
    return meth


def redact_symptom(
    excerpt: str,
    reference_test_classes: Sequence[str],
    reference_test_files: Sequence[str],
    *,
    hidden_test_methods: Sequence[str] = (),
    workspace_root: str | None = None,
    secret_tokens: Sequence[str] = (),
    max_chars: int = 2000,
    max_line_chars: int = 300,
) -> str:
    """Redact a failing-test excerpt for the symptom-only brief (pure function).

    Keeps exception types, assertion/exception messages, production stack frames, and compiler
    `symbol:`/`location:` lines. Replaces hidden test class names/FQNs with `HiddenTest` and hidden
    test method names with `hiddenTest1..N` (numbered by first appearance), drops frames of hidden
    test classes and of test frameworks/reflection, turns absolute paths into repo-relative ones
    (`<hidden test>` for hidden test files), drops Maven noise, dedupes lines, and caps the size.
    """
    if not excerpt.strip():
        return ""
    fqns = sorted({c for c in reference_test_classes if c}, key=len, reverse=True)
    fqn_set = set(fqns)
    simples = sorted({c.rsplit(".", 1)[-1] for c in fqns}, key=len, reverse=True)
    hidden_files = {f for f in reference_test_files if f}
    modules = {f.split("/src/", 1)[0] for f in hidden_files if "/src/" in f and f.split("/src/", 1)[0]}
    root_prefix = (workspace_root.rstrip("/") + "/") if workspace_root else None

    def _is_hidden_rel(rel: str) -> bool:
        if rel in hidden_files or any(f.endswith("/" + rel) or rel.endswith("/" + f) for f in hidden_files):
            return True
        if "src/test/java/" in rel and test_file_to_class_name(rel) in fqn_set:
            return True
        return rel.removesuffix(".java") in simples and rel.endswith(".java")

    def _rewrite_path(match: re.Match[str]) -> str:
        path = match.group(0)
        rel: str | None = None
        if root_prefix and path.startswith(root_prefix):
            rel = path[len(root_prefix):]
        else:
            cut = max(path.rfind("/src/main/"), path.rfind("/src/test/"))
            if cut == -1:
                cut = path.rfind("/src/")
            if cut != -1:
                head, tail = path[:cut], path[cut + 1:]
                seg = head.rsplit("/", 1)[-1]
                rel = f"{seg}/{tail}" if seg in modules else tail
            else:
                parts = path.rstrip("/").split("/")
                if len(parts) >= 2 and parts[-2] in modules:
                    rel = "/".join(parts[-2:])
        if rel is None:
            base = path.rstrip("/").rsplit("/", 1)[-1]
            return HIDDEN_TEST_FILE_TOKEN if _is_hidden_rel(base) else (f".../{base}" if base else "...")
        return HIDDEN_TEST_FILE_TOKEN if _is_hidden_rel(rel) else rel

    alts = "|".join([re.escape(f) for f in fqns] + [re.escape(s) for s in simples])
    qualified_re = re.compile(rf"(?<![\w$.])(?:{alts})[.#]([A-Za-z_$][\w$]*)") if alts else None
    methods: list[str] = []

    def _add_method(name: str | None) -> None:
        name = name.split("[", 1)[0].removesuffix("()") if name else name
        if name and name not in _NOT_METHOD_NAMES and name not in methods:
            methods.append(name)

    kept: list[str] = []
    production_methods: set[str] = set()
    for raw in excerpt.splitlines():
        line = _LOG_PREFIX_RE.sub("", raw.strip()).strip()
        if not line or _MAVEN_NOISE_RE.search(line) or _MORE_FRAMES_RE.match(line):
            continue
        frame = _FRAME_RE.match(line)
        if frame:
            target = frame.group(1)
            owner_path = target.rsplit("/", 1)[-1]
            cls_part, _, meth = owner_path.rpartition(".")
            if cls_part.split("$", 1)[0] in fqn_set:
                if "$" not in cls_part:
                    _add_method(_method_from_frame(meth))
                continue
            if target.startswith(_FRAMEWORK_FRAME_PREFIXES) or owner_path.startswith(_FRAMEWORK_FRAME_PREFIXES):
                continue
            production_methods.add(meth)
            kept.append(f"    at {target}({frame.group(2)})")
            continue
        if qualified_re is not None:
            for m in qualified_re.finditer(line):
                _add_method(m.group(1))
        kept.append(line)
    for name in hidden_test_methods:
        _add_method(name)

    method_tokens = {name: f"{HIDDEN_TEST_METHOD_PREFIX}{i}" for i, name in enumerate(methods, 1)}
    out_lines: list[str] = []
    seen: set[str] = set()
    total = 0
    for line in kept:
        line = _ABS_PATH_RE.sub(_rewrite_path, line)
        line = _redact_secret_tokens(line, secret_tokens)
        for fqn in fqns:
            line = re.sub(rf"(?<![\w$.]){re.escape(fqn)}(?:\$[\w$]*)?(?![\w])", HIDDEN_TEST_CLASS_TOKEN, line)
        for simple in simples:
            line = re.sub(rf"(?<![\w$]){re.escape(simple)}(?:\$[\w$]*)?(?![\w])", HIDDEN_TEST_CLASS_TOKEN, line)
        for name, token in method_tokens.items():
            line = re.sub(rf"\b{HIDDEN_TEST_CLASS_TOKEN}([.#]){re.escape(name)}(?![\w$])", rf"{HIDDEN_TEST_CLASS_TOKEN}\g<1>{token}", line)
            if name not in production_methods:
                line = re.sub(rf"(?<![\w$]){re.escape(name)}(?![\w$])", token, line)
        line = _TIME_ELAPSED_RE.sub("", line).rstrip()
        if len(line) > max_line_chars:
            line = line[: max_line_chars - 3] + "..."
        key = line.strip()
        if not key or key in seen:
            continue
        seen.add(key)
        if total + len(line) + 1 > max_chars:
            out_lines.append("... (truncated)")
            break
        out_lines.append(line)
        total += len(line) + 1
    return "\n".join(out_lines)


GENERIC_RUNTIME = "A Java JDK and Apache Maven"


def describe_toolchain(toolchain: Any) -> str:
    """The brief's runtime line for a `tasks.JavaToolchain`, from the versions its binaries report
    (`Java 21 (JDK 21) and Apache Maven 3.9`); `GENERIC_RUNTIME` when a version cannot be read."""

    def run(cmd: list[str]) -> str:
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60,
                                  env={"PATH": "/usr/bin:/bin", "JAVA_HOME": str(toolchain.java_home)})
            return proc.stdout + proc.stderr
        except (OSError, subprocess.SubprocessError):
            return ""

    java = re.search(r"javac (\d+)", run([str(Path(toolchain.java_home) / "bin" / "javac"), "-version"]))
    mvn = re.search(r"Apache Maven (\d+)\.(\d+)", run([str(toolchain.mvn_bin), "-v"]))
    if not java or not mvn:
        return GENERIC_RUNTIME
    return f"Java {java.group(1)} (JDK {java.group(1)}) and Apache Maven {mvn.group(1)}.{mvn.group(2)}"


def render_environment_section(maven_module: str | None, *, runtime: str | None = None) -> str:
    """`## Environment` block shared by both brief presentations (no task identifiers).

    `runtime` names the JDK and Maven the executor gets (`describe_toolchain`); `GENERIC_RUNTIME` if not given."""
    pl = f" -pl {maven_module}" if maven_module else ""
    scope = f" in module `{maven_module}`" if maven_module else ""
    return (
        "## Environment\n"
        f"- {runtime or GENERIC_RUNTIME} (`mvn` is on PATH).\n"
        "- Maven runs offline (`-o`); all build and test dependencies are pre-cached. There is no network access.\n"
        f"- Run one test class{scope}: `mvn -o -q{pl} test -Dtest=SomeTest`\n"
        f"- Compile main and test sources: `mvn -o -q{pl} test-compile`\n"
    )


_BRIEF_RULES = (
    "Adding new tests is welcome; do not delete or weaken existing tests and do not edit build files "
    "(`pom.xml`, `.mvn/`).\n"
)


def build_task_brief(
    commit: MinedCommit,
    *,
    presentation: str,
    failing_test_output: str = "",
    redacted_issue_text: str = "",
    maven_module: str | None = None,
    hidden_test_methods: Sequence[str] = (),
    workspace_root: str | None = None,
    runtime: str | None = None,
) -> str:
    """Build localized (`easy`) or symptom-only (`hard`) task brief (§7.3.3).

    Neither presentation contains the task id or commit SHA. In `hard` presentation, the fix
    commit's subject is NEVER emitted and the failing-test output is passed through
    `redact_symptom` so hidden test identifiers and paths cannot leak.
    """
    if presentation not in ("easy", "hard"):
        raise ValueError(f"Unsupported presentation: {presentation!r}")
    module = maven_module or maven_module_for_files(list(commit.main_files) + list(commit.test_files))
    secrets = (commit.commit_sha, commit.parent_sha, commit.task_id)
    env_section = render_environment_section(module, runtime=runtime)
    if presentation == "easy":
        redacted_subject = _redact_secret_tokens(re.sub(r"#[0-9]+", "#<redacted>", commit.subject), secrets)
        files_block = "\n".join(f"- `{p}`" for p in commit.main_files)
        return (
            "# Task (localized)\n\n"
            f"Repository: `{commit.repository}`\n\n"
            f"## Summary\n{redacted_subject}\n\n"
            f"## Candidate Production Files\n{files_block}\n\n"
            f"{env_section}\n"
            "Fix the defect while preserving existing public API behavior and passing the test suite. "
            + _BRIEF_RULES
        )

    ref_classes = tuple(sorted({test_file_to_class_name(f) for f in commit.test_files}))
    symptom = redact_symptom(
        failing_test_output,
        ref_classes,
        commit.test_files,
        hidden_test_methods=hidden_test_methods,
        workspace_root=workspace_root,
        secret_tokens=secrets,
    ) or "(No failing-test symptom attached yet; reproduce via test suite.)"
    issue = redact_symptom(
        redacted_issue_text, ref_classes, commit.test_files, secret_tokens=secrets, max_chars=1500
    ) if redacted_issue_text.strip() else ""
    issue_section = f"\n## Reported Issue Context\n{issue}\n" if issue else ""
    return (
        "# Task (symptom-only)\n\n"
        f"Repository: `{commit.repository}`\n"
        f"{issue_section}\n"
        f"## Observed Failing Behavior\n```\n{symptom}\n```\n\n"
        f"{env_section}\n"
        "Diagnose the root cause across the repository and implement a clean fix without modifying "
        "unrelated behavior. " + _BRIEF_RULES
    )

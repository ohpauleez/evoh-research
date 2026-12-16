"""Shared mechanics for Phase 0 task supply (full-p-plan §4.2, minimal-b-plan §4).

Three generators build task bundles in the same form as `core/tasks.py`
(`PreparedJavaTask` + `task_meta.json`, `workspace/` with a single `base` git commit,
`hidden/reference_tests.patch`, `brief_easy.md`, `brief_hard.md`):

- `core/raf_tasks.py`: reverse-applied fixes on a pinned repository HEAD;
- `core/logprof_tasks.py`: log- and profiling-heavy tasks (RQ-A2 stratum);
- `core/fault_inject.py`: model-written fault injection (scripted tests only).

Every generator reduces to the same two-state contract, checked here by `validate_states`:

- the **start** tree (what the executor gets) plus the hidden reference-test patch must fail for
  the right reason (`diagnose_parent_failure`) on every repetition;
- the **solution** tree (start plus the reference fix, same test sources) plus the patch must pass
  the reference test classes (`commit_run_verdict`) on every repetition.

Every generator takes the source repository, its name, the Maven module and the output and supply directories
explicitly (`--repo`, `--repo-name`, `--module`, `--out`, `--supply-dir`): nothing here names a repository or a
recorded supply.

Trees are plain directories that are also git repositories whose `base` commit is their current
content (`rebase_tree`), so `worktree_patch` can diff them. Maven never runs in a canonical bundle
workspace or under `references/`; all runs use disposable copies in temporary directories whose
names carry no task id.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile
import threading
import time
from typing import Any, Iterable, Mapping, Sequence
import xml.etree.ElementTree as ET

from .kernel_sandbox import read_output_text
from .mining import compute_patch_id
from .signals import (
    DEFAULT_ASSESSMENT_TOML,
    MavenRun,
    MavenSettings,
    compute_java_baseline,
    copy_workspace,
    init_base_repo,
    java_maven_settings,
    load_assessment_protocol_config,
    run_maven,
    surefire_report_dirs,
    workspace_source_fingerprint,
)
from .tasks import (
    REJECTED_FILE,
    REGISTRY_FILE,
    VALIDATOR_VERSION,
    JavaToolchain,
    ParentFailureDiagnosis,
    PreparedJavaTask,
    _append_jsonl,
    _checkout_commit_to_dir,
    _read_jsonl,
    commit_run_verdict,
    compile_failure_excerpt,
    diagnose_parent_failure,
    extract_maven_failure_excerpt,
    surefire_failure_excerpt,
)

SUPPLY_VERSION = "evoh.supply.v1"
# The checkout this package lives in: CI logs written into task evidence map it to a neutral path.
REPO_ROOT = Path(__file__).resolve().parents[3]
MAX_MAVEN_PARALLEL = 4
_GIT_DIFF_FLAGS = (
    "-c", "diff.noprefix=false", "-c", "diff.mnemonicPrefix=false", "-c", "core.quotePath=false",
)


def add_supply_args(ap: Any, *, module: bool = True) -> None:
    """The source and destination flags every generator CLI requires (no repository-specific defaults)."""
    from .study_spec import add_config_args

    ap.add_argument("--repo", type=Path, required=True, help="git checkout of the source repository (its HEAD is pinned)")
    ap.add_argument("--repo-name", required=True, help="the repository's name: task ids `<name>-<kind>-...` and briefs")
    if module:
        ap.add_argument("--module", required=True, help="the Maven module that holds the targeted sources")
    ap.add_argument("--out", type=Path, required=True, help="task bundle root (registry.jsonl and one directory per task)")
    ap.add_argument("--supply-dir", type=Path, required=True, help="supply logs, summaries and HEAD baselines")
    add_config_args(ap)


# ── git helpers ───────────────────────────────────────────────────────────────

def git(repo: Path | str, *args: str, input_text: str | None = None, check: bool = True) -> str:
    proc = subprocess.run(
        ["git", *_GIT_DIFF_FLAGS, "-C", str(repo), *args],
        input=input_text,
        capture_output=True,
        text=True,
    )
    if check and proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args[:3])} failed: {proc.stderr.strip()[:400]}")
    return proc.stdout


def resolve_sha(repo: Path, ref: str = "HEAD") -> str:
    return git(repo, "rev-parse", f"{ref}^{{commit}}").strip()


def export_tree(repo: Path, sha: str, dest: Path) -> list[str]:
    """Export `sha` exactly like task bundles are exported (`_checkout_commit_to_dir`): portable
    offline Maven profile, no `.github`/`.opencode`/`AGENTS.md`, single `base` commit."""
    return _checkout_commit_to_dir(Path(repo), sha, Path(dest))


def clone_tree(src: Path, dest: Path) -> Path:
    """Disposable copy of a tree including its `.git` (no `target/`)."""
    return copy_workspace(Path(src), Path(dest), include_git=True)


def rebase_tree(tree: Path) -> None:
    """Make the tree's current content its single `base` commit."""
    shutil.rmtree(Path(tree) / ".git", ignore_errors=True)
    init_base_repo(Path(tree))


def git_apply(
    tree: Path, patch_text: str, *, reverse: bool = False, check_only: bool = False, extra_args: Sequence[str] = ()
) -> tuple[bool, str]:
    """`git apply [-R] [--check]` of `patch_text` inside the git tree `tree` (strict context)."""
    if not patch_text.strip():
        return True, ""
    fd, name = tempfile.mkstemp(prefix="evoh-patch-", suffix=".patch")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(patch_text)
        args = ["apply", "--whitespace=nowarn"]
        if reverse:
            args.append("-R")
        if check_only:
            args.append("--check")
        args.extend(extra_args)
        proc = subprocess.run(
            ["git", "-C", str(tree), *args, name], capture_output=True, text=True
        )
        return proc.returncode == 0, proc.stderr.strip()
    finally:
        os.unlink(name)


def worktree_patch(tree: Path, paths: Sequence[str] | None = None, *, reverse: bool = False) -> str:
    """Patch between the tree's `base` commit and its working tree (new and deleted files included).

    `reverse=False` gives base -> worktree; `reverse=True` gives worktree -> base.
    """
    spec = ["--", *paths] if paths else []
    git(tree, "add", "-A")
    args = ["diff", "--cached", "--no-color", "--no-ext-diff", "--binary"]
    if reverse:
        # `-R` swaps the sides including their prefixes; swap them back to the usual `a/` -> `b/`.
        args += ["-R", "--src-prefix=b/", "--dst-prefix=a/"]
    return git(tree, *args, *spec)


def tree_fingerprint(tree: Path) -> str:
    return workspace_source_fingerprint(Path(tree))


# ── used-task exclusion ───────────────────────────────────────────────────────

def load_used_task_commits(sources: Iterable[Path]) -> dict[str, str]:
    """`commit_sha -> task_id` of tasks already used live (registry in a directory or a tar archive); their fix
    commits are excluded from new supply."""
    out: dict[str, str] = {}

    def _take(text: str) -> None:
        for line in text.splitlines():
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if row.get("commit_sha"):
                out[str(row["commit_sha"])] = str(row.get("task_id", ""))

    def _registry(member: tarfile.TarInfo) -> bool:
        return member.isfile() and member.name.endswith("/" + REGISTRY_FILE) and member.name.count("/") == 1

    for src in sources:
        src = Path(src)
        if src.is_dir() and (src / REGISTRY_FILE).is_file():
            _take((src / REGISTRY_FILE).read_text(encoding="utf-8"))
        elif src.is_file() and src.name.endswith(".tar.zst"):
            # Python 3.12's tarfile has no zstd: stream through the zstd CLI (archives use a 128 MiB window).
            with subprocess.Popen(["zstd", "-dc", "--long=27", "-q", str(src)], stdout=subprocess.PIPE) as proc:
                assert proc.stdout is not None
                with tarfile.open(fileobj=proc.stdout, mode="r|") as tf:
                    for member in tf:
                        if _registry(member) and (fh := tf.extractfile(member)) is not None:
                            _take(fh.read().decode("utf-8"))
        elif src.is_file() and tarfile.is_tarfile(src):
            with tarfile.open(src) as tf:
                for member in tf.getmembers():
                    if _registry(member) and (fh := tf.extractfile(member)) is not None:
                        _take(fh.read().decode("utf-8"))
    return out


def patch_ids_of(repo: Path, shas: Iterable[str]) -> dict[str, str]:
    """`patch_id -> sha` for commits present in `repo` (missing commits are skipped)."""
    out: dict[str, str] = {}
    for sha in shas:
        try:
            out[compute_patch_id(Path(repo), sha)] = sha
        except subprocess.CalledProcessError:
            continue
    return out


# ── Java source surgery (comment/string aware) ────────────────────────────────

def mask_java(source: str) -> str:
    """Replace comments, string/char literals and text blocks by spaces (newlines kept), so braces,
    parentheses and declarations can be matched on the result with unchanged offsets."""
    out = list(source)
    i, n = 0, len(source)

    def blank(a: int, b: int) -> None:
        for k in range(a, min(b, n)):
            if out[k] != "\n":
                out[k] = " "

    while i < n:
        c = source[i]
        if source.startswith("//", i):
            j = source.find("\n", i)
            j = n if j == -1 else j
            blank(i, j)
            i = j
        elif source.startswith("/*", i):
            j = source.find("*/", i + 2)
            j = n if j == -1 else j + 2
            blank(i, j)
            i = j
        elif source.startswith('"""', i):
            j = i + 3
            while j < n and not (source.startswith('"""', j) and source[j - 1] != "\\"):
                j += 1
            j = min(n, j + 3)
            blank(i + 1, j - 1)
            i = j
        elif c in ('"', "'"):
            j = i + 1
            while j < n and source[j] != c and source[j] != "\n":
                j += 2 if source[j] == "\\" else 1
            blank(i + 1, j)
            i = j + 1
        else:
            i += 1
    return "".join(out)


def _match_close(masked: str, open_idx: int, open_ch: str, close_ch: str) -> int:
    depth = 0
    for k in range(open_idx, len(masked)):
        ch = masked[k]
        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return k
    return -1


_MEMBER_HEAD_RE = re.compile(
    r"(?:(?:public|protected|private|static|final|synchronized|abstract|native|default|strictfp)\s+)*"
    r"(?:<[^<>;{}()]*(?:<[^<>;{}()]*>[^<>;{}()]*)*>\s+)?"
    r"(?:[A-Za-z_$][\w$.]*(?:\s*<[^;{}()]*?>)?(?:\s*\[\s*\])*\s+)?"
    r"([A-Za-z_$][\w$]*)\s*\("
)
_NOT_METHODS = frozenset({"if", "for", "while", "switch", "catch", "synchronized", "return", "new", "throw", "super", "this"})


@dataclass(frozen=True)
class JavaMethod:
    """A method or constructor declared directly in a top-level type (brace depth 1)."""

    name: str
    decl_start: int   # first char of the line holding the first annotation/comment of the member
    head_start: int   # first char of the modifiers/return type
    body_open: int    # `{`
    body_close: int   # matching `}`
    annotations: tuple[str, ...]
    signature: str

    def text(self, source: str) -> str:
        return source[self.decl_start : self.body_close + 1]


def java_methods(source: str) -> list[JavaMethod]:
    """Methods with bodies declared at depth 1 (members of the top-level type)."""
    masked = mask_java(source)
    depth_at = [0] * (len(masked) + 1)
    d = 0
    for k, ch in enumerate(masked):
        depth_at[k] = d
        if ch == "{":
            d += 1
        elif ch == "}":
            d -= 1
    depth_at[len(masked)] = d
    out: list[JavaMethod] = []
    pos = 0
    while True:
        m = _MEMBER_HEAD_RE.search(masked, pos)
        if not m:
            break
        pos = m.end()
        name = m.group(1)
        start = m.start()
        if name in _NOT_METHODS or depth_at[start] != 1:
            continue
        prev = masked[:start].rstrip()
        if prev and prev[-1] not in ";{})" and not re.search(r"@[\w.]+$", prev):
            continue  # part of an expression or field initializer
        paren = m.end() - 1
        close = _match_close(masked, paren, "(", ")")
        if close == -1:
            continue
        k = close + 1
        while k < len(masked) and masked[k] not in "{;=":
            k += 1
        if k >= len(masked) or masked[k] != "{":
            continue
        body_close = _match_close(masked, k, "{", "}")
        if body_close == -1:
            continue
        # Annotations and comments directly above the head belong to the member.
        line_start = source.rfind("\n", 0, start) + 1
        decl = line_start
        annotations: list[str] = re.findall(r"@([\w.]+)", masked[line_start:start])
        while decl > 0:
            prev_end = decl - 1
            prev_start = source.rfind("\n", 0, prev_end) + 1
            raw = source[prev_start:prev_end]
            mline = masked[prev_start:prev_end].strip()
            stripped = raw.strip()
            if not stripped:
                break
            if mline.startswith("@") or stripped.startswith(("//", "/*", "*", "*/")) or (not mline and stripped):
                annotations.extend(re.findall(r"@([\w.]+)", mline))
                decl = prev_start
                continue
            break
        out.append(
            JavaMethod(
                name=name,
                decl_start=decl,
                head_start=start,
                body_open=k,
                body_close=body_close,
                annotations=tuple(dict.fromkeys(annotations)),
                signature=re.sub(r"\s+", " ", masked[start : close + 1]).strip(),
            )
        )
        pos = body_close + 1
    return out


def remove_java_methods(source: str, names: Iterable[str]) -> tuple[str, list[str], list[str]]:
    """Remove the named depth-1 methods (with their annotations and comments).

    Returns `(new_source, removed, problems)`. A name that is overloaded or not found is reported
    in `problems` and left untouched, so callers can fall back to class-level removal.
    """
    wanted = list(dict.fromkeys(names))
    methods = java_methods(source)
    by_name: dict[str, list[JavaMethod]] = {}
    for jm in methods:
        by_name.setdefault(jm.name, []).append(jm)
    spans: list[tuple[int, int, str]] = []
    problems: list[str] = []
    for name in wanted:
        found = by_name.get(name, [])
        if len(found) != 1:
            problems.append(f"{name}: {'not found' if not found else 'overloaded'}")
            continue
        jm = found[0]
        end = source.find("\n", jm.body_close)
        end = len(source) if end == -1 else end + 1
        # Drop one blank separator line so the file keeps its spacing style.
        nxt = source.find("\n", end)
        if nxt != -1 and not source[end:nxt].strip():
            end = nxt + 1
        spans.append((jm.decl_start, end, name))
    out = source
    removed: list[str] = []
    for a, b, name in sorted(spans, reverse=True):
        out = out[:a] + out[b:]
        removed.append(name)
    return out, sorted(removed), problems


def count_test_methods(source: str) -> int:
    return sum(1 for jm in java_methods(source) if "Test" in jm.annotations or "org.junit.Test" in jm.annotations)


def remove_imports(source: str, names: Iterable[str]) -> tuple[str, list[str]]:
    """Drop `import [static] <name>;` lines for the given fully qualified names."""
    out, removed = source, []
    for name in names:
        pat = re.compile(rf"^import\s+(?:static\s+)?{re.escape(name.strip())}\s*;[ \t]*\n", re.M)
        out, n = pat.subn("", out)
        if n:
            removed.append(name.strip())
    return out, removed


_UNUSED_IMPORTS_RE = re.compile(r"^\[WARNING\] (/\S+?\.java):\[\d+,\d+\] \[RemoveUnusedImports\] Unused imports: (.+)$")
_UNUSED_METHOD_RE = re.compile(r"^\[WARNING\] (/\S+?/src/test/java/\S+?\.java):\[(\d+),\d+\] \[UnusedMethod\] Method '(\w+)' is never used\.")


def remove_private_method(source: str, name: str, line: int) -> tuple[str, bool]:
    """Delete the private method `name` declared at (or next to) `line`, with its annotations and comments."""
    best = None
    for jm in java_methods(source):
        if jm.name != name or "private" not in jm.signature.split("(", 1)[0].split():
            continue
        head_line = source.count("\n", 0, jm.head_start) + 1
        if best is None or abs(head_line - line) < abs(best[0] - line):
            best = (head_line, jm)
    if best is None or abs(best[0] - line) > 3:
        return source, False
    jm = best[1]
    end = jm.body_close + 1
    if source[end:end + 1] == "\n":
        end += 1
    start = jm.decl_start
    # Drop one blank separator line left behind.
    if source[start - 2:start] == "\n\n":
        start -= 1
    return source[:start] + source[end:], True


def classify_start_failure(detail: str) -> str:
    """Rejection reason for a start state that does not build (from `ensure_test_compiles` detail)."""
    if re.search(r"could not be resolved|Could not resolve dependencies|Cannot access \S+ in offline mode", detail):
        return "start_infrastructure_failure"
    if re.search(r"/src/main/java/\S+\.java:\[\d+,\d+\]", detail):
        return "start_main_compile_error"
    return "start_does_not_compile"


def ensure_test_compiles(
    tree: Path, settings: MavenSettings, *, max_rounds: int = 4, timeout_s: float = 600.0, work_root: Path | None = None
) -> tuple[bool, str, list[str]]:
    """`test-compile` a copy of `tree` (the visible state must build on its own, warnings are errors).

    Error Prone's `RemoveUnusedImports` warnings, and `UnusedMethod` warnings for private test helpers
    (both left behind by reverts and test removal), are fixed in `tree` itself and the build is
    retried; any other failure is reported. Returns `(ok, detail, fixes)` with one `rel_path:import`
    or `rel_path:method name` entry per removal.
    """
    fixes: list[str] = []
    for _ in range(max_rounds + 1):
        tmp = Path(tempfile.mkdtemp(prefix="evoh-sup-tc-", dir=str(work_root) if work_root else None))
        try:
            ws = clone_tree(tree, tmp / "ws")
            run = run_maven(ws, settings, ["test-compile"], local_repo=tmp / "m2", timeout_s=timeout_s)
            if run.timed_out:
                return False, "test-compile timed out", fixes
            if run.exit_code == 0:
                return True, "", fixes
            prefix = str(ws.resolve()).rstrip("/") + "/"
            found: dict[str, list[str]] = {}
            unused_methods: list[tuple[str, int, str]] = []
            for line in run.output.splitlines():
                m = _UNUSED_IMPORTS_RE.match(line.strip())
                if m and m.group(1).startswith(prefix):
                    found.setdefault(m.group(1)[len(prefix):], []).extend(n.strip() for n in m.group(2).split(","))
                mm = _UNUSED_METHOD_RE.match(line.strip())
                if mm and mm.group(1).startswith(prefix):
                    # Private test helpers orphaned by test removal (the hidden patch restores them).
                    unused_methods.append((mm.group(1)[len(prefix):], int(mm.group(2)), mm.group(3)))
            for rel, ln, name in sorted(set(unused_methods), key=lambda x: (x[0], -x[1])):  # bottom-up keeps lines valid
                p = Path(tree) / rel
                new_src, ok = remove_private_method(p.read_text(encoding="utf-8"), name, ln)
                if not ok:
                    return False, f"cannot remove unused test helper {name} from {rel}", fixes
                p.write_text(new_src, encoding="utf-8")
                fixes.append(f"{rel}:method {name}")
            if unused_methods and not found:
                continue
            if not found:
                # Under -Werror the cause is in the [WARNING] lines, which the error excerpt omits.
                warns = [ln.strip()[:240] for ln in run.output.splitlines() if ln.startswith("[WARNING]") and ".java:[" in ln][:6]
                return False, ("\n".join(warns) + "\n" if warns else "") + extract_maven_failure_excerpt(run.output)[:600], fixes
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        for rel, names in found.items():
            p = Path(tree) / rel
            new, removed = remove_imports(p.read_text(encoding="utf-8"), dict.fromkeys(names))
            if not removed:
                return False, f"cannot remove unused imports {names} from {rel}", fixes
            p.write_text(new, encoding="utf-8")
            fixes.extend(f"{rel}:{n}" for n in removed)
    return False, "unused imports remain after retries", fixes


# ── Surefire timing ───────────────────────────────────────────────────────────

def surefire_testcase_times(workspace: Path, classes: Sequence[str] | None = None) -> dict[str, float]:
    """`Class#method -> seconds` from the `time` attribute of Surefire XML testcases."""
    out: dict[str, float] = {}
    wanted = set(classes or ())
    for d in surefire_report_dirs(Path(workspace)):
        for xml_path in sorted(d.glob("TEST-*.xml")):
            text = read_output_text(d, xml_path)  # written by sandboxed code: no links followed
            if text is None:
                continue
            try:
                root = ET.fromstring(text)
            except ET.ParseError:
                continue
            for case in root.iter("testcase"):
                cls = case.get("classname", "")
                if wanted and cls.split("$", 1)[0] not in wanted:
                    continue
                try:
                    out[f"{cls}#{case.get('name', '')}"] = float(case.get("time") or 0.0)
                except ValueError:
                    continue
    return out


# ── Two-state validation ──────────────────────────────────────────────────────

@dataclass
class StateValidation:
    """Outcome of `validate_states` (mirrors the gates of `validate_and_prepare_java_task`)."""

    ok: bool
    reason: str
    detail: str = ""
    message: str = ""
    info: dict[str, Any] = field(default_factory=dict)
    parent_failure_kind: str = ""
    hidden_failing: tuple[str, ...] = ()
    hidden_methods: tuple[str, ...] = ()
    symptom_source: str = ""
    raw_excerpt: str = ""
    start_root: str = ""
    start_exit_codes: tuple[int, ...] = ()
    reference_exit_codes: tuple[int, ...] = ()
    reference_tests_run: int = 0
    reference_wall_s: float = 0.0
    start_testcase_times: tuple[dict[str, float], ...] = ()
    reference_testcase_times: tuple[dict[str, float], ...] = ()
    start_failure_types: dict[str, str] = field(default_factory=dict)
    wall_s: float = 0.0

    def rejection(self) -> dict[str, Any]:
        return {"reason": self.reason, "detail": self.detail, "message": self.message, **self.info}


def validate_states(
    start_tree: Path,
    solution_tree: Path,
    reference_patch: str,
    *,
    reference_classes: Sequence[str],
    reference_files: Sequence[str],
    settings: MavenSettings,
    flake_reruns: int = 3,
    timeout_s: float = 300.0,
    work_root: Path | None = None,
) -> StateValidation:
    """Apply the reference-test patch to copies of both trees and run the reference classes.

    Gates (each repeated `flake_reruns` times): start fails for the right reason, solution passes.
    Rejection reasons: `ref_patch_apply_failed`, `parent_did_not_fail`,
    `parent_infrastructure_failure`, `commit_did_not_consistently_pass` (the names of the existing
    validator, so rejected rows stay comparable).
    """
    t0 = time.monotonic()
    tmp = Path(tempfile.mkdtemp(prefix="evoh-sup-", dir=str(work_root) if work_root else None))
    start_ws, sol_ws, m2 = tmp / "start", tmp / "solution", tmp / "m2"
    classes = tuple(reference_classes)
    try:
        clone_tree(start_tree, start_ws)
        ok, err = git_apply(start_ws, reference_patch)
        if not ok:
            return StateValidation(False, "ref_patch_apply_failed", detail="start", message=err[:500], wall_s=round(time.monotonic() - t0, 3))
        clone_tree(solution_tree, sol_ws)
        ok, err = git_apply(sol_ws, reference_patch)
        if not ok:
            return StateValidation(False, "ref_patch_apply_failed", detail="solution", message=err[:500], wall_s=round(time.monotonic() - t0, 3))

        start_runs: list[tuple[MavenRun, ParentFailureDiagnosis]] = []
        start_times: list[dict[str, float]] = []
        for _ in range(flake_reruns):
            run = run_maven(start_ws, settings, ["test"], local_repo=m2, test_classes=classes, timeout_s=timeout_s)
            diag = diagnose_parent_failure(
                run, workspace_root=start_ws, reference_test_classes=classes, reference_test_files=reference_files
            )
            start_runs.append((run, diag))
            start_times.append(surefire_testcase_times(start_ws, classes))
            if not diag.right_reason:
                return StateValidation(
                    False,
                    "parent_did_not_fail" if diag.kind == "did_not_fail" else "parent_infrastructure_failure",
                    detail=diag.kind,
                    message=diag.detail,
                    info={
                        "parent_runs": [{"exit_code": r.exit_code, "kind": d.kind} for r, d in start_runs],
                        "excerpt": extract_maven_failure_excerpt(run.output)[:600],
                    },
                    wall_s=round(time.monotonic() - t0, 3),
                )
        first_run, first_diag = start_runs[0]
        ref_report = first_run.report.restricted_to(classes)
        symptom = (
            surefire_failure_excerpt(first_run.report, classes)
            if first_diag.kind == "tests"
            else compile_failure_excerpt(first_run.output)
        )
        hidden_methods = tuple(sorted({tid.split("#", 1)[1] for tid in ref_report.test_ids}))

        sol_runs: list[tuple[MavenRun, str]] = []
        sol_times: list[dict[str, float]] = []
        for _ in range(flake_reruns):
            run = run_maven(sol_ws, settings, ["test"], local_repo=m2, test_classes=classes, timeout_s=timeout_s)
            ok, why = commit_run_verdict(run, classes)
            sol_runs.append((run, why))
            sol_times.append(surefire_testcase_times(sol_ws, classes))
            if not ok:
                return StateValidation(
                    False,
                    "commit_did_not_consistently_pass",
                    detail=why,
                    info={
                        "commit_runs": [{"exit_code": r.exit_code, "verdict": w} for r, w in sol_runs],
                        "excerpt": extract_maven_failure_excerpt(run.output)[:600],
                        "failing": sorted(run.report.restricted_to(classes).failing)[:20],
                    },
                    wall_s=round(time.monotonic() - t0, 3),
                )
        return StateValidation(
            True,
            "validated",
            parent_failure_kind=first_diag.kind,
            hidden_failing=tuple(first_diag.hidden_failing),
            hidden_methods=hidden_methods,
            symptom_source=symptom,
            raw_excerpt=extract_maven_failure_excerpt(first_run.output),
            start_root=str(start_ws.resolve()),
            start_exit_codes=tuple(r.exit_code for r, _ in start_runs),
            reference_exit_codes=tuple(r.exit_code for r, _ in sol_runs),
            reference_tests_run=sol_runs[0][0].report.restricted_to(classes).tests_run,
            reference_wall_s=sol_runs[0][0].wall_seconds,
            start_testcase_times=tuple(start_times),
            reference_testcase_times=tuple(sol_times),
            start_failure_types={t: str(ref_report.details.get(t, {}).get("type", "")) for t in sorted(ref_report.failing)},
            wall_s=round(time.monotonic() - t0, 3),
        )
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def run_full_suite(tree: Path, settings: MavenSettings, *, timeout_s: float = 900.0, work_root: Path | None = None) -> MavenRun:
    """One full module test run on a disposable copy of `tree` (used for visible-suite checks)."""
    tmp = Path(tempfile.mkdtemp(prefix="evoh-sup-full-", dir=str(work_root) if work_root else None))
    try:
        ws = clone_tree(tree, tmp / "ws")
        return run_maven(ws, settings, ["test"], local_repo=tmp / "m2", test_classes=None, timeout_s=timeout_s)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def precompute_t0_baseline(
    workspace_tree: Path, toolchain: JavaToolchain, module: str | None, cache_dir: Path, *, work_root: Path | None = None
) -> dict[str, Any]:
    """Compute the launcher's T0 baseline for a start tree into `<bundle>/t0_baseline`.

    The cache key is the source fingerprint, which ignores `.git`, so a baseline computed on a
    temporary start tree is reused by `JavaOpencodeLauncher.ensure_baseline` on the bundle workspace.
    """
    cfg = load_assessment_protocol_config(DEFAULT_ASSESSMENT_TOML)
    settings = java_maven_settings(
        mvn_bin=toolchain.mvn_bin, java_home=toolchain.java_home, m2_repo=toolchain.m2_repo, module=module, config=cfg
    )
    base = compute_java_baseline(Path(workspace_tree), settings, cache_dir=Path(cache_dir), config=cfg, work_root=work_root)
    return {
        "compile_status": base.compile_status,
        "tests_status": base.tests_status,
        "tests_run": base.tests_run,
        "failing_tests": list(base.failing_tests),
        "wall_seconds": base.wall_seconds,
    }


# ── Bundles and registry ──────────────────────────────────────────────────────

def write_bundle(
    *,
    out_root: Path,
    task_id: str,
    repository: str,
    commit_sha: str,
    parent_sha: str,
    timestamp: str,
    start_tree: Path,
    reference_patch: str,
    reference_test_files: Sequence[str],
    reference_test_classes: Sequence[str],
    main_files: Sequence[str],
    maven_module: str | None,
    brief_easy: str,
    brief_hard: str,
    parent_failure_excerpt: str,
    validation_summary: Mapping[str, Any],
    hidden_extra: Mapping[str, str | bytes] | None = None,
) -> PreparedJavaTask:
    """Materialize a bundle in the `validate_and_prepare_java_task` layout and write `task_meta.json`."""
    bundle = Path(out_root).resolve() / task_id
    if bundle.exists():
        shutil.rmtree(bundle)
    hidden = bundle / "hidden"
    hidden.mkdir(parents=True)
    ws = copy_workspace(Path(start_tree), bundle / "workspace", include_git=False)
    init_base_repo(ws)
    ref_path = hidden / "reference_tests.patch"
    ref_path.write_text(reference_patch, encoding="utf-8")
    for name, content in (hidden_extra or {}).items():
        p = hidden / name
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            p.write_bytes(content)
        else:
            p.write_text(content, encoding="utf-8")
    easy, hard = bundle / "brief_easy.md", bundle / "brief_hard.md"
    easy.write_text(brief_easy, encoding="utf-8")
    hard.write_text(brief_hard, encoding="utf-8")
    task = PreparedJavaTask(
        task_id=task_id,
        repository=repository,
        commit_sha=commit_sha,
        parent_sha=parent_sha,
        timestamp=timestamp,
        bundle_dir=bundle,
        workspace_dir=ws,
        hidden_dir=hidden,
        reference_patch_path=ref_path,
        reference_test_files=tuple(reference_test_files),
        reference_test_classes=tuple(reference_test_classes),
        main_files=tuple(main_files),
        maven_module=maven_module,
        start_source_fingerprint=workspace_source_fingerprint(ws),
        brief_easy_path=easy,
        brief_hard_path=hard,
        parent_failure_excerpt=parent_failure_excerpt,
        validation_summary=dict(validation_summary),
    )
    (bundle / "task_meta.json").write_text(json.dumps(task.to_dict(), indent=2) + "\n", encoding="utf-8")
    return task


def base_validation_summary(v: StateValidation, *, flake_reruns: int, stripped: Sequence[str]) -> dict[str, Any]:
    """The `validation_summary` keys written by `validate_and_prepare_java_task` (read by hidden eval)."""
    return {
        "validated": True,
        "validator_version": VALIDATOR_VERSION,
        "supply_version": SUPPLY_VERSION,
        "flake_reruns": flake_reruns,
        "parent_failure_kind": v.parent_failure_kind,
        "hidden_failing_tests": list(v.hidden_failing),
        "parent_exit_codes": list(v.start_exit_codes),
        "commit_exit_codes": list(v.reference_exit_codes),
        "commit_tests_run": v.reference_tests_run,
        "commit_wall_s": v.reference_wall_s,
        "stripped_plugins": list(stripped),
        "validation_wall_s": v.wall_s,
    }


@dataclass(frozen=True)
class _RejectRef:
    """Duck-typed stand-in for `MinedCommit` in `record_rejected_task` (uses `task_id`, `commit_sha`)."""

    task_id: str
    commit_sha: str


class SupplyRecorder:
    """Thread-safe registry/rejection writer plus a per-source candidate log (`supply/<source>.jsonl`)."""

    def __init__(self, out_root: Path, log_path: Path | None) -> None:
        self.out_root = Path(out_root)
        self.out_root.mkdir(parents=True, exist_ok=True)
        self.log_path = Path(log_path) if log_path else None
        self._lock = threading.Lock()

    def validated(self, task: PreparedJavaTask, log_row: Mapping[str, Any]) -> None:
        from .tasks import record_validated_task

        with self._lock:
            record_validated_task(self.out_root, task)
            self._log({**log_row, "outcome": "validated"})

    def rejected(self, task_id: str, commit_sha: str, info: Mapping[str, Any], log_row: Mapping[str, Any]) -> None:
        from .tasks import record_rejected_task

        with self._lock:
            record_rejected_task(self.out_root, _RejectRef(task_id, commit_sha), info)  # type: ignore[arg-type]
            self._log({**log_row, "outcome": "rejected", "reason": info.get("reason"), "detail": info.get("detail")})

    def note(self, log_row: Mapping[str, Any]) -> None:
        with self._lock:
            self._log(log_row)

    def _log(self, row: Mapping[str, Any]) -> None:
        if self.log_path is not None:
            _append_jsonl(self.log_path, {**row, "recorded_at": time.time()})


def prune_registry(out_root: Path, task_ids: Iterable[str]) -> list[str]:
    """Drop superseded tasks (re-processed and now rejected): rewrite `registry.jsonl` without them
    and delete their bundles. `rejected.jsonl` keeps the newer rejection rows. Returns pruned ids."""
    ids = set(task_ids)
    path = Path(out_root) / REGISTRY_FILE
    if not ids or not path.is_file():
        return []
    keep, pruned = [], set()
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            tid = str(json.loads(line).get("task_id"))
        except json.JSONDecodeError:
            tid = ""
        if tid in ids:
            pruned.add(tid)
        elif line.strip():
            keep.append(line)
    tmp = path.with_suffix(".jsonl.tmp")
    tmp.write_text("".join(ln + "\n" for ln in keep), encoding="utf-8")
    os.replace(tmp, path)
    for tid in pruned:
        shutil.rmtree(Path(out_root) / tid, ignore_errors=True)
    return sorted(pruned)


def registry_rows(out_root: Path) -> list[dict[str, Any]]:
    return _read_jsonl(Path(out_root) / REGISTRY_FILE)


def rejected_rows(out_root: Path) -> list[dict[str, Any]]:
    return _read_jsonl(Path(out_root) / REJECTED_FILE)

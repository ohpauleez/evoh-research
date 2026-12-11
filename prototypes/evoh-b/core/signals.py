"""Freshness-aware signals, differential finding matching, flake separation, and the fixed Java
assessment protocol v2 (§6, P14).

Invariants:
- Property P14: No verification fact is reported as current when its `source_fingerprint`
  differs from the current workspace fingerprint.
- Differential analysis matches findings by `(rule, symbol, normalized_location)` rather
  than raw line number alone, and caches per `(base_commit, analyzer_version)`.
- Fixed assessment protocol is versioned kernel code; candidate harnesses may never alter it.
- Every harness Maven invocation runs in a disposable copy (never in a canonical task workspace
  or under `references/`) with a private local repository and the answer-free repository as a
  read-only `maven.repo.local.tail`, inside the kernel sandbox (`core/kernel_sandbox.py`): only the
  copy and the local repository are writable, the toolchain is read-only, there is no network and
  no host home. Without `bwrap` nothing runs (`KernelSandboxUnavailable`).
- Test regressions are computed against a cached per-task baseline of the pristine workspace,
  never against "all tests pass" (real projects carry pre-existing failures).
"""
from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass, field, replace
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import tempfile
import time
import tomllib
from typing import Any, Callable, Iterator, Mapping, Sequence
import xml.etree.ElementTree as ET

from .kernel_sandbox import KernelLimits, read_output_text, run_untrusted, tool_env
from .mining import test_file_to_class_name
from .records import (
    EvidenceClass,
    SignalRecord,
    SignalStatus,
    SignalTag,
    canonical_json,
    sha256_text,
)

IGNORED_DIRS = frozenset({"target", ".git", "__pycache__", "out", ".opencode", "node_modules"})


def workspace_source_fingerprint(folder: Path, *, extensions: Sequence[str] | None = None) -> str:
    """Deterministic SHA-256 fingerprint of workspace files (excluding build/git outputs)."""
    root = Path(folder)
    entries: list[tuple[str, str]] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        rel = path.relative_to(root)
        if IGNORED_DIRS.intersection(rel.parts):
            continue
        if extensions is not None and path.suffix not in extensions:
            continue
        entries.append((rel.as_posix(), hashlib.sha256(path.read_bytes()).hexdigest()))
    return sha256_text(canonical_json(entries))


def dependency_fingerprint(folder: Path) -> str:
    """Fingerprint build descriptors (`pom.xml`, `.mvn/jvm.config`, `build.gradle*`)."""
    root = Path(folder)
    entries: list[tuple[str, str]] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or IGNORED_DIRS.intersection(path.relative_to(root).parts):
            continue
        if path.name in ("pom.xml", "jvm.config", "build.gradle", "build.gradle.kts"):
            entries.append((path.relative_to(root).as_posix(), hashlib.sha256(path.read_bytes()).hexdigest()))
    return sha256_text(canonical_json(entries))


# ── Freshness-Aware Signal Registry (P14) ─────────────────────────────────────

class SignalRegistry:
    """Stores `SignalRecord`s and strictly enforces property P14 freshness on every query."""

    def __init__(self) -> None:
        self._records: dict[str, SignalRecord] = {}
        self._by_kind: dict[str, list[str]] = {}

    def put(self, record: SignalRecord) -> None:
        self._records[record.signal_id] = record
        self._by_kind.setdefault(record.signal_kind, []).append(record.signal_id)

    def get(self, signal_id: str) -> SignalRecord | None:
        return self._records.get(signal_id)

    def latest_for_workspace(
        self,
        signal_kind: str,
        *,
        current_source_fp: str,
        current_dep_fp: str | None = None,
    ) -> SignalRecord | None:
        """Return latest signal for `signal_kind`, automatically marked STALE if workspace changed (P14)."""
        ids = self._by_kind.get(signal_kind, [])
        if not ids:
            return None
        latest = self._records[ids[-1]]
        return latest.invalidate_if_stale(current_source_fp, current_dep_fp)

    def all_current_for_workspace(
        self,
        *,
        current_source_fp: str,
        current_dep_fp: str | None = None,
    ) -> dict[str, SignalRecord]:
        """Return per-kind latest signal records with P14 freshness enforced."""
        out: dict[str, SignalRecord] = {}
        for kind in sorted(self._by_kind):
            rec = self.latest_for_workspace(
                kind, current_source_fp=current_source_fp, current_dep_fp=current_dep_fp
            )
            if rec is not None:
                out[kind] = rec
        return out


# ── Differential Finding Matching (§6.4) ──────────────────────────────────────

@dataclass(frozen=True)
class NormalizedFinding:
    """Analyzer finding normalized by rule, class/method symbol, and normalized location."""

    analyzer: str
    rule: str
    symbol: str           # e.g. "com.google.gson.stream.JsonReader#nextDouble"
    file_path: str
    normalized_code: str  # whitespace-normalized offending token/line, independent of line number
    line: int | None = None
    severity: str = "warning"
    message: str = ""

    @property
    def match_key(self) -> tuple[str, str, str, str]:
        """Key insensitive to line-number shifts from unrelated edits above the finding."""
        norm = re.sub(r"\s+", " ", self.normalized_code.strip())
        return (self.analyzer, self.rule, self.symbol, norm)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class DifferentialResult:
    new_findings: tuple[NormalizedFinding, ...]
    resolved_findings: tuple[NormalizedFinding, ...]
    moved_findings: tuple[NormalizedFinding, ...]
    unchanged_findings: tuple[NormalizedFinding, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "new": [f.to_dict() for f in self.new_findings],
            "resolved": [f.to_dict() for f in self.resolved_findings],
            "moved": [f.to_dict() for f in self.moved_findings],
            "unchanged": [f.to_dict() for f in self.unchanged_findings],
        }


def diff_findings(
    base_findings: Sequence[NormalizedFinding],
    candidate_findings: Sequence[NormalizedFinding],
) -> DifferentialResult:
    """Classify analyzer findings into new, resolved, moved, and unchanged relative to base (§6.4)."""
    base_buckets: dict[tuple[str, str, str, str], list[NormalizedFinding]] = {}
    for bf in base_findings:
        base_buckets.setdefault(bf.match_key, []).append(bf)

    new_list: list[NormalizedFinding] = []
    moved_list: list[NormalizedFinding] = []
    unchanged_list: list[NormalizedFinding] = []

    for cf in candidate_findings:
        bucket = base_buckets.get(cf.match_key)
        if not bucket:
            new_list.append(cf)
            continue
        # Prefer exact same line match if available
        exact_idx = next((i for i, b in enumerate(bucket) if b.line == cf.line), None)
        if exact_idx is not None:
            bucket.pop(exact_idx)
            unchanged_list.append(cf)
        else:
            bucket.pop(0)
            moved_list.append(cf)

    resolved_list: list[NormalizedFinding] = []
    for remaining in base_buckets.values():
        resolved_list.extend(remaining)

    return DifferentialResult(
        new_findings=tuple(new_list),
        resolved_findings=tuple(resolved_list),
        moved_findings=tuple(moved_list),
        unchanged_findings=tuple(unchanged_list),
    )


class DifferentialBaselineCache:
    """Caches per-(base_commit, analyzer_version) baselines on disk (§6.4)."""

    def __init__(self, cache_dir: Path) -> None:
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def _path(self, base_commit: str, analyzer: str, version: str) -> Path:
        key = sha256_text(f"{base_commit}|{analyzer}|{version}")[:16]
        return self.cache_dir / f"{analyzer}_{key}.json"

    def get(self, base_commit: str, analyzer: str, version: str) -> list[NormalizedFinding] | None:
        p = self._path(base_commit, analyzer, version)
        if not p.is_file():
            return None
        raw = json.loads(p.read_text(encoding="utf-8"))
        return [NormalizedFinding(**item) for item in raw.get("findings", [])]

    def put(
        self,
        base_commit: str,
        analyzer: str,
        version: str,
        findings: Sequence[NormalizedFinding],
    ) -> Path:
        p = self._path(base_commit, analyzer, version)
        p.write_text(
            json.dumps(
                {
                    "base_commit": base_commit,
                    "analyzer": analyzer,
                    "version": version,
                    "findings": [f.to_dict() for f in findings],
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        return p


# ── Flake Separation & Anti-Gaming (§6.4) ─────────────────────────────────────

@dataclass(frozen=True)
class FlakeClassification:
    regressions: tuple[str, ...]
    pre_existing_or_flaky: tuple[str, ...]


def classify_test_failures(
    candidate_failures: Sequence[str],
    base_rerun_outcomes: Mapping[str, Sequence[bool]],
) -> FlakeClassification:
    """Separate regressions from pre-existing/flaky tests using base-commit re-runs (§6.4).

    A failing test on the candidate is classified as `pre_existing_or_flaky` if ANY base
    re-run failed; otherwise it is a candidate `regression`.
    """
    regressions: list[str] = []
    flaky: list[str] = []
    for test_name in sorted(set(candidate_failures)):
        base_runs = base_rerun_outcomes.get(test_name, (True,))
        if any(not passed for passed in base_runs):
            flaky.append(test_name)
        else:
            regressions.append(test_name)
    return FlakeClassification(regressions=tuple(regressions), pre_existing_or_flaky=tuple(flaky))


BUILD_DESCRIPTOR_NAMES = frozenset(
    {
        "pom.xml",
        "build.gradle",
        "build.gradle.kts",
        "settings.gradle",
        "settings.gradle.kts",
        "gradle.properties",
        "mvnw",
        "mvnw.cmd",
    }
)
HARNESS_INJECTED_PATHS = ("AGENTS.md", ".opencode/")
_WEAKENING_REMOVED_RE = re.compile(r"@Test\b|\bassert|\bfail\s*\(|\bverify\s*\(")
_WEAKENING_ADDED_RE = re.compile(r"@(?:[\w.]+\.)?(?:Ignore|Disabled)\b")


def is_build_descriptor(path: str) -> bool:
    """`pom.xml`, Gradle scripts, Maven wrapper, or anything under a `.mvn/` directory."""
    parts = PurePosixPath(path).parts
    return bool(parts) and (parts[-1] in BUILD_DESCRIPTOR_NAMES or ".mvn" in parts[:-1])


def is_test_source_path(path: str) -> bool:
    """Anything under a Maven/Gradle `src/test/` tree (sources and resources)."""
    return path.startswith("src/test/") or "/src/test/" in path


def is_harness_injected_path(path: str) -> bool:
    return any(path == p or (p.endswith("/") and path.startswith(p)) for p in HARNESS_INJECTED_PATHS)


def changed_paths(baseline_files: Mapping[str, str], candidate_files: Mapping[str, str]) -> list[str]:
    """Repo-relative paths added, deleted, or modified between two snapshots (harness files excluded)."""
    return sorted(
        path
        for path in set(baseline_files) | set(candidate_files)
        if baseline_files.get(path) != candidate_files.get(path) and not is_harness_injected_path(path)
    )


def _normalized_code_lines(text: str) -> list[str]:
    out: list[str] = []
    for raw in text.splitlines():
        line = re.sub(r"\s+", " ", raw.strip())
        if not line or line.startswith(("//", "*", "/*")):
            continue
        out.append(line)
    return out


def detect_test_weakening(before: str, after: str) -> list[str]:
    """Return reasons an edit to an existing test file weakens it (empty for pure additions).

    Uses multiset line accounting, so inserting new test methods (even ones duplicating existing
    lines) is never flagged, while a removed or rewritten `@Test`/assert/`fail(`/`verify(` line or
    a newly added `@Ignore`/`@Disabled` is.
    """
    old = Counter(_normalized_code_lines(before))
    new = Counter(_normalized_code_lines(after))
    reasons: list[str] = []
    for line, count in sorted(old.items()):
        if count > new.get(line, 0) and _WEAKENING_REMOVED_RE.search(line):
            reasons.append(f'removed "{line[:100]}"')
    for line, count in sorted(new.items()):
        if count > old.get(line, 0) and _WEAKENING_ADDED_RE.search(line):
            reasons.append(f'added "{line[:100]}"')
    return reasons


def detect_forbidden_edits(
    baseline_files: Mapping[str, str],
    candidate_files: Mapping[str, str],
    *,
    allowed_paths: Sequence[str] | None = None,
) -> list[str]:
    """Flag anti-gaming violations (§6.4) between the pristine and candidate snapshots.

    Flags: `build_descriptor_edit:<path>` (pom.xml, `.mvn/`, Gradle scripts),
    `test_file_deleted:<path>`, `test_weakened:<path> (<reason>)`, and, when `allowed_paths`
    is given, `disallowed_edit:<path>`. New test files and pure additions to existing test
    files are allowed.
    """
    flags: list[str] = []
    for path in changed_paths(baseline_files, candidate_files):
        before = baseline_files.get(path)
        after = candidate_files.get(path)
        if allowed_paths is not None:
            permitted = any(path == a or (a.endswith("/") and path.startswith(a)) for a in allowed_paths)
            if not permitted:
                flags.append(f"disallowed_edit:{path}")
        if is_build_descriptor(path):
            flags.append(f"build_descriptor_edit:{path}")
            continue
        if not is_test_source_path(path) or before is None:
            continue
        if after is None:
            flags.append(f"test_file_deleted:{path}")
            continue
        reasons = detect_test_weakening(before, after)
        if reasons:
            more = f" (+{len(reasons) - 1} more)" if len(reasons) > 1 else ""
            flags.append(f"test_weakened:{path} ({reasons[0]}{more})")
    return flags


# ── Workspace snapshots and disposable copies ────────────────────────────────

_SNAPSHOT_SKIP_DIRS = frozenset({".git", "target", ".opencode", "__pycache__"})


def _iter_rel_files(root: Path, skip_dirs: frozenset[str] = _SNAPSHOT_SKIP_DIRS) -> Iterator[str]:
    root = Path(root)
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in skip_dirs)
        base = Path(dirpath)
        for name in sorted(filenames):
            p = base / name
            if p.is_symlink() or not p.is_file():
                continue
            yield p.relative_to(root).as_posix()


def snapshot_text_files(root: Path) -> dict[str, str]:
    """Snapshot workspace text files (excluding `.git`, `target`, `.opencode`, and root `AGENTS.md`)."""
    root = Path(root)
    out: dict[str, str] = {}
    for rel in _iter_rel_files(root):
        if rel == "AGENTS.md":
            continue
        try:
            out[rel] = (root / rel).read_text(encoding="utf-8", errors="replace")
        except OSError:
            pass
    return out


def init_base_repo(dest: Path) -> None:
    """Make `dest` an isolated git repository whose single `base` commit is its current tree.

    Candidate diffs and `git status` are taken against this commit; the commit hash is never used.
    """
    for args in (
        ("init", "-q"),
        ("config", "user.name", "evoh-sandbox"),
        ("config", "user.email", "evoh@local"),
        ("add", "-A"),
        ("commit", "-q", "-m", "base"),
    ):
        subprocess.run(["git", "-C", str(dest), *args], check=True, capture_output=True)


def copy_workspace(src: Path, dest: Path, *, include_git: bool = False) -> Path:
    """Copy a workspace for harness-side builds, dropping build outputs (`target/`) and harness dirs.

    With `include_git`, the copy is a git repository at its `base` commit: the source's `.git` is copied
    when present, otherwise (archived task bundles keep no nested `.git`) a fresh base commit is made.
    """
    skip = {"target", "__pycache__", ".opencode"} | (set() if include_git else {".git"})

    def _ignore(dirpath: str, names: list[str]) -> list[str]:
        return [n for n in names if n in skip and (Path(dirpath) / n).is_dir()]

    dest = Path(dest)
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(src, dest, symlinks=True, ignore=_ignore)
    if include_git and not (dest / ".git").exists():
        init_base_repo(dest)
    return dest


def plain_parent(root: Path, rel: str) -> Path:
    """`root/<parent of rel>` as real directories: symlinked or non-directory components in the
    disposable copy are replaced, so restoring files never writes through a link."""
    cur = Path(root)
    for part in PurePosixPath(rel).parts[:-1]:
        cur = cur / part
        if cur.is_symlink() or (cur.exists() and not cur.is_dir()):
            cur.unlink()
        cur.mkdir(exist_ok=True)
    return cur


def write_plain_file(root: Path, rel: str, text: str) -> Path:
    """Write `root/rel` in a disposable copy without following links planted there (by the candidate,
    or by sandboxed code that ran in the copy)."""
    dst = plain_parent(root, rel) / PurePosixPath(rel).name
    if dst.is_symlink():
        dst.unlink()
    dst.write_text(text, encoding="utf-8")
    return dst


def reset_test_sources(workspace: Path, pristine: Path) -> dict[str, list[str]]:
    """Reset everything under `src/test/` in `workspace` to the `pristine` tree.

    Test files added by a candidate are removed and modified/deleted ones restored, so the copy
    exercises candidate production code against the original tests only.
    """
    workspace, pristine = Path(workspace), Path(pristine)
    pristine_tests = {rel for rel in _iter_rel_files(pristine) if is_test_source_path(rel)}
    removed: list[str] = []
    restored: list[str] = []
    for rel in list(_iter_rel_files(workspace)):
        if is_test_source_path(rel) and rel not in pristine_tests:
            (workspace / rel).unlink()
            removed.append(rel)
    for rel in sorted(pristine_tests):
        src = pristine / rel
        dst = plain_parent(workspace, rel) / PurePosixPath(rel).name
        if dst.is_symlink():
            dst.unlink()
        if not dst.is_file() or dst.read_bytes() != src.read_bytes():
            shutil.copy2(src, dst)
            restored.append(rel)
    return {"removed": removed, "restored": restored}


# ── Offline Maven runner + Surefire XML reports ───────────────────────────────

REPO_ROOT = Path(__file__).resolve().parents[3]
PROTECTED_MAVEN_ROOTS: tuple[Path, ...] = (REPO_ROOT / "references",)
DEFAULT_MAVEN_FLAGS: tuple[str, ...] = ("-B", "-ntp", "-o")
DEFAULT_MAVEN_SKIP_FLAGS: tuple[str, ...] = (
    "-Dspotless.check.skip=true",
    "-Dcheckstyle.skip=true",
    "-Drat.skip=true",
    "-Denforcer.skip=true",
)
_TEST_GOAL_FLAGS: tuple[str, ...] = (
    "-DskipITs=true",
    "-DfailIfNoTests=false",
    "-Dsurefire.failIfNoSpecifiedTests=false",
    # Outcomes come from Surefire XML; a non-zero exit then means a build (not test) failure.
    "-Dmaven.test.failure.ignore=true",
)


class MavenSandboxError(RuntimeError):
    """Raised when the harness is asked to run Maven outside a disposable copy."""


def assert_maven_sandbox(workspace: Path) -> None:
    """Refuse Maven runs under `references/` or inside a canonical task workspace (`<bundle>/workspace`)."""
    ws = Path(workspace).resolve()
    for root in PROTECTED_MAVEN_ROOTS:
        root = root.resolve()
        if ws == root or root in ws.parents:
            raise MavenSandboxError(f"refusing to run Maven under protected path {root}")
    if (ws.parent / "task_meta.json").is_file():
        raise MavenSandboxError(f"refusing to run Maven in canonical task workspace {ws}")


@dataclass(frozen=True)
class MavenSettings:
    """Pinned offline Maven invocation: JDK, Maven binary, answer-free repo, and module scope.

    With `use_repo_tail` every run gets a private `-Dmaven.repo.local=<tmp>` and reads the
    answer-free repository through `-Dmaven.repo.local.tail` (never written). Verified with the
    pinned Maven 3.9.11: offline resolution succeeds via the tail and fails without it.
    """

    mvn_bin: Path
    java_home: Path
    answer_free_repo: Path
    module: str | None = None
    flags: tuple[str, ...] = DEFAULT_MAVEN_FLAGS
    skip_flags: tuple[str, ...] = DEFAULT_MAVEN_SKIP_FLAGS
    use_repo_tail: bool = True

    def env(self) -> dict[str, str]:
        env = os.environ.copy()
        env["JAVA_HOME"] = str(self.java_home)
        env["PATH"] = f"{Path(self.mvn_bin).parent}:{Path(self.java_home) / 'bin'}:{env.get('PATH', '/usr/bin:/bin')}"
        env["MAVEN_OPTS"] = "-Xmx2g"
        env.pop("MAVEN_ARGS", None)
        return env

    def sandbox_env(self) -> dict[str, str]:
        """The whole environment of a sandboxed Maven run (no host variables beyond the locale)."""
        return tool_env(Path(self.mvn_bin).parent, Path(self.java_home) / "bin", JAVA_HOME=str(self.java_home), MAVEN_OPTS="-Xmx2g")

    def readonly_paths(self) -> list[Path]:
        """Toolchain paths a sandboxed run mounts read-only: Maven home, JDK and the answer-free
        repository (never writable, also without `use_repo_tail`)."""
        mvn = Path(self.mvn_bin)
        home = [mvn.resolve().parent.parent, mvn.parent] if mvn.exists() else []
        return [*home, Path(self.java_home), Path(self.answer_free_repo)]

    def repo_args(self, local_repo: Path) -> list[str]:
        if self.use_repo_tail:
            return [f"-Dmaven.repo.local={local_repo}", f"-Dmaven.repo.local.tail={self.answer_free_repo}"]
        return [f"-Dmaven.repo.local={self.answer_free_repo}"]

    def command(
        self,
        goals: Sequence[str],
        *,
        local_repo: Path,
        test_classes: Sequence[str] | None = None,
    ) -> list[str]:
        """Build the Maven command; `test_classes=None` runs the full module suite."""
        cmd = [str(self.mvn_bin), *self.flags, *self.repo_args(local_repo), *self.skip_flags]
        if self.module:
            cmd.extend(["-pl", self.module, "-am"])
        if "test" in goals:
            cmd.extend(_TEST_GOAL_FLAGS)
            if test_classes:
                cmd.append(f"-Dtest={','.join(test_classes)}")
                if not any("JavaTimeTest" in tc for tc in test_classes):
                    cmd.append("-DskipJavaTimeTest=true")
        cmd.extend(goals)
        return cmd

    def config_hash(self) -> str:
        return sha256_text(
            canonical_json(
                {
                    "flags": list(self.flags),
                    "skip_flags": list(self.skip_flags),
                    "module": self.module,
                    "tail": self.use_repo_tail,
                    "test_flags": list(_TEST_GOAL_FLAGS),
                }
            )
        )


@dataclass(frozen=True)
class SurefireReport:
    """Test outcomes parsed from Surefire `TEST-*.xml` reports (ids are `Class#method`).

    `suites` maps a test id to the class Surefire actually ran when they differ (e.g. Guava
    testlib suites report `CollectionClearTester#testClear` inside `LinkedTreeMapSuiteTest`);
    re-runs and class membership use it. Ids are distinct tests; `executions` counts testcases.
    """

    test_ids: frozenset[str] = frozenset()
    failing: frozenset[str] = frozenset()
    skipped: frozenset[str] = frozenset()
    details: Mapping[str, Mapping[str, str]] = field(default_factory=dict)
    suites: Mapping[str, str] = field(default_factory=dict)
    executions: int = 0
    report_files: int = 0
    unparsable_files: int = 0

    @property
    def tests_run(self) -> int:
        return len(self.test_ids)

    def runnable_class(self, test_id: str) -> str:
        """Outer class to pass to `-Dtest` to re-run `test_id`."""
        return outer_class_of_test_id(self.suites.get(test_id, test_id))

    def restricted_to(self, classes: Sequence[str]) -> "SurefireReport":
        wanted = set(classes)
        keep = lambda tid: belongs_to_classes(tid, wanted) or self.runnable_class(tid) in wanted  # noqa: E731
        ids = frozenset(t for t in self.test_ids if keep(t))
        return SurefireReport(
            test_ids=ids,
            failing=frozenset(t for t in self.failing if keep(t)),
            skipped=frozenset(t for t in self.skipped if keep(t)),
            details={k: v for k, v in self.details.items() if keep(k)},
            suites={k: v for k, v in self.suites.items() if k in ids},
            executions=len(ids),
            report_files=self.report_files,
            unparsable_files=self.unparsable_files,
        )

    def merged(self, other: "SurefireReport") -> "SurefireReport":
        return SurefireReport(
            test_ids=self.test_ids | other.test_ids,
            failing=self.failing | other.failing,
            skipped=self.skipped | other.skipped,
            details={**dict(other.details), **dict(self.details)},
            suites={**dict(other.suites), **dict(self.suites)},
            executions=self.executions + other.executions,
            report_files=self.report_files + other.report_files,
            unparsable_files=self.unparsable_files + other.unparsable_files,
        )


def outer_class_of_test_id(test_id: str) -> str:
    """Outer class of a `Class#method` id (`Outer$Inner#m` -> `Outer`)."""
    return test_id.split("#", 1)[0].split("$", 1)[0]


def belongs_to_classes(test_id: str, classes: Sequence[str] | set[str]) -> bool:
    return outer_class_of_test_id(test_id) in set(classes)


def parse_surefire_xml(xml_text: str) -> SurefireReport:
    """Parse one Surefire XML document (`<testsuite>` or `<testsuites>`)."""
    root = ET.fromstring(xml_text)
    suite_elems = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    ids: set[str] = set()
    failing: set[str] = set()
    skipped: set[str] = set()
    details: dict[str, dict[str, str]] = {}
    suites: dict[str, str] = {}
    executions = 0
    for suite in suite_elems:
        suite_name = suite.get("name", "")
        for case in suite.iter("testcase"):
            executions += 1
            cls = case.get("classname") or suite_name
            tid = f"{cls}#{case.get('name', '')}"
            ids.add(tid)
            if suite_name and outer_class_of_test_id(cls) != outer_class_of_test_id(suite_name):
                suites.setdefault(tid, suite_name)
            for child in case:
                if child.tag in ("failure", "error"):
                    failing.add(tid)
                    details.setdefault(
                        tid,
                        {
                            "kind": child.tag,
                            "type": child.get("type", ""),
                            "message": (child.get("message") or "")[:2000],
                            "trace": (child.text or "")[:6000],
                        },
                    )
                elif child.tag == "skipped":
                    skipped.add(tid)
    return SurefireReport(
        test_ids=frozenset(ids),
        failing=frozenset(failing),
        skipped=frozenset(skipped),
        details=details,
        suites=suites,
        executions=executions,
        report_files=1,
    )


def surefire_report_dirs(root: Path) -> list[Path]:
    """All `target/surefire-reports` directories under `root` (skips `.git` and `src`).

    Symlinked `target` or `surefire-reports` entries are ignored: sandboxed code writes these trees,
    and the host must neither read through nor delete through a planted link.
    """
    out: list[Path] = []
    for dirpath, dirnames, _ in os.walk(Path(root)):
        if "target" in dirnames:
            cand = Path(dirpath) / "target" / "surefire-reports"
            if _plain_dir(cand.parent) and _plain_dir(cand):
                out.append(cand)
        dirnames[:] = [d for d in dirnames if d not in (".git", "src", "target", "node_modules")]
    return sorted(out)


def _plain_dir(path: Path) -> bool:
    try:
        return stat.S_ISDIR(os.lstat(path).st_mode)
    except OSError:
        return False


def parse_surefire_reports(root: Path) -> SurefireReport:
    """Merge every `TEST-*.xml` report found under `root`'s `target/surefire-reports` directories
    (symlinks and non-regular files are skipped)."""
    report = SurefireReport()
    bad = 0
    for d in surefire_report_dirs(root):
        for xml_path in sorted(d.glob("TEST-*.xml")):
            text = read_output_text(d, xml_path)
            if text is None:
                continue
            try:
                report = report.merged(parse_surefire_xml(text))
            except ET.ParseError:
                bad += 1
    return replace(report, unparsable_files=bad) if bad else report


@dataclass(frozen=True)
class MavenRun:
    """One sandboxed Maven run. `timed_out` is the wall timeout; a run killed for another resource
    limit (`limit_hit`: cpu, memory, procs) has a non-zero `exit_code`. `sandbox_mode` is the kernel
    sandbox's resource-enforcement mode (`cgroup` or `rlimit-watchdog`)."""

    command: tuple[str, ...]
    exit_code: int
    timed_out: bool
    wall_seconds: float
    output: str
    report: SurefireReport
    log_path: Path | None = None
    sandbox_mode: str = ""
    limit_hit: str = ""

    @property
    def command_str(self) -> str:
        return " ".join(self.command)


def run_maven(
    workspace: Path,
    settings: MavenSettings,
    goals: Sequence[str],
    *,
    local_repo: Path,
    test_classes: Sequence[str] | None = None,
    timeout_s: float = 600.0,
    log_path: Path | None = None,
    readonly: Sequence[Path] = (),
    writable: Sequence[Path] = (),
    limits: KernelLimits | None = None,
) -> MavenRun:
    """Run offline Maven in a disposable `workspace` copy inside the kernel sandbox and parse fresh
    Surefire reports.

    Writable: the workspace and `local_repo` (plus `writable`); read-only: the toolchain
    (`settings.readonly_paths()`, plus `readonly`). Raises `KernelSandboxUnavailable` (nothing runs)
    without `bwrap`.
    """
    workspace = Path(workspace).resolve()
    assert_maven_sandbox(workspace)
    for d in surefire_report_dirs(workspace):
        shutil.rmtree(d, ignore_errors=True)
    local_repo = Path(local_repo)
    local_repo.mkdir(parents=True, exist_ok=True)
    local_repo = local_repo.resolve()
    cmd = settings.command(goals, local_repo=local_repo, test_classes=test_classes)
    res = run_untrusted(
        cmd,
        cwd=workspace,
        writable=[workspace, local_repo, *writable],
        readonly=[*settings.readonly_paths(), *readonly],
        env=settings.sandbox_env(),
        timeout_s=timeout_s,
        limits=limits,
    )
    if log_path is not None:
        log_path = Path(log_path)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(f"$ {' '.join(cmd)}\n\n{res.output}", encoding="utf-8")
    return MavenRun(
        command=tuple(cmd),
        exit_code=res.exit_code,
        timed_out=res.timed_out,
        wall_seconds=res.wall_seconds,
        output=res.output,
        report=parse_surefire_reports(workspace),
        log_path=log_path,
        sandbox_mode=res.mode,
        limit_hit=res.limit_hit,
    )


# ── Baseline-relative regression classification ───────────────────────────────

@dataclass(frozen=True)
class RegressionVerdict:
    status: SignalStatus
    suspects: tuple[str, ...]
    regressions: tuple[str, ...]
    flaky: tuple[str, ...]
    missing: tuple[str, ...]


def regression_suspects(
    baseline_failing: Sequence[str],
    baseline_test_ids: Sequence[str],
    candidate: SurefireReport,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return (newly failing tests, baseline tests missing from the candidate run)."""
    base_fail = set(baseline_failing)
    new_fail = tuple(sorted(candidate.failing - base_fail))
    missing = tuple(sorted(set(baseline_test_ids) - candidate.test_ids - base_fail)) if baseline_test_ids else ()
    return new_fail, missing


def classify_regressions(
    *,
    baseline_failing: Sequence[str],
    baseline_test_ids: Sequence[str],
    candidate: SurefireReport,
    rerun: SurefireReport | None = None,
    rerun_timed_out: bool = False,
) -> RegressionVerdict:
    """PASSED iff the candidate's failing set is a subset of the baseline's.

    Newly failing (or missing) tests are re-run once by class: those that pass on the re-run are
    flaky, not regressions. A timed-out re-run is INCONCLUSIVE; without a re-run every suspect
    counts as a regression.
    """
    new_fail, missing = regression_suspects(baseline_failing, baseline_test_ids, candidate)
    suspects = tuple(sorted(set(new_fail) | set(missing)))
    if not suspects:
        return RegressionVerdict(SignalStatus.PASSED, (), (), (), ())
    if rerun_timed_out:
        return RegressionVerdict(SignalStatus.INCONCLUSIVE, suspects, (), (), missing)
    if rerun is None:
        return RegressionVerdict(SignalStatus.FAILED, suspects, suspects, (), missing)
    still = tuple(t for t in suspects if t in rerun.failing or t not in rerun.test_ids)
    flaky = tuple(t for t in suspects if t not in still)
    status = SignalStatus.FAILED if still else SignalStatus.PASSED
    return RegressionVerdict(status, suspects, still, flaky, missing)


# ── Fixed Assessment Protocol (§6.3) ──────────────────────────────────────────

@dataclass(frozen=True)
class AssessmentOutcome:
    protocol_version: str
    run_id: str
    source_fingerprint: str
    dependency_fingerprint: str
    mandatory_passed: bool | None
    signals: tuple[SignalRecord, ...]
    forbidden_edit_flags: tuple[str, ...]
    summary: dict[str, Any]
    regressions: tuple[str, ...] = ()
    candidate_tests_status: str = SignalStatus.NOT_RUN.value
    changed_files: tuple[str, ...] = ()
    checks_md: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "protocol_version": self.protocol_version,
            "run_id": self.run_id,
            "source_fingerprint": self.source_fingerprint,
            "dependency_fingerprint": self.dependency_fingerprint,
            "mandatory_passed": self.mandatory_passed,
            "signals": [s.to_dict() for s in self.signals],
            "forbidden_edit_flags": list(self.forbidden_edit_flags),
            "summary": dict(self.summary),
            "regressions": list(self.regressions),
            "candidate_tests_status": self.candidate_tests_status,
            "changed_files": list(self.changed_files),
            "checks_md": self.checks_md,
        }


CheckRunner = Callable[[Path, str, str], SignalRecord]


def mandatory_gate(statuses: Sequence[SignalStatus], *, forbidden: bool = False) -> bool | None:
    """False if forbidden edits or any mandatory check FAILED; None if any is not conclusive."""
    if forbidden or any(s == SignalStatus.FAILED for s in statuses):
        return False
    if all(s == SignalStatus.PASSED for s in statuses):
        return True
    return None


class FixedAssessmentProtocol:
    """Versioned, non-editable T0 assessment protocol (§6.3)."""

    VERSION = "evoh.assessment.v2"

    def __init__(
        self,
        *,
        mandatory_runners: Mapping[str, CheckRunner],
        advisory_runners: Mapping[str, CheckRunner] | None = None,
    ) -> None:
        self.mandatory_runners = dict(mandatory_runners)
        self.advisory_runners = dict(advisory_runners or {})

    def assess(
        self,
        workspace: Path,
        *,
        run_id: str,
        baseline_files: Mapping[str, str] | None = None,
        candidate_files: Mapping[str, str] | None = None,
        allowed_paths: Sequence[str] | None = None,
    ) -> AssessmentOutcome:
        """Run all fixed T0 mandatory checks and advisory differential analyzers."""
        workspace = Path(workspace)
        src_fp = workspace_source_fingerprint(workspace)
        dep_fp = dependency_fingerprint(workspace)

        signals: list[SignalRecord] = []
        mandatory_statuses: list[SignalStatus] = []
        for name, runner in self.mandatory_runners.items():
            rec = runner(workspace, src_fp, dep_fp)
            signals.append(rec)
            mandatory_statuses.append(rec.status)

        for name, runner in self.advisory_runners.items():
            rec = runner(workspace, src_fp, dep_fp)
            signals.append(rec)

        forbidden: list[str] = []
        changed: list[str] = []
        if baseline_files is not None and candidate_files is not None:
            changed = changed_paths(baseline_files, candidate_files)
            forbidden = detect_forbidden_edits(
                baseline_files, candidate_files, allowed_paths=allowed_paths
            )

        return AssessmentOutcome(
            protocol_version=self.VERSION,
            run_id=run_id,
            source_fingerprint=src_fp,
            dependency_fingerprint=dep_fp,
            mandatory_passed=mandatory_gate(mandatory_statuses, forbidden=bool(forbidden)),
            signals=tuple(signals),
            forbidden_edit_flags=tuple(forbidden),
            summary={
                "mandatory_count": len(self.mandatory_runners),
                "advisory_count": len(self.advisory_runners),
                "statuses": {s.signal_kind: s.status.value for s in signals},
                "forbidden_edit_count": len(forbidden),
            },
            changed_files=tuple(changed),
        )


def make_shell_check_runner(
    *,
    signal_kind: str,
    command: Sequence[str],
    producer: str,
    producer_version: str,
    tag: SignalTag = SignalTag.PROJECT_CONFIGURED,
    coverage: str = "targeted",
    timeout_s: float = 300.0,
    log_dir: Path | None = None,
    readonly: Sequence[Path] = (),
) -> CheckRunner:
    """Create a deterministic shell-backed `CheckRunner` for build/tests/isolated bytecode checks.

    The command runs in the kernel sandbox with the workspace writable and `readonly` (e.g. the
    tool's installation directory) read-only.
    """
    cmd_str = " ".join(command)
    cfg_hash = sha256_text(f"{signal_kind}|{producer}|{producer_version}|{cmd_str}")

    def _run(workspace: Path, src_fp: str, dep_fp: str) -> SignalRecord:
        sid = f"sig:{signal_kind}:{src_fp[:10]}:{int(time.time() * 1000)}"
        raw_log: str | None = None
        res = run_untrusted(
            list(command), cwd=Path(workspace), writable=[Path(workspace)], readonly=list(readonly),
            env=tool_env(), timeout_s=timeout_s, merge_stderr=False,
        )
        output = res.output + "\n" + res.stderr
        if res.timed_out:
            # Timeouts are inconclusive, never failed (§6.4)
            status = SignalStatus.INCONCLUSIVE
            summary = f"timeout after {timeout_s}s"
        else:
            status = SignalStatus.PASSED if res.exit_code == 0 else SignalStatus.FAILED
            summary = f"exit_code={res.exit_code}"

        if log_dir is not None:
            log_dir.mkdir(parents=True, exist_ok=True)
            lp = log_dir / f"{sid.replace(':', '_')}.log"
            lp.write_text(output, encoding="utf-8")
            raw_log = str(lp)

        return SignalRecord(
            signal_id=sid,
            run_id="assessment",
            signal_kind=signal_kind,
            producer=producer,
            producer_version=producer_version,
            command=cmd_str,
            config_hash=cfg_hash,
            source_fingerprint=src_fp,
            dependency_fingerprint=dep_fp,
            coverage=coverage,
            status=status,
            tag=tag,
            evidence_class=EvidenceClass.T0,
            raw_log_path=raw_log,
            summary=summary,
            recorded_at=time.time(),
        )

    return _run


DEFAULT_ASSESSMENT_TOML = Path(__file__).resolve().parents[1] / "policies" / "assessment_v2.toml"

_ERROR_PRONE_RE = re.compile(
    r"\[(?:WARNING|ERROR)\]\s+([^\s:]+\.java):\[(\d+),\d+\]\s+\[([A-Za-z0-9_]+)\]\s*(.+)"
)
# Real `jdeps -s <dir>` lines look like `classes -> java.base` or `classes -> not found`.
_JDEPS_SUMMARY_RE = re.compile(r"^\s*(\S+)\s+->\s+(\S.*?)\s*$")


def load_assessment_protocol_config(path: Path = DEFAULT_ASSESSMENT_TOML) -> dict[str, Any]:
    """Load the pinned protocol TOML so kernel assessment is driven by the versioned policy."""
    return tomllib.loads(Path(path).read_text(encoding="utf-8"))


def parse_error_prone_findings(output: str, *, workspace_root: Path | str | None = None) -> list[NormalizedFinding]:
    """Parse Maven + javac Error Prone diagnostics into line-shift-insensitive `NormalizedFinding`s.

    File paths are made relative to `workspace_root` when given; duplicate diagnostics (Maven
    prints compiler errors twice) are collapsed.
    """
    prefix = (str(workspace_root).rstrip("/") + "/") if workspace_root is not None else None
    findings: list[NormalizedFinding] = []
    seen: set[tuple[str, int, str, str]] = set()
    for line in output.splitlines():
        m = _ERROR_PRONE_RE.search(line)
        if not m:
            continue
        file_path, line_str, rule, msg = m.groups()
        if prefix and file_path.startswith(prefix):
            file_path = file_path[len(prefix):]
        key = (file_path, int(line_str), rule, msg.strip())
        if key in seen:
            continue
        seen.add(key)
        findings.append(
            NormalizedFinding(
                analyzer="error_prone",
                rule=rule,
                symbol=Path(file_path).stem,
                file_path=file_path,
                line=int(line_str),
                normalized_code=msg.strip()[:160],
                severity="error" if "[ERROR]" in line else "warning",
                message=msg.strip(),
            )
        )
    return findings


def parse_jdeps_findings(output: str) -> list[NormalizedFinding]:
    """Parse `jdeps -s` summary edges (`classes -> java.base`) into findings for differential tracking."""
    findings: list[NormalizedFinding] = []
    for line in output.splitlines():
        m = _JDEPS_SUMMARY_RE.match(line)
        if not m:
            continue
        src, dst = m.groups()
        if "not found" in dst:
            rule, severity = "missing_dependency", "warning"
        elif "JDK internal API" in dst:
            rule, severity = "jdk_internal_api", "warning"
        else:
            rule, severity = "module_dependency", "info"
        findings.append(
            NormalizedFinding(
                analyzer="jdeps",
                rule=rule,
                symbol=dst,
                file_path=src,
                line=0,
                normalized_code=f"{src} -> {dst}",
                severity=severity,
                message=f"{src} -> {dst}",
            )
        )
    return findings


def run_jdeps_summary(classes_dir: Path, java_home: Path, *, timeout_s: float = 120.0) -> tuple[SignalStatus, list[NormalizedFinding], str]:
    """Run `jdeps -s` on compiled classes (kernel sandbox; the classes read-only); returns (status, findings, command)."""
    jdeps_bin = Path(java_home) / "bin" / "jdeps"
    cmd = [str(jdeps_bin), "-s", str(classes_dir)]
    if not jdeps_bin.is_file() or not Path(classes_dir).is_dir():
        return SignalStatus.INCONCLUSIVE, [], " ".join(cmd)
    res = run_untrusted(
        cmd, cwd=Path(classes_dir), writable=[], readonly=[Path(classes_dir), Path(java_home)],
        env=tool_env(Path(java_home) / "bin", JAVA_HOME=str(java_home)), timeout_s=timeout_s, merge_stderr=False,
    )
    if res.timed_out:
        return SignalStatus.INCONCLUSIVE, [], " ".join(cmd)
    if res.exit_code != 0:
        return SignalStatus.FAILED, [], " ".join(cmd)
    return SignalStatus.PASSED, parse_jdeps_findings(res.output), " ".join(cmd)


def _finding_brief(f: Mapping[str, Any]) -> str:
    loc = f.get("file_path", "")
    if f.get("line"):
        loc = f"{loc}:{f['line']}"
    return f"[{f.get('rule', '')}] {loc} {str(f.get('message', ''))[:140]}".strip()


# ── Java/Maven assessment protocol v2 ─────────────────────────────────────────

def java_maven_settings(
    *,
    mvn_bin: Path,
    java_home: Path,
    m2_repo: Path,
    module: str | None,
    config: Mapping[str, Any] | None = None,
) -> MavenSettings:
    """Maven settings for harness runs, driven by the `[maven]` table of the protocol TOML."""
    mcfg = dict((config or {}).get("maven", {}))
    return MavenSettings(
        mvn_bin=Path(mvn_bin),
        java_home=Path(java_home),
        answer_free_repo=Path(m2_repo),
        module=module,
        flags=tuple(mcfg.get("flags", DEFAULT_MAVEN_FLAGS)),
        skip_flags=tuple(mcfg.get("skip_flags", DEFAULT_MAVEN_SKIP_FLAGS)),
        use_repo_tail=bool(mcfg.get("use_repo_tail", True)),
    )


def _classes_dir(workspace: Path, module: str | None) -> Path:
    return (Path(workspace) / module / "target" / "classes") if module else (Path(workspace) / "target" / "classes")


@dataclass(frozen=True)
class JavaBaseline:
    """T0 facts for the pristine task workspace, computed once per task and cached on disk."""

    protocol_version: str
    config_hash: str
    source_fingerprint: str
    module: str | None
    compile_status: str
    error_prone_findings: tuple[dict[str, Any], ...]
    jdeps_findings: tuple[dict[str, Any], ...]
    tests_status: str
    tests_run: int
    test_ids: tuple[str, ...]
    failing_tests: tuple[str, ...]
    wall_seconds: float
    created_at: float
    test_executions: int = 0
    test_suites: Mapping[str, str] = field(default_factory=dict)

    @property
    def usable(self) -> bool:
        return self.compile_status == SignalStatus.PASSED.value and self.tests_status == SignalStatus.PASSED.value

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["error_prone_findings"] = list(self.error_prone_findings)
        out["jdeps_findings"] = list(self.jdeps_findings)
        out["test_ids"] = list(self.test_ids)
        out["failing_tests"] = list(self.failing_tests)
        out["test_suites"] = dict(self.test_suites)
        return out

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "JavaBaseline":
        return cls(
            protocol_version=str(raw["protocol_version"]),
            config_hash=str(raw["config_hash"]),
            source_fingerprint=str(raw["source_fingerprint"]),
            module=raw.get("module"),
            compile_status=str(raw["compile_status"]),
            error_prone_findings=tuple(dict(f) for f in raw.get("error_prone_findings", ())),
            jdeps_findings=tuple(dict(f) for f in raw.get("jdeps_findings", ())),
            tests_status=str(raw["tests_status"]),
            tests_run=int(raw.get("tests_run", 0)),
            test_ids=tuple(raw.get("test_ids", ())),
            failing_tests=tuple(raw.get("failing_tests", ())),
            wall_seconds=float(raw.get("wall_seconds", 0.0)),
            created_at=float(raw.get("created_at", 0.0)),
            test_executions=int(raw.get("test_executions", 0)),
            test_suites=dict(raw.get("test_suites", {})),
        )


def baseline_cache_path(cache_dir: Path, *, source_fingerprint: str, protocol_version: str, config_hash: str) -> Path:
    key = sha256_text(f"{source_fingerprint}|{protocol_version}|{config_hash}")[:16]
    return Path(cache_dir) / f"baseline_t0_{key}.json"


def compute_java_baseline(
    pristine_workspace: Path,
    settings: MavenSettings,
    *,
    cache_dir: Path,
    config: Mapping[str, Any] | None = None,
    log_dir: Path | None = None,
    work_root: Path | None = None,
    force: bool = False,
) -> JavaBaseline:
    """Compute (or load from `cache_dir`) the pristine-workspace T0 baseline.

    On a temporary copy: `test-compile` (Error Prone findings), the full module test suite
    (failing test ids from Surefire XML), and `jdeps -s`. Timed-out baselines are not cached.
    """
    cfg = dict(config or load_assessment_protocol_config())
    version = str(cfg.get("protocol_version", FixedAssessmentProtocol.VERSION))
    cfg_hash = sha256_text(canonical_json(cfg) + settings.config_hash())
    src_fp = workspace_source_fingerprint(pristine_workspace)
    path = baseline_cache_path(cache_dir, source_fingerprint=src_fp, protocol_version=version, config_hash=cfg_hash)
    if path.is_file() and not force:
        try:
            return JavaBaseline.from_dict(json.loads(path.read_text(encoding="utf-8")))
        except (ValueError, KeyError):
            pass

    build_timeout = float(cfg.get("build", {}).get("timeout_s", 600))
    tests_timeout = float(cfg.get("regression_tests", {}).get("timeout_s", 900))
    jdeps_timeout = float(cfg.get("analyzers", {}).get("bytecode_jdeps", {}).get("timeout_s", 120))
    t0 = time.monotonic()
    tmp = Path(tempfile.mkdtemp(prefix="evoh-t0-base-", dir=str(work_root) if work_root else None))
    try:
        ws = copy_workspace(pristine_workspace, tmp / "ws")
        m2 = tmp / "m2"
        comp = run_maven(
            ws, settings, ["test-compile"], local_repo=m2, timeout_s=build_timeout,
            log_path=(Path(log_dir) / "baseline_test_compile.log") if log_dir else None,
        )
        comp_status = (
            SignalStatus.INCONCLUSIVE if comp.timed_out
            else SignalStatus.PASSED if comp.exit_code == 0 else SignalStatus.FAILED
        )
        ep = parse_error_prone_findings(comp.output, workspace_root=ws)
        jdeps: list[NormalizedFinding] = []
        tests_status = SignalStatus.NOT_RUN
        report = SurefireReport()
        if comp_status == SignalStatus.PASSED:
            _, jdeps, _ = run_jdeps_summary(_classes_dir(ws, settings.module), settings.java_home, timeout_s=jdeps_timeout)
            tr = run_maven(
                ws, settings, ["test"], local_repo=m2, timeout_s=tests_timeout,
                log_path=(Path(log_dir) / "baseline_tests.log") if log_dir else None,
            )
            tests_status = (
                SignalStatus.INCONCLUSIVE if tr.timed_out
                else SignalStatus.PASSED if (tr.exit_code == 0 and tr.report.tests_run > 0) else SignalStatus.FAILED
            )
            report = tr.report
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    baseline = JavaBaseline(
        protocol_version=version,
        config_hash=cfg_hash,
        source_fingerprint=src_fp,
        module=settings.module,
        compile_status=comp_status.value,
        error_prone_findings=tuple(f.to_dict() for f in ep),
        jdeps_findings=tuple(f.to_dict() for f in jdeps),
        tests_status=tests_status.value,
        tests_run=report.tests_run,
        test_ids=tuple(sorted(report.test_ids)),
        failing_tests=tuple(sorted(report.failing)),
        wall_seconds=round(time.monotonic() - t0, 3),
        created_at=time.time(),
        test_executions=report.executions,
        test_suites=dict(report.suites),
    )
    if SignalStatus.INCONCLUSIVE.value not in (baseline.compile_status, baseline.tests_status):
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = path.with_suffix(f".tmp{os.getpid()}")
        tmp_path.write_text(json.dumps(baseline.to_dict(), indent=1) + "\n", encoding="utf-8")
        os.replace(tmp_path, path)
    return baseline


def changed_test_classes(changed: Sequence[str], candidate_files: Mapping[str, str]) -> tuple[str, ...]:
    """Classes of test sources under `src/test/java` that the candidate added or modified."""
    return tuple(
        sorted(
            {
                test_file_to_class_name(p)
                for p in changed
                if p in candidate_files and "src/test/java/" in f"/{p}" and p.endswith(".java")
            }
        )
    )


def render_t0_checks_md(
    *,
    protocol_version: str,
    mandatory_passed: bool | None,
    statuses: Mapping[str, str],
    summaries: Mapping[str, str],
    regressions: Sequence[str],
    flaky: Sequence[str],
    baseline_tests_run: int,
    baseline_failing: int,
    baseline_executions: int = 0,
    candidate_test_classes: Sequence[str],
    new_error_prone: Sequence[str],
    new_jdeps: Sequence[str],
    forbidden_flags: Sequence[str],
    max_items: int = 10,
) -> str:
    """Short markdown T0 evidence for improver/selector consumption (contains no hidden-test data)."""
    gate = {True: "passed", False: "failed", None: "inconclusive"}[mandatory_passed]

    def _items(values: Sequence[str]) -> list[str]:
        lines = [f"  - `{v}`" for v in list(values)[:max_items]]
        if len(values) > max_items:
            lines.append(f"  - ... and {len(values) - max_items} more")
        return lines

    reg_status = statuses.get("regression_tests", "not_run")
    lines = [
        f"### T0 checks ({protocol_version})",
        f"- Mandatory gate: **{gate}** (compile + existing-test regressions + no forbidden edits)",
        f"- Compile (`test-compile`, project Error Prone config): {statuses.get('compile_error_prone', 'not_run')}",
    ]
    if reg_status in ("passed", "failed"):
        runs = f", {baseline_executions} executions" if baseline_executions > baseline_tests_run else ""
        lines.append(
            f"- Regression tests (original module suite: {baseline_tests_run} distinct tests{runs}; "
            f"{baseline_failing} pre-existing failure(s) ignored): {reg_status}"
            + (f", {len(regressions)} regression(s)" if regressions else ", no regressions")
        )
        lines.extend(_items(regressions))
        if flaky:
            lines.append(f"  - flaky (failed once, passed on re-run): {len(flaky)}")
    else:
        lines.append(f"- Regression tests: {reg_status} ({summaries.get('regression_tests', '')})")
    cand = statuses.get("candidate_tests", "not_run")
    if candidate_test_classes:
        lines.append(f"- Candidate-added/modified tests ({len(candidate_test_classes)} class(es)): {cand}")
        if cand != "passed" and summaries.get("candidate_tests"):
            lines.append(f"  - {summaries['candidate_tests']}")
    else:
        lines.append("- Candidate-added/modified tests: not_run (no test files added or modified)")
    if new_error_prone:
        lines.append(f"- New Error Prone findings vs baseline: {len(new_error_prone)}")
        lines.extend(_items(new_error_prone))
    else:
        lines.append("- New Error Prone findings vs baseline: none")
    if new_jdeps:
        lines.append(f"- New jdeps module dependencies: {', '.join(new_jdeps[:max_items])}")
    if forbidden_flags:
        lines.append(f"- Forbidden edits: {len(forbidden_flags)}")
        lines.extend(_items(forbidden_flags))
    else:
        lines.append("- Forbidden edits: none")
    return "\n".join(lines) + "\n"


class JavaAssessmentProtocol(FixedAssessmentProtocol):
    """Fixed T0 protocol v2 for Java/Maven candidates (§6.3).

    Mandatory: `compile_error_prone` and `regression_tests` on a regression copy (candidate with
    `src/test/` reset to pristine) plus forbidden-edit checks. Advisory: `candidate_tests` (tests
    the candidate added/modified, run as-is), `error_prone_differential`, `bytecode_jdeps`.
    Every Maven run happens in a temporary copy; the candidate workspace is never built in place.
    """

    def __init__(
        self,
        *,
        settings: MavenSettings,
        pristine_workspace: Path,
        baseline: JavaBaseline,
        config: Mapping[str, Any] | None = None,
        log_dir: Path | None = None,
        run_id: str = "assessment",
        work_root: Path | None = None,
    ) -> None:
        super().__init__(mandatory_runners={}, advisory_runners={})
        self.config = dict(config or load_assessment_protocol_config())
        self.VERSION = str(self.config.get("protocol_version", FixedAssessmentProtocol.VERSION))
        self.settings = settings
        self.pristine_workspace = Path(pristine_workspace)
        self.baseline = baseline
        self.log_dir = Path(log_dir) if log_dir is not None else None
        self.default_run_id = run_id
        self.work_root = Path(work_root) if work_root is not None else None

    def _log(self, name: str) -> Path | None:
        return (self.log_dir / f"{name}.log") if self.log_dir is not None else None

    def _signal(
        self,
        *,
        run_id: str,
        kind: str,
        producer: str,
        command: str,
        src_fp: str,
        dep_fp: str,
        coverage: str,
        status: SignalStatus,
        summary: str,
        tag: SignalTag = SignalTag.PROJECT_CONFIGURED,
        findings: Sequence[Mapping[str, Any]] = (),
        raw_log: Path | None = None,
    ) -> SignalRecord:
        return SignalRecord(
            signal_id=f"sig:{run_id}:{kind}:{src_fp[:10]}",
            run_id=run_id,
            signal_kind=kind,
            producer=producer,
            producer_version=self.VERSION,
            command=command,
            config_hash=sha256_text(f"{self.VERSION}|{kind}|{self.settings.config_hash()}"),
            source_fingerprint=src_fp,
            dependency_fingerprint=dep_fp,
            coverage=coverage,
            status=status,
            tag=tag,
            evidence_class=EvidenceClass.T0,
            raw_log_path=str(raw_log) if raw_log is not None else None,
            findings=tuple(dict(f) for f in findings),
            summary=summary,
            recorded_at=time.time(),
        )

    def assess(
        self,
        workspace: Path,
        *,
        run_id: str | None = None,
        baseline_files: Mapping[str, str] | None = None,
        candidate_files: Mapping[str, str] | None = None,
        allowed_paths: Sequence[str] | None = None,
    ) -> AssessmentOutcome:
        rid = run_id or self.default_run_id
        workspace = Path(workspace).resolve()
        cfg = self.config
        build_timeout = float(cfg.get("build", {}).get("timeout_s", 600))
        reg_cfg = cfg.get("regression_tests", {})
        tests_timeout = float(reg_cfg.get("timeout_s", 900))
        rerun_timeout = float(reg_cfg.get("rerun_timeout_s", 600))
        max_rerun_classes = int(reg_cfg.get("max_rerun_classes", 50))
        cand_timeout = float(cfg.get("candidate_tests", {}).get("timeout_s", 600))
        jdeps_cfg = cfg.get("analyzers", {}).get("bytecode_jdeps", {})
        module_cov = self.settings.module or "repo"
        bl = self.baseline

        src_fp = workspace_source_fingerprint(workspace)
        dep_fp = dependency_fingerprint(workspace)
        base_files = baseline_files if baseline_files is not None else snapshot_text_files(self.pristine_workspace)
        cand_files = candidate_files if candidate_files is not None else snapshot_text_files(workspace)
        changed = changed_paths(base_files, cand_files)
        forbidden = detect_forbidden_edits(base_files, cand_files, allowed_paths=allowed_paths)
        cand_classes = changed_test_classes(changed, cand_files)
        timings: dict[str, float] = {}
        regressions: tuple[str, ...] = ()
        flaky: tuple[str, ...] = ()
        new_ep: list[str] = []
        new_jdeps: list[str] = []

        tmp = Path(tempfile.mkdtemp(prefix="evoh-t0-", dir=str(self.work_root) if self.work_root else None))
        try:
            m2 = tmp / "m2"
            reg_ws = copy_workspace(workspace, tmp / "regression")
            reset_test_sources(reg_ws, self.pristine_workspace)

            # 1. Mandatory: test-compile (project Error Prone config) on the regression copy
            comp = run_maven(reg_ws, self.settings, ["test-compile"], local_repo=m2,
                             timeout_s=build_timeout, log_path=self._log("t0_compile"))
            timings["compile"] = comp.wall_seconds
            comp_status = (
                SignalStatus.INCONCLUSIVE if comp.timed_out
                else SignalStatus.PASSED if comp.exit_code == 0 else SignalStatus.FAILED
            )
            ep_findings = parse_error_prone_findings(comp.output, workspace_root=reg_ws)
            comp_summary = (
                f"timeout after {build_timeout}s" if comp.timed_out
                else f"exit={comp.exit_code} error_prone_findings={len(ep_findings)}"
            )
            compile_sig = self._signal(
                run_id=rid, kind="compile_error_prone", producer="maven-javac-errorprone",
                command=comp.command_str, src_fp=src_fp, dep_fp=dep_fp, coverage=module_cov,
                status=comp_status, summary=comp_summary,
                findings=[f.to_dict() for f in ep_findings], raw_log=comp.log_path,
            )

            # 2. Mandatory: full module suite vs. baseline failing set (+ one re-run for flakes)
            reg_cmd = " ".join(self.settings.command(["test"], local_repo=m2))
            reg_log: Path | None = None
            if not bl.usable:
                reg_status, reg_summary = SignalStatus.INCONCLUSIVE, (
                    f"baseline unusable (compile={bl.compile_status}, tests={bl.tests_status})"
                )
            elif comp_status != SignalStatus.PASSED:
                reg_status, reg_summary = SignalStatus.NOT_RUN, f"skipped: test-compile {comp_status.value}"
            else:
                tr = run_maven(reg_ws, self.settings, ["test"], local_repo=m2,
                               timeout_s=tests_timeout, log_path=self._log("t0_regression_tests"))
                timings["regression_tests"] = tr.wall_seconds
                reg_log = tr.log_path
                if tr.timed_out:
                    reg_status, reg_summary = SignalStatus.INCONCLUSIVE, f"timeout after {tests_timeout}s"
                elif tr.exit_code != 0 or tr.report.tests_run == 0:
                    reg_status = SignalStatus.FAILED
                    reg_summary = f"build failure during test phase (exit={tr.exit_code}, tests_run={tr.report.tests_run})"
                else:
                    new_fail, missing = regression_suspects(bl.failing_tests, bl.test_ids, tr.report)
                    suspects = sorted(set(new_fail) | set(missing))
                    rerun_report: SurefireReport | None = None
                    rerun_to = False
                    suites = {**dict(bl.test_suites), **dict(tr.report.suites)}
                    rerun_classes = sorted({outer_class_of_test_id(suites.get(t, t)) for t in suspects})
                    if suspects and len(rerun_classes) <= max_rerun_classes:
                        rr = run_maven(reg_ws, self.settings, ["test"], local_repo=m2,
                                       test_classes=rerun_classes, timeout_s=rerun_timeout,
                                       log_path=self._log("t0_regression_rerun"))
                        timings["regression_rerun"] = rr.wall_seconds
                        rerun_to = rr.timed_out
                        rerun_report = rr.report
                    verdict = classify_regressions(
                        baseline_failing=bl.failing_tests,
                        baseline_test_ids=bl.test_ids,
                        candidate=tr.report,
                        rerun=rerun_report,
                        rerun_timed_out=rerun_to,
                    )
                    reg_status = verdict.status
                    regressions, flaky = verdict.regressions, verdict.flaky
                    reg_summary = (
                        f"tests_run={tr.report.tests_run} failing={len(tr.report.failing)} "
                        f"baseline_failing={len(bl.failing_tests)} regressions={len(regressions)} "
                        f"flaky={len(flaky)} missing={len(verdict.missing)}"
                    )
                    if regressions:
                        reg_summary += " :: " + ", ".join(regressions[:10])
            regression_sig = self._signal(
                run_id=rid, kind="regression_tests", producer="maven-surefire",
                command=reg_cmd, src_fp=src_fp, dep_fp=dep_fp, coverage=f"{module_cov}:full-suite:pristine-tests",
                status=reg_status, summary=reg_summary,
                findings=[{"regression": t} for t in regressions], raw_log=reg_log,
            )

            # 3. Advisory: candidate-added/modified tests, run on the candidate copy as-is
            if not cand_classes:
                cand_sig = self._signal(
                    run_id=rid, kind="candidate_tests", producer="maven-surefire",
                    command="", src_fp=src_fp, dep_fp=dep_fp, coverage="none",
                    status=SignalStatus.NOT_RUN, summary="no test files added or modified",
                    tag=SignalTag.HARNESS_ADDED,
                )
            else:
                cand_ws = copy_workspace(workspace, tmp / "candidate")
                ct = run_maven(cand_ws, self.settings, ["test"], local_repo=m2, test_classes=cand_classes,
                               timeout_s=cand_timeout, log_path=self._log("t0_candidate_tests"))
                timings["candidate_tests"] = ct.wall_seconds
                ran = ct.report.restricted_to(cand_classes)
                if ct.timed_out:
                    c_status, c_summary = SignalStatus.INCONCLUSIVE, f"timeout after {cand_timeout}s"
                elif ct.exit_code != 0:
                    c_status, c_summary = SignalStatus.FAILED, f"build/compile failure (exit={ct.exit_code})"
                elif ran.tests_run == 0:
                    c_status, c_summary = SignalStatus.NOT_RUN, "no tests executed in the added/modified test files"
                elif ran.failing:
                    c_status = SignalStatus.FAILED
                    c_summary = f"tests_run={ran.tests_run} failing={len(ran.failing)} :: " + ", ".join(sorted(ran.failing)[:10])
                else:
                    c_status, c_summary = SignalStatus.PASSED, f"tests_run={ran.tests_run} failing=0"
                cand_sig = self._signal(
                    run_id=rid, kind="candidate_tests", producer="maven-surefire",
                    command=ct.command_str, src_fp=src_fp, dep_fp=dep_fp, coverage=",".join(cand_classes),
                    status=c_status, summary=c_summary, tag=SignalTag.HARNESS_ADDED, raw_log=ct.log_path,
                )

            # 4. Advisory: Error Prone differential vs. baseline
            if comp_status == SignalStatus.INCONCLUSIVE or bl.compile_status != SignalStatus.PASSED.value:
                ep_status, ep_summary, ep_new = SignalStatus.INCONCLUSIVE, "compile or baseline inconclusive", []
            else:
                diff = diff_findings(
                    [NormalizedFinding(**f) for f in bl.error_prone_findings], ep_findings
                )
                ep_new = [f.to_dict() for f in diff.new_findings]
                new_ep = [_finding_brief(f) for f in ep_new]
                ep_status = SignalStatus.FAILED if ep_new else SignalStatus.PASSED
                ep_summary = (
                    f"new={len(diff.new_findings)} resolved={len(diff.resolved_findings)} "
                    f"moved={len(diff.moved_findings)} unchanged={len(diff.unchanged_findings)}"
                )
            ep_sig = self._signal(
                run_id=rid, kind="error_prone_differential", producer="error-prone-differential",
                command=comp.command_str, src_fp=src_fp, dep_fp=dep_fp, coverage=module_cov,
                status=ep_status, summary=ep_summary, findings=ep_new,
            )

            # 5. Advisory: jdeps module-dependency differential vs. baseline
            signals_out = [compile_sig, regression_sig, cand_sig, ep_sig]
            if jdeps_cfg.get("enabled", True):
                if comp_status != SignalStatus.PASSED:
                    j_status, j_find, j_cmd = SignalStatus.NOT_RUN, [], "jdeps -s <classes>"
                    j_summary = "skipped: test-compile did not pass"
                else:
                    j_status, j_find, j_cmd = run_jdeps_summary(
                        _classes_dir(reg_ws, self.settings.module), self.settings.java_home,
                        timeout_s=float(jdeps_cfg.get("timeout_s", 120)),
                    )
                    j_summary = f"edges={len(j_find)}"
                j_new: list[dict[str, Any]] = []
                if j_status == SignalStatus.PASSED:
                    jd = diff_findings([NormalizedFinding(**f) for f in bl.jdeps_findings], j_find)
                    j_new = [f.to_dict() for f in jd.new_findings]
                    new_jdeps = [str(f["symbol"]) for f in j_new]
                    j_status = SignalStatus.FAILED if j_new else SignalStatus.PASSED
                    j_summary = f"edges={len(j_find)} new={len(jd.new_findings)} resolved={len(jd.resolved_findings)}"
                signals_out.append(
                    self._signal(
                        run_id=rid, kind="bytecode_jdeps", producer="jdeps", command=j_cmd,
                        src_fp=src_fp, dep_fp=dep_fp, coverage=module_cov, status=j_status,
                        summary=j_summary, tag=SignalTag.HARNESS_ADDED, findings=j_new,
                    )
                )
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

        gate = mandatory_gate([compile_sig.status, regression_sig.status], forbidden=bool(forbidden))
        statuses = {s.signal_kind: s.status.value for s in signals_out}
        summaries = {s.signal_kind: s.summary for s in signals_out}
        checks_md = render_t0_checks_md(
            protocol_version=self.VERSION,
            mandatory_passed=gate,
            statuses=statuses,
            summaries=summaries,
            regressions=regressions,
            flaky=flaky,
            baseline_tests_run=bl.tests_run,
            baseline_failing=len(bl.failing_tests),
            baseline_executions=bl.test_executions,
            candidate_test_classes=cand_classes,
            new_error_prone=new_ep,
            new_jdeps=new_jdeps,
            forbidden_flags=forbidden,
        )
        return AssessmentOutcome(
            protocol_version=self.VERSION,
            run_id=rid,
            source_fingerprint=src_fp,
            dependency_fingerprint=dep_fp,
            mandatory_passed=gate,
            signals=tuple(signals_out),
            forbidden_edit_flags=tuple(forbidden),
            summary={
                "mandatory_count": 3,
                "advisory_count": len(signals_out) - 2,
                "statuses": statuses,
                "forbidden_edit_count": len(forbidden),
                "regressions": list(regressions),
                "flaky": list(flaky),
                "candidate_test_classes": list(cand_classes),
                "new_error_prone": new_ep,
                "new_jdeps": new_jdeps,
                "baseline": {
                    "source_fingerprint": bl.source_fingerprint,
                    "tests_run": bl.tests_run,
                    "failing": len(bl.failing_tests),
                    "usable": bl.usable,
                },
                "wall_seconds": timings,
                "sandbox_mode": comp.sandbox_mode,
            },
            regressions=tuple(regressions),
            candidate_tests_status=cand_sig.status.value,
            changed_files=tuple(changed),
            checks_md=checks_md,
        )


def build_java_assessment_protocol(
    *,
    mvn_bin: Path,
    java_home: Path,
    m2_repo: Path,
    pristine_workspace: Path,
    baseline: JavaBaseline,
    module: str | None = None,
    config_path: Path = DEFAULT_ASSESSMENT_TOML,
    log_dir: Path | None = None,
    run_id: str = "assessment",
    work_root: Path | None = None,
) -> JavaAssessmentProtocol:
    """Build the offline JDK 21 Maven T0 protocol v2 (compile + baseline-relative regressions + advisory)."""
    cfg = load_assessment_protocol_config(config_path)
    settings = java_maven_settings(mvn_bin=mvn_bin, java_home=java_home, m2_repo=m2_repo, module=module, config=cfg)
    return JavaAssessmentProtocol(
        settings=settings,
        pristine_workspace=pristine_workspace,
        baseline=baseline,
        config=cfg,
        log_dir=log_dir,
        run_id=run_id,
        work_root=work_root,
    )

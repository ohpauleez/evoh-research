"""Measured DEV session-to-task extraction, run only by the scheduler's ``recommend`` job.

This module never drafts, confirms, starts a model, changes Git state, or writes
into a repository. It exports private, content-screened copies and runs only the
command task sandbox. Missing provenance, missing tools, timeouts, zero tests and
unavailable isolation are UNKNOWN, not a measured lack of headroom. The final
state is the tree of the passing check (its Belief source fingerprint); a live
tree that changed since then is refused, not validated.

The returned ``hidden`` directory MUST be passed to dispatch separately from
``start_workspace``. It contains the session's changed tests and a count-checking
acceptance runner. It must never enter the solver snapshot or the public brief.
"""
from __future__ import annotations

from dataclasses import dataclass
import difflib
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import subprocess
import tarfile
import time
from typing import Any, Callable, Mapping, Sequence
import uuid

from .daily_safety import redact_record

MAX_FILES = 5000
MAX_FILE_BYTES = 1 << 20
MAX_TOTAL_BYTES = 32 << 20
MAX_TEST_FILES = 32
RUNNER_NAME = "_evoh_session_accept.py"
SCHEMA = "evoh.session_task_validation/v1"
EXTRACTOR_VERSION = 2
NEAR_DUPLICATE_RATIO = 0.9
_SKIP = frozenset({".git", ".evoh", ".opencode", ".venv", "venv", "node_modules", "__pycache__",
                   ".pytest_cache", ".mypy_cache", "target", "dist", "build", "vendor"})
_MARKER = "EVOH_SESSION_RESULT="
_CHECK_KINDS = frozenset({"test", "tests", "acceptance"})


class ExtractionRefused(ValueError):
    """The message is a fixed machine-readable reason, never source content."""


@dataclass(frozen=True)
class Blob:
    content: bytes
    executable: bool = False


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _tree_digest(tree: Mapping[str, Blob]) -> str:
    return _digest([(name, hashlib.sha256(blob.content).hexdigest(), blob.executable) for name, blob in sorted(tree.items())])


def _snapshot_record(tree: Mapping[str, Blob]) -> dict[str, Any]:
    """The dispatch working-snapshot v2 algorithm, including executable mode."""
    digest = hashlib.sha256()
    for name, blob in sorted(tree.items()):
        digest.update(name.encode() + b"\0" + blob.content + b"\0")
        digest.update(b":x" if blob.executable else b":-")
    return {"schema": "evoh.working_snapshot/v2", "sha256": digest.hexdigest(), "files": len(tree),
            "bytes": sum(len(b.content) for b in tree.values()), "skipped_sensitive_or_symlink": []}


def _safe_content(value: Mapping[str, Any]) -> dict[str, Any]:
    clean = redact_record(value)
    if clean.get("redaction_drop"):
        raise ExtractionRefused("redaction_unavailable")
    return clean


def _unchanged(value: str, *, key: str = "text") -> None:
    if _safe_content({key: value}) != {key: value}:
        raise ExtractionRefused("source_needs_redaction")


def _path(raw: str) -> str:
    from .redaction import sensitive_path_reason

    rel = PurePosixPath(raw)
    if (not raw or len(raw.encode()) > 1024 or "\0" in raw or "\\" in raw or rel.is_absolute() or ".." in rel.parts
            or raw != rel.as_posix() or sensitive_path_reason(raw)):
        raise ExtractionRefused("unsafe_source_path")
    _unchanged(raw, key="path")
    return rel.as_posix()


def _blob(raw: bytes, *, executable: bool = False) -> Blob:
    if len(raw) > MAX_FILE_BYTES:
        raise ExtractionRefused("source_file_too_large")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ExtractionRefused("binary_source_needs_review") from None
    _unchanged(text)
    return Blob(raw, executable)


def _bounds(tree: Mapping[str, Blob]) -> None:
    if len(tree) > MAX_FILES or sum(len(b.content) for b in tree.values()) > MAX_TOTAL_BYTES:
        raise ExtractionRefused("source_snapshot_too_large")


def _git(repo: Path, *args: str) -> bytes:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0", GIT_NO_REPLACE_OBJECTS="1")
    result = subprocess.run(["git", "-C", str(repo), "-c", "core.fsmonitor=false", *args],
                            capture_output=True, timeout=30, check=False, env=env)
    if result.returncode:
        raise ExtractionRefused("git_provenance_unavailable")
    return result.stdout


def _commit(repo: Path, raw: Any) -> str:
    if not isinstance(raw, str) or not re.fullmatch(r"[0-9a-fA-F]{7,64}", raw):
        raise ExtractionRefused("start_commit_unavailable")
    return _git(repo, "rev-parse", "--verify", raw + "^{commit}").decode().strip()


def _at_commit(repo: Path, commit: str) -> dict[str, Blob]:
    # Bound archive size before asking Git to materialize any blob bytes.
    sizes = _git(repo, "ls-tree", "-rlz", commit)
    total = count = 0
    selected = []
    for row in sizes.split(b"\0"):
        if not row:
            continue
        meta, name = row.split(b"\t", 1)
        parts = meta.split()
        if parts[1] == b"commit":
            raise ExtractionRefused("submodule_snapshot_needs_review")
        rel = name.decode("utf-8")
        if any(p in _SKIP for p in PurePosixPath(rel).parts):
            continue
        _path(rel)
        if parts[0] == b"120000":
            raise ExtractionRefused("symlink_source_needs_review")
        size = int(parts[3])
        if size > MAX_FILE_BYTES:
            raise ExtractionRefused("source_file_too_large")
        total, count = total + size, count + 1
        selected.append(rel)
    if total > MAX_TOTAL_BYTES or count > MAX_FILES:
        raise ExtractionRefused("source_snapshot_too_large")
    if not selected:
        return {}
    if sum(len(name.encode()) + 1 for name in selected) > 128_000:
        raise ExtractionRefused("source_paths_too_large")
    # Do not read skipped blobs into memory merely to discard them afterward.
    raw = _git(repo, "archive", "--format=tar", commit, "--", *selected)
    if len(raw) > MAX_TOTAL_BYTES + MAX_FILES * 2048:
        raise ExtractionRefused("source_snapshot_too_large")
    tree = {}
    with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
        for member in archive:
            if any(p in _SKIP for p in PurePosixPath(member.name).parts):
                continue
            if member.isdir():
                continue
            name = _path(member.name)
            if not member.isfile():
                raise ExtractionRefused("nonregular_source_needs_review")
            stream = archive.extractfile(member)
            if stream is None:
                raise ExtractionRefused("source_snapshot_incomplete")
            tree[name] = _blob(stream.read(MAX_FILE_BYTES + 1), executable=bool(member.mode & 0o111))
    _bounds(tree)
    return tree


def _working_tree(repo: Path, edited: set[str]) -> dict[str, Blob]:
    tracked = {p.decode("utf-8") for p in _git(repo, "ls-files", "--cached", "-z").split(b"\0") if p}
    untracked = {p.decode("utf-8") for p in _git(repo, "ls-files", "--others", "--exclude-standard", "-z").split(b"\0") if p}
    tree = {}
    # Unrelated untracked files never silently enter a session-derived task.
    for name in sorted(tracked | (untracked & edited)):
        if any(p in _SKIP for p in PurePosixPath(name).parts):
            continue
        _path(name)
        path = repo / name
        if path.is_symlink() or any(p.is_symlink() for p in path.parents if p != repo and p.is_relative_to(repo)):
            raise ExtractionRefused("symlink_source_needs_review")
        if not path.exists():
            continue  # a tracked deletion is part of the measured final state
        if not path.is_file() or not path.resolve().is_relative_to(repo):
            raise ExtractionRefused("nonregular_source_needs_review")
        if path.stat().st_size > MAX_FILE_BYTES:
            raise ExtractionRefused("source_file_too_large")
        tree[name] = _blob(path.read_bytes(), executable=bool(path.stat().st_mode & 0o111))
        _bounds(tree)
    return tree


def _edited_paths(repo: Path, events: Sequence[Mapping[str, Any]]) -> set[str]:
    names = set()
    for event in events:
        if str(event.get("tool", "")).lower() not in ("edit", "write", "apply_patch", "patch", "multiedit"):
            continue
        inp = event.get("input") or {}
        raw_names = [inp.get(k) for k in ("filePath", "path", "file_path") if inp.get(k)]
        for change in inp.get("edits") or []:
            if isinstance(change, Mapping):
                raw_names.extend(change[k] for k in ("filePath", "path") if change.get(k))
        patch = str(inp.get("patchText") or inp.get("patch") or "")
        raw_names.extend(re.findall(r"^\*\*\* (?:Add|Update|Delete) File: (.+)$", patch, flags=re.M))
        for raw in raw_names:
            candidate = Path(str(raw))
            if candidate.is_absolute():
                if not candidate.is_relative_to(repo):
                    raise ExtractionRefused("session_edit_outside_repository")
                raw = candidate.relative_to(repo).as_posix()
            names.add(_path(str(raw)))
    return names


def _test_file(name: str) -> bool:
    p = PurePosixPath(name)
    if p.suffix == ".py":
        return p.name.startswith("test_") or p.name.endswith("_test.py")
    return bool(re.search(r"(?:\.test|\.spec)\.[cm]?[jt]sx?$|_test\.go$|(?:Test|Tests)\.java$", name))


def _test_support(name: str) -> bool:
    p = PurePosixPath(name)
    return any(s in ("test", "tests", "__tests__", "testdata") for s in p.parts[:-1]) or p.name == "conftest.py"


def _runner_mode(command: str, tests: Sequence[str]) -> str:
    try:
        argv = shlex.split(command)
    except ValueError:
        raise ExtractionRefused("unsupported_session_test_command") from None
    if not argv or any(t in ("&&", "||", ";", "|", "&") for t in argv):
        raise ExtractionRefused("unsupported_session_test_command")
    base = Path(argv[0]).name
    if all(PurePosixPath(p).suffix == ".py" for p in tests):
        if base == "pytest" or "pytest" in argv[1:4]:
            return "pytest"
        if re.fullmatch(r"python(?:3(?:\.\d+)?)?", base) and "unittest" in argv[1:3]:
            return "unittest"
    if all(p.endswith("_test.go") for p in tests) and base == "go" and len(argv) > 1 and argv[1] == "test":
        return "go"
    if all(re.search(r"\.[cm]?js$", p) for p in tests) and base == "node" and "--test" in argv:
        return "node"
    raise ExtractionRefused("unsupported_session_test_command")


# The fixed runner emits its own final count record AFTER tests execute. Exit 0
# with zero tests, missing pytest, collection-only failures and all-skipped suites
# are not passing evidence. No captured shell string is interpolated/executed.
_ACCEPT_RUNNER = '''import importlib.util, io, json, os, pathlib, re, subprocess, sys, unittest
CONFIG = __CONFIG__
sys.path.insert(0, os.getcwd())
total = bad = skipped = 0
available = True
try:
    if CONFIG["mode"] == "unittest":
        suite = unittest.TestSuite()
        loader = unittest.TestLoader()
        for i, path in enumerate(CONFIG["tests"]):
            spec = importlib.util.spec_from_file_location("evoh_session_test_" + str(i), path)
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module
            spec.loader.exec_module(module)
            suite.addTests(loader.loadTestsFromModule(module))
        result = unittest.TextTestRunner(verbosity=1).run(suite)
        skipped = len(result.skipped) + len(result.expectedFailures)
        total = result.testsRun - skipped
        bad = len(result.failures) + len(result.errors) + len(result.unexpectedSuccesses)
    elif CONFIG["mode"] == "pytest":
        import pytest
        class Counts:
            def __init__(self):
                self.tests = {}; self.errors = 0
            def pytest_runtest_logreport(self, report):
                if report.when == "call" and not report.skipped:
                    self.tests[report.nodeid] = report.failed
                elif report.failed:
                    self.errors += 1
        counts = Counts()
        code = pytest.main(["-q", "-p", "no:cacheprovider", *CONFIG["tests"]], plugins=[counts])
        total = len(counts.tests); bad = sum(counts.tests.values()) + counts.errors
        available = code in (0, 1) and total > 0
    elif CONFIG["mode"] == "go":
        packages = sorted({"./" + str(pathlib.PurePosixPath(p).parent) for p in CONFIG["tests"]})
        names = CONFIG["go_tests"]
        proc = subprocess.run(["go", "test", "-count=1", "-json", "-run", "^(" + "|".join(names) + ")$", *packages],
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        outcomes = {}
        for line in proc.stdout.splitlines():
            try: row = json.loads(line)
            except ValueError: continue
            if row.get("Test") and row.get("Action") in {"fail", "skip", "pass"}:
                outcomes[(row.get("Package"), row["Test"])] = row["Action"]
        total = sum(v != "skip" for v in outcomes.values()); bad = sum(v == "fail" for v in outcomes.values())
        print(proc.stdout[-1000:]); available = proc.returncode in (0, 1) and total > 0
    else:
        proc = subprocess.run(["node", "--test", *CONFIG["tests"]], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        def count(name):
            values = re.findall(r"^# " + name + r" ([0-9]+)$", proc.stdout, re.M)
            return int(values[-1]) if values else 0
        skipped = count("skipped") + count("todo"); total = count("tests") - skipped; bad = count("fail")
        print(proc.stdout[-1000:]); available = proc.returncode in (0, 1) and total > 0
except Exception:
    available = False
report = {"executed": bool(available and total > 0), "total": total, "failed": bad, "skipped": skipped,
          "passed": bool(available and total > 0 and bad == 0)}
print("EVOH_SESSION_RESULT=" + json.dumps(report, sort_keys=True))
raise SystemExit(0 if report["passed"] else (1 if report["executed"] else 125))
'''


def _hidden_tests(start: Mapping[str, Blob], final: Mapping[str, Blob], edited: set[str], command: str) -> tuple[dict[str, Blob], list[str], str]:
    changed = {p for p in edited if p in final and (p not in start or start[p].content != final[p].content)}
    tests = sorted(p for p in changed if _test_file(p))
    if not tests:
        raise ExtractionRefused("no_session_changed_tests")
    if len(tests) > MAX_TEST_FILES:
        raise ExtractionRefused("too_many_session_tests")
    mode = _runner_mode(command, tests)
    hidden = {p: final[p] for p in changed if p in tests or _test_support(p)}
    config: dict[str, Any] = {"mode": mode, "tests": tests}
    if mode == "go":
        config["go_tests"] = sorted({name for p in tests for name in re.findall(r"\bfunc\s+(Test[A-Za-z0-9_]+)\s*\(", final[p].content.decode())})
        if not config["go_tests"]:
            raise ExtractionRefused("no_executable_session_tests")
    if RUNNER_NAME in start or RUNNER_NAME in final:
        raise ExtractionRefused("acceptance_runner_collision")
    hidden[RUNNER_NAME] = _blob(_ACCEPT_RUNNER.replace("__CONFIG__", repr(config)).encode())
    return hidden, tests, mode


def _write_tree(root: Path, tree: Mapping[str, Blob]) -> None:
    from .daily import _write_private

    root.mkdir(parents=True, mode=0o700)
    for name, blob in sorted(tree.items()):
        path = root / name
        _write_private(path, blob.content)
        if blob.executable:
            path.chmod(0o700)


def _local_digest(root: Path) -> str:
    tree = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ExtractionRefused("validation_artifact_changed")
        if path.is_file():
            tree[_path(path.relative_to(root).as_posix())] = _blob(path.read_bytes(), executable=bool(path.stat().st_mode & 0o111))
    return _tree_digest(tree)


def _count_record(tail: str) -> dict[str, Any] | None:
    matches = re.findall(r"^" + re.escape(_MARKER) + r"(\{[^\n]*\})$", tail, flags=re.M)
    if not matches:
        return None
    try:
        report = json.loads(matches[-1])
        if (report.get("executed") is not True or type(report.get("total")) is not int or report["total"] <= 0
                or type(report.get("failed")) is not int or not 0 <= report["failed"] <= report["total"]
                or type(report.get("passed")) is not bool or report["passed"] != (report["failed"] == 0)):
            return None
        return report
    except (ValueError, TypeError):
        return None


def _result(session_id: str, reason: str, *, status: str = "unknown", **extra: Any) -> dict[str, Any]:
    return {"schema": SCHEMA, "session_id": session_id, "status": status, "reason": reason,
            "headroom": None, "leak_check": False, "validation": {"valid": False}, **extra}


def _check_states(event: Mapping[str, Any]) -> set[Any]:
    checks = event.get("verification")
    if not isinstance(checks, list):
        return set()
    return {c.get("status") for c in checks if isinstance(c, Mapping) and c.get("kind") in _CHECK_KINDS}


def fail_pass_pairs(events: Sequence[Mapping[str, Any]]) -> dict[str, tuple[Mapping[str, Any], Mapping[str, Any]]]:
    """Per command, the last failing check and the last passing check after it.

    This is the validator's own rule. A rerun that passes again moves the pass
    forward; a later failure restarts the pair; a session ending in a failure
    has no pair for that command.
    """
    state: dict[str, list[Any]] = {}
    for event in events:
        command = (event.get("input") or {}).get("command")
        if not isinstance(command, str) or not command:
            continue
        states = _check_states(event)
        if "failed" in states:
            state[command] = [event, None]
        elif "passed" in states and command in state:
            state[command][1] = event
    return {command: (fail, success) for command, (fail, success) in state.items() if success is not None}


def discovery_key(session_id: str, command: str, failure: Mapping[str, Any], success: Mapping[str, Any]) -> str:
    """Cache key of one (session, command) candidate; unchanged events give the same key."""
    return _digest({"session_id": session_id, "command": command, "failure": failure.get("event_id"),
                    "success": success.get("event_id"), "extractor_version": EXTRACTOR_VERSION})


def _dev_only(data: Any, session_id: str) -> bool:
    from .daily import _read_jsonl

    return {str(r.get("split")) for r in _read_jsonl(Path(data.root) / "splits.jsonl")
            if r.get("session_id") == session_id} == {"DEV"}


def session_events(data: Any, session_id: str, *, require_capture: bool = True) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The first and last DEV captures and the session's tool events, in observation order.

    Call only after split routing. Captured events come first; observed events
    refresh them and append later ones.
    """
    revisions = data.capture_revisions(session_id)
    if not revisions and require_capture:
        raise ExtractionRefused("session_capture_unavailable")
    captures = []
    for path in dict.fromkeys((revisions[0], revisions[-1])) if revisions else ():
        if path.is_symlink() or not path.resolve().is_relative_to(Path(data.root).resolve() / "captures"):
            raise ExtractionRefused("unsafe_capture_path")
        capture = data.read_capture(path)
        if capture.get("split") != "DEV" or capture.get("session_id") != session_id:
            raise ExtractionRefused("capture_routing_conflict")
        captures.append(capture)
    events = {str(e["event_id"]): e for c in captures for e in c.get("payload", {}).get("tool_events", [])
              if isinstance(e, Mapping) and e.get("event_id")}
    events.update({str(e["event_id"]): e for e in data.observed_events(session_id) if e.get("event_id")})
    return captures, list(events.values())


def candidates(data: Any, session_id: str) -> list[dict[str, Any]]:
    """One fail→pass candidate per command of a DEV session; reads nothing for other splits."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", session_id) or not _dev_only(data, session_id):
        return []
    try:
        _, events = session_events(data, session_id, require_capture=False)
    except ExtractionRefused:
        return []
    return [{"session_id": session_id, "command": command, "failure": fail, "success": success,
             "key": discovery_key(session_id, command, fail, success)}
            for command, (fail, success) in fail_pass_pairs(events).items()]


def _passing_state(repo: Path, saved: Mapping[str, Any], success: Mapping[str, Any]) -> None:
    """The live tree must be the tree of the passing check, by its Belief source fingerprint."""
    from .config import ConfigError
    from .executor_state import profile_source_state
    from .lang_profiles import ProfileError, detect_profile

    ids = {str(c["id"]) for c in success.get("verification") or [] if isinstance(c, Mapping) and c.get("id")
           and c.get("kind") in _CHECK_KINDS and c.get("status") == "passed"}
    entries = (saved.get("executor_state") or {}).get("entries") or []
    fingerprints = {str(e["state_fp"]) for e in entries if isinstance(e, Mapping)
                    and str(e.get("entry_id")) in ids and e.get("state_fp")}
    since = saved.get("fingerprint_since_ns")
    if not fingerprints or type(since) is not int:
        raise ExtractionRefused("passing_state_unavailable")
    try:
        profile = detect_profile(repo)
    except (ConfigError, ProfileError):
        profile = detect_profile(repo, profile_cfg={})
    if profile_source_state(repo, profile, hash_since_ns=since) not in fingerprints:
        raise ExtractionRefused("workspace_changed_since_passing_check")


_TEST_NAME_PATTERNS = (
    re.compile(r"^\s*(?:async\s+)?def\s+(test\w*)\s*\(", re.M),
    re.compile(r"\bfunc\s+(Test\w+)\s*\("),
    re.compile(r"\b(?:test|it)\s*\(\s*(['\"`])(.+?)\1"),
    re.compile(r"@Test\b[^;{]*?\bvoid\s+(\w+)\s*\(", re.S),
)


def _test_names(text: str) -> frozenset[str]:
    names = set()
    for pattern in _TEST_NAME_PATTERNS:
        for match in pattern.finditer(text):
            names.add(match.group(match.lastindex or 1))
    return frozenset(names)


def _normalized_lines(text: str) -> list[str]:
    lines = []
    for line in text.splitlines():
        line = " ".join(line.split())
        if line and not line.startswith(("#", "//")):
            lines.append(line)
    return lines


def _near_duplicate_leak(start: Mapping[str, Blob], hidden: Mapping[str, Blob], tests: Sequence[str]) -> bool:
    """A start file elsewhere with the same test names, or > 90% normalized-line similarity.

    The pre-session version of a changed test at the same path is the measured
    start state, not a copy, and is exempt.
    """
    texts = {name: blob.content.decode("utf-8") for name, blob in start.items()}
    start_names = {name: _test_names(text) for name, text in texts.items()}
    start_lines: dict[str, list[str]] = {}
    for test in tests:
        text = hidden[test].content.decode("utf-8")
        names, lines = _test_names(text), _normalized_lines(text)
        for name, other in texts.items():
            if name == test:
                continue
            if names and start_names[name] == names:
                return True
            if not lines:
                continue
            if name not in start_lines:
                start_lines[name] = _normalized_lines(other)
            other_lines = start_lines[name]
            if not other_lines or min(len(lines), len(other_lines)) / max(len(lines), len(other_lines)) <= NEAR_DUPLICATE_RATIO:
                continue
            matcher = difflib.SequenceMatcher(None, lines, other_lines, autojunk=False)
            if matcher.quick_ratio() > NEAR_DUPLICATE_RATIO and matcher.ratio() > NEAR_DUPLICATE_RATIO:
                return True
    return False


_FAILING_NAME_PATTERNS = (
    re.compile(r"^(?:FAIL|ERROR): (\S+)", re.M),
    re.compile(r"^FAILED (\S+)", re.M),
    re.compile(r"--- FAIL: (\S+)"),
    re.compile(r"^not ok \d+ - (.+)$", re.M),
)


def _failure_brief(repo: Path, command: str, failure: Mapping[str, Any], hidden: Mapping[str, Blob],
                   tests: Sequence[str]) -> str:
    """A redacted summary of the session's failing check: command, failing tests, short output tail.

    Tail lines that quote a hidden test's source are left out; repository paths are made relative.
    """
    checks = [c for c in failure.get("verification") or [] if isinstance(c, Mapping)
              and c.get("kind") in _CHECK_KINDS and c.get("status") == "failed"]
    names = list(dict.fromkeys(str(n) for c in checks for n in c.get("failing") or []))
    tail = str(failure.get("output_tail") or "")
    if not names:
        names = list(dict.fromkeys(m.group(1).strip() for p in _FAILING_NAME_PATTERNS for m in p.finditer(tail)))
    for prefix in (str(repo) + os.sep, str(repo)):
        tail = tail.replace(prefix, "")
    quoted = {line for test in tests for line in _normalized_lines(hidden[test].content.decode("utf-8")) if len(line) >= 8}
    lines = [line.rstrip() for line in tail.splitlines() if line.strip() and " ".join(line.split()) not in quoted]
    excerpt = "\n".join(lines[-12:])[-1200:]
    parts = ["A check that was failing in this repository needs a fix.", "", f"Failing command: `{command}`"]
    if names:
        parts.append("Failing tests: " + ", ".join(names[:20]))
    if excerpt:
        parts += ["", "End of the failing output:", "```", excerpt, "```"]
    parts += ["", "Repair the code so that this failure is fixed and existing behavior is preserved. "
                  "Private acceptance checks decide the result."]
    clean = redact_record({"brief": "\n".join(parts)})
    if clean.get("redaction_drop") or not isinstance(clean.get("brief"), str):
        raise ExtractionRefused("redaction_unavailable")
    return clean["brief"]


def _public_checks(command: str, tests: Sequence[str], hidden: Mapping[str, Blob]) -> tuple[list[str], str]:
    """The session's failing command is a public check unless it names a hidden test."""
    forms = set()
    for test in tests:
        path = PurePosixPath(test)
        bare = path.with_suffix("")
        forms.update({test, bare.as_posix(), ".".join(bare.parts), path.name, bare.name})
        forms.update(_test_names(hidden[test].content.decode("utf-8")))
    tokens = shlex.split(command)[1:]
    if any(form in token for token in tokens for form in forms if len(form) >= 4):
        return ["test -d ."], "workspace_only"
    return [command], "session_command"


def validate_session_task(data: Any, session_id: str, *, command: str,
                          failure: Mapping[str, Any] | None = None, success: Mapping[str, Any] | None = None,
                          environment: Mapping[str, Any] | None = None, timeout_s: float = 60,
                          retry: bool = False, create_fn: Callable[..., Mapping[str, Any]] | None = None,
                          validate_fn: Callable[..., Mapping[str, Any]] | None = None,
                          assessor_factory: Callable[..., Any] | None = None) -> dict[str, Any]:
    """Export and sandbox-validate one fail→pass DEV session.

    Optional factories are trusted test/host seams, not values accepted from a
    model draft or queue JSON. Source and hidden bytes are checked by the shared
    redactor BEFORE persistence; changed source is refused, never rewritten.
    Results and output tails pass that same redaction choke point before return
    and mode-0600 persistence beneath mode-0700 repository-local daily data.
    """
    from .daily import _write_private

    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", session_id):
        return _result("", "invalid_session_id", status="refused")
    # The sole pre-routing read is the split metadata, never a capture/session.
    if not _dev_only(data, session_id):
        return _result(session_id, "session_not_unambiguously_dev", status="refused")
    try:
        if not isinstance(command, str) or not command.strip() or len(command) > 4096 or not 0 < timeout_s <= 600:
            raise ExtractionRefused("invalid_validation_limits")
        _unchanged(command)
        repo = Path(data.repo_root).resolve()
        captures, ordered = session_events(data, session_id)
        saved = data.load_session(session_id)
        pair = fail_pass_pairs(ordered).get(command)
        if pair is None:
            raise ExtractionRefused("no_observed_fail_then_pass")
        fail_event, pass_event = pair
        if ((failure and failure.get("event_id") != fail_event["event_id"])
                or (success and success.get("event_id") != pass_event["event_id"])):
            raise ExtractionRefused("session_evidence_changed")
        first_payload = captures[0].get("payload") or {}
        last_payload = captures[-1].get("payload") or {}
        explicit = saved.get("start_commit") or first_payload.get("start_commit") or last_payload.get("start_commit")
        raw_commit = explicit or first_payload.get("head_commit")
        start_commit = _commit(repo, raw_commit)
        _git(repo, "merge-base", "--is-ancestor", start_commit, "HEAD")
        final_commit = _git(repo, "rev-parse", "HEAD").decode().strip()
        if last_payload.get("head_commit"):
            _git(repo, "merge-base", "--is-ancestor", _commit(repo, last_payload["head_commit"]), "HEAD")
        # The final state is the tree of the passing check, not whatever the live tree became.
        _passing_state(repo, saved, pass_event)
        edited = _edited_paths(repo, ordered)
        start = _at_commit(repo, start_commit)
        final = _working_tree(repo, edited)
        hidden, tests, mode = _hidden_tests(start, final, edited, command)
        private_hashes = {hashlib.sha256(b.content).hexdigest() for b in hidden.values()}
        if any(hashlib.sha256(b.content).hexdigest() in private_hashes for b in start.values()):
            raise ExtractionRefused("hidden_tests_leak_into_start")
        if _near_duplicate_leak(start, hidden, tests):
            raise ExtractionRefused("hidden_tests_near_duplicate_in_start")
        brief = _failure_brief(repo, command, fail_event, hidden, tests)
        checks, checks_scope = _public_checks(command, tests, hidden)
        from .container_env import environment_digest, validate_environment

        env = validate_environment(dict(environment or {}))
        _unchanged(json.dumps(env, sort_keys=True))
        env_digest = environment_digest(env)
        artifacts = {"start": _tree_digest(start), "final": _tree_digest(final), "hidden": _tree_digest(hidden)}
        identity = {"session_id": session_id, "revision": captures[-1].get("revision"), "command": command,
                    "failure": fail_event["event_id"], "success": pass_event["event_id"], "start_commit": start_commit,
                    "artifacts": artifacts, "environment_digest": env_digest, "timeout_s": timeout_s,
                    "extractor_version": EXTRACTOR_VERSION}
        key = _digest(identity)
        root = Path(data.root) / "session_tasks" / session_id / (key[:24] + ("-retry-" + uuid.uuid4().hex[:8] if retry else ""))
        if root.resolve().is_relative_to(repo):
            raise ExtractionRefused("validation_data_must_be_outside_repository")
        # pathlib's parents=True applies mode only to the leaf. Make every
        # content-bearing ancestor private before the first byte is written.
        for directory in (Path(data.root) / "session_tasks", Path(data.root) / "session_tasks" / session_id, root):
            if directory.is_symlink():
                raise ExtractionRefused("unsafe_validation_directory")
            directory.mkdir(mode=0o700, exist_ok=True)
            directory.chmod(0o700)
        fd = os.open(root / ".lock", os.O_CREAT | os.O_RDWR, 0o600)
        with os.fdopen(fd, "a+") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            result_path = root / "result.json"
            if result_path.is_file():
                cached = json.loads(result_path.read_text())
                if (cached.get("identity") != identity or any(not (root / name).is_dir()
                        or _local_digest(root / name) != expected for name, expected in artifacts.items())):
                    return _result(session_id, "validation_artifact_changed", status="refused")
                return _safe_content(cached)
            result = _result(session_id, "validation_not_completed", identity=identity, artifacts=artifacts,
                             start_commit=start_commit, final_commit=final_commit,
                             start_commit_source="explicit" if explicit else "first_dev_capture_head",
                             execution_id="session-validation-" + uuid.uuid4().hex, recorded_at=time.time(),
                             start_workspace=str(root / "start"), start_snapshot=_snapshot_record(start),
                             hidden=str(root / "hidden"), hidden_dir=str(root / "hidden"),
                             hidden_snapshot=_snapshot_record(hidden), hidden_digest=_snapshot_record(hidden)["sha256"],
                             acceptance=f"python3 -B {RUNNER_NAME}", checks=checks, checks_scope=checks_scope,
                             original_check=command, test_files=tests, runner_mode=mode, environment=env,
                             brief=brief, brief_source="session_failure_summary",
                             discovery_key=discovery_key(session_id, command, fail_event, pass_event))
            try:
                if any((root / name).exists() for name in (*artifacts, "tasks")):
                    raise ExtractionRefused("incomplete_validation_requires_retry")
                for name, tree in (("start", start), ("final", final), ("hidden", hidden)):
                    _write_tree(root / name, tree)
                from .task_cli import create_command_task, validate_command_task
                from .task_spec import CommandTaskAssessor, check_solver_view, load_command_task
                from .lang_profiles import load_profile
                from .records import SplitKind

                created = dict((create_fn or create_command_task)(
                    repo=root / "start", out_root=root / "tasks", task_id="session-" + key[:20],
                    hidden=root / "hidden", accept=result["acceptance"], checks=result["checks"],
                    brief_text=result["brief"], repository="daily-session", profile="generic",
                    environment=env, accept_timeout_s=timeout_s, check_timeout_s=timeout_s))
                bundle = Path(created["bundle"])
                if not bundle.resolve().is_relative_to(root):
                    raise ExtractionRefused("task_creator_escaped_private_directory")
                spec = load_command_task(bundle, group_id="daily:" + session_id, split=SplitKind.DEV)
                leaks = check_solver_view(spec, spec.public.workspace_dir)
                if leaks:
                    raise ExtractionRefused("hidden_tests_leak_into_solver")
                result.update(leak_check=True, bundle=str(bundle))
                validation = dict((validate_fn or validate_command_task)(bundle))
                result["validation"] = {"valid": False, "task_validate": validation}
                measured_start = dict(validation.get("acceptance") or {})
                counts = _count_record(str(measured_start.get("tail") or ""))
                result["start_outcome"] = {**measured_start, "counts": counts, "executed": counts is not None}
                if not validation.get("ok") or counts is None or measured_start.get("verdict") == "timeout":
                    result.update(status="unknown", reason="start_acceptance_unknown")
                elif measured_start.get("score") == 1 and counts["passed"]:
                    result.update(status="no_headroom", reason="start_acceptance_passed", headroom=False)
                elif measured_start.get("score") != 0 or counts["passed"] or counts["failed"] < 1:
                    result.update(status="unknown", reason="start_acceptance_unknown")
                else:
                    # task validate may have rebound the task's environment digest.
                    spec = load_command_task(bundle, group_id="daily:" + session_id, split=SplitKind.DEV)
                    assessor = (assessor_factory or CommandTaskAssessor)(profile=load_profile("generic"))
                    measured = assessor.assess_hidden(spec, root / "final")
                    final_details = dict(measured.details)
                    counts_final = _count_record(str(final_details.get("tail") or ""))
                    result["final_outcome"] = {"verdict": measured.verdict, **final_details,
                                               "counts": counts_final, "executed": counts_final is not None}
                    if (final_details.get("timed_out") or final_details.get("infrastructure")
                            or final_details.get("score") is None or counts_final is None):
                        result.update(status="unknown", reason="final_acceptance_unknown")
                    elif final_details.get("score") == 1 and counts_final["passed"]:
                        result.update(status="verified", reason="measured_fail_then_pass", headroom=True)
                        result["validation"]["valid"] = True
                    else:
                        result.update(status="final_state_failed", reason="final_acceptance_failed")
            except ExtractionRefused as exc:
                result.update(status="refused", reason=str(exc))
            except Exception as exc:
                # Tool output and exception text may hold credentials. Types only.
                result.update(status="unknown", reason="validation_execution_unavailable", error_type=type(exc).__name__)
            # Restrict task-API-generated files too. Every source/brief/command was
            # already vetted before that API could persist it.
            for path in root.rglob("*"):
                if path.is_symlink():
                    raise ExtractionRefused("validation_artifact_symlink")
                if path.is_dir():
                    path.chmod(0o700)
                elif path.is_file():
                    path.chmod(0o700 if path.stat().st_mode & 0o111 else 0o600)
            clean = _safe_content(result)
            _write_private(result_path, (json.dumps(clean, sort_keys=True, indent=1) + "\n").encode())
            return clean
    except ExtractionRefused as exc:
        return _result(session_id, str(exc), status="refused")
    except Exception as exc:
        return _result(session_id, "session_extraction_unavailable", error_type=type(exc).__name__)


def snapshot_start(record: Mapping[str, Any], destination: Path) -> dict[str, Any]:
    """Dispatch snapshot_fn adapter: freeze EXACT measured start bytes and mode.

    Unlike scanning an ordinary non-Git directory as untracked files, this keeps
    vetted tracked dotfiles. Any change since validation refuses the draft.
    Usage: ``snapshot_fn=lambda repo, dest: snapshot_start(verified, dest)``.
    """
    if record.get("headroom") is not True or not (record.get("validation") or {}).get("valid"):
        raise ExtractionRefused("session_task_not_verified")
    root = Path(str(record["start_workspace"]))
    if root.is_symlink() or not root.is_dir():
        raise ExtractionRefused("validation_artifact_changed")
    tree = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ExtractionRefused("validation_artifact_changed")
        if path.is_file():
            tree[_path(path.relative_to(root).as_posix())] = _blob(path.read_bytes(), executable=bool(path.stat().st_mode & 0o111))
    measured = _snapshot_record(tree)
    if measured != record.get("start_snapshot") or _tree_digest(tree) != (record.get("artifacts") or {}).get("start"):
        raise ExtractionRefused("validation_artifact_changed")
    _write_tree(Path(destination), tree)
    return measured

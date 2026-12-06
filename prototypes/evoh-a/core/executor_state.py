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

_MVN_RE = re.compile(r"(?:^|[\s;&|(])(?:\./)?mvnw?(?:\s|$)|maven\b")
_GRADLE_RE = re.compile(r"(?:^|[\s;&|(])(?:\./)?gradlew?(?:\s|$)")
_JAVAC_RE = re.compile(r"(?:^|[\s;&|(])javac(?:\s|$)")
_SKIP_TESTS_RE = re.compile(r"-DskipTests\b|-Dmaven\.test\.skip=true|-x\s+test\b")
_MVN_TEST_GOALS = re.compile(r"(?:^|\s)(?:[\w.:-]+:)?(?:test|verify|install|integration-test)(?=$|[\s;&|)])")
_MVN_COMPILE_GOALS = re.compile(r"(?:^|\s)(?:compile|test-compile|package|process-classes)(?=$|[\s;&|)])")
_GRADLE_TEST_GOALS = re.compile(r"(?:^|\s|:)(?:test|check|build)(?=$|[\s;&|)])")
_ECHOED_EXIT = re.compile(r"\b(?:exit(?:\s*code)?|EXIT|rc)\s*[=:]\s*(-?\d+)\s*$", re.M)
_SUREFIRE_ANY = re.compile(r"Tests run:\s*(\d+),\s*Failures:\s*(\d+),\s*Errors:\s*(\d+),\s*Skipped:\s*(\d+)")
_FAILED_TEST = re.compile(r"^\[ERROR\]\s+([\w.$]+[.#][\w$]+)(?::\d+)?\s", re.M)
_FAILED_TEST_ALT = re.compile(r"^(?:\[ERROR\]\s+)?([\w.$]+(?:\.|#)[\w$\[\]]+).*<<<\s*(?:FAILURE|ERROR)!", re.M)
_COMPILE_ERROR_LOC = re.compile(r"^\[ERROR\]\s+(\S+\.java):\[(\d+),(\d+)\]\s*(.*)$", re.M)
_GRADLE_TESTS = re.compile(r"(\d+)\s+tests? completed(?:,\s*(\d+)\s+failed)?")
_DTEST = re.compile(r"-Dtest=(\S+)")
_PL = re.compile(r"(?:-pl|--projects)\s+(\S+)")


@dataclass(frozen=True)
class VerificationObservation:
    kind: str  # "compile" | "tests"
    status: SignalStatus  # PASSED | FAILED | INCONCLUSIVE
    coverage: str
    command: str
    summary: str
    failing: tuple[str, ...] = ()


def _coverage(command: str) -> str:
    m = _DTEST.search(command)
    if m:
        return f"tests:{m.group(1).strip(chr(39) + chr(34))}"
    m = _PL.search(command)
    return f"module:{m.group(1)}" if m else "all"


def _test_totals(output: str) -> tuple[int, int, int] | None:
    """(run, failures+errors, skipped) from the aggregate surefire line, else the per-class sum.

    Per-class lines continue with ", Time elapsed"; the aggregate line after "Results:" does not.
    """
    matches = list(_SUREFIRE_ANY.finditer(output))
    totals = [m for m in matches if not output[m.end():m.end() + 15].startswith(", Time elapsed")]
    if totals:
        m = totals[-1]
        return int(m.group(1)), int(m.group(2)) + int(m.group(3)), int(m.group(4))
    if matches:
        run = sum(int(m.group(1)) for m in matches)
        bad = sum(int(m.group(2)) + int(m.group(3)) for m in matches)
        return run, bad, sum(int(m.group(4)) for m in matches)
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


def _effective_exit(command: str, output: str, exit_code: int | None) -> int | None:
    """The build's exit status: an echoed `exit=$?` wins over the shell's (which is `echo`'s)."""
    if "$?" in command:
        found = _ECHOED_EXIT.findall(output)
        if found:
            return int(found[-1])
        return None
    if re.search(r"\|\s*(?:tail|head|grep|sed|awk|tee|cat)\b", command) and "pipefail" not in command:
        return None  # a pipeline reports the last command's status, not the build's
    return exit_code


def classify_shell_verification(
    command: str, output: str, *, exit_code: int | None = None, truncated: bool = False
) -> list[VerificationObservation]:
    """Verification results carried by one shell call (0, 1 or 2 observations).

    A test run that compiled also yields a passing `compile` observation; a compilation error inside
    a test run yields a failing `compile` and an `inconclusive` `tests` observation. Quiet builds
    (`mvn -q`) print nothing on success, so a clean exit status counts as a pass when no summary
    contradicts it.
    """
    cmd = command.strip()
    is_mvn, is_gradle, is_javac = bool(_MVN_RE.search(cmd)), bool(_GRADLE_RE.search(cmd)), bool(_JAVAC_RE.search(cmd))
    has_surefire = "Tests run:" in output
    if not (is_mvn or is_gradle or is_javac or has_surefire):
        return []
    skip_tests = bool(_SKIP_TESTS_RE.search(cmd))
    wants_tests = has_surefire or (
        not skip_tests and ((is_mvn and _MVN_TEST_GOALS.search(cmd) is not None) or (is_gradle and _GRADLE_TEST_GOALS.search(cmd) is not None))
    )
    wants_compile = wants_tests or is_javac or (is_mvn and _MVN_COMPILE_GOALS.search(cmd) is not None) or (
        is_gradle and re.search(r"compile\w*|classes|assemble", cmd) is not None
    )
    if not (wants_tests or wants_compile):
        return []
    exit_status = _effective_exit(cmd, output, exit_code)
    timed_out = bool(re.search(r"timed? ?out|Command was killed|exceeded the timeout", output, re.I)) or exit_status in (124, 137)
    build_ok = "BUILD SUCCESS" in output  # also matches gradle's "BUILD SUCCESSFUL"
    build_failed = "BUILD FAILURE" in output or "BUILD FAILED" in output or "Failed to execute goal" in output
    test_failures_flagged = "There are test failures" in output or "There were test failures" in output
    compile_failed = "COMPILATION ERROR" in output or "Compilation failure" in output or (
        is_javac and re.search(r"^\S+\.java:\d+: error:", output, re.M) is not None
    )
    coverage = _coverage(cmd)
    obs: list[VerificationObservation] = []

    if compile_failed:
        errs = _compile_errors(output)
        obs.append(VerificationObservation("compile", SignalStatus.FAILED, coverage, cmd, f"compilation failed ({len(errs)} error locations)", errs))
        if wants_tests:
            obs.append(VerificationObservation("tests", SignalStatus.INCONCLUSIVE, coverage, cmd, "tests not run: compilation failed"))
        return obs

    totals = _test_totals(output)
    if wants_tests:
        if totals is not None:
            run, bad, skipped = totals
            obs.append(VerificationObservation("compile", SignalStatus.PASSED, coverage, cmd, "compiled (tests ran)"))
            if run == 0:
                obs.append(VerificationObservation("tests", SignalStatus.INCONCLUSIVE, coverage, cmd, "no tests executed"))
            elif bad > 0:
                obs.append(VerificationObservation("tests", SignalStatus.FAILED, coverage, cmd, f"{bad} of {run} failed ({skipped} skipped)", _failing_tests(output)))
            elif (build_failed and not build_ok) or (exit_status not in (None, 0)):
                obs.append(VerificationObservation("tests", SignalStatus.FAILED, coverage, cmd, f"{run} ran, build failed after tests"))
            else:
                obs.append(VerificationObservation("tests", SignalStatus.PASSED, coverage, cmd, f"{run} passed ({skipped} skipped)"))
            return obs
        if timed_out:
            return [VerificationObservation("tests", SignalStatus.INCONCLUSIVE, coverage, cmd, "timed out")]
        if test_failures_flagged:
            return [VerificationObservation("compile", SignalStatus.PASSED, coverage, cmd, "compiled (tests ran)"),
                    VerificationObservation("tests", SignalStatus.FAILED, coverage, cmd, "test failures reported", _failing_tests(output))]
        if "No tests" in output and "were executed" in output or "No tests matching" in output:
            return [VerificationObservation("compile", SignalStatus.PASSED, coverage, cmd, "compiled"),
                    VerificationObservation("tests", SignalStatus.INCONCLUSIVE, coverage, cmd, "no tests matched")]
        if exit_status == 0 and not build_failed and not truncated:
            return [VerificationObservation("compile", SignalStatus.PASSED, coverage, cmd, "compiled"),
                    VerificationObservation("tests", SignalStatus.PASSED, coverage, cmd, "exit 0 (quiet build, no failures reported)")]
        if build_failed or exit_status not in (None, 0):
            return [VerificationObservation("tests", SignalStatus.INCONCLUSIVE, coverage, cmd, "build failed before a test summary")]
        return [VerificationObservation("tests", SignalStatus.INCONCLUSIVE, coverage, cmd, "no test summary and no exit status")]

    if timed_out:
        return [VerificationObservation("compile", SignalStatus.INCONCLUSIVE, coverage, cmd, "timed out")]
    if build_failed or exit_status not in (None, 0):
        return [VerificationObservation("compile", SignalStatus.FAILED, coverage, cmd, "build failed")]
    if build_ok or exit_status == 0:
        return [VerificationObservation("compile", SignalStatus.PASSED, coverage, cmd, "compiled")]
    return [VerificationObservation("compile", SignalStatus.INCONCLUSIVE, coverage, cmd, "no build summary and no exit status")]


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
    ) -> None:
        self.session_id = session_id
        self.root = Path(root)
        self.settings = settings
        self.policies = policies or DeclarativePolicies()
        # Files written since shortly before the session started are content-hashed (see source_state).
        since = time.time_ns() - 2_000_000_000
        self._state_fn = state_fn or (lambda r: source_state(r, hash_since_ns=since))
        self._clock = clock
        self._seq = 0
        self.belief: dict[str, BeliefEntry] = {}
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
        created: list[str] = []
        state = self._state_fn(self.root)
        for ob in classify_shell_verification(command, output, exit_code=exit_code, truncated=bool(meta.get("truncated"))):
            self._seq += 1
            entry = BeliefEntry(f"belief:{ob.kind}:{self._seq}", ob, state, self._clock())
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

    def _sync_obligations(self, state: str | None = None) -> None:
        current = state if state is not None else self._state_fn(self.root)
        for kind in ("compile", "tests"):
            status, entry = self.belief_status(kind, current)
            oid = f"ob:{kind}"
            ob = self.subgoals.get(oid)
            if status in (SignalStatus.FAILED, SignalStatus.STALE):
                why = "failing" if status == SignalStatus.FAILED else "stale after edits"
                desc = f"Re-establish {kind}: last result {why}"
                if ob is None:
                    if len(self.subgoals) < MAX_SUBGOALS:
                        self.subgoals[oid] = Subgoal(oid, desc, auto=True)
                else:
                    ob.description = desc
                    if ob.status in (SubgoalStatus.VERIFIED, SubgoalStatus.CLAIMED):
                        ob.status = SubgoalStatus.OPEN
                        ob.evidence = None
            elif status == SignalStatus.PASSED and ob is not None and ob.status not in (SubgoalStatus.VERIFIED, SubgoalStatus.ABANDONED):
                assert entry is not None
                ob.status = SubgoalStatus.VERIFIED
                ob.evidence = entry.entry_id
        # Verified user subgoals whose evidence went stale return to `open` (P14).
        for sg in self.subgoals.values():
            if sg.auto or sg.status != SubgoalStatus.VERIFIED or not sg.evidence:
                continue
            kind = sg.evidence.split(":")[1] if sg.evidence.count(":") >= 2 else ""
            status, entry = self.belief_status(kind, current)
            if entry is None or entry.entry_id != sg.evidence or status != SignalStatus.PASSED:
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
        cap = self.policies.budget.max_state_chars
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
        out = [(k, t[:cap]) for k, t in blocks]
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

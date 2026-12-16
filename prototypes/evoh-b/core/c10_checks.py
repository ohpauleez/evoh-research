"""C10 required checks: bounded revision with an explicit outcome (evoh-b §B-6).

Lifecycle (run by the kernel, i.e. the Python runner, after the executor stops):

1. `finish_requested`;
2. are all required checks current and passing in Belief? Belief is rebuilt from the executor's
   own tool events (`evaluate_finish_from_trace` replays them into an `ExecutorSession`);
   pending tools and background subagents always count as "not current":
   - yes -> `accept`;
   - no -> one bounded continuation (default 1, configurable up to 2): the runner sends
     `continuation_prompt` to the same session, then evaluates again;
   - still unmet when the continuations are used up -> `invalid_delivery` (the deliverable is
     still scored, flagged incomplete).

Rules:

- **Trusted kernel-defined check kinds only**, each with a fixed recognizer (see
  `executor_state`): `compile` and `module_tests` / `targeted_test` are Maven invocations
  (`mvn`, the toolchain binary, with the compile/test goals, inside the workspace, nothing in the
  command that could fake or hide the result); `openjml_esc` is the configured OpenJML binary with
  `-esc`, whose `--progress` summary must show only valid proofs. Untrusted lookalikes
  (`echo openjml`, `cat build.log`, `./mvnw`, `-Dmaven.test.failure.ignore=true`, ...) never satisfy
  a check. Scope comes from Belief: `module_tests` needs a module (`-pl <module>`) or full-suite run,
  `targeted_test` a run selecting that test class (or a module/full run).
- **Command tasks** (`task_kind="command"`, any language): the one kind is `command`, the task's own public
  checks (`target`: one check's name; empty: every mandatory one). The commands come from the task bundle, never
  from the policy; the kernel runs them itself on a sandboxed copy of the final workspace at `finish_requested`.
- **Applicability**: a check kind must apply to the task kind (`TASK_KIND_CHECKS`); e.g.
  `openjml_esc` on a Gson Maven task is rejected at validation and ignored (reported) at finish.
- At most `MAX_REQUIRED_CHECKS` requirements, no commands or scripts, continuations in 0..2.

Continuation prompt (`render_continuation_prompt`), sent verbatim as the next user message:

    EvoH required checks (bounded revision {n} of {max}). Before this work can be accepted, these
    checks must be current and passing on the final workspace:
    - {check}: {why}
    ...
    Run them with the trusted commands below from the workspace root, fix any failure, and finish
    again. Wait for running tools and background subagents to finish first. If a check cannot pass,
    say so plainly: the deliverable is still scored but flagged incomplete.
      {trusted command per check}

This is a narrower substitute for Harness2's enforcement plugins (deviation manifest).
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
import re
from typing import Any, Callable, Mapping, Sequence

from .bpe_se import VisibilityArm
from .executor_state import (
    EDIT_TOOLS,
    MAX_FAILING_LISTED,
    SHELL_TOOLS,
    ExecutorSession,
    configured_openjml_bins,
    source_state,
)
from .profiles import Profile, SessionSettings
from .records import SignalStatus

TRUSTED_CHECK_KINDS = frozenset({"compile", "module_tests", "targeted_test", "openjml_esc", "command"})
MAX_REQUIRED_CHECKS = 4
MAX_CONTINUATIONS_ALLOWED = 2
_MAVEN_CHECKS = frozenset({"compile", "module_tests", "targeted_test"})
TASK_KIND_CHECKS: Mapping[str, frozenset[str]] = {
    "maven": _MAVEN_CHECKS,
    "composed_maven": _MAVEN_CHECKS,
    "logprof": _MAVEN_CHECKS,
    "vek_openjml": _MAVEN_CHECKS | {"openjml_esc"},
    "frontier_jml": frozenset({"openjml_esc"}),  # JML1: script task whose public check is OpenJML ESC
    "frontier_script": frozenset(),  # JVM1, CON1: run.sh graders are not kernel-trusted checks
    "command": frozenset({"command"}),  # generic tasks: the task's public checks, run by the kernel
}
DELIVERED_C10_REL = Path(".evoh") / "policies" / "c10_work.json"
_TARGET_RE = re.compile(r"^[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*$")
_CHECK_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
# `command` checks: `(target) -> (status, detail)`, the kernel running the task's public check(s) on the final workspace.
CommandRunner = Callable[[str], tuple[SignalStatus, Mapping[str, Any]]]
# Tools that cannot change the workspace (everything else, unless replayed exactly, makes Belief stale).
READ_ONLY_TOOLS = frozenset({
    "read", "view", "grep", "glob", "list", "ls", "webfetch", "websearch", "todoread", "todowrite", "skill", "question",
    "evoh_track", "evoh_commit", "evoh_recall", "evoh_note", "evoh_rlm_query", "evoh_program", "codesearch",
})
SUBAGENT_TOOLS = frozenset({"task", "agent", "subagent"})


@dataclass(frozen=True)
class RequiredCheck:
    kind: str  # "compile" | "module_tests" | "targeted_test" | "openjml_esc" | "command"
    target: str = ""  # test class for `targeted_test`; public check name for `command` ("" = every mandatory one)


def trusted_command(check: RequiredCheck, *, module: str | None = None, commands: Mapping[str, str] | None = None) -> str:
    """The fixed command the kernel recognizes for a check kind (shown in continuation prompts); for `command`, the
    task's public check command(s) from `commands` (name -> command)."""
    if check.kind == "command":
        cmds = dict(commands or {})
        picked = [cmds[check.target]] if check.target in cmds else list(cmds.values()) if not check.target else []
        return " && ".join(picked) if picked else "(the task's public checks)"
    pl = f" -pl {module}" if module else ""
    if check.kind == "compile":
        return f"mvn -o -q{pl} test-compile"
    if check.kind == "module_tests":
        return f"mvn -o -q{pl} test"
    if check.kind == "targeted_test":
        return f"mvn -o -q{pl} test -Dtest={check.target}"
    if check.kind == "openjml_esc":
        bins = configured_openjml_bins()
        return f"{bins[0] if bins else 'openjml'} --esc --progress <changed .java files>"
    return "(no trusted command)"


@dataclass(frozen=True)
class C10Policy:
    required_checks: tuple[RequiredCheck, ...] = (
        RequiredCheck("compile"),
        RequiredCheck("module_tests"),
    )
    max_continuations: int = 1  # configurable up to 2

    @classmethod
    def from_dict(cls, doc: Mapping[str, Any], *, task_kind: str | None = None) -> "C10Policy":
        errs = validate_c10_policy(doc, task_kind=task_kind)
        if errs:
            raise ValueError("invalid C10 policy: " + "; ".join(errs))
        checks = tuple(
            RequiredCheck(kind=str(c["kind"]), target=str(c.get("target") or ""))
            for c in (doc.get("required_checks") or ())
        )
        return cls(required_checks=checks, max_continuations=int(doc.get("max_continuations", 1)))

    def to_dict(self) -> dict[str, Any]:
        return {"required_checks": [asdict(c) for c in self.required_checks], "max_continuations": self.max_continuations}


def validate_c10_policy(doc: Mapping[str, Any], *, task_kind: str | None = None) -> list[str]:
    """Reject commands, unknown or inapplicable kinds, too many checks, malformed targets, unbounded continuations."""
    errors: list[str] = []
    if not isinstance(doc, Mapping):
        return ["C10 policy must be a JSON object"]
    if "command" in doc or "shell" in doc:
        errors.append("C10 forbids arbitrary shell commands; use trusted kernel-defined check kinds only")
    raw_checks = doc.get("required_checks")
    if not isinstance(raw_checks, list):
        errors.append("C10 `required_checks` must be a list")
        return errors
    if len(raw_checks) > MAX_REQUIRED_CHECKS:
        errors.append(f"C10 allows at most {MAX_REQUIRED_CHECKS} required checks, got {len(raw_checks)}")
    applicable: frozenset[str] | None = None
    if task_kind is not None:
        if task_kind not in TASK_KIND_CHECKS:
            errors.append(f"C10 unknown task kind {task_kind!r}; known: {sorted(TASK_KIND_CHECKS)}")
            applicable = frozenset()
        else:
            applicable = TASK_KIND_CHECKS[task_kind]
    for idx, item in enumerate(raw_checks):
        if not isinstance(item, Mapping):
            errors.append(f"C10 required_checks[{idx}] must be an object")
            continue
        if "command" in item or "script" in item:
            errors.append(f"C10 required_checks[{idx}] cannot specify arbitrary command/script")
        kind = str(item.get("kind") or "")
        if kind not in TRUSTED_CHECK_KINDS:
            errors.append(f"C10 untrusted check kind {kind!r}; allowed: {sorted(TRUSTED_CHECK_KINDS)}")
        elif applicable is not None and kind not in applicable:
            errors.append(f"C10 check kind {kind!r} does not apply to task kind {task_kind!r} (applicable: {sorted(applicable)})")
        target = str(item.get("target") or "").strip()
        if kind == "targeted_test" and not target:
            errors.append(f"C10 required_checks[{idx}] `targeted_test` requires a non-empty `target` class name")
        elif kind == "targeted_test" and not _TARGET_RE.match(target):
            errors.append(f"C10 required_checks[{idx}] target {target!r} is not a Java class name")
        elif kind == "command" and target and not _CHECK_NAME_RE.match(target):
            errors.append(f"C10 required_checks[{idx}] target {target!r} is not a public check name")
    mc = doc.get("max_continuations", 1)
    if not isinstance(mc, int) or isinstance(mc, bool) or mc < 0 or mc > MAX_CONTINUATIONS_ALLOWED:
        errors.append(f"C10 `max_continuations` must be an int in 0..{MAX_CONTINUATIONS_ALLOWED}, got {mc!r}")
    return errors


def load_c10_policy(workspace: Path, *, task_kind: str | None = None) -> tuple[C10Policy | None, list[str]]:
    """The delivered `.evoh/policies/c10_work.json` (None when absent or invalid; errors explain why)."""
    path = Path(workspace) / DELIVERED_C10_REL
    if not path.is_file():
        return None, []
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return None, [f"c10_work.json unreadable: {exc}"]
    errs = validate_c10_policy(doc, task_kind=task_kind)
    if errs:
        return None, errs
    return C10Policy.from_dict(doc, task_kind=task_kind), []


@dataclass(frozen=True)
class C10Outcome:
    decision: str  # "accept" | "continue" | "invalid_delivery"
    continuations_used: int
    max_continuations: int
    unmet_checks: tuple[str, ...]
    deliverable_still_scored: bool = True
    incomplete_flag: bool = False
    continuation_prompt: str = ""
    rejected_checks: tuple[str, ...] = ()
    check_states: tuple[Mapping[str, Any], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def render_continuation_prompt(unmet: Sequence[str], policy: C10Policy, *, attempt: int, module: str | None = None,
                               known_failures: Sequence[str] = (), commands: Mapping[str, str] | None = None) -> str:
    """The bounded-revision message (format documented in the module docstring)."""
    why = {"not_run": "not run yet", "stale": "stale: the workspace changed after the last run",
           "failed": "failing", "inconclusive": "inconclusive (no trustworthy result)"}
    lines = [f"EvoH required checks (bounded revision {attempt} of {policy.max_continuations}). Before this work can be "
             "accepted, these checks must be current and passing on the final workspace:"]
    for u in unmet:
        name, _, status = u.rpartition(":")
        if name in ("pending_tools", "active_subagents"):
            lines.append(f"- {name.replace('_', ' ')}: {status} still running")
        else:
            lines.append(f"- {name}: {why.get(status, status)}")
    lines.append("Run them with the trusted commands below from the workspace root, fix any failure, and finish again. "
                 "Wait for running tools and background subagents to finish first. If a check cannot pass, say so plainly: "
                 "the deliverable is still scored but flagged incomplete.")
    for c in policy.required_checks:
        lines.append(f"  {trusted_command(c, module=module, commands=commands)}")
    if known_failures and any(u.split(":")[0] in ("module_tests", "targeted_test") or u.startswith("targeted_test(") for u in unmet):
        shown = ", ".join(known_failures[:8]) + (" …" if len(known_failures) > 8 else "")
        lines.append(f"Tests that already fail on the start state do not count against these checks: {shown}.")
    return "\n".join(lines)


def _test_key(name: str) -> tuple[str, str] | None:
    """(simple class, method) of a test id: `pkg.Class#method`, `pkg.Class.method` or `Class.method[param]`."""
    name = str(name).strip()
    cls, sep, meth = name.rpartition("#") if "#" in name else name.rpartition(".")
    meth = meth.split("[")[0].split("(")[0]
    cls = cls.rsplit(".", 1)[-1].split("$")[0]
    return (cls, meth) if sep and cls and meth else None


_FAILURE_COUNT = re.compile(r"^(\d+) of \d+ failed")


class C10LifecycleController:
    """Evaluates `finish_requested` against trusted, fresh, covering Belief and enforces bounded revision.

    Test checks are judged like T0: relative to the pristine start state. A test run whose failures are
    all failures of the start state (`baseline_failing`, from the kernel's T0 baseline) introduces no new
    failure and counts as passing; this requires every failure to be listed by name.
    """

    def __init__(self, policy: C10Policy, *, task_kind: str | None = None, module: str | None = None,
                 baseline_failing: Sequence[str] | None = None, command_runner: CommandRunner | None = None,
                 command_checks: Mapping[str, str] | None = None) -> None:
        self.policy = policy
        self.command_runner = command_runner
        self.command_checks = dict(command_checks or {})
        self.task_kind = task_kind
        self.module = module
        self.baseline_failing = frozenset(k for k in map(_test_key, baseline_failing or ()) if k)
        self.continuations_used = 0
        self.history: list[C10Outcome] = []

    def applicable_checks(self) -> tuple[tuple[RequiredCheck, ...], tuple[str, ...]]:
        if self.task_kind is None:
            return self.policy.required_checks, ()
        allowed = TASK_KIND_CHECKS.get(self.task_kind, frozenset())
        keep = tuple(c for c in self.policy.required_checks if c.kind in allowed)
        rejected = tuple(f"{c.kind}: not applicable to task kind {self.task_kind}" for c in self.policy.required_checks
                         if c.kind not in allowed)
        return keep, rejected

    def _check_one(self, session: ExecutorSession, check: RequiredCheck, state_fp: str) -> tuple[str | None, dict[str, Any]]:
        """(None if current, passing and trusted else `kind:status`, state row)."""
        if check.kind == "compile":
            st, ent = session.trusted_status("compile", state=state_fp)
        elif check.kind == "module_tests":
            st, ent = session.trusted_status("tests", min_scope="module", module=self.module, state=state_fp)
        elif check.kind == "targeted_test":
            st, ent = session.trusted_status("tests", min_scope="targeted", module=self.module, target=check.target, state=state_fp)
        elif check.kind == "openjml_esc":
            st, ent = session.trusted_status("openjml", state=state_fp)
        elif check.kind == "command":
            # Kernel-run, on the final workspace: current by construction.
            if self.command_runner is None:
                st, detail = SignalStatus.INCONCLUSIVE, {"error": "no public checks to run for this task"}
            else:
                st, detail = self.command_runner(check.target)
            row = {"kind": check.kind, "target": check.target, "status": st.value, "entry": None, "scope": "kernel-run",
                   "command": trusted_command(check, commands=self.command_checks)[:200], "detail": dict(detail)}
            if st == SignalStatus.PASSED:
                return None, row
            return f"command({check.target}):{st.value}" if check.target else f"command:{st.value}", row
        else:
            return f"unknown:{check.kind}", {"kind": check.kind, "status": "unknown"}
        row = {"kind": check.kind, "target": check.target, "status": st.value,
               "entry": ent.entry_id if ent else None, "scope": ent.observation.scope if ent else None,
               "command": ent.observation.command[:200] if ent else None}
        if st == SignalStatus.PASSED:
            return None, row
        if st == SignalStatus.FAILED and check.kind in ("module_tests", "targeted_test") and ent is not None:
            known = self._only_baseline_failures(ent.observation)
            if known:
                row.update(status="passed", baseline_failures_only=known)
                return None, row
        label = f"targeted_test({check.target})" if check.kind == "targeted_test" else check.kind
        return f"{label}:{st.value}", row

    def _only_baseline_failures(self, obs: Any) -> list[str]:
        """The run's failing tests when ALL of them already fail on the start state, else []."""
        if not self.baseline_failing:
            return []
        failing = {k for k in map(_test_key, getattr(obs, "failing", ()) or ()) if k}
        if not failing or not failing <= self.baseline_failing:
            return []
        m = _FAILURE_COUNT.match(str(getattr(obs, "summary", "") or ""))
        count = int(m.group(1)) if m else None
        if count is None and len(getattr(obs, "failing", ())) >= MAX_FAILING_LISTED:
            return []  # the listing may be truncated: some failures may be unnamed
        if count is not None and count > len(failing):
            return []
        return sorted(f"{c}.{m_}" for c, m_ in failing)

    def on_finish_requested(
        self,
        session: ExecutorSession,
        *,
        pending_tools: int = 0,
        active_subagents: int = 0,
    ) -> C10Outcome:
        """Evaluate required checks on `finish_requested`."""
        unmet: list[str] = []
        if pending_tools > 0:
            unmet.append(f"pending_tools:{pending_tools}")
        if active_subagents > 0:
            unmet.append(f"active_subagents:{active_subagents}")
        checks, rejected = self.applicable_checks()
        state_fp = session.current_state()
        rows: list[dict[str, Any]] = []
        for chk in checks:
            reason, row = self._check_one(session, chk, state_fp)
            rows.append(row)
            if reason is not None:
                unmet.append(reason)

        common = {"max_continuations": self.policy.max_continuations, "rejected_checks": rejected, "check_states": tuple(rows)}
        if not unmet:
            out = C10Outcome(decision="accept", continuations_used=self.continuations_used, unmet_checks=(), **common)
        elif self.continuations_used < self.policy.max_continuations:
            self.continuations_used += 1
            out = C10Outcome(decision="continue", continuations_used=self.continuations_used, unmet_checks=tuple(unmet),
                             continuation_prompt=render_continuation_prompt(
                                 unmet, self.policy, attempt=self.continuations_used, module=self.module,
                                 known_failures=sorted(f"{c}.{m}" for c, m in self.baseline_failing),
                                 commands=self.command_checks), **common)
        else:
            out = C10Outcome(decision="invalid_delivery", continuations_used=self.continuations_used, unmet_checks=tuple(unmet),
                             incomplete_flag=True, **common)
        self.history.append(out)
        return out


# --------------------------------------------------------------------------------------------------
# Kernel side: decide from the executor's recorded tool events
# --------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class C10Decision:
    decision: str  # "accept" | "continue" | "invalid_delivery"
    continuation_prompt: str
    unmet_checks: tuple[str, ...]
    continuations_used: int
    max_continuations: int
    pending_tools: int
    active_subagents: int
    rejected_checks: tuple[str, ...]
    check_states: tuple[Mapping[str, Any], ...]
    replay: Mapping[str, Any] = field(default_factory=dict)
    deliverable_still_scored: bool = True
    incomplete_flag: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _call_times(raw: Any) -> tuple[float | None, float | None]:
    """(start, end) epoch seconds from an OpenCode tool state's `time` ({start, end} in ms)."""
    if not isinstance(raw, Mapping):
        return None, None
    vals = []
    for key in ("start", "end"):
        v = raw.get(key)
        vals.append(float(v) / 1000.0 if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else None)
    return vals[0], vals[1]


def normalize_tool_events(trace_events: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Tool-call records `{tool, status, input, output, metadata, call_id, started_at, ended_at}` from OpenCode
    `stdout.jsonl` rows (`{"type": "tool_use", "part": ...}`) or from records already in that shape. Later rows
    for the same call id replace earlier ones (a tool seen `running` and then `completed` counts once). The
    call's start and end (epoch seconds) come from the tool state's `time`; None when not recorded."""
    out: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for i, e in enumerate(trace_events):
        if not isinstance(e, Mapping):
            continue
        if e.get("type") == "tool_use" or (isinstance(e.get("part"), Mapping) and e["part"].get("type") == "tool"):
            p = e.get("part") or {}
            st = p.get("state") or {}
            started, ended = _call_times(st.get("time"))
            rec = {"tool": str(p.get("tool") or ""), "status": str(st.get("status") or ""), "input": st.get("input") or {},
                   "output": str(st.get("output") or ""), "metadata": st.get("metadata") or {},
                   "call_id": str(p.get("callID") or p.get("id") or f"#{i}"), "started_at": started, "ended_at": ended}
        elif "part" in e:
            continue  # step_start / text / reasoning / step_finish rows are not tool calls
        elif "tool" in e:
            started, ended = _call_times(e.get("time"))
            rec = {"tool": str(e.get("tool") or ""), "status": str(e.get("status") or "completed"),
                   "input": e.get("input") if isinstance(e.get("input"), Mapping) else {},
                   "output": str(e.get("output") or e.get("output_preview") or ""),
                   "metadata": e.get("metadata") if isinstance(e.get("metadata"), Mapping) else {},
                   "call_id": str(e.get("call_id") or e.get("callID") or e.get("event_id") or f"#{i}"),
                   "started_at": started, "ended_at": ended}
        else:
            continue
        if rec["call_id"] not in out:
            order.append(rec["call_id"])
        out[rec["call_id"]] = rec
    return [out[c] for c in order]


def evaluate_finish_from_trace(
    trace_events: Sequence[Mapping[str, Any]],
    policy: C10Policy,
    *,
    task_kind: str,
    state_fn: Callable[[Path], str] | None = None,
    workspace: Path | None = None,
    recorded_root: str | None = None,
    prior_continuations: int = 0,
    module: str | None = None,
    openjml_bins: Sequence[str] | None = None,
    baseline_failing: Sequence[str] | None = None,
    command_runner: CommandRunner | None = None,
    command_checks: Mapping[str, str] | None = None,
) -> C10Decision:
    """Kernel-side C10 finish decision from the executor's tool events (B-6).

    The events are replayed, in order, into an `ExecutorSession` with the production recognizers,
    so Belief means the same thing as in the live sidecar. Freshness:

    - with `workspace` (a scratch copy of the task start state), edits are re-applied to it
      (`belief_check.apply_step`) and `state_fn` (default `source_state`) fingerprints it;
    - without it, the state is an edit epoch: every edit, file-writing shell command, Code Mode or
      unknown tool, and every subagent run advances it, so earlier results become stale;
    - in both modes, a step that cannot be reproduced exactly also advances the epoch (fail closed).

    `recorded_root` is the workspace path the executor ran in (shell `workdir`/`cd` inside it count
    as inside the workspace). Tools not `completed`/`error` are pending; `task` (subagent) calls not
    completed are active background subagents; both block acceptance. `prior_continuations` is how
    many continuation prompts the runner already sent for this run; when they are used up, unmet
    checks give `invalid_delivery`. `command` checks (command tasks) are run by `command_runner` on the final
    workspace instead of being read from Belief. Each shell call's recorded start and end times are passed on,
    so a quiet Maven test run in an existing workspace counts the JUnit reports it wrote (S1); without them, or
    when the workspace is gone, a clean exit 0 counts only when every argument was understood.
    """
    from .belief_check import _SHELL_WRITES, Step, apply_step  # read-only reuse of the replay helpers

    records = normalize_tool_events(trace_events)
    opaque = [0]
    edits = [0]
    if workspace is not None:
        ws = Path(workspace)
        fp_fn = state_fn or (lambda r: source_state(r, hash_since_ns=0))  # content-hashed: same-size edits count
        sess_state = lambda _r: f"{fp_fn(ws)}|x{opaque[0]}"  # noqa: E731
        root = ws
    else:
        if state_fn is not None:
            raise ValueError("state_fn needs a workspace to fingerprint")
        sess_state = lambda _r: f"e{edits[0]}|x{opaque[0]}"  # noqa: E731
        root = Path(recorded_root) if recorded_root else Path("/nonexistent/evoh-replay-root")
    sess = ExecutorSession(
        session_id="c10-replay",
        root=root,
        settings=SessionSettings(Profile.VIEWS, False, VisibilityArm.HYBRID, forced=True),
        state_fn=sess_state,
        root_aliases=[recorded_root] if recorded_root else (),
        openjml_bins=openjml_bins,
    )
    pending = 0
    subagents = 0
    unreproduced: list[str] = []
    shell_calls = 0
    for i, r in enumerate(records):
        tool = r["tool"]
        name = tool.split(".")[-1].lower()
        status = r["status"]
        if status not in ("completed", "error"):
            if name in SUBAGENT_TOOLS:
                subagents += 1
            else:
                pending += 1
            continue
        if status == "error" and name not in SHELL_TOOLS:
            continue
        if name in EDIT_TOOLS or name in ("patch", "apply_patch"):
            if workspace is not None:
                ok, _touched = apply_step(Path(workspace), Step(i, tool, status, r["input"], r["output"], r["metadata"]),
                                          recorded_root or str(workspace))
                if not ok:
                    opaque[0] += 1
                    unreproduced.append(f"{i}:{name}")
            else:
                edits[0] += 1
            sess.observe_tool(tool=tool, status=status, tool_input=r["input"], output=r["output"], metadata=r["metadata"])
        elif name in SHELL_TOOLS:
            shell_calls += 1
            cmd = str((r["input"] or {}).get("command") or "")
            sess.observe_tool(tool=tool, status="completed", tool_input=r["input"], output=r["output"], metadata=r["metadata"],
                              started_at=r.get("started_at"), ended_at=r.get("ended_at"))
            if _SHELL_WRITES.search(cmd):
                opaque[0] += 1  # written after (or while) checking: earlier results in this command are stale too
                unreproduced.append(f"{i}:shell-write")
        elif name in READ_ONLY_TOOLS:
            continue
        else:  # Code Mode `execute`, subagents and unknown tools may change files
            opaque[0] += 1
            unreproduced.append(f"{i}:{name}")
    ctrl = C10LifecycleController(policy, task_kind=task_kind, module=module, baseline_failing=baseline_failing,
                                  command_runner=command_runner, command_checks=command_checks)
    ctrl.continuations_used = max(0, int(prior_continuations))
    out = ctrl.on_finish_requested(sess, pending_tools=pending, active_subagents=subagents)
    return C10Decision(
        decision=out.decision,
        continuation_prompt=out.continuation_prompt,
        unmet_checks=out.unmet_checks,
        continuations_used=out.continuations_used,
        max_continuations=out.max_continuations,
        pending_tools=pending,
        active_subagents=subagents,
        rejected_checks=out.rejected_checks,
        check_states=out.check_states,
        replay={"tool_calls": len(records), "shell_calls": shell_calls, "edits": edits[0], "opaque_steps": unreproduced[:20],
                "mode": "workspace" if workspace is not None else "edit-epoch"},
        deliverable_still_scored=True,
        incomplete_flag=out.incomplete_flag,
    )

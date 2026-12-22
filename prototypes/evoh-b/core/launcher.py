"""Real Java `ExecutorLauncher` connecting `PreparedJavaTask` -> OpenCode v2.4.4 -> Maven T0 v2 -> Hidden Eval (Phase 1).

Eliminates synthetic `RunView` lambdas on the Stage 2 path:
1. Materializes a **fresh isolated workspace directory** per rollout at
   `<workspace_root>/w<sha256(run_id)[:10]>` (no task id or commit SHA in any path the executor
   sees; also eliminates the OpenCode `AGENTS.md` file-watcher caching race E1). OpenCode state and
   the executor's private Maven repository live next to it; `executor_env.json` in the run dir
   records all of these paths for audit.
2. Records pristine file contents for anti-gaming forbidden-edit checks (`detect_forbidden_edits`).
3. Applies the candidate harness (`apply_install_to_workspace`) reversibly.
4. Runs `run_episode` against a dedicated OpenCode v2.4.4 gateway with unattended permission
   monitoring, `EXECUTOR_PROTECTED_PERMISSIONS`, and an offline Maven environment (`JAVA_HOME`,
   pinned `PATH`, `MAVEN_ARGS` with a per-run private repository + read-only answer-free tail).
5. Computes the per-task pristine T0 baseline once (cached on disk) and runs the fixed
   `JavaAssessmentProtocol` v2 on temporary copies (never in the executor workspace).
6. Optionally runs `evaluate_hidden_reference_tests` in a separate isolated copy (stored only in
   `hidden_signals_by_run`, strictly separated from T0/executor/improver paths).
7. Captures the `git diff` deliverable (including new files), renders the full trajectory with stable
   `ev:` IDs, and returns a fully populated `RunView` (incl. `t0_checks_md`, `t0_regressions`,
   `candidate_tests_status`, `changed_files`).

TaskSpec tasks (command, VEK, frontier) use the same episode with `adapter` (`core.task_adapters`) supplying steps
4–6 (executor environment, T0 baseline and assessment, hidden evaluation) and the C10 context.
"""
from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
from typing import Any, Callable, Mapping, Sequence

from .artifacts import HARDENED_GIT_ARGS, WORKSPACE_PATCH, hardened_git_env, sanitize_git_dir
from .config import ModelRef
from .gateway import (
    DEFAULT_OPENCODE_BIN,
    DEFAULT_PLUGIN_DIR,
    EXECUTOR_PROTECTED_PERMISSIONS,
    GatewayClient,
    OpenCodeGatewayService,
    run_episode,
)
from .ledger import BudgetLedger
from .projection import ProjectedTrace, render_trajectory
from .records import SignalRecord, SplitKind
from .signals import (
    DEFAULT_ASSESSMENT_TOML,
    AssessmentOutcome,
    JavaBaseline,
    build_java_assessment_protocol,
    compute_java_baseline,
    copy_workspace,
    java_maven_settings,
    load_assessment_protocol_config,
    snapshot_text_files,
)
from .substrate_v2 import (
    RELOCATED_SCRIPTS_DIR,
    Install,
    RunView,
    apply_install_to_workspace,
    script_collisions,
    strip_install_from_workspace,
)
from .tasks import (
    JavaToolchain,
    PreparedJavaTask,
    discover_java_toolchain,
    evaluate_hidden_reference_tests,
)

def _git(workspace: Path, *args: str, text: bool = False) -> subprocess.CompletedProcess:
    """Host git in the executor-writable workspace, hardened (`artifacts.sanitize_git_dir` ran first)."""
    return subprocess.run(["git", *HARDENED_GIT_ARGS, "-C", str(workspace), *args], capture_output=True, text=text,
                          env=hardened_git_env(workspace))


# Never part of a deliverable: EvoH's kernel-owned delivery directory and OpenCode's configuration directory.
ALWAYS_EXCLUDED_DIRS = (".evoh", ".opencode")
MAX_EXCLUDED_LISTED = 200
# The repository-local ignore pattern that hides `.evoh/` from git in an executor workspace (decision 2d).
EVOH_GIT_EXCLUDE = "/.evoh/"


def exclude_evoh_from_git(workspace: Path) -> bool:
    """Hide the kernel's `.evoh/` delivery directory from git in an executor workspace (pre-Stage-B decision 2d: it
    showed as untracked, and the executor opened it): append `/.evoh/` to `.git/info/exclude`, the repository-local
    ignore file, once; the tracked `.gitignore` is never touched. Only `git status`, `git add` and listings with
    `--exclude-standard` change: the deliverable diff already leaves `.evoh/` out by pathspec, and
    `excluded_workspace_changes` lists untracked files without the standard excludes, so both read the same paths as
    before. False (nothing written) without `.evoh/` or without a plain `.git` directory."""
    ws = Path(workspace)
    git = ws / ".git"
    if not (ws / ".evoh").is_dir() or git.is_symlink() or not git.is_dir():
        return False
    info = git / "info"
    if info.is_symlink() or (info.exists() and not info.is_dir()):
        info.unlink()
    info.mkdir(exist_ok=True)
    exclude = info / "exclude"
    if exclude.is_symlink():
        exclude.unlink()
    text = exclude.read_text(encoding="utf-8", errors="replace") if exclude.is_file() else ""
    if EVOH_GIT_EXCLUDE not in (ln.strip() for ln in text.splitlines()):
        exclude.write_text(text + ("\n" if text and not text.endswith("\n") else "") + EVOH_GIT_EXCLUDE + "\n", encoding="utf-8")
    return True


def _test_classes_of_files(paths: Sequence[str]) -> set[str]:
    """`pkg.Class` of each `.../src/test/java/pkg/Class.java` path."""
    out: set[str] = set()
    for p in paths:
        s = str(p).replace("\\", "/")
        if s.endswith(".java") and "src/test/java/" in s:
            out.add(s.split("src/test/java/", 1)[1][: -len(".java")].replace("/", "."))
    return out


def _hidden_test_ids(task: Any) -> set[str]:
    """A task's hidden (fail-to-pass) test ids, from its real fields: `validation_summary["hidden_failing_tests"]`
    (a list; a per-constituent map in early composites) and a `hidden_failing_tests` field where a task view has one."""
    vs = getattr(task, "validation_summary", None)
    out: set[str] = set()
    for raw in ((vs or {}).get("hidden_failing_tests") if isinstance(vs, Mapping) else None, getattr(task, "hidden_failing_tests", None)):
        if isinstance(raw, Mapping):
            raw = [t for ts in raw.values() if isinstance(ts, (list, tuple)) for t in ts]
        if isinstance(raw, (list, tuple, set, frozenset)):
            out |= {str(t) for t in raw if str(t).strip()}
    return out


def _visible_test_source(workspace: Path, cls: str) -> str | None:
    """The source of test class `pkg.Class` under a `src/test/java` root of the visible workspace, else None."""
    rel = Path(*cls.split(".")).with_suffix(".java")
    for root in sorted(Path(workspace).glob("**/src/test/java")):
        f = root / rel
        if f.is_file() and not f.is_symlink() and ".evoh" not in f.parts:
            return f.read_text(encoding="utf-8", errors="replace")
    return None


def _ran_hidden_only_test(ran: set[str], task: Any) -> bool:
    """Whether a baseline's run includes a test that exists only in the hidden reference tests: a hidden reference test
    class without a visible source, or a hidden test id whose method no visible test source of its class declares. A
    T0 baseline of the visible start state never does (those tests are not in it); one that did ran the hidden tests."""
    from .signals import outer_class_of_test_id

    ws = getattr(task, "workspace_dir", None)
    if ws is None:
        return False
    classes = {str(c).split("$", 1)[0] for c in getattr(task, "reference_test_classes", ()) or ()}
    classes |= _test_classes_of_files(getattr(task, "reference_test_files", ()) or ())
    ran_classes = {outer_class_of_test_id(t) for t in ran}
    sources: dict[str, str | None] = {}

    def source(cls: str) -> str | None:
        if cls not in sources:
            sources[cls] = _visible_test_source(ws, cls)
        return sources[cls]

    if any(source(c) is None for c in classes & ran_classes):
        return True
    for t in _hidden_test_ids(task) & ran:
        method = re.split(r"[\[(]", t.partition("#")[2], maxsplit=1)[0]
        text = source(outer_class_of_test_id(t))
        if not method or text is None or not re.search(rf"\b{re.escape(method)}\s*\(", text):
            return True
    return False


def visible_start_state_failures(baseline: Any, task: Any) -> list[str] | None:
    """The start state's failing VISIBLE tests, for the C11 triage hook (pre-Stage-B decision 2a), from the pristine T0
    baseline: it runs the module's test suite on `task.workspace_dir`, the very start state the executor's workspace
    is copied from, and a task's hidden reference tests live in `task.hidden_dir`, outside it, so they never run there.
    The set is exactly the failing tests the visible suite ran: it never depends on which tests are hidden (dropping a
    visible failure because its class or id is also a hidden test's would show it as "new" and reveal that). Hidden
    metadata serves only a fail-closed guard that a correct T0 never trips: a baseline whose run includes a test that
    exists only in the hidden reference tests (`_ran_hidden_only_test`) gives None. None also when the baseline cannot
    say (test-compile failed; the suite timed out, did not run or ran no test) or when the set exceeds what the sidecar
    accepts (`c11_hooks.MAX_BASELINE_FAILURES`); None means unknown: every failure counts as new."""
    from .c11_hooks import MAX_BASELINE_FAILURES

    ok = getattr(baseline, "compile_status", None) == "passed" and getattr(baseline, "tests_status", None) in ("passed", "failed")
    if not ok or not getattr(baseline, "tests_run", 0):
        return None
    ran = {str(t) for t in getattr(baseline, "test_ids", ()) or ()}
    if _ran_hidden_only_test(ran, task):
        return None
    failing = sorted({str(t) for t in getattr(baseline, "failing_tests", ()) or () if str(t) in ran})
    return failing if len(failing) <= MAX_BASELINE_FAILURES else None


def deliverable_excludes(written: Mapping[str, Sequence[str]]) -> tuple[str, ...]:
    """Paths left out of `deliverable.diff` and `workspace.patch` (S3): `.evoh/**` and `.opencode/**` always,
    `AGENTS.md` only when the harness delivered it, and only the `scripts/` files the harness delivered (a fix
    to a repository script still counts)."""
    out = list(ALWAYS_EXCLUDED_DIRS)
    if written.get("agents_md"):
        out.append("AGENTS.md")
    out.extend(p for p in written.get("scripts", ()) if not p.startswith(tuple(d + "/" for d in ALWAYS_EXCLUDED_DIRS)))
    return tuple(dict.fromkeys(out))


def _is_excluded(path: str, excluded: Sequence[str]) -> bool:
    return any(path == p or path.startswith(p.rstrip("/") + "/") for p in excluded)


def _intend_to_add_untracked(workspace: Path, delivered_paths: Sequence[str] = ()) -> None:
    """Mark new files as intent-to-add so `git diff` shows them (harness and build dirs excluded)."""
    listed = _git(workspace, "ls-files", "--others", "--exclude-standard", "-z", text=True)
    untracked = [
        p
        for p in listed.stdout.split("\0")
        if p
        and not _is_excluded(p, delivered_paths)
        and "target" not in Path(p).parts
    ]
    if untracked:
        _git(workspace, "add", "-N", "--", *untracked)


def _workspace_git_diff(workspace: Path, *, binary: bool = False, delivered_paths: Sequence[str] = ()) -> str:
    """`git diff` of the executor workspace vs `base`, including new (untracked) files.

    The output is returned unstripped: stripping removes a final empty-line context line and leaves
    the last hunk unapplicable (10 of 126 recorded deliverables were corrupted that way). `binary`
    gives the exact patch that rebuilds the workspace from the task start state. `delivered_paths`
    are excluded (files, or directories with everything below them); `.evoh/` and `.opencode/`
    always are.
    """
    excluded = tuple(dict.fromkeys([*ALWAYS_EXCLUDED_DIRS, *delivered_paths]))
    sanitize_git_dir(workspace)
    _intend_to_add_untracked(workspace, excluded)
    excludes = [f":(top,literal,exclude){p}" for p in sorted(excluded)]
    proc = _git(workspace, "diff", "--no-color", "--no-ext-diff", "--no-textconv", *(["--binary"] if binary else []),
                "--", ".", *excludes)
    return proc.stdout.decode("utf-8", errors="surrogateescape")


def excluded_workspace_changes(workspace: Path, excluded: Sequence[str]) -> tuple[str, ...]:
    """Changed paths (tracked changes and new files) under `excluded`: what the deliverable leaves out."""
    if not excluded:
        return ()
    sanitize_git_dir(workspace)
    specs = [f":(top,literal){p}" for p in sorted(set(excluded))]
    tracked = _git(workspace, "diff", "--name-only", "-z", "--no-renames", "--", *specs, text=True)
    new = _git(workspace, "ls-files", "--others", "-z", "--", *specs, text=True)
    paths = sorted({p for p in (tracked.stdout + new.stdout).split("\0") if p and "node_modules" not in Path(p).parts})
    return tuple(paths[:MAX_EXCLUDED_LISTED]) + ((f"... {len(paths) - MAX_EXCLUDED_LISTED} more",) if len(paths) > MAX_EXCLUDED_LISTED else ())


def _has_enclosing_opencode_dir(path: Path) -> bool:
    cur = Path(path).resolve()
    for parent in (cur, *cur.parents):
        if (parent / ".opencode").is_dir():
            return True
    return False


def ensure_outside_repo_workspace_root(candidate: Path) -> Path:
    """Tier A2: keep executor workspaces outside any repository containing `.opencode/`.

    OpenCode discovers `.opencode/skills` and `steering` by walking up from the workspace directory.
    Placing study workspaces inside the research repository leaks 14 repo skills (~5.2k chars) into
    every system prompt. When `candidate` lies under a `.opencode` ancestor, relocate it to
    `<workspace_root>/<hash>` on disk (`core.paths`: `EVOH_WORKSPACE_ROOT`, `[paths] workspace_root`, else
    `$XDG_DATA_HOME/evoh/ws`); never to `/tmp` unless that is configured explicitly (decision K).
    """
    from .paths import workspace_root

    resolved = Path(candidate).resolve()
    if not _has_enclosing_opencode_dir(resolved):
        return resolved
    base = workspace_root()
    if _has_enclosing_opencode_dir(base):
        raise ValueError(f"the configured workspace root {base} is itself inside a repository with .opencode/; "
                         "set [paths] workspace_root (or EVOH_WORKSPACE_ROOT) outside it")
    digest = hashlib.sha256(str(resolved).encode("utf-8")).hexdigest()[:12]
    return (base / digest).resolve()


def executor_workspace_tag(run_dir: Path | str) -> str:
    """Opaque per-run directory name (`w` + 10 hex of sha256 of the run directory).

    Hashing the run directory rather than the run id keeps arms of one study apart: they reuse run
    ids (`<task>-c1` in both the adapted and code-faithful recursions), and a shared tag made the
    later run delete the earlier run's workspace and gateway state. The name never carries the
    task id or SHA.
    """
    return "w" + hashlib.sha256(str(Path(run_dir).resolve()).encode("utf-8")).hexdigest()[:10]


ReplaySetupFn = Callable[[GatewayClient, str, Install], None]


C10_TREE_PATH = "policies/c10_work.json"
# Defence in depth for the kernel-owned delivery directory (the frozen policy is the authority anyway).
EXECUTOR_EVOH_DELIVERY_DENY: tuple[dict[str, str], ...] = (
    {"action": "edit", "resource": ".evoh/*", "effect": "deny"},
    {"action": "edit", "resource": ".evoh/**", "effect": "deny"},
)


def _merge_episodes(episodes: Sequence[Any], *, run_id: str) -> Any:
    """One episode view over the main episode and its C10 continuations (same session).

    Continuation events are appended to the main `episode/stdout.jsonl` so trajectories, Belief
    replays and editor contexts see the whole run. Usage and cost are summed: each continuation's
    usage is already the DELTA from the session usage at the end of the previous episode
    (`run_episode(usage_baseline=...)`), so the sum is the session's usage, counted once.
    """
    import dataclasses

    from .projection import project_cli_file

    if len(episodes) == 1:
        return episodes[0]
    main = episodes[0]
    path = Path(main.stdout_jsonl)
    with path.open("a", encoding="utf-8") as fh:
        for e in episodes[1:]:
            extra = Path(e.stdout_jsonl)
            if extra.is_file():
                body = extra.read_text(encoding="utf-8", errors="replace")
                fh.write(body if body.endswith("\n") or not body else body + "\n")
    try:
        projection = project_cli_file(path, run_id=run_id)
    except Exception:
        projection = main.projection

    def _sum(attr: str) -> Any:
        vals = [getattr(e, attr) for e in episodes if getattr(e, attr) is not None]
        return sum(vals) if vals else None

    last = episodes[-1]
    extra = {"usage_cumulative": getattr(last, "usage_cumulative", None)} if hasattr(main, "usage_cumulative") else {}
    return dataclasses.replace(
        main,
        projection=projection,
        cost_usd=_sum("cost_usd"),
        input_tokens=_sum("input_tokens"),
        output_tokens=_sum("output_tokens"),
        requests=sum(int(e.requests or 0) for e in episodes),
        wall_seconds=sum(float(e.wall_seconds or 0.0) for e in episodes),
        stop_reason=last.stop_reason,
        exit_code=last.exit_code,
        **extra,
    )


@dataclass
class JavaOpencodeLauncher:
    """Production `ExecutorLauncher` executing real Java tasks in fresh workspaces via OpenCode v2.4.4.

    `wall_timeout_s` (default 1500 s) is the executor wall cap and takes precedence over the
    per-call `timeout` passed by the substrate; set it to None to use the per-call value.
    `visible_test_classes` is kept for API compatibility only: protocol v2 runs the full module
    suite against a cached baseline instead of a visible-test subset.
    """

    task: PreparedJavaTask
    task_brief: str
    model: ModelRef
    ledger: BudgetLedger
    toolchain: JavaToolchain = field(default_factory=discover_java_toolchain)
    plugin_path: Path | None = DEFAULT_PLUGIN_DIR
    plugin_mode: str = "observe"
    opencode_bin: Path = DEFAULT_OPENCODE_BIN
    custom_providers: Mapping[str, Any] | None = None
    allow_subagents: bool = False
    seed_copilot: bool = False
    visible_test_classes: tuple[str, ...] = ()
    replayed: bool = False
    replay_setup_fn: ReplaySetupFn | None = None
    split: SplitKind | None = None
    evaluate_hidden: bool = False
    step_cap: int = 128
    wall_timeout_s: int | None = 1500
    workspace_root: Path | None = None
    baseline_cache_dir: Path | None = None
    hidden_log_dir: Path | None = None
    assessment_config_path: Path = DEFAULT_ASSESSMENT_TOML
    extra_permissions: Sequence[Mapping[str, str]] = EXECUTOR_PROTECTED_PERMISSIONS
    # P-track executor features (profile, arm, experience snapshot); empty keeps the stock executor.
    # A callable receives the run directory so per-run values (data root) stay inside the run.
    plugin_options_extra: Mapping[str, Any] | Callable[[Path], Mapping[str, Any]] | None = None
    config_extra: Mapping[str, Any] | None = None
    # evoh-b per-run executor settings (visibility arm, programs): called with (run_dir, install) and
    # merged over `plugin_options_extra`; the returned mapping is recorded on `RunView.executor_settings`.
    executor_settings_fn: Callable[[Path, Install], Mapping[str, Any]] | None = None
    # Harness2 JobBench adapter: up to N attempts when an episode delivers no change.
    max_attempts_on_non_delivery: int = 1
    # C10 bounded revision (main arm): replay the run's tool events against the delivered
    # `.evoh/policies/c10_work.json` and send at most `max_continuations` continuation prompts.
    c10_enabled: bool = False
    task_kind: str = "maven"
    thinking: bool = True
    # H2 budget broker: per-run executor-side sub-call budget (`sidecar.SubcallBudget`; None = its
    # defaults). With plugin features on, one `sidecar_envelope` reservation holding it is taken from
    # `ledger` before every run and passed to the sidecar as the forced setting `subcall_envelope`.
    subcall_budget: Any = None
    # Launcher seam (`core.task_adapters.SpecLaunchAdapter`): the task-kind parts of a rollout for TaskSpec tasks
    # (command, VEK, frontier): executor environment, T0 baseline and assessment, hidden evaluation, C10 context.
    # None: the Maven path below (assessment protocol v2 and hidden reference tests), unchanged.
    adapter: Any = None
    # Recorded artifacts for downstream B1/B2/B3 & hidden evaluation (strictly separated by evidence class)
    signals_by_run: dict[str, tuple[SignalRecord, ...]] = field(default_factory=dict)
    traces_by_run: dict[str, ProjectedTrace] = field(default_factory=dict)
    hidden_signals_by_run: dict[str, SignalRecord] = field(default_factory=dict)
    workspaces_by_run: dict[str, Path] = field(default_factory=dict)
    assessments_by_run: dict[str, AssessmentOutcome] = field(default_factory=dict)
    _baseline: JavaBaseline | None = field(default=None, init=False, repr=False)
    _baseline_lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    def for_code_faithful_arm(self, limits: Mapping[str, Any]) -> "JavaOpencodeLauncher":
        """This task's launcher with one named upstream adapter's limits and no evoh-b adaptations.

        Used by `H2-code-faithful-on-OpenCode-V2` (Tier C): the step cap, wall limit and attempts on
        non-delivery come from `limits` (`recursion_v2.JOBBENCH_ADAPTER_LIMITS`); C10, visibility
        settings and programs are off; subagents are on. Result maps (signals, traces, hidden
        signals, workspaces) are shared, so one substrate can read runs of either launcher.
        """
        step = limits.get("step_cap") or limits.get("step_cap_emulated_as") or self.step_cap
        return dataclasses.replace(
            self,
            step_cap=int(step),
            wall_timeout_s=int(limits.get("wall_timeout_s") or self.wall_timeout_s or 2400),
            max_attempts_on_non_delivery=int(limits.get("max_attempts_on_non_delivery") or 1),
            c10_enabled=False,
            executor_settings_fn=None,
            allow_subagents=True,
        )

    def baseline_cache(self) -> Path:
        """`baseline_cache_dir`, else `<bundle>/t0_baseline` if writable, else a cache under the on-disk `tmp_root`."""
        if self.baseline_cache_dir is not None:
            return Path(self.baseline_cache_dir)
        bundle = Path(self.task.bundle_dir)
        if bundle.is_dir() and os.access(bundle, os.W_OK):
            return bundle / "t0_baseline"
        from .paths import tmp_root

        return tmp_root() / "evoh-t0-baselines" / self.task.task_id

    def hidden_logs_dir(self) -> Path | None:
        """Hidden-eval logs live next to the hidden patch (`<bundle>/hidden_eval_logs`), never in run dirs."""
        if self.hidden_log_dir is not None:
            return Path(self.hidden_log_dir)
        bundle = Path(self.task.bundle_dir)
        return bundle / "hidden_eval_logs" if bundle.is_dir() and os.access(bundle, os.W_OK) else None

    def ensure_baseline(self) -> JavaBaseline:
        """Compute the pristine T0 baseline once per task (disk-cached by source fingerprint + protocol)."""
        with self._baseline_lock:
            if self._baseline is None and getattr(self, "adapter", None) is not None:
                self._baseline = self.adapter.ensure_baseline(self)
            if self._baseline is None:
                cfg = load_assessment_protocol_config(self.assessment_config_path)
                settings = java_maven_settings(
                    mvn_bin=self.toolchain.mvn_bin,
                    java_home=self.toolchain.java_home,
                    m2_repo=self.toolchain.m2_repo,
                    module=self.task.maven_module,
                    config=cfg,
                )
                cache = self.baseline_cache()
                self._baseline = compute_java_baseline(
                    self.task.workspace_dir,
                    settings,
                    cache_dir=cache,
                    config=cfg,
                    log_dir=cache / f"logs-{self.task.task_id}",
                )
            return self._baseline

    def executor_env(self, m2_dir: Path) -> dict[str, str]:
        """Offline Maven environment for the executor's own `mvn` calls (pinned JDK 21 + Maven first), with
        temporary files on disk (`TMPDIR` = the configured `tmp_root`, decision K)."""
        if getattr(self, "adapter", None) is not None:
            return self.adapter.executor_env(self, m2_dir)
        from .paths import tmp_root

        tc = self.toolchain
        tmp = tmp_root()
        tmp.mkdir(parents=True, exist_ok=True)
        return {
            "JAVA_HOME": str(tc.java_home),
            "PATH": f"{tc.mvn_bin.parent}:{tc.java_home / 'bin'}:{os.environ.get('PATH', '/usr/bin:/bin')}",
            "MAVEN_ARGS": tc.executor_maven_args(m2_dir),
            "MAVEN_OPTS": "-Xmx2g",
            "TMPDIR": str(tmp),
        }

    def __call__(
        self,
        task_ref: str,
        install: Install,
        run_id: str,
        run_dir: Path,
        timeout: int,
        round_index: int | None = None,
    ) -> RunView:
        """One executor rollout; retried in a fresh workspace when nothing was delivered and the
        adapter allows more attempts (earlier attempts are kept under `<run_dir>/_attempt<n>/`)."""
        run_dir = Path(run_dir).resolve()
        attempts = max(1, int(self.max_attempts_on_non_delivery))
        rv: RunView | None = None
        for attempt in range(1, attempts + 1):
            if attempt > 1:
                keep = run_dir / f"_attempt{attempt - 1}"
                keep.mkdir(parents=True, exist_ok=True)
                for child in list(run_dir.iterdir()):
                    if child.name.startswith("_attempt"):
                        continue
                    child.rename(keep / child.name)
            rv = self._execute_once(task_ref, install, run_id, run_dir, timeout, round_index=round_index)
            rv = RunView(**{**rv.__dict__, "attempts": attempt})
            if rv.delivered or not rv.ok:
                break
        assert rv is not None
        return rv

    def _execute_once(
        self,
        task_ref: str,
        install: Install,
        run_id: str,
        run_dir: Path,
        timeout: int,
        *,
        round_index: int | None = None,
    ) -> RunView:
        run_dir = Path(run_dir).resolve()
        run_dir.mkdir(parents=True, exist_ok=True)
        raw_ws_root = (Path(self.workspace_root) if self.workspace_root is not None else run_dir.parent.parent / "ws").resolve()
        ws_root = ensure_outside_repo_workspace_root(raw_ws_root)
        tag = executor_workspace_tag(run_dir)
        ws_dir = ws_root / tag
        state_root = ws_root / f"{tag}.state"
        m2_dir = ws_root / f"{tag}.m2"
        for stale in (ws_dir, state_root, m2_dir):
            if stale.exists():
                shutil.rmtree(stale)
        ws_root.mkdir(parents=True, exist_ok=True)
        m2_dir.mkdir(parents=True)
        copy_workspace(self.task.workspace_dir, ws_dir, include_git=True)
        self.workspaces_by_run[run_id] = ws_dir

        baseline_files = snapshot_text_files(ws_dir)
        # C10's authority is the validated tree, frozen BEFORE the executor runs: the delivered
        # `.evoh/policies/c10_work.json` is executor-writable, so it is never read back afterwards.
        frozen_c10 = self._frozen_c10_policy(install)
        # A harness script that would overwrite or write through a repository path is delivered under
        # `.evoh/scripts/` instead (P4-L6), and the relocation is recorded; the repository file stays the task's.
        collisions = script_collisions(install, ws_dir)
        scripts_dir = RELOCATED_SCRIPTS_DIR if collisions else "scripts"
        try:
            written = apply_install_to_workspace(install, ws_dir, scripts_dir=scripts_dir)
        except ValueError as exc:
            (run_dir / "harness_install.json").write_text(json.dumps({"status": "refused", "reason": str(exc),
                                                                      "script_collisions": collisions}) + "\n")
            raise
        # Decision 2d: the kernel's `.evoh/` delivery is not part of the executor's repository view (`git status`).
        git_excluded = exclude_evoh_from_git(ws_dir)
        (run_dir / "harness_install.json").write_text(json.dumps(
            {"status": "applied", "written": written, "git_excluded": [EVOH_GIT_EXCLUDE] if git_excluded else [],
             **({"script_collisions": collisions, "scripts_relocated_to": scripts_dir} if collisions else {})}) + "\n")
        delivered_paths = deliverable_excludes(written)
        permissions = (*self.extra_permissions, *EXECUTOR_EVOH_DELIVERY_DENY)
        if self.adapter is not None and hasattr(self.adapter, "executor_permissions"):
            permissions = self.adapter.executor_permissions(permissions)

        brief_file = run_dir / "task_brief.md"
        brief_file.write_text(self.task_brief, encoding="utf-8")
        wall_s = float(self.wall_timeout_s if self.wall_timeout_s is not None else timeout)
        extra_env = self.executor_env(m2_dir)
        (run_dir / "executor_env.json").write_text(
            json.dumps(
                {
                    "run_id": run_id,
                    "workspace_dir": str(ws_dir),
                    "gateway_state_dir": str(state_root),
                    "maven_local_repo": str(m2_dir),
                    "maven_repo_tail": str(self.toolchain.m2_repo) if self.toolchain is not None else None,
                    "extra_env": extra_env,
                    "extra_permissions": [dict(p) for p in permissions],
                    "wall_timeout_s": wall_s,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )

        base_opts = self.plugin_options_extra(run_dir) if callable(self.plugin_options_extra) else self.plugin_options_extra
        executor_settings: dict[str, Any] = {}
        if self.executor_settings_fn is not None:
            executor_settings = dict(self.executor_settings_fn(run_dir, install) or {})
        plugin_opts = {**dict(base_opts or {}), **executor_settings} or None
        if executor_settings:
            (run_dir / "executor_settings.json").write_text(
                json.dumps(executor_settings, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8"
            )
        # C10 runs for this run (its policy frozen above, C10 on): only then can the C11 finish hook show a result (Q2a).
        self._mark_c10_active(plugin_opts, frozen_c10)
        self._mark_hooks_settings(plugin_opts, install, wall_s=wall_s,
                                  baseline_failing=self._hook_start_state_failures(plugin_opts, install))
        # Executor-side sub-calls (sidecar) are reserved BEFORE the run as one envelope; settled after it.
        envelope = self._reserve_subcall_envelope(plugin_opts, install, task_ref=task_ref, run_id=run_id,
                                                  round_index=round_index, wall_s=wall_s, run_dir=run_dir)
        if envelope is not None and plugin_opts is not None:
            plugin_opts["subcall_envelope"] = envelope["forced"]
        try:
            # Dedicated server per fresh rollout workspace eliminates E1 `AGENTS.md` file-watcher caching race.
            service = OpenCodeGatewayService(
                workspace_dir=ws_dir,
                state_root=state_root,
                model=self.model,
                plugin_path=self.plugin_path,
                plugin_mode=self.plugin_mode,
                suppress_titles=True,
                opencode_bin=self.opencode_bin,
                custom_providers=self.custom_providers,
                extra_env=extra_env,
                step_cap=self.step_cap,
                allow_subagents=self.allow_subagents,
                extra_permissions=permissions,
                seed_copilot=self.seed_copilot,
                plugin_options_extra=plugin_opts,
                config_extra=self.config_extra,
            )
            with service as client:
                client.ledger = self.ledger
                if self.replay_setup_fn is not None:
                    self.replay_setup_fn(client, run_id, install)
                ep = run_episode(
                    service=service,
                    client=client,
                    run_id=run_id,
                    message=self.task_brief,
                    output_dir=run_dir / "episode",
                    model=self.model,
                    agent="build",
                    timeout_s=wall_s,
                    ledger=self.ledger,
                    task_id=task_ref,
                    replayed=self.replayed,
                    working_dir=ws_dir,
                    round_index=round_index,
                    thinking=self.thinking,
                )
                c10_record, ep = self._c10_lifecycle(
                    frozen_c10,
                    service=service,
                    client=client,
                    ep=ep,
                    ws_dir=ws_dir,
                    run_id=run_id,
                    run_dir=run_dir,
                    task_ref=task_ref,
                    wall_s=wall_s,
                    round_index=round_index,
                )
        finally:
            link = run_dir / "gateway_state"
            if not link.exists() and not link.is_symlink() and state_root.exists():
                link.symlink_to(state_root, target_is_directory=True)
            if envelope is not None:  # settled even when the run failed (the service, and its sidecar, stopped)
                self._settle_subcall_envelope(envelope, run_dir=run_dir)

        # Strip injected harness files before diffing/assessment so AGENTS.md never pollutes candidate diff
        strip_install_from_workspace(ws_dir, written)
        candidate_files = snapshot_text_files(ws_dir)
        diff_text = _workspace_git_diff(ws_dir, delivered_paths=delivered_paths)
        excluded_changes = excluded_workspace_changes(ws_dir, delivered_paths)

        # Fixed Assessment Protocol v2: pristine baseline (cached) + regression copy + advisory checks; a TaskSpec
        # task's own assessor through the adapter.
        if getattr(self, "adapter", None) is not None:
            assessment = self.adapter.assess(self, ws_dir, run_id=run_id, run_dir=run_dir, baseline_files=baseline_files,
                                             candidate_files=candidate_files)
        else:
            baseline = self.ensure_baseline()
            protocol = build_java_assessment_protocol(
                mvn_bin=self.toolchain.mvn_bin,
                java_home=self.toolchain.java_home,
                m2_repo=self.toolchain.m2_repo,
                pristine_workspace=self.task.workspace_dir,
                baseline=baseline,
                module=self.task.maven_module,
                config_path=self.assessment_config_path,
                log_dir=run_dir / "t0_logs",
                run_id=run_id,
            )
            assessment = protocol.assess(
                ws_dir,
                run_id=run_id,
                baseline_files=baseline_files,
                candidate_files=candidate_files,
            )
        self.signals_by_run[run_id] = assessment.signals
        self.assessments_by_run[run_id] = assessment
        injected = {p for paths in written.values() for p in paths}
        changed_files = tuple(p for p in assessment.changed_files if p not in injected)

        # Optional isolated hidden-test evaluation (D/V/F class; never written into workspace, run dir, or T0 summary)
        if self.evaluate_hidden and self.split is not None:
            if getattr(self, "adapter", None) is not None:
                hidden_sig = self.adapter.evaluate_hidden(self, ws_dir, run_id=run_id, split=self.split,
                                                          log_dir=self.hidden_logs_dir())
            else:
                hidden_sig = evaluate_hidden_reference_tests(
                    self.task,
                    ws_dir,
                    run_id=run_id,
                    split=self.split,
                    toolchain=self.toolchain,
                    log_dir=self.hidden_logs_dir(),
                )
            self.hidden_signals_by_run[run_id] = hidden_sig

        # Render full trajectory with stable event IDs to disk for Harness2 context staging
        traj_path: Path | None = None
        event_ids: tuple[str, ...] = ()
        steps = 0
        assistant_tail = ""
        if ep.projection is not None:
            self.traces_by_run[run_id] = ep.projection
            event_ids = tuple(e.event_id for e in ep.projection.events)
            steps = sum(1 for e in ep.projection.events if e.kind == "ACTION")
            traj_text = render_trajectory(ep.projection)
            traj_path = run_dir / "trajectory.md"
            traj_path.write_text(traj_text, encoding="utf-8")
            asst = [str(e.payload.get("text", "")) for e in ep.projection.events if e.kind == "ASSISTANT"]
            assistant_tail = "\n".join(asst).strip()

        # The deliverable of a repository task is the repository change. A run without one has not
        # delivered (Harness2 drops it from selection pools); its last message is kept for audit only.
        deliverable = diff_text if diff_text.strip() else (
            "(no code diff produced)" + (f"\n\nFinal message:\n{assistant_tail}" if assistant_tail else "")
        )
        delivered = bool(diff_text.strip())
        selection_text = deliverable
        delivery_kind = "diff"
        if self.adapter is not None and hasattr(self.adapter, "collect_deliverable"):
            delivered, selected, delivery_kind = self.adapter.collect_deliverable(ws_dir, diff_text)
            selection_text = selected or deliverable
            if delivered and delivery_kind == "report":
                (run_dir / "EVOH_REPORT.md").write_text(selection_text, encoding="utf-8")
        (run_dir / "delivery.json").write_text(json.dumps({"kind": delivery_kind, "delivered": delivered,
                                                           "excluded_changes": list(excluded_changes)}) + "\n")
        (run_dir / "deliverable.diff").write_text(
            deliverable if deliverable.endswith("\n") else deliverable + "\n", encoding="utf-8"
        )
        # Start state + this patch rebuilds the workspace once the study is archived.
        (run_dir / WORKSPACE_PATCH).write_text(
            _workspace_git_diff(ws_dir, binary=True, delivered_paths=delivered_paths), encoding="utf-8", errors="surrogateescape"
        )
        (run_dir / "t0_checks.md").write_text(assessment.checks_md, encoding="utf-8")
        (run_dir / "assessment.json").write_text(
            json.dumps(
                {
                    "run_id": run_id,
                    "protocol_version": assessment.protocol_version,
                    "mandatory_passed": assessment.mandatory_passed,
                    "forbidden_edit_flags": list(assessment.forbidden_edit_flags),
                    "regressions": list(assessment.regressions),
                    "candidate_tests_status": assessment.candidate_tests_status,
                    "changed_files": list(changed_files),
                    "summary": dict(assessment.summary),
                    "signals": [s.to_dict() for s in assessment.signals],
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )

        # A rollout is "ok" when the episode actually ran (Harness2 `_roll`: the run directory exists);
        # hitting the wall cap still leaves a reviewable workspace change.
        ok = ep.projection is not None and ep.stop_reason in ("completed", "wall_cap")
        run_error = "" if ep.stop_reason == "completed" and ep.exit_code == 0 else (
            f"episode stop={ep.stop_reason} exit={ep.exit_code}"
        )
        t0_summary = (
            f"mandatory_passed={assessment.mandatory_passed}; "
            + ", ".join(f"{s.signal_kind}={s.status.value}" for s in assessment.signals)
        )
        return RunView(
            label=run_id,
            run_id=run_id,
            run_dir=run_dir,
            ok=ok,
            delivered=delivered,
            harness_fingerprint=install.fingerprint,
            deliverable_text=selection_text,
            cost_usd=ep.cost_usd,
            input_tokens=ep.input_tokens,
            output_tokens=ep.output_tokens,
            wall_seconds=ep.wall_seconds,
            steps=steps,
            replayed=ep.replayed,
            t0_mandatory_passed=assessment.mandatory_passed,
            t0_summary=t0_summary,
            signal_ids=tuple(s.signal_id for s in assessment.signals),
            event_ids=event_ids,
            source_fingerprint=assessment.source_fingerprint,
            forbidden_edit_flags=assessment.forbidden_edit_flags,
            scaffolding_sha256=ep.scaffolding_sha256,
            trajectory_path=traj_path,
            start_source_fingerprint=self.task.start_source_fingerprint,
            t0_regressions=assessment.regressions,
            candidate_tests_status=assessment.candidate_tests_status,
            t0_checks_md=assessment.checks_md,
            changed_files=changed_files,
            workspace_dir=ws_dir,
            replay_rules_path=getattr(ep, "replay_rules_path", None),
            error=run_error,
            round_index=round_index,
            executor_settings=executor_settings,
            c10=c10_record,
            reasoning_events=ep.projection.reasoning_events() if ep.projection is not None else 0,
            excluded_changes=excluded_changes,
        )

    def _frozen_c10_policy(self, install: Install) -> tuple[Any | None, list[str]]:
        """The C10 policy of the validated tree (None when absent, C10 off, or invalid with errors)."""
        from .c10_checks import C10Policy, validate_c10_policy

        body = install.tree.get(C10_TREE_PATH)
        if not self.c10_enabled or body is None:
            return None, []
        try:
            doc = json.loads(body)
        except json.JSONDecodeError as exc:
            return None, [f"c10_work.json is not JSON: {exc.msg}"]
        errs = validate_c10_policy(doc, task_kind=self.task_kind)
        if errs:
            return None, errs
        return C10Policy.from_dict(doc, task_kind=self.task_kind), []

    @staticmethod
    def _mark_c10_active(plugin_opts: dict[str, Any] | None, frozen: tuple[Any | None, list[str]]) -> None:
        """Tell the sidecar that C10 runs for this run (forced `c10_active: true`): C10 is on and the validated tree's
        frozen C10 policy is valid. The C11 finish hook runs only then, since only a C10 continuation can show its
        result (Q2a). Never set without plugin features or a frozen policy."""
        if plugin_opts is not None and plugin_opts.get("features") is True and frozen[0] is not None:
            plugin_opts["c10_active"] = True

    @staticmethod
    def _mark_hooks_settings(plugin_opts: dict[str, Any] | None, install: Install, *, wall_s: float,
                             baseline_failing: Sequence[str] | None = None) -> None:
        """Forced settings the sidecar's C11 hooks take from the launcher (Q2a): `c11_hooks_sha256`, the digest
        (`c11_hooks.policy_sha256`) of the validated tree's hooks policy, "" when the tree has none (the sidecar runs
        no other document); `run_wall_s`, each episode's wall time (hook runs are bounded within it); and, when
        known, `baseline_failing_tests`, the start state's failing visible tests (`visible_start_state_failures`;
        the triage hook shows only new failures, decision 2a). Only with plugin features; like `c10_active`, never
        part of `executor_settings.json`."""
        from .c11_hooks import TREE_C11_HOOKS_REL, policy_sha256

        if plugin_opts is None or plugin_opts.get("features") is not True:
            return
        body = install.tree.get(TREE_C11_HOOKS_REL)
        digest = ""
        if body is not None:
            try:
                doc = json.loads(body)
            except json.JSONDecodeError:
                doc = None
            digest = policy_sha256(doc) if isinstance(doc, Mapping) else "unparseable"
        plugin_opts["c11_hooks_sha256"] = digest
        plugin_opts["run_wall_s"] = float(wall_s)
        if baseline_failing is not None:
            plugin_opts["baseline_failing_tests"] = list(baseline_failing)

    def _hook_start_state_failures(self, plugin_opts: Mapping[str, Any] | None, install: Install) -> list[str] | None:
        """The start state's failing visible tests for a run whose tree's triage hook can fire (plugin features, hooks
        not switched off, an enabled `test_command_failed` hook in a valid policy): from the pristine T0 baseline
        (`ensure_baseline`, computed once per task and cached), filtered by `visible_start_state_failures`. None
        otherwise, for a task kind without a Maven T0 baseline (an adapter's), or when the baseline cannot say."""
        from .c11_hooks import enabled_triggers

        if not plugin_opts or plugin_opts.get("features") is not True or plugin_opts.get("c11_hooks") is False:
            return None
        if "test_command_failed" not in enabled_triggers(install.tree) or getattr(self, "adapter", None) is not None:
            return None
        try:
            baseline = self.ensure_baseline()
        except Exception:  # noqa: BLE001 - without a baseline every failure counts as new (recorded by the sidecar)
            return None
        return visible_start_state_failures(baseline, self.task)

    # ── H2 budget broker: the run's executor-side sub-call envelope ───────────────────────────

    def _reserve_subcall_envelope(
        self,
        plugin_opts: Mapping[str, Any] | None,
        install: Install,
        *,
        task_ref: str,
        run_id: str,
        round_index: int | None,
        wall_s: float,
        run_dir: Path,
    ) -> dict[str, Any] | None:
        """Reserve (and dispatch to the sidecar) the run's whole executor-side sub-call budget.

        Only when plugin features are on (a sidecar will run) and a ledger is attached. The units come
        from `sidecar.plan_subcall_envelope` over the forced settings in `plugin_opts` and the declared
        limits of the programs in the install tree. Raises `BudgetExceededError` like any reservation:
        no executor-side work starts without its reservation.
        """
        if self.ledger is None or not plugin_opts or plugin_opts.get("features") is not True:
            return None
        from .c11_hooks import hook_subcall_demand
        from .ledger import SIDECAR_ENVELOPE_ROLE, ObservableUnits
        from .profiles import DEFAULT_DATA_ROOT
        from .programs import SEED_PROGRAMS_DIR, load_program_from_dir, program_limits_in_tree
        from .sidecar import plan_subcall_envelope

        limits = program_limits_in_tree(install.tree)
        if plugin_opts.get("seed_programs") and SEED_PROGRAMS_DIR.is_dir():
            for pdir in sorted(p for p in SEED_PROGRAMS_DIR.iterdir() if p.is_dir()):
                try:
                    limits.append(load_program_from_dir(pdir).limits)
                except (OSError, ValueError):
                    continue
        # C11 hooks (Q2a) run their programs' sub-calls on top of the executor's (none with `c11_hooks: false`; the
        # finish hook only with `c10_active`).
        plan = plan_subcall_envelope(plugin_opts, program_limits=limits, budget=self.subcall_budget, run_wall_s=wall_s,
                                     hook_sub_calls=hook_subcall_demand(install.tree, c10_active=plugin_opts.get("c10_active") is True))
        res = self.ledger.reserve(
            ObservableUnits(requests=int(plan["requests"]), max_output_tokens=int(plan["max_output_tokens"]),
                            wall_seconds=float(plan["wall_seconds"])),
            role=SIDECAR_ENVELOPE_ROLE,
            purpose=f"subcalls:{run_id}",
            task_id=task_ref,
            round_index=round_index,
            run_id=run_id,
            replayed=self.replayed,
            cap_usd=float(plan["cap_usd"]),
        )
        self.ledger.dispatch(res.reservation_id, model="sidecar", variant=None)  # handed to the run's sidecar
        forced = {"reservation_id": res.reservation_id, "requests": int(plan["requests"]),
                  "max_output_tokens": int(plan["max_output_tokens"]), "wall_seconds": float(plan["wall_seconds"]),
                  "cap_usd": float(plan["cap_usd"]), "unknown_allowance_usd": float(plan["unknown_allowance_usd"])}
        data_root = Path(str(plugin_opts.get("dataRoot") or DEFAULT_DATA_ROOT))
        envelope = {"forced": forced, "plan": plan, "data_root": str(data_root), "run_id": run_id}
        try:  # audit copy only: a failed write must not strand the dispatched reservation
            run_dir.mkdir(parents=True, exist_ok=True)
            (run_dir / "subcall_envelope.json").write_text(json.dumps(envelope, indent=2, sort_keys=True, default=str) + "\n",
                                                           encoding="utf-8")
        except OSError:
            pass
        return envelope

    def _settle_subcall_envelope(self, envelope: Mapping[str, Any], *, run_dir: Path) -> dict[str, Any]:
        """Settle the envelope from the run's sub-call journal (never raises; the run's result stands).

        Actual requests and output tokens of the journaled calls, the known dollars as the cost and the
        count of unknown-cost calls (the spend guard charges each its allowance). When the journal cannot
        be read the envelope becomes UNKNOWN (charged at its reserved bound and, by the guard, its cap).
        """
        from .ledger import BudgetExceededError, ObservableUnits, ReservationState
        from .sidecar import collect_subcall_costs

        rid = str(envelope["forced"]["reservation_id"])
        out: dict[str, Any] = {"reservation_id": rid}

        def close(**kw: Any) -> None:
            try:
                self.ledger.finish(rid, **kw)
            except BudgetExceededError as over:  # closed with `overrun=True`; recorded, not raised
                out["overrun"] = str(over)[:300]
            except Exception as exc:  # stays open: the spend guard keeps charging its dollar cap
                out["settle_error"] = f"{type(exc).__name__}: {str(exc)[:300]}"

        try:
            got = collect_subcall_costs(Path(envelope["data_root"]), envelope_id=rid)
        except Exception as exc:  # unreadable journal: charge the bound, cost unknown
            out.update(state="unknown", error=f"{type(exc).__name__}: {str(exc)[:200]}")
            close(outcome=ReservationState.UNKNOWN)
        else:
            out.update(state="settled", calls=got["calls"], output_tokens=got["output_tokens"], known_usd=got["known_usd"],
                       unknown_cost_calls=got["unknown_cost_calls"], orphaned_calls=got["orphaned_calls"],
                       refused_calls=got["refused_calls"], latency_s=got["latency_s"], by_kind=got["by_kind"])
            close(outcome=ReservationState.SETTLED,
                  actual=ObservableUnits(requests=int(got["calls"]), max_output_tokens=int(got["output_tokens"]),
                                         wall_seconds=float(got["latency_s"])),
                  output_tokens=int(got["output_tokens"]),
                  copilot_cost_usd=float(got["known_usd"]),
                  unknown_cost_calls=int(got["unknown_cost_calls"]),
                  latency_s=float(got["latency_s"]))
        try:
            path = run_dir / "subcall_envelope.json"
            doc = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else dict(envelope)
            doc["settlement"] = out
            path.write_text(json.dumps(doc, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")
        except (OSError, ValueError):
            pass
        return out

    def _c10_lifecycle(
        self,
        frozen: tuple[Any | None, list[str]],
        *,
        service: OpenCodeGatewayService,
        client: GatewayClient,
        ep: Any,
        ws_dir: Path,
        run_id: str,
        run_dir: Path,
        task_ref: str,
        wall_s: float,
        round_index: int | None,
    ) -> dict[str, Any]:
        """C10 bounded revision (B-6): `finish_requested → current? → accept / continuation / invalid_delivery`.

        The kernel replays every executor tool event so far against the delivered C10 policy with the
        trusted recognizers; unmet checks get the documented continuation prompt in the SAME session,
        at most `max_continuations` times, after which the run is an `invalid_delivery` (still scored,
        flagged incomplete). Without an enabled, valid policy nothing happens.
        """
        if not self.c10_enabled:
            return {}, ep
        from .c10_checks import evaluate_finish_from_trace

        policy, errors = frozen
        if policy is None:
            return ({"policy": None, "errors": errors} if errors else {}), ep
        if getattr(self, "adapter", None) is not None:  # test doubles may lack the field
            c10_kw = dict(self.adapter.c10_kwargs(self, ws_dir))
        else:
            # Test checks are judged against the start state's own failures, as T0 judges regressions.
            try:
                baseline = self.ensure_baseline()
                baseline_failing: tuple[str, ...] | None = tuple(baseline.failing_tests) if baseline.usable else None
            except Exception:  # noqa: BLE001 - without a baseline every test failure counts
                baseline_failing = None
            c10_kw = {"module": self.task.maven_module, "baseline_failing": baseline_failing}
        episodes = [ep]
        decisions: list[dict[str, Any]] = []
        continuations = 0
        while True:
            events: list[dict[str, Any]] = []
            for e in episodes:
                path = Path(e.stdout_jsonl)
                if path.is_file():
                    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                        try:
                            row = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if isinstance(row, dict):
                            events.append(row)
            decision = evaluate_finish_from_trace(
                events,
                policy,
                task_kind=self.task_kind,
                recorded_root=str(ws_dir),
                prior_continuations=continuations,
                **c10_kw,
            )
            decisions.append(decision.to_dict())
            if decision.decision != "continue":
                break
            continuations += 1
            nxt = run_episode(
                service=service,
                client=client,
                run_id=f"{run_id}-c10-{continuations}",
                message=decision.continuation_prompt,
                output_dir=run_dir / f"episode_c10_{continuations}",
                model=self.model,
                agent="build",
                timeout_s=wall_s,
                ledger=self.ledger,
                task_id=task_ref,
                replayed=self.replayed,
                working_dir=ws_dir,
                session_id=ep.session_id,
                round_index=round_index,
                thinking=self.thinking,
                # Settle this continuation as a delta from the session usage at the end of the last episode.
                usage_baseline=getattr(episodes[-1], "usage_cumulative", None),
            )
            episodes.append(nxt)
        final = decisions[-1]
        record = {
            "policy": policy.to_dict() if hasattr(policy, "to_dict") else str(policy),
            "decision": final["decision"],
            "continuations_used": continuations,
            "invalid_delivery": final["decision"] == "invalid_delivery",
            "incomplete_flag": bool(final.get("incomplete_flag")),
            "decisions": decisions,
        }
        (run_dir / "c10.json").write_text(json.dumps(record, indent=2, default=str) + "\n", encoding="utf-8")
        return record, _merge_episodes(episodes, run_id=run_id)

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
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
from typing import Any, Callable, Mapping, Sequence

from .artifacts import WORKSPACE_PATCH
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
from .substrate_v2 import Install, RunView, apply_install_to_workspace, strip_install_from_workspace
from .tasks import (
    JavaToolchain,
    PreparedJavaTask,
    discover_java_toolchain,
    evaluate_hidden_reference_tests,
)

_HARNESS_DIFF_EXCLUDES = (":(exclude)AGENTS.md", ":(exclude).opencode", ":(exclude)scripts")


def _intend_to_add_untracked(workspace: Path) -> None:
    """Mark new files as intent-to-add so `git diff` shows them (harness and build dirs excluded)."""
    listed = subprocess.run(
        ["git", "-C", str(workspace), "ls-files", "--others", "--exclude-standard", "-z"],
        capture_output=True,
        text=True,
    )
    untracked = [
        p
        for p in listed.stdout.split("\0")
        if p
        and p != "AGENTS.md"
        and not p.startswith((".opencode/", "scripts/"))
        and "target" not in Path(p).parts
    ]
    if untracked:
        subprocess.run(["git", "-C", str(workspace), "add", "-N", "--", *untracked], capture_output=True)


def _workspace_git_diff(workspace: Path, *, binary: bool = False) -> str:
    """`git diff` of the executor workspace vs `base`, including new (untracked) files.

    The output is returned unstripped: stripping removes a final empty-line context line and leaves
    the last hunk unapplicable (10 of 126 recorded deliverables were corrupted that way). `binary`
    gives the exact patch that rebuilds the workspace from the task start state.
    """
    _intend_to_add_untracked(workspace)
    proc = subprocess.run(
        [
            "git", "-C", str(workspace), "diff", "--no-color", *(["--binary"] if binary else []),
            "--", ".", *_HARNESS_DIFF_EXCLUDES,
        ],
        capture_output=True,
    )
    return proc.stdout.decode("utf-8", errors="surrogateescape")


def executor_workspace_tag(run_dir: Path | str) -> str:
    """Opaque per-run directory name (`w` + 10 hex of sha256 of the run directory).

    Hashing the run directory rather than the run id keeps arms of one study apart: they reuse run
    ids (`<task>-c1` in both the adapted and code-faithful recursions), and a shared tag made the
    later run delete the earlier run's workspace and gateway state. The name never carries the
    task id or SHA.
    """
    return "w" + hashlib.sha256(str(Path(run_dir).resolve()).encode("utf-8")).hexdigest()[:10]


ReplaySetupFn = Callable[[GatewayClient, str, Install], None]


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

    # Recorded artifacts for downstream B1/B2/B3 & hidden evaluation (strictly separated by evidence class)
    signals_by_run: dict[str, tuple[SignalRecord, ...]] = field(default_factory=dict)
    traces_by_run: dict[str, ProjectedTrace] = field(default_factory=dict)
    hidden_signals_by_run: dict[str, SignalRecord] = field(default_factory=dict)
    workspaces_by_run: dict[str, Path] = field(default_factory=dict)
    assessments_by_run: dict[str, AssessmentOutcome] = field(default_factory=dict)
    _baseline: JavaBaseline | None = field(default=None, init=False, repr=False)
    _baseline_lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    def baseline_cache(self) -> Path:
        """`baseline_cache_dir`, else `<bundle>/t0_baseline` if writable, else a temp-dir cache."""
        if self.baseline_cache_dir is not None:
            return Path(self.baseline_cache_dir)
        bundle = Path(self.task.bundle_dir)
        if bundle.is_dir() and os.access(bundle, os.W_OK):
            return bundle / "t0_baseline"
        return Path(tempfile.gettempdir()) / "evoh-t0-baselines" / self.task.task_id

    def hidden_logs_dir(self) -> Path | None:
        """Hidden-eval logs live next to the hidden patch (`<bundle>/hidden_eval_logs`), never in run dirs."""
        if self.hidden_log_dir is not None:
            return Path(self.hidden_log_dir)
        bundle = Path(self.task.bundle_dir)
        return bundle / "hidden_eval_logs" if bundle.is_dir() and os.access(bundle, os.W_OK) else None

    def ensure_baseline(self) -> JavaBaseline:
        """Compute the pristine T0 baseline once per task (disk-cached by source fingerprint + protocol)."""
        with self._baseline_lock:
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
        """Offline Maven environment for the executor's own `mvn` calls (pinned JDK 21 + Maven first)."""
        tc = self.toolchain
        return {
            "JAVA_HOME": str(tc.java_home),
            "PATH": f"{tc.mvn_bin.parent}:{tc.java_home / 'bin'}:{os.environ.get('PATH', '/usr/bin:/bin')}",
            "MAVEN_ARGS": tc.executor_maven_args(m2_dir),
            "MAVEN_OPTS": "-Xmx2g",
        }

    def __call__(
        self,
        task_ref: str,
        install: Install,
        run_id: str,
        run_dir: Path,
        timeout: int,
    ) -> RunView:
        run_dir = Path(run_dir).resolve()
        run_dir.mkdir(parents=True, exist_ok=True)
        ws_root = (Path(self.workspace_root) if self.workspace_root is not None else run_dir.parent.parent / "ws").resolve()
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
        written = apply_install_to_workspace(install, ws_dir)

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
                    "maven_repo_tail": str(self.toolchain.m2_repo),
                    "extra_env": extra_env,
                    "extra_permissions": [dict(p) for p in self.extra_permissions],
                    "wall_timeout_s": wall_s,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )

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
            extra_permissions=self.extra_permissions,
            seed_copilot=self.seed_copilot,
            plugin_options_extra=(
                self.plugin_options_extra(run_dir) if callable(self.plugin_options_extra) else self.plugin_options_extra
            ),
            config_extra=self.config_extra,
        )
        try:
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
                )
        finally:
            link = run_dir / "gateway_state"
            if not link.exists() and not link.is_symlink() and state_root.exists():
                link.symlink_to(state_root, target_is_directory=True)

        # Strip injected harness files before diffing/assessment so AGENTS.md never pollutes candidate diff
        strip_install_from_workspace(ws_dir, written)
        candidate_files = snapshot_text_files(ws_dir)
        diff_text = _workspace_git_diff(ws_dir)

        # Fixed Assessment Protocol v2: pristine baseline (cached) + regression copy + advisory checks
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
        (run_dir / "deliverable.diff").write_text(
            deliverable if deliverable.endswith("\n") else deliverable + "\n", encoding="utf-8"
        )
        # Start state + this patch rebuilds the workspace once the study is archived.
        (run_dir / WORKSPACE_PATCH).write_text(
            _workspace_git_diff(ws_dir, binary=True), encoding="utf-8", errors="surrogateescape"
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
            delivered=bool(diff_text.strip()),
            harness_fingerprint=install.fingerprint,
            deliverable_text=deliverable,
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
        )

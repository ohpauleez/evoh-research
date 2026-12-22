"""Production block-task runner for the evoh-b stream (D-8): one DEV task of one arm under §2.1.

`EvoTaskRunner` is the `BlockTaskRunnerFn` that `block_stream.BlockFrozenStreamRunner` calls once per task
inside a block. It reads only the block-start snapshot and stages everything it produces.

Arms
- `main` (evoh-b): parent from the archive (D-3) → run-start visibility decision (B-5) → `b` base runs →
  B1 (deterministic change model, divergence and contrast report) → B3 width k ∈ {0,1,2} (D-9) → agg population
  (2k INV/DOM, k composers) and optional B3-gated sequential refinement → Fitness v2 selection (gates →
  probe dominance → conservative rank → Sol selector) → reflection on DEV outcomes after selection → derive a
  generic candidate (D-1/D-2) → re-execute it on the task as the last budgeted step → optional
  leave-one-out ablations (B-2) → stage parent credit, labels, lesson candidates, channel events, registry
  rows, decisions with propensities and the §2.2 identity stamp.
- `faithful` (`H2-code-faithful-on-OpenCode-V2`): H0 start, whole-library copy, Harness2's JobBench adapter
  limits, label-free selection and reflection on the author model, no adapted hooks (asserted).
- `stock`: H0 base runs only (comparator).

Everything model-facing goes through injectable dependencies (`EvoRunnerDeps`), so the same code runs live,
against the mock provider, or in replay.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
import re
import shutil
import threading
import time
from typing import Any, Callable, Iterator, Mapping, Sequence

from . import h2_library as L
from . import harness_tree as HT
from . import recursion_v2 as R
from .archive import HarnessArchive, derive_generic_candidate, fix_identifiers_from_patch, source_tree_id, strip_harmful_components
from .b1_analyzer import DeterministicDiffAnalyzer, build_evidence_bundle_from_runs, selected_intervention_report
from .b3_allocator import B3AllocationContext
from .block_stream import (
    EXEC_SCOPE,
    BlockSnapshot,
    BlockTaskInput,
    IdentityStamp,
    StagedTaskArtifacts,
    tree_policy_versions,
)
from .config import DEFAULT_MECHANISMS, ModelRef
from .gateway import DEFAULT_PLUGIN_DIR, executor_protected_permissions
from .infra_identity import file_sha256
from .kernel_sandbox import KernelSandboxUnavailable
from .lang_profiles import library_domain
from .launcher import JavaOpencodeLauncher, ensure_outside_repo_workspace_root
from .ledger import BudgetLedger, SpendCapReached
from .records import EvidenceClass, ExecutionIdentity, SplitKind, canonical_json, sha256_text
from .substrate_v2 import Install, OpencodeV2Substrate, RunView
from .task_adapters import MAVEN_TASK_TYPES, TaskAdapter, UnsupportedTaskType, load_task_adapter  # noqa: F401 - re-exported
from .tasks import PreparedJavaTask, discover_java_toolchain
from .visibility_control import VisibilityContext, arm_to_executor_settings

ARMS = ("main", "faithful", "stock")
# Task kinds: Maven bundles (single-fault, composed and logprof) run the launcher's Maven path; command, VEK and
# frontier TaskSpec tasks run the same episode through their task adapter (`core.task_adapters`). Anything else is
# refused (`UnsupportedTaskType`), never mislabelled.
EVOH_CMD = Path(__file__).resolve().parents[1] / ".venv" / "bin" / "evoh"
ModelFn = Callable[[str, str], tuple[str, float]]


@dataclass(frozen=True)
class EvoRunnerConfig:
    arm: str = "main"
    roles: Mapping[str, ModelRef] = field(default_factory=dict)
    executor_variant: str | None = None
    base_runs: int = 2
    max_k: int = 2  # B3 chooses k in 0..max_k
    forced_k: int | None = None  # qualification smoke: a fixed width, logged as non-randomized
    max_refine_rounds: int = 0
    reexec_replicates: int = 2  # D-1 step 5
    step_cap: int = 128
    rollout_timeout_s: int = 1500
    presentation: str = "hard"
    plugin_mode: str = "record"
    seed_copilot: bool = True
    custom_providers: Mapping[str, Any] | None = None
    replayed: bool = False
    stream_seed: int = 0
    mechanisms: Mapping[str, bool] = field(default_factory=lambda: dict(DEFAULT_MECHANISMS))
    start_mode: str = "parent"
    # `[stream] start_tree`: "h0p" makes the main arm start from the seed-program tree (`programs.seed_program_tree`)
    # wherever it would start from H0; the faithful and stock arms are unaffected.
    start_tree: str = "h0"
    editor_shell: bool = True
    allow_subagents: bool = True
    thinking: bool = True
    propose_workers: int = 2
    rollout_workers: int = 2
    # Fixed main-arm component ablations (Decision A, 2026-12-11): whenever the selected tree differs from
    # its parent, run leave-one-out ablations (up to `max_ablation_components`, in parallel) before deriving
    # the generic tree, with add-one contrasts (Decision B) when the bundle beats base and LOO finds nothing.
    # Switch off via `ablations=False` or `mechanisms={"ablations": False}`.
    ablations: bool = True
    # Legacy alias (kept for compatibility with qualification scripts/tests); fixed ablations are now default.
    force_ablations: bool = False
    seed_programs: bool = False
    max_ablation_components: int = 4
    outcome_delta: float = 0.10  # declared margin δ for ablations, add-one contrasts and base-relative association
    # P5 (`lesson_randomization`): the declared probability that a retrieved lesson is shown (`[allocation] lesson_inclusion_p`).
    lesson_inclusion_p: float = 0.5
    faithful_schedule: str = "agg"  # "agg" | "seq"
    faithful_k: int = 1
    stock_cost_usd: float = 0.04  # declared fallback (`[allocation] stock_cost_usd`) when no measured same-task stock cost exists
    purchases: tuple[str, ...] = ("extra_replicate",)  # B3 purchases the runner executes (width, continue, replicates)
    role_service: bool = False  # per-task role gateway for adaptive B1 and the B2 reflector (live and mock CLI runs)
    adaptive_b1: bool = False  # Sol root over the REPL with Luna sub-calls (B-2); deterministic B1 otherwise
    cit_live: bool = False  # build candidate-independent tests with the configured probe and test writers
    plugin_features: bool = True  # executor sidecar (visibility arms, C10/C12, programs); off = stock OpenCode
    infra_epoch: str = "epoch:opencode-v2.4.4"

    def __post_init__(self) -> None:
        if self.arm not in ARMS:
            raise ValueError(f"unknown arm {self.arm!r}; expected one of {ARMS}")
        if self.forced_k is not None and self.forced_k not in (0, 1, 2):
            raise ValueError("forced_k must be 0, 1 or 2")
        if self.faithful_k not in (1, 2):
            raise ValueError("faithful_k must be 1 or 2")
        if self.start_tree not in ("h0", "h0p"):
            raise ValueError(f"start_tree must be 'h0' or 'h0p', got {self.start_tree!r}")
        unknown = set(self.purchases) - {"extra_replicate"}
        if unknown:
            raise ValueError(f"the runner cannot execute purchases {sorted(unknown)}")
        from .lesson_randomization import validate_inclusion_p

        validate_inclusion_p(self.lesson_inclusion_p)

    def on(self, name: str) -> bool:
        return bool({**DEFAULT_MECHANISMS, **dict(self.mechanisms)}.get(name, False))


@dataclass
class EvoRunnerDeps:
    """Everything that talks to a model or owns arm state (injectable for live, mock or replay runs)."""

    ledger: BudgetLedger
    workspace_root: Path
    # Only for snapshots without a state version (unit tests); streams read the block's own version.
    archive: HarnessArchive | None = None
    before_unit: Callable[[str, str], None] | None = None  # spend guard; raises SpendCapReached
    proposer_factory: Callable[[PreparedJavaTask, Path, str, Mapping[str, ModelRef]], Any] | None = None
    cit_writers: Any | None = None  # candidate_tests.CandidateTestWriters
    cit_cache_dir: Path | None = None  # suites are candidate-independent: one per task for the whole stream
    exec_distill_fn: ModelFn | None = None
    splitter_fn: Callable[..., Any] | None = None  # D-2 Luna splitter (None: tags + identifier check only)
    analyzer_factory: Callable[[PreparedJavaTask, str], Any] | None = None  # B1 analyzer per stage (default deterministic)
    launcher_extra: Mapping[str, Any] = field(default_factory=dict)  # e.g. replay_setup_fn for replay tests
    lid_reference_runs: Callable[[], Sequence[Any]] | None = None
    toolchain: Any | None = None
    # Seam for fast orchestration tests: `(task=, arm=, settings_fn=, c10=, workspace_root=) -> launcher`.
    # The launcher must behave like `JavaOpencodeLauncher` (callable, result maps, `for_code_faithful_arm`).
    launcher_factory: Callable[..., Any] | None = None
    # Role models for per-task, task-attributed role calls (used when the matching `*_fn` is not given).
    exec_distill_model: ModelRef | None = None
    splitter_model: ModelRef | None = None
    # Same-task stock-run cost for C_norm (B-5, D-9): `task_id -> (usd, source)` or None.
    stock_cost_fn: Callable[[str], tuple[float, str] | None] | None = None


def _seed(*parts: Any) -> int:
    return int(sha256_text(canonical_json([str(p) for p in parts]))[:8], 16)


def _slug(task_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", task_id)


def _executor_model(cfg: EvoRunnerConfig) -> ModelRef:
    base = cfg.roles["executor"]
    if cfg.executor_variant and base.provider_id not in ("evoh-mock", "evoh-replay"):
        return ModelRef(provider_id=base.provider_id, model_id=base.model_id, variant=cfg.executor_variant)
    return base


def _toolchain_for(adapter: TaskAdapter) -> Any:
    """The discovered Java toolchain; a task that needs no JDK or Maven runs without one when none is installed."""
    try:
        return discover_java_toolchain()
    except RuntimeError:
        if adapter.java or getattr(adapter.profile.build, "tool", "") == "maven":
            raise
        return None


def fix_patch_text(task: PreparedJavaTask) -> str:
    """The task's fix (kernel-only, for D-2 identifier screening): `hidden/reference_fix.patch`, else the
    bundle's reference patch (hidden tests); empty when neither exists."""
    for p in (Path(task.hidden_dir) / "reference_fix.patch", Path(task.reference_patch_path)):
        if p.is_file():
            return p.read_text(encoding="utf-8", errors="replace")
    return ""


def graded_outcome(launcher: JavaOpencodeLauncher, rv: RunView) -> float | None:
    """T0-gated graded hidden outcome in [0, 1]: f2p fraction minus 0.5 per pass-to-pass regression.

    For TaskSpec tasks (a launcher with a task adapter) the fraction is the acceptance score (passed/total) or the
    assessor's pass/fail; a T0 that could not run (infrastructure) leaves the outcome unknown (None), never 0."""
    from .pilot import _hidden_passed, hidden_details

    if rv.error or not rv.ok:
        return None if rv.error.startswith("infra_error: ") else 0.0  # a failed task setup is not the candidate's 0
    hd = hidden_details(launcher, rv.run_id)
    passed = _hidden_passed(launcher, rv.run_id)
    if not hd and passed is None:
        return None
    if rv.t0_mandatory_passed is None and getattr(launcher, "adapter", None) is not None:
        return None
    if rv.t0_mandatory_passed is not True:
        return 0.0
    frac = hd.get("f2p_fraction")
    if frac is None:
        return 1.0 if passed else 0.0
    return round(max(0.0, min(1.0, float(frac) - 0.5 * int(hd.get("p2p_regressions") or 0))), 4)


def _full_pass(launcher: JavaOpencodeLauncher, rv: RunView) -> bool | None:
    from .p_studies import full_pass
    from .pilot import hidden_details

    return full_pass(hidden_details(launcher, rv.run_id), rv.t0_mandatory_passed)


class EvoTaskRunner:
    """`BlockTaskRunnerFn` for one arm: `runner(task_input, snapshot, stage_dir) -> StagedTaskArtifacts`."""

    def __init__(self, config: EvoRunnerConfig, deps: EvoRunnerDeps) -> None:
        self.cfg = config
        self.deps = deps
        self._baseline_locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()
        self._suites: dict[str, Any] = {}

    # ── entry point ──────────────────────────────────────────────────────────────────────────

    def __call__(self, t: BlockTaskInput, snap: BlockSnapshot, stage_dir: Path) -> StagedTaskArtifacts:
        if t.split != SplitKind.DEV:
            raise ValueError(f"evo runner refused {t.split.value} task {t.task_id}")
        adapter = load_task_adapter(t, toolchain=self.deps.toolchain)  # UnsupportedTaskType for anything else
        recorded = t.payload.get("content_digest")
        if recorded:
            from .block_stream import TaskContentChanged, task_content_digest

            now = task_content_digest(Path(t.payload["bundle"]))
            if now != recorded:
                raise TaskContentChanged(f"{t.task_id}: bundle contents changed since the stream was defined "
                                         f"({recorded[:19]} -> {now[:19]}); refusing to run it under the same id")
        if t.payload.get("profile_digest") and t.payload["profile_digest"] != adapter.profile.digest()[:16]:
            from .block_stream import TaskContentChanged

            raise TaskContentChanged(f"{t.task_id}: its profile {adapter.profile.name} resolves to another digest than when the "
                                     "stream was defined (profile file or configuration changed); refusing")
        task = adapter.task
        # Every attempt (a retry after a spend cap or a failure) gets its own directory, run ids and
        # workspaces, so the artifacts an earlier staged attempt points to are never overwritten.
        task_dir = Path(stage_dir) / _slug(t.task_id)
        attempt = 1
        while (task_dir / f"attempt-{attempt}").exists():
            attempt += 1
        work = task_dir / f"attempt-{attempt}"
        work.mkdir(parents=True)
        ctx = _TaskCtx(t=t, snap=snap, task=task, work=work, started=time.time(),
                       seed=_seed(self.cfg.stream_seed, snap.block_id, t.task_id, self.cfg.arm), attempt=attempt, adapter=adapter)
        # Reads come from the block's immutable state version; stores with lock files are read through
        # private copies, so nothing a task (or its sidecars) does can touch the version.
        ctx.archive = HarnessArchive(Path(snap.state_dir) / "archive") if snap.state_dir else self.deps.archive
        for name, root in (("bank_view", snap.bank_root), ("improver_view", snap.improver_root)):
            if root and Path(root).is_dir():
                view = work / "state_view" / Path(root).name
                if not view.exists():
                    shutil.copytree(root, view, symlinks=True)
                setattr(ctx, name, view)
        if self.cfg.arm == "faithful":
            return self._faithful(ctx)
        if self.cfg.arm == "stock":
            return self._stock(ctx)
        return self._main(ctx)

    # ── shared plumbing ──────────────────────────────────────────────────────────────────────

    def _brief(self, ctx: "_TaskCtx") -> str:
        return ctx.adapter.brief(self.cfg.presentation)

    def _launcher(self, ctx: "_TaskCtx", *, settings_fn: Callable[[Path, Install], Mapping[str, Any]] | None,
                  c10: bool, features: bool = True) -> JavaOpencodeLauncher:
        cfg = self.cfg
        ws_root = ensure_outside_repo_workspace_root(Path(self.deps.workspace_root) / cfg.arm / _slug(ctx.t.task_id)
                                                     / f"attempt-{ctx.attempt}")
        if self.deps.launcher_factory is not None:
            return self.deps.launcher_factory(task=ctx.task, arm=cfg.arm, settings_fn=settings_fn, c10=c10,
                                              features=features, workspace_root=ws_root)

        def base_options(run_dir: Path) -> dict[str, Any]:
            if not (cfg.plugin_features and features):
                return {}
            return {
                "features": True,
                "evohCommand": str(EVOH_CMD),
                "dataRoot": str(Path(run_dir).resolve() / "evoh"),
                "secretPath": str(Path(ws_root).resolve() / "secret"),
                "persist": True,
            }

        launcher = JavaOpencodeLauncher(
            task=ctx.task,
            task_brief=self._brief(ctx),
            model=_executor_model(cfg),
            ledger=self.deps.ledger,
            toolchain=self.deps.toolchain or _toolchain_for(ctx.adapter),
            plugin_mode=cfg.plugin_mode,
            seed_copilot=cfg.seed_copilot,
            custom_providers=cfg.custom_providers,
            split=SplitKind.DEV,
            evaluate_hidden=True,
            step_cap=cfg.step_cap,
            wall_timeout_s=cfg.rollout_timeout_s,
            workspace_root=ws_root,
            baseline_cache_dir=Path(self.deps.workspace_root) / "t0_baseline" / _slug(ctx.task.task_id),
            # Hidden-evaluation logs stay with the stream, never inside a (possibly recorded) task bundle.
            hidden_log_dir=Path(self.deps.workspace_root) / "hidden_eval_logs" / _slug(ctx.task.task_id),
            plugin_options_extra=base_options,
            executor_settings_fn=settings_fn,
            c10_enabled=c10,
            task_kind=ctx.adapter.c10_task_kind,
            thinking=cfg.thinking,
            replayed=cfg.replayed,
            allow_subagents=cfg.allow_subagents,
            adapter=ctx.adapter.launch,
            **({} if ctx.adapter.launch is None else
               {"extra_permissions": executor_protected_permissions(tuple(ctx.adapter.profile.build.build_files))}),
            **dict(self.deps.launcher_extra),
        )
        with self._guard:
            lock = self._baseline_locks.setdefault(ctx.task.task_id, threading.Lock())
        with lock:  # concurrent tasks compute one pristine T0 baseline per task
            launcher.ensure_baseline()
        return launcher

    def _proposer(self, ctx: "_TaskCtx", roles: Mapping[str, ModelRef], audit_dir: Path, prefix: str) -> Any:
        if self.deps.proposer_factory is not None:
            return self.deps.proposer_factory(ctx.task, audit_dir, prefix, roles)
        from .editor_sandbox import EditorShellConfig
        from .improver_adapter import GatewayProposer

        cfg = self.cfg
        # Program authoring (decision H, option 2): main-arm authoring sessions get the program template and a kernel
        # `run-program` service with budgeted sub-calls; the faithful arm (no C11) keeps the offline helper only.
        authoring = cfg.arm == "main" and cfg.on("c11_programs")
        return GatewayProposer(
            service=None,
            client=None,
            role_models=roles,
            ledger=self.deps.ledger,
            audit_dir=audit_dir,
            replayed=cfg.replayed,
            plugin_mode=cfg.plugin_mode,
            custom_providers=cfg.custom_providers,
            seed_copilot=cfg.seed_copilot,
            before_call=self.deps.before_unit,
            label_prefix=prefix,
            editor_shell=(EditorShellConfig(enabled=True, program_authoring=authoring, **ctx.adapter.editor_shell_kwargs())
                          if cfg.editor_shell else None),
        )

    def _identity(self, ctx: "_TaskCtx", launcher: JavaOpencodeLauncher) -> ExecutionIdentity:
        from .gateway import DEFAULT_OPENCODE_BIN, opencode_version

        return ExecutionIdentity(
            opencode_version=opencode_version(DEFAULT_OPENCODE_BIN) if DEFAULT_OPENCODE_BIN.is_file() else "v2.4.4",
            opencode_binary_sha256=file_sha256(str(DEFAULT_OPENCODE_BIN)) if DEFAULT_OPENCODE_BIN.is_file() else "missing",
            plugin_pins={"evoh": str(DEFAULT_PLUGIN_DIR)},
            role_map={k: v.canonical for k, v in self.cfg.roles.items()},
            scaffolding_sha256="measured-per-run",
            compaction_background=False,
            step_cap=launcher.step_cap,
            wall_timeout_s=int(launcher.wall_timeout_s or self.cfg.rollout_timeout_s),
            store_snapshot_id=ctx.snap.bank_snapshot_id,
            assessment_protocol_version="evoh.assessment.v2" if ctx.adapter.java else str(ctx.adapter.record().get("assessor")),
            env_hashes=ctx.adapter.env_hashes(),
            task_start_state_id=ctx.task.start_source_fingerprint,
        )

    def _task_cost(self, ctx: "_TaskCtx") -> tuple[float, dict[str, float]]:
        total = 0.0
        by_role: dict[str, float] = {}
        for r in self.deps.ledger.records():
            if r.get("task_id") != ctx.t.task_id or float(r.get("created_at") or 0.0) < ctx.started - 1.0:
                continue
            usd = r.get("copilot_cost_usd")
            if usd is None or r.get("replayed"):
                continue
            by_role[str(r.get("role"))] = round(by_role.get(str(r.get("role")), 0.0) + float(usd), 6)
            total += float(usd)
        return round(total, 6), by_role

    def _registry_rows(self, ctx: "_TaskCtx", launcher: JavaOpencodeLauncher, runs: Mapping[str, RunView],
                       trees: Mapping[str, HT.Tree],
                       stamp_fn: Callable[[HT.Tree], Mapping[str, Any]] | None = None,
                       run_roles: Mapping[str, str] | None = None) -> list[dict[str, Any]]:
        """DEV registry rows of the task's runs, each with its §2.2 identity stamp (also written next to the run
        as `identity_stamp.json`) and `metadata.run_role`: the task's own runs are `selection` (the Fitness refit
        input); ablation, add-one (`intervention`) and `reexecution` runs are kept as diagnostics only."""
        from .fitness import _signal_dict
        from .pilot import hidden_details
        from .registry import RegistryEntry

        rows = []
        for lbl, rv in runs.items():
            if rv.error:
                continue
            hd = hidden_details(launcher, rv.run_id)
            ref = f"evoh-b-stream:{self.cfg.arm}:{ctx.snap.block_id}:{rv.run_id}"
            art = sha256_text(rv.deliverable_text or "")[:16]
            e = RegistryEntry(
                canonical_key="|".join((ctx.t.task_id, ctx.t.group_id, ref, art)),
                task_id=ctx.t.task_id,
                group_id=ctx.t.group_id,
                split=SplitKind.DEV.value,
                run_id=rv.run_id,
                artifact_sha256=art,
                run_ref=ref,
                primary_study=f"evoh-b-stream:{self.cfg.arm}",
                source_studies=[f"evoh-b-stream:{self.cfg.arm}"],
                source_kinds=["stream"],
                arm=self.cfg.arm,
                ok=rv.ok,
                delivered=rv.delivered,
                t0_passed=rv.t0_mandatory_passed,
                hidden_passed=(hd.get("f2p_total") and hd.get("f2p_passed") == hd.get("f2p_total")) or False if hd else None,
                f2p_fraction=hd.get("f2p_fraction"),
                p2p_regressions=hd.get("p2p_regressions"),
                full_pass=_full_pass(launcher, rv),
                cost_usd=rv.cost_usd,
                wall_s=rv.wall_seconds,
                steps=rv.steps,
                empty_diff=not bool(rv.deliverable_text.strip()),
                signals={str(_signal_dict(s).get("signal_kind") or _signal_dict(s).get("worker") or i): _signal_dict(s)
                         for i, s in enumerate(launcher.signals_by_run.get(rv.run_id, ()))},
                metadata={"label": lbl, "tree_fingerprint": HT.tree_fingerprint(dict(trees.get(lbl, {}))),
                          "run_role": (run_roles or {}).get(rv.run_id, "selection"), **ctx.adapter.registry_fields()},
            )
            if stamp_fn is not None:
                stamp = dict(stamp_fn(dict(trees.get(lbl, {}))))
                e.metadata["identity_stamp"] = stamp
                if Path(rv.run_dir).is_dir():
                    (Path(rv.run_dir) / "identity_stamp.json").write_text(json.dumps(stamp, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            rows.append(e.to_dict())
        return rows

    # ── main arm ─────────────────────────────────────────────────────────────────────────────

    @contextmanager
    def _role_service(self, ctx: "_TaskCtx") -> Iterator[None]:
        """A per-task role gateway (exact-input calls, shell and edit denied) for adaptive B1 and the B2 reflector."""
        if not self.cfg.role_service:
            yield
            return
        from .gateway import OpenCodeGatewayService

        cfg = self.cfg
        svc = OpenCodeGatewayService(
            workspace_dir=ctx.work / "role_gateway" / "ws",
            state_root=ctx.work / "role_gateway" / "state",
            model=cfg.roles.get("reflector") or cfg.roles["selector"],
            plugin_mode=cfg.plugin_mode,
            seed_copilot=cfg.seed_copilot,
            custom_providers=cfg.custom_providers,
            extra_permissions=(
                {"action": "shell", "resource": "*", "effect": "deny"},
                {"action": "edit", "resource": "*", "effect": "deny"},
            ),
        )
        with svc as client:
            client.ledger = self.deps.ledger
            if self.deps.before_unit is not None:
                client.before_call = self.deps.before_unit  # the spend guard, checked before every dispatch
            ctx.role_client = client
            try:
                yield
            finally:
                ctx.role_client = None

    def _main(self, ctx: "_TaskCtx") -> StagedTaskArtifacts:
        with self._role_service(ctx):
            return self._main_body(ctx)

    def _main_body(self, ctx: "_TaskCtx") -> StagedTaskArtifacts:
        cfg, deps, t, snap, task = self.cfg, self.deps, ctx.t, ctx.snap, ctx.task
        brief = self._brief(ctx)
        decisions: list[dict[str, Any]] = []

        # D-3 parent selection over the frozen values.
        archive = ctx.archive
        if cfg.on("parent_inheritance"):
            pdec = archive.select_parent(start_mode=cfg.start_mode, failure_class=t.failure_class, seed=ctx.seed)
        else:
            pdec = archive.select_parent(start_mode="h0", failure_class=t.failure_class, seed=ctx.seed)
        if pdec.action.startswith("gen:") and pdec.action not in snap.archive_active_ids:
            raise RuntimeError(f"parent {pdec.action} is not in the block-start snapshot")
        if pdec.action == "h0" and cfg.start_tree == "h0p":
            # H0p: the seed programs as ordinary tree components (delivered, inherited, ablated and editable like any
            # component); the decision row, identity stamps and registry rows name this start `h0p`.
            from dataclasses import replace as _replace

            from .programs import seed_program_tree

            pdec = _replace(pdec, action="h0p", tree=seed_program_tree(),
                            probabilities={("h0p" if k == "h0" else k): v for k, v in pdec.probabilities.items()})
        parent_tree = (dict(snap.archive_trees.get(pdec.action, pdec.tree)) if pdec.action.startswith("gen:")
                       else dict(pdec.tree) if pdec.action == "h0p" else {})
        pdec_d = {"kind": "parent", **pdec.to_dict(), "randomized": len(pdec.probabilities) > 1,
                  **({"start_tree": "h0p", "start_tree_id": "tree:" + HT.tree_fingerprint(parent_tree)[:16]}
                     if pdec.action == "h0p" else {})}
        decisions.append(pdec_d)
        parent_entry = archive.entries.get(pdec.action)

        # B-5 run-start visibility decision (one randomized decision per task).
        from .experience_bank import ManagedExperienceBank, build_feature_retrieval_query

        top_score, no_match = 0.0, True
        retrieved: list[str] = []
        if cfg.on("experience_bank") and ctx.bank_view is not None:
            bank = ManagedExperienceBank(ctx.bank_view, scope=snap.bank_scope)
            query = build_feature_retrieval_query(repository=task.repository, task_type=t.task_type,
                                                  failure_class=t.failure_class, band=t.band,
                                                  component_mix=parent_entry.component_mix if parent_entry else "")
            items = bank.retrieve_two_phase(query, as_of_time=snap.as_of_time, snapshot_id=snap.bank_snapshot_id or None)
            if items:
                top_score, no_match = float(items[0].score), False
                retrieved = [it.item_id for it in items]
        vctx = VisibilityContext(
            task_type=t.task_type, band=t.band, retrieval_top_score=top_score, retrieval_no_match=no_match,
            parent_stratum=parent_entry.stratum if parent_entry is not None else "h0",
            parent_prior_outcome=float(parent_entry.posterior_mean) if parent_entry is not None else 0.5,
        )
        from .visibility_control import c9_config_from_tree

        policy = snap.visibility_policy()
        c9 = c9_config_from_tree(parent_tree) if parent_tree else None  # the parent's C9 priors and bounds
        if c9 is not None:
            policy = policy.with_c9(c9)
        # Experience bank off (ablation): no lesson-bearing arm can be chosen.
        allowed_arms = None if cfg.on("experience_bank") else ("none", "view")
        vdec = policy.decide(vctx, seed=_seed(ctx.seed, "visibility"), allowed_arms=allowed_arms)
        vdec_d = {"kind": "visibility", **vdec.to_dict(), "randomized": cfg.on("visibility_control"),
                  "allowed_arms": list(allowed_arms) if allowed_arms else None}
        decisions.append(vdec_d)
        settings_log: dict[str, Any] = {}

        def settings_fn(run_dir: Path, install: Install) -> Mapping[str, Any]:
            if not cfg.plugin_features:
                return {}
            delivered = any(p.startswith("programs/") for p in install.tree)
            programs = cfg.on("c11_programs") and (delivered or cfg.seed_programs)
            s = arm_to_executor_settings(vdec.action, programs=programs)
            out: dict[str, Any] = dict(s["forced"])
            out["c12"] = cfg.on("c12_call_budget")
            if programs and cfg.seed_programs:
                out["seed_programs"] = True  # the sidecar falls back to the seeds only when the tree delivers none
            if programs and not cfg.on("c11_hooks"):
                out["c11_hooks"] = False  # programs listed, no harness-driven hook runs (`--off c11_hooks`)
            # Executor-side sub-calls use the stream's resolved role map, never the sidecar's own config.
            for key, role in (("program_sub_model", "program_sub"), ("rlm_root_model", "rlm_root"), ("rlm_sub_model", "rlm_sub"),
                              ("distill_model", "reflector")):
                if role in cfg.roles:
                    out[key] = cfg.roles[role].canonical
            if s["requires_exec_store"] and cfg.on("experience_bank") and ctx.bank_view is not None:
                # The sidecar reads the frozen bank view and never writes to it; exposures are staged per run.
                out.update(execStore=str(ctx.bank_view.resolve()), execScope=snap.bank_scope,
                           execSnapshot=snap.bank_snapshot_id, exec_readonly=True)
                out.update(self._exec_lesson_inclusion(ctx))  # P5: per-task lesson inclusion (nothing when off)
            settings_log[Path(run_dir).name] = {"action": vdec.action, **out}
            return out

        launcher = self._launcher(ctx, settings_fn=settings_fn, c10=cfg.on("c10_required_checks"))
        substrate = OpencodeV2Substrate(launcher=launcher, staging_root=ctx.work / "staging", surface=HT.EVOH_B_SURFACE)
        proposer = self._proposer(ctx, cfg.roles, ctx.work / "improver_audit", f"{_slug(t.task_id)}.")
        ident = self._identity(ctx, launcher)

        suite = self._suite(ctx, brief) if cfg.on("fitness_v2") else None
        b1 = _B1(self, ctx, launcher)
        b3 = snap.b3_allocator()
        b3_state: dict[str, Any] = {"width": None, "continue": []}
        # A task may pin its width (the Phase 8 qualification smoke: block 1 k=1, block 2 k=2).
        forced_k = t.payload.get("forced_k", cfg.forced_k)
        forced_k = None if forced_k is None else int(forced_k)
        k_cap = forced_k if forced_k is not None else cfg.max_k
        fit = _Fitness(self, ctx, launcher, suite)
        lid_cache: dict[str, bool | None] = {}

        def b3_ctx(outcome: R.RecursionOutcome) -> B3AllocationContext:
            base = [rv for lbl, rv in outcome.rollouts.items() if lbl.startswith("base")]
            reports = [fit.report(lbl, rv) for lbl, rv in outcome.rollouts.items()] if suite is not None or fit.enabled else []
            scored = [r.score for r in reports if r is not None and r.score is not None]
            probe = [r.probe_fraction for r in reports if r is not None and r.probe_fraction is not None]
            return B3AllocationContext(
                base_disagreement_count=b1.disagreements,
                fitness_spread=(max(scored) - min(scored)) if len(scored) >= 2 else 0.0,
                probe_pass_fraction=(sum(probe) / len(probe)) if probe else None,
                b1_divergence_count=b1.divergences,
                retrieval_top_score=top_score,
                lid_satisfied=views.lid_satisfied({lbl: rv for lbl, rv in outcome.rollouts.items() if lbl.startswith("base")}, lid_cache),
                parent_value=float(parent_entry.posterior_mean) if parent_entry is not None else 0.5,
                base_t0_all_passed=bool(base) and all(rv.t0_mandatory_passed is True for rv in base),
            )

        def width(outcome: R.RecursionOutcome, base_list: Sequence[RunView]) -> int:
            if forced_k is not None:
                d = {"kind": "b3_width", "action": f"agg_k={forced_k}", "agg_k": forced_k, "propensity": 1.0,
                     "randomized": False, "forced": True, "features": {}}
            elif not cfg.on("b3_allocator"):
                d = {"kind": "b3_width", "action": "agg_k=1", "agg_k": 1, "propensity": 1.0, "randomized": False,
                     "features": {}, "behavior": "disabled"}
            else:
                # Sampled from the permitted widths only, so the propensity is the executed width's (P16).
                from .b3_allocator import AGG_WIDTHS

                dec = b3.decide_agg_width(b3_ctx(outcome), seed=_seed(ctx.seed, "b3-width"),
                                          allowed_widths=tuple(k for k in AGG_WIDTHS if k <= k_cap))
                d = {"kind": "b3_width", **dec.to_dict(), "randomized": True}
            b3_state["width"] = d
            decisions.append(d)
            return int(d["agg_k"])

        def allocate(next_round: int, outcome: R.RecursionOutcome) -> R.AllocatorDecision:
            if not cfg.on("b3_allocator"):
                # Ablation: the fixed Harness2 schedule (refine up to the configured cap), not a sampled stop.
                d = {"kind": "b3_continue", "action": "continue", "continue_round": True, "round_index": next_round,
                     "propensity": 1.0, "randomized": False, "behavior": "disabled"}
                decisions.append(d)
                b3_state["continue"].append(d)
                return R.AllocatorDecision(boundary_round=next_round - 1, continue_=True, policy="disabled", detail=d)
            dec = b3.decide_continue(b3_ctx(outcome), round_index=next_round, seed=_seed(ctx.seed, "b3-continue", next_round))
            d = {"kind": "b3_continue", **dec.to_dict(), "randomized": True}
            decisions.append(d)
            b3_state["continue"].append(d)
            return R.AllocatorDecision(boundary_round=next_round - 1, continue_=dec.continue_round, policy=dec.behavior, detail=d)

        views = _Views(self, ctx, fit, suite, pdec, vdec_d, parent_entry)

        def replicate(outcome: R.RecursionOutcome, finals: Sequence[str]) -> Sequence[str]:
            """B3 purchase of extra replicates of the finals (additional candidates, never replacements)."""
            if "extra_replicate" not in cfg.purchases or not cfg.on("b3_allocator") or not finals:
                return []
            from .b3_allocator import EXECUTABLE_PURCHASES

            bctx = b3_ctx(outcome)
            dec = b3.decide_purchase("extra_replicate", bctx, seed=_seed(ctx.seed, "b3-replicate"),
                                     allowed_kinds=EXECUTABLE_PURCHASES)
            decisions.append({"kind": "b3_purchase", **dec.to_dict(), "randomized": True, "features": asdict(bctx)})
            return list(finals) if dec.buy else []

        def post_context(ctx_root: Path) -> None:
            if not cfg.editor_shell:
                return
            from .editor_sandbox import install_editor_bin, mark_views_read_only

            install_editor_bin(ctx_root)
            mark_views_read_only(ctx_root)

        def reflection_evidence(outcome: R.RecursionOutcome, sel: Any) -> Mapping[str, Any]:
            # DEV hidden outcomes reach the reflector only after the selection is committed (B-3, P1).
            from .fitness import render_fitness_md
            from .pilot import hidden_details

            outcomes_md: dict[str, str] = {}
            label = ctx.adapter.outcome_label
            for lbl, rv in sorted(outcome.rollouts.items()):
                q = graded_outcome(launcher, rv)
                hd = hidden_details(launcher, rv.run_id)
                outcomes_md[lbl] = (
                    f"# {lbl}: outcome after selection (DEV hidden tests, never shown before selection)\n\n"
                    f"- graded outcome: {'unknown' if q is None else q}\n- T0 mandatory checks passed: {rv.t0_mandatory_passed}\n"
                    f"- {label}: {hd.get('f2p_fraction')}\n- pass-to-pass regressions: {hd.get('p2p_regressions')}\n"
                )

            fitness_md = {lbl: render_fitness_md(rep) for lbl, rv in sorted(outcome.rollouts.items())
                          if fit.enabled and (rep := fit.raw_report(lbl, rv)) is not None}
            return {"outcomes_md": outcomes_md, "fitness_md": fitness_md or None, "outcomes_split": "DEV"}

        lessons_hook = _Lessons(self, ctx) if cfg.on("b2_library") else None
        hooks = R.RecursionHooks(
            analyze=b1.analyze if cfg.on("b1_analyzer") else None,
            render_report=b1.render,
            lessons=lessons_hook.lessons if lessons_hook is not None else None,
            allocate=allocate if cfg.max_refine_rounds else None,
            before_unit=deps.before_unit,
            fitness=fit.bundle if cfg.on("fitness_v2") else None,
            views=views.views,
            post_context=post_context,
            reflection_evidence=reflection_evidence,
            width=width,
            replicate=replicate,
        )
        spend_capped = False
        outcome: R.RecursionOutcome | None = None
        try:
            outcome = R.run_adapted_parallel(
                task_id=t.task_id,
                task_brief=brief,
                k=max(1, k_cap),
                base_runs=cfg.base_runs,
                base_tree=parent_tree,
                substrate=substrate,
                proposer=proposer,
                work_dir=ctx.work / "h2",
                execution_identity=ident,
                source_dir=task.workspace_dir,
                hooks=hooks,
                # Main-arm reflection is B2's component-level, evidence-gated `reflect_on_task` (below).
                reflect=False,
                ledger=deps.ledger,
                rollout_timeout=cfg.rollout_timeout_s,
                propose_workers=cfg.propose_workers,
                rollout_workers=cfg.rollout_workers,
                allow_subagents=cfg.allow_subagents,
                run_prefix=ctx.run_prefix(cfg.arm),
                max_refine_rounds=cfg.max_refine_rounds,
                profile=ctx.adapter.profile,
            )
        except SpendCapReached as exc:
            spend_capped = True
            outcome = getattr(exc, "partial_outcome", None)  # completed rollouts and decisions are staged
        rollouts: dict[str, RunView] = dict(outcome.rollouts) if outcome is not None else {}
        trees: dict[str, HT.Tree] = dict(outcome.trees) if outcome is not None else {}
        base_runs = {lbl: rv for lbl, rv in rollouts.items() if lbl.startswith("base")}
        base_outs = [q for rv in base_runs.values() if (q := graded_outcome(launcher, rv)) is not None]
        if lessons_hook is not None:
            decisions.extend(lessons_hook.staged_decisions(outcome))  # P5 improver inclusion rows (none unless randomized)
        sel = outcome.selection if outcome is not None else None
        # `outcome.selection` is the committed `SelectionRecord` of the last stopping point.
        chosen_lbl = sel.chosen_label if sel is not None and sel.chosen_label else (next(iter(base_runs), None))
        chosen = rollouts.get(chosen_lbl) if chosen_lbl else None
        chosen_tree = dict(trees.get(chosen_lbl, parent_tree)) if chosen_lbl else dict(parent_tree)
        q_sel = graded_outcome(launcher, chosen) if chosen is not None else None
        stock_usd, stock_source = self._stock_cost(t.task_id)
        # D-2's fix identifiers: the task's reference fix, else (a TaskSpec task without one) the selected run's diff.
        fix_patch, ctx.fix_source = ctx.adapter.fix_patch(chosen.deliverable_text if chosen is not None else "")
        ctx.fix_ids = tuple(fix_identifiers_from_patch(fix_patch, profile=ctx.adapter.profile))

        # Content-bound post-selection rows (B-2): B2 reflects on the exact parent-to-selected diffs whether or not
        # ablations run, so the `ablations` off-arm differs from the main arm only in the missing interventions
        # (review, 2026-12-11). A selected base run adopted nothing: no rows, no lesson.
        if outcome is not None and chosen is not None:
            hidden_sel = launcher.hidden_signals_by_run.get(chosen.run_id)
            ctx.intervention_report, ctx.selected_interventions = selected_intervention_report(
                t.task_id, chosen_tree, parent_tree,
                supporting_pointers=(hidden_sel.signal_id,) if hidden_sel is not None else (),
            )

        # B-2 / Decision A, B, D: run component ablations (and add-one contrasts when redundant) as a fixed,
        # logged step BEFORE deriving the generic tree, so proven-harmful components are stripped before
        # re-execution and promotion, and intervention-supported credit (positive or negative) is recorded.
        credits: list[dict[str, Any]] = []
        run_ablations = (cfg.on("ablations") and cfg.ablations) or cfg.force_ablations
        if (not spend_capped and run_ablations and outcome is not None and chosen is not None
                and chosen_tree != parent_tree):
            try:
                credits = self._ablations(ctx, substrate, launcher, outcome, chosen_lbl, chosen_tree, parent_tree,
                                          base_outs, decisions)
            except SpendCapReached:
                spend_capped = True

        # A capped parallel phase still collected all completed runs and evaluated any complete
        # contrasts. Do not lose their credit merely because the phase could not return normally.
        credits = [r for r in ctx.ablations if r.get("label") == "intervention-supported"]

        # Decision D: strip any component with a negative leave-one-out intervention-supported row before
        # deriving and re-executing the generic candidate tree.
        harmful_components = sorted({
            str(r["component"])
            for r in credits
            if r.get("estimand", "leave-one-out") == "leave-one-out"
            and r.get("label") == "intervention-supported"
            and (r.get("detail") or {}).get("direction") == "negative"
        })
        strip_repairs: list[dict[str, Any]] = []  # C11 hook entries that followed a stripped program (Q2a)
        if harmful_components:
            derive_source_tree, stripped_harmful = strip_harmful_components(chosen_tree, parent_tree, harmful_components,
                                                                            repairs=strip_repairs)
        else:
            derive_source_tree, stripped_harmful = chosen_tree, []

        # D-1/D-2: derive a generic candidate from the (possibly stripped) selected tree; re-execute it last.
        derived: dict[str, Any] | None = None
        reexec: dict[str, Any] | None = None
        derivation_skipped: str | None = None
        if not spend_capped and cfg.on("parent_inheritance") and chosen_tree and chosen_tree != parent_tree:
            def _nonempty(tree: Mapping[str, str]) -> dict[str, str]:
                return {k: v for k, v in tree.items() if str(v).strip()}

            if not _nonempty(derive_source_tree) or _nonempty(derive_source_tree) == _nonempty(parent_tree):
                derivation_skipped = "harmful_components_stripped_to_parent" if stripped_harmful else "empty_after_strip"
            else:
                try:
                    derived, reexec = self._derive_and_reexecute(ctx, substrate, launcher, derive_source_tree, fit,
                                                                 parent_tree=parent_tree)
                    if stripped_harmful and derived is not None:
                        derived["harmful_components_stripped"] = list(stripped_harmful)
                        derived["strip_hook_repairs"] = list(strip_repairs)
                        derived["original_source_tree_id"] = source_tree_id(chosen_tree)
                except SpendCapReached:
                    spend_capped = True

        # Executor experience (B-4): candidates from the delivered run; channel events from the task's own runs only.
        # Ablation, add-one and re-execution runs show lessons only because they are deliberate contrasts of
        # (often degraded) trees: they record no bank events at all (operator decision, 2026-12-11).
        exec_cands, exec_ptrs = self._exec_candidates(ctx, launcher, chosen, q_sel) if (not spend_capped and chosen is not None) else ([], [])
        all_runs = {**rollouts, **ctx.extra_runs}
        all_trees = {**trees, **ctx.extra_trees}
        run_roles = {rv.run_id: ctx.run_roles.get(rv.run_id, "selection") for rv in all_runs.values()}
        events = self._channel_events(launcher, rollouts)
        # P5 executor inclusion rows (from every run's sidecar record); None unless lesson randomization is on.
        inclusion_tele = self._lesson_inclusion(ctx, vdec_d, all_runs, len(lessons_hook.decisions) if lessons_hook else 0,
                                                decisions)
        imp_cands, imp_ptrs, reflection = (self._improver_candidates(ctx, launcher, outcome, chosen, fit)
                                           if outcome is not None and not spend_capped else ([], [], {}))
        cost, by_role = self._task_cost(ctx)
        side_cost, side_unledgered, side_unknown = self._sidecar_costs(all_runs.values())
        cost += side_unledgered
        acquisition_usd = float(getattr(suite, "cost_usd", 0.0) or 0.0) if suite is not None and ctx.suite_built_here else 0.0
        if not ctx.suite_cost_in_ledger:
            cost += acquisition_usd
        stamp = self._stamp(ctx, pdec, vdec, chosen_tree)
        b3_width = b3_state["width"] or {"kind": "b3_width", "action": "agg_k=0", "agg_k": 0, "propensity": 1.0,
                                         "randomized": False, "features": {}, "note": "no width decision (spend cap)"}
        lid_md, lid_rows = views.lid(rollouts)
        return StagedTaskArtifacts(
            task_id=t.task_id,
            group_id=t.group_id,
            task_time=t.task_time,
            split=SplitKind.DEV.value,
            band=t.band,
            failure_class=t.failure_class,
            ok=bool(chosen is not None and chosen.ok),
            cost_usd=round(cost, 6),
            stock_cost_usd=stock_usd,
            t0_passed=bool(chosen is not None and chosen.t0_mandatory_passed is True),
            hidden_quality=None if q_sel is None else float(q_sel),
            matched_h0_score=None,
            identity_stamp=stamp.to_dict(),
            parent_decision=pdec_d,
            visibility_decision=vdec_d,
            b3_decision=b3_width,
            reexecution_outcomes=tuple((reexec or {}).get("outcomes") or ()),
            fix_identifiers=tuple(ctx.fix_ids),
            lesson_candidates=tuple(exec_cands),
            channel_events=tuple(events),
            registry_entries=tuple(self._registry_rows(ctx, launcher, all_runs, all_trees,
                                                       stamp_fn=lambda tree: self._stamp(ctx, pdec, vdec, tree).to_dict(),
                                                       run_roles=run_roles)),
            task_type=t.task_type,
            start_mode=cfg.start_mode,
            base_run_outcomes=tuple(base_outs),
            measured_failure_class=self._failure_class(ctx, launcher, chosen),
            derived_candidate=derived,
            reexecution=reexec,
            improver_lesson_candidates=tuple(imp_cands),
            exec_pointers=tuple(exec_ptrs),
            event_pointers=tuple(self._event_pointers(events)),
            improver_pointers=tuple(imp_ptrs),
            improver_channel_events=tuple(
                improver_channel_events(
                    lessons_hook.log,
                    outcome,
                    lambda rv: graded_outcome(launcher, rv),
                    base_outcomes=base_outs,
                    delta=cfg.outcome_delta,
                )
                if lessons_hook is not None and outcome is not None and not spend_capped else ()
            ),
            visibility_observations=tuple(self._visibility_rows(launcher, all_runs, vdec_d, stock_usd)),
            b3_observations=tuple(
                {"action": d["action"], "round_index": d.get("round_index", 0), "features": d.get("features") or {}}
                for d in b3_state["continue"]
            ),
            decisions=tuple(decisions),
            component_credits=tuple(credits),
            telemetry={
                "arm": cfg.arm,
                "selected_label": chosen_lbl,
                # Preserve the selected task-specific artifact even if harmful stripping leaves
                # no derived candidate, and let recorded reflection bind the original contrasts.
                "selected_tree": dict(chosen_tree),
                "selected_interventions": [i.to_dict() for i in ctx.selected_interventions],
                "run_roles": run_roles,
                "schedule": outcome.schedule if outcome is not None else None,
                "agg_k": outcome.agg_k if outcome is not None else None,
                "fitness_decisions": dict(outcome.fitness_decisions) if outcome is not None else {},
                "executor_settings": settings_log,
                "c10": {lbl: dict(rv.c10) for lbl, rv in rollouts.items() if rv.c10},
                "attempts": {lbl: rv.attempts for lbl, rv in rollouts.items()},
                "reasoning_events": {lbl: rv.reasoning_events for lbl, rv in rollouts.items()},
                "lid": lid_rows,
                "lid_md": lid_md,
                "retrieved_exec_lessons": retrieved,
                "improver_retrieval": list(lessons_hook.log) if lessons_hook is not None else [],
                "cost_by_role": by_role,
                "sidecar_cost_usd": side_cost,  # breakdown; settled envelopes are already in the ledger
                "sidecar_cost_unledgered_usd": side_unledgered,
                "unknown_cost_records": side_unknown,
                "stock_cost_source": stock_source,
                "b2_reflection": reflection,
                "program_reliability": self._program_reliability(all_runs.values()),
                "run_epochs": {rv.run_id: ctx.snap.infra_epoch for rv in all_runs.values()},
                "base_run_cost_usd": round(sum(float(rv.cost_usd or 0.0) for rv in base_runs.values()) / max(1, len(base_runs)), 6),
                "errors": list(outcome.errors) if outcome is not None else [],
                "ledger_reconciliation": dict(outcome.ledger_reconciliation) if outcome is not None else {},
                "suite": suite.to_dict() if suite is not None and hasattr(suite, "to_dict") else None,
                "trajectories": {rv.run_id: str(rv.trajectory_path) for rv in all_runs.values() if rv.trajectory_path},
                "rewards": {rv.run_id: graded_outcome(launcher, rv) for rv in all_runs.values()},
                # Observable per-run reward (T0), the reward kind LID compares within an active task.
                "observable_rewards": {rv.run_id: _observable_reward(rv) for rv in all_runs.values()},
                "t0_passed": {rv.run_id: rv.t0_mandatory_passed for rv in all_runs.values()},
                "replicates": list(outcome.replicate_labels) if outcome is not None else [],
                "acquisition_cost_usd": round(acquisition_usd, 6),
                "ablations": list(ctx.ablations),  # every evaluated intervention, including inconclusive ones
                "intervention_report": ctx.intervention_report.to_dict() if ctx.intervention_report is not None else None,
                "harmful_components_stripped": list(stripped_harmful),
                "strip_hook_repairs": list(strip_repairs),
                "derivation_skipped": derivation_skipped,
                "attempt": ctx.attempt,
                "work_dir": str(ctx.work),
                "repository": task.repository,
                "task_adapter": ctx.adapter.record(),
                "not_applicable": ctx.adapter.not_applicable(),
                "fix_identifier_source": ctx.fix_source,
                **({"candidate_independent_tests": ctx.cit_status} if ctx.cit_status else {}),
                **({"lesson_randomization": inclusion_tele} if inclusion_tele is not None else {}),
            },
            spend_capped=spend_capped,
            error="; ".join(outcome.errors)[:2000] if outcome is not None and outcome.errors else "",
        )

    def _stock_cost(self, task_id: str) -> tuple[float, str]:
        """Same-task stock-run cost for C_norm; the declared fallback is labelled `declared`."""
        if self.deps.stock_cost_fn is not None:
            got = self.deps.stock_cost_fn(task_id)
            if got is not None and got[0] > 0:
                return float(got[0]), str(got[1])
        return float(self.cfg.stock_cost_usd), "declared"

    @staticmethod
    def _sidecar_costs(runs: Any) -> tuple[float, float, int]:
        """Executor-side sub-call spend (C11 programs, `evoh_rlm_query`) from each run's sidecar journal.

        Returns `(journal_usd, unledgered_usd, unknown_calls)`. A run whose sub-call envelope was settled in
        the ledger already carries its known dollars there (`_task_cost`), so only runs without a settled
        envelope add their journal dollars (`unledgered_usd`). Calls whose cost the provider did not report
        are counted as unknown, never as $0.
        """
        from .sidecar import collect_subcall_costs

        total, unledgered, unknown = 0.0, 0.0, 0
        for rv in runs:
            data_root = Path(rv.run_dir) / "evoh"
            if not data_root.is_dir():
                continue
            got = collect_subcall_costs(data_root)
            usd = float(got.get("known_usd") or 0.0)
            total += usd
            unknown += int(got.get("unknown_cost_calls") or 0)
            env_path = Path(rv.run_dir) / "subcall_envelope.json"
            settled = False
            if env_path.is_file():
                try:
                    st = json.loads(env_path.read_text(encoding="utf-8")).get("settlement") or {}
                    settled = st.get("state") == "settled" and not st.get("settle_error")
                except (OSError, ValueError):
                    settled = False
            if not settled:
                unledgered += usd
        return round(total, 6), round(unledgered, 6), unknown

    @staticmethod
    def _event_pointers(events: Sequence[Mapping[str, Any]]) -> list[tuple[str, str, str]]:
        """`run:<id>` pointers cited by positive applications (a D-class outcome of a DEV run)."""
        return sorted({(str(ev["evidence_pointer"]), "run", EvidenceClass.D.value) for ev in events if ev.get("evidence_pointer")})

    def _visibility_rows(self, launcher: Any, runs: Mapping[str, RunView], vdec_d: Mapping[str, Any],
                         stock_usd: float) -> list[dict[str, Any]]:
        """B-5 run-level observations under the task's run-start arm: own T0, graded quality (None if
        missing) and ledger cost per run."""
        if vdec_d.get("action") not in ("none", "view", "lessons", "view+lessons"):
            return []
        rows = []
        for lbl, rv in sorted(runs.items()):
            if rv.error:
                continue
            rows.append({
                "run_id": rv.run_id,
                "label": lbl,
                "action": vdec_d["action"],
                "propensity": vdec_d["propensity"],
                "context": dict(vdec_d.get("context") or {}),
                "t0_passed": rv.t0_mandatory_passed is True,
                "quality": graded_outcome(launcher, rv),
                "cost_usd": float(rv.cost_usd) if rv.cost_usd is not None else None,
                "stock_cost_usd": stock_usd,
            })
        return [r if r["cost_usd"] is not None else {**r, "quality": None, "note": "unknown run cost"} for r in rows]

    @staticmethod
    def _program_reliability(runs: Any) -> list[dict[str, Any]]:
        """C11 program reliability per content hash from the sidecar session records of the task's runs.

        An abstention makes no claim the oracle can verify: it is counted under `abstained` (and
        `abstained_rejected` when its abstention carried rejected pointers), never under `oracle_checked`
        or `oracle_passed`, so it neither helps nor hurts `reliability` (`oracle_passed / oracle_checked`).
        Also per hash: who invoked the calls (`executor_calls`, `hook_calls`: `invoked_by` `executor` or `hook:<name>`;
        a record without it predates hooks and is an executor call), execution failures (`errors`), the sub-calls the
        broker dispatched, answered and refused, and the kernel's run-time sub-call checks (`checks_linked`, of them
        `checks_scored` with a run-time label and `checks_correct`); semantic checks carry no run-time label.
        """
        from .p_studies import _sidecar_session

        agg: dict[str, dict[str, Any]] = {}
        for rv in runs:
            for call in _sidecar_session(Path(rv.run_dir)).get("program_calls") or ():
                h = str(call.get("program_hash") or call.get("program") or "unknown")
                row = agg.setdefault(h, {"program": call.get("program"), "program_hash": h, "calls": 0, "ok": 0, "abstained": 0,
                                         "abstained_rejected": 0, "oracle_checked": 0, "oracle_passed": 0, "oracle_rejected": 0,
                                         "reliability": None, "executor_calls": 0, "hook_calls": 0, "errors": 0,
                                         "subcalls_dispatched": 0, "subcalls_answered": 0, "subcalls_refused": 0,
                                         "checks_linked": 0, "checks_scored": 0, "checks_correct": 0})
                row["calls"] += 1
                abstained = bool(call.get("abstained"))
                row["ok"] += int(bool(call.get("ok")) and not abstained and not call.get("oracle_rejected"))
                row["oracle_rejected"] += int(bool(call.get("oracle_rejected")) and not abstained)
                row["abstained"] += int(abstained)
                if abstained:
                    row["abstained_rejected"] += int(call.get("oracle_verified") is False)
                elif call.get("oracle_kind"):
                    row["oracle_checked"] += 1
                    row["oracle_passed"] += int(bool(call.get("oracle_verified")))
                row["hook_calls" if str(call.get("invoked_by") or "executor").startswith("hook:") else "executor_calls"] += 1
                row["errors"] += int(call.get("executed_ok") is False)
                for key in ("subcalls_dispatched", "subcalls_answered", "subcalls_refused"):
                    v = call.get(key)
                    row[key] += int(v) if isinstance(v, int) and not isinstance(v, bool) and v > 0 else 0
                for chk in call.get("subcall_checks") or ():
                    if isinstance(chk, Mapping) and chk.get("linked"):
                        row["checks_linked"] += 1
                        if not chk.get("semantic") and chk.get("oracle_passed") is not None:
                            row["checks_scored"] += 1
                            row["checks_correct"] += int(chk.get("oracle_passed") is True)
        for row in agg.values():
            if row["oracle_checked"]:
                row["reliability"] = round(row["oracle_passed"] / row["oracle_checked"], 4)
        return [agg[k] for k in sorted(agg)]

    def _stamp(self, ctx: "_TaskCtx", pdec: Any, vdec: Any, tree: HT.Tree) -> IdentityStamp:
        pv = tree_policy_versions(tree)
        return IdentityStamp(
            infra_epoch=ctx.snap.infra_epoch or self.cfg.infra_epoch,
            parent_tree_id=pdec.action,
            candidate_tree_id="tree:" + HT.tree_fingerprint(dict(tree))[:16],
            store_snapshot_id=ctx.snap.bank_snapshot_id or "none",
            fitness_version=ctx.snap.fitness_version.version,
            visibility_policy_version=str(ctx.snap.visibility_policy_state.get("version") or "vis-v1:init"),
            parent_selection_version=pdec.selection_version or ctx.snap.parent_selection_version or "ps:none",
            b3_policy_version=str(ctx.snap.b3_policy_state.get("version") or "b3:init"),
            c9_schema_version=pv["c9_schema_version"],
            c10_schema_version=pv["c10_schema_version"],
            c11_program_hashes=pv["c11_program_hashes"],
            randomized_action=f"visibility:{vdec.action}",
            propensity=float(vdec.propensity),
        )

    def _failure_class(self, ctx: "_TaskCtx", launcher: JavaOpencodeLauncher, rv: RunView | None) -> str | None:
        if rv is None:
            return None
        return ctx.adapter.failure_class(full_pass=_full_pass(launcher, rv), t0_passed=rv.t0_mandatory_passed,
                                         run_dir=Path(rv.run_dir))

    def _suite(self, ctx: "_TaskCtx", brief: str) -> Any | None:
        """Candidate-independent tests, built once per task from the brief and the start state (B-1); recorded
        `not_applicable` for task kinds without them (TaskSpec tasks)."""
        if not ctx.adapter.java:
            ctx.cit_status = ctx.adapter.not_applicable().get("candidate_independent_tests", "not_applicable")
            return None
        writers = self.deps.cit_writers
        if writers is None and self.cfg.cit_live:
            writers = self._live_cit_writers(ctx)
        if writers is None:
            return None
        from .candidate_tests import CandidateTestSuite, build_candidate_test_suite

        root = Path(self.deps.cit_cache_dir or (Path(self.deps.workspace_root) / "cit")) / _slug(ctx.task.task_id)
        path = root / "suite.json"
        with self._guard:
            lock = self._baseline_locks.setdefault(f"cit:{ctx.task.task_id}", threading.Lock())
        with lock:
            if path.is_file():
                return CandidateTestSuite.load(path)
            if self.deps.before_unit is not None:
                self.deps.before_unit("candidate_tests", ctx.task.task_id)
            suite = build_candidate_test_suite(ctx.task, out_dir=root, writers=writers, brief=brief,
                                               toolchain=self.deps.toolchain)
            suite.save(path)
            ctx.suite_built_here = True
            # Live writers record their calls in the ledger under this task (already in `_task_cost`);
            # injected writers do not, so only their reported cost is added once.
            ctx.suite_cost_in_ledger = self.deps.cit_writers is None
            return suite

    def _live_cit_writers(self, ctx: "_TaskCtx") -> Any:
        """The Sol probe writer and the Luna start-state test writer, attributed to this task in the ledger."""
        from .candidate_tests import CandidateTestWriters
        from .role_model import role_model_fn

        roles = self.cfg.roles
        writer = roles["preservation_test_writer"]
        probe = self._proposer(ctx, {**dict(roles), "probe_writer": roles["probe_writer"]}, ctx.work / "cit_audit", "cit.")
        fn = role_model_fn(writer, "preservation_test_writer", ledger=self.deps.ledger, task_id=ctx.task.task_id,
                           before_call=self.deps.before_unit)
        return CandidateTestWriters(probe, fn, fn, writer.canonical)

    def _derive_and_reexecute(self, ctx: "_TaskCtx", substrate: OpencodeV2Substrate, launcher: JavaOpencodeLauncher,
                              chosen_tree: HT.Tree, fit: "_Fitness",
                              parent_tree: Mapping[str, str] | None = None) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        task = ctx.task
        fix_ids = ctx.fix_ids
        splitter = self.deps.splitter_fn
        if splitter is None and self.deps.splitter_model is not None:
            from .archive import make_model_fact_splitter
            from .role_model import role_model_fn

            splitter = make_model_fact_splitter(role_model_fn(self.deps.splitter_model, "fact_splitter", ledger=self.deps.ledger,
                                                              task_id=task.task_id, before_call=self.deps.before_unit),
                                                repo=task.repository)
        cand = derive_generic_candidate(chosen_tree, fix_identifiers=fix_ids, splitter_fn=splitter,
                                        surface=HT.EVOH_B_SURFACE, task_id=task.task_id,
                                        allow_subagents=self.cfg.allow_subagents, parent_tree=parent_tree)
        derived = {**cand.to_dict(), "source_tree": dict(chosen_tree)}
        if not cand.valid or not cand.generic_tree:
            return derived, None
        outs: list[float | None] = []  # None: no settled label (never scored 0)
        run_ids: list[str] = []
        t0_pass = 0
        for i in range(1, self.cfg.reexec_replicates + 1):
            rv = R._roll(substrate, task_id=task.task_id, label=f"rx{i}", tree=dict(cand.generic_tree),
                         runs_root=ctx.work / "reexec" / "runs", timeout=self.cfg.rollout_timeout_s,
                         hooks=R.RecursionHooks(before_unit=self.deps.before_unit), allow_subagents=self.cfg.allow_subagents,
                         run_prefix=ctx.run_prefix(self.cfg.arm))
            ctx.extra_runs[rv.run_id] = rv
            ctx.extra_trees[rv.run_id] = dict(cand.generic_tree)
            ctx.run_roles[rv.run_id] = "reexecution"
            q = graded_outcome(launcher, rv)
            outs.append(None if q is None else float(q))
            run_ids.append(rv.run_id)
            t0_pass += int(rv.t0_mandatory_passed is True)
            fit.raw_report(f"rx{i}", rv)
        return derived, {
            "tree_id": cand.tree_id,
            "outcomes": outs,
            "run_ids": run_ids,
            "fitness_summary": {"t0_passed": t0_pass, "replicates": len(outs)},
            "cost_usd": 0.0,
        }

    def _ablations(
        self,
        ctx: "_TaskCtx",
        substrate: OpencodeV2Substrate,
        launcher: JavaOpencodeLauncher,
        outcome: R.RecursionOutcome,
        chosen_lbl: str,
        chosen_tree: HT.Tree,
        base_tree: HT.Tree,
        base_outs: Sequence[float | None],
        decisions: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Fixed main-arm component ablations (Decision A) with add-one contrasts when redundant (Decision B).

        Runs leave-one-out ablations on every main-arm task whose selected tree differs from its parent, logged as
        a non-randomized fixed step, over the content-bound rows `ctx.intervention_report` (built after selection).
        - **Component cap.** At most `max_ablation_components` testable contrasts run, the largest changes first;
          structurally untestable ones cost nothing and are always recorded; components left untested by the cap
          are logged with the reason.
        - **Reference.** Two fresh replicates of the selected tree (`abl-u1`, `abl-u2`). The selected run itself
          won selection, so using it would bias the reference upward (review, 2026-12-11).
        - **Add-one.** When a multi-component bundle beats the base mean by `outcome_delta`, every testable
          leave-one-out contrast had valid replicates and none was supported (redundant components), runs add-one
          contrasts (`parent + component`, 2 replicates each, in parallel) against the task's base runs, labelled
          as a separate `add-one` estimand.
        """
        from .b1_analyzer import (
            apply_ablation_results,
            evaluate_ablation_intervention,
            plan_add_one_contrasts,
            plan_component_ablations,
        )

        rows = list(ctx.intervention_report.edit_rows) if ctx.intervention_report is not None else []
        interventions = list(ctx.selected_interventions)
        cap = max(1, int(self.cfg.max_ablation_components))

        def capped(all_specs: Sequence[Any]) -> tuple[list[Any], list[Any]]:
            testable = [sp for sp in all_specs if not sp.validation_errors]
            untestable = [sp for sp in all_specs if sp.validation_errors]
            return testable[:cap] + untestable, testable[cap:]

        all_loo = plan_component_ablations(chosen_tree, base_tree, rows, interventions=interventions,
                                           max_specs=None, allow_subagents=self.cfg.allow_subagents)
        if not all_loo:
            return []
        specs, untested = capped(all_loo)
        decisions.append({
            "kind": "ablation",
            "action": "run:ablation",
            "purchase_kind": "ablation",
            "buy": True,
            "propensity": 1.0,
            "randomized": False,
            "behavior": "fixed",
            "forced": bool(self.cfg.force_ablations),
            "components": [sp.component for sp in specs],
            "untested_components": [sp.component for sp in untested],
            "untested_reason": f"component cap {cap} (largest changes tested first)" if untested else None,
            "plans": [sp.to_dict() for sp in specs],
        })
        delta = float(self.cfg.outcome_delta)
        credits: list[dict[str, Any]] = []

        def q(rv: RunView | None) -> float | None:
            return graded_outcome(launcher, rv) if rv is not None else None

        def record(sp_list: Sequence[Any], rolled: Mapping[str, RunView], reference_scores: Sequence[float | None],
                   reference_runs: Sequence[RunView | None], *, prefix: str, capped_run: bool) -> None:
            results: dict[str, dict[str, Any]] = {}
            for n, sp in enumerate(sp_list, 1):
                tested_runs = [rolled.get(f"{prefix}{n}-{i}") for i in range(1, sp.min_replicates + 1)]
                tested = [q(rv) for rv in tested_runs]
                u, a = (tested, reference_scores) if sp.estimand == "add-one" else (reference_scores, tested)
                u_runs, a_runs = (tested_runs, reference_runs) if sp.estimand == "add-one" else (reference_runs, tested_runs)
                label, detail = evaluate_ablation_intervention(
                    u, a, delta=delta, min_replicates=sp.min_replicates, estimand=sp.estimand,
                )
                detail.update({k: v for k, v in sp.to_dict().items() if k != "ablated_tree_files"})
                detail.update(unablated_run_ids=[rv.run_id if rv else None for rv in u_runs],
                              ablated_run_ids=[rv.run_id if rv else None for rv in a_runs],
                              execution_status="untestable" if sp.validation_errors else ("spend-capped" if capped_run else "complete"))
                if sp.validation_errors:
                    label = "inconclusive"
                    detail.update(graded_diff=None, direction="none",
                                  reason="structurally untestable contrast: " + "; ".join(sp.validation_errors))
                evidence = [sig.signal_id for rv in [*u_runs, *a_runs] if rv is not None
                            and (sig := launcher.hidden_signals_by_run.get(rv.run_id)) is not None]
                results[sp.spec_id] = {"unablated": list(u), "ablated": list(a), "edit_ids": list(sp.edit_ids),
                                       "estimand": sp.estimand, "evidence_pointers": evidence,
                                       "unablated_run_ids": detail["unablated_run_ids"],
                                       "ablated_run_ids": detail["ablated_run_ids"],
                                       "execution_status": detail["execution_status"]}
                row = {"component": sp.component, "estimand": sp.estimand, "label": label,
                       "graded_diff": detail.get("graded_diff"), "detail": detail, "edit_ids": list(sp.edit_ids)}
                if label == "intervention-supported":
                    credits.append(row)
                ctx.ablations.append(row)
            if ctx.intervention_report is not None:
                ctx.intervention_report = apply_ablation_results(ctx.intervention_report, results, specs=sp_list, delta=delta)

        # Preflight-invalid contrasts never reach the provider. Completed runs are collected by the
        # callback even when one worker raises a spend cap; missing/unstarted replicates stay missing.
        runnable = [sp for sp in specs if not sp.validation_errors]
        loo_jobs: list[tuple[str, HT.Tree]] = [("abl-u1", dict(chosen_tree)), ("abl-u2", dict(chosen_tree))] if runnable else []
        for n, sp in enumerate(specs, 1):
            if not sp.validation_errors:
                loo_jobs.extend((f"abl{n}-{i}", dict(sp.ablated_tree)) for i in range(1, sp.min_replicates + 1))
        rolled, capped_run = self._roll_interventions(ctx, substrate, loo_jobs)
        reference_runs = [rolled.get("abl-u1"), rolled.get("abl-u2")]
        unablated = [q(rv) for rv in reference_runs]
        record(specs, rolled, unablated, reference_runs, prefix="abl", capped_run=capped_run)
        if capped_run:
            raise SpendCapReached("spend cap during leave-one-out ablations (completed evidence staged)")

        # Decision B (add-one contrasts): when the selected bundle (its fresh replicates) beats the base mean by
        # >= delta, every TESTABLE leave-one-out contrast had valid replicates, none was supported, and >= 2
        # components changed (so parent + comp != chosen), test each component on top of parent_tree as a
        # separate `add-one` estimand. An untestable contrast no longer blocks the others (review, 2026-12-11).
        loo_rows = [r for r in ctx.ablations if r.get("estimand") == "leave-one-out"
                    and (r.get("detail") or {}).get("execution_status") != "untestable"]
        loo_all_evaluated = bool(loo_rows) and all(r.get("graded_diff") is not None for r in loo_rows)
        u_valid = [x for x in unablated if x is not None]
        b_valid = [float(x) for x in base_outs if x is not None]
        bundle_beats_base = bool(u_valid and b_valid and ((sum(u_valid) / len(u_valid)) - (sum(b_valid) / len(b_valid))) >= delta)
        if not credits and loo_all_evaluated and len(all_loo) >= 2 and bundle_beats_base:
            all_add = plan_add_one_contrasts(
                chosen_tree, base_tree, rows, interventions=interventions,
                max_specs=None, allow_subagents=self.cfg.allow_subagents,
            )
            add_specs, add_untested = capped(all_add)
            if add_specs:
                decisions.append({
                    "kind": "add_one_contrast",
                    "action": "run:add_one_contrast",
                    "propensity": 1.0,
                    "randomized": False,
                    "behavior": "fixed",
                    "estimand": "add-one",
                    "components": [sp.component for sp in add_specs],
                    "untested_components": [sp.component for sp in add_untested],
                    "untested_reason": f"component cap {cap} (largest changes tested first)" if add_untested else None,
                    "plans": [sp.to_dict() for sp in add_specs],
                })
                need_base = max(sp.min_replicates for sp in add_specs)
                extra_base = max(0, need_base - len(base_outs)) if any(not sp.validation_errors for sp in add_specs) else 0
                add_jobs: list[tuple[str, HT.Tree]] = [(f"add1-base{j}", dict(base_tree)) for j in range(1, extra_base + 1)]
                for n, sp in enumerate(add_specs, 1):
                    if not sp.validation_errors:
                        add_jobs.extend((f"add1-{n}-{i}", dict(sp.ablated_tree)) for i in range(1, sp.min_replicates + 1))
                add_rolled, capped_run = self._roll_interventions(ctx, substrate, add_jobs)
                base_contrast: list[float | None] = [
                    *base_outs,
                    *(q(add_rolled.get(f"add1-base{j}")) for j in range(1, extra_base + 1)),
                ]
                base_run_views = [rv for lbl, rv in outcome.rollouts.items()
                                  if lbl.startswith("base") and q(rv) is not None]
                base_run_views.extend(add_rolled.get(f"add1-base{j}") for j in range(1, extra_base + 1))
                record(add_specs, add_rolled, base_contrast, base_run_views, prefix="add1-", capped_run=capped_run)
                if capped_run:
                    raise SpendCapReached("spend cap during add-one contrasts (completed evidence staged)")
        return credits

    def _roll_interventions(self, ctx: "_TaskCtx", substrate: OpencodeV2Substrate,
                            jobs: Sequence[tuple[str, HT.Tree]]) -> tuple[dict[str, RunView], bool]:
        """Collect each finished intervention, including successes before a parallel spend cap."""
        completed: dict[str, RunView] = {}
        trees = dict(jobs)

        def collect(rv: RunView) -> None:
            with self._guard:
                completed[rv.label] = rv
                ctx.extra_runs[rv.run_id] = rv
                ctx.extra_trees[rv.run_id] = dict(trees[rv.label])
                ctx.run_roles[rv.run_id] = "intervention"

        try:
            rolled = R._roll_many(
                substrate, jobs, width=max(1, self.cfg.rollout_workers), task_id=ctx.task.task_id,
                runs_root=ctx.work / "ablation" / "runs", timeout=self.cfg.rollout_timeout_s,
                hooks=R.RecursionHooks(before_unit=self.deps.before_unit, on_rollout=collect),
                allow_subagents=self.cfg.allow_subagents, run_prefix=ctx.run_prefix(self.cfg.arm),
            )
        except SpendCapReached:
            return completed, True  # executor shutdown has joined all workers; callbacks have finished
        for rv in rolled.values():
            collect(rv)
        return completed, False

    def _exec_candidates(self, ctx: "_TaskCtx", launcher: JavaOpencodeLauncher, rv: RunView,
                         q: float | None) -> tuple[list[dict[str, Any]], list[tuple[str, str, str]]]:
        distill = self.deps.exec_distill_fn
        if distill is None and self.deps.exec_distill_model is not None:
            from .role_model import role_model_fn

            distill = role_model_fn(self.deps.exec_distill_model, "exec_distill", ledger=self.deps.ledger, task_id=ctx.task.task_id,
                                    before_call=self.deps.before_unit)
        if not self.cfg.on("experience_bank") or distill is None:
            return [], []
        from .exec_distill import distill_run
        from .p_studies import RunResult, _sidecar_session, trace_events
        from .pilot import hidden_details

        if self.deps.before_unit is not None:
            self.deps.before_unit("exec_distill", ctx.task.task_id)
        trace = launcher.traces_by_run.get(rv.run_id)
        res = RunResult(rv.run_id, rv.run_dir, float(rv.cost_usd or 0.0), {"full_pass": _full_pass(launcher, rv)},
                        trace_events(trace), rv.t0_summary, hidden_details(launcher, rv.run_id), _sidecar_session(rv.run_dir))
        fclass = self._failure_class(ctx, launcher, rv) or "unknown"
        cands, _cost = distill_run(res, task_id=ctx.task.task_id, model_fn=distill,
                                   executor_epoch=self.cfg.infra_epoch, failure=fclass,
                                   profile=ctx.adapter.profile, scope=ctx.snap.bank_scope)
        ptrs: list[tuple[str, str, str]] = []
        for c in cands:
            c["candidate"]["group_id"] = ctx.t.group_id
            for p in c.get("pointers") or ():
                ptrs.append((str(p[0]), str(p[1]), str(p[2])))
        return cands, sorted(set(ptrs))

    def _channel_events(self, launcher: JavaOpencodeLauncher, rollouts: Mapping[str, RunView]) -> list[dict[str, Any]]:
        """§2.3 channels per executor run: exposure (injected or recalled), observed application, outcome.

        A failed run that applied a lesson is a negative association, never harm; exposure alone
        records no outcome.
        """
        from .p_studies import _sidecar_session, observed_applications

        events: list[dict[str, Any]] = []
        for rv in rollouts.values():
            session = _sidecar_session(rv.run_dir)
            recalled = {i for e in session.get("exposures") or () if e.get("via") == "recall" for i in e.get("ids") or ()}
            exposed = sorted({*(session.get("injected_ids") or ()), *recalled})
            if not exposed:
                continue
            applied = set(observed_applications(launcher.traces_by_run.get(rv.run_id), exposed))
            fp = _full_pass(launcher, rv)
            for item in exposed:
                events.append({
                    "item_id": item,
                    "exposed": True,
                    "applied": item in applied,
                    "outcome_passed": fp if item in applied else None,
                    "run_id": rv.run_id,
                    "evidence_pointer": f"run:{rv.run_id}" if item in applied and fp else None,
                })
        return events

    def _exec_lesson_inclusion(self, ctx: "_TaskCtx") -> dict[str, Any]:
        """The forced sidecar setting that randomizes the task's executor lessons (P5), or nothing when the switch is
        off. It is one setting per task, so every run of the task applies the same decision to each lesson."""
        if not self.cfg.on("lesson_randomization"):
            return {}
        from .lesson_randomization import SETTING_KEY, executor_setting

        return {SETTING_KEY: executor_setting(ctx.seed, self.cfg.lesson_inclusion_p)}

    def _lesson_inclusion(self, ctx: "_TaskCtx", vdec_d: Mapping[str, Any], runs: Mapping[str, RunView],
                          improver_rows: int, decisions: list[dict[str, Any]]) -> dict[str, Any] | None:
        """P5: append the executor-scope decision rows (one per lesson the sidecar decided in any run of the task, read
        from its session records) to `decisions`; return the telemetry, or None when the switch is off.

        Conformance problems (an omitted lesson exposed, an exposed lesson without a decision, a decision applied
        differently than the task's seed gives) are reported in the telemetry; the analysis drops such tasks' units."""
        setting = self._exec_lesson_inclusion(ctx)
        if not setting:
            return None
        from .lesson_randomization import SETTING_KEY, executor_decision_rows, session_lesson_records

        cfg = self.cfg
        out: dict[str, Any] = {"p": cfg.lesson_inclusion_p, "improver_decisions": improver_rows, "executor_setting": None,
                               "executor_decisions": 0, "problems": []}
        action = str(vdec_d.get("action"))
        # The same condition under which `settings_fn` passes the experience store (and with it the setting).
        if not (cfg.plugin_features and arm_to_executor_settings(action)["requires_exec_store"] and cfg.on("experience_bank")
                and ctx.bank_view is not None):
            return out
        sessions = {rv.run_id: session_lesson_records(Path(rv.run_dir)) for rv in runs.values()}
        rows, problems = executor_decision_rows(setting[SETTING_KEY], sessions,
                                                given_visibility={"action": action, "propensity": vdec_d.get("propensity")})
        decisions.extend(rows)
        return {**out, "executor_setting": dict(setting[SETTING_KEY]), "executor_decisions": len(rows), "problems": problems}

    def _improver_candidates(self, ctx: "_TaskCtx", launcher: Any, outcome: R.RecursionOutcome, chosen: RunView | None,
                             fit: "_Fitness") -> tuple[list[dict[str, Any]], list[tuple[str, str, str]], dict[str, Any]]:
        """B-3: B2's component-level, evidence-gated reflection after selection (`reflect_on_task`).

        At most one candidate per component, only where a supporting B1 row with a resolvable pointer
        exists; NO_ENTRY otherwise. The reflector sees the D-class outcome of the selected run and its
        fitness gates (DEV only, after the selection was committed).
        """
        if not self.cfg.on("b2_library") or chosen is None or ctx.improver_view is None:
            return [], [], {"skipped": "b2 off or nothing selected"}
        from .b2_library import reflect_on_task
        from .memory_backend import _candidate_to_dict
        from .store import KnowledgeStore

        report = ctx.intervention_report or outcome.last_post_probe_report or next(reversed(list(outcome.reports_by_tag.values())), None)
        if report is None or outcome.selection is None:
            return [], [], {"no_entry": True, "reason": "no B1 report or selection"}
        store = KnowledgeStore(ctx.improver_view)  # private copy: registering the task's pointers is local
        for pid, (kind, cls) in sorted(_pointer_index(launcher).items()):
            if not store.has_pointer(pid):
                store.register_pointer(pid, kind=kind, evidence_class=cls)
        snapshot = store.create_snapshot(as_of_time=ctx.snap.as_of_time, persist=False)
        hidden = launcher.hidden_signals_by_run.get(chosen.run_id)
        rep = fit.raw_report(outcome.selection.chosen_label, chosen) if fit.enabled else None
        gates = {k: g.status for k, g in rep.gates.items()} if rep is not None else {}
        features = {"repository": ctx.task.repository, "failure_class": ctx.t.failure_class, "band": ctx.t.band,
                    "fitness_gates": json.dumps(gates, sort_keys=True), "selected_outcome": graded_outcome(launcher, chosen)}
        try:
            out = self._reflect(reflect_on_task, ctx, launcher, outcome, chosen, report, store, snapshot, hidden, features)
        except (SpendCapReached, KernelSandboxUnavailable):
            raise
        except Exception as exc:  # noqa: BLE001 - reflection is one advisory step: record the failure, keep the task
            return [], [], {"no_entry": True, "failed": True, "error": f"{type(exc).__name__}: {exc}"[:500]}
        cands = [{"candidate": _candidate_to_dict(c), "pointers": [[x.pointer_id, x.kind, x.evidence_class.value] for x in c.sources]}
                 for c in out.candidates]
        ptrs = sorted({(x.pointer_id, x.kind, x.evidence_class.value) for c in out.candidates for x in c.sources})
        return cands, ptrs, {"no_entry": out.no_entry, "decisions": [dict(d) for d in out.decisions], "query": out.retrieval_query}

    def _reflect(self, reflect_on_task: Any, ctx: "_TaskCtx", launcher: Any, outcome: R.RecursionOutcome, chosen: RunView,
                 report: Any, store: Any, snapshot: Any, hidden: Any, features: Mapping[str, Any]) -> Any:
        prof = ctx.adapter.profile
        return reflect_on_task(
            task_id=ctx.task.task_id, group_id=ctx.t.group_id, split=SplitKind.DEV,
            domain=library_domain(ctx.task.repository, prof), task_type=prof.improver_task_type,
            scope=f"{ctx.snap.improver_scope}/{ctx.task.repository}", report=report, selection=outcome.selection,
            # The exact selected diffs when the content-bound report is in use: the editors' earlier edits have
            # no rows there and would only add NO_ENTRY noise to the decision record (review, 2026-12-11).
            interventions=ctx.selected_interventions if ctx.intervention_report is not None else outcome.interventions,
            task_facts=outcome.task_facts, store=store, snapshot=snapshot,
            executor_epoch=ctx.snap.infra_epoch, valid_from_commit=ctx.task.parent_sha, d_class_passed=_full_pass(launcher, chosen),
            d_class_pointer_id=hidden.signal_id if hidden is not None else None,
            derived_under=(ctx.snap.infra_epoch, f"task:{ctx.task.task_id}"),
            reflector_client=ctx.role_client, reflector_model=self.cfg.roles.get("reflector") if ctx.role_client is not None else None,
            replayed=self.cfg.replayed, task_features=features,
        )

    # ── faithful and stock arms ──────────────────────────────────────────────────────────────

    def _faithful(self, ctx: "_TaskCtx") -> StagedTaskArtifacts:
        cfg, deps, t, task = self.cfg, self.deps, ctx.t, ctx.task
        brief = self._brief(ctx)
        # No evoh executor features in the faithful arm; Harness2's JobBench adapter limits.
        launcher = self._launcher(ctx, settings_fn=None, c10=False, features=False).for_code_faithful_arm(R.JOBBENCH_ADAPTER_LIMITS)
        substrate = OpencodeV2Substrate(launcher=launcher, staging_root=ctx.work / "staging", surface=HT.OPENCODE_V2_SURFACE)
        author = cfg.roles["improver_author"]
        roles = {**dict(cfg.roles), "selector": author, "reflector": author}  # label-free, on the author model
        proposer = self._proposer(ctx, roles, ctx.work / "improver_audit", f"{_slug(t.task_id)}.faithful.")
        lib = ctx.snap.library_copy(ctx.work / "library", surface=HT.OPENCODE_V2_SURFACE)
        if lib is None:
            lib = L.Library(root=ctx.work / "library", domain=ctx.snap.library_domain, surface=HT.OPENCODE_V2_SURFACE)
        ident = self._identity(ctx, launcher)
        run = R.run_code_faithful_parallel if cfg.faithful_schedule == "agg" else R.run_code_faithful_sequential
        spend_capped = False
        outcome = None
        kw: dict[str, Any] = dict(
            task_id=t.task_id, task_brief=brief, k=cfg.faithful_k, base_tree={}, substrate=substrate, proposer=proposer,
            work_dir=ctx.work / "h2", execution_identity=ident, library=lib, source_dir=task.workspace_dir,
            hooks=R.RecursionHooks(before_unit=deps.before_unit), ledger=deps.ledger, role_models=roles,
            mechanisms={m: False for m in DEFAULT_MECHANISMS}, rollout_timeout=int(launcher.wall_timeout_s or 2400),
            allow_subagents=True, run_prefix=ctx.run_prefix("faithful"), profile=ctx.adapter.profile,
        )
        try:
            outcome = run(**kw)
        except SpendCapReached as exc:
            spend_capped = True
            outcome = getattr(exc, "partial_outcome", None)
        rollouts = dict(outcome.rollouts) if outcome is not None else {}
        sel = outcome.selection if outcome is not None else None
        chosen = rollouts.get(sel.chosen_label) if sel is not None and sel.chosen_label else None
        base = [rv for lbl, rv in rollouts.items() if lbl.startswith("base")]
        q = graded_outcome(launcher, chosen) if chosen is not None else None
        cost, by_role = self._task_cost(ctx)
        pdec = {"kind": "parent", "action": "h2-faithful", "propensity": 1.0, "randomized": False}
        vdec = {"kind": "visibility", "action": "faithful-none", "propensity": 1.0, "randomized": False}
        tree = dict(outcome.trees.get(sel.chosen_label, {})) if outcome is not None and sel is not None and sel.chosen_label else {}
        pv = tree_policy_versions(tree)
        stamp = IdentityStamp(
            infra_epoch=ctx.snap.infra_epoch or cfg.infra_epoch, parent_tree_id="h2-faithful",
            candidate_tree_id="tree:" + HT.tree_fingerprint(tree)[:16], store_snapshot_id=ctx.snap.bank_snapshot_id or "none",
            fitness_version="faithful:none", visibility_policy_version="faithful:none", parent_selection_version="faithful:none",
            b3_policy_version="faithful:none", c9_schema_version=pv["c9_schema_version"], c10_schema_version=pv["c10_schema_version"],
            c11_program_hashes=pv["c11_program_hashes"], randomized_action="none", propensity=1.0,
        )
        return StagedTaskArtifacts(
            task_id=t.task_id, group_id=t.group_id, task_time=t.task_time, split=SplitKind.DEV.value, band=t.band,
            failure_class=t.failure_class, ok=bool(chosen is not None and chosen.ok), cost_usd=cost,
            stock_cost_usd=self._stock_cost(t.task_id)[0],
            t0_passed=bool(chosen is not None and chosen.t0_mandatory_passed is True), hidden_quality=None if q is None else float(q),
            matched_h0_score=None, identity_stamp=stamp.to_dict(), parent_decision=pdec, visibility_decision=vdec,
            b3_decision={"kind": "b3_width", "action": f"agg_k={cfg.faithful_k}", "agg_k": cfg.faithful_k, "propensity": 1.0,
                         "randomized": False, "forced": True},
            task_type=t.task_type, start_mode="h2-faithful",
            base_run_outcomes=tuple(x for rv in base if (x := graded_outcome(launcher, rv)) is not None),
            library_entry_dir=str(outcome.library_entry_written) if outcome is not None and outcome.library_entry_written else None,
            registry_entries=tuple(self._registry_rows(ctx, launcher, rollouts, outcome.trees if outcome else {})),
            decisions=(pdec, vdec),
            telemetry={"arm": "faithful", "deviation_manifest": dict(outcome.deviation_manifest) if outcome else {},
                       "selected_label": sel.chosen_label if sel is not None else None, "cost_by_role": by_role,
                       "attempts": {lbl: rv.attempts for lbl, rv in rollouts.items()},
                       "errors": list(outcome.errors) if outcome is not None else []},
            spend_capped=spend_capped,
        )

    def _stock(self, ctx: "_TaskCtx") -> StagedTaskArtifacts:
        cfg, deps, t, task = self.cfg, self.deps, ctx.t, ctx.task
        launcher = self._launcher(ctx, settings_fn=None, c10=False, features=False)
        substrate = OpencodeV2Substrate(launcher=launcher, staging_root=ctx.work / "staging", surface=HT.OPENCODE_V2_SURFACE)
        runs: dict[str, RunView] = {}
        spend_capped = False
        try:
            for i in range(1, cfg.base_runs + 1):
                runs[f"base{i}"] = R._roll(substrate, task_id=t.task_id, label=f"base{i}", tree={}, runs_root=ctx.work / "runs",
                                           timeout=cfg.rollout_timeout_s, hooks=R.RecursionHooks(before_unit=deps.before_unit),
                                           allow_subagents=cfg.allow_subagents, run_prefix=ctx.run_prefix("stock"))
        except SpendCapReached:
            spend_capped = True
        outs = [q for rv in runs.values() if (q := graded_outcome(launcher, rv)) is not None]
        first = runs.get("base1")
        cost, by_role = self._task_cost(ctx)
        pdec = {"kind": "parent", "action": "h0", "propensity": 1.0, "randomized": False}
        vdec = {"kind": "visibility", "action": "stock", "propensity": 1.0, "randomized": False}
        stamp = IdentityStamp(
            infra_epoch=ctx.snap.infra_epoch or cfg.infra_epoch, parent_tree_id="h0", candidate_tree_id="tree:" + HT.tree_fingerprint({})[:16],
            store_snapshot_id=ctx.snap.bank_snapshot_id or "none", fitness_version="stock:none", visibility_policy_version="stock:none",
            parent_selection_version="stock:none", b3_policy_version="stock:none", c9_schema_version="c9:default",
            c10_schema_version="c10:none", c11_program_hashes={}, randomized_action="none", propensity=1.0,
        )
        return StagedTaskArtifacts(
            task_id=t.task_id, group_id=t.group_id, task_time=t.task_time, split=SplitKind.DEV.value, band=t.band,
            failure_class=t.failure_class, ok=bool(first is not None and first.ok), cost_usd=cost,
            stock_cost_usd=self._stock_cost(t.task_id)[0],
            t0_passed=bool(first is not None and first.t0_mandatory_passed is True), hidden_quality=float(outs[0]) if outs else None,
            matched_h0_score=None, identity_stamp=stamp.to_dict(), parent_decision=pdec, visibility_decision=vdec,
            b3_decision={"kind": "b3_width", "action": "agg_k=0", "agg_k": 0, "propensity": 1.0, "randomized": False, "forced": True},
            task_type=t.task_type, start_mode="h0", base_run_outcomes=tuple(outs),
            registry_entries=tuple(self._registry_rows(ctx, launcher, runs, {})), decisions=(pdec, vdec),
            telemetry={"arm": "stock", "cost_by_role": by_role}, spend_capped=spend_capped,
        )


def _improver_task_type(profile: Any) -> str:
    """The improver-library lesson task type of a task's profile (the default profile's when unknown)."""
    from .lang_profiles import default_profile

    return str((profile if profile is not None else default_profile()).improver_task_type)


def _observable_reward(rv: RunView) -> float | None:
    """The run's observable reward for LID: its T0 mandatory checks (never a hidden outcome)."""
    if rv.error or rv.t0_mandatory_passed is None:
        return None
    return 1.0 if rv.t0_mandatory_passed else 0.0


def _pointer_index(launcher: Any) -> dict[str, tuple[str, EvidenceClass]]:
    """Evidence pointers a task's runs produced: trajectory events (T0), signals, hidden outcomes (D)."""
    idx: dict[str, tuple[str, EvidenceClass]] = {}
    for trace in launcher.traces_by_run.values():
        for eid in trace.event_ids():
            idx[eid] = ("event", EvidenceClass.T0)
    for sigs in launcher.signals_by_run.values():
        for sig in sigs:
            idx[sig.signal_id] = ("signal", sig.evidence_class)
    for sig in launcher.hidden_signals_by_run.values():
        idx[sig.signal_id] = ("signal", sig.evidence_class)
    return idx


@dataclass
class _TaskCtx:
    t: BlockTaskInput
    snap: BlockSnapshot
    task: Any  # PreparedJavaTask (Maven bundles) or task_adapters.TaskView
    work: Path
    started: float
    seed: int
    suite_built_here: bool = False
    ablations: list[dict[str, Any]] = field(default_factory=list)
    archive: Any = None
    bank_view: Path | None = None
    improver_view: Path | None = None
    role_client: Any = None
    extra_runs: dict[str, RunView] = field(default_factory=dict)  # re-executions and ablation runs
    extra_trees: dict[str, HT.Tree] = field(default_factory=dict)
    intervention_report: Any = None  # post-selection, exact-content intervention rows (never editor input)
    selected_interventions: list[Any] = field(default_factory=list)  # the exact parent-to-selected component diffs
    # run_id -> "intervention" (ablation / add-one) or "reexecution"; the task's own runs are "selection".
    run_roles: dict[str, str] = field(default_factory=dict)
    attempt: int = 1
    suite_cost_in_ledger: bool = False
    adapter: TaskAdapter | None = None  # the task kind's seam (`core.task_adapters`)
    fix_ids: tuple[str, ...] = ()  # D-2 fix identifiers (set after selection)
    fix_source: str = "none"  # "reference_fix" | "selected_diff" | "none"
    cit_status: str = ""  # candidate-independent tests: "" (built or off) or a `not_applicable: ...` reason

    def run_prefix(self, arm: str) -> str:
        """Run-id prefix; later attempts are distinguished so their runs never reuse earlier paths."""
        return f"{arm}-" if self.attempt == 1 else f"{arm}-a{self.attempt}-"


@dataclass
class _ScoredReport:
    report: Any
    score: float | None
    probe_fraction: float | None


class _Fitness:
    """Fitness v2 reports per candidate run (cached by run id) and the selection bundle hook."""

    def __init__(self, runner: EvoTaskRunner, ctx: _TaskCtx, launcher: JavaOpencodeLauncher, suite: Any | None) -> None:
        self.runner, self.ctx, self.launcher, self.suite = runner, ctx, launcher, suite
        self.enabled = runner.cfg.on("fitness_v2")
        self._cache: dict[str, Any] = {}
        self._lock = threading.Lock()

    def raw_report(self, label: str, rv: RunView | None) -> Any | None:
        if rv is None:
            return None
        from .fitness import build_fitness_report

        with self._lock:
            if rv.run_id in self._cache:
                return self._cache[rv.run_id]
        ct = None
        if self.suite is not None and rv.workspace_dir is not None and Path(rv.workspace_dir).is_dir() and not rv.error:
            try:
                ct = self.suite.score(Path(rv.workspace_dir), task=self.ctx.task, toolchain=self.runner.deps.toolchain,
                                      log_dir=self.ctx.work / "cit_logs" / rv.run_id)
            except KernelSandboxUnavailable:
                raise  # fail closed: candidate code never runs unsandboxed, and the cause stays visible
            except Exception as exc:  # an infrastructure error never counts as a failure (it stays unknown)
                ct = None
                self.ctx.work.joinpath("cit_errors.log").open("a", encoding="utf-8").write(f"{rv.run_id}: {exc}\n")
        launch = getattr(self.launcher, "adapter", None)
        rep = build_fitness_report(
            candidate_label=label,
            run_id=rv.run_id,
            task_id=self.ctx.task.task_id,
            task_type=self.ctx.t.task_type,
            applicable_features=self.ctx.adapter.applicable_features if self.ctx.adapter is not None else None,
            t0=rv,
            assessor_results=launch.assessor_results(rv.run_id) if launch is not None else None,
            t1_signals=self.launcher.signals_by_run.get(rv.run_id, ()),
            cost_usd=rv.cost_usd,
            candidate_tests=ct,
            fitness_version=self.ctx.snap.fitness_version,
            is_incumbent=label.startswith("base"),
        )
        with self._lock:
            self._cache[rv.run_id] = rep
        return rep

    def report(self, label: str, rv: RunView) -> _ScoredReport | None:
        from .fitness import score_candidate_conservative

        rep = self.raw_report(label, rv)
        if rep is None:
            return None
        valid = sorted(rep.valid_probe_readings)
        frac = (sum(1 for r in valid if rep.probe_status(r) == "pass") / len(valid)) if valid else None
        return _ScoredReport(rep, score_candidate_conservative(rep, self.ctx.snap.fitness_version), frac)

    def bundle(self, tag: str, pool: Mapping[str, RunView], outcome: R.RecursionOutcome) -> R.FitnessBundle | None:
        reports = {lbl: rep for lbl, rv in pool.items() if (rep := self.raw_report(lbl, rv)) is not None}
        if not reports:
            return None
        valid = tuple(sorted(self.suite.valid_readings())) if self.suite is not None else None
        descriptions = self.suite.descriptions() if self.suite is not None else None
        return R.FitnessBundle(reports=reports, fitness_version=self.ctx.snap.fitness_version,
                               valid_readings=valid, descriptions=descriptions)


class _B1:
    """B1 v2 for the recursion: deterministic change model, divergence and contrast report (or an injected analyzer)."""

    def __init__(self, runner: EvoTaskRunner, ctx: _TaskCtx, launcher: JavaOpencodeLauncher) -> None:
        self.runner, self.ctx, self.launcher = runner, ctx, launcher
        self.disagreements = 0
        self.divergences = 0
        self._extra: dict[str, str] = {}
        self.log: list[dict[str, Any]] = []

    def analyze(self, tag: str, runs: Sequence[RunView], interventions: Sequence[Any]) -> Any:
        from .change_model import build_agree_disagree_table, build_change_model, find_first_divergence

        bundle = build_evidence_bundle_from_runs(
            task_id=self.ctx.task.task_id,
            runs=runs,
            signals_by_run={rid: tuple(s) for rid, s in self.launcher.signals_by_run.items()},
            traces_by_run=dict(self.launcher.traces_by_run),
            interventions=interventions,
            stage_tag=tag,
        )
        report, arm = self._analyze_bundle(tag, bundle)
        lines: list[str] = []
        try:
            kind = self.ctx.adapter.change_model_kind if self.ctx.adapter is not None else "java"
            models = [build_change_model(rv, base_dir=Path(self.ctx.task.workspace_dir), kind=kind) for rv in runs if not rv.error]
            table = build_agree_disagree_table(models)
            if tag.startswith("pre"):
                self.disagreements = len(table.disagreements)
            lines += ["", "## Change model (deterministic; a diff difference is an observation, not a mechanism)", ""]
            if kind == "diff":
                lines.append("- diff-level model (changed files and hunks; the Java change model does not apply to this task)")
                for m in models:
                    stats = ", ".join(f"{f} +{a}/-{r}" for f, (a, r) in sorted(m.line_stats().items())[:8])
                    lines.append(f"- {m.label}: {stats or 'no change'}")
            for d in table.disagreements[:8]:
                lines.append(f"- disagree [{d.get('kind')}]: {d.get('target')}")
            for gap in table.coverage_gaps[:6]:
                lines.append(f"- coverage gap: {json.dumps(gap, default=str)[:300]}")
            traces = self.launcher.traces_by_run
            ref = runs[0] if runs else None
            divs = 0
            for rv in runs[1:]:
                if ref is None or ref.run_id not in traces or rv.run_id not in traces:
                    continue
                # Outcomes are T0 only here (hidden outcomes never reach B1 before selection).
                dv = find_first_divergence(traces[ref.run_id], traces[rv.run_id],
                                           outcome_a=ref.t0_mandatory_passed, outcome_b=rv.t0_mandatory_passed)
                d = dv.to_dict()
                if d.get("index_a") is not None or d.get("index_b") is not None:
                    divs += int(bool(d.get("decisive")) or d.get("outcomes_differ") is None)
                    lines.append(f"- first divergence {ref.label} vs {rv.label}: {json.dumps(d, default=str)[:300]}")
            if tag.startswith("pre"):
                self.divergences = divs
        except Exception as exc:  # the change model is an observation aid; its failure is reported, not fatal
            lines.append(f"- change model unavailable: {type(exc).__name__}: {str(exc)[:200]}")
        self._extra[report.report_id] = "\n".join(lines) + "\n" if lines else ""
        self.log.append({"tag": tag, "arm": arm, "status": report.status, "rows": len(report.edit_rows)})
        return report

    def _analyze_bundle(self, tag: str, bundle: Any) -> tuple[Any, str]:
        """Injected analyzer, else the adaptive Sol-root analyzer (B-2) when configured, else deterministic.

        An adaptive analysis that fails (not a spend cap) falls back to the deterministic one and says so."""
        factory = self.runner.deps.analyzer_factory
        if factory is not None:
            analyzer = factory(self.ctx.task, tag)
            return analyzer.analyze(bundle), str(getattr(analyzer, "arm_name", type(analyzer).__name__))
        cfg = self.runner.cfg
        if cfg.adaptive_b1 and self.ctx.role_client is not None:
            from .pilot import make_adaptive_analyzer

            try:
                analyzer = make_adaptive_analyzer(
                    ledger=self.runner.deps.ledger, roles=cfg.roles, task_id=self.ctx.task.task_id, client=self.ctx.role_client,
                    replayed=cfg.replayed, log_dir=self.ctx.work / "b1_turns" / tag,
                )
                return analyzer.analyze(bundle), analyzer.arm_name
            except SpendCapReached:
                raise
            except Exception as exc:  # noqa: BLE001 - reported in the B1 log, analysis continues deterministically
                det = DeterministicDiffAnalyzer()
                return det.analyze(bundle), f"deterministic-diff (adaptive failed: {type(exc).__name__}: {str(exc)[:160]})"
        det = DeterministicDiffAnalyzer()
        return det.analyze(bundle), det.arm_name

    def render(self, report: Any) -> str:
        return R.default_render_report(report) + self._extra.get(report.report_id, "")


class _Lessons:
    """B-3 improver-library retrieval from the block-start version: feature-built query, value-ranked.

    With `lesson_randomization` (P5), each lesson retrieved for an editor stage is shown with the declared probability,
    from a seed of the task, stage, round and lesson (`core.lesson_randomization`). An omitted lesson is not rendered;
    the log entry then records `shown` (what the editors saw, the only lessons with exposures or citations) and
    `omitted` beside `selected` (everything retrieved), and `decisions` holds one staged row per decision (P16)."""

    def __init__(self, runner: EvoTaskRunner, ctx: _TaskCtx) -> None:
        self.runner, self.ctx = runner, ctx
        self.log: list[dict[str, Any]] = []
        self.decisions: list[dict[str, Any]] = []

    def lessons(self, stage: str, t: int) -> str | None:
        snap, ctx = self.ctx.snap, self.ctx
        if ctx.improver_view is None:
            return None
        from .b2_library import retrieve_improver_lessons
        from .store import KnowledgeStore

        store = KnowledgeStore(ctx.improver_view)
        repo = ctx.task.repository
        prof = ctx.adapter.profile if ctx.adapter is not None else None
        features = {"repository": repo, "failure_class": ctx.t.failure_class, "band": ctx.t.band, "component": stage}
        try:
            snapshot = store.load_snapshot(snap.improver_snapshot_id) if snap.improver_snapshot_id else None
            res, reports = retrieve_improver_lessons(
                store, features=features, scope=f"{snap.improver_scope}/{repo}", as_of_time=snap.as_of_time,
                domain=library_domain(repo, prof), task_type=_improver_task_type(prof), snapshot=snapshot,
                executor_epoch=snap.infra_epoch, top_k=5,
            )
        except Exception as exc:  # noqa: BLE001 - retrieval failure is logged; the editor works without lessons
            self.log.append({"stage": stage, "t": t, "error": f"{type(exc).__name__}: {exc}"[:200]})
            return None
        self.log.append({"stage": stage, "t": t, "no_match": res.no_match, "selected": list(res.selected_ids), "query": res.query})
        if res.no_match or not res.selected_ids:
            return None
        shown = self._include(stage, t, list(res.selected_ids))
        if not shown:
            return None  # every lesson omitted: the editors get no lessons file, as when nothing matched
        values = {str(r.get("lesson_id") or r.get("id") or ""): r for r in reports}
        cands_by_id = {c.record_id: c for c in res.candidates}
        lines = ["# Lessons from earlier tasks (improver library)", "",
                 "Ranked by outcome association: a heuristic value, not a causal estimate.",
                 "If you apply one of these lessons, cite it in your notes as `applied-lesson: <id>`.", ""]
        for lid in shown:
            les = store.get_lesson(lid)
            if les is not None:
                c = cands_by_id.get(lid)
                ep_note = " (unvalidated for this epoch)" if (c is not None and c.unvalidated_for_epoch) else ""
                lines += [f"## `{lid}`{ep_note}", f"- cue: {les.cue}", f"- lesson: {les.procedure}"]
                if lid in values:
                    lines.append(f"- value: {json.dumps(values[lid], default=str)[:300]}")
                lines.append("")
        return "\n".join(lines)

    def _include(self, stage: str, t: int, retrieved: list[str]) -> list[str]:
        """The retrieved lessons the stage's editors see: all of them, or (P5) those whose own decision shows them."""
        cfg = self.runner.cfg
        if not cfg.on("lesson_randomization"):
            return retrieved
        from .lesson_randomization import decision_row, improver_decision_seed

        rows = [decision_row(scope="improver", stage=stage, round_index=t, lesson_id=lid, rank=rank,
                             seed=improver_decision_seed(self.ctx.seed, stage, t, lid), p=cfg.lesson_inclusion_p)
                for rank, lid in enumerate(retrieved)]
        self.decisions.extend(rows)
        shown = [r["lesson_id"] for r in rows if r["shown"]]
        self.log[-1].update(shown=shown, omitted=[r["lesson_id"] for r in rows if not r["shown"]])
        return shown

    def staged_decisions(self, outcome: R.RecursionOutcome | None) -> list[dict[str, Any]]:
        """The inclusion rows, each with the candidates its stage produced (label -> run id; None: not rolled out)."""
        labels = sorted(st.label for st in outcome.stages) if outcome is not None else []
        out = []
        for d in self.decisions:
            cands: dict[str, str | None] = {}
            if outcome is not None:
                for lbl in _stage_labels(str(d["stage"]), int(d["round"]), labels):
                    rv = outcome.rollouts.get(lbl)
                    cands[lbl] = rv.run_id if rv is not None else None
            out.append({**d, "candidates": cands})
        return out


def cited_lessons(notes: str, shown: Sequence[str]) -> set[str]:
    """The shown lesson ids an editor's notes cite as applied (`applied-lesson: <id>`).

    Live editors (2026-12-10) wrote "(applied-lesson: les:18e919d144a8).", "applied-lesson: les:18e919d144a8." and
    "*Applied lesson `les:18e919d144a8`:*"; the earlier pattern kept the trailing punctuation and matched none of
    them. A shown id now counts when it directly follows the marker (any case, hyphen or space, markup allowed),
    alone or in a list, and is not the prefix of a longer id."""
    ids = sorted({str(i) for i in shown if i}, key=len, reverse=True)
    if not notes or not ids:
        return set()
    any_id = "|".join(re.escape(i) for i in ids)
    one = rf"[`*_]*(?:{any_id})(?![\w:])[`*_]*"
    rx = re.compile(rf"applied[\s-]+lessons?\b[\s:`*_(]*({one}(?:\s*(?:,|;|/|&|\band\b)\s*{one})*)", re.I)
    return {m for hit in rx.finditer(notes) for m in re.findall(rf"(?:{any_id})(?![\w:])", hit.group(1))}


def _stage_labels(stage: str, t: int, labels: Sequence[str]) -> list[str]:
    """The editor stages that received the lessons retrieved for (`stage`, round `t`)."""
    if stage == "propose":
        pat = r"(inv|dom)\d+" if t == 1 else rf"r{t}(inv|dom)"
    elif stage == "compose":
        pat = r"agg\d+" if t == 1 else rf"r{t}c"
    else:
        return []  # reflection runs after selection: no candidate run of its own
    return [lbl for lbl in labels if re.fullmatch(pat, lbl)]


DEFAULT_OUTCOME_ASSOCIATION_DELTA: float = 0.10


def improver_channel_events(
    log: Sequence[Mapping[str, Any]],
    outcome: R.RecursionOutcome,
    outcome_of: Callable[[RunView], float | None],
    *,
    base_outcomes: Sequence[float | None] | None = None,
    delta: float = DEFAULT_OUTCOME_ASSOCIATION_DELTA,
) -> list[dict[str, Any]]:
    """§2.3 events for improver lessons (Decision C: base-relative outcome association).

    Each lesson shown to an editor stage is an exposure; it is applied when that editor cites it
    (`applied-lesson: <id>`). Under lesson randomization (P5) a log entry's `shown` lists what the editors saw:
    an omitted lesson records no event and cannot be cited. Outcome association compares the stage's settled
    candidate outcome `q` against the task's settled base-run mean (`base_mean`) with declared margin `delta`
    (default 0.10):
    - `q - base_mean >= delta` → positive (`outcome_passed=True`, `outcome_association="positive"`);
    - `q - base_mean <= -delta` → negative (`outcome_passed=False`, `outcome_association="negative"`);
    - `|q - base_mean| < delta` → neutral (`outcome_passed=None`, `outcome_association="neutral"`:
      records exposure and application only, no outcome association);
    - missing candidate or base outcome → unavailable (`outcome_passed=None`).
    """
    if base_outcomes is None:
        base_rvs = [rv for lbl, rv in sorted(outcome.rollouts.items()) if lbl.startswith("base")]
        if base_rvs:
            raw_base: list[float | None] | None = [outcome_of(rv) for rv in base_rvs]
        else:
            raw_base = None  # standalone call without base runs
    else:
        raw_base = list(base_outcomes)
    settled_base = [float(x) for x in raw_base if x is not None] if raw_base is not None else []
    base_mean: float | None = round(sum(settled_base) / len(settled_base), 6) if settled_base else None
    stages = {st.label: st for st in outcome.stages}
    events: list[dict[str, Any]] = []
    for entry in log:
        shown = [str(x) for x in (entry["shown"] if "shown" in entry else entry.get("selected")) or ()]
        if not shown:
            continue
        for lbl in _stage_labels(str(entry.get("stage")), int(entry.get("t") or 1), sorted(stages)):
            cited = cited_lessons(stages[lbl].notes or "", shown)
            rv = outcome.rollouts.get(lbl)
            q = outcome_of(rv) if rv is not None else None
            diff: float | None = None
            if q is not None and base_mean is not None:
                diff = round(float(q) - base_mean, 6)
                if diff >= delta:
                    assoc, passed = "positive", True
                elif diff <= -delta:
                    assoc, passed = "negative", False
                else:
                    assoc, passed = "neutral", None
            elif q is not None and raw_base is None:
                # Backward-compatible standalone call with no base runs supplied.
                assoc, passed = ("positive", True) if float(q) >= 1.0 else ("negative", False)
            else:
                assoc, passed = "unavailable", None
            for lid in shown:
                events.append({
                    "lesson_id": lid,
                    "stage_label": lbl,
                    "applied": lid in cited,
                    "run_id": rv.run_id if rv is not None else None,
                    "outcome_passed": passed,
                    "outcome_association": assoc,
                    "candidate_outcome": q,
                    "base_mean": base_mean,
                    "outcome_delta": diff,
                    "delta_threshold": delta,
                })
    return events


def _rate(num: Any, den: Any) -> str:
    n, d = int(num or 0), int(den or 0)
    return f"{n / d:.2f} ({n}/{d})" if d else "–"


def _count(row: Mapping[str, Any], key: str) -> str:
    v = row.get(key)
    return str(int(v)) if isinstance(v, int) and not isinstance(v, bool) else "–"


def render_program_telemetry_md(task_rows: Sequence[Mapping[str, Any]], stream_table: Mapping[str, Any]) -> str:
    """Editor view `telemetry/programs.md`: C11 program use and runtime-oracle reliability per content hash.

    `task_rows` are this task's `EvoTaskRunner._program_reliability` rows; `stream_table` is the block-start state's
    `program_reliability.json`. Only the named counters are read: call counts by who invoked them (executor or hook),
    abstention, oracle-rejection and error rates, sub-calls dispatched / answered / refused, the kernel oracle's
    reliability (verified / checked answers) and the run-time sub-call checks. No semantic-correctness label (those
    come from hidden reference fixes and stay with the analysis), no hidden-test outcome and no task id is shown.
    """
    lines = [
        "# C11 program telemetry (runtime oracles only)",
        "",
        "Per program content hash (`programs/<name>/` = program.py + PROGRAM.md). `reliability` = answers the kernel",
        "oracle verified / answers it checked (abstentions make no checked claim). `checks` = sub-call answers the kernel",
        "could label at run time (pointers, relations, extracted fields) that were correct / scored. Calls are",
        "`executor` (the executor chose `evoh_program`) or `hook` (`policies/c11_hooks.json` made the harness run it).",
        "",
        "## This task's runs so far",
        "",
    ]
    if not task_rows:
        lines.append("No program was called in this task's runs so far.")
    else:
        lines += ["| program | hash | calls (executor / hook) | abstained | oracle rejected | errors | reliability | "
                  "sub-calls dispatched / answered / refused | checks correct |",
                  "|---|---|---|---|---|---|---|---|---|"]
        for r in task_rows:
            calls = int(r.get("calls") or 0)
            lines.append(
                f"| `{r.get('program')}` | `{str(r.get('program_hash'))[:16]}` | {calls} ({_count(r, 'executor_calls')} / "
                f"{_count(r, 'hook_calls')}) | {_rate(r.get('abstained'), calls)} | {_rate(r.get('oracle_rejected'), calls)} | "
                f"{_rate(r.get('errors'), calls)} | {_rate(r.get('oracle_passed'), r.get('oracle_checked'))} | "
                f"{_count(r, 'subcalls_dispatched')} / {_count(r, 'subcalls_answered')} / {_count(r, 'subcalls_refused')} | "
                f"{_rate(r.get('checks_correct'), r.get('checks_scored'))} |")
    lines += ["", "## Earlier tasks of this stream (block-start state)", ""]
    rows = sorted((str(h), v) for h, v in stream_table.items() if isinstance(v, Mapping))
    if not rows:
        lines.append("No program calls were committed before this block.")
    else:
        lines += ["| program | hash | tasks | calls (executor / hook) | abstained | oracle rejected | reliability | "
                  "sub-calls dispatched / answered | checks correct |",
                  "|---|---|---|---|---|---|---|---|---|"]
        for h, v in rows:
            calls = int(v.get("calls") or 0)
            tasks = v.get("tasks")
            lines.append(
                f"| `{v.get('program')}` | `{h[:16]}` | {len(tasks) if isinstance(tasks, list) else '–'} | {calls} "
                f"({_count(v, 'executor_calls')} / {_count(v, 'hook_calls')}) | "
                f"{_rate(v.get('abstained'), calls) if 'abstained' in v else '–'} | "
                f"{_rate(v.get('oracle_rejected'), calls) if 'oracle_rejected' in v else '–'} | "
                f"{_rate(v.get('oracle_passed'), v.get('oracle_checked'))} | "
                f"{_count(v, 'subcalls_dispatched')} / {_count(v, 'subcalls_answered')} | "
                f"{_rate(v.get('checks_correct'), v.get('checks_scored')) if 'checks_scored' in v else '–'} |")
        lines += ["", "`–`: not recorded (entries committed before the counter existed)."]
    return "\n".join(lines) + "\n"


class _Views:
    """Read-only evidence views for editor contexts (copies of authoritative records; §2.5, Tier C)."""

    def __init__(self, runner: EvoTaskRunner, ctx: _TaskCtx, fit: _Fitness, suite: Any | None, pdec: Any,
                 vdec: Mapping[str, Any], parent_entry: Any | None) -> None:
        self.runner, self.ctx, self.fit, self.suite = runner, ctx, fit, suite
        self.pdec, self.vdec, self.parent_entry = pdec, vdec, parent_entry

    def program_telemetry(self, outcome: R.RecursionOutcome) -> str:
        """`telemetry/programs.md`: this task's runs so far and the block-start state's per-hash table."""
        stream_table: Mapping[str, Any] = {}
        state_dir = getattr(self.ctx.snap, "state_dir", None)
        path = Path(state_dir) / "program_reliability.json" if state_dir else None
        if path is not None and path.is_file():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                stream_table = loaded if isinstance(loaded, Mapping) else {}
            except (OSError, ValueError):
                stream_table = {}
        return render_program_telemetry_md(self.runner._program_reliability(outcome.rollouts.values()), stream_table)

    def views(self, stage: str, t: int, outcome: R.RecursionOutcome) -> Mapping[str, str]:
        from .fitness import render_fitness_md

        out: dict[str, str] = {}
        if self.fit.enabled:
            for lbl, rv in sorted(outcome.rollouts.items()):
                rep = self.fit.raw_report(lbl, rv)
                if rep is not None:
                    desc = self.suite.descriptions() if self.suite is not None else None
                    out[f"fitness/{lbl}.md"] = render_fitness_md(rep, descriptions=desc)
        if self.suite is not None:
            lines = ["# Candidate-independent tests", "",
                     "Written from the task statement and the start state before any candidate existed.", ""]
            for test in self.suite.valid_tests():
                lines.append(f"- `{test.test_id}` ({test.kind}): {test.description}")
                out[f"probes/{_slug(test.test_id)}.java"] = test.source
            out["probes/README.md"] = "\n".join(lines) + "\n"
        arch = self.ctx.archive
        lines = ["# Archive view (block-start snapshot)", "", f"- parent: `{self.pdec.action}` (propensity {self.pdec.propensity})"]
        if self.parent_entry is not None:
            e = self.parent_entry
            lines += [f"- stratum: {e.stratum}; applications {e.applications}; re-execution score {e.reexecution_score}",
                      f"- lineage: {' <- '.join(x['tree_id'] for x in arch.lineage(e.tree_id))}"]
        lines += ["", "## Active parents", ""]
        for tid in self.ctx.snap.archive_active_ids:
            ent = arch.entries.get(tid)
            if ent is not None:
                ep = " [unvalidated_for_epoch]" if (self.ctx.snap.infra_epoch and ent.epoch and ent.epoch != self.ctx.snap.infra_epoch) else ""
                lines.append(f"- `{tid}` {ent.stratum}: applications {ent.applications}, posterior {round(ent.posterior_mean, 3)}{ep}")
        out["archive/README.md"] = "\n".join(lines) + "\n"
        out["telemetry/visibility.md"] = (
            "# Run-start visibility decision (B-5)\n\n"
            f"- action: {self.vdec.get('action')} (propensity {self.vdec.get('propensity')})\n"
            f"- policy version: {self.vdec.get('policy_version')}\n"
        )
        lid_md, _ = self.lid(outcome.rollouts)
        out["telemetry/lid.md"] = lid_md
        out["telemetry/programs.md"] = self.program_telemetry(outcome)
        return out

    def lid_satisfied(self, runs: Mapping[str, RunView], cache: dict[str, bool | None]) -> bool | None:
        """D-7 status of the base runs as a B3 feature: True/False when measured, None when unavailable
        (too few neighbours, no observable reward, no oracle-checked sub-calls); never a hidden outcome."""
        from .lid_telemetry import combine_lid_status

        missing = {lbl: rv for lbl, rv in runs.items() if rv.run_id not in cache}
        if missing:
            _, rows = self.lid(missing)
            for row in rows:
                cache[str(row["run_id"])] = row.get("lid_satisfied")
        if not runs:
            return None
        return combine_lid_status(cache.get(rv.run_id) for rv in runs.values())

    def lid(self, rollouts: Mapping[str, RunView]) -> tuple[str, list[dict[str, Any]]]:
        from .lid_telemetry import (
            REWARD_KIND_T0,
            compute_lid_for_run,
            observable_t0_reward,
            render_lid_md,
            subcall_checks_from_program_calls,
        )
        from .p_studies import _sidecar_session

        refs = list(self.runner.deps.lid_reference_runs()) if self.runner.deps.lid_reference_runs is not None else []
        ms = []
        for rv in rollouts.values():
            if rv.trajectory_path is None or not Path(rv.trajectory_path).is_file():
                continue
            # Observable inputs only: the run's T0 result against neighbours' T0 results, and the oracle
            # checks of its own C11 program sub-calls.
            ms.append(compute_lid_for_run(
                run_id=rv.run_id, epoch_id=self.ctx.snap.infra_epoch, trajectory_text=Path(rv.trajectory_path).read_text(encoding="utf-8", errors="replace"),
                run_reward=observable_t0_reward(rv.t0_mandatory_passed), reward_kind=REWARD_KIND_T0, reference_runs=refs,
                task_id=self.ctx.task.task_id,
                subcall_checks=subcall_checks_from_program_calls(_sidecar_session(Path(rv.run_dir)).get("program_calls") or ()),
            ))
        rows = [m.to_dict() if hasattr(m, "to_dict") else dict(m.__dict__) for m in ms]
        return render_lid_md(ms), rows

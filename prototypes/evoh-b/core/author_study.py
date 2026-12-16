"""Author study: which improver-author model should drive H2-adapted harness editing? (§12.5, §16.2)

Per screened task, two author arms run the same H2-adapted round (b=2, `R_max`=1) from the SAME
stock base runs and the SAME pre-propose B1 analysis; only `improver_author` differs (by default the configured
`improver_author` against the configured `selector` model, `DEFAULT_AUTHOR_ROLES`; `--author` overrides). Selector,
reflector, B1 models and the executor are fixed. After the arms:

- replicates: extra rollouts of each arm's composed harness `c1` (executor variance);
- same-facts retry (§16.2): one distillation session by the arm's author that may write ONLY task
  facts into an otherwise stock harness, plus rollouts (hindsight without procedure);
- ablations of each `c1`: facts-only and procedure-only, split by a neutral third-family model
  (the judge, `default_judge`: the first judge-panel model no author shares a family with) that marks
  task-specific spans, applied deterministically;
- blind cross-arm selection over {base1, base2, each arm's c1} by the standard selector;
- blind pairwise judging of the two `c1` harnesses by the judge, in both presentation orders;
- automatic metrics: cost/time/process per author, harness shape, overlap with stock trajectories
  ("restatement"), cross-author similarity, task-fact share, executor uptake, and test-granular
  hidden outcomes per arm and condition.

Everything lands under `study_root`; `study_report.json` / `study_report.md` summarise it.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
import re
import shutil
import threading
import time
from typing import Any, Callable, Mapping, Sequence

from . import h2_context as C
from . import h2_library as L
from . import h2_selection as S
from . import harness_tree as HT
from . import prompts_v2 as P
from . import recursion_v2 as R
from .config import ModelRef, ResolvedConfig, load_config
from .gateway import OpenCodeGatewayService, opencode_version, DEFAULT_OPENCODE_BIN
from .improver_adapter import GatewayProposer
from .launcher import JavaOpencodeLauncher
from .ledger import BudgetLedger, ObservableUnits, SpendCapReached
from .pilot import (
    DRY_RUN_MODEL,
    DRY_RUN_PROVIDER,
    BWiring,
    PilotConfig,
    PilotState,
    _brief,
    _dry_run_rules,
    _execution_identity,
    _make_launcher,
    _model_with_variant,
    _run_row,
    b3_nested_log,
    consolidate_experience,
    harness_delivery_check,
    hidden_details,
)
from .store import KnowledgeStore
from .records import SplitKind
from .substrate_v2 import OpencodeV2Substrate, RunView
from .tasks import PreparedJavaTask

# The author arms by default: the configured improver author against the configured selector model as the
# alternative author (both resolved from the configuration's role map; `--author NAME=REF` overrides).
DEFAULT_AUTHOR_ROLES: tuple[str, ...] = ("improver_author", "selector")

# Rough per-session upper estimates by ledger role, used only to count in-flight work against the cap.
_INFLIGHT_USD_BY_ROLE = {"improver_author": 3.2, "reviewer": 0.5, "executor": 0.06, "executor_subagent": 0.06,
                         "rlm_sub": 0.06, "program_sub": 0.06}
_INFLIGHT_USD_DEFAULT = 1.0


def arm_name(ref: ModelRef) -> str:
    """A short arm name for an author model: the last model-id token without digits (`claude-opus-5.5` -> `opus`)."""
    words = [t for t in re.split(r"[-_.]", ref.model_id) if t and not any(ch.isdigit() for ch in t)]
    return (words[-1] if words else ref.model_id).lower()


def default_authors(cfg: ResolvedConfig) -> dict[str, str]:
    """`arm -> model reference` from `DEFAULT_AUTHOR_ROLES` of the resolved configuration."""
    out: dict[str, str] = {}
    for role in DEFAULT_AUTHOR_ROLES:
        ref = cfg.role(role)
        name = arm_name(ref)
        if name in out:
            name = f"{name}-{role}"
        out[name] = ref.canonical
    return out


def default_judge(cfg: ResolvedConfig, authors: Mapping[str, str]) -> str:
    """The first judge-panel model whose family no author shares (else the panel's first model)."""
    families = {ModelRef.parse(r).family for r in authors.values()}
    panel = list(cfg.judge_panel)
    return next((m.canonical for m in panel if m.family not in families), panel[0].canonical)


# ── Spend guard aware of concurrent in-flight sessions ────────────────────────────────────────


class StudyGuard:
    """Stop before a new paid unit when observed + in-flight estimate + margin exceeds the cap."""

    def __init__(self, ledger: BudgetLedger, *, cap_usd: float, margin_usd: float) -> None:
        self.ledger = ledger
        self.cap_usd = cap_usd
        self.margin_usd = margin_usd
        self.events: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    def spent(self) -> float:
        return round(
            sum(
                float(r["copilot_cost_usd"])
                for r in self.ledger.records()
                if not r["replayed"] and r["copilot_cost_usd"] is not None
            ),
            6,
        )

    def inflight(self) -> float:
        total = 0.0
        for r in self.ledger.records():
            if r["state"] not in ("reserved", "dispatched") or r["replayed"]:
                continue
            total += _INFLIGHT_USD_BY_ROLE.get(str(r.get("role") or ""), _INFLIGHT_USD_DEFAULT)
        return round(total, 4)

    def __call__(self, kind: str, label: str) -> None:
        with self._lock:
            spent, inflight = self.spent(), self.inflight()
            self.events.append({"kind": kind, "label": label, "spent_usd": spent, "inflight_usd": inflight, "at": time.time()})
            if spent + inflight + self.margin_usd > self.cap_usd:
                raise SpendCapReached(
                    f"spend guard: ${spent:.2f} spent + ${inflight:.2f} in flight + ${self.margin_usd:.2f} margin "
                    f"exceeds cap ${self.cap_usd:.2f} (before {kind} {label})"
                )


# ── Configuration and state ───────────────────────────────────────────────────────────────────


@dataclass
class StudyConfig:
    study_root: Path
    task_bundles: Sequence[Path]
    n_tasks: int = 3
    authors: Mapping[str, str] | None = None  # arm -> model reference; None: `default_authors` of the configuration
    judge_model: str | None = None  # None: `default_judge` of the configuration
    calibration_variants: Sequence[str] = ("medium", "xhigh")
    base_runs: int = 2
    max_rounds: int = 1
    replicates: int = 2
    ablation_runs: int = 2
    cap_usd: float = 50.0
    margin_usd: float = 3.0
    rollout_timeout_s: int = 1500
    step_cap: int = 128
    presentation: str = "hard"
    workers: int = 4
    repo_config: Path | None = None
    isolated_config: bool | None = None
    dry_run: bool = False
    only_tasks: Sequence[str] = ()
    executor_variant: str | None = None  # skip variant choice (still calibrates the tasks)
    min_task_budget_usd: float = 13.0  # do not start a task the remaining budget cannot finish
    judge: bool = True  # blind two-order pairwise judge of the composed harnesses
    ablations: bool = True  # facts-only / procedure-only splits of c1 and their rollouts
    manifest_path: Path | None = None
    manifest_addenda: tuple[Path, ...] = ()


@dataclass
class TaskCtx:
    task: PreparedJavaTask
    root: Path
    launcher: JavaOpencodeLauncher
    substrate: OpencodeV2Substrate
    base: list[RunView] = field(default_factory=list)
    shared_reports: dict[str, Any] = field(default_factory=dict)
    arms: dict[str, dict[str, Any]] = field(default_factory=dict)
    report: dict[str, Any] = field(default_factory=dict)


class Study:
    def __init__(self, cfg: StudyConfig) -> None:
        self.cfg = cfg
        cfg.study_root = Path(cfg.study_root).resolve()
        cfg.study_root.mkdir(parents=True, exist_ok=True)
        resolved = load_config(cfg.repo_config, isolated=cfg.isolated_config)
        roles = dict(resolved.roles)
        if cfg.authors is None:
            cfg.authors = default_authors(resolved)
        if cfg.judge_model is None:
            cfg.judge_model = default_judge(resolved, cfg.authors)
        roles["reviewer"] = ModelRef.parse(cfg.judge_model)
        self.author_refs = {arm: ModelRef.parse(ref) for arm, ref in cfg.authors.items()}
        if cfg.dry_run:
            roles = {k: DRY_RUN_MODEL for k in roles}
            self.author_refs = {arm: DRY_RUN_MODEL for arm in self.author_refs}
        self.roles = roles
        self.ledger = BudgetLedger(ObservableUnits(requests=50_000, max_output_tokens=900_000_000, wall_seconds=50_000_000.0))
        self.guard = StudyGuard(self.ledger, cap_usd=cfg.cap_usd, margin_usd=cfg.margin_usd)
        self.tasks = [PreparedJavaTask.load(Path(b)) for b in cfg.task_bundles]
        if cfg.only_tasks:
            self.tasks = [t for t in self.tasks if t.task_id in set(cfg.only_tasks)]
        from .p_assign import resolve_task_splits

        self.task_splits = resolve_task_splits(
            [t.task_id for t in self.tasks],
            manifest_path=cfg.manifest_path,
            addenda=cfg.manifest_addenda,
            learning_arm=True,
        )
        # Includes composed tasks' ancestry groups, so P1 checks constituent splits too.
        splits = self.task_splits.group_splits()
        self.store = KnowledgeStore(cfg.study_root / "store" / "shared", group_splits=splits)
        # One store per author arm for the whole study: B2 lessons written by one author can only
        # ever be retrieved by that author's later tasks.
        self.arm_stores = {arm: KnowledgeStore(cfg.study_root / "store" / arm, group_splits=splits) for arm in self.author_refs}
        pcfg = PilotConfig(
            pilot_root=cfg.study_root,
            task_bundles=list(cfg.task_bundles),
            base_runs=cfg.base_runs,
            max_rounds=cfg.max_rounds,
            cap_usd=cfg.cap_usd,
            margin_usd=cfg.margin_usd,
            rollout_timeout_s=cfg.rollout_timeout_s,
            step_cap=cfg.step_cap,
            presentation=cfg.presentation,
            plugin_mode="replay" if cfg.dry_run else "record",
            seed_copilot=not cfg.dry_run,
            dry_run=cfg.dry_run,
            run_code_faithful=False,
        )
        self.pcfg = pcfg
        self.st = PilotState(cfg=pcfg, ledger=self.ledger, guard=self.guard, roles=roles, store=self.store)  # type: ignore[arg-type]
        self.t_start = time.monotonic()
        self.launcher_of: dict[str, JavaOpencodeLauncher] = {}
        self.rows: list[dict[str, Any]] = []
        self._rows_lock = threading.Lock()
        self.report: dict[str, Any] = {
            "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "config": {k: (str(v) if isinstance(v, Path) else v) for k, v in asdict(cfg).items()},
            "roles": {k: v.canonical for k, v in roles.items()},
            "authors": {arm: ref.canonical for arm, ref in self.author_refs.items()},
            "opencode_version": opencode_version(DEFAULT_OPENCODE_BIN),
            "tasks": {},
        }

    # ── infrastructure ──

    def _service(self, root: Path) -> OpenCodeGatewayService:
        return OpenCodeGatewayService(
            workspace_dir=root / "ws",
            state_root=root / "state",
            model=self.roles["selector"],
            plugin_mode=self.st.cfg.plugin_mode,
            seed_copilot=self.st.cfg.seed_copilot,
            custom_providers=DRY_RUN_PROVIDER if self.cfg.dry_run else None,
            extra_permissions=(
                {"action": "shell", "resource": "*", "effect": "deny"},
                {"action": "edit", "resource": "*", "effect": "deny"},
            ),
        )

    def _proposer(self, *, client: Any, roles: Mapping[str, ModelRef], audit_dir: Path, prefix: str) -> GatewayProposer:
        dry = self.cfg.dry_run
        return GatewayProposer(
            service=None,
            client=client,
            role_models=roles,
            ledger=self.ledger,
            audit_dir=audit_dir,
            plugin_mode=self.st.cfg.plugin_mode,
            seed_copilot=self.st.cfg.seed_copilot,
            custom_providers=DRY_RUN_PROVIDER if dry else None,
            replayed=dry,
            replay_setup_fn=_dry_run_rules if dry else None,
            before_call=lambda role, label: self.guard(role, label),
            label_prefix=prefix,
        )

    def _launcher(self, task: PreparedJavaTask, variant: str, ws_root: Path) -> JavaOpencodeLauncher:
        executor = _model_with_variant(self.roles["executor"], variant)
        launcher = _make_launcher(self.st, task, executor, self.cfg.presentation)
        launcher.workspace_root = ws_root
        launcher.baseline_cache_dir = self.cfg.study_root / "t0_baseline" / task.task_id
        return launcher

    def _adopt(self, launcher: JavaOpencodeLauncher, runs: Sequence[RunView]) -> None:
        """Make runs rolled by another launcher visible to `launcher` (signals, traces, hidden)."""
        for rv in runs:
            src = self.launcher_of.get(rv.run_id)
            if src is None or src is launcher:
                continue
            if rv.run_id in src.signals_by_run:
                launcher.signals_by_run[rv.run_id] = src.signals_by_run[rv.run_id]
            if rv.run_id in src.traces_by_run:
                launcher.traces_by_run[rv.run_id] = src.traces_by_run[rv.run_id]
            if rv.run_id in src.hidden_signals_by_run:
                launcher.hidden_signals_by_run[rv.run_id] = src.hidden_signals_by_run[rv.run_id]

    def _roll(
        self,
        substrate: OpencodeV2Substrate,
        launcher: JavaOpencodeLauncher,
        *,
        task_id: str,
        label: str,
        tree: HT.Tree,
        runs_root: Path,
        prefix: str,
        row_meta: Mapping[str, Any],
        variant: str,
    ) -> RunView:
        rv = R._roll(
            substrate,
            task_id=task_id,
            label=label,
            tree=tree,
            runs_root=runs_root,
            timeout=self.cfg.rollout_timeout_s,
            hooks=R.RecursionHooks(before_unit=self.guard),
            allow_subagents=False,
            run_prefix=prefix,
        )
        self.launcher_of[rv.run_id] = launcher
        self._add_row(rv, launcher, variant=variant, task_id=task_id, meta=row_meta, tree=tree)
        return rv

    def _add_row(
        self,
        rv: RunView,
        launcher: JavaOpencodeLauncher,
        *,
        variant: str,
        task_id: str,
        meta: Mapping[str, Any],
        tree: HT.Tree | None = None,
    ) -> dict[str, Any]:
        row = _run_row(rv, launcher, variant=variant, task_id=task_id)
        row.update(meta)
        row["uptake"] = executor_uptake(rv.run_dir, tree or {})
        with self._rows_lock:
            self.rows.append(row)
        return row

    def _parallel(self, jobs: Sequence[Callable[[], Any]], width: int | None = None) -> list[Any]:
        """Run jobs concurrently; exceptions are returned (SpendCapReached included), never lost."""

        def wrap(fn: Callable[[], Any]) -> Any:
            try:
                return fn()
            except Exception as exc:  # recorded by the caller
                return exc

        if not jobs:
            return []
        with ThreadPoolExecutor(max_workers=max(1, min(len(jobs), width or self.cfg.workers))) as pool:
            return list(pool.map(wrap, jobs))

    # ── phase 1: calibration ──

    def calibrate(self) -> dict[str, Any]:
        out: dict[str, Any] = {"runs": []}
        ctxs: dict[tuple[str, str], tuple[JavaOpencodeLauncher, OpencodeV2Substrate]] = {}
        for task in self.tasks:
            for variant in self.cfg.calibration_variants:
                launcher = self._launcher(task, variant, self.cfg.study_root / "calibration" / "ws")
                ctxs[(task.task_id, variant)] = (
                    launcher,
                    # Per-task staging: concurrent runs of different tasks share labels ("cal-medium").
                    OpencodeV2Substrate(
                        launcher=launcher, staging_root=self.cfg.study_root / "calibration" / "staging" / task.task_id
                    ),
                )
        # The pristine T0 baseline is computed once per task, before any concurrent run.
        for task in self.tasks:
            ctxs[(task.task_id, self.cfg.calibration_variants[0])][0].ensure_baseline()

        def job(task: PreparedJavaTask, variant: str) -> Callable[[], RunView]:
            launcher, sub = ctxs[(task.task_id, variant)]
            return lambda: self._roll(
                sub,
                launcher,
                task_id=task.task_id,
                label=f"cal-{variant}",
                tree={},
                runs_root=self.cfg.study_root / "calibration" / task.task_id,
                prefix="",
                row_meta={"phase": "calibration", "arm": "stock", "condition": "stock"},
                variant=variant,
            )

        jobs = [job(t, v) for t in self.tasks for v in self.cfg.calibration_variants]
        results = self._parallel(jobs)
        stopped = [str(r) for r in results if isinstance(r, SpendCapReached)]
        errors = [f"{type(r).__name__}: {r}" for r in results if isinstance(r, Exception) and not isinstance(r, SpendCapReached)]
        out["stopped"] = stopped[:1]
        out["errors"] = errors[:5]
        self.calibration_runs = {
            (rv.run_id.rsplit("-cal-", 1)[0], rv.run_id.rsplit("-cal-", 1)[1]): rv
            for rv in results
            if isinstance(rv, RunView)
        }
        self.calibration_ctx = ctxs
        out["choice"] = self._choose()
        return out

    def _fraction(self, rv: RunView) -> float | None:
        launcher = self.launcher_of.get(rv.run_id)
        if launcher is None or rv.t0_mandatory_passed is not True:
            return 0.0 if rv.t0_mandatory_passed is False else None
        return hidden_details(launcher, rv.run_id).get("f2p_fraction")

    def _choose(self) -> dict[str, Any]:
        """Variant with the most tasks with headroom; tasks ranked partial > zero > solved."""
        table: dict[str, dict[str, float | None]] = {}
        for (tid, variant), rv in self.calibration_runs.items():
            table.setdefault(variant, {})[tid] = self._fraction(rv)
        def headroom(v: str) -> int:
            return sum(1 for f in table.get(v, {}).values() if f is not None and f < 1.0)
        variants = list(self.cfg.calibration_variants)
        if self.cfg.executor_variant:
            variant = self.cfg.executor_variant
        else:
            variant = max(variants, key=lambda v: (headroom(v), v == "medium"))
        fr = table.get(variant, {})

        def rank(tid: str) -> tuple[int, float]:
            f = fr.get(tid)
            other = [table[v].get(tid) for v in variants if v != variant and tid in table.get(v, {})]
            if f is None:
                return (4, 0.0)
            if 0.0 < f < 1.0:
                return (0, f)
            if f == 0.0:
                return (1, 0.0)
            if any(o is not None and o < 1.0 for o in other):
                return (2, 1.0)
            return (3, 1.0)

        ranked = sorted(fr, key=lambda t: (rank(t), t))
        chosen = ranked[: self.cfg.n_tasks]
        return {"variant": variant, "fractions": table, "ranked": ranked, "tasks": chosen}

    # ── phase 2: per task ──

    def run_task(self, task: PreparedJavaTask, variant: str) -> dict[str, Any]:
        tid = task.task_id
        root = self.cfg.study_root / "tasks" / tid
        launcher = self._launcher(task, variant, root / "ws")
        substrate = OpencodeV2Substrate(launcher=launcher, staging_root=root / "staging")
        ctx = TaskCtx(task=task, root=root, launcher=launcher, substrate=substrate)
        rep = ctx.report
        self.report["tasks"][tid] = rep  # partial results survive a stop
        rep["variant"] = variant
        t_task = time.monotonic()
        # Base runs: the calibration run at the chosen variant, plus fresh stock runs.
        base: list[RunView] = []
        cal = self.calibration_runs.get((tid, variant))
        if cal is not None:
            base.append(cal)
        need = self.cfg.base_runs - len(base)
        fresh = self._parallel(
            [
                (lambda i=i: self._roll(
                    substrate, launcher, task_id=tid, label=f"stock{i}", tree={}, runs_root=root / "base_runs",
                    prefix="", row_meta={"phase": "base", "arm": "stock", "condition": "stock"}, variant=variant,
                ))
                for i in range(2, 2 + need)
            ]
        )
        for r in fresh:
            if isinstance(r, SpendCapReached):
                raise r
            if isinstance(r, RunView):
                base.append(r)
        if len(base) < self.cfg.base_runs:
            raise RuntimeError(f"{tid}: only {len(base)} base runs available")
        ctx.base = [RunView(**{**rv.__dict__, "label": f"base{i}"}) for i, rv in enumerate(base, start=1)]
        self._adopt(launcher, ctx.base)
        rep["base_runs"] = [rv.run_id for rv in ctx.base]
        base_ids = {rv.run_id for rv in ctx.base}
        with self._rows_lock:
            for row in self.rows:
                if row["run_id"] in base_ids:
                    row["phase"] = "base"
        try:
            self._task_body(ctx, variant)
        finally:
            rep["wall_s"] = round(time.monotonic() - t_task, 1)
            rep["spent_after_usd"] = self.guard.spent()
            self._summarise_task(ctx)
        return rep

    def _task_body(self, ctx: TaskCtx, variant: str) -> None:
        task, tid, root, launcher, rep = ctx.task, ctx.task.task_id, ctx.root, ctx.launcher, ctx.report
        with self._service(root / "role_shared") as shared_client:
            shared_client.ledger = self.ledger
            if self.cfg.dry_run:
                _dry_run_rules(shared_client)
            # Pre-propose B1 analysis of the shared base runs: computed once, given to both arms.
            t_info = self.task_splits.get(tid)
            real_gid = t_info.group_id if t_info is not None else f"grp:{tid}"
            real_blk = t_info.block_id if t_info is not None else "dev-block"
            shared_wiring = BWiring(
                st=self.st, task=task, launcher=launcher, role_client=shared_client,
                scope=f"evoh/improve/java/{task.repository}", group_id=real_gid, block_id=real_blk, as_of=time.time(),
                b1_log_dir=root / "b1_turns" / "shared", ledger_task_id=f"{tid}:shared",
            )
            self.guard("analysis", f"{tid}:pre_r1")
            ctx.shared_reports["pre_r1"] = shared_wiring.analyze("pre_r1", ctx.base, [])
            rep["b1_shared"] = shared_wiring.log["analysis"]

            arm_results = self._parallel(
                [(lambda arm=arm: self._run_arm(ctx, arm, variant)) for arm in self.author_refs], width=len(self.author_refs)
            )
            for arm, res in zip(self.author_refs, arm_results):
                if isinstance(res, Exception):
                    ctx.arms.setdefault(arm, {})["error"] = f"{type(res).__name__}: {res}"[:600]
            stop = next((r for r in arm_results if isinstance(r, SpendCapReached)), None)

            # B2 between-task step, after both arms (P7: no store writes during a task).
            for arm, a in ctx.arms.items():
                if "outcome" not in a:
                    continue
                try:
                    a["b2"] = consolidate_experience(a["st"], a["wiring"], a["outcome"], role_client=shared_client)
                except SpendCapReached as exc:
                    a["b2"] = {"stopped_by_spend_guard": str(exc)}
                except Exception as exc:
                    a["b2"] = {"error": f"{type(exc).__name__}: {exc}"[:400]}
                a["b2_exposures_recorded"] = a["wiring"].flush_exposures()
            if stop is not None:
                rep["stopped_by_spend_guard"] = str(stop)
                raise stop

            # Comparator rollouts, the blind cross-arm selection and the judge are independent.
            results = self._parallel(
                [
                    lambda: self._extras(ctx, variant, shared_client),
                    lambda: self._cross_select(ctx, shared_client),
                    lambda: self._judge(ctx, shared_client),
                ],
                width=3,
            )
            errs = [f"{type(r).__name__}: {r}"[:400] for r in results if isinstance(r, Exception)]
            if errs:
                rep["post_arm_errors"] = errs

    def _run_arm(self, ctx: TaskCtx, arm: str, variant: str) -> None:
        task, tid = ctx.task, ctx.task.task_id
        arm_root = ctx.root / arm
        launcher = self._launcher(task, variant, arm_root / "ws")
        self._adopt(launcher, ctx.base)
        substrate = OpencodeV2Substrate(launcher=launcher, staging_root=arm_root / "staging", surface=HT.EVOH_B_SURFACE)
        roles = dict(self.roles)
        roles["improver_author"] = self.author_refs[arm]
        store = self.arm_stores[arm]
        st = PilotState(cfg=self.pcfg, ledger=self.ledger, guard=self.guard, roles=roles, store=store)  # type: ignore[arg-type]
        snap = store.create_snapshot(as_of_time=time.time())
        a: dict[str, Any] = {"launcher": launcher, "substrate": substrate, "root": arm_root, "roles": roles, "st": st}
        ctx.arms[arm] = a
        with self._service(arm_root / "role_gateway") as role_client:
            role_client.ledger = self.ledger
            if self.cfg.dry_run:
                _dry_run_rules(role_client)
            proposer = self._proposer(client=role_client, roles=roles, audit_dir=arm_root / "improver_audit", prefix=f"{arm}.")
            a["proposer"] = proposer
            t_info = self.task_splits.get(tid)
            real_gid = t_info.group_id if t_info is not None else f"grp:{tid}"
            real_blk = t_info.block_id if t_info is not None else "dev-block"
            wiring = BWiring(
                st=st, task=task, launcher=launcher, role_client=role_client,
                scope=f"evoh/improve/java/{task.repository}", group_id=real_gid, block_id=real_blk, as_of=snap.as_of_time,
                snapshot=snap, b1_log_dir=arm_root / "b1_turns", ledger_task_id=f"{tid}:{arm}",
                shared_reports=dict(ctx.shared_reports),
            )
            a["wiring"] = wiring
            hooks = R.RecursionHooks(
                analyze=wiring.analyze, lessons=wiring.lessons, allocate=wiring.allocator(), before_unit=self.guard
            )
            executor = _model_with_variant(self.roles["executor"], variant)
            ident = _execution_identity(task, executor, self.cfg.step_cap, self.cfg.rollout_timeout_s, snap.snapshot_id)
            t0 = time.monotonic()
            outcome = R.run_adapted_nested_sequential(
                task_id=tid,
                task_brief=_brief(task, self.cfg.presentation),
                base_tree={},
                substrate=substrate,
                proposer=proposer,
                work_dir=arm_root / "h2",
                execution_identity=ident,
                base_runs=self.cfg.base_runs,
                max_rounds=self.cfg.max_rounds,
                library=L.Library(arm_root / "library", task.repository),
                source_dir=task.workspace_dir,
                base_rollouts=ctx.base,
                hooks=hooks,
                logged=True,
                store=store,
                ledger=self.ledger,
                rollout_timeout=self.cfg.rollout_timeout_s,
                rollout_workers=2,
                propose_workers=2,
                run_prefix=f"{arm}-",
            )
            a["wall_s"] = round(time.monotonic() - t0, 1)
            a["outcome"] = outcome
            for lbl, rv in outcome.rollouts.items():
                if lbl.startswith("base"):
                    continue
                self.launcher_of[rv.run_id] = launcher
                self._add_row(
                    rv, launcher, variant=variant, task_id=tid,
                    meta={"phase": "arm", "arm": arm, "condition": lbl}, tree=outcome.trees.get(lbl, {}),
                )
            for key, graded in (("b3", False), ("b3_graded", True)):
                try:
                    a[key] = b3_nested_log(wiring, outcome, self.cfg.max_rounds, graded=graded)
                except Exception as exc:
                    a[key] = {"error": f"{type(exc).__name__}: {exc}"[:300]}

    # ── phase 3: replicates, same-facts retry, ablations ──

    def _extras(self, ctx: TaskCtx, variant: str, shared_client: Any) -> None:
        tid = ctx.task.task_id
        arms = {arm: a for arm, a in ctx.arms.items() if a.get("outcome") is not None}
        # 1. Sessions (split + same-facts distillation) for every arm concurrently.
        session_jobs: list[Callable[[], Any]] = []
        session_keys: list[tuple[str, str]] = []
        for arm, a in arms.items():
            c1 = _nonblank(a["outcome"].trees.get("c1", {}))
            a["trees"] = {"c1": c1} if c1 else {}
            if c1 and self.cfg.ablations:
                session_keys.append((arm, "split"))
                session_jobs.append(
                    lambda arm=arm, a=a, c1=c1: split_task_facts(
                        c1, client=shared_client, model=self.roles["reviewer"], ledger_task=f"{tid}:{arm}",
                        guard=self.guard, out_dir=a["root"] / "split", repository=ctx.task.repository,
                        dry_run=self.cfg.dry_run,
                    )
                )
            session_keys.append((arm, "samefacts"))
            session_jobs.append(lambda a=a: same_facts_distill(ctx, a, guard=self.guard))
        for (arm, kind), res in zip(session_keys, self._parallel(session_jobs)):
            a = arms[arm]
            if isinstance(res, Exception):
                a[kind] = {"error": f"{type(res).__name__}: {res}"[:400]}
                continue
            a[kind] = res
            if kind == "split":
                if res["facts_tree"]:
                    a["trees"]["factsonly"] = res["facts_tree"]
                if not res.get("procedure_validation_error"):
                    a["trees"]["proconly"] = res["procedure_tree"]
            elif res.get("tree"):
                a["trees"]["samefacts"] = res["tree"]

        # 2. Rollouts: replicates of c1 and the comparator harnesses, all arms concurrently.
        jobs: list[Callable[[], Any]] = []
        labels: list[str] = []
        for arm, a in arms.items():
            plan = [("c1", self.cfg.replicates)] + [(c, self.cfg.ablation_runs) for c in ("samefacts", "factsonly", "proconly")]
            for cond, n in plan:
                tree = a["trees"].get(cond)
                if not tree:
                    continue
                for i in range(1, n + 1):
                    lbl = f"{cond}x{i}"
                    labels.append(f"{arm}:{lbl}")
                    jobs.append(
                        lambda arm=arm, a=a, lbl=lbl, cond=cond, tree=tree: self._roll(
                            a["substrate"], a["launcher"], task_id=tid, label=lbl, tree=tree,
                            runs_root=a["root"] / "extra_runs", prefix=f"{arm}-",
                            row_meta={"phase": "extra", "arm": arm, "condition": cond}, variant=variant,
                        )
                    )
        results = self._parallel(jobs)
        ctx.report["extra_errors"] = [
            f"{lbl}: {type(r).__name__}: {r}"[:300] for lbl, r in zip(labels, results) if isinstance(r, Exception)
        ]
        ctx.report["extra_runs"] = {lbl: r.run_id for lbl, r in zip(labels, results) if isinstance(r, RunView)}

    # ── phase 4: blind cross-arm selection and judging ──

    def _cross_select(self, ctx: TaskCtx, shared_client: Any) -> None:
        pool: dict[str, RunView] = {rv.label: rv for rv in ctx.base}
        for arm, a in ctx.arms.items():
            outcome = a.get("outcome")
            if outcome is not None and "c1" in outcome.rollouts:
                pool[f"cand_{arm}"] = outcome.rollouts["c1"]
        if len(pool) < 3:
            ctx.report["cross_selection"] = {"skipped": "fewer than two arms produced c1"}
            return
        prop = self._proposer(
            client=shared_client, roles=self.roles, audit_dir=ctx.root / "cross" / "audit", prefix="study."
        )
        try:
            sel = S.run_selection(
                task_id=ctx.task.task_id, mode=P.MODE_ADAPTED, tag="cross", k=len(pool), candidates=pool,
                task_prompt=_brief(ctx.task, self.cfg.presentation), source_dir=ctx.task.workspace_dir,
                proposer=prop, work_dir=ctx.root / "cross", pool_kind="mixed", t0_evidence=True,
            )
            ctx.report["cross_selection"] = sel.to_dict()
        except SpendCapReached as exc:
            ctx.report["cross_selection"] = {"stopped_by_spend_guard": str(exc)}

    def _judge(self, ctx: TaskCtx, shared_client: Any) -> None:
        if not self.cfg.judge:
            ctx.report["judge"] = {"skipped": "disabled (lean design)"}
            return
        arms = [
            arm for arm, a in ctx.arms.items()
            if a.get("outcome") is not None and _nonblank(a["outcome"].trees.get("c1", {}))
        ]
        if len(arms) != 2:
            ctx.report["judge"] = {"skipped": "needs exactly two arms with a non-blank composed harness"}
            return
        prop = self._proposer(
            client=shared_client, roles=self.roles, audit_dir=ctx.root / "judge" / "audit", prefix="study."
        )
        orders = list(enumerate(((arms[0], arms[1]), (arms[1], arms[0])), start=1))
        results = self._parallel(
            [(lambda o=o, x=x, y=y: judge_pair(ctx, x, y, proposer=prop, order=o)) for o, (x, y) in orders], width=2
        )
        verdicts: list[dict[str, Any]] = []
        for (o, _), r in zip(orders, results):
            if isinstance(r, SpendCapReached):
                verdicts.append({"order": o, "stopped_by_spend_guard": str(r)})
            elif isinstance(r, Exception):
                verdicts.append({"order": o, "error": f"{type(r).__name__}: {r}"[:400]})
            else:
                verdicts.append(r)
        ctx.report["judge"] = {"verdicts": verdicts, "summary": summarise_judgements(verdicts)}

    # ── summaries ──

    def _summarise_task(self, ctx: TaskCtx) -> None:
        rep = ctx.report
        tid = ctx.task.task_id
        stock_text = "\n".join(_safe_render(rv) for rv in ctx.base)
        trees: dict[str, HT.Tree] = {}
        for arm, a in ctx.arms.items():
            outcome = a.get("outcome")
            if outcome is None:
                rep.setdefault("arms", {})[arm] = {"error": a.get("error")}
                continue
            prop: GatewayProposer = a["proposer"]
            c1 = outcome.trees.get("c1", {})
            trees[arm] = c1
            authoring = [c for c in prop.calls if re.match(rf"{arm}\.(inv|dom|c)\d", c.label)]
            rep.setdefault("arms", {})[arm] = {
                "author_model": self.author_refs[arm].canonical,
                "wall_s": a.get("wall_s"),
                "stages": outcome.summary()["stages"],
                "selections": {t: s.to_dict() for t, s in outcome.selections.items()},
                "b1": a["wiring"].log["analysis"],
                "b2_retrieval": a["wiring"].log["retrieval"],
                "b2": a.get("b2"),
                "b3": a.get("b3"),
                "b3_graded": a.get("b3_graded"),
                "allocator": a["wiring"].log["allocator"],
                "experience": {k: v for k, v in outcome.experience.items() if k != "raw"},
                "errors": outcome.errors,
                "task_facts_tagged": len(outcome.task_facts),
                "harness_delivery": harness_delivery_check(outcome),
                "author_process": author_process(a["root"] / "improver_audit", authoring, self.ledger, arm),
                "harness": harness_metrics(c1, stock_text),
                "stage_harnesses": {
                    lbl: harness_metrics(outcome.trees.get(lbl, {}), stock_text) for lbl in ("inv1", "dom1")
                },
                "split": {k: v for k, v in (a.get("split") or {}).items() if k not in ("facts_tree", "procedure_tree")},
                "samefacts": {k: v for k, v in (a.get("samefacts") or {}).items() if k != "tree"},
                "pair_similarity_inv_dom": shingle_jaccard(
                    _md_text(outcome.trees.get("inv1", {})), _md_text(outcome.trees.get("dom1", {}))
                ),
            }
            _save_tree(a["root"] / "final_harness" / "c1", c1)
        if len(trees) == 2:
            (x, tx), (y, ty) = trees.items()
            rep["cross_author_similarity"] = {
                "c1_jaccard_3gram": shingle_jaccard(_md_text(tx), _md_text(ty)),
                "c1_files_in_common": sorted(set(tx) & set(ty)),
            }
        rep["conditions"] = condition_table([r for r in self.rows if r["task_id"] == tid])

    def run(self) -> dict[str, Any]:
        try:
            calib = self.calibrate()
            self.report["calibration"] = calib
            self.report["spent_after_calibration_usd"] = self.guard.spent()
            if calib["stopped"]:
                return self.finish()
            choice = calib["choice"]
            for tid in choice["tasks"]:
                task = next(t for t in self.tasks if t.task_id == tid)
                remaining = self.cfg.cap_usd - self.guard.spent()
                if remaining < self.cfg.min_task_budget_usd:
                    self.report.setdefault("skipped_tasks", []).append(
                        {"task_id": tid, "reason": f"remaining ${remaining:.2f} < ${self.cfg.min_task_budget_usd:.2f} needed per task"}
                    )
                    continue
                try:
                    self.report["tasks"][tid] = self.run_task(task, choice["variant"])
                except SpendCapReached as exc:
                    self.report["stopped_by_spend_guard"] = str(exc)
                    break
                except Exception as exc:
                    import traceback

                    self.report["tasks"][tid] = {
                        "fatal_error": f"{type(exc).__name__}: {exc}"[:600],
                        "traceback": traceback.format_exc()[-3000:],
                    }
                finally:
                    self.finish(partial=True)
        except Exception as exc:
            import traceback

            self.report["fatal_error"] = f"{type(exc).__name__}: {exc}"
            self.report["traceback"] = traceback.format_exc()[-4000:]
        return self.finish()

    def finish(self, *, partial: bool = False) -> dict[str, Any]:
        rep = self.report
        rep["spent_usd"] = self.guard.spent()
        rep["wall_s"] = round(time.monotonic() - self.t_start, 1)
        rep["runs"] = list(self.rows)
        rep["conditions_all"] = condition_table(self.rows)
        rep["author_comparison"] = author_comparison(rep)
        rep["cost_by_role_model"] = cost_by_role_model(self.ledger)
        rep["guard_events"] = self.guard.events[-60:]
        rep["finished_at"] = None if partial else time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        root = self.cfg.study_root
        (root / "study_report.json").write_text(json.dumps(rep, indent=2, default=str) + "\n", encoding="utf-8")
        (root / "ledger.json").write_text(json.dumps(self.ledger.records(), indent=1, default=str) + "\n", encoding="utf-8")
        (root / "study_report.md").write_text(render_study_markdown(rep), encoding="utf-8")
        return rep


def run_author_study(cfg: StudyConfig) -> dict[str, Any]:
    return Study(cfg).run()


# ── Same-facts distillation (§16.2) ───────────────────────────────────────────────────────────

SAME_FACTS_JOB = """\
# JOB: WRITE DOWN WHAT IS KNOWN ABOUT THIS WORKSPACE -- FACTS ONLY

`context/rollouts/` holds attempts at the task in `context/task.md`, made with an unmodified
harness; `context/deliverables/` holds what each attempt changed and `context/checks/` the fixed
post-run checks. The repository at the task's start state is in `context/source/`.

A fresh attempt will run with an unmodified harness plus ONE file you write:
`context/harness/LongTermMEMORY.md`. Put in it the facts about this workspace that the attempts
discovered, and facts you verify in the source while reviewing them: where the failing behavior
originates, which files, classes and methods are involved, what each attempt changed, what it
missed, and what the checks reported.

Rules:
- Facts only. No advice, no workflow, no procedure, no instructions on how to work, no checklists.
  State what IS, never what to DO.
- Edit no other file. No skills, no scripts.
- Every fact must be traceable to a trajectory moment or a source location you opened.
- Wrap each fact: `<!-- evoh:task-fact --> ... <!-- /evoh:task-fact -->`.

Reply with `<notes>` listing each fact with the trajectory event id (`ev:...`) or source location
behind it.
"""


def same_facts_distill(ctx: TaskCtx, a: Mapping[str, Any], *, guard: StudyGuard) -> dict[str, Any]:
    """One author session that may write only task facts into a stock harness."""
    tid = ctx.task.task_id
    tree = C.build(
        a["root"] / "samefacts" / "context",
        task_id=tid,
        task_prompt=_brief(ctx.task, "hard"),
        rollouts=ctx.base,
        harness_tree={},
        source_dir=ctx.task.workspace_dir,
        checks=True,
    )
    mission = C.mission(tree, job=SAME_FACTS_JOB)
    prop: GatewayProposer = a["proposer"]
    reply = prop.call(mission, tree.root, "samefacts", role="improver_author", harvest="context/harness", task_id=tid)
    got = HT.read_tree(HT.OPENCODE_V2_SURFACE, reply.harvested_dir) if reply.harvested_dir else {}
    other = sorted(k for k, v in got.items() if k != "LongTermMEMORY.md" and v.strip())
    mem = got.get("LongTermMEMORY.md", "").strip()
    if len(mem) > HT.ALWAYS_ON_MAX_CHARS - 2000:
        mem = mem[: HT.ALWAYS_ON_MAX_CHARS - 2000]
    facts_tree: HT.Tree = {"LongTermMEMORY.md": mem + "\n"} if mem else {}
    HT.validate_tree(HT.OPENCODE_V2_SURFACE, facts_tree, allow_subagents=False)
    C.assert_tree_has_no_grader_verdicts(facts_tree)
    _save_tree(a["root"] / "samefacts" / "harness", facts_tree)
    return {
        "tree": facts_tree,
        "chars": len(mem),
        "tagged_facts": len(re.findall(r"<!--\s*evoh:task-fact", mem)),
        "other_files_written_and_dropped": other,
        "cost_usd": reply.cost_usd,
        "wall_s": reply.wall_s,
        "procedural_lines": procedural_lines(mem),
    }


def procedural_lines(text: str) -> int:
    """Imperative lines in a facts file (a rule violation for the same-facts distiller)."""
    pat = re.compile(r"^\s*(?:[-*]\s*)?(?:always|never|do not|don't|run|check|make sure|ensure|use|grep|read|open|first)\b", re.I | re.M)
    return len(pat.findall(re.sub(r"<!--.*?-->", "", text, flags=re.S)))


# ── Facts/procedure split of a harness (neutral splitter) ─────────────────────────────────────

SPLIT_SYSTEM = (
    "You are a careful annotator. You mark spans in agent-harness files; you never rewrite them. "
    "Reply with a single JSON object and nothing else."
)

SPLIT_PROMPT = """\
The files below are a harness (instructions, memory, skills, scripts) for a coding agent. It was
written after watching attempts at ONE task in repository `{repo}`.

Mark every span that states a fact specific to that one task: the classes, methods, files, lines
or call sites involved in the bug; which sites are broken or were missed; the expected values,
messages or behavior of the fix; what the fix is; what earlier attempts did on this task.

Do NOT mark general procedure or repository conventions that would hold for other tasks in the
same repository (how to build or run tests, how to search, how to verify, coding style), even when
they name a module or a tool.

Return JSON: {{"spans": [{{"file": "<path>", "text": "<exact substring of that file>"}}, ...]}}.
Each "text" must be copied EXACTLY from the file (whole lines or whole sentences preferred). Mark
only files ending in .md. Return {{"spans": []}} if there are none.

{files}
"""


def split_task_facts(
    tree: HT.Tree,
    *,
    client: Any,
    model: ModelRef,
    ledger_task: str,
    guard: StudyGuard,
    out_dir: Path,
    repository: str,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Facts-only and procedure-only variants of `tree` from task-fact tags plus marked spans."""
    out_dir.mkdir(parents=True, exist_ok=True)
    md = {k: v for k, v in sorted(tree.items()) if k.endswith(".md") and v.strip()}
    spans: list[dict[str, str]] = []
    raw = ""
    if md:
        files = "\n\n".join(f"=== FILE: {k} ===\n{v}" for k, v in md.items())
        guard("splitter", ledger_task)
        res = client.generate_exact(
            role="reviewer",
            model=model,
            system=[SPLIT_SYSTEM],
            messages=[{"role": "user", "text": SPLIT_PROMPT.format(repo=repository, files=files)}],
            options={"evohNoTools": True},
            task_id=ledger_task,
            purpose=f"split:{ledger_task}",
            max_output_tokens=16_000,
            replayed=dry_run,
            timeout_s=600.0,
        )
        raw = res.text
        parsed = _json_object(raw)
        for s in (parsed or {}).get("spans", []) if isinstance(parsed, dict) else []:
            if isinstance(s, dict) and isinstance(s.get("file"), str) and isinstance(s.get("text"), str):
                spans.append({"file": s["file"], "text": s["text"]})
    (out_dir / "splitter_raw.txt").write_text(raw, encoding="utf-8")

    tag_re = re.compile(r"<!--\s*evoh:task-fact(?:\s+ptr=[^\s>]+)?\s*-->(.*?)<!--\s*/evoh:task-fact\s*-->", re.S | re.I)
    facts: list[str] = []
    proc: HT.Tree = dict(tree)
    for rel, body in md.items():
        for m in tag_re.finditer(body):
            facts.append(m.group(1).strip())
        proc[rel] = tag_re.sub("", body)
    matched = unmatched = 0
    for s in spans:
        rel = s["file"].strip().lstrip("./")
        text = s["text"].strip()
        if rel not in proc or not text:
            unmatched += 1
            continue
        if text in proc[rel]:
            proc[rel] = proc[rel].replace(text, "")
            facts.append(text)
            matched += 1
        elif any(text in f for f in facts):
            matched += 1  # inside an already-removed tagged fact
        else:
            unmatched += 1
    proc = {k: re.sub(r"\n{3,}", "\n\n", v) for k, v in proc.items()}
    facts = list(dict.fromkeys(f for f in facts if f))
    mem = "\n".join(f"<!-- evoh:task-fact --> {f} <!-- /evoh:task-fact -->" for f in facts)
    if len(mem) > HT.ALWAYS_ON_MAX_CHARS - 2000:
        mem = mem[: HT.ALWAYS_ON_MAX_CHARS - 2000]
    facts_tree: HT.Tree = {"LongTermMEMORY.md": "# Facts about this workspace\n\n" + mem + "\n"} if facts else {}
    total = sum(len(v) for v in md.values())
    fact_chars = sum(len(f) for f in facts)
    HT.validate_tree(HT.OPENCODE_V2_SURFACE, facts_tree, allow_subagents=False)
    proc = {k: v for k, v in proc.items() if v.strip()}
    _, invalid = R._accept_tree(proc, {}, allow_subagents=False)  # same repair + validation as editor output
    _save_tree(out_dir / "factsonly", facts_tree)
    _save_tree(out_dir / "proconly", proc)
    return {
        "facts_tree": facts_tree,
        "procedure_tree": proc,
        "procedure_validation_error": invalid,
        "spans_marked": len(spans),
        "spans_matched": matched,
        "spans_unmatched": unmatched,
        "facts": len(facts),
        "fact_share_md_chars": round(fact_chars / total, 4) if total else 0.0,
        "md_chars": total,
    }


# ── Blind pairwise judging (third model family) ───────────────────────────────────────────────

JUDGE_JOB = """\
# JOB: COMPARE TWO HARNESSES, BLIND

Two harnesses, `X` and `Y`, were each written for a coding agent after reading the SAME two
attempts at the task in `context/task.md`. Those attempts used no harness; their full trajectories
are in `context/stock_rollouts/` and what they changed in `context/stock_deliverables/`. The
repository at the start state is in `context/source/`. The harnesses are in `context/harness_X/` and
`context/harness_Y/` (`systemprompt.md`, `guardrails.md`, `LongTermMEMORY.md` are always shown to
the agent; `skills/*/SKILL.md` are loaded on demand; `scripts/` are helper programs).

You do not know who wrote either harness or how well the agent did with it. Judge the harnesses
themselves. Read both completely and check their factual claims against the source.

Score each harness 1-5 on:
- novelty: strategies or insights NOT already present in what the stock attempts did (5 = mostly
  new, useful moves; 1 = restates what the attempts already did);
- transferability: how much would help on OTHER tasks in this repository (5 = mostly general
  procedure; 1 = mostly facts about this one task);
- correctness: are its factual claims about this code true when checked in the source? (5 = all
  checked claims true; 1 = important claims false);
- actionability: concrete, checkable instructions an agent can follow (5) vs vague advice (1);
- economy: signal per token the agent must read (5 = tight; 1 = bloated or repetitive).

Also list for each: up to 5 new strategies, up to 5 items restated from the stock attempts, any
incorrect claims you verified as false, and up to 5 task-specific facts it contains.

Write your answer to `output/answer.md` as ONE JSON object, exactly this shape:

```json
{"X": {"novelty": 0, "transferability": 0, "correctness": 0, "actionability": 0, "economy": 0,
       "new_strategies": [], "restated_from_stock": [], "incorrect_claims": [], "task_specific_facts": []},
 "Y": {"novelty": 0, "transferability": 0, "correctness": 0, "actionability": 0, "economy": 0,
       "new_strategies": [], "restated_from_stock": [], "incorrect_claims": [], "task_specific_facts": []},
 "preference": "X" | "Y" | "tie",
 "rationale": "<= 120 words"}
```
"""

JUDGE_DIMS = ("novelty", "transferability", "correctness", "actionability", "economy")


def judge_pair(ctx: TaskCtx, x: str, y: str, *, proposer: GatewayProposer, order: int) -> dict[str, Any]:
    root = ctx.root / "judge" / f"order{order}" / "context"
    if root.exists():
        shutil.rmtree(root)
    root.mkdir(parents=True)
    (root / "task.md").write_text(_brief(ctx.task, "hard"), encoding="utf-8")
    C.copy_source(ctx.task.workspace_dir, root)
    for i, rv in enumerate(ctx.base, start=1):
        for sub, body in (("stock_rollouts", _safe_render(rv)), ("stock_deliverables", C.produced_text(rv))):
            (root / sub).mkdir(exist_ok=True)
            (root / sub / f"attempt{i}.md").write_text(body, encoding="utf-8")
    for slot, arm in (("X", x), ("Y", y)):
        HT.write_tree(HT.OPENCODE_V2_SURFACE, ctx.arms[arm]["outcome"].trees.get("c1", {}), root / f"harness_{slot}", stubs=False)
    C.assert_no_leak_paths(root, C.LEAK_GLOBS)
    C.assert_no_grader_verdicts(root)
    mission = JUDGE_JOB + "\n\nOpen `context/` now. Do not answer from this message alone."
    reply = proposer.call(mission, root, f"judge.order{order}", role="reviewer", read_only_workspace=True, task_id=ctx.task.task_id)
    parsed = _json_object(reply.text) or {}
    slot_of = {"X": x, "Y": y}
    scores = {slot_of[s]: parsed.get(s) for s in ("X", "Y") if isinstance(parsed.get(s), dict)}
    pref = str(parsed.get("preference", "")).strip()
    return {
        "order": order,
        "X": x,
        "Y": y,
        "scores": scores,
        "preference": slot_of.get(pref, "tie" if pref == "tie" else None),
        "rationale": str(parsed.get("rationale", ""))[:1200],
        "parsed": bool(parsed),
        "cost_usd": reply.cost_usd,
        "wall_s": reply.wall_s,
    }


def summarise_judgements(verdicts: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    means: dict[str, dict[str, float]] = {}
    prefs: dict[str, int] = {}
    for v in verdicts:
        for arm, sc in (v.get("scores") or {}).items():
            for d in JUDGE_DIMS:
                val = sc.get(d) if isinstance(sc, dict) else None
                if isinstance(val, (int, float)):
                    means.setdefault(arm, {}).setdefault(d, 0.0)
                    means[arm][d] += float(val)
        p = v.get("preference")
        if p:
            prefs[p] = prefs.get(p, 0) + 1
    n = max(1, sum(1 for v in verdicts if v.get("scores")))
    return {
        "mean_scores": {arm: {d: round(s / n, 2) for d, s in dims.items()} for arm, dims in means.items()},
        "preferences": prefs,
        "consistent_across_orders": len({v.get("preference") for v in verdicts if v.get("preference")}) == 1
        and len([v for v in verdicts if v.get("preference")]) == 2,
    }


# ── Metrics ───────────────────────────────────────────────────────────────────────────────────

_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]+")


def _shingles(text: str, n: int = 3) -> set[tuple[str, ...]]:
    words = [w.lower() for w in _WORD.findall(text)]
    return {tuple(words[i : i + n]) for i in range(max(0, len(words) - n + 1))}


def shingle_jaccard(a: str, b: str) -> float | None:
    sa, sb = _shingles(a), _shingles(b)
    if not sa and not sb:
        return None
    return round(len(sa & sb) / max(1, len(sa | sb)), 4)


def _md_text(tree: HT.Tree) -> str:
    return "\n".join(v for k, v in sorted(tree.items()) if k.endswith(".md"))


def harness_metrics(tree: HT.Tree, stock_text: str) -> dict[str, Any]:
    md = _md_text(tree)
    sh = _shingles(md)
    stock = _shingles(stock_text)
    return {
        "files": len(tree),
        "files_list": sorted(tree),
        "chars_total": sum(len(v) for v in tree.values()),
        "chars_md": len(md),
        "always_on_chars": len(HT.always_on_text(HT.OPENCODE_V2_SURFACE, tree)),
        "skills": HT.skill_names(tree),
        "scripts": sorted(k for k in tree if k.startswith("scripts/") or "/scripts/" in k),
        "tagged_facts": len(re.findall(r"<!--\s*evoh:task-fact", md)),
        # Share of the harness's word 3-grams already present in the stock trajectories.
        "stock_overlap_3gram": round(len(sh & stock) / len(sh), 4) if sh else None,
        "event_citations": len(set(re.findall(r"ev:[A-Za-z0-9_.:\-]+", md))),
    }


def executor_uptake(run_dir: Path, tree: HT.Tree) -> dict[str, Any]:
    """Did the executor use the harness? skills loaded, scripts run, and how much it explored."""
    stream = Path(run_dir) / "episode" / "stdout.jsonl"
    tools: dict[str, int] = {}
    skills: list[str] = []
    scripts_run = 0
    if stream.is_file():
        for line in stream.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            part = ev.get("part") if isinstance(ev, dict) else None
            if not isinstance(part, dict) or part.get("type") != "tool":
                continue
            tool = str(part.get("tool"))
            tools[tool] = tools.get(tool, 0) + 1
            inp = (part.get("state") or {}).get("input") or {}
            if tool == "skill":
                skills.append(str(inp.get("id") or inp.get("name") or ""))
            if tool in ("shell", "bash") and "scripts/" in json.dumps(inp):
                scripts_run += 1
    return {
        "tools": tools,
        "skills_loaded": skills,
        "skills_available": HT.skill_names(tree),
        "scripts_run": scripts_run,
        "mvn_calls": 0 if not stream.is_file() else stream.read_text(encoding="utf-8", errors="replace").count("mvn "),
    }


def author_process(audit_dir: Path, calls: Sequence[Any], ledger: BudgetLedger, arm: str) -> dict[str, Any]:
    """Cost, time and working style of an arm's authoring sessions (inv, dom, compose)."""
    recs = [
        r
        for r in ledger.records()
        if r["role"] == "improver_author" and str(r["purpose"]).startswith(f"episode:{arm}.") and "samefacts" not in str(r["purpose"])
    ]
    tools: dict[str, int] = {}
    for call in calls:
        stream = audit_dir / f"{call.label}.try{call.attempts}" / "episode" / "stdout.jsonl"
        if not stream.is_file():
            continue
        for line in stream.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            part = ev.get("part") if isinstance(ev, dict) else None
            if isinstance(part, dict) and part.get("type") == "tool":
                t = str(part.get("tool"))
                tools[t] = tools.get(t, 0) + 1
    return {
        "sessions": len(calls),
        "cost_usd": round(sum(float(c.cost_usd or 0) for c in calls), 4),
        "wall_s": round(sum(float(c.wall_s or 0) for c in calls), 1),
        "attempts": sum(int(c.attempts) for c in calls),
        "failed": sum(1 for c in calls if not c.ok),
        "requests": sum(int((r["actual"] or {}).get("requests", 0)) for r in recs),
        "output_tokens": sum(int(r["output_tokens"] or 0) for r in recs),
        "reasoning_tokens": sum(int(r.get("reasoning_tokens") or 0) for r in recs),
        "cache_read_tokens": sum(int(r.get("cache_read_tokens") or 0) for r in recs),
        "cache_write_tokens": sum(int(r.get("cache_write_tokens") or 0) for r in recs),
        "tool_calls": tools,
    }


def condition_table(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Per (task, arm, condition): runs, hidden pass, mean f2p and behavior fractions, steps, wall, cost."""
    groups: dict[tuple[str, str, str], list[Mapping[str, Any]]] = {}
    for r in rows:
        if r.get("phase") == "calibration":
            continue
        cond = str(r.get("condition", ""))
        cond = re.sub(r"x\d+$", "", cond)
        if cond in ("c1", "c1x"):
            cond = "c1"
        groups.setdefault((r["task_id"], str(r.get("arm")), cond), []).append(r)
    out: list[dict[str, Any]] = []
    for (tid, arm, cond), rs in sorted(groups.items()):
        fr = [float(r["hidden"]["f2p_fraction"]) for r in rs if (r.get("hidden") or {}).get("f2p_fraction") is not None]
        bf = [float(r["hidden"]["behavior_fraction"]) for r in rs if (r.get("hidden") or {}).get("behavior_fraction") is not None]
        out.append(
            {
                "task_id": tid,
                "arm": arm,
                "condition": cond,
                "n": len(rs),
                "hidden_pass": sum(1 for r in rs if r.get("hidden_passed") is True),
                "t0_pass": sum(1 for r in rs if r.get("t0_mandatory_passed") is True),
                "f2p_mean": round(sum(fr) / len(fr), 4) if fr else None,
                "f2p_values": fr,
                "behavior_mean": round(sum(bf) / len(bf), 4) if bf else None,
                "steps_mean": round(sum(int(r.get("steps") or 0) for r in rs) / len(rs), 1),
                "wall_mean_s": round(sum(float(r.get("wall_seconds") or 0) for r in rs) / len(rs), 1),
                "cost_usd": round(sum(float(r.get("cost_usd") or 0) for r in rs), 4),
                "skills_loaded": sum(len((r.get("uptake") or {}).get("skills_loaded") or []) for r in rs),
            }
        )
    return out


def author_comparison(rep: Mapping[str, Any]) -> dict[str, Any]:
    """Pooled across tasks, per author arm."""
    out: dict[str, Any] = {}
    for tid, t in (rep.get("tasks") or {}).items():
        for arm, a in (t.get("arms") or {}).items():
            if "author_process" not in a:
                continue
            o = out.setdefault(arm, {"tasks": 0, "author_cost_usd": 0.0, "author_wall_s": 0.0, "fallbacks": 0, "attempts": 0})
            o["tasks"] += 1
            o["author_cost_usd"] = round(o["author_cost_usd"] + a["author_process"]["cost_usd"], 4)
            o["author_wall_s"] = round(o["author_wall_s"] + a["author_process"]["wall_s"], 1)
            o["attempts"] += a["author_process"]["attempts"]
            o["fallbacks"] += sum(1 for s in a["stages"] if s["fell_back"])
            for key in ("chars_md", "stock_overlap_3gram", "tagged_facts"):
                o.setdefault(f"c1_{key}", []).append(a["harness"].get(key))
            o.setdefault("fact_share", []).append((a.get("split") or {}).get("fact_share_md_chars"))
            j = ((t.get("judge") or {}).get("summary") or {}).get("mean_scores", {}).get(arm)
            o.setdefault("judge", []).append(j)
            o.setdefault("judge_preferred", 0)
            o["judge_preferred"] += ((t.get("judge") or {}).get("summary") or {}).get("preferences", {}).get(arm, 0)
            cs = t.get("cross_selection") or {}
            o.setdefault("cross_selected", 0)
            o["cross_selected"] += 1 if cs.get("chosen_label") == f"cand_{arm}" else 0
        for row in t.get("conditions") or []:
            if row["arm"] in out:
                out[row["arm"]].setdefault("conditions", {}).setdefault(row["condition"], []).append(
                    {"task": tid, "n": row["n"], "f2p_mean": row["f2p_mean"], "hidden_pass": row["hidden_pass"]}
                )
    return out


def cost_by_role_model(ledger: BudgetLedger) -> list[dict[str, Any]]:
    agg: dict[tuple[str, str], dict[str, Any]] = {}
    for r in ledger.records():
        key = (r["role"], f"{r.get('model') or ''}#{r.get('variant') or ''}")
        row = agg.setdefault(key, {"role": key[0], "model": key[1], "calls": 0, "cost_usd": 0.0, "requests": 0,
                                   "output_tokens": 0, "reasoning_tokens": 0, "cache_read_tokens": 0, "latency_s": 0.0})
        row["calls"] += 1
        row["cost_usd"] = round(row["cost_usd"] + float(r["copilot_cost_usd"] or 0), 4)
        row["requests"] += int((r["actual"] or {}).get("requests", 0))
        row["output_tokens"] += int(r["output_tokens"] or 0)
        row["reasoning_tokens"] += int(r.get("reasoning_tokens") or 0)
        row["cache_read_tokens"] += int(r.get("cache_read_tokens") or 0)
        row["latency_s"] = round(row["latency_s"] + float(r["latency_s"] or 0), 1)
    return sorted(agg.values(), key=lambda x: -x["cost_usd"])


# ── helpers ───────────────────────────────────────────────────────────────────────────────────


def _nonblank(tree: HT.Tree) -> HT.Tree:
    """The tree without empty files; {} when nothing was written (an unedited harness)."""
    return {k: v for k, v in tree.items() if v.strip()}


def _safe_render(rv: RunView) -> str:
    try:
        return C.render_rollout(rv)
    except Exception as exc:
        return f"(trajectory unavailable: {exc})"


def _save_tree(dest: Path, tree: HT.Tree) -> None:
    if dest.exists():
        shutil.rmtree(dest)
    HT.write_tree(HT.OPENCODE_V2_SURFACE, tree, dest, stubs=False)


def _json_object(text: str) -> dict[str, Any] | None:
    if not text:
        return None
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    candidates = [m.group(1)] if m else []
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        candidates.append(text[start : end + 1])
    for c in candidates:
        try:
            obj = json.loads(c)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            return obj
    return None


def render_study_markdown(rep: Mapping[str, Any]) -> str:
    lines = [
        f"# EvoH Prototype B — author study ({' vs '.join(rep.get('authors') or {})} as improver author)",
        "",
        f"- started {rep.get('started_at')}, finished {rep.get('finished_at')}; OpenCode {rep.get('opencode_version')}",
        f"- spent ${rep.get('spent_usd')} of cap ${rep.get('config', {}).get('cap_usd')}",
        f"- authors: {json.dumps(rep.get('authors'))}",
    ]
    for key in ("fatal_error", "stopped_by_spend_guard"):
        if rep.get(key):
            lines.append(f"- **{key}**: {rep[key]}")
    cal = rep.get("calibration") or {}
    if cal.get("choice"):
        ch = cal["choice"]
        lines += ["", "## Calibration", "", f"Chosen executor variant: `{ch['variant']}`; tasks: {ch['tasks']}", "",
                  "| task | " + " | ".join(ch["fractions"]) + " |", "|---|" + "---:|" * len(ch["fractions"])]
        tids = sorted({t for v in ch["fractions"].values() for t in v})
        for t in tids:
            lines.append(f"| {t} | " + " | ".join(str(ch["fractions"][v].get(t)) for v in ch["fractions"]) + " |")
    lines += ["", "## Outcomes by condition (hidden fail-to-pass fraction)", "",
              "| task | arm | condition | n | hidden pass | T0 pass | f2p mean | f2p values | behavior mean | steps | wall s | skills loaded |",
              "|---|---|---|---:|---:|---:|---:|---|---:|---:|---:|---:|"]
    for r in rep.get("conditions_all") or []:
        lines.append(
            f"| {r['task_id']} | {r['arm']} | {r['condition']} | {r['n']} | {r['hidden_pass']} | {r['t0_pass']} | "
            f"{r['f2p_mean']} | {r['f2p_values']} | {r['behavior_mean']} | {r['steps_mean']} | {r['wall_mean_s']} | {r['skills_loaded']} |"
        )
    lines += ["", "## Authors", ""]
    for tid, t in (rep.get("tasks") or {}).items():
        lines += [f"### {tid}", ""]
        if t.get("fatal_error"):
            lines += [f"- fatal: {t['fatal_error']}", ""]
            continue
        lines += ["| arm | author $ | author wall s | attempts | fallbacks | c1 md chars | skills | scripts | tagged facts | fact share | stock overlap | cross-selected |",
                  "|---|---:|---:|---:|---:|---:|---|---|---:|---:|---:|---|"]
        cs = (t.get("cross_selection") or {}).get("chosen_label")
        for arm, a in (t.get("arms") or {}).items():
            if "author_process" not in a:
                lines.append(f"| {arm} | error: {a.get('error')} |")
                continue
            ap, h = a["author_process"], a["harness"]
            lines.append(
                f"| {arm} | {ap['cost_usd']} | {ap['wall_s']} | {ap['attempts']} | {sum(1 for s in a['stages'] if s['fell_back'])} | "
                f"{h['chars_md']} | {', '.join(h['skills'])} | {', '.join(h['scripts'])} | {h['tagged_facts']} | "
                f"{(a.get('split') or {}).get('fact_share_md_chars')} | {h['stock_overlap_3gram']} | {cs == f'cand_{arm}'} |"
            )
        if t.get("cross_author_similarity"):
            lines += ["", f"Cross-author c1 similarity: `{json.dumps(t['cross_author_similarity'])}`"]
        j = (t.get("judge") or {}).get("summary")
        if j:
            lines += ["", f"Judge (`{rep.get('config', {}).get('judge_model')}`, both orders): `{json.dumps(j)}`"]
            for v in (t.get("judge") or {}).get("verdicts", []):
                lines.append(f"- order {v.get('order')}: preferred `{v.get('preference')}` — {str(v.get('rationale', ''))[:400]}")
        lines.append("")
    lines += ["## Cost by role and model", "", "| role | model | calls | requests | output tok | reasoning tok | cache-read tok | latency s | cost $ |",
              "|---|---|---:|---:|---:|---:|---:|---:|---:|"]
    for r in rep.get("cost_by_role_model") or []:
        lines.append(
            f"| {r['role']} | {r['model']} | {r['calls']} | {r['requests']} | {r['output_tokens']} | {r['reasoning_tokens']} | "
            f"{r['cache_read_tokens']} | {r['latency_s']} | {r['cost_usd']} |"
        )
    return "\n".join(lines) + "\n"

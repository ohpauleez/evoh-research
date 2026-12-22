"""`evoh eval`: run a frozen evaluation spec (`evoh eval run`) or build one (`evoh eval spec`).

`evoh eval run --spec SPEC.json --out DIR [--cap-usd X] [--parallel N] [--mock] [--dry-run] [--detach]` runs the spec's
(task, arm, replicate) units executor-only with the stream's executor configuration (`core/frozen_eval.py` states the
critical properties E1-E6). The spend guard over the evaluation's own journaled ledger (`DIR/ledger.jsonl`) is checked
before every dispatch; rerunning the same command resumes (a higher `--cap-usd` continues a capped evaluation).
`--mock` rehearses ordinary DEV tasks against the local mock model (zero provider spend), as `evoh stream --mock` does.
`--detach` runs it under the supervisor of `core/runs.py` (`evoh runs status|stop DIR`). The plan (routing, the analysis
freeze, output custody, arms) is checked before anything is written: with held-out or evaluation-only tasks `--out`
must be a private directory outside the repository and every git work tree, or in a persistent private directory
(`frozen_eval.persistent_private_dir_ok`). Every evaluation appends to the one
exposure log of the configuration (`[paths] eval_exposure_log`).

Exit codes (the supervisor's restart policy reads them, `core.runs`): 0 every unit finished; 1 a crash, pending units
or a modified state version (restarted; a resume refuses a changed version); 2 refused (spec, routing, a locked
directory, or units refused by the exposure rules); 3 the spend cap stopped it; 4 provider credentials; 5 free disk
below `[runtime] min_free_disk_gb` (stopped cleanly, units pending, resumable); 128 + N interrupted by signal N.

`evoh eval spec --arms PRESET|FILE --purpose P --out SPEC.json [--from pool|manifests|tasks] [filters]` writes a spec
from the pool manifest, the split manifests or explicit task ids. It prints counts and ids only.

`evoh eval probe run --spec PROBE.json --out DIR [...]` and `evoh eval probe spec ...` are program probe mode
(`core/lid_probe.py`): the kernel runs C11 programs directly on inputs derived from every task (the hidden tests' log on
the start state; Sol reproduction probes), every sub-call checked. Same exit codes, custody, exposure and spend rules;
`--out` is always a private directory.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import tempfile
from typing import Any

from .config import ResolvedConfig
from .evoh_b_cli import _add_config_flags, _configured
from .frozen_eval import (
    ARM_PRESETS,
    DEFAULT_MARGIN_USD,
    DEFAULT_MOCK_CAP_USD,
    DEFAULT_POOL_MANIFEST,
    PURPOSES,
    EvalDeps,
    EvalLocked,
    EvalSpecError,
    FrozenEvaluation,
    StateVersionModified,
    build_spec,
    configured_exposure_log,
    configured_min_free_disk_gb,
    load_arms,
    load_spec,
    parse_spec,
    plan_evaluation,
    stream_executor_config,
)


def _print(payload: Any) -> None:
    print(json.dumps(payload, indent=2, sort_keys=True, default=str))


def _refused(error: str) -> int:
    from .runs import EXIT_REFUSED

    _print({"status": "refused", "error": error})
    return EXIT_REFUSED


@_configured
def _cmd_run(args: argparse.Namespace, cfg: ResolvedConfig) -> int:
    from .runs import EXIT_FAILED, EXIT_OK

    if args.detach and not args.dry_run:
        return _detach(args)
    try:
        _doc, spec = load_spec(Path(args.spec))
    except EvalSpecError as exc:
        return _refused(str(exc))
    cap = args.cap_usd if args.cap_usd is not None else spec.cap_usd
    if cap is None:
        if not args.mock:
            return _refused("a live evaluation needs a spend cap: --cap-usd or the spec's cap_usd")
        cap = DEFAULT_MOCK_CAP_USD
    margin = args.margin_usd if args.margin_usd is not None else (spec.margin_usd if spec.margin_usd is not None else DEFAULT_MARGIN_USD)
    parallel = args.parallel or spec.parallel or 1
    out = Path(args.out).expanduser().resolve()
    # Plan first (routing, freeze, custody, arms) with throwaway state views: a refused evaluation writes nothing.
    executor = stream_executor_config(cfg, mock=args.mock, overrides=spec.executor)
    with tempfile.TemporaryDirectory(prefix="evoh-eval-plan-") as views:
        try:
            plan = plan_evaluation(spec, out, config=cfg, views_root=Path(views), executor=executor, mock=args.mock)
        except EvalSpecError as exc:
            return _refused(str(exc))
        if args.dry_run:
            _print({"status": "planned", "cap_usd": cap, "margin_usd": margin, "parallel": parallel, **plan.describe()})
            return EXIT_OK
    try:
        return _run(args, cfg, spec, out=out, cap=float(cap), margin=float(margin), parallel=int(parallel))
    except EvalSpecError as exc:
        return _refused(str(exc))
    except EvalLocked as exc:
        return _refused(f"the evaluation directory is in use: {exc}")
    except StateVersionModified as exc:
        _print({"status": "state_modified", "error": str(exc)})
        return EXIT_FAILED


def _run(args: argparse.Namespace, cfg: ResolvedConfig, spec: Any, *, out: Path, cap: float, margin: float, parallel: int) -> int:
    from .evoh_b_cli import _tmp_on_disk, _ZeroSpendResponder
    from .gateway import ProviderAuthError
    from .infra_identity import infra_epoch, infra_identity
    from .ledger import BudgetLedger, LedgerLockedError, ObservableUnits
    from .paths import resolve_run_paths
    from .pilot import SpendGuard
    from .runs import EXIT_PROVIDER_AUTH, stream_process
    from .tasks import toolchain_from_config

    try:
        toolchain = toolchain_from_config(cfg)
    except RuntimeError as exc:
        raise SystemExit(f"toolchain: {exc}") from None
    out.mkdir(parents=True, exist_ok=True)
    run_paths = resolve_run_paths(cfg)
    mock = None
    if args.mock:
        from .mock_provider import MockProvider

        mock = MockProvider(_ZeroSpendResponder()).start()
    ledger = None
    try:
        executor = stream_executor_config(cfg, mock=args.mock, custom_providers=mock.provider_config() if mock else None,
                                          overrides=spec.executor)
        roles = {**dict(executor.roles), "executor": executor.model}  # the executor as it actually runs
        infra = infra_identity(roles=roles, toolchain=toolchain, java_required=True)
        with _tmp_on_disk(run_paths.tmp_root), stream_process(out, cap_usd=cap) as proc:
            plan = plan_evaluation(spec, out, config=cfg, views_root=out / "state_views", executor=executor, mock=args.mock)
            per_task = dict(cfg.budget_stream)
            n = max(1, len(plan.schedule))
            units = ObservableUnits(requests=int(per_task.get("requests_per_task", 3000)) * n,
                                    max_output_tokens=int(per_task.get("output_tokens_per_task", 40_000_000)) * n,
                                    wall_seconds=float(per_task.get("wall_seconds_per_task", 21_600.0)) * n)
            journal = out / "ledger.jsonl"
            try:
                ledger = BudgetLedger.load(journal, units) if journal.is_file() else BudgetLedger(units, journal_path=journal)
            except LedgerLockedError as exc:
                raise EvalLocked(f"the evaluation's ledger is held by a running process: {exc}") from None
            guard = SpendGuard(ledger, cap_usd=cap, margin_usd=margin)
            proc.spend_fn = guard.spent
            deps = EvalDeps(ledger=ledger, guard=guard, toolchain=toolchain, stop_event=proc.stop,
                            mode="mock" if args.mock else "live", infra_epoch=infra_epoch(infra), infra_identity=infra,
                            config_digest=cfg.digest(), config_sources=list(cfg.sources), cap_usd=cap, margin_usd=margin,
                            progress=proc.info.update, min_free_disk_gb=configured_min_free_disk_gb(cfg))
            if proc.heartbeat is not None:
                proc.heartbeat.start()
            try:
                res = FrozenEvaluation(plan, deps).run(parallel=parallel, retry_infra=bool(args.retry_infra_errors))
            except ProviderAuthError as exc:
                _print({"status": "provider_auth", "error": str(exc)[:500]})
                return EXIT_PROVIDER_AUTH
    finally:
        if mock is not None:
            mock.stop()
        if ledger is not None:
            ledger.close()
    rec = res.record
    _print({"status": res.status, "exit_code": res.exit_code, "eval_id": rec.get("eval_id"), "out_dir": str(out),
            "purpose": rec.get("purpose"), "totals": res.totals, "spent_usd": rec.get("spent_usd"), "cap_usd": cap,
            "by_arm": rec.get("by_arm"), "infra_epoch": rec.get("infra_epoch"), "runs": str(out / "runs.jsonl"),
            "summary": str(out / "summary.md")})
    return res.exit_code


def _detach(args: argparse.Namespace, *, command: tuple[str, ...] = ("eval", "run"), parser_attr: str = "_eval_run_parser") -> int:
    """Run the same command under the detached supervisor (`core.runs`) after a foreground `--dry-run` succeeded."""
    from .runs import (
        COMPLETE,
        EXIT_OK,
        EXIT_REFUSED,
        _marker,
        argv_from_namespace,
        check_on_disk,
        python_child_env,
        python_module_argv,
        start_supervisor,
    )

    out = Path(args.out).expanduser().resolve()
    fstype = check_on_disk(out)
    args.out, args.spec = str(out), str(Path(args.spec).expanduser().resolve())
    if args.config:
        args.config = str(Path(args.config).expanduser().resolve())
    argv = [*command, *argv_from_namespace(getattr(args, parser_attr), args, skip=("detach",))]
    marker, body = _marker(out)
    if marker == COMPLETE:
        _print({"status": "complete", "out_dir": str(out), "marker": body, "detail": "already COMPLETE; nothing to do"})
        return EXIT_OK
    pre = subprocess.run(python_module_argv("core.eval_cli", *argv, "--dry-run"), cwd=str(Path.cwd()), env=python_child_env(),
                         capture_output=True, text=True, timeout=900)
    if pre.returncode != 0:
        _print({"status": "refused", "out_dir": str(out), "error": "the evaluation's plan (--dry-run) failed; nothing was started",
                "detail": (pre.stderr or pre.stdout)[-2000:]})
        return EXIT_REFUSED
    res = start_supervisor(out, python_module_argv("core.eval_cli", *argv), cwd=Path.cwd(), progress="eval_units")
    res["filesystem"] = fstype
    _print(res)
    return EXIT_OK if res["status"] in ("detached", "complete") else EXIT_REFUSED


@_configured
def _cmd_spec(args: argparse.Namespace, cfg: ResolvedConfig) -> int:
    from .runs import EXIT_OK

    paths = cfg.section("paths")
    ids = list(args.task or ())
    if args.tasks_file:
        ids += [ln.strip() for ln in Path(args.tasks_file).read_text(encoding="utf-8").splitlines()
                if ln.strip() and not ln.strip().startswith("#")]
    source = args.source or ("tasks" if ids else "pool")
    manifests = [Path(p) for p in (args.manifest or paths.get("manifests") or ())]
    pools = [Path(p) for p in args.pool_manifest] if args.pool_manifest else (
        [DEFAULT_POOL_MANIFEST] if DEFAULT_POOL_MANIFEST.is_file() else [])
    roots = [Path(p) for p in (args.task_root or paths.get("task_roots") or ())]
    out = Path(args.out).expanduser().resolve()
    if args.exposure_log and Path(args.exposure_log).expanduser().resolve() != configured_exposure_log(cfg):
        return _refused(f"--exposure-log {args.exposure_log} is not the configured exposure log {configured_exposure_log(cfg)} "
                        "([paths] eval_exposure_log): every evaluation appends to the one log")
    try:
        arms = load_arms(args.arms)
        spec, report = build_spec(task_ids=ids, source=source, manifests=manifests, pool_manifests=pools, task_roots=roots,
                                  arms=arms, purpose=args.purpose, replicates=args.replicates, seed=args.seed,
                                  splits=args.split or (), panels=args.panel or (), kinds=args.kind or (),
                                  confirmatory=args.confirmatory, analysis_code_sha256=args.analysis_code_sha256,
                                  eval_id=args.eval_id, exposure_log=args.exposure_log, limit=args.limit)
        parse_spec(spec, base_dir=out.parent, source=out)  # never write a spec `evoh eval run` would refuse
    except EvalSpecError as exc:
        return _refused(str(exc))
    except (OSError, ValueError) as exc:
        return _refused(f"{type(exc).__name__}: {exc}")
    if out.exists() and not args.force:
        return _refused(f"{out} exists; pass --force to overwrite")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(spec, indent=1, sort_keys=False) + "\n", encoding="utf-8")
    _print({"status": "written", "spec": str(out), "arms": [a.get("name") for a in arms], **report})
    return EXIT_OK


# ── `evoh eval probe` (program probe mode, `core/lid_probe.py`) ───────────────────────────────


def _mock_model() -> Any:
    from .config import ModelRef
    from .mock_provider import MODEL_ID, PROVIDER_ID

    return ModelRef(provider_id=PROVIDER_ID, model_id=MODEL_ID)


@_configured
def _cmd_probe_run(args: argparse.Namespace, cfg: ResolvedConfig) -> int:
    from .lid_probe import load_probe_spec, plan_probe
    from .runs import EXIT_FAILED, EXIT_OK

    if args.detach and not args.dry_run:
        return _detach(args, command=("eval", "probe", "run"), parser_attr="_probe_run_parser")
    try:
        _doc, spec = load_probe_spec(Path(args.spec))
    except EvalSpecError as exc:
        return _refused(str(exc))
    cap = args.cap_usd if args.cap_usd is not None else spec.cap_usd
    if cap is None:
        if not args.mock:
            return _refused("a live probe evaluation needs a spend cap: --cap-usd or the spec's cap_usd")
        cap = DEFAULT_MOCK_CAP_USD
    margin = args.margin_usd if args.margin_usd is not None else (spec.margin_usd if spec.margin_usd is not None else DEFAULT_MARGIN_USD)
    parallel = args.parallel or spec.parallel or 1
    out = Path(args.out).expanduser().resolve()
    # Plan first (routing, freeze, custody, program source) with throwaway state views: a refused plan writes nothing.
    with tempfile.TemporaryDirectory(prefix="evoh-probe-plan-") as views:
        try:
            plan = plan_probe(spec, out, config=cfg, views_root=Path(views), mock=args.mock,
                              sub_model=_mock_model() if args.mock else None)
        except EvalSpecError as exc:
            return _refused(str(exc))
        if args.dry_run:
            _print({"status": "planned", "cap_usd": cap, "margin_usd": margin, "parallel": parallel, **plan.describe()})
            return EXIT_OK
    try:
        return _run_probe(args, cfg, spec, out=out, cap=float(cap), margin=float(margin), parallel=int(parallel))
    except EvalSpecError as exc:
        return _refused(str(exc))
    except EvalLocked as exc:
        return _refused(f"the probe evaluation directory is in use: {exc}")
    except StateVersionModified as exc:
        _print({"status": "state_modified", "error": str(exc)})
        return EXIT_FAILED


def _run_probe(args: argparse.Namespace, cfg: ResolvedConfig, spec: Any, *, out: Path, cap: float, margin: float,
               parallel: int) -> int:
    from .evoh_b_cli import _tmp_on_disk, _ZeroSpendResponder
    from .gateway import ProviderAuthError
    from .infra_identity import infra_epoch, infra_identity
    from .ledger import BudgetLedger, LedgerLockedError, ObservableUnits
    from .lid_probe import ProbeDeps, ProbeEvaluation, ServicePool, plan_probe
    from .paths import resolve_run_paths
    from .pilot import SpendGuard
    from .runs import EXIT_PROVIDER_AUTH, stream_process
    from .tasks import toolchain_from_config

    try:
        toolchain = toolchain_from_config(cfg)
    except RuntimeError as exc:
        raise SystemExit(f"toolchain: {exc}") from None
    out.mkdir(parents=True, exist_ok=True)
    run_paths = resolve_run_paths(cfg)
    mock = None
    if args.mock:
        from .mock_provider import MockProvider

        mock = MockProvider(_ZeroSpendResponder()).start()
    ledger = None
    pool = None
    try:
        custom = mock.provider_config() if mock else None
        roles = dict(stream_executor_config(cfg, mock=args.mock, custom_providers=custom).roles)
        sub_model = roles["program_sub"]
        infra_roles = {"program_sub": sub_model, **({"probe_writer": roles["probe_writer"]}
                                                    if "public_probe" in spec.input_sources and "probe_writer" in roles else {})}
        infra = infra_identity(roles=infra_roles, toolchain=toolchain, java_required=True)
        with _tmp_on_disk(run_paths.tmp_root), stream_process(out, cap_usd=cap) as proc:
            plan = plan_probe(spec, out, config=cfg, views_root=out / "state_views", mock=args.mock, sub_model=sub_model)
            journal = out / "ledger.jsonl"
            n = max(1, len(plan.schedule))
            units = ObservableUnits(requests=64 * n, max_output_tokens=2_000_000 * n, wall_seconds=3_600.0 * n)
            try:
                ledger = BudgetLedger.load(journal, units) if journal.is_file() else BudgetLedger(units, journal_path=journal)
            except LedgerLockedError as exc:
                raise EvalLocked(f"the probe evaluation's ledger is held by a running process: {exc}") from None
            guard = SpendGuard(ledger, cap_usd=cap, margin_usd=margin)
            proc.spend_fn = guard.spent
            # Sub-call gateways run OpenCode: never under an enclosing `.opencode/` (a persistent private directory
            # inside the repository), whose skills and configuration OpenCode would load.
            from .launcher import ensure_outside_repo_workspace_root

            pool = ServicePool(root=ensure_outside_repo_workspace_root(out / "gateways"), model=sub_model, ledger=ledger,
                               custom_providers=custom, seed_copilot=not args.mock)

            def proposer_factory(audit_dir: Path) -> Any:
                from .improver_adapter import GatewayProposer

                return GatewayProposer(service=None, client=None, role_models=roles, ledger=ledger, audit_dir=audit_dir,
                                       plugin_mode="record", custom_providers=custom, seed_copilot=not args.mock,
                                       before_call=guard, label_prefix="probe.")

            deps = ProbeDeps(ledger=ledger, guard=guard, client_factory=pool.client, toolchain=toolchain,
                             proposer_factory=proposer_factory, stop_event=proc.stop, mode="mock" if args.mock else "live",
                             infra_epoch=infra_epoch(infra), infra_identity=infra, config_digest=cfg.digest(),
                             config_sources=list(cfg.sources), cap_usd=cap, margin_usd=margin, progress=proc.info.update,
                             min_free_disk_gb=configured_min_free_disk_gb(cfg))
            if proc.heartbeat is not None:
                proc.heartbeat.start()
            try:
                res = ProbeEvaluation(plan, deps).run(parallel=parallel, retry_infra=bool(args.retry_infra_errors))
            except ProviderAuthError as exc:
                _print({"status": "provider_auth", "error": str(exc)[:500]})
                return EXIT_PROVIDER_AUTH
    finally:
        if pool is not None:
            pool.close()
        if mock is not None:
            mock.stop()
        if ledger is not None:
            ledger.close()
    rec = res.record
    _print({"status": res.status, "exit_code": res.exit_code, "eval_id": rec.get("eval_id"), "out_dir": str(out),
            "purpose": rec.get("purpose"), "totals": res.totals, "spent_usd": rec.get("spent_usd"), "cap_usd": cap,
            "infra_epoch": rec.get("infra_epoch"), "rows": str(out / "probe_runs.jsonl"), "summary": str(out / "summary.md")})
    return res.exit_code


@_configured
def _cmd_probe_spec(args: argparse.Namespace, cfg: ResolvedConfig) -> int:
    from .lid_probe import DEFAULT_CAPS, build_probe_spec, parse_probe_spec
    from .runs import EXIT_OK

    paths = cfg.section("paths")
    ids = list(args.task or ())
    if args.tasks_file:
        ids += [ln.strip() for ln in Path(args.tasks_file).read_text(encoding="utf-8").splitlines()
                if ln.strip() and not ln.strip().startswith("#")]
    source = args.source or ("tasks" if ids else "pool")
    manifests = [Path(p) for p in (args.manifest or paths.get("manifests") or ())]
    pools = [Path(p) for p in args.pool_manifest] if args.pool_manifest else (
        [DEFAULT_POOL_MANIFEST] if DEFAULT_POOL_MANIFEST.is_file() else [])
    roots = [Path(p) for p in (args.task_root or paths.get("task_roots") or ())]
    out = Path(args.out).expanduser().resolve()
    program_source: Any = "seed"
    if args.program_source not in (None, "seed"):
        program_source = {"state": str(Path(args.program_source).expanduser().resolve()), "select": args.select}
    caps = {k: v for k in DEFAULT_CAPS if (v := getattr(args, k, None)) is not None}
    by_program: dict[str, int] | None = None if args.replicates_by_program is None else {}
    if args.no_replicate_override:
        by_program = {}
    for item in args.replicates_by_program or ():
        name, _, n = item.partition("=")
        if not n.strip().isdigit():
            return _refused(f"--replicates-by-program {item!r}: expected PROGRAM=N")
        by_program[name.strip()] = int(n)
    try:
        spec, report = build_probe_spec(
            task_ids=ids, source=source, manifests=manifests, pool_manifests=pools, task_roots=roots, purpose=args.purpose,
            replicates=args.replicates, seed=args.seed, programs=args.program or (), localities=args.locality or (),
            input_sources=args.input_source or (), program_source=program_source, caps=caps,
            cache_roots=[Path(p) for p in args.cache_root] if args.cache_root else None, attempts=args.probe_attempts,
            replicates_by_program=by_program, replicates_scope=args.replicates_scope,
            unbounded_timeout_factor=args.unbounded_timeout_factor, bounded_timeout_factor=args.bounded_timeout_factor,
            splits=args.split or (), panels=args.panel or (), kinds=args.kind or (), confirmatory=args.confirmatory,
            analysis_code_sha256=args.analysis_code_sha256, eval_id=args.eval_id, limit=args.limit)
        parse_probe_spec(spec, base_dir=out.parent, source=out)  # never write a spec `evoh eval probe run` would refuse
    except EvalSpecError as exc:
        return _refused(str(exc))
    except (OSError, ValueError) as exc:
        return _refused(f"{type(exc).__name__}: {exc}")
    if out.exists() and not args.force:
        return _refused(f"{out} exists; pass --force to overwrite")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(spec, indent=1, sort_keys=False) + "\n", encoding="utf-8")
    _print({"status": "written", "spec": str(out), "programs": spec["programs"], "localities": spec["localities"],
            "input_sources": spec["input_sources"], "caps": spec["caps"],
            "timeout_factors": {"bounded": spec["bounded_timeout_factor"], "unbounded": spec["unbounded_timeout_factor"]},
            **report})
    return EXIT_OK


def _add_probe_commands(esub: argparse._SubParsersAction) -> None:
    from .lid_probe import (DEFAULT_CAPS, DEFAULT_PROBE_ATTEMPTS, DEFAULT_REPLICATES, DEFAULT_REPLICATES_BY_PROGRAM,
                            INPUT_SOURCES, PROBE_PROGRAMS)

    p = esub.add_parser("probe", help="program probe mode: C11 programs as deterministic roots on fixed inputs from every "
                                      "task, every sub-call checked (Condition 2)")
    psub = p.add_subparsers(dest="probe_cmd", required=True)
    p_run = psub.add_parser("run", help="run (or resume) a probe spec (evoh.probe_spec/v1)")
    p_run.add_argument("--spec", required=True, help="the probe spec (JSON)")
    p_run.add_argument("--out", required=True, help="a private directory (probe_runs.jsonl, schedule.jsonl, probe.json, "
                                                    "private/)")
    p_run.add_argument("--cap-usd", type=float, default=None, help="spend cap (USD); default the spec's cap_usd (required live)")
    p_run.add_argument("--margin-usd", type=float, default=None,
                       help=f"stop when spend + margin exceeds the cap (default the spec's margin_usd, else {DEFAULT_MARGIN_USD})")
    p_run.add_argument("--parallel", type=int, default=None, help="concurrent units (default the spec's parallel, else 1)")
    p_run.add_argument("--retry-infra-errors", action="store_true",
                       help="run again the units whose last attempt was an infrastructure failure (re-deriving inputs)")
    p_run.add_argument("--mock", action="store_true", help="zero spend: mock sub-calls behind real OpenCode, real sandboxed "
                                                          "Maven for the inputs (ordinary DEV tasks only)")
    p_run.add_argument("--dry-run", action="store_true", help="validate, route and plan only (nothing runs or is logged)")
    p_run.add_argument("--detach", action="store_true", help="run under a detached supervisor (see `evoh runs`)")
    _add_config_flags(p_run)
    p_run.set_defaults(func=_cmd_probe_run, _probe_run_parser=p_run)

    p_spec = psub.add_parser("spec", help="build a probe spec from the pool manifest, split manifests or task ids")
    p_spec.add_argument("--out", required=True, help="where to write the spec")
    p_spec.add_argument("--purpose", required=True, choices=PURPOSES)
    p_spec.add_argument("--from", dest="source", default=None, choices=["pool", "manifests", "tasks"],
                        help="task source (default: tasks when ids are given, else pool)")
    p_spec.add_argument("--task", action="append", default=None, help="task id (repeatable)")
    p_spec.add_argument("--tasks-file", default=None, help="file with one task id per line")
    p_spec.add_argument("--manifest", action="append", default=None, help="split manifest (repeatable; default [paths] manifests)")
    p_spec.add_argument("--pool-manifest", action="append", default=None,
                        help=f"pool manifest (repeatable; default {DEFAULT_POOL_MANIFEST} when present)")
    p_spec.add_argument("--task-root", action="append", default=None,
                        help="directory holding task bundles by id (repeatable; default [paths] task_roots)")
    p_spec.add_argument("--split", action="append", default=None, choices=["DEV", "HOLDOUT", "PROSPECTIVE"])
    p_spec.add_argument("--panel", action="append", default=None, help="keep tasks of this panel (repeatable)")
    p_spec.add_argument("--kind", action="append", default=None, help="keep tasks of this kind (repeatable)")
    p_spec.add_argument("--program", action="append", default=None, choices=list(PROBE_PROGRAMS),
                        help="program (repeatable; default all four)")
    p_spec.add_argument("--locality", action="append", default=None, choices=["bounded", "unbounded"],
                        help="locality (repeatable; default both)")
    p_spec.add_argument("--input-source", action="append", default=None, choices=list(INPUT_SOURCES),
                        help="input source (repeatable; default hidden_log)")
    p_spec.add_argument("--program-source", default=None,
                        help="seed (default: H0p's seed programs) or a published state version directory")
    p_spec.add_argument("--select", default="research-champion", help="with a state version: research-champion or a tree id")
    for name, default in DEFAULT_CAPS.items():
        p_spec.add_argument(f"--{name.replace('_', '-')}", dest=name, type=int, default=None,
                            help=f"input slots (default {default}; locate_fix_targets per constituent)")
    p_spec.add_argument("--cache-root", action="append", default=None,
                        help="a stream's cit cache directory to reuse probes from (repeatable; default the lid-eval streams')")
    p_spec.add_argument("--probe-attempts", type=int, default=None,
                        help=f"Sol probe-writer attempts per task without a cached suite (default {DEFAULT_PROBE_ATTEMPTS})")
    design = ", ".join(f"{p}={n}" for p, n in DEFAULT_REPLICATES_BY_PROGRAM.items())
    p_spec.add_argument("--replicates-by-program", action="append", default=None, metavar="PROGRAM=N",
                        help=f"a program's own replicates (repeatable); default the Stage A' design ({design} on the "
                             "composite clusters)")
    p_spec.add_argument("--replicates-scope", default=None, choices=["all", "composite_clusters"],
                        help="where --replicates-by-program applies (default all; composite_clusters for the default)")
    for loc in ("bounded", "unbounded"):
        p_spec.add_argument(f"--{loc}-timeout-factor", type=float, default=None,
                            help=f"{loc} units' wall limit = the program's timeout_s x this (1-10; default 3: both "
                                 "localities get the same deadline)")
    p_spec.add_argument("--no-replicate-override", action="store_true",
                        help="every program at --replicates (no per-program override)")
    p_spec.add_argument("--replicates", type=int, default=DEFAULT_REPLICATES)
    p_spec.add_argument("--seed", type=int, default=0)
    p_spec.add_argument("--confirmatory", action="store_true")
    p_spec.add_argument("--analysis-code-sha256", default=None)
    p_spec.add_argument("--eval-id", default=None)
    p_spec.add_argument("--limit", type=int, default=None)
    p_spec.add_argument("--force", action="store_true", help="overwrite an existing spec file")
    _add_config_flags(p_spec)
    p_spec.set_defaults(func=_cmd_probe_spec)


def add_eval_commands(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("eval", help="Frozen evaluation: executor-only runs of frozen trees on DEV and held-out tasks "
                                    "(learning paused, exposures logged)")
    esub = p.add_subparsers(dest="eval_cmd", required=True)

    p_run = esub.add_parser("run", help="run (or resume) an evaluation spec (evoh.eval_spec/v1)")
    p_run.add_argument("--spec", required=True, help="the evaluation spec (JSON)")
    p_run.add_argument("--out", required=True, help="the evaluation directory (runs.jsonl, schedule.jsonl, eval.json, ...)")
    p_run.add_argument("--cap-usd", type=float, default=None, help="spend cap (USD); default the spec's cap_usd (required live)")
    p_run.add_argument("--margin-usd", type=float, default=None,
                       help=f"stop when spend + margin exceeds the cap (default the spec's margin_usd, else {DEFAULT_MARGIN_USD})")
    p_run.add_argument("--parallel", type=int, default=None, help="concurrent runs (default the spec's parallel, else 1)")
    p_run.add_argument("--retry-infra-errors", action="store_true",
                       help="run again the units whose last attempt was an infrastructure failure")
    p_run.add_argument("--mock", action="store_true", help="zero spend: the local mock model behind real OpenCode and Maven "
                                                          "(DEV tasks only)")
    p_run.add_argument("--dry-run", action="store_true", help="validate, route and plan only (nothing runs or is logged)")
    p_run.add_argument("--detach", action="store_true", help="run under a detached supervisor (see `evoh runs`)")
    _add_config_flags(p_run)
    p_run.set_defaults(func=_cmd_run, _eval_run_parser=p_run)

    p_spec = esub.add_parser("spec", help="build a spec from the pool manifest, split manifests or task ids")
    p_spec.add_argument("--out", required=True, help="where to write the spec")
    p_spec.add_argument("--arms", required=True, help=f"arms: a preset ({', '.join(sorted(ARM_PRESETS))}) or a JSON file")
    p_spec.add_argument("--purpose", required=True, choices=PURPOSES)
    p_spec.add_argument("--from", dest="source", default=None, choices=["pool", "manifests", "tasks"],
                        help="task source (default: tasks when ids are given, else pool)")
    p_spec.add_argument("--task", action="append", default=None, help="task id (repeatable)")
    p_spec.add_argument("--tasks-file", default=None, help="file with one task id per line")
    p_spec.add_argument("--manifest", action="append", default=None, help="split manifest (repeatable; default [paths] manifests)")
    p_spec.add_argument("--pool-manifest", action="append", default=None,
                        help=f"pool manifest (repeatable; default {DEFAULT_POOL_MANIFEST} when present)")
    p_spec.add_argument("--task-root", action="append", default=None,
                        help="directory holding task bundles by id (repeatable; default [paths] task_roots)")
    p_spec.add_argument("--split", action="append", default=None, choices=["DEV", "HOLDOUT", "PROSPECTIVE"])
    p_spec.add_argument("--panel", action="append", default=None, help="keep tasks of this panel (repeatable)")
    p_spec.add_argument("--kind", action="append", default=None, help="keep tasks of this kind: single, composite2, ... (repeatable)")
    p_spec.add_argument("--replicates", type=int, default=1)
    p_spec.add_argument("--seed", type=int, default=0)
    p_spec.add_argument("--confirmatory", action="store_true")
    p_spec.add_argument("--analysis-code-sha256", default=None)
    p_spec.add_argument("--eval-id", default=None)
    p_spec.add_argument("--exposure-log", default=None,
                        help="name the exposure log in the spec (must be the configured [paths] eval_exposure_log)")
    p_spec.add_argument("--limit", type=int, default=None)
    p_spec.add_argument("--force", action="store_true", help="overwrite an existing spec file")
    _add_config_flags(p_spec)
    p_spec.set_defaults(func=_cmd_spec)
    _add_probe_commands(esub)


def main(argv: list[str] | None = None) -> int:
    """`python -m core.eval_cli eval ...` (the detached supervisor's command; `evoh eval` once registered in `core.cli`)."""
    parser = argparse.ArgumentParser(prog="evoh", description="EvoH frozen evaluation")
    sub = parser.add_subparsers(dest="cmd", required=True)
    add_eval_commands(sub)
    parsed = parser.parse_args(argv)
    return int(parsed.func(parsed))


if __name__ == "__main__":
    raise SystemExit(main())

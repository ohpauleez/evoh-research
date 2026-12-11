"""Tier E CLI commands for EvoH Prototype B (`stream`, `task`, `replay-eval`, `archive`, `registry`, `scoreboard`)."""
from __future__ import annotations

import argparse
from dataclasses import replace
import json
from pathlib import Path
from typing import Any, Mapping

from .archive import HarnessArchive
from .config import resolve_config
from .fitness import fit_fitness_v2_on_registry
from .p_assign import DEFAULT_MANIFEST_PATH, load_frozen_manifest
from .registry import build_default_registry
from .scoreboard import compute_scoreboard
from .task_spec import build_frontier_task_specs, build_vek_task_specs
from .visibility_control import evaluate_visibility_offline_dm


def _cmd_registry(args: argparse.Namespace) -> int:
    reg = build_default_registry()
    if args.out:
        reg.save(Path(args.out))
    print(json.dumps(reg.summary(), indent=2, sort_keys=True))
    return 0


def _cmd_scoreboard(args: argparse.Namespace) -> int:
    reg = build_default_registry()
    sb = compute_scoreboard(reg, phase=args.phase)
    if args.out:
        sb.write(Path(args.out))
    print(json.dumps(sb.to_dict(), indent=2, sort_keys=True))
    return 0


def _cmd_archive(args: argparse.Namespace) -> int:
    from .block_stream import BlockFrozenStreamRunner, published_version_of, resolve_archive_root

    root = Path(args.root)
    stream_dir = root if (root / "state" / "CURRENT").is_file() else None
    arch = HarnessArchive(resolve_archive_root(root))
    if args.action == "list":
        payload = {
            "active": [e.to_dict() for e in arch.active_entries()],
            "research": [{"tree_id": e.tree_id, "genericity_verified": e.genericity_verified,
                          "genericity_problems": list(e.genericity_problems), "genericity_review": e.genericity_review}
                         for e in arch.entries.values() if e.status == "research"],
            "research_champion_id": arch.research_champion_id,
            "daily_champion_id": arch.daily_champion_id,
            "total_entries": len(arch.entries),
        }
        print(json.dumps(payload, indent=2, sort_keys=True))
        return 0
    if args.action == "champions":
        print(
            json.dumps(
                {
                    "research_champion_id": arch.research_champion_id,
                    "daily_champion_id": arch.daily_champion_id,
                    "daily_promotions": arch.daily_promotions,
                },
                indent=2,
                sort_keys=True,
            )
        )
        return 0
    if not args.tree_id:
        raise SystemExit(f"--tree-id is required for {args.action}")
    if args.action == "promote-daily":
        if not args.gate_evaluation and not args.gate_evidence_id:
            raise SystemExit("--gate-evaluation <json> (or a recorded --gate-evidence-id) is required for promote-daily")
        kw: dict[str, Any] = {
            "tree_id": args.tree_id, "gate_evidence_id": args.gate_evidence_id, "operator_approved": bool(args.operator_approved),
            "config_digest": args.config_digest,
            "gate_evaluation": json.loads(Path(args.gate_evaluation).read_text(encoding="utf-8")) if args.gate_evaluation else None,
        }
    else:
        kw = {"tree_id": args.tree_id, "genericity_review": args.genericity_review, "evict_if_needed": bool(args.evict_if_needed)}
    if stream_dir is not None:
        # A stream's published versions are immutable: the action is published as a new version.
        rec = BlockFrozenStreamRunner(out_dir=stream_dir).operator_action(args.action, **kw)
        print(json.dumps(rec, indent=2, sort_keys=True, default=str))
        return 0
    if published_version_of(root) is not None:
        raise SystemExit(f"{root} is inside a published stream state version; pass the stream directory instead")
    out = BlockFrozenStreamRunner._apply_operator_action(arch, args.action, kw)
    print(json.dumps(out, indent=2, sort_keys=True, default=str))
    return 0


def _cmd_replay_eval(args: argparse.Namespace) -> int:
    reg = build_default_registry()
    dev_t1 = reg.filter(split="DEV", has_signals=True)
    fv, fit_metrics = fit_fitness_v2_on_registry(dev_t1, block_id=args.block_id)
    vis_dm = evaluate_visibility_offline_dm(reg.entries())
    payload = {
        "fitness_v2": {"version": fv.to_dict(), "metrics": fit_metrics},
        "visibility_offline_dm": vis_dm,
    }
    if args.out:
        p = Path(args.out)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(payload, indent=2, sort_keys=True))
    return 0


def _cmd_task(args: argparse.Namespace) -> int:
    if args.action == "list-forced-dev":
        specs = [*build_frontier_task_specs(), *build_vek_task_specs()]
        print(
            json.dumps(
                [
                    {
                        "task_id": s.task_id,
                        "task_type": s.task_type,
                        "split": s.split.value,
                        "group_id": s.group_id,
                        "editable_paths": list(s.public.editable_paths),
                    }
                    for s in specs
                ],
                indent=2,
            )
        )
        return 0
    if args.action == "manifest-summary":
        m = load_frozen_manifest(Path(args.manifest) if args.manifest else DEFAULT_MANIFEST_PATH)
        by_split: dict[str, int] = {}
        for info in m.values():
            by_split[info.split.value] = by_split.get(info.split.value, 0) + 1
        print(json.dumps({"total_tasks": len(m), "by_split": dict(sorted(by_split.items()))}, indent=2))
        return 0
    return 0


DEFAULT_TASKS_DIR = Path(__file__).resolve().parents[3] / "work" / "evoh-a-pilot" / "tasks"


def load_stream_tasks(tasks_dir: Path, *, only: list[str] | None = None, limit: int | None = None,
                      manifest: Path | None = None, addenda: list[Path] | None = None) -> list[Any]:
    """DEV task bundles under `tasks_dir` as `BlockTaskInput`s in task-time order (bundle commit time).

    Routing is the frozen manifest's (plus addenda): learning arms refuse any task it does not list as DEV.
    """
    from datetime import datetime

    from .block_stream import BlockTaskInput
    from .p_assign import resolve_task_splits
    from .records import SplitKind

    rows = []
    for bundle_dir in sorted(p for p in Path(tasks_dir).iterdir() if p.is_dir()):
        tid = bundle_dir.name
        if only and tid not in only:
            continue
        meta = bundle_dir / "task_meta.json"
        if not meta.is_file():
            if only:
                # TaskSpec (VEK, frontier) stream tasks are deferred: refuse them explicitly, never skip silently.
                raise SystemExit(f"{tid}: not a Maven task bundle (no task_meta.json); the stream runs Maven bundles "
                                 "only (TaskSpec stream tasks are deferred)")
            continue
        m = json.loads(meta.read_text(encoding="utf-8"))
        try:
            t = datetime.fromisoformat(str(m.get("timestamp") or "").replace("Z", "+00:00")).timestamp()
        except ValueError:
            t = float("inf")
        kind = "composed_maven" if (m.get("validation_summary") or {}).get("source") == "composed" else "maven"
        rows.append((t, tid, bundle_dir, kind))
    rows.sort()
    infos = resolve_task_splits([r[1] for r in rows], manifest_path=manifest or DEFAULT_MANIFEST_PATH,
                                addenda=addenda or (), learning_arm=False, strict_unknown=False)
    out = []
    for t, tid, bundle, kind in rows:
        info = infos[tid]
        if info.split != SplitKind.DEV:
            continue
        out.append(BlockTaskInput(tid, info.group_id, t, SplitKind.DEV, info.band or "unknown", "unknown",
                                  {"bundle": str(bundle)}, kind))
    return out[:limit] if limit else out


class _ZeroSpendResponder:
    """`--mock`: a role-aware local model (no provider egress) for qualifying the stream wiring.

    Executor sessions append nothing and finish; improver sessions (`Read MISSION.md first`) read
    the mission, then the selector picks `A`, the reflector writes NO_ENTRY and authors add one rule.
    """

    @staticmethod
    def _param(body: Mapping[str, Any], tool: str, keys: tuple[str, ...]) -> str:
        for t in body.get("tools") or ():
            fn = t.get("function") or t
            if fn.get("name") == tool:
                props = (fn.get("parameters") or {}).get("properties") or {}
                for k in keys:
                    if k in props:
                        return k
        return keys[-1]

    def __call__(self, body: Mapping[str, Any]) -> Any:
        from .mock_provider import Step

        msgs = body.get("messages") or []
        if not body.get("tools"):
            return Step("text", "OK")

        def text(m: Mapping[str, Any]) -> str:
            c = m.get("content")
            return c if isinstance(c, str) else "\n".join(str(p.get("text") or "") for p in c or () if isinstance(p, dict))

        users = [i for i, m in enumerate(msgs) if m.get("role") == "user"]
        first = text(msgs[users[0]]) if users else ""
        tool_msgs = [text(m) for m in msgs[(users[-1] + 1 if users else 0):] if m.get("role") == "tool"]
        if not first.startswith("Read MISSION.md first"):
            return Step("text", "Done (mock).")
        if not tool_msgs:
            return Step("tool", tool="read", args={self._param(body, "read", ("filePath", "path")): "MISSION.md"})
        mission = tool_msgs[0]
        if "```choice" in mission:
            return Step("text", "<why>mock</why>\n```choice\nA\n```")
        if "<experience>" in mission and "YOURS TO EDIT" not in mission:
            return Step("text", "<experience>NO_ENTRY</experience>")
        if len(tool_msgs) == 1:
            return Step("tool", tool="write", args={self._param(body, "write", ("filePath", "path")): "context/harness/guardrails.md",
                                                    "content": "- Reproduce the reported failure before editing.\n"})
        return Step("text", "<notes>mock: added one rule</notes>")


def _stock_cost_fn() -> Any:
    """`task_id -> (usd, source)`: mean cost of recorded stock (H0) runs of the same task in the registry."""
    from .registry import build_default_registry

    cache: dict[str, Any] = {}

    def fn(task_id: str) -> tuple[float, str] | None:
        if "reg" not in cache:
            try:
                cache["reg"] = list(build_default_registry().entries())
            except Exception:  # noqa: BLE001 - no registry: the runner uses its labelled default
                cache["reg"] = []
        costs = [float(e.cost_usd) for e in cache["reg"]
                 if e.task_id == task_id and e.cost_usd and (e.arm in ("stock", "h0") or "-cal-" in e.run_id)]
        return (round(sum(costs) / len(costs), 6), f"registry:stock-runs(n={len(costs)})") if costs else None

    return fn


def _cmd_stream(args: argparse.Namespace) -> int:
    from .block_stream import (
        BlockFrozenStreamRunner,
        StreamCorruptionError,
        StreamDefinitionError,
        StreamLockedError,
        inspect_published_state,
        load_initial_fitness_version,
    )
    from .config import ModelRef
    from .infra_identity import infra_epoch, infra_identity
    from .records import canonical_json, sha256_text

    cfg = resolve_config(repo_path=Path(args.config) if args.config else None)
    mechanisms = dict(cfg.mechanisms)
    for off in args.off or ():
        if off not in mechanisms:
            raise SystemExit(f"unknown mechanism {off!r}; known: {sorted(mechanisms)}")
        mechanisms[off] = False
    if args.no_ablations:
        mechanisms["ablations"] = False
    ablations_enabled = bool(mechanisms.get("ablations", True)) or bool(args.force_ablations)
    from_state_path = Path(args.from_state) if args.from_state else None
    from_state_preview = None
    if from_state_path is not None:
        try:
            from_state_preview = inspect_published_state(from_state_path)
        except StreamDefinitionError as exc:
            print(json.dumps({"status": "refused", "error": str(exc)}, indent=2))
            return 2
    tasks = load_stream_tasks(Path(args.tasks_dir), only=args.task or None, limit=args.limit,
                              manifest=Path(args.manifest) if args.manifest else None,
                              addenda=[Path(a) for a in args.addendum or ()])
    if args.forced_k is not None:
        # A pinned width belongs to the task (block definition), so a later append can pin another one.
        tasks = [replace(t, payload={**dict(t.payload), "forced_k": args.forced_k}) for t in tasks]
    out_dir = Path(args.out_dir)
    roles = dict(cfg.roles)
    if args.mock:
        from .mock_provider import MODEL_ID, PROVIDER_ID

        roles = {k: ModelRef(provider_id=PROVIDER_ID, model_id=MODEL_ID) for k in roles}
    purchases = () if args.no_purchases else ("extra_replicate",)
    # The executor model as it actually runs (the CLI's variant overrides the configured one).
    effective_roles = dict(roles)
    if not args.mock and args.executor_variant:
        effective_roles["executor"] = replace(roles["executor"], variant=args.executor_variant)
    identity_extra = {
        "mode": "mock" if args.mock else "live",
        "roles": {k: v.canonical for k, v in sorted(effective_roles.items())},
        "executor_variant": None if args.mock else args.executor_variant,
        "base_runs": args.base_runs, "max_k": args.k, "refine_rounds": args.refine_rounds,
        "step_cap": args.step_cap, "rollout_timeout": args.rollout_timeout, "b3_mode": args.b3_mode, "seed": args.seed,
        "editor_shell": not args.no_editor_shell, "ablations": ablations_enabled, "purchases": list(purchases),
        "faithful_k": args.faithful_k, "faithful_schedule": args.faithful_schedule,
        # Qualification settings, part of the identity (a resume must use the same ones).
        "seed_programs": bool(args.seed_programs), "force_ablations": bool(args.force_ablations),
        "improver_active_cap": args.improver_cap, "max_ablation_components": max(1, args.max_ablation_components),
        "improver_seed": _improver_seed_digest(args.seed_improver),
        "config_digest": sha256_text(canonical_json({"runtime": dict(cfg.runtime), "allocation": dict(cfg.allocation),
                                                     "budget": dict(cfg.budget_stream)}))[:16],
    }
    infra = infra_identity(roles=effective_roles)
    epoch = infra_epoch(infra)
    plan = {
        "arm": args.arm,
        "start_mode": args.start,
        "out_dir": str(out_dir.resolve()),
        "block_size": args.block_size,
        "max_k": args.k,
        "forced_k": args.forced_k,
        "base_runs": args.base_runs,
        "refine_rounds": args.refine_rounds,
        "cap_usd": args.cap_usd,
        "mode": identity_extra["mode"],
        "mechanisms": mechanisms,
        "qualification": {"seed_programs": bool(args.seed_programs), "force_ablations": bool(args.force_ablations),
                          "ablations": ablations_enabled, "improver_active_cap": args.improver_cap,
                          "max_ablation_components": max(1, args.max_ablation_components),
                          "improver_seed": args.seed_improver and str(Path(args.seed_improver).resolve())},
        "from_state": from_state_preview,
        "infra_epoch": epoch,
        "infra_identity": infra,
        "tasks": [{"task_id": t.task_id, "group_id": t.group_id, "time": t.task_time} for t in tasks],
        "blocks": [[t.task_id for t in tasks[i : i + args.block_size]] for i in range(0, len(tasks), args.block_size)],
    }
    if args.dry_run:
        print(json.dumps({"status": "planned", **plan}, indent=2, sort_keys=True, default=str))
        return 0
    if not tasks and args.close_partial is None:
        raise SystemExit("no DEV tasks to run")
    missing = sorted(set(args.task or ()) - {t.task_id for t in tasks})
    if missing:
        raise SystemExit(f"requested tasks are not DEV Maven bundles in {args.tasks_dir}: {missing}")
    repos = sorted({json.loads((Path(t.payload["bundle"]) / "task_meta.json").read_text(encoding="utf-8")).get("repository")
                    for t in tasks})
    stream_kw = dict(
        out_dir=out_dir, arm_name=f"evoh-b:{args.arm}", start_mode=args.start, mechanisms=mechanisms,
        block_size=args.block_size, parallel=args.parallel, spend_cap_usd=args.cap_usd, infra_epoch=epoch,
        manifest_path=Path(args.manifest) if args.manifest else None, manifest_addenda=[Path(a) for a in args.addendum or ()],
        initial_fitness_version=load_initial_fitness_version(Path(args.fitness_version) if args.fitness_version else None),
        b3_mode=args.b3_mode, repository=repos[0] if len(repos) == 1 else None, identity=identity_extra,
        improver_active_cap=args.improver_cap, from_state=from_state_path,
    )
    # The stream's single owner: the writer lock is taken BEFORE the ledger journal is opened (and so
    # before any ledger recovery) and held for the whole mutating lifecycle.
    try:
        stream = BlockFrozenStreamRunner(**stream_kw)
        with stream.writer():
            if args.close_partial is not None:
                print(json.dumps(stream.close_partial(args.close_partial), indent=2, sort_keys=True, default=str))
                return 0
            return _run_owned_stream(args, stream, tasks, cfg=cfg, roles=roles, mechanisms=mechanisms, purchases=purchases,
                                     epoch=epoch, plan=plan, out_dir=out_dir)
    except (StreamLockedError, StreamDefinitionError, StreamCorruptionError) as exc:
        print(json.dumps({"status": "refused", "error": str(exc)}, indent=2))
        return 2


def _run_owned_stream(args: argparse.Namespace, stream: Any, tasks: list[Any], *, cfg: Any, roles: dict[str, Any],
                      mechanisms: Mapping[str, bool], purchases: tuple[str, ...], epoch: str, plan: dict[str, Any],
                      out_dir: Path) -> int:
    from .block_stream import BlockFrozenStreamRunner, StreamCorruptionError, StreamDefinitionError
    from .evo_runner import EvoRunnerConfig, EvoRunnerDeps, EvoTaskRunner
    from .ledger import BudgetLedger, LedgerLockedError, ObservableUnits
    from .pilot import SpendGuard

    # One durable ledger per stream: a resumed process inherits every earlier reservation and cost.
    per_task = dict(cfg.budget_stream)
    defined = BlockFrozenStreamRunner.defined_task_count(out_dir)
    n_tasks = max(len(tasks), defined) + (len(tasks) if args.append else 0)
    cap = ObservableUnits(
        requests=int(per_task.get("requests_per_task", 3000)) * max(1, n_tasks),
        max_output_tokens=int(per_task.get("output_tokens_per_task", 40_000_000)) * max(1, n_tasks),
        wall_seconds=float(per_task.get("wall_seconds_per_task", 21_600.0)) * max(1, n_tasks),
    )
    journal = out_dir / "ledger.jsonl"
    try:
        ledger = BudgetLedger.load(journal, cap) if journal.is_file() else BudgetLedger(cap, journal_path=journal)
    except LedgerLockedError as exc:
        print(json.dumps({"status": "refused", "error": f"the stream's ledger is held by a running process: {exc}"}, indent=2))
        return 2
    guard = SpendGuard(ledger, cap_usd=args.cap_usd, margin_usd=args.margin_usd)
    stream.before_model_call = guard  # block-end model calls consult the same guard
    live = not args.mock
    mock = None
    if args.mock:
        from .mock_provider import MockProvider

        mock = MockProvider(_ZeroSpendResponder()).start()
    try:
        providers = mock.provider_config() if mock else None
        if live:
            stream.commit_roles_factory = _commit_roles_factory(out_dir, roles, providers, ledger, guard)
        from .p_studies import _dry_distill

        runner = EvoTaskRunner(
            EvoRunnerConfig(
                arm=args.arm, roles=roles, executor_variant=None if args.mock else args.executor_variant,
                base_runs=args.base_runs, max_k=args.k, max_refine_rounds=args.refine_rounds,
                step_cap=args.step_cap, rollout_timeout_s=args.rollout_timeout,
                plugin_mode="record", seed_copilot=live, custom_providers=providers,
                stream_seed=args.seed, mechanisms=mechanisms, start_mode=args.start,
                editor_shell=not args.no_editor_shell,
                ablations=bool(mechanisms.get("ablations", True)) and not args.no_ablations,
                purchases=purchases,
                force_ablations=args.force_ablations, seed_programs=args.seed_programs,
                max_ablation_components=max(1, args.max_ablation_components),
                faithful_k=args.faithful_k, faithful_schedule=args.faithful_schedule, infra_epoch=epoch,
                role_service=True, adaptive_b1=live, cit_live=live and mechanisms.get("fitness_v2", True),
            ),
            EvoRunnerDeps(
                ledger=ledger, workspace_root=stream.workspace_root, before_unit=guard,
                cit_cache_dir=out_dir / "cit", lid_reference_runs=stream.lid_reference_runs,
                exec_distill_fn=None if live else _dry_distill,
                exec_distill_model=roles["reflector"] if live else None,
                splitter_model=roles["fact_splitter"] if live else None,
                stock_cost_fn=_stock_cost_fn(),
            ),
        )
        try:
            if args.seed_improver:
                seeded = stream.seed_improver(json.loads(Path(args.seed_improver).read_text(encoding="utf-8")))
                if seeded is not None:
                    print(json.dumps({"seed_improver": seeded}, indent=2, sort_keys=True, default=str))
            report = stream.run_stream(tasks, runner, stop_after_blocks=args.max_blocks, append=args.append)
        except (StreamDefinitionError, StreamCorruptionError) as exc:
            print(json.dumps({"status": "refused", "error": str(exc)}, indent=2))
            return 2
    finally:
        if mock is not None:
            mock.stop()
        close = getattr(ledger, "close", None)
        if callable(close):
            close()
    report["plan"] = plan
    report["ledger"] = ledger.summary()
    (out_dir / "stream_report.json").write_text(json.dumps(report, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("arm_name", "blocks", "blocks_planned", "partial", "spent_usd", "errors",
                                             "p16_propensities_passed", "state_version", "final_state_digest")}, indent=2, sort_keys=True))
    return 1 if report["errors"] else 0


def _improver_seed_digest(path: str | None) -> str | None:
    if not path:
        return None
    from .block_stream import stable_digest

    return stable_digest(json.loads(Path(path).read_text(encoding="utf-8")))


def _commit_roles_factory(out_dir: Path, roles: Mapping[str, Any], providers: Mapping[str, Any] | None, ledger: Any,
                          guard: Any) -> Any:
    """Block-end roles (Sol consolidator, Luna deduplicator) behind a gateway opened per commit, on first use."""
    from contextlib import contextmanager

    @contextmanager
    def factory() -> Any:
        from .b2_library import make_gateway_consolidator_fn
        from .experience_bank import make_luna_dedup_fn

        with _commit_role_service(out_dir, roles, providers) as client:
            client.ledger = ledger
            client.before_call = guard  # checked before dispatch (the decision journal also checks first)
            yield (make_gateway_consolidator_fn(client=client, model=roles["consolidator"]),
                   make_luna_dedup_fn(client=client, model=roles["lesson_deduplicator"]))

    return factory


def _commit_role_service(out_dir: Path, roles: Mapping[str, Any], providers: Mapping[str, Any] | None) -> Any:
    """Exact-input role gateway for block-end roles (Sol consolidator, Luna deduplicator)."""
    from .gateway import OpenCodeGatewayService

    return OpenCodeGatewayService(
        workspace_dir=out_dir / "commit_roles" / "ws",
        state_root=out_dir / "commit_roles" / "state",
        model=roles["consolidator"],
        plugin_mode="record",
        seed_copilot=providers is None,
        custom_providers=providers,
        extra_permissions=(
            {"action": "shell", "resource": "*", "effect": "deny"},
            {"action": "edit", "resource": "*", "effect": "deny"},
        ),
    )


def _cmd_scrub_credentials(args: argparse.Namespace) -> int:
    """Only for directories where no gateway is running (a stream's own recovery does this under its lock)."""
    from .gateway import scrub_stale_credentials

    done = [r for root in args.root for r in scrub_stale_credentials(Path(root))]
    print(json.dumps({"scrubbed_dbs": len(done), "rows": sum(int(r.get("rows") or 0) for r in done),
                      "dbs": [r.get("db") for r in done]}, indent=2))
    return 0


def add_evoh_b_commands(sub: argparse._SubParsersAction) -> None:
    from .lifecycle_report import add_lifecycle_report_command
    from .live_checks import add_live_check_commands

    add_live_check_commands(sub)
    add_lifecycle_report_command(sub)
    p_scrub = sub.add_parser("scrub-credentials", help="Scrub seeded credentials left in stopped gateway state under a "
                                                       "directory (after a crash); reports counts, never values")
    p_scrub.add_argument("--root", required=True, action="append", help="directory to scan (repeatable)")
    p_scrub.set_defaults(func=_cmd_scrub_credentials)
    p_reg = sub.add_parser("registry", help="Build/inspect the deduplicated run registry (Tier A13)")
    p_reg.add_argument("--out", default=None, help="Optional JSONL path to write the registry")
    p_reg.set_defaults(func=_cmd_registry)

    p_sb = sub.add_parser("scoreboard", help="Compute the development scoreboard on the deduplicated registry (§4)")
    p_sb.add_argument("--phase", default="current")
    p_sb.add_argument("--out", default=None)
    p_sb.set_defaults(func=_cmd_scoreboard)

    p_arch = sub.add_parser("archive", help="Inspect or manage the stratified generic harness archive (Tier D)")
    p_arch.add_argument("action", choices=["list", "champions", "promote-daily", "restore"])
    p_arch.add_argument("--root", required=True, help="an archive directory, or a stream directory (uses its CURRENT version)")
    p_arch.add_argument("--tree-id", default=None)
    p_arch.add_argument("--gate-evidence-id", default=None, help="id of a gate evaluation already recorded in the archive")
    p_arch.add_argument("--gate-evaluation", default=None, help="JSON file with a structured gate evaluation to record first")
    p_arch.add_argument("--operator-approved", action="store_true")
    p_arch.add_argument("--config-digest", default=None, help="promote-daily: the configuration digest the gate was run with")
    p_arch.add_argument("--genericity-review", default=None,
                        help="restore: id of the operator's review of an entry whose genericity screen is unverified")
    p_arch.add_argument("--evict-if-needed", action="store_true", help="restore: displace the weakest active entry if capped")
    p_arch.set_defaults(func=_cmd_archive)

    p_re = sub.add_parser("replay-eval", help="Offline DEV replay evaluation of Fitness v2 and Visibility Control v1")
    p_re.add_argument("--block-id", default="offline-eval")
    p_re.add_argument("--out", default=None)
    p_re.set_defaults(func=_cmd_replay_eval)

    p_task = sub.add_parser("task", help="Inspect TaskSpec forced-DEV bundles and manifest splits (Phase 1)")
    p_task.add_argument("action", choices=["list-forced-dev", "manifest-summary"])
    p_task.add_argument("--manifest", default=None)
    p_task.set_defaults(func=_cmd_task)

    p_st = sub.add_parser("stream", help="Run a block-frozen evoh-b stream on DEV tasks (§2.1, D-8); --dry-run plans only")
    p_st.add_argument("--out-dir", required=True)
    p_st.add_argument("--arm", default="main", choices=["main", "faithful", "stock"])
    p_st.add_argument("--start", default="parent", choices=["parent", "research-champion", "h0"])
    p_st.add_argument("--tasks-dir", default=str(DEFAULT_TASKS_DIR), help="directory of prepared task bundles")
    p_st.add_argument("--task", action="append", help="restrict to these task ids (repeatable)")
    p_st.add_argument("--limit", type=int, default=None)
    p_st.add_argument("--manifest", default=None, help="frozen assignment manifest (default: the P-track manifest)")
    p_st.add_argument("--addendum", action="append", help="forced-DEV manifest addendum (repeatable)")
    p_st.add_argument("--k", type=int, default=1, choices=[1, 2], help="largest agg width B3 may choose (default 1)")
    p_st.add_argument("--forced-k", type=int, default=None, choices=[0, 1, 2], help="fix the width (qualification smoke)")
    p_st.add_argument("--base-runs", type=int, default=2)
    p_st.add_argument("--refine-rounds", type=int, default=0)
    p_st.add_argument("--block-size", type=int, default=5)
    p_st.add_argument("--max-blocks", type=int, default=None)
    p_st.add_argument("--parallel", type=int, default=2)
    p_st.add_argument("--cap-usd", type=float, default=25.0)
    p_st.add_argument("--margin-usd", type=float, default=1.0)
    p_st.add_argument("--executor-variant", default="medium")
    p_st.add_argument("--step-cap", type=int, default=128)
    p_st.add_argument("--rollout-timeout", type=int, default=1500)
    p_st.add_argument("--b3-mode", default="logged", choices=["logged", "acting"])
    p_st.add_argument("--seed", type=int, default=0)
    p_st.add_argument("--off", action="append", help="switch a mechanism off (ablation arm), e.g. --off b3_allocator")
    p_st.add_argument("--fitness-version", default=None, help="initial Fitness v2 version JSON (default: work/evoh-b/fitness)")
    p_st.add_argument("--no-editor-shell", action="store_true")
    p_st.add_argument("--ablations", action="store_true",
                      help="(default on main arm) run fixed leave-one-out ablations (and add-one contrasts when redundant)")
    p_st.add_argument("--no-ablations", action="store_true",
                      help="disable the main arm's fixed component ablation step (equivalent to --off ablations)")
    p_st.add_argument("--no-purchases", action="store_true", help="B3 never buys extra replicates")
    p_st.add_argument("--force-ablations", action="store_true",
                      help="legacy alias: fixed ablations are now default on the main arm")
    p_st.add_argument("--seed-programs", action="store_true",
                      help="qualification: offer the seed C11 programs (policies/programs/) to executor runs whose tree has none")
    p_st.add_argument("--improver-cap", type=int, default=24, help="active-lesson cap of the improver library (default 24)")
    p_st.add_argument("--seed-improver", default=None, metavar="FILE",
                      help="qualification: admit these improver lessons (staged-candidate format) through the stream's "
                           "consolidator as their own version before the first block")
    p_st.add_argument("--max-ablation-components", type=int, default=4,
                      help="maximum adopted components evaluated per task in leave-one-out ablations and add-one contrasts (default 4)")
    p_st.add_argument("--from-state", default=None, metavar="STATE_DIR",
                      help="continue from another stream's published state version (<stream>/state/vNNNN), recording lineage and epoch boundary")
    p_st.add_argument("--faithful-k", type=int, default=1, choices=[1, 2], help="width of the faithful arm")
    p_st.add_argument("--faithful-schedule", default="agg", choices=["agg", "seq"])
    p_st.add_argument("--append", action="store_true",
                      help="add the given tasks that are not yet in this stream as new blocks after the existing ones")
    p_st.add_argument("--close-partial", type=int, default=None, metavar="BLOCK",
                      help="operator action: commit block BLOCK with its staged tasks, recording the rest as skipped")
    p_st.add_argument("--config", default=None)
    p_st.add_argument("--mock", action="store_true", help="zero spend: a local mock model behind real OpenCode and Maven")
    p_st.add_argument("--dry-run", action="store_true", help="plan only: route tasks and print the blocks")
    p_st.set_defaults(func=_cmd_stream)

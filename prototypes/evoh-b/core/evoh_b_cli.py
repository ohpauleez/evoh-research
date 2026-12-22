"""Tier E CLI commands for EvoH Prototype B (`stream`, `config`, `task`, `fitness`, `replay-eval`, `archive`, `registry`,
`scoreboard`; `runs` from `core/runs.py`).

`evoh stream` exit codes (`core/runs.py`, the detached supervisor's restart policy): 0 finished, 1 task errors or a
crash, 2 refused (definition mismatch, corruption, locked), 3 the spend cap stopped it with blocks left, 4 provider
credentials missing or rejected, 5 the free-disk preflight (`[runtime] min_free_disk_gb`) refused to dispatch with blocks
left, 128 + N interrupted by signal N (SIGTERM 143, SIGHUP 129; the block stays uncommitted).

Every command that reads configuration resolves it once with `config.load_config(--config, --isolated-config)` and
runs with that choice active for library code and subprocesses (`config.activated_config`). Nothing here names a task,
a study or a recorded data set: task roots, split manifests, registry roots and the initial fitness version come from
flags or from `[paths]` of the configuration.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
import json
import os
from pathlib import Path
import tempfile
from typing import Any, Callable, Iterator, Mapping, Sequence

from .archive import HarnessArchive
from .config import (STREAM_IDENTITY_DEFAULTS, STREAM_START_TREES, ConfigError, ResolvedConfig, activated_config, identity_runtime,
                     load_config, min_free_disk_gb)
from .fitness import build_registry_from_roots, build_selection_pools, fit_fitness_v2_on_registry, load_recorded_probe_results, task_time_index
from .records import SplitKind


# ── configuration ────────────────────────────────────────────────────────────────────────────


def _add_config_flags(p: argparse.ArgumentParser) -> None:
    p.add_argument("--config", default=None, metavar="FILE",
                   help="configuration file layered over the package, user and repository files (env EVOH_CONFIG)")
    p.add_argument("--isolated-config", action="store_true",
                   help="ignore the package, user and repository files: built-in defaults and --config only")


def _load_cfg(args: argparse.Namespace) -> ResolvedConfig:
    try:
        return load_config(Path(args.config) if args.config else None, isolated=True if args.isolated_config else None)
    except ConfigError as exc:
        raise SystemExit(f"configuration: {exc}") from None


def _configured(fn: Callable[[argparse.Namespace, ResolvedConfig], int]) -> Callable[[argparse.Namespace], int]:
    """Run a command with its resolved configuration, active for the code it calls (`activated_config`)."""

    def run(args: argparse.Namespace) -> int:
        cfg = _load_cfg(args)
        with activated_config(args.config, isolated=bool(args.isolated_config)):
            return fn(args, cfg)

    run.__name__ = fn.__name__
    run.__doc__ = fn.__doc__
    return run


def _paths_or(flag_values: Sequence[str] | None, cfg: ResolvedConfig, key: str) -> list[Path]:
    """Flag values when given (repeatable flags), else `[paths] <key>` of the configuration."""
    vals = flag_values if flag_values else (cfg.section("paths").get(key) or ())
    return [Path(v) for v in vals]


def _require(values: Sequence[Path], what: str, flag: str, key: str) -> list[Path]:
    if not values:
        raise SystemExit(f"no {what}: pass {flag} (repeatable) or set [paths] {key} in a config file "
                         "(--config FILE, $XDG_CONFIG_HOME/evoh/evoh.toml or .evoh/evoh.toml)")
    return list(values)


def _print(payload: Any) -> None:
    print(json.dumps(payload, indent=2, sort_keys=True, default=str))


# ── registry, scoreboard, fitness, replay evaluation ─────────────────────────────────────────


def _registry(args: argparse.Namespace, cfg: ResolvedConfig) -> Any:
    roots = _require(_paths_or(args.registry_root, cfg, "registry_roots"), "registry roots", "--registry-root", "registry_roots")
    return build_registry_from_roots(roots, _paths_or(args.manifest, cfg, "manifests"))


@_configured
def _cmd_registry(args: argparse.Namespace, cfg: ResolvedConfig) -> int:
    reg = _registry(args, cfg)
    if args.out:
        reg.save(Path(args.out))
    print(json.dumps(reg.summary(), indent=2, sort_keys=True))
    return 0


@_configured
def _cmd_scoreboard(args: argparse.Namespace, cfg: ResolvedConfig) -> int:
    from .scoreboard import compute_scoreboard

    sb = compute_scoreboard(_registry(args, cfg), phase=args.phase)
    if args.out:
        sb.write(Path(args.out))
    print(json.dumps(sb.to_dict(), indent=2, sort_keys=True))
    return 0


@_configured
def _cmd_replay_eval(args: argparse.Namespace, cfg: ResolvedConfig) -> int:
    from .visibility_control import evaluate_visibility_offline_dm

    reg = _registry(args, cfg)
    roots = _paths_or(args.registry_root, cfg, "registry_roots")
    dev_t1 = reg.filter(split="DEV", has_signals=True)
    fv, fit_metrics = fit_fitness_v2_on_registry(
        dev_t1, block_id=args.block_id, pools=build_selection_pools(dev_t1, decision_roots=roots),
        probe_results=load_recorded_probe_results(_paths_or(args.probe_eval, cfg, "probe_evals")),
        task_times=task_time_index({e.task_id for e in dev_t1}, task_roots=_paths_or(args.tasks_dir, cfg, "task_roots"),
                                   manifest_paths=_paths_or(args.manifest, cfg, "manifests")))
    vis_dm = evaluate_visibility_offline_dm(reg.entries(), lambda_cost=float(cfg.allocation.get("visibility_lambda_cost", 0.05)),
                                            assignment_dirs=[Path(p) for p in args.assignment_dir or ()])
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


def _cmd_fitness(args: argparse.Namespace) -> int:
    from .fitness import run_report_command

    return run_report_command(args)


# ── archive ──────────────────────────────────────────────────────────────────────────────────


def _computed_daily_gate(args: argparse.Namespace, arch: HarnessArchive) -> dict[str, Any]:
    """The archive gate record for `promote-daily`, built only from a verified `core/gate.py` record.

    Hand-written gate JSON is refused: the record must carry the HMAC receipt that
    `gate.evaluate` wrote with the daily data root's key, bind to this archive
    entry's tree and to the baseline (the archive's current daily champion tree, else
    the empty H0 tree), re-derive every look, and be a final `non_inferior` record:
    the same `verified_level` that daily selection uses.
    """
    import re

    from . import gate as G
    from .daily import DEFAULT_DATA_ROOT

    data_root = Path(args.data_root) if getattr(args, "data_root", None) else Path(DEFAULT_DATA_ROOT)
    refusal = "P8 violation: promote-daily needs a gate record computed by core/gate.py (`evoh gate evaluate`) with its receipt"
    try:
        if args.gate_evaluation:
            record, receipt = G.load_evidence(Path(args.gate_evaluation))
        else:
            gid = str(args.gate_evidence_id)
            if not re.fullmatch(r"gate-[0-9a-f]{32}", gid):
                raise ValueError("not a computed gate id")
            matches = sorted((data_root / "repos").glob(f"*/recommendations/gates/{gid.removeprefix('gate-')}/record.json"))
            if len(matches) != 1:
                raise ValueError("gate id not found under the data root")
            record, receipt = G.load_evidence(matches[0])
    except (OSError, ValueError) as exc:
        raise PermissionError(f"{refusal}: {exc}") from None
    entry = arch.entries.get(str(args.tree_id))
    if entry is None:
        raise PermissionError(f"P8 violation: tree {args.tree_id!r} is not in the archive")
    champion = arch.entries.get(str(arch.daily_champion_id)) if arch.daily_champion_id else None
    baseline = dict(champion.tree) if champion is not None else {}
    level = G.verified_level(record, tree=dict(entry.tree), baseline_tree=baseline, receipt=receipt,
                             key_path=G.receipt_key_path(data_root))
    if level is None or record.get("tree_id") != entry.tree_id:
        raise PermissionError(f"{refusal}; this record is unverified, names another tree, or was measured against "
                              "another baseline than the archive's current daily champion (or H0)")
    if level != "non_inferior" or record.get("state") != "final":
        raise PermissionError(f"P8 violation: gate evidence level is {level!r} ({record.get('state')}, "
                              f"{record.get('reason')}); promote-daily requires a final 'non_inferior' record")
    look = record["looks"][record["decided_look"]]
    return {
        "gate_evaluation_id": record["gate_evaluation_id"], "tree_id": entry.tree_id,
        "config_digest": record["config_digest"],
        "replay_non_inferiority": {"n_tasks": look["used_tasks"], "delta": look["estimate_mean"],
                                   "margin": record["config"]["margin"], "non_inferior": True, "method": record["method"],
                                   "p_value": look["p_ni"], "alpha_look": look["alpha_k"],
                                   "alpha": record["config"]["alpha"], "decided_look": record["decided_look"]},
        "operator_approval_id": f"cli-operator-approved:{record['gate_evaluation_id']}",
        "evidence_level": level,
        "computed_gate": {"schema": record["schema"], "record_sha256": G.digest(record), "tree_hash": record["tree_hash"],
                          "baseline_tree_hash": record["baseline_tree_hash"], "gate_model": record["gate_model"],
                          "evidence_key": record["evidence_key"], "receipt_schema": receipt.get("schema")},
    }


def _cmd_archive(args: argparse.Namespace) -> int:
    from .block_stream import BlockFrozenStreamRunner, published_version_of, resolve_archive_root

    root = Path(args.root)
    stream_dir = root if (root / "state" / "CURRENT").is_file() else None
    arch = HarnessArchive(resolve_archive_root(root))
    if args.action == "list":
        payload = {
            "active": [e.to_dict() for e in arch.active_entries()],
            "research": [{"tree_id": e.tree_id, "genericity_verified": e.genericity_verified,
                          "genericity_problems": list(e.genericity_problems), "genericity_review": e.genericity_review,
                          "research_class": e.research_class, "research_class_inferred": e.research_class_inferred,
                          "screen_version": e.screen_version, "judged_epoch": e.judged_epoch, "status_reason": e.status_reason,
                          "rescreens": len(e.rescreens)}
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
    if args.action == "rescreen":
        if stream_dir is None:
            raise SystemExit("rescreen needs a stream directory (--root STREAM): the result is published as an operator version")
        return _archive_rescreen(args, stream_dir)
    if not args.tree_id:
        raise SystemExit(f"--tree-id is required for {args.action}")
    if args.action == "promote-daily":
        if not args.gate_evaluation and not args.gate_evidence_id:
            raise SystemExit("--gate-evaluation <record.json> (or --gate-evidence-id <gate id>) from `evoh gate evaluate` "
                             "is required for promote-daily")
        kw: dict[str, Any] = {
            "tree_id": args.tree_id, "operator_approved": bool(args.operator_approved),
            "config_digest": args.config_digest, "gate_evaluation": _computed_daily_gate(args, arch),
        }
        kw["gate_evidence_id"] = kw["gate_evaluation"]["gate_evaluation_id"]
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


def _archive_rescreen(args: argparse.Namespace, stream_dir: Path) -> int:
    """`evoh archive rescreen --root STREAM [--dry-run] [--tree-id ID] [--limit N]` (decision L): re-screen research
    entries with the current genericity screen, published as an operator version. The stream's recorded identity
    supplies the epoch, the archive settings, the task roots and manifests (origin fix identifiers) and, for a live
    stream, the `fact_splitter` role (its calls are recorded in the stream's ledger and journaled)."""
    from .block_stream import BlockFrozenStreamRunner, StreamLockedError

    d = json.loads((stream_dir / "stream.json").read_text(encoding="utf-8")) if (stream_dir / "stream.json").is_file() else {}
    ident = dict(d.get("identity") or {})
    supply = dict((d.get("metadata") or {}).get("supply") or {})
    settings = dict(ident.get("settings") or {})
    runner = BlockFrozenStreamRunner(
        out_dir=stream_dir, infra_epoch=str(ident.get("infra_epoch") or "epoch:unknown"), repository=ident.get("repository"),
        task_roots=[Path(r) for r in supply.get("roots") or ()],
        manifest_paths=[Path(m) for m in supply.get("manifests") or ()] or None, archive_settings=settings.get("archive"))
    tree_ids = [args.tree_id] if args.tree_id else None
    if args.dry_run:
        _print(runner.rescreen_research(dry_run=True, tree_ids=tree_ids, limit=args.limit))
        return 0
    ledger = None
    roles = dict(ident.get("roles") or {})
    try:
        if ident.get("mode") == "live" and roles.get("fact_splitter"):
            from .archive import make_model_fact_splitter
            from .config import ModelRef
            from .ledger import BudgetLedger, LedgerLockedError, ObservableUnits
            from .role_model import role_model_fn

            ref = ModelRef.parse(str(roles["fact_splitter"]))
            journal = stream_dir / "ledger.jsonl"
            try:
                cap = ObservableUnits(requests=10**9, max_output_tokens=10**12, wall_seconds=1e12)
                ledger = BudgetLedger.load(journal, cap) if journal.is_file() else BudgetLedger(cap, journal_path=journal)
            except LedgerLockedError as exc:
                _print({"status": "refused", "error": f"the stream's ledger is held by a running process: {exc}"})
                return 2
            runner.rescreen_splitter_factory = lambda repo: make_model_fact_splitter(
                role_model_fn(ref, "fact_splitter", ledger=ledger, task_id="operator:rescreen"), repo=repo)
        rec = runner.rescreen_research(tree_ids=tree_ids, limit=args.limit)
    except (StreamLockedError, ValueError) as exc:
        _print({"status": "refused", "error": str(exc)})
        return 2
    finally:
        if ledger is not None:
            ledger.close()
    _print(rec)
    return 0


# ── tasks and manifests ──────────────────────────────────────────────────────────────────────


@_configured
def _cmd_task_list_forced_dev(args: argparse.Namespace, cfg: ResolvedConfig) -> int:
    from .task_spec import build_frontier_task_specs, build_vek_task_specs

    specs = [*(s for r in args.frontier_root or () for s in build_frontier_task_specs(Path(r))),
             *(s for r in args.vek_root or () for s in build_vek_task_specs(Path(r)))]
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


@_configured
def _cmd_task_manifest_summary(args: argparse.Namespace, cfg: ResolvedConfig) -> int:
    from .user_manifest import load_split_index

    manifests = _require(_paths_or(args.manifest, cfg, "manifests"), "split manifests", "--manifest", "manifests")
    index = load_split_index(manifests)
    by_split: dict[str, int] = {}
    for info in index.infos.values():
        by_split[info.split.value] = by_split.get(info.split.value, 0) + 1
    print(json.dumps({"total_tasks": len(index.infos), "by_split": dict(sorted(by_split.items())),
                      "excluded": len(index.excluded), "manifests": list(index.sources)}, indent=2))
    return 0


def _cmd_task_manifest_init(args: argparse.Namespace) -> int:
    from .user_manifest import init_user_manifest

    try:
        path = init_user_manifest(Path(args.out), force=bool(args.force))
    except FileExistsError as exc:
        raise SystemExit(str(exc)) from None
    _print({"manifest": str(path), "tasks": 0})
    return 0


def _cmd_task_manifest_add(args: argparse.Namespace) -> int:
    from .user_manifest import add_dev_tasks

    try:
        res = add_dev_tasks(Path(args.manifest_file), [Path(d) for d in args.dev], group=args.group)
    except (ValueError, FileNotFoundError) as exc:
        raise SystemExit(str(exc)) from None
    _print({**res, "hint": "run them with: evoh stream --manifest <this file> --tasks-dir <the directory holding the tasks>"})
    return 0


# ── stream task supply ───────────────────────────────────────────────────────────────────────

SKIP_NOT_LISTED = "not-in-any-manifest"
SKIP_HELD_OUT = "held-out"
SKIP_SCREEN = "screen-excluded"
SKIP_UNSUPPORTED = "unsupported-kind"
SKIP_DUPLICATE = "duplicate-id"
SKIP_NOT_FOUND = "not-found"
SKIP_TOOL = "tool-unavailable"  # a TaskSpec kind (VEK, frontier) whose tools are not configured
SKIP_INVALID = "invalid-task"  # a task.json bundle that does not satisfy its schema


@dataclass
class TaskSupply:
    """The DEV tasks a stream can run from its task roots, in task-time order, and every task it skipped, with why."""

    tasks: list[Any] = field(default_factory=list)  # BlockTaskInput
    skipped: list[dict[str, Any]] = field(default_factory=list)
    roots: list[str] = field(default_factory=list)
    manifests: list[str] = field(default_factory=list)
    repositories: dict[str, str] = field(default_factory=dict)  # task id -> repository (from DEV bundle metadata)
    profiles: dict[str, Any] = field(default_factory=dict)  # task id -> lang_profiles.LangProfile

    def unavailable(self, requested: Sequence[str]) -> dict[str, str]:
        have = {t.task_id for t in self.tasks}
        why = {s["task_id"]: f"{s['reason']}: {s['detail']}" for s in self.skipped if s["reason"] != SKIP_DUPLICATE}
        return {tid: why.get(tid, f"{SKIP_NOT_FOUND}: no directory of that name under the task roots")
                for tid in dict.fromkeys(requested) if tid not in have}

    def to_dict(self) -> dict[str, Any]:
        return {"roots": list(self.roots), "manifests": list(self.manifests), "tasks": len(self.tasks),
                "skipped_by_reason": dict(sorted(Counter(s["reason"] for s in self.skipped).items())),
                "skipped": list(self.skipped)}


def _screen_ineligible(root: Path) -> set[str]:
    """Task ids a root's `screen.jsonl` (latest row per task) marks ineligible; only `task_id`/`eligible` are used."""
    path = root / "screen.jsonl"
    latest: dict[str, bool] = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                latest[str(row.get("task_id"))] = bool(row.get("eligible"))
    return {tid for tid, ok in latest.items() if not ok}


def discover_stream_tasks(task_roots: Sequence[Path], manifests: Sequence[Path], *, only: Sequence[str] | None = None,
                          limit: int | None = None, config: Any = None) -> TaskSupply:
    """DEV task bundles under `task_roots`, routed by the merged split `manifests` BEFORE any bundle file is read.

    Only DEV bundles are opened (their `task_meta.json` or `task.json`); held-out (HOLDOUT, VAULT, PROSPECTIVE),
    unlisted and screen-excluded directories are reported by name and never read. Kinds: Maven bundles, command tasks
    (`task.json`, `evoh.task/v1`), and VEK and frontier bundles when their tools are configured (else
    `tool-unavailable`); mixed kinds may share a stream. Each task's language/repository profile comes from
    `lang_profiles.profile_for_task` under `config` (default: the resolved configuration); a profile other than the plain
    built-in default enters the task's record. Order: task time (`fix_timestamp`, else the commit `timestamp`; a
    command task's `task_time`), ties by (group id, task id). A task id found under several roots is taken from the
    first.
    """
    from .block_stream import BlockTaskInput
    from .lang_profiles import profile_config, profile_for_task
    from .heldout_pool import SKIP_WITHHELD, learning_ineligible_ids, stream_withheld_reason
    from .task_adapters import classify_bundle, task_profile_payload
    from .task_spec import configured_tool_paths
    from .user_manifest import load_split_index

    index = load_split_index(manifests)
    # Composites and evaluation-only rows (lid-eval, C6) never enter a learning stream.
    withheld_ids = learning_ineligible_ids(manifests)
    supply = TaskSupply(roots=[str(Path(r).resolve()) for r in task_roots], manifests=list(index.sources))
    wanted = set(only) if only else None
    first_root: dict[str, str] = {}
    rows: list[tuple[float, str, str, Any]] = []
    cfg = config if config is not None else load_config()
    pcfg = profile_config(cfg)
    tools: dict[str, Any] = {}

    def skip(tid: str, reason: str, detail: str, root: Path) -> None:
        supply.skipped.append({"task_id": tid, "reason": reason, "detail": detail, "root": str(root)})

    for root in (Path(r) for r in task_roots):
        if not root.is_dir():
            raise SystemExit(f"task root {root} does not exist or is not a directory")
        ineligible = _screen_ineligible(root)
        for bundle in sorted(p for p in root.iterdir() if p.is_dir()):
            tid = bundle.name
            if wanted is not None and tid not in wanted:
                continue
            if tid in first_root:
                skip(tid, SKIP_DUPLICATE, f"also under {first_root[tid]}; the first root wins", root)
                continue
            first_root[tid] = str(root)
            info = index.get(tid)
            if tid in index.excluded:
                skip(tid, SKIP_SCREEN, f"excluded by a manifest: {index.excluded[tid][:160]}", root)
                continue
            if info is None:
                skip(tid, SKIP_NOT_LISTED, "no split manifest lists this task (never opened)", root)
                continue
            if info.split != SplitKind.DEV:
                skip(tid, SKIP_HELD_OUT, f"{info.split.value} (never opened)", root)
                continue
            withheld = stream_withheld_reason(info, learning_ineligible=withheld_ids)
            if withheld:
                skip(tid, SKIP_WITHHELD, f"{withheld} (never opened)", root)
                continue
            if tid in ineligible:
                skip(tid, SKIP_SCREEN, f"ineligible in {root / 'screen.jsonl'}", root)
                continue
            if (bundle / "task.json").is_file() and not tools:
                tools.update(configured_tool_paths(cfg))
            binfo = classify_bundle(bundle, tools=tools or None)
            if binfo.task_type is None:
                skip(tid, binfo.skip_reason or SKIP_UNSUPPORTED, binfo.skip_detail, root)
                continue
            supply.repositories[tid] = binfo.repository
            supply.profiles[tid] = profile_for_task(dict(binfo.meta), profile_cfg=pcfg, workspace=binfo.workspace)
            payload = {"bundle": str(bundle), **({"repository": binfo.repository} if binfo.repository else {}),
                       **task_profile_payload(binfo, profile_cfg=pcfg)}
            band = info.band if info.band and info.band != "unknown" else (binfo.band or "unknown")
            rows.append((binfo.task_time, info.group_id, tid, BlockTaskInput(tid, info.group_id, binfo.task_time, SplitKind.DEV,
                                                                             band, binfo.failure_class or "unknown",
                                                                             payload, binfo.task_type)))
    rows.sort(key=lambda r: (r[0], r[1], r[2]))
    supply.tasks = [r[3] for r in rows]
    if limit:
        supply.tasks = supply.tasks[:limit]
    return supply


def stream_profile(supply: TaskSupply, tasks: Sequence[Any]) -> Any:
    """The stream's language/repository profile (its executor-bank and improver scopes): the profile all `tasks`
    share, else `generic` (a mixed-language stream)."""
    from .lang_profiles import DEFAULT_PROFILE, GENERIC_PROFILE, load_profile

    profs = {supply.profiles[t.task_id].name: supply.profiles[t.task_id] for t in tasks if t.task_id in supply.profiles}
    if len(profs) == 1:
        return next(iter(profs.values()))
    return load_profile(GENERIC_PROFILE) if profs else load_profile(DEFAULT_PROFILE)


def stream_profile_kwargs(out_dir: Path, supply: TaskSupply, tasks: Sequence[Any], *,
                          from_state: Path | None = None) -> dict[str, Any]:
    """Profile/scopes for the stream, preserving historical scopes before inference.

    A new empty stream infers a generic task's language from public runners (or
    unambiguous workspace markers); mixed languages remain generic. A resume,
    append, or explicit published-state import keeps its recorded scopes. Legacy
    initialized state without a usable identity/snapshot is refused, not silently
    reinterpreted. Callers importing a state must supply ``from_state`` here as
    well as to BlockFrozenStreamRunner.
    """
    from .lang_profiles import available_profiles, exec_scope, improve_scope, load_profile
    from .task_adapters import public_runner_exec_scope

    prof = stream_profile(supply, tasks)

    def recorded(ident: Any) -> dict[str, Any]:
        if not isinstance(ident, dict) or any(not isinstance(ident.get(k), str) or not ident[k].strip()
                                              for k in ("exec_scope", "improver_scope")):
            raise ValueError("historical stream has no complete recorded scopes; explicit recovery/migration is required")
        known_profile = prof
        if exec_scope(prof) != ident["exec_scope"]:
            known_profile = next((p for p in map(load_profile, available_profiles()) if exec_scope(p) == ident["exec_scope"]), prof)
        return {"profile": known_profile, "exec_scope": exec_scope(known_profile, recorded_scope=ident["exec_scope"]),
                "improver_scope": ident["improver_scope"]}

    def historical(root: Path) -> dict[str, Any]:
        path = root / "stream.json"
        if path.exists():
            value = json.loads(path.read_text(encoding="utf-8"))
            return recorded(value.get("identity") if isinstance(value, dict) else None)
        # A detached/copied historical stream can retain snapshots without its
        # definition. All available scope pairs must agree; never guess from its
        # newly selected tasks or read/rewrite the imported lesson store.
        pairs = set()
        for snapshot in sorted((root / "blocks").glob("*/snapshot.json")):
            value = json.loads(snapshot.read_text(encoding="utf-8"))
            pair = {"exec_scope": value.get("bank_scope"), "improver_scope": value.get("improver_scope")} if isinstance(value, dict) else {}
            checked = recorded(pair)
            pairs.add((checked["exec_scope"], checked["improver_scope"]))
        if len(pairs) == 1:
            executor, improver = next(iter(pairs))
            return recorded({"exec_scope": executor, "improver_scope": improver})
        if len(pairs) > 1:
            raise ValueError("historical stream snapshots disagree on scopes; explicit recovery/migration is required")
        raise ValueError("historical stream has no recorded scopes; explicit recovery/migration is required")

    root = Path(out_dir)
    if (root / "stream.json").exists():
        return historical(root)
    state = root / "state"
    if (state.is_dir() and any(state.iterdir())) or any((root / "blocks").glob("*/snapshot.json")):
        return historical(root)
    if from_state is not None:
        from .block_stream import inspect_published_state

        info = inspect_published_state(Path(from_state))
        if not info.get("source_stream_dir"):
            raise ValueError("imported state has no source stream for recorded scopes; explicit recovery/migration is required")
        return historical(Path(info["source_stream_dir"]))
    scopes = {public_runner_exec_scope(t, supply.profiles.get(t.task_id, prof)) for t in tasks}
    scope = next(iter(scopes)) if len(scopes) == 1 else exec_scope(prof)
    return {"profile": prof, "exec_scope": scope, "improver_scope": improve_scope(prof)}


def _as_paths(v: Path | str | Sequence[Path | str] | None) -> list[Path]:
    if v is None:
        return []
    if isinstance(v, (str, Path)):
        return [Path(v)]
    return [Path(x) for x in v]


def load_stream_tasks(tasks_dir: Path | Sequence[Path] | None = None, *, only: list[str] | None = None,
                      limit: int | None = None, manifest: Path | Sequence[Path] | None = None,
                      addenda: Sequence[Path] | None = None, manifests: Sequence[Path] | None = None) -> list[Any]:
    """DEV task bundles as `BlockTaskInput`s in task-time order (`discover_stream_tasks`).

    Task roots default to `[paths] task_roots` and manifests to `[paths] manifests` of the resolved configuration
    (`config.load_config()`, so a command's `--config` applies). A requested task (`only`) that is not runnable
    raises `SystemExit` with the reason.
    """
    cfg = None
    roots = _as_paths(tasks_dir)
    mans = _as_paths(manifests) or _as_paths(manifest)
    if not roots or not mans:
        cfg = load_config()
    roots = roots or _require(_paths_or(None, cfg, "task_roots"), "task roots", "--tasks-dir", "task_roots")
    mans = (mans or _require(_paths_or(None, cfg, "manifests"), "split manifests", "--manifest", "manifests")) + _as_paths(addenda)
    supply = discover_stream_tasks(roots, mans, only=only, limit=limit)
    bad = supply.unavailable(only or ())
    if bad:
        raise SystemExit("requested tasks are not runnable DEV tasks: "
                         + "; ".join(f"{tid}: {why}" for tid, why in sorted(bad.items())))
    return supply.tasks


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


def _stock_cost_fn(registry_roots: Sequence[Path], manifests: Sequence[Path]) -> Any:
    """`task_id -> (usd, source)`: mean cost of recorded stock (H0) runs of the same task in the registry over
    `registry_roots`; None without registry roots (the runner then uses `[allocation] stock_cost_usd`, `declared`)."""
    if not registry_roots:
        return None
    cache: dict[str, Any] = {}

    def fn(task_id: str) -> tuple[float, str] | None:
        if "reg" not in cache:
            try:
                cache["reg"] = list(build_registry_from_roots(registry_roots, manifests).entries())
            except Exception:  # noqa: BLE001 - no registry: the runner uses its labelled declared cost
                cache["reg"] = []
        costs = [float(e.cost_usd) for e in cache["reg"]
                 if e.task_id == task_id and e.cost_usd and (e.arm in ("stock", "h0") or "-cal-" in e.run_id)]
        return (round(sum(costs) / len(costs), 6), f"registry:stock-runs(n={len(costs)})") if costs else None

    return fn


# ── stream settings and identity ─────────────────────────────────────────────────────────────

# `evoh stream` flag (argparse dest) -> `[stream]` key. Flags default to None and override the configuration.
STREAM_FLAGS: dict[str, str] = {
    "k": "k", "base_runs": "base_runs", "refine_rounds": "refine_rounds", "parallel": "parallel",
    "block_size": "block_size", "warmup_blocks": "warmup_blocks", "warmup_block_size": "warmup_block_size",
    "cap_usd": "cap_usd", "margin_usd": "margin_usd",
    "executor_variant": "executor_variant", "step_cap": "step_cap", "rollout_timeout": "rollout_timeout_s",
    "b3_mode": "b3_mode", "seed": "seed", "improver_cap": "improver_cap",
    "max_ablation_components": "max_ablation_components", "faithful_k": "faithful_k",
    "faithful_schedule": "faithful_schedule", "start_tree": "start_tree",
}
# How fast or how far a stream runs, never what it learns: outside the identity, so a resume may change them.
OPERATIONAL_STREAM_KEYS = frozenset({"cap_usd", "margin_usd", "parallel"})
_STREAM_CHOICES = {"k": (1, 2), "faithful_k": (1, 2), "faithful_schedule": ("agg", "seq"), "b3_mode": ("logged", "acting"),
                   "start_tree": STREAM_START_TREES}
_STREAM_INTS = ("k", "base_runs", "refine_rounds", "parallel", "block_size", "warmup_blocks", "warmup_block_size", "step_cap",
                "rollout_timeout_s", "seed", "improver_cap", "max_ablation_components", "faithful_k", "reexec_replicates")
_STREAM_FLOATS = ("cap_usd", "margin_usd", "outcome_delta")


def resolve_stream_settings(args: argparse.Namespace, cfg: ResolvedConfig) -> tuple[dict[str, Any], dict[str, str]]:
    """The stream's settings (`[stream]`, overridden by flags) and where each came from (`flag` or `config`).

    `block_size = 0` means two waves of `parallel` tasks (2 x parallel, the block-size decision of 2026-12-14);
    `executor_variant = ""` keeps the executor role's own variant.
    """
    values = cfg.section("stream")
    values.setdefault("start_tree", STREAM_IDENTITY_DEFAULTS["start_tree"])
    origin = {k: "config" for k in values}
    for dest, key in STREAM_FLAGS.items():
        v = getattr(args, dest, None)
        if v is not None:
            values[key], origin[key] = v, "flag"
    try:
        for k in _STREAM_INTS:
            if k in values:
                values[k] = int(values[k])
        for k in _STREAM_FLOATS:
            if k in values:
                values[k] = float(values[k])
    except (TypeError, ValueError) as exc:
        raise SystemExit(f"[stream] settings: {exc}") from None
    for k, allowed in _STREAM_CHOICES.items():
        if values.get(k) not in allowed:
            raise SystemExit(f"[stream] {k} = {values.get(k)!r} ({origin.get(k)}); expected one of {list(allowed)}")
    if values["parallel"] < 1 or values["base_runs"] < 1 or values["block_size"] < 0:
        raise SystemExit("[stream] parallel and base_runs must be >= 1 and block_size >= 0")
    if values.get("warmup_blocks", 0) < 0 or values.get("warmup_block_size", 0) < 0:
        raise SystemExit("[stream] warmup_blocks and warmup_block_size must be >= 0")
    if values["block_size"] == 0:
        values["block_size"] = 2 * values["parallel"]
        origin["block_size"] = f"{origin['block_size']}:2x-parallel"
    values["max_ablation_components"] = max(1, values["max_ablation_components"])
    values["executor_variant"] = str(values.get("executor_variant") or "")
    return values, origin


def _start_tree_identity(start_tree: str) -> dict[str, Any]:
    """Identity fields of a non-default start tree: its label and the content id of the tree it names."""
    from . import harness_tree as HT
    from .programs import seed_program_tree

    return {"start_tree": start_tree, "start_tree_id": "tree:" + HT.tree_fingerprint(seed_program_tree())[:16]}


def _mechanisms(args: argparse.Namespace, cfg: ResolvedConfig) -> dict[str, bool]:
    mechanisms = dict(cfg.mechanisms)
    for off in args.off or ():
        if off not in mechanisms:
            raise SystemExit(f"unknown mechanism {off!r}; known: {sorted(mechanisms)}")
        mechanisms[off] = False
    if args.no_ablations:
        mechanisms["ablations"] = False
    return mechanisms


@dataclass
class StreamIdentityParts:
    """Everything `evoh stream` puts into a stream's identity, computed from flags and the resolved configuration."""

    settings: dict[str, Any]
    origin: dict[str, str]
    mechanisms: dict[str, bool]
    roles: dict[str, Any]
    effective_roles: dict[str, Any]
    identity_extra: dict[str, Any]
    legacy_identity: dict[str, Any]
    ablations_enabled: bool
    purchases: tuple[str, ...]


def stream_identity_parts(args: argparse.Namespace, cfg: ResolvedConfig, *, toolchain: Any) -> StreamIdentityParts:
    """The v4 identity extras (every resolved behaviour setting and its digest) and the v3 form of the same stream."""
    from .config import ModelRef, legacy_config_digest
    from .infra_identity import toolchain_identity
    from .records import canonical_json, sha256_text

    settings, origin = resolve_stream_settings(args, cfg)
    mechanisms = _mechanisms(args, cfg)
    ablations_enabled = bool(mechanisms.get("ablations", True)) or bool(args.force_ablations)
    roles = dict(cfg.roles)
    if args.mock:
        from .mock_provider import MODEL_ID, PROVIDER_ID

        roles = {k: ModelRef(provider_id=PROVIDER_ID, model_id=MODEL_ID) for k in roles}
    purchases = () if args.no_purchases else ("extra_replicate",)
    # The executor model as it actually runs (the stream's variant overrides the configured one).
    effective_roles = dict(roles)
    variant = settings["executor_variant"]
    if not args.mock and variant:
        effective_roles["executor"] = replace(roles["executor"], variant=variant)
    common = {
        "mode": "mock" if args.mock else "live",
        "roles": {k: v.canonical for k, v in sorted(effective_roles.items())},
        "executor_variant": None if args.mock else variant,
        "base_runs": settings["base_runs"], "max_k": settings["k"], "refine_rounds": settings["refine_rounds"],
        "step_cap": settings["step_cap"], "rollout_timeout": settings["rollout_timeout_s"], "b3_mode": settings["b3_mode"],
        "seed": settings["seed"], "editor_shell": not args.no_editor_shell, "ablations": ablations_enabled,
        "purchases": list(purchases), "faithful_k": settings["faithful_k"], "faithful_schedule": settings["faithful_schedule"],
        # Qualification settings, part of the identity (a resume must use the same ones).
        "seed_programs": bool(args.seed_programs), "force_ablations": bool(args.force_ablations),
        "improver_active_cap": settings["improver_cap"], "max_ablation_components": settings["max_ablation_components"],
        "improver_seed": _improver_seed_digest(args.seed_improver),
        # The H0p start tree (seed programs as tree components) and its content; absent at the default, as before it existed.
        **(_start_tree_identity(settings["start_tree"]) if settings["start_tree"] != STREAM_IDENTITY_DEFAULTS["start_tree"] else {}),
    }
    from .infra_identity import NO_TOOLCHAIN_IDENTITY

    tc_ident = toolchain_identity(toolchain) if toolchain is not None else dict(NO_TOOLCHAIN_IDENTITY)
    behaviour = {
        "stream": {k: v for k, v in sorted(settings.items())
                   if k not in OPERATIONAL_STREAM_KEYS and not (k in STREAM_IDENTITY_DEFAULTS and v == STREAM_IDENTITY_DEFAULTS[k])},
        "allocation": dict(sorted(cfg.allocation.items())),
        "runtime": identity_runtime(cfg),  # without the operational keys (`OPERATIONAL_RUNTIME_KEYS`)
        "budget": {"defaults": dict(sorted(cfg.budget_defaults.items())), "stream": dict(sorted(cfg.budget_stream.items()))},
        "mechanisms": dict(sorted(mechanisms.items())),
        "visibility": dict(sorted(cfg.section("visibility").items())),
        "archive": dict(sorted(cfg.section("archive").items())),
        "toolchain": ({**tc_ident, "java_home": str(toolchain.java_home), "mvn": str(toolchain.mvn_bin)}
                      if toolchain is not None else tc_ident),
    }
    identity_extra = {**common, "settings": behaviour, "settings_digest": sha256_text(canonical_json(behaviour))[:16]}
    legacy = {**common, "config_digest": legacy_config_digest(cfg)}
    return StreamIdentityParts(settings, origin, mechanisms, roles, effective_roles, identity_extra, legacy,
                               ablations_enabled, purchases)


@contextmanager
def _tmp_on_disk(tmp: Path) -> Iterator[None]:
    """Temporary files of the stream process and its subprocesses (kernel builds, sandboxes) on the configured
    on-disk `tmp_root` (decision K); the previous environment is restored afterwards."""
    tmp.mkdir(parents=True, exist_ok=True)
    saved_env, saved_dir = os.environ.get("TMPDIR"), tempfile.tempdir
    saved_root = os.environ.get("EVOH_TMP_ROOT")
    os.environ["TMPDIR"] = str(tmp)
    os.environ["EVOH_TMP_ROOT"] = str(tmp)
    tempfile.tempdir = str(tmp)
    try:
        yield
    finally:
        tempfile.tempdir = saved_dir
        if saved_env is None:
            os.environ.pop("TMPDIR", None)
        else:
            os.environ["TMPDIR"] = saved_env
        if saved_root is None:
            os.environ.pop("EVOH_TMP_ROOT", None)
        else:
            os.environ["EVOH_TMP_ROOT"] = saved_root


@_configured
def _cmd_stream(args: argparse.Namespace, cfg: ResolvedConfig) -> int:
    from .block_stream import (
        BlockFrozenStreamRunner,
        StreamCorruptionError,
        StreamDefinitionError,
        StreamLockedError,
        inspect_published_state,
        load_initial_fitness_version,
    )
    from .infra_identity import infra_epoch, infra_identity
    from .paths import resolve_run_paths
    from .tasks import toolchain_from_config
    from .visibility_control import VisibilitySettings

    if getattr(args, "detach", False) and not args.dry_run:
        # Decision K: run detached under a supervisor (restart policy, heartbeat, markers); see `core/runs.py`.
        from .runs import detach_stream

        return detach_stream(args, cfg, args._stream_parser)
    if not args.out_dir:
        raise SystemExit("--out-dir is required (with --detach it defaults to <[paths] runs_root>/<--name>)")
    try:
        visibility_settings = VisibilitySettings.from_mapping(cfg.section("visibility"))
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    paths = cfg.section("paths")
    from_state_path = Path(args.from_state) if args.from_state else None
    from_state_preview = None
    if from_state_path is not None:
        try:
            from_state_preview = inspect_published_state(from_state_path)
        except StreamDefinitionError as exc:
            print(json.dumps({"status": "refused", "error": str(exc)}, indent=2))
            return 2
    roots = _require(_paths_or(args.tasks_dir, cfg, "task_roots"), "task roots", "--tasks-dir", "task_roots")
    manifests = _require(_paths_or(args.manifest, cfg, "manifests"), "split manifests", "--manifest", "manifests")
    manifests += [Path(a) for a in args.addendum or ()]
    given_order = getattr(args, "task_order", "time") == "given"
    # With the given order, --limit takes the first N tasks of that order, so it applies after the reordering.
    supply = discover_stream_tasks(roots, manifests, only=args.task or None, limit=None if given_order else args.limit, config=cfg)
    tasks = supply.tasks
    if given_order:
        # Operator-declared order (counterbalanced replicate streams): the order of the --task arguments. Blocks are
        # formed from it once, and stream.json keeps the membership, so a resume or append is checked against it.
        if not args.task:
            raise SystemExit("--task-order given needs the task ids as --task arguments, in the order wanted")
        position = {tid: i for i, tid in reversed(list(enumerate(args.task)))}
        tasks = sorted(tasks, key=lambda t: position[t.task_id])[: args.limit or None]
        supply.tasks = tasks
    # A stream of command tasks in other languages runs without a JDK or Maven; every other task kind needs them.
    java_required = any(t.task_type != "command" or getattr(supply.profiles.get(t.task_id), "language", "") == "java"
                        for t in tasks)
    try:
        toolchain = toolchain_from_config(cfg)
    except RuntimeError as exc:
        if java_required:
            raise SystemExit(f"toolchain: {exc}") from None
        toolchain = None
    parts = stream_identity_parts(args, cfg, toolchain=toolchain)
    st = parts.settings
    if args.forced_k is not None:
        # A pinned width belongs to the task (block definition), so a later append can pin another one.
        tasks = [replace(t, payload={**dict(t.payload), "forced_k": args.forced_k}) for t in tasks]
    out_dir = Path(args.out_dir)
    infra = infra_identity(roles=parts.effective_roles, toolchain=toolchain, java_required=java_required)
    epoch = infra_epoch(infra)
    run_paths = resolve_run_paths(cfg)
    registry_roots = [Path(r) for r in paths.get("registry_roots") or ()]
    alloc = dict(cfg.allocation)
    stock_cost = {"source": "registry" if registry_roots else "declared", "registry_roots": [str(r) for r in registry_roots],
                  "declared_usd": float(alloc.get("stock_cost_usd", 0.04))}
    initial_fitness = args.fitness_version or paths.get("initial_fitness_version") or None
    block_size = st["block_size"]
    plan = {
        "arm": args.arm,
        "start_mode": args.start,
        "out_dir": str(out_dir.resolve()),
        "block_size": block_size,
        "max_k": st["k"],
        "forced_k": args.forced_k,
        "base_runs": st["base_runs"],
        "refine_rounds": st["refine_rounds"],
        "parallel": st["parallel"],
        "cap_usd": st["cap_usd"],
        "mode": parts.identity_extra["mode"],
        "mechanisms": parts.mechanisms,
        "settings": st,
        "settings_origin": parts.origin,
        "settings_digest": parts.identity_extra["settings_digest"],
        "config_sources": list(cfg.sources),
        "run_paths": run_paths.to_dict(),
        "stock_cost": stock_cost,
        "initial_fitness_version": str(Path(initial_fitness).resolve()) if initial_fitness else "empty (fit-v2:init)",
        "qualification": {"seed_programs": bool(args.seed_programs), "force_ablations": bool(args.force_ablations),
                          "ablations": parts.ablations_enabled, "improver_active_cap": st["improver_cap"],
                          "max_ablation_components": st["max_ablation_components"],
                          "improver_seed": args.seed_improver and str(Path(args.seed_improver).resolve())},
        "from_state": from_state_preview,
        "infra_epoch": epoch,
        "infra_identity": infra,
        "supply": supply.to_dict(),
        "tasks": [{"task_id": t.task_id, "group_id": t.group_id, "time": t.task_time, "kind": t.task_type} for t in tasks],
        # A new stream's blocks (warm-up first); a resume keeps the blocks stream.json defines.
        "blocks": _planned_blocks([t.task_id for t in tasks], block_size, st),
    }
    if args.dry_run:
        print(json.dumps({"status": "planned", **plan}, indent=2, sort_keys=True, default=str))
        return 0
    missing = supply.unavailable(args.task or ())
    if missing:
        raise SystemExit("requested tasks are not runnable DEV tasks: "
                         + "; ".join(f"{tid}: {why}" for tid, why in sorted(missing.items())))
    if not tasks and args.close_partial is None:
        raise SystemExit("no DEV tasks to run; skipped: " + json.dumps(supply.to_dict()["skipped_by_reason"]))
    repos = sorted({supply.repositories.get(t.task_id, "") for t in tasks})
    # The stream's profile names its executor-bank and improver scopes (java-maven: evoh/exec/java, as before).
    try:
        profile_kw = stream_profile_kwargs(Path(args.out_dir), supply, tasks, from_state=from_state_path)
    except ValueError as exc:
        # Refuse incomplete historical scope metadata before opening/recovering a ledger.
        print(json.dumps({"status": "refused", "error": str(exc)}, indent=2))
        return 2
    try:
        fitness0 = load_initial_fitness_version(initial_fitness)
    except FileNotFoundError as exc:
        raise SystemExit(str(exc)) from None
    metadata = {"config_sources": list(cfg.sources), "settings_origin": parts.origin, "run_paths": run_paths.to_dict(),
                "operational": {k: st[k] for k in sorted(OPERATIONAL_STREAM_KEYS)},
                "supply": {"roots": supply.roots, "manifests": supply.manifests}}
    stream_kw = dict(
        out_dir=out_dir, arm_name=f"evoh-b:{args.arm}", start_mode=args.start, mechanisms=parts.mechanisms,
        block_size=block_size, parallel=st["parallel"], spend_cap_usd=st["cap_usd"], infra_epoch=epoch,
        manifest_paths=manifests, task_roots=roots, initial_fitness_version=fitness0,
        b3_mode=st["b3_mode"], b3_epsilon=float(alloc.get("exploration_epsilon", 0.15)),
        b3_lambda_cost=float(alloc.get("lambda_cost", 0.05)), b3_default_k=int(alloc.get("default_agg_k", 1)),
        visibility_lambda_cost=float(alloc.get("visibility_lambda_cost", 0.05)),
        repository=repos[0] if len(repos) == 1 and repos[0] else None, identity=parts.identity_extra,
        legacy_identity=parts.legacy_identity, metadata=metadata,
        improver_active_cap=st["improver_cap"], from_state=from_state_path,
        visibility_settings=visibility_settings, warmup_blocks=st["warmup_blocks"], warmup_block_size=st["warmup_block_size"],
        archive_settings=cfg.section("archive"),
        task_order=getattr(args, "task_order", "time"),
        min_free_disk_gb=min_free_disk_gb(cfg),
    )
    stream_kw.update(profile_kw)
    from .gateway import ProviderAuthError
    from .runs import EXIT_PROVIDER_AUTH, stream_process

    # The stream's single owner: the writer lock is taken BEFORE the ledger journal is opened (and so
    # before any ledger recovery) and held for the whole mutating lifecycle. SIGTERM/SIGHUP stop it cleanly and the
    # lock owner writes `heartbeat.json` (decision K).
    with _tmp_on_disk(run_paths.tmp_root), stream_process(out_dir, cap_usd=st["cap_usd"]) as proc:
        try:
            stream = BlockFrozenStreamRunner(**stream_kw, stop_event=proc.stop)
            stream.metadata["workspace_root"] = str(stream.workspace_root)
            with stream.writer():
                if proc.heartbeat is not None:
                    proc.heartbeat.start()
                if args.close_partial is not None:
                    print(json.dumps(stream.close_partial(args.close_partial), indent=2, sort_keys=True, default=str))
                    return 0
                return _run_owned_stream(args, stream, tasks, cfg=cfg, parts=parts, epoch=epoch, plan=plan, out_dir=out_dir,
                                         toolchain=toolchain, supply=supply, manifests=manifests, registry_roots=registry_roots,
                                         proc=proc)
        except (StreamLockedError, StreamDefinitionError, StreamCorruptionError) as exc:
            print(json.dumps({"status": "refused", "error": str(exc)}, indent=2))
            return 2
        except ProviderAuthError as exc:
            print(json.dumps({"status": "provider_auth", "error": str(exc)}, indent=2))
            return EXIT_PROVIDER_AUTH
        except Exception as exc:
            if proc.signum is None:
                raise
            # Interrupted: whatever failed after the stop request (e.g. a commit whose gateway was stopped) left the
            # block uncommitted (P20); the resume completes it.
            print(json.dumps({"status": "interrupted", "signal": proc.signum, "error": f"{type(exc).__name__}: {exc}"[:500]}, indent=2))
            return 128 + proc.signum


def _planned_blocks(task_ids: Sequence[str], block_size: int, st: Mapping[str, Any]) -> list[list[str]]:
    from .block_stream import block_sizes

    out, i = [], 0
    for size in block_sizes(len(task_ids), block_size, int(st.get("warmup_blocks") or 0),
                            int(st.get("warmup_block_size") or 0) or int(st["parallel"])):
        out.append(list(task_ids[i : i + size]))
        i += size
    return out


def _run_owned_stream(args: argparse.Namespace, stream: Any, tasks: list[Any], *, cfg: ResolvedConfig,
                      parts: StreamIdentityParts, epoch: str, plan: dict[str, Any], out_dir: Path, toolchain: Any,
                      supply: TaskSupply, manifests: Sequence[Path], registry_roots: Sequence[Path], proc: Any = None) -> int:
    from .block_stream import BlockFrozenStreamRunner, StreamCorruptionError, StreamDefinitionError
    from .evo_runner import EvoRunnerConfig, EvoRunnerDeps, EvoTaskRunner
    from .ledger import BudgetLedger, LedgerLockedError, ObservableUnits
    from .pilot import SpendGuard
    from .runs import exit_code_for_report

    st, roles, mechanisms = parts.settings, parts.roles, parts.mechanisms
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
    guard = SpendGuard(ledger, cap_usd=st["cap_usd"], margin_usd=st["margin_usd"])
    stream.before_model_call = guard  # block-end model calls consult the same guard
    if proc is not None:
        proc.spend_fn = guard.spent  # spend against the cap in the heartbeat
    live = not args.mock
    mock = None
    if args.mock:
        from .mock_provider import MockProvider

        mock = MockProvider(_ZeroSpendResponder()).start()
    try:
        providers = mock.provider_config() if mock else None
        if live:
            stream.commit_roles_factory = _commit_roles_factory(out_dir, roles, providers, ledger, guard)
            stream.rescreen_splitter_factory = _rescreen_splitter_factory(roles, ledger, guard)
        from .p_studies import _dry_distill

        runner = EvoTaskRunner(
            EvoRunnerConfig(
                arm=args.arm, roles=roles, executor_variant=(st["executor_variant"] or None) if live else None,
                base_runs=st["base_runs"], max_k=st["k"], max_refine_rounds=st["refine_rounds"],
                reexec_replicates=st["reexec_replicates"], outcome_delta=st["outcome_delta"],
                step_cap=st["step_cap"], rollout_timeout_s=st["rollout_timeout_s"],
                plugin_mode="record", seed_copilot=live, custom_providers=providers,
                stream_seed=st["seed"], mechanisms=mechanisms, start_mode=args.start, start_tree=st["start_tree"],
                editor_shell=not args.no_editor_shell,
                ablations=bool(mechanisms.get("ablations", True)) and not args.no_ablations,
                purchases=parts.purchases,
                force_ablations=args.force_ablations, seed_programs=args.seed_programs,
                max_ablation_components=st["max_ablation_components"],
                faithful_k=st["faithful_k"], faithful_schedule=st["faithful_schedule"], infra_epoch=epoch,
                stock_cost_usd=float(cfg.allocation.get("stock_cost_usd", 0.04)),
                lesson_inclusion_p=float(cfg.allocation.get("lesson_inclusion_p", 0.5)),
                role_service=True, adaptive_b1=live, cit_live=live and mechanisms.get("fitness_v2", True),
            ),
            EvoRunnerDeps(
                ledger=ledger, workspace_root=stream.workspace_root, before_unit=_stoppable(guard, stream),
                cit_cache_dir=out_dir / "cit", lid_reference_runs=stream.lid_reference_runs,
                exec_distill_fn=None if live else _dry_distill,
                exec_distill_model=roles["reflector"] if live else None,
                splitter_model=roles["fact_splitter"] if live else None,
                stock_cost_fn=_stock_cost_fn(registry_roots, manifests),
                toolchain=toolchain,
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
    report["supply"] = supply.to_dict()
    report["ledger"] = ledger.summary()
    (out_dir / "stream_report.json").write_text(json.dumps(report, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")
    summary = {k: report[k] for k in ("arm_name", "blocks", "blocks_planned", "partial", "spent_usd", "errors",
                                      "p16_propensities_passed", "state_version", "final_state_digest")}
    summary["supply"] = {k: v for k, v in supply.to_dict().items()}
    summary.update(spend_capped=report.get("spend_capped"), interrupted=report.get("interrupted"), disk_low=report.get("disk_low"))
    rc = exit_code_for_report(report, signum=proc.signum if proc is not None else None)
    summary["exit_code"] = rc
    print(json.dumps(summary, indent=2, sort_keys=True, default=str))
    return rc


def _stoppable(guard: Any, stream: Any) -> Callable[[str, str], None]:
    """The spend guard, refusing every new unit once a stop was requested (SIGTERM/SIGHUP, decision K)."""
    from .block_stream import StreamInterrupted

    def check(kind: str, label: str) -> None:
        if getattr(stream, "stop_event", None) is not None and stream.stop_event.is_set():
            raise StreamInterrupted(f"stop requested: not starting {kind} {label}")
        guard(kind, label)

    for attr in ("spent", "cap_usd", "margin_usd", "ledger"):
        if hasattr(guard, attr):
            setattr(check, attr, getattr(guard, attr))
    return check


def _rescreen_splitter_factory(roles: Mapping[str, Any], ledger: Any, guard: Any) -> Callable[[str], Any]:
    """Commit-time fact splitter for decision L re-screens: the `fact_splitter` role as a costed role session, recorded
    in the stream's ledger and authorized by its spend guard (the block's decision journal replays its answers)."""
    def factory(repo: str) -> Any:
        from .archive import make_model_fact_splitter
        from .role_model import role_model_fn

        return make_model_fact_splitter(role_model_fn(roles["fact_splitter"], "fact_splitter", ledger=ledger,
                                                      task_id="commit:rescreen", before_call=guard), repo=repo)

    return factory


def _improver_seed_digest(path: str | None) -> str | None:
    if not path:
        return None
    from .block_stream import stable_digest

    return stable_digest(json.loads(Path(path).read_text(encoding="utf-8")))


def _commit_roles_factory(out_dir: Path, roles: Mapping[str, Any], providers: Mapping[str, Any] | None, ledger: Any,
                          guard: Any) -> Any:
    """Block-end roles (Sol consolidator, Luna deduplicator) behind a gateway opened per commit, on first use."""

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


# ── `evoh config` ────────────────────────────────────────────────────────────────────────────


@_configured
def _cmd_config_show(args: argparse.Namespace, cfg: ResolvedConfig) -> int:
    """Print every resolved setting and the files applied (lowest precedence first)."""
    from .config import dump_toml, resolved_settings
    from .paths import resolve_run_paths

    settings = resolved_settings(cfg)
    if args.format == "json":
        _print({"sources": list(cfg.sources), "settings": settings, "run_paths": resolve_run_paths(cfg).to_dict()})
        return 0
    header = "evoh resolved configuration\nsources (lowest precedence first):\n" + "\n".join(
        f"  {s}" for s in (cfg.sources or ("(built-in defaults only)",)))
    print(dump_toml(settings, header=header), end="")
    return 0


# Identity keys `config from-stream` cannot set through a config file, with the flag that reproduces them.
_IDENTITY_FLAGS = ("arm", "start_mode", "mode", "seed_programs", "force_ablations", "editor_shell", "purchases", "improver_seed",
                   "from_state")


def config_from_stream(stream_dir: Path) -> tuple[dict[str, Any], list[str], list[str]]:
    """A configuration that reproduces the recorded identity of the stream in `stream_dir`, the `evoh stream` flags
    the identity also needs, and notes. Works for v4 streams (every setting is recorded) and v3 streams (identity
    fields plus the built-in runtime, allocation and budget, verified against the recorded `config_digest`)."""
    from .block_stream import LEGACY_STREAM_SCHEMAS, STREAM_SCHEMA
    from .config import LEGACY_ALLOCATION_KEYS, legacy_config_digest, resolve_config

    sdir = Path(stream_dir)
    d = json.loads((sdir / "stream.json").read_text(encoding="utf-8"))
    ident = dict(d["identity"])
    schema = str(ident.get("schema"))
    report = json.loads((sdir / "stream_report.json").read_text(encoding="utf-8")) if (sdir / "stream_report.json").is_file() else {}
    notes: list[str] = []
    data: dict[str, Any] = {}
    live = ident.get("mode") != "mock"
    if live:
        roles = dict(ident.get("roles") or {})
        data["models"] = roles  # the executor as it ran; `[stream] executor_variant` re-applies the same variant
    else:
        notes.append("mock stream: model roles are the local mock model (`--mock`); [models] is not needed")
    if schema == STREAM_SCHEMA:
        s = dict(ident["settings"])
        stream = dict(s["stream"])
        meta_op = dict((d.get("metadata") or {}).get("operational") or {})
        stream.update({k: v for k, v in meta_op.items()})
        data["stream"] = stream
        data["allocation"] = dict(s["allocation"])
        data["runtime"] = dict(s["runtime"])
        data["budget"] = {"defaults": dict(s["budget"]["defaults"]), "stream": dict(s["budget"]["stream"])}
        data["mechanisms"] = dict(s["mechanisms"])
        data["visibility"] = dict(s["visibility"])
        data["archive"] = dict(s["archive"])
        tc = dict(s.get("toolchain") or {})
        data["toolchain"] = {k: v for k, v in (("java_home", tc.get("java_home")), ("mvn", tc.get("mvn")),
                                                ("m2_repo", tc.get("m2_repo"))) if v}
        sup = dict((d.get("metadata") or {}).get("supply") or {})
        if sup:
            data["paths"] = {"task_roots": list(sup.get("roots") or ()), "manifests": list(sup.get("manifests") or ())}
    elif schema in LEGACY_STREAM_SCHEMAS:
        base = resolve_config()
        alloc = {**{k: base.allocation[k] for k in LEGACY_ALLOCATION_KEYS}, "exploration_epsilon": ident.get("b3_epsilon", 0.15),
                 "stock_cost_usd": 0.04}
        probe = resolve_config(protocol_override={"allocation": alloc})
        if legacy_config_digest(probe) != ident.get("config_digest"):
            raise SystemExit(f"{sdir}: the v3 config_digest {ident.get('config_digest')} does not match the built-in runtime, "
                             "allocation and budget settings; the file cannot be reconstructed from the identity alone")
        stream = {
            "k": ident["max_k"], "base_runs": ident["base_runs"], "refine_rounds": ident["refine_rounds"],
            "block_size": ident["block_size"], "step_cap": ident["step_cap"], "rollout_timeout_s": ident["rollout_timeout"],
            "b3_mode": ident["b3_mode"], "seed": ident["seed"], "improver_cap": ident["improver_active_cap"],
            "max_ablation_components": ident["max_ablation_components"], "faithful_k": ident["faithful_k"],
            "faithful_schedule": ident["faithful_schedule"],
            "executor_variant": ident.get("executor_variant") or "",
            "outcome_delta": 0.10, "reexec_replicates": 2,  # fixed in the v3 code
        }
        plan = dict(report.get("plan") or {})
        if plan.get("cap_usd") is not None:
            stream["cap_usd"] = plan["cap_usd"]
        data["stream"] = stream
        data["allocation"] = alloc
        data["runtime"] = dict(probe.runtime)
        data["budget"] = {"defaults": dict(probe.budget_defaults), "stream": dict(probe.budget_stream)}
        data["mechanisms"] = dict(ident["mechanisms"])
        tc = dict((plan.get("infra_identity") or {}).get("toolchain") or {})
        if tc.get("maven_home") or tc.get("m2_repo"):
            data["toolchain"] = {k: v for k, v in (("mvn", str(Path(tc["maven_home"]) / "bin" / "mvn") if tc.get("maven_home") else ""),
                                                    ("m2_repo", tc.get("m2_repo") or "")) if v}
            notes.append("toolchain from the stream report's infrastructure identity; java_home was not recorded "
                         "(set it if the JDK is not JAVA_HOME or javac on PATH)")
        notes.append("v3 stream: task roots and manifests were not recorded; pass --tasks-dir and --manifest")
    else:
        raise SystemExit(f"{sdir}: unknown stream schema {schema!r}")
    flags = [f"--arm {str(ident.get('arm', 'evoh-b:main')).split(':', 1)[-1]}", f"--start {ident.get('start_mode', 'parent')}"]
    if not live:
        flags.append("--mock")
    if ident.get("seed_programs"):
        flags.append("--seed-programs")
    if ident.get("force_ablations"):
        flags.append("--force-ablations")
    if ident.get("editor_shell") is False:
        flags.append("--no-editor-shell")
    if ident.get("purchases") == []:
        flags.append("--no-purchases")
    if ident.get("improver_seed"):
        flags.append(f"--seed-improver <the seed file with digest {ident['improver_seed']}>")
    if ident.get("from_state"):
        flags.append(f"--from-state {ident['from_state'].get('source_state_dir')}")
    forced = sorted({t.get("forced_k") for b in d.get("blocks") or () for t in b.get("tasks") or () if t.get("forced_k") is not None})
    if len(forced) == 1:
        flags.append(f"--forced-k {forced[0]}")
    flags.append("--task <each task of stream.json> (or --append for new tasks)")
    notes.append("infra_epoch is recomputed from the code, OpenCode, the plugin, the roles and the toolchain: it matches "
                 "only on the same harness version and host")
    return data, flags, notes


def stream_identity_from_config(stream_dir: Path, config_file: Path, flags: Sequence[str] = ()) -> dict[str, Any]:
    """The identity `evoh stream --isolated-config --config <config_file> <flags>` would record for `stream_dir`'s
    tasks (the recorded repository; `infra_epoch` recomputed here; `from_state` not included)."""
    from .block_stream import LEGACY_STREAM_SCHEMAS, STREAM_SCHEMA, compose_stream_identity
    from .infra_identity import infra_epoch, infra_identity
    from .tasks import toolchain_from_config

    sdir = Path(stream_dir)
    recorded = json.loads((sdir / "stream.json").read_text(encoding="utf-8"))["identity"]
    parser = argparse.ArgumentParser(prog="evoh")
    sub = parser.add_subparsers(dest="cmd")
    add_evoh_b_commands(sub, live_checks=False)
    args = parser.parse_args(["stream", "--out-dir", str(sdir), "--isolated-config", "--config", str(config_file), *flags])
    cfg = load_config(Path(config_file), isolated=True)
    with activated_config(config_file, isolated=True):
        toolchain = toolchain_from_config(cfg)
        parts = stream_identity_parts(args, cfg, toolchain=toolchain)
        epoch = infra_epoch(infra_identity(roles=parts.effective_roles, toolchain=toolchain))
    legacy = recorded.get("schema") in LEGACY_STREAM_SCHEMAS
    alloc = dict(cfg.allocation)
    return compose_stream_identity(
        schema=str(recorded["schema"]) if legacy else STREAM_SCHEMA, arm=f"evoh-b:{args.arm}", start_mode=args.start,
        block_size=max(1, parts.settings["block_size"]), mechanisms=parts.mechanisms, infra_epoch=epoch,
        exec_scope=str(recorded.get("exec_scope")), improver_scope=str(recorded.get("improver_scope")),
        repository=recorded.get("repository"), b3_mode=parts.settings["b3_mode"],
        b3_epsilon=float(alloc.get("exploration_epsilon", 0.15)), extra=parts.legacy_identity if legacy else parts.identity_extra)


def _cmd_config_from_stream(args: argparse.Namespace) -> int:
    from .config import dump_toml

    sdir = Path(args.stream_dir)
    if not (sdir / "stream.json").is_file():
        raise SystemExit(f"{sdir} has no stream.json")
    data, flags, notes = config_from_stream(sdir)
    header = "\n".join([
        f"evoh configuration reproducing the recorded identity of the stream {sdir.resolve()}",
        "use it alone:  evoh stream --isolated-config --config <this file> --out-dir <the stream> " + " ".join(flags),
        *notes,
    ])
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(dump_toml(data, header=header), encoding="utf-8")
    recorded = json.loads((sdir / "stream.json").read_text(encoding="utf-8"))["identity"]
    check_flags = [f for f in flags if not f.startswith(("--task ", "--seed-improver", "--from-state", "--forced-k"))]
    got = stream_identity_from_config(sdir, out, [x for f in check_flags for x in f.split(" ")])
    # `infra_epoch` is not configuration (code, OpenCode, plugin and host); `from_state` and `improver_seed` come from
    # the flags listed above.
    skip = {"infra_epoch", "from_state", "improver_seed"}
    differ = sorted(k for k in set(recorded) | set(got) if k not in skip and recorded.get(k) != got.get(k))
    _print({"config": str(out), "flags": flags, "notes": notes, "identity_reproduced": not differ,
            "identity_fields_differing": differ,
            "infra_epoch": {"recorded": recorded.get("infra_epoch"), "this_host_and_code": got.get("infra_epoch"),
                            "matches": recorded.get("infra_epoch") == got.get("infra_epoch")}})
    return 0 if not differ else 1


# ── command registration ─────────────────────────────────────────────────────────────────────


def add_evoh_b_commands(sub: argparse._SubParsersAction, *, live_checks: bool = True) -> None:
    from .fitness import add_report_arguments

    if live_checks:
        from .lifecycle_report import add_lifecycle_report_command
        from .live_checks import add_live_check_commands

        add_live_check_commands(sub)
        add_lifecycle_report_command(sub)
        p_scrub = sub.add_parser("scrub-credentials", help="Scrub seeded credentials left in stopped gateway state under a "
                                                           "directory (after a crash); reports counts, never values")
        p_scrub.add_argument("--root", required=True, action="append", help="directory to scan (repeatable)")
        p_scrub.set_defaults(func=_cmd_scrub_credentials)

    def registry_flags(p: argparse.ArgumentParser) -> None:
        p.add_argument("--registry-root", action="append", default=None,
                       help="recorded-run root (repeatable; default [paths] registry_roots)")
        p.add_argument("--manifest", action="append", default=None, help="split manifest (repeatable; default [paths] manifests)")
        _add_config_flags(p)

    p_reg = sub.add_parser("registry", help="Build/inspect the deduplicated run registry (Tier A13)")
    p_reg.add_argument("--out", default=None, help="Optional JSONL path to write the registry")
    registry_flags(p_reg)
    p_reg.set_defaults(func=_cmd_registry)

    p_sb = sub.add_parser("scoreboard", help="Compute the development scoreboard on the deduplicated registry (§4)")
    p_sb.add_argument("--phase", default="current")
    p_sb.add_argument("--out", default=None)
    registry_flags(p_sb)
    p_sb.set_defaults(func=_cmd_scoreboard)

    p_arch = sub.add_parser("archive", help="Inspect or manage the stratified generic harness archive (Tier D)")
    p_arch.add_argument("action", choices=["list", "champions", "promote-daily", "restore", "rescreen"])
    p_arch.add_argument("--root", required=True, help="an archive directory, or a stream directory (uses its CURRENT version)")
    p_arch.add_argument("--tree-id", default=None)
    p_arch.add_argument("--dry-run", action="store_true", help="rescreen: list the entries that would be re-screened")
    p_arch.add_argument("--limit", type=int, default=None, help="rescreen: at most this many entries (oldest first)")
    p_arch.add_argument("--gate-evidence-id", default=None,
                        help="promote-daily: id of a gate evaluation computed by `evoh gate evaluate` (found under --data-root)")
    p_arch.add_argument("--gate-evaluation", default=None,
                        help="promote-daily: a gate record.json written by `evoh gate evaluate` (its receipt.json must sit beside it)")
    p_arch.add_argument("--data-root", default=None, help="promote-daily: the daily data root holding the gate receipt key")
    p_arch.add_argument("--operator-approved", action="store_true")
    p_arch.add_argument("--config-digest", default=None, help="promote-daily: the configuration digest the gate was run with")
    p_arch.add_argument("--genericity-review", default=None,
                        help="restore: id of the operator's review of an entry whose genericity screen is unverified")
    p_arch.add_argument("--evict-if-needed", action="store_true", help="restore: displace the weakest active entry if capped")
    p_arch.set_defaults(func=_cmd_archive)

    p_re = sub.add_parser("replay-eval", help="Offline DEV replay evaluation of Fitness v2 and Visibility Control v1")
    p_re.add_argument("--block-id", default="offline-eval")
    p_re.add_argument("--out", default=None)
    p_re.add_argument("--tasks-dir", action="append", default=None, help="task root for task times (repeatable; default [paths] task_roots)")
    p_re.add_argument("--probe-eval", action="append", default=None,
                      help="recorded probe_eval.json, later files win per task (repeatable; default [paths] probe_evals)")
    p_re.add_argument("--assignment-dir", action="append", default=None,
                      help="frozen assignment directory (manifest and addenda *.json) giving the visibility evaluation's "
                           "task band and source (repeatable; none: no task covariates)")
    registry_flags(p_re)
    p_re.set_defaults(func=_cmd_replay_eval)

    p_fit = sub.add_parser("fitness", help="Fitness v2 calibration and selection report over a recorded registry")
    fsub = p_fit.add_subparsers(dest="fitness_cmd", required=True)
    p_fr = fsub.add_parser("report", help="fit on the DEV registry and write the evaluation report")
    add_report_arguments(p_fr)
    p_fr.set_defaults(func=_cmd_fitness)

    p_cfg = sub.add_parser("config", help="Show the resolved configuration, or write one that reproduces a stream's identity")
    csub = p_cfg.add_subparsers(dest="config_cmd", required=True)
    p_show = csub.add_parser("show", help="print every resolved setting and the files applied")
    p_show.add_argument("--format", default="toml", choices=["toml", "json"])
    _add_config_flags(p_show)
    p_show.set_defaults(func=_cmd_config_show)
    p_fs = csub.add_parser("from-stream", help="write a config file that, with --isolated-config, reproduces a stream's "
                                               "recorded identity (resume or append to older streams)")
    p_fs.add_argument("stream_dir")
    p_fs.add_argument("--out", required=True)
    p_fs.set_defaults(func=_cmd_config_from_stream)

    p_task = sub.add_parser("task", help="Task supply: forced-DEV TaskSpec bundles, split manifests, user manifests")
    tsub = p_task.add_subparsers(dest="task_cmd", required=True)
    p_lfd = tsub.add_parser("list-forced-dev", help="list forced-DEV TaskSpec bundles under explicit roots")
    p_lfd.add_argument("--vek-root", action="append", default=None, help="VEK bundle root (repeatable)")
    p_lfd.add_argument("--frontier-root", action="append", default=None, help="capability-frontier root (repeatable)")
    _add_config_flags(p_lfd)
    p_lfd.set_defaults(func=_cmd_task_list_forced_dev)
    p_ms = tsub.add_parser("manifest-summary", help="task counts by split over the merged split manifests")
    p_ms.add_argument("--manifest", action="append", default=None, help="split manifest (repeatable; default [paths] manifests)")
    _add_config_flags(p_ms)
    p_ms.set_defaults(func=_cmd_task_manifest_summary)
    p_man = tsub.add_parser("manifest", help="user manifests: every task DEV, one group per task unless --group")
    msub = p_man.add_subparsers(dest="manifest_cmd", required=True)
    p_mi = msub.add_parser("init", help="create an empty user manifest")
    p_mi.add_argument("--out", required=True)
    p_mi.add_argument("--force", action="store_true", help="overwrite an existing file")
    p_mi.set_defaults(func=_cmd_task_manifest_init)
    p_ma = msub.add_parser("add", help="add task directories (their names are the task ids) as DEV")
    p_ma.add_argument("manifest_file")
    p_ma.add_argument("--dev", nargs="+", required=True, metavar="TASK_DIR")
    p_ma.add_argument("--group", default=None, help="put the tasks in this group (default: one group per task)")
    p_ma.set_defaults(func=_cmd_task_manifest_add)
    from .task_cli import add_task_commands

    add_task_commands(tsub)  # `evoh task new`, `evoh task validate` (command tasks, any language)

    p_st = sub.add_parser("stream", help="Run a block-frozen evoh-b stream on DEV tasks (§2.1, D-8); --dry-run plans only")
    p_st.add_argument("--out-dir", default=None, help="the stream directory (required unless --detach)")
    p_st.add_argument("--arm", default="main", choices=["main", "faithful", "stock"])
    p_st.add_argument("--start", default="parent", choices=["parent", "research-champion", "h0"])
    p_st.add_argument("--tasks-dir", action="append", default=None,
                      help="task root holding prepared task bundles (repeatable; default [paths] task_roots)")
    p_st.add_argument("--task", action="append", help="restrict to these task ids (repeatable)")
    p_st.add_argument("--task-order", default="time", choices=["time", "given"],
                      help="block order: task time (default) or the order of the --task arguments")
    p_st.add_argument("--limit", type=int, default=None)
    p_st.add_argument("--manifest", action="append", default=None,
                      help="split manifest: frozen manifest, forced-DEV addendum or user manifest (repeatable; default [paths] manifests)")
    p_st.add_argument("--addendum", action="append", help="forced-DEV manifest addendum (repeatable; same as --manifest)")
    p_st.add_argument("--k", type=int, default=None, choices=[1, 2], help="largest agg width B3 may choose ([stream] k)")
    p_st.add_argument("--forced-k", type=int, default=None, choices=[0, 1, 2], help="fix the width (qualification smoke)")
    p_st.add_argument("--base-runs", type=int, default=None, help="[stream] base_runs")
    p_st.add_argument("--refine-rounds", type=int, default=None, help="[stream] refine_rounds")
    p_st.add_argument("--block-size", type=int, default=None, help="[stream] block_size (0: 2 x parallel)")
    p_st.add_argument("--warmup-blocks", type=int, default=None,
                      help="[stream] warmup_blocks: the first blocks of a new stream are warm-up blocks (0: none)")
    p_st.add_argument("--warmup-block-size", type=int, default=None, help="[stream] warmup_block_size (0: parallel)")
    p_st.add_argument("--max-blocks", type=int, default=None)
    p_st.add_argument("--parallel", type=int, default=None, help="[stream] parallel")
    p_st.add_argument("--cap-usd", type=float, default=None, help="[stream] cap_usd")
    p_st.add_argument("--margin-usd", type=float, default=None, help="[stream] margin_usd")
    p_st.add_argument("--executor-variant", default=None, help="[stream] executor_variant ('' keeps the role's variant)")
    p_st.add_argument("--step-cap", type=int, default=None, help="[stream] step_cap")
    p_st.add_argument("--rollout-timeout", type=int, default=None, help="[stream] rollout_timeout_s")
    p_st.add_argument("--b3-mode", default=None, choices=["logged", "acting"], help="[stream] b3_mode")
    p_st.add_argument("--seed", type=int, default=None, help="[stream] seed")
    p_st.add_argument("--off", action="append", help="switch a mechanism off (ablation arm), e.g. --off b3_allocator")
    p_st.add_argument("--fitness-version", default=None,
                      help="initial Fitness v2 version JSON (default [paths] initial_fitness_version, else the empty version)")
    p_st.add_argument("--no-editor-shell", action="store_true")
    p_st.add_argument("--ablations", action="store_true",
                      help="(default on main arm) run fixed leave-one-out ablations (and add-one contrasts when redundant)")
    p_st.add_argument("--no-ablations", action="store_true",
                      help="disable the main arm's fixed component ablation step (equivalent to --off ablations)")
    p_st.add_argument("--no-purchases", action="store_true", help="B3 never buys extra replicates")
    p_st.add_argument("--force-ablations", action="store_true",
                      help="legacy alias: fixed ablations are now default on the main arm")
    p_st.add_argument("--seed-programs", action="store_true",
                      help="qualification: offer the qualification seed C11 program (policies/programs/locate_entry_points) "
                           "to executor runs whose tree has none")
    p_st.add_argument("--start-tree", default=None, choices=list(STREAM_START_TREES),
                      help="[stream] start_tree: the main arm's tree wherever it would start from H0 (h0: empty; h0p: H0 plus "
                           "the seed C11 programs as inheritable tree components)")
    p_st.add_argument("--improver-cap", type=int, default=None, help="active-lesson cap of the improver library ([stream] improver_cap)")
    p_st.add_argument("--seed-improver", default=None, metavar="FILE",
                      help="qualification: admit these improver lessons (staged-candidate format) through the stream's "
                           "consolidator as their own version before the first block")
    p_st.add_argument("--max-ablation-components", type=int, default=None,
                      help="maximum adopted components evaluated per task in leave-one-out ablations and add-one contrasts "
                           "([stream] max_ablation_components)")
    p_st.add_argument("--from-state", default=None, metavar="STATE_DIR",
                      help="continue from another stream's published state version (<stream>/state/vNNNN), recording lineage and epoch boundary")
    p_st.add_argument("--faithful-k", type=int, default=None, choices=[1, 2], help="width of the faithful arm ([stream] faithful_k)")
    p_st.add_argument("--faithful-schedule", default=None, choices=["agg", "seq"], help="[stream] faithful_schedule")
    p_st.add_argument("--append", action="store_true",
                      help="add the given tasks that are not yet in this stream as new blocks after the existing ones")
    p_st.add_argument("--close-partial", type=int, default=None, metavar="BLOCK",
                      help="operator action: commit block BLOCK with its staged tasks, recording the rest as skipped")
    _add_config_flags(p_st)
    p_st.add_argument("--mock", action="store_true", help="zero spend: a local mock model behind real OpenCode and Maven")
    p_st.add_argument("--dry-run", action="store_true", help="plan only: route tasks and print the blocks")
    p_st.add_argument("--detach", action="store_true",
                      help="run under a detached supervisor (own session; restarts after crashes; heartbeat, status.json, "
                           "COMPLETE/STOPPED markers in the run directory); see `evoh runs status|stop|list`")
    p_st.add_argument("--name", default=None,
                      help="--detach without --out-dir: the run directory <[paths] runs_root>/<NAME> (default <arm>-<UTC time>)")
    p_st.set_defaults(func=_cmd_stream, _stream_parser=p_st)

    from .runs import add_runs_commands

    add_runs_commands(sub)

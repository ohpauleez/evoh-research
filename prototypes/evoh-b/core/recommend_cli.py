"""Operator-only CLI adapters; gate replays and session validation are always queued behind B4 budgets."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


def _settings(repo: Path) -> dict[str, Any]:
    from .config import load_config

    return load_config(cwd=repo).section("recommendations")


def _service(args: argparse.Namespace) -> Any:
    from .daily import RepoData
    from .recommend import RepositoryRecommendations
    from .profiles import find_repo_root

    repo = find_repo_root(Path(args.repo))
    # Configured bounds and intervals, the same as the RPC adapter and scheduler jobs.
    return RepositoryRecommendations.configured(RepoData(repo, Path(args.data_root) if args.data_root else None),
                                                _settings(repo))


def _language(repo: Path) -> str | None:
    from .repo_memory import infer_language

    language = infer_language(repo)
    return None if language == "generic" else language


def _print(value: Any) -> int:
    print(json.dumps(value, sort_keys=True, indent=2))
    return 0


def _recommend(args: argparse.Namespace) -> int:
    service = _service(args)
    repo = Path(service.data.repo_root)
    action = args.recommend_action
    if action == "list":
        return _print({"recommendations": service.list(include_decided=args.include_decided)})
    if action == "refresh":
        roots = args.stream_root or _settings(repo).get("stream_roots") or []
        return _print(service.refresh(stream_roots=roots, language=_language(repo)))
    if action == "select":
        return _print(service.select(args.id, acknowledge_insufficient=args.acknowledge_insufficient,
                                     acknowledge_gate_model=args.acknowledge_gate_model))
    if action == "reject":
        return _print(service.reject(args.id, reason=args.reason))
    if action == "retract":
        return _print(service.retract(args.id, reason=args.reason))
    if action == "personal":
        return _print(service.promote_personal(args.lesson_id, language=_language(repo)))
    if action == "transfer":
        return _print(service.transfer(all_repositories=not args.repository_only))
    return _print(service.rollback())


def _evaluate(args: argparse.Namespace) -> int:
    from .config import load_config
    from .daily import RepoData
    from .recommend import RepositoryRecommendations, configured_dev_pool
    from .scheduler import Scheduler
    from .profiles import find_repo_root

    repo = find_repo_root(Path(args.repo))
    cfg = load_config(cwd=repo)
    settings = cfg.section("recommendations")
    service = RepositoryRecommendations.configured(RepoData(repo, Path(args.data_root) if args.data_root else None), settings)
    # Planned maximum replays and expected cost; a cap below the maximum warns but does not refuse.
    preview = service.preview(task_pool=configured_dev_pool(settings), cap_usd=args.cap_usd,
                              recommendation_id=args.recommendation_id)
    if args.preview_only:
        return _print({"preview": preview, "queued": None})
    payload: dict[str, Any] = {"repo": str(repo)}
    if args.data_root:
        payload["data_root"] = str(Path(args.data_root).resolve())
    if args.recommendation_id:
        payload["recommendation_id"] = args.recommendation_id
    root = Path(args.data_root).resolve() / "scheduler" if args.data_root else None
    job = Scheduler(root=root, settings=cfg.section("scheduler")).enqueue("recommend", payload, cap_usd=args.cap_usd)
    return _print({"queued": job, "preview": preview, "auto_promoted": False,
                   "note": "Evaluation only; an operator must separately select a recommendation. The gate continues "
                           "from its recorded evidence; without --recommendation-id the job also validates pending "
                           "session tasks."})


def _common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--repo", default=".")
    parser.add_argument("--data-root")


def add_recommend_commands(sub: argparse._SubParsersAction) -> None:
    parser = sub.add_parser("recommend", help="Review bounded daily recommendations (never stream promotion)")
    actions = parser.add_subparsers(dest="recommend_action", required=True)
    for name in ("list", "refresh", "select", "reject", "retract", "rollback", "personal", "transfer"):
        command = actions.add_parser(name, help={
            "personal": "Copy an active repository lesson into personal memory",
            "transfer": "Pair every gate-model estimate with its daily-model insight (agreement and slope)"}.get(name))
        _common(command)
        if name == "list":
            command.add_argument("--include-decided", action="store_true")
        if name == "refresh":
            command.add_argument("--stream-root", action="append", type=Path)
        if name in ("select", "reject", "retract"):
            command.add_argument("id")
        if name == "select":
            command.add_argument("--acknowledge-insufficient", action="store_true",
                                 help="select a harness whose final gate evidence is 'insufficient' (recorded)")
            command.add_argument("--acknowledge-gate-model", action="store_true",
                                 help="select on gate-model evidence when the gate model differs from the daily "
                                      "(insight) model (recorded)")
        if name in ("reject", "retract"):
            command.add_argument("--reason", default="")
        if name == "personal":
            command.add_argument("lesson_id", help="an active repository lesson id")
        if name == "transfer":
            command.add_argument("--repository-only", action="store_true",
                                 help="only this repository's pairs (default: every repository in the data root)")
        command.set_defaults(func=_recommend)


def add_gate_commands(sub: argparse._SubParsersAction) -> None:
    parser = sub.add_parser("gate", help="Computed daily harness gates, evaluated within scheduler budgets")
    actions = parser.add_subparsers(dest="gate_action", required=True)
    command = actions.add_parser("evaluate", help="Queue (or continue) the accumulated paired DEV gate, its daily-model "
                                                  "insight and pool qualification; shows the planned cost first")
    _common(command)
    command.add_argument("--recommendation-id")
    command.add_argument("--cap-usd", type=float, required=True)
    command.add_argument("--preview-only", action="store_true", help="show the planned replays and cost; queue nothing")
    command.set_defaults(func=_evaluate)

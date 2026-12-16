"""Operator RPC adapters for daily workflows; no endpoint here is a model tool.

Controlled runs refuse this entire surface. Model requests reach only dispatch.draft
through the session verb handler, never this adapter.
"""
from __future__ import annotations

from typing import Any, Mapping


def workflow(app: Any, params: Mapping[str, Any]) -> dict[str, Any]:
    if app.forced:
        raise PermissionError("daily workflows are unavailable in controlled streams")
    action = str(params.get("action") or "")
    args = params.get("args") or {}
    if not isinstance(args, Mapping):
        raise ValueError("workflow args must be an object")
    from .dispatch import (acknowledge_warnings, archive_dispatch, confirm_dispatch, discard_dispatch, dispatch_results,
                           edit_draft, list_drafts, requeue_dispatch, review_text, validate_dispatch)

    data = app.data
    if action == "dispatch.list":
        return {"drafts": list_drafts(data)}
    if action == "dispatch.show":
        row = next((r for r in list_drafts(data) if r["id"] == str(args.get("id") or "")), None)
        if row is None:
            raise ValueError("unknown draft id")
        return {"draft": row, "review": review_text(row)}
    if action == "dispatch.edit":
        return edit_draft(data, str(args.get("id") or ""), args.get("changes") or {})
    if action == "dispatch.validate":
        return validate_dispatch(data, str(args.get("id") or ""), operator_reviewed=True,
                                 expected_review_digest=args.get("review_digest"))
    if action == "dispatch.acknowledge":
        return acknowledge_warnings(data, str(args.get("id") or ""), operator_confirmed=True,
                                    expected_review_digest=args.get("review_digest"))
    if action == "dispatch.confirm":
        # The scheduler resolves budgets from user-level config; a resumed confirmation keeps its recorded mock flag.
        return confirm_dispatch(data, str(args.get("id") or ""), operator_confirmed=True,
                                mock=bool(args.get("mock", False)), expected_review_digest=args.get("review_digest"))
    if action == "dispatch.requeue":
        return requeue_dispatch(data, str(args.get("id") or ""), operator_confirmed=True,
                                expected_review_digest=args.get("review_digest"))
    if action == "dispatch.discard":
        return discard_dispatch(data, str(args.get("id") or ""))
    if action == "dispatch.archive":
        return archive_dispatch(data, str(args.get("id") or ""))
    if action == "runs.list":
        return {"runs": dispatch_results(data), "scheduler": _scheduler_status(app)}
    if action == "scheduler.status":
        return _scheduler_status(app)
    if action == "scheduler.cancel":
        from .scheduler import Scheduler
        return Scheduler(root=app.data.root.parent.parent / "scheduler").cancel(str(args.get("id") or ""))
    if action.startswith("recommend."):
        return _recommend(app, action.removeprefix("recommend."), args)
    if action == "harness.reload":
        return app.harness_reload({})
    raise ValueError(f"unknown daily workflow action {action!r}")


def _scheduler_settings(app: Any) -> dict[str, Any]:
    """User-level scheduler settings (a repository can only lower budgets; the scheduler applies that)."""
    from .config import scheduler_settings
    return scheduler_settings()


def _scheduler_status(app: Any) -> dict[str, Any]:
    from .scheduler import Scheduler, SchedulerError
    try:
        return Scheduler(root=app.data.root.parent.parent / "scheduler").status()
    except (SchedulerError, ValueError, OSError) as exc:
        # A corrupt queue or config is reported, never a failed session status.
        return {"status": "unavailable", "error": type(exc).__name__}


def _recommend(app: Any, action: str, args: Mapping[str, Any]) -> dict[str, Any]:
    # Kept at one adapter boundary so the recommendation store remains independent of streams.
    from .recommend import RepositoryRecommendations
    from .config import load_config
    settings = load_config(cwd=app.directory).section("recommendations")
    # The same configured bounds as `evoh recommend` and the scheduler handler.
    rec = RepositoryRecommendations.configured(app.data, settings)
    if action == "list":
        return {"recommendations": rec.list(include_decided=bool(args.get("include_decided", False)))}
    if action == "refresh":
        from .repo_memory import infer_language
        language = infer_language(app.directory, profile_language=app.lang_profile.language)
        return rec.refresh(stream_roots=settings.get("stream_roots") or [], language=None if language == "generic" else language)
    if action == "evaluate":
        from .recommend import configured_dev_pool
        from .scheduler import Scheduler
        cap = args.get("cap_usd")
        if isinstance(cap, bool) or not isinstance(cap, (int, float)):
            raise ValueError("a reviewed evaluation cap_usd is required")
        # An empty id evaluates every eligible recommendation, as `evoh gate evaluate` without an id does.
        rec_id = str(args.get("id") or "")
        preview = rec.preview(task_pool=configured_dev_pool(settings), cap_usd=float(cap), recommendation_id=rec_id or None)
        job = Scheduler(root=app.data.root.parent.parent / "scheduler").enqueue(
            "recommend", {"repo": str(app.directory), "data_root": str(app.data.root.parent.parent),
                          **({"recommendation_id": rec_id} if rec_id else {})}, cap_usd=cap)
        return {"queued": job, "preview": preview, "auto_promoted": False, "scope": rec_id or "all eligible recommendations"}
    if action == "preview":
        from .recommend import configured_dev_pool
        cap = args.get("cap_usd")
        return rec.preview(task_pool=configured_dev_pool(settings),
                           cap_usd=float(cap) if isinstance(cap, (int, float)) and not isinstance(cap, bool) else None,
                           recommendation_id=str(args.get("id") or "") or None)
    if action == "transfer":
        return rec.transfer(all_repositories=args.get("repository_only") is not True)
    if action == "select":
        result = rec.select(str(args.get("id") or ""), acknowledge_insufficient=args.get("acknowledge_insufficient") is True,
                            acknowledge_gate_model=args.get("acknowledge_gate_model") is True)
        app.harness_reload({})
        return result
    if action == "reject":
        return rec.reject(str(args.get("id") or ""))
    if action == "retract":
        return rec.retract(str(args.get("id") or ""))
    if action == "rollback":
        result = rec.rollback()
        app.harness_reload({})
        return result
    raise ValueError("unknown recommendation action")

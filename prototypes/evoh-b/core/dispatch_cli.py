"""Command-driven operator review for daily dispatch workflows.

Authority-granting actions (`validate`, `acknowledge`, `confirm`, `requeue`, `prune`) need an interactive
terminal and show the review (checks, acceptance, environment and budget before the brief) first. `--yes`
skips the typed answer only together with `--review-digest` from the review shown; it still needs a terminal.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any


def _require_terminal(action: str) -> None:
    if not sys.stdin.isatty():
        raise SystemExit(f"evoh dispatch {action} needs an interactive terminal (operator confirmation)")


def _confirmed(args: argparse.Namespace, reviewed: dict[str, Any], question: str) -> str | None:
    """The review digest the operator approved, or None when declined."""
    from .dispatch import review_text

    _require_terminal(args.dispatch_action)
    if args.yes:
        if not args.review_digest:
            raise SystemExit("--yes requires --review-digest from the complete draft you reviewed")
        return args.review_digest
    print(review_text(reviewed))
    if input(f"\n{question} Type yes: ").strip() != "yes":
        return None
    return reviewed.get("review_digest")


def _command(args: argparse.Namespace) -> int:
    from .daily import RepoData
    from .dispatch import (acknowledge_warnings, archive_dispatch, confirm_dispatch, discard_dispatch,
                           dispatch_results, edit_draft, list_drafts, prune_dispatch, requeue_dispatch,
                           review_text, validate_dispatch)
    from .profiles import find_repo_root

    data = RepoData(find_repo_root(Path(args.repo)), Path(args.data_root) if args.data_root else None)
    action = args.dispatch_action
    if action == "list":
        result: Any = list_drafts(data)
    elif action == "show":
        row = next((r for r in list_drafts(data) if r["id"] == args.id), None)
        if row is None:
            raise SystemExit("unknown draft id")
        print(review_text(row))
        return 0
    elif action == "runs":
        result = dispatch_results(data)
    elif action == "edit":
        result = edit_draft(data, args.id, json.loads(args.changes))
    elif action == "discard":
        result = discard_dispatch(data, args.id)
    elif action == "archive":
        result = archive_dispatch(data, args.id)
    elif action == "prune":
        _require_terminal(action)
        days = float(args.older_than_days)
        if input(f"Delete archived and discarded drafts older than {days:g} days, with their run output? Type yes: ").strip() != "yes":
            return 1
        result = prune_dispatch(data, older_than_s=days * 86400)
    else:
        reviewed = next((row for row in list_drafts(data) if row["id"] == args.id), None)
        if reviewed is None:
            raise SystemExit("unknown draft id")
        question = {"validate": "Run the displayed task checks (no provider call)?",
                    "acknowledge": "Accept the listed snapshot content warnings?",
                    "confirm": "Run the displayed task commands and queue provider work within this budget?",
                    "requeue": "Run this dispatch again (a new job and charge within this budget)?"}[action]
        expected = _confirmed(args, reviewed, question)
        if expected is None:
            return 1
        if action == "validate":
            result = validate_dispatch(data, args.id, operator_reviewed=True, expected_review_digest=expected)
        elif action == "acknowledge":
            result = acknowledge_warnings(data, args.id, operator_confirmed=True, expected_review_digest=expected)
        elif action == "requeue":
            result = requeue_dispatch(data, args.id, operator_confirmed=True, expected_review_digest=expected)
        else:
            # The scheduler resolves its budgets from user-level config, never from this repository.
            result = confirm_dispatch(data, args.id, operator_confirmed=True, mock=args.mock,
                                      expected_review_digest=expected)
    print(json.dumps(result, indent=2, default=str))
    return 0


def add_dispatch_commands(sub: argparse._SubParsersAction) -> None:
    parser = sub.add_parser("dispatch", help="Operator review: validate and confirm model-drafted daily tasks")
    actions = parser.add_subparsers(dest="dispatch_action", required=True)
    for action in ("list", "show", "edit", "validate", "acknowledge", "confirm", "discard", "runs", "requeue",
                   "archive", "prune"):
        p = actions.add_parser(action)
        p.add_argument("--repo", default=".")
        p.add_argument("--data-root")
        if action in ("show", "edit", "validate", "acknowledge", "confirm", "discard", "requeue", "archive"):
            p.add_argument("id")
        if action == "edit":
            p.add_argument("--changes", required=True, help="JSON object with changed draft fields")
        if action in ("confirm", "validate", "acknowledge", "requeue"):
            p.add_argument("--yes", action="store_true", help="Skip the typed answer (still needs a terminal)")
            p.add_argument("--review-digest", help="Digest of the complete reviewed draft; mandatory with --yes")
        if action == "confirm":
            p.add_argument("--mock", action="store_true", help="Use the mock provider (zero spend)")
        if action == "prune":
            p.add_argument("--older-than-days", type=float, default=30.0)
        p.set_defaults(func=_command)

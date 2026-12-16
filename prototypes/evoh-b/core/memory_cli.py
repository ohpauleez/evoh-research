"""`evoh daily memory status|reconcile|rollback`: repository-memory identity (improve-daily-fixes P6).

``status`` is read-only. ``reconcile`` without an action lists identity conflicts, the
keys this checkout could use and the lessons in migration-conflict snapshots; with an
action it changes routing (``--use``), merges lessons with their provenance (``--merge``)
or closes receipts (``--dismiss``). ``rollback`` routes this checkout back to its
untouched path-keyed store (``--resume`` undoes it). Every write action asks for a typed
confirmation on an interactive terminal; the functions below are the tested API.
"""
from __future__ import annotations

import argparse
from dataclasses import replace
import json
import os
from pathlib import Path
import sys
import time
from typing import Any, Mapping, Sequence

from . import repo_memory as R


def _data(repo: Path, data_root: Path | None, *, migrate: bool = False) -> Any:
    from .daily import RepoData
    from .profiles import load_repo_config

    return RepoData(load_repo_config(Path(repo)).repo_root, data_root, migrate=migrate)


def _store_lessons(memory_root: Path) -> list[Any]:
    from .memory_backend import ExplicitStoreBackend

    if not (memory_root / "store" / "index.json").is_file() or memory_root.is_symlink():
        return []
    return ExplicitStoreBackend(memory_root, readonly=True).store.list_lessons(active_only=True)


def _has_data(root: Path, key: str) -> bool:
    directory = root / "repos" / key
    if not directory.is_dir():
        return False
    if _store_lessons(directory / "memory") or (directory / "splits.jsonl").is_file():
        return True
    return any(p.is_file() for name in ("captures", "sessions") for p in (directory / name).rglob("*"))


def _remote_display(obs: Any) -> str | None:
    if obs.kind == "remote":
        return obs.basis[len("remote:"):] if obs.basis.startswith("remote:") else "(helper transport)"
    if obs.kind == "local":
        return "(local path that is not a git repository)"
    return None


def _receipt_view(row: Mapping[str, Any]) -> dict[str, Any]:
    return {k: row.get(k) for k in ("id", "kind", "status", "chosen_key", "previous_key", "other_key", "created_at",
                                    "resolution", "message") if row.get(k) is not None}


def _conflict_snapshots(data: Any) -> list[dict[str, Any]]:
    root = Path(data.data_root)
    merged = R._merged_tokens(root, data.key)
    out = []
    for token, row in R._all_receipts(root):
        if row.get("target_key") != data.key or row.get("kind") != "conflict" or not isinstance(row.get("copy_rel"), str):
            continue
        path = root / row["copy_rel"]
        lessons = _store_lessons(path / "memory")
        out.append({"id": token, "source_key": row["source_key"], "path": str(path), "merged": token in merged,
                    "lessons": [{"id": l.envelope.id, "cue": l.cue, "daily_status": l.applicability_dict().get("daily_status"),
                                 "scope": l.envelope.scope} for l in lessons]})
    return out


def _candidates(data: Any, receipts: Sequence[Mapping[str, Any]]) -> list[str]:
    keys = {data.key}
    for row in (*receipts, *data.identity_notices):
        if row.get("status", "open") != "open":
            continue
        keys.update(row.get(k) for k in ("chosen_key", "previous_key", "other_key") if row.get(k))
    return sorted(k for k in keys if R._KEY.fullmatch(str(k)))


def memory_status(repo: Path, data_root: Path | None = None) -> dict[str, Any]:
    """Identity, routing, receipts and conflicts of this checkout. Writes nothing."""
    data = _data(repo, data_root)
    root = Path(data.data_root)
    obs = R._observe(data.repo_root)
    table, _table_notices = R._read_table(root)
    receipts = R.identity_receipts(root, checkout=obs.checkout_digest)
    history = R._History(obs, table)
    roots = history.roots(data.key)
    return {
        "repo": str(data.repo_root),
        "key": data.key,
        "data_dir": str(data.root),
        "identity": {"basis": obs.kind, "remote_name": obs.remote_name, "remote": _remote_display(obs),
                     "shallow": obs.shallow, "registered": R._registration(table, obs) is not None,
                     "history_check": "unrecorded" if not roots else ("ok" if history(data.key) else "mismatch")},
        "rolled_back": bool(data.rolled_back),
        "notices": [dict(n) for n in data.identity_notices],
        "receipts": [_receipt_view(r) for r in receipts],
        "open_receipts": sum(1 for r in receipts if r.get("status") == "open"),
        "read_sources": [{"root": str(s.root), "scopes": list(s.scopes), "conflict": s.conflict} for s in data.memory_sources],
        "migrations": [{"id": token, "source_key": row["source_key"], "kind": row.get("kind")}
                       for token, row in R._all_receipts(root) if row.get("target_key") == data.key],
        "conflict_snapshots": [{k: v for k, v in c.items() if k != "lessons"} | {"lesson_count": len(c["lessons"])}
                               for c in _conflict_snapshots(data)],
        "candidate_keys": [{"key": k, "current": k == data.key, "lessons": len(_store_lessons(root / "repos" / k / "memory")),
                            "has_data": _has_data(root, k)} for k in _candidates(data, receipts)],
    }


def identity_summary(repo: Path, data_root: Path | None = None) -> dict[str, Any]:
    """The part of ``memory status`` that ``evoh daily status`` shows."""
    try:
        status = memory_status(repo, data_root)
    except Exception as exc:  # status must report, not fail
        return {"error": f"{type(exc).__name__}: {str(exc)[:200]}"}
    live = [{"kind": n["kind"], "message": n["message"]} for n in status["notices"]]
    seen = {n.get("id") for n in status["notices"] if n.get("id")}
    receipted = [{"kind": r["kind"], "message": r.get("message", ""), "receipt": r["id"]} for r in status["receipts"]
                 if r.get("status") == "open" and r["id"] not in seen]
    return {"key": status["key"], "basis": status["identity"]["basis"], "rolled_back": status["rolled_back"],
            "open_receipts": status["open_receipts"], "unmerged_conflict_snapshots":
                sum(1 for c in status["conflict_snapshots"] if not c["merged"]),
            "notices": live + receipted}


def _merge_store(data: Any, source_memory: Path, label: str, source_kind: str, source: str) -> dict[str, Any]:
    """Copy lessons into this repository's store as new revisions that keep their provenance."""
    from .records import EvidenceChannels, RecordStatus
    from .store import tokenize

    lessons = [l for l in _store_lessons(source_memory)
               if l.envelope.scope.startswith("daily/") and l.envelope.scope != R.PERSONAL_SCOPE
               and l.envelope.status == RecordStatus.ADMITTED]
    backend = data.backend
    store = backend.store
    existing = {(" ".join(tokenize(l.cue)), l.procedure) for l in store.list_lessons(scope=data.scope)}
    tag = R._hash(label)[:12]
    merged, duplicates, already = [], [], []
    now = time.time()
    for i, lesson in enumerate(sorted(lessons, key=lambda l: (l.envelope.record_time, l.envelope.id))):
        env = lesson.envelope
        new_id = "reconciled:" + R._hash(label + "\0" + env.id)[:24]
        if store.get_lesson(new_id) is not None:
            already.append(new_id)
            continue
        if (" ".join(tokenize(lesson.cue)), lesson.procedure) in existing:
            duplicates.append(env.id)
            continue
        pointers = []
        for pointer in env.sources:
            pid = f"reconciled:{tag}:{pointer.pointer_id}"
            if not store.has_pointer(pid):
                store.register_pointer(pid, kind=pointer.kind, evidence_class=pointer.evidence_class,
                                       metadata={"source_pointer_id": pointer.pointer_id, "reconciled_from": label})
            pointers.append(replace(pointer, pointer_id=pid))
        meta = lesson.applicability_dict()
        if "repository_key" in meta:
            meta["source_repository_key"] = meta.pop("repository_key")
        meta.update(repository_key=data.key, reconciled_from=label, source_lesson_id=env.id, source_scope=env.scope,
                    source_record_time=repr(env.record_time))
        revision = replace(lesson, envelope=replace(env, id=new_id, scope=data.scope, record_time=now + i * 1e-6,
                                                    sources=tuple(pointers), supersedes=None, channels=EvidenceChannels(),
                                                    derived_under=(*env.derived_under, label)),
                           applicability=tuple(sorted(meta.items())))
        store.admit_lesson(revision, allow_duplicate_cue=True)
        merged.append(new_id)
    receipt = Path(data.data_root) / "daily" / R.RECONCILE_DIR / f"{R._hash(data.key + chr(0) + source_kind + chr(0) + source)}.json"
    previous = R._read_json(receipt)
    ids = sorted(set(merged) | set(previous.get("merged_ids", []) if isinstance(previous, dict) else ()))
    R._write_json(receipt, {"schema": "evoh.reconcile_merge/v1", "target_key": data.key, "source_kind": source_kind,
                            "source": source, "merged_ids": ids, "at": now})
    return {"source": label, "merged": merged, "duplicates": duplicates, "already_merged": already}


def reconcile(repo: Path, data_root: Path | None = None, *, use: str | None = None, merge: Sequence[str] = (),
              dismiss: Sequence[str] = ()) -> dict[str, Any]:
    """List (no action), or resolve identity conflicts and reach conflict-snapshot lessons."""
    data = _data(repo, data_root)
    root = Path(data.data_root)
    obs = R._observe(data.repo_root)
    receipts = R.identity_receipts(root, checkout=obs.checkout_digest)
    if not (use or merge or dismiss):
        report = memory_status(repo, data_root)
        report["conflict_snapshots"] = _conflict_snapshots(data)
        report["suggestions"] = [
            *(f"evoh daily memory reconcile --use {c['key']}" for c in report["candidate_keys"] if not c["current"]),
            *(f"evoh daily memory reconcile --merge {c['id'][:12]}" for c in report["conflict_snapshots"] if not c["merged"]),
        ]
        return {"action": "list", **report}
    result: dict[str, Any] = {"action": "reconcile"}
    if use or dismiss:
        allowed = _candidates(data, receipts)
        if use and use not in allowed:
            raise ValueError(f"{use!r} is not a key this checkout can use; candidates: {', '.join(allowed)}")
        with R._migration_lock(root):
            table, notices = R._read_table_for_update(root)
            if use:
                table["bindings"][obs.checkout_digest] = {"key": use, "basis": obs.basis_digest, "at": time.time()}
                current = table["identities"].get(obs.basis_digest)
                # Other checkouts of this remote follow only when its key holds no data yet.
                if current != use and (current is None or not _has_data(root, current)):
                    table["identities"][obs.basis_digest] = use
                row = {"key": use, "basis": obs.basis_digest, "kind": obs.kind}
                table["checkouts"][obs.checkout_digest] = row
                if obs.inode_digest:
                    table["inodes"][obs.inode_digest] = row
                result["use"] = {"key": use, "previous_key": data.key,
                                 "remote_follows": table["identities"].get(obs.basis_digest) == use}
            R._write_json(root / R.ALIAS_FILE, table)
            closed = []
            for receipt in receipts:
                if receipt.get("status") != "open":
                    continue
                named = {receipt.get(k) for k in ("chosen_key", "previous_key", "other_key")}
                action = ("use" if use and use in named else
                          "dismiss" if "all" in dismiss or any(str(receipt["id"]).startswith(d) for d in dismiss if len(d) >= 8)
                          else None)
                if action is None:
                    continue
                R._write_json(R._identity_receipt_path(root, receipt["id"]),
                              {**receipt, "status": "resolved", "resolution": {"action": action, "key": use, "at": time.time()}})
                closed.append(receipt["id"])
            result["closed_receipts"] = closed
            if notices:
                result["notices"] = notices
        data = _data(repo, data_root)
    merges = []
    for spec in merge:
        snapshots = [c for c in _conflict_snapshots(data) if not c["merged"]]
        if spec == "all":
            targets = [("migration_conflict", c["id"], Path(c["path"]) / "memory") for c in snapshots]
        elif R._KEY.fullmatch(spec):
            if spec == data.key or spec not in _candidates(data, receipts):
                raise ValueError(f"{spec!r} is not another key of this checkout")
            targets = [("key", spec, root / "repos" / spec / "memory")]
        else:
            found = [c for c in snapshots if len(spec) >= 8 and c["id"].startswith(spec)]
            if len(found) != 1:
                raise ValueError(f"{spec!r} does not name exactly one unmerged conflict snapshot")
            targets = [("migration_conflict", found[0]["id"], Path(found[0]["path"]) / "memory")]
        for kind, source, memory_root in targets:
            label = f"{kind}:{source}"
            merges.append(_merge_store(data, memory_root, label, kind, source))
    if merge:
        result["merges"] = merges
    result["status"] = memory_status(repo, data_root)
    return result


def rollback(repo: Path, data_root: Path | None = None, *, resume: bool = False) -> dict[str, Any]:
    """Route this checkout back to its path-keyed store, or (``resume``) to the canonical one."""
    data = _data(repo, data_root)
    if resume:
        layout = R.migrate_path_data(data.repo_root, data.data_root, resume=True)
    else:
        layout = R.rollback_path_migration(data.repo_root, data.data_root)
    return {"action": "resume" if resume else "rollback", "key": layout.key, "data_dir": str(layout.root),
            "rolled_back": layout.rolled_back}


def _interactive() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def _confirm(prompt: str, word: str) -> bool:
    if not _interactive():
        # An agent's shell or a pipe cannot change memory routing.
        raise SystemExit("this command changes memory routing and needs an interactive terminal; nothing was changed")
    answer = input(f"{prompt} Type '{word}' to confirm: ")
    if answer.strip() != word:
        print("aborted")
        return False
    return True


def _root(args: argparse.Namespace) -> Path | None:
    return Path(args.data_root) if getattr(args, "data_root", None) else None


def _print(obj: Any) -> int:
    print(json.dumps(obj, indent=2, default=str))
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    return _print(memory_status(Path(args.repo), _root(args)))


def _cmd_reconcile(args: argparse.Namespace) -> int:
    if not (args.use or args.merge or args.dismiss):
        return _print(reconcile(Path(args.repo), _root(args)))
    parts = [f"route this checkout to {args.use}" if args.use else "",
             f"merge lessons from {', '.join(args.merge)}" if args.merge else "",
             f"dismiss receipts {', '.join(args.dismiss)}" if args.dismiss else ""]
    if not _confirm("Reconcile repository memory: " + "; ".join(p for p in parts if p) + "?", "reconcile"):
        return 1
    return _print(reconcile(Path(args.repo), _root(args), use=args.use, merge=args.merge, dismiss=args.dismiss))


def _cmd_rollback(args: argparse.Namespace) -> int:
    action = "resume canonical routing" if args.resume else "route this checkout back to its path-keyed store"
    if not _confirm(f"Rollback: {action}? No data is deleted.", "rollback"):
        return 1
    return _print(rollback(Path(args.repo), _root(args), resume=args.resume))


def add_memory_commands(dsub: argparse._SubParsersAction) -> None:
    p_memory = dsub.add_parser("memory", help="Repository memory identity: status | reconcile | rollback")
    msub = p_memory.add_subparsers(dest="memory_cmd", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--repo", default=os.getcwd(), help="Repository root (default: cwd)")
        p.add_argument("--data-root", default=None, help="Override ~/.local/share/evoh (tests)")

    p = msub.add_parser("status", help="Identity basis, key, receipts, conflicts and read sources (read-only)")
    common(p)
    p.set_defaults(func=_cmd_status)

    p = msub.add_parser("reconcile", help="List identity conflicts and conflict lessons; --use/--merge/--dismiss resolve them")
    common(p)
    p.add_argument("--use", default=None, metavar="KEY", help="Route this checkout (all its worktrees) to KEY")
    p.add_argument("--merge", action="append", default=[], metavar="SOURCE",
                   help="Merge lessons from a conflict snapshot id (prefix), another key of this checkout, or 'all'")
    p.add_argument("--dismiss", action="append", default=[], metavar="RECEIPT",
                   help="Close an identity receipt (id prefix) or 'all' without changing routing")
    p.set_defaults(func=_cmd_reconcile)

    p = msub.add_parser("rollback", help="Route this checkout back to its pre-migration path-keyed store (no deletion)")
    common(p)
    p.add_argument("--resume", action="store_true", help="Undo a rollback: use the canonical store again")
    p.set_defaults(func=_cmd_rollback)

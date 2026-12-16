"""Operator-confirmed daily dispatch. Drafting never runs a command or starts a model.

State machine::

    draft -> confirming -> queued -> finished | failed | interrupted | cancelled
    draft -> discarded
    failed | interrupted | cancelled -> confirming -> queued                (operator requeue)
    finished | failed | interrupted | cancelled | discarded -> archived     (snapshot copies deleted)

Only the operator edge (the TUI RPC, or the CLI on a terminal) may acknowledge warnings, validate,
confirm, requeue, archive or prune. The model tool exposes draft_dispatch only.

Snapshots (`_working_snapshot`) reproduce the start state exactly: the tracked, dirty and untracked
files of a git checkout through B1's start-state export (`task_cli._export_git`), with binaries,
executable bits and in-repository symlinks, and the base commit recorded. A path on the secret
denylist refuses the draft. Content-scanner hits are listed as warnings that block confirmation
until the operator acknowledges them; no file is dropped for its content. EvoH's own untracked
`.evoh/` and `.opencode/` files, the draft's hidden acceptance files and hidden-test templates are
left out and listed. Digests hash entries in `sorted(relative posix path)` order when captured and
when verified, and the recorded file list is compared as a set. Drafts are bounded: 100 active
drafts, 10 new drafts per hour and 2 GiB of snapshots per repository, and a snapshot must finish
within 40 s (before the 60 s tool timeout).

Confirmation always builds a fresh task bundle, validates it, and records the review digest, the
bundle digest and the resolved config in the queued payload; the scheduler re-checks them against
this draft before the run starts. Patches are offered with their size, SHA-256 (checked against the
digest recorded when the run finished), base commit, `git apply --check` results and the changes the
launcher excluded. Nothing is ever applied.
"""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import fnmatch
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import time
from typing import Any, Callable, Iterator, Mapping, Sequence
import uuid
import warnings

from .daily import RepoData, _write_private
from .redaction import redact_capture, sensitive_path_reason

MAX_DRAFT_FILES = 20_000
MAX_DRAFT_BYTES = 100 * 1024 * 1024
MAX_BRIEF_CHARS = 32_000
MAX_CHECKS = 20
MAX_RETAINED_DRAFTS = 100  # active drafts (draft, confirming, queued)
MAX_DRAFTS_PER_HOUR = 10
MAX_SNAPSHOT_STORAGE_BYTES = 2 * 1024 ** 3
SNAPSHOT_DEADLINE_S = 40.0
SCAN_MAX_FILE_BYTES = 1024 * 1024
PREVIEW_CHARS = 20_000
LIST_LIMIT = 200
SNAPSHOT_SCHEMA = "evoh.working_snapshot/v3"
ACTIVE_STATES = frozenset({"draft", "confirming", "queued"})
FINISHED_STATES = frozenset({"finished", "failed", "interrupted", "cancelled", "discarded"})
REQUEUE_STATES = frozenset({"failed", "interrupted", "cancelled"})
EXCLUDED_UNTRACKED_DIRS = (".evoh", ".opencode")
HIDDEN_TEMPLATE_PATTERNS = ("HiddenTest*.java", "*HiddenTest.java", "hidden_test*.py", "test_hidden*.py")
_JOB_STATE_TO_DRAFT = {"succeeded": "finished", "failed": "failed", "interrupted": "interrupted", "cancelled": "cancelled"}
_PRESENT_ORDER = ("id", "state", "checks", "acceptance", "environment", "budget_usd", "snapshot", "hidden_snapshot",
                  "needs_acknowledgement", "warnings_acknowledged", "validation", "review_digest", "brief")
_GIT_ENV = {"PATH": "/usr/local/bin:/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_ATTR_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0", "GIT_PAGER": "cat", "GIT_EDITOR": "/bin/false",
            "GIT_SSH_COMMAND": "/bin/false", "LANG": "C.UTF-8"}


def _safe_id(value: str) -> str:
    if not value or len(value) > 80 or any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for c in value):
        raise ValueError("invalid dispatch id")
    return value


def _root(data: RepoData) -> Path:
    root = data.root / "dispatch"
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(root, 0o700)
    return root


def _scheduler_root(data: RepoData) -> Path:
    return data.root.parent.parent / "scheduler"


@contextmanager
def _locked(data: RepoData) -> Iterator[None]:
    with (_root(data) / "dispatch.lock").open("a+b") as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        yield


def _write(path: Path, value: Mapping[str, Any]) -> None:
    from .daily_safety import redact_record

    clean = redact_record({k: v for k, v in value.items() if k != "needs_acknowledgement"})
    if clean.get("redaction_drop"):
        raise ValueError("draft persistence refused: redaction failed")
    if clean.get("schema") == "evoh.dispatch/v1":
        clean["review_digest"] = review_digest(clean)
    _write_private(path, (json.dumps(clean, sort_keys=True, indent=2) + "\n").encode())
    # Confirmation intent must be durable before the separately durable queue can run it.
    from .durable import fsync_dir
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    fsync_dir(path.parent)


def review_digest(row: Mapping[str, Any]) -> str:
    """Identity of exactly the commands, snapshot, environment and spend being approved."""
    fields = ("id", "brief", "checks", "acceptance", "environment", "budget_usd", "snapshot", "hidden_snapshot", "source")
    return hashlib.sha256(json.dumps({k: row.get(k) for k in fields}, sort_keys=True,
                                    separators=(",", ":")).encode()).hexdigest()


def _check_review(row: Mapping[str, Any], expected: str | None) -> None:
    if not expected or expected != row.get("review_digest") or expected != review_digest(row):
        raise PermissionError("draft changed or approval is missing; review the complete current draft again")


def _canonical_sha(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


# ── tree identity ─────────────────────────────────────────────────────────────────────────────


def _tree_record(directory: Path) -> dict[str, Any]:
    """Entries in canonical `sorted(relative posix path)` order: regular files (content, executable bit) and
    symlinks (target). For regular files the digest equals the v2 algorithm's, so v2 records still verify."""
    rows: list[dict[str, Any]] = []
    for base, dirs, files in os.walk(directory, followlinks=False):
        for name in list(dirs):
            if (Path(base) / name).is_symlink():
                dirs.remove(name)
                files.append(name)
        for name in files:
            path = Path(base) / name
            rel = path.relative_to(directory).as_posix()
            info = os.lstat(path)
            if stat.S_ISLNK(info.st_mode):
                rows.append({"path": rel, "kind": "link", "target": os.readlink(path)})
            elif stat.S_ISREG(info.st_mode):
                rows.append({"path": rel, "kind": "file", "size": info.st_size, "exec": bool(info.st_mode & 0o111)})
            else:
                raise ValueError(f"snapshot contains a special file: {rel}")
    rows.sort(key=lambda r: r["path"])
    digest = hashlib.sha256()
    total = 0
    for row in rows:
        name = os.fsencode(row["path"])
        if row["kind"] == "link":
            digest.update(name + b"\0\0L" + os.fsencode(row["target"]) + b"\0:l")
            continue
        file_digest = hashlib.sha256()
        digest.update(name + b"\0")
        with open(Path(directory) / row["path"], "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                digest.update(chunk)
                file_digest.update(chunk)
        digest.update(b"\0" + (b":x" if row["exec"] else b":-"))
        row["sha256"] = file_digest.hexdigest()
        total += row["size"]
    return {"sha256": digest.hexdigest(), "files": sum(r["kind"] == "file" for r in rows),
            "links": sum(r["kind"] == "link" for r in rows), "bytes": total, "file_list": rows,
            "file_list_sha256": _canonical_sha(rows)}


def _bundle_digest(bundle: Path) -> str:
    return _tree_record(bundle)["sha256"]


def _verify_snapshot(directory: Path, expected: Mapping[str, Any], file_list: Path | None = None) -> None:
    measured = _tree_record(directory)
    if expected.get("file_list_sha256") and file_list is not None:
        try:
            recorded = json.loads(file_list.read_text())
        except (OSError, ValueError):
            raise ValueError("draft snapshot file list is missing; create a new draft") from None
        if _canonical_sha(recorded) != expected["file_list_sha256"]:
            raise ValueError("draft snapshot file list changed; create a new draft")
        before = {r["path"]: r for r in recorded}
        after = {r["path"]: r for r in measured["file_list"]}
        added, removed = sorted(set(after) - set(before)), sorted(set(before) - set(after))
        changed = sorted(p for p in set(before) & set(after) if before[p] != after[p])
        if added or removed or changed:
            sample = (added + removed + changed)[:3]
            raise ValueError(f"draft snapshot changed after it was captured ({len(added)} added, {len(removed)} removed, "
                             f"{len(changed)} changed, e.g. {sample}); create a new draft")
    if measured["sha256"] != expected.get("sha256"):
        raise ValueError("draft snapshot changed after it was captured; create a new draft")


# ── snapshot ──────────────────────────────────────────────────────────────────────────────────


def _git(repo: Path, *args: str, env: Mapping[str, str] | None = None, timeout: float = 30) -> subprocess.CompletedProcess:
    # No hooks, fsmonitor, global or system config, and no network.
    return subprocess.run(["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "-c", "core.untrackedCache=false",
                           "-c", "gc.auto=0", "-c", "maintenance.auto=false", "-c", "protocol.allow=never",
                           "-C", str(repo), *args], capture_output=True, timeout=timeout,
                          env={**_GIT_ENV, "HOME": str(Path.home()), **dict(env or {})})


def _is_git(repo: Path) -> bool:
    try:
        res = _git(repo, "rev-parse", "--is-inside-work-tree")
    except (OSError, subprocess.SubprocessError):
        return False
    return res.returncode == 0 and res.stdout.decode().strip() == "true"


def _names(repo: Path, *args: str) -> list[str]:
    res = _git(repo, "ls-files", "-z", *args)
    if res.returncode:
        raise ValueError("snapshot refused: git could not list the working tree")
    return [os.fsdecode(n) for n in res.stdout.split(b"\0") if n]


def _precheck(root: Path, names: Sequence[str]) -> None:
    """Fail clearly before copying when the tree is beyond what a draft may snapshot."""
    if len(names) > MAX_DRAFT_FILES:
        raise ValueError(f"working snapshot has {len(names)} files (limit {MAX_DRAFT_FILES}); "
                         "prepare the task explicitly with `evoh task new`")
    total = 0
    for name in names:
        try:
            total += os.lstat(root / name).st_size
        except OSError:
            continue
        if total > MAX_DRAFT_BYTES:
            raise ValueError(f"working snapshot exceeds {MAX_DRAFT_BYTES // (1024 * 1024)} MiB; "
                             "prepare the task explicitly with `evoh task new`")


def _git_snapshot(repo: Path, dest: Path) -> dict[str, Any]:
    from .task_cli import TaskCreationError, _export_git

    untracked = _names(repo, "--others", "--exclude-standard")
    _precheck(repo, [*_names(repo, "--cached"), *untracked])
    # EvoH's own untracked files (`.opencode/opencode.json` from install, `.evoh/`) are not part of the task.
    # Exact paths: a tracked team `.opencode/` file stays in the start state.
    owned = [p for p in untracked if p.split("/", 1)[0] in EXCLUDED_UNTRACKED_DIRS]
    excluded = [{"path": p, "reason": "evoh_local_file"} for p in owned]
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # recorded in the source's warnings instead
            # Untracked denylisted files refuse; tracked ones are kept and reported (`sensitive_tracked`).
            source = _export_git(repo, "HEAD", dest, include_dirty=True, include_untracked=True, exclude_paths=owned)
    except TaskCreationError as exc:
        raise ValueError(f"snapshot refused: {exc}") from None
    except subprocess.CalledProcessError:
        raise ValueError("snapshot refused: git could not export the working tree (does the repository have a commit?)") from None
    return {"kind": "git", "base_commit": source.get("commit"), "snapshot_commit": source.get("snapshot_commit"),
            "subdir": source.get("subdir") or "", "untracked_files": len(untracked) - len(owned),
            "sensitive_tracked": list(source.get("sensitive_tracked") or []),
            "export_warnings": list(source.get("warnings") or []), "excluded": excluded}


def _copy_snapshot(root: Path, dest: Path) -> dict[str, Any]:
    """A non-git directory, copied exactly (symlinks inside it kept as links)."""
    names = [p.relative_to(root).as_posix() for p in root.rglob("*") if not p.is_dir() or p.is_symlink()]
    _precheck(root, names)
    excluded: list[dict[str, str]] = []
    dest.mkdir(parents=True, mode=0o700)
    resolved_root = root.resolve()

    def refuse_sensitive(rel: str) -> None:
        reason = sensitive_path_reason(rel)
        if reason:
            raise ValueError(f"snapshot refused: {rel} matches the secret denylist ({reason})")

    def link(path: Path, rel: str) -> None:
        target = os.readlink(path)
        resolved = (path.parent / target).resolve()
        if os.path.isabs(target) or not resolved.is_relative_to(resolved_root):
            raise ValueError(f"snapshot refused: symlink {rel} points outside the repository")
        refuse_sensitive(resolved.relative_to(resolved_root).as_posix())
        (dest / rel).parent.mkdir(parents=True, exist_ok=True)
        os.symlink(target, dest / rel)

    for base, dirs, files in os.walk(root, followlinks=False):
        rel_base = Path(base).relative_to(root)
        keep = []
        for name in sorted(dirs):
            rel = (rel_base / name).as_posix()
            if name in (".git", "__pycache__"):
                continue
            if rel_base == Path(".") and name in EXCLUDED_UNTRACKED_DIRS:
                excluded.append({"path": rel + "/", "reason": "evoh_local_file"})
                continue
            if (Path(base) / name).is_symlink():
                link(Path(base) / name, rel)
                continue
            keep.append(name)
        dirs[:] = keep
        for name in sorted(files):
            path, rel = Path(base) / name, (rel_base / name).as_posix()
            refuse_sensitive(rel)
            if path.is_symlink():
                link(path, rel)
            elif path.is_file():
                target = dest / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, target)
            else:
                raise ValueError(f"snapshot refused: {rel} is not a regular file")
    return {"kind": "copy", "base_commit": None, "snapshot_commit": None, "subdir": "", "untracked_files": 0,
            "sensitive_tracked": [], "export_warnings": [], "excluded": excluded}


def _tree_paths(directory: Path) -> list[str]:
    """Relative posix paths of the files and symlinks under `directory` (no hashing)."""
    out = []
    for base, dirs, files in os.walk(directory, followlinks=False):
        links = [d for d in dirs if (Path(base) / d).is_symlink()]
        dirs[:] = [d for d in dirs if d not in links]
        out.extend((Path(base) / name).relative_to(directory).as_posix() for name in (*files, *links))
    return sorted(out)


def _remove_hidden_material(dest: Path, hidden: Sequence[str], *, templates: bool = True) -> list[dict[str, str]]:
    """Hidden acceptance files and hidden-test templates never enter the solver's start state (L8)."""
    hidden_set = {h.rstrip("/") for h in hidden}
    removed = []
    for rel in _tree_paths(dest):
        base = rel.rsplit("/", 1)[-1]
        if rel in hidden_set or any(rel.startswith(h + "/") for h in hidden_set):
            reason = "hidden_acceptance_file"
        elif templates and any(fnmatch.fnmatchcase(base, pattern) for pattern in HIDDEN_TEMPLATE_PATTERNS):
            reason = "hidden_test_template"
        else:
            continue
        (dest / rel).unlink()
        removed.append({"path": rel, "reason": reason})
    return removed


def _scan(dest: Path, rows: Sequence[Mapping[str, Any]], deadline: float) -> tuple[list[dict[str, Any]], list[str]]:
    """Content-scanner hits (warnings, never removals) and files too large to scan."""
    hits: list[dict[str, Any]] = []
    unscanned: list[str] = []
    for index, row in enumerate(rows):
        if time.monotonic() > deadline:
            hits.append({"kind": "scan_incomplete", "detail": f"content scan stopped after {index} of {len(rows)} entries"})
            break
        named = redact_capture({"path": row["path"]})
        if not named.ok or named.value.get("path") != row["path"]:
            hits.append({"kind": "path", "path": row["path"]})
        if row["kind"] != "file":
            continue
        if row["size"] > SCAN_MAX_FILE_BYTES:
            unscanned.append(row["path"])
            continue
        raw = (dest / row["path"]).read_bytes()
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("latin-1")  # binaries are scanned for token-shaped secrets too
        clean = redact_capture({"text": text})
        if not clean.ok or clean.value.get("text") != text:
            detectors = sorted(((clean.report or {}).get("counts") or {}).keys()) if clean.ok else ["redaction_failed"]
            hits.append({"kind": "content", "path": row["path"], "detectors": detectors})
    return hits, unscanned


def _bounded(rows: Sequence[Any], limit: int = 200) -> list[Any]:
    return list(rows[:limit]) + ([{"omitted": len(rows) - limit}] if len(rows) > limit else [])


def _working_snapshot(repo: Path, dest: Path, *, hidden_paths: Sequence[str] = (), templates: bool = True,
                      deadline: float | None = None) -> dict[str, Any]:
    """Freeze the exact start state into `dest` without invoking hooks, filters or setup (see module docstring).

    Returns the snapshot record; its full file list is returned under `file_list` for the caller to store."""
    deadline = time.monotonic() + SNAPSHOT_DEADLINE_S if deadline is None else deadline
    repo = Path(repo).resolve()
    origin = _git_snapshot(repo, dest) if _is_git(repo) else _copy_snapshot(repo, dest)
    if time.monotonic() > deadline:
        raise ValueError(f"working snapshot took longer than {SNAPSHOT_DEADLINE_S:.0f} s; "
                         "prepare the task explicitly with `evoh task new`")
    removed = _remove_hidden_material(dest, hidden_paths, templates=templates)
    record = _tree_record(dest)
    hits, unscanned = _scan(dest, record["file_list"], deadline)
    # Tracked files with secret-looking names are part of the repository's build: kept exactly, and listed
    # as warnings that block confirmation until the operator acknowledges them.
    kept = {r["path"] for r in record["file_list"]}
    hits = [*({"kind": "sensitive_tracked_path", "path": p} for p in origin["sensitive_tracked"] if p in kept), *hits]
    return {"schema": SNAPSHOT_SCHEMA, "sha256": record["sha256"], "files": record["files"], "links": record["links"],
            "bytes": record["bytes"], "file_list_sha256": record["file_list_sha256"],
            "base_commit": origin["base_commit"], "snapshot_commit": origin["snapshot_commit"],
            "subdir": origin["subdir"], "kind": origin["kind"], "untracked_files": origin["untracked_files"],
            "excluded": _bounded([*origin["excluded"], *removed]), "content_warnings": _bounded(hits),
            "unscanned_large_files": _bounded(unscanned), "export_warnings": _bounded(origin["export_warnings"], 20),
            "file_list": record["file_list"]}


def _store_snapshot(record: dict[str, Any], directory: Path, name: str) -> dict[str, Any]:
    rows = record.pop("file_list", None)
    if rows is not None:
        _write_private(directory / f"{name}_files.json", json.dumps(rows, sort_keys=True).encode())
    return record


def _hidden_paths(hidden: Path, repo: Path) -> list[str]:
    """Workspace paths that hidden acceptance files occupy (overlay paths, and the directory itself when it
    lies inside the repository)."""
    out = [p.relative_to(hidden).as_posix() for p in hidden.rglob("*") if p.is_file()]
    resolved = hidden.resolve()
    if resolved.is_relative_to(repo.resolve()) and resolved != repo.resolve():
        out.append(resolved.relative_to(repo.resolve()).as_posix())
    return out


# ── drafts ────────────────────────────────────────────────────────────────────────────────────


def _read(data: RepoData, draft_id: str) -> dict[str, Any]:
    return json.loads((_root(data) / _safe_id(draft_id) / "draft.json").read_text())


def _warnings(row: Mapping[str, Any]) -> list[Any]:
    """Warnings that block confirmation until acknowledged: content-scanner hits and start-state export
    warnings (for example, submodule contents left out)."""
    found: list[Any] = []
    for key in ("snapshot", "hidden_snapshot"):
        snap = row.get(key) or {}
        found += list(snap.get("content_warnings") or [])
        found += [{"kind": "export", "detail": w} for w in snap.get("export_warnings") or [] if isinstance(w, str)]
    return found


def warnings_digest(row: Mapping[str, Any]) -> str | None:
    found = _warnings(row)
    return _canonical_sha(found) if found else None


def _needs_ack(row: Mapping[str, Any]) -> bool:
    digest = warnings_digest(row)
    return digest is not None and (row.get("warnings_acknowledged") or {}).get("digest") != digest


def _present(row: Mapping[str, Any]) -> dict[str, Any]:
    """Review order (L7): checks, acceptance, environment and budget come before the brief."""
    out = {k: row[k] for k in _PRESENT_ORDER if k in row}
    if row.get("state") == "draft":
        out["needs_acknowledgement"] = _needs_ack(row)
        out = {k: out[k] for k in _PRESENT_ORDER if k in out}
    out.update({k: v for k, v in row.items() if k not in out})
    return out


def _all_rows(data: RepoData) -> list[dict[str, Any]]:
    root = data.root / "dispatch"
    rows = []
    for path in root.glob("draft-*/draft.json") if root.is_dir() else []:
        try:
            rows.append(json.loads(path.read_text()))
        except (OSError, ValueError):
            continue
    rows.sort(key=lambda r: (float(r.get("created_at") or 0), str(r.get("id"))), reverse=True)
    return rows


def _scheduler_jobs(data: RepoData, row: Mapping[str, Any] | None = None) -> list[dict[str, Any]] | None:
    """The jobs of the queue that holds this draft's job (recorded at confirmation), or None when unknown."""
    root = Path(str((row or {}).get("scheduler_root") or _scheduler_root(data)))
    queue = root / "queue.json"
    if not queue.is_file():
        return None
    try:
        doc = json.loads(queue.read_text())
        jobs = doc.get("jobs") if isinstance(doc, dict) else None
        return [j for j in jobs if isinstance(j, dict)] if isinstance(jobs, list) else None
    except (OSError, ValueError):
        return None


def _job_for(row: Mapping[str, Any], jobs: Sequence[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    job_id = row["job"].get("id") if isinstance(row.get("job"), Mapping) else row.get("job")
    key = (row.get("confirmation") or {}).get("idempotency_key") or "dispatch:" + str(row.get("id"))
    hashed = hashlib.sha256(key.encode()).hexdigest()
    by_id = next((j for j in jobs if job_id and j.get("id") == job_id), None)
    return by_id or next((j for j in reversed(list(jobs)) if j.get("idempotency_key") == hashed), None)


def _sync_states(data: RepoData) -> None:
    """A queued draft follows its scheduler job, so it never stays `queued` after the job ended (L5)."""
    pending = [r for r in _all_rows(data) if r.get("state") == "queued"]
    if not pending:
        return
    with _locked(data):
        for stale in pending:
            row = _read(data, stale["id"])
            if row.get("state") != "queued":
                continue
            jobs = _scheduler_jobs(data, row)
            if jobs is None:
                continue  # an absent or unreadable queue is reported by the scheduler, never guessed at here
            job = _job_for(row, jobs)
            if job is None:
                row.update(state="interrupted", reason="scheduler_job_missing", finished_at=time.time())
            elif job.get("state") in _JOB_STATE_TO_DRAFT:
                row.update(state=_JOB_STATE_TO_DRAFT[job["state"]], reason=job.get("reason"),
                           finished_at=job.get("ended_at"), job_state=job["state"])
            else:
                continue
            _write(_root(data) / row["id"] / "draft.json", row)


def list_drafts(data: RepoData) -> list[dict[str, Any]]:
    """Newest first, in review order."""
    if not (data.root / "dispatch").is_dir():
        return []
    _sync_states(data)
    return [_present(r) for r in _all_rows(data)[:LIST_LIMIT]]


def review_text(row: Mapping[str, Any]) -> str:
    """The operator review, with checks, environment and budget before the brief."""
    snap = row.get("snapshot") or {}
    lines = [f"Draft {row.get('id')} — state {row.get('state')} — review digest {row.get('review_digest')}", "",
             "Checks (run by validation and by the dispatched executor):"]
    lines += [f"  {i}. {c}" for i, c in enumerate(row.get("checks") or [], start=1)] or ["  (none)"]
    lines += [f"Acceptance: {row.get('acceptance') or '(none)'}",
              f"Environment: {json.dumps(row.get('environment'), sort_keys=True)}",
              f"Budget: ${float(row.get('budget_usd') or 0):.2f} (within the user-level dispatch daily budget)", "",
              f"Start state: {snap.get('files')} files, {snap.get('bytes')} bytes, base commit {snap.get('base_commit') or '(not git)'}"
              f"{', with uncommitted changes' if snap.get('snapshot_commit') not in (None, snap.get('base_commit')) or snap.get('untracked_files') else ''}"]
    for item in snap.get("excluded") or []:
        lines.append(f"  left out: {item.get('path', item)} ({item.get('reason', '')})" if isinstance(item, Mapping) else f"  left out: {item}")
    found = _warnings(row)
    if found:
        state = "ACKNOWLEDGED" if not _needs_ack(row) else "must be acknowledged before confirmation"
        lines.append(f"Content warnings ({len(found)}; {state}):")
        lines += [f"  {w.get('kind')}: {w.get('path', w.get('detail', ''))} {', '.join(w.get('detectors') or [])}".rstrip()
                  for w in found if isinstance(w, Mapping)]
    validation = row.get("validation") or {}
    lines += [f"Validation: {validation.get('status') or ('ok' if validation.get('ok') else 'failed' if 'ok' in validation else 'not run')}",
              "", "Brief:", *("  " + ln for ln in str(row.get("brief") or "").splitlines())]
    return "\n".join(lines)


def _reserve_draft_directory(data: RepoData) -> tuple[str, Path]:
    now = time.time()
    with _locked(data):
        root = _root(data)
        active = recent = storage = 0
        for directory in root.glob("draft-*"):
            if not directory.is_dir():
                continue
            try:
                row = json.loads((directory / "draft.json").read_text())
            except (OSError, ValueError):
                row = None  # a reservation in progress (or a crashed one)
            created = float((row or {}).get("created_at") or directory.stat().st_mtime)
            state = (row or {}).get("state", "draft")
            active += state in ACTIVE_STATES
            recent += now - created < 3600
            if state not in ("archived", "discarded"):
                storage += sum(int(((row or {}).get(k) or {}).get("bytes") or 0) for k in ("snapshot", "hidden_snapshot"))
        if active >= MAX_RETAINED_DRAFTS:
            raise ValueError(f"{active} active dispatch drafts (limit {MAX_RETAINED_DRAFTS}); discard or finish drafts first")
        if recent >= MAX_DRAFTS_PER_HOUR:
            raise ValueError(f"draft rate limit: at most {MAX_DRAFTS_PER_HOUR} new drafts per hour per repository")
        if storage >= MAX_SNAPSHOT_STORAGE_BYTES:
            raise ValueError("dispatch snapshot storage limit reached; run `evoh dispatch archive` or `evoh dispatch prune`")
        draft_id = "draft-" + uuid.uuid4().hex[:16]
        directory = root / draft_id
        directory.mkdir(mode=0o700)
        return draft_id, directory


def draft_dispatch(
    data: RepoData, session_id: str, brief: str, *, checks: Sequence[str] | None = None,
    acceptance: str | None = None, environment: Mapping[str, Any] | None = None,
    budget_usd: float = 1.0, snapshot_fn: Callable[[Path, Path], Mapping[str, Any]] | None = None,
    source: Mapping[str, Any] | None = None,
    hidden_dir: Path | None = None,
) -> dict[str, Any]:
    """Create a redacted draft and frozen start state. No validation/check/model is run."""
    started = time.monotonic()
    if not isinstance(brief, str) or not brief.strip() or len(brief) > MAX_BRIEF_CHARS:
        raise ValueError("brief must contain 1..32000 characters")
    if isinstance(budget_usd, bool) or not isinstance(budget_usd, (int, float)) or not math.isfinite(budget_usd) or budget_usd <= 0:
        raise ValueError("budget_usd must be finite and positive")
    if acceptance is not None and (not isinstance(acceptance, str) or len(acceptance) > 4096):
        raise ValueError("acceptance must be a bounded command string")
    if environment is not None and not isinstance(environment, Mapping):
        raise ValueError("environment must be an object")
    if checks is None:
        saved = data.load_session(session_id)
        state = saved.get("executor_state") or saved.get("state") or {}
        entries = state.get("entries") or {}
        ordered = [entries[eid] for eid in state.get("history_ids") or [] if eid in entries]
        checks = list(dict.fromkeys(str((e.get("observation") or {}).get("command")) for e in ordered
                                    if isinstance(e, dict) and (e.get("observation") or {}).get("command")))[-MAX_CHECKS:]
    if isinstance(checks, (str, bytes)) or len(checks) > MAX_CHECKS or any(not isinstance(c, str) or not c.strip() or len(c) > 4096 for c in checks):
        raise ValueError("checks must be at most 20 nonempty commands")
    draft_id, directory = _reserve_draft_directory(data)
    try:
        deadline = started + SNAPSHOT_DEADLINE_S
        hidden = Path(hidden_dir) if hidden_dir is not None else (Path(str(source["hidden_dir"])) if source and source.get("hidden_dir") else None)
        hidden_paths = _hidden_paths(hidden, data.repo_root) if hidden is not None and hidden.is_dir() else []
        if snapshot_fn is None:
            snapshot = _working_snapshot(data.repo_root, directory / "snapshot", hidden_paths=hidden_paths, deadline=deadline)
        else:
            # A caller-frozen start state (session tasks): its record must match the files it wrote.
            given = dict(snapshot_fn(data.repo_root, directory / "snapshot"))
            measured = _tree_record(directory / "snapshot")
            if given.get("sha256") != measured["sha256"]:
                raise ValueError("the frozen start state does not match its record")
            snapshot = {**given, "schema": SNAPSHOT_SCHEMA, "source_schema": given.get("schema"),
                        "files": measured["files"], "links": measured["links"], "bytes": measured["bytes"],
                        "file_list_sha256": measured["file_list_sha256"], "file_list": measured["file_list"],
                        "content_warnings": _bounded(_scan(directory / "snapshot", measured["file_list"], deadline)[0])}
        snapshot = _store_snapshot(snapshot, directory, "snapshot")
        hidden_snapshot = None
        if hidden is not None:
            hidden_snapshot = _store_snapshot(_working_snapshot(hidden.resolve(), directory / "hidden", templates=False,
                                                                deadline=deadline), directory, "hidden")
        if source and source.get("hidden_digest") and (hidden_snapshot or {}).get("sha256") != source["hidden_digest"]:
            raise ValueError("hidden acceptance changed since measured session validation")
        if time.monotonic() > deadline:
            raise ValueError(f"working snapshot took longer than {SNAPSHOT_DEADLINE_S:.0f} s; "
                             "prepare the task explicitly with `evoh task new`")
        row = {"schema": "evoh.dispatch/v1", "id": draft_id, "session_id": session_id,
               "repo": str(data.repo_root), "state": "draft", "brief": brief, "checks": list(checks),
               "acceptance": acceptance or "", "environment": dict(environment or {"kind": "host-mounts"}),
               "budget_usd": budget_usd, "snapshot": snapshot, "created_at": time.time(),
               "hidden_snapshot": hidden_snapshot,
               "source": dict(source or {}), "validation": {"status": "not_run", "reason": "operator review required"}}
        _write(directory / "draft.json", row)
    except BaseException:
        # A refused snapshot leaves nothing behind and does not count toward the draft limits.
        shutil.rmtree(directory, ignore_errors=True)
        raise
    return _present(_read(data, draft_id))


def edit_draft(data: RepoData, draft_id: str, changes: Mapping[str, Any]) -> dict[str, Any]:
    """Operator-only editing. Snapshot identity cannot be changed through this endpoint."""
    allowed = {"brief", "checks", "acceptance", "environment", "budget_usd"}
    if set(changes) - allowed:
        raise ValueError("only brief, checks, acceptance, environment and budget may be edited")
    if "brief" in changes and (not isinstance(changes["brief"], str) or not changes["brief"].strip()
                               or len(changes["brief"]) > MAX_BRIEF_CHARS):
        raise ValueError("brief must contain 1..32000 characters")
    if "checks" in changes:
        checks = changes["checks"]
        if not isinstance(checks, list) or len(checks) > MAX_CHECKS or any(
                not isinstance(c, str) or not c.strip() or len(c) > 4096 for c in checks):
            raise ValueError("checks must be a bounded list of nonempty commands")
    if "acceptance" in changes and (not isinstance(changes["acceptance"], str) or len(changes["acceptance"]) > 4096):
        raise ValueError("acceptance must be a bounded command string")
    if "environment" in changes and not isinstance(changes["environment"], Mapping):
        raise ValueError("environment must be an object")
    if "budget_usd" in changes:
        cap = changes["budget_usd"]
        if isinstance(cap, bool) or not isinstance(cap, (int, float)) or not math.isfinite(cap) or cap <= 0:
            raise ValueError("budget_usd must be finite and positive")
    with _locked(data):
        row = _read(data, draft_id)
        if row["state"] != "draft":
            raise ValueError("only a draft may be edited")
        row.update(changes)
        row["validation"] = {"status": "not_run", "reason": "draft edited"}
        _write(_root(data) / draft_id / "draft.json", row)
    return _present(_read(data, draft_id))


def acknowledge_warnings(data: RepoData, draft_id: str, *, operator_confirmed: bool,
                         expected_review_digest: str | None = None) -> dict[str, Any]:
    """Operator action: accept the listed content-scanner warnings of the reviewed snapshot."""
    if not operator_confirmed:
        raise PermissionError("acknowledging snapshot warnings requires the operator")
    with _locked(data):
        row = _read(data, draft_id)
        _check_review(row, expected_review_digest)
        if row["state"] != "draft":
            raise ValueError("only a draft's warnings may be acknowledged")
        digest = warnings_digest(row)
        if digest is not None:
            row["warnings_acknowledged"] = {"digest": digest, "count": len(_warnings(row)), "at": time.time()}
            _write(_root(data) / draft_id / "draft.json", row)
    return _present(_read(data, draft_id))


def _verify_draft_snapshots(data: RepoData, row: Mapping[str, Any]) -> None:
    directory = _root(data) / row["id"]
    _verify_snapshot(directory / "snapshot", row["snapshot"], directory / "snapshot_files.json")
    if row.get("hidden_snapshot"):
        _verify_snapshot(directory / "hidden", row["hidden_snapshot"], directory / "hidden_files.json")


def _fresh_bundle(data: RepoData, row: Mapping[str, Any], creator: Callable[..., Mapping[str, Any]] | None,
                  out_root: Path) -> tuple[Path, list[str]]:
    """A new bundle directory for every validation or confirmation; never an existing one."""
    from .task_cli import create_command_task

    directory = _root(data) / row["id"]
    version = hashlib.sha256(json.dumps({k: row.get(k) for k in
        ("brief", "checks", "acceptance", "environment", "snapshot", "hidden_snapshot")}, sort_keys=True).encode()).hexdigest()[:10]
    task_id = f"{row['id']}-{version}-{uuid.uuid4().hex[:8]}"
    bundle = out_root / task_id
    if bundle.exists() or bundle.is_symlink():
        raise ValueError("refusing to reuse an existing task bundle directory")
    (creator or create_command_task)(
        repo=directory / "snapshot", out_root=out_root, accept=row["acceptance"],
        checks=row["checks"], brief_text=row["brief"], task_id=task_id,
        repository=data.repo_root.name, environment=row["environment"],
        **({"hidden": directory / "hidden"} if row.get("hidden_snapshot") else {}),
    )
    if bundle.is_symlink() or not bundle.is_dir():
        raise ValueError("task creation did not produce the bundle")
    omitted: list[str] = []
    workspace = bundle / "workspace"
    if workspace.is_dir():
        have = {r["path"] for r in _tree_record(workspace)["file_list"]}
        omitted = sorted(r["path"] for r in json.loads((directory / "snapshot_files.json").read_text())
                         if r["path"] not in have) if (directory / "snapshot_files.json").is_file() else []
    return bundle, omitted


def _require_acknowledged(row: Mapping[str, Any]) -> None:
    if _needs_ack(row):
        raise PermissionError(f"the snapshot has {len(_warnings(row))} content warnings; review and acknowledge them "
                              f"first (`evoh dispatch acknowledge {row['id']}` or /evoh-dispatch)")


def _task_doc(bundle: Path) -> dict[str, Any] | None:
    try:
        doc = json.loads((bundle / "task.json").read_text())
    except (OSError, ValueError):
        return None
    if isinstance(doc, dict):
        doc.pop("environment_digest", None)
        return doc
    return None


def _validated_bundle_digest(bundle: Path, before: Mapping[str, Any], before_doc: Mapping[str, Any] | None) -> str:
    """The digest of the validated bundle. Validation may only bind `environment_digest` into task.json;
    any other change (a check writing into the bundle) refuses the confirmation."""
    after = _tree_record(bundle)
    if after["sha256"] == before["sha256"]:
        return after["sha256"]
    old = {r["path"]: r for r in before["file_list"]}
    new = {r["path"]: r for r in after["file_list"]}
    changed = {p for p in set(old) | set(new) if old.get(p) != new.get(p)}
    if changed != {"task.json"} or before_doc is None or _task_doc(bundle) != before_doc:
        raise ValueError("task validation changed the task bundle; refusing")
    return after["sha256"]


def confirm_dispatch(
    data: RepoData, draft_id: str, *, operator_confirmed: bool, scheduler: Any = None,
    validator: Callable[..., Mapping[str, Any]] | None = None,
    creator: Callable[..., Mapping[str, Any]] | None = None, mock: bool = False,
    expected_review_digest: str | None = None,
) -> dict[str, Any]:
    """Validate and queue after explicit operator confirmation. Never apply the patch.

    Resuming a `confirming` draft (after a crash before queue publication) republishes exactly the recorded
    intent, including its mock setting, whichever client resumes it."""
    if not operator_confirmed:
        raise PermissionError("dispatch requires the operator's confirmation")
    from .scheduler import resolve_run_config, validate_payload
    from .task_cli import validate_command_task
    from .user_manifest import add_dev_tasks, init_user_manifest

    with _locked(data):
        row = _read(data, draft_id)
        _check_review(row, expected_review_digest)
        if row["state"] not in ("draft", "confirming"):
            if row["state"] in ("queued", *FINISHED_STATES, "archived") and row.get("confirmation"):
                return _present(row)
            raise ValueError("dispatch is not a draft")
        base = _root(data)
        directory = base / draft_id
        task_root, manifest = base / "tasks", base / "manifest.json"
        if row["state"] == "confirming":
            intent = row["confirmation"]
            payload, cap = intent["payload"], float(intent["cap_usd"])
            bundle = Path(row["bundle"])
            if _bundle_digest(bundle) != intent["bundle_digest"]:
                raise PermissionError("the task bundle changed since confirmation; create a new draft")
        else:
            _verify_draft_snapshots(data, row)
            cap = float(row["budget_usd"])
            if not math.isfinite(cap) or cap <= 0 or not row["checks"] or not row["acceptance"].strip():
                raise ValueError("review requires nonempty checks, an acceptance command and a positive finite budget")
            _require_acknowledged(row)
            bundle, omitted = _fresh_bundle(data, row, creator, task_root)
            before, before_doc = _tree_record(bundle), _task_doc(bundle)
            try:
                validation = dict((validator or validate_command_task)(bundle))
                digest = _validated_bundle_digest(bundle, before, before_doc)
            except BaseException:
                shutil.rmtree(bundle, ignore_errors=True)
                raise
            row["validation"] = validation
            if not validation.get("ok"):
                shutil.rmtree(bundle, ignore_errors=True)
                _write(directory / "draft.json", row)
                raise ValueError("task validation failed; inspect the draft validation report")
            payload = validate_payload("dispatch", {
                "repo": str(data.repo_root), "data_root": str(data.root.parent.parent), "draft_id": draft_id,
                "draft_dir": str(directory), "task_root": str(task_root), "manifest": str(manifest),
                "task_id": bundle.name, "out_dir": str(directory / "run"), "mock": bool(mock),
                "review_digest": row["review_digest"], "bundle_digest": digest,
                **resolve_run_config(data.repo_root)})
            row.update(state="confirming", bundle=str(bundle), manifest=str(manifest),
                       confirmation={"review_digest": expected_review_digest, "payload": payload, "cap_usd": cap,
                                     "bundle_digest": digest, "bundle_omitted": _bounded(omitted),
                                     "idempotency_key": "dispatch:" + draft_id, "at": time.time()})
            _write(directory / "draft.json", row)  # recovery intent precedes durable queue publication
            intent = row["confirmation"]
        if not manifest.exists():
            init_user_manifest(manifest)
        add_dev_tasks(manifest, [bundle])
        if scheduler is None:
            from .scheduler import Scheduler
            scheduler = Scheduler(root=_scheduler_root(data))
        job = scheduler.enqueue("dispatch", payload, cap_usd=cap, confirmed=True, idempotency_key=intent["idempotency_key"])
        row.update(state="queued", confirmed_at=time.time(), job=job, result_applied=False)
        if isinstance(getattr(scheduler, "root", None), Path):
            row["scheduler_root"] = str(scheduler.root)
        _write(directory / "draft.json", row)
        return _present(row)


def requeue_dispatch(data: RepoData, draft_id: str, *, operator_confirmed: bool, scheduler: Any = None,
                     expected_review_digest: str | None = None) -> dict[str, Any]:
    """Operator action: run a failed, interrupted or cancelled dispatch again from the same verified bundle,
    in a fresh output directory, within the same budget (a new job and charge)."""
    if not operator_confirmed:
        raise PermissionError("requeueing a dispatch requires the operator's confirmation")
    _sync_states(data)
    with _locked(data):
        row = _read(data, draft_id)
        _check_review(row, expected_review_digest)
        if row["state"] not in REQUEUE_STATES:
            raise ValueError(f"only a failed, interrupted or cancelled dispatch can be requeued (state {row['state']})")
        intent = row["confirmation"]
        if _bundle_digest(Path(row["bundle"])) != intent["bundle_digest"]:
            raise PermissionError("the task bundle changed since confirmation; create a new draft")
        attempt = len(row.get("previous_confirmations") or []) + 1
        payload = {**intent["payload"], "out_dir": str(_root(data) / draft_id / f"run-r{attempt}")}
        row.setdefault("previous_confirmations", []).append(intent)
        row.update(state="confirming", confirmation={**intent, "payload": payload, "at": time.time(),
                                                     "idempotency_key": f"dispatch:{draft_id}:r{attempt}"})
        _write(_root(data) / draft_id / "draft.json", row)
    return confirm_dispatch(data, draft_id, operator_confirmed=True, scheduler=scheduler,
                            expected_review_digest=expected_review_digest)


def validate_dispatch(data: RepoData, draft_id: str, *, operator_reviewed: bool,
                      expected_review_digest: str | None = None) -> dict[str, Any]:
    """Explicit operator action: run untrusted task checks, but never enqueue provider work."""
    if not operator_reviewed:
        raise PermissionError("review commands before validating a draft")
    from .task_cli import validate_command_task

    with _locked(data):
        row = _read(data, draft_id)
        _check_review(row, expected_review_digest)
        if row["state"] != "draft":
            raise ValueError("only a draft may be validated")
        _verify_draft_snapshots(data, row)
        if not row["checks"] or not row["acceptance"].strip():
            raise ValueError("checks and an acceptance command are required")
        # A throwaway bundle: confirmation always builds and validates its own fresh one.
        scratch = _root(data) / "validation"
        scratch.mkdir(mode=0o700, exist_ok=True)
        bundle, _omitted = _fresh_bundle(data, row, None, scratch)
        try:
            row["validation"] = validate_command_task(bundle)
        finally:
            shutil.rmtree(bundle, ignore_errors=True)
        _write(_root(data) / draft_id / "draft.json", row)
        return _present(_read(data, draft_id))


def _drop_snapshots(directory: Path) -> None:
    for name in ("snapshot", "hidden"):
        shutil.rmtree(directory / name, ignore_errors=True)
    for name in ("snapshot_files.json", "hidden_files.json"):
        (directory / name).unlink(missing_ok=True)


def discard_dispatch(data: RepoData, draft_id: str) -> dict[str, Any]:
    with _locked(data):
        row = _read(data, draft_id)
        if row["state"] != "draft":
            raise ValueError("only drafts may be discarded")
        row.update(state="discarded", discarded_at=time.time())
        _write(_root(data) / draft_id / "draft.json", row)
        _drop_snapshots(_root(data) / draft_id)
        return _present(row)


def archive_dispatch(data: RepoData, draft_id: str) -> dict[str, Any]:
    """Operator action: delete a finished draft's snapshot copies (its record, run output and task bundle stay)."""
    _sync_states(data)
    with _locked(data):
        row = _read(data, draft_id)
        if row["state"] not in FINISHED_STATES:
            raise ValueError(f"only a finished, failed, interrupted, cancelled or discarded draft can be archived "
                             f"(state {row['state']})")
        row.update(state="archived", archived_from=row["state"], archived_at=time.time())
        _write(_root(data) / draft_id / "draft.json", row)
        _drop_snapshots(_root(data) / draft_id)
        return _present(row)


def prune_dispatch(data: RepoData, *, older_than_s: float = 30 * 86400.0, now: float | None = None) -> dict[str, Any]:
    """Operator action: delete archived and discarded drafts (and abandoned reservations) older than
    `older_than_s`, with their run output. Task bundles in the dispatch task pool are kept."""
    if isinstance(older_than_s, bool) or not isinstance(older_than_s, (int, float)) or older_than_s < 0:
        raise ValueError("older_than_s must be a nonnegative number")
    now = time.time() if now is None else now
    removed = []
    if not (data.root / "dispatch").is_dir():
        return {"removed": removed}
    with _locked(data):
        for directory in sorted(_root(data).glob("draft-*")):
            if not directory.is_dir() or directory.is_symlink():
                continue
            try:
                row = json.loads((directory / "draft.json").read_text())
            except (OSError, ValueError):
                row = None
            if row is None:
                stamp = directory.stat().st_mtime
            elif row.get("state") in ("archived", "discarded"):
                stamp = float(row.get("archived_at") or row.get("discarded_at") or row.get("created_at") or now)
            else:
                continue
            if now - stamp >= older_than_s:
                shutil.rmtree(directory, ignore_errors=True)
                removed.append(directory.name)
    return {"removed": removed}


# ── run-time links (the scheduler calls these) ────────────────────────────────────────────────


def _draft_at(draft_dir: Path) -> dict[str, Any]:
    path = Path(draft_dir) / "draft.json"
    if path.is_symlink() or not path.is_file():
        raise ValueError("the confirmed draft is missing")
    return json.loads(path.read_text())


def check_confirmed_payload(payload: Mapping[str, Any], *, cap_usd: float | None = None) -> dict[str, Any]:
    """The job is exactly the confirmed intent of an unchanged draft (enqueue and run time)."""
    row = _draft_at(Path(payload["draft_dir"]))
    if row.get("id") != payload.get("draft_id") or Path(payload["draft_dir"]).name != row.get("id"):
        raise PermissionError("the job names a different draft")
    if row.get("state") not in ("confirming", "queued"):
        raise PermissionError(f"the draft is {row.get('state')}, not confirmed")
    intent = row.get("confirmation") or {}
    if intent.get("payload") != dict(payload):
        raise PermissionError("the job's parameters differ from the confirmed draft")
    if cap_usd is not None and float(intent.get("cap_usd") or -1) != float(cap_usd):
        raise PermissionError("the job's cap differs from the confirmed budget")
    digest = review_digest(row)
    if not payload["review_digest"] == row.get("review_digest") == digest == intent.get("review_digest"):
        raise PermissionError("the draft changed after confirmation")
    if intent.get("bundle_digest") != payload["bundle_digest"]:
        raise PermissionError("the job's bundle digest differs from the confirmation")
    return row


def verify_dispatch_job(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Run-time check: the draft, the confirmation, the payload and the bundle bytes still agree."""
    row = check_confirmed_payload(payload)
    bundle = Path(payload["task_root"]) / payload["task_id"]
    if Path(str(row.get("bundle") or "")).resolve() != bundle.resolve() or bundle.is_symlink():
        raise PermissionError("the job's task bundle is not the confirmed one")
    if _bundle_digest(bundle) != payload["bundle_digest"]:
        raise PermissionError("the task bundle changed since confirmation")
    return row


# ── results ───────────────────────────────────────────────────────────────────────────────────


def _tail(raw: bytes) -> str:
    text = raw.decode("utf-8", "replace").strip().splitlines()
    clean = redact_capture({"text": (text[-1] if text else "")[:300]})
    return clean.value["text"] if clean.ok else ""


def _apply_check(repo: Path, base_commit: str | None, subdir: str, patch: Path) -> dict[str, Any]:
    """`git apply --check` against the base commit (a temporary index; nothing in the repository changes) and
    against the current working tree (read-only)."""
    out: dict[str, Any] = {}
    try:
        top = _git(repo, "rev-parse", "--show-toplevel")
        if top.returncode:
            return {"base_commit": {"ok": None, "detail": "not a git repository"},
                    "working_tree": {"ok": None, "detail": "not a git repository"}}
        root = Path(top.stdout.decode().strip())
        out["toplevel"] = str(root)
        directory = ["--directory", subdir] if subdir else []
        if base_commit:
            with tempfile.TemporaryDirectory(prefix="evoh-apply-check-") as tmp:
                env = {"GIT_INDEX_FILE": str(Path(tmp) / "index")}
                res = _git(root, "read-tree", base_commit, env=env)
                if res.returncode == 0:
                    res = _git(root, "apply", "--check", "--cached", *directory, str(patch), env=env)
                out["base_commit"] = {"ok": res.returncode == 0, "detail": _tail(res.stderr)}
        else:
            out["base_commit"] = {"ok": None, "detail": "no base commit (the start state was not a git checkout)"}
        res = _git(root, "apply", "--check", *directory, str(patch))
        out["working_tree"] = {"ok": res.returncode == 0, "detail": _tail(res.stderr)}
    except (OSError, subprocess.SubprocessError) as exc:
        out.setdefault("base_commit", {"ok": None, "detail": type(exc).__name__})
        out.setdefault("working_tree", {"ok": None, "detail": type(exc).__name__})
    return out


def _patch_view(row: Mapping[str, Any], run: Path, artifact: Mapping[str, Any]) -> dict[str, Any]:
    path = Path(str(artifact.get("path") or ""))
    view: dict[str, Any] = {"path": str(path), "task_id": artifact.get("task_id"), "run_id": artifact.get("run_id"),
                            "excluded_changes": list(artifact.get("excluded_changes") or [])}
    if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(run.resolve()):
        return {**view, "error": "patch file is missing or outside the run directory", "verified": False, "preview": ""}
    raw = path.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    recorded = artifact.get("sha256")
    verified = None if recorded is None else recorded == sha
    text = raw.decode("utf-8", "replace")
    preview = text[:PREVIEW_CHARS]
    clean = redact_capture({"text": preview})
    redacted = not clean.ok or clean.value.get("text") != preview
    preview = clean.value["text"] if clean.ok else ""
    snap = row.get("snapshot") or {}
    base = snap.get("base_commit")
    checks = _apply_check(Path(str(row.get("repo"))), base, str(snap.get("subdir") or ""), path) if verified is not False else {}
    uncommitted = snap.get("snapshot_commit") not in (None, base) or bool(snap.get("untracked_files"))

    def result(name: str) -> str:
        item = checks.get(name) or {}
        state = {True: "applies", False: "does NOT apply", None: "not checked"}[item.get("ok")]
        return state + (f" ({item['detail']})" if item.get("detail") else "")

    banner = [
        "# EvoH dispatch patch: review it before applying; EvoH never applies it.",
        f"# size: {len(raw)} bytes; sha256: {sha}",
        "# digest at run end: " + ("matches" if verified else "MISMATCH: the file changed after the run; do not apply"
                                   if verified is False else "not recorded"),
        f"# base commit: {base or '(none)'}" + ("; the start state also had uncommitted changes" if uncommitted else ""),
        *([f"# git apply --check: base commit {result('base_commit')}; working tree {result('working_tree')}"] if checks else []),
        "# preview: " + (f"TRUNCATED to {PREVIEW_CHARS} of {len(text)} characters" if len(text) > PREVIEW_CHARS else "complete")
        + ("; REDACTED: secret-like values are masked in this preview, the file is unchanged" if redacted else ""),
        *([f"# excluded from the patch (harness/EvoH files): {', '.join(str(c.get('path', c)) if isinstance(c, Mapping) else str(c) for c in view['excluded_changes'][:20])}"]
          if view["excluded_changes"] else []),
        f"# to apply: git -C {checks.get('toplevel') or row.get('repo')} apply "
        f"{'--directory ' + str(snap.get('subdir')) + ' ' if snap.get('subdir') else ''}{path}",
    ]
    return {**view, "size": len(raw), "sha256": sha, "recorded_sha256": recorded, "verified": verified,
            "truncated": len(text) > PREVIEW_CHARS, "redacted": redacted, "base_commit": base,
            "uncommitted_start_state": uncommitted, "apply_check": checks, "banner": "\n".join(banner),
            "preview": "\n".join(banner) + "\n\n" + preview}


def dispatch_results(data: RepoData) -> list[dict[str, Any]]:
    """Read bounded results and patch pointers. Applying them is always a separate human action."""
    from .daily_safety import redact_record

    queues: dict[str, list[dict[str, Any]]] = {}
    out = []
    for row in list_drafts(data):
        directory = data.root / "dispatch" / row["id"]
        payload = (row.get("confirmation") or {}).get("payload") or {}
        run = Path(payload.get("out_dir") or directory / "run")
        result = {k: row.get(k) for k in ("id", "state", "budget_usd", "job", "validation", "reason")}
        result["result_applied"] = False
        key = str(row.get("scheduler_root") or _scheduler_root(data))
        if key not in queues:
            queues[key] = _scheduler_jobs(data, row) or []
        scheduled = _job_for(row, queues[key])
        if scheduled is not None:
            result.update(spend=scheduled.get("spent_usd"), scheduler_job=scheduled.get("id"),
                          scheduler_state=scheduled.get("state"), scheduler_reason=scheduled.get("reason"))
        report = run / "stream_report.json"
        if report.is_file() and not report.is_symlink():
            doc = json.loads(report.read_text())
            state = "interrupted" if doc.get("interrupted") else "partial" if doc.get("partial") else "failed" if doc.get("errors") else "completed"
            result.update(state=state if row.get("state") in ACTIVE_STATES else row["state"], run_state=state,
                          report=str(report), spend=doc.get("spent_usd", doc.get("ledger")) if scheduled is None else result.get("spend"),
                          partial=bool(doc.get("partial")), interrupted=bool(doc.get("interrupted")), errors=doc.get("errors") or [])
        recorded = (scheduled or {}).get("result") or {}
        delivery_path = run / "dispatch_result.json"
        delivery = recorded if recorded.get("selected_artifacts") is not None else (
            json.loads(delivery_path.read_text()) if delivery_path.is_file() and not delivery_path.is_symlink() else None)
        if delivery is not None:
            artifacts = [a for a in delivery.get("selected_artifacts", []) if isinstance(a, Mapping)]
            patches = [_patch_view(row, run, a) for a in artifacts if a.get("kind") == "diff"]
            reports = [a for a in artifacts if a.get("kind") == "report"]
            result.update(execution_failed=bool(delivery.get("execution_failed")),
                          failed_task_ids=delivery.get("failed_task_ids", []),
                          selected_artifacts=artifacts, patches=[p for p in patches],
                          reports=[a["path"] for a in reports],
                          excluded_changes=[c for p in patches for c in p.get("excluded_changes", [])],
                          diff_preview=patches[0]["preview"] if patches else "",
                          report_preview=_report_preview(run, reports[0]) if reports else "")
            if delivery.get("execution_failed") and row.get("state") in ACTIVE_STATES:
                result["state"] = "failed"
        elif report.is_file():
            result.update(_selected_delivery(run, row))
        out.append(result)
    return [redact_record(r) for r in out]


def _report_preview(run: Path, artifact: Mapping[str, Any]) -> str:
    path = Path(str(artifact.get("path") or ""))
    if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(run.resolve()):
        return ""
    return path.read_text(errors="replace")[:PREVIEW_CHARS]


def validate_session_task(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """Evidence-computing recommendation hook; never dispatched by the model tool."""
    from .session_tasks import validate_session_task as validate
    return validate(*args, **kwargs)


def _selected_delivery(run: Path, draft: Mapping[str, Any]) -> dict[str, Any]:
    """Offer only the selected run, not hidden patches or losing search candidates (runs without a result record)."""
    from .daily_safety import redact_record

    task_id = Path(str(draft.get("bundle") or "")).name
    patches: list[str] = []
    reports: list[str] = []
    preview = ""
    for path in sorted(run.glob("blocks/*/staging/*.json"))[-100:]:
        if path.is_symlink():
            continue
        staged = json.loads(path.read_text())
        if staged.get("task_id") != task_id:
            continue
        selected = (staged.get("telemetry") or {}).get("selected_label")
        entry = next((e for e in staged.get("registry_entries") or []
                      if (e.get("metadata") or {}).get("label") == selected), None)
        if entry is None:
            continue
        run_id = str(entry.get("run_id") or "")
        if not run_id or "/" in run_id or ".." in run_id:
            continue
        for file in run.glob(f"blocks/*/work/*/attempt-*/h2/runs/{run_id}/deliverable.diff"):
            if file.is_symlink() or not file.resolve().is_relative_to(run.resolve()):
                continue
            patches.append(str(file))
            preview = file.read_text()[:PREVIEW_CHARS]
        for file in run.glob(f"blocks/*/work/*/attempt-*/h2/runs/{run_id}/EVOH_REPORT.md"):
            if file.is_file() and not file.is_symlink():
                reports.append(str(file))
    return redact_record({"patches": patches[-1:], "reports": reports[-1:], "diff_preview": preview,
                          "delivery_scope": "selected_run_only", "digest_verified": None})

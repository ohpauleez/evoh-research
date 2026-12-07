"""One-off cleanup of EvoH study directories (copied unchanged from `work/evoh-a-pilot/archive_cleanup.py`).

This script is a provenance record, not part of the harness. For the P-track it was applied once
(2026-12-06) to the calibration studies and the new task bundles with:

    python3 work/evoh-p-track/archive_cleanup.py --apply --strip-task-git --workers 6 \
        --tasks-dir work/evoh-p-track/tasks \
        --root work/evoh-p-track/studies/calibration-1 \
        --root work/evoh-p-track/studies/calibration-fault \
        --root work/evoh-p-track/studies/calibration-logprof-low

It was applied a second time (2026-12-06, after Phase 4) to `studies/experience`, `studies/rqa1` and
`studies/rqa2` with the same flags (without `--strip-task-git`), after `archive_flawed_runs.py`
prepared the moved learning-arm runs. (The pilot application, 2026-12-05, is recorded in the original.) Each study root holds the resulting
`ARCHIVE.json`; each run directory holds a `workspace_reconstruction.json`. The harness reads the archived
forms through `core/artifacts.py`.

A live study leaves bulky, partly sensitive by-products next to its evidence:

- `ws/<tag>/` executor workspaces (full checkouts with a nested `.git`) and `ws/<tag>.m2/` Maven repos;
- OpenCode private state roots (`ws/<tag>.state/`, `gateway_state/`, `role_gateway/state/` ...) holding a
  package `cache/`, an `opencode.db` that contains the seeded provider **credential**, a `server.log`
  with the private server password, and raw provider `captures/`;
- `episode/replay_rules.json` fixtures;
- `gateway_state` symlinks with absolute targets.

`archive_study` keeps every piece of evidence and drops only what can be rebuilt or must not be kept:

1. For each executor workspace it writes an exact, binary-safe `workspace.patch` (the recorded
   `deliverable.diff` is kept untouched: it is what the loop saw) and **verifies** that the task start
   state plus the patch reproduces the workspace tree before the workspace is deleted. A workspace whose
   check fails is kept and reported.
2. Workspace-tag collisions (two runs that wrote the same `ws/<tag>`) are detected; only the run that
   wrote last owns the workspace and state, and the others are marked `overwritten`.
3. State roots are archived in place: session tables exported to `session-export.jsonl.xz` (never the
   credential, account or catalog tables), `opencode.db*` and `cache/` deleted, captures and capture
   bodies xz-compressed (verified by round trip), server passwords redacted. An owner run's state root
   replaces its `gateway_state` symlink.
4. `replay_rules.json` files are xz-compressed (verified by round trip).
5. A secret scan runs over what remains, and `ARCHIVE.json` records every action.

`--strip-task-git` drops each task bundle's nested single-commit `.git`; the harness recreates an
equivalent `base` commit when it copies the workspace (`signals.copy_workspace`).

Standard library only. Dry run unless `--apply`.
"""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
import hashlib
import json
import lzma
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time
from typing import Any, Iterable

XZ = ".xz"
ARCHIVE_SCHEMA = "evoh.study_archive/v1"
RECONSTRUCTION_FILE = "workspace_reconstruction.json"
WORKSPACE_PATCH = "workspace.patch"

# Paths the launcher never includes in a deliverable (harness-injected or build output).
_TREE_SKIP_DIRS = frozenset({".git", "target", ".opencode", "scripts", "__pycache__"})
_TREE_SKIP_FILES = frozenset({"AGENTS.md"})
_DIFF_EXCLUDES = (":(exclude)AGENTS.md", ":(exclude).opencode", ":(exclude)scripts")

# Session tables worth keeping; everything else (credential, account*, kv catalog, space) is dropped.
_EXPORT_TABLES = (
    "project",
    "worktree",
    "session_v2",
    "session_message",
    "session_part",
    "instruction_blob",
    "instruction_state",
)
_SECRET_RE = re.compile(
    r"gh[opusr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9]{20,}"
    r"|Bearer [A-Za-z0-9._\-]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY-----"
)
_SERVER_PASSWORD_RE = re.compile(r"(server password\s+)\S+")
_UNREDACTED_PASSWORD_RE = re.compile(r"server password\s+(?!<redacted>)\S+")
_WS_TAG_RE = re.compile(r"^w[0-9a-f]{10}$")


# --------------------------------------------------------------------------------------------------
# Readers (plain or .xz)
# --------------------------------------------------------------------------------------------------


def resolve_artifact(path: Path) -> Path | None:
    """`path` if it exists, else `path.xz` if that exists, else None."""
    p = Path(path)
    if p.exists():
        return p
    xz = p.with_name(p.name + XZ)
    return xz if xz.exists() else None


def read_artifact_bytes(path: Path) -> bytes:
    """Decompressed bytes of `path` or of its `.xz` form. Raises FileNotFoundError if neither exists."""
    found = resolve_artifact(path)
    if found is None:
        raise FileNotFoundError(str(path))
    raw = found.read_bytes()
    return lzma.decompress(raw) if found.name.endswith(XZ) else raw


def read_artifact_text(path: Path) -> str:
    """UTF-8 text of `path` or of its `.xz` form (decoding errors replaced)."""
    return read_artifact_bytes(path).decode("utf-8", errors="replace")


def iter_capture_files(root: Path) -> list[Path]:
    """Every `gateway-captures.jsonl` under `root`, plain or archived, following a `gateway_state` link."""
    roots = [Path(root)]
    link = Path(root) / "gateway_state"
    if link.is_symlink() and link.exists():
        roots.append(link.resolve())
    found: dict[Path, Path] = {}
    for r in roots:
        for pattern in ("gateway-captures.jsonl", "gateway-captures.jsonl" + XZ):
            for p in sorted(r.rglob(pattern)):
                found.setdefault(p.resolve(), p)
    return list(found.values())


def capture_logical_path(p: Path) -> Path:
    """The plain-name path of a capture file (strip `.xz`), for use with `read_artifact_text`."""
    return p.with_name(p.name[: -len(XZ)]) if p.name.endswith(XZ) else p


# --------------------------------------------------------------------------------------------------
# Workspace patches and reconstruction
# --------------------------------------------------------------------------------------------------


def workspace_tree(root: Path) -> dict[str, str]:
    """rel path -> sha256 for every deliverable-relevant regular file (skips harness/build dirs)."""
    out: dict[str, str] = {}
    root = Path(root)
    for dp, dns, fns in os.walk(root):
        dns[:] = sorted(d for d in dns if d not in _TREE_SKIP_DIRS)
        for fn in fns:
            p = Path(dp) / fn
            rel = p.relative_to(root).as_posix()
            if rel in _TREE_SKIP_FILES or p.is_symlink() or not p.is_file():
                continue
            out[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def exact_workspace_patch(workspace: Path) -> str:
    """Binary-safe `git diff` of a launcher workspace against its `base` commit, untracked files included.

    Mirrors the launcher's deliverable diff (same untracked-file rule and excludes) but never strips
    the output, so the last hunk stays applicable.
    """
    ws = str(workspace)
    listed = subprocess.run(
        ["git", "-C", ws, "ls-files", "--others", "--exclude-standard", "-z"], capture_output=True, text=True
    )
    untracked = [
        p
        for p in listed.stdout.split("\0")
        if p and p != "AGENTS.md" and not p.startswith((".opencode/", "scripts/")) and "target" not in Path(p).parts
    ]
    if untracked:
        subprocess.run(["git", "-C", ws, "add", "-N", "--", *untracked], capture_output=True, check=True)
    proc = subprocess.run(
        ["git", "-C", ws, "diff", "--binary", "--no-color", "--", ".", *_DIFF_EXCLUDES],
        capture_output=True,
        check=True,
    )
    return proc.stdout.decode("utf-8", errors="surrogateescape")


def copy_start_state(task_workspace: Path, dest: Path) -> Path:
    """Copy a task's start state (no `.git`, no build output) to `dest`."""
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(task_workspace, dest, symlinks=True, ignore=shutil.ignore_patterns(*_TREE_SKIP_DIRS))
    return dest


def apply_patch_text(workspace: Path, patch_text: str) -> tuple[bool, str]:
    """`git apply` a patch inside `workspace` (which need not be a repository). Returns (ok, stderr)."""
    if not patch_text.strip():
        return True, ""
    with tempfile.NamedTemporaryFile("wb", suffix=".patch", delete=False) as fh:
        data = patch_text.encode("utf-8", errors="surrogateescape")
        fh.write(data if data.endswith(b"\n") else data + b"\n")
        name = fh.name
    try:
        proc = subprocess.run(
            ["git", "apply", "--binary", "--whitespace=nowarn", name], cwd=workspace, capture_output=True, text=True
        )
        return proc.returncode == 0, proc.stderr[:500]
    finally:
        os.unlink(name)


def materialize_run_workspace(run_dir: Path, task_workspace: Path, dest: Path) -> Path:
    """Rebuild a recorded run's workspace: task start state + `workspace.patch` (else `deliverable.diff`).

    Raises ValueError when no applicable patch exists.
    """
    run_dir = Path(run_dir)
    copy_start_state(Path(task_workspace), Path(dest))
    patch_file = run_dir / WORKSPACE_PATCH
    if patch_file.is_file():
        text = patch_file.read_text(encoding="utf-8", errors="surrogateescape")
    else:
        text = (run_dir / "deliverable.diff").read_text(encoding="utf-8", errors="replace")
        if text.startswith("(no code diff produced)"):
            text = ""
    ok, err = apply_patch_text(Path(dest), text)
    if not ok:
        raise ValueError(f"cannot rebuild workspace for {run_dir.name}: {err}")
    return Path(dest)


def _normalized_diff(text: str) -> list[str]:
    lines = [ln.rstrip() for ln in text.splitlines()]
    while lines and not lines[-1]:
        lines.pop()
    return lines


# --------------------------------------------------------------------------------------------------
# State roots
# --------------------------------------------------------------------------------------------------


def is_state_root(d: Path) -> bool:
    """An OpenCode private state root written by `OpenCodeGatewayService`."""
    return (d / "data" / "opencode").is_dir() or (d / "cache" / "opencode").is_dir() or (
        (d / "config" / "opencode").is_dir() and (d / "captures").is_dir()
    )


def export_session_tables(db_path: Path, dest: Path) -> dict[str, int]:
    """Export the session tables of an OpenCode DB to xz JSONL (never credentials or accounts)."""
    counts: dict[str, int] = {}
    con = sqlite3.connect(f"file:{db_path}?mode=ro&immutable=1", uri=True)
    try:
        present = {r[0] for r in con.execute("select name from sqlite_master where type='table'")}
        lines: list[str] = []
        for table in _EXPORT_TABLES:
            if table not in present:
                continue
            cur = con.execute(f'select * from "{table}"')
            cols = [c[0] for c in cur.description]
            n = 0
            for row in cur:
                lines.append(json.dumps({"table": table, "row": dict(zip(cols, row))}, default=str))
                n += 1
            counts[table] = n
    finally:
        con.close()
    data = ("\n".join(lines) + ("\n" if lines else "")).encode("utf-8")
    dest.write_bytes(lzma.compress(data, preset=6))
    return counts


def _compress_one(path_str: str) -> tuple[str, int, int, str]:
    """Worker: xz-compress `path` to `path.xz`, verify the round trip, delete the original."""
    p = Path(path_str)
    raw = p.read_bytes()
    preset = 9 if len(raw) > 8 * 1024 * 1024 else 6
    packed = lzma.compress(raw, preset=preset)
    if lzma.decompress(packed) != raw:
        return path_str, len(raw), 0, "roundtrip_mismatch"
    out = p.with_name(p.name + XZ)
    out.write_bytes(packed)
    if hashlib.sha256(lzma.decompress(out.read_bytes())).digest() != hashlib.sha256(raw).digest():
        out.unlink()
        return path_str, len(raw), 0, "written_mismatch"
    p.unlink()
    return path_str, len(raw), len(packed), ""


def compress_files(paths: Iterable[Path], *, workers: int = 4) -> dict[str, Any]:
    """xz-compress files in parallel with verified round trips. Returns totals and failures."""
    todo = [str(p) for p in paths if p.is_file() and not p.name.endswith(XZ)]
    before = after = 0
    failures: list[dict[str, str]] = []
    if not todo:
        return {"files": 0, "bytes_before": 0, "bytes_after": 0, "failures": []}
    with ProcessPoolExecutor(max_workers=max(1, workers)) as pool:
        for path_str, b, a, err in pool.map(_compress_one, todo, chunksize=4):
            before += b
            after += a
            if err:
                failures.append({"path": path_str, "error": err})
    return {"files": len(todo), "bytes_before": before, "bytes_after": after, "failures": failures}


def _remove_empty_dirs(root: Path) -> None:
    for dp, _dns, _fns in os.walk(root, topdown=False):  # children before parents
        d = Path(dp)
        if d != root and d.is_dir() and not any(d.iterdir()):
            d.rmdir()


def archive_state_root(state: Path) -> dict[str, Any]:
    """Archive one state root in place (captures are compressed later, in one parallel batch)."""
    rec: dict[str, Any] = {"state_root": str(state)}
    db_dir = state / "data" / "opencode"
    db = db_dir / "opencode.db"
    if db.is_file():
        try:
            rec["session_export"] = export_session_tables(db, db_dir / "session-export.jsonl.xz")
        except sqlite3.Error as exc:
            rec["session_export_error"] = str(exc)
    for f in sorted(db_dir.glob("opencode.db*")) if db_dir.is_dir() else ():
        f.unlink()
    cache = state / "cache"
    if cache.is_dir():
        shutil.rmtree(cache)
    log = state / "server.log"
    if log.is_file():
        text = log.read_text(encoding="utf-8", errors="replace")
        red = _SERVER_PASSWORD_RE.sub(r"\1<redacted>", text)
        if red != text:
            log.write_text(red, encoding="utf-8")
            rec["redacted_server_password"] = True
    _remove_empty_dirs(state)
    return rec


# --------------------------------------------------------------------------------------------------
# Study archive
# --------------------------------------------------------------------------------------------------


@dataclass
class ArchiveReport:
    root: str
    dry_run: bool
    bytes_before: int = 0
    bytes_after: int = 0
    runs: list[dict[str, Any]] = field(default_factory=list)
    state_roots: list[dict[str, Any]] = field(default_factory=list)
    compression: dict[str, Any] = field(default_factory=dict)
    kept_workspaces: list[str] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)
    secret_hits: list[str] = field(default_factory=list)
    leftover_symlinks: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"schema": ARCHIVE_SCHEMA, **self.__dict__}


def _tree_bytes(root: Path) -> int:
    total = 0
    for dp, _dns, fns in os.walk(root):
        for fn in fns:
            p = Path(dp) / fn
            if not p.is_symlink():
                try:
                    total += p.stat().st_size
                except OSError:
                    pass
    return total


def _task_workspace_for(run_id: str, tasks_dir: Path) -> Path | None:
    best: Path | None = None
    for d in tasks_dir.iterdir() if tasks_dir.is_dir() else ():
        if d.is_dir() and (run_id == d.name or run_id.startswith(d.name + "-")) and (d / "workspace").is_dir():
            if best is None or len(d.name) > len(best.name):
                best = d
    return best / "workspace" if best is not None else None


def _opt_path(raw: Any) -> Path | None:
    # Path("") is Path("."), which would alias the working directory; treat it as absent.
    return Path(str(raw)) if raw else None


def _discover_runs(root: Path) -> list[dict[str, Any]]:
    runs = []
    for env in sorted(root.rglob("executor_env.json")):
        meta = json.loads(env.read_text(encoding="utf-8"))
        runs.append(
            {
                "run_dir": env.parent,
                "run_id": str(meta.get("run_id") or env.parent.name),
                "workspace": _opt_path(meta.get("workspace_dir")),
                "m2": _opt_path(meta.get("maven_local_repo")),
                "written": env.stat().st_mtime_ns,
            }
        )
    return runs


def _assign_owners(runs: list[dict[str, Any]]) -> None:
    """The last run to write a workspace tag owns it; earlier runs with that tag were overwritten."""
    by_ws: dict[str, list[dict[str, Any]]] = {}
    for r in runs:
        by_ws.setdefault(str(r["workspace"]), []).append(r)
    for group in by_ws.values():
        group.sort(key=lambda r: (r["written"], str(r["run_dir"])))
        owner = group[-1]
        for r in group:
            r["owner"] = r is owner
            r["owner_run_dir"] = owner["run_dir"]


def _reconstruct_run(r: dict[str, Any], root: Path, tasks_dir: Path, dry_run: bool) -> dict[str, Any]:
    run_dir: Path = r["run_dir"]
    rel = run_dir.relative_to(root).as_posix()
    rec: dict[str, Any] = {"schema": "evoh.workspace_reconstruction/v1", "run_dir": rel, "run_id": r["run_id"]}
    task_ws = _task_workspace_for(r["run_id"], tasks_dir)
    rec["task_workspace"] = str(task_ws.relative_to(tasks_dir.parent)) if task_ws else None
    deliverable = (run_dir / "deliverable.diff").read_text(encoding="utf-8", errors="replace")
    no_diff = deliverable.startswith("(no code diff produced)")
    if task_ws is not None:
        with tempfile.TemporaryDirectory(prefix="evoh-arch-") as td:
            dst = copy_start_state(task_ws, Path(td) / "w")
            ok, err = apply_patch_text(dst, "" if no_diff else deliverable)
            rec["deliverable_diff_applies"] = ok
            if err:
                rec["deliverable_diff_error"] = err.strip()
    ws: Path | None = r["workspace"]
    if not r["owner"]:
        rec["workspace"] = "overwritten"
        rec["overwritten_by"] = r["owner_run_dir"].relative_to(root).as_posix()
        rec["gateway_state"] = "overwritten"
        rec["verified"] = False
        return rec
    if ws is None or not ws.is_dir():
        rec["workspace"] = "missing"
        rec["verified"] = False
        return rec
    if task_ws is None:
        rec["workspace"] = "kept_no_task_bundle"
        rec["verified"] = False
        return rec
    patch = exact_workspace_patch(ws)
    with tempfile.TemporaryDirectory(prefix="evoh-arch-") as td:
        dst = copy_start_state(task_ws, Path(td) / "w")
        ok, err = apply_patch_text(dst, patch)
        equal = ok and workspace_tree(dst) == workspace_tree(ws)
    rec["workspace"] = "patch"
    rec["verified"] = bool(equal)
    rec["patch_sha256"] = hashlib.sha256(patch.encode("utf-8", errors="surrogateescape")).hexdigest()
    rec["deliverable_matches_patch"] = (no_diff and not patch.strip()) or (
        _normalized_diff(deliverable) == _normalized_diff(patch)
    )
    if not equal:
        rec["verify_error"] = err.strip() or "tree_mismatch"
    if not dry_run and equal:
        (run_dir / WORKSPACE_PATCH).write_text(patch, encoding="utf-8", errors="surrogateescape")
    return rec


def _flatten_gateway_state(r: dict[str, Any], dry_run: bool) -> str:
    link: Path = r["run_dir"] / "gateway_state"
    if not link.is_symlink():
        return "real_dir" if link.is_dir() else "absent"
    if dry_run:
        return "would_flatten" if r["owner"] else "would_drop_link"
    target = link.resolve()
    link.unlink()
    if r["owner"] and target.is_dir():
        shutil.move(str(target), str(link))
        return "flattened"
    return "link_dropped"


def scan_for_secrets(root: Path, *, max_bytes: int = 64 * 1024 * 1024) -> list[str]:
    """Paths (relative to root) whose text, or xz-decompressed text, matches a credential pattern."""
    hits: list[str] = []
    for dp, _dns, fns in os.walk(root):
        for fn in fns:
            p = Path(dp) / fn
            if p.is_symlink():
                continue
            try:
                raw = p.read_bytes()
                if fn.endswith(XZ):
                    raw = lzma.decompress(raw)
            except (OSError, lzma.LZMAError):
                continue
            text = raw[:max_bytes].decode("utf-8", errors="ignore")
            if _SECRET_RE.search(text) or _UNREDACTED_PASSWORD_RE.search(text):
                hits.append(p.relative_to(root).as_posix())
    return hits


def archive_study(root: Path, *, tasks_dir: Path, dry_run: bool = True, workers: int = 4) -> ArchiveReport:
    """Archive a study directory in place. See the module docstring for the guarantees.

    `tasks_dir` holds the task bundles (`<task_id>/workspace`) the runs started from.
    """
    root = Path(root).resolve()
    tasks_dir = Path(tasks_dir).resolve()
    rep = ArchiveReport(root=str(root), dry_run=dry_run, bytes_before=_tree_bytes(root))

    # 1. Runs: reconstruction records and verified patches (before anything is deleted). The owner's
    #    state root replaces its `gateway_state` link whether or not its workspace verified: the state
    #    is evidence in its own right. Non-owners drop a link that points at another run's state.
    runs = _discover_runs(root)
    _assign_owners(runs)
    for r in runs:
        rec = _reconstruct_run(r, root, tasks_dir, dry_run)
        rec["gateway_state_action"] = _flatten_gateway_state(r, dry_run)
        if not dry_run:
            (r["run_dir"] / RECONSTRUCTION_FILE).write_text(json.dumps(rec, indent=1) + "\n", encoding="utf-8")
        rep.runs.append(rec)

    # 2. Workspaces and Maven repos: delete only those whose owner run verified.
    for r, rec in zip(runs, rep.runs):
        if not r["owner"] or r["workspace"] is None:
            continue
        if rec.get("verified"):
            for p in (r["workspace"], r["m2"]):
                if p is not None and p.is_dir() and root in p.parents:
                    rep.deleted.append(p.relative_to(root).as_posix())
                    if not dry_run:
                        shutil.rmtree(p)

    # 3. State roots (including those just moved under run dirs), archived in place.
    state_roots = sorted({Path(dp) for dp, _d, _f in os.walk(root) if is_state_root(Path(dp))}, key=str)
    for s in state_roots:
        if dry_run:
            rep.state_roots.append({"state_root": s.relative_to(root).as_posix(), "would_archive": True})
        else:
            rec = archive_state_root(s)
            rec["state_root"] = s.relative_to(root).as_posix()
            rep.state_roots.append(rec)

    # 4. Orphan Maven repos left in ws/ dirs, then report any workspace still present.
    for ws_dir in sorted(p for p in root.rglob("ws") if p.is_dir()):
        for child in sorted(ws_dir.iterdir()):
            name = child.name
            if name.endswith(".m2") and _WS_TAG_RE.match(name[:-3]) and child.is_dir():
                rep.deleted.append(child.relative_to(root).as_posix())
                if not dry_run:
                    shutil.rmtree(child)
            elif _WS_TAG_RE.match(name) and child.is_dir() and child.relative_to(root).as_posix() not in rep.deleted:
                rep.kept_workspaces.append(child.relative_to(root).as_posix())
        if not dry_run and ws_dir.is_dir() and not any(ws_dir.iterdir()):
            ws_dir.rmdir()

    # 5. Compress captures, capture bodies and replay fixtures in one verified batch.
    if not dry_run:
        big = [p for p in root.rglob("gateway-captures.jsonl")]
        big += [p for p in root.rglob("*") if p.is_file() and p.parent.name == "bodies" and p.parent.parent.name == "captures"]
        big += [p for p in root.rglob("replay_rules.json")]
        rep.compression = compress_files(big, workers=workers)

    rep.leftover_symlinks = sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_symlink())
    if not dry_run:
        rep.secret_hits = scan_for_secrets(root)
    rep.bytes_after = _tree_bytes(root)
    if not dry_run:
        (root / "ARCHIVE.json").write_text(json.dumps(rep.to_dict(), indent=1, default=str) + "\n", encoding="utf-8")
    return rep


def strip_task_bundle_git(tasks_dir: Path, *, dry_run: bool = True) -> list[dict[str, Any]]:
    """Drop the nested `.git` of task bundle workspaces when it holds exactly one clean `base` commit.

    The launcher re-creates an equivalent base repository on copy (`signals.copy_workspace`).
    """
    out: list[dict[str, Any]] = []
    for ws in sorted(Path(tasks_dir).glob("*/workspace")):
        git = ws / ".git"
        if not git.is_dir():
            continue
        log = subprocess.run(["git", "-C", str(ws), "log", "--format=%s"], capture_output=True, text=True)
        status = subprocess.run(["git", "-C", str(ws), "status", "--porcelain"], capture_output=True, text=True)
        subjects = log.stdout.split()
        ok = log.returncode == 0 and subjects == ["base"] and status.stdout.strip() == ""
        out.append({"workspace": str(ws), "single_clean_base_commit": ok, "removed": ok and not dry_run})
        if ok and not dry_run:
            shutil.rmtree(git)
    return out


def main_summary(rep: ArchiveReport) -> dict[str, Any]:
    """Compact summary for the CLI."""
    verified = sum(1 for r in rep.runs if r.get("verified"))
    return {
        "root": rep.root,
        "dry_run": rep.dry_run,
        "runs": len(rep.runs),
        "verified_workspaces": verified,
        "overwritten": sum(1 for r in rep.runs if r.get("workspace") == "overwritten"),
        "deliverable_diff_not_applicable": [r["run_dir"] for r in rep.runs if r.get("deliverable_diff_applies") is False],
        "unverified_owners": [r["run_dir"] for r in rep.runs if r.get("workspace") not in ("overwritten",) and not r.get("verified")],
        "state_roots": len(rep.state_roots),
        "kept_workspaces": rep.kept_workspaces,
        "deleted": len(rep.deleted),
        "compression": {k: v for k, v in rep.compression.items() if k != "failures"} | {"failures": len(rep.compression.get("failures", []))},
        "bytes_before_mb": round(rep.bytes_before / 1e6, 1),
        "bytes_after_mb": round(rep.bytes_after / 1e6, 1),
        "secret_hits": rep.secret_hits,
        "leftover_symlinks": rep.leftover_symlinks[:10],
        "elapsed_note": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", action="append", required=True, help="Study directory (repeatable)")
    ap.add_argument("--tasks-dir", required=True, help="Task bundles the runs started from")
    ap.add_argument("--strip-task-git", action="store_true", help="Drop single-commit .git dirs of task bundles")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--apply", action="store_true", help="Actually modify files (default: dry run)")
    args = ap.parse_args(argv)
    out: dict[str, Any] = {}
    for root in args.root:
        rep = archive_study(Path(root), tasks_dir=Path(args.tasks_dir), dry_run=not args.apply, workers=args.workers)
        out[root] = main_summary(rep)
    if args.strip_task_git:
        out["task_bundle_git"] = strip_task_bundle_git(Path(args.tasks_dir), dry_run=not args.apply)
    print(json.dumps(out, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

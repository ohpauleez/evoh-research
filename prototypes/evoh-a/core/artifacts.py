"""Readers for archived study records.

Archived studies (see `work/evoh-a-pilot/archive_cleanup.py`) keep large artifacts xz-compressed
(`gateway-captures.jsonl.xz`, capture `bodies/*.txt.xz`, `replay_rules.json.xz`) and no longer keep
executor workspaces: each run directory holds a `workspace.patch` against its task's start state
instead. These helpers read either form, so the same code works on live and archived studies.
"""
from __future__ import annotations

import lzma
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

XZ = ".xz"
WORKSPACE_PATCH = "workspace.patch"

# Directories a deliverable never includes (harness-injected or build output).
_START_STATE_SKIP = (".git", "target", ".opencode", "scripts", "__pycache__")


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
    """Every `gateway-captures.jsonl[.xz]` under `root`, following a symlinked `gateway_state`."""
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


def apply_patch_text(workspace: Path, patch_text: str) -> tuple[bool, str]:
    """`git apply` a patch inside `workspace` (which need not be a repository). Returns (ok, stderr)."""
    if not patch_text.strip():
        return True, ""
    data = patch_text.encode("utf-8", errors="surrogateescape")
    with tempfile.NamedTemporaryFile("wb", suffix=".patch", delete=False) as fh:
        fh.write(data if data.endswith(b"\n") else data + b"\n")
        name = fh.name
    # Inside an enclosing git repository, `git apply` resolves paths against that repository's root and
    # silently skips every file outside the current directory (exit 0). Stop discovery at `workspace`.
    env = {**os.environ, "GIT_CEILING_DIRECTORIES": str(Path(workspace).resolve().parent)}
    env.pop("GIT_DIR", None)
    env.pop("GIT_WORK_TREE", None)
    try:
        proc = subprocess.run(
            ["git", "apply", "--binary", "--whitespace=nowarn", name], cwd=workspace, capture_output=True, text=True, env=env
        )
        return proc.returncode == 0, proc.stderr[:500]
    finally:
        os.unlink(name)


def materialize_run_workspace(run_dir: Path, task_workspace: Path, dest: Path) -> Path:
    """Rebuild a recorded run's workspace in `dest`: task start state + `workspace.patch`.

    Falls back to the recorded `deliverable.diff` for runs without a `workspace.patch` (runs whose
    workspace was overwritten before archiving). Raises ValueError when the patch does not apply.
    """
    run_dir, dest = Path(run_dir), Path(dest)
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(task_workspace, dest, symlinks=True, ignore=shutil.ignore_patterns(*_START_STATE_SKIP))
    patch_file = run_dir / WORKSPACE_PATCH
    if patch_file.is_file():
        text = patch_file.read_text(encoding="utf-8", errors="surrogateescape")
    else:
        text = (run_dir / "deliverable.diff").read_text(encoding="utf-8", errors="replace")
        if text.startswith("(no code diff produced)"):
            text = ""
    ok, err = apply_patch_text(dest, text)
    if not ok:
        raise ValueError(f"cannot rebuild workspace for {run_dir.name}: {err}")
    return dest

"""One-off: prepare the moved, flawed learning-arm runs of the experience study for archiving (2026-12-06).

A provenance record, not part of the harness. Applied once, before `archive_cleanup.py`, with:

    python3 work/evoh-p-track/archive_flawed_runs.py --apply \
        work/evoh-p-track/studies/experience/flawed-relative-store-path work/evoh-p-track/tasks

Why: these runs were moved into `flawed-relative-store-path/` after they ran (see its README),
so their `executor_env.json` still records workspace and state paths under `experience/runs/`, which
the re-run reused. `archive_cleanup.py` would therefore treat them as overwritten and keep their real
(moved) workspaces unverified. For each run this script:

1. rebuilds the run's candidate from the task start state + its `workspace.patch` and compares it
   with the moved workspace (`<task out>/ws/<tag>`); only on an exact match are the workspace and its
   Maven repository deleted;
2. replaces the run's `gateway_state` symlink (which points at the re-run's state) with the run's own
   moved state root, which `archive_cleanup.py` then archives in place;
3. writes `flawed_run_reconstruction.json` in the run directory.

The recorded `executor_env.json` is never edited. Dry run unless `--apply`.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from archive_cleanup import copy_start_state, apply_patch_text, workspace_tree  # noqa: E402


def task_workspace(run_id: str, tasks_dir: Path) -> Path | None:
    best = None
    for d in tasks_dir.iterdir():
        if d.is_dir() and run_id.startswith(d.name + "-") and (d / "workspace").is_dir():
            if best is None or len(d.name) > len(best.name):
                best = d
    return best / "workspace" if best else None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("root", type=Path)
    ap.add_argument("tasks_dir", type=Path)
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args(argv)
    counts = {"runs": 0, "verified": 0, "deleted_workspaces": 0, "state_moved": 0, "problems": []}
    for env_path in sorted(a.root.rglob("executor_env.json")):
        run_dir = env_path.parent
        env = json.loads(env_path.read_text(encoding="utf-8"))
        tag = Path(env["workspace_dir"]).name
        task_out = run_dir.parent.parent  # <task out>/runs/<run_id>
        ws, m2, state = task_out / "ws" / tag, task_out / "ws" / f"{tag}.m2", task_out / "ws" / f"{tag}.state"
        counts["runs"] += 1
        rec = {"run_id": run_dir.name, "moved_workspace": str(ws.relative_to(a.root)), "verified": False}
        tw = task_workspace(run_dir.name, a.tasks_dir)
        patch = (run_dir / "workspace.patch").read_text(encoding="utf-8", errors="surrogateescape") if (run_dir / "workspace.patch").is_file() else None
        if ws.is_dir() and tw is not None and patch is not None:
            with tempfile.TemporaryDirectory(prefix="evoh-flawed-") as td:
                dst = copy_start_state(tw, Path(td) / "w")
                ok, err = apply_patch_text(dst, patch)
                rec["verified"] = bool(ok and workspace_tree(dst) == workspace_tree(ws))
                if not rec["verified"]:
                    rec["error"] = err.strip() or "tree_mismatch"
        else:
            rec["error"] = "missing workspace, task bundle or workspace.patch"
        if rec["verified"]:
            counts["verified"] += 1
            if a.apply:
                shutil.rmtree(ws)
                if m2.is_dir():
                    shutil.rmtree(m2)
                counts["deleted_workspaces"] += 1
        else:
            counts["problems"].append(rec)
        link = run_dir / "gateway_state"
        if state.is_dir():
            rec["state"] = "moved into gateway_state"
            if a.apply:
                if link.is_symlink():
                    link.unlink()
                if not link.exists():
                    shutil.move(str(state), str(link))
                    counts["state_moved"] += 1
        if a.apply:
            (run_dir / "flawed_run_reconstruction.json").write_text(json.dumps(rec, indent=1) + "\n", encoding="utf-8")
    print(json.dumps({**counts, "problems": counts["problems"][:5], "n_problems": len(counts["problems"])}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

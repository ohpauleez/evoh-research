"""One-off (2026-12-07): add the later hidden-evaluation logs to `tasks-dev.tar.zst`.

A provenance record, not part of the harness. Hidden-evaluation logs are written next to each task's
hidden tests (`<bundle>/hidden_eval_logs/`, `core/launcher.hidden_logs_dir`), never into run folders.
The task archive was made after calibration (2026-12-06), so the logs of the Phase 4 studies, the
Phase 4b pilot and the new log/profiling tasks existed only in the extracted working copy `tasks/`.

This rebuilds `tasks-dev.tar.zst` from that working copy:

- every DEV (non-HOLDOUT/VAULT) bundle as it is now, which adds the later logs;
- `registry.jsonl`, `screen.jsonl` and `rejected.jsonl` without the held-out rows, as before;
- a log that a later run overwrote in place (the experience study's `stock` arm reused the calibration's
  run labels `stock-r0`/`stock-r1`, so their log names collide) keeps its earlier version from the
  previous archive in `hidden_eval_logs/superseded/` next to it. No code reads these logs.

It refuses to run if any other previously archived file is missing or changed. Deterministic tar
(sorted names, owner 0, fixed mtime), zstd level 19 with `--long=27`. Run from `work/evoh-p-track/`
after extracting both task archives (`scripts/fetch_data.py tasks --heldout`):

    python3 refresh_tasks_dev_archive.py
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
ARCHIVE = HERE / "tasks-dev.tar.zst"
TAR = ["tar", "--sort=name", "--owner=0", "--group=0", "--numeric-owner", "--mtime=@1796601600", "--format=gnu"]
REGISTRY_FILES = ("registry.jsonl", "screen.jsonl", "rejected.jsonl")


def tree(root: Path) -> dict[str, str]:
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file() and not p.is_symlink()}


def main() -> int:
    manifest = json.loads((HERE / "assignment" / "manifest.json").read_text(encoding="utf-8"))
    held = {t for g in manifest["assignments"] if g["split"] in ("HOLDOUT", "VAULT") for t in g["task_ids"]}
    work = HERE / "tasks"
    with tempfile.TemporaryDirectory(prefix="evoh-tasks-dev-", dir="/tmp/opencode" if Path("/tmp/opencode").is_dir() else None) as td:
        old, new = Path(td) / "old", Path(td) / "new"
        old.mkdir()
        subprocess.run(["bash", "-o", "pipefail", "-c", f"zstd -dc --long=27 -q '{ARCHIVE}' | tar -xf - -C '{old}'"], check=True)
        (new / "tasks").mkdir(parents=True)
        for b in sorted(p.name for p in work.iterdir() if p.is_dir()):
            if b not in held:
                shutil.copytree(work / b, new / "tasks" / b, symlinks=True)
        for name in REGISTRY_FILES:
            rows = [l for l in (work / name).read_text(encoding="utf-8").splitlines(keepends=True) if l.strip()]
            (new / "tasks" / name).write_text("".join(l for l in rows if json.loads(l).get("task_id") not in held), encoding="utf-8")
        before, after = tree(old / "tasks"), tree(new / "tasks")
        superseded, problems = [], []
        for rel, digest in before.items():
            if after.get(rel) == digest:
                continue
            parts = rel.split("/")
            if rel not in after or len(parts) != 3 or parts[1] != "hidden_eval_logs":
                problems.append(rel)
                continue
            dest = new / "tasks" / parts[0] / "hidden_eval_logs" / "superseded" / parts[2]
            dest.parent.mkdir(exist_ok=True)
            shutil.copy2(old / "tasks" / rel, dest)
            superseded.append(rel)
        if problems:
            raise SystemExit(f"previously archived files missing or changed outside hidden_eval_logs: {problems[:5]}")
        added = sorted(set(after) - set(before))
        if any(not r.split("/")[1:2] == ["hidden_eval_logs"] for r in added):
            raise SystemExit(f"unexpected new files: {[r for r in added if r.split('/')[1:2] != ['hidden_eval_logs']][:5]}")
        out = Path(td) / "tasks-dev.tar.zst"
        subprocess.run(["bash", "-o", "pipefail", "-c",
                        " ".join(TAR) + f" -C '{new}' -cf - tasks | zstd -19 --long=27 -T0 -q -c > '{out}'"], check=True)
        check = Path(td) / "check"
        check.mkdir()
        subprocess.run(["bash", "-o", "pipefail", "-c", f"zstd -dc --long=27 -q '{out}' | tar -xf - -C '{check}'"], check=True)
        if tree(check / "tasks") != tree(new / "tasks"):
            raise SystemExit("the new archive does not reproduce its source")
        shutil.copyfile(out, ARCHIVE)
    report = {"bundles": len({r.split("/")[0] for r in after if "/" in r}), "files": len(after) + len(superseded),
              "added_logs": len(added), "superseded_kept": superseded, "bytes": ARCHIVE.stat().st_size,
              "sha256": hashlib.sha256(ARCHIVE.read_bytes()).hexdigest()}
    print(json.dumps(report, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

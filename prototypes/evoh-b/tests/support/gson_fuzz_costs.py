"""Measure `GsonDiffFuzzWorker` on recorded pilot runs and relate deltas to hidden outcomes.

    cd prototypes/evoh-a && .venv/bin/python -m tests.support.gson_fuzz_costs [run-id ...]

Writes `work/evoh-p-track/p3/gson_fuzz_costs.json`. Descriptive only: hidden outcomes come from
the studies' `study_report.json` and are never shown to the worker. Builds go through one shared
`BuildCache`, so a task's base build is paid once (its cost is reported separately).
"""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import sys
import tempfile
import time
from typing import Any

from core.gson_fuzz import FuzzConfig, GsonDiffFuzzWorker, groups_for_classes, recorded_run_context
from core.recorded_runs import study_run_dirs
from core.paths import tmp_root
from core.t1_base import BuildCache
from core.tasks import discover_java_toolchain

REPO_ROOT = Path(__file__).resolve().parents[4]
PILOT = REPO_ROOT / "work" / "evoh-a-pilot"
STUDIES = ("author-study-20261204T230000Z", "author-study-lean-20261205T112951Z")
OUT = REPO_ROOT / "work" / "evoh-p-track" / "p3" / "gson_fuzz_costs.json"
# Refactor tasks should show no behaviour delta; bug-fix tasks are expected to show some.
TASK_KIND = {
    "gson-2bc8b5ea5b": "refactor (regex number validation -> explicit logic; adds a helper)",
    "gson-7dd3383124": "refactor with behaviour fixes (string reading/skipping deduplicated; hidden f2p in JsonReaderTest)",
    "gson-56283e3343": "bug fix (JsonPrimitive.equals for lazily parsed numbers)",
    "gson-c616243d1d": "bug fix (TreeTypeAdapter propagates checked I/O failures)",
}
DEFAULT_RUNS = (
    "gson-2bc8b5ea5b-opus-c1",
    "gson-7dd3383124-sol-c1",
    "gson-7dd3383124-cal-medium",
    "gson-56283e3343-opus-c1",
    "gson-56283e3343-sol-c1",
    "gson-c616243d1d-opus-inv1",
    "gson-c616243d1d-opus-dom1",
)


def _hidden_rows() -> dict[str, tuple[str, dict[str, Any]]]:
    rows: dict[str, tuple[str, dict[str, Any]]] = {}
    for study in STUDIES:
        report = json.loads((PILOT / study / "study_report.json").read_text(encoding="utf-8"))
        for run in report.get("runs") or ():
            if run.get("hidden"):
                rows.setdefault(run["run_id"], (study, run))
    return rows


def alignment(runs: list[dict[str, Any]]) -> dict[str, Any]:
    """Descriptive cross-tab of fuzz status against hidden full pass, split by task kind."""
    table: dict[str, dict[str, int]] = {}
    for r in runs:
        kind = "refactor" if r["task_kind"].startswith("refactor") else "bug fix"
        key = f"{kind}: fuzz {'deltas' if r['status'] == 'failed' else r['status']} / hidden {'pass' if r['hidden']['hidden_passed'] else 'fail'}"
        table.setdefault(kind, {})
        table[kind][key] = table[kind].get(key, 0) + 1
    walls = sorted(r["wall_s"] for r in runs)
    fuzz_only = sorted(r["fuzz_only_s"] for r in runs)
    return {
        "crosstab": table,
        "wall_s": {"min": walls[0], "median": walls[len(walls) // 2], "max": walls[-1]} if walls else {},
        "fuzz_only_s": {"min": fuzz_only[0], "median": fuzz_only[len(fuzz_only) // 2], "max": fuzz_only[-1]} if fuzz_only else {},
        "note": (
            "Descriptive only (n is tiny). A delta is a behaviour change, not a defect: bug-fix tasks need one, "
            "refactors should have none. wall_s includes the candidate's Maven build (the task's base build is cached and "
            "listed under base_build_s); fuzz_only_s is driver compilation, both fuzz runs and minimization."
        ),
    }


def main(run_ids: list[str]) -> dict[str, Any]:
    tc = discover_java_toolchain()
    rows = _hidden_rows()
    base_tmp = tmp_root()
    base_tmp.mkdir(parents=True, exist_ok=True)
    scratch = Path(tempfile.mkdtemp(prefix="evoh-gson-fuzz-costs-", dir=base_tmp))
    cache = BuildCache(scratch / "builds", tc)
    cfg = FuzzConfig()
    worker = GsonDiffFuzzWorker(cache, cfg)
    base_build_s: dict[str, float] = {}
    out_runs: list[dict[str, Any]] = []
    try:
        for rid in run_ids:
            study, row = rows[rid]
            run_dir = study_run_dirs(PILOT / study)[rid]
            ctx = recorded_run_context(run_dir, tasks_root=PILOT / "tasks", work_dir=scratch / rid, toolchain=tc)
            if ctx.task_id not in base_build_s:
                t0 = time.monotonic()
                cache.get(ctx.base_workspace, ctx.maven_module)
                base_build_s[ctx.task_id] = round(time.monotonic() - t0, 2)
            t0 = time.monotonic()
            res = worker.run(ctx)
            wall = round(time.monotonic() - t0, 2)
            rep = json.loads(Path(res.artifacts["report"]).read_text(encoding="utf-8"))
            t = rep.get("timings", {})
            hidden = row.get("hidden") or {}
            out_runs.append(
                {
                    "run_id": rid,
                    "study": study,
                    "task_kind": TASK_KIND.get(ctx.task_id, ""),
                    "changed_main_classes": list(worker.changed_classes(ctx)),
                    "primary_groups": sorted(g for g, w in groups_for_classes(worker.changed_classes(ctx))[0].items() if w > 1),
                    "status": res.signals[0].status.value,
                    "deltas": rep.get("deltas"),
                    "by_category": rep.get("by_category"),
                    "top_ops": dict(list((rep.get("by_op") or {}).items())[:6]),
                    "cases": rep.get("cases"),
                    "compared": rep.get("compared"),
                    "example": (rep.get("examples") or [None])[0],
                    "wall_s": wall,
                    "candidate_build_s": t.get("candidate_build_recorded"),
                    "javac_s": t.get("javac"),
                    "fuzz_run_s": t.get("fuzz_run"),
                    "minimize_s": t.get("minimize", 0.0),
                    "fuzz_only_s": round(wall - float(t.get("builds") or 0.0), 2),
                    "hidden": {
                        "hidden_passed": row.get("hidden_passed"),
                        "f2p": f"{hidden.get('f2p_passed')}/{hidden.get('f2p_total')}",
                        "p2p_regressions": hidden.get("p2p_regressions"),
                        "t0_mandatory_passed": row.get("t0_mandatory_passed"),
                    },
                }
            )
            print(rid, out_runs[-1]["status"], out_runs[-1]["deltas"], wall, file=sys.stderr)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    result = {
        "schema": "evoh.gson_fuzz_costs/v1",
        "worker": f"{worker.name} {worker.version}",
        "config": {"seed": cfg.seed, "max_cases": cfg.max_cases, "time_budget_s": cfg.time_budget_s, "case_timeout_ms": cfg.case_timeout_ms},
        "generated_by": "prototypes/evoh-a/tests/support/gson_fuzz_costs.py",
        "base_build_s": base_build_s,
        "summary": alignment(out_runs),
        "runs": out_runs,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
    return result


if __name__ == "__main__":
    main(sys.argv[1:] or list(DEFAULT_RUNS))

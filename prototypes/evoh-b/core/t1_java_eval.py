"""Corpus harness for the Java T1 workers: build a `T1Context` from a recorded executor run and
measure worker cost and spike go/no-go (writes `work/evoh-p-track/p3/`).

Recorded runs (`work/evoh-a-pilot/**/executor_env.json`) keep no workspace; the candidate is
rebuilt from the task start state plus the run's `workspace.patch` (`RecordedRun.materialize_workspace`).
The diff the workers read is recomputed from the two trees (harness files excluded), exactly what
a live kernel would hand them. Zero model spend: everything here is deterministic tooling.

Usage (from `prototypes/evoh-a`):
    python -m core.t1_java_eval {costs|spotbugs-spike|jbmc-spike|bytecode-corpus} \
        (--runs <run_dir> ... | --study-roots <dir> ...) --tasks-root <dir> --work <scratch> --out <json>
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import difflib
import hashlib
import json
from pathlib import Path
import shutil
import time
from typing import Any, Callable, Sequence

from .bytecode_api import BytecodeApiWorker, classes_of_sources
from .java_analyzers import (
    CBMC_VERSION,
    AnimalSnifferWorker,
    JacocoChangedLinesWorker,
    JbmcSpikeWorker,
    JfrDeltaWorker,
    PitChangedLinesWorker,
    SpotBugsSpikeWorker,
    changed_main_lines,
    changed_methods,
    method_class,
)
from .recorded_runs import load_recorded_run
from .signals import changed_paths, diff_findings, snapshot_text_files
from .t1_base import DEFAULT_TOOL_CACHE, BuildCache, T1Context, T1Result, run_javap_sandboxed
from .tasks import JavaToolchain, discover_java_toolchain


def workspace_diff(base: Path, cand: Path, *, context: int = 3) -> tuple[str, tuple[str, ...]]:
    """Unified diff candidate vs base over text files (harness files, `target/`, `.git` excluded)."""
    b, c = snapshot_text_files(base), snapshot_text_files(cand)
    paths = changed_paths(b, c)
    chunks: list[str] = []
    for p in paths:
        old, new = b.get(p), c.get(p)
        chunks.append(f"diff --git a/{p} b/{p}\n")
        chunks.extend(
            difflib.unified_diff(
                (old or "").splitlines(keepends=True), (new or "").splitlines(keepends=True),
                fromfile=f"a/{p}" if old is not None else "/dev/null",
                tofile=f"b/{p}" if new is not None else "/dev/null", n=context,
            )
        )
        if chunks and not chunks[-1].endswith("\n"):
            chunks[-1] += "\n"
    return "".join(chunks), tuple(paths)


def task_id_of_run(run_id: str) -> str:
    return "-".join(run_id.split("-")[:2])


@dataclass(frozen=True)
class CorpusRun:
    run_dir: Path
    task_id: str
    task_workspace: Path
    maven_module: str | None


def corpus_run(run_dir: Path, tasks_root: Path) -> CorpusRun:
    run_dir = Path(run_dir)
    tid = task_id_of_run(run_dir.name)
    meta_path = Path(tasks_root) / tid / "task_meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.is_file() else {}
    return CorpusRun(run_dir, tid, Path(tasks_root) / tid / "workspace", meta.get("maven_module"))


def recorded_run_context(
    run: CorpusRun,
    work_dir: Path,
    toolchain: JavaToolchain,
    *,
    tool_cache: Path = DEFAULT_TOOL_CACHE,
) -> T1Context:
    """Materialize the run's candidate under `work_dir/candidate` and describe it as a `T1Context`."""
    work_dir = Path(work_dir)
    rec = load_recorded_run(run.run_dir, label="t1")
    cand = rec.materialize_workspace(run.task_workspace, work_dir / "candidate")
    diff, changed = workspace_diff(run.task_workspace, cand)
    return T1Context(
        run_id=run.run_dir.name,
        task_id=run.task_id,
        base_workspace=run.task_workspace,
        candidate_workspace=cand,
        diff_text=diff,
        changed_files=changed,
        maven_module=run.maven_module,
        toolchain=toolchain,
        work_dir=work_dir / "workers",
        tool_cache=tool_cache,
    )


def all_workers(cache: BuildCache) -> list[Any]:
    return [
        BytecodeApiWorker(cache),
        JacocoChangedLinesWorker(cache),
        AnimalSnifferWorker(cache),
        PitChangedLinesWorker(cache),
        JfrDeltaWorker(cache),
        SpotBugsSpikeWorker(cache),
        JbmcSpikeWorker(cache),
    ]


def _result_row(res: T1Result) -> dict[str, Any]:
    return {
        "status": res.status,
        "wall_seconds": res.wall_seconds,
        "detail": res.detail,
        "signals": [
            {"kind": s.signal_kind, "status": s.status.value, "summary": s.summary, "coverage": s.coverage} for s in res.signals
        ],
    }


def measure_costs(
    runs: Sequence[CorpusRun],
    work_root: Path,
    *,
    toolchain: JavaToolchain | None = None,
    workers: Callable[[BuildCache], list[Any]] = all_workers,
) -> dict[str, Any]:
    """Per run: the two builds timed separately (cold cache), then each worker on the warm cache."""
    tc = toolchain or discover_java_toolchain()
    rows: list[dict[str, Any]] = []
    for run in runs:
        wd = Path(work_root) / run.run_dir.name
        if wd.exists():
            shutil.rmtree(wd)
        ctx = recorded_run_context(run, wd, tc)
        cache = BuildCache(wd / "builds", tc)
        t = time.monotonic()
        base = cache.get(ctx.base_workspace, ctx.maven_module)
        tb = round(time.monotonic() - t, 3)
        t = time.monotonic()
        cand = cache.get(ctx.candidate_workspace, ctx.maven_module)
        tc_ = round(time.monotonic() - t, 3)
        row: dict[str, Any] = {
            "run_id": run.run_dir.name,
            "task_id": run.task_id,
            "changed_files": list(ctx.changed_files),
            "build": {"base_seconds": tb, "candidate_seconds": tc_, "base_ok": base.ok, "candidate_ok": cand.ok},
            "workers": {},
        }
        for w in workers(cache):
            if not w.applicable(ctx):
                row["workers"][w.name] = {"status": "not_applicable", "dispatch": w.dispatch.value}
                continue
            res = w.run(ctx)
            row["workers"][w.name] = {"dispatch": w.dispatch.value, **_result_row(res)}
        rows.append(row)
        shutil.rmtree(wd / "candidate", ignore_errors=True)
    return {"runs": rows}


def spotbugs_spike(runs: Sequence[CorpusRun], work_root: Path, *, toolchain: JavaToolchain | None = None) -> dict[str, Any]:
    """Go/no-go evidence: the base analysis twice (reproducible?) and the candidate once, per run."""
    tc = toolchain or discover_java_toolchain()
    worker = SpotBugsSpikeWorker()
    rows: list[dict[str, Any]] = []
    for run in runs:
        wd = Path(work_root) / run.run_dir.name
        shutil.rmtree(wd, ignore_errors=True)
        ctx = recorded_run_context(run, wd, tc)
        cache = BuildCache(Path(work_root) / "builds", tc)
        base = cache.get(ctx.base_workspace, ctx.maven_module)
        cand = cache.get(ctx.candidate_workspace, ctx.maven_module)
        bclasses = sorted(classes_of_sources(run_javap_sandboxed(tc.java_home, base.classes_dir)[0], ctx.changed_main_files))
        cclasses = sorted(classes_of_sources(run_javap_sandboxed(tc.java_home, cand.classes_dir)[0], ctx.changed_main_files))
        b1, m1 = worker.analyze(ctx, base, bclasses, wd / "base1.xml")
        b2, m2 = worker.analyze(ctx, base, bclasses, wd / "base2.xml")
        c1, m3 = worker.analyze(ctx, cand, cclasses, wd / "cand.xml")
        d = diff_findings(b1, c1)
        rows.append(
            {
                "run_id": run.run_dir.name,
                "classes": cclasses,
                "base_findings_run1": sorted("|".join(f.match_key[1:3]) for f in b1),
                "base_reproduces": sorted(f.match_key for f in b1) == sorted(f.match_key for f in b2),
                "wall_seconds": {"base_run1": m1["wall_seconds"], "base_run2": m2["wall_seconds"], "candidate": m3["wall_seconds"]},
                "missing_classes": m1.get("missing_classes"),
                "new_in_candidate": [f"{f.rule}|{f.symbol}" for f in d.new_findings],
                "resolved_in_candidate": [f"{f.rule}|{f.symbol}" for f in d.resolved_findings],
            }
        )
        shutil.rmtree(wd / "candidate", ignore_errors=True)
    walls = [w for r in rows for w in r["wall_seconds"].values()]
    go = bool(rows) and all(r["base_reproduces"] for r in rows) and max(walls) < 120
    return {"tool": "spotbugs+findsecbugs", "runs": rows, "max_wall_seconds": max(walls) if walls else None, "go": go}


def jbmc_spike(
    runs: Sequence[CorpusRun], work_root: Path, *, toolchain: JavaToolchain | None = None, max_methods: int = 3
) -> dict[str, Any]:
    """Go/no-go evidence: every changed method checked twice on base and candidate (stable? <= 60 s?)."""
    tc = toolchain or discover_java_toolchain()
    worker = JbmcSpikeWorker(max_methods=max_methods)
    rows: list[dict[str, Any]] = []
    for run in runs:
        wd = Path(work_root) / run.run_dir.name
        shutil.rmtree(wd, ignore_errors=True)
        ctx = recorded_run_context(run, wd, tc)
        cache = BuildCache(Path(work_root) / "builds", tc)
        base = cache.get(ctx.base_workspace, ctx.maven_module)
        cand = cache.get(ctx.candidate_workspace, ctx.maven_module)
        cm, _ = run_javap_sandboxed(tc.java_home, cand.classes_dir, line_tables=True)
        bm, _ = run_javap_sandboxed(tc.java_home, base.classes_dir)
        methods = sorted(changed_methods(cm, changed_main_lines(ctx)).items(), key=lambda kv: (-len(kv[1]), kv[0]))[:max_methods]
        for i, (mk, lines) in enumerate(methods):
            cls = method_class(mk)
            in_base = cls in bm and any(f"{cls}.{m.name}:{m.descriptor}" == mk for m in bm[cls].members)
            sides = {"candidate": cand} | ({"base": base} if in_base else {})
            res: dict[str, Any] = {}
            for side, b in sides.items():
                r1 = worker.check(ctx, b.classes_dir, mk, wd / f"m{i}-{side}-1.log")
                r2 = worker.check(ctx, b.classes_dir, mk, wd / f"m{i}-{side}-2.log")
                res[side] = {
                    "verdict": r1["verdict"],
                    "wall_seconds": [r1["wall_seconds"], r2["wall_seconds"]],
                    "properties": r1["properties"],
                    "failures": r1["failures"],
                    "stable": (r1["verdict"], r1["failures"], r1["properties"]) == (r2["verdict"], r2["failures"], r2["properties"]),
                }
            new = sorted(set(res["candidate"]["failures"]) - set(res.get("base", {}).get("failures", {}))) if in_base else None
            rows.append({"run_id": run.run_dir.name, "method": mk, "changed_lines": lines, "in_base": in_base, **res, "new_failures": new})
        shutil.rmtree(wd / "candidate", ignore_errors=True)
    handled = [
        r for r in rows
        if all(r[s]["verdict"] in ("successful", "failed") and r[s]["stable"] and max(r[s]["wall_seconds"]) <= 60
               for s in ("candidate", "base") if s in r)
    ]
    return {
        "tool": f"jbmc (cbmc {CBMC_VERSION})",
        "methods": rows,
        "handled_methods": len(handled),
        "go": len({r["method"] for r in handled}) >= 3,
    }


def bytecode_corpus(
    runs: Sequence[CorpusRun], work_root: Path, *, toolchain: JavaToolchain | None = None, parallel: int = 3
) -> dict[str, Any]:
    """`BytecodeApiWorker` on every run, joined with the run's recorded T0 regressions."""
    tc = toolchain or discover_java_toolchain()
    cache = BuildCache(Path(work_root) / "builds", tc)

    def one(run: CorpusRun) -> dict[str, Any]:
        key = hashlib.sha256(str(run.run_dir).encode()).hexdigest()[:8]
        wd = Path(work_root) / f"{run.run_dir.name}-{key}"
        shutil.rmtree(wd, ignore_errors=True)
        assess = json.loads((run.run_dir / "assessment.json").read_text(encoding="utf-8"))
        regressions = list(assess.get("regressions") or ())
        row: dict[str, Any] = {"run_id": run.run_dir.name, "run_dir": str(run.run_dir), "t0_regressions": regressions,
                               "t0_testoverrides_regression": any(r.endswith("#testOverrides") for r in regressions)}
        try:
            ctx = recorded_run_context(run, wd, tc)
            res = BytecodeApiWorker(cache).run(ctx)
        except Exception as exc:  # noqa: BLE001 - recorded per run
            return {**row, "error": f"{type(exc).__name__}: {exc}"}
        finally:
            shutil.rmtree(wd, ignore_errors=True)
        sig = {s.signal_kind: s for s in res.signals}
        d, o = sig.get("bytecode_api_delta"), sig.get("override_completeness")
        return {
            **row,
            "status": res.status,
            "wall_seconds": res.wall_seconds,
            "bytecode_api_delta": d.status.value if d else None,
            "delta_summary": d.summary if d else res.detail,
            "breaking_findings": [f for f in (d.findings if d else ()) if f.get("compat") == "breaking"],
            "override_completeness": o.status.value if o else None,
            "override_summary": o.summary if o else "",
        }

    with ThreadPoolExecutor(max_workers=max(1, parallel)) as pool:
        rows = list(pool.map(one, runs))
    return {"runs": rows}


def find_run_dirs(roots: Sequence[Path]) -> list[Path]:
    return sorted({p.parent for r in roots for p in Path(r).rglob("executor_env.json")}, key=lambda p: p.name)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m core.t1_java_eval")
    ap.add_argument("mode", choices=["costs", "spotbugs-spike", "jbmc-spike", "bytecode-corpus"])
    ap.add_argument("--runs", nargs="*", default=[], type=Path, help="run directories (default: all under --study-roots)")
    ap.add_argument("--study-roots", nargs="*", default=[], type=Path)
    ap.add_argument("--tasks-root", required=True, type=Path)
    ap.add_argument("--work", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    a = ap.parse_args(argv)
    run_dirs = list(a.runs) or find_run_dirs(a.study_roots)
    runs = [corpus_run(r, a.tasks_root) for r in run_dirs]
    fn = {"costs": measure_costs, "spotbugs-spike": spotbugs_spike, "jbmc-spike": jbmc_spike, "bytecode-corpus": bytecode_corpus}[a.mode]
    result = fn(runs, a.work)
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

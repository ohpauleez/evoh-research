"""Re-run B1 analyses live on the evidence a recorded author study gave them.

For every task of the study: the shared pre-propose analysis (`pre_r1`: base runs, no edits) and
each arm's post-probe analysis (`post_probe_r1`: base runs plus inv1/dom1 and their round-1
interventions), exactly as the live loop assembled them. The analyzer is the live configuration
(`pilot.make_adaptive_analyzer`); every root turn is saved under `<out>/<task>/<tag>/`.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import threading
import time
from typing import Any, Sequence

from .b1_analyzer import build_evidence_bundle_from_runs
from .config import ModelRef, load_config
from .gateway import OpenCodeGatewayService
from .ledger import BudgetLedger, ObservableUnits
from .pilot import make_adaptive_analyzer
from .recorded_runs import RecordedRun, load_study_task
from .recursion_v2 import default_render_report


def _jobs(study_root: Path, task_ids: Sequence[str]) -> list[dict[str, Any]]:
    jobs: list[dict[str, Any]] = []
    for tid in task_ids:
        st = load_study_task(study_root, tid)
        jobs.append({"task_id": tid, "tag": "pre_r1", "arm": "shared", "runs": st.base, "interventions": []})
        for arm, runs in st.arms.items():
            cands: list[RecordedRun] = [runs[lbl] for lbl in ("inv1", "dom1") if lbl in runs]
            itvs = [i for i in st.interventions.get(arm, []) if i.round_index == 1 and i.editor != "COMPOSE"]
            jobs.append(
                {"task_id": tid, "tag": "post_probe_r1", "arm": arm, "runs": st.base + cands, "interventions": itvs}
            )
    return jobs


def rerun_b1(
    study_root: Path,
    out_dir: Path,
    *,
    task_ids: Sequence[str] | None = None,
    cap_usd: float = 5.0,
    margin_usd: float = 0.5,
    workers: int = 3,
    repo_config: Path | None = None,
) -> dict[str, Any]:
    study_root, out_dir = Path(study_root), Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    report_in = json.loads((study_root / "study_report.json").read_text(encoding="utf-8"))
    tids = list(task_ids or report_in["tasks"])
    roles: dict[str, ModelRef] = dict(load_config(Path(repo_config) if repo_config else None).roles)
    # One ledger per analysis: the analyzer scopes ledger records to the bundle's task id, so
    # concurrent analyses of one task would otherwise be indistinguishable.
    ledgers: dict[str, BudgetLedger] = {}
    lock = threading.Lock()

    def spent() -> float:
        with lock:
            return round(
                sum(float(r["copilot_cost_usd"] or 0) for led in ledgers.values() for r in led.records()), 4
            )

    def run(job: dict[str, Any]) -> dict[str, Any]:
        key = f"{job['task_id']}/{job['arm']}/{job['tag']}"
        wdir = out_dir / job["task_id"] / f"{job['arm']}-{job['tag']}"
        bundle = build_evidence_bundle_from_runs(
            task_id=job["task_id"],
            runs=[r.view for r in job["runs"]],
            signals_by_run={r.view.run_id: r.signals for r in job["runs"]},
            traces_by_run={r.view.run_id: r.trace for r in job["runs"] if r.trace is not None},
            interventions=job["interventions"],
            stage_tag=job["tag"],
        )
        t0 = time.monotonic()
        if spent() + margin_usd > cap_usd:
            return {"key": key, "skipped": f"spend ${spent():.2f} + margin ${margin_usd:.2f} > cap ${cap_usd:.2f}"}
        ledger = BudgetLedger(ObservableUnits(requests=500, max_output_tokens=5_000_000, wall_seconds=500_000.0))
        with lock:
            ledgers[key] = ledger
        with OpenCodeGatewayService(
            workspace_dir=wdir / "gw" / "ws",
            state_root=wdir / "gw" / "state",
            model=roles["rlm_root"],
            plugin_mode="record",
            seed_copilot=True,
            extra_permissions=(
                {"action": "shell", "resource": "*", "effect": "deny"},
                {"action": "edit", "resource": "*", "effect": "deny"},
            ),
        ) as client:
            client.ledger = ledger
            analyzer = make_adaptive_analyzer(
                ledger=ledger, roles=roles, task_id=key, client=client, replayed=False, log_dir=wdir / "turns"
            )
            try:
                rep = analyzer.analyze(bundle)
            except Exception as exc:
                return {"key": key, "error": f"{type(exc).__name__}: {exc}"[:600], "wall_s": round(time.monotonic() - t0, 1)}
        (wdir / "report.md").write_text(default_render_report(rep), encoding="utf-8")
        (wdir / "report.json").write_text(json.dumps(rep.to_dict(), indent=2, default=str) + "\n", encoding="utf-8")
        turns = sorted((wdir / "turns").glob("*.turn*.json"))
        turn_recs = [json.loads(t.read_text(encoding="utf-8")) for t in turns]
        cost = round(sum(float(r["copilot_cost_usd"] or 0) for r in ledger.records()), 4)
        return {
            "key": key,
            "status": rep.status,
            "root_turns": len(turn_recs),
            "turns_failed": sum(1 for t in turn_recs if t.get("exec_failed") or t.get("root_error")),
            "final_answer": any(t.get("final_answer_set") for t in turn_recs),
            "call_counts": dict(rep.call_counts),
            "edit_rows": len(rep.edit_rows),
            "actionable_rows": len(rep.actionable_rows()),
            "run_observations": len(rep.run_observations),
            "shared_failures": len(rep.shared_failures),
            "extraction_failures": list(rep.extraction_failures)[:8],
            "pointer_validation": dict(rep.pointer_validation),
            "omitted_regions": list(rep.omitted_regions)[:8],
            "wall_s": round(time.monotonic() - t0, 1),
            "cost_usd": cost,
        }

    jobs = _jobs(study_root, tids)
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        results = list(pool.map(run, jobs))
    out = {
        "study_root": str(study_root),
        "analyses": results,
        "spent_usd": spent(),
        "roles": {k: roles[k].canonical for k in ("rlm_root", "rlm_sub")},
    }
    (out_dir / "b1_rerun.json").write_text(json.dumps(out, indent=2, default=str) + "\n", encoding="utf-8")
    (out_dir / "ledger.json").write_text(
        json.dumps({k: led.records() for k, led in ledgers.items()}, indent=1, default=str) + "\n", encoding="utf-8"
    )
    return out

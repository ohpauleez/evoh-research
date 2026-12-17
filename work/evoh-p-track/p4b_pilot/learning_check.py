"""One-off (2026-12-07): offline check of the revised experience-loop learning rules (full-p-plan §6.2, §8.3).

A provenance record, not part of the harness. Uses Phase 4's experience study (the valid re-run of the
learning arms, `studies/experience/`) and replays, per learning store, block by block in a scratch store:

- **A (zero spend):** the v2 admission gate over the 89 candidates Phase 4's v1 distiller recorded, with
  each source run's failure class and cited failed checks computed after the fact;
- **B (`--redistill`, live, about $2):** the v2 distiller (one lesson, aimed at the failure class) over
  every learning-arm run, then the same gate.

Writes `learning_check.json` (rates, decisions) and `learning_check_lessons.md` (every v2 lesson with its
decision, for the hand check) next to this file. Run from the repository root:

    prototypes/evoh-a/.venv/bin/python work/evoh-p-track/p4b_pilot/learning_check.py [--redistill --cap-usd 4]
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
import tempfile
import threading
from typing import Any

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path.insert(0, str(REPO / "prototypes" / "evoh-a"))

from core.config import ModelRef  # noqa: E402
from core.exec_admission import AdmissionPolicy, gate_block  # noqa: E402
from core.memory_backend import ExplicitStoreBackend, _candidate_from_dict  # noqa: E402
from core.p_studies import (  # noqa: E402
    RunResult, _live_distill_fn, _sidecar_session, active_exec_lessons, distill_run, failure_class, trace_events,
)
from core.projection import project_cli_file  # noqa: E402
from core.paths import tmp_root  # noqa: E402
from core.records import EvidenceClass  # noqa: E402
from core.stream import latest_rows  # noqa: E402

STUDY = REPO / "work" / "evoh-p-track" / "studies" / "experience"
TASKS = REPO / "work" / "evoh-p-track" / "tasks"
EPOCH = "p-track-v1"


def reconstruct(row: dict[str, Any]) -> RunResult:
    m = row["metrics"]
    rd = Path(m["run_dir"])
    trace = project_cli_file(rd / "episode" / "stdout.jsonl", run_id=m["run_id"])
    a = json.loads((rd / "assessment.json").read_text(encoding="utf-8"))
    t0 = f"mandatory_passed={a['mandatory_passed']}; " + ", ".join(f"{s['signal_kind']}={s['status']}" for s in a["signals"])
    return RunResult(m["run_id"], rd, 0.0, m, trace_events(trace), t0, m.get("hidden") or {}, _sidecar_session(rd))


def replay(rows_by_block: dict[int, list[dict[str, Any]]], policy: AdmissionPolicy) -> dict[str, Any]:
    """Gate block by block into a scratch store; admitted candidates are consolidated before the next block."""
    out: dict[str, Any] = {"decisions": [], "admitted_lessons": []}
    with tempfile.TemporaryDirectory(prefix="evoh-gate-", dir=tmp_root()) as td:
        b = ExplicitStoreBackend(Path(td) / "memory")
        for block in sorted(rows_by_block):
            rows = rows_by_block[block]
            decisions = gate_block(rows, active_exec_lessons(b), policy) if rows else []
            keep = {d["candidate_id"] for d in decisions if d["decision"] == "admit"}
            for r in rows:
                if r["candidate"]["candidate_id"] in keep:
                    b.write_candidate(_candidate_from_dict(r["candidate"]),
                                      pointers=[(p[0], p[1], EvidenceClass(p[2])) for p in r.get("pointers") or ()])
            b.consolidate(record_time=1e9 + block)
            out["decisions"].extend({**d, "block": block} for d in decisions)
        out["admitted_lessons"] = active_exec_lessons(b)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--redistill", action="store_true", help="LIVE: re-distill every learning-arm run with the v2 prompt")
    ap.add_argument("--distill-model", default="github-copilot/gpt-6.1-sol#high")
    ap.add_argument("--cap-usd", type=float, default=4.0)
    ap.add_argument("--workers", type=int, default=6)
    a = ap.parse_args(argv)
    policy = AdmissionPolicy.default()
    rows = [r for r in latest_rows(STUDY / "progress.jsonl") if r["arm"] in ("memory_exp", "views_exp")]
    runs: dict[str, RunResult] = {}
    fclass: dict[str, str] = {}
    for r in rows:
        rr = reconstruct(r)
        runs[rr.run_id] = rr
        fclass[rr.run_id] = failure_class(r["metrics"], rr.run_dir, TASKS / r["task_id"])
    report: dict[str, Any] = {"policy": {k: v for k, v in vars(policy).items() if k != "standing_instructions"},
                              "runs": len(rows), "failure_classes": {}, "stores": {}}
    for c in fclass.values():
        report["failure_classes"][c] = report["failure_classes"].get(c, 0) + 1

    distilled: dict[str, list[dict[str, Any]]] = {}
    if a.redistill:
        fn = _live_distill_fn(ModelRef.parse(a.distill_model))
        spent = [0.0]
        lock = threading.Lock()

        def one(r: dict[str, Any]) -> None:
            rid = r["metrics"]["run_id"]
            with lock:
                if spent[0] >= a.cap_usd:
                    return
            cands, cost = distill_run(runs[rid], task_id=r["task_id"], model_fn=fn, executor_epoch=EPOCH, failure=fclass[rid])
            with lock:
                spent[0] += cost
                distilled[rid] = cands

        with ThreadPoolExecutor(max_workers=a.workers) as pool:
            list(pool.map(one, rows))
        report["redistill"] = {"runs": len(distilled), "cost_usd": round(spent[0], 4),
                               "candidates": sum(len(v) for v in distilled.values())}

    lessons_md = ["# v2 lessons from Phase 4's learning-arm runs (offline check)", ""]
    for arm in ("memory_exp", "views_exp"):
        for rep in (0, 1):
            store_rows = sorted((r for r in rows if r["arm"] == arm and int(r["replicate"]) == rep),
                                key=lambda r: (float(r["task_time"]), r["task_id"]))
            tasks = len(store_rows)
            res: dict[str, Any] = {"tasks": tasks}
            # A: Phase 4's v1 candidates through the v2 gate.
            v1: dict[int, list[dict[str, Any]]] = {}
            for r in store_rows:
                rr = runs[r["metrics"]["run_id"]]
                failed = {e["event_id"] for e in rr.events if e.get("failed_check")}
                for c in r.get("candidates") or ():
                    cited = {p[0] for p in c.get("pointers") or ()}
                    v1.setdefault(int(r["block"]), []).append({**c, "task_id": r["task_id"], "failure_class": fclass[rr.run_id],
                                                                "cites_failed_check": bool(cited & failed)})
            ra = replay(v1, policy)
            res["v1_gate"] = _rates(ra, tasks, sum(len(v) for v in v1.values()))
            if a.redistill:
                v2: dict[int, list[dict[str, Any]]] = {}
                for r in store_rows:
                    for c in distilled.get(r["metrics"]["run_id"], ()):
                        v2.setdefault(int(r["block"]), []).append({**c, "task_id": r["task_id"]})
                rb = replay(v2, policy)
                res["v2_distill_gate"] = _rates(rb, tasks, sum(len(v) for v in v2.values()))
                res["v2_runs_without_lesson"] = sum(1 for r in store_rows if not distilled.get(r["metrics"]["run_id"]))
                lessons_md += [f"## {arm}/r{rep}", ""]
                by_id = {c["candidate"]["candidate_id"]: c for v in v2.values() for c in v}
                for d in rb["decisions"]:
                    c = by_id[d["candidate_id"]]["candidate"]
                    lessons_md.append(f"- **{d['decision']}** ({d['reason']}; {d['failure_class']}; {d['task_id']}): "
                                      f"*{c['cue']}* → {c['procedure']}")
                lessons_md.append("")
            report["stores"][f"{arm}/r{rep}"] = res
    (HERE / "learning_check.json").write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    if a.redistill:
        (HERE / "learning_check_lessons.md").write_text("\n".join(lessons_md) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=1))
    return 0


def _rates(res: dict[str, Any], tasks: int, candidates: int) -> dict[str, Any]:
    counts: dict[str, int] = {}
    reasons: dict[str, int] = {}
    for d in res["decisions"]:
        counts[d["decision"]] = counts.get(d["decision"], 0) + 1
        reasons[d["reason"]] = reasons.get(d["reason"], 0) + 1
    admitted = counts.get("admit", 0)
    return {"candidates": candidates, "decisions": counts, "reasons": reasons, "admitted": admitted,
            "admitted_per_task": round(admitted / max(1, tasks), 3), "final_active_lessons": len(res["admitted_lessons"])}


if __name__ == "__main__":
    raise SystemExit(main())

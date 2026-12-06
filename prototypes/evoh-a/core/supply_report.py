"""Task-supply report (`work/evoh-p-track/supply/report.md` + `report.json`).

Reads the registry, the per-source candidate logs written by `raf_tasks`, `logprof_tasks` and
`fault_inject`, the run summaries, and the semantic screen (`task_screen.screen_registry`, run
here), and reports counts per stage, rejection reasons, yield, wall time and per-stratum counts.
The latest candidate-log row per task id is authoritative (re-runs append).
"""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import time
from typing import Any, Mapping, Sequence

from .supply_common import DEFAULT_OUT_ROOT, DEFAULT_SUPPLY_DIR, registry_rows
from .task_screen import screen_registry
from .tasks import _read_jsonl

B_PLAN_TARGET = 60


def _latest(rows: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        tid = str(r.get("task_id") or r.get("target") or "")
        if tid:
            out[tid] = dict(r)
    return out


def _load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def build_supply_report(out_root: Path = DEFAULT_OUT_ROOT, supply_dir: Path = DEFAULT_SUPPLY_DIR, *, run_screen: bool = True) -> dict[str, Any]:
    out_root, supply_dir = Path(out_root), Path(supply_dir)
    registry = _latest(registry_rows(out_root))
    screen = {r.task_id: r.to_dict() for r in screen_registry(out_root)} if run_screen and registry else {}
    if not screen and (out_root / "screen.jsonl").is_file():
        screen = _latest(_read_jsonl(out_root / "screen.jsonl"))

    raf_rows = _latest([r for r in _read_jsonl(supply_dir / "raf_candidates.jsonl") if r.get("outcome") != "excluded"])
    raf_excluded = [r for r in _read_jsonl(supply_dir / "raf_candidates.jsonl") if r.get("outcome") == "excluded"]
    lp_rows = _latest(_read_jsonl(supply_dir / "logprof_candidates.jsonl"))
    fi_rows = _latest(_read_jsonl(supply_dir / "fault_candidates.jsonl"))

    def tasks_of(source: str) -> list[dict[str, Any]]:
        return [m for m in registry.values() if (m.get("validation_summary") or {}).get("source") == source]

    def reasons(rows: Mapping[str, Mapping[str, Any]], *, with_detail: bool = False) -> dict[str, int]:
        c: Counter[str] = Counter()
        for r in rows.values():
            if r.get("outcome") == "rejected" and r.get("task_id") not in registry:
                key = f"{r.get('stage')}:{r.get('reason')}"
                if with_detail and r.get("stage") == "validation":
                    key += f":{r.get('detail')}"
                c[key] += 1
        return dict(sorted(c.items()))

    def screened(tasks: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        rows = [screen.get(str(t["task_id"])) for t in tasks]
        rows = [r for r in rows if r]
        flagged: Counter[str] = Counter()
        for r in rows:
            for reason in r.get("reasons") or ():
                flagged[str(reason).split(":", 1)[0]] += 1
        return {"screened": len(rows), "eligible": sum(1 for r in rows if r.get("eligible")), "flags": dict(flagged)}

    raf_summary = _load_json(supply_dir / "raf_summary.json")
    raf_tasks = tasks_of("raf")
    modes = Counter(str(t["validation_summary"].get("revert_mode")) for t in raf_tasks)
    raf_processed = len(raf_rows)
    raf = {
        "summary_of_last_run": raf_summary,
        "mined": raf_summary.get("mined"),
        "excluded": len({r.get("task_id") for r in raf_excluded}),
        "processed": raf_processed,
        "reverse_apply_ok": sum(1 for r in raf_rows.values() if r.get("stage") not in ("reverse_apply", "error")),
        "reverse_apply_ok_by_mode": dict(Counter(str(r.get("revert_mode")) for r in raf_rows.values() if r.get("revert_mode"))),
        "validated": len(raf_tasks),
        "validated_by_mode": dict(modes),
        "rejected_by_reason": reasons(raf_rows, with_detail=True),
        "yield_validated_over_processed": round(len(raf_tasks) / raf_processed, 3) if raf_processed else 0.0,
        "visible_start_failures": {str(t["task_id"]): len(t["validation_summary"].get("visible_start_failures") or ()) for t in raf_tasks if t["validation_summary"].get("visible_start_failures")},
        "parent_failure_kinds": dict(Counter(str(t["validation_summary"].get("parent_failure_kind")) for t in raf_tasks)),
        "screen": screened(raf_tasks),
        "wall_s": raf_summary.get("wall_s"),
    }

    lp_summary = _load_json(supply_dir / "logprof_summary.json")
    lp_tasks = tasks_of("logprof")
    logprof = {
        "summary_of_last_run": lp_summary,
        "templates": len(lp_rows),
        "validated": len(lp_tasks),
        "validated_by_kind": dict(Counter(f"{t['validation_summary'].get('kind')}/{t['validation_summary'].get('variant')}" for t in lp_tasks)),
        "rejected_by_reason": reasons(lp_rows),
        "screen": screened(lp_tasks),
        "wall_s": lp_summary.get("wall_s"),
    }

    fi_summary = _load_json(supply_dir / "fault_summary.json")
    fi_tasks = tasks_of("fault_injection")
    fault = {
        "summary_of_last_run": fi_summary,
        "candidates": len(fi_rows),
        "validated": len(fi_tasks),
        "rejected_by_reason": reasons(fi_rows),
        "screen": screened(fi_tasks),
        "prompts_written": len(list((supply_dir / "fault_prompts").glob("*.json"))) if (supply_dir / "fault_prompts").is_dir() else 0,
    }

    strata = Counter(str((m.get("validation_summary") or {}).get("stratum")) for m in registry.values())
    eligible_b = sum(
        1 for m in registry.values()
        if (m.get("validation_summary") or {}).get("stratum") in ("raf", "fault_injection") and (screen.get(str(m["task_id"])) or {}).get("eligible")
    )
    task_rows = []
    for m in sorted(registry.values(), key=lambda m: str(m["task_id"])):
        vs = m.get("validation_summary") or {}
        sc = screen.get(str(m["task_id"])) or {}
        task_rows.append({
            "task_id": m["task_id"],
            "stratum": vs.get("stratum"),
            "kind": vs.get("kind") or vs.get("revert_mode"),
            "label": vs.get("fix_subject") or vs.get("title") or (vs.get("target") or {}).get("method"),
            "parent_failure_kind": vs.get("parent_failure_kind"),
            "f2p": len(vs.get("hidden_failing_tests") or ()),
            "visible_start_failures": len(vs.get("visible_start_failures") or ()),
            "timing_margin": (vs.get("timing") or {}).get("margin"),
            "screen_eligible": sc.get("eligible"),
            "screen_reasons": sc.get("reasons") or [],
        })
    return {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "out_root": str(out_root),
        "validated_total": len(registry),
        "strata": dict(strata),
        "b_plan": {"target": B_PLAN_TARGET, "validated_raf_plus_fault": len(raf_tasks) + len(fi_tasks), "screen_eligible_raf_plus_fault": eligible_b},
        "raf": raf,
        "logprof": logprof,
        "fault_injection": fault,
        "tasks": task_rows,
    }


def _table(rows: Sequence[Sequence[Any]], header: Sequence[str]) -> str:
    out = ["| " + " | ".join(header) + " |", "|" + "|".join("---" for _ in header) + "|"]
    for r in rows:
        out.append("| " + " | ".join(str(x).replace("|", "\\|") for x in r) + " |")
    return "\n".join(out)


def render_supply_report_md(rep: Mapping[str, Any]) -> str:
    raf, lp, fi = rep["raf"], rep["logprof"], rep["fault_injection"]
    parts = [
        "# Task supply report (Phase 0, full-p-plan §4.2)",
        "",
        f"Generated {rep['generated_at']} from `{rep['out_root']}`. Provider spend: fault-injection generation only "
        f"(last run ${float((rep['fault_injection'].get('summary_of_last_run') or {}).get('spent_usd') or 0):.2f}; every run is in the notes). "
        "Machine-readable copy: `report.json`.",
        "",
        "## Summary",
        "",
        _table(
            [
                ["Reverse-applied fixes (`raf`)", raf["validated"], raf["screen"]["eligible"], raf.get("wall_s")],
                ["Log/profiling (`logprof`, RQ-A2)", lp["validated"], lp["screen"]["eligible"], lp.get("wall_s")],
                ["Fault injection", fi["validated"], fi["screen"]["eligible"], (fi.get("summary_of_last_run") or {}).get("wall_s")],
            ],
            ["Source", "Validated (3×)", "Screen-eligible", "Wall of the summarized run (s)"],
        ),
        "",
        f"B-plan target: about {rep['b_plan']['target']} validated tasks (RAF + fault injection). Now: "
        f"{rep['b_plan']['validated_raf_plus_fault']} validated, {rep['b_plan']['screen_eligible_raf_plus_fault']} screen-eligible.",
        "",
        "## Reverse-applied fixes",
        "",
        _table(
            [
                ["Mined candidates since 2023-01-01", raf.get("mined")],
                ["Excluded (fix commit already used live)", raf["excluded"]],
                ["Processed", raf["processed"]],
                ["Reverse-apply OK", f"{raf['reverse_apply_ok']} ({', '.join(f'{k}: {v}' for k, v in sorted(raf['reverse_apply_ok_by_mode'].items()))})"],
                ["Validated 3×", f"{raf['validated']} ({', '.join(f'{k}: {v}' for k, v in sorted(raf['validated_by_mode'].items()))})"],
                ["Yield (validated / processed)", raf["yield_validated_over_processed"]],
                ["Parent failure kinds", ", ".join(f"{k}: {v}" for k, v in sorted(raf["parent_failure_kinds"].items()))],
                ["Tasks with visible start failures", len(raf["visible_start_failures"])],
            ],
            ["Stage", "Count"],
        ),
        "",
        "Rejected by reason:",
        "",
        _table(sorted(raf["rejected_by_reason"].items()), ["Stage:reason", "Count"]),
        "",
        "## Log- and profiling-heavy tasks",
        "",
        f"Templates processed: {lp['templates']}; validated: {lp['validated']}.",
        "",
        _table(sorted(lp["validated_by_kind"].items()), ["Kind/variant", "Validated"]),
        "",
    ]
    if lp["rejected_by_reason"]:
        parts += ["Rejected by reason:", "", _table(sorted(lp["rejected_by_reason"].items()), ["Stage:reason", "Count"]), ""]
    parts += [
        "## Fault injection",
        "",
        f"Candidates evaluated: {fi['candidates']}; validated: {fi['validated']}; dry-run prompts written: {fi['prompts_written']}.",
        "",
    ]
    if fi["rejected_by_reason"]:
        parts += [_table(sorted(fi["rejected_by_reason"].items()), ["Stage:reason", "Count"]), ""]
    parts += [
        "## Semantic screen",
        "",
        _table(
            [[name, s["screened"], s["eligible"], ", ".join(f"{k}: {v}" for k, v in sorted(s["flags"].items())) or "-"]
             for name, s in (("raf", raf["screen"]), ("logprof", lp["screen"]), ("fault_injection", fi["screen"]))],
            ["Source", "Screened", "Eligible", "Flags"],
        ),
        "",
        "## Validated tasks",
        "",
        _table(
            [[t["task_id"], t["stratum"], t["kind"], str(t["label"] or "")[:70], t["parent_failure_kind"], t["f2p"],
              t["visible_start_failures"], t["timing_margin"] if t["timing_margin"] is not None else "-",
              "yes" if t["screen_eligible"] else ("no: " + "; ".join(r.split(":", 1)[0] for r in t["screen_reasons"]))]
             for t in rep["tasks"]],
            ["Task", "Stratum", "Kind/mode", "Fix subject / template", "Start failure", "F2P", "Visible start failures", "Timing margin", "Screen"],
        ),
        "",
    ]
    return "\n".join(parts)


def write_supply_report(out_root: Path = DEFAULT_OUT_ROOT, supply_dir: Path = DEFAULT_SUPPLY_DIR, *, notes: str = "") -> tuple[Path, Path]:
    rep = build_supply_report(out_root, supply_dir)
    supply_dir = Path(supply_dir)
    supply_dir.mkdir(parents=True, exist_ok=True)
    jp, mp = supply_dir / "report.json", supply_dir / "report.md"
    jp.write_text(json.dumps(rep, indent=2) + "\n", encoding="utf-8")
    mp.write_text(render_supply_report_md(rep) + (("\n" + notes.strip() + "\n") if notes.strip() else ""), encoding="utf-8")
    return mp, jp


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Write the task-supply report")
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT_ROOT)
    ap.add_argument("--supply-dir", type=Path, default=DEFAULT_SUPPLY_DIR)
    ap.add_argument("--notes", type=Path, default=None, help="markdown appended to report.md")
    args = ap.parse_args(argv)
    notes = args.notes.read_text(encoding="utf-8") if args.notes else ""
    mp, jp = write_supply_report(args.out, args.supply_dir, notes=notes)
    print(mp, jp)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

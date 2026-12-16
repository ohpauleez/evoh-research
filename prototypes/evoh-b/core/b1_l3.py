"""Phase 4 L3: B1 v2 on the recorded analyses of an author study (`evoh live-check b1-l3`).

The analyses are the shared pre-propose analysis (`pre_r1`) of each of a study's tasks and each author arm's
post-probe analysis (`post_probe_r1`), rebuilt from disk exactly as `core/b1_rerun.py` does. They run under the live
B1 configuration (`pilot.make_adaptive_analyzer`), with each run's workspace rebuilt from the task start state, so the
change model reads file contents and not only hunk headers.

Everything study-specific comes from the spec file (`--spec`, schema `evoh-b.b1_l3_spec/v1`, `core/study_spec.py`),
stored with the study's results:
- `study_root` and `tasks_root` (relative to the spec file);
- `rubric`: per analysis key `TASK/ARM/TAG`, the decisive `difference` and the term `groups` that screen for it
  (a group is hit when any of its terms occurs, case-insensitively; named = every group hit);
- `gates`: `complete_rate` (share of `complete` analyses) and `cost_per_analysis_usd`.

The criteria (docs/evoh_prototypeB.md, Phase 4 row): the `complete` share meets the gate, the decisive difference is
named, the cost per analysis meets the gate, and no effect is claimed without intervention evidence. The decisive
difference is fixed in the rubric before the run, screened by term groups and then confirmed by reading the reports.
- `named_by_root` counts only the root's own answer.
- `present_in_report` also counts the deterministic layer.

Spend control: one journaled ledger per analysis, with one `SpendGuard` over all of them on every model call and
before each analysis. Unknown costs are charged the allowance. A finished analysis (`result.json`) is not re-run; an
interrupted one restarts and keeps its earlier spend.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import dataclasses
from dataclasses import dataclass, field
import json
from pathlib import Path
import re
import threading
import time
from typing import Any, Mapping, Sequence

from .b1_analyzer import ALLOWED_B1_V2_LABELS, build_evidence_bundle_from_runs
from .b1_rerun import _jobs
from .config import ModelRef, load_config
from .gateway import OpenCodeGatewayService
from .ledger import BudgetLedger, ObservableUnits
from .pilot import SpendCapReached, SpendGuard, make_adaptive_analyzer
from .recorded_runs import RecordedRun
from .recursion_v2 import default_render_report
from .study_spec import SpecError, add_config_args, add_spec_arg, config_from_args, load_spec, public_view, require, resolve_path

SPEC_SCHEMA = "evoh-b.b1_l3_spec/v1"


@dataclass(frozen=True)
class B1L3Spec:
    """A study's B1 L3 inputs, rubric and gates (see the module docs)."""

    study_root: Path
    tasks_root: Path
    rubric: Mapping[str, Mapping[str, Any]]
    complete_gate: float
    cost_gate_usd: float
    source: str = ""
    raw: Mapping[str, Any] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path | str) -> "B1L3Spec":
        spec = load_spec(path, SPEC_SCHEMA)
        rubric = require(spec, "rubric")
        for key, rub in rubric.items():
            if len(str(key).split("/")) != 3 or not isinstance(rub, Mapping) or not rub.get("groups") \
                    or not all(isinstance(g, list) and g for g in rub["groups"]):
                raise SpecError(f"{path}: rubric entry {key!r} needs a TASK/ARM/TAG key and non-empty term groups")
        gates = require(spec, "gates")
        return cls(study_root=resolve_path(spec, "study_root"), tasks_root=resolve_path(spec, "tasks_root"),
                   rubric={str(k): dict(v) for k, v in rubric.items()}, complete_gate=float(gates["complete_rate"]),
                   cost_gate_usd=float(gates["cost_per_analysis_usd"]), source=str(spec["_spec_path"]),
                   raw=public_view(spec))


def match_rubric(rubric: Mapping[str, Mapping[str, Any]], key: str, text: str) -> dict[str, Any]:
    """Which term groups of `key`'s decisive difference `text` mentions (case-insensitive); named = all groups hit."""
    rub = rubric.get(key)
    if rub is None:
        return {"named": None, "matched": []}
    low = text.lower()
    matched = [next((t for t in g if t.lower() in low), None) for g in rub["groups"]]
    return {"named": all(m is not None for m in matched), "matched": matched}


class _LedgerSet:
    """The records of every analysis ledger, so one `SpendGuard` covers the whole measurement."""

    def __init__(self) -> None:
        self._ledgers: dict[str, BudgetLedger] = {}
        self._lock = threading.Lock()

    def add(self, key: str, ledger: BudgetLedger) -> None:
        with self._lock:
            self._ledgers[key] = ledger

    def records(self) -> list[dict[str, Any]]:
        with self._lock:
            ledgers = list(self._ledgers.values())
        return [r for led in ledgers for r in led.records()]


def _units() -> ObservableUnits:
    return ObservableUnits(requests=500, max_output_tokens=5_000_000, wall_seconds=500_000.0)


def _load_ledger(journal: Path) -> BudgetLedger:
    return BudgetLedger.load(journal, _units()) if journal.is_file() else BudgetLedger(_units(), journal_path=journal)


def _materialized(run: RecordedRun, task_ws: Path, ws_root: Path) -> RecordedRun:
    """`run` whose view points at its workspace rebuilt from the task start state (once per run id)."""
    dest = ws_root / run.view.run_id
    if not (dest / ".evoh_materialized").is_file():
        run.materialize_workspace(task_ws, dest)
        (dest / ".evoh_materialized").write_text("ok\n", encoding="utf-8")
    view = dataclasses.replace(run.view, workspace_dir=dest)
    return dataclasses.replace(run, view=view, workspace_dir=dest)


def score_analysis(key: str, report: Mapping[str, Any], final_answer: Mapping[str, Any] | None,
                   turns: Sequence[Mapping[str, Any]], *, rubric: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """The L3 criteria for one analysis, from its validated report, the root's raw answer and its turn logs."""
    rows = list(report.get("edit_rows") or ())
    labels = [str(r.get("label")) for r in rows]
    raw_text = str((final_answer or {}).get("text") or "")
    parsed = (final_answer or {}).get("parsed") or {}
    attempted = 0
    for item in parsed.get("edit_results") or ():
        try:
            lab = json.loads(str(item.get("raw") or "{}")).get("label")
        except (json.JSONDecodeError, AttributeError):
            lab = None
        attempted += lab == "intervention-supported"
    report_text = json.dumps({k: report.get(k) for k in ("run_observations", "cross_run_relations", "shared_failures")},
                             default=str) + json.dumps([r.get("mechanism_hypothesis") for r in rows])
    by_root = match_rubric(rubric, key, raw_text)
    in_report = match_rubric(rubric, key, report_text + raw_text)
    return {
        "status": report.get("status"),
        "root_turns": len(turns),
        "cut_off_turns": sum(1 for t in turns if t.get("cut_off")),
        "failed_turns": sum(1 for t in turns if t.get("exec_failed") or t.get("root_error")),
        "final_answer": bool(final_answer),
        "call_counts": dict(report.get("call_counts") or {}),
        "edit_rows": len(rows),
        "labels": labels,
        "label_violations": sum(1 for lab in labels if lab not in ALLOWED_B1_V2_LABELS),
        "intervention_supported_rows": sum(1 for lab in labels if lab == "intervention-supported"),
        "rows_with_intervention_evidence": sum(1 for r in rows if r.get("intervention_evidence")),
        "effect_claims_attempted": attempted,
        "pointers_unresolved": len((report.get("pointer_validation") or {}).get("unresolved") or ()),
        "extraction_failures": list(report.get("extraction_failures") or ())[:8],
        "decisive_difference": rubric.get(key, {}).get("difference"),
        "named_by_root": by_root["named"],
        "named_by_root_terms": by_root["matched"],
        "present_in_report": in_report["named"],
    }


def summarize(results: Sequence[Mapping[str, Any]], *, spent_usd: float, cap_usd: float, analyses: int,
              complete_gate: float, cost_gate_usd: float) -> dict[str, Any]:
    done = [r for r in results if "status" in r]
    n = max(1, int(analyses))
    complete = sum(1 for r in done if r["status"] == "complete")
    costs = [float(r["charged_usd"]) for r in done]
    return {
        "analyses": analyses,
        "ran": len(done),
        "complete": complete,
        "complete_rate": round(complete / n, 3),
        "gate_complete": complete / n >= complete_gate,
        "complete_gate": complete_gate,
        "named_by_root": sum(1 for r in done if r.get("named_by_root")),
        "present_in_report": sum(1 for r in done if r.get("present_in_report")),
        "cost_max_usd": round(max(costs), 4) if costs else None,
        "cost_mean_usd": round(sum(costs) / len(costs), 4) if costs else None,
        "within_cost_gate": sum(1 for c in costs if c <= cost_gate_usd),
        "gate_cost": bool(costs) and all(c <= cost_gate_usd for c in costs) and len(costs) == analyses,
        "cost_gate_usd": cost_gate_usd,
        "label_violations": sum(r.get("label_violations", 0) for r in done),
        "intervention_supported_rows": sum(r.get("intervention_supported_rows", 0) for r in done),
        "effect_claims_attempted": sum(r.get("effect_claims_attempted", 0) for r in done),
        "gate_labels": all(r.get("label_violations", 0) == 0 and r.get("intervention_supported_rows", 0) == 0
                           and r.get("rows_with_intervention_evidence", 0) == 0 for r in done),
        "cut_off_turns": sum(r.get("cut_off_turns", 0) for r in done),
        "final_answers": sum(1 for r in done if r.get("final_answer")),
        "skipped": [r["key"] for r in results if "skipped" in r],
        "errors": [r["key"] for r in results if "error" in r],
        "spent_usd": round(spent_usd, 4),
        "cap_usd": cap_usd,
    }


def render_md(out: Mapping[str, Any]) -> str:
    s = out["summary"]
    lines = [
        f"# B1 v2 L3 on {s['analyses']} recorded analyses",
        "",
        f"Mode: {out['mode']}. Root `{out['roles']['rlm_root']}`, sub-calls `{out['roles']['rlm_sub']}`. "
        f"Spent ${s['spent_usd']:.2f} of ${s['cap_usd']:.2f}. Spec `{out.get('spec')}`.",
        "",
        "| Criterion | Result | Gate |",
        "|---|---|---|",
        f"| complete | {s['complete']} / {s['analyses']} | ≥ {s['complete_gate']:.0%} → {'pass' if s['gate_complete'] else 'fail'} |",
        f"| decisive difference named by the root | {s['named_by_root']} / {s['analyses']} | screened, then read |",
        f"| … present in the report (incl. deterministic layer) | {s['present_in_report']} / {s['analyses']} | |",
        f"| cost per analysis ≤ ${s['cost_gate_usd']:.2f} | {s['within_cost_gate']} / {s['analyses']} "
        f"(max ${s['cost_max_usd'] or 0:.3f}, mean ${s['cost_mean_usd'] or 0:.3f}) | {'pass' if s['gate_cost'] else 'fail'} |",
        f"| no effect claim without intervention evidence | {s['intervention_supported_rows']} supported rows; "
        f"{s['effect_claims_attempted']} attempted in raw answers | {'pass' if s['gate_labels'] else 'fail'} |",
        "",
        "| Analysis | Status | Turns (cut off) | Final answer | Named (root / report) | Charged $ | Extraction failures |",
        "|---|---|---|---|---|---:|---|",
    ]
    for r in out["analyses"]:
        if "status" not in r:
            lines.append(f"| `{r['key']}` | {r.get('skipped') or r.get('error')} | | | | | |")
            continue
        lines.append(
            f"| `{r['key']}` | {r['status']} | {r.get('root_turns')} ({r.get('cut_off_turns')}) | {r.get('final_answer')} | "
            f"{r.get('named_by_root')} / {r.get('present_in_report')} | {float(r.get('charged_usd') or 0):.3f} | "
            f"{'; '.join(str(x)[:60] for x in (r.get('extraction_failures') or [])[:3])} |"
        )
    return "\n".join(lines) + "\n"


def run_b1_l3(
    out_dir: Path,
    *,
    spec: B1L3Spec,
    study_root: Path | None = None,
    tasks_root: Path | None = None,
    workspaces_dir: Path | None = None,
    only: Sequence[str] | None = None,
    cap_usd: float = 6.0,
    margin_usd: float = 0.5,
    workers: int = 3,
    roles: Mapping[str, ModelRef] | None = None,
    custom_providers: Mapping[str, Any] | None = None,
    mode: str = "live",
) -> dict[str, Any]:
    """Run (or reuse) every rubric analysis of `spec` under `out_dir`; `study_root`/`tasks_root` override the spec's."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    study_root = Path(study_root) if study_root else spec.study_root
    tasks_root = Path(tasks_root) if tasks_root else spec.tasks_root
    rubric = spec.rubric
    ws_root = Path(workspaces_dir) if workspaces_dir else out_dir / "_workspaces"
    report_in = json.loads((Path(study_root) / "study_report.json").read_text(encoding="utf-8"))
    roles = dict(roles or load_config().roles)
    jobs = [j for j in _jobs(Path(study_root), list(report_in["tasks"]))
            if not only or f"{j['task_id']}/{j['arm']}/{j['tag']}" in set(only)]
    unscored = sorted(f"{j['task_id']}/{j['arm']}/{j['tag']}" for j in jobs
                      if f"{j['task_id']}/{j['arm']}/{j['tag']}" not in rubric)
    if unscored:
        raise SpecError(f"{spec.source}: no rubric entry for the study's analyses {unscored}")
    ledgers = _LedgerSet()
    guard = SpendGuard(ledgers, cap_usd=cap_usd, margin_usd=margin_usd)  # type: ignore[arg-type]
    for job in jobs:  # earlier attempts' spend counts from the start
        journal = out_dir / job["task_id"] / f"{job['arm']}-{job['tag']}" / "ledger.jsonl"
        if journal.is_file():
            ledgers.add(f"{job['task_id']}/{job['arm']}/{job['tag']}", _load_ledger(journal))

    def _wdir(job: Mapping[str, Any]) -> Path:
        return out_dir / job["task_id"] / f"{job['arm']}-{job['tag']}"

    # Analyses of one task share its base runs: rebuild each run's workspace once, before the workers start.
    built: dict[str, RecordedRun | str] = {}
    for job in jobs:
        if (_wdir(job) / "result.json").is_file():
            continue
        for r in job["runs"]:
            if r.view.run_id not in built:
                try:
                    built[r.view.run_id] = _materialized(r, Path(tasks_root) / job["task_id"] / "workspace",
                                                         ws_root / job["task_id"])
                except (ValueError, OSError) as exc:
                    built[r.view.run_id] = f"workspace rebuild failed for {r.view.run_id}: {exc}"[:400]

    def run(job: dict[str, Any]) -> dict[str, Any]:
        key = f"{job['task_id']}/{job['arm']}/{job['tag']}"
        wdir = _wdir(job)
        if (wdir / "result.json").is_file():
            return json.loads((wdir / "result.json").read_text(encoding="utf-8"))
        failed = [b for r in job["runs"] if isinstance(b := built[r.view.run_id], str)]
        if failed:
            return {"key": key, "error": failed[0]}
        try:
            guard("analysis", key)
        except SpendCapReached as exc:
            return {"key": key, "skipped": str(exc)}
        wdir.mkdir(parents=True, exist_ok=True)
        runs = [built[r.view.run_id] for r in job["runs"]]
        bundle = build_evidence_bundle_from_runs(
            task_id=job["task_id"], runs=[r.view for r in runs],
            signals_by_run={r.view.run_id: r.signals for r in runs},
            traces_by_run={r.view.run_id: r.trace for r in runs if r.trace is not None},
            interventions=job["interventions"], stage_tag=job["tag"],
        )
        ledger = _load_ledger(wdir / "ledger.jsonl")
        ledgers.add(key, ledger)
        turns_dir = wdir / "turns"
        if turns_dir.is_dir():  # an interrupted attempt: start over, its spend stays in the ledger
            for f in turns_dir.glob("*"):
                f.unlink()
        t0 = time.monotonic()
        try:
            with OpenCodeGatewayService(
                workspace_dir=wdir / "gw" / "ws", state_root=wdir / "gw" / "state", model=roles["rlm_root"],
                plugin_mode="record", seed_copilot=custom_providers is None, custom_providers=custom_providers,
                extra_permissions=({"action": "shell", "resource": "*", "effect": "deny"},
                                   {"action": "edit", "resource": "*", "effect": "deny"}),
            ) as client:
                client.ledger, client.before_call = ledger, guard
                analyzer = make_adaptive_analyzer(ledger=ledger, roles=roles, task_id=key, client=client,
                                                  replayed=False, log_dir=turns_dir)
                rep = analyzer.analyze(bundle)
        except Exception as exc:
            return {"key": key, "error": f"{type(exc).__name__}: {exc}"[:600], "wall_s": round(time.monotonic() - t0, 1),
                    "charged_usd": round(sum(guard.charge(r) for r in ledger.records()), 4)}
        rep_d = rep.to_dict()
        (wdir / "report.md").write_text(default_render_report(rep), encoding="utf-8")
        (wdir / "report.json").write_text(json.dumps(rep_d, indent=2, default=str) + "\n", encoding="utf-8")
        turn_files = sorted(turns_dir.glob("*.turn*.json"), key=lambda f: int(re.findall(r"turn(\d+)", f.name)[-1]))
        turns = [json.loads(f.read_text(encoding="utf-8")) for f in turn_files]
        fa_files = sorted(turns_dir.glob("*.final_answer.json"))
        final = json.loads(fa_files[0].read_text(encoding="utf-8")) if fa_files else None
        res = {"key": key, "task_id": job["task_id"], "arm": job["arm"], "tag": job["tag"],
               **score_analysis(key, rep_d, final, turns, rubric=rubric),
               "spend_capped": any("spend guard" in str(x) for x in rep_d.get("extraction_failures") or ()),
               "cost_usd": round(sum(float(r.get("copilot_cost_usd") or 0) for r in ledger.records()), 4),
               "charged_usd": round(sum(guard.charge(r) for r in ledger.records()), 4),
               "wall_s": round(time.monotonic() - t0, 1)}
        if not res["spend_capped"]:
            (wdir / "result.json").write_text(json.dumps(res, indent=2, default=str) + "\n", encoding="utf-8")
        return res

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        results = list(pool.map(run, jobs))
    spent = guard.spent()
    out = {
        "mode": mode,
        "spec": spec.source,
        "study_root": str(study_root),
        "roles": {k: roles[k].canonical for k in ("rlm_root", "rlm_sub")},
        "rubric": dict(rubric),
        "analyses": results,
        "summary": summarize(results, spent_usd=spent, cap_usd=cap_usd, analyses=len(rubric),
                             complete_gate=spec.complete_gate, cost_gate_usd=spec.cost_gate_usd),
    }
    (out_dir / "b1_l3.json").write_text(json.dumps(out, indent=2, default=str) + "\n", encoding="utf-8")
    (out_dir / "b1_l3.md").write_text(render_md(out), encoding="utf-8")
    return out


class _B1MockResponder:
    """`--mock`: turn 1 of each root is cut off at the output limit, turn 2 assembles an answer that tries an
    unsupported effect claim; sub-calls answer with a fixed observation."""

    def __call__(self, body: Mapping[str, Any]) -> Any:
        from .mock_provider import Step, system_text

        if "root orchestrator of the EvoH B1" not in system_text(body):
            return Step("text", json.dumps({"observation": "mock observation", "pointers": []}))
        user = "\n".join(str(m.get("content")) for m in body.get("messages") or () if m.get("role") == "user")
        turn = int((re.findall(r"# ROOT TURN (\d+)/", user) or ["1"])[-1])
        if turn == 1 and "NOT RUN" not in user:
            return Step("text", "```repl\nimport json\nsummaries = {r['label']: (\n")
        return Step("text", (
            "```repl\nimport json\nobs = llm_query('Summarize the runs as JSON.')\n"
            "answer['content'] = json.dumps({\n"
            "  'run_summaries': {r['label']: obs for r in context['runs']},\n"
            "  'edit_results': [{'edit_id': i['intervention_id'], 'error': '', 'raw': json.dumps({\n"
            "      'mechanism_hypothesis': 'mock', 'label': 'intervention-supported', 'direction': 'positive',\n"
            "      'confidence': 0.9, 'supporting_pointers': [], 'contradicting_pointers': []})}\n"
            "    for i in context['interventions']],\n"
            "  'sub_errors': [], 'inspected_runs': [r['label'] for r in context['runs']], 'omitted_slices': []})\n"
            "answer['ready'] = True\n```"
        ))


def cmd_b1_l3(args: Any) -> int:
    spec = B1L3Spec.load(args.spec)
    cfg = config_from_args(args)
    mock = None
    roles: dict[str, ModelRef] = dict(cfg.roles)
    providers = None
    if args.mock:
        from .mock_provider import MODEL_ID, PROVIDER_ID, MockProvider

        mock = MockProvider(_B1MockResponder()).start()
        providers = mock.provider_config()
        roles["rlm_root"] = ModelRef(provider_id=PROVIDER_ID, model_id=MODEL_ID, variant="high")
        roles["rlm_sub"] = ModelRef(provider_id=PROVIDER_ID, model_id=MODEL_ID, variant="medium")
    try:
        out = run_b1_l3(Path(args.out_dir), spec=spec, study_root=Path(args.study) if args.study else None,
                        tasks_root=Path(args.tasks_root) if args.tasks_root else None,
                        workspaces_dir=Path(args.workspaces_dir) if args.workspaces_dir else None, only=args.only,
                        cap_usd=args.cap_usd, margin_usd=args.margin_usd, workers=args.workers, roles=roles,
                        custom_providers=providers, mode="mock" if args.mock else "live")
    finally:
        if mock is not None:
            mock.stop()
    print(json.dumps(out["summary"], indent=2, sort_keys=True, default=str))
    return 0 if not out["summary"]["errors"] else 1


def add_b1_l3_parser(lsub: Any) -> None:
    p = lsub.add_parser("b1-l3", help="Phase 4 L3: B1 v2 on the recorded analyses of an author study, scored by a spec "
                                      "file's rubric (live rlm_root and rlm_sub roles unless --mock)")
    add_spec_arg(p, f"{SPEC_SCHEMA}: study and tasks roots, rubric, gates")
    p.add_argument("--out-dir", required=True)
    p.add_argument("--study", default=None, help="override the spec's study root")
    p.add_argument("--tasks-root", default=None, help="override the spec's task bundle root")
    p.add_argument("--workspaces-dir", default=None, help="where rebuilt run workspaces go (default: <out-dir>/_workspaces)")
    p.add_argument("--only", action="append", help="analysis key TASK/ARM/TAG (repeatable; default: every rubric entry)")
    p.add_argument("--cap-usd", type=float, default=6.0)
    p.add_argument("--margin-usd", type=float, default=0.5)
    p.add_argument("--workers", type=int, default=3)
    p.add_argument("--mock", action="store_true", help="zero spend: the local mock model as root and sub-calls")
    add_config_args(p)
    p.set_defaults(func=cmd_b1_l3)

"""Measure symptom-reproduction probes against recorded selection decisions (author-study output).

Per task: write probes from the brief (answer-free), run them on every recorded candidate, relate
probe scores to hidden outcomes, and for every recorded selection decision whose eligible pool
held runs with different hidden outcomes ("informative"):

- the probe *gate*: keep only the eligible candidates with the best probe score;
- the probe *dominance* gate of Fitness v2 (`fitness.probe_dominance_filter`): remove a candidate only when
  another passes a strict superset of the task's valid readings (abstains on alternative readings);
- the selector re-run twice in fresh sessions with identical anonymization: plain (control) and
  with each candidate's `probe.md` beside its `checks.md`.

Hidden outcomes are read from the study report only to score decisions afterwards; nothing hidden
reaches the probe writer, the probes or the selector.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import shutil
import tempfile
import time
from typing import Any, Mapping, Sequence

from . import h2_selection as S
from . import prompts_v2 as P
from .author_study import StudyGuard
from .config import ModelRef, load_config
from .fitness import dominance_from_statuses
from .improver_adapter import GatewayProposer
from .ledger import BudgetLedger, ObservableUnits, SpendCapReached
from .recorded_runs import RecordedRun, load_study_task
from .substrate_v2 import RunView
from .symptom_probe import ProbeSet, evaluate_candidates, render_probe_evidence, write_probes
from .tasks import PreparedJavaTask


def _bundle(report: Mapping[str, Any], task_id: str) -> Path:
    for b in report["config"]["task_bundles"]:
        if Path(b).name == task_id:
            return Path(b)
    raise KeyError(f"no task bundle for {task_id} in the study config")


def _relabel(rv: RunView, label: str) -> RunView:
    return RunView(**{**rv.__dict__, "label": label})


def _hidden(report: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for row in report.get("runs") or ():
        h = row.get("hidden") or {}
        out[row["run_id"]] = {
            "f2p": h.get("f2p_fraction"),
            "t0": row.get("t0_mandatory_passed"),
            "hidden_passed": row.get("hidden_passed"),
        }
    return out


def selection_pools(st: Any) -> dict[str, dict[str, Any]]:
    """decision → {"labels": {pool label: RecordedRun}, "record": selection record, "pool_kind"}."""
    base = {r.view.label: r for r in st.base}
    out: dict[str, dict[str, Any]] = {}
    for key, rec in st.selections.items():
        labels: dict[str, RecordedRun] = {}
        for lbl in rec.get("pool_labels") or ():
            if lbl in base:
                labels[lbl] = base[lbl]
            elif key == "cross" and lbl.startswith("cand_"):
                arm = lbl[len("cand_"):]
                if "c1" in st.arms.get(arm, {}):
                    labels[lbl] = st.arms[arm]["c1"]
            elif ":" in key:
                arm = key.split(":", 1)[0]
                if lbl in st.arms.get(arm, {}):
                    labels[lbl] = st.arms[arm][lbl]
        tag = key.split(":", 1)[-1]
        out[key] = {"labels": labels, "record": rec, "pool_kind": "finals" if tag == "r0" else "mixed"}
    return out


_pools = selection_pools


def dominance_decision(
    eligible_statuses: Mapping[str, Mapping[str, Any]], valid_readings: Sequence[str], hidden: Mapping[str, Any]
) -> dict[str, Any]:
    """Fitness v2 probe dominance on one recorded decision, scored against the hidden outcomes afterwards."""
    dom = dominance_from_statuses(eligible_statuses, valid_readings)
    known = [v for v in hidden.values() if v is not None]
    best = max(known) if known else None
    return {
        "dominance_kept": list(dom.kept),
        "dominance_removed": list(dom.eliminated),
        "dominance_abstained": dom.abstained,
        "dominance_reason": dom.reason,
        "dominance_removed_hidden_best": any(hidden.get(lbl) == best for lbl in dom.eliminated) if best is not None else None,
    }


def probe_study(
    study_root: Path,
    out_dir: Path,
    *,
    task_ids: Sequence[str] | None = None,
    cap_usd: float = 6.0,
    margin_usd: float = 0.5,
    attempts: int = 3,
    live_selection: bool = True,
    workers: int = 4,
    repo_config: Path | None = None,
    probe_writer: str | None = None,
) -> dict[str, Any]:
    study_root, out_dir = Path(study_root), Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    report = json.loads((study_root / "study_report.json").read_text(encoding="utf-8"))
    tids = list(task_ids or report["tasks"])
    roles = dict(load_config(Path(repo_config) if repo_config else None).roles)
    roles["probe_writer"] = ModelRef.parse(probe_writer) if probe_writer else roles["selector"]
    ledger = BudgetLedger(ObservableUnits(requests=10_000, max_output_tokens=90_000_000, wall_seconds=90_000_000.0))
    guard = StudyGuard(ledger, cap_usd=cap_usd, margin_usd=margin_usd)
    hidden = _hidden(report)
    results: dict[str, Any] = {"study_root": str(study_root), "probe_writer": roles["probe_writer"].canonical,
                               "selector": roles["selector"].canonical, "tasks": {}}

    def proposer(audit: Path, prefix: str) -> GatewayProposer:
        return GatewayProposer(
            service=None, client=None, role_models=roles, ledger=ledger, audit_dir=audit,
            plugin_mode="record", seed_copilot=True, before_call=lambda r, l: guard(r, l), label_prefix=prefix,
        )

    for tid in tids:
        t0 = time.monotonic()
        task = PreparedJavaTask.load(_bundle(report, tid))
        brief = Path(task.brief_hard_path).read_text(encoding="utf-8")
        tdir = out_dir / tid
        res: dict[str, Any] = {}
        results["tasks"][tid] = res
        cached = tdir / "probes" / "probe_set.json"
        try:
            if cached.is_file():
                probes = ProbeSet.from_dict(json.loads(cached.read_text(encoding="utf-8")))
            else:
                probes = write_probes(task, proposer(tdir / "probe_audit", "probe."), tdir / "probes", brief=brief, attempts=attempts)
        except SpendCapReached as exc:
            res["stopped_by_spend_guard"] = str(exc)
            break
        res["probes"] = {
            "symptom_kind": probes.symptom_kind,
            "attempts": probes.attempts,
            "cost_usd": probes.cost_usd,
            "error": probes.error,
            "readings": [
                {k: getattr(r, k) for k in ("reading_id", "class_fqn", "description", "valid", "exact", "match_score", "parent_status")}
                for r in probes.readings
            ],
            "scoring_readings": [r.reading_id for r in probes.scoring_readings()],
        }
        if not probes.scoring_readings():
            continue

        st = load_study_task(study_root, tid)
        cands: dict[str, RecordedRun] = {r.view.label: r for r in st.base}
        for arm, runs in st.arms.items():
            for lbl, r in runs.items():
                cands[f"{arm}:{lbl}"] = r
        ws = {}
        rebuild_root = Path(tempfile.mkdtemp(prefix="evoh-probe-ws-"))
        for lbl, r in cands.items():
            try:
                ws[lbl] = r.materialize_workspace(task.workspace_dir, rebuild_root / lbl.replace(":", "_"))
            except ValueError as exc:
                res.setdefault("workspace_errors", {})[lbl] = str(exc)[:300]
        try:
            scores = evaluate_candidates(task, probes, ws, workers=workers, log_dir=tdir / "candidate_logs")
        finally:
            shutil.rmtree(rebuild_root, ignore_errors=True)
        table = []
        for lbl, r in sorted(cands.items()):
            h = hidden.get(r.view.run_id, {})
            sc = scores.get(lbl, {})
            table.append({"label": lbl, "run_id": r.view.run_id, "hidden_f2p": h.get("f2p"), "t0": h.get("t0"),
                          "probe_score": sc.get("score"), "probe_passed": sc.get("passed"), "probe_n": sc.get("n"),
                          "statuses": {k: v["status"] for k, v in (sc.get("readings") or {}).items()}})
        res["candidates"] = table

        decisions = []
        for key, pool in sorted(selection_pools(st).items()):
            rec = pool["record"]
            excluded = set(rec.get("filtered_by_t0") or ()) | set(rec.get("dropped") or ())
            if rec.get("gate_relaxed"):
                excluded = set(rec.get("dropped") or ())
            eligible = {lbl: r for lbl, r in pool["labels"].items() if lbl not in excluded}
            hv = {lbl: hidden.get(r.view.run_id, {}).get("f2p") for lbl, r in eligible.items()}
            known = {k: v for k, v in hv.items() if v is not None}
            best = max(known.values()) if known else None
            informative = len(set(known.values())) > 1
            ps = {}
            for lbl, r in eligible.items():
                cand_key = next((k for k, c in cands.items() if c.view.run_id == r.view.run_id), None)
                ps[lbl] = (scores.get(cand_key) or {}).get("score") if cand_key else None
            top = max((v for v in ps.values() if v is not None), default=None)
            kept = sorted(l for l, v in ps.items() if v is not None and v == top)
            chosen = rec.get("chosen_label")
            statuses: dict[str, dict[str, Any]] = {}
            for lbl, r in eligible.items():
                cand_key = next((k for k, c in cands.items() if c.view.run_id == r.view.run_id), None)
                statuses[lbl] = {k: v["status"] for k, v in ((scores.get(cand_key) or {}).get("readings") or {}).items()}
            d: dict[str, Any] = {
                "decision": key,
                "eligible": sorted(eligible),
                "hidden": hv,
                "probe": ps,
                "informative": informative,
                "original_choice": chosen,
                "original_correct": (hv.get(chosen) == best) if informative and chosen in hv else None,
                "gate_kept": kept,
                "gate_correct": all(hv.get(k) == best for k in kept) if informative and kept else None,
                "gate_discriminates": len(kept) < len(eligible),
                **dominance_decision(statuses, [r.reading_id for r in probes.scoring_readings()], hv),
            }
            if informative and live_selection and len(eligible) > 1:
                views = {lbl: _relabel(r.view, lbl) for lbl, r in eligible.items()}
                evidence = {
                    lbl: {"probe.md": render_probe_evidence(probes, scores.get(next(k for k, c in cands.items() if c.view.run_id == r.view.run_id), {}))}
                    for lbl, r in eligible.items()
                }
                def select(variant: str, extra: Mapping[str, Mapping[str, str]] | None) -> dict[str, Any]:
                    prop = proposer(tdir / "selection_audit" / variant, f"{key.replace(':', '-')}.{variant}.")
                    try:
                        sel = S.run_selection(
                            task_id=tid, mode=P.MODE_ADAPTED, tag=key.replace(":", "-"), k=len(views),
                            candidates=views, task_prompt=brief, source_dir=task.workspace_dir, proposer=prop,
                            work_dir=tdir / "selections" / variant, pool_kind=pool["pool_kind"], t0_evidence=True,
                            extra_evidence=extra,
                        )
                    except SpendCapReached as exc:
                        return {"stopped_by_spend_guard": str(exc)}
                    return {"chosen": sel.chosen_label, "correct": hv.get(sel.chosen_label) == best,
                            "fallback": sel.fallback, "why": sel.why[:800], "usd": sel.usd}

                with ThreadPoolExecutor(max_workers=2) as pool_ex:
                    ctrl, prb = pool_ex.map(lambda a: select(*a), [("control", None), ("probe", evidence)])
                d["rerun_control"] = ctrl
                d["rerun_probe"] = prb
            decisions.append(d)
        res["decisions"] = decisions
        res["wall_s"] = round(time.monotonic() - t0, 1)
        (tdir / "probe_eval.json").write_text(json.dumps(res, indent=2, default=str) + "\n", encoding="utf-8")

    results["spent_usd"] = guard.spent()
    results["cost_by_role"] = {
        role: round(sum(float(r["copilot_cost_usd"] or 0) for r in ledger.records() if r["role"] == role), 4)
        for role in sorted({r["role"] for r in ledger.records()})
    }
    (out_dir / "probe_eval.json").write_text(json.dumps(results, indent=2, default=str) + "\n", encoding="utf-8")
    (out_dir / "ledger.json").write_text(json.dumps(ledger.records(), indent=1, default=str) + "\n", encoding="utf-8")
    return results

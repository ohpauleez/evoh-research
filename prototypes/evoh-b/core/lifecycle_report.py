"""Lifecycle coverage of C11 programs and the improver library in recorded streams and live checks.

`evoh lifecycle-report --stream DIR [--stream DIR …] [--c11-check DIR …]` reads only recorded artifacts (staged
task artifacts, sidecar session records, sub-call envelopes, commit summaries, the published stores) and marks
each transition of the two state machines as observed (with evidence pointers) or not observed. It changes
nothing and calls no model.

C11 program: offered → listed (seed | delivered) → called → {accepted, abstained, oracle_rejected, refused,
failed}; sub-calls dispatched on the stream's model → envelope settled → reliability staged → committed per
program hash; oracle-checked sub-calls → LID condition (b) measured → B3 feature. Editor side: a candidate
tree carries a program → it is validated in a derived tree → a later run executes it as `delivered`.

Improver lesson: ablation bought → intervention-supported row → B2 candidate (or NO_ENTRY) → admitted at the
block end → consolidator update / merge / skip / archive, archive at the active cap → retrieved for a later
block's editors → exposure → cited application → outcome association; executor-bank promotion candidates.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import json
from pathlib import Path
from typing import Any, Iterable, Mapping

C11_TRANSITIONS = (
    ("c11.offered", "the executor's settings offered the program tool (`+programs` profile)"),
    ("c11.listed.seed", "the sidecar listed a seed program to the executor"),
    ("c11.listed.delivered", "the sidecar listed a program delivered by the run's tree"),
    ("c11.called", "the executor called `evoh_program`"),
    ("c11.accepted", "a call returned oracle-accepted output (see the separate verified claims)"),
    ("c11.pointers_valid", "a call's evidence pointers resolved to existing source lines"),
    ("c11.relations_valid", "a call's declaration relations matched the independent index"),
    ("c11.complete", "a call included every relevant declaration in the independent index"),
    ("c11.answer_verified", "a call's semantic answer was verified, including completeness"),
    ("c11.abstained", "a call abstained (its contract's abstention)"),
    ("c11.oracle_rejected", "the kernel oracle rejected a call's output (shown as an unverified abstention)"),
    ("c11.refused", "the sub-call envelope refused a sub-call before dispatch"),
    ("c11.failed", "a call failed to execute"),
    ("c11.subcalls_dispatched", "program sub-calls reached the provider on the stream's program_sub model"),
    ("c11.envelope_settled", "the run's sub-call envelope was settled from its journal"),
    ("c11.lid_b_measured", "LID condition (b) was measured from oracle-checked sub-calls"),
    ("c11.b3_lid_feature", "B3 saw a measured LID status (not unavailable)"),
    ("c11.reliability_staged", "program reliability staged with a task"),
    ("c11.reliability_committed", "program reliability committed per program hash"),
    ("c11.editor_program", "an editor's candidate tree carried a program"),
    ("c11.program_in_derived_tree", "a validated derived generic tree carried a program"),
    ("c11.program_inherited", "a run executed a program inherited from its parent tree"),
)
IMPROVER_TRANSITIONS = (
    ("imp.ablation.fixed", "ablations executed as a fixed main-arm step"),
    ("imp.add_one_contrast", "add-one contrasts executed after inconclusive leave-one-out on a winning bundle"),
    ("imp.harmful_stripped", "a component with negative intervention-supported evidence was stripped before promotion"),
    ("imp.ablation_bought.forced", "ablations bought by the forced qualification setting"),
    ("imp.ablation_bought.randomized", "ablations bought by B3's randomized purchase"),
    ("imp.ablation_skipped.randomized", "B3's randomized purchase skipped ablations"),
    ("imp.intervention_supported", "an ablation or add-one contrast produced an intervention-supported row"),
    ("imp.intervention_inconclusive", "an ablation or add-one contrast was inconclusive"),
    ("imp.reflection_candidate", "B2 reflection wrote a lesson candidate"),
    ("imp.reflection_no_entry", "B2 reflection answered NO_ENTRY for a component"),
    ("imp.reflection_failed", "B2 reflection failed (recorded; the task kept its other results)"),
    ("imp.admitted", "the block-end consolidator admitted a lesson (add)"),
    ("imp.updated", "the consolidator updated an existing lesson"),
    ("imp.merged", "the consolidator merged lessons"),
    ("imp.skipped", "the consolidator skipped a candidate"),
    ("imp.archived", "the consolidator archived a lesson"),
    ("imp.cap_archived", "a lesson was archived at the active cap"),
    ("imp.retrieved", "lessons were retrieved for a later block's editors"),
    ("imp.exposure", "an improver lesson's exposure channel was recorded"),
    ("imp.application", "an editor cited an applied lesson and its application was recorded"),
    ("imp.outcome_association", "an applied lesson's outcome association was recorded (positive or negative)"),
    ("imp.promotion_candidate", "an executor lesson became a promotion candidate"),
    ("imp.promoted", "an executor lesson was promoted into the improver library"),
)


class _Tally:
    def __init__(self) -> None:
        self.n: dict[str, int] = defaultdict(int)
        self.evidence: dict[str, list[str]] = defaultdict(list)

    def add(self, key: str, evidence: str, count: int = 1) -> None:
        if count <= 0:
            return
        self.n[key] += count
        if len(self.evidence[key]) < 6:
            self.evidence[key].append(evidence)


def _json(path: Path) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _session(run_dir: Path) -> dict[str, Any]:
    from .p_studies import _sidecar_session

    try:
        return _sidecar_session(Path(run_dir)) or {}
    except Exception:  # noqa: BLE001 - a missing record is "not observed", not an error
        return {}


def _program_calls(t: _Tally, session: Mapping[str, Any], where: str, sub_model: str | None, *, parent_run: bool = False) -> None:
    """`parent_run`: a base run, which executes its parent tree (a delivered program there is inherited)."""
    listed = list(session.get("programs_listed") or ())
    for src in ("seed", "delivered"):
        t.add(f"c11.listed.{src}", where, sum(1 for p in listed if p.get("source") == src))
    calls = list(session.get("program_calls") or ())
    t.add("c11.called", where, len(calls))
    for i, c in enumerate(calls, 1):
        w = f"{where}#call{i}"
        if c.get("oracle_rejected"):
            t.add("c11.oracle_rejected", w)
        elif c.get("abstained"):
            t.add("c11.abstained", w)
        elif c.get("accepted"):
            t.add("c11.accepted", w)
        claims = c.get("oracle_claims") or {}
        for claim in ("pointers_valid", "relations_valid", "complete", "answer_verified"):
            if claims.get(claim) is True and not c.get("abstained"):
                t.add(f"c11.{claim}", w)
        if int(c.get("refused_sub_calls") or 0) > 0:
            t.add("c11.refused", w)
        if not c.get("executed_ok", c.get("ok", True)):
            t.add("c11.failed", w)
        dispatched = int(c.get("sub_calls") or 0) - int(c.get("refused_sub_calls") or 0)
        if dispatched > 0 and (sub_model is None or c.get("sub_call_model") == sub_model):
            t.add("c11.subcalls_dispatched", f"{w} ({dispatched} on {c.get('sub_call_model')})", dispatched)
        if c.get("source") == "delivered" and parent_run:
            t.add("c11.program_inherited", w)


def _envelope(t: _Tally, run_dir: Path, where: str) -> None:
    env = _json(Path(run_dir) / "subcall_envelope.json") or {}
    if (env.get("settlement") or {}).get("state") == "settled":
        t.add("c11.envelope_settled", where)


def _runs_of(art: Mapping[str, Any]) -> Iterable[tuple[str, Path]]:
    for run_id, traj in sorted(((art.get("telemetry") or {}).get("trajectories") or {}).items()):
        yield run_id, Path(traj).parent


def scan_stream(t: _Tally, out: Path) -> dict[str, Any]:
    out = Path(out)
    definition = _json(out / "stream.json") or {}
    identity = definition.get("identity") or {}
    roles = identity.get("roles") or {}
    sub_model = roles.get("program_sub")
    summary: dict[str, Any] = {"stream": str(out), "blocks": [], "qualification": {k: identity.get(k) for k in (
        "seed_programs", "force_ablations", "improver_active_cap", "ablations", "max_ablation_components", "improver_seed")}}
    for blk in definition.get("blocks") or ():
        bid = blk["block_id"]
        for rec in blk["tasks"]:
            art = _json(out / "blocks" / bid / "staging" / f"{rec['task_id']}.json")
            if art is None:
                continue
            tele = art.get("telemetry") or {}
            where = f"{out.name}/{bid}/{rec['task_id']}"
            for label, s in sorted((tele.get("executor_settings") or {}).items()):
                if str((s or {}).get("profile", "")).endswith("+programs"):
                    t.add("c11.offered", f"{where}/{label}")
            for run_id, run_dir in _runs_of(art):
                sess = _session(run_dir)
                _program_calls(t, sess, f"{where}/{run_id}", sub_model, parent_run="-base" in run_id)
                _envelope(t, run_dir, f"{where}/{run_id}")
            for row in tele.get("lid") or ():
                if row.get("condition_b_passed") is not None:
                    t.add("c11.lid_b_measured", f"{where}/{row.get('run_id')}")
            for d in art.get("decisions") or ():
                feats = d.get("features") or {}
                if "lid_satisfied" in feats and feats.get("lid_satisfied") is not None:
                    t.add("c11.b3_lid_feature", f"{where}/{d.get('kind')} lid_satisfied={feats.get('lid_satisfied')}")
                if d.get("kind") == "ablation" and d.get("behavior") == "fixed":
                    t.add("imp.ablation.fixed", where)
                    if d.get("forced"):
                        t.add("imp.ablation_bought.forced", where)
                elif d.get("kind") == "add_one_contrast":
                    t.add("imp.add_one_contrast", where)
                elif d.get("kind") == "b3_purchase" and d.get("purchase_kind") == "ablation":
                    if d.get("forced"):
                        t.add("imp.ablation_bought.forced", where)
                    elif d.get("buy"):
                        t.add("imp.ablation_bought.randomized", f"{where} (p={d.get('propensity')})")
                    else:
                        t.add("imp.ablation_skipped.randomized", f"{where} (p={d.get('propensity')})")
            for comp in tele.get("harmful_components_stripped") or ():
                t.add("imp.harmful_stripped", f"{where}: {comp}")
            if tele.get("program_reliability"):
                t.add("c11.reliability_staged", where, len(tele["program_reliability"]))
            for row in tele.get("ablations") or ():
                if row.get("label") == "intervention-supported":
                    t.add("imp.intervention_supported", f"{where}: {row.get('component')}")
                else:
                    t.add("imp.intervention_inconclusive", f"{where}: {row.get('component')} ({row.get('label')})")
            if (tele.get("b2_reflection") or {}).get("failed"):
                t.add("imp.reflection_failed", f"{where}: {(tele.get('b2_reflection') or {}).get('error', '')[:120]}")
            for d in (tele.get("b2_reflection") or {}).get("decisions") or ():
                key = "imp.reflection_candidate" if d.get("decision") == "candidate" else "imp.reflection_no_entry"
                t.add(key, f"{where}: {d.get('component')}")
            for entry in tele.get("improver_retrieval") or ():
                if entry.get("selected"):
                    t.add("imp.retrieved", f"{where}: {entry.get('stage')}{entry.get('t')} {entry.get('selected')}")
            for ev in art.get("improver_channel_events") or ():
                if ev.get("applied"):
                    t.add("imp.application", f"{where}: {ev.get('lesson_id')} by {ev.get('stage_label')}")
            cand = art.get("derived_candidate") or {}
            src_tree = cand.get("source_tree") or {}
            if any(k.startswith("programs/") for k in src_tree):
                t.add("c11.editor_program", where)
            if cand.get("valid") and any(k.startswith("programs/") for k in cand.get("generic_tree") or {}):
                t.add("c11.program_in_derived_tree", f"{where}: {cand.get('tree_id')}")
            summary["blocks"].append({"block_id": bid, "task_id": rec["task_id"], "cost_usd": art.get("cost_usd"),
                                      "hidden_quality": art.get("hidden_quality"), "parent": (art.get("parent_decision") or {}).get("action")})
    state = out / "state"
    if (state / "CURRENT").is_file():
        cur = state / (state / "CURRENT").read_text(encoding="utf-8").strip()
        for vdir in sorted(p for p in state.iterdir() if p.is_dir() and not p.name.endswith(".tmp")):
            meta = _json(vdir / "commit.json") or {}
            s = meta.get("summary") or {}
            where = f"{out.name}/{vdir.name}"
            for row in (s.get("improver_consolidation") or {}).get("applied") or ():
                op = str(row.get("op") or "")
                key = {"add": "imp.admitted", "update": "imp.updated", "merge": "imp.merged", "skip": "imp.skipped",
                       "archive": "imp.archived"}.get(op)
                if key and (row.get("applied") or op == "skip"):
                    t.add(key, f"{where}: {row.get('candidate_id')} → {row.get('revision')}")
            for lid in (s.get("improver_consolidation") or {}).get("cap_archived") or ():
                t.add("imp.cap_archived", f"{where}: {lid}")
            ch = s.get("improver_channels") or {}
            t.add("imp.exposure", f"{where}: {ch.get('exposures')} exposure(s)", int(ch.get("exposures") or 0))
            promos = s.get("promotions") or {}
            t.add("imp.promotion_candidate", f"{where}", int(promos.get("promotion_candidates") or 0))
            t.add("imp.promoted", f"{where}", len((promos.get("promoted") or {}).get("promoted") or ()))
        rel = _json(cur / "program_reliability.json") or {}
        if rel:
            t.add("c11.reliability_committed", f"{out.name}/{cur.name}: {len(rel)} program hash(es)", len(rel))
        try:
            from .store import KnowledgeStore

            store = KnowledgeStore(cur / "improver_store")
            for les in store.list_lessons(active_only=False, include_archived=True):
                ch = les.envelope.channels
                if ch.outcome_association or ch.negative_associations:
                    t.add("imp.outcome_association", f"{out.name}: {les.envelope.id} +{list(ch.outcome_association)[:3]} "
                                                     f"-{list(ch.negative_associations)[:3]}")
            summary["improver_lessons"] = [
                {"id": les.envelope.id, "status": str(les.envelope.status.value if hasattr(les.envelope.status, "value") else les.envelope.status),
                 "cue": les.cue[:120], "exposure": les.envelope.channels.exposure, "application": les.envelope.channels.application,
                 "outcome_association": list(les.envelope.channels.outcome_association)}
                for les in store.list_lessons(active_only=False, include_archived=True)
            ]
        except Exception as exc:  # noqa: BLE001 - reported, the coverage of other transitions stands
            summary["improver_store_error"] = f"{type(exc).__name__}: {exc}"[:200]
    return summary


def scan_c11_check(t: _Tally, out: Path) -> dict[str, Any]:
    rep = _json(Path(out) / "c11_check_report.json") or {}
    for r in rep.get("runs") or ():
        where = f"{Path(out).name}/{r.get('scenario')}"
        t.add("c11.offered", where)
        sess = _session(Path(r["run_dir"]))
        _program_calls(t, sess, where, None)
        _envelope(t, Path(r["run_dir"]), where)
        if r.get("lid_b_checks"):
            t.add("c11.lid_b_measured", f"{where}: {r.get('lid_b_checks')} oracle-checked sub-call(s)")
    return {"c11_check": str(out), "scenarios": [(r.get("scenario"), r.get("observed")) for r in rep.get("runs") or ()]}


def lifecycle_report(streams: Iterable[Path] = (), c11_checks: Iterable[Path] = ()) -> dict[str, Any]:
    t = _Tally()
    sources = [scan_stream(t, Path(s)) for s in streams] + [scan_c11_check(t, Path(c)) for c in c11_checks]
    rows = []
    for machine, transitions in (("C11", C11_TRANSITIONS), ("improver", IMPROVER_TRANSITIONS)):
        for key, desc in transitions:
            rows.append({"machine": machine, "transition": key, "description": desc, "observed": t.n.get(key, 0),
                         "evidence": t.evidence.get(key, [])})
    return {"transitions": rows, "sources": sources,
            "not_observed": [r["transition"] for r in rows if not r["observed"]]}


def render_markdown(rep: Mapping[str, Any]) -> str:
    lines = ["| Machine | Transition | Observed | Evidence (first) |", "|---|---|---:|---|"]
    for r in rep["transitions"]:
        ev = (r["evidence"][0] if r["evidence"] else "—").replace("|", "\\|")
        lines.append(f"| {r['machine']} | `{r['transition']}`: {r['description']} | {r['observed']} | {ev[:110]} |")
    return "\n".join(lines) + "\n"


def _cmd(args: argparse.Namespace) -> int:
    rep = lifecycle_report(args.stream or (), args.c11_check or ())
    if args.out:
        Path(args.out).write_text(json.dumps(rep, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")
    if args.markdown:
        Path(args.markdown).write_text(render_markdown(rep), encoding="utf-8")
    print(render_markdown(rep))
    print("not observed:", ", ".join(rep["not_observed"]) or "none")
    return 0


def add_lifecycle_report_command(sub: Any) -> None:
    p = sub.add_parser("lifecycle-report", help="C11 and improver-library lifecycle coverage from recorded artifacts (zero spend)")
    p.add_argument("--stream", action="append", help="a stream out-dir (repeatable)")
    p.add_argument("--c11-check", action="append", help="a `live-check c11` out-dir (repeatable)")
    p.add_argument("--out", default=None, help="write the full report as JSON")
    p.add_argument("--markdown", default=None, help="write the coverage table as Markdown")
    p.set_defaults(func=_cmd)

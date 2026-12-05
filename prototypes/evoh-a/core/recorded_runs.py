"""Rebuild executor runs, signals, interventions and selection pools from a recorded study directory.

Every live run leaves `assessment.json` (T0 verdict and signals), `deliverable.diff`, `t0_checks.md`,
`episode/stdout.jsonl` (the event stream) and `executor_env.json` (its workspace). Every recursion
leaves `summary.json` (interventions) and `selection/<tag>/selection.json`. That is enough to re-run
any B-component or selection step offline against exactly what the live loop saw, without touching
the executor again.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any, Mapping

from .artifacts import WORKSPACE_PATCH, materialize_run_workspace
from .projection import ProjectedTrace, project_cli_file
from .records import EvidenceClass, InterventionRecord, SignalRecord, SignalStatus, SignalTag
from .substrate_v2 import RunView


def signal_from_dict(d: Mapping[str, Any]) -> SignalRecord:
    return SignalRecord(
        signal_id=str(d["signal_id"]),
        run_id=str(d["run_id"]),
        signal_kind=str(d["signal_kind"]),
        producer=str(d.get("producer", "")),
        producer_version=str(d.get("producer_version", "")),
        command=str(d.get("command", "")),
        config_hash=str(d.get("config_hash", "")),
        source_fingerprint=str(d.get("source_fingerprint", "")),
        dependency_fingerprint=str(d.get("dependency_fingerprint", "")),
        coverage=str(d.get("coverage", "")),
        status=SignalStatus(str(d.get("status", "not_run"))),
        tag=SignalTag(str(d.get("tag", "harness-added"))),
        evidence_class=EvidenceClass(str(d.get("evidence_class", "T0"))),
        raw_log_path=d.get("raw_log_path"),
        findings=tuple(dict(f) for f in d.get("findings") or ()),
        summary=str(d.get("summary", "")),
        recorded_at=float(d.get("recorded_at") or 0.0),
    )


@dataclass(frozen=True)
class RecordedRun:
    view: RunView
    signals: tuple[SignalRecord, ...]
    trace: ProjectedTrace | None
    workspace_dir: Path | None  # as recorded; archived studies no longer keep it on disk
    workspace_patch: Path | None = None  # exact patch from the task start state (archived studies)

    def workspace_available(self) -> bool:
        return self.workspace_dir is not None and self.workspace_dir.is_dir()

    def materialize_workspace(self, task_workspace: Path, dest: Path) -> Path:
        """The recorded workspace if it still exists, else a rebuild from the task start state.

        The rebuild applies `workspace.patch` (else `deliverable.diff`) to `task_workspace` in `dest`.
        Raises ValueError when neither applies.
        """
        if self.workspace_available():
            assert self.workspace_dir is not None
            return self.workspace_dir
        return materialize_run_workspace(self.view.run_dir, Path(task_workspace), Path(dest))


def load_recorded_run(run_dir: Path, *, label: str) -> RecordedRun:
    """A `RunView` equal (for evidence purposes) to the one the launcher returned live."""
    run_dir = Path(run_dir)
    run_id = run_dir.name
    a = json.loads((run_dir / "assessment.json").read_text(encoding="utf-8"))
    signals = tuple(signal_from_dict(s) for s in a.get("signals") or ())
    deliverable = (run_dir / "deliverable.diff").read_text(encoding="utf-8", errors="replace").rstrip("\n")
    delivered = bool(deliverable.strip()) and not deliverable.startswith("(no code diff produced)")
    trace: ProjectedTrace | None = None
    stream = run_dir / "episode" / "stdout.jsonl"
    if stream.is_file():
        try:
            trace = project_cli_file(stream, run_id=run_id)
        except Exception:
            trace = None
    env_path = run_dir / "executor_env.json"
    ws = None
    if env_path.is_file():
        ws_raw = json.loads(env_path.read_text(encoding="utf-8")).get("workspace_dir")
        ws = Path(ws_raw) if ws_raw else None
    checks = run_dir / "t0_checks.md"
    view = RunView(
        label=label,
        run_id=run_id,
        run_dir=run_dir,
        ok=trace is not None,
        delivered=delivered,
        harness_fingerprint="recorded",
        deliverable_text=deliverable,
        steps=sum(1 for e in trace.events if e.kind == "ACTION") if trace else 0,
        t0_mandatory_passed=a.get("mandatory_passed"),
        t0_summary=f"mandatory_passed={a.get('mandatory_passed')}; "
        + ", ".join(f"{s.signal_kind}={s.status.value}" for s in signals),
        signal_ids=tuple(s.signal_id for s in signals),
        event_ids=tuple(e.event_id for e in trace.events) if trace else (),
        forbidden_edit_flags=tuple(a.get("forbidden_edit_flags") or ()),
        trajectory_path=run_dir / "trajectory.md" if (run_dir / "trajectory.md").is_file() else None,
        t0_regressions=tuple(a.get("regressions") or ()),
        candidate_tests_status=str(a.get("candidate_tests_status", "not_run")),
        t0_checks_md=checks.read_text(encoding="utf-8") if checks.is_file() else "",
        changed_files=tuple(a.get("changed_files") or ()),
        workspace_dir=ws,
    )
    return RecordedRun(
        view=view,
        signals=signals,
        trace=trace,
        workspace_dir=ws,
        workspace_patch=(run_dir / WORKSPACE_PATCH) if (run_dir / WORKSPACE_PATCH).is_file() else None,
    )


def load_interventions(summary_path: Path) -> list[InterventionRecord]:
    s = json.loads(Path(summary_path).read_text(encoding="utf-8"))
    out: list[InterventionRecord] = []
    for i in s.get("interventions") or ():
        out.append(
            InterventionRecord(
                intervention_id=i["intervention_id"],
                task_id=i["task_id"],
                round_index=int(i["round_index"]),
                editor=i["editor"],
                component=i["component"],
                diff_text=i["diff_text"],
                kind=i["kind"],
                cited_pointers=tuple(i.get("cited_pointers") or ()),
            )
        )
    return out


def study_run_dirs(study_root: Path) -> dict[str, Path]:
    """run_id → run directory for every executor run in an author-study directory."""
    out: dict[str, Path] = {}
    for assess in Path(study_root).rglob("assessment.json"):
        if "t0_logs" in assess.parts:
            continue
        out[assess.parent.name] = assess.parent
    return out


@dataclass
class StudyTask:
    task_id: str
    base: list[RecordedRun]
    arms: dict[str, dict[str, RecordedRun]]  # arm -> label -> run (inv1, dom1, c1, c1x1, ...)
    interventions: dict[str, list[InterventionRecord]]
    selections: dict[str, dict[str, Any]]  # "<arm>:<tag>" or "cross" -> selection record


def load_study_task(study_root: Path, task_id: str) -> StudyTask:
    """Base runs, per-arm runs, interventions and selection records of one task of an author study."""
    study_root = Path(study_root)
    report = json.loads((study_root / "study_report.json").read_text(encoding="utf-8"))
    t = report["tasks"][task_id]
    dirs = study_run_dirs(study_root)
    base = [load_recorded_run(dirs[rid], label=f"base{i}") for i, rid in enumerate(t["base_runs"], start=1)]
    arms: dict[str, dict[str, RecordedRun]] = {}
    interventions: dict[str, list[InterventionRecord]] = {}
    selections: dict[str, dict[str, Any]] = {}
    task_root = study_root / "tasks" / task_id
    for arm in (t.get("arms") or {}):
        prefix = f"{task_id}-{arm}-"
        arms[arm] = {
            rid[len(prefix):]: load_recorded_run(d, label=rid[len(prefix):])
            for rid, d in sorted(dirs.items())
            if rid.startswith(prefix)
        }
        summary = task_root / arm / "h2" / "summary.json"
        if summary.is_file():
            interventions[arm] = load_interventions(summary)
        for sel in sorted((task_root / arm / "h2" / "selection").glob("*/selection.json")):
            selections[f"{arm}:{sel.parent.name}"] = json.loads(sel.read_text(encoding="utf-8"))
    cross = task_root / "cross" / "selection" / "cross" / "selection.json"
    if cross.is_file():
        selections["cross"] = json.loads(cross.read_text(encoding="utf-8"))
    return StudyTask(task_id=task_id, base=base, arms=arms, interventions=interventions, selections=selections)

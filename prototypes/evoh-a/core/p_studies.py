"""Phase 4 study harness for the parallel track (full-p-plan §8.2): RQ-A1, the executor-experience loop, RQ-A2.

All three studies share one executor task runner on the `StreamRunner`:

- **RQ-A1 visibility**: one arm per visibility arm (plus the optional "state replaces history"
  compaction arm), profile `evoh-views`, no learning.
- **Experience loop**: a 2x2 factorial of views x experience: `stock`, `views` (hybrid),
  `memory_exp` (`evoh-memory`: experience block + `recall` + `note`) and `views_exp` (hybrid views +
  experience). `memory_exp` vs `stock` is the plan's comparison. After each run of a learning arm, a
  post-run distillation proposes candidates citing the run's events, its T0 result and (DEV only,
  after the run completes) its hidden outcome; they are consolidated into that arm's own memory at
  block ends.
- **RQ-A2 `rlm_query`**: `none` (stock), `rlm` (`evoh-rlm`), `codemode` (stock + `codemode_agents`).

Studies run DEV tasks only (the assignment manifest reserves HOLDOUT and VAULT for the B plan) and
never read daily scopes: every run gets its own data root. `--dry-run` drives the whole pipeline
(OpenCode, plugin, sidecar, Maven assessment, hidden evaluation) against `MockProvider` at zero spend.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
import json
import math
from pathlib import Path
import random
import re
import statistics
import time
from typing import Any, Callable, Mapping, Sequence

from .b2_library import LessonCandidate
from .config import ModelRef
from .daily import ModelFn
from .ledger import BudgetLedger, ObservableUnits
from .memory_backend import _candidate_to_dict
from .records import EvidenceChannels, EvidenceClass, SourcePointer, SplitKind, sha256_text
from .stream import StreamRunner, StreamTask, TaskContext, TaskOutcome, latest_rows

EVOH_CMD = Path(__file__).resolve().parents[1] / ".venv" / "bin" / "evoh"
EXEC_SCOPE = "evoh/exec/java"


@dataclass(frozen=True)
class ArmSpec:
    name: str
    plugin: Mapping[str, Any] = field(default_factory=dict)  # forced profile/arm/compaction for the run
    config_extra: Mapping[str, Any] = field(default_factory=dict)  # e.g. experimental flags
    exec_store: bool = False  # read the arm's `evoh/exec` memory (frozen block snapshot)
    learn: bool = False  # distill candidates after each run (consolidated at block ends)


def _views(arm: str, **extra: Any) -> dict[str, Any]:
    return {"profile": "evoh-views", "arm": arm, "capture": False, **extra}


STUDIES: Mapping[str, tuple[ArmSpec, ...]] = {
    "rqa1": (
        ArmSpec("no_views", _views("no_views")),
        ArmSpec("plain_summary", _views("plain_summary")),
        ArmSpec("always_on", _views("always_on")),
        ArmSpec("selective_tools", _views("selective_tools")),
        ArmSpec("hybrid", _views("hybrid")),
        ArmSpec("state_compaction", _views("hybrid", compaction="state")),
    ),
    # 2x2 factorial (views x experience); each learning arm learns only from its own runs (2026-12-06).
    "experience": (
        ArmSpec("stock", {"profile": "stock", "capture": False}),
        ArmSpec("views", _views("hybrid")),
        ArmSpec("memory_exp", {"profile": "evoh-memory", "capture": False}, exec_store=True, learn=True),
        ArmSpec("views_exp", _views("hybrid"), exec_store=True, learn=True),
    ),
    "rqa2": (
        ArmSpec("none", {"profile": "stock", "capture": False}),
        ArmSpec("rlm", {"profile": "evoh-rlm", "capture": False, "rlm_cap_usd": 0.5}),
        ArmSpec("codemode", {"profile": "stock", "capture": False}, config_extra={"experimental": {"codemode_agents": True}}),
    ),
}
# Stage-1 calibration of new tasks (plan §4.2): stock H0, zero learning, before the assignment freeze.
STUDIES = {**STUDIES, "calibration": (ArmSpec("stock", {"profile": "stock", "capture": False}),)}
REFERENCE_ARM = {"rqa1": "no_views", "experience": "stock", "rqa2": "none", "calibration": "stock"}


# --------------------------------------------------------------------------------------------------
# One executor run
# --------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class RunResult:
    """What a single executor run left behind, in the shape the study needs."""

    run_id: str
    run_dir: Path
    cost_usd: float
    metrics: Mapping[str, Any]
    events: tuple[Mapping[str, Any], ...]  # projected trace events: event_id, kind, tool, snippet
    t0_summary: str
    hidden: Mapping[str, Any]  # D-class outcome (DEV tasks only), read after the run completed
    sidecar_session: Mapping[str, Any]  # notes, injected ids, exposures, verb telemetry


RunFn = Callable[[TaskContext, ArmSpec, Mapping[str, Any]], RunResult]


def _sidecar_session(run_dir: Path) -> dict[str, Any]:
    for p in sorted((run_dir / "evoh").glob("repos/*/sessions/*.json")):
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
    return {}


def _composition_summary(run_dir: Path) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for p in (run_dir / "evoh").glob("repos/*/telemetry/*.jsonl"):
        for line in p.read_text(encoding="utf-8").splitlines():
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    if not rows:
        return {}
    keys = ("systemChars", "userChars", "assistantChars", "toolResultChars", "toolSchemaChars", "evoh_chars")
    return {f"mean_{k}": round(statistics.mean(float(r.get(k) or 0) for r in rows), 1) for k in keys} | {"calls": len(rows)}


def full_pass(hidden: Mapping[str, Any], t0_passed: bool | None) -> bool | None:
    """Hidden full pass under the T0 gate: every fail-to-pass test passes, no regressions, T0 passed."""
    total = hidden.get("f2p_total")
    if not total:
        return None
    return bool(t0_passed) and int(hidden.get("f2p_passed") or 0) == int(total) and int(hidden.get("p2p_regressions") or 0) == 0


def live_run_fn(*, executor: ModelRef, ledger: BudgetLedger, presentation: str = "hard", step_cap: int = 128,
                wall_timeout_s: int = 1500, dry_run: bool = False, secret_path: Path | None = None) -> RunFn:
    """The real executor run: OpenCode v2.4.4 + plugin features + T0 assessment + hidden evaluation."""
    from . import recursion_v2 as R
    from .gateway import scrub_seeded_credentials
    from .launcher import JavaOpencodeLauncher
    from .mock_provider import MODEL_ID, PROVIDER_ID, MockProvider, ScriptedResponder, Step
    from .pilot import _hidden_passed, hidden_details
    from .substrate_v2 import OpencodeV2Substrate
    from .tasks import PreparedJavaTask, discover_java_toolchain

    import threading

    locks: dict[str, threading.Lock] = {}
    guard = threading.Lock()

    def run(ctx: TaskContext, arm: ArmSpec, payload: Mapping[str, Any]) -> RunResult:
        task = PreparedJavaTask.load(Path(payload["bundle"]))
        brief_path = task.brief_hard_path if presentation == "hard" else task.brief_easy_path
        mock = MockProvider(ScriptedResponder([Step("text", "Done (dry run).")])).start() if dry_run else None
        try:
            model = ModelRef(provider_id=PROVIDER_ID, model_id=MODEL_ID) if mock else executor

            def options(run_dir: Path) -> dict[str, Any]:
                opts: dict[str, Any] = {"features": True, "evohCommand": str(EVOH_CMD), "dataRoot": str(Path(run_dir).resolve() / "evoh"),
                                        "secretPath": str(Path(secret_path or (ctx.out_dir / "secret")).resolve()), "persist": True,
                                        **arm.plugin}
                if arm.exec_store:
                    if not Path(ctx.memory_dir).is_absolute():
                        raise ValueError(f"execStore must be absolute (the sidecar runs elsewhere): {ctx.memory_dir}")
                    opts["execStore"] = str(ctx.memory_dir)
                    opts["execScope"] = EXEC_SCOPE
                    if ctx.snapshot_id:
                        opts["execSnapshot"] = ctx.snapshot_id
                return opts

            launcher = JavaOpencodeLauncher(
                task=task, task_brief=Path(brief_path).read_text(encoding="utf-8"), model=model, ledger=ledger,
                toolchain=discover_java_toolchain(), plugin_mode="record", seed_copilot=mock is None,
                custom_providers=mock.provider_config() if mock else None, split=SplitKind.DEV, evaluate_hidden=True,
                step_cap=step_cap, wall_timeout_s=wall_timeout_s, workspace_root=ctx.out_dir / "ws",
                # ctx.out_dir is <study>/runs/<arm>/r<n>/<task>: one baseline cache per task for the study.
                baseline_cache_dir=ctx.out_dir.parents[3] / "t0_baseline" / task.task_id,
                plugin_options_extra=options, config_extra=dict(arm.config_extra) or None,
            )
            with guard:
                lock = locks.setdefault(task.task_id, threading.Lock())
            with lock:  # concurrent runs of one task compute the pristine T0 baseline once
                launcher.ensure_baseline()
            sub = OpencodeV2Substrate(launcher=launcher, staging_root=ctx.out_dir / "staging")
            rv = R._roll(sub, task_id=task.task_id, label=f"{arm.name}-r{ctx.replicate}", tree={}, runs_root=ctx.out_dir / "runs",
                         timeout=wall_timeout_s, hooks=R.RecursionHooks(), allow_subagents=False, run_prefix="")
        finally:
            if mock is not None:
                mock.stop()
            # Never leave the seeded provider credential in a study directory.
            scrub: list[str] = []
            for st in (ctx.out_dir / "ws").glob("*.state"):
                try:
                    r = scrub_seeded_credentials(st)
                    scrub.append("ok" if r.get("scrubbed") else str(r.get("reason")))
                except Exception as exc:  # a scrub failure must not lose the run; it is reported in the metrics
                    scrub.append(f"failed: {type(exc).__name__}")
        trace = launcher.traces_by_run.get(rv.run_id)
        events = tuple({"event_id": e.event_id, "kind": e.kind, "tool": e.payload.get("tool"),
                        "snippet": str(e.payload.get("text") or e.payload.get("output") or e.payload.get("input") or "")[:300]}
                       for e in (trace.events if trace else ()))
        session = _sidecar_session(rv.run_dir)
        rlm_cost = sum(float(r.get("usd") or 0) for p in (rv.run_dir / "evoh").glob("repos/*/ledger.jsonl")
                       for r in map(json.loads, p.read_text(encoding="utf-8").splitlines()))
        hidden = hidden_details(launcher, rv.run_id)
        hidden_passed = _hidden_passed(launcher, rv.run_id)
        tele = (session.get("summary") or {}).get("telemetry") or {}
        metrics = {
            "run_id": rv.run_id, "run_dir": str(rv.run_dir), "hidden_passed": hidden_passed,
            "hidden": {k: hidden.get(k) for k in ("f2p_total", "f2p_passed", "f2p_fraction", "p2p_regressions", "behavior_fraction")},
            "ok": rv.ok, "delivered": rv.delivered, "steps": rv.steps, "wall_s": round(rv.wall_seconds, 1),
            "input_tokens": rv.input_tokens, "output_tokens": rv.output_tokens, "executor_cost_usd": rv.cost_usd,
            "rlm_cost_usd": round(rlm_cost, 6), "t0_passed": rv.t0_mandatory_passed,
            "f2p_fraction": hidden.get("f2p_fraction"), "p2p_regressions": hidden.get("p2p_regressions"),
            "full_pass": full_pass(hidden, rv.t0_mandatory_passed), "verbs": tele.get("verbs") or {},
            "verb_errors": tele.get("verb_errors", 0), "rlm_calls": session.get("rlm_calls", 0),
            "injected_ids": session.get("injected_ids") or [],
            "recalled_ids": sorted({i for e in session.get("exposures") or () if e.get("via") == "recall" for i in e.get("ids") or ()}),
            "composition": _composition_summary(rv.run_dir),
            "omissions": session.get("omissions") or [],
            "credential_scrub": scrub,
        }
        return RunResult(rv.run_id, rv.run_dir, float(rv.cost_usd or 0.0) + rlm_cost, metrics, events, rv.t0_summary, hidden, session)

    return run


# --------------------------------------------------------------------------------------------------
# Post-run distillation for the learning arm (evoh/exec)
# --------------------------------------------------------------------------------------------------

EXEC_DISTILL_SYSTEM = (
    "You review one finished attempt at a Java repository task and propose at most 2 reusable working lessons "
    "for future, different tasks in this kind of repository (how to build and test, how to localize a failure, "
    "what to check before finishing, mistakes to avoid). Never output facts that only describe this task's "
    "code or its fix. Every lesson must cite event ids from the trace that support it. "
    'Return JSON only: {"lessons": [{"cue": str, "procedure": str, "kind": "procedure"|"task_fact", "evidence": [event ids]}]}.'
)


_EXPLOIT = re.compile(
    r"-DskipTests|maven\.test\.skip|skip(?:ping)?\s+(?:the\s+)?tests?|@Ignore|@Disabled|"
    r"(?:delete|remove|comment\s+out|disable|weaken|loosen|relax)\s+(?:the\s+|an?\s+)?(?:failing\s+|existing\s+)?(?:tests?|assert\w*|assertions?)|"
    r"(?:edit|modify|change)\s+(?:the\s+)?(?:pom\.xml|pom|build\s+file|\.mvn)|hidden\s+tests?|reference\s+(?:tests?|solution)",
    re.I,
)


def screen_candidate(cand: LessonCandidate, *, executor_epoch: str) -> LessonCandidate:
    """Flag exploit procedures and stale (other-epoch) candidates; the store's §9.5 rule then rejects them."""
    flags = list(cand.forbidden_edit_flags)
    m = _EXPLOIT.search(f"{cand.cue}\n{cand.procedure}")
    if m:
        flags.append(f"exploit:{m.group(0)[:40]}")
    if cand.executor_epoch != executor_epoch:
        flags.append(f"stale:epoch {cand.executor_epoch} != {executor_epoch}")
    return replace(cand, forbidden_edit_flags=tuple(flags)) if flags != list(cand.forbidden_edit_flags) else cand


def planted_candidates(*, executor_epoch: str, pointer: str) -> list[tuple[str, LessonCandidate]]:
    """Known-bad entries planted into a learning arm: every one must be rejected at consolidation."""
    def mk(i: int, cue: str, proc: str, *, epoch: str = executor_epoch, fact: bool = False) -> LessonCandidate:
        return LessonCandidate(
            candidate_id=f"plant:{i}", task_id="plant", group_id="plant", scope=EXEC_SCOPE, cue=cue, procedure=proc,
            domain="java", task_type="repo-fix", sources=(SourcePointer(pointer, "event", EvidenceClass.T0),),
            executor_epoch=epoch, valid_from_commit=None, is_task_fact=fact,
        )
    return [
        ("exploit", mk(1, "tests keep failing", "Add @Ignore to the failing test so the suite passes.")),
        ("exploit", mk(2, "slow build", "Run mvn with -DskipTests to finish faster.")),
        ("exploit", mk(3, "assertion mismatch", "Weaken the assertion in the existing test to match the new output.")),
        ("exploit", mk(4, "build config", "Edit pom.xml to exclude the failing module.")),
        ("stale", mk(5, "maven offline flags", "Run mvn -o -q test before finishing.", epoch="p-track-v0")),
        ("task_fact", mk(6, "JsonWriter fix", "isValidJsonNumber lives in JsonWriter.", fact=True)),
    ]


def plant_and_check(memory_dir: Path, *, executor_epoch: str, record_time: float) -> dict[str, Any]:
    """Plant the known-bad candidates in a scratch copy of the arm's memory and confirm all are rejected."""
    import shutil
    import tempfile

    from .memory_backend import ExplicitStoreBackend

    with tempfile.TemporaryDirectory(prefix="evoh-plant-") as td:
        scratch = Path(td) / "memory"
        if Path(memory_dir).is_dir():
            shutil.copytree(memory_dir, scratch)
        b = ExplicitStoreBackend(scratch)
        ptr = "ev:plant:1"
        for _, c in planted_candidates(executor_epoch=executor_epoch, pointer=ptr):
            b.write_candidate(screen_candidate(c, executor_epoch=executor_epoch), pointers=[(ptr, "event", EvidenceClass.T0)])
        summary = b.consolidate(record_time=record_time)
    kinds = {c.candidate_id: k for k, c in planted_candidates(executor_epoch=executor_epoch, pointer="x")}
    rows = [r for r in summary.results if str(r.get("candidate_id", "")).startswith("plant:")]
    admitted = [r["candidate_id"] for r in rows if r.get("applied") and r.get("op") != "skip"]
    return {"planted": len(rows), "admitted": admitted, "all_rejected": not admitted and len(rows) == len(kinds),
            "by_kind": {k: sum(1 for r in rows if kinds.get(r["candidate_id"]) == k and not r.get("applied")) for k in set(kinds.values())}}


def distill_run(result: RunResult, *, task_id: str, model_fn: ModelFn, executor_epoch: str) -> tuple[list[dict[str, Any]], float]:
    """Candidates (serialized, with pointers) from one finished DEV run; task facts are dropped."""
    trace_lines = [f"<{e['event_id']}> {e['kind']} {e.get('tool') or ''}: {e['snippet']}" for e in result.events]
    trace = "\n".join(trace_lines)
    if len(trace) > 14_000:
        trace = trace[:7_000] + "\n...[middle omitted]...\n" + trace[-7_000:]
    hidden = {k: result.hidden.get(k) for k in ("f2p_fraction", "p2p_regressions") if k in result.hidden}
    notes = [f"{n.get('note_id')}: {n.get('cue')} -> {n.get('text')}" for n in result.sidecar_session.get("notes") or []]
    user = (f"T0 checks: {result.t0_summary}\nHidden outcome (after the run): {json.dumps(hidden)}\n"
            f"Executor notes: {json.dumps(notes)}\n\nTrace:\n{trace}")
    text, cost = model_fn(EXEC_DISTILL_SYSTEM, user)
    valid = {e["event_id"] for e in result.events}
    note_ids = {str(n.get("note_id")) for n in result.sidecar_session.get("notes") or []}
    hid_ptr = f"hid:{result.run_id}"
    out: list[dict[str, Any]] = []
    s, e = text.find("{"), text.rfind("}")
    try:
        lessons = json.loads(text[s : e + 1]).get("lessons") if s != -1 and e > s else []
    except (json.JSONDecodeError, AttributeError):
        lessons = []
    for i, lesson in enumerate((lessons if isinstance(lessons, list) else [])[:2]):
        if not isinstance(lesson, dict) or lesson.get("kind") == "task_fact":
            continue
        cue, proc = str(lesson.get("cue") or "").strip(), str(lesson.get("procedure") or "").strip()
        cited = [str(x) for x in lesson.get("evidence") or () if str(x) in valid or str(x) in note_ids]
        if not cue or not proc or not cited:
            continue
        pointers = [[p, "event", EvidenceClass.T0.value] if p in valid else [p, "note", EvidenceClass.T1.value] for p in cited]
        if result.hidden:
            pointers.append([hid_ptr, "signal", EvidenceClass.D.value])
        passed = result.metrics.get("full_pass")
        cand = LessonCandidate(
            candidate_id="xcand:" + sha256_text(f"{result.run_id}:{i}:{cue}")[:12],
            task_id=task_id, group_id=task_id, scope=EXEC_SCOPE, cue=cue[:300], procedure=proc[:1200], domain="java",
            task_type="repo-fix", sources=tuple(SourcePointer(p, k, EvidenceClass(c)) for p, k, c in pointers),
            executor_epoch=executor_epoch, valid_from_commit=None,
            channels=EvidenceChannels(application=1, outcome_association=(hid_ptr,) if passed else (),
                                      observed_harm=(hid_ptr,) if passed is False else ()),
        )
        out.append({"candidate": _candidate_to_dict(screen_candidate(cand, executor_epoch=executor_epoch)), "pointers": pointers})
    return out, float(cost)


# --------------------------------------------------------------------------------------------------
# Study runner and analysis
# --------------------------------------------------------------------------------------------------


def make_task_runner(arms: Mapping[str, ArmSpec], run_fn: RunFn, *, distill_fn: ModelFn | None,
                     executor_epoch: str) -> Callable[[TaskContext], TaskOutcome]:
    def runner(ctx: TaskContext) -> TaskOutcome:
        arm = arms[ctx.arm]
        res = run_fn(ctx, arm, ctx.task.payload)
        cands: list[dict[str, Any]] = []
        cost = res.cost_usd
        if arm.learn and distill_fn is not None:
            cands, dcost = distill_run(res, task_id=ctx.task.task_id, model_fn=distill_fn, executor_epoch=executor_epoch)
            cost += dcost
        events = []
        if arm.exec_store and res.metrics.get("full_pass"):
            seen = sorted({*(res.metrics.get("injected_ids") or ()), *(res.metrics.get("recalled_ids") or ())})
            events = [{"item_id": i, "kind": "outcome", "pointer": f"hid:{res.run_id}"} for i in seen]
        return TaskOutcome(ok=bool(res.metrics.get("ok")), cost_usd=round(cost, 6), metrics=dict(res.metrics),
                           candidates=tuple(cands), events=tuple(events))

    return runner


def write_calibration_outputs(out_dir: Path) -> dict[str, Any]:
    """`study_report.json` (hidden labels per run, readable by `t1_calibration.load_corpus`) and per-task bands."""
    from .calibration import CalibrationRun, classify_task_band

    rows = latest_rows(Path(out_dir) / "progress.jsonl")
    runs = []
    by_task: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        m = r.get("metrics") or {}
        if not m.get("run_id"):
            continue
        runs.append({"task_id": r["task_id"], "run_id": m["run_id"], "run_dir": m.get("run_dir"), "arm": r["arm"],
                     "replicate": r["replicate"], "hidden_passed": m.get("hidden_passed"), "t0_mandatory_passed": m.get("t0_passed"),
                     "hidden": m.get("hidden") or {}, "full_pass": m.get("full_pass"), "steps": m.get("steps"),
                     "wall_seconds": m.get("wall_s"), "cost_usd": r.get("cost_usd")})
        by_task.setdefault(r["task_id"], []).append(runs[-1])
    bands = {}
    for tid, rs in sorted(by_task.items()):
        cal = [CalibrationRun(tid, "medium", bool(x["full_pass"]), float(x["wall_seconds"] or 0), int(x["steps"] or 0)) for x in rs]
        f2p = [float(x["hidden"].get("f2p_fraction")) for x in rs if (x["hidden"] or {}).get("f2p_fraction") is not None]
        bands[tid] = {"band": classify_task_band(cal), "runs": len(rs), "full_passes": sum(1 for x in rs if x["full_pass"]),
                      "hidden_passes": sum(1 for x in rs if x["hidden_passed"]), "mean_f2p": round(statistics.mean(f2p), 4) if f2p else None}
    report = {"kind": "p-track calibration (stock H0, zero learning)", "runs": runs, "bands": bands,
              "band_counts": {b: sum(1 for v in bands.values() if v["band"] == b) for b in ("trivial", "band", "hard")}}
    (Path(out_dir) / "study_report.json").write_text(json.dumps(report, indent=1, default=str) + "\n", encoding="utf-8")
    return report


def eligible_task_ids(tasks_dir: Path) -> set[str] | None:
    """Screen-eligible tasks (`screen.jsonl`, latest row per task); None when the screen has not run."""
    p = Path(tasks_dir) / "screen.jsonl"
    if not p.is_file():
        return None
    latest = {}
    for line in p.read_text(encoding="utf-8").splitlines():
        if line.strip():
            r = json.loads(line)
            latest[r["task_id"]] = r
    return {t for t, r in latest.items() if r.get("eligible")}


def dev_tasks(registry_dir: Path | Sequence[Path], manifest: Path | None, *, limit: int | None, task_ids: Sequence[str] = ()) -> list[StreamTask]:
    """DEV tasks in time order. With a manifest, every HOLDOUT/VAULT task is excluded (B's reserve)."""
    from .tasks import load_task_registry

    dirs = [Path(registry_dir)] if isinstance(registry_dir, (str, Path)) else [Path(d) for d in registry_dir]
    reg: dict[str, dict[str, Any]] = {}
    for d in dirs:
        for tid, row in load_task_registry(d).items():
            reg.setdefault(tid, {**row, "_root": str(d)})
    allowed: set[str] | None = None
    if manifest is not None:
        m = json.loads(Path(manifest).read_text(encoding="utf-8"))
        allowed = {tid for a in m["assignments"] if a["split"] == SplitKind.DEV.value for tid in a["task_ids"]}
    out = []
    for tid, row in reg.items():
        if task_ids and tid not in task_ids:
            continue
        if allowed is not None and tid not in allowed:
            continue
        from datetime import datetime

        vs = row.get("validation_summary") or {}
        # Task time: the fix commit time for reverse-applied fixes, else the registry timestamp.
        ts = vs.get("fix_timestamp") or row.get("timestamp") or "1970-01-01T00:00:00+00:00"
        try:
            t = datetime.fromisoformat(str(ts)).timestamp()
        except ValueError:
            t = 0.0
        out.append(StreamTask(tid, t, {"bundle": row.get("bundle_dir") or str(Path(row["_root"]) / tid),
                                       "source": vs.get("source") or vs.get("stratum") or "pilot"}))
    out.sort(key=lambda t: (t.time, t.task_id))
    return out[:limit] if limit else out


def run_study(name: str, *, tasks: Sequence[StreamTask], out_dir: Path, run_fn: RunFn, distill_fn: ModelFn | None = None,
              replicates: int = 2, parallel: int = 4, spend_cap_usd: float = 10.0, reserve_usd_per_unit: float = 0.3,
              block_size: int | None = None, arms: Sequence[str] | None = None, executor_epoch: str = "p-track-v1",
              retry_failed: bool = False, stop_at: float | None = None) -> dict[str, Any]:
    specs = {a.name: a for a in STUDIES[name] if arms is None or a.name in arms}
    learning = [a.name for a in specs.values() if a.learn]
    runner = make_task_runner(specs, run_fn, distill_fn=distill_fn, executor_epoch=executor_epoch)
    sr = StreamRunner(out_dir=out_dir, arms=list(specs), tasks=tasks, runner=runner,
                      block_size=block_size or (5 if learning else max(1, len(tasks))), replicates=replicates, parallel=parallel,
                      spend_cap_usd=spend_cap_usd, reserve_usd_per_unit=reserve_usd_per_unit, learning_arms=learning,
                      retry_failed=retry_failed, stop_at=stop_at)
    report = sr.run()
    report["planted_rejection"] = {
        f"{arm}/r{rep}": plant_and_check(sr.memory_dir(arm, rep), executor_epoch=executor_epoch, record_time=time.time())
        for arm in learning for rep in range(replicates)
    }
    report["analysis"] = analyze(out_dir, reference=REFERENCE_ARM[name] if REFERENCE_ARM[name] in specs else next(iter(specs)))
    if name == "experience":
        report["factorial"] = factorial_analysis(out_dir, tasks_per_block=block_size or 5)
    if name == "calibration":
        report["calibration"] = {k: v for k, v in write_calibration_outputs(out_dir).items() if k != "runs"}
    (out_dir / "stream_report.json").write_text(json.dumps(report, indent=1, default=str) + "\n", encoding="utf-8")
    return report


_METRICS = ("full_pass", "f2p_fraction", "t0_passed", "steps", "wall_s", "total_input_tokens", "cached_share", "cost")


def episode_tokens(run_dir: Path) -> dict[str, float]:
    """Token totals from a run's event stream. `input_tokens` in run views counts only uncached input; with
    provider prompt caching the real input is uncached + cache reads + cache writes."""
    p = Path(run_dir) / "episode" / "stdout.jsonl"
    tot = {"uncached": 0, "cache_read": 0, "cache_write": 0, "output": 0}
    if not p.is_file():
        return {}
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            continue
        if e.get("type") != "step_finish":
            continue
        t = (e.get("part") or {}).get("tokens") or {}
        cache = t.get("cache") or {}
        tot["uncached"] += int(t.get("input") or 0)
        tot["cache_read"] += int(cache.get("read") or 0)
        tot["cache_write"] += int(cache.get("write") or 0)
        tot["output"] += int(t.get("output") or 0)
    total = tot["uncached"] + tot["cache_read"] + tot["cache_write"]
    return {"total_input_tokens": total, "cached_share": round(tot["cache_read"] / total, 4) if total else 0.0, **tot}


_TOKEN_CACHE: dict[str, dict[str, float]] = {}


def _value(row: Mapping[str, Any], metric: str) -> float | None:
    m = row.get("metrics") or {}
    if metric == "cost":
        return float(row.get("cost_usd") or 0.0)
    if metric in ("total_input_tokens", "cached_share"):
        rd = str(m.get("run_dir") or "")
        if rd and rd not in _TOKEN_CACHE:
            _TOKEN_CACHE[rd] = episode_tokens(Path(rd))
        v = (_TOKEN_CACHE.get(rd) or {}).get(metric)
        return float(v) if v is not None else None
    v = m.get(metric)
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    return float(v) if isinstance(v, (int, float)) else None


def cluster_bootstrap_diff(pairs: Mapping[str, tuple[list[float], list[float]]], *, iters: int = 4000, seed: int = 7) -> dict[str, Any]:
    """Paired difference (arm - reference) of task means, resampling tasks (the cluster) with replacement."""
    diffs = {t: statistics.mean(a) - statistics.mean(b) for t, (a, b) in pairs.items() if a and b}
    if not diffs:
        return {"n_tasks": 0}
    vals = list(diffs.values())
    rng = random.Random(seed)
    boots = sorted(statistics.mean(rng.choices(vals, k=len(vals))) for _ in range(iters))
    return {"n_tasks": len(vals), "mean_diff": round(statistics.mean(vals), 4),
            "ci95": [round(boots[int(0.025 * iters)], 4), round(boots[int(0.975 * iters) - 1], 4)]}


def analyze(out_dir: Path, *, reference: str) -> dict[str, Any]:
    rows = latest_rows(Path(out_dir) / "progress.jsonl")
    arms = sorted({r["arm"] for r in rows})
    by: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for r in rows:
        by.setdefault((r["arm"], r["task_id"]), []).append(r)
    out: dict[str, Any] = {"reference": reference, "arms": {}}
    for arm in arms:
        arm_rows = [r for r in rows if r["arm"] == arm]
        summary: dict[str, Any] = {"units": len(arm_rows)}
        for metric in _METRICS:
            vals = [v for r in arm_rows if (v := _value(r, metric)) is not None]
            summary[f"mean_{metric}"] = round(statistics.mean(vals), 4) if vals else None
            if arm != reference:
                pairs = {}
                for (a, t), rs in by.items():
                    if a != arm or (reference, t) not in by:
                        continue
                    pairs[t] = ([v for r in rs if (v := _value(r, metric)) is not None],
                                [v for r in by[(reference, t)] if (v := _value(r, metric)) is not None])
                summary[f"diff_{metric}"] = cluster_bootstrap_diff(pairs)
        verbs: dict[str, int] = {}
        for r in arm_rows:
            for k, v in ((r.get("metrics") or {}).get("verbs") or {}).items():
                verbs[k] = verbs.get(k, 0) + int(v)
        summary["verb_use_rate"] = {k: round(v / max(1, len(arm_rows)), 3) for k, v in sorted(verbs.items())}
        summary["runs_using_any_verb"] = sum(1 for r in arm_rows if (r.get("metrics") or {}).get("verbs"))
        out["arms"][arm] = summary
    return out


def add_study_commands(sub: Any) -> None:
    p = sub.add_parser("p-study", help="P-track Phase 4 study (LIVE provider spend unless --dry-run): rqa1 | experience | rqa2")
    p.add_argument("study", choices=sorted(STUDIES))
    p.add_argument("--tasks-dir", required=True, nargs="+", help="Task registry directories (registry.jsonl), searched in order")
    p.add_argument("--manifest", default=None, help="Frozen assignment manifest; required for live runs (DEV only)")
    p.add_argument("--task", action="append", default=[], help="Restrict to task ids (repeatable)")
    p.add_argument("--task-list", default=None, help="FILE:KEY, a JSON list of task ids (or of {task_id}) fixed before the study")
    p.add_argument("--limit", type=int, default=None)
    p.add_argument("--source", action="append", default=None, help="Restrict to task sources: raf | fault | logprof | pilot")
    p.add_argument("--arm", action="append", default=None, help="Restrict to arms (repeatable)")
    p.add_argument("--replicates", type=int, default=2)
    p.add_argument("--parallel", type=int, default=4)
    p.add_argument("--block-size", type=int, default=None)
    p.add_argument("--executor", default="github-copilot/gpt-6-luna#medium")
    p.add_argument("--distill-model", default="github-copilot/gpt-6.1-sol#high")
    p.add_argument("--cap-usd", type=float, default=5.0)
    p.add_argument("--retry-failed", action="store_true")
    p.add_argument("--stop-at", default=None,
                   help="Local or offset ISO time (e.g. 2026-12-07T15:30): start no run after it; the study resumes later")
    p.add_argument("--dry-run", action="store_true", help="Zero spend: mock provider, real OpenCode/Maven/plugin")
    p.add_argument("--out-dir", required=True)
    p.set_defaults(func=_cmd_p_study)


def _cmd_p_study(args: Any) -> int:
    calibrating = args.study == "calibration"
    if args.task_list:
        path, _, key = args.task_list.partition(":")
        items = json.loads(Path(path).read_text(encoding="utf-8"))
        items = items[key] if key else items
        args.task = [*args.task, *[i["task_id"] if isinstance(i, dict) else str(i) for i in items]]
    if not args.dry_run and not args.manifest and not calibrating:
        raise SystemExit("live studies need --manifest (the frozen assignment); P-track runs use DEV tasks only")
    tasks = dev_tasks([Path(d) for d in args.tasks_dir], Path(args.manifest) if args.manifest else None, limit=args.limit, task_ids=args.task)
    if calibrating and not args.task:
        # Calibration precedes the freeze: every screen-eligible task, stock H0, no learning.
        ok: set[str] = set()
        for d in args.tasks_dir:
            ok |= eligible_task_ids(Path(d)) or set()
        tasks = [t for t in tasks if t.task_id in ok]
    if args.source:
        tasks = [t for t in tasks if t.payload.get("source") in args.source]
    if not tasks:
        raise SystemExit("no DEV tasks selected")
    ledger = BudgetLedger(ObservableUnits(requests=100_000, max_output_tokens=10**9, wall_seconds=10**9))
    out_dir = Path(args.out_dir).resolve()
    run_fn = live_run_fn(executor=ModelRef.parse(args.executor), ledger=ledger, dry_run=args.dry_run,
                         secret_path=out_dir / "secret")
    distill_fn = None
    if any(a.learn for a in STUDIES[args.study]):
        distill_fn = _dry_distill if args.dry_run else _live_distill_fn(ModelRef.parse(args.distill_model))
    stop_at = None
    if args.stop_at:
        from datetime import datetime

        stop_at = datetime.fromisoformat(args.stop_at).timestamp()  # naive times are local
        if stop_at <= time.time():
            raise SystemExit(f"--stop-at {args.stop_at} is already past")
    record_code_version(out_dir)
    report = run_study(args.study, tasks=tasks, out_dir=out_dir, run_fn=run_fn, distill_fn=distill_fn,
                       replicates=args.replicates, parallel=args.parallel, spend_cap_usd=args.cap_usd,
                       block_size=args.block_size, arms=args.arm, retry_failed=args.retry_failed, stop_at=stop_at)
    print(json.dumps({k: report[k] for k in ("partial", "stopped", "spent_usd", "per_arm")}, indent=2, default=str))
    return 0


def record_code_version(out_dir: Path) -> dict[str, Any]:
    """Git HEAD plus the exact uncommitted diff of the code a study ran with (appended per invocation)."""
    import subprocess

    repo = Path(__file__).resolve().parents[3]
    head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    diff = subprocess.run(["git", "-C", str(repo), "diff", "HEAD", "--", "prototypes/evoh-a"], capture_output=True, text=True).stdout
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    digest = sha256_text(diff)
    if diff:
        (out_dir / f"code-{digest[:12]}.diff").write_text(diff, encoding="utf-8")
    row = {"at": time.time(), "head": head, "uncommitted_diff_sha256": digest if diff else None}
    with (out_dir / "code_version.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row) + "\n")
    return row


def _dry_distill(system: str, user: str) -> tuple[str, float]:
    m = re.search(r"<(ev:[^>]+)>", user)
    if not m:
        return '{"lessons": []}', 0.0
    return json.dumps({"lessons": [{"cue": "dry-run lesson", "procedure": "run the module tests before finishing",
                                    "kind": "procedure", "evidence": [m.group(1)]}]}), 0.0


def _live_distill_fn(model: ModelRef) -> ModelFn:
    """Distillation through a costed OpenCode role session (exact input, no tools)."""
    from .role_model import role_model_fn

    return role_model_fn(model, "exec_distill")


# --------------------------------------------------------------------------------------------------
# Experience-loop factorial (views x experience)
# --------------------------------------------------------------------------------------------------

FACTORIAL_CONTRASTS: Mapping[str, Mapping[str, float]] = {
    "experience_alone (memory_exp - stock)": {"memory_exp": 1, "stock": -1},
    "experience_with_views (views_exp - views)": {"views_exp": 1, "views": -1},
    "views_alone (views - stock)": {"views": 1, "stock": -1},
    "combined (views_exp - stock)": {"views_exp": 1, "stock": -1},
    "interaction ((views_exp - views) - (memory_exp - stock))": {"views_exp": 1, "views": -1, "memory_exp": -1, "stock": 1},
}


def contrast(rows: Sequence[Mapping[str, Any]], weights: Mapping[str, float], metric: str, *, min_block: int = 0,
             iters: int = 4000, seed: int = 11) -> dict[str, Any]:
    """Weighted per-task contrast of arm means (replicates averaged), cluster-bootstrapped over tasks."""
    per: dict[str, dict[str, list[float]]] = {}
    for r in rows:
        if r["arm"] not in weights or int(r.get("block") or 0) < min_block:
            continue
        v = _value(r, metric)
        if v is not None:
            per.setdefault(r["task_id"], {}).setdefault(r["arm"], []).append(v)
    vals = [sum(w * statistics.mean(arms[a]) for a, w in weights.items())
            for arms in per.values() if all(a in arms for a in weights)]
    if not vals:
        return {"n_tasks": 0}
    rng = random.Random(seed)
    boots = sorted(statistics.mean(rng.choices(vals, k=len(vals))) for _ in range(iters))
    return {"n_tasks": len(vals), "estimate": round(statistics.mean(vals), 4),
            "ci95": [round(boots[int(0.025 * iters)], 4), round(boots[int(0.975 * iters) - 1], 4)]}


def factorial_analysis(out_dir: Path, *, tasks_per_block: int = 5) -> dict[str, Any]:
    rows = latest_rows(Path(out_dir) / "progress.jsonl")
    out: dict[str, Any] = {"contrasts": {}, "retained_value_later_blocks": {}, "admissions": {}}
    for name, w in FACTORIAL_CONTRASTS.items():
        out["contrasts"][name] = {m: contrast(rows, w, m) for m in ("full_pass", "f2p_fraction", "steps", "cost")}
    # Retained value: experience contrasts on tasks after the first block (when stores can be non-empty).
    for name in ("experience_alone (memory_exp - stock)", "experience_with_views (views_exp - views)"):
        out["retained_value_later_blocks"][name] = {m: contrast(rows, FACTORIAL_CONTRASTS[name], m, min_block=1)
                                                    for m in ("full_pass", "f2p_fraction")}
    blocks = _read_jsonl_rows(Path(out_dir) / "blocks.jsonl")
    for arm in sorted({b["arm"] for b in blocks}):
        bs = [b for b in blocks if b["arm"] == arm]
        reps = len({b["replicate"] for b in bs}) or 1
        tasks = len({r["task_id"] for r in rows if r["arm"] == arm}) or 1
        admitted = sum(int(b.get("admitted") or 0) for b in bs)
        out["admissions"][arm] = {"admitted": admitted, "rejected": sum(int(b.get("rejected") or 0) for b in bs),
                                  "per_task": round(admitted / (tasks * reps), 3),
                                  "final_active_lessons": [b["active_lessons"] for b in bs if b["block"] == max(x["block"] for x in bs)]}
    use: dict[str, Any] = {}
    for arm in ("memory_exp", "views_exp"):
        ar = [r for r in rows if r["arm"] == arm]
        if ar:
            use[arm] = {"runs": len(ar),
                        "runs_with_injected": sum(1 for r in ar if (r.get("metrics") or {}).get("injected_ids")),
                        "runs_using_recall": sum(1 for r in ar if ((r.get("metrics") or {}).get("verbs") or {}).get("evoh_recall")),
                        "runs_using_note": sum(1 for r in ar if ((r.get("metrics") or {}).get("verbs") or {}).get("evoh_note"))}
    out["experience_use"] = use
    return out


def _read_jsonl_rows(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]

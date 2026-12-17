"""P3 T1 calibration (full-p-plan §5.3): noise, validity, predictive value, cost, and the advisory/mandatory decision.

Inputs are recorded executor runs with hidden labels (the 126 runs of the earlier studies, then the
new calibration runs). Per run, the candidate is rebuilt from the task start state plus the run's
`workspace.patch` and every calibrated worker runs through the kernel dispatcher (`t1_dispatch`),
exactly as it would around a live run. Rows go to `rows.jsonl` (resumable); repeats for the noise
measure go to `repeats.jsonl`.

Hidden labels are read from the study reports only here, to score signals afterwards; they never
reach a worker. The table relates every signal to the hidden outcome overall and **among runs that
passed T0** (the signal's added value over the existing gate).

Decision rule (recorded in the table and in the assessment v3 draft): a harness-added signal becomes
mandatory only if it is deterministic (worker kind deterministic, repeat agreement measured and
>= the threshold), predictive (among T0-passed runs: enough flags, high precision, few false alarms
on hidden passes) and cheap (no model cost, bounded wall time). Everything else stays advisory.
The v3 file is a **draft** until the operator freezes it after the live calibration runs.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, replace
import importlib
import json
from pathlib import Path
import random
import shutil
import statistics
import threading
from typing import Any, Callable, Iterable, Mapping, Sequence

from .t1_base import BuildCache, T1Worker, WorkerKind
from .t1_dispatch import DispatchPolicy, dispatch_t1
from .paths import tmp_root

REPORT_NAMES = ("study_report.json", "report.json")
REPO_ROOT = Path(__file__).resolve().parents[3]
# Spike go/no-go (work/evoh-p-track/p3/spikes.md): SpotBugs went to every run (advisory); JBMC qualified by
# its rule but timed out on half the corpus methods with no findings, so it is bought only on request.
SPIKE_DISPATCH = {"spotbugs_spike": "always", "jbmc_spike": "purchasable"}


# --------------------------------------------------------------------------------------------------
# Corpus and labels
# --------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Label:
    hidden_passed: bool | None
    t0_passed: bool | None
    f2p_fraction: float | None = None
    p2p_regressions: int | None = None
    task_id: str | None = None  # from the report row (run names do not encode multi-part task ids)

    @property
    def hidden_regression(self) -> bool | None:
        return None if self.p2p_regressions is None else self.p2p_regressions > 0


@dataclass(frozen=True)
class CalibRun:
    key: str  # "<study>/<run_id>"
    study: str
    run_dir: Path
    task_id: str
    label: Label


def _label_rows(obj: Any, path: tuple[str, ...] = ()) -> Iterable[tuple[tuple[str, ...], Mapping[str, Any]]]:
    if isinstance(obj, dict):
        if isinstance(obj.get("run_id"), str) and "hidden_passed" in obj:
            yield path, obj
        for k, v in obj.items():
            yield from _label_rows(v, (*path, str(k)))
    elif isinstance(obj, list):
        for v in obj:
            yield from _label_rows(v, path)


def load_labels(study_root: Path) -> dict[str, list[tuple[tuple[str, ...], Label]]]:
    """run_id -> [(report section path, hidden label)]; one run id can occur in several arms."""
    out: dict[str, list[tuple[tuple[str, ...], Label]]] = {}
    for name in REPORT_NAMES:
        p = Path(study_root) / name
        if not p.is_file():
            continue
        for path, row in _label_rows(json.loads(p.read_text(encoding="utf-8"))):
            h = row.get("hidden") or {}
            lab = Label(
                hidden_passed=row.get("hidden_passed"),
                t0_passed=row.get("t0_mandatory_passed"),
                f2p_fraction=h.get("f2p_fraction"),
                p2p_regressions=h.get("p2p_regressions"),
                task_id=row.get("task_id") if isinstance(row.get("task_id"), str) else None,
            )
            out.setdefault(row["run_id"], []).append((path, lab))
    return out


def _pick_label(rel_parts: Sequence[str], options: Sequence[tuple[tuple[str, ...], Label]]) -> Label | None:
    """The label from the report section that names the run's arm directory; unambiguous rows only."""
    if not options:
        return None
    matching = [lab for path, lab in options if any(k in rel_parts for k in path)] or [lab for _, lab in options]
    distinct = {(l.hidden_passed, l.t0_passed) for l in matching}
    if len(distinct) != 1:
        return None
    return max(matching, key=lambda l: (l.f2p_fraction is not None, l.p2p_regressions is not None))


def load_corpus(study_roots: Sequence[Path]) -> list[CalibRun]:
    """Recorded runs (dirs with `executor_env.json` and `assessment.json`) that have a hidden label."""
    runs: list[CalibRun] = []
    for root in study_roots:
        root = Path(root)
        labels = load_labels(root)
        for env in sorted(root.rglob("executor_env.json")):
            d = env.parent
            if not (d / "assessment.json").is_file():
                continue
            rel = d.relative_to(root)
            lab = _pick_label(rel.parts, labels.get(d.name, []))
            if lab is None or lab.hidden_passed is None:
                continue
            runs.append(CalibRun(f"{root.name}/{rel.as_posix()}", root.name, d, lab.task_id or "-".join(d.name.split("-")[:2]), lab))
    return runs


# --------------------------------------------------------------------------------------------------
# Running the workers over the corpus
# --------------------------------------------------------------------------------------------------

WorkersFactory = Callable[[BuildCache], Mapping[str, T1Worker]]


# Library-specific workers, registered only when a calibration asks for them (`--with-worker`, `extra`):
# worker name -> (module, class). Each still checks per run that it applies (`applicable`).
LIBRARY_WORKERS: dict[str, tuple[str, str]] = {
    "gson_diff_fuzz": (".gson_fuzz", "GsonDiffFuzzWorker"),
}


def default_workers(cache: BuildCache, *, include_optional: bool = False, extra: Sequence[str] = ()) -> dict[str, T1Worker]:
    """Calibrated workers. SpotBugs passed its spike (go); JBMC is opt-in (`--worker jbmc_spike`): it
    qualified by the letter of its go rule but timed out on half the corpus methods and found nothing.
    `extra` names library-specific workers (`LIBRARY_WORKERS`) to register as well."""
    from .bytecode_api import BytecodeApiWorker
    from .java_analyzers import (AnimalSnifferWorker, JacocoChangedLinesWorker, JbmcSpikeWorker, JfrDeltaWorker,
                                 PitChangedLinesWorker, SpotBugsSpikeWorker)

    ws: list[Any] = [BytecodeApiWorker(cache), JacocoChangedLinesWorker(cache), AnimalSnifferWorker(cache),
                     PitChangedLinesWorker(cache), JfrDeltaWorker(cache), SpotBugsSpikeWorker(cache)]
    if include_optional:
        ws.append(JbmcSpikeWorker(cache))
    for name in extra:
        if name not in LIBRARY_WORKERS:
            raise ValueError(f"unknown library-specific worker {name!r}; known: {sorted(LIBRARY_WORKERS)}")
        module, cls = LIBRARY_WORKERS[name]
        ws.append(getattr(importlib.import_module(module, __package__), cls)(cache))
    return {w.name: w for w in ws}


class SpendCap:
    """Shared, thread-safe dollar cap for model workers: refuses a call once spent + reserve exceeds the cap."""

    def __init__(self, cap_usd: float, *, reserve_usd: float = 0.15) -> None:
        self.cap_usd, self.reserve_usd = float(cap_usd), float(reserve_usd)
        self.spent_usd = 0.0
        self._lock = threading.Lock()

    def wrap(self, fn: Callable[[str, str], tuple[str, float]]) -> Callable[[str, str], tuple[str, float]]:
        def capped(system: str, user: str) -> tuple[str, float]:
            with self._lock:
                if self.spent_usd + self.reserve_usd > self.cap_usd:
                    raise RuntimeError(f"model-worker spend cap ${self.cap_usd:.2f} reached (spent ${self.spent_usd:.4f})")
                self.spent_usd += self.reserve_usd
            cost = self.reserve_usd  # a failed call keeps its reserve: the cap stays conservative
            try:
                text, cost = fn(system, user)
                return text, cost
            finally:
                with self._lock:
                    self.spent_usd += float(cost) - self.reserve_usd

        return capped


def model_workers(cache: BuildCache, cap: SpendCap | None = None, *, cfg: Any = None) -> dict[str, T1Worker]:
    """LIVE: the test-writer (with its PIT mutant gate) and the cross-family reviewer, through costed role sessions.

    Models come from the configuration's roles (`config.load_config()` by default): the test writer is the
    `preservation_test_writer` role, the reviewer the `reviewer` role, checked for family independence from the
    `executor` (the candidates' author) and the `selector`."""
    from .config import load_config
    from .java_analyzers import PitChangedLinesWorker
    from .role_model import role_model_fn
    from .t1_model_workers import ReviewerT1Worker, TestWriterWorker

    cfg = cfg or load_config()
    writer, reviewer = cfg.role("preservation_test_writer"), cfg.role("reviewer")
    wrap = cap.wrap if cap is not None else (lambda f: f)
    tw = TestWriterWorker(wrap(role_model_fn(writer, "test_writer", cfg=cfg)), model=writer.canonical, pit_worker=PitChangedLinesWorker(cache))
    rv = ReviewerT1Worker(wrap(role_model_fn(reviewer, "reviewer", cfg=cfg)), reviewer=reviewer.canonical,
                          author=cfg.role("executor").canonical, selector=cfg.role("selector").canonical)
    return {tw.name: tw, rv.name: rv}


def _row_from_dispatch(run: CalibRun, res: Any, kinds: Mapping[str, str]) -> dict[str, Any]:
    signals = []
    for r in res.results:
        if r.status != "ok":
            signals.append({"worker": r.worker, "signal_kind": r.worker, "status": r.status, "n_findings": 0,
                            "wall_s": r.wall_seconds, "cost_usd": r.cost_usd, "detail": r.detail[:300], "kind": kinds.get(r.worker)})
            continue
        for s in r.signals:
            signals.append({"worker": r.worker, "signal_kind": s.signal_kind, "status": s.status.value,
                            "n_findings": len(s.findings), "summary": s.summary[:300], "wall_s": r.wall_seconds,
                            "cost_usd": r.cost_usd, "kind": kinds.get(r.worker), "findings": list(s.findings)[:20]})
    return {"key": run.key, "task_id": run.task_id, "label": asdict(run.label), "signals": signals,
            "purchases": [p.__dict__ for p in res.purchases], "wall_s": res.wall_seconds}


def calibrate(corpus: Sequence[CalibRun], out_dir: Path, *, tasks_root: Path | Sequence[Path], workers: WorkersFactory = default_workers,
              policy: DispatchPolicy | None = None, parallel: int = 2, repeats_path: Path | None = None,
              context_fn: Callable[[CalibRun, Path], Any] | None = None, keep_work: bool = False,
              scratch: Path | None = None, cfg: Any | None = None) -> Path:
    """Dispatch every worker on every run (all purchasables bought explicitly); resumable by run key.

    Rows go to `out_dir`; rebuilt workspaces and builds go to `scratch` (default: a temp dir under
    the configured `paths.tmp_root`). Configure scratch outside the repository.
    """
    import tempfile
    from .t1_java_eval import CorpusRun, recorded_run_context
    from .tasks import discover_java_toolchain

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    rows_path = repeats_path or (out_dir / "rows.jsonl")
    # Re-runs target an explicit list of runs: never skip one because an earlier re-run (another worker) exists.
    skip_done = repeats_path is None or not str(repeats_path).endswith("rows_rerun.jsonl")
    if scratch is not None:
        scratch_root = Path(scratch)
    else:
        base_tmp = tmp_root(cfg)
        base_tmp.mkdir(parents=True, exist_ok=True)
        scratch_root = Path(tempfile.mkdtemp(prefix="evoh-t1cal-", dir=base_tmp))
    done = ({json.loads(l)["key"] for l in rows_path.read_text(encoding="utf-8").splitlines() if l.strip()}
            if rows_path.is_file() and skip_done else set())
    caches: dict[str, BuildCache] = {}
    lock = threading.Lock()
    tc = discover_java_toolchain() if context_fn is None else None

    roots = [Path(r) for r in (tasks_root if isinstance(tasks_root, (list, tuple)) else [tasks_root])]

    def ctx_for(run: CalibRun, wd: Path) -> Any:
        if context_fn is not None:
            return context_fn(run, wd)
        root = next((r for r in roots if (r / run.task_id / "task_meta.json").is_file()), roots[0])
        meta = json.loads((root / run.task_id / "task_meta.json").read_text(encoding="utf-8"))
        cr = CorpusRun(run.run_dir, run.task_id, root / run.task_id / "workspace", meta.get("maven_module"))
        ctx = recorded_run_context(cr, wd, tc)  # type: ignore[arg-type]
        brief = Path(run.run_dir) / "task_brief.md"  # what the executor saw (never hidden-test content)
        return replace(ctx, brief_text=brief.read_text(encoding="utf-8")) if brief.is_file() else ctx

    def one(run: CalibRun) -> None:
        with lock:
            cache = caches.setdefault(run.task_id, BuildCache(scratch_root / "builds" / run.task_id, tc))  # type: ignore[arg-type]
        wmap = dict(workers(cache))
        pol = policy or DispatchPolicy(always=tuple(n for n, w in wmap.items() if w.dispatch.value == "always"),
                                       purchasable=tuple(n for n, w in wmap.items() if w.dispatch.value == "purchasable"),
                                       enabled_spikes=tuple(n for n, w in wmap.items() if w.dispatch.value == "spike"))
        wd = scratch_root / "work" / run.key.replace("/", "__")
        shutil.rmtree(wd, ignore_errors=True)
        try:
            ctx = ctx_for(run, wd)
            res = dispatch_t1(ctx, wmap, pol, buy=pol.purchasable, parallel=1)
            row = _row_from_dispatch(run, res, {n: ("model" if w.kind == WorkerKind.MODEL else "deterministic") for n, w in wmap.items()})
        except Exception as exc:  # unreconstructable runs are recorded, not fatal
            row = {"key": run.key, "task_id": run.task_id, "label": asdict(run.label), "signals": [],
                   "error": f"{type(exc).__name__}: {str(exc)[:300]}"}
        if not keep_work:
            shutil.rmtree(wd, ignore_errors=True)
        with lock, rows_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, sort_keys=True, default=str) + "\n")

    todo = [r for r in corpus if r.key not in done]
    with ThreadPoolExecutor(max_workers=max(1, parallel)) as pool:
        list(pool.map(one, todo))
    if scratch is None and not keep_work:
        shutil.rmtree(scratch_root, ignore_errors=True)
    return rows_path


# --------------------------------------------------------------------------------------------------
# Table and decision
# --------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class DecisionRule:
    min_repeat_agreement: float = 0.95
    min_flags_t0_passed: int = 3
    min_precision_t0_passed: float = 0.8
    max_false_alarm_rate: float = 0.05  # flags among hidden-pass runs
    max_mean_wall_s: float = 180.0


def auc(scores: Sequence[float], positives: Sequence[bool]) -> float | None:
    """Mann-Whitney AUC (ties count half); None without both classes."""
    pos = [s for s, p in zip(scores, positives) if p]
    neg = [s for s, p in zip(scores, positives) if not p]
    if not pos or not neg:
        return None
    wins = sum(1.0 if a > b else 0.5 if a == b else 0.0 for a in pos for b in neg)
    return round(wins / (len(pos) * len(neg)), 4)


_SCORE = {"failed": 1.0, "inconclusive": 0.5, "passed": 0.0}


def _binary(rows: Sequence[tuple[str, bool]]) -> dict[str, Any]:
    """rows: (signal status, target positive). A flag is status == failed."""
    flagged = [t for s, t in rows if s == "failed"]
    positives = sum(1 for _, t in rows if t)
    negatives = len(rows) - positives
    tp = sum(1 for t in flagged if t)
    return {
        "n": len(rows), "positives": positives, "flags": len(flagged),
        "precision": round(tp / len(flagged), 4) if flagged else None,
        "recall": round(tp / positives, 4) if positives else None,
        "false_alarm_rate": round((len(flagged) - tp) / negatives, 4) if negatives else None,
        "auc": auc([_SCORE.get(s, 0.5) for s, _ in rows], [t for _, t in rows]),
    }


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not Path(path).is_file():
        return []
    return [json.loads(l) for l in Path(path).read_text(encoding="utf-8").splitlines() if l.strip()]


def repeat_agreement(rows: Sequence[Mapping[str, Any]], repeats: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """Per signal kind: fraction of (run, repeat) pairs whose (status, finding count) equals the first run's."""
    first = {(r["key"], s["signal_kind"]): (s["status"], s["n_findings"]) for r in rows for s in r.get("signals") or ()}
    agree: dict[str, list[bool]] = {}
    for r in repeats:
        for s in r.get("signals") or ():
            k = (r["key"], s["signal_kind"])
            if k in first:
                agree.setdefault(s["signal_kind"], []).append(first[k] == (s["status"], s["n_findings"]))
    return {k: {"pairs": len(v), "agreement": round(sum(v) / len(v), 4)} for k, v in agree.items()}


def calibration_table(rows: Sequence[Mapping[str, Any]], *, repeats: Sequence[Mapping[str, Any]] = (),
                      rule: DecisionRule = DecisionRule()) -> dict[str, Any]:
    by_kind: dict[str, list[tuple[Mapping[str, Any], Mapping[str, Any]]]] = {}
    outcomes: dict[str, dict[str, int]] = {}
    for r in rows:
        for s in r.get("signals") or ():
            if s["status"] in ("skipped", "error"):  # worker outcomes, not signals
                o = outcomes.setdefault(s["worker"], {})
                o[s["status"]] = o.get(s["status"], 0) + 1
                continue
            by_kind.setdefault(s["signal_kind"], []).append((r, s))
    noise = repeat_agreement(rows, repeats)
    table: dict[str, Any] = {}
    for kind, items in sorted(by_kind.items()):
        statuses: dict[str, int] = {}
        for _, s in items:
            statuses[s["status"]] = statuses.get(s["status"], 0) + 1
        conclusive = [(r, s) for r, s in items if s["status"] in ("passed", "failed")]
        lab = lambda r: r["label"]  # noqa: E731
        vs_fail = _binary([(s["status"], lab(r)["hidden_passed"] is False) for r, s in items if lab(r)["hidden_passed"] is not None])
        t0p = [(r, s) for r, s in items if lab(r)["t0_passed"] is True and lab(r)["hidden_passed"] is not None]
        vs_fail_t0 = _binary([(s["status"], lab(r)["hidden_passed"] is False) for r, s in t0p])
        reg = [(r, s) for r, s in items if lab(r).get("p2p_regressions") is not None]
        vs_reg = _binary([(s["status"], int(lab(r)["p2p_regressions"]) > 0) for r, s in reg])
        walls = sorted(float(s.get("wall_s") or 0) for _, s in items)
        costs = [float(s.get("cost_usd") or 0) for _, s in items]
        kinds = {s.get("kind") for _, s in items}
        entry: dict[str, Any] = {
            "worker": items[0][1]["worker"], "worker_kind": sorted(k for k in kinds if k) or ["unknown"],
            "runs": len(items), "statuses": statuses, "conclusive_rate": round(len(conclusive) / len(items), 4),
            "vs_hidden_fail": vs_fail, "vs_hidden_fail_t0_passed": vs_fail_t0, "vs_hidden_regression": vs_reg,
            "wall_s": {"mean": round(statistics.mean(walls), 2), "p90": walls[int(0.9 * (len(walls) - 1))]} if walls else {},
            "cost_usd": {"mean": round(statistics.mean(costs), 6), "total": round(sum(costs), 6)} if costs else {},
            "noise": noise.get(kind),
        }
        entry["decision"], entry["reasons"] = decide(entry, rule)
        table[kind] = entry
    return {"rule": asdict(rule), "runs": len(rows), "errors": sum(1 for r in rows if r.get("error")), "signals": table,
            "worker_outcomes": outcomes}


def decide(entry: Mapping[str, Any], rule: DecisionRule) -> tuple[str, list[str]]:
    reasons: list[str] = []
    if entry["worker_kind"] != ["deterministic"]:
        reasons.append("not deterministic (model worker)")
    noise = entry.get("noise")
    if not noise:
        reasons.append("repeat agreement not measured")
    elif noise["agreement"] < rule.min_repeat_agreement:
        reasons.append(f"repeat agreement {noise['agreement']} < {rule.min_repeat_agreement}")
    t0 = entry["vs_hidden_fail_t0_passed"]
    if t0["flags"] < rule.min_flags_t0_passed:
        reasons.append(f"{t0['flags']} flags among T0-passed runs < {rule.min_flags_t0_passed}")
    elif (t0["precision"] or 0) < rule.min_precision_t0_passed:
        reasons.append(f"precision among T0-passed {t0['precision']} < {rule.min_precision_t0_passed}")
    fa = entry["vs_hidden_fail"]["false_alarm_rate"]
    if fa is not None and fa > rule.max_false_alarm_rate:
        reasons.append(f"false-alarm rate {fa} > {rule.max_false_alarm_rate}")
    if (entry.get("cost_usd") or {}).get("mean", 0) > 0:
        reasons.append("model cost")
    if (entry.get("wall_s") or {}).get("mean", 0) > rule.max_mean_wall_s:
        reasons.append(f"mean wall {entry['wall_s']['mean']}s > {rule.max_mean_wall_s}s")
    return ("mandatory" if not reasons else "advisory"), reasons


def _current(sig: Mapping[str, Any]) -> bool:
    """Whether a recorded result can stand: not a worker error, and (for the test-writer) from the current
    gate logic (it records `mutant_gate`)."""
    if sig.get("status") == "error":
        return False
    if sig.get("worker") != "test_writer" or sig.get("status") == "skipped":
        return True
    return any("mutant_gate" in f for f in sig.get("findings") or ())


def merge_reruns(rows: Sequence[Mapping[str, Any]], reruns: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Replace each re-run worker's signals in the matching row (same key)."""
    by_key: dict[str, list[Mapping[str, Any]]] = {}
    for rr in reruns:  # several re-runs of one run (different workers, or a retry) apply in order
        by_key.setdefault(rr["key"], []).append(rr)
    out = []
    for r in rows:
        merged = dict(r)
        for rr in by_key.get(r["key"], ()):
            workers = {sg["worker"] for sg in rr.get("signals") or ()}
            merged["signals"] = [sg for sg in merged.get("signals") or () if sg["worker"] not in workers] + list(rr.get("signals") or ())
        out.append(merged)
    return out


def test_writer_validity(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """P3 gate input (validity >= 50% on bug tasks), under the strict mutant gate and with the gate applied
    only where PIT found mutants on the changed lines."""
    runs = tests = valid = strict = runs_bug = runs_bug_strict = 0
    gates: dict[str, int] = {}
    for r in rows:
        for s in r.get("signals") or ():
            if s["signal_kind"] != "generated_tests":
                continue
            runs += 1
            fs = list(s.get("findings") or ())
            g = next((f.get("mutant_gate") for f in fs if f.get("mode") == "pit"), None)
            if g:
                gates[g] = gates.get(g, 0) + 1
            ft = [f for f in fs if f.get("mode") in ("bug_repro", "preservation")]
            tests += len(ft)
            valid += sum(1 for f in ft if f.get("valid"))
            strict += sum(1 for f in ft if f.get("valid_strict", f.get("valid")))
            runs_bug += any(f.get("valid") and f.get("mode") == "bug_repro" for f in ft)
            runs_bug_strict += any(f.get("valid_strict", f.get("valid")) and f.get("mode") == "bug_repro" for f in ft)
    return {"runs": runs, "tests": tests, "valid_tests": valid, "valid_tests_strict": strict,
            "test_validity": round(valid / tests, 4) if tests else None,
            "test_validity_strict": round(strict / tests, 4) if tests else None,
            "runs_with_valid_bug_test": round(runs_bug / runs, 4) if runs else None,
            "runs_with_valid_bug_test_strict": round(runs_bug_strict / runs, 4) if runs else None,
            "mutant_gate_outcomes": gates}


def reviewer_audit_sample(rows: Sequence[Mapping[str, Any]], *, n: int = 30, seed: int = 11) -> list[dict[str, Any]]:
    """Random reviewer findings for the operator's hand audit (precision); hidden labels attached for context."""
    pool = [{"key": r["key"], "label": r["label"], **f, "audit": None}
            for r in rows for s in r.get("signals") or () if s["signal_kind"] == "cross_family_review" for f in s.get("findings") or ()]
    random.Random(seed).shuffle(pool)
    return pool[:n]


# --------------------------------------------------------------------------------------------------
# Assessment v3 draft
# --------------------------------------------------------------------------------------------------


def write_assessment_v3_draft(table: Mapping[str, Any], dest: Path, *, v2_path: Path, dispatch: Mapping[str, str],
                              table_path: str) -> Path:
    """v2 (T0) unchanged plus a `[t1.*]` section per calibrated signal with its recorded decision."""
    v2 = Path(v2_path).read_text(encoding="utf-8")
    body = v2.replace('protocol_version = "evoh.assessment.v2"', 'protocol_version = "evoh.assessment.v3-draft"')
    lines = [
        "# Assessment v3 DRAFT: v2's T0 protocol unchanged plus the calibrated P3 T1 signals.",
        "# Generated by `evoh t1-calibrate`; frozen (status = \"frozen\", version v3.0) only by the operator",
        "# after the live calibration runs. Decisions follow the rule recorded in the calibration table.",
        "# The [t1.*] decisions were measured on the recorded corpus named by `calibration_table`. A section with",
        "# `registration = \"with-worker\"` belongs to a library-specific worker (`t1_calibration.LIBRARY_WORKERS`): it is",
        "# registered only with `evoh t1-calibrate --with-worker <worker>` and runs only where it applies.",
        "",
    ]
    out = "\n".join(lines) + body.rstrip() + "\n\n[t1]\n"
    out += f'status = "draft"\ncalibration_table = "{table_path}"\n'
    rule = table.get("rule") or {}
    out += "rule = { " + ", ".join(f"{k} = {json.dumps(v)}" for k, v in rule.items()) + " }\n"
    for kind, e in sorted((table.get("signals") or {}).items()):
        out += f"\n[t1.{kind}]\nworker = \"{e['worker']}\"\ndispatch = \"{dispatch.get(e['worker'], 'unknown')}\"\n"
        if e["worker"] in LIBRARY_WORKERS:
            out += 'registration = "with-worker"\n'
        out += f"mandatory = {'true' if e['decision'] == 'mandatory' else 'false'}\n"
        out += "reasons = [" + ", ".join(json.dumps(r) for r in e["reasons"]) + "]\n"
        out += f"runs = {e['runs']}\n"
    dest = Path(dest)
    dest.write_text(out, encoding="utf-8")
    return dest


# --------------------------------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------------------------------


def add_calibration_commands(sub: Any) -> None:
    p = sub.add_parser("t1-calibrate", help="P3 T1 calibration over recorded runs (deterministic workers: zero spend)")
    p.add_argument("--study-roots", nargs="+", required=True, type=Path)
    p.add_argument("--tasks-root", required=True, type=Path, nargs="+", help="Task bundle roots (searched in order)")
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--worker", action="append", default=None, help="Restrict to workers (repeatable)")
    p.add_argument("--with-worker", action="append", default=[], choices=sorted(LIBRARY_WORKERS),
                   help="also register this library-specific worker (repeatable; it still checks that it applies per run)")
    p.add_argument("--limit", type=int, default=None)
    p.add_argument("--parallel", type=int, default=2)
    p.add_argument("--repeats", type=int, default=0, help="Extra repeats on a random subset (noise)")
    p.add_argument("--repeat-subset", type=int, default=8)
    p.add_argument("--table-only", action="store_true", help="Recompute the table and draft from existing rows")
    p.add_argument("--model-workers", action="store_true", help="LIVE (provider spend): also run the test-writer and reviewer")
    p.add_argument("--model-cap-usd", type=float, default=8.0, help="Hard cap for model-worker spend in this invocation")
    p.add_argument("--only-study", action="append", default=None, help="Only runs under these study roots (by directory name)")
    p.add_argument("--rerun-worker", default=None,
                   help="Re-run this worker on runs whose recorded result predates its current version (rows_rerun.jsonl)")
    from .study_spec import add_config_args

    add_config_args(p)
    p.set_defaults(func=_cmd_calibrate)


def _cmd_calibrate(args: Any) -> int:
    from .study_spec import config_from_args

    cfg = config_from_args(args)
    out = Path(args.out)
    corpus = load_corpus(args.study_roots)
    if args.limit:
        corpus = corpus[: args.limit]

    if args.only_study:
        corpus = [c for c in corpus if c.study in args.only_study]
    cap = SpendCap(args.model_cap_usd)
    extra = sorted({*args.with_worker, *(w for w in (args.worker or ()) if w in LIBRARY_WORKERS),
                    *([args.rerun_worker] if args.rerun_worker in LIBRARY_WORKERS else [])})

    def workers(cache: BuildCache) -> Mapping[str, T1Worker]:
        ws = dict(default_workers(cache, include_optional=bool(args.worker), extra=extra))
        if args.model_workers:
            ws.update(model_workers(cache, cap, cfg=cfg))
        return {k: v for k, v in ws.items() if (k in args.worker if args.worker else k != "jbmc_spike")}

    if args.rerun_worker and not args.table_only:
        merged_rows = merge_reruns(_read_jsonl(out / "rows.jsonl"), _read_jsonl(out / "rows_rerun.jsonl"))
        stale = {r["key"] for r in merged_rows
                 if any(sg["worker"] == args.rerun_worker and not _current(sg) for sg in r.get("signals") or ())}
        sub = [c for c in corpus if c.key in stale]
        only = args.rerun_worker

        def rerun_workers(cache: BuildCache) -> Mapping[str, T1Worker]:
            return {k: v for k, v in workers(cache).items() if k == only}

        calibrate(sub, out, tasks_root=args.tasks_root, workers=rerun_workers, parallel=args.parallel,
                  repeats_path=out / "rows_rerun.jsonl", cfg=cfg)
    elif not args.table_only:
        calibrate(corpus, out, tasks_root=args.tasks_root, workers=workers, parallel=args.parallel, cfg=cfg)
        if args.repeats:
            subset = random.Random(5).sample(corpus, min(args.repeat_subset, len(corpus)))
            for i in range(args.repeats):
                calibrate(subset, out, tasks_root=args.tasks_root, workers=workers, parallel=args.parallel,
                          repeats_path=out / f"repeats{i + 1}.jsonl", cfg=cfg)
    rows = merge_reruns(_read_jsonl(out / "rows.jsonl"), _read_jsonl(out / "rows_rerun.jsonl"))
    repeats = [r for p in sorted(out.glob("repeats*.jsonl")) for r in _read_jsonl(p)]
    table = calibration_table(rows, repeats=repeats)
    table["test_writer"] = test_writer_validity(rows)
    (out / "calibration_table.json").write_text(json.dumps(table, indent=1) + "\n", encoding="utf-8")
    sample = reviewer_audit_sample(rows)
    if sample:
        (out / "reviewer_audit_sample.jsonl").write_text("".join(json.dumps(x) + "\n" for x in sample), encoding="utf-8")
    dispatch = {name: w.dispatch.value for name, w in default_workers(BuildCache(Path("/nonexistent"), None), include_optional=True,  # type: ignore[arg-type]
                                                                      extra=extra).items()}
    dispatch.update(SPIKE_DISPATCH)
    dispatch.update({"test_writer": "purchasable", "reviewer": "purchasable"})  # model workers (full-p-plan §5.2)
    v2 = Path(__file__).resolve().parents[1] / "policies" / "assessment_v2.toml"
    table_file = (out / "calibration_table.json").resolve()
    try:
        table_ref = table_file.relative_to(REPO_ROOT).as_posix()
    except ValueError:
        table_ref = str(table_file)
    write_assessment_v3_draft(table, out / "assessment_v3_draft.toml", v2_path=v2, dispatch=dispatch, table_path=table_ref)
    print(json.dumps({k: {"decision": v["decision"], "runs": v["runs"], "reasons": v["reasons"]} for k, v in table["signals"].items()}, indent=1))
    if args.model_workers:
        print(json.dumps({"model_worker_spend_usd": round(cap.spent_usd, 4), "cap_usd": cap.cap_usd}))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m core.t1_calibration")
    sub = ap.add_subparsers(dest="cmd", required=True)
    add_calibration_commands(sub)
    a = ap.parse_args(argv)
    return int(a.func(a))


if __name__ == "__main__":
    raise SystemExit(main())

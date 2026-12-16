"""Fitness v2: conservative, evidence-calibrated candidate assessment and selection (evoh-b §B-1, Phase 2).

Contracts:
- One `FitnessReport` per candidate:
  - `gates`: trusted mandatory gates, each `pass`, `fail`, `inconclusive` or `not-applicable`, with provenance.
    A report is eligible only if it carries the T0 gate (or an explicit `not-applicable` T0 with a reason),
    every other gate passes or is not applicable, and at least one gate passed. An empty gate set is never
    eligible; `inconclusive` is never a pass.
  - `features`: advisory values (`None` = missing, never coerced to 0), applicable by task type.
  - candidate-independent test results per *task* reading (`valid_probe_readings` is the set validated on the
    task's start state; `probe_results` maps a reading to `pass`/`fail`/`unknown`).
- Gates come from the run's T0 assessment and, by task kind, from assessor results (OpenJML ESC/feasibility and
  the edit guard for VEK/JML1, the public check for frontier tasks). The bytecode override rule is advisory.
- Probe dominance: a candidate is removed only if another candidate passes a strict superset of the readings
  both were scored on, robustly to unknown results; alternative readings make the gate abstain.
- Candidate-conditioned tests stay advisory (never self-scored, per-source equal weights, LOSO sensitivity).
- Advisory features enter ranking only when admitted by *incremental selection value*: held-out selection
  regret on recorded candidate pools must improve by a declared margin over the ranking without the feature
  (leave-group-out), without harm on a time-ordered forward split.
- Selection: gates → probe dominance → conservative ranking (pool-normalized, margin ε) → the Sol selector among
  `tie_labels` when fitness is not decisive. All ineligible → the exact incumbent with the best T0 result.
- Evaluation (`fit_fitness_v2_on_registry`, `fitness_evaluation_report`): DEV registry only (P18); pools are the
  recorded selection decisions and the runs of one task in one study; primary metrics are selection regret
  against the best candidate in the pool (graded hidden outcome), false gate exclusions, selected full-pass rate,
  regressions and evaluation cost; AUC and Brier are secondary.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, field
from datetime import datetime
import json
import math
from pathlib import Path
import re
from typing import Any, Callable, Collection, Iterable, Mapping, Sequence

from .records import SplitKind, sha256_json
from .registry import RegistryEntry

FITNESS_SCHEMA = "evoh.fitness.v2"
GATE_STATUSES = frozenset({"pass", "fail", "inconclusive", "not-applicable"})
T0_GATE = "t0"

PROBE_PASS, PROBE_FAIL, PROBE_UNKNOWN = "pass", "fail", "unknown"
_PROBE_STATUS = {
    "pass": PROBE_PASS,
    "passed": PROBE_PASS,
    "fail": PROBE_FAIL,
    "failed": PROBE_FAIL,
    "compile_error": PROBE_FAIL,  # the reading does not fit the candidate's API: a real failure of that reading
}

# No production default names a task root, a study or a recorded data set: task roots, manifests, registry roots,
# probe evaluations and calibration rows are explicit arguments (`[paths]` of the configuration for the CLI).


def normalize_probe_status(raw: Any) -> str:
    """`pass` / `fail` / `unknown`. Infrastructure outcomes (error, timeout, missing) are unknown, never failing."""
    return _PROBE_STATUS.get(str(raw or "").strip().lower(), PROBE_UNKNOWN)


# ── Report types ─────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class GateResult:
    name: str
    status: str  # "pass" | "fail" | "inconclusive" | "not-applicable"
    provenance: str
    detail: str = ""

    def __post_init__(self) -> None:
        if self.status not in GATE_STATUSES:
            raise ValueError(f"invalid gate status {self.status!r}; expected one of {sorted(GATE_STATUSES)}")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "GateResult":
        return cls(str(d["name"]), str(d["status"]), str(d.get("provenance", "")), str(d.get("detail", "")))


@dataclass(frozen=True)
class FeatureValue:
    name: str
    value: float | None  # None = missing (NEVER coerced to 0.0)
    applicable: bool
    provenance: str
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "FeatureValue":
        v = d.get("value")
        return cls(str(d["name"]), None if v is None else float(v), bool(d.get("applicable", True)),
                   str(d.get("provenance", "")), str(d.get("detail", "")))


@dataclass(frozen=True)
class FitnessReport:
    """Unified Fitness v2 report for one candidate rollout."""

    candidate_label: str
    run_id: str
    task_id: str
    task_type: str
    fitness_version: str
    gates: Mapping[str, GateResult]
    features: Mapping[str, FeatureValue]
    valid_probe_readings: frozenset[str] = frozenset()  # the TASK's readings validated on the start state
    probe_results: Mapping[str, str] = field(default_factory=dict)  # reading -> pass/fail/unknown
    advisory_diagnostics: Mapping[str, Any] = field(default_factory=dict)
    is_incumbent: bool = False
    is_replicate: bool = False
    original_run_id: str | None = None
    t0_failures: int | None = None  # failed T0 checks (orders failing incumbents for the all-ineligible rule)

    def probe_status(self, reading: str) -> str:
        return normalize_probe_status(self.probe_results.get(reading))

    @property
    def passed_probe_readings(self) -> frozenset[str]:
        return frozenset(r for r in self.valid_probe_readings if self.probe_status(r) == PROBE_PASS)

    @property
    def failed_probe_readings(self) -> frozenset[str]:
        return frozenset(r for r in self.valid_probe_readings if self.probe_status(r) == PROBE_FAIL)

    @property
    def unknown_probe_readings(self) -> frozenset[str]:
        return frozenset(r for r in self.valid_probe_readings if self.probe_status(r) == PROBE_UNKNOWN)

    def ineligibility_reasons(self) -> list[str]:
        """Why the mandatory gates do not admit this candidate (empty list = eligible)."""
        if not self.gates:
            return ["no mandatory gate recorded (an empty gate set is never eligible)"]
        reasons: list[str] = []
        t0 = self.gates.get(T0_GATE)
        if t0 is None:
            reasons.append("no T0 gate recorded (T0, or T0 not-applicable with a reason, is required)")
        elif t0.status == "not-applicable" and not t0.detail.strip():
            reasons.append("T0 marked not-applicable without a reason")
        for name, g in sorted(self.gates.items()):
            if g.status in ("pass", "not-applicable"):
                continue
            reasons.append(f"gate {name} is {g.status}" + (f" ({g.detail[:160]})" if g.detail else ""))
        if not any(g.status == "pass" for g in self.gates.values()):
            reasons.append("no mandatory gate passed")
        return reasons

    @property
    def mandatory_eligible(self) -> bool:
        """Every applicable mandatory gate passes (inconclusive is NOT a pass), with T0 present or explained."""
        return not self.ineligibility_reasons()

    def feature_value(self, name: str) -> float | None:
        fv = self.features.get(name)
        if fv is None or not fv.applicable:
            return None
        return fv.value

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": FITNESS_SCHEMA,
            "candidate_label": self.candidate_label,
            "run_id": self.run_id,
            "task_id": self.task_id,
            "task_type": self.task_type,
            "fitness_version": self.fitness_version,
            "mandatory_eligible": self.mandatory_eligible,
            "ineligibility_reasons": self.ineligibility_reasons(),
            "gates": {k: v.to_dict() for k, v in sorted(self.gates.items())},
            "features": {k: v.to_dict() for k, v in sorted(self.features.items())},
            "valid_probe_readings": sorted(self.valid_probe_readings),
            "probe_results": {k: normalize_probe_status(v) for k, v in sorted(self.probe_results.items())},
            "advisory_diagnostics": dict(self.advisory_diagnostics),
            "is_incumbent": self.is_incumbent,
            "is_replicate": self.is_replicate,
            "original_run_id": self.original_run_id,
            "t0_failures": self.t0_failures,
        }

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "FitnessReport":
        return cls(
            candidate_label=str(d["candidate_label"]),
            run_id=str(d["run_id"]),
            task_id=str(d["task_id"]),
            task_type=str(d["task_type"]),
            fitness_version=str(d["fitness_version"]),
            gates={k: GateResult.from_dict(v) for k, v in (d.get("gates") or {}).items()},
            features={k: FeatureValue.from_dict(v) for k, v in (d.get("features") or {}).items()},
            valid_probe_readings=frozenset(d.get("valid_probe_readings") or ()),
            probe_results=dict(d.get("probe_results") or {}),
            advisory_diagnostics=dict(d.get("advisory_diagnostics") or {}),
            is_incumbent=bool(d.get("is_incumbent", False)),
            is_replicate=bool(d.get("is_replicate", False)),
            original_run_id=d.get("original_run_id"),
            t0_failures=None if d.get("t0_failures") is None else int(d["t0_failures"]),
        )


# ── Advisory feature extraction (T1 signals of the registry / calibration rows / live SignalRecords) ──────


@dataclass(frozen=True)
class AdvisoryFeatureSpec:
    """A candidate advisory feature. Values are oriented so that higher is the declared-better direction."""

    name: str
    signal_kind: str | None
    maven_only: bool
    orientation: str


ADVISORY_FEATURES: dict[str, AdvisoryFeatureSpec] = {
    "jacoco_changed_lines": AdvisoryFeatureSpec(
        "jacoco_changed_lines", "jacoco_changed_lines", True,
        "sum(covered) / sum(executable) over changed files; higher is better (P3: uncovered changed lines flag "
        "hidden failure, AUC 0.60)"),
    "has_fuzz_delta": AdvisoryFeatureSpec(
        "has_fuzz_delta", "gson_diff_fuzz", True,
        "1 if the Gson differential fuzzer saw any categorized behaviour change vs the start state; 'no fuzz "
        "delta' predicts hidden failure (P3: AUC 0.64), so a delta is the better direction"),
    "spotbugs_clean": AdvisoryFeatureSpec(
        "spotbugs_clean", "spotbugs_delta", True, "1 if SpotBugs reports no new finding on the changed classes"),
    "pit_mutation_score": AdvisoryFeatureSpec(
        "pit_mutation_score", "pit_changed_lines", True,
        "PIT mutation score on the changed lines (killed / mutants on changed lines); higher is better"),
    "neg_cost_usd": AdvisoryFeatureSpec(
        "neg_cost_usd", None, False,
        "minus the executor cost in USD (cheaper is better); pool-normalized like every other feature"),
}
DEFAULT_CANDIDATE_FEATURES: tuple[str, ...] = tuple(ADVISORY_FEATURES)
_MAVEN_KINDS = frozenset({"maven", "composed_maven", "logprof"})


def _signal_dict(s: Any) -> dict[str, Any]:
    if isinstance(s, Mapping):
        return dict(s)
    if hasattr(s, "to_dict"):
        return dict(s.to_dict())
    raise TypeError(f"unsupported signal object {type(s).__name__}")


def normalize_signals(signals: Any) -> dict[str, dict[str, Any]]:
    """`{signal_kind: signal}` from a registry mapping, a calibration row's list, or `SignalRecord`s.

    A signal of a run whose worker did not apply is recorded under the worker's name with status `skipped`
    (e.g. `spotbugs_spike`); it never overrides a real signal of the same kind.
    """
    if not signals:
        return {}
    if isinstance(signals, Mapping):
        items = [(str(k), _signal_dict(v)) for k, v in signals.items()]
    else:
        items = []
        for s in signals:
            d = _signal_dict(s)
            items.append((str(d.get("signal_kind") or d.get("worker") or "unknown"), d))
    out: dict[str, dict[str, Any]] = {}
    for kind, d in items:
        if kind in out and str(d.get("status")) in ("skipped", "error") and str(out[kind].get("status")) not in ("skipped", "error"):
            continue
        out[kind] = d
    return out


_JACOCO_SUMMARY = re.compile(r"changed executable lines (\d+): covered (\d+)")
_FUZZ_NONE = re.compile(r"\bno behaviour deltas in (\d+)")
_FUZZ_SOME = re.compile(r"(\d+) behaviour deltas in (\d+)")
_SPOTBUGS_NEW = re.compile(r"\bnew (\d+)\b")


def _jacoco(sig: Mapping[str, Any]) -> tuple[float | None, str]:
    if sig.get("status") not in ("passed", "failed", "inconclusive"):
        return None, f"jacoco {sig.get('status')}: {sig.get('detail') or 'not run'}"
    covered = executable = 0
    seen = False
    for f in sig.get("findings") or ():
        if isinstance(f, Mapping) and "executable" in f:
            seen = True
            covered += int(f.get("covered") or 0)
            executable += int(f.get("executable") or 0)
    if not seen:
        m = _JACOCO_SUMMARY.search(str(sig.get("summary") or ""))
        if m:
            executable, covered = int(m.group(1)), int(m.group(2))
            seen = True
    if not seen:
        return None, "jacoco: no per-file coverage findings"
    if executable <= 0:
        return None, "jacoco: no executable changed lines"
    return round(covered / executable, 6), f"{covered}/{executable} changed executable lines covered"


def _fuzz(sig: Mapping[str, Any]) -> tuple[float | None, str]:
    if sig.get("status") not in ("passed", "failed"):
        return None, f"fuzz {sig.get('status')}: {sig.get('detail') or 'not run'}"
    for f in sig.get("findings") or ():
        if not (isinstance(f, Mapping) and f.get("kind") == "counts"):
            continue
        compared = int(f.get("compared") or 0)
        if compared <= 0:
            return None, "fuzz: no compared cases"
        cats = f.get("by_category") or {}
        total = sum(int(v) for v in cats.values()) if cats else sum(int(v) for v in (f.get("by_op") or {}).values())
        return (1.0 if total > 0 else 0.0), f"{total} categorized behaviour changes in {compared} compared cases"
    summary = str(sig.get("summary") or "")
    if _FUZZ_NONE.search(summary):
        return 0.0, "no behaviour deltas (summary)"
    m = _FUZZ_SOME.search(summary)
    if m and int(m.group(2)) > 0:
        return (1.0 if int(m.group(1)) > 0 else 0.0), f"{m.group(1)} deltas in {m.group(2)} cases (summary)"
    return None, "fuzz: no counts finding"


def _spotbugs(sig: Mapping[str, Any]) -> tuple[float | None, str]:
    if sig.get("status") not in ("passed", "failed"):
        return None, f"spotbugs {sig.get('status')}"
    m = _SPOTBUGS_NEW.search(str(sig.get("summary") or ""))
    if m:
        n = int(m.group(1))
        return (1.0 if n == 0 else 0.0), f"{n} new findings"
    return (1.0 if sig.get("status") == "passed" else 0.0), f"status {sig.get('status')}"


def _pit(sig: Mapping[str, Any]) -> tuple[float | None, str]:
    if sig.get("status") not in ("passed", "failed", "inconclusive"):
        return None, f"pit {sig.get('status')}: {sig.get('detail') or 'not run'}"
    for f in sig.get("findings") or ():
        if not isinstance(f, Mapping) or "on_changed_lines" not in f:
            continue
        on = int(f.get("on_changed_lines") or 0)
        if on <= 0:
            return None, "pit: no mutant on the changed lines"
        score = f.get("score")
        val = float(score) if score is not None else int(f.get("killed") or 0) / on
        return round(val, 6), f"{f.get('killed')}/{on} mutants on changed lines killed"
    return None, "pit: no mutation finding"


_EXTRACTORS: dict[str, Callable[[Mapping[str, Any]], tuple[float | None, str]]] = {
    "jacoco_changed_lines": _jacoco,
    "has_fuzz_delta": _fuzz,
    "spotbugs_clean": _spotbugs,
    "pit_mutation_score": _pit,
}


def extract_t1_features(
    signals: Any,
    *,
    cost_usd: float | None = None,
    task_type: str = "maven",
    applicable: Collection[str] | None = None,
) -> dict[str, FeatureValue]:
    """Advisory features from T1 signals (missing is `None`, never 0); Maven features are n/a elsewhere."""
    sigs = normalize_signals(signals)
    feats: dict[str, FeatureValue] = {}
    for name, spec in ADVISORY_FEATURES.items():
        if name == "neg_cost_usd":
            continue
        is_app = (task_type in _MAVEN_KINDS) if spec.maven_only else True
        if applicable is not None and spec.signal_kind is not None:
            is_app = is_app and spec.signal_kind in applicable
        prov = f"t1:{spec.signal_kind}"
        if not is_app:
            feats[name] = FeatureValue(name, None, False, prov, f"not applicable to {task_type} tasks")
            continue
        sig = sigs.get(spec.signal_kind or "")
        if sig is None:
            feats[name] = FeatureValue(name, None, True, prov, "signal not run")
            continue
        val, detail = _EXTRACTORS[name](sig)
        feats[name] = FeatureValue(name, val, True, prov, detail)
    feats["neg_cost_usd"] = FeatureValue(
        "neg_cost_usd", None if cost_usd is None else -round(float(cost_usd), 6), True, "ledger:executor_cost",
        "" if cost_usd is not None else "executor cost unknown",
    )
    return feats


def extract_registry_fitness_features(entry: RegistryEntry) -> dict[str, FeatureValue]:
    """Advisory features of a registry run (T1 signals merged from the P3 calibration rows, ledger cost)."""
    return extract_t1_features(entry.signals or {}, cost_usd=entry.cost_usd, task_type="maven")


def load_calibration_rows(rows_path: Path, rerun_path: Path | None = None) -> list[dict[str, Any]]:
    """P3 calibration rows with worker re-runs merged per worker (as the calibration table was computed)."""
    from .t1_calibration import merge_reruns

    def read(p: Path | None) -> list[dict[str, Any]]:
        if p is None or not Path(p).is_file():
            return []
        return [json.loads(ln) for ln in Path(p).read_text(encoding="utf-8").splitlines() if ln.strip()]

    return merge_reruns(read(rows_path), read(rerun_path))


# ── Gates from tasks ─────────────────────────────────────────────────────────────────────────


def _status_from(raw: Any) -> str:
    """Gate status from an assessor status (`SignalStatus`, string or bool); unknown → inconclusive."""
    if raw is None:
        return "inconclusive"
    if isinstance(raw, bool):
        return "pass" if raw else "fail"
    s = str(getattr(raw, "value", raw)).strip().lower()
    if s in ("pass", "passed", "ok", "true"):
        return "pass"
    if s in ("fail", "failed", "false"):
        return "fail"
    if s in ("not-applicable", "not_applicable", "n/a", "skipped"):
        return "not-applicable"
    return "inconclusive"


def gate_from_assessor(name: str, result: Any, *, provenance: str | None = None) -> GateResult:
    """A mandatory gate from an assessor result passed in (`AssessmentResult`, status string, bool or None).

    Assessors are never run here. A missing result is `inconclusive` (and inconclusive is not a pass).
    """
    if result is None:
        return GateResult(name, "inconclusive", provenance or f"assessor:{name}", "assessor result not supplied")
    if hasattr(result, "status") and hasattr(result, "verdict"):
        status = _status_from(result.status)
        detail = str(result.verdict)
        if name == "edit_guard" and getattr(result, "edit_guard_valid", True) is False:
            status = "fail"
            detail = "; ".join(getattr(result, "edit_guard_reasons", ()) or (detail,))
        return GateResult(name, status, provenance or f"assessor:{getattr(result, 'assessor', name)}:{getattr(result, 'scope', '')}", detail[:400])
    if isinstance(result, Mapping):
        return GateResult(name, _status_from(result.get("status")), provenance or str(result.get("provenance") or f"assessor:{name}"),
                          str(result.get("detail") or result.get("verdict") or "")[:400])
    return GateResult(name, _status_from(result), provenance or f"assessor:{name}")


def t0_gate(t0: Any, *, task_type: str = "maven") -> tuple[GateResult, int | None]:
    """The T0 (assessment v2) gate from the run's own assessment and its failed-check count.

    `t0` may be a `RunView`, an `assessment.json` mapping, an `AssessmentResult`, a bool, or None. For non-Maven
    task kinds without a T0 assessment the gate is `not-applicable` with the reason.
    """
    if t0 is None:
        if task_type in _MAVEN_KINDS:
            return GateResult(T0_GATE, "inconclusive", "t0:assessment_v2", "T0 assessment missing"), None
        return GateResult(T0_GATE, "not-applicable", "task_kind",
                          f"{task_type} task: no Maven T0 assessment; its trusted task-type gates apply"), None
    if hasattr(t0, "t0_mandatory_passed"):
        passed = t0.t0_mandatory_passed
        flags = tuple(getattr(t0, "forbidden_edit_flags", ()) or ())
        regs = tuple(getattr(t0, "t0_regressions", ()) or ())
        summary = str(getattr(t0, "t0_summary", "") or "")
    elif isinstance(t0, Mapping):
        passed = t0.get("mandatory_passed", t0.get("t0_mandatory_passed", t0.get("t0_passed")))
        flags = tuple(t0.get("forbidden_edit_flags") or ())
        regs = tuple(t0.get("regressions") or t0.get("t0_regressions") or ())
        summary = str(t0.get("summary") or "")
    elif hasattr(t0, "status") and hasattr(t0, "verdict"):
        g = gate_from_assessor(T0_GATE, t0, provenance="t0:assessor")
        return g, (0 if g.status == "pass" else None)
    else:
        passed, flags, regs, summary = t0, (), (), ""
    failures = len(regs) + len(flags)
    if flags:
        return GateResult(T0_GATE, "fail", "t0:assessment_v2", f"forbidden edits: {', '.join(flags)[:300]}"), failures + (0 if passed is False else 1)
    status = "pass" if passed is True else "fail" if passed is False else "inconclusive"
    detail = summary[:300] if summary else ("" if status == "pass" else f"{len(regs)} regressions" if regs else "")
    return GateResult(T0_GATE, status, "t0:assessment_v2", detail), failures + (1 if passed is False and not regs else 0)


def task_gate_names(task_type: str, applicable_features: Collection[str] = ()) -> tuple[str, ...]:
    """Trusted task-type gates beyond T0: OpenJML ESC/feasibility + edit guard (VEK, JML1); public check (frontier)."""
    app = set(applicable_features)
    names: list[str] = []
    if task_type == "frontier_script":
        names.append("public_check")
    if task_type == "vek_openjml" or "openjml_esc" in app:
        names.append("openjml_esc")
        if task_type == "vek_openjml" or "openjml_feasibility" in app:
            names.append("openjml_feasibility")
        names.append("edit_guard")
    return tuple(names)


def build_fitness_report(
    *,
    candidate_label: str,
    run_id: str,
    task: Any | None = None,
    task_id: str | None = None,
    task_type: str | None = None,
    applicable_features: Collection[str] | None = None,
    t0: Any = None,
    assessor_results: Mapping[str, Any] | None = None,
    t1_signals: Any = (),
    cost_usd: float | None = None,
    candidate_tests: Any | None = None,
    valid_probe_readings: Collection[str] | None = None,
    probe_results: Mapping[str, str] | None = None,
    conditioned_tests: Mapping[str, Any] | None = None,
    fitness_version: "FitnessVersion | str" = "fit-v2:unversioned",
    is_incumbent: bool = False,
    is_replicate: bool = False,
    original_run_id: str | None = None,
) -> FitnessReport:
    """One candidate's report: gates from its T0 assessment and the task kind's assessor results (passed in),
    advisory features from its T1 signals, and its candidate-independent test results.

    `task` is a `TaskSpec` (its `task_type` and `public.applicable_features` select the gates); otherwise
    `task_id`/`task_type`/`applicable_features` are used. `candidate_tests` is a `CandidateTestResults` (or a
    mapping with `readings` and `valid_readings`). The bytecode override rule only becomes an advisory
    diagnostic.
    """
    if task is not None:
        kind = str(getattr(task, "task_type", task_type or "maven"))
        tid = str(getattr(task, "task_id", task_id or ""))
        app = tuple(getattr(getattr(task, "public", None), "applicable_features", ()) or ())
    else:
        kind, tid, app = task_type or "maven", task_id or "", tuple(applicable_features or ())
    gates: dict[str, GateResult] = {}
    g0, t0_fail = t0_gate(t0, task_type=kind)
    gates[T0_GATE] = g0
    res = dict(assessor_results or {})
    for name in task_gate_names(kind, app):
        gates[name] = gate_from_assessor(name, res.get(name))
    if "edit_guard" not in gates:
        # A failing edit guard reported by any assessor is never ignored.
        for r in res.values():
            if getattr(r, "edit_guard_valid", True) is False:
                gates["edit_guard"] = gate_from_assessor("edit_guard", r)
                break

    sigs = normalize_signals(t1_signals)
    diag: dict[str, Any] = {}
    oc = sigs.get("override_completeness")
    if oc is not None:
        diag["override_completeness"] = {
            "status": oc.get("status"), "summary": str(oc.get("summary") or "")[:300],
            "note": "advisory diagnostic only: on the P3 corpus it flagged only runs T0 already fails",
        }
    if conditioned_tests:
        diag["candidate_conditioned_tests"] = {**dict(conditioned_tests), "advisory": True}
    features = extract_t1_features(sigs, cost_usd=cost_usd, task_type=kind, applicable=app or None)

    valid = set(valid_probe_readings or ())
    results = dict(probe_results or {})
    if candidate_tests is not None:
        ct = candidate_tests.to_dict() if hasattr(candidate_tests, "to_dict") else dict(candidate_tests)
        valid |= set(ct.get("valid_readings") or ())
        results.update({k: normalize_probe_status(v) for k, v in (ct.get("readings") or {}).items()})
        diag["candidate_independent_tests"] = {
            "passed": sorted(k for k, v in (ct.get("readings") or {}).items() if normalize_probe_status(v) == PROBE_PASS),
            "failed": sorted(k for k, v in (ct.get("readings") or {}).items() if normalize_probe_status(v) == PROBE_FAIL),
            "unknown": sorted(ct.get("unknown") or ()),
        }
    fv_name = fitness_version.version if isinstance(fitness_version, FitnessVersion) else str(fitness_version)
    return FitnessReport(
        candidate_label=candidate_label,
        run_id=run_id,
        task_id=tid,
        task_type=kind,
        fitness_version=fv_name,
        gates=gates,
        features=features,
        valid_probe_readings=frozenset(valid),
        probe_results={k: normalize_probe_status(v) for k, v in results.items()},
        advisory_diagnostics=diag,
        is_incumbent=is_incumbent,
        is_replicate=is_replicate,
        original_run_id=original_run_id,
        t0_failures=t0_fail,
    )


def render_fitness_md(report: FitnessReport, *, descriptions: Mapping[str, str] | None = None) -> str:
    """A neutral, hidden-free view of one report for the selector or reflector (`fitness.md`)."""
    lines = ["# Fitness report", "",
             "Checks and tests computed by the harness. Advisory values are correlates, not correctness guarantees.", "",
             "## Mandatory gates", ""]
    for name, g in sorted(report.gates.items()):
        lines.append(f"- {name}: **{g.status}**" + (f" -- {g.detail[:200]}" if g.detail else ""))
    if report.valid_probe_readings:
        lines += ["", "## Candidate-independent tests (written from the task statement and start state only)", ""]
        for r in sorted(report.valid_probe_readings):
            desc = (descriptions or {}).get(r, r)
            lines.append(f"- {desc}: **{report.probe_status(r)}**")
    advisory_tests = sorted(set(report.probe_results) - set(report.valid_probe_readings))
    if advisory_tests:
        lines += ["", "## Advisory candidate-independent tests (not used for hard probe dominance)", ""]
        for r in advisory_tests:
            desc = (descriptions or {}).get(r, r)
            lines.append(f"- {desc}: **{report.probe_status(r)}**")
    present = [(k, v) for k, v in sorted(report.features.items()) if v.applicable]
    if present:
        lines += ["", "## Advisory signals", ""]
        for k, v in present:
            lines.append(f"- {k}: {'missing' if v.value is None else round(v.value, 4)}" + (f" ({v.detail[:120]})" if v.detail else ""))
    return "\n".join(lines) + "\n"


# ── Probe dominance gate ─────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class DominanceOutcome:
    kept: tuple[str, ...]
    eliminated: tuple[str, ...]
    abstained: bool
    reason: str
    dominance_pairs: tuple[tuple[str, str], ...] = ()  # (dominator, dominated)
    valid_readings: tuple[str, ...] = ()
    incomplete: tuple[str, ...] = ()  # candidates with unknown results on some valid reading
    alternatives: tuple[tuple[str, str], ...] = ()  # pairs passing incomparable reading sets

    def to_dict(self) -> dict[str, Any]:
        return {k: (list(map(list, v)) if k in ("dominance_pairs", "alternatives") else list(v) if isinstance(v, tuple) else v)
                for k, v in asdict(self).items()}


def _dominates(b: FitnessReport, a: FitnessReport, readings: Sequence[str]) -> bool:
    """B dominates A iff B passes a strict superset of A's passes for EVERY completion of unknown results:
    each reading A might pass (pass or unknown) B surely passes, and B passes some reading A surely fails."""
    strict = False
    for r in readings:
        sa, sb = a.probe_status(r), b.probe_status(r)
        if sa != PROBE_FAIL and sb != PROBE_PASS:
            return False
        if sa == PROBE_FAIL and sb == PROBE_PASS:
            strict = True
    return strict


def probe_dominance_filter(
    reports: Sequence[FitnessReport],
    *,
    valid_readings: Collection[str] | None = None,
) -> DominanceOutcome:
    """Remove candidate A only if another candidate B passes a strict superset of the readings both were
    scored on, robustly to A's and B's unknown results (an unknown is never a failure).

    Valid readings are per TASK (validated on the start state); pass them as `valid_readings` or let every
    report carry the same `valid_probe_readings` (inconsistent sets make the gate abstain). Alternative
    readings (incomparable pass sets, e.g. a static and an instance reading) never dominate each other.
    """
    labels = tuple(r.candidate_label for r in reports)
    if len(reports) <= 1:
        return DominanceOutcome(labels, (), True, "fewer than 2 candidates")
    if valid_readings is None:
        sets = {r.valid_probe_readings for r in reports if r.valid_probe_readings}
        if len(sets) > 1:
            return DominanceOutcome(labels, (), True, "abstained: reports carry different task reading sets")
        valid_readings = next(iter(sets), frozenset())
    readings = tuple(sorted(valid_readings))
    if not readings:
        return DominanceOutcome(labels, (), True, "abstained: no valid probe readings for this task")
    incomplete = tuple(r.candidate_label for r in reports if any(r.probe_status(x) == PROBE_UNKNOWN for x in readings))
    pairs: list[tuple[str, str]] = []
    alts: list[tuple[str, str]] = []
    eliminated: set[str] = set()
    for a in reports:
        for b in reports:
            if a is b:
                continue
            if _dominates(b, a, readings):
                pairs.append((b.candidate_label, a.candidate_label))
                eliminated.add(a.candidate_label)
    for i, a in enumerate(reports):
        for b in reports[i + 1:]:
            both = [x for x in readings if a.probe_status(x) != PROBE_UNKNOWN and b.probe_status(x) != PROBE_UNKNOWN]
            pa = {x for x in both if a.probe_status(x) == PROBE_PASS}
            pb = {x for x in both if b.probe_status(x) == PROBE_PASS}
            if pa and pb and not (pa <= pb or pb <= pa):
                alts.append((a.candidate_label, b.candidate_label))
    kept = tuple(lbl for lbl in labels if lbl not in eliminated)
    removed = tuple(lbl for lbl in labels if lbl in eliminated)
    if removed:
        reason = f"strict-superset dominance removed {list(removed)}"
    elif alts:
        reason = "abstained: candidates pass alternative readings (no strict superset)"
    elif incomplete:
        reason = "abstained: no robust strict superset given unknown results"
    else:
        reason = "abstained: no candidate passes a strict superset of another's readings"
    return DominanceOutcome(kept, removed, not removed, reason, tuple(pairs), readings, incomplete, tuple(alts))


def dominance_from_statuses(
    statuses_by_label: Mapping[str, Mapping[str, Any]], valid_readings: Collection[str], *, task_id: str = ""
) -> DominanceOutcome:
    """Probe dominance over raw per-candidate reading statuses (`passed`, `compile_error`, `error`, ...); a reading
    missing from a candidate's statuses is unknown for that candidate."""
    reports = [
        FitnessReport(lbl, lbl, task_id, "maven", "dominance", {T0_GATE: GateResult(T0_GATE, "pass", "assumed")}, {},
                      valid_probe_readings=frozenset(valid_readings), probe_results=dict(st))
        for lbl, st in sorted(statuses_by_label.items())
    ]
    return probe_dominance_filter(reports, valid_readings=valid_readings)


# ── Advisory candidate-conditioned test aggregation ──────────────────────────────────────────


@dataclass(frozen=True)
class ConditionedTestResult:
    source_candidate: str
    test_id: str
    test_body_sha256: str
    results_by_candidate: Mapping[str, bool]  # target_candidate -> passed


@dataclass(frozen=True)
class ConditionedTestSummary:
    scores_by_candidate: Mapping[str, float | None]  # None when no non-self test applies
    source_weights: Mapping[str, float]
    deduplicated_test_count: int
    loso_top_candidate_stable: bool
    loso_top_by_omitted_source: Mapping[str, str | None]
    tests_by_source: Mapping[str, int] = field(default_factory=dict)
    loso_score_range: Mapping[str, float | None] = field(default_factory=dict)
    advisory: bool = True  # consensus is never an oracle

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def aggregate_conditioned_tests(
    candidate_labels: Sequence[str],
    tests: Sequence[ConditionedTestResult],
) -> ConditionedTestSummary:
    """Advisory aggregation of candidate-conditioned (diff-based) tests.

    - deduplicate identical bodies WITHIN a source first, then across sources: a body written by several
      sources is one unique test, and every one of those sources keeps it (no source is ever dropped);
    - never score a candidate on its own tests, including a body it shares with another source;
    - equal weight per source; leave-one-source-out sensitivity (top candidate and score range).
    """
    by_source: dict[str, dict[str, ConditionedTestResult]] = {}
    sources_of_body: dict[str, set[str]] = {}
    for t in tests:
        by_source.setdefault(t.source_candidate, {}).setdefault(t.test_body_sha256, t)
        sources_of_body.setdefault(t.test_body_sha256, set()).add(t.source_candidate)
    sources = sorted(by_source)

    def _score_subset(allowed: set[str]) -> dict[str, float | None]:
        out: dict[str, float | None] = {}
        for cand in candidate_labels:
            rates: list[float] = []
            for src in sorted(allowed):
                if src == cand:
                    continue  # never self-scored
                applicable = [t for sha, t in sorted(by_source[src].items())
                              if cand not in sources_of_body[sha] and cand in t.results_by_candidate]
                if applicable:
                    rates.append(sum(1.0 for t in applicable if t.results_by_candidate[cand]) / len(applicable))
            out[cand] = round(sum(rates) / len(rates), 4) if rates else None
        return out

    def _top(sc: Mapping[str, float | None]) -> str | None:
        valid = sorted(((v, k) for k, v in sc.items() if v is not None), key=lambda p: (-p[0], p[1]))
        return valid[0][1] if valid else None

    all_src = set(sources)
    scores = _score_subset(all_src)
    base_top = _top(scores)
    loso_tops: dict[str, str | None] = {}
    loso_scores: dict[str, list[float]] = {c: [] for c in candidate_labels}
    for omit in sources:
        sub = _score_subset(all_src - {omit})
        loso_tops[omit] = _top(sub)
        for c, v in sub.items():
            if v is not None:
                loso_scores[c].append(v)
    stable = base_top is not None and all(v == base_top for v in loso_tops.values() if v is not None)
    w = round(1.0 / len(sources), 4) if sources else 0.0
    return ConditionedTestSummary(
        scores_by_candidate=scores,
        source_weights={s: w for s in sources},
        deduplicated_test_count=len(sources_of_body),
        loso_top_candidate_stable=stable,
        loso_top_by_omitted_source=loso_tops,
        tests_by_source={s: len(by_source[s]) for s in sources},
        loso_score_range={c: (round(max(v) - min(v), 4) if v else None) for c, v in loso_scores.items()},
    )


# ── Fitness version, ranking and selection ───────────────────────────────────────────────────


@dataclass(frozen=True)
class FitnessVersion:
    """Versioned, block-frozen Fitness v2 state fitted on DEV labels only (P18).

    `admitted_features` maps an admitted advisory feature to its weight (> 0; values are oriented so higher is
    better). Admission needs incremental held-out selection value (`admission_margin`); `min_weight_auc` only
    sets a per-fold weight to 0 when the training AUC does not exceed it.
    """

    version: str
    fitted_splits: tuple[str, ...]
    frozen_for_block: str | None
    admitted_features: Mapping[str, float]
    feature_aucs_dev: Mapping[str, float | None]
    min_weight_auc: float = 0.5
    margin_threshold: float = 0.05  # ε: a ranking decides only when the leader is ahead by more than this
    admission_margin: float = 0.02  # required reduction of group-averaged held-out contested-pool regret
    min_informative_groups: int = 3  # distinct held-out groups whose decision the feature must change
    min_train_rows: int = 10
    candidate_features: tuple[str, ...] = DEFAULT_CANDIDATE_FEATURES
    admission_evidence: Mapping[str, Any] = field(default_factory=dict)
    fitted_on: Mapping[str, Any] = field(default_factory=dict)
    schema: str = FITNESS_SCHEMA

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "version": self.version,
            "fitted_splits": list(self.fitted_splits),
            "frozen_for_block": self.frozen_for_block,
            "admitted_features": dict(self.admitted_features),
            "feature_aucs_dev": dict(self.feature_aucs_dev),
            "min_weight_auc": self.min_weight_auc,
            "margin_threshold": self.margin_threshold,
            "admission_margin": self.admission_margin,
            "min_informative_groups": self.min_informative_groups,
            "min_train_rows": self.min_train_rows,
            "candidate_features": list(self.candidate_features),
            "admission_evidence": json.loads(json.dumps(self.admission_evidence, default=str)),
            "fitted_on": json.loads(json.dumps(self.fitted_on, default=str)),
        }

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "FitnessVersion":
        return cls(
            version=str(d["version"]),
            fitted_splits=tuple(d.get("fitted_splits") or ("DEV",)),
            frozen_for_block=d.get("frozen_for_block"),
            admitted_features={str(k): float(v) for k, v in (d.get("admitted_features") or {}).items()},
            feature_aucs_dev={str(k): (None if v is None else float(v)) for k, v in (d.get("feature_aucs_dev") or {}).items()},
            min_weight_auc=float(d.get("min_weight_auc", d.get("min_auc_admission", 0.5))),
            margin_threshold=float(d.get("margin_threshold", 0.05)),
            admission_margin=float(d.get("admission_margin", 0.02)),
            min_informative_groups=int(d.get("min_informative_groups", d.get("min_informative_pools", 3))),
            min_train_rows=int(d.get("min_train_rows", 10)),
            candidate_features=tuple(d.get("candidate_features") or DEFAULT_CANDIDATE_FEATURES),
            admission_evidence=dict(d.get("admission_evidence") or {}),
            fitted_on=dict(d.get("fitted_on") or {}),
            schema=str(d.get("schema", FITNESS_SCHEMA)),
        )

    def save(self, path: Path) -> Path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(self.to_dict(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return p

    @classmethod
    def load(cls, path: Path) -> "FitnessVersion":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))

    def with_weights(self, weights: Mapping[str, float], *, version: str | None = None) -> "FitnessVersion":
        return FitnessVersion(**{**self.__dict__, "admitted_features": dict(weights), "version": version or self.version})


def score_candidate_conservative(report: FitnessReport, fv: FitnessVersion) -> float | None:
    """Pool-free weighted mean over the PRESENT admitted features (missing is never zero); None if none."""
    num = den = 0.0
    for fname, w in fv.admitted_features.items():
        val = report.feature_value(fname)
        if val is None or w <= 0:
            continue
        num += w * val
        den += w
    if den <= 0.0:
        return None
    return round(num / den, 6)


def rank_candidates(
    reports: Mapping[str, FitnessReport], fv: FitnessVersion
) -> tuple[list[tuple[str, float | None]], tuple[str, ...], list[str]]:
    """Conservative pool ranking: only admitted features present for EVERY candidate are used; each is
    min-max normalized within the pool (equal values → 0.5) and weighted. Returns (ranked, used, notes)."""
    labels = sorted(reports)
    used: list[str] = []
    notes: list[str] = []
    for f, w in sorted(fv.admitted_features.items()):
        if w <= 0:
            continue
        missing = [lbl for lbl in labels if reports[lbl].feature_value(f) is None]
        if missing:
            notes.append(f"{f} missing for {missing}: not used in this pool")
            continue
        used.append(f)
    if not used:
        return [(lbl, None) for lbl in labels], (), notes
    scores = {lbl: 0.0 for lbl in labels}
    for f in used:
        vals = {lbl: float(reports[lbl].feature_value(f)) for lbl in labels}  # type: ignore[arg-type]
        lo, hi = min(vals.values()), max(vals.values())
        for lbl in labels:
            scores[lbl] += fv.admitted_features[f] * (0.5 if hi == lo else (vals[lbl] - lo) / (hi - lo))
    ranked = sorted(((lbl, round(s, 6)) for lbl, s in scores.items()), key=lambda p: (-p[1], p[0]))
    return ranked, tuple(used), notes


@dataclass(frozen=True)
class FitnessSelection:
    """Fitness v2 selection outcome for the runner: gates → probe dominance → conservative rank → selector."""

    eligible: tuple[str, ...]
    excluded: Mapping[str, str]  # label -> reason (mandatory gates or probe dominance)
    dominance_removed: tuple[str, ...]
    ranked: tuple[tuple[str, float | None], ...]
    decided_label: str | None  # fitness is decisive beyond ε (or one candidate remains)
    tie_labels: tuple[str, ...]  # for the Sol selector when within ε or uninformative
    all_ineligible: bool
    fallback_label: str | None  # exact incumbent with the best T0 result when all are ineligible
    notes: tuple[str, ...]
    ranking_features: tuple[str, ...] = ()
    dominance: DominanceOutcome | None = None
    fitness_version: str = ""
    epsilon: float = 0.0

    @property
    def chosen_label(self) -> str | None:
        """The label fitness delivers on its own (decided or fallback); None when the selector must choose."""
        return self.decided_label or self.fallback_label

    @property
    def needs_selector(self) -> bool:
        return self.decided_label is None and not self.all_ineligible and len(self.tie_labels) > 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "eligible": list(self.eligible),
            "excluded": dict(self.excluded),
            "dominance_removed": list(self.dominance_removed),
            "ranked": [[lbl, s] for lbl, s in self.ranked],
            "decided_label": self.decided_label,
            "tie_labels": list(self.tie_labels),
            "all_ineligible": self.all_ineligible,
            "fallback_label": self.fallback_label,
            "notes": list(self.notes),
            "ranking_features": list(self.ranking_features),
            "dominance": self.dominance.to_dict() if self.dominance else None,
            "fitness_version": self.fitness_version,
            "epsilon": self.epsilon,
        }


_T0_ORDER = {"pass": 0, "inconclusive": 1, "not-applicable": 2, "fail": 3}


def best_t0_incumbent(reports: Mapping[str, FitnessReport], incumbent_labels: Collection[str]) -> str | None:
    """The exact incumbent with the best T0 result (status, then fewest failed checks, then label)."""
    inc = sorted(lbl for lbl in reports if lbl in set(incumbent_labels) or reports[lbl].is_incumbent)
    if not inc:
        return None

    def key(lbl: str) -> tuple[int, int, str]:
        r = reports[lbl]
        g = r.gates.get(T0_GATE)
        return (_T0_ORDER.get(g.status, 4) if g else 5, r.t0_failures if r.t0_failures is not None else 10**6, lbl)

    return min(inc, key=key)


@dataclass(frozen=True)
class _GateStage:
    eligible: tuple[str, ...]
    excluded: Mapping[str, str]
    remaining: tuple[str, ...]
    dominance: DominanceOutcome | None
    all_ineligible: bool
    fallback_label: str | None
    notes: tuple[str, ...]


def _gate_stage(
    reports: Mapping[str, FitnessReport], incumbent_labels: Collection[str], valid_readings: Collection[str] | None
) -> _GateStage:
    excluded: dict[str, str] = {}
    eligible: list[str] = []
    for lbl in sorted(reports):
        reasons = reports[lbl].ineligibility_reasons()
        if reasons:
            excluded[lbl] = "mandatory gates: " + "; ".join(reasons)
        else:
            eligible.append(lbl)
    if not eligible:
        fb = best_t0_incumbent(reports, incumbent_labels)
        note = ("no eligible improvement: every candidate failed a mandatory gate; delivering the exact incumbent "
                f"with the best T0 result ({fb})" if fb else
                "no eligible improvement: every candidate failed a mandatory gate and no incumbent is available")
        return _GateStage((), excluded, (), None, True, fb, (note,))
    dom = probe_dominance_filter([reports[lbl] for lbl in eligible], valid_readings=valid_readings)
    dominators: dict[str, list[str]] = {}
    for winner, loser in dom.dominance_pairs:
        dominators.setdefault(loser, []).append(winner)
    for lbl in dom.eliminated:
        excluded[lbl] = f"probe dominance: {sorted(dominators.get(lbl, []))} pass a strict superset of its readings"
    notes = (f"probe dominance: {dom.reason}",)
    return _GateStage(tuple(eligible), excluded, tuple(dom.kept), dom, False, None, notes)


def _rank_stage(
    stage: _GateStage, reports: Mapping[str, FitnessReport], fv: FitnessVersion, eps: float
) -> tuple[tuple[tuple[str, float | None], ...], tuple[str, ...], str | None, tuple[str, ...], tuple[str, ...]]:
    remaining = {lbl: reports[lbl] for lbl in stage.remaining}
    ranked, used, notes = rank_candidates(remaining, fv)
    if len(stage.remaining) == 1:
        return tuple(ranked), used, stage.remaining[0], (), tuple(notes) + ("a single candidate remains after the gates",)
    if not used:
        return (tuple(ranked), used, None, tuple(sorted(stage.remaining)),
                tuple(notes) + ("fitness uninformative: no admitted feature is present for every remaining candidate; the selector decides",))
    top = ranked[0][1] or 0.0
    second = ranked[1][1] if len(ranked) > 1 and ranked[1][1] is not None else None
    if second is not None and top - second > eps:
        return tuple(ranked), used, ranked[0][0], (), tuple(notes) + (f"ranking decisive: lead {round(top - second, 4)} > ε={eps}",)
    ties = tuple(lbl for lbl, s in ranked if s is not None and s >= top - eps)
    return tuple(ranked), used, None, ties, tuple(notes) + (f"ranking within ε={eps}: the selector chooses among {list(ties)}",)


def select_with_fitness(
    reports: Mapping[str, FitnessReport],
    *,
    fitness_version: FitnessVersion,
    incumbent_labels: Collection[str] = (),
    epsilon: float | None = None,
    valid_readings: Collection[str] | None = None,
) -> FitnessSelection:
    """Gates → probe dominance → conservative ranking; returns what fitness decides and what the selector sees.

    - All ineligible: `fallback_label` = the exact incumbent with the best T0 result, note "no eligible
      improvement"; the selector is not run.
    - `decided_label` when one candidate remains or the ranking leader is ahead by more than ε.
    - Otherwise `tie_labels` (within ε of the leader, or every remaining candidate when fitness is
      uninformative) go to the Sol selector unchanged.
    """
    if not reports:
        raise ValueError("select_with_fitness requires at least one FitnessReport")
    eps = fitness_version.margin_threshold if epsilon is None else float(epsilon)
    stage = _gate_stage(reports, incumbent_labels, valid_readings)
    if stage.all_ineligible:
        return FitnessSelection(
            eligible=(), excluded=stage.excluded, dominance_removed=(), ranked=(), decided_label=None, tie_labels=(),
            all_ineligible=True, fallback_label=stage.fallback_label, notes=stage.notes,
            fitness_version=fitness_version.version, epsilon=eps,
        )
    ranked, used, decided, ties, notes = _rank_stage(stage, reports, fitness_version, eps)
    return FitnessSelection(
        eligible=stage.eligible,
        excluded=stage.excluded,
        dominance_removed=stage.dominance.eliminated if stage.dominance else (),
        ranked=ranked,
        decided_label=decided,
        tie_labels=ties,
        all_ineligible=False,
        fallback_label=None,
        notes=stage.notes + notes,
        ranking_features=used,
        dominance=stage.dominance,
        fitness_version=fitness_version.version,
        epsilon=eps,
    )


def selector_inputs(
    selection: FitnessSelection, reports: Mapping[str, FitnessReport], *, descriptions: Mapping[str, str] | None = None
) -> dict[str, Any]:
    """`h2_selection.run_selection` keyword arguments when fitness leaves the choice to the selector:
    `restrict_to` (the tied labels) and a neutral `fitness_md` view per label."""
    labels = list(selection.tie_labels or selection.eligible)
    return {"restrict_to": labels,
            "fitness_md": {lbl: render_fitness_md(reports[lbl], descriptions=descriptions) for lbl in labels if lbl in reports}}


@dataclass(frozen=True)
class FitnessSelectionDecision:
    """Compatibility view of `select_with_fitness` with a selector callback (Phase 2 API)."""

    chosen_label: str
    chosen_run_id: str
    all_ineligible: bool
    reason: str
    after_mandatory_gates: tuple[str, ...]
    after_probe_dominance: tuple[str, ...]
    after_conservative_rank: tuple[str, ...]
    dominance: DominanceOutcome
    used_selector_fallback: bool
    scores: Mapping[str, float | None]


def select_with_fitness_v2(
    reports: Sequence[FitnessReport],
    *,
    fitness_version: FitnessVersion,
    selector_fn: Callable[[Sequence[FitnessReport]], str] | None = None,
) -> FitnessSelectionDecision:
    """`select_with_fitness` + a selector callback over `tie_labels` (deterministic leader without one)."""
    if not reports:
        raise ValueError("select_with_fitness_v2 requires at least one FitnessReport")
    by_label = {r.candidate_label: r for r in reports}
    sel = select_with_fitness(by_label, fitness_version=fitness_version)
    scores = dict(sel.ranked)
    empty = DominanceOutcome((), (), True, "all candidates ineligible")
    if sel.all_ineligible:
        lbl = sel.fallback_label or sorted(by_label)[0]
        return FitnessSelectionDecision(lbl, by_label[lbl].run_id, True, "; ".join(sel.notes), (), (), (), empty, False,
                                        {r.candidate_label: None for r in reports})
    used_sel = False
    if sel.decided_label is not None:
        chosen = sel.decided_label
        reason = f"fitness decided {chosen}"
    elif selector_fn is not None:
        used_sel = True
        picked = selector_fn([by_label[lbl] for lbl in sel.tie_labels])
        chosen = picked if picked in sel.tie_labels else sel.tie_labels[0]
        reason = f"selector chose {chosen} among {len(sel.tie_labels)} candidates"
    else:
        # Explicit None handling: a score of 0.0 is a real score.
        chosen = sorted(sel.tie_labels, key=lambda lbl: (scores.get(lbl) is None, -(scores.get(lbl) or 0.0), lbl))[0]
        reason = f"leader {chosen} among tied candidates (no selector_fn supplied)"
    return FitnessSelectionDecision(
        chosen_label=chosen,
        chosen_run_id=by_label[chosen].run_id,
        all_ineligible=False,
        reason=reason,
        after_mandatory_gates=sel.eligible,
        after_probe_dominance=sel.dominance.kept if sel.dominance else sel.eligible,
        after_conservative_rank=(sel.decided_label,) if sel.decided_label else sel.tie_labels,
        dominance=sel.dominance or empty,
        used_selector_fallback=used_sel,
        scores=scores,
    )


# ── Offline evaluation data: task time, pools, probe results ──────────────────────────────────


def _parse_time(raw: str) -> float | None:
    try:
        return datetime.fromisoformat(str(raw).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def task_time_index(
    task_ids: Iterable[str],
    *,
    manifest_path: Path | None = None,
    task_roots: Sequence[Path] = (),
    manifest_paths: Sequence[Path] = (),
) -> dict[str, dict[str, Any]]:
    """task → {"time": epoch seconds, "iso", "source"}: the task bundle's time (`validation_summary.fix_timestamp`,
    else its commit `timestamp`) under `task_roots`, else the representative time of its group in the given
    manifests; unknown tasks sort last. Callers pass only DEV task ids (fitness rows are DEV, P18)."""
    rep: dict[str, str] = {}
    for mpath in (*((manifest_path,) if manifest_path is not None else ()), *manifest_paths):
        if Path(mpath).is_file():
            for row in json.loads(Path(mpath).read_text(encoding="utf-8")).get("assignments") or ():
                for tid in row.get("task_ids") or ():
                    if row.get("representative_time"):
                        rep.setdefault(str(tid), str(row["representative_time"]))
    out: dict[str, dict[str, Any]] = {}
    for tid in sorted(set(task_ids)):
        iso, src = "", "unknown"
        for root in task_roots:
            meta = Path(root) / tid / "task_meta.json"
            if meta.is_file():
                m = json.loads(meta.read_text(encoding="utf-8"))
                iso = str((m.get("validation_summary") or {}).get("fix_timestamp") or m.get("timestamp") or "")
                src = "bundle_commit_timestamp"
                break
            spec = Path(root) / tid / "task.json"
            if spec.is_file():
                iso = str(json.loads(spec.read_text(encoding="utf-8")).get("task_time") or "")
                src = "task_json_task_time"
                break
        if not iso and rep.get(tid):
            iso, src = rep[tid], "manifest_representative_time"
        t = _parse_time(iso) if iso else None
        out[tid] = {"time": t if t is not None else float("inf"), "iso": iso, "source": src if t is not None else "unknown"}
    return out


def order_groups_by_time(group_tasks: Mapping[str, Collection[str]], times: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """Groups in task-time order (earliest task of the group; ties by earliest task id, never by group hash)."""
    def key(g: str) -> tuple[float, str]:
        tids = sorted(group_tasks[g])
        return (min(float(times.get(t, {}).get("time", float("inf"))) for t in tids), tids[0])

    return sorted(group_tasks, key=key)


def graded_hidden_outcome(e: RegistryEntry) -> float | None:
    """Graded hidden outcome: fail-to-pass fraction minus 0.5 per pass-to-pass regression (clipped), else the
    binary hidden label; None when unlabelled."""
    p2p = int(e.p2p_regressions or 0)
    if e.f2p_fraction is not None:
        return round(max(0.0, min(1.0, float(e.f2p_fraction)) - 0.5 * p2p), 6)
    if e.hidden_passed is None:
        return None
    return 1.0 if (e.hidden_passed and p2p == 0) else 0.0


@dataclass(frozen=True)
class PoolMember:
    label: str
    entry: RegistryEntry
    is_incumbent: bool


@dataclass(frozen=True)
class SelectionPool:
    """A candidate pool from recorded data: a recorded selection decision, or the runs of one task in one study."""

    pool_id: str
    source: str  # "recorded_decision" | "study_task"
    study: str
    task_id: str
    group_id: str
    members: tuple[PoolMember, ...]
    recorded_choice: str | None = None
    dropped_unlabelled: int = 0


def _entry_index(entries: Sequence[RegistryEntry]) -> dict[tuple[str, str], list[RegistryEntry]]:
    idx: dict[tuple[str, str], list[RegistryEntry]] = {}
    for e in entries:
        idx.setdefault((e.primary_study, e.run_id), []).append(e)
    return idx


def _pick(idx: Mapping[tuple[str, str], list[RegistryEntry]], study: str, run_id: str, dir_hint: str = "") -> RegistryEntry | None:
    cands = idx.get((study, run_id)) or []
    if dir_hint:
        hinted = [e for e in cands if getattr(e, "arm_dir", "") == dir_hint
                  or str(e.metadata.get("run_dir", "")).startswith(f"{dir_hint}/")]
        cands = hinted or cands
    return cands[0] if cands else None


def _labelled(e: RegistryEntry | None) -> bool:
    return e is not None and e.t0_passed is not None and graded_hidden_outcome(e) is not None


def _recorded_decisions(study_dir: Path, idx: Mapping[tuple[str, str], list[RegistryEntry]]) -> tuple[list[SelectionPool], set[str]]:
    """Pools of every recorded selection decision of a study (author-study and live-pilot layouts)."""
    study = study_dir.name
    pools: list[SelectionPool] = []
    base_ids: set[str] = set()
    specs: list[tuple[str, str, dict[str, Any], dict[str, str], str]] = []  # (task, key, record, label->run_id, dir hint)
    rep_path = study_dir / "study_report.json"
    live_path = study_dir / "report.json"
    if rep_path.is_file():
        rep = json.loads(rep_path.read_text(encoding="utf-8"))
        for tid, t in (rep.get("tasks") or {}).items():
            base = {f"base{i}": rid for i, rid in enumerate(t.get("base_runs") or (), start=1)}
            base_ids.update(base.values())
            troot = study_dir / "tasks" / tid
            for sel in sorted(troot.glob("*/h2/selection/*/selection.json")):
                arm = sel.parts[-5]
                rec = json.loads(sel.read_text(encoding="utf-8"))
                m = {lbl: base.get(lbl, f"{tid}-{arm}-{lbl}") for lbl in rec.get("pool_labels") or ()}
                specs.append((tid, f"{arm}:{sel.parent.name}", rec, m, ""))
            cross = troot / "cross" / "selection" / "cross" / "selection.json"
            if cross.is_file():
                rec = json.loads(cross.read_text(encoding="utf-8"))
                m = {lbl: base.get(lbl, f"{tid}-{lbl[len('cand_'):]}-c1" if lbl.startswith("cand_") else lbl)
                     for lbl in rec.get("pool_labels") or ()}
                specs.append((tid, "cross", rec, m, ""))
    elif live_path.is_file():
        rep = json.loads(live_path.read_text(encoding="utf-8"))
        for arm in ("h2_adapted", "h2_code_faithful"):
            runs = (rep.get(arm) or {}).get("runs") or ()
            label_map = {str(r.get("label")): str(r.get("run_id")) for r in runs if isinstance(r, Mapping)}
            base_ids.update(rid for lbl, rid in label_map.items() if lbl.startswith("base"))
            for sel in sorted((study_dir / arm / "selection").glob("*/selection.json")):
                rec = json.loads(sel.read_text(encoding="utf-8"))
                tid = str(rec.get("task_id") or "")
                m = {lbl: label_map.get(lbl, f"{tid}-{lbl}") for lbl in rec.get("pool_labels") or ()}
                specs.append((tid, f"{arm}:{sel.parent.name}", rec, m, arm))
    for tid, key, rec, m, hint in specs:
        members: list[PoolMember] = []
        dropped = 0
        for lbl, rid in sorted(m.items()):
            e = _pick(idx, study, rid, hint if not lbl.startswith("base") else "")
            if not _labelled(e):
                dropped += 1
                continue
            assert e is not None
            members.append(PoolMember(lbl, e, lbl.startswith("base")))
        if len(members) < 2:
            continue
        pools.append(SelectionPool(f"{study}/{tid}/{key}", "recorded_decision", study, tid, members[0].entry.group_id,
                                   tuple(members), str(rec.get("chosen_label") or "") or None, dropped))
    return pools, base_ids


def build_selection_pools(
    entries: Sequence[RegistryEntry],
    *,
    pilot_dir: Path | None = None,
    include_study_task: bool = True,
    decision_roots: Sequence[Path] = (),
) -> list[SelectionPool]:
    """Candidate pools over `entries`: every recorded selection decision (reconstructed from the `selection.json`
    pools of the studies under `pilot_dir` and `decision_roots`, when given) plus, per (study, task), the runs of
    that task in that study."""
    entries = list(entries)
    idx = _entry_index(entries)
    pools: list[SelectionPool] = []
    base_ids: set[str] = set()
    studies = sorted({e.primary_study for e in entries})
    roots = list(dict.fromkeys(Path(r) for r in (*((pilot_dir,) if pilot_dir is not None else ()), *decision_roots)))
    for root in roots:
        for st in studies:
            d = root / st
            if d.is_dir() and ((d / "study_report.json").is_file() or (d / "report.json").is_file()):
                got, bases = _recorded_decisions(d, idx)
                pools.extend(got)
                base_ids |= bases
    if include_study_task:
        groups: dict[tuple[str, str], list[RegistryEntry]] = {}
        for e in entries:
            # Stream intervention and re-execution runs (`metadata.run_role`) were never selection candidates.
            if _labelled(e) and str((e.metadata or {}).get("run_role") or "selection") == "selection":
                groups.setdefault((e.primary_study, e.task_id), []).append(e)
        for (st, tid), es in sorted(groups.items()):
            if len(es) < 2:
                continue
            seen: dict[str, int] = {}
            members = []
            for e in sorted(es, key=lambda x: x.canonical_key):
                n = seen.get(e.run_id, 0)
                seen[e.run_id] = n + 1
                lbl = e.run_id if n == 0 else f"{e.run_id}@{n}"
                inc = e.run_id in base_ids or "-cal-" in e.run_id or e.arm == "stock" or e.run_id.endswith(("-base1", "-base2", "-stock2"))
                members.append(PoolMember(lbl, e, inc))
            pools.append(SelectionPool(f"{st}/{tid}/all-runs", "study_task", st, tid, es[0].group_id, tuple(members)))
    return pools


@dataclass(frozen=True)
class TaskProbeData:
    task_id: str
    valid_readings: frozenset[str]
    by_run_id: Mapping[str, Mapping[str, str]]  # run_id -> reading -> pass/fail/unknown
    source: str
    descriptions: Mapping[str, str] = field(default_factory=dict)


def load_recorded_probe_results(paths: Sequence[Path] = ()) -> dict[str, TaskProbeData]:
    """Recorded probe evaluations (`probe_eval.json`) → per-task valid readings and per-run reading results.
    Later files override earlier ones per task."""
    out: dict[str, TaskProbeData] = {}
    for p in paths:
        p = Path(p)
        if not p.is_file():
            continue
        data = json.loads(p.read_text(encoding="utf-8"))
        for tid, td in (data.get("tasks") or {}).items():
            pr = td.get("probes") or {}
            valid = frozenset(pr.get("scoring_readings") or ())
            if not valid or not td.get("candidates"):
                continue
            by_run: dict[str, dict[str, str]] = {}
            for c in td["candidates"]:
                st = {r: normalize_probe_status(s) for r, s in (c.get("statuses") or {}).items()}
                by_run[str(c["run_id"])] = st
            desc = {str(r.get("reading_id")): str(r.get("description") or "") for r in pr.get("readings") or ()}
            out[tid] = TaskProbeData(tid, valid, by_run, str(p), desc)
    return out


# ── Fitting, validation and metrics ───────────────────────────────────────────────────────────


def _roc_auc(pairs: Sequence[tuple[float, int]]) -> float | None:
    """Rank-based ROC AUC (ties averaged); None without both classes."""
    n_pos = sum(1 for _, y in pairs if y == 1)
    n_neg = len(pairs) - n_pos
    if not n_pos or not n_neg:
        return None
    ordered = sorted(pairs, key=lambda p: p[0])
    rank_sum = 0.0
    i = 0
    while i < len(ordered):
        j = i
        while j + 1 < len(ordered) and ordered[j + 1][0] == ordered[i][0]:
            j += 1
        avg = (i + j) / 2.0 + 1.0
        rank_sum += avg * sum(1 for k in range(i, j + 1) if ordered[k][1] == 1)
        i = j + 1
    return round((rank_sum - n_pos * (n_pos + 1) / 2.0) / (n_pos * n_neg), 4)


def _fit_logistic_1d(xs: Sequence[float], ys: Sequence[int], *, l2: float = 1e-3, iters: int = 50) -> tuple[float, float]:
    a = b = 0.0
    for _ in range(iters):
        ga = gb = haa = hab = hbb = 0.0
        for x, y in zip(xs, ys):
            p = 1.0 / (1.0 + math.exp(-(a + b * x)))
            w = p * (1.0 - p)
            ga += p - y
            gb += (p - y) * x
            haa += w
            hab += w * x
            hbb += w * x * x
        ga += l2 * a
        gb += l2 * b
        haa += l2
        hbb += l2
        det = haa * hbb - hab * hab
        if abs(det) < 1e-12:
            break
        da = (hbb * ga - hab * gb) / det
        db = (haa * gb - hab * ga) / det
        a, b = a - da, b - db
        if abs(da) + abs(db) < 1e-9:
            break
    return a, b


@dataclass
class _FitData:
    """Pre-extracted evaluation data: rows, pools, reports, gate stages (weight-independent work done once)."""

    rows_by_group: dict[str, list[RegistryEntry]]
    feats: dict[str, dict[str, FeatureValue]]  # canonical_key -> features
    pools_by_group: dict[str, list[SelectionPool]]
    reports: dict[str, dict[str, FitnessReport]]  # pool_id -> label -> report
    stages: dict[str, _GateStage]
    group_order: list[str]
    task_times: dict[str, dict[str, Any]]
    probes: dict[str, TaskProbeData]


def _prepare(
    entries: Sequence[RegistryEntry],
    pools: Sequence[SelectionPool],
    task_times: Mapping[str, Mapping[str, Any]],
    probes: Mapping[str, TaskProbeData],
    *,
    use_dominance: bool = True,
) -> _FitData:
    rows_by_group: dict[str, list[RegistryEntry]] = {}
    feats: dict[str, dict[str, FeatureValue]] = {}
    for e in entries:
        feats[e.canonical_key] = extract_registry_fitness_features(e)
        if e.t0_passed is True and e.hidden_passed is not None:
            rows_by_group.setdefault(e.group_id, []).append(e)
    pools_by_group: dict[str, list[SelectionPool]] = {}
    reports: dict[str, dict[str, FitnessReport]] = {}
    stages: dict[str, _GateStage] = {}
    for p in pools:
        pools_by_group.setdefault(p.group_id, []).append(p)
        pd = probes.get(p.task_id) if use_dominance else None
        reps: dict[str, FitnessReport] = {}
        for m in p.members:
            e = m.entry
            if e.canonical_key not in feats:
                feats[e.canonical_key] = extract_registry_fitness_features(e)
            pr = dict(pd.by_run_id.get(e.run_id, {})) if pd else {}
            reps[m.label] = FitnessReport(
                candidate_label=m.label, run_id=e.run_id, task_id=e.task_id, task_type="maven", fitness_version="eval",
                gates={T0_GATE: GateResult(T0_GATE, "pass" if e.t0_passed else "fail", "registry:t0")},
                features=feats[e.canonical_key],
                valid_probe_readings=pd.valid_readings if pd else frozenset(),
                probe_results=pr,
                is_incumbent=m.is_incumbent,
            )
        reports[p.pool_id] = reps
        stages[p.pool_id] = _gate_stage(reps, (), None)
    group_tasks: dict[str, set[str]] = {}
    for e in entries:
        group_tasks.setdefault(e.group_id, set()).add(e.task_id)
    return _FitData(rows_by_group, feats, pools_by_group, reports, stages,
                    order_groups_by_time(group_tasks, task_times), dict(task_times), dict(probes))


def _fit_weights(
    data: _FitData, train_groups: Collection[str], features: Sequence[str], *, min_rows: int, min_weight_auc: float,
    cache: dict[tuple[frozenset[str], str], tuple[float | None, int]] | None = None,
) -> tuple[dict[str, float], dict[str, float | None]]:
    """Weight = training AUC − 0.5 (declared orientation) on T0-passed labelled rows where the feature is
    present; 0 when fewer than `min_rows` rows or AUC ≤ `min_weight_auc`."""
    key_groups = frozenset(train_groups)
    weights: dict[str, float] = {}
    aucs: dict[str, float | None] = {}
    for f in features:
        ck = (key_groups, f)
        if cache is not None and ck in cache:
            auc, n = cache[ck]
        else:
            pairs = [(data.feats[e.canonical_key][f].value, 1 if e.hidden_passed else 0)
                     for g in key_groups for e in data.rows_by_group.get(g, ())
                     if data.feats[e.canonical_key][f].value is not None]
            auc, n = _roc_auc(pairs), len(pairs)  # type: ignore[arg-type]
            if cache is not None:
                cache[ck] = (auc, n)
        aucs[f] = auc
        weights[f] = round(auc - 0.5, 4) if (auc is not None and n >= min_rows and auc > min_weight_auc) else 0.0
    return weights, aucs


def _evaluate_pool(data: _FitData, pool: SelectionPool, fv: FitnessVersion) -> dict[str, Any]:
    """Run the real selection stages on one pool and score the outcome against the hidden labels."""
    reps = data.reports[pool.pool_id]
    stage = data.stages[pool.pool_id]
    by_label = {m.label: m for m in pool.members}
    graded = {lbl: graded_hidden_outcome(m.entry) for lbl, m in by_label.items()}
    best = max(v for v in graded.values() if v is not None)
    eps = fv.margin_threshold
    if stage.all_ineligible:
        dist = {stage.fallback_label: 1.0} if stage.fallback_label else {}
        decided, ties, used = stage.fallback_label, (), ()
    else:
        _, used, decided, ties, _ = _rank_stage(stage, reps, fv, eps)
        dist = {decided: 1.0} if decided else {lbl: 1.0 / len(ties) for lbl in ties}
    rec_dist = dist
    if pool.recorded_choice and not decided and pool.recorded_choice in ties:
        rec_dist = {pool.recorded_choice: 1.0}

    def expect(fn: Callable[[PoolMember], float], d: Mapping[str, float]) -> float:
        return sum(p * fn(by_label[lbl]) for lbl, p in d.items())

    chosen_graded = expect(lambda m: float(graded[m.label] or 0.0), dist)
    gate_excluded = [lbl for lbl, why in stage.excluded.items() if why.startswith("mandatory")]
    dom_excluded = [lbl for lbl, why in stage.excluded.items() if why.startswith("probe dominance")]
    sig_kinds = [ADVISORY_FEATURES[f].signal_kind for f in used if ADVISORY_FEATURES[f].signal_kind]
    wall = cost = 0.0
    for m in pool.members:
        sigs = normalize_signals(m.entry.signals)
        for k in sig_kinds:
            s = sigs.get(k or "") or {}
            wall += float(s.get("wall_s") or 0.0)
            cost += float(s.get("cost_usd") or 0.0)
    elig_graded = {graded[lbl] for lbl in stage.eligible}
    return {
        "pool_id": pool.pool_id,
        "source": pool.source,
        "task_id": pool.task_id,
        "group_id": pool.group_id,
        "n_members": len(pool.members),
        "contested": len(elig_graded) > 1,
        "informative": len({v for v in graded.values()}) > 1,
        "best_graded": best,
        "chosen_graded": round(chosen_graded, 6),
        "regret": round(best - chosen_graded, 6),
        "regret_recorded_selector": round(best - expect(lambda m: float(graded[m.label] or 0.0), rec_dist), 6) if pool.recorded_choice else None,
        "regret_recorded_choice": (round(best - float(graded[pool.recorded_choice] or 0.0), 6)
                                   if pool.recorded_choice in graded else None),
        "decided": decided is not None,
        "decided_label": decided,
        "tie_labels": list(ties),
        "all_ineligible": stage.all_ineligible,
        "ranking_features": list(used),
        "false_gate_exclusions_t0": sum(1 for lbl in gate_excluded if by_label[lbl].entry.hidden_passed is True),
        "false_gate_exclusions_dominance": sum(1 for lbl in dom_excluded if by_label[lbl].entry.hidden_passed is True),
        "gate_excluded": len(gate_excluded),
        "dominance_removed": len(dom_excluded),
        "selected_full_pass": round(expect(lambda m: 1.0 if m.entry.full_pass else 0.0, dist), 6),
        "selected_regression": round(expect(lambda m: 1.0 if (m.entry.p2p_regressions or 0) > 0 else 0.0, dist), 6),
        "selected_cost_usd": round(expect(lambda m: float(m.entry.cost_usd or 0.0), dist), 6),
        "eval_wall_s": round(wall, 3),
        "eval_cost_usd": round(cost, 6),
    }


def _aggregate(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    n = len(rows)
    contested = [r for r in rows if r["contested"]]
    rec = [r for r in rows if r.get("regret_recorded_selector") is not None]

    def mean(xs: Sequence[float]) -> float | None:
        return round(sum(xs) / len(xs), 4) if xs else None

    return {
        "pools": n,
        "contested_pools": len(contested),
        "contested_groups": len({r["group_id"] for r in contested}),
        "mean_selection_regret": mean([r["regret"] for r in rows]),
        "mean_selection_regret_contested": mean([r["regret"] for r in contested]),
        "mean_selection_regret_contested_by_group": round(_group_contested_regret(rows)[0], 4) if contested else None,
        "mean_selection_regret_recorded_selector": mean([r["regret_recorded_selector"] for r in rec]),
        "mean_regret_of_recorded_choices": mean([r["regret_recorded_choice"] for r in rows if r.get("regret_recorded_choice") is not None]),
        "false_gate_exclusions": sum(r["false_gate_exclusions_t0"] + r["false_gate_exclusions_dominance"] for r in rows),
        "false_gate_exclusions_by_gate": {
            "t0": sum(r["false_gate_exclusions_t0"] for r in rows),
            "probe_dominance": sum(r["false_gate_exclusions_dominance"] for r in rows),
        },
        "dominance_removed": sum(r["dominance_removed"] for r in rows),
        "decided_pools": sum(1 for r in rows if r["decided"]),
        "all_ineligible_pools": sum(1 for r in rows if r["all_ineligible"]),
        "selected_full_pass_rate": mean([r["selected_full_pass"] for r in rows]),
        "regressions": round(sum(r["selected_regression"] for r in rows), 4),
        "selected_cost_usd": round(sum(r["selected_cost_usd"] for r in rows), 4),
        "eval_wall_s": round(sum(r["eval_wall_s"] for r in rows), 2),
        "eval_cost_usd": round(sum(r["eval_cost_usd"] for r in rows), 6),
    }


def _row_metrics(data: _FitData, train_groups: Collection[str], test_groups: Collection[str], fv: FitnessVersion) -> tuple[float | None, float | None]:
    """Secondary metrics on held-out T0-passed rows: AUC of the pool-free score and Brier of a 1-D logistic
    calibration fitted on the training rows (base rate when no feature is admitted)."""
    tr = [e for g in train_groups for e in data.rows_by_group.get(g, ())]
    te = [e for g in test_groups for e in data.rows_by_group.get(g, ())]
    if not te:
        return None, None

    def s(e: RegistryEntry) -> float | None:
        r = FitnessReport("x", e.run_id, e.task_id, "maven", "eval", {}, data.feats[e.canonical_key])
        return score_candidate_conservative(r, fv)

    tr_s = [(s(e), 1 if e.hidden_passed else 0) for e in tr]
    te_s = [(s(e), 1 if e.hidden_passed else 0) for e in te]
    auc = _roc_auc([(x, y) for x, y in te_s if x is not None])  # type: ignore[misc]
    base = (sum(y for _, y in tr_s) / len(tr_s)) if tr_s else 0.5
    pairs = [(x, y) for x, y in tr_s if x is not None]
    if fv.admitted_features and len(pairs) >= 5:
        a, b = _fit_logistic_1d([x for x, _ in pairs], [y for _, y in pairs])  # type: ignore[misc]
        probs = [(1.0 / (1.0 + math.exp(-(a + b * x))) if x is not None else base) for x, _ in te_s]
    else:
        probs = [base for _ in te_s]
    brier = round(sum((p - y) ** 2 for p, (_, y) in zip(probs, te_s)) / len(te_s), 4)
    return auc, brier


def _heldout_rows(
    data: _FitData, folds: Sequence[tuple[Collection[str], Collection[str]]], features: Sequence[str], template: FitnessVersion,
    cache: dict[tuple[frozenset[str], str], tuple[float | None, int]],
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for train, test in folds:
        w, _ = _fit_weights(data, train, features, min_rows=template.min_train_rows, min_weight_auc=template.min_weight_auc, cache=cache)
        fv = template.with_weights({f: v for f, v in w.items() if v > 0}, version="fold")
        for g in test:
            for p in data.pools_by_group.get(g, ()):
                rows.append(_evaluate_pool(data, p, fv))
    return rows


def _lgo_folds(groups: Sequence[str], data: _FitData) -> list[tuple[list[str], list[str]]]:
    return [([h for h in groups if h != g], [g]) for g in groups if data.pools_by_group.get(g)]


def _forward_folds(groups_in_time: Sequence[str], data: _FitData, min_train_rows: int) -> list[tuple[list[str], list[str]]]:
    """Expanding-window forward folds in task-time order: each group is tested with every earlier group as
    training data, starting once the earlier groups hold `min_train_rows` labelled T0-passed rows."""
    start, n = len(groups_in_time), 0
    for i, g in enumerate(groups_in_time):
        if n >= min_train_rows and i >= 1:
            start = i
            break
        n += len(data.rows_by_group.get(g, ()))
    return [(list(groups_in_time[:i]), [groups_in_time[i]]) for i in range(start, len(groups_in_time))
            if data.pools_by_group.get(groups_in_time[i])]


def _group_contested_regret(rows: Sequence[Mapping[str, Any]]) -> tuple[float, int]:
    """Mean over groups of the mean regret of the group's contested pools (groups are the independent units:
    many pools of one task must not outweigh other tasks)."""
    by_g = _per_group_contested(rows)
    if not by_g:
        return 0.0, 0
    return sum(by_g.values()) / len(by_g), len(by_g)


def _per_group_contested(rows: Sequence[Mapping[str, Any]]) -> dict[str, float]:
    by_g: dict[str, list[float]] = {}
    for r in rows:
        if r["contested"]:
            by_g.setdefault(r["group_id"], []).append(r["regret"])
    return {g: sum(v) / len(v) for g, v in by_g.items()}


def _admit(
    data: _FitData, train_groups: Sequence[str], template: FitnessVersion, *, forward_min_train_rows: int,
    cache: dict[tuple[frozenset[str], str], tuple[float | None, int]],
) -> tuple[list[str], list[dict[str, Any]]]:
    """Greedy forward admission on `train_groups`: a feature is admitted when adding it to the current ranking
    lowers the group-averaged held-out contested-pool regret by ≥ `admission_margin` under leave-group-out,
    does not raise it on the time-ordered forward split, changes held-out decisions in
    ≥ `min_informative_groups` distinct groups, and improves more of those groups than it worsens."""
    order = [g for g in data.group_order if g in set(train_groups)]
    lgo = _lgo_folds(order, data)
    fwd = _forward_folds(order, data, forward_min_train_rows)
    admitted: list[str] = []
    steps: list[dict[str, Any]] = []
    base_lgo = _heldout_rows(data, lgo, admitted, template, cache)
    base_fwd = _heldout_rows(data, fwd, admitted, template, cache)
    while True:
        cur_l, n_l = _group_contested_regret(base_lgo)
        cur_f, _ = _group_contested_regret(base_fwd)
        before = _per_group_contested(base_lgo)
        trials: list[dict[str, Any]] = []
        for f in template.candidate_features:
            if f in admitted:
                continue
            rl = _heldout_rows(data, lgo, admitted + [f], template, cache)
            rf = _heldout_rows(data, fwd, admitted + [f], template, cache)
            new_l, _ = _group_contested_regret(rl)
            new_f, _ = _group_contested_regret(rf)
            after = _per_group_contested(rl)
            changed = sorted({a["group_id"] for a, b in zip(base_lgo, rl)
                              if a["contested"] and (a["decided_label"], a["tie_labels"]) != (b["decided_label"], b["tie_labels"])})
            improved = sum(1 for g in changed if after.get(g, 0.0) < before.get(g, 0.0) - 1e-9)
            worsened = sum(1 for g in changed if after.get(g, 0.0) > before.get(g, 0.0) + 1e-9)
            gain_l, gain_f = round(cur_l - new_l, 6), round(cur_f - new_f, 6)
            ok = (gain_l >= template.admission_margin and gain_f >= 0.0 and len(changed) >= template.min_informative_groups
                  and improved > worsened)
            trials.append({"feature": f, "lgo_gain": gain_l, "forward_gain": gain_f, "groups_changed": len(changed),
                           "groups_improved": improved, "groups_worsened": worsened,
                           "contested_groups": n_l, "passes": ok, "_rows": (rl, rf)})
        step = {"admitted_before": list(admitted), "trials": [{k: v for k, v in t.items() if k != "_rows"} for t in trials]}
        winners = sorted((t for t in trials if t["passes"]), key=lambda t: (-t["lgo_gain"], t["feature"]))
        if not winners:
            steps.append(step)
            break
        w = winners[0]
        admitted.append(w["feature"])
        step["admitted"] = w["feature"]
        steps.append(step)
        base_lgo, base_fwd = w["_rows"]
    return admitted, steps


def _feature_signal_cost(entries: Sequence[RegistryEntry], features: Sequence[str]) -> dict[str, Any]:
    """Per-candidate evaluation cost of each advisory feature's T1 signal (mean wall seconds and dollars)."""
    out: dict[str, Any] = {}
    for f in features:
        kind = ADVISORY_FEATURES[f].signal_kind
        if kind is None:
            out[f] = {"mean_wall_s": 0.0, "mean_cost_usd": 0.0, "runs": len(entries), "note": "ledger value, no extra run"}
            continue
        sigs = [normalize_signals(e.signals).get(kind) for e in entries]
        sigs = [s for s in sigs if s and s.get("status") not in ("skipped",)]
        out[f] = {"mean_wall_s": round(sum(float(s.get("wall_s") or 0.0) for s in sigs) / len(sigs), 2) if sigs else None,
                  "mean_cost_usd": round(sum(float(s.get("cost_usd") or 0.0) for s in sigs) / len(sigs), 6) if sigs else None,
                  "runs": len(sigs)}
    return out


def fit_fitness_v2_on_registry(
    entries: Sequence[RegistryEntry],
    *,
    block_id: str | None = None,
    pools: Sequence[SelectionPool] | None = None,
    task_times: Mapping[str, Mapping[str, Any]] | None = None,
    probe_results: Mapping[str, TaskProbeData] | None = None,
    candidate_features: Sequence[str] = DEFAULT_CANDIDATE_FEATURES,
    margin_threshold: float = 0.05,
    admission_margin: float = 0.02,
    min_informative_groups: int = 3,
    min_train_rows: int = 10,
    min_weight_auc: float = 0.5,
    forward_min_train_rows: int = 30,
    pilot_dir: Path | None = None,
    nested: bool = True,
    task_roots: Sequence[Path] = (),
    manifest_paths: Sequence[Path] = (),
) -> tuple[FitnessVersion, dict[str, Any]]:
    """Fit Fitness v2 on DEV registry runs (P18) and validate the whole procedure on candidate pools.

    - Pools: recorded selection decisions and per-(study, task) run sets (`build_selection_pools`).
    - Admission: greedy incremental selection value (see `_admit`), never univariate AUC.
    - Validation (nested when `nested`): leave-group-out (admission + weights refitted without the held-out
      group) and a forward split in task-time order (each later group evaluated with everything earlier).
    Primary metrics: selection regret vs the best candidate in the pool, false gate exclusions, selected
    full-pass rate, regressions, evaluation cost; AUC and Brier are secondary.
    """
    for e in entries:
        if e.split != SplitKind.DEV.value:
            raise ValueError(f"P18 violation: cannot fit Fitness v2 on {e.split} entry {e.canonical_key}")
    unknown = [f for f in candidate_features if f not in ADVISORY_FEATURES]
    if unknown:
        raise ValueError(f"unknown advisory features {unknown}")
    entries = list(entries)
    pools = list(pools) if pools is not None else build_selection_pools(entries, pilot_dir=pilot_dir)
    times = dict(task_times) if task_times is not None else task_time_index(
        {e.task_id for e in entries}, task_roots=task_roots, manifest_paths=manifest_paths)
    probes = dict(probe_results) if probe_results is not None else {}
    data = _prepare(entries, pools, times, probes)
    template = FitnessVersion(
        version="template", fitted_splits=("DEV",), frozen_for_block=block_id, admitted_features={}, feature_aucs_dev={},
        min_weight_auc=min_weight_auc, margin_threshold=margin_threshold, admission_margin=admission_margin,
        min_informative_groups=min_informative_groups, min_train_rows=min_train_rows, candidate_features=tuple(candidate_features),
    )
    cache: dict[tuple[frozenset[str], str], tuple[float | None, int]] = {}
    all_groups = list(data.group_order)

    admitted, steps = _admit(data, all_groups, template, forward_min_train_rows=forward_min_train_rows, cache=cache)
    w_all, aucs_all = _fit_weights(data, all_groups, list(candidate_features), min_rows=min_train_rows, min_weight_auc=min_weight_auc, cache=cache)
    weights = {f: w_all[f] for f in admitted if w_all[f] > 0}
    n_rows = sum(len(v) for v in data.rows_by_group.values())
    evidence: dict[str, Any] = {}
    for st in steps:
        for t in st["trials"]:
            evidence.setdefault(t["feature"], []).append({"admitted_before": st["admitted_before"], **t})
    fitted_on = {
        "n_entries": len(entries), "n_t0_pass_labelled": n_rows, "n_groups": len(all_groups), "n_pools": len(pools),
        "entries_digest": sha256_json(sorted(e.canonical_key for e in entries))[:16],
        "validation": {"leave_group_out": True, "forward_min_train_rows": forward_min_train_rows, "nested": nested},
    }
    payload = {"weights": weights, "admitted": admitted, "block": block_id, "fitted_on": fitted_on,
               "thresholds": [margin_threshold, admission_margin, min_informative_groups, min_train_rows, min_weight_auc]}
    fv = template.with_weights(weights, version=f"fit-v2:{sha256_json(payload)[:10]}")
    fv = FitnessVersion(**{**fv.__dict__, "feature_aucs_dev": aucs_all, "admission_evidence": evidence, "fitted_on": fitted_on})

    def procedure_rows(folds: Sequence[tuple[Sequence[str], Sequence[str]]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, int], list[tuple[float | None, float | None]]]:
        rows: list[dict[str, Any]] = []
        base_rows: list[dict[str, Any]] = []
        admitted_count: dict[str, int] = {}
        sec: list[tuple[float | None, float | None]] = []
        for train, test in folds:
            adm = _admit(data, train, template, forward_min_train_rows=forward_min_train_rows, cache=cache)[0] if nested else admitted
            for f in adm:
                admitted_count[f] = admitted_count.get(f, 0) + 1
            w, _ = _fit_weights(data, train, adm, min_rows=min_train_rows, min_weight_auc=min_weight_auc, cache=cache)
            fold_fv = template.with_weights({f: v for f, v in w.items() if v > 0}, version="fold")
            for g in test:
                for p in data.pools_by_group.get(g, ()):
                    rows.append({**_evaluate_pool(data, p, fold_fv), "fold_admitted": adm})
                    base_rows.append(_evaluate_pool(data, p, template))
            sec.append(_row_metrics(data, train, test, fold_fv))
        return rows, base_rows, admitted_count, sec

    def summarize(rows: list[dict[str, Any]], base_rows: list[dict[str, Any]], counts: dict[str, int], sec: list[tuple[float | None, float | None]], n_folds: int) -> dict[str, Any]:
        out = _aggregate(rows)
        out["folds"] = n_folds
        out["admitted_in_folds"] = counts
        out["baseline_gates_and_dominance_only"] = _aggregate(base_rows)
        aucs = [a for a, _ in sec if a is not None]
        briers = [b for _, b in sec if b is not None]
        out["secondary"] = {"mean_fold_auc": round(sum(aucs) / len(aucs), 4) if aucs else None,
                            "mean_fold_brier": round(sum(briers) / len(briers), 4) if briers else None}
        out["by_source"] = {src: _aggregate([r for r in rows if r["source"] == src]) for src in sorted({r["source"] for r in rows})}
        return out

    lgo_folds = _lgo_folds(all_groups, data)
    l_rows, l_base, l_cnt, l_sec = procedure_rows(lgo_folds)
    fwd_folds = _forward_folds(all_groups, data, forward_min_train_rows)
    f_rows, f_base, f_cnt, f_sec = procedure_rows(fwd_folds)
    lgo = summarize(l_rows, l_base, l_cnt, l_sec, len(lgo_folds))
    fwd = summarize(f_rows, f_base, f_cnt, f_sec, len(fwd_folds))
    fwd["group_order"] = [{"group_id": g, "tasks": sorted({e.task_id for e in entries if e.group_id == g}),
                           "time": min((data.task_times.get(e.task_id, {}).get("iso", "") for e in entries if e.group_id == g), default="")}
                          for g in all_groups]
    fwd["test_groups"] = [t[0] for _, t in fwd_folds]
    metrics = {
        "schema": FITNESS_SCHEMA,
        "n_entries_dev": len(entries),
        "n_t0_pass_labelled_dev": n_rows,
        "n_groups": len(all_groups),
        "pools": {"total": len(pools), "by_source": {s: sum(1 for p in pools if p.source == s) for s in sorted({p.source for p in pools})},
                  "with_probe_results": sum(1 for p in pools if p.task_id in probes)},
        "feature_presence_t0_passed": {
            f: {"present": sum(1 for g in data.rows_by_group.values() for e in g if data.feats[e.canonical_key][f].value is not None),
                "missing": sum(1 for g in data.rows_by_group.values() for e in g if data.feats[e.canonical_key][f].value is None)}
            for f in candidate_features
        },
        "univariate_auc_dev_secondary": aucs_all,
        "feature_signal_cost": _feature_signal_cost(entries, candidate_features),
        "admission": {"admitted": admitted, "weights": weights, "steps": steps,
                      "rule": "incremental group-averaged held-out selection regret on contested pools (LGO gain >= admission_margin, forward gain >= 0, "
                              ">= min_informative_groups groups with changed decisions; group-averaged regret)"},
        "leave_group_out": lgo,
        "forward_split": fwd,
        "pool_rows": {"leave_group_out": l_rows, "forward_split": f_rows},
        "task_time_sources": {src: sum(1 for t in times.values() if t.get("source") == src) for src in sorted({t.get("source") for t in times.values()})},
    }
    return fv, metrics


# ── Evaluation report (CLI) ───────────────────────────────────────────────────────────────────


def evaluate_fitness_on_pools(
    entries: Sequence[RegistryEntry],
    fitness_version: FitnessVersion,
    *,
    pools: Sequence[SelectionPool] | None = None,
    probe_results: Mapping[str, TaskProbeData] | None = None,
    pilot_dir: Path | None = None,
) -> dict[str, Any]:
    """Apply a frozen fitness version (no refitting) to every candidate pool of `entries` (in-sample view;
    e.g. gates and dominance alone with an empty version)."""
    entries = list(entries)
    pools = list(pools) if pools is not None else build_selection_pools(entries, pilot_dir=pilot_dir)
    probes = dict(probe_results) if probe_results is not None else {}
    data = _prepare(entries, pools, {}, probes)
    rows = [_evaluate_pool(data, p, fitness_version) for p in pools]
    return {"summary": _aggregate(rows),
            "by_source": {s: _aggregate([r for r in rows if r["source"] == s]) for s in sorted({r["source"] for r in rows})},
            "rows": rows}


def build_registry_from_roots(roots: Sequence[Path], manifests: Sequence[Path] = ()) -> Any:
    """The deduplicated run registry over explicit recorded-run roots (`[paths] registry_roots`), with splits from
    `manifests` (the frozen manifest first, then its addenda)."""
    from .registry import build_default_registry

    return build_default_registry(roots=[Path(r) for r in roots], manifest_paths=[Path(m) for m in manifests] or None)


def fitness_evaluation_report(
    out_dir: Path,
    *,
    registry: Any,
    block_id: str = "dev-eval",
    nested: bool = True,
    decision_roots: Sequence[Path] = (),
    task_roots: Sequence[Path] = (),
    manifest_paths: Sequence[Path] = (),
    probe_paths: Sequence[Path] = (),
) -> dict[str, Any]:
    """Fit on the DEV registry runs with T1 signals, validate (nested LGO + forward), evaluate the gates on every
    DEV pool, and write the calibration/selection report to `out_dir`: `fitness_version.json`,
    `fitness_report.json`, `pool_rows.jsonl` and `README.md`. Recorded selection decisions come from the studies
    under `decision_roots` (the registry roots), task times from `task_roots` and `manifest_paths`, and probe
    readings from `probe_paths` (later files win per task)."""
    reg = registry
    dev_all = reg.filter(split="DEV")
    dev_t1 = [e for e in dev_all if e.signals]
    probes = load_recorded_probe_results(probe_paths)
    fv, metrics = fit_fitness_v2_on_registry(
        dev_t1, block_id=block_id, nested=nested, probe_results=probes,
        pools=build_selection_pools(dev_t1, decision_roots=decision_roots),
        task_times=task_time_index({e.task_id for e in dev_t1}, task_roots=task_roots, manifest_paths=manifest_paths))
    empty = FitnessVersion("gates-only", ("DEV",), block_id, {}, {}, margin_threshold=fv.margin_threshold)
    gates_all = evaluate_fitness_on_pools(dev_all, empty, probe_results=probes,
                                          pools=build_selection_pools(dev_all, decision_roots=decision_roots))
    metrics["gates_and_dominance_on_all_dev_pools"] = {"summary": gates_all["summary"], "by_source": gates_all["by_source"],
                                                         "n_entries": len(dev_all)}
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    fv.save(out / "fitness_version.json")
    pool_rows = metrics.pop("pool_rows")
    pool_rows["gates_and_dominance_on_all_dev_pools"] = gates_all["rows"]
    report = {"fitness_version": fv.to_dict(), "metrics": metrics}
    (out / "fitness_report.json").write_text(json.dumps(report, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")
    with (out / "pool_rows.jsonl").open("w", encoding="utf-8") as fh:
        for split, rows in pool_rows.items():
            for r in rows:
                fh.write(json.dumps({"split": split, **r}, sort_keys=True, default=str) + "\n")
    (out / "README.md").write_text(_render_report_md(fv, metrics), encoding="utf-8")
    return {"fitness_version": fv.to_dict(), "metrics": metrics, "pool_rows": pool_rows}


def _render_report_md(fv: FitnessVersion, m: Mapping[str, Any]) -> str:
    def row(name: str, d: Mapping[str, Any]) -> str:
        b = d.get("baseline_gates_and_dominance_only") or {}
        return (f"| {name} | {d['pools']} | {d['contested_pools']} ({d['contested_groups']} groups) | {d['mean_selection_regret']} | "
                f"{d['mean_selection_regret_contested_by_group']} | {b.get('mean_selection_regret_contested_by_group', '–')} | "
                f"{d['false_gate_exclusions']} ({d['false_gate_exclusions_by_gate']['t0']} T0, "
                f"{d['false_gate_exclusions_by_gate']['probe_dominance']} dominance) | "
                f"{d['selected_full_pass_rate']} | {d['regressions']} | {d['eval_wall_s']} s / ${d['eval_cost_usd']} |")

    lines = [
        "# Fitness v2 calibration and selection evaluation",
        "",
        f"Generated by `python -m core.fitness report` (schema `{FITNESS_SCHEMA}`). Fitness version `{fv.version}`, "
        f"frozen for block `{fv.frozen_for_block}`, fitted on {', '.join(fv.fitted_splits)} only (P18).",
        "",
        f"- DEV registry runs with T1 signals: {m['n_entries_dev']}; T0-passed labelled rows: {m['n_t0_pass_labelled_dev']}; groups: {m['n_groups']}.",
        f"- Pools: {m['pools']['total']} ({m['pools']['by_source']}); {m['pools']['with_probe_results']} with recorded probe results.",
        f"- Admitted features: {m['admission']['admitted'] or 'none'}; weights {m['admission']['weights'] or '{}'}.",
        f"- Thresholds: ε={fv.margin_threshold}, admission margin={fv.admission_margin}, min groups with changed decisions={fv.min_informative_groups}, "
        f"min training rows={fv.min_train_rows}, weight AUC floor={fv.min_weight_auc}.",
        f"- Task time sources: {m['task_time_sources']}.",
        "",
        "Selection is evaluated with the real gate, dominance and ranking code; when fitness is not decisive the",
        "selector is modelled as a uniform choice among the tied candidates (recorded selector choices are reported",
        "separately for recorded decisions). Regret is against the best graded hidden outcome in the pool; the",
        "contested regret is averaged per group (groups are the independent units).",
        "",
        "| Split | Pools | Contested | Mean regret | Contested regret (group mean) | Same, gates + dominance only | False gate exclusions | Selected full-pass | Regressions | Eval cost |",
        "|---|---:|---:|---:|---:|---:|---|---:|---:|---|",
        row("Leave-group-out (nested)", m["leave_group_out"]),
        row("Forward, task-time order (nested)", m["forward_split"]),
    ]
    ga = (m.get("gates_and_dominance_on_all_dev_pools") or {}).get("summary")
    if ga:
        lines.append(row(f"All DEV pools ({m['gates_and_dominance_on_all_dev_pools']['n_entries']} runs), gates + dominance", ga))
    lgo = m["leave_group_out"]
    lines += [
        "",
        f"- Recorded decisions: the recorded (live) selector's choices have mean regret "
        f"{lgo.get('mean_regret_of_recorded_choices')}; the gated pipeline with the recorded selector at ties "
        f"{lgo.get('mean_selection_regret_recorded_selector')}.",
        f"- Probe dominance removed {lgo['dominance_removed']} pool members "
        f"({lgo['false_gate_exclusions_by_gate']['probe_dominance']} of them hidden-passing); the T0 gate excluded "
        f"{lgo['false_gate_exclusions_by_gate']['t0']} hidden-passing members (T0 failures whose hidden tests passed).",
        ("- No advisory feature met the admission rule: the ranking is uninformative and the Sol selector decides among "
         "the gated, non-dominated candidates." if not m["admission"]["admitted"] else
         f"- Admitted features rank the gated, non-dominated candidates; folds admitted them as {lgo['admitted_in_folds']}."),
    ]
    lines += [
        "",
        "## Admission trials (all DEV groups with T1 signals)",
        "",
        "| Step | Feature | LGO gain | Forward gain | Groups changed | Admitted |",
        "|---:|---|---:|---:|---:|---|",
    ]
    for i, st in enumerate(m["admission"]["steps"], start=1):
        for t in st["trials"]:
            lines.append(f"| {i} | {t['feature']} | {t['lgo_gain']} | {t['forward_gain']} | {t['groups_changed']} | "
                         f"{'yes' if st.get('admitted') == t['feature'] else 'no'} |")
    lines += ["", "## Univariate AUC among T0-passed DEV runs (secondary, not an admission rule) and signal cost", ""]
    for f, a in sorted(m["univariate_auc_dev_secondary"].items()):
        pres = m["feature_presence_t0_passed"].get(f, {})
        cost = (m.get("feature_signal_cost") or {}).get(f, {})
        lines.append(f"- {f}: AUC {a} (present {pres.get('present')}, missing {pres.get('missing')}); "
                     f"evaluation cost {cost.get('mean_wall_s')} s, ${cost.get('mean_cost_usd')} per candidate")
    return "\n".join(lines) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    """`python -m core.fitness report` (also `evoh fitness report`)."""
    p = argparse.ArgumentParser(prog="python -m core.fitness", description="Fitness v2 calibration and selection report")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("report", help="fit on the DEV registry and write the evaluation report")
    add_report_arguments(r)
    args = p.parse_args(argv)
    return run_report_command(args) if args.cmd == "report" else 0


def add_report_arguments(r: argparse.ArgumentParser) -> None:
    """Flags of the report command; roots, manifests and probe evaluations default to `[paths]` of the configuration."""
    r.add_argument("--out", type=Path, required=True, help="report directory")
    r.add_argument("--block-id", default="dev-eval")
    r.add_argument("--no-nested", action="store_true", help="validate the all-data admission only (faster, optimistic)")
    r.add_argument("--registry-root", action="append", default=None, help="recorded-run root (repeatable; default [paths] registry_roots)")
    r.add_argument("--manifest", action="append", default=None, help="split manifest (repeatable; default [paths] manifests)")
    r.add_argument("--tasks-dir", action="append", default=None, help="task root for task times (repeatable; default [paths] task_roots)")
    r.add_argument("--probe-eval", action="append", default=None,
                   help="recorded probe_eval.json, later files win per task (repeatable; default [paths] probe_evals)")
    r.add_argument("--config", default=None, metavar="FILE", help="configuration file (layered over the defaults)")
    r.add_argument("--isolated-config", action="store_true", help="built-in defaults and --config only")


def run_report_command(args: argparse.Namespace) -> int:
    from .config import activated_config, load_config

    cfg = load_config(Path(args.config) if args.config else None, isolated=True if args.isolated_config else None)
    paths = cfg.section("paths")
    roots = [Path(x) for x in (args.registry_root or paths.get("registry_roots") or ())]
    manifests = [Path(x) for x in (args.manifest or paths.get("manifests") or ())]
    if not roots:
        raise SystemExit("no registry roots: pass --registry-root (repeatable) or set [paths] registry_roots in a config file")
    with activated_config(args.config, isolated=bool(args.isolated_config)):
        res = fitness_evaluation_report(
            args.out, registry=build_registry_from_roots(roots, manifests), block_id=args.block_id, nested=not args.no_nested,
            decision_roots=roots, task_roots=[Path(x) for x in (args.tasks_dir or paths.get("task_roots") or ())],
            manifest_paths=manifests, probe_paths=[Path(x) for x in (args.probe_eval or paths.get("probe_evals") or ())])
    m = res["metrics"]
    print(json.dumps({"version": res["fitness_version"]["version"], "admitted": m["admission"]["admitted"],
                      "leave_group_out": {k: m["leave_group_out"][k] for k in ("pools", "mean_selection_regret", "false_gate_exclusions")},
                      "forward_split": {k: m["forward_split"][k] for k in ("pools", "mean_selection_regret", "false_gate_exclusions")},
                      "out": str(args.out)}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

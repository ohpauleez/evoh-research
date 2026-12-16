"""Development scoreboard over the deduplicated run registry (evoh-b §4).

Re-run at the end of every implementation phase. Two parts, kept apart on purpose:

- **Development metrics (DEV only).** Runs on tasks whose manifest split is DEV. HOLDOUT and VAULT runs
  (and runs on tasks the manifest excludes or does not list) are counted in `excluded_from_dev` and
  contribute nothing else.
- **Source-report reproduction.** `reproduce_t1_calibration` recomputes the numbers of the T1 calibration
  report on that report's own corpus (the calibration rows of the registry roots, which include runs on tasks
  later assigned HOLDOUT or excluded by the screen, labelled before the manifest froze). It is a regression
  check of the registry against a published report, not a development metric.
- **Study counts.** Runs per source tag of the registry (a root's name for its archive studies,
  `<root>/<group>` for progress studies, `p3-calibration` for calibration rows).

Signal polarity (`SIGNAL_POLARITY`): for every T1 signal a `failed` status is the defect flag and
predicts a hidden failure, except the Gson differential fuzzer, whose polarity is reversed: a behaviour
delta only means the code changed, and "no delta" (`passed`) predicts a hidden failure (calibration
README, "Fuzz polarity"). `score = 1.0 / 0.5 / 0.0` for flag / inconclusive / no flag, as in
`t1_calibration._binary`; `skipped` and `error` are worker outcomes, not signals, and are excluded.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
from typing import Any, Iterable, Sequence

from .records import SplitKind
from .registry import RegistryEntry, RunRegistry, build_default_registry

STATUS_SCORE = {"failed": 1.0, "inconclusive": 0.5, "passed": 0.0}
REVERSED_POLARITY = frozenset({"gson_diff_fuzz", "gson_fuzz_delta"})
SIGNAL_POLARITY = {
    "default": "status 'failed' (a flag) predicts a hidden failure",
    "gson_diff_fuzz": "reversed: 'no behaviour delta' (status 'passed') predicts a hidden failure",
}


@dataclass(frozen=True)
class ScoreboardSnapshot:
    phase: str
    registry_summary: dict[str, Any]
    dev_runs: int
    dev_t0_pass_rate: float
    dev_hidden_pass_rate: float
    dev_hidden_fail_among_t0_pass: int
    dev_t1_signal_coverage: dict[str, int]
    dev_signal_aucs_t0_pass: dict[str, float | None]
    excluded_from_dev: dict[str, int]
    calibration_reproduction: dict[str, Any]
    study_counts: dict[str, int]
    signal_polarity: dict[str, str] = field(default_factory=lambda: dict(SIGNAL_POLARITY))
    notes: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def write(self, path: Path) -> Path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(self.to_dict(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return p


def binary_auc(scores: Sequence[float], positives: Sequence[bool]) -> float | None:
    """Mann-Whitney ROC-AUC (ties count half); None without both classes."""
    pos = [s for s, p in zip(scores, positives) if p]
    neg = [s for s, p in zip(scores, positives) if not p]
    if not pos or not neg:
        return None
    wins = sum(1.0 if a > b else 0.5 if a == b else 0.0 for a in pos for b in neg)
    return round(wins / (len(pos) * len(neg)), 4)


def failure_score(signal_kind: str, status: str, *, polarity: bool = True) -> float | None:
    """Score where higher means "more likely a hidden failure"; None for worker outcomes."""
    if status not in STATUS_SCORE:
        return None
    s = STATUS_SCORE[status]
    return 1.0 - s if polarity and signal_kind in REVERSED_POLARITY else s


def signal_aucs(
    rows: Iterable[tuple[dict[str, dict[str, Any]], dict[str, Any]]], *, polarity: bool = True
) -> tuple[dict[str, float | None], dict[str, int]]:
    """AUC per signal kind against `hidden_passed is False`, over `(signals, label)` pairs whose label
    has `t0_passed is True` and a hidden outcome. Returns `(aucs, n per signal)`."""
    pairs: dict[str, list[tuple[float, bool]]] = {}
    for signals, label in rows:
        if label.get("t0_passed") is not True or label.get("hidden_passed") is None:
            continue
        for kind, sig in signals.items():
            sc = failure_score(kind, str(sig.get("status", "")), polarity=polarity)
            if sc is not None:
                pairs.setdefault(kind, []).append((sc, label["hidden_passed"] is False))
    aucs = {k: binary_auc([s for s, _ in v], [p for _, p in v]) for k, v in sorted(pairs.items())}
    return aucs, {k: len(v) for k, v in sorted(pairs.items())}


def reproduce_t1_calibration(registry: RunRegistry) -> dict[str, Any]:
    """Recompute the T1 calibration report on its own corpus (eligible calibration rows, all splits)."""
    raw = registry.calibration_corpus(eligible_only=False)
    corpus = [e for e in raw if e.calibration_eligible]
    labels = [(e.signals, dict(e.calibration_label or {})) for e in corpus]
    t0p = [lab for _, lab in labels if lab.get("t0_passed") is True and lab.get("hidden_passed") is not None]
    aucs_source, n = signal_aucs(labels, polarity=False)
    aucs_failure, _ = signal_aucs(labels, polarity=True)
    return {
        "corpus": "calibration rows of the registry roots (rows.jsonl merged with rows_rerun.jsonl)",
        "raw_rows": len(raw),
        "empty_diff_rows": sum(1 for e in raw if e.empty_diff),
        "eligible_rows": len(corpus),
        "raw_tasks": len({e.task_id for e in raw}),
        "eligible_tasks": len({e.task_id for e in corpus}),
        "t0_passed": len(t0p),
        "hidden_fail_among_t0_passed": sum(1 for lab in t0p if lab["hidden_passed"] is False),
        "aucs_t0_passed_source_polarity": aucs_source,
        "aucs_t0_passed_failure_polarity": aucs_failure,
        "n_t0_passed_per_signal": n,
        "eligible_by_split": {s: sum(1 for e in corpus if e.split == s) for s in sorted({e.split for e in corpus})},
        "note": "historical reproduction of a published report; includes runs labelled before the manifest froze",
    }


def study_tag_counts(entries: Sequence[RegistryEntry]) -> dict[str, int]:
    """Runs per source tag: every `source_studies` value that is not a run's own study name."""
    names = {e.primary_study for e in entries}
    tags = sorted({s for e in entries for s in e.source_studies[1:] if s not in names})
    return {t: sum(1 for e in entries if t in e.source_studies) for t in tags}


def compute_scoreboard(
    registry: RunRegistry | None = None,
    *,
    phase: str = "phase-0",
    notes: tuple[str, ...] = (),
) -> ScoreboardSnapshot:
    """Fixed development metrics on the deduplicated registry: DEV runs only (see module doc). Without a registry,
    the configured one (`[paths].registry_roots` and `[paths].manifests`)."""
    reg = registry if registry is not None else build_default_registry()
    summary = reg.summary()
    entries = reg.entries()
    dev: list[RegistryEntry] = [e for e in entries if e.split == SplitKind.DEV.value]
    excluded: dict[str, int] = {}
    for e in entries:
        if e.split != SplitKind.DEV.value:
            excluded[e.split] = excluded.get(e.split, 0) + 1

    t0_known = [e for e in dev if e.t0_passed is not None]
    hid_known = [e for e in dev if e.hidden_passed is not None]
    coverage: dict[str, int] = {}
    for e in dev:
        for sk in e.signals:
            coverage[sk] = coverage.get(sk, 0) + 1
    dev_cal = [
        (e.signals, dict(e.calibration_label or {}))
        for e in dev
        if e.calibration_eligible
    ]
    dev_aucs, _ = signal_aucs(dev_cal, polarity=True)

    study_counts = study_tag_counts(entries)
    return ScoreboardSnapshot(
        phase=phase,
        registry_summary=summary,
        dev_runs=len(dev),
        dev_t0_pass_rate=round(sum(1 for e in t0_known if e.t0_passed) / max(1, len(t0_known)), 4),
        dev_hidden_pass_rate=round(sum(1 for e in hid_known if e.hidden_passed) / max(1, len(hid_known)), 4),
        dev_hidden_fail_among_t0_pass=sum(1 for e in dev if e.t0_passed is True and e.hidden_passed is False),
        dev_t1_signal_coverage=dict(sorted(coverage.items())),
        dev_signal_aucs_t0_pass=dev_aucs,
        excluded_from_dev=dict(sorted(excluded.items())),
        calibration_reproduction=reproduce_t1_calibration(reg),
        study_counts=study_counts,
        notes=notes,
    )

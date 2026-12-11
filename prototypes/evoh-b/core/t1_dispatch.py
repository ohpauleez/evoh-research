"""Kernel dispatch of P3 T1 signal workers around runs (full-p-plan §5.2).

Workers run after an executor run and never inside its context. Cheap deterministic workers run on
every candidate; purchasable workers (PIT, JBMC, test-writer, reviewer) run when bought, either
explicitly or by a logged keyed-random draw with a recorded propensity (B3's later off-policy work
needs both). Spikes run only once their go/no-go qualified them.

Routing (design §6.2): improver contexts receive T1 as `context/signals/<label>.md` (separate from the
T0 `checks/`), selectors a one-line summary per signal, and daily use only the operator's report and
card. Results are written next to the run (`t1_signals.json`, `t1_signals.md`) so recorded runs can
be re-routed offline.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import time
from typing import Any, Mapping, Sequence

from .records import SignalRecord, SignalStatus
from .t1_base import Dispatch, T1Context, T1Result, T1Worker, WorkerKind
from .kernel_sandbox import KernelSandboxUnavailable


@dataclass(frozen=True)
class DispatchPolicy:
    always: tuple[str, ...] = ()  # run on every candidate (when applicable)
    purchasable: tuple[str, ...] = ()  # run when bought
    purchase_probability: float = 0.0  # keyed-random purchase rate; 0 = only explicit purchases
    seed: str = "t1-dispatch-v1"
    enabled_spikes: tuple[str, ...] = ()  # spikes that passed their go/no-go

    def to_dict(self) -> dict[str, Any]:
        return {"always": list(self.always), "purchasable": list(self.purchasable),
                "purchase_probability": self.purchase_probability, "seed": self.seed, "enabled_spikes": list(self.enabled_spikes)}


@dataclass(frozen=True)
class PurchaseDecision:
    worker: str
    bought: bool
    propensity: float  # probability of buying under the policy (1.0 for explicit purchases)
    reason: str


@dataclass(frozen=True)
class DispatchResult:
    run_id: str
    results: tuple[T1Result, ...]
    purchases: tuple[PurchaseDecision, ...]
    wall_seconds: float
    policy: Mapping[str, Any] = field(default_factory=dict)

    @property
    def cost_usd(self) -> float:
        return round(sum(r.cost_usd for r in self.results), 6)

    def signals(self) -> tuple[SignalRecord, ...]:
        return tuple(s for r in self.results for s in r.signals)

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "results": [r.to_dict() for r in self.results],
            "purchases": [p.__dict__ for p in self.purchases],
            "wall_seconds": self.wall_seconds,
            "cost_usd": self.cost_usd,
            "policy": dict(self.policy),
        }


def purchase_draw(seed: str, run_id: str, worker: str) -> float:
    """Deterministic uniform draw in [0, 1) for one (run, worker): reproducible and auditable."""
    digest = hashlib.sha256(f"{seed}|{run_id}|{worker}".encode()).digest()
    return int.from_bytes(digest[:8], "big") / 2**64


def plan_dispatch(ctx: T1Context, workers: Mapping[str, T1Worker], policy: DispatchPolicy,
                  buy: Sequence[str] = ()) -> tuple[list[T1Worker], list[PurchaseDecision]]:
    selected: list[T1Worker] = []
    decisions: list[PurchaseDecision] = []
    for name in sorted(workers):
        w = workers[name]
        if name in policy.always:
            selected.append(w)
        elif w.dispatch == Dispatch.SPIKE:
            if name in policy.enabled_spikes:
                selected.append(w)
        elif name in policy.purchasable:
            if name in buy:
                decisions.append(PurchaseDecision(name, True, 1.0, "explicit"))
                selected.append(w)
            else:
                p = max(0.0, min(1.0, policy.purchase_probability))
                bought = p > 0 and purchase_draw(policy.seed, ctx.run_id, name) < p
                decisions.append(PurchaseDecision(name, bought, p, "randomized" if p > 0 else "not bought"))
                if bought:
                    selected.append(w)
    return selected, decisions


def _run_worker(w: T1Worker, ctx: T1Context) -> T1Result:
    t0 = time.monotonic()
    try:
        if not w.applicable(ctx):
            return T1Result(w.name, "skipped", detail="not applicable", wall_seconds=round(time.monotonic() - t0, 2))
        return w.run(ctx)
    except KernelSandboxUnavailable:
        raise  # fail closed and visible: no worker runs unsandboxed
    except Exception as exc:  # a worker failure is recorded, never fatal to the dispatch
        return T1Result(w.name, "error", detail=f"{type(exc).__name__}: {str(exc)[:300]}", wall_seconds=round(time.monotonic() - t0, 2))


def dispatch_t1(ctx: T1Context, workers: Mapping[str, T1Worker], policy: DispatchPolicy, *, buy: Sequence[str] = (),
                parallel: int = 2, write: bool = True) -> DispatchResult:
    """Run the selected workers for one candidate; results are ordered by worker name."""
    t0 = time.monotonic()
    selected, decisions = plan_dispatch(ctx, workers, policy, buy)
    # Deterministic workers share builds through the BuildCache; model workers are I/O bound.
    with ThreadPoolExecutor(max_workers=max(1, parallel)) as pool:
        results = list(pool.map(lambda w: _run_worker(w, ctx), selected))
    res = DispatchResult(ctx.run_id, tuple(sorted(results, key=lambda r: r.worker)), tuple(decisions),
                         round(time.monotonic() - t0, 2), policy.to_dict())
    if write:
        ctx.work_dir.mkdir(parents=True, exist_ok=True)
        (ctx.work_dir / "t1_dispatch.json").write_text(json.dumps(res.to_dict(), indent=1, default=str) + "\n", encoding="utf-8")
    return res


# --------------------------------------------------------------------------------------------------
# Routing
# --------------------------------------------------------------------------------------------------


def _finding_line(f: Mapping[str, Any]) -> str:
    keep = [f"{k}={v}" for k, v in f.items() if isinstance(v, (str, int, float, bool)) and k not in ("raw", "log")]
    return "; ".join(keep)[:240]


def render_signals_md(result: DispatchResult, *, label: str, max_findings: int = 8) -> str:
    """Improver-facing T1 evidence for one rollout (`context/signals/<label>.md`)."""
    lines = [f"# Harness signals (T1) for `{label}`", "",
             "Computed by the harness around the run (never shown to the executor). Advisory unless noted.", ""]
    for r in result.results:
        if r.status != "ok":
            lines.append(f"- **{r.worker}**: {r.status} ({r.detail})")
            continue
        for s in r.signals:
            lines.append(f"- **{s.signal_kind}** ({s.producer}): **{s.status.value}** — {s.summary} [{s.signal_id}]")
            for f in s.findings[:max_findings]:
                lines.append(f"  - {_finding_line(f)}")
            if len(s.findings) > max_findings:
                lines.append(f"  - … {len(s.findings) - max_findings} more")
    bought = [p.worker for p in result.purchases if p.bought]
    lines += ["", f"Purchased signals: {', '.join(bought) or 'none'}."]
    return "\n".join(lines) + "\n"


def selector_summary(result: DispatchResult) -> str:
    """One line per signal for the blind selector."""
    return "\n".join(f"{s.signal_kind}: {s.status.value} — {s.summary}" for s in result.signals()) or "(no T1 signals)"


def operator_report(result: DispatchResult) -> str:
    """Daily use: advisory findings for the operator only (report and card; never the model)."""
    noteworthy = [s for s in result.signals() if s.status in (SignalStatus.FAILED, SignalStatus.INCONCLUSIVE)]
    if not noteworthy:
        return "T1 advisory: no findings."
    return "T1 advisory: " + "; ".join(f"{s.signal_kind} {s.status.value} ({s.summary[:80]})" for s in noteworthy[:6])


def write_run_artifacts(run_dir: Path, result: DispatchResult, *, label: str) -> None:
    """Persist T1 results next to the run; `h2_context` routes `t1_signals.md` into improver contexts."""
    run_dir = Path(run_dir)
    (run_dir / "t1_signals.json").write_text(json.dumps(result.to_dict(), indent=1, default=str) + "\n", encoding="utf-8")
    (run_dir / "t1_signals.md").write_text(render_signals_md(result, label=label), encoding="utf-8")


def model_worker_kinds(workers: Mapping[str, T1Worker]) -> dict[str, str]:
    return {n: ("model" if w.kind == WorkerKind.MODEL else "deterministic") for n, w in workers.items()}

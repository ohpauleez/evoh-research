"""Stage 0A/0C tests: layered model config (§12.4) and atomic reservation ledger (§12.3, P4)."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import pytest

from core.config import ConfigError, resolve_config
from core.ledger import (
    BudgetExceededError,
    BudgetLedger,
    ObservableUnits,
    ReservationState,
    ReservationTransitionError,
)
from core.verifiers import verify_p4_budget_safety


def test_config_layering_freezing_and_family_independence() -> None:
    repo_cfg = Path(__file__).resolve().parents[1] / "evoh.toml"
    resolved = resolve_config(repo_path=repo_cfg, experiment_mode=True)
    assert resolved.frozen is True
    assert resolved.role("executor").canonical == "github-copilot/gpt-6-luna#xhigh"
    assert resolved.role("improver_author").family == "anthropic"
    assert resolved.role("selector").family == "openai"
    assert resolved.role("reviewer").family == "moonshot"
    assert resolved.warnings == ()

    with pytest.raises(ConfigError, match="session overrides are rejected"):
        resolve_config(
            repo_path=repo_cfg,
            session_override={"models": {"executor": "github-copilot/gpt-6-luna#medium"}},
            experiment_mode=True,
        )

    with pytest.raises(ConfigError, match="no silent substitution"):
        resolve_config(repo_path=repo_cfg, available_models=["github-copilot/gpt-6-luna#xhigh"])

    bad_reviewer = {"models": {"reviewer": "github-copilot/claude-opus-5.5#xhigh"}}
    with pytest.raises(ConfigError, match="family independence"):
        resolve_config(repo_path=repo_cfg, protocol_override=bad_reviewer, experiment_mode=True)

    daily = resolve_config(repo_path=repo_cfg, session_override=bad_reviewer, experiment_mode=False)
    assert len(daily.warnings) >= 1


def test_ledger_lifecycle_failed_unknown_and_replay() -> None:
    ledger = BudgetLedger(
        ObservableUnits(requests=3, max_output_tokens=1000, wall_seconds=60.0, peak_memory_mb=1024)
    )
    r1 = ledger.reserve(
        ObservableUnits(requests=2, max_output_tokens=600, wall_seconds=30.0, peak_memory_mb=512),
        role="executor",
        purpose="run1",
        task_id="T1",
    )
    assert ledger.available().requests == 1

    with pytest.raises(BudgetExceededError):
        ledger.reserve(
            ObservableUnits(requests=2, max_output_tokens=100, wall_seconds=5.0, peak_memory_mb=256),
            role="executor",
            purpose="overflow",
            task_id="T1",
        )

    ledger.dispatch(r1.reservation_id, model="gpt-6-luna", variant="medium")
    ledger.finish(
        r1.reservation_id,
        outcome=ReservationState.SETTLED,
        actual=ObservableUnits(requests=1, max_output_tokens=200, wall_seconds=5.0, peak_memory_mb=256),
        copilot_cost_usd=0.12,
    )
    assert ledger.available().requests == 2

    # Failed and unknown calls still count toward cap (§12.3)
    r2 = ledger.reserve(
        ObservableUnits(requests=1, max_output_tokens=200, wall_seconds=10.0, peak_memory_mb=128),
        role="selector",
        purpose="fail-call",
        task_id="T1",
    )
    ledger.dispatch(r2.reservation_id)
    ledger.finish(r2.reservation_id, outcome=ReservationState.FAILED)
    assert ledger.committed().requests == 2

    r3 = ledger.reserve(
        ObservableUnits(requests=1, max_output_tokens=200, wall_seconds=10.0, peak_memory_mb=128),
        role="reflector",
        purpose="unused",
        task_id="T1",
    )
    ledger.release(r3.reservation_id)
    assert ledger.available().requests == 1
    with pytest.raises(ReservationTransitionError):
        ledger.dispatch(r3.reservation_id)

    # Replayed calls do not count as live spend (§12.2)
    r_rep = ledger.reserve(
        ObservableUnits(requests=50, max_output_tokens=99_999, wall_seconds=500.0, peak_memory_mb=256),
        role="selector",
        purpose="replay-check",
        task_id="T1",
        replayed=True,
    )
    ledger.dispatch(r_rep.reservation_id)
    ledger.finish(r_rep.reservation_id, outcome=ReservationState.SETTLED, copilot_cost_usd=9.99)
    assert ledger.summary()["observed_copilot_cost_usd"] == 0.12
    assert verify_p4_budget_safety(ledger).passed


def test_ledger_concurrent_dispatch_preserves_p4() -> None:
    cap = ObservableUnits(requests=10, max_output_tokens=10_000, wall_seconds=100.0, peak_memory_mb=4096)
    ledger = BudgetLedger(cap)

    def attempt(idx: int) -> bool:
        try:
            r = ledger.reserve(
                ObservableUnits(requests=1, max_output_tokens=500, wall_seconds=2.0, peak_memory_mb=128),
                role="worker",
                purpose=f"w-{idx}",
                task_id="T-conc",
            )
            ledger.dispatch(r.reservation_id)
            ledger.finish(
                r.reservation_id,
                outcome=ReservationState.SETTLED,
                actual=ObservableUnits(requests=1, max_output_tokens=250, wall_seconds=1.0, peak_memory_mb=128),
            )
            return True
        except BudgetExceededError:
            return False

    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(attempt, range(40)))

    assert sum(results) == 10
    assert ledger.committed().requests == 10
    assert verify_p4_budget_safety(ledger).passed

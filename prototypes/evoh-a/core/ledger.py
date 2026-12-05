"""Atomic budget reservation state machine and per-call accounting ledger (§12.3, P4).

Lifecycle of every reserved unit of work:
  available -> reserved -> dispatched -> settled
                             |---------> failed
                             |---------> unknown
               reserved -> released (returns unused capacity to available)

Invariants (property P4):
- Work starts only against an active reservation covering its maximum allowed path.
- `settled + failed + unknown + active_reserved <= cap` holds atomically across all observable units:
  requests, max_output_tokens, wall_seconds, and peak_memory_mb.
- Failed and unknown calls still consume settled/committed capacity; they never silently disappear.
- Replayed calls (`replayed=True`) are recorded and labelled, and never count as live provider spend.
- Caps are defined in observable units, never in unobservable provider dollars.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from enum import StrEnum
import threading
import time
from typing import Any


class BudgetExceededError(RuntimeError):
    """Raised when an atomic reservation cannot fit inside the remaining budget cap."""


class SpendCapReached(RuntimeError):
    """Raised by a spend guard before starting new paid work once a session cap is reached.

    Recursion code must propagate it (never record it as a dead rollout or a failed stage).
    """


class ReservationTransitionError(ValueError):
    """Raised on an illegal reservation state transition."""


class ReservationState(StrEnum):
    RESERVED = "reserved"
    DISPATCHED = "dispatched"
    SETTLED = "settled"
    FAILED = "failed"
    UNKNOWN = "unknown"
    RELEASED = "released"


@dataclass(frozen=True)
class ObservableUnits:
    """Observable resource quantities enforced by P4."""

    requests: int = 0
    max_output_tokens: int = 0
    wall_seconds: float = 0.0
    peak_memory_mb: int = 0

    def __post_init__(self) -> None:
        if self.requests < 0 or self.max_output_tokens < 0 or self.wall_seconds < 0 or self.peak_memory_mb < 0:
            raise ValueError(f"observable units must be non-negative: {self}")

    def __add__(self, other: "ObservableUnits") -> "ObservableUnits":
        return ObservableUnits(
            requests=self.requests + other.requests,
            max_output_tokens=self.max_output_tokens + other.max_output_tokens,
            wall_seconds=round(self.wall_seconds + other.wall_seconds, 6),
            peak_memory_mb=max(self.peak_memory_mb, other.peak_memory_mb),
        )

    def fits_within(self, cap: "ObservableUnits") -> bool:
        return (
            self.requests <= cap.requests
            and self.max_output_tokens <= cap.max_output_tokens
            and self.wall_seconds <= cap.wall_seconds + 1e-9
            and self.peak_memory_mb <= cap.peak_memory_mb
        )


@dataclass
class Reservation:
    """Mutable reservation handle tracked by `BudgetLedger`."""

    reservation_id: str
    role: str
    purpose: str
    task_id: str
    round_index: int | None
    run_id: str | None
    reserved: ObservableUnits
    state: ReservationState = ReservationState.RESERVED
    actual: ObservableUnits | None = None
    copilot_cost_usd: float | None = None
    model: str | None = None
    variant: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    reasoning_tokens: int | None = None
    latency_s: float | None = None
    retries: int = 0
    replayed: bool = False
    overrun: bool = False
    created_at: float = 0.0
    closed_at: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "reservation_id": self.reservation_id,
            "role": self.role,
            "purpose": self.purpose,
            "task_id": self.task_id,
            "round_index": self.round_index,
            "run_id": self.run_id,
            "state": self.state.value,
            "reserved": asdict(self.reserved),
            "actual": asdict(self.actual) if self.actual is not None else None,
            "copilot_cost_usd": self.copilot_cost_usd,
            "model": self.model,
            "variant": self.variant,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cache_read_tokens": self.cache_read_tokens,
            "cache_write_tokens": self.cache_write_tokens,
            "reasoning_tokens": self.reasoning_tokens,
            "latency_s": self.latency_s,
            "retries": self.retries,
            "replayed": self.replayed,
            "overrun": self.overrun,
            "created_at": self.created_at,
            "closed_at": self.closed_at,
        }


class BudgetLedger:
    """Thread-safe atomic reservation ledger enforcing property P4."""

    def __init__(self, cap: ObservableUnits) -> None:
        self.cap = cap
        self._lock = threading.Lock()
        self._reservations: dict[str, Reservation] = {}
        self._seq = 0

    def _committed_locked(self) -> ObservableUnits:
        """Total settled + failed + unknown + active reserved (excluding released and replayed)."""
        total = ObservableUnits()
        for res in self._reservations.values():
            if res.replayed or res.state == ReservationState.RELEASED:
                continue
            if res.state in (ReservationState.RESERVED, ReservationState.DISPATCHED):
                total = total + res.reserved
            else:
                # SETTLED, FAILED, UNKNOWN: charge actual if recorded, else full reserved upper bound.
                charged = res.actual if res.actual is not None else res.reserved
                total = total + charged
        return total

    def committed(self) -> ObservableUnits:
        with self._lock:
            return self._committed_locked()

    def available(self) -> ObservableUnits:
        with self._lock:
            used = self._committed_locked()
            return ObservableUnits(
                requests=max(0, self.cap.requests - used.requests),
                max_output_tokens=max(0, self.cap.max_output_tokens - used.max_output_tokens),
                wall_seconds=max(0.0, round(self.cap.wall_seconds - used.wall_seconds, 6)),
                peak_memory_mb=self.cap.peak_memory_mb,
            )

    def reserve(
        self,
        units: ObservableUnits,
        *,
        role: str,
        purpose: str,
        task_id: str,
        round_index: int | None = None,
        run_id: str | None = None,
        replayed: bool = False,
    ) -> Reservation:
        """Atomically reserve capacity covering the maximum allowed path."""
        with self._lock:
            if not replayed:
                projected = self._committed_locked() + units
                if not projected.fits_within(self.cap):
                    raise BudgetExceededError(
                        f"reservation {units} exceeds cap {self.cap} (projected {projected})"
                    )
            self._seq += 1
            rid = f"res-{self._seq:06d}"
            reservation = Reservation(
                reservation_id=rid,
                role=role,
                purpose=purpose,
                task_id=task_id,
                round_index=round_index,
                run_id=run_id,
                reserved=units,
                state=ReservationState.RESERVED,
                replayed=replayed,
                created_at=time.time(),
            )
            self._reservations[rid] = reservation
            return reservation

    def dispatch(self, reservation_id: str, *, model: str | None = None, variant: str | None = None) -> Reservation:
        with self._lock:
            res = self._get_locked(reservation_id)
            if res.state != ReservationState.RESERVED:
                raise ReservationTransitionError(
                    f"cannot dispatch reservation {reservation_id} from state {res.state}"
                )
            res.state = ReservationState.DISPATCHED
            res.model = model
            res.variant = variant
            return res

    def release(self, reservation_id: str) -> Reservation:
        """Release an undispatched reservation, returning its capacity to `available`."""
        with self._lock:
            res = self._get_locked(reservation_id)
            if res.state != ReservationState.RESERVED:
                raise ReservationTransitionError(
                    f"cannot release reservation {reservation_id} from state {res.state}"
                )
            res.state = ReservationState.RELEASED
            res.closed_at = time.time()
            return res

    def finish(
        self,
        reservation_id: str,
        *,
        outcome: ReservationState,
        actual: ObservableUnits | None = None,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        copilot_cost_usd: float | None = None,
        latency_s: float | None = None,
        retries: int = 0,
        verified_replayed: bool | None = None,
        cache_read_tokens: int | None = None,
        cache_write_tokens: int | None = None,
        reasoning_tokens: int | None = None,
    ) -> Reservation:
        """Settle a dispatched reservation into `settled`, `failed`, or `unknown`.

        If `verified_replayed` is provided from the gateway's actual `x-evoh-replayed` header/capture,
        it overrides any caller-asserted `replayed=True` flag so live spend can never bypass P4.
        If settled usage overruns the cap, the reservation is STILL closed and actual usage is
        recorded (`overrun=True`) before raising `BudgetExceededError` so it is never stranded
        in `DISPATCHED`.
        """
        if outcome not in (ReservationState.SETTLED, ReservationState.FAILED, ReservationState.UNKNOWN):
            raise ReservationTransitionError(f"invalid terminal outcome {outcome}")
        with self._lock:
            res = self._get_locked(reservation_id)
            if res.state != ReservationState.DISPATCHED:
                raise ReservationTransitionError(
                    f"cannot finish reservation {reservation_id} from state {res.state}"
                )
            if verified_replayed is not None:
                res.replayed = bool(verified_replayed)
            settled_actual = actual if actual is not None else res.reserved
            overrun_err: str | None = None
            if not res.replayed and not settled_actual.fits_within(res.reserved):
                other_committed = self._committed_excluding_locked(reservation_id)
                if not (other_committed + settled_actual).fits_within(self.cap):
                    res.overrun = True
                    overrun_err = (
                        f"actual usage {settled_actual} exceeds cap {self.cap} for {reservation_id}"
                    )
            res.state = outcome
            res.actual = settled_actual
            res.input_tokens = input_tokens
            res.output_tokens = output_tokens
            res.cache_read_tokens = cache_read_tokens
            res.cache_write_tokens = cache_write_tokens
            res.reasoning_tokens = reasoning_tokens
            res.copilot_cost_usd = None if res.replayed else copilot_cost_usd
            res.latency_s = latency_s
            res.retries = retries
            res.closed_at = time.time()
            if overrun_err is not None:
                raise BudgetExceededError(overrun_err)
            return res

    def reserve_task_path(
        self,
        *,
        task_id: str,
        max_rollouts: int,
        max_stages: int,
        max_selectors: int = 4,
        requests_per_rollout: int = 8,
        tokens_per_rollout: int = 16_000,
        wall_per_rollout_s: float = 120.0,
        replayed: bool = False,
    ) -> Reservation:
        """Reserve task-level maximum allowed path capacity before recursion starts (§5.5 step 1, P4)."""
        total_reqs = max_rollouts * requests_per_rollout + max_stages * 4 + max_selectors * 2
        total_toks = max_rollouts * tokens_per_rollout + max_stages * 8_000 + max_selectors * 2_048
        total_wall = max_rollouts * wall_per_rollout_s + max_stages * 120.0 + max_selectors * 30.0
        return self.reserve(
            ObservableUnits(
                requests=max(1, total_reqs),
                max_output_tokens=max(1, total_toks),
                wall_seconds=max(1.0, total_wall),
            ),
            role="task_envelope",
            purpose=f"task_max_path:{task_id}",
            task_id=task_id,
            replayed=replayed,
        )

    def _committed_excluding_locked(self, exclude_id: str) -> ObservableUnits:
        total = ObservableUnits()
        for rid, res in self._reservations.items():
            if rid == exclude_id or res.replayed or res.state == ReservationState.RELEASED:
                continue
            charged = (
                res.reserved
                if res.state in (ReservationState.RESERVED, ReservationState.DISPATCHED)
                else (res.actual if res.actual is not None else res.reserved)
            )
            total = total + charged
        return total

    def _get_locked(self, reservation_id: str) -> Reservation:
        if reservation_id not in self._reservations:
            raise ReservationTransitionError(f"unknown reservation {reservation_id!r}")
        return self._reservations[reservation_id]

    def verify_invariant_p4(self) -> None:
        """Assert P4: cumulative committed + active reserved usage never exceeds cap."""
        with self._lock:
            committed = self._committed_locked()
            if not committed.fits_within(self.cap):
                raise AssertionError(f"P4 violation: committed {committed} exceeds cap {self.cap}")

    def records(self) -> list[dict[str, Any]]:
        with self._lock:
            return [r.to_dict() for r in self._reservations.values()]

    def summary(self) -> dict[str, Any]:
        with self._lock:
            committed = self._committed_locked()
            live_cost = [
                r.copilot_cost_usd
                for r in self._reservations.values()
                if not r.replayed and r.copilot_cost_usd is not None
            ]
            replayed_count = sum(1 for r in self._reservations.values() if r.replayed)
            return {
                "cap": asdict(self.cap),
                "committed": asdict(committed),
                "total_reservations": len(self._reservations),
                "replayed_reservations": replayed_count,
                "observed_copilot_cost_usd": round(sum(live_cost), 6) if live_cost else None,
            }

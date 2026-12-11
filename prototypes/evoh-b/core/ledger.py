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

Durable journal (optional, `BudgetLedger(cap, journal_path=...)`):
- Every reservation state change (reserve, dispatch, shrink, release, finish, recovery) is appended
  to the journal as ONE JSON line `{"v": 1, "op": ..., "at": ..., "records": [<Reservation.to_dict()>, ...]}`
  holding the full post-change state of every reservation the change touched (a reserve that draws
  from a task envelope writes both). The line is flushed and `os.fsync`ed before the call returns;
  when the write fails the in-memory change is rolled back and the error propagates.
- `BudgetLedger.load(journal_path, cap)` replays the journal (last record per reservation id wins;
  a torn or unparsable line is skipped and counted in `load_report`). Reservations a dead process
  left RESERVED or DISPATCHED become UNKNOWN: charged at their reserved upper bound
  (`actual=None`), cost unknown (`copilot_cost_usd=None`), flagged `recovered_from=<old state>`.
  A held task envelope (`role="task_envelope"`, never dispatched work itself) is RELEASED instead
  and flagged the same way. The recovery is journaled, so loading twice gives the same state.
- One writer per journal, across processes: a journaled ledger (`BudgetLedger(cap, journal_path=...)`
  and `BudgetLedger.load`) takes an exclusive, non-blocking `flock` on `<journal>.lock` BEFORE it
  reads or recovers the journal, and holds it for its lifetime (released by `close()`, the context
  manager, garbage collection or process exit). A second opener, in this or another process, gets
  `LedgerLockedError` and the journal is left byte-identical (no recovery transition is written).
  `BudgetLedger.snapshot(journal_path, cap)` is the lock-free, read-only view (no recovery, no journal).
  Ledgers without a journal take no lock.

Sidecar sub-call envelopes (`role="sidecar_envelope"`): one reservation per executor run holding the
run's whole executor-side sub-call budget (C11 program sub-calls, `evoh_rlm_query`, distillation),
reserved and dispatched before the run starts, with a dollar cap (`cap_usd`). It is settled after the
run from the sidecar's sub-call journal: actual requests and output tokens, the known dollars as
`copilot_cost_usd`, and the number of sub-calls whose cost was not reported as `unknown_cost_calls`.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from enum import StrEnum
import errno
import fcntl
import json
import os
from pathlib import Path
import threading
import time
from typing import Any
import weakref

JOURNAL_VERSION = 1
SIDECAR_ENVELOPE_ROLE = "sidecar_envelope"
TASK_ENVELOPE_ROLE = "task_envelope"
# Dollars charged for a dispatched call whose cost was never observed (the provider may have billed it).
UNKNOWN_COST_ALLOWANCE_USD = 0.25


class BudgetExceededError(RuntimeError):
    """Raised when an atomic reservation cannot fit inside the remaining budget cap."""


class SubcallRefusedError(BudgetExceededError):
    """A model call refused BEFORE dispatch because it does not fit its run's sub-call envelope."""


class LedgerLockedError(RuntimeError):
    """Raised when a journaled ledger is opened while another ledger (any process) holds its journal."""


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

    def clip_to(self, other: "ObservableUnits") -> "ObservableUnits":
        """Component-wise minimum (memory is a peak, not a quantity, and is not drawn)."""
        return ObservableUnits(
            requests=min(self.requests, other.requests),
            max_output_tokens=min(self.max_output_tokens, other.max_output_tokens),
            wall_seconds=round(min(self.wall_seconds, other.wall_seconds), 6),
        )

    def minus(self, other: "ObservableUnits") -> "ObservableUnits":
        """Component-wise subtraction floored at zero (peak memory is kept)."""
        return ObservableUnits(
            requests=max(0, self.requests - other.requests),
            max_output_tokens=max(0, self.max_output_tokens - other.max_output_tokens),
            wall_seconds=max(0.0, round(self.wall_seconds - other.wall_seconds, 6)),
            peak_memory_mb=self.peak_memory_mb,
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
    envelope_id: str | None = None  # held task envelope this reservation drew from
    drawn: ObservableUnits | None = None  # capacity moved from that envelope to this reservation
    recovered_from: str | None = None  # state a dead process left it in (journal recovery), else None
    cap_usd: float | None = None  # dollar cap of a sidecar sub-call envelope (None for ordinary calls)
    unknown_cost_calls: int = 0  # settled sub-calls (of an envelope) whose cost was never reported
    # The call's streaming log (an episode's `stdout.jsonl`): if its process dies, the cost the log already
    # reported is a floor for what the call cost (`SpendGuard`).
    progress_log: str | None = None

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
            "envelope_id": self.envelope_id,
            "drawn": asdict(self.drawn) if self.drawn is not None else None,
            "recovered_from": self.recovered_from,
            "cap_usd": self.cap_usd,
            "unknown_cost_calls": self.unknown_cost_calls,
            "progress_log": self.progress_log,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Reservation":
        def units(raw: Any) -> ObservableUnits | None:
            return ObservableUnits(**{k: raw[k] for k in ("requests", "max_output_tokens", "wall_seconds", "peak_memory_mb") if k in raw}) \
                if isinstance(raw, dict) else None

        reserved = units(d.get("reserved")) or ObservableUnits()
        return cls(
            reservation_id=str(d["reservation_id"]),
            role=str(d.get("role") or ""),
            purpose=str(d.get("purpose") or ""),
            task_id=str(d.get("task_id") or ""),
            round_index=d.get("round_index"),
            run_id=d.get("run_id"),
            reserved=reserved,
            state=ReservationState(str(d.get("state") or ReservationState.RESERVED.value)),
            actual=units(d.get("actual")),
            copilot_cost_usd=d.get("copilot_cost_usd"),
            model=d.get("model"),
            variant=d.get("variant"),
            input_tokens=d.get("input_tokens"),
            output_tokens=d.get("output_tokens"),
            cache_read_tokens=d.get("cache_read_tokens"),
            cache_write_tokens=d.get("cache_write_tokens"),
            reasoning_tokens=d.get("reasoning_tokens"),
            latency_s=d.get("latency_s"),
            retries=int(d.get("retries") or 0),
            replayed=bool(d.get("replayed")),
            overrun=bool(d.get("overrun")),
            created_at=float(d.get("created_at") or 0.0),
            closed_at=d.get("closed_at"),
            envelope_id=d.get("envelope_id"),
            drawn=units(d.get("drawn")),
            recovered_from=d.get("recovered_from"),
            cap_usd=d.get("cap_usd"),
            unknown_cost_calls=int(d.get("unknown_cost_calls") or 0),
            progress_log=d.get("progress_log"),
        )


class BudgetLedger:
    """Thread-safe atomic reservation ledger enforcing property P4, optionally journaled to disk.

    A journaled ledger is the journal's only writer: it holds an exclusive `flock` on
    `<journal>.lock` from construction until `close()` (see the module docs).
    """

    def __init__(self, cap: ObservableUnits, *, journal_path: Path | None = None) -> None:
        self.cap = cap
        self._lock = threading.Lock()
        self._reservations: dict[str, Reservation] = {}
        self._seq = 0
        self.journal_path = Path(journal_path) if journal_path is not None else None
        self.load_report: dict[str, Any] = {}
        self._lock_fd: list[int] = []  # the held journal lock (shared with the finalizer)
        self._closed = False
        if self.journal_path is not None:
            self._lock_fd.append(_acquire_journal_lock(self.journal_path))
            self._finalizer = weakref.finalize(self, _release_journal_lock, self._lock_fd)

    # ── journal ownership ───────────────────────────────────────────────────────────────────

    @staticmethod
    def lock_path_for(journal_path: Path) -> Path:
        path = Path(journal_path)
        return path.with_name(path.name + ".lock")

    def close(self) -> None:
        """Release the journal lock; a journaled ledger can no longer change (reads still work).
        Idempotent; a no-op for a ledger without a journal."""
        if self.journal_path is None:
            return
        with self._lock:
            self._closed = True
            self._finalizer()

    @property
    def closed(self) -> bool:
        return self._closed

    def __enter__(self) -> "BudgetLedger":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    @classmethod
    def snapshot(cls, journal_path: Path, cap: ObservableUnits) -> "BudgetLedger":
        """Read-only view of a journal (no lock, no recovery, nothing written): an unjournaled ledger
        holding the last record of every reservation. Safe while another ledger owns the journal."""
        view = cls(cap)
        lines, skipped = view._replay_locked(Path(journal_path))
        view.load_report = {"journal_path": str(journal_path), "lines": lines, "skipped_lines": skipped,
                            "reservations": len(view._reservations), "recovered": [], "snapshot": True}
        return view

    def _replay_locked(self, path: Path) -> tuple[int, int]:
        lines = skipped = 0
        if path.is_file():
            for raw in path.read_bytes().split(b"\n"):
                if not raw.strip():
                    continue
                try:
                    row = json.loads(raw.decode("utf-8"))
                    recs = [Reservation.from_dict(r) for r in row["records"]]
                except (ValueError, KeyError, TypeError):
                    skipped += 1
                    continue
                lines += 1
                for rec in recs:
                    self._reservations[rec.reservation_id] = rec
        for rid in self._reservations:
            try:
                self._seq = max(self._seq, int(rid.rsplit("-", 1)[-1]))
            except ValueError:
                continue
        return lines, skipped

    # ── journal ─────────────────────────────────────────────────────────────────────────────

    def _journal_locked(self, op: str, records: list[Reservation]) -> None:
        """Append one fsynced line with the post-change state of `records` (no-op without a journal)."""
        if self.journal_path is None:
            return
        if self._closed or not self._lock_fd:
            raise LedgerLockedError(f"ledger journal {self.journal_path} is closed; it no longer holds the writer lock")
        line = json.dumps({"v": JOURNAL_VERSION, "op": op, "at": time.time(), "records": [r.to_dict() for r in records]},
                          sort_keys=True, default=str) + "\n"
        path = self.journal_path
        created = not path.exists()
        if created:
            path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            # A torn tail (crash mid-write) must not swallow this line: start on a fresh line.
            size = os.fstat(fd).st_size
            prefix = b"\n" if size > 0 and os.pread(fd, 1, size - 1) != b"\n" else b""
            data = memoryview(prefix + line.encode("utf-8"))
            while data:
                data = data[os.write(fd, data):]
            os.fsync(fd)
        finally:
            os.close(fd)
        if created:
            _fsync_dir(path.parent)

    def _mutate_locked(self, op: str, targets: list[Reservation], change: Any) -> None:
        """Apply `change()` to `targets`, journal the result, and roll back if the journal write fails."""
        before = [dict(t.__dict__) for t in targets]
        try:
            change()
            self._journal_locked(op, targets)
        except BaseException:
            for t, saved in zip(targets, before):
                t.__dict__.clear()
                t.__dict__.update(saved)
            raise

    @classmethod
    def load(cls, journal_path: Path, cap: ObservableUnits) -> "BudgetLedger":
        """Rebuild a ledger from its journal (fresh, journaled ledger when the file does not exist yet).

        The journal lock is taken first (`LedgerLockedError` while another ledger holds it, with the
        journal untouched). Open reservations of the dead writer become UNKNOWN (charged at their
        reserved upper bound) or, for held task envelopes, RELEASED; both are flagged
        `recovered_from` and journaled.
        """
        ledger = cls(cap, journal_path=journal_path)  # raises LedgerLockedError before any read
        path = Path(journal_path)
        try:
            lines, skipped = ledger._replay_locked(path)
            recovered: list[str] = []
            with ledger._lock:
                now = time.time()
                opened = [r for r in ledger._reservations.values()
                          if r.state in (ReservationState.RESERVED, ReservationState.DISPATCHED)]
                for res in opened:
                    def change(res: Reservation = res) -> None:
                        res.recovered_from = res.state.value
                        res.state = (ReservationState.RELEASED if res.role == TASK_ENVELOPE_ROLE and res.state == ReservationState.RESERVED
                                     else ReservationState.UNKNOWN)
                        res.actual = None  # charged at the reserved upper bound
                        res.copilot_cost_usd = None
                        res.closed_at = now
                    ledger._mutate_locked("recover", [res], change)
                    recovered.append(res.reservation_id)
        except BaseException:
            ledger.close()
            raise
        ledger.load_report = {"journal_path": str(path), "lines": lines, "skipped_lines": skipped,
                              "reservations": len(ledger._reservations), "recovered": recovered}
        return ledger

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
        cap_usd: float | None = None,
        progress_log: str | None = None,
    ) -> Reservation:
        """Atomically reserve capacity covering the maximum allowed path.

        When a task envelope (`reserve_task_path`) is held for `task_id`, the new reservation draws
        from it first: capacity moves from the envelope to the child, so the task's work is never
        counted twice, and only the excess beyond the envelope must fit the remaining cap (Tier A7).
        `cap_usd` is the dollar cap of a sidecar sub-call envelope (`role="sidecar_envelope"`).
        """
        if cap_usd is not None and (not isinstance(cap_usd, (int, float)) or isinstance(cap_usd, bool) or cap_usd < 0):
            raise ValueError(f"cap_usd must be a non-negative number, got {cap_usd!r}")
        with self._lock:
            env = None if role == TASK_ENVELOPE_ROLE or replayed else self._active_envelope_locked(task_id)
            draw = units.clip_to(env.reserved) if env is not None else ObservableUnits()
            if not replayed:
                projected = self._committed_locked() + units.minus(draw)
                if not projected.fits_within(self.cap):
                    raise BudgetExceededError(
                        f"reservation {units} exceeds cap {self.cap} (projected {projected})"
                    )
            env_before = env.reserved if env is not None else None
            if env is not None:
                env.reserved = env.reserved.minus(draw)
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
                envelope_id=env.reservation_id if env is not None else None,
                drawn=draw if env is not None else None,
                cap_usd=float(cap_usd) if cap_usd is not None else None,
                progress_log=str(progress_log) if progress_log else None,
            )
            try:
                self._journal_locked("reserve", [*([env] if env is not None else []), reservation])
            except BaseException:
                if env is not None and env_before is not None:
                    env.reserved = env_before
                self._seq -= 1
                raise
            self._reservations[rid] = reservation
            return reservation

    def _active_envelope_locked(self, task_id: str) -> Reservation | None:
        for res in reversed(list(self._reservations.values())):
            if res.role == TASK_ENVELOPE_ROLE and res.task_id == task_id and res.state == ReservationState.RESERVED:
                return res
        return None

    def dispatch(self, reservation_id: str, *, model: str | None = None, variant: str | None = None) -> Reservation:
        with self._lock:
            res = self._get_locked(reservation_id)
            if res.state != ReservationState.RESERVED:
                raise ReservationTransitionError(
                    f"cannot dispatch reservation {reservation_id} from state {res.state}"
                )

            def change() -> None:
                res.state = ReservationState.DISPATCHED
                res.model = model
                res.variant = variant

            self._mutate_locked("dispatch", [res], change)
            return res

    def shrink_reservation(self, reservation_id: str, delta: ObservableUnits) -> Reservation:
        """Tier A7: reduce a held task-envelope reservation as child work settles so capacity is not double-counted."""
        with self._lock:
            res = self._get_locked(reservation_id)
            if res.state != ReservationState.RESERVED:
                return res

            def change() -> None:
                res.reserved = ObservableUnits(
                    requests=max(0, res.reserved.requests - max(0, delta.requests)),
                    max_output_tokens=max(0, res.reserved.max_output_tokens - max(0, delta.max_output_tokens)),
                    wall_seconds=max(0.0, res.reserved.wall_seconds - max(0.0, delta.wall_seconds)),
                )

            self._mutate_locked("shrink", [res], change)
            return res

    def release(self, reservation_id: str) -> Reservation:
        """Release an undispatched reservation, returning its capacity to `available`."""
        with self._lock:
            res = self._get_locked(reservation_id)
            if res.state != ReservationState.RESERVED:
                raise ReservationTransitionError(
                    f"cannot release reservation {reservation_id} from state {res.state}"
                )

            def change() -> None:
                res.state = ReservationState.RELEASED
                res.closed_at = time.time()

            self._mutate_locked("release", [res], change)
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
        unknown_cost_calls: int = 0,
    ) -> Reservation:
        """Settle a dispatched reservation into `settled`, `failed`, or `unknown`.

        If `verified_replayed` is provided from the gateway's actual `x-evoh-replayed` header/capture,
        it overrides any caller-asserted `replayed=True` flag so live spend can never bypass P4.
        If settled usage overruns the cap, the reservation is STILL closed and actual usage is
        recorded (`overrun=True`) before raising `BudgetExceededError` so it is never stranded
        in `DISPATCHED`. `unknown_cost_calls` (sidecar envelopes) counts the settled sub-calls whose
        cost was not reported; `copilot_cost_usd` then holds the known dollars only.
        """
        if outcome not in (ReservationState.SETTLED, ReservationState.FAILED, ReservationState.UNKNOWN):
            raise ReservationTransitionError(f"invalid terminal outcome {outcome}")
        if unknown_cost_calls < 0:
            raise ValueError("unknown_cost_calls must be >= 0")
        with self._lock:
            res = self._get_locked(reservation_id)
            if res.state != ReservationState.DISPATCHED:
                raise ReservationTransitionError(
                    f"cannot finish reservation {reservation_id} from state {res.state}"
                )
            overrun_err: list[str] = []

            def change() -> None:
                if verified_replayed is not None:
                    res.replayed = bool(verified_replayed)
                settled_actual = actual if actual is not None else res.reserved
                if not res.replayed and not settled_actual.fits_within(res.reserved):
                    other_committed = self._committed_excluding_locked(reservation_id)
                    if not (other_committed + settled_actual).fits_within(self.cap):
                        res.overrun = True
                        overrun_err.append(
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
                res.unknown_cost_calls = 0 if res.replayed else int(unknown_cost_calls)
                res.latency_s = latency_s
                res.retries = retries
                res.closed_at = time.time()

            self._mutate_locked("finish", [res], change)
            if overrun_err:
                raise BudgetExceededError(overrun_err[0])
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
            role=TASK_ENVELOPE_ROLE,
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
        """Every reservation, including the history rebuilt from the journal by `load`."""
        with self._lock:
            return [r.to_dict() for r in self._reservations.values()]

    def summary(self) -> dict[str, Any]:
        with self._lock:
            committed = self._committed_locked()
            live = [r for r in self._reservations.values() if not r.replayed]
            live_cost = [r.copilot_cost_usd for r in live if r.copilot_cost_usd is not None]
            replayed_count = sum(1 for r in self._reservations.values() if r.replayed)
            # Closed live work whose dollar cost was never observed (failed, unknown, recovered): unknown, never $0.
            unknown_cost = [r.reservation_id for r in live
                            if r.role != TASK_ENVELOPE_ROLE and r.copilot_cost_usd is None
                            and r.state in (ReservationState.SETTLED, ReservationState.FAILED, ReservationState.UNKNOWN)]
            unknown_subcalls = sum(r.unknown_cost_calls for r in live)
            return {
                "cap": asdict(self.cap),
                "committed": asdict(committed),
                "total_reservations": len(self._reservations),
                "replayed_reservations": replayed_count,
                "observed_copilot_cost_usd": round(sum(live_cost), 6) if live_cost else None,
                "unknown_reservations": sum(1 for r in self._reservations.values() if r.state == ReservationState.UNKNOWN),
                "recovered_reservations": sum(1 for r in self._reservations.values() if r.recovered_from is not None),
                "unknown_cost_reservations": len(unknown_cost),
                "unknown_cost_subcalls": unknown_subcalls,
                "journal_path": str(self.journal_path) if self.journal_path is not None else None,
            }


class ReportedUsageLedger(BudgetLedger):
    """An unjournaled ledger that settles each call with the usage its provider reported.

    `GatewaySubCallBridge` settles a custom-handler sub-call with an estimate from the (truncated)
    answer text. A handler that calls `report_usage(...)` during the call (on the bridge's thread,
    between the bridge's `dispatch` and `finish`) makes the settlement use the provider's reported
    output tokens (output + reasoning, at most the reserved limit), input tokens and cost instead.
    """

    def __init__(self, cap: ObservableUnits) -> None:
        super().__init__(cap)
        self._tls = threading.local()
        self._reported: dict[str, dict[str, Any]] = {}
        self._rlock = threading.Lock()

    def dispatch(self, reservation_id: str, *, model: str | None = None, variant: str | None = None) -> Reservation:
        res = super().dispatch(reservation_id, model=model, variant=variant)
        self._tls.current = reservation_id
        return res

    def report_usage(self, *, output_tokens: Any = None, reasoning_tokens: Any = None, input_tokens: Any = None,
                     cost_usd: Any = None) -> str | None:
        """Record the reply's usage for the call dispatched on this thread; returns its reservation id."""
        rid = getattr(self._tls, "current", None)
        if rid is None:
            return None

        def num(v: Any) -> int | None:
            return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 else None

        cost = float(cost_usd) if isinstance(cost_usd, (int, float)) and not isinstance(cost_usd, bool) and cost_usd >= 0 else None
        with self._rlock:
            self._reported[rid] = {"output": num(output_tokens), "reasoning": num(reasoning_tokens),
                                   "input": num(input_tokens), "cost": cost}
        return rid

    def finish(self, reservation_id: str, *, outcome: ReservationState, actual: ObservableUnits | None = None,
               **kw: Any) -> Reservation:
        with self._rlock:
            rep = self._reported.pop(reservation_id, None)
        if getattr(self._tls, "current", None) == reservation_id:
            self._tls.current = None
        if rep is not None:
            if rep["output"] is not None:
                held = self._reservations.get(reservation_id)
                used = rep["output"] + (rep["reasoning"] or 0)
                if held is not None:
                    used = min(held.reserved.max_output_tokens, used)
                base = actual or ObservableUnits(requests=1)
                actual = ObservableUnits(requests=base.requests, max_output_tokens=used, wall_seconds=base.wall_seconds,
                                         peak_memory_mb=base.peak_memory_mb)
                kw["output_tokens"] = rep["output"]
            if rep["reasoning"] is not None:
                kw["reasoning_tokens"] = rep["reasoning"]
            if rep["input"] is not None:
                kw["input_tokens"] = rep["input"]
            if rep["cost"] is not None:
                kw["copilot_cost_usd"] = rep["cost"]
        return super().finish(reservation_id, outcome=outcome, actual=actual, **kw)


def _acquire_journal_lock(journal_path: Path) -> int:
    """Exclusive non-blocking `flock` on `<journal>.lock`; returns the held descriptor.

    Raises `LedgerLockedError` (naming the holder's pid when it recorded one) when another open
    ledger, in this or any other process, holds the journal. Nothing is read from or written to the
    journal itself.
    """
    lock_path = BudgetLedger.lock_path_for(journal_path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        try:
            holder = os.pread(fd, 64, 0).decode("ascii", errors="replace").strip()
        except OSError:
            holder = ""
        os.close(fd)
        if exc.errno in (errno.EAGAIN, errno.EACCES, errno.EWOULDBLOCK):
            raise LedgerLockedError(
                f"ledger journal {journal_path} is held by another writer"
                + (f" (pid {holder})" if holder else "") + "; refusing to read or recover it"
            ) from None
        raise
    try:
        os.ftruncate(fd, 0)
        os.pwrite(fd, f"{os.getpid()}\n".encode("ascii"), 0)
    except OSError:
        pass  # the pid is a diagnostic only; the flock is the ownership
    return fd


def _release_journal_lock(held: list[int]) -> None:
    while held:
        fd = held.pop()
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(fd)
        except OSError:
            pass


def _fsync_dir(path: Path) -> None:
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)

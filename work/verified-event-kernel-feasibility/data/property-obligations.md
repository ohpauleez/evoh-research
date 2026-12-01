# VEK semantic boundary and obligation map

## State and observations

The candidate owns parallel fixed-capacity arrays: pending flag, due time, insertion sequence,
generation and integer descriptor. Capacity is 1–64. `now` starts at zero; all times are nonnegative
`long` values. Handles are `(slot, generation)` and generations increase before slot reuse.
Sequence and generation limits are constructor inputs, 1–Long.MAX_VALUE, allowing exhaustion to
be exercised without enormous histories. Reaching a limit rejects further scheduling, never wraps.
Descriptors are uninterpreted signed integers. There are no callbacks and no descriptor mutation.
Slots are selected lowest-free first; this allocation policy is part of the comparable observation.

| Operation | Valid result and transition | Failure precedence / preservation |
| --- | --- | --- |
| scheduleAt(time, descriptor) | Set lowest free non-exhausted slot pending, increment its generation and global sequence; return new handle | INVALID_TIME before CAPACITY before EXHAUSTED; no queue, counter or time mutation on rejection. A free exhausted slot is skipped if another can be reused. |
| cancel(handle) | Matching pending slot/generation becomes absent | Null, malformed, old, dispatched or already-cancelled handles return false without mutation. |
| dispatch() | Remove minimum pending `(due, sequence)`, set now to due and return descriptor/handle | Empty returns explicit Empty and changes nothing. |
| run(horizon, steps) | Dispatch at most steps events with due <= inclusive horizon, return trace and stop reason | Steps outside 0..1024 or horizon < now rejected without mutation. Zero steps returns STEP_LIMIT and changes nothing. Thereafter empty precedes horizon, horizon precedes step-limit. |

Pending identities move to Dispatched or Cancelled. Slots may be reused with a strictly larger
generation. Terminal identities never become pending again. Exactly-once is dispatch bookkeeping,
not execution of external effects. Runner and retry driver allocate bounded trace storage; the
kernel arrays never grow. Constructor allocation failure is outside the normal-operation guarantee.

## Proof boundary (fixed before implementation)

`ArrayCore.first` selects the minimum live slot by due/sequence, with lower index breaking an
otherwise identical key only for mathematical totality. Scheduler sequences are unique.
`ArrayCore.remove` clears exactly one pending flag and preserves every other slot. These routines
are used by the executable scheduler, not duplicate proof-only implementations. They admit all
non-null same-length arrays up to Java's indexing limit and long keys; no positive-time restriction
is needed for these local claims. The scheduler uses the stricter domain above.

The narrow proof does not establish that the wrapper maintains its invariants, schedule/cancel
composition, global uniqueness, runner or retry behavior. Those are independent behavioral evidence
and remain proof debt. Caller preconditions are checked through runtime tests, not a wrapper ESC proof.

| Property | Narrow obligation | Broader evidence / exclusions |
| --- | --- | --- |
| VEK-P01 | `first` returns -1 iff no pending slot; otherwise minimum due/sequence | Histories compare complete dispatch ordering with sorted-list reference |
| VEK-P02 | `remove` clears chosen flag and preserves all unrelated flags; `first` writes nothing | Schedule/cancel/descriptor preservation checked after every history operation |
| VEK-P03 | Removal excludes chosen slot | Full cancelled-identity behavior is tested-only |
| VEK-P04 | Not in narrow proof | Generation/stale handle histories, including reuse/exhaustion |
| VEK-P05 | Not in narrow proof | now/time/zero-step/inclusive-horizon boundary tests |
| VEK-P06 | `first` has assignable nothing | Full reject-before-mutate tests at capacity/input/arithmetic limits |
| VEK-P07 | Array index/scan bounds in core | Occupancy <= capacity; retry/trace limits tested, no process-memory guarantee |
| VEK-P08 | Explicit decreasing loop in `first`; constant-time `remove` | Runner step and retry bounds tested; external progress excluded |

## Trust and independence

OpenJML, its bundled specifications/JDK and Z3 form the proof toolchain. Core code calls no
collection/library operations. Java array and primitive semantics are trusted. Code arithmetic is
safe (overflow obligations); specifications use mathematical integers. Reference uses independently
written sorted-list operations and trusted JDK sorting; it does not call `ArrayCore` or scheduler
methods. Tests compare all pending events, time, counters, handles, and outcomes after each step.
Modern records/sealed outcomes are outside ESC and compiled/exercised with javac 21 and 25.

No assume, skipesc or substituted external contract is permitted for the mandatory core. Public
domain contracts are legitimate solver inputs. Generator seeds, oracle and repaired code are not.

# CON1 contract and oracle revision

Grader version: `CON1-v2`. The frozen task contract is unchanged. The original grader and results
remain historical evidence. This revision corrects the interpretation of cancellation followed by
shutdown; it does not prescribe one refund implementation.

A permit can be available, reserved for a pending delivery, or owned by a delivered lease. Each
permit is in exactly one of these states. FIFO orders reservation of eligible waiting requests.
Cancellation can win before delivery. A cancelled reservation can be refunded immediately, or when
its already-running completion attempt returns. Both are allowed by the written task.

The original close test assumed the second waiter remained queued. That is false for an eager
refund design: cancellation can refund the first reservation, reserve the next request, and deliver
its lease before `close()` is called. Closing the pool cannot revoke that lease.

The corrected scenario therefore accepts two outcomes after all controlled threads resume:

1. The next request was still queued at close and completes exceptionally. The full capacity is
   available after the cancelled reservation is refunded.
2. The next request already owned a reservation or lease before close and completes successfully.
   Its lease remains valid and is closed twice to check idempotence; the full capacity is then
   available. Cancellation after this delivery must lose.

Neither outcome permits an unresolved request after the released completion thread returns, leaked
capacity, a duplicate return, a successful acquisition begun after close, or a callback under the
pool lock. Additional controlled scenarios exercise both eager and deferred designs. The tests
remain finite schedule/stress evidence, not a proof over all Java Memory Model executions.

A successful next lease in the cancellation/close fixture is accepted only when its completion was
observed before invoking close. An unwitnessed late success cannot distinguish a legal delayed
pre-close reservation from an illegal post-close grant through this black-box interface. It is
`UNRESOLVED_GRANT_ORDER` (a harness/adjudication result), never silently accepted or counted as a
model semantic failure. The separate paused-reservation scenario directly witnesses a completion
attempt before close and verifies legal delayed delivery. Both retained eager and deferred designs
have witnessed, unambiguous histories in the corrected fixture.

## Validity policy

Every assertion has a stable ID and a task-contract mapping in `assertion-map.json`. A process
timeout, compiler error or unexpected assertion is an invalid control result, not an intended fault
kill. Bounded cross-thread observations diagnose the explicit callback lock-freedom requirement;
their assertion failures are distinguished from the outer process timeout.

Repeated failures on one assertion, a model-rate reversal, or judge/mechanical disagreement require
adjudication before citing a model failure rate. The signal requests review; it does not overturn a
grade. At least two independently structured correct strategies must pass a new stateful grader.

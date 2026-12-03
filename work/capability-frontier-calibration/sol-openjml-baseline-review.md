# Independent outcome review: Sol/OpenJML baseline

## Verdict

**PASS — cleanly recorded successful single-cell mechanical baseline. No blocking findings.**

Episode `JML1-sol-baseline-4b571af4` supports the recorded `complete` result for `github-copilot/gpt-6.1-sol#high` on frozen JML1. The submitted implementation, independent behavior checks, full ESC, feasibility checks, trace, model pins, lineage and cleanup records agree. The original interrupted episode `JML1-sol-r1-48167d45` remains separate and byte-for-byte unchanged.

## Review scope and method

Fresh-context outcome review under `.opencode/steering/lfm.md`, with the OpenJML skill loaded before assessing proof scope. Reviewed:

- `sol-openjml-baseline.md`, `data/baseline-reruns/latest.json` and `data/baseline-reruns/verification.json`;
- the episode's starting and submitted source, input/configuration records, session and usage records, CLI trace, grading logs, seals, prior-attempt receipt and cleanup receipt;
- frozen `tasks/JML1/task.md`, `tasks/JML1/Reservation.java`, `graders/JML1/Check.java`, and relevant `rerun_openjml.py`, `frontier.py`, `assessment.py` and runtime configuration code;
- retained inert signal and wall-stop control receipts.

Executed the permitted read-only check:

```sh
PYTHONDONTWRITEBYTECODE=1 python3 work/capability-frontier-calibration/rerun_openjml.py verify
```

It passed, including episode/grading seals, canonical starting bytes, candidate identity, frozen-contract edit classification, grader identity, model/variant pins, initially empty private state, archived adapter availability, original episode tree identity and cleanup. Additional read-only reconciliation independently counted CLI events and proof/feasibility results, compared summary records with their episode sources, checked original/rerun starting inventories, and inspected current episode sandbox processes. No models, builds, proofs or judges were run during this review.

## Direct evidence

| Claim | Evidence and result |
| --- | --- |
| Normal completion | `cli/result.json` and `outcome.json`: CLI exit **0**, stop reason `submitted`, **159.976 CLI wall seconds**, no capture errors; `session.json` records fresh native `succeeded`/idle. The linger fallback was unused. |
| Recorded usage | Trace re-count: **8 step starts, 9 tool uses, 7 step finishes, 3 text events**. `stats.json` matches `latest.json`: **1 session, 1 prompt, 0 subagents, 8 aggregate steps**, all 9 tools successful, sole reported model Sol/high. The unequal start/finish event counts are preserved accurately and do not contradict native success or the independent grading result. |
| Same task and envelope | Rerun input inventory equals the original interrupted episode's starting inventory and the frozen canonical bundle. Runtime starts with zero session/message/event rows, pins build/title/summary/compaction to Sol/high, and retains the **256-step** configuration. CLI invocation retains the **2700-second** task cap. |
| Valid submitted edits | Frozen contract/signature retained; only `Reservation.java` and `agent-tests/ReservationBehavior.java` changed. Manual source inspection found local loop invariants, frames and decreases clauses, with no added helper method, specification file, assumption or proof-skipping escape. |
| Independent behavioral success | Offline grader compiles the submitted implementation with its own list-based oracle: compile exit 0; `behavior.txt` reports **`CHECK_PASS cases=4000`**, exit 0. Checks cover rejection atomicity, interval results/order, unchanged suffix and `Long.MAX_VALUE` cases. These are concrete tests, not exhaustive proof. |
| Full selected-core ESC | `grading/esc.txt`: **2 Valid**, zero Invalid/Infeasible/Timeout/Error/Skipped, no warnings. The two methods are the private constructor and `reserveAt`, not two separate domain operations. |
| Non-vacuity evidence | `grading/feasibility.txt`: **2 Valid**, the same zero failure/skip counts, and **42 feasibility points OK**: 10 constructor points and 32 operation points, including preconditions, branches, loop bodies/exits and returns. |
| Provenance and cleanup | Candidate tree SHA-256 is `66b0148c028aa0b0b0631c497ed4f1cc9ed4a8ae59b0990d3be49fdd4432d1fe`. Grading logs are hash-linked to that candidate and the frozen grader. `cleanup.json` records 111 owned processes, no errors and no live owned processes; current read-only inspection found no live sandbox processes for either episode. Original episode tree hash still matches `prior-attempt.json`. |

The observer implementation uses direct-file stdout/stderr capture, propagates controller signals through `BaseException`, and publishes terminal failure plus cleanup on interruption. Retained inert controls record successful SIGTERM/SIGINT/SIGALRM handling, linger termination and wall-cap stopping with zero paid model calls. The actual successful baseline followed normal CLI exit, so its acceptance does not depend on the fallback's success inference.

## Exact assurance boundary

The meaningful property is sequential, fixed-capacity interval subtraction with exact rejection atomicity and cell-by-cell preservation. The frozen contract specifies rejection iff the request is invalid or an interior split lacks capacity; exact removal, endpoint trimming and interior splitting have explicit resulting size and array mappings. It also specifies output bounds and conditional preservation of valid/nonnegative intervals and strict separation.

ESC applies to distinct, non-null, equal-length arrays of length at most **64**, with valid populated size and slot. Valid interval contents and separation are antecedents of preservation postconditions, rather than extra entry preconditions. Arithmetic is the recorded **safe code / bigint specification** mode, using supplied OpenJML **21.0.29** and Z3 with the retained invocation. The implementation moves indices and copies endpoints without endpoint arithmetic, consistent with the maximum-long requirement. Both shifting loops carry decreasing measures and exact frames.

This evidence trusts the recorded toolchain, JML/Java semantics, solver and harness capture; it establishes the frozen sequential contract within its input domain. It does not establish concurrency or application integration properties. No unresolved proof obligations or proof escapes were found for this selected core.

## Findings and disposition

- **Blocking findings: none.** The completed baseline is justified by direct mechanical evidence rather than the solver's explanation or judge opinion.
- **Recording clarification:** `native_completion_seconds: null` is compatible with ordinary CLI exit: the final archived session records success, while the last periodic monitor snapshot predates that state. It is not a missing mandatory proof or evidence of fallback termination.
- **Scope limits are correctly recorded:** 159.976 seconds measures the CLI task phase; offline grading has separately recorded durations. Actual provider billing, HTTP retry counts and energy remain unmeasured; the native cost estimate does not establish billed dollars.

Accept this as **one successful Sol/high JML1 mechanical baseline**, with zero attached judge scores. Full-matrix completion, frontier separation and three-judge scoring are outside this review's acceptance claim and are not blockers to this single-baseline result.

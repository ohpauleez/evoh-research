# Verified event-kernel feasibility review

I reviewed the uncommitted `verified-event-kernel-feasibility` work: the README, `case.md`, `feasibility.md`, all sources, tests and controls, the scripts, and the main logs. I didn't rerun anything, because the review was conducted in plan mode, which didn't allow writing files, and `run-checks.py` writes new log files on every run. The project-level changes to `project.md` and `work/index.yaml` are consistent with the results.

## Summary

The work is honest and carefully scoped, and the evidence matches what it claims. I confirmed in the raw logs:

- ESC (OpenJML's static verifier) and the feasibility check prove 3 methods with 0 invalid, infeasible, timed-out or skipped.
- Both code mutants fail on the intended proof obligations (a loop invariant for ordering; Assignable and Postcondition for preservation).
- The contradictory contract is reported as `Infeasible: 1`.
- The RAC (runtime assertion checking) attempt failed with an internal OpenJML error (NPE), and that failure is kept on record, not hidden.

My main concern is not that anything is overclaimed. It's that the riskiest feasibility question was pushed to later work, so the recommended handoff tasks rest on thinner ground than the "done" status suggests.

## Findings

1. **The proof avoids the hard OpenJML problem.**
   - `ArrayCore` is static code over parameter arrays. `remove` is a single assignment (`pending[slot] = false`), so the only substantial proof is the minimum-finding loop in `first`.
   - The parts that usually make OpenJML expensive are all untested by the prover: object state held in several array fields, class invariants, aliasing between arrays of the same type, and callers meeting their preconditions.
   - The VEK case needs exactly those for its scheduler-level obligations: `due >= now`, unique sequences, generation monotonicity, and atomic rejection. VEK-T02's cancellation repair and VEK-T03 depend on them too.

2. **T01 and T02 may be too easy to measure learning.**
   - As recommended, T01 is "write a minimum-scan loop with loop invariants, plus a one-line removal."
   - The T02 faults are one-token changes, for example `<` changed to `>`.
   - Current Copilot models will likely solve both almost every time, which leaves no room to show an improvement.

3. **The scheduler's tests were never measured against injected faults.**
   - Each mutant was checked only with a hand-written two-element counterexample (`BehaviorControl`, `run-checks.py:186-191`). Neither mutant was run through the jqwik/reference comparison suite (randomly generated operation sequences checked against the reference), which is what would become the grader.
   - There are no mutants in `Scheduler` at all, for example dropping the generation check in `cancel`, reordering rejection precedence, or changing the `run` stop-reason precedence.

4. **One documented behavior can never happen.**
   - The generation and sequence limits share one `counterLimit`, and every accepted schedule increments both one generation and `nextSequence`. So the sum of all generations always equals `nextSequence`.
   - A slot can therefore only exhaust its generations when the sequence counter is also exhausted. "A free exhausted slot is skipped if another can be reused" (`property-obligations.md:15`, `Scheduler.java:86`) is unreachable, and generation-exhaustion atomicity is partly an empty claim.
   - Similarly, the test assertion `events().size() <= capacity` (`SchedulerTest.java:141`) can't fail for this array-based implementation.

5. **The comparison exposes internal layout.**
   - `Snapshot` compares per-slot generations and the lowest-free slot allocation policy. That makes the slot layout part of the frozen behavior, which constrains T03 (handle changes) and T04 (a different queue representation).
   - `cancel` returns a plain boolean, so stale, already-dispatched, already-cancelled and forged handles all look the same.
   - The random tests never generate forged handles with a future generation number.

6. **The retry/deadline driver is a placeholder.** `Smoke.retries` hard-codes success on the third attempt and has four endpoint checks. That is thin support for P07 and for later T05 work.

7. **Smaller housekeeping issues:**
   - `validate-artifacts.py:62-65` rebuilds `evidence-manifest.json` from whatever is on disk. The review statement that "all 93 entries match disk" is therefore automatically true; committing to git is what actually pins the files.
   - 76 files contain absolute `/home/paul/...` paths.
   - `esc-results.json` uses an older record format.
   - The JDK 25 path is hard-coded with no override (`run-checks.py:155`).
   - `LanguageProbe` lives in `data/probes/`, not `data/src/` as planned, and isn't formatted.
   - `property-obligations.md:27` says ties go to the lower index, but the `first` contract doesn't state that.

## Clarifying questions

1. **What should this gate have proven?** Is a narrow proof over static arrays enough to close it? Or did you intend it to settle whether OpenJML 21.0.29 can verify the stateful `Scheduler` (class invariants, field arrays, aliasing) within the 5-minute/2 GiB limits? Your options:
   - Accept it as done and open a separate follow-up item for the wrapper proof.
   - Reopen this item for a bounded wrapper attempt.
   - Fold the wrapper proof into `experimental-baseline-design`. I'd advise against this because it widens an already broad item.
2. **What is VEK for right now?** Should it mainly discriminate learning effects, which needs harder tasks such as a T01 that includes wrapper invariants? Or should it first prove the verified-completion plumbing works, where easy tasks are fine?
3. **Grader sensitivity:** Do you want scheduler-level mutants run through the jqwik/reference suite before handoff? If so, should that happen in a revision of this item or as a baseline-design requirement?
4. **What should comparisons treat as fixed behavior?** Should slot allocation and per-slot generations stay fixed parts of the compared state? Or should handles be opaque and compared only by which event they identify, which leaves room for T03/T04? Is a boolean `cancel` result acceptable, given that bounded storage makes "dispatched" and "cancelled" hard to tell apart?
5. **Counter limits:** Should the generation and sequence limits be separated so generation exhaustion can actually be tested? Or should the state table drop the "skip exhausted slot" claim?
6. **Independence:** The same session wrote the implementation, reference, tests and controls, and the fresh-context reviewer didn't rerun anything. Is that acceptable for a feasibility gate? Would you like an independent `make check` rerun once you switch out of plan mode?
7. **Housekeeping:** Do the `/home/paul/...` paths count under the "never save private … paths" instruction? Is the `pasture/` line added to `.gitignore` yours and unrelated to VEK? And after your review, should the next step be committing and planning `experimental-baseline-design`, or creating a VEK follow-up item first?

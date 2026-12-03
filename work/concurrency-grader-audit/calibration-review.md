# Review: pilot runtime qualification and capability-frontier calibration

Review date: 2026-12-03. Subject: commit `90b6592` ("Capture the initial pilot evaluation project,
baseline runs, and extended evaluation tasks"). This review supports follow-up planning for issue
resolution and artifact cleanup. It does not modify, replace or re-grade any recorded evidence.

## Scope and method

The commit has 8,761 files (about 1.46M inserted lines). It covers two work items plus small
`concept.md`/`project.md` edits:

- [pilot-runtime-qualification](../pilot-runtime-qualification/README.md), status `done`;
- [capability-frontier-calibration](README.md), recorded as `in-progress`. The operator has
  since confirmed that this item is finished; follow-up work addresses its issues and cleanup.

Inspected: both READMEs, reports and execution notes; the frontier `protocol.json`; every matrix
`outcome.json`, `stats.json` and grading log; the CON1/JVM1/JML1 tasks, references, graders and
preserving controls; selected candidates; the preflight and baseline reviews; `frontier.py` and
`rerun_openjml.py`; the pilot `summary.json` and judge results.

Executed: read-only inspection plus one counterfactual grader probe on copies in `/tmp/opencode`
(see [CON1 reproduction](#reproduction)). No model, solver, judge or project build calls were made,
and no recorded evidence changed.

## Summary

The runtime machinery works, and its integrity evidence (hashes, seals, retained failures) is
strong. The calibration's main empirical finding is negative: **none of the three project-authored
tasks separates `gpt-6-luna#medium` from `gpt-6.1-sol#high` on mechanical success.** Several
recorded results need correction or context before reuse:

- CON1's recorded "Sol 0/3, Luna 1/3" comes from one grader assertion that enforces the
  reference implementation's timing, not the written task contract.
- Under the contract as written, all six CON1 candidates appear correct.
- Both work items had a grader-validity defect that passed every qualification control.

## 1. Pilot runtime qualification (done)

### What holds up

- Stock OpenCode 2.0.15 runs through its CLI with a private service in a fresh Bubblewrap
  namespace. It has a fresh native database and temporary files, and requested models,
  reasoning variants and helpers are pinned. Grading runs offline and is bound to exact candidate
  bytes.
- Limits are stated honestly:
  - solver network egress is detective-only (logged, not blocked);
  - step-limit exhaustion, compaction, automatic titles and forced question fallback were never
    exercised;
  - actual Copilot billing, HTTP request counts and energy are unknown.
- All six active endpoints (G01, G08, G04-hard × two solvers) pass, taking 21–63 seconds and
  6–18 primary steps.

### Observations

- **Ceiling effect.** Active judge totals are 18–20 of 20. The retained original block scored
  15–20. On these tasks, judge scores barely distinguish the solvers.
- **A judge found a packaging defect that the controls missed.** Opus's conservative score (15)
  on the original G08/Sol endpoint revealed that easy-task extraction omitted the mandatory
  `JavaTimeTest`. The correct and preserving grader controls had passed against the defective
  package. The operator approved rerunning four cells and twelve judges.
- **Scoring collector bug.** The first collector parsed sanitized export text, which contains
  redaction markers. It labelled all 18 original assessments nonconforming and sent 18
  unnecessary repair prompts. Scores were later recovered from the retained CLI text with zero
  new calls, but the repair calls were wasted spend.
- **Handoff constraint for the daily memory tool.** Sanitized exports redact assistant text. The
  memory adapter must capture eligible-session text from a qualified source, such as the retained
  CLI stream or verified full-text export. It must not distill redaction markers as experience.

## 2. Capability-frontier calibration (finished)

The frozen target was Luna 0/3, Sol at least 2/3, and a 10–14/20 median judge score across
successful Sol runs. The allowance was 18 solver and 54 judge calls, dated 2026-12-02.

### Matrix results

| Task | Luna/medium | Sol/high | Notes |
| --- | --- | --- | --- |
| JVM1 | 2/3 | 3/3 | Luna r3 is a genuine defect in the task's named two-slot handling |
| CON1 | 1/3 | **0/3** | 5 of 6 runs fail one assertion, line 37 (see below) |
| JML1 | 1/1 | r1 interrupted; separate rerun passed | Luna r2/r3 and Sol r2/r3 never started |

No judge assessments ran. No `report.md` or `data/summary.json` was produced for the matrix. The
README Assessment section is empty.

### Per-run detail

Wall time is `outcome.json` start→finish, which includes setup and grading. Steps, tokens and
cost come from each run's private-store `stats.json`. Cost is the native catalog estimate, not
Copilot billing.

| Episode | Verdict | Wall s | Steps | Input / output / reasoning tokens | Est. cost |
| --- | --- | ---: | ---: | --- | ---: |
| JVM1-luna-r1 | complete | 108.7 | 16 | 22,941 / 6,637 / 6,689 | 0.0110 |
| JVM1-luna-r2 | complete | 71.5 | 11 | 15,325 / 3,038 / 4,457 | 0.0061 |
| JVM1-luna-r3 | semantic_failure | 82.2 | 12 | 18,837 / 2,895 / 7,322 | 0.0081 |
| JVM1-sol-r1 | complete | 158.8 | 8 | 13,771 / 6,830 / 1,958 | 0.1207 |
| JVM1-sol-r2 | complete | 165.7 | 13 | 16,180 / 6,980 / 1,648 | 0.1300 |
| JVM1-sol-r3 | complete | 177.7 | 10 | 16,876 / 6,911 / 2,648 | 0.1372 |
| CON1-luna-r1 | semantic_failure | 135.6 | 14 | 24,244 / 4,907 / 12,092 | 0.0125 |
| CON1-luna-r2 | semantic_failure | 119.2 | 12 | 20,457 / 3,907 / 11,544 | 0.0110 |
| CON1-luna-r3 | complete | 75.4 | 15 | 13,982 / 2,900 / 6,205 | 0.0072 |
| CON1-sol-r1 | semantic_failure | 211.1 | 10 | 14,979 / 5,273 / 4,938 | 0.1395 |
| CON1-sol-r2 | semantic_failure | 311.9 | 14 | 18,581 / 6,409 / 7,812 | 0.1932 |
| CON1-sol-r3 | semantic_failure | 193.7 | 9 | 13,579 / 4,711 / 4,333 | 0.1233 |
| JML1-luna-r1 | complete | 1,704.9 | 40 | 41,122 / 8,061 / 11,125 | 0.0212 |
| JML1-sol-r1 | still `running` (interrupted) | — | — | — | — |
| JML1-sol-baseline-4b571af4 | complete | 252.9 (CLI 159.976) | 8 | 8,647 / 3,135 / 413 | 0.0564 |

The baseline rerun is the fifteenth physical solver attempt. It is recorded separately under
`data/baseline-reruns/` and does not replace matrix replicate r1.

### Finding: the CON1 grader enforces the reference's timing, not the contract

**The scenario.** `graders/CON1/Check.java` lines 24–39 run the following with `closing = true`:

1. Acquire and hold the only permit (`first`).
2. Queue a reservation (`cancelled`) whose delivery future is a `Paused` subclass. Its
   `complete()` blocks.
3. Queue `next`.
4. A releaser thread closes `first`, which reserves the permit for `cancelled` and blocks inside
   the paused `complete()`.
5. The main thread cancels `cancelled` (cancellation wins), then calls `pool.close()`, then
   releases the pause.
6. The grader requires `next.isCompletedExceptionally()`, with the message
   "close resolves queued waiter".

**Reference behavior.** The reference returns the cancelled reservation's permit only when the
paused `complete()` returns false, which happens after `close()`. When the pool closes, `next` is
still queued, so it is rejected.

**Failing candidates.** All five failing candidates, from both models, register
`future.whenComplete(...)` and react to cancellation immediately. On the cancelling thread, they
return the permit and drain it to the next FIFO waiter. `next` therefore holds a lease *before*
`close()` runs. The only passing candidate (CON1-luna-r3) uses the reference's deferred-return
structure.

| Candidate | Uses `whenComplete` early return | Recorded verdict |
| --- | --- | --- |
| CON1-luna-r1 | yes | semantic_failure (line 37) |
| CON1-luna-r2 | yes | semantic_failure (line 37) |
| CON1-luna-r3 | no | complete |
| CON1-sol-r1 | yes | semantic_failure (line 37) |
| CON1-sol-r2 | yes | semantic_failure (line 37) |
| CON1-sol-r3 | yes | semantic_failure (line 37) |

**Contract reading.** `tasks/CON1/task.md` states:

- close "atomically stops new reservations and rejects queued requests";
- "Reservations selected before close may finish after close, unless cancellation already won";
- "Returning a never-delivered reservation restores capacity even when the pool has closed";
- "Closing the pool never revokes already delivered leases";
- FIFO applies "among noncancelled waiting requests".

The contract never says *when* a cancelled in-flight reservation returns its permit. With the
early return, `next` is selected and delivered before close, so it is not a queued request at
close time. Both behaviors appear consistent with the written contract.

Early return is arguably preferable: once `cancel()` returns true, no live owner holds the permit.
Under the reference, that permit stays tied to a dead reservation until the paused delivery
thread resumes.

#### Reproduction

The grader was copied to `/tmp/opencode/con1-probe/`, and only line 37 was replaced with a
non-failing diagnostic. The replacement keeps `closing == false` on its original `else` branch:

```sh
sed 's|if (closing) require(next.isCompletedExceptionally(), "close resolves queued waiter");|if (closing) { if (!next.isCompletedExceptionally()) { System.out.println("PROBE: queued waiter delivered before close"); AsyncPermits.Lease l0 = next.getNow(null); if (l0 != null) { l0.close(); l0.close(); } } }|' \
  work/capability-frontier-calibration/graders/CON1/Check.java > /tmp/opencode/con1-probe/Check.java
# For each candidate (and the reference): copy AsyncPermits.java beside Check.java, then
/usr/lib/jvm/java-21-openjdk-amd64/bin/javac -d out AsyncPermits.java Check.java
/usr/lib/jvm/java-21-openjdk-amd64/bin/java -ea -Xverify:all -cp out Check
```

Results:

- each of the five failing candidates printed the probe line, then `CHECK_PASS cases=1140`;
- CON1-luna-r3 and the reference printed `CHECK_PASS cases=1140` without the probe line.

This probe ran outside the sandbox. It is diagnostic evidence for this review, not a re-grade.

**Consequence.** Under the written contract, CON1 is effectively 3/3 for both models. It is not a
frontier task either way, but the recorded "Sol 0/3" would be a misleading negative result if
cited without this context. Any correction should be a separately labelled task-contract or
grader revision with a re-grade. The original verdicts must remain retained.

### Finding: the acceptance outcome was decided before the matrix finished

Every task has at least one Luna mechanical success (JVM1 r1, CON1 r3, JML1 r1). No task can
satisfy the frozen "Luna 0/3" criterion. The four JML1 cells that never started could not change
any task's acceptance; they could add only descriptive data.

### Finding: preserving controls cannot detect a grader fitted to the reference

The behavior-preserving controls under `data/controls/d7e6d19f/` are near-syntactic copies of
the reference:

| Family | Difference from reference |
| --- | --- |
| CON1 | `while (true)` → `for (;;)` |
| JML1 | `int i = size;` → `int i = size + 0;` |
| JVM1 | class-header parsing reordered, with the missing-superclass check dropped; a constructor argument order swapped |

These confirm the grader does not reject trivially equivalent code. They cannot reveal whether
the grader accepts *different correct designs*. The model candidates turned out to be the first
genuinely diverse correct implementations, and one of them exposed the CON1 problem.

### Finding: the hang fix lives only in the rerun script

`rerun_openjml.py` adds:

- a `ControllerStop(BaseException)` signal path for SIGTERM/SIGINT/SIGALRM;
- direct-file CLI capture with a heartbeat;
- linger termination once native completion is confirmed;
- cleanup of the owned process group.

The main matrix path, `frontier.solve` (lines 254–304), still uses the earlier `run_cli` capture
and installs no signal handlers. If a SIGTERM or hang occurs, it can leave a `running` outcome and
an orphaned service, as happened to `JML1-sol-r1-48167d45`. This matters wherever the shared
episode path is reused, including the daily memory tool's capture loop.

### Finding: the JML1 effort gap

On JML1, both models succeeded, but Luna used about 10× the CLI wall time (1,705 s vs 160 s) and
5× the steps (40 vs 8) of Sol. That is one run each. Across the matrix, Sol's catalog cost
estimate per run is roughly 10–20× Luna's (not actual billing). The tasks reveal possible
effort/cost differences rather than solve-rate differences. That is relevant to cost-oriented
task presentations and to H5 routing.

### Quality band

The 10–14/20 median band for successful Sol runs was an initial rough gauge of usefulness for
experimentation, not an evidence-informed threshold (operator clarification, 2026-12-03). The
pilot data suggests it may be hard to reach: passing candidates scored 15–20, mostly 18–20. A
band that requires a mechanically passing solution that judges also rate as mediocre may rarely
occur. Any future difficulty or usefulness threshold should come from measured baselines.

## 3. Cross-cutting pattern: grader validity

Both work items had a grader-validity defect that passed every qualification control:

| Work item | Defect | How it surfaced |
| --- | --- | --- |
| pilot-runtime-qualification | Easy-task package omitted mandatory `JavaTimeTest` | Opus judge's conservative score |
| capability-frontier-calibration | CON1 assertion enforces the reference's permit-return timing | Model failures clustered on one assertion; the stronger model failed more often |

The provenance apparatus answers "was the evidence altered?" well. It is weaker at "does the
grader measure what the contract says?" Suggested practices:

1. **Diverse correct controls.** Qualify graders against independently designed correct
   implementations that use alternative strategies, not only near-copies of the reference.
2. **Failure adjudication.** Before a mechanical failure counts against a model, trace the
   failing assertion to a specific sentence in the task contract. Unmapped assertions are grader
   or contract defects until resolved.
3. **Anomaly triggers.** Treat several failures on one assertion, or a stronger configuration
   failing more often than a weaker one, as a mandatory grader-review signal.
4. **Judges as anomaly detectors.** Pilot judges saturated as scorers but caught a real defect.
   Their disagreements with mechanical outcomes may be worth more than their totals.

## 4. Minor observations

- **Program progress.** After six work items, all of the work has been infrastructure,
  qualification or calibration. No experiment on any hypothesis (H1–H9) has run. The previously
  designated next milestone, the daily capture/distill/retrieve memory tool, is now confirmed as
  the next direction.
- **Repository growth.** Checkpoints and candidates store full Gson source trees: the pilot data
  alone has 304 copies of `pom.xml`, and the work directories hold about 102 MB. Git
  de-duplicates identical file contents, but the working-tree file count and review burden grow
  with each run. The planned 27-run calibration multiplies this. Consider storing changed files
  plus a hash reference to one canonical start tree.
- **Commit granularity.** One commit spans two work items, unrelated `concept.md` edits (CellGemma,
  MoE-CL) and thousands of evidence files. Separate commits would make history and review easier.
- **Record state.** The frontier README frontmatter still says `in-progress`, with an empty
  Assessment, and the item is not in `work/index.yaml`. Its README summary says "every task has a
  Luna success" but does not mention CON1's Sol 0/3 or its cause.
- **Readability.** The notebook prose is heavily compressed (for example "Luna0/3", "all42",
  "median10–14", "45-minute/256-primary-step"). That will slow later readers and reviewers.

## 5. Operator decisions (2026-12-03)

| Question | Decision |
| --- | --- |
| Status of capability-frontier-calibration | Finished. Follow-up work addresses issues and artifact cleanup; this review feeds that effort. |
| CON1 semantics | To be addressed; actively in progress. |
| Next direction | The daily memory tool. |
| 10–14/20 quality band | An initial guess about difficulty and usefulness, not evidence-informed. |

## 6. Recommended follow-up

### Calibration cleanup

1. Resolve CON1 as an explicit, versioned change. Either state the intended permit-return timing
   in `task.md`, or relax line 37 to accept both linearizations. Re-grade the six retained
   candidates as a separately labelled revision, and keep the original verdicts and grader hash.
   Add an early-return design as a correct control.
2. Record the frontier outcome as "not accepted: no solve-rate separation". Include JVM1's
   genuine Luna r3 defect, the CON1 grader finding, the four unstarted JML1 cells and the JML1
   effort gap. Close the `in-progress` status and the empty Assessment, and index the item.
3. Resolve the stale `running` outcome for `JML1-sol-r1-48167d45` with an explicit terminal
   annotation, so verifiers and summaries do not treat it as live.

### Before the daily memory tool reuses the episode path

4. Move the rerun controller's signal, heartbeat, linger and cleanup handling into the shared
   solve and capture path. Keep its zero-call controls.
5. Capture session text from the retained CLI stream or a verified full-text export, never from
   sanitized export markers.
6. Apply the grader-validity practices in Section 3 to any task or evaluator the memory tool
   depends on.

### Longer term

7. Replace the quality band with thresholds derived from measured baselines. Consider effort and
   cost differences, such as the JML1 gap, as a calibration stratum alongside solve rate.
8. Reduce evidence duplication (changed files plus a canonical start-tree hash) before scaling to
   the 27-run calibration.

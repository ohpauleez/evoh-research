# evoh-b: design decisions and next steps (2026-12-11)

Inputs: the L2 checks of 2026-12-09 ([report](live-qual-20261209/README.md)), the lifecycle evaluation of 2026-12-10
([report](live-lifecycle-20261210/README.md)), the offline L3 results already recorded (`fitness/`, `p15/`,
`visibility_offline/`, `lid/`) and `docs/evoh_prototypeB.md` (§4 phases, §7 remaining questions). Live spend so far:
$16.86 + $78.58 = $95.44, against the $75 implementation-phase plan.

Each decision lists the evidence, the options and a recommendation. A–F are the ones that block a longer stream.

**Operator decisions (2026-12-11).**
- **Adopted:** A (ablations on every main-arm task), B (add-one contrasts, after A), C (outcome association relative to
  the task's base runs, improver library), D (strip proven-harmful components before promotion, record negative
  credit), E (audit selection before changing it), F (continue a stream from another stream's saved state).
- **Open:** G (task supply), H (C11 evolution), I (visibility priors), J (authoring cost), K, L.
- **Decided 2026-12-14** (design Appendix E): G (task supply across all roots; TaskSpec stream tasks), I (`none` as
  the default arm, ε 0.20 annealed to 0.10, weights 2:2:1), J (Opus `#high`, after Step 8), K (detached runs on disk,
  heartbeat, status and stop), L (automatic re-screen of `defect` and `screen_unverified` research entries when the
  screen version changes) and the block size (3 warm-up blocks of one wave, then 2 × `parallel`). H remains open.
- **Next milestone:** fixes and measurements first, then reassess. **Budget:** up to about $40.
- **Runs** execute from the agent session. Keep them short: a session crash interrupts them, and resume re-runs the
  interrupted task.

## A. How the improver library gets evidence (B-2, B-3, D-9)

**Evidence.** Live B1 labels every bundled edit `confounded`, and B2 writes lessons only from `association` or
`intervention-supported` rows, so lessons come only from ablations. B3 never bought one. Its trigger, B1's
divergence count, is computed before any editing, between the base runs, and counts a divergence only when their T0
results differ. Base runs almost always agree on T0 even when their hidden outcomes differ (`stream-r2` block 1:
hidden 1.0 vs 0.0, both T0 pass). So the trigger measures variance of the starting harness, not whether the adopted
components matter. Forced ablations are cheap in dollars (F4: 9 Luna runs, about $0.18) but took 40 minutes, because
they run one after another.

**Options.**
1. Make leave-one-out ablations a fixed step of every main-arm task whose selected tree differs from its parent
   (logged as non-randomized), up to N components, with the runs in parallel. B3 keeps width and replicates.
2. Keep ablations a B3 purchase, with features that bear on the adopted components (selected-versus-parent visible
   difference, number of adopted components, fitness gap) and a higher exploration floor.
3. Keep today's design; force ablations only in qualification.

**Recommendation: 1.** Randomizing the purchase buys no causal identification (the ablation is itself the
intervention), and without ablations the library cannot learn.

## B. Ablation design when components are redundant (B-2)

**Evidence.** F4 block 1: the edited bundle took the base from 0/2 to 2/2, yet all four leave-one-out ablations were
inconclusive. Removing any single component still passed. Leave-one-out finds necessary components, not sufficient
ones.

**Options.**
1. Leave-one-out only (today).
2. When the bundle beats the base but no single ablation is supported, run add-one contrasts: parent plus one
   component, 2 Luna replicates each.
3. A bundle-level lesson backed by the base-versus-selected contrast.

**Recommendation: 2.** Same cost per component as leave-one-out, run only in that case.

## C. What counts as a positive outcome association (B-3, B-4, D-5)

**Evidence.** On `gson-b8bc58254c` every run, base included, scored 0.93 (14 of 15 hidden tests). Association
counts only a full pass, so every application of a lesson there is negative, though no run did better.

**Options.**
1. Full pass (today).
2. Graded and relative to the task's base runs: positive if the candidate beats the base mean by at least δ,
   negative if it falls short by at least δ, otherwise neutral.
3. Graded with an absolute threshold.

**Recommendation: 2**, for the improver library. Decide whether the executor bank follows.

## D. Components proven harmful (B-3, D-1, D-4)

**Evidence.** F2 block 2's ablation showed `skills/entry-point-matrix` harmful on its own task (removing it took the
outcome from 0.5 to 1.0). B2 writes nothing from a negative row (by design), and the derived generic tree keeps the
skill. Under today's screen that tree is valid and verified, and its re-execution (0.5, 0.5) meets the promotion
minimum, so it would become an active parent with the harmful component inside.

**Options.**
1. Status quo.
2. Strip a component with a negative intervention-supported row from the derived tree before re-execution and
   promotion.
3. Record negative component credit (D-4) and let parent selection use it.
4. Write "caution" lessons from negative rows.

**Recommendation: 2 and 3** now; 4 later, if at all.

## E. Selection when fitness is uninformative (B-1)

**Evidence.** Offline, no advisory feature met the admission rule, so the Sol selector decides among gated,
non-dominated candidates. The recorded selector's mean regret is 0.14; the gated pipeline with the recorded selector
at ties, 0.09. Live, the selector twice chose a composer scored below a base run (F2 block 2: 0.5 vs 1.0; block 3:
0.0 vs 0.93).

**Options.**
1. Keep the blind selector (Harness2-faithful).
2. Show the selector more visible evidence (probe results by reading, replicate T0).
3. Run cheap Luna replicates of the finalists and prefer visible agreement.
4. Prefer the parent's base run when no candidate shows a visible improvement. Risky: base runs often fail.

**Recommendation:** first a zero-spend audit of the live pools (what the selector could see in those two cases),
then decide. Mechanism changes here affect the main arm's comparison with the faithful control.

## F. Continuing a long stream across code changes (§2.1, §2.2)

**Evidence.** Any harness change starts a new infrastructure epoch and refuses `--append`. The lifecycle evaluation
restarted streams four times for fixes. A 50-task stream will meet fixes.

**Options.**
1. Restart the stream (today).
2. Continue from state: a new stream starts from another stream's published version (archive, bank, library,
   learners), records the epoch boundary and its lineage, and treats earlier-epoch evidence as unvalidated for the
   epoch (the store already flags `unvalidated_for_epoch`).
3. An allowlist of epoch-neutral files.

**Recommendation: 2.** `--seed-improver` is a narrow precedent.

## G. Task supply for persistent-archive streams (D-8, Tier E)

**Evidence.** DEV holds 59 groups (65 tasks), but streams run only Maven bundles: 7 DEV groups (the Gson pilot
tasks). The other 52 groups (`fault` 35, `logprof` 9, `raf` 8) are TaskSpec tasks, which the stream runner refuses
(deferred).

**Options.**
1. Implement TaskSpec stream tasks.
2. Package more tasks as Maven bundles.
3. Stay with 7-task streams, which are too short for retention claims.

**Recommendation: 1**, as the main engineering item before the next tranche.

**Correction (2026-12-14).** The 52 P-track groups are ordinary Maven bundles, not TaskSpec tasks. The stream refused
none of them; it never reached them because its default task directory held only the 7 pilot bundles and
`--tasks-dir` took one path. The only TaskSpec tasks are VEK (1 group, 6 tasks) and the frontier tasks (3 groups). The
work of 2026-12-14 makes task roots and manifests configurable and repeatable, and adds a generic TaskSpec path.

## H. C11 evolution (D-6, D-7)

**Evidence.** In 12 tasks no editor wrote a program. The seed program often resolves deterministically (no
sub-calls), so LID condition (b) was measured on 6 runs and seen by B3 once.

**Options.**
1. Seed-only for now.
2. Make program authoring an explicit editor option, with a template and test harness.
3. Seed the remaining programs (`triage_build_log`, `decode_diagnostic`, `profile_hotspots`).
4. Drop LID from B3's features until it is measured more often.

**Recommendation: 3, then 2** with a measured check; keep LID as a diagnostic.

## I. Visibility control during qualification (B-5)

**Evidence.** Offline direct-method estimate: the best fixed arm is `none`; `view+lessons` is worse by 0.17
[0.13, 0.21]. Live streams randomize across all four arms (propensities about 0.19–0.25).

**Options.**
1. Keep the current exploration.
2. `none` as the default arm with an exploration floor ε.
3. Drop `view+lessons` from the action set until the live data say otherwise.

**Recommendation: 2.** It keeps propensities explicit and limits exposure to the arm the offline data rate worst.

## J. Authoring cost (§7 question 3)

**Evidence.** Opus sessions were 83–87% of live spend, $4.20–6.60 per task at k=1 (three sessions).

**Options.**
1. Keep.
2. A small paired measurement of Opus `#high` against `#xhigh` on recorded tasks (about $10–15).
3. Fewer sessions per task at k=1.

**Recommendation: 2** before any long stream.

## K. Running environment for long streams

**Evidence.** A crash of the agent's sandbox killed two live streams; workspaces live on a RAM-backed `/tmp`.
Recovery worked, but the in-flight work was lost.

**Recommendation:** run long streams detached on the host, with workspaces on disk; keep the agent for monitoring
and analysis.

## L. Trees waiting in `research`

`gen:c7976dac7622610b` (2026-12-09), `gen:317b26023f11a54c` (`stream-r2`) and `gen:a37d17173ba5bb20` (`stream-f2`)
went to `research` because of defects since fixed; their re-screens verify. Each lives in its own stream's archive.
Restore, leave, or re-screen `research` entries automatically after screening fixes. Low priority: a new stream
starts from its own archive.

## Next steps (as decided)

| Step | Content | Spend |
|---|---|---|
| 1 | **E:** zero-spend selection audit of the live pools (F2 blocks 2 and 3 first): what T0, probe and replicate evidence the selector saw, and what would have separated the candidates | $0 |
| 2 | **D:** run ablations before deriving the generic tree; strip components with a negative intervention-supported row; re-execute the stripped tree; record negative component credit | $0 |
| 3 | **A:** ablations as a fixed, logged step of every main-arm task whose selected tree differs from its parent (default up to 4 components, runs in parallel); B3 keeps width and replicates | $0 |
| 4 | **C:** outcome association relative to the task's base runs (declared margin δ, proposed 0.10, as for ablations); neutral results record exposure and application only | $0 |
| 5 | **B:** add-one contrasts (parent plus one component, 2 Luna replicates) when the selected tree beats the base mean by δ and no leave-one-out row is supported; labelled as a separate estimand | $0 |
| 6 | **F:** `evoh stream --from-state <stream>/state/vNNNN`: a new stream starting from a published version, with lineage and the epoch boundary recorded | $0 |
| 7 | Phase 4 L3: B1 v2 on the 9 recorded analyses | ≤ $6 |
| 8 | Opus `#high` against `#xhigh` on recorded tasks (J) | ≈ $10–15 |
| 9 | Short live check of steps 2–5 (2 blocks, from the session) | ≈ $15–20 |

Steps 2–6 each come with regression tests, the fast suite and a mock rehearsal; the design doc (B-2, B-3, D-1, D-4,
D-9, §2.1) is updated with each.

**Implementation-review remediation (2026-12-11).** The six review findings are addressed: continued
streams use distinct persisted operation keys; intervention evidence and penalties bind exact component
contents; imported B3 statistics retain destination execution settings; contrast trees are preflighted
with explicit untestable outcomes; and completed parallel runs survive a spend cap in staged evidence.
The main arm also implements the audit's two recommended selection changes: entry-point tests stay
advisory and selector views include descriptions. The faithful control and historical live results are
unchanged. This is L1 remediation, not completion of the measurements or live checks in Steps 7–9.

**Second review (2026-12-11).** Ten further issues were found and fixed before the live check (operator request):
intervention runs are kept out of the executor bank and the fitness pools; continued streams keep repeated tasks'
evidence; B2 always reflects on the selected report; frontmatter-aware stripping; cap order and logging; fresh
leave-one-out reference replicates; add-one no longer blocked by untestable contrasts. See the
[remediation record](review-remediation-20261211.md).

**Step 7 (done, $2.50).** The B1 root got a 16384-token output limit and cut-off handling (operator decision) after
the survey found 24 of 29 live root analyses cut off. On the 9 recorded analyses: 8 answers, 7 `complete`, the
decisive difference named in 7, mean cost $0.28. The completeness and cost gates fail narrowly; labelling holds.
[Record](b1-l3-20261211/README.md).

**Step 8 (done, $5.28).** A paired stage replay of 6 recorded `#xhigh` editor stages with Opus `#high`: 0.45× the
session cost, 0.44× the time, all trees valid, outcomes tied on 5 of 6 pairs (the sixth is executor noise).
[Record](opus-replay-20261211/README.md).

**Step 9 (done, $10.95).** Two live blocks (`gson-56283e3343`, `gson-2bc8b5ea5b`) committed. Leave-one-out was
inconclusive on redundant components; add-one contrasts found 3 positive components, and B2 wrote the stream's first
own lessons. Stripping and base-relative association were not exercised: nothing proved harmful, and the one exposed
lesson did not fit the task. [Record](live-check-20261211/README.md). Steps 7–9 spent $18.73, so evoh-b live spend
totals $114.17.

**After Steps 7–9 (operator decisions).**
- Opus `#high` is the default improver author.
- The B1 follow-ups are in: 5 root turns with a warning before the last, glued-fence parsing, and failed sub-calls
  that no longer make a covered answer `incomplete`.
- A second L3 run ($1.99): 9 of 9 complete, 8 of 9 named, mean $0.222 ([record](b1-l3-20261211-r2/README.md)).
- evoh-b live spend totals $116.16.

## Next steps (initial proposal)

| Step | Content | Spend | Depends on |
|---|---|---|---|
| 1 | Record decisions A–F in the design doc; zero-spend selection audit on the live pools (E) | $0 | answers |
| 2 | Implement A, B, C, D, F (and E if decided), with tests and mock rehearsals | $0 | 1 |
| 3 | Phase 4 L3: B1 v2 on the 9 recorded analyses (it costs about $0.60 per task and produced no lesson-supporting evidence live) | ≤ $6 | — |
| 4 | Opus `#high` versus `#xhigh` (J) | ≈ $10–15 | — |
| 5 | TaskSpec stream tasks (G): the main engineering item | $0 | — |
| 6 | Short live check of steps 2 and 5 (2–3 blocks, forced settings off) | ≈ $15–20 | 2, 5 |
| 7 | Persistent-archive DEV stream (block size per §7 question 2; transfer panel per §7 question 1) | about $5–7 per task | 6, budget |
| 8 | Then the §5 retained-learning evaluation on HOLDOUT | — | 7 |

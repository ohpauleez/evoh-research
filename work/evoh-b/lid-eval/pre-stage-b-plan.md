# Pre-Stage-B plan: Condition 2, sub-call integration and Stage A′ (2026-12-18)

**Status:** complete (2026-12-19); Stage A′ done, see the [Stage A′ checkpoint](checkpoint-a-prime.md); Stage B waits for the operator. **Why:** the Stage A [checkpoint](checkpoint.md) failed go criterion 3: programs carried
almost no model sub-calls in natural use (≈ 0.3 per run; `locate_entry_points` never asked the model;
`decode_diagnostic` abstained on 13 of 15 calls; no editor edited or wrote a program), so Condition 2 of the LID
hypothesis could not be tested. **Scope:** everything that must be done before Stage B, ending with the Stage A′
qualification on the new epoch. Stage B does not start here.

## Operator decisions (2026-12-18)

| Topic | Decision |
|---|---|
| Sub-call integration | **Adjust fully and restart the streams.** Fix the program defects, add semantic sub-tasks, harness-driven program hooks and editor program authoring. S1, S2 and F restart in Stage B on the new epoch; Stage A's streams are pilot evidence |
| Condition 2 inputs | **Both:** measurement-only inputs (the start state run against the hidden tests) as the primary probe input, public-derived inputs (Sol reproduction probes from the brief) on a subset as a realism check |
| Semantic sub-task | **Yes:** decomposition of multi-failure logs into defects and fault-site localization, checked at analysis time against composition maps and reference fixes |
| LID coverage | **Descriptive only:** record the share of runs and of composite constituents whose work passes through verified program sub-calls; no floor; the data and analysis decide what it means |
| Testing order | **LID-1 is the only gate**, then Holm across the remaining primary tests |
| Fault generator | `github-copilot/gemini-4-neon` replaces Kimi K3 (retired on Copilot) in every default (the `reviewer` role and the judge panel) |
| Held-out custody | The 2 HOLDOUT tasks whose method names a development agent saw stay unflagged; `supply/report.md` is not scrubbed |
| Git | The Phase 0a code is committed (`92dd249`); the lid-eval data stays local and uncommitted; nothing is committed or uploaded in this round |

## 1. How Condition 2 is tested

harness-cg's Condition 2: executing the root's actions stays reward-effective on new tasks (sub-calls still
succeed). evoh-b has two roots:

| Part | Root | Measure | Role |
|---|---|---|---|
| **C2-P probe mode** | programs as deterministic roots, invoked by the kernel on fixed inputs from every task | sub-call accuracy against ground truth, DEV vs held-out, singles vs 2- and 3-fault composites, bounded vs whole-file inputs | primary (independent of the executor's choice to call programs) |
| **C2-E natural use** | the executor plus the harness-driven hooks | acceptance, verification and accuracy of the sub-calls that occur in real runs | secondary (ecological) |

- **Probe inputs.** Primary, measurement-only: the start state run against the hidden tests inside the sandbox; its
  failure log feeds `triage_build_log`, its failure messages `decode_diagnostic`, its fault frames
  `locate_entry_points`. A composite's log holds every constituent's failures (composition depth is the "length"
  axis). Realism check, public-derived: Sol-written reproduction probes from the brief, run on the start state, on the
  pilot panel and about 20 DEV tasks (cached probes reused where they exist).
- **Labels.** Kernel ground truth at run time (pointer validity, relations, field extraction). Semantic ground truth
  at analysis time only, never shown to executors or editors: the true fault site (methods the reference fix
  touches), which constituent a failure belongs to (composition test maps), whether a related entry point needs the
  same change (methods the reference fix touches). A rule-only baseline (for example the first production frame as
  the fault site; no-model grouping) measures what the sub-calls add.
- **Tests.** As revised during implementation and review (§5, §6; the pre-registration is authoritative): LID-2 is
  one-sided non-inferiority of probe-mode accuracy held-out vs DEV at m = 0.10, micro and semantic families joined
  by intersection-union in one Holm slot, standardized by truth class, with a level condition (above the rule and
  always-NONE baselines) and a stratified "materially lower" rule for composites (within the held-out side) and
  depth 3. LID-5: locality contrast in probe mode (the mediator manipulated; the whole-file prompt is a strict
  superset of the bounded one), with its interaction with composition depth. **CG-M (new):** on composites,
  per-constituent fault-site recall of the decomposition (own records only) vs the same constituents as singles;
  the adjusted Rand index and the rule baseline are reported. **LID coverage:** per run and per composite
  constituent, executor-chosen (headline) vs hook-driven, descriptive.

## 2. Changes to evoh-b (new epoch)

| Change | Evidence |
|---|---|
| `decode_diagnostic`: the extracted fields and the workspace pointer become separate claims (no whole-result abstention when only the pointer is missing); kernel ground truth extended to the message formats executors pass (designed on DEV messages only) | 13 of 15 calls abstained; checks often had no ground truth |
| `locate_entry_points`: a semantic sub-call "does this related entry point need the same change?", on by default when a method is known (bounded fan-out) | 0 of 42 calls enabled the model; relations are already deterministic |
| `triage_build_log`: per-record fault-site sub-calls and a decomposition of records into defects (grouping computed deterministically from the per-record answers), one bounded slice per call | the semantic sub-task chosen |
| **Harness-driven program hooks:** `policies/c11_hooks.json`, a C11 tree policy in H0p (editable, ablatable, inherited). The sidecar runs triage after a failing test or build command and the entry-point check at the finish request; verified results enter a bounded block after the history (preserving caching), with per-run caps under C12; every invocation is recorded as hook-driven | the executor rarely chooses programs; harness-cg's thesis is that the harness shapes the calls |
| **Editor program authoring:** a program template, the offline `run-program` helper with budgeted sub-calls, editor views of runtime-oracle program reliability and coverage (never semantic labels), an explicit editor option | no editor edited or wrote a program in 7 archive entries |
| Disk guard: prune committed tasks' workspaces after publication; refuse to dispatch below a free-disk floor (streams and evaluations) | the Stage A disk-full stop |
| Defaults: `gemini-4-neon` replaces Kimi K3 | Kimi K3 retired on Copilot |

New arm `h0p-nohooks` (programs listed, no hooks) separates harness-driven decomposition from optional tools; `h0p`
means programs plus hooks.

## 3. Work items and acceptance

| # | Work | Spend | Done when |
|---|---|---:|---|
| 1 | Program and integration changes (§2) | $0 | each change has a test failing on the old code; the hooks policy validates, ablates and inherits; mock streams show hooks firing and an editor writing a valid program; stock and faithful arms unchanged apart from the epoch |
| 2 | Probe mode (evaluation-only, outside the stream epoch): both input sources, bounded and whole-file locality, r = 2, content-free rows, private sub-call records; custody (confirmatory panel, HOLDOUT and DEV composites only after the freeze) | $0 | tests for custody, determinism and label isolation; a mock run on DEV |
| 3 | Analysis: analysis-time semantic labelling (private), rule baselines, CG-M, coverage, LID-2/LID-5 on probe data, testing order (LID-1 gate, then Holm), power from probe counts, a revised checkpoint renderer | $0 | synthetic known-effect tests and null calibration |
| 4 | Pre-registration rewrite: Condition 2 over two roots, CG-M, coverage, arms, testing order, verdict table | $0 | rewritten; freeze hash placeholder kept |
| 5 | Fixes: pool compose toolchain plumbing; the daily tests' UTC-date fragility; cap headroom; documentation (handoff, design doc D-6/D-7/B-4, a new appendix) | $0 | tests; docs consistent |
| 6 | Integration, two fresh-context reviews (science, code), fixes, full fast and slow suites, plugin tests | $0 | green; findings dispositioned |
| 7 | **Stage A′** on the new epoch (below) | ≈ $22 | the go criteria re-recorded |
| 8 | Stage A′ checkpoint note; stop for the operator | $0 | written |

## 4. Stage A′ (from the unspent $29.78 of the first $100)

| Step | What | Cap |
|---|---|---:|
| A′1 | Probe mode, measurement-only inputs, on the 60 DEV reference tasks and the 21 pilot tasks: 4 programs where applicable × bounded/whole-file × r = 2 (triage r = 4 on composites and their constituents); `locate_rule_top` off | $6 |
| A′2 | Public-derived realism subset: Sol reproduction probes for the 21 pilot tasks and 20 DEV tasks (cached probes reused), then probe mode on their logs | $5 |
| A′3 | DEV reference runs on the new epoch: `h0p` (programs plus hooks) r = 2, `h0p-nohooks` r = 1, `h0` r = 1 on the 60 DEV tasks; `h0p` r = 1 on the 21 pilot tasks (hook firing, attribution and injected blocks on long logs and composites); refit thresholds and prefix length | $7.50 |
| A′4 | Live check of hooks and editor authoring: a 2-task main-arm stream (separate from S1′) | $7 |
| | Reserve | $4.28 |

**Re-recorded go criteria** (the Stage A five, adapted):

1. **Runner and probe-mode critical properties** hold on the Stage A′ evaluations (records complete; state
   versions byte-identical; no blinded or protected rows; exposure rules).
2. **LID-1 ≥ 0.60** for some prefix representation on the new epoch's DEV reference runs (A′3).
3. **Condition 2 is testable:** the pre-registered design rule (§6) selects a LID-2 design from A′1's variance
   components; the criterion holds when the selected design reaches joint LID-2 power ≥ 0.8 at its own worst-case
   level. Otherwise the checkpoint states that LID-2 is expected to end inconclusive unless effects are small.
   Reported with it (counts only): determinable share per family, reach and omitted failures on the pilot
   composites, whole-file infrastructure and refusal rates, DEV YES prevalence for same-change, LID coverage in
   natural use (executor-invoked as the headline; A′3, A′4), no floor.
4. **Stream task cost ≤ $6** with hooks on (A′4).
5. **Infrastructure failures < 5%** across Stage A′.

The Stage A′ checkpoint is feasibility only, like Stage A's: no arm contrast or effect estimate is computed for the
decision. The probe-only panel and its pairs (§6; about $8–9 with probing) are built after the checkpoint, as a
pre-Stage-B item that waits for the operator's go.

## 5. Decisions made during implementation (coordinator, 2026-12-18)

| Topic | Decision | Evidence |
|---|---|---|
| Fault-site candidates | A ranked list capped at 8: stack frames, then calls on the failing test lines, then calls in the failing test body, then one filtered call-graph hop. The rule baseline is the list's first item. The kernel passes the failing test methods to the program as a bounded context (`failing_tests`), read only from the run workspace's test roots | On 126 DEV start-state failure records the question fires on 125 (stack frames only: 41); the true site is listed for 69 of 112 (frames: 32); rule top-1 43–44/112 |
| Triage sub-call cap | 12 per call | DEV singles have a median of 2 and a p90 of 6 failing tests; composites up to about 18 |
| Locate inputs in probe mode | Methods the reference fix touches (a simulated correct edit, measurement-only) and the triage rule's top candidate, each recorded | Locate otherwise depends on production frames (about a third of records) |
| LID-2 test form | One-sided non-inferiority at m = 0.10, studentized cluster bootstrap; Condition 2 = intersection-union of the micro and semantic families in one Holm slot (8 primary tests at the time; 7 after CG-M moved to the secondary family, §6) | Condition 2 is falsified by a held-out drop, not a gain; familywise error 0.046–0.051 in simulation |
| CG-M replicates | Triage r = 4 on composites and their constituents; LID-2, LID-5 and LID-3b use the first 2 replicates of every probe unit | CG-M power 0.81 nominal at r = 4 |
| DEV reference for LID-2 | The 40 DEV faults for seed programs; an evolved state version's own training tasks for its descriptive comparison. A fresh batch never counts as DEV | The seed programs and the kernel's parsers were designed on DEV messages |
| LID-2 power design | **Deferred to the Stage A′ checkpoint** and chosen there by the rule in §6. A′1 measures the semantic family's accuracy and between-task variance | The 40 DEV tasks bind; at the assumed semantic ICC 0.30 no legitimate design reaches 0.8 at α/8 ([power.json](protocol/power.json)) |
| Locate `rule_top` inputs | Off by default in probe mode (the code path stays); when enabled, same-change is labelled only when the target is a fault site | Science review M3: the question has no defined truth when the target needs no change |

## 6. Reviews and the LID-2 design rule (2026-12-18)

Two fresh-context reviews (science: 1 Critical, 5 High, 5 Medium, 5 Low; code: 0 Critical, 2 High, 3 Medium, 3 Low)
are recorded with their dispositions in [reviews.md](reviews.md). Every finding was accepted.

**LID-2 design rule (operator, 2026-12-18; pre-registered).** At the Stage A′ checkpoint the design is chosen
mechanically. Take the cheapest design that reaches joint LID-2 power ≥ 0.8 at its own worst-case Holm level (equal
weights, α/7 after CG-M moved to the secondary family), in this order: S0 (the current panel), S1 (+ the 12 HOLDOUT tasks), S2-40 (a probe-only fresh held-out
panel of 40 singles). Power uses A′1's measured variance components with the upper 80% confidence bound of each
family's task ICC. If no design reaches 0.8 at equal weights, adopt S2-40 with weighted Holm (LID-2 carries 1/2 of α;
each other primary test 1/14). If even that is below 0.8, keep S2-40 weighted and pre-state that LID-2 is expected to
end inconclusive unless effects are small. An operator override is logged as a deviation. The labeller and the
candidate rules are frozen before A′1; a later change is a deviation that may not cite pilot-panel labels.

**Probe-only panel (operator, 2026-12-18).** Only 8 eligible Gson targets remain under Stage A's target filters, so the
S2 panel allows 3-line methods (`--min-lines 3`, no re-attempted targets; about $4.6 for 40 singles). An 80-single
panel would also need re-attempted targets and adds about 0.04 power, so it is not offered. The method-length
difference from the confirmatory pool is reported as a stratum and stated as a limitation.

**CG-M placement (operator, 2026-12-18).** CG-M's calibrated test (Gaffke's bounded-mean test; the sign-flip test is
liberal under structural zeros) has power 0.02 at α/8 with 31 composite clusters. CG-M moves to the **secondary**
family, so the primary Holm family after the LID-1 gate has 7 tests (equal-weight worst case α/7; in the weighted
fallback each other primary test carries 1/12 of α). The 40 probe-only singles and **20 disjoint pairs** of them are
always built (about $8–9 including probing, after the Stage A′ checkpoint and the operator's go), giving CG-M 51
composite clusters (0.77 power at nominal α, 0.18 at its secondary worst case α/11). The LID-2 rule is unchanged: it
uses the probe-only panel only if it selects S2-40.

# Fresh-context outcome assessment — pilot-v2 / schema3

Assessment date: **2026-12-02**. Explicitly loaded `asta-assistant-review-work`.
This is a fresh-context agent assessment of the on-disk design/helper revision, not external
independent replication. Evidence dated December 1 remains historical evidence with that date.

## Verdict: partial — two bounded evidence-contract corrections remain

The B10–B19 redesign and execution handoff substantially accomplish the authorized design work.
However, independent in-memory probes expose two gaps in the newly revised notebook contracts:
terminal/interaction state consistency and candidate receipts for skipped S continuations. These
are current-work schema/helper corrections, not reasons to execute providers or build the daily
adapter during this assessment. Recommended status: **pending-plan**.

Root cause: **other — incomplete conditional constraints in schema evolution and semantic checks**.
Correct R1–R2, add their positive/negative controls, regenerate the design receipt and obtain a
targeted follow-up assessment. No new operator decision is needed for those corrections.

## Material findings

### R1 — Notebook lifecycle rules accept a terminal contradiction and reject a legitimate new failure

**Locations:** `schema_contracts.py:28–40,84–126`; `validate-artifacts.py:48–65`;
`schemas/notebook.schema.json` (the setup-outcome conditional and unconstrained stop-reason field).

Two independently reproduced cases, using `jsonschema==4.26.0`:

1. Copy the nested `record` in `examples/conditional-branch-fixtures.json` and change only
   `stop_reason` to `running`. This is a non-synthetic, submitted, complete comparative probe.
   Both the notebook schema and `check_note` **accept** it. This conflicts with
   `analysis-and-gates.md:24–26`: unfinished running receipts never qualify. The run-manifest schema
   correctly constrains its own terminal states, but no notebook-to-manifest join is performed by
   `check_note`; that separate protection does not reject this contradictory notebook.
2. From the same record, set `arm=N`, `representation=none`, `execution_stage=setup`,
   `bank_id=null`, `source_episodes=[]`, `retrieval=[]`, `injection=null`, `memory_status=absent`,
   and `outcome=stop_reason=interaction_blocked`, preserving its applicable runtime/mode evidence.
   `check_note` accepts it, but the schema **rejects** it: the inherited setup-stage outcome enum
   omits `interaction_blocked`, although the top-level enum includes it. A residual permission/form
   request before submission/injection is an explicitly anticipated B12 failure, not a reason to
   relabel the event as provider/infrastructure failure or fabricate submission.

**Bounded correction:** Constrain terminal notebook stop states consistently with their lifecycle,
and admit `interaction_blocked` at setup with truthful failure evidence. Exercise both cases in the
validator. Keep complete candidates stopped by `step_cap`/`wall_cap` valid: cap exhaustion can coexist
with independent correctness. Do not equate every non-submission stop with semantic failure.

### R2 — A completed S cap-skip record can omit both candidate receipts

**Locations:** `schema_contracts.py:50–65,124–126`; `validate-artifacts.py:60–65`;
`schemas/notebook.schema.json` (both occurrences of the continuation definition).

Reproduction: copy `examples/notebook-S-budget-exhausted.json`; make it non-synthetic with
`evidence_class=pilot-development`, `limit_mode=wall-only`, `network_mode=detective-only` and the
runtime receipt from `conditional-branch-fixtures.json`. Keep its submitted stage, complete outcome,
wall-cap stop and exhausted-budget flag. Set both `continuation.first_candidate` and
`continuation.final_candidate` to null. The notebook schema and `check_note` both **accept** it.

The one-prompt branch requires candidate references, but the zero-prompt branch only checks its
budget/failure flags. Thus an independently complete S endpoint can lose even its final/last-completed
candidate identity precisely on the required exhausted-budget path. That contradicts the first/final
receipt and exact-final-candidate contract in `README.md:24–25`, `comparisons.md:25–29` and
`notebook-and-costs.md:33–34`. This is not a request to force continuation after exhaustion or to
grade a privately selected better candidate.

**Bounded correction:** Require the final/graded candidate reference whenever S records a submitted
or independently complete candidate, including skipped continuation. Require the first-submission
reference when a first submission occurred; retain a truthful no-candidate representation for failures
before any candidate/submission. Check the relationship to the graded candidate receipt where that
receipt is supplied. Add a valid exhausted-cap candidate positive case and this missing-receipt negative
case. No runtime continuation implementation is required to correct these schema/helper rules.

## What is accomplished

| Area | Assessment against the current authorized scope |
| --- | --- |
| B10 fixed S | The frozen prompt, same-session single continuation, doubled total allowance, explicit failure/exhaustion skips and final-not-best grading are specified and represented in `continuation_action` and fixtures. S is genuinely re-verification, not just a larger allowance. R2 concerns evidence validation on the skip path. |
| B11/B12 routing and interaction | C1 default/build/known-helper pins and ordered no-ask/subagent/question-denial settings are delivered as a deployment template. They are explicitly not host configuration changes. Actual routing, unexercised helpers, allowed reads and residual-request handling require smoke evidence. Missing old overrides are not misrepresented as proof of other-provider calls. R1 concerns recording the new failure category. |
| B13 measurement | Primary steps-and-wall is preferred; wall-only remains honest. Primary versus aggregate/helper steps and requests/retries are distinguished. Private unfiltered stats require demonstrated empty database, private service/PID binding and usage coverage reconciliation. The launcher receipt is acknowledged as an attestation, not independent freshness proof. |
| B14 calibration | All 27 designated selected-stratum N acquisitions are required; failures/censoring are counted. The selector uses latest eligible policy checkpoints, strict pre-final-step projections and wall-then-step cap ordering. Independent probes confirmed a later incorrect checkpoint replaces an earlier correct one in both measurement modes. Projections are not lower-soft-limit executions; fresh comparative N and longer-envelope source banks are explicit. |
| B15 retrieval | The validator recomputes actual development-brief scores/selections. Easy G05→G01, G06→G03, J01/J02→G02, J04→G01; hard G05→G04, G06→G03, J01/J02→G02, J04→G04. Redundant easy G05/G06 and hard G06 oracle cases are skipped; hard G05 differs. J02 weak generic overlap and J04's narrow margin are reported without post-hoc exclusion. All four documents remain for final/daily use. |
| B16 temporary boundary | Fresh tmpfs `/tmp`, private `/tmp/opencode` and a host scratch canary across built-in/shell/service surfaces are required. Old permissions alone are not called an observed namespace leak. Runtime boundary qualification remains open. |
| B17 final graders and mapping | Each sibling requires private correct/preserving pass and intended-fault semantic rejection controls, sealed candidate/evidence/grader identities and a final-mapping receipt under frozen policy. Initial/renewed confirmation, exact manifest bytes, protocol, contract, task/start and chronology are semantically bound. These are evidence contracts, not claims that private instances or their graders already exist. |
| B18 observer | Automatic external pass-stop is removed. Offline assessment selects bounded grid/full endpoints, deduplicates hashes, copies candidates to separate clean directories and serializes checks. Evaluation time is logged separately. No live Maven build race or hidden first-correct selector is prescribed; earliest assessed pass is only diagnostic. |
| B19 daily deliverable | `daily-memory-tool.md` specifies capture/normalize/distill/store/retrieve/prepare commands, eligible completed-session export, exact bounded input, immutable lineage/store, no-match/failure behavior, consumed invocation and reversal acceptance. PROTOTYPE requires the working tool and real daily loop next milestone; ecological logging alone cannot close it. |

The Results-linked documents, helpers and contracts exist on disk. The qualifications in
`review-disposition.md`, `inputs-and-decisions.md`, `analysis-and-gates.md` and the execution handoff
are consistent with design/helper completion as the present scope. R1–R2 do not establish a treatment,
routing, retrieval-efficacy or isolation failure in an executed experiment.

## Verification and provenance

The following checks completed successfully in this resumed assessment:

```sh
PYTHONDONTWRITEBYTECODE=1 uv run --with 'jsonschema==4.26.0' python work/experimental-baseline-design/validate-artifacts.py --check-only
git diff --check
```

- The pinned validator passed saved inventory/hash freshness, all five Draft 2020-12 meta-schemas,
  supplied positive/negative fixtures and mechanical checks. It verified **109 historical members**
  and 30 roster entries. Derived arithmetic remains 27 calibration episodes, 75 comparative N-allowance
  units and twelve document jobs; request totals remain unknown. Passing supplied fixtures does not
  cover the adversarial R1–R2 cases above.
- In-memory probes reproduced all three reported acceptance/rejection results and separately checked
  latest-checkpoint selection in steps-and-wall and wall-only modes. No probe wrote an artifact.
- Read the active README/protocol and all active protocol/analysis/handoff documents, root
  `baseline_review_b.md`, the earlier operator decisions, historical assessment, materializer, schemas/
  fixtures, memory/ranking/rules/policy/capture/validation/archive helpers and relevant contracts.
  No `.ev` claim-evidence entries were used.
- Baseline-v1 catalogued bytes verify unchanged. Pilot-v1 is explicitly a telemetry-redacted snapshot:
  catalog transformation entries retain original hashes/reasons, retained-member hashes verify, and
  the old receipt remains evidence about the earlier bytes. This is not a byte-preservation claim for
  those transformed files. Current host statistics are omitted; validator capture probes use mocks.
- The inspected `concept.md` AgentWorld sentence has an explicit amendment accepting either the
  original or approved amended SHA-256. The validator observed the approved amended hash ending
  `f7a7536`. The user edit and historical source register were preserved.
- `git status --short` shows the root `baseline-review.md` and `baseline_review_b.md` still untracked,
  with staged/working-tree differences and other new work artifacts. Reconcile the known work/review
  inputs at eventual save-work closeout; this assessment did not alter staging or invent Git identity.
- Prior December 1 validation and development diagnostics remain on disk as historical evidence,
  including the detected concept amendment and corrected pre-normalization manifest-hash bug.
  No additional pre-interruption execution result is claimed without a retained result.

Only this review and README Assessment/status were written. Results were preserved. No API query,
provider workload, build/proof, configuration/index/staging change or delegation was performed.
Paid runtime qualification, empirical limits, private grader authoring and the working daily adapter
remain the explicit next execution milestone, not missing outputs demanded from this design review.

## Targeted follow-up outcome assessment — 2026-12-02

### Verdict: accomplished — design/helper revision complete

**R1 and R2 are closed.** No material blocker remains from this assessment for the authorized
pilot-v2/schema3 design/helper revision. Recommended status: **done**. This follow-up supersedes
the initial partial verdict; the initial report and counterexamples above remain unchanged as history.
The previously loaded `asta-assistant-review-work` procedure applies to this follow-up as well.

### Closure evidence

**R1 — closed.** Read the updated schema generator, generated notebook schema, semantic checker,
validator controls and new examples. Assessed notebooks exclude `running`; complete outcomes permit
only submitted/step-cap/wall-cap stops. Setup-stage outcomes now include `interaction_blocked`, with
bidirectional outcome/stop consistency. Independently repeated the original non-synthetic completed
notebook mutation: schema and `check_note` both reject `running`. They also reject complete outcomes
paired with setup/provider/interaction/interruption stops and either direction of an interaction-state
mismatch. A truthful non-synthetic setup interaction failure and an independently complete step-cap
candidate both validate. Correctness is therefore still distinct from cap exhaustion.

**R2 — closed.** Submitted/complete notebooks now require `graded_candidate`. S records explicitly
state whether the first submission occurred, require its reference when it did, and retain a final
candidate for submitted/complete endpoints even on zero-prompt exhaustion. Independent probes reject
the original missing-both mutation, either missing reference alone, missing graded candidate, and an
invented first-submission reference when no first submission occurred. The semantic checker rejects
a structurally valid but different final-versus-graded reference. Valid exhausted S, cap before first
submission, ordinary continuation and before-candidate failure remain representable, including under
non-synthetic conditional branches with applicable freeze/runtime evidence. No first candidate or
continuation is fabricated for the no-submission/no-candidate paths.

The optional notebook/run join accepts a matching terminal manifest and rejects independently varied
episode, candidate, outcome and running-state mismatches. Cross-reference equality is a semantic
check, not a claim that JSON Schema alone compares arbitrary reference values or that runtime adapters
already perform those joins.

### Checks performed

```sh
PYTHONDONTWRITEBYTECODE=1 uv run --with 'jsonschema==4.26.0' python work/experimental-baseline-design/validate-artifacts.py --check-only
git diff --check
```

- The read-only pinned validator independently passed receipt inventory/hash freshness, **five
  schemas, 44 listed rejection checks, 22 mechanical cases and 109 historical archive members**.
  These are fixture/check counts, not independent experimental outcomes or exhaustive verification.
- Additional in-memory probes passed **eight positive cases and eighteen rejection cases**: twelve
  rejected by both schema and semantic checker, five by semantic equality/join checks, and one
  missing first-submission flag rejected by schema. All five schema definitions also matched a fresh
  in-memory generator invocation; no materialized file was written.
- An initial probe converting a synthetic step-cap fixture to a non-synthetic record omitted its
  required freeze identity and was correctly rejected. Supplying the existing conditional fixture's
  explicit freeze/runtime identities fixed the probe setup; no artifact repair was needed.
- Only this appended follow-up and README Assessment/status were edited. The original report prefix
  and README Results bytes were checked for preservation. No API/provider/build/proof, configuration,
  staging/index change or delegation was performed.

This accepts the scoped design, helpers, templates and concrete execution handoff. Runtime isolation,
actual helper routing/non-interactive behavior, private stats coverage, empirically frozen limits,
qualified private graders and the working daily export/distill/retrieval adapter remain next-milestone
execution evidence. No runtime efficacy or external independent replication is established here.

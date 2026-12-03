---
slug: pilot-runtime-qualification
status: done
plan_review_attempts: 2
---

# Goal

Implement and qualify the runtime foundation from the reviewed pilot-v2 design: stock OpenCode
invoked through its CLI inside an outside-repository sandbox, canonical task inputs, independent
candidate-bound grading, fresh service/database state and trace/resource capture. Produce actual
bounded smoke evidence with two user-selected solver configurations and three separate judges.

Solvers: `github-copilot/gpt-6-luna#medium` and `github-copilot/gpt-6.1-sol#high`. Judges:
`github-copilot/kimi-k3#max`, `github-copilot/claude-opus-5.5#xhigh`, and
`github-copilot/gpt-6.1-sol#high`. Model/variant catalog lookup confirmed all five configurations.
The operator confirmed sufficient remaining Copilot allowance on 2026-12-02 for six bounded solver
episodes and eighteen short judge assessments within the provider target. Record observed usage,
not an invented Copilot dollar conversion. No AWS resources are required.

Mechanical completion/regression outcomes remain distinct from model judgments. This is runtime
qualification, not a powered model comparison, memory-efficacy experiment or the 27-run cap study.
The working daily memory adapter remains the next separately planned delivery after these interfaces
are qualified.

# Instructions

Prior-work input paths beginning `work/` and `project.md` are project-root paths. New outputs
(`tasks.py`, `runtime.py`, `qualify.py`, `data/...`, `report.md`) are relative to
`work/pilot-runtime-qualification/`; absolute `/inputs`, `/work`, `/state` paths are sandbox/logical.
Episode layout: `data/runs/EPISODE_ID/{inputs.json,commands.json,events.jsonl,export.json,context.json,
checkpoints/,candidate/,grading/,outcome.json,evidence-manifest.json}`; private solver workspaces,
credentials and live databases remain outside the research tree. Judge layout:
`data/judging/packets/OPAQUE_ID/` and `data/judging/results/OPAQUE_ID/JUDGE_ID/`; evaluator-only
`data/judging/assignment-map.json` never enters solver/judge views. Raw transcripts are redacted
for secrets; projected packets additionally omit assignment/model and private grader outcomes.
Gate receipts use `data/{constellation.json,task-bundles.json,evaluator-controls.json,budget-attestation.json,
boundary-controls.json,resolved-state.json,smoke.json,trace-reconciliation.json}`. `budget.json` and
the per-control log directory are supporting evidence referenced by those canonical receipts.
Preserve existing
research/reference checkouts and source bytes. Reuse `work/support/provenance.py` for process/hash/
atomic publication/sealing, and previous domain-selection assembly/profile/recipe inputs rather than
copying a fourth general runner. Implementation adapters are scoped to this work directory.

1. **Freeze inputs, models and budget.** Read `project.md`,
   `work/experimental-baseline-design/{protocol.md,next-milestone.md,opencode-baseline.md,isolation-and-evaluation.md,pilot_policy.py}`,
   its schemas/gates, `work/initial-domain-selection/{selection.md,revision2_support.py,validate-tasks.py,hard_source_recipe.py}`,
   canonical task manifest and revision-2 isolation audit. Read LFM/Java steering before changing
   Java fixtures. Load `opencode` and official V2 CLI/config/agents/permissions/API docs. Inspect
   `opencode --version`, `opencode run --help`, `opencode serve --help`, API help and installed
   OpenAPI. Record exact solver/judge references, variants, CLI/server/tools, source pins/hashes,
   day allowance and all discovery failures in `data/{inputs.json,models.json,budget.json,environment.json}`.
   Never archive credential values or unrelated host stats.

2. **Implement minimal source task assembly and mechanical evaluators.** Create `tasks.py` and
   `tasks/manifest.json` for G01 easy, G08 easy and G04-hard using the canonical Gson pin/scaffold/
   build-only profile, exact allowed edits and hard-source recipe. Export source without `.git`,
   original archives, repaired classes, private/future tests or this repository. Easy checks include
   only current-task visible material; hard gets compilation and a fixed empty agent-tests harness.
   All private grader material runs evaluator-side. Record source inventories and actual compile/
   classpath/build-profile identities. Validate correct and preserving candidates pass and intended
   faults fail for the expected reason; distinguish startup failure for G08, semantic assertion for
   G01/G04, compilation/tool/zero-test errors and timeouts. Save command logs and candidate hashes
   in `data/evaluator-controls/`. Use JDK21, audited implementation-free Maven/cache, offline builds,
   15-minute/4GiB build limits, one build at a time. Add a focused meaningful edit/provenance rejection
   control; never weaken upstream semantics/compiler checks merely to build.

3. **Implement the sandbox launcher and private service.** Create `runtime.py` and a documented
   `python3 work/pilot-runtime-qualification/qualify.py preflight` entry point. Use Bubblewrap with
   explicit runtime/library/config/cache mounts, fresh HOME/XDG directories/database, PID/proc view,
   fresh tmpfs `/tmp`, and outside-repository workspaces under `/tmp/opencode` on the host. Map only
   source/tools/public inputs and required credentials; do not mount host home, host `/tmp`, research
   tree, original Git/archive/cache answer paths or host service sockets. Audit mounted archives/
   binaries against the prior answer-marker inventory. OpenCode and every native tool share this
   view. Network mode is honestly detective-only initially: provider transport available, web/MCP/
   browser/subagent/question tools denied and Maven offline; no enforced-offline claim. Use the
   documented ordered permissions and pin session/default/helpers to the chosen model/variant.
   Confirm resolved models/permissions and private service/database scope before the first prompt.
   Qualify path/symlink/host-temp/sibling-state canaries and permitted source/cache/JDK/Maven reads,
   fresh-state baseline and immediate residual-ask handling. Record expected controls and observed
   results in `data/{boundary-controls.json,resolved-state.json}`. The user-provided `bw-opencode*`
   scripts are reference inputs, not qualified launchers: their shared host state/broad mounts must
   not become the controlled execution recipe. Missing namespace/tool/transport capability is a
   documented blocker; do not silently relabel host execution as sandboxed qualification.

4. **Capture episode lifecycle and checkpoints.** Implement `qualify.py` with commands `preflight`,
   `controls`, `solve`, `judge`, `verify` and `report`; document exact flags after implementation.
   Publish RUNNING before setup and terminal failures on every recoverable exit. Launch the private
   server using installed `serve` arguments and invoke CLI `run --server URL --model REF --agent build
   --format json --file /inputs/task.md`. Never attach to the research session/host shared service.
   Capture raw event/export/context and redacted runtime identities, primary versus aggregate/helper
   usage, known retry/compaction coverage, monotonic wall/CPU/RSS/disk, interventions and failures.
   Use 45-minute outer watchdogs and the documented 256-primary-step guard; no HTTP-count claim.
   Freeze completed-tool/edit and final checkpoints by content identity, deduplicating repeated trees.
   Evaluate copies serially after live execution. Implement fixed-review resume/step-reset on a
   source smoke session after freezing its N endpoint, within remaining envelope or a separately
   bounded recorded qualification control. This step implements the machinery/local controls only;
   perform the live demonstration in step 6 after the step-5 freeze. Judge the original N endpoint only. Source smoke is not
   a memory bank and does not set comparative limits. Verify no prompt/form can stall unattended.

5. **Freeze the judge protocol before solver calls.** Create `judging.md`, `judge-schema.json` and
   `tasks/judge-rubric.json`. All three judges independently score the same immutable packet per
   episode: public brief/requirements, exact candidate diff and relevant candidate source, public
   test/agent-verification evidence and a bounded model-identity-redacted trace extract. No private
   grader result, repaired solution, solver assignment/provider/model/variant label or other judge's
   assessment. Use opaque packet IDs with an evaluator-only mapping. Record blinding limits (source
   style can reveal identity). Fixed dimensions 0–4 each: task fulfillment, apparent correctness/
   regressions, verification adequacy, reasoning/evidence quality, and efficiency of observed work;
   sum0–20 per judge. Each score needs cited packet evidence, uncertainty and explicit insufficient-
   evidence option. No consensus or majority is mechanical truth. Judge agent has no tools/network
   retrieval; fresh session/state and pinned helpers per judge. Judge wall allowance five minutes,
   16-primary-step guard, one prompt plus at most one schema-repair within that allowance; retain
   failed/nonconforming assessments and all cost. Packet completeness/size policy is deterministic
   and versioned; trace excerpts cannot substitute for exact submitted candidate bytes.

6. **Run the actual six-episode matrix and eighteen judges.** After controls pass and budget remains
   confirmed and the step-5 rubric/packet/judge protocol is frozen, run one fresh episode per (solver, task), task-major with alternating model order to
   limit temporal drift. `solve --model REF --task ID` records model-specific config/variant and
   first-submission/cap candidate; infrastructure attempts never disappear. Within-day pending work
   runs serially; long commands use background shell and completion notifications. Independently
   grade each fixed endpoint. Run each judge with its exact requested model/variant using
   `judge --episode ID --model REF` and the frozen identical blinded packet, fresh contexts and no
   score sharing. Judge transport/format failures remain explicit; at most one bounded repair.
   If a requested model/variant is unavailable in the actual isolated runtime, stop that cell with
   raw diagnostics and request input rather than selecting a different model. Respect per-day team
   allowance; pause paid work on unknown/exhausted allowance, preserving completed evidence.
   Perform the live fixed-review/step-reset qualification after freezing each model's G01 N endpoint,
   within its remaining episode envelope; preserve that endpoint and judge only it, not the later
   continuation candidate. If no time remains, publish the unexercised scope and do not silently
   extend the budget or relabel the demonstration successful.

7. **Analyze qualification and judge disagreement.** Write `report.md` and `data/summary.json` with
   actual F1a/F1b/T1/PACKAGE/EVALUATOR/SMOKE/TRACE scope per model, commands, canary results,
   variant-selection evidence and backend-observability limits, independent outcomes, steps/tokens/
   time and failures. Give all18 judge results and missing/nonconforming cells, per-dimension scores,
   explanations/uncertainty and agreement/disagreement with mechanical outcomes after scoring.
   Note shared Sol solver/judge family and correlated-error limits. No statistical superiority,
   learning, global novelty or dollar-matching claim from these six runs. Report scoped readiness
   and the smallest remaining runtime task; do not automatically close unexercised helper/compaction
   or network enforcement gates. Do not start held-out authoring,27-run calibration or the daily
   memory implementation in this work item.

8. **Verify and obtain independent outcome review.** `verify.py`/`qualify.py verify` must read sealed
   run inputs/candidates/logs, model/variant identity, task/checkpoint/grader hashes, all six solver
   and eighteen judge cells or explicit failure records, rubric/schema conformity, per-episode state
   separation and summary derivation without rewriting evidence. Add meaningful controls for changed
   candidate/log bytes, stale success, forbidden edits, score leakage and malformed judge output.
   Validate local links/JSON and run `git diff --check`. Update Results with artifacts, actual commands,
   failures/repairs/deviations. Set pending-assessment and explicitly load `asta-assistant-review-work`;
   get fresh-context assessment per LFM. Save-work bookkeeping follows acceptance. Preserve any
   unrelated user changes and do not invent/configure a Git author identity.

## Acceptance

- Working launcher/task/grader/trace adapters and actual two-solver smoke evidence, or explicit
  cell-level blockers with reproducible diagnostics; no host-only execution disguised as qualification.
- Requested variants retained and verified at catalog/config/session boundaries, with limits on
  observing provider-internal reasoning clearly recorded.
- Three independent tool-free blinded judges per endpoint, with scores separate from mechanical
  truth, reproducible packets/rubric, failures retained and no feedback into solver attempts.
- Complete lifecycle/provenance/resource evidence, meaningful positive/negative controls, read-only
  verification and fresh-context review. A failed qualification is a valid result, not a success claim.

# Results

## Summary

Implemented stock OpenCode 2.0.15 CLI/private-service Bubblewrap execution, canonical source-only
tasks, candidate-bound offline graders, stable source checkpoints, private-state usage capture and
three-model independent packet judging. Both requested solver configurations completed all three
smoke tasks. The active block uses repaired task-package-v2 for G01/G08 and unchanged v1 for
G04-hard. This is scoped operational evidence, not a model ranking or a complete closure of all
runtime subgates. See [report.md](report.md) for active/historical results and judge totals.

The operator authorized the original six solver/eighteen judge batch, then explicitly authorized
four replacement G01/G08 cells and twelve fresh judges after a real test-package defect surfaced.
All original endpoints, judgments and costs are retained; affected versions are not pooled.

## Artifacts

- [execution.md](execution.md) — exact CLI entry points and scope; `runtime.py`, `tasks.py`,
  `episodes.py`, `judges.py`, `qualify.py` implement the working adapters.
- [data/environment.json](data/environment.json), [data/inputs.json](data/inputs.json),
  [data/models.json](data/models.json), [data/host-approved-model-definitions.json](data/host-approved-model-definitions.json)
  — installed tools, canonical inputs and exact approved provider/model/variant definitions.
- [data/budget-history/](data/budget-history/), [data/budget-attestation.json](data/budget-attestation.json)
  — original and extended operator allowance. Rerunning discovery cannot renew authorization;
  dated/batch-exhaustion checks prevent extra calls after the authorized batch.
- [data/boundary-controls.json](data/boundary-controls.json), [data/resolved-state.json](data/resolved-state.json),
  [data/additional-runtime-controls.json](data/additional-runtime-controls.json),
  [data/controller-controls.json](data/controller-controls.json) — fresh namespace/path/symlink/tmp,
  native zero-session state, pinned helpers, native permission queue and watchdog controls.
- [tasks/manifest.json](tasks/manifest.json), [data/evaluator-controls.json](data/evaluator-controls.json),
  [data/obligation-audit.json](data/obligation-audit.json), [data/packaging-correction.json](data/packaging-correction.json),
  [data/active-cell-policy.json](data/active-cell-policy.json) — versioned packages, positive/negative
  controls, G08 JVM obligations and fixed entire-block replacement policy.
- [data/runs/](data/runs/), [data/checkpoint-grading.json](data/checkpoint-grading.json) — sealed
  original/replacement endpoints and separately graded stable checkpoints. Endpoint captures include
  original N CLI stream, candidate inventory/bytes, offline grade, usage, context and later G01
  continuation controls. No evaluator results were fed back into a live solver or judge packet.
- [judging.md](judging.md), [tasks/judge-rubric.json](tasks/judge-rubric.json),
  [judge-schema.json](judge-schema.json), [data/judging/](data/judging/) — frozen rubric, identical
  assignment-blinded packets, independent judge sessions, original failures, zero-call score recovery
  and retained zero-prompt initialization failure.
- [data/summary.json](data/summary.json), [data/smoke.json](data/smoke.json),
  [data/trace-reconciliation.json](data/trace-reconciliation.json), [data/records/](data/records/),
  [data/verification.json](data/verification.json), [data/records-validation.json](data/records-validation.json)
  — derived per-model results, standard notebook/cost ledger, integrity and schema/semantic checks.
- [data/deviations.json](data/deviations.json), [data/adapter-source-history/](data/adapter-source-history/)
  — diagnostic history and exact archived versions for captured pre-prompt adapter hashes.

## Execution and corrections

1. Read the pilot-v2 handoff, canonical assembly/build rules and installed CLI/API behavior. Resolved
   exact `github-copilot` IDs/variants. Default-location and explicit-project registries differed;
   copied only approved model definitions into isolated config. Required fresh native session tables
   and exact helper/session pins before any prompt. A later zero-prompt readiness failure now has a
   bounded exact-state wait and a preserved failure artifact.
2. Executed fresh filesystem/canary controls and nine grader controls. An initial missing JDK
   security-directory mount caused infrastructure failure; logs remain and the specific symlink
   target directory was added read-only. No host root/home/tmp/run or research checkout is mounted.
3. Ran task-major alternating solver order. CLI starts reconcile with private-store primary step
   counts; subagents are denied. G01 N endpoints were frozen before bounded fixed-review controls.
   No claim is made that step exhaustion/reset, automatic title or compaction were forced.
4. Froze packets and independently judged them with Kimi K3/max, Opus5.5/xhigh and Sol/high. The
   first collector parsed sanitized-export redaction markers and unnecessarily requested eighteen
   repairs. Recovered the first valid initial answers from retained CLI streams with zero new calls;
   original sealed error records, repairs and cost remain. New scoring reads CLI text directly.
5. Opus's conservative original G08/Sol assessment exposed a mandatory `JavaTimeTest` omitted by
   easy-task extraction. Restored the pinned test and exact unchanged null-helper method; disabled
   no tests/compiler checks. Correct/preserving v2 controls pass the exact supplied command. The
   operator approved rerunning the entire affected four-cell block and twelve judges. Original
   target-code pass observations remain, with operational infrastructure-failure classification.
6. Ran read-only identity/seal/configuration checks and explicit corrupted-log/candidate, stale
   running-success, forbidden-edit, malformed-score, identity-leak and allowance rejection controls.
   Standard notebook/ledger fields keep unmeasured request/energy/live CPU/provider billing null;
   all retained original/replacement/continuation/repair activity is accounted for by phase.

Commands used: `qualify.py preflight`, `qualify.py controls`, `runtime_controls.py`,
`controller_controls.py`, `qualify.py solve --model REF --task ID`, independent `judge` calls,
`qualify.py report`, `qualify.py verify` and `records.validate_records` under
`uv run --with 'jsonschema==4.26.0'`. `execution.md` gives full project-root invocations.

Final mechanical checks passed: ten sealed retained endpoints, six active endpoints, thirty scored
judge assessments (eighteen active), twenty-two separately graded checkpoints, ten notebook records,
one cost ledger and thirty schema-valid scores. All six active endpoints pass their applicable
independent/public checks. Active judge totals range 18–20/20; these are opinions, not a model ranking.
Git author discovery still reports `Author identity unknown`; no identity was invented or configured.

Fresh-context preliminary audit found verifier gaps, corrected before final assessment: canonical
start inventories are independently reconstructed; edit deltas, duplicated candidate/grader/task/
rubric bindings are recomputed; packet submitted-file text/diffs and public manifests are bound to
their exact endpoint; native and recovered scores are re-derived from the first valid retained CLI
answer. Terminal failed attempts have status-specific requirements and accounting, including the
retained zero-prompt judge initialization failure. New controls reject forged start/build changes,
wrong packet candidates/endpoints and schema-valid invented native scores, and accept a sealed
synthetic setup failure only as infrastructure failure. These were verifier counterexamples, not
findings of alteration in the original evidence. Byte-identified source/log evidence retains its
original whitespace/CRLF via work-local `.gitattributes`; authored files receive whitespace checks.

### Qualification limits and handoff

Solver egress is **detective-only**, not enforced offline; graders are namespace-offline. Model
reasoning effort is verified at config/session boundaries, not inside providers. Native pending
request/reject and controller stop behavior were exercised without model prompts, but actual
tool-question fallback, automatic title/compaction and step-limit exhaustion remain unexercised.
Sanitized exports redact text: the daily-memory adapter must use qualified eligible-session text
capture rather than distill markers. Native log replay completeness, exact HTTP requests, full live
CPU/energy and actual Copilot billing remain unavailable. First Luna/G01 lacks the later adapter-
source-hash field; other recorded source versions are archived exactly. These limits prevent a
claim that every prior gate or source-acquisition prerequisite is closed. Next scope: close needed
runtime gaps and deliver the reversible daily capture/distill/store/retrieve adapter, then the
operator-held-out authoring and 27-run calibration progression.

# Assessment

## Verdict

**accomplished** — independent outcome review completed on 2026-12-02 after explicitly loading
`asta-assistant-review-work`.

## Reasoning

The artifacts support the scoped enabling-runtime goal: stock CLI/private-service sandbox execution,
canonical source starts, fresh native state, requested model/variant pins, candidate-bound offline
grading, retained checkpoints and independent blinded judgments. Read-only verification passed for
ten sealed solver endpoints, the six policy-selected active endpoints, thirty scored assessments
(eighteen active), twenty-two graded checkpoints and the preserved zero-prompt initialization failure.
All six active candidates pass their applicable checks. Schema/semantic/reference validation passed
for ten notebooks, one cost ledger and thirty scores. Saved summary metrics, outcomes, judge scores
and report rows were independently reconciled against retained artifacts; local documentation links,
all 862 JSON files and `git diff --check` passed. Grader logs confirm the repaired easy packages run
both the 56 JsonWriter tests and 23 JavaTime tests. All thirty judge runtime snapshots show empty
initial state, requested helper pins and zero observed tool calls.

Execution deviations are explicit and supported: the operator-approved entire affected easy-task
block replaces the defective v1 packages without pooling; unchanged hard endpoints remain active.
Original answers, unnecessary repairs, historical endpoints and costs remain available. The ledger
includes thirty initial judge rounds, eighteen repair rounds, four continuations and the failed
initialization. Config/session reasoning-effort evidence, detective-only solver egress, unexercised
interaction/title/compaction/step-exhaustion subgates, incomplete resource/billing observability and
the first Luna adapter-hash gap retain their stated limits. Acceptance establishes enabling runtime
qualification, not complete source-acquisition readiness, learning efficacy or model superiority.

### Preliminary audit history and closure

1. **Task/edit provenance was trusted.** Closed: canonical starts are reconstructed, edit deltas and
   allowed paths recomputed, and candidate/task/package/grader/rubric identities reconciled. The
   retained controls exercise forged starts and unauthorized POM edits through the episode verifier;
   an independently repeated forged-start counterexample is now rejected.
2. **Packets were not bound to endpoints/candidates.** Closed: endpoint identities, public manifests,
   submitted-file sets, complete source text and diffs are checked. Independently repeated wrong-
   endpoint and wrong-candidate counterexamples are rejected.
3. **Native scores lacked answer provenance.** Closed: native scores must equal the first valid
   retained CLI answer, matching the recovery policy. An independently repeated schema-valid
   invented score is rejected.
4. **Terminal setup failures were not reportable.** Closed: status-specific failure verification,
   sealed failure publication, failed-attempt accounting and report inventory are implemented. The
   preserved initialization failure verifies as unqualified infrastructure failure; the retained
   synthetic sealed-setup control exercises the same classification.

These initial findings concerned verifier behavior, not observed alteration of experimental evidence.
This final review used read-only evidence checks and temporary canonical reconstruction; it issued
no model, solver, judge or build calls and changed only this README's status and Assessment.

## Recommended next status

**done**. No blocking finding remains within this work item's scoped acceptance.

# Review Feedback

Fresh-context plan review: **pending-plan**. Explicitly loaded
`asta-assistant-review-plan` and applied its six checks. Concreteness, tool fit, scope and
realism pass at plan level, including the operator-confirmed model allowance and explicit
runtime-blocker outcomes. Dependencies and artifact locations need the following corrections:

- **Steps 1–8 — Artifacts/dependencies:** The path convention says unqualified paths are
  project-root paths, but `tasks.py`, `runtime.py`, `qualify.py`, `tasks/manifest.json`,
  `judging.md`, `data/...` and `report.md` are evidently intended to live under this work
  directory; step 3 already invokes the work-directory `qualify.py`. Define these output
  paths consistently as work-directory-relative (keeping prior-work inputs project-root-relative),
  or fully qualify them. Specify the episode/checkpoint/event/export/grader and blinded
  packet/judge-result directory layout for steps 4–6, including the evaluator-only mapping.
  Map the resulting receipts to the linked readiness gates' named closure artifacts
  (`constellation.json`, `task-bundles.json`, `evaluator-controls.json`,
  `budget-attestation.json`, `smoke.json`, `trace-reconciliation.json`), or explicitly document
  their replacement paths and bindings. The current plan names different files or directories
  for some of these and no destination for several primary evidence products.
- **Steps 4–6 — Dependencies:** Step 4 requires an actual source-smoke continuation/step-reset
  demonstration before step 5 freezes the judge protocol, although step 5 explicitly requires
  freezing before solver calls. Separate step 4's implementation/local controls from its live
  demonstration and explicitly schedule all live solver calls, including the original N smoke
  endpoint used by that demonstration, after the step-5 freeze and required preflight/grader/
  budget controls. Keep the continuation outside the judged N endpoint as already specified.

The proposed fresh Bubblewrap/private-service view, offline candidate-bound graders,
independent blinded tool-free judges and retained failure reports are appropriate. Review
used on-disk inputs only; no paid workload or runtime discovery was executed.

# Review Notes

Attempt 2: **ready**. Re-reviewed all eight steps against the six checks in
`asta-assistant-review-plan`: concreteness, tool fit, dependencies, artifacts, scope and
realism all pass at plan level. Both prior issues are closed: output roots, episode/judge
layouts and canonical gate receipts are explicit; step 4 is implementation/local controls
only, with live solver/judge work and continuation deferred until the protocol freeze,
controls and budget prerequisites. Step 6 bounds continuation within the remaining episode
envelope and preserves the original N endpoint for judging. Fresh sandbox/private state,
offline independent grading, blinded tool-free independent judges and honest failure/coverage
reporting remain explicit. Prior feedback above is retained as review history. This approval
authorizes implementation under the plan; it does not attest runtime qualification results.
No executions or other-file edits were performed during this re-review.

# Fresh-context outcome assessment — experimental-baseline-design

Date: 2026-12-01. Reviewer: fresh-context OpenCode agent, explicitly loaded
`asta-assistant-review-work`. This is an independent-context **agent assessment**, not an external
third-party outcome review. The earlier third-party plan approval does not assess these deliverables.

## Verdict: partial — targeted design correction required

The work substantially answers the Goal: it delivers an explicit experimental protocol, controlled
and ecological comparators, matched-source representation treatments, acquisition-aware sampling,
task/delay schedules, analysis and failure policies, resource accounting, schemas, synthetic checks
and an actionable implementation handoff. Its restraint about scientific and runtime readiness is
appropriate. However, the evidence contracts still admit materially incomplete/contradictory records,
the sampling selector is not uniquely specified, and the saved validation receipt does not identify
all current delivered bytes. These are design/evidence defects, not requests to implement or qualify
the future solver/evaluator runtime.

Recommended status: **pending-plan**. Root cause: **other — incomplete contract semantics and
validation closeout**. Plan a bounded correction of R1–R3, then repeat design validation and obtain
fresh outcome assessment. No new empirical run, provider discovery or Java qualification is needed
to resolve these findings.

## Material findings

### R1 — Required evidence semantics remain optional in the schemas/checks

**Locations:** `schemas/notebook.schema.json:82–159,254–321`,
`schemas/cost-ledger.schema.json:50–95`, `schemas/run-manifest.schema.json:175–239`,
`validate-artifacts.py:33–52,154–203`; compare `notebook-and-costs.md:5–21` and
`evidence-adapters.md:20–35` with README Instructions steps 7 and 9.

The schemas constrain the shape of fields that happen to be present, but do not yet define the
minimum evidence for the selected conditions or the lifecycle consistently:

- Both measurement maps accept `{}`. A physical acquisition cost event can omit requests, elapsed
  time and every other resource dimension without recording either zero or a reason for unknown.
  The ledger checker accepts this too. Thus an empty measurement map bypasses the intended
  null-plus-reason rule and cannot support the promised complete-cost record.
- A notebook with `arm="D"`, `outcome="complete"`, `bank_id=null`, `source_episodes=[]`,
  `injection=null` and `measurements={}` passes both its schema and `check_note`. No bank/document
  lineage or injected artifact is required even for a completed procedural-reuse episode.
- A run manifest with `status="failed", outcome="complete"` passes. Changing the supplied failed
  example to `status="interrupted", outcome="complete", ended_at=null,
  failure_diagnostic=null` also passes. The interrupted lifecycle has no terminal conditions, while
  failed outcomes are arbitrary nonempty strings. This weakens terminal failure publication and
  allows contradictory outcome denominators. These cases are distinct from an intentionally
  unfinished `running` record, which may legitimately survive an abrupt kill.

These are confirmed in-memory schema/checker counterexamples, not inferred runtime vulnerabilities.
F2's successful meta-schema/instance tests remain real, but they demonstrate conformance to a weaker
contract than the README's evidence-standard acceptance requires. The current positive instances
exercise only a failed N episode; they do not exercise successful R/D lineage or a successful run.

**Required correction:** Define a minimum required measurement inventory (or a typed, required
measurement-receipt reference) with zero/unknown/not-applicable semantics; define treatment-dependent
bank/source/injection evidence and explicit pre-injection failure exceptions; and specify consistent
running/passed/failed/interrupted states, outcome categories and terminal diagnostic rules. Bind
these requirements to the schema or a named semantic validator rather than untyped optional raw
artifact references. Add synthetic successful and failed positive cases plus rejection cases for
the omissions/contradictions above. This is contract/checker work only; no runtime implementation
is needed. Preserve the distinction between schema conformance and actual evidence qualification.

### R2 — The deployable S selector has two incompatible hard-task tie rules

**Location:** `comparisons.md:70–78`; `data/arm-contracts.json:160–208` specifies attempts and caps
but supplies no resolving selector contract.

The general selector maximizes frozen visible checks, then agent-written reproduction checks, then
chooses the earliest attempt. The next sentence instead says that if hard compile guards tie,
earliest wins. For two hard candidates that both compile, with zero reproduction passes in attempt
1 and three in attempt 2, the first rule selects attempt 2 and the hard-task sentence selects
attempt 1. This changes selected-candidate success, the primary deployable endpoint; private oracle
coverage cannot repair it.

**Required correction:** Publish one deterministic selector, stating whether reproduction checks
participate on hard tasks, how compile failure/missing or errored checks rank, and which recorded
check results are compared. Specify whether selection reuses recorded checks or re-executes them,
and where any selection execution time/cost is charged under the declared allowances. Add a small
synthetic selector decision table, including the conflicting case above, all-failed candidates and
ties. A runtime selector need not be implemented in this work item.

### R3 — Saved validation receipt is stale and check-only does not detect it

**Locations:** `data/design-validation.json:115`, `inputs-and-decisions.md`,
`validate-artifacts.py:213–225`; README Results calls the saved hashes authoritative after final
validation.

Direct SHA-256 comparison of all 31 receipt-listed deliverables found one mismatch:

```text
inputs-and-decisions.md
recorded: b1c0610a441b3aecd947d0f38516f3a6b3fa695093fcae3c7c0c5cd2a2c862c5
current:  e0201977bf8699725a264b0fc0379e87af50f632045d0f439e585883301b4ade
```

The permitted check-only command still passes: it calculates fresh hashes but never compares them
to the saved receipt. Consequently the saved evidence is not a byte-accurate receipt for the whole
delivered design. There is also a benign link-count difference (saved 69, current 98 before this
review), consistent with README closeout being excluded from receipt hashing; that is not itself
a design blocker.

**Required correction:** After all intended design edits, regenerate the design-validation receipt
and verify its listed hashes against disk. Provide an explicit read-only receipt-freshness check
or document a separate exact hash-verification command; distinguish revalidating current content
from checking an existing receipt. Continue excluding mutable review/README closeout files if that
is the declared policy. Do not repair this by discarding identities or treating drift as validated.

## What checks out

### Completeness, staging and concrete contracts

All named delivered protocol/contract/schema/validator artifacts exist. The review read the README
Goal/Instructions/Results, all delivered Markdown protocols, JSON contracts, all three schemas and
examples, collector/materializer/validator source and saved evidence. Supporting spot checks included
the current project hypotheses, third-party plan review, Java selection/task streams and E1–E8 source
definitions. The captured OpenAPI was inspected from disk for configuration, export, context and log
routes; no discovery was rerun.

The arms are meaningfully distinct: P is ecological, N is a declared controlled derivative rather
than falsely unchanged daily OpenCode, R/D share selected source identity, and S pays a declared
acquisition-aware allowance. Lexical retrieval avoids an undeclared embedding service. Source
failures stay in the bank and costs, D construction/fallback is bounded, and frozen-probe feedback
does not feed adaptation. Fixed-bank delayed access is correctly distinguished from closed-loop
learning or autonomous memory aging. Positive/null/harmful results remain recipient-specific.

The exact development roster and pins preserve G05/G06 and three Jackson transfer roles; J03 is
excluded rather than silently replaced. Fillers and VEK starts are openly unbuilt packaging outputs.
VEK core proof-plus-behavior claims are scoped separately from wrapper/controller proof debts;
optimization requires correctness before timing. No new proof applicability or Java qualification
claim was evaluated in this review.

### Budget and schedule arithmetic

| Quantity | Recomputed allowance | Assessment |
| --- | --- | --- |
| Source acquisition per bank | 4 × 20 = 80 requests/minutes | Consistent |
| D construction per bank | 4 × 2 = 8 requests/minutes | Consistent |
| Five-task N/R/D evaluation | 5 × 20 = 100 per arm | Consistent |
| Deployment N / R / D | 100 / 180 / 188 | Consistent, separate counterfactual accounts |
| Deployment S | 5 × 2 × 19 = 190 | Consistent, declared slack of 2 versus D |
| Physical study per bank | 80 + 8 + 300 + 190 + 10 fillers = 588 | Consistent; acquisition charged once |
| Six-bank stratum | 3528 requests/minutes = 58.8 hours | Consistent, excludes grading/qualification |
| Java N-only calibration | 18 presentations × 3 + G08 × 3 = 57 | 1140 requests / 19 hours |
| Additional VEK calibration | 2 × 3 = 6 episodes | 120 requests / 2 hours |

The one operational G01 run is explicitly additional to calibration. The schedule provides six
versioned blocks with alternating source/future orders and rotating arms, a bank freeze and two
named intervening tasks. Three/six-bank selection is fixed from N-only variability, not treatment
significance. These allowance ceilings do not purport to be equal realized tokens/compute/dollars.
Separate provider <USD 100/day and AWS ≤USD 30/day targets, unknown-budget pauses, serial local
execution and full study versus deployment accounts are appropriate.

### Readiness and claims

F1, T1, TRACE, PACKAGE, EVALUATOR, BUDGET, DIFFICULTY, BANK and FINAL remain open, with owners and
closure evidence. Runtime isolation, provider-broker feasibility, resolved runtime configuration,
independent final custody, empirical difficulty and optimization measurement are not asserted as
completed. These are expected later implementation/calibration debts, not reasons by themselves to
fail this design execution. F2 is closed only for design-schema conformance; R1 concerns adequacy
of that contract, not whether jsonschema actually ran.

Failure denominators, helped/harmed cases, finite-roster limitations, conditional block resampling,
final one-shot batch and exposure reclassification are coherent. The two repositories are not
presented as population-level transfer evidence. Later RL/routing/world-model/recursion mechanisms
have entry criteria rather than implicit authorization.

## Verification and evidence limits

Executed read-only:

```sh
uv run --with 'jsonschema==4.26.0' python work/experimental-baseline-design/validate-artifacts.py --check-only
git status --short
git diff -- project.md
git diff --stat
git diff --check
```

The supplied validator passed structural checks, all three Draft 2020-12 meta-schema/positive/
negative-version checks and six rejection controls. `git diff --check` passed. Untracked delivered
files are visible in status but are not included in ordinary `git diff --stat`. Additional read-only
Python snippets compared the saved hashes and applied the exact R1 mutations above in memory using
jsonschema 4.26.0 and `runpy.run_path` to access `check_note`/`check_ledger`; no mutated fixture was
written. An initial unqualified `python` command failed because that executable is absent outside
uv; subsequent disk-only inspection used `python3`, and schema probes used the allowed pinned uv
environment.

The six supplied rejection controls are meaningful examples of the named integrity failures, but
not exhaustive property verification. In particular, rejecting a candidate-free PASS does not
establish stale-latest detection or exact compile/proof closure. The validator's H/A/E coverage check
establishes ID/path coverage, not scientific adequacy of the mappings. Its schedule checks establish
the specified set/dependency/delay constraints, not runtime enforcement.

The input register contains 28 hashed inputs; its immutable-input checks passed. Saved CLI/help,
configuration observations and local OpenAPI support the installed-interface claims and the honest
F1 gap. The urllib 403 results are preserved. The claim that webfetch supplied readable official
documentation has no archived response bytes here and cannot be independently replayed from this
on-disk evidence; the work accurately disclaims a new documentation archive. Interpreter discovery
and the server restart are summarized records, not independently captured raw transcripts. These
limitations do not substitute for the later frozen-runtime/control receipts.

## Plan adherence and bounded follow-up observations

The nine-step artifact structure and selected progression were followed substantially. Reduced
Jackson coverage, lexical retrieval, discovery/configuration limitations, isolated-validator use and
documentation-archive shortfalls are disclosed. The project diff links the design and refines open
decisions without approving new experimental work. There is no on-disk experimental outcome claim
requiring solver workload reproduction.

Before a later protocol freeze, also remove minor avoidable ambiguity: define source-record field
serialization/order and empty-token Jaccard behavior; state task-major versus arm-major expansion
of each schedule block; reconcile the protocol's one-presentation-per-family wording with the
two-stratum schedule; and clarify that H2's selected coverage is its explicit-store comparator/
recipient-effect questions, not a selected adaptive-model-memory test. The one-request practical
saving criterion should be justified or calibrated as promised. Gate closure paths such as
`data/controls.json` should be explicitly rooted in their future milestone work directories rather
than relying on context despite the protocol's project-root JSON-path convention. These are bounded
clarifications, not additional mechanism or runtime implementation requests.

Only this review and the README Assessment/status were written by this reviewer. Plan and Results
were preserved. No artifact fixes, provider workloads, discovery reruns, Java qualifications,
configuration changes, commits/index operations or further delegation were performed.

## Follow-up outcome assessment — 2026-12-01

### Verdict: accomplished — design complete

The bounded R1–R3 corrections satisfy the recorded correction contract and close all three material
findings. No material blocker remains for **experimental-foundation design completion**. Recommended
status: **done**. This follow-up supersedes the earlier partial verdict; the original review and its
counterexamples above remain unchanged as the historical record.

This remains a fresh-context agent assessment, **not an external third-party outcome review**.
It accepts the design and handoff, not runtime isolation, instrumentation completeness, evaluator
adequacy in operation, measured difficulty, learning efficacy or optimization gains.

### Independent closure checks

| Finding | Evidence inspected and independently checked | Disposition |
| --- | --- | --- |
| R1: incomplete measurement/treatment/lifecycle contracts | Actual schemas, materializer, validator, nine synthetic instances and notebook/lifecycle prose; additional in-memory omission, lineage, representation and lifecycle probes | **Closed for design** |
| R2: contradictory S selection rules | `comparisons.md:79–97`, S's machine contract, `data/selector-cases.json`, validator decision-table check; all four expected decisions independently recomputed | **Closed for design** |
| R3: stale validation evidence | Check-only entry point verifies saved inventory/hash equality before further validation; direct equality check of all 38 listed artifacts; in-memory hash, missing-file and extra-file mutations rejected | **Closed** |

**R1:** Both notebook and physical-cost-event measurement inventories now require all 14 named
dimensions with fixed units. Unknown values require nonempty reasons; measured zero is accepted.
Individually deleting each metric, substituting a wrong unit, using a negative value, or making a
null value reasonless is rejected. This covers omission of one dimension as well as an empty map.

For both R and D, injected/submitted episodes require a nonempty bank ID, at least one source
episode and a structured injected-artifact receipt. Their representation labels are fixed separately.
Deleting each lineage component independently, using an empty bank ID, or substituting a wrong
representation is rejected. A genuinely non-complete setup case without injected memory is accepted;
marking that setup case complete is rejected. N/S cannot carry the injected-memory lineage used by
R/D. These constraints close the original completed-D counterexample without banning setup failures.

The run schema now constrains running/passed/failed/interrupted consistently. An exhaustive in-memory
cross-product of those four statuses with null, all declared outcomes and an invented outcome matched
the intended acceptance matrix. Additional probes reject missing terminal end times/diagnostics,
failure diagnostics on PASS and a candidate-free PASS. The supplied positive fixtures cover all four
run states. These remain evidence-format checks; checking actual referenced bytes and adjudication
still belongs to the explicitly gated runtime adapters.

**R2:** There is one rule: compile-valid first, then recorded frozen-visible-check pass count,
then earliest attempt. Agent-authored test counts never rank candidates. Missing/error compile
receipts are invalid, missing/error/timeout visible checks are not passes, compile-invalid pass
counts are zero, and all-invalid selection is earliest with a failed endpoint. Candidate-bound
immutable receipts, no selection reruns/model calls, and selection bookkeeping inside the S total
38-minute cap resolve both information and accounting questions. The original hard-task conflict
now unambiguously selects attempt 1. Independent recomputation also confirms all-invalid ties,
compile priority and visible-check ranking. The deployment arithmetic remains D188 versus S190;
bookkeeping shortens the second attempt rather than increasing that allowance.

**R3:** The pinned check-only command passed with `receipt_freshness="verified"`. The receipt
contains 38 artifact identities, including the formerly stale `inputs-and-decisions.md`; each matches
disk. In-memory changes to a listed hash, removal of a listed entry and addition of an unexpected
entry each raise rejection. The check-only path performs this comparison before revalidation and
has no receipt/gate write path. Receipt generation versus verification and exclusions for mutable
README/review closeout files are now documented in `protocol.md:59–73`.

### Verification performed

Re-read the updated README correction contract/Results, protocol/comparison/task/analysis/notebook
documents, input decisions, isolation/baseline/adapter/handoff documents, all schemas and examples,
arm/readiness/selector contracts, and the complete materializer and validator. Generated JSON
contracts were also compared to the materializer in memory: all **21 outputs** matched disk after
accounting for the validator's documented F2 transition from open to closed-for-design. The write
function was replaced with an in-memory collector before invoking materialization; no artifact was
regenerated on disk.

Executed:

```sh
uv run --with 'jsonschema==4.26.0' python work/experimental-baseline-design/validate-artifacts.py --check-only
git status --short
git diff --check
```

The pinned validator accepted all three Draft 2020-12 meta-schemas and **nine positive instances**,
rejected **12 negative-control categories**, and checked **four selector cases**. Its inventory
included 25 non-receipt JSON files and 32 task entries. Additional read-only pinned-uv Python probes
using `Draft202012Validator` and `runpy.run_path` produced **186 expected schema rejections**,
**18 expected acceptances**, **three receipt-drift rejections**, **38 verified artifact hashes**,
**21 matched materializer outputs**, and **four independently recomputed selector decisions**.
`git diff --check` passed. No adversarial fixture or generated artifact was written.

### Scope and remaining readiness debts

The minor clarifications requested by the first review are present: source JSON serialization and
event order, empty-token Jaccard score zero, D's source input matched to bounded R input, task-major
arm expansion, separate independent easy/hard banks, scoped H2 comparator/recipient questions,
calibration of the provisional practical-cost threshold, and project-root future gate closure paths.
These changes preserve the original staging, budget arithmetic and finite-roster limitations.

F1, T1, TRACE, PACKAGE, EVALUATOR, BUDGET, DIFFICULTY, BANK, FINAL, VEK and OPT remain appropriately
open for their blocked runtime stages/claims; J03/PIT remain excluded or separately curated supply.
F2 closes design-schema conformance only. The original documentation-archive and summarized-discovery
evidence limitations remain; this follow-up did not rerun discovery or add external evidence.
The next executable milestone still requires separate approval and qualification.

Only this appended follow-up and README Assessment/status were changed. The original review, plan
and Results were preserved. No provider workload, runtime implementation, environment/configuration
change, discovery rerun, Java qualification, commit/index operation or delegation was performed.

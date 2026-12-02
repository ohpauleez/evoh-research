# pilot-v2 tasks, calibration and execution

## Identity and acquisition

Keep the canonical Gson/Jackson pins, source recipes, overlays, commands and allowed-edit inventories
in [the roster](data/task-roster.json). Source G01–G04; near transfer G05/G06; cross-repository transfer
J01/J02/J04. J03 is excluded; J04 is not a composition probe. Export pins, retained scaffold/build-only
profile, hard recipe where selected, fault overlay and current-task visible-check extraction outside
solver mounts. No repaired artifacts, full calibration exports, private tests or Git history in the
task. Source starts are independent of prior success. Preserve source/classpath and candidate identity.
Agent-test zero tests, compile errors, tool failures and semantic assertion failures are distinct.

## Smoke: operational envelope, not cap estimation

After path/runtime/grader/budget controls, run G01 easy, G08 easy and G04-hard at a maximum 45 wall
minutes with the documented 256-primary-step soft guard. No final/future instances. Qualify fresh
server **and database**, helper routing, subagent/question denial, remaining-ask handling and private
temporary files. Verify primary step events and aggregate per-model usage separately. Unfiltered
stats over a demonstrated empty private episode store avoid time-filter assumptions, but do not
automatically establish helper/retry/request coverage. No request-admission experiment is required.
Smoke chooses a provisional stratum and feasible measurement mode; it does not fix comparative C/W.
A separate non-scored source-session control exercises S resume/step-reset and the fixed prompt;
keep it inside the smoke wall envelope where possible, otherwise log a distinct bounded qualification
run. It is not a calibration/bank episode and never changes the saved N smoke endpoint.

## Holdout authoring is a real critical-path task

Before future calibration, author five sibling instances in the chosen stratum, with canonical starts,
public contracts/briefs, grader, and private correct/intended-fault/preserving control candidates. Hard
siblings need symptom-only briefs and the approved module-wide recipe. Author/evaluator runs of the
private controls are allowed; those bytes and outcomes never enter solver prompts or source memory.
Seal manifests with grader/control hashes and record operator no-exposure/construction exclusion.
The FINAL-EVALUATOR gate checks the private qualification evidence before confirmation; it is not
inherited from G01's smoke grader. If authoring exposes a need to change stratum/contracts, version
that choice before calibration rather than silently changing the held-out mix.

## All 27 N calibration episodes set the limits

Three replicates of each of four source and five future tasks, **one stratum**, at 45 wall minutes and
256 primary steps. Include every failed/censored run. Save completed edit/tool checkpoints and final
submission, with monotonic time, primary-step count and candidate hashes. After the agent stops,
grade only the candidate selected at each candidate cap pair, plus the full endpoint; deduplicate
identical hashes. Grid: wall 15/30/45 minutes and primary steps 20/40/80/128/256. At most 16 distinct
grid/full endpoint evaluations per run; each check remains bounded and logged. Offline evaluator
time is separate from the agent's wall clock and included in study cost.

The selector uses the **latest** completed checkpoint eligible at the cap, or an earlier actual
submission if the agent already stopped—not the first hidden-correct checkpoint. For step projections
use checkpoints before the prospective final model step, because OpenCode removes tools on that
step. Select lexicographically by wall then steps the smallest pair preserving every full-envelope
solved episode. No full-envelope solve or a future-task floor means diagnose before choosing limits.
Failures stay in all denominators and censoring counts. This conservative operating rule is not a
power or future-success guarantee. `pilot_rules.freeze_limits` makes it executable on 27 receipts.

Fresh comparative N runs are still required: a changed soft step limit can change behavior and the
cap-selection dataset is development evidence. Projections are not measured lower-limit runs. If
qualification changes tool/model policy, repeat/version affected calibration; a smaller comparative
budget alone does not require recollecting the twelve source acquisitions. Banks explicitly record
their longer acquisition envelope, while every R/D arm gets identical source records and failed
attempts. Do not mix easy/hard acquisitions or cherry-pick successful sources.

## Development comparison and observer policy

Three four-record banks; freeze documents/retrieval after calibration and LIMITS. For each bank run
five future roles task-major in the block's arm order. Orders rotate only to limit temporal/provider
drift; three rotations are not a complete Latin square. No fillers or automatic six-bank expansion.
New budgets, stratum, models or policies get new protocol/config IDs and separately reported results.

**Remove the unspecified external early-stop rule.** All arms use explicit session-idle submission or
their applicable cap. The stock agent may run public visible checks itself. A separate observer never
runs Maven in the live workspace or stops the agent because a test passed. Offline evaluation copies
each selected checkpoint into its own clean directory, serializes checks, and binds receipts to that
hash. For easy tasks report submitted-candidate time/steps per independent completion. Earliest
assessed visible-pass checkpoint is a diagnostic only, never a deployable selector or claimed exact
time-to-first-correct value when intermediate checkpoints were not assessed.

S saves its first submission and, if the total 2W/2L allowance has room, sends exactly the frozen
verify-and-revise prompt once in the **same session** with no private grading feedback. A new user
message resets the per-agent L-step guard. Track both rounds and the total observed primary steps;
helpers, retries and compaction are separately counted costs. A wall watchdog spans both rounds and
client restart/continuation overhead. If the first round consumes the total allowance or fails
unrecoverably, record the skipped continuation and why. Grade the final/last completed candidate,
not the better of first and final. A valid S run may regress after review; report that directly.

## Retrieval diagnostics, daily use and confirmation

Use [the exact per-stratum mappings](data/retrieval-mapping.json). Easy G05/G06 oracle mappings
equal ordinary retrieval, so skip those redundant interventions; hard G05 differs and is informative.
Report J02 as weak generic-word overlap, and J04's narrow ranking margin, without post-hoc exclusion.
Keep mismatch, G07 absent/stale/corrected and reset diagnostics within the declared 12-episode bound.
Source briefs and the stop-word list are development-tuned; final mappings are recorded privately
under the frozen policy and bound into the holdout, never used to retune it.

Deliver the memory tool specified in [daily-memory-tool.md](daily-memory-tool.md), then demonstrate
one normal daily task and three opt-in memory-assisted uses with reversal. P/ecological logs include
actual models/persistence/help and remain separate. Renew operator holdout confirmation and private
grader qualification before one fixed three-bank final batch; withhold results until the batch ends.

VEK T01/T02 and OPT03/04 remain separate qualification/calibration tracks. Core proof-plus-behavior
scope, wrapper/controller debts, historical controls, OPT01/02 fixture-only and OPT05 reserve policies
remain unchanged. They do not enlarge the reuse sample or block the first prototype smoke.

# pilot-v2 comparisons and memory contract

## Arms and budgets

| Arm | Treatment | Allowance after 27-run calibration freeze |
| --- | --- | --- |
| N | Sandboxed stock OpenCode, pinned recipient, build agent, no cross-task memory | L primary-step soft limit plus W wall minutes, or W wall-only |
| R | N plus a bounded episodic record | Same L/W |
| D | N plus a procedural document made from the identical selected R input | Same L/W; construction separately logged |
| S | N plus exactly one fixed verify-and-revise continuation when budget remains | Total observed 2L/2W envelope; one session, two rounds at most |
| P | Actual daily ecological use, later opt-in procedural memory | Actual workflow/costs, never pooled with task episodes |

L/W remain **unassigned until all N calibration runs are assessed**; smoke chooses a provisional
stratum and validates operation. Primary steps are not provider requests; helpers/total stats are
separate usage. N/R/D stop on session-idle submission or cap, not an unspecified external visible-pass
observer. At a cap export the last completed checkpoint and terminate the process group. Grading
uses exactly those bytes, with cap exhaustion recorded even when the candidate passes.

S saves its first submission, then sends exactly this prompt once if total budget remains:

> Re-verify your submitted candidate against the original task brief. Look for missed cases and
> regressions, run the supplied checks where useful, and revise if needed. Do not request private
> grader feedback or cross-task experience. Then submit your final candidate.

Resume the same private session/model. OpenCode resets its per-agent step allowance on new input;
record both rounds, observed total primary steps, wall time and prompt hash. No private evaluation
is shown between rounds, even if the first candidate looks correct. Grade the final/last completed
candidate, never the better of first and final. If failure or total exhaustion prevents continuation,
record the explicit skip rather than calling a longer allowance “extra inference.” Requests/steps
and actual costs include retry/title/summary/compaction overhead. A run can finish early in the second
round and S can harm correctness; both outcomes are informative.

A future best-of-k diagnostic must publish candidate selection, early-stop and execution-cost policy.
Pooled self-authored cross-tests are **not adopted** without development evidence of selection value,
frozen sandbox/runner, common test inputs, conflict/error handling and a declared budget. Oracle
coverage is never deployable selection success. S−D is no longer an acquisition-amortized comparison;
it asks whether fixed task-local re-verification is competitive with explicit reuse. Report actual
consumption, not equality of used compute, tokens, energy or dollars.

## Bounded source record — fixes B1

One record per predesignated source calibration episode, including failures. Normalize public brief,
actions, observations, agent patch and visible verification into strings in raw event order. Include
the independently assessed **development outcome category**, not private grader diagnostics. No final
task/answer bytes or research authoring trace enter the record. Identity/outcome are never truncated.

[memory_contract.py](memory_contract.py) implements the exact deterministic `pilot-memory-v1` envelope.
It emits valid canonical UTF-8 JSON, at most **8192 bytes including metadata, escaping and newline**.
Mandatory record/task/pin/presentation/raw-trace identity is limited to 256 bytes per field; outcome
to 64. Oversized mandatory metadata is rejected rather than silently shortened. A source-record hash
binds the full normalized input. Each text field has content, original hash/byte size, retained size
and explicit complete/truncated/omitted status.

Encoded JSON-string text budgets are: brief512, patch3072, visible-verification1024, actions768,
observations1536. Patch is complete if it fits; otherwise retain complete unified-diff hunks labelled
**excerpt, not an applicable full patch**, or `omitted-oversize`. No clipped patch is called complete.
Actions/observations use their tails; brief/verification use prefixes. A truncation marker is inside
the budget. If metadata/escaping make the whole envelope too large, shrink observations, actions,
brief then verification; preserve outcome/identity and reserved patch content. If still unfit, reject.
Raw source remains archived but is not separately accessible to D. D receives **exactly R's bounded
input bytes**, and its output is separately capped at8192 with explicit truncation status. These
choices protect outcome/fix availability, not a guarantee every large patch fits or transfers well.
Unused per-field budgets are not redistributed. The model sees the canonical envelope's provenance
metadata; a shorter rendered view would be a new representation with its own injected-byte hash.
Export patches evaluator-side in Git diff format (for source-only trees, `git diff --no-index
--no-ext-diff --no-textconv --binary BASE CANDIDATE` over approved inventories). Record any path
normalization receipt. Oversized non-Git multi-file input is omitted rather than mixing file headers.

Generate D with the pinned recipient, one generation invocation and at most one retry within five
total wall minutes per record. These are invocations, not claimed HTTP-request admissions; record
all actual helper/retry usage and unknown request counts. The cap is operational, not evidence of
construction sufficiency. Prompt:
“Using only this source episode, write a reusable procedure: applicability and limits; localization;
causal reasoning with uncertainties; repair steps; verification and counterexamples. Distinguish
observed success/failure from advice. Respect omitted/excerpted evidence. Do not invent results,
consult hidden feedback or solve another task. Maximum8192 UTF-8 bytes.” Log inputs/outputs/failures.
On construction failure attach the frozen literal `No procedural document available for this source episode.`
with failed-construction provenance. Do not replace source failures with successful uncharged attempts.

## Brief-focused retrieval — fixes B2

Use the helper's brief-to-brief BM25, k1=1.2/b=0.75, unique query terms and frozen stop-word list in
[memory-policy.json](data/memory-policy.json). Source outcome, record size, actions and tool output
cannot influence ranking. Rank by descending unrounded score then lexicographic record ID. Empty
query/all-zero scores produce **no-match**, no attachment and an explicit recorded no-match state;
do not silently substitute arbitrary advice. R and D share the same selected source ID/no-match.
Log every score, normalized query and policy/bank identity. BM25 scores are not probabilities.

The contract checks use a synthetic ≥28KB observation, escaped/multibyte content, oversized patch
hunks, mandatory-field tampering, stop-word-only queries and outcome/tool-length perturbations.
They demonstrate mechanical preservation and ranking invariance, not semantic retrieval efficacy.
The [published mapping](data/retrieval-mapping.json) is fixed across banks with identical briefs.
Easy: G05→G01, G06→G03, J01/J02→G02, J04→G01. Hard: G05→G04, G06→G03, J01/J02→G02, J04→G04.
Scores and all candidates are retained. The easy G05/G06 and hard G06 oracle interventions are
redundant and skipped; hard G05→G01 differs. J02 is a weak generic-word match, not silently dropped.
All four D documents are retained for final sibling/daily retrieval even if unused in development.
The stop-word list is development-tuned; record final mappings privately under the frozen policy,
without adapting that policy from them. Development diagnostics retain G03→G05 mismatch. A manually
curated mapping, if later chosen, is a new curated-access condition, not ordinary automatic retrieval.

## Later comparisons

Fixed-bank pilot results are recipient-specific explicit-memory evidence. They do not measure forgetting,
closed-loop learning, runtime RL, parametric/native-state memory or broad repository transfer. Closed-loop
accumulation has different source divergence/interference and update timing. Preserve parameters/native
states/compact context/explicit stores/harness artifacts as separate future interventions. Routing needs
fixed/supervised/bandit alternatives and measured local serving; review needs independent versus debate
controls; learned lookahead needs direct/reference execution and decision-value checks. S66 environments
are direct execution, not learned world models, and corpus/construction/judge/training costs remain logged.
Recursion separates task search, frozen artifact reuse and archive-versus-promotion policy. Background
study and interactions follow useful components and measured contention. See per-ID coverage reasons.

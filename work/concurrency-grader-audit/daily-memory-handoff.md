# Next direction: the working daily memory tool

The operator has closed capability-frontier calibration. The next deliverable is the reversible
daily capture → normalize/package → distill → store → retrieve → prepare loop specified in
[`daily-memory-tool.md`](../experimental-baseline-design/daily-memory-tool.md). No further
frontier search is required before that prototype. This audit makes the interfaces below ready
for integration; it does not claim that the real daily workflow has already run.

## Qualified interfaces

- `work/support/episode_controller.py`: direct-file native CLI capture, heartbeat, bounded pending
  interaction and wall-stop handling, native-success linger termination, and whole-episode owned
  process/signal lifecycle. Pilot, frontier, judge and baseline adapters share the implementation.
  Controller controls use inert services and transports; they incur no provider calls.
- `work/support/session_text.py`: full retained CLI assistant/tool projection with exact source
  hash and explicit prompt/coverage metadata. It excludes hidden reasoning and encrypted provider
  state. The exported record is evidence-only until the daily adapter establishes source eligibility.
- `work/support/snapshots.py`: canonical start and changed/deleted-file records with immutable blob
  hashes, safe paths and exact reconstruction. New controller checkpoints use this format; old
  full-tree checkpoints remain readable. Historical artifacts have not been deleted or migrated.
- Existing bounded representation and deterministic BM25 helpers in
  `work/experimental-baseline-design/memory_contract.py` remain the packaging/retrieval substrate.

## Prototype acceptance still required

1. Select one completed, opted-in ordinary daily session outside this research repository. Verify
   its identity, location, outcome evidence and eligibility; never sweep the host session store.
2. Capture from retained CLI text or an installed-interface-qualified full-text export. For an
   existing interactive session without a CLI transcript, qualify full-text export or decline
   capture. Sanitized export markers cannot be filled with inferred or neighboring-session text.
3. Normalize event order, exact patch/source identities and actual public verification/outcome.
   Preserve unknown or failed outcomes; success prose is not an oracle.
   Read effective terminal annotations and current grader adjudications with their lineage: an
   interrupted controller is not a proof failure, and superseded CON1-v1 false rejections must not
   become trusted failure lessons. Retain the original observation alongside its correction.
4. Package the bounded episodic record and distill the exact frozen input/prompt through the
   requested model with fresh routing and current-day allowance. Record all provider attempts,
   fallback and observed usage. This audit's zero-call tests do not establish paid integration.
5. Store immutable scoped entries, retrieve with recorded BM25 scores/ties/no-match, and prepare
   an explicit injection file consumed by a real subsequent daily session. Omitting that file
   must restore the ordinary invocation. Do not silently change global prompts or load study banks.
6. Exercise duplicate IDs, corrupted input/blob, unsupported export, unknown outcome, no-match,
   distillation failure and removal/reversal. Keep real-integration evidence separate from fixtures.

## Validity and anomaly policy

New graders need an assertion-to-contract map, structurally diverse valid controls, isolated faults
and exact-candidate identity checks. Before citing a model failure, adjudicate its assertion against
the task. Clustered failures, a configured rate reversal or judge/mechanical disagreement request
review; none automatically flips a grade. Judges can supply useful diagnostic observations even
when numeric totals saturate. See `semantics.md`, `assertion-map.json` and `anomalies.py`.

## Measured-baseline research agenda

The historical 10–14/20 band was an initial guess and remains only in the archived protocol.
Choose future usefulness/difficulty thresholds from representative measured baseline distributions,
with predeclared selection rules and fresh confirmation data. Do not retrofit a threshold to label
the finished calibration successful.

JML1 suggests an effort stratum: one successful Luna run took about 10.10 times the CLI wall time
and five times the steps of one successful Sol run; total elapsed ratio was 6.74. Sol's catalog
cost estimate was about 2.66 times Luna's, not 10–20 times for this task. This small, caching-dependent
observation informs H5 routing questions; it is not a general model-performance result, actual
Copilot billing or evidence of memory/learning benefit. Actual billing, HTTP retry counts, energy
and some setup/authoring resources remain unknown.

Before scaling to 27-run calibration, use canonical snapshots for candidate records as well as
checkpoints and materialize evaluator copies privately. The codec is qualified, but current final
candidate adapters still retain their historical full-tree layout. Preserve independent holdouts,
operator confirmation and the original readiness gates from the milestone handoff.

## Change hygiene

Use focused commits for grader/evidence, lifecycle/storage and closeout changes. Preserve unrelated
`concept.md`, root-review and tooling changes. Existing history is not rewritten. Daily-session
credentials stay outside archives, and explicit source eligibility remains a real integration gate.

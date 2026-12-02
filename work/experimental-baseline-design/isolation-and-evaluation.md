# Pilot filesystem boundary, network evidence and held-out assessment

Active protocol is pilot-v2. Mount a **fresh tmpfs at `/tmp`**, including an empty private
`/tmp/opencode`; never bind the host scratch tree. Plant a host `/tmp/opencode` canary and deny its
read through built-in read/glob/shell children and any host-service route. OpenCode's permission to
access `/tmp/opencode/*` applies only to the mounted view and is not evidence that the host path is
visible. Qualify runtime temp/tool-output access inside the fresh view. Include temp mounts, state
database identity, helper policy and non-interactive permission controls in F1a/F1b receipts.

## Minimal boundary before smoke

Bubblewrap or a container is acceptable. Put **the OpenCode service and every tool/child process**
inside the controlled filesystem view; shell-only path isolation is insufficient for built-in reads.
Mount a fresh task and state directory; audited read-only JDK/Maven/cache/OpenCode runtime; minimal
declared configuration and required credential access. Do not mount the research repository, home,
Git object stores, original archives, prior session databases, private graders/fixed code or finals.
Inventory indirect archives/shaded implementations, configuration references and host API/socket reach.
Read-only credentials remain readable by tools sharing the view; do not claim credential concealment.

Path-canary tests must deny reads of harmless planted outside-mount files through built-in tools,
shell children, symlinks/references and any accessible sibling-session service. Positive controls must
read permitted source, build and export a candidate. Record actual service PID/location/state paths,
not just launch intentions. Keep failure logs and mark the deployment unqualified on wrong location.
Existing build-only bwrap evidence is input, not full OpenCode boundary qualification.

## Three explicit network modes

1. **detective-only:** provider access retained, web/MCP/browser disabled with verified documented
   rules, offline Maven/settings/cache and trace/network audit. This is **network-audited development
   evidence**, never “enforced offline.” Command-string scans alone cannot exclude Python/Java,
   subprocess or obfuscated retrieval. Any observed forbidden retrieval invalidates comparative
   eligibility; no observed hit is not proof of no access. Record audit coverage and residual unknowns.
2. **shell-net-off:** provider-capable service plus network-disabled shell/children. Verify wrapper-shell
   support with the installed interface and a smoke check; shell registry availability alone is not
   support. Account for all other network-capable tools/services. Claim only the surface actually denied.
3. **egress-allowlist:** container/proxy allows only required provider hosts; smoke-test real provider
   transport, DNS/proxy honor and denied upstream retrieval. An allowlist is not a custom provider
   implementation; preserve built-in Copilot request shaping. Verify rather than assume proxy use.

Start detective-only smoke if stronger enforcement is not ready. Prefer a verified stronger mode for
the comparison; the operator may accept detective-only **pilot-development/confirmation** evidence
with the limitation stated. Record the chosen mode and acceptance before treatment. Do not silently
upgrade its claim to offline controlled execution. A protocol-only inference broker remains deferred
to the in-depth study. Filesystem canaries do not establish network isolation.

## Candidate-bound grading and feedback

Evaluator-side task assembly exports canonical pins/scaffold/profile/recipe/fault and removes answer
inventories. Keep current-task visible tests for easy, compile guard for hard; agent tests run through
the same frozen runner and candidate classpath. Private grader/reference sources never enter solver
mounts. Export allowlisted candidate bytes at completed tool boundaries; reject symlinks/extra files,
forbidden edits or shadow specs. Grade exactly that candidate in a separate clean workspace, bind
all logs/specs/sourcepath/classpath to its hash, and retain every started episode and its costs.

Correct candidate and a preserving alternate must pass; intended fault must fail by the expected
semantic assertion. Compile/tool/timeout/grader errors are not semantic fault detections. Preserve
targeted versus full/skipped coverage and audited build-only adaptations (publishing/ProGuard staging).
VEK retains frozen declaration/edit guards, ESC/feasibility and independent behavior, with exact
proof scope. Historical source/cache/log bytes are archived, not overwritten/deleted.

Source construction may use public observations and a post-episode **development outcome category**,
not private diagnostics. Future/final batches freeze bank clones and withhold grading feedback until
the full batch finishes. No memory/value/native-state/harness updates from a probe, including hidden
observer-side writes. Grader defects pause the whole affected matched block, not just losing candidates.

## Design-held, operator-confirmed final instances

Before future calibration designate new sibling faults under the five public future-role contracts;
store instance bytes, seeds, answers and private graders outside every solver/construction path.
Publish only sealed IDs/hashes and public contracts. The researcher operating the agents supplies a
dated confirmation of no solver exposure, no adaptive selection use and exclusion from source/doc
construction, with a path-visibility receipt. Renew immediately before one fixed three-bank final
batch. Use [the v2 confirmation schema](schemas/holdout-confirmation.schema.json). Authoring agents
that see private instances cannot become solvers or memory sources for them.

An external custodian is not required for this pilot. This is **operator-confirmed held-out evidence**,
not external independent replication. Any adaptive consultation reclassifies the instance as development;
replace it before confirmation. Current public seeds/calibration tests are development material. The
later in-depth study may restore external custody and stronger isolation; do not pool its results with
this pilot. Operator confirmation cannot cure a known leaked bank/prompt/instance.

Renewal explicitly references the initial confirmation. Initial record, renewal, final episode and
sealed manifest must have the same protocol ID; both confirmations name the same exact manifest
ID/byte hash and public-contract identities. The public sealed manifest contains only task IDs,
private-instance hashes, start-state hashes and public-contract references. The final task/start
must be a member. Chronology requires timezone-aware initial confirmation ≤ renewal ≤ batch start.
A reclassified/replaced task set requires a new designation/manifest/confirmation, not reusing an old
attestation ID. The semantic checker validates these bindings without loading private instance bytes.

Every sealed sibling entry additionally binds the actual grader ID/hash, correct/preserving/intended-
fault candidate hashes and control-evidence references (pass/pass/semantic-rejection), plus a private
final-brief retrieval-mapping receipt under the frozen retrieval policy. Qualify each private grader
before it is used; development EVALUATOR acceptance does not automatically qualify a new grader.
FINAL-EVALUATOR verifies the private controls before the final batch; missing/failed controls block
confirmation. These author/evaluator runs are not solver exposure, but must never become memory
sources or feedback for selecting a solver policy. The public manifest contains hashes, not answers.

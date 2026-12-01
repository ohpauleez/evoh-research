# Frozen stateful calibration semantics

This follow-up versions the interface; it does not rewrite the prior feasibility evidence.

## Domain and transitions

Capacity is 1–64; logical time starts at zero and never decreases. Time is nonnegative `long`.
Descriptors are uninterpreted signed integers. Pending events order by `(due, insertionSequence)`.
Sequence values are unique within an instance, issued 0 through sequenceLimit-1. Generation is
per-slot, issued 1 through generationLimit. Both positive limits are independently configurable up
to Long.MAX_VALUE. No wrap is permitted. Free generation-exhausted slots are retired; a different
usable slot may still accept work. No callback, I/O, concurrency or external exactly-once effect.

Schedule rejection precedence: invalid time, physically full, then sequence/all-free-slot exhaustion.
Every rejection preserves time, identity counters, pending descriptors and all diagnostic state.
Acceptance initializes exactly one free usable slot and preserves all other slots. Cancellation is
true iff a handle belongs to this instance and identifies a currently pending generation; all other
handles return false without mutation. Dispatch removes exactly the earliest identity, preserves
others and advances now to its due time. Empty dispatch preserves state.

The public handle has no public constructor, slot/generation accessor or serialization contract.
Owner identity is instance-scoped; handles from a different instance cannot cancel any event.
Opaque is an API property, not a cryptographic/security claim against reflection/unsafe code.
Test-only malformed-handle construction exercises future generations without adding a public API.
Public scheduling returns sealed Accepted/Rejected outcomes; dispatch returns Delivered/Empty.
No successful outcome may contain a null handle/event and no rejected outcome carries a handle.

The runner admits 0–1024 steps and horizon >= now. Invalid input is atomic. Zero steps yields
STEP_LIMIT without mutation, even when empty. For a positive budget, EMPTY precedes HORIZON,
which precedes STEP_LIMIT after a dispatched event. Horizon is inclusive. A stopped runner leaves
unprocessed pending work intact; explicit application cancellation implements cleanup.

## Behavioral observations versus diagnostics

The test adapter maps each accepted schedule to a logical event ID (its command position), retaining
separate candidate/reference handle maps. Compare result categories, now, pending logical IDs with
due/descriptor/order, cancellation truth and dispatch traces. Do not compare slot/generation layout
between implementations. Diagnostics expose copied slot state only for failure atomicity and proofs.
The sorted-list oracle uses independent monotonically assigned ticket IDs and per-resource wear
budgets for externally meaningful exhaustion, not candidate transition calls or min-scan code.

Limits make free-resource selection affect eventual exhaustion. Lowest-usable slot selection is
therefore a versioned *resource policy* for this calibration, not part of handle identity. A future
representation may change queue layout freely while preserving this resource policy, or approve a
new exhaustion contract before comparison. Tests do not silently erase observable rejection differences.

## Proof boundary and trust

`StateKernel` owns all mutable arrays in private fields. Scalar-only, specified accessors support
observation without exposing mutable storage; no package collaborator has ordinary write access.
The implementation task lane freezes wrapper/runner/reference/build and semantic obligations;
its editable-file and contract guard rejects collaborator edits or shadow `.jml` inputs.
Invariants establish same lengths, pairwise distinct long
arrays, counters within independent limits, nonnegative now, due >= now for every pending event,
positive pending generations and unique issued sequence values. Public contracts specify exact
successful transitions and complete rejection/nonmatching preservation. Loops have frames and
decreasing measures. There are no assumed facts or skipped implementations in the mandatory core.
OpenJML's patched JDK/specs, Z3 and Java array/primitive/object-reference semantics are trusted.
Collection-based observation, modern outcome wrappers, runner and retry integration are separately
tested unless a recorded proof includes them. Constructor allocation failure is outside the normal
operation guarantee; valid constructor parameters are explicit caller obligations.

## Evidence and outcomes

Each run freezes source/test/reference/configuration/runner inputs before execution, records exact
tool identities and actual mutant bytes, and writes a terminal outcome on failure. Raw attempt logs
are immutable. A previous run's success cannot qualify a current run. Verification checks a sealed
manifest without regenerating it. Status is derived from method diagnostics and nonempty test XML.
All consulted tests/mutants are development calibration data, never independent final assessment.
No claim of task difficulty, learning, arbitrary feature support or full application proof follows.
Qualification formats staged copies only and verifies current working inputs against their raw
pre-format identities. Example-obligation markers, generated active transitions, and generated bounded
lifecycle transitions are distinct coverage namespaces. Negative controls require the intended proof
method/obligation and assertion outcomes; a positive behavior-preserving control must also pass.
Shared provenance primitives are captured in each run. Candidate archives retain only changed source
overlays over one frozen baseline; historical bundles retain all original bytes with hashes.
Artifact verification is portable without live tool lookup. Live tool equivalence is an explicit
additional check using logical roles and remappable roots; raw commands retain original paths.

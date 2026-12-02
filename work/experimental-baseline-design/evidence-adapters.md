# Pilot adapters, lifecycle and historical compatibility

Reuse [shared provenance](../support/provenance.py): `sha`, atomic `write`, process-group
`bounded_process`, `check_edits`, `seal/verify_seal`, logical `tool_location` and byte-preserving archives.
Adapters own semantic acceptance. `input_paths` is tuned to current Java fixtures; a Maven adapter
must explicitly inventory actual source/generated resources/build/sourcepath/classpath, not assume
that helper is a complete repository closure. Reject symlinks/out-of-root paths before hashing.

Repository adapter validates edits, rebuilds exported candidate bytes, parses nonempty independent
completion/regression checks and retains compile/tool/timeout/grader distinctions. Optimization adds
oracle-first and input/JVM/hardware/fork timing. VEK reuses its native guard/ESC/feasibility/behavior
classifier; runner-only faults do not imply failed core proof. All require correct/intended-fault/
preserving controls and altered-source/log/stale-candidate rejection, not just status-code checking.

Pilot envelope/notebook schema **version 3** adds primary-step, continuation and runtime policy evidence to the evidence/network/limit/stop/freeze/checkpoint fields,
steps and explicit no-match, smoke/ecological and operator-holdout contracts. This is not VEK schema3:
native VEK schema2 has a separate namespace and is linked by sealed identity. Historical v1 records
stay immutable; migration needs an explicit adapter supplying new fields from actual receipts or
unknown reasons, never invented counters/exposure assurances. Do not mix protocol versions in analysis.

Publish running before setup; recoverable failure produces terminal failed/end/diagnostic; interruption
has its own category. An abrupt kill can leave running, never a fallback to an old success. The external
watchdog records that unqualified lifecycle. Store pre-format and staged source identities separately;
prove/compile actual approved bytes, preserve annotation transformation receipts. Terminal sealing is
creation-only; read-only verification never regenerates the receipt it checks.

Capture completed-tool checkpoints for smoke and cap fallback. Reconcile available session events/
projected export/stats without claiming requests equal steps. State unknown retry/title/compaction
coverage and choose wall-limited comparisons if exact requests cannot be observed. New configuration,
limits, representation or boundary produces a new version, not hidden migration or pooling.

The [baseline archive](history/baseline-v1.zip) is a byte-preserving snapshot of all original
receipt-listed files plus README/review/receipt. [Catalog hashes](history/catalog.json) identify every
member. It preserves known historical defects and the old accepted assessment, not current readiness.
The schema generator reads those explicit v1 definitions as migration inputs; validation checks archive
hash and each member before using them. Historical VEK archives retain their own formatter layouts;
portable verification and optional live-tool equivalence remain distinct. Do not delete manifest-
referenced cache/log/tool bytes before a retained verified archive contains them.

Current design receipt covers all delivered active files and history, excluding named mutable README/
outcome-review notes and itself. `--check-only` detects inventory/hash drift first, then revalidates.
Synthetic large-memory/BM25/schema/holdout/cap tests establish design mechanics, not runtime isolation,
grader adequacy, scientific validity or a learning effect. Those close only through named runtime gates.

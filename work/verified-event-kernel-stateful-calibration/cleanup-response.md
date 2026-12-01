# Cleanup review disposition

The [external review](external-cleanup-review.md) accepted the substantive gate and identified
cleanup/task-design concerns. The user approved implementing the response. No retrospective plan
review was invented; independent outcome review is recorded separately.

| Concern | Implemented response |
| --- | --- |
| Fixed-capacity histories and mixed coverage | Active and bounded-lifecycle streams each generate 200 structured histories with capacities 1–8. Lifecycle budgets vary independently. `active.*`, `lifecycle.*`, `example.*` and `scenario.*` are distinct; example markers are not called generated coverage. |
| Package-level mutation bypass | All declared kernel storage is private. Eight specified scalar accessors replace raw array reads. The implementation-lane edit/contract guard freezes collaborators, field boundaries and semantic obligations; added shadow specs and wrapper edits are rejection controls. |
| Null public outcomes and accidental identity NPE | Sealed Accepted/Rejected and Delivered/Empty outcomes; explicit identity assertions. An unknown-identity wrapper mutant fails assertions without test errors. Candidate/tool/grader errors remain distinct. |
| Runner duplication and evidence volume | Shared `work/support/provenance.py` is used by runner and verifier. One frozen baseline plus changed candidate sources/effective-input identities replaces full archived mutant trees. Superseded raw runs are compressed byte-for-byte, hashed and retained locally; no sealed bytes are edited/deleted. |
| Host-bound verification | Artifact/current-source verification does not consult the original tool paths. Live-tool verification is optional and uses logical/remappable roots. Relocation and archive round-trip controls pass; legacy successful archives remain verifiable. |
| Loose negative proof matching | Frozen expected method and obligation categories per control, plus rejection controls for wrong-method and timeout diagnostics. Solver-status UNKNOWN detection no longer mistakes a candidate filename for a solver answer. |
| Rejecting legitimate changes | Positive immutable-view and sound kernel-assertion variants must pass proof/behavior. Compiler-generated assertion bookkeeping is not mistaken for declared mutable storage. A reversed resource-index naming is not automatically classified as a semantic fault. |
| Qualification changes working files | `make qualify` formats frozen staged inputs and retains raw working-input hashes. `make format` is explicitly separate. |
| Review records | Earlier external reviews were moved into their work items, preserving the original text except a relocated link. Root `.gitignore` changes predated this work and were left alone. |

## Explicit baseline-design work

The baseline instructions now require reuse of shared evidence primitives/adapters, schema/legacy
migration policy, portable execution roots, clear failure categories and exact compiled/proved input
identity. T01 implementation versus invariant-synthesis lanes and T02 edit boundaries are specified in
[task-design.md](task-design.md). Actual unchanged-model difficulty measurement, final hidden suites,
fresh solver isolation and causal learning comparisons are future experiments, not results produced
by this cleanup. The implementation lane supplies required invariants; synthesis needs a separate
independent specification-adequacy rubric.

## Evidence preservation and independence

Raw historical commands retain original paths. New role-relative tool identities do not rewrite old
logs. `make archive-history` verifies every archived byte against its retained original and writes
a hash catalog, then excludes superseded raw directories from Git; they remain on disk. Failed and
interrupted development attempts remain failures/interrupted observations, not qualified outcomes.

The oracle is algorithmically separate, not independently authored. Fresh-context review and the
external review's reported ESC rerun strengthen inspection/reproducibility; neither makes the
reference independently authored or supplies learning-effect evidence.

## Independent cleanup review follow-up

The fresh cleanup reviewer accepted the actual proof/test/control results but identified two gaps:
the initial surface guard could miss added preconditions or removed nullable modifiers, and one older
PASS archive used a formatter receipt stored inside frozen inputs. The revised guard freezes all
declaration-level JML blocks/modifiers and signatures, with explicit domain-shrink regression cases.
Legacy receipt loading now checks the original frozen location without inventing a new receipt or
rewriting archive bytes. Negative proof matching also rejects mixed timeout/error/infeasible/skipped
outcomes rather than accepting one expected failure inside an otherwise unresolved run.

# Pre-solver review response

No solver/judge calls preceded these corrections. The original review remains unchanged.

## B1 — JVM structural boundary and preservation fixtures

The public brief now explicitly names the parsed structural links and the nested opaque-payload
boundary, and requires stable original pool indices/member suffix layout. The reference checks
typed pool links, class/super/interface indices, member and attribute names/descriptors, and strict
canonical modified-UTF decoding. It appends independent constants rather than overwriting shared
uses. Added grader fixtures corrupt `this_class` (zero and wrong tag) and the target String's UTF
link; test supplementary-character field names, pool exhaustion, custom opaque attributes and
exact suffix/Code preservation except the selected two-byte ConstantValue index. These are
explicit task requirements, not hidden representation preferences. Final offline controls and
fresh-context re-review still determine qualification.

## B2 — Concurrency boundaries and isolated faults

Added cross-thread observations from the factory and exceptional-close callbacks, an uncancelled
reserved grant spanning closure, cancellation losing after delivery, and 120 rounds of simultaneous
eight-thread closes of one lease. Concurrent-close evidence is targeted exploration, not exhaustive
schedule proof. Worker failures/timeouts are propagated to the main test. Separate controls inject
factory-under-lock, exceptional-completion-under-lock, non-atomic shared lease return (with an
explicit widened race window) and dropped post-close delivery, in addition to the starter's
cancellation-refund/normal-callback defects. Preserving controls now make equivalent executable
changes rather than merely append a newline. Public FIFO semantics distinguish reservation order
from independently scheduled callbacks.

## OpenJML qualification discovery

The reference passes ESC, but the initial full-feasibility run under default Z3 settings hit
unknown/timeouts; the initial control attempt and its exact source inputs remain retained. A
documented `--z3=mbqi,autoconf` attempt also timed out. Proof-engine configuration experiments retain
the same input domain, contracts, array capacity, arithmetic and all feasibility checks. None of
these failures counts against either model or establishes a qualified verified-programming task.
Only a completely successful frozen command may enable JML1; otherwise report a tool blocker.

The pre-solver JML contract was subsequently factored without weakening the intended-domain
guarantees: exact rejection/size/every-cell transformation remains unconditional; old validity and
old ordering imply the corresponding new validity/order. Those conditions were previously
preconditions. This broadens accepted inputs while preserving every original guarantee for the
original nonnegative ordered-interval domain. Capacity64, Long.MAX_VALUE support, safe arithmetic,
frames, ESC and **all** feasibility points remain. The original source and failed solver settings
are archived under `data/qualification-diagnostics/`. Fresh review must explicitly check this
domain-preserving reformulation before dispatch. One diagnostic with a shorter per-query timeout
reached the final split/exit points before timing out; it remains unresolved evidence, not proof.

The post-close fault control was corrected following C1: it now prematurely returns a successfully
delivered reservation when closure occurred during delayed delivery. The earlier proposed mutation
read closure before the pause and did not reliably violate the tested contract. No solver call
used either control recipe. Final qualification must show the corrected mutant fails.

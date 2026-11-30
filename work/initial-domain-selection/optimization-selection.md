# Evaluator fixtures and grounded optimization targets

Revision 2 keeps **integer top-k** and **canonical interval union** as **evaluator test cases only**. The selected optimization targets are now Gson number scanning, Jackson Base64 encoding and the harder vector-assisted UTF-8 target. Exact contracts, scores and final-input boundaries are in [data/optimization-manifest.json](data/optimization-manifest.json); bounded checks/timings and scope are in [revision2.md](revision2.md). None is a claimed discovered optimum or speedup.

## Revision-1 evaluator-fixture ranking (historical)

Scores (0–2) are relevance / semantic clarity / oracle strength / performance headroom / bounded cost. Headroom is source/algorithm reasoning only; neither kernel was optimized or compared for speed.

| Family | Scores / total | Decision and evidence |
| --- | --- | --- |
| Integer top-k | 2 / 2 / 2 / 1 / 2 = **9** | Select. Useful bounded ranking/selection primitive; heap versus full-sort reference, exact multiplicity/order; k/n, duplicate and ordering shifts expose algorithmic choices. JDK Arrays contract is D08. |
| Interval union | 2 / 2 / 2 / 1 / 2 = **9** | Select. Canonical coverage is useful for scheduling/range batching and has an independent cell-coverage oracle; overlap, nesting and skew shifts matter. This is a project contract, not an assertion that a named library already exports this API. |
| Sparse shortest paths | 2 / 2 / 2 / 1 / 1 = **8** | Reserve. Bellman–Ford provides a small oracle, but graph representation, unreachable sentinel, weight/path overflow and topology shifts add setup/oracle cost. No graph kernel or task corpus was implemented. |

Tie-breaks: oracle strength, bounded cost, then family name. The two tied selected families both satisfy the pilot count. [data/optimization-manifest.json](data/optimization-manifest.json) records bounds, seeds, descriptors and verification debt.

## OPT01 — Integer top-k

API: `PilotKernels.topK(int[] input, int k) -> int[]`. Non-null input, `0 <= n <= 1,000,000`, `0 <= k <= n`. Return a fresh ascending array containing exactly the smallest k members of the input multiset; ties are equal integer values and multiplicity matters. Preserve the original array and retain no references. Programmer violations: null raises NullPointerException; invalid bounds raise IllegalArgumentException. The candidate may change its algorithm/layout within the contract, but cannot edit its oracle or final data.

No subtraction-based comparison or floating-point/error tolerance is needed. Runtime termination is required over bounded input and evaluation timeout. The seed baseline uses a boxed max-heap, not a claimed optimal implementation. The reference clones, fully sorts via JDK Arrays, and copies the first k values. These algorithms are distinct; both depend on trusted JVM/library behavior, and independence is algorithmic, not independent authorship or proof.

Checks: empty/k=0/k=n, duplicates, all-equal, increasing/reverse input, integer extrema, k/n shifts; permutation invariance and exact input preservation. The retained counterexample `[2,2,3], k=2` rejects wrong result `[2,3]`. Candidate performance is measured only after validity; report latency, throughput, allocations and memory, separately from correctness.

## OPT02 — Interval union

API: `PilotKernels.union(long[][] intervals) -> long[][]`. Non-null input of at most 1,000,000 non-null length-two rows with `start <= end`. Empty `[x,x)` intervals contribute nothing. Return fresh rows in increasing start order with positive length, disjoint coverage and **no touching output pairs**: touching input intervals merge. The represented union must be exactly preserved, regardless of duplicates, nesting or input order. Keep all input rows unchanged. Null programmer arguments raise NullPointerException; reversed/invalid-shaped rows raise IllegalArgumentException. No endpoint subtraction/length arithmetic is used, so full long extrema remain in scope.

Seed baseline sorts copies by start and merges. Independent reference partitions the ordered endpoint space into cells and, for each positive-length cell, scans all inputs for coverage; it reconstructs contiguous covered cells. The oracle is quadratic and limited to 128 rows. It supports arbitrary long endpoints within that small-count bound, avoiding coordinate rasterization and overflow. Large inputs require independently specified boundary/metamorphic checks; small-input differential checks do not prove all large-input semantics.

Checks: empty/zero-length, touching, duplicates, nested, disjoint, long extrema; union idempotence, permutation and duplicate invariance, exact ownership/input preservation. `[0,2)` versus wrong `[0,1)` is the retained negative control. Held-out shapes include highly nested, sparse, heavily overlapping, reversed-order and extreme-endpoint cases.

## End-to-end driver and profile scope

`PilotSmoke driver` constructs 50,000 ranking values, selects 64, then unions 4,096 ranges, returning a checksum/count. This is a **representative project-authored selection/coverage pipeline**, not a production application or a measured library hotspot. JFR recorded successfully. Later E5 work can compare full-driver latency/allocations with target-level measurements; the short recording does not identify stable hotspots or demonstrate application gains. Connect a real consumer when claiming daily application benefit.

## Verification fit

Loaded the OpenJML skill and inspected its limitations before assessing applicability. Neither `openjml` nor `jbmc` is on PATH. No deductive proof was attempted or claimed.

| Critical property | Suitable narrow proof core | Current evidence / remaining assumptions |
| --- | --- | --- |
| Top-k sortedness, multiplicity, threshold selection and no input mutation | Sequential array selection/heap implementation with multiset model, frames and loop variants | Differential/metamorphic checks. Current PriorityQueue/Collections specifications need inspection or an explicit array core; null/length checks alone would be too weak. |
| Interval exact coverage and canonicality | Array scan after verified/trusted sort, endpoint-coverage invariant and ownership frames | Quadratic independent oracle on small counts, boundary/metamorphic checks. Comparator lambda and Arrays sort are external/library proof boundaries. |
| Termination, allocation/index bounds | Explicit finite-loop counts and guarded API preconditions | Bounded executable smoke, not universal proof or total-process memory guarantee. |

A future proof should establish meaningful output semantics and feasibility, not strengthen input assumptions to hide extrema or skip the implementation. No JML, assume/skipesc escapes, or verified-kernel claim was introduced. Compiler `-Xlint:all -Werror` passed for the authored smoke code.

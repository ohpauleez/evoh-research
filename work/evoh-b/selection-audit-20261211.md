# evoh-b Live Selection Audit (Step 1 / Decision E, 2026-12-11)

**Scope.** Zero-spend audit of every live selection pool recorded in `work/evoh-b/live-qual-20261209/` (2 tasks, 4 pools)
and `work/evoh-b/live-lifecycle-20261210/` (10 tasks across 6 streams, 20 pools): 12 tasks, 24 pools total (12 `r0`
and 12 `r1`), focusing on the two live regressions in `stream-f2` blocks 2 and 3.

**Summary of findings.**
1. **The two live regressions had completely different causes.**
   - **`stream-f2` block 2 (`gson-c616243d1d`, r1: chose `agg1` 0.5 over `base1`/`base2`/`agg1rep` 1.0):** **The Sol
     selector was never called.** Probe dominance eliminated all three 1.0 candidates and forced `agg1` (0.5) because of
     a single bogus Luna-generated entry-point test (`ep2`, `EvohEntry2Test`) that asserted the exact opposite of the
     hidden pass-to-pass test `TreeTypeAdaptersTest#testReadPreservesDeserializerException`.
   - **`stream-f2` block 3 (`gson-b8bc58254c`, r0 and r1: chose `base1`/`agg1` 0.0 over `base2`/`agg1rep` 0.9333):**
     Probe dominance **abstained** (correctly, since `a2r1` static and `a2r2` instance are alternative readings). The
     Sol selector saw all four candidates, recognized the static-versus-instance ambiguity, and preferred the
     instance-method extraction over the static empty-builder factory. Neither T0, probes, preservation tests, nor
     replicate agreement could separate them (base runs split 1–1 and composer replicates `agg1`/`agg1rep` split 1–1).
2. **Across all 9 live probe-dominance activations (8 on `gson-56283e3343`, 1 on `gson-c616243d1d`), Luna entry-point
   tests (`ep*`) contributed 0 unique beneficial eliminations and 1 harmful elimination of three 1.0 candidates.** Every
   beneficial dominance win on `gson-56283e3343` was already decided by Sol `#high`'s reproduction probes (`a1r*`)
   alone.
3. **Selector visibility gap (minor defect).** `fitness.md` rendered for the selector
   (`h2/selection/<tag>/candidates/<id>/fitness.md`) omits test descriptions (`render_fitness_md` is called without
   `descriptions=suite.descriptions()`), showing only opaque ids (`a2r1: fail`, `ep2: fail`), whereas editor views
   include descriptions.

---

## 1. All 24 live selection pools

Informative pools are those where at least two candidates in the pool have different graded hidden outcomes.

| Stream | Block | Task | Round | Pool (label: hidden Q) | Decider | Chosen (Q) | Best Q | Regret | Dominance removed |
|---|---|---|---:|---|---|---|---:|---:|---|
| `phase8-stream` | `block-000` | `gson-56283e3343` | `r0` | `base1`:0.0, `base2`:0.0 | dominance | `base1` (0.0) | 0.0 | 0.0 | `base2` |
| `phase8-stream` | `block-000` | `gson-56283e3343` | `r1` | `agg1`:1.0, `agg1rep`:1.0, `base1`:0.0, `base2`:0.0 | dominance + selector | `agg1rep` (1.0) | 1.0 | 0.0 | `base1`, `base2` |
| `phase8-stream` | `block-001` | `gson-2bc8b5ea5b` | `r0` | `base1`:1.0, `base2`:1.0 | selector | `base2` (1.0) | 1.0 | 0.0 | — |
| `phase8-stream` | `block-001` | `gson-2bc8b5ea5b` | `r1` | `agg1`:1.0, `agg1rep`:1.0, `agg2`:1.0, `agg2rep`:1.0, `base1`:1.0, `base2`:1.0 | selector | `agg1rep` (1.0) | 1.0 | 0.0 | — |
| `stream-f` | `block-000` | `gson-56283e3343` | `r0` | `base1`:0.0, `base2`:0.0 | selector | `base1` (0.0) | 0.0 | 0.0 | — |
| `stream-f` | `block-000` | `gson-56283e3343` | `r1` | `agg1`:1.0, `agg1rep`:1.0, `base1`:0.0, `base2`:0.0 | dominance + selector | `agg1` (1.0) | 1.0 | 0.0 | `base1`, `base2` |
| `stream-r` | `block-000` | `gson-56283e3343` | `r0` | `base1`:0.0, `base2`:0.0 | selector | `base1` (0.0) | 0.0 | 0.0 | — |
| `stream-r` | `block-000` | `gson-56283e3343` | `r1` | `agg1`:1.0, `agg1rep`:1.0, `base1`:0.0, `base2`:0.0 | dominance + selector | `agg1rep` (1.0) | 1.0 | 0.0 | `base1`, `base2` |
| `stream-f2` | `block-000` | `gson-56283e3343` | `r0` | `base1`:0.0, `base2`:0.0 | selector | `base2` (0.0) | 0.0 | 0.0 | — |
| `stream-f2` | `block-000` | `gson-56283e3343` | `r1` | `agg1`:1.0, `agg1rep`:0.0, `base1`:0.0, `base2`:0.0 | dominance | `agg1` (1.0) | 1.0 | 0.0 | `agg1rep`, `base1`, `base2` |
| `stream-f2` | `block-001` | `gson-c616243d1d` | `r0` | `base1`:1.0, `base2`:1.0 | selector | `base1` (1.0) | 1.0 | 0.0 | — |
| **`stream-f2`** | **`block-001`** | **`gson-c616243d1d`** | **`r1`** | **`agg1`:0.5, `agg1rep`:1.0, `base1`:1.0, `base2`:1.0** | **dominance** | **`agg1` (0.5)** | **1.0** | **0.5** | **`agg1rep`, `base1`, `base2`** |
| **`stream-f2`** | **`block-002`** | **`gson-b8bc58254c`** | **`r0`** | **`base1`:0.0, `base2`:0.9333** | **selector** | **`base1` (0.0)** | **0.9333** | **0.9333** | — |
| **`stream-f2`** | **`block-002`** | **`gson-b8bc58254c`** | **`r1`** | **`agg1`:0.0, `agg1rep`:0.9333, `base1`:0.0, `base2`:0.9333** | **selector** | **`agg1` (0.0)** | **0.9333** | **0.9333** | — |
| `stream-f2` | `block-003` | `gson-2bc8b5ea5b` | `r0` | `base1`:0.0, `base2`:0.0 | all ineligible (T0) | `base1` (0.0) | 0.0 | 0.0 | — |
| `stream-f2` | `block-003` | `gson-2bc8b5ea5b` | `r1` | `agg1`:1.0, `base1`:0.0, `base2`:0.0 | single T0 pass | `agg1` (1.0) | 1.0 | 0.0 | — |
| `stream-r2` | `block-000` | `gson-56283e3343` | `r0` | `base1`:1.0, `base2`:0.0 | dominance | `base1` (1.0) | 1.0 | 0.0 | `base2` |
| `stream-r2` | `block-000` | `gson-56283e3343` | `r1` | `agg1`:1.0, `agg1rep`:1.0, `base1`:1.0, `base2`:0.0 | dominance + selector | `agg1` (1.0) | 1.0 | 0.0 | `base2` |
| `stream-r2` | `block-001` | `gson-c616243d1d` | `r0` | `base1`:1.0, `base2`:1.0 | selector | `base1` (1.0) | 1.0 | 0.0 | — |
| `stream-r2` | `block-001` | `gson-c616243d1d` | `r1` | `agg1`:1.0, `agg1rep`:1.0, `base1`:1.0, `base2`:1.0 | selector | `base2` (1.0) | 1.0 | 0.0 | — |
| `stream-f4` | `block-000` | `gson-56283e3343` | `r0` | `base1`:0.0, `base2`:0.0 | selector | `base1` (0.0) | 0.0 | 0.0 | — |
| `stream-f4` | `block-000` | `gson-56283e3343` | `r1` | `agg1`:1.0, `agg1rep`:1.0, `base1`:0.0, `base2`:0.0 | dominance + selector | `agg1` (1.0) | 1.0 | 0.0 | `base1`, `base2` |
| `improver-check/stream2` | `block-000` | `gson-b8bc58254c` | `r0` | `base1`:0.9333, `base2`:0.9333 | selector | `base1` (0.9333) | 0.9333 | 0.0 | — |
| `improver-check/stream2` | `block-000` | `gson-b8bc58254c` | `r1` | `agg1`:0.9333, `agg1rep`:0.9333, `base1`:0.9333, `base2`:0.9333 | selector | `base1` (0.9333) | 0.9333 | 0.0 | — |

Totals across the 11 informative pools (where pool max > pool min):
- **0 regret on 8 of 11 pools** (7 decided or filtered by Sol reproduction probes, 1 by mandatory T0).
- **Non-zero regret on 3 of 11 pools:** 1 caused by probe dominance (`stream-f2` block 2 `r1`, regret 0.5) and 2 caused
  by the Sol selector (`stream-f2` block 3 `r0` and `r1`, regret 0.9333 each).

---

## 2. Case 1: `stream-f2` block 2 (`gson-c616243d1d`, r1)

### What happened

- **Task.** `TreeTypeAdapter.read(JsonReader)` calls `Streams.parse(in)`, which catches `IOException` and wraps it in
  `JsonIOException`. The hidden test (`TreeTypeAdaptersTest`) checks:
  1. `testReadPropagatesIOException`: `adapter.fromJson(reader)` propagates `SocketTimeoutException` as `IOException`.
  2. `testReadPreservesEOFExceptionAsJsonSyntaxException`: `EOFException` stays `JsonSyntaxException`.
  3. `testReadPreservesDeserializerException`: if a `JsonDeserializer` explicitly throws `new JsonIOException(new IOException(...))`, `adapter.fromJson("1")` **must preserve and rethrow that `JsonIOException`**.
- **Pool in r1:**
  - `base1` (hidden **1.0**, `f2p=1.0`, `p2p_reg=0`): adds `Streams.parseWithIoException` and calls it from `TreeTypeAdapter.read`.
  - `base2` (hidden **1.0**, `f2p=1.0`, `p2p_reg=0`): same in `Streams` + `TreeTypeAdapter` (plus a `Gson.fromJson` catch).
  - `agg1rep` (hidden **1.0**, `f2p=1.0`, `p2p_reg=0`): unwraps `JsonIOException` around `Streams.parse(in)` inside `TreeTypeAdapter.read` only (before `deserializer.deserialize(...)` runs).
  - `agg1` (hidden **0.5**, `f2p=1.0`, **`p2p_reg=1`**): catches `JsonIOException` in `TypeAdapter.fromJson(Reader)` and unwraps any `IOException` cause. That breaks `testReadPreservesDeserializerException` because any `JsonIOException(IOException)` thrown by a deserializer inside `read(reader)` is also unwrapped!
- **Candidate-independent test results:**
  - Mandatory T0: **all 4 pass**.
  - Sol `#high` reproduction probes (`a2r1`, `a2r2`): **all 4 pass**.
  - Preservation tests (`keep:*`, 4 tests): **all 4 pass**.
  - Luna entry-point tests:
    - `ep1` (`TypeAdapter.fromJson(Reader)`): **all 4 pass**.
    - `ep3` (`TypeAdapter.fromJsonTree(JsonElement)`): **all 4 fail** (anonymous adapter throwing `SocketTimeoutException` from `read()` while `fromJsonTree` wraps `IOException` in `JsonIOException`).
    - **`ep2` (`TypeAdapter.fromJson(String)`):** **`agg1` passes; `base1`, `base2`, and `agg1rep` fail!**
- **Why `ep2` was inverted:**
  - `locate_entry_points` enumerated `TypeAdapter.fromJson(String)` as an overload of `TypeAdapter.fromJson(Reader)`.
  - `fromJson(String)` reads from a `StringReader`, which cannot throw a `SocketTimeoutException`. To write a test that
    fails on the start state, Luna fabricated an anonymous `TypeAdapter` whose `read()` throws
    `new JsonIOException(new SocketTimeoutException("response timed out"))` and asserted that `adapter.fromJson("null")`
    throws `SocketTimeoutException`.
  - That test failed on the start state (passing mechanical start-state validation) precisely because Gson **correctly**
    preserves `JsonIOException` thrown by `read()`. It therefore **rewards the exact `TypeAdapter.fromJson` unwrapping
    bug that breaks `testReadPreservesDeserializerException`** and penalizes every correct fix.
- **Decision:** Because `ep2` was included in `valid_readings` for probe dominance, `agg1` passed a strict superset of
  `{base1, base2, agg1rep}`'s readings. Probe dominance eliminated all three 1.0 candidates and marked `agg1` as the
  sole surviving candidate (`trivial: true`), so **the Sol selector was never invoked**.
- **Contrast with `stream-r2` block 2 (`gson-c616243d1d`):** In `stream-r2`, `ep2` failed start-state validation
  (`valid=False`), so dominance abstained, the Sol selector ran over all four candidates (all 1.0), and regret was 0.

### What would have separated the candidates

- **Excluding Luna-generated entry-point tests (`ep*`) from the hard probe-dominance gate** (keeping them as advisory
  evidence in `fitness.md` with their descriptions, or restricting hard dominance to Sol `#high` reproduction probes +
  preservation tests) immediately prevents this false elimination:
  - On `stream-f2` block 2, dominance would abstain (all 4 candidates pass `a2r1`, `a2r2`, `keep:*`), sending all 4
    candidates to the Sol selector. Notice that in `r0` on the same task, Sol already preferred `base1`'s targeted
    `TreeTypeAdapter` fix over broader `Gson.fromJson` exception remapping; in `r1`, `agg1`'s broad catch-and-unwrap in
    `TypeAdapter.fromJson(Reader)` alters exception behavior for every custom `TypeAdapter` subclass.
  - Across all 8 beneficial dominance wins on `gson-56283e3343`, Sol `#high`'s reproduction probes (`a1r*`) **alone**
    already produced the exact same dominance eliminations (`base1`/`base2` failed `EvohProbe4Test`/`EvohProbe5Test`
    and `agg1rep` in F2 block 1 failed `EvohProbe1Test`). Zero beneficial eliminations depended on `ep*`.
- **Replicate disagreement was also visible:** `agg1` (patched `TypeAdapter.fromJson`) and `agg1rep` (patched
  `TreeTypeAdapter.read`) were replicates of the same composed tree and differed on `ep2` — yet dominance discarded
  `agg1rep` before the selector could see either diff.

---

## 3. Case 2: `stream-f2` block 3 (`gson-b8bc58254c`, r0 and r1)

### What happened

- **Task.** Symptom-only compile error:
  ```
  <hidden test>:[65,27] cannot find symbol
  symbol:   method newJsonStringBuilder()
  location: class com.google.gson.JsonElement
  ```
  The hidden test (`GsonTest#testDefaultJsonStringBuilderCapacity`) calls `JsonElement.newJsonStringBuilder()` as a
  **static factory** returning an empty `StringBuilder(256)`.
- **Pool in r1:**
  - `base1` (hidden **0.0**): package-private **instance** method `newJsonStringBuilder()` serializing `this`.
  - `agg1` (hidden **0.0**): public **instance** method `newJsonStringBuilder()` serializing `this`.
  - `base2` (hidden **0.9333**, 14/15): public **static** factory returning `new StringBuilder()`.
  - `agg1rep` (hidden **0.9333**, 14/15): public **static** factory returning `new StringBuilder()`.
- **What fitness and the selector saw:**
  - Mandatory T0: **all 4 pass**.
  - Preservation tests (`keep:*`, 4 tests): **all 4 pass**.
  - Sol `#high` reproduction probes:
    - `a2r1` (class-qualified static call `JsonElement.newJsonStringBuilder()`): `base2`, `agg1rep` **pass**; `base1`,
      `agg1` **fail**.
    - `a2r2` (expression-receiver instance call on static type `JsonElement`): `base1`, `agg1` **pass**; `base2`,
      `agg1rep` **fail**.
  - Probe dominance: **abstained** (correctly: alternative readings, no strict superset).
  - `fitness.md` handed to the selector: showed `- a2r1: **fail** / - a2r2: **pass**` (and vice versa) **without the
    descriptions** of `a2r1` and `a2r2`.
  - **Selector rationale (r0 and r1):** In both `r0` (picking `base1` over `base2`) and `r1` (picking `agg1` over
    `base1`, `base2`, `agg1rep`), Sol explicitly identified the static-versus-instance split from the candidate diffs
    and argued that extracting `toString()`'s existing serialization into an instance method had more support in
    `JsonElement` than an empty static factory.
- **What would have separated the candidates:**
  - **Nothing in T0, probe dominance, preservation tests, or replicate agreement separates them.** Both interpretations
    pass T0 and preservation; `a2r1` and `a2r2` are mutually exclusive; base runs split 1–1 (`base1` vs `base2`); and
    replicates of the composed harness split 1–1 (`agg1` vs `agg1rep`).
  - Passing probe descriptions into the selector's `fitness.md` is a clean fix, though here Sol already inferred the
    static/instance contrast from the diffs themselves.
  - This case reflects genuine under-specification of the symptom-only `gson-b8bc58254c` brief (also seen in the
    Prototype A author study, where Sol and Kimi disagreed on static vs. instance). Note that in
    `improver-check/stream2`, where the seeded improver lesson nudged editors to verify exact call shape and all four
    runs (`base1`, `base2`, `agg1`, `agg1rep`) chose the static factory, selection had 0 regret.

---

## 4. Concrete, evidence-backed recommendations (for operator decision)

No selection code was changed yet (per decision E: audit first, then decide). The audit points to two narrow,
surgical changes — neither alters the blind-selector contract of Harness2:

1. **Keep Luna entry-point tests (`kind == "entry_point"`) out of the hard probe-dominance gate** (keep them rendered
   in `fitness.md` as advisory checks, and restrict hard probe dominance to Sol `#high`'s reproduction probes and
   preservation tests).
   - **Expected impact on recorded live pools:** eliminates the only false dominance elimination (`stream-f2` block 2,
     restoring all three 1.0 candidates to the selector) while preserving 100% (8/8) of the beneficial dominance
     eliminations on `gson-56283e3343`.
2. **Pass `descriptions=suite.descriptions()` when rendering `fitness.md` for the selector** (`recursion_v2.py` /
   `fitness.py` / `evo_runner.py`), matching the editor views so the selector sees what `a2r1` / `ep2` actually test
   instead of opaque ids.
3. **Do not add replicate-agreement or parent-preference heuristics yet:** in F2 block 3 the replicates themselves split
   1–1, and preferring the parent's base run would have hurt F2 block 1, F2 block 4, F4 block 1, and Phase 8 block 1
   (where base runs failed 0/2).

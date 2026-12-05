# B1 Evidence Analyzer — Versioned LM-Program Notes (`b1-program-v1`)

Schema target: `evoh.contrast_report/v1` (§9.2)
Frozen for: Prototype A Stage 3 (B1)

## Program Shape

1. **Deterministic extraction (code, zero LLM calls):**
   - Align events across base and candidate runs using stable `ev:<run>:<seq>:<hash>` IDs.
   - Diff T0/T1 signal records (status transitions, new/resolved/moved findings, mandatory gate deltas).
   - Detect concrete component use: check whether edited C5 subagents, C6 skills, or C7 scripts appear in `[ACTION]` / `[OBSERVATION]` events.
   - Locate `[ERROR]` and failing signal events with stable pointers.
2. **Bounded semantic sub-calls (`llm_query` / `llm_query_batched` over slices):**
   - Each sub-call receives ONE bounded slice (one run chunk or one edit contrast, capped at `chunk_chars`) and fills a fixed JSON schema:
     `{"observed_fact", "mechanism_hypothesis", "contradicting_notes", "supporting_pointers", "contradicting_pointers", "confidence"}`.
   - Sub-calls are routed through the OpenCode v2.4.4 gateway with atomic `BudgetLedger` reservations.
3. **Four-layer per-edit attribution rows:**
   - **Observed fact:** strictly supported by resolvable `ev:...` or `sig:...` pointers.
   - **Mechanism hypothesis:** model interpretation, explicitly labelled as hypothesis.
   - **Outcome association:** T0/T1 pass/fail and effort deltas between base and candidate runs.
   - **Intervention evidence:** `null` unless replicated leave-one-out or single-edit ablation evidence is supplied.
   - Without intervention evidence, never claim causal `helped` or `hurt` with high certainty unless clear deterministic harm/gate-failure occurred; default to `association` or `confounded`.
4. **Shared-failure detection:**
   - Identify error signatures or failing signals present across EVERY candidate (Harness2's shared-premise failure mode).
5. **Mechanical pointer verification (code):**
   - Verify every pointer in `supporting_pointers` and `contradicting_pointers` resolves to an event, signal, or run ID in the evidence bundle.
   - Strip unresolved pointers from admitted rows, record them in `pointer_validation.unresolved`, and mark `status="incomplete"` if extraction failed or unresolved pointers occurred.

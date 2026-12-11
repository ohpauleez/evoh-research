# B1 Evidence Analyzer — Versioned LM-Program Notes (`b1-program-v2`)

Schema target: `evoh.contrast_report/v2` (§9.2, evoh-b B-2)

## Program Shape

1. **Deterministic extraction (code, zero LLM calls):**
   - Build a per-run change model (`core/change_model.py`): bytecode API delta, normalized diff hunks, touched methods, and entry points.
   - Align runs by LCS over normalized `(tool, target)` event keys to locate the first divergence before outcomes differ.
   - Align events across base and candidate runs using stable `ev:<run>:<seq>:<hash>` IDs.
   - Diff T0/T1 signal records (status transitions, new/resolved/moved findings, mandatory gate deltas).
   - Detect concrete component use: check whether edited C5 subagents, C6 skills, C7 scripts, or C11 programs appear in `[ACTION]` / `[OBSERVATION]` events.
   - Locate `[ERROR]` and failing signal events with stable pointers.
2. **Bounded semantic sub-calls (`llm_query` / `llm_query_batched` over slices):**
   - Budget stated in the root contract: up to 32 sub-calls, batched; root keeps last N turns verbatim + structured summary of earlier turns; bulk data stays in REPL variables; stdout capped at 20K chars/turn with logged omissions.
   - Each sub-call receives ONE bounded slice (focusing on divergence points) and fills a fixed JSON schema:
     `{"observed_fact", "mechanism_hypothesis", "contradicting_notes", "supporting_pointers", "contradicting_pointers", "confidence"}`.
   - Sub-calls are routed through the §2.5 broker and OpenCode v2.4.4 gateway with atomic `BudgetLedger` reservations.
3. **Evidence labels and four-layer per-edit attribution rows (§2.3):**
   - Allowed row labels: `association`, `confounded`, `inconclusive`, `intervention-supported`.
   - **Observed fact:** strictly supported by resolvable `ev:...` or `sig:...` pointers. A diff difference is an observation, not a mechanism.
   - **Mechanism hypothesis:** model interpretation, explicitly labelled as hypothesis.
   - **Outcome association:** T0/T1 pass/fail and effort deltas between base and candidate runs.
   - **Intervention evidence:** `null` unless replicated leave-one-out ablation evidence (>=2 replicates each, unanimous direction, graded difference >= delta) is supplied.
   - Never claim an effect (`intervention-supported`) without qualifying intervention evidence.
4. **Shared-failure detection:**
   - Identify error signatures or failing signals present across EVERY candidate (Harness2's shared-premise failure mode).
5. **Mechanical pointer verification (code):**
   - Verify every pointer in `supporting_pointers` and `contradicting_pointers` resolves to an event or signal ID in the evidence bundle (`ev:...`, `sig:...`). Intervention IDs are NOT pointers.
   - Strip unresolved pointers from admitted rows, record them in `pointer_validation.unresolved`, and mark `status="incomplete"` if extraction failed or unresolved pointers occurred.

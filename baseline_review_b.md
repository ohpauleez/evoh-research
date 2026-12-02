# Second analysis and review — `experimental-baseline-design` (pilot-v1 revision)

**Review date:** 2026-12-01
**Reviewed work item:** [work/experimental-baseline-design/README.md](work/experimental-baseline-design/README.md) (`status: done`, `active_protocol: pilot-v1`). This covers every active artifact in that directory and the runtime observations it captured.
**Reviewer:** OpenCode agent in a separate conversation (the same conversation that produced [baseline-review.md](baseline-review.md)). The analysis was read-only. No work-item artifact was modified, and no solver episodes, provider workloads, builds or discovery reruns were performed.
**Relationship to earlier reviews:** This continues [baseline-review.md](baseline-review.md) (findings B1–B9) and numbers its new findings from **B10**. It is separate from the fresh-context [pilot outcome assessment](work/experimental-baseline-design/pilot-independent-review.md), which closed its own P1/P2 findings, and from the historical baseline-v1 reviews kept in [history/baseline-v1.zip](work/experimental-baseline-design/history/baseline-v1.zip).

This file is at the repository root on purpose:

- A file inside `work/experimental-baseline-design/` would change the receipt inventory, and `validate-artifacts.py --check-only` would then report drift.
- `baseline-review.md` is left unchanged, because `data/pilot-input-register.json` pins its SHA-256 and the validator would otherwise reject it.

---

## 1. Summary verdict

The pilot-v1 revision deals with every one of B1–B9, either by fixing it or by an explicit redesign. The re-scoping to a prototype-driving pilot is coherent and consistent with the operator decisions recorded in `baseline-review.md` §2. The documents are much tighter: the README went from 587 to 135 lines, and the original design is preserved byte-for-byte in a catalogued archive whose script refuses to overwrite it.

Comparing the revision against its own captured runtime evidence surfaces **five material** and **five moderate** issues:

- The redesigned repeated-sampling arm (S) is nearly the same as the baseline N in most episodes (B10).
- Several behaviours of stock OpenCode that the pilot will hit in its very first smoke run are not addressed:
  - helper and subagent model routing (B11);
  - non-interactive permission prompts (B12);
  - `/tmp/opencode` visibility (B16).
- Exact request counting is effectively unreachable without the deferred broker, but per-episode stats are already available through the fresh-state design (B13).
- Caps rest on one or two smoke episodes, when the 27 calibration episodes could set them more robustly (B14).

None of these needs a heavier design. Most are small specification additions, decisions or smoke-run checks.

| Area | Assessment |
| --- | --- |
| B1 memory packaging | **Resolved.** Valid bounded JSON; outcome and patch preserved |
| B2 retrieval | **Resolved.** Brief-only BM25 with explicit no-match; the resulting mapping is fixed (B15) |
| B3 caps | **Redesigned.** Smoke-derived; sample is thin (B14); request mode likely unreachable (B13) |
| B4 runtime surfaces | **Largely resolved.** Location binding found; helper/subagent routing missed (B11) |
| B5/B7 schedule | **Resolved.** No fillers; three banks in one stratum |
| B6 S comparator | **Redesigned, but S ≈ N** (B10) |
| B8 baseline | **Resolved.** Stock N, separate ecological P; permission behaviour unaddressed (B12) |
| B9 readiness gates | **Resolved.** Non-circular gate DAG; held-out grader qualification missing (B17) |
| Prototype deliverable | **Missing** (B19) |
| Validation and receipt | Passes (structural check-only; see §3) |

---

## 2. Operator decisions carried forward

These decisions were recorded in `baseline-review.md` §2 and are the yardstick for this review:

1. Build toward a daily prototype, with most work on an unmodified OpenCode installation. Less control or isolation during the study is acceptable.
2. Ignore memory acquisition cost as a decision criterion. Costs may be adjusted while the experiment runs.
3. Final tasks are held out by the design and confirmed by the researcher operating the agents.
4. A container or Bubblewrap boundary with controlled path visibility is acceptable.
5. Smoke runs are encouraged.
6. This pilot drives the prototype and justifies a later in-depth study.

---

## 3. Method and verification performed

**Read in full:**
- Documents: the active `README.md`, `protocol.md`, `review-disposition.md`, `comparisons.md`, `task-and-probe-protocol.md`, `analysis-and-gates.md`, `opencode-baseline.md`, `isolation-and-evaluation.md`, `notebook-and-costs.md`, `evidence-adapters.md`, `inputs-and-decisions.md`, `next-milestone.md` and `pilot-independent-review.md`.
- Code: `memory_contract.py`, `pilot_rules.py`, `validate-artifacts.py`, `capture-runtime-state.py` and `archive-baseline.py`.
- Data: `data/arm-contracts.json`, `data/readiness-gates.json`, `data/schedule-template.json`, `data/boundary-contract.json`, `data/configuration-contract.json`, `data/memory-policy.json`, `data/requirements.json`, `data/task-roster.json`, `data/discovery-notes.json`, `data/pilot-stats-query-observation.json` and `data/pilot-input-register.json`.

**Read in part:** `data/pilot-runtime-observation-attempt3.json` (agent registry, default model, build-agent permissions, plugins, skills, stats); the captured OpenAPI parameters for `/api/experimental/session/stats`; `history/catalog.json`; `examples/notebook-smoke.json` and `examples/notebook-D-complete.json`; and the `project.md` diff.

**Executed (read-only):**

```sh
PYTHONDONTWRITEBYTECODE=1 python3 work/experimental-baseline-design/validate-artifacts.py --check-only
git diff --check
git status --short
git diff project.md
git check-ignore -v work/experimental-baseline-design/__pycache__
```

Inline Python scripts also ran:
- the delivered `memory_contract.rank_records` over the actual easy and hard briefs from `work/initial-domain-selection/data/task-manifest.json` (Appendix A);
- `memory_contract.package_record` on a realistic synthetic source record (Appendix B);
- a summary of the attempt-3 registry evidence (Appendix C).

**Results:**

- **Validator:** `--check-only` passed. The structural checks passed and the saved receipt inventory and hashes were verified. The derived allowances are 27 calibration episodes, 75 comparative N-units and 12 document jobs. All 41 historical archive members verified.
- **Schema validation:** this was `unavailable`, because system Python lacks `jsonschema`. The pinned-uv schema run reported by the pilot outcome assessment was **not** reproduced here.
- **Scratch output:** the validator's printed summary was redirected to `/tmp/opencode/pilot-check.json`, outside the repository. This shows the `/tmp/opencode` exposure described in B16.
- **Other checks:** `git diff --check` was clean. `__pycache__/` is ignored by the work item's local `.gitignore`.

---

## 4. What is now resolved well

- **B1, memory packaging.** `memory_contract.package_record` emits canonical JSON of at most 8192 bytes, counting metadata, escaping and the trailing newline.
  - Identity and outcome fields are mandatory and never truncated.
  - Patches are complete, or kept as whole-hunk excerpts explicitly labelled not applicable, or marked `omitted-oversize`.
  - `verify_attachment` requires byte equality with the canonical emitter output.
  - A realistic 40 KB-observation record produced a 3.8 KB attachment with outcome and patch intact (Appendix B).
- **B2, retrieval.** BM25 runs over briefs only (k1 = 1.2, b = 0.75) with a frozen stop-word list and lexical tie-breaking. Zero overlap gives an explicit `no-match` with no attachment. Tool output, record size and outcome cannot affect ranking.
- **B5 and B7, schedule.** Fillers are removed. G05/G06 are relabelled near-transfer and J01/J02/J04 cross-repository transfer. There are exactly three banks in one stratum, with no automatic six-bank rule, and source calibration episodes are reused as bank records.
- **B8, baseline.** N is sandboxed stock OpenCode. P is a separate ecological track that is never pooled with N.
- **B9, readiness.** F1 is split into F1a and F1b. SMOKE does not depend on TRACE. HOLDOUT precedes future-task calibration. The broker and external custody are deferred.
- **Holdout binding.** Renewal is bound to the initial confirmation, the protocol, the exact sealed-manifest bytes, the public contracts, task/start membership and a timezone-aware timeline.
- **Coverage and validation.** Each H/A/E ID now has a specific reason. Allowance arithmetic is derived from the contracts. The archive and catalog are verified byte-for-byte.
- **Honesty about scope.** The design is honest about what host-side registry captures, detective-only network auditing and read-only credential mounts do not establish.

---

## 5. Material findings

### B10 — S is now nearly the same as N in most episodes

**Location:** `comparisons.md:14–21`, `protocol.md:32–35`, `data/arm-contracts.json` (S).

**Evidence:**
- S is "one task-local continuation episode with twice N's allowance, using the same tool feedback and submission policy".
- Every arm stops on explicit submission. Easy episodes also stop when an external observer sees all frozen visible checks pass, which applies identically to N and S.
- A stock agent stops when it decides it is done. S therefore differs from N only in episodes where N would hit its cap.
- The wall cap is designed to rarely bind: `W = ceil5(1.25 × max successful source smoke minutes)`.
- The stock agent is not told about the external cap. Its behaviour over the first W minutes of an S episode is therefore distributed exactly like an N episode. N is a truncation of S.

**Impact:**
- For most episodes S−D ≈ N−D, so S does not test "more inference on the current task".
- S still uses 2 of the 5 comparison units per task, about 40% of comparative spend.
- The B6 concern (a weak inference comparator) returns in a different form.

**Options:**
1. **Genuine extra inference.** After the first explicit submission, send one fixed "re-verify against the brief, look for missed cases, run checks, revise if needed, then submit" prompt in the same session (`opencode run --session …`), up to the 2× allowance. This is a real task-local continuation.
2. **Score N and S from one run.** Run N with a 2W envelope and completed-tool checkpoints, then score N at W and S at 2W. This roughly halves S's cost and pairs the two perfectly. It is valid only if no agent-visible limit (such as OpenCode `steps`) differs between the two scorings.
3. **Defer S.** Leave the inference-scaling comparison to the later best-of-k design, and report N's steps/time-to-completion curves as the reference meanwhile.

### B11 — Helper agents, subagents and the default model are unpinned and unrecorded

**Location:** `opencode-baseline.md`, `data/configuration-contract.json`, `capture-runtime-state.py`; evidence in `data/pilot-runtime-observation-attempt3.json` (Appendix C).

**Evidence:**
- At the outside-project location, the registry lists hidden primary agents `compaction`, `title` and `summary`, plus subagents `general` and `explore`. All have `model: null`.
- `/api/model/default` resolves to `opencode/seaglass-alpha-free`, a different provider served from `https://opencode.ai/inference/openai/v1`.
- The resolved `build` agent's permissions begin with `{"action":"*","resource":"*","effect":"allow"}`.
- Active plugins include `opencode.tool.subagent`, `opencode.tool.webfetch`, `opencode.tool.websearch`, `opencode.browser` and `opencode.tool.question`.
- baseline-v1 explicitly disabled subagents for the first comparison. pilot-v1 is silent on subagents.
- `capture-runtime-state.py` queries only `/api/agent/build`, not the helper agents.

**Impact (routing unverified):** If title, summary or compaction calls fall back to the default model rather than the session model:
- task content goes to a second provider;
- those calls fall outside Copilot accounting;
- in `egress-allowlist` mode those helper calls fail, which may trigger retries or degrade the session.

Separately, stock subagent use adds model calls (and possibly other models) that differ across arms, which affects comparability and accounting.

**Fix:**
- Decide a subagent policy: either allow stock behaviour and record each subagent's sessions and models, or deny the subagent tool for comparability.
- Pin the helper-agent models through documented configuration, or record their resolved models per episode.
- Extend the capture to every agent in `/api/agent`.
- In smoke, check per-model usage from session stats (B13) to see which models were actually called.
- Include any helper-provider hosts in the egress allowlist, or verify that helpers use Copilot.

### B12 — Permission prompts and the question tool may stall non-interactive runs

**Location:** `opencode-baseline.md:65–74`, `isolation-and-evaluation.md`; evidence in the resolved `build` permissions (Appendix C).

**Evidence:**
- The resolved `build` agent includes `external_directory: ask`, `read *.env: ask` and `question: allow`.
- Its allowed `external_directory` paths point at host XDG locations (`/home/paul/.local/share/opencode/tool-output/*`, `…/shell/*/*`, `/home/paul/.config/opencode/*`) and `/tmp/opencode/*`.
- No pilot document addresses how `ask` permissions or the question tool behave under `opencode run` with no terminal attached.

**Impact:**
- An agent reading Maven repository or JDK sources outside the workspace would trigger `ask`. So would a model calling the question tool.
- Either could block until the watchdog fires, so the run would be misrecorded as cap exhaustion, or be silently auto-denied.
- A human answering a prompt would make the episode assisted.

**Fix:**
- Declare a non-interactive permission policy using documented rules. For example: deny `question`; allow external reads of the mounted read-only JDK, Maven repository and cache paths; deny everything else.
- Verify in smoke how `run` handles a remaining `ask`.
- Record any prompt that is answered as human assistance.
- Do not use blanket `--auto` as a substitute for the sandbox. The design already says this.

### B13 — Exact request counting is effectively unreachable; per-episode stats are already available

**Location:** `comparisons.md:7–13`, `task-and-probe-protocol.md:28–45`, `analysis-and-gates.md:31–37`, `isolation-and-evaluation.md:19–37`, `pilot_rules.freeze_limits`.

**Evidence:**
- The design admits exactly two limit modes, `requests-and-wall` and `wall-only`. The first requires "exact request admission/counting".
- With the broker deferred, nothing in the pilot can observe individual provider HTTP requests:
  - a CONNECT egress-allowlist proxy sees only encrypted tunnels, which can carry several requests each;
  - the session log exposes agent steps, not raw requests or retries.
- Admitting no request beyond C would need an admission point the pilot does not have. Observing step-start events and calling `/api/session/{id}/interrupt` is the closest available mechanism, and it is racy.
- Separately, the design records stats time-window filtering as unresolved. The stats parameters `from`/`to` are typed as strings, the response range is in epoch milliseconds, activity uses `YYYY-MM-DD`, and the one ISO-timestamp attempt failed.

**Impact:**
- Smoke effort spent trying to show exact request counts is likely wasted.
- With only `wall-only` as the realistic mode, comparisons lose the observable step dimension.

**Fix:**
- Add an honestly labelled `steps-and-wall` limit mode now. Steps are observable, and OpenCode's per-agent `steps` setting is a documented soft limit. Keep "steps ≠ provider requests" explicit.
- Note that F1a already requires a private service with fresh state. In that configuration, an unfiltered `/api/experimental/session/stats` call covers only the episode's own sessions, including title and subagent sessions. That gives per-episode prompts, steps, tokens, tool successes/failures and per-model usage without any time filtering. Validate this in smoke rather than pursuing the time-window recipe.

### B14 — Caps rest on one or two smoke episodes; calibration can set them better

**Location:** `task-and-probe-protocol.md:40–48, 59–65`, `pilot_rules.freeze_limits`, `data/schedule-template.json` (`calibration.cap_rule`, `wall_rule`).

**Evidence:**
- `freeze_limits` takes the maximum over the **successful source** smokes regardless of the selected stratum. With smokes G01 easy, G08 easy and G04-hard, that means at most G01 and G04-hard, mixed across strata.
- A hard-stratum cap therefore rests on one hard episode, and unsuccessful episodes are ignored.
- Future tasks are excluded from smoke, although some plausibly need more budget: G05 edits a 67 KB `JsonReader.java`, and J04 has two independent faults.
- If calibration then shows the cap was too tight, the design requires recollecting calibration under a new protocol version.

**Fix:**
- Use the truncation property from B10. Run all 27 N calibration episodes at the 45-minute smoke envelope with completed-tool checkpoints.
- Derive C/W afterwards from 27 observations that include the future tasks, by finding the first valid checkpoint within each candidate cap. Freeze before any R/D run.
- Floor/ceiling diagnosis is computed by the same truncation, so no recollection is needed.
- Source calibration episodes remain the bank records. Declare that their acquisition envelope (45 minutes) differs from the comparative cap; it is a property of experience acquisition, not of the treatment arms.

---

## 6. Moderate findings

### B15 — BM25 retrieval yields a fixed mapping; one diagnostic is redundant

**Evidence:**
- Source records use the fixed public task briefs, so the BM25 selection for each future task is the same in all three banks. Only the selected episode's content varies by bank.
- With the delivered helper on the actual briefs (Appendix A):

  | Stratum | G05 | G06 | J01 | J02 | J04 |
  | --- | --- | --- | --- | --- | --- |
  | Easy | G01 | G03 | G02 | G02 (single generic term `output`) | G01 (1.164 vs G04 1.127) |
  | Hard | G04 | G03 | G02 | G02 (`text`, `behavior`) | G04 |

**Impact:**
- In the easy stratum both scheduled oracle diagnostics (`oracle-G01-to-G05`, `oracle-G03-to-G06`) are identical to ordinary R/D selection, so they add no information. In the hard stratum only G05-hard differs: BM25 picks G04, the oracle G01.
- One source family is never retrieved (G04 easy, G01 hard). Its three D-construction jobs affect no treatment.
- J02 receives memory matched on generic wording, which is effectively a weakly related or mismatched condition inside the main comparison.
- R/D effects are tied to these specific task pairings, which the analysis should report.

**Fix:**
- Publish the frozen per-stratum mapping with scores in the protocol.
- Run oracle diagnostics only where oracle and BM25 differ.
- Either construct D only for retrieved records, or keep the extra documents for the daily prototype pool.
- Consider a predeclared minimum score, or report J02 as a weak-match case.
- Record the retrieval mapping for the final sibling briefs at holdout confirmation. The stop-word list was tuned on these development briefs.

### B16 — `/tmp/opencode` exposure is not covered by the boundary

**Evidence:**
- The stock build agent may access `/tmp/opencode/*`, and OpenCode's own temp directory is `/tmp/opencode`.
- On this host that directory holds research scratch: registry-capture temp directories (`pilot-registry-*`), archive staging (`baseline-archive-*`) and this review's own validator output.
- `isolation-and-evaluation.md` lists the research repo, home, Git objects, archives, prior sessions, graders and finals as unmounted, but not `/tmp`.

**Fix:** Mount a fresh tmpfs at `/tmp` inside the sandbox, plant a canary under `/tmp/opencode` on the host, and add this to the F1b path-canary set.

### B17 — Held-out graders are not qualified, and holdout authoring is on the critical path

**Evidence:**
- EVALUATOR's closure evidence (correct and preserving candidates pass, intended fault fails by assertion) is scoped to the development roster.
- `isolation-and-evaluation.md:59–73` requires the final sibling instances and graders to be stored privately and sealed. It does not require the same positive and negative controls on the private graders, as baseline-v1 did.
- HOLDOUT blocks DIFFICULTY, and the finals must match the stratum chosen at smoke freeze. Hard presentations need symptom-only briefs and the module-wide source recipe.

**Fix:**
- Require private correct, intended-fault and preserving controls for each final sibling grader. Record their hashes in the sealed manifest and the operator confirmation.
- Plan the authoring of five sibling instances (and graders) in the chosen stratum as an explicit task on the critical path between smoke freeze and calibration.

### B18 — The "external visible-check stop" is not specified

**Evidence:** Easy episodes "stop on an externally observed pass of all frozen visible checks after a completed tool boundary" (`comparisons.md:16–18`). Nothing says who runs those checks, where, how often, or how their time is charged.

**Impact:**
- Running Maven in the live workspace would race the agent's own builds through `target/`.
- Running after every tool call is expensive.
- This rule directly determines the easy-stratum cost metric.

**Fix:**
- Run the checks on a checkpoint copy in a separate directory, only after edit-type tool calls, serialised and bounded.
- Declare whether observer time counts against W and how it appears in the ledger.
- Record the time to the first checkpoint that passes the visible checks as the easy-stratum efficiency endpoint.

### B19 — There is no daily-prototype deliverable

**Evidence:** The ecological track schedules "one already-planned real daily task after smoke" and "three opt-in memory-assisted daily episodes". No milestone delivers a tool that captures a finished daily session, normalises it into a source record, builds a D document, retrieves it and injects it into daily OpenCode. `memory_contract.py` already contains the packaging and retrieval core.

**Impact:** The pilot can finish with experimental evidence but without the prototype it is meant to drive (operator decision 6).

**Fix:** Add a next-milestone deliverable: a minimal memory tool (`capture` → `distill` → `retrieve`/`inject`) built on `memory_contract.py`. It would export a session, package it, generate D with the frozen prompt, and keep a brief-indexed store that writes a bounded instruction or reference file. Verify it against the installed interfaces, and keep it reversible and ecologically logged.

---

## 7. Minor findings

1. **Smoke and ecological records allow `not-applicable` modes.**
   - `examples/notebook-smoke.json` records `network_mode` and `limit_mode` as `not-applicable`. A real smoke episode always has both, and smoke is where they are established. The strict branch of `check_note` covers only completed probe and final records.
   - Require real values for non-synthetic smoke. Add an ecological value such as `daily-unrestricted`.
2. **The model sees provenance metadata.** Hashes, byte counts and status labels take about 1.2 KB of a typical 3.8 KB attachment (Appendix B). Consider rendering a model-facing view from the canonical envelope and hashing the rendered bytes as the injected artifact.
3. **Unused per-field budget is not redistributed.** Total text is capped at 6,912 bytes across fixed field budgets, so a small patch leaves its budget unused while observations stay at 1,536. This is acceptable, but should be declared.
4. **The patch excerpt parser relies on `diff --git` headers.** A non-git multi-file unified diff would pair later hunks with the first file's headers. Specify that patches are produced with `git diff` (exporter contract).
5. **The stop-word list was tuned on the development briefs.** Template words such as `reproduce`, `restore`, `symptoms`, `ordinary` and `unexpectedly` come from the current briefs. This is fine for development; declare it as such, and see B15 for recording the final-sibling mapping.
6. **Unrelated host telemetry is archived.** The host-side stats captured in `pilot-runtime-observation*.json` record the operator's aggregate usage: 263 sessions, about $1,964.87 cost, and daily activity dates. These are unrelated to the experiment. Consider dropping stats values from host-side captures.
7. **Git state.**
   - `data/pilot-input-register.json` pins the SHA-256 of `baseline-review.md`, but that file is untracked, so validation fails on a clean checkout.
   - The staged index still holds the baseline-v1 snapshot while the working tree holds pilot-v1.
   - Several new files are untracked: `history/`, the helper scripts, new schemas and examples.
   - Git `user.name`/`user.email` remain unset, so nothing can be committed.
   - Commit `baseline-review.md` (and this file, if wanted) together with the work item.
8. **The helper-agent snapshot is not captured.** Beyond B11's routing question, add every `/api/agent` entry and its resolved permissions to the per-episode resolved-state record, so that drift in hidden agents is detected under T1.

---

## 8. Suggested adjustments to the pilot path

These changes keep the existing phases and gates, and only refine them:

| Phase | Adjustment |
| --- | --- |
| 0a sandbox | Add a fresh `/tmp` plus a canary (B16). Declare the non-interactive permission policy (B12). Decide the subagent policy and pin or record helper models (B11). |
| 0c smoke | Validate unfiltered per-episode stats in a fresh-state private service, including per-model usage (B11/B13). Test how `ask` and question are handled (B12). Expect `steps-and-wall` or `wall-only` mode (B13). |
| Freeze | Publish the retrieval mapping table (B15). Specify the visible-check observer (B18). Choose the S design (B10). |
| 1 holdout | Author the final siblings in the chosen stratum with qualified private graders (B17). |
| 2 calibration | Run at the 45-minute envelope with checkpoints and derive C/W afterwards before R/D (B14). Reuse the source episodes as banks, as designed. |
| 3 development | Run only the stratum-relevant oracle diagnostics (B15). Possibly score N/S from shared runs (B10, option 2). |
| 4 daily prototype | Deliver the minimal capture/distill/retrieve tool (B19). |

---

## 9. Questions for the operator

1. **S arm intent.** What should S answer?
   - (a) Genuinely more inference, via a fixed verify-and-revise continuation in the same session.
   - (b) "Longer allowance", scored from shared N runs by truncation.
   - (c) Defer inference scaling to a later best-of-k study.
2. **Subagents and helper models.** Keep stock behaviour (allow subagents, record whatever models helpers use, even another provider)? Or restrict for comparability (deny the subagent tool, pin title/summary/compaction to the Copilot recipient)?
3. **Cap derivation.** Is it acceptable to run the 27 N calibration episodes at the 45-minute envelope and derive C/W afterwards, instead of from two or three smoke episodes?
4. **Prototype tool.** Should a minimal daily memory tool (capture, distill, retrieve) be an explicit next-milestone deliverable?

---

## Appendix A — BM25 selections with the delivered helper

These selections come from `memory_contract.rank_records`, using the source briefs as records and the future/diagnostic briefs as queries. Briefs are from `work/initial-domain-selection/data/task-manifest.json`. Scores are BM25 (k1 = 1.2, b = 0.75) after stop-word removal; the selection is the top positive score.

**Easy stratum** (sources G01–G04):

| Query | Selected | Candidate scores |
| --- | --- | --- |
| G05 | G01 | G01 2.288, G04 0.649, G02 0, G03 0 |
| G06 | G03 | G03 4.063, G04 1.127, G01 0, G02 0 |
| J01 | G02 | G02 4.796, G04 0.649, G01 0, G03 0 |
| J02 | G02 | G02 1.341, G01 0, G03 0, G04 0 |
| J04 | G01 | G01 1.164, G04 1.127, G02 0, G03 0 |
| G07 (diagnostic) | G03 | G03 1.204, others 0 |

**Hard stratum** (sources G01-hard–G04-hard):

| Query | Selected | Candidate scores |
| --- | --- | --- |
| G05-hard | G04 | G04 2.108, G02 1.095, G01 0.755, G03 0 |
| G06-hard | G03 | G03 3.249, G02 1.260, G04 0.675, G01 0 |
| J01-hard | G02 | G02 1.725, G01 1.311, G04 1.172, G03 0.726 |
| J02-hard | G02 | G02 2.189, others 0 |
| J04-hard | G04 | G04 2.344, G02 1.725, G03 0.726, G01 0 |
| G07-hard (diagnostic) | no-match | all 0 |

The source briefs are the same in every bank, so these selections are the same in all three banks.

## Appendix B — Attachment size for a realistic source record

The synthetic record used:
- real Gson pin and G01 brief;
- 40 × `read …JsonWriter.java` actions (2,520 bytes);
- a 40,000-byte observation;
- a 196-byte `git diff`-style patch;
- a short visible-verification line.

`package_record` output:

| Measure | Bytes |
| --- | --- |
| Total attachment | 3,814 |
| Retained text (brief, patch, verification, actions tail, observations tail) | 2,638 |
| Metadata, hashes, byte counts, status labels and JSON overhead | 1,176 |

Statuses were brief `complete`, patch `complete`, verification `complete`, actions `truncated` (754 of 2,520 bytes kept) and observations `truncated` (1,534 of 40,000 bytes kept). The outcome was preserved.

## Appendix C — Registry evidence (attempt 3, host service, requested outside-project location)

- **Agents (`/api/agent`):**

  | Agent | Mode | Hidden | Model |
  | --- | --- | --- | --- |
  | `plan` | primary | no | null |
  | `build` | primary | no | null |
  | `general` | subagent | no | null |
  | `explore` | subagent | no | null |
  | `compaction` | primary | yes | null |
  | `title` | primary | yes | null |
  | `summary` | primary | yes | null |

- **Default model (`/api/model/default`):** `opencode/seaglass-alpha-free`, base URL `https://opencode.ai/inference/openai/v1`.
- **Resolved `build` permissions**, in order:
  1. `*: allow`
  2. `external_directory *: ask`
  3. `read *.env: ask`; `read *.env.*: ask`; `read *.env.example: allow`
  4. `external_directory` allowed for `/home/paul/.local/share/opencode/shell/*/*`, `/home/paul/.local/share/opencode/tool-output/*`, `/tmp/opencode/*` and `/home/paul/.config/opencode/*`
  5. `question: allow`
  6. `external_directory *: ask`
- **Selected active plugins:** `opencode.tool.subagent`, `opencode.tool.webfetch`, `opencode.tool.websearch`, `opencode.browser`, `opencode.tool.question`, `opencode.tool.shell`, `opencode.tool.write`, `opencode.compaction.native` and the `opencode.websearch.*` providers.
- **Skills at that location:** `opencode`, `report`.
- **Stats parameters in the captured OpenAPI:**
  - `from`, `to`, `project` and `timezone` are optional strings;
  - `tools` is one of `none | summary | detail`;
  - the response range is in epoch milliseconds, and activity entries are keyed by `YYYY-MM-DD`;
  - the `--param` form returned unrelated host aggregates, and the inline ISO-timestamp form failed.

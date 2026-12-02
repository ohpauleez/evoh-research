# Analysis and review — `experimental-baseline-design` (baseline-v1)

**Review date:** 2026-12-01
**Reviewed work item:** [work/experimental-baseline-design/README.md](work/experimental-baseline-design/README.md) (status `done`) and every delivered artifact in that directory.
**Reviewer:** OpenCode agent in a separate conversation. The analysis was read-only: no artifact in the work item was modified, and no solver episodes, provider workloads, builds or discovery reruns were performed.
**Relationship to earlier reviews:** This review is separate from the user-supplied [third-party plan review](plan_review.md), the fresh-context [plan review](work/experimental-baseline-design/README.md#fresh-context-agent-review--2026-12-01) and the two fresh-context [outcome assessments](work/experimental-baseline-design/independent-review.md). Those reviews checked plan readiness, contract consistency and validation closeout. This review mainly asks whether the specified experiment can measure what it intends to measure. It then re-scopes the recommendations using the operator decisions recorded in §2.

This file is at the repository root on purpose. Adding a file inside `work/experimental-baseline-design/` would change that directory's receipt inventory, and `validate-artifacts.py --check-only` would then reject it as drift.

---

## 1. Summary verdict

The design is careful, internally consistent and honest about its limits. Its gates are explicit, its arithmetic checks out, its handling of failures and denominators is sound, and it does not claim runtime isolation or learning effects that do not exist.

However, the review found **nine material issues** that the earlier reviews did not raise. The most serious is a serialization detail in the R/D treatment contract. It would remove the source episode's outcome and fix from almost every injected memory attachment, so both memory arms would inject experience without saying whether it worked. Other issues concern the lexical retrieval rule, an uncalibrated per-episode request cap, configuration-discovery surfaces that were present in the captured OpenAPI but never queried, schedule elements that have no causal role in a fixed bank, and a repeated-sampling comparator that is weak on hard tasks.

The operator decisions in §2 also change the role of this work. It is now a **prototype-driving pilot** that justifies a later in-depth study, not that in-depth study itself. Several of the design's heaviest elements can therefore be deferred to the later study: the protocol-only inference broker, acquisition-amortized cost matching, the independent external custodian and the fixed six-bank planning. Evidence-integrity essentials should stay. §7 proposes a revised path that starts with smoke runs.

| Area | Assessment |
| --- | --- |
| Goal coverage and documentation discipline | Strong |
| Contract/validator consistency | Passes as delivered (see §3) |
| Treatment validity (R/D content, retrieval) | **Material defects** (B1, B2) |
| Budget/cap calibration and enforcement | **Material gap** (B3) |
| Runtime instrumentation feasibility (F1/TRACE) | **Under-explored surfaces** (B4) |
| Schedule economy and comparator strength | **Material issues** (B5–B7) |
| Alignment with daily-prototype priority | **Misaligned before the operator decisions; re-scoped in §6–§7** (B8, B9) |

---

## 2. Operator decisions incorporated (2026-12-01)

After the initial analysis, the operator decided the following:

1. **Daily prototype first.** It is acceptable to build toward a daily prototype as scoped in the work, even if that work is less controlled or isolated during the study. Most of the work will use an **unmodified OpenCode installation**.
2. **Ignore the cost of memory.** Costs can be adjusted while the experiment runs.
3. **Final tasks are held out by the experimental design and confirmed by the researcher operating the agents.** No separate external custodian is required.
4. **A container or Bubblewrap is acceptable** for isolation, because filesystem path visibility can be controlled.
5. **Smoke runs should be encouraged.**
6. **Purpose:** this initial experimental work should drive development of a prototype, which will then justify a more in-depth study.

These decisions are applied to the recommendations in §4 and drive the re-scoping in §6–§7.

---

## 3. Method and verification performed

**Read in full:** the work-item README (plan, results, assessment, review notes and save-work), `protocol.md`, `comparisons.md`, `task-and-probe-protocol.md`, `analysis-and-gates.md`, `opencode-baseline.md`, `isolation-and-evaluation.md`, `notebook-and-costs.md`, `inputs-and-decisions.md`, `evidence-adapters.md`, `next-milestone.md`, `independent-review.md`, `validate-artifacts.py`, `data/arm-contracts.json`, `data/schedule-template.json`, `data/task-roster.json`, `data/readiness-gates.json`, `data/boundary-contract.json`, `data/configuration-contract.json` and `data/requirements.json`. Also read: the schema `required` lists, the design-validation receipt, the root `plan_review.md` and `.opencode/steering/lfm.md`.

**Read in part:** `data/configuration-observation.json`, including the captured OpenAPI paths and the `Agent.Info`, `SessionStats.Info`, `TokenUsage.Info` and `Shell.Info` schemas. Also `data/discovery-commands.json` and the briefs and hard variants in `work/initial-domain-selection/data/task-manifest.json`.

**Executed (read-only):**

```sh
PYTHONDONTWRITEBYTECODE=1 python3 work/experimental-baseline-design/validate-artifacts.py --check-only
git diff --cached --check
git diff --cached --stat
git config user.name; git config user.email
wc -c references/projects/gson/gson/src/main/java/com/google/gson/stream/JsonWriter.java \
      references/projects/gson/gson/src/main/java/com/google/gson/stream/JsonReader.java \
      references/projects/jackson-core/src/main/java/tools/jackson/core/io/CharTypes.java
```

Small inline Python scripts were also run to compute brief-only Jaccard rankings (Appendix A), sorted-key order (Appendix B) and captured OpenAPI surfaces (B4).

**Results:**

- `--check-only` passed its structural checks. The saved receipt matched disk (no inventory or hash drift), and all negative controls rejected. System Python lacks `jsonschema`, so this run did **not** re-execute schema validation. F2's recorded pinned-uv evidence was not reproduced here.
- `git diff --cached --check` was clean. 44 files are staged (about 29k insertions).
- Git `user.name` and `user.email` are unset, so the save-work commit recorded in the README is still blocked.
- `JsonWriter.java` is 28,319 bytes, `JsonReader.java` 66,954 bytes and Jackson `CharTypes.java` 13,481 bytes. Each is larger than the 8192-byte R/D attachment cap on its own.

---

## 4. What holds up

- **Honest gating.** F1, T1, TRACE, PACKAGE, EVALUATOR, BUDGET, DIFFICULTY, BANK, FINAL, VEK and OPT stay open, with closure artifacts and owners. The design does not present schema conformance as runtime qualification.
- **Matched-access representation contrast.** R and D share the selected source ID and the same bounded input. D−R therefore isolates the representation and generation step from access, which is the right primary contrast (but see B1).
- **Fixed bank versus closed loop.** These are correctly distinguished. A fixed bank is not described as longitudinal adaptation, and closed-loop accumulation is kept as a later study with different estimands.
- **Failure and denominator policy.** Every started episode gets a terminal or interrupted record. Infrastructure failures, grader defects and semantic failures are separated. Sensitivity analyses must keep the original denominators. A grader defect forces a whole-block rerun.
- **Uncertainty.** Finite-roster reporting is used, with paired helped/harmed counts and a conditional bank-block bootstrap whose limits are stated. The design makes no two-repository population claim, and 400 VEK histories are not counted as 400 observations.
- **J03 and PIT handling.** J03 is excluded and the transfer claim reduced to three Jackson tasks rather than silently substituted. PIT mutation status is not treated as semantic curation.
- **VEK scope.** Scoped verified-core completion is separated from wrapper/runner/controller proof debts, and no new JML obligations were invented.
- **Optimization.** Correctness comes before timing, invalid candidates get no speed score, and the JMH settings are labeled provisional.
- **Exposure accounting.** Repeatedly consulted suites become development material, and the final batch is one predeclared run with no adaptation.
- **Recipient scoping.** Positive, null and harmful results are all limited to the tested recipient configuration.

---

## 5. Material findings

Finding IDs use the prefix **B** so they do not collide with the design's gate IDs (F1, F2, T1 and so on).

### B1 — R/D attachments will almost always lose the source outcome and fix

**Location:** `comparisons.md:41–49`, `comparisons.md:51–63`.

**Evidence:**
- Source records are serialized as "one UTF-8 JSON object with **sorted keys**". The keys are `record_id, task_id, pin, presentation, brief, observations, actions, patch, visible_verification, outcome, raw_trace_id`.
- Sorted, they become `actions, brief, observations, outcome, patch, pin, presentation, raw_trace_id, record_id, task_id, visible_verification` (Appendix B).
- R's attachment is "the character-safe prefix of the serialized record", capped at **8192 bytes**.
- `observations` holds raw tool outputs in event order. A single read of `JsonWriter.java`, the edit target of all four easy source tasks, is about 28 KB.

**Impact:**
- In practice, the 8 KB prefix holds `actions`, `brief` and the first part of `observations`.
- The fields that matter most for reuse are always cut off: `outcome`, `patch`, `visible_verification`, and also `task_id` and `record_id`.
- D is built from "the same bounded R input", so D never sees the outcome either. Its frozen prompt nevertheless tells it to "distinguish observed success/failure from advice".
- Both arms therefore inject experience with no success or failure label. Failed source episodes would look the same as successful ones.
- This weakens R−N, D−N and D−R alike. A null result would most likely reflect this artifact rather than the value of experience reuse.

**Recommendation:**
- Replace sorted-key prefix truncation with a **priority-ordered, per-field byte budget**. For example, within 8192 bytes: brief (≤512), outcome category (≤64), final patch (≤3072), visible verification summary (≤1024), then the tail of actions and observations in the remaining space, each with an explicit truncation marker.
- Keep D's input identical to R's bounded input, so the matched-access property is preserved.
- Add a validator fixture with a realistically sized synthetic record (a ≥28 KB observation). It should assert that `outcome` and `patch` survive in the attachment.

### B2 — Lexical retrieval is fragile, dominated by stop words and biased by record length

**Location:** `comparisons.md:35–40`, `data/arm-contracts.json` (`bank.retrieval`).

**Evidence:**
- The query is the **task brief only**. Each record's retrieval text is **its brief plus up to 4096 bytes of tool-output text**.
- Ranking uses raw Jaccard over unique `[a-z0-9_]+` tokens, with no stop-word removal or stemming.
- Brief-only rankings for both tiers are in Appendix A. The winning overlaps are mostly function words and template words: `and`, `preserve`, `restore`, `reproduce`, `some`, `the`. Margins between the top two candidates are often one or two such tokens.
- Records are much larger than queries, because tool output adds hundreds of unique tokens. Jaccard's union denominator therefore grows with record size, so shorter records win.
- The first tool output in Gson source episodes is likely the same file read, including the license header and imports. The added text therefore mostly inflates the denominator rather than adding discrimination.

**Impact:**
- Retrieval becomes close to arbitrary and depends on record length. Record length plausibly correlates with episode outcome, since early failures and cap exhaustion produce different amounts of tool output.
- D−R is not confounded, because both arms use the same ID. But R−N and D−N then mainly measure "which record happened to be selected". The single oracle-retrieval diagnostic block cannot repair that at study scale.

**Recommendation:** use one of these dependency-free options.
1. **Brief-to-brief BM25** (or overlap coefficient) with a small fixed stop-word list, recorded in the frozen contract.
2. Because the bank holds only **four** records, **freeze the retrieval mapping at protocol freeze** (computed once per bank and logged), and keep raw lexical retrieval as a development diagnostic.

Either way, log every candidate's score and keep the oracle mapping as a separate diagnostic.

### B3 — The 20-request/20-minute cap has no rationale, is not calibrated and has no defined enforcement

**Location:** `comparisons.md:13–20`, `task-and-probe-protocol.md:62–78`, README step 5 ("Fix a small operational calibration repetition count and per-episode cap with a resource rationale").

**Evidence:**
- No rationale for 20 appears in any artifact.
- No solver episode has ever been measured. Domain selection recorded build and evaluation costs, not agent request counts.
- Hard presentations allow edits anywhere in the module, expose only a compile guard and require agents to write their own reproductions. These are the conditions most likely to need more than 20 model calls.
- Calibration runs at the same cap. The decision rule then says a uniform floor leads to a pause for task-supply expansion, **not** a budget increase.

**Impact:**
- A floor on hard tasks could be caused by the cap and then be mistaken for task difficulty. The current rule would lock that confound in.
- There is also no specified mechanism that stops an episode at 20 requests.
  - OpenCode's resolved agent record has a `steps` field (`Agent.Info.steps` in the captured OpenAPI). It limits agent loop iterations, not provider requests, so it would not count retries, compaction or title generation.
  - If the cap is enforced by refusing provider calls, OpenCode's automatic retries could loop.

**Recommendation (consistent with operator decision 5):**
- Run **smoke episodes first** (§7, Phase 0) with a generous cap, for example 60 requests or 45 minutes. Snapshot the candidate (workspace diff hash) after every provider request, so success at 10, 20, 40 or 60 requests can be computed afterwards.
- Choose the operational cap from the observed distribution of requests to first valid candidate, before any treatment run.
- Define enforcement as two layers. First, a request-counting layer (broker or proxy log, or session stats) that is the source of truth. Second, a hard stop that terminates the process group after the counted cap is reached.
- Record the cap-exhaustion state explicitly. OpenCode `steps` can serve as a soft secondary limit.

### B4 — Configuration discovery missed API surfaces that report resolved state

**Location:** `opencode-baseline.md:11–18`, `data/configuration-contract.json` (`resolved_effective_capture`), `data/discovery-commands.json`.

**Evidence:**
- Discovery ran only `opencode --version`, `--help`, `run --help`, `api --help`, `debug config --help` and `service status`, then captured `/api/config`, `/api/info`, `debug config` and `/openapi.json`.
- From the `/api/config` result, the design concluded that resolved effective state is unavailable, so F1 is open.
- The **captured OpenAPI**, however, exposes:
  - `GET /api/agent/{agentID}`, which returns `Agent.Info` {`model`, `request` (provider settings, headers, body), `system` (system prompt), `steps`, `permissions`, `mode`}. This is a resolved per-agent record.
  - `GET /api/model/default`, `/api/skill`, `/api/plugin`, `/api/mcp`, `/api/reference` and `/api/debug/location`: the resolved runtime registries.
  - `GET /api/experimental/session/{sessionID}/instructions/entries`: the instruction entries attached to a session.
  - `GET /api/experimental/session/stats`: aggregate `steps`, `prompts`, `tokens` (input, output, reasoning, cache read/write), `cost` and per-model usage.
  - `GET /api/config/shell`: the shells available to terminal and agent execution.

**Impact:**
- F1's "resolved effective configuration" may be largely closable from installed surfaces.
- TRACE's token and step counts may come partly from session stats. That would leave only provider-request reconciliation, meaning retries and title or summary calls, to an external observer.

**Recommendation:** Make the first instrumentation task a read-only capture of these routes for a fresh sandboxed session. Assemble a per-episode **resolved-state record** from them (agent, model, system-prompt hash, steps, permissions, skills, plugins, MCP, references, instruction entries and location). Validate stats against a known smoke episode. Record any field that is still unobservable as an explicit gap, as the design already requires.

### B5 — Fillers and "retention" labeling have no causal role in a fixed bank

**Location:** `task-and-probe-protocol.md:43–60`, `data/schedule-template.json` (`intervening`, `minimum_delay_episodes`), roster roles for G05/G06.

**Evidence:**
- Every future episode starts a fresh session, workspace and state against a **frozen** bank clone with no feedback, so the two filler episodes cannot change anything the learner sees. The design itself says this "measures delayed access, not autonomous memory aging".
- The fillers still cost 10 requests per bank, which is 120 across 6 banks × 2 strata.
- They also require new task bundles, whitelists, independent endpoints and calibration under PACKAGE.
- Counterbalancing source order and future order similarly only guards against time and provider drift, because the episodes are independent.

**Impact:**
- The fillers add cost and packaging work without evidential value.
- Labeling G05/G06 as "retention" invites them to be read later as H2 retention evidence. In this design they are **same-repository near transfer**, and J01/J02/J04 are cross-repository transfer.

**Recommendation:**
- Drop the fillers from the fixed-bank pilot. Reintroduce intervening work in the closed-loop study, where it can actually interfere.
- Rename the roles to `near-transfer` (G05/G06) and `cross-repo-transfer` (J01/J02/J04).
- Keep order rotation only as a cheap guard against drift.

### B6 — The repeated-sampling comparator (S) is weak on hard tasks, and its sizing no longer has a basis

**Location:** `comparisons.md:79–97`, `data/arm-contracts.json` (S), `data/selector-cases.json`.

**Evidence:**
- Hard presentations expose only the compile guard. The selector is "compile-valid, then visible-check pass count, then earliest", and agent-authored test counts are excluded.
- On hard tasks S therefore selects attempt 1 unless it fails to compile. S−D on hard tasks then compares D with a 19-request N plus a compile fallback.
- On easy tasks the protocol does not say whether S still runs attempt 2 after attempt 1 passes all visible checks.
- S's size (38 requests per task, two attempts of 19) was derived from amortizing D's acquisition and construction cost over a five-task horizon. Operator decision 2 removes that basis.

**Impact:**
- With this weak comparator, the pilot would overstate the value of memory relative to spending more inference.
- The sizing rationale no longer matches the operator's cost stance.

**Recommendation:**
- Re-specify S as a **plain inference-scaling reference**: best-of-k fresh attempts at N's per-attempt cap (for example k = 2 at 20 requests each). Report observed costs rather than claiming a cost match.
- On easy tasks, stop early when the first attempt passes all frozen visible checks. That is the realistic deployable policy.
- On hard tasks, predeclare a stronger selector that needs no model call. Example: run each attempt's `agent-tests/` against both candidates, using the frozen agent-tests runner, and rank by cross-passes, then compile validity, then earliest. Keep recording private oracle coverage separately.

### B7 — The three-versus-six bank rule almost always chooses six; plan the budget accordingly

**Location:** `task-and-probe-protocol.md:71–78`, `analysis-and-gates.md:47–50`.

**Evidence:**
- The rule selects six banks if **any** of the 19 calibrated task/presentation pairs shows mixed completion in its first three runs.
- For a pair with success probability p, the chance of mixed results in three runs is 1 − p³ − (1 − p)³:
  - At p = 0.9 for every pair: 0.271 per pair, so about **0.997** that at least one of 19 pairs is mixed.
  - At p = 0.95: about 0.95.
  - At p = 0.98: still about 0.68.
- Only an almost deterministic roster selects three banks.
- The rule is also driven partly by **source**-task variability, which does not determine the precision of future-task contrasts.

**Impact:**
- The realistic maximum envelope is the six-bank one: 3,528 requests per stratum, 7,056 for both strata. Adding calibration (1,140), VEK calibration (120) and diagnostics (240) gives about **8,556 requests and about 143 hours** of serial cap time before grading.

**Recommendation:**
- Base any replicate rule on **N-arm variability on the future tasks within the stratum**, or simply fix the replicate count for the pilot.
- Given operator decisions 2 and 6, start with three banks in the stratum that shows headroom, and treat further banks as a pilot-extension decision rather than a precision rule.

### B8 — The unchanged-OpenCode comparator (P) is never scheduled; the first milestone diverges from `project.md`

**Location:** `comparisons.md:5–11, 22`, `opencode-baseline.md:28–45`, `protocol.md:31–36`; `project.md` open decision "unchanged OpenCode on validated development tasks…".

**Evidence:**
- P has no tasks, outcomes, schedule entries or measurement plan. The first milestone's smallest delivery is a controlled C1/N episode with the `build` agent, a reduced tool set and a fixed steering subset.
- That choice is defensible:
  - The configured default agent is `plan`, which does not edit.
  - The research repository contains answers.
  - Project-level configuration (Asta, steering references) would leak research context.
- But the result is that "unchanged OpenCode" is never measured on the roster.

**Impact under operator decision 1:**
- Most work will use an unmodified OpenCode installation, so the unmodified install should be the **primary baseline**, not an unmeasured ecological placeholder.
- A sandboxed task workspace outside the repository does not load the project configuration, so it sees only the global configuration. Selecting `--agent build` at invocation changes a runtime option, not the installation. Under those conditions P and N largely converge.

**Recommendation:** Collapse P and N into one **sandboxed unmodified baseline** (§6.2): the unmodified installation, the global configuration, `--agent build` at invocation and a fresh XDG data/state directory per episode. Record every difference from the operator's daily configuration in the resolved-state record (B4), rather than maintaining a separately engineered controlled derivative.

### B9 — Isolation and custody are heavier than the pilot needs, and the gate chain delays any usable prototype

**Location:** `isolation-and-evaluation.md:3–25, 76–81`, `data/boundary-contract.json`, `next-milestone.md`, `data/readiness-gates.json`.

**Evidence:**
- The design requires a "narrow inference-only broker" (provider protocol only, "no … CONNECT proxy"), jailed tool processes, a separate independent custodian and seven ordered packages before the first reuse result.
- The same chain blocks every solver episode until full F1 qualification, including the smoke-type operational runs that would inform caps and tracing (B3).

**Impact under operator decisions 1, 3, 4 and 6:**
- Bubblewrap or a container with controlled path visibility is acceptable.
- Final tasks are held out by design and confirmed by the operator.
- Smoke runs are encouraged.
- The pilot's purpose is to drive the prototype.
- The current gate chain therefore puts in-depth-study rigor in front of the prototype.

**Feasibility note:**
- Replacing the transport of OpenCode's built-in `github-copilot` provider with a custom broker could change provider-specific request shaping, which may affect request classification and billing.
- This is a reason **not** to require the broker in the pilot.

**Recommendation:** §6.5 and §8 give the reduced boundary and gate disposition.

---

## 6. Implications of the operator decisions (re-scoping)

### 6.1 Pilot versus in-depth study

Treat the immediate work as **pilot-v1**: a prototype-driving development study whose results are explicitly development evidence plus one held-out confirmation batch. Keep baseline-v1's full rigor as the specification for the later in-depth study. The two should share schemas and task identities, so pilot data can be compared later. They should **not** be pooled.

**Keep in the pilot** (cheap, and essential to trust any result):
- Candidate-bound grading: grade exactly the exported candidate bytes in a separate workspace, with qualified positive and negative evaluator controls.
- Raw trace archive per episode, together with the resolved-state record (B4).
- No solver path visibility of answers, graders, reference repositories, prior sessions or the research repository.
- Frozen bank during probes; no feedback from probes into memory.
- Terminal records and failure denominators for every started episode.
- Held-out final tasks, never run during development (§6.4).

**Defer to the in-depth study:**
- The protocol-only inference broker.
- Counterfactual deployment accounts and acquisition-amortized cost matching.
- Fillers.
- The six-bank precision planning.
- An independent external custodian.
- Separate easy and hard strata running in parallel (run the stratum with headroom first).

### 6.2 The baseline is unmodified OpenCode in a sandbox

- **Baseline (P/N merged):** the unmodified installed OpenCode with the global configuration only, because the workspace sits outside the repository.
  - Invocation is `opencode run --agent build --format json …`, with an explicitly pinned model.
  - Each episode gets a fresh XDG data/state/cache directory.
  - Required credentials are bound read-only.
  - Before the episode, capture the resolved-state record (B4).
- Tools that should not run in a task episode (web fetch/search, MCP and so on) are disabled through documented permission/configuration rules. These are recorded as declared differences and verified in the resolved-state record. Verify every field against the installed configuration documentation; do not invent fields.
- **Daily prototype track (ecological):** the operator keeps using unmodified OpenCode for real work. A D-style procedural-document memory can be introduced there as the prototype matures, for example through an instruction file or plugin, verified against the installed interfaces. Traces should be logged using the notebook schema, labeled `ecological`, and never pooled with the controlled task results.

### 6.3 Costs

Following operator decision 2:
- Remove acquisition-amortized deployment accounting from the pilot's decision criteria.
- Size S as an inference-scaling reference (B6).
- Keep logging observed costs as before: requests, steps, tokens when emitted, elapsed time and failures. Unknown values stay null with a reason.
- Caps and budgets may be adjusted while the pilot runs. Each adjustment creates a new **protocol version ID**, and results under different versions are reported separately, not pooled.
- Continue the daily provider-budget attestation, since the provider target still applies.

### 6.4 Held-out final tasks (design-held, operator-confirmed)

- Before any calibration or smoke run touches them, the design designates the final instances. These should preferably be newly authored sibling faults for each future role, under the same public contracts.
- Store them outside every path mounted into the solver sandbox, and outside the bank and document construction inputs.
- Commit only a sealed manifest: IDs, hashes and the public contracts.
- The operator records a dated **holdout confirmation** stating that the instances were not run, were not shown to any solver and were not used for selection. It is renewed before the final batch.
- Any development consultation reclassifies an instance as development material, as the design already specifies.
- Authoring agents that see the instances are not solvers. The residual risk is leakage into banks or prompts, which the construction-input check covers.

### 6.5 Isolation with Bubblewrap or a container

**Filesystem.** Mount only:
- a fresh writable task workspace;
- read-only JDK, Maven and sanitized cache;
- the OpenCode binary;
- the minimal global configuration;
- the credential file;
- a fresh state directory.

Do not mount the research repository, home directory, Git object stores, prior session databases or original archives. Qualify this with planted canaries outside the mounts: reads must fail, and the attempts must be archived.

**Network.** OpenCode needs provider access, so full network removal is not possible for the OpenCode process. Options, in order of effort:
1. **Detective control only.** Disable web and MCP tools, run Maven in offline mode with a sanitized `settings.xml`, and audit every trace for network-capable commands (`curl`, `wget`, `git clone/fetch`, online `mvn`, package managers). Any hit invalidates that episode for controlled scoring.
2. **Shell-only network removal.** If the installed shell configuration supports a wrapper shell (`GET /api/config/shell` lists the available shells; verify in a smoke run), run shell-tool commands under `bwrap --unshare-net` while OpenCode keeps provider access.
3. **Container egress allowlist.** A container whose only egress is an allowlisting HTTP(S) proxy for the provider hosts. Verify that OpenCode honors proxy settings during a smoke run.

Record which option is in force in each episode's resolved-state record. Network-canary results (for example, an attempt to fetch upstream Gson source) belong in the smoke-run evidence.

### 6.6 Smoke runs

Smoke runs are encouraged. Label them `smoke` and treat them as development material. Use only source or recovery tasks (G01–G04, G08) and never held-out instances. They supply the data for B3 (cap), B4 (resolved state and stats), B1 (realistic record sizes) and §6.5 (canaries and network audit).

---

## 7. Recommended revised path (pilot-v1)

| Phase | Work | Output / acceptance |
| --- | --- | --- |
| 0. Smoke | Sandboxed unmodified baseline (§6.2) on G01 and G08 easy, then one hard source task. Generous cap and per-request candidate snapshots. Capture resolved state (B4), session stats and export/log. Run canary and network-audit checks. | Requests-to-first-valid-candidate distribution; trace completeness against a known tool/retry episode; observed record sizes; chosen cap and network option; evaluator positive/negative controls on G01. Failures are valid results. |
| 1. Fix contracts | Apply B1 (per-field budget), B2 (BM25 or frozen mapping), B5 (drop fillers, rename roles), B6 (S re-spec and selectors), B3 (cap from Phase 0) and B7 (replicate rule). Update the validator with fixtures for B1 and B2. | `pilot-v1` protocol ID; validator passes with the new fixtures. |
| 2. Hold out finals | Designate or author the final sibling instances, seal their hashes and record the operator holdout confirmation (§6.4). | Sealed manifest plus confirmation record. |
| 3. Calibrate and build banks | Three fresh baseline episodes per source/future task in one stratum. **Reuse the calibration source episodes as the replicate banks**, now acceptable because memory cost is ignored and the configuration is frozen. Build D documents from them. | Calibration table; three banks; D construction logs. |
| 4. Development reuse | N/R/D/S on the five future roles across three banks, plus oracle and mismatch diagnostics. | Development D−R, R−N, D−N and S−D results with helped/harmed counts; diagnostic interpretation. |
| 5. Daily prototype | Introduce the better-performing representation into daily unmodified OpenCode use and log ecologically (§6.2). | Ecological traces and operator assessment; usefulness notes. |
| 6. Held-out confirmation | One predeclared batch on the held-out finals with frozen arms and banks. | Confirmation or contradiction of the development direction; scoped to one recipient. |
| 7. Decide on the in-depth study | Use phases 4–6 to justify and size the full baseline-v1-grade study (second recipient, both strata, more banks, stronger isolation). | Separately approved work item. |

VEK T01/T02 and the OPT03/04 adapters can proceed in parallel with phases 0–3 as separate calibration tracks, as the design already intends.

---

## 8. Gate disposition for the pilot

| Gate | Design status | Recommended pilot treatment |
| --- | --- | --- |
| F1 | Open: effective configuration plus runtime isolation | Split it. **F1a**: resolved-state record from the installed APIs (B4). **F1b**: Bubblewrap/container path isolation with canaries; network option recorded (§6.5). The protocol-only broker moves to the in-depth study. |
| T1 | Open: constellation drift | Keep. Cheap: version plus resolved-state hash per episode. |
| TRACE | Open | Keep. Close with smoke-run reconciliation of session stats, export/log and observed provider requests. |
| PACKAGE | Open | Keep, with the scope reduced by dropping fillers (B5). |
| EVALUATOR | Open | Keep. Essential: candidate-bound grading with positive and negative controls. |
| BUDGET | Open | Keep the daily provider attestation; memory-cost matching removed (§6.3). |
| DIFFICULTY | Open | Phase 3 calibration, using the cap chosen from Phase 0. |
| BANK | Open | Built from calibration source episodes (Phase 3). |
| FINAL | Open: independent custodian | Redefine as design-held, operator-confirmed holdout (§6.4). |
| VEK / OPT | Open | Unchanged; parallel tracks. |
| J03 / PIT | Open | Unchanged; not required for the pilot. |
| F2 | Closed for design | Re-run after the Phase 1 contract changes, with the new fixtures. |
| *(new)* SMOKE | — | Phase 0 evidence: cap, trace, record sizes, canaries. Gates Phase 1. |

---

## 9. Minor findings

1. **Coverage matrix reasons are generic.** In `data/requirements.json`, the per-hypothesis reasons are three canned strings chosen by role. H1 carries the H2 text ("explicit-store comparator/recipient-effect questions…"), although H1's selected element is the S inference-versus-experience comparison. E1–E8 have no individual justification. Give H1, H2, A1 and the "enabling" E-IDs a one-line specific reason each.
2. **Some validator checks are self-referential.** `validate-artifacts.py` compares deployment totals with hard-coded constants (`80+8+5*20`) and checks the future set against a literal, instead of deriving values from `bank.source_requests` and the roster. This is acceptable for design consistency but adds little detection value. Derive the values when contracts change in Phase 1.
3. **Arm-order rotation** across three blocks is an incomplete Latin square: each arm misses one position. This is harmless given the drift-only rationale. Note it so the analysis does not over-read order effects.
4. **The S early-stop rule and the request cap's exhaustion behavior** are unspecified (B3, B6).
5. **The README is very long** (587 lines) and mixes plan, review history, results and save-work bookkeeping. `protocol.md` is a good entry point, so keep pointing implementers there.
6. **Save-work commit is blocked.** Git `user.name` and `user.email` are unset, and 44 files remain staged. `plan_review.md` sits at the repository root rather than with the work item. The operator should configure an identity and commit, and optionally move or link the plan review.
7. **Source-order counterbalancing** (A/B) has no causal role with independent fresh source episodes. It is harmless as a drift guard (see B5).

---

## 10. Remaining open questions for the operator

1. **Stratum priority.** Should Phase 3 start with the hard stratum (headroom for completion effects) or the easy stratum (cost effects, likely ceiling on completion)? The recommendation is to let Phase 0 smoke data decide.
2. **Network option.** Which §6.5 option is acceptable for scored pilot episodes: detective-only audit, shell-only network removal (if the shell wrapper is supported) or a container egress allowlist?
3. **Final instance authoring.** Should the held-out finals be newly authored sibling faults (preferred), or should a subset of existing presentations be reserved before any smoke or calibration run touches them?
4. **Daily memory form.** For the ecological prototype track, should the procedural-document memory be delivered as plain instruction/reference files (no installation change) or as a plugin (closer to a deployable harness component)?

---

## Appendix A — Brief-only Jaccard rankings (stop words not removed)

These rankings use the briefs from `work/initial-domain-selection/data/task-manifest.json` with the design's tokenizer (`[a-z0-9_]+`, lowercase). The actual design appends up to 4096 bytes of tool output to each record, which shrinks all scores further and makes record length dominate (B2).

**Easy presentations:**

| Query | Rank 1 (score, overlap) | Rank 2 | Rank 3 |
| --- | --- | --- | --- |
| G05 | G01 0.154 {and, preserve, valid, zero} | G04 0.036 {valid} | G03 0.034 {and} |
| G06 | G03 0.148 {and, array, members, null} | G01 0.107 {and, preserve, unexpectedly} | G04 0.034 {non} |
| J01 | G02 0.304 {changing, escaping, json, ordinary, output, restore, without} | G04 0.097 {in, json, without} | G03 0.094 {and, of, restore} |
| J02 | G02 0.103 {output, restore, the} | G03 0.088 {and, preserving, restore} | G01 0.057 {and, with} |
| J04 | G01 0.100 {and, are, invalid} | G04 0.032 {strings} | G03 0.031 {and} |

**Hard presentations:**

| Query | Rank 1 | Rank 2 | Rank 3 |
| --- | --- | --- | --- |
| G05-hard | G01-hard 0.269 {and, numeric, ordinary, reproduce, restore, some, symptoms} | G04-hard 0.167 {and, malformed, numeric, reproduce, some} | G02-hard 0.121 {and, behavior, ordinary, reproduce} |
| G06-hard | G03-hard 0.172 {members, null, output, reproduce, the} | G04-hard 0.129 {json, of, reproduce, the} | G02-hard 0.121 {json, output, reproduce, the} |
| J01-hard | G01-hard 0.120 {for, reproduce, values} | G02-hard 0.103 {containing, output, reproduce} | G03-hard 0.074 {output, reproduce} |
| J02-hard | G01-hard 0.185 {and, for, reproduce, some, the} | G02-hard 0.161 {and, behavior, reproduce, text, the} | G03-hard 0.138 {and, preserve, reproduce, the} |
| J04-hard | G04-hard 0.161 {and, malformed, reproduce, some, strings} | G01-hard 0.133 {and, reproduce, some, symptoms} | G03-hard 0.129 {and, output, reproduce, symptoms} |

Some rank-1 choices look semantically sensible (G05→G01, G06→G03, J01→G02). They are nevertheless decided mainly by function and template words, with small margins, so a change of one token or a few hundred bytes of tool output can flip them.

## Appendix B — Sorted-key serialization order

```text
['actions', 'brief', 'observations', 'outcome', 'patch', 'pin', 'presentation',
 'raw_trace_id', 'record_id', 'task_id', 'visible_verification']
```

The 8192-byte prefix used for R (and as D's input) is consumed by `actions`, `brief` and the beginning of `observations`. A single file read in `observations` (JsonWriter.java is 28,319 bytes) pushes `outcome`, `patch` and `visible_verification` past the cap.

## Appendix C — Allowance arithmetic (as designed)

| Item | Requests (= minutes at cap) |
| --- | --- |
| N-only calibration: 18 presentations × 3 + G08 × 3 | 1,140 |
| VEK calibration: 2 × 3 | 120 |
| Diagnostics: ≤ 12 episodes × 20 | 240 |
| Main study per bank: source 80 + documents 8 + N/R/D 300 + S 190 + fillers 10 | 588 |
| Six banks × two strata | 7,056 |
| **Maximum before grading/qualification** | **8,556 (≈ 143 h serial)** |

Under the pilot-v1 path in §7, the following reduce this envelope substantially: dropping fillers, reusing calibration source episodes as banks, starting with three banks in one stratum and re-sizing S. Exact figures depend on the Phase 0 cap.

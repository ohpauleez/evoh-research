---
slug: research-hypothesis-map
status: done
plan_review_attempts: 1
---

# Goal

Establish a source-grounded, testable hypothesis map for an experience-learning, recursively improving agent harness. Use `concept.md` as the primary vision and the approved H1–H9 framing in `project.md` as the starting point. Connect hypotheses to operational definitions, competing explanations, relevant prior work, and the kinds of evidence that could support or falsify them.

Assess the alternative interpretation in `docs/recursive-agent-hypotheses-and-experiments.md`, including its claimed guarantees, numerical results, mechanism descriptions, and extrapolations. Evaluate the additional A1–A6 research candidates without assuming their architectures or conclusions. Distinguish parametric learning, state compression, episodic utility learning, and task-level search from persistent harness improvement.

The result should guide incremental development of a useful OpenCode-based prototype for software engineering and verifiable algorithm optimization. Give particular attention to Harness2 and the compositional-generalization reference in the concept, while allowing simpler or competing approaches to prevail on evidence.

# Instructions

1. **Record inputs and provenance.** Use `read` on `project.md`, `concept.md`, and `docs/recursive-agent-hypotheses-and-experiments.md`. Use `shell` with `git submodule status`, `git -C references/projects/harness2 rev-parse HEAD`, and `git -C references/projects/harness-cg rev-parse HEAD`. Inspect both reference READMEs using `read`; locate relevant implementation and evaluation code with `glob` and `grep`, then read selected files. Preserve reference checkouts and existing staged changes. Create `work/research-hypothesis-map/sources.md` using `patch`, recording access date, URL/path, version or commit, source type, and exact evidence locators. There are no prior completed work inputs.

2. **Build a bounded primary-source evidence set.** Use `webfetch` on the original linked sources for Harness2 (`https://arxiv.org/abs/2610.14224`), MeMo (`https://arxiv.org/abs/2605.15156`), MEM1 (`https://arxiv.org/abs/2506.15841`), MemRL (`https://arxiv.org/abs/2601.03192`), Mem-alpha (`https://arxiv.org/abs/2509.25911`), Qwen-AgentWorld (`https://arxiv.org/abs/2606.24597`), Meta CWM (`https://arxiv.org/abs/2510.02387`), counterfactual world models (`https://arxiv.org/abs/2611.24778`), OpTTA (`https://arxiv.org/abs/2610.35636`), AlphaEvolve (`https://arxiv.org/abs/2506.13131`), and the Alberta Plan (`http://www.incompleteideas.net/Talks/AlbertaPlan.pdf`). The local harness-cg README determines its canonical paper link. Follow available HTML/full-text and official repository links when abstracts cannot establish a claim. Use `websearch` only to locate missing original sources, NetworkIDBD, or an original autonomic-computing/MAPE-K source. For OpenCode extension feasibility, load `skill` with `id: opencode` and fetch `https://opencode.ai/v2/docs/build/plugins` and any necessary linked V2 documentation. Record unavailable, redirected, mismatched, or abstract-only sources explicitly. Do not infer evidence from titles, secondary summaries, or unrelated identifiers. Prioritize these sources; other concept references can be catalogued as deferred rather than expanding into an exhaustive survey. Download a PDF only when needed using `shell` with `curl -L --fail --output ${TMP_ROOT}/<source-id>.pdf <exact-url>` and inspect it with `read` or an available PDF text extractor. Never execute downloaded code. Update `sources.md` with verified identity, mechanism, evaluation scope, limitations, and evidence strength for each source.

3. **Audit the alternative interpretation at claim level.** Create `work/research-hypothesis-map/claim-audit.md` using `patch`. Assign stable C01-style identifiers to the significant factual, mathematical, architectural, numerical, and benchmark claims in the alternative document, with original line/section locators. Include all numerical gains and success thresholds, memory-capacity guarantees, MeMo/MEM1 equivalence, displayed reward update and convergence, generated-reflection utility assignment, residual-reuse assumptions and software applicability, CWM/JEPA compatibility, zero-cost claims, MAPE-K/OaK equivalence, recursion/evaluator claims, and verification scope. Classify each as supported within a stated scope, overstated, contradicted by an inspected source, mathematically unjustified, unverified, or proposed target. Cite `sources.md` IDs and exact source locators, give a corrected bounded claim, and state the experimental implication. Source absence is not evidence of falsehood. Check benchmark semantics against primary benchmark descriptions where needed; if unavailable, label them unverified. Analyze Q ← Q + α(r − Q) as written separately from what MemRL actually implements. Derive the assumptions needed for residual reuse and explain discontinuous execution boundaries without asserting a universal impossibility.

4. **Produce the hypothesis map.** Create `work/research-hypothesis-map/hypothesis-map.md` using `patch`, retaining H1–H9 and A1–A6 identifiers. For each core hypothesis include: bounded operational claim; critical research questions; intervention/update location; strongest simple comparator; observable outcomes and complete-cost measures; minimal falsification experiment; confounders and failure modes; independent evaluation and transfer requirements; primary-source support with locators; and evidence gaps. Cross-reference A1–A6 to their parent hypotheses and identify overlap versus genuinely new discriminating questions. Define durable learning, parametric memory, compact state, episodic utility, world-model prediction, planning value, model routing, task recursion, persistent harness learning, compositional generalization, and operational self-awareness. Separate published evidence, mathematical reasoning, and project proposals. Include an update-location comparison (generator parameters, auxiliary parameters, explicit memory values, compact state, harness artifacts) and a task/generalization split that distinguishes repeated attempts from retained learning.

5. **Connect research to a useful prototype.** Add a prioritized candidate-experiment table to `hypothesis-map.md`: memory/utility comparison, task-versus-harness recursion, selective execution lookahead, routing/review, background scheduling, and options/recovery. Each entry states which hypothesis it discriminates, its minimum useful integration, prerequisites, independent outcome check, and full-cost comparison. Prioritize Java software-engineering and verifiable algorithm workloads; name TypeScript/Python/Rust as alternatives by experimental fit without selecting final repositories or writing detailed protocols. Respect 16–24 GB VRAM, 32–64 GB RAM, provider usage below USD 100/day, and AWS target at most USD 30/day. Model sizes and simultaneous residency are estimates to measure, not assumed feasibility. Record feasible OpenCode extension surfaces supported by inspected V2 documentation, and gaps needing later instrumentation design. Resolve the harness-cg naming question using the actual reference identity. Leave infrastructure provisioning and runtime experiments to later work.

6. **Validate traceability and summarize.** Use `shell` with a small Python standard-library check to verify H1–H9 and A1–A6 coverage, existence of local Markdown links, and that cited source/claim IDs are defined; inspect results and fix issues using `patch`. Manually check that every numerical or paper-specific assertion has an evidence locator or explicit unverified label, and that no execution findings are fabricated. Fill `# Results` with links to the three artifacts, source coverage, significant corrections, unresolved gaps, and implications for `initial-domain-selection` and `experimental-baseline-design`. Do not rewrite their goals or statuses. Leave `# Assessment` to review-work. Hand off by loading `skill` with `id: asta-assistant-review-work` for slug `research-hypothesis-map`; this work is complete only after outcome review.

## Acceptance criteria

- H1–H9 and A1–A6 have traceable definitions, questions, comparators, falsifiers, and evidence gaps.
- Both pinned reference codebases inform the map with concrete file locators; conceptual similarity is not presented as implemented behavior.
- The alternative document's consequential claims and numerical assertions are audited, with unsupported claims distinguished from disproven ones.
- Literature availability and source-identity mismatches are explicit, and no unavailable claim is presented as independently verified.
- Recommendations support incremental daily usefulness, Java-first domain selection, controlled generalization assessment, and separate provider/AWS cost accounting.
- Research synthesis deliverables are documentation in this work directory; papers and similar reference snapshots are stored in `references/papers/` per the user's instruction during execution. No models are trained, cloud resources provisioned, or additional submodules added.

# Results

Current reading guide: the initial and focused-pass results below are dated research history. The [2026-12-01 supplementary handoff](#supplementary-literature-review-and-baseline-handoff--2026-12-01) records the current literature refinements and baseline dependencies. Work-item state is given by current front matter and `project.md`, not historical pending/save-blocker passages.

## Summary

Completed a bounded primary-source and reference-code study for the approved H1–H9 hypotheses and A1–A6 refinements. Produced operational definitions, simple comparators, falsification experiments, evidence gaps, and a prioritized path to a useful Java-first OpenCode prototype. Audited 28 consequential claims in the alternative interpretation. This is source inspection and research synthesis, not experimental validation of the proposed agent.

## Artifacts

- [sources.md](sources.md) — S01–S18 first-pass source/provenance records, supplemented by S19–S30 in the focused second pass, with inspection depth, pinned-code locators, and local reference links.
- [claim-audit.md](claim-audit.md) — C01–C28 first-pass corrections, mathematical clarifications, and C29–C35 focused-pass accounting/interpretation checks.
- [hypothesis-map.md](hypothesis-map.md) — H1–H9 and A1–A6 claims, questions, comparators, falsifiers, outcomes, and prototype priorities.
- [Reference index](../../references/papers/README.md) — 13 PDFs with extracted text and five HTML reference snapshots, original URLs, access date, and SHA-256 hashes.
- [Focused second-pass review](evolutionary-harness-review.md) — evolutionary-search/harness-improvement comparison, Java/OpenCode pilot shortlists, and E1–E8 experiment candidates.
- [Second-pass reference index](../../references/papers/evolutionary-harness-index.md) — ten additional papers, nine pinned HTTP repository snapshots, three project-page snapshots, and a 96-file provenance/hash manifest.
- [Reference collector](collect-search-references.py) — reproducible download/archive procedure for the focused pass.
- [Supplementary literature survey and experimental review](../../docs/lit-survey-and-experimental-review.md) — 2026-12-01 findings on memory interference, plasticity, procedural reuse, archive search, planning, routing and adaptive evaluation; new inspection records are S32–S65, with the direct S66 addition documented below.

## Step-by-step

1. Read project/concept/alternative inputs and verified both submodule commits. Inspected Harness2 recursion, library, OpenCode substrate, and benchmark documentation, plus harness-cg's RLM environment and scored-chain composition. Found that the concept's neurosymbolic paper and harness-cg repository refer to the same MIT CSAIL work.
2. Retrieved the ten planned arXiv abstract pages plus the harness-cg paper found through search. Inspected selected full text for MeMo, MEM1, MemRL, counterfactual world models, OpTTA, and harness-cg, and selected Alberta Plan slides. Inspected official OpenCode V2 plugin documentation, Oak Lab's NetworkIDBD exposition, an IBM autonomic-architecture abstract, and BigCodeBench's primary README. Other literature remains explicitly deferred; the map does not pretend to be exhaustive.
3. Audited numerical and mechanism claims, including the two different LAB benchmarks, MEM1-specific performance ratios, memory-capacity guarantees, MemRL scoring/update assumptions, residual reuse, OpTTA timing/schedule, benchmark semantics, and scoped verification claims.
4. Defined all nine core hypotheses with independent outcomes, transfer conditions, complete cost, and falsifiers. Mapped all six refinements to their parents. Separated generator/auxiliary parameters, compact state, explicit utility, and harness artifacts as update locations.
5. Prioritized explicit memory/utility and bounded task/harness refinement, followed by routing, selective lookahead, background study, and learned options/recovery. Documented feasible V2 extension surfaces and unresolved instrumentation/model feasibility. Java remains preferred; no final repository or workload was chosen here.
6. Validation passed: H1–H9 and A1–A6 coverage; S01–S18 and C01–C28 definitions/references; local Markdown links; all 18 reference-file hashes; and PDF headers for all 13 PDFs. Paper-specific assertions have scoped source locators or explicit unverified labels. Regional prices, thresholds, and local model performance were not inferred.

## Deviations and tool failures

- Reference storage was initially planned under `${TMP_ROOT}/`. During execution the user requested `references/papers/`; all downloaded PDF/text files were moved there, remaining papers downloaded directly there, and five related web snapshots saved there. The reference index and source register record durable paths. This instruction supersedes the temporary-file path in step 2 for future execution.
- The generic do-work artifact convention mentions `data/`, while this approved plan names three Markdown files at the work-directory root. Those exact plan paths were used; shared primary references use the user's designated directory.
- Alberta Plan `webfetch` returned: `Unsupported fetched file content type: application/pdf`. The plan's explicit curl/pdftotext fallback succeeded.
- A search result presented as an IBM blueprint downloaded successfully but inspection revealed a Huebscher/McCann survey. It was correctly labelled secondary and renamed; original-blueprint full text remains unverified. An original IBM architecture abstract supplied bounded primary context.
- The harness-cg README did not supply the requested canonical paper link. Search located arXiv:2611.28298; the paper explicitly linked the reference repository and MIT CSAIL affiliation. This justified the planned missing-source discovery fallback.
- One status-update patch failed before changing files: `patch verification failed: Failed to find expected lines in ${REPO_ROOT}/project.md: (status: ready) — Establish testable hypotheses`. A corrected patch using the full Pending Work line succeeded.
- Plan review occurred in the same agent session and is not independent-review evidence. Outcome review must report the same limitation if no separate reviewer is used.

## Implications for subsequent work

`initial-domain-selection` should choose longitudinal Java repository tasks and independently checked bounded algorithms, with held-out transfer and changed-fact probes. `experimental-baseline-design` should establish an unchanged OpenCode baseline, matched attempts/full-cost controls, separate memory update mechanisms, independent evaluation, and provider/AWS accounting. Both work items retain their goals and pending-plan statuses.

## Focused second pass requested by the user

The user requested further study of evolutionary search and harness improvement after asking why relevant concept references were deferred. Inspected selected primary-paper methods, evaluations, limitations, and pinned source/configuration/result snapshots for OpenEvolve, CodeEvolve, ShinkaEvolve, LEVI, LoongFlow, EvoHarness-RL, Gödel Agent, Prime Agent, and Millennium Harness, with AlphaResearch context and directly linked Continual Harness/GEPA comparators. AlphaEvolve and Harness2 selection/accounting were reinspected. This expands the evidence map; it does not rerun the published experiments or select a final implementation stack.

Findings: CodeEvolve supplies a Java/JFR target-selection pattern; LEVI's diversity/routing/proxy interventions and Shinka's novelty/bandit mechanisms have bounded comparative evidence; LoongFlow's PES cost units need separation. EvoHarness-RL trains coordination rather than rewriting code, and its evaluation protocols/training resource requirements differ from inference-only persistent refinement. Prime and Millennium provide concrete persistence/evaluator-integrity patterns and important limitations. The review adds E1–E8 discriminating experiments and updates C18 and H6–H9 evidence. A descriptive recalculation of CodeEvolve's published hotspot ratios gives mean 15.22×, median 1.85×, and geometric mean 3.48×; these are not application-wide measurements.

All new references were saved directly in `references/papers/`. Nine repositories were inspected through pinned HTTP snapshots, preserving the two-submodule inventory. The new collection contains ten PDFs/text/abstract sets, 27 selected source/document/result snapshots, repository identity/head/tree/README records, and three project pages (96 files). Checks passed for all 96 hashes, nine pinned repository identities/source URLs, S01–S30/C01–C35/H1–H9/A1–A6/E1–E8 coverage and citations, local Markdown links, authored Markdown whitespace, collector Python syntax, and `git diff --check`. `git submodule status` confirmed the same two pinned submodules. The prior Asta save blocker was not retried during this user-directed research pass; the item remains `done` awaiting bookkeeping closeout.

## Supplementary literature review and baseline handoff — 2026-12-01

The user requested a literature-gap review, saved as [lit-survey-and-experimental-review.md](../../docs/lit-survey-and-experimental-review.md), and approved its conceptual and documentation/baseline-handoff refinements. The nine core hypotheses and A1–A7/E1–E8 identities remain the organizing framework. This supplement records literature and design requirements, not learner-effect results or completion of the pending baseline design.

### Evidence and inspection boundaries

- [Source register](sources.md): S32–S65 add URLs, established versions, evidence locators, scope and experimental implications. Selected full text was inspected for REM, *When Continual Learning Moves to Memory*, the Nature plasticity paper and Metis. Other entries retain abstract/targeted-primary-passage depth; S64/S65 remain secondary research leads for this project.
- New primary-source byte snapshots/hashes are not registered in `references/papers/`. The prior focused-pass archive claims above apply to that earlier collection. The supplementary web review is preserved as synthesis, not falsely described as an archived reproduction bundle.
- The [Asta search record](../../docs/lit-survey-and-experimental-review.md#6-asta-search-record-and-retrieval-limitations) documents the broad query's date/criteria problem and export failure, and recovery of the focused three-paper memory result. No complete-coverage claim, unsupported relevance ranking or independent replication is inferred.
- Source-checked REM qualifications matter: its main solve-rate difference is nonsignificant, its document-only comparison is strong, its experience pool is fixed, and its small model sweep suggests recipient-dependent harm. These support comparator selection and uncertainty planning rather than an assumed effect size.

### Updated experimental implications

- Distinguish gradient-updated auxiliary parameters, native dynamic memory state with frozen learned weights, compact generated/context state, explicit procedural/episodic stores and harness artifacts. Metis supplies the native-state distinction.
- Stage unchanged daily OpenCode, conventional retrieval and structured procedural documents before selected outcome-aware or learned memory control. Declare any controlled no-cross-task-memory adaptation of the daily configuration explicitly.
- Separate fixed-bank attribution from closed-loop own-experience accumulation. Counterbalance order where semantics permit, probe earlier-task retention, test relevant-looking procedural mismatch and stale facts, and measure fresh-learning capacity when parameter adaptation is later studied.
- Report beneficial transfer and regressions, recipient/difficulty strata supported by calibration, complete acquisition/construction/update/query/evaluation cost and a declared amortization horizon. Account for repeated-task/repository dependence rather than equating repeated runs with independent tasks.
- Distinguish research-archive retention from active-incumbent promotion, and evaluate transferred artifacts after discovery stops. Track evaluator exposure and reserve independent final assessment.

### Current handoff and validation scope

[experimental-baseline-design](../experimental-baseline-design/README.md) remains `pending-plan`, with expanded inputs, staged-comparison requirements, diagnostics, longitudinal schedules, notebook/cost fields and uncertainty/evaluation boundaries. The [completed Java selection](../initial-domain-selection/README.md) already supplies retention/changed-fact inputs. The [completed stateful VEK follow-up](../verified-event-kernel-stateful-calibration/README.md) supplies connected proofs and fault/run-bound evidence for small T01/T02 empirical calibration; final evaluators, solver isolation, difficulty and scoped wrapper/runner/controller proof gaps remain explicit.

Existing calibration identities, sealed outcomes and historical assessments retain their recorded scope. New task variants, sequences and evaluators require new versioned calibration evidence. Documentation checks for this supplement cover local links, source/claim/hypothesis identifiers and whitespace; they do not requalify Java/VEK artifacts, update Asta document-index metadata or constitute an independent outcome review of the new literature synthesis.

Validation result: **PASS** across the five edited Markdown files, covering 106 local links and three anchors; unique S01–S65 definitions and 34 supplementary inspection records; referenced source/claim/E1–E8 identifiers; H1–H9/A1–A7 coverage; current work statuses; and `git diff --check`. The link check found an absent historical Asta diagnosis document; its former link now explicitly records the missing path without presenting it as an available artifact.

## Direct DR Tulu 2 / DR-Anything source integration — 2026-12-01

At the user's request, added S66 directly rather than creating a work item. The
[primary-source archive](../../references/papers/dr-tulu2-2026-12-01/README.md) preserves the report,
announcement, pinned model card and selected repository recipes with hashes; code is a pinned
[Git submodule](../../references/projects/dr-tulu2/). Inspection is selected full text plus
documentation/configuration review, not training-code audit or experiment reproduction.

Updated the concept with one brief mechanism-focused mention, the source/hypothesis map with H1/H5
implications and H4/H8 distinctions, the literature review with a dated addendum, and baseline inputs
with environment-fidelity, independent-evaluation and complete-cost comparisons. Recorded the real
paper/card-versus-recipe domain-order discrepancy and kept local search-credit savings separate from
training/inference hardware feasibility. Existing hypothesis IDs, work statuses and initial baseline
priority are unchanged. No weights/datasets were downloaded and no training or inference was run.
This direct source addition does not inherit the historical outcome-review verdict as an independent
assessment of S66; archive/link/source-identity checks are recorded in its validation artifact.
The [S66 validation record](../../references/papers/dr-tulu2-2026-12-01/validation.json) checks all
12 source/derived hashes, seven repository snapshots, exact code/card pins, unique S01–S66 IDs
and local links across the ten authored documents. Git whitespace checks also pass.

## Direct Meta-Harness catalog addition — 2026-12-07

At the user's request, added [S67](sources.md#s67--meta-harness-outer-loop-harness-code-optimization)
for the new Meta-Harness citation in `concept.md`. The versioned paper PDF/text, abstract page,
project-page HTML and pinned root README are preserved with a
[separate provenance manifest](../../references/papers/meta-harness-sources.json); the
[code submodule](../../references/projects/meta-harness/) is pinned to
`430235011563837090d9c608f8ab4a72dc053de4`.

Updated the reference catalogs and added a dated literature-inventory entry. Inspection is limited
to the abstract, introduction/Figure 2 and official documentation, not an implementation audit or
benchmark reproduction. Existing hypotheses, work statuses and historical collection counts are
unchanged. This catalog addition does not inherit the historical outcome-review verdict below.

## Direct RSI, memory-harness, and evaluation catalog addition — 2026-12-29

At the user's request, added [S68](sources.md#s68--hyperagents-metacognitive-self-modification)
through [S73](sources.md#s73--roversi-rolling-verified-rsi-from-noisy-batched-feedback) for six new
arXiv references (Hyperagents, CoEvoBench, MemRSI, RSI-Compass, Sage Evolve and RoVeRSI). All six
versioned paper PDFs/text extracts are registered in
[`papers-manifest.json`](../../references/papers/papers-manifest.json) for recreation via
`scripts/fetch_papers.py --text`, with abstract pages, project-page HTML snapshots and pinned root
README snapshots recorded in a
[separate provenance manifest](../../references/papers/rsi-catalog-2026-12-29-sources.json). The
[HyperAgents submodule](../../references/projects/HyperAgents/) is pinned to
`59a68f672dfb92c74aeb7e61535d776fb36e172d`; the other five repositories are pinned via HTTP metadata,
branch-head commit and root README snapshots without adding new Git submodules (and may be added as
submodules later if needed).

Updated the reference catalogs, `concept.md` citations and dated literature-inventory addendum.
Inspection is limited to each paper's abstract, introduction/overview figures and archived root
README, not an implementation audit or benchmark reproduction. Existing hypotheses, work statuses and
historical collection counts are unchanged. This catalog addition does not inherit the historical
outcome-review verdict below.

## Direct Freehand source integration — 2026-12-30

At the user's request, added and synthesized [S74](sources.md#s74--freehand-minimalist-model-directed-harness-comparator)
for Microsoft's Freehand (*Freehand: The Bitter Lesson Comes to Agent Harnesses*, arXiv:2612.02442v2).
The versioned paper PDF/text are registered in
[`papers-manifest.json`](../../references/papers/papers-manifest.json), and the abstract page,
project-page HTML and pinned HTTP repository metadata/head/README snapshots for `microsoft/FreeHand`
(`0a88f41e7122cc23be9a9f427f999850f8e4ae7f`, MIT) are preserved with a
[separate provenance manifest](../../references/papers/freehand-sources.json); no Git submodule was
added. Inspection covers selected full text (§§1–7 and Appendices A–I) plus official project/README
documentation, not a code audit or benchmark reproduction.

Updated `concept.md`, `project.md`, the source register, `hypothesis-map.md` (H2/H5/H7/H8/H9 and A5
minimalist-harness, context self-management, observability-meter and model-tier reversal comparators),
and the literature survey (§11 dated addendum). Recorded key scope boundaries explicitly: Freehand's
OpenCode comparison targets OpenCode `1.19.0`/`1.19.5` (not OpenCode V2 `v2.4.4`/`v2.4.5`), evaluates
single-episode tasks rather than cross-task durable learning, and intentionally delegates sandboxing
and approvals to the host container/VM. Existing hypothesis IDs, work statuses and historical collection
counts are unchanged. This direct integration does not inherit the historical outcome-review verdict below.

# Assessment

## Verdict

accomplished

## Reasoning

The artifacts answer the Goal: all approved hypotheses and candidate refinements have operational questions, competing approaches, falsification comparisons, source support, and explicit evidence gaps. Both pinned repositories supply concrete implementation locators. The claim audit separates scoped author-reported results, unsupported extrapolations, mathematical deductions, and proposed targets, and the prototype recommendations respect Java-first scope and the local/provider/AWS resource envelope.

All named artifacts exist at the explicit plan paths or the user-directed reference directory. The storage and source-discovery deviations are documented. Spot-checks of MemRL Eqs. (3)–(7), its Appendix A assumptions, and OpTTA Eq. (8) match the audit; earlier code and benchmark locators match the source register. Coverage/link/hash checks passed, and `git diff --check` passed. Review corrected the Results' arXiv-page count from eleven planned pages to ten plus the separately located harness-cg paper. Remaining literature and implementation-feasibility gaps are bounded follow-up inputs, not missing evidence presented as findings. This assessment was a same-session disk-based review, not independent human or separate-agent validation.

## Recommended next status

done

# Review Notes

Plan review: approved on attempt 1 after checking the on-disk plan for concreteness, tool fit, dependencies, artifact paths, scope, and realism. Primary-source inspection is bounded, unavailable evidence has an explicit fallback, and implementation experiments remain outside this documentation work item. Review was performed in the same agent session, not by an independent reviewer.

# Save Work

**Indexed on 2026-11-29.** Added this README to `work/index.yaml` with document ID `U3R2EphCSb` using `asta documents --root work add`, and moved the work item into Completed Work in `project.md`. Paused at the user's request for the research and engineering team's review and commit.

**Blocker resolved on 2026-11-29.** The historical diagnosis and verification (recorded at `docs/asta-document-indexing.md`, which is absent from the current checkout) identified read-only host uv directories, heavyweight default PyTorch dependencies, and incorrect `--root` ordering in the shared save-work command. The sandbox wrapper supplies a persistent writable tool store, `asta-documents` 0.4.2 was installed there with CPU-only PyTorch, and the source/generated skill command is corrected to `asta documents --root work add ...`. Real add/list/name-search tests passed inside bubblewrap, and the completed research was subsequently indexed successfully.

Historical failure record:

Closeout is pending Asta document indexing. The installed Asta CLI is version 0.130.0, but `asta documents add` could not install its missing `asta-documents` dependency. First attempt: `error: Could not create temporary file; cause: Read-only file system (os error 30) at path "${HOME}/.local/share/uv/tools/.tmpDZOiYq"`, followed by `Error: Could not find or install asta-documents`. After loading the Asta CLI/documents instructions, a second attempt set writable `UV_TOOL_DIR`, `UV_TOOL_BIN_DIR`, and `UV_CACHE_DIR` under `${TMP_ROOT}/` and added the tool bin directory to PATH; dependency installation timed out after 120000 ms. These temporary paths are tooling/cache locations, not research-reference storage.

Stopped after two failed save attempts per the run workflow. The research item remains `done` in Pending Work so the router will prioritize saving it next. No work index was fabricated, and no commit or move to Completed Work was made. Existing staged submodule entries remain staged. Retry closeout when the document-tool dependency can be installed or is available.

# Initial pilot decision and baseline handoff — revision 2

## Selected pilot

- **Daily/source repository:** Gson `2bc8b5ea5b4a229e07f7823325434c91219633ac`.
- **Transfer repository:** Jackson Core 3.3.0 `65af7eac00362fbf0ef400b6017f88e85e62afd2`.
- **Controlled task structure:** 12 slots, 11 calibrated easy overlays, ten calibrated hard presentations, and J03 as an explicitly unaccepted candidate.
- **Additional task supply:** two accepted historical bugs, reproduced by both adapted Defects4J and direct replay on JDK 21; PIT candidate pools from Gson and Jackson, with semantic/triviality filtering still required.
- **Optimization:** OPT01/02 are evaluator fixtures only. OPT03/04 target actual Gson number scanning and Jackson Base64 encoding; OPT05 is the harder vector-assisted UTF-8 validation target.
- **Provider and execution:** GitHub Copilot, manually monitored. Task/tool execution is offline and outside this research repository; inference transport is separate.

Repository choice remains justified by [repository-selection.md](repository-selection.md). The [revision-2 report](revision2.md) supersedes the earlier readiness claims; [revision-1 selection](data/revision1/selection.md) remains historical evidence.

## Readiness evidence

| Input | Current evidence |
| --- | --- |
| Fault checks and tiers | [Task manifest](data/task-manifest.json), [fault table](data/revision2/fault-detection.json): intended failures and repaired passes; passing hard guards and failing private checks. |
| Exact retention and fact provenance | Reader/tree-writer probes, declared delay/freeze schedule, real older-API observations and labeled planted-memory controls. |
| Task supply | [PIT](data/revision2/pit-trial.json) and [Defects4J](data/revision2/defects4j-trial.json) result records, including failed attempts and accepted endpoints. |
| Evaluator calibration | [Six broken implementations](data/revision2/kernel-controls.json) rejected through the full checker; positive kernels pass. |
| Grounded optimization | [Manifest](data/optimization-manifest.json), exact oracles and [bounded trial timings](data/revision2/optimization-trial.json); final inputs untouched. |
| Offline feasibility and answer inventory | [Isolation audit](data/revision2/isolation-audit.json): outside-project workspaces, OS-disabled network, implementation-free cache and versioned build adaptations. |
| Reproducibility | [Revision-2 validation](data/revision2/validation.json), command logs, source/pin identities and [evidence hashes](data/revision2/evidence-manifest.json). |

These are calibration and feasibility results. They do not establish empirical hard-tier difficulty, durable learning, discovery efficacy, universal correctness, or application-level speedups. All hypothesis coverage is Enabling under the stricter criteria in [evaluation-boundaries.md](evaluation-boundaries.md).

## Supplementary case approved after this calibration

On 2026-11-30 the user approved [VEK — verified event-kernel engineering](../verified-event-kernel-feasibility/case.md) as a separate strongly verified software-engineering track. Its deterministic scheduler/retry core, eight semantic properties, five candidate tasks, JML/OpenJML and independent history checks are captured in the case definition. It awaits [feasibility](../verified-event-kernel-feasibility/README.md) and baseline calibration; the existing 12-slot pilot and its assessed evidence remain the original track's basis. The supplementary definition is a post-assessment scope addition, not an extra result of the completed domain-selection trials.

## First useful milestone (existing pilot)

Run a validated development task under an unchanged OpenCode/Copilot configuration, collecting an independently assessed patch, raw trace, requests/turns/time and available token counts. Then compare explicit provenance-bearing experience reuse with reset/no-retention controls on delayed probes. Keep within-task extra search separate from persistent harness changes.

## Baseline-design requirements

1. Implement solver visibility, fresh contexts, provider/tool network separation and frozen graders. Apply fault/scaffold recipes before exposing a task; exclude this research conversation and all answer material.
2. Freeze a research build profile. Publishing extensions and ProGuard-dependent tests need separate treatment when retaining an implementation-free solver cache; broader suites may require a private build-tool stage.
3. Materialize full independent final suites and agent-created reproduction tests. Keep J03 out of scores until accepted; curate PIT mutants beyond their killed/survived status.
4. Fill the J03 transfer slot with a calibrated Jackson task before a four-task transfer comparison. Measure difficulty and matched-budget outcomes within tiers, then decide whether to expand the historical pool; favor less-studied/recent bugs if expanding. Freeze retention adaptation, enforce intervening episodes and separately compare planted, corrected and absent memory.
5. Establish JMH/repeated timing, workload/profile coverage, untouched final inputs and genuine procedure-composition probes. Current timings are indicative only.
6. Design the research notebook and essential counters; detailed Copilot dollar conversion can wait for team-managed accounting. Preserve separate AWS infrastructure analysis.

The work stops for separate-subagent assessment and team review. No commit is made.

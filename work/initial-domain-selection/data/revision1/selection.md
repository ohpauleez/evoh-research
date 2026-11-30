# Initial pilot decision and baseline handoff — revision 1 (superseded)

## Selected pilot

- **Daily-work anchor:** Gson at `2bc8b5ea5b4a229e07f7823325434c91219633ac`; three concrete open maintenance reports.
- **Controlled source stream:** Gson, four development + two retention + one changed-fact + one recovery specification.
- **Controlled transfer stream:** Jackson Core **3.3.0**, `65af7eac00362fbf0ef400b6017f88e85e62afd2`; four frozen transfer specifications, including a composed validation/escaping task.
- **Bounded Java optimization:** integer top-k and canonical half-open interval union, exact semantics and independent executable references.
- **Reserves:** Commons Lang, then Commons Collections; sparse shortest paths for algorithm expansion; Defects4J as historical-repair infrastructure after JDK 11 setup validation.

This meets the requested one-anchor/two-stream/two-workload small pilot. The anchor overlaps a controlled repository. Gson supplies useful maintenance today, Jackson tests related engineering-procedure transfer through different APIs, and the two exact kernels make search validity independently observable. Source and smoke evidence justify the selection; they do not establish retained learning, model advantage or optimization gains.

## Evidence-backed readiness

| Baseline input | Artifact / state |
| --- | --- |
| Ranked repositories and exact versions | [Repository selection](../../repository-selection.md), [candidate manifest](../../data/repository-candidates.json); two pinned submodules. |
| Daily backlog and 12 controlled task specifications | [Historical task streams](task-streams.md), [historical task manifest](task-manifest.json); nine applicability-checked overlays, G01 failure reproduced. Other failures/assessments pending. |
| Reset, mutation and knowledge boundaries | Historical task manifest and [current evaluation boundaries](../../evaluation-boundaries.md). |
| Correctness contracts, input distributions and final seeds | [Optimization selection](../../optimization-selection.md), [historical optimization manifest](optimization-manifest.json); final inputs not executed. |
| Actual build/CPU/oracle evidence | [Feasibility](../../feasibility.md), [historical execution record](feasibility.json), source/log hashes; no GPU or deductive-proof evidence. |
| Resource bounds and economic scenarios | Serial/4 GiB builds, 2 GiB kernel checks; current regional AWS rates and explicit provider/token assumptions. |
| Engine integration contract | Numeric metrics/artifacts for OpenEvolve; boolean correctness and result-file schema for Shinka; no Java adapter implementation committed to either engine. |

## First useful prototype and next research question

First deliverable: the unchanged daily-working OpenCode configuration can run a **validated development task** and produce an independently assessed patch, build outcome, raw trace and full-cost record. Build this in the baseline-design work, then compare provenance-bearing explicit experience reuse against a reset/no-retention control on independently validated later tasks. Keep task-local extra search separate from retained harness changes, following H1/H7 and the completed research's update-location distinction.

Start with that small comparison. Parametric memory, world-model training, learned model routing, concurrent background search and executable self-modification require further evidence before becoming prototype dependencies. OpenEvolve/Shinka are evaluator-interface candidates, not a final engine choice.

## Required baseline-design decisions

1. Validate G05/G06/J03 failures at the selected pins, validate all test selectors, and confirm non-regressing reference/fixed outcomes. Materialize independent evaluator suites; replace already-fixed tasks explicitly.
2. Separate daily/experimental state for overlapping backlog and retention tasks; freeze task order/knowledge dependencies and final-data access. Public reports and synthetic fault origins remain contamination/confounder disclosures.
3. Record exact OpenCode/model/configuration identities, fixed versus retained state, equal-attempt and complete-cost controls, and a limited initial comparison rather than all H/A/E candidates.
4. Implement a fixed Java compile/correctness/timing boundary and one engine adapter if search is included. Hash oracles, tasks, metric meaning and callback access; candidate code cannot change the fitness definition.
5. Establish JMH or equivalent warmup/forks/repetitions, independent final input evaluation, variation/effect reporting and foreground contention measurement. Current stopwatch reciprocals are setup estimates only.
6. Design token/provider/AWS/local resource ledgers and the research notebook schema: question, protocol, artifact/version, state/split, command/cost, outcome, uncertainty, counterexample, assessment and next decision.

**Completion boundary:** domain selection and bounded feasibility are complete; a comparative learning/search study is not yet ready merely because these manifests exist. The next work item's status and goal are unchanged. Artifacts await review and ordinary closeout; no research commit or cloud provisioning was performed here.

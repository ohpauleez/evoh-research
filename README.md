# EvoH research: an agent harness that learns from experience

Research toward a *higher-order harness*: a coding agent that improves its solutions, its knowledge and its own
operation through experience, directed experimentation and continuous discovery, rather than relying only on larger
pretrained models or more curated data.

The project tests whether **scaling computation instead of data** works for agents. Can computation spent on
exploration, optimization, execution-grounded experience, replay and adaptation produce durable improvements under a
controlled external-data budget? The project aims at two results together: a useful daily-working harness throughout,
and an evidence-backed account of which mechanisms work, under which conditions and at what complete cost, including
what does not work.

The vision is in [`concept.md`](concept.md). The thesis, hypotheses, evidence rules and research progression are in
[`project.md`](project.md).

## The vision: an integrated higher-order harness

The harness composes seven parts, each a research direction with its own hypotheses. None is assumed to help until
experiments show that it does, alone and in combination. A general model supplies prior knowledge and tool use, world
models predict the consequences of actions, memory models integrate learned experience, recursion and discovery
improve both the work and the harness that does it, and autonomic control keeps the system effective within its
resources.

```mermaid
flowchart LR
    goals["Daily work and open-ended goals"] --> control
    subgraph harness["Higher-order harness"]
        control["Autonomic control<br/>monitor, analyze, plan, execute"]
        knowledge[("Shared knowledge<br/>experience, values, artifacts")]
        recursion["Evolutionary harness<br/>task and harness recursion"]
        discovery["Discovery loop<br/>background evolutionary search"]
        world["World models<br/>predict, what-if, simulate"]
        memory["Adaptive memory<br/>small models and stores"]
        learning["Continual learning<br/>and runtime RL"]
        router["Multi-model orchestration<br/>local first, escalate, review"]
        control & recursion & discovery & world & memory & learning & router --- knowledge
    end
    harness --> evaluation["Independent evaluation<br/>tests, invariants, fitness, held-out tasks"]
    evaluation -->|outcomes and cost| knowledge
```

### Evolutionary harness: recursive self-improvement

Following [Harness2](https://github.com/google-research/harness2), the harness separates **task-level recursion**
(searching for a better solution to the current task) from **harness-level recursion** (evolving the prompts, tools,
workflows, memory policies, routing and code that later tasks start from). Candidates are kept in an archive as
stepping stones; keeping one and promoting it to daily use are separate decisions. Neurosymbolic decomposition, as in
[harness-cg](https://arxiv.org/abs/2611.28298), is studied as a route to compositional generalization. Also:
[Meta-Harness](https://yoonholee.com/meta-harness/), [EvoHarness-RL](https://evoharnessrl.github.io/),
[Darwin Gödel Machine](https://arxiv.org/abs/2505.22954). Hypotheses: H7, H8.

### Discovery loop: evolutionary search for problems-in-the-small

An AlphaEvolve-style loop runs in the background, directed by the harness's own work. It explores and optimizes
against fitness functions, invariants, utility functions, verification or open goals such as "make the signal
classification algorithm faster", and it is scheduled by available resources, interactive load and expected benefit
(after the [Sleep framework](https://research.google/blog/the-sleep-framework-a-new-way-for-llms-to-retain-knowledge-in-continual-learning/)).
Discovery is meant to be **democratized**:

- **local-first:** one workstation and a modest budget, not lab-scale compute;
- **for any checkable problem:** any test, invariant, fitness or utility signal, not only curated benchmarks;
- **embedded in daily work:** driven by the problems the agent meets as it works;
- **open and reproducible:** tasks, evaluators, run records and data are published.

The authors of this work also created [universal-evolve](https://github.com/ohpauleez/asta-plugins/tree/universal-evolve), developed in a fork of the
[Asta plugins](https://github.com/allenai/asta-plugins). `universal-evolve` is the project's general discovery engine for programs,
algorithms, models and prompts. Any agent or harness proposes changes, but only the engine's own evaluator scores them,
and held-out finalization seals a run. It provides interoperability with, and exchanges runs with OpenEvolve and ShinkaEvolve. Its `asta-evolve` skills
connect search to Asta's research tools. In the designed workflows, literature search seeds a run and returns when
progress stalls, data analysis and AutoDS auto-discovery choose what model discovery should fit,
[Theorizer](https://allenai.org/blog/theorizer) explains why winners work, and claim checking certifies any "new
record". It is an unreleased development build (Phases 0–3): a literature-search trigger already runs, and the other
workflows are planned for Phase 4. Also:
[AlphaEvolve](https://deepmind.google/blog/alphaevolve-a-gemini-powered-coding-agent-for-designing-advanced-algorithms/),
[OpenEvolve](https://github.com/algorithmicsuperintelligence/openevolve),
[ShinkaEvolve](https://sakanaai.github.io/ShinkaEvolve/), [LoongFlow](https://arxiv.org/abs/2512.24077).
Hypotheses: H6, H1.

### Practical world models

World models are studied as practical tools for software decisions: next-state prediction for lookahead planning,
counterfactual "what if" evaluation, and simulated environments that generate experience for RL. They may predict
decision-relevant outcomes rather than full execution state, and may be layered: a general model with specialists for
a runtime or domain (Java → JVM bytecode → Java PathFinder; Python and its VM, as in CWM), or hierarchies with
separate timescales, as in H-JEPA. They may be learned during daily work (NetworkIDBD, SFT, LoRA, online JEPAs).
Prediction accuracy and planning value are measured separately, against direct execution and symbolic simulation.
Also: [Qwen-AgentWorld](https://qwen.ai/blog?id=qwen-agentworld),
[Meta CWM](https://ai.meta.com/research/publications/cwm-an-open-weights-llm-for-research-on-code-generation-with-world-models/),
[H-JEPA](https://h-jepa.com/), [Counterfactual World Models](https://arxiv.org/abs/2611.24778v1). Hypothesis: H4.

### Adaptive memory

Memory may be a small adaptive model, not only a store. Gradient-trained auxiliary memory
([MeMo](https://arunv3rma.github.io/blogs/memo/)), native memory state with frozen weights
([Metis](https://arxiv.org/abs/2607.26760)), learned compact state ([MEM1](https://mit-mi.github.io/mem1-site/)),
explicit episodic and procedural stores, and hybrids differ in capacity, correction and cost, so each is a separate
condition. A central question is when memory hurts: partly relevant experience, stale procedures and the recipient
model's strength can turn correct retrieval into regressions ([REM](https://arxiv.org/abs/2610.27377)). Structured
experience documents are the inexpensive baseline that learned memory must beat. Hypothesis: H2.

### Continual learning and runtime RL

Experience should drive learning, learning should drive knowledge, and knowledge should drive decisions. Inspired by
OaK and the [Alberta Plan](http://www.incompleteideas.net/Talks/AlbertaPlan.pdf), the project studies runtime RL over
memory and harness decisions ([MemRL](https://arxiv.org/abs/2601.03192), [Mem-α](https://arxiv.org/abs/2509.25911))
against supervised, heuristic and bandit alternatives, and distillation without weight updates
([ExpeL](https://arxiv.org/abs/2308.10144), [ACE](https://arxiv.org/abs/2510.04618)). Long task streams measure
retention and plasticity together: forgetting, negative transfer,
[loss of plasticity](https://www.nature.com/articles/s41586-024-07711-7) and early-experience lock-in. Hypotheses:
H1, H3.

### Multi-model orchestration

Model tiers favor a small local world model, general model and memory model before escalating to a provider, with
learned routing ([RouteLLM](https://arxiv.org/abs/2406.18665), [Switchyard](https://github.com/NVIDIA-NeMo/Switchyard))
and cross-checking and adversarial review by different model families. Compact specialists trained by RL in locally
served environments ([DR Tulu 2](https://allenai.org/blog/dr-tulu2)) are candidate components, and
[LIFE](https://arxiv.org/abs/2604.12874) pursues similar incremental, energy-efficient goals. Model sizes and
co-residency follow measured hardware feasibility. Routing and review must improve independently assessed outcomes
after their overhead and correlated errors are counted. Hypothesis: H5.

### Autonomic control

A MAPE-K controller (monitor, analyze, plan and execute over shared knowledge), enhanced with online learning, keeps
the harness self-configuring, self-healing, self-optimizing and self-learning in observable ways. Self-awareness
means measurable self-assessment: calibrated estimates of capability, uncertainty, resource state and failure.
Critical transitions get explicit rules or checkable invariants; other decisions may be learned. OaK and MAPE-K are
evaluated as distinct ideas. Also:
[IBM autonomic computing](https://research.ibm.com/publications/autonomic-computing-architectural-approach-and-prototype).
Hypothesis: H9.

## Research approach

### Hypotheses

| | Core hypothesis |
|---|---|
| H1 | At a fixed external-data budget, computation spent on exploration, replay and adaptation improves future performance more than the same computation spent only on immediate inference. |
| H2 | Small adaptive models are more effective agent memory than conventional episodic storage and retrieval. |
| H3 | Runtime RL over memory and decisions improves long-horizon performance beyond retaining more history. |
| H4 | Learned transition models and counterfactual simulation improve real decisions and reduce exploration cost. |
| H5 | Local-first models, selective escalation and cross-model review improve outcomes per unit cost over fixed routing. |
| H6 | A task-directed background discovery loop produces verified improvements that justify its resource use. |
| H7 | Evolving the harness improves future tasks beyond task-level solution search alone. |
| H8 | Memory, world models, RL and recursive search together produce benefits beyond their isolated contributions. |
| H9 | A learning-enhanced MAPE-K controller adapts, recovers and optimizes resources while preserving critical properties. |

The [refinements A1–A7](project.md#additional-candidate-hypotheses-and-experiments) sharpen these hypotheses into
discriminating experiments. The [hypothesis map](work/research-hypothesis-map/hypothesis-map.md) gives each a bounded
claim, its simplest comparator, a minimal falsifying experiment and its evidence gaps. The
[claim audit](work/research-hypothesis-map/claim-audit.md), [source register](work/research-hypothesis-map/sources.md)
and [literature survey](docs/lit-survey-and-experimental-review.md) record the evidence behind them.

### How evidence is judged

- **Learning, not just search.** Gains from more search on the current task are kept apart from learning that
  improves later tasks after adaptation stops, with equal-budget repeated sampling
  ([Large Language Monkeys](https://arxiv.org/abs/2407.21787)) as the control.
- **Matched budgets, full cost.** Costs count exploration, replay, training, simulation, evaluation, storage, local
  hardware, provider calls and rented machines, over a declared horizon in which they must be repaid.
- **Independent evaluation.** A repeatedly consulted evaluator is development evidence. DEV, HOLDOUT and VAULT tasks
  are separate, and evaluator exposure is recorded.
- **Transfer and regressions** are reported separately, by recipient model and task difficulty where coverage allows.
- **Negative results count:** null and harmful effects and grader defects are recorded as carefully as gains.

### A discovery-driven process

The harness is built with the process it is meant to support. Each step is a work item in a research notebook:
study prior work, state a falsifiable hypothesis, run the experiment, have the outcome reviewed independently (by a
fresh-context agent or another model family) and let the evidence choose the next step. The work runs on OpenCode
with agent skills (Asta research tools, Alloy, TLA+, OpenJML). [`project.md`](project.md) tracks the program,
[`work/`](work/) holds one directory per work item ([`work/index.yaml`](work/index.yaml)), and each prototype's
handoff notes record what is verified, open and limited. The research progresses in five stages:

1. A hypothesis and evidence map; task streams and optimization workloads. **Done.**
2. Reproducible OpenCode baselines and instrumentation, with unchanged OpenCode as the comparator. **Done (pilot).**
3. Mechanisms added one at a time, with controlled comparisons. **Under way.**
4. Task discovery compared with persistent harness improvement, then interactions and sustained adaptation.
   **Next:** a persistent-archive stream and the retained-learning test on HOLDOUT tasks.
5. Measured usefulness, transfer, reliability and full cost decide what is integrated.

## Status and findings

As of 2026-12-17:

| Part | Where it stands |
|---|---|
| Evolutionary harness | **Prototyped.** Prototype A ports Harness2's recursion to OpenCode. Prototype B adds an archive, inheritance across tasks, ablation and add-one interventions, and a gate for daily use. Its mechanisms run live on DEV tasks; the held-out retained-learning test has not started. |
| Discovery loop | **Engine in development.** universal-evolve Phases 0–3 (above). Prototype B has metric-scored tasks and a scheduler that yields to interactive work, but no discovery loop runs inside the harness yet. |
| World models | **Literature only.** Source register and claim audit; no model built or trained. |
| Adaptive memory | **Explicit memory piloted.** A daily memory tool and a 2×2 experience study. Memory as a small model has not started. |
| Continual learning and RL | **Heuristic learners.** Prototype B learns single harness-side decisions (visibility, allocation, parent choice) and keeps heuristic experience values. No RL policy or weight update has been evaluated. |
| Multi-model orchestration | **Fixed roles.** Role-specific models, cross-family judges and author-model comparisons. No local models or learned routing. |
| Autonomic control | **Foundations.** Budgets, required checks, crash recovery and TLA+-checked state commits. No learned control or calibrated self-assessment. |

Shared foundations: [Java task streams and optimization workloads](work/initial-domain-selection/README.md),
OpenJML-verified [event-kernel tasks](work/verified-event-kernel-stateful-calibration/README.md), the
[pilot baseline design](work/experimental-baseline-design/README.md), stock-OpenCode
[runtime qualification](work/pilot-runtime-qualification/README.md) and a frozen
[DEV/HOLDOUT/VAULT manifest](work/evoh-p-track/assignment/manifest.json).

Findings so far come from small, development-scale studies; none is yet a retained-learning result.

1. **The harness decides the outcome.** With a fixed evolved harness, Luna `#medium` replicates agreed on the
   hidden-test result in 10 of 10 task-arm cells; stock runs split ([Prototype A handoff](prototypes/evoh-a/HANDOFF.md)).
2. **A harness can be confidently harmful, and model judgments miss it.** A model judge rated a harmful harness
   higher on correctness, and a label-free selector chose the worse run in 3 of 7 informative decisions.
3. **Explicit experience reuse showed no benefit at pilot scale.** The lesson loop changed the full-pass rate by
   +0.07 (95% CI −0.05 to +0.19) without state views and by −0.10 (−0.19 to −0.02) with them
   ([Phase 4 results](work/evoh-p-track/studies/RESULTS.md)).
4. **Context placement changes cost.** State rendered into the system prompt cut the cached input share from 0.92
   to 0.47–0.63; rendered after the history, it kept 0.91–0.94 ([Phase 4b pilot](work/evoh-p-track/p4b_pilot/RESULTS.md)).
5. **Measure the measurement.** A calibration on project-authored Java tasks found no accepted solve-rate separation
   between GPT-6 Luna and GPT-6.1 Sol, and one task's original grader had falsely rejected five valid designs
   ([calibration](work/capability-frontier-calibration/README.md), [audit](work/concurrency-grader-audit/README.md)).
6. **Prototype B's mechanisms run live end to end** ($116 of provider spend), including archive inheritance, add-one
   contrasts that found three supported components, and a stream's first lessons from its own evidence. Opus `#high`
   wrote harnesses at 0.45× the cost of `#xhigh`, with tied outcomes on 5 of 6 paired stages
   ([Prototype B handoff](prototypes/evoh-b/HANDOFF.md)).

## Prototypes and tools

The prototypes are test beds for the hypotheses, not the vision itself. [OpenCode](https://opencode.ai) v2.4.4 is
the working harness; an OpenCode extension is an acceptable project outcome.

- **Prototype A** ([`prototypes/evoh-a/`](prototypes/evoh-a/README.md), frozen): a deliberately simple first
  evolutionary harness. It is a faithful Harness2 port for Java repository tasks with an evidence analyzer, lesson
  library and allocator, plus the daily-memory and executor-state extensions of the
  [P-track](work/evoh-p-track/README.md). Live studies: [handoff](prototypes/evoh-a/HANDOFF.md).
- **Prototype B** ([`prototypes/evoh-b/`](prototypes/evoh-b/README.md)): the current platform, an archive-based
  evolutionary harness around frozen models, built from an OpenCode plugin and a Python sidecar. Research streams
  evolve harness trees over block-frozen task blocks; an experimental daily lane adds memory, dispatch of autonomous
  runs and operator-selected promotion. Its [design](docs/evoh_prototypeB.md) defers world models, local-first
  routing, memory as a model, background discovery and weight training. Status: [handoff](prototypes/evoh-b/HANDOFF.md).
- **universal-evolve** ([branch](https://github.com/ohpauleez/asta-plugins/tree/universal-evolve)): the discovery
  engine described above, developed outside this repository.

To try Prototype B, see its [README](prototypes/evoh-b/README.md) for research streams and
[`INSTALL.md`](prototypes/evoh-b/INSTALL.md) with [`DAILY_CONTRACT.md`](prototypes/evoh-b/DAILY_CONTRACT.md) for
daily use. It needs OpenCode v2.4.4, Bun, Python 3.12+, `uv` and Bubblewrap, plus Java 21 and Maven for Java tasks.
Clone with `git clone --recurse-submodules` when you need the pinned Gson or Jackson checkouts.

## Domains and resources

- **Domains:** general software engineering and verifiable algorithm optimization, Java first. Repository tasks
  come mainly from Gson (mined, reverse-applied, fault-injected and log/profiling tasks), with Jackson Core selected
  for cross-repository transfer. Optimization targets include Gson number scanning, Jackson Base64 encoding and
  vector-assisted UTF-8 validation, and there are OpenJML-verified event-kernel tasks. TypeScript, Python and Rust
  are used where they fit an experiment better; Prototype B also runs command tasks in any language.
- **Resources:** one workstation with a 16–24 GB GPU and 32–64 GB of RAM; provider usage under USD 100 per day; and
  rented machines (such as AWS) at USD 30 per day at most, accounted separately. Model sizes, quantization and
  co-residency follow measured feasibility.

## Repository layout

| Path | Contents |
|---|---|
| `concept.md`, `project.md` | Vision; thesis, hypotheses, evidence rules, progression and open decisions |
| `docs/` | Literature survey, alternative hypotheses, prototype designs |
| `work/` | The research notebook: one folder per work item, with protocols, scripts, data summaries and results ([`work/index.yaml`](work/index.yaml)); the hypothesis map is in `work/research-hypothesis-map/` |
| `prototypes/evoh-b/` | Prototype B: `core/` (Python), `plugin/` (TypeScript OpenCode plugin), `policies/`, `tests/`, `formal/` |
| `prototypes/evoh-a/` | Prototype A, frozen |
| `references/papers/` | Index of the papers and source snapshots the work relies on (PDFs are fetched, not stored) |
| `references/projects/` | Referenced codebases as pinned git submodules (Harness2, harness-cg, OpenEvolve, ShinkaEvolve, LEVI, EvoHarness-RL, Gson, Jackson, ...) |
| `scripts/` | Data and paper download tools |
| `.opencode/` | Vendored agent tooling: skills, plugins and steering documents |

## Data

Code, documents and every study's summaries (per-run metrics in `progress.jsonl`, reports, analyses,
learning stores) are plain files in git. Bulk data is in zstd archives, listed with SHA-256 in
[`scripts/data_manifest.json`](scripts/data_manifest.json):

- **In the repository:** the task bundles (about 3 MB). `work/evoh-p-track/tasks-dev.tar.zst` holds the
  70 DEV and unassigned P-track tasks, `work/evoh-a-pilot/tasks.tar.zst` the pilot tasks, and
  `work/evoh-p-track/heldout.tar.zst` the 21 HOLDOUT and VAULT tasks (see below).
- **GitHub Release assets** (release `data-2026-12-07`; exact sizes in the manifest): the run data of every study
  (event streams, trajectories, diffs, T0 and hidden-test logs, provider traffic, sidecar state).

```bash
scripts/fetch_data.py list                       # what exists, and what is present locally
scripts/fetch_data.py tasks                      # extract the DEV task bundles
scripts/fetch_data.py fetch rqa1.tar.zst --extract
scripts/fetch_data.py fetch --all --extract      # all run data (sizes are listed in the manifest)
scripts/fetch_papers.py --text                   # the reference papers and their text extracts
```

Each `DATA.md` (for example [`work/evoh-p-track/DATA.md`](work/evoh-p-track/DATA.md)) describes its
archives. Extracted working copies are git-ignored.

### HOLDOUT and VAULT tasks

The P-track assignment ([`work/evoh-p-track/assignment/manifest.json`](work/evoh-p-track/assignment/manifest.json))
reserves 12 HOLDOUT and 9 VAULT tasks for unbiased evaluation. Their hidden tests and reference fixes
are published so that experiments can be recreated, but only inside `heldout.tar.zst`, so that scans
and crawls of the repository do not read them as text. Publishing them still creates a contamination
risk: when evaluating on them, prefer models released before this repository became public, and never
extract them where a model or agent under development can read them
(`scripts/fetch_data.py tasks --heldout` prints the same warning).

## History

The git history was rewritten on 2026-12-07 for public release: the large archives, the raw run
folders, and the paper PDFs were removed from every
commit, the held-out rows of the fault-injection supply logs moved into `heldout.tar.zst`, and the
held-out bug locations named in the fault-injection run logs were replaced by a placeholder. Commit
ids therefore differ from those recorded in study files (`code_version.jsonl`).

## General setup

Make sure to `python3 -m venv .venv` and `.venv/bin/pip install /path/to/universal-evolve`,
or install it with `uv tool install /path/to/universal-evolve`

## License

Code is licensed under the [Apache License 2.0](LICENSE). Data, results and documents are licensed under
[CC BY 4.0](LICENSE-DATA.md). Third-party material keeps its own license: the submodules under
`references/projects/`, the source snapshots under `references/papers/`, the vendored agent tooling
under `.opencode/` (skills and plugins), and the Gson sources inside the task bundles (Apache License 2.0). See [`CITATION.cff`](CITATION.cff) to cite this work.

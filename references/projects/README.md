# Research code references

These repositories are Git submodules pinned for research. The [source register](../../work/research-hypothesis-map/sources.md) records inspection depth and evidence locators; the [focused review](../../work/research-hypothesis-map/evolutionary-harness-review.md) compares evolutionary-search and harness-improvement approaches.

| Submodule | Upstream | Pinned commit | Research role |
| --- | --- | --- | --- |
| [harness2](harness2/) | https://github.com/google-research/harness2 | `6868817518876de8fd170c6a8354daca273b6191` | Task-level and persistent harness-level refinement; OpenCode integration reference. |
| [harness-cg](harness-cg/) | https://github.com/alexzhang13/harness-cg | `5272afdcb25a156c1b9b89cb479ae0604af249d7` | Compositional generalization, model training within harnesses, and solver composition. |
| [openevolve](openevolve/) | https://github.com/algorithmicsuperintelligence/openevolve | `01cb16ad23d40de836f58ecaf9283318bd4d52c6` | Baseline evolutionary engine, archives, islands, and evaluator integration. |
| [shinkaevolve](shinkaevolve/) | https://github.com/SakanaAI/ShinkaEvolve | `d9d53e81591ff585275bf65145a88245d05a0db6` | Parent selection, novelty filtering, adaptive model selection, and search workflows. |
| [levi](levi/) | https://github.com/ttanv/levi | `341bd17d78c85441502d1d20663755d7748e9902` | Diverse initialization, behavioral archives, mutation routing, and proxy evaluation. |
| [prime-agent](prime-agent/) | https://github.com/PrimeIntellect-ai/prime-agent | `546aacfa3ed50e89bea6bd535909b74f2eb2d189` | Persistent harness state, refinement, provenance, and recovery. |
| [gson](gson/) | https://github.com/google/gson | `2bc8b5ea5b4a229e07f7823325434c91219633ac` | Public-Java daily anchor and controlled source task stream; domain-selection build evidence. |
| [jackson-core](jackson-core/) | https://github.com/FasterXML/jackson-core | `65af7eac00362fbf0ef400b6017f88e85e62afd2` | Jackson Core 3.3.0 release; controlled cross-repository transfer stream with stable release parent. |
| [defects4j](defects4j/) | https://github.com/rjust/defects4j | `8c16da8230843cdc918eaf4ddb449637f02b83c6` | Pinned historical bug metadata/framework; revision-2 modern-JDK framework and direct-replay trials. |
| [continual-harness](continual-harness/) | https://github.com/sethkarten/continual-harness | `3cf048511c1f488ad72a689dd4b7bb03d80204bf` | Framework for online adaptation of self-improving agents; detailed source inspection pending. |
| [LoongFlow](LoongFlow/) | https://github.com/baidu-baige/LoongFlow | `945c78bc1554f8281aac40320b3599bd68d528d7` | Directed evolutionary-search reference from the project concept; detailed source inspection pending. |
| [dr-tulu2](dr-tulu2/) | https://github.com/allenai/dr-tulu2 | `b2ab734c3dc6c3a3925002249b392cd0c769aedc` | Compact research policy and DR-Anything local-environment training reference (S66); selected READMEs/recipes inspected, no training or inference run. |
| [EvoHarness-RL](EvoHarness-RL/) | https://github.com/EvoHarnessRL/EvoHarness-RL | `1c1e63a22351ee7d4cf06d339e7115ac70a6f33a` | Learned BPE workspace coordination and experience-bank reference (S24); matches the selected source snapshots inspected for the focused review. |
| [meta-harness](meta-harness/) | https://github.com/stanford-iris-lab/meta-harness | `430235011563837090d9c608f8ab4a72dc053de4` | Outer-loop harness-code search using filesystem access to prior candidates, scores and execution traces (S67; added 2026-12-07); root README inspected, implementation not audited or run. |
| [HyperAgents](HyperAgents/) | https://github.com/facebookresearch/HyperAgents | `59a68f672dfb92c74aeb7e61535d776fb36e172d` | Self-referential task-agent and meta-agent evolution extending DGM with metacognitive self-modification (S68; added 2026-12-29); root README inspected, implementation not audited or run. |

After cloning the parent project, initialize its references:

```bash
git submodule update --init --recursive
```

Inspect the recorded checkouts with:

```bash
git submodule status
```

When changing a reference version, record the new commit and update the corresponding evidence locators and experiment provenance.

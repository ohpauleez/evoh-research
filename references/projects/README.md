# Research code references

These repositories are Git submodules pinned to the commits inspected for the research. The [source register](../../work/research-hypothesis-map/sources.md) records inspection depth and evidence locators; the [focused review](../../work/research-hypothesis-map/evolutionary-harness-review.md) compares evolutionary-search and harness-improvement approaches.

| Submodule | Upstream | Pinned commit | Research role |
| --- | --- | --- | --- |
| [harness2](harness2/) | https://github.com/google-research/harness2 | `6868817518876de8fd170c6a8354daca273b6191` | Task-level and persistent harness-level refinement; OpenCode integration reference. |
| [harness-cg](harness-cg/) | https://github.com/alexzhang13/harness-cg | `5272afdcb25a156c1b9b89cb479ae0604af249d7` | Compositional generalization, model training within harnesses, and solver composition. |
| [openevolve](openevolve/) | https://github.com/algorithmicsuperintelligence/openevolve | `01cb16ad23d40de836f58ecaf9283318bd4d52c6` | Baseline evolutionary engine, archives, islands, and evaluator integration. |
| [shinkaevolve](shinkaevolve/) | https://github.com/SakanaAI/ShinkaEvolve | `d9d53e81591ff585275bf65145a88245d05a0db6` | Parent selection, novelty filtering, adaptive model selection, and search workflows. |
| [levi](levi/) | https://github.com/ttanv/levi | `341bd17d78c85441502d1d20663755d7748e9902` | Diverse initialization, behavioral archives, mutation routing, and proxy evaluation. |
| [prime-agent](prime-agent/) | https://github.com/PrimeIntellect-ai/prime-agent | `546aacfa3ed50e89bea6bd535909b74f2eb2d189` | Persistent harness state, refinement, provenance, and recovery. |

After cloning the parent project, initialize its references:

```bash
git submodule update --init --recursive
```

Inspect the recorded checkouts with:

```bash
git submodule status
```

When changing a reference version, record the new commit and update the corresponding evidence locators and experiment provenance.

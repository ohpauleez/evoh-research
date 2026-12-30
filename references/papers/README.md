# Papers and reference snapshots

**Not redistributed:** the paper PDFs and their `pdftotext -layout` extracts are not in this repository. `scripts/fetch_papers.py --text` (from the repository root) downloads each PDF from the URL listed below, checks it against the SHA-256 recorded here and in [`papers-manifest.json`](papers-manifest.json), and rebuilds the extract (identical with Poppler 24.02.0), so the links and line references in the research notes resolve again. One upstream source snapshot, `alpharesearch-source-evolve_agent__reward_model.py-e6d64542ff2b.txt`, had a hard-coded third-party API key; it is replaced by `***REDACTED-THIRD-PARTY-KEY***`, so that file no longer matches its recorded SHA-256.

Research references are stored here, as requested. Code references live in the Git submodules under `../projects/`. Access date for this collection: **2026-11-29**. PDF names include arXiv versions where available; associated `.txt` files are pdftotext extracts, which can lose mathematical layout.

The [research source register](../../work/research-hypothesis-map/sources.md) records the actual inspection depth, evidence locators, and limitations. Having a full PDF here does not imply its complete contents were reviewed. SHA-256 values identify the downloaded bytes.

The [evolutionary-search and harness-improvement index](evolutionary-harness-index.md) adds ten papers, pinned HTTP snapshots from nine repositories, and related project pages from the focused second pass. Its manifest records exact source-file provenance and hashes.

The [initial domain-selection archive](initial-domain-selection/README.md) adds bounded public-Java repository/benchmark snapshots, semantic references, and timestamped resource-pricing data; its source register separates inspection from execution.

The [DR Tulu 2 / DR-Anything archive](dr-tulu2-2026-12-01/README.md), accessed **2026-12-01**,
adds S66's technical report, announcement, pinned model card and repository recipes. Its manifest
preserves versions/hashes and its reading note records selected inspection, cost scope and an
unresolved publication/release training-order discrepancy. No model weights or datasets were downloaded.

The **2026-12-07** Meta-Harness addition (S67) preserves the versioned paper PDF/text, abstract page,
project-page HTML and pinned repository README. Its [provenance manifest](meta-harness-sources.json)
records URLs, version/commit, hashes and extraction limits. This is bounded source cataloging,
not an implementation audit or benchmark reproduction; code lives in the
[meta-harness submodule](../projects/meta-harness/).

The **2026-12-29** RSI, memory-harness, and evaluation catalog addition (S68–S73) preserves versioned
paper PDFs/text extracts, abstract pages, project-page HTML snapshots and pinned root README snapshots
for Hyperagents, CoEvoBench, MemRSI, RSI-Compass, Sage Evolve and RoVeRSI. Its
[provenance manifest](rsi-catalog-2026-12-29-sources.json) records URLs, versions/commits, hashes and
extraction diagnostics. This is bounded source cataloging, not an implementation audit or benchmark
reproduction; HyperAgents code lives in the [HyperAgents submodule](../projects/HyperAgents/), while
the other five repositories are tracked via pinned HTTP metadata/head/README snapshots and may be added
as submodules later if needed.

The **2026-12-30** Freehand source integration (S74) preserves the versioned paper PDF/text, abstract
page, project-page HTML and pinned HTTP repository metadata/head/README snapshots for `microsoft/FreeHand`.
Its [provenance manifest](freehand-sources.json) records URLs, version/commit, hashes and extraction
diagnostics. Selected full text and root documentation were inspected for hypothesis-map synthesis; this
is not an implementation audit or benchmark reproduction, and no Git submodule was added.

## Papers and slides

| Source | Local PDF / extracted text | Original URL | PDF SHA-256 |
| --- | --- | --- | --- |
| Harness2 | [PDF](harness2-2610.14224v1.pdf) / [text](harness2-2610.14224v1.txt) | https://arxiv.org/pdf/2610.14224v1 | `440be1f694f3b0fdfb8e612e9b2288ff0d8ab38641cfd1064fd77052ba360282` |
| harness-cg | [PDF](harness-cg-2611.28298v1.pdf) / [text](harness-cg-2611.28298v1.txt) | https://arxiv.org/pdf/2611.28298v1 | `b03c7f38b8eaa12fd5152b7c1fe88eb51e0d299a29a02203a08940457549d67d` |
| Meta-Harness (S67; accessed 2026-12-07) | [PDF](meta-harness-2603.28052v1.pdf) / [text](meta-harness-2603.28052v1.txt) | https://arxiv.org/pdf/2603.28052v1 | `7d9b90f53a9f4801a090f1a4acb843340cde81e4f865f97d53fff2a6a570eb73` |
| Hyperagents (S68; accessed 2026-12-29) | [PDF](hyperagents-2603.19461v2.pdf) / [text](hyperagents-2603.19461v2.txt) | https://arxiv.org/pdf/2603.19461v2 | `ad3e7ec49f316e0feb00e9994785b618308e47ea5c3ed53b90cd4642d3af2619` |
| CoEvoBench (S69; accessed 2026-12-29) | [PDF](coevobench-2611.27116v1.pdf) / [text](coevobench-2611.27116v1.txt) | https://arxiv.org/pdf/2611.27116v1 | `7555e5f8f2041a7ea2fa8904643a73ab21f986f5685b12fafefd9451fd8a45b8` |
| MemRSI (S70; accessed 2026-12-29) | [PDF](memrsi-2611.36706v2.pdf) / [text](memrsi-2611.36706v2.txt) | https://arxiv.org/pdf/2611.36706v2 | `961d01c9bbd69cb2cf3e5d7de180ad455ed4441551de9d28ee87c013db4a74a5` |
| RSI-Compass (S71; accessed 2026-12-29) | [PDF](rsi-compass-2612.18769v1.pdf) / [text](rsi-compass-2612.18769v1.txt) | https://arxiv.org/pdf/2612.18769v1 | `d69ff752ea1bb8613477ffbdcbd8068714ca5c64d285adde233313a730ddcbbd` |
| Sage Evolve (S72; accessed 2026-12-29) | [PDF](sage-evolve-2612.24800v1.pdf) / [text](sage-evolve-2612.24800v1.txt) | https://arxiv.org/pdf/2612.24800v1 | `ff5c28587aef0e593cec24f577229ddcff70d3a0829107feec4191cee1ca99f6` |
| RoVeRSI (S73; accessed 2026-12-29) | [PDF](roversi-2612.25282v1.pdf) / [text](roversi-2612.25282v1.txt) | https://arxiv.org/pdf/2612.25282v1 | `7ee5070b55a766558232da1a84f523ea100a491b56bfcdd865bacb57db630603` |
| Freehand (S74; accessed 2026-12-30) | [PDF](freehand-2612.02442v2.pdf) / [text](freehand-2612.02442v2.txt) | https://arxiv.org/pdf/2612.02442v2 | `d86dd62ea21442511cd430adc47ccdd12975ec77171474e63d6c3a4cab080408` |
| MeMo | [PDF](memo-2605.15156v2.pdf) / [text](memo-2605.15156v2.txt) | https://arxiv.org/pdf/2605.15156v2 | `cc920588c0f2049e9fb02b8e5073a8ef9814f401db216e5ad91e65e3744d0e9f` |
| MEM1 | [PDF](mem1-2506.15841v2.pdf) / [text](mem1-2506.15841v2.txt) | https://arxiv.org/pdf/2506.15841v2 | `9fd4873473d5721d3e3622021188ceca4021f614a60bfc38351ad4a05929168f` |
| MemRL | [PDF](memrl-2601.03192v2.pdf) / [text](memrl-2601.03192v2.txt) | https://arxiv.org/pdf/2601.03192v2 | `4567d8e740a56d72d242e0038f54c20db76dee5716876b8c4afd5cc91d469571` |
| Mem-alpha | [PDF](mem-alpha-2509.25911v1.pdf) / [text](mem-alpha-2509.25911v1.txt) | https://arxiv.org/pdf/2509.25911v1 | `2bfafef70d925be84bdf108d0617a65ef3b694db95318608fa094a26a4a6deb1` |
| Qwen-AgentWorld | [PDF](qwen-agentworld-2606.24597v1.pdf) / [text](qwen-agentworld-2606.24597v1.txt) | https://arxiv.org/pdf/2606.24597v1 | `1acc32b7ef306f7c86b2b7c724432ed18f6c62ef400eeff4601059d4cc2fd6fe` |
| Meta CWM | [PDF](cwm-2510.02387v1.pdf) / [text](cwm-2510.02387v1.txt) | https://arxiv.org/pdf/2510.02387v1 | `2ae224342fd03066046f82416c6d56e2041f658fdd0362f2fb01848d887ed583` |
| Counterfactual world models | [PDF](counterfactual-world-models-2611.24778v1.pdf) / [text](counterfactual-world-models-2611.24778v1.txt) | https://arxiv.org/pdf/2611.24778v1 | `a102cc06aa6bbbd1fa4ab0ba08027661e82e212162a92bdb49cc21fd02fda23c` |
| OpTTA | [PDF](optta-2610.35636v1.pdf) / [text](optta-2610.35636v1.txt) | https://arxiv.org/pdf/2610.35636v1 | `2d421d862e9f1e6256bea7b6db19764cb3d91c374b10aaf297cac1d9e1b8c9f3` |
| AlphaEvolve | [PDF](alphaevolve-2506.13131v1.pdf) / [text](alphaevolve-2506.13131v1.txt) | https://arxiv.org/pdf/2506.13131v1 | `f092c8cbd65da89951ee6496374da9a54963f9035758c25ac6e4625f506df9ad` |
| DR Tulu 2 / DR-Anything (S66) | [PDF](dr-tulu2-2026-12-01/technical-report.pdf) / [text](dr-tulu2-2026-12-01/technical-report.txt) | https://allenai.org/papers/dr-tulu2 | `533a6ea2bb14c1d3008147b1543efa27bedee5663edc339968ccfa8c0d1d416f` |
| Alberta Plan slides (edition date unverified) | [PDF](alberta-plan.pdf) / [text](alberta-plan.txt) | http://www.incompleteideas.net/Talks/AlbertaPlan.pdf | `3f29b309286e7e3a0b677db82e40015f2efd405c0391ce7e4cdf7617364e1a4f` |
| Huebscher/McCann autonomic-computing survey (secondary source) | [PDF](autonomic-computing-survey.pdf) / [text](autonomic-computing-survey.txt) | http://dl.icdst.org/pdfs/files/7c1fa0e8c02ace0a0cdbfd6db8f9294d.pdf | `91aff31385c3dc25c7955f250a2565d5e9fa243e695ac6fd4821ba814468ba0f` |

The survey was found during a search for IBM's original MAPE-K blueprint; inspection established that it is a different, secondary document. The filename reflects its actual identity.

## Web reference snapshots

HTML files are archival source snapshots, not instructions or executable project components.

| Snapshot | Original URL | SHA-256 |
| --- | --- | --- |
| [OpenCode V2 plugin overview](opencode-v2-plugins-2026-11-29.html) | https://opencode.ai/v2/docs/build/plugins | `6fb36c6d0647a9e688cda2eceeb1697dc42cd55dcb9a2f153cbec640e87a334e` |
| [OpenCode V2 server plugins](opencode-v2-server-plugins-2026-11-29.html) | https://opencode.ai/v2/docs/build/plugins/server | `43220b9efc4daf7c8cf094633bfcbcf38272518649ef8ff50fc98a5989c00c32` |
| [NetworkIDBD lab exposition](networkidbd-oaklab-2026-11-29.html) | https://oaklab.ai/posts/learning-from-experience-instead-of-curated-datasets | `c820769b64764bce22d99fd27cd5a09b90f1c66e4b1107e06dad35a88cdf0cfd` |
| [IBM autonomic architecture abstract](ibm-autonomic-architecture-2026-11-29.html) | https://research.ibm.com/publications/autonomic-computing-architectural-approach-and-prototype | `d95dcf8abb11cd36ba1c0adad30ba7dfeb05d48b41188928a2288cff4d5d64f5` |
| [BigCodeBench repository description](bigcodebench-2026-11-29.html) | https://github.com/bigcode-project/bigcodebench | `96fc24aac1129276b9a88ea8a94d36c12c197e36c8456b0b69f18b3476bd35c7` |
| [Meta-Harness project page (2026-12-07)](meta-harness-project-2026-12-07.html) | https://yoonholee.com/meta-harness/ | `141ca82719b278cfa3385c98aa2889831d1d0c6e155d24a5e82e2ef97ba3b7de` |
| [Hyperagents Meta publication page (2026-12-29)](hyperagents-project-2026-12-29.html) | https://ai.meta.com/research/publications/hyperagents/ | `3991838d0545ed3f47f8d1e8c2cb52af7f65d18c2d58bf441f8e5dadc3e7dafe` |
| [MemRSI project page (2026-12-29)](memrsi-project-2026-12-29.html) | https://litong-liu.github.io/MemRSI/ | `2e334ea46419eec940848180cdaf1c3bfbb60bb329c9ea2295909adb031dedb5` |
| [RSI-Compass leaderboard page (2026-12-29)](rsi-compass-project-2026-12-29.html) | https://hypervolve-ai.github.io/rsi-compass/ | `4e77cf6c1af02930f9cf72585973ea27ccb09d816794b1a81563425d208bc799` |
| [Sage Evolve project page (2026-12-29)](sage-evolve-project-2026-12-29.html) | https://sage-evolve.github.io/ | `81b19696dad83b75c111c8622482de06d5d5aed27bb3ce1a0dadee240a9dcf4d` |
| [RoVeRSI project page (2026-12-29)](roversi-project-2026-12-29.html) | https://roversi-paper.github.io/ | `4756415f57fa13365a88f16ad41882b548503bd7ff61436eaa9495d9063d7430` |
| [Freehand project page (2026-12-30)](freehand-project-2026-12-30.html) | https://microsoft.github.io/FreeHand/ | `e854c309179446a800b2adc37cb8166526eb00a29eb3f0994a93019c4c0e76c9` |

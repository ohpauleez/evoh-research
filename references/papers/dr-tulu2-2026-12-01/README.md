# DR Tulu 2 / DR-Anything — S66 primary-source archive

Accessed **2026-12-01**. This archive supports the direct documentation update requested by the user;
it creates no work item or model-training commitment. Results are author-reported, not reproduced.

## Source identities

- [Official announcement](https://allenai.org/blog/dr-tulu2), dated December 1, 2026:
  [HTML snapshot](announcement.html).
- Chen et al., *DR Tulu 2: Scaling Simulated Environments for Deep Research Agents*:
  [official report](https://allenai.org/papers/dr-tulu2), [PDF](technical-report.pdf),
  [layout text](technical-report.txt). PDF SHA-256:
  `533a6ea2bb14c1d3008147b1543efa27bedee5663edc339968ccfa8c0d1d416f`.
  The report endpoint is not versioned; this hash/access timestamp identifies the inspected bytes.
- [Code submodule](../../projects/dr-tulu2/) at
  `b2ab734c3dc6c3a3925002249b392cd0c769aedc`:
  [README snapshot](repo-README.md), [training guide](repo-drtulu2-training_README.md),
  three release configurations and the two-GPU testing configuration. Repository license is
  archived separately in [repo-LICENSE](repo-LICENSE).
- [Model card](model-card.md) for [allenai/DR-Tulu2-4B](https://huggingface.co/allenai/DR-Tulu2-4B),
  revision `bde87918a2252548660c1ed7cdb46bc87fc341d9`; [metadata response](model-metadata.json).
  No model weights or datasets were downloaded.
- [Manifest](manifest.json): requested/resolved URLs, access times, revision IDs, response metadata
  and SHA-256 values for 12 source/derived records. [Collector](collect.py) performs downloads and
  PDF text extraction only, never executing upstream code. Recollection can produce different
  unversioned web/PDF bytes; preserve the existing manifest when comparing later versions.
  Upstream snapshot-relative links retain their original repository/web context; this is a document
  archive, not a fully mirrored website or a copy of the weights/datasets.
- [Validation result](validation.json) and [offline validator](validate.py): source hashes, seven
  repository snapshot byte comparisons, submodule/index and model-card revision identities,
  unique S01–S66 definitions and authored-document links. Run `python3 validate.py` here; this is
  consistency checking, not independent review or experimental reproduction.

## Inspection depth and locators

Selected report passages were inspected: abstract/introduction; §§3.1–3.3, 4.1–4.3, 5.1,
6.1–6.3; Table 2; Figures 4–7 narrative; and Appendix F's construction-model description.
Relevant extracted-text locators: lines 258–353 (environment/task construction), 365–425
(training/reward/tools/order), 427–485 (throughput and selected steps), 609–730 (transfer,
retriever/corpus ablations and costs), 770–781 (tool/no-tool comparison), 1438–1477
(construction models). Text extraction may lose table/figure layout; use the PDF for graphics.
The paper was downloaded in full; this is **selected full-text**, not a claim of exhaustive review.

Repository inspection is limited to the main/training READMEs and the named TOML recipes; it is
**configuration/documentation inspection**, not an audit or execution of the training implementation.
Model-card sections inspected: Model Details, Uses, Training Details, Evaluation, Technical
Specifications, Environmental Impact and Hardware requirements. Announcement sections inspected:
Why train in simulation, environment construction, transfer and cross-domain training.

## Mechanism and relevant findings

1. **Specialist policy and executable environment.** A Qwen3.5-4B policy is post-trained directly
   with RL (DPPO/GRPO-family), without a preceding teacher-distillation SFT stage. DR-Anything
   builds questions plus reference answers/rubrics from documents and seeds, mines plausible
   distractors, and serves search/browse over a local BM25 corpus (§§3–4). This is an executable
   search environment, not a learned next-state/world model or adaptive memory model.
2. **External data/models still matter.** Document collections, one-time web mining and seed queries
   are inputs. Appendix F uses larger models to construct tasks, and §4.2 uses a Qwen3.8-27B reward
   judge. "No distillation" does not mean no external data, no synthetic tasks or no other models.
3. **Costs have a narrow denominator.** §6.1 reports 9.10 million successful training searches
   equivalent to about **USD 4,548** at USD 0.50/1,000 queries, versus 35,030 datastore-construction
   searches equivalent to **USD 17.52**. This is roughly 260× lower **search-credit cost**, not the
   total cost of training, question/rubric synthesis, grading, document fetching or serving storage.
   Search latency and training throughput are separate measurements (§4.3/§6.1).
4. **Transfer and environment-design evidence.** The same-question simulation/live-search training
   comparisons are evaluated on live search (§6.1/Figure 4a). No sim-to-real deficit was observed
   in those conditions; it is not a universal equivalence guarantee. Table 2 reports stronger
   live-web transfer after BM25 training than dense-retriever training; corpus ablations favor
   mined realistic distractors over supporting-document-only/Wikipedia corpora (§6.2).
5. **Tool-dependent skill rather than closed-book knowledge alone.** §6.3/Figure 7 reports nine-
   benchmark means of **48.8 vs 31.4 with tools**, trained versus starting model, and **7.9 vs 6.9
   without tools**. This supports investigating learned information seeking in the reported setup;
   it does not isolate a universal procedural representation or establish software-engineering gains.
6. **Resource scope.** The model card reports 16 rollout plus 16 training B300 GPUs for one
   throughput comparison. The release recipe requests two eight-GPU training nodes and two
   eight-GPU inference nodes, plus a separate judge service. The testing recipe performs only two
   updates with one training and one rollout GPU; it is not release-quality learning evidence.
   The card's 24 GB VRAM/32 GB RAM recommendation is for one inference session, not training or
   simultaneous memory/world/general-model residency. Project-local feasibility is unmeasured.

## Publication/release discrepancy — unresolved

| Artifact | Recorded sequence / selected steps |
| --- | --- |
| Report §4.2, §5.1, §6.3/Figure 6; announcement; pinned model card | General Web 400 → Science 200 → Finance 100 |
| Pinned repository README/training guide and checkpoint paths in `finance.toml`/`science.toml` | General Web 400 → Finance 200 → Science 100 |

The release TOML `max_steps` settings are upper run limits, not automatically the selected checkpoints;
do not confuse that distinction with the order discrepancy. The paper describes 1,131 General Web
questions; the training guide distinguishes 1,215 bundled rows from 1,131 published questions. Exact
data identities/row handling and checkpoint lineage require validation before reproduction. Do not
silently pick one sequence or attribute the published scores to a differently ordered recipe.

## Implications, not new project findings

- **H1:** compare retained parameter-trained skill with the starting policy under matched inference
  conditions. Count external corpus/seed budgets and all experience-generation/update costs.
- **H5:** candidate compact research specialist; compare against the same base model and general
  model with the same tools, plus fixed routing before learned routing. A larger offline judge or
  construction model is a distinct role, not demonstrated learned multi-model orchestration.
- **H4:** useful direct/reference environment comparator and simulation-fidelity design input;
  no learned transition predictor or lookahead-planning benefit is established by this source.
- **H8:** composing specialists is a project proposal. Sequential training across domains is not
  a demonstration of independent specialist composition or positive component interactions.

Learned memory, runtime adaptation from daily repository work and recursive harness edits are not
demonstrated here. Any future Java/VEK task construction needs independent final graders; generated
reference answers/rubrics must not serve as their own final assessment without validation.

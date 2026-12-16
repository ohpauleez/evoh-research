# EvoH research: an agent harness that learns from experience

Research code, protocols and results for a coding-agent harness that is meant to become more capable
and efficient through accumulated experience, directed experimentation and improvements to its own
harness, rather than through larger models alone. The vision is in [`concept.md`](concept.md); the
goals, hypotheses (H1–H9) and resource constraints are in [`project.md`](project.md).

The current prototype, **EvoH Prototype B** ([`prototypes/evoh-b/`](prototypes/evoh-b/README.md)), is a general
evolving harness on [OpenCode](https://opencode.ai) v2.4.4, built from an OpenCode plugin and a Python sidecar:
- **Research streams** evolve harness trees over block-frozen task blocks.
- **An experimental daily lane** ([`INSTALL.md`](prototypes/evoh-b/INSTALL.md),
  [`DAILY_CONTRACT.md`](prototypes/evoh-b/DAILY_CONTRACT.md)) adds memory, state views, dispatch of autonomous runs
  and operator-selected promotion to interactive work.

What is verified, open and known to be limited is in [`prototypes/evoh-b/HANDOFF.md`](prototypes/evoh-b/HANDOFF.md).

**Prototype A** ([`prototypes/evoh-a/`](prototypes/evoh-a/README.md)) is the frozen baseline: a Harness2-style
recursion for Java repository tasks, with its recorded live studies in
[`prototypes/evoh-a/HANDOFF.md`](prototypes/evoh-a/HANDOFF.md).

## Repository layout

| Path | Contents |
|---|---|
| `concept.md`, `project.md` | Vision, thesis, hypotheses, scope |
| `docs/` | Prototype design, literature survey, alternative hypotheses |
| `prototypes/evoh-b/` | The current prototype: `core/` (Python), `plugin/` (TypeScript OpenCode plugin), `policies/`, `tests/`, `formal/` |
| `prototypes/evoh-a/` | The frozen Prototype A baseline |
| `work/` | One folder per work item: protocols, scripts, data summaries, results ([`work/index.yaml`](work/index.yaml)) |
| `references/papers/` | Index of the papers and source snapshots the work relies on (PDFs are fetched, not stored) |
| `references/projects/` | Referenced codebases as pinned git submodules (Harness2, harness-cg, Gson, Jackson, ...) |
| `scripts/` | Data and paper download tools |

## Data

Code, documents and every study's summaries (per-run metrics in `progress.jsonl`, reports, analyses,
learning stores) are plain files in git. Bulk data is in zstd archives, listed with SHA-256 in
[`scripts/data_manifest.json`](scripts/data_manifest.json):

- **In the repository:** the task bundles (about 3 MB). `work/evoh-p-track/tasks-dev.tar.zst` holds the
  70 DEV and unassigned P-track tasks, `work/evoh-a-pilot/tasks.tar.zst` the pilot tasks, and
  `work/evoh-p-track/heldout.tar.zst` the 21 HOLDOUT and VAULT tasks (see below).
- **GitHub Release assets** (release `data-2026-12-07`, about 1.1 GB): the raw run data of every study
  (event streams, trajectories, diffs, T0 and hidden-test logs, provider traffic, sidecar state).

```bash
scripts/fetch_data.py list                       # what exists, and what is present locally
scripts/fetch_data.py tasks                      # extract the DEV task bundles
scripts/fetch_data.py fetch rqa1.tar.zst --extract
scripts/fetch_data.py fetch --all --extract      # all run data (about 1.1 GB)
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

## Getting started with the prototype

See [`prototypes/evoh-b/README.md`](prototypes/evoh-b/README.md) for research streams and
[`prototypes/evoh-b/INSTALL.md`](prototypes/evoh-b/INSTALL.md) for daily use (prerequisites: OpenCode v2.4.4, Bun,
Python 3.12+, `uv` and Bubblewrap; Java 21 and Maven for the Java task stack). Clone with the submodules
(`git clone --recurse-submodules`) when you need the pinned Gson or Jackson checkouts.

## History

The git history was rewritten on 2026-12-07 for public release: the large archives, the raw run
folders, and the paper PDFs were removed from every
commit, the held-out rows of the fault-injection supply logs moved into `heldout.tar.zst`, and the
held-out bug locations named in the fault-injection run logs were replaced by a placeholder. Commit
ids therefore differ from those recorded in study files (`code_version.jsonl`); the old-to-new map is
in [`work/history-rewrite-2026-12-07/`](work/history-rewrite-2026-12-07/README.md).

## License

Code is licensed under the [Apache License 2.0](LICENSE). Data, results and documents are licensed under
[CC BY 4.0](LICENSE-DATA.md). Third-party material keeps its own license: the submodules under
`references/projects/`, the source snapshots under `references/papers/`, the vendored agent tooling
under `.opencode/` (skills and plugins), and the Gson sources inside the task bundles (Apache License 2.0). See [`CITATION.cff`](CITATION.cff) to cite this work.

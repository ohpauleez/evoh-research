# Data: what is archived, where, and what was cleaned up

Item 2b (`h1-h2-protocol-and-tier1-suite`) follows the repository's zstd archive layout (level 10; plain
`zstd -d` and `tar --zstd` read them), with every archive listed by byte size and SHA-256 in
[`scripts/data_manifest.json`](../../scripts/data_manifest.json). Each archive was verified by round-trip
extraction and file-by-file SHA-256 comparison against its source and against the sealed
[`suite/manifest.json`](suite/manifest.json).

| Archive | Where | Contents | Size | Files |
|---|---|---|---:|---:|
| `suite-dev.tar.zst` | repository | Tier-1 Python DEV evaluation set: 36 DEV starter workspaces (`suite/episodes/dev/`), DEV hidden oracles (`suite/oracles/dev/`), and DEV reference patches (`suite/reference_patches/dev/`) | 13.8 KB | 180 |
| `suite-heldout.tar.zst` | repository (`heldout`) | Tier-1 Python HOLDOUT (48) and VAULT (24) starter workspaces, hidden oracles, reference patches, and `suite/families/` generator definitions (`f1_ledgerflow.py`–`f6_fluxcache.py`) | 46.1 KB | 367 |
| `data/runs/h1-h2-dev-smoke-v1.tar.zst` | release (`data-2026-12-07`) | Step 5 bounded DEV smoke raw run directories (`dev_smoke_v1/`: 8 paid OpenCode V2 calls + 22 local `Qwen/Qwen3-4B` runs: `raw_cli.jsonl`, `plugin_telemetry.jsonl`, `episode_result.json`, `grader_pytest.txt`, `oracle_report.xml`), sanitized per `evoh.publication/v1` and verified by `scripts/check_release_captures.py` | 71.0 KB | 106 |

Item 2b's adaptive GPU backends (`mem1_4b`, `mem1_1.5b`, `metis_4b`) also depend on the Item 2a binary
artifacts archive `h1-h2-item2a-artifacts.tar.zst` (GitHub Release asset; see
[`../h1-h2-model-mechanisms-build/DATA.md`](../h1-h2-model-mechanisms-build/DATA.md)).

## Fetch and extract

From the repository root:

```bash
scripts/fetch_data.py tasks                                      # extract DEV evaluation set (suite-dev.tar.zst)
scripts/fetch_data.py tasks --heldout                            # also extract HOLDOUT/VAULT + suite/families/ (read warning)
scripts/fetch_data.py fetch h1-h2-dev-smoke-v1.tar.zst --extract # optional: raw Step 5 DEV smoke traces
scripts/fetch_data.py fetch h1-h2-item2a-artifacts.tar.zst --extract
```

Or manually from `work/h1-h2-protocol-and-tier1-suite/`:

```bash
tar --zstd -xf suite-dev.tar.zst
# Only when running HOLDOUT/VAULT evaluation or rebuilding the suite:
tar --zstd -xf suite-heldout.tar.zst
```

## HOLDOUT and VAULT protection

All 48 `HOLDOUT` and 24 `VAULT` starter workspaces, hidden pytest oracles, reference patches, and the
`suite/families/*.py` generator modules that define them are kept **only inside `suite-heldout.tar.zst`**
so that plain-text repository scans and crawls do not expose hidden tests or reference fixes. Extract
`suite-heldout.tar.zst` only when running held-out evaluation or auditing suite generation, never into a
directory readable by an agent under development. Extracted working copies under `suite/{episodes,oracles,reference_patches,families}/`
are gitignored via [`.gitignore`](.gitignore).

## What stays tracked vs. archive-only

- **Tracked unarchived:**
  - Protocol & design docs: `README.md`, `preregistration-protocol.md`, `tier2-transfer-boundary.md`, `DATA.md`.
  - Code & tests: `src/memory_service/`, `src/harness/`, `scripts/`, `tests/`, `validate-artifacts.py`,
    `plugin/{package.json,package-lock.json,tsconfig.json,src/,test/}`.
  - Sealed suite metadata & tooling: `suite/manifest.json`, `suite/dev_oracle_hints.json` (strictly 36 DEV keys),
    `suite/streams/*.json`, `suite/build_suite.py`, `suite/verify_suite.py`.
  - Top-level qualification summaries & logs: `data/{environment,memory-service-contract-tests,plugin-and-driver-tests,suite-integrity-audit,dev-smoke-qualification,protocol-spec,validation}.json` and `data/logs/*.txt`.
- **Only in the archives (extracted working copies gitignored):**
  - Materialized episode trees (`suite/episodes/`, `suite/oracles/`, `suite/reference_patches/`) and `suite/families/`.
  - Raw per-run Step 5 DEV smoke traces (`data/runs/dev_smoke_v1/`). Tests in `tests/test_isolation_and_driver.py`
    that parse a preserved `raw_cli.jsonl` skip that sub-assertion cleanly when `data/runs/dev_smoke_v1/` is
    not extracted.

## Cleanup & public-data normalization record (2026-12-28)

- **Path normalization & public re-seal:** Replaced host-specific repository and home paths with `${REPO_ROOT}` / `${HOME}` in `tier2-transfer-boundary.md` (re-sealing `data/protocol-spec.json` to `protocol_spec_sha256: 32fdbb69d186a646...`), `data/dev-smoke-qualification.json`, and `data/logs/*.txt`.
  Sanitized `data/runs/dev_smoke_v1/` with `scripts/publication_privacy.py` (`55` path strings normalized,
  `30` JUnit XML `hostname` attributes redacted) and verified `h1-h2-dev-smoke-v1.tar.zst` with
  `scripts/check_release_captures.py` (`evoh.publication/v1`, `complete: true`). Task bundle content inside
  `suite-dev.tar.zst` and `suite-heldout.tar.zst` was archived byte-identically without rewriting.
- **Rebuildable build/cache outputs removed from `work/`:** Removed Python `__pycache__/` directories,
  root `.pytest_cache/`, and gitignored `plugin/node_modules/` (`181 MB`) + `plugin/dist/` (`56 KB`).
  Rebuild the TypeScript plugin deterministically from committed `plugin/package-lock.json` via:
  `npm --prefix work/h1-h2-protocol-and-tier1-suite/plugin ci && npm --prefix work/h1-h2-protocol-and-tier1-suite/plugin run build`.

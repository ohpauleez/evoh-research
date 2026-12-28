# Data: what is archived, where, and how to recreate Item 2a artifacts

Item 2a (`h1-h2-model-mechanisms-build`) keeps all code, reports, benchmark JSONs, and text execution logs
in git. Its three verified binary ML artifacts (`*.safetensors` and `*.pt`, 81.5 MB uncompressed) live in a
zstd GitHub Release archive (level 10; plain `zstd -d` and `tar --zstd` read it), listed with SHA-256 in
[`scripts/data_manifest.json`](../../scripts/data_manifest.json). The archive was verified by round-trip
extraction and file-by-file SHA-256 comparison against the source artifacts and recorded Item 2a digests.

| Archive | Where | Contents | Size | Files |
|---|---|---|---:|---:|
| `h1-h2-item2a-artifacts.tar.zst` | release (`data-2026-12-07`) | Trained RunPod H100 `Qwen/Qwen3-4B` MEM1 LoRA adapter (`47.2 MB`), local ROCm `Qwen/Qwen2.5-Coder-1.5B-Instruct` MEM1 LoRA adapter (`17.5 MB`), and verified `Metis-4B` `transformers==5.27.1` memory-state snapshot `metis_orion_snapshot.pt` (`16.8 MB`) with metadata | 73.4 MB | 8 |

## Verified member digests

| Member (under `tooling/h1-h2-feasibility/`) | Bytes | SHA-256 |
|---|---:|---|
| `item2a_artifacts/mem1/qwen3-4b-runpod-lora/adapter_model.safetensors` | 47,224,624 | `983b8456434aba1838c05ea5a13260bdff364b6e759a94f09da8cc1c454ef53d` |
| `item2a_artifacts/mem1/qwen25-1.5b-grpo-lora/adapter_model.safetensors` | 17,462,432 | `6551d9a0fd1c64ceddf5779aa33ea8f3baafcc854a42a56a174c9fac6e0afbdd` |
| `item2a_artifacts/metis/metis_orion_snapshot.pt` | 16,799,633 | `388548972b3b8a19e04d0003ab20ace7e6c8844fac7c48e36f1b1f7fee4a300f` |

## Fetch and extract

From the repository root:

```bash
scripts/fetch_data.py fetch h1-h2-item2a-artifacts.tar.zst --extract
```

This downloads the archive to `tooling/h1-h2-feasibility/h1-h2-item2a-artifacts.tar.zst` (gitignored),
verifies its byte size and SHA-256, and extracts `item2a_artifacts/{mem1,metis}/` directly into
`tooling/h1-h2-feasibility/`, where Item 2a's [`validate-artifacts.py`](validate-artifacts.py) and Item 2b's
Memory-Service adaptive backends expect them.

## What stays tracked vs. archive-only

- **Tracked unarchived:** `README.md`, `mechanism-readiness-report.md`, `src/*.py`, `scripts/*.py`,
  `validate-artifacts.py`, all `data/*.json` benchmark/parity/guard/RunPod records, and `data/logs/*.txt`.
  Host-specific paths in recorded evidence (`data/metis-tf527-parity.json`, `data/mem1-1.5b-local.json`,
  `data/logs/*.txt`) are normalized to `${REPO_ROOT}` / `${HOME}` per `evoh.publication/v1`; no recorded
  measurement or SHA-256 digest was altered.
- **Only in the release archive (and local gitignored `tooling/`):** the binary `.safetensors` LoRA adapters
  and `.pt` Metis memory-state snapshot listed above.

**License notice:** The two MEM1 LoRA adapters are trained on Apache-2.0 Qwen base models over our synthetic
`src/mem1_env.py` tasks. `metis_orion_snapshot.pt` is a dynamic state tensor produced by running
`IAAR-Shanghai/Metis-4B` (Apache-2.0 weights; `MemTensor/Metis` modeling code carries
`PolyForm-Noncommercial-1.0.0`, research-only).

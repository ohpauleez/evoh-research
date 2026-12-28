# Draft Unified Memory-Service Contract (Standalone & OpenCode-Pluggable)

**Status:** Draft specification for Item 2 ([`h1-h2-protocol-and-tier1-suite`](../h1-h2-protocol-and-tier1-suite/README.md))  
**Design principle:** Isolate every H2 update location (no-memory, episodic RAG, REM/ExpeL/ACE structured docs, MeMo-LoRA ≤ 1B, Sleep-replay proxy, Metis-4B native dynamic state, MEM1 `<IS>` compact state, and NetworkIDBD+CBP adapter) behind **one identical, process-isolated contract** so standalone Tier-1 experiments achieve clean causal attribution and any surviving winner can later be wrapped as an OpenCode V2 plugin/MCP tool without architectural rewrites.

---

## 1. Core Interface Operations

Every memory backend implements seven deterministic operations (exposed as a Python protocol and optionally an HTTP/JSON-RPC local sidecar so `Metis-4B`'s required `transformers==5.4.0` environment can run cleanly in its own subprocess alongside a `transformers 5.27+` executive!):

| Method | Signature (Conceptual) | Semantics & Guarantees |
| --- | --- | --- |
| **`write`** | `write(episode: EpisodeRecord) -> WriteReceipt` | Ingests a completed episode trace + authoritative outcome/fact metadata. **Must reject writes** (`AdaptationPausedError`) whenever `mode == "eval_frozen"`. Records bitemporal provenance (`valid_from_step`, `valid_until_step`, `supersedes_fact_id`, `source_episode_id`, `sha256`). |
| **`consolidate`** | `consolidate(budget: ComputeBudget) -> ConsolidateReceipt` | Executes offline/batch adaptation within declared compute/wall-clock caps (e.g., MeMo reflection synthesis + LoRA update, Sleep mixed replay pass, ACE playbook curation, or no-op for Metis/RAG). **Must reject calls** when `mode == "eval_frozen"`. |
| **`query`** | `query(req: QueryRequest) -> QueryResponse` | Returns bounded memory output (`text_payload`, `token_count`, `provenance_ids`, `latency_s`, `abstained: bool`) given a task query and strict max-token budget. **Read-only** in `eval_frozen` mode (e.g., `Metis-4B` MUST set `commit_memory=False` during frozen evaluation!). |
| **`set_mode`** | `set_mode(mode: Literal["adapt", "eval_frozen"]) -> ModeReceipt` | Mandatory **H1 durability guard**: freezes all weights, native states, indexes, and stores prior to evaluating future tasks so search/adaptation gains cannot leak into retained-learning scores. |
| **`reset`** | `reset(scope: Literal["session", "full"]) -> ResetReceipt` | Deterministically restores initial base state (`model.reset()` for Metis, base checkpoint reload for MeMo-LoRA, empty index/docs for RAG/REM, cleared `<IS>` for MEM1, zeroed `(beta, h)` for NetworkIDBD). Verifies post-reset state digest matches clean baseline. |
| **`snapshot`** | `snapshot(tag: str) -> SnapshotManifest` | Persists exact mutable state to disk with SHA-256 digest (16.02 MiB `.pt` tensor bundle for Metis-4B; 16.8–33.6 MiB PEFT adapter dir for MeMo-LoRA 0.5B; JSON/SQLite files for RAG/REM/MEM1; adapter+meta-state dict for NetworkIDBD). |
| **`restore`** | `restore(manifest: SnapshotManifest) -> RestoreReceipt` | Loads a verified snapshot by SHA-256, enabling exact paired fixed-bank vs. closed-loop comparisons, order counterbalancing, and mid-stream fact-correction / plasticity forks from identical checkpoints. |
| **`cost_telemetry`** | `cost_telemetry() -> CostLedger` | Returns cumulative, itemized resource usage since last reset: `local_gpu_s`, `cloud_gpu_s`, `cloud_usd`, `peak_vram_gib`, `peak_host_ram_mib`, `storage_bytes`, `synth_input_tokens`, `synth_output_tokens`, `query_input_tokens`, `query_output_tokens`, `api_usd`. |

---

## 2. Provenance, Bitemporal Fact Correction & Process Isolation

1. **Bitemporal Fact Metadata (H2 Correction):** Every `EpisodeRecord` and authoritative spec update carries `(fact_id, version, supersedes_id, observed_at_step, authoritative: bool)`. Explicit stores (RAG/REM) can index or filter validity windows; parametric (MeMo/Sleep/NetworkIDBD) and native-state (`Metis-4B`) backends receive the exact same chronological update stream without privileged oracle deletion, directly testing whether they overwrite stale facts without erasing older reusable procedures.
2. **Subprocess Sidecar Isolation (Learned from Step 4):** Because `IAAR-Shanghai/Metis-4B` requires `transformers==5.4.0` while newer models (`Qwen3.5`, `transformers 5.27+`) run in a newer environment — and because local ROCm VRAM isolation benefits from clean subprocess teardown during sequential swap — the contract should support **JSON-over-stdio or localhost HTTP sidecar transport** out of the box.
3. **OpenCode V2 Future Adapter (Tier 2 / Item 5):** Wrapping `query()` as an OpenCode read tool and `write()`/`consolidate()` on session-idle hooks maps 1-to-1 onto documented OpenCode V2 server plugin surfaces without modifying any memory backend.

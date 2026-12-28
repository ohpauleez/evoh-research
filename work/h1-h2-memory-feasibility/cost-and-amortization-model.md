# Unified Full-Cost and Parametric Amortization Model (H1 + H2)

**Captured date:** 2026-12-23  
**Calculator:** [`scripts/cost_model.py`](scripts/cost_model.py)  
**Inputs:** [`data/candidate-models.json`](data/candidate-models.json), [`data/benchmarks/*.json`](data/benchmarks/serving.json), [`data/cloud-runs.json`](data/cloud-runs.json), [`data/cloud-pricing.json`](data/cloud-pricing.json), [`data/provider-pricing.json`](data/provider-pricing.json)  
**Output:** [`data/cost-scenarios.json`](data/cost-scenarios.json)

---

## 1. Pricing Basis (Avoiding Zero-Cost Local Assumptions per Claim Audit C14)

### Local Workstation vs. Cloud CUDA GPU Rates (USD / GPU-hour)

| Compute Tier | GPU / VRAM | Rate (USD / hr) | Hours within USD 30/day | Notes |
| --- | --- | --- | --- | --- |
| **Local Workstation (baseline)** | RX 7900 XTX (24 GiB) | **$0.25** *(sensitivity: $0.05 / $0.15 / $0.30)* | N/A (owned) | 450 W delta × $0.15/kWh ($0.068/hr) + $2,400 / 3 yr @ 50% duty ($0.183/hr). |
| **Vast.ai (Marketplace)** | L40S (48 GB) | **$0.73** median ($0.57 min) | 41.1 hr | Storage/bandwidth billed separately; interruptibility varies. |
| **Vast.ai (Marketplace)** | RTX PRO 6000 Max-Q (96 GB) | **$1.50** median ($1.00 min) | 20.0 hr | Fits Muse Glimmer 1.5 BF16 (59.6 GB) and large training sweeps. |
| **RunPod** | L40 / L40S (48 GB) | **$0.69–$0.79** Community / **$0.82–$1.09** Secure | 27.5–36.6 hr (Secure) | ~$0.10/GB-mo storage, ~2 min cold start. |
| **RunPod** | RTX PRO 6000 (96 GB) | **$1.64** Community / **$2.69** Secure | 11.2–18.3 hr | Strongest single-card Blackwell option. |
| **AWS EC2 (`us-east-1` & `us-west-2`)** | `g6.xlarge` (L4 24 GB) | **$0.8048** On-Demand ($0.11–$0.69 Spot) | 37.3 hr | +$0.08/GB-mo EBS gp3, $0.09/GB egress, ~3 min boot. |
| **AWS EC2 (`us-east-1` & `us-west-2`)** | `g5.xlarge` (A10G 24 GB) | **$1.0060** On-Demand ($0.45–$0.72 Spot) | 29.8 hr | Same EBS/egress overhead. |
| **AWS EC2 (`us-east-1` & `us-west-2`)** | `g6e.xlarge` (L40S 48 GB) | **$1.8610** On-Demand ($1.45–$1.71 Spot) | 16.1 hr | Cleanest AWS 48 GB option if enterprise compliance needed. |

### Direct Pay-Per-Token Provider API Rates & Copilot Reconciliation

- **Active direct API tiers (USD per 1M tokens, checked 2026-12-22..23):**
  - Strong executive: **`claude-sonnet-5-5`** (`$2.00` in / `$0.10` cache hit / `$10.00` out) and **`gpt-6.2-sol`** (`$2.00` / `$0.10` / `$10.00`); frontier ceiling: **`claude-opus-5-5`** (`$4.00` / `$0.20` / `$20.00`).
  - Cheap reflection/doc synthesizer: **`gpt-6-luna`** or **`claude-haiku-5-5`** (`$0.10` in / `$0.01` cache hit / `$0.50` out).
  - *(Note: `claude-sonnet-4-5` retired 2026-11-30; `gpt-5` shut down 2026-12-11; `gpt-4.1` retires 2027-01-14.)*
- **GitHub Copilot reconciliation (`project.md`):** Copilot is manually monitored on a subscription/quota basis and tied to OpenCode. Standalone Tier-1 H1+H2 experiments use direct pay-per-token API rates (or local GPU amortization) for exact dollar accounting; OpenCode-mediated Tier-2 runs log requests/turns/wall-time/tokens separately and never bill Copilot quotas as `$0`.

---

## 2. Per-Episode Overhead & Parametric Amortization Envelopes

Reference episode profile: strong API executive (`claude-sonnet-5-5` / `gpt-6.2-sol`, 12K uncached in + 40K cached in + 2.5K out = **`$0.0530/episode`**) and local 4B weak executive (`DR-Tulu2-4B`, ~19 s GPU = **`$0.00131/episode`** at `$0.25/GPU-hr`).

| Mechanism | Fixed Upfront (USD) | Write + Update / ep | Query / ep | Total Memory Overhead / ep | Parametric $N^*$ @ 10% / 20% / 35% Exec Savings* |
| --- | ---: | ---: | ---: | ---: | --- |
| `no_memory` | $0.00 | $0.00000 | $0.00000 | **$0.00000** | Baseline |
| `h1_equal_compute_2x_sampling` | $0.00 | $0.00000 | $0.05300 | **$0.05300** | Immediate search control (+100% exec cost) |
| `episodic_rag` (2K context) | $0.00 | $0.00005 | $0.00400 | **$0.00405** | 1 / 1 / 1 (positive net margin above 7.6% saving) |
| `structured_procedural_docs` (REM/ExpeL) | $0.00 | $0.00140 | $0.00200 | **$0.00340** | 1 / 1 / 1 (positive net margin above 6.4% saving) |
| **`memo_lora_0.5b_local_rocm`** | $0.00 | $0.00140 | $0.00254 | **$0.00394** | 1 / 1 / 1 (GPU LoRA is only **$0.00005/ep**!) |
| **`sleep_proxy_0.5b_local_rocm`** | $0.00 | $0.00144 | $0.00254 | **$0.00398** | 1 / 1 / 1 (128-pair replay GPU is **$0.00009/ep**) |
| **`metis_4b_native_state_local_rocm`** | $0.00 | $0.00046 | $0.00199 | **$0.00245** | 1 / 1 / 1 (zero synthesis API; lowest per-ep overhead) |
| **`networkidbd_cbp_adapter_local_rocm`** | $0.00 | $0.00135 | $0.00254 | **$0.00389** | 1 / 1 / 1 (1.57 ms/step GPU cost negligible) |
| `mem1_0.6b_rl_cloud_amortized` (6h Vast L40S) | **$4.38** | $0.00036 | $0.00000 | $0.00036 + upfront | **887 / 428 / 241 tasks** |

*\*Parametric sensitivity grid ONLY — assumes hypothetical executive cost reductions (10% / 20% / 35%) purely to size break-even horizons; Item 1 claims zero measured H1/H2 task-accuracy benefit.*

### Key Economic Findings for Item 2
1. **≤ 1B local ROCm training is effectively free compared to API synthesis & query tokens:** On RX 7900 XTX (`gfx1100`), a 64-pair LoRA update on `Qwen2.5-Coder-0.5B-Instruct` takes **7.45 s** (`$0.00005/ep` amortized across 10 episodes), whereas reflection synthesis + executive sub-query tokens account for **>92%** of MeMo-LoRA's recurring dollar cost.
2. **Full 100-task Tier-1 6-arm study fits comfortably inside project daily caps:** Running 6 arms × 100 tasks on **both** a strong API executive (`~$38.48` total API spend, well below `$100/day`) and a local 4B weak executive (**3.51 local GPU-hours**, costing `$0.18–$1.05` across the `$0.05–$0.30/GPU-hr` sensitivity band, `$0` rented GPU spend) is economically clean and repeatable.
3. **Upfront cloud RL training changes break-even dramatically:** Even a modest 6-hour Vast.ai L40S RL run (`$4.38`) pushes MEM1's break-even horizon to **241–887 future tasks**, motivating testing local online/LoRA/native-state arms before investing in cloud RL updater training.

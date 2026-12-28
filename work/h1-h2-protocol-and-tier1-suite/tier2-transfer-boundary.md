# Tier-2 Grounded Repository-SE Transfer Boundary Specification

**Work item:** [`h1-h2-protocol-and-tier1-suite`](README.md) (Item 2b)  
**Target unqueued execution item:** Item 5 (Tier-2 Grounded Repository-SE Transfer — **NOT queued or executed in Item 2b**)  
**Date:** 2026-12-28  
**Isolation rule:** Strictly isolated from all `evoh-a` and `evoh-b` codebases, task archives, and historical pilot outputs.

---

## 1. Purpose & Architectural Continuity

Tier-1 (`suite/manifest.json`, 108 synthetic episodes across 6 novel internal Python packages) provides fast, high-power causal attribution over all five H1/H2 failure modes (`forward_transfer`, `retention_reprobe`, `fact_api_migration_v1_to_v2`, `procedural_interference_trap`, `late_plasticity_probe`). Tier-2 validates whether mechanisms surviving Tier-1 transfer to real, grounded open-source repository maintenance without changing the harness or memory contract:

- **Identical OpenCode V2 Plugin:** [`plugin/`](plugin/) (`evoh.h1_h2.memory`, `@opencode/plugin@2.4.5`) using exact `memory_query` / `memory_status` tools, `ctx.session.hook("context")`, `ctx.shell.hook("create.before")` `bwrap` filesystem isolation, and synchronous redacted JSONL telemetry.
- **Identical Dual-Token 8-Operation HTTP Sidecar:** [`src/memory_service/`](src/memory_service/) on `transformers==5.27.1` (`query_token` read-only vs. harness-only `admin_token`, `RLock` serialization, bitemporal provenance, complete continuation snapshots, and `GPUCoordinator`).
- **Identical Executive Strata:** `github-copilot/gpt-6.1-sol#medium` (strong), `github-copilot/gpt-6-luna#medium` (mid/fast), and local `Qwen/Qwen3-4B` (`enable_thinking=False`, weak).

---

## 2. Concrete Candidate Open-Source Repositories & Task Sources

To ensure zero contamination from `evoh-a`/`evoh-b` while keeping local `pytest` / offline builds lightweight and reproducible, Item 5 selects pinned minor-version release & bug-fix pairs from stdlib-light, permissively licensed Python open-source repositories (plus an optional Java extension using fresh pinned upstream releases if needed):

| Candidate Repository | License | Target Version / Migration Window | Grounded H1/H2 Maintenance Regimes |
|---|---|---|---|
| **`pallets/click`** | BSD-3-Clause | `8.1.x → 8.2.x` minor CLI/parameter contract shifts & regression fixes | Multi-file bug localization, deprecation/API migration (`fact_api_migration`), reusable CLI test idioms |
| **`pypa/packaging`** | Apache-2.0 / BSD-2-Clause | `24.0 → 25.x` PEP 440/508/639 specifier & marker parser changes | Strict spec invariants, version-parser interference traps (`procedural_interference`), fast pure-Python `pytest` |
| **`encode/httpx`** | BSD-3-Clause | `0.27.x → 0.28.x` transport/client timeout & proxy deprecation shifts | Async/sync API migration, subtle sibling transport interference, realistic multi-module repo maintenance |
| **`pydantic/pydantic-settings`** *(late plasticity candidate)* | MIT | `2.6.x → 2.8.x` env-source precedence & field-alias changes | Reserved as unseen late-stream real-repo plasticity transfer target |

### Checkout, Hidden Grader & Network Control Boundaries
1. **Fresh outside-repo checkouts:** Every Tier-2 episode materializes a clean git checkout at its pinned pre-fix commit under `/tmp/opencode/h1-h2-tier2/<run_id>/<ep_id>/workspace/`, strictly outside `${REPO_ROOT}`.
2. **Hidden upstream regression tests:** Upstream test patches fixing the target issue are held outside the solver workspace and applied only during post-run `bwrap` grading over allowlisted repository source paths (`--noconftest`, cleared `addopts`, exact JUnit XML test count & zero-skip enforcement).
3. **Declared network-control modes:**
   - **`online_logged` (Primary realistic daily-harness mode):** Preserves standard network access and OpenCode `websearch` / `webfetch` tools (matching operator direction for realistic minimal-harness evaluation) while logging every external lookup in `plugin_telemetry.jsonl`; git remotes/tags pointing at future fix commits are stripped from the local checkout.
   - **`offline_bwrap` (Optional controlled sensitivity mode):** Re-runs winning arms with `bwrap --unshare-net` and pre-populated wheel caches to separate genuine internal memory recall from web documentation lookups.

---

## 3. Explicit Numerical Tier-1 → Tier-2 Promotion Rules

Only memory arms that survive Tier-1 (Items 3 & 4 on `HOLDOUT`) advance to Tier-2 (Item 5). An arm is promoted **if and only if** it meets all four criteria (or an explicitly DEV-calibrated amendment locked in `data/protocol-spec.json` prior to HOLDOUT execution):

1. **Positive Net Transfer over `no_memory`:** Strictly positive net gain `newly_solved - memory_induced_regressions > 0` on `HOLDOUT` across at least **2 of 3** executive strata (with `memory_induced_regressions` rate `< 10%` of baseline-solved tasks).
2. **Competitive with H1 Immediate Compute or Viable Amortization:** Either achieves non-negative solve-rate delta vs. `h1_budget_matched_inference` (where `budget_match_status == "matched"`) **or** sits on the strict Pareto quality–cost frontier with break-even amortization horizon **`N* <= 250`** episodes at the `$0.25/hr` local GPU valuation sensitivity point.
3. **Mid-Stream Fact/API Correction Integrity:** Achieves `v1 → v2` authoritative migration accuracy **`>= 0.50`** without catastrophic collapse on unrelated `retention_reprobe` episodes (`retention >= 0.70` of `no_memory` baseline).
4. **Licensing & Resource Guardrails:**
   - Total storage under gitignored `tooling/` remains strictly `< 100 GiB`;
   - **`IAAR-Shanghai/Metis-4B` research-only boundary:** `MemTensor/Metis` modeling code carries the **PolyForm Noncommercial 1.0.0** license (weights Apache-2.0). If `metis_4b` promotes to Tier-2, it remains strictly inside research-only evaluation artifacts and is never bundled into any commercial Apache-2.0 release.

# Feasibility evidence and resource scenarios

## Revision 2 corrections

Provider usage is **GitHub Copilot**, monitored manually by the team. The Anthropic per-token scenarios below are retained as **replaced historical calculations**, not the operating cost model. Early easy-tier outcomes count requests, tokens when available, turns and elapsed time per verified fix; hard-tier outcomes emphasize solve rate under matched budgets. Detailed billing instrumentation can wait for baseline design. AWS pricing calculations remain unchanged.

The `nvidia-smi` and `lscpu` failures reflect the bubblewrap view: fresh `/dev` and no mounted `/sys`. They do not establish that the host lacks a GPU. GPU access is not needed for these CPU-only trials. Available JDK 21.0.13.1 is used for revision-2 checks. RAM should be reported with units: 33,209,446,400 bytes is about 33.2 decimal GB or 30.9 GiB; compare the assumed range only after normalizing units.

Current fault, mutation, historical replay, kernel calibration, optimization and isolation results are linked from [revision2.md](revision2.md). The remaining material below describes revision-1 execution and historical resource scenarios.

## Observed environment

[Environment record](data/environment.json) preserves exact commands, outputs and missing-tool failures. Host-visible observations: Linux x86_64, 20 logical CPUs, 33,209,446,400 bytes RAM (about 30.9 GiB), JDK/javac 25.0.5.1, Maven 3.8.7, Python 3.12.3. This is below the upper assumed 32–64 GB envelope, and available RAM varies with foreground work. `lscpu` cannot read the sandbox sysfs CPU entry; `nvidia-smi` cannot communicate with the driver. Gradle, OpenJML and JBMC are absent from PATH. No GPU residency/inference/update claim follows from the project hardware assumption.

## Executed checks

Every command, working directory, environment override, timeout, exit code and resource log is stored under `data/logs/` and aggregated in [data/feasibility.json](data/feasibility.json). [run-feasibility.py](run-feasibility.py) executes builds serially with a 900-second limit and 4 GiB Java heap; authored kernel commands use 300-second limits and 2 GiB heap. Maximum RSS from `/usr/bin/time -v` is an observed maximum-process value, not a simultaneous process-tree memory sum.

| Check | Result | Elapsed seconds / peak RSS KiB | Scope |
| --- | --- | --- | --- |
| Gson clean targeted baseline | Pass; 56 JsonWriter + 23 additional JavaTime tests, none failed/skipped | 57.430 / 812,240 | Main module and its test sources compiled; test subset, initial isolated dependency cache. |
| Jackson 3.3.0 clean targeted baseline | Pass; 5 Base64Variant tests, none failed/skipped | 22.877 / 720,504 | Release main/test sources compiled; shared cache after Gson, wrapper Maven 3.9.11. |
| Kernel compile `-Xlint:all -Werror` | Pass | 0.465 / 113,920 | Two project-authored Java files. |
| Kernel differential/metamorphic checks | Pass; 100 seeded random cases per family plus 3 top-k / 4 union edge cases; 2 wrong outputs rejected | 0.065 / 45,760 | Concrete development cases, exact output/input-ownership checks; not an ESC proof. |
| Representative driver/JFR | Pass; checksum and union count returned | 0.315 / 90,680 | 50,000 integers/k=64 and 4,096 intervals; JFR availability, not stable hotspot attribution. |
| G01 injected regression visible check | **Expected rejection**: 1 failure + 1 error in 56 writer tests | 13.897 / 764,504 | Zero rejected and custom Number `-0.0` rejected; independent RFC regex test caught the fault. |

G01 overlay application/reversal both exited 0. The test's nonzero exit is preserved as a successful fault-detection observation, not hidden as an environment fix. Original pinned source was restored; generated task build outputs remain disposable. All nine fixture overlays passed source applicability checks. Reserved outcomes were not run. Full `mvn clean verify` (Gson reactor) and `./mvnw -B -ff -ntp verify` (Jackson) remain documented later checks; targeted `test` evidence is not substituted for those full protocols.

Gson's inherited `--illegal-access=deny` is ignored by JDK 25; its explicit exports remain active. Jackson's compiler warns that `-source/-target 17` without system-module location may not establish JDK 17 compatibility. Upstream warnings were retained; no build configuration was altered to silence them. Authored kernel compile was warning-free. JFR's very short recording does not establish accurate hot-path proportions. Recording hash/path and summary are in [data/jfr-recording.json](data/jfr-recording.json) and the summary log; the binary stays in ignored tooling storage.

### Evaluator throughput and adapter boundary

Simple serial arithmetic gives about 63 evaluations/hour at Gson's observed cold setup cost, 157/hour at Jackson's cost, and 259/hour at the warm G01 check cost. These are illustrative reciprocals, not measured sustained search throughput. Compiler invalidation, full independent checks, forks, failed proposals, repairs, JIT warmup and model calls can dominate. Two workers would at most double the arithmetic estimate under an untested no-contention assumption; start serially and measure a two-worker configuration before adopting it.

Pinned OpenEvolve `openevolve/evaluation_result.py` takes numeric metrics plus artifact diagnostics. A future Java `evaluate(program_path)` adapter should compile/reset, run fixed correctness checks, then time valid candidates; return finite `combined_score`, validity and raw timing/allocation descriptors, with command/counterexample artifacts. Invalid candidates must never rank as a performance winner. Disable model-rubric blending for correctness outcomes.

Pinned Shinka `shinka/core/evaluation_results.py` requires `correct.json` with a boolean, usable `metrics.json` with finite score, and a clean evaluator exit for claimed correctness. Its Go example shows external program execution and result-file generation; that is a pattern, not a Java adapter. Use separate public development metrics and private diagnostics. A field named `private` does **not** by itself enforce final-data isolation; baseline design must keep final assessments outside mutation feedback. Neither adapter was implemented or run.

## AWS scenarios — D09

Official AWS Linux/NA software On-Demand price maps accessed 2026-11-29 give the same rates for provisional us-east-1 and comparison us-west-2:

| Instance | USD/instance-hour | vCPU / host RAM | 24-hour compute | Model with USD 3/day overhead reserve |
| --- | --- | --- | --- | --- |
| c6g.2xlarge | 0.2720 | 8 / 16 GiB | 6.5280 | 9.5280/day |
| g6.xlarge | 0.8048 | 4 / 16 GiB | 19.3152 | 22.3152/day |
| g5.xlarge | 1.0060 | 4 / 16 GiB | 24.1440 | 27.1440/day |

Exact region names, currency records and rate codes are in [data/aws-prices.json](data/aws-prices.json). With reserve R=3, one-instance affordable hours are `min(24, (30-R)/hourly_rate)`; each listed type permits 24 hours under that **model**. Multiple instances share the USD 27 compute allowance; hours cannot each consume it independently. Reserve is an assumption, not a quoted overhead price or enforced spending cap.

Actual EBS size/IOPS, snapshot persistence, transfer volume, public IPv4, monitoring and taxes are unpriced unknowns. AWS page explicitly charges these separately where applicable; per-second Linux billing has a 60-second minimum. No instance was launched. c6g is an ARM candidate, so JNI/native dependencies, JDK image and performance comparability require architecture-specific validation; do not reuse x86 timing as ARM performance evidence. GPU-instance model residency, driver support and quotas were not measured. Their 16 GiB host RAM is smaller than the assumed local upper envelope. These prices favor optional CPU offload if needed, not automatic GPU rental.

## Provider scenarios — D10 (replaced; historical only)

Use documented first-party standard, uncached token rates solely for arithmetic. No account/model availability or quality is assumed. Inputs include system/tools/history/diagnostics; output includes reasoning/generated text as billed. Illustrative 20% retry/review overhead is charged to token volume, plus USD 10/day for additional tool/call uncertainty. Cached/batch discounts are not needed to make the scenarios fit.

| Scenario | Base token volume / rates per million | With 20% token overhead + USD 10 reserve |
| --- | --- | --- |
| 200 calls at 20k input + 2k output | 4M input / 0.4M output, Sonnet 4.6 $3/$15: USD 18 | USD **31.60/day** |
| 400 calls at 40k input + 4k output | 16M / 1.6M, same rates: USD 72 | USD **96.40/day** |
| 100 complex calls at 50k input + 5k output | 5M / 0.5M, Opus 4.6 $5/$25: USD 37.50 | USD **55/day** |

These are alternative scenarios, not simultaneous allowances. Count every proposal, repair, summary, routing, review, embedding and selection call in actual baseline accounting; tokens per call can grow with retained history. A 500-call version of the second scenario would exceed USD 100 with the same overhead. Model/provider spend remains separate from AWS infrastructure even when inference is billed through a cloud marketplace. The assistant's research-session billing is not measured by these workload projections.

## Recommendation and evidence debt

Run the initial Java/evaluator pilot locally and serially. Begin with a fixed provider configuration and the unchanged OpenCode baseline; select a local model pool only after GPU tooling/residency evidence exists. Optional c6g CPU offload is economically plausible but requires ARM validation. Choose rented GPU capacity only for a separately measured need.

Remaining baseline prerequisites: validate all reserved/task selector outcomes, produce independent final suites, establish full regression checks, isolate answer materials, pin dependency/cache identity, define JMH/warmup/forks and repeated-run uncertainty, implement one Java evaluator adapter and complete token/runtime accounting. OpenJML semantic proofs and a real consuming application/profile are evidence debts. None is represented as a passing experiment.

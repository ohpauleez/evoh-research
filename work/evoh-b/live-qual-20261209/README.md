# evoh-b implementation-phase live checks (L2), 2026-12-09

**Scope (operator decision).** The L2 live checks of `docs/evoh_prototypeB.md` §4 only:
- **Phase 6:** one short live check of the C10 lifecycle.
- **Phase 8:** the two-block qualification. Block 1 runs one DEV task at k=1 and produces a validated, promoted
  generic tree. Block 2 runs one DEV task that starts from that parent at agg k=2, which is also the required k=2
  smoke run.

**Setup.**
- **Cap:** $50 hard cap.
- **Tasks:** block 1 `gson-56283e3343`, block 2 `gson-2bc8b5ea5b`.
- **Models:** executor Luna `#medium`; Opus `#xhigh` authors; Sol selector, reflector, B1 root, probe writer and
  consolidator; Luna test writer, fact splitter, deduplicator and sub-calls.
- **Host:** OpenCode v2.4.4; kernel sandbox `rlimit-watchdog` under Bubblewrap (no user systemd bus).
- **Before spending:** both checks were rehearsed with the mock model (zero spend) using the same commands.

**Result: both L2 checks pass.** The live runs found three defects. Each is fixed with a regression test and
confirmed live (§3). Total spend was **$16.86** (§4). No effect is claimed: each block has one task and two base
runs.

## 1. Phase 6: C10 bounded revision (`phase6-c10/`, `phase6-c10-after-fix/`)

`evoh live-check c10` (new, `core/live_checks.py`) runs real executor runs on `gson-fdb93ae603`. Each run uses a
tree whose only component is a C10 policy, through the production launcher: the policy frozen from the tree, the
kernel sandbox, T0, hidden evaluation, and a journaled ledger with the spend guard.

| Policy | C10 path | Outcome | Cost |
|---|---|---|---|
| `compile` | **accept** with no continuation (the executor compiled on its own) | T0 pass, hidden full pass | $0.0074 |
| `compile` + `module_tests` (before the fix) | continuation → executor ran `mvn -o -q -pl gson test` → **invalid_delivery** | T0 pass, hidden full pass | $0.0064 |
| `compile` + `module_tests` (after the fix) | continuation (the prompt names the start-state failure) → executor ran the suite → **accept**, `baseline_failures_only: [EnumWithObfuscatedTest.testEnumClassWithObfuscated]` | T0 pass, hidden full pass | $0.0074 |

The accept, continuation and `invalid_delivery` paths were all exercised live. The `invalid_delivery` was the
defect in §3.1.

## 2. Phase 8: two-block qualification (`phase8-stream/`)

The stream was created with `evoh stream --task gson-56283e3343 --forced-k 1 --block-size 1 --cap-usd 48.5
--margin-usd 4`. Block 2 was appended to the same stream with `--task gson-2bc8b5ea5b --forced-k 2 --append`.
The stream's identity is `epoch:2f4283dfabf9b46d`.

| | Block 1 (`gson-56283e3343`, k=1) | Block 2 (`gson-2bc8b5ea5b`, agg k=2) |
|---|---|---|
| Start | H0 (empty archive) | **`gen:1602b2634a5b6c7b`, block 1's promoted parent** |
| Visibility arm (randomized, logged propensity) | `view+lessons` (p=0.25) | `lessons` (p=0.25) |
| Population | base1, base2, inv1, dom1, agg1 + bought replicate agg1rep | base1, base2, **inv1, inv2, dom1, dom2, agg1, agg2** + bought replicates agg1rep, agg2rep |
| Hidden outcomes | base 0/2; inv1 fail; dom1, agg1, agg1rep pass | all 10 pass (base 2/2 from the inherited parent; recorded stock rate on this task 9/16) |
| Candidate-independent tests | 5 reproduction, 4 preservation, 3 entry-point, all valid on the start state | 2 reproduction, 4 preservation (no entry point found for the named API) |
| Selection | r0: probe dominance removed base2; r1: dominance removed both bases; the Sol selector chose `agg1rep` (pass) | r0: dominance abstained (no strict superset); selected `agg1rep` (pass) |
| B3 | width pinned 1; extra-replicate purchase randomized (buy, p=0.925) | width pinned 2; purchase randomized (buy, p=0.075, the exploration branch) |
| B1 (adaptive, Sol root + Luna sub-calls) | ran before and after the proposals: 6 and 3 root turns | ran |
| B2 reflection | `NO_ENTRY` for every component: the B1 rows are `confounded` (bundled edits, no ablation) | `NO_ENTRY` for every component (same reason) |
| Derived generic tree | `gen:1602b2634a5b6c7b`: valid, re-executed 2/2 pass, genericity **verified** (splitter ran, 2 tagged task facts stripped, none kept) → **promoted, active** | `gen:c7976dac7622610b`: valid, re-executed 2/2 pass, sent to `research` by the strict screen (defect §3.2; verified after the fix) |
| Parent credit | — | `gen:1602b2634a5b6c7b` credited with the base outcomes [1.0, 1.0] (`applications: 2`) |
| LID | unavailable (no committed neighbours yet) | condition (a) **measured**: similarity 0.35–0.57 to block 1's successful runs, T0 reward gap 0; (b) unavailable (no program sub-calls), so the status is unavailable, not false |
| Experience bank | no admitted lesson | 1 lesson admitted at the block end (the Sol consolidator decision was journaled: 1 bought, 0 replayed) |
| Commit | v0001, no errors, P16 passed | v0002, no errors, P16 passed |
| Cost (ledger) | **$5.98**: Opus $5.03 (3 sessions, about $1.66 each), B1 root $0.60, probe writer $0.13, selector $0.09, executors $0.11 (8 runs) | **$10.85**: Opus $9.65 (6 sessions), B1 root $0.56, probe writer $0.37, selector $0.17, executors $0.07 (12 runs) |
| Wall time | 67 min | 58 min |

**Phase 8 criteria:** block 1 produced, validated, re-executed and promoted a derived generic tree, and block 2
started from it at agg k=2. **Both met.**

The inherited tree is generic procedure:
- `systemprompt.md` routes symptom-only and equality failures to two skills;
- `reproduce-symptom` is a reproduction matrix before editing;
- `value-equality-contract` covers the comparand set and representation matrix;
- tool guidance covers `evoh_commit`.

The only workspace-specific note, about Gson's pre-existing `EnumWithObfuscatedTest` failure, was stripped as a
task fact.

**Not exercised live in this stream:**
- C10: no editor wrote a C10 policy (covered by Phase 6).
- C11 programs: no evolved tree carried a program, so the executor had no program tool.
- Improver-library channels: the library stayed empty because B2 wrote `NO_ENTRY`.
- Promotion candidates.
- Crash or resume: covered by the L1 fault-injection tests and the TLA+ model.

## 3. Defects found live (fixed, each with a regression test in `tests/test_live_findings.py`)

1. **C10 `module_tests` could never pass on Gson.**
   - **Cause:** `EnumWithObfuscatedTest.testEnumClassWithObfuscated` needs the obfuscated build and fails on every
     start state under a plain `mvn test`. C10 judged the suite absolutely, so every such policy ended
     `invalid_delivery`.
   - **Fix:** test checks are judged like T0, against the kernel's pristine baseline. A run whose failures are all
     start-state failures, every one listed by name, counts as passing. The continuation prompt names those
     failures.
   - **Evidence:** a replay of the recorded live trace; a live re-check (continuation, then accept).
2. **The strict genericity screen rejected a clean tree.**
   - **Cause:** the live Luna splitter flagged three passages the editor had tagged as task facts, echoing the
     `<!-- evoh:task-fact -->` marker. The tag layer had already removed them, but the marker made the exact match
     fail, so they counted as "unapplied" and block 2's tree went to `research`.
   - **Fix:** spans are compared without tag markers, including a marker cut off at the end.
   - **Evidence:** the recorded spans now verify, while a stray span still blocks activation. A live re-screen of
     block 2's tree (`rescreen-block2/`, $0.0014): the fresh splitter flagged 3 spans, the tree is verified,
     unchanged, and has the same id.
3. **The seeded Copilot credential stayed in kept gateway state** (security).
   - **Cause:** only the P-track study runner scrubbed credentials. 42 gateway state directories kept under this
     directory still held the credential row.
   - **Remediation:** all 600 gateway state roots under `work/evoh-b/` and `/tmp/opencode/` were scrubbed (0 rows
     remain). No token string appears in any file. No other `work/` area holds gateway databases, and nothing was
     committed.
   - **Fix:** `OpenCodeGatewayService.stop()` now scrubs after every seeded start, including a start that fails
     after seeding. A failure to scrub writes `CREDENTIAL_SCRUB_FAILED` and warns.
   - **Evidence:** unit tests, plus a real-OpenCode test seeded from a fake host DB with the real schema.

The fixes changed the harness, so the infrastructure epoch changed and this stream can no longer be appended to,
by design. A further block needs a new stream.

## 4. Spend

| Item | USD |
|---|---|
| Phase 6 C10 check (2 runs) | 0.0138 |
| Phase 6 re-check after the fix (1 run) | 0.0074 |
| Phase 8 block 1 | 5.9776 |
| Phase 8 block 2 (staged) | 10.8530 |
| Phase 8 block-end commit roles (Sol consolidator) | 0.0024 |
| Re-screen of block 2's tree (Luna splitter) | 0.0014 |
| **Total** | **16.856** |

All amounts come from the journaled ledgers. No call had an unknown cost, and no reservation was recovered.
Opus authoring was 87% of the spend. Design budget: Phase 6 ≤ $5 and Phase 8 ≤ $28 (implementation-phase total
$75); operator cap $50.

## 5. Open for the operator

- **Block 2's tree `gen:c7976dac7622610b`** is in `research` in v0002 because of defect 2. Its re-screen now
  verifies. It can be restored with
  `evoh archive restore --root work/evoh-b/live-qual-20261209/phase8-stream --tree-id gen:c7976dac7622610b --genericity-review <id>`,
  which publishes v0003. This is not needed for the Phase 8 criteria.
- **Next tranche (design §4 and the Spend row of the operator decisions):** the Phase 2–5 L3 measurements;
  agg-mode testing; persistent-archive streams; and checking and tuning visibility control, the experience bank
  and C11 programs, which need programs in evolved trees or a seed program delivered.

**Data.** The reports, stream definitions, ledgers, staged task records and published state versions are tracked; the raw runs are in the release archive `live-qual-20261209.tar.zst` (fetch and extract with `scripts/fetch_data.py fetch live-qual-20261209.tar.zst --extract`; see [`../DATA.md`](../DATA.md)).

## Files

- `phase6-c10/`, `phase6-c10-after-fix/`: C10 check reports (`c10_check_report.json`), run directories, ledgers.
- `phase8-stream/`:
  - `stream.json`, `stream_report.json`, `ledger.jsonl`;
  - `blocks/<block>/` (snapshot, staged task artifacts, work directories, decision journal);
  - `state/v0000–v0002` (the published state versions).
- `phase8-block1.log`, `phase8-block2.log`: CLI output.
- `rescreen-block2/rescreen_report.json`: the live re-screen, including the splitter's raw replies.

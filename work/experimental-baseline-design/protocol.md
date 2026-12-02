# pilot-v2 — prototype-driving experience reuse

**Active design, within the current experimental-baseline-design work item.** This incorporates
B10–B19 and the user's approved analysis. Baseline-v1 is preserved byte-for-byte; pilot-v1 is preserved
as an explicitly telemetry-redacted historical snapshot in [the catalog](history/catalog.json).
Its old receipt identifies original bytes; the catalog identifies retained bytes and transformations.
Earlier reviews describe their dated versions, not acceptance of unchanged execution today.

## First useful milestone

Use the stock OpenCode binary/provider inside a fresh filesystem and private service/database.
Pin C1 (`github-copilot/gpt-6.1-sol`) as session/default/helper model; deny optional subagents and
questions with documented ordered permissions. Verify actual routing, non-interactive behavior and
path visibility, including a fresh `/tmp` and host `/tmp/opencode` canary. Model overrides do not
modify the installation and are recorded workflow differences from daily use.

Three source/recovery smoke episodes qualify operation, not comparative limits. They use a 45-minute
outer envelope and 256-primary-step soft guard, whose final-step behavior is explicitly recorded.
Prefer **steps-and-wall**, with a hard wall watchdog and observed soft-step overshoot; wall-only is
an honest fallback. Neither means provider-request admission. Private-store stats are useful only
after verifying the database starts empty, the service binding and helper-usage coverage. Host
aggregate statistics are omitted, not repurposed as episode measurements.

## Comparison and cap selection

After smoke chooses one provisional stratum, author/qualify five final sibling instances privately
and designate their holdout before future-task calibration. Then run all **27 N calibration episodes**
(three per four source/five future roles) at the common 45-minute/256-step acquisition envelope.
Keep completed-tool checkpoints, failures and censoring. Select comparative step/wall limits from
those 27 runs **before R/D**, using the latest policy checkpoint at a cap, not the earliest secretly
correct candidate. Low-soft-step projections are diagnostics; fresh comparative N episodes remain
necessary. The twelve source acquisitions are reused as banks at their declared longer acquisition
envelope, not recollected or cherry-picked merely because comparative limits are smaller.

N is fresh stock OpenCode without cross-task memory. R adds one bounded episodic record; D adds a
procedural document made from exactly the same selected source input. **S performs one fixed
verify-and-revise continuation after the first submission when budget remains**, within twice N's
wall/primary-step allowance. Save the first candidate, resume the same session once, and grade the
final continuation/cap candidate; never select the better candidate using private checks. New input
resets OpenCode's per-agent step allowance, so enforce total episode time/observed steps separately.

Exactly three banks in one stratum, no fillers, fixed five-role future mix: G05/G06 near transfer and
J01/J02/J04 cross-repository transfer. J03 remains excluded. Pairings are fixed by development briefs;
[the published mapping](data/retrieval-mapping.json) identifies weak matches and redundant oracle
diagnostics. Construct all four source documents for the final/daily pool; log unused development
documents. No cost-amortization matching, population-transfer, forgetting or learned-model claim.

## Prototype and confirmation

The next milestone must deliver a reversible **capture → normalize/package → distill → store →
retrieve/prepare** CLI or tool, built on the delivered memory core, and demonstrate a real completed
daily-session loop using installed interfaces. [Its command/acceptance contract](daily-memory-tool.md)
is explicit; logging three ecological episodes alone does not close PROTOTYPE. Daily P remains
ecological and is never pooled with task episodes.

Each held-out grader needs private correct/intended-fault/preserving controls. Sealed manifests bind
grader/control identities and the final-brief retrieval-mapping receipt under an already frozen policy.
Renew operator confirmation before one fixed three-bank final batch; do not tune retrieval, prompts
or bank construction to the final mappings. Reclassified/replaced instances need new designation.

## Reading and validation

See [comparisons](comparisons.md), [task/calibration protocol](task-and-probe-protocol.md),
[runtime policy](opencode-baseline.md), [boundary/holdout](isolation-and-evaluation.md),
[analysis](analysis-and-gates.md), [notebook](notebook-and-costs.md), [adapters](evidence-adapters.md),
[next milestone](next-milestone.md) and [review disposition](review-disposition.md).
Active record schemas are version 3. Older evidence is not silently migrated or pooled.

```sh
python3 work/experimental-baseline-design/build-contracts.py
uv run --with 'jsonschema==4.26.0' python work/experimental-baseline-design/validate-artifacts.py
uv run --with 'jsonschema==4.26.0' python work/experimental-baseline-design/validate-artifacts.py --check-only
```

The last command checks saved inventory/hash freshness before read-only revalidation. Named README/
review closeout files are excluded, not arbitrary future files. All JSON paths are project-root unless
marked logical/archive-relative. Design/helper tests do not qualify the launcher, private stats,
graders, paid smoke or real daily integration; those remain the concrete next-milestone acceptance work.

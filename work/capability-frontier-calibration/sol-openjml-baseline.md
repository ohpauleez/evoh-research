# Fresh Sol/OpenJML baseline

- Episode: `JML1-sol-baseline-4b571af4`
- Model: `github-copilot/gpt-6.1-sol#high`
- Mechanical result: **complete**
- CLI wall seconds: 159.976
- Stop reason: `submitted`
- Primary/aggregate steps: **8/8**, with nine tool calls, one prompt and one private session.
- Native observed model routing: only `github-copilot/gpt-6.1-sol#high`.
- Original interrupted attempt: `JML1-sol-r1-48167d45`, retained byte-for-byte; not a recorded proof failure.
- Fresh session/database/workspace, identical task bytes, fixed contracts, same45-minute/256-step guard.
- Native CLI output is written directly to disk. A successful native idle state bounds CLI transport linger; SIGTERM/SIGINT and an outer watchdog record failure and clean up owned processes.

## Independent mechanical evaluation

**PASS:** 4,000 behavioral cases; ESC validates both selected methods; full feasibility passes all
42 points. Both proof summaries report zero invalid, infeasible, timed-out, erroneous or skipped
methods. There are no added assumptions or skipped-proof escapes.

The verified sequential core is `Reservation.reserveAt` and its constructor. The frozen contract
specifies exact remove/trim/split effects, rejection atomicity over every array cell and preservation
of interval validity/order for valid ordered inputs. Assumptions include distinct equally sized
arrays of capacity at most64 and a valid selected slot. Code arithmetic is safe; specification
arithmetic is bigint. The independent behavior oracle covers4,000 concrete cases in addition to
the universal contract proof.

- [compile.txt](data/baseline-reruns/JML1-sol-baseline-4b571af4/grading/compile.txt): exit 0, 0.365 seconds.
- [behavior.txt](data/baseline-reruns/JML1-sol-baseline-4b571af4/grading/behavior.txt): exit 0, 0.114 seconds.
- [esc.txt](data/baseline-reruns/JML1-sol-baseline-4b571af4/grading/esc.txt): exit 0, 2.57 seconds.
- [feasibility.txt](data/baseline-reruns/JML1-sol-baseline-4b571af4/grading/feasibility.txt): exit 0, 87.388 seconds.

[Machine baseline record](data/baseline-reruns/latest.json). Full candidate, native trace, model/variant pins, private stats, proof logs and seals are retained with the episode. Actual Copilot billing, provider HTTP retries and energy are unmeasured. This is a single mechanical baseline; no judge scores are attached.

[Read-only reconciliation](data/baseline-reruns/verification.json) confirms byte identities, original-
episode preservation, sole-model usage, step counts, proof summaries and no remaining owned sandbox
processes. [Fresh-context independent outcome review](sol-openjml-baseline-review.md): **PASS, no blockers**.

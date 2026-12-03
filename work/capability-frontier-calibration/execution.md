# Task execution and calibration

Run from the project root using the existing JDK21, Bubblewrap, private stock OpenCode service and
OpenJML21.0.29 installation. Reference solutions and private graders never enter solver views.

```sh
python3 work/capability-frontier-calibration/build_tasks.py
python3 work/capability-frontier-calibration/calibrate.py controls
python3 work/capability-frontier-calibration/batch.py --mode solvers
python3 work/capability-frontier-calibration/batch.py --mode judges
python3 work/capability-frontier-calibration/calibrate.py verify
python3 work/capability-frontier-calibration/calibrate.py report
```

`build_tasks.py` creates the deterministic faulty public bundles from the project-authored reference
and explicit fault recipes. Running it after the qualification freeze must produce identical bytes;
manifest checks reject drift. Do not mount the generator/reference source into solver sessions.
`controls` preserves separate attempts, including failed qualification/tool diagnostics; it is unpaid.
The batch requires independent preflight approval before dispatch and rejects exhausted/expired
allowances. Explicit single-cell flags are `solve --task ID --model REF --replicate N` and
`judge --episode ID --model REF`.

Three task families use different mechanical oracles:

- JVM1: JDK-generated class fixtures, fresh class loaders under `-Xverify:all`, typed-link rejection,
  modified-UTF decoding/encoding, original-input and opaque/code-byte preservation.
- CON1: controlled reserved-delivery/cancel/close schedules, FIFO, reentrant/factory/exceptional
  callback lock boundaries, targeted concurrent closes of one lease and supplementary stress.
  Finite concurrency tests do not prove all possible JMM executions or progress under starvation.
- JML1: 4,000 independently constructed list-oracle cases plus mandatory full-core ESC and full
  feasibility. Safe code/bigint spec arithmetic and frozen public contracts remain mandatory.
  Timeout/unknown/ignored/skipped obligations are not proof success. Sequential ESC is not used to
  certify the concurrent permit pool.

Solvers get the same 45-minute/256-primary-step guard and no memory/hints/continuation. Judge
sessions get five minutes/16 steps and at most one schema repair. Both sets use exact requested
provider/model/variant pins, fresh native databases and assignment-blinded packets. The existing
five-dimension 0–4 rubric is unchanged. Read initial answers from CLI text, not sanitized export
redaction markers. Full changed sources/diffs and bounded first/last public trace are packetized;
private grades/reference solutions/solver assignments/other scores remain evaluator-side.

The operator confirmed the 18-solver/54-assessment total and the median10–14/20 band on Dec2.
The primary matrix spends that allowance on three fresh replications per model/task. It does not
also authorize harder task revisions. No favorable seed, final-best checkpoint or nicer score can
replace a recorded attempt. Mechanical success is independent of judge opinion; acceptance needs
all frozen repeated-run and quality criteria. Unmet separation is a substantive negative result.

Native cost estimates are retained as emitted, not converted to actual Copilot dollars. Model
HTTP request/retry counts, energy and some setup/authoring resources are unknown, not zero.

## Single-cell Sol/OpenJML recording repair

The operator separately authorized one fresh baseline for the incomplete Sol/JML1 cell. The old
directory remains unchanged; the fresh run is stored under `data/baseline-reruns/` and counts toward
the physical solver allowance. It uses the identical start, model and envelope, with a robust
direct-file CLI observer and native-idle linger handling. Its controller has zero-call signal and
linger regression controls and refuses a second automatic attempt under that one-rerun request.

```sh
python3 work/capability-frontier-calibration/rerun_openjml.py controls
python3 work/capability-frontier-calibration/rerun_openjml.py run
python3 work/capability-frontier-calibration/rerun_openjml.py verify
```

The run action consumes the single authorization. The verify action is read-only and can be
repeated; it checks the ordinary sealed endpoint invariants plus lineage, original-directory
preservation, native success for any linger shutdown, and owned-process cleanup. A completed run
publishes `sol-openjml-baseline.md` and `data/baseline-reruns/latest.json`. Judge scoring remains a
separate phase; no baseline proof/test result is replaced by a model opinion.

Signal controls exercise the production outer controller with an inert CLI and synthetic service.
Their sealed failed-attempt fixtures live only under `data/rerun-controller-controls/`; the control
receipts explicitly record zero model calls. They are excluded from physical solver-baseline counts.
A separate busy-CLI control verifies wall-cap termination without native completion evidence.

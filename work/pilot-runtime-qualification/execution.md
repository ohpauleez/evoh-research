# Reproduce the qualification adapters

Run from the research root. New episode IDs/workspaces are unique; no command attaches to the
research chat or copies its messages. Model calls require current operator allowance and the
recorded exact references. The initial Dec2 attestation applies only to that day's bounded batch.

```sh
python3 work/pilot-runtime-qualification/qualify.py preflight
python3 work/pilot-runtime-qualification/qualify.py controls
python3 work/pilot-runtime-qualification/runtime_controls.py
python3 work/pilot-runtime-qualification/controller_controls.py
python3 work/pilot-runtime-qualification/qualify.py solve --model 'github-copilot/gpt-6-luna#medium' --task G01
python3 work/pilot-runtime-qualification/qualify.py judge --episode EPISODE_ID --model 'github-copilot/kimi-k3#max'
python3 work/pilot-runtime-qualification/qualify.py verify
python3 work/pilot-runtime-qualification/qualify.py report
```

The recorded batch also uses GPT-6.1 Sol/high on each task and Opus5.5/xhigh plus Sol/high on
every packet. Actual cells are in `data/smoke.json` and the evaluator-only assignment map. Judge
output parsing is now from the CLI text stream, not text-redacted sanitized exports. The original
collection bug/repairs and deterministic zero-call score recovery are retained, never overwritten.

After the original batch exposed missing mandatory JavaTimeTest packaging, the operator approved
four fresh G01/G08 solver cells and twelve fresh judges. `data/active-cell-policy.json` selects the
entire repaired easy-task block and the unchanged hard-task block by package identity. Original
easy-task cells remain historical infrastructure failures. Allowance checks now enforce the dated
ten-solver/thirty-judge total authorization; these commands will reject additional cells after it
is consumed. New paid work requires a newly confirmed explicit allowance.

`preflight` audits mounted jar contents, namespace/canary visibility, fresh native DB tables,
normal foreground-server authentication and resolved scoped model definitions. The required model
definitions were copied from the approved **explicit research-project** model registry without
changing provider/model IDs or endpoints. Global/default-location registries were not equivalent.
The JDK's `/etc/java-21-openjdk` symlink targets are separately mounted read-only. The launcher
does not reuse the provided wrappers' broad host state/home/run mounts.

`solve` has a 45-minute outer watchdog and configured 256-primary-step guard. It exports the N
endpoint before G01's additional fixed-review qualification control and grades independent copies.
`judge` has a five-minute envelope and configured 16-step guard, tool denial, fixed packet/rubric
and at most one repair. Those guards are not exact HTTP request admission. Helper/step-limit
exhaustion behaviors not reached by this batch remain explicit scope debt.

`verify` reads seals, candidates, grading identities, model/variant selections, runtime state,
packet blinding and score provenance without rewriting them. `report` derives notebook/ledger and
tables; it does not rerun models. Source CodeC0/candidate raw bytes are authoritative; Markdown
candidate views are complete text with Python newline decoding, not a byte-for-byte patch format.
Packet integrity is checked on raw packet bytes (including retained carriage returns in trace text).

Live databases/credentials remain in owner-private host workspaces outside the repository and are
not archived. API access uses the normal CLI with `OPENCODE_PASSWORD` in the client environment,
not exposed command arguments. Published logs redact credentials. Solver networking is detective-
only; offline grader networking is namespace-disabled. No enforced solver-egress or universal
absence-of-answer-material claim is inferred from a lexical audit or recognized jar markers.

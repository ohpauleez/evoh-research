# Stock OpenCode baseline and runtime-state capture

## Active pilot-v2 policy (B11–B13)

[sandbox-acquisition-config.json](data/sandbox-acquisition-config.json) is a **deployment template**,
not an applied host setting. It uses documented V2 `model`, `agents.<id>.model`, `steps` and ordered
`permissions`: C1 for default/build/title/summary/compaction/general/explore; optional subagents and
question denied; hidden maintenance agents have no tools; build tools limited to local work and
declared external mounts. There are no `ask` rules in the template. Mount it read-only in the fresh
episode configuration layer, audit effective precedence and verify the resolved rules. The first
wildcard/default rule alone is not the final policy: last matching rule wins. No blanket `--auto`.

The saved `/api/agent` list already contains every registered agent's permissions/request fields.
Retain/hash that complete list; individual GETs are only needed if the list lacks fields. Missing
explicit model fields in the old host capture do **not** prove fallback routing. Pin known helpers
and the default, record every actually used model/provider from smoke, and stop comparative work on
unexpected routing. Unexercised native compaction/helper behavior stays an explicit coverage gap.
The old host default Seaglass model is discovery context, not evidence that an episode called it.

For `opencode run` without a terminal, question calls receive configured denial; any residual pending
permission/form request must be rejected/interrupted by the client/launcher and archived immediately,
not left until the wall cap. Classify that case `interaction_blocked`, distinct from compute exhaustion.
Ordinary denied tool calls that the agent recovers from remain logged. A human response is assistance.
Qualification includes permitted cache/JDK/Maven reads and denied outside paths, a denied question,
and a harmless test-only residual-ask event to exercise the handler. Tool permission rules do not
replace filesystem/network confinement. Scanner/normalization cases must be checked in the actual jail.

Use a private service **and demonstrably empty database** with fresh HOME/XDG directories; a new
client or process alone is not enough. Compare before/after unfiltered store stats once quiescent:
prompts, aggregate steps/tokens/tool counts and per-model usage. Primary-session step events drive
the soft step limit; aggregate steps include helpers and are a different cost dimension. Neither
counts HTTP retries exactly. Validate which title/summary/compaction calls the stats actually include,
record lag/coverage, and prefer steps-and-wall or wall-only rather than pursue exact request admission.
`steps` removes tools on the final model step; new user input resets the allowance. S's continuation
therefore needs per-round receipts and a total wall/observed-step budget, not simply two fresh counters.

Host discovery no longer collects stats values. `capture-runtime-state.py` only enables unfiltered
stats with an explicit private server/session and matching launcher receipt (empty baseline session
count, database identity and server PID, rechecked through `/api/info`). That input is an attestation,
not independent proof of a fresh database. Use it only after F1a/F1b qualification. Earlier host stats
values have been explicitly redacted; response shapes, query/binding diagnostics and transformation
hashes remain. Do not copy host telemetry into notebook examples or experimental measurements.

## Baseline identity

Use the unmodified installed binary and built-in Copilot provider, explicit `build` invocation and
pinned recipient. Restrict undesired tools through documented settings/permissions and record the
delta from daily operation; no custom broker is required for the pilot. Fresh workspace/session and
HOME/XDG data/state/cache must actually reach the server and tools. A client with fresh XDG paths
connected to the existing shared server is **not** fresh server state. Use a private service within
the sandbox and verify it cannot read sibling sessions/host APIs.

An outside-repository workspace avoids this research project's configuration, but does not prove
“global config only.” Inspect all ancestor/global/system/managed layers and discoverable agents,
skills/plugins/references. Pin CLI and actual running-server versions, model/variant, agent, tools,
permissions, prompt/instruction identities, compaction, transport and build/evaluator inventories.
Read-only credential binds prevent writes, not reads by same-view tools; record the actual exposure.
The daily P track preserves its real state/help and is ecological, separate from N comparisons.

## Observations and B4 follow-up

Historical discovery observed CLI/server2.0.15 and Asta0.130.0. `/api/config` returns source entries,
not a resolved object. The additional read-only [capture script](capture-runtime-state.py) queried
initially twelve installed routes, then thirteen including the agent list, for model/agent and
skill/plugin/MCP/reference registries, location/debug location, shells, config/server and stats. No
provider prompt or authoring-session export was issued.

Both [first attempt](data/pilot-runtime-observation.json) (`location[directory]`) and
[second attempt](data/pilot-runtime-observation-attempt2.json) (`location` JSON object) returned
registry wrappers whose location was `/home/paul`, not the requested temporary directory. Successful
HTTP/CLI responses therefore **do not qualify the requested location**. The
[third attempt](data/pilot-runtime-observation-attempt3.json) encoded OpenAPI's deep-object location
directly in the URL query; registry wrappers then echoed the requested temporary directory, including
registered `build`. The [diagnostic notes](data/discovery-notes.json) retain an earlier location-specific
404 as well. F1a still needs the actual private solver service/session, not this host-side empty location.

In this installed CLI the tested `--param` forms also failed to restrict the stats time window: the
responses cover unrelated host aggregate sessions. They are **not per-episode measurements**. The
[separate stats query](data/pilot-stats-query-observation.json) tests inline URL time parameters without
repeating the other registry discovery; that inline time-window request failed and is recorded as
unavailable, not a successful filtered measurement. Compare returned range/session count to the request;
do not infer successful filtering merely from 200 status. Freeze working query recipes against installed
OpenAPI and returned identities, not arbitrary guesswork or V1 headers.

## Required per-episode resolved-state record

Use installed OpenAPI/help against the actual episode service with its normal authentication:

| Route | Receipt contribution and limitation |
| --- | --- |
| `/api/info`, `/api/location`, `/api/debug/location` | Actual server/version/location; fail location mismatch |
| `/api/config` | Ordered source layers and provenance, not merged runtime state |
| `/api/agent/build` | Registered agent model/request/system/steps/permissions; optional fields and session overrides remain explicit |
| `/api/model/default` | Fallback model, not proof of explicit session selection |
| `/api/skill`, `/api/plugin`, `/api/mcp`, `/api/reference` | Available registries/status; availability is not activation or proof of isolation |
| `/api/config/shell` | Available shells; does not establish wrapper-shell compatibility |
| `/api/experimental/session/{sessionID}/instructions/entries` | API-managed session entries only, not necessarily every assembled instruction |
| `/api/experimental/session/stats` | Time-range aggregate prompts/steps/tokens/cost; not complete provider-call accounting or actual Copilot billing |

Capture the fresh session's selected agent/model, loaded instructions/skills/tool schema and permission
state, with hashes and coverage gaps. Redact request headers/body/credentials **before** archival;
do not treat request-body hashes or registered `system` alone as proof of the complete outgoing prompt.
The discovery script intentionally skips session entries without a supplied **new solver** session ID.
It can be adapted to a qualified episode service; no authoring session belongs in experience memory.

Installed `run --help` confirms this future invocation shape, only inside the qualified sandbox:

```sh
opencode run --standalone --model github-copilot/gpt-6.1-sol --agent build --format json --file /inputs/task.md 'Complete the attached task using only the supplied workspace and tools.'
```

If repeated `--file` flags are not smoke-confirmed, prepare one identical task/experience envelope
for all arms, empty experience section for N/S. Flags are not OS enforcement. Do not invent a
configuration field or guess V1 headers for location/network controls. Read the official V2 config,
API and relevant shell/permission documentation before writing deployment settings.

For fresh `$SID` only, installed schema declares export/context/log:

```sh
opencode api get "/api/experimental/session/$SID/export?sanitize=true"
opencode api get "/api/experimental/session/$SID/log?follow=false"
opencode api get "/api/session/$SID/context"
```

These commands must target the **same isolated server** as the episode; use its documented `--server`
connection if needed and verify identity/location first. Log is SSE; preserve framing/sequences.
Projected transcript is not the complete event log. Reconcile known tool, retry and compaction events
in smoke when they occur, not by manufacturing failures. Provider requests, steps and prompts are
distinct; stats may miss retries/title/helper calls. Request-exact comparisons require demonstrated
coverage. Otherwise choose wall-limited pilot mode, retaining observed counters and explicit unknowns.
No fabricated dollar/GPU/energy/seed/checkpoint identity. Drift gets a new configuration/protocol version
and affected-control checks, not silent pooling or unnecessary repetition of unrelated calibration.

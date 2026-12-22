# Native unattended loop

Install optional SDK support from the **local** engine checkout if desired:
`uv tool install '/absolute/path/to/universal-evolve[headless]'`.
The executable is separate: `python3 /absolute/path/to/universal-evolve/scripts/install-headless.py`
(Node.js 22+ and npm) builds upstream main at the SDK's immutable pin **plus the recorded local security/scoped-check
patch**, using the reviewed lockfile and an all-severity audit. It refuses existing destinations. Expose the printed binary as
`headless` on PATH or pass it with `--headless`; do not replace global tools silently.
Check `asta evolve doctor --json` and `HEADLESS_CHECK_AGENTS=opencode headless --check` without making model calls.
Use the patched build so that the latter does not probe unrelated real agents; the native runner scopes its check
automatically. Initial readiness does not require real Claude runs or TLA+ execution.
OpenCode needs the pinned main build, not released 0.8.0 despite its identical version. Preflight checks the
command's version identity, v2 flags, static title/archival and policies; fork feature markers are not required.

Configure `[proposer]` in the task (or `run` flags): kind `headless`, agent/model,
effort, mode, profile, billing, timeout and concurrency (default 2). Start the run
with all budgets fixed, including an authorized cost threshold and the cost bases
the agent reports, then run in the background with the harness shell tool:

```sh
asta evolve start TASK --run RUN --set budget.proposals=50 --set budget.evaluations=150 \
  --set budget.cost_usd=5 --set 'budget.cost_bases=["native-reported"]' --json
asta evolve run RUN --proposer headless --agent opencode --model PROVIDER/MODEL \
  --mode message --profile cooperative --billing subscription --json
```

`run` refuses a Headless proposer without `budget.cost_usd` (raise it with
`extend RUN --cost-usd N`); `--no-cost-limit` needs explicit operator consent.
A run started in-session needs `--proposer headless`; nothing is chosen for you.
Before the first call, `run` prints the agent, resolved model and limits on
stderr; confirm them. If `status` warns that cost is reported under an uncounted
basis, the threshold cannot stop on it: stop and fix `budget.cost_bases`.

Choose the model explicitly and review authorization before running the example. Optional Claude runs use `none`
with a supported Claude Code version; they are not required for initial readiness. OpenCode
message/cooperative is read-only but permits host-wide reads; message/contained
uses Headless Docker and read-only. Files/contained uses full tools in the packet
container. Files/cooperative requires the operator's explicit `--trust-local`.
Contained preflight requires a reachable Docker daemon. Never change to
cooperative automatically if that fails. A command proposer runs cooperatively
unless the operator wraps its command in their own container. An operator may use `HEADLESS_EXEC_WRAPPER`
for local containment (a command prefix), or `OPENCODE_CLI_BIN` for binary replacement. Obsolete
`HEADLESS_AGENT_BIN` fails; these APIs are distinct. Read-only is not tool-free, and inline policies can be
overridden by higher-precedence configuration. A local wrapper is not contained-profile acceptance evidence.

Contained agents receive staged authentication files, not your entire settings
directory or OpenCode database. A DB-backed host login (OpenCode v2) is not
portable to a container; pinned upstream does not seed `auth.json`, so arrange supported API-key variables first. A
Podman Docker-compatible service/client can provide the Docker interface, but check
both the client and the agent version inside its image. An image with old OpenCode
is not evidence for current OpenCode acceptance. Set `proposer.docker_image` to a full digest-pinned image to
probe its actual native version (never the host version); an unspecified default image is recorded as unverified.

Claude/Codex subscription prevents paid fallback; `auto`/`api` require explicit
consent. The runner renews leases, counts physical attempts before launching,
captures raw responses/usage and holds one run lock. Another `run` exits 8;
ask/tell/status from other processes still work. No transaction spans a proposer
or evaluator call. In message mode a packet larger than the agent's prompt limit
is skipped; ten in a row exit 12. For compact single-file tasks on OpenCode
message mode (120,000-byte argv cap), setting `candidate.max_bytes = 65536`
avoids the prompt-limit warning. Any other runner failure exits non-zero and
leaves the run resumable: diagnose, then `run` again.

Wait for the background completion notification; use `status` for an operator
check, `stop RUN --wait` to cancel, and `extend` to raise a limit before restarting.
Do not poll a background command for completion when the harness notifies you.
Report the funnel, cost bases and any containment/acceptance gaps honestly.

## Local models and tiered recipes ($0 cloud spend)

For local OpenAI-compatible servers exposed to OpenCode (such as Lemonade, Ollama or vLLM):

1. Extract only the `"providers"` map for the local backend into a JSON file (no `mcp`, `lsp`,
   `plugins` or `permissions`) and pass `--opencode-providers providers.json`.
2. Run serially (`--concurrency 1`) so a single local server does not queue or OOM.
3. For OpenCode message mode, `response_format = "auto"` defaults to CommonMark fenced code blocks
   (avoiding JSON string-escaping failures on smaller models). Enable `--validation-retries 1` when
   the task defines a public `evaluate.self_check` so parser, marker, syntax and smoke-check errors
   repair before consuming ranking launches; keep `search.repair.immediate = 0`.
4. Custom provider models without declared variants automatically omit `--reasoning-effort`
   (`effort = ""`); pass `--effort ""` explicitly if overriding a task default.

```sh
asta evolve run RUN --proposer headless --agent opencode \
  --model lemonade/user.allenai_DR-Tulu2-4B-GGUF-Q8_0 \
  --opencode-providers providers.json \
  --mode message --profile cooperative --billing subscription \
  --concurrency 1 --validation-retries 1 --headless /path/to/headless/dist/cli.js --json
```

When multiple local models are available (for example, a fast 4B tool/research model alongside a
stronger 27B–30B coding model on the same Lemonade server), pair them with `[[proposer.tiers]]` in
`evolve.toml` (or `--set proposer.tiers=...`): keep the 4B model for Asta skill orchestration,
literature research steps, summaries and quick `fix` passes, and route `diff`, `rewrite` and
`crossover` to the larger local coding model.

# Asta for OpenCode V2

This native plugin registers Asta's research skills **hidden by default**.
Enable individual skills or bundles for a research project. Hidden skills remain
explicitly callable by ID, including when another Asta skill needs them.

Requires OpenCode V2.0.15 or newer in V2 and Node.js 22+. The adapter is built
against `@opencode/plugin` 2.0.15. Python 3.11+ and `uv` are needed to install the
research CLI; registering or toggling skills does not install the CLI.

## Install from this checkout

From the asta-plugins repository:

```sh
make build-opencode
```

Add this to the research project's `opencode.jsonc`, merging it with existing
settings. Use the absolute path of your checkout:

```jsonc
{
  "$schema": "https://opencode.ai/config.json",
  "plugins": ["/absolute/path/to/asta-plugins/integrations/opencode"],
}
```

Alternatively add the plugin entry to `~/.config/opencode/opencode.jsonc` to
make the collection available in every project; selections remain project-local.
Reload OpenCode's configuration (`opencode reload`) after adding the plugin.
Rebuild after editing shared skills or adapter code, then reload OpenCode.

The Claude marketplace and `npx skills` distribution remain supported. For
OpenCode use this adapter as the Asta installation source. If you previously
installed Asta loose skills into `.agents/skills`, `.claude/skills`, or
`.opencode/skills`, remove their Asta entries after checking for local edits:
those independently discovered copies have different IDs and are not controlled
by this adapter's selection. Unrelated skills should be kept.

## Select skills inside OpenCode

```text
/asta-skills list
/asta-skills enable asta-tools-find-literature
/asta-skills enable asta-tools-semantic-scholar
/asta-skills disable asta-tools-find-literature
/asta-skills enable-bundle asta-flows
/asta-skills disable-bundle asta-flows
/asta-skills reset
```

- **Enabled**: the ID, name and description are advertised on future model steps.
- **Disabled/manual-only**: omitted from the model's list, but still registered.
- **Explicit invocation**: mention `@asta-tools-find-literature`, or ask the agent
  to load that exact ID. Dependencies can be loaded explicitly without enabling
  their bundle.
- **Reset**: hides all Asta skills. It does not delete skill files.

Selections live in the active OpenCode Location's
`.opencode/asta-skills.json`. Sessions using that same location share the
selection. Different directories/worktrees have independent selections; start
OpenCode from the research project root for a consistent project-wide scope.
In-app changes apply to future model steps, including ongoing conversations.

Management replies appear immediately in an **Asta skills** TUI dialog without
requesting a model turn or queuing conversation input. Close it with Escape.
Only `list` shows the full catalog. The package's `./tui` part loads automatically
alongside the server part. Other clients can subscribe to the `status` event from
the `./rpc` export, or use the terminal CLI below.

If an older build accepts `/asta-skills` but shows nothing, rebuild and reload
the adapter. Those builds queued synthetic status messages with `resume: false`;
an idle session did not deliver them until another agent turn. The adapter now
uses live events and a TUI dialog. Keep the root-level `tui.js` and `rpc.js`
wrappers: OpenCode 2.0.15 resolves local-directory parts through those files.

## Select skills from the terminal or configuration

The built CLI works directly from the checkout:

```sh
node /absolute/path/to/asta-plugins/integrations/opencode/dist/cli.js \
  --project /absolute/path/to/research-project enable asta-tools-find-literature
```

When installed as an npm package, the same executable is named `asta-skills`.
It accepts the same selection commands plus `doctor` and `--help`.
Terminal changes and manual file edits are read on the next user prompt or
management command. They do not require a server restart.

Example selection file:

```json
{
  "enabledBundles": ["asta-tools"],
  "enabledSkills": ["asta-flows-run-workflow"],
  "disabledSkills": ["asta-tools-workspace", "asta-tools-feedback"]
}
```

All three fields are optional arrays; missing fields default to empty.
`disabledSkills` takes precedence. Enabling an individual skill removes its
disabled exception. A bundle command clears that bundle's individual overrides:
`enable-bundle` enables all its members; `disable-bundle` hides all its members.
Unknown IDs, fields, or invalid JSON produce an error instead of silently
changing the selection. Commands write the file atomically.

The four bundles are `asta-tools`, `asta-flows`, `asta-assistant`, and `asta-dev`.
All are installed together so hidden dependencies remain resolvable. Enabling a
bundle does not advertise its dependencies automatically.

## CLI setup and permissions

```text
/asta-skills doctor
/asta-skills setup
```

`doctor` checks Python, `uv`, and the installed `asta` version. `setup` explicitly
loads the hidden CLI installer skill, then the agent installs the matching
release using its normal shell permissions. Unreleased tags have a documented
latest-release fallback. For this fork or a local development checkout, install
the CLI directly:

```sh
uv tool install --force /absolute/path/to/asta-plugins
asta auth login
```

Ensure `asta` is on the OpenCode server's PATH. After `uv tool update-shell`,
restart the service if needed so it inherits the updated environment.
Authentication and optional tools such as Quarto, Theorizer and AutoDiscovery
are handled by their respective skills.

### Bubblewrap with a host-installed CLI

The repository's `bw-opencode-podman` wrapper mounts uv's executable directories,
installed tool environments, and managed Python installations read-only. It
honors `XDG_BIN_HOME`, `XDG_DATA_HOME`, `UV_INSTALL_DIR`, `UV_TOOL_BIN_DIR`,
`UV_TOOL_DIR`, and `UV_PYTHON_INSTALL_DIR`. The executable directories are added
to the sandbox's PATH. Install or update the CLI in the external terminal.

The wrapper also mounts `${XDG_CONFIG_HOME:-$HOME/.config}/asta-cli` read/write.
Asta saves login tokens there and needs to persist token rotation. Complete
`asta auth login` on the host before launching the wrapper.

Binding only `~/.local/bin` is insufficient: uv's `asta` executable is normally
a symlink into `~/.local/share/uv/tools`, whose Python interpreter may also point
into `~/.local/share/uv/python`. A PATH entry cannot expose an unmounted directory.
After changing the wrapper, exit and relaunch OpenCode from the external terminal.
An existing sandbox keeps its original mounts.

Check the relaunched session with:

```text
!asta --help
!asta --version
!asta auth status
/asta-skills doctor
```

`/asta-skills` manages visibility; `list`, `enable`, and `disable` show a status
dialog without starting an agent turn. `0/27 advertised` is the initial default. To run
a research skill, send a prompt such as `@asta-tools-find-literature Find papers
about <topic>`, or enable it with `/asta-skills enable asta-tools-find-literature`
and then send the research request. `/asta-skills setup` starts the CLI installer
workflow; with this read-only host installation, manage installation externally.

The plugin and shell tools execute in OpenCode's server. If a shared server is
used, check its environment as well; compare `opencode --standalone` through the
wrapper to isolate a server that was started elsewhere.

Skill visibility does not grant tool access. The adapter respects your existing
OpenCode permissions; Claude's `allowed-tools` frontmatter and permission hooks
are not executed. The [example configuration](examples/opencode.jsonc) shows
native permission rules for a dedicated research agent. Merge only the rules
you need. `skill` permission `deny` also blocks explicit invocation, so use
visibility toggles for manual-only behavior rather than permission denial.

## Context lifetime

Only advertised descriptors enter the model's skill list. Full instructions
enter the conversation when a skill is loaded, and supporting file contents are
read separately as needed. Disabling a previously loaded skill cannot erase its
instructions or earlier outputs from the conversation. Start a fresh session
for a clean context, or delegate a detailed research workflow to a subagent and
return a concise report when isolation is useful.

OpenCode V2.0.15 sends mid-session catalog changes as incremental context updates.
When a skill is disabled, its removal is announced, but an earlier enable update
can still exist in the transcript. Hiding prevents continued advertising; it is
not a transcript-erasure operation, even for previously advertised descriptions.

OpenCode research-challenge submissions use explicit `opencode session export`
files in the project's `.opencode-chat/` directory. They do not copy the server
database. The `improve-skills` private benchmark examples still describe Claude
baselines; consult that external benchmark's supported agent adapters before
claiming those commands validate OpenCode.

## Develop, test and package

```sh
make test-opencode
cd integrations/opencode
npm pack
```

Tests cover default visibility, explicit registration and dependencies, live
selection changes, project isolation, concurrent in-app updates, persisted
selection, invalid inputs, TUI feedback filtering, local TUI entrypoint discovery,
and installation of the actual npm tarball. A pinned
OpenCode V2.0.15 development dependency runs a native smoke test against an
isolated server: it verifies immediate list/doctor/toggle status events in idle
sessions without model execution, real skill registration, explicit loading and final
model-request catalog updates, stopping before API dispatch. The
distribution contains all supporting resources and the license. Generated files
in `dist/` are ignored; edit shared skills under `plugins/*/skills/`, then rebuild.
`make set-version` synchronizes the adapter package and lockfile with Asta.

For distribution, install the resulting tarball in an npm project and reference
its installed plugin directory from OpenCode. The package name `opencode-asta`
is prepared for publishing but is not assumed to exist on npm. Publishing is a
separate release action.

References:

- [V2 skills](https://opencode.ai/v2/docs/skills)
- [V2 plugins](https://opencode.ai/v2/docs/build/plugins)
- [server API](https://opencode.ai/v2/docs/build/plugins/server)

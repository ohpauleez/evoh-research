# Installing EvoH for daily use

This guide installs the EvoH plugin into one of your own repositories and shows the day-to-day
commands. For research runs and studies, see `README.md` and `HANDOFF.md`.

## What it does

EvoH adds an OpenCode plugin and a small Python helper (the *sidecar*, started by the plugin). Each
session runs under a **profile**:

| Profile | What changes for the model | What EvoH keeps |
|---|---|---|
| `stock` | Nothing | Nothing |
| `evoh-observe` (default) | Nothing: requests are byte-identical to stock | A redacted capture of each finished session |
| `evoh-memory` | A short block of lessons learned in this repository, plus the tools `evoh_recall` (search those lessons) and `evoh_note` | Captures |
| `evoh-views` | A state view (build/test status, subgoals) plus the tools `evoh_track`, `evoh_commit`, `evoh_recall`, `evoh_note` | Captures |
| `evoh-rlm` | The `evoh_rlm_query` tool (asks a model over long logs and files; capped per session) | Captures |
| `evoh-full` | Memory, views and `evoh_rlm_query` | Captures |

Captures are redacted before they are stored (secrets, credentials and sensitive files are removed;
if redaction fails, nothing is stored). Everything stays on your machine under
`~/.local/share/evoh/`, readable only by you.

**Spend.** `evoh-observe` makes no model calls of its own. After a session is captured, EvoH
may distill reusable lessons from it with one model call (Sol 6.1). This is capped at **$1 per day**
per repository (`distill_cap_usd_per_day`). `evoh_rlm_query` is capped at **$0.50 per session**.
Set the distillation cap to `0` to turn distillation off.

## Prerequisites

- OpenCode **v2.4.4** (`opencode --version`)
- Bun 1.3 or later
- Python 3.12 or later and `uv`
- A signed-in model provider in OpenCode (only needed for distillation and `evoh_rlm_query`)

## One-time setup

`<repo>` below is your checkout of this repository.

```bash
cd <repo>/prototypes/evoh-b
(cd plugin && bun install)
uv venv .venv
uv pip install --python .venv/bin/python -e .
.venv/bin/evoh --help
```

Optionally, put the CLI on your `PATH`:

```bash
ln -s <repo>/prototypes/evoh-b/.venv/bin/evoh ~/.local/bin/evoh
```

## Install into a repository

```bash
evoh daily install --repo ~/code/my-project
```

This does three things:

1. Adds the plugin to `~/code/my-project/.opencode/opencode.json` (the original file is backed up).
2. Writes `~/code/my-project/.evoh/config.toml` with the defaults below.
3. Adds `.evoh/` to `.git/info/exclude`, so it never shows up in `git status`. The shared
   `.gitignore` is not touched.

OpenCode picks up the change by itself; use `/reload` in the TUI if it does not.

If the repository uses `.opencode/opencode.jsonc`, `install` stops rather than lose your comments.
Add this entry to its `plugins` list by hand instead:

```jsonc
{
  "package": "<repo>/prototypes/evoh-b/plugin",
  "options": {
    "mode": "observe",
    "suppressTitles": false,
    "features": true,
    "evohCommand": "<repo>/prototypes/evoh-b/.venv/bin/evoh"
  }
}
```

## Getting started on a Java project

This walkthrough uses a Maven project at `~/code/my-java-app`. Gradle (`gradle`, `./gradlew`) and
plain `javac` work the same way.

**Sessions start with your first message.** On OpenCode's start screen there is no session yet.
There, `/evoh-status` shows what a new session will start with, and the other `/evoh-…` commands
ask you to send a message first.

### 1. Install and choose a profile

```bash
cd ~/code/my-java-app
evoh daily install
evoh daily profile evoh-views   # state view and tools for new sessions in this repository
```

To check that capture works before anything changes what the model sees, keep the default
(`evoh-observe`) for a few sessions first. Profile changes made with `evoh daily profile` apply to
new sessions straight away, even while OpenCode is running.

### 2. Start OpenCode and give it a task

```bash
cd ~/code/my-java-app
opencode
```

Send a normal first message, for example:

> `OrderServiceTest#rejectsNegativeQuantity` fails. Find the cause, fix it, and run
> `mvn -q test -Dtest=OrderServiceTest` before you finish.

The session now exists. Run `/evoh-status`; it should show `evoh: evoh-views, capture on`.

### 3. What the model gets (`evoh-views`)

- One line in its instructions that tracks the build, for example
  `Workspace summary: compile=passed; tests=failed; changed files=2; open items=1.`
- Four tools:
  - `evoh_track` shows the latest compile and test results (with failing tests), changed files and
    subgoals;
  - `evoh_commit` records a subgoal and its status (`verified` needs a fresh passing result);
  - `evoh_recall` searches lessons learned in earlier sessions of this repository (step 5); until
    some exist it answers "No matching experience.";
  - `evoh_note` records a note, kept with the session's capture.

The results come from the build and test commands the agent runs (`mvn`, `./mvnw`, `gradle`,
`./gradlew`, `javac`). After any edit to a source or build file, earlier results show as `stale`
until the agent runs them again. In `evoh-observe` nothing changes for the model.

### 4. Finish the session

- The session is captured after 30 idle minutes, or right away with `/evoh-capture now`.
- `/evoh-card` shows the session card for your notes.
- `evoh daily status` shows captured sessions, their DEV/HOLDOUT/VAULT split, stored lessons and
  today's spend.

When a captured session falls in DEV, EvoH distills up to 3 reusable lessons from it (within the
$1 daily cap).

### 5. Use what was learned

After a few DEV sessions have produced lessons (`memory_active_lessons` in `evoh daily status`),
switch to `evoh-memory` or `evoh-full`. New sessions then start with a short block headed
"Prior experience in this repository", and the model can search the rest with `evoh_recall`.

### Tips for Java builds

- **Keep the build's exit status visible.** Quiet builds (`mvn -q`) print nothing on success, so
  EvoH uses the exit status. Piping into `tail` or `grep` hides it and the result shows as
  `inconclusive`. Run test commands without a pipe, or start them with `set -o pipefail;`.
- **Put your build commands in the repository's `AGENTS.md`** (for example the module flag
  `-pl core`, or the one test class to run first). EvoH only sees the commands the agent runs.
- **`/evoh-profile` changes only the current session**, from its next model call. To change the
  default for new sessions, use `evoh daily profile <name>`.

## Configuration

`.evoh/config.toml` in the repository:

```toml
[daily]
profile = "evoh-observe"        # default profile for new sessions
capture = true                  # capture finished sessions of this repository
idle_minutes = 30               # a session counts as finished after this much idle time
distill_cap_usd_per_day = 1.0   # 0 turns distillation off
rlm_session_cap_usd = 0.5

[views]
arm = "hybrid"                  # how evoh-views shows state: no_views | plain_summary | always_on | selective_tools | hybrid
```

## Everyday use

In the OpenCode TUI (these never send anything to the model). All of them except `/evoh-status`
need a session, so send a first message before using them:

| Command | Effect |
|---|---|
| `/evoh-status` | Profile and capture state of the current session (on the start screen: the defaults for new sessions) |
| `/evoh-capture off` | Do not capture this session |
| `/evoh-capture on` | Capture this session again |
| `/evoh-capture now` | Capture this session now instead of waiting for it to go idle |
| `/evoh-profile evoh-views` | Switch this session's profile (`/evoh-profile` alone opens a picker) |
| `/evoh-card` | Show the session card to paste into your notes |

The same from a shell, run inside the repository:

```bash
evoh daily status                  # configuration, captures, splits, spend
evoh daily status --session <id>   # one session
evoh daily card <session-id>       # session card for your notes
evoh daily profile evoh-memory     # default profile for new sessions
evoh daily capture off             # stop capturing this repository (on to resume)
evoh daily distill                 # distill pending captures now (uses the daily cap)
```

## Experimental: an evolved harness in daily use

Research streams (`evoh stream`, see `README.md`) build an archive of evolved *generic harness
trees*. Nothing from that archive is loaded or promoted automatically. To try the current research
champion in one repository, opt in explicitly:

```bash
evoh daily start --repo . --harness research-champion --archive-root <stream> --out plan.json
```

(`--archive-root` takes a stream directory, whose current state version is read, or an archive directory.)

This validates the tree, writes it to `.evoh/daily_harness/` with a plan marked **EXPERIMENTAL**, and
changes nothing else. To let new OpenCode sessions in the repository use it, add
`--apply --confirm-experimental`: the always-on text is appended to `AGENTS.md` between EvoH markers and
the other components go to `.opencode/skills/`, `.opencode/agents/` and `.evoh/`. An apply never
overwrites a file you already have (it refuses instead). `evoh daily stop` removes the block and every
delivered file you have not edited since. `--harness daily-champion` works only after an operator has
promoted a daily champion with a structured gate evaluation
(`evoh archive promote-daily --root <stream> --tree-id … --gate-evaluation gate.json --operator-approved`).
The gate evaluation must name the `tree_id` it was run for (and may carry the `config_digest`; pass
`--config-digest` to have it checked). On a stream, the promotion is published as a new state version.

A derived tree becomes an active parent only if its genericity screen is verified: the fact splitter ran, no
fix identifier remains, and no span the splitter flagged as a task fact was kept. Other trees wait in
`research`; `evoh archive list --root <stream>` shows them with the reasons, and
`evoh archive restore --root <stream> --tree-id … --genericity-review <review-id>` restores one after an
operator review.

An evolved tree may carry LM programs (`programs/<name>/`) and declarative policies
(`policies/c9_coordination.json`, `c10_work.json`, `c12_budget.json`). They are delivered under
`.evoh/` in the workspace and removed again before the diff. Programs run only inside Bubblewrap
(`bwrap` must be installed) and the executor calls them with the `evoh_program` tool; profiles with a
`+programs` suffix (for example `evoh-views+programs`) offer that tool.

## Removing data or the plugin

```bash
evoh daily reset                         # delete this repository's captures, memory, splits and ledgers
evoh daily reset --export ~/evoh-backup.tar.gz   # same, after writing a private backup
evoh daily uninstall                     # remove the plugin entry and .evoh/ (data is kept; reset deletes it)
```

`uninstall` restores the original `.opencode/opencode.json` exactly. Removing the plugin entry by
hand also brings back stock OpenCode.

## Good to know

- **Splits.** Each captured session is assigned to DEV, HOLDOUT or VAULT by a keyed hash, using the
  secret in `~/.config/evoh/assignment.secret` (created on first use; keep it private and do not
  regenerate it). Only DEV sessions are ever distilled into memory; the others are kept for later
  evaluation.
- **Failure behaviour.** If the sidecar is slow or crashes, the plugin treats sessions as `stock`
  for 60 seconds and retries. A broken EvoH never blocks your session.
- **Where things live.** Captures, memory and ledgers: `~/.local/share/evoh/repos/<repo-key>/`.
  Repository settings: `.evoh/config.toml`.

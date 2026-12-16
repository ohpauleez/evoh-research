# Installing EvoH for daily use

This guide installs the EvoH plugin into one of your own repositories and shows the day-to-day
commands. For research runs and studies, see `README.md` and `HANDOFF.md`. The rules the daily lane
keeps are listed in [`DAILY_CONTRACT.md`](DAILY_CONTRACT.md).

## What it does

EvoH adds an OpenCode plugin and a small Python helper (the *sidecar*, started by the plugin). Each
session runs under a **profile**:

| Profile | What changes for the model | What EvoH keeps |
|---|---|---|
| `stock` | Nothing | Nothing |
| `evoh-observe` (default) | Nothing: requests are byte-identical to stock | A redacted capture of each finished session |
| `evoh-memory` | A short block of lessons learned in this repository, plus the tools `evoh_recall` (search lessons) and `evoh_note` | Captures |
| `evoh-views` | A state view (build/test status, subgoals) plus the tools `evoh_track`, `evoh_commit`, `evoh_recall`, `evoh_note` | Captures |
| `evoh-rlm` | The `evoh_rlm_query` tool (asks a model over long logs and files; capped per session) | Captures |
| `evoh-full` | Memory, views and `evoh_rlm_query` | Captures |

A `+programs` suffix (for example `evoh-views+programs`) also offers the `evoh_program` tool (see "Interactive
capabilities").

**Data.** Captures, session state, tool-event logs and telemetry are redacted before they are stored:
- **Field by field.** A command that mentions a sensitive file (for example `mvn -s .mvn/settings.xml test`) keeps its
  runner and flags, with the path replaced by `<sensitive-path>`. Output and free text are dropped from such records.
  Commands that can carry file contents (redirects, heredocs, `sed`, `tee`, `echo`, `python -c`) are dropped whole.
- **Fail closed.** If a field cannot be redacted, it is dropped and the record is marked `redaction_drop`. Raw text is
  never stored instead.

EvoH data lives under `~/.local/share/evoh/` with owner-only permissions. Redaction reduces risk; it cannot recognize
every possible secret. OpenCode separately keeps its own conversations, including the sessions EvoH uses for its own
model calls; EvoH's export and reset do not remove that data.

**Spend.** `evoh-observe` makes no model calls of its own. After a session is captured, EvoH may distill
reusable lessons from it with one model call (the configured `reflector` role). The caps:

| Cap | Default | Setting |
|---|---|---|
| Distillation per repository per day | $1 | `distill_cap_usd_per_day` (`0` turns distillation off) |
| `evoh_rlm_query` per session | $0.50 | `rlm_session_cap_usd` |
| RLM and program work per day | $2 | `rlm_cap_usd_per_day` |

- **Unknown cost.** Unknown, timed-out and failed calls are charged an allowance ($0.25 for an RLM call), never zero.
- **Raising caps.** The repository's `.evoh/config.toml` can only *lower* these caps. To raise one, use
  `evoh daily caps set` (see Configuration).
- **No hard guarantee.** The controls are not atomic reservations across independent processes, and cannot strictly
  guarantee dollar charges.

## Prerequisites

- OpenCode **v2.4.4** (`opencode --version`)
- Bun 1.3 or later
- Python 3.12 or later and `uv`
- A signed-in model provider in OpenCode (only needed for distillation, `evoh_rlm_query` and dispatched runs)
- Bubblewrap (`bwrap`) for programs, task checks and dispatched runs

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

This does four things:
1. **Adds the plugin** to `~/code/my-project/.opencode/opencode.json`. If that file is tracked by git, install warns
   you first: the entry contains absolute local paths that should not be committed.
2. **Adds deny rules for the model** to the top-level `permissions` list, to every agent in the same file, and as
   policies (see "Security boundary"). They stop the model from editing EvoH's and OpenCode's configuration and from
   running EvoH commands that grant authority.
3. **Writes the repository config** `~/code/my-project/.evoh/config.toml` with the defaults below, plus a small
   install marker `.evoh/daily_install.json`.
4. **Excludes `.evoh/`** in the checkout's git exclude file (also in worktrees). The shared `.gitignore` is not
   touched.

Install records what it added, so uninstall can remove exactly that. OpenCode picks up the change by itself; use
`/reload` in the TUI if it does not.

If the repository uses `.opencode/opencode.jsonc`, `install` stops rather than lose your comments. To add the entry
by hand:
1. Run `evoh daily install --print-config`, which prints the plugin entry, the permission rules and the policies
   and changes nothing.
2. Add the plugin entry to `plugins`.
3. Add the permission rules **last** in the top-level `permissions` array and in every agent's array (the last
   matching rule wins).
4. Add the policies to `policies`.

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

- **One line in its instructions** that tracks the build, for example
  `Workspace summary: compile=passed; tests=failed; changed files=2; open items=1.`
- **Four tools:**
  - `evoh_track` shows the latest compile and test results (with failing tests), changed files and
    subgoals.
  - `evoh_commit` records a subgoal and its status.
    - If the subgoal declares the evidence it requires (kinds and a minimum scope), it becomes `verified` only when
      matching evidence exists.
    - Without a declaration, linking a check makes it `evidence-linked`, which is not proof of the engineering
      claim.
    - A later failure of relevant evidence reopens it.
  - `evoh_recall` searches the lessons of this repository, your personal memory and, when configured, the
    stream bank (step 5). Until some exist it answers "No matching experience.".
  - `evoh_note` records a note, kept with the session's capture. Notes can ground lessons.

The results come from the build and test commands the agent runs (`mvn`, `./mvnw`, `gradle`,
`./gradlew`, `javac`). After any edit to a source or build file, earlier results show as `stale`
until the agent runs them again. In `evoh-observe` nothing changes for the model.

### 4. Finish the session

- The session is captured after 30 idle minutes, or right away with `/evoh-capture now`.
- `/evoh-card` shows the session card for your notes.
- `evoh daily status` shows captured sessions, their DEV/HOLDOUT/VAULT split, active and pending lessons
  (`memory_active_lessons`, `memory_pending_lessons`) and today's spend.

When a captured session falls in DEV, EvoH distills up to 6 reusable lessons from that revision of the session (within
the $1 daily cap).
- **Grounding.** A lesson becomes `active` only when it is grounded:
  - a passing check that no later, equally broad failure superseded;
  - a recovery: a failure followed by the passing check;
  - a note.

  Other lessons wait as `pending`.
- **Resumed sessions.** A resumed session is captured again as a new revision. The new revision can revise or retire
  the session's own lessons; lessons it does not mention are kept.

### 5. Use what was learned

After a few DEV sessions have produced active lessons, switch to `evoh-memory` or `evoh-full`. New sessions then start
with a short block headed "Prior experience in this repository", and the model can search the rest with
`evoh_recall`. Pending lessons are listed in `/evoh-recommend` for you to select or reject.

### Other languages

EvoH picks a **language profile** per repository (`policies/profiles/`): `java-maven` when it finds a `pom.xml`,
otherwise `generic`.

The generic profile tracks build and test runs in `evoh-views`, as observations, never as trusted checks:
- pytest, `python -m pytest`, `python -m unittest`, `uv run` and `poetry run`, and tox;
- npm, yarn and pnpm, `npx jest`, `npx vitest`, and `node --test`;
- cargo, go and make.

Generic executor scopes distinguish Python, Node, Go and Rust where the runner can be detected; recorded streams keep
their recorded scopes. To force or adjust a profile, put a `[profile]` section in `<repo>/.evoh/evoh.toml` (see
`README.md`, Configuration).

### What counts as a test pass

EvoH is conservative about what it reports as a full test pass:
- **Fresh test reports first.** When fresh Surefire, Failsafe or Gradle XML reports for the run exist, the test count
  comes from them, and zero executed tests is `inconclusive`. A quiet run (`mvn -q test`) with a clean exit and no
  fresh reports counts as a pass only when every argument was understood and none narrows the run.
- **Narrowed runs.** Targeted runs (`-Dtest=…`, a test path, `-k`, `-t`, a Go package other than `./...`), skip flags
  (`-Dmaven.test.skip.exec`, `-Dgroups`) and deselected tests narrow the scope. A narrowed pass never closes a failed
  full run.
- **Hidden evidence.** Piping into `tail` or `grep` hides the exit status and shows as `inconclusive`. Run test
  commands without a pipe, or start them with `set -o pipefail;`.
- **Environment overrides.** Prefixes and `export`s outside a small allowlist (`CI`, `LANG`, `LC_*`, `TZ`, `NO_COLOR`,
  `TERM`, `FORCE_COLOR`, `JAVA_HOME`), for example `MAVEN_ARGS=…` or `PYTEST_ADDOPTS=…`, make the scope unknown and
  untrusted. So do a changed `.mvn/maven.config` or `.mvn/jvm.config`, and runners pointed outside the workspace
  (`npm --prefix /elsewhere`, `make -C /elsewhere`).
- **Comments and timeouts.** A `#` starts a comment only at the start of a word, so `-Dtest=Foo#bar` is read
  correctly. A run counts as timed out only from the tool's timeout signal or a runner's explicit timeout message,
  not from the word "timeout" in its output.

**Tips for Java builds:**
- **Put your build commands in the repository's `AGENTS.md`** (for example the module flag `-pl core`, or the one test
  class to run first). EvoH only sees the commands the agent runs.
- **`/evoh-profile` changes only the current session**, from its next model call. To change the default for new
  sessions, use `evoh daily profile <name>`.

## Configuration

`.evoh/config.toml` in the repository:

```toml
[daily]
profile = "evoh-observe"        # default profile for new sessions
capture = true                  # capture finished sessions of this repository
idle_minutes = 30               # a session counts as finished after this much idle time
distill_cap_usd_per_day = 1.0   # 0 turns distillation off; can only lower the user-level cap
rlm_session_cap_usd = 0.5       # can only lower the user-level cap
rlm_cap_usd_per_day = 2.0       # can only lower the user-level cap
other_branch = "caveat"         # or "suppress": lessons learned on another branch

[views]
arm = "hybrid"                  # how evoh-views shows state: no_views | plain_summary | always_on | selective_tools | hybrid

[models]                        # optional: override the models the daily lane uses
distill = "github-copilot/gpt-6.1-sol#high"
rlm_root = "github-copilot/gpt-6.1-sol#high"
rlm_sub = "github-copilot/gpt-6-luna#medium"
program_sub = "github-copilot/gpt-6-luna#medium"
```

**Caps outside the repository.** The agent can write files in the repository, so a cap there can only lower the
limit. The effective cap is the lower of the repository value and your user-level value in
`~/.config/evoh/daily-caps.toml` (`$XDG_CONFIG_HOME/evoh/daily-caps.toml`). Without a user-level value, the defaults
above apply.

```bash
evoh daily caps show                                       # repository, user-level and effective caps
evoh daily caps set distill_cap_usd_per_day 3              # this checkout (needs a terminal and a typed "set")
evoh daily caps set rlm_cap_usd_per_day 4 --all-repositories   # the [defaults] value
```

The file has a `[defaults]` table and optional `[repos."<checkout path>"]` tables. It is ignored if it lies inside a
repository.

**Branch policy.** A lesson learned at a commit that is an ancestor of the current HEAD applies; so does a lesson from a
feature branch that was squash-merged. A lesson from another branch, or from a commit this checkout lacks, is shown
with a short "learned on another branch" note (`caveat`, the default) or hidden (`suppress`). Lessons from unrelated
history never apply.

**Models.** Without `[models]`, the daily lane uses the role map of the layered configuration (`reflector`,
`rlm_root`, `rlm_sub`, `program_sub`; see `README.md`). Model calls go through a private OpenCode gateway that copies
the signed-in provider credentials listed in `[runtime] seed_providers` (default `["github-copilot"]`) and removes them
when it stops. The `evoh_rlm_query` tool and LM programs run the vendored harness-cg REPL worker
(`core/vendor/harness_cg/`), so they need nothing outside this package.

## Everyday use

In the OpenCode TUI (these never send anything to the model). All of them except `/evoh-status`
need a session, so send a first message before using them:

| Command | Effect |
|---|---|
| `/evoh-status` | Profile, capture state, capability matrix, scheduler state and protocol health of the current session (on the start screen: the defaults for new sessions) |
| `/evoh-capture off` | Do not capture this session |
| `/evoh-capture on` | Capture this session again |
| `/evoh-capture now` | Capture this session now and queue its distillation |
| `/evoh-profile evoh-views` | Switch this session's profile (`/evoh-profile` alone opens a picker) |
| `/evoh-card` | Show the session card to paste into your notes |
| `/evoh-dispatch`, `/evoh-runs`, `/evoh-recommend` | Operator workflows (see below) |

The same from a shell, run inside the repository:

```bash
evoh daily status                  # configuration, captures, splits, lessons, spend, memory identity
evoh daily status --session <id>   # one session
evoh daily card <session-id>       # session card for your notes
evoh daily profile evoh-memory     # default profile for new sessions
evoh daily capture off             # stop capturing this repository (on to resume)
evoh daily distill                 # distill pending DEV captures now, without waiting for idle (uses the daily cap)
```

## Improving the harness on your own repository

Daily sessions capture what happens; **streams** evolve the harness. To run one on your own work, turn a few past
issues into tasks and run a stream over them (details and flags in `README.md`, "Working on your own repository"):

```bash
evoh task new --repo . --ref <commit-before-the-fix> --brief issue.md \
    --check "<the tests the agent may run>" --accept "<the hidden test command>" --hidden <dir-with-hidden-tests> \
    --out ~/evoh/tasks --manifest ~/evoh/tasks/manifest.json
evoh task validate ~/evoh/tasks/<task-id> --manifest ~/evoh/tasks/manifest.json
evoh stream --tasks-dir ~/evoh/tasks --manifest ~/evoh/tasks/manifest.json --out-dir ~/evoh/runs/mock --mock  # $0
evoh stream --tasks-dir ~/evoh/tasks --manifest ~/evoh/tasks/manifest.json --name mine --detach --cap-usd 30
evoh runs status ~/.local/share/evoh/runs/mine
```

A task's acceptance command grades the result against files the agent never sees (`--hidden`); the public checks are
what the agent may run. Streams are paid (about $3–6 per task with the default models) and are guarded by `--cap-usd`.

## Experimental: an evolved harness in daily use

Research streams (`evoh stream`, see `README.md`) build an archive of evolved *generic harness trees*. Nothing from
that archive is loaded or promoted automatically. To try the current research champion in one repository, opt in
explicitly:

```bash
evoh daily start --repo . --harness research-champion --archive-root <stream> --out plan.json
```

(`--archive-root` takes a stream directory, whose current state version is read, or an archive directory.)

This validates the tree, writes it to `.evoh/daily_harness/` with a plan marked **EXPERIMENTAL**, prints its
capability matrix, and changes nothing else. To let new OpenCode sessions in the repository use it, run it again with
`--apply --confirm-experimental`:
- the always-on text is appended to `AGENTS.md` between EvoH markers;
- the other components go to `.opencode/skills/`, `.opencode/agents/`, `scripts/` and `.evoh/`, and the delivered
  files are git-excluded;
- an apply never overwrites a file you already have (it refuses instead).

`evoh daily stop` removes the block and every delivered file you have not edited since:
- **Edited `AGENTS.md`.** If you edited the block, stop keeps all of its text and removes only EvoH's marker lines. If
  the markers are gone, or a checkout replaced `AGENTS.md`, stop releases EvoH's ownership of the file and leaves it
  as it is. `evoh daily stop --release-agents-md` does this explicitly.
- **Committed files.** Stop warns when applied files are staged or committed.

For the connected daily workflow, use computed recommendation gates and operator selection (`/evoh-recommend` or
`evoh recommend`); the source stream stays unchanged. `--harness daily-champion` still resolves the legacy archive
marker. The research command `evoh archive promote-daily` modifies that archive. It accepts only a finished gate record
computed by `evoh gate evaluate` with the level `non_inferior`, measured against the archive's current daily champion
(or the empty starting harness when there is none). Daily recommendations never call it.

A derived tree becomes an active parent only if its genericity screen is verified: the fact splitter ran, no
fix identifier remains, and no span the splitter flagged as a task fact was kept. Other trees wait in
`research`; `evoh archive list --root <stream>` shows them with the reasons, and
`evoh archive restore --root <stream> --tree-id … --genericity-review <review-id>` restores one after an
operator review.

An evolved tree may carry LM programs (`programs/<name>/`) and declarative policies
(`policies/c9_coordination.json`, `c10_work.json`, `c12_budget.json`). They are delivered under
`.evoh/` in the workspace and excluded from the diff. Programs run only inside Bubblewrap, and the executor calls them
with the `evoh_program` tool, offered by `+programs` profiles.

## Interactive capabilities

`daily start` prints a capability matrix, and `/evoh-status` reports the running session's matrix.
An applied tree is not identical to a controlled stream run:

| Component | Daily behaviour |
|---|---|
| `AGENTS.md`, skills, subagents, scripts | Native OpenCode delivery; applied only by operator action |
| C9 | Partial: recall depth, the first-turn anchor and state placement; research policy learning is not run interactively |
| C10 | **Advisory** required-check status, shown only for an applied harness; no forced continuation |
| C11 | Opt-in with `+programs`, for example `evoh daily profile evoh-views+programs`. An answer reports which claims were verified, including `complete` |
| C12 | Caps the blocks EvoH renders; inactive profiles render no such blocks |
| Stream experience | Read-only retrieval and import; daily sessions never update the source stream |

Apply and stop make the sidecar reload delivered policies and programs; each session picks them up at its next call,
along with its tool list. Captures carry the applied tree identity (`tree:<16 hex>`, the stream format). Check the
matrix rather than treating an inactive component as exercised evidence.

## Dispatch: autonomous runs from OpenCode

The model may use `evoh_dispatch_draft` in a model-visible daily profile. **Drafting starts no run.**

**What a draft holds.** A brief, public checks, acceptance, environment and budget, plus a frozen snapshot of the
working tree:
- **Contents.** The snapshot is built from git: tracked and untracked files, including uncommitted changes, binaries,
  executable bits and symlinks inside the repository. The base commit is recorded.
- **Refusals.** Untracked files on the sensitive-path list (for example `.env`) refuse the draft.
- **Warnings.** Tracked files on that list (for example a tracked `gradle.properties`) and files whose content looks
  secret are kept and listed as warnings. You must acknowledge them before confirming; files are never dropped
  silently.
- **Hidden material.** Hidden acceptance files and hidden-test templates are left out and listed.
- **Limits:**
  - a snapshot: 20,000 files, 100 MiB and 40 s;
  - drafts: 100 active per repository, 10 new per hour, 2 GiB of snapshots in total.

**Review and confirm.** `/evoh-dispatch` reviews drafts, showing checks, environment and budget before the brief.
Inspect and, if needed, edit the commands, acknowledge any warnings, validate, then confirm. Only an explicit operator
confirmation queues provider work:
- **Binding.** The approval is bound to the displayed revision digest, and a changed draft must be reviewed again.
- **Re-check before the run.** The scheduler re-checks the draft and its bundle digest before running and refuses on
  any mismatch, at no charge.

The CLI fallback:

```bash
evoh dispatch list | show <id> | edit <id> --changes JSON | acknowledge <id> | validate <id> | confirm <id> [--mock]
evoh dispatch runs | requeue <id> | discard <id> | archive <id> | prune [--older-than-days 30]
```

`acknowledge`, `validate`, `confirm`, `requeue` and `prune` need an interactive terminal. `--yes --review-digest D`
only skips typing the answer.

**Results.** `/evoh-runs` shows queued work, spend and results. For each patch it shows:
- the size and SHA-256, checked against the digest recorded when the run finished;
- whether the shown text was truncated or redacted;
- the base commit;
- a `git apply --check` result against the base commit and against your working tree;
- any changes excluded from the deliverable (anything under `.evoh/` or `.opencode/`).

Patches are never applied automatically.

## Scheduler

Start the per-user queue explicitly:

```bash
evoh scheduler start     # a supervisor that restarts the daemon if it dies
evoh scheduler status    # supervisor, daemon, jobs and why each one is waiting
evoh scheduler cancel <job-id>
evoh scheduler stop
```

**Budgets** come from your user-level config, `~/.config/evoh/evoh.toml`:

```toml
[scheduler]
enabled = true
foreground_idle_s = 600         # an interactive session idle for less than this still counts as foreground
[scheduler.daily_budgets]
distill = 1.0
dispatch = 10.0
recommend = 2.0
stream = 10.0
```

A repository's `.evoh/evoh.toml` or `.evoh/config.toml` `[scheduler]` table can only lower these budgets, for that
repository's jobs, or disable them. Background streams are read only from user-level config.

How the queue runs:
- **Order.** The oldest job that is allowed to run goes next, keeping order within one kind and repository; a blocked
  job does not hold up the others.
- **Over-budget jobs.** A job whose cap exceeds its kind's daily budget fails at once, at no charge.
- **Retries and interruptions.** A failed job may be retried as a new attempt. An interrupted job is charged and never
  replayed.
- **Foreground work.** New heavy jobs wait while an interactive session is active or was active within
  `foreground_idle_s`. Distillation waits for quiet sessions. Running jobs get a lower CPU and IO priority.
- **Restarts.** The supervisor restarts a dead daemon with backoff. More than 10 crashes in an hour stop it, and status
  reports `crash_loop`.

**Stream jobs.**
- **Run directories.** A scheduled stream runs all blocks unless `max_blocks` is set, and the scheduled `out_dir` is a
  base for distinct run directories.
- **Continuation.** A schedule is one-shot unless `inherit_previous = true`. That option pins the previous job's
  published state for the next stream and records lineage and repeated task IDs.
- **Missing state.** If predecessor state is missing or corrupt, the schedule pauses instead of starting from empty
  state; `evoh scheduler unblock <schedule> --fresh` restarts it from scratch. A fixed `from_state` may seed the first
  job.
- **Stream learning.** Background scheduling does not change automatic block-end learning inside a stream.

## Recommendations

`/evoh-recommend` (or `evoh recommend list|refresh|select|reject|retract|rollback|personal`) reviews four kinds of
recommendation. Nothing is applied without your selection, except grounded daily memory.

| Kind | Evidence | On selection |
|---|---|---|
| Harness trees from stream archives | A computed gate record (below) | Applied as the daily harness; `rollback` restores the previous one |
| Pending daily lessons | Grounding status, revision, contradiction | Activated. Grounded lessons were admitted automatically and can be retracted |
| Sessions as tasks | A session that went from a failing check to a passing one, checked against the state at the passing check | Added to your task pool as a draft task |
| Stream lessons | Applicability (language, repository), evidence class | Imported read-only into personal memory |

`evoh recommend personal <lesson-id>` copies an active repository lesson into your personal memory.

### Harness gates

A harness recommendation is judged in two parts.

**1. The gate (decides).** Paired replays of your current daily harness and the candidate run on your DEV tasks, under
the gate's executor model (default Luna `#medium`):
- **Design:** 3 trials per task and arm, with looks at 12, 20 and 30 tasks.
- **Test:** at each look, an exact one-sided permutation test on the per-task mean change asks two questions:
  - **`non_inferior`:** is the candidate no worse than the current harness by more than the margin (0.05)?
  - **`inferior`:** is it worse by more than the margin?
- **Error control:** alpha spending across the looks keeps the overall error rate at 5% per question. The gate stops
  as soon as one question is answered.
- **Accumulation:** evidence accumulates. An interrupted or budget-limited gate continues where it stopped, the looks
  are fixed in advance, and a finished record never changes.

| Level | Meaning | Selection |
|---|---|---|
| `none` | No replay runner, too few DEV tasks, or no completed replay | Refused |
| `insufficient` | The gate finished without a decision (`continuing` while it is still running) | With `--acknowledge-insufficient`, once finished |
| `non_inferior` | No worse than the current harness by more than the margin | Allowed; needs `--acknowledge-gate-model` when the gate model is not your daily model |
| `inferior` | Worse than the current harness by more than the margin | Refused |

**What a record shows.** The estimated mean change with a one-sided 95% lower bound, plus the pool's minimum
detectable effect: the smallest gain the pool can show with 80% power. The MDE warns, and never blocks.
- **Pool qualification.** Once per pool and model, a cheap "do nothing" harness is run to check that the pool can
  detect a broken harness. The result is shown and cached.

**What to expect.** In simulation on a mixed pool:
- the gate certifies a harness 0.2 better about 97% of the time, and one 0.1 better about 71–78%;
- it detects one 0.3 worse about 90–95% of the time;
- it certifies one 0.15 worse at most 0.2% of the time;
- an equally good harness usually ends `insufficient`.

**2. The daily-model insight (informs, never decides).** For every candidate the gate certifies, 20 tasks × 1 trial
of the current harness and the candidate run under your daily model and profile:
- **Model:** `[recommendations] insight_model`, for example `github-copilot/gpt-6.1-sol#high`.
- **Profile:** `insight_profile`, which defaults to the repository's daily profile.
- **What you see:** an estimate, a 90% interval and a flag: `harm` (the interval lies below 0), `help` (above 0) or
  `unclear`.
- **Expect `unclear` most of the time.** Twenty single trials only show large differences.
- **When it is skipped:** without `insight_model`, or when both harnesses solve at least 90% of the tasks under your
  daily model (too little headroom to show anything).

**Transfer report.** A random 1 in 5 of the candidates the gate did not certify also get an insight. All the pairs
accumulate into a report of how well the gate model predicts your daily model:
- with 10 or more pairs: how often the two agree in direction;
- with 15 or more: the slope, with its uncertainty.

```bash
evoh gate evaluate --cap-usd 5 --preview-only        # planned replays, expected cost and hours; queues nothing
evoh gate evaluate --cap-usd 5 [--recommendation-id ID]   # queue a recommend job (needs a nonzero recommend budget)
evoh recommend select ID --acknowledge-gate-model    # select a non_inferior harness judged under the gate model
evoh recommend select ID --acknowledge-insufficient  # select a finished, undecided harness
evoh recommend transfer                              # gate-model vs daily-model transfer report
```

`/evoh-recommend` shows the gate model, your daily model, the level, estimate and bound, the MDE, the insight and the
pool qualification, and asks for the acknowledgements in separate dialogs. `/evoh-status` adds a "Gate transfer" line.

**Cost.** Replays run one at a time, about 3 minutes each including grading. The baseline arm is cached, so later
candidates against the same daily harness need only the candidate arm.

| Part | Runs | Typical cost | Time |
|---|---:|---|---|
| Gate (Luna `#medium`) | up to 180 (117–175 expected) | $1.4–2.1 | 5–10 hours |
| Insight (for example Sol `#high`) | 40, or 20 with a cached baseline | about $8–12, or $4–6 | about 2 hours |

`--preview-only` estimates the cost from this repository's recorded replay costs. A cap below the planned maximum
warns; the gate then stops at the cap and continues in a later job.

**Configuration** lives in user-level config (`~/.config/evoh/evoh.toml`):

```toml
[recommendations]
replay_enabled = true                                  # required for any replay
executor_model = "github-copilot/gpt-6-luna#medium"    # the gate model (default)
insight_model = "github-copilot/gpt-6.1-sol#high"      # your daily model; no default
stream_roots = ["/home/me/evoh/runs/s1"]
task_roots = ["/home/me/evoh/tasks"]
manifests = ["/home/me/evoh/tasks/manifest.json"]

[recommendations.gate]
margin = 0.05            # 0 to 0.1
alpha = 0.05             # at most 0.05
trials = 3               # 2 to 10
looks = [12, 20, 30]     # strictly increasing; at most 100
spending = "obf"         # or "pocock"
min_informative = 6      # tasks with any variation, needed to certify
timeout_s = 900          # per replay
```

Other `[recommendations]` keys:

| Key | Default | Meaning |
|---|---|---|
| `insight_profile` | the repository's daily profile | Profile for insight replays |
| `insight_tasks` | 20 | Tasks per insight |
| `insight_trials` | 1 | Trials per task and arm |
| `calibration_fraction` | 0.2 | Share of uncertified candidates that also get an insight |
| `insight_enabled` | true | Turn insights off |

- **Repository config can only tighten.** A repository's `.evoh/evoh.toml` can only make the gate stricter: a lower
  `margin` or `alpha`, more `trials` or `min_informative`. Values are clamped into range, and everything else from a
  repository is ignored with a warning.
- **The pool** is a seeded, recorded sample of your DEV tasks, interleaved across repositories. Every replay is logged
  as DEV evaluator exposure.
- **Memory is empty in replays,** so the gate and insight measure the harness, not your repository's lessons.

Session tasks are validated only by the scheduler (a `recommend` job, which needs a nonzero `recommend` budget), never
during `refresh`.

## Memory

- **Repository memory** is shared by every clone and worktree of a repository:
  - with a remote, the repository is identified by its normalized remote URL (`origin`, else the first remote by
    name);
  - without one, by its git directory.

  Forks with different remotes stay separate. Lessons are filtered by branch ancestry (see Configuration). A changed
  dependency manifest lowers the rank of lessons whose files are under it.
- **Personal memory** is a separate, smaller cross-repository budget, filtered by language. Repository lessons never
  become personal automatically; use `evoh recommend personal` or select a stream lesson.
- **Identity conflicts** (for example after renaming a remote) never stop EvoH. This checkout keeps its memory, a
  conflict receipt is written, and status reports it.

```bash
evoh daily memory status                          # key, basis, receipts, conflicts (read only)
evoh daily memory reconcile                       # list conflicts and conflict lessons, with suggested commands
evoh daily memory reconcile --use KEY             # route this checkout and its worktrees to KEY
evoh daily memory reconcile --merge SOURCE|all    # copy conflict lessons in, with provenance
evoh daily memory reconcile --dismiss ID|all      # close receipts without changing routing
evoh daily memory rollback [--resume]             # route back to the old path-keyed store, or undo that
```

Writes need an interactive terminal and a typed confirmation. Lessons created before the daily contract (without a
daily status) stay pending until you select them.

## Task environments

- **Default environment.** Command tasks run in Bubblewrap with declared read-only host mounts, environment variables
  and a PATH prefix.
  - Home mounts must be toolchain directories (for example `~/.m2/repository`, `~/.cache/pip`,
    `~/.cargo/registry`), or appear in `[toolchain] host_mount_allowlist` in user-level config.
  - Credential stores anywhere inside a mount refuse the task.
- **Containers.** A task may instead declare a digest-pinned container image and private services.
- **Setup.** An optional `setup` command runs once per task and environment on the pristine start state, and its
  result is reused read-only by every check. Setup failures count as infrastructure errors, not as candidate
  failures.

`task new` warns about excluded dirty and untracked changes:
- `--include-dirty`, `--include-untracked` and `--submodules` make inclusion explicit;
- tracked files on the sensitive-path list only warn, and `--exclude-path` drops a path.

See `README.md` and `evoh task new --help`.

## Security boundary

EvoH supplies code assistance, not staging or production operational authority. Humans operate those systems.

**Deny rules for the model.** An interactive install denies the model:
- **edits to:**
  - `.evoh/`;
  - OpenCode configuration (`opencode.json(c)` anywhere, `.opencode/plugins/`, `.opencode/agents/`,
    `.opencode/tools/`, `.opencode/package.json`);
  - your user-level OpenCode and EvoH configuration;
  - the EvoH data directory.
- **shell use of EvoH commands that grant authority:**
  - `daily start|stop|caps|install|uninstall|reset|distill|profile|capture|memory reconcile|memory rollback`;
  - `dispatch confirm|run|acknowledge|requeue|validate|edit|discard|archive|prune`;
  - every `scheduler` command;
  - `recommend select|rollback|retract|personal`;
  - `gate evaluate` and `archive promote`;
  - the same through `python -m core.cli`, plus `opencode api`.

Read-only commands (`daily status`, `dispatch list|show|runs`, `recommend list`, `daily memory status`) stay
available.

**Limits.** The shell rules match command text, so a disguised command can get through. The executor's shell still
runs on the host as you:
- use a checkout and account without production credentials;
- use least-privilege shell permissions.

Running that shell inside the declared task environment is future work. Do not treat the separation between operator
and model as hostile-model isolation.

## Removing data or the plugin

```bash
evoh daily reset                                  # delete this repository's captures, memory, splits and ledgers
evoh daily reset --export ~/evoh-backup.tar.gz    # same, after writing a private backup
evoh daily stop                                   # remove an applied harness (see above)
evoh daily uninstall                              # remove the plugin entry, EvoH's rules and unchanged EvoH files
```

**What reset deletes.** Repository data is shared by every clone and worktree, so `daily reset` clears it for **all**
of them. It also deletes the old path-keyed copies and conflict snapshots named in this repository's migration
receipts, and reports every path. It keeps installation receipts and personal memory. Export first if needed; the
export is created owner-only before anything is written.

**What uninstall removes.** Only what install added: EvoH's plugin entry and rules from the *current*
`opencode.json`, and the EvoH-created files you have not changed. Your other edits survive.
- **What stays.** Edited files, user configuration such as `.evoh/evoh.toml`, and exclude lines that existed before
  install are kept and reported. While `.evoh/` still holds files, its exclude line is kept.
- **When it refuses.** Uninstall first removes an applied harness. If owned content was edited, or you changed the
  plugin entry, it refuses with instructions and changes nothing.
- **Moved checkouts.** The `.evoh/daily_install.json` marker lets uninstall find the install record. Without a record
  it says so, and removes only EvoH's plugin entry and rules.

Removing the plugin entry by hand disables the plugin but does not remove an applied harness or the deny rules.

## Good to know

- **Splits.** Each captured session is assigned to DEV, HOLDOUT or VAULT by a keyed hash, using the secret in
  `~/.config/evoh/assignment.secret` (created on first use; keep it private and do not regenerate it). Only DEV
  sessions are ever distilled into memory; the others are kept for later evaluation.
- **Failure behaviour.** If the sidecar is slow, crashes or fails its handshake, the plugin treats sessions as `stock`
  for 60 seconds and then retries. A version mismatch between plugin and sidecar stays refused until OpenCode
  restarts. A broken EvoH never blocks your session.
- **Where things live:**
  - repository data: `~/.local/share/evoh/repos/<repo-key>/`;
  - session snapshots: `sessions/<id>.json`, with a small journal folded in every few seconds;
  - unreadable session records: moved to `quarantine/`, and the session restarts with its notes;
  - personal memory: `~/.local/share/evoh/daily/personal/`;
  - the scheduler: `~/.local/share/evoh/scheduler/`;
  - repository settings: `.evoh/config.toml`;
  - your caps: `~/.config/evoh/daily-caps.toml`.

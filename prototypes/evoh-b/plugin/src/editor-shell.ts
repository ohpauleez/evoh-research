/**
 * `evoh_shell`: the editor sandbox shell for improver (editor) sessions (evoh-b §2.5, Tier C).
 *
 * @remarks
 * Registered only when the plugin options carry `editorShell`. Each call runs ONE command through
 * the Python sandbox CLI (`python -m core.editor_sandbox exec`), which executes it inside Bubblewrap
 * with the session's workspace as a read-only root (only `context/harness/`, `output/` and
 * `scratch/` are writable), no network, no HOME or credentials, a clean environment and resource
 * limits.
 *
 * The tool enforces its own checks and does not rely on OpenCode permissions: it refuses without a
 * valid configuration, refuses a working directory outside the sandbox root, bounds the command
 * length, the output and the time, and kills the CLI's process group on timeout or abort. The Python
 * side repeats the working-directory and root checks.
 */
import { spawn } from "node:child_process";
import { isAbsolute, posix, relative, resolve, sep } from "node:path";
import type { Readable } from "node:stream";
import { fileURLToPath } from "node:url";

export const EDITOR_SHELL_TOOL = "evoh_shell";
export const MAX_COMMAND_CHARS = 16_000;
export const DEFAULT_TIMEOUT_MS = 11 * 60_000;
export const DEFAULT_MAX_OUTPUT_CHARS = 30_000;
const MAX_STDOUT_BYTES = 4_000_000;
const MAX_STDERR_BYTES = 64_000;
const KILL_GRACE_MS = 2_000;

/** Validated `editorShell` plugin options. */
export interface EditorShellOptions {
  /** Absolute sandbox root: the session's staged workspace. */
  readonly contextDir: string;
  /** Absolute path of the sandbox config JSON (outside the root). */
  readonly configPath: string;
  /** Absolute Python interpreter for the sandbox CLI. */
  readonly python: string;
  /** evoh-b package root (working directory of the CLI, so `core` imports resolve). */
  readonly packageRoot: string;
  readonly timeoutMs: number;
  readonly maxOutputChars: number;
  /** The session has a kernel `run-program` service (main-arm program authoring); off: `run-program` runs offline. */
  readonly programService: boolean;
}

export type ParsedShellOptions =
  | { readonly ok: true; readonly value: EditorShellOptions }
  | { readonly ok: false; readonly error: string };

/** Default package root: `plugin/src/../..` (the evoh-b directory). */
const DEFAULT_PACKAGE_ROOT = fileURLToPath(new URL("../..", import.meta.url));

const DESCRIPTION_HEAD =
  "Run one shell command inside the EvoH editor sandbox (Bubblewrap): no network, no HOME or credentials, clean " +
  "environment, CPU/memory/process/time limits. The workspace is mounted read-only except `context/harness/`, " +
  "`output/` and `scratch/`; views under `context/` (source, rollouts, pool, probes, fitness, telemetry, ...) are " +
  "read-only copies. JDK 21, offline Maven ($MAVEN_ARGS) and python3 are available. Helpers on PATH: " +
  "`apply-candidate <label>` (copy context/source to scratch/<label> and apply that candidate's patch), " +
  "`run-tests [--dir scratch/<label>] [-Dtest=Class]`, `run-probes [--dir ...]`, `fitness`, `lid`, " +
  "`run-program <name> [--args JSON]` ";

/** The description without a program service (the faithful arm, non-authoring sessions): unchanged text. */
export const EDITOR_SHELL_DESCRIPTION = `${DESCRIPTION_HEAD}(offline; sub-calls disabled). See context/bin/README.md.`;

/** The description of a main-arm authoring session whose `run-program` goes through the kernel service. */
export const EDITOR_SHELL_DESCRIPTION_PROGRAM_SERVICE =
  `${DESCRIPTION_HEAD}(runs through the kernel with budgeted sub-calls and the kernel oracle). See context/bin/README.md.`;

/** The `evoh_shell` description for these options (a misconfigured tool describes the offline helper). */
export function editorShellDescription(opts: EditorShellOptions | undefined): string {
  return opts?.programService === true ? EDITOR_SHELL_DESCRIPTION_PROGRAM_SERVICE : EDITOR_SHELL_DESCRIPTION;
}

export const EDITOR_SHELL_INPUT: Record<string, unknown> = {
  type: "object",
  properties: {
    command: { type: "string", description: "Shell command (bash) to run in the sandbox" },
    cwd: { type: "string", description: "Working directory relative to the workspace root (default: the root), e.g. context/source or scratch/c1" },
    timeout_s: { type: "integer", minimum: 1, description: "Optional wall timeout in seconds (capped by the sandbox limit)" },
  },
  required: ["command"],
  additionalProperties: false,
};

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function absString(raw: Record<string, unknown>, key: string): string | undefined {
  const v = raw[key];
  return typeof v === "string" && v.length > 0 && isAbsolute(v) && !v.includes("\0") ? resolve(v) : undefined;
}

/**
 * Parse `editorShell` plugin options at the trust boundary.
 *
 * @returns undefined when absent (tool not registered); an error when present but invalid (the tool is
 * registered and refuses every call, so a misconfiguration is visible).
 */
export function parseEditorShellOptions(raw: unknown): ParsedShellOptions | undefined {
  if (raw === undefined || raw === null) {
    return undefined;
  }
  if (!isRecord(raw)) {
    return { ok: false, error: "editorShell must be an object" };
  }
  const contextDir = absString(raw, "contextDir");
  const configPath = absString(raw, "configPath");
  const python = absString(raw, "python");
  const packageRoot = raw["packageRoot"] === undefined ? resolve(DEFAULT_PACKAGE_ROOT) : absString(raw, "packageRoot");
  if (contextDir === undefined || configPath === undefined || python === undefined || packageRoot === undefined) {
    return { ok: false, error: "editorShell needs absolute contextDir, configPath, python (and packageRoot if given)" };
  }
  if (configPath === contextDir || configPath.startsWith(contextDir + sep)) {
    return { ok: false, error: "editorShell configPath must be outside the sandbox root" };
  }
  const t = raw["timeoutMs"];
  const timeoutMs = typeof t === "number" && Number.isFinite(t) && t >= 1_000 && t <= 4 * 3_600_000 ? Math.floor(t) : DEFAULT_TIMEOUT_MS;
  const m = raw["maxOutputChars"];
  const maxOutputChars = typeof m === "number" && Number.isFinite(m) && m >= 1_000 && m <= 400_000 ? Math.floor(m) : DEFAULT_MAX_OUTPUT_CHARS;
  const programService = raw["programService"] === true;
  return { ok: true, value: { contextDir, configPath, python, packageRoot, timeoutMs, maxOutputChars, programService } };
}

export type ShellInput =
  | { readonly ok: true; readonly command: string; readonly cwd: string; readonly timeoutS: number | undefined }
  | { readonly ok: false; readonly error: string };

/**
 * Validate tool arguments: a bounded non-empty command, and a working directory that stays inside the root.
 *
 * @returns The command and a normalized root-relative POSIX cwd ("" for the root), or a refusal.
 */
export function validateShellInput(input: unknown, opts: EditorShellOptions): ShellInput {
  if (!isRecord(input)) {
    return { ok: false, error: "arguments must be an object with a `command` string" };
  }
  const command = input["command"];
  if (typeof command !== "string" || command.trim().length === 0) {
    return { ok: false, error: "`command` must be a non-empty string" };
  }
  if (command.length > MAX_COMMAND_CHARS) {
    return { ok: false, error: `\`command\` is longer than ${String(MAX_COMMAND_CHARS)} characters` };
  }
  if (command.includes("\0")) {
    return { ok: false, error: "`command` contains a NUL byte" };
  }
  const rawCwd = input["cwd"] === undefined || input["cwd"] === null ? "" : input["cwd"];
  if (typeof rawCwd !== "string" || rawCwd.includes("\0") || rawCwd.length > 1_000) {
    return { ok: false, error: "`cwd` must be a relative path string" };
  }
  const cwdText = rawCwd.replaceAll("\\", "/").trim();
  if (cwdText.startsWith("/") || cwdText.startsWith("~") || isAbsolute(cwdText)) {
    return { ok: false, error: `refused: cwd ${JSON.stringify(rawCwd)} must be relative to the workspace root` };
  }
  if (cwdText.split("/").includes("..")) {
    return { ok: false, error: `refused: cwd ${JSON.stringify(rawCwd)} escapes the workspace root` };
  }
  const normalized = posix.normalize(cwdText === "" ? "." : cwdText);
  const target = resolve(opts.contextDir, normalized);
  const rel = relative(opts.contextDir, target);
  if (rel.startsWith("..") || isAbsolute(rel)) {
    return { ok: false, error: `refused: cwd ${JSON.stringify(rawCwd)} is outside the workspace root` };
  }
  const t = input["timeout_s"];
  let timeoutS: number | undefined;
  if (t !== undefined && t !== null) {
    if (typeof t !== "number" || !Number.isInteger(t) || t < 1) {
      return { ok: false, error: "`timeout_s` must be a positive integer" };
    }
    timeoutS = Math.min(t, Math.floor(opts.timeoutMs / 1000));
  }
  return { ok: true, command, cwd: rel.split(sep).join("/"), timeoutS };
}

/** Minimal child-process surface, so tests can substitute a fake. */
export interface ShellChild {
  readonly pid?: number | undefined;
  readonly stdout: Readable | null;
  readonly stderr: Readable | null;
  on(event: "close", listener: (code: number | null, signal: NodeJS.Signals | null) => void): unknown;
  on(event: "error", listener: (err: Error) => void): unknown;
  kill(signal?: NodeJS.Signals | number): boolean;
}

export type ShellSpawn = (
  command: string,
  args: readonly string[],
  options: { readonly cwd: string; readonly env: Record<string, string>; readonly detached: boolean },
) => ShellChild;

const defaultSpawn: ShellSpawn = (command, args, options) =>
  spawn(command, [...args], { cwd: options.cwd, env: options.env, detached: options.detached, stdio: ["ignore", "pipe", "pipe"] });

/** Keep the head and tail of long text. */
export function boundOutput(text: string, maxChars: number): string {
  if (text.length <= maxChars) {
    return text;
  }
  const head = Math.floor(maxChars / 4);
  const tail = maxChars - head;
  return `${text.slice(0, head)}\n...[${String(text.length - maxChars)} chars omitted]...\n${text.slice(-tail)}`;
}

/** Render the CLI's JSON result for the model (bounded). */
export function formatShellResult(result: Record<string, unknown>, maxOutputChars: number): string {
  const exitCode = typeof result["exit_code"] === "number" ? result["exit_code"] : -1;
  const lines: string[] = [];
  if (result["denied"] === true) {
    lines.push(`evoh_shell refused: ${String(result["deny_reason"] ?? "denied")}`);
  }
  const mode = typeof result["resource_enforcement_mode"] === "string" ? result["resource_enforcement_mode"] : "";
  const wall = typeof result["wall_s"] === "number" ? `${result["wall_s"].toFixed(2)} s` : "";
  const meta = [mode && `sandbox: ${mode}`, wall].filter((s) => s.length > 0).join(", ");
  lines.push(`exit_code: ${String(exitCode)}${meta ? ` (${meta})` : ""}`);
  if (typeof result["limit_hit"] === "string" && result["limit_hit"].length > 0) {
    lines.push(`limit: ${result["limit_hit"]} limit exceeded; the command was killed`);
  }
  const stdout = typeof result["stdout"] === "string" ? result["stdout"] : "";
  const stderr = typeof result["stderr"] === "string" ? result["stderr"] : "";
  const outBudget = Math.max(500, Math.floor((maxOutputChars * 3) / 4));
  lines.push("--- stdout ---", stdout.length > 0 ? boundOutput(stdout, outBudget) : "(empty)");
  if (stderr.length > 0) {
    lines.push("--- stderr ---", boundOutput(stderr, Math.max(500, maxOutputChars - outBudget)));
  }
  const changes = Array.isArray(result["sync_changes"]) ? result["sync_changes"].map(String) : [];
  if (changes.length > 0) {
    lines.push(`--- files changed ---\n${changes.slice(0, 40).join("\n")}${changes.length > 40 ? `\n... ${String(changes.length - 40)} more` : ""}`);
  }
  return lines.join("\n");
}

/**
 * Execute one `evoh_shell` call.
 *
 * @param opts - Validated options, or undefined when the session has no editor shell (always refuses).
 * @returns Text for the model; never throws (errors become an `Error: ...` result).
 */
export async function runEditorShell(
  opts: EditorShellOptions | undefined,
  input: unknown,
  deps: { readonly spawn?: ShellSpawn; readonly signal?: AbortSignal; readonly configError?: string } = {},
): Promise<string> {
  if (opts === undefined) {
    const why = deps.configError !== undefined ? ` (${deps.configError})` : " (no editorShell configuration)";
    return `Error: evoh_shell is not available in this session${why}.`;
  }
  const args = validateShellInput(input, opts);
  if (!args.ok) {
    return `Error: evoh_shell ${args.error}`;
  }
  const cliArgs = ["-m", "core.editor_sandbox", "exec", "--config", opts.configPath, "--root", opts.contextDir, "--cwd", args.cwd];
  if (args.timeoutS !== undefined) {
    cliArgs.push("--timeout", String(args.timeoutS));
  }
  cliArgs.push("--", args.command);
  const env: Record<string, string> = {
    PATH: process.env["PATH"] ?? "/usr/bin:/bin",
    LANG: "C.UTF-8",
    PYTHONDONTWRITEBYTECODE: "1",
    PYTHONNOUSERSITE: "1",
  };
  for (const key of ["XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS", "TMPDIR"]) {
    const v = process.env[key];
    if (v !== undefined && v.length > 0) env[key] = v;
  }
  const spawnFn = deps.spawn ?? defaultSpawn;
  return await new Promise<string>((done) => {
    let settled = false;
    let stdout = "";
    let stdoutBytes = 0;
    let stderr = "";
    let child: ShellChild;
    const finish = (text: string): void => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      deps.signal?.removeEventListener("abort", onAbort);
      done(text);
    };
    const killGroup = (): void => {
      const pid = child.pid;
      try {
        if (pid !== undefined) process.kill(-pid, "SIGKILL");
      } catch {
        // Already gone.
      }
      try {
        child.kill("SIGKILL");
      } catch {
        // Already gone.
      }
    };
    const onAbort = (): void => {
      killGroup();
      finish("Error: evoh_shell was interrupted; the sandboxed command was killed.");
    };
    try {
      child = spawnFn(opts.python, cliArgs, { cwd: opts.packageRoot, env, detached: true });
    } catch (cause: unknown) {
      done(`Error: evoh_shell could not start the sandbox CLI: ${cause instanceof Error ? cause.message : String(cause)}`);
      return;
    }
    const timeoutText = `Error: evoh_shell timed out after ${String(Math.round(opts.timeoutMs / 1000))} s; the sandboxed command was killed.`;
    let timedOut = false;
    const timer = setTimeout(() => {
      timedOut = true;
      killGroup();
      setTimeout(() => finish(timeoutText), KILL_GRACE_MS).unref?.();
    }, opts.timeoutMs);
    timer.unref?.();
    if (deps.signal !== undefined) {
      if (deps.signal.aborted) {
        onAbort();
        return;
      }
      deps.signal.addEventListener("abort", onAbort, { once: true });
    }
    child.stdout?.on("data", (chunk: Buffer | string) => {
      const s = chunk.toString();
      stdoutBytes += Buffer.byteLength(s);
      if (stdoutBytes <= MAX_STDOUT_BYTES) {
        stdout += s;
      } else {
        killGroup();
        finish("Error: evoh_shell sandbox CLI produced too much output.");
      }
    });
    child.stderr?.on("data", (chunk: Buffer | string) => {
      if (stderr.length < MAX_STDERR_BYTES) stderr += chunk.toString().slice(0, MAX_STDERR_BYTES - stderr.length);
    });
    child.on("error", (e: Error) => finish(`Error: evoh_shell could not run the sandbox CLI: ${e.message}`));
    child.on("close", (code) => {
      if (timedOut) {
        finish(timeoutText);
        return;
      }
      const lastLine = stdout.trim().split("\n").pop() ?? "";
      let parsed: unknown;
      try {
        parsed = JSON.parse(lastLine);
      } catch {
        parsed = undefined;
      }
      if (isRecord(parsed)) {
        finish(formatShellResult(parsed, opts.maxOutputChars));
      } else {
        finish(`Error: evoh_shell sandbox CLI failed (exit ${String(code)}): ${boundOutput(stderr.trim() || stdout.trim(), 2_000)}`);
      }
    });
  });
}

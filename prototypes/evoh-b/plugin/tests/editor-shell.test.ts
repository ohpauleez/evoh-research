/**
 * Deterministic tests for the `evoh_shell` tool: option parsing, argument validation, refusals, the CLI
 * invocation, output bounding and the timeout kill. No real process is started.
 */
import { EventEmitter } from "node:events";
import { PassThrough } from "node:stream";
import { describe, expect, it } from "vitest";
import {
  EDITOR_SHELL_DESCRIPTION,
  EDITOR_SHELL_DESCRIPTION_PROGRAM_SERVICE,
  EDITOR_SHELL_INPUT,
  EDITOR_SHELL_TOOL,
  MAX_COMMAND_CHARS,
  boundOutput,
  editorShellDescription,
  formatShellResult,
  parseEditorShellOptions,
  runEditorShell,
  validateShellInput,
  type EditorShellOptions,
  type ShellChild,
  type ShellSpawn,
} from "../src/editor-shell.js";
import { registerEditorShell } from "../src/register.js";

const OPTS: EditorShellOptions = {
  contextDir: "/tmp/evoh-prop-abc",
  configPath: "/tmp/audit/editor_shell.json",
  python: "/usr/bin/python3",
  packageRoot: "/opt/evoh-b",
  timeoutMs: 5_000,
  maxOutputChars: 2_000,
  programService: false,
};

interface FakeChild extends ShellChild {
  readonly killed: (NodeJS.Signals | number | undefined)[];
  close(code: number): void;
}

function fakeChild(): FakeChild {
  const events = new EventEmitter();
  const killed: (NodeJS.Signals | number | undefined)[] = [];
  const stdout = new PassThrough();
  const stderr = new PassThrough();
  return {
    pid: undefined,
    stdout,
    stderr,
    killed,
    on: (event: string, listener: (...args: unknown[]) => void) => events.on(event, listener),
    kill: (sig?: NodeJS.Signals | number) => {
      killed.push(sig);
      setTimeout(() => events.emit("close", null, "SIGKILL"), 5);
      return true;
    },
    close: (code: number) => {
      stdout.end();
      stderr.end();
      setTimeout(() => events.emit("close", code, null), 5);
    },
  } as FakeChild;
}

function recordingSpawn(onSpawn: (child: FakeChild) => void): { spawn: ShellSpawn; calls: { command: string; args: readonly string[]; options: Record<string, unknown> }[] } {
  const calls: { command: string; args: readonly string[]; options: Record<string, unknown> }[] = [];
  const spawn: ShellSpawn = (command, args, options) => {
    calls.push({ command, args, options: { ...options } });
    const child = fakeChild();
    setTimeout(() => onSpawn(child), 1);
    return child;
  };
  return { spawn, calls };
}

describe("parseEditorShellOptions", () => {
  it("is absent without config and refuses malformed config", () => {
    expect(parseEditorShellOptions(undefined)).toBeUndefined();
    expect(parseEditorShellOptions("yes")).toEqual({ ok: false, error: expect.stringContaining("object") });
    expect(parseEditorShellOptions({ contextDir: "rel", configPath: "/c.json", python: "/p" })?.ok).toBe(false);
    expect(parseEditorShellOptions({ contextDir: "/w", configPath: "/w/output/cfg.json", python: "/p" })).toEqual({
      ok: false,
      error: expect.stringContaining("outside the sandbox root"),
    });
  });

  it("accepts absolute paths and clamps limits", () => {
    const parsed = parseEditorShellOptions({ contextDir: "/w", configPath: "/a/c.json", python: "/p", packageRoot: "/pkg", timeoutMs: 10, maxOutputChars: 5_000 });
    expect(parsed).toEqual({
      ok: true,
      value: { contextDir: "/w", configPath: "/a/c.json", python: "/p", packageRoot: "/pkg", timeoutMs: 11 * 60_000, maxOutputChars: 5_000,
        programService: false },
    });
  });

  it("describes run-program as the session has it: the kernel service (main-arm authoring) or offline", () => {
    const base = { contextDir: "/w", configPath: "/a/c.json", python: "/p" };
    const service = parseEditorShellOptions({ ...base, programService: true });
    const offline = parseEditorShellOptions({ ...base, programService: "yes" }); // only `true` turns it on
    expect(service?.ok && service.value.programService).toBe(true);
    expect(offline?.ok && offline.value.programService).toBe(false);
    const withService = editorShellDescription(service?.ok ? service.value : undefined);
    expect(withService).toContain("`run-program <name> [--args JSON]` (runs through the kernel with budgeted sub-calls and the kernel oracle)");
    expect(withService).not.toContain("sub-calls disabled");
    // Without the service (the faithful arm, non-authoring sessions, a misconfigured tool) the text is unchanged.
    for (const o of [offline?.ok ? offline.value : undefined, undefined]) {
      expect(editorShellDescription(o)).toBe(EDITOR_SHELL_DESCRIPTION);
    }
    expect(EDITOR_SHELL_DESCRIPTION).toMatch(/`run-program <name> \[--args JSON\]` \(offline; sub-calls disabled\)\. See context\/bin\/README\.md\.$/);
    expect(EDITOR_SHELL_DESCRIPTION_PROGRAM_SERVICE.replace("(runs through the kernel with budgeted sub-calls and the kernel oracle)",
      "(offline; sub-calls disabled)")).toBe(EDITOR_SHELL_DESCRIPTION);
  });

  it("registers evoh_shell with the description of its session's options", async () => {
    const registered: { name: string; description: string }[] = [];
    const ctx = { tool: { transform: async (fn: (editor: { add: (t: { name: string; description: string }) => void }) => void) => {
      fn({ add: (t) => registered.push(t) });
      return { dispose: async () => undefined };
    } } };
    const base = { contextDir: "/w", configPath: "/a/c.json", python: "/p" };
    for (const raw of [{ ...base, programService: true }, base]) {
      const parsed = parseEditorShellOptions(raw);
      if (parsed !== undefined) await registerEditorShell(ctx as never, parsed);
    }
    expect(registered.map((t) => [t.name, t.description])).toEqual([
      [EDITOR_SHELL_TOOL, EDITOR_SHELL_DESCRIPTION_PROGRAM_SERVICE], [EDITOR_SHELL_TOOL, EDITOR_SHELL_DESCRIPTION]]);
  });
});

describe("validateShellInput", () => {
  it("requires a bounded non-empty command", () => {
    expect(validateShellInput(undefined, OPTS).ok).toBe(false);
    expect(validateShellInput({ command: "  " }, OPTS).ok).toBe(false);
    expect(validateShellInput({ command: 3 }, OPTS).ok).toBe(false);
    expect(validateShellInput({ command: "x".repeat(MAX_COMMAND_CHARS + 1) }, OPTS).ok).toBe(false);
    expect(validateShellInput({ command: "ls\0" }, OPTS).ok).toBe(false);
  });

  it("refuses working directories that escape the workspace root", () => {
    for (const cwd of ["/etc", "../", "context/../..", "~", "~/x", "scratch/../../etc", "a\\..\\..", 7]) {
      const res = validateShellInput({ command: "ls", cwd }, OPTS);
      expect(res.ok, String(cwd)).toBe(false);
    }
  });

  it("normalizes valid relative working directories and caps the timeout", () => {
    expect(validateShellInput({ command: "ls" }, OPTS)).toEqual({ ok: true, command: "ls", cwd: "", timeoutS: undefined });
    expect(validateShellInput({ command: "ls", cwd: "./context//source/" }, OPTS)).toMatchObject({ ok: true, cwd: "context/source" });
    expect(validateShellInput({ command: "ls", cwd: "scratch/c1", timeout_s: 999 }, OPTS)).toMatchObject({ ok: true, cwd: "scratch/c1", timeoutS: 5 });
    expect(validateShellInput({ command: "ls", timeout_s: 1.5 }, OPTS).ok).toBe(false);
  });

  it("has a schema that requires command and forbids extra keys", () => {
    expect(EDITOR_SHELL_TOOL).toBe("evoh_shell");
    expect(EDITOR_SHELL_INPUT["required"]).toEqual(["command"]);
    expect(EDITOR_SHELL_INPUT["additionalProperties"]).toBe(false);
  });
});

describe("runEditorShell", () => {
  it("refuses without an editorShell config and never spawns", async () => {
    const { spawn, calls } = recordingSpawn((c) => c.close(0));
    const out = await runEditorShell(undefined, { command: "ls" }, { spawn });
    expect(out).toMatch(/^Error: evoh_shell is not available in this session \(no editorShell configuration\)/);
    const bad = await runEditorShell(undefined, { command: "ls" }, { spawn, configError: "bad paths" });
    expect(bad).toContain("bad paths");
    expect(calls).toHaveLength(0);
  });

  it("refuses an escaping cwd before spawning anything", async () => {
    const { spawn, calls } = recordingSpawn((c) => c.close(0));
    const out = await runEditorShell(OPTS, { command: "cat secret", cwd: "../../home" }, { spawn });
    expect(out).toMatch(/^Error: evoh_shell refused/);
    expect(calls).toHaveLength(0);
  });

  it("runs the sandbox CLI from the package root with a minimal environment and formats its JSON", async () => {
    process.env["EVOH_PLUGIN_TEST_SECRET"] = "do-not-leak";
    const { spawn, calls } = recordingSpawn((c) => {
      (c.stdout as PassThrough).write(
        `${JSON.stringify({ exit_code: 0, stdout: "hello\n", stderr: "", resource_enforcement_mode: "rlimit+watchdog", wall_s: 0.5, sync_changes: ["context/harness/a.md (created)"] })}\n`,
      );
      c.close(0);
    });
    const out = await runEditorShell(OPTS, { command: "echo hello", cwd: "context" , timeout_s: 3 }, { spawn });
    delete process.env["EVOH_PLUGIN_TEST_SECRET"];
    expect(calls).toHaveLength(1);
    const call = calls[0]!;
    expect(call.command).toBe("/usr/bin/python3");
    expect(call.args).toEqual([
      "-m", "core.editor_sandbox", "exec", "--config", OPTS.configPath, "--root", OPTS.contextDir, "--cwd", "context", "--timeout", "3", "--", "echo hello",
    ]);
    expect(call.options["cwd"]).toBe("/opt/evoh-b");
    expect(call.options["detached"]).toBe(true);
    const env = call.options["env"] as Record<string, string>;
    expect(Object.values(env)).not.toContain("do-not-leak");
    expect(env["PYTHONDONTWRITEBYTECODE"]).toBe("1");
    expect(out).toContain("exit_code: 0 (sandbox: rlimit+watchdog, 0.50 s)");
    expect(out).toContain("--- stdout ---\nhello");
    expect(out).toContain("context/harness/a.md (created)");
  });

  it("reports a CLI failure without JSON as an error", async () => {
    const { spawn } = recordingSpawn((c) => {
      (c.stderr as PassThrough).write("Traceback: boom");
      c.close(1);
    });
    const out = await runEditorShell(OPTS, { command: "ls" }, { spawn });
    expect(out).toMatch(/^Error: evoh_shell sandbox CLI failed \(exit 1\): Traceback: boom/);
  });

  it("kills the CLI and reports a timeout when it does not finish", async () => {
    let child: FakeChild | undefined;
    const { spawn } = recordingSpawn((c) => {
      child = c;
    });
    const started = Date.now();
    const out = await runEditorShell({ ...OPTS, timeoutMs: 50 }, { command: "sleep 100" }, { spawn });
    expect(out).toMatch(/timed out/);
    expect(child?.killed).toContain("SIGKILL");
    expect(Date.now() - started).toBeLessThan(5_000);
  }, 10_000);

  it("kills the CLI on abort", async () => {
    let child: FakeChild | undefined;
    const { spawn } = recordingSpawn((c) => {
      child = c;
    });
    const ac = new AbortController();
    const pending = runEditorShell(OPTS, { command: "sleep 100" }, { spawn, signal: ac.signal });
    await new Promise((r) => setTimeout(r, 10));
    ac.abort();
    expect(await pending).toMatch(/interrupted/);
    expect(child?.killed).toContain("SIGKILL");
  });
});

describe("output bounding", () => {
  it("keeps head and tail and caps the formatted result", () => {
    const long = `HEAD${"x".repeat(50_000)}TAIL`;
    const b = boundOutput(long, 1_000);
    expect(b.startsWith("HEAD")).toBe(true);
    expect(b.endsWith("TAIL")).toBe(true);
    expect(b.length).toBeLessThan(1_100);
    const text = formatShellResult({ exit_code: 2, stdout: long, stderr: long, limit_hit: "cpu", denied: false }, 2_000);
    expect(text.length).toBeLessThan(2_400);
    expect(text).toContain("limit: cpu limit exceeded");
    expect(formatShellResult({ exit_code: 126, denied: true, deny_reason: "escapes" }, 2_000)).toContain("evoh_shell refused: escapes");
  });
});

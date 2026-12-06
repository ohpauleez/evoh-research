/**
 * Client for the evoh Python sidecar (JSON lines over stdio).
 *
 * @remarks
 * Ownership: one client per plugin instance (one OpenCode location). The child process is started
 * lazily on the first request and restarted at most `MAX_RESTARTS` times per `RESTART_WINDOW_MS`;
 * after that the sidecar stays unavailable and every call fails fast (fail open: callers continue
 * without the feature and record the omission).
 *
 * Invariants:
 * - At most `MAX_PENDING` requests are in flight; further requests fail with `busy`.
 * - Every request settles exactly once: by its reply, its timeout, or process exit.
 * - Lines longer than `MAX_LINE_CHARS` are dropped (never buffered without bound).
 * - Reverse calls (`{"call": ...}`) are answered through the injected handler, never by the client.
 */
import { spawn } from "node:child_process";
import type { Readable, Writable } from "node:stream";
import { err, ok, type Result } from "./types.js";

export const MAX_PENDING = 64;
export const MAX_RESTARTS = 3;
export const RESTART_WINDOW_MS = 10 * 60_000;
export const MAX_LINE_CHARS = 8 * 1024 * 1024;
const MAX_STDERR_TAIL = 8_192;

/** Expected failures of a sidecar request. */
export type SidecarError =
  | { readonly code: "unavailable"; readonly message: string }
  | { readonly code: "busy"; readonly message: string }
  | { readonly code: "timeout"; readonly message: string }
  | { readonly code: "exited"; readonly message: string }
  | { readonly code: "remote"; readonly remoteCode: string; readonly message: string };

/** Minimal process surface, so tests can substitute in-memory streams. */
export interface SidecarProcess {
  readonly stdin: Writable;
  readonly stdout: Readable;
  readonly stderr: Readable;
  on(event: "exit", listener: (code: number | null) => void): void;
  kill(): void;
}

/** Starts a sidecar process; the default spawns `command args` with piped stdio. */
export type SpawnFn = (command: string, args: readonly string[]) => SidecarProcess;

/** Answers a sidecar->plugin call (`generate`); rejections are reported back as errors. */
export type ReverseHandler = (method: string, params: Record<string, unknown>) => Promise<Record<string, unknown>>;

interface Pending {
  readonly resolve: (value: Result<unknown, SidecarError>) => void;
  readonly timer: ReturnType<typeof setTimeout>;
}

const defaultSpawn: SpawnFn = (command, args) =>
  spawn(command, [...args], { stdio: ["pipe", "pipe", "pipe"], env: { ...process.env, PYTHONDONTWRITEBYTECODE: "1" } });

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/**
 * JSON-lines RPC client for the sidecar.
 *
 * @example
 * ```ts
 * const sc = new SidecarClient("/path/to/evoh", ["sidecar", "--directory", dir], async () => ({}));
 * const res = await sc.request("hello", {}, 2_000);
 * if (res.ok) console.log(res.value);
 * ```
 */
export class SidecarClient {
  private proc: SidecarProcess | undefined;
  private readonly pending = new Map<number, Pending>();
  private nextId = 1;
  private buffer = "";
  private restarts: number[] = [];
  private disabled = false;
  private stderrTail = "";

  /**
   * @param command - Executable to run (the `evoh` CLI).
   * @param args - Arguments (`sidecar --directory …`).
   * @param onReverse - Handler for sidecar->plugin calls.
   * @param spawnFn - Process factory (tests inject a fake).
   */
  public constructor(
    private readonly command: string,
    private readonly args: readonly string[],
    private readonly onReverse: ReverseHandler,
    private readonly spawnFn: SpawnFn = defaultSpawn,
  ) {}

  /** True after restarts were exhausted; the client then fails fast. */
  public isDisabled(): boolean {
    return this.disabled;
  }

  /** Last stderr output of the sidecar (bounded), for health reports. */
  public stderr(): string {
    return this.stderrTail;
  }

  /**
   * Send one request and wait for its reply.
   *
   * @param method - Sidecar method name.
   * @param params - JSON-serializable parameters.
   * @param timeoutMs - Positive timeout; the request settles with `timeout` when it elapses.
   * @returns The result, or a typed error; never throws.
   */
  public async request(method: string, params: Record<string, unknown>, timeoutMs: number): Promise<Result<unknown, SidecarError>> {
    if (!(timeoutMs > 0)) {
      throw new Error(`timeoutMs must be positive, got ${String(timeoutMs)}`);
    }
    const started = this.ensureStarted();
    if (!started.ok) {
      return started;
    }
    if (this.pending.size >= MAX_PENDING) {
      return err({ code: "busy", message: `more than ${String(MAX_PENDING)} sidecar requests in flight` });
    }
    const id = this.nextId;
    this.nextId += 1;
    return await new Promise<Result<unknown, SidecarError>>((resolve) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        resolve(err({ code: "timeout", message: `${method} exceeded ${String(timeoutMs)} ms` }));
      }, timeoutMs);
      this.pending.set(id, { resolve, timer });
      this.write({ id, method, params });
    });
  }

  /** Ask the sidecar to exit and release the process. Pending requests settle with `exited`. */
  public stop(): void {
    const proc = this.proc;
    this.proc = undefined;
    if (proc !== undefined) {
      try {
        proc.stdin.write(`${JSON.stringify({ id: 0, method: "shutdown" })}\n`);
        proc.stdin.end();
      } catch {
        // The process may already be gone; kill below is the backstop.
      }
      setTimeout(() => proc.kill(), 2_000).unref?.();
    }
    this.failAll("sidecar stopped");
  }

  private ensureStarted(): Result<true, SidecarError> {
    if (this.proc !== undefined) {
      return ok(true);
    }
    if (this.disabled) {
      return err({ code: "unavailable", message: `sidecar disabled after ${String(MAX_RESTARTS)} restarts: ${this.stderrTail.slice(-300)}` });
    }
    const now = Date.now();
    this.restarts = this.restarts.filter((t) => now - t < RESTART_WINDOW_MS);
    if (this.restarts.length >= MAX_RESTARTS) {
      this.disabled = true;
      return err({ code: "unavailable", message: "sidecar restart limit reached" });
    }
    this.restarts.push(now);
    let proc: SidecarProcess;
    try {
      proc = this.spawnFn(this.command, this.args);
    } catch (cause: unknown) {
      return err({ code: "unavailable", message: `cannot start sidecar: ${cause instanceof Error ? cause.message : String(cause)}` });
    }
    this.proc = proc;
    this.buffer = "";
    proc.stdout.setEncoding?.("utf8");
    proc.stdout.on("data", (chunk: string | Buffer) => this.onData(String(chunk)));
    proc.stderr.on("data", (chunk: string | Buffer) => {
      this.stderrTail = (this.stderrTail + String(chunk)).slice(-MAX_STDERR_TAIL);
    });
    proc.on("exit", () => {
      if (this.proc === proc) {
        this.proc = undefined;
        this.failAll("sidecar exited");
      }
    });
    // A spawn failure (missing executable) is reported asynchronously on the stdin/stdout streams.
    proc.stdin.on("error", () => undefined);
    return ok(true);
  }

  private write(obj: Record<string, unknown>): void {
    try {
      this.proc?.stdin.write(`${JSON.stringify(obj)}\n`);
    } catch {
      // Settled by the request timeout or the exit handler.
    }
  }

  private failAll(message: string): void {
    for (const [id, p] of this.pending) {
      clearTimeout(p.timer);
      p.resolve(err({ code: "exited", message }));
      this.pending.delete(id);
    }
  }

  private onData(chunk: string): void {
    this.buffer += chunk;
    if (this.buffer.length > MAX_LINE_CHARS && !this.buffer.includes("\n")) {
      this.buffer = ""; // an unbounded line is dropped rather than buffered
      return;
    }
    let nl = this.buffer.indexOf("\n");
    while (nl !== -1) {
      const line = this.buffer.slice(0, nl);
      this.buffer = this.buffer.slice(nl + 1);
      this.onLine(line);
      nl = this.buffer.indexOf("\n");
    }
  }

  private onLine(line: string): void {
    if (line.trim().length === 0) {
      return;
    }
    let msg: unknown;
    try {
      msg = JSON.parse(line);
    } catch {
      return;
    }
    if (!isRecord(msg)) {
      return;
    }
    if (typeof msg["call"] === "string") {
      void this.answerCall(msg["call"], String(msg["method"] ?? ""), isRecord(msg["params"]) ? msg["params"] : {});
      return;
    }
    const id = typeof msg["id"] === "number" ? msg["id"] : -1;
    const p = this.pending.get(id);
    if (p === undefined) {
      return;
    }
    this.pending.delete(id);
    clearTimeout(p.timer);
    if (msg["ok"] === true) {
      p.resolve(ok(msg["result"]));
      return;
    }
    const e = isRecord(msg["error"]) ? msg["error"] : {};
    p.resolve(err({ code: "remote", remoteCode: String(e["code"] ?? "error"), message: String(e["message"] ?? "") }));
  }

  private async answerCall(callID: string, method: string, params: Record<string, unknown>): Promise<void> {
    try {
      const result = await this.onReverse(method, params);
      this.write({ reply: callID, ok: true, result });
    } catch (cause: unknown) {
      const message = cause instanceof Error ? cause.message : String(cause);
      this.write({ reply: callID, ok: false, error: { code: "plugin_error", message: message.slice(0, 500) } });
    }
  }
}

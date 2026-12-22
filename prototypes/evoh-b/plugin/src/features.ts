/**
 * EvoH daily and executor-side features for the OpenCode v2.4.4 server plugin (full-p-plan §3, §6, §7).
 *
 * @remarks
 * The plugin is a thin deterministic edge; Python (the sidecar) owns state, retrieval, redaction and
 * capture. Per session:
 * - `stock` sessions get nothing: evoh tools are removed from every request and no sidecar call is
 *   made on the model path (property P6).
 * - Sessions whose profile includes views/memory/rlm get system blocks from `session.render` and only
 *   the evoh tools their profile allows.
 * - Capture-enabled sessions forward shell/edit tool results to the sidecar and are captured after
 *   `idleMinutes` without activity, or when the plugin unloads (only sessions with a pending capture or
 *   activity since their last capture, newest first).
 * - Sessions with C11 programs also forward shell results (their saved outputs are program inputs), with or without
 *   hooks; in sessions with C11 hooks (`hookTriggers`, controlled runs only) a failed test or
 *   build command runs its hook (`session.hooks`) before the next model request, and the idle hook runs the
 *   finish hook before the session goes idle. The hook result reaches the model as part of the per-turn block
 *   after the history.
 * - The sidecar client sends `hello` (protocol `PLUGIN_PROTOCOL`) to every new sidecar process first; a
 *   mismatch on either side refuses the features visibly and is counted (`protocolRefusals`).
 *
 * Failure behaviour: observability fails open (errors are swallowed and counted), executor-facing
 * features fail visibly (the omission is recorded in the session card), capture fails closed in the
 * sidecar. No hook ever throws.
 *
 * Ownership: one instance per plugin instance; all state is single-owner, mutated from hook callbacks
 * on the plugin's event loop.
 */
import { execFile } from "node:child_process";
import { randomUUID } from "node:crypto";
import type { Plugin } from "@opencode/plugin";
import { SidecarClient, type ReverseHandler, type SpawnFn } from "./sidecar.js";
import type { GatewayState } from "./state.js";
import { PAYLOAD_SENTINEL_PREFIX, parseOutputLimit, parsePayloadId, type ExactInputMessage } from "./types.js";

export const VERB_TOOLS = ["evoh_track", "evoh_commit", "evoh_recall", "evoh_note"] as const;
export const RLM_TOOL = "evoh_rlm_query";
export const PROGRAM_TOOL = "evoh_program";
export const DISPATCH_DRAFT_TOOL = "evoh_dispatch_draft";
export const EVOH_TOOLS: readonly string[] = [DISPATCH_DRAFT_TOOL, ...VERB_TOOLS, RLM_TOOL, PROGRAM_TOOL];

/**
 * Plugin options a controlled run may force on the sidecar (`--forced-json`); see `core/sidecar.py`.
 * `exec_readonly` keeps the experience store untouched (exposures stay in the session record);
 * `c12: false` is the C12 off switch. `subcall_envelope` (an object) is the run's executor-side
 * sub-call budget, reserved by the stream before the run; the `*_model` keys are the models the
 * stream resolved for sidecar sub-calls (`provider/model#variant`). `exec_lesson_inclusion` (an object
 * `{seed, p}`) randomizes which retrieved executor lessons are shown (P5). `program_locality`
 * (`bounded` | `unbounded`) is the C11 locality ablation (LID-5). `c11_hooks: false` disables the harness-driven C11
 * program hooks of a run (programs stay listed: the `h0p-nohooks` arm); `c10_active: true` (set by the launcher when C10
 * runs with the tree's frozen policy) lets the finish hook run; `c11_hooks_sha256` (the digest of the validated tree's
 * hooks policy), `run_wall_s` (each episode's wall time, bounding hook runs) and `baseline_failing_tests` (the start
 * state's failing visible tests: the triage hook shows only new failures) are set by the launcher. Values are
 * forwarded unchanged.
 */
export const FORCED_SETTING_KEYS = [
  "profile",
  "arm",
  "capture",
  "persist",
  "rlm_cap_usd",
  "state_placement",
  "codemode_sources",
  "programs",
  "seed_programs",
  "program_cap_usd",
  "program_locality",
  "c11_hooks",
  "c10_active",
  "c11_hooks_sha256",
  "run_wall_s",
  "baseline_failing_tests",
  "exec_readonly",
  "exec_lesson_inclusion",
  "c12",
  "subcall_envelope",
  "program_sub_model",
  "rlm_root_model",
  "rlm_sub_model",
  "distill_model",
] as const;

const MAX_SESSIONS = 256;
const MAX_EVENTS_PER_SESSION = 400;
const MAX_OBSERVE_OUTPUT_CHARS = 64_000;
const MAX_EVENT_PREVIEW_CHARS = 2_000;
const MAX_ROLE_SESSIONS = 16;
/** Tool calls whose start time is kept until their result arrives (oldest dropped first). */
const MAX_TOOL_STARTS = 1_024;
const RENDER_TIMEOUT_MS = 2_000;
const CAPTURE_TIMEOUT_MS = 60_000;
const VERB_TIMEOUT_MS = 10_000;
const RLM_TIMEOUT_MS = 15 * 60_000;
/**
 * A hook runs one program per invocation, each bounded by the kernel's hook wall bound (core/c11_hooks.py
 * `HOOK_MAX_WALL_S`, 120 s, and the episode's remaining wall time); a finish request runs at most 2 (its
 * `max_per_run` bound), plus loading. This wait is only the plugin's dead-man bound.
 */
const HOOK_TIMEOUT_MS = 2 * (120 + 60) * 1_000;
/** Kernel-defined C11 hook triggers the plugin drives (core/c11_hooks.py). */
const TRIGGER_TEST_FAILED = "test_command_failed";
const TRIGGER_FINISH = "finish_requested";
const DISPOSE_CAPTURE_LIMIT = 10;
const DEGRADED_MS = 60_000;
const OBSERVED_TOOLS: ReadonlySet<string> = new Set(["shell", "bash", "edit", "write", "patch", "multiedit", "apply_patch"]);
/** Tool input fields kept on an event record (the sidecar keeps the same set). */
const EVENT_INPUT_KEYS = ["command", "path", "filePath", "file_path", "workdir", "patchText"] as const;
/** Operator workflows after which the sidecar's harness (and so session tools) may differ. */
const RELOADING_ACTIONS: ReadonlySet<string> = new Set(["harness.reload", "recommend.select", "recommend.rollback"]);

/** Sidecar protocol this plugin speaks; both sides refuse any other version (core/sidecar.py PROTOCOL_VERSION). */
export const PLUGIN_PROTOCOL = 3;
export const PLUGIN_VERSION = "evoh-plugin-0.8";
/** The first line this plugin sends to every new sidecar process. */
export const HELLO_PARAMS: Readonly<Record<string, unknown>> = {
  protocol: PLUGIN_PROTOCOL,
  plugin: PLUGIN_VERSION,
  capabilities: ["event_ids", "event_times", "harness_generation"],
};

/** Options for the feature layer, parsed from plugin options at the trust boundary. */
export interface FeatureOptions {
  readonly evohCommand: string;
  readonly directory: string;
  readonly dataRoot: string | undefined;
  readonly forced: Readonly<Record<string, unknown>> | undefined;
  readonly execStore: string | undefined;
  readonly execScope: string | undefined;
  readonly execSnapshot: string | undefined;
  readonly policies: string | undefined;
  readonly secretPath: string | undefined;
  readonly idleMinutesOverride: number | undefined;
  readonly compaction: "default" | "state";
}

interface SessionCache {
  profile: string;
  tools: ReadonlySet<string>;
  capture: boolean;
  features: Readonly<Record<string, boolean>>;
  turns: number;
  events: ToolEventRecord[];
  idleTimer: ReturnType<typeof setTimeout> | undefined;
  pendingCapture: boolean;
  captures: number;
  omissions: string[];
  /** Last real activity (prompt, render, tool, verb), ms epoch; 0 when none in this process. */
  activityAt: number;
  /** Last stored capture, ms epoch; 0 when none in this process. */
  capturedAt: number;
  /** The sidecar harness generation these settings came from (re-opened when it changes). */
  generation: number;
  /** C11 hook triggers active for this session (`hookTriggers` of `session.open`; empty: no hooks). */
  hookTriggers: ReadonlySet<string>;
}

/** One tool call as kept for capture (the sidecar's observed copy is authoritative; this is the cache). */
export interface ToolEventRecord {
  readonly event_id: string;
  readonly tool: string;
  readonly status: string;
  readonly input: unknown;
  readonly output_preview: string;
  readonly verification: readonly Record<string, unknown>[];
  readonly verification_status: string;
  readonly verification_summary: string;
  readonly output_tail: string;
  readonly at: number;
}

/** Counters reported by the health RPC. */
export interface FeatureHealth {
  readonly sessions: number;
  readonly renders: number;
  /** Renders of model-visible sessions that did not happen or failed (refused protocol, degraded, error). */
  readonly renderFailures: number;
  readonly observeFailures: number;
  readonly captures: number;
  readonly captureFailures: number;
  readonly sidecarDisabled: boolean;
  readonly sidecarStderr: string;
  readonly renderLatencyMsP50: number;
  readonly dailyProtocolError: string;
  /** Feature calls refused because the sidecar protocol was not (yet) negotiated; qualification requires 0. */
  readonly protocolRefusals: number;
  readonly protocolState: "unknown" | "ok" | "mismatch";
  /** `session.hooks` calls (C11 hooks) and the ones that failed or timed out. */
  readonly hookRuns: number;
  readonly hookFailures: number;
}

/**
 * The handshake verdict for a `hello` reply.
 *
 * @returns Undefined when the sidecar speaks this plugin's protocol and accepted it, else the reason to show.
 */
export function helloVerdict(value: unknown): string | undefined {
  if (!isRecord(value)) return "The EvoH sidecar sent no handshake reply; update the plugin and the Python core together.";
  const protocol = value["protocol"];
  if (protocol !== PLUGIN_PROTOCOL) {
    return `EvoH sidecar protocol ${String(protocol ?? "unknown")} does not match plugin protocol ${String(PLUGIN_PROTOCOL)}; update the plugin and the Python core together.`;
  }
  if (value["pluginAccepted"] !== true) {
    return typeof value["pluginError"] === "string" ? value["pluginError"] : "The EvoH sidecar refused this plugin's protocol.";
  }
  return undefined;
}

/**
 * A tool call's own start/end times when OpenCode reports them on the result (`metadata.time`, or the nested
 * shell `metadata.metadata.time`; ms epoch). Values outside a plausible epoch range are ignored.
 */
export function toolTimes(result: unknown): { start?: number; end?: number } {
  const meta = isRecord(result) && isRecord(result["metadata"]) ? result["metadata"] : undefined;
  const inner = meta !== undefined && isRecord(meta["metadata"]) ? meta["metadata"] : undefined;
  const time = [meta?.["time"], inner?.["time"]].find(isRecord);
  const pick = (v: unknown): number | undefined => (typeof v === "number" && Number.isFinite(v) && v > 1e12 ? v : undefined);
  const start = pick(time?.["start"]);
  const end = pick(time?.["end"]);
  return { ...(start !== undefined ? { start } : {}), ...(end !== undefined ? { end } : {}) };
}

/**
 * Files OpenCode saved a truncated tool result to (`…; full output saved to <path>]`), read from the full
 * result before it is bounded; the sidecar lets this session's rlm_query read only these saved outputs.
 */
export function savedOutputPaths(text: string): string[] {
  const out: string[] = [];
  for (const m of text.matchAll(/full output saved to ([^\n\]]+)\]/g)) {
    const path = (m[1] ?? "").trim();
    if (path.startsWith("/") && !out.includes(path) && out.length < 16) out.push(path);
  }
  return out;
}

/** The tool input fields a capture needs (paths and commands), bounded; other inputs as a bounded preview. */
export function eventInput(input: unknown): unknown {
  if (!isRecord(input)) return boundJson(input, MAX_EVENT_PREVIEW_CHARS);
  const picked: Record<string, unknown> = {};
  for (const key of EVENT_INPUT_KEYS) {
    const v = input[key];
    if (typeof v === "string") picked[key] = v.slice(0, MAX_EVENT_PREVIEW_CHARS);
  }
  return Object.keys(picked).length > 0 ? picked : boundJson(input, MAX_EVENT_PREVIEW_CHARS);
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/**
 * Keep the head and tail of long text (the middle of build output is rarely decisive).
 *
 * @param text - Any text.
 * @param maxChars - Positive bound.
 * @returns `text` when within the bound, else head + marker + tail of total length <= maxChars + 40.
 */
export function boundText(text: string, maxChars: number): string {
  if (text.length <= maxChars) {
    return text;
  }
  const half = Math.floor(maxChars / 2);
  return `${text.slice(0, half)}\n...[${String(text.length - maxChars)} chars omitted]...\n${text.slice(-half)}`;
}

/**
 * A JSON value small enough to keep, else a bounded preview of its serialization.
 *
 * @returns `value` when its JSON form is within `maxChars`, else `{ truncated: true, preview }`.
 */
export function boundJson(value: unknown, maxChars: number): unknown {
  const text = JSON.stringify(value ?? null) ?? "null";
  return text.length <= maxChars ? (value ?? null) : { truncated: true, preview: text.slice(0, maxChars) };
}

/** The mutable parts of a `context` hook event that the feature layer touches. */
export interface ContextEventLike {
  readonly sessionID: unknown;
  system: unknown[];
  messages: unknown[];
  tools: Record<string, unknown>;
}

const STATE_PREAMBLE = "EvoH harness state for this turn (refreshed automatically each turn; not a user request).";

/**
 * Per-turn executor state as one message after the conversation history. Hook edits are not persisted, so
 * the next request repeats the same system prompt and history and only this tail changes, which keeps the
 * prompt prefix cacheable. A system-role message is sent in place as an operator update: a developer
 * message on OpenAI Responses routes, a `<system-update>` user text on routes without in-place updates.
 */
export function stateMessage(blocks: readonly string[]): Record<string, unknown> {
  return { role: "system", content: [{ type: "text", text: `${STATE_PREAMBLE}\n\n${blocks.join("\n\n")}` }] };
}

/**
 * Parse `provider/model#variant` into an OpenCode model reference.
 *
 * @returns The reference, or undefined when the string has no `provider/` prefix.
 */
export function parseModelRef(raw: string): { providerID: string; id: string; variant?: string } | undefined {
  const [main, variant] = raw.split("#", 2);
  const slash = (main ?? "").indexOf("/");
  if (main === undefined || slash <= 0 || slash === main.length - 1) {
    return undefined;
  }
  const ref = { providerID: main.slice(0, slash), id: main.slice(slash + 1) };
  return variant !== undefined && variant.length > 0 ? { ...ref, variant } : ref;
}

/** Text of a tool result (`content` string or text parts, else `output`). */
export function toolResultText(result: unknown): string {
  if (!isRecord(result)) {
    return "";
  }
  const content = result["content"];
  if (typeof content === "string") {
    return content;
  }
  if (Array.isArray(content)) {
    const parts: string[] = [];
    for (const part of content) {
      if (isRecord(part) && part["type"] === "text" && typeof part["text"] === "string") {
        parts.push(part["text"]);
      }
    }
    if (parts.length > 0) {
      return parts.join("\n");
    }
  }
  const output = result["output"];
  return typeof output === "string" ? output : output === undefined ? "" : JSON.stringify(output);
}

/** Text of the first user message of a request (used as the retrieval query). */
export function firstUserText(messages: readonly unknown[]): string {
  for (const msg of messages) {
    if (!isRecord(msg) || msg["role"] !== "user") {
      continue;
    }
    const content = msg["content"];
    if (typeof content === "string") {
      return content.slice(0, 4_000);
    }
    if (Array.isArray(content)) {
      for (const part of content) {
        if (isRecord(part) && part["type"] === "text" && typeof part["text"] === "string") {
          return part["text"].slice(0, 4_000);
        }
      }
    }
  }
  return "";
}

/** Per-call input composition (C12 telemetry): character counts by part, never content. */
export function composition(system: readonly unknown[], messages: readonly unknown[], tools: Record<string, unknown>): Record<string, number> {
  let systemChars = 0;
  for (const part of system) {
    if (isRecord(part) && typeof part["text"] === "string") {
      systemChars += part["text"].length;
    }
  }
  const byRole: Record<string, number> = { user: 0, assistant: 0, tool: 0, system: 0 };
  for (const msg of messages) {
    if (!isRecord(msg)) {
      continue;
    }
    const role = typeof msg["role"] === "string" ? msg["role"] : "other";
    byRole[role] = (byRole[role] ?? 0) + JSON.stringify(msg["content"] ?? "").length;
  }
  return {
    systemChars,
    userChars: byRole["user"] ?? 0,
    assistantChars: byRole["assistant"] ?? 0,
    toolResultChars: byRole["tool"] ?? 0,
    toolSchemaChars: JSON.stringify(tools).length,
    toolCount: Object.keys(tools).length,
    messageCount: messages.length,
  };
}

/** Compact, capture-ready form of stored session messages (text and tool calls only). */
export function compactMessages(infos: readonly unknown[]): Record<string, unknown>[] {
  const out: Record<string, unknown>[] = [];
  for (const info of infos) {
    if (!isRecord(info)) {
      continue;
    }
    const type = String(info["type"] ?? "");
    if (type === "user") {
      out.push({ role: "user", text: String(info["text"] ?? ""), time: info["time"] });
    } else if (type === "assistant") {
      const texts: string[] = [];
      const tools: Record<string, unknown>[] = [];
      for (const part of Array.isArray(info["content"]) ? info["content"] : []) {
        if (!isRecord(part)) continue;
        if (part["type"] === "text" && typeof part["text"] === "string") texts.push(part["text"]);
        if (part["type"] === "tool") tools.push({ name: part["name"], id: part["id"] });
      }
      out.push({ role: "assistant", text: texts.join("\n"), time: info["time"], tools, cost: info["cost"], tokens: info["tokens"], finish: info["finish"] });
    } else if (type.length > 0) {
      out.push({ role: type });
    }
  }
  return out;
}

/** Feature layer state machine; see the module docs. */
export class EvohFeatures {
  private readonly sidecar: SidecarClient;
  private readonly sessions = new Map<string, SessionCache>();
  private readonly roleSessions = new Map<string, string>();
  private readonly ownSessions = new Set<string>();
  private readonly latencies: number[] = [];
  /** `sessionID:callID` → start time (ms epoch), from `tool.execute.before`. */
  private readonly toolStarts = new Map<string, number>();
  private renders = 0;
  private renderFailures = 0;
  private observeFailures = 0;
  private captureCount = 0;
  private captureFailures = 0;
  private hookRuns = 0;
  private hookFailures = 0;
  private idleMinutes = 30;
  private degradedUntil = 0;
  private protocolMismatch = false;
  private protocolOk = false;
  private protocolRefusals = 0;
  private dailyProtocolError = "";
  private disposing = false;
  /** The sidecar's last reported harness generation, and this plugin's count of changes to it. */
  private harnessGeneration: number | undefined;
  private settingsGeneration = 0;

  public constructor(
    private readonly ctx: Plugin.Context,
    private readonly gw: GatewayState,
    private readonly opts: FeatureOptions,
    spawnFn?: SpawnFn,
  ) {
    const args = ["sidecar", "--directory", opts.directory];
    if (opts.dataRoot !== undefined) args.push("--data-root", opts.dataRoot);
    if (opts.forced !== undefined) args.push("--forced-json", JSON.stringify(opts.forced));
    if (opts.execStore !== undefined) args.push("--exec-store", opts.execStore);
    if (opts.execScope !== undefined) args.push("--exec-scope", opts.execScope);
    if (opts.execSnapshot !== undefined) args.push("--exec-snapshot", opts.execSnapshot);
    if (opts.policies !== undefined) args.push("--policies", opts.policies);
    if (opts.secretPath !== undefined) args.push("--secret-path", opts.secretPath);
    const reverse: ReverseHandler = async (method, params) => await this.onReverse(method, params);
    this.sidecar = new SidecarClient(opts.evohCommand, args, reverse, spawnFn, { hello: HELLO_PARAMS });
    if (opts.idleMinutesOverride !== undefined) this.idleMinutes = opts.idleMinutesOverride;
  }

  /** True for sessions evoh created itself (role sessions); every hook ignores them. */
  public isOwnSession(sessionID: string): boolean {
    return this.ownSessions.has(sessionID);
  }

  /** True in controlled (stream) runs: forced settings pin the profile and the recorded tool descriptions. */
  public isControlled(): boolean {
    return this.opts.forced !== undefined;
  }

  /** Health counters for the RPC. */
  public health(): FeatureHealth {
    const sorted = [...this.latencies].sort((a, b) => a - b);
    return {
      sessions: this.sessions.size,
      renders: this.renders,
      renderFailures: this.renderFailures,
      observeFailures: this.observeFailures,
      captures: this.captureCount,
      captureFailures: this.captureFailures,
      sidecarDisabled: this.sidecar.isDisabled(),
      sidecarStderr: this.sidecar.stderr().slice(-1_000),
      renderLatencyMsP50: sorted.length > 0 ? (sorted[Math.floor(sorted.length / 2)] ?? 0) : 0,
      dailyProtocolError: this.dailyProtocolError,
      protocolRefusals: this.protocolRefusals,
      protocolState: this.protocolMismatch ? "mismatch" : this.protocolOk ? "ok" : "unknown",
      hookRuns: this.hookRuns,
      hookFailures: this.hookFailures,
    };
  }

  /** Session cache entry, opening the session with the sidecar on first use and after a harness reload. */
  public async session(sessionID: string): Promise<SessionCache | undefined> {
    const known = this.sessions.get(sessionID);
    const degraded = Date.now() < this.degradedUntil;
    if (known !== undefined && (known.generation === this.settingsGeneration || degraded)) {
      return known;
    }
    if (degraded) {
      return undefined;
    }
    const headCommit = this.opts.forced === undefined ? await gitHead(this.opts.directory) : undefined;
    const res = await this.sidecar.request("session.open", { sessionID, ...(headCommit ? { headCommit } : {}) }, RENDER_TIMEOUT_MS);
    if (!res.ok || !isRecord(res.value)) {
      this.noteFailure(res.ok ? undefined : res.error.code);
      return known;
    }
    this.noteGeneration(res.value);
    this.remember(sessionID, res.value);
    return this.sessions.get(sessionID);
  }

  /**
   * Two-way protocol negotiation (H8, P2-M3). The sidecar client sends `hello` as the first line to every new
   * sidecar process; only a successful reply or an explicit version mismatch is remembered. A timeout or exit
   * opens the degraded window and the handshake is retried after it. While the protocol is not agreed, views,
   * learning and operator workflows are refused visibly (counted in `protocolRefusals`), never run half-way.
   */
  private async ensureDailyProtocol(): Promise<boolean> {
    if (this.protocolMismatch || Date.now() < this.degradedUntil) {
      this.protocolRefusals += 1;
      if (this.dailyProtocolError.length === 0) this.dailyProtocolError = "EvoH sidecar degraded; retrying shortly.";
      return false;
    }
    const res = await this.sidecar.handshake(RENDER_TIMEOUT_MS);
    if (!res.ok) {
      this.protocolOk = false;
      this.protocolRefusals += 1;
      if (res.error.code === "starting") {
        this.dailyProtocolError = "EvoH sidecar is starting; features resume on the next call.";
        return false;
      }
      this.noteFailure(res.error.code === "remote" ? "unavailable" : res.error.code);
      this.dailyProtocolError = `EvoH sidecar handshake failed (${res.error.message.slice(0, 200)}); retrying in ${String(DEGRADED_MS / 1000)} s.`;
      return false;
    }
    const verdict = helloVerdict(res.value);
    if (verdict !== undefined) {
      this.protocolMismatch = true;
      this.protocolOk = false;
      this.protocolRefusals += 1;
      this.dailyProtocolError = verdict;
      return false;
    }
    this.protocolOk = true;
    this.dailyProtocolError = "";
    if (isRecord(res.value)) this.noteGeneration(res.value);
    return true;
  }

  /** Circuit breaker: a hung or dead sidecar must not cost every model call a full timeout. */
  private noteFailure(code: string | undefined): void {
    if (code === "timeout" || code === "exited" || code === "unavailable" || code === "busy") {
      this.degradedUntil = Date.now() + DEGRADED_MS;
    }
  }

  /** A changed sidecar harness generation (a reload, or a new sidecar process) re-opens cached sessions. */
  private noteGeneration(reply: Record<string, unknown>): void {
    const generation = reply["harnessGeneration"];
    if (typeof generation !== "number") return;
    if (this.harnessGeneration !== undefined && generation !== this.harnessGeneration) this.settingsGeneration += 1;
    this.harnessGeneration = generation;
  }

  private remember(sessionID: string, settings: Record<string, unknown>): void {
    if (!this.sessions.has(sessionID) && this.sessions.size >= MAX_SESSIONS) {
      const oldest = this.sessions.keys().next().value;
      if (oldest !== undefined) this.sessions.delete(oldest);
    }
    const prior = this.sessions.get(sessionID);
    const tools = Array.isArray(settings["tools"]) ? settings["tools"].filter((t): t is string => typeof t === "string") : [];
    const features = isRecord(settings["features"]) ? settings["features"] : {};
    const triggers = settings["hookTriggers"];
    this.sessions.set(sessionID, {
      profile: String(settings["profile"] ?? "stock"),
      tools: new Set(tools),
      capture: settings["capture"] === true,
      features: Object.fromEntries(Object.entries(features).map(([k, v]) => [k, v === true])),
      turns: prior?.turns ?? 0,
      events: prior?.events ?? [],
      idleTimer: prior?.idleTimer,
      pendingCapture: prior?.pendingCapture ?? false,
      captures: prior?.captures ?? 0,
      omissions: prior?.omissions ?? [],
      activityAt: prior?.activityAt ?? 0,
      capturedAt: prior?.capturedAt ?? 0,
      generation: this.settingsGeneration,
      // Only `session.open` reports the triggers; other settings replies (e.g. `session.set`) keep them.
      hookTriggers: Array.isArray(triggers)
        ? new Set(triggers.filter((t): t is string => typeof t === "string"))
        : (prior?.hookTriggers ?? new Set<string>()),
    });
  }

  private isModelVisible(s: SessionCache): boolean {
    return (
      s.features["memory"] === true ||
      s.features["views"] === true ||
      s.features["rlm"] === true ||
      s.features["programs"] === true
    );
  }

  /** `context` hook body: remove disallowed evoh tools and append this session's evoh blocks. */
  public async onContext(event: ContextEventLike): Promise<void> {
    const sid = String(event.sessionID);
    if (this.ownSessions.has(sid)) {
      return;
    }
    const s = await this.session(sid);
    const allowed = s?.tools ?? new Set<string>();
    // Held back, not lost: the render reply carries the session's current tools (P2-M4: after a reload).
    const held: Record<string, unknown> = {};
    for (const name of EVOH_TOOLS) {
      if (!allowed.has(name) && name in event.tools) {
        held[name] = event.tools[name];
        delete event.tools[name];
      }
    }
    if (s === undefined) {
      return;
    }
    this.markActive(sid, s);
    if (!this.isModelVisible(s)) {
      return;
    }
    if (!(await this.ensureDailyProtocol())) {
      for (const name of EVOH_TOOLS) delete event.tools[name];
      this.renderFailures += 1;
      this.omit(s, this.dailyProtocolError);
      return;
    }
    s.turns += 1;
    if (Date.now() < this.degradedUntil) {
      this.renderFailures += 1;
      this.omit(s, `render turn ${String(s.turns)}: sidecar degraded`);
      return;
    }
    const t0 = Date.now();
    const res = await this.sidecar.request(
      "session.render",
      { sessionID: sid, turn: s.turns, firstUserText: s.turns === 1 ? firstUserText(event.messages) : "", composition: composition(event.system, event.messages, event.tools) },
      RENDER_TIMEOUT_MS,
    );
    this.renders += 1;
    this.latencies.push(Date.now() - t0);
    if (this.latencies.length > 512) this.latencies.shift();
    if (!res.ok || !isRecord(res.value) || !Array.isArray(res.value["blocks"])) {
      this.renderFailures += 1;
      this.noteFailure(res.ok ? undefined : res.error.code);
      this.omit(s, `render turn ${String(s.turns)}: ${res.ok ? "bad reply" : res.error.message}`);
      return;
    }
    this.noteGeneration(res.value);
    const current = res.value["tools"];
    if (Array.isArray(current)) {
      s.tools = new Set(current.filter((t): t is string => typeof t === "string"));
      for (const name of EVOH_TOOLS) {
        if (!s.tools.has(name)) delete event.tools[name];
        else if (!(name in event.tools) && held[name] !== undefined) event.tools[name] = held[name];
      }
    }
    // Blocks without a placement (older sidecars) go to the system prompt, as before.
    const tail: string[] = [];
    for (const block of res.value["blocks"]) {
      if (!isRecord(block) || typeof block["text"] !== "string" || block["text"].length === 0) {
        continue;
      }
      if (block["placement"] === "tail") {
        tail.push(block["text"]);
      } else {
        event.system.push({ type: "text", text: block["text"] });
      }
    }
    if (tail.length > 0) {
      event.messages.push(stateMessage(tail));
    }
  }

  private omit(s: SessionCache, note: string): void {
    if (s.omissions.length < 50) s.omissions.push(note.slice(0, 200));
  }

  /** `tool.execute.before` hook body: remember when the call started (S1: test reports written during it count). */
  public onToolBefore(sessionID: string, callID: string): void {
    if (this.ownSessions.has(sessionID)) {
      return;
    }
    const key = `${sessionID}:${callID}`;
    this.toolStarts.delete(key);
    this.toolStarts.set(key, Date.now());
    while (this.toolStarts.size > MAX_TOOL_STARTS) {
      const oldest = this.toolStarts.keys().next().value;
      if (oldest === undefined) break;
      this.toolStarts.delete(oldest);
    }
  }

  /** `tool.execute.after` hook body: forward shell/edit results to the sidecar and buffer for capture. */
  public async onToolAfter(sessionID: string, tool: string, status: string, input: unknown, result: unknown, callID: string): Promise<void> {
    const endedAt = Date.now();
    const key = `${sessionID}:${callID}`;
    const before = this.toolStarts.get(key);
    this.toolStarts.delete(key);
    if (this.ownSessions.has(sessionID)) {
      return;
    }
    const s = this.sessions.get(sessionID) ?? (await this.session(sessionID));
    // Observed: capture sessions, views sessions, and every session with C11 programs (its saved outputs are inputs
    // its programs may read, with or without hooks, so `h0p` and `h0p-nohooks` differ only in the hooks).
    if (s === undefined || (!s.capture && s.features["views"] !== true && s.features["programs"] !== true
        && !s.tools.has(PROGRAM_TOOL) && !s.hookTriggers.has(TRIGGER_TEST_FAILED))) {
      return;
    }
    this.markActive(sessionID, s);
    const name = tool.split(".").pop() ?? tool;
    const text = toolResultText(result);
    let verification: Record<string, unknown>[] = [];
    const eventID = `ev:${sessionID}:${callID}`;
    const at = Date.now();
    if (OBSERVED_TOOLS.has(name)) {
      if (!(await this.ensureDailyProtocol())) {
        this.omit(s, this.dailyProtocolError);
        this.observeFailures += 1;
        return;
      }
      const metadata = isRecord(result) && isRecord(result["metadata"]) ? result["metadata"] : {};
      const saved = savedOutputPaths(text);
      // The tool's own times when OpenCode reports them, else the before/after hook times (ms epoch).
      const times = toolTimes(result);
      const startedAt = times.start ?? before;
      const res = await this.sidecar.request(
        "session.observe",
        { sessionID, eventID, at, tool: name, status, input: isRecord(input) ? input : {}, output: boundText(text, MAX_OBSERVE_OUTPUT_CHARS), metadata,
          ...(startedAt !== undefined ? { startedAt } : {}), endedAt: times.end ?? endedAt,
          ...(saved.length > 0 ? { savedOutputs: saved } : {}) },
        RENDER_TIMEOUT_MS,
      );
      if (res.ok && isRecord(res.value) && Array.isArray(res.value["verification"])) {
        verification = res.value["verification"].filter(isRecord);
        this.noteGeneration(res.value);
        // A failed test or build command queued a C11 hook: run it before the next model request sees the result.
        const pending = res.value["hooksPending"];
        if (typeof pending === "number" && pending > 0) {
          await this.runHooks(sessionID, s, "observed");
        }
      } else if (!res.ok) {
        this.observeFailures += 1;
        this.noteFailure(res.error.code);
      }
    }
    if (s.capture) {
      s.events.push({
        event_id: eventID,
        tool: name,
        status,
        input: eventInput(input),
        output_preview: boundText(text, MAX_EVENT_PREVIEW_CHARS),
        verification,
        verification_status: verification.some((v) => v["status"] === "failed") ? "failed" : verification.length > 0 && verification.every((v) => v["status"] === "passed") ? "passed" : "inconclusive",
        verification_summary: verification.map((v) => `${String(v["kind"])}: ${String(v["status"])} ${String(v["summary"] ?? "")}`).join("; "),
        output_tail: text.slice(-MAX_EVENT_PREVIEW_CHARS),
        at,
      });
      if (s.events.length > MAX_EVENTS_PER_SESSION) s.events.shift();
    }
  }

  /**
   * Run this session's C11 hooks in the sidecar (`session.hooks`) and wait for them, so their verified result is in
   * the next model request: queued test-failure triggers (`observed`), or the finish trigger (`finish_requested`,
   * from the idle hook, before the session goes idle and so before a runner's C10 decision). A failure or timeout
   * is counted, never thrown, and never opens the degraded window (a long hook is not a dead sidecar).
   */
  private async runHooks(sessionID: string, s: SessionCache, event: "observed" | "finish_requested"): Promise<void> {
    if (!(await this.ensureDailyProtocol())) {
      this.omit(s, this.dailyProtocolError);
      return;
    }
    this.hookRuns += 1;
    const res = await this.sidecar.request("session.hooks", { sessionID, event }, HOOK_TIMEOUT_MS);
    if (!res.ok) {
      this.hookFailures += 1;
      this.omit(s, `c11 hooks (${event}): ${res.error.message}`);
      if (res.error.code !== "timeout") this.noteFailure(res.error.code);
      return;
    }
    if (isRecord(res.value)) this.noteGeneration(res.value);
  }

  /** Any activity cancels a pending idle capture; the next idle restarts the clock. An empty `sessionID`
   * only clears the clock (capture bookkeeping), it is not activity. */
  public markActive(sessionID: string, s?: SessionCache): void {
    const cache = s ?? this.sessions.get(sessionID);
    if (cache?.idleTimer !== undefined) {
      clearTimeout(cache.idleTimer);
      cache.idleTimer = undefined;
    }
    if (sessionID && cache !== undefined) cache.activityAt = Date.now();
    // Visible profiles persist activity through render/observe/verbs already. Observe-only sessions
    // need this heartbeat so resumed work invalidates a queued quiet capture too.
    if (sessionID && cache !== undefined && cache.capture && !this.isModelVisible(cache) && !this.disposing) {
      void this.sidecar.request("session.activity", { sessionID, active: true }, RENDER_TIMEOUT_MS);
    }
  }

  /**
   * `experimental.idle` hook body: OpenCode runs it when the session finished its model work, just before the session
   * goes idle. A session with a C11 `finish_requested` hook runs it here first (awaited, so it completes before
   * the session is idle); then the idle-capture clock starts for capture-enabled sessions.
   */
  public async onIdle(sessionID: string): Promise<void> {
    if (this.ownSessions.has(sessionID)) {
      return;
    }
    const s = await this.session(sessionID);
    if (s === undefined) {
      return;
    }
    if (s.hookTriggers.has(TRIGGER_FINISH)) {
      await this.runHooks(sessionID, s, "finish_requested");
    }
    const res = await this.sidecar.request("session.activity", { sessionID }, RENDER_TIMEOUT_MS);
    if (res.ok && isRecord(res.value) && typeof res.value["idleMinutes"] === "number" && this.opts.idleMinutesOverride === undefined) {
      this.idleMinutes = res.value["idleMinutes"];
    }
    if (!s.capture) {
      return;
    }
    if (!(await this.ensureDailyProtocol())) {
      this.omit(s, this.dailyProtocolError);
      return;
    }
    this.markActive("", s);
    s.pendingCapture = true;
    const timer = setTimeout(() => void this.capture(sessionID, "idle"), Math.max(0.01, this.idleMinutes) * 60_000);
    timer.unref?.();
    s.idleTimer = timer;
  }

  /**
   * Capture one session now (this session's messages and buffered tool events only).
   *
   * @returns The sidecar's capture result, or an error object; never throws.
   */
  public async capture(sessionID: string, reason: string): Promise<Record<string, unknown>> {
    const s = this.sessions.get(sessionID) ?? (await this.session(sessionID));
    if (s === undefined) {
      return { stored: false, reason: "sidecar unavailable" };
    }
    this.markActive("", s);
    s.pendingCapture = false;
    if (!s.capture) {
      return { stored: false, reason: "capture disabled for this session" };
    }
    if (!(await this.ensureDailyProtocol())) {
      this.omit(s, this.dailyProtocolError);
      return { stored: false, reason: this.dailyProtocolError };
    }
    let messages: Record<string, unknown>[] = [];
    let session: Record<string, unknown> = {};
    const startedAt = Date.now();
    try {
      messages = compactMessages(await this.ctx.session.context({ sessionID }));
      const info: unknown = await this.ctx.session.get({ sessionID });
      if (isRecord(info)) session = { title: info["title"], time: info["time"], directory: this.opts.directory, parentID: info["parentID"] };
    } catch (cause: unknown) {
      this.omit(s, `capture context: ${cause instanceof Error ? cause.message : String(cause)}`);
    }
    const head = await gitHead(this.opts.directory);
    const res = await this.sidecar.request(
      "session.capture",
      { sessionID, reason, messages, toolEvents: s.events, session, headCommit: head },
      CAPTURE_TIMEOUT_MS,
    );
    if (res.ok && isRecord(res.value)) {
      if (res.value["stored"] === true) {
        this.captureCount += 1;
        s.captures += 1;
        s.capturedAt = startedAt;
      }
      return res.value;
    }
    this.captureFailures += 1;
    return { stored: false, reason: res.ok ? "bad reply" : res.error.message };
  }

  /** Run one verb or rlm_query for the model; errors become tool output the model can act on. */
  /** True in controlled RQ-A2 `codemode` runs: Code Mode scripts may load workspace files (`evoh.sources`). */
  public codemodeSources(): boolean {
    return this.opts.forced?.["codemode_sources"] === true;
  }

  /**
   * Load workspace files for a Code Mode script through the sidecar (rlm_query's loader, read-only).
   *
   * @returns JSON `{files: {path: text}, omitted: [reason]}`, or an `Error: …` line.
   */
  public async loadSources(sessionID: string, sources: unknown): Promise<string> {
    if (!(await this.ensureDailyProtocol())) return `Error: ${this.dailyProtocolError}`;
    const list = Array.isArray(sources) ? sources.map((x) => String(x)) : [];
    const res = await this.sidecar.request("sources.load", { sessionID, sources: list }, RLM_TIMEOUT_MS);
    if (res.ok && isRecord(res.value)) {
      return JSON.stringify({ files: res.value["files"] ?? {}, omitted: res.value["omitted"] ?? [] });
    }
    return `Error: sources failed (${res.ok ? "bad reply" : res.error.message})`;
  }

  public async runTool(name: string, sessionID: string, args: Record<string, unknown>): Promise<string> {
    const s = await this.session(sessionID);
    if (s === undefined || !s.tools.has(name)) {
      return `Error: ${name} is not available in this session.`;
    }
    if (!(await this.ensureDailyProtocol())) return `Error: ${this.dailyProtocolError}`;
    this.markActive(sessionID, s);
    if (name === RLM_TOOL) {
      const res = await this.sidecar.request("rlm.query", { sessionID, question: args["question"], sources: args["sources"] }, RLM_TIMEOUT_MS);
      if (res.ok && isRecord(res.value)) return String(res.value["output"] ?? res.value["answer"] ?? "");
      return `Error: rlm_query failed (${res.ok ? "bad reply" : res.error.message})`;
    }
    if (name === PROGRAM_TOOL) {
      const res = await this.sidecar.request("program.run", { sessionID, name: args["name"], args: args["args"] ?? {} }, RLM_TIMEOUT_MS);
      if (res.ok && isRecord(res.value)) return String(res.value["output"] ?? "");
      return `Error: evoh_program failed (${res.ok ? "bad reply" : res.error.message})`;
    }
    const res = await this.sidecar.request("session.verb", { sessionID, name, args },
      name === DISPATCH_DRAFT_TOOL ? CAPTURE_TIMEOUT_MS : VERB_TIMEOUT_MS);
    if (res.ok && isRecord(res.value)) return String(res.value["output"] ?? "");
    return `Error: ${res.ok ? "bad reply" : res.error.message}`;
  }

  /** Operator toggles (RPC / TUI). Settings are re-read from the sidecar's reply. */
  public async setSession(sessionID: string, change: Record<string, unknown>): Promise<Record<string, unknown>> {
    const res = await this.sidecar.request("session.set", { sessionID, ...change }, RENDER_TIMEOUT_MS);
    if (!res.ok) return { ok: false, error: res.error.message };
    if (isRecord(res.value)) {
      this.noteGeneration(res.value);
      this.remember(sessionID, res.value);
    }
    return { ok: true, settings: res.value };
  }

  /** Status card and settings for the RPC / TUI. */
  public async status(sessionID: string): Promise<Record<string, unknown>> {
    const res = await this.sidecar.request("session.status", { sessionID }, CAPTURE_TIMEOUT_MS);
    const s = this.sessions.get(sessionID);
    const local = s === undefined ? {} : { omissions: s.omissions, captures: s.captures, pendingCapture: s.pendingCapture, turns: s.turns };
    if (!res.ok) return { ok: false, error: res.error.message, local, health: this.health() };
    return { ok: true, ...(isRecord(res.value) ? res.value : {}), local, health: this.health() };
  }

  /** Operator-only workflow RPC. Never call this from runTool: confirmation is not model authority. */
  public async operatorAction(action: string, args: Record<string, unknown>, sessionID?: string): Promise<Record<string, unknown>> {
    if (!(await this.ensureDailyProtocol())) return { ok: false, error: this.dailyProtocolError };
    const res = await this.sidecar.request("daily.workflow", { action, args, ...(sessionID === undefined ? {} : { sessionID }) }, RLM_TIMEOUT_MS);
    if (!res.ok) return { ok: false, error: res.error.message };
    // These reload the sidecar's harness: every cached session's tools and settings are re-read (P2-M4).
    if (RELOADING_ACTIONS.has(action)) this.settingsGeneration += 1;
    if (isRecord(res.value)) this.noteGeneration(res.value);
    return { ok: true, ...(isRecord(res.value) ? res.value : { result: res.value }) };
  }

  /** `compaction` hook body for the "state replaces history" arm (no model call). */
  public async onCompaction(sessionID: string, messages: readonly unknown[]): Promise<string | undefined> {
    if (this.opts.compaction !== "state" || this.ownSessions.has(sessionID)) {
      return undefined;
    }
    const s = await this.session(sessionID);
    if (s === undefined || s.features["views"] !== true) {
      return undefined;
    }
    const res = await this.sidecar.request("session.verb", { sessionID, name: "evoh_track", args: {} }, VERB_TIMEOUT_MS);
    if (!res.ok || !isRecord(res.value)) {
      return undefined;
    }
    return compactionCheckpoint(String(res.value["output"] ?? ""), messages);
  }

  private async onReverse(method: string, params: Record<string, unknown>): Promise<Record<string, unknown>> {
    if (method !== "generate") {
      throw new Error(`unknown reverse call ${method}`);
    }
    const model = parseModelRef(String(params["model"] ?? ""));
    if (model === undefined) {
      throw new Error(`bad model ${String(params["model"])}`);
    }
    const role = String(params["role"] ?? "role").replace(/[^a-z0-9_-]/gi, "_").slice(0, 32);
    const key = `${role}|${String(params["model"])}`;
    let sid = this.roleSessions.get(key);
    if (sid === undefined) {
      if (this.roleSessions.size >= MAX_ROLE_SESSIONS) throw new Error("too many evoh role sessions");
      const created: unknown = await this.ctx.session.create({
        title: `evoh ${role}`,
        model,
        metadata: { evoh: true, role },
        location: { directory: this.opts.directory },
        permissions: [{ action: "*", resource: "*", effect: "deny" }],
      });
      if (!isRecord(created) || typeof created["id"] !== "string") throw new Error("session.create returned no id");
      sid = created["id"];
      this.roleSessions.set(key, sid);
      this.ownSessions.add(sid);
    }
    const payloadId = parsePayloadId(`rv-${randomUUID()}`);
    if (!payloadId.ok) throw new Error("payload id");
    const system = Array.isArray(params["system"]) ? params["system"].map(String) : [];
    const messages: ExactInputMessage[] = [];
    for (const m of Array.isArray(params["messages"]) ? params["messages"] : []) {
      if (isRecord(m) && (m["role"] === "user" || m["role"] === "assistant") && typeof m["text"] === "string") {
        messages.push({ role: m["role"], text: m["text"] });
      }
    }
    // The sidecar's per-call output limit (e.g. a C11 program's `max_tokens_per_call`) reaches the provider request.
    const limit = parseOutputLimit(params["maxOutputTokens"]);
    const options: Record<string, unknown> = limit !== undefined ? { evohNoTools: true, maxOutputTokens: limit } : { evohNoTools: true };
    const reg = this.gw.registerPayload({ id: payloadId.value, sessionID: sid, system, messages, options, registeredAtMs: Date.now() });
    if (!reg.ok) throw new Error(reg.error.code);
    const out: unknown = await this.ctx.session.generate({ sessionID: sid, prompt: `${PAYLOAD_SENTINEL_PREFIX}${payloadId.value}` });
    const rec = isRecord(out) ? out : {};
    // A cost the session did not report stays unknown (null), never $0.
    return {
      text: String(rec["text"] ?? ""),
      cost: typeof rec["cost"] === "number" && Number.isFinite(rec["cost"]) && rec["cost"] >= 0 ? rec["cost"] : null,
      tokens: rec["tokens"] ?? null,
      maxOutputTokens: limit ?? null,
    };
  }

  /**
   * Sessions to capture on unload (P2-M2): capture-enabled sessions with a pending idle capture or activity
   * since their last stored capture, most recently active first, at most `limit`.
   */
  public unloadCandidates(limit = DISPOSE_CAPTURE_LIMIT): string[] {
    return [...this.sessions.entries()]
      .filter(([sid, s]) => s.capture && !this.ownSessions.has(sid) && (s.pendingCapture || s.activityAt > s.capturedAt))
      .sort(([, a], [, b]) => b.activityAt - a.activityAt)
      .slice(0, limit)
      .map(([sid]) => sid);
  }

  /** Capture sessions with unsaved work, remove role sessions, stop the sidecar. */
  public async dispose(): Promise<void> {
    this.disposing = true;
    for (const sid of this.unloadCandidates()) {
      await this.capture(sid, "unload");
    }
    for (const sid of this.roleSessions.values()) {
      try {
        await this.ctx.session.remove({ sessionID: sid });
      } catch {
        // Best effort: a leftover role session holds no user data.
      }
    }
    for (const s of this.sessions.values()) this.markActive("", s);
    this.sidecar.stop();
  }
}

/** Bounded narrative checkpoint: user constraints and recent conclusions, plus Belief and Progress. */
export function compactionCheckpoint(stateView: string, messages: readonly unknown[]): string {
  const userTexts: string[] = [];
  let lastAssistant = "";
  for (const msg of messages) {
    if (!isRecord(msg)) continue;
    const text = firstUserText([{ role: "user", content: msg["content"] }]);
    if (msg["role"] === "user" && text.length > 0) userTexts.push(text.slice(0, 1_500));
    if (msg["role"] === "assistant" && text.length > 0) lastAssistant = text.slice(0, 2_000);
  }
  const requests = boundText(userTexts.map((t, i) => `${String(i + 1)}. ${t}`).join("\n"), 6_000);
  return [
    "Checkpoint (history replaced by state).",
    "## User requests and constraints",
    requests || "(none)",
    "## Last conclusion",
    lastAssistant || "(none)",
    stateView,
  ].join("\n");
}

async function gitHead(directory: string): Promise<string | null> {
  return await new Promise((resolve) => {
    execFile("git", ["-C", directory, "rev-parse", "HEAD"], { timeout: 2_000 }, (error, stdout) => {
      resolve(error === null ? stdout.trim() : null);
    });
  });
}

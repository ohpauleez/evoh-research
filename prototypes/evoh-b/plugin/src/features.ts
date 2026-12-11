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
 *   `idleMinutes` without activity, or when the plugin unloads.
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
export const EVOH_TOOLS: readonly string[] = [...VERB_TOOLS, RLM_TOOL, PROGRAM_TOOL];

/**
 * Plugin options a controlled run may force on the sidecar (`--forced-json`); see `core/sidecar.py`.
 * `exec_readonly` keeps the experience store untouched (exposures stay in the session record);
 * `c12: false` is the C12 off switch. `subcall_envelope` (an object) is the run's executor-side
 * sub-call budget, reserved by the stream before the run; the `*_model` keys are the models the
 * stream resolved for sidecar sub-calls (`provider/model#variant`). Values are forwarded unchanged.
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
  "exec_readonly",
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
const RENDER_TIMEOUT_MS = 2_000;
const CAPTURE_TIMEOUT_MS = 60_000;
const VERB_TIMEOUT_MS = 10_000;
const RLM_TIMEOUT_MS = 15 * 60_000;
const DISPOSE_CAPTURE_LIMIT = 10;
const DEGRADED_MS = 60_000;
const OBSERVED_TOOLS: ReadonlySet<string> = new Set(["shell", "bash", "edit", "write", "patch", "multiedit", "apply_patch"]);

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
}

interface ToolEventRecord {
  readonly event_id: string;
  readonly tool: string;
  readonly status: string;
  readonly input: unknown;
  readonly output_preview: string;
  readonly verification: boolean;
  readonly at: number;
}

/** Counters reported by the health RPC. */
export interface FeatureHealth {
  readonly sessions: number;
  readonly renders: number;
  readonly renderFailures: number;
  readonly observeFailures: number;
  readonly captures: number;
  readonly captureFailures: number;
  readonly sidecarDisabled: boolean;
  readonly sidecarStderr: string;
  readonly renderLatencyMsP50: number;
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
      out.push({ role: "assistant", text: texts.join("\n"), tools, cost: info["cost"], tokens: info["tokens"], finish: info["finish"] });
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
  private renders = 0;
  private renderFailures = 0;
  private observeFailures = 0;
  private captureCount = 0;
  private captureFailures = 0;
  private idleMinutes = 30;
  private degradedUntil = 0;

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
    this.sidecar = spawnFn === undefined ? new SidecarClient(opts.evohCommand, args, reverse) : new SidecarClient(opts.evohCommand, args, reverse, spawnFn);
    if (opts.idleMinutesOverride !== undefined) this.idleMinutes = opts.idleMinutesOverride;
  }

  /** True for sessions evoh created itself (role sessions); every hook ignores them. */
  public isOwnSession(sessionID: string): boolean {
    return this.ownSessions.has(sessionID);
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
    };
  }

  /** Session cache entry, opening the session with the sidecar on first use. */
  public async session(sessionID: string): Promise<SessionCache | undefined> {
    const known = this.sessions.get(sessionID);
    if (known !== undefined) {
      return known;
    }
    if (Date.now() < this.degradedUntil) {
      return undefined;
    }
    const res = await this.sidecar.request("session.open", { sessionID }, RENDER_TIMEOUT_MS);
    if (!res.ok || !isRecord(res.value)) {
      this.noteFailure(res.ok ? undefined : res.error.code);
      return undefined;
    }
    this.remember(sessionID, res.value);
    return this.sessions.get(sessionID);
  }

  /** Circuit breaker: a hung or dead sidecar must not cost every model call a full timeout. */
  private noteFailure(code: string | undefined): void {
    if (code === "timeout" || code === "exited" || code === "unavailable" || code === "busy") {
      this.degradedUntil = Date.now() + DEGRADED_MS;
    }
  }

  private remember(sessionID: string, settings: Record<string, unknown>): void {
    if (!this.sessions.has(sessionID) && this.sessions.size >= MAX_SESSIONS) {
      const oldest = this.sessions.keys().next().value;
      if (oldest !== undefined) this.sessions.delete(oldest);
    }
    const prior = this.sessions.get(sessionID);
    const tools = Array.isArray(settings["tools"]) ? settings["tools"].filter((t): t is string => typeof t === "string") : [];
    const features = isRecord(settings["features"]) ? settings["features"] : {};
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
    for (const name of EVOH_TOOLS) {
      if (!allowed.has(name)) delete event.tools[name];
    }
    if (s === undefined) {
      return;
    }
    this.markActive(sid, s);
    if (!this.isModelVisible(s)) {
      return;
    }
    s.turns += 1;
    if (Date.now() < this.degradedUntil) {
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

  /** `tool.execute.after` hook body: forward shell/edit results to the sidecar and buffer for capture. */
  public async onToolAfter(sessionID: string, tool: string, status: string, input: unknown, result: unknown, callID: string): Promise<void> {
    if (this.ownSessions.has(sessionID)) {
      return;
    }
    const s = this.sessions.get(sessionID) ?? (await this.session(sessionID));
    if (s === undefined || (!s.capture && s.features["views"] !== true)) {
      return;
    }
    this.markActive(sessionID, s);
    const name = tool.split(".").pop() ?? tool;
    const text = toolResultText(result);
    let verification = false;
    if (OBSERVED_TOOLS.has(name)) {
      const metadata = isRecord(result) && isRecord(result["metadata"]) ? result["metadata"] : {};
      const res = await this.sidecar.request(
        "session.observe",
        { sessionID, tool: name, status, input: isRecord(input) ? input : {}, output: boundText(text, MAX_OBSERVE_OUTPUT_CHARS), metadata },
        RENDER_TIMEOUT_MS,
      );
      if (res.ok && isRecord(res.value) && Array.isArray(res.value["beliefIds"])) {
        verification = res.value["beliefIds"].length > 0;
      } else if (!res.ok) {
        this.observeFailures += 1;
      }
    }
    if (s.capture) {
      s.events.push({
        event_id: `ev:${sessionID}:${callID}`,
        tool: name,
        status,
        input: boundJson(input, MAX_EVENT_PREVIEW_CHARS),
        output_preview: boundText(text, MAX_EVENT_PREVIEW_CHARS),
        verification,
        at: Date.now(),
      });
      if (s.events.length > MAX_EVENTS_PER_SESSION) s.events.shift();
    }
  }

  /** Any activity cancels a pending idle capture; the next idle restarts the clock. */
  public markActive(sessionID: string, s?: SessionCache): void {
    const cache = s ?? this.sessions.get(sessionID);
    if (cache?.idleTimer !== undefined) {
      clearTimeout(cache.idleTimer);
      cache.idleTimer = undefined;
    }
  }

  /** `experimental.idle` hook body: start the idle-capture clock for capture-enabled sessions. */
  public async onIdle(sessionID: string): Promise<void> {
    if (this.ownSessions.has(sessionID)) {
      return;
    }
    const s = await this.session(sessionID);
    if (s === undefined) {
      return;
    }
    const res = await this.sidecar.request("session.activity", { sessionID }, RENDER_TIMEOUT_MS);
    if (res.ok && isRecord(res.value) && typeof res.value["idleMinutes"] === "number" && this.opts.idleMinutesOverride === undefined) {
      this.idleMinutes = res.value["idleMinutes"];
    }
    if (!s.capture) {
      return;
    }
    this.markActive(sessionID, s);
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
    this.markActive(sessionID, s);
    s.pendingCapture = false;
    if (!s.capture) {
      return { stored: false, reason: "capture disabled for this session" };
    }
    let messages: Record<string, unknown>[] = [];
    let session: Record<string, unknown> = {};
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
    const res = await this.sidecar.request("session.verb", { sessionID, name, args }, VERB_TIMEOUT_MS);
    if (res.ok && isRecord(res.value)) return String(res.value["output"] ?? "");
    return `Error: ${res.ok ? "bad reply" : res.error.message}`;
  }

  /** Operator toggles (RPC / TUI). Settings are re-read from the sidecar's reply. */
  public async setSession(sessionID: string, change: Record<string, unknown>): Promise<Record<string, unknown>> {
    const res = await this.sidecar.request("session.set", { sessionID, ...change }, RENDER_TIMEOUT_MS);
    if (!res.ok) return { ok: false, error: res.error.message };
    if (isRecord(res.value)) this.remember(sessionID, res.value);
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
      cost: typeof rec["cost"] === "number" && Number.isFinite(rec["cost"]) ? rec["cost"] : null,
      tokens: rec["tokens"] ?? null,
      maxOutputTokens: limit ?? null,
    };
  }

  /** Capture sessions still waiting for their idle clock, remove role sessions, stop the sidecar. */
  public async dispose(): Promise<void> {
    const waiting = [...this.sessions.entries()].filter(([, s]) => s.pendingCapture).slice(0, DISPOSE_CAPTURE_LIMIT);
    for (const [sid] of waiting) {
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

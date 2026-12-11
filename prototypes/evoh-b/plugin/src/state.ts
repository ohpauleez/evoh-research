/**
 * Pure, deterministic, bounded state machine for the EvoH OpenCode v2.4.4 gateway plugin.
 *
 * @remarks
 * Ownership model: single-owner state held in plugin memory; all transitions are
 * synchronous and deterministic given explicit timestamps. Side effects (crypto hashing,
 * HTTP I/O, filesystem logging) live outside this module in `index.ts`.
 *
 * Key invariants:
 * - `captures.length <= MAX_CAPTURES` (FIFO eviction increments `droppedCaptures`).
 * - `payloads.size <= MAX_PAYLOADS`.
 * - `replayRules.length <= MAX_REPLAY_RULES`.
 * - Registered payloads are consumed at most once (one-shot exact-input delivery).
 * - In `observe` mode, `matchReplay` always returns `undefined` (zero mutation of model I/O).
 */
import {
  MAX_BODY_CAPTURE_BYTES,
  MAX_CAPTURES,
  MAX_PAYLOADS,
  MAX_REPLAY_RULES,
  PAYLOAD_SENTINEL_PREFIX,
  err,
  ok,
  parsePayloadId,
  type CaptureRecord,
  type ExactInputPayload,
  type GatewayMode,
  type HttpRequestCapture,
  type HttpResponseCapture,
  type PayloadId,
  type ReplayRule,
  type RequestKind,
  type Result,
  type StateError,
  type ToolExecutionCapture,
} from "./types.js";

const SENSITIVE_HEADER_KEYS: ReadonlySet<string> = new Set([
  "authorization",
  "proxy-authorization",
  "x-api-key",
  "api-key",
  "cookie",
  "set-cookie",
  "x-github-token",
]);

/** Immutable snapshot of plugin operational health metrics. */
export interface GatewayHealth {
  readonly mode: GatewayMode;
  readonly suppressTitles: boolean;
  readonly pendingPayloads: number;
  readonly replayRules: number;
  readonly captureCount: number;
  readonly droppedCaptures: number;
  readonly replayedRequests: number;
}

/** Input criteria for matching a replay rule against an outgoing HTTP request. */
export interface ReplayMatchQuery {
  readonly sessionID: string;
  readonly kind: RequestKind;
  readonly url: string;
  readonly bodyText: string;
}

/**
 * Redact sensitive HTTP header values while preserving lowercased header names.
 *
 * @param rawHeaders - Header entries extracted from a Fetch Request or Response.
 * @returns Sanitized header map with secret values replaced by `<redacted>`.
 */
export function redactHeaders(rawHeaders: Iterable<readonly [string, string]>): Record<string, string> {
  const sanitized: Record<string, string> = {};
  for (const [key, value] of rawHeaders) {
    const lower = key.toLowerCase();
    sanitized[lower] = SENSITIVE_HEADER_KEYS.has(lower) ? "<redacted>" : value;
  }
  return sanitized;
}

/**
 * Truncate a UTF-8 body string to `MAX_BODY_CAPTURE_BYTES` characters safely.
 *
 * @param text - Raw request or response body text.
 * @returns Bounded text and truncation flag.
 */
export function boundBodyText(text: string): { readonly text: string; readonly truncated: boolean } {
  if (text.length <= MAX_BODY_CAPTURE_BYTES) {
    return { text, truncated: false };
  }
  return { text: text.slice(0, MAX_BODY_CAPTURE_BYTES), truncated: true };
}

/**
 * Extract a validated PayloadId sentinel from a generate prompt if present.
 *
 * @param promptText - Text passed in `POST /api/session/{id}/generate`.
 * @returns Validated PayloadId or `undefined` when no sentinel prefix is present.
 */
export function extractPayloadSentinel(promptText: string): PayloadId | undefined {
  const trimmed = promptText.trim();
  if (!trimmed.startsWith(PAYLOAD_SENTINEL_PREFIX)) {
    return undefined;
  }
  const rest = trimmed.slice(PAYLOAD_SENTINEL_PREFIX.length);
  const firstToken = rest.split(/\s+/, 1)[0] ?? "";
  const parsed = parsePayloadId(firstToken);
  return parsed.ok ? parsed.value : undefined;
}

/**
 * Validate a candidate mode string at the trust boundary.
 *
 * @param raw - Untrusted mode string.
 * @returns Validated GatewayMode or `invalid_mode` StateError.
 */
export function parseGatewayMode(raw: string): Result<GatewayMode, StateError> {
  if (raw === "observe" || raw === "record" || raw === "replay") {
    return ok(raw);
  }
  return err({ code: "invalid_mode", mode: raw });
}

/**
 * Deterministic, bounded in-memory state machine for the EvoH OpenCode gateway plugin.
 *
 * @example
 * ```ts
 * const state = new GatewayState("replay", true);
 * state.registerReplay({
 *   ruleID: "r1",
 *   sessionID: undefined,
 *   kind: "generate",
 *   urlContains: undefined,
 *   bodyContains: undefined,
 *   status: 200,
 *   headers: { "content-type": "application/json" },
 *   body: "{}",
 *   remainingUses: 1,
 * });
 * ```
 */
export class GatewayState {
  private mode: GatewayMode;
  private suppressTitles: boolean;
  private readonly payloads = new Map<PayloadId, ExactInputPayload>();
  private replayRules: ReplayRule[] = [];
  private captures: CaptureRecord[] = [];
  private nextSequence = 1;
  private droppedCaptures = 0;
  private replayedRequests = 0;

  /**
   * Construct a new gateway state machine.
   *
   * @param initialMode - Starting mode (`observe`, `record`, or `replay`).
   * @param suppressTitles - Whether the `title` hook should short-circuit title model calls.
   */
  public constructor(initialMode: GatewayMode = "observe", suppressTitles = true) {
    this.mode = initialMode;
    this.suppressTitles = suppressTitles;
  }

  /**
   * Return current mode.
   *
   * @returns Current GatewayMode.
   */
  public getMode(): GatewayMode {
    return this.mode;
  }

  /**
   * Return whether title generation is suppressed.
   *
   * @returns True when title model calls are bypassed.
   */
  public shouldSuppressTitles(): boolean {
    return this.suppressTitles;
  }

  /**
   * Update mode and optional title suppression setting.
   *
   * @param mode - Validated target mode.
   * @param suppressTitles - Optional new title-suppression flag.
   */
  public setMode(mode: GatewayMode, suppressTitles?: boolean): void {
    this.mode = mode;
    if (suppressTitles !== undefined) {
      this.suppressTitles = suppressTitles;
    }
  }

  /**
   * Register a one-shot exact-input payload for `session.generate`.
   *
   * @param payload - Validated exact-input payload.
   * @returns Ok with payload ID, or Err on duplicate ID or capacity overflow.
   */
  public registerPayload(payload: ExactInputPayload): Result<PayloadId, StateError> {
    if (this.payloads.has(payload.id)) {
      return err({ code: "duplicate_payload_id", id: payload.id });
    }
    if (this.payloads.size >= MAX_PAYLOADS) {
      return err({ code: "payload_capacity_exceeded", limit: MAX_PAYLOADS });
    }
    this.payloads.set(payload.id, payload);
    return ok(payload.id);
  }

  /**
   * Consume a registered exact-input payload by ID, validating optional session affinity.
   *
   * @param id - Branded payload ID extracted from the generate prompt.
   * @param sessionID - Active OpenCode session ID.
   * @returns The payload (removed from registry) or `undefined` if absent/mismatched.
   */
  public consumePayload(id: PayloadId, sessionID: string): ExactInputPayload | undefined {
    const payload = this.payloads.get(id);
    if (payload === undefined) {
      return undefined;
    }
    if (payload.sessionID !== undefined && payload.sessionID !== sessionID) {
      return undefined;
    }
    this.payloads.delete(id);
    return payload;
  }

  /**
   * Register a bounded replay rule for `http.request` short-circuiting.
   *
   * @param rule - Replay rule with HTTP status (100-599) and positive remainingUses.
   * @returns Ok with active rule count, or Err on invalid fields or capacity overflow.
   */
  public registerReplay(rule: ReplayRule): Result<number, StateError> {
    if (!Number.isSafeInteger(rule.status) || rule.status < 100 || rule.status > 599) {
      return err({ code: "invalid_status_code", status: rule.status });
    }
    if (!Number.isSafeInteger(rule.remainingUses) || rule.remainingUses <= 0) {
      return err({ code: "invalid_remaining_uses", remainingUses: rule.remainingUses });
    }
    if (this.replayRules.length >= MAX_REPLAY_RULES) {
      return err({ code: "replay_capacity_exceeded", limit: MAX_REPLAY_RULES });
    }
    this.replayRules.push(rule);
    return ok(this.replayRules.length);
  }

  /**
   * Remove all queued replay rules.
   *
   * @returns Number of removed rules.
   */
  public clearReplay(): number {
    const count = this.replayRules.length;
    this.replayRules = [];
    return count;
  }

  /**
   * Match and decrement the first applicable replay rule when in `replay` mode.
   *
   * @param query - Outgoing HTTP request metadata.
   * @returns Matched ReplayRule or `undefined` when not in replay mode or no rule matches.
   */
  public matchReplay(query: ReplayMatchQuery): ReplayRule | undefined {
    if (this.mode !== "replay") {
      return undefined;
    }
    for (let index = 0; index < this.replayRules.length; index += 1) {
      const rule = this.replayRules[index];
      if (rule === undefined) {
        continue;
      }
      if (!ruleMatches(rule, query)) {
        continue;
      }
      this.replayedRequests += 1;
      if (rule.remainingUses <= 1) {
        this.replayRules.splice(index, 1);
      } else {
        this.replayRules[index] = { ...rule, remainingUses: rule.remainingUses - 1 };
      }
      return rule;
    }
    return undefined;
  }

  /**
   * Record an HTTP request capture in the bounded ring buffer.
   *
   * @param input - Request capture fields excluding sequence number.
   * @returns Stored HttpRequestCapture with assigned monotonic sequence number.
   */
  public recordHttpRequest(input: Omit<HttpRequestCapture, "kind" | "sequence">): HttpRequestCapture {
    const entry: HttpRequestCapture = {
      kind: "http.request",
      sequence: this.nextSequence,
      ...input,
    };
    this.appendCapture(entry);
    return entry;
  }

  /**
   * Record an HTTP response capture in the bounded ring buffer.
   *
   * @param input - Response capture fields excluding sequence number.
   * @returns Stored HttpResponseCapture with assigned monotonic sequence number.
   */
  public recordHttpResponse(
    input: Omit<HttpResponseCapture, "kind" | "sequence">,
  ): HttpResponseCapture {
    const entry: HttpResponseCapture = {
      kind: "http.response",
      sequence: this.nextSequence,
      ...input,
    };
    this.appendCapture(entry);
    return entry;
  }

  /**
   * Record a tool execution outcome in the bounded ring buffer.
   *
   * @param input - Tool execution capture fields excluding sequence number.
   * @returns Stored ToolExecutionCapture with assigned monotonic sequence number.
   */
  public recordToolExecution(
    input: Omit<ToolExecutionCapture, "kind" | "sequence">,
  ): ToolExecutionCapture {
    const entry: ToolExecutionCapture = {
      kind: "tool.execute.after",
      sequence: this.nextSequence,
      ...input,
    };
    this.appendCapture(entry);
    return entry;
  }

  /**
   * Query retained captures filtered by optional sessionID and minimum sequence number.
   *
   * @param sessionID - Optional session filter.
   * @param sinceSequence - Optional exclusive lower sequence bound.
   * @returns Filtered copy of capture records and total dropped count.
   */
  public getCaptures(
    sessionID?: string,
    sinceSequence?: number,
  ): { readonly droppedCaptures: number; readonly captures: readonly CaptureRecord[] } {
    const minSeq = sinceSequence ?? 0;
    const filtered: CaptureRecord[] = [];
    for (const entry of this.captures) {
      if (entry.sequence <= minSeq) {
        continue;
      }
      if (sessionID !== undefined && entry.sessionID !== sessionID) {
        continue;
      }
      filtered.push(entry);
    }
    return { droppedCaptures: this.droppedCaptures, captures: filtered };
  }

  /**
   * Clear retained captures.
   *
   * @returns Number of cleared records.
   */
  public clearCaptures(): number {
    const count = this.captures.length;
    this.captures = [];
    return count;
  }

  /**
   * Convert captured non-replayed HTTP responses into portable replay rule descriptors (§12.2).
   *
   * @param sessionID - Optional session filter.
   * @returns Ordered list of replay rule specs ready for `registerReplay`.
   */
  public exportReplayRules(sessionID?: string): readonly Record<string, unknown>[] {
    const rules: Record<string, unknown>[] = [];
    let idx = 0;
    for (const cap of this.captures) {
      if (cap.kind !== "http.response") {
        continue;
      }
      if (sessionID !== undefined && cap.sessionID !== sessionID) {
        continue;
      }
      idx += 1;
      rules.push({
        ruleID: `rec-${cap.sessionID.slice(0, 8)}-${idx}`,
        kind: cap.requestKind,
        status: cap.status,
        headers: { ...cap.headers },
        body: cap.bodyText,
        uses: 1,
      });
    }
    return rules;
  }

  /**
   * Return an immutable snapshot of plugin operational counters.
   *
   * @returns Current GatewayHealth metrics.
   */
  public health(): GatewayHealth {
    return {
      mode: this.mode,
      suppressTitles: this.suppressTitles,
      pendingPayloads: this.payloads.size,
      replayRules: this.replayRules.length,
      captureCount: this.captures.length,
      droppedCaptures: this.droppedCaptures,
      replayedRequests: this.replayedRequests,
    };
  }

  private appendCapture(entry: CaptureRecord): void {
    this.nextSequence += 1;
    if (this.captures.length >= MAX_CAPTURES) {
      this.captures.shift();
      this.droppedCaptures += 1;
    }
    this.captures.push(entry);
  }
}

function ruleMatches(rule: ReplayRule, query: ReplayMatchQuery): boolean {
  if (rule.sessionID !== undefined && rule.sessionID !== query.sessionID) {
    return false;
  }
  if (rule.kind !== undefined && rule.kind !== query.kind) {
    return false;
  }
  if (rule.urlContains !== undefined && !query.url.includes(rule.urlContains)) {
    return false;
  }
  if (rule.bodyContains !== undefined && !query.bodyText.includes(rule.bodyContains)) {
    return false;
  }
  return true;
}

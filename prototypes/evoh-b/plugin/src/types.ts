/**
 * Domain types, branded identifiers, explicit operational bounds, and Result helpers
 * for the EvoH OpenCode v2.4.4 gateway plugin.
 *
 * @remarks
 * Core state transitions operate purely on these immutable data shapes so that
 * record, replay, capture, and exact-input payload logic can be tested deterministically
 * without launching an OpenCode server.
 */

/** Hard bound on retained HTTP/tool capture records per plugin instance. */
export const MAX_CAPTURES = 2_048;

/** Hard bound on queued exact-input generate payloads awaiting consumption. */
export const MAX_PAYLOADS = 256;

/** Hard bound on queued replay rules awaiting match. */
export const MAX_REPLAY_RULES = 512;

/** Hard byte cap on captured request/response bodies to bound memory use. */
export const MAX_BODY_CAPTURE_BYTES = 262_144;

/** Prefix used inside `session.generate` prompt strings to reference a registered payload. */
export const PAYLOAD_SENTINEL_PREFIX = "evoh-payload:";

/** Upper bound accepted for an exact-input output limit (`maxOutputTokens`); larger values are rejected. */
export const MAX_OUTPUT_TOKENS_LIMIT = 1_000_000;

/** Internal exact-input options that are never forwarded as provider options. */
export const INTERNAL_PAYLOAD_OPTIONS: ReadonlySet<string> = new Set(["evohNoTools", "maxOutputTokens"]);

/**
 * Validate an output-token limit from an untrusted payload (Python gateway or sidecar).
 *
 * @param raw - Any value.
 * @returns A positive integer within `MAX_OUTPUT_TOKENS_LIMIT`, else undefined (no limit).
 */
export function parseOutputLimit(raw: unknown): number | undefined {
  if (typeof raw !== "number" || !Number.isFinite(raw)) {
    return undefined;
  }
  const n = Math.floor(raw);
  return n >= 1 && n <= MAX_OUTPUT_TOKENS_LIMIT ? n : undefined;
}

/**
 * Apply registered exact-input options to a `generate` request's options.
 *
 * `maxOutputTokens` becomes the generation setting `maxTokens` (the provider request's `max_tokens`,
 * `max_completion_tokens` or `max_output_tokens`), never larger than a limit already set; the other
 * internal keys are dropped; every remaining key is copied (a provider option).
 *
 * @param target - The hook event's mutable options.
 * @param options - The registered payload options.
 */
export function applyPayloadOptions(target: Record<string, unknown>, options: Readonly<Record<string, unknown>>): void {
  for (const [key, value] of Object.entries(options)) {
    if (!INTERNAL_PAYLOAD_OPTIONS.has(key)) {
      target[key] = value;
    }
  }
  const limit = parseOutputLimit(options["maxOutputTokens"]);
  if (limit !== undefined) {
    const prior = parseOutputLimit(target["maxTokens"]);
    target["maxTokens"] = prior !== undefined ? Math.min(prior, limit) : limit;
  }
}

/** Tagged union for expected domain failures. */
export type Result<T, E> =
  | { readonly ok: true; readonly value: T }
  | { readonly ok: false; readonly error: E };

/**
 * Exhaustiveness proof helper for closed discriminated unions.
 *
 * @param value - Unreachable value in an exhaustive switch.
 * @throws Always throws an Error if reached at runtime.
 */
export function assertNever(value: never): never {
  throw new Error(`Unexpected exhaustive value: ${String(value)}`);
}

/**
 * Construct a successful Result value.
 *
 * @param value - Domain payload.
 * @returns Success Result carrying `value`.
 */
export function ok<T>(value: T): Result<T, never> {
  return { ok: true, value };
}

/**
 * Construct a failed Result value.
 *
 * @param error - Typed domain error.
 * @returns Failure Result carrying `error`.
 */
export function err<E>(error: E): Result<never, E> {
  return { ok: false, error };
}

/** Branded payload identifier validated at the RPC trust boundary. */
export type PayloadId = string & { readonly __brand: "PayloadId" };

/**
 * Validate and brand a payload identifier.
 *
 * @param raw - Untrusted identifier string.
 * @returns Branded PayloadId or `'invalid_payload_id'` error.
 */
export function parsePayloadId(raw: string): Result<PayloadId, "invalid_payload_id"> {
  if (raw.length === 0 || raw.length > 128 || !/^[A-Za-z0-9._-]+$/.test(raw)) {
    return err("invalid_payload_id");
  }
  return ok(raw as PayloadId);
}

/** Operating mode of the EvoH gateway plugin. */
export type GatewayMode = "observe" | "record" | "replay";

/** Request kind matching OpenCode v2.4.4 `SessionRequestKind`. */
export type RequestKind = "primary" | "compaction" | "title" | "generate";

/** Plain serializable message for exact-input `session.generate` injection. */
export interface ExactInputMessage {
  readonly role: "user" | "assistant";
  readonly text: string;
}

/** Exact-input payload registered over RPC and applied in the `generate` hook. */
export interface ExactInputPayload {
  readonly id: PayloadId;
  readonly sessionID: string | undefined;
  readonly system: readonly string[];
  readonly messages: readonly ExactInputMessage[];
  readonly options: Readonly<Record<string, unknown>>;
  readonly registeredAtMs: number;
}

/** Replay rule used in `replay` mode to answer `http.request` without network calls. */
export interface ReplayRule {
  readonly ruleID: string;
  readonly sessionID: string | undefined;
  readonly kind: RequestKind | undefined;
  readonly urlContains: string | undefined;
  readonly bodyContains: string | undefined;
  readonly status: number;
  readonly headers: Readonly<Record<string, string>>;
  readonly body: string;
  readonly remainingUses: number;
}

/** Captured HTTP request summary (redacted headers, bounded body, scaffolding hash). */
export interface HttpRequestCapture {
  readonly kind: "http.request";
  readonly sequence: number;
  readonly timestampMs: number;
  readonly sessionID: string;
  readonly agent: string;
  readonly modelProviderID: string;
  readonly modelID: string;
  readonly modelVariant: string | undefined;
  readonly requestKind: RequestKind;
  readonly method: string;
  readonly url: string;
  readonly headers: Readonly<Record<string, string>>;
  readonly bodyText: string;
  readonly bodyTruncated: boolean;
  readonly bodyTotalBytes: number;
  readonly scaffoldingSha256: string;
  readonly replayed: boolean;
  readonly matchedRuleID: string | undefined;
}

/** Captured HTTP response summary (status, redacted headers, bounded body). */
export interface HttpResponseCapture {
  readonly kind: "http.response";
  readonly sequence: number;
  readonly timestampMs: number;
  readonly sessionID: string;
  readonly agent: string;
  readonly modelProviderID: string;
  readonly modelID: string;
  readonly modelVariant: string | undefined;
  readonly requestKind: RequestKind;
  readonly status: number;
  readonly headers: Readonly<Record<string, string>>;
  readonly bodyText: string;
  readonly bodyTruncated: boolean;
  readonly replayed: boolean;
}

/** Captured tool execution outcome from `tool.execute.after`. */
export interface ToolExecutionCapture {
  readonly kind: "tool.execute.after";
  readonly sequence: number;
  readonly timestampMs: number;
  readonly sessionID: string;
  readonly agent: string;
  readonly messageID: string;
  readonly callID: string;
  readonly tool: string;
  readonly status: "completed" | "error";
  readonly errorMessage: string | undefined;
  readonly outputPreview: string | undefined;
}

/** Union of all capture record types emitted by the gateway plugin. */
export type CaptureRecord = HttpRequestCapture | HttpResponseCapture | ToolExecutionCapture;

/** Expected domain errors from gateway state transitions. */
export type StateError =
  | { readonly code: "payload_capacity_exceeded"; readonly limit: number }
  | { readonly code: "duplicate_payload_id"; readonly id: string }
  | { readonly code: "replay_capacity_exceeded"; readonly limit: number }
  | { readonly code: "invalid_status_code"; readonly status: number }
  | { readonly code: "invalid_remaining_uses"; readonly remainingUses: number }
  | { readonly code: "invalid_mode"; readonly mode: string };

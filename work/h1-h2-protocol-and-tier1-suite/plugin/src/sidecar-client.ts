/**
 * Bounded read-only HTTP sidecar client using strictly `queryToken` (never logs secrets).
 */

import type { MemoryMode, QueryStage, Result, SplitName } from "./state.js";

export interface HealthPayload {
  readonly status: string;
  readonly backend: string;
  readonly mode: MemoryMode;
  readonly pid: number;
}

export interface QueryPayload {
  readonly query_text: string;
  readonly task_id: string;
  readonly family: string;
  readonly split: SplitName;
  readonly max_tokens: number;
  readonly stage: QueryStage;
  readonly metadata?: Record<string, unknown>;
}

export interface QueryResultPayload {
  readonly text_payload: string;
  readonly token_count: number;
  readonly provenance_ids: readonly string[];
  readonly latency_s: number;
  readonly abstained: boolean;
  readonly backend_meta: Record<string, unknown>;
}

export type SidecarError =
  | { readonly kind: "timeout"; readonly message: string }
  | { readonly kind: "network"; readonly message: string }
  | { readonly kind: "http"; readonly status: number; readonly message: string }
  | { readonly kind: "parse"; readonly message: string };

const REQUEST_TIMEOUT_MS = 30_000;

function buildSignal(external?: AbortSignal): { readonly signal: AbortSignal; readonly cleanup: () => void } {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(new Error("Sidecar request timed out")), REQUEST_TIMEOUT_MS);
  const cleanup = () => clearTimeout(timer);
  if (external) {
    return { signal: AbortSignal.any([external, controller.signal]), cleanup };
  }
  return { signal: controller.signal, cleanup };
}

export class ReadOnlySidecarClient {
  constructor(
    private readonly baseUrl: string,
    private readonly queryToken: string,
  ) {}

  async health(signal?: AbortSignal): Promise<Result<HealthPayload, SidecarError>> {
    return this.request<HealthPayload>("GET", "/health", undefined, signal);
  }

  async query(payload: QueryPayload, signal?: AbortSignal): Promise<Result<QueryResultPayload, SidecarError>> {
    return this.request<QueryResultPayload>("POST", "/query", payload, signal);
  }

  private async request<T>(
    method: "GET" | "POST",
    path: string,
    body: unknown,
    externalSignal?: AbortSignal,
  ): Promise<Result<T, SidecarError>> {
    const { signal, cleanup } = buildSignal(externalSignal);
    try {
      const init: RequestInit = {
        method,
        headers: {
          Authorization: `Bearer ${this.queryToken}`,
          "Content-Type": "application/json",
        },
        signal,
      };
      if (body !== undefined) {
        init.body = JSON.stringify(body);
      }
      const resp = await fetch(`${this.baseUrl}${path}`, init);
      const rawText = await resp.text();
      if (!resp.ok) {
        return { ok: false, error: { kind: "http", status: resp.status, message: rawText.slice(0, 300) } };
      }
      try {
        return { ok: true, value: JSON.parse(rawText) as T };
      } catch (err) {
        return { ok: false, error: { kind: "parse", message: String(err) } };
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      const isTimeout = msg.includes("timed out") || (err instanceof Error && err.name === "AbortError");
      return { ok: false, error: { kind: isTimeout ? "timeout" : "network", message: msg } };
    } finally {
      cleanup();
    }
  }
}

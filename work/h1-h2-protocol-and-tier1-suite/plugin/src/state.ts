/**
 * Deterministic discriminated-union state machine for the H1+H2 OpenCode V2 memory plugin.
 *
 * Invariants:
 * - Mode transitions follow: initializing -> (adapt | eval_frozen) -> (budget_exhausted | closed).
 * - Query invocations per episode are strictly bounded by `maxQueryCallsPerEpisode`.
 * - Pre-turn context injection runs at most once per `sessionID` (cached thereafter).
 */

export type MemoryMode = "adapt" | "eval_frozen";
export type InjectionPolicy = "tool_only" | "pre_turn_inject" | "hybrid";
export type SplitName = "DEV" | "HOLDOUT" | "VAULT";
export type QueryStage = "default" | "retrieve" | "verify" | "apply";

export type Result<T, E> =
  | { readonly ok: true; readonly value: T }
  | { readonly ok: false; readonly error: E };

export interface PluginOptions {
  readonly sidecarUrl: string;
  readonly queryToken: string;
  readonly armName: string;
  readonly taskId: string;
  readonly family: string;
  readonly era: string;
  readonly split: SplitName;
  readonly mode: MemoryMode;
  readonly injectionPolicy: InjectionPolicy;
  readonly maxQueryCallsPerEpisode: number;
  readonly maxInjectTokens: number;
  readonly maxOutputTokensPerRequest: number;
  readonly maxInputCharsPerRequest: number;
  readonly maxEpisodeShadowUsd: number;
  readonly inputUsdPerMTok: number;
  readonly outputUsdPerMTok: number;
  readonly cacheReadUsdPerMTok: number;
  readonly workspaceDir: string;
  readonly venvDir: string;
  readonly telemetryOutPath: string;
}

export type PluginLifecycleState =
  | { readonly kind: "initializing" }
  | { readonly kind: "adapt"; readonly queriesUsed: number; readonly spentShadowUsd: number }
  | { readonly kind: "eval_frozen"; readonly queriesUsed: number; readonly spentShadowUsd: number }
  | { readonly kind: "budget_exhausted"; readonly queriesUsed: number; readonly spentShadowUsd: number }
  | { readonly kind: "closed"; readonly queriesUsed: number; readonly spentShadowUsd: number };

export interface CachedInjection {
  readonly textPayload: string;
  readonly provenanceIds: readonly string[];
  readonly retrievalDecisions: readonly unknown[];
  readonly abstained: boolean;
}

export function assertNever(x: never): never {
  throw new Error(`Exhaustiveness failure: unexpected value ${String(x)}`);
}

/** Parse and strictly validate untrusted `ctx.options` at the plugin boundary. */
export function parsePluginOptions(raw: Record<string, unknown> | undefined): Result<PluginOptions, string> {
  if (!raw || typeof raw !== "object") {
    return { ok: false, error: "Plugin options object is required" };
  }
  const reqStr = (k: string): string | null =>
    typeof raw[k] === "string" && (raw[k] as string).trim().length > 0 ? (raw[k] as string).trim() : null;
  const optNum = (k: string, fallback: number, minVal: number): number => {
    const v = raw[k];
    return typeof v === "number" && Number.isFinite(v) && v >= minVal ? v : fallback;
  };

  const sidecarUrl = reqStr("sidecarUrl");
  const queryToken = reqStr("queryToken");
  const armName = reqStr("armName");
  const taskId = reqStr("taskId");
  const family = reqStr("family") ?? "general";
  const era = reqStr("era") ?? "v1";
  const workspaceDir = reqStr("workspaceDir");
  const venvDir = reqStr("venvDir");
  const telemetryOutPath = reqStr("telemetryOutPath");
  if (!sidecarUrl || !queryToken || !armName || !taskId || !workspaceDir || !venvDir || !telemetryOutPath) {
    return { ok: false, error: "Missing required string option in plugin configuration" };
  }

  const splitRaw = reqStr("split");
  if (splitRaw !== "DEV" && splitRaw !== "HOLDOUT" && splitRaw !== "VAULT") {
    return { ok: false, error: `Invalid split: ${String(splitRaw)}` };
  }
  const modeRaw = reqStr("mode");
  if (modeRaw !== "adapt" && modeRaw !== "eval_frozen") {
    return { ok: false, error: `Invalid mode: ${String(modeRaw)}` };
  }
  const policyRaw = reqStr("injectionPolicy") ?? "hybrid";
  if (policyRaw !== "tool_only" && policyRaw !== "pre_turn_inject" && policyRaw !== "hybrid") {
    return { ok: false, error: `Invalid injectionPolicy: ${String(policyRaw)}` };
  }

  return {
    ok: true,
    value: {
      sidecarUrl: sidecarUrl.replace(/\/+$/, ""),
      queryToken,
      armName,
      taskId,
      family,
      era,
      split: splitRaw,
      mode: modeRaw,
      injectionPolicy: policyRaw,
      maxQueryCallsPerEpisode: Math.floor(optNum("maxQueryCallsPerEpisode", 6, 0)),
      maxInjectTokens: Math.floor(optNum("maxInjectTokens", 384, 32)),
      maxOutputTokensPerRequest: Math.floor(optNum("maxOutputTokensPerRequest", 2048, 64)),
      maxInputCharsPerRequest: Math.floor(optNum("maxInputCharsPerRequest", 64000, 1024)),
      maxEpisodeShadowUsd: optNum("maxEpisodeShadowUsd", 1.5, 0.0001),
      inputUsdPerMTok: optNum("inputUsdPerMTok", 0.1, 0.0),
      outputUsdPerMTok: optNum("outputUsdPerMTok", 0.5, 0.0),
      cacheReadUsdPerMTok: optNum("cacheReadUsdPerMTok", 0.01, 0.0),
      workspaceDir,
      venvDir,
      telemetryOutPath,
    },
  };
}

/** Deterministic runtime tracker owning plugin lifecycle state & per-session injection cache. */
export class EpisodeStateMachine {
  private state: PluginLifecycleState = { kind: "initializing" };
  private readonly injectionCache = new Map<string, CachedInjection>();

  constructor(private readonly opts: PluginOptions) {}

  getState(): PluginLifecycleState {
    return this.state;
  }

  activate(verifiedMode: MemoryMode): void {
    if (this.state.kind !== "initializing") {
      throw new Error(`Cannot activate from state ${this.state.kind}`);
    }
    this.state = { kind: verifiedMode, queriesUsed: 0, spentShadowUsd: 0.0 };
  }

  remainingQueries(): number {
    switch (this.state.kind) {
      case "initializing":
      case "closed":
      case "budget_exhausted":
        return 0;
      case "adapt":
      case "eval_frozen":
        return Math.max(0, this.opts.maxQueryCallsPerEpisode - this.state.queriesUsed);
      default:
        return assertNever(this.state);
    }
  }

  tryConsumeQuerySlot(): Result<number, "not_active" | "query_budget_exhausted"> {
    switch (this.state.kind) {
      case "initializing":
      case "closed":
      case "budget_exhausted":
        return { ok: false, error: "not_active" };
      case "adapt":
      case "eval_frozen": {
        if (this.state.queriesUsed >= this.opts.maxQueryCallsPerEpisode) {
          return { ok: false, error: "query_budget_exhausted" };
        }
        const nextUsed = this.state.queriesUsed + 1;
        this.state = { ...this.state, queriesUsed: nextUsed };
        return { ok: true, value: this.opts.maxQueryCallsPerEpisode - nextUsed };
      }
      default:
        return assertNever(this.state);
    }
  }

  recordShadowSpend(deltaUsd: number): { readonly exceeded: boolean; readonly totalUsd: number } {
    if (this.state.kind === "initializing" || this.state.kind === "closed") {
      return { exceeded: false, totalUsd: 0 };
    }
    const safeDelta = Number.isFinite(deltaUsd) && deltaUsd > 0 ? deltaUsd : 0;
    const total = this.state.spentShadowUsd + safeDelta;
    if (total >= this.opts.maxEpisodeShadowUsd) {
      this.state = { kind: "budget_exhausted", queriesUsed: this.state.queriesUsed, spentShadowUsd: total };
      return { exceeded: true, totalUsd: total };
    }
    this.state = { ...this.state, spentShadowUsd: total };
    return { exceeded: false, totalUsd: total };
  }

  getCachedInjection(sessionID: string): CachedInjection | undefined {
    return this.injectionCache.get(sessionID);
  }

  setCachedInjection(sessionID: string, value: CachedInjection): void {
    if (this.injectionCache.size < 64) {
      this.injectionCache.set(sessionID, value);
    }
  }

  close(): void {
    const q = this.state.kind === "initializing" ? 0 : this.state.queriesUsed;
    const s = this.state.kind === "initializing" ? 0 : this.state.spentShadowUsd;
    this.state = { kind: "closed", queriesUsed: q, spentShadowUsd: s };
  }
}

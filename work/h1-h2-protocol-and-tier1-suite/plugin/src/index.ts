/**
 * OpenCode V2 server plugin for isolated H1+H2 agent-memory experiments.
 *
 * Note: Default export `export default Plugin.define(...)` is the sole framework-required
 * exception to `.opencode/steering/typescript_style.md` line 239; all helper modules use named exports.
 */

import { Plugin } from "@opencode/plugin";
import {
  appendRedactedTelemetry,
  computeStepShadowUsd,
  estimateRequestChars,
  extractLatestUserText,
  wrapShellInBwrap,
} from "./helpers.js";
import { ReadOnlySidecarClient } from "./sidecar-client.js";
import {
  EpisodeStateMachine,
  parsePluginOptions,
  type PluginOptions,
  type QueryStage,
} from "./state.js";

const SUBSCRIBED_EVENTS = [
  "session.step.started",
  "session.step.ended",
  "session.step.failed",
  "session.tool.called",
  "session.tool.success",
  "session.tool.failed",
  "session.execution.succeeded",
  "session.execution.failed",
] as const;

function parseStage(raw: unknown): QueryStage {
  if (raw === "retrieve" || raw === "verify" || raw === "apply") {
    return raw;
  }
  return "default";
}

function logEvent(opts: PluginOptions, record: Record<string, unknown>): void {
  try {
    appendRedactedTelemetry(opts.telemetryOutPath, opts.queryToken, record);
  } catch {
    // Telemetry I/O error is non-fatal for model execution; final reconciliation checks file presence.
  }
}

async function registerMemoryTools(
  ctx: Parameters<Parameters<typeof Plugin.define>[0]["setup"]>[0],
  opts: PluginOptions,
  sm: EpisodeStateMachine,
  client: ReadOnlySidecarClient,
): Promise<{ dispose(): Promise<void> }> {
  return ctx.tool.transform((editor) => {
    editor.namespace({
      name: "memory",
      description: "H1+H2 read-only memory interrogation tools",
    });
    editor.add({
      name: "query",
      description:
        "Query the active H1/H2 memory backend (supports stage='default'|'retrieve'|'verify'|'apply' for active multi-turn interrogation).",
      options: { namespace: "memory", codemode: false },
      input: {
        type: "object",
        properties: {
          query: { type: "string", description: "Concrete question or task context to recall." },
          stage: { type: "string", enum: ["default", "retrieve", "verify", "apply"] },
          max_tokens: { type: "integer", minimum: 16, maximum: 1024 },
          prior_recall: { type: "string" },
        },
        required: ["query"],
        additionalProperties: false,
      },
      execute: async (input, context) => {
        const slot = sm.tryConsumeQuerySlot();
        if (!slot.ok) {
          logEvent(opts, { kind: "memory_query_denied", reason: slot.error, sessionID: context.sessionID });
          return { content: JSON.stringify({ abstained: true, error: slot.error, remaining_queries: 0 }) };
        }
        const args = (input ?? {}) as Record<string, unknown>;
        const queryText = typeof args.query === "string" ? args.query.slice(0, 2000) : "";
        const stage = parseStage(args.stage);
        const maxTok =
          typeof args.max_tokens === "number" && Number.isFinite(args.max_tokens)
            ? Math.min(Math.max(16, Math.floor(args.max_tokens)), opts.maxInjectTokens)
            : opts.maxInjectTokens;
        const metadata: Record<string, unknown> = { era: opts.era };
        if (typeof args.prior_recall === "string" && args.prior_recall.length > 0) {
          metadata.prior_recall = args.prior_recall.slice(0, 1000);
        }

        const res = await client.query(
          {
            query_text: queryText,
            task_id: opts.taskId,
            family: opts.family,
            split: opts.split,
            max_tokens: maxTok,
            stage,
            metadata,
          },
          context.signal,
        );
        if (!res.ok) {
          logEvent(opts, { kind: "memory_query_error", stage, error: res.error, sessionID: context.sessionID });
          return { content: JSON.stringify({ abstained: true, error: res.error.kind, remaining_queries: slot.value }) };
        }
        const retDecs = Array.isArray(res.value.backend_meta?.retrieval_decisions)
          ? (res.value.backend_meta.retrieval_decisions as unknown[])
          : [];
        logEvent(opts, {
          kind: "memory_query_tool",
          stage,
          era: opts.era,
          abstained: res.value.abstained,
          token_count: res.value.token_count,
          provenance_ids: res.value.provenance_ids,
          retrieval_decisions: retDecs,
          latency_s: res.value.latency_s,
          remaining_queries: slot.value,
          sessionID: context.sessionID,
        });
        return {
          content: JSON.stringify({
            abstained: res.value.abstained,
            text_payload: res.value.text_payload,
            provenance_ids: res.value.provenance_ids,
            token_count: res.value.token_count,
            remaining_queries: slot.value,
          }),
        };
      },
    });
    editor.add({
      name: "status",
      description: "Inspect active H1/H2 memory arm, eval_frozen/adapt mode, and remaining query budget.",
      options: { namespace: "memory", codemode: false },
      input: { type: "object", properties: {}, additionalProperties: false },
      execute: async (_input, context) => {
        const st = sm.getState();
        const payload = {
          arm: opts.armName,
          mode: opts.mode,
          state: st.kind,
          injection_policy: opts.injectionPolicy,
          remaining_queries: sm.remainingQueries(),
        };
        logEvent(opts, { kind: "memory_status_tool", ...payload, sessionID: context.sessionID });
        return { content: JSON.stringify(payload) };
      },
    });
  });
}

export default Plugin.define({
  id: "evoh.h1_h2.memory",
  async setup(ctx) {
    const parsed = parsePluginOptions(ctx.options as Record<string, unknown> | undefined);
    if (!parsed.ok) {
      throw new Error(`evoh.h1_h2.memory invalid options: ${parsed.error}`);
    }
    const opts = parsed.value;
    const client = new ReadOnlySidecarClient(opts.sidecarUrl, opts.queryToken);
    const sm = new EpisodeStateMachine(opts);

    // Fail-closed live sidecar mode check (especially critical for eval_frozen boundary!)
    const health = await client.health();
    if (!health.ok) {
      throw new Error(`evoh.h1_h2.memory sidecar health check failed: ${health.error.kind} ${health.error.message}`);
    }
    if (health.value.mode !== opts.mode) {
      throw new Error(
        `evoh.h1_h2.memory fail-closed mode mismatch: configured=${opts.mode}, live_sidecar=${health.value.mode}`,
      );
    }
    sm.activate(health.value.mode);
    logEvent(opts, {
      kind: "plugin_initialized",
      arm: opts.armName,
      task_id: opts.taskId,
      split: opts.split,
      mode: opts.mode,
      sidecar_backend: health.value.backend,
      injection_policy: opts.injectionPolicy,
      network_mode: "online_logged",
    });

    const regs: Array<{ dispose(): Promise<void> }> = [];
    regs.push(await registerMemoryTools(ctx, opts, sm, client));

    // Context hook: enforce output token cap + input char guard + optional single-fetch pre-turn memory injection
    regs.push(
      await ctx.session.hook("context", async (event) => {
        if (sm.getState().kind === "budget_exhausted") {
          throw new Error("evoh.h1_h2.memory episode shadow-USD budget exhausted");
        }
        event.options.maxTokens = opts.maxOutputTokensPerRequest;
        const reqChars = estimateRequestChars(event.system, event.messages);
        if (reqChars > opts.maxInputCharsPerRequest) {
          logEvent(opts, { kind: "context_oversized_rejected", req_chars: reqChars, limit: opts.maxInputCharsPerRequest });
          throw new Error(
            `evoh.h1_h2.memory context size (${reqChars} chars) exceeds maxInputCharsPerRequest (${opts.maxInputCharsPerRequest})`,
          );
        }
        if (opts.injectionPolicy === "tool_only") {
          return;
        }
        let cached = sm.getCachedInjection(event.sessionID);
        if (!cached) {
          const userQuery = extractLatestUserText(event.messages) || `Task ${opts.taskId} (${opts.family})`;
          const res = await client.query({
            query_text: userQuery,
            task_id: opts.taskId,
            family: opts.family,
            split: opts.split,
            max_tokens: opts.maxInjectTokens,
            stage: "default",
            metadata: { era: opts.era },
          });
          if (res.ok) {
            const retDecs = Array.isArray(res.value.backend_meta?.retrieval_decisions)
              ? (res.value.backend_meta.retrieval_decisions as unknown[])
              : [];
            cached = {
              textPayload: res.value.text_payload,
              provenanceIds: res.value.provenance_ids,
              retrievalDecisions: retDecs,
              abstained: res.value.abstained,
            };
            sm.setCachedInjection(event.sessionID, cached);
            logEvent(opts, {
              kind: "context_pre_turn_inject",
              sessionID: event.sessionID,
              era: opts.era,
              abstained: res.value.abstained,
              token_count: res.value.token_count,
              provenance_ids: res.value.provenance_ids,
              retrieval_decisions: retDecs,
              latency_s: res.value.latency_s,
            });
          } else {
            cached = { textPayload: "", provenanceIds: [], retrievalDecisions: [], abstained: true };
            sm.setCachedInjection(event.sessionID, cached);
            logEvent(opts, { kind: "context_inject_error", sessionID: event.sessionID, error: res.error });
          }
        }
        if (!cached.abstained && cached.textPayload.trim().length > 0) {
          const block = `<memory_context arm="${opts.armName}" mode="${opts.mode}" era="${opts.era}">\n${cached.textPayload}\n</memory_context>`;
          if (reqChars + block.length <= opts.maxInputCharsPerRequest) {
            event.system.push({ type: "text", text: block });
          } else {
            logEvent(opts, { kind: "context_inject_skipped_oversized", req_chars: reqChars, inject_chars: block.length, limit: opts.maxInputCharsPerRequest });
          }
        }
      }),
    );

    // Shell hook: isolate candidate filesystem via bwrap while preserving realistic network access
    regs.push(
      await ctx.shell.hook("create.before", (event) => {
        const wrapped = wrapShellInBwrap(event.command, opts.workspaceDir, opts.venvDir);
        event.command = wrapped.command;
        event.cwd = opts.workspaceDir;
        event.timeout = Math.min(event.timeout, 60_000);
        event.env = wrapped.env;
        logEvent(opts, { kind: "shell_wrapped_bwrap", timeout_ms: event.timeout });
      }),
    );

    // Tool hooks: log every tool call including webfetch/websearch under online_logged
    regs.push(
      await ctx.tool.hook("execute.before", (event) => {
        logEvent(opts, { kind: "tool_before", tool: event.tool, sessionID: event.sessionID });
      }),
    );
    regs.push(
      await ctx.tool.hook("execute.after", (event) => {
        logEvent(opts, { kind: "tool_after", tool: event.tool, status: event.status, sessionID: event.sessionID });
      }),
    );

    // Event subscriber: step telemetry + cumulative shadow-USD budget guard
    const subController = new AbortController();
    void (async () => {
      try {
        for await (const ev of ctx.event.subscribe({
          types: [...SUBSCRIBED_EVENTS],
          signal: subController.signal,
        })) {
          const evAny = ev as unknown as Record<string, unknown>;
          const data = (evAny.data ?? evAny) as Record<string, unknown>;
          logEvent(opts, { kind: "session_event", type: ev.type, data });
          if (ev.type === "session.step.ended") {
            const deltaUsd = computeStepShadowUsd(
              data.tokens as Record<string, unknown> | undefined,
              opts,
              data.cost,
            );
            const chk = sm.recordShadowSpend(deltaUsd);
            if (chk.exceeded && typeof data.sessionID === "string") {
              logEvent(opts, { kind: "budget_interrupt_triggered", total_usd: chk.totalUsd, cap_usd: opts.maxEpisodeShadowUsd });
              await ctx.session.interrupt({ sessionID: data.sessionID, resume: false }).catch(() => {});
            }
          }
        }
      } catch {
        // Expected on AbortController abort during unload
      }
    })();

    return async () => {
      subController.abort();
      sm.close();
      logEvent(opts, { kind: "plugin_disposed", state: sm.getState() });
      for (const r of regs) {
        await r.dispose().catch(() => {});
      }
    };
  },
});

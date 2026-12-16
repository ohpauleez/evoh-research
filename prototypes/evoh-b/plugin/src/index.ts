/**
 * OpenCode v2.4.4 server plugin entrypoint for the EvoH Prototype A gateway.
 *
 * @remarks
 * Responsibilities (§12.1–12.2, §13):
 * 1. Observe-only capture of `http.request`, `http.response`, and `tool.execute.after`
 *    (preserving property P6: zero changes to model input in `observe` mode).
 * 2. Exact-input `session.generate` control via RPC `registerPayload` + `generate` hook.
 * 3. Deterministic zero-provider record/replay via `http.request` `event.response` (v2.4.4).
 * 4. Optional title-generation suppression via `title` hook (`event.result`) in controlled runs.
 * 5. Optional `evoh_shell` tool for improver editor sessions (`editorShell` option; see editor-shell.ts).
 *
 * OpenCode requires a default export from the plugin entrypoint.
 */
import { createHash } from "node:crypto";
import { appendFile, mkdir, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { Plugin } from "@opencode/plugin";
import type { SessionRequestMessage } from "@opencode/plugin/promise/session";
import { EvohFeatures, FORCED_SETTING_KEYS, toolResultText, type FeatureOptions } from "./features.js";
import { registerEditorShell, registerFeatureHooks } from "./register.js";
import { parseEditorShellOptions, type ParsedShellOptions } from "./editor-shell.js";
import { EvohRpc } from "./rpc.js";
import {
  GatewayState,
  boundBodyText,
  extractPayloadSentinel,
  parseGatewayMode,
  redactHeaders,
} from "./state.js";
import {
  PAYLOAD_SENTINEL_PREFIX,
  applyPayloadOptions,
  parsePayloadId,
  type CaptureRecord,
  type ExactInputMessage,
  type GatewayMode,
  type RequestKind,
} from "./types.js";

const PLUGIN_ID = "evoh-gateway";
const CAPTURE_FILENAME = "gateway-captures.jsonl";

interface ParsedPluginOptions {
  readonly mode: GatewayMode;
  readonly suppressTitles: boolean;
  readonly captureDir: string | undefined;
  readonly features: Omit<FeatureOptions, "directory"> | undefined;
  readonly editorShell: ParsedShellOptions | undefined;
}

/** Default `evoh` CLI: the prototype's virtualenv next to this plugin directory. */
const DEFAULT_EVOH_COMMAND = fileURLToPath(new URL("../../.venv/bin/evoh", import.meta.url));

function optString(raw: Record<string, unknown> | undefined, key: string): string | undefined {
  const v = raw?.[key];
  return typeof v === "string" && v.length > 0 ? v : undefined;
}

function parseFeatureOptions(raw: Record<string, unknown> | undefined): Omit<FeatureOptions, "directory"> | undefined {
  if (raw?.["features"] !== true) {
    return undefined;
  }
  // Controlled runs pin the profile, arm and capture; daily use leaves them to `.evoh/config.toml`.
  const forced: Record<string, unknown> = {};
  for (const key of FORCED_SETTING_KEYS) {
    if (raw[key] !== undefined) forced[key] = raw[key];
  }
  const idle = raw["idleMinutes"];
  return {
    evohCommand: optString(raw, "evohCommand") ?? DEFAULT_EVOH_COMMAND,
    dataRoot: optString(raw, "dataRoot"),
    forced: Object.keys(forced).length > 0 ? forced : undefined,
    execStore: optString(raw, "execStore"),
    execScope: optString(raw, "execScope"),
    execSnapshot: optString(raw, "execSnapshot"),
    policies: optString(raw, "policies"),
    secretPath: optString(raw, "secretPath"),
    idleMinutesOverride: typeof idle === "number" && idle > 0 && idle <= 24 * 60 ? idle : undefined,
    compaction: raw["compaction"] === "state" ? "state" : "default",
  };
}

function parsePluginOptions(raw: Record<string, unknown> | undefined): ParsedPluginOptions {
  const rawMode = typeof raw?.["mode"] === "string" ? raw["mode"] : "observe";
  const parsedMode = parseGatewayMode(rawMode);
  const mode: GatewayMode = parsedMode.ok ? parsedMode.value : "observe";
  const suppressTitles = typeof raw?.["suppressTitles"] === "boolean" ? raw["suppressTitles"] : true;
  const captureDir =
    typeof raw?.["captureDir"] === "string" && raw["captureDir"].length > 0
      ? raw["captureDir"]
      : undefined;
  return {
    mode,
    suppressTitles,
    captureDir,
    features: parseFeatureOptions(raw),
    editorShell: parseEditorShellOptions(raw?.["editorShell"]),
  };
}

function sha256Hex(value: string): string {
  return createHash("sha256").update(value, "utf8").digest("hex");
}

/**
 * Extract system/developer prompt texts from OpenAI Chat Completions (`messages[]`),
 * OpenAI Responses API (`instructions` / `input[]`), and Anthropic (`system`) request bodies.
 */
function extractSystemPrompts(obj: Record<string, unknown>): readonly string[] {
  const out: string[] = [];
  if (typeof obj["system"] === "string") {
    out.push(obj["system"]);
  } else if (Array.isArray(obj["system"])) {
    out.push(JSON.stringify(obj["system"]));
  }
  if (typeof obj["instructions"] === "string") {
    out.push(obj["instructions"]);
  }
  const msgArrays = [obj["messages"], obj["input"]];
  for (const candidate of msgArrays) {
    if (!Array.isArray(candidate)) {
      continue;
    }
    for (const item of candidate) {
      if (!isRecord(item)) {
        continue;
      }
      const role = typeof item["role"] === "string" ? item["role"].toLowerCase() : "";
      if (role === "system" || role === "developer") {
        const content = item["content"];
        out.push(typeof content === "string" ? content : JSON.stringify(content ?? ""));
      }
    }
  }
  return out;
}

/**
 * Extract a deterministic scaffolding hash from an outgoing provider HTTP JSON body
 * (model + all system/developer instructions + tool schemas, excluding per-turn user/assistant history)
 * for P6 verification across OpenAI Chat, OpenAI Responses, and Anthropic wire formats.
 */
export function computeScaffoldingHash(bodyText: string): string {
  try {
    const parsed: unknown = JSON.parse(bodyText);
    if (typeof parsed !== "object" || parsed === null) {
      return sha256Hex(bodyText);
    }
    const obj = parsed as Record<string, unknown>;
    const scaffolding: Record<string, unknown> = {
      model: obj["model"] ?? null,
      systemPrompts: extractSystemPrompts(obj),
      tools: obj["tools"] ?? null,
    };
    return sha256Hex(JSON.stringify(scaffolding));
  } catch {
    return sha256Hex(bodyText);
  }
}

async function persistCapture(
  captureDir: string | undefined,
  record: CaptureRecord,
  fullBody?: { readonly truncated: boolean; readonly text: string },
): Promise<void> {
  if (captureDir === undefined) {
    return;
  }
  await mkdir(captureDir, { recursive: true });
  let line: CaptureRecord & { readonly bodyFile?: string } = record;
  // The in-memory capture is bounded (RPC payloads); the on-disk record keeps the COMPLETE body in a
  // side file so replay fixtures and audits never depend on the bound (§12.2).
  if (fullBody !== undefined && fullBody.truncated) {
    const bodyDir = join(captureDir, "bodies");
    await mkdir(bodyDir, { recursive: true });
    const rel = join("bodies", `${record.kind}-${String(record.sequence)}.txt`);
    await writeFile(join(captureDir, rel), fullBody.text, "utf8");
    line = { ...record, bodyFile: rel };
  }
  await appendFile(join(captureDir, CAPTURE_FILENAME), `${JSON.stringify(line)}\n`, "utf8");
}

function extractPromptTextFromMessages(messages: readonly SessionRequestMessage[]): string {
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const msg = messages[index];
    if (msg === undefined || msg.role !== "user") {
      continue;
    }
    const parts: string[] = [];
    for (const part of msg.content) {
      if (part.type === "text") {
        parts.push(part.text);
      }
    }
    if (parts.length > 0) {
      return parts.join("\n");
    }
  }
  return "";
}

function buildExactMessage(msg: ExactInputMessage): SessionRequestMessage {
  return {
    role: msg.role,
    content: [{ type: "text", text: msg.text }],
  } as unknown as SessionRequestMessage;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isRequestKind(value: unknown): value is RequestKind {
  return value === "primary" || value === "compaction" || value === "title" || value === "generate";
}

function parseExactMessages(raw: unknown): readonly ExactInputMessage[] | undefined {
  if (!Array.isArray(raw)) {
    return undefined;
  }
  const out: ExactInputMessage[] = [];
  for (const item of raw) {
    if (!isRecord(item)) {
      return undefined;
    }
    const role = item["role"];
    const text = item["text"];
    if ((role !== "user" && role !== "assistant") || typeof text !== "string") {
      return undefined;
    }
    out.push({ role, text });
  }
  return out;
}

function parseStringRecord(raw: unknown): Readonly<Record<string, string>> {
  if (!isRecord(raw)) {
    return {};
  }
  const out: Record<string, string> = {};
  for (const [k, v] of Object.entries(raw)) {
    if (typeof v === "string") {
      out[k] = v;
    }
  }
  return out;
}

const evohGatewayPlugin = Plugin.define({
  id: PLUGIN_ID,
  async setup(ctx) {
    const opts = parsePluginOptions(ctx.options);
    const state = new GatewayState(opts.mode, opts.suppressTitles);
    const replayedKeys = new Set<string>();
    const features =
      opts.features !== undefined
        ? new EvohFeatures(ctx, state, { ...opts.features, directory: ctx.location.directory })
        : undefined;

    const rpcReg = await ctx.rpc.register(EvohRpc, {
      health: async () => ({
        pluginId: PLUGIN_ID,
        ...state.health(),
        editorShell: opts.editorShell === undefined ? "off" : opts.editorShell.ok ? "enabled" : "misconfigured",
      }),
      setMode: async (rawInput, rpcCtx) => {
        const input = isRecord(rawInput) ? rawInput : {};
        const rawMode = typeof input["mode"] === "string" ? input["mode"] : "";
        const parsed = parseGatewayMode(rawMode);
        if (!parsed.ok) {
          return rpcCtx.error("invalid_mode", `Unsupported mode: ${rawMode}`, { mode: rawMode });
        }
        const suppressTitles =
          typeof input["suppressTitles"] === "boolean" ? input["suppressTitles"] : undefined;
        state.setMode(parsed.value, suppressTitles);
        return { mode: state.getMode(), suppressTitles: state.shouldSuppressTitles() };
      },
      registerPayload: async (rawInput, rpcCtx) => {
        const input = isRecord(rawInput) ? rawInput : {};
        const rawId = typeof input["id"] === "string" ? input["id"] : "";
        const idResult = parsePayloadId(rawId);
        if (!idResult.ok) {
          return rpcCtx.error("invalid_payload", "Invalid payload id", { reason: idResult.error });
        }
        const rawSystem = input["system"];
        if (!Array.isArray(rawSystem) || !rawSystem.every((s) => typeof s === "string")) {
          return rpcCtx.error("invalid_payload", "system must be an array of strings", {
            reason: "invalid_system",
          });
        }
        const messages = parseExactMessages(input["messages"]);
        if (messages === undefined) {
          return rpcCtx.error("invalid_payload", "messages must be role/text entries", {
            reason: "invalid_messages",
          });
        }
        const sessionID =
          typeof input["sessionID"] === "string" && input["sessionID"].length > 0
            ? input["sessionID"]
            : undefined;
        const options = isRecord(input["options"]) ? input["options"] : {};
        const registered = state.registerPayload({
          id: idResult.value,
          sessionID,
          system: rawSystem,
          messages,
          options,
          registeredAtMs: Date.now(),
        });
        if (!registered.ok) {
          return rpcCtx.error("invalid_payload", registered.error.code, {
            reason: registered.error.code,
          });
        }
        return {
          registered: true,
          id: idResult.value,
          sentinel: `${PAYLOAD_SENTINEL_PREFIX}${idResult.value}`,
        };
      },
      registerReplay: async (rawInput, rpcCtx) => {
        const input = isRecord(rawInput) ? rawInput : {};
        const ruleID = typeof input["ruleID"] === "string" ? input["ruleID"] : "";
        const status = typeof input["status"] === "number" ? input["status"] : -1;
        const body = typeof input["body"] === "string" ? input["body"] : "";
        const uses = typeof input["uses"] === "number" ? input["uses"] : 1;
        if (ruleID.length === 0) {
          return rpcCtx.error("invalid_replay", "ruleID must be non-empty", {
            reason: "empty_rule_id",
          });
        }
        const registered = state.registerReplay({
          ruleID,
          sessionID: typeof input["sessionID"] === "string" ? input["sessionID"] : undefined,
          kind: isRequestKind(input["kind"]) ? input["kind"] : undefined,
          urlContains: typeof input["urlContains"] === "string" ? input["urlContains"] : undefined,
          bodyContains:
            typeof input["bodyContains"] === "string" ? input["bodyContains"] : undefined,
          status,
          headers: parseStringRecord(input["headers"]),
          body,
          remainingUses: uses,
        });
        if (!registered.ok) {
          return rpcCtx.error("invalid_replay", registered.error.code, {
            reason: registered.error.code,
          });
        }
        return { registered: true, ruleID, activeRules: registered.value };
      },
      clearReplay: async () => ({ cleared: state.clearReplay() }),
      getCaptures: async (rawInput) => {
        const input = isRecord(rawInput) ? rawInput : {};
        const sessionID = typeof input["sessionID"] === "string" ? input["sessionID"] : undefined;
        const sinceSequence =
          typeof input["sinceSequence"] === "number" ? input["sinceSequence"] : undefined;
        const result = state.getCaptures(sessionID, sinceSequence);
        return {
          droppedCaptures: result.droppedCaptures,
          captures: result.captures.map((entry) => JSON.parse(JSON.stringify(entry)) as Record<string, unknown>),
        };
      },
      clearCaptures: async () => ({ cleared: state.clearCaptures() }),
      exportReplayRules: async (rawInput) => {
        const input = isRecord(rawInput) ? rawInput : {};
        const sessionID = typeof input["sessionID"] === "string" ? input["sessionID"] : undefined;
        return { rules: state.exportReplayRules(sessionID).map((r) => ({ ...r })) };
      },
      featureStatus: async (rawInput, rpcCtx) => {
        if (features === undefined) {
          return rpcCtx.error("features_disabled", "evoh features are not enabled", { reason: "features_disabled" });
        }
        const input = isRecord(rawInput) ? rawInput : {};
        const sessionID = typeof input["sessionID"] === "string" ? input["sessionID"] : "";
        return { result: await features.status(sessionID) };
      },
      setSession: async (rawInput, rpcCtx) => {
        if (features === undefined) {
          return rpcCtx.error("features_disabled", "evoh features are not enabled", { reason: "features_disabled" });
        }
        const input = isRecord(rawInput) ? rawInput : {};
        const sessionID = typeof input["sessionID"] === "string" ? input["sessionID"] : "";
        const change: Record<string, unknown> = {};
        if (typeof input["profile"] === "string") change["profile"] = input["profile"];
        if (typeof input["capture"] === "boolean") change["capture"] = input["capture"];
        return { result: await features.setSession(sessionID, change) };
      },
      captureNow: async (rawInput, rpcCtx) => {
        if (features === undefined) {
          return rpcCtx.error("features_disabled", "evoh features are not enabled", { reason: "features_disabled" });
        }
        const input = isRecord(rawInput) ? rawInput : {};
        const sessionID = typeof input["sessionID"] === "string" ? input["sessionID"] : "";
        return { result: await features.capture(sessionID, "operator") };
      },
      dailyWorkflow: async (rawInput, rpcCtx) => {
        if (features === undefined) {
          return rpcCtx.error("features_disabled", "evoh features are not enabled", { reason: "features_disabled" });
        }
        const input = isRecord(rawInput) ? rawInput : {};
        const args = isRecord(input["args"]) ? input["args"] : {};
        return { result: await features.operatorAction(String(input["action"] ?? ""), args,
          typeof input["sessionID"] === "string" ? input["sessionID"] : undefined) };
      },
    });

    const generateReg = await ctx.session.hook("generate", (event) => {
      const promptText = extractPromptTextFromMessages(event.messages);
      const sentinel = extractPayloadSentinel(promptText);
      if (sentinel === undefined) {
        return;
      }
      const payload = state.consumePayload(sentinel, String(event.sessionID));
      if (payload === undefined) {
        return;
      }
      event.system = payload.system.map((text) => ({ type: "text", text }));
      event.messages = payload.messages.map(buildExactMessage);
      // Internal keys (`evohNoTools`, `maxOutputTokens`) are never provider options; the output limit
      // becomes the generation setting `maxTokens`, so the provider request carries it.
      applyPayloadOptions(event.options, payload.options);
      if (payload.options["evohNoTools"] === true) {
        for (const name of Object.keys(event.tools)) {
          delete event.tools[name];
        }
      }
    });

    const titleReg = await ctx.session.hook("title", (event) => {
      if (state.shouldSuppressTitles()) {
        event.result = `evoh-controlled-${String(event.sessionID).slice(0, 12)}`;
      }
    });

    const httpReqReg = await ctx.session.hook("http.request", async (event) => {
      const cloned = event.request.clone();
      const rawBody = await cloned.text();
      const bounded = boundBodyText(rawBody);
      const scaffoldingSha256 = computeScaffoldingHash(rawBody);
      const sessionID = String(event.sessionID);

      const matched = state.matchReplay({
        sessionID,
        kind: event.kind,
        url: event.request.url,
        bodyText: rawBody,
      });

      const replayed = matched !== undefined;
      if (matched !== undefined) {
        const headers = new Headers(matched.headers);
        if (!headers.has("content-type")) {
          headers.set("content-type", "application/json");
        }
        headers.set("x-evoh-replayed", "true");
        headers.set("x-evoh-replay-rule", matched.ruleID);
        event.response = new Response(matched.body, {
          status: matched.status,
          headers,
        });
        replayedKeys.add(`${sessionID}:${event.kind}:${event.request.url}`);
      } else if (state.getMode() === "replay") {
        // Fail closed in replay mode so unmatched requests can NEVER escape to a live provider (§12.2).
        const failHeaders = new Headers({
          "content-type": "application/json",
          "x-evoh-replayed": "false",
          "x-evoh-replay-miss": "true",
        });
        event.response = new Response(
          JSON.stringify({
            error: {
              message: `evoh-gateway replay fail-closed: no matching rule for kind=${event.kind} url=${event.request.url}`,
              type: "evoh_replay_miss",
            },
          }),
          { status: 400, headers: failHeaders },
        );
      }

      const capture = state.recordHttpRequest({
        timestampMs: Date.now(),
        sessionID,
        agent: String(event.agent),
        modelProviderID: String(event.model.providerID),
        modelID: String(event.model.id),
        modelVariant: event.model.variant,
        requestKind: event.kind,
        method: event.request.method,
        url: event.request.url,
        headers: redactHeaders(event.request.headers.entries()),
        bodyText: bounded.text,
        bodyTruncated: bounded.truncated,
        bodyTotalBytes: Buffer.byteLength(rawBody, "utf8"),
        scaffoldingSha256,
        replayed,
        matchedRuleID: matched?.ruleID,
      });
      await persistCapture(opts.captureDir, capture, { truncated: bounded.truncated, text: rawBody });
    });

    const httpResReg = await ctx.session.hook("http.response", async (event) => {
      const cloned = event.response.clone();
      const rawBody = await cloned.text();
      const bounded = boundBodyText(rawBody);
      const sessionID = String(event.sessionID);
      const replayKey = `${sessionID}:${event.kind}:${event.request.url}`;
      const replayed =
        event.response.headers.get("x-evoh-replayed") === "true" || replayedKeys.delete(replayKey);

      const capture = state.recordHttpResponse({
        timestampMs: Date.now(),
        sessionID,
        agent: String(event.agent),
        modelProviderID: String(event.model.providerID),
        modelID: String(event.model.id),
        modelVariant: event.model.variant,
        requestKind: event.kind,
        status: event.response.status,
        headers: redactHeaders(event.response.headers.entries()),
        bodyText: bounded.text,
        bodyTruncated: bounded.truncated,
        replayed,
      });
      await persistCapture(opts.captureDir, capture, { truncated: bounded.truncated, text: rawBody });
    });

    const toolAfterReg = await ctx.tool.hook("execute.after", async (event) => {
      // V2 delivers `result` (content/output/metadata); the earlier `output` read never matched.
      const rawOut = event.status === "completed" ? toolResultText(event.result) : undefined;
      const outputPreview = rawOut !== undefined ? rawOut.slice(0, 2_048) : undefined;
      const capture = state.recordToolExecution({
        timestampMs: Date.now(),
        sessionID: String(event.sessionID),
        agent: String(event.agent),
        messageID: String(event.messageID),
        callID: String(event.id),
        tool: event.tool,
        status: event.status,
        errorMessage: event.status === "error" ? event.error.message : undefined,
        outputPreview,
      });
      await persistCapture(opts.captureDir, capture);
      if (features !== undefined) {
        try {
          await features.onToolAfter(
            String(event.sessionID),
            event.tool,
            event.status,
            event.input,
            event.status === "completed" ? event.result : undefined,
            String(event.id),
          );
        } catch {
          // Observability fails open.
        }
      }
    });

    const featureRegs = features !== undefined ? await registerFeatureHooks(ctx, features) : [];
    // `evoh_shell` exists only in sessions configured for it (improver editors); it checks its own inputs.
    const shellRegs = opts.editorShell !== undefined ? [await registerEditorShell(ctx, opts.editorShell)] : [];

    return async () => {
      for (const reg of shellRegs) {
        await reg.dispose();
      }
      for (const reg of featureRegs.reverse()) {
        await reg.dispose();
      }
      if (features !== undefined) {
        await features.dispose();
      }
      await toolAfterReg.dispose();
      await httpResReg.dispose();
      await httpReqReg.dispose();
      await titleReg.dispose();
      await generateReg.dispose();
      await rpcReg.dispose();
    };
  },
});

export default evohGatewayPlugin;

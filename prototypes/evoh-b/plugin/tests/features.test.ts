/**
 * Deterministic tests for the evoh feature layer: helpers, the sidecar client, and per-session gating.
 */
import { EventEmitter } from "node:events";
import { PassThrough } from "node:stream";
import { describe, expect, it } from "vitest";
import {
  EVOH_TOOLS,
  EvohFeatures,
  FORCED_SETTING_KEYS,
  boundJson,
  boundText,
  compactMessages,
  compactionCheckpoint,
  composition,
  firstUserText,
  parseModelRef,
  toolResultText,
  type FeatureOptions,
} from "../src/features.js";
import { TOOL_DEFS } from "../src/register.js";
import { MAX_RESTARTS, SidecarClient, type SidecarProcess } from "../src/sidecar.js";
import { GatewayState, extractPayloadSentinel } from "../src/state.js";
import { defaultsLine, noSessionMessage, statusLine } from "../src/tui-format.js";
import { applyPayloadOptions, parseOutputLimit } from "../src/types.js";

type Handler = (method: string, params: Record<string, unknown>) => unknown;

/** In-memory sidecar: answers requests with `handler`; `undefined` means "never answer". `raw` receives every parsed line. */
function fakeProcess(handler: Handler, log: string[], raw?: Record<string, unknown>[]): SidecarProcess & { exit: () => void; send: (o: unknown) => void } {
  const stdin = new PassThrough();
  const stdout = new PassThrough();
  const stderr = new PassThrough();
  const events = new EventEmitter();
  let buf = "";
  stdin.on("data", (chunk: Buffer) => {
    buf += chunk.toString();
    let nl = buf.indexOf("\n");
    while (nl !== -1) {
      const line = buf.slice(0, nl);
      buf = buf.slice(nl + 1);
      nl = buf.indexOf("\n");
      const msg = JSON.parse(line) as Record<string, unknown>;
      raw?.push(msg);
      log.push(String(msg["method"] ?? `reply:${String(msg["reply"])}`));
      if (typeof msg["method"] !== "string" || msg["method"] === "shutdown") continue;
      const result = handler(msg["method"], (msg["params"] ?? {}) as Record<string, unknown>);
      if (result === undefined) continue;
      if (result instanceof Error) {
        stdout.write(`${JSON.stringify({ id: msg["id"], ok: false, error: { code: "verb_error", message: result.message } })}\n`);
      } else {
        stdout.write(`${JSON.stringify({ id: msg["id"], ok: true, result })}\n`);
      }
    }
  });
  return {
    stdin,
    stdout,
    stderr,
    on: (event: "exit", listener: (code: number | null) => void) => {
      events.on(event, listener);
    },
    kill: () => events.emit("exit", 0),
    exit: () => events.emit("exit", 1),
    send: (o: unknown) => stdout.write(`${JSON.stringify(o)}\n`),
  };
}

describe("helpers", () => {
  it("bounds text and JSON, parses model refs and tool results", () => {
    expect(boundText("abc", 10)).toBe("abc");
    const long = boundText("x".repeat(100) + "TAIL", 20);
    expect(long.endsWith("TAIL")).toBe(true);
    expect(long.length).toBeLessThan(80);
    expect(boundJson({ a: 1 }, 100)).toEqual({ a: 1 });
    expect(boundJson({ a: "y".repeat(500) }, 50)).toMatchObject({ truncated: true });
    expect(parseModelRef("github-copilot/gpt-6-luna#medium")).toEqual({ providerID: "github-copilot", id: "gpt-6-luna", variant: "medium" });
    expect(parseModelRef("nope")).toBeUndefined();
    expect(toolResultText({ content: [{ type: "text", text: "a" }, { type: "file", uri: "x", mime: "y" }, { type: "text", text: "b" }] })).toBe("a\nb");
    expect(toolResultText({ content: "plain" })).toBe("plain");
    expect(toolResultText({ output: { k: 1 } })).toBe('{"k":1}');
  });

  it("finds the first user text and measures composition without content", () => {
    const messages = [
      { role: "system", content: [{ type: "text", text: "sys" }] },
      { role: "user", content: [{ type: "text", text: "fix FooTest" }] },
      { role: "assistant", content: [{ type: "text", text: "ok" }] },
      { role: "tool", content: [{ type: "tool-result", result: "x".repeat(100) }] },
    ];
    expect(firstUserText(messages)).toBe("fix FooTest");
    const c = composition([{ type: "text", text: "12345" }], messages, { read: { description: "d", input: {} } });
    expect(c["systemChars"]).toBe(5);
    expect(c["toolResultChars"]).toBeGreaterThan(100);
    expect(c["toolCount"]).toBe(1);
    expect(Object.values(c).every((v) => typeof v === "number")).toBe(true);
  });

  it("compacts stored messages and builds a bounded checkpoint", () => {
    const compact = compactMessages([
      { type: "user", text: "please fix", time: { created: 1 } },
      { type: "assistant", content: [{ type: "text", text: "done" }, { type: "tool", name: "shell", id: "c1" }], cost: 0.1 },
      { type: "idle" },
    ]);
    expect(compact).toEqual([
      { role: "user", text: "please fix", time: { created: 1 } },
      { role: "assistant", text: "done", tools: [{ name: "shell", id: "c1" }], cost: 0.1, tokens: undefined, finish: undefined },
      { role: "idle" },
    ]);
    const cp = compactionCheckpoint("## Belief\n- tests: failed", [
      { role: "user", content: [{ type: "text", text: "keep the API stable" }] },
      { role: "assistant", content: [{ type: "text", text: "tried X, rejected" }] },
    ]);
    expect(cp).toContain("keep the API stable");
    expect(cp).toContain("tried X, rejected");
    expect(cp).toContain("## Belief");
  });

  it("keeps tool schemas and names in sync", () => {
    expect(TOOL_DEFS.map((d) => d.name)).toEqual([...EVOH_TOOLS]);
    expect(statusLine({ ok: false, error: "x" })).toContain("unavailable");
    expect(statusLine({ settings: { profile: "evoh-full", capture: true }, local: { omissions: ["a"] } })).toBe(
      "evoh: evoh-full, capture on, 1 omissions",
    );
    expect(defaultsLine({ ok: true, settings: null, defaults: { profile: "evoh-observe", capture: true, captured_sessions: 3 } })).toBe(
      "evoh: no session yet; new sessions start as evoh-observe, capture on (3 captured so far)",
    );
    expect(defaultsLine({ ok: false, error: "x" })).toContain("unavailable");
    expect(noSessionMessage("/evoh-profile", "evoh daily profile <name>")).toContain("send your first message");
  });
});

describe("SidecarClient", () => {
  it("round-trips requests, maps remote errors, and answers reverse calls", async () => {
    const log: string[] = [];
    let proc: ReturnType<typeof fakeProcess> | undefined;
    const client = new SidecarClient("evoh", ["sidecar"], async (method, params) => ({ echoed: method, params }), () => {
      proc = fakeProcess((method) => (method === "bad" ? new Error("nope") : { method }), log);
      return proc;
    });
    const r1 = await client.request("hello", {}, 1_000);
    expect(r1).toEqual({ ok: true, value: { method: "hello" } });
    const r2 = await client.request("bad", {}, 1_000);
    expect(r2.ok).toBe(false);
    if (!r2.ok) expect(r2.error).toMatchObject({ code: "remote", remoteCode: "verb_error", message: "nope" });
    proc?.send({ call: "c1", method: "generate", params: { x: 1 } });
    await new Promise((r) => setTimeout(r, 20));
    expect(log).toContain("reply:c1");
  });

  it("times out, fails pending requests on exit, and disables after repeated restarts", async () => {
    const log: string[] = [];
    let spawned = 0;
    let proc: ReturnType<typeof fakeProcess> | undefined;
    const client = new SidecarClient("evoh", [], async () => ({}), () => {
      spawned += 1;
      proc = fakeProcess(() => undefined, log);
      return proc;
    });
    const t = await client.request("slow", {}, 30);
    expect(t.ok ? "" : t.error.code).toBe("timeout");
    const pending = client.request("slow", {}, 5_000);
    proc?.exit();
    const e = await pending;
    expect(e.ok ? "" : e.error.code).toBe("exited");
    for (let i = 0; i < MAX_RESTARTS; i += 1) {
      const p = client.request("slow", {}, 5_000);
      proc?.exit();
      await p;
    }
    const last = await client.request("hello", {}, 100);
    expect(last.ok ? "" : last.error.code).toBe("unavailable");
    expect(client.isDisabled()).toBe(true);
    expect(spawned).toBe(MAX_RESTARTS);
  });
});

describe("EvohFeatures context gating", () => {
  const opts: FeatureOptions = {
    evohCommand: "evoh",
    directory: "/tmp/repo",
    dataRoot: undefined,
    forced: undefined,
    execStore: undefined,
    execScope: undefined,
    execSnapshot: undefined,
    policies: undefined,
    secretPath: undefined,
    idleMinutesOverride: undefined,
    compaction: "default",
  };
  const allTools = (): Record<string, unknown> => Object.fromEntries([...EVOH_TOOLS, "read", "shell"].map((n) => [n, { description: n, input: {} }]));

  function make(
    profileOf: (sid: string) => Record<string, unknown> | undefined,
    blocks: readonly Record<string, unknown>[] = [{ key: "evoh.state", text: "STATE" }],
    protocol = 3,
  ): { f: EvohFeatures; log: string[] } {
    const log: string[] = [];
    const f = new EvohFeatures({} as never, new GatewayState("observe", true), opts, () =>
      fakeProcess((method, params) => {
        // The sidecar's reply shape (core/sidecar.py hello): its protocol, and whether it accepted ours.
        if (method === "hello") return { protocol, daily_protocol: protocol, pluginAccepted: protocol === 3 && params["protocol"] === 3 };
        if (method === "session.open") return profileOf(String(params["sessionID"]));
        // As the sidecar does, render carries the session's current tools.
        if (method === "session.render") return { blocks, tools: profileOf(String(params["sessionID"]))?.["tools"] ?? [] };
        return {};
      }, log),
    );
    return { f, log };
  }

  it("stock sessions lose every evoh tool and never call render", async () => {
    const { f, log } = make(() => ({ profile: "stock", tools: [], capture: false, features: {} }));
    const event = { sessionID: "s1", system: [] as unknown[], messages: [], tools: allTools() };
    await f.onContext(event);
    expect(Object.keys(event.tools).sort()).toEqual(["read", "shell"]);
    expect(event.system).toEqual([]);
    // The handshake is the first line of every sidecar process; the stock session itself only opens.
    expect(log).toEqual(["hello", "session.open"]);
  });

  it("views sessions get their blocks and only their allowed tools", async () => {
    const { f, log } = make(() => ({ profile: "evoh-views", tools: ["evoh_track", "evoh_commit"], capture: true, features: { views: true, capture: true } }));
    const event = { sessionID: "s2", system: [] as unknown[], messages: [{ role: "user", content: [{ type: "text", text: "go" }] }], tools: allTools() };
    await f.onContext(event);
    expect(Object.keys(event.tools).sort()).toEqual(["evoh_commit", "evoh_track", "read", "shell"]);
    expect(event.system).toEqual([{ type: "text", text: "STATE" }]);
    expect(log).toEqual(["hello", "session.open", "session.render"]);
  });

  it("refuses an older sidecar clearly for views as well as memory", async () => {
    const { f, log } = make(() => ({ profile: "evoh-views", tools: ["evoh_track"], capture: true,
      features: { views: true, capture: true } }), undefined, 2);
    const event = { sessionID: "old", system: [] as unknown[], messages: [], tools: allTools() };
    await f.onContext(event);
    expect(event.system).toEqual([]);
    expect(Object.keys(event.tools).sort()).toEqual(["read", "shell"]);
    expect(log).toEqual(["hello", "session.open"]);
    expect(f.health().dailyProtocolError).toContain("protocol 2");
    expect(f.health().protocolState).toBe("mismatch");
    expect(f.health().renderFailures).toBe(1);
  });

  it("tail blocks go after the history as one system message; once-per-session blocks stay in the system prompt", async () => {
    const views = { profile: "evoh-views", tools: [], capture: false, features: { views: true } };
    const { f } = make(() => views, [
      { key: "evoh.experience", text: "LESSONS", placement: "system" },
      { key: "evoh.state", text: "STATE", placement: "tail" },
      { key: "evoh.anchor", text: "ANCHOR", placement: "tail" },
    ]);
    const history = [
      { role: "user", content: [{ type: "text", text: "go" }] },
      { role: "tool", content: [{ type: "tool-result", id: "c1", name: "read", result: "x" }] },
    ];
    const event = { sessionID: "s5", system: [{ type: "text", text: "BASE" }] as unknown[], messages: [...history] as unknown[], tools: allTools() };
    await f.onContext(event);
    expect(event.system).toEqual([{ type: "text", text: "BASE" }, { type: "text", text: "LESSONS" }]);
    expect(event.messages.slice(0, 2)).toEqual(history);
    expect(event.messages).toHaveLength(3);
    const last = event.messages[2] as { role: string; content: { type: string; text: string }[] };
    expect(last.role).toBe("system");
    expect(last.content[0]?.text).toMatch(/not a user request\)\.\n\nSTATE\n\nANCHOR$/);
  });

  it("an unreachable sidecar removes evoh tools and adds nothing (fail visible, never blocking)", async () => {
    const { f } = make(() => undefined);
    const event = { sessionID: "s3", system: [] as unknown[], messages: [], tools: allTools() };
    const started = Date.now();
    await f.onContext(event);
    expect(Date.now() - started).toBeLessThan(5_000);
    expect(Object.keys(event.tools).sort()).toEqual(["read", "shell"]);
    expect(event.system).toEqual([]);
    // The breaker is open: the next session's model call is not delayed by another timeout.
    const again = { sessionID: "s4", system: [] as unknown[], messages: [], tools: allTools() };
    const t1 = Date.now();
    await f.onContext(again);
    expect(Date.now() - t1).toBeLessThan(200);
    expect(Object.keys(again.tools).sort()).toEqual(["read", "shell"]);
  }, 10_000);
});

describe("output limits and forced settings", () => {
  it("maps maxOutputTokens to the generation setting maxTokens and never forwards internal keys", () => {
    const target: Record<string, unknown> = { temperature: 0 };
    applyPayloadOptions(target, { evohNoTools: true, maxOutputTokens: 64, reasoningEffort: "low" });
    expect(target).toEqual({ temperature: 0, maxTokens: 64, reasoningEffort: "low" });
    const tighter: Record<string, unknown> = { maxTokens: 32 };
    applyPayloadOptions(tighter, { maxOutputTokens: 64 });
    expect(tighter["maxTokens"]).toBe(32);
    const explicit: Record<string, unknown> = {};
    applyPayloadOptions(explicit, { maxTokens: 500, maxOutputTokens: 100 });
    expect(explicit["maxTokens"]).toBe(100);
    for (const bad of [0, -3, "64", Number.NaN, 2_000_000, true]) {
      const t: Record<string, unknown> = {};
      applyPayloadOptions(t, { maxOutputTokens: bad });
      expect(t).toEqual({});
    }
    expect(parseOutputLimit(12.7)).toBe(12);
  });

  it("whitelists the exec_readonly and c12 forced settings", () => {
    expect(FORCED_SETTING_KEYS).toContain("exec_readonly");
    expect(FORCED_SETTING_KEYS).toContain("c12");
  });

  it("whitelists the C11 locality ablation setting (program_locality, LID-5)", () => {
    expect(FORCED_SETTING_KEYS).toContain("program_locality");
  });

  it("reverse generate carries the sidecar's output limit to the role request and keeps unknown cost null", async () => {
    const gw = new GatewayState("observe", true);
    const applied: Record<string, unknown>[] = [];
    let costOut: unknown = undefined;
    const ctx = {
      session: {
        create: async () => ({ id: "ses_role1" }),
        generate: async (input: { sessionID: string; prompt: string }) => {
          const id = extractPayloadSentinel(input.prompt);
          const payload = id === undefined ? undefined : gw.consumePayload(id, input.sessionID);
          const options: Record<string, unknown> = {};
          if (payload !== undefined) applyPayloadOptions(options, payload.options);
          applied.push(options);
          return costOut === undefined ? { text: "OVERLOAD", tokens: { output: 3 } } : { text: "OVERLOAD", tokens: { output: 3 }, cost: costOut };
        },
      },
    };
    const log: string[] = [];
    const raw: Record<string, unknown>[] = [];
    let proc: ReturnType<typeof fakeProcess> | undefined;
    const opts: FeatureOptions = {
      evohCommand: "evoh", directory: "/tmp/repo", dataRoot: undefined, forced: undefined, execStore: undefined, execScope: undefined,
      execSnapshot: undefined, policies: undefined, secretPath: undefined, idleMinutesOverride: undefined, compaction: "default",
    };
    const f = new EvohFeatures(ctx as never, gw, opts, () => {
      proc = fakeProcess((method) => (method === "session.open" ? { profile: "stock", tools: [], capture: false, features: {} } : {}), log, raw);
      return proc;
    });
    await f.session("s1");
    const params = { role: "program_sub", model: "evoh-mock/mock-model", system: ["s"], messages: [{ role: "user", text: "q" }], maxOutputTokens: 64 };
    proc?.send({ call: "c1", method: "generate", params });
    await new Promise((r) => setTimeout(r, 30));
    costOut = 0.004;
    proc?.send({ call: "c2", method: "generate", params: { ...params, maxOutputTokens: undefined } });
    await new Promise((r) => setTimeout(r, 30));
    expect(applied).toEqual([{ maxTokens: 64 }, {}]);
    const replies = raw.filter((m) => m["reply"] !== undefined);
    expect(replies.map((m) => m["ok"])).toEqual([true, true]);
    const r1 = replies[0]?.["result"] as Record<string, unknown>;
    const r2 = replies[1]?.["result"] as Record<string, unknown>;
    expect(r1["cost"]).toBeNull();
    expect(r1["maxOutputTokens"]).toBe(64);
    expect(r2["cost"]).toBe(0.004);
    expect(r2["maxOutputTokens"]).toBeNull();
    expect(f.isOwnSession("ses_role1")).toBe(true);
  });
});

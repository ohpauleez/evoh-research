/**
 * Q2a C11 program hooks at the plugin edge: the hook forced settings pass the allowlist, every programs session forwards
 * shell results (with or without hooks: `h0p` and `h0p-nohooks` send the same calls apart from `session.hooks`), a
 * failed test command runs the queued hook (`session.hooks`) before `tool.execute.after` resolves (so before the next
 * model request), the idle hook runs the finish hook before it returns (so before the session goes idle), sessions
 * without hooks make no hook calls, and a slow hook never opens the degraded window. The sidecar is an in-memory fake
 * speaking core/sidecar.py's shapes.
 */
import { EventEmitter } from "node:events";
import { PassThrough } from "node:stream";
import { describe, expect, it } from "vitest";
import { EvohFeatures, FORCED_SETTING_KEYS, type FeatureOptions } from "../src/features.js";
import type { SidecarProcess } from "../src/sidecar.js";
import { GatewayState } from "../src/state.js";

type Handler = (method: string, params: Record<string, unknown>) => unknown;

/** A fake sidecar: each request is answered by `handler`, after `delayMs` for `session.hooks`; `undefined` never answers. */
function fakeProcess(handler: Handler, raw: Record<string, unknown>[], events: string[], delayMs = 0): SidecarProcess {
  const stdin = new PassThrough();
  const stdout = new PassThrough();
  const emitter = new EventEmitter();
  let buf = "";
  stdin.on("data", (chunk: Buffer) => {
    buf += chunk.toString();
    let nl = buf.indexOf("\n");
    while (nl !== -1) {
      const msg = JSON.parse(buf.slice(0, nl)) as Record<string, unknown>;
      buf = buf.slice(nl + 1);
      nl = buf.indexOf("\n");
      raw.push(msg);
      const method = msg["method"];
      if (typeof method !== "string" || method === "shutdown") continue;
      const result = handler(method, (msg["params"] ?? {}) as Record<string, unknown>);
      if (result === undefined) continue;
      const send = (): void => {
        events.push(`reply:${method}`);
        stdout.write(`${JSON.stringify({ id: msg["id"], ok: true, result })}\n`);
      };
      if (method === "session.hooks" && delayMs > 0) setTimeout(send, delayMs);
      else send();
    }
  });
  return {
    stdin, stdout, stderr: new PassThrough(),
    on: (event: "exit", listener: (code: number | null) => void) => { emitter.on(event, listener); },
    kill: () => emitter.emit("exit", 0),
  };
}

const HELLO_OK = { protocol: 3, daily_protocol: 3, pluginAccepted: true, pluginError: null, harnessGeneration: 0 };
const PROGRAMS_ONLY = { profile: "stock", tools: ["evoh_program"], capture: false, features: { programs: true }, harnessGeneration: 0 };
const BOTH = ["finish_requested", "test_command_failed"];
const opts: FeatureOptions = {
  evohCommand: "evoh", directory: "/tmp/repo", dataRoot: undefined, forced: { profile: "stock+programs" }, execStore: undefined,
  execScope: undefined, execSnapshot: undefined, policies: undefined, secretPath: undefined, idleMinutesOverride: undefined,
  compaction: "default",
};
const FAILED = { id: "belief:tests:1", kind: "tests", status: "failed", summary: "1 failed of 1" };

function setup(triggers: string[], observe: Record<string, unknown>, delayMs = 0): {
  f: EvohFeatures; raw: Record<string, unknown>[]; events: string[];
} {
  const raw: Record<string, unknown>[] = [];
  const events: string[] = [];
  const f = new EvohFeatures({} as never, new GatewayState("observe", true), opts, () => fakeProcess((m) => {
    if (m === "hello") return HELLO_OK;
    if (m === "session.open") return { ...PROGRAMS_ONLY, hookTriggers: triggers };
    if (m === "session.observe") return observe;
    if (m === "session.hooks") return { active: true, ran: [], harnessGeneration: 0 };
    return { idleMinutes: 30 };
  }, raw, events, delayMs));
  return { f, raw, events };
}

const sent = (raw: Record<string, unknown>[], method: string): Record<string, unknown>[] =>
  raw.filter((m) => m["method"] === method).map((m) => m["params"] as Record<string, unknown>);

describe("C11 hooks (Q2a)", () => {
  it("lets the c11_hooks, c10_active, c11_hooks_sha256, run_wall_s and baseline_failing_tests forced settings through", () => {
    expect(FORCED_SETTING_KEYS).toContain("c11_hooks");
    expect(FORCED_SETTING_KEYS).toContain("c10_active");
    expect(FORCED_SETTING_KEYS).toContain("c11_hooks_sha256");
    expect(FORCED_SETTING_KEYS).toContain("run_wall_s");
    expect(FORCED_SETTING_KEYS).toContain("baseline_failing_tests");
  });

  it("runs the queued test-failure hook before tool.execute.after resolves, even without views or capture", async () => {
    const { f, raw, events } = setup(BOTH, { beliefIds: [FAILED.id], verification: [FAILED], hooksPending: 1, harnessGeneration: 0 }, 30);
    await f.onToolAfter("ses", "bash", "completed", { command: "./mvnw -o -q test" }, { content: "[ERROR] BUILD FAILURE", metadata: { exit: 1 } }, "c1");
    // Resolved only after the sidecar answered session.hooks: the next model request sees the hook's result.
    expect(events).toContain("reply:session.hooks");
    expect(sent(raw, "session.observe")).toHaveLength(1);
    expect(sent(raw, "session.hooks")).toEqual([{ sessionID: "ses", event: "observed" }]);
    expect(f.health()).toMatchObject({ hookRuns: 1, hookFailures: 0 });
  });

  it("does not call session.hooks when the observation queued nothing", async () => {
    const { f, raw } = setup(BOTH, { beliefIds: [], verification: [], hooksPending: 0, harnessGeneration: 0 });
    await f.onToolAfter("ses", "bash", "completed", { command: "ls" }, { content: "a" }, "c1");
    expect(sent(raw, "session.observe")).toHaveLength(1);
    expect(sent(raw, "session.hooks")).toEqual([]);
  });

  it("runs the finish hook inside the idle hook, before it returns", async () => {
    const { f, raw, events } = setup(BOTH, {}, 30);
    await f.onIdle("ses");
    expect(sent(raw, "session.hooks")).toEqual([{ sessionID: "ses", event: "finish_requested" }]);
    expect(events).toContain("reply:session.hooks");
  });

  it("forwards shell results but makes no hook calls for a programs session without hooks", async () => {
    const { f, raw } = setup([], { beliefIds: [FAILED.id], verification: [FAILED], harnessGeneration: 0 });
    await f.onToolAfter("ses", "bash", "completed", { command: "./mvnw -o -q test" }, { content: "x", metadata: { exit: 1 } }, "c1");
    await f.onIdle("ses");
    expect(sent(raw, "session.observe")).toHaveLength(1);
    expect(sent(raw, "session.hooks")).toEqual([]);
  });

  it("only a finish trigger: the idle hook runs it; shell results are forwarded as in any programs session", async () => {
    const { f, raw } = setup(["finish_requested"], { beliefIds: [], verification: [], harnessGeneration: 0 });
    await f.onToolAfter("ses", "bash", "completed", { command: "./mvnw -o -q test" }, { content: "x", metadata: { exit: 1 } }, "c1");
    await f.onIdle("ses");
    expect(sent(raw, "session.observe")).toHaveLength(1);
    expect(sent(raw, "session.hooks").map((p) => p["event"])).toEqual(["finish_requested"]);
  });

  it("h0p and h0p-nohooks send the sidecar the same calls apart from session.hooks", async () => {
    // A programs session's saved tool outputs are inputs of its own evoh_program calls, so they must reach the sidecar
    // whatever the hook setting: the two arms may differ only in the hooks.
    const streams: string[][] = [];
    for (const triggers of [BOTH, []]) {
      const raw: Record<string, unknown>[] = [];
      const f = new EvohFeatures({} as never, new GatewayState("observe", true), opts, () => fakeProcess((m, p) => {
        if (m === "hello") return HELLO_OK;
        if (m === "session.open") return { ...PROGRAMS_ONLY, hookTriggers: triggers };
        if (m === "session.observe") {
          const failed = JSON.stringify(p["input"]).includes("mvnw"); // the sidecar queues the hook only for that one
          return { beliefIds: [FAILED.id], verification: [FAILED], harnessGeneration: 0,
            ...(triggers.length > 0 ? { hooksPending: failed ? 1 : 0 } : {}) };
        }
        if (m === "session.hooks") return { active: true, ran: [], harnessGeneration: 0 };
        return { idleMinutes: 30 };
      }, raw, []));
      const output = "[ERROR] BUILD FAILURE\n...output truncated...\n[full output saved to /tmp/opencode-tool-output/tool_1]";
      await f.onToolAfter("ses", "bash", "completed", { command: "./mvnw -o -q test" }, { content: output, metadata: { exit: 1 } }, "c1");
      await f.onToolAfter("ses", "bash", "completed", { command: "ls" }, { content: "pom.xml", metadata: { exit: 0 } }, "c2");
      await f.onIdle("ses");
      const hooks = sent(raw, "session.hooks").map((p) => p["event"]);
      expect(hooks).toEqual(triggers.length > 0 ? ["observed", "finish_requested"] : []);
      streams.push(raw.filter((m) => m["method"] !== "session.hooks").map((m) => {
        const { at: _at, endedAt: _end, startedAt: _start, ...params } = (m["params"] ?? {}) as Record<string, unknown>;
        return JSON.stringify([m["method"], params]);
      }));
    }
    const [on, off] = streams as [string[], string[]];
    expect(on).toEqual(off);
    expect(off.filter((s) => s.includes("session.observe"))).toHaveLength(2);
    expect(off.some((s) => s.includes("/tmp/opencode-tool-output/tool_1"))).toBe(true); // the saved output reaches it
  });

  it("a hook that times out is counted and never degrades the session's other features", async () => {
    const raw: Record<string, unknown>[] = [];
    const events: string[] = [];
    const f = new EvohFeatures({} as never, new GatewayState("observe", true), opts, () => fakeProcess((m) => {
      if (m === "hello") return HELLO_OK;
      if (m === "session.open") return { ...PROGRAMS_ONLY, hookTriggers: BOTH };
      if (m === "session.hooks") return undefined; // never answers
      if (m === "session.render") return { blocks: [{ text: "AFTER", placement: "tail" }], tools: ["evoh_program"], harnessGeneration: 0 };
      return {};
    }, raw, events));
    // A real hook is bounded by the program's limits; the test shortens the plugin's wait.
    type Req = (m: string, p: unknown, t: number) => Promise<unknown>;
    const client = (f as unknown as { sidecar: { request: Req } }).sidecar;
    const original: Req = client.request.bind(client);
    client.request = async (m, p, t) => await original(m, p, m === "session.hooks" ? 20 : t);
    await f.onIdle("ses");
    expect(f.health()).toMatchObject({ hookRuns: 1, hookFailures: 1 });
    const ctx = { sessionID: "ses", system: [] as unknown[], messages: [{ role: "user", content: "go" }] as unknown[], tools: { evoh_program: {} } };
    await f.onContext(ctx);
    expect(JSON.stringify(ctx.messages)).toContain("AFTER"); // the next render still runs (no degraded window)
  });
});

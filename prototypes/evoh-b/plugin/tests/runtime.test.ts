/**
 * P2 runtime regressions (improve-daily-fixes.md §4 P2): protocol negotiation and recovery (H8, P2-M3),
 * A1 tool-event records and observe parameters, unload capture selection (P2-M2), tool refresh after a
 * reload (P2-M4), status and tool descriptions (P2-L3, P2-L5). The sidecar is an in-memory fake speaking
 * the reply shapes of core/sidecar.py.
 */
import { EventEmitter } from "node:events";
import { PassThrough } from "node:stream";
import { afterEach, describe, expect, it, vi } from "vitest";
import { EVOH_TOOLS, EvohFeatures, PLUGIN_PROTOCOL, helloVerdict, savedOutputPaths, type FeatureOptions } from "../src/features.js";
import { CONTROLLED_DESCRIPTIONS, TOOL_DEFS, toolDescription } from "../src/register.js";
import { SidecarClient, type SidecarProcess } from "../src/sidecar.js";
import { GatewayState } from "../src/state.js";
import { schedulerLines } from "../src/tui-format.js";

type Reply = unknown | Error | undefined;
type Handler = (method: string, params: Record<string, unknown>) => Reply;
type Fake = SidecarProcess & { exit: () => void };

/** One fake sidecar process: every parsed line goes to `raw`; `undefined` from the handler means "never answer". */
function fakeProcess(handler: Handler, raw: Record<string, unknown>[]): Fake {
  const stdin = new PassThrough();
  const stdout = new PassThrough();
  const events = new EventEmitter();
  let buf = "";
  stdin.on("data", (chunk: Buffer) => {
    buf += chunk.toString();
    let nl = buf.indexOf("\n");
    while (nl !== -1) {
      const msg = JSON.parse(buf.slice(0, nl)) as Record<string, unknown>;
      buf = buf.slice(nl + 1);
      nl = buf.indexOf("\n");
      raw.push(msg);
      if (typeof msg["method"] !== "string" || msg["method"] === "shutdown") continue;
      const result = handler(msg["method"], (msg["params"] ?? {}) as Record<string, unknown>);
      if (result === undefined) continue;
      stdout.write(`${JSON.stringify(result instanceof Error
        ? { id: msg["id"], ok: false, error: { code: "internal", message: result.message } }
        : { id: msg["id"], ok: true, result })}\n`);
    }
  });
  return {
    stdin, stdout, stderr: new PassThrough(),
    on: (event: "exit", listener: (code: number | null) => void) => { events.on(event, listener); },
    kill: () => events.emit("exit", 0),
    exit: () => events.emit("exit", 1),
  };
}

const HELLO_OK = { protocol: 3, daily_protocol: 3, pluginAccepted: true, pluginError: null, harnessGeneration: 0 };
const VIEWS = { profile: "evoh-views", tools: ["evoh_track", "evoh_commit"], capture: true, features: { views: true, capture: true }, harnessGeneration: 0 };

const opts: FeatureOptions = {
  evohCommand: "evoh", directory: "/tmp/repo", dataRoot: undefined, forced: undefined, execStore: undefined, execScope: undefined,
  execSnapshot: undefined, policies: undefined, secretPath: undefined, idleMinutesOverride: undefined, compaction: "default",
};

const allTools = (): Record<string, unknown> => Object.fromEntries([...EVOH_TOOLS, "read", "shell"].map((n) => [n, { description: n, input: {} }]));
const methods = (raw: Record<string, unknown>[]): string[] => raw.map((m) => String(m["method"] ?? `reply:${String(m["reply"])}`));

/** Features over a sequence of fake processes (one handler per spawn; the last one repeats). */
function features(handlers: Handler[], ctx: unknown = {}): { f: EvohFeatures; raw: Record<string, unknown>[]; procs: Fake[] } {
  const raw: Record<string, unknown>[] = [];
  const procs: Fake[] = [];
  const f = new EvohFeatures(ctx as never, new GatewayState("observe", true), opts, () => {
    const proc = fakeProcess(handlers[Math.min(procs.length, handlers.length - 1)] as Handler, raw);
    procs.push(proc);
    return proc;
  });
  return { f, raw, procs };
}

const event = (sid: string) => ({ sessionID: sid, system: [] as unknown[], messages: [{ role: "user", content: [{ type: "text", text: "go" }] }] as unknown[], tools: allTools() });

afterEach(() => {
  vi.restoreAllMocks();
});

describe("protocol negotiation (H8, P2-M3)", () => {
  it("states the verdict for every reply shape", () => {
    expect(helloVerdict(HELLO_OK)).toBeUndefined();
    expect(helloVerdict({ protocol: 2, daily_protocol: 2 })).toContain("protocol 2 does not match plugin protocol 3");
    expect(helloVerdict({ protocol: 3, pluginAccepted: false, pluginError: "update the plugin" })).toBe("update the plugin");
    expect(helloVerdict(null)).toContain("no handshake");
  });

  it("sends hello first to every process, with this plugin's protocol", async () => {
    const raw: Record<string, unknown>[] = [];
    let proc: Fake | undefined;
    const client = new SidecarClient("evoh", [], async () => ({}), () => {
      proc = fakeProcess((m) => (m === "hello" ? HELLO_OK : { m }), raw);
      return proc;
    }, { hello: { protocol: PLUGIN_PROTOCOL } });
    expect((await client.request("session.open", { sessionID: "a" }, 1_000)).ok).toBe(true);
    proc?.exit();
    expect((await client.request("session.open", { sessionID: "a" }, 1_000)).ok).toBe(true);
    expect(methods(raw)).toEqual(["hello", "session.open", "hello", "session.open"]);
    expect(raw[0]?.["params"]).toEqual({ protocol: 3 });
    expect(client.generation()).toBe(2);
  });

  it("never caches a failed handshake: a timed-out hello is sent again on the same process", async () => {
    const raw: Record<string, unknown>[] = [];
    let hellos = 0;
    const client = new SidecarClient("evoh", [], async () => ({}), () => fakeProcess((m) => {
      if (m !== "hello") return {};
      hellos += 1;
      return hellos === 1 ? undefined : HELLO_OK; // the first handshake hangs
    }, raw), { hello: { protocol: 3 }, handshakeTimeoutMs: 40 });
    const waiting = await client.handshake(10);
    expect(waiting.ok ? "" : waiting.error.code).toBe("starting"); // still in flight: not a failure yet
    const failed = await client.handshake(1_000); // waits on the same hello until its own 40 ms limit
    expect(failed.ok ? "" : failed.error.code).toBe("timeout");
    const recovered = await client.handshake(1_000);
    expect(recovered).toEqual({ ok: true, value: HELLO_OK });
    expect(await client.handshake(1_000)).toEqual({ ok: true, value: HELLO_OK }); // a success is kept
    expect(methods(raw)).toEqual(["hello", "hello"]);
  });

  it("a hung handshake refuses visibly, then features recover on the restarted sidecar", async () => {
    const hung: Handler = (m, p) => (m === "hello" ? undefined : m === "session.open" ? VIEWS : m === "session.render" ? { blocks: [{ text: "STATE" }], tools: VIEWS.tools, harnessGeneration: 0 } : p);
    const healthy: Handler = (m) => (m === "hello" ? HELLO_OK : m === "session.open" ? VIEWS : m === "session.render" ? { blocks: [{ text: "STATE" }], tools: VIEWS.tools, harnessGeneration: 0 } : {});
    const { f, procs } = features([hung, healthy]);
    const first = event("s");
    await f.onContext(first);
    expect(first.system).toEqual([]);
    expect(Object.keys(first.tools).sort()).toEqual(["read", "shell"]);
    expect(f.health()).toMatchObject({ renderFailures: 1, protocolRefusals: 1, protocolState: "unknown" });
    procs[0]?.exit(); // the hung process dies; its pending handshake fails and is not remembered
    const second = event("s");
    await f.onContext(second);
    expect(second.system).toEqual([{ type: "text", text: "STATE" }]);
    expect(Object.keys(second.tools).sort()).toEqual(["evoh_commit", "evoh_track", "read", "shell"]);
    expect(f.health()).toMatchObject({ renderFailures: 1, protocolRefusals: 1, protocolState: "ok", dailyProtocolError: "" });
  }, 10_000);

  it("a failed handshake opens the degraded window and is retried after it", async () => {
    let hellos = 0;
    const raw: Record<string, unknown>[] = [];
    const f = new EvohFeatures({} as never, new GatewayState("observe", true), opts, () => fakeProcess((m) => {
      // The spawn-time hello and its first retry fail (e.g. a broken config read at start-up).
      if (m === "hello") return ++hellos <= 2 ? new Error("sidecar start error") : HELLO_OK;
      if (m === "session.open") return VIEWS;
      if (m === "session.render") return { blocks: [{ text: "STATE" }], tools: VIEWS.tools, harnessGeneration: 0 };
      return {};
    }, raw));
    let now = Date.now();
    vi.spyOn(Date, "now").mockImplementation(() => now);
    await f.onContext(event("s"));
    expect(f.health().dailyProtocolError).toContain("retrying");
    await f.onContext(event("s")); // inside the window: refused without another hello
    expect(methods(raw).filter((m) => m === "hello")).toHaveLength(2);
    now += 61_000;
    const later = event("s");
    await f.onContext(later);
    expect(later.system).toEqual([{ type: "text", text: "STATE" }]);
    expect(methods(raw).filter((m) => m === "hello")).toHaveLength(3);
    expect(f.health()).toMatchObject({ protocolState: "ok", protocolRefusals: 2, renderFailures: 2, dailyProtocolError: "" });
  });

  it("an explicit mismatch stays refused, across the window and a sidecar restart", async () => {
    const raw: Record<string, unknown>[] = [];
    const procs: Fake[] = [];
    const f = new EvohFeatures({} as never, new GatewayState("observe", true), opts, () => {
      const p = fakeProcess((m) => (m === "hello" ? { protocol: 2, daily_protocol: 2 } : m === "session.open" ? VIEWS : {}), raw);
      procs.push(p);
      return p;
    });
    let now = Date.now();
    vi.spyOn(Date, "now").mockImplementation(() => now);
    await f.onContext(event("s"));
    now += 120_000;
    procs[0]?.exit();
    const again = event("s");
    await f.onContext(again);
    expect(again.system).toEqual([]);
    expect(f.health()).toMatchObject({ protocolState: "mismatch", protocolRefusals: 2, renderFailures: 2 });
    expect(f.health().dailyProtocolError).toContain("protocol 2 does not match plugin protocol 3");
    expect(methods(raw).filter((m) => m === "session.render")).toEqual([]);
    expect(await f.capture("s", "operator")).toMatchObject({ stored: false });
  });
});

describe("A1 tool-event records", () => {
  it("observe carries eventID and at; the capture record keeps outcomes, tails and edit paths", async () => {
    const raw: Record<string, unknown>[] = [];
    const check = { id: "belief:tests:1", kind: "tests", status: "failed", summary: "1 failed of 3", scope: "full", trusted: false, coverage: "all" };
    const ctx = { session: { context: async () => [{ type: "user", text: "fix the parser", time: { created: 1 } }], get: async () => ({ title: "t" }) } };
    const f = new EvohFeatures(ctx as never, new GatewayState("observe", true), opts, () => fakeProcess((m, p) => {
      if (m === "hello") return HELLO_OK;
      if (m === "session.open") return VIEWS;
      if (m === "session.observe") return { beliefIds: p["tool"] === "bash" ? [check.id] : [], verification: p["tool"] === "bash" ? [check] : [], harnessGeneration: 0 };
      if (m === "session.capture") return { stored: true, revision: 1 };
      return {};
    }, raw));
    const output = `${"collected 3 items\n".repeat(400)}FAILED tests/test_parser.py::test_strip\n==== 1 failed, 2 passed in 0.12s ====`;
    const before = Date.now();
    await f.onToolAfter("ses", "bash", "completed", { command: "pytest tests", description: "run tests" }, { content: output, metadata: { exit: 1 } }, "call_7");
    await f.onToolAfter("ses", "edit", "completed", { filePath: "src/parser.py", oldString: "x", newString: "y".repeat(10_000) }, { content: "ok" }, "call_8");
    const observes = raw.filter((m) => m["method"] === "session.observe").map((m) => m["params"] as Record<string, unknown>);
    expect(observes.map((p) => p["eventID"])).toEqual(["ev:ses:call_7", "ev:ses:call_8"]);
    for (const p of observes) expect(Number(p["at"])).toBeGreaterThanOrEqual(before);
    await f.capture("ses", "operator");
    const sent = raw.find((m) => m["method"] === "session.capture")?.["params"] as Record<string, unknown>;
    const [shell, edit] = sent["toolEvents"] as Record<string, unknown>[];
    expect(shell).toMatchObject({
      event_id: "ev:ses:call_7", tool: "bash", status: "completed", at: observes[0]?.["at"],
      input: { command: "pytest tests" }, verification: [check], verification_status: "failed",
      verification_summary: "tests: failed 1 failed of 3",
    });
    expect(String(shell?.["output_tail"])).toMatch(/1 failed, 2 passed in 0\.12s ====$/);
    expect(String(shell?.["output_tail"]).length).toBe(2_000);
    expect(String(shell?.["output_preview"]).length).toBeLessThan(2_100);
    expect(edit).toMatchObject({ event_id: "ev:ses:call_8", input: { filePath: "src/parser.py" }, verification_status: "inconclusive" });
    expect(JSON.stringify(edit?.["input"])).not.toContain("yyyy");
  });
});

describe("tool call times (P4 S1: quiet builds counted from fresh test reports)", () => {
  function observeParams(handler?: Handler): { f: EvohFeatures; sent: () => Record<string, unknown>[] } {
    const raw: Record<string, unknown>[] = [];
    const f = new EvohFeatures({} as never, new GatewayState("observe", true), opts, () => fakeProcess(handler ?? ((m) => {
      if (m === "hello") return HELLO_OK;
      if (m === "session.open") return VIEWS;
      return { verification: [] };
    }), raw));
    return { f, sent: () => raw.filter((m) => m["method"] === "session.observe").map((m) => m["params"] as Record<string, unknown>) };
  }

  it("sends the before/after hook times with session.observe", async () => {
    const { f, sent } = observeParams();
    let now = 1_765_000_000_000;
    vi.spyOn(Date, "now").mockImplementation(() => now);
    f.onToolBefore("ses", "c1");
    now += 42_000; // a 42 s `mvn -q test`
    await f.onToolAfter("ses", "bash", "completed", { command: "mvn -q test" }, { content: "", metadata: { exit: 0 } }, "c1");
    expect(sent()[0]).toMatchObject({ eventID: "ev:ses:c1", startedAt: 1_765_000_000_000, endedAt: 1_765_000_042_000 });
  });

  it("prefers the tool's own times, and sends no start it does not know", async () => {
    const { f, sent } = observeParams();
    f.onToolBefore("ses", "c2");
    await f.onToolAfter("ses", "bash", "completed", { command: "mvn -q test" },
      { content: "", metadata: { metadata: { exit: 0, time: { start: 1_765_000_100_000, end: 1_765_000_160_000 } } } }, "c2");
    await f.onToolAfter("ses", "bash", "completed", { command: "mvn -q test" }, { content: "", metadata: { exit: 0 } }, "unseen");
    const [own, unknown] = sent();
    expect(own).toMatchObject({ startedAt: 1_765_000_100_000, endedAt: 1_765_000_160_000 });
    expect(unknown).not.toHaveProperty("startedAt");
    expect(typeof unknown?.["endedAt"]).toBe("number");
  });

  it("keeps a bounded number of open calls and forgets each one when its result arrives", async () => {
    const { f, sent } = observeParams();
    for (let i = 0; i < 1_100; i += 1) f.onToolBefore("ses", `call${String(i)}`);
    await f.onToolAfter("ses", "bash", "completed", { command: "true" }, { content: "" }, "call0"); // dropped (oldest)
    await f.onToolAfter("ses", "bash", "completed", { command: "true" }, { content: "" }, "call1099");
    await f.onToolAfter("ses", "bash", "completed", { command: "true" }, { content: "" }, "call1099"); // a repeat: no stale start
    const [oldest, newest, repeat] = sent();
    expect(oldest).not.toHaveProperty("startedAt");
    expect(typeof newest?.["startedAt"]).toBe("number");
    expect(repeat).not.toHaveProperty("startedAt");
  });
});

describe("unload capture selection (P2-M2)", () => {
  it("captures only sessions with unsaved work, newest first", async () => {
    const raw: Record<string, unknown>[] = [];
    const ctx = { session: { context: async () => [], get: async () => ({}), remove: async () => undefined } };
    const f = new EvohFeatures(ctx as never, new GatewayState("observe", true), opts, () => fakeProcess((m, p) => {
      if (m === "hello") return HELLO_OK;
      if (m === "session.open") return p["sessionID"] === "off" ? { ...VIEWS, capture: false, features: { views: true } } : VIEWS;
      if (m === "session.render") return { blocks: [], tools: VIEWS.tools, harnessGeneration: 0 };
      if (m === "session.capture") return { stored: true };
      return { idleMinutes: 30 };
    }, raw));
    let now = 1_000_000;
    vi.spyOn(Date, "now").mockImplementation(() => (now += 10));
    for (const sid of ["oldest", "saved", "off", "idle", "newest"]) await f.onContext(event(sid));
    await f.capture("saved", "operator"); // captured after its last activity
    await f.onIdle("idle"); // pending idle capture, older activity
    await f.onContext(event("newest"));
    expect(f.unloadCandidates()).toEqual(["newest", "idle", "oldest"]);
    expect(f.unloadCandidates(2)).toEqual(["newest", "idle"]);
    raw.length = 0;
    await f.dispose();
    const captured = raw.filter((m) => m["method"] === "session.capture").map((m) => (m["params"] as Record<string, unknown>)["sessionID"]);
    expect(captured).toEqual(["newest", "idle", "oldest"]);
    expect(raw.filter((m) => m["method"] === "session.capture").every((m) => (m["params"] as Record<string, unknown>)["reason"] === "unload")).toBe(true);
  });
});

describe("tool refresh after a reload (P2-M4)", () => {
  it("applies the render's tools this turn and re-opens cached sessions when the generation changes", async () => {
    const raw: Record<string, unknown>[] = [];
    let generation = 0;
    const f = new EvohFeatures({} as never, new GatewayState("observe", true), opts, () => fakeProcess((m) => {
      if (m === "hello") return HELLO_OK;
      if (m === "session.open") return { ...VIEWS, tools: generation === 0 ? VIEWS.tools : [...VIEWS.tools, "evoh_program"], harnessGeneration: generation };
      if (m === "session.render") return { blocks: [{ text: "S" }], tools: generation === 0 ? ["evoh_track"] : [...VIEWS.tools, "evoh_program"], harnessGeneration: generation };
      return {};
    }, raw));
    const first = event("s");
    await f.onContext(first);
    expect(Object.keys(first.tools).sort()).toEqual(["evoh_track", "read", "shell"]); // a removed tool goes at once
    generation = 1; // e.g. `evoh daily start --apply` delivered programs
    const second = event("s");
    await f.onContext(second);
    expect(Object.keys(second.tools).sort()).toEqual(["evoh_commit", "evoh_program", "evoh_track", "read", "shell"]);
    const third = event("s");
    await f.onContext(third);
    expect(methods(raw).filter((m) => m === "session.open")).toHaveLength(2);
    expect(Object.keys(third.tools)).toContain("evoh_program");
  });
});

describe("status and descriptions (P2-L3, P2-L5)", () => {
  it("shows the scheduler's pause and blocking reasons, or its error", () => {
    const text = schedulerLines({ scheduler: { status: "stopped", paused_reason: "foreground_active", next_job_id: null,
      counts: { queued: 2 }, jobs: [{ id: "abcdef1234567890", kind: "dispatch", state: "queued", blocked_reason: "foreground_active" },
        { id: "j2", kind: "distill", state: "succeeded" }] } });
    expect(text).toContain('"paused_reason": "foreground_active"');
    expect(text).toContain("dispatch abcdef123456: foreground_active");
    expect(text).not.toContain("j2");
    expect(schedulerLines({ scheduler: { status: "error", error: "SchedulerError: corrupt queue" } })).toContain("unavailable (SchedulerError: corrupt queue)");
    expect(schedulerLines({})).toBe("");
  });

  it("describes what each tool really does", () => {
    const draft = TOOL_DEFS.find((d) => d.name === "evoh_dispatch_draft");
    expect(draft?.description).not.toContain("credential-filtered");
    expect(draft?.description).toMatch(/tracked and untracked/);
    expect(draft?.description).toMatch(/denylist refuses the draft/);
    expect(draft?.description).toMatch(/warnings the operator must acknowledge/);
    const recall = TOOL_DEFS.find((d) => d.name === "evoh_recall");
    expect(recall?.description).toMatch(/repository's memory.*personal.*stream experience bank/);
    // Controlled runs keep the recorded description byte for byte.
    expect(recall !== undefined && toolDescription(recall, true)).toBe(CONTROLLED_DESCRIPTIONS["evoh_recall"]);
    expect(CONTROLLED_DESCRIPTIONS["evoh_recall"]).toBe("Search reviewed experience from earlier tasks in this repository. Returns matching lessons or nothing.");
    const rlm = TOOL_DEFS.find((d) => d.name === "evoh_rlm_query");
    expect(rlm?.description).toContain("this session's saved shell output");
    expect(rlm !== undefined && toolDescription(rlm, true)).toContain("logs, surefire reports, saved shell output, JFR");
  });

  it("passes the saved-output paths read from the full result, even when the bounded output loses them", async () => {
    const raw: Record<string, unknown>[] = [];
    const f = new EvohFeatures({} as never, new GatewayState("observe", true), opts, () => fakeProcess((m) => {
      if (m === "hello") return HELLO_OK;
      if (m === "session.open") return VIEWS;
      return { verification: [] };
    }, raw));
    const path = "/home/u/.local/share/opencode/shell/8292a88e0b71/sh_26662d289001.out";
    const text = `${"head\n".repeat(10_000)}\n[lines 211-356 of 90544 cut (19 KB); full output saved to ${path}]\n${"tail\n".repeat(10_000)}`;
    expect(savedOutputPaths(text)).toEqual([path]);
    expect(savedOutputPaths("[full output saved to relative/x.out]")).toEqual([]);
    await f.onToolAfter("ses", "bash", "completed", { command: "mvn -q test" }, { content: text, metadata: { truncated: true } }, "c1");
    const params = raw.find((m) => m["method"] === "session.observe")?.["params"] as Record<string, unknown>;
    expect(String(params["output"])).not.toContain("full output saved to");
    expect(params["savedOutputs"]).toEqual([path]);
  });
});

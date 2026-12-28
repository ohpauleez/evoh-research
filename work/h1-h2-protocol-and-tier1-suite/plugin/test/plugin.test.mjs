import test from "node:test";
import assert from "node:assert/strict";
import http from "node:http";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

import pluginDef from "../dist/index.js";

function startMockSidecar(mode = "eval_frozen", abstain = false) {
  let queryCalls = 0;
  const server = http.createServer((req, res) => {
    const auth = req.headers.authorization || "";
    if (auth !== "Bearer secret-query-token-12345") {
      res.writeHead(401, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ error: "unauthorized" }));
      return;
    }
    if (req.method === "GET" && req.url === "/health") {
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ status: "ok", backend: "mock_mem", mode, pid: process.pid }));
      return;
    }
    if (req.method === "POST" && req.url === "/query") {
      queryCalls += 1;
      let raw = "";
      req.on("data", (c) => (raw += c));
      req.on("end", () => {
        const body = JSON.parse(raw || "{}");
        res.writeHead(200, { "Content-Type": "application/json" });
        res.end(
          JSON.stringify({
            text_payload: abstain ? "" : `RECALLED[${body.stage}]: ${body.query_text}`,
            token_count: abstain ? 0 : 6,
            provenance_ids: abstain ? [] : ["prov:1"],
            latency_s: 0.002,
            abstained: abstain,
            backend_meta: {
              backend: "mock_mem",
              received_era: body.metadata?.era ?? null,
              retrieval_decisions: abstain ? [] : [{ decision_id: "dec_1", candidate_id: "prov:1", selected: true }],
            },
          }),
        );
      });
      return;
    }
    res.writeHead(404);
    res.end();
  });

  return new Promise((resolve) => {
    server.listen(0, "127.0.0.1", () => {
      const addr = server.address();
      resolve({
        url: `http://127.0.0.1:${addr.port}`,
        getQueryCalls: () => queryCalls,
        close: () => new Promise((r) => server.close(r)),
      });
    });
  });
}

function makeMockCtx(options) {
  const registeredTools = new Map();
  const namespaces = [];
  const hooks = { context: [], shellCreateBefore: [], toolBefore: [], toolAfter: [] };
  const interrupts = [];
  const pendingEvents = [];
  let wake = null;

  const pushEvent = (ev) => {
    pendingEvents.push(ev);
    if (wake) {
      const fn = wake;
      wake = null;
      fn();
    }
  };

  const ctx = {
    options,
    tool: {
      transform: async (cb) => {
        const editor = {
          namespace: (ns) => namespaces.push(ns),
          add: (tool) => {
            const effId = tool.options?.namespace ? `${tool.options.namespace}_${tool.name}` : tool.name;
            registeredTools.set(effId, { ...tool, id: effId });
          },
        };
        cb(editor);
        return { dispose: async () => {} };
      },
      hook: async (name, cb) => {
        if (name === "execute.before") hooks.toolBefore.push(cb);
        if (name === "execute.after") hooks.toolAfter.push(cb);
        return { dispose: async () => {} };
      },
    },
    session: {
      hook: async (name, cb) => {
        if (name === "context") hooks.context.push(cb);
        return { dispose: async () => {} };
      },
      interrupt: async (args) => {
        interrupts.push(args);
        return { interrupted: true };
      },
    },
    shell: {
      hook: async (name, cb) => {
        if (name === "create.before") hooks.shellCreateBefore.push(cb);
        return { dispose: async () => {} };
      },
    },
    event: {
      subscribe: ({ signal }) => ({
        async *[Symbol.asyncIterator]() {
          while (!signal?.aborted) {
            if (pendingEvents.length > 0) {
              yield pendingEvents.shift();
              continue;
            }
            await new Promise((resolve) => {
              wake = resolve;
              signal?.addEventListener("abort", resolve, { once: true });
            });
          }
        },
      }),
    },
  };
  return { ctx, registeredTools, namespaces, hooks, interrupts, pushEvent };
}

test("registers exact memory_query & memory_status IDs, enforces eval_frozen, query cap, bwrap hook, budget interrupt & redacted telemetry", async () => {
  const mock = await startMockSidecar("eval_frozen", false);
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "evoh_plug_test_"));
  const telPath = path.join(tmpDir, "telemetry.jsonl");
  const wsDir = path.join(tmpDir, "ws");
  const venvDir = path.join(tmpDir, "venv");
  fs.mkdirSync(wsDir);
  fs.mkdirSync(venvDir);

  try {
    // 1. Fail-closed mode mismatch check
    const mismatchOpts = {
      sidecarUrl: mock.url,
      queryToken: "secret-query-token-12345",
      armName: "test_arm",
      taskId: "dev_01",
      family: "ledgerflow",
      split: "DEV",
      mode: "adapt", // sidecar is eval_frozen -> MUST throw!
      injectionPolicy: "hybrid",
      workspaceDir: wsDir,
      venvDir,
      telemetryOutPath: telPath,
    };
    const { ctx: badCtx } = makeMockCtx(mismatchOpts);
    await assert.rejects(() => pluginDef.setup(badCtx), /fail-closed mode mismatch/i);

    // 2. Valid setup + tool IDs + query cap + single-fetch pre-turn inject + bwrap hook + budget interrupt
    const opts = {
      ...mismatchOpts,
      mode: "eval_frozen",
      era: "v2",
      maxQueryCallsPerEpisode: 2,
      maxOutputTokensPerRequest: 2048,
      maxInputCharsPerRequest: 1024,
      maxEpisodeShadowUsd: 0.005,
      inputUsdPerMTok: 2.0,
      outputUsdPerMTok: 10.0,
    };
    const { ctx, registeredTools, hooks, interrupts, pushEvent } = makeMockCtx(opts);
    const dispose = await pluginDef.setup(ctx);

    // Exact effective tool IDs (no double-prefixing!)
    assert.ok(registeredTools.has("memory_query"), "missing exact memory_query");
    assert.ok(registeredTools.has("memory_status"), "missing exact memory_status");
    assert.ok(!registeredTools.has("memory_memory_query"), "double-prefix bug detected");

    // Pre-turn context hook caches single fetch per sessionID and sets maxTokens
    const ev1 = { sessionID: "ses_1", system: [], messages: [{ role: "user", content: "Fix ledgerflow" }], options: {} };
    await hooks.context[0](ev1);
    assert.equal(ev1.options.maxTokens, 2048);
    assert.equal(ev1.system.length, 1);
    assert.match(ev1.system[0].text, /<memory_context arm="test_arm" mode="eval_frozen" era="v2">/);
    assert.equal(mock.getQueryCalls(), 1);

    // Oversized context > maxInputCharsPerRequest (1024) MUST be hard-rejected
    await assert.rejects(
      () => hooks.context[0]({ sessionID: "ses_1", system: [], messages: [{ role: "user", content: "x".repeat(1025) }], options: {} }),
      /exceeds maxInputCharsPerRequest/i,
    );

    const ev2 = { sessionID: "ses_1", system: [], messages: [{ role: "user", content: "Continuation" }], options: {} };
    await hooks.context[0](ev2);
    assert.equal(ev2.system.length, 1);
    assert.equal(mock.getQueryCalls(), 1, "expected cached pre-turn injection without second HTTP call");

    // Active memory_query tool enforces maxQueryCallsPerEpisode = 2
    const qTool = registeredTools.get("memory_query");
    const r1 = JSON.parse((await qTool.execute({ query: "rule?", stage: "retrieve" }, { sessionID: "ses_1" })).content);
    assert.equal(r1.abstained, false);
    assert.equal(r1.remaining_queries, 1);
    const r2 = JSON.parse((await qTool.execute({ query: "verify?", stage: "verify" }, { sessionID: "ses_1" })).content);
    assert.equal(r2.remaining_queries, 0);
    const r3 = JSON.parse((await qTool.execute({ query: "overcap", stage: "apply" }, { sessionID: "ses_1" })).content);
    assert.equal(r3.abstained, true);
    assert.equal(r3.error, "query_budget_exhausted");

    // Shell hook wraps command in bwrap (preserving network — no --unshare-net) & sanitizes env
    const shellEv = {
      command: "pytest -q",
      cwd: "/tmp",
      timeout: 120_000,
      shell: "/bin/sh",
      env: { OPENCODE_CONFIG_DIR: "/secret", EVOH_TOKEN: "secret-query-token-12345" },
    };
    hooks.shellCreateBefore[0](shellEv);
    assert.match(shellEv.command, /\/usr\/bin\/bwrap/);
    assert.match(shellEv.command, /--unshare-pid/);
    assert.match(shellEv.command, /\/workspace\/\.sandbox_bin:/);
    assert.doesNotMatch(shellEv.command, /--unshare-net/);
    assert.equal(shellEv.env.OPENCODE_CONFIG_DIR, undefined);
    assert.equal(shellEv.timeout, 60_000);

    // Emit over-budget step event driven strictly by cache.write + reasoning tokens -> triggers session.interrupt!
    pushEvent({
      type: "session.step.ended",
      data: {
        sessionID: "ses_budget",
        tokens: { input: 10, output: 10, reasoning: 300, cache: { read: 0, write: 2000 } }, // 2000*2.5/1e6 + 310*10/1e6 = $0.0081 > $0.005!
      },
    });
    await new Promise((r) => setTimeout(r, 30));
    assert.equal(interrupts.length, 1);
    assert.equal(interrupts[0].sessionID, "ses_budget");
    await assert.rejects(
      () => hooks.context[0]({ sessionID: "ses_budget", system: [], messages: [], options: {} }),
      /budget exhausted/i,
    );

    await dispose();

    // Redacted synchronous JSONL telemetry written and contains zero secret token
    const telRaw = fs.readFileSync(telPath, "utf8");
    assert.ok(telRaw.includes("plugin_initialized"));
    assert.ok(telRaw.includes("context_pre_turn_inject"));
    assert.ok(telRaw.includes("memory_query_tool"));
    assert.ok(telRaw.includes("retrieval_decisions"));
    assert.ok(telRaw.includes("context_oversized_rejected"));
    assert.ok(telRaw.includes("shell_wrapped_bwrap"));
    assert.ok(!telRaw.includes("secret-query-token-12345"), "secret queryToken leaked into telemetry!");
  } finally {
    await mock.close();
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});

test("skips <memory_context> injection when backend abstains", async () => {
  const mock = await startMockSidecar("eval_frozen", true);
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "evoh_plug_abs_"));
  const telPath = path.join(tmpDir, "tel.jsonl");
  try {
    const opts = {
      sidecarUrl: mock.url,
      queryToken: "secret-query-token-12345",
      armName: "no_memory",
      taskId: "dev_02",
      family: "wirepack",
      split: "DEV",
      mode: "eval_frozen",
      injectionPolicy: "pre_turn_inject",
      workspaceDir: tmpDir,
      venvDir: tmpDir,
      telemetryOutPath: telPath,
    };
    const { ctx, hooks } = makeMockCtx(opts);
    const dispose = await pluginDef.setup(ctx);
    const ev = { sessionID: "ses_abs", system: [], messages: [{ role: "user", content: "Hello" }], options: {} };
    await hooks.context[0](ev);
    assert.equal(ev.system.length, 0, "abstained backend must not push empty <memory_context>");
    await dispose();
  } finally {
    await mock.close();
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});

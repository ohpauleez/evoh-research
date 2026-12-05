/**
 * Deterministic unit and history tests for the EvoH OpenCode v2.4.4 gateway state machine.
 */
import { describe, expect, it } from "vitest";
import { computeScaffoldingHash } from "../src/index.js";
import {
  GatewayState,
  boundBodyText,
  extractPayloadSentinel,
  parseGatewayMode,
  redactHeaders,
} from "../src/state.js";
import {
  MAX_BODY_CAPTURE_BYTES,
  MAX_CAPTURES,
  MAX_PAYLOADS,
  MAX_REPLAY_RULES,
  PAYLOAD_SENTINEL_PREFIX,
  parsePayloadId,
} from "../src/types.js";

describe("GatewayState", () => {
  it("enforces observe mode never matches replay rules (P6)", () => {
    const state = new GatewayState("observe", true);
    const added = state.registerReplay({
      ruleID: "r-observe",
      sessionID: undefined,
      kind: "primary",
      urlContains: undefined,
      bodyContains: undefined,
      status: 200,
      headers: {},
      body: "{}",
      remainingUses: 2,
    });
    expect(added.ok).toBe(true);

    const matched = state.matchReplay({
      sessionID: "ses_1",
      kind: "primary",
      url: "https://api.example.test/v1/chat",
      bodyText: "{}",
    });
    expect(matched).toBeUndefined();
    expect(state.health().replayedRequests).toBe(0);
  });

  it("matches replay rules in order and decrements remainingUses", () => {
    const state = new GatewayState("replay", true);
    state.registerReplay({
      ruleID: "r-gen",
      sessionID: "ses_1",
      kind: "generate",
      urlContains: "chat",
      bodyContains: "hello",
      status: 200,
      headers: { "content-type": "application/json" },
      body: '{"ok":true}',
      remainingUses: 2,
    });

    expect(
      state.matchReplay({
        sessionID: "ses_2",
        kind: "generate",
        url: "https://provider/chat",
        bodyText: "hello",
      }),
    ).toBeUndefined();

    const first = state.matchReplay({
      sessionID: "ses_1",
      kind: "generate",
      url: "https://provider/chat",
      bodyText: "say hello",
    });
    expect(first?.ruleID).toBe("r-gen");
    expect(state.health().replayRules).toBe(1);

    const second = state.matchReplay({
      sessionID: "ses_1",
      kind: "generate",
      url: "https://provider/chat",
      bodyText: "hello again",
    });
    expect(second?.ruleID).toBe("r-gen");
    expect(state.health().replayRules).toBe(0);
    expect(state.health().replayedRequests).toBe(2);
  });

  it("enforces one-shot exact-input payload consumption and session affinity", () => {
    const state = new GatewayState("record", true);
    const id = parsePayloadId("payload_001");
    expect(id.ok).toBe(true);
    if (!id.ok) return;

    const reg = state.registerPayload({
      id: id.value,
      sessionID: "ses_target",
      system: ["You are a verifier."],
      messages: [{ role: "user", text: "Check invariant P4." }],
      options: { temperature: 0 },
      registeredAtMs: 1_000,
    });
    expect(reg.ok).toBe(true);

    const dup = state.registerPayload({
      id: id.value,
      sessionID: "ses_target",
      system: [],
      messages: [],
      options: {},
      registeredAtMs: 1_001,
    });
    expect(dup.ok).toBe(false);

    expect(state.consumePayload(id.value, "ses_other")).toBeUndefined();

    const consumed = state.consumePayload(id.value, "ses_target");
    expect(consumed?.system).toEqual(["You are a verifier."]);
    expect(state.consumePayload(id.value, "ses_target")).toBeUndefined();
  });

  it("extracts payload sentinel tokens safely", () => {
    expect(extractPayloadSentinel(`${PAYLOAD_SENTINEL_PREFIX}run-1.step_2`)).toBe("run-1.step_2");
    expect(extractPayloadSentinel("ordinary prompt")).toBeUndefined();
    expect(extractPayloadSentinel(`${PAYLOAD_SENTINEL_PREFIX}../escape`)).toBeUndefined();
  });

  it("bounds captures and counts evictions deterministically", () => {
    const state = new GatewayState("observe", true);
    for (let i = 0; i < MAX_CAPTURES + 5; i += 1) {
      state.recordToolExecution({
        timestampMs: i,
        sessionID: "ses_1",
        agent: "build",
        messageID: `msg_${i}`,
        callID: `call_${i}`,
        tool: "read",
        status: "completed",
        errorMessage: undefined,
        outputPreview: "ok",
      });
    }
    const snap = state.getCaptures();
    expect(snap.captures.length).toBe(MAX_CAPTURES);
    expect(snap.droppedCaptures).toBe(5);
    expect(snap.captures[0]?.sequence).toBe(6);
  });

  it("bounds payload and replay-rule capacity", () => {
    const state = new GatewayState("record", true);
    for (let i = 0; i < MAX_PAYLOADS; i += 1) {
      const id = parsePayloadId(`p_${i}`);
      if (!id.ok) throw new Error("unexpected");
      expect(
        state.registerPayload({
          id: id.value,
          sessionID: undefined,
          system: [],
          messages: [],
          options: {},
          registeredAtMs: i,
        }).ok,
      ).toBe(true);
    }
    const overflowId = parsePayloadId("p_overflow");
    if (!overflowId.ok) throw new Error("unexpected");
    expect(
      state.registerPayload({
        id: overflowId.value,
        sessionID: undefined,
        system: [],
        messages: [],
        options: {},
        registeredAtMs: 9_999,
      }),
    ).toEqual({ ok: false, error: { code: "payload_capacity_exceeded", limit: MAX_PAYLOADS } });

    for (let i = 0; i < MAX_REPLAY_RULES; i += 1) {
      expect(
        state.registerReplay({
          ruleID: `r_${i}`,
          sessionID: undefined,
          kind: undefined,
          urlContains: undefined,
          bodyContains: undefined,
          status: 200,
          headers: {},
          body: "{}",
          remainingUses: 1,
        }).ok,
      ).toBe(true);
    }
    expect(
      state.registerReplay({
        ruleID: "r_overflow",
        sessionID: undefined,
        kind: undefined,
        urlContains: undefined,
        bodyContains: undefined,
        status: 200,
        headers: {},
        body: "{}",
        remainingUses: 1,
      }).ok,
    ).toBe(false);
  });

  it("redacts sensitive headers and bounds body capture", () => {
    const redacted = redactHeaders([
      ["Authorization", "Bearer secret-token"],
      ["Content-Type", "application/json"],
      ["X-API-Key", "sk-123"],
    ]);
    expect(redacted["authorization"]).toBe("<redacted>");
    expect(redacted["x-api-key"]).toBe("<redacted>");
    expect(redacted["content-type"]).toBe("application/json");

    const huge = "x".repeat(MAX_BODY_CAPTURE_BYTES + 100);
    const bounded = boundBodyText(huge);
    expect(bounded.truncated).toBe(true);
    expect(bounded.text.length).toBe(MAX_BODY_CAPTURE_BYTES);

    expect(parseGatewayMode("invalid").ok).toBe(false);
  });

  it("detects system prompt / AGENTS.md changes across Chat, Responses, and Anthropic wire formats (P6)", () => {
    const chatBase = JSON.stringify({
      model: "gpt-6-luna",
      messages: [
        { role: "system", content: "Base system prompt." },
        { role: "user", content: "Turn 1" },
      ],
      tools: [{ name: "shell" }],
    });
    const chatDifferentUser = JSON.stringify({
      model: "gpt-6-luna",
      messages: [
        { role: "system", content: "Base system prompt." },
        { role: "user", content: "Turn 2 different user text" },
      ],
      tools: [{ name: "shell" }],
    });
    const chatInjectedAgents = JSON.stringify({
      model: "gpt-6-luna",
      messages: [
        { role: "system", content: "Base system prompt.\n# AGENTS.md\nExtra guardrail" },
        { role: "user", content: "Turn 1" },
      ],
      tools: [{ name: "shell" }],
    });
    expect(computeScaffoldingHash(chatBase)).toBe(computeScaffoldingHash(chatDifferentUser));
    expect(computeScaffoldingHash(chatBase)).not.toBe(computeScaffoldingHash(chatInjectedAgents));

    const respA = JSON.stringify({ model: "gpt-6-luna", instructions: "Stock", input: [] });
    const respB = JSON.stringify({ model: "gpt-6-luna", instructions: "Modified", input: [] });
    expect(computeScaffoldingHash(respA)).not.toBe(computeScaffoldingHash(respB));

    const anthA = JSON.stringify({ model: "claude", system: "Stock", messages: [] });
    const anthB = JSON.stringify({ model: "claude", system: "Modified", messages: [] });
    expect(computeScaffoldingHash(anthA)).not.toBe(computeScaffoldingHash(anthB));
  });

  it("exports recorded HTTP responses as replay rules", () => {
    const state = new GatewayState("record", true);
    state.recordHttpResponse({
      timestampMs: 1_000,
      sessionID: "ses_abc12345",
      agent: "build",
      modelProviderID: "github-copilot",
      modelID: "gpt-6-luna",
      modelVariant: "medium",
      requestKind: "generate",
      status: 200,
      headers: { "content-type": "text/event-stream" },
      bodyText: "data: [DONE]\n\n",
      bodyTruncated: false,
      replayed: false,
    });
    const rules = state.exportReplayRules("ses_abc12345");
    expect(rules.length).toBe(1);
    expect(rules[0]?.["status"]).toBe(200);
    expect(rules[0]?.["kind"]).toBe("generate");
  });
});

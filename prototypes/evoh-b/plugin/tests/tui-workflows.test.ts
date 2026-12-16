/** Operator workflow boundary regressions. All RPCs and dialogs are local fakes. */
import { describe, expect, it } from "vitest";
import type { Plugin } from "@opencode/plugin/tui";
import { gateLines, registerDailyWorkflows, transferStatusLine } from "../src/tui-workflows.js";

/** Fake the host boundary only; exercise the registered production command callbacks. */
function host(drafts: Record<string, unknown>[], recommendations: Record<string, unknown>[] = [], choices: string[] = [],
  replies: Record<string, Record<string, unknown>> = {}) {
  const calls: Record<string, unknown>[] = [];
  const alerts: string[] = [];
  const confirms: { title: string; message: string }[] = [];
  let commands: { id: string; run: (input?: string) => Promise<void> }[] = [];
  const context = {
    location: { directory: "/workspace" },
    client: { rpc: () => ({
      dailyWorkflow: async (input: Record<string, unknown>) => {
        calls.push(input);
        const action = String(input["action"]);
        return { result: action === "dispatch.list" ? { drafts } :
          action === "recommend.list" ? { recommendations } : replies[action] ?? { done: true } };
      },
    }) },
    data: { location: { default: () => ({ directory: "/workspace" }) } },
    ui: { dialog: {
      alert: async (value: { message: string }) => { alerts.push(value.message); },
      confirm: async (value: { title: string; message: string }) => { confirms.push(value); return true; },
      select: async () => choices.shift(),
      prompt: async () => "1.5",
    }, toast: { show: (value: { message: string }) => { alerts.push(value.message); } } },
    keymap: { layer: (factory: () => { commands: typeof commands }) => { commands = [...commands, ...factory().commands]; } },
  };
  return { context, calls, alerts, confirms, register: () => registerDailyWorkflows(context as unknown as Plugin.Context),
    run: async (id: string, input?: string) => {
      const command = commands.find((c) => c.id === id);
      if (command === undefined) throw new Error("command missing");
      await command.run(input);
    } };
}

function workflows(...args: Parameters<typeof host>) {
  const fake = host(...args);
  fake.register();
  return fake;
}

const harness = (level: string, extra: Record<string, unknown> = {}) => ({ id: "rec-1", kind: "harness", status: "pending",
  daily_model: "github-copilot/gpt-6.1-sol#high", gate_model_differs: true,
  evidence: { evidence_level: level, state: "final", reason: level === "insufficient" ? "not_significant" : "decided_at_look_1",
    gate_model: "github-copilot/gpt-6-luna#medium", gate_profile: "evoh-observe",
    estimate: { mean: 0.12, lower_95: 0.03, n: 20 }, mde: { available: true, mde_gain: 0.18, mde_harm: 0.28, warning: "the smallest reliably detected gain is 0.18 (> 0.15)" } },
  insight: { model: "github-copilot/gpt-6.1-sol#high", status: "final", flag: "help", estimate: 0.1, interval_90: [0.02, 0.18] },
  qualification: { status: "final", control_called_inferior: true }, ...extra });

describe("operator-only daily workflows", () => {
  it("reviews every command page and binds confirm shortcut to the reviewed digest", async () => {
    const draft = { id: "draft-1", brief: "x".repeat(41000), checks: ["LAST_CHECK_MUST_BE_REVIEWED"],
      acceptance: "false", environment: { kind: "host-mounts" }, budget_usd: 3, review_digest: "reviewed-version" };
    const fake = workflows([draft]);
    await fake.run("evoh.dispatch", "confirm draft-1");
    expect(fake.alerts.join("")).toContain("LAST_CHECK_MUST_BE_REVIEWED");
    expect(fake.alerts.filter((a) => a.includes("xxxxx")).length).toBeGreaterThan(1);
    expect(fake.calls.at(-1)).toEqual({ action: "dispatch.confirm", args: { id: "draft-1", review_digest: "reviewed-version" } });
  });

  it("routes retraction of admitted memory rather than re-selecting it", async () => {
    const fake = workflows([], [{ id: "rec-1", kind: "daily_memory", status: "admitted" }], ["rec-1", "retract"]);
    await fake.run("evoh.recommend");
    expect(fake.calls.at(-1)).toEqual({ action: "recommend.retract", args: { id: "rec-1" } });
  });

  it("gate evaluation shows the planned cost first, has a separate cap and never selects a harness", async () => {
    const preview = { planned_max_replays: 117, expected_cost_usd: 1.4, insight_expected_cost_usd_if_due: 5,
      warnings: ["the cap $1.50 is below the planned maximum $6.40; the evaluation stops at the budget and resumes in a later job"] };
    const fake = workflows([], [harness("none", { evidence: { evidence_level: "none", state: "not_started" } })], ["rec-1", "evaluate"],
      { "recommend.preview": preview });
    await fake.run("evoh.recommend");
    expect(fake.calls.slice(-2)).toEqual([{ action: "recommend.preview", args: { id: "rec-1", cap_usd: 1.5 } },
      { action: "recommend.evaluate", args: { id: "rec-1", cap_usd: 1.5 } }]);
    expect(fake.confirms.at(-1)?.message).toContain("117 gate replays");
    expect(fake.confirms.at(-1)?.message).toContain("resumes in a later job");
    expect(fake.calls.some((c) => c["action"] === "recommend.select")).toBe(false);
  });

  it("selects by level with the gate-model and insufficient acknowledgements and shows the evidence", async () => {
    const differs = workflows([], [harness("non_inferior")], ["rec-1", "select"]);
    await differs.run("evoh.recommend");
    expect(differs.calls.at(-1)).toEqual({ action: "recommend.select", args: { id: "rec-1", acknowledge_gate_model: true } });
    const dialog = differs.confirms.at(-1)?.message ?? "";
    for (const text of ["gpt-6-luna#medium", "non_inferior", "Estimate: 0.120, 95% lower bound 0.030", "MDE: gain 0.180",
      "flag help", "[0.020, 0.180]", "do-nothing control detected"]) expect(dialog).toContain(text);
    const same = workflows([], [harness("non_inferior", { gate_model_differs: false })], ["rec-1", "select"]);
    await same.run("evoh.recommend");
    expect(same.calls.at(-1)).toEqual({ action: "recommend.select", args: { id: "rec-1" } });
    const insufficient = workflows([], [harness("insufficient")], ["rec-1", "select"]);
    await insufficient.run("evoh.recommend");
    expect(insufficient.calls.at(-1)).toEqual({ action: "recommend.select", args: { id: "rec-1", acknowledge_insufficient: true } });
    expect(insufficient.confirms.at(-1)?.title).toBe("Acknowledge insufficient gate evidence");
    for (const level of ["inferior", "none"]) {
      const refused = workflows([], [harness(level)], ["rec-1", "select"]);
      await refused.run("evoh.recommend");
      expect(refused.calls.some((c) => c["action"] === "recommend.select")).toBe(false);
      expect(refused.alerts.at(-1)).toContain(`Gate evidence is ${level}`);
    }
    const continuing = workflows([], [harness("insufficient", { evidence: { ...harness("insufficient").evidence, state: "continuing", reason: "budget" } })],
      ["rec-1", "select"]);
    await continuing.run("evoh.recommend");
    expect(continuing.calls.some((c) => c["action"] === "recommend.select")).toBe(false);
    expect(continuing.alerts.at(-1)).toContain("continuing record cannot be selected");
  });

  it("formats a gate without insight or qualification honestly", () => {
    const text = gateLines({ evidence: { evidence_level: "insufficient", state: "final", gate_model: "x/y", mde: { available: false } } });
    expect(text).toContain("daily model: not configured");
    expect(text).toContain("Daily-model insight: none");
    expect(text).toContain("MDE: not available");
  });

  it("builds the /evoh-status transfer line and adds nothing when the workflow is unavailable", async () => {
    const line = "Gate transfer: gpt-6-luna#medium→gpt-6.1-sol#high: 12 pairs, direction agreement 0.83 [0.60, 0.94]";
    expect(await transferStatusLine(async () => ({ line }))).toBe(line);
    expect(await transferStatusLine(async () => { throw new Error("daily workflows are unavailable in controlled streams"); })).toBe("");
    expect(await transferStatusLine(async () => ({}))).toBe("");
  });
});

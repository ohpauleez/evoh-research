/** A5/A6 boundary checks: explicit capabilities, opt-in programs, honest tool contracts. */
import { describe, expect, it } from "vitest";
import { TOOL_DEFS } from "../src/register.js";
import { capabilityLines, isProfile, PROFILES, statusLine } from "../src/tui-format.js";

describe("daily capabilities and honest state", () => {
  it("accepts programs exactly once on every known base profile", () => {
    for (const profile of PROFILES) expect(isProfile(profile)).toBe(true);
    expect(isProfile("evoh-views+programs")).toBe(true);
    expect(isProfile("evoh-views+programs+programs")).toBe(false);
    expect(isProfile("evoh-views+unknown")).toBe(false);
    expect(statusLine({ settings: { profile: "evoh-views", profile_spec: "evoh-views+programs" } })).toContain("+programs");
  });

  it("shows inactive reasons, partial fields and advisory status, without inventing capabilities", () => {
    const text = capabilityLines({ capabilities: { components: [
      { component: "C9", status: "partial", active_fields: ["recall_top_k"], reason: "interactive subset" },
      { component: "C10", status: "advisory", reason: "no forced continuation" },
      { component: "C11", status: "inactive", reason: "profile needs +programs" },
    ] } });
    expect(text).toContain("C9: partial (recall_top_k)");
    expect(text).toContain("C10: advisory");
    expect(text).toContain("C11: inactive — profile needs +programs");
    expect(capabilityLines({})).toBe("");
    expect(capabilityLines({ capabilities: { components: [null, "bad", { component: "C9", status: "invented" }] } })).toContain("unavailable");
  });

  it("bounds untrusted rows and states the limited oracle claims", () => {
    const many = Array.from({ length: 100 }, () => ({ component: "C9", status: "inactive", reason: "x".repeat(1_000) }));
    const text = capabilityLines({ capabilities: { components: many } });
    expect(text.split("\n")).toHaveLength(9);
    expect(text.length).toBeLessThan(4_000);
    expect(TOOL_DEFS.find((d) => d.name === "evoh_program")?.description).toContain("only pointer existence");
    const commit = TOOL_DEFS.find((d) => d.name === "evoh_commit");
    expect(commit?.description).toContain("evidence-linked");
    expect(commit?.input).toHaveProperty("properties.required_evidence");
  });
});

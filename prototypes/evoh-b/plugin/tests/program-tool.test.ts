/**
 * The `evoh_program` tool description states only what the kernel checks (pre-Stage-B decision 2c review): no
 * completeness promise and no instruction to read `oracle_claims`, whose `complete` claim the executor no longer sees
 * for `java_entry_point` answers.
 */
import { describe, expect, it } from "vitest";
import { PROGRAM_TOOL } from "../src/features.js";
import { TOOL_DEFS, toolDescription } from "../src/register.js";

describe("evoh_program description", () => {
  const def = TOOL_DEFS.find((d) => d.name === PROGRAM_TOOL);

  it("promises no completeness and does not point the model at oracle_claims", () => {
    expect(def).toBeDefined();
    for (const controlled of [false, true]) {
      const text = toolDescription(def!, controlled);
      expect(text).not.toMatch(/oracle_claims/);
      expect(text).not.toMatch(/checks[^.]*completeness/i);
      expect(text).toContain("never promises that a list is complete");
      expect(text).toContain("file_line, only pointer existence");
      expect(text).toContain("java_entry_point, each declaration and its relation");
      expect(text).toContain("withholds an answer that fails");
    }
  });
});

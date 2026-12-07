/**
 * Registers the evoh tools and session hooks for the feature layer.
 *
 * @remarks
 * Tools are registered once, globally, with `codemode: false` so they never appear in the Code Mode
 * catalog text; the `context` hook removes them from requests of sessions whose profile does not
 * allow them. No hook body ever throws: failures are swallowed here and counted by the feature layer.
 */
import type { Plugin } from "@opencode/plugin";
import { EVOH_TOOLS, RLM_TOOL, type EvohFeatures } from "./features.js";

/** A disposable registration returned by plugin transforms and hooks. */
export interface Disposable {
  dispose(): Promise<void>;
}

interface ToolDef {
  readonly name: string;
  readonly description: string;
  readonly input: Record<string, unknown>;
}

const STATUS_ENUM = ["open", "active", "claimed", "verified", "abandoned"];

/** Tool schemas; descriptions say what each verb costs and what it never does. */
export const TOOL_DEFS: readonly ToolDef[] = [
  {
    name: "evoh_track",
    description:
      "Show the workspace's verification state (compile and tests: passed, failed, stale after edits, or inconclusive) with ids, changed files, subgoals, and relevant experience. Costs one step; no model call.",
    input: { type: "object", properties: {}, additionalProperties: false },
  },
  {
    name: "evoh_commit",
    description:
      "Create or update ONE subgoal. Status: open, active, claimed, verified, abandoned. Making a subgoal active returns the previous active one to open; nothing is ever verified implicitly. `verified` needs `evidence`: the id of a fresh, passing check shown by evoh_track.",
    input: {
      type: "object",
      properties: {
        subgoal: { type: "string", description: "Short id, e.g. fix-parser" },
        description: { type: "string" },
        status: { type: "string", enum: STATUS_ENUM },
        evidence: { type: "string", description: "Belief entry id, e.g. belief:tests:7" },
      },
      required: ["subgoal", "status"],
      additionalProperties: false,
    },
  },
  {
    name: "evoh_recall",
    description: "Search reviewed experience from earlier tasks in this repository. Returns matching lessons or nothing.",
    input: {
      type: "object",
      properties: { query: { type: "string" }, top_k: { type: "integer", minimum: 1, maximum: 10 } },
      required: ["query"],
      additionalProperties: false,
    },
  },
  {
    name: "evoh_note",
    description: "Record a candidate lesson for future tasks. It is reviewed between tasks before anyone sees it.",
    input: {
      type: "object",
      properties: { cue: { type: "string", description: "When this applies" }, text: { type: "string", description: "What to do" } },
      required: ["cue", "text"],
      additionalProperties: false,
    },
  },
  {
    name: RLM_TOOL,
    description:
      "Answer a question over large files without reading them into context: logs, surefire reports, saved shell output, JFR recordings (.jfr), diffs. A sub-analysis reads the sources and returns a short answer with path:line pointers.",
    input: {
      type: "object",
      properties: {
        question: { type: "string" },
        sources: { type: "array", items: { type: "string" }, description: "File paths or globs relative to the workspace" },
      },
      required: ["question", "sources"],
      additionalProperties: false,
    },
  },
];

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/**
 * Register tools and hooks. Returns the registrations so the plugin can dispose them on unload.
 *
 * @throws Only when OpenCode rejects a registration at setup (an infrastructure failure).
 */
export async function registerFeatureHooks(ctx: Plugin.Context, f: EvohFeatures): Promise<Disposable[]> {
  if (TOOL_DEFS.length !== EVOH_TOOLS.length) {
    throw new Error("TOOL_DEFS and EVOH_TOOLS disagree");
  }
  const regs: Disposable[] = [];
  regs.push(
    await ctx.tool.transform((editor) => {
      for (const def of TOOL_DEFS) {
        editor.add({
          name: def.name,
          description: def.description,
          input: def.input,
          options: { codemode: false },
          execute: async (input, context) => ({
            content: await f.runTool(def.name, String(context.sessionID), isRecord(input) ? input : {}),
          }),
        });
      }
    }),
  );
  if (f.codemodeSources()) {
    // RQ-A2 `codemode` arm only: Code Mode scripts have no filesystem access, so they get the same
    // read-only file loading as `evoh_rlm_query` (callable only inside `execute`).
    regs.push(
      await ctx.tool.transform((editor) => {
        editor.namespace({ name: "evoh", description: "Read-only access to workspace files for analysis scripts." });
        editor.add({
          name: "sources",
          description:
            "Load workspace files for analysis: logs, test reports, saved shell output, JFR recordings (converted to text: summary and hot methods). " +
            "`sources`: file paths or globs relative to the workspace. Returns a JSON string {files: {path: text}, omitted: [reason]}; parse it with JSON.parse. " +
            "Each file is cut to 400,000 characters. Combine with llm() to analyze large files in parts.",
          input: {
            type: "object",
            properties: { sources: { type: "array", items: { type: "string" }, description: "File paths or globs relative to the workspace" } },
            required: ["sources"],
            additionalProperties: false,
          },
          options: { namespace: "evoh", codemode: true },
          execute: async (input, context) => ({
            content: await f.loadSources(String(context.sessionID), isRecord(input) ? input["sources"] : undefined),
          }),
        });
      }),
    );
  }
  regs.push(
    await ctx.session.hook("context", async (event) => {
      try {
        await f.onContext(event);
      } catch {
        // Executor-facing features fail visibly in the card, never in the session.
      }
    }),
  );
  regs.push(
    await ctx.session.hook("compaction", async (event) => {
      try {
        const summary = await f.onCompaction(String(event.sessionID), event.messages);
        if (summary !== undefined) {
          event.result = { summary };
        }
      } catch {
        // Fall back to OpenCode's own compaction.
      }
    }),
  );
  regs.push(
    await ctx.session.hook("prompt", (event) => {
      f.markActive(String(event.sessionID));
    }),
  );
  regs.push(
    await ctx.session.hook("experimental.idle", async (event) => {
      try {
        await f.onIdle(String(event.sessionID));
      } catch {
        // Capture is best effort until the session is idle again.
      }
    }),
  );
  return regs;
}

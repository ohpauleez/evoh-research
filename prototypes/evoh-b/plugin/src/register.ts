/**
 * Registers the evoh tools and session hooks for the feature layer.
 *
 * @remarks
 * Tools are registered once, globally, with `codemode: false` so they never appear in the Code Mode
 * catalog text; the `context` hook removes them from requests of sessions whose profile does not
 * allow them. No hook body ever throws: failures are swallowed here and counted by the feature layer.
 */
import type { Plugin } from "@opencode/plugin";
import {
  EDITOR_SHELL_INPUT,
  EDITOR_SHELL_TOOL,
  editorShellDescription,
  runEditorShell,
  type ParsedShellOptions,
} from "./editor-shell.js";
import { DISPATCH_DRAFT_TOOL, EVOH_TOOLS, PROGRAM_TOOL, RLM_TOOL, type EvohFeatures } from "./features.js";

/** A disposable registration returned by plugin transforms and hooks. */
export interface Disposable {
  dispose(): Promise<void>;
}

export interface ToolDef {
  readonly name: string;
  readonly description: string;
  readonly input: Record<string, unknown>;
}

const STATUS_ENUM = ["open", "active", "claimed", "verified", "abandoned"];

/** Tool schemas; descriptions say what each verb costs and what it never does. */
export const TOOL_DEFS: readonly ToolDef[] = [
  {
    name: DISPATCH_DRAFT_TOOL,
    description: "Draft an autonomous follow-up task for operator review. Freezes a snapshot of the working tree as git sees it (tracked and untracked files, uncommitted changes included) with its base commit, and records checks, acceptance, environment and budget. A file on the secret-path denylist refuses the draft; files the secret scanner flags are kept and listed as warnings the operator must acknowledge before confirming. Never runs checks, starts a run, spends model budget or applies a patch. Only the operator can confirm through /evoh-dispatch. Omitted checks default to observed session commands.",
    input: {
      type: "object",
      properties: {
        brief: { type: "string", minLength: 1, maxLength: 32000 },
        checks: { type: "array", items: { type: "string", maxLength: 4096 }, maxItems: 20 },
        acceptance: { type: "string", maxLength: 4096 },
        environment: { type: "object", additionalProperties: true },
        budget_usd: { type: "number", exclusiveMinimum: 0 },
      },
      required: ["brief"], additionalProperties: false,
    },
  },
  {
    name: "evoh_track",
    description:
      "Show the workspace's verification state (compile and tests: passed, failed, stale after edits, or inconclusive) with ids, changed files, subgoals, and relevant experience. Costs one step; no model call.",
    input: { type: "object", properties: {}, additionalProperties: false },
  },
  {
    name: "evoh_commit",
    description:
      "Create or update ONE subgoal. Making it active returns the previous active one to open. Request verified with fresh passing evidence ids from evoh_track. With required_evidence, every declared kind and minimum scope must match. Without a declaration the result is evidence-linked, not proof of the description. Later relevant failures or edits reopen it.",
    input: {
      type: "object",
      properties: {
        subgoal: { type: "string", description: "Short id, e.g. fix-parser" },
        description: { type: "string" },
        status: { type: "string", enum: STATUS_ENUM },
        evidence: { anyOf: [{ type: "string" }, { type: "array", items: { type: "string" }, maxItems: 3 }], description: "Fresh passing Belief entry id(s), e.g. belief:tests:7" },
        required_evidence: {
          type: "object",
          properties: {
            kinds: { type: "array", items: { type: "string", enum: ["compile", "tests", "openjml"] }, minItems: 1, maxItems: 3 },
            min_scope: { type: "string", enum: ["targeted", "module", "full"] },
          },
          required: ["kinds", "min_scope"],
          additionalProperties: false,
        },
      },
      required: ["subgoal", "status"],
      additionalProperties: false,
    },
  },
  {
    name: "evoh_recall",
    description: "Search reviewed lessons from earlier work: this repository's memory, the operator's personal cross-repository memory, and a connected stream experience bank when one is present (in controlled runs, only the run's experience bank). Returns matching lessons or nothing.",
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
      "Answer a question over large files without reading them into context: logs, surefire reports, this session's saved shell output (named by the exact path OpenCode printed), JFR recordings (.jfr), diffs. A sub-analysis reads the sources and returns a short answer with path:line pointers.",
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
  {
    name: PROGRAM_TOOL,
    description:
      "Run a bounded C11 LM program delivered with this harness in a sandboxed worker. Returns structured output with path:line pointers, or an abstention. Before anything is returned the kernel checks the answer against the program's declared oracle and withholds an answer that fails. The check covers only what that oracle states: file_line, only pointer existence; java_entry_point, each declaration and its relation. It never promises that a list is complete, and a run that ended or abstained is not a verified answer.",
    input: {
      type: "object",
      properties: {
        name: { type: "string", description: "Program name (a directory under .evoh/programs/)" },
        args: { type: "object", description: "Program input arguments matching its PROGRAM.md schema" },
      },
      required: ["name"],
      additionalProperties: false,
    },
  },
];

/**
 * Controlled (stream) runs keep their recorded tool descriptions byte for byte, so recorded streams stay
 * comparable; there `evoh_recall` searches only the run's experience bank.
 */
export const CONTROLLED_DESCRIPTIONS: Readonly<Record<string, string>> = {
  evoh_recall: "Search reviewed experience from earlier tasks in this repository. Returns matching lessons or nothing.",
  evoh_rlm_query:
    "Answer a question over large files without reading them into context: logs, surefire reports, saved shell output, JFR recordings (.jfr), diffs. A sub-analysis reads the sources and returns a short answer with path:line pointers.",
};

/** The description a tool is registered with (daily use, or a controlled run). */
export function toolDescription(def: ToolDef, controlled: boolean): string {
  return controlled ? (CONTROLLED_DESCRIPTIONS[def.name] ?? def.description) : def.description;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/**
 * Register `evoh_shell` (improver editor sessions only). A misconfigured option still registers the tool,
 * which then refuses every call with the reason (fail visible, never an unsandboxed fallback).
 */
export async function registerEditorShell(ctx: Plugin.Context, parsed: ParsedShellOptions): Promise<Disposable> {
  const opts = parsed.ok ? parsed.value : undefined;
  const configError = parsed.ok ? undefined : parsed.error;
  return await ctx.tool.transform((editor) => {
    editor.add({
      name: EDITOR_SHELL_TOOL,
      description: editorShellDescription(opts),
      input: EDITOR_SHELL_INPUT,
      options: { codemode: false },
      execute: async (input, context) => ({
        content: await runEditorShell(opts, input, configError !== undefined ? { signal: context.signal, configError } : { signal: context.signal }),
      }),
    });
  });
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
          description: toolDescription(def, f.isControlled()),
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
    // Start times only; the input is never changed. Quiet Maven/Gradle runs are then counted from the
    // test reports written while the call ran (core/executor_state.py S1).
    await ctx.tool.hook("execute.before", (event) => {
      try {
        f.onToolBefore(String(event.sessionID), String(event.id));
      } catch {
        // Observability fails open.
      }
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

/** Operator-only daily workflows. Model tools never call these RPC actions.
 * Commands review bounded records and require confirmation before spending or applying.
 */
import type { Plugin } from "@opencode/plugin/tui";
import { EvohRpc } from "./rpc.js";
import { isRecord, resultOf } from "./tui-format.js";

/** Host-owned edge; failures reject and are converted to visible toasts by the command wrapper. */
interface WorkflowUi {
  readonly context: Plugin.Context;
  readonly call: (action: string, args?: Record<string, unknown>) => Promise<Record<string, unknown>>;
  readonly show: (title: string, value: unknown) => Promise<void>;
}

/** Install commands; the host removes the keymap on disposal. No model or filesystem calls at setup. */
export function registerDailyWorkflows(context: Plugin.Context): void {
  const ui = workflowUi(context);
  /** Convert expected RPC, parsing and validation failures into visible operator feedback. */
  const guarded = async (action: () => Promise<void>): Promise<void> => {
    try { await action(); }
    catch (error: unknown) {
      context.ui.toast.show({ title: "evoh", message: error instanceof Error ? error.message : String(error), variant: "error" });
    }
  };
  context.keymap.layer(() => ({ mode: "global", commands: [
    { id: "evoh.dispatch", title: "evoh: review and confirm dispatch", group: "evoh", palette: true,
      slash: { name: "evoh-dispatch", arguments: true }, run: async (input?: string) => await guarded(async () => await dispatch(ui, input)) },
    { id: "evoh.runs", title: "evoh: queued runs and patches", group: "evoh", palette: true,
      slash: { name: "evoh-runs" }, run: async () => await guarded(async () => await runs(ui)) },
    { id: "evoh.recommend", title: "evoh: review promotion recommendations", group: "evoh", palette: true,
      slash: { name: "evoh-recommend", arguments: true }, run: async (input?: string) => await guarded(async () => await recommend(ui, input)) },
  ] }));
}

/** Resolve the current host client at each call; return validated objects, never silent RPC errors. */
function workflowUi(context: Plugin.Context): WorkflowUi {
  return {
    context,
    call: async (action, args = {}) => {
      const location = context.location ?? context.data.location.default();
      const response = await context.client.rpc(EvohRpc).dailyWorkflow({ action, args }, { location });
      const result = resultOf(response);
      if (result["ok"] === false) throw new Error(String(result["error"] ?? "daily workflow failed"));
      return result;
    },
    show: async (title, value) => {
      await context.ui.dialog.alert({ title, message: JSON.stringify(value, null, 2).slice(0, 40_000) });
    },
  };
}

/** Show every review byte in at most 100 pages. Oversized drafts cannot be approved. */
async function reviewDraft(ui: WorkflowUi, row: Record<string, unknown>): Promise<void> {
  const text = JSON.stringify(row, null, 2);
  const pages = Math.ceil(text.length / 12000);
  if (pages > 100) throw new Error("Draft exceeds review bounds; reduce it before confirming.");
  for (let index = 0; index < pages; index += 1) {
    await ui.context.ui.dialog.alert({ title: `Review draft ${String(index + 1)}/${String(pages)}`,
      message: text.slice(index * 12000, (index + 1) * 12000) });
  }
}

/** Review a specific shortcut or one bounded draft. Confirmation carries the reviewed digest. */
async function dispatch(ui: WorkflowUi, input?: string): Promise<void> {
  const { context, call, show } = ui;
  const [action, id] = (input ?? "").trim().split(/\s+/, 2);
  const result = await call("dispatch.list");
  const drafts = records(result["drafts"]);
  if (action === "confirm" && id !== undefined) {
    const row = drafts.find((entry) => entry["id"] === id);
    if (row === undefined) throw new Error("Draft not found.");
    await reviewDraft(ui, row);
    const yes = await context.ui.dialog.confirm({ title: "Confirm dispatch", message: `Validate and queue ${id}? This may spend its displayed budget; no patch is applied.` });
    if (yes) await show("Dispatch result", await call("dispatch.confirm", { id, review_digest: row["review_digest"] }));
    return;
  }
  const pool = drafts.filter((row) => row["state"] === "draft" || row["state"] === "confirming").slice(0, 100);
  const picked = await context.ui.dialog.select<string>({ title: "Dispatch drafts (nothing starts from a model tool)",
    options: pool.map((row) => ({ title: String(row["brief"] ?? row["id"]).slice(0, 120), value: String(row["id"]),
      description: `${String(row["id"])} — cap $${String(row["budget_usd"])}` })) });
  const row = pool.find((entry) => entry["id"] === picked);
  if (row === undefined) return;
  await reviewDraft(ui, row);
  const choice = await context.ui.dialog.select<string>({ title: "Draft action", options: row["state"] === "confirming"
    ? [{ title: "Resume confirmed queue publication", value: "confirm" }]
    : [...(row["needs_acknowledgement"] === true ? [{ title: "Acknowledge the listed snapshot warnings", value: "acknowledge" }] : []),
        { title: "Validate checks (no provider call)", value: "validate" }, { title: "Edit draft fields as JSON", value: "edit" },
        { title: "Confirm and queue within budget", value: "confirm" }, { title: "Discard", value: "discard" }] });
  if (choice === "edit") {
    const text = await context.ui.dialog.prompt({ title: "Changes: brief, checks, acceptance, environment, budget_usd", placeholder: '{"budget_usd": 1.0}' });
    if (text === undefined) return;
    const changes: unknown = JSON.parse(text);
    if (!isRecord(changes)) throw new Error("changes must be a JSON object");
    await show("Updated draft", await call("dispatch.edit", { id: picked, changes }));
  } else if (choice !== undefined) {
    const yes = await context.ui.dialog.confirm({ title: `Dispatch: ${choice}`, message: choice === "confirm"
      ? "Run the reviewed checks and queue provider work within this draft's budget? No result is applied automatically."
      : "Perform this operator action on the reviewed draft? Validation may run the displayed setup and checks." });
    if (yes) await show("Dispatch", await call(`dispatch.${choice}`, { id: picked, review_digest: row["review_digest"] }));
  }
}

/** Inspect evidence before selecting/retracting. Gate evaluation is a separate capped action. */
async function recommend(ui: WorkflowUi, input?: string): Promise<void> {
  const { context, call, show } = ui;
  if ((input ?? "").trim() === "rollback") {
    if (await context.ui.dialog.confirm({ title: "Rollback daily harness", message: "Restore the previous daily harness? Edited files are retained and reported." }))
      await show("Rollback", await call("recommend.rollback"));
    return;
  }
  if ((input ?? "").trim() === "refresh") { await show("Recommendations refreshed", await call("recommend.refresh")); return; }
  const result = await call("recommend.list", { include_decided: true });
  const rows = records(result["recommendations"]).slice(0, 100);
  const picked = await context.ui.dialog.select<string>({ title: "Daily recommendations (operator selection only)",
    options: rows.map((row) => ({ title: `${String(row["kind"])}: ${String(row["title"] ?? row["id"])}`,
      value: String(row["id"]), description: String(row["status"] ?? row["state"] ?? "") })) });
  const row = rows.find((entry) => entry["id"] === picked);
  if (row === undefined) return;
  await show("Recommendation evidence", row);
  const activeMemory = (row["kind"] === "daily_memory" || row["kind"] === "stream_lesson" || row["kind"] === "personal_memory") &&
    (row["status"] === "admitted" || row["status"] === "selected");
  const choice = await context.ui.dialog.select<string>({ title: "Recommendation action", options: activeMemory
    ? [{ title: "Retract active memory", value: "retract" }]
    : [...(row["kind"] === "harness" ? [{ title: "Queue gate evaluation within a cap", value: "evaluate" }] : []),
        { title: "Select", value: "select" }, { title: "Reject", value: "reject" }] });
  if (choice === undefined) return;
  if (choice === "evaluate") { await queueGate(ui, picked); return; }
  const extra = await confirmAction(ui, row, choice);
  if (extra !== undefined) await show("Recommendation result", await call(`recommend.${choice}`, { id: picked, ...extra }));
}

function fixed(value: unknown, digits = 3): string {
  return typeof value === "number" && Number.isFinite(value) ? value.toFixed(digits) : "n/a";
}

/** The evidence a harness selection dialog shows: gate model, level, estimate and bound, MDE, insight, qualification. */
export function gateLines(row: Record<string, unknown>): string {
  const evidence = isRecord(row["evidence"]) ? row["evidence"] : {};
  const estimate = isRecord(evidence["estimate"]) ? evidence["estimate"] : {};
  const mde = isRecord(evidence["mde"]) ? evidence["mde"] : {};
  const insight = isRecord(row["insight"]) ? row["insight"] : undefined;
  const qualification = isRecord(row["qualification"]) ? row["qualification"] : undefined;
  const interval = Array.isArray(insight?.["interval_90"]) ? insight["interval_90"] : [];
  const lines = [
    `Gate model: ${String(evidence["gate_model"] ?? "unknown")} (${String(evidence["gate_profile"] ?? "")}); daily model: ${String(row["daily_model"] ?? "not configured")}`,
    `Level: ${String(evidence["evidence_level"] ?? "none")} (${String(evidence["state"] ?? "not_started")}, ${String(evidence["reason"] ?? "")})`,
    `Estimate: ${fixed(estimate["mean"])}, 95% lower bound ${fixed(estimate["lower_95"])} over ${String(estimate["n"] ?? 0)} tasks`,
    mde["available"] === true
      ? `MDE: gain ${fixed(mde["mde_gain"])}, harm ${fixed(mde["mde_harm"])}${typeof mde["warning"] === "string" && mde["warning"] ? ` — ${mde["warning"]}` : ""}`
      : "MDE: not available",
    insight === undefined
      ? "Daily-model insight: none"
      : `Daily-model insight (${String(insight["model"] ?? "?")}): ${String(insight["status"] ?? "?")}${insight["note"] ? ` (${String(insight["note"])})` : ""}, `
        + `estimate ${fixed(insight["estimate"])} [${fixed(interval[0])}, ${fixed(interval[1])}], flag ${String(insight["flag"] ?? "n/a")}`,
    qualification === undefined
      ? "Pool qualification: none"
      : `Pool qualification: ${String(qualification["status"] ?? "?")}${qualification["control_called_inferior"] === undefined || qualification["control_called_inferior"] === null ? "" : `, do-nothing control ${qualification["control_called_inferior"] === true ? "detected" : "not detected"}`}`,
  ];
  return lines.join("\n");
}

/** Harness selection follows the graded gate: a final non_inferior needs the gate-model acknowledgement when the
 * models differ; a final insufficient needs the stronger acknowledgement; inferior, none and continuing are refused. */
async function confirmAction(ui: WorkflowUi, row: Record<string, unknown>, choice: string): Promise<Record<string, unknown> | undefined> {
  if (choice === "select" && row["kind"] === "harness") {
    const evidence = isRecord(row["evidence"]) ? row["evidence"] : {};
    const level = String(evidence["evidence_level"] ?? "none");
    const reason = String(evidence["reason"] ?? "");
    const details = gateLines(row);
    if (level !== "non_inferior" && level !== "insufficient")
      throw new Error(`Gate evidence is ${level}${reason ? ` (${reason})` : ""}; this harness cannot be selected.`);
    if (evidence["state"] !== "final")
      throw new Error(`The gate is still continuing (${reason}); a continuing record cannot be selected. Queue a gate evaluation to resume it.`);
    if (level === "insufficient") {
      const yes = await ui.context.ui.dialog.confirm({ title: "Acknowledge insufficient gate evidence",
        message: `${details}\n\nThe gate found insufficient evidence. Select this harness anyway? Your acknowledgement is recorded with the selection.` });
      return yes ? { acknowledge_insufficient: true } : undefined;
    }
    if (row["gate_model_differs"] === true) {
      const yes = await ui.context.ui.dialog.confirm({ title: "Acknowledge the gate model",
        message: `${details}\n\nThe gate decided under ${String(evidence["gate_model"])}, not your daily model. Select on this evidence? Your acknowledgement is recorded.` });
      return yes ? { acknowledge_gate_model: true } : undefined;
    }
    return await ui.context.ui.dialog.confirm({ title: "Confirm harness selection", message: `${details}\n\nApply this harness? Stream state stays unchanged.` }) ? {} : undefined;
  }
  return await ui.context.ui.dialog.confirm({ title: "Confirm recommendation action", message: "Apply the displayed operator action? Stream state stays unchanged." }) ? {} : undefined;
}

/** Validate a finite positive operator budget and show the planned cost before creating an evaluation job, never a promotion. */
async function queueGate(ui: WorkflowUi, id: string | undefined): Promise<void> {
  const raw = await ui.context.ui.dialog.prompt({ title: "Gate evaluation budget (USD)", placeholder: "2.0" });
  if (raw === undefined) return;
  const cap = Number(raw);
  if (!Number.isFinite(cap) || cap <= 0) throw new Error("Budget must be finite and positive.");
  const preview = await ui.call("recommend.preview", { id, cap_usd: cap });
  const warnings = Array.isArray(preview["warnings"]) ? preview["warnings"].map(String) : [];
  const plan = `Planned at most ${String(preview["planned_max_replays"] ?? "?")} gate replays, expected $${fixed(preview["expected_cost_usd"], 2)}`
    + ` (insight if due: $${fixed(preview["insight_expected_cost_usd_if_due"], 2)}).`;
  if (await ui.context.ui.dialog.confirm({ title: "Queue gate evaluation",
    message: [plan, ...warnings, `Allow up to $${String(cap)} for this evaluation? It continues from recorded evidence and never promotes a harness.`].join("\n") }))
    await ui.show("Gate evaluation", await ui.call("recommend.evaluate", { id, cap_usd: cap }));
}

/** Show only selected deliverables; diff/report previews are bounded and never auto-applied. */
async function runs(ui: WorkflowUi): Promise<void> {
  const result = await ui.call("runs.list");
  const rows = records(result["runs"]).slice(0, 100);
  if (rows.length === 0) { await ui.show("No dispatched runs", result); return; }
  const picked = await ui.context.ui.dialog.select<string>({ title: "Dispatched work (nothing is applied automatically)",
    options: rows.map((row) => ({ title: `${String(row["id"])} — ${String(row["state"])}`, value: String(row["id"]),
      description: `spend $${String(row["spend"] ?? "unknown")} / cap $${String(row["budget_usd"])}` })) });
  const row = rows.find((entry) => entry["id"] === picked);
  if (row === undefined) return;
  const { diff_preview: diff, report_preview: report, ...metadata } = row;
  await ui.show("Run status and evidence", metadata);
  if (typeof diff === "string" && diff.length > 0)
    await ui.context.ui.dialog.alert({ title: "Selected patch — review and apply manually", message: diff });
  if (typeof report === "string" && report.length > 0)
    await ui.context.ui.dialog.alert({ title: "Selected investigation report", message: report });
}

/** The /evoh-status line of the gate/daily-model transfer report; empty when the workflow is unavailable. */
export async function transferStatusLine(fetch: () => Promise<Record<string, unknown>>): Promise<string> {
  try {
    const report = await fetch();
    return typeof report["line"] === "string" ? report["line"].slice(0, 600) : "";
  } catch {
    return "";
  }
}

/** Validate array elements from the untrusted RPC boundary; ignore malformed rows. */
function records(value: unknown): Record<string, unknown>[] {
  return Array.isArray(value) ? value.filter(isRecord) : [];
}

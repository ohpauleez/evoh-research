/**
 * Pure formatting helpers for the TUI part (kept apart so tests need no TUI runtime).
 */
export const PROFILES = ["stock", "evoh-observe", "evoh-memory", "evoh-views", "evoh-rlm", "evoh-full",
  "stock+programs", "evoh-observe+programs", "evoh-memory+programs", "evoh-views+programs", "evoh-rlm+programs", "evoh-full+programs"] as const;
export type ProfileName = (typeof PROFILES)[number];

/** Narrow an unknown value to a plain object. */
export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** The `result` object of an RPC reply (outputs are untyped JSON Schema values). */
export function resultOf(reply: unknown): Record<string, unknown> {
  return isRecord(reply) && isRecord(reply["result"]) ? reply["result"] : {};
}

/** Accept exactly one known profile spec; unknown or duplicated suffixes fail closed without throwing. */
export function isProfile(value: string): value is ProfileName {
  return (PROFILES as readonly string[]).includes(value);
}

/** One-line summary of a status result for a toast. */
export function statusLine(result: unknown): string {
  if (!isRecord(result)) {
    return "evoh: no status";
  }
  if (result["ok"] === false) {
    return `evoh: unavailable (${String(result["error"] ?? "unknown")})`;
  }
  const settings = isRecord(result["settings"]) ? result["settings"] : {};
  const local = isRecord(result["local"]) ? result["local"] : {};
  const capture = settings["capture"] === true ? "capture on" : "capture off";
  const omissions = Array.isArray(local["omissions"]) ? local["omissions"].length : 0;
  return `evoh: ${String(settings["profile_spec"] ?? settings["profile"] ?? "?")}, ${capture}${omissions > 0 ? `, ${String(omissions)} omissions` : ""}`;
}

/** Status before any session exists: what a new session in this repository will start with. */
export function defaultsLine(result: unknown): string {
  if (!isRecord(result)) {
    return "evoh: no status";
  }
  if (result["ok"] === false) {
    return `evoh: unavailable (${String(result["error"] ?? "unknown")})`;
  }
  const d = isRecord(result["defaults"]) ? result["defaults"] : undefined;
  if (d === undefined) {
    return "evoh: no session yet";
  }
  const capture = d["capture"] === true ? "capture on" : "capture off";
  const captured = typeof d["captured_sessions"] === "number" ? d["captured_sessions"] : 0;
  return `evoh: no session yet; new sessions start as ${String(d["profile_spec"] ?? d["profile"] ?? "?")}, ${capture} (${String(captured)} captured so far)`;
}

/** What to do when a command needs a session and none is on screen. */
export function noSessionMessage(command: string, shellHint?: string): string {
  const base = `No session yet: send your first message to start one, then run ${command} again.`;
  return shellHint === undefined ? base : `${base} To change the default for new sessions, run \`${shellHint}\` in the repository.`;
}

/**
 * The scheduler part of `/evoh-status`: daemon state, counts, the pause reason and each queued job's
 * blocking reason, bounded. A status the sidecar could not read shows its error instead of failing.
 * @returns Empty text when the result has no scheduler section.
 */
export function schedulerLines(result: unknown): string {
  if (!isRecord(result) || !isRecord(result["scheduler"])) return "";
  const s = result["scheduler"];
  if (s["status"] === "error") return `Scheduler: unavailable (${String(s["error"] ?? "unknown error").slice(0, 300)})`;
  const blocked = Array.isArray(s["jobs"])
    ? s["jobs"].filter(isRecord).filter((j) => j["state"] === "queued").slice(0, 10)
      .map((j) => `${String(j["kind"] ?? "?")} ${String(j["id"] ?? "?").slice(0, 12)}: ${String(j["blocked_reason"] ?? "ready")}`)
    : [];
  const summary = JSON.stringify({ counts: s["counts"], paused_reason: s["paused_reason"] ?? null, next_job_id: s["next_job_id"] ?? null,
    budgets: s["budgets"] }, null, 2);
  return [`Scheduler: ${String(s["status"] ?? "unavailable")}`, ...blocked, summary].join("\n").slice(0, 4000);
}

/**
 * Render at most nine validated capability rows from a status response; never invent active defaults.
 * @returns Empty text for older sidecars. Malformed or unknown statuses are shown as unavailable.
 * @remarks Pure boundary formatter; does not change settings or perform I/O.
 * @example capabilityLines({ capabilities: { components: [] } }) === ""
 */
export function capabilityLines(result: unknown): string {
  if (!isRecord(result)) return "";
  const matrix = result["capabilities"];
  if (!isRecord(matrix) || !Array.isArray(matrix["components"])) return "";
  const lines: string[] = [];
  for (const row of matrix["components"].slice(0, 9)) {
    if (!isRecord(row) || typeof row["component"] !== "string") continue;
    const status = ["active", "partial", "advisory", "inactive"].includes(String(row["status"])) ? String(row["status"]) : "unavailable";
    const fields = Array.isArray(row["active_fields"]) ? row["active_fields"].filter((v): v is string => typeof v === "string").slice(0, 12) : [];
    const reason = typeof row["reason"] === "string" ? ` — ${row["reason"].slice(0, 400)}` : "";
    lines.push(`${row["component"].slice(0, 80)}: ${status}${fields.length > 0 ? ` (${fields.join(", ")})` : ""}${reason}`);
  }
  return lines.join("\n");
}

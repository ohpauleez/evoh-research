/**
 * Pure formatting helpers for the TUI part (kept apart so tests need no TUI runtime).
 */
export const PROFILES = ["stock", "evoh-observe", "evoh-memory", "evoh-views", "evoh-rlm", "evoh-full"] as const;
export type ProfileName = (typeof PROFILES)[number];

/** Narrow an unknown value to a plain object. */
export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** The `result` object of an RPC reply (outputs are untyped JSON Schema values). */
export function resultOf(reply: unknown): Record<string, unknown> {
  return isRecord(reply) && isRecord(reply["result"]) ? reply["result"] : {};
}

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
  return `evoh: ${String(settings["profile"] ?? "?")}, ${capture}${omissions > 0 ? `, ${String(omissions)} omissions` : ""}`;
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
  return `evoh: no session yet; new sessions start as ${String(d["profile"] ?? "?")}, ${capture} (${String(captured)} captured so far)`;
}

/** What to do when a command needs a session and none is on screen. */
export function noSessionMessage(command: string, shellHint?: string): string {
  const base = `No session yet: send your first message to start one, then run ${command} again.`;
  return shellHint === undefined ? base : `${base} To change the default for new sessions, run \`${shellHint}\` in the repository.`;
}

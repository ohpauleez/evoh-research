/**
 * Pure helper utilities for message extraction, bwrap filesystem command wrapping
 * (preserving realistic network access per operator direction), shadow-cost estimation,
 * and redacted synchronous JSONL telemetry.
 */

import * as fs from "node:fs";
import * as path from "node:path";
import type { PluginOptions } from "./state.js";

/** Single-quote POSIX shell escaping for safe bwrap argument wrapping. */
export function shellQuote(arg: string): string {
  return "'" + arg.replaceAll("'", "'\\''") + "'";
}

/** Extract user prompt text safely from OpenCode V2 SessionRequestMessage arrays. */
export function extractLatestUserText(messages: readonly unknown[]): string {
  for (let i = messages.length - 1; i >= 0; i -= 1) {
    const msg = messages[i] as { role?: unknown; content?: unknown } | undefined;
    if (!msg || msg.role !== "user") {
      continue;
    }
    if (typeof msg.content === "string" && msg.content.trim().length > 0) {
      return msg.content.trim().slice(0, 2000);
    }
    if (Array.isArray(msg.content)) {
      const parts: string[] = [];
      for (const p of msg.content) {
        const part = p as { type?: unknown; text?: unknown } | undefined;
        if (part && part.type === "text" && typeof part.text === "string") {
          parts.push(part.text);
        }
      }
      const joined = parts.join("\n").trim();
      if (joined.length > 0) {
        return joined.slice(0, 2000);
      }
    }
  }
  return "";
}

/** Estimate total character length across outgoing system + messages arrays. */
export function estimateRequestChars(system: readonly unknown[], messages: readonly unknown[]): number {
  let total = 0;
  for (const s of system) {
    const sp = s as { text?: unknown } | undefined;
    if (sp && typeof sp.text === "string") {
      total += sp.text.length;
    }
  }
  for (const m of messages) {
    const msg = m as { content?: unknown } | undefined;
    if (!msg) continue;
    if (typeof msg.content === "string") {
      total += msg.content.length;
    } else if (Array.isArray(msg.content)) {
      for (const p of msg.content) {
        const part = p as { text?: unknown } | undefined;
        if (part && typeof part.text === "string") {
          total += part.text.length;
        }
      }
    }
  }
  return total;
}

/**
 * Wrap an untrusted candidate shell command inside Bubblewrap (`bwrap`) isolating the filesystem
 * from hidden repo/oracle/config paths while preserving network access (`online_logged` mode).
 */
export function wrapShellInBwrap(
  command: string,
  workspaceDir: string,
  venvDir: string,
): { readonly command: string; readonly env: Record<string, string | undefined> } {
  const absWs = path.resolve(workspaceDir);
  const absVenv = path.resolve(venvDir);
  const innerPath = `/workspace/.sandbox_bin:${absVenv}/bin:/usr/local/bin:/usr/bin:/bin`;

  const bwrapArgs: string[] = [
    "/usr/bin/bwrap",
    "--die-with-parent",
    "--unshare-pid",
    "--proc", "/proc",
    "--dev", "/dev",
    "--tmpfs", "/tmp",
    "--ro-bind", "/usr", "/usr",
    "--ro-bind", "/lib", "/lib",
    "--ro-bind-try", "/lib64", "/lib64",
    "--ro-bind", "/bin", "/bin",
    "--ro-bind", "/etc", "/etc",
    "--ro-bind", absVenv, absVenv,
    "--bind", absWs, "/workspace",
    "--chdir", "/workspace",
    "--clearenv",
    "--setenv", "PATH", innerPath,
    "--setenv", "HOME", "/workspace",
    "--setenv", "TMPDIR", "/tmp",
    "--setenv", "PYTHONDONTWRITEBYTECODE", "1",
    "/bin/sh", "-c", command,
  ];

  const wrapped = bwrapArgs.map(shellQuote).join(" ");
  const cleanEnv: Record<string, string | undefined> = {
    PATH: "/usr/bin:/bin",
    HOME: absWs,
    TMPDIR: "/tmp",
  };
  return { command: wrapped, env: cleanEnv };
}

/** Compute shadow API USD from OpenCode step token usage payload (including reasoning & cache.write)
 *  and native reported step cost, taking max(computed, nativeCost) so spend is never undercounted. */
export function computeStepShadowUsd(
  tokens: Record<string, unknown> | undefined,
  opts: PluginOptions,
  nativeStepCost?: unknown,
): number {
  const num = (v: unknown): number => (typeof v === "number" && Number.isFinite(v) && v > 0 ? v : 0);
  const reported = num(nativeStepCost);
  if (!tokens) return reported;
  const inputTok = num(tokens.input);
  const outputTok = num(tokens.output);
  const reasoningTok = num(tokens.reasoning);
  const cacheObj = tokens.cache as Record<string, unknown> | undefined;
  const cacheReadTok = num(cacheObj?.read);
  const cacheWriteTok = num(cacheObj?.write);
  const computed =
    (inputTok * opts.inputUsdPerMTok +
      (outputTok + reasoningTok) * opts.outputUsdPerMTok +
      cacheReadTok * opts.cacheReadUsdPerMTok +
      cacheWriteTok * (1.25 * opts.inputUsdPerMTok)) /
    1_000_000;
  return Math.max(computed, reported);
}

/** Synchronously append a redacted JSONL telemetry record to disk. */
export function appendRedactedTelemetry(
  outPath: string,
  secretToken: string,
  record: Record<string, unknown>,
): void {
  const dir = path.dirname(outPath);
  fs.mkdirSync(dir, { recursive: true });
  let line = JSON.stringify({ ts_utc: new Date().toISOString(), ...record });
  if (secretToken.length >= 6) {
    line = line.replaceAll(secretToken, "[REDACTED_TOKEN]");
  }
  fs.appendFileSync(outPath, `${line}\n`, { encoding: "utf8" });
}

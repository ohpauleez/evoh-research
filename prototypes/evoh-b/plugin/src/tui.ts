/**
 * TUI part of the evoh plugin: operator toggles that run without a model turn (full-p-plan §7.1).
 *
 * @remarks
 * Slash commands call the server part's RPC (`evoh.featureStatus`, `evoh.setSession`,
 * `evoh.captureNow`) for the session on screen and report through toasts and dialogs. Nothing here
 * reaches the model. When the server part runs without features, every command says so.
 * A session exists only after its first message: on the home screen `/evoh-status` reports what a
 * new session will start with, and the other commands say how to start one.
 *
 * Commands: `/evoh-status`, `/evoh-capture on|off|now`, `/evoh-profile [name]`, `/evoh-card`.
 */
import { Plugin } from "@opencode/plugin/tui";
import { EvohRpc } from "./rpc.js";
import { registerDailyWorkflows, transferStatusLine } from "./tui-workflows.js";
import { capabilityLines, defaultsLine, isProfile, isRecord, noSessionMessage, PROFILES, resultOf, schedulerLines, statusLine } from "./tui-format.js";

export default Plugin.define({
  id: "evoh-tui",
  setup(context) {
    registerDailyWorkflows(context);
    const rpc = context.client.rpc(EvohRpc);
    const location = (): { directory: string } | undefined => {
      const dir = context.location?.directory;
      return typeof dir === "string" ? { directory: dir } : undefined;
    };
    const options = (): { location: { directory: string } } | undefined => {
      const loc = location();
      return loc === undefined ? undefined : { location: loc };
    };
    const currentSession = (): string | undefined => {
      const route = context.ui.router.current();
      return route.type === "session" ? route.sessionID : undefined;
    };
    const toast = (message: string, variant: "info" | "success" | "warning" | "error" = "info"): void => {
      context.ui.toast.show({ title: "evoh", message, variant, duration: variant === "info" ? 4_000 : 8_000 });
    };
    const guarded = async (run: () => Promise<void>): Promise<void> => {
      try {
        await run();
      } catch (cause: unknown) {
        toast(cause instanceof Error ? cause.message : String(cause), "error");
      }
    };
    /** Sessions exist only after their first message; commands on the home screen explain that. */
    const withSession = async (command: string, shellHint: string | undefined, run: (sessionID: string) => Promise<void>): Promise<void> => {
      const sid = currentSession();
      if (sid === undefined) {
        toast(noSessionMessage(command, shellHint), "warning");
        return;
      }
      await guarded(async () => await run(sid));
    };

    context.keymap.layer(() => ({
      mode: "global",
      commands: [
        {
          id: "evoh.status",
          title: "evoh: session status",
          group: "evoh",
          palette: true,
          slash: { name: "evoh-status" },
          run: async () =>
            await guarded(async () => {
              const sid = currentSession();
              const res = await rpc.featureStatus({ sessionID: sid ?? "" }, options());
              const result = resultOf(res);
               const summary = sid === undefined ? defaultsLine(result) : statusLine(result);
               const capabilities = capabilityLines(result);
               const health = isRecord(result["health"]) ? result["health"] : {};
               const protocolError = typeof health["dailyProtocolError"] === "string" ? health["dailyProtocolError"] : "";
               const scheduling = schedulerLines(result);
               // One line of the gate/daily-model transfer report; an unavailable workflow adds nothing.
               const transferText = await transferStatusLine(async () =>
                 resultOf(await rpc.dailyWorkflow({ action: "recommend.transfer", args: {} }, options())));
               if (capabilities.length > 0) {
                 await context.ui.dialog.alert({ title: "evoh status and capabilities", message: [summary, protocolError, capabilities, scheduling, transferText].filter(Boolean).join("\n\n") });
               } else {
                 toast(protocolError || summary, protocolError.length > 0 ? "error" : "info");
              }
            }),
        },
        {
          id: "evoh.capture",
          title: "evoh: capture on/off/now for this session",
          group: "evoh",
          palette: true,
          slash: { name: "evoh-capture", arguments: true },
          run: async (input?: string) =>
            await withSession("/evoh-capture", "evoh daily capture on|off", async (sid) => {
              const arg = (input ?? "").trim().toLowerCase();
              if (arg === "now") {
                const res = await rpc.captureNow({ sessionID: sid }, options());
                const r = resultOf(res);
                toast(r["stored"] === true ? `captured (rev ${String(r["revision"])}, ${String(r["split"])})` : `not captured: ${String(r["reason"])}`);
                return;
              }
              if (arg !== "on" && arg !== "off") {
                toast("usage: /evoh-capture on | off | now", "warning");
                return;
              }
              const res = await rpc.setSession({ sessionID: sid, capture: arg === "on" }, options());
              const r = resultOf(res);
              toast(r["ok"] === true ? `capture ${arg} for this session` : `failed: ${String(r["error"])}`);
            }),
        },
        {
          id: "evoh.profile",
          title: "evoh: switch this session's profile",
          group: "evoh",
          palette: true,
          slash: { name: "evoh-profile", arguments: true },
          run: async (input?: string) =>
            await withSession("/evoh-profile", "evoh daily profile <name>", async (sid) => {
              let choice = (input ?? "").trim();
              if (choice.length === 0) {
                const picked = await context.ui.dialog.select<string>({
                  title: "evoh profile for this session",
                  options: PROFILES.map((p) => ({ title: p, value: p })),
                });
                choice = picked ?? "";
              }
              if (!isProfile(choice)) {
                if (choice.length > 0) toast(`unknown profile ${choice}`, "warning");
                return;
              }
              const res = await rpc.setSession({ sessionID: sid, profile: choice }, options());
              const r = resultOf(res);
              toast(r["ok"] === true ? `profile ${choice}` : `failed: ${String(r["error"])}`);
            }),
        },
        {
          id: "evoh.card",
          title: "evoh: session card for the research notebook",
          group: "evoh",
          palette: true,
          slash: { name: "evoh-card" },
          run: async () =>
            await withSession("/evoh-card", undefined, async (sid) => {
              const res = await rpc.featureStatus({ sessionID: sid }, options());
              const r = resultOf(res);
              const card = typeof r["card"] === "string" ? r["card"] : statusLine(r);
              await context.ui.dialog.alert({ title: "evoh session card", message: card });
            }),
        },
      ],
    }));
  },
});

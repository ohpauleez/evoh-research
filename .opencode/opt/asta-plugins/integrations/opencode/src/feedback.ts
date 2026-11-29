import type { Context } from "@opencode/plugin/tui/context"
import type { RpcEventPayload } from "@opencode/client"
import type { Asta } from "./rpc.js"

/**
 * Show valid live feedback only in its location and active session (or home
 * during command navigation). Returns the dialog lifetime, or nothing when
 * filtered; no session input or model work is created.
 */
export function showFeedback(ctx: Context, event: RpcEventPayload<typeof Asta, "status">): Promise<void> | undefined {
  const location = ctx.location ?? ctx.data.location.default()
  if (event.location?.directory !== location.directory) return
  const { sessionID, text } = event.data
  if (typeof sessionID !== "string" || typeof text !== "string") return
  const route = ctx.ui.router.current()
  if (route.type === "session" && route.sessionID !== sessionID) return
  if (route.type === "plugin") return
  return ctx.ui.dialog.alert({ title: "Asta skills", message: text })
}

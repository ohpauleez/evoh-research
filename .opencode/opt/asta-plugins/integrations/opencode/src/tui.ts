import { Plugin } from "@opencode/plugin/tui"
import { Asta } from "./rpc.js"
import { showFeedback } from "./feedback.js"

export default Plugin.define({
  id: "asta.tui",
  /** Subscribe during setup; unloading disposes the listener. No model work is scheduled. */
  setup(ctx) {
    return ctx.client.rpc(Asta).events.on("status", (event) => {
      void showFeedback(ctx, event)
    })
  },
})

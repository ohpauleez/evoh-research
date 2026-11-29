import assert from "node:assert/strict"
import test from "node:test"
import { showFeedback } from "../dist/feedback.js"

test("live status opens a dialog for the invoking session, including home navigation", async () => {
  const dialogs = []
  let route = { type: "session", sessionID: "ses_active" }
  const ctx = {
    data: { location: { default: () => ({ directory: "/research" }) } },
    ui: {
      router: { current: () => route },
      dialog: { alert: async (dialog) => { dialogs.push(dialog) } },
    },
  }
  const event = { location: { directory: "/research" }, data: { sessionID: "ses_active", text: "0/27 advertised" } }
  await showFeedback(ctx, event)
  assert.deepEqual(dialogs, [{ title: "Asta skills", message: "0/27 advertised" }])
  route = { type: "home" }
  await showFeedback(ctx, event)
  assert.equal(dialogs.length, 2)
  route = { type: "session", sessionID: "ses_other" }
  await showFeedback(ctx, event)
  route = { type: "plugin" }
  await showFeedback(ctx, event)
  route = { type: "home" }
  await showFeedback(ctx, { ...event, location: { directory: "/other-project" } })
  await showFeedback(ctx, { ...event, data: { sessionID: "ses_active", text: null } })
  assert.equal(dialogs.length, 2, "background sessions, other locations and malformed feedback must not interrupt the UI")
})

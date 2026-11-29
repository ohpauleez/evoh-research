import { Rpc } from "@opencode/plugin/rpc"

/** Live management feedback, scoped by OpenCode location and invoking session. */
export const Asta = Rpc.define({
  id: "asta",
  methods: {},
  events: {
    status: {
      schema: {
        type: "object",
        properties: { sessionID: { type: "string" }, text: { type: "string" } },
        required: ["sessionID", "text"],
        additionalProperties: false,
      },
    },
  },
})

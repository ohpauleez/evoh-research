/**
 * Typed OpenCode v2.4.4 plugin RPC contract for the EvoH gateway.
 *
 * @remarks
 * Uses JSON Schema definitions so the contract has zero third-party validator dependencies
 * and can be invoked directly over HTTP via `POST /api/rpc/evoh/<method>`.
 */
import { Rpc } from "@opencode/plugin/rpc";

const STRING_MAP_SCHEMA = {
  type: "object",
  additionalProperties: { type: "string" },
} as const;

const RESULT_SCHEMA = {
  type: "object",
  properties: { result: { type: "object", additionalProperties: true } },
  required: ["result"],
  additionalProperties: false,
} as const;

const REASON_SCHEMA = {
  type: "object",
  properties: { reason: { type: "string" } },
  required: ["reason"],
  additionalProperties: false,
} as const;

/**
 * RPC contract exposed by the EvoH OpenCode server plugin under namespace `evoh`.
 */
export const EvohRpc = Rpc.define({
  id: "evoh",
  methods: {
    health: {
      input: { type: "object", additionalProperties: false },
      output: {
        type: "object",
        properties: {
          pluginId: { type: "string" },
          mode: { type: "string" },
          suppressTitles: { type: "boolean" },
          pendingPayloads: { type: "number" },
          replayRules: { type: "number" },
          captureCount: { type: "number" },
          droppedCaptures: { type: "number" },
          replayedRequests: { type: "number" },
          editorShell: { type: "string" },
        },
        required: [
          "pluginId",
          "mode",
          "suppressTitles",
          "pendingPayloads",
          "replayRules",
          "captureCount",
          "droppedCaptures",
          "replayedRequests",
        ],
        additionalProperties: false,
      },
    },
    setMode: {
      input: {
        type: "object",
        properties: {
          mode: { type: "string", enum: ["observe", "record", "replay"] },
          suppressTitles: { type: "boolean" },
        },
        required: ["mode"],
        additionalProperties: false,
      },
      output: {
        type: "object",
        properties: {
          mode: { type: "string" },
          suppressTitles: { type: "boolean" },
        },
        required: ["mode", "suppressTitles"],
        additionalProperties: false,
      },
      errors: {
        invalid_mode: {
          type: "object",
          properties: { mode: { type: "string" } },
          required: ["mode"],
          additionalProperties: false,
        },
      },
    },
    registerPayload: {
      input: {
        type: "object",
        properties: {
          id: { type: "string" },
          sessionID: { type: "string" },
          system: { type: "array", items: { type: "string" } },
          messages: {
            type: "array",
            items: {
              type: "object",
              properties: {
                role: { type: "string", enum: ["user", "assistant"] },
                text: { type: "string" },
              },
              required: ["role", "text"],
              additionalProperties: false,
            },
          },
          options: { type: "object", additionalProperties: true },
        },
        required: ["id", "system", "messages"],
        additionalProperties: false,
      },
      output: {
        type: "object",
        properties: {
          registered: { type: "boolean" },
          id: { type: "string" },
          sentinel: { type: "string" },
        },
        required: ["registered", "id", "sentinel"],
        additionalProperties: false,
      },
      errors: {
        invalid_payload: {
          type: "object",
          properties: { reason: { type: "string" } },
          required: ["reason"],
          additionalProperties: false,
        },
      },
    },
    registerReplay: {
      input: {
        type: "object",
        properties: {
          ruleID: { type: "string" },
          sessionID: { type: "string" },
          kind: { type: "string", enum: ["primary", "compaction", "title", "generate"] },
          urlContains: { type: "string" },
          bodyContains: { type: "string" },
          status: { type: "number" },
          headers: STRING_MAP_SCHEMA,
          body: { type: "string" },
          uses: { type: "number" },
        },
        required: ["ruleID", "status", "body"],
        additionalProperties: false,
      },
      output: {
        type: "object",
        properties: {
          registered: { type: "boolean" },
          ruleID: { type: "string" },
          activeRules: { type: "number" },
        },
        required: ["registered", "ruleID", "activeRules"],
        additionalProperties: false,
      },
      errors: {
        invalid_replay: {
          type: "object",
          properties: { reason: { type: "string" } },
          required: ["reason"],
          additionalProperties: false,
        },
      },
    },
    clearReplay: {
      input: { type: "object", additionalProperties: false },
      output: {
        type: "object",
        properties: { cleared: { type: "number" } },
        required: ["cleared"],
        additionalProperties: false,
      },
    },
    getCaptures: {
      input: {
        type: "object",
        properties: {
          sessionID: { type: "string" },
          sinceSequence: { type: "number" },
        },
        additionalProperties: false,
      },
      output: {
        type: "object",
        properties: {
          droppedCaptures: { type: "number" },
          captures: { type: "array", items: { type: "object", additionalProperties: true } },
        },
        required: ["droppedCaptures", "captures"],
        additionalProperties: false,
      },
    },
    clearCaptures: {
      input: { type: "object", additionalProperties: false },
      output: {
        type: "object",
        properties: { cleared: { type: "number" } },
        required: ["cleared"],
        additionalProperties: false,
      },
    },
    exportReplayRules: {
      input: {
        type: "object",
        properties: {
          sessionID: { type: "string" },
        },
        additionalProperties: false,
      },
      output: {
        type: "object",
        properties: {
          rules: {
            type: "array",
            items: { type: "object", additionalProperties: true },
          },
        },
        required: ["rules"],
        additionalProperties: false,
      },
    },
    featureStatus: {
      input: {
        type: "object",
        properties: { sessionID: { type: "string" } },
        additionalProperties: false,
      },
      output: RESULT_SCHEMA,
      errors: { features_disabled: REASON_SCHEMA },
    },
    setSession: {
      input: {
        type: "object",
        properties: {
          sessionID: { type: "string" },
          profile: {
            type: "string",
            enum: ["stock", "evoh-observe", "evoh-memory", "evoh-views", "evoh-rlm", "evoh-full",
              "stock+programs", "evoh-observe+programs", "evoh-memory+programs", "evoh-views+programs",
              "evoh-rlm+programs", "evoh-full+programs"],
          },
          capture: { type: "boolean" },
        },
        required: ["sessionID"],
        additionalProperties: false,
      },
      output: RESULT_SCHEMA,
      errors: { features_disabled: REASON_SCHEMA },
    },
    captureNow: {
      input: {
        type: "object",
        properties: { sessionID: { type: "string" } },
        required: ["sessionID"],
        additionalProperties: false,
      },
      output: RESULT_SCHEMA,
      errors: { features_disabled: REASON_SCHEMA },
    },
    dailyWorkflow: {
      input: {
        type: "object",
        properties: {
          action: { type: "string", enum: ["dispatch.list", "dispatch.edit", "dispatch.validate", "dispatch.confirm", "dispatch.discard",
            "runs.list", "recommend.list", "recommend.refresh", "recommend.evaluate", "recommend.preview", "recommend.transfer",
            "recommend.select", "recommend.reject", "recommend.retract", "recommend.rollback",
            "scheduler.status", "harness.reload"] },
          sessionID: { type: "string" },
          args: { type: "object", additionalProperties: true },
        },
        required: ["action"],
        additionalProperties: false,
      },
      output: RESULT_SCHEMA,
      errors: { features_disabled: REASON_SCHEMA },
    },
  },
  events: {},
});

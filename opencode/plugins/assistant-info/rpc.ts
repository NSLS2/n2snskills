import { Rpc } from "@opencode/plugin/rpc"

const strings = { type: "string" } as const
const cacheSchema = {
  type: "object",
  properties: { read: strings, write: strings, processed: strings },
  additionalProperties: false,
} as const

export const AssistantInfo = Rpc.define({
  id: "assistant-info",
  methods: {
    address: {
      input: { type: "object", additionalProperties: false },
      output: { type: "object", properties: { routerUrl: strings }, additionalProperties: false },
    },
    status: {
      input: { type: "object", additionalProperties: false },
      output: {
        type: "object",
        properties: {
          tokens: {
            type: "array",
            items: {
              type: "object",
              properties: { name: strings, state: strings, left: strings, access: strings },
              required: ["name", "state", "left", "access"],
              additionalProperties: false,
            },
          },
          hub: strings,
          router: strings,
          gateway: {
            type: "object",
            properties: {
              tier: strings,
              day: strings,
              month: strings,
              note: strings,
              dayPercent: { type: "number" },
              monthPercent: { type: "number" },
              dayCache: cacheSchema,
              monthCache: cacheSchema,
              cost: {
                type: "object",
                properties: { day: strings, month: strings },
                required: ["day", "month"],
                additionalProperties: false,
              },
            },
            required: ["tier", "day", "month", "note"],
            additionalProperties: false,
          },
        },
        required: ["tokens"],
        additionalProperties: false,
      },
    },
  },
  events: {},
})

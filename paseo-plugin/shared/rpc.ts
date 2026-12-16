import { defineRpc } from "@getpaseo/plugin";
import { z } from "zod";

/** One bird as the Roost HTTP API reports it. */
export const BirdSchema = z.object({
  id: z.string(),
  name: z.string(),
  role: z.string(),
  channel: z.string(),
  model: z.string(),
  thinking: z.string(),
  paused: z.boolean(),
  state: z.string(),
  intent: z.string().nullable().optional(),
  last_active_at: z.string().nullable().optional(),
  turn_count: z.number(),
  degeneracy_score: z.number(),
  health: z.object({
    healthy: z.boolean(),
    reason: z.string().optional(),
    state: z.string().optional(),
  }).partial().nullable().optional(),
});

export const MessageSchema = z.object({
  id: z.number().nullable().optional(),
  ts: z.string(),
  channel: z.string(),
  author_type: z.string(),
  author_id: z.string(),
  author_name: z.string(),
  text: z.string(),
  mentions: z.array(z.string()).optional(),
});

export const RoostInfoSchema = z.object({
  name: z.string(),
  mission: z.string(),
  mode: z.string(),
  running: z.boolean(),
  paused_all: z.boolean(),
  default_model: z.string(),
  birds: z.array(BirdSchema),
  message_count: z.number(),
});

export const roostStatusRpc = defineRpc({
  name: "roost.status",
  input: z.object({}),
  output: z.object({ info: RoostInfoSchema }),
});

export const roostFeedRpc = defineRpc({
  name: "roost.feed",
  input: z.object({ limit: z.number().int().min(1).max(500).optional(), sinceId: z.number().int().optional() }),
  output: z.object({ messages: z.array(MessageSchema) }),
});

/** Post a message to the room; `@bird` mentions trigger immediately, `!commands` run a command. */
export const roostSayRpc = defineRpc({
  name: "roost.say",
  input: z.object({ text: z.string(), channel: z.string().optional() }),
  output: z.object({
    message: MessageSchema.nullable().optional(),
    reply: z.string().nullable().optional(),
    triggered: z.array(z.string()).optional(),
  }),
});

export const roostTriggerRpc = defineRpc({
  name: "roost.trigger",
  input: z.object({ birdId: z.string(), text: z.string().optional() }),
  output: z.object({ ok: z.boolean() }),
});

export const roostControlRpc = defineRpc({
  name: "roost.control",
  input: z.object({
    action: z.enum(["pause", "resume", "pauseBird", "resumeBird"]),
    birdId: z.string().optional(),
  }),
  output: z.object({ ok: z.boolean() }),
});

/** Configure where the Roost HTTP API lives (stored in the plugin settings). */
export const RoostConfigSchema = z.object({
  baseUrl: z.string().default("http://127.0.0.1:8787"),
  token: z.string().optional(),
});
export type RoostConfig = z.infer<typeof RoostConfigSchema>;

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
  workspace: z.string().nullable().optional(),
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
  meta: z.object({ thinking: z.string().optional() }).passthrough().optional(),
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

/** Round-2 RPCs return the raw JSON body of the Roost HTTP API as `result`. */
const AnyResult = z.object({ result: z.any() });

export const TaskStatusSchema = z.enum(["todo", "in_progress", "blocked", "done", "cancelled"]);

export const TasksRpcInput = z.discriminatedUnion("action", [
  z.object({
    action: z.literal("list"),
    status: z.string().optional(),
    assignee: z.string().optional(),
    channel: z.string().optional(),
    project: z.string().optional(),
  }),
  z.object({
    action: z.literal("add"),
    title: z.string(),
    description: z.string().optional(),
    priority: z.number().int().optional(),
    assignee: z.string().nullable().optional(),
    project: z.string().optional(),
  }),
  z.object({
    action: z.literal("update"),
    id: z.number().int(),
    patch: z.object({
      title: z.string().optional(),
      description: z.string().optional(),
      status: TaskStatusSchema.optional(),
      priority: z.number().int().optional(),
      assignee: z.string().nullable().optional(),
    }),
  }),
  z.object({ action: z.literal("remove"), id: z.number().int() }),
  z.object({ action: z.literal("note"), id: z.number().int(), text: z.string() }),
]);

export const roostTasksRpc = defineRpc({
  name: "roost.tasks",
  input: TasksRpcInput,
  output: AnyResult,
});

export const roostShiftsRpc = defineRpc({
  name: "roost.shifts",
  input: z.object({
    action: z.enum(["status", "next", "openVote", "closeVote", "castVote", "setShift"]),
    shift: z.string().optional(),
  }),
  output: AnyResult,
});

/** One entry of the `workspaces:` list in roost.yaml (the fields the setup assistant edits). */
export const WorkspaceEntrySchema = z.object({
  id: z.string().regex(/^[A-Za-z0-9_-]+$/, "workspace id must be alphanumeric with - or _"),
  root: z.string().min(1),
  name: z.string().optional(),
  description: z.string().optional(),
  tools: z.array(z.string()).nullable().optional(),
  permissions: z.record(z.string(), z.union([z.boolean(), z.string(), z.number()])).optional(),
  sandbox_profile: z.string().nullable().optional(),
  model: z.string().nullable().optional(),
});
export type WorkspaceEntry = z.infer<typeof WorkspaceEntrySchema>;

export const roostWorkspacesRpc = defineRpc({
  name: "roost.workspaces",
  input: z.discriminatedUnion("action", [
    z.object({ action: z.literal("list") }),
    z.object({ action: z.literal("show"), id: z.string() }),
    /** Add a workspace to roost.yaml (`workspaces:`), validating before writing. */
    z.object({ action: z.literal("add"), workspace: WorkspaceEntrySchema }),
    /** Replace the fields of an existing workspace in roost.yaml. */
    z.object({ action: z.literal("update"), id: z.string(), workspace: WorkspaceEntrySchema }),
    z.object({ action: z.literal("remove"), id: z.string() }),
  ]),
  output: AnyResult,
});

export const roostSshRpc = defineRpc({
  name: "roost.ssh",
  input: z.discriminatedUnion("action", [
    z.object({ action: z.literal("status") }),
    z.object({ action: z.literal("approve"), id: z.number().int(), seconds: z.number().int().optional() }),
    z.object({ action: z.literal("deny"), id: z.number().int(), reason: z.string().optional() }),
  ]),
  output: AnyResult,
});

export const roostBlogRpc = defineRpc({
  name: "roost.blog",
  input: z.discriminatedUnion("action", [
    z.object({ action: z.literal("status") }),
    z.object({ action: z.literal("entries"), status: z.string().optional() }),
    z.object({ action: z.literal("approve"), id: z.number().int(), annotation: z.string().optional() }),
    z.object({ action: z.literal("note"), id: z.number().int(), text: z.string() }),
    z.object({ action: z.literal("reject"), id: z.number().int(), reason: z.string().optional() }),
    z.object({ action: z.literal("draft"), title: z.string(), body: z.string() }),
  ]),
  output: AnyResult,
});

export const roostSetupRpc = defineRpc({
  name: "roost.setup",
  input: z.discriminatedUnion("action", [
    z.object({ action: z.literal("status") }),
    z.object({ action: z.literal("start") }),
    z.object({ action: z.literal("say"), text: z.string() }),
    z.object({ action: z.literal("save") }),
    z.object({ action: z.literal("cancel") }),
  ]),
  output: AnyResult,
});

/** Configure where the Roost HTTP API lives (stored in the plugin settings). */
export const RoostConfigSchema = z.object({
  baseUrl: z.string().default("http://127.0.0.1:8787"),
  token: z.string().optional(),
});
export type RoostConfig = z.infer<typeof RoostConfigSchema>;

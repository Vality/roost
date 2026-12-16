import { defineSettings } from "@getpaseo/plugin";
import { z } from "zod";

/** Host-level settings: where the Roost HTTP API lives and its optional token. */
export const roostSettings = defineSettings({
  id: "roost",
  scope: "host",
  version: 1,
  schema: z.object({
    baseUrl: z.string().default("http://127.0.0.1:8787"),
    token: z.string().optional(),
  }),
});

export type RoostSettingsValues = { baseUrl: string; token?: string };

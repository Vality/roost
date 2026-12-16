import type { PluginServerContext } from "@getpaseo/plugin/server";
import { roostSettings } from "./shared/settings";
import { roostApi, type RoostConfig } from "./server/roost-api";
import { roostControlRpc, roostFeedRpc, roostSayRpc, roostStatusRpc, roostTriggerRpc } from "./shared/rpc";

export default function contribute(server: PluginServerContext) {
  const settings = server.registerSettings(roostSettings);

  async function config(): Promise<RoostConfig> {
    const state = await settings.read();
    if (state.status === "invalid") throw new Error(`Roost settings invalid: ${state.error}`);
    const v = state.values as { baseUrl?: string; token?: string };
    return { baseUrl: v.baseUrl || "http://127.0.0.1:8787", token: v.token };
  }

  server.handle(roostStatusRpc, async () => ({ info: await roostApi.info(await config()) }));

  server.handle(roostFeedRpc, async (input) => {
    const out = await roostApi.messages(await config(), { limit: input.limit, sinceId: input.sinceId });
    return { messages: out.messages as any };
  });

  server.handle(roostSayRpc, async (input) => {
    const out = await roostApi.say(await config(), input.text, input.channel);
    return out as any;
  });

  server.handle(roostTriggerRpc, async (input) => ({
    ok: Boolean((await roostApi.trigger(await config(), input.birdId, input.text)).ok),
  }));

  server.handle(roostControlRpc, async (input) => {
    const cfg = await config();
    let out: { ok: boolean };
    if (input.action === "pause") out = await roostApi.pauseAll(cfg);
    else if (input.action === "resume") out = await roostApi.resumeAll(cfg);
    else if (input.action === "pauseBird" && input.birdId) out = await roostApi.pauseBird(cfg, input.birdId);
    else if (input.action === "resumeBird" && input.birdId) out = await roostApi.resumeBird(cfg, input.birdId);
    else throw new Error("roost.control: birdId is required for bird actions");
    return { ok: Boolean(out.ok) };
  });

  return () => {};
}

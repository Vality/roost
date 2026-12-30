import type { PluginServerContext } from "@getpaseo/plugin/server";
import { roostSettings } from "./shared/settings";
import { roostApi, type RoostConfig } from "./server/roost-api";
import {
  roostBlogRpc,
  roostControlRpc,
  roostFeedRpc,
  roostSayRpc,
  roostSetupRpc,
  roostShiftsRpc,
  roostSshRpc,
  roostStatusRpc,
  roostTasksRpc,
  roostTriggerRpc,
  roostWorkspacesRpc,
} from "./shared/rpc";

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

  server.handle(roostTasksRpc, async (input) => {
    const cfg = await config();
    if (input.action === "list") return { result: await roostApi.tasks(cfg, input) };
    if (input.action === "add") {
      return {
        result: await roostApi.addTask(cfg, {
          title: input.title,
          description: input.description,
          priority: input.priority,
          assignee: input.assignee,
          project: input.project,
        }),
      };
    }
    if (input.action === "update") return { result: await roostApi.updateTask(cfg, input.id, input.patch) };
    if (input.action === "remove") return { result: await roostApi.removeTask(cfg, input.id) };
    return { result: await roostApi.addTaskNote(cfg, input.id, input.text) };
  });

  server.handle(roostShiftsRpc, async (input) => {
    const cfg = await config();
    if (input.action === "status") return { result: await roostApi.shiftsStatus(cfg) };
    if (input.action === "next") return { result: await roostApi.nextShift(cfg) };
    if (input.action === "openVote") return { result: await roostApi.openVote(cfg) };
    if (input.action === "castVote") return { result: await roostApi.castVote(cfg, input.shift) };
    if (input.action === "closeVote") return { result: await roostApi.closeVote(cfg) };
    if (input.action === "setShift" && input.shift) return { result: await roostApi.setShift(cfg, input.shift) };
    throw new Error("roost.shifts: shift is required for setShift");
  });

  server.handle(roostSshRpc, async (input) => {
    const cfg = await config();
    if (input.action === "status") return { result: await roostApi.sshStatus(cfg) };
    if (input.action === "approve") return { result: await roostApi.sshApprove(cfg, input.id, input.seconds) };
    return { result: await roostApi.sshDeny(cfg, input.id, input.reason) };
  });

  server.handle(roostBlogRpc, async (input) => {
    const cfg = await config();
    if (input.action === "status") return { result: await roostApi.blogStatus(cfg) };
    if (input.action === "entries") return { result: await roostApi.blogEntries(cfg, input.status) };
    if (input.action === "approve") return { result: await roostApi.blogApprove(cfg, input.id, input.annotation) };
    if (input.action === "note") return { result: await roostApi.blogNote(cfg, input.id, input.text) };
    if (input.action === "reject") return { result: await roostApi.blogReject(cfg, input.id, input.reason) };
    return { result: await roostApi.blogDraft(cfg, input.title, input.body) };
  });

  server.handle(roostWorkspacesRpc, async (input) => {
    const cfg = await config();
    if (input.action === "list") return { result: await roostApi.workspaces(cfg) };
    if (input.action === "add") return { result: await roostApi.addWorkspace(cfg, input.workspace) };
    if (input.action === "update") return { result: await roostApi.updateWorkspace(cfg, input.id, input.workspace) };
    if (input.action === "remove") return { result: await roostApi.removeWorkspace(cfg, input.id) };
    return { result: await roostApi.workspace(cfg, input.id) };
  });

  server.handle(roostSetupRpc, async (input) => {
    const cfg = await config();
    if (input.action === "status") return { result: await roostApi.setupStatus(cfg) };
    if (input.action === "start") return { result: await roostApi.setupStart(cfg) };
    if (input.action === "say") return { result: await roostApi.setupSay(cfg, input.text) };
    if (input.action === "save") return { result: await roostApi.setupSave(cfg) };
    return { result: await roostApi.setupCancel(cfg) };
  });

  return () => {};
}

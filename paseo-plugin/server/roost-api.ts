/** A tiny HTTP client for the Roost API (no extra deps; global fetch on Node 18+). */

export type RoostConfig = { baseUrl: string; token?: string };

function headers(cfg: RoostConfig, json = true): Record<string, string> {
  const h: Record<string, string> = {};
  if (json) h["Content-Type"] = "application/json";
  if (cfg.token) h["Authorization"] = `Bearer ${cfg.token}`;
  return h;
}

async function call<T>(cfg: RoostConfig, method: string, path: string, body?: unknown): Promise<T> {
  const url = `${cfg.baseUrl.replace(/\/$/, "")}${path}`;
  const res = await fetch(url, {
    method,
    headers: headers(cfg, body !== undefined),
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) {
    const text = await res.text().catch(() => "");
    throw new Error(`Roost ${method} ${path} -> HTTP ${res.status}: ${text.slice(0, 300)}`);
  }
  return (await res.json()) as T;
}

export const roostApi = {
  info: (cfg: RoostConfig) => call<any>(cfg, "GET", "/api/roost"),
  messages: (cfg: RoostConfig, q: { limit?: number; sinceId?: number } = {}) => {
    const params = new URLSearchParams();
    if (q.limit) params.set("limit", String(q.limit));
    if (q.sinceId) params.set("since_id", String(q.sinceId));
    const qs = params.toString();
    return call<{ messages: any[] }>(cfg, "GET", `/api/messages${qs ? `?${qs}` : ""}`);
  },
  say: (cfg: RoostConfig, text: string, channel?: string) =>
    call<any>(cfg, "POST", "/api/messages", { text, ...(channel ? { channel } : {}) }),
  trigger: (cfg: RoostConfig, birdId: string, text?: string) =>
    call<{ ok: boolean }>(cfg, "POST", `/api/birds/${encodeURIComponent(birdId)}/trigger`, { text, reason: "command" }),
  pauseBird: (cfg: RoostConfig, birdId: string) =>
    call<{ ok: boolean }>(cfg, "POST", `/api/birds/${encodeURIComponent(birdId)}/pause`),
  resumeBird: (cfg: RoostConfig, birdId: string) =>
    call<{ ok: boolean }>(cfg, "POST", `/api/birds/${encodeURIComponent(birdId)}/resume`),
  pauseAll: (cfg: RoostConfig) => call<{ ok: boolean }>(cfg, "POST", "/api/pause"),
  resumeAll: (cfg: RoostConfig) => call<{ ok: boolean }>(cfg, "POST", "/api/resume"),

  // --- tasks ---
  tasks: (cfg: RoostConfig, q: { status?: string; assignee?: string; channel?: string; project?: string } = {}) => {
    const params = new URLSearchParams();
    if (q.status) params.set("status", q.status);
    if (q.assignee) params.set("assignee", q.assignee);
    if (q.channel) params.set("channel", q.channel);
    if (q.project) params.set("project", q.project);
    const qs = params.toString();
    return call<any>(cfg, "GET", `/api/tasks${qs ? `?${qs}` : ""}`);
  },
  addTask: (cfg: RoostConfig, body: { title: string; description?: string; priority?: number; assignee?: string | null; project?: string }) =>
    call<any>(cfg, "POST", "/api/tasks", body),
  updateTask: (
    cfg: RoostConfig,
    id: number,
    patch: { title?: string; description?: string; status?: string; priority?: number; assignee?: string | null },
  ) => call<any>(cfg, "PATCH", `/api/tasks/${id}`, patch),
  removeTask: (cfg: RoostConfig, id: number) => call<{ ok: boolean }>(cfg, "DELETE", `/api/tasks/${id}`),
  addTaskNote: (cfg: RoostConfig, id: number, text: string) =>
    call<any>(cfg, "POST", `/api/tasks/${id}/notes`, { text }),

  // --- shifts ---
  shiftsStatus: (cfg: RoostConfig) => call<any>(cfg, "GET", "/api/shifts"),
  nextShift: (cfg: RoostConfig) => call<any>(cfg, "POST", "/api/shifts/next"),
  openVote: (cfg: RoostConfig) => call<any>(cfg, "POST", "/api/shifts/vote/open"),
  castVote: (cfg: RoostConfig, shift?: string) =>
    call<any>(cfg, "POST", "/api/shifts/vote/cast", shift ? { shift } : {}),
  closeVote: (cfg: RoostConfig) => call<any>(cfg, "POST", "/api/shifts/vote/close"),
  setShift: (cfg: RoostConfig, shiftId: string) =>
    call<any>(cfg, "POST", `/api/shifts/${encodeURIComponent(shiftId)}`),

  // --- ssh borrowing ---
  sshStatus: (cfg: RoostConfig) => call<any>(cfg, "GET", "/api/ssh"),
  sshApprove: (cfg: RoostConfig, id: number, seconds?: number) =>
    call<any>(cfg, "POST", `/api/ssh/approve/${id}`, { seconds: seconds ?? 0 }),
  sshDeny: (cfg: RoostConfig, id: number, reason?: string) => {
    const qs = reason ? `?reason=${encodeURIComponent(reason)}` : "";
    return call<any>(cfg, "POST", `/api/ssh/deny/${id}${qs}`);
  },

  // --- blog ---
  blogStatus: (cfg: RoostConfig) => call<any>(cfg, "GET", "/api/blog"),
  blogEntries: (cfg: RoostConfig, status?: string) => {
    const qs = status ? `?status=${encodeURIComponent(status)}` : "";
    return call<any>(cfg, "GET", `/api/blog/entries${qs}`);
  },
  blogApprove: (cfg: RoostConfig, id: number, annotation?: string) =>
    call<any>(cfg, "POST", `/api/blog/approve/${id}`, annotation !== undefined ? { annotation } : {}),
  blogNote: (cfg: RoostConfig, id: number, text: string) =>
    call<any>(cfg, "POST", `/api/blog/note/${id}`, { text }),
  blogReject: (cfg: RoostConfig, id: number, reason?: string) => {
    const qs = reason ? `?reason=${encodeURIComponent(reason)}` : "";
    return call<any>(cfg, "POST", `/api/blog/reject/${id}${qs}`);
  },
  blogDraft: (cfg: RoostConfig, title: string, body: string) =>
    call<any>(cfg, "POST", "/api/blog/draft", { title, body }),

  // --- agent workspaces ---
  workspaces: (cfg: RoostConfig) => call<any>(cfg, "GET", "/api/workspaces"),
  // Add/update/remove are not exposed by the Roost HTTP API yet; the panel's workspace
  // setup assistant posts the request the API is expected to grow (POST/PUT/DELETE
  // /api/workspaces[/{id}]), so extending src/roost/api.py enables it without a plugin change.
  addWorkspace: (cfg: RoostConfig, workspace: unknown) =>
    call<any>(cfg, "POST", "/api/workspaces", workspace),
  updateWorkspace: (cfg: RoostConfig, id: string, workspace: unknown) =>
    call<any>(cfg, "PUT", `/api/workspaces/${encodeURIComponent(id)}`, workspace),
  removeWorkspace: (cfg: RoostConfig, id: string) =>
    call<any>(cfg, "DELETE", `/api/workspaces/${encodeURIComponent(id)}`),
  workspace: (cfg: RoostConfig, id: string) =>
    call<any>(cfg, "GET", `/api/workspaces/${encodeURIComponent(id)}`),

  // --- setup steward ---
  setupStatus: (cfg: RoostConfig) => call<any>(cfg, "GET", "/api/setup"),
  setupStart: (cfg: RoostConfig) => call<any>(cfg, "POST", "/api/setup/start"),
  setupSay: (cfg: RoostConfig, text: string) => call<any>(cfg, "POST", "/api/setup/say", { text }),
  setupSave: (cfg: RoostConfig) => call<any>(cfg, "POST", "/api/setup/save", {}),
  setupCancel: (cfg: RoostConfig) => call<any>(cfg, "POST", "/api/setup/cancel"),
};

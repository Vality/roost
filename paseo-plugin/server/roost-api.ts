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
};

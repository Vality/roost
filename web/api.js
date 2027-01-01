/* Roost web app API client — thin wrapper over the HTTP API.
   Auth: a password login returns a session id (X-Roost-Session); an operator key is
   sent as X-Roost-Token. Both are kept in sessionStorage and sent on every request. */
"use strict";

const RoostAPI = (() => {
  const KEY_STORE = "roost_web_token";
  const SESSION_STORE = "roost_web_session";

  function readStore(name) { try { return sessionStorage.getItem(name) || ""; } catch (e) { return ""; } }
  function writeStore(name, v) { try { v ? sessionStorage.setItem(name, v) : sessionStorage.removeItem(name); } catch (e) {} }

  let token = readStore(KEY_STORE);
  let session = readStore(SESSION_STORE);

  function headers(extra) {
    const h = Object.assign({}, extra || {});
    if (token) h["X-Roost-Token"] = token;
    if (session) h["X-Roost-Session"] = session;
    return h;
  }

  async function request(method, path, body) {
    const init = { method, headers: headers(body !== undefined ? { "Content-Type": "application/json" } : {}) };
    if (body !== undefined) init.body = JSON.stringify(body);
    const res = await fetch(path, init);
    let data = null;
    try { data = await res.json(); } catch (e) {}
    if (!res.ok) {
      const detail = data && data.error && data.error.message ? data.error.message
        : (data && data.detail ? JSON.stringify(data.detail) : res.statusText);
      const err = new Error(detail || ("HTTP " + res.status));
      err.status = res.status;
      throw err;
    }
    return data;
  }

  return {
    get token() { return token; },
    get session() { return session; },
    setToken(v) { token = v || ""; writeStore(KEY_STORE, token); },
    setSession(v) { session = v || ""; writeStore(SESSION_STORE, session); },
    clearAuth() { token = ""; session = ""; writeStore(KEY_STORE, ""); writeStore(SESSION_STORE, ""); },
    headers,

    whoami: () => request("GET", "/api/whoami"),
    login: (name, password) => request("POST", "/api/login", { name, password }),
    logout: () => request("POST", "/api/logout"),
    roost: () => request("GET", "/api/roost"),
    health: () => request("GET", "/api/health"),
    birdNotes: (birdId) => request("GET", `/api/birds/${encodeURIComponent(birdId)}/notes`),
    messages: (opts) => {
      const q = new URLSearchParams();
      if (opts && opts.limit) q.set("limit", String(opts.limit));
      if (opts && opts.sinceId) q.set("since_id", String(opts.sinceId));
      if (opts && opts.channel) q.set("channel", opts.channel);
      const s = q.toString();
      return request("GET", "/api/messages" + (s ? "?" + s : ""));
    },
    postMessage: (text, channel) => request("POST", "/api/messages", channel ? { text, channel } : { text }),
    command: (text, channel) => request("POST", "/api/command", channel ? { text, channel } : { text }),
    editMessage: (id, text) => request("PATCH", `/api/messages/${id}`, { text }),
    deleteMessage: (id, hard) => request("DELETE", `/api/messages/${id}` + (hard ? "?hard=true" : "")),
    approveMessage: (id) => request("POST", `/api/messages/${id}/approve`, {}),
    channels: () => request("GET", "/api/channels"),
    workspaces: () => request("GET", "/api/workspaces"),
    settings: () => request("GET", "/api/settings"),
    saveSettings: (prefs) => request("PUT", "/api/settings", prefs),
    trigger: (birdId) => request("POST", `/api/birds/${encodeURIComponent(birdId)}/trigger`, {}),
    pause: () => request("POST", "/api/pause", {}),
    resume: () => request("POST", "/api/resume", {}),
    workspace: (id) => request("GET", `/api/workspaces/${encodeURIComponent(id)}`),
    addWorkspace: (body) => request("POST", "/api/workspaces", body),
    updateWorkspace: (id, body) => request("PUT", `/api/workspaces/${encodeURIComponent(id)}`, body),
    deleteWorkspace: (id) => request("DELETE", `/api/workspaces/${encodeURIComponent(id)}`),
    shifts: () => request("GET", "/api/shifts"),
    nextShift: () => request("POST", "/api/shifts/next"),
    openShiftVote: () => request("POST", "/api/shifts/vote/open"),
    castShiftVote: (shift) => request("POST", "/api/shifts/vote/cast", { shift }),
    closeShiftVote: () => request("POST", "/api/shifts/vote/close"),
    setShift: (id) => request("POST", `/api/shifts/${encodeURIComponent(id)}`),
    ssh: () => request("GET", "/api/ssh"),
    sshApprove: (id, seconds) => request("POST", `/api/ssh/approve/${encodeURIComponent(id)}`, { seconds: seconds || 0 }),
    sshDeny: (id) => request("POST", `/api/ssh/deny/${encodeURIComponent(id)}`),
    blog: () => request("GET", "/api/blog"),
    blogEntries: (status) => request("GET", "/api/blog/entries" + (status ? "?status=" + encodeURIComponent(status) : "")),
    blogEntry: (id) => request("GET", `/api/blog/entries/${encodeURIComponent(id)}`),
    blogDraft: (title, body) => request("POST", "/api/blog/draft", { title, body }),
    blogApprove: (id, annotation) => request("POST", `/api/blog/approve/${encodeURIComponent(id)}`, { annotation: annotation || "" }),
    setup: () => request("GET", "/api/setup"),
    setupStart: () => request("POST", "/api/setup/start", {}),
    setupSay: (text) => request("POST", "/api/setup/say", { text }),
    setupSave: (path) => request("POST", "/api/setup/save", path ? { path } : {}),
    setupCancel: () => request("POST", "/api/setup/cancel", {}),
    projects: () => request("GET", "/api/projects"),
    tasks: (project) => request("GET", "/api/tasks" + (project ? "?project=" + encodeURIComponent(project) : "")),
    addTask: (body) => request("POST", "/api/tasks", body),
    updateTask: (id, patch) => request("PATCH", `/api/tasks/${id}`, patch),
    deleteTask: (id) => request("DELETE", `/api/tasks/${id}`),
    addTaskNote: (id, text) => request("POST", `/api/tasks/${id}/notes`, { text }),
    setMission: (text) => request("POST", "/api/mission", { text }),
    /** Open the SSE event stream; calls onEvent(ev) for each event and onError on loss. */
    stream(onEvent, onError, channel) {
      if (typeof EventSource === "undefined") return null;
      const es = new EventSource("/api/stream?session=" + encodeURIComponent(session) +
        (token ? "&token=" + encodeURIComponent(token) : "") +
        (channel ? "&channel=" + encodeURIComponent(channel) : ""));
      es.onmessage = (e) => { try { onEvent(JSON.parse(e.data)); } catch (err) {} };
      es.addEventListener("hello", () => {});
      es.onerror = () => { if (onError) onError(); };
      ["task", "project", "message", "message_edited", "message_deleted", "message_approved", "bird_state", "budget_exhausted", "event"].forEach((kind) => {
        es.addEventListener(kind, (e) => { try { onEvent(JSON.parse(e.data)); } catch (err) {} });
      });
      return es;
    },
  };
})();

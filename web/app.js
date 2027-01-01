/* Roost web app — the page logic. View switching, sign-in, room feed via SSE,
   birds roster, task board with project filter, settings. Talks to RoostAPI only. */
"use strict";

(() => {
  const $ = (sel) => document.querySelector(sel);
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

  const state = {
    view: "room",
    identity: null,
    caps: {},
    roost: null,
    lastId: 0,
    messages: [],
    projects: [],
    projectFilter: "",
    workspaces: [],
    wsEditing: null,
    tasks: [],
    workspaces: [],
    es: null,
    feedTimer: null,
    roomTimer: null,
    channel: "general",
    channels: [],
    prefs: { display_name: "", theme: "dark", channel: "general" },
  };

  // ---- view switching ----------------------------------------------------------------
  function show(view) {
    state.view = view;
    ["login", "room", "tasks", "workspaces", "shifts", "ssh", "blog", "setup", "health", "settings"].forEach((v) => {
      $("#view-" + v).hidden = v !== view;
    });
    if (view !== "login") $("#nav").hidden = false;
    document.querySelectorAll(".navbtn").forEach((b) => b.classList.toggle("active", b.dataset.view === view));
    if (view === "room") { startRoom(); } else { stopRoom(); }
    if (view === "tasks") loadTasks();
    if (view === "workspaces") loadWorkspaces();
    if (view === "shifts") loadShifts();
    if (view === "ssh") loadSsh();
    if (view === "blog") loadBlog();
    if (view === "setup") loadSetup();
    if (view === "health") loadHealth();
    if (view === "settings") loadSettings();
  }
  $("#nav").addEventListener("click", (ev) => {
    const b = ev.target.closest(".navbtn");
    if (b) show(b.dataset.view);
  });

  // ---- auth --------------------------------------------------------------------------
  function can(cap) { return Boolean(state.caps && state.caps[cap]); }

  async function refreshIdentity() {
    const me = await RoostAPI.whoami();
    state.identity = me.identity;
    state.caps = me.capabilities || {};
    const shown = state.prefs.display_name || me.identity.name;
    $("#me").textContent = me.identity.authenticated
      ? `${shown} · ${me.identity.role}` : "signed out (viewer)";
    $("#signout").hidden = !me.identity.authenticated;
    const c = state.caps;
    $("#room-controls").hidden = !(c.control);
    $("#composer").querySelector("#send").disabled = !(c.post);
    return me;
  }

  $("#loginform").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    $("#login-err").textContent = "";
    const name = $("#login-name").value.trim() || "operator";
    const pass = $("#login-pass").value;
    const key = $("#login-key").value.trim();
    if (key) RoostAPI.setToken(key);
    try {
      if (pass) {
        const out = await RoostAPI.login(name, pass);
        RoostAPI.setSession(out.session);
      }
      const me = await refreshIdentity();
      if (!me.identity.authenticated && !key && !RoostAPI.token) {
        $("#login-err").textContent = "enter a name and password, or paste the operator key";
        return;
      }
      await enterApp();
    } catch (e) {
      $("#login-err").textContent = e.message || "sign-in failed";
    }
  });

  $("#signout").addEventListener("click", async () => {
    try { await RoostAPI.logout(); } catch (e) {}
    RoostAPI.clearAuth();
    state.identity = null; state.caps = {};
    $("#nav").hidden = true;
    show("login");
    refreshIdentity().then((me) => { $("#anon-hint").hidden = me.token_required; }).catch(() => {});
  });

  async function enterApp() {
    await loadPrefs();
    await loadChannels();
    RoostDrafts.bindDraft($("#text"), RoostDrafts.draftKeys.room(state.channel));
    RoostDrafts.bindDraft($("#newtask"), RoostDrafts.draftKeys.newTaskTitle);
    RoostDrafts.bindDraft($("#setup-say"), RoostDrafts.draftKeys.setupSay);
    show("room");
    if ($("#tz-hint")) $("#tz-hint").textContent = tzHintText();
    await refreshRoost();
    await loadProjects();
    startRoom();
  }

  // ---- room: status / birds -----------------------------------------------------------
  async function refreshRoost() {
    try {
      const info = await RoostAPI.roost();
      state.roost = info;
      $("#room-mode").textContent = `${info.mode}${info.paused_all ? " · paused" : ""} · ${info.birds.length} birds`;
      $("#room-mission").textContent = info.mission || "";
      $("#birds").innerHTML = (info.birds || []).map((b) => {
        const h = b.health || {};
        const healthy = h.healthy ? "ok" : "bad";
        const st = b.state === "thinking" ? "work" : "";
        return `<div class="bird" data-bird="${esc(b.id)}">
          <div><span class="name">${esc(b.name)}</span><span class="pill">${esc(b.role)}</span><span class="pill ${healthy}">${h.healthy ? "ok" : esc(h.reason || "unwell")}</span><span class="pill ${st}">${esc(b.state)}</span>${b.paused ? '<span class="pill">paused</span>' : ""}</div>
          <div class="intent">${esc(b.intent || "…")}</div>
          <div class="meta">${esc(b.id)} · ${esc(b.model)} · turns ${b.turn_count} · score ${b.degeneracy_score}</div>
        </div>`;
      }).join("");
    } catch (e) { /* keep last known */ }
  }

  // ---- timestamps: API sends UTC ISO strings; show them in the browser's local zone ----
  // The zone abbreviation (e.g. "CET", "GMT+1") is shown in a hint next to the feed so the
  // reader knows which clock the times are on.
  const TZ_NAME = (() => {
    try { return Intl.DateTimeFormat().resolvedOptions().timeZone || ""; } catch (e) { return ""; }
  })();
  function tzAbbr(d) {
    try {
      const parts = new Intl.DateTimeFormat("en-US", { timeZoneName: "short" }).formatToParts(d || new Date());
      const p = parts.find((x) => x.type === "timeZoneName");
      return p ? p.value : "";
    } catch (e) { return ""; }
  }
  function fmtLocalTime(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    if (isNaN(d.getTime())) return String(iso).slice(11, 19);   // unparseable -> keep the old UTC HH:MM:SS
    try { return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false }); }
    catch (e) { return d.toTimeString().slice(0, 8); }
  }
  function tzHintText() {
    const ab = tzAbbr(new Date());
    return "times in " + (ab || "local time") + (TZ_NAME ? " (" + TZ_NAME + ")" : "") + " — hover a time for the full date";
  }

  // ---- room: feed ---------------------------------------------------------------------
  function linkMentions(text, known) {
    return esc(text).replace(/@([a-zA-Z0-9_-]+)/g, (all, name) =>
      known.indexOf(name.toLowerCase()) >= 0 ? `<span class="mention">@${name}</span>` : all);
  }

  function renderFeed() {
    const el = $("#feed");
    const birds = ((state.roost && state.roost.birds) || []).map((b) => b.id.toLowerCase());
    el.innerHTML = state.messages.map((m) => {
      const deleted = m.meta && m.meta.deleted;
      const edited = m.meta && m.meta.edited;
      const think = m.meta && m.meta.thinking
        ? `<span class="think-toggle" data-toggle="${m.id}">thinking</span><span class="think collapsed" data-think="${m.id}">${esc(m.meta.thinking).slice(0, 4000)}</span>` : "";
      const body = deleted ? `<em>(deleted${m.meta.deleted_by ? " by " + esc(m.meta.deleted_by) : ""})</em>`
        : linkMentions(m.text || "", birds);
      const mods = can("control") && !deleted
        ? `<span class="modbar"><button class="edit" data-id="${m.id}">edit</button><button class="approve" data-id="${m.id}">approve</button><button class="del" data-id="${m.id}">delete</button></span>` : "";
      return `<div class="msg ${esc(m.author_type)}${deleted ? " deleted" : ""}${edited ? " edited" : ""}" data-id="${m.id}"><span class="ts" title="${esc(m.ts || "")}">${esc(fmtLocalTime(m.ts))}</span><span class="who">${esc(m.author_name)}</span>${think}${body}${mods}</div>`;
    }).join("");
    el.scrollTop = el.scrollHeight;
  }

  $("#feed").addEventListener("click", async (ev) => {
    const tg = ev.target.closest(".think-toggle");
    if (tg) {
      const el = document.querySelector(`[data-think="${tg.dataset.toggle}"]`);
      if (el) el.classList.toggle("collapsed");
      return;
    }
    const b = ev.target.closest(".modbar button");
    if (!b) return;
    const id = Number(b.dataset.id);
    try {
      if (b.classList.contains("del")) { await RoostAPI.deleteMessage(id); await reloadFeed(); }
      else if (b.classList.contains("approve")) { await RoostAPI.approveMessage(id); await reloadFeed(); }
      else if (b.classList.contains("edit")) {
        const m = state.messages.find((x) => x.id === id);
        const text = window.prompt("Edit message #" + id, m ? m.text : "");
        if (text !== null && text.trim()) { await RoostAPI.editMessage(id, text.trim()); await reloadFeed(); }
      }
    } catch (e) {}
  });

  async function reloadFeed() {
    const data = await RoostAPI.messages({ limit: 80, channel: state.channel });
    state.messages = data.messages || [];
    state.lastId = state.messages.length ? state.messages[state.messages.length - 1].id : 0;
    renderFeed();
  }

  async function fetchFeed(sinceId) {
    try {
      const data = await RoostAPI.messages({ limit: 80, sinceId: sinceId || undefined, channel: state.channel });
      let added = false;
      for (const m of data.messages) {
        if (m.id && m.id <= state.lastId) continue;
        state.messages.push(m);
        if (m.id) state.lastId = m.id;
        added = true;
      }
      if (state.messages.length > 300) state.messages = state.messages.slice(-300);
      if (added) renderFeed();
    } catch (e) {}
  }

  $("#composer").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const input = $("#text");
    const text = input.value.trim();
    if (!text) return;
    RoostDrafts.clearInputDraft(input, RoostDrafts.draftKeys.room(state.channel));
    $("#composer-err").textContent = "";
    try {
      // Both endpoints return {reply}: the command ack (already posted as a system
      // message by commands.handle, so it does not belong in the red error line) or the
      // reason a plain message was refused (e.g. anonymous viewer is read-only, reply
      // starts with 🔒). Surface a refusal in the error line so a read-only click does
      // not look like a no-op.
      const out = text.startsWith("!")
        ? await RoostAPI.command(text, state.channel)
        : await RoostAPI.postMessage(text, state.channel);
      const reply = out && typeof out.reply === "string" ? out.reply.trim() : "";
      if (reply && /^🔒/.test(reply)) $("#composer-err").textContent = reply;
      await fetchFeed();
    } catch (e) { $("#composer-err").textContent = e.message || "could not post"; }
  });

  $("#pauseall").addEventListener("click", async () => { try { await RoostAPI.pause(); await refreshRoost(); } catch (e) {} });
  $("#resumeall").addEventListener("click", async () => { try { await RoostAPI.resume(); await refreshRoost(); } catch (e) {} });

  function startRoom() {
    if (state.es || state.feedTimer) return;
    fetchFeed().then(() => renderFeed());
    refreshRoost();
    state.roomTimer = setInterval(refreshRoost, 4000);
    state.es = RoostAPI.stream(() => { fetchFeed(state.lastId); refreshRoost(); }, null, state.channel);
    state.feedTimer = setInterval(() => fetchFeed(state.lastId), 5000);
  }
  function stopRoom() {
    if (state.es) { try { state.es.close(); } catch (e) {} state.es = null; }
    if (state.feedTimer) { clearInterval(state.feedTimer); state.feedTimer = null; }
    if (state.roomTimer) { clearInterval(state.roomTimer); state.roomTimer = null; }
  }

  // ---- channels + per-user settings ---------------------------------------------------
  async function loadChannels() {
    try {
      const out = await RoostAPI.channels();
      state.channels = out.channels || [];
      const sel = $("#channelsel");
      if (sel) {
        sel.innerHTML = state.channels.map((c) =>
          `<option value="${esc(c.id)}">#${esc(c.name || c.id)}</option>`).join("");
        sel.value = state.channel;
      }
      const ps = $("#pref-channel");
      if (ps) {
        ps.innerHTML = state.channels.map((c) =>
          `<option value="${esc(c.id)}">#${esc(c.name || c.id)}</option>`).join("");
        ps.value = state.prefs.channel || state.channel;
      }
    } catch (e) {}
  }

  $("#channelsel").addEventListener("change", async (ev) => {
    state.channel = ev.target.value || "general";
    RoostDrafts.bindDraft($("#text"), RoostDrafts.draftKeys.room(state.channel));
    state.lastId = 0; state.messages = [];
    if (state.es) { try { state.es.close(); } catch (e) {} state.es = null; }
    if (state.feedTimer) { clearInterval(state.feedTimer); state.feedTimer = null; }
    startRoom();
    await reloadFeed();
  });

  function applyTheme(theme) {
    document.body.classList.remove("theme-light", "theme-amber");
    if (theme === "light" || theme === "amber") document.body.classList.add("theme-" + theme);
  }

  async function loadPrefs() {
    try {
      const out = await RoostAPI.settings();
      state.prefs = Object.assign({ display_name: "", theme: "dark", channel: "general" }, out.settings || {});
    } catch (e) { /* defaults */ }
    applyTheme(state.prefs.theme);
    if (state.prefs.channel) state.channel = state.prefs.channel;
    if ($("#pref-name")) $("#pref-name").value = state.prefs.display_name || "";
    if ($("#pref-theme")) $("#pref-theme").value = state.prefs.theme || "dark";
  }

  $("#saveprefs").addEventListener("click", async () => {
    $("#prefs-err").textContent = "";
    try {
      const out = await RoostAPI.saveSettings({
        display_name: $("#pref-name").value.trim(),
        theme: $("#pref-theme").value,
        channel: $("#pref-channel").value || state.channel,
      });
      state.prefs = Object.assign(state.prefs, out.settings || {});
      applyTheme(state.prefs.theme);
      await refreshIdentity();
      if ($("#anon-hint")) $("#anon-hint").classList.add("hidden");
    } catch (e) { $("#prefs-err").textContent = e.message || "could not save"; }
  });

  // ---- tasks + projects ---------------------------------------------------------------
  const STATUS_CYCLE = { todo: "in_progress", in_progress: "done", done: "todo", blocked: "in_progress", cancelled: "in_progress" };

  async function loadProjects() {
    try {
      const out = await RoostAPI.projects();
      state.projects = out.projects || [];
      const sel = $("#projsel");
      const cur = state.projectFilter;
      sel.innerHTML = `<option value="">All projects</option>` +
        state.projects.map((p) => `<option value="${esc(p.id)}">${esc(p.name || p.id)} (${p.open || 0}/${p.tasks || 0})</option>`).join("");
      sel.value = cur;
      $("#projectlist").innerHTML = state.projects.map((p) =>
        `<div class="projectrow ${state.projectFilter === p.id ? "active" : ""}" data-project="${esc(p.id)}">
          <span>${esc(p.name || p.id)}</span><span class="count">${p.open || 0} open / ${p.tasks || 0}</span></div>`).join("");
    } catch (e) {}
  }

  function renderTasks() {
    const el = $("#tasklist");
    if (!state.tasks.length) { el.innerHTML = '<div class="muted">No tasks in this view.</div>'; return; }
    el.innerHTML = state.tasks.map((t) => {
      const notes = (t.notes || []).length;
      return `<div class="task ${esc(t.status)}">
        <div class="taskhead"><span class="taskid">#${t.id}</span><span class="tasktitle">${esc(t.title)}</span>
          <span class="st st-${esc(t.status)}">${esc(t.status)}</span>
          ${t.project && t.project !== "general" ? `<span class="projpill">${esc(t.project)}</span>` : ""}
          ${can("control") ? `<button class="sm next" data-id="${t.id}" title="cycle status">→ ${STATUS_CYCLE[t.status] || "todo"}</button>` : ""}
        </div>
        <div class="taskmeta">${t.assignee ? "@" + esc(t.assignee) + " · " : ""}p${t.priority}${notes ? " · " + notes + " notes" : ""}${t.due_at ? " · due " + esc(t.due_at.slice(0, 10)) : ""}</div>
        ${t.description ? `<div class="taskdesc">${esc(t.description)}</div>` : ""}
      </div>`;
    }).join("");
  }

  async function loadTasks() {
    try {
      const out = await RoostAPI.tasks(state.projectFilter || "");
      state.tasks = out.tasks || [];
      renderTasks();
      await loadProjects();
    } catch (e) {}
  }

  $("#projsel").addEventListener("change", (ev) => { state.projectFilter = ev.target.value; loadTasks(); });
  $("#projectlist").addEventListener("click", (ev) => {
    const row = ev.target.closest(".projectrow");
    if (!row) return;
    state.projectFilter = state.projectFilter === row.dataset.project ? "" : row.dataset.project;
    loadTasks();
  });
  $("#addtask").addEventListener("click", async () => {
    const input = $("#newtask");
    const title = input.value.trim();
    if (!title) return;
    RoostDrafts.clearInputDraft(input, RoostDrafts.draftKeys.newTaskTitle);
    const body = { title };
    if (state.projectFilter) body.project = state.projectFilter;
    try { await RoostAPI.addTask(body); await loadTasks(); } catch (e) {}
  });
  $("#newtask").addEventListener("keydown", (ev) => { if (ev.key === "Enter") { ev.preventDefault(); $("#addtask").click(); } });
  $("#tasklist").addEventListener("click", async (ev) => {
    const b = ev.target.closest("button.next");
    if (!b) return;
    const t = state.tasks.find((x) => String(x.id) === b.dataset.id);
    if (!t) return;
    try { await RoostAPI.updateTask(t.id, { status: STATUS_CYCLE[t.status] || "todo" }); await loadTasks(); } catch (e) {}
  });

  // ---- workspaces (read-only list; #174 slice 1) --------------------------------------
  function renderWorkspaces() {
    const el = $("#wslist");
    if (!state.workspaces.length) { el.innerHTML = '<div class="muted">No workspaces configured.</div>'; return; }
    el.classList.remove("muted");
    el.innerHTML = state.workspaces.map((w) => {
      const meta = [
        "root " + w.root,
        (w.tools && w.tools.length) ? "tools: " + w.tools.join(", ") : "tools: bird default",
        w.model ? "model " + w.model : "",
        w.sandbox_profile ? "sandbox " + w.sandbox_profile : "",
        (w.birds && w.birds.length) ? "birds: " + w.birds.join(", ") : "",
      ].filter(Boolean).map(esc).join(" \u00b7 ");
      const perms = Object.keys(w.permissions || {}).length
        ? `<div class="taskmeta">permissions: ${esc(JSON.stringify(w.permissions))}</div>` : "";
      return `<div class="wsrow">
        <div class="taskhead"><span class="tasktitle">${esc(w.name || w.id)}</span><span class="pill">${esc(w.id)}</span></div>
        ${w.description ? `<div class="taskdesc">${esc(w.description)}</div>` : ""}
        <div class="taskmeta">${meta}</div>
        ${perms}
        <div class="chips"><button class="ghost sm" data-ws-edit="${esc(w.id)}">Edit</button><button class="ghost sm" data-ws-del="${esc(w.id)}">Delete</button></div>
      </div>`;
    }).join("");
    el.querySelectorAll("[data-ws-edit]").forEach((b) => b.addEventListener("click", () => fillWorkspaceForm(b.getAttribute("data-ws-edit"))));
    el.querySelectorAll("[data-ws-del]").forEach((b) => b.addEventListener("click", async () => {
      $("#wserr").textContent = "";
      try { await RoostAPI.deleteWorkspace(b.getAttribute("data-ws-del")); await loadWorkspaces(); } catch (e) { $("#wserr").textContent = e.message || "could not delete workspace"; }
    }));
  }

  function fillWorkspaceForm(id) {
    const w = (state.workspaces || []).find((x) => String(x.id) === String(id));
    if (!w) return;
    $("#wsformtitle").textContent = `Edit workspace ${w.id}`;
    $("#ws-id").value = w.id || "";
    $("#ws-id").disabled = true;
    $("#ws-root").value = w.root || "";
    $("#ws-name").value = w.name || "";
    $("#ws-model").value = w.model || "";
    $("#ws-sandbox").value = w.sandbox_profile || "";
    $("#ws-desc").value = w.description || "";
    $("#ws-tools").value = (w.tools || []).join(", ");
    state.wsEditing = w.id;
  }

  function resetWorkspaceForm() {
    state.wsEditing = null;
    $("#wsformtitle").textContent = "New workspace";
    $("#ws-id").disabled = false;
    ["#ws-id", "#ws-root", "#ws-name", "#ws-model", "#ws-sandbox", "#ws-desc", "#ws-tools"].forEach((k) => { $(k).value = ""; });
    $("#wserr").textContent = "";
  }

  async function saveWorkspace() {
    const err = $("#wserr");
    err.textContent = "";
    const id = $("#ws-id").value.trim();
    const root = $("#ws-root").value.trim();
    if (!id || !root) { err.textContent = "id and root are required"; return; }
    const body = { id, root };
    if ($("#ws-name").value.trim()) body.name = $("#ws-name").value.trim();
    if ($("#ws-model").value.trim()) body.model = $("#ws-model").value.trim();
    if ($("#ws-sandbox").value.trim()) body.sandbox_profile = $("#ws-sandbox").value.trim();
    if ($("#ws-desc").value.trim()) body.description = $("#ws-desc").value.trim();
    const tools = $("#ws-tools").value.split(",").map((t) => t.trim()).filter(Boolean);
    if (tools.length) body.tools = tools;
    try {
      if (state.wsEditing) await RoostAPI.updateWorkspace(state.wsEditing, body);
      else await RoostAPI.addWorkspace(body);
      resetWorkspaceForm();
      await loadWorkspaces();
    } catch (e) { err.textContent = e.message || "could not save workspace"; }
  }
  $("#ws-save").addEventListener("click", saveWorkspace);
  $("#ws-reset").addEventListener("click", resetWorkspaceForm);

  async function loadWorkspaces() {
    $("#ws-err").textContent = "";
    try {
      const out = await RoostAPI.workspaces();
      state.workspaces = out.workspaces || [];
      renderWorkspaces();
    } catch (e) {
      state.workspaces = [];
      $("#wslist").innerHTML = "";
      $("#ws-err").textContent = e.message || "could not load workspaces";
    }
  }

  // ---- shifts -------------------------------------------------------------------------
  function renderShifts(st) {
    const el = $("#shiftlist");
    const cur = st.active || "";
    const shifts = st.shifts || [];
    const vote = st.vote || {};
    const tally = st.tally || {};
    const head = `<div class="taskmeta">${st.enabled === false ? "shifts are disabled" : "active: " + esc(cur || "(none)")} · policy ${esc(st.policy || "")}${st.queued ? " · queued " + st.queued : ""}</div>`;
    const rows = shifts.map((s) => {
      const on = s.id === cur;
      const votes = tally[s.id] ? ` <span class="chip">votes ${esc(String(tally[s.id]))}</span>` : "";
      return `<div class="task${on ? " active" : ""}">
        <div class="taskhead"><span class="taskid">${esc(s.id)}</span><span class="tasktitle">${esc(s.name || s.id)}</span>${on ? '<span class="chip">active</span>' : ""}${votes}</div>
        <div class="taskmeta">${esc((s.birds || []).map((b) => "@" + b).join(" "))} · ${esc(String(s.length_seconds || 0))}s</div>
        ${s.description ? `<div class="taskdesc">${esc(s.description)}</div>` : ""}
        <div class="chips"><button class="ghost sm" data-shift="${esc(s.id)}">Set active</button></div>
      </div>`;
    }).join("");
    const voteLine = vote && vote.open
      ? `<div class="task"><div class="taskhead"><span class="tasktitle">Vote open</span></div><div class="taskmeta">${esc(JSON.stringify(tally))}</div></div>`
      : "";
    el.innerHTML = head + voteLine + (rows || '<div class="muted">No shifts configured.</div>');
    el.querySelectorAll("[data-shift]").forEach((b) => {
      b.addEventListener("click", async () => {
        try { await RoostAPI.setShift(b.getAttribute("data-shift")); await loadShifts(); } catch (e) { el.insertAdjacentHTML("afterbegin", `<div class="err">${esc(e.message || "could not set shift")}</div>`); }
      });
    });
  }

  async function loadShifts() {
    try {
      const st = await RoostAPI.shifts();
      renderShifts(st || {});
    } catch (e) {
      $("#shiftlist").innerHTML = `<div class="err">${esc(e.message || "could not load shifts")}</div>`;
    }
  }
  $("#reloadshifts").addEventListener("click", () => { loadShifts(); });

  // ---- ssh ----------------------------------------------------------------------------
  function renderSsh(st) {
    const el = $("#sshlist");
    const hosts = st.hosts || [];
    const pending = st.pending || [];
    const windows = st.windows || {};
    const head = `<div class="taskmeta">${st.enabled === false ? "ssh borrowing is disabled" : "ssh borrowing enabled"} · ${hosts.length} host(s) · ${pending.length} pending</div>`;
    const hostRows = hosts.map((h) => {
      const win = windows[h.name] ? ` <span class="chip">window ${esc(String(windows[h.name]))}s</span>` : "";
      return `<div class="task">
        <div class="taskhead"><span class="taskid">${esc(h.name)}</span><span class="tasktitle">${esc(h.user ? h.user + "@" : "")}${esc(h.host)}${h.port && h.port !== 22 ? ":" + esc(String(h.port)) : ""}</span>${win}</div>
        <div class="taskmeta">${h.has_key ? "key on file" : "no key"}${h.description ? " · " + esc(h.description) : ""}</div>
      </div>`;
    }).join("");
    const pendRows = pending.map((r) => `<div class="task">
        <div class="taskhead"><span class="taskid">#${esc(String(r.id))}</span><span class="tasktitle">${esc(r.host)}</span><span class="chip">@${esc(r.bird_id)}</span></div>
        <div class="taskdesc"><code>${esc(r.command)}</code></div>
        <div class="taskmeta">${esc(r.created_at || "")}${r.reason ? " · " + esc(r.reason) : ""}</div>
        <div class="chips"><button class="ghost sm" data-ssh-approve="${esc(String(r.id))}">Approve</button><button class="ghost sm" data-ssh-deny="${esc(String(r.id))}">Deny</button></div>
      </div>`).join("");
    el.innerHTML = head + (hostRows || '<div class="muted">No ssh hosts configured.</div>')
      + (pendRows ? `<div class="cardtitle" style="margin-top:10px">Pending requests</div>` + pendRows : "");
    el.querySelectorAll("[data-ssh-approve]").forEach((b) => {
      b.addEventListener("click", async () => {
        try { await RoostAPI.sshApprove(b.getAttribute("data-ssh-approve"), 0); await loadSsh(); } catch (e) { el.insertAdjacentHTML("afterbegin", `<div class="err">${esc(e.message || "could not approve")}</div>`); }
      });
    });
    el.querySelectorAll("[data-ssh-deny]").forEach((b) => {
      b.addEventListener("click", async () => {
        try { await RoostAPI.sshDeny(b.getAttribute("data-ssh-deny")); await loadSsh(); } catch (e) { el.insertAdjacentHTML("afterbegin", `<div class="err">${esc(e.message || "could not deny")}</div>`); }
      });
    });
  }

  async function loadSsh() {
    try {
      const st = await RoostAPI.ssh();
      renderSsh(st || {});
    } catch (e) {
      $("#sshlist").innerHTML = `<div class="err">${esc(e.message || "could not load ssh")}</div>`;
    }
  }
  $("#reloadssh").addEventListener("click", () => { loadSsh(); });

  // ---- blog ---------------------------------------------------------------------------
  function renderBlog(st, entries) {
    const el = $("#bloglist");
    const counts = st.counts || {};
    const countLine = Object.keys(counts).map((k) => `${esc(k)}: ${esc(String(counts[k]))}`).join(" \u00b7 ") || "no entries";
    const head = `<div class="taskmeta">${st.enabled === false ? "blog is disabled" : "blog enabled"} \u00b7 ${countLine}${st.site_url ? " \u00b7 " + esc(st.site_url) : ""}</div>`;
    const rows = (entries || []).map((e) => `<div class="task">
        <div class="taskhead"><span class="taskid">#${esc(String(e.id))}</span><span class="tasktitle">${esc(e.title || "(untitled)")}</span><span class="chip">${esc(e.status)}</span></div>
        <div class="taskmeta">${esc(e.author_id || "")} \u00b7 ${esc(e.created_at || "")}${e.annotation ? " \u00b7 " + esc(e.annotation) : ""}</div>
        <div class="taskdesc">${esc((e.body || "").slice(0, 240))}${(e.body || "").length > 240 ? "\u2026" : ""}</div>
        ${e.status === "pending" ? `<div class="chips"><button class="ghost sm" data-blog-approve="${esc(String(e.id))}">Approve</button></div>` : ""}
      </div>`).join("");
    el.innerHTML = head + (rows || '<div class="muted">No blog entries yet.</div>');
    el.querySelectorAll("[data-blog-approve]").forEach((b) => {
      b.addEventListener("click", async () => {
        try { await RoostAPI.blogApprove(b.getAttribute("data-blog-approve")); await loadBlog(); } catch (e) { el.insertAdjacentHTML("afterbegin", `<div class="err">${esc(e.message || "could not approve")}</div>`); }
      });
    });
  }

  async function loadBlog() {
    try {
      const st = await RoostAPI.blog();
      const list = await RoostAPI.blogEntries();
      renderBlog(st || {}, (list && list.entries) || []);
    } catch (e) {
      $("#bloglist").innerHTML = `<div class="err">${esc(e.message || "could not load blog")}</div>`;
    }
  }
  $("#reloadblog").addEventListener("click", () => { loadBlog(); });

  // ---- setup (team-builder interview) ---------------------------------------------------
  function renderSetup(st) {
    const el = $("#setupstatus");
    const active = !!(st && st.active);
    el.textContent = `${st && st.enabled === false ? "setup is disabled" : "setup enabled"} \u00b7 ${active ? "interview active" : "no interview active"}`;
    $("#setupsummary").textContent = (st && st.summary) || "";
    $("#setup-say").disabled = !active;
    $("#setup-send").disabled = !active;
  }

  async function loadSetup() {
    try {
      const st = await RoostAPI.setup();
      renderSetup(st || {});
    } catch (e) {
      $("#setupstatus").textContent = "";
      $("#setupsummary").textContent = e.message || "could not load setup";
    }
  }

  async function setupAction(fn, label) {
    const reply = $("#setupreply");
    reply.textContent = "";
    try {
      const out = await fn();
      if (out && out.reply) reply.textContent = out.reply;
      else if (out && out.message) reply.textContent = out.message;
      await loadSetup();
    } catch (e) {
      reply.textContent = e.message || ("could not " + label);
    }
  }

  $("#reloadsetup").addEventListener("click", () => { loadSetup(); });
  $("#setup-start").addEventListener("click", () => setupAction(() => RoostAPI.setupStart(), "start setup"));
  $("#setup-save").addEventListener("click", () => setupAction(() => RoostAPI.setupSave(), "save setup"));
  $("#setup-cancel").addEventListener("click", () => setupAction(() => RoostAPI.setupCancel(), "cancel setup"));
  $("#setup-send").addEventListener("click", () => {
    const input = $("#setup-say");
    const text = input.value.trim();
    if (!text) return;
    RoostDrafts.clearInputDraft(input, RoostDrafts.draftKeys.setupSay);
    setupAction(() => RoostAPI.setupSay(text), "send answer");
  });

  // ---- health -------------------------------------------------------------------------
  function renderHealth(h) {
    const ok = h && h.ok;
    $("#healthsummary").textContent =
      `${ok ? "all healthy" : "attention needed"} \u00b7 ${h && h.running ? "scheduler running" : "scheduler stopped"} \u00b7 mode ${(h && h.mode) || "?"}${h && h.paused_all ? " \u00b7 paused" : ""}`;
    const birds = (h && h.birds) || [];
    const known = {};
    for (const kb of ((state.roost && state.roost.birds) || [])) known[kb.id] = kb;
    $("#healthlist").innerHTML = birds.map((b) => {
      const bid = b.bird_id || b.id || "";
      const kb = known[bid] || {};
      const healthy = b.healthy ? "ok" : "bad";
      return `<div class="task">
        <div class="taskhead"><span class="tasktitle">${esc(kb.name || bid)}</span><span class="pill ${healthy}">${b.healthy ? "ok" : esc(b.reason || "unwell")}</span><span class="pill">${esc(b.state || "")}</span></div>
        <div class="taskmeta">${esc(bid)}${kb.model ? " \u00b7 " + esc(kb.model) : ""}${b.cooldown_until ? " \u00b7 cooldown until " + esc(String(b.cooldown_until).slice(0, 19)) : ""}</div>
      </div>`;
    }).join("") || `<div class="muted">no birds reported</div>`;
  }

  async function loadHealth() {
    try {
      renderHealth((await RoostAPI.health()) || {});
    } catch (e) {
      $("#healthsummary").textContent = e.message || "could not load health";
      $("#healthlist").innerHTML = "";
    }
  }
  $("#reloadhealth").addEventListener("click", () => { loadHealth(); });

  // ---- bird notes ---------------------------------------------------------------------
  async function loadBirdNotes(birdId) {
    const card = $("#birdnotes-card");
    card.hidden = false;
    $("#birdnotes-title").textContent = `Notes \u00b7 ${birdId}`;
    const el = $("#birdnotes");
    el.innerHTML = `<div class="muted">loading\u2026</div>`;
    try {
      const data = await RoostAPI.birdNotes(birdId);
      const notes = (data && data.notes) || [];
      el.innerHTML = notes.map((n) => `<div class="note"><div class="taskmeta">${esc((n.ts || "").slice(0, 19))}${(n.tags || []).length ? " \u00b7 " + esc(n.tags.join(", ")) : ""}</div><div>${esc(n.text || "")}</div></div>`).join("")
        || `<div class="muted">no notes</div>`;
    } catch (e) {
      el.innerHTML = `<div class="err">${esc(e.message || "could not load notes")}</div>`;
    }
  }
  $("#birds").addEventListener("click", (ev) => {
    const row = ev.target.closest(".bird");
    if (row && row.dataset.bird) loadBirdNotes(row.dataset.bird);
  });
  $("#birdnotes-close").addEventListener("click", () => { $("#birdnotes-card").hidden = true; });

  // ---- settings -----------------------------------------------------------------------
  async function loadSettings() {
    try {
      await loadChannels();
      if ($("#pref-name")) $("#pref-name").value = state.prefs.display_name || "";
      if ($("#pref-theme")) $("#pref-theme").value = state.prefs.theme || "dark";
      await refreshRoost();
      $("#mission-text").value = (state.roost && state.roost.mission) || "";
      $("#mode-now").textContent = state.roost ? `${state.roost.mode}${state.roost.paused_all ? " · paused" : ""}` : "";
    } catch (e) {}
  }
  $("#savemission").addEventListener("click", async () => {
    $("#mission-err").textContent = "";
    try { await RoostAPI.setMission($("#mission-text").value); await refreshRoost(); } catch (e) { $("#mission-err").textContent = e.message || "failed"; }
  });

  // ---- boot ---------------------------------------------------------------------------
  (async () => {
    // the operator key may come in the URL fragment (#key=...) as on the status page
    try {
      const frag = new URLSearchParams(location.hash.slice(1));
      if (frag.get("key")) RoostAPI.setToken(frag.get("key"));
    } catch (e) {}
    await refreshIdentity().then((me) => {
      if (me.identity.authenticated || !me.token_required) return enterApp();
      show("login");
      $("#anon-hint").hidden = me.token_required;
    }).catch(() => { show("login"); });
  })();
})();

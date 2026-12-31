"""HTTP API: REST + SSE + WebSocket + a tiny status page. A thin adapter over `Roost`."""

from __future__ import annotations

import asyncio
import html as _html
import json
import logging
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException

from .core import Roost, _msg_dict
from .models import ContentBlock

log = logging.getLogger("roost.api")

#: stable machine-readable `error.code` values, one per HTTP status.
_ERROR_CODES = {
    400: "bad_request", 401: "unauthorized", 403: "forbidden", 404: "not_found",
    405: "method_not_allowed", 409: "conflict", 422: "validation_error",
    429: "rate_limited", 500: "internal_error", 503: "unavailable",
}


class _RateLimiter:
    """A tiny in-memory sliding-window rate limiter (per key, per window seconds)."""

    def __init__(self, window_seconds: float = 60.0):
        self.window = float(window_seconds)
        self._hits: dict[str, list[float]] = {}
        import threading
        self._lock = threading.Lock()

    def check(self, key: str, limit: int, *, now: float | None = None) -> tuple[bool, float]:
        """Record a hit for `key`; return (allowed, retry_after_seconds)."""
        if limit <= 0:
            return True, 0.0
        import time as _time
        now = _time.monotonic() if now is None else now
        cutoff = now - self.window
        with self._lock:
            hits = [t for t in self._hits.get(key, []) if t > cutoff]
            if len(hits) >= limit:
                retry = max(0.0, self.window - (now - hits[0]))
                self._hits[key] = hits
                return False, retry
            hits.append(now)
            self._hits[key] = hits
            # opportunistic cleanup so an unbounded key space cannot grow forever
            if len(self._hits) > 4096:
                for k in [k for k, v in self._hits.items() if not v or v[-1] <= cutoff]:
                    self._hits.pop(k, None)
            return True, 0.0

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


def _error_body(status: int, detail: Any, *, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """The uniform error envelope: `{ok: false, error: {code, message}, detail}`.

    `detail` mirrors FastAPI's default body so existing clients keep working; new
    clients should read `error.code` / `error.message`."""
    message = detail if isinstance(detail, str) else json.dumps(jsonable_encoder(detail), default=str)
    body: dict[str, Any] = {
        "ok": False,
        "error": {"code": _ERROR_CODES.get(status, "http_error"), "message": message},
        "detail": jsonable_encoder(detail),
    }
    if extra:
        body.update(extra)
    return body


class MessageIn(BaseModel):
    text: str = ""
    channel: str = "general"
    author: str | None = None
    # `author_type` was client-settable; a client could impersonate `system` and
    # skip the read-only gate. Public messages are always `human` now.
    content: list[dict[str, Any]] | None = None


class CommandIn(BaseModel):
    text: str
    channel: str = "general"
    author: str | None = None


class MessageEditIn(BaseModel):
    text: str
    author: str | None = None


class UserSettingsIn(BaseModel):
    display_name: str | None = None
    theme: str | None = None
    channel: str | None = None


class TriggerIn(BaseModel):
    text: str | None = None
    reason: str = "command"


class WorkspaceIn(BaseModel):
    """One `workspaces:` entry, as accepted by POST/PUT /api/workspaces (mirrors `roost workspace add`)."""

    id: str
    root: str
    name: str | None = None
    description: str = ""
    tools: list[str] | None = None
    permissions: dict[str, Any] = {}
    sandbox_profile: str | None = None
    env: dict[str, str] = {}
    model: str | None = None


class MissionIn(BaseModel):
    text: str


class ModeIn(BaseModel):
    mode: str


class MemoryIn(BaseModel):
    text: str
    scope: str = "group"
    importance: float | None = None


class TaskIn(BaseModel):
    title: str
    description: str = ""
    channel: str = "general"
    priority: int = 2
    assignee: str | None = None
    due_at: str | None = None
    labels: list[str] | str | None = None
    project: str | None = None
    author: str | None = None


class TaskUpdateIn(BaseModel):
    title: str | None = None
    description: str | None = None
    status: str | None = None
    priority: int | None = None
    assignee: str | None = None
    due_at: str | None = None
    labels: list[str] | str | None = None
    project: str | None = None
    author: str | None = None


class ProjectIn(BaseModel):
    id: str | None = None
    name: str = ""
    description: str = ""
    status: str = "active"
    root: str | None = None
    workspace: str | None = None
    room: str | None = None  # channel id: the project's room (#188 slice 3)
    author: str | None = None


class ProjectUpdateIn(BaseModel):
    name: str | None = None
    description: str | None = None
    status: str | None = None
    root: str | None = None
    workspace: str | None = None
    room: str | None = None
    author: str | None = None


class TaskNoteIn(BaseModel):
    text: str
    author: str | None = None


class BlogDraftIn(BaseModel):
    title: str
    body: str


class BlogApproveIn(BaseModel):
    annotation: str | None = None


class BlogNoteIn(BaseModel):
    text: str


class SetupSayIn(BaseModel):
    text: str


class SetupSaveIn(BaseModel):
    path: str | None = None


class SshApproveIn(BaseModel):
    seconds: int = 0  # 0 = one-off; >0 = host window for that many seconds


class ShiftVoteIn(BaseModel):
    shift: str | None = None


class LoginIn(BaseModel):
    name: str | None = None
    password: str


class ClassifyIn(BaseModel):
    action: str
    action_kind: str = "shell"
    context: str = ""


class ContentBlockIn(BaseModel):
    type: str = "text"
    text: str | None = None
    data: str | None = None
    mime_type: str | None = None
    url: str | None = None


STATUS_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Roost</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
:root{color-scheme:dark}
body{margin:0;font:14px/1.5 system-ui,sans-serif;background:#101418;color:#d8e0e8}
header{padding:12px 18px;border-bottom:1px solid #243040;display:flex;gap:14px;align-items:baseline;flex-wrap:wrap}
h1{margin:0;font-size:18px;letter-spacing:.4px}
.muted{color:#7e8b99;font-size:12px}
.right{margin-left:auto;display:flex;gap:8px;align-items:center;flex-wrap:wrap}
main{display:grid;grid-template-columns:280px 1fr 340px;gap:0;height:calc(100vh - 52px)}
#tasks{border-left:1px solid #243040;overflow:auto;padding:10px}
#tasks h2{font-size:13px;margin:0 0 8px;color:#9fc4ef;font-weight:600}
#tasks h2:not(:first-child){margin-top:16px}
.task{padding:6px 8px;border:1px solid #243040;border-radius:6px;margin-bottom:6px;background:#141a21}
.task .st{font-size:11px;padding:1px 6px;border-radius:999px;margin-left:6px;background:#22303f}
.st-done{color:#59c98a}.st-in_progress{color:#d7a94a}.st-blocked{color:#ef6a6a}.st-todo{color:#8fa3b8}
#birds{border-right:1px solid #243040;overflow:auto;padding:10px}
#feed{overflow:auto;padding:14px 18px}
.bird{padding:8px 10px;border:1px solid #243040;border-radius:8px;margin-bottom:8px;background:#141a21}
.bird .name{font-weight:600}
.pill{display:inline-block;padding:1px 7px;border-radius:999px;font-size:11px;background:#22303f;margin-left:6px}
.healthy{color:#59c98a}.unhealthy{color:#ef6a6a}.idle{color:#8fa3b8}
.msg{margin:6px 0;padding:6px 10px;border-radius:8px;background:#141a21;border-left:3px solid #2c3e52;white-space:pre-wrap;word-break:break-word}
.msg .who{font-weight:600;color:#9fc4ef}
.msg.human{border-left-color:#d7a94a}
.msg.system{border-left-color:#6f7d8c;opacity:.85}
.msg.bird{border-left-color:#59c98a}
.msg .ts{color:#66727f;font-size:11px;margin-left:8px}
.msg .think{color:#8fa3b8;font-size:12px;border-left:2px solid #3a4a5c;padding:2px 8px;margin:4px 0;white-space:pre-wrap}
.msg .think summary{cursor:pointer;color:#7e8b99;font-style:italic}
#form{position:fixed;bottom:0;right:0;left:281px;background:#101418;border-top:1px solid #243040;padding:8px;display:flex;gap:6px}
#text{flex:1;background:#141a21;color:#d8e0e8;border:1px solid #243040;border-radius:6px;padding:8px}
button{background:#22303f;color:#d8e0e8;border:1px solid #2c3e52;border-radius:6px;padding:8px 12px;cursor:pointer}
button.sm{padding:2px 8px;font-size:12px;margin-left:4px}
button:disabled{opacity:.45;cursor:default}
a{color:#9fc4ef}
.item{padding:5px 0;border-bottom:1px solid #1d2833}
.votebar{height:6px;background:#22303f;border-radius:3px;overflow:hidden;margin-top:2px}
.votebar>span{display:block;height:100%;background:#59c98a}
#authbox{display:flex;gap:6px;align-items:center;flex-wrap:wrap}
input.pw{background:#141a21;color:#d8e0e8;border:1px solid #243040;border-radius:6px;padding:4px 6px;width:110px}
</style></head><body>
<header><h1>Roost</h1><span id="mission" class="muted"></span><span id="mode" class="muted"></span>
<div class="right"><span id="me" class="muted">not signed in</span>
<span id="authbox"></span></div></header>
<main><section id="birds"></section><section id="feed"></section></main>
<aside id="tasks"><h2>Task board</h2><div id="projfilter"><select id="projsel" onchange="tasks()"><option value="">All projects</option></select></div><div id="tasklist"></div>
<h2>Shifts</h2><div id="shiftbox" class="muted"></div>
<h2>SSH requests</h2><div id="sshbox" class="muted"></div>
<h2>Blog</h2><div id="blogbox" class="muted"></div></aside>
<form id="form"><input id="text" autocomplete="off" placeholder="Message the room, @mention a bird, or type !help"><button>Send</button></form>
<script>
// The operator key is read from the URL fragment (#key=...), which browsers never
// send to servers and which never lands in the access log; it is kept in sessionStorage.
// A password login (session id) is kept the same way under SESSION_KEY and sent as
// X-Roost-Session on every request.
let TOKEN = "";
let SESSION = "";
try {
  const frag = new URLSearchParams(location.hash.slice(1));
  if (frag.get("key")) { TOKEN = frag.get("key"); sessionStorage.setItem("roost_key", TOKEN); }
  else { TOKEN = sessionStorage.getItem("roost_key") || ""; }
  SESSION = sessionStorage.getItem("roost_session") || "";
  if (location.hash) history.replaceState(null, "", location.pathname);
} catch (e) {}
let ME = null;
let NEEDS_TOKEN = false;
function authHeaders(extra){
  const h = Object.assign({}, extra || {});
  if (TOKEN) h["Authorization"] = "Bearer " + TOKEN;
  if (SESSION) h["X-Roost-Session"] = SESSION;
  return h;
}
function can(cap){ return !!(ME && ME.capabilities && ME.capabilities[cap]); }
async function jget(u){const r=await fetch(u,{headers:authHeaders()}); if(!r.ok) throw new Error(r.status); return r.json();}
async function jsend(method,u,body){
  const r=await fetch(u,{method,headers:authHeaders(body!==undefined?{"Content-Type":"application/json"}:{}),
    body:body!==undefined?JSON.stringify(body):undefined});
  let data=null; try{data=await r.json();}catch(e){}
  if(!r.ok){ const msg=(data&&data.error&&data.error.message)||("HTTP "+r.status); throw new Error(msg); }
  return data;
}
function esc(s){return (s||"").replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));}
function toast(msg){ const m=document.getElementById("mode"); if(m){ m.textContent=msg; setTimeout(refresh,1200);} }

// --- identity ---
async function refreshMe(){
  try{
    const d = await jget("/api/whoami");
    ME = d.identity; NEEDS_TOKEN = !!d.token_required;
    const caps = Object.keys(d.capabilities||{}).filter(k=>d.capabilities[k]);
    document.getElementById("me").textContent = ME.authenticated
      ? `${ME.name} · ${ME.role}${ME.source==="key"?" (key)":""}`
      : (NEEDS_TOKEN ? "not signed in (operator key required)" : `viewer · ${ME.name}`);
    document.getElementById("me").title = caps.length ? "can: "+caps.join(", ") : "read-only";
    renderAuth();
  }catch(e){}
}
function renderAuth(){
  const box = document.getElementById("authbox");
  if(!box) return;
  if(!ME) return;
  const parts = [];
  if(ME.authenticated){
    parts.push(`<span class="muted" title="capabilities: ${["view","post","control","approve","admin"].filter(can).join(", ")||"none"}">${esc(ME.role)}</span>`);
    if(SESSION) parts.push(`<button class="sm" onclick="logout()">Sign out</button>`);
  } else {
    parts.push(`<input id="pw" class="pw" type="password" placeholder="password" autocomplete="off">`);
    parts.push(`<input id="pw_name" class="pw" placeholder="name (optional)" autocomplete="off">`);
    parts.push(`<button class="sm" onclick="login()">Sign in</button>`);
  }
  box.innerHTML = parts.join("");
}
async function login(){
  const pw = document.getElementById("pw").value;
  if(!pw) return;
  const name = document.getElementById("pw_name").value.trim() || undefined;
  try{
    const d = await jsend("POST","/api/login",{name, password:pw});
    SESSION = d.session; try{sessionStorage.setItem("roost_session", SESSION);}catch(e){}
    document.getElementById("pw").value = "";
    await refreshMe(); refresh(); projects(); tasks(); extras();
  }catch(e){ alert("Sign in failed: "+e.message); }
}
async function logout(){
  try{ await jsend("POST","/api/logout"); }catch(e){}
  SESSION = ""; try{sessionStorage.removeItem("roost_session");}catch(e){}
  await refreshMe(); refresh(); projects(); tasks(); extras();
}
// one-time cleanup of an old key stored where it should not be
try{ if(sessionStorage.getItem("roost_key") && !TOKEN) sessionStorage.removeItem("roost_key"); }catch(e){}

async function refresh(){
  try{
    const info=await jget("/api/roost");
    document.getElementById("mission").textContent="mission: "+(info.mission||"—");
    document.getElementById("mode").textContent="mode: "+info.mode+(info.paused_all?" (paused)":"")+(info.running?"":" (stopped)");
    document.getElementById("birds").innerHTML=info.birds.map(b=>{
      const h=b.health||{}; const cls=h.healthy?"healthy":"unhealthy";
      return `<div class="bird"><div><span class="name">${esc(b.name)}</span><span class="pill">${esc(b.role)}</span>`+
        `<span class="pill ${cls}">${h.healthy?"ok":"! "+esc(h.reason||"")}</span></div>`+
        `<div class="muted">${esc(b.id)} · ${esc(b.model)} · ${esc(b.state)}${b.paused?" (paused)":""}</div>`+
        `<div>${esc(b.intent||"…")}</div>`+
        `<div class="muted">turns ${b.turn_count} · score ${b.degeneracy_score} · last ${b.last_active_at||"—"}</div></div>`;
    }).join("");
  }catch(e){}
}
let lastId=0;
async function feed(){
  try{
    const data=await jget("/api/messages?limit=60"+(lastId?"&since_id="+lastId:""));
    const el=document.getElementById("feed");
    for(const m of data.messages){
      if(m.id<=lastId) continue; lastId=m.id;
      const d=document.createElement("div"); d.className="msg "+esc(m.author_type);
      const think = (m.meta && m.meta.thinking) ? `<details class="think"><summary>thinking (${m.meta.thinking.length} chars)</summary>${esc(m.meta.thinking)}</details>` : "";
      d.innerHTML=`<span class="who">${esc(m.author_name)}</span><span class="ts">${esc((m.ts||"").slice(11,19))}</span><br>${think}${esc(m.text)}`;
      el.appendChild(d); el.scrollTop=el.scrollHeight;
    }
  }catch(e){}
}
document.getElementById("form").addEventListener("submit", async (ev)=>{
  ev.preventDefault(); const t=document.getElementById("text"); const text=t.value.trim(); if(!text) return; t.value="";
  try{
    const out = await jsend("POST","/api/messages",{text});
    if(out && out.reply) toast("roost: "+out.reply);
  }catch(e){ toast("Could not post: "+e.message); }
  setTimeout(()=>{feed();refresh();},200);
});
let projectCache=null;
async function projects(){
  try{
    const data=await jget("/api/projects");
    projectCache=data.projects||[];
    const sel=document.getElementById("projsel");
    if(!sel) return;
    const cur=sel.value;
    sel.innerHTML=`<option value="">All projects (${(projectCache.reduce((a,p)=>a+(p.tasks||0),0))})</option>`+
      projectCache.map(p=>`<option value="${esc(p.id)}">${esc(p.name||p.id)} (${p.open||0}/${p.tasks||0})</option>`).join("");
    if(cur) sel.value=cur;
  }catch(e){}
}
async function tasks(){
  try{
    const sel=document.getElementById("projsel");
    const q=(sel&&sel.value)?"?project="+encodeURIComponent(sel.value):"";
    const data=await jget("/api/tasks"+q);
    const el=document.getElementById("tasklist");
    if(!data.tasks.length){el.innerHTML='<span class="muted">(no tasks)</span>';return;}
    el.innerHTML=data.tasks.map(t=>`<div class="task"><b>#${t.id}</b> ${esc(t.title)}`+
      `<span class="st st-${esc(t.status)}">${esc(t.status)}</span>`+
      (t.project&&t.project!=="general"?`<span class="pill">${esc(t.project)}</span>`:"")+
      `\n<div class="muted">${t.assignee?"@"+esc(t.assignee)+" · ":""}p${t.priority}`+
      `${t.notes.length?" · "+t.notes.length+" notes":""}</div>`+
      (t.description?`<div class="muted">${esc(t.description.slice(0,120))}</div>`:"")+
      `</div>`).join("");
  }catch(e){}
}
function voteHtml(sh){
  const v = sh.vote || {};
  if(!v.open){
    return `<div class="item">no vote open`+(can("control")?` <button class="sm" onclick="voteOpen()">Open vote</button>`:"")+`</div>`;
  }
  const tally = sh.tally || {};
  const max = Math.max(1, ...Object.values(tally).map(Number));
  const rows = (sh.shifts||[]).map(s=>{
    const n = Number(tally[s.id]||0);
    return `<div class="item">${esc(s.name||s.id)} — ${n} vote${n===1?"":"s"}`+
      (can("post")?` <button class="sm" onclick="voteCast('${esc(s.id)}')">Vote</button>`:"")+
      `<div class="votebar"><span style="width:${Math.round(100*n/max)}%"></span></div></div>`;
  }).join("");
  return `<div class="item"><b>Vote open</b>${can("control")?` <button class="sm" onclick="voteClose()">Close vote</button>`:""}</div>`+rows;
}
function shiftAdminHtml(sh){
  if(!can("control")) return "";
  return `<div class="item">`+(sh.shifts||[]).map(s=>
    `<button class="sm" onclick="setShift('${esc(s.id)}')">Set ${esc(s.name||s.id)}</button>`).join("")+
    ` <button class="sm" onclick="nextShift()">Next shift</button></div>`;
}
async function voteOpen(){ try{ await jsend("POST","/api/shifts/vote/open"); }catch(e){ alert(e.message); } extras(); }
async function voteCast(id){ try{ await jsend("POST","/api/shifts/vote/cast",{shift:id}); }catch(e){ alert(e.message); } extras(); }
async function voteClose(){ try{ await jsend("POST","/api/shifts/vote/close"); }catch(e){ alert(e.message); } extras(); }
async function setShift(id){ try{ await jsend("POST","/api/shifts/"+encodeURIComponent(id)); }catch(e){ alert(e.message); } extras(); }
async function nextShift(){ try{ await jsend("POST","/api/shifts/next"); }catch(e){ alert(e.message); } extras(); }
async function sshApprove(id,seconds){ try{ await jsend("POST","/api/ssh/approve/"+id,{seconds:seconds||0}); toast("approved #"+id); }catch(e){ alert(e.message); } extras(); }
async function sshDeny(id){ try{ await jsend("POST","/api/ssh/deny/"+id); toast("denied #"+id); }catch(e){ alert(e.message); } extras(); }

async function extras(){
  try{
    const info=await jget("/api/roost");
    const sh=info.shifts||{};
    document.getElementById("shiftbox").innerHTML = sh.enabled
      ? `<div class="item">active: <b>${esc(sh.active||"—")}</b> · next in ${Math.round(sh.time_to_next_shift||0)}s`+(sh.queued?` · queued ${sh.queued}`:"")+`</div>`
        + shiftAdminHtml(sh) + voteHtml(sh)
      : "disabled";
    const ssh=info.ssh||{};
    const pend=(ssh.pending||[]).map(p=>`<div class="item">#${p.id} <b>${esc(p.bird_id)}</b> → ${esc(p.host)}: <code>${esc(p.command)}</code>`+
      (can("approve")?`<br><button class="sm" onclick="sshApprove(${p.id},0)">Approve once</button>`+
        `<button class="sm" onclick="sshApprove(${p.id},3600)">Approve 1h</button>`+
        `<button class="sm" onclick="sshDeny(${p.id})">Deny</button>`:"")+`</div>`);
    const wins=Object.entries(ssh.windows||{}).map(([h,s])=>`${esc(h)}: ${Math.round(s)}s`).join(" · ");
    document.getElementById("sshbox").innerHTML = !ssh.enabled ? "disabled"
      : ((pend.length?pend.join(""):'<div class="muted">no pending requests</div>')+(wins?`<div class="muted">windows: ${wins}</div>`:""));
    const bl=info.blog||{};
    const bp=(bl.pending||[]).map(e=>`<div class="item">#${e.id} <a href="/blog/preview/${e.id}" target="_blank" rel="noopener">${esc(e.title)}</a>`+
      `<div class="muted">${esc(e.author_id)} · ${esc((e.created_at||"").slice(0,16).replace("T"," "))}</div></div>`).join("");
    document.getElementById("blogbox").innerHTML = bl.enabled
      ? `<div class="item">${(bl.counts||{}).published||0} published · ${(bl.counts||{}).pending||0} pending`+(bl.due?" · due":"")+`</div>`+bp
      : "disabled";
  }catch(e){}
}
refreshMe(); refresh(); feed(); projects(); tasks(); extras();
setInterval(refresh,2000); setInterval(feed,800); setInterval(tasks,2500); setInterval(extras,4000); setInterval(refreshMe,15000);
</script></body></html>"""


def create_app(roost: Roost, manage_lifecycle: bool = True) -> FastAPI:
    """Build the FastAPI app around a Roost instance.

    With `manage_lifecycle` the app's lifespan starts the scheduler on startup and
    stops the roost on shutdown (the `roost serve` case). Tests that drive the
    roost themselves pass `manage_lifecycle=False`.
    """
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if manage_lifecycle:
            await roost.start()
        try:
            yield
        finally:
            if manage_lifecycle:
                await roost.stop()

    from . import __version__

    app = FastAPI(title="Roost", version=__version__, lifespan=lifespan)
    app.state.roost = roost
    app.add_middleware(CORSMiddleware, allow_origins=roost.cfg.server.cors_origins or ["*"],
                       allow_methods=["*"], allow_headers=["*"])

    # rate limiting for mutating requests (per caller per minute); 0 disables it
    limiter = _RateLimiter(60.0)
    app.state.rate_limiter = limiter
    app.state.login_limiter = _RateLimiter(60.0)
    mutating_methods = {"POST", "PUT", "PATCH", "DELETE"}

    @app.middleware("http")
    async def _rate_limit_middleware(request: Request, call_next):
        # logout is exempt: a rate-limited session must always be able to sign out
        if (request.method in mutating_methods and request.url.path.startswith("/api/")
                and request.url.path != "/api/logout"):
            limit = int(roost.cfg.server.rate_limit_per_minute or 0)
            if limit > 0:
                # identify the caller the same way the endpoints do, read-only
                ident = roost.identity_from_request(
                    authorization=request.headers.get("authorization"),
                    x_roost_token=request.headers.get("x-roost-token"),
                    session_key=request.headers.get("x-roost-session"))
                if ident.authenticated and ident.source == "key":
                    # an operator key is the trusted automation credential: never limited
                    pass
                else:
                    who = ident.name if ident.authenticated else (
                        request.client.host if request.client else "anonymous")
                    key = f"{request.method} {who}"
                    allowed, retry = limiter.check(key, limit)
                    if not allowed:
                        return JSONResponse(
                            status_code=429,
                            content=_error_body(429, "rate limit exceeded; slow down"),
                            headers={"Retry-After": str(max(1, int(retry) + 1))})
        return await call_next(request)

    @app.exception_handler(StarletteHTTPException)
    async def _http_exc_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        headers = getattr(exc, "headers", None)
        return JSONResponse(status_code=exc.status_code,
                            content=_error_body(exc.status_code, exc.detail),
                            headers=dict(headers) if headers else None)

    @app.exception_handler(RequestValidationError)
    async def _validation_exc_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        detail = jsonable_encoder(exc.errors())
        return JSONResponse(status_code=422, content=_error_body(422, detail))

    token = roost.cfg.server.resolved_token()
    #: when a token is configured, callers without one are rejected outright (legacy
    #: behaviour). When none is configured, anonymous callers are readers (viewer role).
    require_token = bool(token)

    def current_identity(authorization: str | None = Header(default=None),
                         x_roost_token: str | None = Header(default=None),
                         x_roost_session: str | None = Header(default=None, alias="X-Roost-Session"),
                         ) -> Any:
        """Resolve the caller's Identity: operator key (header only) -> session -> viewer.

        The operator key is NOT accepted from the query string (it would leak into
        access logs, browser history and Referer headers)."""
        ident = roost.identity_from_request(authorization=authorization, x_roost_token=x_roost_token,
                                            session_key=x_roost_session)
        if require_token and not ident.authenticated:
            raise HTTPException(status_code=401, detail="invalid or missing token")
        return ident

    def whoami_identity(authorization: str | None = Header(default=None),
                        x_roost_token: str | None = Header(default=None),
                        x_roost_session: str | None = Header(default=None, alias="X-Roost-Session"),
                        ) -> Any:
        """Like `current_identity` but never 401s: an unknown or logged-out session is
        reported as anonymous viewer so the status page can show the signed-out state."""
        return roost.identity_from_request(authorization=authorization, x_roost_token=x_roost_token,
                                           session_key=x_roost_session)

    def need(capability: str):
        """Dependency factory: require a capability (view/post/control/approve/admin)."""
        def dep(identity: Any = Depends(current_identity)) -> Any:
            if not identity.can(capability):
                from .auth import CAP_MIN_ROLE
                raise HTTPException(status_code=403,
                                    detail=f"this action needs the {CAP_MIN_ROLE.get(capability, 'admin')} "
                                           f"role; you are `{identity.name}` ({identity.role}). "
                                           "Sign in with !login or connect with a key.")
            return identity
        return dep

    def check_token(authorization: str | None = Header(default=None),
                    x_roost_token: str | None = Header(default=None),
                    x_roost_session: str | None = Header(default=None, alias="X-Roost-Session")
                    ) -> None:
        """Read access dependency: token/session required only when a token is configured."""
        if not require_token:
            return
        ident = roost.identity_from_request(authorization=authorization,
                                            x_roost_token=x_roost_token,
                                            session_key=x_roost_session)
        if not ident.authenticated:
            raise HTTPException(status_code=401, detail="invalid or missing token")

    # --- health & info ------------------------------------------------------------------

    @app.get("/api/whoami")
    async def whoami(identity: Any = Depends(whoami_identity)) -> dict[str, Any]:
        from .auth import CAP_MIN_ROLE, ROLES

        return {
            "identity": identity.to_dict(),
            "roles": list(ROLES),
            "capabilities": {cap: identity.can(cap) for cap in CAP_MIN_ROLE},
            "token_required": require_token,
            "session_active": bool(identity.authenticated and identity.source != "key"),
        }

    @app.get("/api/openapi.json")
    async def openapi_json() -> JSONResponse:
        """The OpenAPI schema, public even on a token-protected roost (no secrets in it)."""
        return JSONResponse(app.openapi())

    @app.post("/api/login")
    async def api_login(body: LoginIn,
                        authorization: str | None = Header(default=None),
                        x_roost_token: str | None = Header(default=None)) -> dict[str, Any]:
        """Verify a name+password, discard it, and return a session id + the identity.

        The password is not logged, not stored, and not echoed. When a server token is
        configured, the caller must present it (header) to log in — the endpoint is
        not an open door on a token-protected roost. Throttled: repeated failures
        lock the name out with exponential backoff (429 + Retry-After).
        """
        import secrets as _secrets
        name = body.name or "operator"
        # C1: on a token-protected roost, /api/login requires the operator key EXCEPT for an
        # existing password account (a non-empty users table is no longer "fresh": the user
        # was provisioned by an operator/admin, so they log in with name+password alone).
        # Unknown names are still refused when a key is configured (no self-enrol).
        if require_token:
            caller = roost.identity_from_request(authorization=authorization,
                                                 x_roost_token=x_roost_token)
            if not caller.authenticated:
                u = roost.auth.get_user((name or "").strip().lower()[:64])
                if u is None or not u.get("password_hash"):
                    raise HTTPException(status_code=401, detail="login requires the operator key")
        # a separate, tighter rate limit on password attempts (per name + client host)
        login_limiter = getattr(app.state, "login_limiter", None)
        if login_limiter is not None:
            limit = int(roost.cfg.server.login_rate_per_minute or 0)
            if limit > 0:
                allowed, retry = login_limiter.check(f"login {name}", limit)
                if not allowed:
                    raise HTTPException(status_code=429, detail="too many login attempts; slow down",
                                        headers={"Retry-After": str(max(1, int(retry) + 1))})
        wait = roost.auth.lockout_remaining(name)
        if wait > 0:
            raise HTTPException(status_code=429, detail="too many failed logins; try again later",
                                headers={"Retry-After": str(int(wait) + 1)})
        ident = roost.auth.login_password(name, body.password)
        if ident is None:
            roost.store.add_event("login_failed", None, user=name[:64])
            raise HTTPException(status_code=401, detail="login failed")
        sid = _secrets.token_urlsafe(24)
        roost.bind_identity(sid, ident)
        roost.store.add_event("login_ok", None, user=ident.name, role=ident.role)
        return {"ok": True, "session": sid, "identity": ident.to_dict()}

    @app.post("/api/logout")
    async def api_logout(identity: Any = Depends(current_identity),
                         x_roost_session: str | None = Header(default=None, alias="X-Roost-Session")
                         ) -> dict[str, Any]:
        from .auth import ANONYMOUS
        if x_roost_session:
            roost.unbind_identity(x_roost_session)
        return {"ok": True, "identity": ANONYMOUS.to_dict()}

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        return roost.health()

    @app.get("/api/roost", dependencies=[Depends(check_token)])
    async def roost_info() -> dict[str, Any]:
        return roost.room_info()

    def _usage_summary(since: str | None = None) -> dict[str, Any]:
        fn = getattr(roost.store, "usage_summary", None)
        if fn is not None:
            return fn(since=since)
        return {"since": since,
                "totals": {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0,
                           "cached_tokens": 0, "duration_ms": 0, "cache_hit_ratio": 0.0},
                "by_bird": {}, "by_model": {}, "by_outcome": {}}

    @app.get("/api/usage", dependencies=[Depends(check_token)])
    async def usage(since: str | None = None, recent: int = Query(default=0, le=200)) -> dict[str, Any]:
        """Token/cost accounting per bird and model (from the `usage` table)."""
        out = _usage_summary(since=since)
        if recent:
            fn = getattr(roost.store, "usage_recent", None)
            out["recent"] = fn(limit=recent) if fn is not None else []
        return out

    @app.get("/api/metrics", dependencies=[Depends(check_token)])
    async def metrics() -> dict[str, Any]:
        """Operational metrics: room health, counts, token usage, store and scheduler."""
        import time as _time

        info = roost.room_info()
        usage_out = _usage_summary()
        by_bird = {}
        for b in info.get("birds", []):
            by_bird[b["id"]] = {
                "state": b.get("state"), "paused": b.get("paused"),
                "degeneracy_score": b.get("degeneracy_score"),
                "turn_count": b.get("turn_count"), "error_count": b.get("error_count"),
                "healthy": bool((b.get("health") or {}).get("healthy", True)),
            }
        calls = usage_out["totals"]["calls"]
        total_dur = usage_out["totals"]["duration_ms"]
        counts = info.get("counts", {})
        return {
            "ok": bool(roost.health().get("ok")),
            "uptime_seconds": round(_time.monotonic() - getattr(roost, "_started_monotonic", _time.monotonic()), 1),
            "room": {"name": info.get("name"), "mode": info.get("mode"),
                     "running": info.get("running"), "paused_all": info.get("paused_all"),
                     "counts": counts},
            "scheduler": info.get("scheduler"),
            "birds": by_bird,
            "usage": usage_out,
            "avg_activation_ms": round(total_dur / calls, 1) if calls else 0.0,
            "store": {"path": str(getattr(roost.store, "path", "")),
                      "size_bytes": roost.store.size_bytes(),
                      "schema_version": (roost.store.schema_version()
                                         if hasattr(roost.store, "schema_version") else None)},
            "rate_limit": {"per_minute": int(roost.cfg.server.rate_limit_per_minute or 0)},
            "bridge": roost.bridge.status() if hasattr(roost, "bridge") else None,
            "router": (roost.router.stats_snapshot()
                       if hasattr(roost.router, "stats_snapshot") else None),
            "context_detect": getattr(roost, "_context_detect", None),
        }

    @app.get("/", response_class=HTMLResponse)
    async def index() -> HTMLResponse:
        return HTMLResponse(STATUS_PAGE, headers={"Referrer-Policy": "no-referrer"})

    # --- first-party web app (/app): static files from the repo's web/ directory ---------
    # A client of the REST/SSE API (see docs/webapp.md); the / status page remains the
    # minimal viewer. Served from disk so it can be edited without a rebuild.
    from pathlib import Path as _Path

    web_dir = _Path(__file__).resolve().parents[2] / "web"
    if web_dir.is_dir():
        @app.get("/app", include_in_schema=False)
        @app.get("/app/", include_in_schema=False)
        async def webapp_index() -> HTMLResponse:
            return HTMLResponse((web_dir / "index.html").read_text(encoding="utf-8"),
                                headers={"Referrer-Policy": "no-referrer"})

        @app.get("/app/{path:path}", include_in_schema=False)
        async def webapp_file(path: str) -> Response:
            safe = _Path(path).name  # flat asset names only (style.css, api.js, app.js)
            target = web_dir / safe
            if not safe or not target.is_file():
                raise HTTPException(404, "not found")
            ctype = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
                     ".js": "application/javascript; charset=utf-8", ".svg": "image/svg+xml",
                     ".png": "image/png", ".json": "application/json"}.get(target.suffix, "application/octet-stream")
            return Response(content=target.read_bytes(), media_type=ctype,
                            headers={"Referrer-Policy": "no-referrer"})

    # --- birds -------------------------------------------------------------------------

    @app.get("/api/birds", dependencies=[Depends(check_token)])
    async def birds() -> dict[str, Any]:
        return {"birds": roost.list_birds()}

    @app.get("/api/birds/{bird_id}", dependencies=[Depends(check_token)])
    async def bird(bird_id: str) -> dict[str, Any]:
        info = roost.bird_info(bird_id)
        if not info:
            raise HTTPException(404, "no such bird")
        return info

    @app.post("/api/birds/{bird_id}/pause", dependencies=[Depends(need("control"))])
    async def bird_pause(bird_id: str) -> dict[str, Any]:
        if not roost.pause_bird(bird_id):
            raise HTTPException(404, "no such bird")
        return {"ok": True, "bird": roost.bird_info(bird_id)}

    @app.post("/api/birds/{bird_id}/resume", dependencies=[Depends(need("control"))])
    async def bird_resume(bird_id: str) -> dict[str, Any]:
        if not roost.resume_bird(bird_id):
            raise HTTPException(404, "no such bird")
        return {"ok": True, "bird": roost.bird_info(bird_id)}

    @app.post("/api/birds/{bird_id}/trigger", dependencies=[Depends(need("control"))])
    async def bird_trigger(bird_id: str, body: TriggerIn | None = None) -> dict[str, Any]:
        if not roost.store.get_bird_row(bird_id):
            raise HTTPException(404, "no such bird")
        body = body or TriggerIn()
        roost.spawn_trigger(bird_id, reason=body.reason, trigger_text=body.text)
        return {"ok": True, "triggered": bird_id}

    @app.post("/api/pause", dependencies=[Depends(need("control"))])
    async def pause_all() -> dict[str, Any]:
        roost.pause_all()
        return {"ok": True, "paused_all": True}

    @app.post("/api/resume", dependencies=[Depends(need("control"))])
    async def resume_all() -> dict[str, Any]:
        roost.resume_all()
        return {"ok": True, "paused_all": False}

    # --- messages & feed -----------------------------------------------------------------

    @app.post("/api/messages")
    async def post_message(body: MessageIn,
                           identity: Any = Depends(current_identity),
                           x_roost_session: str | None = Header(default=None, alias="X-Roost-Session"),
                           ) -> dict[str, Any]:
        content = [ContentBlock.from_dict(c) for c in body.content] if body.content else None
        if content:
            text = body.text or " ".join(b.text or "" for b in content if b.type == "text")
        else:
            text = body.text
        out = await roost.post_message(text, author=body.author, channel=body.channel,
                                       content=content, author_type="human",
                                       identity=identity, session_key=x_roost_session)
        return out

    @app.get("/api/messages", dependencies=[Depends(check_token)])
    async def get_messages(channel: str | None = None, since: str | None = None,
                           since_id: int | None = None, limit: int = Query(default=100, le=1000)
                           ) -> dict[str, Any]:
        msgs = roost.store.list_messages(channel=channel, since_ts=since, since_id=since_id,
                                         limit=limit)
        return {"messages": [_msg_dict(m) for m in msgs]}

    @app.patch("/api/messages/{mid}", dependencies=[Depends(need("control"))])
    async def edit_message(mid: int, body: MessageEditIn,
                           identity: Any = Depends(current_identity)) -> dict[str, Any]:
        """Moderation edit of a message's text (operator+)."""
        try:
            m = await roost.edit_message(mid, body.text, editor=identity.name)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if m is None:
            raise HTTPException(404, "no such message")
        return {"ok": True, "message": _msg_dict(m)}

    @app.delete("/api/messages/{mid}", dependencies=[Depends(need("control"))])
    async def delete_message(mid: int, hard: bool = False,
                             identity: Any = Depends(current_identity)) -> dict[str, Any]:
        """Moderation delete (operator+). Soft delete by default (tombstone in meta);
        `?hard=true` removes the row."""
        m = await roost.delete_message(mid, deleter=identity.name, soft=not hard)
        if m is None:
            raise HTTPException(404, "no such message")
        return {"ok": True, "message": _msg_dict(m)}

    @app.post("/api/messages/{mid}/approve", dependencies=[Depends(need("control"))])
    async def approve_message(mid: int, identity: Any = Depends(current_identity)) -> dict[str, Any]:
        """Moderation approve (operator+): clears a pending flag and records the approver."""
        m = await roost.approve_message(mid, approver=identity.name)
        if m is None:
            raise HTTPException(404, "no such message")
        return {"ok": True, "message": _msg_dict(m)}

    @app.get("/api/settings")
    async def get_settings(identity: Any = Depends(whoami_identity)) -> dict[str, Any]:
        """Per-user settings (display name, theme, default channel). Anonymous users get
        the default prefs; authenticated users get their stored prefs."""
        return {"settings": roost.get_user_settings(identity)}

    @app.put("/api/settings", dependencies=[Depends(need("post"))])
    async def put_settings(body: UserSettingsIn,
                           identity: Any = Depends(current_identity)) -> dict[str, Any]:
        """Save the caller's own settings (any signed-in member+)."""
        try:
            prefs = roost.set_user_settings(identity, body.model_dump())
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"ok": True, "settings": prefs}

    @app.post("/api/command")
    async def command(body: CommandIn, identity: Any = Depends(current_identity),
                      x_roost_session: str | None = Header(default=None, alias="X-Roost-Session"),
                      ) -> dict[str, Any]:
        reply = await roost.commands.handle(body.text, author=identity.name,
                                            channel=body.channel, identity=identity,
                                            session_key=x_roost_session)
        return {"reply": reply, "identity": identity.to_dict()}

    # --- mission / mode / channels -------------------------------------------------------

    @app.get("/api/mission", dependencies=[Depends(check_token)])
    async def get_mission() -> dict[str, Any]:
        return {"mission": roost.cfg.mission}

    @app.post("/api/mission", dependencies=[Depends(need("control"))])
    async def set_mission(body: MissionIn) -> dict[str, Any]:
        roost.set_mission(body.text)
        return {"ok": True, "mission": roost.cfg.mission}

    @app.get("/api/mode", dependencies=[Depends(check_token)])
    async def get_mode() -> dict[str, Any]:
        return {"mode": roost.mode}

    @app.post("/api/mode", dependencies=[Depends(need("control"))])
    async def set_mode(body: ModeIn) -> dict[str, Any]:
        try:
            roost.set_mode(body.mode)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"ok": True, "mode": roost.mode}

    @app.get("/api/channels", dependencies=[Depends(check_token)])
    async def channels() -> dict[str, Any]:
        return {"channels": [{"id": c.id, "name": c.display_name(), "cwd": c.cwd,
                              "description": c.description, "workspace": c.workspace}
                             for c in roost.cfg.channels]}

    @app.get("/api/workspaces", dependencies=[Depends(check_token)])
    async def workspaces() -> dict[str, Any]:
        return {"workspaces": roost.list_workspaces()}

    @app.get("/api/workspaces/{workspace_id}", dependencies=[Depends(check_token)])
    async def workspace(workspace_id: str) -> dict[str, Any]:
        info = roost.workspace_info(workspace_id)
        if not info:
            raise HTTPException(404, f"no workspace {workspace_id!r}")
        return info

    def _workspace_entry(body: WorkspaceIn) -> dict[str, Any]:
        """The YAML form of one workspace: optional keys omitted so defaults stay visible in roost.yaml."""
        entry: dict[str, Any] = {"id": body.id, "root": body.root}
        if body.name:
            entry["name"] = body.name
        if body.description:
            entry["description"] = body.description
        if body.tools is not None:
            entry["tools"] = list(body.tools)
        if body.permissions:
            entry["permissions"] = dict(body.permissions)
        if body.sandbox_profile:
            entry["sandbox_profile"] = body.sandbox_profile
        if body.env:
            entry["env"] = dict(body.env)
        if body.model:
            entry["model"] = body.model
        return entry

    def _write_workspaces(mutate: Any) -> dict[str, Any]:
        """Edit the `workspaces:` list in roost.yaml, validate before writing, apply live.

        `mutate(entries)` returns the new list (or raises HTTPException). The file is backed
        up by save_config_dict; the in-memory config gets the same validated entries so the
        change applies without a restart.
        """
        import yaml

        from .config import config_from_dict
        from .setup import save_config_dict

        cfg_path = Path(getattr(roost.setup, "config_path", "roost.yaml") or "roost.yaml").expanduser()
        if not cfg_path.exists():
            raise HTTPException(409, f"config file not found: {cfg_path}")
        try:
            data = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
        except Exception as exc:
            raise HTTPException(500, f"cannot read {cfg_path}: {exc}") from exc
        entries = mutate(list(data.get("workspaces") or []))
        if entries is None:
            return {"ok": True, "workspaces": roost.list_workspaces()}
        data["workspaces"] = entries
        try:
            new_cfg = config_from_dict(data, base_dir=cfg_path.parent)
        except Exception as exc:
            raise HTTPException(422, f"invalid workspace config: {exc}") from exc
        save_config_dict(data, cfg_path)
        roost.cfg.workspaces = new_cfg.workspaces
        return {"ok": True, "workspaces": roost.list_workspaces()}

    @app.post("/api/workspaces", dependencies=[Depends(need("control"))])
    async def add_workspace(body: WorkspaceIn) -> dict[str, Any]:
        entry = _workspace_entry(body)

        def _add(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
            if any(str(w.get("id")) == body.id for w in entries):
                raise HTTPException(409, f"workspace {body.id!r} already exists")
            return entries + [entry]

        return _write_workspaces(_add)

    @app.put("/api/workspaces/{workspace_id}", dependencies=[Depends(need("control"))])
    async def update_workspace(workspace_id: str, body: WorkspaceIn) -> dict[str, Any]:
        entry = _workspace_entry(WorkspaceIn(**{**body.model_dump(), "id": workspace_id}))

        def _replace(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
            for i, w in enumerate(entries):
                if str(w.get("id")) == workspace_id:
                    entries[i] = entry
                    return entries
            raise HTTPException(404, f"no workspace {workspace_id!r}")

        return _write_workspaces(_replace)

    @app.delete("/api/workspaces/{workspace_id}", dependencies=[Depends(need("control"))])
    async def remove_workspace(workspace_id: str) -> dict[str, Any]:
        def _drop(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
            kept = [w for w in entries if str(w.get("id")) != workspace_id]
            if len(kept) == len(entries):
                raise HTTPException(404, f"no workspace {workspace_id!r}")
            return kept

        return _write_workspaces(_drop)

    # --- summaries ---------------------------------------------------------------------

    @app.get("/api/summaries", dependencies=[Depends(check_token)])
    async def summaries(bucket: str | None = None, channel: str | None = None,
                        limit: int = 20) -> dict[str, Any]:
        rows = roost.store.list_summaries(bucket=bucket, channel=channel, limit=limit)
        return {"summaries": [s.__dict__ for s in rows]}

    @app.post("/api/summaries/rebuild", dependencies=[Depends(need("control"))])
    async def rebuild_summaries() -> dict[str, Any]:
        out = await roost.rebuild_summaries()
        return {"ok": True, "count": len(out)}

    # --- memory / notes ------------------------------------------------------------------

    @app.post("/api/memory", dependencies=[Depends(need("post"))])
    async def add_memory(body: MemoryIn) -> dict[str, Any]:
        m = roost.add_memory(body.text, scope=body.scope, importance=body.importance)
        return {"ok": True, "id": m.id}

    @app.get("/api/memory/search", dependencies=[Depends(check_token)])
    async def search_memory(q: str, scope: str | None = None, limit: int = 8) -> dict[str, Any]:
        hits = roost.recall(q, scope=scope, limit=limit)
        return {"hits": [{"id": m.id, "text": m.text, "score": round(s, 3), "scope": m.scope}
                         for m, s in hits]}

    @app.get("/api/birds/{bird_id}/notes", dependencies=[Depends(check_token)])
    async def bird_notes(bird_id: str) -> dict[str, Any]:
        notes = roost.store.list_notes(bird_id)
        return {"notes": [{"id": n.id, "ts": n.ts, "text": n.text, "tags": n.tags} for n in notes]}

    # --- projects -----------------------------------------------------------------------

    @app.get("/api/projects", dependencies=[Depends(check_token)])
    async def list_projects() -> dict[str, Any]:
        return {"projects": roost.list_projects()}

    @app.post("/api/projects", dependencies=[Depends(need("control"))])
    async def add_project(body: ProjectIn) -> dict[str, Any]:
        pid = body.id or body.name
        if not pid or not str(pid).strip():
            raise HTTPException(400, "project id or name is required")
        try:
            proj = await roost.add_project(pid, name=body.name, description=body.description,
                                           status=body.status, root=body.root,
                                           workspace=body.workspace, room=body.room,
                                           author_id=body.author or "operator")
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"ok": True, "project": roost.project_info(proj.id)}

    @app.get("/api/projects/{project_id}", dependencies=[Depends(check_token)])
    async def get_project(project_id: str) -> dict[str, Any]:
        info = roost.project_info(project_id)
        if info is None:
            raise HTTPException(404, "no such project")
        return {"project": info}

    @app.patch("/api/projects/{project_id}", dependencies=[Depends(need("control"))])
    async def update_project(project_id: str, body: ProjectUpdateIn) -> dict[str, Any]:
        fields = {k: v for k, v in body.model_dump().items() if k != "author" and v is not None}
        try:
            proj = await roost.update_project(project_id, author_id=body.author or "operator", **fields)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if proj is None:
            raise HTTPException(404, "no such project")
        return {"ok": True, "project": roost.project_info(proj.id)}

    @app.delete("/api/projects/{project_id}", dependencies=[Depends(need("control"))])
    async def delete_project_endpoint(project_id: str, author: str | None = None) -> dict[str, Any]:
        if project_id == "general":
            raise HTTPException(400, "the default project cannot be deleted")
        ok = await roost.delete_project(project_id, author_id=author or "operator")
        if not ok:
            raise HTTPException(404, "no such project")
        return {"ok": True}

    # --- task board ---------------------------------------------------------------------

    @app.get("/api/tasks", dependencies=[Depends(check_token)])
    async def list_tasks(status: str | None = None, channel: str | None = None,
                         assignee: str | None = None, label: str | None = None,
                         project: str | None = None) -> dict[str, Any]:
        tasks = roost.list_tasks(status=status, channel=channel, assignee=assignee, label=label,
                                 project=project)
        return {"tasks": [roost._task_dict(x) for x in tasks]}

    @app.post("/api/tasks", dependencies=[Depends(need("post"))])
    async def add_task(body: TaskIn) -> dict[str, Any]:
        if not body.title.strip():
            raise HTTPException(400, "task title is required")
        try:
            task = await roost.add_task(body.title, description=body.description, channel=body.channel,
                                        priority=body.priority, assignee=body.assignee,
                                        author_id=body.author or "operator",
                                        due_at=body.due_at, labels=body.labels, project=body.project)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"ok": True, "task": roost._task_dict(task)}

    @app.get("/api/tasks/{task_id}", dependencies=[Depends(check_token)])
    async def get_task(task_id: int) -> dict[str, Any]:
        t = roost.task(task_id)
        if t is None:
            raise HTTPException(404, "no such task")
        return {"task": t}

    @app.post("/api/tasks/{task_id}", dependencies=[Depends(need("control"))])
    @app.patch("/api/tasks/{task_id}", dependencies=[Depends(need("control"))])
    async def update_task(task_id: int, body: TaskUpdateIn) -> dict[str, Any]:
        fields = {k: v for k, v in body.model_dump().items()
                  if k != "author" and v is not None}
        if body.due_at == "":
            fields["due_at"] = None  # explicit clear
        try:
            t = await roost.update_task(task_id, author_id=body.author or "operator", **fields)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if t is None:
            raise HTTPException(404, "no such task")
        return {"ok": True, "task": roost._task_dict(t)}

    @app.delete("/api/tasks/{task_id}", dependencies=[Depends(need("control"))])
    async def delete_task(task_id: int, author: str | None = None) -> dict[str, Any]:
        ok = await roost.delete_task(task_id, author_id=author or "operator")
        if not ok:
            raise HTTPException(404, "no such task")
        return {"ok": True}

    @app.post("/api/tasks/{task_id}/notes", dependencies=[Depends(need("post"))])
    async def add_task_note(task_id: int, body: TaskNoteIn) -> dict[str, Any]:
        note = await roost.add_task_note(task_id, body.text, author_id=body.author or "operator")
        if note is None:
            raise HTTPException(404, "no such task (or empty note)")
        return {"ok": True, "note": note}

    # --- classifier debug -----------------------------------------------------------------

    @app.post("/api/classify", dependencies=[Depends(need("control"))])
    async def classify(body: ClassifyIn) -> dict[str, Any]:
        v = await roost.classifier.classify(body.action, body.action_kind, body.context)
        return {"allowed": v.allowed, "verdict": v.verdict, "reason": v.reason, "model": v.model}

    # --- shifts ---------------------------------------------------------------------------

    @app.get("/api/shifts", dependencies=[Depends(check_token)])
    async def get_shifts() -> dict[str, Any]:
        return roost.shifts.status()

    @app.post("/api/shifts/next", dependencies=[Depends(need("control"))])
    async def next_shift() -> dict[str, Any]:
        new = await roost.scheduler.change_shift(None)
        return {"ok": True, "active": new, **roost.shifts.status()}

    @app.post("/api/shifts/vote/open", dependencies=[Depends(need("control"))])
    async def open_vote() -> dict[str, Any]:
        if not roost.shifts.enabled:
            raise HTTPException(400, "shifts are not enabled")
        vs = roost.shifts.start_vote("command")
        return {"ok": True, "vote": vs.to_dict()}

    @app.post("/api/shifts/vote/cast")
    async def cast_vote(body: ShiftVoteIn, identity: Any = Depends(need("post"))) -> dict[str, Any]:
        res = roost.shifts.cast_vote(identity.name, body.shift)
        if not res.get("ok"):
            raise HTTPException(400, res.get("error", "vote failed"))
        if res.get("closed"):
            await roost.scheduler.deliver_shift_queue()
        return res

    @app.post("/api/shifts/vote/close", dependencies=[Depends(need("control"))])
    async def close_vote() -> dict[str, Any]:
        winner = roost.shifts.close_vote()
        if winner:
            await roost.scheduler.deliver_shift_queue()
        return {"ok": True, "winner": winner, **roost.shifts.status()}

    @app.post("/api/shifts/election", dependencies=[Depends(need("control"))])
    async def run_election() -> dict[str, Any]:
        return await roost.run_election()

    @app.post("/api/shifts/{shift_id}", dependencies=[Depends(need("control"))])
    async def set_shift(shift_id: str) -> dict[str, Any]:
        try:
            new = await roost.scheduler.change_shift(shift_id)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"ok": True, "active": new, **roost.shifts.status()}

    # --- ssh borrowing --------------------------------------------------------------------

    @app.get("/api/ssh", dependencies=[Depends(check_token)])
    async def ssh_status() -> dict[str, Any]:
        return roost.ssh.status()

    @app.post("/api/ssh/approve/{request_id}", dependencies=[Depends(need("approve"))])
    async def ssh_approve(request_id: int, body: SshApproveIn | None = None,
                          identity: Any = Depends(need("approve"))) -> dict[str, Any]:
        # an omitted or 0 `seconds` stays one-off (fail-safe): a window needs a duration
        seconds = (body.seconds if body else 0) or 0
        req = roost.ssh.approve(request_id, by=identity.name, seconds=seconds)
        if req is None:
            raise HTTPException(404, "no pending request with that id")
        # if approved with a window, run the requested command now (async)
        if seconds > 0:
            res = await roost.ssh.run(req.host, req.command, bird_id=req.bird_id)
            await roost.post_system_message(
                f"SSH request #{req.id} approved by {identity.name} for {seconds}s; running: "
                f"`{req.command[:160]}` on {req.host}.", channel="general")
            return {"ok": True, "request": req.__dict__, "task_id": res["task_id"]}
        # one-off: run exactly this command once
        res = await roost.ssh.run(req.host, req.command, bird_id=req.bird_id)
        await roost.post_system_message(
            f"SSH request #{req.id} approved one-off by {identity.name}; running: "
            f"`{req.command[:160]}` on {req.host}.", channel="general")
        return {"ok": True, "request": req.__dict__, "task_id": res["task_id"]}

    @app.post("/api/ssh/deny/{request_id}", dependencies=[Depends(need("approve"))])
    async def ssh_deny(request_id: int, reason: str | None = None,
                       identity: Any = Depends(need("approve"))) -> dict[str, Any]:
        req = roost.ssh.deny(request_id, by=identity.name, reason=reason or "")
        if req is None:
            raise HTTPException(404, "no pending request with that id")
        return {"ok": True, "request": req.__dict__}

    # --- setup (team builder) -------------------------------------------------------------

    @app.get("/api/setup", dependencies=[Depends(need("control"))])
    async def setup_status() -> dict[str, Any]:
        active = roost.setup.active()
        return {"enabled": bool(roost.cfg.setup.enabled), "active": active,
                "summary": roost.setup.show() if active else "No setup interview is active."}

    @app.post("/api/setup/start", dependencies=[Depends(need("control"))])
    async def setup_start(identity: Any = Depends(need("control"))) -> dict[str, Any]:
        reply = await roost.commands.cmd_setup("", identity=identity)
        return {"ok": True, "reply": reply}

    @app.post("/api/setup/say", dependencies=[Depends(need("control"))])
    async def setup_say(body: SetupSayIn, identity: Any = Depends(need("control"))) -> dict[str, Any]:
        reply = await roost.commands.cmd_setup(body.text, identity=identity)
        return {"ok": True, "reply": reply}

    @app.post("/api/setup/save", dependencies=[Depends(need("control"))])
    async def setup_save(body: SetupSaveIn | None = None,
                         identity: Any = Depends(need("control"))) -> dict[str, Any]:
        # H3: a caller-supplied path is only honoured for admin; an operator writes
        # to the configured setup output/config path.
        requested = body.path if body else None
        if requested and not identity.can("admin"):
            raise HTTPException(403, "only an admin may choose where the setup config is saved")
        ok, msg = roost.setup.save(requested)
        return {"ok": ok, "message": msg}

    @app.post("/api/setup/cancel", dependencies=[Depends(need("control"))])
    async def setup_cancel(identity: Any = Depends(need("control"))) -> dict[str, Any]:
        roost.setup.cancel()
        return {"ok": True}

    # --- blog ----------------------------------------------------------------------------

    @app.get("/api/blog", dependencies=[Depends(check_token)])
    async def blog_status() -> dict[str, Any]:
        return roost.blog.status()

    @app.get("/api/blog/entries", dependencies=[Depends(check_token)])
    async def blog_entries(status: str | None = None) -> dict[str, Any]:
        return {"entries": [e.to_dict() for e in roost.blog.list(status)]}

    @app.get("/api/blog/entries/{entry_id}", dependencies=[Depends(check_token)])
    async def blog_entry(entry_id: int) -> dict[str, Any]:
        e = roost.blog.get(entry_id)
        if e is None:
            raise HTTPException(404, "no such blog entry")
        return {"entry": e.to_dict()}

    @app.post("/api/blog/draft", dependencies=[Depends(need("post"))])
    async def blog_draft(body: BlogDraftIn, identity: Any = Depends(need("post"))) -> dict[str, Any]:
        try:
            e = roost.blog.create_draft(identity.name, body.title, body.body)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"ok": True, "entry": e.to_dict()}

    @app.post("/api/blog/approve/{entry_id}", dependencies=[Depends(need("approve"))])
    async def blog_approve(entry_id: int, body: BlogApproveIn | None = None,
                           identity: Any = Depends(need("approve"))) -> dict[str, Any]:
        note = body.annotation if body else None
        ok, msg = await roost.blog.approve(entry_id, by=identity.name, annotation=note)
        if not ok and roost.blog.get(entry_id) is None:
            raise HTTPException(404, msg)
        return {"ok": ok, "message": msg, "entry": roost.blog.get(entry_id).to_dict()
                if roost.blog.get(entry_id) else None}

    @app.post("/api/blog/note/{entry_id}", dependencies=[Depends(need("approve"))])
    async def blog_note(entry_id: int, body: BlogNoteIn, identity: Any = Depends(need("approve"))
                        ) -> dict[str, Any]:
        e = roost.blog.annotate(entry_id, body.text, by=identity.name)
        if e is None:
            raise HTTPException(404, "no editable entry with that id")
        return {"ok": True, "entry": e.to_dict()}

    @app.post("/api/blog/reject/{entry_id}", dependencies=[Depends(need("approve"))])
    async def blog_reject(entry_id: int, reason: str | None = None,
                          identity: Any = Depends(need("approve"))) -> dict[str, Any]:
        e = roost.blog.reject(entry_id, by=identity.name, reason=reason or "")
        if e is None:
            raise HTTPException(404, "no pending entry with that id")
        return {"ok": True, "entry": e.to_dict()}

    @app.get("/blog/preview/{entry_id}", response_class=HTMLResponse, dependencies=[Depends(check_token)])
    async def blog_preview(entry_id: int) -> HTMLResponse:
        """A read-only HTML preview of one blog entry (pending or published), for review."""
        e = roost.blog.get(entry_id)
        if e is None:
            raise HTTPException(404, "no such blog entry")
        blocks: list[str] = []
        for para in (e.body or "").strip().split("\n\n"):
            if para.strip():
                blocks.append("<p>" + _html.escape(para.strip()).replace("\n", "<br>") + "</p>")
        note = (f'<p class="note"><b>Editor\'s note:</b> {_html.escape(e.annotation)}</p>'
                if (e.annotation or "").strip() else "")
        page = f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><title>{_html.escape(e.title)}</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>body{{margin:0;background:#101418;color:#d8e0e8;font:15px/1.6 system-ui,sans-serif}}
main{{max-width:720px;margin:0 auto;padding:28px 20px}}h1{{font-size:24px;line-height:1.25}}
.meta{{color:#7e8b99;font-size:12px;margin-bottom:20px}}.note{{border-left:3px solid #d7a94a;padding:6px 12px;background:#141a21}}
.badge{{display:inline-block;padding:1px 8px;border-radius:999px;background:#22303f;font-size:11px;margin-left:8px}}
a{{color:#9fc4ef}}</style></head><body><main>
<h1>{_html.escape(e.title)}<span class="badge">{_html.escape(e.status)}</span></h1>
<div class="meta">{_html.escape(e.author_id)} · {_html.escape(e.created_at or "")} · <code>{_html.escape(e.slug)}</code></div>
{note}{"".join(blocks)}<p><a href="/">← back to the room</a></p></main></body></html>"""
        return HTMLResponse(page, headers={"Referrer-Policy": "no-referrer",
                                           "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'"})

    # --- streaming -----------------------------------------------------------------------

    @app.get("/api/stream", dependencies=[Depends(check_token)])
    async def stream(request: Request,
                     identity: Any = Depends(current_identity)) -> StreamingResponse:
        queue: asyncio.Queue = asyncio.Queue(maxsize=500)

        def cb(ev: dict[str, Any]):
            try:
                queue.put_nowait(ev)
            except asyncio.QueueFull:
                pass

        roost.subscribe(cb)

        async def gen():
            try:
                yield "event: hello\ndata: {\"ok\": true}\n\n"
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        ev = await asyncio.wait_for(queue.get(), timeout=15.0)
                        yield f"event: {ev.get('kind', 'event')}\ndata: {json.dumps(ev, default=str)}\n\n"
                    except TimeoutError:
                        yield ": keepalive\n\n"
            finally:
                roost.unsubscribe(cb)

        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket) -> None:
        # identity: a session id via ?session= (a session is unguessable and revocable),
        # or an operator key sent as the first `{"type":"auth","key":...}` message
        # (headers are not settable from a browser WebSocket, and ?token= leaks into
        # logs). Otherwise viewer. The session key is random, never id(ws).
        sess_q = ws.query_params.get("session")
        ident = roost.identity_from_request(session_key=sess_q)
        conn_key = sess_q or roost.new_session_key()
        await ws.accept()
        if require_token and not ident.authenticated:
            # headers are not settable from a browser WebSocket and ?token= leaks into
            # logs, so the key arrives as the connection's first message
            try:
                first = await asyncio.wait_for(ws.receive_json(), timeout=10.0)
            except Exception:
                await ws.close(code=4401)
                return
            if isinstance(first, dict) and first.get("type") == "auth" and first.get("key"):
                by_key = roost.auth.check_key(str(first["key"]))
                if by_key is None:
                    await ws.close(code=4401)
                    return
                ident = by_key
            else:
                await ws.close(code=4401)
                return
        roost.bind_identity(conn_key, ident)
        queue: asyncio.Queue = asyncio.Queue(maxsize=500)

        def cb(ev: dict[str, Any]):
            try:
                queue.put_nowait(ev)
            except asyncio.QueueFull:
                pass

        roost.subscribe(cb)

        async def sender():
            try:
                while True:
                    ev = await queue.get()
                    await ws.send_json(ev)
            except Exception:
                pass

        send_task = asyncio.create_task(sender())
        try:
            while True:
                data = await ws.receive_json()
                if isinstance(data, dict) and data.get("type") == "message":
                    cur = roost.identity_for(conn_key)
                    out = await roost.post_message(str(data.get("text", "")),
                                                   author=data.get("author"),
                                                   channel=data.get("channel", "general"),
                                                   identity=cur, session_key=conn_key)
                    await ws.send_json({"kind": "ack", **out})
        except WebSocketDisconnect:
            pass
        except Exception as exc:
            log.debug("ws error: %s", exc)
        finally:
            roost.unsubscribe(cb)
            send_task.cancel()
            if not sess_q:
                roost.unbind_identity(conn_key)

    return app

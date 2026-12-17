"""HTTP API: REST + SSE + WebSocket + a tiny status page. A thin adapter over `Roost`."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel

from .core import Roost, _msg_dict
from .models import ContentBlock

log = logging.getLogger("roost.api")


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


class TriggerIn(BaseModel):
    text: str | None = None
    reason: str = "command"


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
    author: str | None = None


class TaskUpdateIn(BaseModel):
    title: str | None = None
    description: str | None = None
    status: str | None = None
    priority: int | None = None
    assignee: str | None = None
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
    seconds: int = 0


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
main{display:grid;grid-template-columns:280px 1fr 320px;gap:0;height:calc(100vh - 52px)}
#tasks{border-left:1px solid #243040;overflow:auto;padding:10px}
#tasks h2{font-size:13px;margin:0 0 8px;color:#9fc4ef;font-weight:600}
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
#form{position:fixed;bottom:0;right:0;left:281px;background:#101418;border-top:1px solid #243040;padding:8px;display:flex;gap:6px}
#text{flex:1;background:#141a21;color:#d8e0e8;border:1px solid #243040;border-radius:6px;padding:8px}
button{background:#22303f;color:#d8e0e8;border:1px solid #2c3e52;border-radius:6px;padding:8px 12px;cursor:pointer}
</style></head><body>
<header><h1>Roost</h1><span id="mission" class="muted"></span><span id="mode" class="muted"></span></header>
<main><section id="birds"></section><section id="feed"></section></main>
<aside id="tasks"><h2>Task board</h2><div id="tasklist"></div>
<h2 style="margin-top:16px">Shifts</h2><div id="shiftbox" class="muted"></div>
<h2 style="margin-top:16px">SSH requests</h2><div id="sshbox" class="muted"></div>
<h2 style="margin-top:16px">Blog</h2><div id="blogbox" class="muted"></div></aside>
<form id="form"><input id="text" autocomplete="off" placeholder="Message the room, @mention a bird, or type !help"><button>Send</button></form>
<script>
// The operator key is read from the URL fragment (#key=...), which browsers never
// send to servers and which never lands in the access log; it is kept in sessionStorage.
let TOKEN = "";
try {
  const frag = new URLSearchParams(location.hash.slice(1));
  if (frag.get("key")) { TOKEN = frag.get("key"); sessionStorage.setItem("roost_key", TOKEN); }
  else { TOKEN = sessionStorage.getItem("roost_key") || ""; }
  if (location.hash) history.replaceState(null, "", location.pathname);
} catch (e) {}
const H = TOKEN ? {Authorization: "Bearer " + TOKEN} : {};
async function jget(u){const r=await fetch(u,{headers:H}); if(!r.ok) throw new Error(r.status); return r.json();}
function esc(s){return (s||"").replace(/[&<>]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;"}[c]));}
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
      d.innerHTML=`<span class="who">${esc(m.author_name)}</span><span class="ts">${esc((m.ts||"").slice(11,19))}</span><br>${esc(m.text)}`;
      el.appendChild(d); el.scrollTop=el.scrollHeight;
    }
  }catch(e){}
}
document.getElementById("form").addEventListener("submit", async (ev)=>{
  ev.preventDefault(); const t=document.getElementById("text"); const text=t.value.trim(); if(!text) return; t.value="";
  await fetch("/api/messages",{method:"POST",headers:{...H,"Content-Type":"application/json"},body:JSON.stringify({text})});
  setTimeout(()=>{feed();refresh();},200);
});
async function tasks(){
  try{
    const data=await jget("/api/tasks");
    const el=document.getElementById("tasklist");
    if(!data.tasks.length){el.innerHTML='<span class="muted">(no tasks)</span>';return;}
    el.innerHTML=data.tasks.map(t=>`<div class="task"><b>#${t.id}</b> ${esc(t.title)}`+
      `<span class="st st-${esc(t.status)}">${esc(t.status)}</span>`+
      `\n<div class="muted">${t.assignee?"@"+esc(t.assignee)+" · ":""}p${t.priority}`+
      `${t.notes.length?" · "+t.notes.length+" notes":""}</div>`+
      (t.description?`<div class="muted">${esc(t.description.slice(0,120))}</div>`:"")+
      `</div>`).join("");
  }catch(e){}
}
async function extras(){
  try{
    const info=await jget("/api/roost");
    const sh=info.shifts||{};
    document.getElementById("shiftbox").textContent = sh.enabled
      ? `active: ${sh.active||"—"} · next in ${Math.round(sh.time_to_next_shift||0)}s` + (sh.queued?` · queued ${sh.queued}`:"")
      : "disabled";
    const ssh=info.ssh||{};
    document.getElementById("sshbox").textContent = !ssh.enabled ? "disabled"
      : ((ssh.pending||[]).length ? ssh.pending.map(p=>`#${p.id} ${p.bird_id} -> ${p.host}: ${p.command}`).join(" · ")
         : "no pending requests");
    const bl=info.blog||{};
    document.getElementById("blogbox").textContent = bl.enabled
      ? `${(bl.counts||{}).published||0} published · ${(bl.counts||{}).pending||0} pending` + (bl.due?" · due":"")
      : "disabled";
  }catch(e){}
}
refresh(); feed(); tasks(); extras(); setInterval(refresh,2000); setInterval(feed,800); setInterval(tasks,2500); setInterval(extras,4000);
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

    app = FastAPI(title="Roost", version="0.1.0", lifespan=lifespan)
    app.state.roost = roost
    app.add_middleware(CORSMiddleware, allow_origins=roost.cfg.server.cors_origins or ["*"],
                       allow_methods=["*"], allow_headers=["*"])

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
    async def whoami(identity: Any = Depends(current_identity)) -> dict[str, Any]:
        return {"identity": identity.to_dict()}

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
        # C1: on a token-protected roost, /api/login requires the operator key
        if require_token:
            caller = roost.identity_from_request(authorization=authorization,
                                                 x_roost_token=x_roost_token)
            if not caller.authenticated:
                raise HTTPException(status_code=401, detail="login requires the operator key")
        name = body.name or "operator"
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

    @app.get("/", response_class=HTMLResponse)
    async def index() -> HTMLResponse:
        return HTMLResponse(STATUS_PAGE, headers={"Referrer-Policy": "no-referrer"})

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
                              "description": c.description} for c in roost.cfg.channels]}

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

    # --- task board ---------------------------------------------------------------------

    @app.get("/api/tasks", dependencies=[Depends(check_token)])
    async def list_tasks(status: str | None = None, channel: str | None = None,
                         assignee: str | None = None) -> dict[str, Any]:
        tasks = roost.list_tasks(status=status, channel=channel, assignee=assignee)
        return {"tasks": [roost._task_dict(x) for x in tasks]}

    @app.post("/api/tasks", dependencies=[Depends(need("post"))])
    async def add_task(body: TaskIn) -> dict[str, Any]:
        if not body.title.strip():
            raise HTTPException(400, "task title is required")
        task = await roost.add_task(body.title, description=body.description, channel=body.channel,
                                    priority=body.priority, assignee=body.assignee,
                                    author_id=body.author or "operator")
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

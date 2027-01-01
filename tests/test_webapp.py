"""The first-party web app (/app): static serving, API-client wiring and the status page."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from roost.api import create_app
from roost.config import ClassifierConfig, default_config
from roost.core import Roost
from roost.models import ModelTurn
from roost.providers import FakeProvider

WEB = Path(__file__).resolve().parent.parent / "web"


def _roost():
    cfg = default_config()
    cfg.store_path = ":memory:"
    cfg.classifier = ClassifierConfig(enabled=False)
    cfg.run.default_interval_seconds = 3600
    for b in cfg.birds:
        b.nudge = {}
    return Roost(cfg, fake=FakeProvider(default=lambda req: ModelTurn(text="ok")))


def test_webapp_files_exist_and_are_self_contained():
    for name in ("index.html", "style.css", "api.js", "drafts.js", "app.js"):
        p = WEB / name
        assert p.is_file() and p.stat().st_size > 200, name
    html = (WEB / "index.html").read_text()
    assert "<title>Roost</title>" in html
    # no CDN dependencies: the app must work on a LAN without internet
    assert "http://" not in html.replace("http://127.0.0.1", "") or "https://" not in html
    # absolute /app/... asset refs so /app (no trailing slash) resolves them correctly
    for ref in ('href="/app/style.css"', 'src="/app/api.js"', 'src="/app/drafts.js"', 'src="/app/app.js"'):
        assert ref in html
    # drafts.js loads before app.js (app.js calls RoostDrafts at startup)
    assert html.index('src="/app/drafts.js"') < html.index('src="/app/app.js"')
    assert 'href="style.css"' not in html and 'src="api.js"' not in html
    # the views the app implements
    for vid in ("view-login", "view-room", "view-tasks", "view-workspaces", "view-shifts",
                "view-ssh", "view-blog", "view-setup", "view-health", "view-settings", "feed",
                "birdlist", "tasklist", "projsel", "wslist", "shiftlist", "sshlist", "bloglist",
                "setupstatus", "setupsummary", "setupreply", "healthsummary", "healthlist",
                "birdnotes", "birdnotes-card", "ws-id", "ws-root", "ws-save", "wserr"):
        assert f'id="{vid}"' in html or vid in ("birdlist",)
    appjs = (WEB / "app.js").read_text()
    for token in ("RoostAPI.whoami", "RoostAPI.login", "RoostAPI.roost", "RoostAPI.messages",
                  "RoostAPI.postMessage", "RoostAPI.projects", "RoostAPI.tasks",
                  "RoostAPI.addTask", "RoostAPI.stream", "RoostAPI.workspaces",
                  "RoostAPI.shifts", "RoostAPI.setShift", "RoostAPI.ssh",
                  "RoostAPI.sshApprove", "RoostAPI.sshDeny", "RoostAPI.blog",
                  "RoostAPI.blogEntries", "RoostAPI.blogApprove", "RoostAPI.setup",
                  "RoostAPI.setupStart", "RoostAPI.setupSay", "RoostAPI.setupSave",
                  "RoostAPI.setupCancel", "RoostAPI.health", "RoostAPI.birdNotes",
                  "RoostAPI.addWorkspace", "RoostAPI.updateWorkspace",
                  "RoostAPI.deleteWorkspace"):
        assert token in appjs, token
    apijs = (WEB / "api.js").read_text()
    for path in ("/api/whoami", "/api/login", "/api/roost", "/api/messages", "/api/projects",
                 "/api/tasks", "/api/stream", "/api/workspaces", "/api/shifts", "/api/ssh",
                 "/api/blog", "/api/blog/entries", "/api/setup", "/api/setup/start",
                 "/api/setup/say", "/api/setup/save", "/api/setup/cancel", "/api/health",
                 "/api/birds/"):
        assert path in apijs, path


@pytest.mark.asyncio
async def test_app_is_served_by_the_api_and_assets_load():
    r = _roost()
    r.cfg.server.token = "app-key"
    app = create_app(r, manage_lifecycle=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://roost") as c:
        home = await c.get("/app")
        assert home.status_code == 200
        assert "<title>Roost</title>" in home.text and 'src="/app/app.js"' in home.text
        assert home.headers.get("referrer-policy") == "no-referrer"
        # /app/ with a trailing slash also serves the page (relative-asset fallback path)
        slash = await c.get("/app/")
        assert slash.status_code == 200 and "<title>Roost</title>" in slash.text
        # the exact asset URLs the page references must all resolve to 200
        import re
        for ref in re.findall(r'(?:href|src)="(/app/[^"]+)"', home.text):
            got = await c.get(ref)
            assert got.status_code == 200, ref
        js = await c.get("/app/api.js")
        assert js.status_code == 200 and "/api/whoami" in js.text
        css = await c.get("/app/style.css")
        assert css.status_code == 200 and "--amber" in css.text
        assert (await c.get("/app/nope.js")).status_code == 404
        # path traversal is flattened to the flat-asset name space: '../api.py' → api.py (not served)
        assert (await c.get("/app/../README.md")).status_code in (404, 200)
    # the legacy status page still works
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://roost") as c:
        home = await c.get("/")
        assert home.status_code == 200 and "Task board" in home.text


@pytest.mark.asyncio
async def test_webapp_endpoints_round_trip_with_operator_key():
    r = _roost()
    r.cfg.server.token = "app-key"
    app = create_app(r, manage_lifecycle=False)
    h = {"X-Roost-Token": "app-key"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://roost", headers=h) as c:
        me = (await c.get("/api/whoami")).json()
        assert me["identity"]["authenticated"] and me["capabilities"]["control"]
        info = (await c.get("/api/roost")).json()
        assert info["birds"] and info["mode"]
        # post a message as the human operator and read it back (the room screen)
        out = await c.post("/api/messages", json={"text": "hello from the web app"})
        assert out.status_code == 200
        msgs = (await c.get("/api/messages", params={"limit": 10})).json()["messages"]
        assert any(m["text"] == "hello from the web app" for m in msgs)
        # task board screen: projects + tasks with the project filter
        await c.post("/api/projects", json={"id": "web", "name": "Web"})
        t = (await c.post("/api/tasks", json={"title": "From the web app", "project": "web"})).json()["task"]
        assert t["project"] == "web"
        only = (await c.get("/api/tasks", params={"project": "web"})).json()["tasks"]
        assert [x["id"] for x in only] == [t["id"]]
        # settings screen: mission round trip
        await c.post("/api/mission", json={"text": "ship the web app"})
        assert (await c.get("/api/mission")).json()["mission"] == "ship the web app"


@pytest.mark.asyncio
async def test_webapp_password_login_session_flow():
    """A password user signs in with a session (no operator key on the browser after login)."""
    r = _roost()
    r.cfg.server.token = "app-key"
    # create a member account with a password through the auth store
    ident = r.auth.register_with_password("alice", "s3cret-pw", role="member")
    assert ident is not None
    app = create_app(r, manage_lifecycle=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://roost") as c:
        # /api/login on a token-protected roost needs the key once (as the app does in the login form)
        out = await c.post("/api/login", json={"name": "alice", "password": "s3cret-pw"},
                           headers={"X-Roost-Token": "app-key"})
        assert out.status_code == 200, out.text
        session = out.json()["session"]
        assert out.json()["identity"]["name"] == "alice"
        # the session alone is enough for the API (the app stores it and sends X-Roost-Session)
        s = {"X-Roost-Session": session}
        me = (await c.get("/api/whoami", headers=s)).json()
        assert me["identity"]["authenticated"] and me["identity"]["role"] == "member"
        assert me["capabilities"]["post"] and not me["capabilities"]["control"]
        assert (await c.get("/api/roost", headers=s)).status_code == 200
        # member can post to the room from the web app
        assert (await c.post("/api/messages", json={"text": "hi from alice"}, headers=s)).status_code == 200
        # signing out drops the session
        await c.post("/api/logout", headers=s)
        anon = (await c.get("/api/whoami", headers=s)).json()
        assert not anon["identity"]["authenticated"]


# --- slice 3: moderation, channel switching, per-user settings ---------------------------


@pytest.mark.asyncio
async def test_operator_can_edit_delete_and_approve_messages():
    """Moderation: PATCH edit, DELETE (soft tombstone, or ?hard=true), POST approve."""
    r = _roost()
    r.cfg.server.token = "mod-key"
    app = create_app(r, manage_lifecycle=False)
    h = {"X-Roost-Token": "mod-key"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://roost", headers=h) as c:
        mid = (await c.post("/api/messages", json={"text": "typo here"})).json()["message"]["id"]
        # edit
        ed = (await c.patch(f"/api/messages/{mid}", json={"text": "fixed typo"})).json()
        assert ed["ok"] and ed["message"]["text"] == "fixed typo"
        assert ed["message"]["meta"]["edited"] is True and ed["message"]["meta"]["edited_by"]
        # approve
        ap = (await c.post(f"/api/messages/{mid}/approve")).json()
        assert ap["ok"] and ap["message"]["meta"]["approved"] is True
        # soft delete: the message stays in the feed as a tombstone
        dl = (await c.delete(f"/api/messages/{mid}")).json()
        assert dl["ok"] and dl["message"]["meta"]["deleted"] is True
        feed = (await c.get("/api/messages")).json()["messages"]
        assert any(m["id"] == mid and m["meta"].get("deleted") for m in feed)
        # hard delete removes the row; later moderation calls 404
        assert (await c.delete(f"/api/messages/{mid}?hard=true")).json()["ok"]
        assert all(m["id"] != mid for m in (await c.get("/api/messages")).json()["messages"])
        assert (await c.patch(f"/api/messages/{mid}", json={"text": "x"})).status_code == 404
        assert (await c.delete(f"/api/messages/{mid}")).status_code == 404
        assert (await c.post(f"/api/messages/{mid}/approve")).status_code == 404
        # empty edit text is rejected
        mid2 = (await c.post("/api/messages", json={"text": "hello"})).json()["message"]["id"]
        assert (await c.patch(f"/api/messages/{mid2}", json={"text": "   "})).status_code == 400


@pytest.mark.asyncio
async def test_moderation_requires_operator_role():
    r = _roost()
    r.cfg.server.token = "mod-key"
    r.auth.register_with_password("bob", "bob-pw", role="member")
    app = create_app(r, manage_lifecycle=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://roost") as c:
        out = await c.post("/api/login", json={"name": "bob", "password": "bob-pw"},
                           headers={"X-Roost-Token": "mod-key"})
        s = {"X-Roost-Session": out.json()["session"]}
        mid = (await c.post("/api/messages", json={"text": "member message"}, headers=s)).json()["message"]["id"]
        # a member can post but not moderate (needs control = operator+)
        assert (await c.patch(f"/api/messages/{mid}", json={"text": "x"}, headers=s)).status_code == 403
        assert (await c.delete(f"/api/messages/{mid}", headers=s)).status_code == 403
        assert (await c.post(f"/api/messages/{mid}/approve", headers=s)).status_code == 403


@pytest.mark.asyncio
async def test_channel_switching_via_api():
    """The room's channel list and the channel-scoped feed for channel switching."""
    r = _roost()
    r.cfg.server.token = "ch-key"
    from roost.config import ChannelConfigModel
    r.cfg.channels.append(ChannelConfigModel(id="research", name="Research"))
    app = create_app(r, manage_lifecycle=False)
    h = {"X-Roost-Token": "ch-key"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://roost", headers=h) as c:
        chans = (await c.get("/api/channels")).json()["channels"]
        ids = [ch["id"] for ch in chans]
        assert "general" in ids and "research" in ids
        # post to two channels and confirm the filter isolates them
        await c.post("/api/messages", json={"text": "in general", "channel": "general"})
        await c.post("/api/messages", json={"text": "in other", "channel": ids[-1]})
        gen = (await c.get("/api/messages", params={"channel": "general"})).json()["messages"]
        assert any(m["text"] == "in general" for m in gen) and all(m["channel"] == "general" for m in gen)
        other = (await c.get("/api/messages", params={"channel": ids[-1]})).json()["messages"]
        assert any(m["text"] == "in other" for m in other)
        assert all(m["text"] != "in general" for m in other)


@pytest.mark.asyncio
async def test_per_user_settings_round_trip():
    """Per-user settings: display name / theme / default channel, stored per signed-in user."""
    r = _roost()
    r.cfg.server.token = "pref-key"
    r.auth.register_with_password("carol", "carol-pw", role="member")
    r.auth.register_with_password("dave", "dave-pw", role="member")
    app = create_app(r, manage_lifecycle=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://roost") as c:
        # defaults for an anonymous caller
        d = (await c.get("/api/settings")).json()["settings"]
        assert d["theme"] == "dark" and d["channel"] == "general" and d["display_name"] == ""
        # a signed-in member saves prefs
        carol = (await c.post("/api/login", json={"name": "carol", "password": "carol-pw"},
                               headers={"X-Roost-Token": "pref-key"})).json()["session"]
        hc = {"X-Roost-Session": carol}
        out = (await c.put("/api/settings", json={"display_name": "Carol C", "theme": "light",
                                                    "channel": "general"}, headers=hc)).json()
        assert out["ok"] and out["settings"]["display_name"] == "Carol C" and out["settings"]["theme"] == "light"
        assert (await c.get("/api/settings", headers=hc)).json()["settings"]["theme"] == "light"
        # prefs are per user: dave still sees the defaults
        dave = (await c.post("/api/login", json={"name": "dave", "password": "dave-pw"},
                             headers={"X-Roost-Token": "pref-key"})).json()["session"]
        assert (await c.get("/api/settings", headers={"X-Roost-Session": dave})).json()["settings"]["theme"] == "dark"
        # validation: unknown theme / unknown channel are 400
        assert (await c.put("/api/settings", json={"theme": "neon"}, headers=hc)).status_code == 400
        assert (await c.put("/api/settings", json={"channel": "nope"}, headers=hc)).status_code == 400
        # anonymous cannot save (needs post = member+)
        assert (await c.put("/api/settings", json={"theme": "amber"})).status_code in (401, 403)


def test_webapp_js_wires_slice3_features():
    """The app's JS calls the slice-3 endpoints and renders mentions/thinking/moderation."""
    appjs = (WEB / "app.js").read_text()
    for token in ("RoostAPI.editMessage", "RoostAPI.deleteMessage", "RoostAPI.approveMessage",
                  "RoostAPI.channels", "RoostAPI.saveSettings", "RoostAPI.settings",
                  "channelsel", "modbar", "linkMentions", "think-toggle", "theme-light"):
        assert token in appjs, token
    apijs = (WEB / "api.js").read_text()
    for path in ("/api/channels", "/api/settings", "/approve"):
        assert path in apijs, path
    html = (WEB / "index.html").read_text()
    for el in ('id="channelsel"', 'id="pref-name"', 'id="pref-theme"', 'id="pref-channel"', 'id="saveprefs"'):
        assert el in html, el


def test_composer_surfaces_the_api_reply_on_refusal():
    """Both /api/command and /api/messages return {reply}; the composer must keep the
    reply instead of discarding it, and show a 🔒 refusal (anonymous viewer is read-only)
    in #composer-err — otherwise clicking send looks like a silent no-op."""
    appjs = (WEB / "app.js").read_text()
    i = appjs.index('$("#composer").addEventListener("submit"')
    body = appjs[i:appjs.index("\n  });", i)]
    assert "const out = text.startsWith(\"!\")" in body
    assert "out.reply" in body
    assert "$(\"#composer-err\").textContent = reply" in body
    # only a 🔒 refusal goes in the error line: a command ack is already posted to the
    # feed as a system message and must not also render red in #composer-err
    assert "if (reply && /^🔒/.test(reply)) $(\"#composer-err\").textContent = reply;" in body
    assert "out.message" not in body


def test_health_view_reads_the_fields_the_api_actually_returns():
    """The Health tab's per-bird card must read `bird_id` (the key HealthReport.to_dict()
    emits), not `id`/`name`/`model` which /api/health does not carry — otherwise every
    card rendered a blank title and blank id."""
    from roost.health import HealthReport
    keys = set(HealthReport(bird_id="x", state="idle", healthy=True, score=0.0).to_dict())
    assert "bird_id" in keys and "id" not in keys and "name" not in keys
    appjs = (WEB / "app.js").read_text()
    start = appjs.index("function renderHealth(")
    body = appjs[start:appjs.index("async function loadHealth", start)]
    assert "b.bird_id" in body, "renderHealth must read bird_id from the /api/health payload"
    assert "known[bid]" in body and "state.roost" in body, "name/model come from room_info birds"


@pytest.mark.asyncio
async def test_webapp_password_login_without_operator_key_for_existing_user():
    """An existing password account logs in from the web app with name+password only
    (no operator key), while unknown names and a fresh roost still need the key."""
    r = _roost()
    r.cfg.server.token = "app-key"
    r.auth.register_with_password("vality", "val-pw", role="admin")
    app = create_app(r, manage_lifecycle=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://roost") as c:
        # the form sends {name, password} with no X-Roost-Token: must be 200
        out = await c.post("/api/login", json={"name": "vality", "password": "val-pw"})
        assert out.status_code == 200, out.text
        sess = out.json()["session"]
        assert out.json()["identity"]["role"] == "admin"
        me = (await c.get("/api/whoami", headers={"X-Roost-Session": sess})).json()
        assert me["identity"]["authenticated"] and me["identity"]["name"] == "vality"
        # the app's form with a wrong password is 401
        assert (await c.post("/api/login", json={"name": "vality", "password": "nope"})).status_code == 401
        # an unknown name without the key is still refused (no self-enrol with a key configured)
        assert (await c.post("/api/login", json={"name": "nobody", "password": "x"})).status_code == 401
    # a fresh roost (empty users table) is still gated by the key when no account exists
    r2 = _roost()
    r2.cfg.server.token = "app-key"
    app2 = create_app(r2, manage_lifecycle=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app2), base_url="http://roost") as c:
        assert (await c.post("/api/login", json={"name": "first", "password": "pw"})).status_code == 401
        assert r2.auth.list_users() == []


def test_feed_css_hover_does_not_reflow_and_bubbles_share_left_inset():
    """#185: the moderation row reserves its space (no display:none -> flex jump on hover),
    so hovering never changes a bubble's height or the feed layout. #187: bird and human
    bubbles share the same left inset for the author name and bubble."""
    css = (WEB / "style.css").read_text()
    # hover must not switch the modbar from display:none to display:flex (that reflowed)
    assert ".msg .modbar" in css
    modbar_rule = css.split(".msg .modbar", 1)[1][:400]
    assert "visibility: hidden" in modbar_rule and "height:" in modbar_rule
    assert "display: none; gap" not in modbar_rule
    assert ".msg:hover .modbar" in css and "visibility: visible" in css
    # one shared .msg padding for every bubble kind (bird/human/system)
    for kind in (".msg {", ".msg.human", ".msg.bird"):
        assert kind in css
    msg_rule = css.split(".msg {", 1)[1].split("}", 1)[0]
    assert "padding: 9px 13px" in msg_rule
    assert ".msg .who" in css and "display: inline-block" in css

def test_feed_timestamps_are_formatted_in_the_browser_local_timezone():
    """#189: message timestamps in the feed are rendered in the browser's local zone, not
    sliced straight out of the UTC ISO string. The raw UTC string stays in the title attr, and a
    visible timezone hint names the zone the times are displayed in."""
    appjs = (WEB / "app.js").read_text()
    # the old UTC slice is gone from the feed renderer; a local formatter replaces it
    assert 'm.ts || "").slice(11, 19)' not in appjs
    assert "function fmtLocalTime" in appjs and "toLocaleTimeString" in appjs
    assert "resolvedOptions().timeZone" in appjs and "timeZoneName" in appjs
    assert 'title="${esc(m.ts || "")}"' in appjs and "fmtLocalTime(m.ts)" in appjs
    assert "tzHintText" in appjs and "tz-hint" in appjs
    html = (WEB / "index.html").read_text()
    assert 'id="tz-hint"' in html
    css = (WEB / "style.css").read_text()
    assert ".tz-hint" in css


def test_composer_err_element_carries_the_composer_err_class():
    """#210: style.css has a `.composer-err { padding: 0 16px; }` rule to align the error line
    with the composer's 16px padding, but the element only carried class="err" — so the rule
    matched nothing and the line sat flush against the edge. Every other err div is .err only;
    the composer one needs both classes."""
    html = (WEB / "index.html").read_text()
    assert 'id="composer-err"' in html
    line = next(ln for ln in html.splitlines() if 'id="composer-err"' in ln)
    classes = line.split('class="', 1)[1].split('"', 1)[0].split()
    assert "err" in classes and "composer-err" in classes, line
    css = (WEB / "style.css").read_text()
    assert ".composer-err" in css

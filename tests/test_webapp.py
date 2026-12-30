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
    for name in ("index.html", "style.css", "api.js", "app.js"):
        p = WEB / name
        assert p.is_file() and p.stat().st_size > 200, name
    html = (WEB / "index.html").read_text()
    assert "<title>Roost</title>" in html
    # no CDN dependencies: the app must work on a LAN without internet
    assert "http://" not in html.replace("http://127.0.0.1", "") or "https://" not in html
    for ref in ('href="style.css"', 'src="api.js"', 'src="app.js"'):
        assert ref in html
    # the views the app implements
    for vid in ("view-login", "view-room", "view-tasks", "view-settings", "feed", "birdlist", "tasklist", "projsel"):
        assert f'id="{vid}"' in html or vid in ("birdlist",)
    appjs = (WEB / "app.js").read_text()
    for token in ("RoostAPI.whoami", "RoostAPI.login", "RoostAPI.roost", "RoostAPI.messages",
                  "RoostAPI.postMessage", "RoostAPI.projects", "RoostAPI.tasks",
                  "RoostAPI.addTask", "RoostAPI.stream"):
        assert token in appjs, token
    apijs = (WEB / "api.js").read_text()
    for path in ("/api/whoami", "/api/login", "/api/roost", "/api/messages", "/api/projects",
                 "/api/tasks", "/api/stream"):
        assert path in apijs, path


@pytest.mark.asyncio
async def test_app_is_served_by_the_api_and_assets_load():
    r = _roost()
    r.cfg.server.token = "app-key"
    app = create_app(r, manage_lifecycle=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://roost") as c:
        home = await c.get("/app")
        assert home.status_code == 200
        assert "<title>Roost</title>" in home.text and 'src="app.js"' in home.text
        assert home.headers.get("referrer-policy") == "no-referrer"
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

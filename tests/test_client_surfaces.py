"""Sprint 3 (v0.5.0) API / status-page tests: error envelope, OpenAPI, whoami hints,
blog preview, and the status page controls."""

from __future__ import annotations

import httpx
import pytest

from roost import __version__
from roost.api import create_app
from roost.auth import Identity
from roost.config import BlogConfig, ClassifierConfig, default_config
from roost.core import Roost
from roost.models import ModelTurn
from roost.providers import FakeProvider


def make_roost(token=None, blog: BlogConfig | None = None):
    cfg = default_config()
    cfg.store_path = ":memory:"
    cfg.classifier = ClassifierConfig(enabled=False)
    cfg.run.default_interval_seconds = 3600
    for b in cfg.birds:
        b.nudge = {}
    if token:
        cfg.server.token = token
    if blog is not None:
        cfg.blog = blog
    fake = FakeProvider(script=None, default=lambda req: ModelTurn(text="ok"))
    return Roost(cfg, fake=fake), fake


def _admin():
    return Identity(user_id="op", name="operator", role="admin", source="key", authenticated=True)


def _client(roost):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(roost, manage_lifecycle=False)),
                             base_url="http://roost")


# --- consistent error envelope ---------------------------------------------------------


@pytest.mark.asyncio
async def test_error_bodies_share_one_envelope_across_status_codes():
    r, _ = make_roost(token="the-key")
    async with _client(r) as c:
        # 401 unauthenticated
        res = await c.get("/api/roost")
        assert res.status_code == 401
        body = res.json()
        assert body["ok"] is False and body["error"]["code"] == "unauthorized"
        assert isinstance(body["error"]["message"], str) and body["error"]["message"]
        assert body["detail"] == "invalid or missing token"  # legacy field kept
        # 404
        res = await c.get("/api/birds/nope", headers={"Authorization": "Bearer the-key"})
        assert res.status_code == 404
        assert res.json()["error"] == {"code": "not_found", "message": "no such bird"}
        # 403 — a member session may post but not control
        r.auth.register_with_password("bob", "pw-123456", role="member")
        login = await c.post("/api/login", json={"name": "bob", "password": "pw-123456"},
                             headers={"Authorization": "Bearer the-key"})
        assert login.status_code == 200, login.text
        sess = login.json()["session"]
        res = await c.post("/api/pause", headers={"X-Roost-Session": sess})
        assert res.status_code == 403
        body = res.json()
        assert body["ok"] is False and body["error"]["code"] == "forbidden"
        assert "operator" in body["error"]["message"]
        # 422 validation error
        async with _client(r) as c2:
            res = await c2.post("/api/mode", json={"wrong": 1},
                                headers={"Authorization": "Bearer the-key"})
            assert res.status_code == 422
            body = res.json()
            assert body["error"]["code"] == "validation_error"
            assert isinstance(body["detail"], list) and body["detail"]
        # 429 rate limit carries Retry-After through the handler
        for _ in range(10):
            await c.post("/api/login", json={"name": "carol", "password": "bad"},
                         headers={"Authorization": "Bearer the-key"})
        res = await c.post("/api/login", json={"name": "carol", "password": "bad"},
                           headers={"Authorization": "Bearer the-key"})
        assert res.status_code == 429
        assert res.json()["error"]["code"] == "rate_limited"
        assert "retry-after" in {k.lower() for k in res.headers}


@pytest.mark.asyncio
async def test_openapi_is_served_publicly_and_carries_the_version():
    r, _ = make_roost(token="the-key")
    async with _client(r) as c:
        res = await c.get("/api/openapi.json")
        assert res.status_code == 200
        spec = res.json()
        assert spec["info"]["version"] == __version__
        paths = spec["paths"]
        for p in ("/api/roost", "/api/tasks", "/api/shifts/vote/cast", "/api/ssh/approve/{request_id}",
                  "/api/blog/approve/{entry_id}", "/api/setup/say", "/api/whoami", "/api/messages"):
            assert p in paths, p


# --- whoami role hints -----------------------------------------------------------------


@pytest.mark.asyncio
async def test_whoami_reports_roles_and_capabilities_for_each_identity():
    r, _ = make_roost()
    async with _client(r) as c:
        anon = (await c.get("/api/whoami")).json()
        assert anon["identity"]["role"] == "viewer"
        assert anon["token_required"] is False
        assert anon["roles"] == ["viewer", "member", "operator", "admin"]
        assert anon["capabilities"]["view"] is True
        assert anon["capabilities"]["post"] is False
        assert anon["session_active"] is False

    r2, _ = make_roost(token="k")
    async with _client(r2) as c:
        key = (await c.get("/api/whoami", headers={"Authorization": "Bearer k"})).json()
        assert key["token_required"] is True
        assert key["identity"]["role"] == "admin"
        assert all(key["capabilities"].values())
        assert key["session_active"] is False  # a key is not a session


# --- blog preview ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_blog_preview_renders_escaped_html_with_the_editor_note(tmp_path):
    blog = BlogConfig(enabled=True, output_dir=str(tmp_path / "out"),
                      interval_seconds=3600, grace_seconds=0)
    r, _ = make_roost(blog=blog)
    e = r.blog.create_draft("wren", "Birds <script>alert(1)</script> & friends",
                            "First paragraph.\n\nSecond <b>bold</b> paragraph.")
    r.blog.annotate(e.id, "checked by editor", by="operator")
    async with _client(r) as c:
        assert (await c.get("/api/blog/entries/9999")).status_code == 404
        one = await c.get(f"/api/blog/entries/{e.id}")
        assert one.status_code == 200 and one.json()["entry"]["id"] == e.id
        res = await c.get(f"/blog/preview/{e.id}")
        assert res.status_code == 200
        assert "text/html" in res.headers["content-type"]
        assert res.headers["referrer-policy"] == "no-referrer"
        html = res.text
        assert "<script>alert(1)</script>" not in html
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
        assert "Birds &lt;script&gt;" in html
        assert "<b>bold</b>" not in html and "&lt;b&gt;bold&lt;/b&gt;" in html
        assert "checked by editor" in html
        assert "pending" in html  # status badge
        assert (await c.get("/blog/preview/9999")).status_code == 404


@pytest.mark.asyncio
async def test_blog_preview_is_gated_when_a_token_is_configured(tmp_path):
    blog = BlogConfig(enabled=True, output_dir=str(tmp_path / "out"),
                      interval_seconds=3600, grace_seconds=0)
    r, _ = make_roost(token="sekret", blog=blog)
    e = r.blog.create_draft("wren", "Hello", "World.")
    async with _client(r) as c:
        assert (await c.get(f"/blog/preview/{e.id}")).status_code == 401
        ok = await c.get(f"/blog/preview/{e.id}", headers={"Authorization": "Bearer sekret"})
        assert ok.status_code == 200 and "Hello" in ok.text


# --- the status page -------------------------------------------------------------------


@pytest.mark.asyncio
async def test_status_page_has_auth_vote_ssh_and_blog_preview_controls():
    r, _ = make_roost()
    async with _client(r) as c:
        res = await c.get("/")
        assert res.status_code == 200
        assert res.headers["referrer-policy"] == "no-referrer"
        html = res.text
        # identity UI + role hint from /api/whoami
        for needle in ('id="me"', 'id="authbox"', "/api/whoami", "capabilities",
                       "roost_session", "X-Roost-Session", "renderAuth", "login()", "logout()"):
            assert needle in html, needle
        # vote panel + shift controls
        for needle in ("voteHtml", "voteOpen()", "voteCast(", "voteClose()", "/api/shifts/vote/open",
                       "/api/shifts/vote/cast", "/api/shifts/vote/close", "tally", "setShift("):
            assert needle in html, needle
        # ssh approve / deny
        for needle in ("sshApprove(", "sshDeny(", '"/api/ssh/approve/"', '"/api/ssh/deny/"',
                       "Approve once", "Approve 1h", "Deny"):
            assert needle in html, needle
        # blog preview links
        assert "/blog/preview/" in html
        # the operator key still comes from the fragment, never from a query string
        assert "#key=" in html and 'location.hash' in html
        assert "?token=" not in html and "token_q" not in html


# --- tasks / status surface hints reach the page --------------------------------------


@pytest.mark.asyncio
async def test_room_info_exposes_round2_sections_used_by_the_status_page():
    r, _ = make_roost()
    info = r.room_info()
    for key in ("shifts", "ssh", "blog", "setup_active", "counts", "scheduler"):
        assert key in info, key
    assert "pending" in info["ssh"] and "hosts" in info["ssh"]
    assert "pending" in info["blog"] and "counts" in info["blog"]

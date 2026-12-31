"""Sprint 1 hardening regression tests: one or more per security finding + config wiring.

Every test here corresponds to an item in `docs/security-scan-auth.md` or the
`docs/requirements-status.md` gap list; the attack/behaviour must now be refused.
"""

from __future__ import annotations

import asyncio
import json
import os
import time

import httpx
import pytest

from roost.auth import AuthManager, Identity
from roost.config import ClassifierConfig, SshConfig, default_config
from roost.core import Roost
from roost.models import ModelTurn
from roost.providers import FakeProvider
from roost.tools import ToolContext


def make_roost(token=None, script=None, default=None):
    cfg = default_config()
    cfg.store_path = ":memory:"
    cfg.classifier = ClassifierConfig(enabled=False)
    cfg.run.default_interval_seconds = 3600
    for b in cfg.birds:
        b.nudge = {}
    if token:
        cfg.server.token = token
    fake = FakeProvider(script=script, default=default or (lambda req: ModelTurn(text="ok")))
    return Roost(cfg, fake=fake), fake


def op_identity():
    return Identity(user_id="operator", name="operator", role="admin", source="key",
                    authenticated=True)


def member_identity():
    return Identity(user_id="2", name="bob", role="member", source="password",
                    authenticated=True)


# --- C1: /api/login must not be an open door on a token-protected roost -----------------


@pytest.mark.asyncio
async def test_c1_login_requires_operator_key_when_token_configured():
    r, _ = make_roost(token="the-key")
    from roost.api import create_app
    app = create_app(r, manage_lifecycle=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://roost") as c:
        # no key: login refuses even though the users table is empty
        res = await c.post("/api/login", json={"name": "attacker", "password": "pw-attacker"})
        assert res.status_code == 401
        assert r.auth.list_users() == []
        # with the key: unknown names do NOT self-enrol when a token is configured
        hk = {"Authorization": "Bearer the-key"}
        res = await c.post("/api/login", json={"name": "alice", "password": "pw-alice"}, headers=hk)
        assert res.status_code == 401
        assert r.auth.list_users() == []
        # an admin creates the account; the user can then log in with the key ...
        r.auth.register_with_password("alice", "pw-alice", "member")
        res = await c.post("/api/login", json={"name": "alice", "password": "pw-alice"}, headers=hk)
        assert res.status_code == 200
        assert res.json()["identity"]["role"] == "member"
        # ... and with name+password alone (an existing password account is not a fresh roost)
        res = await c.post("/api/login", json={"name": "alice", "password": "pw-alice"})
        assert res.status_code == 200 and res.json()["identity"]["role"] == "member"
        res = await c.post("/api/login", json={"name": "alice", "password": "wrong"})
        assert res.status_code == 401
        # the attacker (unknown name) still cannot log in without the key
        res = await c.post("/api/login", json={"name": "attacker", "password": "pw-attacker"})
        assert res.status_code == 401


@pytest.mark.asyncio
async def test_c1_bootstrap_secret_required_for_first_admin_login():
    r, _ = make_roost(token="the-key")
    r.cfg.auth.bootstrap_secret_env = "ROOST_TEST_BOOTSTRAP"
    os.environ["ROOST_TEST_BOOTSTRAP"] = "bootstrap-s3cret"
    try:
        hk = {"Authorization": "Bearer the-key"}
        from roost.api import create_app
        app = create_app(r, manage_lifecycle=False)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://roost") as c:
            # with a bootstrap secret set, a non-secret first password is refused
            res = await c.post("/api/login", json={"name": "alice", "password": "pw-alice"}, headers=hk)
            assert res.status_code == 401
            # the bootstrap secret makes the first login admin
            res = await c.post("/api/login", json={"name": "owner", "password": "bootstrap-s3cret"},
                               headers=hk)
            assert res.status_code == 200 and res.json()["identity"]["role"] == "admin"
            # a later normal login for an unknown name is refused (no self-enrol with a key)
            res = await c.post("/api/login", json={"name": "alice", "password": "pw-alice"}, headers=hk)
            assert res.status_code == 401
            # an account the admin creates can log in as a member
            r.auth.register_with_password("alice", "pw-alice", "member")
            res = await c.post("/api/login", json={"name": "alice", "password": "pw-alice"}, headers=hk)
            assert res.status_code == 200 and res.json()["identity"]["role"] == "member"
    finally:
        os.environ.pop("ROOST_TEST_BOOTSTRAP", None)


# --- C2: operator key never accepted from the query string ------------------------------


@pytest.mark.asyncio
async def test_c2_query_token_is_not_accepted_anywhere():
    r, _ = make_roost(token="the-key")
    from roost.api import create_app
    app = create_app(r, manage_lifecycle=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://roost") as c:
        assert (await c.get("/api/roost", params={"token": "the-key"})).status_code == 401
        assert (await c.get("/api/roost", headers={"Authorization": "Bearer the-key"})).status_code == 200
    # the websocket does not read ?token= either
    from starlette.testclient import TestClient
    with TestClient(app) as tc:
        from starlette.websockets import WebSocketDisconnect
        with pytest.raises(WebSocketDisconnect):
            with tc.websocket_connect("/ws?token=the-key") as ws:
                ws.receive_json()


# --- H1: sessions are bounded, expire, and are deleted on logout ------------------------


@pytest.mark.asyncio
async def test_h1_sessions_expire_and_logout_deletes_the_entry():
    r, _ = make_roost()
    r.cfg.auth.session_ttl_seconds = 1
    r.cfg.auth.max_sessions = 3
    # create 5 sessions: the map stays bounded at 3
    for i in range(5):
        r.bind_identity(f"s{i}", Identity(user_id=str(i), name=f"u{i}", role="member",
                                          authenticated=True))
        time.sleep(0.01)
    assert len(r._identities) <= 3
    # an expired session resolves to anonymous
    r.bind_identity("old", Identity(user_id="9", name="old", role="admin", authenticated=True))
    r._identities["old"] = (r._identities["old"][0], time.monotonic() - 10)
    assert r.identity_for("old").role == "viewer"
    # logout path: unbind deletes the mapping entirely (not just sets viewer)
    r.bind_identity("keep", Identity(user_id="1", name="k", role="admin", authenticated=True))
    assert "keep" in r._identities
    r.unbind_identity("keep")
    assert "keep" not in r._identities
    # /api/logout deletes the session entry
    from roost.api import create_app
    app = create_app(r, manage_lifecycle=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://roost") as c:
        await c.post("/api/logout", headers={"X-Roost-Session": "keep"})
    assert "keep" not in r._identities


@pytest.mark.asyncio
async def test_h1_websocket_session_keys_are_random_not_object_ids():
    r, _ = make_roost()
    keys = [r.new_session_key() for _ in range(3)]
    assert len(set(keys)) == 3 and all(len(k) >= 16 for k in keys)
    assert not any(k.startswith("ws-") for k in keys)


@pytest.mark.asyncio
async def test_h1_expired_session_is_rejected_over_http():
    r, _ = make_roost()
    r.cfg.auth.session_ttl_seconds = 0.5
    r.bind_identity("s", Identity(user_id="1", name="alice", role="admin", authenticated=True))
    from roost.api import create_app
    app = create_app(r, manage_lifecycle=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://roost") as c:
        assert (await c.get("/api/whoami", headers={"X-Roost-Session": "s"})).json()["identity"]["role"] == "admin"
        await asyncio.sleep(0.6)
        assert (await c.get("/api/whoami", headers={"X-Roost-Session": "s"})).json()["identity"]["role"] == "viewer"


# --- H2: ACP initialize osUser meta only trusted when peer uid verified ----------------


@pytest.mark.asyncio
async def test_h2_acp_meta_os_user_is_ignored_over_stdio():
    from roost.acp_agent import RoostAcpAgent
    r, _ = make_roost()
    r.cfg.auth.os_users = {"root": "admin"}
    agent = RoostAcpAgent(r, peer_uid_verified=False)
    await agent.initialize(protocol_version=1, meta={"osUser": "root"})
    assert agent._client_identity.role == "viewer" and not agent._client_identity.authenticated
    # verified peer uid: the meta is honoured
    agent2 = RoostAcpAgent(r, peer_uid_verified=True)
    await agent2.initialize(protocol_version=1, meta={"osUser": "root"})
    assert agent2._client_identity.role == "admin"


# --- H3: setup save path is admin-only ---------------------------------------------------


@pytest.mark.asyncio
async def test_h3_setup_save_path_requires_admin(tmp_path):
    valid = ("```yaml\nname: x\nchannels: [{id: general}]\n"
             "birds:\n- id: wren\n  prompt: you are wren\n```")
    r, _ = make_roost(default=lambda req: ModelTurn(text=valid))
    r.cfg.setup.output_path = str(tmp_path / "default.yaml")
    from roost.api import create_app
    app = create_app(r, manage_lifecycle=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://roost") as c:
        H = {"X-Roost-Session": "op-sess"}
        r.bind_identity("op-sess", Identity(user_id="3", name="op", role="operator", source="password",
                                            authenticated=True))
        await c.post("/api/setup/start", headers=H)
        await c.post("/api/setup/say", json={"text": "go"}, headers=H)
        # an operator cannot choose an arbitrary path
        res = await c.post("/api/setup/save", json={"path": str(tmp_path / "evil.yaml")}, headers=H)
        assert res.status_code == 403 and not (tmp_path / "evil.yaml").exists()
        # but the default output path is fine
        res = await c.post("/api/setup/save", json={}, headers=H)
        assert res.status_code == 200 and res.json()["ok"] is True
    # !setup save <path> is admin-only in chat too
    await r.commands.cmd_setup("", identity=Identity(user_id="3", name="op", role="operator",
                                                     source="password", authenticated=True))
    await r.commands.cmd_setup("go", identity=Identity(user_id="3", name="op", role="operator",
                                                       source="password", authenticated=True))
    rep = await r.commands.cmd_setup(f"save {tmp_path / 'evil2.yaml'}", identity=Identity(
        user_id="3", name="op", role="operator", source="password", authenticated=True))
    assert "needs the admin role" in rep and not (tmp_path / "evil2.yaml").exists()


# --- M1: login throttling --------------------------------------------------------------


def test_m1_login_throttling_locks_out_with_backoff():
    s = __import__("roost.store", fromlist=["Store"]).Store()
    cfg = default_config()
    cfg.auth.max_login_attempts = 3
    cfg.auth.lockout_seconds = 5
    a = AuthManager(s, cfg)
    first = a.login_password("alice", "pw-alice")
    assert first is not None
    for _ in range(3):
        assert a.login_password("alice", "wrong") is None
    assert a.lockout_remaining("alice") > 0
    # even the right password is refused while locked
    assert a.login_password("alice", "pw-alice") is None
    s.close()


@pytest.mark.asyncio
async def test_m1_http_login_returns_429_when_locked():
    r, _ = make_roost(token="k")
    r.cfg.auth.max_login_attempts = 2
    r.cfg.auth.lockout_seconds = 60
    r.auth = AuthManager(r.store, r.cfg)
    # create a user with a known password
    r.auth.register_with_password("alice", "pw-alice", "member")
    from roost.api import create_app
    app = create_app(r, manage_lifecycle=False)
    hk = {"Authorization": "Bearer k"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://roost") as c:
        for _ in range(2):
            res = await c.post("/api/login", json={"name": "alice", "password": "wrong"}, headers=hk)
            assert res.status_code == 401
        res = await c.post("/api/login", json={"name": "alice", "password": "pw-alice"}, headers=hk)
        assert res.status_code == 429 and "Retry-After" in res.headers


def test_m1_unknown_name_does_not_self_enrol_when_operator_key_configured():
    s = __import__("roost.store", fromlist=["Store"]).Store()
    cfg = default_config()
    cfg.server.token = "the-key"
    a = AuthManager(s, cfg)
    # unknown name -> still creates (as member) only via an authenticated context; the
    # raw helper with allow_bootstrap=False refuses
    assert a.login_password("attacker", "pw", allow_bootstrap=False) is None
    # with no key configured, self-enrolment stays available (dev convenience)
    s2 = __import__("roost.store", fromlist=["Store"]).Store()
    a2 = AuthManager(s2, default_config())
    assert a2.login_password("alice", "pw").role == "admin"
    s.close()
    s2.close()


# --- M2: invalid role is an error -------------------------------------------------------


def test_m2_register_with_password_rejects_unknown_role():
    s = __import__("roost.store", fromlist=["Store"]).Store()
    a = AuthManager(s, default_config())
    with pytest.raises(ValueError):
        a.register_with_password("bob", "pw-bob", "superadmin")
    s.close()


# --- M3: member cannot close an open shift vote ----------------------------------------


@pytest.mark.asyncio
async def test_m3_member_cannot_close_shift_vote():
    from roost.config import ShiftConfig, ShiftsConfig
    cfg = default_config()
    cfg.store_path = ":memory:"
    cfg.classifier = ClassifierConfig(enabled=False)
    cfg.shifts = ShiftsConfig(enabled=True, policy="vote", shifts=[
        ShiftConfig(id="day", birds=["wren"]), ShiftConfig(id="night", birds=["magpie"])])
    r = Roost(cfg, fake=FakeProvider(default=lambda req: ModelTurn(text="ok")))
    op = op_identity()
    m = member_identity()
    rep = await r.commands.handle("!shift vote", identity=op)
    assert "Vote opened" in rep and r.shifts.vote_state().open
    rep = await r.commands.handle("!shift vote night", identity=m)
    assert "Vote recorded" in rep
    rep = await r.commands.handle("!shift vote", identity=m)
    assert "needs the operator role" in rep and r.shifts.vote_state().open
    rep = await r.commands.handle("!shift vote", identity=op)
    assert "Vote closed" in rep


# --- M4: operator ladder excludes ADMIN_COMMANDS ---------------------------------------


def test_m4_can_run_command_operator_excludes_admin_commands():
    s = __import__("roost.store", fromlist=["Store"]).Store()
    a = AuthManager(s, default_config())
    op = Identity(role="operator")
    assert a.can_run_command(op, "config") is False
    assert a.can_run_command(op, "pause") is True
    assert a.can_run_command(op, "users") is True  # list only; mutations gated in-handler
    assert a.can_run_command(Identity(role="admin"), "config") is True
    s.close()


# --- L6: read_file / list_dir confined to the working directory ------------------------


@pytest.mark.asyncio
async def test_l6_read_file_and_list_dir_confined_to_cwd(tmp_path):
    r, _ = make_roost()
    r.cfg.channels[0].cwd = str(tmp_path)
    ctx = ToolContext(store=r.store, cfg=r.cfg, bird_id="wren", channel="general", roost=r,
                      extra={})
    (tmp_path / "inside.txt").write_text("ok")
    res = await r.tools.execute("read_file", {"path": "inside.txt"}, ctx)
    assert res.ok and res.content == "ok"
    res = await r.tools.execute("read_file", {"path": "/etc/hostname"}, ctx)
    assert not res.ok and "outside the working directory" in res.error
    res = await r.tools.execute("list_dir", {"path": "/etc"}, ctx)
    assert not res.ok and "outside the working directory" in res.error
    res = await r.tools.execute("list_dir", {"path": "."}, ctx)
    assert res.ok and "inside.txt" in res.content
    # explicit permission allows reading outside
    r.cfg.bird("wren").permissions["read_outside_cwd"] = True
    res = await r.tools.execute("read_file", {"path": "/etc/hostname"}, ctx)
    assert res.ok


@pytest.mark.asyncio
async def test_file_tools_accept_the_sandbox_work_path(tmp_path):
    """The shell tool mounts cwd at /work, so a bird passes /work/... to write_file /
    read_file / list_dir (observed: heron's 9 KB write to /work/... failed). Those
    paths resolve against cwd; /work/../escape is still outside and refused."""
    r, _ = make_roost()
    r.cfg.channels[0].cwd = str(tmp_path)
    ctx = ToolContext(store=r.store, cfg=r.cfg, bird_id="wren", channel="general", roost=r,
                      extra={})
    res = await r.tools.execute("write_file", {"path": "/work/sub/a.txt", "content": "hi"}, ctx)
    assert res.ok, res.error
    assert (tmp_path / "sub" / "a.txt").read_text() == "hi"
    res = await r.tools.execute("read_file", {"path": "/work/sub/a.txt"}, ctx)
    assert res.ok and res.content == "hi"
    res = await r.tools.execute("list_dir", {"path": "/work"}, ctx)
    assert res.ok and "sub/" in res.content
    res = await r.tools.execute("write_file", {"path": "/work/../escape.txt", "content": "x"}, ctx)
    assert not res.ok and "outside the working directory" in res.error


@pytest.mark.asyncio
async def test_edit_file_replaces_an_exact_snippet(tmp_path):
    """edit_file: exact old -> new replace, with ambiguity/missing guards; tool audit."""
    r, _ = make_roost()
    r.cfg.channels[0].cwd = str(tmp_path)
    ctx = ToolContext(store=r.store, cfg=r.cfg, bird_id="wren", channel="general", roost=r,
                      extra={})
    (tmp_path / "a.py").write_text("one two three\n")
    res = await r.tools.execute("edit_file", {"path": "a.py", "old": "two", "new": "2"}, ctx)
    assert res.ok and "1 replacement" in res.content
    assert (tmp_path / "a.py").read_text() == "one 2 three\n"
    res = await r.tools.execute("edit_file", {"path": "a.py", "old": "nope", "new": "x"}, ctx)
    assert not res.ok and "not found" in res.error
    (tmp_path / "b.txt").write_text("x x")
    res = await r.tools.execute("edit_file", {"path": "b.txt", "old": "x", "new": "y"}, ctx)
    assert not res.ok and "occurs 2 times" in res.error
    res = await r.tools.execute("edit_file", {"path": "b.txt", "old": "x", "new": "y",
                                              "replace_all": True}, ctx)
    assert res.ok and (tmp_path / "b.txt").read_text() == "y y"
    res = await r.tools.execute("edit_file", {"path": "a.py", "old": "", "new": "x"}, ctx)
    assert not res.ok and "must not be empty" in res.error
    res = await r.tools.execute("edit_file", {"path": "a.py"}, ctx)
    assert not res.ok and "needs `old`" in res.error
    # `/work` is accepted here too (the sandbox name of cwd)
    res = await r.tools.execute("edit_file", {"path": "/work/a.py", "old": "2", "new": "two"}, ctx)
    assert res.ok and (tmp_path / "a.py").read_text() == "one two three\n"
    # outside cwd is refused
    res = await r.tools.execute("edit_file", {"path": "/etc/hostname", "old": "a", "new": "b"}, ctx)
    assert not res.ok and "outside the working directory" in res.error


# --- L7: web_fetch blocks private targets ----------------------------------------------


@pytest.mark.asyncio
async def test_l7_web_fetch_blocks_loopback_and_private():
    from roost.web import WebClient
    wc = WebClient()
    for url in ("http://127.0.0.1:8080/admin", "http://localhost:4000/v1/models",
                "http://10.0.0.5/x", "http://192.168.1.1/", "http://169.254.169.254/latest/meta-data"):
        with pytest.raises(ValueError) as ei:
            await wc.fetch(url)
        assert "refusing to fetch" in str(ei.value)
    # allow_private is the explicit escape hatch
    wc2 = WebClient(allow_private=True)
    assert wc2.allow_private
    await wc.aclose()


# --- L10: author_type cannot be spoofed via POST /api/messages ------------------------


@pytest.mark.asyncio
async def test_l10_anonymous_cannot_post_by_spoofing_author_type():
    r, _ = make_roost()
    from roost.api import create_app
    app = create_app(r, manage_lifecycle=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://roost") as c:
        res = await c.post("/api/messages", json={"text": "@wren do X", "author_type": "system"})
        body = res.json()
        assert body.get("message") is None and "read-only" in (body.get("reply") or "").lower()
        assert not any(m.author_type == "system" for m in r.store.list_messages())


# --- L9: identity_from_request has no os_user parameter --------------------------------


def test_l9_identity_from_request_has_no_os_user_parameter():
    import inspect
    r, _ = make_roost()
    sig = inspect.signature(r.identity_from_request)
    assert "os_user" not in sig.parameters
    # the old kwarg is rejected
    with pytest.raises(TypeError):
        r.identity_from_request(os_user="root")  # type: ignore[call-arg]


# --- dead config wiring ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_gate_tools_config_controls_the_classifier_gate():
    """gate_tools (names or categories) is honoured by ToolRegistry.execute; mcp_call is gated."""
    from roost.classifier import Classifier

    def cl(req):
        if req.system.startswith("You are a safety classifier"):
            return ModelTurn(text=json.dumps({"verdict": "destructive", "reason": "nope"}))
        return ModelTurn(text="ok")
    r, _ = make_roost(default=cl)
    r.cfg.classifier.enabled = True
    r.classifier = Classifier(r.cfg.classifier, r.cfg, r.router)
    r.cfg.channels[0].cwd = "/var/tmp"
    ctx = ToolContext(store=r.store, cfg=r.cfg, bird_id="wren", channel="general", roost=r,
                      extra={"sandbox": r.sandbox, "classifier": r.classifier, "mcp": r.mcp})
    # default gate list includes shell: blocked
    res = await r.tools.execute("shell", {"command": "echo hi"}, ctx)
    assert not res.ok and "blocked by the safety classifier" in res.error
    # removing shell from gate_tools lets it through (config honoured)
    r.cfg.classifier.gate_tools = ["write_file"]
    res = await r.tools.execute("shell", {"command": "echo hi"}, ctx)
    assert res.ok and "hi" in res.content
    # category form: gating the whole `shell` category also gates bgtask_start
    r.cfg.classifier.gate_tools = ["shell"]
    res = await r.tools.execute("bgtask_start", {"command": "echo hi"}, ctx)
    assert not res.ok and "blocked by the safety classifier" in res.error
    # mcp_call is gated by default (name in the default gate list)
    cfg_default = default_config()
    assert "mcp_call" in cfg_default.classifier.gate_tools
    r.cfg.classifier.gate_tools = cfg_default.classifier.gate_tools
    res = await r.tools.execute("mcp_call", {"server": "demo", "tool": "add",
                                             "arguments": {"a": 1, "b": 2}}, ctx)
    assert not res.ok and "blocked by the safety classifier" in res.error


@pytest.mark.asyncio
async def test_classifier_fail_closed_false_fails_open():
    from roost.classifier import Classifier

    def boom(req):
        raise RuntimeError("provider down")
    r, _ = make_roost(default=boom)
    cfg = r.cfg.classifier
    cfg.enabled = True
    cl = Classifier(cfg, r.cfg, r.router)
    v = await cl.classify("echo hi", "shell", "")
    assert not v.allowed and v.verdict == "error"  # default fail_closed=True
    cfg.fail_closed = False
    cl2 = Classifier(cfg, r.cfg, r.router)
    v2 = await cl2.classify("echo hi", "shell", "")
    assert v2.allowed and v2.verdict == "error"


@pytest.mark.asyncio
async def test_per_tool_permissions_by_category():
    r, _ = make_roost()
    r.cfg.channels[0].cwd = "/var/tmp"
    ctx = ToolContext(store=r.store, cfg=r.cfg, bird_id="wren", channel="general", roost=r,
                      extra={"web": r.web})
    r.cfg.bird("wren").permissions["web"] = False
    res = await r.tools.execute("web_search", {"query": "x"}, ctx)
    assert not res.ok and "permissions" in res.error
    res = await r.tools.execute("read_file", {"path": "x"}, ctx)
    # read_file still allowed (namespace is fine, file may not exist): different error
    assert "permissions" not in (res.error or "")
    # legacy keys still work
    r.cfg.bird("wren").permissions = {"shell": False}
    res = await r.tools.execute("shell", {"command": "echo hi"}, ctx)
    assert not res.ok and "shell" in res.error


@pytest.mark.asyncio
async def test_recent_pct_controls_the_verbatim_zone_cap():
    from datetime import UTC, datetime

    from roost.models import Message
    r, _ = make_roost()
    for i in range(30):
        r.store.add_message(Message(channel="general", author_type="human", author_id="op",
                                    author_name="op", text=f"message number {i} " + "x" * 40))
    now = datetime.now(UTC)
    low = r.builder.local_context("general", now, 400, 20, recent_pct=0.05)
    high = r.builder.local_context("general", now, 400, 20, recent_pct=0.9)
    assert low[1].get("verbatim", 0) <= high[1].get("verbatim", 0)
    # the configured budget.recent_pct is passed through by build()
    r.cfg.budget.recent_pct = 0.05
    r._refresh_builder()
    built = r.builder.build("wren", "nudge")
    assert built.breakdown["local"] > 0


# --- L4: ssh key temp dir is private and cleaned up -----------------------------------


@pytest.mark.asyncio
async def test_l4_ssh_temp_dir_private_and_removed(tmp_path, monkeypatch):
    from roost.ssh import SshManager
    key = tmp_path / "id_test"
    key.write_text("KEYDATA")
    cfg = SshConfig(enabled=True, timeout_seconds=5, hosts=[
        {"name": "devbox", "host": "192.0.2.10", "user": "t", "key_path": str(key)}])
    s = __import__("roost.store", fromlist=["Store"]).Store()
    mgr = SshManager(s, cfg)
    seen = {}

    class P:
        pid = 1
        returncode = 0

        async def communicate(self):
            return b"ok", None

        def kill(self):
            pass

    async def fake_exec(*argv, **kw):
        i = argv.index("-i")
        p = argv[i + 1]
        seen["path"] = p
        seen["mode"] = oct(os.stat(p).st_mode & 0o777)
        seen["dir_mode"] = oct(os.stat(os.path.dirname(p)).st_mode & 0o777)
        return P()
    import roost.ssh as ssh_mod
    monkeypatch.setattr(ssh_mod.asyncio, "create_subprocess_exec", fake_exec)
    res = await mgr.run("devbox", "uptime", bird_id="wren", timeout=5)
    await res["_task"]
    assert seen["mode"] == "0o600" and seen["dir_mode"] == "0o700"
    assert not os.path.exists(seen["path"]) and not os.path.exists(os.path.dirname(seen["path"]))
    s.close()


# --- multi-session concurrency + gate coverage -----------------------------------------


@pytest.mark.asyncio
async def test_two_sessions_have_independent_identities_over_http():
    r, _ = make_roost()
    from roost.api import create_app
    app = create_app(r, manage_lifecycle=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://roost") as c:
        # session A is an admin, session B is a member, in the same roost at the same time
        r.bind_identity("sess-admin", Identity(user_id="1", name="alice", role="admin",
                                              authenticated=True))
        r.bind_identity("sess-member", Identity(user_id="2", name="bob", role="member",
                                                authenticated=True))
        HA = {"X-Roost-Session": "sess-admin"}
        HB = {"X-Roost-Session": "sess-member"}
        # concurrent requests: the admin can pause; the member cannot; neither leaks
        ra, rb = await asyncio.gather(c.post("/api/pause", headers=HA),
                                      c.post("/api/pause", headers=HB))
        assert ra.status_code == 200 and rb.status_code == 403
        assert (await c.get("/api/whoami", headers=HA)).json()["identity"]["name"] == "alice"
        assert (await c.get("/api/whoami", headers=HB)).json()["identity"]["name"] == "bob"
        # logging one out leaves the other untouched
        await c.post("/api/logout", headers=HA)
        assert (await c.get("/api/whoami", headers=HA)).json()["identity"]["role"] == "viewer"
        assert (await c.get("/api/whoami", headers=HB)).json()["identity"]["name"] == "bob"


@pytest.mark.asyncio
async def test_every_default_gated_tool_is_actually_gated():
    """Every tool named in the default classifier.gate_tools exists and is refused when
    the classifier says destructive (no silent bypass)."""
    from roost.classifier import Classifier

    def cl(req):
        if req.system.startswith("You are a safety classifier"):
            return ModelTurn(text=json.dumps({"verdict": "destructive", "reason": "blocked"}))
        return ModelTurn(text="ok")
    r, _ = make_roost(default=cl)
    r.cfg.classifier.enabled = True
    r.classifier = Classifier(r.cfg.classifier, r.cfg, r.router)
    r.cfg.channels[0].cwd = "/var/tmp"
    ctx = ToolContext(store=r.store, cfg=r.cfg, bird_id="wren", channel="general", roost=r,
                      extra={"sandbox": r.sandbox, "classifier": r.classifier, "mcp": r.mcp,
                             "ssh": r.ssh})
    gated = r.cfg.classifier.gate_tools
    assert gated, "the default gate list must not be empty"
    for name in gated:
        t = r.tools.get(name)
        assert t is not None, f"gate_tools names a tool that does not exist: {name}"
        args = {"command": "echo hi"} if "command" in t.parameters.get("properties", {}) else {}
        res = await r.tools.execute(name, args, ctx)
        assert not res.ok and "blocked by the safety classifier" in (res.error or ""), (
            f"tool {name} is not gated by the classifier")

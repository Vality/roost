"""Identity & permissions tests: password hashing, login, roles, gates, ACP OS user."""

from __future__ import annotations

import asyncio
import os

import httpx
import pytest

from roost.auth import (
    ANONYMOUS,
    AuthManager,
    Identity,
    hash_password,
    verify_password,
)
from roost.config import ClassifierConfig, default_config
from roost.core import Roost
from roost.models import ModelTurn
from roost.providers import FakeProvider
from roost.store import Store


def make_roost():
    cfg = default_config()
    cfg.store_path = ":memory:"
    cfg.classifier = ClassifierConfig(enabled=False)
    cfg.run.default_interval_seconds = 3600
    for b in cfg.birds:
        b.nudge = {}
    return Roost(cfg, fake=FakeProvider(default=lambda req: ModelTurn(text="ok")))


def admin():
    return Identity(user_id="op", name="operator", role="admin", source="key", authenticated=True)


# --- password hashing ------------------------------------------------------------------


def test_hash_password_salted_and_verifies():
    h1 = hash_password("correct horse battery staple")
    h2 = hash_password("correct horse battery staple")
    assert h1 != h2  # random salt
    assert h1.startswith("scrypt$") and "correct" not in h1
    assert verify_password("correct horse battery staple", h1)
    assert not verify_password("wrong password", h1)
    assert not verify_password("", h1)
    assert not verify_password("x", "garbage")
    assert not verify_password("x", "md5$abc$def")
    with pytest.raises(ValueError):
        hash_password("")


def test_password_never_stored_in_plaintext():
    s = Store()
    cfg = default_config()
    a = AuthManager(s, cfg)
    ident = a.login_password("alice", "hunter2-secret")
    assert ident is not None and ident.role == "admin"  # first login bootstraps admin
    row = a.get_user("alice")
    assert row["password_hash"].startswith("scrypt$")
    assert "hunter2-secret" not in str(row)
    # no row anywhere in the DB should contain the plaintext (search every text column)
    for table in ("users", "events", "kv"):
        for r in s._query(f"SELECT * FROM {table}"):
            assert "hunter2-secret" not in str(dict(r))
    s.close()


# --- login / roles ---------------------------------------------------------------------


def test_login_enrols_first_admin_then_members_and_checks_hash():
    s = Store()
    a = AuthManager(s, default_config())
    assert a.list_users() == []
    first = a.login_password("alice", "pw-alice")
    assert first.role == "admin" and first.name == "alice" and first.authenticated
    second = a.login_password("bob", "pw-bob")
    assert second.role == "member"
    assert a.login_password("alice", "wrong") is None
    again = a.login_password("alice", "pw-alice")
    assert again.role == "admin" and again.user_id == first.user_id
    # the password is not on the identity object
    assert "pw-alice" not in str(again.to_dict())
    # admin can change roles; add a new user with a password
    assert a.set_role("bob", "operator") and a.get_user("bob")["role"] == "operator"
    with pytest.raises(ValueError):
        a.set_role("bob", "wizard")
    created = a.register_with_password("carol", "pw-carol", "member")
    assert created.role == "member" and a.login_password("carol", "pw-carol").role == "member"
    # list_users never exposes the hash
    assert all("password_hash" not in u for u in a.list_users())
    s.close()


def test_operator_key_and_os_user_identity():
    s = Store()
    cfg = default_config()
    cfg.server.token = "sekret-key"
    cfg.auth.os_users = {"vality": "admin"}
    a = AuthManager(s, cfg)
    by_key = a.check_key("sekret-key")
    assert by_key is not None and by_key.role == "admin" and by_key.source == "key"
    assert a.check_key("wrong") is None
    assert a.check_key(None) is None
    os_ident = a.login_os_user("vality")
    assert os_ident.role == "admin" and os_ident.source == "os"
    other = a.login_os_user("someoneelse")
    assert other.role == "member" and other.source == "os"
    s.close()


def test_identity_capabilities():
    v = Identity(role="viewer")
    m = Identity(role="member")
    o = Identity(role="operator")
    a = Identity(role="admin")
    assert not v.can("post") and v.can("view")
    assert m.can("post") and m.can("command") and not m.can("control") and not m.can("approve")
    assert o.can("control") and o.can("approve") and not o.can("admin")
    assert a.can("admin") and a.can("control")
    assert ANONYMOUS.role == "viewer" and not ANONYMOUS.authenticated


def test_command_permission_ladder():
    s = Store()
    a = AuthManager(s, default_config())
    v = Identity(role="viewer")
    m = Identity(role="member")
    o = Identity(role="operator")
    ad = Identity(role="admin")
    # viewer: read-only commands only
    assert a.can_run_command(v, "help") and a.can_run_command(v, "whoami")
    assert not a.can_run_command(v, "pause") and not a.can_run_command(v, "task")
    # member: can use task, summary, login; not pause/mission/mode
    assert a.can_run_command(m, "task") and a.can_run_command(m, "tasks")
    assert not a.can_run_command(m, "task_list")  # not a command: the bird tool is task_list
    assert a.can_run_command(m, "login") and a.can_run_command(m, "status")
    assert not a.can_run_command(m, "pause") and not a.can_run_command(m, "mission")
    assert not a.can_run_command(m, "mode")
    # operator: control commands, but not user administration
    assert a.can_run_command(o, "pause") and a.can_run_command(o, "mission")
    assert a.can_run_command(o, "mode") and a.can_run_command(o, "trigger")
    # operators may list users (mutations are gated to admin inside cmd_users)
    assert a.can_run_command(o, "users")
    # viewers may login/logout (the way they stop being read-only)
    assert a.can_run_command(v, "login") and a.can_run_command(v, "logout")
    # admin: everything
    for cmd in ("pause", "mission", "mode", "users", "config", "task", "help"):
        assert a.can_run_command(ad, cmd)
    s.close()


# --- integration: chat commands and HTTP -----------------------------------------------


@pytest.mark.asyncio
async def test_anonymous_is_read_only_and_login_unlocks():
    r = make_roost()
    # anonymous cannot post
    out = await r.post_message("hello room")
    assert out["message"] is None and "read-only" in out["reply"].lower()
    # anonymous cannot run control commands
    rep = await r.commands.handle("!pause")
    assert "needs the operator role" in rep and "anonymous" in rep
    assert not r.is_paused_all()
    # a viewer can still read / run help
    rep = await r.commands.handle("!help")
    assert "!pause" in rep
    # login with a session key: first login becomes admin and the session is bound
    rep = await r.commands.handle("!login alice pw-alice", identity=ANONYMOUS, session_key="sess-1")
    assert "Signed in as `alice` (admin)" in rep
    assert "pw-alice" not in rep
    bound = r.identity_for("sess-1")
    assert bound.name == "alice" and bound.role == "admin" and bound.authenticated
    # the session can now post and control
    out = await r.post_message("@wren hello", session_key="sess-1")
    assert out["message"] is not None
    rep = await r.commands.handle("!mission ship it", identity=bound)
    assert "Mission set" in rep and r.cfg.mission == "ship it"
    # logout returns the session to read-only
    rep = await r.commands.handle("!logout", identity=bound, session_key="sess-1")
    assert r.identity_for("sess-1").role == "viewer"
    # wrong password fails and leaves the session anonymous
    rep = await r.commands.handle("!login alice nope", identity=ANONYMOUS, session_key="sess-2")
    assert "Login failed" in rep and r.identity_for("sess-2").role == "viewer"


@pytest.mark.asyncio
async def test_second_user_is_member_and_limited():
    r = make_roost()
    await r.commands.handle("!login alice pw-alice", identity=ANONYMOUS, session_key="s1")
    bob = await r.commands.handle("!login bob pw-bob", identity=ANONYMOUS, session_key="s2")
    assert "member" in bob
    bent = r.identity_for("s2")
    # member can add tasks (board), but cannot pause or set the mission
    rep = await r.commands.handle("!task add Bob's task", identity=bent)
    assert "Added task #1" in rep
    rep = await r.commands.handle("!pause", identity=bent)
    assert "needs the operator role" in rep and not r.is_paused_all()
    rep = await r.commands.handle("!mission nope", identity=bent)
    assert "needs the operator role" in rep
    # member can post and mention
    out = await r.post_message("@wren hi from bob", identity=bent)
    assert out["message"]["author_name"] == "bob"


@pytest.mark.asyncio
async def test_http_login_session_and_role_gates():
    r = make_roost()
    from roost.api import create_app
    app = create_app(r, manage_lifecycle=False)
    base = "http://roost"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=base) as c:
        # anonymous: can read, cannot post or control
        assert (await c.get("/api/roost")).status_code == 200
        assert (await c.get("/api/whoami")).json()["identity"]["role"] == "viewer"
        r1 = await c.post("/api/messages", json={"text": "anon post"})
        assert r1.status_code == 200 and "read-only" in r1.json()["reply"].lower()
        assert (await c.post("/api/pause")).status_code == 403
        assert (await c.post("/api/tasks", json={"title": "x"})).status_code == 403
        # login -> session id; password is not echoed back
        login = await c.post("/api/login", json={"name": "alice", "password": "pw-alice"})
        assert login.status_code == 200
        body = login.json()
        assert body["identity"]["role"] == "admin" and "pw-alice" not in str(body)
        sid = body["session"]
        H = {"X-Roost-Session": sid}
        # with the session: can post, control, add a task
        out = await c.post("/api/messages", json={"text": "@wren hello"}, headers=H)
        assert out.status_code == 200 and out.json()["message"] is not None
        assert (await c.post("/api/pause", headers=H)).status_code == 200
        await c.post("/api/resume", headers=H)
        assert (await c.post("/api/tasks", json={"title": "alice task"}, headers=H)).status_code == 200
        # wrong login
        bad = await c.post("/api/login", json={"name": "alice", "password": "nope"})
        assert bad.status_code == 401
        # second user is a member: can add tasks, cannot pause
        b = (await c.post("/api/login", json={"name": "bob", "password": "pw-bob"})).json()
        HB = {"X-Roost-Session": b["session"]}
        assert b["identity"]["role"] == "member"
        assert (await c.post("/api/tasks", json={"title": "bob task"}, headers=HB)).status_code == 200
        assert (await c.post("/api/pause", headers=HB)).status_code == 403
        # logout drops the session
        await c.post("/api/logout", headers=H)
        assert (await c.post("/api/pause", headers=H)).status_code == 403
        # operator key still works as admin (no token configured here -> key env not set)
    # with a configured token, anonymous gets 401 and the key gets admin
    r2 = make_roost()
    r2.cfg.server.token = "the-key"
    app2 = create_app(r2, manage_lifecycle=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app2), base_url=base) as c:
        assert (await c.get("/api/roost")).status_code == 401
        hk = {"Authorization": "Bearer the-key"}
        assert (await c.get("/api/whoami", headers=hk)).json()["identity"]["role"] == "admin"
        assert (await c.post("/api/pause", headers=hk)).status_code == 200


@pytest.mark.asyncio
async def test_http_login_via_command_endpoint_binds_session():
    r = make_roost()
    from roost.api import create_app
    app = create_app(r, manage_lifecycle=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://roost") as c:
        H = {"X-Roost-Session": "cmd-sess"}
        rep = (await c.post("/api/command", json={"text": "!login dave pw-dave"}, headers=H)).json()
        assert "Signed in as `dave`" in rep["reply"]
        assert r.identity_for("cmd-sess").name == "dave"
        me = (await c.get("/api/whoami", headers=H)).json()["identity"]
        assert me["name"] == "dave" and me["role"] == "admin"
        # a second user via !login over HTTP is a member
        H2 = {"X-Roost-Session": "cmd-sess-2"}
        rep2 = (await c.post("/api/command", json={"text": "!login erin pw-erin"}, headers=H2)).json()
        assert "member" in rep2["reply"]


@pytest.mark.asyncio
async def test_acp_unix_socket_identifies_by_os_user(tmp_path):
    """The OS user connecting to the ACP unix socket becomes the identity (SO_PEERCRED)."""

    from roost.acp_agent import run_acp_unix_socket
    r = make_roost()
    # make the local account a known role so the OS identity is unambiguous
    import pwd
    uname = pwd.getpwuid(os.getuid()).pw_name
    r.cfg.auth.os_users = {uname: "admin"}
    r.auth = AuthManager(r.store, r.cfg)
    sock_path = str(tmp_path / "acp.sock")
    task = asyncio.create_task(run_acp_unix_socket(r, sock_path))
    for _ in range(50):
        if os.path.exists(sock_path):
            break
        await asyncio.sleep(0.05)
    assert os.path.exists(sock_path)

    chunks: list[str] = []

    class MyClient:
        def on_connect(self, conn):
            self.conn = conn

        async def request_permission(self, *a, **k):
            from acp.schema import RequestPermissionResponse
            return RequestPermissionResponse(outcome={"outcome": "cancelled"})

        async def session_update(self, session_id=None, update=None, **kwargs):
            if getattr(update, "session_update", None) == "agent_message_chunk":
                c = getattr(update, "content", None)
                if c is not None and getattr(c, "text", None):
                    chunks.append(c.text)

    reader, writer = await asyncio.open_unix_connection(sock_path)
    from acp import ClientSideConnection
    client = MyClient()
    conn = ClientSideConnection(client, writer, reader)
    try:
        init = await asyncio.wait_for(conn.initialize(protocol_version=1), timeout=10)
        assert init.protocol_version == 1
        sess = await asyncio.wait_for(conn.new_session(cwd="/var/tmp", mcp_servers=[]), timeout=10)
        # `!whoami` should report the OS-derived admin identity
        await asyncio.wait_for(conn.prompt(session_id=sess.session_id,
                                           prompt=[{"type": "text", "text": "!whoami"}]), timeout=20)
        await asyncio.sleep(0.3)
        assert any(uname in c and "admin" in c for c in chunks), chunks
        # and the OS admin can control the roost over ACP
        chunks.clear()
        await asyncio.wait_for(conn.prompt(session_id=sess.session_id,
                                           prompt=[{"type": "text", "text": "!pause"}]), timeout=20)
        await asyncio.sleep(0.3)
        assert r.is_paused_all(), "the OS admin should be able to pause over ACP"
    finally:
        try:
            await conn.close()
        except Exception:
            pass
        try:
            writer.close()
        except Exception:
            pass
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass


@pytest.mark.asyncio
async def test_acp_initialize_meta_key_grants_admin():
    from roost.acp_agent import RoostAcpAgent
    r = make_roost()
    r.cfg.server.token = "acp-key"
    agent = RoostAcpAgent(r)
    resp = await agent.initialize(protocol_version=1, meta={"key": "acp-key"})
    assert resp.protocol_version == 1
    assert agent._client_identity.role == "admin"
    # a wrong key or no meta leaves the client a viewer
    agent2 = RoostAcpAgent(r)
    await agent2.initialize(protocol_version=1, meta={"key": "wrong"})
    assert agent2._client_identity.role == "viewer"
    agent3 = RoostAcpAgent(r)
    await agent3.initialize(protocol_version=1)
    assert agent3._client_identity.role == "viewer"


@pytest.mark.asyncio
async def test_login_password_never_reaches_the_event_log():
    """The password must not be stored anywhere: not in the feed, not in events, not in kv."""
    from roost.auth import ANONYMOUS
    from roost.config import ClassifierConfig, default_config
    from roost.core import Roost
    from roost.providers import FakeProvider
    cfg = default_config()
    cfg.store_path = ":memory:"
    cfg.classifier = ClassifierConfig(enabled=False)
    r = Roost(cfg, fake=FakeProvider(default=lambda req: None))
    secret = "sup3r-secret-passphrase-xyz"
    rep = await r.commands.handle(f"!login alice {secret}", identity=ANONYMOUS)
    assert "Signed in as `alice`" in rep
    # create a user via !users add as admin too
    await r.commands.handle(f"!users add bob member {secret}-bob", identity=r.auth.login_password("alice", secret))
    # search the whole sqlite database for the secret
    dump = "\n".join(r.store._conn.iterdump())
    assert secret not in dump, "the password leaked into the store"
    # the redacted rest is what got logged
    evs = [e for e in r.store.list_events(limit=50) if e.get("kind") == "command"]
    assert any(e.get("data", {}).get("rest") == "[redacted]" for e in evs)


# --- conftest ambient-env pin -----------------------------------------------------------

_OPERATOR_KEY_ENV_VARS = ("ROOST_TOKEN", "ROOST_OPERATOR_KEY", "ROOST_BOOTSTRAP_SECRET")


def test_conftest_clears_ambient_operator_key_env_vars():
    """Pin tests/conftest.py's autouse fixture that clears the operator-key env vars.

    The roost exports ROOST_TOKEN into every bird's shell, and ServerConfig.resolved_token()
    falls back to it, so without the conftest fixture the login/enrolment tests take the
    "operator key configured" path and fail. This asserts the fixture ran (all three vars
    absent inside a test) and is non-vacuous even in a clean shell: a nested pytest is
    spawned with all three vars set in its environment, and the child test must still see
    them absent. Deleting the conftest fixture makes the child assertion fail.
    """
    import subprocess
    import sys
    from pathlib import Path

    for var in _OPERATOR_KEY_ENV_VARS:
        assert var not in os.environ, f"{var} leaked into the test process (conftest fixture missing?)"

    tests_dir = Path(__file__).resolve().parent
    # The child must live beside tests/conftest.py: pytest discovers conftest.py by walking
    # up from the test file's directory, so a file in tmp_path would never see the fixture.
    child = tests_dir / f"_child_env_pin_{os.getpid()}.py"
    child.write_text(
        "import os\n"
        "def test_child_sees_cleared_env():\n"
        f"    for var in {_OPERATOR_KEY_ENV_VARS!r}:\n"
        "        assert var not in os.environ, f'{var} not cleared by conftest'\n"
    )
    env = dict(os.environ)
    for var in _OPERATOR_KEY_ENV_VARS:
        env[var] = "polluted-value"
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-o", "addopts=", str(child)],
            capture_output=True, text=True, env=env, cwd=str(tests_dir.parent),
        )
    finally:
        child.unlink(missing_ok=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr

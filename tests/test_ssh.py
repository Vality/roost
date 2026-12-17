"""SSH borrow tests: request/approve/deny, windows, async run, tools, commands, HTTP."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from roost.auth import Identity
from roost.config import ClassifierConfig, SshConfig, default_config
from roost.core import Roost
from roost.models import ModelTurn, ToolCall
from roost.providers import FakeProvider
from roost.ssh import SshManager
from roost.store import Store
from roost.tools import ToolContext


def make_ssh_cfg(tmp_path, key_path=None):
    return SshConfig(enabled=True, timeout_seconds=10, default_approval_seconds=600, hosts=[
        {"name": "devbox", "host": "192.0.2.10", "user": "vality", "port": 22,
         "key_path": key_path, "description": "the operator's workstation"},
        {"name": "pi", "host": "192.0.2.20", "user": "pi", "description": "a raspberry pi"},
    ])


def make_roost(tmp_path, key_path=None, **kw):
    cfg = default_config()
    cfg.store_path = ":memory:"
    cfg.classifier = ClassifierConfig(enabled=False)
    cfg.ssh = make_ssh_cfg(tmp_path, key_path)
    cfg.run.default_interval_seconds = 3600
    for b in cfg.birds:
        b.nudge = {}
    fake = FakeProvider(default=lambda req: ModelTurn(text="ok"))
    return Roost(cfg, fake=fake), fake


def admin():
    return Identity(user_id="op", name="operator", role="admin", source="key", authenticated=True)


def member():
    return Identity(user_id="2", name="bob", role="member", source="password", authenticated=True)


# --- approvals -------------------------------------------------------------------------


def test_request_approve_deny_and_window(tmp_path):
    mgr = SshManager(Store(), make_ssh_cfg(tmp_path))
    assert mgr.enabled and set(mgr.hosts) == {"devbox", "pi"}
    req = mgr.request("devbox", "uptime", "wren")
    assert req.status == "pending" and req.id
    assert [r.id for r in mgr.list_pending()] == [req.id]
    # deny
    d = mgr.deny(req.id, by="operator", reason="not now")
    assert d.status == "denied" and d.reason == "not now"
    assert mgr.list_pending() == []
    # approve one-off
    req2 = mgr.request("pi", "hostname", "sparrow")
    a = mgr.approve(req2.id, by="operator", seconds=0)
    assert a.status == "approved" and a.seconds == 0 and a.expires_at is None
    assert not mgr.window_active("pi")  # one-off does not open a window
    # approve with a window
    req3 = mgr.request("devbox", "ls", "wren")
    a3 = mgr.approve(req3.id, by="operator", seconds=600)
    assert a3.seconds == 600 and a3.expires_at
    assert mgr.window_active("devbox") and mgr.window_remaining("devbox") > 0
    assert not mgr.window_active("pi")
    # unknown host
    with pytest.raises(KeyError):
        mgr.request("nope", "ls", "wren")
    # approving a non-pending request returns None
    assert mgr.approve(req3.id, by="operator", seconds=10) is None


@pytest.mark.asyncio
async def test_tool_ssh_run_needs_approval_then_creates_request(tmp_path):
    r, fake = make_roost(tmp_path)
    ctx = ToolContext(store=r.store, cfg=r.cfg, bird_id="wren", channel="general", roost=r,
                      extra={"ssh": r.ssh})
    res = await r.tools.execute("ssh_run", {"host": "devbox", "command": "uptime"}, ctx)
    assert res.ok and res.data.get("pending") is True
    pending = r.ssh.list_pending()
    assert len(pending) == 1 and pending[0].command == "uptime" and pending[0].bird_id == "wren"
    # a system message asking the operator for approval was posted
    assert any(m.author_type == "system" and "SSH approval requested" in m.text
               for m in r.store.list_messages())
    # unknown host
    bad = await r.tools.execute("ssh_run", {"host": "nope", "command": "ls"}, ctx)
    assert not bad.ok and "unknown host" in bad.error


@pytest.mark.asyncio
async def test_disabled_ssh_tools_refuse(tmp_path):
    r, _ = make_roost(tmp_path)
    r.ssh.cfg.enabled = False
    ctx = ToolContext(store=r.store, cfg=r.cfg, bird_id="wren", channel="general", roost=r,
                      extra={"ssh": r.ssh})
    res = await r.tools.execute("ssh_run", {"host": "devbox", "command": "uptime"}, ctx)
    assert not res.ok and "not enabled" in res.error
    res = await r.tools.execute("ssh_hosts", {}, ctx)
    assert res.ok and "No SSH hosts" in res.content


# --- command building + the async runner (ssh binary faked) ----------------------------


def test_build_ssh_command_uses_key_only_when_given(tmp_path):
    mgr = SshManager(Store(), make_ssh_cfg(tmp_path))
    h = mgr.hosts["devbox"]
    argv = mgr.build_ssh_command(h, "uptime", None)
    assert argv[0] == "ssh" and "vality@192.0.2.10" in argv and argv[-1] == "uptime"
    assert "-i" not in argv and "BatchMode=yes" in argv
    argv2 = mgr.build_ssh_command(h, "uptime", "/tmp/k")
    assert "-i" in argv2 and argv2[argv2.index("-i") + 1] == "/tmp/k"
    assert "IdentitiesOnly=yes" in argv2


@pytest.mark.asyncio
async def test_ssh_run_async_uses_borrowed_key_copy_and_cleans_up(tmp_path, monkeypatch):
    """The key is copied to a private temp file for ssh and removed afterwards; the
    command runs detached and its output lands in background_tasks."""
    key = tmp_path / "id_ed25519"
    key.write_text("SECRET-KEY-MATERIAL")
    r, _ = make_roost(tmp_path, key_path=str(key))
    seen = {}

    class FakeProc:
        pid = 4242

        async def communicate(self):
            return b"uptime output\n", None

        returncode = 0

        def kill(self):
            pass

    async def fake_exec(*argv, **kw):
        seen["argv"] = argv
        # the -i argument points at a temp copy, not the original key
        i = argv.index("-i")
        copy_path = argv[i + 1]
        seen["copy_path"] = copy_path
        seen["copy_mode"] = oct(__import__("os").stat(copy_path).st_mode & 0o777)
        seen["copy_content"] = open(copy_path).read()
        return FakeProc()

    import roost.ssh as ssh_mod
    monkeypatch.setattr(ssh_mod.asyncio, "create_subprocess_exec", fake_exec)
    res = await r.ssh.run("devbox", "uptime", bird_id="wren", timeout=7)
    await res["_task"]
    assert res["ok"] and res["task_id"]
    assert seen["copy_path"] != str(key)
    assert seen["copy_content"] == "SECRET-KEY-MATERIAL"
    assert seen["copy_mode"] == "0o600"
    # temp copy cleaned up
    import os
    assert not os.path.exists(seen["copy_path"])
    # the background task row has the output
    tasks = r.store.list_bgtasks("wren")
    assert tasks and tasks[0].status == "done" and "uptime output" in (tasks[0].output_tail or "")
    assert "devbox" in tasks[0].command


@pytest.mark.asyncio
async def test_ssh_run_times_out(tmp_path, monkeypatch):
    r, _ = make_roost(tmp_path)

    class SlowProc:
        pid = 1
        returncode = None

        def __init__(self):
            self.done = asyncio.Event()

        async def communicate(self):
            await self.done.wait()
            return b"partial", None

        def kill(self):
            self.returncode = -9
            self.done.set()

    async def fake_exec(*argv, **kw):
        return SlowProc()

    import roost.ssh as ssh_mod
    monkeypatch.setattr(ssh_mod.asyncio, "create_subprocess_exec", fake_exec)
    res = await r.ssh.run("devbox", "sleep 999", bird_id="wren", timeout=0.2)  # type: ignore[arg-type]
    await res["_task"]
    tasks = r.store.list_bgtasks("wren")
    assert tasks[0].status == "failed" and "timed out" in (tasks[0].output_tail or "")


# --- commands + tool integration --------------------------------------------------------


@pytest.mark.asyncio
async def test_ssh_commands_and_permissions(tmp_path):
    r, fake = make_roost(tmp_path)
    op = admin()
    rep = await r.commands.handle("!ssh", identity=op)
    assert "Pending" not in rep or "No pending" in rep
    assert "devbox" in rep
    # a bird asks
    ctx = ToolContext(store=r.store, cfg=r.cfg, bird_id="wren", channel="general", roost=r,
                      extra={"ssh": r.ssh})
    await r.tools.execute("ssh_run", {"host": "devbox", "command": "uptime"}, ctx)
    rid = r.ssh.list_pending()[0].id
    # member cannot approve
    rep = await r.commands.handle(f"!ssh approve {rid}", identity=member())
    assert "needs the operator role" in rep
    assert r.ssh.get(rid).status == "pending"
    # operator approves with a window
    rep = await r.commands.handle(f"!ssh approve {rid} 15m", identity=op)
    assert "approved for 900s" in rep
    assert r.ssh.window_active("devbox")
    assert r.ssh.get(rid).status == "approved"
    # once a window exists, ssh_run runs immediately (async) without a new request
    class FakeProc:
        pid = 7
        returncode = 0

        async def communicate(self):
            return b"ok\n", None

        def kill(self):
            pass

    import roost.ssh as ssh_mod

    async def fake_exec(*a, **k):
        return FakeProc()
    orig = ssh_mod.asyncio.create_subprocess_exec
    ssh_mod.asyncio.create_subprocess_exec = fake_exec
    try:
        res = await r.tools.execute("ssh_run", {"host": "devbox", "command": "uptime"}, ctx)
    finally:
        ssh_mod.asyncio.create_subprocess_exec = orig
    assert res.ok and "task_id" in res.data and "time window" in res.content
    # deny path
    r.ssh.window_active = lambda h: False  # type: ignore[assignment]
    await r.tools.execute("ssh_run", {"host": "pi", "command": "hostname"}, ctx)
    rid2 = [p for p in r.ssh.list_pending() if p.host == "pi"][0].id
    rep = await r.commands.handle(f"!ssh deny {rid2}", identity=op)
    assert "Denied" in rep and r.ssh.get(rid2).status == "denied"


@pytest.mark.asyncio
async def test_ssh_http_endpoints(tmp_path):
    r, _ = make_roost(tmp_path)
    r.cfg.server.token = "k"
    ctx = ToolContext(store=r.store, cfg=r.cfg, bird_id="wren", channel="general", roost=r,
                      extra={"ssh": r.ssh})
    await r.tools.execute("ssh_run", {"host": "devbox", "command": "uptime"}, ctx)
    rid = r.ssh.list_pending()[0].id
    from roost.api import create_app
    app = create_app(r, manage_lifecycle=False)
    H = {"Authorization": "Bearer k"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://roost",
                                 headers=H) as c:
        st = (await c.get("/api/ssh")).json()
        assert st["enabled"] and len(st["pending"]) == 1
        # approve (monkeypatch the actual ssh exec so no network is touched)
        class FakeProc:
            pid = 7
            returncode = 0

            async def communicate(self):
                return b"ok\n", None

            def kill(self):
                pass
        import roost.ssh as ssh_mod

        async def fake_exec(*a, **k):
            return FakeProc()
        orig = ssh_mod.asyncio.create_subprocess_exec
        ssh_mod.asyncio.create_subprocess_exec = fake_exec
        try:
            out = (await c.post(f"/api/ssh/approve/{rid}", json={"seconds": 0})).json()
        finally:
            ssh_mod.asyncio.create_subprocess_exec = orig
        assert out["ok"] and out["task_id"]
        assert (await c.post("/api/ssh/deny/999")).status_code == 404


@pytest.mark.asyncio
async def test_ssh_run_from_runner_creates_request(tmp_path):
    """A bird calling ssh_run through the runner leaves a pending approval request."""
    r, fake = make_roost(tmp_path)
    tool = r.tools.get("ssh_run")
    assert tool is not None
    assert r.tools.is_gated(tool, r.cfg.classifier.gate_tools)
    fake.script = [
        ModelTurn(tool_calls=[ToolCall(id="s", name="ssh_run",
                                       arguments={"host": "pi", "command": "hostname"})],
                  stop_reason="tool_use"),
        ModelTurn(text="asked for approval"),
    ]
    fake.default = lambda req: ModelTurn(text="done")
    await r.trigger_bird("wren", reason="nudge")
    assert len(r.ssh.list_pending()) == 1
    assert r.ssh.list_pending()[0].host == "pi"

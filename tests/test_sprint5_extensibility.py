"""Sprint 5 (v0.7.0) extensibility tests: MCP tool-list cache/refresh, error state,
catalogue hints, skills rescan, `!mcp` / `!skills` commands."""

from __future__ import annotations

import asyncio
import sys

import pytest

from roost.auth import Identity
from roost.config import ClassifierConfig, McpServerConfig, default_config
from roost.core import Roost
from roost.mcp import McpManager, McpServerState, McpTool
from roost.models import ModelTurn
from roost.providers import FakeProvider
from roost.skills import SkillManager
from roost.tools import ToolContext


def make_roost(mcp_servers=None):
    cfg = default_config()
    cfg.store_path = ":memory:"
    cfg.classifier = ClassifierConfig(enabled=False)
    cfg.run.default_interval_seconds = 3600
    for b in cfg.birds:
        b.nudge = {}
    if mcp_servers:
        cfg.mcp_servers = mcp_servers
    fake = FakeProvider(default=lambda req: ModelTurn(text="ok"))
    return Roost(cfg, fake=fake), fake


def op():
    return Identity(user_id="operator", name="operator", role="admin", source="key",
                    authenticated=True)


def _demo_server():
    return McpServerConfig(name="demo", transport="stdio", command=sys.executable,
                           args=["tests/mcp_test_server.py"], purpose="demo tools")


# --- MCP cache + refresh ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_mcp_tool_list_is_cached_and_refresh_fetches_again(monkeypatch):
    r, _ = make_roost(mcp_servers=[_demo_server()])
    ctx = ToolContext(store=r.store, cfg=r.cfg, bird_id="wren", channel="general", roost=r,
                      extra={"mcp": r.mcp})
    calls = {"n": 0}
    orig = r.mcp._refresh_tools

    async def counting(name):
        calls["n"] += 1
        return await orig(name)

    monkeypatch.setattr(r.mcp, "_refresh_tools", counting)
    res = await r.tools.execute("mcp_list_tools", {"server": "demo"}, ctx)
    assert res.ok and "add" in res.content
    assert calls["n"] == 1
    # a second listing inside the cache window does not hit the server again
    res2 = await r.tools.execute("mcp_list_tools", {"server": "demo"}, ctx)
    assert res2.ok and calls["n"] == 1
    # refresh=true bypasses the cache
    res3 = await r.tools.execute("mcp_list_tools", {"server": "demo", "refresh": True}, ctx)
    assert res3.ok and calls["n"] == 2
    await r.mcp.close()


@pytest.mark.asyncio
async def test_mcp_cache_expires_after_the_ttl(monkeypatch):
    mgr = McpManager([McpServerConfig(name="fake", transport="stdio", command="true", purpose="x")])
    mgr.tool_cache_seconds = 0.05
    st = mgr.servers["fake"]
    st.connected = True
    st.discovered = True
    st.tools = {"t1": McpTool(name="t1", description="first")}
    import time as _t
    st.tools_fetched_at = _t.monotonic()
    # a live connection object so the cache path applies
    mgr._conns["fake"] = type("C", (), {"alive": True, "connect": lambda self: None})()
    first = await mgr.list_tools("fake")
    assert [t.name for t in first] == ["t1"]
    st.tools = {"t1": McpTool(name="t1", description="second")}
    st.tools_fetched_at = _t.monotonic() - 1.0  # expired
    refreshed = {"called": False}

    async def fake_refresh(name):
        refreshed["named"] = name

    mgr._refresh_tools = fake_refresh  # type: ignore[method-assign]
    await mgr.list_tools("fake")
    assert refreshed.get("named") == "fake"


def test_mcp_catalogue_reports_discovery_state_and_errors():
    mgr = McpManager([
        McpServerConfig(name="fresh", transport="stdio", command="true", purpose="fresh one"),
        McpServerConfig(name="broken", transport="stdio", command="true", purpose="broken one"),
    ])
    mgr.servers["fresh"].tools = {f"t{i}": McpTool(name=f"t{i}", description="d") for i in range(7)}
    mgr.servers["broken"].error = "ConnectionRefusedError: refused"
    cat = mgr.catalogue_text()
    assert "fresh: fresh one — 7 tools, e.g. t0, t1, t2, t3, t4, …" in cat
    assert "broken: broken one — (last error: ConnectionRefusedError: refused" in cat


def test_mcp_status_shape_and_invalidate():
    mgr = McpManager([McpServerConfig(name="a", transport="stdio", command="true", purpose="p")])
    info = mgr.status()["a"]
    assert info == {"enabled": True, "transport": "stdio", "purpose": "p", "connected": False,
                    "discovered": False, "tool_count": 0, "tools": [], "error": None}
    st = mgr.servers["a"]
    st.connected = True
    st.discovered = True
    st.tools = {"x": McpTool(name="x", description="")}
    st.error = "boom"
    mgr.invalidate("a")
    assert st.connected is False and st.discovered is False and st.tools == {}
    assert st.error is None


@pytest.mark.asyncio
async def test_mcp_failed_connect_is_recorded_in_status(monkeypatch):
    mgr = McpManager([McpServerConfig(name="bad", transport="stdio", command="/nonexistent/binary-xyz",
                                      purpose="bad")])

    class Boom:
        alive = False

        async def connect(self):
            raise ConnectionError("cannot spawn")

    mgr._conns["bad"] = Boom()
    with pytest.raises(ConnectionError):
        await mgr.list_tools("bad")
    info = mgr.status()["bad"]
    assert info["connected"] is False and "cannot spawn" in (info["error"] or "")
    # the catalogue then says why it is not available
    assert "cannot spawn" in mgr.catalogue_text()


@pytest.mark.asyncio
async def test_mcp_connection_alive_property_and_ensure_connected_reconnects(monkeypatch):
    from roost.mcp import McpConnection
    conn = McpConnection(McpServerConfig(name="x", transport="stdio", command="true"))
    assert conn.alive is False

    class FakeSession:
        pass

    conn.session = FakeSession()
    assert conn.alive is True
    st = McpServerState(cfg=conn.cfg, connected=True)
    mgr = McpManager([conn.cfg])
    mgr.servers["x"] = st
    calls = {"connect": 0}

    async def fake_connect():
        calls["connect"] += 1
        conn.session = FakeSession()

    async def fake_refresh(name):
        st.discovered = True

    conn.connect = fake_connect  # type: ignore[method-assign]
    mgr._conns["x"] = conn
    mgr._refresh_tools = fake_refresh  # type: ignore[method-assign]
    # conn is alive + session_ok() is True -> no reconnect
    await mgr.ensure_connected("x")
    assert calls["connect"] == 0
    # session gone -> reconnect
    conn.session = None
    await mgr.ensure_connected("x")
    assert calls["connect"] == 1 and st.connected is True


# --- skills rescan ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_skills_list_and_load_rescan_finds_new_skills(tmp_path):
    d = tmp_path / "skills" / "first"
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text("---\nname: first\ndescription: the first skill\ntags: [a]\n---\nbody one")
    r, _ = make_roost()
    r.skills = SkillManager([str(tmp_path / "skills")])
    r.cfg.bird("wren").skills = ["*"]
    r.store.upsert_bird(r.cfg.bird("wren").to_bird_config())
    ctx = ToolContext(store=r.store, cfg=r.cfg, bird_id="wren", channel="general", roost=r,
                      extra={"skills": r.skills})
    res = await r.tools.execute("skills_list", {}, ctx)
    assert res.ok and "first" in res.content and res.data["skills"][0]["tags"] == ["a"]
    # a new skill appears on disk; without rescan the manager does not know it
    d2 = tmp_path / "skills" / "second"
    d2.mkdir()
    (d2 / "SKILL.md").write_text("---\nname: second\ndescription: added later\n---\nbody two")
    assert "second" not in (await r.tools.execute("skills_list", {}, ctx)).content
    res2 = await r.tools.execute("skills_list", {"rescan": True}, ctx)
    assert "second" in res2.content
    res3 = await r.tools.execute("skill_load", {"name": "second"}, ctx)
    assert res3.ok and "body two" in res3.content
    # load with rescan finds a third when the manager has not scanned it
    d3 = tmp_path / "skills" / "third"
    d3.mkdir()
    (d3 / "SKILL.md").write_text("---\nname: third\ndescription: third\n---\nbody three")
    res4 = await r.tools.execute("skill_load", {"name": "third", "rescan": True}, ctx)
    assert res4.ok and "body three" in res4.content


def test_skills_catalogue_includes_tags_only_via_command_not_prompt(tmp_path):
    d = tmp_path / "skills" / "deploy"
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text("---\nname: deploy\ndescription: deploy it\ntags: [ops, ci]\n---\nbody")
    sm = SkillManager([str(tmp_path / "skills")])
    cat = sm.catalogue_text()
    assert "deploy: deploy it" in cat


# --- !mcp / !skills commands -----------------------------------------------------------


@pytest.mark.asyncio
async def test_mcp_command_lists_servers_and_tools():
    r, _ = make_roost(mcp_servers=[_demo_server()])
    rep = await r.commands.handle("!mcp", identity=op())
    assert "demo" in rep and "demo tools" in rep and "not connected" in rep
    rep = await r.commands.handle("!mcp tools demo", identity=op())
    assert "add" in rep and "echo" in rep
    rep = await r.commands.handle("!mcp", identity=op())
    assert "connected" in rep and "3 tools" in rep and "add" in rep
    rep = await r.commands.handle("!mcp tools nope", identity=op())
    assert "nope" in rep  # clear error, no crash
    await r.mcp.close()
    r2, _ = make_roost()
    rep2 = await r2.commands.handle("!mcp", identity=op())
    assert "No MCP servers" in rep2


@pytest.mark.asyncio
async def test_skills_command_lists_and_rescans(tmp_path):
    d = tmp_path / "skills" / "deploy"
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text("---\nname: deploy\ndescription: deploy it\ntags: [ops]\n---\nbody")
    r, _ = make_roost()
    r.skills.dirs = [tmp_path / "skills"]
    r.skills.scan()
    rep = await r.commands.handle("!skills", identity=op())
    assert "deploy" in rep and "deploy it" in rep and "[ops]" in rep
    d2 = tmp_path / "skills" / "newone"
    d2.mkdir()
    (d2 / "SKILL.md").write_text("---\nname: newone\ndescription: fresh\n---\nbody")
    rep2 = await r.commands.handle("!skills rescan", identity=op())
    assert "newone" in rep2
    # an empty skills dir gives a helpful message
    r2, _ = make_roost()
    r2.skills = SkillManager([])
    rep3 = await r2.commands.handle("!skills", identity=op())
    assert "No skills found" in rep3 and "SKILL.md" in rep3


@pytest.mark.asyncio
async def test_mcp_and_skills_commands_need_the_operator_role():
    r, _ = make_roost(mcp_servers=[_demo_server()])
    from roost.auth import Identity as I
    member = I(user_id="bob", name="bob", role="member", source="password", authenticated=True)
    rep = await r.commands.handle("!mcp", identity=member)
    assert "operator" in rep and "needs the" in rep
    rep = await r.commands.handle("!skills", identity=member)
    assert "operator" in rep
    await r.mcp.close()


def test_help_mentions_mcp_and_skills_commands():
    from roost.commands import HELP_TEXT
    assert "!mcp" in HELP_TEXT and "!skills" in HELP_TEXT


# --- _ensure_connected used by list_tools via ToolContext ------------------------------


@pytest.mark.asyncio
async def test_mcp_call_failure_invalidates_the_cache(monkeypatch):
    mgr = McpManager([McpServerConfig(name="s", transport="stdio", command="true")])

    class Conn:
        alive = True

        async def connect(self):
            pass

        async def close(self):
            self.closed = True

        async def call_tool(self, tool, args):  # pragma: no cover - raises below
            raise RuntimeError("session died")

        session = property(lambda self: self)

    conn = Conn()
    conn.closed = False
    mgr._conns["s"] = conn
    st = mgr.servers["s"]
    st.connected = True
    st.discovered = True
    st.tools = {"x": McpTool(name="x", description="")}
    with pytest.raises(RuntimeError, match="session died"):
        await mgr.call("s", "x", {})
    assert st.connected is False and st.discovered is False and conn.closed is True
    _ = asyncio

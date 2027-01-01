"""The thin MCP adapter (#190): every Roost MCP tool is one HTTP call to the Roost API.

Two layers are tested: the RoostClient (headers, error shaping) against a mock transport,
and the full MCP round trip (initialize -> list_tools -> call_tool) against the real
FastAPI app in-process, so the route shapes and role gates are the server's own.
"""

from __future__ import annotations

import httpx
import pytest

from roost.auth import Identity
from roost.config import ClassifierConfig, SandboxConfig, default_config
from roost.core import Roost
from roost.mcp_server import RoostClient, build_server
from roost.providers import FakeProvider

OP = Identity(user_id="operator", name="operator", role="admin", source="key", authenticated=True)


def make_roost() -> Roost:
    cfg = default_config()
    cfg.store_path = ":memory:"
    cfg.sandbox = SandboxConfig(profile="none", timeout_seconds=10)
    cfg.classifier = ClassifierConfig(enabled=False)
    cfg.run.default_interval_seconds = 3600
    for b in cfg.birds:
        b.nudge = {}
    return Roost(cfg, fake=FakeProvider())


# --- RoostClient -----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_client_sends_auth_headers_and_cleans_params():
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json={"ok": True})

    c = RoostClient("http://roost/", token="tok", session="sess",
                    transport=httpx.MockTransport(handler))
    assert await c.get("/api/tasks", status="todo", assignee=None) == {"ok": True}
    req = seen[0]
    assert str(req.url) == "http://roost/api/tasks?status=todo"  # None dropped, no token in query
    assert req.headers["Authorization"] == "Bearer tok"
    assert req.headers["X-Roost-Session"] == "sess"
    await c.aclose()


@pytest.mark.asyncio
async def test_client_shapes_http_and_transport_errors():
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/bad"):
            return httpx.Response(409, json={"detail": "nope"})
        return httpx.Response(200, text="plain")

    c = RoostClient("http://roost", transport=httpx.MockTransport(handler))
    assert await c.get("/bad") == {"error": "HTTP 409", "detail": "nope"}
    assert await c.get("/plain") == "plain"

    def boom(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    c2 = RoostClient("http://roost", transport=httpx.MockTransport(boom))
    out = await c2.get("/api/health")
    assert out["error"].startswith("cannot reach Roost at http://roost")
    await c.aclose()
    await c2.aclose()


def _json(res):
    """Decode the JSON text payload of an MCP CallToolResult."""
    import json
    return json.loads(res.content[0].text)


# --- the registered tool surface == the docs table (#196) -------------------------------


@pytest.mark.asyncio
async def test_registered_tools_match_the_docs_table():
    """Every registered tool is documented in docs/mcp-server.md's Tools table and vice versa.

    Set equality, so a dropped tool (undocumented by omission) and a new tool added
    without a docs row both go red — the table cannot drift from the code.
    """
    import re
    from pathlib import Path

    srv = build_server(RoostClient("http://roost"))
    registered = {t.name for t in await srv.list_tools()}

    doc = Path(__file__).resolve().parents[1] / "docs" / "mcp-server.md"
    lines = doc.read_text().splitlines()
    start = lines.index("## Tools")
    documented: set[str] = set()
    for line in lines[start:]:
        if not line.startswith("|"):
            continue
        cell = line.strip("|").split("|")[0]  # the Tool column
        for part in cell.split("/"):          # paired row: `roost_birds` / `roost_bird`
            documented.update(re.findall(r"`([^`]+)`", part))

    assert registered == documented
    # the four tools the round trip never names (they used to vanish with the suite green)
    assert {"roost_bird", "roost_birds", "roost_roost_info", "roost_task_update"} <= registered


# --- full MCP round trip against the real API ------------------------------------------


@pytest.mark.asyncio
async def test_mcp_round_trip_against_real_api():
    import anyio
    from mcp.client.session import ClientSession
    from mcp.shared.memory import create_client_server_memory_streams

    from roost.api import create_app

    r = make_roost()
    r.cfg.server.token = "mcp-key"
    app = create_app(r, manage_lifecycle=False)
    transport = httpx.ASGITransport(app=app)
    client = RoostClient("http://roost", token="mcp-key", transport=transport)
    srv = build_server(client)
    ll = srv._lowlevel_server

    async with create_client_server_memory_streams() as (cs, ss):
        async with anyio.create_task_group() as tg:
            tg.start_soon(ll.run, ss[0], ss[1], ll.create_initialization_options())
            async with ClientSession(cs[0], cs[1]) as session:
                await session.initialize()
                tools = {t.name for t in (await session.list_tools()).tools}
                assert {"roost_tasks", "roost_task_add", "roost_task_claim",
                        "roost_post_message", "roost_whoami", "roost_projects"} <= tools

                # projects are discoverable so roost_tasks(project=...) is usable
                projects = _json(await session.call_tool("roost_projects", {}))
                assert any(p["id"] == "general" for p in projects["projects"])

                # add a task through the adapter -> lands on the real board
                res = await session.call_tool("roost_task_add", {"title": "via MCP", "assignee": "wren",
                                                    "priority": 1})
                assert res.is_error is False
                tasks = _json(await session.call_tool("roost_tasks", {"status": "todo"}))
                assert tasks["tasks"][0]["title"] == "via MCP"
                tid = tasks["tasks"][0]["id"]

                # claim = PATCH in_progress + a real bird id; unknown bird is a 400 surfaced
                res = await session.call_tool("roost_task_claim", {"task_id": tid, "assignee": "nobody"})
                assert "HTTP 400" in str(res.content)
                res = await session.call_tool("roost_task_claim", {"task_id": tid, "assignee": "wren"})
                assert res.is_error is False
                shown = _json(await session.call_tool("roost_task_show", {"task_id": tid}))
                assert shown["task"]["status"] == "in_progress"
                assert shown["task"]["assignee"] == "wren"

                # note + feed post + whoami
                res = await session.call_tool("roost_task_note", {"task_id": tid, "text": "a note"})
                assert res.is_error is False
                res = await session.call_tool("roost_post_message", {"text": "hello from MCP"})
                assert res.is_error is False
                feed = _json(await session.call_tool("roost_feed_read", {"limit": 5}))
                assert any("hello from MCP" in m.get("text", "") for m in feed["messages"])
                who = _json(await session.call_tool("roost_whoami", {}))
                assert who["identity"]["role"] in ("operator", "admin")

                # chat command through the adapter: drives the real command handler
                assert "roost_command" in tools
                res = await session.call_tool("roost_command", {"text": "!task add Via command"})
                assert res.is_error is False
                assert "Added task" in str(res.content)
                tasks2 = _json(await session.call_tool("roost_tasks", {"status": "todo"}))
                assert any(t["title"] == "Via command" for t in tasks2["tasks"])
            tg.cancel_scope.cancel()
    await client.aclose()


@pytest.mark.asyncio
async def test_mcp_role_gate_is_the_servers():
    """Without a token the caller is a viewer: reads work, posting is refused by the API."""
    import anyio
    from mcp.client.session import ClientSession
    from mcp.shared.memory import create_client_server_memory_streams

    from roost.api import create_app

    r = make_roost()
    r.cfg.server.token = "mcp-key"
    app = create_app(r, manage_lifecycle=False)
    client = RoostClient("http://roost", token="wrong", transport=httpx.ASGITransport(app=app))
    srv = build_server(client)
    ll = srv._lowlevel_server
    async with create_client_server_memory_streams() as (cs, ss):
        async with anyio.create_task_group() as tg:
            tg.start_soon(ll.run, ss[0], ss[1], ll.create_initialization_options())
            async with ClientSession(cs[0], cs[1]) as session:
                await session.initialize()
                res = await session.call_tool("roost_health", {})
                assert res.is_error is False
                res = await session.call_tool("roost_post_message", {"text": "x"})
                assert "HTTP 401" in str(res.content)
            tg.cancel_scope.cancel()
    await client.aclose()


def test_cli_entrypoint_parses_and_wires_env(monkeypatch):
    """`roost mcp-serve` is wired in the CLI: flags land on the RoostClient, stdio by default."""
    from roost import cli
    seen: dict = {}

    class FakeClient:
        def __init__(self, base_url=None, token=None, session=None):
            seen["client"] = (base_url, token, session)

    monkeypatch.setattr("roost.mcp_server.RoostClient", FakeClient)
    monkeypatch.setattr("roost.mcp_server.run_stdio", lambda client=None: seen.setdefault("stdio", client))
    monkeypatch.setattr("roost.mcp_server.run_http",
                        lambda host, port, client=None: seen.setdefault("http", (host, port, client)))
    rc = cli.main(["mcp-serve", "--url", "http://example:9", "--token", "tk", "--session", "ss"])
    assert rc == 0
    assert seen["client"] == ("http://example:9", "tk", "ss")
    assert isinstance(seen["stdio"], FakeClient)
    seen.clear()
    rc = cli.main(["mcp-serve", "--http", "--port", "9999"])
    assert rc == 0 and seen["http"][0:2] == ("127.0.0.1", 9999)

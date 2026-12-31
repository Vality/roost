"""Thin stateless MCP adapter over the Roost HTTP API (#186/#190).

External agents (Claude Code, OpenCode, Paseo, ...) speak MCP to this process;
every tool is a one-shot HTTP call to a running Roost server. No core logic lives
here: no store access, no scheduling, no state between calls.

Configuration (environment):
    ROOST_URL     base URL of the Roost server (default http://127.0.0.1:8787)
    ROOST_TOKEN   operator key / bearer token (sent as `Authorization: Bearer`)
    ROOST_SESSION optional session key (sent as `X-Roost-Session`)

Auth headers are forwarded verbatim; tokens never go in the query string (the
server ignores them there — core.py identity_from_request). Role gates are the
server's own: reads need a token only when one is configured; posting needs
member+, task claim/update needs operator+ (auth.CAP_MIN_ROLE).

Transports: stdio (default) or streamable-http (`roost mcp-serve --http --port N`).
"""
from __future__ import annotations

import os
from typing import Any

import httpx
from mcp.server.mcpserver import MCPServer

DEFAULT_URL = "http://127.0.0.1:8787"
_TIMEOUT = 30.0


class RoostClient:
    """Minimal async HTTP client for the Roost REST API."""

    def __init__(self, base_url: str | None = None, token: str | None = None,
                 session: str | None = None, transport: httpx.AsyncBaseTransport | None = None):
        self.base_url = (base_url or os.environ.get("ROOST_URL") or DEFAULT_URL).rstrip("/")
        token = token if token is not None else os.environ.get("ROOST_TOKEN")
        session = session if session is not None else os.environ.get("ROOST_SESSION")
        headers: dict[str, str] = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if session:
            headers["X-Roost-Session"] = session
        self._client = httpx.AsyncClient(base_url=self.base_url, headers=headers,
                                         timeout=_TIMEOUT, transport=transport)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def request(self, method: str, path: str, *, params: dict[str, Any] | None = None,
                      json: dict[str, Any] | None = None) -> Any:
        """Do one call; return the decoded JSON body or a readable error string."""
        clean = {k: v for k, v in (params or {}).items() if v is not None}
        try:
            resp = await self._client.request(method, path, params=clean or None, json=json)
        except httpx.HTTPError as exc:
            return {"error": f"cannot reach Roost at {self.base_url}: {exc}"}
        try:
            body = resp.json()
        except ValueError:
            body = resp.text
        if resp.status_code >= 400:
            detail = body.get("detail") if isinstance(body, dict) else body
            return {"error": f"HTTP {resp.status_code}", "detail": detail}
        return body

    async def get(self, path: str, **params: Any) -> Any:
        return await self.request("GET", path, params=params)

    async def post(self, path: str, body: dict[str, Any] | None = None) -> Any:
        return await self.request("POST", path, json=body if body is not None else {})

    async def patch(self, path: str, body: dict[str, Any]) -> Any:
        return await self.request("PATCH", path, json=body)


def build_server(client: RoostClient | None = None) -> MCPServer:
    """Build the MCPServer with every Roost tool registered against `client`."""
    client = client or RoostClient()
    srv = _register(client)
    srv.roost_client = client  # type: ignore[attr-defined]
    return srv


def _register(client: RoostClient) -> MCPServer:
    srv = MCPServer("roost", instructions=(
        "Roost is a persistent team of AI agents sharing a chat room and a task board. "
        "Tools mirror the Roost HTTP API: read the feed, post to the room, work the "
        "task board, check birds and health. Writes are role-gated by the server."))

    # --- room ---------------------------------------------------------------------------

    @srv.tool()
    async def roost_feed_read(channel: str | None = None, since_id: int | None = None,
                              limit: int = 50) -> Any:
        """Read recent messages from a room channel (newest last)."""
        return await client.get("/api/messages", channel=channel, since_id=since_id,
                                limit=limit)

    @srv.tool()
    async def roost_post_message(text: str, channel: str = "general",
                                 author: str | None = None) -> Any:
        """Post a message to a room channel (needs member role or higher)."""
        return await client.post("/api/messages",
                                 {"text": text, "channel": channel, "author": author})

    @srv.tool()
    async def roost_roost_info() -> Any:
        """Room summary: channels, birds, counts, mission."""
        return await client.get("/api/roost")

    @srv.tool()
    async def roost_birds() -> Any:
        """List the birds in the roost with their status."""
        return await client.get("/api/birds")

    @srv.tool()
    async def roost_bird(bird_id: str) -> Any:
        """Show one bird's details."""
        return await client.get(f"/api/birds/{bird_id}")

    @srv.tool()
    async def roost_health() -> Any:
        """Health check of the Roost server."""
        return await client.get("/api/health")

    @srv.tool()
    async def roost_whoami() -> Any:
        """Who the server thinks this MCP client is (identity, role, capabilities)."""
        return await client.get("/api/whoami")

    # --- task board ---------------------------------------------------------------------

    @srv.tool()
    async def roost_projects() -> Any:
        """List the projects on the board (id, name, description, root, workspace, task
        counts). Use a project id to filter roost_tasks(project=...) or to set a task's
        project in roost_task_add / roost_task_update."""
        return await client.get("/api/projects")

    @srv.tool()
    async def roost_tasks(status: str | None = None, channel: str | None = None,
                          assignee: str | None = None, label: str | None = None,
                          project: str | None = None) -> Any:
        """List tasks on the shared board, optionally filtered."""
        return await client.get("/api/tasks", status=status, channel=channel,
                                assignee=assignee, label=label, project=project)

    @srv.tool()
    async def roost_task_show(task_id: int) -> Any:
        """Show one task with its description and all notes."""
        return await client.get(f"/api/tasks/{task_id}")

    @srv.tool()
    async def roost_task_add(title: str, description: str = "", channel: str = "general",
                             priority: int = 2, assignee: str | None = None,
                             project: str | None = None, due_at: str | None = None,
                             labels: list[str] | None = None,
                             author: str | None = None) -> Any:
        """Add a task to the shared board (needs member role or higher)."""
        return await client.post("/api/tasks", {
            "title": title, "description": description, "channel": channel,
            "priority": priority, "assignee": assignee, "project": project,
            "due_at": due_at, "labels": labels, "author": author})

    @srv.tool()
    async def roost_task_update(task_id: int, status: str | None = None,
                                assignee: str | None = None, title: str | None = None,
                                description: str | None = None, priority: int | None = None,
                                project: str | None = None, due_at: str | None = None,
                                labels: list[str] | None = None,
                                author: str | None = None) -> Any:
        """Update a task: status (todo/in_progress/blocked/done/cancelled), assignee,
        priority, labels, project, due_at ('' clears). Needs operator role or higher."""
        body = {k: v for k, v in {
            "status": status, "assignee": assignee, "title": title,
            "description": description, "priority": priority, "project": project,
            "due_at": due_at, "labels": labels, "author": author}.items() if v is not None}
        return await client.patch(f"/api/tasks/{task_id}", body)

    @srv.tool()
    async def roost_task_claim(task_id: int, assignee: str,
                               author: str | None = None) -> Any:
        """Claim a task: set it in_progress and assign it to `assignee`, which must be a
        real bird id (the API rejects unknown ids with 400 "no bird called ...").
        Needs operator role or higher."""
        return await client.patch(f"/api/tasks/{task_id}", {
            "status": "in_progress", "assignee": assignee, "author": author})

    @srv.tool()
    async def roost_task_note(task_id: int, text: str, author: str | None = None) -> Any:
        """Leave a note on a task (findings, blockers, questions). Needs member+."""
        return await client.post(f"/api/tasks/{task_id}/notes",
                                 {"text": text, "author": author})

    # --- chat commands -------------------------------------------------------------------

    @srv.tool()
    async def roost_command(text: str, channel: str = "general") -> Any:
        """Run a Roost chat command (text starts with '!', e.g. '!pause wren', '!status',
        '!task add ...', '!help'). Returns the command's reply. The command's own role gate
        applies (e.g. !pause needs operator+, !task add needs member+) and the author is the
        authenticated caller (bearer token / session), not a body field."""
        return await client.post("/api/command", {"text": text, "channel": channel})

    return srv


def run_stdio(client: RoostClient | None = None) -> None:
    """Serve the Roost MCP tools over stdio (the transport MCP clients launch)."""
    build_server(client).run("stdio")


def run_http(host: str = "127.0.0.1", port: int = 8790,
             client: RoostClient | None = None) -> None:
    """Serve the Roost MCP tools over streamable HTTP at http://host:port/mcp."""
    srv = build_server(client)
    srv.run("streamable-http", host=host, port=port)

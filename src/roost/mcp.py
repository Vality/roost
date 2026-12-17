"""MCP manager with progressive discovery.

The prompt carries only a catalogue (server name + purpose + a rough summary of
capability). The model can then:
    mcp_list_tools(server)      -> tool names + one-line summaries
    mcp_describe_tool(server, tool) -> full description + JSON schema
    mcp_call(server, tool, arguments)

Servers are configured in roost.yaml (`mcp_servers`); stdio servers are spawned
on demand and kept alive for the roost's lifetime.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from typing import Any

from .config import McpServerConfig

log = logging.getLogger("roost.mcp")


@dataclass
class McpTool:
    name: str
    description: str
    input_schema: dict[str, Any] = field(default_factory=dict)

    def summary(self) -> str:
        d = self.description.strip().splitlines()[0] if self.description.strip() else ""
        return (d[:140] + "…") if len(d) > 140 else d


@dataclass
class McpServerState:
    cfg: McpServerConfig
    connected: bool = False
    error: str | None = None
    tools: dict[str, McpTool] = field(default_factory=dict)
    discovered: bool = False
    tools_fetched_at: float = 0.0  # monotonic time of the last successful tool list


class McpConnection:
    """One live MCP client session (stdio or HTTP/SSE)."""

    def __init__(self, cfg: McpServerConfig):
        self.cfg = cfg
        self._stack: AsyncExitStack | None = None
        self.session: Any = None
        self._lock = asyncio.Lock()

    async def connect(self) -> None:
        async with self._lock:
            if self.session is not None:
                return
            stack = AsyncExitStack()
            try:
                if self.cfg.transport == "stdio":
                    from mcp import StdioServerParameters
                    from mcp.client.stdio import stdio_client
                    if not self.cfg.command:
                        raise ValueError("stdio MCP server needs a command")
                    params = StdioServerParameters(command=self.cfg.command, args=list(self.cfg.args),
                                                   env={**self.cfg.env} if self.cfg.env else None)
                    read, write = await stack.enter_async_context(stdio_client(params))
                elif self.cfg.transport in ("streamable-http", "http"):
                    from mcp.client.streamable_http import streamablehttp_client
                    if not self.cfg.url:
                        raise ValueError("http MCP server needs a url")
                    read, write, _ = await stack.enter_async_context(streamablehttp_client(self.cfg.url))
                elif self.cfg.transport == "sse":
                    from mcp.client.sse import sse_client
                    if not self.cfg.url:
                        raise ValueError("sse MCP server needs a url")
                    read, write = await stack.enter_async_context(sse_client(self.cfg.url))
                else:
                    raise ValueError(f"unknown MCP transport {self.cfg.transport}")
                from mcp import ClientSession
                session = await stack.enter_async_context(ClientSession(read, write))
                await session.initialize()
                self.session = session
                self._stack = stack
            except Exception:
                await stack.aclose()
                raise

    async def close(self) -> None:
        async with self._lock:
            if self._stack is not None:
                try:
                    await self._stack.aclose()
                except Exception:
                    pass
                self._stack = None
                self.session = None

    @property
    def alive(self) -> bool:
        return self.session is not None


class McpManager:
    """Owns MCP connections and provides the progressive-discovery operations."""

    def __init__(self, servers: list[McpServerConfig] | None = None):
        self.servers: dict[str, McpServerState] = {}
        for s in servers or []:
            self.servers[s.name] = McpServerState(cfg=s)
        self._conns: dict[str, McpConnection] = {}

    #: how long a cached tool list is trusted before it is fetched again (seconds)
    tool_cache_seconds: float = 300.0

    def add_server(self, cfg: McpServerConfig) -> None:
        self.servers[cfg.name] = McpServerState(cfg=cfg)

    def invalidate(self, name: str) -> None:
        """Forget a server's cached tool list (e.g. after a failed call)."""
        st = self.servers.get(name)
        if st is not None:
            st.discovered = False
            st.tools_fetched_at = 0.0
            st.connected = False
            st.error = None
            st.tools = {}

    def status(self) -> dict[str, Any]:
        """Per-server state for prompts, the API and `!mcp`."""
        out: dict[str, Any] = {}
        for name, st in self.servers.items():
            out[name] = {"enabled": bool(st.cfg.enabled), "transport": st.cfg.transport,
                         "purpose": st.cfg.purpose, "connected": bool(st.connected),
                         "discovered": bool(st.discovered), "tool_count": len(st.tools),
                         "tools": list(st.tools), "error": st.error}
        return out

    def _conn(self, name: str) -> McpConnection:
        if name not in self._conns:
            self._conns[name] = McpConnection(self.servers[name].cfg)
        return self._conns[name]

    def catalogue_text(self, names: list[str] | None = None) -> str:
        """The lightweight catalogue placed in the prompt (name, purpose, rough capability)."""
        sel = []
        for name, st in self.servers.items():
            if not st.cfg.enabled:
                continue
            if names and "*" not in names and name not in names:
                continue
            sel.append(st)
        if not sel:
            return ""
        lines = ["MCP servers available (progressive discovery: `mcp_list_tools`, then "
                 "`mcp_describe_tool`, then `mcp_call`):"]
        for st in sel:
            purpose = st.cfg.purpose or "external tools"
            cap = ""
            if st.tools:
                cap = f" — {len(st.tools)} tools, e.g. {', '.join(list(st.tools)[:5])}"
                if len(st.tools) > 5:
                    cap += ", …"
            elif st.error:
                cap = f" — (last error: {st.error[:120]}; call mcp_list_tools to retry)"
            else:
                cap = " — tool list not fetched yet (call mcp_list_tools with this server's name)"
            lines.append(f"- {st.cfg.name}: {purpose}{cap}")
        return "\n".join(lines)

    async def ensure_connected(self, name: str) -> McpServerState:
        st = self.servers.get(name)
        if not st:
            raise KeyError(f"unknown MCP server {name!r}")
        if not st.cfg.enabled:
            raise RuntimeError(f"MCP server {name!r} is disabled")
        conn = self._conn(name)
        if st.connected and st.session_ok() and conn.alive:
            return st
        try:
            await conn.connect()
        except Exception as exc:
            st.connected = False
            st.error = f"{type(exc).__name__}: {exc}"
            raise
        st.connected = True
        st.error = None
        await self._refresh_tools(name)
        return st

    async def _refresh_tools(self, name: str) -> None:
        st = self.servers[name]
        conn = self._conn(name)
        res = await conn.session.list_tools()
        tools: dict[str, McpTool] = {}
        for t in getattr(res, "tools", []) or []:
            tools[t.name] = McpTool(name=t.name, description=getattr(t, "description", "") or "",
                                    input_schema=getattr(t, "inputSchema", None) or {})
        st.tools = tools
        st.discovered = True
        st.tools_fetched_at = time.monotonic()

    async def list_tools(self, name: str, refresh: bool = False) -> list[McpTool]:
        """The server's tools, served from cache for `tool_cache_seconds` unless refreshed."""
        st = self.servers.get(name)
        if not st:
            raise KeyError(f"unknown MCP server {name!r}")
        if not st.cfg.enabled:
            raise RuntimeError(f"MCP server {name!r} is disabled")
        conn = self._conn(name)
        fresh = (st.discovered and not refresh
                 and time.monotonic() - st.tools_fetched_at < self.tool_cache_seconds)
        if fresh and st.connected and conn.alive:
            return list(st.tools.values())
        if st.connected and conn.alive:
            # the session is live but the list is stale (or refresh was asked for)
            await self._refresh_tools(name)
            return list(st.tools.values())
        st = await self.ensure_connected(name)
        return list(st.tools.values())

    async def describe_tool(self, name: str, tool: str) -> McpTool:
        await self.ensure_connected(name)
        st = self.servers[name]
        if tool not in st.tools:
            await self._refresh_tools(name)
        if tool not in st.tools:
            raise KeyError(f"MCP server {name!r} has no tool {tool!r}")
        return st.tools[tool]

    async def call(self, name: str, tool: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        await self.ensure_connected(name)
        conn = self._conn(name)
        try:
            result = await conn.session.call_tool(tool, arguments or {})
        except Exception:
            # a dropped session: forget it so the next attempt reconnects cleanly
            self.invalidate(name)
            await conn.close()
            raise
        return _render_call_result(result)

    async def close(self) -> None:
        for conn in self._conns.values():
            await conn.close()
        self._conns.clear()


def _render_call_result(result: Any) -> dict[str, Any]:
    """Flatten an MCP CallToolResult into {ok, content, is_error, blocks}."""
    blocks: list[dict[str, Any]] = []
    parts: list[str] = []
    for c in getattr(result, "content", []) or []:
        t = getattr(c, "type", None) or (c.get("type") if isinstance(c, dict) else None)
        if isinstance(c, dict):
            d = dict(c)
        else:
            d = c.model_dump() if hasattr(c, "model_dump") else {"text": str(c)}
        blocks.append(d)
        if t == "text" or "text" in d:
            parts.append(str(d.get("text", "")))
        elif t == "image":
            parts.append(f"[image {d.get('mimeType', '')} {len(str(d.get('data', '')))} bytes]")
        elif t == "resource":
            res = d.get("resource") or {}
            parts.append(str(res.get("text") or f"[resource {res.get('uri', '')}]"))
        else:
            parts.append(json.dumps(d)[:1000])
    is_error = bool(getattr(result, "isError", False)) or (
        result.get("isError") if isinstance(result, dict) else False)
    return {"ok": not is_error, "content": "\n".join(p for p in parts if p), "is_error": is_error,
            "blocks": blocks}


# patch a helper onto McpServerState to avoid a lingering session check in ensure_connected
def _session_ok(self) -> bool:  # pragma: no cover - trivial
    return True


McpServerState.session_ok = _session_ok  # type: ignore[attr-defined]

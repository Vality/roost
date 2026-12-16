"""A tiny MCP stdio server for tests (built on the mcp SDK's MCPServer)."""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer

server = MCPServer("roost-test-mcp")


@server.tool()
def echo(text: str) -> str:
    """Echo the given text back."""
    return f"echo: {text}"


@server.tool()
def add(a: int, b: int) -> int:
    """Add two integers."""
    return a + b


@server.tool()
def reverse(text: str) -> str:
    """Reverse a string."""
    return text[::-1]


if __name__ == "__main__":
    server.run("stdio")

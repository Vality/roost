# Credits

Roost is licensed under the **GNU Affero General Public License v3.0 or later**
(AGPL-3.0-or-later, see `LICENSE`, © 2026 Vality). It is written from scratch and
puts the source of any modified version served over a network at the disposal of
its users (AGPL §13). It stands on the conventions, protocols and libraries of
the open-source agent ecosystem, and it credits them here. All dependencies are
AGPL-3.0-compatible (see the table below).

## Protocols and conventions followed

- **Agent Client Protocol (ACP)** — the `agent-client-protocol` Python SDK and
  the ACP specification (Zed Industries and contributors, Apache-2.0). The
  `roost acp` endpoint implements the ACP `Agent` interface via this SDK.
  https://agentclientprotocol.com / https://github.com/agentclientprotocol/python-sdk
- **Model Context Protocol (MCP)** — the `mcp` Python SDK and the MCP
  specification (Anthropic and contributors, MIT). Roost's `mcp_*` tools speak
  MCP over stdio/SSE/streamable-http and use progressive tool discovery.
  https://modelcontextprotocol.io
- **Agent Skills** — the `SKILL.md` directory convention (a folder with a
  `SKILL.md` frontmatter file) used by Roost's skills system. https://agentskills.io
- **OpenAI Chat Completions** and **Anthropic Messages** API shapes — Roost's
  provider layer normalises both.
- **Paseo plugin SDK** — the plugin manifest/layout (`paseo-plugin.json`,
  `index.server.ts`, `defineRpc`) follows the installed `paseo-agent-team`
  plugin (MIT) as a format reference. https://github.com/getpaseo

## Ideas borrowed with credit

- The general shape of an autonomous multi-agent harness (roles, prompts,
  per-agent models, tool loops, sub-agents) is informed by open-source agent
  harnesses including **opencode** (MIT) and the broader agent-SDK ecosystem.
  No opencode source code is copied into Roost; only the common patterns
  (tool-call loop, system-prompt structure, permission gates) are shared.
- Progressive tool discovery (a catalogue first, then list, then describe, then
  call) follows the direction of MCP tool-search / deferred-tool designs.
- Tiered memory compression and decay borrow from common memory-aging designs in
  the agent literature; the implementation here is original.

## Libraries (installed dependencies)

| Library | Licence | Use |
|---|---|---|
| FastAPI, Starlette, Uvicorn | MIT / BSD-3-Clause | HTTP API, SSE, WebSocket |
| httpx | BSD-3-Clause | provider and web HTTP client |
| Pydantic, pydantic-settings | MIT | config models |
| PyYAML | MIT | `roost.yaml` |
| SQLite (stdlib) + FTS5 | Public domain | feed, summaries, memory |
| tiktoken | MIT | token counting (`cl100k_base`) |
| mcp | MIT | MCP client (progressive discovery) |
| agent-client-protocol | Apache-2.0 | ACP endpoint |
| rich | MIT | CLI table output |
| numpy | BSD-3-Clause | optional numeric helpers |
| sse-starlette | BSD-3-Clause | (available for SSE; Roost streams directly) |
| websockets | BSD-3-Clause | WebSocket transport (uvicorn) |

Development: pytest, pytest-asyncio, ruff.

## LLM endpoints used for validation

- Local **LiteLLM** proxy (`http://127.0.0.1:4000`) fronting **DeepSeek-Flash**
  for the live tests and room runs. MiniMax models were available for advisory
  reasoning but were not required for the implementation (see
  `.claude/jam/NOTES.md` for any calls made).

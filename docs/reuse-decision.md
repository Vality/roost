# Reuse decision — why Roost is not a fork of an existing harness

The original brief asked to "feel free to base code on existing harnesses if they
have permissive OSS licences (eg opencode) to not replicate all the basic
functions if you don't need to", and requirement 45 asks for a short design note
explaining that choice. This is that note.

## Decision

**Roost is written from scratch** (AGPL-3.0-or-later), reusing protocols, conventions and
libraries rather than vendoring or forking a harness body. No source code from
opencode or another harness is copied in; the patterns that are shared are the
common ones of the agent ecosystem (a tool-call loop, a system-prompt layout,
tool permission gates), credited in `CREDITS.md`.

## What was reused

| Kind | What | How it is used |
|---|---|---|
| Protocol | **Agent Client Protocol (ACP)** + `agent-client-protocol` SDK (Apache-2.0) | `roost acp` implements the ACP `Agent` interface (stdio + unix socket); editor/harness clients can connect to Roost |
| Protocol | **Model Context Protocol (MCP)** + `mcp` SDK (MIT) | `mcp_*` tools use progressive discovery (catalogue → list → describe → call) over stdio/SSE/streamable-http |
| Convention | **Agent Skills** (`SKILL.md` folders with front matter) | `skills.py` discovers `SKILL.md` skills from configured dirs, with per-bird allowlists and progressive load |
| API shapes | **OpenAI Chat Completions** and **Anthropic Messages** | `providers.py` normalises both to one `ModelTurn`; LiteLLM sits in front of either |
| Client SDK | **Paseo plugin SDK** — `@getpaseo/plugin`, `@getpaseo/client`, `@getpaseo/protocol`, `@getpaseo/relay` 0.13.0 (from npm) | `paseo-plugin/` uses `defineRpc`, `useRpc`, host settings and the workspace panel API; see `paseo-plugin/README.md` |
| Libraries | FastAPI, Uvicorn, httpx, Pydantic, PyYAML, tiktoken, SQLite/FTS5, pytest, ruff | see the table in `CREDITS.md` |

Ideas borrowed with credit (not code): the shape of an autonomous multi-agent
harness informed by **opencode** (MIT) and the broader agent-SDK ecosystem; the
tool-search / deferred-tool direction for progressive MCP discovery; common
memory-decay and tiered-compression designs.

## Why not fork opencode (or another harness)

1. **The product shape is different.** opencode (and most coding harnesses) is a
   *single-user, single-session* coding agent with a TUI/client and a provider
   layer. Roost is a *persistent multi-agent room*: many long-lived birds with
   their own roles, models, schedules, shifts, memory, task board, blog and
   approvals, driven by a scheduler and exposed as an API/ACP server. The core
   of Roost — `scheduler`, `shifts`, `memory`, `summaries`, `blog`, `ssh`,
   `auth`, `health` — has no counterpart in a chat-loop harness to fork.
2. **The code that would have been reused is small.** What a harness actually
   shares is a provider normaliser and a tool-call loop. In Roost those are
   `providers.py` (~450 lines) and `runner.py` (~500 lines). Reworking
   opencode's TypeScript/Bun code or another Python harness's session model to
   fit Roost's store, permissions, sandbox and ACP would have cost more than
   writing these two modules directly — and would have inherited a client
   architecture (TUI, LSP, plugin host) Roost does not need.
3. **License and maintenance.** opencode is MIT, so it was permitted; but a fork
   would tie Roost to a fast-moving upstream, and the divergence would be large
   enough that upstream fixes would rarely apply. A clean implementation with an
   explicit credits file keeps the licence story simple (AGPL-3.0 across the tree,
   plus the clearly attributed Apache-2.0/MIT SDKs).
4. **Conventions matter more than body.** The brief's real intent — "respect
   skills and other common conventions of those ecosystems where reasonable" — is
   met by *following* ACP, MCP, Agent Skills and the two provider API shapes,
   which is what makes Roost pluggable into existing clients rather than locked
   to one harness's internals.

## What a future fork/adapter could reuse

- **Paseo**: `paseo-plugin/` is already the client integration path (11 RPCs,
  tabbed workspace panel).
- **ACP clients (editors, harnesses)**: `roost acp` (stdio or unix socket) is the
  adapter surface for an existing harness to drive Roost as an agent.
- **Chat networks**: `src/roost/bridge.py` (the optional chat-client bridge — IRC
  and Telegram kinds) is a thin
  adapter over the same `Roost.post_message` / event stream any other chat
  integration would use.
- **MCP / Agent Skills**: both ecosystems are consumed as-is, so any MCP server
  or `SKILL.md` skill works without changes.

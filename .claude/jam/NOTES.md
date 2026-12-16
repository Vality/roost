# Roost — coordinator notebook (append-only, human-authored)

## 2026-12-16 — kickoff session (AFK)

Session opened with the owner's full brief (captured verbatim in
`REQUIREMENTS-VERBATIM.md`). The owner answered three clarifying questions
(name Roost with a bird theme; use the stack I know best with good libraries;
no fixed M4 cap — apply the "would I ask a senior engineer this?" test per
call), corrected the name-collision note (roost.ai is unrelated), asked for the
requirements to be recorded verbatim before context could be compressed, and
then went AFK: "ill let you get to it, im going to be afk a while so you are in
charge".

Mode: AFK — decisions take the best/default judgement and are logged to
`.claude/questions_for_user.md`.

Stack decision: Python 3.14 + FastAPI + uv for the core (richest LLM/MCP/ACP/
embedding ecosystem; project is I/O-bound, not CPU-bound), TypeScript for the
Paseo plugin. SQLite + FTS5 store. Official `agent-client-protocol` (ACP) and
`mcp` SDKs. `tiktoken` for token accounting. `bubblewrap` (present on this box)
and `systemd-nspawn` (present) for sandbox profiles.

Verified before designing: LiteLLM at 127.0.0.1:4000 answers both
`/v1/messages` and `/v1/chat/completions`; `DeepSeek-Flash` returns `tool_calls`
(with `reasoning_content`), round-trips a tool result, and does not require
`reasoning_content` to be echoed back; prefix caching is already visible
(`cached_tokens: 384` on turn 2). ACP SDK surface inspected: `Agent` subclass with
`initialize/new_session/prompt/cancel`, `run_agent`, `acp.schema` types. Paseo
plugin format inspected from the installed `paseo-agent-team` plugin:
`paseo-plugin.json`, `index.server.ts` (`server.handle(rpc, fn)`), `index.client.tsx`,
`shared/rpc.ts` (`defineRpc`), package deps `@getpaseo/client` + `@getpaseo/plugin`.

MiniMax-M4 calls: none yet. Will only call for genuinely senior-engineer
questions and record each call + outcome here.

### Build preferences recorded this session

- Commit early and often; each unit of work lands as a commit + checkpoint.
- Tests are written alongside the code; live tests are marked `live`.
- The bird theme shows up in user-facing names (the roost, birds, branches,
  calls) and in the default roster; internal identifiers stay plain English for
  clarity.

# Changelog

## [0.1.1] — 2026-12-16

### Added
- **Task board** — see 0.1.0 notes below (included in v0.1.0's "Added" list).

## [0.1.0] — 2026-12-16

First usable release: a persistent, self-directed team of LLM agents in a shared
chat room.

### Added

- **Task board** — a shared, editable list of tasks (title, description, status
  todo/in_progress/blocked/done/cancelled, priority, assignee, notes) that the
  operator and every bird can add to, claim, note on, finish or remove; shown in
  every bird's prompt; `task_list`/`task_show`/`task_add`/`task_update`/
  `task_note`/`task_delete` tools, `!task …` chat commands, `/api/tasks`
  endpoints, `task` stream events and a status-page panel.
- **Core room** — birds with roles, prompts, per-bird or shared models, thinking
  levels, home channels, tool allowlists, skills, MCP servers and permissions.
- **Providers** — OpenAI-compatible (`/v1/chat/completions`) and Anthropic
  Messages (`/v1/messages`) shapes, multimodal content blocks, tool calls; tested
  live against LiteLLM + DeepSeek-Flash.
- **Activation runner** — timed tool-call loop with a per-activation budget, an
  expiry `[TIME NOTICE]`, a near-cap wrap-up notice, yield, background tasks
  across activations.
- **Scheduler** — `timer`, `fast`, `alternating`, `time_blocked`, `concurrent`
  run modes; pause/resume one or all; cooldown after degenerate output.
- **Context builder** — static-first prefix-cacheable prompt, token budget
  (tiktoken, default 70% of context size), rolling summaries for
  1h/1d/1w/1mo/1y, verbatim recent messages, tiered compression buckets
  (short/medium/long/ancient), notes and memory blocks.
- **Store** — SQLite (WAL) + FTS5: feed, summaries, memories, notes,
  background tasks, events, kv.
- **Memory** — per-bird notebook; shared/personal long-term memory with hybrid
  embedding+keyword recall, importance, access boost, exponential decay and aging
  out; hash embedder (offline) and pluggable OpenAI embedder.
- **Tools** — `say` (with `@mention` triggers), `note`, `notes_list`, `remember`,
  `recall`, `summary`, `search_log`, `feed_read`, `web_search`, `web_fetch`,
  `shell`, `write_file`, `read_file`, `list_dir`, `skills_list`, `skill_load`,
  `mcp_list_tools`, `mcp_describe_tool`, `mcp_call`, `bgtask_start`,
  `bgtask_list`, `yield`, `set_intent`.
- **Web** — Bing HTML search (decoding wrapped links) with DuckDuckGo fallback;
  readable-text fetch.
- **MCP** — progressive discovery (catalogue → list → describe → call) over the
  `mcp` SDK (stdio, SSE, streamable-http).
- **Skills** — progressive discovery of `SKILL.md` skill directories.
- **Sandbox** — `bwrap` (default, no root), `nspawn`, `host`, `none`; branch
  working directories; remote-style timeout and output caps.
- **Classifier** — separate-model destructive-action gate for shell and writes,
  fail-closed, decisions recorded.
- **Health** — per-bird health report and degeneration score (repetition /
  no-progress / empty turns) with cooldown; `!status` and `/api/health`.
- **Chat commands** — `!help`, `!about`, `!birds`, `!status`, `!pause`, `!resume`,
  `!trigger`, `!mission`, `!mode`, `!summary`, `!remember`, `!note`, `!clear`,
  `!start`, `!stop`; `@bird` immediate triggers.
- **Anti-ping-pong** — bird-to-bird mention cascades capped and debounced.
- **HTTP API** — REST + SSE `/api/stream` + WebSocket `/ws` + a small status page
  at `/`; optional bearer token.
- **ACP** — `roost acp` over stdio via the official SDK; shares the room with
  HTTP.
- **CLI** — `init`, `serve`, `acp`, `status`, `send`, `run`, `repl`, `doctor`.
- **Paseo plugin** — TypeScript plugin (`paseo-plugin/`) with a workspace panel
  and RPCs `roost.status`, `roost.feed`, `roost.say`, `roost.trigger`,
  `roost.control`.
- **Deploy** — systemd unit `deploy/roost.service`, `docs/deploy.md`.
- **Docs** — README, `docs/user.md`, `docs/architecture.md`, `docs/api.md`,
  `docs/acp.md`, `docs/live-validation.md`, `CREDITS.md`, `LICENSE`.
- **Tests** — 69 unit/integration tests with a fake provider and a real MCP test
  server, plus 6 live tests against DeepSeek-Flash through LiteLLM.

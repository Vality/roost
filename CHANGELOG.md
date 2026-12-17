# Changelog

## [0.2.0] — 2026-12-16

### Added

- **Identity & permissions (`auth.py`)** — roles `viewer < member < operator < admin`
  with capabilities; password login (`!login`, `/api/login`) verified against a
  salted scrypt hash and then forgotten (never stored or kept); operator key
  (`server.token` / `ROOST_TOKEN` / `server.operator_key_env`, ACP `initialize`
  meta `key`); OS-user identity over an ACP unix socket (`SO_PEERCRED`); sessions
  via `X-Roost-Session` / `?session=`; `!whoami`, `!logout`, `!users`; HTTP routes
  capability-gated (`/api/ssh*`, `/api/blog*` approve, `/api/shifts` ops).
- **Model shifts (`shifts.py`)** — sets of birds with only the active set running;
  inputs for off-shift birds are queued and delivered on rotation; policies
  `rotate`, `vote` (end-of-block, critical-mass tool calls, no self-election twice
  in a row), `election` (every bird votes on its own model sequentially) and
  `scheduled`; `shift_status`/`shift_vote` tools, `!shift` commands, `/api/shifts*`;
  every prompt knows the active shift and time until the next one.
- **Classifier discovery hints** — on a safe verdict the classifier may attach an
  optional one-line hint about a tool the bird overlooked; stored per bird and
  shown once in its next prompt.
- **SSH key borrowing (`ssh.py`)** — `ssh_hosts` / `ssh_run` tools; the operator
  approves one-off or for a time window (`!ssh approve <id> [15m]`, `/api/ssh/*`);
  the key is copied to a 0600 temp file for `ssh -i`, the command runs detached as
  a background task with a timeout, output is delivered via `bgtask_list`.
- **Blog (`blog.py`)** — `blog_draft`/`blog_list` tools; drafts are pending until
  the operator annotates (`!blog note` / approve annotation), approves or rejects;
  approval exports markdown with YAML front matter to `blog.output_dir` and runs
  `blog.generator_command`; optional reminder in prompts after `interval_seconds`
  + `grace_seconds`; `!blog` commands and `/api/blog*` endpoints.
- **Team builder (`setup.py`)** — a one-off steward interview (`roost setup` or
  `!setup`) that produces a draft config, validates it and repairs it on request,
  then writes it atomically with a `.bak.<timestamp>` backup.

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

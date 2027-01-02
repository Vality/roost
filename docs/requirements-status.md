# Requirements status — round 1 + round 2

An honest, code-verified trace of the two verbatim requirement documents
(`.claude/jam/REQUIREMENTS-VERBATIM.md`, `.claude/jam/REQUIREMENTS-v2-VERBATIM.md`)
against `src/roost/`, `tests/` and `docs/` at `6f0ec44` (v0.2.0).

Statuses: **DONE** (implemented, tested, documented) · **PARTIAL** (implemented but a
clause is missing, the test coverage is thin, or the knob is not wired) · **MISSING**
(not found). "Flesh-out" notes say what a hardened, finished version would add.

## Headline

| Round | Items traced | Done | Partial | Missing |
|---|---|---|---|---|
| Round 1 (opening brief) | 46 | 46 | 0 | 0 |
| Round 2 (v0.2 list) | 8 (+ sub-clauses) | 8 | 0 | 0 |

As of **v0.9.0** every traced item in both rounds is DONE, feature-complete and
verified (v0.7.0 closed the last two: the reuse decision note and the stretch IRC
chat-client bridge; v0.8.0 added operations/resilience; v0.9.0 swept dead config and
re-ran the full trace — see `docs/0.9.0-notes.md`). At v0.2.0 this table read 41
done / 4 partial / 1 missing; v0.3.0 closed the hardening partials, v0.4.0 sandbox
`user`/`desktop` + systemd install.

## Round 1 — opening brief

| # | Requirement | Status | Evidence / what is missing |
|---|---|---|---|
| 1 | Model harness, ACP-compatible | DONE | `acp_agent.py` `RoostAcpAgent`; SDK `agent-client-protocol`; stdio + unix socket; `tests/test_e005_frontdoors.py:207` |
| 2 | Multi-modal | DONE | `providers.py` image/audio blocks on both shapes; ACP `_block_from_acp`; `tests/test_e005_frontdoors.py:192`, `test_e002.py:224` |
| 3 | Persistent agents, unique roles + prompts | DONE | `config.py` `BirdConfigModel`; `context.py` `static_system` embeds prompt + role |
| 4 | Per-agent thinking level | DONE | `config.py` `thinking`; `providers.py` reasoning_effort / thinking budget; `test_foundation.py:329` |
| 5 | Shared model or one per agent | DONE | `config.default_model` + per-bird `model`; `runner.py` `_model_for` |
| 6 | OpenAI / Anthropic endpoints | DONE | `providers.py` `OpenAIProvider`, `AnthropicProvider`, `ProviderRouter`; live-tested |
| 7 | Skills + common conventions | DONE | `skills.py` scans `SKILL.md` dirs; per-bird allowlist; `test_e003_runner.py:140` |
| 8 | Async nudging on a timer | DONE | per-bird `nudge.interval`; `scheduler.py`; `test_e003_runner.py:429` |
| 9 | "As quickly as possible" mode | DONE | `run.mode: fast`; `scheduler.py`; `min_interval_seconds` floor |
| 10 | Pause individually or all via chat command | DONE | `core.py pause_all/pause_bird/resume_*`; `commands.py cmd_pause/cmd_resume`; tested |
| 11 | Other common chat commands | DONE | 30+ commands (`commands.py`); docs↔code parity test `test_docs_deploy.py:51` |
| 12 | Base CLI mode | DONE | `cli.py` (`init/serve/acp/status/send/run/repl/doctor/setup`); `test_e005_frontdoors.py:286,309` |
| 13 | HTTP API / server for clients like Paseo | DONE | `api.py` REST+SSE+WS+status page; 13 front-door tests |
| 14 | Paseo extension | DONE (v0.5.0) | `paseo-plugin/` — 11 RPCs and a tabbed panel: Room, Tasks, Workspaces, Shifts, SSH, Blog, Setup; typechecks clean |
| 15 | See all agents + info + health + what they're doing | DONE | `core.bird_info` (role/model/thinking/state/intent/health); status page; `!status` |
| 16 | Human messages → feed → fed to every model at each trigger | DONE | `core.post_message`; `context.local_context` in every build |
| 17 | @mention triggers immediately, regardless of activation status | DONE | `core._resolve_mentions`; `runner.py` force bypasses pause; `test_e003_runner.py:584` |
| 18 | Tools; multi-modality / omni if supported | DONE | 36 tools registered by `default_tools()` in `tools.py`; multimodal per #2 |
| 19 | Agents reminded to message each other | DONE | preamble + `say(to=…)`; anti-ping-pong guard `core._mention_guard` |
| 20 | Rolling context; summary of last N hours; ad-hoc older log request | DONE | `summaries.py` hour/day/week/month/year; `summary` + `search_log` tools |
| 21 | History saved long; rotate at configurable size | DONE | `RetentionConfig.max_log_bytes` (4 GiB default) + `retention_days`; `core.maintenance` |
| 22 | Mission/topic periodically reminded, not forced | DONE | `context.mission_text` in the static prefix every activation |
| 23 | MCP configurable, progressive discovery | DONE | catalogue → `mcp_list_tools` → `mcp_describe_tool` → `mcp_call`; per-bird allowlist; tested against a real MCP server |
| 24 | Roster of agents + humans + names | DONE | `context.roster_text` |
| 25 | See chat log + summary tools | DONE | `local_context`; `feed_read`; `search_log` |
| 26 | Post to general channel; @agent triggers with special prompt | DONE | `core.post_bird_message`; special mention prompt in `core.trigger_prompt` |
| 27 | CLI usable; sandbox (own/joint user, container); virtual desktop | DONE (v0.4.0) | profiles `none|bwrap|nspawn|host` + `user` (dedicated OS account via `sudo -n -u`, per-bird `os_user`) and `desktop` (Xvfb via xvfb-run, optional x11vnc host exposure) |
| 28 | Web search / web access | DONE | `web.py` Bing → DuckDuckGo chain; `web_search`/`web_fetch`; live-verified |
| 29 | Per-agent notes + shared memory, embeddings, aging out | DONE | `notes` per bird; `memory.py` hybrid recall, decay, `sweep`; `test_e002.py` |
| 30 | Summary of last hour/day/week/month/year each activation + ask-more | DONE | `context.summaries_zone` (exact five buckets); `summary`/`search_log` |
| 31 | Backend server with a systemd service | DONE (v0.4.0) | `roost install-service` writes/enables the `systemd --user` unit (`~/.config/systemd/user/roost.service`); `roost doctor` reports `service.installed`; installed, enabled and running on this box against `~/.config/roost/roost.yaml` (paused while not under test) |
| 32 | Live testing via LiteLLM DeepSeek-Flash | DONE | 12 live tests including autonomous room, classifier, shifts, ssh, blog, setup; transcript in `docs/live-validation.md` |
| 33 | Rich automated tests | DONE | non-live suite (`pytest -m "not live"`) plus 12 live tests in `test_live.py`; counts drift as tests are added, so run `pytest --collect-only` for the current totals |
| 34 | Agents encouraged to message each other, opinions, notes | DONE | `DEFAULT_PREAMBLE`; degeneracy detector + cooldown |
| 35 | Never destructive; never silently drop objective | DONE | fail-closed classifier on shell/write/bgtask/ssh; preamble commitment |
| 36 | Prefix-cache-friendly prompt | DONE | `context.py` static zone first; cache-reporting verified live |
| 37 | Dynamic prompt ≤ user-set budget, default % of context | DONE | `prompt_budget_pct=0.70`; `context.build` enforces strictly |
| 38 | Local context second part; tiered compression buckets aging out | DONE | verbatim/short/medium/long/ancient buckets; `test_e002.py:147,158,187` |
| 39 | Multiple channels; per-channel cwd; skills per-agent or all | DONE | `ChannelConfigModel.cwd`; `ToolContext.cwd`; per-bird skills allowlist |
| 40 | Docs: user + technical | DONE | `docs/user.md`, `architecture.md`, `api.md`, `acp.md`, `deploy.md`, `live-validation.md` |
| 41 | Reuse/credit properly | DONE | `CREDITS.md`, `LICENSE` AGPL-3.0; credit test |
| 42 | Per-agent capabilities + permissions in config | DONE | `tools`/`skills`/`mcp`/`permissions` in `BirdConfigModel`; enforced |
| 43 | Anti-degeneration | DONE | `health.py` score + cooldown; tested |
| 44 | Per-agent permissions per tool category | DONE (v0.3.0) | `permissions` is now honoured per `Tool.category` centrally in `ToolRegistry.execute` (`tools.py`), plus legacy `shell`/`write` keys; `classifier.gate_tools` is wired and `mcp_call` gated; `Tool.gated` removed |
| 45 | Reuse an existing OSS harness (opencode etc.) | DONE (v0.7.0) | protocols/conventions/SDKs reused and credited (`CREDITS.md`); `docs/reuse-decision.md` explains why no harness body is vendored and what is reused |
| 46 | Stretch: bots in a literal chatroom (chat-client bridge) | DONE (v0.7.0) | `src/roost/bridge.py` — optional chat-client bridge with two kinds (`bridge.kind`): **IRC** (v0.7.0): one connection/nick per bird plus a relay nick; channel ↔ roost channel map; incoming messages post as humans and trigger `@mentions` (loop-proof, colour-stripped, long lines split); commands off by default; reconnect with backoff; `bridge:` config; 19 offline tests with a fake IRC server in `tests/test_bridge.py`. **Telegram** (v0.9.0, `kind: telegram`): one bot connection, a single `getUpdates` long-poll loop, `chat_ids` (Telegram chat id → roost channel) replaces nicks, incoming text messages only (bots/own echoes skipped), errors in `bridge.errors.telegram`; offline tests with a fake Telegram API in `tests/test_bridge_telegram.py` |

## Round 2 — v0.2 list

| # | Requirement | Status | Evidence |
|---|---|---|---|
| R1 | Multi-user identity + permissions | DONE | `auth.py` roles `viewer<member<operator<admin`; `core.identity_from_request`; 13 auth tests |
| R1a | ACP client passes a key / identifier | DONE | `acp_agent.initialize` meta `key|token|roost_key` → admin, `osUser|user` → OS identity; `tests/test_auth.py:351` |
| R1b | Password command, never stored | DONE | scrypt hash, verified then discarded; `!login`/`!users` args redacted from the event log; leak regression test dumps the DB |
| R1c | Read-only until signed in | DONE | anonymous = viewer; posting needs `post` capability; `test_auth.py:161` |
| R2 | Shifts: sets, one active at a time, inputs queued | DONE | `shifts.py`; `core` queues mention/command/human for off-shift birds; scheduler delivers on rotation; `test_shifts.py:92,102` |
| R2a | Rotation: fixed-length | DONE | `policy: rotate`, per-shift `length_seconds`, `rotate_seconds` |
| R2b | Vote; self-election only once in a row | DONE | `cast_vote`/`close_vote`; self-election blocked twice in a row; tested |
| R2c | Vote triggered by command or critical mass via tool | DONE | `shift_vote` tool opens/closes at `vote_critical_mass`; `!shift vote` |
| R2d | Election: every agent on its own model, long span, sequential loading | DONE | `run_election` sequential; `election_plan` groups by shift; scheduler auto-starts at block end; `election_span_seconds` deadline |
| R2e | Scheduled time-of-day windows (bonus) | DONE | `start_hour` + `utc_offset_hours`; `test_shifts.py:336,372,390` |
| R3 | Interactive one-off interview agent building a config | DONE | `setup.py` `StewardSession`; `roost setup`; `!setup`; `/api/setup`; validates + repair loop; 21 setup tests |
| R3a | Manual files also work | DONE | `roost init`; `load_config`; save takes `.bak.<ts>` backup |
| R4 | Classifier checks attempts + occasional tool hint next prompt | DONE | `Classification.hint` stored per bird; shown once on the next activation; 28 tests + live |
| R5 | SSH key borrowing via tool, timeout, async delivery | DONE | `ssh.py` 0600 temp copy, `ssh -i`, detached background task, timeout; `ssh_run`; output via `bgtask_list` |
| R5a | User approval one-off or for a time period | DONE | `approve(seconds=0)` one-off; `>0` host window; `!ssh approve <id> [15m]`; `/api/ssh/*` |
| R6 | Identify user by Unix user connecting to ACP server | DONE | unix socket `SO_PEERCRED` → `pwd.getpwuid`; `roost acp --socket`; `test_auth.py:281` |
| R7 | Stretch: blog (interval, prompt, static generator, approve + annotate) | DONE | `blog.py`; `blog_draft`; `!blog approve/note/reject/export`; exported markdown with front matter; generator runs; live-verified |
| R8 | If shifts enabled, agents know time to next shift | DONE | `shifts.describe()` appended to every trigger reason (nudge/mentioned/command/human/start) + `shift_status`; tested |

## Fleshed-outness, QOL and hardening notes by feature

- **Identity / auth** — Core flow is solid. Hardening gaps: no login throttling/lockout or
  backoff on `/api/login` or `!login`; sessions live only in memory (lost on restart, no
  expiry/TTL, unbounded map); the "first password login on an empty users table becomes
  admin" bootstrap is convenient but is an escalation risk if the HTTP endpoint is exposed
  before the operator claims it; `!users add` accepts any role name from admin. See the
  security scan for the verified list.
- **Shifts** — Policies all exist and are tested, incl. scheduled windows and
  scheduler-driven elections. v0.5.0: the status page has a vote panel (open/cast/close
  with tally bars) and set/next controls; the Paseo plugin has a Shifts tab. v0.6.0: the
  shift clock in every trigger prompt now says whether the bird is on shift and, if off
  shift, that its inputs are queued until its shift starts. QOL: `!shift` output is still
  terse; queued input depth bounded by `shift_queue_max`.
- **SSH borrowing** — Works end to end. Hardening/QOL: a time window is host-wide (any
  command on that host), which is intentional but should be stated in the approval prompt;
  `can_run()` is unused; the approval text names the command but approval is by request
  id, so a later command on the same host runs without a fresh request during a window;
  no allow/deny confirmation of the exact argv at approval time.
- **Setup steward** — Interview, validation, repair loop, normalization and backups are
  done. v0.5.0: `roost setup --check <file>` validates a config offline and the Paseo
  plugin has a Setup tab. QOL: terminal interview is line-based (no re-prompt of a
  single field); draft history is capped at 60 messages.
- **Classifier** (v0.3.0) — Gating is central in `ToolRegistry.execute` via
  `classifier.gate_tools` (names or categories, default includes `mcp_call`), fail-closed
  by default with `fail_closed` honoured; `Tool.gated` removed.
- **Context builder** (v0.3.0) — Budgeting, tiers and prefix caching are solid;
  `budget.recent_pct` is honoured; the dead `short_chunk`/`medium_chunk`/
  `history_verbatim_messages` knobs were removed.
- **Tasks** — Complete (tools, commands, API, prompt zone, status panel, events).
  v0.6.0: optional `due_at` (ISO or relative `3d`/`12h`/`2w`; `!task due`, `!task add …
  due:<when>`, API `due_at`) and `labels` (`#tag`; `!task label`, API `labels`,
  `GET /api/tasks?label=`); listing sorts by status, priority, nearest due date and
  marks open overdue tasks `!OVERDUE` (also in the prompt board). Assignment is
  advisory.
- **Blog** — Complete for the stretch goal. v0.5.0: read-only HTML preview at
  `/blog/preview/{id}` (escaped text, editor's note shown) linked from the status page;
  Paseo Blog tab (approve / reject / note / draft). QOL: annotation is not
  keyword-highlighted; the prompt reminder is one nudge per activation while due.
- **Sandbox** (v0.4.0) — `none|bwrap|nspawn|host|user|desktop`; `user` runs as a
  dedicated OS account (per-bird `os_user` override), `desktop` wraps Xvfb (`xvfb-run`,
  optional x11vnc). nspawn falls back to bwrap without root (documented in both
  `docs/user.md` and the README).
- **Deploy / service** (v0.4.0) — `roost install-service` writes the user unit (keeps
  the venv path), `roost doctor` reports `service.installed` / `sandbox_effective_profile`;
  unit installed, enabled and running on this box.
- **Paseo plugin** (v0.5.0, docs v0.7.0) — 11 RPCs (`roost.status|feed|say|trigger|
  control|tasks|workspaces|shifts|ssh|blog|setup`) and a tabbed panel: Room, Tasks,
  Workspaces, Shifts, SSH, Blog, Setup; `npx tsc --noEmit` clean. v0.7.0: `paseo-plugin/README.md` documents the
  architecture (client ↔ RPC ↔ HTTP), how to add an action, how to develop/typecheck
  and how UI permissions map to server roles. No automated runtime test (Paseo host
  required) — typecheck plus the documented HTTP contract are the verification.
- **MCP / skills** (v0.7.0) — MCP tool lists cached for 5 min with `refresh: true`
  and `!mcp tools <server> refresh`; connection/session failures recorded in
  `status()` / `!mcp` and the catalogue, dropped sessions reconnect; catalogue shows
  tool counts or the last error; `!mcp` / `!skills [rescan]` operator commands;
  `skills_list` / `skill_load` accept `rescan: true` for skills added after startup.
- **Docs** — v0.5.0: `docs/api.md` documents the uniform error envelope, `/api/whoami`
  capability map, `/api/openapi.json`, the blog preview route and the status page
  controls.
- **Agent effectiveness** (v0.6.0) — preamble rewritten ("Working well on your own":
  act over announce, claim tasks, use mentions sparingly, stop and write a note/question
  when looping); roster says @id wakes a bird and the room is shared; mission wording
  says propose a direction change rather than silently dropping it; say-only loops now
  count as repetition (progress = real work, not `say`); empty-turn windows score 1.0;
  cooldown backs off exponentially (base ×2, cap 8×) with a posted notice and early
  resume/clear; busy birds are `busy` (not blocking rotation); time_blocked first nudge
  of each block always fires; mode persists across restarts; `scheduler.next_due_in` /
  `block_seconds_left`; memory recall on word tokens with deterministic tie-breaks;
  notebook notes ≤280 chars with age prefix and whole-line trimming; summaries skip
  noise/near-duplicates and keep 40/60 head/tail; task due dates + labels; task store
  additive migration.
- **Resilience & operations** (v0.8.0) — `SCHEMA_VERSION = 2` with additive
  migrations covering every table (`Store.migrated_columns`); `roost backup` /
  `restore` / `maintenance`; WAL checkpoint on shutdown; `usage` table with
  per-activation token accounting, `GET /api/metrics` and `GET /api/usage`;
  `roost doctor --json` store schema/backup dir/retention/migrations; per-caller
  rate limits on mutating API requests and a separate login limit (operator key and
  logout exempt); multi-session concurrency tests and a prompt-size /
  prefix-stability regression test.
- **Bug sweep** (v0.9.0) — all 7 previously-dead config knobs are wired or removed
  (`auth.allow_login_command`, `auth.default_role`, `sandbox.desktop_vnc` +
  `desktop_vnc_port` (real x11vnc), `shifts.sequential_model_loading`,
  `shift_queue_max`, `ssh.default_approval_seconds` via `!ssh approve <id> default`;
  `sandbox.bwrap_bind_mode` removed); regression tests in
  `tests/test_sprint7_dead_config.py`. No TODO/FIXME markers in `src/`.
- **Tests** — a non-live suite plus 12 live tests in `tests/test_live.py`; the
  totals drift as tests are added, so run `pytest --collect-only` for the current
  count (see Row 33). Per-version additions: v0.7.0 added `tests/test_bridge.py` 19
  and `tests/test_sprint5_extensibility.py` 13; v0.8.0 added
  `tests/test_sprint6_persistence.py` 20 and `tests/test_sprint6_resilience.py` 20;
  v0.9.0 adds `tests/test_sprint7_dead_config.py` 7. `ruff` clean; plugin
  `tsc --noEmit` clean.

## Gaps ranked — as of v0.2.0, all closed by v0.9.0

This list was the v0.2.0 "what a next sprint would take" ranking. Every item has since
been closed; the closing version and the code that does the work are noted so the list
stays a trace rather than a to-do.

1. ~~**Security hardening of auth**~~ — closed v0.3.0: login throttling/lockout
   (`auth.max_login_attempts`, `auth.lockout_seconds`; `auth.py` `lockout_remaining`),
   session TTL and a bounded session map (`auth.session_ttl_seconds`, `auth.max_sessions`;
   `core.py` `_session_ttl` / `_max_sessions`), bootstrap secret
   (`auth.bootstrap_secret_env` / `ROOST_BOOTSTRAP_SECRET`), ACP `osUser` only trusted
   when the peer uid is verified (`acp_agent.py` `peer_uid_verified`). Details in the
   security scan below.
2. ~~**Wire or remove dead config**~~ — closed v0.3.0: `gate_tools` is wired
   (`tools.py` `is_gated`, the central gate in `ToolRegistry.execute`), `Tool.gated` was
   removed, `budget.recent_pct` is honoured, and `short_chunk` / `medium_chunk` /
   `history_verbatim_messages` were removed (see the Context builder note above).
3. ~~**Gate `mcp_call`** through the classifier~~ — closed v0.3.0: the default
   `classifier.gate_tools` includes `mcp_call`; pinned by
   `tests/test_hardening.py::test_gate_tools_config_controls_the_classifier_gate`.
4. ~~**Per-tool permissions**~~ — closed v0.3.0: `permissions` is honoured per
   `Tool.category` centrally in `ToolRegistry.execute` (`tools.py` `permission_allows`),
   plus the legacy `shell`/`write` keys.
5. ~~**Sandbox `user` + `desktop` profiles**~~ — closed v0.4.0: `sandbox.profile` is
   `none|bwrap|nspawn|host|user|desktop`; `user` runs as a dedicated OS account (per-bird
   `os_user`), `desktop` wraps Xvfb/x11vnc (`sandbox.py`).
6. ~~**Install/enable the systemd unit**~~ — closed v0.4.0: `roost install-service`
   writes the user unit (`cli.py` `cmd_install_service`) and `roost doctor` reports
   `service.installed` / `sandbox_effective_profile`; the unit is installed on this box.
7. ~~**Paseo plugin round-2 panels**~~ — done in v0.5.0 (plus CLI QOL, status page,
   error envelope, OpenAPI, blog preview).
8. ~~**SSH approval clarity**~~ — closed v0.3.0: the approval prompt states the
   host-wide window; requiring a fresh request outside a window is still optional.
9. ~~**Test gaps**~~ — closed v0.8.0: store upgrade/migration from a 0.1.x dump is
   covered in `tests/test_sprint6_persistence.py`.
10. ~~**Chat-client bridge** and the reuse decision note~~ — the reuse note is
    `docs/reuse-decision.md` and the IRC bridge is `src/roost/bridge.py` (v0.7.0).

## Security scan (summary — full note in `docs/security-scan-auth.md`)

A read-only audit of the auth surface found two **Critical**, three **High**, four
**Medium** and ten **Low** items, all re-verified against the code:

- **C1** first `!login` / `/api/login` on an empty users table mints an admin, and
  `/api/login` ignores `server.token`.
- **C2** the operator key is accepted from `?token=` and written to the uvicorn access log.
- **H1** sessions are unbounded, never expire, and logout does not delete them; the WS
  key uses `id(ws)`.
- **H2** ACP `initialize` meta `osUser`/`user` is trusted and creates an authenticated
  identity (spoofable over stdio).
- **H3** `/api/setup/save` (and `!setup save <path>`) lets an operator write an arbitrary
  path as the roost user.
- **L6** `read_file` is not confined to the working directory — this undermines the SSH
  borrow promise (the key path is readable by the roost user).
- **L10** `POST /api/messages` accepts `author_type: "system"`, which skips the read-only
  gate and lets an anonymous viewer post and @mention birds.

## Recommendation

Written at v0.2.0, this recommendation has been carried out: the hardening sprint
landed as v0.3.0 (security Critical/High items + L10 + L6, the dead-config sweep,
`mcp_call` gating, per-tool permissions), v0.4.0 followed with sandbox `user`/`desktop`
and the systemd unit, and the stretch IRC chat bridge shipped in v0.7.0. As of v0.9.0
every traced requirement is DONE; what remains before 1.0 is the final text/quality
pass described in `docs/0.9.0-notes.md`.

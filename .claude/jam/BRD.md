# Roost — Business Requirements Document

## 1. Executive summary

Roost is a persistent, self-directed multi-agent harness: a room ("the roost")
of differently-roled LLM agents ("birds") that share a chat feed, act
autonomously on a configurable cadence, remember over time, and are driven by a
human through chat commands, the HTTP API, ACP or a Paseo plugin. It backs onto
any Anthropic-Messages or OpenAI-chat-completions endpoint (tested against the
local LiteLLM).

## 2. Goals and non-goals

### Goals (in scope, success criteria)

- G1. A persistent room of ≥2 role-differentiated agents that act on a timer or
  as-fast-as-possible without being prompted. — *criterion: with the room running
  on a live endpoint and no user input, agents post messages and make progress
  over a configurable nudge interval.*
- G2. Chat commands and `@mentions` work from the feed: pause/resume one or all,
  trigger a bird immediately, set the mission, switch turn modes, and more. —
  *criterion: each command changes observable state and posts an acknowledgement.*
- G3. Each bird is configurable: role, prompt, model (shared or per-agent),
  thinking level, capabilities, permissions, tools, skills, MCP servers. —
  *criterion: a config round-trips and two birds can run different models.*
- G4. Context assembly respects a per-call prompt budget, is prefix-cache
  friendly (static-first), and keeps a small local context with tiered
  compression. — *criterion: prompt size ≤ configured cap on live calls;
  oldest content is demoted to coarser buckets before being dropped.*
- G5. History is durable and long-lived (SQLite + FTS5), with rolling summaries
  for 1h/1d/1w/1mo/1y and on-demand lookups into older periods. — *criterion:
  tools return summaries and search results for each period.*
- G6. Agents can use tools, MCP servers (with progressive discovery), web
  search, and a sandboxed shell. — *criterion: live tool call round-trips for
  each category.*
- G7. A destructive-action classifier gates shell commands and writes. —
  *criterion: a destructive command is blocked and a benign one passes.*
- G8. Memory: per-bird notes plus a shared fading long-term store. — *criterion:
  memory write/recall and aging behave per spec.*
- G9. Front doors: HTTP API (REST + SSE + WebSocket), ACP stdio endpoint, a CLI,
  and a Paseo plugin. — *criterion: an ACP client session and an HTTP client
  both drive the same room.*
- G10. Operating modes: per-activation time budget with expiry warning,
  alternating turns, time-blocked turns, concurrent, and background tasks. —
  *criterion: each mode is exercised by tests and observable in the feed.*

### Non-goals (explicit out of scope)

- A literal third-party chat-network bridge (IRC/Discord/Slack) in v0.1 — the
  abstraction is present, the adapter is later.
- A full virtual desktop (X/Wayland) for computer-use in v0.1 — the container
  profile and its interface are provided.
- Multi-host federation.
- Training or fine-tuning models.

## 3. Stakeholders

- Owner/maintainer (Vality): runs the roost, sets the mission, configures birds.
- Client users: Paseo or an editor via ACP; a human via HTTP/CLI.
- The birds themselves: software components with roles and objectives.

## 4. Personas

- **Operator** — starts the service, edits `roost.yaml`, watches the health view.
- **Collaborator** — chats in the feed, `@mentions` a bird, approves or blocks.
- **Client integrator** — connects Paseo/editor over API or ACP.

## 5. Functional requirements

| ID | Requirement | Priority | Acceptance |
|---|---|---|---|
| FR-001 | Config-driven room and birds (`roost.yaml`): roles, prompts, model per bird or shared, thinking level, permissions. | must | Loading a config yields a room whose birds expose those fields over the API. |
| FR-002 | Provider layer supports Anthropic Messages and OpenAI chat-completions over a base URL, with tool calls and multimodal content blocks. | must | A live DeepSeek-Flash call returns text and a tool call on the OpenAI shape; the Anthropic shape returns text. |
| FR-003 | Autonomous nudging per bird on a configurable cadence (timer or as-fast-as-possible), pause/resume one or all. | must | With the scheduler running and no user input, a bird posts within its interval; `!pause` stops it; `!resume` restarts it. |
| FR-004 | Chat feed: user messages land in the feed; every bird's prompt includes the feed; `@bird` triggers that bird immediately. | must | Posting a user message appends to the feed; an `@` command triggers the named bird out of cadence. |
| FR-005 | Chat commands: pause/resume (one/all), trigger, mission set, mode switch, status, help, summary, remember, and more. | must | Each command has a test asserting its state change and acknowledgement. |
| FR-006 | Prompt assembly: static-first prefix caching, per-call token budget (default % of context size), local context second part, tiered dynamic compression buckets. | must | Assembled prompt ≤ budget; compression demotes old messages across buckets in order. |
| FR-007 | Rolling summaries: last hour, day, week, month, year; tools to query a period and search. | must | Summary tool returns the bucketed summaries present; search tool returns matching events. |
| FR-008 | Durable log: SQLite + FTS5, long retention, configurable rotation/limit. | must | Messages survive restart; search finds old messages. |
| FR-009 | Tool system: built-in tools (message, notes, memory, summaries, web, shell, skills), progressive MCP discovery, progressive skills discovery. | must | Each tool executes; MCP list→describe→call discovery works against a test MCP server. |
| FR-010 | Sandboxed shell: host / bwrap / nspawn / none profiles; per-branch working directory; per-bird permission. | must | A shell command runs in the configured profile; cwd is the branch dir. |
| FR-011 | Destructive-action classifier: an independent model classifies shell commands and writes using recent context. | must | A destructive command is blocked; a benign one passes; classifier failure fails safe. |
| FR-012 | Memory: per-bird notes + shared long-term store with embeddings and decay/aging. | must | Write→recall works; an unaccessed memory decays and eventually ages out. |
| FR-013 | Run modes: activation time budget with expiry warning, alternating turns, time-blocked turns, concurrent; background tasks survive a sleep. | must | Each mode observable; a background task started in one activation is visible next activation. |
| FR-014 | Health/status view: per-bird state, last activity, current intent, degeneration score. | should | `GET /health` and `!status` report per-bird health. |
| FR-015 | Degeneration detection: repetition/loop detector trips cooldown and marks the bird unhealthy. | must | A synthetic repetition loop is detected and the bird stops nudging until reset. |
| FR-016 | HTTP API (REST + SSE + WebSocket) and ACP stdio endpoint over the same core. | must | Both drive one room: a message via HTTP appears to ACP and vice-versa. |
| FR-017 | CLI mode for testing and operations. | must | CLI starts a room, sends a message, prints status. |
| FR-018 | Paseo plugin (TypeScript) that talks to the Roost HTTP API. | should | Plugin typechecks and its RPC handlers call the API. |
| FR-019 | systemd service unit and deployment docs. | should | `deploy/roost.service` installs and runs `roost serve`. |
| FR-020 | Skills: progressive discovery of `SKILL.md` conventions, assignable per bird or to all. | should | A skill is listed, described, loaded, and usable. |
| FR-021 | Mission/topic periodically reminded to birds, not forced. | must | The mission appears in the assembled prompt; changing it changes later prompts. |
| FR-022 | Multi-channel ("branches"), optionally bound to a working directory; users and birds can post to subsets. | should | Two branches with different cwds isolate shell cwd; agents post to both. |
| FR-023 | Human presence / roster: birds are told who else is in the room (other birds + humans). | must | The roster appears in the prompt with roles and names. |
| FR-024 | Docs: user docs and technical docs, written as we go. | must | README, docs/user.md, docs/architecture.md exist and match behaviour. |
| FR-025 | Credit/licence: MIT, CREDITS file for borrowed code/ideas. | must | LICENSE and CREDITS.md present. |
| FR-026 | Tests: rich automated tests + live manual testing against DeepSeek-Flash via LiteLLM. | must | pytest suite green; a recorded live run shows agents talking/acting. |

## 6. Non-functional requirements

- NFR-1. **Prompt budget.** Assembled prompt tokens ≤ configured cap (default
  70% of the model's context size) on every call; measured by a token counter.
- NFR-2. **Prefix-cache friendly.** Static content (system, roles, roster,
  skills/mcp catalogue) precedes dynamic content (feed, summaries, local context).
- NFR-3. **Durability.** State (messages, notes, memory, bird registry) survives
  process restart; WAL mode SQLite.
- NFR-4. **Bounded memory/disk.** The feed rolls up into summaries; raw logs have
  a configurable retention size (default a few GiB).
- NFR-5. **Responsiveness.** A chat command is acknowledged within a model turn
  (seconds) and changes state immediately.
- NFR-6. **Safety.** Destructive commands/writes are classified and blocked; the
  classifier fails closed.
- NFR-7. **Observability.** Structured logs + a health endpoint + per-bird
  metrics (turns, tokens, last error, degeneration score).
- NFR-8. **Portability.** Python 3.11+; no root required for the bwrap/none
  profiles; systemd unit provided.
- NFR-9. **Testability.** Every module is unit-testable with a fake provider;
  live tests are marked and skipped when the endpoint is absent.

## 7. Constraints

- Must run on this box with Python 3.14 + uv, SQLite, no Docker.
- Must use the local LiteLLM (`127.0.0.1:4000`) for the live tests.
- Private repo under Vality; MIT licence; credit reused work.
- No bare `cargo`; scratch in `/var/tmp`. (Not a Rust project, so N/A — noted.)
- Agent concurrency during build: at most 3 (owner), default 2.

## 8. Risks

- **Degenerate loops** on long agentic contexts (known failure of this model
  family). Mitigation: time budget, repetition detector, cooldown, summary reset.
- **Runaway token cost** with as-fast-as-possible nudging. Mitigation: cadence
  floor, budget caps, pause commands, per-activation budget.
- **Sandbox escape / destructive action.** Mitigation: classifier fail-closed,
  bwrap/nspawn isolation, permission flags.
- **Provider drift** (tool-call shape, reasoning_content). Mitigation: adapter
  layer normalises both shapes; live tests pin behaviour.
- **Context overflow.** Mitigation: budgeter + tiered compression.

## 9. Success metrics

- A room with ≥2 birds runs unattended for ≥10 minutes against DeepSeek-Flash,
  producing coherent, non-repetitive progress; every command works; every tool
  category exercised; pytest green (≥70% coverage); docs present; repo pushed.

## 10. Open questions

- Default embedding model (none in LiteLLM today) → hash + FTS5 now.
- Virtual desktop beyond container profile → later.
- Chat-network bridge → later.

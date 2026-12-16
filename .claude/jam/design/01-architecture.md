# Roost — architecture

## Components

| Component | Module | Responsibility |
|---|---|---|
| Config | `roost.config` | Pydantic models for `roost.yaml`: provider(s), room, birds, channels, memory, sandbox, classifier, budget. Load/env override. |
| Store | `roost.store` | SQLite (WAL, FTS5). Tables: birds, messages, summaries, memories, notes, background_tasks, events. CRUD + search + retention. |
| Models | `roost.models` | Dataclasses: Bird, Channel, Message, Summary, Memory, Note, ModelRequest/Turn, ToolCall, ToolResult, ActivationResult. |
| Providers | `roost.providers` | `AnthropicProvider`, `OpenAIProvider`, `FakeProvider` (tests), a `ProviderRouter` choosing by model id. Multimodal content blocks. |
| Runner | `roost.runner` | `AgentRunner.activate(bird, trigger)` → the tool-call loop with time budget, expiry warning, degeneration guard, background task launch. |
| Scheduler | `roost.scheduler` | Modes: timer (per-bird interval), fast (asap), alternating, time-blocked, concurrent. Pause/resume. Only nudges birds that are due and healthy. |
| Context | `roost.context` | `ContextBuilder`: static-first zones, token budget, tiered compression of local context, bucket summaries, local context assembly. |
| Summaries | `roost.summaries` | Rolling summariser for 1h/1d/1w/1mo/1y buckets; incremental roll-up; on-demand period query. |
| Memory | `roost.memory` | Per-bird notes; shared long-term store with embeddings (hash/OpenAI), importance, access-based decay and aging out. |
| Tools | `roost.tools` | Registry + built-ins: `message`/`say`, `note`, `remember`, `recall`, `summary`, `search_log`, `web_search`, `web_fetch`, `shell`, `skills_list`/`skill_load`, `mcp_*`, `bgtask_*`, `feed_read`. |
| MCP | `roost.mcp` | Progressive discovery: catalogue (name+summary) → list tools → describe tool → call. Connects via `mcp` SDK (stdio/SSE/streamable-http). |
| Skills | `roost.skills` | Progressive discovery of `SKILL.md` skills (folders with a frontmatter file); assignable per bird or all. |
| Sandbox | `roost.sandbox` | `run(cmd, cwd, timeout)` in profiles `none`, `bwrap`, `nspawn`, `host`. Branch cwd. |
| Classifier | `roost.classifier` | `classify(action, context)` → allow/deny + reason, separate model, fail-closed. |
| Commands | `roost.commands` | Chat-command parser + handlers (`!pause`, `!resume`, `!trigger`, `!mission`, `!mode`, `!status`, `!help`, `!summary`, `!remember`, `!note`, `!clear`, `!about`). |
| Health | `roost.health` | Per-bird health: last activity, state, intent, turn count, errors, degeneration score. |
| Roost | `roost.core` | The `Roost` facade wiring all of the above; the API the transports call. |
| HTTP | `roost.api` | FastAPI app: REST, SSE stream, WebSocket; auth token; `/health`. |
| ACP | `roost.acp_agent` | `Agent` subclass over stdio via `agent-client-protocol`: `initialize`, `new_session`, `prompt`, `cancel`; streams feed updates. |
| CLI | `roost.cli` | `roost serve`, `roost run` (one-shot), `roost repl`, `roost acp`, `roost status`, `roost init`. |

## Data flow (one activation)

```
scheduler/mention/command
   └─> Roost.trigger(bird_id, reason)
          └─> AgentRunner.activate
                 ├─ ContextBuilder.build(bird)  ── reads store: feed, summaries, notes, memory
                 ├─ provider.turn(request)       ── Anthropic or OpenAI shape
                 ├─ for each tool_call: ToolRegistry.execute
                 │       ├─ shell → Sandbox.run (cwd = channel dir)  [classifier gate]
                 │       ├─ write → [classifier gate]
                 │       └─ mcp_* → McpManager
                 ├─ append tool results; repeat until stop / budget / yield
                 └─ persist feed messages, activation record, health, degeneration
```

## Deployment

- `roost serve --config roost.yaml` (uvicorn) on `127.0.0.1:8787`, token auth.
- `roost acp --config roost.yaml` runs the ACP stdio endpoint.
- `deploy/roost.service` systemd user or system unit.
- The local LLM is reached at `http://127.0.0.1:4000` (LiteLLM).

## Error handling

- Provider errors are caught per activation, recorded on the bird's health and
  in the event log, and counted; consecutive errors trip the cooldown.
- Tool errors are returned to the model as `ToolResult(ok=False, error=...)`,
  never raised through the runner.
- Classifier failure → deny.

## Concurrency

- One asyncio loop. Per-bird lock prevents overlapping activations of the same
  bird. The scheduler dispatches due birds respecting the mode.

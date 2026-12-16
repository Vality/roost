# Roost — architecture

## Components

| Module | Responsibility |
|---|---|
| `config.py` | Pydantic models for `roost.yaml`; defaults; model routing; prompt-budget computation. |
| `models.py` | Dataclasses: `BirdConfig`, `Message`, `Summary`, `Memory`, `Note`, `ChatMessage`, `ModelRequest/Turn`, `ToolCall/ToolResult`, `ActivationResult`, timestamps (`utcnow`, `iso`, `parse_ts`). |
| `store.py` | SQLite (WAL) + FTS5. Tables: `birds`, `messages` (+ `messages_fts`), `summaries`, `memories`, `notes`, `background_tasks`, `events`, `kv`. |
| `providers.py` | `OpenAIProvider` (`/v1/chat/completions`), `AnthropicProvider` (`/v1/messages`), `FakeProvider`, `ProviderRouter`. Normalises both shapes to `ModelTurn`. |
| `context.py` | `ContextBuilder` — static-first, budget-bounded prompt; tiered compression; token counting. |
| `summaries.py` | `SummaryManager` — hour/day/week/month/year buckets, extractive or custom summariser. |
| `memory.py` | `MemoryManager` + embedders (`HashEmbedder`, `OpenAIEmbedder`), decay, recall, aging. |
| `tools.py` | `ToolRegistry` + built-in tools + `ToolContext`. |
| `web.py` | Web search (`BingProvider` → `DuckDuckGoProvider` chain) and `WebClient.fetch`. |
| `mcp.py` | `McpManager` — progressive discovery over the `mcp` SDK (stdio/SSE/streamable-http). |
| `skills.py` | `SkillManager` — discovers `SKILL.md` skill directories. |
| `sandbox.py` | `Sandbox.run` in `bwrap`/`nspawn`/`host`/`none`; `start_background`. |
| `classifier.py` | `Classifier.classify` — separate model call, fail-closed. |
| `health.py` | `DegeneracyDetector` (repetition / no-progress / empty turns) and `HealthReport`. |
| `runner.py` | `AgentRunner.activate` — the timed tool-call loop. |
| `scheduler.py` | `Scheduler` — run modes, pause, cooldown, concurrency. |
| `commands.py` | `CommandHandler` — the `!commands`. |
| `core.py` | `Roost` facade — owns everything, the API transports call. |
| `api.py` | FastAPI app: REST, SSE `/api/stream`, WebSocket `/ws`, status page `/`. |
| `acp_agent.py` | `RoostAcpAgent` — ACP over stdio via `agent-client-protocol`. |
| `cli.py`, `repl_remote.py` | `roost` CLI. |

## Data flow — one activation

```
scheduler / @mention / !trigger
   └─> Roost.trigger_bird(bird, reason, text)
          └─> AgentRunner.activate(ActivationInput)
                 ├─ ContextBuilder.build(bird)            ← feed, summaries, notes, memory
                 ├─ provider.turn(ModelRequest)            ← OpenAI or Anthropic shape
                 ├─ for each tool_call: ToolRegistry.execute
                 │      ├─ say       → post to feed, spawn mentioned birds
                 │      ├─ shell     → Classifier → Sandbox.run(cwd)
                 │      ├─ write_file→ Classifier → write (confined to cwd)
                 │      ├─ mcp_*     → McpManager
                 │      ├─ summary / search_log / feed_read → Store (+ summaries)
                 │      ├─ web_*     → WebClient
                 │      └─ note/remember/recall/bgtask_* → Store/Memory
                 ├─ append tool results, repeat until yield / budget / turn cap
                 └─ persist messages, usage, health, degeneration score, events
```

Mentions inside `say` are **spawned**, not awaited: the mentioned bird runs
concurrently and the outer bird is not blocked on it. `Roost.wait_background()`
awaits everything that was spawned (tests, one-shot CLI).

## Prompt assembly (`ContextBuilder`)

The prompt has four ordered zones. Zones 1–2 go in the system message (stable
between activations → prefix-cacheable); zones 3–4 are user messages.

1. **Static (system)** — roost preamble (how the room, tools and `say` work), the
   bird's identity (name, id, role, home channel), the bird's prompt, the mission,
   the roster (other birds and humans), the skills/MCP catalogue, the built-in
   tool summary.
2. **Rolling summaries** — last hour / day / week / month / year for the channel.
3. **Local context** — recent messages verbatim (up to `keep_verbatim` and 60% of
   the local budget), then tiered compressed buckets, then the bird's notebook,
   its personal memories, the shared memory block and the task board
   (`tasks_zone`, open work first, up to 40 items, within a small token share).
4. **Trigger** — the reason for this activation (start / nudge / mentioned by X /
   command / human) plus any multimodal content blocks (images/audio).

### Token budget

`budget = prompt_budget_tokens` or `prompt_budget_pct × provider.context_size`
(default 0.70 × 32768 = 22937). Tokens are counted with `tiktoken` (`cl100k_base`)
when available, else `len/4`. The builder fills the static zone first, reserves a
slice for the trigger, then summaries (`summaries_pct`), notes and memory
(`notes_pct`), and gives the rest to local context. If the total still exceeds the
budget (char/4 estimation is imprecise), the bundle is trimmed until the exact
count fits. `BuiltContext.tokens <= budget` is asserted in tests.

### Tiered compression

Older messages are demoted by age relative to the activation time:

| bucket | age | representation |
|---|---|---|
| verbatim | newest `keep_verbatim` | full text |
| short | ≤ 1 h | one line per message (first sentence) |
| medium | ≤ 1 d | one line per 5 messages |
| long | ≤ 1 w | per-author counts + first/last gist |
| ancient | older | a single gist line |

Compression is deterministic (`compress_messages`), no model call. If a bucket
does not fit its share the text is truncated; buckets are dropped oldest-coarsest
first as a last resort.

## Store schema

`birds` — roster + runtime state (state, intent, last_active_at, turn_count,
error_count, degeneracy_score, paused, enabled, config_json).

`messages` — id, ts, channel, author_type (bird/human/system), author_id,
author_name, text, content_json (multimodal blocks), mentions, trigger, meta_json.
`messages_fts` (FTS5, unicode61) indexes `text` + `mentions` via triggers.

`summaries` — bucket, period_start, period_end, channel (`*` = all), text,
source_ids; unique on (bucket, period_start, channel).

`memories` — ts, scope, author_id, text, importance, embedding (float32 blob),
embedding_model, access_count, last_accessed_at, strength, expires_at, meta_json,
aged_out.

`tasks` — id, title, description, status, priority, channel, assignee,
created_by, created_at, updated_at, done_at. `task_notes` — task_id, ts,
author_id, author_name, text. (The shared task board; see `Roost.add_task` etc.)

`notes` — bird_id, ts, text, tags. `background_tasks` — bird_id, channel,
command, pid, status, output_tail, created_at, finished_at. `events` — ts, kind,
bird_id, data. `kv` — small key/value state (`mission`, `paused_all`,
`cooldown:<bird>`).

## Health and degeneration (`health.py`)

`DegeneracyDetector` keeps the last `degenerate_window` turns per bird
(`(text, acted)`). Score:

- `dup_ratio` — fraction of near-duplicate pairs (word-trigram Jaccard ≥ 0.85)
  among the window; **only counted when no turn in the window acted** (a bird
  repeating a fixed procedure while getting work done is not degenerate).
- `no_progress` — trailing turns with `acted == False`.
- `empty` — turns with no text and no action.

`score = 0.55·dup + 0.30·no_progress/window + 0.15·empty/n`, clamped 0..1.
`acted` is true when the bird posted (`say` or plain text) or called a mutating
tool (`write_file`, `shell`, `bgtask_start`, `note`, `remember`). At or above
`degenerate_threshold` the bird is put in cooldown (`kv cooldown:<id>`) and the
scheduler skips it until it expires.

## Providers

Both shapes are normalised to `ModelTurn{text, reasoning, tool_calls, usage,
stop_reason}`. `OpenAIProvider` sends `tool_calls`/`tool` messages and reads
`reasoning_content` and `prompt_tokens_details.cached_tokens`; `AnthropicProvider`
sends `tool_use`/`tool_result` blocks, merges same-role messages, and maps
`thinking` to a thinking budget. Multimodal content blocks map to image/audio
parts on both shapes. `ProviderRouter` resolves a model ref (`provider/model`, a
route name, or a bare id) to a provider and a concrete model id.

## Maintenance

`Roost.maintenance()` runs from the scheduler's loop (at most every 30 s) and is
directly callable for tests/CLI:

- **Summaries** — `summaries.incremental()` rebuilds the current and previous
  period for every bucket (hour/day/week/month/year), per channel and for `*`,
  when `summaries.interval_seconds` has elapsed since the last run.
- **Memory aging** — `memory.sweep()` marks memories whose decayed strength is
  below `evict_threshold` as aged out.
- **Retention** — `retention_days` prunes messages older than the cutoff;
  `max_log_bytes` then drops the oldest messages in `prune_batch` chunks until the
  store is under the cap, never touching the newest 50.

## Safety

Classification is a separate model call (`Classifier.classify`) with its own
prompt; any parse error, provider error or unknown verdict denies. The runner
turns a denial into an `ok=False` tool result with the classifier's reason.
`write_file` is confined to the working directory unless
`permissions.write_outside_cwd` is true. Shell runs in the configured sandbox
with a timeout and output caps.

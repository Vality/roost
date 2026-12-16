# Roost — non-functional design

## Prompt budget and prefix caching

`ContextBuilder` assembles four ordered zones:

1. **Static (cacheable)** — the bird's system prompt, the roost-wide preamble
   (what the roost is, the tool-use conventions, the command conventions), the
   mission, the roster (birds + humans) with stable ordering, and the
   skills/MCP catalogue summary. Nothing here changes between activations unless
   the roster/mission/config changes.
2. **Rolling summaries** — the last-hour/day/week/month/year summaries.
3. **Local context** — recent feed verbatim, then tiered compressed buckets.
4. **Trigger** — the reason for this activation and any direct message.

Token accounting uses `tiktoken` (`cl100k_base`) if available, else a
conservative character/4 estimate. `prompt_budget_tokens` defaults to
`0.70 * context_size` (context size configurable per model/provider, default
32768). The builder fills zone 1 first (always), then allocates the remainder:
summaries get a fixed small share, local context fills the rest, and older
messages are demoted bucket by bucket until the total fits. If even the
verbatim recent messages do not fit, the oldest verbatim messages are dropped to
the short bucket. The result records `tokens_used`, `budget`, and a per-zone
breakdown for observability.

## Tiered compression

Bucket boundaries are time-based relative to the activation time
(see `02-data-model.md`): verbatim recent → short (≤1h, chunks) → medium (≤1d)
→ long (≤1w) → ancient (≤1mo, gist). Each demotion replaces the raw messages
with the next-coarser pre-computed summary (from `summaries`) or a deterministic
extractive fallback (first sentence / head-truncation) when no summary exists.
This makes compression deterministic and testable without a model call.

## Health and degeneration

Each bird keeps `degeneracy_score` updated after every activation:
- **Repetition**: fraction of near-duplicate consecutive outputs (normalised
  trigram Jaccard > 0.85) within the last N turns.
- **No-progress**: turns in a row with no tool call that mutated state and no
  new message text.
- **Empty output**: activations returning empty text and no tool calls.
A score ≥ `degenerate_threshold` (default 0.8) marks the bird `unhealthy` and
puts it in cooldown for `cooldown_seconds` (default 300); the scheduler skips
it. Recovery: a successful activation that posts a new, non-duplicate message
lowers the score; `!resume`/`!trigger` clears the cooldown.

## Durability and retention

SQLite WAL. The feed rolls up into summaries; raw messages older than
`retention_days` (configurable) may be pruned, and total DB size is capped by
`max_log_bytes` (default 4 GiB) — when exceeded, the oldest raw messages beyond
the newest `keep_after_rollup` are pruned after their bucket summary exists.
Notes, memories, summaries and the roster are never auto-pruned except memories
by the aging rule.

## Safety

- Sandbox profiles with `bwrap` as the isolated default; `nspawn` for a
  container; `none`/`host` for dev.
- The classifier is a separate provider call with a strict JSON response; any
  error → deny. Denied actions are reported back to the model as a tool error
  and logged.
- Tool permission flags are checked before the classifier.

## Observability

- Structured JSON logs to stderr (`roost.*` loggers).
- `events` table as an audit log.
- `/api/health` and `/api/roost` as the live view.
- Per-bird counters: turns, tokens in/out, last error, last active, state.

## Test strategy

- Unit tests for every module with a `FakeProvider` (scripted turns) and a
  temp SQLite store.
- Live tests (marked `live`) against `127.0.0.1:4000` with `DeepSeek-Flash`:
  provider round-trip, tool-call loop, a room run with two birds.
- Integration: FastAPI `TestClient`/httpx ASGI for the HTTP surface; an ACP
  client using the SDK's `ClientSideConnection` driving `roost acp` over pipes.

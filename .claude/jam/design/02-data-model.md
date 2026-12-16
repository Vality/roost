# Roost — data model

## Store: SQLite (WAL) + FTS5

`birds` — the roster (persisted view of config + runtime state):

| column | type | notes |
|---|---|---|
| id | TEXT PK | stable id, e.g. `wren` |
| name | TEXT | display name |
| role | TEXT | short role label |
| prompt | TEXT | system prompt for the bird |
| model | TEXT | provider-qualified model id (resolved from config) |
| thinking | TEXT | thinking level: off/low/medium/high/max |
| cwd | TEXT nullable | working dir override (else channel's) |
| channel | TEXT | home channel/branch |
| enabled | INTEGER | 1 if it may be nudged |
| paused | INTEGER | 1 if paused |
| state | TEXT | idle/thinking/acting/cooldown/unhealthy/paused |
| intent | TEXT nullable | last "what I'm doing" summary |
| last_active_at | TEXT | ISO8601 |
| turn_count | INTEGER | total activations |
| error_count | INTEGER | consecutive errors |
| degeneracy_score | REAL | 0..1 loop score |
| config_json | TEXT | full config snapshot (permissions, tools, skills, mcp) |
| created_at | TEXT | ISO8601 |

`messages` — the feed (one row per posted message):

| column | type | notes |
|---|---|---|
| id | INTEGER PK | autoincrement (also ordering) |
| ts | TEXT | ISO8601 UTC |
| channel | TEXT | branch id, default `general` |
| author_type | TEXT | `bird` \| `human` \| `system` |
| author_id | TEXT | bird id / user name / `system` |
| author_name | TEXT | display |
| text | TEXT | the message text (plain) |
| content_json | TEXT nullable | multimodal content blocks if any |
| mentions | TEXT nullable | JSON list of mentioned ids |
| trigger | TEXT nullable | why the author posted (nudge/mention/command) |
| meta_json | TEXT nullable | tool call info, token usage, etc. |

`messages_fts` — FTS5 virtual table over `text` (+ trigram/unigram) for search.

`summaries` — rolling summaries:

| column | type | notes |
|---|---|---|
| id | INTEGER PK | |
| bucket | TEXT | hour/day/week/month/year |
| period_start | TEXT | ISO8601 (bucket start) |
| period_end | TEXT | ISO8601 (bucket end) |
| channel | TEXT | branch or `*` for all |
| text | TEXT | summary text |
| source_ids | TEXT | JSON (last message id included) |
| created_at | TEXT | |

`memories` — shared long-term store:

| column | type | notes |
|---|---|---|
| id | INTEGER PK | |
| ts | TEXT | created |
| scope | TEXT | `group` or `bird:<id>` |
| author_id | TEXT | who wrote it |
| text | TEXT | the memory |
| importance | REAL | 0..1 |
| embedding | BLOB | packed float32 vector (nullable) |
| embedding_model | TEXT nullable | |
| access_count | INTEGER | |
| last_accessed_at | TEXT nullable | |
| strength | REAL | decayed on read; ages out below threshold |
| expires_at | TEXT nullable | computed when strength decays |
| meta_json | TEXT nullable | |

`notes` — per-bird personal notes (append-only note files):

| column | type | notes |
|---|---|---|
| id | INTEGER PK | |
| bird_id | TEXT | |
| ts | TEXT | |
| text | TEXT | |
| tags | TEXT nullable | |

`background_tasks` — work a bird left running across activations:

| column | type | notes |
|---|---|---|
| id | INTEGER PK | |
| bird_id | TEXT | owner |
| channel | TEXT | |
| command | TEXT | |
| pid | INTEGER nullable | |
| status | TEXT | running/done/failed |
| output_tail | TEXT nullable | |
| created_at, finished_at | TEXT | |

`events` — an append-only audit/event log (command, trigger, classifier verdict,
errors, health transitions).

## Memory aging (spec)

`strength` starts at `importance` (default 0.5) and decays with `exp(-Δt / τ)`
where `τ` is `half_life` in config (default 7 days): `strength *= 0.5 **
(Δt / half_life)`. Recall bumps `strength` by `+access_boost` (capped at 1) and
updates `last_accessed_at`. When `strength < evict_threshold` (default 0.08) the
memory is marked aged out and excluded from recall. Retrieval is hybrid:
cosine similarity on the embedding (if present) + FTS keyword score, weighted;
decayed strength scales the final score.

## Context buckets (tiered compression)

The local context (zone 4) holds the most recent messages verbatim, up to a
`verbatim` budget. Older messages are grouped into progressively coarser
buckets:

| bucket | compression | what is kept |
|---|---|---|
| recent | none | verbatim messages |
| short | light | a short summary of ~15-min chunks |
| medium | medium | one-line rollups of ~1h chunks |
| long | heavy | a single paragraph per day |
| ancient | gist | only the rolling month/year summary |

A message is demoted to the next bucket when the cheaper zone would exceed its
budget. Anything older than the `ancient` horizon is represented only by the
rolling summaries. Bucket membership is computed from the message timestamp
relative to the activation time, so it is deterministic and testable.

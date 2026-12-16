---
id: E002
title: Context, summaries, memory
status: backlog
depends_on:
- E001
parallelism_class: 2
owner_agent: voltagent-meta:multi-agent-coordinator
branch: epic/E002-context,-summaries,-memory
created_at: '2026-12-16T12:10:00Z'
last_checkpoint: null
external_id: null
---

# E002 — Context, summaries, memory

## Outcome

Deliver the context, summaries, memory as an independently mergeable slice with tests and docs.

## Acceptance

- All tickets complete, tests green, docs updated.

## Tickets

| Ticket | Title | Scope |
|---|---|---|
| T201 | Rolling summaries (1h/1d/1w/1mo/1y) | see stories/E002/T201.md |
| T202 | Context builder: budget + prefix caching + tiered compression | see stories/E002/T202.md |
| T203 | Memory store: notes, embeddings, decay and aging | see stories/E002/T203.md |

## Dependency waves

depends_on: E001

## Traceability

Cites BRD FR-001..FR-026 and design/00-overview.md §Top 5 architectural decisions.

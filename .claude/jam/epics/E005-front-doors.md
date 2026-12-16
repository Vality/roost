---
id: E005
title: 'Front doors: HTTP API, ACP, CLI'
status: backlog
depends_on:
- E003
- E004
parallelism_class: 2
owner_agent: voltagent-meta:multi-agent-coordinator
branch: epic/E005-front-doors
created_at: '2026-12-16T12:10:00Z'
last_checkpoint: null
external_id: null
---

# E005 — Front doors: HTTP API, ACP, CLI

## Outcome

Deliver the front doors: http api, acp, cli as an independently mergeable slice with tests and docs.

## Acceptance

- All tickets complete, tests green, docs updated.

## Tickets

| Ticket | Title | Scope |
|---|---|---|
| T501 | HTTP API: REST + SSE + WebSocket + status page | see stories/E005/T501.md |
| T502 | ACP stdio endpoint | see stories/E005/T502.md |
| T503 | CLI | see stories/E005/T503.md |

## Dependency waves

depends_on: E003, E004

## Traceability

Cites BRD FR-001..FR-026 and design/00-overview.md §Top 5 architectural decisions.

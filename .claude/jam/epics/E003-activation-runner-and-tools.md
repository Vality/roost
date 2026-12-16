---
id: E003
title: Activation runner and tools
status: backlog
depends_on:
- E001
- E002
parallelism_class: 2
owner_agent: voltagent-meta:multi-agent-coordinator
branch: epic/E003-activation-runner-and-tools
created_at: '2026-12-16T12:10:00Z'
last_checkpoint: null
external_id: null
---

# E003 — Activation runner and tools

## Outcome

Deliver the activation runner and tools as an independently mergeable slice with tests and docs.

## Acceptance

- All tickets complete, tests green, docs updated.

## Tickets

| Ticket | Title | Scope |
|---|---|---|
| T301 | Activation runner with time budget and yield | see stories/E003/T301.md |
| T302 | Built-in tools: say, note, remember, recall, summary, search_log, feed_read | see stories/E003/T302.md |
| T303 | Web tools: web_search + web_fetch | see stories/E003/T303.md |
| T304 | Sandbox profiles + shell tool | see stories/E003/T304.md |
| T305 | Destructive-action classifier gate | see stories/E003/T305.md |
| T306 | MCP manager with progressive discovery | see stories/E003/T306.md |
| T307 | Skills progressive discovery | see stories/E003/T307.md |
| T308 | Background tasks across activations | see stories/E003/T308.md |

## Dependency waves

depends_on: E001, E002

## Traceability

Cites BRD FR-001..FR-026 and design/00-overview.md §Top 5 architectural decisions.

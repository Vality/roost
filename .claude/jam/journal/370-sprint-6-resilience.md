---
journal_kind: narrative
phase: execute
sub_phase: null
unit: null
date: 2026-12-17T11:00:00Z
agent: none
model_used: claude-code coordinator (build); delegate: persistence/backup/CLI; tests offline
dispatch_mode: coordinator
artefact_sha: pending
state_sha: pending
committed: false
status: complete
verdict: PASS
plan: null
plan_verdict: null
---

# Sprint 6 — v0.8.0 — Resilience & operations — 2026-12-17

## Items completed (ROADMAP Sprint 6)

- [x] store schema migrations / upgrade path (SCHEMA_VERSION=2, additive columns,
      old-table recovery, `migrated_columns`).
- [x] backup/restore (`Store.backup/restore/checkpoint`, `roost backup/restore`,
      WAL checkpoint on stop).
- [x] observability: `usage` table + runner accounting, `/api/metrics`, `/api/usage`,
      doctor additions.
- [x] rate limits on mutating endpoints (+ login limit); retention maintenance check
      (`roost maintenance`).
- [x] multi-session / multi-client concurrency tests; crash-recovery via WAL
      checkpoint on shutdown.
- [x] performance: prefix-cache stability + prompt-size regression test.

## Evidence

- `pytest tests/ -m "not live"` → 329 passed, 12 deselected (+30: 20 persistence,
  10 resilience); ruff clean.
- Smoke on the deployed store: `roost backup --out` wrote a 180 KB snapshot,
  `roost maintenance` ran (0/0/0), `roost doctor --json` shows schema_version 2 and
  the backup dir.

## Notes / decisions

- Two streams: coordinator (usage accounting in runner, metrics/usage endpoints,
  rate-limit middleware, whoami leniency, tests, docs) and one delegate (store.py
  migrations/backup/restore/usage API + cli.py backup/restore/maintenance/doctor).
- `/api/whoami` uses a lenient dependency (never 401) so a logged-out session sees
  `viewer`; `current_identity` stays strict for every other route.
- Rate limiter keys on the session identity name (or client host for anonymous);
  the operator key is exempt (trusted automation) and `/api/logout` is exempt.
- The store is kept additive-only: no destructive migrations.

## Deferred

- JSON structured logging format — not changed; the metrics endpoint covers
  observability needs.

## Reassessment

No requirement status changed (all DONE at v0.7.0). Next: Sprint 7 — v0.9.0 —
Feature-complete verification.

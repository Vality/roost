---
journal_kind: narrative
phase: execute
sub_phase: null
unit: null
date: 2026-12-17T10:30:00Z
agent: none
model_used: claude-code coordinator (build); delegate: memory/summaries QOL; live calibration DeepSeek-Flash
dispatch_mode: coordinator
artefact_sha: pending
state_sha: pending
committed: false
status: complete
verdict: PASS
plan: null
plan_verdict: null
---

# Sprint 4 — v0.6.0 — Agent effectiveness — 2026-12-17

## Items completed (ROADMAP Sprint 4)

- [x] prompt tuning (preamble, roster, shift clock, mission, nudge wording).
- [x] objectives/mission QOL, degeneracy detector tuning, cooldown UX (backoff + notice).
- [x] run-mode QOL (busy skip, time_blocked block clock, persisted mode, next_due_in).
- [x] task board QOL: due dates + labels decided and implemented (store migration,
      core, commands, tools, API, prompt zone).
- [x] memory/notes/summaries QOL (recall word tokens + tie-breaks, notes/memory
      whole-line trimming + ages, summary dedupe + 40/60 split).
- [x] live calibration run against DeepSeek-Flash; transcript recorded in
      `docs/live-validation.md`.

## Evidence

- `pytest tests/ -m "not live"` → 267 passed, 12 deselected; ruff clean.
- live suite 12/12 (`/var/tmp/roost-live-s4.log`, exit 0).
- `scripts/calibrate.py` exit 0; both birds used `task_update`/`task_note`, honoured
  labels/due date, built on each other, bowed out cleanly, score 0.00; prefix cache
  hits 26k–55k tokens; context 2 145 / 22 937 tokens.

## Notes / decisions

- Two independent streams: coordinator (prompts, degeneracy, cooldown, run modes,
  task board, docs, live) and one delegate (memory/summaries/notes methods in
  context.py — surgical edits to two methods only; no overlap).
- `CLAUDE.md` memory says `cooldown_seconds` was a fixed skip; it is now exponential
  (base ×2, cap 8×) — docs updated in `docs/user.md` / `docs/architecture.md`.
- Task `due_at` accepts relative offsets (`3d`, `12h`, `2w`) in addition to ISO.
- Store migration is additive `ALTER TABLE … ADD COLUMN` — covered by
  `test_store_migrates_old_tasks_table_additively`.

## Deferred

- None. (Task note formatting was reviewed: notes already show timestamp + author and
  the new `!OVERDUE`/labels markers cover the listing; no further change needed.)

## Reassessment

All Sprint 4 boxes ticked; #33 test count updated; no new gaps. Next: Sprint 5 —
v0.7.0 — Extensibility & ecosystems (chat-client bridge IRC first, MCP/skills
refinements, reuse decision note, plugin docs).

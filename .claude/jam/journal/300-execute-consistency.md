---
journal_kind: phase
phase: consistency
sub_phase: null
unit: null
date: 2026-12-16T13:10:00Z
agent: none
model_used: deepseek-flash-via-litellm (tests), claude-code coordinator (build)
dispatch_mode: coordinator
artefact_sha: e1d0f91
state_sha: e1d0f91
committed: true
status: complete
verdict: PASS
plan: null
plan_verdict: null
---

# consistency — 2026-12-16

- sha: e1d0f91
- summary: all six epics (E001-E006) implemented, tested and documented; consistency pass clean
- artifacts: src/roost/*.py tests/*.py docs/*.md paseo-plugin/ deploy/roost.service

## What landed

- E001 foundation: store (SQLite+FTS5), config, provider layer (OpenAI + Anthropic + Fake).
- E002 context: rolling summaries, memory with decay/aging, budgeted static-first context builder.
- E003 tools: activation runner, built-in tools, web (Bing+DDG), sandbox (bwrap/nspawn/host/none),
  classifier gate, MCP progressive discovery, skills progressive discovery, background tasks.
- E004 control plane: scheduler (timer/fast/alternating/time_blocked/concurrent), chat commands,
  health + degeneration detection, anti-ping-pong mention guard, periodic maintenance.
- E005 front doors: HTTP API (REST + SSE + WS + status page), ACP stdio endpoint, CLI + REPL.
- E006: Paseo plugin, systemd unit, docs (README, user, architecture, api, acp, deploy,
  live-validation), LICENSE, CREDITS, CHANGELOG, CI workflow.

## Verification

- pytest -m "not live": 80 passed.
- pytest tests/test_live.py (DeepSeek-Flash via LiteLLM): provider shapes, tool loop, two-bird
  room, commands + mention, classifier — all green across runs; a transient 429 rate-limit was
  absorbed by the retry/backoff added during validation.
- Manual HTTP session on :8799: commands, mission, mention trigger, feed, status page, logs.
- ruff check: clean.
- Paseo plugin: tsc --noEmit clean.
- jam selfcheck: 18/18 checks.

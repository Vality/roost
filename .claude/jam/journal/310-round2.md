---
journal_kind: phase
phase: consistency
sub_phase: round-2
unit: null
date: 2026-12-17T01:00:00Z
agent: none
model_used: deepseek-flash-via-litellm (tests), claude-code coordinator (build)
dispatch_mode: coordinator
artefact_sha: 8dd9c88
state_sha: 8dd9c88
committed: true
status: complete
verdict: PASS
plan: null
plan_verdict: null
---

# round 2 — 2026-12-17

Round-2 requirements (captured verbatim in `.claude/jam/REQUIREMENTS-v2-VERBATIM.md`) are
implemented, tested and documented on `main` (tag v0.2.0).

## What landed

- 848071d auth: identities, roles (viewer/member/operator/admin), scarab-hashed password
  login (verified then forgotten), operator key, OS-user identity over ACP unix socket.
- 6e7268c shifts: sets of birds, queued inputs, rotate/vote/election/scheduled, shift clock.
- 1e31dd1 classifier discovery hints + SSH key borrowing (`ssh.py`, `ssh_run`/`ssh_hosts`,
  `!ssh`, `/api/ssh*`) with one-off/window approval, 0600 key copy, timeout, async output.
- f457b7d team builder: `roost setup` / `!setup` steward interview with validation,
  repair loop, atomic save and `.bak.<timestamp>` backup.
- 68e793a blog: `blog_draft`/`blog_list`, operator annotation/approve/reject, markdown
  export with front matter, static generator command, optional prompt nudge.
- 9e186da docs, round-2 live tests, status-page panels, version 0.2.0.
- f0f8638 `roost acp --socket` for the unix-socket OS-identity mode.
- setup normalization of common model slips (permissions/nudge/os_users empty lists).

## Verification

- `pytest tests/ -m "not live"`: 178 passed.
- `ruff check src tests`: clean.
- live (LiteLLM + DeepSeek-Flash): all 12 live tests pass (full run: 12 dots, no F),
  including the new round-2 checks (setup steward, classifier hint, blog
  draft→approve→export, shift queue, ssh request flow) — see `docs/live-validation.md`.
- manual HTTP session on a real `roost serve`: token/anon 401, password login session,
  member 403 on approve, shift queue → switch → delivery, blog draft/note/approve/export,
  shift vote open/cast/close.

## Post-review fixes (found while validating)

- **Password redaction**: the command event log stored the raw command text, so
  `!login <password>` wrote the password into the events table. `!login`/`!users`
  now log `[redacted]` plus their own outcome events; regression test dumps the whole
  sqlite db and asserts the secret is absent.
- **Config normalization** in the setup steward: models emitted `permissions: []`
  / `auth.os_users: []` (empty lists where mappings are expected); the steward now
  normalizes those slips before validating. `nudge.interval` is checked numerically
  and errors name the offending path (`birds.0.nudge.interval`).
- **Scheduled shifts** are real time-of-day windows (`start_hour` +
  `utc_offset_hours`), not just fixed-length rotation.
- **Election policy** is driven by the scheduler when a block ends (background,
  sequential, `election_span_seconds` deadline), not only by `!shift election`.
- **Shift clock** is appended to every trigger prompt (mentioned/command/human/start),
  not only nudges (requirement: agents know how long until the next shift).
- **Queue delivery** on out-of-band shift changes (a `shift_vote` closing at critical
  mass, an operator command): the scheduler notices the change on its next tick.
- **Token consistency**: `/api/shifts`, `/api/ssh`, `/api/blog` reads now require the
  configured token like the other read endpoints.
- **Live room test race**: sparrow could be mid-activation from wren's mention when
  the test nudged it; the test tolerates the skip and retries.

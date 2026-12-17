---
journal_kind: narrative
phase: execute
sub_phase: null
unit: null
date: 2026-12-17T11:15:00Z
agent: none
model_used: claude-code coordinator (verification); tests offline + live suite
dispatch_mode: coordinator
artefact_sha: pending
state_sha: pending
committed: false
status: complete
verdict: PASS
plan: null
plan_verdict: null
---

# Sprint 7 — v0.9.0 — Feature-complete verification — 2026-12-17

## Items completed (ROADMAP Sprint 7)

- [x] full requirements trace re-run — `docs/requirements-status.md`: all 46 round-1 and
  8 round-2 items DONE; headline 46/46, 8/8.
- [x] live validation suite re-run (`/var/tmp/roost-live-s7.log`) — see Evidence.
- [x] docs final pass — `docs/0.9.0-notes.md` (new), `docs/user.md`, README,
  `CHANGELOG.md` 0.9.0.
- [x] bug sweep — dead-config audit fixed 7 unwired knobs (see below); no TODO/FIXME
  markers in `src/`.
- [x] declared feature complete; `docs/0.9.0-notes.md` written for the joint weekend.

## Dead-config fixes (the sweep's finding)

| Knob | Was | Now |
|---|---|---|
| `auth.allow_login_command` | accepted, ignored | `false` disables chat/ACP `!login` (HTTP login unaffected) |
| `auth.default_role` | accepted, ignored | sets the anonymous identity's role (unknown role clamped to viewer; never authenticated) |
| `sandbox.desktop_vnc` + `desktop_vnc_port` | passed a no-op xvfb flag | starts real `x11vnc -localhost -rfbport <port> -forever -shared -bg` inside the virtual display |
| `shifts.sequential_model_loading` | accepted, ignored | `false` dispatches election activations concurrently (default sequential) |
| `shift_queue_max` | documented, ignored | caps the per-bird off-shift queue (oldest dropped + `shift_queue_trimmed` event) |
| `ssh.default_approval_seconds` | accepted, ignored | used by `!ssh approve <id> default`; omitted/0 stays one-off |
| `sandbox.bwrap_bind_mode` | never implemented | removed |

7 regression tests in `tests/test_sprint7_dead_config.py`; docs updated for each.

## Evidence

- `pytest tests/ -m "not live"` → 336 passed, 12 deselected (25 test files).
- `ruff check src tests scripts` clean.
- Live suite: 12/12 passed (exit 0, `/var/tmp/roost-live-s7.log`).
- Plugin `npx tsc --noEmit` exit 0 (untouched since Sprint 5).

## Reassessment

Feature-complete at v0.9.0. Buffer sprints 8–11 are reserved for joint-weekend fixes
and the final text/quality pass to 1.0.

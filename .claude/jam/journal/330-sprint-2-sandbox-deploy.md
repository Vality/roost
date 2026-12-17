---
journal_kind: narrative
phase: execute
sub_phase: null
unit: null
date: 2026-12-17T09:55:00Z
agent: none
model_used: claude-code coordinator (build); tests offline
dispatch_mode: coordinator
artefact_sha: pending
state_sha: pending
committed: false
status: complete
verdict: PASS
plan: null
plan_verdict: null
---

# Sprint 2 — v0.4.0 — Sandbox & deployment — 2026-12-17

## What changed

- `config.py`: `SandboxConfig.user`, `desktop_screen`, `desktop_vnc`, `desktop_vnc_port`;
  `BirdConfigModel.os_user` (threaded through `models.BirdConfig` / `to_bird_config`).
- `sandbox.py`: `user` profile (`sudo -n -u <account>`, per-bird `os_user` override);
  `desktop` profile (`xvfb-run -a -s "-screen 0 <geom>"`, optional `x11vnc`); both in
  `run` and `start_background`; per-bird `os_user` passed from the shell/bgtask tools.
- `cli.py`: `roost install-service` (writes the user unit, keeps the venv path, optional
  `--enable`), `roost doctor` gains `sandbox_effective_profile`, sandbox tool checks and
  `service.{unit_path,installed}`.
- docs: user.md (profiles, os_user), deploy.md (install-service), requirements-status #27
  and #31 → DONE, CHANGELOG 0.4.0; version 0.4.0.
- deployed on this box: `~/.config/roost/roost.yaml`, `~/.config/roost/env` (0600,
  ROOST_TOKEN), unit enabled + running; birds paused to avoid quota spend.

## Verification

- `pytest tests/ -m "not live"`: 212 passed (new `tests/test_sandbox_deploy.py`, 10 tests).
- `ruff check src tests`: clean.
- live check: unit active, `/api/health` 200 with token, `/api/roost` 401 without token,
  `/api/pause` 200 with the token (paused_all: true).
- `roost doctor` shows `service.installed: true`, `xvfb-run: true`, `bwrap: true`.

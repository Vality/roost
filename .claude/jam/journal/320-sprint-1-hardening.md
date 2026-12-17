---
journal_kind: narrative
phase: execute
sub_phase: null
unit: null
date: 2026-12-17T09:30:00Z
agent: none
model_used: deepseek-flash-via-litellm (tests), claude-code coordinator (build)
dispatch_mode: coordinator
artefact_sha: pending
state_sha: pending
committed: false
status: complete
verdict: PASS
plan: null
plan_verdict: null
---

# Sprint 1 — v0.3.0 — Hardening pass — 2026-12-17

All security findings from `docs/security-scan-auth.md` (C1, C2, H1–H3, M1–M4, M7,
L1–L10) closed, dead config wired or removed, MCP gating, per-tool permissions,
containment and SSRF guard. Roadmap: `.claude/jam/ROADMAP.md`, ledger:
`.claude/jam/SPRINT-LOG.md`.

## What changed

- `auth.py`: login throttling (per-name failure counter, exponential lockout, dummy
  scrypt for unknown/locked names), bootstrap-secret rules, no self-enrol when a key
  is configured, `register_with_password` raises on unknown role, operator ladder
  excludes `ADMIN_COMMANDS`.
- `core.py`: sessions are `(identity, created)` tuples with TTL + bound
  (`auth.session_ttl_seconds`, `auth.max_sessions`), `unbind_identity`, `new_session_key`;
  `identity_from_request` header-only and no `os_user` parameter.
- `api.py`: `/api/login` requires the operator key when configured + 429 on lockout;
  logout deletes the session; header-only token everywhere; WS auth message + random
  session key cleaned on disconnect; `MessageIn` without `author_type`; setup-save path
  admin-only; status page reads `#key=` into sessionStorage, `Referrer-Policy`.
- `acp_agent.py`: `peer_uid_verified` gating for `osUser` meta; unix socket umask 007,
  live-socket probe, refuse unknown peer uid.
- `commands.py`: `!login` lockout message, `!users add` role error, `!shift vote` open/
  close needs control, `!setup save <path>` admin-only, SSH window wording.
- `tools.py`: central classifier gate in `ToolRegistry.execute` (gate_tools by name or
  category, default includes `mcp_call`), per-category `permissions`, read/list
  containment, `Tool.gated` removed.
- `classifier.py`: `fail_closed` honoured.
- `web.py`: SSRF guard on `web_fetch` with per-hop redirect check; `web_allow_private`.
- `ssh.py`: borrowed key in a private 0700 temp dir.
- `context.py`: `recent_pct` honoured; dead knobs removed from `config.py`.
- `setup.py`: `generator_command` validation.
- docs: user/api/deploy/requirements-status/security-scan + CHANGELOG 0.3.0.

## Verification

- `pytest tests/ -m "not live"`: 203 passed.
- `ruff check src tests`: clean.
- live suite: run after commit (see sprint log).
- 25 new tests in `tests/test_hardening.py`.

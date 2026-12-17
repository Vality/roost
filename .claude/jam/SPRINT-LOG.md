# Roost — sprint ledger (0.2 → 0.9)

One row per completed sprint. Details (items, commits, tests, live evidence, deferred
items, reassessment notes) are appended below the table after each sprint.

| Sprint | Version | Tag | Date | Theme | Status | Tests | Live |
|---|---|---|---|---|---|---|---|
| 1 | v0.3.0 | `v0.3.0` | 2026-12-17 | Hardening pass | done | 203 passed | 12/12 passed |
| 2 | v0.4.0 | `v0.4.0` | 2026-12-17 | Sandbox & deployment | done | 212 passed | health/unit check |
| 3 | v0.5.0 | `v0.5.0` | 2026-12-17 | Client surfaces & QOL | done | 234 passed | 12/12 passed |
| 4 | v0.6.0 | `v0.6.0` | | Agent effectiveness | planned | | |
| 5 | v0.7.0 | `v0.7.0` | | Extensibility & ecosystems | planned | | |
| 6 | v0.8.0 | `v0.8.0` | | Resilience & operations | planned | | |
| 7 | v0.9.0 | `v0.9.0` | | Feature-complete verification | planned | | |

## Window protocol

After each sprint, check the MiniMax quota:

```bash
paseo usage --json | python3 -c "import json,sys; ..."    # or
~/.local/bin/mmx quota show --output json                   # general interval/weekly remaining
```

- `general` interval remaining < 25% OR weekly remaining < 10% → take a break: sleep
  until the interval resets (`scripts/window-check.sh --wait`), then resume.
- otherwise → continue straight to the next sprint.

The interval window resets every 5 h (times in `mmx quota show` `start_time`/`end_time`,
ms epoch); the weekly window resets Monday 00:00 UTC.

## Sprint 1 — v0.3.0 — Hardening pass

_started: 2026-12-17T08:40Z — status: done — tag: v0.3.0_

**Items completed:** all of ROADMAP Sprint 1 — C1, C2, H1, H2, H3, M1, M2, M3, M4, M7,
L1, L2, L4, L5, L6, L7, L8, L9, L10; central `gate_tools` wiring + `mcp_call` gating;
`fail_closed` honoured; `recent_pct` honoured + dead budget knobs removed; per-category
`permissions`; docs updated; 25 new regression tests (`tests/test_hardening.py`).

**Evidence:** `pytest tests/ -m "not live"` → 203 passed; `ruff` clean; live suite 12/12
passed (`exit=0`; log `/var/tmp/roost-live-s1.log`); security scan resolution table added
to `docs/security-scan-auth.md`. Tag `v0.3.0`, commit `4d7448a`.

**Deferred:** none from Sprint 1.

**Reassessment:** all Sprint 1 boxes ticked; round-1 item 44 (per-tool permissions) and
the classifier/context-builder notes in `docs/requirements-status.md` moved to DONE.
Next sprint per roadmap: Sprint 2 — v0.4.0 — Sandbox & deployment.


## Sprint 3 — v0.5.0 — Client surfaces & QOL

_started: 2026-12-17T09:16Z — status: done — tag: v0.5.0_

**Items completed:** all of ROADMAP Sprint 3.

- **Paseo plugin 0.2.0** — `shared/rpc.ts` gains `roost.tasks`, `roost.shifts`,
  `roost.ssh`, `roost.blog`, `roost.setup` (all with `action` discriminated inputs);
  `index.server.ts` handlers; `server/roost-api.ts` client methods; tabbed
  `client/RoostPanel.tsx` (Room / Tasks / Shifts / SSH / Blog / Setup) with
  `client/{Tasks,Shifts,Ssh,Blog,Setup}Tab.tsx` and `client/ui.tsx`;
  `paseo-plugin/README.md` updated. `npx tsc --noEmit` exit 0.
- **Status page** (`api.py` `STATUS_PAGE`) — identity/role hint from `/api/whoami`
  with capability tooltip, password sign-in/out (session in `sessionStorage`,
  `X-Roost-Session`), vote panel (open/cast/close + tally bars), shift set/next,
  SSH Approve once / Approve 1h / Deny, blog preview links (`/blog/preview/{id}`).
  Operator key still fragment-only (`#key=`). JS syntax-checked with `node --check`.
- **CLI QOL** — `roost setup --check <file>` (validate-only, offline);
  `roost doctor` grouped human report with `--json` additions (`version`,
  `python`, `store{path,exists,writable,size_bytes}`,
  `auth.operator_key_configured`, `providers`); `roost status` table + sections
  (shifts/tasks/ssh/blog); `roost repl` slash commands `/help`, `/status`,
  `/tasks`, `/pause`, `/resume`, `/channel`, `/quit` in both local and remote repl.
- **API completeness** — `GET /api/openapi.json` (public, version from
  `roost.__version__`); uniform error envelope
  `{ok:false, error:{code,message}, detail}` for `HTTPException` and
  `RequestValidationError`; `/api/whoami` adds `roles`, `capabilities`,
  `token_required`, `session_active`; `GET /api/blog/entries/{id}` and
  `GET /blog/preview/{id}`.
- **Docs** — `docs/api.md` (error envelope, whoami, openapi, preview, status page),
  `docs/deploy.md` (CLI table), README command list, `CHANGELOG.md` 0.5.0,
  `docs/requirements-status.md` (#14 DONE v0.5.0, feature notes).

**Evidence:** `pytest tests/ -m "not live"` → 234 passed (7 new in
`tests/test_client_surfaces.py`, 15 new in `tests/test_cli_qol.py`; doctor parity
updated in `test_e005_frontdoors.py`; 12 live deselected). `ruff check src tests`
clean; `npx tsc --noEmit` exit 0; live suite 12/12 passed (`exit=0`, log
`/var/tmp/roost-live-s3.log`). Smoke: `roost doctor` human output rendered on this
box's config.

**Deferred:** none. Plugin runtime click-through needs a Paseo host (typecheck +
HTTP contract cover it).

**Reassessment:** requirement #14 moved to DONE (v0.5.0); no new gaps. Next sprint
per roadmap: Sprint 4 — v0.6.0 — Agent effectiveness.

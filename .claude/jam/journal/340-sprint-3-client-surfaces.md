---
journal_kind: narrative
phase: execute
sub_phase: null
unit: null
date: 2026-12-17T09:45:00Z
agent: none
model_used: claude-code coordinator (build); delegates: CLI QOL, Paseo plugin tabs; tests offline
dispatch_mode: coordinator
artefact_sha: pending
state_sha: pending
committed: false
status: complete
verdict: PASS
plan: null
plan_verdict: null
---

# Sprint 3 — v0.5.0 — Client surfaces & QOL — 2026-12-17

## Items completed (ROADMAP Sprint 3)

- [x] Paseo plugin round-2 panels/RPCs: task board, shifts, SSH approvals, blog,
      setup; typecheck clean. (`paseo-plugin/`: `shared/rpc.ts` 10 RPCs,
      `index.server.ts` handlers, `server/roost-api.ts` client methods, tabbed
      `client/RoostPanel.tsx` + `TasksTab/ShiftsTab/SshTab/BlogTab/SetupTab/ui.tsx`;
      paseo-plugin 0.2.0; `npx tsc --noEmit` exit 0)
- [x] status page: auth/role hint, vote panel, blog preview link, SSH approve/deny
      buttons (operator key via sessionStorage). (`src/roost/api.py` `STATUS_PAGE`:
      `/api/whoami` role + capability hint, password sign-in/logout with
      `X-Roost-Session` in `sessionStorage`, vote open/cast/close with tally bars,
      shift set/next, SSH Approve once / Approve 1h / Deny, blog preview links;
      JS syntax-checked with `node --check`)
- [x] CLI QOL: `roost setup --check <file>`, `roost doctor` human output +
      `--json` additions (`version`, `python`, `store`, `auth`, `providers`),
      `roost status` table + sections, `roost repl` slash commands (`/help`,
      `/status`, `/tasks`, `/pause`, `/resume`, `/channel`, `/quit`) in local and
      remote repl.
- [x] API completeness: `GET /api/openapi.json` (public, version from
      `roost.__version__`); uniform error envelope `{ok:false, error:{code,message},
      detail}` for HTTPException and validation errors (429 keeps `Retry-After`);
      `/api/whoami` capability map; `/api/blog/entries/{id}` + `/blog/preview/{id}`.
- [x] docs updated: `docs/api.md` (error envelope, whoami, openapi, blog preview,
      status page), `docs/deploy.md` (CLI table), README (command list),
      `paseo-plugin/README.md` (RPCs + tabs), `CHANGELOG.md` 0.5.0,
      `docs/requirements-status.md` (#14 DONE v0.5.0, feature notes).

## Evidence

- `pytest tests/ -m "not live"` → 234 passed, 12 deselected (`tests/test_client_surfaces.py`
  7 new, `tests/test_cli_qol.py` 15 new; `test_e005_frontdoors.py` doctor parity updated).
- `ruff check src tests` → clean. `npx tsc --noEmit` → exit 0.
- Live suite run recorded in the ledger (log `/var/tmp/roost-live-s3.log`).
- Smoke: `.venv/bin/roost --config ~/.config/roost/roost.yaml doctor` renders the
  grouped human report; `/api/openapi.json` served on the test app.

## Notes / decisions

- The two delegated streams (CLI QOL; Paseo plugin tabs) ran in parallel on
  disjoint files; the coordinator did the API/status-page/docs/ledger stream.
  Voltagent CLI/frontend specialists were not exposed in the session registry, so
  both briefs went to general-purpose agents with the full contract in the brief.
- Error envelope keeps `detail` next to `error` so existing clients and tests
  (`detail == "…"`) still work.
- Status page sign-in stores only the session id (never the password); the
  operator key still arrives only via the URL fragment and is stripped from the
  address bar.

## Deferred

- None from Sprint 3. Plugin runtime behaviour is verified by typecheck + the HTTP
  contract (a running Paseo host is needed for an end-to-end click test).

## Reassessment

All Sprint 3 boxes ticked; requirement #14 (Paseo extension) moved to DONE (v0.5.0).
Next sprint per roadmap: Sprint 4 — v0.6.0 — Agent effectiveness.

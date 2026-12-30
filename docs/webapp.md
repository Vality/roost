# Roost web app

The web app is a **client of the Roost HTTP API**, served by the same FastAPI app at
`/app` (static files in `web/`). It is deliberately framework-free: one HTML page,
one stylesheet and one plain-JS module, no build step, no external CDN (the app must
work on a LAN with no internet). Rationale: the API is the product; the UI is the
first-party client, and the same endpoints are used by the Paseo plugin, the CLI and
the (future) Telegram bridge.

## What it is

- **Login / identity** — the existing multi-user auth: password login
  (`POST /api/login` → session id sent as `X-Roost-Session`) with the existing roles
  viewer / member / operator / admin, or an operator key pasted in the login form
  (`X-Roost-Token` header). `GET /api/whoami` drives capability-gated controls.
- **Room** — the live feed for a channel, newest at the bottom, with the composer
  (text, `@bird` mentions, `!commands`); birds roster with state, health and
  intent; pause / resume and per-bird trigger. The feed re-reads `GET /api/messages`
  and follows the SSE stream (`GET /api/stream`) for live updates.
- **Task board** — the task list with the **project selector** (`GET /api/projects`
  → `GET /api/tasks?project=…`), add-task form, status cycling, notes, delete.
- **Birds** — the roster block is always visible in the sidebar; reminders of the
  active shifts and SSH requests are shown when the account can see them.

## Screens (single page, left nav)

| Screen | API | Notes |
|---|---|---|
| Sign in | `POST /api/login`, `GET /api/whoami` | password or operator key; session in `sessionStorage` |
| Room | `GET /api/roost`, `GET /api/messages`, `POST /api/messages`, `GET /api/stream`, `POST /api/birds/{id}/trigger`, `POST /api/pause|resume` | one channel at a time (`GET /api/roost` lists channels) |
| Tasks | `GET /api/tasks`, `GET /api/projects`, `POST /api/tasks`, `PATCH/DELETE /api/tasks/{id}`, `POST /api/tasks/{id}/notes` | project filter; open work first |
| Settings | `GET /api/roost` (mission, mode), `POST /api/mission`, `GET/POST /api/mode` | shown to operators/admins only |

## API-first rules

- Every piece of data the app shows is fetched from the REST/SSE endpoints — nothing
  is baked into the HTML page (the old `/` status page remains as a minimal viewer).
- New server features add an endpoint in `api.py` and a client call in
  `web/api.js`; the Paseo plugin and Telegram reuse the same endpoints.
- Auth is the existing `auth.py` roles and capabilities; the app adds no auth model.

## What is not done yet

Chat moderation (edit/delete/approve), a per-user settings screen, the Telegram bridge
UI, and the deeper visual pass (channel switching, thinking blocks, mentions).

# Roost for Paseo

A Paseo plugin that puts the Roost room in a workspace panel: the birds with
their role, model, state, health and current intent; the live feed; a composer
to message the room, `@mention` a bird, or run `!commands`; and pause / resume /
trigger buttons.

It is a thin client over the Roost HTTP API — start `roost serve` first.

## Layout

| File | Role |
|---|---|
| `paseo-plugin.json` | plugin manifest (`id: roost`) |
| `index.server.ts` | registers host settings (`baseUrl`, `token`) and the RPC handlers |
| `server/roost-api.ts` | tiny `fetch` client for the Roost HTTP API |
| `shared/rpc.ts` | the RPC contracts (`roost.status`, `roost.feed`, `roost.say`, `roost.trigger`, `roost.control`, `roost.tasks`, `roost.shifts`, `roost.ssh`, `roost.blog`, `roost.setup`) |
| `shared/settings.ts` | host settings schema |
| `index.client.tsx` | registers the workspace panel and a Command Center entry |
| `client/RoostPanel.tsx` | the panel shell (Paseo-style segmented tabs) and the Room tab (chat-style feed + composer) |
| `client/ui.tsx` | Paseo-matched tokens and controls: segmented tabs, buttons, labelled fields, chips, cards |
| `client/drafts.ts` | persisted input drafts (memory + guarded localStorage) |
| `client/WorkspacesTab.tsx` | workspaces list + the workspace setup assistant (Add / Edit / Remove) |
| `client/TasksTab.tsx`, `ShiftsTab.tsx`, `SshTab.tsx`, `BlogTab.tsx`, `SetupTab.tsx` | the Round-2 tabs |

## Install

```bash
cd paseo-plugin
npm install
npm run typecheck
paseo plugin install .
# or: paseo plugin add /path/to/roost/paseo-plugin
```

Then set the Roost URL/token in the plugin's host settings (defaults:
`http://127.0.0.1:8787`, no token). Open the **Roost** workspace panel or pick
**Roost** in the Command Center.

## RPCs

| RPC | Calls |
|---|---|
| `roost.status` | `GET /api/roost` |
| `roost.feed` | `GET /api/messages` |
| `roost.say` | `POST /api/messages` (a `!command` or `@mention` works here too) |
| `roost.trigger` | `POST /api/birds/{id}/trigger` |
| `roost.control` | `POST /api/pause`, `/api/resume`, `/api/birds/{id}/pause|resume` |
| `roost.tasks` | `action: list` `GET /api/tasks`; `add` `POST /api/tasks`; `update` `PATCH /api/tasks/{id}`; `remove` `DELETE /api/tasks/{id}`; `note` `POST /api/tasks/{id}/notes` |
| `roost.shifts` | `action: status` `GET /api/shifts`; `next` `POST /api/shifts/next`; `openVote` `POST /api/shifts/vote/open`; `castVote` `POST /api/shifts/vote/cast`; `closeVote` `POST /api/shifts/vote/close`; `setShift` `POST /api/shifts/{shift_id}` |
| `roost.ssh` | `action: status` `GET /api/ssh`; `approve` `POST /api/ssh/approve/{id}`; `deny` `POST /api/ssh/deny/{id}?reason=` |
| `roost.blog` | `action: status` `GET /api/blog`; `entries` `GET /api/blog/entries?status=`; `approve` `POST /api/blog/approve/{id}`; `note` `POST /api/blog/note/{id}`; `reject` `POST /api/blog/reject/{id}`; `draft` `POST /api/blog/draft` |
| `roost.setup` | `action: status` `GET /api/setup`; `start` `POST /api/setup/start`; `say` `POST /api/setup/say`; `save` `POST /api/setup/save`; `cancel` `POST /api/setup/cancel` |

The Round-2 RPCs return the raw JSON body of the Roost response as `{ result }`; the
Roost error string (`Roost METHOD path -> HTTP status: body`) is surfaced in the panel.

## Tabs

- **Room** — birds, health, intent, live feed (oldest → newest) styled like Paseo's chat stream, Paseo-style composer pinned at the bottom with a persisted draft, pause/resume/trigger (polled).
- **Tasks** — open tasks by default with a "Show done (N)" toggle (done/cancelled sorted newest first), a search box over all tasks (title, description, notes), status pills, add-task row (persisted draft), status cycle (`todo -> in_progress -> done -> todo`), delete, per-task notes (persisted drafts).
- **Workspaces** — workspace cards plus a setup assistant (Add / Edit / Remove) that writes the `workspaces:` entry to roost.yaml, prefilled from the Paseo workspace the panel is open on.
- **Shifts** — current shift, guided "set the next shift" form (pick → confirm), Next shift, vote panel (open, cast, close, tally).
- **SSH** — pending borrowing requests with Approve (one-off), Approve 1h, Deny; open windows; host list.
- **Blog** — counts, pending entries with Approve / Reject / Add note, and a draft form.
- **Setup** — setup steward status, Start interview, Say + reply, Save, Cancel.

Each tab shows read-only data for any token; mutating actions need the matching role
(`post`, `control`, `approve`; setup and most shift/task edits need `control`/operator)
and show the 403 error if the token lacks it.

## Requirements

- Paseo 0.13.0 or newer with plugin support.
- A running Roost server reachable at the configured `baseUrl`.

## How the plugin is built

Roost is a **backend**; the plugin is one of its client surfaces (the others are the
HTTP API, the status page, the CLI and ACP). The plugin contains no Roost logic of
its own — every panel action is an HTTP call to the running `roost serve`, so the
server's role model is the single source of truth for what a token may do.

```
Paseo host                                   Roost server (127.0.0.1:8787)
┌───────────────────────────────┐  RPC     ┌──────────────────────────────┐
│ client tab (React Native)     │─────────▶│ index.server.ts handlers     │
│  useRpc(roost.tasks, …)       │          │  → server/roost-api.ts fetch │──▶ REST /api/*
│  TasksTab / ShiftsTab / …     │◀─────────│  (Authorization: Bearer …)   │
└───────────────────────────────┘  result  └──────────────────────────────┘
```

- **Client** (`index.client.tsx`, `client/`): registers the workspace panel and a
  Command Center entry. `RoostPanel.tsx` is a tab shell; each tab is its own
  component using `@tanstack/react-query` for fetching/invalidating and
  `react-native` primitives only (no extra dependencies).
- **Server** (`index.server.ts`, `server/roost-api.ts`): reads the host settings
  (`baseUrl`, `token`), registers one handler per RPC, and returns the Roost JSON
  body as `{ result }`. Errors surface as `Roost METHOD path -> HTTP status: body`.
- **Shared** (`shared/rpc.ts`, `shared/settings.ts`): zod schemas for the RPC
  input/output contracts and the host-settings schema. Adding a new panel action is
  three small edits: a client method in `server/roost-api.ts`, an `action` case in
  the zod input/output in `shared/rpc.ts`, and a branch in the `index.server.ts`
  handler.

### Development

```bash
cd paseo-plugin
npm install            # dev deps: @getpaseo/* 0.13.0, react, react-native types, zod, typescript
npm run typecheck      # tsc --noEmit; must stay clean
```

The plugin is validated by `npx tsc --noEmit` plus the documented HTTP contract;
an end-to-end click test needs a running Paseo host with the panel open. The
Roost side of the contract is covered by the API tests
(`tests/test_tasks.py`, `tests/test_shifts.py`, `tests/test_ssh.py`,
`tests/test_blog.py`, `tests/test_setup.py`, `tests/test_client_surfaces.py`).

### Permissions in the UI

The panel shows read-only data with any token. Mutating actions need the matching
role on the server (`post` for new tasks/comments/votes/drafts, `control` for
status/pause/shift/setup, `approve` for SSH/blog approvals); an operator key
(`server.token`) is `admin`. A 403 from the server is shown inline in the tab
(the message names the role required), it is not hidden.

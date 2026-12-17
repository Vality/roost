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
| `client/RoostPanel.tsx` | the panel shell (tabs) and the Room tab |
| `client/ui.tsx` | shared styles, buttons, inputs and pills |
| `client/TasksTab.tsx`, `ShiftsTab.tsx`, `SshTab.tsx`, `BlogTab.tsx`, `SetupTab.tsx` | the Round-2 tabs |

## Install

```bash
cd paseo-plugin
npm install
npm run typecheck
paseo plugin install --directory .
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

- **Room** — birds, health, intent, live feed, composer, pause/resume/trigger (polled).
- **Tasks** — task list with status pills, add-task row, status cycle (`todo -> in_progress -> done -> todo`), delete, per-task notes.
- **Shifts** — current shift, shift list with Set, Next shift, vote panel (open, cast, close, tally).
- **SSH** — pending borrowing requests with Approve (one-off), Approve 1h, Deny; open windows; host list.
- **Blog** — counts, pending entries with Approve / Reject / Add note, and a draft form.
- **Setup** — setup steward status, Start interview, Say + reply, Save, Cancel.

Each tab shows read-only data for any token; mutating actions need the matching role
(`post`, `control`, `approve`; setup and most shift/task edits need `control`/operator)
and show the 403 error if the token lacks it.

## Requirements

- Paseo 0.13.0 or newer with plugin support.
- A running Roost server reachable at the configured `baseUrl`.

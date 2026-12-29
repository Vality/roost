# Paseo plugin

`paseo-plugin/` is a TypeScript plugin for [Paseo](https://github.com/getpaseo) that
puts the Roost room in a workspace panel. It is a **thin client** over the Roost HTTP
API — start `roost serve` first.

## What it gives you

A tabbed workspace panel plus a Command Center entry ("Roost"):

| Tab | What you can do |
|---|---|
| **Room** | birds with role, model, state, health and current intent; the live feed oldest → newest; a composer pinned at the bottom for plain messages, `@mentions` and `!commands` (the half-typed draft survives tab switches and plugin reloads); pause/resume/trigger |
| **Tasks** | the shared task board: open tasks by default with a "Show done (N)" toggle for done/cancelled ones, a search box across all tasks (title, description, notes), status pills, add a task (title kept as a draft), cycle status (`todo → in_progress → done`), delete, leave a note |
| **Workspaces** | the agent workspaces: each isolated project root with its tools, permissions, sandbox profile, model, env keys and birds; a setup assistant (Add / Edit / Remove) writes the `workspaces:` entry to roost.yaml with validation hints; bird cards in Room show `ws <id>` when a bird acts in a workspace |
| **Shifts** | current shift, a guided "set the next shift" form (pick → confirm, with hints when shifts are empty or disabled), next shift, vote (open / cast / close, tally) |
| **SSH** | pending key-borrowing requests: Approve (one-off), Approve 1h, Deny; open windows |
| **Blog** | counts, pending drafts with Approve / Reject / Add note, and a draft form |
| **Setup** | the team-builder steward: start, say, save, cancel |

## Install and configure

```bash
cd paseo-plugin
npm install
npm run typecheck          # tsc --noEmit; must be clean
paseo plugin install .
# or: paseo plugin add /path/to/roost/paseo-plugin
```

Then set the plugin's host settings:

| Setting | Default | Notes |
|---|---|---|
| `baseUrl` | `http://127.0.0.1:8787` | the running `roost serve` — set it to your room's `server.port` (the deployed room runs on `http://127.0.0.1:8788`) |
| `token` | *(none)* | an operator key (`server.token` / `ROOST_TOKEN`) — grants the admin role over HTTP |

Host settings are stored by the Paseo daemon in
`~/.paseo/plugin-settings/roost/roost.json` (`{"version": 1, "values": {"baseUrl": "...", "token": "..."}}`,
`chmod 600`) — write it before first use or save it from the plugin's settings UI.

Open the **Roost** workspace panel or pick **Roost** in the Command Center.

> Paseo's built-in agent providers are ACP clients (`runAcpProvider`), but there is no
> user-facing "custom ACP provider" config in Paseo 0.22 — watching the room from
> Paseo is done through this plugin, not through `roost acp`. `roost acp` remains the
> endpoint for editors (Zed etc.).

## RPCs

The plugin registers 11 RPCs. The first five are the v0.1 room surface; the rest
return the raw Roost JSON body as `{ result }`:

| RPC | Calls |
|---|---|
| `roost.status` | `GET /api/roost` |
| `roost.feed` | `GET /api/messages` |
| `roost.say` | `POST /api/messages` (a `!command` or `@mention` works here too) |
| `roost.trigger` | `POST /api/birds/{id}/trigger` |
| `roost.control` | `POST /api/pause`, `/api/resume`, `/api/birds/{id}/pause|resume` |
| `roost.tasks` | `list` / `add` / `update` / `remove` / `note` → `/api/tasks…` |
| `roost.workspaces` | `list` / `show` → `GET /api/workspaces[/{id}]`; `add` / `update` / `remove` → `POST` / `PUT` / `DELETE /api/workspaces[/{id}]` (the Workspaces tab's setup assistant) |
| `roost.shifts` | `status` / `next` / `openVote` / `castVote` / `closeVote` / `setShift` |
| `roost.ssh` | `status` / `approve` / `deny` |
| `roost.blog` | `status` / `entries` / `approve` / `note` / `reject` / `draft` |
| `roost.setup` | `status` / `start` / `say` / `save` / `cancel` |

## How it is built

```
Paseo host                                   Roost server (127.0.0.1:8787)
┌───────────────────────────────┐  RPC     ┌──────────────────────────────┐
│ client tab (React Native)     │─────────▶│ index.server.ts handlers     │
│  useRpc(roost.tasks, …)       │          │  → server/roost-api.ts fetch │──▶ REST /api/*
│  TasksTab / ShiftsTab / …     │◀─────────│  (Authorization: Bearer …)   │
└───────────────────────────────┘  result  └──────────────────────────────┘
```

| File | Role |
|---|---|
| `paseo-plugin.json` | plugin manifest (`id: roost`, requires Paseo ≥ 0.13) |
| `index.server.ts` | host settings (`baseUrl`, `token`) and the RPC handlers |
| `server/roost-api.ts` | tiny `fetch` client for the Roost HTTP API |
| `shared/rpc.ts`, `shared/settings.ts` | zod contracts for the RPCs and the host settings |
| `index.client.tsx` | registers the workspace panel and the Command Center entry |
| `client/RoostPanel.tsx` | the panel shell (Paseo-style segmented tabs) and the Room tab (chat-style feed + composer) |
| `client/ui.tsx` | Paseo-matched design tokens and controls: segmented tabs, buttons, labelled fields, chips, cards (theme colors, type scale, radii, hover/press states) |
| `client/drafts.ts` | persisted input drafts (memory + guarded localStorage) so tab switches and plugin reloads keep what was typed |
| `client/WorkspacesTab.tsx` | workspaces + the workspace setup assistant (Add / Edit / Remove via `roost.workspaces`) |
| `client/TasksTab.tsx`, `ShiftsTab.tsx`, `SshTab.tsx`, `BlogTab.tsx`, `SetupTab.tsx` | the Round-2 tabs (Shifts includes the guided "set the next shift" form) |

### Adding an action

Three small edits:

1. a client method in `server/roost-api.ts`;
2. an `action` case in the zod input/output in `shared/rpc.ts`;
3. a branch in the `index.server.ts` handler.

### Development

```bash
cd paseo-plugin
npm install            # dev deps: @getpaseo/* 0.13.0, react, react-native types, zod, typescript
npm run typecheck      # tsc --noEmit
```

## Permissions

The panel shows read-only data with any token. Mutating actions need the matching
role on the server:

| Action | Role needed |
|---|---|
| post a message, add a task, vote, draft a blog post | `member` (`post`) |
| pause/resume, trigger, edit/delete tasks, run or close a vote, setup | `operator` (`control`) |
| approve/deny SSH requests, approve/note/reject blog entries | `operator` / `admin` (`approve`) |
| change settings / users | `admin` |

An operator key is `admin`. A 403 from the server is shown inline in the tab — the
message names the role required.

## Verification

The plugin has no automated runtime test (it needs a Paseo host to run). It is
verified by `npm run typecheck` (`tsc --noEmit`, strict) plus the HTTP contract,
which the Roost API tests cover (`tests/test_tasks.py`, `tests/test_shifts.py`,
`tests/test_ssh.py`, `tests/test_blog.py`, `tests/test_setup.py`,
`tests/test_client_surfaces.py`).

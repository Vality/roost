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
| `shared/rpc.ts` | the RPC contracts (`roost.status`, `roost.feed`, `roost.say`, `roost.trigger`, `roost.control`) |
| `shared/settings.ts` | host settings schema |
| `index.client.tsx` | registers the workspace panel and a Command Center entry |
| `client/RoostPanel.tsx` | the panel component |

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

## Requirements

- Paseo 0.13.0 or newer with plugin support.
- A running Roost server reachable at the configured `baseUrl`.

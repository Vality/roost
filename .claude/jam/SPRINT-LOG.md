# Roost — sprint ledger (0.2 → 0.9)

One row per completed sprint. Details (items, commits, tests, live evidence, deferred
items, reassessment notes) are appended below the table after each sprint.

| Sprint | Version | Tag | Date | Theme | Status | Tests | Live |
|---|---|---|---|---|---|---|---|
| 1 | v0.3.0 | `v0.3.0` | | Hardening pass | planned | | |
| 2 | v0.4.0 | `v0.4.0` | | Sandbox & deployment | planned | | |
| 3 | v0.5.0 | `v0.5.0` | | Client surfaces & QOL | planned | | |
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

_started: 2026-12-17T08:40Z — status: in progress_


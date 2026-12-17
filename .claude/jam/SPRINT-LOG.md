# Roost — sprint ledger (0.2 → 0.9)

One row per completed sprint. Details (items, commits, tests, live evidence, deferred
items, reassessment notes) are appended below the table after each sprint.

| Sprint | Version | Tag | Date | Theme | Status | Tests | Live |
|---|---|---|---|---|---|---|---|
| 1 | v0.3.0 | `v0.3.0` | 2026-12-17 | Hardening pass | done | 203 passed | 12/12 passed |
| 2 | v0.4.0 | `v0.4.0` | 2026-12-17 | Sandbox & deployment | done | 212 passed | health/unit check |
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


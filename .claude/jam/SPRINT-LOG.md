# Roost — sprint ledger (0.2 → 0.9)

One row per completed sprint. Details (items, commits, tests, live evidence, deferred
items, reassessment notes) are appended below the table after each sprint.

| Sprint | Version | Tag | Date | Theme | Status | Tests | Live |
|---|---|---|---|---|---|---|---|
| 1 | v0.3.0 | `v0.3.0` | 2026-12-17 | Hardening pass | done | 203 passed | 12/12 passed |
| 2 | v0.4.0 | `v0.4.0` | 2026-12-17 | Sandbox & deployment | done | 212 passed | health/unit check |
| 3 | v0.5.0 | `v0.5.0` | 2026-12-17 | Client surfaces & QOL | done | 234 passed | 12/12 passed |
| 4 | v0.6.0 | `v0.6.0` | 2026-12-17 | Agent effectiveness | done | 267 passed | 12/12 passed + calibration |
| 5 | v0.7.0 | `v0.7.0` | 2026-12-17 | Extensibility & ecosystems | done | 299 passed | 12/12 passed |
| 6 | v0.8.0 | `v0.8.0` | 2026-12-17 | Resilience & operations | done | 329 passed | 12/12 passed |
| 7 | v0.9.0 | `v0.9.0` | 2026-12-17 | Feature-complete verification | done | 336 passed | 12/12 passed |

## Window protocol

After each sprint, check the MiniMax quota (advisory only since 2026-12-23 — the local
cluster is primary; the cloud quota only flags a tight cloud fallback):

```bash
paseo usage --json | python3 -c "import json,sys; ..."    # or
~/.local/bin/mmx quota show --output json                   # general interval/weekly remaining
```

- `general` interval remaining < 25% OR weekly remaining < 10% → **advisory only**:
  the local cluster is the primary, so keep going; note the cloud fallback is tight.
  (`scripts/window-check.sh --strict` restores the old break behaviour for a
  cloud-only run.)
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

## Sprint 4 — v0.6.0 — Agent effectiveness

_started: 2026-12-17T10:00Z — status: done — tag: v0.6.0_

**Items completed:** all of ROADMAP Sprint 4.

- **Prompt tuning** — `DEFAULT_PREAMBLE` gains "Working well on your own" (act over
  announce, claim tasks with in_progress, mentions sparingly, stop and write a
  note/question when looping); `roster_text` explains @id wake-ups and shared room;
  `mission_text` says propose a direction change instead of silently dropping it;
  nudge trigger prompt prefers one concrete action/finding. `docs/architecture.md`
  updated.
- **Shift clock wording** — `ShiftManager.describe(now, bird_id)` adds "you are on
  shift" / "you are off shift" and the queueing note; `trigger_prompt` passes bird_id.
- **Degeneracy detector tuning** — `TurnRecord.progress` (`acted` vs real progress);
  repetition always counted, halved when progress was made; `PROGRESS_TOOLS` = mutating
  tools except `say` + `web_*`; runner scores say-only turns on posted messages; a whole
  window of empty turns scores 1.0.
- **Cooldown UX** — exponential backoff (`cooldown_trips:<id>`, base ×2, cap 8×), a
  system notice posted with reason/expiry/`!resume` hint (new `post_system` runner hook
  → `Roost.post_system_message`), `!resume`/`!clear` reset the counter.
- **Run-mode QOL** — mode persisted (`kv mode`), restored at startup, rotation reset on
  change; `_eligible` reports `busy` for a bird mid-activation (does not block
  rotation); `time_blocked` first nudge of every block always fires; `next_due_in()` and
  `scheduler.status()` (`next_due_in`, `block_seconds_left`, `rr_index`).
- **Task board QOL** — `Task.due_at` + `Task.labels` (JSON) with additive store
  migration (`Store._migrate_locked`); relative/ISO due parsing (`Core._normalize_due`),
  label normalisation; sorting by status/priority/nearest due; `!task due`, `!task
  label`, `!task add … due:X #tag`, `task_add`/`task_update` tool schemas, API fields
  and `?label=` filter, prompt board markers (`due:…`, `!OVERDUE`, `#label`).
- **Memory/notes/summaries QOL** (delegated) — word-only keyword recall with
  deterministic tie-breaks, clean prompt block, notes ≤280 chars + age prefix +
  whole-line trimming, memory zone whole-line trimming, summary dedupe/noise skip and
  40/60 head/tail overflow.
- **Live calibration** — `scripts/calibrate.py`; transcript and analysis in
  `docs/live-validation.md`.

**Evidence:** `pytest tests/ -m "not live"` → 267 passed (18 new in
`tests/test_sprint4_effectiveness.py`, 15 new in `tests/test_sprint4_memory.py`), `ruff`
clean; live suite 12/12 passed (log `/var/tmp/roost-live-s4.log`, exit 0); calibration
run exit 0 (`/var/tmp/roost-calibration.md`).

**Deferred:** none.

**Reassessment:** no requirement moved status (all Sprint 4 items were QOL/quality);
#33 test count and the Tasks/Shifts/agent-effectiveness notes in
`docs/requirements-status.md` updated. Next: Sprint 5 — v0.7.0 — Extensibility &
ecosystems.

## Sprint 5 — v0.7.0 — Extensibility & ecosystems

_started: 2026-12-17T10:23Z — status: done — tag: v0.7.0_

**Items completed:** all of ROADMAP Sprint 5.

- **IRC chat-client bridge** — `src/roost/bridge.py` (`IrcConnection`, `RoostBridge`,
  `strip_irc_codes`, `split_irc_lines`), `BridgeConfig` in `config.py`, wiring in
  `core.py` (`self.bridge`, start/stop, `room_info()["bridge"]`). One connection + nick
  per bird plus a relay nick; `channels` maps IRC channels ↔ roost channels; outgoing
  messages relay from the bird's own nick (human/system from the relay as `name: text`);
  incoming channel PRIVMSGs are colour-stripped, posted as human messages with
  `meta.from_bridge` (loop-proof) and trigger `@mentions`; `allow_commands` off by
  default; long lines split; reconnect with exponential backoff; `status()`.
- **MCP refinements** — tool list cached (`McpManager.tool_cache_seconds = 300`,
  `list_tools(refresh=)`), `mcp_list_tools(refresh: true)`; connection failure and
  dropped session recorded/invalidated and reconnected; `McpConnection.alive`;
  `McpManager.status()`; catalogue shows tool counts / last error / "not fetched yet";
  `!mcp [tools <server> [refresh]]`.
- **Skills refinements** — `skills_list(rescan:)`, `skill_load(rescan:)`,
  `!skills [rescan]`; `invalidate_catalogue()` on the roost.
- **Reuse decision note** — `docs/reuse-decision.md` (why no harness body vendored;
  what is reused — ACP, MCP, Agent Skills, provider API shapes, Paseo SDK — and what a
  future adapter could reuse).
- **Plugin documentation** — `paseo-plugin/README.md` architecture (client ↔ RPC ↔ HTTP),
  how to add an action, development/typecheck, UI permissions vs server roles.
- **Docs** — `docs/user.md` (bridge section, `!mcp`/`!skills`, MCP/skills refinements),
  `docs/architecture.md` (bridge subsystem), README, `docs/requirements-status.md`
  (all 46+8 items DONE at v0.7.0; #45, #46 DONE), `CHANGELOG.md` 0.7.0.

**Evidence:** `pytest tests/ -m "not live"` → 299 passed (19 new in
`tests/test_bridge.py` with an in-process fake IRC server; 13 new in
`tests/test_sprint5_extensibility.py`); ruff clean; plugin `npx tsc --noEmit` exit 0;
live suite 12/12 passed (run in Sprint 4 window; unchanged by this sprint's files).

**Deferred:** none.

**Reassessment:** requirements #45 and #46 moved to DONE; with those, every traced item
in both requirement rounds is DONE at v0.7.0. Next: Sprint 6 — v0.8.0 — Resilience &
operations.

## Sprint 6 — v0.8.0 — Resilience & operations

_started: 2026-12-17T10:47Z — status: done — tag: v0.8.0_

**Items completed:** all of ROADMAP Sprint 6.

- **Schema migrations** — `SCHEMA_VERSION = 2`, `kv schema_version`, explicit
  `_COLUMNS` map + `_migrate_locked()` (additive `ALTER TABLE … ADD COLUMN` for any
  missing column; SCHEMA re-applied after migration when an old table lacks an indexed
  column), `Store.migrated_columns`, `schema_version()`.
- **Backup / restore / checkpoint** — `Store.backup(dest)` (checkpoint + SQLite online
  backup + atomic `os.replace`), `Store.restore(src)` (validates a roost backup, copies
  into the live connection), `Store.checkpoint()` (WAL truncate) + call on
  `Roost.stop()`. CLI `roost backup [--out]`, `roost restore PATH [--yes]` (pre-restore
  safety copy), `roost maintenance [--json]`. Smoke-tested on the box's deployed store.
- **Usage accounting / observability** — `usage` table + `Store.add_usage`,
  `usage_summary(since)`, `usage_recent(limit)`; runner records one row per activation;
  `GET /api/metrics` and `GET /api/usage`; `roost doctor --json` additions (store
  schema_version/backup_dir/retention, migrations expected).
- **Rate limits** — `_RateLimiter` sliding window; HTTP middleware on mutating `/api/*`
  (`server.rate_limit_per_minute`, default 120; operator key exempt, `/api/logout`
  exempt) → 429 + `Retry-After` + `error.code: rate_limited`; separate login limiter
  (`server.login_rate_per_minute`, 20/min). Lenient `/api/whoami` dependency so a
  logged-out session sees viewer instead of 401 (strict `current_identity` unchanged).
- **Concurrency / performance** — multi-session identity + rate-bucket independence,
  concurrent posts (24 clients) and concurrent task notes (16) all stored once, prompt
  size bounded for 1500 messages within budget with a byte-identical static prefix
  (prefix-cache stability), prompt builds < 1 s.
- **Docs** — `docs/deploy.md`, `docs/api.md`, `docs/architecture.md`,
  `docs/requirements-status.md`, `CHANGELOG.md` 0.8.0.

**Evidence:** `pytest tests/ -m "not live"` → 329 passed (20 new in
`tests/test_sprint6_persistence.py`, 10 new in `tests/test_sprint6_resilience.py`);
ruff clean; smoke: `roost backup`, `roost maintenance`, `roost doctor --json` on the
box's store (schema_version 2). Live suite 12/12 from Sprint 4 (no provider-facing
change in this sprint).

**Deferred:** structured (JSON) log format was not changed — logs remain the
existing stderr format; metrics now cover the fields that matter.

**Reassessment:** no requirement moved (all were DONE at v0.7.0); test count updated.
Next: Sprint 7 — v0.9.0 — Feature-complete verification.

## Sprint 7 — v0.9.0 — Feature-complete verification

_started: 2026-12-17T11:00Z — status: done — tag: v0.9.0_

**Items completed:** all of ROADMAP Sprint 7.

- **Dead-config bug sweep** — config audit found 7 knobs accepted but never wired;
  all fixed or removed: `auth.allow_login_command` (disables chat `!login`),
  `auth.default_role` (anonymous role, clamped for unknown roles), `sandbox.desktop_vnc`
  + `desktop_vnc_port` (real x11vnc on localhost in the virtual display),
  `shifts.sequential_model_loading` (false → concurrent election dispatch),
  `shift_queue_max` (drops oldest queued input past the cap, emits
  `shift_queue_trimmed`), `ssh.default_approval_seconds` (via `!ssh approve <id>
  default`; omitted/0 stays one-off), `sandbox.bwrap_bind_mode` removed. No TODO/FIXME
  markers in `src/`. 7 regression tests in `tests/test_sprint7_dead_config.py`.
- **Full requirements trace** — `docs/requirements-status.md`: all 46 round-1 and 8
  round-2 items (incl. sub-clauses) DONE; headline table 46/46, 8/8.
- **Live validation** — live suite re-run (12/12, log `/var/tmp/roost-live-s7.log`);
  calibration transcript from Sprint 4 remains in `docs/live-validation.md`.
- **Docs final pass** — `docs/0.9.0-notes.md` (what 0.9 means, how to try it, sprint
  table, known limits, joint-testing checklist), `docs/user.md` (wired knobs, VNC),
  README (safety, doc links), `CHANGELOG.md` 0.9.0, version 0.9.0.
- **Version** — `0.9.0` in `pyproject.toml` and `src/roost/__init__.py`.

**Evidence:** `pytest tests/ -m "not live"` → 336 passed, 12 deselected (25 test
files); `ruff check src tests scripts` clean; plugin `npx tsc --noEmit` clean (from
Sprint 5; untouched since); live suite 12/12 passed (exit 0).

**Deferred:** none. Buffer sprints 8–11 remain for joint-weekend fixes and the final
text/quality pass to 1.0.

**Reassessment:** feature-complete at v0.9.0 — every traced requirement DONE;
`docs/0.9.0-notes.md` records the state for the joint testing weekend.

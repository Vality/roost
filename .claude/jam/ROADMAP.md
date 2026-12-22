# Roost — roadmap 0.2 → 0.9

**Purpose.** A sprint plan that takes Roost from v0.2.0 (feature-complete for round 1 + 2,
with a verified security/hardening backlog) to **v0.9.0 — feature complete against every
specified requirement, ready for a joint testing weekend and a final text/quality pass
before 1.0.**

Times are fictional (the work runs in AI time); the mental process is the real one: one
sprint per 5-hour provider window, each sprint is a coherent, tested, documented,
tagged state, and the codebase is reassessed against this roadmap after every sprint.

## Ground rules (every sprint)

1. **One sprint at a time.** Implement → test → docs → reassess against this roadmap →
   record state → commit → tag `v0.X.0` → push → quota check.
2. **Concurrency:** at most **1–2 background agents** per sprint (the harness cap is 4;
   stay low so a session exit cannot destroy a wave).
3. **Verification gate per sprint:**
   - `pytest tests/ -m "not live"` green, `ruff check src tests` clean;
   - live suite (`tests/test_live.py`) run at least once per sprint or before a tag;
   - every roadmap item for the sprint ticked off in `SPRINT-LOG.md` with evidence
     (file + test name), or explicitly deferred with a reason.
4. **Reassessment after each sprint.** Re-read the two verbatim requirement files and
   `docs/requirements-status.md`; update the status table; re-rank the next sprint's
   items against what the code actually does now; anything discovered becomes an item
   in the next sprint or in `docs/requirements-status.md` gaps.
5. **State recording after each sprint:**
   - `.claude/jam/SPRINT-LOG.md` — ledger row + what changed (items, commits, tests, live
     evidence, deferred items, assessment notes);
   - `.claude/jam/journal/NNN-sprint-<n>.md` — journal entry with the mandatory header
     (`journal_kind: narrative`, `phase: execute`, `date`, `agent: none`, `verdict`);
   - `docs/requirements-status.md` and `CHANGELOG.md` updated;
   - `STATE.md` `updated_at` / `last_commit` refreshed;
   - git tag `v0.X.0` pushed, branch `main` pushed.
6. **Provider-window check after each sprint** (`paseo usage --json` or
   `~/.local/bin/mmx quota show --output json`):
   - if MiniMax `general` interval remaining < 25% or weekly remaining < 10%, take a
     break: run a background `sleep` until the interval resets (the windows reset every
     5 h; weekly resets Monday 00:00 UTC), then resume the next sprint;
   - otherwise continue straight to the next sprint.
   Helper: `scripts/window-check.sh` prints remaining % and the next reset time.
7. **Decisions made autonomously** go to `.claude/questions_for_user.md` with rationale.
8. **No unattended reboot / destructive ops** — never reboot or poweroff the box.

## Sprint map (0.2 → 0.9)

| Sprint | Version | Theme | Primary goal |
|---|---|---|---|
| 1 | v0.3.0 | **Hardening pass** | Close every security finding (Critical → Low), wire or remove dead config, gate MCP, per-tool permissions, containment/SSRF, tests |
| 2 | v0.4.0 | **Sandbox & deployment** | `user` + `desktop` sandbox profiles, systemd user unit install path + doctor check, deployment docs |
| 3 | v0.5.0 | **Client surfaces & QOL** | Paseo plugin round-2 panels, status page polish, CLI/REPL QOL, setup `--check`, API completeness |
| 4 | v0.6.0 | **Agent effectiveness** | Prompts & objectives, degeneration/health tuning, run-mode QOL, task board QOL, memory/notes/summaries QOL, live calibration |
| 5 | v0.7.0 | **Extensibility & ecosystems** | Chat-client bridge (stretch), MCP/skills refinements, reuse design note, plugin docs |
| 6 | v0.8.0 | **Resilience & operations** | Store migrations/upgrade, backup/restore, observability/metrics, rate limits, retention, multi-session tests |
| 7 | v0.9.0 | **Feature-complete verification** | Full requirements trace, complete live validation, docs pass, bug sweep, release notes — declare feature complete |
| 8–11 | buffer | Spillover / fixes | Whatever the reassessments after sprints 1–7 add or push over |

Sprints may be re-ordered or split by a reassessment; the version tags stay sequential
(0.3.0 → 0.9.0).

---

## Sprint 1 — v0.3.0 — Hardening pass — DONE 2026-12-17 (tag v0.3.0)

Source: `docs/security-scan-auth.md` + `docs/requirements-status.md` gaps 1–4.

**Security (must):**
- [ ] **C1** `/api/login` requires the operator key when a token is configured; first
      password login no longer bootstraps `admin` when a server token is configured;
      optional bootstrap secret (`ROOST_BOOTSTRAP_SECRET`) required for the first
      enrolment when set.
- [ ] **C2** operator key no longer accepted from the URL query string (HTTP, WS, SSE,
      status page); status page reads the key from the URL fragment and keeps it in
      `sessionStorage`; `Referrer-Policy: no-referrer`.
- [ ] **H1** sessions bounded + TTL (`auth.session_ttl_seconds`), deleted on logout,
      WS session key is random (not `id(ws)`), deleted on disconnect.
- [ ] **H2** ACP `initialize` meta `osUser`/`user` only honoured when the peer uid was
      verified (`SO_PEERCRED` on the unix socket); stdio ignores meta OS identity.
- [ ] **H3** `/api/setup/save` (and `!setup save <path>`) may only write the configured
      config/output path unless the caller is `admin`; path outside the allowed root
      is rejected.
- [ ] **M1** login throttling: per-name failure counter, exponential lockout
      (`auth.max_login_attempts`, `auth.lockout_seconds`), constant-time work on unknown
      names (dummy scrypt).
- [ ] **M2** invalid role in `!users add` / `register_with_password` → explicit error.
- [ ] **M3** `!shift vote` closing an open vote requires the `control` capability
      (member may cast a vote, not close it).
- [ ] **M4** `can_run_command` operator branch excludes `ADMIN_COMMANDS`; drop `config`
      from `OPERATOR_COMMANDS`.
- [ ] **M7** `generator_command` validation in the setup validator (no shell meta
      characters, known generator shape).
- [ ] **L1** unix socket created under `umask 0o007`; refuse to unlink a live socket.
- [ ] **L2** ACP unix socket with unknown peer uid → close connection (no anonymous
      fallback).
- [ ] **L4** SSH temp key lives in a private `0700` temp dir, removed afterwards.
- [ ] **L6** `read_file` / `list_dir` confined to the working directory unless
      `permissions.read_outside_cwd: true`.
- [ ] **L7** `web_fetch` blocks loopback / private / link-local hosts (redirects
      re-checked); `web.allow_private` config escape hatch.
- [ ] **L8** session header shape validated; bounded session store.
- [ ] **L9** remove `identity_from_request(os_user=...)` footgun.
- [ ] **L10** `POST /api/messages` can no longer set `author_type` (always `human`);
      read-only gate applies to every external message.

**Config wiring (must):**
- [ ] `classifier.gate_tools` honoured centrally in `ToolRegistry.execute` (names or
      categories); `Tool.gated` removed as a dead field; default gate list includes
      `mcp_call` so MCP tools are classified.
- [ ] `classifier.fail_closed` honoured (false → fail open, documented).
- [ ] `budget.recent_pct` honoured as the cap on the verbatim zone; remove the dead
      `short_chunk`, `medium_chunk`, `history_verbatim_messages` knobs and their docs.
- [ ] docs (`user.md`, `api.md`, `architecture.md`, `README.md`) updated for every
      changed behaviour; `docs/security-scan-auth.md` marked resolved per finding.

**Tests (must):** one test per fixed finding (the attack must now fail), plus
multi-session concurrency, "every default gated tool is gated by the classifier",
store reopen, and the existing suite updated (WS header auth, query-token removal).

**Acceptance:** all 178+ non-live tests green, `ruff` clean, live suite green, every box
above ticked or explicitly deferred with a reason.

---

## Sprint 2 — v0.4.0 — Sandbox & deployment — DONE 2026-12-17 (tag v0.4.0)

Requirements: round 1 #27 (sandbox own account / virtual desktop) and #31 (systemd
service actually deployed), `docs/requirements-status.md` gaps 5–6.

- [ ] sandbox `user` profile: run a bird's shell as a configured OS account
      (`sandbox.host_user` / per-bird `user`), with tests (skip when not available).
- [ ] sandbox `desktop` profile: Xvfb + x11vnc wrapper for a virtual display (needs
      `xvfb-run`/`Xvfb`; degrade cleanly when absent), config keys + docs.
- [ ] `roost install-service` (or documented one-step) + `roost doctor` check for the
      unit; install and verify the user unit here (no root, no reboot needed).
- [ ] nspawn fallback documented in README.
- [ ] live/manual validation notes.

## Sprint 3 — v0.5.0 — Client surfaces & QOL — DONE 2026-12-17 (tag v0.5.0)

- [x] Paseo plugin round-2 panels/RPCs: task board, shifts, SSH approvals, blog,
      setup; typecheck clean.
- [x] status page: auth/role hint, vote panel, blog preview link, SSH approve/deny
      buttons (operator key via sessionStorage).
- [x] CLI QOL: `roost setup --check <file>` (validate-only), `roost doctor --json`
      additions, `roost status` bird table polish, `roost repl` improvements.
- [x] API completeness: `GET /api/openapi.json` check; consistent 401/403 bodies.
- [x] docs updated.

## Sprint 4 — v0.6.0 — Agent effectiveness — DONE 2026-12-17 (tag v0.6.0)

- [x] prompt tuning (preamble, roster, shift clock wording), review with live runs.
- [x] objectives/mission QOL, degeneracy detector tuning, cooldown UX.
- [x] run-mode QOL (alternating/time-blocked/concurrent/fast edge cases).
- [x] task board QOL (due dates + labels added) — decide + implement.
- [x] memory/notes/summaries QOL (recall quality, summary length, aging).
- [x] live calibration run against DeepSeek-Flash; record transcripts.

## Sprint 5 — v0.7.0 — Extensibility & ecosystems — DONE 2026-12-17 (tag v0.7.0)

- [x] chat-client bridge (stretch goal): a working adapter (IRC first — local-friendly,
      no bot registration) mapping birds ↔ bot accounts; config + docs + tests with a
      fake/loopback server; if truly infeasible, document the decision.
- [x] MCP/skills refinements (catalogue hints, tool list caching).
- [x] reuse decision note (why no harness body vendored; what components were reused).
- [x] plugin documentation.

## Sprint 6 — v0.8.0 — Resilience & operations — DONE 2026-12-17 (tag v0.8.0)

- [x] store schema migrations / upgrade path from 0.1.x/0.2.x.
- [x] backup/restore (`roost backup` / `restore`), WAL checkpointing.
- [x] observability: structured log fields, metrics endpoint (`/api/metrics`), token/cost
      accounting per bird.
- [x] rate limits on mutating endpoints; retention maintenance check.
- [x] multi-session / multi-client concurrency tests; crash-recovery check.
- [x] performance: prefix-cache hit reporting, prompt-size regression test.

## Sprint 7 — v0.9.0 — Feature-complete verification — DONE 2026-12-17 (tag v0.9.0)

- [x] full requirements trace re-run: every round-1 and round-2 item DONE (no partial /
      missing left that is in scope).
- [x] complete live validation suite + transcripts in `docs/live-validation.md`.
- [x] docs final pass (user, architecture, api, acp, deploy, README, CHANGELOG).
- [x] bug sweep (open TODOs, dead config audit, error paths).
- [x] declare feature complete for the joint testing weekend; write `docs/0.9.0-notes.md`.

## Buffer sprints (8–11)

Reserved for spillover, reassessment-driven additions, joint-testing fixes, and the
final text/quality pass toward 1.0.

### Done in the buffer (pre-joint-testing, 2026-12-17)

- **Documentation website** — MkDocs Material site from `docs/` (`mkdocs.yml`, strict
  build, landing/getting-started/guide/paseo-plugin/website pages, SVG logo,
  `CHANGELOG.md`/`CREDITS.md` includes), GitHub Pages workflow
  (`.github/workflows/docs.yml`), `docs` extra, `tests/test_docs_site.py` (8 tests,
  incl. a strict build). Untagged (working state after v0.9.0).

### Owner-directed additions (buffer, 2026-12-22)

- [ ] **Agent workspaces — multiple isolated projects on one host** (extension of the
      tool / remote-access / machine-use work). Give the roost a first-class **workspace**
      concept so several projects can run side by side, each with its own isolation,
      permissions, content and tool set:
      - a workspace is a named root (a directory, a bwrap/nspawn container, or a remote
        host reachable via the SSH-borrow path) plus a configuration: filesystem root
        and bind mounts, sandbox profile / network access, per-workspace tool allowlist,
        secrets/env, and optionally its own model route or budget;
      - channels and birds bind to a workspace (a bird's shell/file tools resolve paths,
        cwd and permissions against its workspace instead of a single global
        `sandbox.workdir_root` / channel `cwd`); a bird can belong to several workspaces
        and switch context explicitly rather than by path guessing;
      - the classifier, permissions and approval gates apply per workspace (write
        outside the workspace root is denied; the workspace declares what it may touch);
      - operator surface: `roost workspace list|add|show|remove`, `/api/workspaces`, a
        Paseo plugin panel, and a `/workspace` chat command; the room shows which
        workspace a bird is acting in;
      - tests: two workspaces with different roots/tools on one host do not see each
        other's files, a tool call is denied outside the active workspace, switching
        workspaces changes the effective cwd/permissions;
      - design questions to settle first: is a workspace a property of the bird, the
        channel, or a first-class entity both reference; container lifecycle (start on
        demand, idle timeout); how much isolation is required (path confinement vs
        namespace/container boundary); secrets scoping per workspace.

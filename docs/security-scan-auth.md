# Security scan — authentication, authorization and trust boundaries

Read-only audit at `6f0ec44` (v0.2.0) of `auth.py`, `api.py`, `commands.py`,
`acp_agent.py`, `core.py`, `ssh.py`, `blog.py`, `setup.py`, `tools.py`, `web.py`.
Findings were re-verified against the code before this note was written.

**Summary.** The crypto core is sound: constant-time operator-key comparison, salted
scrypt password hashing, no plaintext retention, capability checks on every mutating HTTP
endpoint, parameterised SQL. The serious issues are in **bootstrap and session handling**,
plus two trust-boundary holes (`osUser` in ACP meta, `author_type` on `/api/messages`).
Nothing here requires a schema change; all are small, local fixes.

## Critical

**C1 — First `!login` / `POST /api/login` on a fresh roost silently mints an admin, and
the endpoint is unauthenticated.**
`auth.py:258-265` (bootstrap rule), `api.py:302-318` (no `check_token` dependency),
`commands.py:140` (`!login` is in `VIEWER_COMMANDS`).
On a roost with an empty `users` table, any caller can `POST /api/login {"password":"x"}`
and receive an `admin` session — even when `server.token` is set and every other route
returns 401, because `/api/login` ignores the token. `!login x` in chat does the same.
Fix: gate the first enrolment on the operator key or a configured bootstrap secret; make
`/api/login` respect `require_token`.

**C2 — Operator key accepted in the URL query string, which uvicorn writes to the access
log.**
`api.py:201` (`supplied or x_roost_token or token_q`), `api.py:266` (`?token=`),
`api.py:724-726` (WS `?token=`), `api.py:164` (status page reads `location.search`),
`cli.py:118` (uvicorn access log on). Every `?token=<admin key>` request lands verbatim in
stderr logs, browser history, `Referer`, and any proxy log.
Fix: accept the key only from `Authorization` / `X-Roost-Token` headers; if a query
token must remain for the status page, redact it in the log and set
`Referrer-Policy: no-referrer`.

## High

**H1 — Sessions are unbounded, never expire, and are not invalidated on logout; the
WebSocket key is `id(ws)`.**
`core.py:75,184-186` (plain dict), `api.py:315-316` (token creation), `api.py:320-327`
(logout rebinds the caller's own session to ANONYMOUS but leaves the entry),
`api.py:731-732` (`conn_key = sess_q or f"ws-{id(ws)}"`).
Unbounded growth on repeated logins (memory DoS); a recycled Python object address can
inherit a previously bound identity on a new WebSocket. Fix: TTL + bounded map, delete
on logout, random `secrets.token_urlsafe(16)` for the WS key and delete on disconnect.

**H2 — ACP `initialize` meta accepts a client-supplied `osUser`, allowing identity
spoofing.**
`acp_agent.py:112-118` — `m.get("osUser") or m.get("user")` → `login_os_user(...)` creates
the user with role `member` (or the configured `auth.os_users` role, e.g. admin) and marks
it authenticated. A client that should be an anonymous viewer can send
`_meta {"osUser":"root"}`. Fix: honour `osUser` only when the peer uid was read from
`SO_PEERCRED` (unix socket); for stdio, ignore it and require `!login` or a key.

**H3 — `/api/setup/save` (and `!setup save <path>`) lets an `operator` write an arbitrary
path.**
`api.py:634-638` (`need("control")`), `commands.py:741-742`, `setup.py:409-423,262-279`.
The path comes from the caller; the file is written as the roost's user, with only a
`.bak` copy of the previous file. `operator` is below `admin`, which the docs say owns
config editing. Fix: restrict the save path to `setup.output_path` / the configured config
path (or require `admin`); reject paths outside an allowed root.

## Medium

**M1 — No rate limiting, lockout, or backoff on login; unknown-name path is a timing
oracle and self-enrols.** (`api.py:302-318`, `commands.py:119-154`, `auth.py:249-277`).
`verify_password` is constant-time, but an unknown name skips scrypt entirely and, per C1,
creates an account. Fix: attempt counter + exponential backoff/lockout, dummy hash on
unknown names, bootstrap secret.

**M3 — `!shift vote` (no argument) lets a `member` close an open vote and change the
shift.** `commands.py:431-435` calls `close_vote()` without a `control` check; `shift` is
in both `MEMBER_COMMANDS` and `OPERATOR_COMMANDS` and the member branch is checked first
(`auth.py:322-323`). Opening a vote is intended as member-level; closing should need
`ident.can("control")`.

**M4 — `ADMIN_COMMANDS` also lists `config` inside `OPERATOR_COMMANDS`; the operator
branch in `can_run_command` returns true for it.** No `cmd_config` exists today, so no
exploit, but it fails open the moment a handler is added. Fix the operator branch to
exclude `ADMIN_COMMANDS`.

**M7 — `blog.generator_command` is config-controlled and run via `shlex.split` +
`create_subprocess_exec` (no shell).** Setup steward can propose it; an operator can save
a config setting it, then approve a post → arbitrary command as the roost user. Fix:
allow-list known generators or require `admin` to save a config that sets it.

## Low / Info

- **L1** unix socket created before `chmod 0660` — brief umask window; set `umask(0o007)`
  around `start_unix_server`; don't unlink a socket that is still connectable.
- **L2** `peer_uid_of_writer` returns `None` on failure → viewer (fail-closed) but should
  reject the connection instead of silently downgrading.
- **L3** same free-text path as H3 through `!setup save <path>`.
- **L4** SSH argv is a safe list (no shell); key temp file is 0600 and removed in a
  `finally`. Prefer a 0700 temp dir over `/tmp`.
- **L5** `classifier.fail_closed` and `gate_tools` are dead config; gating is hardcoded.
  **`mcp_call` is not gated** (`tools.py:995-998`, `gated=False`) — an MCP tool bypasses
  the classifier.
- **L6** `read_file` and `list_dir` are **not confined to the working directory**
  (`tools.py:453-481`) — a bird can read any path the roost user can read and post it to
  the feed. This contradicts the SSH borrow promise that "the bird never sees the key":
  `ssh.hosts[].key_path` is readable by the roost user, so a bird can `read_file` it
  unless the path is outside the roost user's rights. Fix: apply the same containment
  check as `write_file`, or an explicit `read_outside_cwd` permission.
- **L7** `web_fetch` has no host allow-list (SSRF to localhost/RFC1918).
- **L8** `X-Roost-Session` is unvalidated and grows `_identities`.
- **L9** `identity_from_request(os_user=...)` is unreachable from HTTP today but is a
  footgun; delete it or require a verified peer uid.
- **L10** `POST /api/messages` accepts client `author_type`; `"system"` skips the
  read-only gate at `core.py:238` (which only fires for `author_type == "human"`), so an
  anonymous viewer can post and @mention birds by sending `author_type: "system"`. Fix:
  restrict the field to `human` on the public endpoint.
- **M2** `!users add` silently coerces an unknown role to `member` instead of erroring
  (not exploitable; admin-only path).

## Resolution status (Sprint 1, v0.3.0)

| Finding | Status | Where |
|---|---|---|
| C1 login bootstrap/admin + unauthenticated `/api/login` | FIXED | `api.py` `/api/login` requires the key when a token is set; `auth.py` unknown names refuse self-enrol with a key; `ROOST_BOOTSTRAP_SECRET` for the first admin |
| C2 operator key in query string | FIXED | `api.py` `current_identity`/`check_token` headers only; WS auth message; status page reads `#key=` into sessionStorage; `Referrer-Policy: no-referrer` |
| H1 sessions unbounded/never expire/logout leaves entry; WS `id(ws)` | FIXED | `core.py` bounded TTL map + `unbind_identity`; `api.py` logout deletes; WS random key deleted on disconnect |
| H2 ACP `osUser` meta spoofing | FIXED | `acp_agent.py` `peer_uid_verified` only from SO_PEERCRED |
| H3 `/api/setup/save` arbitrary path | FIXED | `api.py` path only for admin; `commands.py` `!setup save <path>` admin-only |
| M1 login throttling / timing oracle | FIXED | `auth.py` per-name failure counter + exponential lockout, dummy scrypt on unknown/locked; HTTP 429 + Retry-After |
| M2 invalid role in `!users add` | FIXED | `auth.py register_with_password` raises ValueError; `commands.py` shows it |
| M3 member closes open shift vote | FIXED | `commands.py cmd_shift` requires `control` to open or close a vote |
| M4 operator ladder includes `config` | FIXED | `auth.py` operator branch excludes `ADMIN_COMMANDS`; `config` removed from `OPERATOR_COMMANDS` |
| M7 `generator_command` validation | FIXED | `setup.py` rejects shell operators and over-long argv |
| L1 unix socket umask/live-socket unlink | FIXED | `acp_agent.py` umask 0o007 + live-socket probe |
| L2 unknown peer uid → anonymous | FIXED | `acp_agent.py` closes the connection |
| L4 SSH temp key in world-traversable /tmp | FIXED | `ssh.py` private 0700 temp dir joined with the key file |
| L5 dead `fail_closed`/`gate_tools`, ungated `mcp_call` | FIXED | `classifier.py` honours fail_closed; `tools.py` central gate, `mcp_call` in the default list |
| L6 `read_file`/`list_dir` not confined | FIXED | `tools.py` containment unless `permissions.read_outside_cwd` |
| L7 `web_fetch` SSRF | FIXED | `web.py` blocks loopback/private/link-local, per-hop redirect check; `web_allow_private` escape hatch |
| L8 session header shape / bound | FIXED | bounded map (max_sessions), TTL |
| L9 `os_user` param footgun | FIXED | removed from `identity_from_request` |
| L10 `author_type` spoofing | FIXED | `api.py` `MessageIn` drops `author_type`; always `human` |
| M2 (note) silently coerced role | FIXED | explicit ValueError |

## Checked and OK

- Constant-time operator key compare (`auth.py:244`); missing key config returns `None`.
- Salted scrypt hashing, constant-time verify, malformed hashes rejected (`auth.py:107-131`).
- Password never persisted or echoed; `!login`/`!users` args redacted from the event log
  (`commands.py:90`) with a DB-dump regression test.
- Capability checks (`need(...)`) on every mutating HTTP endpoint; `need()` returns 403.
- Default role `viewer`; anonymous read-only.
- Session ids / ACP session ids unpredictable (`secrets.token_urlsafe(24)`, `uuid4`).
- SQL injection: parameterised queries throughout; the only f-string SQL uses a validated
  column whitelist.
- Blog slug: `[a-z0-9-]` only, no path traversal; front matter via `yaml.safe_dump`.
- Classifier fails closed on provider error, parse error and unknown verdict.
- SSH key copy is 0600 and unlinked in `finally`; argv list, no shell.
- Setup validation runs full pydantic validation before write; atomic write with backup.
- ACP `initialize` meta plumbing actually reaches the handler (SDK merges `_meta` into kwargs).

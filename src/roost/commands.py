"""Chat commands: `!pause`, `!resume`, `!trigger`, `!mission`, `!mode`, `!status`, ....

Commands can arrive in a human message (leading `!`), over the HTTP `/api/command`
endpoint, over ACP, or via the CLI. Each returns a short acknowledgement text.
"""

from __future__ import annotations

import logging
from typing import Any

log = logging.getLogger("roost.commands")

HELP_TEXT = """Roost commands:
- `!help` — this list
- `!pause` / `!pause <bird>` — pause all birds / one bird
- `!resume` / `!resume <bird>` — resume all / one bird
- `!trigger <bird> [text]` — wake a bird right now with an optional message
- `!mission <text>` — set the roost's standing mission
- `!mission` — show the mission
- `!mode <timer|fast|alternating|time_blocked|concurrent>` — set the run mode
- `!status` — health summary of every bird
- `!summary <period>` — rebuild/summarise the room for a period (e.g. 1h, 1d, 1w)
- `!task add <title> [| description] [@bird] [p1|p2|p3] [due:<when>] [#label]` — add a task (§board)
- `!task list` / `!task show <id>` — list the board / show one task with its notes
- `!task <id> <status> [| note]` — set status (todo|in_progress|blocked|done|cancelled) and optionally add a note
- `!task note <id> <text>` — leave a note on a task
- `!task assign <id> <bird|none>` — assign / unassign
- `!task due <id> <when|none>` — set a due date (e.g. `3d`, `12h`, `2026-12-20 17:00Z`)
- `!task label <id> <label> [<label> …|none]` — set labels on a task
- `!task rm <id>` — remove a task from the board
- `!task` — alias for `!task list`
- `!ssh` — show pending SSH borrow requests, approval windows and hosts
- `!ssh approve <id> [<window>]` — approve a request (one-off, or e.g. `15m` to allow the host for that long)
- `!ssh deny <id>` — deny a request
- `!ssh run <host> <command>` — (operator) run a command on a host directly, in an approval window
- `!shift` — show the active shift and time until the next one
- `!shift next` — advance to the next shift now (delivers that shift's queued inputs)
- `!shift <id>` — switch to a named shift now
- `!shift vote [shift-id]` — open/close a vote on which shift goes next (operator) or cast your vote
- `!shift election` — run a full election across every bird on its own model (operator; sequential)
- `!remember <text>` — add a shared long-term memory
- `!note <bird> <text>` — add a note to a bird's notebook
- `!clear <bird>` — reset a bird's local history and degeneration score
- `!birds` — list the birds and their roles
- `!workspace [show <id>]` — list the workspaces (isolated project roots, tools, permissions) and their birds
- `!mcp [tools <server> [refresh]]` — list MCP servers and their state, or one server's tools
- `!skills [rescan]` — list the skills available (optionally re-reading the skills dirs)
- `!about` — what the roost is
- `!whoami` — who you are in this session and what role you have
- `!login <password>` (or `!login <name> <password>`) — sign in; the password is verified and forgotten (never stored). Until then a session is read-only
- `!logout` — back to read-only
- `!users [list|add <name> <role> <password>|role <name> <role>]` — user management (operator/admin)
- `!blog` — show blog status and entries; `!blog show <id>`, `!blog note <id> <text>`,
  `!blog approve <id> [annotation]`, `!blog reject <id> [reason]`, `!blog draft <title> | <body>`
- `!setup` — start the team-builder interview (a one-off steward builds & validates a config)
- `!setup <answer>` — answer the steward; `!setup show`, `!setup fix`, `!setup save`, `!setup cancel`
- `!start` / `!stop` — start / stop the scheduler loop
- `@bird <text>` — (no `!`) mention a bird to trigger it immediately"""


class CommandHandler:
    def __init__(self, roost: Any):
        self.roost = roost

    async def handle(self, text: str, author: str = "operator", channel: str = "general",
                     identity: Any = None, session_key: str | None = None) -> str:
        """Parse and run a `!command`. `identity` (roost.auth.Identity) gates what is allowed;
        with no identity the caller is anonymous (viewer: read-only)."""
        from .auth import ANONYMOUS
        ident = identity or ANONYMOUS
        text = (text or "").strip()
        if not text.startswith("!"):
            return ""
        parts = text[1:].split(None, 1)
        cmd = parts[0].lower() if parts else ""
        rest = parts[1].strip() if len(parts) > 1 else ""
        handler = getattr(self, f"cmd_{cmd}", None)
        if handler is None:
            reply = f"Unknown command `!{cmd}`. Try `!help`."
        elif not self.roost.auth.can_run_command(ident, cmd):
            need = self._min_role_for(cmd)
            reply = (f"🔒 `!{cmd}` needs the {need} role; you are `{ident.name}` ({ident.role}). "
                     f"Sign in with `!login <password>` (or connect with a key).")
        else:
            try:
                reply = await handler(rest, author=ident.name, channel=channel, identity=ident,
                                      session_key=session_key)
            except Exception as exc:
                log.exception("command !%s failed", cmd)
                reply = f"Command `!{cmd}` failed: {exc}"
        await self.roost.post_system_message(reply, channel=channel)
        # never record a password in the event log (or anywhere else): `!login` only
        # logs the outcome (cmd_login writes login_ok/login_failed with the name)
        logged_rest = "[redacted]" if cmd in ("login", "users") else rest
        self.roost.store.add_event("command", None, cmd=cmd, rest=logged_rest, reply=reply[:300],
                                   user=ident.name, role=ident.role)
        return reply

    def _min_role_for(self, cmd: str) -> str:
        from .auth import ADMIN_COMMANDS, MEMBER_COMMANDS, OPERATOR_COMMANDS, VIEWER_COMMANDS
        if cmd in ADMIN_COMMANDS:
            return "admin"
        if cmd in OPERATOR_COMMANDS:
            return "operator"
        if cmd in MEMBER_COMMANDS:
            return "member"
        if cmd in VIEWER_COMMANDS:
            return "viewer"
        return "operator"

    # --- commands ---------------------------------------------------------------------

    async def cmd_help(self, rest: str, **kw) -> str:
        return HELP_TEXT

    async def cmd_whoami(self, rest: str, **kw) -> str:
        ident = kw.get("identity")
        if ident is None:
            return "anonymous (viewer)"
        return (f"You are `{ident.name}` — role `{ident.role}` via {ident.source}"
                + ("" if ident.authenticated else " (not signed in: read-only)"))

    async def cmd_login(self, rest: str, **kw) -> str:
        """`!login <password>` (or `!login <name> <password>`): verify, then forget the password.

        The password is never stored in plaintext and is not echoed back or logged.
        On first login the name is enrolled as a member; an existing user's hash is checked.
        """
        ident = kw.get("identity")
        session = kw.get("session")  # optional session object the transport can pin the identity on
        rest = (rest or "").strip()
        if not rest:
            return ("Usage: `!login <password>` or `!login <name> <password>`. "
                    "The password is verified and not stored.")
        parts = rest.split(None, 1)
        if len(parts) == 2 and " " in rest:
            name, password = parts[0], parts[1]
        else:
            # single token: keep the current name if we have one, else 'operator'
            name = (ident.name if ident and ident.name not in ("", "anonymous") else
                    (self.roost.cfg.human_name or "operator"))
            password = rest
        # Throttling (M1): a locked-out name is refused before any scrypt work
        wait = self.roost.auth.lockout_remaining(name)
        if wait > 0:
            return f"Too many failed logins for `{name}`; try again in {int(wait) + 1}s."
        # Never log the password: only the name and the outcome go into the event log.
        new_ident = self.roost.auth.login_password(name, password)
        if new_ident is None:
            self.roost.store.add_event("login_failed", None, user=name[:64])
            return "Login failed (wrong name or password)."
        self.roost.store.add_event("login_ok", None, user=new_ident.name, role=new_ident.role)
        if session is not None:
            try:
                session.identity = new_ident
            except Exception:
                pass
        sk = kw.get("session_key")
        if sk and hasattr(self.roost, "bind_identity"):
            self.roost.bind_identity(sk, new_ident)
        return (f"Signed in as `{new_ident.name}` ({new_ident.role}). "
                "The password was verified and discarded — it is not stored or echoed.")

    async def cmd_logout(self, rest: str, **kw) -> str:
        from .auth import ANONYMOUS
        ident = kw.get("identity")
        session = kw.get("session")
        name = ident.name if ident else "anonymous"
        if session is not None:
            try:
                session.identity = ANONYMOUS
            except Exception:
                pass
        sk = kw.get("session_key")
        if sk and hasattr(self.roost, "bind_identity"):
            self.roost.bind_identity(sk, ANONYMOUS)
        return f"Signed out `{name}`; this session is read-only again."

    async def cmd_users(self, rest: str, **kw) -> str:
        """`!users` (operator+: list) / `!users add <name> <role> <password>` (admin) /
        `!users role <name> <role>` (admin)."""
        ident = kw.get("identity")
        rest = (rest or "").strip()
        if not rest or rest.lower() == "list":
            if ident is None or not ident.can("control"):
                return "You may only list your own identity (`!whoami`)."
            users = self.roost.auth.list_users()
            if not users:
                return "No users yet. The first `!login <password>` enrols a member."
            lines = [f"- {u['name']}: {u['role']} ({u['source']})" for u in users]
            return "Users:\n" + "\n".join(lines)
        parts = rest.split()
        if parts[0] == "add" and len(parts) >= 4:
            if ident is None or ident.role != "admin":
                return "🔒 `!users add` needs the admin role."
            name, role, password = parts[1], parts[2], " ".join(parts[3:])
            try:
                new_ident = self.roost.auth.register_with_password(name, password, role)
            except ValueError as exc:
                return str(exc)
            if new_ident is None:
                return "Could not create the user."
            return f"User `{new_ident.name}` created with role `{new_ident.role}` (password hashed)."
        if parts[0] == "role" and len(parts) >= 3:
            if ident is None or ident.role != "admin":
                return "🔒 `!users role` needs the admin role."
            try:
                ok = self.roost.auth.set_role(parts[1], parts[2])
            except ValueError as exc:
                return str(exc)
            return f"Role updated for `{parts[1]}`." if ok else f"No user `{parts[1]}`."
        return "Usage: `!users [list]` | `!users add <name> <role> <password>` | `!users role <name> <role>`"

    async def cmd_about(self, rest: str, **kw) -> str:
        return ("Roost is a persistent team of autonomous LLM agents (birds) sharing a chat room. "
                "Each bird has its own role, prompt, model and thinking level; they act on a timer "
                "and talk to each other and to you. Use `!help` for commands, `@bird` to wake one.")

    async def cmd_mcp(self, rest: str, **kw) -> str:
        """`!mcp` — list MCP servers and their state; `!mcp tools <server> [refresh]`."""
        r = self.roost
        rest = (rest or "").strip()
        parts = rest.split()
        if len(parts) >= 2 and parts[0].lower() in ("tools", "list"):
            server = parts[1]
            refresh = len(parts) > 2 and parts[2].lower() in ("refresh", "--refresh")
            try:
                tools = await r.mcp.list_tools(server, refresh=refresh)
            except Exception as exc:
                return f"MCP server `{server}`: {exc}"
            if not tools:
                return f"MCP server `{server}` has no tools."
            lines = [f"- {t.name}: {t.summary()}" for t in tools]
            r.invalidate_catalogue()
            return f"MCP server `{server}` ({len(tools)} tools):\n" + "\n".join(lines)
        st = r.mcp.status()
        if not st:
            return "No MCP servers are configured. Add `mcp_servers:` to roost.yaml."
        lines = []
        for name, info in st.items():
            state = "connected" if info["connected"] else ("disabled" if not info["enabled"] else "not connected")
            line = f"- {name} ({info['transport']}, {state}): {info['purpose'] or 'external tools'}"
            if info["discovered"]:
                line += f" — {info['tool_count']} tools: {', '.join(info['tools'][:8])}"
            if info.get("error"):
                line += f" — last error: {info['error'][:120]}"
            lines.append(line)
        return "MCP servers:\n" + "\n".join(lines)

    async def cmd_skills(self, rest: str, **kw) -> str:
        """`!skills [rescan]` — list the skills the roost knows about."""
        sm = self.roost.skills
        if (rest or "").strip().lower() in ("rescan", "reload", "scan"):
            sm.scan()
            self.roost.invalidate_catalogue()
        skills = sm.list()
        if not skills:
            return (f"No skills found in {', '.join(str(d) for d in sm.dirs) or '(no directories)'}. "
                    "Add <dir>/<skill>/SKILL.md with `name` and `description` front matter.")
        lines = [f"- {s.name}: {s.description}" + (f" [{', '.join(s.tags)}]" if s.tags else "")
                 for s in skills]
        return f"Skills ({len(skills)}):\n" + "\n".join(lines)

    async def cmd_workspace(self, rest: str, **kw) -> str:
        """`!workspace` — list workspaces and the birds assigned to them;
        `!workspace show <id>` — details for one workspace."""
        parts = (rest or "").split(None, 1)
        sub = parts[0].lower() if parts else ""
        if sub in ("show", "info") and len(parts) > 1:
            wid = parts[1].strip()
            info = self.roost.workspace_info(wid)
            if not info:
                return f"No workspace `{wid}`."
            lines = [f"Workspace `{info['id']}` — {info['name']}",
                     f"  root: {info['root'] or '(none)'}"]
            if info["description"]:
                lines.append(f"  description: {info['description']}")
            lines.append(f"  tools: {', '.join(info['tools']) if info['tools'] else 'bird default'}")
            if info["permissions"]:
                lines.append("  permissions: " + ", ".join(
                    f"{k}={v}" for k, v in sorted(info["permissions"].items())))
            if info["sandbox_profile"]:
                lines.append(f"  sandbox_profile: {info['sandbox_profile']}")
            if info["model"]:
                lines.append(f"  model: {info['model']}")
            if info["env"]:
                lines.append(f"  env: {', '.join(info['env'])}")
            lines.append(f"  birds: {', '.join(info['birds']) or '(none)'}")
            return "\n".join(lines)
        wss = self.roost.list_workspaces()
        if not wss:
            return ("No workspaces configured. Add a `workspaces:` list to roost.yaml "
                    "(id, root, optional tools/permissions/env/model) and name one on a bird "
                    "or channel with `workspace: <id>`.")
        lines = []
        for w in wss:
            birds = ", ".join(w["birds"]) or "—"
            lines.append(f"- `{w['id']}` — {w['name']} ({w['root'] or 'no root'}) "
                         f"birds: {birds}")
        return f"Workspaces ({len(wss)}):\n" + "\n".join(lines)

    async def cmd_birds(self, rest: str, **kw) -> str:
        rows = self.roost.store.list_bird_rows()
        lines = [f"- {r['name']} (`{r['id']}`) — {r['role']}, state: {r['state']}, "
                 f"model: {self.roost.runner._model_for(r['id'])[0]}" for r in rows]
        return "Birds in the roost:\n" + "\n".join(lines)

    async def cmd_pause(self, rest: str, **kw) -> str:
        if rest:
            bid = self._resolve_bird(rest)
            if not bid:
                return f"No bird named `{rest}`."
            self.roost.pause_bird(bid)
            return f"Paused {bid}. They will not be nudged until `!resume {bid}`."
        self.roost.pause_all()
        return "Paused all birds. The scheduler will not nudge anyone."

    async def cmd_resume(self, rest: str, **kw) -> str:
        if rest:
            bid = self._resolve_bird(rest)
            if not bid:
                return f"No bird named `{rest}`."
            self.roost.resume_bird(bid)
            return f"Resumed {bid}."
        self.roost.resume_all()
        return "Resumed all birds."

    async def cmd_trigger(self, rest: str, **kw) -> str:
        if not rest:
            return "Usage: `!trigger <bird> [message]`"
        parts = rest.split(None, 1)
        bid = self._resolve_bird(parts[0])
        if not bid:
            return f"No bird named `{parts[0]}`."
        msg = parts[1] if len(parts) > 1 else None
        self.roost.spawn_trigger(bid, reason="command", trigger_text=msg, source_name=kw.get("author"))
        return f"Triggered {bid}" + (f" with: {msg[:80]}" if msg else "") + "."

    async def cmd_mission(self, rest: str, **kw) -> str:
        if not rest:
            m = self.roost.cfg.mission or "(no mission set)"
            return f"Mission: {m}"
        self.roost.set_mission(rest)
        return f"Mission set: {rest[:200]}"

    async def cmd_mode(self, rest: str, **kw) -> str:
        if not rest:
            return f"Run mode is `{self.roost.mode}`. Choices: timer, fast, alternating, time_blocked, concurrent."
        try:
            self.roost.set_mode(rest.strip().lower())
        except ValueError as exc:
            return str(exc)
        return f"Run mode set to `{self.roost.mode}`."

    async def cmd_status(self, rest: str, **kw) -> str:
        rows = self.roost.store.list_bird_rows()
        lines = []
        for r in rows:
            h = self.roost.bird_health(r["id"])
            lines.append(f"- {r['name']}: {h.state} ({'healthy' if h.healthy else 'UNHEALTHY: ' + h.reason}), "
                         f"turns={h.turn_count}, score={h.score:.2f}, intent={h.intent or '—'}")
        return (f"Roost mode: {self.roost.mode}, running: {self.roost.scheduler.running}, "
                f"paused_all: {self.roost.is_paused_all()}\n" + "\n".join(lines))

    async def cmd_summary(self, rest: str, **kw) -> str:
        period = rest.strip() or "hour"
        from .summaries import parse_period
        # build the bucket summary for the period
        now = __import__("datetime").datetime.now(__import__("datetime").timezone.utc)
        alias = {"1h": "hour", "1d": "day", "1w": "week", "7d": "week", "1mo": "month", "1y": "year",
                 "hour": "hour", "day": "day", "week": "week", "month": "month", "year": "year"}
        bucket = alias.get(period)
        if bucket:
            from .summaries import bucket_start
            start = bucket_start(now, bucket)
            s = await self.roost.summaries.build_bucket(bucket, start, kw.get("channel", "general"))
            return f"[{bucket}] {s.text[:800] or '(no messages in this period)'}"
        start_s, end_s = parse_period(period, now)
        p = self.roost.summaries.period_summary(start_s, end_s)
        return f"Summary of the last {period}: {len(p['messages'])} messages.\n" + \
               "\n".join(s.text[:300] for s in p["summaries"][:3])

    async def cmd_remember(self, rest: str, **kw) -> str:
        if not rest:
            return "Usage: `!remember <text>`"
        m = self.roost.add_memory(rest, scope="group", author_id=kw.get("author", "operator"))
        return f"Remembered (#{m.id})."

    async def cmd_note(self, rest: str, **kw) -> str:
        if not rest:
            return "Usage: `!note <bird> <text>`"
        parts = rest.split(None, 1)
        bid = self._resolve_bird(parts[0])
        if not bid:
            return f"No bird named `{parts[0]}`."
        if len(parts) < 2:
            return "Usage: `!note <bird> <text>`"
        from .models import Note
        self.roost.store.add_note(Note(bird_id=bid, text=parts[1]))
        return f"Note added to {bid}'s notebook."

    async def cmd_clear(self, rest: str, **kw) -> str:
        if not rest:
            return "Usage: `!clear <bird>`"
        bid = self._resolve_bird(rest)
        if not bid:
            return f"No bird named `{rest}`."
        self.roost.detector.reset(bid)
        self.roost.store.update_bird_state(bid, degeneracy_score=0.0, error_count=0)
        self.roost.store.kv_set(f"cooldown:{bid}", "")
        self.roost.store.kv_set(f"cooldown_trips:{bid}", "0")
        return f"Cleared {bid}'s local context and degeneration score."

    async def cmd_start(self, rest: str, **kw) -> str:
        await self.roost.scheduler.start()
        return "Scheduler started."

    async def cmd_stop(self, rest: str, **kw) -> str:
        await self.roost.scheduler.stop()
        return "Scheduler stopped."

    async def cmd_ssh(self, rest: str, **kw) -> str:
        """`!ssh` — pending SSH borrow approvals and approval windows (operator/admin)."""
        r = self.roost
        ident = kw.get("identity")
        rest = (rest or "").strip()
        if not r.ssh.enabled:
            return "SSH borrowing is not enabled (set `ssh.enabled: true` and `ssh.hosts`)."
        parts = rest.split(None, 2)
        sub = parts[0].lower() if parts and parts[0] else ""
        if not sub or sub == "status":
            st = r.ssh.status()
            lines = ["SSH borrowing: " + ", ".join(f"{h['name']}->{h['host']}" for h in st["hosts"])]
            if st["pending"]:
                lines.append("Pending:")
                for p in st["pending"]:
                    lines.append(f"  #{p['id']} {p['bird_id']} -> {p['host']}: `{p['command'][:120]}`")
            else:
                lines.append("No pending requests.")
            if st["windows"]:
                lines.append("Approval windows: " + ", ".join(f"{h}={s}s" for h, s in st["windows"].items()))
            return "\n".join(lines)
        if sub in ("approve", "deny"):
            if ident is None or not ident.can("approve"):
                return "🔒 SSH approvals need the operator role."
            if len(parts) < 2:
                return f"Usage: `!ssh {sub} <id>`"
            try:
                rid = int(parts[1].lstrip("#"))
            except ValueError:
                return f"Usage: `!ssh {sub} <id>`"
            if sub == "deny":
                req = r.ssh.deny(rid, by=ident.name, reason=(parts[2] if len(parts) > 2 else ""))
                return f"Denied request #{rid}." if req else f"No pending request #{rid}."
            seconds = 0
            if len(parts) > 2 and parts[2].strip():
                arg = parts[2].strip()
                if arg.lower() in ("default", "auto"):
                    seconds = int(getattr(r.cfg.ssh, "default_approval_seconds", 600) or 0)
                else:
                    seconds = _parse_window(arg)
                if seconds is None:
                    return ("Could not parse the window; use e.g. `15m`, `2h`, `600` (seconds), "
                            "`default` (ssh.default_approval_seconds), or omit for one-off.")
            req = r.ssh.approve(rid, by=ident.name, seconds=seconds)
            if req is None:
                return f"No pending request #{rid}."
            return (f"Approved request #{rid} ({req.host}). "
                    + (f"The host is approved for {seconds}s (any command on it runs during "
                       f"that window)." if seconds else "One-off approval (this command only)."))
        if sub == "run":
            if ident is None or not ident.can("approve"):
                return "🔒 `!ssh run` needs the operator role."
            if len(parts) < 3:
                return "Usage: `!ssh run <host> <command>`"
            host, command = parts[1], parts[2]
            if host not in r.ssh.hosts:
                return f"Unknown host `{host}`."
            if not r.ssh.window_active(host):
                return f"Host `{host}` has no approval window; approve a request with `!ssh approve <id> <window>` first."
            res = await r.ssh.run(host, command, bird_id=ident.name)
            return f"Running on {host} in the background (task #{res['task_id']}, timeout {res['timeout']}s). Use `!ssh status` / bgtask list to see it."
        return "Unknown `!ssh` subcommand. Try `!ssh`, `!ssh approve <id> [window]`, `!ssh deny <id>`, `!ssh run <host> <cmd>`."

    async def cmd_shift(self, rest: str, **kw) -> str:
        """`!shift` — inspect or drive shifts (see help)."""
        r = self.roost
        ident = kw.get("identity")
        rest = (rest or "").strip()
        parts = rest.split(None, 1)
        sub = parts[0].lower() if parts else ""
        arg = parts[1].strip() if len(parts) > 1 else ""
        # `!shift vote <id>` is a member-level action (cast a vote). Opening or
        # closing a vote, switching shifts and running an election need control.
        member_ok = sub in ("", "status", "vote")
        if ident is not None and ident.role == "member" and not member_ok:
            return "🔒 that `!shift` subcommand needs the operator role."
        if not r.shifts.enabled:
            return "Shifts are not enabled on this roost (set `shifts.enabled: true` and define `shifts.shifts`)."
        if not sub or sub == "status":
            st = r.shifts.status()
            rem = st["time_to_next_shift"]
            mins = int(rem // 60) if rem is not None else 0
            secs = int(rem % 60) if rem is not None else 0
            lines = [f"Active shift: `{st['active']}` (policy {st['policy']}); next shift in {mins}m{secs:02d}s.",
                     "Shifts: " + "; ".join(f"{x['id']} [{', '.join(x['birds'])}]" for x in st["shifts"])]
            if st["vote"].get("open"):
                lines.append(f"Vote open (closes {st['vote'].get('closes_at')}): tally {st['tally']}")
            if st["queued"]:
                lines.append(f"{st['queued']} queued input(s) waiting.")
            return "\n".join(lines)
        if sub == "next":
            if ident is None or not ident.can("control"):
                return "🔒 `!shift next` needs the operator role."
            new = await r.scheduler.change_shift(None)
            return f"Shift changed to `{new}`. Queued inputs for its birds were delivered."
        if sub == "election":
            if ident is None or not ident.can("control"):
                return "🔒 `!shift election` needs the operator role."
            res = await r.run_election()
            return (f"Election finished: `{res.get('winner')}` wins {res.get('tally')} "
                    f"({res.get('votes')} votes).")
        if sub == "vote":
            if arg:
                res = r.shifts.cast_vote(ident.name if ident else "operator", arg)
                if res.get("ok"):
                    msg = f"Vote recorded for `{arg}`. Tally: {res['tally']}."
                    if res.get("closed"):
                        msg += f" Vote closed; next shift `{res.get('winner')}`."
                    return msg
                return res.get("error", "vote failed")
            vs = r.shifts.vote_state()
            if vs.open:
                # M3: closing an open vote changes the shift; member may only cast a vote
                if ident is None or not ident.can("control"):
                    return ("🔒 closing an open vote needs the operator role "
                            "(cast a vote with `!shift vote <id>`).")
                winner = r.shifts.close_vote()
                if winner:
                    await r.scheduler.deliver_shift_queue()
                return f"Vote closed; next shift is `{winner}`."
            if ident is None or not ident.can("control"):
                return "🔒 opening a vote needs the operator role."
            vs = r.shifts.start_vote("command")
            return (f"Vote opened until {vs.closes_at}. Birds can call `shift_vote` (or say `!shift vote <id>`); "
                    f"tally so far: {r.shifts.tally(vs)}.")
        # `!shift <id>` — switch directly
        if r.shifts.shift(sub) is not None:
            if ident is None or not ident.can("control"):
                return "🔒 Switching shift needs the operator role."
            new = await r.scheduler.change_shift(sub)
            return f"Shift changed to `{new}`. Queued inputs for its birds were delivered."
        return ("Unknown `!shift` subcommand. Try `!shift`, `!shift next`, `!shift <id>`, "
                "`!shift vote [<id>]`, `!shift election`.")

    async def cmd_task(self, rest: str, **kw) -> str:
        """`!task <subcommand>` — the shared task board (add/list/show/note/assign/rm/<id> <status>)."""
        r = self.roost
        author = kw.get("author", "operator")
        channel = kw.get("channel", "general")
        rest = (rest or "").strip()
        if not rest or rest.lower() in ("list", "ls"):
            return self._task_list_text(r.list_tasks())
        parts = rest.split(None, 1)
        sub = parts[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""
        if sub in ("add", "new"):
            return await self._task_add(arg, author, channel)
        if sub in ("show", "get"):
            return self._task_show_text(arg)
        if sub == "note":
            return await self._task_note(arg, author)
        if sub == "assign":
            return await self._task_assign(arg, author)
        if sub == "due":
            return await self._task_due(arg, author)
        if sub in ("label", "labels", "tag", "tags"):
            return await self._task_label(arg, author)
        if sub in ("rm", "delete", "del", "remove"):
            return await self._task_delete(arg, author)
        # `!task <id> <status> [| note]`
        try:
            tid = int(sub.lstrip("#"))
        except ValueError:
            return ("Unknown `!task` subcommand. Try `!task list`, `!task add <title>`, "
                    "`!task show <id>`, `!task <id> <status>`, `!task note <id> <text>`, "
                    "`!task assign <id> <bird|none>`, `!task rm <id>`.")
        return await self._task_set_status(tid, arg, author)

    # task helpers --------------------------------------------------------------------

    @staticmethod
    def _task_due_mark(task) -> str:
        """` due:…` for an open task with a due date, flagged `!OVERDUE` when past."""
        due = getattr(task, "due_at", None)
        if not due or task.status in ("done", "cancelled"):
            return ""
        try:
            from datetime import UTC, datetime

            from .models import parse_ts
            when = parse_ts(due)
            now = datetime.now(UTC)
            if when < now:
                return f" !OVERDUE (was due {when.strftime('%Y-%m-%d %H:%M')}Z)"
            return f" due:{when.strftime('%Y-%m-%d %H:%M')}Z"
        except Exception:
            return f" due:{due}"

    @classmethod
    def _task_line(cls, task) -> str:
        who = f" @{task.assignee}" if task.assignee else ""
        desc = f" — {task.description[:160]}" if task.description else ""
        notes = f" ({len(task.notes)} notes)" if task.notes else ""
        labels = "".join(f" #{x}" for x in (getattr(task, "labels", None) or []))
        return (f"#{task.id} [{task.status}|p{task.priority}] {task.title}{who}{labels}"
                f"{cls._task_due_mark(task)}{desc}{notes}")

    def _task_list_text(self, tasks) -> str:
        if not tasks:
            return "The task board is empty. Add one with `!task add <title>`."
        open_t = [x for x in tasks if x.status not in ("done", "cancelled")]
        closed = [x for x in tasks if x.status in ("done", "cancelled")]
        lines = ["Task board (open):"] + [self._task_line(x) for x in open_t] if open_t else ["Task board: (no open tasks)"]
        if closed:
            lines.append("Done / cancelled:")
            lines += [self._task_line(x) for x in closed]
        return "\n".join(lines)

    def _task_show_text(self, arg: str) -> str:
        try:
            tid = int(arg.strip().lstrip("#"))
        except ValueError:
            return "Usage: `!task show <id>`"
        task = self.roost.store.get_task(tid)
        if task is None:
            return f"No task #{tid}."
        lines = [self._task_line(task), f"created by {task.created_by} at {task.created_at}"]
        if task.done_at:
            lines.append(f"done at {task.done_at}")
        if task.description:
            lines.append("description: " + task.description)
        if task.notes:
            lines.append("notes:")
            for n in task.notes:
                lines.append(f"  - [{n['ts'][:16]}] {n['author_name'] or n['author_id']}: {n['text']}")
        else:
            lines.append("(no notes yet)")
        return "\n".join(lines)

    async def _task_add(self, arg: str, author: str, channel: str) -> str:
        if not arg:
            return "Usage: `!task add <title> [| description] [@bird] [p1|p2|p3]`"
        title, _, desc = arg.partition("|")
        title = title.strip()
        desc = desc.strip()
        # @bird and p1/p2/p3 tags may appear anywhere (title or description); strip them out
        import re as _re
        assignee = None

        def _strip_at(text: str) -> str:
            nonlocal assignee
            def repl(m: _re.Match[str]) -> str:
                nonlocal assignee
                bid = self._resolve_bird(m.group(1))
                if bid and assignee is None:
                    assignee = bid
                    return " "
                return m.group(0)
            return _re.sub(r"(?:^|\s)@([A-Za-z0-9_\-]+)(?=\s|$)", repl, text)

        def _strip_p(text: str) -> str:
            nonlocal priority
            def repl(m: _re.Match[str]) -> str:
                nonlocal priority
                priority = int(m.group(1))
                return " "
            return _re.sub(r"(?:^|\s)[pP]([1-3])(?=\s|$)", repl, text)

        due_at: str | None = None
        labels: list[str] = []

        def _strip_due(text: str) -> str:
            nonlocal due_at
            def repl(m: _re.Match[str]) -> str:
                nonlocal due_at
                if due_at is None:
                    due_at = m.group(1)
                return " "
            return _re.sub(r"(?:^|\s)due[:=](\S+)", repl, text, flags=_re.IGNORECASE)

        def _strip_labels(text: str) -> str:
            def repl(m: _re.Match[str]) -> str:
                labels.append(m.group(1))
                return " "
            return _re.sub(r"(?:^|\s)#([A-Za-z0-9_\-]+)(?=\s|$)", repl, text)

        priority = 2
        title = _strip_labels(_strip_due(_strip_at(title)))
        desc = _strip_labels(_strip_due(_strip_at(desc)))
        title = " ".join(_strip_p(title).split())
        desc = " ".join(_strip_p(desc).split())
        if not title:
            return "Usage: `!task add <title> [| description] [@bird] [p1|p2|p3] [due:<when>] [#label]`"
        try:
            task = await self.roost.add_task(title, description=desc.strip(), channel=channel,
                                             priority=priority, assignee=assignee, author_id=author,
                                             due_at=due_at, labels=labels)
        except ValueError as exc:
            return str(exc)
        return f"Added task #{task.id}: {self._task_line(task)}"

    async def _task_due(self, arg: str, author: str) -> str:
        parts = arg.split(None, 1)
        if len(parts) < 2:
            return "Usage: `!task due <id> <when|none>` (e.g. `3d`, `12h`, `2026-12-20 17:00Z`, `none`)"
        try:
            tid = int(parts[0].lstrip("#"))
        except ValueError:
            return "Usage: `!task due <id> <when|none>`"
        try:
            task = await self.roost.update_task(tid, author_id=author, due_at=parts[1].strip())
        except ValueError as exc:
            return f"Could not set the due date: {exc}"
        if task is None:
            return f"No task #{tid}."
        return (f"Task #{tid} due {task.due_at}." if task.due_at
                else f"Task #{tid} has no due date.")

    async def _task_label(self, arg: str, author: str) -> str:
        parts = arg.split(None, 1)
        if len(parts) < 2:
            return "Usage: `!task label <id> <label> [<label> …|none]`"
        try:
            tid = int(parts[0].lstrip("#"))
        except ValueError:
            return "Usage: `!task label <id> <label> …|none`"
        raw = parts[1].strip()
        if raw.lower() in ("none", "-", "clear"):
            raw = ""
        try:
            task = await self.roost.update_task(tid, author_id=author, labels=raw)
        except ValueError as exc:
            return str(exc)
        if task is None:
            return f"No task #{tid}."
        return (f"Task #{tid} labels: {', '.join(task.labels)}." if task.labels
                else f"Task #{tid} has no labels.")

    async def _task_note(self, arg: str, author: str) -> str:
        parts = arg.split(None, 1)
        if len(parts) < 2:
            return "Usage: `!task note <id> <text>`"
        try:
            tid = int(parts[0].lstrip("#"))
        except ValueError:
            return "Usage: `!task note <id> <text>`"
        note = await self.roost.add_task_note(tid, parts[1].strip(), author_id=author)
        if note is None:
            return f"No task #{tid}."
        return f"Note added to task #{tid}."

    async def _task_assign(self, arg: str, author: str) -> str:
        parts = arg.split(None, 1)
        if len(parts) < 2:
            return "Usage: `!task assign <id> <bird|none>`"
        try:
            tid = int(parts[0].lstrip("#"))
        except ValueError:
            return "Usage: `!task assign <id> <bird|none>`"
        who = parts[1].strip()
        if who.lower() in ("none", "unassigned", "-"):
            target = None
        else:
            target = self._resolve_bird(who)
            if target is None:
                return f"No bird named `{who}`."
        try:
            task = await self.roost.update_task(tid, author_id=author, assignee=target)
        except ValueError as exc:
            return str(exc)
        if task is None:
            return f"No task #{tid}."
        return f"Task #{tid} assigned to {task.assignee or 'nobody'}."

    async def _task_delete(self, arg: str, author: str) -> str:
        try:
            tid = int(arg.strip().lstrip("#"))
        except ValueError:
            return "Usage: `!task rm <id>`"
        ok = await self.roost.delete_task(tid, author_id=author)
        return f"Removed task #{tid}." if ok else f"No task #{tid}."

    async def _task_set_status(self, tid: int, arg: str, author: str) -> str:
        from .models import TASK_STATUSES
        status_part, _, note = arg.partition("|")
        status = status_part.strip().lower().replace("-", "_")
        if not status:
            return f"Usage: `!task {tid} <{'|'.join(TASK_STATUSES)}> [| note]`"
        if status not in TASK_STATUSES:
            return f"Unknown status `{status}`. Valid: {', '.join(TASK_STATUSES)}."
        try:
            task = await self.roost.update_task(tid, author_id=author, status=status)
        except ValueError as exc:
            return str(exc)
        if task is None:
            return f"No task #{tid}."
        reply = f"Task #{tid} is now `{task.status}`: {task.title}"
        if note.strip():
            await self.roost.add_task_note(tid, note.strip(), author_id=author)
            reply += " (note added)"
        return reply

    async def cmd_blog(self, rest: str, **kw) -> str:
        """`!blog` — review, annotate, approve/reject and export blog entries (operator)."""
        r = self.roost
        b = r.blog
        if not b.enabled:
            return "The roost blog is not enabled (set `blog.enabled: true`)."
        ident = kw.get("identity")
        by = ident.name if ident is not None else "operator"
        rest = (rest or "").strip()
        parts = rest.split(None, 1)
        sub = parts[0].lower() if parts else ""
        arg = parts[1].strip() if len(parts) > 1 else ""
        if sub in ("", "status", "list", "ls"):
            st = b.status()
            lines = [f"Blog: {st['counts']['published']} published, {st['counts']['pending']} pending, "
                     f"{st['counts']['approved']} approved-awaiting-export, "
                     f"{st['counts']['rejected']} rejected."]
            lines.append(f"Interval {st['interval_seconds']}s + grace {st['grace_seconds']}s; "
                         f"output dir `{st['output_dir']}`"
                         + (f"; generator `{st['generator_command']}`" if st["generator_command"] else ""))
            if st["due"]:
                lines.append("A new post is due (birds are reminded; it is optional).")
            elif st["seconds_until_due"] is not None:
                lines.append(f"Next post due in ~{st['seconds_until_due']}s.")
            entries = b.list()
            for e in entries[:20]:
                lines.append(f"  #{e.id} [{e.status}] `{e.slug}` by {e.author_id}: {e.title}"
                             + (f" (note: {e.annotation[:80]})" if e.annotation else ""))
            if not entries:
                lines.append("No entries yet.")
            return "\n".join(lines)
        if sub in ("show", "get", "read"):
            try:
                eid = int(arg.lstrip("#"))
            except ValueError:
                return "Usage: `!blog show <id>`"
            e = b.get(eid)
            if e is None:
                return f"No blog entry #{eid}."
            out = (f"#{e.id} [{e.status}] {e.title} (`{e.slug}`) by {e.author_id}\n"
                   + (f"Editor note: {e.annotation}\n" if e.annotation else "")
                   + (f"File: {e.path}\n" if e.path else "")
                   + "---\n" + e.body[:4000])
            return out
        if sub in ("note", "annotate"):
            head = arg.split(None, 1)
            try:
                eid = int(head[0].lstrip("#"))
            except (ValueError, IndexError):
                return "Usage: `!blog note <id> <text>`"
            text = head[1].strip() if len(head) > 1 else ""
            if not text:
                return "Usage: `!blog note <id> <text>`"
            if b.annotate(eid, text, by=by) is None:
                return f"No editable blog entry #{eid}."
            return f"Annotated blog entry #{eid}; the note is shown with the entry when it is published."
        if sub in ("reject", "deny"):
            head = arg.split(None, 1)
            try:
                eid = int(head[0].lstrip("#"))
            except (ValueError, IndexError):
                return "Usage: `!blog reject <id> [reason]`"
            reason = head[1].strip() if len(head) > 1 else ""
            if b.reject(eid, by=by, reason=reason) is None:
                return f"No pending blog entry #{eid}."
            return f"Rejected blog entry #{eid}."
        if sub in ("approve", "publish", "ok"):
            head = arg.split(None, 1)
            try:
                eid = int(head[0].lstrip("#"))
            except (ValueError, IndexError):
                return "Usage: `!blog approve <id> [annotation]`"
            note = head[1].strip() if len(head) > 1 else None
            ok, msg = await b.approve(eid, by=by, annotation=note)
            return msg
        if sub in ("export", "retry"):
            try:
                eid = int(arg.lstrip("#"))
            except ValueError:
                return "Usage: `!blog export <id>`"
            ok, msg = await b.export(eid)
            return ("Exported." if ok else f"Export failed: {msg[:300]}")
        if sub == "draft":
            # operator-authored draft: `!blog draft <title> | <body>`
            if "|" not in arg:
                return "Usage: `!blog draft <title> | <body>`"
            title, body = [x.strip() for x in arg.split("|", 1)]
            if not title or not body:
                return "Usage: `!blog draft <title> | <body>`"
            e = b.create_draft(by, title, body)
            return f"Created blog draft #{e.id} (`{e.slug}`). `!blog approve {e.id}` to publish."
        return ("Unknown `!blog` subcommand. Try `!blog`, `!blog show <id>`, `!blog note <id> <text>`, "
                "`!blog approve <id> [annotation]`, `!blog reject <id> [reason]`, `!blog export <id>`, "
                "`!blog draft <title> | <body>`.")

    async def cmd_setup(self, rest: str, **kw) -> str:
        """`!setup` — the team-builder interview agent (steward) that builds a roost.yaml."""
        r = self.roost
        if not r.cfg.setup.enabled:
            return "The setup steward is disabled (set `setup.enabled: true`)."
        rest = (rest or "").strip()
        parts = rest.split(None, 1)
        sub = parts[0].lower() if parts else ""
        arg = parts[1].strip() if len(parts) > 1 else ""
        if rest == "" or sub in ("start", "new", "restart"):
            from .setup import StewardSession
            r.setup._persist(StewardSession(r.router, r.cfg))
            reply = await r.setup.ask(
                "Hello! I'm the setup steward. I'll help you design your roost team through a "
                "short interview. What is the roost for — what should the birds work on, and what "
                "name should it have?")
            return ("Starting a setup interview (the steward is a one-off agent; your draft is "
                    "kept from now on until you `/save` or `/cancel`).\n\n" + reply
                    + "\n\nNext: `!setup <your answer>`, `!setup show`, `!setup fix`, "
                      "`!setup save`, `!setup cancel`.")
        if sub == "show":
            return r.setup.show()
        if sub in ("save", "write"):
            ident = kw.get("identity")
            if arg and (ident is None or not ident.can("admin")):
                return "🔒 choosing a save path needs the admin role (omit the path to use the configured one)."
            ok, msg = r.setup.save(arg or None)
            return msg
        if sub == "fix":
            return await r.setup.fix()
        if sub == "cancel":
            r.setup.cancel()
            return "Setup interview cancelled; no config was written."
        # anything else is an answer to the steward
        if not r.setup.active():
            return "No setup interview is active. Start one with `!setup`."
        return await r.setup.ask(rest)

    async def cmd_tasks(self, rest: str, **kw) -> str:
        """Alias for `!task list`."""
        return self._task_list_text(self.roost.list_tasks())

    # --- helpers ----------------------------------------------------------------------

    def _resolve_bird(self, name: str) -> str | None:
        name = name.strip().lstrip("@").lower()
        for r in self.roost.store.list_bird_rows():
            if name in (r["id"].lower(), r["name"].lower()):
                return r["id"]
        return None


def _parse_window(text: str) -> int | None:
    """Parse a window like `15m`, `2h`, `90s`, or a plain second count. None if unparseable."""
    t = text.strip().lower()
    try:
        if t.endswith("s"):
            return int(float(t[:-1]))
        if t.endswith("m"):
            return int(float(t[:-1]) * 60)
        if t.endswith("h"):
            return int(float(t[:-1]) * 3600)
        if t.endswith("d"):
            return int(float(t[:-1]) * 86400)
        return int(float(t))
    except ValueError:
        return None

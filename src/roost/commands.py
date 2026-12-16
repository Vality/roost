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
- `!remember <text>` — add a shared long-term memory
- `!note <bird> <text>` — add a note to a bird's notebook
- `!clear <bird>` — reset a bird's local history and degeneration score
- `!birds` — list the birds and their roles
- `!about` — what the roost is
- `!start` / `!stop` — start / stop the scheduler loop
- `@bird <text>` — (no `!`) mention a bird to trigger it immediately"""


class CommandHandler:
    def __init__(self, roost: Any):
        self.roost = roost

    async def handle(self, text: str, author: str = "operator", channel: str = "general") -> str:
        text = (text or "").strip()
        if not text.startswith("!"):
            return ""
        parts = text[1:].split(None, 1)
        cmd = parts[0].lower() if parts else ""
        rest = parts[1].strip() if len(parts) > 1 else ""
        handler = getattr(self, f"cmd_{cmd}", None)
        if handler is None:
            reply = f"Unknown command `!{cmd}`. Try `!help`."
        else:
            try:
                reply = await handler(rest, author=author, channel=channel)
            except Exception as exc:
                log.exception("command !%s failed", cmd)
                reply = f"Command `!{cmd}` failed: {exc}"
        await self.roost.post_system_message(reply, channel=channel)
        self.roost.store.add_event("command", None, cmd=cmd, rest=rest, reply=reply[:300])
        return reply

    # --- commands ---------------------------------------------------------------------

    async def cmd_help(self, rest: str, **kw) -> str:
        return HELP_TEXT

    async def cmd_about(self, rest: str, **kw) -> str:
        return ("Roost is a persistent team of autonomous LLM agents (birds) sharing a chat room. "
                "Each bird has its own role, prompt, model and thinking level; they act on a timer "
                "and talk to each other and to you. Use `!help` for commands, `@bird` to wake one.")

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
        from .models import utcnow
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
        return f"Cleared {bid}'s local context and degeneration score."

    async def cmd_start(self, rest: str, **kw) -> str:
        await self.roost.scheduler.start()
        return "Scheduler started."

    async def cmd_stop(self, rest: str, **kw) -> str:
        await self.roost.scheduler.stop()
        return "Scheduler stopped."

    # --- helpers ----------------------------------------------------------------------

    def _resolve_bird(self, name: str) -> str | None:
        name = name.strip().lstrip("@").lower()
        for r in self.roost.store.list_bird_rows():
            if name in (r["id"].lower(), r["name"].lower()):
                return r["id"]
        return None

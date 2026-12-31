"""The Roost facade: owns the room state and wires store, provider, runner, tools, scheduler.

Transports (HTTP, ACP, CLI) call methods on this class only.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from .auth import Identity
from .classifier import Classification, Classifier
from .config import (
    RoostConfig,
    default_config,
)
from .context import ContextBuilder
from .health import DegeneracyDetector, HealthReport
from .mcp import McpManager
from .memory import MemoryManager, make_embedder
from .models import (
    PROJECT_STATUSES,
    TASK_STATUSES,
    ActivationResult,
    ContentBlock,
    Memory,
    Message,
    Project,
    Summary,
    Task,
    parse_ts,
    utcnow,
)
from .providers import ProviderRouter
from .runner import ActivationHooks, ActivationInput, AgentRunner
from .sandbox import Sandbox
from .skills import SkillManager
from .store import Store
from .summaries import SummaryManager
from .tools import ToolRegistry, default_tools
from .web import WebClient

log = logging.getLogger("roost.core")

EventCallback = Callable[[dict[str, Any]], Awaitable[None] | None]


class Roost:
    """A running room. Construct with a config (or path); call `start()` to run the scheduler."""

    def __init__(self, cfg: RoostConfig | None = None, *, store: Store | None = None,
                 router: ProviderRouter | None = None, fake=None):
        self.cfg = cfg or default_config()
        self.store = store or Store(self.cfg.store_path)
        if router is not None:
            self.router = router
        else:
            self.router = ProviderRouter(self.cfg, fake=fake)
        self.summaries = SummaryManager(self.store, self.cfg.summaries)
        self.memory = MemoryManager(self.store, self.cfg.memory,
                                    make_embedder(self.cfg.memory, self.cfg))
        self.skills = SkillManager(self.cfg.skills_dirs)
        self.mcp = McpManager(self.cfg.mcp_servers)
        self.sandbox = Sandbox(self.cfg.sandbox)
        try:
            import pathlib as _pl
            _pl.Path(self.cfg.sandbox.workdir_root).mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        self.classifier = Classifier(self.cfg.classifier, self.cfg, self.router)
        from .auth import AuthManager
        self.auth = AuthManager(self.store, self.cfg)
        # session token -> (identity, created_monotonic); bounded + TTL (see bind_identity)
        self._identities: dict[str, tuple[Identity, float]] = {}
        self._identities_lock = asyncio.Lock()
        from .shifts import ShiftManager
        self.shifts = ShiftManager(self.store, self.cfg.shifts)
        from .ssh import SshManager
        self.ssh = SshManager(self.store, self.cfg.ssh)
        from .setup import SetupManager
        self.setup = SetupManager(self.store, self.cfg, self.router)
        from .blog import BlogManager
        self.blog = BlogManager(self.store, self.cfg.blog)
        self.web = WebClient(allow_private=bool(getattr(self.cfg, "web_allow_private", False)))
        from .bridge import RoostBridge
        self.bridge = RoostBridge(self, self.cfg.bridge)
        self.tools: ToolRegistry = default_tools()
        self.detector = DegeneracyDetector(window=self.cfg.run.degenerate_window,
                                           threshold=self.cfg.run.degenerate_threshold)
        self.events: list[EventCallback] = []
        self.mode = self.cfg.run.mode
        # a mode set at runtime with `!mode`/`POST /api/mode` survives a restart
        saved_mode = self.store.kv_get("mode")
        if saved_mode in ("timer", "fast", "alternating", "time_blocked", "concurrent"):
            self.mode = saved_mode
            self.cfg.run.mode = saved_mode
        self._state_lock = asyncio.Lock()
        self._bg_tasks: set[asyncio.Task] = set()
        self._sync_birds()
        self._catalogue_cache: str | None = None
        # anti-ping-pong guard for bird-to-bird mention cascades
        self._mention_chain: dict[str, int] = {}     # bird -> current chain depth
        self._mention_last: dict[str, float] = {}    # bird -> monotonic time of last mention trigger
        self.builder = self._make_builder()
        self.runner = self._make_runner()
        from .scheduler import Scheduler
        self.scheduler = Scheduler(self)
        from .commands import CommandHandler
        self.commands = CommandHandler(self)

    # --- construction helpers ---------------------------------------------------------

    def _sync_birds(self) -> None:
        for b in self.cfg.birds:
            self.store.upsert_bird(b.to_bird_config())

    def _make_builder(self) -> ContextBuilder:
        return ContextBuilder(self.store, self.cfg, summaries=self.summaries, memory=self.memory,
                              catalogue=self.catalogue_text(), blog=self.blog)

    def _make_runner(self) -> AgentRunner:
        hooks = ActivationHooks(post_message=self._post_from_hook,
                                post_system=self.post_system_message,
                                emit_event=self._emit_event,
                                update_state=self._update_state_hook,
                                tool_context_extra={"roost": self, "sandbox": self.sandbox,
                                                    "ssh": self.ssh,
                                                    "classifier": self.classifier, "web": self.web,
                                                    "skills": self.skills, "mcp": self.mcp,
                                                    "summaries": self.summaries,
                                                    "memory": self.memory})
        return AgentRunner(self.store, self.cfg, self.router, self.tools, self.builder,
                           self.detector, hooks)

    def catalogue_text(self) -> str:
        """The static skills + MCP catalogue placed in the prompt's cacheable prefix."""
        parts = []
        if self.cfg.birds:
            # union of skills across birds — the per-bird filtering happens in tools;
            # the catalogue lists every known skill (cheap) so it stays static.
            sk = self.skills.catalogue_text(["*"])
            if sk:
                parts.append(sk)
        mc = self.mcp.catalogue_text()
        if mc:
            parts.append(mc)
        if self.tools.names():
            parts.append("Your built-in tools are listed in the tool definitions for this call. "
                         "Core ones: say (post to the room), note, remember, recall, summary, "
                         "search_log, feed_read, web_search, web_fetch, shell, read_file, "
                         "write_file, edit_file, list_dir, skills_list, skill_load, mcp_list_tools, "
                         "mcp_describe_tool, mcp_call, bgtask_start, bgtask_list, yield, set_intent.")
        return "\n\n".join(parts)

    def invalidate_catalogue(self) -> None:
        """Refresh the prompt catalogue after MCP tool discovery or a skills rescan."""
        try:
            self._refresh_builder()
        except Exception:
            pass

    # --- events -----------------------------------------------------------------------

    def subscribe(self, cb: EventCallback) -> None:
        self.events.append(cb)

    def unsubscribe(self, cb: EventCallback) -> None:
        try:
            self.events.remove(cb)
        except ValueError:
            pass

    async def _emit_event(self, kind: str, bird_id: str | None = None, **data: Any) -> None:
        ev = {"kind": kind, "bird_id": bird_id, "ts": utcnow(), **data}
        for cb in list(self.events):
            try:
                r = cb(ev)
                if asyncio.iscoroutine(r):
                    await r
            except Exception:
                log.debug("event callback failed", exc_info=True)

    async def _update_state_hook(self, bird_id: str, **fields: Any) -> None:
        await self._emit_event("bird_state", bird_id, state=self.store.get_bird_state(bird_id).to_dict()
                               if hasattr(self.store.get_bird_state(bird_id), "to_dict")
                               else _state_dict(self.store.get_bird_state(bird_id)))

    async def emit(self, kind: str, **data: Any) -> None:
        """Public event emission (used by transports and commands)."""
        await self._emit_event(kind, data.pop("bird_id", None), **data)

    # --- feed ---------------------------------------------------------------------------

    def _session_ttl(self) -> float:
        auth_cfg = getattr(self.cfg, "auth", None)
        return float(getattr(auth_cfg, "session_ttl_seconds", 0) or 0)

    def _max_sessions(self) -> int:
        auth_cfg = getattr(self.cfg, "auth", None)
        return int(getattr(auth_cfg, "max_sessions", 500) or 500)

    def anonymous_identity(self) -> Identity:
        """The identity for a caller with no credential: `auth.default_role` (viewer).

        `viewer` is read-only; a misconfigured non-viewer default is clamped to the
        capabilities the role really has (it never authenticates as admin)."""
        from .auth import ANONYMOUS, ROLES, Identity
        role = getattr(getattr(self.cfg, "auth", None), "default_role", "viewer") or "viewer"
        if role not in ROLES or role == "viewer":
            return ANONYMOUS
        return Identity(user_id="anonymous", name="anonymous", role=role, source="anonymous",
                        authenticated=False)

    def identity_for(self, session_key: str) -> Identity:
        """The identity bound to a connection/session key (anonymous viewer if none).

        Sessions expire after `auth.session_ttl_seconds` (0 = never)."""
        anon = self.anonymous_identity()
        if not session_key:
            return anon
        rec = self._identities.get(session_key)
        if rec is None:
            return anon
        ident, created = rec
        ttl = self._session_ttl()
        if ttl > 0 and (__import__("time").monotonic() - created) > ttl:
            self._identities.pop(session_key, None)
            return anon
        return ident

    def bind_identity(self, session_key: str, identity: Identity) -> None:
        """Pin an identity to a connection/session key (in memory only).

        The map is bounded (`auth.max_sessions`, oldest entries evicted) and each
        entry carries a creation time for `auth.session_ttl_seconds`."""
        if not session_key:
            return
        self._identities[session_key] = (identity, __import__("time").monotonic())
        try:
            self._prune_sessions()
        except Exception:
            pass

    def unbind_identity(self, session_key: str) -> None:
        """Delete a session binding (logout / connection close)."""
        if session_key:
            self._identities.pop(session_key, None)

    def _prune_sessions(self) -> None:
        import time as _time
        ttl = self._session_ttl()
        now = _time.monotonic()
        if ttl > 0:
            for k, (_, created) in list(self._identities.items()):
                if now - created > ttl:
                    self._identities.pop(k, None)
        cap = self._max_sessions()
        if len(self._identities) > cap:
            oldest = sorted(self._identities.items(), key=lambda kv: kv[1][1])
            for k, _ in oldest[: len(self._identities) - cap]:
                self._identities.pop(k, None)

    def new_session_key(self) -> str:
        """A fresh, unguessable session key (used for WebSocket connections)."""
        import secrets as _secrets
        return _secrets.token_urlsafe(18)

    def identity_from_request(self, *, authorization: str | None = None,
                              x_roost_token: str | None = None,
                              token_q: str | None = None,
                              session_key: str | None = None) -> Identity:
        """Resolve the caller's Identity from headers and the bound session.

        Priority: operator key (header only) -> bound session identity -> anonymous
        viewer. Query-string tokens are ignored (they leak into access logs); OS
        identity is resolved only by the ACP transport from the kernel's peer uid.
        `token_q` is accepted for backwards-compatible call sites but never trusted.
        """
        _ = token_q  # deliberately unused: query-string keys are not accepted
        supplied = None
        if authorization and authorization.lower().startswith("bearer "):
            supplied = authorization.split(None, 1)[1]
        supplied = supplied or x_roost_token
        by_key = self.auth.check_key(supplied)
        if by_key is not None:
            return by_key
        if session_key:
            ident = self.identity_for(session_key)
            if ident.authenticated:
                return ident
        return self.anonymous_identity()

    # --- per-user settings (the web app's display prefs; kv-backed, no users-table change) --

    USER_SETTINGS_DEFAULTS: dict[str, Any] = {"display_name": "", "theme": "dark", "channel": "general"}
    USER_SETTINGS_THEMES = ("dark", "light", "amber")

    def _user_settings_key(self, identity: Identity | None) -> str:
        name = (identity.name if identity is not None else None) or "anonymous"
        return f"user_settings:{name}"

    def get_user_settings(self, identity: Identity | None) -> dict[str, Any]:
        prefs = dict(self.USER_SETTINGS_DEFAULTS)
        raw = self.store.kv_get(self._user_settings_key(identity))
        if raw:
            try:
                saved = __import__("json").loads(raw)
                if isinstance(saved, dict):
                    for k in prefs:
                        if k in saved and saved[k] is not None:
                            prefs[k] = saved[k]
            except Exception:
                log.debug("bad user settings json", exc_info=True)
        return prefs

    def set_user_settings(self, identity: Identity | None, patch: dict[str, Any]) -> dict[str, Any]:
        """Merge a patch into the caller's stored settings and return the full prefs."""
        prefs = self.get_user_settings(identity)
        if patch.get("display_name") is not None:
            prefs["display_name"] = str(patch["display_name"]).strip()[:60]
        if patch.get("theme") is not None:
            theme = str(patch["theme"]).strip().lower()
            if theme not in self.USER_SETTINGS_THEMES:
                raise ValueError(f"unknown theme {theme!r}; valid: {', '.join(self.USER_SETTINGS_THEMES)}")
            prefs["theme"] = theme
        if patch.get("channel") is not None:
            ch = str(patch["channel"]).strip()
            if ch and ch != "*" and self.cfg.channel(ch) is None:
                raise ValueError(f"unknown channel {ch!r}")
            prefs["channel"] = ch or "general"
        self.store.kv_set(self._user_settings_key(identity),
                          __import__("json").dumps(prefs))
        return prefs

    # --- message moderation --------------------------------------------------------------

    async def edit_message(self, mid: int, text: str, editor: str = "operator") -> Message | None:
        """Moderation edit: replace a message's text; marks it edited in meta."""
        m = self.store.get_message(mid)
        if m is None:
            return None
        text = (text or "").strip()
        if not text:
            raise ValueError("message text must not be empty")
        meta = dict(m.meta or {})
        meta["edited"] = True
        meta["edited_by"] = editor
        meta["edited_at"] = utcnow()
        out = self.store.update_message(mid, text=text, meta=meta)
        if out is not None:
            await self._emit_event("message_edited", None, message=_msg_dict(out))
        return out

    async def delete_message(self, mid: int, deleter: str = "operator",
                             soft: bool = True) -> Message | None:
        """Moderation delete: soft-delete keeps the row (meta.deleted) so the feed shows a
        tombstone; hard delete removes it. Returns the message (tombstoned) or None."""
        m = self.store.get_message(mid)
        if m is None:
            return None
        if soft:
            meta = dict(m.meta or {})
            meta["deleted"] = True
            meta["deleted_by"] = deleter
            meta["deleted_at"] = utcnow()
            out = self.store.update_message(mid, meta=meta)
            if out is not None:
                await self._emit_event("message_deleted", None, message=_msg_dict(out))
            return out
        self.store.delete_message(mid)
        await self._emit_event("message_deleted", None, message={"id": mid, "hard": True})
        return m

    async def approve_message(self, mid: int, approver: str = "operator") -> Message | None:
        """Moderation approve: clears any pending flag and records who approved it."""
        m = self.store.get_message(mid)
        if m is None:
            return None
        meta = dict(m.meta or {})
        meta.pop("pending", None)
        meta["approved"] = True
        meta["approved_by"] = approver
        meta["approved_at"] = utcnow()
        out = self.store.update_message(mid, meta=meta)
        if out is not None:
            await self._emit_event("message_approved", None, message=_msg_dict(out))
        return out

    def working_task_id(self, bird_id: str) -> int | None:
        """The id of the in_progress task assigned to `bird_id`, if any (#188).

        Mention/command activations carry it so a bird that already owns an in_progress
        task gets that task's project workspace/room on a mention too, same as a nudge.
        Several in-progress tasks -> the highest-priority one (list_tasks orders open work
        by priority, id)."""
        try:
            tasks = self.store.list_tasks(status="in_progress", assignee=bird_id)
        except Exception:
            log.exception("could not look up the in-progress task for %s", bird_id)
            return None
        return tasks[0].id if tasks else None

    async def post_message(self, text: str, author: str | None = None, channel: str = "general",
                           content: list[ContentBlock] | None = None,
                           author_type: str = "human",
                           identity: Identity | None = None,
                           session_key: str | None = None) -> dict[str, Any]:
        """Post a human message (or a direct feed message). Detects `!commands` and @mentions.

        `identity` (roost.auth.Identity) gates what the caller may do; anonymous is a
        read-only viewer. `session_key` binds a session so `!login` can persist the
        identity for the rest of the connection (never the password).

        Returns {message, command, triggered:[bird ids], reply: command ack text}.
        """
        ident = identity or (self.identity_for(session_key) if session_key else self.anonymous_identity())
        text = (text or "").strip()
        if not text and not content:
            return {"message": None, "command": None, "triggered": [], "reply": None}
        channel = channel or "general"
        chat_mode = author_type in ("human", "system")
        # chat command? (commands are only accepted from humans, not from birds)
        if text.startswith("!") and chat_mode:
            reply = await self.commands.handle(text, author=ident.name, channel=channel,
                                               identity=ident, session_key=session_key)
            return {"message": None, "command": text.split()[0], "triggered": [],
                    "reply": reply, "identity": ident.to_dict()}
        # humans without permission may still read but not post
        if chat_mode and author_type == "human" and not ident.can("post"):
            return {"message": None, "command": None, "triggered": [],
                    "reply": "🔒 You are read-only (anonymous viewer). Sign in with "
                             "`!login <password>` to post messages and mention birds."}
        author = author or ident.name or self.cfg.human_name or "operator"
        if author_type == "human" and ident.authenticated:
            author = ident.name if ident.name != "operator" else author
        mentions = self._resolve_mentions(text)
        msg = self.store.add_message(Message(channel=channel, author_type=author_type,
                                             author_id=author, author_name=author, text=text,
                                             content=content, mentions=mentions, trigger="human"))
        await self._emit_event("message", None, message=_msg_dict(msg))
        triggered: list[str] = []
        queued: list[str] = []
        for bid in mentions:
            if self.store.get_bird_row(bid):
                if self.shifts.enabled and not self.shifts.is_active_bird(bid):
                    # off shift: the mention is queued for when that shift starts
                    queued.append(bid)
                    task = asyncio.create_task(self.trigger_bird(bid, reason="mentioned",
                                                                 trigger_text=text,
                                                                 trigger_content=content,
                                                                 source_name=author, _guarded=True,
                                                                 task_id=self.working_task_id(bid)))
                    self._bg_tasks.add(task)
                    task.add_done_callback(self._bg_tasks.discard)
                    continue
                await self._emit_event("trigger", bid, reason="mentioned", text=text[:300])
                self._mention_chain[bid] = 0
                self._mention_last[bid] = __import__("time").monotonic()
                task = asyncio.create_task(self.trigger_bird(bid, reason="mentioned",
                                                             trigger_text=text,
                                                             trigger_content=content,
                                                             source_name=author, _guarded=True,
                                                             task_id=self.working_task_id(bid)))
                self._bg_tasks.add(task)
                task.add_done_callback(self._bg_tasks.discard)
                triggered.append(bid)
        # command-like natural language fallback is intentionally not parsed: commands use `!`.
        out = {"message": _msg_dict(msg), "command": None, "triggered": triggered, "reply": None}
        if queued:
            out["queued"] = queued
        return out

    def _resolve_mentions(self, text: str) -> list[str]:
        out: list[str] = []
        rows = self.store.list_bird_rows()
        for m in re.findall(r"@([A-Za-z0-9_\-]+)", text):
            ml = m.lower()
            for r in rows:
                if ml in (r["id"].lower(), r["name"].lower()) and r["id"] not in out:
                    out.append(r["id"])
        return out

    async def _post_from_hook(self, channel: str, author_type: str, author_id: str,
                              author_name: str, text: str, mentions: list[str] | None = None,
                              trigger: str | None = None,
                              meta: dict[str, Any] | None = None) -> Message | None:
        if author_type != "bird":
            return await self.post_system_message(text, channel, bird_id=author_id)
        return await self.post_bird_message(author_id, channel, text, mentions=mentions or [],
                                            trigger=trigger, author_name=author_name, meta=meta)

    async def post_bird_message(self, bird_id: str, channel: str, text: str,
                                mentions: list[str] | None = None, trigger: str | None = None,
                                author_name: str | None = None,
                                meta: dict[str, Any] | None = None) -> Message | None:
        from .health import collapse_repeats
        # a model stuck in a planning loop can repeat the same block until the token
        # budget runs out; collapse near-duplicate paragraphs before posting
        text = collapse_repeats(text or "")
        if not text or not text.strip():
            # everything in the message was repetition / leaked markup: do not store an
            # empty room message (the caller treats None as "nothing was posted")
            self.store.add_event("empty_post_dropped", bird_id, trigger=trigger or "")
            return None
        name = author_name or (self.cfg.bird(bird_id).display_name() if self.cfg.bird(bird_id) else bird_id)
        # resolve @mentions written in the text
        found = self._resolve_mentions(text)
        all_mentions = list(dict.fromkeys((mentions or []) + found))
        msg = self.store.add_message(Message(channel=channel, author_type="bird", author_id=bird_id,
                                             author_name=name, text=text, mentions=all_mentions,
                                             trigger=trigger, meta=meta or {}))
        await self._emit_event("message", bird_id, message=_msg_dict(msg))
        return msg

    async def post_system_message(self, text: str, channel: str = "general",
                                  bird_id: str | None = None) -> Message:
        msg = self.store.add_message(Message(channel=channel, author_type="system",
                                             author_id="system", author_name="roost", text=text))
        await self._emit_event("message", bird_id, message=_msg_dict(msg))
        return msg

    def history(self, channel: str | None = None, since: str | None = None, limit: int = 100,
                since_id: int | None = None) -> list[Message]:
        return self.store.list_messages(channel=channel, since_ts=since, limit=limit,
                                        since_id=since_id)

    # --- activation -------------------------------------------------------------------

    def trigger_prompt(self, bird_id: str, reason: str, trigger_text: str | None = None,
                       source_bird: str | None = None, source_name: str | None = None) -> str:
        """The special prompt presented to a bird for this activation (zone 4)."""
        last_activity = self.store.get_bird_state(bird_id).last_active_at if self.store.get_bird_state(bird_id) else None
        when = ""
        if last_activity:
            try:
                dt = parse_ts(last_activity)
                secs = int((datetime.now(UTC) - dt).total_seconds())
                when = f" It has been {_human_age(secs)} since your last activation."
            except Exception:
                pass
        if reason == "mentioned":
            who = source_name or source_bird or "someone"
            base = (f"You were mentioned by {who} in the channel:\n\"{trigger_text or ''}\"\n"
                    f"They are addressing you directly. Respond to them — answer, act, or push back. "
                    f"Use the `say` tool to reply to the room (and `to` to trigger someone in turn).")
        elif reason == "human":
            base = (f"A human ({source_name or 'operator'}) addressed you directly:\n"
                    f"\"{trigger_text or ''}\"\nRespond to them.")
        elif reason == "command":
            base = (f"The operator asked for you specifically:\n\"{trigger_text or ''}\"\n"
                    "Act on it. Use your tools and reply in the room.")
        elif reason == "start":
            base = ("The roost has just started and you are waking up for the first time. Look around the "
                    "room (the feed above), check the mission and the roster, and then decide what you "
                    "want to do first. Introduce yourself to the room briefly (one line), and take a "
                    "first concrete step — or if there is nothing yet, raise a question or set a first "
                    "objective of your own.")
        else:
            base = (f"You are being nudged by the roost's scheduler to act on your own initiative.{when} "
                    "Read the room above and decide whether there is something useful to do, something to "
                    "say to the other birds, something to note, or a question to ask. You are not obliged "
                    "to chase the mission directly, and you may pursue your own objectives within the "
                    "project. Prefer one concrete action or finding over a plan or a restatement: if you "
                    "are about to reply with what you will do, do it with your tools first — read the "
                    "files, check the board, run the check — and then report what you actually found. "
                    "If there is genuinely nothing worth doing, call `yield` with a one-line "
                    "reason rather than repeating yourself.")
        # requirement: whenever shifts are enabled, every activation knows the shift clock
        if self.shifts.enabled:
            d = self.shifts.describe(bird_id=bird_id)
            if d:
                base += f"\n\n{d}"
        return base

    def _mention_guard(self, bird_id: str, source_bird: str | None) -> tuple[bool, str]:
        """Decide whether a bird-to-bird mention should trigger the target immediately.

        Guards against mention ping-pong: a cascade is capped at
        `run.mention_max_hops` hops, and the same bird is not mention-triggered more
        than once per `run.mention_debounce_seconds`. A skipped trigger is not lost —
        the message stays in the feed and the bird sees it on its next nudge.
        """
        import time as _time
        run_cfg = self.cfg.run
        max_hops = int(getattr(run_cfg, "mention_max_hops", 4) or 0)
        debounce = float(getattr(run_cfg, "mention_debounce_seconds", 8.0) or 0.0)
        now = _time.monotonic()
        if source_bird is None:
            # human-initiated mentions always trigger
            self._mention_chain[bird_id] = 0
            self._mention_last[bird_id] = now
            return True, "human"
        depth = self._mention_chain.get(source_bird, 0) + 1
        if depth > max_hops:
            return False, f"mention cascade depth {depth} > {max_hops}"
        last = self._mention_last.get(bird_id, 0.0)
        if now - last < debounce:
            return False, "mention debounce"
        self._mention_chain[bird_id] = depth
        self._mention_last[bird_id] = now
        return True, f"hop {depth}"

    async def trigger_bird(self, bird_id: str, reason: str = "nudge",
                           trigger_text: str | None = None,
                           trigger_content: list[ContentBlock] | None = None,
                           source_bird: str | None = None, source_name: str | None = None,
                           run_in_background: bool = False, force: bool | None = None,
                           _guarded: bool = False, task_id: int | None = None
                           ) -> ActivationResult | asyncio.Task:
        """Trigger one bird now. Returns the ActivationResult (or a Task if backgrounded).

        `task_id` names the task this activation works on; its project's workspace then
        picks the cwd/tool scope for the bird's tools (#188).
        """
        if not self.store.get_bird_row(bird_id):
            return ActivationResult(bird_id=bird_id, activated=False, outcome="error",
                                    error=f"unknown bird {bird_id!r}")
        # shifts: a bird that is not on the active shift waits (its input is queued and
        # delivered when its shift starts — see ShiftManager and the scheduler)
        if (self.shifts.enabled and reason in ("mentioned", "command", "human")
                and not self.shifts.is_active_bird(bird_id)):
            cap = int(getattr(self.cfg, "shift_queue_max", 200) or 0)
            if cap > 0 and len(self.shifts.pending(bird_id)) >= cap:
                # queue is full for this bird: drop the oldest entry and keep the new one
                oldest = self.shifts.pending(bird_id)[0]
                self.store._exec("DELETE FROM shift_queue WHERE id=?", (oldest["id"],))
                self.store.add_event("shift_queue_trimmed", bird_id, dropped_id=oldest["id"],
                                     cap=cap)
            row = self.store.get_bird_row(bird_id)
            n = self.shifts.enqueue(bird_id, row["channel"] if row else "general",
                                    trigger_text or "", reason=reason,
                                    source=source_bird, source_name=source_name)
            await self._emit_event("shift_queued", bird_id, reason=reason, queue_id=n)
            return ActivationResult(bird_id=bird_id, activated=False, outcome="queued",
                                    error=f"{bird_id} is not on the active shift; queued")
        if reason == "mentioned" and not _guarded:
            ok, why = self._mention_guard(bird_id, source_bird)
            if not ok:
                self.store.add_event("mention_skipped", bird_id, reason=why, source=source_bird)
                return ActivationResult(bird_id=bird_id, activated=False, outcome="skipped",
                                        error=why)
            # carry the chain depth into the spawned activation
        if reason == "nudge":
            # a scheduler nudge starts a fresh chain from this bird
            self._mention_chain[bird_id] = 0
        prompt = self.trigger_prompt(bird_id, reason, trigger_text, source_bird, source_name)
        if force is None:
            force = reason in ("mentioned", "command", "human")
        inp = ActivationInput(bird_id=bird_id, trigger=prompt, reason=reason,
                              trigger_content=trigger_content, from_bird=source_bird, force=force,
                              task_id=task_id)
        await self._emit_event("trigger", bird_id, reason=reason,
                               text=(trigger_text or "")[:300])
        if run_in_background:
            task = asyncio.create_task(self.runner.activate(inp))
            self._bg_tasks.add(task)
            task.add_done_callback(self._bg_tasks.discard)
            return task
        return await self.runner.activate(inp)

    def spawn_trigger(self, bird_id: str, reason: str = "nudge", trigger_text: str | None = None,
                      source_bird: str | None = None, source_name: str | None = None,
                      guarded: bool = True, task_id: int | None = None) -> asyncio.Task | None:
        """Fire-and-forget trigger, tracked so the event loop keeps it alive.

        Bird-to-bird mentions go through the anti-ping-pong guard (`guarded=True`);
        explicit transports pass `guarded=False` (the guard only applies to
        `reason == "mentioned"` anyway).
        """
        if reason == "mentioned" and guarded:
            ok, why = self._mention_guard(bird_id, source_bird)
            if not ok:
                self.store.add_event("mention_skipped", bird_id, reason=why, source=source_bird)
                return None
        if task_id is None:
            # a mention/command activation still carries the bird's own in_progress task
            task_id = self.working_task_id(bird_id)
        task = asyncio.create_task(self.trigger_bird(bird_id, reason, trigger_text, None,
                                                      source_bird, source_name, _guarded=True,
                                                      task_id=task_id))
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)
        return task

    async def wait_background(self) -> None:
        """Await any in-flight background activations (used by tests and one-shot CLI)."""
        while self._bg_tasks or self.scheduler._in_flight:
            tasks = list(self._bg_tasks) + list(self.scheduler._in_flight)
            if not tasks:
                break
            await asyncio.gather(*tasks, return_exceptions=True)

    # --- pause/resume/mode/mission -----------------------------------------------------

    def pause_all(self) -> None:
        self.store.kv_set("paused_all", "1")
        # cancel any activation already in flight too, like pause_bird does: pausing must
        # stop the room now, not after the current turn (e.g. a fallback to a metered
        # cloud endpoint while the primary is down)
        for row in self.store.list_bird_rows():
            self.runner.request_cancel(row["id"])

    def resume_all(self) -> None:
        self.store.kv_set("paused_all", "0")

    def is_paused_all(self) -> bool:
        return self.store.kv_get("paused_all", "0") == "1"

    def pause_bird(self, bird_id: str) -> bool:
        if not self.store.get_bird_row(bird_id):
            return False
        self.runner.request_cancel(bird_id)
        self.store.update_bird_state(bird_id, paused=True, state="paused")
        return True

    def resume_bird(self, bird_id: str) -> bool:
        if not self.store.get_bird_row(bird_id):
            return False
        self.store.update_bird_state(bird_id, paused=False, state="idle", degeneracy_score=0.0,
                                     error_count=0)
        self.store.kv_set(f"cooldown:{bird_id}", "")
        self.store.kv_set(f"cooldown_trips:{bird_id}", "0")
        self.detector.reset(bird_id)
        return True

    def set_mission(self, text: str) -> None:
        self.cfg.mission = text.strip()
        self.store.kv_set("mission", self.cfg.mission)
        self._refresh_builder()

    def set_mode(self, mode: str) -> str:
        valid = {"timer", "fast", "alternating", "time_blocked", "concurrent"}
        if mode not in valid:
            raise ValueError(f"unknown mode {mode!r}; valid: {', '.join(sorted(valid))}")
        changed = mode != self.mode
        self.mode = mode
        self.cfg.run.mode = mode
        self.store.kv_set("mode", mode)
        if changed:
            # switching modes starts the new mode's rotation/block state from scratch
            sched = getattr(self, "scheduler", None)
            if sched is not None:
                sched.reset_rotation()
            self.store.add_event("mode_changed", None, mode=mode)
        return mode

    def _refresh_builder(self) -> None:
        # rebuild the builder so a changed mission/catalogue is reflected (keeps prefix fresh)
        self.builder.catalogue = self.catalogue_text()
        self.builder.cfg = self.cfg

    # --- classifier bookkeeping ---------------------------------------------------------

    def record_classifier(self, bird_id: str, kind: str, action: str, verdict: Classification) -> None:
        self.store.add_event("classifier", bird_id, **{"action_kind": kind, "action": action[:500],
                                                      "verdict": verdict.verdict, "reason": verdict.reason,
                                                      "allowed": verdict.allowed,
                                                      "model": verdict.model, "hint": verdict.hint})
        # discovery hint: the classifier may notice the agent overlooked a tool. Keep at
        # most one pending hint per bird; it is shown on the bird's NEXT activation.
        if (getattr(self.cfg.classifier, "hints_enabled", True) and verdict.hint
                and verdict.allowed and bird_id and bird_id != "operator"):
            self.store.kv_set(f"hint:{bird_id}", verdict.hint[:300])

    def take_hint(self, bird_id: str) -> str:
        """Pop the pending discovery hint for a bird (shown once on its next activation)."""
        key = f"hint:{bird_id}"
        hint = self.store.kv_get(key) or ""
        if hint:
            self.store.kv_set(key, "")
        return hint

    # --- health / status ----------------------------------------------------------------

    def bird_health(self, bird_id: str) -> HealthReport | None:
        st = self.store.get_bird_state(bird_id)
        row = self.store.get_bird_row(bird_id)
        if not st or not row:
            return None
        cooldown = self.store.kv_get(f"cooldown:{bird_id}") or None
        if cooldown == "":
            cooldown = None
        cd_active = False
        if cooldown:
            try:
                cd_active = parse_ts(cooldown) > datetime.now(UTC)
            except Exception:
                cd_active = False
        healthy = True
        reason = ""
        # the stored `state` stays "cooldown" until the bird's next activation sets it
        # back to idle; once the cooldown timestamp has passed, report it as idle so
        # /api/health and /api/metrics do not show a stale "cooldown" state
        state = st.state
        if state == "cooldown" and not cd_active:
            state = "idle"
        if cd_active:
            healthy = False
            reason = "in cooldown after degenerate output"
        elif st.error_count >= 3:
            healthy = False
            reason = "consecutive errors"
        elif st.paused:
            healthy = True  # paused by choice is not unhealthy
            reason = "paused"
        return HealthReport(bird_id=bird_id, state=state, healthy=healthy,
                            score=st.degeneracy_score, reason=reason,
                            last_active_at=st.last_active_at, intent=st.intent,
                            turn_count=st.turn_count, error_count=st.error_count,
                            cooldown_until=cooldown if cd_active else None)

    def bird_info(self, bird_id: str) -> dict[str, Any]:
        row = self.store.get_bird_row(bird_id)
        if not row:
            return {}
        h = self.bird_health(bird_id)
        state = h.state if h else row["state"]
        bcfg = self.cfg.bird(bird_id)
        model_ref, _, _, thinking = self.runner._model_for(bird_id)
        ws_ref = bcfg.workspace if bcfg else None
        if not ws_ref:
            ch = self.cfg.channel(row["channel"])
            ws_ref = getattr(ch, "workspace", None) if ch is not None else None
        return {"id": row["id"], "name": row["name"], "role": row["role"], "channel": row["channel"],
                "model": model_ref, "thinking": thinking,
                "workspace": ws_ref or None,
                "enabled": bool(row["enabled"]), "paused": bool(row["paused"]),
                "state": state, "intent": row["intent"],
                "last_active_at": row["last_active_at"], "turn_count": row["turn_count"],
                "error_count": row["error_count"],
                "degeneracy_score": round(row["degeneracy_score"], 3),
                "health": h.to_dict() if h else None,
                "skills": bcfg.skills if bcfg else [], "mcp": bcfg.mcp if bcfg else [],
                "tools": bcfg.tools if bcfg else ["*"]}

    def list_birds(self) -> list[dict[str, Any]]:
        return [self.bird_info(r["id"]) for r in self.store.list_bird_rows()]

    def workspace_info(self, wid: str) -> dict[str, Any]:
        ws = self.cfg.workspace(wid)
        if ws is None:
            return {}
        return {"id": ws.id, "name": ws.display_name(), "root": ws.root,
                "description": ws.description, "tools": ws.tools,
                "permissions": dict(ws.permissions or {}),
                "sandbox_profile": ws.sandbox_profile, "model": ws.model,
                "env": sorted((ws.env or {}).keys()),
                "birds": [b["id"] for b in self.list_birds() if b.get("workspace") == ws.id]}

    def list_workspaces(self) -> list[dict[str, Any]]:
        return [self.workspace_info(w.id) for w in self.cfg.workspaces]

    def room_info(self) -> dict[str, Any]:
        return {
            "name": self.cfg.name,
            "mission": self.cfg.mission,
            "mode": self.mode,
            "running": self.scheduler.running,
            "paused_all": self.is_paused_all(),
            "scheduler": self.scheduler.status(),
            "shifts": self.shifts.status(),
            "ssh": self.ssh.status(),
            "setup_active": self.setup.active(),
            "blog": self.blog.status(),
            "bridge": self.bridge.status(),
            "default_model": self.cfg.default_model,
            "router": (self.router.stats_snapshot()
                       if hasattr(self.router, "stats_snapshot") else None),
            "context_detect": getattr(self, "_context_detect", None),
            "humans": self.cfg.humans,
            "channels": [{"id": c.id, "name": c.display_name(), "cwd": c.cwd,
                          "description": c.description, "workspace": c.workspace}
                         for c in self.cfg.channels],
            "workspaces": self.list_workspaces(),
            "birds": self.list_birds(),
            "counts": {"messages": self.store.count_messages(),
                       "memories": len(self.store.list_memories()),
                       "tasks": len(self.store.list_tasks()),
                       "open_tasks": sum(1 for x in self.store.list_tasks()
                                         if x.status not in ("done", "cancelled")),
                       "events": len(self.store.list_events(limit=1))},
            "message_count": self.store.count_messages(),
        }

    def health(self) -> dict[str, Any]:
        birds = [h.to_dict() for h in (self.bird_health(r["id"]) for r in self.store.list_bird_rows())
                 if h]
        return {"ok": all(b["healthy"] for b in birds) if birds else True,
                "running": self.scheduler.running, "mode": self.mode,
                "paused_all": self.is_paused_all(), "birds": birds}

    # --- scheduler lifecycle ------------------------------------------------------------

    async def start(self) -> None:
        import time as _time
        self._started_monotonic = _time.monotonic()
        await self.detect_context_sizes()
        await self.scheduler.start()
        await self.bridge.start()

    async def detect_context_sizes(self) -> dict[str, Any]:
        """For providers with `context_auto`, read the served context window from the
        endpoint (`/v1/models`) and update `context_size` in place.

        Keeps the room within whatever window the endpoint actually serves across
        restarts (a local vLLM moved 8k -> 32k -> 40k) without editing config. The
        advertised value is only applied when it differs and is sane (>= 2048 tokens
        and <= 2_000_000); on any error the configured `context_size` is kept.

        The named provider is queried directly (`router.provider_for`) and the model
        looked up in its /v1/models is the one a route pointing at that provider names
        (or the default model when none does) — resolving the bare provider name as a
        model ref would silently fall back to the default provider (e.g. a gateway
        provider reading a vLLM keeper's window)."""
        from .providers import detect_context_size
        results: dict[str, Any] = {}
        for name, pc in self.cfg.providers.items():
            if not getattr(pc, "context_auto", False):
                continue
            if self.router.fake is not None:
                continue
            try:
                provider = self.router.provider_for(name)
            except Exception as exc:
                results[name] = {"ok": False, "reason": str(exc)[:120]}
                continue
            model = self._model_for_provider(name)
            size, how = await detect_context_size(provider, model or None)
            if size and 2048 <= size <= 2_000_000:
                old = pc.context_size
                pc.context_size = int(size)
                results[name] = {"ok": True, "context_size": int(size), "from": how,
                                 "previous": old, "changed": int(size) != int(old)}
                if int(size) != int(old):
                    log.info("provider %s context_size %s -> %s (from %s)", name, old,
                             size, how)
            else:
                results[name] = {"ok": False, "reason": how, "context_size": pc.context_size}
        self._context_detect = results
        return results

    def _model_for_provider(self, name: str) -> str | None:
        """The model id a provider `name` should be asked about on /v1/models.

        The first model route bound to that provider (its configured model), else the
        default model when the default provider is this one and the default model is
        not itself a route name, else None (the detector then picks the single
        advertised entry or reports "model not listed")."""
        for route in self.cfg.model_routes.values():
            if getattr(route, "provider", None) == name and getattr(route, "model", None):
                return str(route.model)
        if self.cfg.default_provider == name and self.cfg.default_model:
            dm = str(self.cfg.default_model)
            if dm in self.cfg.model_routes:
                return None
            return dm
        return None

    async def stop(self) -> None:
        await self.scheduler.stop()
        await self.bridge.stop()
        for t in list(self._bg_tasks):
            t.cancel()
        await self.mcp.close()
        await self.web.aclose()
        await self.router.aclose()
        # flush the WAL into the main database at shutdown (cheap, keeps backups small)
        try:
            ckpt = getattr(self.store, "checkpoint", None)
            if ckpt is not None:
                ckpt()
        except Exception:
            log.debug("store checkpoint on shutdown failed", exc_info=True)

    async def close(self) -> None:
        await self.stop()
        self.store.close()

    # --- summaries / memory convenience -------------------------------------------------

    async def rebuild_summaries(self) -> list[Summary]:
        return await self.summaries.incremental()

    async def maintenance(self, now: datetime | None = None, force_summaries: bool = False,
                          force_prune: bool = False) -> dict[str, Any]:
        """Periodic upkeep: rebuild summaries, age memories, apply retention limits.

        Called from the scheduler's loop (throttled by `summaries.interval_seconds`).
        Safe to call directly (tests, CLI).
        """
        now = (now or datetime.now(UTC)).astimezone(UTC)
        out: dict[str, Any] = {"summaries": 0, "aged_memories": 0, "pruned_messages": 0}
        if self.cfg.summaries.enabled:
            last = self.store.kv_get("maintenance:last_summary")
            due = force_summaries or last is None
            if last is not None and not due:
                try:
                    due = (now - parse_ts(last)).total_seconds() >= self.cfg.summaries.interval_seconds
                except Exception:
                    due = True
            if due:
                try:
                    built = await self.summaries.incremental(now=now)
                    out["summaries"] = len(built)
                    self.store.kv_set("maintenance:last_summary", utcnow())
                except Exception:
                    log.exception("summary rebuild failed")
        try:
            out["aged_memories"] = self.memory.sweep(now=now)
        except Exception:
            log.exception("memory sweep failed")
        # retention: age out by days, then by size cap
        ret = self.cfg.retention
        last_prune = self.store.kv_get("maintenance:last_prune")
        prune_due = force_prune or last_prune is None
        if last_prune is not None and not prune_due:
            try:
                prune_due = (now - parse_ts(last_prune)).total_seconds() >= 60
            except Exception:
                prune_due = True
        if prune_due:
            pruned = 0
            if ret.retention_days:
                cutoff = (now - timedelta(days=ret.retention_days)).isoformat().replace("+00:00", "Z")
                pruned += self.store.prune_messages_before(cutoff)
            if ret.max_log_bytes and self.store.size_bytes() > ret.max_log_bytes:
                # drop oldest messages in batches until under the cap (or only 50 left)
                for _ in range(200):
                    if self.store.size_bytes() <= ret.max_log_bytes:
                        break
                    removed = self.store.prune_oldest(ret.prune_batch, keep_newest=50)
                    pruned += removed
                    if removed == 0:
                        break
            out["pruned_messages"] = pruned
            self.store.kv_set("maintenance:last_prune", utcnow())
            if pruned:
                self.store.add_event("prune", None, count=pruned)
        out["store_bytes"] = self.store.size_bytes()
        return out

    # --- shifts -------------------------------------------------------------------------

    async def run_election(self, timeout_per_bird: float | None = None) -> dict[str, Any]:
        """Run an election: every bird votes on its own model, without communication,
        over a long span, **sequentially** (one bird — and so one model — at a time).

        Each bird gets a single `election` activation whose only job is to call
        `shift_vote` with its choice. Votes are tallied and the winner becomes the next
        shift. Returns {winner, tally, votes, order}.
        """
        if not self.shifts.enabled:
            return {"ok": False, "error": "shifts are not enabled"}
        import time as _time
        span = float(self.cfg.shifts.election_span_seconds)
        deadline = _time.monotonic() + span if span > 0 else None
        self.shifts.start_vote("election")
        order = self.shifts.election_plan()
        tallied = 0
        # sequential_model_loading (default true): one bird at a time so only one model
        # is loaded; false lets each bird's election run be dispatched concurrently
        sequential = bool(getattr(self.cfg.shifts, "sequential_model_loading", True))
        pending: list[asyncio.Task] = []
        for bid in order:
            if not self.store.get_bird_row(bid):
                continue
            if deadline is not None and _time.monotonic() >= deadline:
                log.warning("election span (%.0fs) exhausted before %s could vote", span, bid)
                break
            prompt = ("ELECTION: The roost is choosing which shift goes next. Vote on your own "
                      "for the shift you think should run next — do not talk to the other birds. "
                      "Call the `shift_vote` tool once with your chosen shift id (or your own shift) "
                      "and then `yield`. Current shifts: "
                      + "; ".join(f"{s.id} [{', '.join(s.birds)}]" for s in self.cfg.shifts.shifts))
            if sequential:
                res = await self.trigger_bird(bid, reason="election", trigger_text=prompt,
                                              run_in_background=False, force=True)
                tallied += 1 if getattr(res, "activated", False) else 0
            else:
                pending.append(asyncio.create_task(
                    self.trigger_bird(bid, reason="election", trigger_text=prompt,
                                      run_in_background=False, force=True)))
            _ = timeout_per_bird
        if pending:
            results = await asyncio.gather(*pending, return_exceptions=True)
            tallied += sum(1 for res in results
                           if not isinstance(res, BaseException) and getattr(res, "activated", False))
        vs = self.shifts.vote_state()
        winner = self.shifts.close_vote()
        if winner:
            try:
                await self.scheduler.deliver_shift_queue()
            except Exception:
                log.exception("queue delivery after election failed")
        return {"ok": True, "winner": winner, "tally": self.shifts.tally(vs) if vs.votes else {},
                "votes": len(vs.votes), "order": order, "activated": tallied}

    # --- task board -----------------------------------------------------------------------

    @staticmethod
    def _task_dict(task: Task) -> dict[str, Any]:
        return {"id": task.id, "title": task.title, "description": task.description,
                "status": task.status, "priority": task.priority, "channel": task.channel,
                "assignee": task.assignee, "created_by": task.created_by,
                "created_at": task.created_at, "updated_at": task.updated_at,
                "done_at": task.done_at, "due_at": task.due_at,
                "labels": list(task.labels or []), "project": task.project or "general",
                "notes": [{"id": n["id"], "ts": n["ts"], "author_id": n["author_id"],
                           "author_name": n["author_name"], "text": n["text"]} for n in task.notes]}

    def list_tasks(self, status: str | None = None, channel: str | None = None,
                   assignee: str | None = None, label: str | None = None,
                   project: str | None = None) -> list[Task]:
        return self.store.list_tasks(status=status, channel=channel, assignee=assignee, label=label,
                                     project=project)

    def get_task(self, task_id: int) -> Task | None:
        return self.store.get_task(task_id)

    @staticmethod
    def _normalize_due(due_at: str | None) -> str | None:
        """Accept an ISO timestamp or a relative offset like `3d`, `12h`, `2w`, `30m`."""
        if due_at in (None, "", "none", "null", "-"):
            return None
        text = str(due_at).strip()
        # a relative offset like `3d`, `12h`, `90m`, `2w` is resolved against now
        m = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)\s*([smhdw])", text.lower())
        if m:
            mult = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 7 * 86400}[m.group(2)]
            secs = int(float(m.group(1)) * mult)
            return (datetime.now(UTC) + timedelta(seconds=secs)).isoformat().replace("+00:00", "Z")
        try:
            dt = parse_ts(text)
            return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")
        except Exception as exc:
            raise ValueError(f"could not parse due date {due_at!r} (use ISO time or e.g. 3d, 12h)") from exc

    @staticmethod
    def _normalize_labels(labels: Any) -> list[str]:
        if labels in (None, "", []):
            return []
        if isinstance(labels, str):
            parts = re.split(r"[,\s]+", labels)
        else:
            parts = [str(x) for x in labels]
        out: list[str] = []
        for p in parts:
            t = p.strip().lstrip("#").lower()[:24]
            if t and t not in out:
                out.append(t)
        return out[:8]

    # --- projects ---------------------------------------------------------------------------

    @staticmethod
    def _normalize_project_id(value: Any) -> str:
        """Project ids are slugs: lowercase, letters/digits/-/_ (a display name is slugified)."""
        raw = str(value or "").strip().lower()
        slug = re.sub(r"[^a-z0-9_-]+", "-", raw).strip("-")
        return slug[:40] or "general"

    def _ensure_project(self, project: str | None) -> str:
        """Resolve a task's project id. Unknown ids are recorded as the default project unless
        the project exists; an explicit known id is returned unchanged."""
        pid = self._normalize_project_id(project) if project else "general"
        if pid == "general":
            return "general"
        return pid

    def list_projects(self) -> list[dict[str, Any]]:
        """Every project with its task counts (open/total)."""
        counts = self.store.task_counts_by_project()
        out: list[dict[str, Any]] = []
        for p in self.store.list_projects():
            d = self._project_dict(p)
            d.update(counts.get(p.id, {"tasks": 0, "open": 0}))
            out.append(d)
        return out

    @staticmethod
    def _project_dict(p: Project) -> dict[str, Any]:
        return {"id": p.id, "name": p.name, "description": p.description, "status": p.status,
                "root": p.root, "workspace": p.workspace, "room": p.room, "created_by": p.created_by,
                "created_at": p.created_at, "updated_at": p.updated_at}

    def project_info(self, project_id: str) -> dict[str, Any] | None:
        p = self.store.get_project(project_id)
        if p is None:
            if project_id == "general":
                p = Project(id="general", name="General",
                            description="Default project for tasks without a specific project.")
            else:
                return None
        d = self._project_dict(p)
        counts = self.store.task_counts_by_project().get(project_id, {"tasks": 0, "open": 0})
        d.update(counts)
        return d

    async def add_project(self, project_id: str, name: str = "", description: str = "",
                          status: str = "active", root: str | None = None,
                          workspace: str | None = None, room: str | None = None,
                          author_id: str = "operator") -> Project:
        pid = self._normalize_project_id(project_id)
        if not pid or pid == "general" and project_id == "":
            raise ValueError("project id is required")
        if self.store.get_project(pid) is not None:
            raise ValueError(f"project {pid!r} already exists")
        st = (status or "active").strip().lower()
        if st not in PROJECT_STATUSES:
            raise ValueError(f"unknown project status {st!r}; valid: {', '.join(PROJECT_STATUSES)}")
        proj = Project(id=pid, name=(name or project_id or pid).strip()[:80] or pid,
                       description=description or "", status=st,
                       root=(str(root).strip() if root else None),
                       workspace=(str(workspace).strip() if workspace else None),
                       room=self._project_room(room),
                       created_by=author_id)
        self.store.add_project(proj)
        self.store.add_event("project_added", None, project_id=pid, name=proj.name, by=author_id)
        await self._emit_event("project", None, action="added", project=self._project_dict(proj))
        return proj

    def _project_room(self, room: str | None) -> str | None:
        """Validate a project's room (channel id). Unknown channels are ignored, not fatal."""
        rid = str(room).strip() if room else None
        if not rid:
            return None
        return rid if self.cfg.channel(rid) is not None else None

    async def update_project(self, project_id: str, author_id: str = "operator", **fields: Any) -> Project | None:
        pid = self._normalize_project_id(project_id)
        if "room" in fields:
            # an empty string clears the room; an unknown channel is ignored (keeps the old one)
            raw = str(fields["room"]).strip() if fields["room"] is not None else ""
            if not raw:
                fields["room"] = ""
            elif self._project_room(raw) is None:
                fields.pop("room")  # unknown channel: leave the existing room alone
            else:
                fields["room"] = raw
        if "status" in fields and fields["status"] is not None:
            st = str(fields["status"]).strip().lower()
            if st not in PROJECT_STATUSES:
                raise ValueError(f"unknown project status {st!r}; valid: {', '.join(PROJECT_STATUSES)}")
            fields["status"] = st
        proj = self.store.update_project(pid, **{k: v for k, v in fields.items() if v is not None})
        if proj is not None:
            self.store.add_event("project_updated", None, project_id=pid, by=author_id)
            await self._emit_event("project", None, action="updated", project=self._project_dict(proj))
        return proj

    async def delete_project(self, project_id: str, author_id: str = "operator") -> bool:
        pid = self._normalize_project_id(project_id)
        ok = self.store.delete_project(pid)
        if ok:
            self.store.add_event("project_deleted", None, project_id=pid, by=author_id)
            await self._emit_event("project", None, action="deleted", project_id=pid)
        return ok

    def _resolve_project(self, project: str | None, author_id: str = "operator") -> str:
        """Map a requested project name/id onto a known project id; unknown names fall back to
        the default project (a bird can still work a task without naming a project)."""
        if not project:
            return "general"
        pid = self._normalize_project_id(project)
        if pid == "general":
            return "general"
        if self.store.get_project(pid) is not None:
            return pid
        # accept a project's display name too (case-insensitive) when it slugs differently
        for p in self.store.list_projects():
            if p.name.strip().lower() == str(project).strip().lower() and p.id != "general":
                return p.id
        return "general"

    async def add_task(self, title: str, description: str = "", channel: str = "general",
                       priority: int = 2, assignee: str | None = None,
                       author_id: str = "operator", author_name: str | None = None,
                       status: str = "todo", due_at: str | None = None,
                       labels: Any = None, project: str | None = None) -> Task:
        title = (title or "").strip()
        if not title:
            raise ValueError("task title is required")
        if status not in TASK_STATUSES:
            status = "todo"
        channels = {c.id for c in self.cfg.channels}
        if channel not in channels:
            channel = "general"
        try:
            priority = int(priority)
        except (TypeError, ValueError):
            priority = 2
        priority = min(3, max(1, priority))
        if assignee:
            row = self.store.get_bird_row(assignee)
            if row is None:
                assignee = None  # ignore an unknown assignee rather than fail
        pid = self._resolve_project(project, author_id=author_id)
        task = self.store.add_task(Task(title=title[:200], description=description or "", channel=channel,
                                        priority=priority, assignee=assignee,
                                        created_by=author_id, status=status,
                                        done_at=utcnow() if status == "done" else None,
                                        due_at=self._normalize_due(due_at),
                                        labels=self._normalize_labels(labels), project=pid))
        self.store.add_event("task_added", None, task_id=task.id, title=task.title,
                             by=author_id, channel=channel)
        await self._emit_event("task", None, action="added", task=self._task_dict(task))
        return task

    async def update_task(self, task_id: int, author_id: str = "operator", **fields: Any) -> Task | None:
        """Update a task's fields; validates status and assigns `done_at` on completion."""
        task = self.store.get_task(task_id)
        if task is None:
            return None
        changes: dict[str, Any] = {}
        if "title" in fields and fields["title"] is not None:
            changes["title"] = str(fields["title"]).strip()[:200] or task.title
        if "description" in fields and fields["description"] is not None:
            changes["description"] = str(fields["description"])
        if "status" in fields and fields["status"] is not None:
            st = str(fields["status"]).strip().lower()
            if st not in TASK_STATUSES:
                raise ValueError(f"unknown task status {st!r}; valid: {', '.join(TASK_STATUSES)}")
            changes["status"] = st
            changes["done_at"] = utcnow() if st == "done" else None
        if "priority" in fields and fields["priority"] is not None:
            try:
                changes["priority"] = min(3, max(1, int(fields["priority"])))
            except (TypeError, ValueError):
                pass
        if "due_at" in fields:
            changes["due_at"] = self._normalize_due(fields["due_at"])
        if "labels" in fields:
            changes["labels"] = self._normalize_labels(fields["labels"])
        if "assignee" in fields:
            a = fields["assignee"]
            if a in (None, "", "none", "unassigned"):
                changes["assignee"] = None
            elif self.store.get_bird_row(str(a)) is not None:
                changes["assignee"] = str(a)
            else:
                raise ValueError(f"no bird called {a!r}")
        if "channel" in fields and fields["channel"]:
            if fields["channel"] in {c.id for c in self.cfg.channels}:
                changes["channel"] = fields["channel"]
        if "project" in fields and fields["project"] is not None:
            changes["project"] = self._resolve_project(fields["project"], author_id=author_id)
        if not changes:
            return task
        updated = self.store.update_task(task_id, **changes)
        self.store.add_event("task_updated", None, task_id=task_id, changes=changes, by=author_id)
        await self._emit_event("task", None, action="updated", task=self._task_dict(updated))
        return updated

    async def delete_task(self, task_id: int, author_id: str = "operator") -> bool:
        task = self.store.get_task(task_id)
        if task is None:
            return False
        ok = self.store.delete_task(task_id)
        if ok:
            self.store.add_event("task_deleted", None, task_id=task_id, title=task.title, by=author_id)
            await self._emit_event("task", None, action="deleted", task_id=task_id, title=task.title)
        return ok

    async def add_task_note(self, task_id: int, text: str, author_id: str = "operator",
                            author_name: str | None = None) -> dict[str, Any] | None:
        task = self.store.get_task(task_id)
        if task is None:
            return None
        text = (text or "").strip()
        if not text:
            return None
        name = author_name
        if not name:
            row = self.store.get_bird_row(author_id)
            name = row["name"] if row else author_id
        nid = self.store.add_task_note(task_id, author_id, name, text[:2000])
        self.store.add_event("task_note", None, task_id=task_id, by=author_id)
        await self._emit_event("task", None, action="note", task_id=task_id,
                               note={"id": nid, "text": text[:2000], "author_id": author_id,
                                     "author_name": name})
        return {"id": nid, "text": text[:2000], "author_id": author_id, "author_name": name}

    # --- blog ---------------------------------------------------------------------------

    async def blog_draft(self, bird_id: str, title: str, body: str,
                         channel: str | None = None) -> Any:
        """A bird drafts a post; it is pending until the operator approves it."""
        entry = self.blog.create_draft(bird_id, title, body)
        await self._emit_event("blog", bird_id, action="draft", entry=entry.to_dict())
        if channel:
            await self.post_system_message(
                f"Blog draft #{entry.id} from {bird_id}: *{entry.title}* (`{entry.slug}`). "
                f"Operator: `!blog show {entry.id}`, `!blog approve {entry.id} [note]`, "
                f"`!blog reject {entry.id}`, or `!blog note {entry.id} <text>`.", channel=channel)
        return entry

    async def blog_approve(self, entry_id: int, by: str = "operator",
                           annotation: str | None = None) -> tuple[bool, str]:
        return await self.blog.approve(entry_id, by=by, annotation=annotation)

    def tasks_text(self, channel: str | None = None, max_tasks: int = 40, max_chars: int = 3000) -> str:
        """A compact rendering of the task board for the prompt."""
        tasks = self.store.list_tasks(channel=channel)
        if not tasks:
            return ""
        # open work first (list_tasks already orders by status/priority), trim to max_tasks
        # preferring open tasks when there are too many
        if len(tasks) > max_tasks:
            open_t = [x for x in tasks if x.status not in ("done", "cancelled")]
            closed = [x for x in tasks if x.status in ("done", "cancelled")]
            tasks = (open_t + closed)[:max_tasks]
        lines = ["The roost's shared task board (use task_list / task_add / task_update / "
                 "task_note to work with it):"]
        for x in tasks:
            who = f" @{x.assignee}" if x.assignee else ""
            desc = f" — {x.description}" if x.description else ""
            note_n = f" ({len(x.notes)} notes)" if x.notes else ""
            lines.append(f"- #{x.id} [{x.status}|p{x.priority}] {x.title}{who}{desc}{note_n}")
        text = "\n".join(lines)
        if len(text) > max_chars:
            text = text[: max_chars - 1].rstrip() + "…"
        return text

    def task(self, task_id: int) -> dict[str, Any] | None:
        t = self.store.get_task(task_id)
        return self._task_dict(t) if t else None

    def add_memory(self, text: str, scope: str = "group", author_id: str = "operator",
                   importance: float | None = None) -> Memory:
        return self.memory.add(text, scope=scope, author_id=author_id, importance=importance)

    def recall(self, query: str, scope: str | None = None, limit: int | None = None):
        return self.memory.recall(query, scope=scope, limit=limit)


def _msg_dict(m: Message | None) -> dict[str, Any] | None:
    if m is None:
        return None
    d = {"id": m.id, "ts": m.ts, "channel": m.channel, "author_type": m.author_type,
         "author_id": m.author_id, "author_name": m.author_name, "text": m.text,
         "mentions": m.mentions, "trigger": m.trigger, "meta": m.meta}
    if m.content:
        d["content"] = [b.to_dict() for b in m.content]
    return d


def _state_dict(st) -> dict[str, Any]:
    if st is None:
        return {}
    return {"id": st.id, "state": st.state, "intent": st.intent, "last_active_at": st.last_active_at,
            "turn_count": st.turn_count, "error_count": st.error_count,
            "degeneracy_score": st.degeneracy_score, "paused": st.paused, "enabled": st.enabled}


def _human_age(seconds: int) -> str:
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m"
    if seconds < 86400:
        return f"{seconds // 3600}h"
    return f"{seconds // 86400}d"

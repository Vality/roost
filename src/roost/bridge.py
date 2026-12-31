"""Chat-client bridge: mirror the roost into an IRC channel (stretch goal, v0.7.0).

A small, dependency-free async IRC client (`IrcConnection`) plus the bridge service
(`RoostBridge`) that:

- opens one IRC connection per bird (its own nick, so bird lines appear from the
  bird's nick in a human IRC client) plus a relay connection for human/system lines;
- relays roost `message` events into the mapped IRC channel (`PRIVMSG`);
- posts IRC channel `PRIVMSG`s into the roost as human messages, optionally running
  member-level `!commands` when `bridge.allow_commands` is true;
- never relays a message it injected from IRC back out (loop prevention via
  `meta={"from_bridge": True}` and an ignore-list of our own nicks);
- retries failed connections in the background with exponential backoff so a bridge
  outage never blocks or crashes the roost.

Only channel PRIVMSGs (targets starting with `#` or `&`) are handled; private
messages and other IRC chatter are ignored.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from typing import Any

from .config import BridgeConfig
from .models import Message

log = logging.getLogger("roost.bridge")

PrivmsgCallback = Callable[[str, str, str], Awaitable[None] | None]


# --- IRC text helpers -------------------------------------------------------------------


_IRC_COLOUR_RE = re.compile(r"\x03(?:\d{1,2}(?:,\d{1,2})?)?|\x04[0-9A-Fa-f]{6}(?:,[0-9A-Fa-f]{6})?")
_IRC_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def strip_irc_codes(text: str) -> str:
    """Strip IRC colour/formatting control codes from incoming text."""
    text = _IRC_COLOUR_RE.sub("", text or "")
    return _IRC_CTRL_RE.sub("", text)


def split_irc_lines(text: str, limit: int) -> list[str]:
    """Clean `text` (no newlines) and split it into PRIVMSG-sized chunks <= `limit` chars."""
    clean = (text or "").replace("\r\n", " ").replace("\r", " ").replace("\n", " ").strip()
    if not clean:
        return []
    limit = max(1, int(limit or 400))
    out: list[str] = []
    remaining = clean
    while len(remaining) > limit:
        cut = remaining.rfind(" ", 0, limit + 1)
        if cut <= limit // 2:
            cut = limit
        out.append(remaining[:cut].rstrip())
        remaining = remaining[cut:].lstrip()
    if remaining:
        out.append(remaining)
    return [chunk for chunk in out if chunk]


def _parse_irc(line: str) -> tuple[str, str, list[str]]:
    """Parse one IRC protocol line into (prefix, command, params)."""
    prefix = ""
    rest = line
    if rest.startswith(":"):
        prefix, _, rest = rest[1:].partition(" ")
    trailing: str | None = None
    idx = rest.find(" :")
    if idx != -1:
        trailing = rest[idx + 2:]
        rest = rest[:idx]
    parts = rest.split()
    if not parts:
        return prefix, "", []
    cmd = parts[0].upper()
    params = parts[1:]
    if trailing is not None:
        params.append(trailing)
    return prefix, cmd, params


# --- minimal IRC client -------------------------------------------------------------------


class IrcConnection:
    """One IRC connection: registers, joins the mapped channels, reads lines in a loop.

    `run()` connects and reads until the server disconnects (or the task is cancelled);
    exceptions propagate so the bridge's supervisor can back off and retry. All network
    work happens inside `run()`; constructing the object does no I/O.
    """

    def __init__(self, nick: str, realname: str = "", *, host: str = "127.0.0.1",
                 port: int = 6667, tls: bool = False, channels: list[str] | None = None,
                 max_line_chars: int = 400, on_privmsg: PrivmsgCallback | None = None,
                 on_ready: Callable[[], None] | None = None):
        self.nick = nick
        self.realname = realname or nick
        self.host = host
        self.port = int(port)
        self.tls = bool(tls)
        self.channels = list(channels or [])
        self.max_line_chars = int(max_line_chars or 400)
        self.on_privmsg = on_privmsg
        self.on_ready = on_ready
        self.connected = False
        self.registered = False  # became registered (numeric 001) during the last run()
        self.last_error = ""
        self.joined: set[str] = set()
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._write_lock = asyncio.Lock()

    async def run(self) -> None:
        """Connect, register and read until EOF/cancel. Raises on connect failure."""
        self.registered = False
        try:
            reader, writer = await asyncio.open_connection(
                self.host, self.port, ssl=(True if self.tls else None))
        except Exception:
            self.connected = False
            raise
        self._reader = reader
        self._writer = writer
        try:
            await self._write(f"NICK {self.nick}")
            await self._write(f"USER {self.nick} 0 * :{self.realname}")
            while True:
                raw = await reader.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                if line:
                    await self._dispatch(line)
        finally:
            self.connected = False
            w = self._writer
            self._writer = None
            self._reader = None
            if w is not None:
                try:
                    w.close()
                    await asyncio.wait_for(w.wait_closed(), timeout=1.0)
                except Exception:
                    pass

    async def _dispatch(self, line: str) -> None:
        prefix, cmd, params = _parse_irc(line)
        if cmd == "PING":
            token = params[0] if params else ""
            await self._write(f"PONG :{token}")
        elif cmd == "001":
            self.registered = True
            self.connected = True
            if self.on_ready is not None:
                try:
                    self.on_ready()
                except Exception:
                    log.debug("on_ready callback failed", exc_info=True)
            for chan in self.channels:
                await self._write(f"JOIN {chan}")
                self.joined.add(chan)
        elif cmd == "PRIVMSG":
            if len(params) >= 2:
                target, text = params[0], params[1]
                sender = prefix.split("!", 1)[0]
                if target.startswith(("#", "&")) and self.on_privmsg is not None:
                    try:
                        r = self.on_privmsg(target, sender, text)
                        if asyncio.iscoroutine(r):
                            await r
                    except Exception:
                        log.exception("privmsg callback failed")
        elif cmd == "ERROR":
            raise ConnectionError(params[0] if params else "irc server error")

    async def _write(self, line: str) -> bool:
        w = self._writer
        if w is None or w.is_closing():
            return False
        async with self._write_lock:
            try:
                w.write((line + "\r\n").encode("utf-8", errors="replace"))
                await w.drain()
                return True
            except Exception as exc:
                self.last_error = f"{type(exc).__name__}: {exc}"
                self.connected = False
                return False

    async def send_privmsg(self, target: str, text: str) -> int:
        """Send `text` to `target`, split into `max_line_chars` chunks. Returns lines sent."""
        if not self.connected or not target:
            return 0
        sent = 0
        for chunk in split_irc_lines(text, self.max_line_chars):
            if not await self._write(f"PRIVMSG {target} :{chunk}"):
                break
            sent += 1
        return sent

    async def close(self) -> None:
        """Close the socket (safe to call at any time and more than once)."""
        self.connected = False
        self.registered = False
        w = self._writer
        self._writer = None
        self._reader = None
        if w is not None:
            try:
                w.close()
                await asyncio.wait_for(w.wait_closed(), timeout=1.0)
            except Exception:
                pass


# --- bridge service -------------------------------------------------------------------------


class RoostBridge:
    """Mirrors a Roost into an IRC channel. Constructible synchronously; start() does I/O."""

    def __init__(self, roost: Any, cfg: BridgeConfig):
        self.roost = roost
        self.cfg = cfg
        self._tasks: list[asyncio.Task] = []
        self._conns: dict[str, IrcConnection] = {}  # nick -> connection (birds + relay)
        self._errors: dict[str, str] = {}
        self._started = False
        self._stop_event: asyncio.Event | None = None
        self._bird_nicks: dict[str, str] = {}
        self._roost_to_irc: dict[str, str] = {}
        self._own_nicks: set[str] = set()
        self._relay_nick = ""
        self._inbound_nick: str | None = None
        self._refresh_maps()

    # --- configuration helpers --------------------------------------------------------

    def _refresh_maps(self) -> None:
        nicks: dict[str, str] = {}
        for b in list(getattr(self.roost.cfg, "birds", []) or []):
            nick = (self.cfg.nicks.get(b.id) or "").strip()
            if not nick:
                nick = f"{b.id}{self.cfg.nick_suffix}"
            nicks[b.id] = nick
        self._bird_nicks = nicks
        # roost channel id -> first configured IRC channel that maps to it
        rev: dict[str, str] = {}
        for irc_chan, roost_chan in (self.cfg.channels or {}).items():
            if roost_chan and roost_chan not in rev:
                rev[roost_chan] = irc_chan
        self._roost_to_irc = rev
        relay = (self.cfg.relay_nick or "").strip()
        used = {n.lower() for n in nicks.values()}
        self._relay_nick = relay if relay and relay.lower() not in used else ""

    def _irc_to_roost(self, irc_chan: str) -> str | None:
        ch = (self.cfg.channels or {}).get(irc_chan)
        if ch is not None:
            return ch
        low = irc_chan.lower()
        for k, v in (self.cfg.channels or {}).items():
            if k.lower() == low:
                return v
        return None

    def _relay_conn(self) -> IrcConnection | None:
        if self._relay_nick and self._relay_nick in self._conns:
            return self._conns[self._relay_nick]
        for conn in self._conns.values():
            return conn
        return None

    # --- lifecycle --------------------------------------------------------------------

    async def start(self) -> None:
        """Start the bridge connections in the background. No-op when disabled."""
        if self._started:
            return
        if not self.cfg.enabled or self.cfg.kind != "irc":
            return
        self._refresh_maps()
        self._stop_event = asyncio.Event()
        self._errors.clear()
        self._conns = {}
        self._tasks = []
        self._inbound_nick = self._relay_nick or next(iter(self._bird_nicks.values()), None)
        channels = list((self.cfg.channels or {}).keys())

        def make_cb(conn_nick: str) -> PrivmsgCallback:
            async def _cb(irc_chan: str, sender: str, text: str) -> None:
                # the server delivers channel PRIVMSGs to every connection we hold;
                # only one connection (the relay, else the first bird) acts on them
                if conn_nick != self._inbound_nick:
                    return
                await self._handle_privmsg(irc_chan, sender, text)
            return _cb

        for b in list(getattr(self.roost.cfg, "birds", []) or []):
            nick = self._bird_nicks[b.id]
            if nick in self._conns:
                continue
            self._conns[nick] = IrcConnection(
                nick, realname=b.display_name(), host=self.cfg.host, port=self.cfg.port,
                tls=self.cfg.tls, channels=channels, max_line_chars=self.cfg.max_line_chars,
                on_privmsg=make_cb(nick),
                on_ready=lambda n=nick: self._errors.pop(n, None))
        if self._relay_nick and self._relay_nick not in self._conns:
            self._conns[self._relay_nick] = IrcConnection(
                self._relay_nick, realname="Roost", host=self.cfg.host, port=self.cfg.port,
                tls=self.cfg.tls, channels=channels, max_line_chars=self.cfg.max_line_chars,
                on_privmsg=make_cb(self._relay_nick),
                on_ready=lambda n=self._relay_nick: self._errors.pop(n, None))
        self._own_nicks = {n.lower() for n in self._conns}
        self._started = True
        self.roost.subscribe(self._on_event)
        for nick, conn in self._conns.items():
            task = asyncio.create_task(self._supervise(nick, conn), name=f"roost-irc-{nick}")
            self._tasks.append(task)

    async def stop(self) -> None:
        """Stop all connections and unsubscribe. Idempotent and safe when never started."""
        if not self._started:
            return
        self._started = False
        self.roost.unsubscribe(self._on_event)
        if self._stop_event is not None:
            self._stop_event.set()
        tasks = list(self._tasks)
        self._tasks.clear()
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        for conn in list(self._conns.values()):
            await conn.close()

    async def _supervise(self, nick: str, conn: IrcConnection) -> None:
        """Keep one connection alive: reconnect with exponential backoff until stopped."""
        stop_ev = self._stop_event
        base = max(0.01, float(self.cfg.reconnect_seconds or 5.0))
        delay = base
        while stop_ev is not None and not stop_ev.is_set():
            try:
                await conn.run()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._errors[nick] = f"{type(exc).__name__}: {exc}"
            if conn.registered:
                # it was up during this run: clear the error and reset the backoff
                self._errors.pop(nick, None)
                delay = base
            elif not self._errors.get(nick):
                self._errors[nick] = "disconnected"
            if stop_ev is None or stop_ev.is_set():
                break
            try:
                await asyncio.wait_for(stop_ev.wait(), timeout=delay)
                break  # stop requested
            except TimeoutError:
                if not conn.registered:
                    delay = min(60.0, delay * 2)

    # --- outgoing relay ---------------------------------------------------------------

    async def _on_event(self, ev: dict[str, Any]) -> None:
        if ev.get("kind") != "message":
            return
        msg = ev.get("message") or {}
        meta = msg.get("meta") or {}
        if meta.get("from_bridge"):
            return  # injected from IRC: never echo it back
        text = msg.get("text") or ""
        if not text.strip():
            return
        irc_chan = self._roost_to_irc.get(msg.get("channel") or "")
        if not irc_chan:
            return
        author_type = msg.get("author_type")
        if author_type == "bird":
            bird_id = msg.get("author_id") or ""
            conn = self._conns.get(self._bird_nicks.get(bird_id, ""))
            if conn is not None:
                await conn.send_privmsg(irc_chan, text)
                return
            # no dedicated connection for that bird: relay with its display name
            relay = self._relay_conn()
            if relay is not None:
                name = msg.get("author_name") or bird_id or "bird"
                await relay.send_privmsg(irc_chan, f"{name}: {text}")
            return
        relay = self._relay_conn()
        if relay is None:
            return
        name = msg.get("author_name") or msg.get("author_id") or "roost"
        await relay.send_privmsg(irc_chan, f"{name}: {text}")

    # --- incoming messages ------------------------------------------------------------

    async def _handle_privmsg(self, irc_chan: str, nick: str, text: str) -> None:
        if not self._started or not self.cfg.allow_post:
            return
        if not nick or nick.lower() in self._own_nicks:
            return
        roost_channel = self._irc_to_roost(irc_chan)
        if not roost_channel:
            return
        clean = strip_irc_codes(text).strip()
        if not clean:
            return
        await self._inject(nick[:64], roost_channel, clean,
                           allow_commands=bool(self.cfg.allow_commands))

    async def _inject(self, nick: str, roost_channel: str, text: str, *,
                      allow_commands: bool) -> None:
        roost = self.roost
        if allow_commands and text.startswith("!"):
            from .auth import Identity
            ident = Identity(user_id=f"irc:{nick}", name=nick, role="member", source="bridge",
                             authenticated=True)
            await roost.post_message(text, author=nick, channel=roost_channel,
                                     author_type="human", identity=ident)
            return
        # plain-message path: a literal leading `!` is stored as text and never run
        mentions = roost._resolve_mentions(text)
        msg = roost.store.add_message(Message(
            channel=roost_channel, author_type="human", author_id=nick, author_name=nick,
            text=text, mentions=mentions, trigger="human",
            meta={"from_bridge": True, "irc_nick": nick}))
        from .core import _msg_dict
        await roost._emit_event("message", None, message=_msg_dict(msg))
        await self._trigger_mentions(mentions, text, nick)

    async def _trigger_mentions(self, mentions: list[str], text: str, source_name: str) -> None:
        import time as _time

        roost = self.roost
        for bid in mentions:
            if not roost.store.get_bird_row(bid):
                continue
            if roost.shifts.enabled and not roost.shifts.is_active_bird(bid):
                task = asyncio.create_task(roost.trigger_bird(
                    bid, reason="mentioned", trigger_text=text, source_name=source_name,
                    _guarded=True, task_id=roost.working_task_id(bid)))
                roost._bg_tasks.add(task)
                task.add_done_callback(roost._bg_tasks.discard)
                continue
            await roost._emit_event("trigger", bid, reason="mentioned", text=text[:300])
            roost._mention_chain[bid] = 0
            roost._mention_last[bid] = _time.monotonic()
            task = asyncio.create_task(roost.trigger_bird(
                bid, reason="mentioned", trigger_text=text, source_name=source_name,
                _guarded=True, task_id=roost.working_task_id(bid)))
            roost._bg_tasks.add(task)
            task.add_done_callback(roost._bg_tasks.discard)

    # --- status -----------------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        return {
            "enabled": bool(self.cfg.enabled),
            "kind": self.cfg.kind,
            "host": self.cfg.host,
            "port": int(self.cfg.port),
            "channels": dict(self.cfg.channels or {}),
            "nicks": dict(self._bird_nicks),
            "connected": {nick: bool(conn.connected) for nick, conn in self._conns.items()},
            "errors": dict(self._errors),
            "started": bool(self._started),
        }

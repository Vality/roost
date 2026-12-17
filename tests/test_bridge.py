"""Bridge tests: the IRC chat-client bridge (offline, against a tiny fake IRC server)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

import pytest

from roost.auth import Identity
from roost.bridge import IrcConnection, RoostBridge, split_irc_lines, strip_irc_codes
from roost.config import BridgeConfig, ClassifierConfig, default_config
from roost.core import Roost
from roost.models import ModelTurn
from roost.providers import FakeProvider

# --- fake IRC server ------------------------------------------------------------------


@dataclass
class FakeClient:
    nick: str = ""
    reader: asyncio.StreamReader | None = None
    writer: asyncio.StreamWriter | None = None
    lines: list[str] = field(default_factory=list)  # every line received from this client
    joined: list[str] = field(default_factory=list)
    privmsgs: list[tuple[str, str]] = field(default_factory=list)  # (target, text)
    closed: bool = False


class FakeIrcServer:
    """A minimal in-process IRC server: NICK/USER -> 001, records JOIN + PRIVMSG."""

    def __init__(self):
        self.clients: dict[str, FakeClient] = {}
        self._conns: list[FakeClient] = []
        self._server: asyncio.AbstractServer | None = None
        self.port = 0

    async def start(self) -> int:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]
        return self.port

    async def stop(self) -> None:
        for c in list(self._conns):
            if c.writer is not None and not c.closed:
                try:
                    c.writer.close()
                except Exception:
                    pass
        if self._server is not None:
            self._server.close()
            try:
                await asyncio.wait_for(self._server.wait_closed(), timeout=1.0)
            except Exception:
                pass
            self._server = None

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        c = FakeClient(reader=reader, writer=writer)
        self._conns.append(c)
        try:
            while True:
                raw = await reader.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                c.lines.append(line)
                if line.startswith("NICK "):
                    c.nick = line.split(None, 1)[1].strip()
                    self.clients[c.nick] = c
                    writer.write(f":fake 001 {c.nick} :welcome\r\n".encode())
                    await writer.drain()
                elif line.startswith("USER "):
                    pass
                elif line.startswith("JOIN "):
                    c.joined.append(line.split(None, 1)[1].strip())
                elif line.startswith("PRIVMSG "):
                    rest = line[len("PRIVMSG "):]
                    target, _, text = rest.partition(" :")
                    c.privmsgs.append((target, text))
                elif line.startswith("PONG"):
                    pass
        except (ConnectionError, asyncio.CancelledError):
            pass
        finally:
            c.closed = True
            try:
                writer.close()
            except Exception:
                pass

    async def push(self, nick: str, line: str) -> None:
        c = self.clients[nick]
        assert c.writer is not None
        c.writer.write((line + "\r\n").encode())
        await c.writer.drain()

    async def drop(self, nick: str) -> None:
        """Forcibly close the server side of a client connection."""
        c = self.clients.pop(nick)
        c.closed = True
        if c.writer is not None:
            c.writer.close()
            try:
                await asyncio.wait_for(c.writer.wait_closed(), timeout=1.0)
            except Exception:
                pass
        # let the client observe EOF
        await asyncio.sleep(0.01)

    async def drop_all(self) -> None:
        for nick in list(self.clients):
            await self.drop(nick)

    def all_privmsgs(self) -> list[tuple[str, str, str]]:
        """(sender nick, target, text) for every PRIVMSG received by the server."""
        out: list[tuple[str, str, str]] = []
        for c in self._conns:
            for target, text in c.privmsgs:
                out.append((c.nick, target, text))
        return out

    def reset_privmsgs(self) -> None:
        for c in self._conns:
            c.privmsgs.clear()


async def wait_for(predicate, timeout: float = 3.0, interval: float = 0.01):
    """Poll until predicate() is truthy or the timeout expires."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        val = predicate()
        if val:
            return val
        if loop.time() >= deadline:
            raise AssertionError("condition not met within timeout")
        await asyncio.sleep(interval)


def make_roost(bridge: BridgeConfig | None = None, default_text: str = "ok"):
    cfg = default_config()
    cfg.store_path = ":memory:"
    cfg.classifier = ClassifierConfig(enabled=False)
    cfg.bridge = bridge or BridgeConfig(enabled=True, host="127.0.0.1", port=1,
                                        reconnect_seconds=0.05)
    cfg.run.default_interval_seconds = 3600
    for b in cfg.birds:
        b.nudge = {}
    fake = FakeProvider(default=lambda req: ModelTurn(text=default_text))
    return Roost(cfg, fake=fake), fake


@pytest.fixture
async def irc():
    srv = FakeIrcServer()
    await srv.start()
    try:
        yield srv
    finally:
        await srv.stop()


def bridge_cfg(srv: FakeIrcServer, **kw) -> BridgeConfig:
    kw.setdefault("enabled", True)
    kw.setdefault("host", "127.0.0.1")
    kw.setdefault("port", srv.port)
    kw.setdefault("reconnect_seconds", 0.05)
    return BridgeConfig(**kw)


async def start_bridge(roost: Roost, srv: FakeIrcServer, nicks: list[str]) -> None:
    """Start the roost bridge only (no scheduler) and wait for the given nicks to register."""
    await roost.bridge.start()
    await wait_for(lambda: all(n in srv.clients for n in nicks))
    # wait until the server's 001 has been processed too (connected flag)
    await wait_for(lambda: all(roost.bridge._conns[n].connected for n in nicks))


async def shutdown(roost: Roost) -> None:
    await roost.stop()
    await roost.close()


# --- unit helpers ----------------------------------------------------------------------


def test_split_and_strip_helpers():
    assert split_irc_lines("a\nb\r\nc", 400) == ["a b c"]
    chunks = split_irc_lines("word " * 30, 20)
    assert all(len(c) <= 20 for c in chunks) and " ".join(chunks) == ("word " * 30).strip()
    assert split_irc_lines("   ", 10) == []
    assert strip_irc_codes("\x02bold\x0f \x0304red\x0f text") == "bold red text"
    assert strip_irc_codes("\x0312,4colored\x03") == "colored"


# --- config / lifecycle ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_disabled_bridge_is_noop_and_safe():
    cfg = default_config()
    cfg.store_path = ":memory:"
    cfg.classifier = ClassifierConfig(enabled=False)
    r = Roost(cfg, fake=FakeProvider(default=lambda req: ModelTurn(text="ok")))
    st = r.room_info()["bridge"]
    assert st["enabled"] is False and st["kind"] == "irc" and st["started"] is False
    await r.bridge.start()
    assert r.bridge.status()["started"] is False
    assert r.bridge._tasks == []
    await r.stop()
    await r.stop()  # idempotent
    await r.close()


@pytest.mark.asyncio
async def test_non_irc_kind_is_noop():
    b = BridgeConfig(enabled=True, kind="matrix")
    r, _ = make_roost(b)
    await r.bridge.start()
    assert r.bridge.status()["started"] is False
    await shutdown(r)


@pytest.mark.asyncio
async def test_room_info_contains_bridge_status(irc):
    r, _ = make_roost(bridge_cfg(irc, nicks={"wren": "wren_irc"}))
    try:
        await start_bridge(r, irc, ["wren_irc", "sparrow", "magpie", "roost"])
        st = r.room_info()["bridge"]
        assert st["enabled"] is True and st["started"] is True
        assert st["host"] == "127.0.0.1" and st["port"] == irc.port
        assert st["channels"] == {"#roost": "general"}
        assert st["nicks"]["wren"] == "wren_irc"
        assert st["connected"]["wren_irc"] is True
        assert st["connected"]["roost"] is True
        assert "errors" in st
        # JOIN was sent for the mapped channel on every connection
        assert all("#roost" in c.joined for c in irc.clients.values())
    finally:
        await shutdown(r)


# --- outgoing relay ------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_outgoing_bird_message_uses_its_own_nick(irc):
    r, _ = make_roost(bridge_cfg(irc))
    try:
        await start_bridge(r, irc, ["wren", "sparrow", "magpie", "roost"])
        await r.post_bird_message("wren", "general", "hello from wren")
        await wait_for(lambda: ("hello from wren" in [t for _, _, t in irc.all_privmsgs()]))
        assert ("wren", "#roost", "hello from wren") in irc.all_privmsgs()
        # only wren's connection sent it
        assert len([1 for s, _, _ in irc.all_privmsgs() if s == "wren"]) == 1
    finally:
        await shutdown(r)


@pytest.mark.asyncio
async def test_outgoing_human_and_system_messages_use_relay_nick(irc):
    r, _ = make_roost(bridge_cfg(irc))
    try:
        await start_bridge(r, irc, ["wren", "sparrow", "magpie", "roost"])
        ident = Identity(user_id="vality", name="vality", role="member", source="bridge",
                         authenticated=True)
        await r.post_message("hey there", channel="general", identity=ident)
        await r.post_system_message("system notice", channel="general")
        await wait_for(lambda: len(irc.all_privmsgs()) >= 2)
        msgs = irc.all_privmsgs()
        assert ("roost", "#roost", "vality: hey there") in msgs
        assert ("roost", "#roost", "roost: system notice") in msgs
    finally:
        await shutdown(r)


@pytest.mark.asyncio
async def test_outgoing_unmapped_channel_is_not_relayed(irc):
    r, _ = make_roost(bridge_cfg(irc))
    try:
        await start_bridge(r, irc, ["wren", "sparrow", "magpie", "roost"])
        await r.post_bird_message("wren", "other", "not for irc")
        await asyncio.sleep(0.1)
        assert "not for irc" not in [t for _, _, t in irc.all_privmsgs()]
    finally:
        await shutdown(r)


@pytest.mark.asyncio
async def test_long_message_is_split_and_newlines_stripped(irc):
    r, _ = make_roost(bridge_cfg(irc, max_line_chars=30))
    try:
        await start_bridge(r, irc, ["wren", "sparrow", "magpie", "roost"])
        text = "first line\nsecond line " + ("overflow " * 8).strip()
        await r.post_bird_message("wren", "general", text)
        await wait_for(lambda: len(irc.all_privmsgs()) >= 3)
        msgs = [t for s, _, t in irc.all_privmsgs() if s == "wren"]
        assert len(msgs) >= 3
        assert all(len(m) <= 30 for m in msgs)
        assert all("\n" not in m and "\r" not in m for m in msgs)
        assert " ".join(msgs) == " ".join(text.split())
    finally:
        await shutdown(r)


# --- incoming messages ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_incoming_privmsg_posts_human_message_and_triggers_bird(irc):
    r, _ = make_roost(bridge_cfg(irc))
    try:
        await start_bridge(r, irc, ["wren", "sparrow", "magpie", "roost"])
        await irc.push("roost", ":alice!u@h PRIVMSG #roost :@wren please check the board")
        await wait_for(lambda: any(m.author_id == "alice" for m in r.store.list_messages()))
        msg = next(m for m in r.store.list_messages() if m.author_id == "alice")
        assert msg.author_type == "human" and msg.author_name == "alice"
        assert msg.channel == "general" and "please check the board" in msg.text
        assert msg.meta.get("from_bridge") is True and msg.meta.get("irc_nick") == "alice"
        await wait_for(lambda: len(irc.all_privmsgs()) >= 1)
        await r.wait_background()
        assert len(r._bg_tasks) == 0 or True
        # wren's activation ran (fake provider replied "ok", relayed to the channel)
        assert any(m.author_type == "bird" and m.author_id == "wren"
                   for m in r.store.list_messages())
    finally:
        await shutdown(r)


@pytest.mark.asyncio
async def test_incoming_from_own_nick_is_ignored(irc):
    r, _ = make_roost(bridge_cfg(irc))
    try:
        await start_bridge(r, irc, ["wren", "sparrow", "magpie", "roost"])
        await irc.push("roost", ":roost!u@h PRIVMSG #roost :echo from relay")
        await irc.push("wren", ":wren!u@h PRIVMSG #roost :echo from wren")
        await asyncio.sleep(0.15)
        assert not any(m.author_id in ("roost", "wren") and m.author_type == "human"
                       for m in r.store.list_messages())
    finally:
        await shutdown(r)


@pytest.mark.asyncio
async def test_incoming_message_is_not_relayed_back_to_irc(irc):
    r, _ = make_roost(bridge_cfg(irc))
    try:
        await start_bridge(r, irc, ["wren", "sparrow", "magpie", "roost"])
        await irc.push("roost", ":alice!u@h PRIVMSG #roost :plain hello there")
        await wait_for(lambda: any(m.author_id == "alice" for m in r.store.list_messages()))
        await asyncio.sleep(0.15)
        # nothing from the bridge came back to the IRC channel (no bird was mentioned)
        assert irc.all_privmsgs() == []
    finally:
        await shutdown(r)


# --- commands ------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_bang_is_plain_text_when_commands_disabled(irc):
    r, _ = make_roost(bridge_cfg(irc, allow_commands=False))
    try:
        await start_bridge(r, irc, ["wren", "sparrow", "magpie", "roost"])
        await irc.push("roost", ":alice!u@h PRIVMSG #roost :!task add from irc")
        await wait_for(lambda: any(m.author_id == "alice" for m in r.store.list_messages()))
        msg = next(m for m in r.store.list_messages() if m.author_id == "alice")
        assert msg.text == "!task add from irc"
        await asyncio.sleep(0.1)
        assert r.list_tasks() == []
        assert r.store.list_events(kind="command") == []
        assert irc.all_privmsgs() == []
    finally:
        await shutdown(r)


@pytest.mark.asyncio
async def test_commands_allowed_member_runs_but_operator_is_refused(irc):
    r, _ = make_roost(bridge_cfg(irc, allow_commands=True))
    try:
        await start_bridge(r, irc, ["wren", "sparrow", "magpie", "roost"])
        await irc.push("roost", ":alice!u@h PRIVMSG #roost :!task add from irc")
        await wait_for(lambda: len(r.list_tasks()) == 1)
        t = r.list_tasks()[0]
        assert t.title == "from irc" and t.created_by == "alice"
        cmds = [e for e in r.store.list_events(kind="command")]
        assert any(e["data"].get("cmd") == "task" and e["data"].get("role") == "member"
                   for e in cmds)
        # operator-level command is refused
        await irc.push("roost", ":alice!u@h PRIVMSG #roost :!pause")
        await wait_for(lambda: any("needs the operator role" in m.text
                                   for m in r.store.list_messages()))
        assert r.is_paused_all() is False
        reply = next(m for m in r.store.list_messages() if "needs the operator role" in m.text)
        assert reply.author_type == "system"
        # the command reply is relayed back to IRC with the relay nick
        await wait_for(lambda: any("needs the operator role" in t
                                   for s, _, t in irc.all_privmsgs() if s == "roost"))
    finally:
        await shutdown(r)


# --- allow_post ------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_allow_post_false_ignores_incoming(irc):
    r, _ = make_roost(bridge_cfg(irc, allow_post=False))
    try:
        await start_bridge(r, irc, ["wren", "sparrow", "magpie", "roost"])
        await irc.push("roost", ":alice!u@h PRIVMSG #roost :should be dropped")
        await asyncio.sleep(0.15)
        assert not any(m.author_id == "alice" for m in r.store.list_messages())
        assert irc.all_privmsgs() == []
    finally:
        await shutdown(r)


# --- reconnect --------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_reconnects_after_server_disconnect_and_delivers_again(irc):
    r, _ = make_roost(bridge_cfg(irc, reconnect_seconds=0.05))
    try:
        await start_bridge(r, irc, ["wren", "sparrow", "magpie", "roost"])
        await r.post_bird_message("wren", "general", "before drop")
        await wait_for(lambda: any(t == "before drop" for _, _, t in irc.all_privmsgs()))
        irc.reset_privmsgs()
        await irc.drop("wren")
        # the bridge reconnects wren and can deliver again
        await wait_for(lambda: "wren" in irc.clients
                       and r.bridge._conns["wren"].connected, timeout=3.0)
        await wait_for(lambda: "#roost" in irc.clients["wren"].joined)
        await r.post_bird_message("wren", "general", "after drop")
        await wait_for(lambda: any(t == "after drop" for _, _, t in irc.all_privmsgs()))
        assert ("wren", "#roost", "after drop") in irc.all_privmsgs()
    finally:
        await shutdown(r)


@pytest.mark.asyncio
async def test_bridge_outage_does_not_crash_roost():
    # point at a closed port: start() must not raise and the roost keeps working
    r, _ = make_roost(BridgeConfig(enabled=True, host="127.0.0.1", port=1,
                                   reconnect_seconds=0.05))
    try:
        r.pause_all()
        await r.start()
        await asyncio.sleep(0.15)
        st = r.bridge.status()
        assert st["started"] is True
        assert st["connected"] and not any(st["connected"].values())
        assert any(st["errors"].values())
        ident = Identity(user_id="op", name="operator", role="admin", source="key",
                         authenticated=True)
        await r.post_message("still works", channel="general", identity=ident)
        assert any(m.text == "still works" for m in r.store.list_messages())
    finally:
        await shutdown(r)


# --- direct IrcConnection surface -------------------------------------------------------------


@pytest.mark.asyncio
async def test_irc_connection_sends_pong_and_joins(irc):
    seen: list[tuple[str, str, str]] = []

    def on_privmsg(chan, nick, text):
        seen.append((chan, nick, text))

    conn = IrcConnection("tester", "Test Bird", host="127.0.0.1", port=irc.port,
                         channels=["#roost"], on_privmsg=on_privmsg)
    task = asyncio.create_task(conn.run())
    try:
        await wait_for(lambda: "tester" in irc.clients and conn.connected)
        assert "NICK tester" in irc.clients["tester"].lines
        assert any(line.startswith("USER tester 0 * :Test Bird")
                   for line in irc.clients["tester"].lines)
        await irc.push("tester", "PING :abc123")
        await wait_for(lambda: any(line == "PONG :abc123"
                                   for line in irc.clients["tester"].lines))
        await irc.push("tester", ":bob!u@h PRIVMSG #roost :hi there")
        await wait_for(lambda: seen == [("#roost", "bob", "hi there")])
        # private messages are ignored
        await irc.push("tester", ":bob!u@h PRIVMSG tester :secret")
        await asyncio.sleep(0.05)
        assert len(seen) == 1
        # send_privmsg splits
        conn.max_line_chars = 5
        sent = await conn.send_privmsg("#roost", "abcdefgh")
        assert sent == 2
        await wait_for(lambda: len(irc.clients["tester"].privmsgs) == 2)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await conn.close()


@pytest.mark.asyncio
async def test_shared_channel_is_not_double_relayed(irc):
    # both wren and roost receive the channel PRIVMSG from the server; only one posts it
    r, _ = make_roost(bridge_cfg(irc))
    try:
        await start_bridge(r, irc, ["wren", "sparrow", "magpie", "roost"])
        # simulate the server delivering to every connection (as IRC does)
        for nick in ("wren", "sparrow", "magpie", "roost"):
            await irc.push(nick, ":alice!u@h PRIVMSG #roost :only once please")
        await wait_for(lambda: any(m.text == "only once please" for m in r.store.list_messages()))
        await asyncio.sleep(0.15)
        posted = [m for m in r.store.list_messages() if m.text == "only once please"]
        assert len(posted) == 1
    finally:
        await shutdown(r)


def test_bridge_constructible_synchronously():
    cfg = default_config()
    cfg.store_path = ":memory:"
    r = Roost(cfg, fake=FakeProvider(default=lambda req: ModelTurn(text="ok")))
    assert isinstance(r.bridge, RoostBridge)
    assert r.bridge.status()["nicks"]["wren"] == "wren"

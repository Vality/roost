"""Telegram bridge tests: the `kind: telegram` flavour of RoostBridge (offline, fake Bot API).

The fake is an httpx.MockTransport: it records every POST /bot<token>/<method> call and serves
getUpdates from a scripted queue (so the long-poll loop gets an immediate, empty answer instead
of hanging on a real socket).
"""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from roost.auth import Identity
from roost.bridge import RoostBridge
from roost.config import BridgeConfig, ClassifierConfig, default_config
from roost.core import Roost
from roost.models import ModelTurn
from roost.providers import FakeProvider

# --- fake Telegram Bot API ------------------------------------------------------------


class FakeTelegram:
    """Records Bot API calls; `pending` updates are handed out one batch per getUpdates."""

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []  # (method, payload)
        self.pending: list[dict] = []
        self.fail_next: str | None = None  # raise an HTTP error on this method once
        self.next_update_id = 700

    def push_message(self, chat_id: int, text: str, *, username: str = "alice",
                     first_name: str = "Alice", is_bot: bool = False) -> None:
        self.pending.append({
            "update_id": self.next_update_id,
            "message": {
                "message_id": self.next_update_id,
                "chat": {"id": chat_id, "type": "private"},
                "from": {"id": 4242, "username": username, "first_name": first_name,
                         "is_bot": is_bot},
                "text": text,
            },
        })
        self.next_update_id += 1

    def handler(self, request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        payload = json.loads(request.content or b"{}")
        self.calls.append((method, payload))
        if self.fail_next == method:
            self.fail_next = None
            return httpx.Response(500, json={"ok": False, "description": "boom"})
        if method == "getUpdates":
            batch, self.pending = self.pending, []
            return httpx.Response(200, json={"ok": True, "result": batch})
        if method == "sendMessage":
            return httpx.Response(201, json={"ok": True, "result": {"message_id": 1}})
        return httpx.Response(200, json={"ok": True, "result": True})

    def sent(self) -> list[dict]:
        return [p for m, p in self.calls if m == "sendMessage"]

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url="https://tg.test/botTOKEN",
                                 transport=httpx.MockTransport(self.handler))


async def wait_for(predicate, timeout: float = 3.0, interval: float = 0.005):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        val = predicate()
        if val:
            return val
        if loop.time() >= deadline:
            raise AssertionError("condition not met within timeout")
        await asyncio.sleep(interval)


def make_roost(**bridge_kw):
    cfg = default_config()
    cfg.store_path = ":memory:"
    cfg.classifier = ClassifierConfig(enabled=False)
    cfg.run.default_interval_seconds = 3600
    for b in cfg.birds:
        b.nudge = {}
    kw = {"enabled": True, "kind": "telegram", "token": "TOKEN",
          "chat_ids": {"-1001": "general"}, "poll_timeout_seconds": 0, **bridge_kw}
    cfg.bridge = BridgeConfig(**kw)
    fake = FakeProvider(default=lambda req: ModelTurn(text="ok"))
    return Roost(cfg, fake=fake), fake


async def start_tg(roost: Roost, tg: FakeTelegram) -> None:
    roost.bridge._http_client = tg.client()
    await roost.bridge.start()
    await wait_for(lambda: any(m == "getUpdates" for m, _ in tg.calls))


async def shutdown(roost: Roost) -> None:
    await roost.stop()
    await roost.close()


# --- lifecycle / config ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_telegram_start_polls_getupdates_with_token():
    tg = FakeTelegram()
    r, _ = make_roost()
    try:
        await start_tg(r, tg)
        st = r.bridge.status()
        assert st["started"] is True and st["kind"] == "telegram"
        assert st["chat_ids"] == {"-1001": "general"}
        assert st["errors"] == {}
        # the bot token is in the URL, the poll uses long-poll timeout from config
        assert tg.calls[0][0] == "getUpdates"
        assert tg.calls[0][1]["timeout"] == 0
        assert tg.calls[0][1]["offset"] == 0
        assert tg.calls[0][1]["allowed_updates"] == ["message"]
    finally:
        await shutdown(r)


@pytest.mark.asyncio
async def test_telegram_without_token_records_error_and_does_not_start():
    tg = FakeTelegram()
    r, _ = make_roost(token="")
    try:
        r.bridge._http_client = tg.client()
        await r.bridge.start()
        st = r.bridge.status()
        assert st["started"] is False
        assert "no token" in st["errors"]["telegram"]
        assert tg.calls == []
    finally:
        await shutdown(r)


@pytest.mark.asyncio
async def test_telegram_token_env_fallback(monkeypatch):
    monkeypatch.setenv("ROOST_TELEGRAM_TOKEN", "ENVTOKEN")
    r, _ = make_roost(token="")
    assert r.bridge._telegram_token() == "ENVTOKEN"
    await shutdown(r)


# --- inbound: Telegram -> roost ----------------------------------------------------------


@pytest.mark.asyncio
async def test_incoming_telegram_message_posts_human_message():
    tg = FakeTelegram()
    r, _ = make_roost()
    try:
        await start_tg(r, tg)
        tg.push_message(-1001, "hello from telegram")
        await wait_for(lambda: any(m.text == "hello from telegram"
                                   for m in r.store.list_messages()))
        msg = next(m for m in r.store.list_messages() if m.text == "hello from telegram")
        assert msg.channel == "general"
        assert msg.author_type == "human" and msg.author_id == "alice"
        assert msg.meta.get("from_bridge") is True
        assert msg.meta.get("telegram_nick") == "alice"
        # the offset advanced past the update we consumed
        await wait_for(lambda: any(p.get("offset") == 701
                                   for m, p in tg.calls if m == "getUpdates"))
    finally:
        await shutdown(r)


@pytest.mark.asyncio
async def test_incoming_telegram_message_without_username_uses_tg_chat_id_nick():
    tg = FakeTelegram()
    r, _ = make_roost()
    try:
        await start_tg(r, tg)
        tg.push_message(-1001, "no username here", username=None)
        await wait_for(lambda: any(m.text == "no username here"
                                   for m in r.store.list_messages()))
        msg = next(m for m in r.store.list_messages() if m.text == "no username here")
        # docs/user.md: the sender's username, or `tg<chat id>` when there is none
        assert msg.author_name == "tg-1001"
        assert msg.author_id == "tg-1001"
        assert msg.meta.get("telegram_nick") == "tg-1001"
    finally:
        await shutdown(r)


@pytest.mark.asyncio
async def test_incoming_telegram_mention_triggers_bird():
    tg = FakeTelegram()
    r, _ = make_roost()
    try:
        await start_tg(r, tg)
        tg.push_message(-1001, "@wren ping from telegram")
        await wait_for(lambda: any(m.text == "@wren ping from telegram"
                                   for m in r.store.list_messages()))
        msg = next(m for m in r.store.list_messages() if m.text == "@wren ping from telegram")
        assert "wren" in (msg.mentions or [])
    finally:
        await shutdown(r)


@pytest.mark.asyncio
async def test_incoming_telegram_from_unmapped_chat_or_bot_is_ignored():
    tg = FakeTelegram()
    r, _ = make_roost()
    try:
        await start_tg(r, tg)
        tg.push_message(-9999, "wrong chat")
        tg.push_message(-1001, "bot echo", username="somebot", is_bot=True)
        tg.push_message(-1001, "")  # empty text (photo caption-less)
        await asyncio.sleep(0.15)
        texts = [m.text for m in r.store.list_messages()]
        assert "wrong chat" not in texts and "bot echo" not in texts
        assert all(t.strip() for t in texts)
    finally:
        await shutdown(r)


@pytest.mark.asyncio
async def test_incoming_telegram_allow_post_false_ignores_messages():
    tg = FakeTelegram()
    r, _ = make_roost(allow_post=False)
    try:
        await start_tg(r, tg)
        tg.push_message(-1001, "should be dropped")
        await asyncio.sleep(0.15)
        assert not any(m.text == "should be dropped" for m in r.store.list_messages())
    finally:
        await shutdown(r)


@pytest.mark.asyncio
async def test_telegram_commands_allowed_uses_telegram_identity_prefix():
    tg = FakeTelegram()
    r, _ = make_roost(allow_commands=True)
    try:
        await start_tg(r, tg)
        tg.push_message(-1001, "!whoami")
        # a !command is handled by the command router: the reply is posted as a system
        # message naming the bridged identity, not stored as the raw command text.
        await wait_for(lambda: any("alice" in m.text and "member" in m.text
                                   for m in r.store.list_messages()))
        msg = next(m for m in r.store.list_messages() if "alice" in m.text and "member" in m.text)
        assert msg.author_type == "system"
    finally:
        await shutdown(r)


@pytest.mark.asyncio
async def test_telegram_command_reply_is_mirrored_back_to_the_chat():
    # docs/user.md: a plain bridged message is never echoed back, but the roost's reply
    # to a !command is a system message and IS mirrored to the chat as a bare line
    # (same as the IRC bridge; see tests/test_bridge.py).
    tg = FakeTelegram()
    r, _ = make_roost(allow_commands=True)
    try:
        await start_tg(r, tg)
        tg.push_message(-1001, "!whoami")
        await wait_for(lambda: any("alice" in m.text and "member" in m.text
                                   for m in r.store.list_messages()))
        await wait_for(lambda: any("alice" in p["text"] for p in tg.sent()))
        reply = next(p for p in tg.sent() if "alice" in p["text"])
        assert reply["chat_id"] == "-1001"
        assert not reply["text"].startswith("alice: ")  # system messages take the bare-line arm
    finally:
        await shutdown(r)


# --- outbound: roost -> Telegram ---------------------------------------------------------


@pytest.mark.asyncio
async def test_outgoing_bird_and_human_messages_are_sent_to_the_mapped_chat():
    tg = FakeTelegram()
    r, _ = make_roost()
    try:
        await start_tg(r, tg)
        await r.post_bird_message("wren", "general", "bird says hi")
        await wait_for(lambda: any(p["text"] == "Wren: bird says hi" for p in tg.sent()))
        ident = Identity(user_id="op", name="operator", role="admin", source="key",
                         authenticated=True)
        await r.post_message("human says hi", channel="general", identity=ident)
        await wait_for(lambda: any(p["text"] == "operator: human says hi" for p in tg.sent()))
        assert all(p["chat_id"] == "-1001" for p in tg.sent())
    finally:
        await shutdown(r)


@pytest.mark.asyncio
async def test_outgoing_telegram_message_is_not_echoed_back():
    tg = FakeTelegram()
    r, _ = make_roost()
    try:
        await start_tg(r, tg)
        tg.push_message(-1001, "round trip")
        await wait_for(lambda: any(m.text == "round trip" for m in r.store.list_messages()))
        await asyncio.sleep(0.15)
        # the injected message carries meta.from_bridge -> _on_event skips it
        assert not any("round trip" in p["text"] for p in tg.sent())
    finally:
        await shutdown(r)


@pytest.mark.asyncio
async def test_outgoing_unmapped_channel_is_not_sent():
    tg = FakeTelegram()
    r, _ = make_roost()
    try:
        await start_tg(r, tg)
        await r.post_bird_message("wren", "elsewhere", "not mapped")
        await asyncio.sleep(0.15)
        assert not any("not mapped" in p["text"] for p in tg.sent())
    finally:
        await shutdown(r)


# --- resilience ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_telegram_http_error_is_recorded_and_loop_survives():
    tg = FakeTelegram()
    r, _ = make_roost(reconnect_seconds=0.01)
    try:
        tg.fail_next = "getUpdates"
        await start_tg(r, tg)
        await wait_for(lambda: "telegram" in r.bridge.status()["errors"])
        assert "HTTPStatusError" in r.bridge.status()["errors"]["telegram"] or \
               "500" in r.bridge.status()["errors"]["telegram"]
        # the loop keeps polling after the error and recovers
        n = len([1 for m, _ in tg.calls if m == "getUpdates"])
        await wait_for(lambda: len([1 for m, _ in tg.calls if m == "getUpdates"]) > n)
        await wait_for(lambda: r.bridge.status()["errors"].get("telegram") is None)
        tg.push_message(-1001, "after recovery")
        await wait_for(lambda: any(m.text == "after recovery" for m in r.store.list_messages()))
    finally:
        await shutdown(r)


@pytest.mark.asyncio
async def test_telegram_bridge_constructible_synchronously():
    cfg = default_config()
    cfg.store_path = ":memory:"
    r = Roost(cfg, fake=FakeProvider(default=lambda req: ModelTurn(text="ok")))
    assert isinstance(r.bridge, RoostBridge)
    assert r.bridge.cfg.kind == "irc"  # default unchanged
    await shutdown(r)

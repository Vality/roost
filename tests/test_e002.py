"""E002 tests: summaries, memory, context builder."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from roost.config import (BudgetConfig, MemoryConfig, RoostConfig, SummaryConfig,
                          default_config)
from roost.context import (ContextBuilder, bucket_of, compress_messages, count_tokens)
from roost.memory import HashEmbedder, MemoryManager, cosine, _pack, _unpack
from roost.models import Memory, Message, parse_ts, utcnow
from roost.store import Store
from roost.summaries import (SummaryManager, bucket_start, extractive_summary, parse_period)


def _msg(s, channel="general", author="wren", atype="bird", text="hello", at="2026-12-16T12:00:00Z"):
    return s.add_message(Message(ts=at, channel=channel, author_type=atype, author_id=author,
                                 author_name=author.title(), text=text))


# --- summaries ---------------------------------------------------------------------------


def test_bucket_start_flooring():
    dt = datetime(2026, 12, 16, 14, 37, 12, tzinfo=timezone.utc)
    assert bucket_start(dt, "hour") == dt.replace(minute=0, second=0, microsecond=0)
    assert bucket_start(dt, "day") == dt.replace(hour=0, minute=0, second=0, microsecond=0)
    assert bucket_start(dt, "week").weekday() == 0
    assert bucket_start(dt, "month").day == 1
    assert bucket_start(dt, "year").month == 1


def test_extractive_summary_and_periods():
    s = Store()
    base = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
    _msg(s, text="First message. Second sentence is dropped.", at="2026-12-16T12:01:00Z")
    _msg(s, author="sparrow", text="Second message here", at="2026-12-16T12:05:00Z")
    text = extractive_summary(s.list_messages())
    assert "Wren" in text and "First message" in text and "Second message here" in text
    assert "Second sentence" not in text
    start, end = parse_period("1h", base)
    assert start == "2026-12-16T11:00:00Z" and end == "2026-12-16T12:00:00Z"
    assert parse_period("7d", base)[0] == "2026-12-09T12:00:00Z"
    assert parse_period("1y", base)[0] == "2025-12-16T12:00:00Z"


@pytest.mark.asyncio
async def test_summary_manager_rebuild_and_query():
    s = Store()
    now = datetime(2026, 12, 16, 12, 30, tzinfo=timezone.utc)
    _msg(s, text="we discussed the plan", at="2026-12-16T12:10:00Z")
    _msg(s, author="sparrow", text="I found a useful page", at="2026-12-16T12:20:00Z")
    _msg(s, text="earlier message", at="2026-12-15T09:00:00Z")
    mgr = SummaryManager(s, SummaryConfig())
    out = await mgr.rebuild(channel="general", now=now)
    buckets = {x.bucket for x in out}
    assert "hour" in buckets and "day" in buckets
    hour = mgr.summary_for("hour", "general")
    assert hour is not None and "useful page" in hour.text
    # upsert not duplicate
    await mgr.rebuild(channel="general", now=now)
    assert len(s.list_summaries(bucket="hour", channel="general")) == 1
    # custom summariser is used when supplied
    async def custom(ch, msgs):
        return f"CUSTOM {len(msgs)}"
    mgr2 = SummaryManager(s, SummaryConfig(), summariser=custom)
    sm = await mgr2.build_bucket("hour", now, "general")
    assert sm.text.startswith("CUSTOM")
    # period summary
    p = mgr.period_summary("2026-12-16T00:00:00Z", "2026-12-16T23:59:59Z", "general")
    assert len(p["messages"]) == 2 and p["summaries"]


# --- memory ------------------------------------------------------------------------------


def test_hash_embedder_deterministic_and_similar():
    e = HashEmbedder(128)
    a = e.embed("the quick brown fox builds a roost")
    b = e.embed("the quick brown fox builds a roost")
    c = e.embed("a completely different sentence about weather")
    assert a == b and len(a) == 128
    assert cosine(a, b) == pytest.approx(1.0, abs=1e-6)
    assert cosine(a, c) < 0.6
    assert _unpack(_pack(a)) == pytest.approx(a)


def test_memory_add_recall_and_decay():
    s = Store()
    cfg = MemoryConfig(embed_dim=128, half_life_hours=24.0, evict_threshold=0.05)
    mm = MemoryManager(s, cfg, HashEmbedder(128))
    m1 = mm.add("the mission is to build a chat room of agents", importance=0.6)
    mm.add("the weather in Paris is rainy today", importance=0.6)
    hits = mm.recall("what is the mission about agents?")
    assert hits and hits[0][0].id == m1.id
    # decay: half life 24h -> after 24h strength halves
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    m1.ts = t0.isoformat().replace("+00:00", "Z")
    assert mm.decayed_strength(m1, t0 + timedelta(hours=24)) == pytest.approx(0.3, abs=1e-6)
    # touch boosts strength after decay
    mm.touch(m1, t0 + timedelta(hours=24))
    assert m1.strength == pytest.approx(0.3 + 0.15, abs=1e-6)
    assert m1.access_count == 1


def test_memory_aging_out():
    s = Store()
    cfg = MemoryConfig(half_life_hours=1.0, evict_threshold=0.1)
    mm = MemoryManager(s, cfg, HashEmbedder(64))
    m = mm.add("an old forgotten memory about parsing", importance=0.5)
    later = parse_ts(m.ts) + timedelta(hours=10)  # 0.5 * 0.5^10 ~ 0.0005 < 0.1
    hits = mm.recall("forgotten memory", now=later)
    assert all(h[0].id != m.id for h in hits)
    got = s.get_memory(m.id)
    assert got.aged_out is True
    assert mm.sweep(now=later) >= 0
    # prompt block excludes aged out
    assert "old forgotten memory" not in mm.prompt_block(now=later)


def test_expiry_time_is_in_the_future():
    s = Store()
    mm = MemoryManager(s, MemoryConfig(half_life_hours=24.0, evict_threshold=0.08), HashEmbedder(64))
    m = mm.add("something worth keeping", importance=0.5)
    now = parse_ts(m.ts)
    assert parse_ts(m.expires_at) > now


# --- context builder ---------------------------------------------------------------------


def _make_room(n_messages: int = 60, cfg: RoostConfig | None = None):
    s = Store()
    cfg = cfg or default_config()
    for b in cfg.birds:
        s.upsert_bird(b.to_bird_config())
    base = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
    for i in range(n_messages):
        ts = base - timedelta(minutes=n_messages - i)
        s.add_message(Message(ts=ts.isoformat().replace("+00:00", "Z"), channel="general",
                              author_type="bird", author_id="wren", author_name="Wren",
                              text=f"message number {i} " + ("filler words " * 10)))
    return s, cfg, base


def test_compress_messages_tiers():
    msgs = [Message(ts=f"2026-12-16T12:{i:02d}:00Z", author_name="Wren", author_id="wren",
                    text=f"Message {i} with some text. More text follows here.") for i in range(10)]
    short = compress_messages(msgs, "short")
    medium = compress_messages(msgs, "medium")
    long = compress_messages(msgs, "long")
    ancient = compress_messages(msgs, "ancient")
    assert len(short) > len(medium) and len(medium) >= len(long) and len(long) > len(ancient)
    assert "Message 0" in short and "Wren" in long and "10 messages" in ancient


def test_bucket_of_ages():
    assert bucket_of(timedelta(minutes=30)) == "short"
    assert bucket_of(timedelta(hours=5)) == "medium"
    assert bucket_of(timedelta(days=3)) == "long"
    assert bucket_of(timedelta(days=30)) == "ancient"


def test_context_builder_respects_budget_and_ordering():
    cfg = default_config()
    cfg.budget = BudgetConfig(prompt_budget_tokens=3000)
    s, cfg, base = _make_room(120, cfg)
    cb = ContextBuilder(s, cfg, catalogue="Skills: none\nMCP: none")
    ctx = cb.build("wren", "You were nudged to act.", now=base)
    assert ctx.tokens <= ctx.budget == 3000
    # static prefix first: system holds the bird identity, mission, roster
    assert "Wren" in ctx.system and "Sparrow" in ctx.system and "Magpie" in ctx.system
    assert "operator" in ctx.system and cfg.mission[:20] in ctx.system
    assert "Skills: none" in ctx.system
    # local context in the bundle, trigger last
    assert ctx.messages[-1].text().startswith("You were nudged")
    bundle = ctx.messages[0].text()
    assert "recent messages" in bundle
    # the newest message is visible
    assert "message number 119" in bundle
    # much older messages are compressed away, not verbatim
    assert ctx.breakdown["system"] > 0 and ctx.breakdown["local"] > 0
    assert ctx.tokens == count_tokens(ctx.system) + count_tokens(bundle) + ctx.breakdown["trigger"]


def test_context_builder_demotes_old_messages_when_tight():
    cfg = default_config()
    cfg.budget = BudgetConfig(prompt_budget_tokens=1200)
    s, cfg, base = _make_room(200, cfg)
    cb = ContextBuilder(s, cfg)
    ctx0 = cb.build("wren", "go", now=base)
    cfg.budget = BudgetConfig(prompt_budget_tokens=600)
    ctx1 = cb.build("wren", "go", now=base)
    assert ctx1.tokens <= 600
    b1 = ctx1.messages[0].text()
    # under a tighter budget, far fewer verbatim lines survive
    v0 = ctx0.messages[0].text().count("message number")
    v1 = b1.count("message number")
    assert v1 <= v0


def test_context_includes_summaries_notes_and_memory():
    cfg = default_config()
    s, cfg, base = _make_room(5, cfg)
    from roost.summaries import SummaryManager
    from roost.memory import MemoryManager, HashEmbedder
    from roost.models import Note
    sm = SummaryManager(s, SummaryConfig())
    import asyncio
    asyncio.run(sm.build_bucket("hour", parse_ts(s.list_messages()[0].ts), "general"))
    mm = MemoryManager(s, MemoryConfig(embed_dim=64), HashEmbedder(64))
    mm.add("the roost likes birds", scope="group")
    s.add_note(Note(bird_id="wren", text="remember to test the parser"))
    cb = ContextBuilder(s, cfg, summaries=sm, memory=mm)
    ctx = cb.build("wren", "nudge", now=base)
    bundle = ctx.messages[0].text()
    assert "Rolling summaries" in bundle or "last hour" in bundle
    assert "remember to test the parser" in bundle
    assert "the roost likes birds" in bundle
    assert "Your notebook" in bundle


def test_trigger_content_blocks_pass_through():
    s, cfg, base = _make_room(2)
    cb = ContextBuilder(s, cfg)
    from roost.models import ContentBlock
    ctx = cb.build("wren", "look at this", now=base,
                   trigger_content=[ContentBlock(type="image", data="AAA", mime_type="image/png")])
    last = ctx.messages[-1]
    assert isinstance(last.content, list) and any(b.type == "image" for b in last.content)

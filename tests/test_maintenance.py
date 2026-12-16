"""Maintenance tests: summary roll-ups, memory aging, retention pruning."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from roost.config import ClassifierConfig, RetentionConfig, default_config
from roost.core import Roost
from roost.models import Memory, Message, ModelTurn, utcnow
from roost.providers import FakeProvider


def make_roost(tmp_path, **kw):
    cfg = default_config()
    cfg.store_path = str(tmp_path / "r.db")
    cfg.classifier = ClassifierConfig(enabled=False)
    cfg.run.default_interval_seconds = 3600
    for b in cfg.birds:
        b.nudge = {}
    for k, v in kw.items():
        setattr(cfg, k, v)
    return Roost(cfg, fake=FakeProvider(default=lambda req: ModelTurn(text="ok")))


@pytest.mark.asyncio
async def test_maintenance_rebuilds_summaries_and_ages_memories(tmp_path):
    r = make_roost(tmp_path)
    cfg = r.cfg
    cfg.memory.half_life_hours = 1.0
    r.memory.cfg.half_life_hours = 1.0
    now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
    for i in range(4):
        ts = (now - timedelta(minutes=10 - i)).isoformat().replace("+00:00", "Z")
        r.store.add_message(Message(ts=ts, channel="general", author_type="human",
                                    author_id="operator", author_name="operator",
                                    text=f"message {i} about the plan"))
    m = r.memory.add("an old memory", importance=0.5)
    # age it: pretend it was created 10 hours ago
    r.store.update_memory(m.id, strength=0.5)
    r.store._exec("UPDATE memories SET ts=? WHERE id=?", ((now - timedelta(hours=10)).isoformat(), m.id))
    out = await r.maintenance(now=now, force_summaries=True, force_prune=True)
    assert out["summaries"] >= 1
    assert out["aged_memories"] >= 1
    got = r.store.get_memory(m.id)
    assert got.aged_out is True
    assert any(s.bucket == "hour" for s in r.store.list_summaries())
    # throttled: a second immediate call rebuilds nothing new
    out2 = await r.maintenance(now=now)
    assert out2["summaries"] == 0


@pytest.mark.asyncio
async def test_retention_by_days_and_by_size(tmp_path):
    r = make_roost(tmp_path)
    now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
    old = (now - timedelta(days=30)).isoformat().replace("+00:00", "Z")
    r.store.add_message(Message(ts=old, channel="general", text="old message"))
    for i in range(5):
        r.store.add_message(Message(ts=utcnow(), channel="general", text=f"fresh {i}"))
    r.cfg.retention = RetentionConfig(retention_days=7)
    out = await r.maintenance(now=now, force_prune=True)
    assert out["pruned_messages"] == 1
    assert r.store.count_messages() == 5

    # size cap: set a tiny cap and ensure the oldest are dropped but the newest 50 kept
    for i in range(60):
        r.store.add_message(Message(ts=utcnow(), channel="general", text=f"bulk message {i} " * 20))
    r.cfg.retention = RetentionConfig(max_log_bytes=1, prune_batch=5)
    out2 = await r.maintenance(now=now, force_prune=True)
    assert out2["pruned_messages"] >= 1
    # never prunes below the keep-newest floor
    assert r.store.count_messages() == 50

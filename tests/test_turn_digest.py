"""Per-bird turn digests: persisted at the end of an activation and shown back to the
bird on its next activation as "your recent turns" (immediate context on top of the
rolling summaries + feed). Covers writing, injection, the N-turn cap, budget
truncation, the disabled config, and zone ordering.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from roost.config import BudgetConfig, ClassifierConfig, SandboxConfig, default_config
from roost.context import ContextBuilder
from roost.core import Roost
from roost.models import ModelTurn, ToolCall, TurnDigest, Usage
from roost.providers import FakeProvider
from roost.store import SCHEMA_VERSION, Store


def make_roost(script=None):
    cfg = default_config()
    cfg.store_path = ":memory:"
    cfg.sandbox = SandboxConfig(profile="none", timeout_seconds=10)
    cfg.classifier = ClassifierConfig(enabled=False)
    cfg.run.default_interval_seconds = 3600
    for b in cfg.birds:
        b.nudge = {}
    fake = FakeProvider(script=script)
    return Roost(cfg, fake=fake), fake


def _digest(bird="wren", ts="2027-01-02T04:00:00Z", step="did a thing", **kw):
    return TurnDigest(bird_id=bird, ts=ts, trigger=kw.pop("trigger", "nudge"),
                      outcome=kw.pop("outcome", "done"), turns=kw.pop("turns", 2),
                      tool_calls=kw.pop("tool_calls", 3), tools=kw.pop("tools", ["say"]),
                      posts=kw.pop("posts", ["hello"]), task_changes=kw.pop("task_changes", []),
                      next_step=step, **kw)


# --- store -------------------------------------------------------------------------------


def test_store_turn_digest_round_trip_and_prune():
    s = Store()
    assert SCHEMA_VERSION == 6
    for i in range(5):
        s.add_turn_digest(_digest(ts=f"2027-01-02T04:0{i}:00Z", step=f"step {i}",
                                  task_changes=[f"task_update #{i} -> done"]))
    digs = s.list_turn_digests("wren")
    assert len(digs) == 5 and [d.next_step for d in digs] == [f"step {i}" for i in range(5)]
    assert digs[-1].task_changes == ["task_update #4 -> done"]
    assert digs[-1].tools == ["say"] and digs[-1].posts == ["hello"]
    # newest-N limit returns in chronological order
    last2 = s.list_turn_digests("wren", limit=2)
    assert [d.next_step for d in last2] == ["step 3", "step 4"]
    assert s.list_turn_digests("wren", limit=0) == []
    # a different bird's digests are separate
    assert s.list_turn_digests("sparrow") == []
    # bounded: adding beyond TURN_DIGEST_KEEP prunes the oldest
    for i in range(Store.TURN_DIGEST_KEEP):
        s.add_turn_digest(_digest(ts="2027-01-02T05:00:00Z", step=f"many {i}"))
    kept = s.list_turn_digests("wren")
    assert len(kept) == Store.TURN_DIGEST_KEEP
    assert kept[-1].next_step == f"many {Store.TURN_DIGEST_KEEP - 1}"
    assert all(d.next_step != "step 0" for d in kept)
    s.close()


# --- written at the end of an activation -------------------------------------------------


@pytest.mark.asyncio
async def test_digest_written_when_activation_ends():
    r, _ = make_roost(script=[
        ModelTurn(tool_calls=[ToolCall(id="c1", name="say",
                                        arguments={"text": "looking at the sidebar"})],
                  stop_reason="tool_use", usage=Usage(10, 5)),
        ModelTurn(tool_calls=[ToolCall(id="c2", name="task_add",
                                        arguments={"title": "Fix sidebar"})],
                  stop_reason="tool_use", usage=Usage(10, 5)),
        ModelTurn(text="sidebar fix next", usage=Usage(10, 5)),
    ])
    res = await r.trigger_bird("wren", reason="nudge")
    assert res.outcome == "done"
    digs = r.store.list_turn_digests("wren")
    assert len(digs) == 1
    d = digs[0]
    assert d.bird_id == "wren" and d.trigger == "nudge" and d.outcome == "done"
    assert d.turns == 3 and d.tool_calls == 2
    assert "say" in d.tools and "task_add" in d.tools
    assert any("task_add #" in t for t in d.task_changes)
    assert d.posts and "looking at the sidebar" in d.posts[0]
    assert d.next_step == "sidebar fix next"


@pytest.mark.asyncio
async def test_second_activation_writes_a_second_digest_and_sees_the_first():
    r, fake = make_roost(script=[ModelTurn(text="first result", usage=Usage(5, 5)),
                                 ModelTurn(text="second result", usage=Usage(5, 5))])
    await r.trigger_bird("wren", reason="nudge")
    await r.trigger_bird("wren", reason="nudge")
    digs = r.store.list_turn_digests("wren")
    assert len(digs) == 2 and digs[0].next_step == "first result"
    # the second activation's prompt carried the first turn's digest
    second_prompt = fake.calls[-1].messages[0].text()
    assert "your recent turns" in second_prompt and "first result" in second_prompt


# --- prompt injection + ordering ---------------------------------------------------------


def test_digest_injected_in_bundle_not_in_static_system_and_ordered_at_tail():
    s, cfg = _room_with_bird()
    s.add_turn_digest(_digest(step="where I left off"))
    s.update_bird_state("wren", state="thinking", last_active_at="2027-01-02T03:59:00Z")
    cb = ContextBuilder(s, cfg)
    ctx = cb.build("wren", "nudge", now=datetime(2027, 1, 2, 5, 0, tzinfo=UTC))
    bundle = ctx.messages[0].text()
    assert "--- your recent turns" in bundle
    assert "where I left off" in bundle and "woke: nudge" in bundle
    # never in the static (cacheable) system zone
    assert "your recent turns" not in ctx.system
    assert ctx.breakdown["turn_digest"] > 0 and ctx.zone_text["turn_digest"]
    # at the tail, after the local feed, before the live state line
    assert bundle.index("Conversation so far") < bundle.index("your recent turns")
    assert "Live state of the birds" in bundle
    assert bundle.index("your recent turns") < bundle.index("Live state of the birds")


def _room_with_bird(seed_messages=3):
    s = Store()
    cfg = default_config()
    for b in cfg.birds:
        s.upsert_bird(b.to_bird_config())
    for i in range(seed_messages):
        from roost.models import Message
        s.add_message(Message(ts=f"2027-01-02T04:0{i}:00Z", channel="general",
                              author_type="human", author_id="operator", author_name="operator",
                              text=f"message {i}"))
    return s, cfg


def test_turn_cap_only_shows_the_last_n_digests():
    s, cfg = _room_with_bird()
    for i in range(5):
        s.add_turn_digest(_digest(ts=f"2027-01-02T04:0{i}:00Z", step=f"turn-step-{i}"))
    cfg.budget = BudgetConfig(prompt_budget_tokens=20000, turn_digest_turns=2)
    cb = ContextBuilder(s, cfg)
    ctx = cb.build("wren", "nudge", now=datetime(2027, 1, 2, 5, 0, tzinfo=UTC))
    b = ctx.messages[0].text()
    assert "turn-step-4" in b and "turn-step-3" in b
    assert "turn-step-2" not in b and "turn-step-0" not in b
    assert "your recent turns (2," in b


def test_budget_truncation_drops_oldest_digests_whole():
    s, cfg = _room_with_bird()
    long_post = "the quick brown fox jumps over the lazy dog " * 8
    for i in range(3):
        s.add_turn_digest(_digest(ts=f"2027-01-02T04:0{i}:00Z", step=f"step-{i}",
                                  posts=[long_post]))
    # a small digest budget: 3 digests cannot fit, the oldest is dropped whole
    cfg.budget = BudgetConfig(prompt_budget_tokens=3000, turn_digest_turns=3,
                              turn_digest_pct=0.06)
    cb = ContextBuilder(s, cfg)
    text = cb.turn_digest_zone("wren", 3, max(40, int(3000 * 0.06)))
    assert "step-2" in text and "step-0" not in text
    # never cut mid-digest: every kept digest still has its header line
    assert text.count("woke: nudge") == text.count("[2027-01-02")
    # the whole build stays inside the budget
    ctx = cb.build("wren", "nudge", now=datetime(2027, 1, 2, 5, 0, tzinfo=UTC))
    assert ctx.tokens <= ctx.budget


def test_disabled_turn_digests_leave_the_prompt_unchanged():
    s, cfg = _room_with_bird()
    s.add_turn_digest(_digest(step="should not appear"))
    cfg.budget = BudgetConfig(prompt_budget_tokens=20000, turn_digest_turns=0)
    cb = ContextBuilder(s, cfg)
    ctx = cb.build("wren", "nudge", now=datetime(2027, 1, 2, 5, 0, tzinfo=UTC))
    b = ctx.messages[0].text()
    assert "your recent turns" not in b and "should not appear" not in b
    assert ctx.breakdown["turn_digest"] == 0 and ctx.zone_text["turn_digest"] == ""
    # the digest zone is a no-op when disabled
    assert cb.turn_digest_zone("wren", 0, 1000) == ""


def test_turn_digest_zone_empty_when_no_digests():
    s, cfg = _room_with_bird()
    cb = ContextBuilder(s, cfg)
    assert cb.turn_digest_zone("wren", 3, 1000) == ""
    ctx = cb.build("wren", "nudge", now=datetime(2027, 1, 2, 5, 0, tzinfo=UTC))
    assert "your recent turns" not in ctx.messages[0].text()

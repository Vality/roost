"""Sprint 4 (v0.6.0): memory/notes/summaries QOL — recall quality, summary length, aging."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from roost.config import MemoryConfig, SummaryConfig, default_config
from roost.context import ContextBuilder, count_tokens
from roost.memory import HashEmbedder, MemoryManager, NullEmbedder, _words
from roost.models import Message, Note, parse_ts
from roost.store import Store
from roost.summaries import extractive_summary


def _msg(text: str, at: str = "2026-12-16T12:00:00Z", author: str = "wren",
         atype: str = "bird") -> Message:
    return Message(ts=at, channel="general", author_type=atype, author_id=author,
                   author_name=author.title(), text=text)


# --- memory recall ------------------------------------------------------------------------


def test_words_helper_drops_trigrams():
    assert _words("Hello, World! 42") == ["hello", "world", "42"]
    # no 3-char fragments such as "^he" / "hel"
    assert all(not w.startswith("^") for w in _words("hello there"))


def test_keyword_overlap_uses_word_tokens_only():
    s = Store()
    cfg = MemoryConfig(embed_dim=128, embed_provider="none")
    mm = MemoryManager(s, cfg, NullEmbedder())
    a = mm.add("the mission is to build a chat room of agents", importance=0.6)
    # unrelated text whose trigrams happen to share fragments with the query
    b = mm.add("the xyzzy zork quux blorp", importance=0.6)
    hits = mm.recall("mission agents room")
    assert hits and hits[0][0].id == a.id
    assert all(h[0].id != b.id for h in hits)


def test_recall_deterministic_tie_breaker():
    s = Store()
    cfg = MemoryConfig(embed_dim=64, embed_provider="none")
    mm = MemoryManager(s, cfg, NullEmbedder())
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    m1 = mm.add("same topic alpha", importance=0.5)
    m2 = mm.add("same topic beta", importance=0.9)
    m3 = mm.add("same topic gamma", importance=0.5)
    for m in (m1, m2, m3):
        m.ts = t0.isoformat().replace("+00:00", "Z")
        s.update_memory(m.id, strength=0.5)
        m.strength = 0.5
    now = t0 + timedelta(hours=1)
    # equal keyword score -> higher importance wins, then newer id
    h1 = [(m.id, round(sc, 6)) for m, sc in mm.recall("topic", now=now)]
    h2 = [(m.id, round(sc, 6)) for m, sc in mm.recall("topic", now=now)]
    assert h1 == h2
    assert h1[0][0] == m2.id
    # remaining two: same score/importance/ts -> id tie-break, stable descending
    if len(h1) >= 3:
        assert [i for i, _ in h1[1:3]] == [m3.id, m1.id]


def test_prompt_block_format_has_no_score_noise():
    s = Store()
    mm = MemoryManager(s, MemoryConfig(embed_dim=64), HashEmbedder(64))
    mm.add("the roost likes birds", importance=0.8)
    mm.add("keep the feeder full", importance=0.6)
    block = mm.prompt_block()
    assert "the roost likes birds" in block and "keep the feeder full" in block
    assert "(" not in block and "0." not in block
    assert all(ln.startswith("- ") for ln in block.splitlines())


def test_prompt_block_sorted_by_strength_then_importance():
    s = Store()
    cfg = MemoryConfig(embed_dim=64, half_life_hours=24.0, evict_threshold=0.05)
    mm = MemoryManager(s, cfg, HashEmbedder(64))
    hi = mm.add("important thing", importance=0.9)
    lo = mm.add("low thing", importance=0.4)
    s.update_memory(hi.id, strength=0.9)
    s.update_memory(lo.id, strength=0.4)
    block = mm.prompt_block()
    assert block.splitlines()[0].endswith("important thing")


def test_aging_still_evicts_on_recall():
    s = Store()
    cfg = MemoryConfig(half_life_hours=1.0, evict_threshold=0.1)
    mm = MemoryManager(s, cfg, HashEmbedder(64))
    m = mm.add("an old forgotten memory about parsing", importance=0.5)
    later = parse_ts(m.ts) + timedelta(hours=10)
    hits = mm.recall("forgotten memory", now=later)
    assert all(h[0].id != m.id for h in hits)
    assert s.get_memory(m.id).aged_out is True
    assert "old forgotten memory" not in mm.prompt_block(now=later)


# --- summaries -----------------------------------------------------------------------------


def test_extractive_summary_dedupes_consecutive_near_duplicates():
    msgs = [
        _msg("the plan is to ship the widget to everyone today", at="2026-12-16T12:00:00Z"),
        _msg("the plan is to ship the widget to everyone today", at="2026-12-16T12:01:00Z"),
        _msg("the plan is to ship the widget to everyone today!", at="2026-12-16T12:02:00Z"),
        _msg("a completely different point about budgets", at="2026-12-16T12:03:00Z"),
    ]
    out = extractive_summary(msgs)
    assert out.count("ship the widget") == 1
    assert "completely different point" in out


def test_extractive_summary_skips_punctuation_only_lines():
    msgs = [
        _msg("real content here", at="2026-12-16T12:00:00Z"),
        _msg("!!! ...", at="2026-12-16T12:01:00Z"),
        _msg("   ", at="2026-12-16T12:02:00Z"),
        _msg("more real content", at="2026-12-16T12:03:00Z"),
    ]
    out = extractive_summary(msgs)
    assert "real content here" in out and "more real content" in out
    assert "!!!" not in out


def test_extractive_summary_tail_keeps_more_on_overflow():
    msgs = [_msg(f"unique message number {i} with padding words here",
                 at=f"2026-12-16T12:{i % 60:02d}:00Z") for i in range(120)]
    out = extractive_summary(msgs, max_chars=600)
    assert len(out) <= 600
    assert "\n...\n" in out
    # the tail (most recent) is kept in full proportionally more than the head
    head, tail = out.split("\n...\n", 1)
    assert len(tail) > len(head)
    assert "message number 119" in out
    assert "message number 0 " in head


def test_extractive_summary_non_empty_for_normal_input():
    msgs = [_msg("hello there", at="2026-12-16T12:00:00Z")]
    out = extractive_summary(msgs, 2000)
    assert out and "hello there" in out
    # all-punctuation input degrades gracefully rather than crashing
    assert isinstance(extractive_summary([_msg("...", at="2026-12-16T12:00:00Z")]), str)


# --- context notes/memories zones ----------------------------------------------------------


def _builder(memory: MemoryManager | None = None) -> tuple[ContextBuilder, Store]:
    s = Store()
    cfg = default_config()
    cb = ContextBuilder(s, cfg, summaries=None, memory=memory)
    return cb, s


def test_notes_zone_truncates_to_280_and_adds_age_marker():
    cb, s = _builder()
    long_text = "word " * 120  # 600 chars
    s.add_note(Note(bird_id="wren", text=long_text, ts="2026-12-16T12:00:00Z"))
    s.add_note(Note(bird_id="wren", text="short note",
                    ts=datetime.now(UTC).isoformat().replace("+00:00", "Z")))
    out = cb.notes_zone("wren", 100_000)
    lines = [ln for ln in out.splitlines() if ln.startswith("- ")]
    assert len(lines) == 2
    assert all("[" in ln and "ago]" in ln for ln in lines)
    # the long note's body (after the "- [age] " marker) is capped at 280 chars
    body = lines[0].split("] ", 1)[1]
    assert len(body) <= 280
    assert lines[1].endswith("short note")


def test_notes_zone_respects_budget_without_cutting_lines():
    cb, s = _builder()
    for i in range(10):
        s.add_note(Note(bird_id="wren", text=f"note number {i} with some words to fill space"))
    out = cb.notes_zone("wren", 40)
    assert count_tokens(out) <= 40
    for ln in out.splitlines()[1:]:
        assert ln.startswith("- ")
        assert ln.endswith("space")  # whole note, no mid-line cut
        assert "..." not in ln
    # the newest note is kept
    assert "note number 9" in out


def test_memories_zone_keeps_whole_lines_within_budget():
    s = Store()
    mm = MemoryManager(s, MemoryConfig(embed_dim=64), HashEmbedder(64))
    for i in range(12):
        mm.add(f"memory item number {i} with a fair amount of text " + "x " * 20, importance=0.8)
    cb, _ = _builder(memory=mm)
    full = cb.memories_zone("wren", 100_000)
    lines = full.splitlines()
    assert lines[0] == "Shared long-term memory of the roost:"
    budget = max(30, count_tokens(full) // 3)
    out = cb.memories_zone("wren", budget)
    assert count_tokens(out) <= budget
    out_lines = out.splitlines()
    assert out_lines[0] == "Shared long-term memory of the roost:"
    for ln in out_lines[1:]:
        assert ln in lines  # every kept line is a whole line from the full block
        assert ln.startswith("- ")
        assert ln.endswith("x ") and "..." not in ln


def test_memories_zone_includes_personal_heading():
    s = Store()
    mm = MemoryManager(s, MemoryConfig(embed_dim=64), HashEmbedder(64))
    mm.add("personal fact about me", scope="bird:wren", importance=0.9)
    cb, _ = _builder(memory=mm)
    out = cb.memories_zone("wren", 100_000)
    assert "Your personal memories:" in out
    assert "personal fact about me" in out
    assert "Shared long-term memory of the roost:" not in out


def test_summary_config_default_max_chars_unchanged():
    assert SummaryConfig().max_chars == 2000

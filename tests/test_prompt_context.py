"""Prompt/context research items (#177, #178, #179, #181, #182, #183).

Covers: author role/kind + full-date message rendering (verbatim + compressed buckets
+ summary attribution), the board-as-source-of-truth preamble lines, the "new since your
last activation" block, the three-tier static system ordering, the bundle ordered by
rate of change, and absolute-epoch compression tiers.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from roost.auth import AuthManager
from roost.config import MemoryConfig, SummaryConfig, default_config
from roost.context import (
    DEFAULT_PREAMBLE,
    ContextBuilder,
    bucket_epoch,
    bucket_of,
    compress_messages,
)
from roost.memory import HashEmbedder, MemoryManager
from roost.models import Message, Note, Task
from roost.store import Store
from roost.summaries import SUMMARY_SYSTEM_PROMPT, SummaryManager, extractive_summary


def _room():
    s = Store()
    cfg = default_config()
    for b in cfg.birds:
        s.upsert_bird(b.to_bird_config())
    AuthManager(s).register_with_password("operator", "pw", "admin")
    return s, cfg


# --- #177: author role/kind + date on messages ------------------------------------------


def test_verbatim_and_short_bucket_lines_carry_date_and_author_kind():
    s, cfg = _room()
    base = datetime(2026, 12, 31, 1, 30, tzinfo=UTC)
    s.add_message(Message(ts="2026-12-31T01:24:00Z", channel="general", author_type="human",
                          author_id="operator", author_name="operator", text="fix the sidebar"))
    s.add_message(Message(ts="2026-12-31T01:26:00Z", channel="general", author_type="bird",
                          author_id="wren", author_name="Wren", text="on it"))
    cb = ContextBuilder(s, cfg)
    ctx = cb.build("wren", "nudge", now=base)
    bundle = ctx.messages[0].text()
    # operator: full date + (human, admin); bird: (bird)
    assert "[2026-12-31 01:24] operator (human, admin): fix the sidebar" in bundle
    assert "[2026-12-31 01:26] Wren (bird): on it" in bundle

    # the short compressed bucket uses the same line shape
    msgs = [Message(ts="2026-12-31T01:00:00Z", channel="general", author_type="human",
                    author_id="operator", author_name="operator", text="older request. More.")]
    short = compress_messages(msgs, "short", role_lookup={"operator": "admin"})
    assert "[2026-12-31 01:00] operator (human, admin): older request." in short
    # a plain member is tagged member, a system post system
    sysh = compress_messages([Message(ts="2026-12-31T01:00:00Z", author_type="system",
                                     author_name="roost", text="started")], "short")
    assert "roost (system):" in sysh


def test_member_author_renders_member_tag():
    s, cfg = _room()
    AuthManager(s).register_with_password("alice", "pw", "member")
    s.add_message(Message(ts="2026-12-31T01:24:00Z", channel="general", author_type="human",
                          author_id="alice", author_name="alice", text="hello"))
    cb = ContextBuilder(s, cfg)
    ctx = cb.build("wren", "nudge", now=datetime(2026, 12, 31, 1, 30, tzinfo=UTC))
    assert "alice (human, member): hello" in ctx.messages[0].text()


def test_summary_attribution_instruction_and_extractive_tag():
    # the model-summariser prompt demands attribution of critical events
    p = SUMMARY_SYSTEM_PROMPT.lower()
    assert "attribution" in p and "operator" in p and "who" in p
    msgs = [Message(ts="2026-12-31T01:00:00Z", author_type="human", author_id="operator",
                    author_name="operator", text="please add a tab bar."),
            Message(ts="2026-12-31T01:01:00Z", author_type="bird", author_id="wren",
                    author_name="Wren", text="Wren will take it.")]
    out = extractive_summary(msgs)
    assert "operator (human)" in out and "Wren (bird)" in out


# --- #178: board-as-source-of-truth preamble lines --------------------------------------


def test_preamble_board_is_source_of_truth_and_old_messages_are_records():
    p = DEFAULT_PREAMBLE
    assert "source of truth for ownership and status" in p
    assert "board wins" in p
    assert "older than an hour is a record of a past moment, not" in p
    assert "re-read it with `task_list`" in p
    # existing advice kept intact
    assert "Look at what changed since your last activation" in p
    assert "How the room works" in p


# --- #179: new since your last activation -----------------------------------------------


def test_new_since_block_lists_new_human_messages_and_board_changes():
    s, cfg = _room()
    base = datetime(2026, 12, 31, 1, 30, tzinfo=UTC)
    # last activation was at 01:20; a human message at 01:24 and a task change after that
    s.update_bird_state("wren", last_active_at="2026-12-31T01:20:00Z")
    s.add_message(Message(ts="2026-12-31T01:10:00Z", channel="general", author_type="human",
                          author_id="operator", author_name="operator", text="old human msg"))
    s.add_message(Message(ts="2026-12-31T01:24:00Z", channel="general", author_type="human",
                          author_id="operator", author_name="operator", text="new human msg"))
    s.add_message(Message(ts="2026-12-31T01:25:00Z", channel="general", author_type="bird",
                          author_id="sparrow", author_name="Sparrow", text="bird chatter"))
    s.add_task(Task(title="Fix sidebar", assignee="wren", status="todo"))
    s.update_task(1, status="in_progress")
    cb = ContextBuilder(s, cfg)
    ctx = cb.build("wren", "nudge", now=base)
    bundle = ctx.messages[0].text()
    assert "--- new since your last activation ---" in bundle
    assert "New human messages since your last activation (1):" in bundle
    assert "operator (human, admin): new human msg" in bundle
    assert "old human msg" not in bundle.split("--- new since your last activation ---")[1]
    assert "Board changes since your last activation" in bundle and "#1 in_progress @wren" in bundle
    # placed LAST, right before the state line
    assert bundle.rstrip().split("\n\n")[-1].startswith("--- new since")
    assert ctx.breakdown["new_since"] > 0 and ctx.zone_text["new_since"]


def test_new_since_board_diff_prefers_the_birds_own_tasks_over_the_cap():
    """#192: the 10-row board-diff cap must not drop this bird's own task in favour of
    unrelated higher-priority churn."""
    s, cfg = _room()
    base = datetime(2026, 12, 31, 1, 50, tzinfo=UTC)
    s.update_bird_state("wren", last_active_at="2026-12-31T01:20:00Z")
    # 14 unrelated p1 tasks (rook's), all changed after wren's last activation
    for i in range(14):
        s.add_task(Task(title=f"rook p1 task {i}", assignee="rook", status="todo", priority=1))
        s.update_task(i + 1, status="in_progress")
    # wren's own low-priority task, also changed after it
    own = s.add_task(Task(title="wren own low prio task", assignee="wren", status="todo",
                          priority=3))
    s.update_task(own.id, status="in_progress")
    cb = ContextBuilder(s, cfg)
    ctx = cb.build("wren", "nudge", now=base)
    ns = ctx.zone_text["new_since"]
    assert "Board changes since your last activation (15):" in ns
    assert f"#{own.id} in_progress @wren" in ns
    # own task is ranked first, not merely present somewhere
    board_lines = [ln for ln in ns.splitlines() if ln.strip().startswith("#")]
    assert board_lines[0].strip().startswith(f"#{own.id} ")
    # the cap still applies: 10 rows shown out of 15 changes
    assert len(board_lines) == 10


def test_new_since_board_diff_ranks_unrelated_rows_most_recent_first():
    """#192: among rows that are NOT this bird's own, the freshest change must win the
    10-row cap — a stale unrelated row must not crowd out a newer one."""
    s, cfg = _room()
    base = datetime(2026, 12, 31, 1, 55, tzinfo=UTC)
    s.update_bird_state("wren", last_active_at="2026-12-31T01:20:00Z")
    # 12 unrelated rook tasks changed after wren's last activation; ids ascend with
    # recency so list_tasks() order (by id) is the OPPOSITE of updated_at order.
    # (updated_at is set at insert: update_task() always stamps utcnow() itself.)
    ids = []
    for i in range(12):
        t = s.add_task(Task(title=f"rook task {i}", assignee="rook", status="in_progress",
                            priority=1, updated_at=f"2026-12-31T01:{21 + i}:00Z"))
        ids.append(t.id)
    cb = ContextBuilder(s, cfg)
    ns = cb.build("wren", "nudge", now=base).zone_text["new_since"]
    board_lines = [ln.strip() for ln in ns.splitlines() if ln.strip().startswith("#")]
    assert len(board_lines) == 10
    # the 10 most recent (ids 3..12) are shown, the 2 oldest (ids 1, 2) are cut
    assert board_lines[0].startswith(f"#{ids[-1]} ")
    shown = {int(ln.split()[0].lstrip("#")) for ln in board_lines}
    assert shown == set(ids[-10:])
    assert ids[0] not in shown and ids[1] not in shown


def test_new_since_board_diff_own_boost_is_bounded():
    """#192: the own-task boost must not be absolute — a burst of own changes may not
    push every other bird's change out of the 10-row block (mirror of the original bug)."""
    s, cfg = _room()
    s.update_bird_state("wren", last_active_at="2026-12-31T01:20:00Z")
    for i in range(12):
        s.add_task(Task(title=f"wren own {i}", assignee="wren", status="in_progress",
                        priority=3, updated_at=f"2026-12-31T01:{21 + i}:00Z"))
    other = s.add_task(Task(title="rook urgent", assignee="rook", status="in_progress",
                            priority=1, updated_at="2026-12-31T01:47:00Z"))
    ns = ContextBuilder(s, cfg).build("wren", "nudge", now=None).zone_text["new_since"]
    board_lines = [ln.strip() for ln in ns.splitlines() if ln.strip().startswith("#")]
    assert len(board_lines) <= 10
    # own rows lead but are capped at 7; the freshest unrelated row still gets in
    assert sum("@wren" in ln for ln in board_lines) == 7
    assert any(ln.startswith(f"#{other.id} ") for ln in board_lines)


def test_new_since_is_absent_without_a_last_activation():
    s, cfg = _room()
    s.add_message(Message(ts="2026-12-31T01:24:00Z", channel="general", author_type="human",
                          author_id="operator", author_name="operator", text="hello"))
    cb = ContextBuilder(s, cfg)
    ctx = cb.build("wren", "nudge", now=datetime(2026, 12, 31, 1, 30, tzinfo=UTC))
    assert "new since your last activation" not in ctx.messages[0].text()


# --- #181: three-tier static ordering ---------------------------------------------------


def test_static_system_shared_block_before_per_bird_parts():
    s, cfg = _room()
    cb = ContextBuilder(s, cfg, catalogue="Skills: none\nMCP: none")
    sys_a = cb.static_system("wren")
    sys_b = cb.static_system("sparrow")
    # shared block first: preamble → mission → roster → catalogue
    i_mission = sys_a.index("The roost's mission")
    i_roster = sys_a.index("Birds in the roost")
    i_cat = sys_a.index("Skills: none")
    i_ident = sys_a.index("You are Wren (id: wren)")
    assert DEFAULT_PREAMBLE.split("\n")[0] in sys_a
    assert i_mission < i_roster < i_cat < i_ident
    # per-bird identity + prompt come after the shared block
    assert sys_a.index("You are Wren (id: wren)") > i_cat
    # the shared preamble + mission block is a common prefix for both birds (the
    # prefix-cache win); the roster differs only at each bird's "(you)" marker
    shared_prefix = sys_a[:sys_a.index("Birds in the roost")]
    assert sys_b.startswith(shared_prefix)


# --- #182: bundle order by rate of change ----------------------------------------------


def test_bundle_elements_are_ordered_slowest_to_fastest():
    s, cfg = _room()
    base = datetime(2026, 12, 31, 1, 30, tzinfo=UTC)
    s.add_message(Message(ts="2026-12-31T01:24:00Z", channel="general", author_type="human",
                          author_id="operator", author_name="operator", text="hello room"))
    s.add_note(Note(bird_id="wren", text="remember the parser"))
    sm = SummaryManager(s, SummaryConfig())
    import asyncio
    asyncio.run(sm.build_bucket("hour", base, "general"))
    mm = MemoryManager(s, MemoryConfig(embed_dim=64), HashEmbedder(64))
    mm.add("the roost likes birds", scope="group")
    s.add_task(Task(title="Task one"))
    s.kv_set("hint:wren", "use search_log")
    cb = ContextBuilder(s, cfg, summaries=sm, memory=mm)
    ctx = cb.build("wren", "nudge", now=base)
    b = ctx.messages[0].text()
    # every element still present
    for marker in ("Rolling summaries", "Your notebook", "long-term memory",
                   "shared task board", "Conversation so far", "Discovery hint"):
        assert marker in b, marker
    # order by rate of change: summaries → notes → memory → tasks → local → hint
    idx = [b.index(m) for m in ("Rolling summaries", "Your notebook",
                                "long-term memory", "shared task board",
                                "Conversation so far", "Discovery hint")]
    assert idx == sorted(idx), idx
    # hint sits after local (one-shot, appears/disappears, so it belongs at the tail)
    assert b.index("Conversation so far") < b.index("Discovery hint")


# --- #183: absolute-epoch bucket boundaries --------------------------------------------


def test_bucket_epoch_is_stable_within_a_15min_epoch():
    a = datetime(2026, 12, 31, 1, 24, tzinfo=UTC)
    b = datetime(2026, 12, 31, 1, 29, tzinfo=UTC)
    c = datetime(2026, 12, 31, 1, 31, tzinfo=UTC)
    assert bucket_epoch(a) == bucket_epoch(b)  # same 15-min wall → same anchor
    assert bucket_epoch(a) != bucket_epoch(c)  # across the wall it moves


def test_compressed_bucket_text_is_stable_between_activations_in_the_same_epoch():
    s, cfg = _room()
    now = datetime(2026, 12, 31, 1, 29, tzinfo=UTC)
    for i in range(30):
        ts = now - timedelta(minutes=40 + i)
        s.add_message(Message(ts=ts.isoformat().replace("+00:00", "Z"), channel="general",
                              author_type="bird", author_id="wren", author_name="Wren",
                              text=f"older message {i} about the parser and tests"))
    cb = ContextBuilder(s, cfg)
    t1, _ = cb.local_context("general", now, 4000, keep_verbatim=3)
    t2, _ = cb.local_context("general", datetime(2026, 12, 31, 1, 29, 30, tzinfo=UTC), 4000, 3)
    # both activations fall in the same 15-min epoch → identical bucket text
    short1 = t1.split("--- short memory ---")[-1].split("--- recent")[0]
    short2 = t2.split("--- short memory ---")[-1].split("--- recent")[0]
    assert short1.strip() == short2.strip()
    # and bucket_of still classifies by age as before
    assert bucket_of(timedelta(minutes=30)) == "short"
    assert bucket_of(timedelta(days=30)) == "ancient"


# --- #184: supersession markers on verbatim lines about changed tasks -------------------


def test_verbatim_line_gets_now_marker_when_its_task_changed_after_it_was_written():
    from roost.context import supersession_markers

    s, cfg = _room()
    now = datetime(2026, 12, 31, 1, 30, tzinfo=UTC)
    t = s.add_task(Task(title="legacy sandbox", status="in_progress", assignee="wren",
                        created_at="2026-12-31T01:00:00Z", updated_at="2026-12-31T01:00:00Z"))
    s.add_message(Message(ts="2026-12-31T01:05:00Z", channel="general", author_type="bird",
                          author_id="wren", author_name="Wren",
                          text=f"#{t.id} is mine, I'm on it"))
    # the board moves on after the line was written
    s.update_task(t.id, status="done", assignee=None)
    s._exec("UPDATE tasks SET updated_at=? WHERE id=?", ("2026-12-31T01:20:00Z", t.id))
    cb = ContextBuilder(s, cfg)
    ctx = cb.build("wren", "nudge", now=now)
    bundle = ctx.messages[0].text()
    line = [ln for ln in bundle.splitlines() if f"#{t.id} is mine" in ln][0]
    assert line.endswith(f"[#{t.id} now: done, assignee none]")

    # a line written AFTER the last change is still current -> no marker (zero bytes on the common path)
    msgs = [Message(id=1, ts="2026-12-31T01:25:00Z", text=f"#{t.id} is done")]
    assert supersession_markers(msgs, {t.id: s.get_task(t.id)}) == {}
    # and a line with no task ref is never touched
    assert supersession_markers([Message(id=2, ts="2026-12-31T01:25:00Z", text="no ref")],
                                {t.id: s.get_task(t.id)}) == {}

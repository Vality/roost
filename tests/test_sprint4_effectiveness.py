"""Sprint 4 (v0.6.0) agent-effectiveness tests: prompt tuning, degeneracy + cooldown
UX, run-mode edge cases, task board QOL (due dates, labels)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from roost.api import create_app
from roost.auth import Identity
from roost.config import ClassifierConfig, ShiftConfig, ShiftsConfig, default_config
from roost.context import ContextBuilder
from roost.core import Roost
from roost.health import DegeneracyDetector
from roost.models import ModelTurn, ToolCall, parse_ts
from roost.providers import FakeProvider


def make_roost(script=None, default=None):
    cfg = default_config()
    cfg.store_path = ":memory:"
    cfg.classifier = ClassifierConfig(enabled=False)
    cfg.run.default_interval_seconds = 3600
    for b in cfg.birds:
        b.nudge = {}
    fake = FakeProvider(script=script, default=default or (lambda req: ModelTurn(text="ok")))
    return Roost(cfg, fake=fake), fake


def op():
    return Identity(user_id="operator", name="operator", role="admin", source="key",
                    authenticated=True)


# --- prompt tuning ---------------------------------------------------------------------


def test_preamble_has_working_well_guidance_and_task_claiming():
    r, _ = make_roost()
    sys_prompt = r.builder.static_system("wren")
    assert "Working well on your own" in sys_prompt
    # concrete guidance: act over announce, claim tasks, stop when looping
    assert "Do not announce what you are about to do and then stop" in sys_prompt
    assert "claim what you are working on" in sys_prompt
    assert "in_progress" in sys_prompt
    assert "looping" in sys_prompt and "yield" in sys_prompt
    # still prefix-cache-friendly: the preamble is the first thing in the system prompt
    assert sys_prompt.startswith("You are a member of a persistent, self-directed team")


def test_roster_explains_mentions_and_shared_room():
    r, _ = make_roost()
    roster = r.builder.roster_text("wren")
    assert "@wren" in roster or "wren" in roster
    assert "Talk to a bird by @id" in roster
    assert "everyone sees what you post" in roster
    # humans still listed
    assert "Humans who can speak here" in roster


def test_roster_is_static_and_live_state_lives_in_the_bundle():
    """The roster sits in the prefix-cacheable system prompt, so it must not embed
    live state that flips between activations: measured on vLLM, one volatile line in
    the system tail drops the prefix-cache hit from 97% to 21%."""
    r, _ = make_roost()
    before = r.builder.roster_text("wren")
    r.store.update_bird_state("wren", state="thinking")
    after = r.builder.roster_text("wren")
    assert before == after
    assert "state:" not in before
    # the live state still reaches the model — in the per-activation bundle
    st = r.builder.state_text("wren")
    assert "thinking" in st
    ctx = r.builder.build("wren", "nudge")
    assert "thinking" in ctx.messages[0].text()
    assert "state: thinking" not in ctx.system
    # idle birds with no flags are not listed (keeps the shared bundle prefix stable)
    r.store.update_bird_state("wren", state="idle")
    assert r.builder.state_text("wren") == ""


def test_mission_text_frames_change_direction_not_silent_drop():
    r, _ = make_roost()
    r.set_mission("ship a tiny useful tool")
    text = r.builder.mission_text()
    assert "ship a tiny useful tool" in text
    assert "standing reminder" in text and "not a command" in text
    assert "silently" in text and "propose" in text


def test_nudge_prompt_prefers_one_concrete_action():
    r, _ = make_roost()
    prompt = r.trigger_prompt("wren", "nudge")
    assert "Prefer one concrete action or finding over a plan" in prompt
    assert "yield" in prompt


@pytest.mark.asyncio
async def test_shift_clock_in_trigger_prompt_says_who_is_on_shift_and_queueing():
    r, _ = make_roost()
    r.cfg.shifts = ShiftsConfig(enabled=True, policy="rotate", rotate_seconds=3600, shifts=[
        ShiftConfig(id="day", name="Day shift", birds=["wren", "sparrow"]),
        ShiftConfig(id="night", name="Night shift", birds=["magpie"]),
    ])
    from roost.shifts import ShiftManager
    r.shifts = ShiftManager(r.store, r.cfg.shifts)
    r.shifts._activate("day")
    on = r.trigger_prompt("wren", "nudge")
    off = r.trigger_prompt("magpie", "nudge")
    assert "you are on shift" in on
    assert "you are off shift" in off
    assert "queued and delivered when their shift starts" in off
    assert "next shift in" in on and "night" in on
    # the status command's describe() without a bird still works as before
    assert "Current shift" in r.shifts.describe()


# --- degeneracy + cooldown UX ----------------------------------------------------------


def test_repetition_counts_even_when_the_bird_only_talks():
    """A bird that `say`s the same thing every activation (acted=True, progress=False)
    still trips the detector; real mutating work (progress=True) discounts repetition."""
    loop_talk = DegeneracyDetector(window=3, threshold=0.8)
    for _ in range(3):
        loop_talk.record("a", "the same exact message every single time", True, progress=False)
    s, reason = loop_talk.score("a")
    assert s > 0.8 and "repeating" in reason

    working = DegeneracyDetector(window=3, threshold=0.8)
    for _ in range(3):
        working.record("b", "the same exact message every single time", True, progress=True)
    s2, _ = working.score("b")
    assert s2 < 0.8

    # a no-op empty turn sequence still scores as before
    empty = DegeneracyDetector(window=3, threshold=0.8)
    for _ in range(3):
        empty.record("c", "", False)
    s3, reason3 = empty.score("c")
    assert s3 >= 0.8 and reason3


@pytest.mark.asyncio
async def test_cooldown_backs_off_exponentially_and_posts_a_notice():
    r, fake = make_roost()
    r.cfg.run.degenerate_window = 2
    r.cfg.run.degenerate_threshold = 0.5
    r.cfg.run.cooldown_seconds = 10
    r.cfg.run.max_turns_per_activation = 2
    # the model keeps producing the same text with no tool calls -> repeated turns
    fake.default = lambda req: ModelTurn(text="I am stuck in the same loop forever and ever")
    for _ in range(3):
        await r.trigger_bird("wren", reason="command", trigger_text="go")
    trips = int(r.store.kv_get("cooldown_trips:wren") or 0)
    assert trips == 2
    first_until = r.store.kv_get("cooldown:wren")
    assert first_until
    # 2nd trip doubles the base cooldown (10s -> 20s); the stored expiry is > now + 15s
    delta = (parse_ts(first_until) - datetime.now(UTC)).total_seconds()
    assert delta > 12, delta
    # a system notice was posted explaining the cooldown and how to resume early
    sys_msgs = [m for m in r.store.list_messages() if m.author_type == "system"]
    assert any("cooldown" in m.text and "!resume wren" in m.text for m in sys_msgs)
    # cooldown caps at 8x the base
    r.store.kv_set("cooldown_trips:wren", "50")
    await r.trigger_bird("wren", reason="command", trigger_text="go")
    until = parse_ts(r.store.kv_get("cooldown:wren"))
    assert (until - datetime.now(UTC)).total_seconds() <= 8 * 10 + 2
    # resume clears the trips counter so the next trip starts at the base again
    r.resume_bird("wren")
    assert (r.store.kv_get("cooldown_trips:wren") or "0") == "0"


@pytest.mark.asyncio
async def test_say_only_loop_from_a_bird_through_the_runner_is_degenerate():
    """Through the real runner: a bird that only calls `say` with the same text every
    activation trips the detector (progress is False for talk-only turns)."""
    script = []
    for _ in range(3):
        script.append(ModelTurn(tool_calls=[ToolCall(id="1", name="say",
                                                     arguments={"text": "nothing new here at all"})]))
        script.append(ModelTurn(text=""))
    r, fake = make_roost(script=script)
    r.cfg.run.degenerate_window = 3
    r.cfg.run.degenerate_threshold = 0.9
    for _ in range(3):
        await r.trigger_bird("wren", reason="command", trigger_text="report")
    s, why = r.detector.score("wren")
    assert s > 0.5, (s, why)


# --- run modes -------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_busy_bird_is_not_picked_and_does_not_block_rotation():
    r, _ = make_roost()
    r.cfg.run.min_interval_seconds = 0.0
    r.mode = "alternating"
    # wren is currently mid-activation (its lock is held)
    wren_lock = r.runner.lock("wren")
    await wren_lock.acquire()
    try:
        ok, why = r.scheduler._eligible("wren")
        assert not ok and why == "busy"
        picks = set()
        for i in range(6):
            d = r.scheduler.due(now=1000 + i)
            assert "wren" not in d
            if d:
                picks.add(d[0])
        assert picks == {"sparrow", "magpie"}  # rotation does not get stuck on wren
    finally:
        wren_lock.release()


def test_time_blocked_respects_the_new_block_clock():
    r, _ = make_roost()
    r.cfg.run.min_interval_seconds = 0.0
    r.cfg.run.turn_seconds = 10.0
    r.cfg.run.default_interval_seconds = 5.0
    r.mode = "time_blocked"
    r.scheduler._last_nudge.clear()
    r.scheduler.reset_rotation()
    first = r.scheduler.due(now=1.0)
    owner = first[0]
    # nudged in a *previous* block (earlier timestamp) -> due at the start of the new block
    r.scheduler._last_nudge[owner] = 0.1
    assert r.scheduler.due(now=1.0) == [owner]
    # nudged inside this block -> waits for the interval
    r.scheduler._last_nudge[owner] = 1.0
    assert r.scheduler.due(now=2.0) == []


@pytest.mark.asyncio
async def test_mode_change_persists_and_resets_rotation():
    r, _ = make_roost()
    r.mode = "alternating"
    r.scheduler._rr_index = 2
    r.scheduler._block_owner = "wren"
    r.set_mode("time_blocked")
    assert r.scheduler._rr_index == 0 and r.scheduler._block_owner is None
    from roost.store import Store
    _ = Store  # noqa: F401
    # a fresh Roost on the same store restores the saved mode
    saved = r.store.kv_get("mode")
    assert saved == "time_blocked"
    r2 = Roost(r.cfg, fake=FakeProvider(default=lambda req: ModelTurn(text="ok")), store=r.store)
    assert r2.mode == "time_blocked"
    # events record the change
    assert any(e.get("kind") == "mode_changed" for e in r.store.list_events(limit=20))


def test_next_due_in_reports_a_positive_wait_for_the_soonest_bird():
    r, _ = make_roost()
    r.cfg.run.default_interval_seconds = 30.0
    r.cfg.run.min_interval_seconds = 0.0
    for b in r.cfg.birds:
        b.nudge = {"interval": 30}
    r.mode = "timer"
    now = r.scheduler._now()
    for b in ("wren", "sparrow", "magpie"):
        r.scheduler._last_nudge[b] = now - 10.0
    wait = r.scheduler.next_due_in(now=now)
    assert wait is not None and 19.0 <= wait <= 20.5
    # status exposes it
    assert "next_due_in" in r.scheduler.status()


# --- task board QOL: due dates + labels ------------------------------------------------


@pytest.mark.asyncio
async def test_task_due_dates_relative_and_absolute_and_sorting():
    r, _ = make_roost()
    soon = await r.add_task("soon task", due_at="1h")
    later = await r.add_task("later task", due_at="3d")
    none = await r.add_task("no due date")
    assert soon.due_at and later.due_at and none.due_at is None
    assert parse_ts(soon.due_at) < parse_ts(later.due_at)
    # ordering among same priority: nearest due first, no-due last
    ids = [t.id for t in r.list_tasks()]
    assert ids.index(soon.id) < ids.index(later.id) < ids.index(none.id)
    # an ISO timestamp is accepted too
    iso = (datetime.now(UTC) + timedelta(days=2)).isoformat()
    t3 = await r.add_task("iso task", due_at=iso)
    assert t3.due_at and abs((parse_ts(t3.due_at) - parse_ts(iso)).total_seconds()) < 1
    # clearing the due date
    cleared = await r.update_task(t3.id, due_at="none")
    assert cleared.due_at is None
    # a bad due date raises a clear ValueError
    with pytest.raises(ValueError, match="due date"):
        await r.add_task("bad due", due_at="next tuesday-ish")


@pytest.mark.asyncio
async def test_task_labels_add_filter_and_clear():
    r, _ = make_roost()
    t1 = await r.add_task("Fix the parser", labels=["bug", "Parser", "bug"])
    t2 = await r.add_task("Write docs", labels="docs, #writing")
    assert t1.labels == ["bug", "parser"]  # deduped, lowercased, # stripped
    assert sorted(t2.labels) == ["docs", "writing"]
    assert [t.id for t in r.list_tasks(label="bug")] == [t1.id]
    assert [t.id for t in r.list_tasks(label="WRITING")] == [t2.id]
    upd = await r.update_task(t1.id, labels="urgent")
    assert upd.labels == ["urgent"]
    clear = await r.update_task(t1.id, labels=[])
    assert clear.labels == []


@pytest.mark.asyncio
async def test_task_commands_due_labels_and_markers():
    r, _ = make_roost()
    rep = await r.commands.handle("!task add Fix widget | the description @wren p1 due:2d #ops #bug",
                                  identity=op())
    task = r.list_tasks()[0]
    assert "Added task #" in rep
    assert task.assignee == "wren" and task.priority == 1
    assert task.labels == ["ops", "bug"]
    assert task.due_at and "due:" in rep and task.due_at.startswith(task.due_at[:4])
    rep = await r.commands.handle(f"!task due {task.id} 1h", identity=op())
    assert "due" in rep.lower()
    rep = await r.commands.handle(f"!task due {task.id} notadate", identity=op())
    assert "Could not set the due date" in rep
    rep = await r.commands.handle(f"!task label {task.id} urgent backend", identity=op())
    assert "urgent, backend" in rep
    rep = await r.commands.handle(f"!task label {task.id} none", identity=op())
    assert "no labels" in rep
    # overdue marker on the listing for an open task with a past due date
    await r.update_task(task.id, due_at=(datetime.now(UTC) - timedelta(hours=2)).isoformat())
    shown = await r.commands.handle("!task list", identity=op())
    assert "!OVERDUE" in shown
    # done tasks show no overdue marker
    await r.update_task(task.id, status="done")
    shown2 = await r.commands.handle("!task list", identity=op())
    assert "!OVERDUE" not in shown2.split("Done / cancelled:")[-1]


@pytest.mark.asyncio
async def test_task_due_and_labels_in_prompt_zone_and_tools():
    r, _ = make_roost()
    past = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    t = await r.add_task("Ship it", labels=["release"], due_at=past, assignee="wren")
    cb = ContextBuilder(r.store, r.cfg)
    ctx = cb.build("wren", "nudge")
    bundle = ctx.messages[0].text()
    assert "!OVERDUE" in bundle and "#release" in bundle and "@wren" in bundle
    # the task tools accept due_at / labels
    from roost.tools import ToolContext
    from roost.tools import default_tools as _dt
    tools = _dt()
    tc = ToolContext(store=r.store, cfg=r.cfg, bird_id="wren", channel="general", roost=r)
    res = await tools.execute("task_add", {"title": "From a tool", "due_at": "2d",
                                           "labels": ["tool"]}, tc)
    assert res.ok, res.error
    added = r.list_tasks()[-1] if r.list_tasks() else None
    tid = res.data["task_id"]
    got = r.store.get_task(tid)
    assert got.labels == ["tool"] and got.due_at
    _ = (t, added, json)


@pytest.mark.asyncio
async def test_task_http_api_carries_due_and_labels():
    r, _ = make_roost()
    r.cfg.server.token = "s4-key"
    app = create_app(r, manage_lifecycle=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://roost",
                                 headers={"Authorization": "Bearer s4-key"}) as c:
        res = await c.post("/api/tasks", json={"title": "API due", "due_at": "2d", "labels": ["x"]})
        assert res.status_code == 200, res.text
        t = res.json()["task"]
        assert t["due_at"] and t["labels"] == ["x"]
        res = await c.patch(f"/api/tasks/{t['id']}", json={"labels": ["y", "z"], "due_at": ""})
        assert res.status_code == 200
        t2 = res.json()["task"]
        assert t2["labels"] == ["y", "z"] and t2["due_at"] is None
        res = await c.get("/api/tasks", params={"label": "y"})
        assert [x["id"] for x in res.json()["tasks"]] == [t["id"]]
        res = await c.post("/api/tasks", json={"title": "bad", "due_at": "not-a-date"})
        assert res.status_code == 400 and res.json()["error"]["code"] == "bad_request"


# --- store migration for the new columns ------------------------------------------------


def test_store_migrates_old_tasks_table_additively(tmp_path):
    """A store created before v0.6.0 (tasks without due_at/labels) is upgraded in place."""
    import sqlite3

    from roost.store import Store
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript("""
    CREATE TABLE tasks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT NOT NULL, description TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'todo',
        priority INTEGER NOT NULL DEFAULT 2, channel TEXT NOT NULL DEFAULT 'general', assignee TEXT,
        created_by TEXT NOT NULL DEFAULT 'operator', created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL, done_at TEXT);
    INSERT INTO tasks(title, status, created_at, updated_at) VALUES('legacy task','todo','2026-01-01T00:00:00Z','2026-01-01T00:00:00Z');
    """)
    conn.commit()
    conn.close()
    s = Store(path)
    cols = {r["name"] for r in s._query("PRAGMA table_info(tasks)")}
    assert {"due_at", "labels"} <= cols
    rows = s.list_tasks()
    assert len(rows) == 1
    t = rows[0]
    assert t.title == "legacy task" and t.due_at is None and t.labels == []
    # the old row can be updated with the new fields
    s.update_task(t.id, due_at="2027-01-01T00:00:00Z", labels=["legacy"])
    t2 = s.get_task(t.id)
    assert t2.due_at == "2027-01-01T00:00:00Z" and t2.labels == ["legacy"]
    s.close()


@pytest.mark.asyncio
async def test_provider_outage_is_not_recorded_as_degenerate_behaviour():
    """An activation that fails before any model turn (provider HTTP error / transport
    outage) must not feed the degeneracy detector or trigger a cooldown — otherwise a
    backend outage puts the whole flock in cooldown exactly when it comes back."""
    from roost.providers import ProviderError

    def boom(req):
        raise ProviderError("provider HTTP 500: backend died", status=500)

    r, _ = make_roost(default=boom)
    res = await r.trigger_bird("wren", reason="nudge")
    await r.stop()
    assert res.outcome == "error" and res.turns == 0
    h = r.bird_health("wren")
    assert h is not None and h.healthy and h.state != "cooldown"
    assert r.store.kv_get("cooldown:wren") in (None, "")
    assert r.store.kv_get("cooldown_trips:wren") in (None, "", 0)

    # a real model-produced empty/repetitive turn still counts as degenerate
    r2, _ = make_roost(script=[])
    for _ in range(4):
        await r2.trigger_bird("wren", reason="nudge")
    await r2.stop()
    h2 = r2.bird_health("wren")
    assert h2 is not None and not h2.healthy


def test_read_only_reconnaissance_with_yield_is_not_an_empty_turn():
    """A bird that inspects the board with read-only tools and yields has not produced an
    empty turn; only a genuinely silent, tool-less, mutation-less activation is empty."""
    d = DegeneracyDetector(window=4, threshold=0.8)
    for _ in range(4):
        d.record("magpie", "", acted=False, progress=False, tool_calls=2)
    score, why = d.score("magpie")
    assert score < 0.8 and why != "empty turns"

    d2 = DegeneracyDetector(window=4, threshold=0.8)
    for _ in range(4):
        d2.record("magpie", "", acted=False, progress=False, tool_calls=0)
    score2, why2 = d2.score("magpie")
    assert score2 >= 0.8 and why2 in ("empty turns", "consecutive turns without progress")


@pytest.mark.asyncio
async def test_yield_reason_is_posted_when_the_bird_posted_nothing():
    """A bird that did work (tool calls) and ended with `yield: {reason}` has said
    something the room should hear; the reason must not be discarded."""
    from roost.models import ToolCall

    def work_then_yield(reason: str):
        def turn(req):
            return ModelTurn(tool_calls=[
                ToolCall(id="t1", name="task_list", arguments={}),
                ToolCall(id="t2", name="yield", arguments={"reason": reason})], stop_reason="tool_use")
        return turn

    r, _ = make_roost(default=work_then_yield("checked the sandbox: tests pass 12/12"))
    res = await r.trigger_bird("wren", reason="nudge")
    await r.stop()
    assert res.outcome == "yielded"
    posts = [m for m in r.store.list_messages() if m.author_type == "bird" and m.author_id == "wren"]
    assert posts, "yield reason should be posted when nothing else was"
    assert "tests pass 12/12" in posts[-1].text


@pytest.mark.asyncio
async def test_yield_reason_not_posted_when_the_bird_already_said_something():
    from roost.models import ToolCall

    def say_then_yield(req):
        return ModelTurn(tool_calls=[
            ToolCall(id="s1", name="say", arguments={"text": "my report"}),
            ToolCall(id="y1", name="yield", arguments={"reason": "internal note"})],
            stop_reason="tool_use")

    r, _ = make_roost(default=say_then_yield)
    await r.trigger_bird("wren", reason="nudge")
    await r.stop()
    posts = [m for m in r.store.list_messages() if m.author_type == "bird" and m.author_id == "wren"]
    assert len(posts) == 1 and posts[0].text == "my report"


@pytest.mark.asyncio
async def test_bare_yield_is_rejected_and_the_last_text_is_still_posted():
    """`yield` now requires a reason: a bare yield returns an error to the bird (so it
    can continue) instead of ending the activation silently; if the activation does end
    without a post, the bird's last text is still posted as its report."""
    from roost.models import ToolCall

    calls = {"n": 0}

    def work_then_bare_yield(req):
        calls["n"] += 1
        if calls["n"] == 1:
            return ModelTurn(text="checked #5: tests pass 12/12, no new files yet",
                             tool_calls=[ToolCall(id="t1", name="task_list", arguments={}),
                                         ToolCall(id="t2", name="yield", arguments={})],
                             stop_reason="tool_use")
        # second turn: the bird saw the yield error and yields properly with a reason
        return ModelTurn(tool_calls=[ToolCall(id="t3", name="yield",
                                              arguments={"reason": "checked #5: tests pass 12/12"})],
                         stop_reason="tool_use")

    r, _ = make_roost(default=work_then_bare_yield)
    res = await r.trigger_bird("wren", reason="nudge")
    await r.stop()
    assert res.outcome == "yielded"
    posts = [m for m in r.store.list_messages() if m.author_type == "bird" and m.author_id == "wren"]
    assert posts and "tests pass 12/12" in posts[-1].text
    assert calls["n"] == 2, "a bare yield must return an error and let the bird continue"


@pytest.mark.asyncio
async def test_bird_that_worked_then_stopped_silently_gets_one_report_ask():
    """A bird that called tools and then ended with an empty no-tool turn is asked once
    to report what it did; if it then posts, the room hears it."""
    from roost.models import ToolCall

    calls = {"n": 0}
    prompts: list[str] = []

    def work_then_empty_then_report(req):
        calls["n"] += 1
        prompts.append(req.messages[-1].text())
        if calls["n"] == 1:
            return ModelTurn(tool_calls=[ToolCall(id="t1", name="task_list", arguments={})],
                             stop_reason="tool_use")
        if calls["n"] == 2:
            return ModelTurn(text="")  # stops silently after doing work
        if calls["n"] == 3:
            return ModelTurn(tool_calls=[ToolCall(id="t2", name="say",
                                                  arguments={"text": "checked the board: 2 tasks open"})],
                             stop_reason="tool_use")
        return ModelTurn(text="done")

    r, _ = make_roost(default=work_then_empty_then_report)
    res = await r.trigger_bird("wren", reason="nudge")
    await r.stop()
    assert calls["n"] == 4, "the bird should get exactly one wrap-up turn then finish"
    assert any("[REPORT]" in p for p in prompts)
    posts = [m for m in r.store.list_messages() if m.author_type == "bird" and m.author_id == "wren"]
    assert posts and "2 tasks open" in posts[-1].text
    assert res.outcome in ("yielded", "done")


@pytest.mark.asyncio
async def test_plan_only_announcement_gets_one_act_push_before_posting():
    """A zero-tool turn that only says 'I'll investigate X' is pushed to act once;
    the follow-up's actual finding is what gets posted."""
    from roost.models import ToolCall

    calls = {"n": 0}

    def plan_then_work(req):
        calls["n"] += 1
        if calls["n"] == 1:
            return ModelTurn(text="I'll investigate the failing test right away.")
        if calls["n"] == 2:
            return ModelTurn(tool_calls=[ToolCall(id="t1", name="task_list", arguments={})],
                             stop_reason="tool_use")
        return ModelTurn(text="Found it: task #8 is still todo and has no tests.")

    r, _ = make_roost(default=plan_then_work)
    res = await r.trigger_bird("wren", reason="nudge")
    await r.stop()
    posts = [m for m in r.store.list_messages() if m.author_type == "bird" and m.author_id == "wren"]
    assert calls["n"] == 3, "the plan-only turn must be pushed to act"
    assert len(posts) == 1 and "Found it" in posts[0].text
    assert res.outcome == "done"


@pytest.mark.asyncio
async def test_plan_only_after_tool_work_gets_report_push_instead_of_act():
    """A bird that already ran tools then ends with a plan announcement is asked to
    report what it found (not pushed to do more work)."""
    from roost.models import ToolCall

    calls = {"n": 0}

    def plan(req):
        calls["n"] += 1
        if calls["n"] == 1:
            return ModelTurn(tool_calls=[ToolCall(id="t1", name="task_list", arguments={})],
                             stop_reason="tool_use")
        if calls["n"] == 2:
            return ModelTurn(text="I'm looking into the board to see what is next.")
        return ModelTurn(text="Checked the board: #8 and #11 are in progress.")

    r, _ = make_roost(default=plan)
    res = await r.trigger_bird("wren", reason="nudge")
    await r.stop()
    posts = [m for m in r.store.list_messages() if m.author_type == "bird" and m.author_id == "wren"]
    assert calls["n"] == 3
    assert len(posts) == 1 and "Checked the board" in posts[0].text
    assert res.outcome == "done"


def test_plan_only_detector_handles_longer_announcements():
    from roost.runner import _looks_like_plan_only
    text = ("I'll analyze task #14 improvements opportunities next — focusing specifically on "
            "mission clarity verification scenarios outlined previously (#12) alongside existing "
            "tool syntax correctness checks already defined. " * 3)
    assert len(text) > 400
    assert _looks_like_plan_only(text)
    assert not _looks_like_plan_only("I've added task #14 and closed it.")
    assert not _looks_like_plan_only("I'll check — is this the right file?")

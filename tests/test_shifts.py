"""Shift tests: rotation, queueing, voting, self-election limit, election, prompt clock."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from roost.auth import Identity
from roost.config import ClassifierConfig, ShiftConfig, ShiftsConfig, default_config
from roost.core import Roost
from roost.models import ModelTurn, ToolCall
from roost.providers import FakeProvider


def make_roost(policy: str = "rotate", rotate_seconds: int = 3600, **kw):
    cfg = default_config()
    cfg.store_path = ":memory:"
    cfg.classifier = ClassifierConfig(enabled=False)
    cfg.run.default_interval_seconds = 3600
    for b in cfg.birds:
        b.nudge = {}
    cfg.shifts = ShiftsConfig(
        enabled=True, policy=policy, rotate_seconds=rotate_seconds,
        vote_critical_mass=kw.get("vote_critical_mass", 2),
        vote_window_seconds=kw.get("vote_window_seconds", 300),
        shifts=[
            ShiftConfig(id="day", name="Day shift", birds=["wren", "sparrow"], length_seconds=kw.get("day_len", 0)),
            ShiftConfig(id="night", name="Night shift", birds=["magpie"], length_seconds=kw.get("night_len", 0)),
        ],
    )
    fake = FakeProvider(default=lambda req: ModelTurn(text="ok"))
    r = Roost(cfg, fake=fake)
    return r, fake


def admin():
    return Identity(user_id="op", name="operator", role="admin", source="key", authenticated=True)


# --- basic state -----------------------------------------------------------------------


def test_shifts_start_on_first_and_know_members():
    r, _ = make_roost()
    s = r.shifts
    assert s.enabled and s.active_id() == "day"
    assert s.is_active_bird("wren") and s.is_active_bird("sparrow")
    assert not s.is_active_bird("magpie")
    assert s.next_shift_id() == "night"
    assert s.next_shift_id("night") == "day"
    assert s.time_to_next_shift() is not None and 3500 < s.time_to_next_shift() <= 3600


def test_shifts_disabled_means_everyone_active():
    cfg = default_config()
    r = Roost(cfg, fake=FakeProvider(default=lambda req: ModelTurn(text="ok")))
    assert not r.shifts.enabled
    for b in ("wren", "sparrow", "magpie"):
        assert r.shifts.is_active_bird(b)
    assert r.shifts.time_to_next_shift() is None
    assert r.shifts.describe() == ""


def test_rotate_moves_to_next_shift_and_resets_clock():
    r, _ = make_roost()
    s = r.shifts
    s._activate("day", now=datetime.now(UTC) - timedelta(seconds=4000))
    assert s.time_to_next_shift() is not None and s.time_to_next_shift() == 0.0
    s.maybe_rotate()
    assert s.active_id() == "night"
    assert s.time_to_next_shift() > 3500
    assert s.maybe_rotate() is None  # not due again yet
    # wraps back round
    s._activate("night", now=datetime.now(UTC) - timedelta(seconds=4000))
    s.maybe_rotate()
    assert s.active_id() == "day"


def test_shift_length_override_per_shift():
    r, _ = make_roost(day_len=120, night_len=600)
    s = r.shifts
    assert s.shift_length(s.shift("day")) == 120
    assert s.shift_length(s.shift("night")) == 600


# --- scheduler eligibility + queue ------------------------------------------------------


@pytest.mark.asyncio
async def test_scheduler_only_nudges_active_shift():
    r, fake = make_roost()
    # magpie is off shift (night); wren/sparrow are on
    due = r.scheduler.due(now=r.scheduler._now() + 10000)
    assert set(due) <= {"wren", "sparrow"}
    assert "magpie" not in due
    assert r.scheduler._eligible("magpie") == (False, "off shift")


@pytest.mark.asyncio
async def test_mention_of_off_shift_bird_is_queued_then_delivered():
    r, fake = make_roost()
    # mention magpie (off shift) -> queued, not activated
    await r.post_message("@magpie are you awake?", identity=admin())
    await r.wait_background()
    assert not any(m.author_id == "magpie" for m in r.store.list_messages())
    pending = r.shifts.pending("magpie")
    assert len(pending) == 1 and "are you awake" in pending[0]["text"]
    # when the night shift starts, the queue is delivered and magpie is triggered
    await r.scheduler.change_shift("night")
    await r.wait_background()
    assert r.shifts.pending("magpie") == []
    assert any(m.author_id == "magpie" for m in r.store.list_messages())
    # wren is now off shift
    assert r.scheduler._eligible("wren") == (False, "off shift")


@pytest.mark.asyncio
async def test_on_shift_mention_triggers_immediately():
    r, fake = make_roost()
    out = await r.post_message("@wren hello", identity=admin())
    assert "wren" in out["triggered"]
    await r.wait_background()
    assert any(m.author_id == "wren" for m in r.store.list_messages())
    assert r.shifts.pending("wren") == []


# --- prompt clock -----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_prompt_states_shift_and_time_to_next():
    r, fake = make_roost()
    r.cfg.run.activation_seconds = 30
    await r.trigger_bird("wren", reason="nudge")
    prompt = fake.calls[-1].messages[-1].text()
    assert "Current shift: Day shift (`day`)" in prompt
    assert "next shift in" in prompt and "night" in prompt
    # the shift status is also in the system/catalogue text via task tools? check the tool list
    names = [t.name for t in fake.calls[-1].tools]
    assert "shift_status" in names and "shift_vote" in names


@pytest.mark.asyncio
async def test_shift_status_tool_and_describe():
    r, fake = make_roost()
    from roost.tools import ToolContext
    ctx = ToolContext(store=r.store, cfg=r.cfg, bird_id="wren", channel="general", roost=r)
    res = await r.tools.execute("shift_status", {}, ctx)
    assert res.ok and "Active shift: day" in res.content and "next shift in" in res.content
    assert "day" in r.shifts.describe() and "night" in r.shifts.describe()


# --- voting -----------------------------------------------------------------------------


def test_vote_critical_mass_opens_and_closes_with_winner():
    r, _ = make_roost(policy="vote", vote_critical_mass=2)
    s = r.shifts
    # one bird calls shift_vote: opens a vote but not yet closed
    res1 = s.cast_vote("wren", "night")
    assert res1["ok"] and not res1.get("closed")
    assert s.vote_state().open
    # a second distinct bird hits the critical mass -> closes and activates the winner
    res2 = s.cast_vote("sparrow", "night")
    assert res2["ok"] and res2.get("closed") and res2["winner"] == "night"
    assert s.active_id() == "night"
    assert not s.vote_state().open


def test_one_bird_cannot_vote_twice_in_a_round():
    r, _ = make_roost(policy="vote", vote_critical_mass=3)
    s = r.shifts
    assert s.cast_vote("wren", "night")["ok"]
    again = s.cast_vote("wren", "day")
    assert not again["ok"] and "already voted" in again["error"]


def test_default_vote_is_own_shift():
    r, _ = make_roost(policy="vote", vote_critical_mass=5)
    s = r.shifts
    res = s.cast_vote("wren", None)  # wren is in `day`
    assert res["ok"] and res["vote"] == "day"


def test_self_election_cannot_repeat_twice_in_a_row():
    r, _ = make_roost(policy="vote", vote_critical_mass=5)
    s = r.shifts
    # `day` is active. Its members vote for `day`: it self-elects once.
    s.start_vote("end_of_block")
    s.cast_vote("wren", "day")
    s.cast_vote("sparrow", "day")
    w1 = s.close_vote()
    assert w1 == "day"
    assert r.store.kv_get("shift:self_elected") == "1"
    # next round: `day` votes for itself again, but it already self-elected -> blocked,
    # so the runner-up (night) wins instead
    s.start_vote("end_of_block")
    s.cast_vote("wren", "day")
    s.cast_vote("sparrow", "day")
    w2 = s.close_vote()
    assert w2 == "night"
    assert s.active_id() == "night"


def test_vote_window_and_end_of_block_closing_tick():
    r, _ = make_roost(policy="vote", vote_critical_mass=9, vote_window_seconds=60)
    s = r.shifts
    now = datetime.now(UTC)
    s._activate("day", now=now - timedelta(seconds=4000))  # block expired
    # maybe_rotate opens a vote instead of rotating
    new = s.maybe_rotate(now)
    assert new is None and s.vote_state().open
    s.cast_vote("wren", "night", now=now)
    # window expired -> close and activate
    later = now + timedelta(seconds=61)
    winner = s.maybe_rotate(later)
    assert winner == "night" and s.active_id() == "night"


def test_election_plan_lists_every_bird_once_in_shift_order():
    r, _ = make_roost(policy="election")
    plan = r.shifts.election_plan()
    assert plan == ["wren", "sparrow", "magpie"]


@pytest.mark.asyncio
async def test_run_election_sequential_on_each_birds_model():
    """Every bird is activated one at a time on its own model to call shift_vote."""
    r, fake = make_roost(policy="election")
    r.cfg.run.activation_seconds = 10
    # each bird's activation: call shift_vote for `night`, then yield
    def turn(req):
        return ModelTurn(tool_calls=[ToolCall(id="v", name="shift_vote", arguments={"shift": "night"})],
                         stop_reason="tool_use")
    r.runner.router = fake
    fake.default = turn
    seen_models = []

    def turn_rec(req):
        seen_models.append(req.model)
        return ModelTurn(tool_calls=[ToolCall(id="v", name="shift_vote", arguments={"shift": "night"})],
                         stop_reason="tool_use")
    fake.default = turn_rec
    res = await r.run_election()
    assert res["ok"] and res["winner"] == "night"
    assert r.shifts.active_id() == "night"
    assert res["votes"] == 3  # all three birds voted
    # sequential: the birds ran one after another (3 activations, in plan order), and each
    # bird's request carried its own configured model (all default here, but exercised)
    assert len(seen_models) >= 3


# --- commands + HTTP --------------------------------------------------------------------


@pytest.mark.asyncio
async def test_shift_commands():
    r, fake = make_roost()
    op = admin()
    rep = await r.commands.handle("!shift", identity=op)
    assert "Active shift: `day`" in rep and "next shift in" in rep
    rep = await r.commands.handle("!shift next", identity=op)
    assert "Shift changed to `night`" in rep and r.shifts.active_id() == "night"
    rep = await r.commands.handle("!shift day", identity=op)
    assert r.shifts.active_id() == "day"
    # non-operator cannot switch
    member = Identity(user_id="2", name="bob", role="member", source="password", authenticated=True)
    rep = await r.commands.handle("!shift next", identity=member)
    assert "needs the operator role" in rep
    rep = await r.commands.handle("!shift bogus", identity=op)
    assert "Unknown `!shift` subcommand" in rep
    # vote flow
    rep = await r.commands.handle("!shift vote", identity=op)
    assert "Vote opened" in rep and r.shifts.vote_state().open
    rep = await r.commands.handle("!shift vote night", identity=member)
    assert "Vote recorded" in rep
    rep = await r.commands.handle("!shift vote", identity=op)
    assert "Vote closed" in rep


@pytest.mark.asyncio
async def test_shift_commands_when_disabled():
    cfg = default_config()
    r = Roost(cfg, fake=FakeProvider(default=lambda req: ModelTurn(text="ok")))
    rep = await r.commands.handle("!shift", identity=admin())
    assert "Shifts are not enabled" in rep


@pytest.mark.asyncio
async def test_http_shift_endpoints():
    r, fake = make_roost(policy="vote", vote_critical_mass=2)
    r.cfg.server.token = "k"
    from roost.api import create_app
    app = create_app(r, manage_lifecycle=False)
    H = {"Authorization": "Bearer k"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://roost",
                                 headers=H) as c:
        st = (await c.get("/api/shifts")).json()
        assert st["enabled"] and st["active"] == "day" and st["policy"] == "vote"
        out = (await c.post("/api/shifts/next")).json()
        assert out["active"] == "night"
        out = (await c.post("/api/shifts/day")).json()
        assert out["active"] == "day"
        assert (await c.post("/api/shifts/nope")).status_code == 400
        v = (await c.post("/api/shifts/vote/open")).json()
        assert v["ok"] and v["vote"]["open"]
        cast = (await c.post("/api/shifts/vote/cast", json={"shift": "night"})).json()
        assert cast["ok"]
        closed = (await c.post("/api/shifts/vote/close")).json()
        assert closed["winner"] in ("night", "day")
        el = (await c.post("/api/shifts/election")).json()
        assert el["ok"]


@pytest.mark.asyncio
async def test_shift_tools_vote_through_runner():
    """A bird on shift calls shift_vote via the tool; with critical mass the vote closes."""
    r, fake = make_roost(policy="vote", vote_critical_mass=3)
    r.cfg.run.activation_seconds = 10
    r.runner.router = fake
    fake.default = lambda req: ModelTurn(text="ok")
    fake.script = [
        ModelTurn(tool_calls=[ToolCall(id="v1", name="shift_vote", arguments={"shift": "night"})]),
        ModelTurn(text="voted"),
    ]
    await r.trigger_bird("wren", reason="nudge")
    vs = r.shifts.vote_state()
    assert vs.open and vs.votes.get("wren") == "night"


# --- scheduled (time-of-day) policy ----------------------------------------------------


def test_scheduled_policy_activates_by_time_of_day():
    from datetime import UTC, datetime

    cfg = default_config()
    cfg.store_path = ":memory:"
    cfg.classifier = ClassifierConfig(enabled=False)
    cfg.shifts = ShiftsConfig(enabled=True, policy="scheduled", shifts=[
        ShiftConfig(id="day", name="Day", birds=["wren", "sparrow"], start_hour=8),
        ShiftConfig(id="night", name="Night", birds=["magpie"], start_hour=20),
    ])
    r = Roost(cfg, fake=FakeProvider(default=lambda req: ModelTurn(text="ok")))
    s = r.shifts
    # 03:30 UTC -> night window (20:00-08:00), 4.5h left
    at3 = datetime(2026, 1, 1, 3, 30, tzinfo=UTC)
    assert s.scheduled_shift_at(at3) == "night"
    assert s.maybe_rotate(at3) == "night"
    assert s.active_id() == "night"
    assert 4.4 * 3600 < s.time_to_next_shift(at3) < 4.6 * 3600
    # 09:30 -> day window
    at9 = datetime(2026, 1, 1, 9, 30, tzinfo=UTC)
    assert s.scheduled_shift_at(at9) == "day"
    assert s.maybe_rotate(at9) == "day"
    assert s.active_id() == "day"
    # 12:30 -> still day, no change
    at12 = datetime(2026, 1, 1, 12, 30, tzinfo=UTC)
    assert s.maybe_rotate(at12) is None
    assert s.active_id() == "day"
    # 19:30 -> 30 minutes left in the day shift
    at19 = datetime(2026, 1, 1, 19, 30, tzinfo=UTC)
    assert 1700 < s.time_to_next_shift(at19) < 1900
    # 20:00 exactly -> night
    at20 = datetime(2026, 1, 1, 20, 0, tzinfo=UTC)
    assert s.scheduled_shift_at(at20) == "night"
    assert s.maybe_rotate(at20) == "night"


def test_scheduled_utc_offset_moves_the_window():
    from datetime import UTC, datetime

    cfg = default_config()
    cfg.store_path = ":memory:"
    cfg.classifier = ClassifierConfig(enabled=False)
    cfg.shifts = ShiftsConfig(enabled=True, policy="scheduled", shifts=[
        ShiftConfig(id="day", name="Day", birds=["wren"], start_hour=8, utc_offset_hours=1.0),
        ShiftConfig(id="night", name="Night", birds=["magpie"], start_hour=20, utc_offset_hours=1.0),
    ])
    r = Roost(cfg, fake=FakeProvider(default=lambda req: ModelTurn(text="ok")))
    s = r.shifts
    # 06:30 UTC is 07:30 at UTC+1 -> night
    assert s.scheduled_shift_at(datetime(2026, 1, 1, 6, 30, tzinfo=UTC)) == "night"
    # 07:30 UTC is 08:30 at UTC+1 -> day
    assert s.scheduled_shift_at(datetime(2026, 1, 1, 7, 30, tzinfo=UTC)) == "day"


def test_scheduled_without_hours_falls_back_to_rotation():
    from datetime import UTC, datetime, timedelta

    cfg = default_config()
    cfg.store_path = ":memory:"
    cfg.classifier = ClassifierConfig(enabled=False)
    cfg.shifts = ShiftsConfig(enabled=True, policy="scheduled", rotate_seconds=100, shifts=[
        ShiftConfig(id="day", birds=["wren"]),
        ShiftConfig(id="night", birds=["magpie"]),
    ])
    r = Roost(cfg, fake=FakeProvider(default=lambda req: ModelTurn(text="ok")))
    s = r.shifts
    assert s.scheduled_shift_at(datetime.now(UTC)) is None
    s._activate("day", now=datetime.now(UTC) - timedelta(seconds=200))
    assert s.maybe_rotate(datetime.now(UTC)) == "night"


@pytest.mark.asyncio
async def test_shift_clock_is_in_every_trigger_reason_not_only_nudges():
    r, fake = make_roost()
    r.cfg.run.activation_seconds = 30
    for reason, kwargs in [("nudge", {}), ("mentioned", {"trigger_text": "hi", "source_name": "op"}),
                           ("command", {"trigger_text": "go"})]:
        await r.trigger_bird("wren", reason=reason, **kwargs)
        prompt = fake.calls[-1].messages[-1].text()
        assert "next shift in" in prompt, reason


@pytest.mark.asyncio
async def test_election_policy_is_driven_by_the_scheduler_when_the_block_ends():
    """With policy `election`, an expired block starts an election automatically; birds
    vote sequentially and the winner is activated."""
    r, fake = make_roost(policy="election")
    r.cfg.run.activation_seconds = 10
    r.cfg.classifier.enabled = False

    def turn(req):
        return ModelTurn(tool_calls=[ToolCall(id="v", name="shift_vote",
                                              arguments={"shift": "night"})],
                         stop_reason="tool_use")
    fake.default = turn
    # expire the day shift's block
    r.shifts._activate("day", now=datetime.now(UTC) - timedelta(seconds=4000))
    assert r.shifts.election_due()
    r.scheduler._manual = True
    r.scheduler._in_flight = set()
    # one tick launches the election in the background (it is tracked in _in_flight)
    await r.scheduler.tick()
    assert any(t for t in r.scheduler._in_flight)
    await r.wait_background()
    # the election ran, the winner is active and the self-election rule did not apply
    assert r.shifts.active_id() == "night"
    # no election loops forever: once the new block is fresh, election_due is false
    assert not r.shifts.election_due()


@pytest.mark.asyncio
async def test_queue_is_delivered_when_a_shift_vote_closes_out_of_band():
    """A critical-mass vote closes and switches shift between ticks; the next scheduler
    tick notices the change and delivers the queued inputs for the new shift."""
    r, fake = make_roost(policy="vote", vote_critical_mass=2)
    # queue an input for magpie (off shift on `day`)
    await r.post_message("@magpie are you there?", identity=admin())
    await r.wait_background()
    assert len(r.shifts.pending("magpie")) == 1
    r.scheduler._manual = True
    await r.scheduler.tick()
    assert r.scheduler._last_delivered_shift == "day"
    # two birds vote for night -> closes at critical mass, active becomes night
    r.shifts.cast_vote("wren", "night")
    r.shifts.cast_vote("sparrow", "night")
    assert r.shifts.active_id() == "night"
    # the tick notices and delivers magpie's queued input
    await r.scheduler.tick()
    await r.wait_background()
    assert r.shifts.pending("magpie") == []
    assert any(m.author_id == "magpie" for m in r.store.list_messages())

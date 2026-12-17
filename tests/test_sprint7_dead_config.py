"""Sprint 7 (v0.9.0) bug sweep: the previously dead config knobs are now wired.

Each test fails on the v0.8.0 behaviour (the knob existed in config but did nothing)
and passes once the knob is honoured."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from roost.auth import Identity
from roost.config import ClassifierConfig, SandboxConfig, ShiftConfig, ShiftsConfig, SshConfig, default_config
from roost.core import Roost
from roost.models import ModelTurn
from roost.providers import FakeProvider
from roost.sandbox import Sandbox
from roost.shifts import ShiftManager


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


# --- auth.allow_login_command ----------------------------------------------------------


@pytest.mark.asyncio
async def test_allow_login_command_false_disables_chat_login():
    r, _ = make_roost()
    r.cfg.auth.allow_login_command = False
    assert not r.auth.can_run_command(Identity(), "login")
    rep = await r.commands.handle("!login secretpw", identity=Identity())
    assert "needs the" in rep and "role" in rep
    # other viewer commands still work
    assert r.auth.can_run_command(Identity(), "help")
    r.cfg.auth.allow_login_command = True
    assert r.auth.can_run_command(Identity(), "login")


# --- auth.default_role -----------------------------------------------------------------


@pytest.mark.asyncio
async def test_default_role_controls_the_anonymous_identity():
    r, _ = make_roost()
    anon = r.anonymous_identity()
    assert anon.role == "viewer" and not anon.authenticated
    r.cfg.auth.default_role = "member"
    anon2 = r.anonymous_identity()
    assert anon2.role == "member" and not anon2.authenticated
    assert r.identity_from_request().role == "member"
    # a bogus role is clamped to viewer, never admin
    r.cfg.auth.default_role = "superuser"
    assert r.anonymous_identity().role == "viewer"
    # with a token configured an anonymous (even "member") caller is still 401 on reads
    r.cfg.auth.default_role = "member"
    r.cfg.server.token = "k"
    from roost.api import create_app
    app = create_app(r, manage_lifecycle=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://roost") as c:
        assert (await c.get("/api/roost")).status_code == 401


# --- sandbox.desktop_vnc / desktop_vnc_port --------------------------------------------


def test_desktop_vnc_is_started_on_the_configured_port(monkeypatch):
    import roost.sandbox as sb_mod
    monkeypatch.setattr(sb_mod.shutil, "which",
                        lambda name: "/usr/bin/x11vnc" if name == "x11vnc" else "/usr/bin/xvfb-run")
    cfg = SandboxConfig(profile="desktop", desktop_screen="1024x768x24", desktop_vnc=True,
                        desktop_vnc_port=5911)
    sb = Sandbox(cfg)
    argv, _env = sb.build_command("xterm -e true", "/var/tmp/wd")
    command = argv[-1]
    assert "x11vnc" in command and "-rfbport 5911" in command and "-localhost" in command
    assert command.rstrip().endswith("xterm -e true")
    # disabled -> no x11vnc in the command
    sb_off = Sandbox(SandboxConfig(profile="desktop", desktop_vnc=False))
    argv2, _ = sb_off.build_command("xterm -e true", "/var/tmp/wd")
    assert "x11vnc" not in argv2[-1]
    # no x11vnc installed -> no change
    monkeypatch.setattr(sb_mod.shutil, "which",
                        lambda name: "/usr/bin/xvfb-run" if name == "xvfb-run" else None)
    argv3, _ = sb.build_command("xterm -e true", "/var/tmp/wd")
    assert "x11vnc" not in argv3[-1]


def test_bwrap_bind_mode_knob_is_removed_from_config():
    cfg = default_config()
    assert not hasattr(cfg.sandbox, "bwrap_bind_mode")


# --- shifts.sequential_model_loading ---------------------------------------------------


@pytest.mark.asyncio
async def test_sequential_model_loading_false_runs_the_election_concurrently():
    from roost.models import ToolCall

    def vote_script():
        # each bird votes for its own shift then yields
        return [ModelTurn(tool_calls=[ToolCall(id="1", name="shift_vote", arguments={})]),
                ModelTurn(text="voted")]

    r, fake = make_roost(script=vote_script() * 6)
    r.cfg.shifts = ShiftsConfig(enabled=True, policy="election", election_span_seconds=30,
                                sequential_model_loading=True, shifts=[
        ShiftConfig(id="day", name="Day", birds=["wren", "sparrow"]),
        ShiftConfig(id="night", name="Night", birds=["magpie"]),
    ])
    r.shifts = ShiftManager(r.store, r.cfg.shifts)
    r.shifts._activate("day")
    in_flight = 0

    async def fake_trigger(bid, **kw):
        nonlocal in_flight
        in_flight = max(in_flight, 1)
        await asyncio.sleep(0.02)
        return type("R", (), {"activated": True})()
    r.trigger_bird = fake_trigger  # type: ignore[method-assign]
    res = await r.run_election()
    assert res["ok"] and res["activated"] == 3
    # sequential -> the three triggers ran one after another (fake never saw concurrency);
    # with concurrent dispatch the three tasks overlap
    r.cfg.shifts.sequential_model_loading = False
    concurrent_peak = 0
    current = 0
    lock = asyncio.Lock()

    async def fake_trigger2(bid, **kw):
        nonlocal concurrent_peak, current
        async with lock:
            current += 1
            concurrent_peak = max(concurrent_peak, current)
        await asyncio.sleep(0.02)
        async with lock:
            current -= 1
        return type("R", (), {"activated": True})()
    r.trigger_bird = fake_trigger2  # type: ignore[method-assign]
    res2 = await r.run_election()
    assert res2["ok"] and res2["activated"] == 3
    assert concurrent_peak >= 2, "sequential_model_loading=false should dispatch concurrently"


# --- shift_queue_max -------------------------------------------------------------------


@pytest.mark.asyncio
async def test_shift_queue_max_caps_the_queue_for_an_off_shift_bird():
    r, _ = make_roost()
    r.cfg.shift_queue_max = 3
    r.cfg.shifts = ShiftsConfig(enabled=True, policy="rotate", rotate_seconds=3600, shifts=[
        ShiftConfig(id="day", name="Day", birds=["wren", "sparrow"]),
        ShiftConfig(id="night", name="Night", birds=["magpie"]),
    ])
    r.shifts = ShiftManager(r.store, r.cfg.shifts)
    r.shifts._activate("day")
    for i in range(6):
        out = await r.post_message(f"@magpie queued message {i}", identity=op())
        assert out["queued"] == ["magpie"]
        await r.wait_background()
    pending = r.shifts.pending("magpie")
    assert len(pending) == 3
    # the oldest were dropped, the newest kept
    assert [p["text"] for p in pending] == [f"@magpie queued message {i}" for i in (3, 4, 5)]
    assert any(e["kind"] == "shift_queue_trimmed" for e in r.store.list_events(limit=50))


# --- ssh.default_approval_seconds ------------------------------------------------------


@pytest.mark.asyncio
async def test_ssh_default_approval_seconds_used_by_the_default_keyword():
    from roost.ssh import SshManager
    tmp = __import__("tempfile").mkdtemp(prefix="roost-s7-ssh-", dir="/var/tmp")
    key = __import__("pathlib").Path(tmp) / "id_test"
    key.write_text("KEY")
    r, _ = make_roost()
    r.cfg.ssh = SshConfig(enabled=True, default_approval_seconds=777, timeout_seconds=10,
                          hosts=[{"name": "devbox", "host": "192.0.2.10", "user": "tester",
                                  "key_path": str(key)}])
    r.ssh = SshManager(r.store, r.cfg.ssh)
    r.ssh.request("devbox", "uptime", "wren")
    rid = r.ssh.list_pending()[0].id
    rep = await r.commands.handle(f"!ssh approve {rid} default", identity=op())
    assert "approved for 777s" in rep
    assert r.ssh.window_active("devbox")
    # omitted argument still means one-off (fail-safe)
    r.ssh.request("devbox", "hostname", "wren")
    rid2 = r.ssh.list_pending()[0].id
    rep2 = await r.commands.handle(f"!ssh approve {rid2}", identity=op())
    assert "one-off" in rep2.lower()
    assert r.ssh.get(rid2).seconds == 0

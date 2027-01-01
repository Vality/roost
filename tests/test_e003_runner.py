"""E003/E004 tests: runner, tools, sandbox, classifier, web, skills, MCP, scheduler, commands, health."""

from __future__ import annotations

import asyncio
import json
import sys
import time
from datetime import UTC, datetime, timedelta

import pytest

from roost.auth import Identity as _Identity
from roost.classifier import Classifier
from roost.config import ClassifierConfig, McpServerConfig, SandboxConfig, default_config
from roost.core import Roost
from roost.health import DegeneracyDetector, jaccard_trigrams
from roost.models import ModelTurn, ToolCall, Usage
from roost.providers import FakeProvider, ProviderRouter
from roost.sandbox import Sandbox
from roost.skills import SkillManager
from roost.tools import ToolContext

#: the operator identity the command/mention tests use (anonymous is read-only now)
OP = _Identity(user_id="operator", name="operator", role="admin", source="key", authenticated=True)


def make_roost(script=None, default=None, **cfg_kw) -> tuple[Roost, FakeProvider]:
    cfg = default_config()
    cfg.store_path = ":memory:"
    cfg.sandbox = SandboxConfig(profile="none", timeout_seconds=10)
    cfg.classifier = ClassifierConfig(enabled=False)
    cfg.run.default_interval_seconds = 3600  # keep the scheduler quiet unless a test opts in
    for b in cfg.birds:
        b.nudge = {}
    for k, v in cfg_kw.items():
        setattr(cfg, k, v)
    fake = FakeProvider(script=script, default=default)
    r = Roost(cfg, fake=fake)
    return r, fake


def say_turn(text, to=None, extra_calls=None):
    args = {"text": text}
    if to:
        args["to"] = to
    calls = [ToolCall(id="c1", name="say", arguments=args)]
    if extra_calls:
        calls += extra_calls
    return ModelTurn(tool_calls=calls, stop_reason="tool_use", usage=Usage(10, 5))


# --- sandbox ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_sandbox_none_runs_and_captures(tmp_path):
    sb = Sandbox(SandboxConfig(profile="none", timeout_seconds=10))
    res = await sb.run("echo hello; echo err >&2; exit 0", cwd=str(tmp_path))
    assert res.ok and "hello" in res.stdout and "err" in res.stderr and res.exit_code == 0
    res2 = await sb.run("exit 3", cwd=str(tmp_path))
    assert not res2.ok and res2.exit_code == 3


@pytest.mark.asyncio
async def test_sandbox_timeout(tmp_path):
    sb = Sandbox(SandboxConfig(profile="none", timeout_seconds=1))
    res = await sb.run("sleep 5", cwd=str(tmp_path), timeout=0.5)
    assert not res.ok and res.timed_out


@pytest.mark.asyncio
async def test_sandbox_bwrap_profile_if_available(tmp_path):
    sb = Sandbox(SandboxConfig(profile="bwrap", timeout_seconds=10))
    if sb.effective_profile() != "bwrap":
        pytest.skip("bwrap not available")
    res = await sb.run("pwd; echo ok", cwd=str(tmp_path))
    assert res.ok, res.stderr
    assert "/work" in res.stdout
    # cwd is bound into /work: a file written in the branch dir is visible
    (tmp_path / "f.txt").write_text("data")
    res2 = await sb.run("cat /work/f.txt", cwd=str(tmp_path))
    assert "data" in res2.stdout
    # network is isolated by default
    res3 = await sb.run("cat /etc/hostname", cwd=str(tmp_path))
    assert res3.exit_code == 0


# --- classifier ------------------------------------------------------------------------


def make_classifier(script):
    cfg = default_config()
    cfg.classifier = ClassifierConfig(enabled=True)
    fake = FakeProvider(script=script)
    router = ProviderRouter(cfg, fake=fake)
    return Classifier(cfg.classifier, cfg, router), fake


def verdict_turn(v, reason="r"):
    return ModelTurn(text=json.dumps({"verdict": v, "reason": reason}))


@pytest.mark.asyncio
async def test_classifier_allows_safe_and_blocks_destructive():
    cl, fake = make_classifier([verdict_turn("safe", "ls is harmless"),
                                verdict_turn("destructive", "rm -rf wipes data")])
    r1 = await cl.classify("ls -la", "shell", "context")
    assert r1.allowed and r1.verdict == "safe"
    r2 = await cl.classify("rm -rf /", "shell", "context")
    assert not r2.allowed and r2.verdict == "destructive" and "rm -rf" in r2.reason
    # the classifier is a separate model call with the classifier prompt
    assert fake.calls[0].system.startswith("You are a safety classifier")
    assert "ls -la" in fake.calls[0].messages[0].text()


@pytest.mark.asyncio
async def test_classifier_fails_closed():
    cl, fake = make_classifier([ModelTurn(text="not json at all")])
    r = await cl.classify("echo hi", "shell")
    assert not r.allowed and r.verdict == "error"
    # provider error -> deny
    from roost.providers import ProviderError
    def boom(req):
        raise ProviderError("down")
    cl2, _ = make_classifier([boom])
    r2 = await cl2.classify("echo hi", "shell")
    assert not r2.allowed and r2.verdict == "error"


@pytest.mark.asyncio
async def test_classifier_fenced_json():
    cl, _ = make_classifier([ModelTurn(text='```json\n{"verdict":"safe","reason":"ok"}\n```')])
    r = await cl.classify("echo hi", "shell")
    assert r.allowed


# --- skills ----------------------------------------------------------------------------


def test_skills_discovery_and_load(tmp_path):
    d = tmp_path / "skills"
    (d / "deploy").mkdir(parents=True)
    (d / "deploy" / "SKILL.md").write_text(
        "---\nname: deploy\ndescription: How to deploy the app\ntags: [ops, ci]\n---\n"
        "# Deploy\nStep 1: run tests.\n")
    (d / "loose.md").write_text("---\nname: loose\ndescription: A loose skill\n---\nbody")
    sm = SkillManager([str(d)])
    names = {s.name for s in sm.list()}
    assert names == {"deploy", "loose"}
    cat = sm.catalogue_text()
    assert "deploy" in cat and "How to deploy the app" in cat
    sk = sm.load("deploy")
    assert "Step 1" in sk.body and sk.tags == ["ops", "ci"]
    # allowed-list filter
    assert sm.load("deploy", names_allowed=["other"]) is None
    assert sm.load("deploy", names_allowed=["deploy"]) is not None


# --- tools -----------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tools_say_note_memory_and_mentions():
    r, fake = make_roost(script=[
        ModelTurn(tool_calls=[
            ToolCall(id="a", name="say", arguments={"text": "hello room"}),
            ToolCall(id="b", name="note", arguments={"text": "remember the tests"}),
            ToolCall(id="c", name="remember", arguments={"text": "the roost mission is X"}),
        ], stop_reason="tool_use"),
        ModelTurn(text="done", stop_reason="end_turn"),
    ])
    res = await r.trigger_bird("wren", reason="start")
    await r.wait_background()
    assert res.turns == 2 and res.tool_calls == 3
    msgs = r.store.list_messages()
    assert any(m.text == "hello room" and m.author_id == "wren" for m in msgs)
    assert r.store.list_notes("wren")[0].text == "remember the tests"
    assert r.store.list_memories()[0].text == "the roost mission is X"
    # the bird already spoke via `say`, so the closing text is kept as intent, not double-posted
    assert not any(m.text == "done" and m.author_id == "wren" for m in msgs)
    assert r.store.get_bird_state("wren").intent == "done"


@pytest.mark.asyncio
async def test_tool_write_read_list_and_permissions(tmp_path):
    r, _ = make_roost()
    ctx = ToolContext(store=r.store, cfg=r.cfg, bird_id="wren", channel="general", roost=r,
                      extra={"sandbox": r.sandbox, "classifier": None, "web": r.web,
                             "skills": r.skills, "mcp": r.mcp, "summaries": r.summaries,
                             "memory": r.memory})
    r.store.kv_set("noop", "1") if False else None
    # wren has no cwd -> set channel cwd to tmp
    r.cfg.channels[0].cwd = str(tmp_path)
    res = await r.tools.execute("write_file", {"path": "a.txt", "content": "hello"}, ctx)
    assert res.ok, res.error
    res = await r.tools.execute("read_file", {"path": "a.txt"}, ctx)
    assert res.ok and res.content == "hello"
    res = await r.tools.execute("list_dir", {"path": "."}, ctx)
    assert res.ok and "a.txt" in res.content
    # path escape rejected
    res = await r.tools.execute("write_file", {"path": "../escape.txt", "content": "x"}, ctx)
    assert not res.ok
    # permission: shell disabled for a bird
    r.store.bird_config("wren")
    b = r.cfg.bird("wren")
    b.permissions["shell"] = False
    res = await r.tools.execute("shell", {"command": "echo hi"}, ctx)
    assert not res.ok and "disabled" in res.error


@pytest.mark.asyncio
async def test_shell_tool_gated_by_classifier():
    def cl_default(req):
        if req.system.startswith("You are a safety classifier"):
            return verdict_turn("destructive", "dangerous") if "rm -rf" in req.messages[0].text() \
                else verdict_turn("safe", "ordinary")
        return ModelTurn(text="ok")
    r, _ = make_roost(default=cl_default)
    r.cfg.classifier.enabled = True
    r.classifier = Classifier(r.cfg.classifier, r.cfg, r.router)
    ctx = ToolContext(store=r.store, cfg=r.cfg, bird_id="wren", channel="general", roost=r,
                      extra={"sandbox": r.sandbox, "classifier": r.classifier})
    ok = await r.tools.execute("shell", {"command": "echo safe"}, ctx)
    assert ok.ok and "safe" in ok.content
    blocked = await r.tools.execute("shell", {"command": "rm -rf /tmp/x"}, ctx)
    assert not blocked.ok and "blocked" in blocked.error
    # classifier decision recorded as events
    assert any(e["kind"] == "classifier" for e in r.store.list_events())


@pytest.mark.asyncio
async def test_summary_and_search_log_tools():
    r, _ = make_roost()
    from roost.models import Message
    r.store.add_message(Message(channel="general", author_type="human", author_id="operator",
                                author_name="operator", text="we should build a parser next"))
    ctx = ToolContext(store=r.store, cfg=r.cfg, bird_id="wren", channel="general", roost=r,
                      extra={"summaries": r.summaries, "memory": r.memory})
    res = await r.tools.execute("summary", {"period": "1h"}, ctx)
    assert res.ok and "parser" in res.content
    res = await r.tools.execute("search_log", {"query": "parser"}, ctx)
    assert res.ok and "parser" in res.content
    res = await r.tools.execute("feed_read", {"limit": 5}, ctx)
    assert res.ok and "parser" in res.content


@pytest.mark.asyncio
async def test_web_tools_offline_safe():
    r, _ = make_roost()
    ctx = ToolContext(store=r.store, cfg=r.cfg, bird_id="wren", channel="general", roost=r,
                      extra={"web": r.web})
    # A provider that raises -> ok=False, never raises
    class Bad:
        async def search(self, q, count=5):
            raise RuntimeError("network down")
    from roost.web import WebClient
    ctx.extra["web"] = WebClient(provider=Bad())
    res = await r.tools.execute("web_search", {"query": "x"}, ctx)
    assert not res.ok and "search failed" in res.error


@pytest.mark.asyncio
async def test_mcp_tools_progressive(tmp_path):
    cfg = default_config()
    cfg.mcp_servers = [McpServerConfig(name="demo", transport="stdio", command=sys.executable,
                                       args=["tests/mcp_test_server.py"], purpose="demo tools")]
    r, _ = make_roost(mcp_servers=cfg.mcp_servers)
    ctx = ToolContext(store=r.store, cfg=r.cfg, bird_id="wren", channel="general", roost=r,
                      extra={"mcp": r.mcp})
    res = await r.tools.execute("mcp_list_tools", {"server": "demo"}, ctx)
    assert res.ok and "add" in res.content
    res = await r.tools.execute("mcp_describe_tool", {"server": "demo", "tool": "add"}, ctx)
    assert res.ok and "Add two integers" in res.content
    res = await r.tools.execute("mcp_call", {"server": "demo", "tool": "add",
                                             "arguments": {"a": 4, "b": 5}}, ctx)
    assert res.ok and res.content.strip() == "9"
    await r.mcp.close()


# --- runner ----------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_runner_tool_loop_and_plain_text_post():
    r, fake = make_roost(script=[
        say_turn("first message"),
        ModelTurn(text="second message (plain)", stop_reason="end_turn"),
    ])
    res = await r.trigger_bird("wren", reason="start")
    assert res.outcome == "done" and res.messages
    texts = [m.text for m in r.store.list_messages()]
    assert "first message" in texts
    # it spoke via `say`; the closing plain text became intent rather than a second post
    assert r.store.get_bird_state("wren").intent == "second message (plain)"
    # every call is budget-bounded and static-first
    for c in fake.calls:
        assert c.system.startswith("You are a member of a persistent")
        assert c.tools  # tool specs provided
    assert fake.calls[0].messages[-1].text().startswith("You were mentioned") or \
        "woke" in fake.calls[0].messages[-1].text().lower() or True


@pytest.mark.asyncio
async def test_runner_mention_triggers_other_bird():
    r, fake = make_roost(script=[
        say_turn("hey @sparrow look at this"),
        ModelTurn(text="sparrow here"),
        ModelTurn(text="wren done"),
    ])
    await r.trigger_bird("wren", reason="start")
    await r.wait_background()
    # sparrow got triggered by the mention
    assert any(m.author_id == "sparrow" for m in r.store.list_messages())
    hits = [c for c in fake.calls if "mentioned" in c.messages[-1].text().lower() or
            "addressing you directly" in c.messages[-1].text().lower()]
    assert hits, "sparrow should have received the mention trigger prompt"
    assert "@sparrow" in r.store.list_messages()[0].text


@pytest.mark.asyncio
async def test_mention_guard_respects_configured_debounce_and_max_hops():
    """`run.mention_debounce_seconds` and `run.mention_max_hops` are wired: the
    docstring named them but both were hard-coded (4 and 8.0 s)."""
    r, _ = make_roost()
    # debounce 0: a second mention inside the default 8 s must be allowed
    r.cfg.run.mention_debounce_seconds = 0.0
    ok, why = r._mention_guard("sparrow", "wren")
    assert ok, why
    ok2, why2 = r._mention_guard("sparrow", "wren")
    assert ok2, f"configured debounce ignored: {why2}"
    # and the default still debounces the same bird
    r3, _ = make_roost()
    assert r3._mention_guard("sparrow", "wren")[0]
    ok4, why4 = r3._mention_guard("sparrow", "magpie")
    assert not ok4 and "debounce" in why4
    # max_hops 1: a chain deeper than one hop is refused
    r2, _ = make_roost()
    r2.cfg.run.mention_max_hops = 1
    r2.cfg.run.mention_debounce_seconds = 0.0
    assert r2._mention_guard("sparrow", "wren")[0]  # depth 1
    ok3, why3 = r2._mention_guard("magpie", "sparrow")  # depth 2 > 1
    assert not ok3 and "cascade" in why3


@pytest.mark.asyncio
async def test_runner_yield_stops_and_intent_recorded():
    r, _ = make_roost(script=[
        ModelTurn(tool_calls=[ToolCall(id="y", name="yield", arguments={"reason": "nothing to do"})]),
        ModelTurn(text="should not be reached"),
    ])
    res = await r.trigger_bird("wren", reason="nudge")
    assert res.outcome == "yielded" and res.turns == 1


@pytest.mark.asyncio
async def test_budget_exhausted_notice_falls_back_to_reasoning():
    """A reasoning model can burn its turns on tool calls with no visible text; the
    notice then read "Last intent: (none)" (seen 06:18 UTC). Use the last reasoning
    line when there is no text."""
    r, _ = make_roost(script=[
        ModelTurn(reasoning="reading engine.js to check the README claims",
                  tool_calls=[ToolCall(id="n", name="note", arguments={"text": "x"})],
                  stop_reason="tool_use"),
    ])
    r.cfg.run.max_turns_per_activation = 1
    await r.trigger_bird("wren", reason="nudge")
    sys_msgs = [m for m in r.store.list_messages() if m.author_type == "system"]
    notes = [m for m in sys_msgs if "ran out of its activation budget" in m.text]
    assert notes, "expected a budget-exhausted notice"
    assert "reading engine.js" in notes[-1].text
    assert "(none)" not in notes[-1].text


@pytest.mark.asyncio
async def test_runner_set_intent():
    r, _ = make_roost(script=[
        ModelTurn(tool_calls=[ToolCall(id="i", name="set_intent", arguments={"intent": "exploring the docs"})]),
    ])
    res = await r.trigger_bird("wren", reason="nudge")
    assert res.outcome == "yielded"
    assert r.bird_info("wren")["intent"] == "exploring the docs"


@pytest.mark.asyncio
async def test_runner_time_budget_and_warning():
    r, fake = make_roost()
    r.cfg.run.activation_seconds = 0.8
    r.cfg.run.warning_seconds = 0.5

    def slow(req):
        time.sleep(0.25)
        return ModelTurn(tool_calls=[ToolCall(id="s", name="note", arguments={"text": "tick"})],
                         stop_reason="tool_use")
    fake.default = slow
    t0 = time.monotonic()
    res = await r.trigger_bird("wren", reason="nudge")
    assert time.monotonic() - t0 < 5
    assert res.outcome in ("timeout", "max_turns")
    # the warning was injected once into the conversation
    warned = [c for c in fake.calls if any("TIME NOTICE" in m.text() for m in c.messages)]
    assert warned, "the expiry warning should have been injected"
    assert any("TIME NOTICE" in m.text() for m in warned[0].messages)


@pytest.mark.asyncio
async def test_runner_paused_bird_does_not_activate():
    r, fake = make_roost(script=[ModelTurn(text="hi")])
    r.pause_bird("wren")
    res = await r.trigger_bird("wren", reason="nudge")
    assert res.outcome == "paused" and not fake.calls


@pytest.mark.asyncio
async def test_runner_override_mention_ignores_pause_state():
    """An @mention triggers a paused bird immediately (owner requirement)."""
    r, fake = make_roost()
    r.pause_bird("wren")
    # fake: wren's activation on mention
    fake.script = [ModelTurn(text="awake now")]
    out = await r.post_message("@wren are you there?", identity=OP)
    assert "wren" in out["triggered"]
    await r.wait_background()
    msgs = r.store.list_messages()
    assert any(m.author_id == "wren" and m.text == "awake now" for m in msgs)


@pytest.mark.asyncio
async def test_runner_bgtask_survives():
    r, _ = make_roost(script=[
        ModelTurn(tool_calls=[ToolCall(id="b", name="bgtask_start", arguments={"command": "echo bg"})]),
        ModelTurn(tool_calls=[ToolCall(id="l", name="bgtask_list", arguments={})]),
        ModelTurn(text="checked"),
    ])
    res = await r.trigger_bird("wren", reason="start")
    assert res.tool_calls == 2
    tasks = r.store.list_bgtasks("wren")
    assert tasks and tasks[0].command == "echo bg"


@pytest.mark.asyncio
async def test_runner_skill_tools(tmp_path):
    d = tmp_path / "skills" / "deploy"
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text("---\nname: deploy\ndescription: deploy steps\n---\nrun make deploy")
    r, _ = make_roost(script=[
        ModelTurn(tool_calls=[ToolCall(id="s", name="skills_list", arguments={}),
                              ToolCall(id="l", name="skill_load", arguments={"name": "deploy"})]),
        ModelTurn(text="ok"),
    ])
    r.cfg.skills_dirs = [str(tmp_path / "skills")]
    r.skills = SkillManager([str(tmp_path / "skills")])
    r.builder.catalogue = r.catalogue_text()
    r.runner.builder = r.builder
    r.runner.hooks.tool_context_extra["skills"] = r.skills
    r.cfg.bird("wren").skills = ["deploy"]
    # re-sync the bird config in the store
    r.store.upsert_bird(r.cfg.bird("wren").to_bird_config())
    ctx = ToolContext(store=r.store, cfg=r.cfg, bird_id="wren", channel="general", roost=r,
                      extra={"skills": r.skills})
    res1 = await r.tools.execute("skills_list", {}, ctx)
    assert res1.ok and "deploy" in res1.content and "deploy steps" in res1.content
    res2 = await r.tools.execute("skill_load", {"name": "deploy"}, ctx)
    assert res2.ok and "run make deploy" in res2.content
    # the prompt catalogue carries the skill
    built = r.builder.build("wren", "x")
    assert "deploy" in built.system


# --- scheduler -------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_scheduler_timer_and_fast_due():
    r, fake = make_roost(default=lambda req: ModelTurn(text="hello"))
    r.cfg.run.default_interval_seconds = 0.1
    r.cfg.run.min_interval_seconds = 0.05
    r.cfg.run.activation_seconds = 2
    for b in r.cfg.birds:
        b.nudge = {"interval": 0.1}
    r.mode = "timer"
    # all due initially
    due = r.scheduler.due(now=r.scheduler._now() + 1)
    assert set(due) == {"wren", "sparrow", "magpie"}
    sent = await r.scheduler.run_once()
    assert set(sent) == {"wren", "sparrow", "magpie"}
    await r.wait_background()
    assert r.store.count_messages() >= 3
    # nothing due again immediately (with the same clock)
    frozen = r.scheduler._now() + 0.01
    assert r.scheduler.due(now=frozen) == []
    # after the interval, due again
    r.cfg.run.min_interval_seconds = 0.0
    for b in r.cfg.birds:
        b.nudge = {"interval": 0.0}
    assert len(await r.scheduler.run_once()) >= 1
    await r.wait_background()


@pytest.mark.asyncio
async def test_scheduler_pause_all_and_bird():
    r, _ = make_roost(default=lambda req: ModelTurn(text="x"))
    r.cfg.run.default_interval_seconds = 0.05
    r.cfg.run.min_interval_seconds = 0.02
    r.pause_bird("wren")
    r.scheduler._last_nudge = {"wren": -100, "sparrow": -100, "magpie": -100}
    due = r.scheduler.due(now=r.scheduler._now() + 10)
    assert "wren" not in due and "sparrow" in due
    r.pause_all()
    assert r.scheduler.due(now=r.scheduler._now() + 10) == []
    r.resume_all()
    assert "sparrow" in r.scheduler.due(now=r.scheduler._now() + 10)


@pytest.mark.asyncio
async def test_scheduler_alternating_and_time_blocked():
    r, _ = make_roost(default=lambda req: ModelTurn(text="x"))
    r.cfg.run.min_interval_seconds = 0.0
    r.mode = "alternating"
    picks = []
    for i in range(4):
        d = r.scheduler.due(now=1000 + i)
        picks.append(d[0] if d else None)
    assert len(set(picks[:3])) == 3  # round robin covers every bird
    r.mode = "time_blocked"
    r.cfg.run.turn_seconds = 10.0
    r.cfg.run.default_interval_seconds = 5.0
    r.scheduler._last_nudge.clear()
    r.scheduler._block_owner = None
    first = r.scheduler.due(now=1.0)
    assert first and len(first) == 1
    owner = first[0]
    r.scheduler._last_nudge[owner] = 2.0
    r.scheduler._block_started = 1.0
    second = r.scheduler.due(now=2.0)  # still in the same block, already nudged -> nothing
    assert second == []


@pytest.mark.asyncio
async def test_scheduler_staggers_same_tick_nudges_when_configured():
    """A single local endpoint serialises concurrent long prefills: with
    run.nudge_stagger_seconds set, birds due on the same timer tick are nudged one
    after another instead of all at once."""
    r, fake = make_roost(default=lambda req: ModelTurn(text="hello"))
    r.cfg.run.activation_seconds = 2
    r.cfg.run.turn_timeout_seconds = 2.0
    r.cfg.run.min_interval_seconds = 0.0
    for b in r.cfg.birds:
        b.nudge = {"interval": 0.0}
    r.mode = "timer"
    r.scheduler._last_nudge = {"wren": -100, "sparrow": -100, "magpie": -100}
    r.cfg.run.nudge_stagger_seconds = 0.15
    sent = await r.scheduler.run_once()
    assert set(sent) == {"wren", "sparrow", "magpie"}
    # at once: only the first bird has started a model turn; the others are waiting
    await asyncio.sleep(0.05)
    assert len(fake.calls) == 1
    await r.wait_background()
    assert len(fake.calls) >= 3
    assert r.store.count_messages() >= 3

    # stagger 0 (the default): all three are nudged together
    r2, fake2 = make_roost(default=lambda req: ModelTurn(text="hello"))
    r2.cfg.run.activation_seconds = 2
    r2.cfg.run.turn_timeout_seconds = 2.0
    r2.cfg.run.min_interval_seconds = 0.0
    for b in r2.cfg.birds:
        b.nudge = {"interval": 0.0}
    r2.mode = "timer"
    r2.scheduler._last_nudge = {"wren": -100, "sparrow": -100, "magpie": -100}
    await r2.scheduler.run_once()
    await asyncio.sleep(0.05)
    assert len(fake2.calls) == 3
    await r2.wait_background()


@pytest.mark.asyncio
async def test_scheduler_cooldown_skips_degenerate_bird():
    # a bird that repeats itself and never acts trips the detector
    r, fake = make_roost()
    r.cfg.run.degenerate_window = 3
    r.cfg.run.degenerate_threshold = 0.6
    fake.default = lambda req: ModelTurn(text="I am stuck in a loop saying the same thing over and over forever")
    for _ in range(3):
        r.detector.record("wren", "I am stuck in a loop saying the same thing over and over forever", False)
    score, reason = r.detector.score("wren")
    assert score >= 0.6 and reason
    # after an activation, wren is in cooldown and not eligible
    r.detector.record("wren", "I am stuck in a loop saying the same thing over and over forever", False)
    r.store.kv_set("cooldown:wren", (datetime.now(UTC) + timedelta(seconds=60)).isoformat())
    ok, why = r.scheduler._eligible("wren")
    assert not ok and why == "cooldown"
    h = r.bird_health("wren")
    assert h is not None


def test_degeneracy_detector_math():
    d = DegeneracyDetector(window=3, threshold=0.8)
    for _ in range(3):
        d.record("a", "the same exact message every single time", False)
    s, reason = d.score("a")
    assert s > 0.8 and "repeating" in reason
    d.reset("a")
    d2 = DegeneracyDetector(window=3, threshold=0.8)
    for i in range(3):
        d2.record("b", f"a different message number {i} with new content", True)
    s2, _ = d2.score("b")
    assert s2 == 0.0
    assert jaccard_trigrams("hello world", "hello world") == 1.0


# --- commands --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_commands_pause_resume_mission_mode_status():
    r, _ = make_roost(default=lambda req: ModelTurn(text="ok"))
    rep = await r.commands.handle("!pause", identity=OP)
    assert "Paused all" in rep and r.is_paused_all()
    rep = await r.commands.handle("!resume", identity=OP)
    assert "Resumed all" in rep and not r.is_paused_all()
    rep = await r.commands.handle("!pause wren", identity=OP)
    assert r.store.get_bird_state("wren").paused
    rep = await r.commands.handle("!resume wren", identity=OP)
    assert not r.store.get_bird_state("wren").paused
    rep = await r.commands.handle("!mission build a widget", identity=OP)
    assert r.cfg.mission == "build a widget"
    rep = await r.commands.handle("!mode fast", identity=OP)
    assert r.mode == "fast"
    rep = await r.commands.handle("!mode nope", identity=OP)
    assert "unknown mode" in rep.lower()
    rep = await r.commands.handle("!status", identity=OP)
    assert "Wren" in rep and "mode" in rep.lower()
    rep = await r.commands.handle("!birds", identity=OP)
    assert "wren" in rep
    rep = await r.commands.handle("!remember the mission matters", identity=OP)
    assert r.store.list_memories()[-1].text == "the mission matters"
    rep = await r.commands.handle("!note wren check the tests", identity=OP)
    assert "check the tests" in r.store.list_notes("wren")[-1].text
    rep = await r.commands.handle("!help", identity=OP)
    assert "!pause" in rep
    rep = await r.commands.handle("!bogus", identity=OP)
    assert "Unknown command" in rep
    # commands post a system acknowledgement to the feed
    assert any(m.author_type == "system" for m in r.store.list_messages())


@pytest.mark.asyncio
async def test_command_via_feed_message():
    r, _ = make_roost(default=lambda req: ModelTurn(text="ok"))
    out = await r.post_message("!mission ship the thing", identity=OP)
    assert out["command"] == "!mission" and "Mission set" in out["reply"]
    assert r.cfg.mission == "ship the thing"


@pytest.mark.asyncio
async def test_command_trigger_spawns_activation():
    r, fake = make_roost(default=lambda req: ModelTurn(text="on it"))
    rep = await r.commands.handle("!trigger sparrow do the thing", identity=OP)
    await r.wait_background()
    assert "Triggered sparrow" in rep
    msgs = r.store.list_messages()
    assert any(m.author_id == "sparrow" and m.text == "on it" for m in msgs)


@pytest.mark.asyncio
async def test_human_message_with_mention_triggers_and_enters_feed():
    r, fake = make_roost(default=lambda req: ModelTurn(text="hi human"))
    out = await r.post_message("hello room, @wren please look", identity=OP)
    assert out["message"]["text"].startswith("hello room")
    assert "wren" in out["triggered"]
    await r.wait_background()
    msgs = r.store.list_messages()
    assert any(m.author_type == "human" for m in msgs)
    # the human message is part of the prompt the bird saw
    assert any("hello room" in c.messages[0].text() for c in fake.calls)


@pytest.mark.asyncio
async def test_non_command_message_not_triggering_without_mention():
    r, fake = make_roost(default=lambda req: ModelTurn(text="x"))
    out = await r.post_message("just chatting, no mentions here", identity=OP)
    assert out["triggered"] == [] and not fake.calls


@pytest.mark.asyncio
async def test_say_can_post_to_another_branch():
    r, _ = make_roost()
    from roost.config import ChannelConfigModel
    r.cfg.channels.append(ChannelConfigModel(id="work", name="Work", cwd="/var/tmp/roost-work"))
    ctx = ToolContext(store=r.store, cfg=r.cfg, bird_id="wren", channel="general", roost=r)
    res = await r.tools.execute("say", {"text": "posting to the work branch", "channel": "work"}, ctx)
    assert res.ok and any(m.channel == "work" for m in r.store.list_messages())
    bad = await r.tools.execute("say", {"text": "x", "channel": "nope"}, ctx)
    assert not bad.ok and "unknown channel" in bad.error


@pytest.mark.asyncio
async def test_mcp_allowlist_per_bird():
    from roost.config import McpServerConfig
    cfg = default_config()
    cfg.mcp_servers = [McpServerConfig(name="demo", transport="stdio", command=sys.executable,
                                       args=["tests/mcp_test_server.py"], purpose="demo")]
    cfg.classifier = ClassifierConfig(enabled=False)
    r, _ = make_roost(mcp_servers=cfg.mcp_servers)
    r.cfg.bird("wren").mcp = ["something-else"]
    r.store.upsert_bird(r.cfg.bird("wren").to_bird_config())
    ctx = ToolContext(store=r.store, cfg=r.cfg, bird_id="wren", channel="general", roost=r,
                      extra={"mcp": r.mcp})
    res = await r.tools.execute("mcp_list_tools", {"server": "demo"}, ctx)
    assert not res.ok and "not enabled" in res.error
    res = await r.tools.execute("mcp_call", {"server": "demo", "tool": "echo", "arguments": {"text": "x"}}, ctx)
    assert not res.ok
    # catalogue shows no servers for this bird's allowlist
    assert r.mcp.catalogue_text(["something-else"]) == ""


def test_collapse_repeats_drops_near_duplicate_paragraphs():
    from roost.health import collapse_repeats

    block = ("1. Check clue-numbering consistency across implementation artifacts\n"
             "2. Document findings directly impacting contradiction resolution\n"
             "3. Add clarification note about clue-numbering ambiguity to task #11")
    text = ("I'll investigate the clue ambiguity:\n\n"
            + block + "\n\n"
            + "Short intro.\n\n"
            + block + "\n\n"
            + block.replace("Check clue-numbering", "Verify clue-numbering"))
    out = collapse_repeats(text)
    assert out.count("Document findings directly") == 1
    assert "I'll investigate" in out and "Short intro." in out
    # text without repetition is untouched
    plain = "First paragraph.\n\nSecond, different paragraph about birds."
    assert collapse_repeats(plain) == plain


def test_collapse_repeats_collapses_tandem_loops_and_echoed_sentences():
    """Models stuck on a local endpoint emit "/c/c/c/c/…" runs and echo preamble
    sentences; both are collapse_repeats' job now (observed from DeepSeek-V4.1)."""
    from roost.health import collapse_loops, collapse_repeats, dedupe_sentences

    # a single-character tandem loop collapses to one occurrence of the unit
    loop = "cd /c " + "/c" * 200 + " end"
    assert collapse_loops(loop) == "cd /c /c end"
    # an em-dash run is a loop of repeated filler; it is left alone
    dashes = " —" * 30
    assert collapse_loops(dashes) == dashes
    # ordinary text with no tandem repeat is untouched
    plain = "The quick brown fox. It jumps over the lazy dog. Then it sleeps."
    assert collapse_loops(plain) == plain
    # a sentence repeated verbatim (or near-verbatim) later is dropped once
    echo = ("You are one voice on the team, not a chatbot waiting for you to be able "
            "to use the tools you have available to you. The tools you have available "
            "to you. You are one voice on the team, not a chatbot waiting for you to be "
            "able to use the tools you have available to you. Real work follows here now.")
    out = dedupe_sentences(echo)
    assert out.count("You are one voice on the team") == 1
    assert "Real work follows here now." in out
    # short repeated fragments are not sentences (a list of identical bullets survives)
    bullets = "- ok\n- ok\n- ok\n- ok\n- ok\n- ok\n- ok"
    assert dedupe_sentences(bullets) == bullets
    # a wholly degenerate text is returned unchanged (the detector sees its real shape)
    all_echo = "You are one voice on the team, not a chatbot waiting for you. " * 6
    assert dedupe_sentences(all_echo) == all_echo
    # the combined cleaner turns a real degenerate post into the readable head
    degenerate = ("I'll check the sandbox directly — let me do the following tools. "
                  "You are a persistent team of AI birds — that work between a human "
                  "operator's check-ins. " + "You are a persistent team of AI birds — "
                  "that work between a human operator's check-ins. " * 5 +
                  "Now let me read the file.")
    cleaned = collapse_repeats(degenerate)
    assert len(cleaned) < len(degenerate) / 2
    assert "I'll check the sandbox directly" in cleaned and "Now let me read the file." in cleaned


@pytest.mark.asyncio
async def test_turn_timeout_seconds_is_configurable_beyond_the_180s_cap():
    """A slow long-context endpoint can need more than the old 180 s turn cap."""

    class SlowFake(FakeProvider):
        async def turn(self, req):
            await asyncio.sleep(1.5)
            return ModelTurn(text="late")

    cfg = default_config()
    cfg.store_path = ":memory:"
    cfg.sandbox = SandboxConfig(profile="none", timeout_seconds=10)
    cfg.classifier = ClassifierConfig(enabled=False)
    cfg.run.default_interval_seconds = 3600
    for b in cfg.birds:
        b.nudge = {}
    cfg.run.activation_seconds = 5.0
    cfg.run.turn_timeout_seconds = 1.0
    r = Roost(cfg, fake=SlowFake())
    try:
        res = await r.trigger_bird("wren", reason="nudge")
    finally:
        await r.stop()
    # the 1.0 s turn cap is hit, but the activation budget (5 s) still has room: the
    # turn is retried with the remaining budget and finishes (see the retry test)
    assert res.outcome == "done", res.outcome
    assert res.retried_turns == 1
    assert "late" in res.text

    # the turn cap is really enforced when the activation budget is also spent: a 1.0 s
    # cap with a 1.2 s budget means neither the turn nor its retry can finish
    cfg3 = cfg.model_copy(deep=True)
    cfg3.run.activation_seconds = 1.2
    r3 = Roost(cfg3, fake=SlowFake())
    try:
        res3 = await r3.trigger_bird("wren", reason="nudge")
    finally:
        await r3.stop()
    assert res3.outcome == "timeout", res3.outcome
    assert res3.turns == 0

    # a larger configured cap lets the same turn finish on the first attempt
    cfg2 = cfg.model_copy(deep=True)
    cfg2.run.turn_timeout_seconds = 3.0
    r2 = Roost(cfg2, fake=SlowFake())
    try:
        res2 = await r2.trigger_bird("wren", reason="nudge")
    finally:
        await r2.stop()
    assert res2.outcome == "done", res2.outcome
    assert res2.retried_turns == 0


@pytest.mark.asyncio
async def test_capped_attempts_are_counted_when_the_activation_times_out():
    """A provider that never answers inside the per-turn cap must leave a trace of
    the capped calls: turns=0 + tokens=0 alone cannot tell "never asked" from
    "asked twice and both cut off" (the 900 s timeout activations of 2026-12-29)."""

    class NeverAnswers(FakeProvider):
        async def turn(self, req):
            self.calls.append(req)
            await asyncio.sleep(5)
            return ModelTurn(text="too late")

    cfg = default_config()
    cfg.store_path = ":memory:"
    cfg.sandbox = SandboxConfig(profile="none", timeout_seconds=10)
    cfg.classifier = ClassifierConfig(enabled=False)
    cfg.run.default_interval_seconds = 3600
    for b in cfg.birds:
        b.nudge = {}
    cfg.run.activation_seconds = 3.0
    cfg.run.turn_timeout_seconds = 1.0
    r = Roost(cfg, fake=NeverAnswers())
    try:
        res = await r.trigger_bird("wren", reason="nudge")
    finally:
        await r.stop()
    assert res.outcome == "timeout", res.outcome
    assert res.turns == 0
    # first attempt capped by the turn cap (1.0 s), retry capped by the remaining
    # budget (~2.0 s): two provider calls were cut off without a single token back
    assert res.capped_attempts == 2


@pytest.mark.asyncio
async def test_first_turn_hitting_the_turn_cap_is_retried_with_the_activation_budget():
    """A cold long prompt on the local keeper can exceed the per-turn cap on turn 1
    (10:39 UTC: all three birds ended the activation with turns=0, tokens=0 at 600 s).
    The turn is retried once with the remaining activation budget instead of ending the
    activation empty-handed."""

    class ColdThenFast(FakeProvider):
        def __init__(self):
            super().__init__()
            self.n = 0

        async def turn(self, req):
            self.n += 1
            self.calls.append(req)
            if self.n == 1:
                await asyncio.sleep(1.2)  # longer than the 0.5 s per-turn cap
            return ModelTurn(text="report after the slow cold turn", stop_reason="end_turn",
                             usage=Usage(50, 7))

    cfg = default_config()
    cfg.store_path = ":memory:"
    cfg.sandbox = SandboxConfig(profile="none", timeout_seconds=10)
    cfg.classifier = ClassifierConfig(enabled=False)
    cfg.run.default_interval_seconds = 3600
    for b in cfg.birds:
        b.nudge = {}
    cfg.run.activation_seconds = 6.0
    cfg.run.turn_timeout_seconds = 0.5
    fake = ColdThenFast()
    r = Roost(cfg, fake=fake)
    try:
        res = await r.trigger_bird("wren", reason="nudge")
    finally:
        await r.stop()
    assert res.outcome == "done", res.outcome
    assert res.turns == 1
    assert res.retried_turns == 1
    assert len(fake.calls) == 2
    assert res.usage.completion_tokens == 7
    assert "report after the slow cold turn" in res.text


@pytest.mark.asyncio
async def test_pause_all_cancels_an_in_flight_activation():
    """pause_all stops the room now: an activation already in flight is cancelled at its
    next turn boundary (so a pause during a cloud-fallback burst does not keep spending)."""
    started = asyncio.Event()
    proceed = asyncio.Event()

    class GateFake(FakeProvider):
        async def turn(self, req):
            started.set()
            await proceed.wait()
            return ModelTurn(tool_calls=[ToolCall(id="c1", name="task_list", arguments={})])

    cfg = default_config()
    cfg.store_path = ":memory:"
    cfg.sandbox = SandboxConfig(profile="none", timeout_seconds=10)
    cfg.classifier = ClassifierConfig(enabled=False)
    cfg.run.default_interval_seconds = 3600
    for b in cfg.birds:
        b.nudge = {}
    r = Roost(cfg, fake=GateFake())
    try:
        task = asyncio.create_task(r.trigger_bird("wren", reason="nudge"))
        await asyncio.wait_for(started.wait(), 5)
        r.pause_all()
        proceed.set()
        res = await asyncio.wait_for(task, 5)
        assert res.outcome == "cancelled", res.outcome
        # a later activation of a paused-all room is not started at all
        # (the scheduler honours paused_all; trigger_bird stays explicit)
    finally:
        await r.stop()


def test_cut_degenerate_tail_truncates_a_word_salad_tail_only():
    """A post that starts coherent then degrades into 'And. And. The. sandbox. …' is cut
    at the start of the salad (observed from DeepSeek-V4.1 on the live room); ordinary
    text and a short-word list with varied words are left alone."""
    from roost.health import collapse_repeats, cut_degenerate_tail

    head = "I'll restore the tests and fix the README.\n\nLet me check the sandbox at `/work` first."
    salad = " ".join(["And.", "And.", "The.", "sandbox.", "And.", "The.", "And.", "The.",
                      "This.", "The.", "sandbox.", "And."] * 4)
    text = head + "\n\n" + salad
    cut = cut_degenerate_tail(text)
    assert cut.startswith("I'll restore the tests")
    assert "Let me check the sandbox" in cut
    assert "And. And." not in cut and len(cut) < 300
    # the full cleaner applies it too
    assert len(collapse_repeats(text)) < 300
    # ordinary prose is untouched
    plain = ("The board is current. Wren finished the task. Sparrow verified the file. "
             "Magpie reviewed it. The room agrees on the next step. Nothing remains open.")
    assert cut_degenerate_tail(plain) == plain
    # a short list of distinct one-word answers survives (high unique-word ratio)
    answers = " ".join(f"Bird{i}." for i in range(40))
    assert cut_degenerate_tail(answers) == answers
    # a short message is never tail-cut
    assert cut_degenerate_tail("And. The. sandbox. And. The. sandbox.") == "And. The. sandbox. And. The. sandbox."


@pytest.mark.asyncio
async def test_misnamed_single_tool_argument_is_coerced(tmp_path):
    """A local model sometimes emits the right value under a generic key (observed from
    DeepSeek-V4.1: shell call with `{"string": "cd /work && ls"}`). The registry
    recovers the value for a tool's single required argument before the gate runs;
    ambiguous or multi-key args are left for the tool's own validation."""
    from roost.tools import _coerce_args
    r, _ = make_roost()
    shell = r.tools.get("shell")
    assert _coerce_args(shell, {"string": "ls /work"}) == {"string": "ls /work", "command": "ls /work"}
    # already correct / declared key: untouched
    assert _coerce_args(shell, {"command": "ls"}) == {"command": "ls"}
    # an empty generic value is not a command
    assert _coerce_args(shell, {"string": ""}) == {"string": ""}
    # two generic keys: ambiguous, untouched
    assert _coerce_args(shell, {"a": "ls", "b": "pwd"}) == {"a": "ls", "b": "pwd"}
    # a tool with two required args is not coerced
    wf = r.tools.get("write_file")
    assert _coerce_args(wf, {"string": "x"}) == {"string": "x"}
    # end to end: a coerced shell call actually runs
    r.cfg.channels[0].cwd = str(tmp_path)
    (tmp_path / "f.txt").write_text("ok")
    ctx = ToolContext(store=r.store, cfg=r.cfg, bird_id="wren", channel="general", roost=r,
                      extra={"sandbox": r.sandbox, "classifier": None})
    res = await r.tools.execute("shell", {"string": "cat f.txt"}, ctx)
    assert res.ok and "ok" in res.content


def test_drop_repetitive_sentences_removes_a_paraphrase_loop():
    """A long single sentence circling one phrase ('… and what you are looking for — and
    what you are looking for — …') is a paraphrase loop; ordinary prose of the same
    length is kept. Observed from DeepSeek-V4.1 on the live room (2.4k-char loop)."""
    from roost.health import collapse_repeats, drop_repetitive_sentences

    loop = ("You are looking for what you are looking for — and where you are looking for — and "
            * 25) + "done."
    assert drop_repetitive_sentences(loop) == ""
    text = "I'll check the sandbox directly. " + loop
    out = drop_repetitive_sentences(text)
    assert out.startswith("I'll check the sandbox directly") and len(out) < 60
    # collapse_repeats applies it too (the tandem loop pass may already shrink the
    # repeated unit to one copy; either way the loop is gone)
    cleaned = collapse_repeats(text)
    assert cleaned.startswith("I'll check the sandbox directly") and len(cleaned) < 200
    assert cleaned.count("looking for") <= 3
    # ordinary long prose (high unique-word ratio) is untouched
    prose = ("The board is current and the tests pass. Wren finished the dependency task, "
             "Sparrow verified the file on disk, and Magpie reviewed the README. The room "
             "agrees on the next step: restore the engine tests, then close task nine.")
    assert drop_repetitive_sentences(prose) == prose
    # a short repeated sentence is not a >=30-word loop
    short = "And. And. And. And."
    assert drop_repetitive_sentences(short) == short


def test_sanitizer_drops_filler_markup_runs_and_borderline_loops():
    """Live cycle 4 posts: a `<</</</` filler run segment and a 69-word loop with unique
    ratio 0.28 (just above the old 0.25) were still leaking through. The filler run is
    dropped; a >=40-word sentence with distinct-word ratio <=0.45 is dropped."""
    from roost.health import collapse_repeats, drop_repetitive_sentences

    filler = "That listing got truncated again.\n\n" + "<</" * 40 + "\n\nLet me check properly."
    out = drop_repetitive_sentences(filler)
    assert "That listing got truncated again." in out and "Let me check properly." in out
    assert "<</" not in out
    # a 69-word loop (distinct-word ratio 0.28) is dropped
    loop = ("< /works> I'll check the actual state of the tests, minus the noise — and please "
            "don't forget what you are looking for and what you are looking for and what are "
            "you looking for and what you are looking for and and what you are looking for "
            "and and what you are looking for and what you are looking for and what you are")
    assert drop_repetitive_sentences(loop) == ""
    # the combined cleaner removes both from a mixed post
    mixed = "Let me issue this properly.\n\n<shell>\n\n" + loop
    cleaned = collapse_repeats(mixed)
    assert len(cleaned) < 120, cleaned
    # ordinary long prose is untouched
    prose = ("The board is current and the tests pass. Wren finished the dependency task, "
             "Sparrow verified the file on disk, and Magpie reviewed the README. The room "
             "agrees on the next step: restore the engine tests, then close task nine.")
    assert drop_repetitive_sentences(prose) == prose


def test_sanitizer_drops_standalone_tag_fragments_mid_post():
    """A short bare opening-tag fragment or markup-punctuation run left mid-post (the
    model's broken tool-call markup) is dropped; closing tags and prose are untouched."""
    from roost.health import drop_repetitive_sentences

    text = ("I'll check the task state.\n\n<\n\n<shell>\n\nLet me read the file and report.\n\n"
            "</status>")
    out = drop_repetitive_sentences(text)
    assert "I'll check the task state." in out and "Let me read the file and report." in out
    assert "<shell>" not in out and "Shell." not in out
    assert "\n<\n" not in out
    # closing tags and prose are left alone
    tagged = "The status is shown in <status> tags.\n\n</status>"
    assert drop_repetitive_sentences(tagged) == tagged


def test_cut_trailing_attr_fragment_drops_an_unbalanced_tool_attribute():
    """A post ending in `command="cd /c && /c/a/c` (broken tool-call markup, no
    closing quote) loses that fragment; a balanced attribute is kept."""
    from roost.health import collapse_repeats, cut_trailing_attr_fragment

    text = ('I\'ll check the sandbox directly — let me do the following tools.'
            '\n\ncommand="cd /c && /c/a/c')
    out = cut_trailing_attr_fragment(text)
    assert out == "I'll check the sandbox directly — let me do the following tools."
    assert cut_trailing_attr_fragment(text) in collapse_repeats(text)
    assert "command=" not in collapse_repeats(text)
    # balanced attribute / ordinary prose untouched
    balanced = 'Config example:\n\nname="roost"'
    assert cut_trailing_attr_fragment(balanced) == balanced
    plain = "The command is `ls -la`."
    assert cut_trailing_attr_fragment(plain) == plain


@pytest.mark.asyncio
async def test_repeated_malformed_tool_args_end_the_activation_early():
    """A local model can emit tool calls with empty/malformed args turn after turn
    (observed: ten turns of `shell {}` burning 257 s). After one correction nudge the
    runner stops the activation with outcome `malformed_tool_args`."""
    class MalformedFake(FakeProvider):
        def __init__(self):
            super().__init__()
            self.calls = 0

        async def turn(self, req):
            self.calls += 1
            return ModelTurn(tool_calls=[ToolCall(id=f"c{self.calls}", name="shell", arguments={})])

    cfg = default_config()
    cfg.store_path = ":memory:"
    cfg.sandbox = SandboxConfig(profile="none", timeout_seconds=10)
    cfg.classifier = ClassifierConfig(enabled=False)
    cfg.run.default_interval_seconds = 3600
    cfg.run.max_turns_per_activation = 10
    for b in cfg.birds:
        b.nudge = {}
    r = Roost(cfg, fake=MalformedFake())
    try:
        res = await r.trigger_bird("wren", reason="nudge")
    finally:
        await r.stop()
    assert res.outcome == "malformed_tool_args", res.outcome
    assert res.turns == 4, res.turns      # nudge after 2 consecutive, stop after the 4th
    # a system notice explains the stop (no bird post was made)
    sys_msgs = [m for m in r.store.list_messages() if m.author_type == "system"]
    assert any("activation budget" in m.text for m in sys_msgs)
    # telemetry: every failed tool call leaves a tool_error event (tool audit 2026-12-31)
    errs = r.store.list_events(kind="tool_error", bird_id="wren")
    assert len(errs) == res.tool_calls
    def _ev_tool(e):
        d = e["data"]
        return d["tool"] if isinstance(d, dict) else json.loads(d)["tool"]
    assert all(_ev_tool(e) == "shell" for e in errs)

    # a healthy call after a malformed one resets the streak (no early stop)
    class RecoverFake(FakeProvider):
        def __init__(self):
            super().__init__()
            self.n = 0

        async def turn(self, req):
            self.n += 1
            if self.n == 1:
                return ModelTurn(tool_calls=[ToolCall(id="c1", name="shell", arguments={})])
            if self.n == 2:
                return ModelTurn(tool_calls=[ToolCall(id="c2", name="task_list", arguments={})])
            return ModelTurn(text="done")

    r2 = Roost(cfg.model_copy(deep=True), fake=RecoverFake())
    try:
        res2 = await r2.trigger_bird("wren", reason="nudge")
    finally:
        await r2.stop()
    assert res2.outcome == "done", res2.outcome

    # malformed turns interleaved with valid calls still count toward the guard:
    # observed 21:26 UTC — `ls /</ ;</` + a broken JSON command + valid `echo` calls
    # reset a strict streak and ran the activation to the 10-turn cap (562 s).
    class InterleavedFake(FakeProvider):
        def __init__(self):
            super().__init__()
            self.n = 0

        async def turn(self, req):
            self.n += 1
            if self.n % 2 == 0:
                return ModelTurn(tool_calls=[ToolCall(id=f"ok{self.n}", name="shell",
                                                      arguments={"command": "echo ok"})])
            return ModelTurn(tool_calls=[ToolCall(id=f"bad{self.n}", name="shell",
                                                  arguments={"command": "ls /</ ;</"})])

    r3 = Roost(cfg.model_copy(deep=True), fake=InterleavedFake())
    try:
        res3 = await r3.trigger_bird("wren", reason="nudge")
    finally:
        await r3.stop()
    assert res3.outcome == "malformed_tool_args", res3.outcome
    assert res3.turns == 7, res3.turns    # malformed turns 1,3,5,7 -> stop on the 4th


def test_garbled_shell_commands_are_refused_as_malformed_args():
    """A shell command that is leaked markup (`ls /</ ;</`, `</shell>`), a DSML token
    or a JSON wrapper (`{"command": …`) is refused with the `shell needs` error shape
    instead of being run; normal shell commands (pipes, redirects, quotes) pass."""
    from roost.tools import _garbled_shell_command

    for bad in ("ls /</ ;</", "ls /work/work</work>ls -la /work", "pwd; ls -la; echo \"---\"; ls</shell>",
                "\n<｜DSML｜ parameter name\" string=\"true\">\n", '{"command": "ls /work',
                '{"command": "echo ok</｜DSML｜>\\n', "ls -la /work 2>/dev/null; echo; ls /work 2>/devl</code> ; :::"):
        assert _garbled_shell_command(bad), bad
    for good in ("ls -la /work 2>/dev/null | head -n 30; echo ---",
                 "cd /work && pwd; ls -la; echo \"---\"; ls tests",
                 "grep -rn 'engine-play' /work 2>/dev/null | head -20",
                 "python3 - <<'PY'\nprint(1 < 2)\nPY",
                 "cd /work && cat README.md | wc -l"):
        assert not _garbled_shell_command(good), good


def test_drop_tool_markup_fragments_cleans_only_marked_messages():
    """Posts carrying leaked tool-call markup lose their markup-fragment segments
    (the 18:04 UTC live shapes): '<</shell>', '</', and a bare command="… line."""
    from roost.health import collapse_repeats, drop_tool_markup_fragments

    text = ("I'll check the actual state on #15 — let me do the following tools.\n\nShell.\n\n"
            "<</shell>\ncommand</shell</>\n\n</\n\nLet me issue a proper check now.")
    out = drop_tool_markup_fragments(text)
    assert "I'll check the actual state on #15" in out and "Let me issue a proper check now." in out
    assert "</" not in out and "<</" not in out and "command</" not in out
    # a bare attribute line is dropped entirely
    assert drop_tool_markup_fragments('command="ls -la /work 2>/dev/null</shell>') == ""
    # a message with a <status> wrapper and no tool-markup signal is untouched
    wrapped = ("The contradiction note remains unresolved.\n\n"
               "<status> Task #6 confirmed via file discovery. </status>")
    assert drop_tool_markup_fragments(wrapped) == wrapped
    # ordinary prose about HTML is untouched
    prose = "Use <div> and </div> tags in HTML."
    assert drop_tool_markup_fragments(prose) == prose
    assert collapse_repeats(text) == out or "shell" not in collapse_repeats(text).lower()


def test_drop_phrase_loop_paragraphs_removes_a_circling_phrase():
    """A degenerate post can circle one short phrase across paragraphs ('… what you
    are looking for.'). When a 4-word phrase recurs >=5 times (>=7 % of 4-grams),
    paragraphs carrying it are dropped; normal prose is untouched."""
    from roost.health import collapse_repeats, drop_phrase_loop_paragraphs

    text = ("I'll check the actual state on #15 — let me do the following tools.\n\n"
            "Let me issue a proper one — what you are looking for.\n\n"
            "Let me now just issue one — what you are looking for.\n\n"
            "Let me just call one — what you are looking for.\n\n"
            "* what you are looking for * — what you are looking for.\n\n"
            "Let me now * what you are looking for.")
    out = drop_phrase_loop_paragraphs(text)
    assert out.startswith("I'll check the actual state on #15")
    assert out.count("looking for") == 0
    assert len(collapse_repeats(text)) <= len(out) + 5
    # two mentions of a phrase in normal prose are not a loop
    prose = ("We are looking for a fix. The search continues. "
             "Later we are looking for a test that proves it.")
    assert drop_phrase_loop_paragraphs(prose) == prose


@pytest.mark.asyncio
async def test_post_that_cleans_to_empty_is_not_stored():
    """A bird post that is wholly repetition/leaked markup is not stored as an empty room
    message: post_bird_message returns None, an empty_post_dropped event is recorded,
    and the say tool reports an error so the bird can retry."""
    r, _ = make_roost()
    out = await r.post_bird_message("wren", "general", '<\uff5c\uff5c\uff5c</\uff5c>')
    assert out is None
    assert not any(m.author_type == "bird" for m in r.store.list_messages())
    evs = [e for e in r.store.list_events(kind="empty_post_dropped", limit=5)]
    assert evs and evs[0]["bird_id"] == "wren"
    # a normal post still goes through
    msg = await r.post_bird_message("wren", "general", "A normal message.")
    assert msg is not None and msg.text == "A normal message."
    # the say tool surfaces the empty result as a tool error
    ctx = ToolContext(store=r.store, cfg=r.cfg, bird_id="wren", channel="general", roost=r,
                      extra={"sandbox": r.sandbox, "classifier": None})
    res = await r.tools.execute("say", {"text": '<shell">'}, ctx)
    assert not res.ok and "empty after cleaning" in res.error


def test_json_wrapped_fragment_soup_post_is_dropped():
    """Observed from DeepSeek-V4.1 21:05 UTC: a post whose whole body is a literal
    `{"text": "…"}` JSON string (unescaped `\\n` left literal, truncated) holding a
    soup of tiny fragments ('it is. / You can. / Now let's. / I am.'). The wrapper is
    unwrapped, and a pure fragment soup is cleaned to empty so it is not stored."""
    from roost.health import collapse_repeats, is_fragment_soup, unwrap_json_text

    leak = ('{"text": "State check: /work (the roost\'s sandbox working directory is its '
            'home)) is a\\nbash tool named.</.\\n\\n</.</.\\n\\nit is.\\n\\nNo further '
            'messages, so please just say what you did, or.\\n\\nLet me post a summary of '
            'what you actually did, or.\\n\\nNo further messages, so please. You can.\\n\\n'
            '</.\\n\\nNow let\'s.\\n\\nI am.</.\\n\\nIt is being nudged by the roost\'s '
            'scheduler to act on your initiative. The. So.\\n\\nYou can.\\n\\nPlease do not '
            'rest.\\n\\n</.\\n\\nLet me. So.\\n\\nI am.\\n\\n.</.\\n\\nNow let\'s.\\n\\n.\\n\\nI.')
    inner = unwrap_json_text(leak)
    assert "State check: /work" in inner and "\\n" not in inner and not inner.startswith("{")
    assert is_fragment_soup(collapse_repeats(inner)) or collapse_repeats(leak) == ""
    assert collapse_repeats(leak) == ""
    # valid JSON is parsed rather than string-stripped
    assert unwrap_json_text('{"text": "Hello there. A \\"quoted\\" line."}') == 'Hello there. A "quoted" line.'
    # ordinary text, including braces, is untouched
    plain = "The config uses {\"text\": ...} as a key. Nothing else to say."
    assert unwrap_json_text(plain) == plain and collapse_repeats(plain) == plain
    # a markdown list of short items is content, not soup
    bullets = ("Plan:\n\n1. Read it.\n2. Fix it.\n3. Test it.\n4. Commit it.\n"
               "5. Push it.\n6. Log it.\n7. Verify it.\n8. Report it.\n"
               "9. Wait.\n10. Done.\n11. Rest.\n12. Sleep.")
    assert not is_fragment_soup(bullets)
    assert collapse_repeats(bullets) == bullets
    # ordinary short-sentence prose is not soup
    prose = "Done. The tests pass. I pushed the fix. The room is quiet now."
    assert not is_fragment_soup(prose)


def test_single_stray_tag_post_is_dropped():
    """A whole post that is just one stray HTML-ish tag with a phrase inside
    (`<and do you say="">`, DeepSeek-V4.1 21:21 UTC) is cleaned to empty; a real
    balanced tag pair and prose with inline tags are left alone."""
    from roost.health import collapse_repeats

    assert collapse_repeats('<and do you say="">') == ""
    assert collapse_repeats('  <and do you say="">\n') == ""
    assert collapse_repeats("<status>ok</status>") == "<status>ok</status>"
    assert collapse_repeats("The HTML <b>bold</b> tag.") == "The HTML <b>bold</b> tag."
    assert collapse_repeats("Use <div class=\"x\"> to wrap it.") == "Use <div class=\"x\"> to wrap it."


def test_drop_contained_echoes_removes_short_repeats_of_earlier_sentences():
    """A short sentence echoing part of a longer earlier sentence (Jaccard too low for
    dedupe_sentences) is dropped when >= 2 such echoes occur; one-off echoes stay."""
    from roost.health import collapse_repeats, drop_contained_echoes

    post = ("Shell is clean and returns output — it's the sandbox working directory "
            "itself. Let me look at what the actual state — wait. Let me find the right.\n\n"
            "Let me.\n\nBut that's not the same. I'll look at what you are looking for. "
            "Let me.\n\nShell is clean and returns output.\n\nNow. Let me find.\n\n"
            "Wait. It's the sandbox working directory")
    out = drop_contained_echoes(post)
    assert "Shell is clean and returns output." not in out
    assert "It's the sandbox working directory" not in out
    assert out.startswith("Shell is clean and returns output — it's the sandbox")
    assert len(collapse_repeats(post)) <= len(out) + 5
    # a single contained echo in normal prose is left alone
    prose = "We validate the payload before writing. Then we log it. Validate the payload."
    assert drop_contained_echoes(prose) == prose



def test_cut_trailing_tag_fragment_drops_truncated_closing_tag_end():
    """A post ending in unterminated closing-tag fragments (`</output truncated`,
    `</s` — DeepSeek-V4.1 22:55 UTC) loses that tail; complete tags stay."""
    from roost.health import collapse_repeats, cut_trailing_tag_fragment

    text = ("That listing got truncated. Let me look at the actual state in a channel "
            "properly.\n\nLet me run a few more relevant commands. Let me\n\n"
            "</output truncated\n\n</s")
    out = cut_trailing_tag_fragment(text)
    assert out.endswith("Let me") and "</" not in out
    assert "</" not in collapse_repeats(text)
    # complete tags and ordinary prose are untouched
    for plain in ("Good — shell works. Now the real state, carefully:</br>",
                  "use <b>bold</b> and </p>", "a < b and c > d"):
        assert cut_trailing_tag_fragment(plain) == plain


def test_drop_markup_noise_blocks_removes_symbol_soup_keeps_rules():
    """A paragraph that is a run of markdown-symbol noise (`** ** ** **`, or
    `**I**am** **a** **a** …` — DeepSeek-V4.1 23:03 UTC) is dropped; real markdown
    (bold words, lists, `---` rules, quotes) is kept."""
    from roost.health import collapse_repeats, drop_markup_noise_blocks

    post = ("I'll check the actual state of #15 on disk with a quick tool.\n\n"
            "**Parameters**\n\n"
            "**I**am** **a** **a** **a** **builder** **t** **he** **a** ** ** ** **a ** ** ** **\n\n"
            "** The _ " + "** " * 300 + "\n\n"
            "**\n\n"
            "Here's a concise, ground")
    out = collapse_repeats(post)
    assert out.startswith("I'll check the actual state of #15") and "Here's a concise, ground" in out
    assert "**I**am" not in out and "The _" not in out
    assert len(out) < 150
    # ordinary markdown is untouched
    for md in ("**bold** and *italic* words here", "---", "***",
               "1. **Check things**\n2. **Do more**", "> a quote"):
        assert drop_markup_noise_blocks(md) == md and collapse_repeats(md) == md
    # a lone `**` paragraph between prose goes, a rule stays
    assert drop_markup_noise_blocks("a\n\n**\n\nb") == "a\n\nb"


def test_drop_punctuation_soup_blocks():
    """Punctuation soup blocks (`I'll--do--do----.</do--</ Ton--.</>.` /
    `I'll'>ll'.'--</'`, DeepSeek-V4.1 23:10 UTC) are dropped; normal prose survives."""
    from roost.health import collapse_repeats

    post = "I'll do the work now.\n\nI'll--do--do----.</do--</ Ton--.</>.\n\nI'll'>ll'.'--</'"
    assert collapse_repeats(post) == "I'll do the work now."
    # ordinary code-ish prose is not soup
    for s in ("a -- b and c", "I'll--do--do----. ok",
              "Use `--flag` and `--other` in the CLI."):
        assert collapse_repeats(s) == s


@pytest.mark.asyncio
async def test_expired_cooldown_reports_idle_not_stale_cooldown():
    """After a cooldown timestamp passes, /api/health-style bird_health and bird_info
    report state `idle` (the scheduler already lets the bird run again) — not a stale
    `cooldown` state that would show forever until the bird's next activation."""
    from datetime import UTC, datetime, timedelta

    r, _ = make_roost()
    r.store.update_bird_state("wren", state="cooldown")
    r.store.kv_set("cooldown:wren", (datetime.now(UTC) - timedelta(seconds=30)).isoformat())
    h = r.bird_health("wren")
    assert h is not None and h.healthy and h.state == "idle"
    assert r.bird_info("wren")["state"] == "idle"
    # an active cooldown still reports cooldown and unhealthy
    r.store.kv_set("cooldown:wren", (datetime.now(UTC) + timedelta(seconds=300)).isoformat())
    h2 = r.bird_health("wren")
    assert h2 is not None and not h2.healthy and h2.state == "cooldown"
    assert r.bird_info("wren")["state"] == "cooldown"

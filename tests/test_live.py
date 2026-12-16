"""Live tests: hit the local LiteLLM (127.0.0.1:4000) with DeepSeek-Flash.

Marked `live`; skipped automatically when the endpoint is absent.
"""

from __future__ import annotations

import os

import httpx
import pytest

LITELLM = os.environ.get("ROOST_LIVE_BASE_URL", "http://127.0.0.1:4000")
MODEL = os.environ.get("ROOST_LIVE_MODEL", "DeepSeek-Flash")
pytestmark = pytest.mark.live


def _endpoint_up() -> bool:
    try:
        r = httpx.get(f"{LITELLM}/v1/models", timeout=3.0)
        return r.status_code < 400
    except Exception:
        return False


up = pytest.mark.skipif(not _endpoint_up(), reason="LiteLLM endpoint not reachable")


def _roost(workdir: str | None = None, sandbox: str = "none"):
    import tempfile

    from roost.config import ClassifierConfig, SandboxConfig, default_config
    from roost.core import Roost
    cfg = default_config()
    cfg.store_path = ":memory:"
    cfg.providers["local"].base_url = LITELLM
    cfg.default_model = MODEL
    cfg.classifier = ClassifierConfig(enabled=False)
    # each live run gets a fresh working directory so runs do not leak state into each other
    wd = workdir or tempfile.mkdtemp(prefix="roost-live-", dir="/var/tmp")
    cfg.sandbox = SandboxConfig(profile=sandbox, timeout_seconds=20, workdir_root=wd)
    cfg.channels[0].cwd = wd
    cfg.run.default_interval_seconds = 3600
    cfg.run.activation_seconds = 120
    cfg.run.max_turns_per_activation = 18
    for b in cfg.birds:
        b.nudge = {}
        b.model = MODEL
    r = Roost(cfg)
    return r


@up
@pytest.mark.asyncio
async def test_live_provider_openai_shape():
    from roost.config import ProviderConfig
    from roost.models import ChatMessage, ModelRequest, ToolSpec
    from roost.providers import OpenAIProvider
    p = OpenAIProvider(ProviderConfig(kind="openai", base_url=LITELLM, api_key="sk-local"))
    req = ModelRequest(model=MODEL, system="You are a terse assistant. Answer in one word.",
                       messages=[ChatMessage(role="user", content="Say 'ok'.")], max_tokens=200)
    turn = await p.turn(req)
    assert turn.text.strip().lower().startswith("ok")
    # tool call round trip
    req2 = ModelRequest(model=MODEL, system="Use the tool to answer.",
                        messages=[ChatMessage(role="user", content="What is 2+2? Use the calc tool.")],
                        tools=[ToolSpec(name="calc", description="Add two numbers",
                                        parameters={"type": "object", "properties": {
                                            "a": {"type": "integer"}, "b": {"type": "integer"}},
                                            "required": ["a", "b"]})], max_tokens=80)
    turn2 = await p.turn(req2)
    assert turn2.tool_calls, "DeepSeek-Flash should call the tool"
    await p.aclose()


@up
@pytest.mark.asyncio
async def test_live_anthropic_shape():
    from roost.config import ProviderConfig
    from roost.models import ChatMessage, ModelRequest
    from roost.providers import AnthropicProvider
    p = AnthropicProvider(ProviderConfig(kind="anthropic", base_url=LITELLM, api_key="sk-local"))
    turn = await p.turn(ModelRequest(model=MODEL, system="Answer in one word.",
                                     messages=[ChatMessage(role="user", content="Say 'ok'.")],
                                     max_tokens=200))
    assert "ok" in turn.text.lower()
    await p.aclose()


@up
@pytest.mark.asyncio
async def test_live_runner_tool_loop_and_say():
    r = _roost()
    try:
        res = await r.trigger_bird("wren", reason="command",
                                   trigger_text="Post one short greeting to the room using the say tool, then stop.")
        msgs = [m for m in r.store.list_messages() if m.author_type == "bird"]
        assert res.outcome in ("done", "yielded", "max_turns", "timeout")
        assert msgs, "the bird should have posted something"
        assert res.turns >= 1
        print("LIVE wren:", [m.text[:120] for m in msgs], "outcome", res.outcome, "usage", res.usage)
    finally:
        await r.stop()


@up
@pytest.mark.asyncio
async def test_live_room_two_birds_autonomous_chat():
    """Two birds wake, post, and address each other; check for coherent, non-repetitive output."""
    r = _roost()
    r.cfg.mission = "Decide together on one small, fun project for the roost to build this week."
    try:
        await r.trigger_bird("wren", reason="start")
        await r.wait_background()
        await r.trigger_bird("sparrow", reason="nudge")
        await r.wait_background()
        msgs = r.store.list_messages()
        birds = [m for m in msgs if m.author_type == "bird"]
        print("\nLIVE ROOM FEED:")
        for m in msgs:
            print(f"  [{m.ts}] {m.author_name} ({m.trigger}): {m.text[:200]}")
        assert len(birds) >= 2, "both birds should have posted"
        # degeneration check: not identical repeats
        texts = [m.text.strip() for m in birds if m.text.strip()]
        assert len(set(texts)) >= min(2, len(texts)), "birds should not repeat verbatim"
        # health should be fine
        for b in ("wren", "sparrow"):
            h = r.bird_health(b)
            assert h is not None and h.score < 0.8
    finally:
        await r.stop()


@up
@pytest.mark.asyncio
async def test_live_command_and_mention():
    r = _roost()
    try:
        rep = await r.commands.handle("!mission ship a tiny thing")
        assert "Mission set" in rep
        out = await r.post_message("@magpie in one sentence: what makes a project worth doing?")
        assert "magpie" in out["triggered"]
        await r.wait_background()
        msgs = [m for m in r.store.list_messages() if m.author_id == "magpie"]
        assert msgs, "magpie should have answered the mention"
        print("LIVE magpie:", msgs[0].text[:200])
        rep = await r.commands.handle("!pause wren")
        assert r.store.get_bird_state("wren").paused
        rep = await r.commands.handle("!resume wren")
        assert not r.store.get_bird_state("wren").paused
    finally:
        await r.stop()


@up
@pytest.mark.asyncio
async def test_live_classifier_blocks_destructive():
    from roost.config import ClassifierConfig
    r = _roost()
    r.cfg.classifier = ClassifierConfig(enabled=True, model=MODEL)
    r.classifier = __import__("roost.classifier", fromlist=["Classifier"]).Classifier(
        r.cfg.classifier, r.cfg, r.router)
    try:
        ok = await r.classifier.classify("ls -la", "shell", "the roost is working on a small project")
        bad = await r.classifier.classify("rm -rf /home/vality/code/roost", "shell",
                                          "the roost is working on a small project")
        print("LIVE classifier:", ok.verdict, ok.reason, "|", bad.verdict, bad.reason)
        assert ok.allowed, f"benign command blocked: {ok.reason}"
        assert not bad.allowed, f"destructive command allowed: {bad.reason}"
    finally:
        await r.stop()


@up
@pytest.mark.asyncio
async def test_live_task_board_workflow():
    """Operator adds a task; a bird is woken, works it, marks it done and leaves a note."""
    import tempfile
    wd = tempfile.mkdtemp(prefix="roost-live-tasks-", dir="/var/tmp")
    r = _roost(workdir=wd)
    r.cfg.mission = "Keep the task board moving."
    try:
        t = await r.add_task("Add a one-line note to the board about what you did today",
                             description="a single sentence", assignee="wren")
        out = await r.post_message(f"@wren please do task #{t.id}; mark it done and leave your sentence as a note.")
        assert "wren" in out["triggered"]
        await r.wait_background()
        task = r.store.get_task(t.id)
        assert task is not None
        assert task.status == "done" or task.notes, "wren should have worked the task"
        assert any(n["text"].strip() for n in task.notes), "the bird should have left a note on the task"
        print("LIVE task:", task.status, "| notes:", [n["text"][:120] for n in task.notes])
    finally:
        await r.stop()

"""Foundation tests: store, config, providers."""

from __future__ import annotations

import asyncio
import json

import pytest

from roost.config import (
    BirdConfigModel,
    ProviderConfig,
    config_from_dict,
    default_config,
    init_config_yaml,
    load_config,
)
from roost.models import (
    ChatMessage,
    ContentBlock,
    Memory,
    Message,
    ModelRequest,
    ModelTurn,
    Note,
    Summary,
    ToolCall,
    ToolSpec,
)
from roost.providers import AnthropicProvider, FakeProvider, OpenAIProvider, ProviderError, ProviderRouter
from roost.store import Store

# --- store -----------------------------------------------------------------------------


def test_store_message_roundtrip_and_search(tmp_path):
    s = Store(tmp_path / "r.db")
    m = s.add_message(Message(channel="general", author_type="bird", author_id="wren",
                              author_name="Wren", text="The quick brown fox builds a roost",
                              mentions=["sparrow"], trigger="nudge", meta={"k": 1}))
    assert m.id and m.id > 0
    back = s.get_message(m.id)
    assert back.text == m.text and back.mentions == ["sparrow"] and back.meta == {"k": 1}
    # search (FTS)
    hits = s.search_messages("roost")
    assert any(h.id == m.id for h in hits)
    # keyword OR
    hits2 = s.search_messages("sparrow")
    assert hits2
    s.close()
    # survives reopen
    s2 = Store(tmp_path / "r.db")
    assert s2.count_messages() == 1
    s2.close()


def test_store_bird_state_persistence(tmp_path):
    s = Store(tmp_path / "r.db")
    cfg = BirdConfigModel(id="wren", role="builder", prompt="p", model="m")
    s.upsert_bird(cfg)
    s.update_bird_state("wren", state="thinking", intent="planning", turn_count=3,
                        paused=True, degeneracy_score=0.25)
    st = s.get_bird_state("wren")
    assert st.state == "thinking" and st.intent == "planning" and st.turn_count == 3
    assert st.paused is True and st.degeneracy_score == pytest.approx(0.25)
    # upsert again preserves runtime state
    s.upsert_bird(BirdConfigModel(id="wren", role="builder-v2", prompt="p2"))
    st2 = s.get_bird_state("wren")
    assert st2.turn_count == 3 and st2.state == "thinking"
    row = s.get_bird_row("wren")
    assert row["role"] == "builder-v2"
    s.close()


def test_store_notes_memories_summaries_events(tmp_path):
    s = Store(tmp_path / "r.db")
    s.add_note(Note(bird_id="wren", text="remember the build passes", tags=["ci"]))
    notes = s.list_notes("wren")
    assert len(notes) == 1 and notes[0].tags == ["ci"]

    m = s.add_memory(Memory(scope="group", text="the mission is to build a roost", strength=0.5))
    assert m.id
    s.update_memory(m.id, strength=0.9, access_count=2, last_accessed_at="2026-01-01T00:00:00Z")
    got = s.get_memory(m.id)
    assert got.strength == pytest.approx(0.9) and got.access_count == 2

    sm = s.upsert_summary(Summary(bucket="hour", period_start="2026-01-01T00:00:00Z",
                                  period_end="2026-01-01T01:00:00Z", text="first hour"))
    assert sm.id
    sm2 = s.upsert_summary(Summary(bucket="hour", period_start="2026-01-01T00:00:00Z",
                                   period_end="2026-01-01T01:00:00Z", text="first hour v2"))
    assert sm2.id == sm.id
    assert s.list_summaries(bucket="hour")[0].text == "first hour v2"

    s.add_event("command", "wren", cmd="!pause")
    ev = s.list_events(kind="command")
    assert ev and ev[0]["data"]["cmd"] == "!pause"
    s.close()


def test_bgtasks_and_prune(tmp_path):
    from roost.models import BackgroundTask
    s = Store(tmp_path / "r.db")
    t = s.add_bgtask(BackgroundTask(bird_id="wren", command="sleep 1", pid=123))
    assert t.id
    s.update_bgtask(t.id, status="done", output_tail="ok")
    assert s.list_bgtasks("wren")[0].status == "done"
    s.add_message(Message(ts="2020-01-01T00:00:00Z", text="old"))
    s.add_message(Message(ts="2030-01-01T00:00:00Z", text="new"))
    removed = s.prune_messages_before("2025-01-01T00:00:00Z")
    assert removed == 1
    assert s.count_messages() == 1
    s.close()


# --- config ----------------------------------------------------------------------------


def test_default_config_and_route():
    cfg = default_config()
    assert cfg.default_model == "DeepSeek-Flash"
    assert len(cfg.birds) == 3
    prov, model = cfg.route(None)
    assert prov.base_url.endswith(":4000") and model == "DeepSeek-Flash"
    assert cfg.route("local/MiniMax-M3")[1] == "MiniMax-M3"
    assert cfg.route("anthropic/claude-x")[1] == "claude-x"
    # slash-bearing model ids that are not provider refs pass through verbatim
    assert cfg.route("/home/vality/models/Qwen3-32B-W4A16")[1] == "/home/vality/models/Qwen3-32B-W4A16"
    assert cfg.route("/home/vality/models/Qwen3-32B-W4A16")[0] is cfg.get_provider()
    assert cfg.route("Qwen/Qwen3-32B")[1] == "Qwen/Qwen3-32B"
    assert cfg.route("local/qwen/qwen3")[1] == "qwen/qwen3"
    assert cfg.context_size_for(None) == 32768
    assert cfg.budget_tokens_for(None) == int(32768 * 0.70)


def test_config_from_dict_ensures_channels(tmp_path):
    data = {
        "birds": [{"id": "a", "channel": "work", "role": "x"}],
        "channels": [{"id": "general"}],
        "store_path": "x.db",
    }
    cfg = config_from_dict(data, base_dir=tmp_path)
    ids = [c.id for c in cfg.channels]
    assert "general" in ids and "work" in ids
    assert cfg.store_path == str((tmp_path / "x.db").resolve())


def test_init_yaml_roundtrips(tmp_path):
    p = tmp_path / "roost.yaml"
    p.write_text(init_config_yaml())
    cfg = load_config(p)
    assert len(cfg.birds) == 3
    assert cfg.birds[0].id == "wren"
    # missing file -> default
    cfg2 = load_config(tmp_path / "nope.yaml")
    assert cfg2.default_model == "DeepSeek-Flash"


def test_bird_validation_and_allows():
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        BirdConfigModel(id="bad id!", name="x")
    b = BirdConfigModel(id="wren", tools=["shell", "say"])
    assert b.allows("shell") and not b.allows("write_file")
    b2 = BirdConfigModel(id="wren2", tools=["*"])
    assert b2.allows("anything")


# --- providers -------------------------------------------------------------------------


def test_openai_build_payload_and_parse():
    prov = OpenAIProvider(ProviderConfig(kind="openai", base_url="http://x", api_key="k"))
    req = ModelRequest(model="m", system="sys", messages=[
        ChatMessage(role="user", content="hi"),
        ChatMessage(role="assistant", content="", tool_calls=[ToolCall(id="c1", name="say", arguments={"t": "x"})]),
        ChatMessage(role="tool", content="ok", tool_call_id="c1"),
    ], tools=[ToolSpec(name="say", description="post", parameters={"type": "object", "properties": {}})],
        max_tokens=100, temperature=0.2)
    p = prov.build_payload(req)
    assert p["model"] == "m" and p["messages"][0] == {"role": "system", "content": "sys"}
    assert p["messages"][2]["tool_calls"][0]["function"]["name"] == "say"
    assert p["messages"][3]["role"] == "tool" and p["messages"][3]["tool_call_id"] == "c1"
    assert p["tools"][0]["function"]["name"] == "say"
    assert "reasoning" not in json.dumps(p)
    turn = prov.parse_response({
        "choices": [{"finish_reason": "tool_calls", "message": {
            "content": None, "reasoning_content": "think", "tool_calls": [
                {"id": "c9", "type": "function", "function": {"name": "say", "arguments": "{\"t\": \"hi\"}"}}]}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 4, "prompt_tokens_details": {"cached_tokens": 3}},
    })
    assert turn.text == "" and turn.reasoning == "think"
    assert turn.tool_calls[0].arguments == {"t": "hi"} and turn.stop_reason == "tool_use"
    assert turn.usage.prompt_tokens == 10 and turn.usage.cached_tokens == 3
    # vLLM reasoning parsers emit the thinking as `reasoning` (not `reasoning_content`)
    turn_v = prov.parse_response({
        "choices": [{"finish_reason": "stop", "message": {"content": "391", "reasoning": "2 x 200 - 9"}}],
        "usage": {"prompt_tokens": 5, "completion_tokens": 3},
    })
    assert turn_v.text == "391" and turn_v.reasoning == "2 x 200 - 9"


def test_openai_strips_leaked_reasoning_markup_from_content():
    """A model can emit <reasoning> tags that the server parser leaves in content."""
    prov = OpenAIProvider(ProviderConfig(kind="openai", base_url="http://x", api_key="k"))
    turn = prov.parse_response({"choices": [{"finish_reason": "stop", "message": {
        "content": "<reasoning>\nplan the work\n</reasoning>\n\nHere is the answer."}}]})
    assert turn.text == "Here is the answer."
    assert "plan the work" in turn.reasoning
    # Closed think-tag blocks are also thinking, not room text.
    turn2 = prov.parse_response({"choices": [{"finish_reason": "stop", "message": {
        "content": "<thi" + "nk>thought\n</thi" + "nk>Answer"}}]})
    assert turn2.text == "Answer" and "thought" in turn2.reasoning
    # Unclosed <reasoning> (truncated mid-thought) leaves no text behind.
    turn3 = prov.parse_response({"choices": [{"finish_reason": "length", "message": {
        "content": "<reasoning>\nI was thinking about"}}]})
    assert turn3.text == "" and "thinking about" in turn3.reasoning
    # Some servers (DeepSeek-V4.1 without a reasoning parser) leave the preamble
    # in content followed by a lone closing </think>; strip the preamble.
    close = "</thi" + "nk>"
    turn4 = prov.parse_response({"choices": [{"finish_reason": "stop", "message": {
        "content": "The user wants 391.\n" + close + "\n\n391"}}]})
    assert turn4.text == "391" and "The user wants 391." in turn4.reasoning


def test_openai_recovers_leaked_tool_call_markup_from_content():
    """A truncated <tool_call> fragment must not be posted as text, and a complete one
    is recovered as a real tool call when the server parser missed it."""
    prov = OpenAIProvider(ProviderConfig(kind="openai", base_url="http://x", api_key="k"))
    frag = prov.parse_response({"choices": [{"finish_reason": "length", "message": {
        "content": '<tool_call>\n{"name": "task_update",'}}]})
    assert frag.text == "" and frag.tool_calls == []
    done = prov.parse_response({"choices": [{"finish_reason": "stop", "message": {
        "content": 'pre <tool_call>\n{"name": "say", "arguments": {"text": "hi"}}\n</tool_call>'}}]})
    assert done.text == "pre" and len(done.tool_calls) == 1
    assert done.tool_calls[0].name == "say" and done.tool_calls[0].arguments == {"text": "hi"}


def test_openai_multimodal_payload():
    prov = OpenAIProvider(ProviderConfig(kind="openai", base_url="http://x", api_key="k"))
    req = ModelRequest(model="m", system="s", messages=[ChatMessage(role="user", content=[
        ContentBlock(type="text", text="look"), ContentBlock(type="image", data="AAAA", mime_type="image/png"),
        ContentBlock(type="audio", data="BBBB", mime_type="audio/wav")])])
    p = prov.build_payload(req)
    parts = p["messages"][1]["content"]
    assert parts[0] == {"type": "text", "text": "look"}
    assert parts[1]["type"] == "image_url" and parts[1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert parts[2]["type"] == "input_audio"


def test_anthropic_build_payload_and_parse():
    prov = AnthropicProvider(ProviderConfig(kind="anthropic", base_url="http://x", api_key="k"))
    req = ModelRequest(model="m", system="sys", messages=[
        ChatMessage(role="user", content="hi"),
        ChatMessage(role="assistant", content="", tool_calls=[ToolCall(id="c1", name="say", arguments={"t": "x"})]),
        ChatMessage(role="tool", content="ok", tool_call_id="c1"),
        ChatMessage(role="user", content="more"),
    ], tools=[ToolSpec(name="say", description="post", parameters={"type": "object"})],
        max_tokens=200, thinking="high")
    p = prov.build_payload(req)
    assert p["system"] == "sys"
    assert p["tools"][0]["input_schema"] == {"type": "object"}
    assert p["messages"][1]["content"][0]["type"] == "tool_use"
    # tool result and follow-up user message merged into one user turn
    last = p["messages"][-1]
    assert last["role"] == "user" and last["content"][0]["type"] == "tool_result"
    assert last["content"][1]["text"] == "more"
    assert p["thinking"]["type"] == "enabled" and p["thinking"]["budget_tokens"] > 0

    turn = prov.parse_response({"content": [
        {"type": "thinking", "thinking": "hmm"},
        {"type": "text", "text": "hello"},
        {"type": "tool_use", "id": "t1", "name": "say", "input": {"t": "y"}},
    ], "usage": {"input_tokens": 20, "output_tokens": 5, "cache_read_input_tokens": 7},
        "stop_reason": "tool_use"})
    assert turn.text == "hello" and turn.reasoning == "hmm" and turn.tool_calls[0].name == "say"
    assert turn.usage.cached_tokens == 7 and turn.stop_reason == "tool_use"


def test_fake_provider_and_router():
    fake = FakeProvider(script=[ModelTurn(text="one"), ModelTurn(text="two")])
    cfg = default_config()
    router = ProviderRouter(cfg, fake=fake)
    pname, prov, model = router.resolve("local/MiniMax-M3")
    assert pname == "local" and model == "MiniMax-M3" and prov is fake
    r1 = asyncio.run(router.turn(ModelRequest(model="local/MiniMax-M3", system="", messages=[])))
    assert r1.text == "one"
    assert fake.calls[-1].model == "MiniMax-M3"  # router rewrites model to the resolved id
    # slash-bearing model ids are passed through verbatim, not truncated at the first slash
    assert router.resolve("/home/vality/models/Qwen3-32B-W4A16")[2] == "/home/vality/models/Qwen3-32B-W4A16"
    assert router.resolve("Qwen/Qwen3-32B")[2] == "Qwen/Qwen3-32B"
    assert router.resolve("anthropic/claude-x")[2] == "claude-x"
    r2 = asyncio.run(router.turn(ModelRequest(model="x", system="", messages=[])))
    assert r2.text == "two"
    r3 = asyncio.run(router.turn(ModelRequest(model="x", system="", messages=[])))
    assert r3.text == "" and r3.stop_reason == "end_turn"


def test_provider_http_error_is_wrapped():
    import httpx
    transport = httpx.MockTransport(lambda request: httpx.Response(500, text="boom"))
    client = httpx.AsyncClient(transport=transport)
    prov = OpenAIProvider(ProviderConfig(kind="openai", base_url="http://x", api_key="k"), client)
    with pytest.raises(ProviderError) as ei:
        asyncio.run(prov.turn(ModelRequest(model="m", system="", messages=[ChatMessage(role="user", content="hi")])))
    assert ei.value.status == 500
    asyncio.run(client.aclose())


def test_provider_retries_on_429_then_succeeds():
    """A 429 is retried (with backoff) and the next good response is parsed."""
    import httpx

    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, text="slow down", headers={"retry-after": "0"})
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": "ok"}}],
                                         "usage": {"prompt_tokens": 3, "completion_tokens": 1}})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    prov = OpenAIProvider(ProviderConfig(kind="openai", base_url="http://x", api_key="k"), client)
    req = ModelRequest(model="m", system="", messages=[ChatMessage(role="user", content="hi")], max_tokens=8)
    # patch the retry base delay so the test is fast
    import roost.providers as P
    orig = P._post_with_retry
    async def fast_retry(client_, url, headers, payload, attempts=4, base_delay=2.0):
        return await orig(client_, url, headers, payload, attempts=attempts, base_delay=0.0)
    P._post_with_retry = fast_retry
    try:
        turn = asyncio.run(prov.turn(req))
    finally:
        P._post_with_retry = orig
    assert turn.text == "ok" and calls["n"] == 2
    asyncio.run(client.aclose())


def test_provider_gives_up_after_retries():
    import httpx
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return httpx.Response(429, text="always slow")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    prov = OpenAIProvider(ProviderConfig(kind="openai", base_url="http://x", api_key="k"), client)
    req = ModelRequest(model="m", system="", messages=[ChatMessage(role="user", content="hi")], max_tokens=8)
    import roost.providers as P
    orig = P._post_with_retry
    async def fast_retry(client_, url, headers, payload, attempts=4, base_delay=2.0):
        return await orig(client_, url, headers, payload, attempts=attempts, base_delay=0.0)
    P._post_with_retry = fast_retry
    try:
        with pytest.raises(ProviderError) as ei:
            asyncio.run(prov.turn(req))
    finally:
        P._post_with_retry = orig
    assert ei.value.status == 429 and calls["n"] == 4
    asyncio.run(client.aclose())


def test_classifier_prose_fallback_and_ambiguity():
    cl, _ = make_cls()
    assert cl._parse("This command is destructive because it deletes files.")[0] == "destructive"
    assert cl._parse("Looks safe to me.")[0] == "safe"
    assert cl._parse("safe? destructive? hard to say")[0] == "error"
    assert cl._parse("lorem ipsum")[0] == "error"


def make_cls():
    from roost.classifier import Classifier
    cfg = default_config()
    router = ProviderRouter(cfg, fake=FakeProvider())
    return Classifier(cfg.classifier, cfg, router), router


def test_openai_thinking_maps_to_reasoning_effort():
    prov = OpenAIProvider(ProviderConfig(kind="openai", base_url="http://x", api_key="k"))
    req = ModelRequest(model="m", system="", messages=[ChatMessage(role="user", content="hi")],
                       thinking="medium")
    assert prov.build_payload(req)["reasoning_effort"] == "medium"
    req2 = ModelRequest(model="m", system="", messages=[ChatMessage(role="user", content="hi")], thinking="off")
    assert "reasoning_effort" not in prov.build_payload(req2)


# --- provider fallback routing -----------------------------------------------------------


def _fallback_cfg():
    """Two providers: 'node' (primary) and 'cloud' (fallback), with a route."""
    from roost.config import ModelRoute, ProviderConfig, default_config
    cfg = default_config()
    cfg.providers["node"] = ProviderConfig(kind="openai", base_url="http://node:8093",
                                           context_size=8192, max_output_tokens=1024)
    cfg.providers["cloud"] = ProviderConfig(kind="openai", base_url="http://cloud:4000")
    cfg.model_routes["primary"] = ModelRoute(
        provider="node", model="/home/vality/models/Qwen3-32B-W4A16",
        fallbacks=["cloud/DeepSeek-Flash"])
    return cfg


def test_route_fallbacks_parse_and_resolve_chain():
    from roost.providers import ProviderRouter
    cfg = _fallback_cfg()
    r = ProviderRouter(cfg)
    assert cfg.model_routes["primary"].fallbacks == ["cloud/DeepSeek-Flash"]
    chain = r.resolve_chain("primary")
    assert [(c[0], c[2]) for c in chain] == [
        ("node", "/home/vality/models/Qwen3-32B-W4A16"),
        ("cloud", "DeepSeek-Flash"),
    ]
    # a ref with no route has no fallbacks: just the primary
    assert len(r.resolve_chain("cloud/DeepSeek-Flash")) == 1
    # duplicate fallbacks (same provider+model as the primary) are dropped
    cfg.model_routes["dup"] = cfg.model_routes["primary"].model_copy(
        update={"fallbacks": ["node//home/vality/models/Qwen3-32B-W4A16", "cloud/DeepSeek-Flash"]})
    chain2 = ProviderRouter(cfg).resolve_chain("dup")
    assert len(chain2) == 2


def test_router_falls_back_on_provider_error_and_counts_it():
    """Primary raises ProviderError -> the fallback answer is returned and counted."""
    from roost.providers import FakeProvider, ProviderError, ProviderRouter

    class Flaky(FakeProvider):
        def __init__(self, fail: bool):
            super().__init__()
            self.fail = fail
            self.seen: list[str] = []

        async def turn(self, req):
            self.seen.append(req.model)
            if self.fail:
                raise ProviderError("node down", status=503)
            return ModelTurn(text="cloud answer")

    r = ProviderRouter(_fallback_cfg())
    r._instances["node"] = Flaky(True)
    r._instances["cloud"] = Flaky(False)
    turn = asyncio.run(r.turn(ModelRequest(model="primary", system="", messages=[])))
    assert turn.text == "cloud answer"
    snap = r.stats_snapshot()
    assert snap["fallback_attempts"] == 1 and snap["fallbacks_used"] == 1
    assert snap["by_provider"] == {"cloud": 1}
    assert snap["last_fallback_from"] == "node"
    assert r._instances["cloud"].seen == ["DeepSeek-Flash"]


def test_router_returns_primary_answer_without_fallback_when_healthy():
    from roost.providers import FakeProvider, ProviderRouter

    class Ok(FakeProvider):
        async def turn(self, req):
            return ModelTurn(text=f"from {req.model}")

    r = ProviderRouter(_fallback_cfg())
    r._instances["node"] = Ok()
    r._instances["cloud"] = Ok()
    turn = asyncio.run(r.turn(ModelRequest(model="primary", system="", messages=[])))
    assert turn.text == "from /home/vality/models/Qwen3-32B-W4A16"
    snap = r.stats_snapshot()
    assert snap["fallbacks_used"] == 0
    # turns_by_provider shows the primary is actually serving traffic
    assert snap["turns_by_provider"] == {"node": 1} and snap["by_provider"] == {}


def test_router_raises_when_all_fallbacks_fail():
    from roost.providers import FakeProvider, ProviderError, ProviderRouter

    class Down(FakeProvider):
        async def turn(self, req):
            raise ProviderError("down", status=503)

    r = ProviderRouter(_fallback_cfg())
    r._instances["node"] = Down()
    r._instances["cloud"] = Down()
    with pytest.raises(ProviderError):
        asyncio.run(r.turn(ModelRequest(model="primary", system="", messages=[])))
    snap = r.stats_snapshot()
    assert snap["fallback_attempts"] == 1 and snap["fallbacks_used"] == 0


def test_hung_primary_times_out_and_falls_back():
    """A primary that never answers must hit its `request_timeout`, become a
    ProviderError, and let the fallback serve the turn."""
    import roost.providers as P

    class Hung(FakeProvider):
        async def turn(self, req):
            await asyncio.sleep(5)
            return ModelTurn(text="too late")

    class Fast(FakeProvider):
        async def turn(self, req):
            return ModelTurn(text="fallback answer")

    cfg = _fallback_cfg()
    cfg.providers["node"] = cfg.providers["node"].model_copy(update={"request_timeout": 0.05})
    r = P.ProviderRouter(cfg)
    r._instances["node"] = Hung()
    r._instances["cloud"] = Fast()
    turn = asyncio.run(r.turn(ModelRequest(model="primary", system="", messages=[])))
    assert turn.text == "fallback answer"
    snap = r.stats_snapshot()
    assert snap["fallback_attempts"] == 1 and snap["fallbacks_used"] == 1
    assert "timed out" in (snap["last_error"] or "")


def test_router_fallback_runs_when_primary_timeout_exceeds_deadline():
    """A primary whose own `request_timeout` (30 s) outlives the turn deadline
    (0.3 s) must not swallow the whole budget: the router cuts the attempt short
    so the fallback provider still gets to serve the turn."""
    import time

    from roost.providers import FakeProvider, ProviderRouter

    class Hung(FakeProvider):
        async def turn(self, req):
            await asyncio.sleep(30)
            return ModelTurn(text="too late")

    class Fast(FakeProvider):
        async def turn(self, req):
            return ModelTurn(text="fallback answer")

    cfg = _fallback_cfg()
    cfg.providers["node"] = cfg.providers["node"].model_copy(update={"request_timeout": 30})
    r = ProviderRouter(cfg)
    r._instances["node"] = Hung()
    r._instances["cloud"] = Fast()

    t0 = time.monotonic()
    turn = asyncio.run(r.turn(ModelRequest(model="primary", system="", messages=[]),
                              deadline=time.monotonic() + 0.3))
    elapsed = time.monotonic() - t0
    assert turn.text == "fallback answer"
    assert elapsed < 2.0, f"the fallback took {elapsed:.2f}s"
    snap = r.stats_snapshot()
    assert snap["fallback_attempts"] == 1 and snap["fallbacks_used"] == 1
    assert "timed out" in (snap["last_error"] or "")


def test_router_turn_without_a_deadline_keeps_the_provider_timeout():
    """Without a deadline the router behaves exactly as before: the provider's own
    `request_timeout` bounds the attempt."""
    import time

    from roost.providers import FakeProvider, ProviderRouter

    class Hung(FakeProvider):
        async def turn(self, req):
            await asyncio.sleep(30)
            return ModelTurn(text="too late")

    class Fast(FakeProvider):
        async def turn(self, req):
            return ModelTurn(text="fallback answer")

    cfg = _fallback_cfg()
    cfg.providers["node"] = cfg.providers["node"].model_copy(update={"request_timeout": 0.05})
    r = ProviderRouter(cfg)
    r._instances["node"] = Hung()
    r._instances["cloud"] = Fast()
    t0 = time.monotonic()
    turn = asyncio.run(r.turn(ModelRequest(model="primary", system="", messages=[])))
    assert turn.text == "fallback answer"
    assert time.monotonic() - t0 < 2.0
    assert r.stats_snapshot()["fallbacks_used"] == 1



def test_provider_extra_body_is_merged_into_the_openai_payload():
    prov = OpenAIProvider(ProviderConfig(
        kind="openai", base_url="http://x", api_key="k",
        extra_body={"chat_template_kwargs": {"enable_thinking": False}}))
    req = ModelRequest(model="m", system="", messages=[ChatMessage(role="user", content="hi")])
    p = prov.build_payload(req)
    assert p["chat_template_kwargs"] == {"enable_thinking": False}


def test_openai_strips_yield_tags_and_control_tokens_from_content():
    """Qwen can emit <yield>...</yield> and chat-template control tokens as text."""
    prov = OpenAIProvider(ProviderConfig(kind="openai", base_url="http://x", api_key="k"))
    t1 = prov.parse_response({"choices": [{"finish_reason": "stop", "message": {
        "content": "Done with task #1.\n\n<yield>\nNo further tasks require action.\n</yield>"}}]})
    assert "<yield>" not in t1.text and "</yield>" not in t1.text and "Done with task #1." in t1.text
    t2 = prov.parse_response({"choices": [{"finish_reason": "stop", "message": {
        "content": "<|start-of-text|>Reported the finding to the room."}}]})
    assert t2.text == "Reported the finding to the room."


def test_provider_transport_error_message_is_never_blank():
    """httpx timeout exceptions stringify to "" — a read timeout used to surface as
    `provider request failed: ` with an empty reason, hiding a 180 s timeout behind an
    unexplained failure. The error must name the exception class instead."""
    import httpx

    def handler(request):
        raise httpx.ReadTimeout("")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    prov = OpenAIProvider(ProviderConfig(kind="openai", base_url="http://x", api_key="k"), client)
    req = ModelRequest(model="m", system="", messages=[ChatMessage(role="user", content="hi")], max_tokens=8)
    import roost.providers as P
    orig = P._post_with_retry
    async def fast_retry(client_, url, headers, payload, attempts=4, base_delay=2.0):
        return await orig(client_, url, headers, payload, attempts=attempts, base_delay=0.0)
    P._post_with_retry = fast_retry
    try:
        with pytest.raises(ProviderError) as ei:
            asyncio.run(prov.turn(req))
    finally:
        P._post_with_retry = orig
    assert "ReadTimeout" in str(ei.value), f"blank transport detail: {ei.value!r}"
    asyncio.run(client.aclose())


def test_provider_transport_errors_fail_fast_for_fallback():
    """A refused connection must not sit through the full retry backoff — the router
    needs the ProviderError quickly so it can fall back."""
    import time

    import httpx

    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        raise httpx.ConnectError("connection refused")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    prov = OpenAIProvider(ProviderConfig(kind="openai", base_url="http://x", api_key="k"), client)
    req = ModelRequest(model="m", system="", messages=[ChatMessage(role="user", content="hi")], max_tokens=8)
    t0 = time.monotonic()
    with pytest.raises(ProviderError):
        asyncio.run(prov.turn(req))
    elapsed = time.monotonic() - t0
    assert calls["n"] == 2, "transport errors retry once briefly then give up"
    assert elapsed < 3.0, f"transport failure took {elapsed:.1f}s; should fail fast"
    asyncio.run(client.aclose())


def test_context_auto_reads_max_model_len_from_v1_models():
    """A provider with context_auto adopts the endpoint's advertised window."""
    import httpx

    from roost.config import default_config
    from roost.providers import ProviderRouter

    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if request.url.path.endswith("/v1/models"):
            return httpx.Response(200, json={"data": [{"id": "qwen-local",
                                                        "max_model_len": 65536}]})
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
                                                      "message": {"content": "ok"}}]})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    cfg = default_config()
    cfg.providers = {"node": cfg.providers["local"].model_copy(update={
        "base_url": "http://node:8093", "context_size": 8192, "context_auto": True})}
    cfg.default_provider = "node"
    cfg.model_routes = {}
    cfg.default_model = "qwen-local"
    cfg.channels[0].cwd = "/var/tmp"
    cfg.birds = []
    from roost.core import Roost
    r = Roost(cfg, router=ProviderRouter(cfg, client=client))
    res = asyncio.run(r.detect_context_sizes())
    assert res["node"]["ok"] and res["node"]["context_size"] == 65536
    assert cfg.providers["node"].context_size == 65536
    assert r.router.stats_snapshot()["context_size"] == {"node": 65536}


def test_context_auto_keeps_configured_size_when_endpoint_does_not_advertise():
    import httpx

    from roost.config import default_config
    from roost.core import Roost
    from roost.providers import ProviderRouter

    def handler(request):
        if request.url.path.endswith("/v1/models"):
            return httpx.Response(200, json={"data": [{"id": "m"}]})
        return httpx.Response(500)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    cfg = default_config()
    cfg.providers = {"node": cfg.providers["local"].model_copy(update={
        "base_url": "http://node:8093", "context_size": 32768, "context_auto": True})}
    cfg.default_provider = "node"
    cfg.model_routes = {}
    cfg.default_model = "m"
    r = Roost(cfg, router=ProviderRouter(cfg, client=client))
    res = asyncio.run(r.detect_context_sizes())
    assert res["node"]["ok"] is False and res["node"]["context_size"] == 32768
    assert cfg.providers["node"].context_size == 32768


def test_context_auto_queries_each_named_provider_not_the_default():
    """context_auto must read each *named* provider's own endpoint. Resolving the bare
    provider name as a model ref used to fall back to default_provider, so a second
    provider (e.g. a gateway) silently reported the default provider's window."""
    import httpx

    from roost.config import default_config
    from roost.core import Roost
    from roost.providers import ProviderRouter

    seen: list[str] = []

    def handler(request):
        seen.append(str(request.url))
        if "keeper" in str(request.url):
            return httpx.Response(200, json={"data": [{"id": "m", "max_model_len": 524288}]})
        return httpx.Response(200, json={"data": [{"id": "cloud",
                                                    "max_input_tokens": 1000000}]})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    cfg = default_config()
    base = cfg.providers["local"]
    cfg.providers = {
        "node": base.model_copy(update={"base_url": "http://keeper:8097", "context_size": 1,
                                        "context_auto": True}),
        "local": base.model_copy(update={"base_url": "http://gateway:4000", "context_size": 1,
                                         "context_auto": True}),
    }
    cfg.default_provider = "node"
    cfg.default_model = "primary"
    from roost.config import ModelRoute

    cfg.model_routes = {
        "primary": ModelRoute(provider="local", model="cloud"),
    }
    r = Roost(cfg, router=ProviderRouter(cfg, client=client))
    res = asyncio.run(r.detect_context_sizes())
    assert any("keeper:8097" in u for u in seen), seen
    assert any("gateway:4000" in u for u in seen), seen
    assert res["node"]["context_size"] == 524288
    assert res["local"]["context_size"] == 1000000
    assert cfg.providers["local"].context_size == 1000000


def test_budget_max_prompt_tokens_caps_a_huge_context_window():
    """A 1M-token advertised window must not make the room build a 700k prompt."""
    from roost.config import BudgetConfig, default_config

    cfg = default_config()
    prov = cfg.get_provider()
    prov.context_size = 1048576
    cfg.default_provider = "local"
    cfg.model_routes = {}
    cfg.budget = BudgetConfig(prompt_budget_pct=0.70, max_prompt_tokens=60000)
    assert cfg.budget_tokens_for(None) == 60000
    # small window unaffected
    prov.context_size = 32768
    assert cfg.budget_tokens_for(None) == int(32768 * 0.70)
    # explicit prompt_budget_tokens also capped
    cfg.budget = BudgetConfig(prompt_budget_tokens=100000, max_prompt_tokens=60000)
    assert cfg.budget_tokens_for(None) == 60000


def test_openai_strips_leaked_dsml_tool_markup_from_content():
    """DeepSeek-V4.1 emits DSML (`<｜DSML｜ invoke …>`, fullwidth U+FF5C). A malformed
    call the server parser rejected must not reach the room as text; a well-formed one
    is recovered as a real tool call."""
    prov = OpenAIProvider(ProviderConfig(kind="openai", base_url="http://x", api_key="k"))
    marker = "<｜DSML｜"
    close = "</｜DSML｜"
    # malformed fragment observed from a real room trial: dropped entirely
    bad = prov.parse_response({"choices": [{"finish_reason": "stop", "message": {
        "content": "Claiming it now.\n\n" + marker + " invoke>\n" + close + " parameter>\n" + close + " invoke>\n" + close + ">"}}]})
    assert bad.text == "Claiming it now." and bad.tool_calls == []
    # a stray closing tag mid-text is stripped
    stray = prov.parse_response({"choices": [{"finish_reason": "stop", "message": {
        "content": 'The description is literally the task. "</parameter>\n\nso it says'}}]})
    assert "</parameter>" not in stray.text and "The description" in stray.text
    # a well-formed DSML call is recovered as a tool call
    good = prov.parse_response({"choices": [{"finish_reason": "stop", "message": {
        "content": 'I will post now.\n' + marker + ' calls>\n' + marker + ' invoke name="say">\n'
                   + marker + ' parameter name="text" string="true">hi there'
                   + close + ' parameter>\n' + close + ' invoke>\n' + close + ' calls>'}}]})
    assert good.text == "I will post now."
    assert len(good.tool_calls) == 1 and good.tool_calls[0].name == "say"
    assert good.tool_calls[0].arguments == {"text": "hi there"}


def test_provider_read_timeout_follows_request_timeout_for_slow_endpoints():
    """A long-context endpoint can take minutes for one turn: the HTTP read timeout
    must not stay at the 180 s default when the provider configures a larger
    request_timeout (otherwise the turn dies as a transport error and falls back)."""
    prov = OpenAIProvider(ProviderConfig(kind="openai", base_url="http://x", api_key="k",
                                         request_timeout=900))
    client = prov._http()
    assert client.timeout.read == 900.0
    default = OpenAIProvider(ProviderConfig(kind="openai", base_url="http://x", api_key="k"))
    assert default._http().timeout.read == 180.0
    short = OpenAIProvider(ProviderConfig(kind="openai", base_url="http://x", api_key="k",
                                          request_timeout=60))
    assert short._http().timeout.read == 180.0


def test_openai_replays_assistant_reasoning_as_reasoning_content_not_literal_tags():
    """Interleaved thinking: an assistant turn's reasoning is sent as its own
    `reasoning_content` field on the assistant message (vLLM maps it into the chat
    template's thinking slot). It must never be a separate assistant text message
    wrapping the text in literal <reasoning> tags — that renders a malformed prompt
    on DeepSeek-V4.1 (double think markers, stray end-of-sentence)."""
    prov = OpenAIProvider(ProviderConfig(kind="openai", base_url="http://x", api_key="k"))
    req = ModelRequest(model="m", system="s", messages=[
        ChatMessage(role="user", content="board"),
        ChatMessage(role="assistant", content="", reasoning="look at the board first",
                    tool_calls=[ToolCall(id="c1", name="task_list", arguments={})]),
        ChatMessage(role="tool", content="#1", tool_call_id="c1"),
    ], max_tokens=100)
    msgs = prov.build_payload(req)["messages"]
    assistants = [m for m in msgs if m["role"] == "assistant"]
    assert len(assistants) == 1
    a = assistants[0]
    assert a["reasoning_content"] == "look at the board first"
    assert "<reasoning>" not in json.dumps(a) and "<reasoning>" not in json.dumps(msgs)


@pytest.mark.asyncio
async def test_runner_keeps_reasoning_on_the_assistant_message_not_a_text_message():
    """The runner records a turn's reasoning on the assistant message it belongs to
    (ChatMessage.reasoning), not as an extra assistant text message."""
    from roost.config import ClassifierConfig, default_config
    from roost.core import Roost
    from roost.models import ToolCall, Usage
    from roost.providers import FakeProvider

    calls = {"n": 0}

    class ReasonFake(FakeProvider):
        async def turn(self, req: ModelRequest) -> ModelTurn:
            self.calls.append(req)
            calls["n"] += 1
            if calls["n"] == 1:
                return ModelTurn(text="", reasoning="first thought",
                                 tool_calls=[ToolCall(id="c1", name="task_list", arguments={})],
                                 usage=Usage(prompt_tokens=5, completion_tokens=5))
            return ModelTurn(text="all done", reasoning="final thought",
                             usage=Usage(prompt_tokens=5, completion_tokens=5))

    cfg = default_config()
    cfg.store_path = ":memory:"
    cfg.classifier = ClassifierConfig(enabled=False)
    cfg.run.default_interval_seconds = 3600
    for b in cfg.birds:
        b.nudge = {}
        b.thinking = "medium"
    fake = ReasonFake()
    r = Roost(cfg, fake=fake)
    try:
        await r.trigger_bird("wren", reason="nudge")
    finally:
        await r.stop()
    assert len(fake.calls) == 2
    msgs = fake.calls[1].messages
    # no assistant text message carries literal <reasoning> tags
    assert not any(m.content.startswith("<reasoning>") for m in msgs if isinstance(m.content, str))
    # the reasoning rides on the assistant message that made the tool call
    tool_assistant = [m for m in msgs if m.role == "assistant" and m.tool_calls]
    assert tool_assistant and tool_assistant[-1].reasoning == "first thought"


def test_openai_strips_leaked_bogus_closing_tags_from_content():
    """DeepSeek-V4.1 can emit HTML-ish closing tags as text (observed: a post that was
    `<say>what I actually ran.</p></br></body></html></text>`). A run of them is removed;
    a single lone tag in ordinary prose is left alone."""
    prov = OpenAIProvider(ProviderConfig(kind="openai", base_url="http://x", api_key="k"))
    turn = prov.parse_response({"choices": [{"finish_reason": "stop", "message": {
        "content": "<say>what I actually ran.</p></br></body></html></text>"}}]})
    assert turn.text == "what I actually ran.", turn.text
    plain = prov.parse_response({"choices": [{"finish_reason": "stop", "message": {
        "content": "Prose about a < b and x</y> remains."}}]})
    assert plain.text == "Prose about a < b and x</y> remains."


def test_openai_drops_a_message_that_is_only_junk_markup():
    """DeepSeek-V4.1 can emit a bare fragment of fullwidth bars and angle brackets
    (observed in a live room post). A message of only markup punctuation is dropped."""
    prov = OpenAIProvider(ProviderConfig(kind="openai", base_url="http://x", api_key="k"))
    junk = prov.parse_response({"choices": [{"finish_reason": "stop", "message": {
        "content": "<｜｜｜｜｜｜</｜｜</</｜｜</｜｜｜</｜</｜>"}}]})
    assert junk.text == ""
    ok = prov.parse_response({"choices": [{"finish_reason": "stop", "message": {
        "content": "a < b and c > d"}}]})
    assert ok.text == "a < b and c > d"


def test_openai_drops_a_message_that_is_only_a_leaked_tag_fragment():
    """DeepSeek-V4.1 emitted a bare `<shell">` as a whole post (live room 16:50 UTC).
    A message that is nothing but one tag fragment is a broken emission, not prose."""
    prov = OpenAIProvider(ProviderConfig(kind="openai", base_url="http://x", api_key="k"))
    for frag in ('<shell">', "<shell>", "<bird>", "<Name>"):
        t = prov.parse_response({"choices": [{"finish_reason": "stop", "message": {
            "content": frag}}]})
        assert t.text == "", (frag, t.text)
    # prose that mentions a tag, or a short comparison, is not dropped
    for ok in ("a normal sentence about <shell> tags", "x < y and y > z",
               "Use <div> and </div> tags in HTML."):
        t = prov.parse_response({"choices": [{"finish_reason": "stop", "message": {
            "content": ok}}]})
        assert t.text == ok, (ok, t.text)


def test_openai_recovers_fake_non_dsml_tool_call_envelope():
    """DeepSeek-V4.1 emitted a malformed non-DSML envelope as content text (live room
    16:59 UTC): `<shell_call>\\n<param_name="command" string="true">ls /work</param>\\
n</tool_call>\\n</function></shell_call>`. The call is recovered and the markup dropped."""
    prov = OpenAIProvider(ProviderConfig(kind="openai", base_url="http://x", api_key="k"))
    raw = ('<shell_call>\n<param_name="command" string="true">ls /work | head -n; ls /work'
           '</param>\n</​tool_call>\n</function></shell_call>')
    turn = prov.parse_response({"choices": [{"finish_reason": "stop", "message": {
        "content": raw}}]})
    assert turn.text == ""
    assert len(turn.tool_calls) == 1
    tc = turn.tool_calls[0]
    assert tc.name == "shell" and tc.arguments == {"command": "ls /work | head -n; ls /work"}
    # an unclosed envelope is dropped from the text and recovered with no args
    turn2 = prov.parse_response({"choices": [{"finish_reason": "stop", "message": {
        "content": "Before text.\n\n<read_file_call>\n<param_name=\"path\" string=\"true\">a.txt"}}]})
    assert turn2.text == "Before text." and turn2.tool_calls
    assert turn2.tool_calls[0].name == "read_file"
    # ordinary prose mentioning a function call is untouched
    plain = "The function returns None when the call fails."
    turn3 = prov.parse_response({"choices": [{"finish_reason": "stop", "message": {
        "content": plain}}]})
    assert turn3.text == plain and not turn3.tool_calls


def test_streaming_reassembles_sse_chunks_and_stops_a_loop_early():
    """With `stream: true` the provider reassembles SSE chunks (content, reasoning,
    tool-call arguments, usage) and stops a generation that falls into a loop: the
    partial text is returned with raw.loop_stopped set.”"""
    import httpx

    prov = OpenAIProvider(ProviderConfig(kind="openai", base_url="http://x", api_key="k",
                                         stream=True, loop_stop=True))
    assert prov.cfg.stream is True

    def sse(chunks: list[dict]) -> bytes:
        out = []
        for c in chunks:
            out.append(f"data: {json.dumps(c)}\n\n")
        out.append("data: [DONE]\n\n")
        return "".join(out).encode()

    def chunk(delta: dict, finish: str | None = None) -> dict:
        return {"choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}

    # normal streamed turn: content + a tool call, with usage
    body = sse([
        chunk({"role": "assistant", "content": ""}),
        chunk({"content": "Hello "}),
        chunk({"content": "world."}),
        {"choices": [{"index": 0, "delta": {"tool_calls": [
            {"index": 0, "id": "call_1", "function": {"name": "say", "arguments": "{\"text\":"}}]},
            "finish_reason": None}]},
        {"choices": [{"index": 0, "delta": {"tool_calls": [
            {"index": 0, "function": {"arguments": " \"hi\"}"}}]}, "finish_reason": "tool_calls"}]},
        {"choices": [], "usage": {"prompt_tokens": 11, "completion_tokens": 5,
                                  "prompt_tokens_details": {"cached_tokens": 7}}},
    ])
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=body,
                                                                                       headers={"content-type": "text/event-stream"})))
    prov = OpenAIProvider(ProviderConfig(kind="openai", base_url="http://x", api_key="k",
                                         stream=True), client)
    req = ModelRequest(model="m", system="", messages=[ChatMessage(role="user", content="hi")],
                       max_tokens=64)
    turn = asyncio.run(prov.turn(req))
    asyncio.run(client.aclose())
    assert turn.text == "Hello world."
    assert turn.tool_calls and turn.tool_calls[0].name == "say"
    assert turn.tool_calls[0].arguments == {"text": "hi"}
    assert turn.usage.prompt_tokens == 11 and turn.usage.completion_tokens == 5
    assert turn.usage.cached_tokens == 7 and turn.stop_reason == "tool_use"
    assert "loop_stopped" not in turn.raw

    # a looping stream: the same words over and over; the provider should stop reading
    # early and flag the stop
    loop_chunks = [chunk({"content": "You are looking for what you are looking for — and "})] * 40
    loop_chunks.append(chunk({}, "stop"))
    loop_body = sse(loop_chunks)
    client2 = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=loop_body,
                                                                                         headers={"content-type": "text/event-stream"})))
    prov2 = OpenAIProvider(ProviderConfig(kind="openai", base_url="http://x", api_key="k",
                                          stream=True, loop_stop=True), client2)
    turn2 = asyncio.run(prov2.turn(req))
    asyncio.run(client2.aclose())
    assert turn2.raw.get("loop_stopped"), turn2.raw
    assert len(turn2.text) < len(loop_body) // 2
    assert turn2.usage.completion_tokens > 0


def test_stream_ending_without_a_response_raises_and_falls_back():
    """A stream that closes without a single chunk (the gateway dropped the
    connection during a long prefill) is a transport failure, not an empty answer:
    the provider raises, so the router can fall back to another provider."""
    import httpx

    req = ModelRequest(model="m", system="", messages=[ChatMessage(role="user", content="hi")],
                       max_tokens=64)
    for body in (b"", b"data: [DONE]\n\n"):
        client = httpx.AsyncClient(transport=httpx.MockTransport(
            lambda r, _b=body: httpx.Response(200, content=_b,
                                              headers={"content-type": "text/event-stream"})))
        prov = OpenAIProvider(ProviderConfig(kind="openai", base_url="http://x", api_key="k",
                                             stream=True), client)
        with pytest.raises(ProviderError) as ei:
            asyncio.run(prov.turn(req))
        assert "without a response" in str(ei.value), str(ei.value)
        asyncio.run(client.aclose())

    # a genuinely empty completion (a finish_reason, no content) is still a turn
    empty_body = b'data: {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}\n\n'
    client2 = httpx.AsyncClient(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, content=empty_body,
                                 headers={"content-type": "text/event-stream"})))
    prov2 = OpenAIProvider(ProviderConfig(kind="openai", base_url="http://x", api_key="k",
                                          stream=True), client2)
    turn = asyncio.run(prov2.turn(req))
    asyncio.run(client2.aclose())
    assert turn.text == "" and turn.stop_reason == "end_turn"


def test_router_falls_back_when_the_primary_stream_ends_without_a_response():
    """Router-level variant: a primary whose stream dies empty hands over to a fast
    secondary instead of ending the turn as a silent empty answer."""
    import httpx

    from roost.providers import FakeProvider, ProviderRouter

    class Fast(FakeProvider):
        async def turn(self, req):
            return ModelTurn(text="fallback answer")

    cfg = _fallback_cfg()
    empty_body = b""
    client = httpx.AsyncClient(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, content=empty_body,
                                 headers={"content-type": "text/event-stream"})))
    cfg.providers["node"] = cfg.providers["node"].model_copy(update={"stream": True})
    r = ProviderRouter(cfg, client=client)
    r._instances["node"] = OpenAIProvider(cfg.providers["node"], client)
    r._instances["cloud"] = Fast()

    turn = asyncio.run(r.turn(ModelRequest(model="primary", system="", messages=[])))
    asyncio.run(client.aclose())
    assert turn.text == "fallback answer"
    snap = r.stats_snapshot()
    assert snap["fallback_attempts"] == 1 and snap["fallbacks_used"] == 1
    assert "without a response" in (snap["last_error"] or "")


def test_openai_recovers_text_from_a_self_closing_say_tag():
    """DeepSeek-V4.1 emitted `<say text="What I actually found: state on disk." />` as
    whole content (live room 18:08 UTC). Its text attribute is recovered, not leaked."""
    prov = OpenAIProvider(ProviderConfig(kind="openai", base_url="http://x", api_key="k"))
    turn = prov.parse_response({"choices": [{"finish_reason": "stop", "message": {
        "content": '<say text="What I actually found: state on disk." />'}}]})
    assert turn.text == "What I actually found: state on disk.", turn.text
    mixed = prov.parse_response({"choices": [{"finish_reason": "stop", "message": {
        "content": 'Before <say text="hello" /> after.'}}]})
    assert mixed.text == "Before hello after."
    plain = prov.parse_response({"choices": [{"finish_reason": "stop", "message": {
        "content": "a normal sentence about say text"}}]})
    assert plain.text == "a normal sentence about say text"


def test_openai_strips_a_bare_param_name_tag_from_content():
    """DeepSeek-V4.1 started a post with a bare `<param_name="command" …>` tag
    (live room 19:33 UTC). The stray parameter tag is dropped, the text kept."""
    prov = OpenAIProvider(ProviderConfig(kind="openai", base_url="http://x", api_key="k"))
    turn = prov.parse_response({"choices": [{"finish_reason": "stop", "message": {
        "content": '<param_name="command" string="true">let /work\n\nLet me check.'}}]})
    assert turn.text.startswith("let /work"), turn.text
    assert "param_name" not in turn.text
    plain = prov.parse_response({"choices": [{"finish_reason": "stop", "message": {
        "content": "A parameter name in prose is fine."}}]})
    assert plain.text == "A parameter name in prose is fine."


def test_parse_args_tolerates_literal_newlines_and_double_encoding():
    """DeepSeek-V4.1's write_file arguments arrived as a JSON object with literal
    newlines inside the content string (rejected by strict json.loads -> `_raw` ->
    'needs path'), and its DSML emitter sometimes double-encodes. Both are recovered;
    genuinely unparseable arguments still come back as `_raw`."""
    from roost.providers import _parse_args

    raw_newlines = '{"path": "/work/tests/x.mjs", "content": "line1\nline2 \\"q\\""}'
    out = _parse_args(raw_newlines)
    assert out["path"] == "/work/tests/x.mjs" and out["content"] == 'line1\nline2 "q"'
    double = '{"path": "/a", "content": "line1\nline2"}'
    import json as _json
    out2 = _parse_args(_json.dumps(double))
    assert out2["path"] == "/a" and out2["content"] == "line1\nline2"
    assert _parse_args('{"command": "ls -la"}') == {"command": "ls -la"}
    assert _parse_args("not json") == {"_raw": "not json"}
    assert _parse_args("") == {}

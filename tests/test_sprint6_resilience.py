"""Sprint 6 (v0.8.0) resilience & operations tests: rate limits, metrics, usage
accounting, multi-session concurrency, prompt-size and prefix-stability regression."""

from __future__ import annotations

import asyncio
import json
import time

import httpx
import pytest

from roost.api import _RateLimiter, create_app
from roost.auth import Identity
from roost.config import ClassifierConfig, default_config
from roost.context import ContextBuilder
from roost.core import Roost
from roost.models import ModelTurn, ToolCall
from roost.providers import FakeProvider


def make_roost(script=None, default=None, token=None, rate_limit=120, login_limit=20):
    cfg = default_config()
    cfg.store_path = ":memory:"
    cfg.classifier = ClassifierConfig(enabled=False)
    cfg.run.default_interval_seconds = 3600
    for b in cfg.birds:
        b.nudge = {}
    if token:
        cfg.server.token = token
    cfg.server.rate_limit_per_minute = rate_limit
    cfg.server.login_rate_per_minute = login_limit
    fake = FakeProvider(script=script, default=default or (lambda req: ModelTurn(text="ok")))
    return Roost(cfg, fake=fake), fake


def admin_key_headers(key="k"):
    return {"Authorization": f"Bearer {key}"}


# --- rate limiter unit -----------------------------------------------------------------


def test_rate_limiter_sliding_window_and_retry_after():
    rl = _RateLimiter(60.0)
    ok, _ = rl.check("a", 2, now=100.0)
    assert ok
    assert rl.check("a", 2, now=101.0)[0] is True
    allowed, retry = rl.check("a", 2, now=102.0)
    assert allowed is False and 58.0 <= retry <= 59.0
    # a different key is unaffected
    assert rl.check("b", 2, now=102.0)[0] is True
    # after the window slides past the first hit, one slot frees up
    assert rl.check("a", 2, now=161.0)[0] is True
    # limit 0 disables
    assert rl.check("a", 0, now=161.0)[0] is True
    rl.reset()
    assert rl.check("a", 2, now=162.0)[0] is True


@pytest.mark.asyncio
async def test_mutating_requests_are_rate_limited_per_caller_with_retry_after():
    r, _ = make_roost(token="k", rate_limit=3)
    app = create_app(r, manage_lifecycle=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://roost") as c:
        # the operator key is the trusted automation credential: never limited
        for _ in range(6):
            res = await c.post("/api/pause", headers=admin_key_headers())
            assert res.status_code == 200
        # a password session is limited
        r2, _ = make_roost(token="k", rate_limit=3)
        r2.auth.register_with_password("bob", "pw-123456", role="member")
        app2 = create_app(r2, manage_lifecycle=False)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app2),
                                     base_url="http://roost") as c2:
            login = await c2.post("/api/login", json={"name": "bob", "password": "pw-123456"},
                                  headers=admin_key_headers())
            sess = login.json()["session"]
            h = {"X-Roost-Session": sess}
            codes = []
            for i in range(5):
                res = await c2.post("/api/tasks", json={"title": f"t{i}"}, headers=h)
                codes.append(res.status_code)
            assert codes[:3] == [200, 200, 200], codes
            assert codes[3] == 429
            last = res
            assert last.json()["error"]["code"] == "rate_limited"
            assert int(last.headers["retry-after"]) >= 1
            # reads are not limited
            for _ in range(6):
                assert (await c2.get("/api/tasks", headers=h)).status_code == 200
    # limit 0 disables the limiter entirely
    r3, _ = make_roost(token="k", rate_limit=0)
    r3.auth.register_with_password("bob", "pw-123456", role="member")
    app3 = create_app(r3, manage_lifecycle=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app3),
                                 base_url="http://roost") as c3:
        sess = (await c3.post("/api/login", json={"name": "bob", "password": "pw-123456"},
                              headers=admin_key_headers())).json()["session"]
        for i in range(8):
            res = await c3.post("/api/tasks", json={"title": f"x{i}"},
                                headers={"X-Roost-Session": sess})
            assert res.status_code == 200


@pytest.mark.asyncio
async def test_login_has_a_separate_tighter_rate_limit_with_429_and_retry_after():
    r, _ = make_roost(token="k", login_limit=2, rate_limit=0)
    r.auth.register_with_password("bob", "pw-123456", role="member")
    app = create_app(r, manage_lifecycle=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://roost") as c:
        # wrong passwords also consume the login limiter (before lockout logic)
        for _ in range(2):
            res = await c.post("/api/login", json={"name": "bob", "password": "wrong"},
                               headers=admin_key_headers())
            assert res.status_code == 401
        res = await c.post("/api/login", json={"name": "bob", "password": "pw-123456"},
                           headers=admin_key_headers())
        assert res.status_code == 429
        assert res.json()["error"]["code"] == "rate_limited"
        assert "retry-after" in {k.lower() for k in res.headers}
        assert "slow down" in res.json()["error"]["message"]


# --- metrics / usage endpoints ---------------------------------------------------------


@pytest.mark.asyncio
async def test_metrics_endpoint_reports_room_usage_store_and_scheduler():
    r, _ = make_roost(token="k")
    r.cfg.server.token = "k"
    app = create_app(r, manage_lifecycle=False)
    await r.add_task("a task")
    # simulate two activations by writing usage directly (the runner does this per activation)
    assert hasattr(r.store, "add_usage"), "store.add_usage missing"
    r.store.add_usage("wren", "DeepSeek-Flash", prompt_tokens=1000, completion_tokens=200,
                      cached_tokens=600, duration_ms=1200, outcome="done", trigger="nudge")
    r.store.add_usage("wren", "DeepSeek-Flash", prompt_tokens=500, completion_tokens=100,
                      cached_tokens=0, duration_ms=800, outcome="yielded", trigger="nudge")
    r.store.add_usage("sparrow", "other-model", prompt_tokens=300, completion_tokens=50,
                      cached_tokens=100, duration_ms=400, outcome="done", trigger="mentioned")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://roost",
                                 headers=admin_key_headers()) as c:
        res = await c.get("/api/metrics")
        assert res.status_code == 200
        m = res.json()
        assert m["ok"] is True and m["room"]["name"] == "roost"
        assert m["room"]["counts"]["tasks"] == 1
        assert set(m["birds"]) == {"wren", "sparrow", "magpie"}
        assert "state" in m["birds"]["wren"]
        assert "scheduler" in m and "next_due_in" in m["scheduler"]
        assert m["store"]["schema_version"] is not None
        assert m["rate_limit"]["per_minute"] == 120
        u = m["usage"]
        assert u["totals"]["calls"] == 3
        assert u["totals"]["prompt_tokens"] == 1800
        assert u["totals"]["completion_tokens"] == 350
        assert u["totals"]["cached_tokens"] == 700
        assert 0.38 <= u["totals"]["cache_hit_ratio"] <= 0.39
        assert u["by_bird"]["wren"]["calls"] == 2
        assert u["by_model"]["other-model"]["prompt_tokens"] == 300
        assert u["by_outcome"]["done"] == 2 and u["by_outcome"]["yielded"] == 1
        assert m["avg_activation_ms"] == pytest.approx(800.0)
        # the /api/usage endpoint serves the same accounting, plus recent rows on request
        u2 = (await c.get("/api/usage")).json()
        assert u2["totals"]["calls"] == 3
        u3 = (await c.get("/api/usage", params={"recent": 2})).json()
        assert len(u3["recent"]) == 2
        assert (await c.get("/api/usage", params={"since": "2999-01-01T00:00:00Z"})).json()["totals"]["calls"] == 0


@pytest.mark.asyncio
async def test_runner_records_usage_for_each_activation():
    r, fake = make_roost(default=lambda req: ModelTurn(text="hello"))
    assert hasattr(r.store, "usage_summary")
    await r.trigger_bird("wren", reason="nudge")
    u = r.store.usage_summary()
    assert u["totals"]["calls"] == 1
    row = u["by_bird"]["wren"]
    assert row["calls"] == 1 and row["prompt_tokens"] > 0 and row["completion_tokens"] >= 0
    assert "DeepSeek-Flash" in u["by_model"]
    assert u["by_outcome"].get("done") == 1


# --- multi-session / multi-client concurrency ------------------------------------------


@pytest.mark.asyncio
async def test_two_sessions_have_independent_identities_and_rate_buckets():
    r, _ = make_roost(token="k", rate_limit=2)
    r.auth.register_with_password("bob", "pw-bob", role="member")
    r.auth.register_with_password("carol", "pw-carol", role="operator")
    app = create_app(r, manage_lifecycle=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://roost") as c:
        sb = (await c.post("/api/login", json={"name": "bob", "password": "pw-bob"},
                           headers=admin_key_headers())).json()["session"]
        sc = (await c.post("/api/login", json={"name": "carol", "password": "pw-carol"},
                           headers=admin_key_headers())).json()["session"]
        assert sb != sc
        wb = (await c.get("/api/whoami", headers={"X-Roost-Session": sb})).json()["identity"]
        wc = (await c.get("/api/whoami", headers={"X-Roost-Session": sc})).json()["identity"]
        assert wb["name"] == "bob" and wb["role"] == "member"
        assert wc["name"] == "carol" and wc["role"] == "operator"
        # bob is limited after 2 posts; carol still has her own budget
        for i in range(2):
            assert (await c.post("/api/tasks", json={"title": f"b{i}"},
                                 headers={"X-Roost-Session": sb})).status_code == 200
        assert (await c.post("/api/tasks", json={"title": "b2"},
                             headers={"X-Roost-Session": sb})).status_code == 429
        assert (await c.post("/api/tasks", json={"title": "c0"},
                             headers={"X-Roost-Session": sc})).status_code == 200
        # logout is not a mutating /api action for rate limiting (it is how a limited
        # session signs out), and it only ends bob's session
        assert (await c.post("/api/logout", headers={"X-Roost-Session": sb})).status_code == 200
        assert (await c.get("/api/whoami", headers={"X-Roost-Session": sb})).json()["identity"]["role"] == "viewer"
        assert (await c.get("/api/whoami", headers={"X-Roost-Session": sc})).json()["identity"]["role"] == "operator"


@pytest.mark.asyncio
async def test_concurrent_posts_from_many_clients_are_all_stored_once():
    r, _ = make_roost(token="k", rate_limit=0)
    app = create_app(r, manage_lifecycle=False)
    n = 24
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://roost",
                                 headers=admin_key_headers()) as c:
        async def post(i: int):
            res = await c.post("/api/messages", json={"text": f"concurrent message {i}"})
            return res.status_code

        results = await asyncio.gather(*(post(i) for i in range(n)))
    assert all(code == 200 for code in results), results
    texts = [m.text for m in r.store.list_messages(limit=200) if m.author_type == "human"]
    assert len(texts) == n
    assert len(set(texts)) == n


@pytest.mark.asyncio
async def test_concurrent_task_updates_do_not_corrupt_the_store():
    r, _ = make_roost(token="k", rate_limit=0)
    app = create_app(r, manage_lifecycle=False)
    t = await r.add_task("shared task")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://roost",
                                 headers=admin_key_headers()) as c:
        async def note(i: int):
            res = await c.post(f"/api/tasks/{t.id}/notes", json={"text": f"note {i}",
                                                                 "author": f"user{i}"})
            return res.status_code

        results = await asyncio.gather(*(note(i) for i in range(16)))
    assert all(code == 200 for code in results)
    got = r.store.get_task(t.id)
    assert len(got.notes) == 16
    assert len({n["text"] for n in got.notes}) == 16


# --- prompt-size and prefix-stability regression ---------------------------------------


def test_prompt_size_regression_bounded_for_a_large_room():
    """A room with thousands of messages must still build a prompt inside the budget,
    and the static (system) prefix must be byte-identical between activations so the
    provider's prefix cache can hit."""
    from roost.models import Message
    r, _ = make_roost()
    r.cfg.budget.prompt_budget_tokens = 4096
    for i in range(1500):
        r.store.add_message(Message(channel="general", author_type="bird" if i % 2 else "human",
                                    author_id="wren" if i % 2 else "operator",
                                    author_name="Wren" if i % 2 else "operator",
                                    text=f"message number {i} with some filler text " + "x" * 40))
    cb = ContextBuilder(r.store, r.cfg)
    t0 = time.perf_counter()
    ctx1 = cb.build("wren", "nudge")
    ctx2 = cb.build("wren", "nudge")
    elapsed = time.perf_counter() - t0
    assert ctx1.tokens <= 4096 and ctx2.tokens <= 4096
    assert ctx1.system == ctx2.system, "static prefix must be stable for prefix caching"
    # the largest zone is still bounded well below the budget; the prompt is not mostly system
    assert ctx1.breakdown["system"] < 4096
    # build twice over 1500 messages comfortably fast (well under a second per build)
    assert elapsed < 2.0, f"prompt build too slow: {elapsed:.2f}s for two builds"


def test_prompt_breakdown_does_not_grow_with_history():
    """Adding lots of old history must not increase the assembled prompt beyond budget."""
    from roost.models import Message
    r, _ = make_roost()
    r.cfg.budget.prompt_budget_tokens = 3000
    cb = ContextBuilder(r.store, r.cfg)
    for i in range(50):
        r.store.add_message(Message(channel="general", author_type="human", author_id="operator",
                                    author_name="operator", text=f"early {i}"))
    a = cb.build("wren", "nudge")
    for i in range(800):
        r.store.add_message(Message(channel="general", author_type="human", author_id="operator",
                                    author_name="operator",
                                    text=f"more {i} " + "y" * 60))
    b = cb.build("wren", "nudge")
    assert b.tokens <= 3000 and a.tokens <= 3000
    assert b.tokens <= b.budget
    _ = json
    _ = ToolCall
    _ = Identity


@pytest.mark.asyncio
async def test_runner_sums_prompt_tokens_per_turn_from_provider_usage():
    """Prompt tokens are the sum of the provider's usage report across turns, not the
    size of the first context build (which would undercount multi-turn spend and could
    make cached_tokens exceed prompt_tokens)."""
    from roost.models import Usage

    def say_turn(n: int) -> ModelTurn:
        return ModelTurn(tool_calls=[ToolCall(id=f"c{n}", name="say", arguments={"text": f"msg {n}"})],
                         stop_reason="tool_use", usage=Usage(prompt_tokens=100 * n, completion_tokens=10,
                                                             cached_tokens=60 * n))

    r, fake = make_roost(script=[say_turn(1), say_turn(2), ModelTurn(
        text="done", usage=Usage(prompt_tokens=300, completion_tokens=5, cached_tokens=150))])
    res = await r.trigger_bird("wren", reason="nudge")
    await r.stop()
    assert res.turns == 3
    assert res.usage.prompt_tokens == 100 + 200 + 300
    assert res.usage.cached_tokens == 60 + 120 + 150
    assert res.usage.cached_tokens <= res.usage.prompt_tokens
    row = r.store.usage_summary()["by_bird"]["wren"]
    assert row["prompt_tokens"] == 600 and row["cached_tokens"] == 330
    assert row["cache_hit_ratio"] == pytest.approx(0.55)


@pytest.mark.asyncio
async def test_runner_prompt_tokens_fall_back_to_context_estimate_when_usage_missing():
    r, fake = make_roost(default=lambda req: ModelTurn(text="hi"))  # FakeProvider: zero usage
    res = await r.trigger_bird("wren", reason="nudge")
    await r.stop()
    assert res.turns == 1
    assert res.usage.prompt_tokens > 0


@pytest.mark.asyncio
async def test_runner_passes_tool_call_count_to_detector():
    """A read-only + yield activation (tool calls, no mutation) must not be scored empty."""
    from roost.models import ToolCall

    counter = {"n": 0}

    def scout_then_yield(req):
        counter["n"] += 1
        # distinct reasons so the repetition component stays out of this test
        return ModelTurn(tool_calls=[ToolCall(id="c1", name="task_list", arguments={}),
                                     ToolCall(id="c2", name="yield",
                                              arguments={"reason": f"looked at the board, pass {counter['n']}"})],
                         stop_reason="tool_use")

    r, fake = make_roost(default=scout_then_yield)
    for _ in range(4):
        await r.trigger_bird("magpie", reason="nudge")
    await r.stop()
    h = r.bird_health("magpie")
    assert h is not None and h.healthy and h.state != "cooldown"
    assert h.score < 0.8


@pytest.mark.asyncio
async def test_global_activation_cap_bounds_simultaneous_model_turns():
    """run.concurrent_max caps simultaneous activations across all birds and triggers
    (scheduler nudges, @mentions, commands), so a small local endpoint never sees more
    concurrent model requests than configured — mention cascades cannot bypass it."""
    from roost.models import ModelRequest

    class SlowFake(FakeProvider):
        def __init__(self):
            super().__init__()
            self.current = 0
            self.peak = 0

        async def turn(self, req: ModelRequest) -> ModelTurn:
            self.current += 1
            self.peak = max(self.peak, self.current)
            await asyncio.sleep(0.05)
            self.current -= 1
            return ModelTurn(text="ok")

    def make(cap: int) -> tuple[Roost, SlowFake]:
        cfg = default_config()
        cfg.store_path = ":memory:"
        cfg.classifier = ClassifierConfig(enabled=False)
        cfg.run.default_interval_seconds = 3600
        cfg.run.concurrent_max = cap
        for b in cfg.birds:
            b.nudge = {}
        fake = SlowFake()
        return Roost(cfg, fake=fake), fake

    # cap = 1: three birds triggered at once run strictly one after another
    r, fake = make(1)
    try:
        await asyncio.gather(*(r.trigger_bird(b, reason="nudge")
                               for b in ("wren", "sparrow", "magpie")))
    finally:
        await r.stop()
    assert fake.peak == 1, f"expected serial activations, saw peak {fake.peak}"

    # cap = 2: never more than two model turns in flight
    r2, fake2 = make(2)
    try:
        await asyncio.gather(*(r2.trigger_bird(b, reason="nudge")
                               for b in ("wren", "sparrow", "magpie")))
    finally:
        await r2.stop()
    assert fake2.peak == 2, f"expected peak 2, saw {fake2.peak}"

    # a waiting activation still completes (is not dropped)
    state = r.store.get_bird_state("magpie")
    assert state is not None


@pytest.mark.asyncio
async def test_runner_trims_conversation_to_fit_a_small_context_window():
    """On a small-window endpoint the request (system + tool schema + output reserve +
    conversation) must stay inside context_size as tool results accumulate."""
    from roost.models import ModelRequest, ToolCall, Usage

    seen: list[ModelRequest] = []

    class BigToolFake(FakeProvider):
        async def turn(self, req: ModelRequest) -> ModelTurn:
            seen.append(req)
            n = len(seen)
            if n <= 2:  # call a tool twice, each returning a huge result
                return ModelTurn(tool_calls=[ToolCall(id=f"c{n}", name="task_list", arguments={})],
                                 stop_reason="tool_use", usage=Usage(prompt_tokens=100, completion_tokens=10))
            return ModelTurn(text="done", usage=Usage(prompt_tokens=100, completion_tokens=10))

    cfg = default_config()
    cfg.store_path = ":memory:"
    cfg.classifier = ClassifierConfig(enabled=False)
    cfg.run.default_interval_seconds = 3600
    cfg.providers["local"].context_size = 4000
    cfg.providers["local"].max_output_tokens = 500
    for b in cfg.birds:
        b.nudge = {}
    fake = BigToolFake()
    r = Roost(cfg, fake=fake)
    # make the tool return a very large result
    big = "x" * 20000
    orig = r.tools.execute

    async def big_execute(name, args, ctx):
        res = await orig(name, args, ctx)
        res.content = big
        return res
    r.tools.execute = big_execute  # type: ignore[method-assign]
    try:
        res = await r.trigger_bird("wren", reason="nudge")
    finally:
        await r.stop()
    assert res.turns == 3
    from roost.context import count_tokens
    for req in seen:
        total = count_tokens(req.system) + sum(count_tokens(m.text()) + 4 for m in req.messages)
        total += count_tokens(json.dumps([t.name + (t.description or "") for t in req.tools]))
        assert total <= 4000 + 400, f"turn request did not fit the window: {total}"
    # the trimmed tool result is marked, not silently dropped
    assert any("trimmed to fit the context window" in m.text() for req in seen for m in req.messages)


@pytest.mark.asyncio
async def test_classifier_retries_with_a_larger_budget_on_an_unparseable_reply():
    """A reasoning-parser endpoint can spend a small classifier budget on thinking and
    return no JSON; one retry with the larger budget must be tried before failing closed."""
    from roost.classifier import Classifier
    from roost.config import ClassifierConfig, default_config
    from roost.models import ChatMessage, ModelRequest

    seen: list[int] = []

    class ReasoningFake(FakeProvider):
        async def turn(self, req: ModelRequest) -> ModelTurn:
            seen.append(req.max_tokens)
            if req.max_tokens <= 160:
                return ModelTurn(text="", reasoning="thinking...")
            return ModelTurn(text='{"verdict":"safe","reason":"ordinary test run"}')

    cfg = default_config()
    cfg.store_path = ":memory:"
    cfg.classifier = ClassifierConfig(enabled=True, max_tokens=160, max_tokens_retry=1024)
    fake = ReasoningFake()
    r = Roost(cfg, fake=fake)
    cl = Classifier(r.cfg.classifier, r.cfg, r.router)
    res = await cl.classify("ls -la", "shell", "working in a temp dir")
    await r.stop()
    assert res.allowed and res.verdict == "safe"
    assert seen[:2] == [160, 1024], f"expected a small attempt then a retry, saw {seen}"
    _ = ChatMessage


@pytest.mark.asyncio
async def test_reasoning_model_empty_max_tokens_turn_gets_a_budget_bump():
    """A reasoning-parser endpoint can spend the whole max_tokens on thinking and return
    no text / no tool calls with stop_reason max_tokens. The runner must retry once with
    a larger budget (and ask for a shorter answer) instead of ending silently."""
    from roost.models import ModelRequest, Usage

    seen: list[int] = []
    prompts: list[str] = []

    class ThinkingFake(FakeProvider):
        async def turn(self, req: ModelRequest) -> ModelTurn:
            seen.append(req.max_tokens)
            prompts.append(req.messages[-1].text())
            if len(seen) == 1:
                return ModelTurn(text="", reasoning="thinking...", stop_reason="max_tokens",
                                 usage=Usage(prompt_tokens=10, completion_tokens=50))
            return ModelTurn(text="final answer", stop_reason="end_turn",
                             usage=Usage(prompt_tokens=10, completion_tokens=5))

    cfg = default_config()
    cfg.store_path = ":memory:"
    cfg.classifier = ClassifierConfig(enabled=False)
    cfg.run.default_interval_seconds = 3600
    for b in cfg.birds:
        b.nudge = {}
    r = Roost(cfg, fake=ThinkingFake())
    try:
        res = await r.trigger_bird("wren", reason="nudge")
        assert res.outcome == "done"
    finally:
        await r.stop()
    assert len(seen) == 2, f"expected a retry after the empty max_tokens turn: {seen}"
    assert seen[1] > seen[0], f"retry budget should be larger: {seen}"
    assert any("[BUDGET]" in p for p in prompts)
    posts = [m for m in r.store.list_messages() if m.author_type == "bird"]
    assert posts and "final answer" in posts[-1].text


@pytest.mark.asyncio
async def test_activation_usage_rows_record_a_real_duration():
    """duration_ms is stamped before the usage row/event are written, not left at 0."""
    def slow(req):
        time.sleep(0.02)
        return ModelTurn(text="done")

    r, _ = make_roost(default=slow)
    await r.trigger_bird("wren", reason="test")
    recent = r.store.usage_recent(limit=5)
    assert recent, "activation should write a usage row"
    assert recent[0]["duration_ms"] >= 10, recent[0]


@pytest.mark.asyncio
async def test_think_block_is_attached_to_the_posted_message_only_when_thinking_is_on():
    """Owner directive: the reasoning travels with the message when the bird has thinking
    enabled (collapsed in the UI), and the full text always goes to the event log."""
    from roost.models import ModelRequest, Usage

    def thinking_reply(req: ModelRequest) -> ModelTurn:
        _ = req
        return ModelTurn(text="the answer is 391", reasoning="17 * 23 = 391, so the answer is 391",
                         usage=Usage(prompt_tokens=10, completion_tokens=20))

    # thinking ON: the posted message carries the think block in meta, the log has the thought
    r, _ = make_roost(default=thinking_reply)
    for b in r.cfg.birds:
        b.thinking = "medium"
    try:
        res = await r.trigger_bird("wren", reason="test")
        assert res.outcome == "done"
    finally:
        await r.stop()
    posts = [m for m in r.store.list_messages() if m.author_type == "bird"]
    assert posts and posts[-1].meta.get("thinking", "").startswith("17 * 23")
    thoughts = r.store.list_events(kind="thought", limit=5)
    assert any("17 * 23 = 391" in (e["data"].get("text") or "") for e in thoughts)

    # thinking OFF: no think block is attached to the message
    r2, _ = make_roost(default=thinking_reply)
    try:
        res2 = await r2.trigger_bird("wren", reason="test")
        assert res2.outcome == "done"
    finally:
        await r2.stop()
    posts2 = [m for m in r2.store.list_messages() if m.author_type == "bird"]
    assert posts2 and not posts2[-1].meta.get("thinking")


@pytest.mark.asyncio
async def test_say_tool_post_carries_the_turn_think_block_when_thinking_is_on():
    """The `say` tool posts through the roost facade; a turn's reasoning must ride along."""
    from roost.models import ModelRequest, ToolCall, Usage

    def say_then_stop(req: ModelRequest) -> ModelTurn:
        _ = req
        return ModelTurn(text="", reasoning="checking the sum first",
                         tool_calls=[ToolCall(id="c1", name="say", arguments={"text": "done: 391"})],
                         usage=Usage(prompt_tokens=10, completion_tokens=20))

    r, _ = make_roost(default=say_then_stop)
    for b in r.cfg.birds:
        b.thinking = "low"
    try:
        await r.trigger_bird("wren", reason="test")
    finally:
        await r.stop()
    posts = [m for m in r.store.list_messages() if m.author_type == "bird"]
    assert posts and posts[-1].text == "done: 391"
    assert posts[-1].meta.get("thinking") == "checking the sum first"

"""E005 tests: HTTP API (REST+SSE+WS), ACP stdio, CLI."""

from __future__ import annotations

import asyncio
import json
import sys

import httpx
import pytest

from roost.config import ClassifierConfig, default_config
from roost.core import Roost
from roost.models import ModelTurn
from roost.providers import FakeProvider


def make_roost(script=None, default=None):
    cfg = default_config()
    cfg.store_path = ":memory:"
    cfg.classifier = ClassifierConfig(enabled=False)
    cfg.run.default_interval_seconds = 3600
    for b in cfg.birds:
        b.nudge = {}
    fake = FakeProvider(script=script,
                        default=default or (lambda req: ModelTurn(text="ok from bird")))
    return Roost(cfg, fake=fake), fake


#: operator key used by the HTTP tests (a fresh roost starts with no credential, so
#: anonymous callers are read-only viewers; tests present this key to act as operator)
OP_KEY = "test-operator-key"


@pytest.fixture
def app_client():
    r, fake = make_roost()
    r.cfg.server.token = OP_KEY
    from roost.api import create_app
    app = create_app(r)
    transport = httpx.ASGITransport(app=app)
    return r, fake, transport


@pytest.mark.asyncio
async def test_http_rest_health_roost_birds(app_client):
    r, fake, transport = app_client
    async with httpx.AsyncClient(transport=transport, base_url="http://roost", headers={"Authorization": f"Bearer {OP_KEY}"}) as c:
        h = (await c.get("/api/health")).json()
        assert h["ok"] is True and len(h["birds"]) == 3
        info = (await c.get("/api/roost")).json()
        assert info["name"] == "roost" and len(info["birds"]) == 3
        birds = (await c.get("/api/birds")).json()["birds"]
        assert {b["id"] for b in birds} == {"wren", "sparrow", "magpie"}
        b = (await c.get("/api/birds/wren")).json()
        assert b["role"] == "builder"
        assert (await c.get("/api/birds/nobody")).status_code == 404
        # status page
        page = await c.get("/")
        assert page.status_code == 200 and "Roost" in page.text


@pytest.mark.asyncio
async def test_http_post_message_and_feed_and_trigger(app_client):
    r, fake, transport = app_client
    async with httpx.AsyncClient(transport=transport, base_url="http://roost", headers={"Authorization": f"Bearer {OP_KEY}"}) as c:
        out = (await c.post("/api/messages", json={"text": "@wren hello there"})).json()
        assert out["message"]["text"] == "@wren hello there"
        assert "wren" in out["triggered"]
        await r.wait_background()
        feed = (await c.get("/api/messages")).json()["messages"]
        assert any(m["author_type"] == "human" for m in feed)
        assert any(m["author_id"] == "wren" and m["text"] == "ok from bird" for m in feed)
        # trigger endpoint
        t = (await c.post("/api/birds/sparrow/trigger", json={"text": "wake up"})).json()
        assert t["ok"]
        await r.wait_background()
        assert len(fake.calls) >= 2


@pytest.mark.asyncio
async def test_http_commands_pause_resume_mission_mode(app_client):
    r, fake, transport = app_client
    async with httpx.AsyncClient(transport=transport, base_url="http://roost", headers={"Authorization": f"Bearer {OP_KEY}"}) as c:
        rep = (await c.post("/api/command", json={"text": "!pause"})).json()["reply"]
        assert "Paused all" in rep
        assert (await c.get("/api/roost")).json()["paused_all"] is True
        rep = (await c.post("/api/command", json={"text": "!resume"})).json()["reply"]
        assert "Resumed all" in rep
        rep = (await c.post("/api/mission", json={"text": "build a lighthouse"})).json()
        assert rep["mission"] == "build a lighthouse"
        assert (await c.get("/api/mission")).json()["mission"] == "build a lighthouse"
        rep = (await c.post("/api/mode", json={"mode": "fast"})).json()
        assert rep["mode"] == "fast"
        bad = await c.post("/api/mode", json={"mode": "bogus"})
        assert bad.status_code == 400
        # bird pause/resume endpoints
        assert (await c.post("/api/birds/wren/pause")).json()["bird"]["paused"] is True
        assert (await c.post("/api/birds/wren/resume")).json()["bird"]["paused"] is False
        assert (await c.post("/api/pause")).json()["paused_all"] is True
        assert (await c.post("/api/resume")).json()["paused_all"] is False


@pytest.mark.asyncio
async def test_http_memory_summaries_notes_classify(app_client):
    r, fake, transport = app_client
    async with httpx.AsyncClient(transport=transport, base_url="http://roost", headers={"Authorization": f"Bearer {OP_KEY}"}) as c:
        await c.post("/api/memory", json={"text": "the mission is to build a roost for birds"})
        hits = (await c.get("/api/memory/search", params={"q": "build a roost"})).json()["hits"]
        assert hits and "roost" in hits[0]["text"]
        await c.post("/api/summaries/rebuild")
        sums = (await c.get("/api/summaries", params={"bucket": "hour"})).json()["summaries"]
        assert sums is not None
        from roost.models import Note
        r.store.add_note(Note(bird_id="wren", text="a private note"))
        notes = (await c.get("/api/birds/wren/notes")).json()["notes"]
        assert notes and notes[0]["text"] == "a private note"
        ch = (await c.get("/api/channels")).json()["channels"]
        assert ch[0]["id"] == "general"


@pytest.mark.asyncio
async def test_http_auth_token_enforced():
    cfg = default_config()
    cfg.store_path = ":memory:"
    cfg.classifier = ClassifierConfig(enabled=False)
    cfg.server.token = "sekret"
    r = Roost(cfg, fake=FakeProvider(default=lambda req: ModelTurn(text="ok")))
    from roost.api import create_app
    app = create_app(r)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://roost") as c:
        assert (await c.get("/api/roost")).status_code == 401
        assert (await c.get("/api/roost", headers={"Authorization": "Bearer sekret"})).status_code == 200
        assert (await c.get("/api/roost", headers={"X-Roost-Token": "sekret"})).status_code == 200
        assert (await c.get("/api/health")).status_code == 200  # health stays open
        # C2: the operator key is never accepted from the query string (it leaks to logs)
        assert (await c.get("/api/roost", params={"token": "sekret"})).status_code == 401


@pytest.mark.asyncio
async def test_http_sse_stream_pushes_message(app_client):
    r, fake, transport = app_client
    got: list[dict] = []

    def cb(ev):
        got.append(ev)

    r.subscribe(cb)
    async with httpx.AsyncClient(transport=transport, base_url="http://roost", headers={"Authorization": f"Bearer {OP_KEY}"}) as c:
        await c.post("/api/messages", json={"text": "stream me"})
        # wait for the api's own event dispatch (synchronous through subscribers)
        await asyncio.sleep(0.05)
    assert any(e.get("kind") == "message" for e in got)
    # SSE endpoint: the StreamingResponse generator yields `event: hello` first and
    # forwards events; drive the response body iterator directly with a timeout.

    from roost.api import create_app
    app = create_app(r)
    # call the endpoint function through the route table
    route = [rt for rt in app.routes if getattr(rt, "path", "") == "/api/stream"][0]

    class FakeRequest:
        async def is_disconnected(self):
            return False
    from roost.auth import Identity
    resp = await route.endpoint(FakeRequest(), identity=Identity(user_id="operator", name="operator",
                                                                  role="admin", source="key", authenticated=True))
    assert resp.media_type == "text/event-stream"
    it = resp.body_iterator
    first = await asyncio.wait_for(it.__anext__(), timeout=5)
    assert first.startswith("event: hello")
    # a message posted now arrives as a "message" SSE frame (post as operator)
    from roost.auth import Identity
    await r.post_message("sse test message", identity=Identity(user_id="operator", name="operator",
                                                                role="admin", source="key", authenticated=True))
    frame = await asyncio.wait_for(it.__anext__(), timeout=5)
    assert "event: message" in frame or "message" in frame
    await it.aclose()


@pytest.mark.asyncio
async def test_http_websocket_roundtrip(app_client):
    r, fake, transport = app_client
    from roost.api import create_app
    app = create_app(r)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://roost"):
        pass
    from starlette.testclient import TestClient
    # use Starlette's sync TestClient for websockets (it runs the app in a thread)
    with TestClient(app) as tc:
        # a token-protected roost authenticates the websocket with a first auth message
        with tc.websocket_connect("/ws") as ws:
            ws.send_json({"type": "auth", "key": OP_KEY})
            ws.send_json({"type": "message", "text": "via websocket"})
            ack = ws.receive_json()
            assert ack["kind"] == "ack" or "message" in ack
            # a message event should follow
            ev = ws.receive_json()
            assert ev["kind"] in ("message", "ack")


# --- ACP -------------------------------------------------------------------------------


# --- ACP -------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_acp_over_real_stdio_subprocess():
    """Launch `roost acp` as a real subprocess and drive it with the SDK's ClientSideConnection."""
    from acp import ClientSideConnection

    config_path = "/var/tmp/roost-acp-test.yaml"
    import yaml

    from roost.config import init_config_yaml
    data = yaml.safe_load(init_config_yaml())
    data["store_path"] = "/var/tmp/roost-acp-test.db"
    data["providers"]["local"]["base_url"] = "http://127.0.0.1:4000"
    data["run"]["mode"] = "timer"
    data["run"]["default_interval_seconds"] = 3600
    for b in data["birds"]:
        b["nudge"] = {}
    Path = __import__("pathlib").Path
    Path(config_path).write_text(yaml.safe_dump(data))
    try:
        Path("/var/tmp/roost-acp-test.db").unlink()
    except FileNotFoundError:
        pass

    # The subprocess will try to reach the real LiteLLM. Use it live if reachable, else skip.
    import httpx
    try:
        r = httpx.get("http://127.0.0.1:4000/v1/models", timeout=3.0)
        if r.status_code >= 400:
            pytest.skip("LiteLLM not reachable")
    except Exception:
        pytest.skip("LiteLLM not reachable")

    env = {**__import__("os").environ}
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "roost.cli", "--config", config_path, "acp",
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL, env=env)
    # SDK: AgentSideConnection(agent, input_stream=writer, output_stream=reader)
    # For the client: ClientSideConnection(to_client, input_stream=writer_to_agent, output_stream=reader_from_agent)
    chunks: list[str] = []

    class MyClient:
        def on_connect(self, conn):
            self.conn = conn
        async def request_permission(self, *a, **k):
            from acp.schema import RequestPermissionResponse
            return RequestPermissionResponse(outcome={"outcome": "cancelled"})
        async def session_update(self, session_id=None, update=None, **kwargs):
            upd = update
            if getattr(upd, "session_update", None) == "agent_message_chunk":
                c = getattr(upd, "content", None)
                if c is not None and getattr(c, "text", None):
                    chunks.append(c.text)

    client = MyClient()
    conn = ClientSideConnection(client, proc.stdin, proc.stdout)
    try:
        init = await asyncio.wait_for(conn.initialize(protocol_version=1), timeout=15)
        assert init.protocol_version == 1
        sess = await asyncio.wait_for(conn.new_session(cwd="/var/tmp", mcp_servers=[]), timeout=10)
        assert sess.session_id
        prompt = [{"type": "text", "text": "!status"}]
        resp = await asyncio.wait_for(conn.prompt(session_id=sess.session_id, prompt=prompt), timeout=30)
        assert resp.stop_reason in ("end_turn", "max_tokens", "max_turn_requests")
        await asyncio.sleep(0.3)
        assert any("Roost mode" in c or "Wren" in c for c in chunks), chunks
    finally:
        try:
            proc.terminate()
        except ProcessLookupError:
            pass
        try:
            await asyncio.wait_for(proc.wait(), timeout=5)
        except TimeoutError:
            proc.kill()


# --- CLI -------------------------------------------------------------------------------


def test_cli_init_status_doctor(tmp_path, capsys):
    from roost.cli import main
    cfg_path = tmp_path / "roost.yaml"
    assert main(["init", str(cfg_path)]) == 0
    assert cfg_path.exists() and "birds:" in cfg_path.read_text()
    capsys.readouterr()
    # status with in-memory store: override store_path to a temp file
    import yaml
    data = yaml.safe_load(cfg_path.read_text())
    data["store_path"] = str(tmp_path / "r.db")
    cfg_path.write_text(yaml.safe_dump(data))
    assert main(["--config", str(cfg_path), "status", "--json"]) == 0
    out = capsys.readouterr().out
    info = json.loads(out)
    assert info["name"] == "roost" and len(info["birds"]) == 3
    assert main(["--config", str(cfg_path), "doctor", "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["default_model"] == "DeepSeek-Flash"
    # the default doctor output is human-readable text (v0.5.0)
    assert main(["--config", str(cfg_path), "doctor"]) == 0
    text = capsys.readouterr().out
    assert "Config" in text and "Sandbox" in text and "default_model: DeepSeek-Flash" in text
    # re-init refuses to overwrite
    assert main(["init", str(cfg_path)]) == 1


@pytest.mark.asyncio
async def test_cli_run_oneshot_in_process(tmp_path, monkeypatch):
    """`roost run` with a fake provider wired in-process: trigger a bird and print the feed."""
    import yaml

    from roost.cli import _run_oneshot
    from roost.config import config_from_dict, init_config_yaml
    data = yaml.safe_load(init_config_yaml())
    data["store_path"] = str(tmp_path / "r.db")
    data["classifier"]["enabled"] = False
    for b in data["birds"]:
        b["nudge"] = {}
    data["run"]["mode"] = "timer"
    data["run"]["default_interval_seconds"] = 3600
    data["run"]["activation_seconds"] = 5
    cfg = config_from_dict(data)
    fake = FakeProvider(default=lambda req: ModelTurn(text="one-shot done"))
    r = Roost(cfg, fake=fake)
    rc = await _run_oneshot(r, "@wren say hi", None, 5)
    assert rc == 0
    assert any(m.text == "one-shot done" for m in r.store.list_messages())


@pytest.mark.asyncio
async def test_cli_send_to_running_server(app_client):
    r, fake, transport = app_client
    import types

    from roost.cli import cmd_send
    orig_post = httpx.post
    # cmd_send uses a sync httpx.post; run the ASGI app through a sync transport instead
    from starlette.testclient import TestClient

    from roost.api import create_app
    app = create_app(r)

    def fake_post(url, **kw):
        kw.pop("timeout", None)
        path = url.split("http://roost", 1)[-1] if "http://roost" in url else url
        with TestClient(app) as tc:
            return tc.post(path, headers=kw.get("headers"), json=kw.get("json"))
    httpx.post = fake_post
    try:
        args = types.SimpleNamespace(config="nonexistent.yaml", text=["@sparrow", "hello", "cli"],
                                     url="http://roost", token=OP_KEY, channel="general")
        rc = cmd_send(args)
        assert rc == 0
    finally:
        httpx.post = orig_post
    await r.wait_background()
    assert any("hello cli" in m.text for m in r.store.list_messages())

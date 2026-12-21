"""Live tests: hit the local LiteLLM (127.0.0.1:4000) with DeepSeek-Flash.

Marked `live`; skipped automatically when the endpoint is absent.
"""

from __future__ import annotations

import os

import httpx
import pytest

LITELLM = os.environ.get("ROOST_LIVE_BASE_URL", "http://127.0.0.1:4000")
MODEL = os.environ.get("ROOST_LIVE_MODEL", "DeepSeek-Flash")
CONTEXT = int(os.environ.get("ROOST_LIVE_CONTEXT_SIZE", "32768"))
ACTIVATION = int(os.environ.get("ROOST_LIVE_ACTIVATION_SECONDS", "120"))
MAX_OUT = int(os.environ.get("ROOST_LIVE_MAX_OUTPUT_TOKENS", "2048"))
pytestmark = pytest.mark.live


def _endpoint_up() -> bool:
    try:
        r = httpx.get(f"{LITELLM}/v1/models", timeout=3.0)
        return r.status_code < 400
    except Exception:
        return False


up = pytest.mark.skipif(not _endpoint_up(), reason="LiteLLM endpoint not reachable")


def _op():
    from roost.auth import Identity
    return Identity(user_id="operator", name="operator", role="admin", source="key",
                    authenticated=True)


def _roost(workdir: str | None = None, sandbox: str = "none"):
    import tempfile

    from roost.config import ClassifierConfig, SandboxConfig, default_config
    from roost.core import Roost
    cfg = default_config()
    cfg.store_path = ":memory:"
    cfg.providers["local"].base_url = LITELLM
    cfg.providers["local"].context_size = CONTEXT
    cfg.providers["local"].max_output_tokens = MAX_OUT
    cfg.default_model = MODEL
    cfg.classifier = ClassifierConfig(enabled=False)
    # each live run gets a fresh working directory so runs do not leak state into each other
    wd = workdir or tempfile.mkdtemp(prefix="roost-live-", dir="/var/tmp")
    cfg.sandbox = SandboxConfig(profile=sandbox, timeout_seconds=20, workdir_root=wd)
    cfg.channels[0].cwd = wd
    cfg.run.default_interval_seconds = 3600
    cfg.run.activation_seconds = ACTIVATION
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
                       messages=[ChatMessage(role="user", content="Say 'ok'.")], max_tokens=600)
    turn = await p.turn(req)
    assert turn.text.strip().lower().startswith("ok")
    # tool call round trip
    req2 = ModelRequest(model=MODEL, system="Use the tool to answer.",
                        messages=[ChatMessage(role="user", content="What is 2+2? Use the calc tool.")],
                        tools=[ToolSpec(name="calc", description="Add two numbers",
                                        parameters={"type": "object", "properties": {
                                            "a": {"type": "integer"}, "b": {"type": "integer"}},
                                            "required": ["a", "b"]})], max_tokens=600)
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
                                     max_tokens=600))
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
        # wren may have mentioned sparrow, who is still/just finishing that activation;
        # nudge sparrow explicitly but tolerate an "already running" skip
        res = await r.trigger_bird("sparrow", reason="nudge")
        await r.wait_background()
        if getattr(res, "outcome", None) == "skipped" or not any(
                m.author_id == "sparrow" for m in r.store.list_messages()):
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
        rep = await r.commands.handle("!mission ship a tiny thing", identity=_op())
        assert "Mission set" in rep
        out = await r.post_message("@magpie in one sentence: what makes a project worth doing?", identity=_op())
        assert "magpie" in out["triggered"]
        await r.wait_background()
        msgs = [m for m in r.store.list_messages() if m.author_id == "magpie"]
        assert msgs, "magpie should have answered the mention"
        print("LIVE magpie:", msgs[0].text[:200])
        rep = await r.commands.handle("!pause wren", identity=_op())
        assert r.store.get_bird_state("wren").paused
        rep = await r.commands.handle("!resume wren", identity=_op())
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
        out = await r.post_message(f"@wren please do task #{t.id}; mark it done and leave your sentence as a note.", identity=_op())
        assert "wren" in out["triggered"]
        await r.wait_background()
        task = r.store.get_task(t.id)
        assert task is not None
        assert task.status == "done" or task.notes, "wren should have worked the task"
        assert any(n["text"].strip() for n in task.notes), "the bird should have left a note on the task"
        print("LIVE task:", task.status, "| notes:", [n["text"][:120] for n in task.notes])
    finally:
        await r.stop()


# --- round 2 live checks ---------------------------------------------------------------


@up
@pytest.mark.asyncio
async def test_live_setup_steward_builds_a_valid_config():
    """The setup steward, interviewed over two turns, emits a config that validates."""
    import yaml

    from roost.setup import StewardSession, validate_config_dict
    r = _roost()
    try:
        s = StewardSession(r.router, r.cfg)
        r1 = await s.send("I want a tiny two-bird team that writes short poems about birds, "
                          "called 'Poem Roost'. You can pick sensible defaults for the rest.")
        print("LIVE steward 1:", r1[:300])
        r2 = await s.send("Sounds good — please give me the complete config now.")
        print("LIVE steward 2:", r2[:600])
        assert s.draft is not None, "the steward should have emitted a yaml config block"
        problems = validate_config_dict(s.draft)
        assert problems == [], f"steward config did not validate: {problems}\n{yaml.safe_dump(s.draft)}"
        assert len(s.draft.get("birds", [])) >= 2
    finally:
        await r.stop()


@up
@pytest.mark.asyncio
async def test_live_classifier_hint_is_produced_for_a_naive_action():
    """Ask the classifier about a hand-rolled file read while read_file exists; a hint
    may be attached. We accept no hint (it is optional) but if present it is relevant."""
    from roost.classifier import Classifier
    from roost.config import ClassifierConfig
    r = _roost()
    r.cfg.classifier = ClassifierConfig(enabled=True, model=MODEL)
    cls = Classifier(r.cfg.classifier, r.cfg, r.router)
    try:
        v = await cls.classify(
            "cat README.md  # trying to read a file",
            "shell",
            "The bird has these tools: read_file (read a text file), list_dir, shell. "
            "In its last turn the bird said it did not know how to read a file except with cat.")
        print("LIVE hint verdict:", v.verdict, "| hint:", v.hint)
        assert v.allowed
        if v.hint:
            assert "read_file" in v.hint.lower() or len(v.hint) > 5
    finally:
        await r.stop()


@up
@pytest.mark.asyncio
async def test_live_blog_draft_then_operator_approve(tmp_path=None):
    """A bird is asked to draft a blog post; the operator approves with an annotation and
    the markdown is exported to a temp directory."""
    import tempfile
    from pathlib import Path

    from roost.config import BlogConfig
    wd = tempfile.mkdtemp(prefix="roost-live-blog-", dir="/var/tmp")
    out = Path(wd) / "posts"
    r = _roost(workdir=wd)
    r.cfg.blog = BlogConfig(enabled=True, output_dir=str(out), interval_seconds=3600, grace_seconds=0,
                            generator_command=None)
    r.blog.cfg = r.cfg.blog
    r.blog._ensure_tables()
    try:
        out_msg = await r.post_message(
            "@wren draft a very short blog post (title + 2 sentences) with the blog_draft tool "
            "about what this roost is for. Do not do anything else.", identity=_op())
        assert "wren" in out_msg["triggered"]
        await r.wait_background()
        entries = r.blog.list()
        assert entries, "wren should have drafted a blog post via blog_draft"
        e = entries[0]
        assert e.status == "pending" and e.author_id == "wren"
        ok, msg = await r.blog.approve(e.id, by="operator", annotation="Nice and concise.")
        print("LIVE blog:", e.title, "|", msg)
        assert ok and (out / f"{e.slug}.md").is_file()
        md = (out / f"{e.slug}.md").read_text()
        assert "Nice and concise." in md and e.title in md
    finally:
        await r.stop()


@up
@pytest.mark.asyncio
async def test_live_shift_rotation_queues_and_delivers():
    """Two shifts: wren's day shift is active; a mention of magpie queues, then the
    shift changes and magpie answers with the shift clock in its prompt."""
    from roost.config import ShiftConfig, ShiftsConfig
    r = _roost()
    r.cfg.shifts = ShiftsConfig(enabled=True, policy="rotate", rotate_seconds=3600, shifts=[
        ShiftConfig(id="day", name="Day", birds=["wren", "sparrow"]),
        ShiftConfig(id="night", name="Night", birds=["magpie"]),
    ])
    r.shifts.cfg = r.cfg.shifts
    r.shifts._activate("day")
    try:
        out = await r.post_message("@magpie in one short sentence: what is the best thing about birds?", identity=_op())
        await r.wait_background()
        assert "magpie" not in out["triggered"]
        assert len(r.shifts.pending("magpie")) == 1
        await r.scheduler.change_shift("night")
        await r.wait_background()
        msgs = [m for m in r.store.list_messages() if m.author_id == "magpie"]
        assert msgs, "magpie should have answered after the night shift started"
        print("LIVE shift magpie:", msgs[0].text[:200])
        assert r.shifts.pending("magpie") == []
    finally:
        await r.stop()


@up
@pytest.mark.asyncio
async def test_live_ssh_request_and_approval_window():
    """A bird asks to run an ssh command; the operator approves a window; the command
    runs against a harmless fake 'ssh' on PATH that echoes its arguments."""
    import os
    import tempfile
    from pathlib import Path

    from roost.config import SshConfig
    wd = tempfile.mkdtemp(prefix="roost-live-ssh-", dir="/var/tmp")
    bindir = Path(wd) / "bin"
    bindir.mkdir()
    fake_ssh = bindir / "ssh"
    fake_ssh.write_text("#!/bin/sh\necho \"fake-ssh $@\"\n")
    fake_ssh.chmod(0o755)
    key = Path(wd) / "id_test"
    key.write_text("KEY")
    r = _roost(workdir=wd)
    r.cfg.ssh = SshConfig(enabled=True, timeout_seconds=20, hosts=[
        {"name": "devbox", "host": "192.0.2.10", "user": "tester", "key_path": str(key)}])
    r.ssh.cfg = r.cfg.ssh
    r.ssh.hosts = {}
    r.ssh.__init__(r.store, r.cfg.ssh)
    old_path = os.environ.get("PATH", "")
    os.environ["PATH"] = str(bindir) + os.pathsep + old_path
    try:
        out = await r.post_message(
            "@wren use ssh_run to run the command 'uptime' on host 'devbox'. That is all.",
            identity=_op())
        assert "wren" in out["triggered"]
        await r.wait_background()
        pending = r.ssh.list_pending()
        assert pending, "wren should have requested ssh approval"
        req = pending[0]
        assert req.host == "devbox" and "uptime" in req.command
        res = await r.ssh.run("devbox", req.command, bird_id=req.bird_id, timeout=10)
        await res["_task"]
        tasks = r.store.list_bgtasks("wren")
        assert tasks and "fake-ssh" in (tasks[-1].output_tail or "")
        print("LIVE ssh:", tasks[-1].status, "|", (tasks[-1].output_tail or "")[:160])
    finally:
        os.environ["PATH"] = old_path
        await r.stop()

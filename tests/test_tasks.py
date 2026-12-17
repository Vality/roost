"""Task board tests: store CRUD, tools, commands, prompt inclusion, HTTP, events."""

from __future__ import annotations

import httpx
import pytest

from roost.config import ClassifierConfig, default_config
from roost.context import ContextBuilder
from roost.core import Roost
from roost.models import ModelTurn, Task, ToolCall
from roost.providers import FakeProvider
from roost.store import Store
from roost.tools import ToolContext


def make_roost(script=None, default=None):
    cfg = default_config()
    cfg.store_path = ":memory:"
    cfg.classifier = ClassifierConfig(enabled=False)
    cfg.run.default_interval_seconds = 3600
    for b in cfg.birds:
        b.nudge = {}
    fake = FakeProvider(script=script, default=default or (lambda req: ModelTurn(text="ok")))
    return Roost(cfg, fake=fake), fake


# --- store -----------------------------------------------------------------------------


def test_task_store_crud_and_notes():
    s = Store()
    t = s.add_task(Task(title="Build the thing", description="a small thing", priority=1,
                        assignee="wren", created_by="operator"))
    assert t.id == 1 and t.status == "todo"
    got = s.get_task(1)
    assert got.title == "Build the thing" and got.assignee == "wren"
    s.add_task_note(1, "sparrow", "Sparrow", "I found a library for this")
    s.add_task_note(1, "operator", "operator", "keep it tiny")
    got = s.get_task(1)
    assert len(got.notes) == 2 and got.notes[0]["text"].startswith("I found")
    up = s.update_task(1, status="done", done_at="2026-01-01T00:00:00Z")
    assert up.status == "done" and up.done_at == "2026-01-01T00:00:00Z"
    assert s.list_tasks(status="done")[0].id == 1
    assert s.list_tasks(status="todo") == []
    assert s.delete_task(1) is True
    assert s.get_task(1) is None
    assert s.list_task_notes(1) == []
    assert s.delete_task(1) is False
    s.close()


def test_task_list_orders_open_work_first():
    s = Store()
    s.add_task(Task(title="done one", status="done"))
    s.add_task(Task(title="low todo", priority=3))
    s.add_task(Task(title="high todo", priority=1))
    s.add_task(Task(title="doing", status="in_progress"))
    titles = [t.title for t in s.list_tasks()]
    assert titles[0] == "doing" and titles[1] == "high todo"
    assert titles[-1] == "done one"
    s.close()


# --- core board API --------------------------------------------------------------------


@pytest.mark.asyncio
async def test_core_add_update_delete_and_events():
    r, _ = make_roost()
    t = await r.add_task("Ship it", description="the goal", assignee="wren", priority=1,
                         author_id="operator")
    assert t.id and t.assignee == "wren"
    # unknown assignee is ignored, not fatal
    t2 = await r.add_task("Another", assignee="nobody")
    assert t2.assignee is None
    up = await r.update_task(t.id, author_id="wren", status="in_progress", assignee="sparrow")
    assert up.status == "in_progress" and up.assignee == "sparrow"
    with pytest.raises(ValueError):
        await r.update_task(t.id, status="bogus")
    with pytest.raises(ValueError):
        await r.update_task(t.id, assignee="nobody")
    done = await r.update_task(t.id, author_id="wren", status="done")
    assert done.status == "done" and done.done_at
    note = await r.add_task_note(t.id, "finished and tested", author_id="wren")
    assert note and note["author_name"] == "Wren"
    assert await r.add_task_note(999, "x") is None
    events = [e["kind"] for e in r.store.list_events()]
    for k in ("task_added", "task_updated", "task_note"):
        assert k in events
    assert await r.delete_task(t2.id) is True
    assert await r.delete_task(t2.id) is False
    info = r.room_info()
    assert info["counts"]["tasks"] >= 1 and "open_tasks" in info["counts"]


@pytest.mark.asyncio
async def test_tasks_text_rendering():
    r, _ = make_roost()
    assert r.tasks_text() == ""
    t = await r.add_task("Do the thing", description="with care", assignee="wren")
    await r.add_task_note(t.id, "a note")
    txt = r.tasks_text()
    assert "#1" in txt and "todo" in txt and "Do the thing" in txt and "@wren" in txt
    assert "1 notes" in txt


# --- tools -----------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_task_tools_full_cycle():
    r, _ = make_roost()
    ctx = ToolContext(store=r.store, cfg=r.cfg, bird_id="wren", channel="general", roost=r)
    res = await r.tools.execute("task_add", {"title": "Write tests", "description": "cover the board",
                                             "priority": 1}, ctx)
    assert res.ok and res.data["task_id"] == 1
    tid = res.data["task_id"]
    res = await r.tools.execute("task_list", {}, ctx)
    assert res.ok and "Write tests" in res.content
    res = await r.tools.execute("task_update", {"id": tid, "status": "in_progress"}, ctx)
    assert res.ok and "in_progress" in res.content
    res = await r.tools.execute("task_note", {"id": tid, "text": "halfway there"}, ctx)
    assert res.ok
    res = await r.tools.execute("task_show", {"id": tid}, ctx)
    assert res.ok and "halfway there" in res.content and "cover the board" in res.content
    res = await r.tools.execute("task_update", {"id": tid, "status": "done", "assignee": "wren"}, ctx)
    assert res.ok and "done" in res.content
    task = r.store.get_task(tid)
    assert task.status == "done" and task.assignee == "wren" and task.done_at
    res = await r.tools.execute("task_delete", {"id": tid}, ctx)
    assert res.ok and r.store.get_task(tid) is None
    # bad inputs
    assert not (await r.tools.execute("task_update", {"id": 999, "status": "done"}, ctx)).ok
    assert not (await r.tools.execute("task_update", {"id": 1, "status": "nonsense"}, ctx)).ok
    assert not (await r.tools.execute("task_note", {"id": 1, "text": "x"}, ctx)).ok


@pytest.mark.asyncio
async def test_birds_can_work_the_board_through_the_runner():
    """A bird, in an activation, adds a task, notes it, and marks an operator task done."""
    r, fake = make_roost()
    t = await r.add_task("Operator task: fix the parser", author_id="operator")
    # script: wren adds a task, notes the operator task, marks it done, then speaks
    script = [
        ModelTurn(tool_calls=[
            ToolCall(id="a", name="task_add", arguments={"title": "Write a failing test",
                                                         "description": "for the parser bug"}),
            ToolCall(id="b", name="task_note", arguments={"id": t.id, "text": "reproduced; fixing now"}),
        ], stop_reason="tool_use"),
        ModelTurn(tool_calls=[
            ToolCall(id="c", name="task_update", arguments={"id": t.id, "status": "done"}),
            ToolCall(id="d", name="task_list", arguments={}),
        ], stop_reason="tool_use"),
        ModelTurn(text="Fixed the parser and filed a follow-up task."),
    ]
    r.runner.router = fake
    fake.script = script
    res = await r.trigger_bird("wren", reason="command", trigger_text="fix the parser")
    assert res.outcome == "done"
    tasks = {x.title: x for x in r.store.list_tasks()}
    assert "Write a failing test" in tasks and tasks["Write a failing test"].created_by == "wren"
    op = tasks["Operator task: fix the parser"]
    assert op.status == "done" and any("reproduced" in n["text"] for n in op.notes)
    # the board was in the prompt the bird saw
    text = fake.calls[0].messages[0].text()
    assert "shared task board" in text and "Operator task: fix the parser" in text


# --- prompt inclusion ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_context_includes_task_board_and_respects_budget():
    r, _ = make_roost()
    cb = ContextBuilder(r.store, r.cfg)
    ctx0 = cb.build("wren", "nudge")
    assert "shared task board" not in ctx0.messages[0].text()
    await r.add_task("Visible to everyone", description="a shared to-do", assignee="sparrow")
    ctx1 = cb.build("wren", "nudge")
    bundle = ctx1.messages[0].text()
    assert "shared task board" in bundle and "Visible to everyone" in bundle and "@sparrow" in bundle
    assert ctx1.breakdown["tasks"] > 0
    assert ctx1.tokens <= ctx1.budget
    # preamble tells the bird the board exists
    assert "shared task board" in ctx1.system.lower()


@pytest.mark.asyncio
async def test_context_many_tasks_trimmed_within_budget():
    r, _ = make_roost()
    for i in range(120):
        await r.add_task(f"task number {i} " + "x" * 60)
    cfg = r.cfg
    cfg.budget.prompt_budget_tokens = 2500
    cb = ContextBuilder(r.store, cfg)
    ctx = cb.build("wren", "nudge")
    assert ctx.tokens <= 2500
    assert "task number 0" in ctx.messages[0].text()


# --- commands --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_task_commands():
    r, _ = make_roost()
    from roost.auth import Identity
    op = Identity(user_id="operator", name="operator", role="admin", source="key", authenticated=True)
    rep = await r.commands.handle("!task list", identity=op)
    assert "empty" in rep.lower()
    rep = await r.commands.handle("!task add Fix the bug | it crashes on empty input @wren p1", identity=op)
    assert "Added task #1" in rep and "wren" in rep and "p1" in rep
    t = r.store.get_task(1)
    assert t.assignee == "wren" and t.priority == 1 and t.description == "it crashes on empty input"
    assert "Fix the bug" == t.title
    rep = await r.commands.handle("!task list", identity=op)
    assert "#1" in rep and "Fix the bug" in rep
    rep = await r.commands.handle("!task 1 in_progress | started looking", identity=op)
    assert "in_progress" in rep
    t = r.store.get_task(1)
    assert t.status == "in_progress" and any("started looking" in n["text"] for n in t.notes)
    rep = await r.commands.handle("!task note 1 found the cause", identity=op)
    assert "Note added" in rep
    rep = await r.commands.handle("!task show 1", identity=op)
    assert "found the cause" in rep and "it crashes on empty input" in rep
    rep = await r.commands.handle("!task assign 1 sparrow", identity=op)
    assert r.store.get_task(1).assignee == "sparrow"
    rep = await r.commands.handle("!task assign 1 nobody", identity=op)
    assert "No bird named" in rep
    rep = await r.commands.handle("!task 1 done", identity=op)
    assert r.store.get_task(1).status == "done" and r.store.get_task(1).done_at
    rep = await r.commands.handle("!tasks", identity=op)
    assert "Done / cancelled" in rep
    rep = await r.commands.handle("!task rm 1", identity=op)
    assert "Removed task #1" in rep and r.store.get_task(1) is None
    rep = await r.commands.handle("!task 99 done", identity=op)
    assert "No task #99" in rep
    rep = await r.commands.handle("!task 1 nonsense", identity=op)
    assert "Unknown status" in rep or "No task #1" in rep
    rep = await r.commands.handle("!task helpme", identity=op)
    assert "Unknown `!task` subcommand" in rep
    # !help mentions the board
    assert "!task" in (await r.commands.handle("!help", identity=op))


# --- HTTP ------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_http_task_endpoints():
    r, _ = make_roost()
    r.cfg.server.token = "task-key"
    from roost.api import create_app
    app = create_app(r, manage_lifecycle=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://roost",
                                 headers={"Authorization": "Bearer task-key"}) as c:
        # empty
        assert (await c.get("/api/tasks")).json()["tasks"] == []
        # add
        out = (await c.post("/api/tasks", json={"title": "HTTP task", "description": "via api",
                                                "assignee": "wren", "priority": 1})).json()
        tid = out["task"]["id"]
        assert out["task"]["title"] == "HTTP task" and out["task"]["assignee"] == "wren"
        assert (await c.post("/api/tasks", json={"title": "   "})).status_code == 400
        # list & get
        assert len((await c.get("/api/tasks")).json()["tasks"]) == 1
        one = (await c.get(f"/api/tasks/{tid}")).json()["task"]
        assert one["id"] == tid
        assert (await c.get("/api/tasks/999")).status_code == 404
        # update (POST and PATCH)
        upd = (await c.patch(f"/api/tasks/{tid}", json={"status": "in_progress"})).json()["task"]
        assert upd["status"] == "in_progress"
        upd = (await c.post(f"/api/tasks/{tid}", json={"status": "done"})).json()["task"]
        assert upd["status"] == "done" and upd["done_at"]
        assert (await c.patch(f"/api/tasks/{tid}", json={"status": "bogus"})).status_code == 400
        assert (await c.patch(f"/api/tasks/{tid}", json={"assignee": "nobody"})).status_code == 400
        # notes
        n = (await c.post(f"/api/tasks/{tid}/notes", json={"text": "a note from the API"})).json()
        assert n["ok"] and n["note"]["text"] == "a note from the API"
        assert (await c.post("/api/tasks/999/notes", json={"text": "x"})).status_code == 404
        assert "a note from the API" in (await c.get(f"/api/tasks/{tid}")).json()["task"]["notes"][0]["text"]
        # room info counts
        info = (await c.get("/api/roost")).json()
        assert info["counts"]["tasks"] == 1 and info["counts"]["open_tasks"] == 0
        # delete
        assert (await c.delete(f"/api/tasks/{tid}")).json()["ok"] is True
        assert (await c.delete(f"/api/tasks/{tid}")).status_code == 404
        # command endpoint also drives the board
        rep = (await c.post("/api/command", json={"text": "!task add From command"})).json()["reply"]
        assert "Added task" in rep


@pytest.mark.asyncio
async def test_websocket_receives_task_events():
    r, _ = make_roost()
    # the board emits `task` events through the roost event bus
    got = []
    r.subscribe(lambda ev: got.append(ev))
    t = await r.add_task("streamed task")
    await r.update_task(t.id, status="done")
    await r.add_task_note(t.id, "note")
    await r.delete_task(t.id)
    actions = [e.get("action") for e in got if e.get("kind") == "task"]
    assert actions == ["added", "updated", "note", "deleted"]

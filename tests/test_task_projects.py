"""Task-board projects: store migration, core, tools, API endpoints and the status page filter."""

from __future__ import annotations

import httpx
import pytest

from roost.api import STATUS_PAGE, create_app
from roost.config import ClassifierConfig, default_config
from roost.core import Roost
from roost.models import ModelTurn, Project, Task
from roost.providers import FakeProvider
from roost.store import Store
from roost.tools import ToolContext


def make_roost():
    cfg = default_config()
    cfg.store_path = ":memory:"
    cfg.classifier = ClassifierConfig(enabled=False)
    cfg.run.default_interval_seconds = 3600
    for b in cfg.birds:
        b.nudge = {}
    fake = FakeProvider(default=lambda req: ModelTurn(text="ok"))
    return Roost(cfg, fake=fake)


# --- store -------------------------------------------------------------------------------


def test_store_project_crud_and_task_membership():
    s = Store()
    # default project is implicit and always present
    assert [p.id for p in s.list_projects()] == ["general"]
    t_default = s.add_task(Task(title="no project given"))
    assert t_default.project == "general"
    s.add_project(__import__("roost.models", fromlist=["Project"]).Project(id="roost", name="Roost"))
    t = s.add_task(Task(title="Roost task", project="roost"))
    assert s.get_task(t.id).project == "roost"
    assert [x.id for x in s.list_tasks(project="roost")] == [t.id]
    assert [x.id for x in s.list_tasks(project="general")] == [t_default.id]
    assert len(s.list_tasks(project="all")) == 2
    assert s.task_counts_by_project()["roost"] == {"tasks": 1, "open": 1}
    # moving a task between projects works and the counts follow
    s.update_task(t.id, project="general")
    assert s.get_task(t.id).project == "general"
    assert s.task_counts_by_project().get("roost", {"tasks": 0})["tasks"] == 0
    # deleting a project returns its tasks to the default project
    s.update_task(t.id, project="roost")
    assert s.delete_project("roost") is True
    assert s.get_task(t.id).project == "general"
    assert s.get_project("roost") is None
    assert s.delete_project("roost") is False
    s.close()


def test_old_store_is_migrated_with_default_project(tmp_path):
    """A schema-2 database (tasks without a project column) upgrades to v3, old tasks → general."""
    import sqlite3

    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'todo',
            priority INTEGER NOT NULL DEFAULT 2, channel TEXT NOT NULL DEFAULT 'general',
            assignee TEXT, created_by TEXT NOT NULL DEFAULT 'operator',
            created_at TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL DEFAULT '',
            done_at TEXT, due_at TEXT, labels TEXT NOT NULL DEFAULT '[]');
        INSERT INTO tasks(title, created_at, updated_at) VALUES('legacy task', '2026-01-01', '2026-01-01');
        CREATE TABLE kv (key TEXT PRIMARY KEY, value TEXT);
        INSERT INTO kv(key, value) VALUES('schema_version', '2');
        """
    )
    conn.commit()
    conn.close()
    s = Store(path)
    assert s.schema_version() == 6
    assert "tasks.project" in s.migrated_columns
    old = s.list_tasks()[0]
    assert old.title == "legacy task" and old.project == "general"
    assert [p.id for p in s.list_projects()] == ["general"]
    s.close()


# --- core + tools ------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_core_projects_and_task_tools():
    r = make_roost()
    # add a project (name is used as the id when no id is given); ids are slugified
    p = await r.add_project("Roost Dev", name="Roost dev", description="the web app")
    assert p.id == "roost-dev"
    assert "roost-dev" in [x["id"] for x in r.list_projects()]
    assert r.project_info("roost-dev")["tasks"] == 0
    with pytest.raises(ValueError):
        await r.add_project("roost-dev")  # duplicate
    with pytest.raises(ValueError):
        await r.add_project("x", status="bogus")

    # tools: a bird adds a task into a project by id or by display name
    ctx = ToolContext(store=r.store, cfg=r.cfg, bird_id="wren", channel="general", roost=r)
    res = await r.tools.execute("task_add", {"title": "Build the web app", "project": "Roost dev"}, ctx)
    assert res.ok
    t1 = r.store.get_task(res.data["task_id"])
    assert t1.project == "roost-dev"
    res = await r.tools.execute("task_add", {"title": "Unfiled"}, ctx)
    t2 = r.store.get_task(res.data["task_id"])
    assert t2.project == "general"
    # unknown project names fall back to the default project rather than failing
    res = await r.tools.execute("task_add", {"title": "Mystery", "project": "no-such-project"}, ctx)
    assert r.store.get_task(res.data["task_id"]).project == "general"

    # task_list filters by project and reports it
    res = await r.tools.execute("task_list", {"project": "roost-dev"}, ctx)
    assert res.ok and "Build the web app" in res.content and "Unfiled" not in res.content
    assert res.data["tasks"][0]["project"] == "roost-dev"
    res = await r.tools.execute("task_list", {"project": "general"}, ctx)
    assert "Unfiled" in res.content and "Build the web app" not in res.content
    # task_show exposes the project
    res = await r.tools.execute("task_show", {"id": t1.id}, ctx)
    assert res.ok and res.data["task"]["project"] == "roost-dev"
    # task_update can move a task to another project
    res = await r.tools.execute("task_update", {"id": t1.id, "project": "general"}, ctx)
    assert res.ok and r.store.get_task(t1.id).project == "general"

    # project counts reflect the board
    infos = {x["id"]: x for x in r.list_projects()}
    assert infos["roost-dev"]["tasks"] == 0 and infos["general"]["tasks"] == 3
    # updating a project and deleting it are async/evented
    up = await r.update_project("roost-dev", name="Roost Dev 2", status="paused")
    assert up is not None and up.name == "Roost Dev 2" and up.status == "paused"
    assert await r.delete_project("roost-dev") is True
    assert await r.delete_project("roost-dev") is False


# --- HTTP --------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_http_projects_endpoints_and_task_filter():
    r = make_roost()
    r.cfg.server.token = "proj-key"
    app = create_app(r, manage_lifecycle=False)
    headers = {"Authorization": "Bearer proj-key"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://roost",
                                 headers=headers) as c:
        # the default project is always listed
        ps = (await c.get("/api/projects")).json()["projects"]
        assert [p["id"] for p in ps] == ["general"]
        assert (await c.get("/api/projects/general")).json()["project"]["id"] == "general"
        assert (await c.get("/api/projects/nope")).status_code == 404
        # create a project
        out = await c.post("/api/projects", json={"id": "website", "name": "Website",
                                                   "description": "docs + web ui"})
        assert out.status_code == 200
        assert out.json()["project"]["id"] == "website"
        assert (await c.post("/api/projects", json={"": ""})).status_code in (400, 422)
        assert (await c.post("/api/projects", json={"id": "website"})).status_code == 400
        assert (await c.post("/api/projects", json={"id": "x", "status": "bogus"})).status_code == 400
        # add tasks, one into the project one unfiled
        t_a = (await c.post("/api/tasks", json={"title": "Landing page", "project": "website"})).json()["task"]
        t_b = (await c.post("/api/tasks", json={"title": "Random chore"})).json()["task"]
        assert t_a["project"] == "website" and t_b["project"] == "general"
        # filter by project
        only = (await c.get("/api/tasks", params={"project": "website"})).json()["tasks"]
        assert [x["id"] for x in only] == [t_a["id"]]
        gen = (await c.get("/api/tasks", params={"project": "general"})).json()["tasks"]
        assert [x["id"] for x in gen] == [t_b["id"]]
        assert len((await c.get("/api/tasks")).json()["tasks"]) == 2
        # project counts via the projects list
        infos = {p["id"]: p for p in (await c.get("/api/projects")).json()["projects"]}
        assert infos["website"]["tasks"] == 1 and infos["website"]["open"] == 1
        # move a task to another project through PATCH
        moved = (await c.patch(f"/api/tasks/{t_b['id']}", json={"project": "website"})).json()["task"]
        assert moved["project"] == "website"
        assert len((await c.get("/api/tasks", params={"project": "website"})).json()["tasks"]) == 2
        # update a project
        upd = (await c.patch("/api/projects/website", json={"status": "paused", "name": "Web"})).json()["project"]
        assert upd["status"] == "paused" and upd["name"] == "Web"
        # the default project cannot be deleted
        assert (await c.delete("/api/projects/general")).status_code == 400
        # delete the project: its tasks return to the default project
        assert (await c.delete("/api/projects/website")).json()["ok"] is True
        assert (await c.delete("/api/projects/website")).status_code == 404
        gen = (await c.get("/api/tasks", params={"project": "general"})).json()["tasks"]
        assert len(gen) == 2


def test_status_page_has_project_filter():
    """The embedded status page offers a project filter wired to /api/tasks?project=…."""
    assert 'id="projsel"' in STATUS_PAGE
    assert "onchange=\"tasks()\"" in STATUS_PAGE
    assert "/api/tasks"+"" and "project=" in STATUS_PAGE
    assert "/api/projects" in STATUS_PAGE


# --- events ------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_project_events_are_published():
    r = make_roost()
    got = []
    r.subscribe(lambda ev: got.append(ev))
    await r.add_project("events-proj", name="Events")
    await r.update_project("events-proj", name="Events 2")
    await r.delete_project("events-proj")
    kinds = [(e.get("kind"), e.get("action") or e.get("project_id")) for e in got]
    assert ("project", "added") in kinds
    assert ("project", "updated") in kinds
    assert ("project", "deleted") in kinds


# --- project -> workspace link (#188) ---------------------------------------------------


def test_store_project_workspace_field_roundtrips():
    s = Store(":memory:")
    try:
        s.add_project(Project(id="p1", name="P1", root="/tmp/r", workspace="ws-1"))
        assert s.get_project("p1").workspace == "ws-1"
        assert s.update_project("p1", workspace="ws-2").workspace == "ws-2"
        # projects with no workspace keep the field null
        s.add_project(Project(id="p2", name="P2"))
        assert s.get_project("p2").workspace is None
    finally:
        s.close()


@pytest.mark.asyncio
async def test_project_workspace_via_core_and_http():
    r = make_roost()
    r.cfg.server.token = "ws-key"
    p = await r.add_project("site", name="Site", workspace=" ws-main ")
    assert p.workspace == "ws-main"
    assert r.project_info("site")["workspace"] == "ws-main"
    up = await r.update_project("site", workspace="ws-other")
    assert up is not None and up.workspace == "ws-other"
    app = create_app(r, manage_lifecycle=False)
    headers = {"Authorization": "Bearer ws-key"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://roost",
                                 headers=headers) as c:
        out = await c.post("/api/projects", json={"id": "lab", "workspace": "ws-lab"})
        assert out.status_code == 200 and out.json()["project"]["workspace"] == "ws-lab"
        patched = await c.patch("/api/projects/lab", json={"workspace": "ws-lab2"})
        assert patched.json()["project"]["workspace"] == "ws-lab2"


# --- step 2: the project workspace resolves the tools' cwd/scope (#188) ------------------


def _ws_roost(tmp_path):
    """A roost with two workspaces and a bird whose own workspace is `alpha`."""
    from roost.config import WorkspaceConfigModel
    r = make_roost()
    r.cfg.workspaces = [
        WorkspaceConfigModel(id="alpha", root=str(tmp_path / "alpha")),
        WorkspaceConfigModel(id="beta", root=str(tmp_path / "beta")),
    ]
    r.cfg.bird("wren").workspace = "alpha"
    return r


def test_tool_context_project_workspace_precedence(tmp_path):
    r = _ws_roost(tmp_path)
    r.store.add_project(Project(id="site", name="Site", workspace="beta"))
    r.store.add_project(Project(id="legacy", name="Legacy", root=str(tmp_path / "legacy")))
    t_site = r.store.add_task(Task(title="site work", project="site"))
    t_legacy = r.store.add_task(Task(title="legacy work", project="legacy"))
    t_general = r.store.add_task(Task(title="unfiled"))

    def ctx(task_id=None):
        return ToolContext(store=r.store, cfg=r.cfg, bird_id="wren", channel="general",
                           roost=r, task_id=task_id)

    # no task -> the bird's own workspace (unchanged behaviour)
    assert ctx().workspace().id == "alpha"
    assert ctx().cwd() == str(tmp_path / "alpha")
    # a task in a project naming a workspace -> that workspace wins over bird.workspace
    assert ctx(t_site.id).workspace().id == "beta"
    assert ctx(t_site.id).cwd() == str(tmp_path / "beta")
    # a project with only the legacy root -> ad-hoc workspace rooted there
    ws = ctx(t_legacy.id).workspace()
    assert ws is not None and ws.id == "project-legacy" and ws.root == str(tmp_path / "legacy")
    assert ctx(t_legacy.id).cwd() == str(tmp_path / "legacy")
    # a task in the default project (no workspace, no root) -> falls back to the bird's
    assert ctx(t_general.id).workspace().id == "alpha"
    # unknown task id is harmless
    assert ctx(99999).workspace().id == "alpha"


@pytest.mark.asyncio
async def test_project_workspace_scopes_tools_by_task(tmp_path):
    """A bird working a project task gets that project's root as cwd for file/shell tools."""
    r = _ws_roost(tmp_path)
    r.store.add_project(Project(id="site", name="Site", workspace="beta"))
    t_site = r.store.add_task(Task(title="site work", project="site"))
    t_plain = r.store.add_task(Task(title="unfiled"))
    ctx = ToolContext(store=r.store, cfg=r.cfg, bird_id="wren", channel="general", roost=r,
                      task_id=t_site.id)
    res = await r.tools.execute("write_file", {"path": "page.html", "content": "<h1>hi</h1>"}, ctx)
    assert res.ok, res.error
    assert (tmp_path / "beta" / "page.html").read_text() == "<h1>hi</h1>"
    # the bird's own workspace root was not touched by the project task
    assert not (tmp_path / "alpha" / "page.html").exists()
    # the same bird on a general task still writes into its own workspace
    ctx_plain = ToolContext(store=r.store, cfg=r.cfg, bird_id="wren", channel="general", roost=r,
                            task_id=t_plain.id)
    res = await r.tools.execute("write_file", {"path": "note.txt", "content": "mine"}, ctx_plain)
    assert res.ok, res.error
    assert (tmp_path / "alpha" / "note.txt").read_text() == "mine"


@pytest.mark.asyncio
async def test_project_workspace_restricts_tools_and_permissions(tmp_path):
    """The project workspace's allowlist and permission overrides apply to the activation."""
    from roost.config import WorkspaceConfigModel
    r = make_roost()
    r.cfg.workspaces = [
        WorkspaceConfigModel(id="ro", root=str(tmp_path / "ro"), tools=["read_file", "list_dir"],
                             permissions={"shell": False}),
    ]
    r.store.add_project(Project(id="docs", name="Docs", workspace="ro"))
    t = r.store.add_task(Task(title="read the docs", project="docs"))
    ctx = ToolContext(store=r.store, cfg=r.cfg, bird_id="wren", channel="general", roost=r,
                      task_id=t.id)
    res = await r.tools.execute("shell", {"command": "echo hi"}, ctx)
    assert not res.ok and "not enabled in workspace 'ro'" in res.error
    # permission overrides come from the project workspace too
    assert ctx.permission("shell", True) is False


@pytest.mark.asyncio
async def test_trigger_bird_threads_task_id_to_the_tool_context(tmp_path):
    """trigger_bird(task_id=...) reaches the activation's ToolContext (the runner seam)."""
    r = _ws_roost(tmp_path)
    r.store.add_project(Project(id="site", name="Site", workspace="beta"))
    t_site = r.store.add_task(Task(title="site work", project="site"))
    seen: list[ToolContext] = []
    orig = r.runner._tool_context

    def spy(bird_id, channel, task_id=None):
        c = orig(bird_id, channel, task_id=task_id)
        seen.append(c)
        return c

    r.runner._tool_context = spy
    out = await r.trigger_bird("wren", reason="nudge", task_id=t_site.id)
    assert out.activated is True
    assert seen and seen[0].task_id == t_site.id
    assert seen[0].workspace().id == "beta"


@pytest.mark.asyncio
async def test_scheduler_nudge_carries_the_birds_in_progress_task(tmp_path):
    """A scheduler nudge for a bird with an in_progress task it owns activates with that
    task_id, so the task's project workspace scopes its tools (#188 slice 3 wiring)."""
    r = _ws_roost(tmp_path)
    r.store.add_project(Project(id="site", name="Site", workspace="beta"))
    t_site = r.store.add_task(Task(title="site work", project="site", status="in_progress",
                                   assignee="wren"))
    # a todo task and someone else's in_progress task must not be picked
    r.store.add_task(Task(title="later", project="site", status="todo", assignee="wren"))
    r.store.add_task(Task(title="magpie's", project="site", status="in_progress",
                          assignee="magpie"))
    r.store.add_task(Task(title="magpie's todo", project="site", status="todo",
                          assignee="magpie"))
    seen: list[ToolContext] = []
    orig = r.runner._tool_context

    def spy(bird_id, channel, task_id=None):
        c = orig(bird_id, channel, task_id=task_id)
        seen.append(c)
        return c

    r.runner._tool_context = spy
    r.scheduler.nudge("wren")
    await r.wait_background()
    assert seen and seen[0].task_id == t_site.id
    assert seen[0].workspace().id == "beta"
    # magpie has an in_progress task too -> that one is carried
    seen.clear()
    r.scheduler.nudge("magpie")
    await r.wait_background()
    assert seen and seen[0].task_id is not None and seen[0].task_id != t_site.id
    # a bird with no in_progress task of its own is nudged without a task (old behaviour)
    seen.clear()
    r.scheduler.nudge("sparrow")
    await r.wait_background()
    assert seen and seen[0].task_id is None


# --- slice 3: the project's room (channel) routes the activation (#188) -------------------


def _room_roost(tmp_path):
    """A roost with a second channel `site-room` and a project bound to it."""
    from roost.config import ChannelConfigModel
    r = _ws_roost(tmp_path)
    r.cfg.channels.append(ChannelConfigModel(id="site-room", name="Site room",
                                             description="Where the site project is discussed"))
    return r


def test_store_project_room_field_roundtrips():
    s = Store(":memory:")
    try:
        s.add_project(Project(id="p1", name="P1", room="site-room"))
        assert s.get_project("p1").room == "site-room"
        assert s.update_project("p1", room="other-room").room == "other-room"
        s.add_project(Project(id="p2", name="P2"))
        assert s.get_project("p2").room is None
    finally:
        s.close()


@pytest.mark.asyncio
async def test_project_room_via_core_and_http(tmp_path):
    r = _room_roost(tmp_path)
    r.cfg.server.token = "room-key"
    # a known channel is accepted; an unknown one is ignored (None)
    p = await r.add_project("site", name="Site", room=" site-room ")
    assert p.room == "site-room"
    assert r.project_info("site")["room"] == "site-room"
    p2 = await r.add_project("nope", name="Nope", room="ghost-room")
    assert p2.room is None
    # an unknown channel on update is ignored: the existing room is kept
    kept = await r.update_project("site", room="ghost-room")
    assert kept is not None and kept.room == "site-room"
    # clearing the room with an empty string
    up = await r.update_project("site", room="")
    assert up is not None and up.room in ("", None)
    app = create_app(r, manage_lifecycle=False)
    headers = {"Authorization": "Bearer room-key"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://roost",
                                 headers=headers) as c:
        out = await c.post("/api/projects", json={"id": "lab", "room": "site-room"})
        assert out.status_code == 200 and out.json()["project"]["room"] == "site-room"
        patched = await c.patch("/api/projects/lab", json={"room": "general"})
        assert patched.json()["project"]["room"] == "general"


def test_tool_context_project_room(tmp_path):
    r = _room_roost(tmp_path)
    r.store.add_project(Project(id="site", name="Site", room="site-room"))
    t_site = r.store.add_task(Task(title="site work", project="site"))
    t_general = r.store.add_task(Task(title="unfiled"))

    def ctx(task_id=None):
        return ToolContext(store=r.store, cfg=r.cfg, bird_id="wren", channel="general",
                           roost=r, task_id=task_id)

    assert ctx(t_site.id).project_room() == "site-room"
    assert ctx(t_site.id).room() == "site-room"
    assert ctx(t_general.id).project_room() is None
    assert ctx(t_general.id).room() == "general"
    assert ctx().room() == "general"
    # unknown task id is harmless
    assert ctx(99999).room() == "general"


def test_runner_activation_channel_prefers_the_project_room(tmp_path):
    r = _room_roost(tmp_path)
    r.store.add_project(Project(id="site", name="Site", room="site-room"))
    r.store.add_project(Project(id="orphan", name="Orphan", room="ghost-room"))
    t_site = r.store.add_task(Task(title="site work", project="site"))
    t_orphan = r.store.add_task(Task(title="orphan work", project="orphan"))
    t_general = r.store.add_task(Task(title="unfiled"))

    ac = r.runner._activation_channel
    assert ac("general", t_site.id) == "site-room"
    # no task -> the bird's home channel
    assert ac("general", None) == "general"
    # a project whose room is not a known channel falls back to the home channel
    assert ac("general", t_orphan.id) == "general"
    # a task in the default project -> the home channel
    assert ac("general", t_general.id) == "general"
    # unknown task id -> the home channel
    assert ac("general", 987654) == "general"


@pytest.mark.asyncio
async def test_project_room_routes_the_activation_posts(tmp_path):
    """A bird working a task in a project with a room posts into that room, not its home."""
    r = _room_roost(tmp_path)
    r.store.add_project(Project(id="site", name="Site", room="site-room"))
    t_site = r.store.add_task(Task(title="site work", project="site"))
    t_plain = r.store.add_task(Task(title="unfiled"))
    await r.trigger_bird("wren", reason="nudge", task_id=t_site.id)
    await r.wait_background()
    msgs = r.store.list_messages(channel="site-room", limit=50)
    assert any(m.author_id == "wren" for m in msgs), "expected the activation's post in site-room"
    # the bird's home channel got no post for this activation
    home = [m for m in r.store.list_messages(channel="general", limit=50) if m.author_id == "wren"]
    assert not home
    # a task in the default project posts to the home channel as before
    await r.trigger_bird("wren", reason="nudge", task_id=t_plain.id)
    await r.wait_background()
    assert any(m.author_id == "wren" for m in r.store.list_messages(channel="general", limit=50))


# --- slice 3: mention/command activations carry the bird's in_progress task (#188) --------


@pytest.mark.asyncio
async def test_mention_carries_the_birds_in_progress_task(tmp_path):
    """A bird mentioned in the room while it owns an in_progress task is activated with
    that task_id, so the task's project workspace/room applies to the mention too."""
    r = _room_roost(tmp_path)
    r.store.add_project(Project(id="site", name="Site", room="site-room", workspace="beta"))
    t_site = r.store.add_task(Task(title="site work", project="site", status="in_progress",
                                   assignee="wren"))
    r.store.add_task(Task(title="later", project="site", status="todo", assignee="wren"))
    seen: list[ToolContext] = []
    orig = r.runner._tool_context

    def spy(bird_id, channel, task_id=None):
        c = orig(bird_id, channel, task_id=task_id)
        seen.append(c)
        return c

    r.runner._tool_context = spy
    from roost.auth import Identity
    op = Identity(user_id="operator", name="operator", role="admin", source="key",
                  authenticated=True)
    out = await r.post_message("@wren ping about the site", identity=op)
    assert out["triggered"] == ["wren"]
    await r.wait_background()
    assert seen and seen[0].task_id == t_site.id
    assert seen[0].workspace().id == "beta"
    assert seen[0].channel == "site-room"
    # the mention reply landed in the project's room, not the home channel
    assert any(m.author_id == "wren" for m in r.store.list_messages(channel="site-room", limit=50))


@pytest.mark.asyncio
async def test_mention_without_a_task_keeps_the_old_behaviour(tmp_path):
    r = _room_roost(tmp_path)
    seen: list[ToolContext] = []
    orig = r.runner._tool_context

    def spy(bird_id, channel, task_id=None):
        c = orig(bird_id, channel, task_id=task_id)
        seen.append(c)
        return c

    r.runner._tool_context = spy
    from roost.auth import Identity
    op = Identity(user_id="operator", name="operator", role="admin", source="key",
                  authenticated=True)
    out = await r.post_message("@wren hello", identity=op)
    assert out["triggered"] == ["wren"]
    await r.wait_background()
    assert seen and seen[0].task_id is None
    assert seen[0].channel == "general"


@pytest.mark.asyncio
async def test_spawn_trigger_carries_the_birds_in_progress_task(tmp_path):
    """Bird-to-bird mentions (`say`) go through spawn_trigger and get the same task_id."""
    r = _room_roost(tmp_path)
    r.store.add_project(Project(id="site", name="Site", room="site-room"))
    t_site = r.store.add_task(Task(title="site work", project="site", status="in_progress",
                                   assignee="wren"))
    assert r.working_task_id("wren") == t_site.id
    assert r.working_task_id("magpie") is None
    seen: list[int | None] = []
    orig = r.trigger_bird

    async def spy(bird_id, *a, task_id=None, **kw):
        seen.append(task_id)
        return await orig(bird_id, *a, task_id=task_id, **kw)

    r.trigger_bird = spy
    task = r.spawn_trigger("wren", reason="mentioned", trigger_text="@wren look",
                           source_bird="magpie")
    assert task is not None
    r._bg_tasks.add(task)
    task.add_done_callback(r._bg_tasks.discard)
    await r.wait_background()
    assert seen == [t_site.id]


@pytest.mark.asyncio
async def test_project_workspace_pins_the_model_route_of_the_activation(tmp_path):
    """A task's project workspace sets the model route too, not only cwd/tools (#188)."""
    from roost.config import WorkspaceConfigModel
    r = make_roost()
    r.cfg.workspaces = [
        WorkspaceConfigModel(id="alpha", root=str(tmp_path / "alpha"), model="local/small"),
        WorkspaceConfigModel(id="beta", root=str(tmp_path / "beta"), model="local/big"),
    ]
    r.cfg.bird("wren").workspace = "alpha"
    r.store.add_project(Project(id="site", name="Site", workspace="beta"))
    t_site = r.store.add_task(Task(title="site work", project="site"))
    # no task -> the bird's own workspace model route (unchanged)
    assert r.runner._model_for("wren")[0] == "local/small"
    # a task in the project -> the project workspace's model route
    assert r.runner._model_for("wren", t_site.id)[0] == "local/big"
    # a bird's own model still wins over the project workspace's
    r.cfg.bird("wren").model = "local/huge"
    assert r.runner._model_for("wren", t_site.id)[0] == "local/huge"
    # unknown task id / default-project task -> the bird's workspace model
    r.cfg.bird("wren").model = None
    assert r.runner._model_for("wren", 987654)[0] == "local/small"
    t_plain = r.store.add_task(Task(title="unfiled"))
    assert r.runner._model_for("wren", t_plain.id)[0] == "local/small"


@pytest.mark.asyncio
async def test_project_workspace_narrows_the_offered_tools_of_the_activation(tmp_path):
    """The project workspace's tools[] restricts the specs OFFERED to the model, not only
    what execute() allows — the runner and ToolContext must agree on the workspace (#188)."""
    from roost.config import WorkspaceConfigModel
    r = make_roost()
    r.cfg.workspaces = [
        WorkspaceConfigModel(id="alpha", root=str(tmp_path / "alpha"), tools=["*"]),
        WorkspaceConfigModel(id="beta", root=str(tmp_path / "beta"), tools=["say"]),
    ]
    r.cfg.bird("wren").workspace = "alpha"
    r.cfg.bird("wren").tools = ["*"]
    r.store.add_project(Project(id="site", name="Site", workspace="beta"))
    t_site = r.store.add_task(Task(title="site work", project="site", status="in_progress",
                                   assignee="wren"))
    offered: list[list[str]] = []
    orig = r.runner.tools.specs_for

    def spy(bird_tools, **kw):
        specs = orig(bird_tools, **kw)
        offered.append([s.name for s in specs])
        return specs

    r.runner.tools.specs_for = spy
    # no task -> the bird's own workspace (tools "*") offers everything
    await r.trigger_bird("wren", reason="nudge")
    await r.wait_background()
    assert offered and len(offered[0]) > 1
    # a task in the project -> only the project workspace's tools are offered
    offered.clear()
    await r.trigger_bird("wren", reason="nudge", task_id=t_site.id)
    await r.wait_background()
    assert offered == [["say"]]

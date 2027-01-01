"""Agent workspaces: isolated project roots with per-workspace tools, permissions and env.

One roost, several projects on the same host: a bird (or channel) names a workspace and
its file/shell tools then resolve against that workspace's root, its tool allowlist is
intersected with the bird's, and its permission overrides apply.
"""

from __future__ import annotations

import json

import httpx
import pytest

from roost.auth import Identity
from roost.config import (
    ChannelConfigModel,
    ClassifierConfig,
    SandboxConfig,
    WorkspaceConfigModel,
    config_from_dict,
    default_config,
)
from roost.core import Roost
from roost.models import ModelTurn
from roost.providers import FakeProvider
from roost.tools import ToolContext

OP = Identity(user_id="operator", name="operator", role="admin", source="key", authenticated=True)


def make_roost(workspaces=None, **cfg_kw) -> Roost:
    cfg = default_config()
    cfg.store_path = ":memory:"
    cfg.sandbox = SandboxConfig(profile="none", timeout_seconds=10)
    cfg.classifier = ClassifierConfig(enabled=False)
    cfg.run.default_interval_seconds = 3600
    for b in cfg.birds:
        b.nudge = {}
    if workspaces:
        cfg.workspaces = workspaces
    for k, v in cfg_kw.items():
        setattr(cfg, k, v)
    return Roost(cfg, fake=FakeProvider())


def ctx_for(r: Roost, bird_id: str, channel: str = "general") -> ToolContext:
    return ToolContext(store=r.store, cfg=r.cfg, bird_id=bird_id, channel=channel, roost=r,
                       extra={"sandbox": r.sandbox, "classifier": None, "web": r.web,
                              "skills": r.skills, "mcp": r.mcp, "summaries": r.summaries,
                              "memory": r.memory})


# --- config ----------------------------------------------------------------------------


def test_workspace_config_parses_and_validates(tmp_path):
    cfg = config_from_dict({
        "workspaces": [
            {"id": "alpha", "name": "Alpha", "root": str(tmp_path / "alpha"),
             "tools": ["read_file", "write_file", "shell"],
             "permissions": {"write_outside_cwd": False},
             "env": {"PROJECT": "alpha"},
             "model": "local/small"},
            {"id": "beta", "root": "relative/beta"},
        ],
        "channels": [{"id": "general", "workspace": "alpha"}],
        "birds": [{"id": "wren", "role": "builder", "prompt": "p", "workspace": "beta"}],
    }, base_dir=tmp_path)
    assert [w.id for w in cfg.workspaces] == ["alpha", "beta"]
    assert cfg.workspace("alpha").display_name() == "Alpha"
    assert cfg.workspace("beta").root == str((tmp_path / "relative/beta").resolve())
    assert cfg.workspace("nope") is None
    assert cfg.channel("general").workspace == "alpha"
    assert cfg.bird("wren").workspace == "beta"
    assert cfg.birds[0].to_bird_config().workspace == "beta"
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        WorkspaceConfigModel(id="bad id!", root=str(tmp_path))
    # an unknown workspace id is simply unresolved (no crash) rather than fatal
    cfg2 = config_from_dict({"birds": [{"id": "wren", "role": "b", "prompt": "p",
                                        "workspace": "ghost"}]})
    assert cfg2.workspace("ghost") is None


# --- isolation -------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_two_workspaces_do_not_see_each_others_files(tmp_path):
    a_root, b_root = tmp_path / "alpha", tmp_path / "beta"
    r = make_roost(workspaces=[
        WorkspaceConfigModel(id="alpha", root=str(a_root)),
        WorkspaceConfigModel(id="beta", root=str(b_root)),
    ])
    r.cfg.bird("wren").workspace = "alpha"
    r.cfg.bird("sparrow").workspace = "beta"
    wren, sparrow = ctx_for(r, "wren"), ctx_for(r, "sparrow")
    # each bird writes in its own workspace root, by relative path
    res = await r.tools.execute("write_file", {"path": "notes.txt", "content": "alpha secret"}, wren)
    assert res.ok, res.error
    assert (a_root / "notes.txt").read_text() == "alpha secret"
    res = await r.tools.execute("write_file", {"path": "notes.txt", "content": "beta only"}, sparrow)
    assert res.ok, res.error
    assert (b_root / "notes.txt").read_text() == "beta only"
    # listing/reading is confined to the workspace: sparrow's file is not visible to wren
    res = await r.tools.execute("list_dir", {"path": "."}, wren)
    assert res.ok and "notes.txt" in res.content
    res = await r.tools.execute("read_file", {"path": str(b_root / "notes.txt")}, wren)
    assert not res.ok and "outside the working directory" in res.error
    res = await r.tools.execute("read_file", {"path": "../beta/notes.txt"}, wren)
    assert not res.ok
    # shell cwd is the workspace root too
    res = await r.tools.execute("shell", {"command": "pwd"}, wren)
    assert res.ok and res.content.strip() == str(a_root)
    res = await r.tools.execute("shell", {"command": "cat notes.txt"}, sparrow)
    assert res.ok and "beta only" in res.content


@pytest.mark.asyncio
async def test_workspace_restricts_tools_and_applies_env_and_permissions(tmp_path):
    r = make_roost(workspaces=[WorkspaceConfigModel(
        id="readonly", root=str(tmp_path / "ro"), tools=["read_file", "list_dir"],
        permissions={"read_outside_cwd": False, "shell": False}, env={"WS_FLAG": "yes"})])
    r.cfg.bird("wren").workspace = "readonly"
    wren = ctx_for(r, "wren")
    # the tool catalogue handed to the model is filtered to the workspace allowlist
    names = {s.name for s in r.tools.specs_for(["*"], workspace_tools=["read_file", "list_dir"])}
    assert names == {"read_file", "list_dir"}
    # ... and execute enforces it even when a model asks for a disallowed tool
    res = await r.tools.execute("write_file", {"path": "x.txt", "content": "no"}, wren)
    assert not res.ok and "not enabled in workspace" in res.error
    res = await r.tools.execute("shell", {"command": "echo hi"}, wren)
    assert not res.ok
    # env is merged into the workspace's shell environment (tested on a workspace with shell)
    r2 = make_roost(workspaces=[WorkspaceConfigModel(
        id="dev", root=str(tmp_path / "dev"), env={"WS_FLAG": "yes"})])
    r2.cfg.bird("wren").workspace = "dev"
    res = await r2.tools.execute("shell", {"command": "echo $WS_FLAG"}, ctx_for(r2, "wren"))
    assert res.ok and res.content.strip() == "yes"


@pytest.mark.asyncio
async def test_channel_workspace_inherited_when_bird_has_none(tmp_path):
    root = tmp_path / "chanws"
    r = make_roost(workspaces=[WorkspaceConfigModel(id="chanws", root=str(root))])
    r.cfg.channels.append(ChannelConfigModel(id="proj", name="Proj", workspace="chanws"))
    r.cfg.bird("wren").channel = "proj"
    r.cfg.bird("wren").workspace = None
    wren = ctx_for(r, "wren", channel="proj")
    assert wren.workspace().id == "chanws"
    res = await r.tools.execute("write_file", {"path": "c.txt", "content": "hi"}, wren)
    assert res.ok and (root / "c.txt").read_text() == "hi"
    # a bird-level workspace wins over the channel's
    r.cfg.workspaces.append(WorkspaceConfigModel(id="own", root=str(tmp_path / "own")))
    r.cfg.bird("wren").workspace = "own"
    assert wren.workspace().id == "own"


@pytest.mark.asyncio
async def test_workspace_model_override_and_info(tmp_path):
    r = make_roost(workspaces=[WorkspaceConfigModel(id="alpha", root=str(tmp_path / "a"),
                                                    model="local/small")])
    r.cfg.bird("wren").workspace = "alpha"
    assert r.runner._model_for("wren")[0] == "local/small"
    # a bird's own model still wins over the workspace's
    r.cfg.bird("wren").model = "local/big"
    assert r.runner._model_for("wren")[0] == "local/big"
    info = r.room_info()
    assert info["workspaces"][0]["id"] == "alpha"
    assert "wren" in info["workspaces"][0]["birds"]
    assert r.workspace_info("alpha")["model"] == "local/small"
    assert r.workspace_info("missing") == {}


# --- commands + API --------------------------------------------------------------------


@pytest.mark.asyncio
async def test_workspace_command_and_api(tmp_path):
    from roost.api import create_app
    r = make_roost(workspaces=[WorkspaceConfigModel(
        id="alpha", name="Alpha", root=str(tmp_path / "a"), tools=["read_file"],
        permissions={"write_outside_cwd": False})])
    r.cfg.bird("wren").workspace = "alpha"
    reply = await r.commands.handle("!workspace", identity=OP)
    assert "alpha" in reply and "wren" in reply
    reply = await r.commands.handle("!workspace show alpha", identity=OP)
    assert "read_file" in reply and str(tmp_path / "a") in reply
    reply = await r.commands.handle("!workspace show nope", identity=OP)
    assert "No workspace" in reply
    app = create_app(r, manage_lifecycle=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://t") as c:
        h = {"Authorization": f"Bearer {r.cfg.server.resolved_token()}"}
        # token may be unset in test config -> the endpoints are open then
        out = await c.get("/api/workspaces", headers=h)
        assert out.status_code == 200
        assert out.json()["workspaces"][0]["id"] == "alpha"
        one = await c.get("/api/workspaces/alpha", headers=h)
        assert one.status_code == 200 and one.json()["birds"] == ["wren"]
        missing = await c.get("/api/workspaces/ghost", headers=h)
        assert missing.status_code == 404
        ch = await c.get("/api/channels", headers=h)
        assert ch.status_code == 200


@pytest.mark.asyncio
async def test_workspace_api_add_update_remove(tmp_path):
    """POST/PUT/DELETE /api/workspaces edit roost.yaml (validated), apply live, and refuse duplicates."""
    from roost.api import create_app
    cfg_path = tmp_path / "roost.yaml"
    cfg_path.write_text("name: roost\nstore_path: ':memory:'\nchannels:\n  - id: general\n")
    r = make_roost()
    r.cfg.server.token = "k"
    r.setup.config_path = str(cfg_path)
    app = create_app(r, manage_lifecycle=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://t") as c:
        h = {"Authorization": "Bearer k"}
        root = str(tmp_path / "proj")
        body = {"id": "proj", "root": root, "tools": ["read_file"], "permissions": {"write_outside_cwd": False}}
        out = await c.post("/api/workspaces", json=body, headers=h)
        assert out.status_code == 200, out.text
        assert [w["id"] for w in out.json()["workspaces"]] == ["proj"]
        # live config and the YAML file agree
        assert r.cfg.workspace("proj") is not None
        import yaml
        ws = yaml.safe_load(cfg_path.read_text())["workspaces"]
        assert ws[0]["root"] == root and ws[0]["permissions"] == {"write_outside_cwd": False}
        # duplicate id -> 409, bad id -> 422
        dup = await c.post("/api/workspaces", json=body, headers=h)
        assert dup.status_code == 409
        bad = await c.post("/api/workspaces", json={"id": "bad id!", "root": root}, headers=h)
        assert bad.status_code == 422
        # update replaces the entry in place
        upd = await c.put("/api/workspaces/proj", json={**body, "name": "Project", "model": "local/small"}, headers=h)
        assert upd.status_code == 200, upd.text
        assert r.cfg.workspace("proj").name == "Project" and r.cfg.workspace("proj").model == "local/small"
        assert (await c.put("/api/workspaces/ghost", json=body, headers=h)).status_code == 404
        # remove
        gone = await c.delete("/api/workspaces/proj", headers=h)
        assert gone.status_code == 200 and gone.json()["workspaces"] == []
        assert r.cfg.workspaces == []
        assert (await c.delete("/api/workspaces/proj", headers=h)).status_code == 404


@pytest.mark.asyncio
async def test_workspace_cli_add_list_remove(tmp_path):
    from roost.cli import main as cli_main
    cfg_path = tmp_path / "roost.yaml"
    cfg_path.write_text("name: roost\nstore_path: ':memory:'\nchannels:\n  - id: general\n")
    root = tmp_path / "proj"
    assert cli_main(["--config", str(cfg_path), "workspace", "add", "proj", str(root),
                     "--tools", "read_file,write_file", "--perm", "write_outside_cwd=false",
                     "--model", "local/small"]) == 0
    import yaml
    data = yaml.safe_load(cfg_path.read_text())
    ws = data["workspaces"][0]
    assert ws["id"] == "proj" and ws["root"] == str(root)
    assert ws["tools"] == ["read_file", "write_file"]
    assert ws["permissions"]["write_outside_cwd"] is False
    assert ws["model"] == "local/small"
    assert cli_main(["--config", str(cfg_path), "workspace", "list"]) == 0
    assert cli_main(["--config", str(cfg_path), "workspace", "show", "proj"]) == 0
    assert cli_main(["--config", str(cfg_path), "workspace", "remove", "proj"]) == 0
    assert "workspaces" in yaml.safe_load(cfg_path.read_text())
    assert yaml.safe_load(cfg_path.read_text())["workspaces"] == []


def test_workspace_cli_error_paths_and_json_listing(tmp_path, capsys):
    """Pin the CLI error arms (#198): dup add, malformed --perm, ghost show/remove, list --json."""
    import yaml

    from roost.cli import main as cli_main
    cfg_path = tmp_path / "roost.yaml"
    cfg_path.write_text("name: roost\nstore_path: ':memory:'\nchannels:\n  - id: general\n")
    root = tmp_path / "proj"

    def run(*argv):
        rc = cli_main(["--config", str(cfg_path), "workspace", *argv])
        out = capsys.readouterr()
        return rc, out.out, out.err

    # empty state: list prints the hint, list --json prints []
    rc, out, err = run("list")
    assert rc == 0 and "No workspaces configured" in out
    rc, out, err = run("list", "--json")
    assert rc == 0 and json.loads(out) == []

    # happy add, then a duplicate id is refused and the file keeps exactly one entry
    rc, out, err = run("add", "proj", str(root))
    assert rc == 0 and "added workspace 'proj'" in out
    rc, out, err = run("add", "proj", str(root))
    assert rc == 1 and "already exists" in err
    assert [w["id"] for w in yaml.safe_load(cfg_path.read_text())["workspaces"]] == ["proj"]

    # malformed --perm is refused, and nothing is appended
    rc, out, err = run("add", "other", str(tmp_path / "other"), "--perm", "novalue")
    assert rc == 1 and "expects KEY=VALUE" in err
    assert [w["id"] for w in yaml.safe_load(cfg_path.read_text())["workspaces"]] == ["proj"]

    # list --json carries the added entry
    rc, out, err = run("list", "--json")
    entries = json.loads(out)
    assert rc == 0 and len(entries) == 1 and entries[0]["id"] == "proj"
    assert entries[0]["root"] == str(root)

    # show / remove of an unknown id fail with rc=1 and a message on stderr
    rc, out, err = run("show", "ghost")
    assert rc == 1 and "no workspace 'ghost'" in err
    rc, out, err = run("remove", "ghost")
    assert rc == 1 and "no workspace 'ghost'" in err
    assert [w["id"] for w in yaml.safe_load(cfg_path.read_text())["workspaces"]] == ["proj"]

    # and the real remove still works afterwards
    rc, out, err = run("remove", "proj")
    assert rc == 0 and "removed workspace 'proj'" in out
    assert yaml.safe_load(cfg_path.read_text())["workspaces"] == []


# --- runner integration ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_runner_hands_the_workspace_scoped_tools_and_cwd(tmp_path):
    root = tmp_path / "proj"
    cfg = default_config()
    cfg.store_path = ":memory:"
    cfg.sandbox = SandboxConfig(profile="none", timeout_seconds=10)
    cfg.classifier = ClassifierConfig(enabled=False)
    cfg.run.default_interval_seconds = 3600
    for b in cfg.birds:
        b.nudge = {}
    cfg.birds[0].workspace = "proj"
    cfg.workspaces = [WorkspaceConfigModel(id="proj", root=str(root),
                                           tools=["read_file", "write_file"])]
    calls: list[str] = []

    def default(req):
        calls.append(json.dumps([t.name for t in (req.tools or [])]))
        return ModelTurn(text="done")

    r = Roost(cfg, fake=FakeProvider(default=default))
    await r.trigger_bird("wren", reason="command", trigger_text="hello")
    await r.wait_background()
    # the tools offered to the model were the workspace's, not the full set
    names = json.loads(calls[0])
    assert sorted(names) == ["read_file", "write_file"]

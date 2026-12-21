"""Team-builder (setup steward) tests: parsing, validation, save/backup, !setup, CLI."""

from __future__ import annotations

import pytest
import yaml

from roost.auth import Identity
from roost.config import ClassifierConfig, SetupConfig, default_config, load_config
from roost.core import Roost
from roost.models import ModelTurn
from roost.providers import FakeProvider
from roost.setup import (
    SetupManager,
    StewardSession,
    extract_config_block,
    save_config_dict,
    validate_config_dict,
)

DRAFT = {
    "name": "studio",
    "mission": "Build a tiny static site.",
    "default_provider": "local",
    "default_model": "DeepSeek-Flash",
    "providers": {"local": {"kind": "openai", "base_url": "http://127.0.0.1:4000",
                            "api_key_env": "ROOST_API_KEY", "context_size": 32768}},
    "channels": [{"id": "general", "name": "General"}],
    "birds": [
        {"id": "wren", "name": "Wren", "role": "builder", "prompt": "You build things.",
         "channel": "general", "nudge": {"interval": 30}},
        {"id": "magpie", "name": "Magpie", "role": "critic", "prompt": "You critique things.",
         "channel": "general", "thinking": "low"},
    ],
}


def draft_block(d: dict | None = None) -> str:
    return "Here is your config:\n```yaml\n" + yaml.safe_dump(d or DRAFT, sort_keys=False) + "```"


def make_roost(script=None, default=None):
    cfg = default_config()
    cfg.store_path = ":memory:"
    cfg.classifier = ClassifierConfig(enabled=False)
    cfg.setup = SetupConfig(enabled=True)
    cfg.run.default_interval_seconds = 3600
    for b in cfg.birds:
        b.nudge = {}
    fake = FakeProvider(script=script, default=default or (lambda req: ModelTurn(text="ok")))
    return Roost(cfg, fake=fake), fake


def admin():
    return Identity(user_id="op", name="operator", role="admin", source="key", authenticated=True)


# --- parsing ---------------------------------------------------------------------------


def test_extract_config_block_from_fenced_yaml():
    text = "Sure! Some prose.\n```yaml\nname: foo\nbirds: []\n```\nHope that helps."
    assert extract_config_block(text) == {"name": "foo", "birds": []}


def test_extract_config_block_takes_last_complete_block():
    text = "old:\n```yaml\nname: old\n```\nnew:\n```yaml\nname: new\n```"
    assert extract_config_block(text)["name"] == "new"


def test_extract_config_block_ignores_incomplete_and_non_dict():
    assert extract_config_block("no block here") is None
    assert extract_config_block("```yaml\nname: [unclosed\n") is None
    assert extract_config_block("```yaml\n- a\n- b\n```") is None
    # a bare JSON object still works
    assert extract_config_block('result: {"name": "x", "birds": []}') == {"name": "x", "birds": []}


def test_extract_config_block_json_fence():
    text = '```json\n{"name": "jsonroost", "birds": []}\n```'
    assert extract_config_block(text) == {"name": "jsonroost", "birds": []}


# --- validation ------------------------------------------------------------------------


def test_normalize_config_dict_fixes_common_model_slips():
    from roost.setup import normalize_config_dict
    d = {"name": "x", "birds": [{"id": "a", "prompt": "p", "permissions": [], "nudge": [],
                                  "model": ""}],
         "auth": {"os_users": [], "admins": None},
         "providers": {"local": {"kind": "openai", "extra_headers": []}}}
    n = normalize_config_dict(d)
    b = n["birds"][0]
    assert b["permissions"] == {} and b["nudge"] == {} and "model" not in b
    assert n["auth"] == {"os_users": {}, "admins": []}
    assert n["providers"]["local"]["extra_headers"] == {}
    # the input is not mutated
    assert d["birds"][0]["permissions"] == []
    assert validate_config_dict(d) == []


def test_validate_accepts_a_good_draft():
    assert validate_config_dict(DRAFT) == []


def test_validate_with_defaults_config_is_valid():
    from roost.setup import empty_draft
    assert validate_config_dict(empty_draft()) == []


def test_validate_reports_missing_and_bad_fields():
    assert any("mapping" in p for p in validate_config_dict([]))  # type: ignore[arg-type]
    assert any("`name`" in p for p in validate_config_dict({"birds": DRAFT["birds"]}))
    assert any("non-empty" in p for p in validate_config_dict({"name": "x", "birds": []}))
    p = validate_config_dict({"name": "x", "birds": [{"id": "a", "prompt": "p"},
                                                     {"id": "a", "prompt": "p"}]})
    assert any("duplicate bird id `a`" in x for x in p)
    p = validate_config_dict({"name": "x", "birds": [{"id": "a", "prompt": "p", "thinking": "ultra"}]})
    assert any("thinking" in x for x in p)
    p = validate_config_dict({"name": "x", "birds": [{"id": "a"}]})
    assert any("no `prompt`" in x for x in p)
    # a missing `general` channel is fine: config_from_dict adds it
    assert validate_config_dict({"name": "x", "birds": [{"id": "a", "prompt": "p"}],
                                 "channels": [{"id": "ops"}]}) == []
    p = validate_config_dict({"name": "x", "birds": [{"id": "a", "prompt": "p", "channel": "nowhere"}],
                              "channels": [{"id": "general"}]})
    assert any("not declared" in x for x in p)
    # unknown provider prefix in a bird model
    p = validate_config_dict({"name": "x", "providers": {"local": {"kind": "openai"}},
                              "default_provider": "local",
                              "birds": [{"id": "a", "prompt": "p", "model": "cloud/llama3"}]})
    assert any("unknown provider `cloud`" in x for x in p)
    # default provider not declared
    p = validate_config_dict({"name": "x", "providers": {"local": {"kind": "openai"}},
                              "default_provider": "nope",
                              "birds": [{"id": "a", "prompt": "p"}]})
    assert any("default_provider" in x for x in p)
    # invalid schema types (pydantic catches nudge as non-int interval etc.)
    p = validate_config_dict({"name": "x", "birds": [{"id": "a b", "prompt": "p"}]})
    assert any("schema error" in x or "id" in x for x in p)
    # the problem message names the offending field
    p = validate_config_dict({"name": "x", "birds": [{"id": "a", "prompt": "p",
                              "nudge": {"interval": "15m"}}]})
    assert any("nudge.interval" in x for x in p)
    # a missing `general` channel is inserted, so a bird on `roost` is allowed
    assert validate_config_dict({"name": "x", "channels": [{"id": "roost"}],
                                 "birds": [{"id": "a", "prompt": "p", "channel": "roost"}]}) == []


def test_validate_shifts_and_ssh():
    bad = dict(DRAFT, shifts={"enabled": True, "policy": "rotate", "shifts": []})
    assert any("shifts.shifts" in p for p in validate_config_dict(bad))
    bad = dict(DRAFT, shifts={"enabled": True, "policy": "rotate",
                              "shifts": [{"id": "day", "birds": ["ghost"]}]})
    assert any("unknown bird `ghost`" in p for p in validate_config_dict(bad))
    bad = dict(DRAFT, shifts={"enabled": True, "policy": "random",
                              "shifts": [{"id": "day", "birds": ["wren"]}]})
    assert any("shifts.policy" in p for p in validate_config_dict(bad))
    ok = dict(DRAFT, shifts={"enabled": True, "policy": "vote",
                             "shifts": [{"id": "day", "birds": ["wren"]},
                                        {"id": "night", "birds": ["magpie"]}]})
    assert validate_config_dict(ok) == []
    bad = dict(DRAFT, ssh={"enabled": True, "hosts": []})
    assert any("no hosts" in p for p in validate_config_dict(bad))
    bad = dict(DRAFT, ssh={"enabled": True, "hosts": [{"name": "x"}]})
    assert any("`host`" in p for p in validate_config_dict(bad))
    ok = dict(DRAFT, ssh={"enabled": True, "hosts": [{"name": "pi", "host": "192.0.2.2"}]})
    assert validate_config_dict(ok) == []


# --- saving ----------------------------------------------------------------------------


def test_save_round_trips_and_backs_up(tmp_path):
    p = tmp_path / "roost.yaml"
    save_config_dict(DRAFT, p)
    loaded = load_config(p)
    assert loaded.name == "studio" and [b.id for b in loaded.birds] == ["wren", "magpie"]
    # saving again backs up the old one
    d2 = dict(DRAFT, name="studio2")
    save_config_dict(d2, p)
    backups = list(tmp_path.glob("roost.yaml.bak.*"))
    assert len(backups) == 1
    assert yaml.safe_load(backups[0].read_text())["name"] == "studio"
    assert load_config(p).name == "studio2"


def test_save_refuses_when_not_overwriting(tmp_path):
    p = tmp_path / "roost.yaml"
    p.write_text("name: old\n")
    with pytest.raises(FileExistsError):
        save_config_dict(DRAFT, p, overwrite=False)


# --- the steward session ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_steward_send_validates_draft_and_reports_problems():
    replies = [
        ModelTurn(text="What should the roost be called?"),
        ModelTurn(text=draft_block()),
        ModelTurn(text="fixed:\n```yaml\nname: studio\nbirds: []\n```"),
    ]
    r, fake = make_roost(script=replies)
    s = StewardSession(r.router, r.cfg)
    out1 = await s.send("Hello")
    assert "called" in out1 and s.draft is None
    out2 = await s.send("Build a studio, here's my try")
    assert s.draft is not None and "validates" in out2 and "problem" not in out2
    assert fake.calls[-1].system.startswith("You are the setup steward")
    # the history carries the conversation (user + assistant turns)
    roles = [m.role for m in fake.calls[-1].messages]
    assert roles == ["user", "assistant", "user"]


@pytest.mark.asyncio
async def test_steward_flags_invalid_draft_and_fix_loop():
    bad = dict(DRAFT, birds=[{"id": "wren", "prompt": ""}])
    replies = [
        ModelTurn(text=draft_block(bad)),
        ModelTurn(text=draft_block()),
    ]
    r, fake = make_roost(script=replies)
    s = StewardSession(r.router, r.cfg)
    out = await s.send("make it")
    assert "problems" in out and "no `prompt`" in out
    assert validate_config_dict(s.draft)
    out2 = await s.fix()
    assert "validates" in out2 and validate_config_dict(s.draft) == []
    assert "Problems to fix" in fake.calls[-1].messages[-1].text()


# --- !setup command --------------------------------------------------------------------


@pytest.mark.asyncio
async def test_setup_command_interview_save_and_cancel(tmp_path, monkeypatch):
    r, fake = make_roost(default=lambda req: ModelTurn(text="What is the roost for?"))
    r.cfg.setup.output_path = str(tmp_path / "out.yaml")
    # anonymous / member cannot run !setup (operator-level command)
    from roost.auth import ANONYMOUS
    assert "needs the operator" in await r.commands.handle("!setup", identity=ANONYMOUS)
    # start
    rep = await r.commands.handle("!setup", identity=admin())
    assert "Starting a setup interview" in rep and "steward" in rep.lower()
    assert r.setup.active()
    # answer
    rep = await r.commands.handle("!setup a small studio team", identity=admin())
    assert "What is the roost for?" in rep
    # a draft arrives from the steward next; feed one in via the session store
    fake.default = lambda req: ModelTurn(text=draft_block())
    rep = await r.commands.handle("!setup here you go", identity=admin())
    assert "validates" in rep
    show = await r.commands.handle("!setup show", identity=admin())
    assert "studio" in show and "validates" in show
    # save
    rep = await r.commands.handle("!setup save", identity=admin())
    assert "Saved config to" in rep and (tmp_path / "out.yaml").is_file()
    assert not r.setup.active()
    loaded = load_config(tmp_path / "out.yaml")
    assert loaded.name == "studio"
    # after save there is no active interview
    rep = await r.commands.handle("!setup some answer", identity=admin())
    assert "No setup interview is active" in rep
    # start again and cancel
    await r.commands.handle("!setup", identity=admin())
    assert r.setup.active()
    rep = await r.commands.handle("!setup cancel", identity=admin())
    assert "cancelled" in rep and not r.setup.active()


@pytest.mark.asyncio
async def test_setup_save_refuses_invalid_draft(tmp_path):
    bad = dict(DRAFT, birds=[{"id": "wren", "prompt": ""}])
    r, fake = make_roost(default=lambda req: ModelTurn(text=draft_block(bad)))
    r.cfg.setup.output_path = str(tmp_path / "out.yaml")
    await r.commands.handle("!setup", identity=admin())
    await r.commands.handle("!setup go", identity=admin())
    rep = await r.commands.handle("!setup save", identity=admin())
    assert "not saving" in rep and not (tmp_path / "out.yaml").exists()


@pytest.mark.asyncio
async def test_setup_manager_persists_across_sessions():
    r, fake = make_roost(default=lambda req: ModelTurn(text=draft_block()))
    mgr = SetupManager(r.store, r.cfg, r.router)
    out = await mgr.ask("hello")
    assert "validates" in out
    # a brand new manager over the same store restores the interview
    mgr2 = SetupManager(r.store, r.cfg, r.router)
    assert mgr2.active() and mgr2.session().draft == DRAFT
    mgr2.cancel()
    assert not mgr2.active()


def test_cli_setup_interview_with_fake_provider(tmp_path, monkeypatch, capsys):
    """`roost setup` reads stdin answers, gets a valid draft, and writes the file."""
    import io


    cfg = default_config()
    cfg.store_path = str(tmp_path / "roost.db")
    cfg.classifier = ClassifierConfig(enabled=False)
    cfg.setup = SetupConfig(enabled=True)
    answers = iter(["a studio team\n", "y\n"])
    monkeypatch.setattr("sys.stdin", io.StringIO("".join(answers)))
    # make_roost builds a real Router; inject a fake provider instance via Roost patch
    import roost.cli as cli_mod
    monkeypatch.setattr(cli_mod, "make_roost", lambda path: make_roost(
        default=lambda req: ModelTurn(text=draft_block()))[0])
    md = tmp_path / "cfg.yaml"
    rc = cli_mod.main(["--config", str(md), "setup", "--out", str(md)])
    assert rc == 0
    assert md.is_file() and load_config(md).name == "studio"
    out = capsys.readouterr().out
    assert "wrote" in out and "steward:" in out


@pytest.mark.asyncio
async def test_setup_http_endpoints(tmp_path):
    import httpx

    r, fake = make_roost(default=lambda req: ModelTurn(text=draft_block()))
    r.cfg.setup.output_path = str(tmp_path / "http.yaml")
    r.cfg.server.token = "k"
    from roost.api import create_app
    app = create_app(r, manage_lifecycle=False)
    H = {"Authorization": "Bearer k"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://roost",
                                 headers=H) as c:
        st = (await c.get("/api/setup")).json()
        assert st["enabled"] and not st["active"]
        start = (await c.post("/api/setup/start")).json()
        assert start["ok"] and "Starting a setup interview" in start["reply"]
        say = (await c.post("/api/setup/say", json={"text": "make a studio team"})).json()
        assert say["ok"] and "validates" in say["reply"]
        show = (await c.get("/api/setup")).json()
        assert show["active"] and "studio" in show["summary"]
        saved = (await c.post("/api/setup/save", json={})).json()
        assert saved["ok"] and (tmp_path / "http.yaml").is_file()
        assert not (await c.get("/api/setup")).json()["active"]
        # cancel path
        await c.post("/api/setup/start")
        assert (await c.post("/api/setup/cancel")).json()["ok"]
        assert not (await c.get("/api/setup")).json()["active"]
    # anonymous is refused (a fresh roost without a token still gives only the viewer role)
    r2, _ = make_roost()
    from roost.api import create_app as ca
    app2 = ca(r2, manage_lifecycle=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app2), base_url="http://roost") as c3:
        assert (await c3.get("/api/setup")).status_code == 403


def test_normalize_coerces_a_list_of_os_users_into_a_mapping():
    from roost.setup import normalize_config_dict
    for raw, want in (
        (["operator"], {"operator": "member"}),
        (["alice", {"user": "bob", "role": "operator"}], {"alice": "member", "bob": "operator"}),
        ([["carol", "admin"]], {"carol": "admin"}),
    ):
        n = normalize_config_dict({"name": "x", "birds": DRAFT["birds"], "auth": {"os_users": raw}})
        assert n["auth"]["os_users"] == want
        assert validate_config_dict(n) == []


def test_normalize_coerces_list_form_bird_permissions_into_a_mapping():
    """A model may write `permissions: [read, write]` (list of categories); the
    normalizer must turn it into the mapping the schema expects."""
    from roost.setup import normalize_config_dict
    draft = {"name": "Poem Roost", "birds": [
        {"id": "poet", "name": "Wingbeat", "role": "maker", "prompt": "write poems",
         "permissions": ["write", "read"]},
        {"id": "critic", "name": "Quillwing", "role": "critic", "prompt": "critique poems",
         "permissions": ["read"]},
    ]}
    n = normalize_config_dict(draft)
    assert n["birds"][0]["permissions"] == {"write": True, "read": True}
    assert n["birds"][1]["permissions"] == {"read": True}
    assert validate_config_dict(draft) == []


def test_normalize_fixes_default_provider_pointing_at_the_single_provider_kind():
    from roost.setup import normalize_config_dict
    draft = {"name": "Poem Roost", "default_provider": "openai",
             "providers": {"default": {"kind": "openai", "api_key_env": "OPENAI_API_KEY"}},
             "birds": [{"id": "poet", "name": "Wingbeat", "role": "maker", "prompt": "write"}]}
    n = normalize_config_dict(draft)
    assert n["default_provider"] == "default"
    assert validate_config_dict(draft) == []
    # a real mismatch (two providers, unknown default) is still reported
    bad = {"name": "x", "default_provider": "nope",
           "providers": {"a": {"kind": "openai"}, "b": {"kind": "anthropic"}},
           "birds": [{"id": "p", "name": "P", "role": "m", "prompt": "write"}]}
    assert any("default_provider" in p for p in validate_config_dict(bad))


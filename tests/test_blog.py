"""Blog tests: drafting, operator review/annotation, approval + export, generator, prompt nudge."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest
import yaml

from roost.auth import Identity
from roost.config import BlogConfig, ClassifierConfig, default_config
from roost.core import Roost
from roost.models import ModelTurn, ToolCall
from roost.providers import FakeProvider
from roost.tools import ToolContext


def make_roost(blog: BlogConfig | None = None, script=None):
    cfg = default_config()
    cfg.store_path = ":memory:"
    cfg.classifier = ClassifierConfig(enabled=False)
    cfg.blog = blog or BlogConfig(enabled=True, output_dir="/var/tmp/roost-blog-test",
                                   interval_seconds=3600, grace_seconds=0)
    cfg.run.default_interval_seconds = 3600
    for b in cfg.birds:
        b.nudge = {}
    fake = FakeProvider(script=script, default=lambda req: ModelTurn(text="ok"))
    return Roost(cfg, fake=fake), fake


def admin():
    return Identity(user_id="op", name="operator", role="admin", source="key", authenticated=True)


def member():
    return Identity(user_id="2", name="bob", role="member", source="password", authenticated=True)


# --- lifecycle -------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_draft_is_pending_until_operator_approves(tmp_path):
    out = tmp_path / "posts"
    r, _ = make_roost(BlogConfig(enabled=True, output_dir=str(out)))
    ctx = ToolContext(store=r.store, cfg=r.cfg, bird_id="wren", channel="general", roost=r)
    res = await r.tools.execute("blog_draft", {
        "title": "A day at the roost", "body": "We built a thing today."}, ctx)
    assert res.ok and res.data["status"] == "pending"
    eid = res.data["entry_id"]
    e = r.blog.get(eid)
    assert e.author_id == "wren" and e.slug == "a-day-at-the-roost"
    # a system message nudges the operator to review
    assert any(m.author_type == "system" and f"Blog draft #{eid}" in m.text
               for m in r.store.list_messages())
    # not written to disk yet
    assert not (out / "a-day-at-the-roost.md").exists()
    # approve with an annotation
    ok, msg = await r.blog.approve(eid, by="operator", annotation="Edited the title in review.")
    assert ok and "Published blog entry" in msg
    e = r.blog.get(eid)
    assert e.status == "published" and e.annotation == "Edited the title in review."
    md = (out / "a-day-at-the-roost.md").read_text()
    assert md.startswith("---\n")
    fm = yaml.safe_load(md.split("---")[1])
    assert fm["title"] == "A day at the roost" and fm["author"] == "wren"
    assert fm["editor_note"] == "Edited the title in review." and fm["draft"] is False
    assert "# A day at the roost" in md and "Editor's note:** Edited the title" in md
    # re-approving is refused
    ok2, msg2 = await r.blog.approve(eid, by="operator")
    assert not ok2 and "already published" in msg2


@pytest.mark.asyncio
async def test_annotate_before_approve_and_reject(tmp_path):
    out = tmp_path / "posts"
    r, _ = make_roost(BlogConfig(enabled=True, output_dir=str(out)))
    e = r.blog.create_draft("sparrow", "Notes on searching", "Search is fun.")
    # annotate while pending
    e2 = r.blog.annotate(e.id, "Please add sources", by="operator")
    assert e2.annotation == "Please add sources"
    assert r.blog.reject(e.id, by="operator", reason="not enough depth").status == "rejected"
    assert r.blog.reject(e.id, by="operator") is None  # already rejected
    ok, msg = await r.blog.approve(e.id, by="operator")
    assert not ok and "rejected" in msg
    assert not (out / "notes-on-searching.md").exists()
    # annotation is refused after publish
    e3 = r.blog.create_draft("wren", "Second", "body")
    await r.blog.approve(e3.id, by="operator")
    assert r.blog.annotate(e3.id, "too late") is None


def test_slug_collisions_get_a_suffix():
    r, _ = make_roost()
    a = r.blog.create_draft("wren", "Hello World!", "one")
    b = r.blog.create_draft("wren", "Hello World!", "two")
    assert a.slug == "hello-world" and b.slug == "hello-world-2"


# --- the static-site generator ------------------------------------------------------------


@pytest.mark.asyncio
async def test_generator_command_runs_and_failure_keeps_entry_approved(tmp_path):
    out = tmp_path / "posts"
    marker = tmp_path / "generated.txt"
    cfg = BlogConfig(enabled=True, output_dir=str(out),
                     generator_command=f"sh -c 'ls {out} > {marker}; echo git-built'")
    r, _ = make_roost(cfg)
    e = r.blog.create_draft("wren", "Poster", "Body text.")
    ok, msg = await r.blog.approve(e.id, by="operator")
    assert ok and "generator ran successfully" in msg
    assert marker.is_file() and "poster.md" in marker.read_text()
    assert r.blog.get(e.id).status == "published"
    assert "git-built" in (r.blog.get(e.id).generator_output or "")
    # failing generator: entry stays approved (not published), message explains
    cfg2 = BlogConfig(enabled=True, output_dir=str(tmp_path / "posts2"),
                      generator_command="sh -c 'echo boom; exit 3'")
    r2, _ = make_roost(cfg2)
    e2 = r2.blog.create_draft("wren", "Poster2", "Body.")
    ok2, msg2 = await r2.blog.approve(e2.id, by="operator")
    assert not ok2 and "boom" in msg2
    assert r2.blog.get(e2.id).status == "approved"
    assert (tmp_path / "posts2" / "poster2.md").is_file()  # the markdown is still there
    # retry export after fixing the command
    r2.cfg.blog.generator_command = "sh -c 'echo fixed'"
    ok3, _ = await r2.blog.export(e2.id)
    assert ok3 and r2.blog.get(e2.id).status == "published"
    # a missing generator binary is a clean failure
    cfg3 = BlogConfig(enabled=True, output_dir=str(tmp_path / "posts3"),
                      generator_command="definitely-not-a-real-binary-xyz --build")
    r3, _ = make_roost(cfg3)
    e3 = r3.blog.create_draft("wren", "Poster3", "Body.")
    ok4, msg4 = await r3.blog.approve(e3.id, by="operator")
    assert not ok4 and "not found" in msg4


# --- the encouragement / prompt nudge --------------------------------------------------


@pytest.mark.asyncio
async def test_prompt_nudge_appears_only_when_due_and_optional(tmp_path):
    out = tmp_path / "posts"
    r, fake = make_roost(BlogConfig(enabled=True, output_dir=str(out),
                                    interval_seconds=3600, grace_seconds=600))
    # fresh: not due
    assert not r.blog.due()
    assert r.blog.prompt_zone() == ""
    # age the anchor past interval+grace
    old = (datetime.now(UTC) - timedelta(seconds=5000)).isoformat().replace("+00:00", "Z")
    r.store.kv_set("blog:since", old)
    assert r.blog.due()
    zone = r.blog.prompt_zone()
    assert "optional" in zone and "blog_draft" in zone and "operator" in zone
    # it lands in the bird's prompt (and is accounted for in the breakdown)
    r.cfg.run.activation_seconds = 30
    await r.trigger_bird("wren", reason="nudge")
    prompt = fake.calls[-1].messages[0].text()
    assert "blog is due for a new post" in prompt
    # once a bird drafts a post, the nudge goes away again
    r.blog.create_draft("wren", "Fresh post", "Body")
    assert not r.blog.due()
    before = len(fake.calls)
    await r.trigger_bird("sparrow", reason="nudge")
    assert "blog is due for a new post" not in fake.calls[-1].messages[0].text()
    assert before < len(fake.calls)


def test_blog_disabled_has_no_nudge_and_no_tools_effect(tmp_path):
    r, _ = make_roost(BlogConfig(enabled=False))
    r.store.kv_set("blog:since", "2000-01-01T00:00:00Z")
    assert not r.blog.due() and r.blog.prompt_zone() == ""
    assert r.blog.status()["enabled"] is False


@pytest.mark.asyncio
async def test_tool_refuses_when_blog_disabled():
    r, _ = make_roost(BlogConfig(enabled=False))
    ctx = ToolContext(store=r.store, cfg=r.cfg, bird_id="wren", channel="general", roost=r)
    res = await r.tools.execute("blog_draft", {"title": "t", "body": "b"}, ctx)
    assert res.ok and "not enabled" in res.content and res.data["enabled"] is False
    res = await r.tools.execute("blog_list", {}, ctx)
    assert res.ok and "not enabled" in res.content


@pytest.mark.asyncio
async def test_blog_list_tool(tmp_path):
    r, _ = make_roost(BlogConfig(enabled=True, output_dir=str(tmp_path)))
    e = r.blog.create_draft("wren", "One", "body")
    r.blog.annotate(e.id, "needs a source")
    ctx = ToolContext(store=r.store, cfg=r.cfg, bird_id="sparrow", channel="general", roost=r)
    res = await r.tools.execute("blog_list", {}, ctx)
    assert res.ok and "#1 [pending]" in res.content and "needs a source" in res.content


# --- commands + API ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_blog_commands_and_roles(tmp_path):
    out = tmp_path / "posts"
    r, _ = make_roost(BlogConfig(enabled=True, output_dir=str(out)))
    e = r.blog.create_draft("wren", "Command post", "Body here.")
    # member cannot approve / reject / note
    for cmd in (f"!blog approve {e.id}", f"!blog reject {e.id}", f"!blog note {e.id} hi"):
        rep = await r.commands.handle(cmd, identity=member())
        assert "needs the operator" in rep
    rep = await r.commands.handle("!blog", identity=admin())
    assert "1 pending" in rep and f"#{e.id}" in rep
    rep = await r.commands.handle(f"!blog show {e.id}", identity=admin())
    assert "Command post" in rep and "Body here." in rep
    rep = await r.commands.handle(f"!blog note {e.id} Keep it short please", identity=admin())
    assert "Annotated blog entry" in rep
    assert r.blog.get(e.id).annotation == "Keep it short please"
    rep = await r.commands.handle(f"!blog approve {e.id}", identity=admin())
    assert "Published blog entry" in rep
    assert (out / "command-post.md").exists()
    # operator-authored draft
    rep = await r.commands.handle("!blog draft Operator post | Written by the human.", identity=admin())
    assert "Created blog draft" in rep
    eid2 = r.blog.list()[0].id
    assert r.blog.get(eid2).author_id == "operator"
    # reject
    rep = await r.commands.handle(f"!blog reject {eid2} not needed", identity=admin())
    assert "Rejected blog entry" in rep
    # disabled
    r.cfg.blog.enabled = False
    rep = await r.commands.handle("!blog", identity=admin())
    assert "not enabled" in rep


@pytest.mark.asyncio
async def test_blog_http_endpoints(tmp_path):
    out = tmp_path / "posts"
    r, _ = make_roost(BlogConfig(enabled=True, output_dir=str(out)))
    r.cfg.server.token = "k"
    from roost.api import create_app
    app = create_app(r, manage_lifecycle=False)
    H = {"Authorization": "Bearer k"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://roost",
                                 headers=H) as c:
        st = (await c.get("/api/blog")).json()
        assert st["enabled"] and st["counts"]["pending"] == 0
        out1 = (await c.post("/api/blog/draft", json={"title": "API post", "body": "hi"})).json()
        assert out1["ok"] and out1["entry"]["status"] == "pending"
        eid = out1["entry"]["id"]
        note = (await c.post(f"/api/blog/note/{eid}", json={"text": "note from api"})).json()
        assert note["entry"]["annotation"] == "note from api"
        appr = (await c.post(f"/api/blog/approve/{eid}", json={"annotation": "final"})).json()
        assert appr["ok"] and appr["entry"]["status"] == "published"
        assert (out / "api-post.md").is_file()
        entries = (await c.get("/api/blog/entries")).json()["entries"]
        assert entries[0]["id"] == eid
        assert (await c.post("/api/blog/reject/999")).status_code == 404
        assert (await c.post("/api/blog/note/999", json={"text": "x"})).status_code == 404


# --- from the model's side ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_bird_drafts_via_tool_call_in_runner(tmp_path):
    r, fake = make_roost(BlogConfig(enabled=True, output_dir=str(tmp_path)), script=[
        ModelTurn(tool_calls=[ToolCall(id="b1", name="blog_draft",
                                       arguments={"title": "From the runner",
                                                  "body": "A post written by a bird."})],
                  stop_reason="tool_use"),
        ModelTurn(text="Drafted a post for review."),
    ])
    await r.trigger_bird("wren", reason="nudge")
    entries = r.blog.list()
    assert len(entries) == 1 and entries[0].author_id == "wren"
    assert entries[0].status == "pending"

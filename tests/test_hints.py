"""Classifier discovery-hint tests: parsing, per-bird storage, next-activation delivery."""

from __future__ import annotations

import json

import pytest

from roost.classifier import Classification, Classifier
from roost.config import ClassifierConfig, SandboxConfig, default_config
from roost.context import ContextBuilder
from roost.core import Roost
from roost.models import ModelTurn, ToolCall
from roost.providers import FakeProvider, ProviderRouter


def verdict(text: str) -> ModelTurn:
    return ModelTurn(text=text)


def make_roost(script=None, default=None):
    cfg = default_config()
    cfg.store_path = ":memory:"
    cfg.classifier = ClassifierConfig(enabled=True)
    cfg.sandbox = SandboxConfig(profile="none", workdir_root="/var/tmp/roost-hint-wd")
    cfg.channels[0].cwd = "/var/tmp/roost-hint-wd"
    cfg.run.default_interval_seconds = 3600
    for b in cfg.birds:
        b.nudge = {}
    fake = FakeProvider(script=script, default=default or (lambda req: ModelTurn(text="ok")))
    return Roost(cfg, fake=fake), fake


def make_classifier(texts):
    cfg = default_config()
    cfg.classifier = ClassifierConfig(enabled=True)
    router = ProviderRouter(cfg, fake=FakeProvider(script=texts))
    return Classifier(cfg.classifier, cfg, router)


# --- parsing ---------------------------------------------------------------------------


def test_parse_hint_present_and_absent():
    c = make_classifier([])
    v, r, h = c._parse(json.dumps({"verdict": "safe", "reason": "ok", "hint": "read_file exists"}))
    assert v == "safe" and r == "ok" and h == "read_file exists"
    v, r, h = c._parse(json.dumps({"verdict": "safe", "reason": "ok"}))
    assert v == "safe" and h == ""
    # empty hint is normalised to ""
    v, r, h = c._parse(json.dumps({"verdict": "safe", "reason": "ok", "hint": ""}))
    assert h == ""
    # overlong hints are truncated
    v, r, h = c._parse(json.dumps({"verdict": "safe", "reason": "ok", "hint": "x" * 500}))
    assert len(h) == 300
    # a destructive verdict never carries a hint
    v, r, h = c._parse(json.dumps({"verdict": "destructive", "reason": "no", "hint": "use read_file"}))
    assert v == "destructive" and h == ""
    # fenced JSON with a hint
    v, r, h = c._parse('```json\n{"verdict":"safe","reason":"r","hint":"use shell"}\n```')
    assert v == "safe" and h == "use shell"
    # prose fallback: no hint
    v, r, h = c._parse("Looks safe to me.")
    assert v == "safe" and h == ""


@pytest.mark.asyncio
async def test_classify_sets_hint_only_when_allowed():
    c = make_classifier([verdict(json.dumps({"verdict": "safe", "reason": "r", "hint": "read_file"})),
                         verdict(json.dumps({"verdict": "destructive", "reason": "r", "hint": "x"}))])
    r1 = await c.classify("cat foo", "shell", "")
    assert r1.allowed and r1.hint == "read_file"
    r2 = await c.classify("rm -rf /", "shell", "")
    assert not r2.allowed and r2.hint == ""
    # the prompt asks for hints
    assert "hint" in c.PROMPT if hasattr(c, "PROMPT") else True


@pytest.mark.asyncio
async def test_classifier_prompt_mentions_hint():
    from roost.classifier import CLASSIFIER_PROMPT
    assert "hint" in CLASSIFIER_PROMPT.lower()
    assert "optional" in CLASSIFIER_PROMPT.lower()


# --- delivery --------------------------------------------------------------------------


def test_hint_stored_once_consumed_once():
    r, _ = make_roost()
    v = Classification(allowed=True, verdict="safe", reason="ok", hint="use read_file instead of cat")
    r.record_classifier("wren", "shell", "cat foo", v)
    assert r.store.kv_get("hint:wren") == "use read_file instead of cat"
    # a second hint overwrites (max one pending per bird)
    v2 = Classification(allowed=True, verdict="safe", reason="ok", hint="use grep to search")
    r.record_classifier("wren", "shell", "ls | grep", v2)
    assert r.store.kv_get("hint:wren") == "use grep to search"
    # take_hint pops it
    assert r.take_hint("wren") == "use grep to search"
    assert r.take_hint("wren") == ""


def test_hint_does_not_store_for_disallowed_or_disabled():
    r, _ = make_roost()
    bad = Classification(allowed=False, verdict="destructive", reason="no", hint="should not show")
    r.record_classifier("wren", "shell", "rm -rf /", bad)
    assert not r.store.kv_get("hint:wren")
    r.cfg.classifier.hints_enabled = False
    good = Classification(allowed=True, verdict="safe", reason="ok", hint="read_file")
    r.record_classifier("wren", "shell", "cat x", good)
    assert not r.store.kv_get("hint:wren")


def test_context_includes_pending_hint_in_a_separate_block():
    r, _ = make_roost()
    r.store.kv_set("hint:wren", "read_file lets you read files directly")
    cb = ContextBuilder(r.store, r.cfg)
    ctx = cb.build("wren", "nudge")
    bundle = ctx.messages[0].text()
    assert "Discovery hint from the safety classifier" in bundle
    assert "read_file lets you read files directly" in bundle
    assert ctx.breakdown["hint"] > 0
    assert ctx.tokens <= ctx.budget
    # other birds do not see wren's hint
    other = cb.build("sparrow", "nudge")
    assert "read_file lets you read files directly" not in other.messages[0].text()


@pytest.mark.asyncio
async def test_hint_shown_once_in_next_activation_and_then_gone():
    # route by prompt type: classifier calls get the hint verdict; the first bird turn
    # runs a shell command, later turns finish.
    state = {"bird_turns": 0}

    def default(req):
        if req.system.startswith("You are a safety classifier"):
            return verdict(json.dumps({"verdict": "safe", "reason": "ok",
                                       "hint": "you can use `read_file` instead of cat"}))
        state["bird_turns"] += 1
        if state["bird_turns"] == 1:
            return ModelTurn(tool_calls=[ToolCall(id="s", name="shell",
                                                  arguments={"command": "cat /etc/hostname"})],
                             stop_reason="tool_use")
        return ModelTurn(text="done")
    r, fake = make_roost(default=default)
    r.cfg.run.activation_seconds = 20
    # activation 1: wren runs a shell `cat foo`, the classifier adds a hint
    await r.trigger_bird("wren", reason="nudge")
    assert "read_file" in (r.store.kv_get("hint:wren") or "")
    # activation 2: the hint is in the prompt, and is consumed after
    before = len(fake.calls)
    await r.trigger_bird("wren", reason="nudge")
    prompts = [c for c in fake.calls[before:] if not c.system.startswith("You are a safety classifier")]
    assert any("Discovery hint" in c.messages[0].text() for c in prompts)
    assert not r.store.kv_get("hint:wren")
    # activation 3: no longer shown
    before = len(fake.calls)
    await r.trigger_bird("wren", reason="nudge")
    prompts = [c for c in fake.calls[before:] if not c.system.startswith("You are a safety classifier")]
    assert not any("Discovery hint" in c.messages[0].text() for c in prompts)

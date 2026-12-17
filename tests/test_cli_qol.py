"""Sprint 3 CLI QOL tests: setup --check, doctor, status polish, REPL slash commands."""

from __future__ import annotations

import io
import json
import sys

import pytest
import yaml

from roost.cli import _repl_local, main
from roost.config import ClassifierConfig, default_config
from roost.core import Roost
from roost.models import ModelTurn, Task
from roost.providers import FakeProvider
from roost.repl_remote import (
    REPL_HELP,
    format_status_text,
    format_tasks_text,
    parse_slash,
    render_table,
    repl_remote,
    short_ts,
    truncate,
)
from roost.store import Store


def _config_yaml(tmp_path, *, extra: dict | None = None) -> dict:
    data = {
        "name": "studio",
        "mission": "Build small things.",
        "providers": {"local": {"kind": "openai", "base_url": "http://127.0.0.1:4000",
                                "context_size": 32768}},
        "default_provider": "local",
        "default_model": "DeepSeek-Flash",
        "channels": [{"id": "general", "name": "General"}],
        "birds": [{"id": "wren", "name": "Wren", "role": "builder",
                   "prompt": "You build things.", "channel": "general"}],
        "store_path": str(tmp_path / "roost.db"),
        "sandbox": {"profile": "none", "workdir_root": str(tmp_path / "sandbox")},
        "classifier": {"enabled": False},
        "run": {"mode": "timer", "default_interval_seconds": 3600},
    }
    if extra:
        data.update(extra)
    return data


def _write_cfg(tmp_path, **kw):
    cfg = tmp_path / "roost.yaml"
    cfg.write_text(yaml.safe_dump(_config_yaml(tmp_path, **kw), sort_keys=False))
    return cfg


# --- 1. `roost setup --check` ----------------------------------------------------------


def test_setup_check_valid_config(tmp_path, capsys):
    cfg = _write_cfg(tmp_path)
    # a missing --config must not block --check
    rc = main(["--config", str(tmp_path / "nope.yaml"), "setup", "--check", str(cfg)])
    assert rc == 0
    out = capsys.readouterr().out
    assert out.startswith(f"OK: {cfg} is a valid roost config")
    assert "(1 birds, 1 channels)" in out


def test_setup_check_missing_file(tmp_path, capsys):
    rc = main(["setup", "--check", str(tmp_path / "missing.yaml")])
    assert rc == 1
    assert "does not exist" in capsys.readouterr().out


def test_setup_check_yaml_parse_error(tmp_path, capsys):
    bad = tmp_path / "bad.yaml"
    bad.write_text("name: [unclosed\n")
    rc = main(["setup", "--check", str(bad)])
    assert rc == 1
    assert "could not read YAML" in capsys.readouterr().out


def test_setup_check_non_mapping(tmp_path, capsys):
    bad = tmp_path / "list.yaml"
    bad.write_text("- a\n- b\n")
    rc = main(["setup", "--check", str(bad)])
    assert rc == 1
    out = capsys.readouterr().out
    assert "YAML mapping" in out and "list" in out


def test_setup_check_semantic_problems(tmp_path, capsys):
    bad = tmp_path / "bad.yaml"
    bad.write_text(yaml.safe_dump({"name": "", "birds": []}))
    rc = main(["setup", "--check", str(bad)])
    assert rc == 1
    out = capsys.readouterr().out
    assert "problem(s):" in out
    assert "`name` is required" in out
    assert "`birds` must be a non-empty list" in out


def test_setup_check_pydantic_error(tmp_path, capsys):
    cfg = _write_cfg(tmp_path)
    data = yaml.safe_load(cfg.read_text())
    data["birds"][0]["id"] = "bad id!"  # passes the dict check, fails the pydantic validator
    cfg.write_text(yaml.safe_dump(data))
    rc = main(["setup", "--check", str(cfg)])
    assert rc == 1
    out = capsys.readouterr().out
    assert "problem(s):" in out and "birds" in out


# --- 2. `roost doctor` -----------------------------------------------------------------


def test_doctor_json_has_new_fields_and_no_secret(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    cfg = _write_cfg(tmp_path, extra={"server": {"token": "super-secret-token"}})
    rc = main(["--config", str(cfg), "doctor", "--json"])
    assert rc == 0
    raw = capsys.readouterr().out
    assert "super-secret-token" not in raw
    out = json.loads(raw)
    from roost import __version__
    assert out["version"] == __version__
    assert out["python"] == sys.version.split()[0]
    for key in ("config_path", "store_path", "default_model", "default_provider",
                "provider_base_url", "context_size", "prompt_budget_tokens",
                "sandbox_profile", "sandbox_effective_profile", "tools", "service", "birds"):
        assert key in out
    assert {k: out["store"][k] for k in ("path", "exists", "writable", "size_bytes")} == {
        "path": str(tmp_path / "roost.db"), "exists": False,
        "writable": True, "size_bytes": 0}
    assert out["auth"] == {"operator_key_configured": True}
    assert out["providers"] == {"local": "http://127.0.0.1:4000"}


def test_doctor_json_store_exists_and_no_key(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("ROOST_TOKEN", raising=False)
    cfg = _write_cfg(tmp_path)
    store = tmp_path / "roost.db"
    store.write_bytes(b"x" * 123)
    rc = main(["--config", str(cfg), "doctor", "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["store"]["exists"] is True
    assert out["store"]["size_bytes"] == 123
    assert out["auth"] == {"operator_key_configured": False}


def test_doctor_human_output(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    cfg = _write_cfg(tmp_path)
    rc = main(["--config", str(cfg), "doctor"])
    assert rc == 0
    out = capsys.readouterr().out
    for heading in ("Config", "Providers", "Sandbox", "Tools", "Service", "Birds"):
        assert heading in out
    assert "local: http://127.0.0.1:4000" in out
    assert "wren" in out
    assert "ok" in out or "missing" in out
    # human mode is not JSON
    with pytest.raises(json.JSONDecodeError):
        json.loads(out)


# --- 3. `roost status` -----------------------------------------------------------------


def test_status_human_table_and_sections(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    cfg = _write_cfg(tmp_path)
    rc = main(["--config", str(cfg), "status"])
    assert rc == 0
    capsys.readouterr()
    # decorate the bird and add a task, then re-read the same store
    store = Store(str(tmp_path / "roost.db"))
    store.update_bird_state("wren", state="idle", paused=True, turn_count=7,
                            degeneracy_score=0.25, intent="x" * 150,
                            last_active_at="2026-11-16T12:34:56Z")
    store.add_task(Task(title="Ship it", status="todo", priority=1, assignee="wren"))
    store.add_task(Task(title="Done thing", status="done"))
    store.close()
    rc = main(["--config", str(cfg), "status"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "NAME" in out and "HEALTH" in out and "LAST ACTIVE" in out
    assert "Wren" in out and "builder" in out and "DeepSeek-Flash" in out
    assert "(paused)" in out
    assert "2026-11-16 12:34:56" in out
    assert "0.25" in out
    assert ("x" * 97 + "...") in out and "x" * 98 not in out
    assert "tasks: 1 open / 2 total" in out
    assert "shifts: disabled" in out
    assert "ssh:" in out and "0 pending" in out
    assert "blog:" in out


def test_status_json_unchanged_keys(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    cfg = _write_cfg(tmp_path)
    rc = main(["--config", str(cfg), "status", "--json"])
    assert rc == 0
    info = json.loads(capsys.readouterr().out)
    assert info["name"] == "studio"
    assert [b["id"] for b in info["birds"]] == ["wren"]
    assert "counts" in info and "shifts" in info


def test_format_status_tolerates_missing_keys():
    out = format_status_text({"name": "x"})
    assert "Roost 'x'" in out
    assert "(no birds)" in out


# --- 4. REPL slash commands: pure helpers ----------------------------------------------


def test_pure_helpers():
    assert truncate("abcdef", 5) == "ab..."
    assert truncate("abc", 5) == "abc"
    assert truncate(None, 5) == ""
    assert short_ts("2026-11-16T12:34:56Z") == "2026-11-16 12:34:56"
    assert short_ts(None) == ""
    assert parse_slash("/channel work") == ("channel", "work")
    assert parse_slash("/help") == ("help", "")
    assert parse_slash("hello world") is None
    assert parse_slash("/") is None
    table = render_table(["A", "BBBB"], [["x", "y"], ["longer", "z"]])
    lines = table.splitlines()
    assert lines[0].split() == ["A", "BBBB"]
    assert lines[2].startswith("longer")
    tasks = format_tasks_text([{"id": 3, "status": "todo", "priority": 1,
                                "assignee": "wren", "title": "Ship it"}])
    assert "3" in tasks and "todo" in tasks and "p1" in tasks and "wren" in tasks
    assert format_tasks_text([]) == "no tasks"
    status = format_status_text({"name": "r", "mode": "timer", "paused_all": True,
                                 "running": False,
                                 "birds": [{"id": "wren", "name": "Wren", "role": "builder",
                                            "model": "m", "state": "idle", "paused": True}]})
    assert "paused=True" in status and "running=False" in status
    assert "Wren [wren]" in status and "(paused)" in status
    assert "/pause" in REPL_HELP and "/channel" in REPL_HELP


# --- 4. REPL slash commands: local -----------------------------------------------------


def _local_roost(tmp_path) -> Roost:
    cfg = default_config()
    cfg.store_path = str(tmp_path / "roost.db")
    cfg.classifier = ClassifierConfig(enabled=False)
    cfg.sandbox.workdir_root = str(tmp_path / "sandbox")
    for b in cfg.birds:
        b.nudge = {}
    roost = Roost(cfg, fake=FakeProvider(default=lambda req: ModelTurn(text="hi")))
    return roost


@pytest.mark.asyncio
async def test_local_repl_slash_commands(tmp_path, monkeypatch, capsys):
    roost = _local_roost(tmp_path)
    monkeypatch.setattr(roost.scheduler, "due", lambda *a, **k: [])
    await roost.add_task("Local task", priority=1, assignee="wren")
    script = "\n".join(["/help", "/tasks", "/pause", "/status", "/resume",
                        "/channel work", "/bogus", "/quit"]) + "\n"
    monkeypatch.setattr("sys.stdin", io.StringIO(script))
    rc = await _repl_local(roost, "general", poll_interval=0.01)
    assert rc == 0
    out = capsys.readouterr().out
    assert "REPL commands:" in out and "/channel <name>" in out
    assert "Local task" in out and "wren" in out
    assert "paused all birds" in out and "resumed all birds" in out
    assert "paused=True" in out
    assert roost.is_paused_all() is False
    assert "channel: work" in out
    assert "unknown command /bogus" in out


# --- 4. REPL slash commands: remote ----------------------------------------------------


class _Resp:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload if payload is not None else {}
        self.text = text or json.dumps(self._payload)

    def json(self):
        return self._payload


class _FakeClient:
    """Minimal stand-in for httpx.AsyncClient recording every request."""

    def __init__(self, calls, responses, on_get=None):
        self.calls = calls
        self.responses = responses
        self.on_get = on_get

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def get(self, url, **kw):
        self.calls.append(("GET", url, kw.get("params")))
        if self.on_get is not None:
            self.on_get(url, kw.get("params") or {})
        return self.responses.get(url, _Resp(payload={"messages": []}))

    async def post(self, url, **kw):
        self.calls.append(("POST", url, kw.get("json")))
        return self.responses.get(url, _Resp(payload={"ok": True}))


class _WaitBeforeLastLine:
    """stdin stand-in: yields each line, but waits for `event` before returning the last one."""

    def __init__(self, lines, event, timeout=2.0):
        self._lines = list(lines)
        self._event = event
        self._timeout = timeout

    def readline(self):
        line = self._lines.pop(0) if self._lines else ""
        if not self._lines:
            self._event.wait(self._timeout)
        return line


@pytest.mark.asyncio
async def test_remote_repl_slash_commands(tmp_path, monkeypatch, capsys):
    import threading
    calls: list = []
    saw_work_poll = threading.Event()

    def on_get(url, params):
        if url.endswith("/api/messages") and params.get("channel") == "work":
            saw_work_poll.set()
    responses = {
        "http://x/api/roost": _Resp(payload={
            "name": "studio", "mode": "timer", "paused_all": False, "running": True,
            "birds": [{"id": "wren", "name": "Wren", "role": "builder", "model": "m",
                       "state": "idle", "paused": False}]}),
        "http://x/api/tasks": _Resp(payload={"tasks": [
            {"id": 1, "status": "todo", "priority": 2, "assignee": "wren", "title": "Remote"}]}),
        "http://x/api/resume": _Resp(status_code=403, text="forbidden"),
        "http://x/api/messages": _Resp(status_code=500, text="boom"),
    }
    monkeypatch.setattr("roost.repl_remote.httpx.AsyncClient",
                        lambda *a, **k: _FakeClient(calls, responses, on_get=on_get))
    lines = ["/help", "/status", "/tasks", "/pause", "/resume",
             "/channel work", "hello there", "/channel", "/nope", "/quit"]
    monkeypatch.setattr("sys.stdin",
                        _WaitBeforeLastLine([x + "\n" for x in lines], saw_work_poll))
    rc = await repl_remote("http://x/", None, "general", poll_interval=0.01)
    assert rc == 0
    out = capsys.readouterr().out
    assert "REPL commands:" in out
    assert "Roost 'studio'" in out and "Wren [wren]" in out
    assert "Remote" in out and "wren" in out
    assert "paused all birds" in out
    # non-2xx responses produce a clear error message
    assert "[error 403] forbidden" in out
    assert "error 500" in out and "boom" in out
    assert "channel: work" in out
    assert "unknown command /nope" in out
    posts = [(url, body) for method, url, body in calls if method == "POST"]
    assert ("http://x/api/pause", None) in posts
    assert ("http://x/api/resume", None) in posts
    assert ("http://x/api/messages", {"text": "hello there", "channel": "work"}) in posts
    gets = [params for method, url, params in calls if method == "GET" and url.endswith("/api/messages")]
    assert any(p and p.get("channel") == "general" for p in gets)
    assert saw_work_poll.is_set()

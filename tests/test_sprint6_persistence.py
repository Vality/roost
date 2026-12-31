"""Sprint 6 (v0.8.0) persistence & ops plumbing tests: schema migrations, usage
accounting, backup/restore/checkpoint, and the backup/restore/maintenance CLI."""

from __future__ import annotations

import io
import json
import re
import sqlite3

import pytest
import yaml

from roost.cli import main
from roost.models import Memory, Message, Task
from roost.store import SCHEMA_VERSION, Store

# --- 1. schema migrations / upgrade path ------------------------------------------------


def _old_store(path) -> None:
    """Build a hand-made "0.1.x" database: old birds, messages, tasks; no kv/usage."""
    conn = sqlite3.connect(path)
    conn.executescript("""
    CREATE TABLE birds (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        role TEXT NOT NULL DEFAULT '',
        prompt TEXT NOT NULL DEFAULT '',
        model TEXT,
        thinking TEXT NOT NULL DEFAULT 'off',
        cwd TEXT,
        channel TEXT NOT NULL DEFAULT 'general');
    INSERT INTO birds(id, name, role, prompt) VALUES('wren', 'Wren', 'builder', 'you build');

    CREATE TABLE messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts TEXT NOT NULL,
        channel TEXT NOT NULL DEFAULT 'general',
        author_type TEXT NOT NULL DEFAULT 'system',
        author_id TEXT NOT NULL DEFAULT 'system',
        author_name TEXT NOT NULL DEFAULT 'system',
        text TEXT NOT NULL DEFAULT '');
    INSERT INTO messages(ts, channel, author_type, author_id, author_name, text)
        VALUES('2026-01-01T00:00:00Z', 'general', 'human', 'operator', 'operator', 'old message');

    CREATE TABLE tasks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'todo', priority INTEGER NOT NULL DEFAULT 2,
        channel TEXT NOT NULL DEFAULT 'general', assignee TEXT,
        created_by TEXT NOT NULL DEFAULT 'operator', created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL, done_at TEXT);
    INSERT INTO tasks(title, status, created_at, updated_at)
        VALUES('legacy task', 'todo', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z');
    """)
    conn.commit()
    conn.close()


def test_fresh_store_schema_version_and_no_migrations():
    s = Store(":memory:")
    try:
        assert SCHEMA_VERSION == 4
        assert s.schema_version() == SCHEMA_VERSION
        assert s.migrated_columns == []
        # the kv entry backing schema_version is written on init
        assert s.kv_get("schema_version") == str(SCHEMA_VERSION)
    finally:
        s.close()


def test_migrates_old_0_1_x_database_additively(tmp_path):
    path = tmp_path / "old.db"
    _old_store(path)
    s = Store(path)
    try:
        # every modern birds column was added
        bird_cols = {r["name"] for r in s._query("PRAGMA table_info(birds)")}
        assert {"enabled", "paused", "state", "intent", "last_active_at", "turn_count",
                "error_count", "degeneracy_score", "config_json", "created_at"} <= bird_cols
        # old messages got the newer columns too
        msg_cols = {r["name"] for r in s._query("PRAGMA table_info(messages)")}
        assert {"content_json", "mentions", "trigger", "meta_json"} <= msg_cols
        # tasks got due_at/labels; kv + usage tables exist
        task_cols = {r["name"] for r in s._query("PRAGMA table_info(tasks)")}
        assert {"due_at", "labels"} <= task_cols
        tables = {r["name"] for r in s._query(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"kv", "usage", "memories", "notes", "events"} <= tables

        # rows are preserved with sensible defaults for the new columns
        bird = s.get_bird_row("wren")
        assert bird and bird["name"] == "Wren" and bird["enabled"] == 1 and bird["paused"] == 0
        assert bird["state"] == "idle"
        msgs = s.list_messages()
        assert [m.text for m in msgs] == ["old message"]
        tasks = s.list_tasks()
        assert len(tasks) == 1 and tasks[0].title == "legacy task"
        assert tasks[0].due_at is None and tasks[0].labels == []

        # migrated_columns names what was added
        assert "birds.enabled" in s.migrated_columns
        assert "birds.paused" in s.migrated_columns
        assert "birds.created_at" in s.migrated_columns
        assert "tasks.due_at" in s.migrated_columns and "tasks.labels" in s.migrated_columns
        assert "messages.mentions" in s.migrated_columns
        assert s.schema_version() == SCHEMA_VERSION

        # the upgraded store is fully usable, including the new usage table
        s.add_usage("wren", "m", prompt_tokens=10)
        s.update_bird_state("wren", paused=True, turn_count=3)
        assert s.get_bird_state("wren").paused is True
        s.update_task(tasks[0].id, due_at="2027-01-01T00:00:00Z", labels=["legacy"])
        assert s.get_task(tasks[0].id).labels == ["legacy"]
        s.add_message(Message(channel="general", text="new message", mentions=["wren"]))
        assert s.count_messages() == 2
    finally:
        s.close()

    # re-opening the upgraded store is a no-op
    s2 = Store(path)
    try:
        assert s2.migrated_columns == []
        assert s2.schema_version() == SCHEMA_VERSION
        assert s2.count_messages() == 2
    finally:
        s2.close()


def test_migrate_handles_missing_kv_table(tmp_path):
    path = tmp_path / "nokv.db"
    conn = sqlite3.connect(path)
    conn.executescript("CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT,"
                       " ts TEXT NOT NULL, text TEXT NOT NULL DEFAULT '');")
    conn.commit()
    conn.close()
    s = Store(path)
    try:
        assert s.kv_get("schema_version") == str(SCHEMA_VERSION)
        s.kv_set("k", "v")
        assert s.kv_get("k") == "v"
    finally:
        s.close()


# --- 2. usage table ----------------------------------------------------------------------


def test_usage_add_and_summary_aggregates():
    s = Store(":memory:")
    try:
        rid = s.add_usage("wren", "DeepSeek-Flash", prompt_tokens=1000,
                          completion_tokens=200, cached_tokens=600, duration_ms=1200,
                          outcome="done", trigger="nudge")
        assert isinstance(rid, int) and rid > 0
        s.add_usage("wren", "DeepSeek-Flash", prompt_tokens=500, completion_tokens=100,
                    cached_tokens=0, duration_ms=800, outcome="yielded", trigger="nudge")
        s.add_usage("sparrow", "other-model", prompt_tokens=300, completion_tokens=50,
                    cached_tokens=100, duration_ms=400, outcome="done", trigger="mentioned")

        u = s.usage_summary()
        assert u["since"] is None
        t = u["totals"]
        assert t["calls"] == 3 and t["prompt_tokens"] == 1800
        assert t["completion_tokens"] == 350 and t["cached_tokens"] == 700
        assert t["duration_ms"] == 2400
        assert t["cache_hit_ratio"] == round(700 / 1800, 4)

        assert list(u["by_bird"]) == sorted(u["by_bird"]) == ["sparrow", "wren"]
        assert u["by_bird"]["wren"]["calls"] == 2
        assert u["by_bird"]["wren"]["prompt_tokens"] == 1500
        assert u["by_bird"]["wren"]["cache_hit_ratio"] == round(600 / 1500, 4)
        assert set(u["by_bird"]["sparrow"]) == {"calls", "prompt_tokens", "completion_tokens",
                                                "cached_tokens", "duration_ms", "cache_hit_ratio"}
        assert list(u["by_model"]) == ["DeepSeek-Flash", "other-model"]
        assert u["by_model"]["other-model"]["prompt_tokens"] == 300
        assert u["by_outcome"] == {"done": 2, "yielded": 1}
    finally:
        s.close()


def test_usage_summary_since_filter_and_empty_store():
    s = Store(":memory:")
    try:
        empty = s.usage_summary()
        assert empty["totals"] == {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0,
                                   "cached_tokens": 0, "duration_ms": 0, "cache_hit_ratio": 0.0}
        assert empty["by_bird"] == {} and empty["by_model"] == {} and empty["by_outcome"] == {}
        assert s.usage_summary(since="2999-01-01T00:00:00Z")["totals"]["calls"] == 0

        s.add_usage("wren", "m1", prompt_tokens=100, outcome="done")
        s._exec("UPDATE usage SET ts=? WHERE id=1", ("2026-01-01T00:00:00Z",))
        s.add_usage("wren", "m1", prompt_tokens=50, outcome="done")
        s._exec("UPDATE usage SET ts=? WHERE id=2", ("2026-06-01T00:00:00Z",))
        all_u = s.usage_summary()
        assert all_u["totals"]["calls"] == 2
        since = s.usage_summary(since="2026-03-01T00:00:00Z")
        assert since["since"] == "2026-03-01T00:00:00Z"
        assert since["totals"]["calls"] == 1 and since["totals"]["prompt_tokens"] == 50
        assert since["by_bird"]["wren"]["calls"] == 1
        assert since["by_outcome"] == {"done": 1}
    finally:
        s.close()


def test_usage_null_bird_and_model_become_unknown():
    s = Store(":memory:")
    try:
        s.add_usage(None, None, prompt_tokens=10, outcome="")
        u = s.usage_summary()
        assert u["by_bird"] == {"unknown": {"calls": 1, "prompt_tokens": 10,
                                            "completion_tokens": 0, "cached_tokens": 0,
                                            "duration_ms": 0, "cache_hit_ratio": 0.0}}
        assert "unknown" in u["by_model"]
        assert u["by_outcome"] == {"": 1}
    finally:
        s.close()


def test_usage_recent_newest_first_and_limit():
    s = Store(":memory:")
    try:
        for i in range(3):
            s.add_usage("wren", "m", prompt_tokens=i + 1)
        recent = s.usage_recent(limit=2)
        assert len(recent) == 2
        assert [r["prompt_tokens"] for r in recent] == [3, 2]
        assert isinstance(recent[0], dict) and recent[0]["bird_id"] == "wren"
        assert len(s.usage_recent()) == 3
    finally:
        s.close()


# --- 3. backup / restore / checkpoint ----------------------------------------------------


def _seed(s: Store) -> None:
    s.add_message(Message(channel="general", text="hello backup"))
    s.add_task(Task(title="ship v0.8"))
    s.add_memory(Memory(text="remember this"))


def test_backup_roundtrip_restore_reverts_file_store(tmp_path):
    path = tmp_path / "roost.db"
    s = Store(path)
    try:
        _seed(s)
        dest = s.backup(tmp_path / "out" / "snap.db")
        assert dest == tmp_path / "out" / "snap.db" and dest.is_file()
        # the backup is a valid standalone store with the data
        b = Store(dest)
        try:
            assert [m.text for m in b.list_messages()] == ["hello backup"]
            assert [t.title for t in b.list_tasks()] == ["ship v0.8"]
            assert [m.text for m in b.list_memories()] == ["remember this"]
            assert b.schema_version() == SCHEMA_VERSION
        finally:
            b.close()
        # mutate the live store, then restore -> back to the snapshot
        s.add_message(Message(channel="general", text="after backup"))
        s.add_task(Task(title="later task"))
        s.delete_task(1)
        assert s.count_messages() == 2 and len(s.list_tasks()) == 1
        s.restore(dest)
        assert [m.text for m in s.list_messages()] == ["hello backup"]
        assert [t.title for t in s.list_tasks()] == ["ship v0.8"]
        assert [m.text for m in s.list_memories()] == ["remember this"]
        # the connection stays usable after restore (new ids continue cleanly)
        s.add_message(Message(channel="general", text="post-restore"))
        assert s.count_messages() == 2
    finally:
        s.close()


def test_backup_overwrites_existing_dest_and_works_from_memory(tmp_path):
    mem = Store(":memory:")
    try:
        _seed(mem)
        dest = tmp_path / "mem-backup.db"
        dest.write_bytes(b"stale junk")
        out = mem.backup(dest)
        assert out == dest
        b = Store(dest)
        try:
            assert b.count_messages() == 1 and b.get_message(1).text == "hello backup"
        finally:
            b.close()
    finally:
        mem.close()


def test_restore_into_in_memory_store(tmp_path):
    src = Store(tmp_path / "src.db")
    try:
        _seed(src)
        snap = src.backup(tmp_path / "snap.db")
    finally:
        src.close()
    mem = Store(":memory:")
    try:
        mem.add_message(Message(channel="general", text="to be replaced"))
        mem.restore(snap)
        assert [m.text for m in mem.list_messages()] == ["hello backup"]
        assert len(mem.list_tasks()) == 1
        mem.add_message(Message(channel="general", text="still writable"))
        assert mem.count_messages() == 2
    finally:
        mem.close()


def test_restore_missing_raises_file_not_found(tmp_path):
    s = Store(":memory:")
    try:
        with pytest.raises(FileNotFoundError):
            s.restore(tmp_path / "nope.db")
    finally:
        s.close()


def test_restore_invalid_sources_raise_value_error(tmp_path):
    s = Store(":memory:")
    try:
        junk = tmp_path / "junk.txt"
        junk.write_text("not a database at all")
        with pytest.raises(ValueError, match="not a roost backup"):
            s.restore(junk)
        # a real SQLite file that is not a roost store (no messages table)
        other = tmp_path / "other.db"
        conn = sqlite3.connect(other)
        conn.execute("CREATE TABLE widgets (id INTEGER PRIMARY KEY)")
        conn.commit()
        conn.close()
        with pytest.raises(ValueError, match="not a roost backup"):
            s.restore(other)
    finally:
        s.close()


def test_checkpoint_returns_tuple_and_truncates_wal(tmp_path):
    mem = Store(":memory:")
    try:
        assert mem.checkpoint() == (0, 0, 0)
    finally:
        mem.close()
    path = tmp_path / "wal.db"
    s = Store(path)
    try:
        for i in range(20):
            s.add_message(Message(channel="general", text=f"message {i} " * 50))
        wal = tmp_path / "wal.db-wal"
        assert wal.exists() and wal.stat().st_size > 0
        res = s.checkpoint()
        assert isinstance(res, tuple) and len(res) == 3
        assert all(isinstance(x, int) for x in res)
        assert wal.stat().st_size == 0
        # the data is still there and readable
        assert s.count_messages() == 20
    finally:
        s.close()


# --- 4. CLI: backup / restore / maintenance / doctor -------------------------------------


def _cfg_file(tmp_path, **extra) -> str:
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
    data.update(extra)
    p = tmp_path / "roost.yaml"
    p.write_text(yaml.safe_dump(data, sort_keys=False))
    return str(p)


def test_cli_backup_default_and_custom_out(tmp_path, capsys):
    s = Store(tmp_path / "roost.db")
    _seed(s)
    s.close()
    cfg = _cfg_file(tmp_path)

    rc = main(["--config", cfg, "backup"])
    assert rc == 0
    out = capsys.readouterr().out
    files = list((tmp_path / "backups").glob("roost-*.db"))
    assert len(files) == 1
    assert re.fullmatch(r"roost-\d{8}-\d{6}\.db", files[0].name)
    assert str(files[0]) in out
    b = Store(files[0])
    try:
        assert b.count_messages() == 1 and len(b.list_tasks()) == 1
    finally:
        b.close()

    custom = tmp_path / "elsewhere" / "custom.db"
    rc = main(["--config", cfg, "backup", "--out", str(custom)])
    assert rc == 0
    assert custom.is_file()
    b2 = Store(custom)
    try:
        assert b2.get_message(1).text == "hello backup"
    finally:
        b2.close()


def test_cli_backup_missing_store_errors(tmp_path, capsys):
    cfg = _cfg_file(tmp_path)
    rc = main(["--config", cfg, "backup"])
    assert rc == 1
    assert "store file not found" in capsys.readouterr().err


def test_cli_restore_yes_restores_and_writes_safety_copy(tmp_path, capsys):
    s = Store(tmp_path / "roost.db")
    _seed(s)
    snap = s.backup(tmp_path / "snap.db")
    s.add_message(Message(channel="general", text="after snapshot"))
    s.close()
    cfg = _cfg_file(tmp_path)

    rc = main(["--config", cfg, "restore", str(snap), "--yes"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "messages=1" in out and "tasks=1" in out
    safety = list(tmp_path.glob("roost.db.pre-restore.*.bak"))
    assert len(safety) == 1
    # safety copy holds the pre-restore state ("after snapshot"), the store is reverted
    safe = Store(safety[0])
    try:
        assert safe.count_messages() == 2
    finally:
        safe.close()
    s2 = Store(tmp_path / "roost.db")
    try:
        assert [m.text for m in s2.list_messages()] == ["hello backup"]
    finally:
        s2.close()


def test_cli_restore_refuses_without_yes_on_non_tty(tmp_path, monkeypatch, capsys):
    s = Store(tmp_path / "roost.db")
    _seed(s)
    snap = s.backup(tmp_path / "snap.db")
    s.add_message(Message(channel="general", text="keep me"))
    s.close()
    cfg = _cfg_file(tmp_path)
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    rc = main(["--config", cfg, "restore", str(snap)])
    assert rc == 1
    assert "--yes" in capsys.readouterr().err
    # nothing changed
    s2 = Store(tmp_path / "roost.db")
    try:
        assert s2.count_messages() == 2
    finally:
        s2.close()


def test_cli_restore_rejects_invalid_and_missing_backup(tmp_path, capsys):
    s = Store(tmp_path / "roost.db")
    _seed(s)
    s.close()
    cfg = _cfg_file(tmp_path)
    bad = tmp_path / "bad.db"
    bad.write_text("not sqlite")
    rc = main(["--config", cfg, "restore", str(bad), "--yes"])
    assert rc == 1
    assert "not a roost backup" in capsys.readouterr().err
    rc = main(["--config", cfg, "restore", str(tmp_path / "missing.db"), "--yes"])
    assert rc == 1
    assert "not found" in capsys.readouterr().err


def test_cli_doctor_json_and_human_report_schema_backup_retention(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    cfg = _cfg_file(tmp_path, retention={"max_log_bytes": 5, "retention_days": 14})
    store = tmp_path / "roost.db"
    store.write_bytes(b"x" * 123)
    rc = main(["--config", cfg, "doctor", "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    st = out["store"]
    assert st["schema_version"] == SCHEMA_VERSION
    assert st["backup_dir"] == str(tmp_path / "backups")
    assert st["retention"] == {"max_log_bytes": 5, "retention_days": 14, "over_cap": True}
    assert out["migrations"] == {"schema_version_expected": SCHEMA_VERSION}
    # doctor must not create or migrate the store as a side effect
    assert store.read_bytes() == b"x" * 123

    rc = main(["--config", cfg, "doctor"])
    assert rc == 0
    human = capsys.readouterr().out
    assert f"store schema: v{SCHEMA_VERSION}" in human
    assert "backup dir:" in human and str(tmp_path / "backups") in human
    assert "retention:" in human and "OVER CAP" in human and "14d" in human


def test_cli_maintenance_json_prunes_and_reports(tmp_path, capsys):
    from datetime import UTC, datetime, timedelta

    from roost.models import utcnow

    s = Store(tmp_path / "roost.db")
    old = (datetime.now(UTC) - timedelta(days=30)).isoformat().replace("+00:00", "Z")
    s.add_message(Message(ts=old, channel="general", text="very old message"))
    for i in range(3):
        s.add_message(Message(ts=utcnow(), channel="general", text=f"fresh {i}"))
    s.close()
    cfg = _cfg_file(tmp_path, retention={"max_log_bytes": 4 * 1024**3, "retention_days": 7})

    rc = main(["--config", cfg, "maintenance", "--json"])
    assert rc == 0
    raw = capsys.readouterr().out
    out = json.loads(raw)
    assert out["pruned_messages"] == 1
    assert out["summaries"] >= 1
    assert "aged_memories" in out and "store_bytes" in out
    s2 = Store(tmp_path / "roost.db")
    try:
        assert s2.count_messages() == 3
    finally:
        s2.close()

    rc = main(["--config", cfg, "maintenance"])
    assert rc == 0
    text = capsys.readouterr().out
    assert "messages pruned:" in text and "store size:" in text

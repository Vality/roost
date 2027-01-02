"""SQLite-backed store for the roost: birds, feed, summaries, memories, notes, events."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from .models import (
    BackgroundTask,
    BirdState,
    Memory,
    Message,
    Note,
    Project,
    Summary,
    Task,
    TurnDigest,
    utcnow,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS birds (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT '',
    prompt TEXT NOT NULL DEFAULT '',
    model TEXT,
    thinking TEXT NOT NULL DEFAULT 'off',
    cwd TEXT,
    channel TEXT NOT NULL DEFAULT 'general',
    enabled INTEGER NOT NULL DEFAULT 1,
    paused INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL DEFAULT 'idle',
    intent TEXT,
    last_active_at TEXT,
    turn_count INTEGER NOT NULL DEFAULT 0,
    error_count INTEGER NOT NULL DEFAULT 0,
    degeneracy_score REAL NOT NULL DEFAULT 0,
    config_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    channel TEXT NOT NULL DEFAULT 'general',
    author_type TEXT NOT NULL DEFAULT 'system',
    author_id TEXT NOT NULL DEFAULT 'system',
    author_name TEXT NOT NULL DEFAULT 'system',
    text TEXT NOT NULL DEFAULT '',
    content_json TEXT,
    mentions TEXT,
    trigger TEXT,
    meta_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_messages_channel_ts ON messages(channel, ts);
CREATE INDEX IF NOT EXISTS idx_messages_ts ON messages(ts);

CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
    text, content='messages', content_rowid='id', tokenize='unicode61'
);
CREATE TRIGGER IF NOT EXISTS messages_ai AFTER INSERT ON messages BEGIN
    INSERT INTO messages_fts(rowid, text) VALUES (new.id, new.text || ' ' || COALESCE(new.mentions, ''));
END;
CREATE TRIGGER IF NOT EXISTS messages_ad AFTER DELETE ON messages BEGIN
    INSERT INTO messages_fts(messages_fts, rowid, text) VALUES('delete', old.id, old.text || ' ' || COALESCE(old.mentions, ''));
END;
CREATE TRIGGER IF NOT EXISTS messages_au AFTER UPDATE ON messages BEGIN
    INSERT INTO messages_fts(messages_fts, rowid, text) VALUES('delete', old.id, old.text || ' ' || COALESCE(old.mentions, ''));
    INSERT INTO messages_fts(rowid, text) VALUES (new.id, new.text || ' ' || COALESCE(new.mentions, ''));
END;

CREATE TABLE IF NOT EXISTS summaries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bucket TEXT NOT NULL,
    period_start TEXT NOT NULL,
    period_end TEXT NOT NULL,
    channel TEXT NOT NULL DEFAULT '*',
    text TEXT NOT NULL,
    source_ids TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    UNIQUE(bucket, period_start, channel)
);

CREATE TABLE IF NOT EXISTS memories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    scope TEXT NOT NULL DEFAULT 'group',
    author_id TEXT NOT NULL DEFAULT 'system',
    text TEXT NOT NULL,
    importance REAL NOT NULL DEFAULT 0.5,
    embedding BLOB,
    embedding_model TEXT,
    access_count INTEGER NOT NULL DEFAULT 0,
    last_accessed_at TEXT,
    strength REAL NOT NULL DEFAULT 0.5,
    expires_at TEXT,
    meta_json TEXT,
    aged_out INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_memories_scope ON memories(scope);

CREATE TABLE IF NOT EXISTS notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bird_id TEXT NOT NULL,
    ts TEXT NOT NULL,
    text TEXT NOT NULL,
    tags TEXT
);
CREATE INDEX IF NOT EXISTS idx_notes_bird ON notes(bird_id);

CREATE TABLE IF NOT EXISTS background_tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bird_id TEXT NOT NULL,
    channel TEXT NOT NULL DEFAULT 'general',
    command TEXT NOT NULL,
    pid INTEGER,
    status TEXT NOT NULL DEFAULT 'running',
    output_tail TEXT,
    created_at TEXT NOT NULL,
    finished_at TEXT
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    kind TEXT NOT NULL,
    bird_id TEXT,
    data TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts);

CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'todo',
    priority INTEGER NOT NULL DEFAULT 2,
    channel TEXT NOT NULL DEFAULT 'general',
    assignee TEXT,
    created_by TEXT NOT NULL DEFAULT 'operator',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    done_at TEXT,
    due_at TEXT,
    labels TEXT NOT NULL DEFAULT '[]',
    project TEXT NOT NULL DEFAULT 'general'
);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
CREATE INDEX IF NOT EXISTS idx_tasks_channel ON tasks(channel);
CREATE INDEX IF NOT EXISTS idx_tasks_project ON tasks(project);

CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',
    root TEXT,
    workspace TEXT,
    room TEXT,
    created_by TEXT NOT NULL DEFAULT 'operator',
    created_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS task_notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL,
    ts TEXT NOT NULL,
    author_id TEXT NOT NULL,
    author_name TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_task_notes_task ON task_notes(task_id);

CREATE TABLE IF NOT EXISTS turn_digests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bird_id TEXT NOT NULL,
    ts TEXT NOT NULL DEFAULT '',
    trigger TEXT NOT NULL DEFAULT '',
    outcome TEXT NOT NULL DEFAULT 'done',
    turns INTEGER NOT NULL DEFAULT 0,
    tool_calls INTEGER NOT NULL DEFAULT 0,
    tools_json TEXT NOT NULL DEFAULT '[]',
    posts_json TEXT NOT NULL DEFAULT '[]',
    tasks_json TEXT NOT NULL DEFAULT '[]',
    next_step TEXT NOT NULL DEFAULT '',
    error TEXT
);
CREATE INDEX IF NOT EXISTS idx_turn_digests_bird_ts ON turn_digests(bird_id, ts);

CREATE TABLE IF NOT EXISTS usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    bird_id TEXT,
    model TEXT,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    cached_tokens INTEGER NOT NULL DEFAULT 0,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    outcome TEXT NOT NULL DEFAULT '',
    trigger TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_usage_ts ON usage(ts);
CREATE INDEX IF NOT EXISTS idx_usage_bird ON usage(bird_id);
"""

# Current schema version, recorded in the `kv` table as `schema_version`.
# v1: pre-versioning (0.1.x..0.7.x); v2: adds the `usage` table and the full column set;
# v3: adds the `projects` table and `tasks.project` (default 'general').
# v4: adds `projects.workspace` (nullable ref to a WorkspaceConfigModel id; #188).
# v5: adds `projects.room` (nullable channel id; the project's room; #188 slice 3).
# v6: adds the `turn_digests` table (per-bird activation digests, "your recent turns").
SCHEMA_VERSION = 6

# Every non-primary-key column declared in SCHEMA, written out by hand so that
# `_migrate_locked` can add any column an older database is missing.
_COLUMNS: dict[str, list[tuple[str, str]]] = {
    "birds": [
        ("name", "TEXT NOT NULL DEFAULT ''"),
        ("role", "TEXT NOT NULL DEFAULT ''"),
        ("prompt", "TEXT NOT NULL DEFAULT ''"),
        ("model", "TEXT"),
        ("thinking", "TEXT NOT NULL DEFAULT 'off'"),
        ("cwd", "TEXT"),
        ("channel", "TEXT NOT NULL DEFAULT 'general'"),
        ("enabled", "INTEGER NOT NULL DEFAULT 1"),
        ("paused", "INTEGER NOT NULL DEFAULT 0"),
        ("state", "TEXT NOT NULL DEFAULT 'idle'"),
        ("intent", "TEXT"),
        ("last_active_at", "TEXT"),
        ("turn_count", "INTEGER NOT NULL DEFAULT 0"),
        ("error_count", "INTEGER NOT NULL DEFAULT 0"),
        ("degeneracy_score", "REAL NOT NULL DEFAULT 0"),
        ("config_json", "TEXT NOT NULL DEFAULT '{}'"),
        ("created_at", "TEXT NOT NULL DEFAULT ''"),
    ],
    "messages": [
        ("ts", "TEXT NOT NULL DEFAULT ''"),
        ("channel", "TEXT NOT NULL DEFAULT 'general'"),
        ("author_type", "TEXT NOT NULL DEFAULT 'system'"),
        ("author_id", "TEXT NOT NULL DEFAULT 'system'"),
        ("author_name", "TEXT NOT NULL DEFAULT 'system'"),
        ("text", "TEXT NOT NULL DEFAULT ''"),
        ("content_json", "TEXT"),
        ("mentions", "TEXT"),
        ("trigger", "TEXT"),
        ("meta_json", "TEXT"),
    ],
    "summaries": [
        ("bucket", "TEXT NOT NULL DEFAULT ''"),
        ("period_start", "TEXT NOT NULL DEFAULT ''"),
        ("period_end", "TEXT NOT NULL DEFAULT ''"),
        ("channel", "TEXT NOT NULL DEFAULT '*'"),
        ("text", "TEXT NOT NULL DEFAULT ''"),
        ("source_ids", "TEXT NOT NULL DEFAULT '[]'"),
        ("created_at", "TEXT NOT NULL DEFAULT ''"),
    ],
    "memories": [
        ("ts", "TEXT NOT NULL DEFAULT ''"),
        ("scope", "TEXT NOT NULL DEFAULT 'group'"),
        ("author_id", "TEXT NOT NULL DEFAULT 'system'"),
        ("text", "TEXT NOT NULL DEFAULT ''"),
        ("importance", "REAL NOT NULL DEFAULT 0.5"),
        ("embedding", "BLOB"),
        ("embedding_model", "TEXT"),
        ("access_count", "INTEGER NOT NULL DEFAULT 0"),
        ("last_accessed_at", "TEXT"),
        ("strength", "REAL NOT NULL DEFAULT 0.5"),
        ("expires_at", "TEXT"),
        ("meta_json", "TEXT"),
        ("aged_out", "INTEGER NOT NULL DEFAULT 0"),
    ],
    "notes": [
        ("bird_id", "TEXT NOT NULL DEFAULT ''"),
        ("ts", "TEXT NOT NULL DEFAULT ''"),
        ("text", "TEXT NOT NULL DEFAULT ''"),
        ("tags", "TEXT"),
    ],
    "background_tasks": [
        ("bird_id", "TEXT NOT NULL DEFAULT ''"),
        ("channel", "TEXT NOT NULL DEFAULT 'general'"),
        ("command", "TEXT NOT NULL DEFAULT ''"),
        ("pid", "INTEGER"),
        ("status", "TEXT NOT NULL DEFAULT 'running'"),
        ("output_tail", "TEXT"),
        ("created_at", "TEXT NOT NULL DEFAULT ''"),
        ("finished_at", "TEXT"),
    ],
    "events": [
        ("ts", "TEXT NOT NULL DEFAULT ''"),
        ("kind", "TEXT NOT NULL DEFAULT ''"),
        ("bird_id", "TEXT"),
        ("data", "TEXT"),
    ],
    "kv": [
        ("key", "TEXT NOT NULL DEFAULT ''"),
        ("value", "TEXT"),
    ],
    "tasks": [
        ("title", "TEXT NOT NULL DEFAULT ''"),
        ("description", "TEXT NOT NULL DEFAULT ''"),
        ("status", "TEXT NOT NULL DEFAULT 'todo'"),
        ("priority", "INTEGER NOT NULL DEFAULT 2"),
        ("channel", "TEXT NOT NULL DEFAULT 'general'"),
        ("assignee", "TEXT"),
        ("created_by", "TEXT NOT NULL DEFAULT 'operator'"),
        ("created_at", "TEXT NOT NULL DEFAULT ''"),
        ("updated_at", "TEXT NOT NULL DEFAULT ''"),
        ("done_at", "TEXT"),
        ("due_at", "TEXT"),
        ("labels", "TEXT NOT NULL DEFAULT '[]'"),
        ("project", "TEXT NOT NULL DEFAULT 'general'"),
    ],
    "projects": [
        ("workspace", "TEXT"),
        ("room", "TEXT"),
    ],
    "task_notes": [
        ("task_id", "INTEGER NOT NULL DEFAULT 0"),
        ("ts", "TEXT NOT NULL DEFAULT ''"),
        ("author_id", "TEXT NOT NULL DEFAULT ''"),
        ("author_name", "TEXT NOT NULL DEFAULT ''"),
        ("text", "TEXT NOT NULL DEFAULT ''"),
    ],
    "usage": [
        ("ts", "TEXT NOT NULL DEFAULT ''"),
        ("bird_id", "TEXT"),
        ("model", "TEXT"),
        ("prompt_tokens", "INTEGER NOT NULL DEFAULT 0"),
        ("completion_tokens", "INTEGER NOT NULL DEFAULT 0"),
        ("cached_tokens", "INTEGER NOT NULL DEFAULT 0"),
        ("duration_ms", "INTEGER NOT NULL DEFAULT 0"),
        ("outcome", "TEXT NOT NULL DEFAULT ''"),
        ("trigger", "TEXT NOT NULL DEFAULT ''"),
    ],
}


class Store:
    """A thread-safe SQLite store. One connection guarded by a re-entrant lock."""

    def __init__(self, path: str | Path = ":memory:"):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self.migrated_columns: list[str] = []
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            try:
                self._conn.executescript(SCHEMA)
            except sqlite3.OperationalError:
                # an old table lacks a column that an index/trigger in SCHEMA
                # references: add the missing columns first, then re-apply SCHEMA
                self._migrate_locked()
                self._conn.executescript(SCHEMA)
            self._migrate_locked()
            # record the schema version this store now conforms to
            self._conn.execute(
                "INSERT INTO kv(key,value) VALUES('schema_version',?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (str(SCHEMA_VERSION),),
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _migrate_locked(self) -> None:
        """Additive column migrations for stores created by an older schema.

        `CREATE TABLE IF NOT EXISTS` does not add new columns to an existing table, so
        every column in the current schema is checked against PRAGMA table_info and
        added with ALTER TABLE when missing. Never drops or rewrites data.
        """
        for table, columns in _COLUMNS.items():
            have = {r["name"] for r in self._conn.execute(f'PRAGMA table_info("{table}")')}
            if not have:
                continue  # table does not exist (should not happen after executescript)
            for name, decl in columns:
                if name not in have:
                    # quote identifiers: some column names (e.g. `trigger`) are keywords
                    self._conn.execute(
                        f'ALTER TABLE "{table}" ADD COLUMN "{name}" {decl}')
                    self.migrated_columns.append(f"{table}.{name}")
        # indexes that reference columns added above (e.g. usage on an old db)
        if self._query("SELECT 1 FROM sqlite_master WHERE type='table' AND name='usage'"):
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_usage_ts ON usage(ts)")
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_usage_bird ON usage(bird_id)")
        if self._query("SELECT 1 FROM sqlite_master WHERE type='table' AND name='tasks'"):
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_project ON tasks(project)")

    def schema_version(self) -> int:
        """The schema version recorded in the store (0 if never versioned)."""
        raw = self.kv_get("schema_version")
        try:
            return int(raw) if raw is not None else 0
        except (TypeError, ValueError):
            return 0

    # --- low-level -------------------------------------------------------------------

    def _exec(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self._conn.execute(sql, tuple(params))
            self._conn.commit()
            return cur

    def _query(self, sql: str, params: Iterable[Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, tuple(params)).fetchall()

    # --- kv ----------------------------------------------------------------------------

    def kv_get(self, key: str, default: str | None = None) -> str | None:
        rows = self._query("SELECT value FROM kv WHERE key=?", (key,))
        return rows[0]["value"] if rows else default

    def kv_set(self, key: str, value: str) -> None:
        self._exec("INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                   (key, value))

    # --- birds -------------------------------------------------------------------------

    def upsert_bird(self, cfg: Any) -> None:
        """Persist a BirdConfig (or dict-like) into the birds table, preserving runtime state."""
        import dataclasses
        if hasattr(cfg, "model_dump"):
            d = cfg.model_dump()
        elif dataclasses.is_dataclass(cfg):
            d = dataclasses.asdict(cfg)
        else:
            d = dict(cfg)
        existing = self._query("SELECT * FROM birds WHERE id=?", (d["id"],))
        config_json = json.dumps(d, default=str)
        if existing:
            self._exec(
                "UPDATE birds SET name=?, role=?, prompt=?, model=?, thinking=?, cwd=?, channel=?, "
                "enabled=?, config_json=? WHERE id=?",
                (d.get("name") or d["id"], d.get("role", ""), d.get("prompt", ""), d.get("model"),
                 d.get("thinking", "off"), d.get("cwd"), d.get("channel", "general"),
                 1 if d.get("enabled", True) else 0, config_json, d["id"]),
            )
        else:
            self._exec(
                "INSERT INTO birds(id,name,role,prompt,model,thinking,cwd,channel,enabled,config_json,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (d["id"], d.get("name") or d["id"], d.get("role", ""), d.get("prompt", ""), d.get("model"),
                 d.get("thinking", "off"), d.get("cwd"), d.get("channel", "general"),
                 1 if d.get("enabled", True) else 0, config_json, utcnow()),
            )

    def get_bird_row(self, bird_id: str) -> dict[str, Any] | None:
        rows = self._query("SELECT * FROM birds WHERE id=?", (bird_id,))
        return dict(rows[0]) if rows else None

    def list_bird_rows(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self._query("SELECT * FROM birds ORDER BY rowid")]

    def bird_config(self, bird_id: str) -> dict[str, Any] | None:
        row = self.get_bird_row(bird_id)
        if not row:
            return None
        try:
            return json.loads(row["config_json"])
        except Exception:
            return None

    def get_bird_state(self, bird_id: str) -> BirdState | None:
        row = self.get_bird_row(bird_id)
        if not row:
            return None
        return BirdState(
            id=row["id"], state=row["state"], intent=row["intent"],
            last_active_at=row["last_active_at"], turn_count=row["turn_count"],
            error_count=row["error_count"], degeneracy_score=row["degeneracy_score"],
            paused=bool(row["paused"]), enabled=bool(row["enabled"]),
        )

    def update_bird_state(self, bird_id: str, **fields: Any) -> None:
        allowed = {"state", "intent", "last_active_at", "turn_count", "error_count",
                   "degeneracy_score", "paused", "enabled"}
        sets, vals = [], []
        for k, v in fields.items():
            if k not in allowed:
                raise ValueError(f"unknown bird field {k}")
            if isinstance(v, bool):
                v = 1 if v else 0
            sets.append(f"{k}=?")
            vals.append(v)
        if not sets:
            return
        vals.append(bird_id)
        self._exec(f"UPDATE birds SET {', '.join(sets)} WHERE id=?", vals)

    # --- messages ----------------------------------------------------------------------

    def add_message(self, m: Message) -> Message:
        cur = self._exec(
            "INSERT INTO messages(ts,channel,author_type,author_id,author_name,text,content_json,"
            "mentions,trigger,meta_json) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (m.ts, m.channel, m.author_type, m.author_id, m.author_name, m.text,
             json.dumps([b.to_dict() for b in m.content]) if m.content else None,
             json.dumps(m.mentions) if m.mentions else None,
             m.trigger, json.dumps(m.meta) if m.meta else None),
        )
        m.id = cur.lastrowid
        return m

    def _row_to_message(self, r: sqlite3.Row) -> Message:
        return Message(
            id=r["id"], ts=r["ts"], channel=r["channel"], author_type=r["author_type"],
            author_id=r["author_id"], author_name=r["author_name"], text=r["text"],
            content=[_block(b) for b in json.loads(r["content_json"])] if r["content_json"] else None,
            mentions=json.loads(r["mentions"]) if r["mentions"] else [],
            trigger=r["trigger"], meta=json.loads(r["meta_json"]) if r["meta_json"] else {},
        )

    def get_message(self, mid: int) -> Message | None:
        rows = self._query("SELECT * FROM messages WHERE id=?", (mid,))
        return self._row_to_message(rows[0]) if rows else None

    def update_message(self, mid: int, **fields: Any) -> Message | None:
        """Update a message's text/content/meta (moderation: edit / soft-delete)."""
        allowed = {"text", "meta"}
        sets, vals = [], []
        for k, v in fields.items():
            if k not in allowed:
                raise ValueError(f"unknown message field {k}")
            if k == "meta":
                k = "meta_json"
                v = json.dumps(v or {})
            sets.append(f"{k}=?")
            vals.append(v)
        if not sets:
            return self.get_message(mid)
        vals.append(mid)
        cur = self._exec(f"UPDATE messages SET {', '.join(sets)} WHERE id=?", vals)
        return self.get_message(mid) if cur.rowcount else None

    def delete_message(self, mid: int) -> bool:
        """Hard-delete a message row."""
        cur = self._exec("DELETE FROM messages WHERE id=?", (mid,))
        return bool(cur.rowcount)

    def list_messages(self, channel: str | None = None, since_ts: str | None = None,
                      since_id: int | None = None, limit: int | None = None,
                      ascending: bool = True, author_type: str | None = None) -> list[Message]:
        sql = "SELECT * FROM messages WHERE 1=1"
        params: list[Any] = []
        if channel and channel != "*":
            sql += " AND channel=?"
            params.append(channel)
        if since_ts:
            sql += " AND ts>=?"
            params.append(since_ts)
        if since_id is not None:
            sql += " AND id>?"
            params.append(since_id)
        if author_type:
            sql += " AND author_type=?"
            params.append(author_type)
        if limit is not None:
            sql += " ORDER BY id DESC LIMIT ?"
            params.append(limit)
            rows = self._query(sql, params)
            rows = list(reversed(rows))
        else:
            sql += " ORDER BY id ASC"
            rows = self._query(sql, params)
        return [self._row_to_message(r) for r in rows]

    def count_messages(self, channel: str | None = None) -> int:
        if channel:
            return self._query("SELECT COUNT(*) c FROM messages WHERE channel=?", (channel,))[0]["c"]
        return self._query("SELECT COUNT(*) c FROM messages")[0]["c"]

    def search_messages(self, query: str, channel: str | None = None, limit: int = 20,
                        before_ts: str | None = None, after_ts: str | None = None) -> list[Message]:
        """Full-text search over the feed (FTS5 MATCH with a sanitised query)."""
        match = _fts_query(query)
        if not match:
            return []
        sql = ("SELECT m.* FROM messages_fts f JOIN messages m ON m.id=f.rowid "
               "WHERE messages_fts MATCH ?")
        params: list[Any] = [match]
        if channel and channel != "*":
            sql += " AND m.channel=?"
            params.append(channel)
        if before_ts:
            sql += " AND m.ts<=?"
            params.append(before_ts)
        if after_ts:
            sql += " AND m.ts>=?"
            params.append(after_ts)
        sql += " ORDER BY bm25(messages_fts) LIMIT ?"
        params.append(limit)
        try:
            rows = self._query(sql, params)
        except sqlite3.OperationalError:
            # fall back to a LIKE search if the FTS query is malformed
            like = f"%{query}%"
            rows = self._query("SELECT * FROM messages WHERE text LIKE ? ORDER BY id DESC LIMIT ?",
                               (like, limit))
        return [self._row_to_message(r) for r in rows]

    def prune_oldest(self, count: int, keep_newest: int = 50) -> int:
        """Delete up to `count` of the oldest messages, never touching the newest `keep_newest`."""
        total = self.count_messages()
        removable = max(0, total - keep_newest)
        n = min(max(0, count), removable)
        if n <= 0:
            return 0
        rows = self._query("SELECT id FROM messages ORDER BY id ASC LIMIT ?", (n,))
        if not rows:
            return 0
        max_id = rows[-1]["id"]
        cur = self._exec("DELETE FROM messages WHERE id <= ?", (max_id,))
        return cur.rowcount or 0

    def prune_messages_before(self, ts: str) -> int:
        cur = self._exec("DELETE FROM messages WHERE ts<?", (ts,))
        return cur.rowcount or 0

    def message_watermark(self) -> int:
        row = self._query("SELECT COALESCE(MAX(id),0) m FROM messages")[0]
        return int(row["m"])

    # --- summaries -----------------------------------------------------------------------

    def upsert_summary(self, s: Summary) -> Summary:
        self._exec(
            "INSERT INTO summaries(bucket,period_start,period_end,channel,text,source_ids,created_at) "
            "VALUES(?,?,?,?,?,?,?) ON CONFLICT(bucket,period_start,channel) DO UPDATE SET "
            "period_end=excluded.period_end, text=excluded.text, source_ids=excluded.source_ids",
            (s.bucket, s.period_start, s.period_end, s.channel, s.text, s.source_ids, s.created_at),
        )
        rows = self._query("SELECT * FROM summaries WHERE bucket=? AND period_start=? AND channel=?",
                           (s.bucket, s.period_start, s.channel))
        return self._row_to_summary(rows[0])

    def _row_to_summary(self, r: sqlite3.Row) -> Summary:
        return Summary(id=r["id"], bucket=r["bucket"], period_start=r["period_start"],
                       period_end=r["period_end"], channel=r["channel"], text=r["text"],
                       source_ids=r["source_ids"], created_at=r["created_at"])

    def list_summaries(self, bucket: str | None = None, channel: str | None = None,
                       since: str | None = None, limit: int | None = None) -> list[Summary]:
        sql = "SELECT * FROM summaries WHERE 1=1"
        params: list[Any] = []
        if bucket:
            sql += " AND bucket=?"
            params.append(bucket)
        if channel:
            sql += " AND channel=?"
            params.append(channel)
        if since:
            sql += " AND period_end>=?"
            params.append(since)
        sql += " ORDER BY period_start DESC" if limit else " ORDER BY period_start ASC"
        if limit:
            sql += " LIMIT ?"
            params.append(limit)
        rows = self._query(sql, params)
        if limit:
            rows = list(reversed(rows))
        return [self._row_to_summary(r) for r in rows]

    def get_summary(self, bucket: str, channel: str | None = None) -> Summary | None:
        sql = "SELECT * FROM summaries WHERE bucket=?"
        params: list[Any] = [bucket]
        if channel:
            sql += " AND channel=?"
            params.append(channel)
        sql += " AND TRIM(text) != '' ORDER BY period_start DESC LIMIT 1"
        rows = self._query(sql, params)
        return self._row_to_summary(rows[0]) if rows else None

    # --- memories ------------------------------------------------------------------------

    def add_memory(self, m: Memory) -> Memory:
        cur = self._exec(
            "INSERT INTO memories(ts,scope,author_id,text,importance,embedding,embedding_model,"
            "access_count,last_accessed_at,strength,expires_at,meta_json,aged_out) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (m.ts, m.scope, m.author_id, m.text, m.importance, m.embedding, m.embedding_model,
             m.access_count, m.last_accessed_at, m.strength, m.expires_at,
             json.dumps(m.meta) if m.meta else None, 1 if m.aged_out else 0),
        )
        m.id = cur.lastrowid
        return m

    def _row_to_memory(self, r: sqlite3.Row) -> Memory:
        return Memory(
            id=r["id"], ts=r["ts"], scope=r["scope"], author_id=r["author_id"], text=r["text"],
            importance=r["importance"], embedding=r["embedding"], embedding_model=r["embedding_model"],
            access_count=r["access_count"], last_accessed_at=r["last_accessed_at"],
            strength=r["strength"], expires_at=r["expires_at"],
            meta=json.loads(r["meta_json"]) if r["meta_json"] else {},
            aged_out=bool(r["aged_out"]),
        )

    def get_memory(self, mid: int) -> Memory | None:
        rows = self._query("SELECT * FROM memories WHERE id=?", (mid,))
        return self._row_to_memory(rows[0]) if rows else None

    def list_memories(self, scope: str | None = None, include_aged: bool = False) -> list[Memory]:
        sql = "SELECT * FROM memories WHERE 1=1"
        params: list[Any] = []
        if scope:
            sql += " AND scope=?"
            params.append(scope)
        if not include_aged:
            sql += " AND aged_out=0"
        sql += " ORDER BY id ASC"
        return [self._row_to_memory(r) for r in self._query(sql, params)]

    def update_memory(self, mid: int, **fields: Any) -> None:
        allowed = {"importance", "access_count", "last_accessed_at", "strength", "expires_at",
                   "aged_out", "embedding", "embedding_model"}
        sets, vals = [], []
        for k, v in fields.items():
            if k not in allowed:
                raise ValueError(f"unknown memory field {k}")
            if k == "aged_out":
                v = 1 if v else 0
            sets.append(f"{k}=?")
            vals.append(v)
        if not sets:
            return
        vals.append(mid)
        self._exec(f"UPDATE memories SET {', '.join(sets)} WHERE id=?", vals)

    # --- notes ---------------------------------------------------------------------------

    def add_note(self, n: Note) -> Note:
        cur = self._exec("INSERT INTO notes(bird_id,ts,text,tags) VALUES(?,?,?,?)",
                         (n.bird_id, n.ts, n.text, json.dumps(n.tags) if n.tags else None))
        n.id = cur.lastrowid
        return n

    def list_notes(self, bird_id: str, limit: int | None = None) -> list[Note]:
        sql = "SELECT * FROM notes WHERE bird_id=? ORDER BY id ASC"
        params: list[Any] = [bird_id]
        if limit:
            sql = "SELECT * FROM (SELECT * FROM notes WHERE bird_id=? ORDER BY id DESC LIMIT ?) ORDER BY id ASC"
            params.append(limit)
        return [Note(id=r["id"], bird_id=r["bird_id"], ts=r["ts"], text=r["text"],
                     tags=json.loads(r["tags"]) if r["tags"] else []) for r in self._query(sql, params)]

    # --- turn digests: per-bird activation digests ("your recent turns") -----------------

    #: keep at most this many digests per bird (bounded store; oldest pruned)
    TURN_DIGEST_KEEP = 20

    def add_turn_digest(self, d: TurnDigest) -> TurnDigest:
        cur = self._exec(
            "INSERT INTO turn_digests(bird_id,ts,trigger,outcome,turns,tool_calls,"
            "tools_json,posts_json,tasks_json,next_step,error) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (d.bird_id, d.ts, (d.trigger or "")[:120], (d.outcome or "done")[:40],
             int(d.turns or 0), int(d.tool_calls or 0),
             json.dumps(list(d.tools or [])[:20]),
             json.dumps([str(x)[:240] for x in (d.posts or [])[:6]]),
             json.dumps([str(x)[:160] for x in (d.task_changes or [])[:10]]),
             (d.next_step or "")[:400], (d.error or None)),
        )
        d.id = cur.lastrowid
        self.prune_turn_digests(d.bird_id)
        return d

    def _row_to_turn_digest(self, r: sqlite3.Row) -> TurnDigest:
        def _lst(raw: Any) -> list[str]:
            try:
                v = json.loads(raw or "[]")
                return [str(x) for x in v] if isinstance(v, list) else []
            except Exception:
                return []
        return TurnDigest(id=r["id"], bird_id=r["bird_id"], ts=r["ts"], trigger=r["trigger"],
                          outcome=r["outcome"], turns=int(r["turns"] or 0),
                          tool_calls=int(r["tool_calls"] or 0), tools=_lst(r["tools_json"]),
                          posts=_lst(r["posts_json"]), task_changes=_lst(r["tasks_json"]),
                          next_step=r["next_step"] or "", error=r["error"])

    def list_turn_digests(self, bird_id: str, limit: int | None = None) -> list[TurnDigest]:
        """A bird's turn digests, oldest first; `limit` keeps the newest N."""
        if limit is not None and limit <= 0:
            return []
        if limit:
            sql = ("SELECT * FROM turn_digests WHERE bird_id=? ORDER BY id DESC LIMIT ?")
            rows = list(reversed(self._query(sql, (bird_id, int(limit)))))
        else:
            rows = self._query("SELECT * FROM turn_digests WHERE bird_id=? ORDER BY id ASC",
                               (bird_id,))
        return [self._row_to_turn_digest(r) for r in rows]

    def prune_turn_digests(self, bird_id: str, keep: int | None = None) -> int:
        """Drop a bird's oldest digests beyond `keep` (bounded store)."""
        keep = self.TURN_DIGEST_KEEP if keep is None else max(0, int(keep))
        cur = self._exec(
            "DELETE FROM turn_digests WHERE bird_id=? AND id NOT IN "
            "(SELECT id FROM turn_digests WHERE bird_id=? ORDER BY id DESC LIMIT ?)",
            (bird_id, bird_id, keep))
        return cur.rowcount or 0

    # --- background tasks -----------------------------------------------------------------

    def add_bgtask(self, t: BackgroundTask) -> BackgroundTask:
        cur = self._exec(
            "INSERT INTO background_tasks(bird_id,channel,command,pid,status,output_tail,created_at,finished_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (t.bird_id, t.channel, t.command, t.pid, t.status, t.output_tail, t.created_at, t.finished_at),
        )
        t.id = cur.lastrowid
        return t

    def update_bgtask(self, tid: int, **fields: Any) -> None:
        allowed = {"pid", "status", "output_tail", "finished_at"}
        sets, vals = [], []
        for k, v in fields.items():
            if k not in allowed:
                raise ValueError(k)
            sets.append(f"{k}=?")
            vals.append(v)
        if not sets:
            return
        vals.append(tid)
        self._exec(f"UPDATE background_tasks SET {', '.join(sets)} WHERE id=?", vals)

    def list_bgtasks(self, bird_id: str | None = None, status: str | None = None) -> list[BackgroundTask]:
        sql = "SELECT * FROM background_tasks WHERE 1=1"
        params: list[Any] = []
        if bird_id:
            sql += " AND bird_id=?"
            params.append(bird_id)
        if status:
            sql += " AND status=?"
            params.append(status)
        sql += " ORDER BY id ASC"
        return [BackgroundTask(id=r["id"], bird_id=r["bird_id"], channel=r["channel"], command=r["command"],
                               pid=r["pid"], status=r["status"], output_tail=r["output_tail"],
                               created_at=r["created_at"], finished_at=r["finished_at"])
                for r in self._query(sql, params)]

    # --- tasks (shared board) ----------------------------------------------------------------

    # --- projects -----------------------------------------------------------------------

    def add_project(self, proj: Project) -> Project:
        """Insert a project; raises sqlite3.IntegrityError if the id already exists."""
        self._exec(
            "INSERT INTO projects(id,name,description,status,root,workspace,room,created_by,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (proj.id, proj.name or proj.id, proj.description or "", proj.status or "active",
             proj.root, proj.workspace, proj.room, proj.created_by or "operator", proj.created_at,
             proj.updated_at),
        )
        return proj

    def _row_to_project(self, r: sqlite3.Row) -> Project:
        return Project(id=r["id"], name=r["name"], description=r["description"], status=r["status"],
                       root=r["root"], workspace=r["workspace"], room=r["room"], created_by=r["created_by"],
                       created_at=r["created_at"], updated_at=r["updated_at"])

    def get_project(self, project_id: str) -> Project | None:
        rows = self._query("SELECT * FROM projects WHERE id=?", (project_id,))
        return self._row_to_project(rows[0]) if rows else None

    def list_projects(self) -> list[Project]:
        rows = self._query("SELECT * FROM projects ORDER BY CASE status WHEN 'active' THEN 0 "
                           "WHEN 'paused' THEN 1 ELSE 2 END, name COLLATE NOCASE, id")
        out = [self._row_to_project(r) for r in rows]
        # the implicit default project always exists for tasks that have no explicit project
        if not any(p.id == "general" for p in out):
            out.insert(0, Project(id="general", name="General",
                                  description="Default project for tasks without a specific project."))
        return out

    def update_project(self, project_id: str, **fields: Any) -> Project | None:
        allowed = {"name", "description", "status", "root", "workspace", "room", "updated_at"}
        sets, vals = [], []
        for k, v in fields.items():
            if k not in allowed:
                raise ValueError(f"unknown project field {k}")
            sets.append(f"{k}=?")
            vals.append(v)
        if not sets:
            return self.get_project(project_id)
        sets.append("updated_at=?")
        vals.append(utcnow())
        vals.append(project_id)
        self._exec(f"UPDATE projects SET {', '.join(sets)} WHERE id=?", vals)
        return self.get_project(project_id)

    def delete_project(self, project_id: str) -> bool:
        """Delete a project; its tasks fall back to the default project."""
        self._exec("UPDATE tasks SET project='general' WHERE project=?", (project_id,))
        cur = self._exec("DELETE FROM projects WHERE id=?", (project_id,))
        return bool(cur.rowcount)

    def task_counts_by_project(self) -> dict[str, dict[str, int]]:
        """Per-project counts of total and open tasks (for the project list / UI)."""
        out: dict[str, dict[str, int]] = {}
        for r in self._query("SELECT project, COUNT(*) AS n, "
                             "SUM(CASE WHEN status NOT IN ('done','cancelled') THEN 1 ELSE 0 END) AS open "
                             "FROM tasks GROUP BY project"):
            out[r["project"] or "general"] = {"tasks": int(r["n"]), "open": int(r["open"] or 0)}
        return out

    def add_task(self, task: Task) -> Task:
        cur = self._exec(
            "INSERT INTO tasks(title,description,status,priority,channel,assignee,created_by,"
            "created_at,updated_at,done_at,due_at,labels,project) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (task.title, task.description, task.status, task.priority, task.channel, task.assignee,
             task.created_by, task.created_at, task.updated_at, task.done_at,
             task.due_at, json.dumps(list(task.labels or [])), task.project or "general"),
        )
        task.id = cur.lastrowid
        return task

    def _row_to_task(self, r: sqlite3.Row, with_notes: bool = True) -> Task:
        from .models import Task as _Task
        notes = self.list_task_notes(r["id"]) if with_notes else []
        try:
            labels = json.loads(r["labels"] or "[]")
        except Exception:
            labels = []
        return _Task(id=r["id"], title=r["title"], description=r["description"], status=r["status"],
                     priority=r["priority"], channel=r["channel"], assignee=r["assignee"],
                     created_by=r["created_by"], created_at=r["created_at"], updated_at=r["updated_at"],
                     done_at=r["done_at"], due_at=r["due_at"], labels=labels,
                     project=(r["project"] or "general"), notes=notes)

    def get_task(self, task_id: int) -> Task | None:
        rows = self._query("SELECT * FROM tasks WHERE id=?", (task_id,))
        return self._row_to_task(rows[0]) if rows else None

    def list_tasks(self, status: str | None = None, channel: str | None = None,
                   assignee: str | None = None, label: str | None = None,
                   project: str | None = None) -> list[Task]:
        sql = "SELECT * FROM tasks WHERE 1=1"
        params: list[Any] = []
        if status and status != "all":
            sql += " AND status=?"
            params.append(status)
        if channel:
            sql += " AND channel=?"
            params.append(channel)
        if assignee:
            sql += " AND assignee=?"
            params.append(assignee)
        if project and project != "all":
            sql += " AND project=?"
            params.append(project)
        # open work first, by priority, then nearest due date (no due date last), then id
        sql += (" ORDER BY CASE status WHEN 'in_progress' THEN 0 WHEN 'todo' THEN 1 "
                "WHEN 'blocked' THEN 2 WHEN 'done' THEN 3 ELSE 4 END, priority ASC, "
                "CASE WHEN due_at IS NULL OR due_at='' THEN 1 ELSE 0 END, due_at ASC, id ASC")
        rows = [self._row_to_task(r) for r in self._query(sql, params)]
        if label:
            want = label.lower()
            rows = [t for t in rows if want in {x.lower() for x in t.labels}]
        return rows

    def update_task(self, task_id: int, **fields: Any) -> Task | None:
        allowed = {"title", "description", "status", "priority", "channel", "assignee",
                   "updated_at", "done_at", "due_at", "labels", "project"}
        sets, vals = [], []
        for k, v in fields.items():
            if k not in allowed:
                raise ValueError(f"unknown task field {k}")
            if k == "labels":
                v = json.dumps(list(v or []))
            sets.append(f"{k}=?")
            vals.append(v)
        if not sets:
            return self.get_task(task_id)
        sets.append("updated_at=?")
        from .models import utcnow
        vals.append(utcnow())
        vals.append(task_id)
        self._exec(f"UPDATE tasks SET {', '.join(sets)} WHERE id=?", vals)
        return self.get_task(task_id)

    def delete_task(self, task_id: int) -> bool:
        self._exec("DELETE FROM task_notes WHERE task_id=?", (task_id,))
        cur = self._exec("DELETE FROM tasks WHERE id=?", (task_id,))
        return bool(cur.rowcount)

    def add_task_note(self, task_id: int, author_id: str, author_name: str, text: str) -> int:
        from .models import utcnow
        cur = self._exec("INSERT INTO task_notes(task_id,ts,author_id,author_name,text) VALUES(?,?,?,?,?)",
                         (task_id, utcnow(), author_id, author_name, text))
        # touching a task with a note updates its timestamp
        self._exec("UPDATE tasks SET updated_at=? WHERE id=?", (utcnow(), task_id))
        return cur.lastrowid or 0

    def list_task_notes(self, task_id: int) -> list[dict[str, Any]]:
        rows = self._query("SELECT * FROM task_notes WHERE task_id=? ORDER BY id ASC", (task_id,))
        return [{"id": r["id"], "task_id": r["task_id"], "ts": r["ts"], "author_id": r["author_id"],
                 "author_name": r["author_name"], "text": r["text"]} for r in rows]

    # --- events ----------------------------------------------------------------------------

    def add_event(self, kind: str, bird_id: str | None = None, **data: Any) -> int:
        cur = self._exec("INSERT INTO events(ts,kind,bird_id,data) VALUES(?,?,?,?)",
                         (utcnow(), kind, bird_id, json.dumps(data, default=str)))
        return cur.lastrowid or 0

    def list_events(self, kind: str | None = None, bird_id: str | None = None,
                    limit: int = 100) -> list[dict[str, Any]]:
        sql = "SELECT * FROM events WHERE 1=1"
        params: list[Any] = []
        if kind:
            sql += " AND kind=?"
            params.append(kind)
        if bird_id:
            sql += " AND bird_id=?"
            params.append(bird_id)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        out = []
        for r in self._query(sql, params):
            d = dict(r)
            d["data"] = json.loads(d["data"]) if d["data"] else {}
            out.append(d)
        return out

    # --- usage (token accounting) ----------------------------------------------------------

    def add_usage(self, bird_id: str | None, model: str | None, *,
                  prompt_tokens: int = 0, completion_tokens: int = 0, cached_tokens: int = 0,
                  duration_ms: int = 0, outcome: str = "", trigger: str = "") -> int:
        """Record one activation's token usage; returns the new row id."""
        cur = self._exec(
            "INSERT INTO usage(ts,bird_id,model,prompt_tokens,completion_tokens,cached_tokens,"
            "duration_ms,outcome,trigger) VALUES(?,?,?,?,?,?,?,?,?)",
            (utcnow(), bird_id, model, int(prompt_tokens or 0), int(completion_tokens or 0),
             int(cached_tokens or 0), int(duration_ms or 0), outcome or "", trigger or ""),
        )
        return int(cur.lastrowid or 0)

    @staticmethod
    def _usage_bucket(row: sqlite3.Row) -> dict[str, Any]:
        calls = int(row["calls"] or 0)
        prompt = int(row["prompt_tokens"] or 0)
        completion = int(row["completion_tokens"] or 0)
        cached = int(row["cached_tokens"] or 0)
        duration = int(row["duration_ms"] or 0)
        ratio = round(cached / prompt, 4) if prompt > 0 else 0.0
        return {"calls": calls, "prompt_tokens": prompt, "completion_tokens": completion,
                "cached_tokens": cached, "duration_ms": duration, "cache_hit_ratio": ratio}

    def usage_summary(self, since: str | None = None) -> dict[str, Any]:
        """Aggregate token usage overall, per bird, per model and per outcome."""
        where = " WHERE ts>=?" if since else ""
        params: tuple[Any, ...] = (since,) if since else ()
        agg = ("COUNT(*) AS calls, COALESCE(SUM(prompt_tokens),0) AS prompt_tokens, "
               "COALESCE(SUM(completion_tokens),0) AS completion_tokens, "
               "COALESCE(SUM(cached_tokens),0) AS cached_tokens, "
               "COALESCE(SUM(duration_ms),0) AS duration_ms")
        totals_row = self._query(f"SELECT {agg} FROM usage{where}", params)[0]
        by_bird: dict[str, dict[str, Any]] = {}
        for r in self._query(
                f"SELECT COALESCE(bird_id,'unknown') AS k, {agg} FROM usage{where} "
                "GROUP BY k ORDER BY k ASC", params):
            by_bird[r["k"]] = self._usage_bucket(r)
        by_model: dict[str, dict[str, Any]] = {}
        for r in self._query(
                f"SELECT COALESCE(model,'unknown') AS k, {agg} FROM usage{where} "
                "GROUP BY k ORDER BY k ASC", params):
            by_model[r["k"]] = self._usage_bucket(r)
        by_outcome: dict[str, int] = {}
        for r in self._query(
                f"SELECT COALESCE(outcome,'') AS k, COUNT(*) AS c FROM usage{where} "
                "GROUP BY k ORDER BY k ASC", params):
            by_outcome[r["k"]] = int(r["c"] or 0)
        return {"since": since, "totals": self._usage_bucket(totals_row),
                "by_bird": by_bird, "by_model": by_model, "by_outcome": by_outcome}

    def usage_recent(self, limit: int = 50) -> list[dict[str, Any]]:
        """The most recent usage rows, newest first."""
        rows = self._query("SELECT * FROM usage ORDER BY id DESC LIMIT ?", (max(0, int(limit)),))
        return [dict(r) for r in rows]

    # --- stats -----------------------------------------------------------------------------

    def size_bytes(self) -> int:
        if self.path == ":memory:":
            return 0
        p = Path(self.path)
        total = p.stat().st_size if p.exists() else 0
        for suffix in ("-wal", "-shm"):
            q = Path(self.path + suffix)
            if q.exists():
                total += q.stat().st_size
        return total

    # --- backup / restore / checkpoint -----------------------------------------------------

    def checkpoint(self) -> tuple[int, int, int]:
        """Run `PRAGMA wal_checkpoint(TRUNCATE)`; returns (busy, log, checkpointed).

        For `:memory:` (no WAL file) returns (0, 0, 0).
        """
        if self.path == ":memory:":
            return (0, 0, 0)
        with self._lock:
            row = self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            self._conn.commit()
        if row is None:
            return (0, 0, 0)
        vals = tuple(int(x or 0) for x in tuple(row)[:3])
        return (vals[0], vals[1], vals[2]) if len(vals) == 3 else (0, 0, 0)

    def backup(self, dest: str | Path) -> Path:
        """Write a consistent standalone snapshot of the store to `dest` (atomic).

        Uses the sqlite3 online backup API, so it is safe while the store is in use.
        Overwrites an existing `dest` via `os.replace`.
        """
        target = Path(dest).expanduser()
        target.parent.mkdir(parents=True, exist_ok=True)
        if self.path != ":memory:":
            try:
                self.checkpoint()
            except sqlite3.Error:
                pass
        tmp = target.parent / f"{target.name}.tmp-{os.getpid()}"
        with self._lock:
            dst = sqlite3.connect(str(tmp))
            try:
                self._conn.backup(dst)
                dst.commit()
            finally:
                dst.close()
            os.replace(tmp, target)
            try:
                dfd = os.open(str(target.parent), os.O_RDONLY)
                try:
                    os.fsync(dfd)
                finally:
                    os.close(dfd)
            except OSError:
                pass
        return target

    def restore(self, src: str | Path) -> None:
        """Replace this store's contents with a backup file, keeping the connection open.

        The source is validated (must be SQLite with a `messages` table) and copied into
        the live connection with SQLite's backup API, so a running process can restore.
        """
        source = Path(src).expanduser()
        if not source.is_file():
            raise FileNotFoundError(f"backup file not found: {source}")
        from urllib.parse import quote
        uri = "file:" + quote(str(source.resolve())) + "?mode=ro"
        try:
            src_conn = sqlite3.connect(uri, uri=True)
        except sqlite3.Error as exc:
            raise ValueError(f"not a roost backup: {source}: {exc}") from exc
        try:
            try:
                tables = {r[0] for r in src_conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'")}
            except sqlite3.Error as exc:
                raise ValueError(f"not a roost backup: {source}: {exc}") from exc
            if "messages" not in tables:
                raise ValueError(f"not a roost backup: {source} has no messages table")
            with self._lock:
                self._conn.commit()
                src_conn.backup(self._conn)
                self._conn.commit()
        finally:
            src_conn.close()
        self.checkpoint()


def _block(d: dict[str, Any]):
    from .models import ContentBlock
    return ContentBlock.from_dict(d)


def _fts_query(q: str) -> str:
    """Turn a free-text query into a safe FTS5 MATCH expression (OR of quoted terms)."""
    terms = [t for t in "".join(c if (c.isalnum() or c in "_- ") else " " for c in q).split() if t]
    if not terms:
        return ""
    quoted = ['"' + t.replace('"', "") + '"' for t in terms[:12]]
    return " OR ".join(quoted)

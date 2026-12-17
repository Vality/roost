"""Optional roost blog: birds draft posts, the operator annotates/approves, export to a
static-site generator.

Lifecycle of an entry:

    pending   — a bird wrote a draft with the `blog_draft` tool; awaiting operator review
    approved  — operator approved (optionally with an annotation); being exported
    published — the markdown file was written under `blog.output_dir` and (if configured)
                the static-site generator command ran; `entry.path` is the file
    rejected  — operator declined the draft

Encouragement: while `blog.enabled`, after `interval_seconds + grace_seconds` without a
new post the birds see a short optional reminder in their prompt (the first bird that
drafts a post satisfies the interval for everyone). It is never mandatory.
"""

from __future__ import annotations

import asyncio
import logging
import re
import shlex
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

from .config import BlogConfig
from .models import parse_ts, utcnow
from .store import Store

log = logging.getLogger("roost.blog")

BLOG_STATUSES = ("pending", "approved", "published", "rejected")


@dataclass
class BlogEntry:
    id: int | None = None
    title: str = ""
    slug: str = ""
    body: str = ""
    author_id: str = ""
    status: str = "pending"
    created_at: str = field(default_factory=utcnow)
    updated_at: str = field(default_factory=utcnow)
    decided_at: str | None = None
    decided_by: str | None = None
    annotation: str = ""
    path: str | None = None
    generator_output: str | None = None
    reject_reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


def slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return s[:60] or "post"


class BlogManager:
    def __init__(self, store: Store, cfg: BlogConfig):
        self.store = store
        self.cfg = cfg
        self._ensure_tables()
        # anchor the first blog interval at the moment the feature is first enabled
        if self.enabled and not self.store.kv_get("blog:since"):
            self.store.kv_set("blog:since", utcnow())

    def _ensure_tables(self) -> None:
        with self.store._lock:
            self.store._conn.executescript("""
            CREATE TABLE IF NOT EXISTS blog_entries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                slug TEXT NOT NULL,
                body TEXT NOT NULL,
                author_id TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                decided_at TEXT,
                decided_by TEXT,
                annotation TEXT NOT NULL DEFAULT '',
                path TEXT,
                generator_output TEXT,
                reject_reason TEXT NOT NULL DEFAULT ''
            );
            CREATE INDEX IF NOT EXISTS idx_blog_status ON blog_entries(status);
            """)
            self.store._conn.commit()

    @property
    def enabled(self) -> bool:
        return bool(self.cfg.enabled)

    def _row(self, r: Any) -> BlogEntry:
        return BlogEntry(id=r["id"], title=r["title"], slug=r["slug"], body=r["body"],
                         author_id=r["author_id"], status=r["status"], created_at=r["created_at"],
                         updated_at=r["updated_at"], decided_at=r["decided_at"],
                         decided_by=r["decided_by"], annotation=r["annotation"], path=r["path"],
                         generator_output=r["generator_output"], reject_reason=r["reject_reason"])

    def get(self, eid: int) -> BlogEntry | None:
        rows = self.store._query("SELECT * FROM blog_entries WHERE id=?", (eid,))
        return self._row(rows[0]) if rows else None

    def list(self, status: str | None = None) -> list[BlogEntry]:
        if status:
            rows = self.store._query("SELECT * FROM blog_entries WHERE status=? ORDER BY id DESC",
                                     (status,))
        else:
            rows = self.store._query("SELECT * FROM blog_entries ORDER BY id DESC")
        return [self._row(r) for r in rows]

    def pending(self) -> list[BlogEntry]:
        rows = self.store._query("SELECT * FROM blog_entries WHERE status='pending' ORDER BY id")
        return [self._row(r) for r in rows]

    def create_draft(self, author_id: str, title: str, body: str) -> BlogEntry:
        """A bird drafts a post. It stays pending until the operator approves it."""
        title = (title or "").strip()[:200] or "Untitled post"
        body = (body or "").strip()
        if not body:
            raise ValueError("a blog draft needs a body")
        base = slugify(title)
        slug = base
        n = 2
        while self.store._query("SELECT 1 FROM blog_entries WHERE slug=?", (slug,)):
            slug = f"{base}-{n}"
            n += 1
        now = utcnow()
        cur = self.store._exec(
            "INSERT INTO blog_entries(title,slug,body,author_id,status,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?)", (title, slug, body, author_id, "pending", now, now))
        self.store.add_event("blog_draft", author_id, entry=cur.lastrowid, title=title)
        return self.get(cur.lastrowid or 0)  # type: ignore[return-value]

    def annotate(self, eid: int, text: str, by: str = "operator") -> BlogEntry | None:
        """Attach the operator's note to an entry (before it is published)."""
        e = self.get(eid)
        if e is None or e.status in ("published", "rejected"):
            return None
        self.store._exec("UPDATE blog_entries SET annotation=?, updated_at=? WHERE id=?",
                         (text.strip()[:4000], utcnow(), eid))
        return self.get(eid)

    def reject(self, eid: int, by: str = "operator", reason: str = "") -> BlogEntry | None:
        e = self.get(eid)
        if e is None or e.status in ("published", "rejected"):
            return None
        self.store._exec(
            "UPDATE blog_entries SET status='rejected', decided_at=?, decided_by=?, "
            "reject_reason=?, updated_at=? WHERE id=?",
            (utcnow(), by, reason[:500], utcnow(), eid))
        self.store.add_event("blog_rejected", e.author_id, entry=eid, by=by)
        return self.get(eid)

    # --- exporting -----------------------------------------------------------------------

    def render_markdown(self, e: BlogEntry, date: datetime | None = None) -> str:
        """Markdown with YAML front matter, ready for a static-site generator."""
        when = date or (parse_ts(e.created_at) if e.created_at else datetime.now(UTC))
        fm: dict[str, Any] = {
            "title": e.title,
            "date": when.astimezone(UTC).isoformat().replace("+00:00", "Z"),
            "slug": e.slug,
            "author": e.author_id,
            "draft": False,
        }
        if e.annotation.strip():
            fm["editor_note"] = e.annotation.strip()
        front = yaml.safe_dump(fm, sort_keys=False, allow_unicode=True).strip()
        body = e.body.strip()
        if e.annotation.strip():
            body += f"\n\n> **Editor's note:** {e.annotation.strip()}\n"
        return f"---\n{front}\n---\n\n# {e.title}\n\n{body}\n"

    async def _run_generator(self) -> tuple[bool, str]:
        cmd = (self.cfg.generator_command or "").strip()
        if not cmd:
            return True, ""
        out_dir = Path(self.cfg.output_dir).expanduser().resolve()
        cwd = out_dir.parent
        try:
            proc = await asyncio.create_subprocess_exec(
                *shlex.split(cmd), cwd=str(cwd), stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT, stdin=asyncio.subprocess.DEVNULL)
            try:
                out_b, _ = await asyncio.wait_for(proc.communicate(), timeout=120)
            except TimeoutError:
                proc.kill()
                return False, "generator timed out after 120s"
            text = (out_b or b"").decode("utf-8", "replace")[-2000:]
            return proc.returncode == 0, text
        except FileNotFoundError:
            return False, f"generator command not found: {shlex.split(cmd)[0]}"
        except Exception as exc:
            return False, f"generator failed: {exc}"

    async def export(self, eid: int) -> tuple[bool, str]:
        """Write the entry's markdown and run the configured generator. Returns (ok, msg)."""
        e = self.get(eid)
        if e is None:
            return False, f"no blog entry #{eid}"
        if e.status not in ("approved", "published"):
            return False, f"entry #{eid} is {e.status}; approve it first"
        out_dir = Path(self.cfg.output_dir).expanduser()
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
            path = out_dir / f"{e.slug}.md"
            path.write_text(self.render_markdown(e), encoding="utf-8")
        except OSError as exc:
            return False, f"could not write the post: {exc}"
        ok, gen_out = await self._run_generator()
        # keep the status approved-but-failed-out, or published when the generator succeeded
        status = "published" if ok else "approved"
        self.store._exec(
            "UPDATE blog_entries SET status=?, path=?, generator_output=?, updated_at=? WHERE id=?",
            (status, str(path), gen_out, utcnow(), eid))
        if ok:
            self.store.add_event("blog_published", e.author_id, entry=eid, path=str(path))
        else:
            log.warning("blog generator failed for entry %s: %s", eid, gen_out)
        return ok, gen_out

    async def approve(self, eid: int, by: str = "operator", annotation: str | None = None) -> tuple[bool, str]:
        """Approve a pending entry (annotating it optionally) and export it."""
        e = self.get(eid)
        if e is None:
            return False, f"no blog entry #{eid}"
        if e.status not in ("pending", "approved"):
            return False, f"entry #{eid} is already {e.status}"
        if annotation is not None and annotation.strip():
            self.annotate(eid, annotation, by=by)
        self.store._exec(
            "UPDATE blog_entries SET status='approved', decided_at=?, decided_by=?, updated_at=? "
            "WHERE id=?", (utcnow(), by, utcnow(), eid))
        self.store.add_event("blog_approved", e.author_id, entry=eid, by=by)
        ok, out = await self.export(eid)
        e2 = self.get(eid)
        if ok:
            where = str(e2.path) if e2 else ""
            msg = f"Published blog entry #{eid} (`{e.slug}.md`) → {where}"
            if (self.cfg.generator_command or "").strip():
                msg += " — static site generator ran successfully"
            return True, msg
        return False, f"Entry #{eid} was approved but export/generator failed: {out[:500]}"

    # --- prompting ---------------------------------------------------------------------

    def _since(self) -> datetime | None:
        raw = self.store.kv_get("blog:since")
        if not raw:
            return None
        try:
            return parse_ts(raw)
        except Exception:
            return None

    def last_post_at(self) -> datetime | None:
        rows = self.store._query(
            "SELECT MAX(created_at) AS m FROM blog_entries WHERE status IN "
            "('pending','approved','published')")
        if rows and rows[0]["m"]:
            try:
                return parse_ts(rows[0]["m"])
            except Exception:
                return None
        return None

    def due(self, now: datetime | None = None) -> bool:
        """True when it is time for the optional blog nudge (interval + grace elapsed)."""
        if not self.enabled:
            return False
        now = (now or datetime.now(UTC)).astimezone(UTC)
        anchor = self.last_post_at()
        if anchor is None:
            since = self._since()
            if since is None:
                return False
            anchor = since
        interval = max(0, int(self.cfg.interval_seconds)) + max(0, int(self.cfg.grace_seconds))
        return (now - anchor) >= timedelta(seconds=interval)

    def seconds_due(self, now: datetime | None = None) -> int | None:
        if not self.enabled:
            return None
        now = (now or datetime.now(UTC)).astimezone(UTC)
        anchor = self.last_post_at() or self._since()
        if anchor is None:
            return None
        interval = int(self.cfg.interval_seconds) + int(self.cfg.grace_seconds)
        remaining = interval - (now - anchor).total_seconds()
        return max(0, int(remaining))

    def prompt_zone(self, now: datetime | None = None) -> str:
        """The reminder shown in birds' prompts when a post is due (empty when not due)."""
        if not self.due(now):
            return ""
        parts = [
            "The roost's blog is due for a new post (it is optional but encouraged). If you have "
            "something worth sharing — a finding, a write-up, an idea — draft a post with the "
            "`blog_draft` tool (title + markdown body). The operator reviews, annotates and "
            "approves every entry before it is published, so nothing goes out unreviewed."
        ]
        if self.cfg.site_url:
            parts.append(f"It is published at {self.cfg.site_url}.")
        n_pending = len(self.pending())
        if n_pending:
            parts.append(f"There {'is' if n_pending == 1 else 'are'} already {n_pending} "
                         "draft(s) awaiting the operator; wait for those rather than duplicating.")
        return "\n".join(parts)

    def note_pending(self, channel: str = "general") -> str:
        """A short message suitable for the chat feed when a draft arrives."""
        p = self.pending()
        if not p:
            return "No blog entries pending."
        return "\n".join(f"- #{e.id} `{e.slug}` by {e.author_id}: {e.title}" for e in p)

    def status(self) -> dict[str, Any]:
        entries = self.list()
        return {
            "enabled": self.enabled,
            "interval_seconds": self.cfg.interval_seconds,
            "grace_seconds": self.cfg.grace_seconds,
            "output_dir": self.cfg.output_dir,
            "generator_command": self.cfg.generator_command,
            "site_url": self.cfg.site_url,
            "due": self.due(),
            "seconds_until_due": self.seconds_due(),
            "last_post_at": self.last_post_at().isoformat() if self.last_post_at() else None,
            "counts": {s: sum(1 for e in entries if e.status == s) for s in BLOG_STATUSES},
            "pending": [e.to_dict() for e in entries if e.status == "pending"],
        }

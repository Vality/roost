"""Borrowed SSH keys: run commands on a remote host the operator configured.

The key file normally lives outside the birds' account (e.g. the operator's
`~/.ssh/id_ed25519`); the roost process can read it only through the operator's
approval, and the key material is passed to `ssh` via a named pipe/temporary file
that the bird never sees. Every request needs a user approval:

- one-off:  `approve(host, seconds=0)` -> approve a single command
- window:   `approve(host, seconds=N)` -> the host is approved for N seconds

Commands are delivered asynchronously: `ssh_run` submits the command, the approval
gate is checked, and the command runs as a background task whose output is stored
in `background_tasks` (the bird picks it up with `bgtask_list` next activation).
"""

from __future__ import annotations

import asyncio
import logging
import os
import tempfile
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from .config import SshConfig
from .models import BackgroundTask, utcnow
from .store import Store

log = logging.getLogger("roost.ssh")


@dataclass
class SshHost:
    name: str
    host: str
    user: str | None = None
    port: int = 22
    key_path: str | None = None
    description: str = ""

    def target(self) -> str:
        base = f"{self.user}@{self.host}" if self.user else self.host
        return base

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "host": self.host, "user": self.user, "port": self.port,
                "description": self.description, "has_key": bool(self.key_path)}


@dataclass
class ApprovalRequest:
    id: int
    host: str
    command: str
    bird_id: str
    status: str = "pending"  # pending | approved | denied | expired
    created_at: str = field(default_factory=utcnow)
    decided_at: str | None = None
    decided_by: str | None = None
    # seconds of access granted (0 = one-off); None = not decided
    seconds: int | None = None
    expires_at: str | None = None
    reason: str = ""


class SshManager:
    """Hosts, approvals, and the borrowed-key ssh command runner."""

    def __init__(self, store: Store, cfg: SshConfig):
        self.store = store
        self.cfg = cfg
        self.hosts: dict[str, SshHost] = {}
        for h in cfg.hosts or []:
            try:
                hh = SshHost(name=str(h.get("name") or h.get("host")), host=str(h.get("host")),
                             user=h.get("user"), port=int(h.get("port", 22)),
                             key_path=h.get("key_path") or h.get("identity_file"),
                             description=str(h.get("description", "")))
                self.hosts[hh.name] = hh
            except Exception:
                log.warning("bad ssh host config entry: %r", h)
        self._ensure_tables()

    def _ensure_tables(self) -> None:
        with self.store._lock:
            self.store._conn.executescript("""
            CREATE TABLE IF NOT EXISTS ssh_approvals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                host TEXT NOT NULL,
                command TEXT NOT NULL,
                bird_id TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL,
                decided_at TEXT,
                decided_by TEXT,
                seconds INTEGER,
                expires_at TEXT,
                reason TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS ssh_windows (
                host TEXT PRIMARY KEY,
                expires_at TEXT NOT NULL,
                granted_by TEXT
            );
            """)
            self.store._conn.commit()

    @property
    def enabled(self) -> bool:
        return bool(self.cfg.enabled and self.hosts)

    # --- approvals ---------------------------------------------------------------------

    def request(self, host: str, command: str, bird_id: str) -> ApprovalRequest:
        """Create a pending approval request for one command on one host."""
        if host not in self.hosts:
            raise KeyError(f"unknown ssh host {host!r}; hosts: {', '.join(self.hosts) or '(none)'}")
        cur = self.store._exec(
            "INSERT INTO ssh_approvals(host,command,bird_id,status,created_at) VALUES(?,?,?,?,?)",
            (host, command, bird_id, "pending", utcnow()))
        return self.get(cur.lastrowid or 0)  # type: ignore[return-value]

    def _row(self, r) -> ApprovalRequest:
        return ApprovalRequest(id=r["id"], host=r["host"], command=r["command"], bird_id=r["bird_id"],
                               status=r["status"], created_at=r["created_at"],
                               decided_at=r["decided_at"], decided_by=r["decided_by"],
                               seconds=r["seconds"], expires_at=r["expires_at"], reason=r["reason"])

    def get(self, req_id: int) -> ApprovalRequest | None:
        rows = self.store._query("SELECT * FROM ssh_approvals WHERE id=?", (req_id,))
        return self._row(rows[0]) if rows else None

    def list_pending(self) -> list[ApprovalRequest]:
        rows = self.store._query("SELECT * FROM ssh_approvals WHERE status='pending' ORDER BY id")
        return [self._row(r) for r in rows]

    def list_recent(self, limit: int = 50) -> list[ApprovalRequest]:
        rows = self.store._query("SELECT * FROM ssh_approvals ORDER BY id DESC LIMIT ?", (limit,))
        return [self._row(r) for r in rows]

    def approve(self, req_id: int, by: str = "operator", seconds: int = 0) -> ApprovalRequest | None:
        """Approve a pending request: `seconds` 0 -> one-off; >0 -> a time window for the host."""
        req = self.get(req_id)
        if req is None or req.status != "pending":
            return None
        now = datetime.now(UTC)
        expires = (now + timedelta(seconds=seconds)).isoformat().replace("+00:00", "Z") if seconds else None
        self.store._exec(
            "UPDATE ssh_approvals SET status='approved', decided_at=?, decided_by=?, seconds=?, "
            "expires_at=? WHERE id=?", (utcnow(), by, seconds, expires, req_id))
        if seconds and seconds > 0:
            self.store._exec(
                "INSERT INTO ssh_windows(host,expires_at,granted_by) VALUES(?,?,?) "
                "ON CONFLICT(host) DO UPDATE SET expires_at=excluded.expires_at, "
                "granted_by=excluded.granted_by", (req.host, expires, by))
        self.store.add_event("ssh_approved", None, request=req_id, host=req.host, seconds=seconds,
                             by=by)
        return self.get(req_id)

    def deny(self, req_id: int, by: str = "operator", reason: str = "") -> ApprovalRequest | None:
        req = self.get(req_id)
        if req is None or req.status != "pending":
            return None
        self.store._exec("UPDATE ssh_approvals SET status='denied', decided_at=?, decided_by=?, "
                         "reason=? WHERE id=?", (utcnow(), by, reason[:300], req_id))
        self.store.add_event("ssh_denied", None, request=req_id, host=req.host, by=by)
        return self.get(req_id)

    def window_active(self, host: str) -> bool:
        rows = self.store._query("SELECT expires_at FROM ssh_windows WHERE host=?", (host,))
        if not rows:
            return False
        try:
            from .models import parse_ts
            return parse_ts(rows[0]["expires_at"]) > datetime.now(UTC)
        except Exception:
            return False

    def window_remaining(self, host: str) -> int:
        rows = self.store._query("SELECT expires_at FROM ssh_windows WHERE host=?", (host,))
        if not rows:
            return 0
        try:
            from .models import parse_ts
            return max(0, int((parse_ts(rows[0]["expires_at"]) - datetime.now(UTC)).total_seconds()))
        except Exception:
            return 0

    def can_run(self, host: str) -> bool:
        return self.window_active(host)

    # --- the command runner ------------------------------------------------------------

    def build_ssh_command(self, h: SshHost, remote_command: str, key_path: str | None) -> list[str]:
        argv = ["ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new",
                "-o", "ConnectTimeout=15", "-p", str(h.port)]
        if key_path:
            argv += ["-i", key_path, "-o", "IdentitiesOnly=yes"]
        argv += [h.target(), remote_command]
        return argv

    async def run(self, host: str, command: str, *, bird_id: str, timeout: int | None = None,
                  cwd: str | None = None, on_exit: Any = None) -> dict[str, Any]:
        """Run `command` on `host` with the borrowed key, asynchronously (background).

        The key file is read by this trusted code path and handed to `ssh -i <copy>`;
        the copy is a 0600 temporary file removed when the command finishes. The bird
        never sees the key. Returns {task_id, pid}; the outcome lands in background_tasks.
        """
        if host not in self.hosts:
            raise KeyError(f"unknown ssh host {host!r}")
        h = self.hosts[host]
        timeout = int(timeout or self.cfg.timeout_seconds)
        key_copy: str | None = None
        key_dir: str | None = None
        if h.key_path:
            if not os.path.exists(h.key_path):
                raise FileNotFoundError(f"the ssh key for {host} is not readable by the roost")
            # L4: copy the key into a private 0700 temp dir (not world-traversable /tmp
            # directly), file mode 0600; both are removed in the finally below
            key_dir = tempfile.mkdtemp(prefix="roost-ssh-")
            os.chmod(key_dir, 0o700)
            key_copy = os.path.join(key_dir, "key")
            fd = os.open(key_copy, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.close(fd)
            with open(h.key_path, "rb") as src, open(key_copy, "wb") as dst:
                dst.write(src.read())
        argv = self.build_ssh_command(h, command, key_copy)
        row = self.store.add_bgtask(BackgroundTask(bird_id=bird_id, channel="general",
                                                   command=f"ssh {host}: {command}", status="running"))

        async def _run():
            proc = await asyncio.create_subprocess_exec(
                *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
                stdin=asyncio.subprocess.DEVNULL)
            try:
                out_b, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
                rc = proc.returncode
                timed_out = False
            except TimeoutError:
                proc.kill()
                out_b, _ = await proc.communicate()
                rc = -1
                timed_out = True
            finally:
                if key_copy:
                    try:
                        os.unlink(key_copy)
                    except OSError:
                        pass
                if key_dir:
                    try:
                        os.rmdir(key_dir)
                    except OSError:
                        pass
            tail = (out_b or b"").decode("utf-8", "replace")[-self.cfg.max_output_chars:]
            if timed_out:
                tail = f"[timed out after {timeout}s]\n" + tail
            self.store.update_bgtask(row.id, status="done" if rc == 0 and not timed_out else "failed",
                                     output_tail=tail, finished_at=utcnow())
            if on_exit is not None:
                await on_exit(rc, tail, timed_out)

        task = asyncio.create_task(_run())
        return {"ok": True, "task_id": row.id, "host": host, "timeout": timeout,
                "_task": task}

    def status(self) -> dict[str, Any]:
        return {"enabled": self.enabled,
                "hosts": [h.to_dict() for h in self.hosts.values()],
                "pending": [r.__dict__ for r in self.list_pending()],
                "windows": {h: self.window_remaining(h) for h in self.hosts
                            if self.window_active(h)}}

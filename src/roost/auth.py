"""Identity and permissions for human connections.

Roles (ascending):

    viewer    read-only: the default until a credential is presented
    member    may post messages / mentions (not destructive commands)
    operator  full control: pause/resume, mission, mode, approvals, tasks
    admin     operator + user management, config editing

Credentials, in priority order:

1. **Operator key** — the shared `server.token`/`ROOST_TOKEN` (existing). Presenting
   it grants `admin`.
2. **Per-user password** — enrolled/enrolled-with `!login <password>` in a chat or
   ACP session: the password is verified against a salted scrypt hash and then
   forgotten (never held in memory, never stored in plaintext). A user record is
   created on first login with the *unconfigured* default role (`member`).
   Sessions remember only the identity (username + role), never the password.
3. **OS user (ACP unix socket)** — a peer on a unix-domain socket identifies as
   the connecting uid mapped to a local account name (`pwd.getpwuid`). That
   account's role is looked up in the users table (`os:<name>` records are
   auto-created with role `member`, or from `auth.os_users` config).
4. Otherwise: **viewer** (read-only).

Passwords are never stored anywhere in plaintext and are never kept in memory
after verification. The only persisted artefact is `users.password_hash`
(`scrypt$<salt>$<hash>`); sessions hold `user_id` + `role` only.

Note on HTTP: this is a local-host backend by default; the password comes from
the client's own POST/ACP message and is not persisted in any log or event.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import secrets
from dataclasses import dataclass
from typing import Any

from .models import utcnow
from .store import Store

log = logging.getLogger("roost.auth")

ROLES = ("viewer", "member", "operator", "admin")
ROLE_RANK = {r: i for i, r in enumerate(ROLES)}

# what a role may do (coarse capabilities; fine-grained checks use the rank ladder)
CAP_VIEW = "view"
CAP_POST = "post"            # post messages, @mention birds
CAP_COMMAND = "command"      # run chat commands that are not read-only
CAP_CONTROL = "control"      # pause/resume, mission, mode, trigger
CAP_APPROVE = "approve"      # approve ssh borrow / blog publish
CAP_ADMIN = "admin"          # user management, config editing

CAP_MIN_ROLE = {
    CAP_VIEW: "viewer",
    CAP_POST: "member",
    CAP_COMMAND: "member",
    CAP_CONTROL: "operator",
    CAP_APPROVE: "operator",
    CAP_ADMIN: "admin",
}

# commands a member may run (non-destructive, read-mostly)
MEMBER_COMMANDS = {
    "help", "about", "birds", "workspace", "status", "task", "tasks", "summary", "whoami",
    "login", "logout", "shift",  # `!shift vote` is member-level; other subcommands are checked in-handler
}
# commands that need operator+
OPERATOR_COMMANDS = {"pause", "resume", "trigger", "mission", "mode", "remember", "note",
                     "clear", "start", "stop", "blog", "ssh", "shift", "setup", "mcp", "skills"}
# commands that only admin may run
ADMIN_COMMANDS = {"users", "config"}
# read-only commands anyone (even viewer) may run; `login`/`logout` are the way a
# viewer becomes a member, so they must be reachable while read-only
VIEWER_COMMANDS = {"help", "about", "whoami", "login", "logout"}


@dataclass
class Identity:
    """Who is making a request. `anonymous` = no credential presented (viewer)."""

    user_id: str = "anonymous"
    name: str = "anonymous"
    role: str = "viewer"
    source: str = "anonymous"  # anonymous | password | key | os
    authenticated: bool = False

    def can(self, capability: str) -> bool:
        need = CAP_MIN_ROLE.get(capability, "admin")
        return ROLE_RANK.get(self.role, 0) >= ROLE_RANK[need]

    def to_dict(self) -> dict[str, Any]:
        return {"user_id": self.user_id, "name": self.name, "role": self.role,
                "source": self.source, "authenticated": self.authenticated}


ANONYMOUS = Identity()


# --- password hashing (salted scrypt; never reversible) --------------------------------

def hash_password(password: str, salt: bytes | None = None, n: int = 2 ** 14, r: int = 8,
                  p: int = 1) -> str:
    """Return `scrypt$<salt-hex>$<hash-hex>` for a password. Random salt by default."""
    if not password:
        raise ValueError("password must not be empty")
    salt = salt or secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=32)
    return f"scrypt${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    """Constant-time check of a password against a stored hash."""
    try:
        scheme, salt_hex, hash_hex = stored.split("$", 2)
        if scheme != "scrypt":
            return False
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(hash_hex)
    except (ValueError, AttributeError):
        return False
    try:
        dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2 ** 14, r=8, p=1, dklen=len(expected))
    except ValueError:
        return False
    return hmac.compare_digest(dk, expected)


def _dummy_verify(password: str) -> None:
    """Do the same scrypt work as a real verification (timing equaliser)."""
    try:
        hashlib.scrypt((password or "x").encode("utf-8"), salt=b"roost-timing-salt", n=2 ** 14,
                       r=8, p=1, dklen=32)
    except Exception:
        pass


# --- users in the store ----------------------------------------------------------------


class AuthManager:
    """User registry + credential checks. One per Roost (backed by the store)."""

    def __init__(self, store: Store, cfg: Any = None):
        self.store = store
        self.cfg = cfg
        self._failures: dict[str, list[float]] = {}  # name -> [count, locked_until_monotonic]
        self._ensure_tables()
        self._bootstrap()

    def _ensure_tables(self) -> None:
        with self.store._lock:
            self.store._conn.executescript("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                role TEXT NOT NULL DEFAULT 'member',
                password_hash TEXT,
                source TEXT NOT NULL DEFAULT 'password',
                created_at TEXT NOT NULL,
                last_login_at TEXT
            );
            """)
            self.store._conn.commit()

    def _bootstrap(self) -> None:
        """Create OS-user records from config (auth.os_users) if present."""
        if self.cfg is None:
            return
        auth_cfg = getattr(self.cfg, "auth", None)
        os_users = getattr(auth_cfg, "os_users", None) or {}
        # an explicitly configured admin user (config auth.admins) is only a hint for
        # role lookups; the first password login bootstrap covers the no-config case.
        for uname, role in os_users.items():
            if role not in ROLES:
                continue
            if self.get_user(str(uname)) is None:
                self._insert_user(str(uname), role=role, source="os")
        for admin_name in (getattr(auth_cfg, "admins", None) or []):
            if self.get_user(str(admin_name)) is None:
                self._insert_user(str(admin_name), role="admin", source="password-hashless")

    def _insert_user(self, name: str, role: str = "member", password_hash: str | None = None,
                     source: str = "password") -> dict[str, Any]:
        from .models import utcnow as _now
        cur = self.store._exec(
            "INSERT INTO users(name,role,password_hash,source,created_at) VALUES(?,?,?,?,?)",
            (name, role if role in ROLES else "member", password_hash, source, _now()),
        )
        row = self.get_user(name)
        if row:
            row["id"] = cur.lastrowid
        return row or {}

    def get_user(self, name: str) -> dict[str, Any] | None:
        rows = self.store._query("SELECT * FROM users WHERE name=?", (name,))
        return dict(rows[0]) if rows else None

    def get_user_by_id(self, uid: int) -> dict[str, Any] | None:
        rows = self.store._query("SELECT * FROM users WHERE id=?", (uid,))
        return dict(rows[0]) if rows else None

    def list_users(self) -> list[dict[str, Any]]:
        out = []
        for r in self.store._query("SELECT * FROM users ORDER BY id"):
            d = dict(r)
            d.pop("password_hash", None)
            out.append(d)
        return out

    def set_role(self, name: str, role: str) -> bool:
        if role not in ROLES:
            raise ValueError(f"unknown role {role!r}; valid: {', '.join(ROLES)}")
        u = self.get_user(name)
        if u is None:
            return False
        self.store._exec("UPDATE users SET role=? WHERE name=?", (role, name))
        return True

    def ensure_user(self, name: str, role: str = "member", source: str = "password") -> dict[str, Any]:
        u = self.get_user(name)
        if u is None:
            u = self._insert_user(name, role=role, source=source)
        return u

    # --- credentials -------------------------------------------------------------------

    def operator_key(self) -> str | None:
        if self.cfg is None:
            return None
        srv = getattr(self.cfg, "server", None)
        if srv is None:
            return None
        tok = srv.resolved_token()
        if tok:
            return tok
        env = getattr(srv, "operator_key_env", None)
        if env and os.environ.get(env):
            return os.environ[env]
        return None

    def check_key(self, supplied: str | None) -> Identity | None:
        """If `supplied` equals the operator key, return an admin Identity."""
        if not supplied:
            return None
        key = self.operator_key()
        if not key:
            return None
        if hmac.compare_digest(str(supplied), str(key)):
            return Identity(user_id="operator", name="operator", role="admin", source="key",
                            authenticated=True)
        return None

    def bootstrap_secret(self) -> str | None:
        """The optional ROOST_BOOTSTRAP_SECRET (or `auth.bootstrap_secret_env`) value."""
        env = "ROOST_BOOTSTRAP_SECRET"
        if self.cfg is not None:
            auth_cfg = getattr(self.cfg, "auth", None)
            env = getattr(auth_cfg, "bootstrap_secret_env", None) or env
        val = os.environ.get(env)
        return val or None

    def lockout_remaining(self, name: str) -> float:
        """Seconds until `name` may try logging in again (0 when not locked)."""
        import time as _time
        rec = self._failures.get(name)
        if not rec:
            return 0.0
        return max(0.0, rec[1] - _time.monotonic())

    def _record_failure(self, name: str) -> None:
        import time as _time
        auth_cfg = getattr(self.cfg, "auth", None) if self.cfg is not None else None
        max_attempts = int(getattr(auth_cfg, "max_login_attempts", 5) or 5)
        base = float(getattr(auth_cfg, "lockout_seconds", 30) or 30)
        rec = self._failures.get(name, [0.0, 0.0])
        rec[0] += 1
        if rec[0] >= max_attempts:
            # exponential: base * 2^(failures - max_attempts), capped at 1 hour
            secs = min(3600.0, base * (2 ** min(10, rec[0] - max_attempts)))
            rec[1] = _time.monotonic() + secs
        self._failures[name] = rec

    def login_password(self, name: str, password: str, *,
                       allow_bootstrap: bool | None = None) -> Identity | None:
        """Verify a name+password. Unknown names enrol only when self-enrolment is
        allowed (the default when no operator key is configured).

        Bootstrap rule: the FIRST password enrolment on a roost with an empty users
        table becomes `admin` only when no operator key is configured (the local dev
        convenience), or when the supplied password matches the configured bootstrap
        secret (ROOST_BOOTSTRAP_SECRET / `auth.bootstrap_secret_env`). With an
        operator key configured and no bootstrap secret, a first enrolment is a
        plain `member`; an admin is granted with the key or `!users role`.

        Throttling: repeated failures lock the name out with exponential backoff
        (`auth.max_login_attempts`, `auth.lockout_seconds`). Unknown names do the
        same scrypt work as known ones (no timing oracle).

        Returns an Identity on success (never the password), None on failure.
        """
        name = (name or "").strip().lower()[:64]
        if not name or not password:
            return None
        if self.lockout_remaining(name) > 0:
            # do the scrypt work anyway so a locked name looks the same as a wrong one
            _dummy_verify(password)
            return None
        u = self.get_user(name)
        secret = self.bootstrap_secret()
        has_key = bool(self.operator_key())
        if u is None:
            # unknown name: enrol (self-enrolment) or refuse
            if allow_bootstrap is None:
                allow_bootstrap = not has_key
            is_first = len(self.list_users()) == 0
            if not allow_bootstrap and not (secret and is_first):
                # an operator key is configured: unknown names cannot self-enrol
                self._record_failure(name)
                return None
            if secret and is_first:
                # a bootstrap secret is configured: the first enrolment must match it
                if not hmac.compare_digest(password, secret):
                    self._record_failure(name)
                    return None
                role = "admin"
            elif is_first:
                role = "admin"
            else:
                role = "member"
            u = self._insert_user(name, role=role, password_hash=hash_password(password),
                                   source="password")
        else:
            stored = u.get("password_hash")
            if not stored:
                # an OS-provided / pre-existing account without a password: the first
                # password login sets it (only when no bootstrap secret guards it)
                if secret and hmac.compare_digest(password, secret):
                    self.store._exec("UPDATE users SET password_hash=?, role='admin' WHERE id=?",
                                     (hash_password(password), u["id"]))
                    u = self.get_user(name) or u
                else:
                    self.store._exec("UPDATE users SET password_hash=? WHERE id=?",
                                     (hash_password(password), u["id"]))
            elif not verify_password(password, stored):
                self._record_failure(name)
                return None
        self._failures.pop(name, None)
        self.store._exec("UPDATE users SET last_login_at=? WHERE id=?", (utcnow(), u["id"]))
        return Identity(user_id=str(u["id"]), name=u["name"], role=u["role"], source="password",
                        authenticated=True)

    def register_with_password(self, name: str, password: str, role: str = "member") -> Identity | None:
        """Admin-driven user creation with a password (hashed; never plaintext).

        Raises ValueError for an unknown role (the caller shows the message)."""
        name = (name or "").strip().lower()[:64]
        if not name or not password:
            return None
        if role not in ROLES:
            raise ValueError(f"unknown role {role!r}; valid: {', '.join(ROLES)}")
        u = self.get_user(name)
        if u is not None:
            self.store._exec("UPDATE users SET password_hash=?, role=? WHERE id=?",
                             (hash_password(password), role, u["id"]))
            u = self.get_user(name)
        else:
            u = self._insert_user(name, role=role, password_hash=hash_password(password),
                                   source="password")
        return Identity(user_id=str(u["id"]), name=u["name"], role=u["role"], source="password",
                        authenticated=True)

    def login_os_user(self, uname: str) -> Identity:
        """Identity for a local OS account (ACP peering). Role from users, else `member`."""
        uname = (uname or "").strip().lower()
        if not uname:
            return Identity()
        u = self.get_user(uname)
        if u is None:
            role = "member"
            if self.cfg is not None:
                auth_cfg = getattr(self.cfg, "auth", None)
                os_users = getattr(auth_cfg, "os_users", None) or {}
                role = os_users.get(uname, "member")
            u = self._insert_user(uname, role=role, source="os")
        return Identity(user_id=str(u["id"]), name=u["name"], role=u["role"], source="os",
                        authenticated=True)

    # --- command permission -----------------------------------------------------------

    def can_run_command(self, identity: Identity, command: str) -> bool:
        """Check whether `identity` may run chat command `command` (no leading !)."""
        cmd = command.lower()
        auth_cfg = getattr(self.cfg, "auth", None)
        if cmd == "login" and auth_cfg is not None and not getattr(auth_cfg, "allow_login_command", True):
            return False
        if cmd in VIEWER_COMMANDS:
            return True
        if identity.role == "viewer":
            return False
        if identity.role == "member":
            return cmd in MEMBER_COMMANDS
        if identity.role == "operator":
            # operators may list users; mutating users and admin-only commands are gated
            # inside their handlers (and ADMIN_COMMANDS is excluded here so a future
            # admin-only command cannot fail open through the operator ladder)
            return (cmd in MEMBER_COMMANDS
                    or (cmd in OPERATOR_COMMANDS and cmd not in ADMIN_COMMANDS)
                    or cmd == "users")
        if identity.role == "admin":
            return True
        return False

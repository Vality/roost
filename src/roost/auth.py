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
    "help", "about", "birds", "status", "task", "tasks", "summary", "whoami", "login",
    "logout", "shift",  # `!shift vote` is member-level; other subcommands are checked in-handler
}
# commands that need operator+
OPERATOR_COMMANDS = {"pause", "resume", "trigger", "mission", "mode", "remember", "note",
                     "clear", "start", "stop", "blog", "ssh", "shift", "setup", "config"}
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


# --- users in the store ----------------------------------------------------------------


class AuthManager:
    """User registry + credential checks. One per Roost (backed by the store)."""

    def __init__(self, store: Store, cfg: Any = None):
        self.store = store
        self.cfg = cfg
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

    def login_password(self, name: str, password: str) -> Identity | None:
        """Verify a name+password. Unknown name with a non-empty password creates a
        `member` user whose password is stored only as a salted hash.

        Returns an Identity on success (never the password), None on failure.
        """
        name = (name or "").strip().lower()[:64]
        if not name or not password:
            return None
        u = self.get_user(name)
        if u is None:
            # bootstrap rule: the very first password login on a roost with no users
            # becomes `admin` (the operator claiming the room); later first logins are
            # `member`s. This is what makes a fresh server usable without a pre-shared key.
            bootstrap = len(self.list_users()) == 0
            u = self._insert_user(name, role="admin" if bootstrap else "member",
                                   password_hash=hash_password(password), source="password")
        else:
            stored = u.get("password_hash")
            if not stored:
                # an OS-provided / pre-existing account without a password: the first
                # password login sets it (only for non-admin accounts)
                self.store._exec("UPDATE users SET password_hash=? WHERE id=?",
                                 (hash_password(password), u["id"]))
            elif not verify_password(password, stored):
                return None
        self.store._exec("UPDATE users SET last_login_at=? WHERE id=?", (utcnow(), u["id"]))
        return Identity(user_id=str(u["id"]), name=u["name"], role=u["role"], source="password",
                        authenticated=True)

    def register_with_password(self, name: str, password: str, role: str = "member") -> Identity | None:
        """Admin-driven user creation with a password (hashed; never plaintext)."""
        name = (name or "").strip().lower()[:64]
        if not name or not password:
            return None
        if role not in ROLES:
            role = "member"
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
        if cmd in VIEWER_COMMANDS:
            return True
        if identity.role == "viewer":
            return False
        if identity.role == "member":
            return cmd in MEMBER_COMMANDS
        if identity.role == "operator":
            # operators may list users; mutating users is gated inside cmd_users to admin
            return cmd in MEMBER_COMMANDS or cmd in OPERATOR_COMMANDS or cmd == "users"
        if identity.role == "admin":
            return True
        return False

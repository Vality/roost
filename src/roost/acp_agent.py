"""ACP (Agent Client Protocol) endpoint over stdio.

Implements the `Agent` interface from the `agent-client-protocol` SDK: an editor
or harness client launches `roost acp` as a subprocess, calls initialize,
new_session, prompt and cancel, and receives `session/update` notifications as
the room's birds produce messages and tool activity.

ACP sessions share the same room/feed as the HTTP API: a prompt posts a human
message to the channel bound to that session; the triggered bird(s) run; their
feed messages are streamed back as agent_message_chunk / agent_thought_chunk /
tool_call updates.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass
from typing import Any

from .core import Roost
from .models import ContentBlock

log = logging.getLogger("roost.acp")

try:  # the SDK is a hard dependency, but keep imports resilient for docs/tests
    import acp
    from acp import AgentSideConnection
    from acp.schema import (
        AgentCapabilities,
        AgentMessageChunk,
        AgentThoughtChunk,
        AvailableCommand,
        AvailableCommandsUpdate,
        InitializeResponse,
        NewSessionResponse,
        PromptCapabilities,
        PromptResponse,
        TextContentBlock,
        ToolCallStart,
    )
except Exception:  # pragma: no cover
    acp = None  # type: ignore


@dataclass
class AcpSession:
    session_id: str
    cwd: str
    channel: str = "general"
    # ids of birds currently being awaited for this session's prompts
    waiting_bird: str | None = None
    last_message_id: int = 0
    # event queue consumed by the prompt loop
    update_sent: int = 0
    # the human's identity for this session (viewer until logged in / keyed / OS user)
    identity: Any = None

    def __post_init__(self):
        if self.identity is None:
            from .auth import ANONYMOUS
            self.identity = ANONYMOUS


def _block_from_acp(block: Any) -> ContentBlock | None:
    """Convert an ACP prompt content block into a Roost ContentBlock."""
    btype = getattr(block, "type", None) or (block.get("type") if isinstance(block, dict) else None)
    if isinstance(block, dict):
        d = block
    else:
        d = block.model_dump() if hasattr(block, "model_dump") else {}
    if btype == "text":
        return ContentBlock(type="text", text=str(d.get("text", "")))
    if btype == "image":
        return ContentBlock(type="image", data=d.get("data"), mime_type=d.get("mimeType") or d.get("mime_type"))
    if btype == "audio":
        return ContentBlock(type="audio", data=d.get("data"), mime_type=d.get("mimeType") or d.get("mime_type"))
    if btype == "resource_link" or btype == "resource":
        res = d.get("resource") or d
        return ContentBlock(type="text", text=str(res.get("text") or res.get("uri") or ""))
    return None


class RoostAcpAgent:
    """The ACP `Agent` implementation bound to one Roost."""

    def __init__(self, roost: Roost, client_identity: Any = None,
                 peer_uid_verified: bool = False):
        self.roost = roost
        # True only when the transport established the peer's uid from the kernel
        # (SO_PEERCRED on the unix socket). A client-supplied `osUser` meta is only
        # trusted when the peer uid was verified — never over stdio.
        self.peer_uid_verified = peer_uid_verified
        self.conn: Any = None
        self.sessions: dict[str, AcpSession] = {}
        self._session_tasks: dict[str, asyncio.Task] = {}
        self._events: dict[str, asyncio.Queue] = {}
        self._feed_subscribed = False
        self._last_emitted_msg_id = 0
        # identity of the ACP client: from `initialize` _meta key, the OS user of the
        # connection, or a session's `!login`. Default: anonymous viewer (read-only).
        self._client_identity: Any = client_identity

    # --- ACP lifecycle ----------------------------------------------------------------

    def on_connect(self, conn: Any) -> None:
        """Called by the SDK when the connection is wired; keep it for session updates."""
        self.conn = conn

    async def initialize(self, protocol_version: int | str = 1,
                         client_capabilities: Any = None, client_info: Any = None,
                         meta: dict[str, Any] | None = None, **kwargs: Any) -> Any:
        # Identify the client: `_meta` may carry {key, user, osUser}. A key -> admin;
        # otherwise an OS-user identity; otherwise viewer (read-only until !login).
        m = meta if isinstance(meta, dict) else kwargs.get("_meta") or {}
        if isinstance(m, dict):
            key = m.get("key") or m.get("token") or m.get("roost_key")
            by_key = self.roost.auth.check_key(str(key)) if key else None
            if by_key is not None:
                self._client_identity = by_key
            elif (m.get("osUser") or m.get("user")) and self.peer_uid_verified:
                # H2: only a transport-verified peer uid may claim an OS identity
                self._client_identity = self.roost.auth.login_os_user(
                    str(m.get("osUser") or m.get("user")))
        if self._client_identity is None:
            from .auth import ANONYMOUS
            self._client_identity = ANONYMOUS
        return InitializeResponse(
            protocol_version=int(protocol_version) if str(protocol_version).isdigit() else 1,
            agent_capabilities=AgentCapabilities(
                load_session=False,
                prompt_capabilities=PromptCapabilities(image=True, audio=True,
                                                       embedded_context=False),
            ),
            agent_info=None,
        )

    async def new_session(self, cwd: str, additional_directories: list[str] | None = None,
                          mcp_servers: Any = None, system_prompt: Any = None,
                          config_options: Any = None, **kwargs: Any) -> Any:
        sid = f"roost-{uuid.uuid4().hex[:12]}"
        # A session is bound to the `general` channel by default; a cwd matching a
        # configured channel's cwd selects that channel instead.
        channel = "general"
        for c in self.roost.cfg.channels:
            if c.cwd and c.cwd == cwd:
                channel = c.id
                break
        self.sessions[sid] = AcpSession(session_id=sid, cwd=cwd, channel=channel,
                                        identity=self._client_identity)
        self._events[sid] = asyncio.Queue()
        self._ensure_feed_subscription()
        session = self.sessions[sid]
        session.last_message_id = self.roost.store.message_watermark()
        # advertise available commands
        await self._send_commands(sid)
        return NewSessionResponse(session_id=sid)

    async def prompt(self, session_id: str, prompt: list[Any], **kwargs: Any) -> Any:
        session = self.sessions.get(session_id)
        if session is None:
            # tolerate clients that prompt a fresh id: create a session on the fly
            session = AcpSession(session_id=session_id, cwd=kwargs.get("cwd", "."),
                                 identity=self._client_identity)
            self.sessions[session_id] = session
            self._events[session_id] = asyncio.Queue()
            self._ensure_feed_subscription()
        text_parts: list[str] = []
        content: list[ContentBlock] = []
        for blk in prompt or []:
            cb = _block_from_acp(blk)
            if cb is None:
                continue
            content.append(cb)
            if cb.type == "text" and cb.text:
                text_parts.append(cb.text)
        text = "\n".join(p for p in text_parts if p).strip()
        if not text and content:
            text = "[multimodal message]"
        q = self._events[session_id]
        # drain stale events
        while not q.empty():
            try:
                q.get_nowait()
            except asyncio.QueueEmpty:
                break
        out = await self.roost.post_message(text, channel=session.channel, content=content or None,
                                            author=session.identity.name,
                                            identity=session.identity, session_key=session_id)
        # a successful !login rebinds the session identity (the password is already gone)
        if out.get("command", "").lower() == "!login" and session.identity.role == "viewer":
            session.identity = self.roost.identity_for(session_id)
        triggered = out.get("triggered") or []
        # A command returns a reply directly — stream it as the agent message
        if out.get("command"):
            if out.get("reply"):
                await self._send_chunk(session_id, "agent_message_chunk", out["reply"])
            return PromptResponse(stop_reason="end_turn")
        # Wait for the triggered bird(s) to finish their activation, streaming activity as it arrives.
        if triggered:
            await self._wait_for_birds(session_id, triggered, timeout=self._await_timeout())
        # Also stream anything the birds posted further (e.g. triggered each other) for a short beat.
        await self._flush_feed(session_id)
        return PromptResponse(stop_reason="end_turn")

    async def cancel(self, session_id: str, **kwargs: Any) -> None:
        session = self.sessions.get(session_id)
        if session and session.waiting_bird:
            self.roost.runner.request_cancel(session.waiting_bird)

    # --- helpers ----------------------------------------------------------------------

    def _await_timeout(self) -> float:
        return max(5.0, float(self.roost.cfg.run.activation_seconds) + 15.0)

    def _ensure_feed_subscription(self) -> None:
        if self._feed_subscribed:
            return
        self._feed_subscribed = True

        def cb(ev: dict[str, Any]):
            if ev.get("kind") == "message":
                m = ev.get("message") or {}
                try:
                    mid = int(m.get("id") or 0)
                except (TypeError, ValueError):
                    mid = 0
                if mid <= self._last_emitted_msg_id:
                    return
                self._last_emitted_msg_id = mid
                # put on every session queue; prompt loops filter by channel
                for _sid, q in self._events.items():
                    try:
                        q.put_nowait(("message", m))
                    except asyncio.QueueFull:
                        pass
            elif ev.get("kind") == "activity":
                for _sid, q in self._events.items():
                    try:
                        q.put_nowait(("activity", ev))
                    except asyncio.QueueFull:
                        pass

        self.roost.subscribe(cb)

    async def _send_chunk(self, session_id: str, kind: str, text: str, **meta: Any) -> None:
        if self.conn is None:
            return
        try:
            if kind == "agent_thought_chunk":
                update = AgentThoughtChunk(content=TextContentBlock(text=text))
            else:
                update = AgentMessageChunk(content=TextContentBlock(text=text))
            await self.conn.session_update(session_id=session_id, update=update)
        except Exception:
            log.debug("acp session_update failed", exc_info=True)

    async def _send_tool(self, session_id: str, ev: dict[str, Any]) -> None:
        if self.conn is None:
            return
        try:
            tool = ev.get("tool", "")
            if ev.get("activity") == "tool_call":
                update = ToolCallStart(toolCallId=f"{ev.get('bird_id')}-{uuid.uuid4().hex[:6]}",
                                       title=f"{ev.get('bird_id')}: {tool}",
                                       name=tool, kind="other", status="in_progress",
                                       rawInput=ev.get("args"))
                await self.conn.session_update(session_id=session_id, update=update)
        except Exception:
            log.debug("acp tool update failed", exc_info=True)

    async def _send_commands(self, session_id: str) -> None:
        if self.conn is None:
            return
        try:
            cmds = [AvailableCommand(name=c, description=d) for c, d in [
                ("help", "List roost commands"), ("status", "Show bird health"),
                ("pause", "Pause all birds"), ("resume", "Resume all birds"),
                ("mission", "Get/set the mission"), ("mode", "Get/set the run mode"),
            ]]
            await self.conn.session_update(sessionId=session_id,
                                           update=AvailableCommandsUpdate(available_commands=cmds))
        except Exception:
            log.debug("acp commands update failed", exc_info=True)

    async def _flush_feed(self, session_id: str) -> None:
        session = self.sessions[session_id]
        rows = self.roost.store.list_messages(channel=session.channel,
                                              since_id=session.last_message_id)
        for m in rows:
            if m.author_type == "bird":
                await self._send_chunk(session_id, "agent_message_chunk",
                                       f"[{m.author_name}] {m.text}")
            session.last_message_id = max(session.last_message_id, m.id or 0)

    async def _wait_for_birds(self, session_id: str, bird_ids: list[str], timeout: float) -> None:
        """Stream activity for the awaited birds until their activations finish."""
        session = self.sessions[session_id]
        q = self._events[session_id]
        alive = set(bird_ids)
        session.waiting_bird = next(iter(alive), None)
        deadline = asyncio.get_event_loop().time() + timeout
        while asyncio.get_event_loop().time() < deadline:
            # done when no bird is locked (running) and there is nothing queued
            running = {b for b in alive if self.roost.runner.lock(b).locked()}
            try:
                kind, payload = await asyncio.wait_for(q.get(), timeout=0.2)
            except TimeoutError:
                if not running and q.empty():
                    break
                continue
            if kind == "message":
                m = payload
                if m.get("channel") != session.channel:
                    continue
                mid = int(m.get("id") or 0)
                if mid <= session.last_message_id:
                    continue
                session.last_message_id = mid
                if m.get("author_type") == "system":
                    await self._send_chunk(session_id, "agent_message_chunk", m.get("text", ""))
                else:
                    await self._send_chunk(session_id, "agent_message_chunk",
                                           f"[{m.get('author_name')}] {m.get('text')}")
            elif kind == "activity":
                ev = payload
                if ev.get("bird_id") not in alive:
                    continue
                act = ev.get("activity")
                if act == "thought" and ev.get("text"):
                    await self._send_chunk(session_id, "agent_thought_chunk", ev["text"])
                elif act == "tool_call":
                    await self._send_tool(session_id, ev)
                elif act == "activation_end":
                    alive.discard(ev.get("bird_id"))
        session.waiting_bird = None


def os_identity_for_uid(uid: int) -> Any | None:
    """Map a local uid to an Identity (role looked up in the users table)."""
    try:
        import pwd
        name = pwd.getpwuid(uid).pw_name
    except (KeyError, ImportError):
        return None
    return name


async def run_acp_stdio(roost: Roost, input_stream: Any = None,
                        output_stream: Any = None, client_identity: Any = None) -> Any:
    """Serve ACP over stdio (or the supplied streams) for the given Roost.

    Returns the Agent instance. Uses the SDK's `run_agent`, which constructs the
    AgentSideConnection and calls `on_connect` on the agent so it can send
    `session/update` notifications.
    """
    if acp is None:  # pragma: no cover
        raise RuntimeError("agent-client-protocol is not installed")
    if client_identity is None:
        # stdio: the client is the process that launched us and shares our uid (the
        # agents' account). That is a real OS identity -- the caller already runs as
        # this user -- but it must NOT be an admin by default; login_os_user gives
        # the role configured in auth.os_users (or member).
        import os as _os
        uname = os_identity_for_uid(_os.getuid())
        if uname:
            client_identity = roost.auth.login_os_user(uname)
    agent = RoostAcpAgent(roost, client_identity=client_identity)
    kwargs = {}
    if input_stream is not None:
        kwargs["input_stream"] = input_stream
        kwargs["output_stream"] = output_stream
    await acp.run_agent(agent, **kwargs)  # type: ignore[arg-type]
    return agent


async def make_acp_connection(roost: Roost, reader: Any, writer: Any) -> tuple[RoostAcpAgent, Any]:
    """Create an AgentSideConnection on given asyncio streams (used by tests).

    Convention (matching the SDK): `reader` is the stream the agent READS client
    messages from; `writer` is the stream it WRITES to the client. The SDK's
    AgentSideConnection takes (agent, input_stream=StreamWriter, output_stream=StreamReader).
    """
    if acp is None:  # pragma: no cover
        raise RuntimeError("agent-client-protocol is not installed")
    agent = RoostAcpAgent(roost)
    conn = AgentSideConnection(agent, writer, reader)
    return agent, conn


def peer_uid_of_writer(writer: Any) -> int | None:
    """Best-effort peer uid of a unix-socket StreamWriter via SO_PEERCRED."""
    try:
        sock = writer.get_extra_info("socket")
        if sock is None:
            return None
        import socket as _socket
        creds = sock.getsockopt(_socket.SOL_SOCKET, _socket.SO_PEERCRED, 12)
        import struct
        pid, uid, gid = struct.unpack("3i", creds[:12])
        return uid
    except Exception:
        return None


async def run_acp_unix_socket(roost: Roost, path: str, client_identity: Any = None) -> None:
    """Serve ACP over a unix-domain socket; each connection's identity comes from
    SO_PEERCRED (the OS user that connected) unless `client_identity` is given.

    This is how OS security identifies the user: the socket is created by the user
    running the ACP server (the agents' account); only users who can reach the
    socket path can connect, and the kernel tells us which uid they are.
    """
    import os as _os

    from acp import AgentSideConnection

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        uid = peer_uid_of_writer(writer)
        ident = client_identity
        verified = ident is not None
        if ident is None:
            if uid is None:
                # L2: no kernel-established uid -> refuse the connection (do not fall
                # back to an anonymous viewer with a socket-level privilege)
                try:
                    writer.close()
                except Exception:
                    pass
                return
            uname = os_identity_for_uid(uid)
            if not uname:
                try:
                    writer.close()
                except Exception:
                    pass
                return
            ident = roost.auth.login_os_user(uname)
            verified = True
        agent = RoostAcpAgent(roost, client_identity=ident, peer_uid_verified=verified)
        conn = AgentSideConnection(agent, writer, reader)
        try:
            await conn.listen()
        except Exception:
            pass
        finally:
            try:
                await conn.close()
            except Exception:
                pass

    # L1: refuse to steal a live socket; unlink only a stale one
    if _os.path.exists(path):
        import socket as _socket
        probe = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
        probe.settimeout(0.5)
        try:
            probe.connect(path)
            probe.close()
            raise RuntimeError(f"another ACP server is already listening on {path}")
        except (TimeoutError, ConnectionRefusedError, FileNotFoundError):
            try:
                probe.close()
            except Exception:
                pass
            _os.unlink(path)
        except OSError:
            # exists but not connectable/owned oddly: try to unlink a stale file
            try:
                probe.close()
            except Exception:
                pass
            try:
                _os.unlink(path)
            except OSError:
                pass
    # socket is created under umask 0o007 so it is never world-connectable even
    # for the moment before chmod
    old_umask = _os.umask(0o007)
    try:
        server = await asyncio.start_unix_server(handle, path=path)
    finally:
        _os.umask(old_umask)
    try:
        _os.chmod(path, 0o660)
    except OSError:
        pass
    try:
        await server.serve_forever()
    finally:
        server.close()
        await server.wait_closed()

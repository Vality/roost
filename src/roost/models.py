"""Core data types shared across Roost modules."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal


def utcnow() -> str:
    """ISO-8601 UTC timestamp (seconds precision)."""
    return iso(datetime.now(UTC))


def iso(dt: datetime) -> str:
    """Format a datetime as a uniform ISO-8601 UTC timestamp (seconds precision, Z)."""
    dt = dt.astimezone(UTC).replace(microsecond=0)
    return dt.isoformat().replace("+00:00", "Z")


def parse_ts(ts: str) -> datetime:
    """Parse an ISO-8601 timestamp into an aware UTC datetime."""
    if ts.endswith("Z"):
        ts = ts[:-1] + "+00:00"
    dt = datetime.fromisoformat(ts)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


# --- provider-level -----------------------------------------------------------------


@dataclass
class ContentBlock:
    """A multimodal content block. `type` is text|image|audio|file."""

    type: str = "text"
    text: str | None = None
    data: str | None = None  # base64 (image/audio) or url
    mime_type: str | None = None
    url: str | None = None

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"type": self.type}
        if self.text is not None:
            d["text"] = self.text
        if self.data is not None:
            d["data"] = self.data
        if self.mime_type is not None:
            d["mime_type"] = self.mime_type
        if self.url is not None:
            d["url"] = self.url
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ContentBlock:
        return cls(type=d.get("type", "text"), text=d.get("text"), data=d.get("data"),
                   mime_type=d.get("mime_type"), url=d.get("url"))


@dataclass
class ToolSpec:
    """A tool advertised to the model."""

    name: str
    description: str
    parameters: dict[str, Any] = field(default_factory=dict)


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)


@dataclass
class ChatMessage:
    """A message in the model conversation (system/user/assistant/tool)."""

    role: Literal["system", "user", "assistant", "tool"]
    content: str | list[ContentBlock] = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_call_id: str | None = None
    name: str | None = None
    # an assistant turn's reasoning (thinking) text, sent back as `reasoning_content`
    # so the template renders it in the model's own thinking slot — never as content
    reasoning: str = ""

    def text(self) -> str:
        if isinstance(self.content, str):
            return self.content
        return " ".join(b.text or "" for b in self.content if b.type == "text")


@dataclass
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0

    def total(self) -> int:
        return self.prompt_tokens + self.completion_tokens


@dataclass
class ModelRequest:
    model: str
    system: str
    messages: list[ChatMessage]
    tools: list[ToolSpec] = field(default_factory=list)
    max_tokens: int = 2048
    temperature: float | None = None
    thinking: str = "off"  # off | low | medium | high | max


@dataclass
class ModelTurn:
    text: str = ""
    reasoning: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    stop_reason: str = "end_turn"
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class ToolResult:
    ok: bool
    content: str = ""
    error: str | None = None
    data: dict[str, Any] = field(default_factory=dict)


# --- roost-level --------------------------------------------------------------------


@dataclass
class BirdConfig:
    """Static configuration of one bird (agent)."""

    id: str
    name: str
    role: str
    prompt: str
    os_user: str | None = None
    channel: str = "general"
    workspace: str | None = None  # optional workspace id (see config.workspaces)
    model: str | None = None  # None -> room default
    thinking: str = "off"
    cwd: str | None = None
    tools: list[str] = field(default_factory=lambda: ["*"])
    skills: list[str] = field(default_factory=list)
    mcp: list[str] = field(default_factory=list)
    permissions: dict[str, Any] = field(default_factory=dict)
    enabled: bool = True
    nudge: dict[str, Any] = field(default_factory=dict)
    max_output_tokens: int | None = None
    temperature: float | None = None

    def allows(self, tool_name: str) -> bool:
        return "*" in self.tools or tool_name in self.tools


@dataclass
class ChannelConfig:
    id: str
    name: str
    cwd: str | None = None
    description: str = ""


@dataclass
class BirdState:
    """Runtime state of a bird, persisted in the store."""

    id: str
    state: str = "idle"
    intent: str | None = None
    last_active_at: str | None = None
    turn_count: int = 0
    error_count: int = 0
    degeneracy_score: float = 0.0
    paused: bool = False
    enabled: bool = True


@dataclass
class Message:
    id: int | None = None
    ts: str = field(default_factory=utcnow)
    channel: str = "general"
    author_type: str = "system"  # bird | human | system
    author_id: str = "system"
    author_name: str = "system"
    text: str = ""
    content: list[ContentBlock] | None = None
    mentions: list[str] = field(default_factory=list)
    trigger: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class Summary:
    id: int | None = None
    bucket: str = "hour"
    period_start: str = ""
    period_end: str = ""
    channel: str = "*"
    text: str = ""
    source_ids: str = "[]"
    created_at: str = field(default_factory=utcnow)


@dataclass
class Memory:
    id: int | None = None
    ts: str = field(default_factory=utcnow)
    scope: str = "group"
    author_id: str = "system"
    text: str = ""
    importance: float = 0.5
    embedding: bytes | None = None
    embedding_model: str | None = None
    access_count: int = 0
    last_accessed_at: str | None = None
    strength: float = 0.5
    expires_at: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)
    aged_out: bool = False


@dataclass
class Note:
    id: int | None = None
    bird_id: str = ""
    ts: str = field(default_factory=utcnow)
    text: str = ""
    tags: list[str] = field(default_factory=list)


@dataclass
class TurnDigest:
    """A small structured digest of one bird's activation (its "previous turn").

    Written when an activation ends and rendered back into the bird's next prompt as
    immediate context ("your recent turns"): why it woke, what it did (tools, posts,
    task changes, errors) and where it left off."""

    id: int | None = None
    bird_id: str = ""
    ts: str = field(default_factory=utcnow)
    trigger: str = ""            # why it woke: nudge | mentioned | human | command | start
    outcome: str = "done"        # done | yielded | timeout | max_turns | error | ...
    turns: int = 0               # model turns in the activation
    tool_calls: int = 0          # tool calls made
    tools: list[str] = field(default_factory=list)       # distinct tool names (bounded)
    posts: list[str] = field(default_factory=list)       # short excerpts of what it posted
    task_changes: list[str] = field(default_factory=list)  # e.g. "task_update #12 -> done"
    next_step: str = ""          # where it left off / what it intends next
    error: str | None = None


@dataclass
class Project:
    """A project on the roost's task board that tasks belong to."""

    id: str = ""  # slug: lowercase letters, digits, - and _, unique
    name: str = ""
    description: str = ""
    status: str = "active"  # active | paused | archived
    root: str | None = None  # optional working directory the birds may work in
    workspace: str | None = None  # optional WorkspaceConfigModel id; the project's home dir + tool scope (#188)
    room: str | None = None  # optional channel id: the project's room, where its work is discussed (#188 slice 3)
    created_by: str = "operator"
    created_at: str = field(default_factory=utcnow)
    updated_at: str = field(default_factory=utcnow)


DEFAULT_PROJECT = "general"
PROJECT_STATUSES = ("active", "paused", "archived")


@dataclass
class Task:
    """A task on the roost's shared board."""

    id: int | None = None
    title: str = ""
    description: str = ""
    status: str = "todo"  # todo | in_progress | blocked | done | cancelled
    priority: int = 2  # 1 high, 2 normal, 3 low
    channel: str = "general"
    assignee: str | None = None
    created_by: str = "operator"
    created_at: str = field(default_factory=utcnow)
    updated_at: str = field(default_factory=utcnow)
    done_at: str | None = None
    due_at: str | None = None  # ISO timestamp, optional (v0.6.0)
    labels: list[str] = field(default_factory=list)  # free-form labels (v0.6.0)
    project: str = "general"  # project id; tasks without one belong to the default project
    notes: list[dict[str, Any]] = field(default_factory=list)


TASK_STATUSES = ("todo", "in_progress", "blocked", "done", "cancelled")


@dataclass
class BackgroundTask:
    id: int | None = None
    bird_id: str = ""
    channel: str = "general"
    command: str = ""
    pid: int | None = None
    status: str = "running"
    output_tail: str | None = None
    created_at: str = field(default_factory=utcnow)
    finished_at: str | None = None


@dataclass
class ActivationResult:
    bird_id: str
    activated: bool = True
    messages: list[Message] = field(default_factory=list)
    turns: int = 0
    tool_calls: int = 0
    retried_turns: int = 0  # turns whose first attempt hit the per-turn cap and were retried
    capped_attempts: int = 0  # provider calls that were cut off by the per-turn cap
    usage: Usage = field(default_factory=Usage)
    outcome: str = "done"  # done | yielded | timeout | error | cooldown | paused | skipped
    error: str | None = None
    text: str = ""
    duration_ms: int = 0
